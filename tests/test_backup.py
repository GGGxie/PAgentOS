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

    def __init__(self, counts: dict[str, int] | None = None, active_runs: int = 0):
        self.counts = dict(counts or COUNTS)
        self.active_runs = active_runs
        self.stats_after: dict[str, int] | None = None  # counts of the second stats call
        self.restored: dict[str, int] | None = None
        self.calls: list[list[str]] = []

    def __call__(self, args: list[str]) -> dict[str, Any]:
        self.calls.append(args)
        command = args[0]
        if command == "stats":
            second = sum(1 for c in self.calls if c[0] == "stats") > 1
            counts = self.stats_after if second and self.stats_after is not None else self.counts
            return {"ok": True, "counts": dict(counts), "activeRuns": self.active_runs}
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


def test_a_backup_during_which_paperclip_changed_is_removed(root, data, tmp_path):
    helper = FakeHelper()
    helper.stats_after = {**COUNTS, "heartbeat_runs": COUNTS["heartbeat_runs"] + 1}
    with pytest.raises(ConfigError, match="changed while the backup was written"):
        run_backup(root, data, tmp_path / "backups", helper)
    assert list((tmp_path / "backups").iterdir()) == []


def test_backup_and_restore_refuse_the_docker_deployment(root, data, tmp_path):
    (root / "deploy" / "docker").mkdir(parents=True)
    (root / "deploy" / "docker" / ".env").write_text(f"PAGENTOS_DATA_DIR={data}\n")
    with pytest.raises(ConfigError, match="issues/42"):
        run_backup(root, data, tmp_path / "backups")
    with pytest.raises(ConfigError, match="issues/42"):
        bk.restore(root, tmp_path / "nothing", tmp_path / "new", helper=FakeHelper())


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
