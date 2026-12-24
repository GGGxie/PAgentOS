"""Backup, restore and drill of this machine's Paperclip and data directory (ADR-0008).

A backup is one directory `<to>/pagentos-<time>/` (mode 0700, files 0600) made from the native backups of
both projects:

- `paperclip-db.sql.gz`: Paperclip's database, written by scripts/paperclip-db.mjs with runDatabaseBackup, the
  code behind `paperclipai db:backup`.
- `paperclip-instance.tar.gz`: the rest of the Paperclip instance: config.json, the secret master key and the
  signing secrets (.env), the managed agent instructions, attachments, the agents' Codex homes. Without the
  database files, logs, locks and Paperclip's own automatic backups.
- `repos.tar.gz`: `<data dir>/repos`, the projects' repositories with every branch. Worktrees are not in the
  backup. Codex cannot commit in its sandbox, so an agent's changes stay uncommitted in its worktree until the
  user commits them; the backup lists the worktrees that still have changes.
- `pagentos.yaml`: this machine's private projects and model gateway, when present.
- `hermes-backup.zip`: `hermes backup` of the user's Hermes, with --hermes.
- `manifest.json`: versions, where the data came from, record counts, and the sha256 of every file.

The backup holds the secret master key, which decrypts every Paperclip secret: keep it private.

Consistency: the backup is refused while agent runs are queued, running or waiting to retry, and discarded when
the record counts changed while it was written (an agent started meanwhile).

Host install only. The Docker deployment keeps Paperclip's instance in a Docker volume and runs Node only in
the container: https://github.com/GGGxie/PAgentOS/issues/42
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Callable

from . import __version__
from .config import ConfigError, docker_data_dir, within
from .gitutil import GitError, git
from .spec import LOCAL_CONFIG, load_desired

FORMAT = 1
INSTANCE_ID = "pagentos"
DB_FILE = "paperclip-db.sql.gz"
INSTANCE_FILE = "paperclip-instance.tar.gz"
REPOS_FILE = "repos.tar.gz"
HERMES_FILE = "hermes-backup.zip"
MANIFEST = "manifest.json"
# Relative to the instance directory: the database is in DB_FILE; the rest is not needed on another machine.
INSTANCE_EXCLUDED = ("db", "logs", "locks", "runtime-info.json", "data/backups")
# What a restored instance cannot start without.
INSTANCE_REQUIRED = ("config.json", ".env", "secrets/master.key")
DOCKER_ISSUE = "https://github.com/GGGxie/PAgentOS/issues/42"
# The helper runs with a fixed PATH: pg_dump and psql of the user's PATH must not decide how the database is dumped.
HELPER_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"

Helper = Callable[[list[str]], dict[str, Any]]


def instance_dir(data_dir: Path) -> Path:
    """The Paperclip instance of a host install (scripts/paperclip.sh: PAPERCLIP_HOME=<data dir>/paperclip)."""
    return data_dir / "paperclip" / "instances" / INSTANCE_ID


def paperclip_version(root: Path) -> str:
    package = json.loads((root / "deploy" / "paperclip" / "package.json").read_text(encoding="utf-8"))
    return package["dependencies"]["paperclipai"]


def _version_key(version: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", version))


def refuse_docker(root: Path) -> None:
    if docker_data_dir(root) is not None:
        raise ConfigError("backup and restore of the Docker deployment are not supported yet: Paperclip's instance is in a "
                          f"Docker volume and Node runs only in the container ({DOCKER_ISSUE})")


def node_helper(root: Path) -> Helper:
    """Runs scripts/paperclip-db.mjs with the Node and the Paperclip packages this repository installs."""
    node = root / ".runtime" / "toolchain" / "node" / "bin" / "node"
    script = root / "scripts" / "paperclip-db.mjs"
    if not os.access(node, os.X_OK):
        raise ConfigError(f"missing Node at {node}: run scripts/install-node.sh")
    if not (root / "deploy" / "paperclip" / "node_modules" / "@paperclipai" / "db").is_dir():
        raise ConfigError("missing Paperclip packages: run scripts/paperclip.sh install")

    def run(args: list[str]) -> dict[str, Any]:
        # Only what Node and PostgreSQL need: no credentials, no PG* variables that would change connection defaults.
        env = {"PATH": HELPER_PATH, "HOME": str(Path.home())}
        if os.environ.get("TMPDIR"):
            env["TMPDIR"] = os.environ["TMPDIR"]
        proc = subprocess.run([str(node), str(script), *args], capture_output=True, text=True, env=env, errors="replace")
        lines = proc.stdout.strip().splitlines()
        try:
            out = json.loads(lines[-1])
        except (IndexError, ValueError):
            detail = (proc.stderr or proc.stdout).strip()[-800:]
            raise ConfigError(f"scripts/paperclip-db.mjs {args[0]} failed ({proc.returncode}): {detail}") from None
        if not out.get("ok"):
            raise ConfigError(f"scripts/paperclip-db.mjs {args[0]}: {(out.get('error') or {}).get('message')}")
        return out

    return run


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _private(path: Path) -> None:
    os.chmod(path, 0o600)


def _tar_instance(instance: Path, dest: Path) -> None:
    def keep(info: tarfile.TarInfo) -> tarfile.TarInfo | None:
        excluded = any(info.name == x or info.name.startswith(x + "/") for x in INSTANCE_EXCLUDED)
        return None if excluded else info

    with tarfile.open(dest, "w:gz") as tar:
        for child in sorted(instance.iterdir()):
            tar.add(child, arcname=child.name, filter=keep)


def _tar_repos(repos: Path, dest: Path) -> list[str]:
    """repos/<name>/ with the whole history. Without .git/worktrees, the records of the linked worktrees: the
    worktrees are not in the backup, and a restored repository that still listed them would refuse to check
    their branches out again. Without git's lock files, left only by an operation in progress."""
    def keep(info: tarfile.TarInfo) -> tarfile.TarInfo | None:
        parts = PurePosixPath(info.name).parts
        in_git = len(parts) > 3 and parts[2] == ".git"
        if in_git and (parts[3] == "worktrees" or parts[-1].endswith(".lock")):
            return None
        return info

    names = sorted(p.name for p in repos.iterdir() if p.is_dir())
    with tarfile.open(dest, "w:gz") as tar:
        tar.add(repos, arcname="repos", filter=keep)
    return names


def _members(archive: Path, prefix: str | None = None) -> list[str]:
    """Member names, checked: relative, no '..', and under `prefix` when given."""
    with tarfile.open(archive, "r:gz") as tar:
        names = tar.getnames()
    for name in names:
        parts = PurePosixPath(name).parts
        if name.startswith("/") or ".." in parts or (prefix and parts[:1] != (prefix,)):
            raise ConfigError(f"{archive} contains an unexpected path {name!r}")
    return names


def _extract(archive: Path, dest: Path, prefix: str | None = None) -> None:
    """Extract with the "tar" filter: nothing lands outside `dest` (also not through a link), modes are kept
    (secrets/ stays 0700) and absolute symlinks inside repositories are allowed."""
    if not hasattr(tarfile, "tar_filter"):
        raise ConfigError("this Python has no safe tar extraction (tarfile.tar_filter): use Python 3.11.4 or newer")
    _members(archive, prefix)
    with tarfile.open(archive, "r:gz") as tar:
        tar.extractall(dest, filter="tar")


def _repo_names(archive: Path) -> list[str]:
    return sorted({PurePosixPath(n).parts[1] for n in _members(archive, "repos") if len(PurePosixPath(n).parts) > 1})


def _outside_repos(root: Path, data_dir: Path) -> list[dict[str, str]]:
    """Projects whose repository is not under <data dir>/repos, so not in the backup."""
    try:
        state = load_desired(root, data_dir)
    except (ConfigError, OSError, ValueError):
        return []
    outside = []
    for project in state.projects:
        path = Path(project.repo).expanduser()
        path = (path if path.is_absolute() else data_dir / path).resolve()
        if not within(path, (data_dir / "repos").resolve()):
            outside.append({"project": project.name, "repo": str(path)})
    return outside


def _dirty_worktrees(data_dir: Path) -> list[str]:
    """Linked worktrees of the repositories with changes nobody has committed yet. Codex cannot commit in its
    sandbox, so an agent's work stays in its worktree until the user commits it; worktrees are not in the backup."""
    dirty: list[str] = []
    repos = data_dir / "repos"
    if not repos.is_dir():
        return dirty
    for repo in sorted(p for p in repos.iterdir() if p.is_dir()):
        try:
            listing = git(repo, "worktree", "list", "--porcelain")
        except (GitError, OSError):
            continue
        paths = [line[len("worktree "):] for line in listing.splitlines() if line.startswith("worktree ")]
        for path in paths[1:]:  # the first entry is the repository's own working tree
            try:
                if Path(path).is_dir() and git(path, "status", "--porcelain").strip():
                    dirty.append(path)
            except (GitError, OSError):
                continue
    return dirty


def _hermes_backup(dest: Path, run: Callable[..., subprocess.CompletedProcess]) -> None:
    hermes = shutil.which("hermes")
    if not hermes:
        raise ConfigError("--hermes: the hermes command is not in PATH")
    proc = run([hermes, "backup", "-o", str(dest)], capture_output=True, text=True, errors="replace")
    if proc.returncode != 0 or not dest.is_file():
        detail = ((proc.stdout or "") + (proc.stderr or "")).strip()[-800:]
        raise ConfigError(f"hermes backup failed ({proc.returncode}): {detail}")


def backup(root: Path, data_dir: Path, to: Path, *, company_id: str | None = None, hermes: bool = False,
           helper: Helper | None = None, run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
           now: datetime | None = None) -> dict[str, Any]:
    refuse_docker(root)
    instance = instance_dir(data_dir)
    if not (instance / "config.json").is_file():
        raise ConfigError(f"no Paperclip instance at {instance}: nothing to back up")
    to = to.expanduser().resolve()
    for inner, what in ((root, "the checkout, a public repository"), (data_dir, "the data directory it backs up")):
        if within(to, inner):
            raise ConfigError(f"backup destination {to} is inside {what} ({inner}): use a private place outside it, "
                              "for example an external disk")
    helper = helper or node_helper(root)
    before = helper(["stats", str(instance)])
    if before["activeRuns"]:
        raise ConfigError(f"{before['activeRuns']} agent run(s) are queued, running or waiting to retry: back up when they "
                          "have finished (or pause the agents in Paperclip)")
    stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
    to.mkdir(parents=True, exist_ok=True)
    out = to / f"pagentos-{stamp}"
    out.mkdir(mode=0o700)
    os.chmod(out, 0o700)
    try:
        dump = helper(["backup", str(instance), str(out / ".db")])
        os.replace(dump["backupFile"], out / DB_FILE)
        shutil.rmtree(out / ".db")
        _tar_instance(instance, out / INSTANCE_FILE)
        repos = data_dir / "repos"
        repo_names = _tar_repos(repos, out / REPOS_FILE) if repos.is_dir() else []
        if (data_dir / LOCAL_CONFIG).is_file():
            shutil.copyfile(data_dir / LOCAL_CONFIG, out / LOCAL_CONFIG)
        if hermes:
            _hermes_backup(out / HERMES_FILE, run)
        after = helper(["stats", str(instance)])
        if (after["counts"], after["activeRuns"]) != (before["counts"], before["activeRuns"]):
            raise ConfigError("Paperclip changed while the backup was written (an agent ran or a task was created); the "
                              "partial backup was removed: back up again when no agent is working")
        files = {}
        for path in sorted(out.iterdir()):
            _private(path)
            files[path.name] = {"sha256": _sha256(path), "size": path.stat().st_size}
        manifest = {
            "format": FORMAT,
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "pagentos_version": __version__,
            "paperclip_version": paperclip_version(root),
            "source": {"data_dir": str(data_dir), "instance_dir": str(instance), "company_id": company_id},
            "counts": before["counts"],
            "repos": repo_names,
            "files": files,
        }
        (out / MANIFEST).write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        _private(out / MANIFEST)
    except BaseException:
        shutil.rmtree(out, ignore_errors=True)
        raise
    return {
        "backup": str(out),
        "counts": manifest["counts"],
        "files": {name: meta["size"] for name, meta in files.items()},
        "repos": repo_names,
        "not_included": {
            "repos_outside_data_dir": _outside_repos(root, data_dir),
            # commit or merge what should be kept before moving to another machine
            "worktrees_with_uncommitted_changes": _dirty_worktrees(data_dir),
            "machine_credentials": [".runtime/pagentos.env (board API key)", str(data_dir / "codex-home")],
        },
        "warning": "the backup holds Paperclip's secret master key: keep it private",
    }


def verify_backup(source: Path) -> dict[str, Any]:
    """The manifest of a backup directory, after checking every file against its checksum."""
    path = source / MANIFEST
    if not path.is_file():
        raise ConfigError(f"{source} is not a pagentos backup (no {MANIFEST})")
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        raise ConfigError(f"{path} is not valid JSON") from None
    if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
        raise ConfigError(f"{path}: unsupported backup format {manifest.get('format') if isinstance(manifest, dict) else None!r}")
    files = manifest.get("files") or {}
    for required in (DB_FILE, INSTANCE_FILE):
        if required not in files:
            raise ConfigError(f"{path} lists no {required}")
    for name, meta in files.items():
        if "/" in name or name.startswith("."):
            raise ConfigError(f"{path} lists an unexpected file {name!r}")
        file = source / name
        if not file.is_file():
            raise ConfigError(f"{file} is missing")
        if _sha256(file) != meta.get("sha256"):
            raise ConfigError(f"{file} is damaged: its checksum differs from {MANIFEST}")
    return manifest


def _first_missing(path: Path) -> Path | None:
    """The topmost ancestor of `path` (or `path` itself) that does not exist yet: what a failed restore removes."""
    missing = None
    for candidate in (path, *path.parents):
        if candidate.exists():
            break
        missing = candidate
    return missing


def _rebase_config(path: Path, old_root: str, new_root: Path) -> None:
    """Point the absolute paths of the restored config.json (database, storage, secrets key, logs, backups) at
    the new instance directory.

    The old instance directory can be spelled two ways: as pagentos recorded it (symlinks resolved, e.g.
    /private/var/... on macOS) and as Paperclip wrote it into config.json (the PAPERCLIP_HOME it was given,
    e.g. /var/...). Both are replaced; the config's own spelling is read from the database directory."""
    config = json.loads(path.read_text(encoding="utf-8"))
    roots = {old_root}
    db_dir = (config.get("database") or {}).get("embeddedPostgresDataDir")
    if isinstance(db_dir, str) and PurePosixPath(db_dir).name == "db":
        roots.add(str(PurePosixPath(db_dir).parent))
    ordered = sorted(roots, key=len, reverse=True)

    def fix(value: Any) -> Any:
        if isinstance(value, dict):
            return {k: fix(v) for k, v in value.items()}
        if isinstance(value, list):
            return [fix(v) for v in value]
        if isinstance(value, str):
            for root in ordered:
                if value == root or value.startswith(root + "/"):
                    return str(new_root) + value[len(root):]
        return value

    config = fix(config)
    # restore always puts the database here
    config.setdefault("database", {})["embeddedPostgresDataDir"] = str(new_root / "db")
    path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    _private(path)


def _compare(expected: dict[str, Any], actual: dict[str, Any]) -> tuple[dict[str, dict[str, Any]], list[str]]:
    tables = {t: {"backup": n, "restored": actual.get(t)} for t, n in expected.items()}
    return tables, [t for t, v in tables.items() if v["backup"] != v["restored"]]


def restore(root: Path, source: Path, data_dir: Path, *, helper: Helper | None = None) -> dict[str, Any]:
    """Restore a backup into a data directory without a Paperclip instance. Nothing that exists is overwritten."""
    refuse_docker(root)
    source = source.expanduser().resolve()
    manifest = verify_backup(source)
    installed = paperclip_version(root)
    if _version_key(manifest.get("paperclip_version", "")) > _version_key(installed):
        raise ConfigError(f"the backup comes from Paperclip {manifest['paperclip_version']}, newer than the installed "
                          f"{installed}: update this checkout (git pull, scripts/paperclip.sh install) first")
    files = manifest["files"]
    instance = instance_dir(data_dir)
    repo_names = _repo_names(source / REPOS_FILE) if REPOS_FILE in files else []
    targets = [instance, *(data_dir / "repos" / n for n in repo_names)]
    if LOCAL_CONFIG in files:
        targets.append(data_dir / LOCAL_CONFIG)
    existing = [str(t) for t in targets if t.exists() or t.is_symlink()]
    if existing:
        raise ConfigError("restore only creates what does not exist yet, and these exist: " + ", ".join(existing)
                          + ". Restore into another data directory (--data-dir), or move them away first")
    helper = helper or node_helper(root)
    created = [m for m in (_first_missing(t) for t in targets) if m is not None]
    try:
        instance.mkdir(parents=True)
        for parent in (data_dir, data_dir / "paperclip"):
            os.chmod(parent, 0o700)
        restored = helper(["restore", str(source / DB_FILE), str(instance / "db")])
        tables, mismatches = _compare(manifest.get("counts") or {}, restored["counts"])
        if mismatches:
            raise ConfigError(f"the restored database differs from the backup in {', '.join(mismatches)}: {tables}")
        _extract(source / INSTANCE_FILE, instance)
        missing = [name for name in INSTANCE_REQUIRED if not (instance / name).is_file()]
        if missing:
            raise ConfigError(f"{source / INSTANCE_FILE} lacks {', '.join(missing)}")
        _rebase_config(instance / "config.json", manifest["source"]["instance_dir"], instance)
        if repo_names:
            _extract(source / REPOS_FILE, data_dir, prefix="repos")
        if LOCAL_CONFIG in files:
            shutil.copyfile(source / LOCAL_CONFIG, data_dir / LOCAL_CONFIG)
            _private(data_dir / LOCAL_CONFIG)
    except BaseException:
        # Only what this restore created: every target was checked not to exist above.
        for path in created:
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path, ignore_errors=True)
            else:
                path.unlink(missing_ok=True)
        raise
    config = json.loads((instance / "config.json").read_text(encoding="utf-8"))
    port = (config.get("server") or {}).get("port") or 3100
    hermes_zip = source / HERMES_FILE if HERMES_FILE in files else None
    next_steps = [
        "scripts/paperclip.sh start",
        "bin/pagentos board-login  # approve in the browser, signed in with your account from the old machine",
        "bin/pagentos apply  # binds the projects, the codex binary and the instructions to this machine",
    ]
    if hermes_zip:
        next_steps += [f"hermes import {hermes_zip}  # replaces this machine's ~/.hermes with the backup",
                       "hermes mcp test paperclip"]
    next_steps.append("scripts/paperclip.sh stop  # on the old machine: two machines must not work on the same tasks, "
                      "and Hermes there would replay the same MCP refresh token")
    return {
        "data_dir": str(data_dir),
        "instance_dir": str(instance),
        "backup_created_at": manifest.get("created_at"),
        "counts": restored["counts"],
        "repos": repo_names,
        "pagentos_yaml": LOCAL_CONFIG in files,
        "hermes_backup": str(hermes_zip) if hermes_zip else None,
        "api_url": f"http://127.0.0.1:{port}",
        "company_id": (manifest.get("source") or {}).get("company_id"),
        "next_steps": next_steps,
    }


def _check_archives(source: Path, files: dict[str, Any], tmp: Path) -> dict[str, Any]:
    report: dict[str, Any] = {}
    _extract(source / INSTANCE_FILE, tmp / "instance")
    missing = [name for name in INSTANCE_REQUIRED if not (tmp / "instance" / name).is_file()]
    report["instance"] = {"ok": not missing, "missing": missing}
    if REPOS_FILE in files:
        _extract(source / REPOS_FILE, tmp, prefix="repos")
        repos = []
        for name in _repo_names(source / REPOS_FILE):
            repo = tmp / "repos" / name
            try:
                git(repo, "fsck", "--connectivity-only", "--no-progress", timeout=600)
                branches = len(git(repo, "for-each-ref", "--format=%(refname)", "refs/heads").split())
                repos.append({"name": name, "ok": True, "branches": branches})
            except (GitError, OSError) as exc:
                repos.append({"name": name, "ok": False, "error": str(exc)})
        report["repos"] = repos
    if HERMES_FILE in files:
        try:
            with zipfile.ZipFile(source / HERMES_FILE) as zf:
                bad = zf.testzip()
            report["hermes"] = {"ok": bad is None, **({"damaged_member": bad} if bad else {})}
        except zipfile.BadZipFile as exc:
            report["hermes"] = {"ok": False, "error": str(exc)}
    return report


def drill(root: Path, source: Path, *, helper: Helper | None = None) -> dict[str, Any]:
    """Prove that a backup restores, without touching the running instance: the database goes into a temporary
    PostgreSQL on a temporary port, the archives into a temporary directory; both are removed afterwards."""
    source = source.expanduser().resolve()
    manifest = verify_backup(source)
    helper = helper or node_helper(root)
    restored = helper(["drill", str(source / DB_FILE)])
    tables, mismatches = _compare(manifest.get("counts") or {}, restored["counts"])
    with tempfile.TemporaryDirectory(prefix="pagentos-drill-") as tmp:
        archives = _check_archives(source, manifest["files"], Path(tmp))
    archives_ok = archives["instance"]["ok"] and all(r["ok"] for r in archives.get("repos", [])) \
        and archives.get("hermes", {"ok": True})["ok"]
    return {
        "ok": not mismatches and archives_ok,
        "backup": str(source),
        "backup_created_at": manifest.get("created_at"),
        "paperclip_version": manifest.get("paperclip_version"),
        "tables": tables,
        "mismatches": mismatches,
        "restore_seconds": restored.get("restoreSeconds"),
        "archives": archives,
    }
