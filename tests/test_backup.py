"""pagentos backup / restore / drill with a stand-in for scripts/paperclip-db.mjs (no PostgreSQL, no Paperclip).
The archives, checksums, refusals, path rebasing and git repositories are real."""

from __future__ import annotations

import gzip
import io
import json
import shutil
import tarfile
from pathlib import Path
from typing import Any

import pytest

from pagentos import backup as bk
from pagentos import cli
from pagentos.backup import DB_FILE, INSTANCE_FILE, MANIFEST, REPOS_FILE
from pagentos.config import ConfigError, Settings, parse_env_file, write_env_file

from conftest import git

REAL_ROOT = Path(__file__).resolve().parents[1]
COUNTS = {"companies": 1, "agents": 2, "projects": 1, "issues": 3, "issue_comments": 4, "documents": 0,
          "company_secrets": 1, "heartbeat_runs": 5}


class FakeHelper:
    """Answers like scripts/paperclip-db.mjs."""

    def __init__(self, counts: dict[str, int] | None = None, active_runs: int = 0,
                 run_details: list[dict[str, str]] | None = None):
        self.counts = dict(counts or COUNTS)
        self.active_runs = active_runs
        self.run_details = run_details or []
        self.stats_after: dict[str, int] | None = None  # counts of the second stats call
        self.restored: dict[str, int] | None = None
        self.calls: list[list[str]] = []

    def __call__(self, args: list[str]) -> dict[str, Any]:
        self.calls.append(args)
        command = args[0]
        if command == "stats":
            second = sum(1 for c in self.calls if c[0] == "stats") > 1
            counts = self.stats_after if second and self.stats_after is not None else self.counts
            return {"ok": True, "counts": dict(counts), "activeRuns": self.active_runs, "activeRunDetails": self.run_details}
        if command == "backup":
            out = Path(args[2])
            out.mkdir(parents=True)
            dump = out / "paperclip-20261201-000000.sql.gz"
            dump.write_bytes(gzip.compress(b"-- Paperclip database backup\n"))
            return {"ok": True, "backupFile": str(dump), "sizeBytes": dump.stat().st_size}
        if command in ("restore", "drill"):
            assert Path(args[1]).name == DB_FILE
            if command == "restore":
                db = Path(args[2])
                assert not db.exists()
                db.mkdir()
                (db / "PG_VERSION").write_text("18\n")
            return {"ok": True, "counts": dict(self.restored or self.counts), "activeRuns": 0, "restoreSeconds": 0.1}
        raise AssertionError(f"unexpected helper call {args}")


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """A checkout with the declaration and the pinned Paperclip version, and no Docker deployment."""
    checkout = tmp_path / "checkout"
    shutil.copytree(REAL_ROOT / "paperclip", checkout / "paperclip")
    (checkout / "deploy" / "paperclip").mkdir(parents=True)
    shutil.copy(REAL_ROOT / "deploy" / "paperclip" / "package.json", checkout / "deploy" / "paperclip" / "package.json")
    return checkout.resolve()


def make_instance(data: Path) -> Path:
    inst = bk.instance_dir(data)
    for sub in ("db", "logs", "locks", "data/backups", "data/storage", "secrets", "companies/c1/agents/a1/instructions"):
        (inst / sub).mkdir(parents=True, exist_ok=True)
    (inst / "secrets").chmod(0o700)
    (inst / "secrets" / "master.key").write_text("master-key-bytes")
    (inst / "secrets" / "master.key").chmod(0o600)
    (inst / ".env").write_text("PAPERCLIP_AGENT_JWT_SECRET=jwt\n")
    (inst / "config.json").write_text(json.dumps({
        "database": {"mode": "embedded-postgres", "embeddedPostgresDataDir": str(inst / "db"), "embeddedPostgresPort": 54329,
                     "backup": {"dir": str(inst / "data" / "backups")}},
        "server": {"deploymentMode": "authenticated", "port": 3105},
        "storage": {"localDisk": {"baseDir": str(inst / "data" / "storage")}},
        "secrets": {"localEncrypted": {"keyFilePath": str(inst / "secrets" / "master.key")}},
        "other": {"elsewhere": "/opt/kept", "prefixLookalike": str(inst) + "-other"},
    }))
    (inst / "companies/c1/agents/a1/instructions/AGENTS.md").write_text("# Codex Engineer\n")
    (inst / "data/storage/attachment.txt").write_text("attachment")
    (inst / "data/backups/paperclip-old.sql.gz").write_text("old automatic backup")
    (inst / "db/PG_VERSION").write_text("18\n")
    (inst / "logs/server.log").write_text("log")
    (inst / "runtime-info.json").write_text("{}")
    return inst


@pytest.fixture
def data(tmp_path: Path) -> Path:
    """A data directory with an instance, a repository with an agent branch checked out in a worktree, and pagentos.yaml."""
    d = (tmp_path / "data").resolve()
    make_instance(d)
    repo = d / "repos" / "sample-app"
    repo.mkdir(parents=True)
    (repo / "app.py").write_text("print('hi')\n")
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", "-A")
    git(repo, "-c", "commit.gpgsign=false", "commit", "-q", "-m", "init")
    git(repo, "worktree", "add", "-q", "-b", "agent/PER-1", str(d / "worktrees" / "PER-1"), "main")
    (d / "pagentos.yaml").write_text("projects: []\n")
    return d


def run_backup(root: Path, data: Path, to: Path, helper: FakeHelper | None = None, **kw: Any) -> dict[str, Any]:
    return bk.backup(root, data, to, company_id="co1", helper=helper or FakeHelper(), **kw)


def tar_names(archive: Path) -> set[str]:
    with tarfile.open(archive, "r:gz") as tar:
        return set(tar.getnames())


def test_backup_writes_a_private_directory_with_a_checksummed_manifest(root, data, tmp_path):
    out = Path(run_backup(root, data, tmp_path / "backups")["backup"])
    assert out.parent == tmp_path / "backups" and out.name.startswith("pagentos-")
    assert out.stat().st_mode & 0o777 == 0o700
    assert sorted(p.name for p in out.iterdir()) == sorted([DB_FILE, INSTANCE_FILE, REPOS_FILE, "pagentos.yaml", MANIFEST])
    assert all(p.stat().st_mode & 0o777 == 0o600 for p in out.iterdir())
    manifest = json.loads((out / MANIFEST).read_text())
    assert manifest["counts"] == COUNTS and manifest["repos"] == ["sample-app"]
    assert manifest["source"] == {"data_dir": str(data), "instance_dir": str(bk.instance_dir(data)), "company_id": "co1"}
    assert manifest["paperclip_version"] == bk.paperclip_version(root)
    assert bk.verify_backup(out) == manifest  # every checksum matches

    names = tar_names(out / INSTANCE_FILE)
    assert {"config.json", ".env", "secrets/master.key", "companies/c1/agents/a1/instructions/AGENTS.md",
            "data/storage/attachment.txt"} <= names
    assert not {n for n in names if n.split("/")[0] in ("db", "logs", "locks", "runtime-info.json")}
    assert not {n for n in names if n.startswith("data/backups")}
    repo_names = tar_names(out / REPOS_FILE)
    assert "repos/sample-app/.git/HEAD" in repo_names
    assert not {n for n in repo_names if n.startswith("repos/sample-app/.git/worktrees")}


def test_backup_reports_what_it_leaves_out(root, data, tmp_path):
    (data / "pagentos.yaml").write_text(f"projects:\n  - name: elsewhere\n    repo: {tmp_path / 'code' / 'svc'}\n")
    result = run_backup(root, data, tmp_path / "backups")
    assert result["not_included"]["repos_outside_data_dir"] == [{"project": "elsewhere", "repo": str(tmp_path / "code" / "svc")}]
    assert result["not_included"]["worktrees_with_uncommitted_changes"] == []

    # an agent's change, not committed (Codex cannot commit in its sandbox)
    (data / "worktrees" / "PER-1" / "fix.py").write_text("x = 1\n")
    result = run_backup(root, data, tmp_path / "backups", now=bk.datetime(2026, 12, 2))
    assert result["not_included"]["worktrees_with_uncommitted_changes"] == [str(data / "worktrees" / "PER-1")]


@pytest.mark.parametrize("inside", ["checkout", "data"])
def test_backup_refuses_destinations_inside_the_checkout_or_the_data_directory(root, data, inside):
    to = (root if inside == "checkout" else data) / "backups"
    with pytest.raises(ConfigError, match="backup destination .* is inside"):
        run_backup(root, data, to)
    assert not to.exists()


def test_backup_refuses_while_agents_run(root, data, tmp_path):
    helper = FakeHelper(active_runs=1)
    with pytest.raises(ConfigError, match="1 agent run"):
        run_backup(root, data, tmp_path / "backups", helper)
    assert [c[0] for c in helper.calls] == ["stats"]
    assert not (tmp_path / "backups").exists()


def test_the_refusal_names_the_runs_and_a_queued_run_of_a_paused_agent(root, data, tmp_path):
    """2026.1221.0: a task assigned to a paused agent leaves a queued run that waits for the agent."""
    helper = FakeHelper(active_runs=2, run_details=[{"status": "queued", "agent": "Codex Engineer", "agentStatus": "paused"},
                                                    {"status": "running", "agent": "QA Reviewer", "agentStatus": "running"}])
    with pytest.raises(ConfigError) as err:
        run_backup(root, data, tmp_path / "backups", helper)
    message = str(err.value)
    assert "2 agent run(s)" in message and "Codex Engineer queued (agent paused), QA Reviewer running" in message
    assert "does not start until the agent is resumed" in message


def test_a_backup_during_which_paperclip_changed_is_removed(root, data, tmp_path):
    helper = FakeHelper()
    helper.stats_after = {**COUNTS, "heartbeat_runs": COUNTS["heartbeat_runs"] + 1}
    with pytest.raises(ConfigError, match="changed while the backup was written"):
        run_backup(root, data, tmp_path / "backups", helper)
    assert list((tmp_path / "backups").iterdir()) == []


def test_backup_with_hermes_runs_hermes_backup(root, data, tmp_path, monkeypatch):
    monkeypatch.setattr(bk.shutil, "which", lambda name: "/opt/hermes/bin/hermes" if name == "hermes" else None)
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        Path(argv[-1]).write_bytes(b"PK\x05\x06" + b"\x00" * 18)  # an empty zip archive
        return bk.subprocess.CompletedProcess(argv, 0, "", "")

    out = Path(run_backup(root, data, tmp_path / "backups", hermes=True, run=run)["backup"])
    assert calls == [["/opt/hermes/bin/hermes", "backup", "-o", str(out / bk.HERMES_FILE)]]
    assert bk.HERMES_FILE in json.loads((out / MANIFEST).read_text())["files"]


def test_backup_with_hermes_fails_without_hermes(root, data, tmp_path, monkeypatch):
    monkeypatch.setattr(bk.shutil, "which", lambda name: None)
    with pytest.raises(ConfigError, match="hermes command is not in PATH"):
        run_backup(root, data, tmp_path / "backups", hermes=True)
    assert list((tmp_path / "backups").iterdir()) == []


# -- restore ----------------------------------------------------------------------------------


def test_restore_rebuilds_the_data_directory_at_a_new_path(root, data, tmp_path):
    out = Path(run_backup(root, data, tmp_path / "backups")["backup"])
    new = (tmp_path / "new-machine" / "pagentos-data").resolve()
    helper = FakeHelper()
    result = bk.restore(root, out, new, helper=helper)

    inst = bk.instance_dir(new)
    assert helper.calls == [["restore", str(out / DB_FILE), str(inst / "db")]]
    assert result["counts"] == COUNTS and result["repos"] == ["sample-app"] and result["pagentos_yaml"] is True
    assert result["api_url"] == "http://127.0.0.1:3105" and result["company_id"] == "co1"
    assert (inst / "secrets" / "master.key").read_text() == "master-key-bytes"
    assert (inst / "secrets" / "master.key").stat().st_mode & 0o777 == 0o600
    assert (inst / "secrets").stat().st_mode & 0o777 == 0o700
    assert new.stat().st_mode & 0o777 == 0o700
    assert (inst / "companies/c1/agents/a1/instructions/AGENTS.md").read_text() == "# Codex Engineer\n"
    assert not (inst / "logs" / "server.log").exists() and not (inst / "data" / "backups").exists()

    config = json.loads((inst / "config.json").read_text())
    assert config["database"]["embeddedPostgresDataDir"] == str(inst / "db")
    assert config["database"]["backup"]["dir"] == str(inst / "data" / "backups")
    assert config["storage"]["localDisk"]["baseDir"] == str(inst / "data" / "storage")
    assert config["secrets"]["localEncrypted"]["keyFilePath"] == str(inst / "secrets" / "master.key")
    old = bk.instance_dir(data)
    assert config["other"] == {"elsewhere": "/opt/kept", "prefixLookalike": str(old) + "-other"}

    repo = new / "repos" / "sample-app"
    assert "agent/PER-1" in git(repo, "branch", "--list")
    assert len(git(repo, "worktree", "list").splitlines()) == 1  # the old worktree is not listed
    git(repo, "worktree", "add", "-q", str(new / "worktrees" / "PER-1"), "agent/PER-1")  # its branch can be used again
    assert (new / "pagentos.yaml").read_text() == "projects: []\n"


def test_restore_rebases_the_paths_paperclip_wrote_through_a_symlink(root, data, tmp_path):
    """On macOS the data directory /var/... is /private/var/...: pagentos records the resolved path, Paperclip writes
    the PAPERCLIP_HOME it was given."""
    (tmp_path / "link").symlink_to(data)
    inst = bk.instance_dir(data)
    spelled = str(bk.instance_dir(tmp_path / "link"))
    config_file = inst / "config.json"
    config_file.write_text(config_file.read_text().replace(str(inst), spelled))
    out = Path(run_backup(root, data, tmp_path / "backups")["backup"])
    new = (tmp_path / "new").resolve()
    bk.restore(root, out, new, helper=FakeHelper())
    config = json.loads((bk.instance_dir(new) / "config.json").read_text())
    assert config["database"]["embeddedPostgresDataDir"] == str(bk.instance_dir(new) / "db")
    assert config["secrets"]["localEncrypted"]["keyFilePath"] == str(bk.instance_dir(new) / "secrets" / "master.key")
    assert config["storage"]["localDisk"]["baseDir"] == str(bk.instance_dir(new) / "data" / "storage")
    assert config["other"]["prefixLookalike"] == spelled + "-other"  # not inside the old instance: unchanged


def test_restore_never_overwrites(root, data, tmp_path):
    out = Path(run_backup(root, data, tmp_path / "backups")["backup"])
    helper = FakeHelper()
    with pytest.raises(ConfigError, match="these exist") as err:
        bk.restore(root, out, data, helper=helper)
    for path in (bk.instance_dir(data), data / "repos" / "sample-app", data / "pagentos.yaml"):
        assert str(path) in str(err.value)
    assert helper.calls == []

    new = tmp_path / "new"
    (new / "repos" / "sample-app").mkdir(parents=True)
    with pytest.raises(ConfigError, match="these exist"):
        bk.restore(root, out, new, helper=helper)
    assert sorted(p.name for p in new.iterdir()) == ["repos"] and helper.calls == []


def test_restore_rejects_a_damaged_backup(root, data, tmp_path):
    out = Path(run_backup(root, data, tmp_path / "backups")["backup"])
    with (out / REPOS_FILE).open("ab") as fh:
        fh.write(b"x")
    with pytest.raises(ConfigError, match="repos.tar.gz is damaged"):
        bk.restore(root, out, tmp_path / "new", helper=FakeHelper())
    assert not (tmp_path / "new").exists()


def test_restore_refuses_a_backup_of_a_newer_paperclip(root, data, tmp_path):
    out = Path(run_backup(root, data, tmp_path / "backups")["backup"])
    manifest = json.loads((out / MANIFEST).read_text())
    manifest["paperclip_version"] = "2099.101.0"
    (out / MANIFEST).write_text(json.dumps(manifest))
    with pytest.raises(ConfigError, match="newer than the installed"):
        bk.restore(root, out, tmp_path / "new", helper=FakeHelper())


@pytest.mark.parametrize("existing_data_dir", [False, True])
def test_a_failed_restore_removes_only_what_it_created(root, data, tmp_path, existing_data_dir):
    out = Path(run_backup(root, data, tmp_path / "backups")["backup"])
    new = tmp_path / "new"
    if existing_data_dir:
        (new / "bin").mkdir(parents=True)
        (new / "bin" / "codex").write_text("kept")
    helper = FakeHelper()
    helper.restored = {**COUNTS, "issues": 2}
    with pytest.raises(ConfigError, match="differs from the backup in issues"):
        bk.restore(root, out, new, helper=helper)
    if existing_data_dir:
        assert sorted(p.name for p in new.iterdir()) == ["bin"] and (new / "bin" / "codex").read_text() == "kept"
    else:
        assert not new.exists()


def test_restore_rejects_archive_paths_outside_their_place(root, data, tmp_path):
    out = Path(run_backup(root, data, tmp_path / "backups")["backup"])
    with tarfile.open(out / REPOS_FILE, "w:gz") as tar:
        info = tarfile.TarInfo("bin/codex")
        payload = b"#!/bin/sh\n"
        info.size = len(payload)
        tar.addfile(info, io.BytesIO(payload))
    manifest = json.loads((out / MANIFEST).read_text())
    manifest["files"][REPOS_FILE]["sha256"] = bk._sha256(out / REPOS_FILE)
    (out / MANIFEST).write_text(json.dumps(manifest))
    with pytest.raises(ConfigError, match="unexpected path 'bin/codex'"):
        bk.restore(root, out, tmp_path / "new", helper=FakeHelper())
    assert not (tmp_path / "new").exists()


# -- drill --------------------------------------------------------------------------------------


def test_drill_compares_the_restored_database_and_checks_the_archives(root, data, tmp_path):
    out = Path(run_backup(root, data, tmp_path / "backups")["backup"])
    helper = FakeHelper()
    report = bk.drill(root, out, helper=helper)
    assert report["ok"] is True and report["mismatches"] == []
    assert report["tables"]["issues"] == {"backup": 3, "restored": 3}
    assert helper.calls == [["drill", str(out / DB_FILE)]]
    assert report["archives"]["instance"] == {"ok": True, "missing": []}
    assert report["archives"]["repos"] == [{"name": "sample-app", "ok": True, "branches": 2}]

    helper.restored = {**COUNTS, "agents": 1}
    report = bk.drill(root, out, helper=helper)
    assert report["ok"] is False and report["mismatches"] == ["agents"]


def test_drill_fails_on_a_damaged_repository(root, data, tmp_path):
    repo_git = data / "repos" / "sample-app" / ".git"
    head = git(data / "repos" / "sample-app", "rev-parse", "HEAD").strip()
    git(data / "repos" / "sample-app", "gc", "-q")  # pack everything, then lose the pack
    for pack in (repo_git / "objects" / "pack").glob("*.pack"):
        pack.unlink()
    for loose in (repo_git / "objects" / head[:2]).glob("*") if (repo_git / "objects" / head[:2]).exists() else []:
        loose.unlink()
    out = Path(run_backup(root, data, tmp_path / "backups")["backup"])
    report = bk.drill(root, out, helper=FakeHelper())
    assert report["ok"] is False and report["archives"]["repos"][0]["ok"] is False


# -- Docker deployment ----------------------------------------------------------------------------

CONTAINER, HERMES_CONTAINER = "pagentos-paperclip-test", "pagentos-hermes-test"
VOLUME = f"{CONTAINER}-data"
SECRETS = {"BETTER_AUTH_SECRET": "auth", "PAPERCLIP_TOOL_ACTION_SIGNING_SECRET": "tool", "PAPERCLIP_AGENT_JWT_SECRET": "jwt"}


class FakeDocker:
    """Answers the docker commands of pagentos.backup.Docker. The volume is a directory; files inside containers
    are kept in a dict; scripts/paperclip-db.mjs answers like FakeHelper."""

    def __init__(self, volume_dir: Path, *, running: bool = True, volume: bool = True, hermes: bool = True,
                 build: str = "v2026.1117.0-0-gc0f132898", image_pulled: bool = True):
        self.volume_dir = volume_dir  # what the Docker volume holds (/paperclip in the container)
        self.running, self.volume, self.hermes = running, volume, hermes
        self.container = running
        self.build, self.image_pulled = build, image_pulled  # PAPERCLIP_BUILD_VERSION of the container's image
        self.files: dict[str, bytes] = {}  # paths inside containers
        self.db = FakeHelper()
        self.calls: list[list[str]] = []
        self.inputs: dict[int, Any] = {}

    def __call__(self, argv: list[str], **kw: Any) -> bk.subprocess.CompletedProcess:
        assert argv[0] == "docker"
        args = argv[1:]
        self.calls.append(args)
        text = kw.get("text", False)

        def done(rc: int = 0, out: str = "", err: str = "") -> bk.subprocess.CompletedProcess:
            return bk.subprocess.CompletedProcess(argv, rc, out if text else out.encode(), err if text else err.encode())

        if args[0] == "inspect":
            name = args[-1]
            up = self.running if name == CONTAINER else self.hermes if name == HERMES_CONTAINER else False
            return done(0, "true\n" if up else "false\n") if name in (CONTAINER, HERMES_CONTAINER) else done(1, err="No such object")
        env = f"PATH=/usr/local/bin\nPAPERCLIP_BUILD_VERSION={self.build}\nPAPERCLIP_HOME=/paperclip\n"
        if args[:2] == ["container", "inspect"]:
            return done(0, env if "--format" in args else "[]") if self.container else done(1, err="No such container")
        if args[:2] == ["image", "inspect"]:
            return done(0, env) if self.image_pulled else done(1, err="No such image")
        if args[:2] == ["volume", "inspect"]:
            return done(0 if self.volume else 1)
        if args[:2] == ["volume", "create"]:
            assert not self.volume
            self.volume = True
            return done(0, VOLUME)
        if args[:2] == ["volume", "rm"]:
            self.volume = False
            return done(0)
        if args[0] == "cp":
            container_path, dest = args[1].split(":", 1)[1], Path(args[2])
            dest.write_bytes(self.files[container_path])
            return done(0)
        if args[0] == "exec":
            return self._exec(args[1:], kw, done)
        if args[0] == "run":
            return self._run(args[1:], kw, done)
        raise AssertionError(f"unexpected docker command {args}")

    def _helper(self, rest: list[str], kw: dict[str, Any], done: Any, prefix: str = "") -> bk.subprocess.CompletedProcess:
        i = rest.index("-")
        assert rest[i - 4:i] == ["node", "--import", "tsx", "--input-type=module"]
        assert "runDatabaseRestore" in kw["input"]  # the script comes on stdin
        args = rest[i + 1:]
        if args[0] == "backup":
            path = f"{args[2]}/paperclip-20261231-000000.sql.gz"
            self.files[path] = gzip.compress(b"-- Paperclip database backup\n")
            return done(0, prefix + json.dumps({"ok": True, "backupFile": path, "sizeBytes": 30}) + "\n")
        if args[0] == "restore":
            assert args[2] == f"{bk.DOCKER_INSTANCE}/db"
            db = self.volume_dir / "instances" / "default" / "db"
            db.parent.mkdir(parents=True, exist_ok=True)
            args = ["restore", f"/x/{DB_FILE}", str(db)]
        if args[0] == "drill":
            args = ["drill", f"/x/{DB_FILE}"]
        return done(0, prefix + json.dumps(self.db(args)) + "\n")

    def _exec(self, rest: list[str], kw: dict[str, Any], done: Any) -> bk.subprocess.CompletedProcess:
        if rest[0] == "-i":  # scripts/paperclip-db.mjs
            assert rest[:6] == ["-i", "-u", "node", "-w", bk.DOCKER_DB_PACKAGE, "-e"] and CONTAINER in rest
            return self._helper(rest, kw, done)
        if "tar" in rest:
            assert rest[:3] == ["-u", "node", CONTAINER]
            excluded = {a.removeprefix("--exclude=./") for a in rest if a.startswith("--exclude=")}
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w:gz") as tar:
                base = self.volume_dir / "instances" / "default"
                tar.add(base, arcname=".", filter=lambda i: None if any(
                    i.name.removeprefix("./") == x or i.name.removeprefix("./").startswith(x + "/") for x in excluded) else i)
            kw["stdout"].write(buf.getvalue())
            return done(0)
        if rest[:2] == [HERMES_CONTAINER, "hermes"]:
            assert rest[2:4] == ["backup", "-o"] and rest[5:] == ["-k", "0"]
            self.files[rest[4]] = b"PK\x05\x06" + b"\x00" * 18  # an empty zip archive
            return done(0)
        if rest[1] == "rm":
            for path in [p for p in self.files if p.startswith(rest[-1])]:
                del self.files[path]
            return done(0)
        raise AssertionError(f"unexpected docker exec {rest}")

    def _run(self, rest: list[str], kw: dict[str, Any], done: Any) -> bk.subprocess.CompletedProcess:
        assert rest[:4] == ["--rm", "-i", "--network", "none"]
        image = next(a for a in rest if a.startswith("ghcr.io/paperclipai/paperclip:"))
        command = rest[rest.index(image) + 1:]
        assert command[:4] == list(bk.DOCKER_IMAGE_ENTRYPOINT)
        mounts = [rest[i + 1] for i, a in enumerate(rest[:rest.index(image)]) if a == "-v"]
        self.inputs[len(self.calls) - 1] = mounts
        if "node" in command:
            return self._helper(command, kw, done, prefix="docker-entrypoint.sh: starting app as node\n")
        if command[4] == "tar":
            assert f"{VOLUME}:/paperclip" in mounts and command[5:] == ["-C", bk.DOCKER_INSTANCE, "-xzf", "-", "--no-same-owner"]
            with tarfile.open(fileobj=kw["stdin"], mode="r:gz") as tar:
                tar.extractall(self.volume_dir / "instances" / "default", filter="tar")
            return done(0)
        raise AssertionError(f"unexpected docker run {rest}")


@pytest.fixture
def docker_root(root: Path, tmp_path: Path) -> Path:
    """A checkout of the Docker deployment: deploy/docker/.env and paperclip.env as scripts/docker-setup.sh writes them."""
    data_dir = (tmp_path / "data").resolve()
    deploy = root / "deploy" / "docker"
    deploy.mkdir(parents=True)
    for name in ("docker-compose.yml", "pagentos-entrypoint.sh"):
        shutil.copy(REAL_ROOT / "deploy" / "docker" / name, deploy / name)
    (deploy / ".env").write_text(f"COMPOSE_PROJECT_NAME=pagentos_test\nPAGENTOS_CONTAINER={CONTAINER}\nPAGENTOS_PORT=3155\n"
                                 f"PAGENTOS_UID=1206\nPAGENTOS_GID=1206\nPAGENTOS_DATA_DIR={data_dir}\n")
    (deploy / "paperclip.env").write_text("# secrets\n" + "".join(f"{k}={v}\n" for k, v in SECRETS.items()))
    (root / "deploy" / "hermes").mkdir()
    (root / "deploy" / "hermes" / ".env").write_text(f"PAGENTOS_HERMES_CONTAINER={HERMES_CONTAINER}\n")
    (root / "scripts").mkdir()
    shutil.copy(REAL_ROOT / "scripts" / "paperclip-db.mjs", root / "scripts" / "paperclip-db.mjs")
    return root


@pytest.fixture
def volume(tmp_path: Path) -> Path:
    """What the Docker volume of the deployment holds: no config.json and no .env, the database at db/."""
    vol = tmp_path / "volume"
    inst = vol / "instances" / "default"
    for sub in ("db", "locks", "data/backups", "data/run-logs", "secrets", "companies/c1/agents/a1/instructions"):
        (inst / sub).mkdir(parents=True)
    (inst / "secrets" / "master.key").write_text("master-key-bytes")
    (inst / "companies/c1/agents/a1/instructions/AGENTS.md").write_text("# Codex Engineer\n")
    (inst / "db" / "PG_VERSION").write_text("18\n")
    (inst / "data" / "backups" / "paperclip-old.sql.gz").write_text("automatic backup")
    (inst / "data" / "run-logs" / "run.log").write_text("log")
    return vol


def docker_data(data: Path) -> Path:
    """The data directory of the Docker deployment: no Paperclip instance in it."""
    shutil.rmtree(data / "paperclip")
    return data


def test_docker_backup_reads_the_instance_in_the_container(docker_root, data, volume, tmp_path):
    fake = FakeDocker(volume)
    dep = bk.Docker(docker_root, docker_data(data), run=fake)
    result = bk.backup(docker_root, data, tmp_path / "backups", company_id="co1", dep=dep)
    out = Path(result["backup"])
    assert result["deployment"] == "docker" and "warnings" not in result
    assert sorted(p.name for p in out.iterdir()) == sorted([DB_FILE, INSTANCE_FILE, REPOS_FILE, "pagentos.yaml", MANIFEST])
    assert all(p.stat().st_mode & 0o777 == 0o600 for p in out.iterdir())
    manifest = bk.verify_backup(out)
    assert manifest["deployment"] == "docker" and manifest["counts"] == COUNTS
    assert manifest["source"] == {"data_dir": str(data), "instance_dir": "/paperclip/instances/default",
                                  "container": CONTAINER, "volume": VOLUME, "company_id": "co1"}
    assert gzip.decompress((out / DB_FILE).read_bytes()).startswith(b"-- Paperclip database backup")
    # the instance as a host install names it, with the signing secrets of deploy/docker/paperclip.env as .env
    names = tar_names(out / INSTANCE_FILE)
    assert {".env", "secrets/master.key", "companies/c1/agents/a1/instructions/AGENTS.md", "data/run-logs/run.log"} <= names
    assert not {n for n in names if n.startswith(("./", "db", "locks", "data/backups"))} and "." not in names
    with tarfile.open(out / INSTANCE_FILE, "r:gz") as tar:
        env = tar.getmember(".env")
        assert env.mode == 0o600
        assert tar.extractfile(env).read().decode() == "".join(f"{k}={v}\n" for k, v in SECRETS.items())
    # the database helper ran in the running container, the dump left nothing behind there
    helper_calls = [c for c in fake.calls if c[:2] == ["exec", "-i"]]
    assert [c[c.index("-") + 1] for c in helper_calls] == ["stats", "backup", "stats"]
    assert fake.files == {} and not [c for c in fake.calls if c[0] == "run"]
    assert "agent/PER-1" in git(data / "repos" / "sample-app", "branch", "--list")


def test_docker_backup_records_the_version_of_the_running_container(docker_root, data, volume, tmp_path):
    """Changing the compose image alone upgrades the database: package.json may still name the old version."""
    fake = FakeDocker(volume, build="v2026.1221.0-0-gf5ed6c430")
    dep = bk.Docker(docker_root, docker_data(data), run=fake)
    out = Path(bk.backup(docker_root, data, tmp_path / "backups", dep=dep)["backup"])
    assert bk.paperclip_version(docker_root) == "2026.1117.0"
    assert bk.verify_backup(out)["paperclip_version"] == "2026.1221.0"
    # restoring it where the compose file pins 2026.1117.0 (image not pulled yet: the tag decides) is refused
    new_data = (tmp_path / "new-data").resolve()
    new_data.mkdir()
    target = bk.Docker(docker_root, new_data, run=FakeDocker(tmp_path / "v2", running=False, volume=False,
                                                              image_pulled=False))
    with pytest.raises(ConfigError, match="2026.1221.0, newer than the installed 2026.1117.0"):
        bk.restore(docker_root, out, new_data, dep=target)


def test_docker_backup_with_hermes_uses_the_hermes_container(docker_root, data, volume, tmp_path):
    fake = FakeDocker(volume)
    dep = bk.Docker(docker_root, docker_data(data), run=fake)
    out = Path(bk.backup(docker_root, data, tmp_path / "backups", hermes=True, dep=dep)["backup"])
    assert bk.HERMES_FILE in bk.verify_backup(out)["files"]
    hermes_calls = [c for c in fake.calls if c[0] in ("exec", "cp")
                    and any(a == HERMES_CONTAINER or a.startswith(HERMES_CONTAINER + ":") for a in c)]
    assert [c[0] for c in hermes_calls] == ["exec", "cp", "exec"]  # hermes backup, copy out, remove
    assert fake.files == {}


def test_docker_backup_with_hermes_needs_the_hermes_container(docker_root, data, volume, tmp_path, monkeypatch):
    """bin/hermes on PATH would reach the container of another checkout: no fallback to a host hermes."""
    monkeypatch.setattr(bk.shutil, "which", lambda name: pytest.fail("must not look for a host hermes"))
    dep = bk.Docker(docker_root, docker_data(data), run=FakeDocker(volume, hermes=False))
    with pytest.raises(ConfigError, match=f"{HERMES_CONTAINER} is not running"):
        bk.backup(docker_root, data, tmp_path / "backups", hermes=True, dep=dep)
    assert list((tmp_path / "backups").iterdir()) == []


def test_docker_backup_needs_the_running_container(docker_root, data, volume, tmp_path):
    dep = bk.Docker(docker_root, docker_data(data), run=FakeDocker(volume, running=False))
    with pytest.raises(ConfigError, match=f"{CONTAINER} is not running"):
        bk.backup(docker_root, data, tmp_path / "backups", dep=dep)
    assert not (tmp_path / "backups").exists()


def test_docker_drill_runs_in_a_one_off_container_without_network(docker_root, data, volume, tmp_path):
    fake = FakeDocker(volume)
    dep = bk.Docker(docker_root, docker_data(data), run=fake)
    out = Path(bk.backup(docker_root, data, tmp_path / "backups", dep=dep)["backup"])
    fake.calls.clear()
    report = bk.drill(docker_root, out, dep=dep)
    assert report["ok"] is True and report["deployment"] == "docker"
    assert report["archives"]["instance"] == {"ok": True, "missing": []}
    [run] = [i for i, c in enumerate(fake.calls) if c[0] == "run"]
    assert f"{out / DB_FILE}:/pagentos-backup/{DB_FILE}:ro" in fake.inputs[run]
    assert f"USER_UID=1206" in fake.calls[run] and "ghcr.io/paperclipai/paperclip:2026.1117.0" in fake.calls[run]
    assert not [c for c in fake.calls if c[0] == "exec"]  # the running instance is not touched


def docker_backup(docker_root: Path, data: Path, volume: Path, tmp_path: Path) -> Path:
    dep = bk.Docker(docker_root, docker_data(data), run=FakeDocker(volume))
    return Path(bk.backup(docker_root, data, tmp_path / "backups", company_id="co1", dep=dep)["backup"])


def test_docker_restore_fills_a_new_volume(docker_root, data, volume, tmp_path):
    out = docker_backup(docker_root, data, volume, tmp_path)
    # the new machine: scripts/docker-setup.sh has written new signing secrets, the volume does not exist yet
    new_volume = tmp_path / "new-volume"
    fake = FakeDocker(new_volume, running=False, volume=False)
    new_data = (tmp_path / "new-data").resolve()
    (new_data / "repos").mkdir(parents=True)
    secrets_file = docker_root / "deploy" / "docker" / "paperclip.env"
    secrets_file.write_text("BETTER_AUTH_SECRET=new\nPAPERCLIP_TOOL_ACTION_SIGNING_SECRET=new\nPAPERCLIP_AGENT_JWT_SECRET=new\n")
    dep = bk.Docker(docker_root, new_data, run=fake)
    result = bk.restore(docker_root, out, new_data, dep=dep, now=bk.datetime(2026, 12, 31))

    assert result["deployment"] == "docker" and result["volume"] == VOLUME and result["counts"] == COUNTS
    assert result["api_url"] == "http://127.0.0.1:3155" and result["company_id"] == "co1"
    create = next(c for c in fake.calls if c[:2] == ["volume", "create"])
    assert "com.docker.compose.project=pagentostest" in create and "com.docker.compose.volume=" + VOLUME in create
    restore_run = next(i for i, c in enumerate(fake.calls) if c[0] == "run" and "restore" in c)
    assert f"{VOLUME}:/paperclip" in fake.inputs[restore_run]
    assert fake.calls[restore_run][-1] == "/paperclip/instances/default/db"
    inst = new_volume / "instances" / "default"
    assert (inst / "secrets" / "master.key").read_text() == "master-key-bytes"
    assert (inst / "companies/c1/agents/a1/instructions/AGENTS.md").exists()
    assert not (inst / ".env").exists() and not (inst / "config.json").exists()
    # the old machine's signing secrets; the new ones are kept next to them
    assert parse_env_file(secrets_file) == SECRETS and secrets_file.stat().st_mode & 0o777 == 0o600
    assert result["signing_secrets"]["previous_kept_as"] == str(secrets_file.with_name("paperclip.env.bak-20261231-000000"))
    assert "agent/PER-1" in git(new_data / "repos" / "sample-app", "branch", "--list")
    assert (new_data / "pagentos.yaml").read_text() == "projects: []\n"
    assert result["next_steps"][0] == "cd deploy/docker && docker-compose up -d"


def test_docker_restore_never_overwrites(docker_root, data, volume, tmp_path):
    out = docker_backup(docker_root, data, volume, tmp_path)
    fake = FakeDocker(tmp_path / "other", running=False, volume=True)
    new_data = (tmp_path / "new-data").resolve()
    new_data.mkdir()
    with pytest.raises(ConfigError, match=f"these exist: the Docker volume {VOLUME}"):
        bk.restore(docker_root, out, new_data, dep=bk.Docker(docker_root, new_data, run=fake))
    assert not [c for c in fake.calls if c[0] in ("run", "volume") and c[:2] != ["volume", "inspect"]]
    assert list(new_data.iterdir()) == []


def test_a_failed_docker_restore_removes_the_volume_it_created(docker_root, data, volume, tmp_path):
    out = docker_backup(docker_root, data, volume, tmp_path)
    fake = FakeDocker(tmp_path / "new-volume", running=False, volume=False)
    fake.db.restored = {**COUNTS, "issues": 2}
    new_data = (tmp_path / "new-data").resolve()
    new_data.mkdir()
    before = (docker_root / "deploy" / "docker" / "paperclip.env").read_text()
    with pytest.raises(ConfigError, match="differs from the backup in issues"):
        bk.restore(docker_root, out, new_data, dep=bk.Docker(docker_root, new_data, run=fake))
    assert fake.volume is False and ["volume", "rm", VOLUME] in fake.calls
    assert list(new_data.iterdir()) == []
    assert (docker_root / "deploy" / "docker" / "paperclip.env").read_text() == before


def test_a_host_backup_restores_into_the_docker_deployment(root, docker_root, data, tmp_path):
    host_backup = Path(run_backup(root, data, tmp_path / "host-backups")["backup"])  # .env: the agent JWT secret only
    fake = FakeDocker(tmp_path / "new-volume", running=False, volume=False)
    new_data = (tmp_path / "new-data").resolve()
    (new_data / "repos").mkdir(parents=True)
    result = bk.restore(docker_root, host_backup, new_data, dep=bk.Docker(docker_root, new_data, run=fake))
    assert result["deployment"] == "docker" and result["counts"] == COUNTS
    inst = tmp_path / "new-volume" / "instances" / "default"
    assert (inst / "secrets" / "master.key").read_text() == "master-key-bytes"
    assert (inst / "companies/c1/agents/a1/instructions/AGENTS.md").exists()
    # the host's config.json would point the container at the old machine's paths (PAPERCLIP_CONFIG reads it)
    assert not (inst / "config.json").exists() and not (inst / ".env").exists()
    # logins on the host were signed with the agent JWT secret: the container keeps doing that
    saved = parse_env_file(docker_root / "deploy" / "docker" / "paperclip.env")
    assert saved["PAPERCLIP_AGENT_JWT_SECRET"] == "jwt" and saved["BETTER_AUTH_SECRET"] == "jwt"
    assert saved["PAPERCLIP_TOOL_ACTION_SIGNING_SECRET"] == SECRETS["PAPERCLIP_TOOL_ACTION_SIGNING_SECRET"]


def test_a_docker_backup_restores_into_a_host_install(root, docker_root, data, volume, tmp_path):
    out = docker_backup(docker_root, data, volume, tmp_path)
    shutil.rmtree(root / "deploy" / "docker")  # the new machine is a host install
    new = (tmp_path / "mac" / "pagentos-data").resolve()
    helper = FakeHelper()
    result = bk.restore(root, out, new, helper=helper)
    inst = bk.instance_dir(new)
    assert helper.calls == [["restore", str(out / DB_FILE), str(inst / "db")]]
    assert result["deployment"] == "host" and result["api_url"] == "http://127.0.0.1:3100"
    assert parse_env_file(inst / ".env") == SECRETS and (inst / ".env").stat().st_mode & 0o777 == 0o600
    config = json.loads((inst / "config.json").read_text())
    assert (inst / "config.json").stat().st_mode & 0o777 == 0o600
    assert config["database"]["embeddedPostgresDataDir"] == str(inst / "db")
    assert config["secrets"]["localEncrypted"]["keyFilePath"] == str(inst / "secrets" / "master.key")
    assert config["storage"]["localDisk"]["baseDir"] == str(inst / "data" / "storage")
    assert config["server"]["deploymentMode"] == "authenticated" and config["server"]["host"] == "127.0.0.1"
    assert config["auth"] == {"baseUrlMode": "explicit", "disableSignUp": False, "publicBaseUrl": "http://localhost:3100"}
    assert "/paperclip/instances/default" not in json.dumps(config)
    assert (inst / "secrets" / "master.key").read_text() == "master-key-bytes"
    assert "agent/PER-1" in git(new / "repos" / "sample-app", "branch", "--list")


def test_repack_instance_names_members_like_a_host_install(tmp_path):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        tar.addfile(tarfile.TarInfo("."))
        for name, payload in (("./secrets/master.key", b"k"), ("./.env", b"OLD=1\n")):
            info = tarfile.TarInfo(name)
            info.size = len(payload)
            tar.addfile(info, io.BytesIO(payload))
    buf.seek(0)
    bk.repack_instance(buf, tmp_path / "out.tar.gz", "NEW=1\n")
    with tarfile.open(tmp_path / "out.tar.gz", "r:gz") as tar:
        assert tar.getnames() == ["secrets/master.key", ".env"]
        assert tar.extractfile(".env").read() == b"NEW=1\n"


# -- command line ---------------------------------------------------------------------------------


@pytest.fixture
def machine(root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeHelper:
    monkeypatch.setenv("PAGENTOS_HOME", str(root))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    for key in ("PAGENTOS_ENV_FILE", *Settings._KEYS):
        monkeypatch.delenv(key, raising=False)
    helper = FakeHelper()
    monkeypatch.setattr(bk, "node_helper", lambda r: helper)
    return helper


def test_restore_command_saves_this_machines_settings_and_keeps_the_board_key(root, data, tmp_path, machine, capsys):
    env_file = root / ".runtime" / "pagentos.env"
    write_env_file(env_file, {"PAGENTOS_COMPANY_ID": "co1"})  # the old machine
    assert cli.main(["backup", "--to", str(tmp_path / "backups"), "--data-dir", str(data)]) == 0
    out = json.loads(capsys.readouterr().out)["backup"]
    assert json.loads((Path(out) / MANIFEST).read_text())["source"]["company_id"] == "co1"
    # the new machine, with settings left from an earlier installation
    write_env_file(env_file, {"PAGENTOS_BOARD_API_KEY": "bk", "PAPERCLIP_API_URL": "http://127.0.0.1:3100",
                              "PAGENTOS_COMPANY_ID": "stale"})
    new = tmp_path / "home" / "pagentos-data"
    assert cli.main(["restore", out]) == 0  # the default data directory
    result = json.loads(capsys.readouterr().out)
    assert result["ok"] is True and result["data_dir"] == str(new.resolve())
    assert result["paperclip_api_url"] == "http://127.0.0.1:3105"
    saved = parse_env_file(env_file)
    assert saved == {"PAGENTOS_BOARD_API_KEY": "bk", "PAPERCLIP_API_URL": "http://127.0.0.1:3105",
                     "PAGENTOS_COMPANY_ID": "co1", "PAGENTOS_DATA_DIR": str(new.resolve())}


def test_drill_command_exits_non_zero_on_a_mismatch(root, data, tmp_path, machine, capsys):
    assert cli.main(["backup", "--to", str(tmp_path / "backups"), "--data-dir", str(data)]) == 0
    out = json.loads(capsys.readouterr().out)["backup"]
    assert cli.main(["drill", out]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True
    machine.restored = {**COUNTS, "projects": 0}
    assert cli.main(["drill", out]) == 1
    assert json.loads(capsys.readouterr().out)["mismatches"] == ["projects"]
