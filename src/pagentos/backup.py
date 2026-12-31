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

Two deployments (https://github.com/GGGxie/PAgentOS/issues/42):

- Host install (Mac): the instance is <data dir>/paperclip/instances/pagentos, and scripts/paperclip-db.mjs runs
  with this checkout's Node and Paperclip packages.
- Docker deployment of deploy/docker (Linux dev machine): the instance is in the Docker volume <container>-data
  (/paperclip/instances/default in the container). Its configuration comes from environment variables, so there
  is no config.json, and the signing secrets are in deploy/docker/paperclip.env; the backup carries them as the
  instance's .env, where a host install keeps them. The host cannot run Node 24 (glibc 2.17), so the helper runs
  in the official image: docker exec into the running container to back up the database, a one-off container
  without network for drill and restore. The instance files are read with tar in the container.

The manifest records the deployment a backup comes from, and a backup restores into either deployment. Into the
Docker deployment, config.json is left out (the container is configured by environment variables) and the signing
secrets go to deploy/docker/paperclip.env; into a host install, a backup of the Docker deployment gets a config.json
for the new instance directory. Paths the database keeps from the old machine (repositories, codex, managed
instructions) are bound to the new ones by `bin/pagentos apply`.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import secrets
import shutil
import subprocess
import tarfile
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import IO, Any, Callable

import yaml

from . import __version__
from .config import COMPOSE_ENV, ConfigError, docker_data_dir, parse_env_file, parse_env_text, within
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
# What a restored instance cannot start without, per deployment.
INSTANCE_REQUIRED = {"host": ("config.json", ".env", "secrets/master.key"), "docker": (".env", "secrets/master.key")}
DOCKER_ISSUE = "https://github.com/GGGxie/PAgentOS/issues/42"
# The helper runs with a fixed PATH: pg_dump and psql of the user's PATH must not decide how the database is dumped.
HELPER_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"

# The Docker deployment (deploy/docker/docker-compose.yml, ghcr.io/paperclipai/paperclip)
COMPOSE_DIR = Path("deploy") / "docker"
DOCKER_INSTANCE = "/paperclip/instances/default"
# The image carries @paperclipai/db as TypeScript sources; tsx, a dependency of that package, loads them
DOCKER_DB_PACKAGE = "/app/packages/db"
DOCKER_NODE = ("node", "--import", "tsx", "--input-type=module", "-")
DOCKER_ENTRYPOINT = "/usr/local/bin/pagentos-entrypoint.sh"
# The image's own entrypoint, as in docker-compose.yml: it maps the node user to USER_UID/USER_GID and runs the
# command as node (PostgreSQL's initdb refuses to run as root)
DOCKER_IMAGE_ENTRYPOINT = ("/usr/bin/tini", "-s", "--", "docker-entrypoint.sh")
DOCKER_BACKUP_MOUNT = "/pagentos-backup"
# deploy/docker/paperclip.env (scripts/docker-setup.sh). A host install keeps them in the instance's .env.
SIGNING_SECRETS = ("BETTER_AUTH_SECRET", "PAPERCLIP_TOOL_ACTION_SIGNING_SECRET", "PAPERCLIP_AGENT_JWT_SECRET")
SECRETS_HEADER = ("# Written by scripts/docker-setup.sh or restored by bin/pagentos restore: Paperclip signing secrets. "
                  "Keep mode 600; never commit or share.\n"
                  "# Keep them unchanged: a new BETTER_AUTH_SECRET signs everyone out, a new agent JWT secret ends running "
                  "agent tokens.\n")

Helper = Callable[[list[str]], dict[str, Any]]
Runner = Callable[..., subprocess.CompletedProcess]


def instance_dir(data_dir: Path) -> Path:
    """The Paperclip instance of a host install (scripts/paperclip.sh: PAPERCLIP_HOME=<data dir>/paperclip)."""
    return data_dir / "paperclip" / "instances" / INSTANCE_ID


def paperclip_version(root: Path) -> str:
    package = json.loads((root / "deploy" / "paperclip" / "package.json").read_text(encoding="utf-8"))
    return package["dependencies"]["paperclipai"]


def _version_key(version: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", version))


def _release(text: str | None) -> str | None:
    """2026.1221.0 out of an image reference or a build version such as v2026.1221.0-0-gf5ed6c430."""
    match = re.search(r"\d{4}\.\d{3,4}\.\d+", text or "")
    return match.group(0) if match else None


def _helper_result(proc: subprocess.CompletedProcess, command: str) -> dict[str, Any]:
    """The JSON document scripts/paperclip-db.mjs prints as its last line."""
    lines = (proc.stdout or "").strip().splitlines()
    try:
        out = json.loads(lines[-1])
    except (IndexError, ValueError):
        detail = (proc.stderr or proc.stdout or "").strip()[-800:]
        raise ConfigError(f"scripts/paperclip-db.mjs {command} failed ({proc.returncode}): {detail}") from None
    if not isinstance(out, dict) or not out.get("ok"):
        message = (out.get("error") or {}).get("message") if isinstance(out, dict) else out
        raise ConfigError(f"scripts/paperclip-db.mjs {command}: {message}")
    return out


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
        return _helper_result(proc, args[0])

    return run


class Host:
    """Host install: the instance is in the data directory, the helper runs with this checkout's Node."""

    kind = "host"

    def __init__(self, root: Path, data_dir: Path, helper: Helper | None = None):
        self.root, self.data_dir, self._helper = root, data_dir, helper
        self.instance = instance_dir(data_dir)

    @property
    def helper(self) -> Helper:
        if self._helper is None:
            self._helper = node_helper(self.root)
        return self._helper

    def source(self) -> dict[str, Any]:
        return {"data_dir": str(self.data_dir), "instance_dir": str(self.instance)}

    def version(self) -> str:
        """The Paperclip this checkout installs (scripts/paperclip.sh install, checked by check-install)."""
        return paperclip_version(self.root)

    def require_instance(self) -> None:
        if not (self.instance / "config.json").is_file():
            raise ConfigError(f"no Paperclip instance at {self.instance}: nothing to back up")

    def stats(self) -> dict[str, Any]:
        return self.helper(["stats", str(self.instance)])

    def dump_database(self, dest: Path) -> None:
        tmp = dest.parent / ".db"
        dump = self.helper(["backup", str(self.instance), str(tmp)])
        os.replace(dump["backupFile"], dest)
        shutil.rmtree(tmp)

    def archive_instance(self, dest: Path) -> list[str]:
        _tar_instance(self.instance, dest)
        return []

    def hermes_backup(self, dest: Path, run: Runner) -> None:
        _hermes_backup(dest, run)

    def drill_database(self, db_file: Path) -> dict[str, Any]:
        return self.helper(["drill", str(db_file)])


class Docker:
    """The Docker deployment of deploy/docker. The instance is in a Docker volume and Node runs only in the image."""

    kind = "docker"

    def __init__(self, root: Path, data_dir: Path | None = None, *, run: Runner = subprocess.run):
        values = parse_env_file(root / COMPOSE_ENV)
        missing = [key for key in ("PAGENTOS_CONTAINER", "PAGENTOS_UID", "PAGENTOS_GID") if not values.get(key)]
        if missing:
            raise ConfigError(f"{root / COMPOSE_ENV} lacks {', '.join(missing)}: run scripts/docker-setup.sh")
        self.root, self.run = root, run
        self.data_dir = data_dir or docker_data_dir(root)
        self.container = values["PAGENTOS_CONTAINER"]
        self.volume = f"{self.container}-data"  # docker-compose.yml: volumes.paperclip-data.name
        # docker-compose 1.18 labels the volume with the project name reduced to letters and digits
        self.project = re.sub(r"[^a-z0-9]", "", values.get("COMPOSE_PROJECT_NAME", "").lower())
        self.uid, self.gid = values["PAGENTOS_UID"], values["PAGENTOS_GID"]
        self.port = values.get("PAGENTOS_PORT") or "3100"
        self.secrets_file = root / COMPOSE_DIR / "paperclip.env"
        self.instance = DOCKER_INSTANCE
        self._image: str | None = None

    # -- docker ------------------------------------------------------------------------------

    @property
    def image(self) -> str:
        """The image docker-compose.yml pins: the Paperclip version of this checkout."""
        if self._image is None:
            compose = self.root / COMPOSE_DIR / "docker-compose.yml"
            try:
                image = yaml.safe_load(compose.read_text(encoding="utf-8"))["services"]["paperclip"]["image"]
            except (OSError, KeyError, TypeError, yaml.YAMLError):
                image = None
            if not isinstance(image, str) or not image:
                raise ConfigError(f"no services.paperclip.image in {compose}")
            self._image = image
        return self._image

    def _docker(self, args: list[str], *, what: str, check: bool = True, **kw: Any) -> subprocess.CompletedProcess:
        if "stdout" not in kw and "stderr" not in kw:
            kw["capture_output"] = True
        try:
            proc = self.run(["docker", *args], **kw)
        except FileNotFoundError:
            raise ConfigError("docker is not installed") from None
        if check and proc.returncode != 0:
            err = proc.stderr.decode(errors="replace") if isinstance(proc.stderr, bytes) else (proc.stderr or "")
            raise ConfigError(f"{what} failed (docker {args[0]}, exit {proc.returncode}): {err.strip()[-800:]}")
        return proc

    def _exists(self, *args: str) -> bool:
        return self._docker([*args], what="docker inspect", check=False).returncode == 0

    def running(self) -> bool:
        proc = self._docker(["inspect", "--format", "{{.State.Running}}", self.container], what="docker inspect",
                            check=False, text=True)
        return proc.returncode == 0 and proc.stdout.strip() == "true"

    def require_running(self) -> None:
        if not self.running():
            raise ConfigError(f"Paperclip's container {self.container} is not running: start it "
                              "(cd deploy/docker && docker-compose up -d)")

    def _script(self) -> str:
        return (self.root / "scripts" / "paperclip-db.mjs").read_text(encoding="utf-8")

    def helper_in_container(self, args: list[str]) -> dict[str, Any]:
        """scripts/paperclip-db.mjs in the running container: the database only listens inside it."""
        self.require_running()
        proc = self._docker(["exec", "-i", "-u", "node", "-w", DOCKER_DB_PACKAGE,
                             "-e", f"PAGENTOS_PAPERCLIP_DB={DOCKER_DB_PACKAGE}", self.container, *DOCKER_NODE, *args],
                            what=f"scripts/paperclip-db.mjs {args[0]}", check=False,
                            input=self._script(), text=True, errors="replace")
        return _helper_result(proc, args[0])

    def _one_off(self, mounts: list[str], command: list[str], **kw: Any) -> subprocess.CompletedProcess:
        """A new container of the pinned image, without network, through the same entrypoints as docker-compose.yml."""
        argv = ["run", "--rm", "-i", "--network", "none", "--entrypoint", DOCKER_ENTRYPOINT,
                "-v", f"{self.root / COMPOSE_DIR / 'pagentos-entrypoint.sh'}:{DOCKER_ENTRYPOINT}:ro",
                "-e", f"USER_UID={self.uid}", "-e", f"USER_GID={self.gid}",
                "-e", f"PAGENTOS_PAPERCLIP_DB={DOCKER_DB_PACKAGE}", "-w", DOCKER_DB_PACKAGE]
        for mount in mounts:
            argv += ["-v", mount]
        return self._docker([*argv, self.image, *DOCKER_IMAGE_ENTRYPOINT, *command], check=False, **kw)

    def helper_one_off(self, args: list[str], mounts: list[str]) -> dict[str, Any]:
        proc = self._one_off(mounts, [*DOCKER_NODE, *args], what=f"scripts/paperclip-db.mjs {args[0]}",
                             input=self._script(), text=True, errors="replace")
        return _helper_result(proc, args[0])

    @staticmethod
    def _bind(path: Path, target: str, mode: str = "ro") -> str:
        if ":" in str(path):
            raise ConfigError(f"{path}: a path with ':' cannot be mounted into a container")
        return f"{path}:{target}:{mode}"

    # -- backup ------------------------------------------------------------------------------

    def source(self) -> dict[str, Any]:
        return {"data_dir": str(self.data_dir), "instance_dir": self.instance, "container": self.container,
                "volume": self.volume}

    def _build_version(self, *target: str) -> str | None:
        proc = self._docker([*target[:-1], "inspect", "--format", "{{range .Config.Env}}{{println .}}{{end}}", target[-1]],
                            what="docker inspect", check=False, text=True)
        if proc.returncode != 0:
            return None
        build = next((line.partition("=")[2] for line in proc.stdout.splitlines()
                      if line.startswith("PAPERCLIP_BUILD_VERSION=")), None)
        return _release(build)

    def version(self) -> str:
        """The Paperclip that owns the data: the existing container's image, else the image docker-compose.yml pins.
        Not deploy/paperclip/package.json: after the compose image alone was changed, the database already has the
        newer schema (2026-12-31: an in-place upgrade to 2026.1221.0 with package.json still at 2026.1117.0)."""
        version = (self._build_version("container", self.container) if self.container_exists() else None) \
            or self._build_version("image", self.image) or _release(self.image)
        if not version:
            raise ConfigError(f"cannot tell the Paperclip version of {self.container} or {self.image}")
        return version

    def require_instance(self) -> None:
        self.require_running()

    def stats(self) -> dict[str, Any]:
        return self.helper_in_container(["stats", self.instance])

    def dump_database(self, dest: Path) -> None:
        tmp = f"/tmp/pagentos-backup-{secrets.token_hex(4)}"
        try:
            dump = self.helper_in_container(["backup", self.instance, tmp])
            self._docker(["cp", f"{self.container}:{dump['backupFile']}", str(dest)],
                         what="copying the database backup out of the container")
        finally:
            self._docker(["exec", self.container, "rm", "-rf", tmp], what="cleanup", check=False)

    def signing_secrets(self) -> str:
        """The signing secrets of deploy/docker/paperclip.env, as the .env of a host install would hold them."""
        values = parse_env_file(self.secrets_file)
        missing = [key for key in SIGNING_SECRETS if not values.get(key)]
        if missing:
            raise ConfigError(f"{self.secrets_file} lacks {', '.join(missing)}: it holds the signing secrets of this "
                              "Paperclip (scripts/docker-setup.sh)")
        return "".join(f"{key}={values[key]}\n" for key in SIGNING_SECRETS)

    def archive_instance(self, dest: Path) -> list[str]:
        """The instance files, read with tar in the container (the volume belongs to root on the host), and the
        signing secrets as .env."""
        self.require_running()
        env = self.signing_secrets()
        with tempfile.TemporaryDirectory(prefix="pagentos-instance-") as tmp:
            raw = Path(tmp) / "instance.tar.gz"
            with raw.open("wb") as fh:
                proc = self._docker(["exec", "-u", "node", self.container, "tar", "-C", self.instance, "-czf", "-",
                                     *(f"--exclude=./{name}" for name in INSTANCE_EXCLUDED), "."],
                                    what="reading the instance files", check=False, stdout=fh, stderr=subprocess.PIPE)
            err = (proc.stderr or b"").decode(errors="replace").strip()
            # GNU tar: 1 means "some files differ" (changed while it read them, e.g. a log); the backup stays usable
            if proc.returncode not in (0, 1):
                raise ConfigError(f"reading the instance files in {self.container} failed (tar exit {proc.returncode}): "
                                  f"{err[-800:]}")
            with raw.open("rb") as src:
                repack_instance(src, dest, env)
        return [f"tar: {line}" for line in err.splitlines()] if proc.returncode == 1 else []

    def hermes_backup(self, dest: Path, run: Runner) -> None:
        """`hermes backup` in the Hermes container of deploy/hermes (#52). Without deploy/hermes/.env, a Hermes
        installed on the host."""
        hermes = parse_env_file(self.root / "deploy" / "hermes" / ".env").get("PAGENTOS_HERMES_CONTAINER")
        if not hermes:
            _hermes_backup(dest, run)
            return
        proc = self._docker(["inspect", "--format", "{{.State.Running}}", hermes], what="docker inspect", check=False,
                            text=True)
        if proc.returncode != 0 or proc.stdout.strip() != "true":
            raise ConfigError(f"--hermes: Hermes's container {hermes} is not running (cd deploy/hermes && docker-compose up -d)")
        tmp = f"/tmp/pagentos-hermes-backup-{secrets.token_hex(4)}.zip"
        try:
            # -k 0: hermes backup would otherwise delete older hermes-backup-*.zip files next to the output
            self._docker(["exec", hermes, "hermes", "backup", "-o", tmp, "-k", "0"], what="hermes backup", text=True,
                         errors="replace")
            self._docker(["cp", f"{hermes}:{tmp}", str(dest)], what="copying the Hermes backup out of its container")
        finally:
            self._docker(["exec", hermes, "rm", "-f", tmp], what="cleanup", check=False)
        if not dest.is_file():
            raise ConfigError(f"hermes backup in {hermes} wrote no {tmp}")

    # -- drill and restore -------------------------------------------------------------------

    def drill_database(self, db_file: Path) -> dict[str, Any]:
        target = f"{DOCKER_BACKUP_MOUNT}/{DB_FILE}"
        return self.helper_one_off(["drill", target], [self._bind(db_file, target)])

    def volume_exists(self) -> bool:
        return self._exists("volume", "inspect", self.volume)

    def container_exists(self) -> bool:
        return self._exists("container", "inspect", self.container)

    def create_volume(self) -> None:
        self._docker(["volume", "create", "--label", f"com.docker.compose.project={self.project}",
                      "--label", f"com.docker.compose.volume={self.volume}", self.volume], what="docker volume create")

    def remove_volume(self) -> None:
        self._docker(["volume", "rm", self.volume], what="docker volume rm", check=False)

    def restore_database(self, db_file: Path) -> dict[str, Any]:
        target = f"{DOCKER_BACKUP_MOUNT}/{DB_FILE}"
        return self.helper_one_off(["restore", target, f"{self.instance}/db"],
                                   [f"{self.volume}:/paperclip", self._bind(db_file, target)])

    def extract_instance(self, archive: Path, skip: tuple[str, ...]) -> None:
        """Unpack the instance files into the volume as the node user, without the top-level names in `skip`."""
        with tempfile.TemporaryDirectory(prefix="pagentos-instance-") as tmp:
            filtered = Path(tmp) / "instance.tar.gz"
            with tarfile.open(archive, "r:gz") as src, tarfile.open(filtered, "w:gz") as out:
                for member in src:
                    parts = PurePosixPath(member.name).parts
                    if parts and parts[0] in skip:
                        continue
                    out.addfile(member, src.extractfile(member) if member.isreg() else None)
            with filtered.open("rb") as fh:
                # the entrypoints log to stdout: keep it out of this command's JSON
                proc = self._one_off([f"{self.volume}:/paperclip"],
                                     ["tar", "-C", self.instance, "-xzf", "-", "--no-same-owner"],
                                     what="unpacking the instance files", stdin=fh, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE)
        if proc.returncode != 0:
            raise ConfigError(f"unpacking the instance files into {self.volume} failed (tar exit {proc.returncode}): "
                              f"{(proc.stderr or b'').decode(errors='replace').strip()[-800:]}")

    def write_signing_secrets(self, env_text: str, stamp: str) -> str | None:
        """deploy/docker/paperclip.env with the backup's secrets. A different existing file is kept next to it;
        returns its path."""
        restored = {k: v for k, v in parse_env_text(env_text).items() if k in SIGNING_SECRETS and v}
        # A host install's .env has no BETTER_AUTH_SECRET: Paperclip then signs logins with the agent JWT secret
        # (server/src/auth/better-auth.ts). Keep that, so that its sessions and tokens stay valid here.
        if "BETTER_AUTH_SECRET" not in restored and "PAPERCLIP_AGENT_JWT_SECRET" in restored:
            restored["BETTER_AUTH_SECRET"] = restored["PAPERCLIP_AGENT_JWT_SECRET"]
        current = parse_env_file(self.secrets_file)
        merged = {key: restored.get(key) or current.get(key) or secrets.token_hex(32) for key in SIGNING_SECRETS}
        if self.secrets_file.is_file() and all(current.get(k) == v for k, v in merged.items()):
            return None
        kept = None
        if self.secrets_file.is_file():
            kept = self.secrets_file.with_name(f"paperclip.env.bak-{stamp}")
            shutil.copyfile(self.secrets_file, kept)
            _private(kept)
        _write_private(self.secrets_file, SECRETS_HEADER + "".join(f"{k}={v}\n" for k, v in merged.items()))
        return str(kept) if kept else None


def deployment(root: Path, data_dir: Path | None = None, helper: Helper | None = None) -> Host | Docker:
    """This checkout's deployment: Docker when scripts/docker-setup.sh wrote deploy/docker/.env. A helper given by a
    caller (the tests) stands for the host install's Node."""
    if helper is None and docker_data_dir(root) is not None:
        return Docker(root, data_dir)
    return Host(root, data_dir or Path(), helper)


def _write_private(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)
    os.chmod(path, 0o600)


def repack_instance(stream: IO[bytes], dest: Path, env_text: str) -> None:
    """Rewrite a tar.gz of the instance read with `tar -C <instance> -czf - .` the way a host install's backup
    names its members (config.json, secrets/master.key, without "./"), and add `env_text` as .env."""
    def strip(name: str) -> str:
        return name[2:] if name.startswith("./") else name

    with tarfile.open(fileobj=stream, mode="r|gz") as src, tarfile.open(dest, "w:gz") as out:
        for member in src:
            name = strip(member.name)
            if name in ("", ".", ".env"):
                continue
            member.name = name
            if member.islnk():
                member.linkname = strip(member.linkname)
            out.addfile(member, src.extractfile(member) if member.isreg() else None)
        data = env_text.encode("utf-8")
        info = tarfile.TarInfo(".env")
        info.size, info.mode, info.mtime = len(data), 0o600, int(datetime.now().timestamp())
        out.addfile(info, io.BytesIO(data))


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


def _active_runs_message(stats: dict[str, Any]) -> str:
    details = stats.get("activeRunDetails") or []
    listed = ", ".join(f"{d.get('agent') or 'an agent'} {d.get('status')}"
                       + (" (agent paused)" if d.get("agentStatus") == "paused" else "") for d in details)
    message = (f"{stats['activeRuns']} agent run(s) are queued, running or waiting to retry"
               + (f" ({listed})" if listed else "") + ": back up when they have finished, or cancel them in Paperclip")
    if any(d.get("status") == "queued" and d.get("agentStatus") == "paused" for d in details):
        message += ". A queued run of a paused agent does not start until the agent is resumed"
    return message


def backup(root: Path, data_dir: Path, to: Path, *, company_id: str | None = None, hermes: bool = False,
           helper: Helper | None = None, dep: Host | Docker | None = None, run: Runner = subprocess.run,
           now: datetime | None = None) -> dict[str, Any]:
    dep = dep or deployment(root, data_dir, helper)
    to = to.expanduser().resolve()
    for inner, what in ((root, "the checkout, a public repository"), (data_dir, "the data directory it backs up")):
        if within(to, inner):
            raise ConfigError(f"backup destination {to} is inside {what} ({inner}): use a private place outside it, "
                              "for example an external disk")
    dep.require_instance()
    before = dep.stats()
    if before["activeRuns"]:
        raise ConfigError(_active_runs_message(before))
    stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
    to.mkdir(parents=True, exist_ok=True)
    out = to / f"pagentos-{stamp}"
    out.mkdir(mode=0o700)
    os.chmod(out, 0o700)
    try:
        dep.dump_database(out / DB_FILE)
        warnings = dep.archive_instance(out / INSTANCE_FILE)
        repos = data_dir / "repos"
        repo_names = _tar_repos(repos, out / REPOS_FILE) if repos.is_dir() else []
        if (data_dir / LOCAL_CONFIG).is_file():
            shutil.copyfile(data_dir / LOCAL_CONFIG, out / LOCAL_CONFIG)
        if hermes:
            dep.hermes_backup(out / HERMES_FILE, run)
        after = dep.stats()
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
            "paperclip_version": dep.version(),
            "deployment": dep.kind,
            "source": {**dep.source(), "company_id": company_id},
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
        "deployment": dep.kind,
        "counts": manifest["counts"],
        "files": {name: meta["size"] for name, meta in files.items()},
        "repos": repo_names,
        **({"warnings": warnings} if warnings else {}),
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
    if _source_deployment(manifest) not in INSTANCE_REQUIRED:
        raise ConfigError(f"{path}: unknown deployment {manifest.get('deployment')!r}")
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


def host_config(instance: Path, port: int = 3100) -> dict[str, Any]:
    """config.json of a host install for an instance that comes from the Docker deployment: the layout
    `paperclipai onboard` writes (2026.1117.0), authenticated on the loopback address as scripts/paperclip.sh runs it;
    scripts/paperclip.sh start persists another PORT the same way as on any instance."""
    return {
        "$meta": {"version": 1, "updatedAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                  "source": "configure"},
        "database": {"mode": "embedded-postgres", "embeddedPostgresDataDir": str(instance / "db"),
                     "embeddedPostgresPort": 54329,
                     "backup": {"enabled": True, "intervalMinutes": 60, "retentionDays": 30,
                                "dir": str(instance / "data" / "backups")}},
        "logging": {"mode": "file", "logDir": str(instance / "logs")},
        "server": {"deploymentMode": "authenticated", "exposure": "private", "bind": "loopback", "host": "127.0.0.1",
                   "port": port, "allowedHostnames": ["127.0.0.1"], "serveUi": True},
        "telemetry": {"enabled": False},
        "updates": {"checkEnabled": True},
        "auth": {"baseUrlMode": "explicit", "disableSignUp": False, "publicBaseUrl": f"http://localhost:{port}"},
        "storage": {"provider": "local_disk", "localDisk": {"baseDir": str(instance / "data" / "storage")},
                    "s3": {"bucket": "paperclip", "region": "us-east-1", "prefix": "", "forcePathStyle": False}},
        "secrets": {"provider": "local_encrypted", "strictMode": False,
                    "localEncrypted": {"keyFilePath": str(instance / "secrets" / "master.key")}},
    }


def _compare(expected: dict[str, Any], actual: dict[str, Any]) -> tuple[dict[str, dict[str, Any]], list[str]]:
    tables = {t: {"backup": n, "restored": actual.get(t)} for t, n in expected.items()}
    return tables, [t for t, v in tables.items() if v["backup"] != v["restored"]]


def _source_deployment(manifest: dict[str, Any]) -> str:
    """The deployment a backup comes from; backups written before the Docker deployment had them are host installs."""
    return manifest.get("deployment") or "host"


def _read_member(archive: Path, name: str) -> str:
    with tarfile.open(archive, "r:gz") as tar:
        member = next((m for m in tar.getmembers() if PurePosixPath(m.name).as_posix() == name and m.isreg()), None)
        fh = tar.extractfile(member) if member else None
        if fh is None:
            raise ConfigError(f"{archive} lacks {name}")
        return fh.read().decode("utf-8")


def _remove_created(paths: list[Path]) -> None:
    """Only what a restore created: every target was checked not to exist before."""
    for path in paths:
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path, ignore_errors=True)
        else:
            path.unlink(missing_ok=True)


def restore(root: Path, source: Path, data_dir: Path, *, helper: Helper | None = None, dep: Host | Docker | None = None,
            now: datetime | None = None) -> dict[str, Any]:
    """Restore a backup into a data directory without a Paperclip instance. Nothing that exists is overwritten."""
    source = source.expanduser().resolve()
    manifest = verify_backup(source)
    dep = dep or deployment(root, data_dir, helper)
    installed = dep.version()
    if _version_key(manifest.get("paperclip_version", "")) > _version_key(installed):
        raise ConfigError(f"the backup comes from Paperclip {manifest['paperclip_version']}, newer than the installed "
                          f"{installed}: update this checkout first (git pull; scripts/paperclip.sh install on a host "
                          "install)")
    kind = _source_deployment(manifest)
    if isinstance(dep, Docker):
        return _restore_docker(source, manifest, data_dir, dep, now=now)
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
    helper = dep.helper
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
        missing = [name for name in INSTANCE_REQUIRED[kind] if not (instance / name).is_file()]
        if missing:
            raise ConfigError(f"{source / INSTANCE_FILE} lacks {', '.join(missing)}")
        if kind == "docker":
            # The container was configured by environment variables: write the config.json a host install needs
            _write_private(instance / "config.json", json.dumps(host_config(instance), indent=2) + "\n")
        else:
            _rebase_config(instance / "config.json", manifest["source"]["instance_dir"], instance)
        _restore_data_dir_files(source, files, data_dir, repo_names)
    except BaseException:
        _remove_created(created)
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
        "deployment": "host",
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


def _restore_data_dir_files(source: Path, files: dict[str, Any], data_dir: Path, repo_names: list[str]) -> None:
    if repo_names:
        _extract(source / REPOS_FILE, data_dir, prefix="repos")
    if LOCAL_CONFIG in files:
        shutil.copyfile(source / LOCAL_CONFIG, data_dir / LOCAL_CONFIG)
        _private(data_dir / LOCAL_CONFIG)


def _restore_docker(source: Path, manifest: dict[str, Any], data_dir: Path, dep: Docker, *,
                    now: datetime | None = None) -> dict[str, Any]:
    """A backup of the Docker deployment into a new Docker volume, before the container is created: the database
    and the instance files through one-off containers of the pinned image, the signing secrets into
    deploy/docker/paperclip.env, the repositories and pagentos.yaml into the data directory."""
    files = manifest["files"]
    repo_names = _repo_names(source / REPOS_FILE) if REPOS_FILE in files else []
    targets = [data_dir / "repos" / n for n in repo_names]
    if LOCAL_CONFIG in files:
        targets.append(data_dir / LOCAL_CONFIG)
    existing = [str(t) for t in targets if t.exists() or t.is_symlink()]
    if dep.container_exists():
        existing.append(f"the container {dep.container}")
    if dep.volume_exists():
        existing.append(f"the Docker volume {dep.volume}")
    if existing:
        raise ConfigError("restore only creates what does not exist yet, and these exist: " + ", ".join(existing)
                          + ". Move them away first; remove a container or volume only when you are sure its Paperclip "
                          "is not needed")
    members = {PurePosixPath(name).as_posix() for name in _members(source / INSTANCE_FILE)}
    missing = [name for name in INSTANCE_REQUIRED["docker"] if name not in members]
    if missing:
        raise ConfigError(f"{source / INSTANCE_FILE} lacks {', '.join(missing)}")
    env_text = _read_member(source / INSTANCE_FILE, ".env")
    created = [m for m in (_first_missing(t) for t in targets) if m is not None]
    volume_created = False
    try:
        dep.create_volume()
        volume_created = True
        restored = dep.restore_database(source / DB_FILE)
        tables, mismatches = _compare(manifest.get("counts") or {}, restored["counts"])
        if mismatches:
            raise ConfigError(f"the restored database differs from the backup in {', '.join(mismatches)}: {tables}")
        # The container is configured by environment variables; .env goes to deploy/docker/paperclip.env
        dep.extract_instance(source / INSTANCE_FILE, skip=("config.json", ".env"))
        _restore_data_dir_files(source, files, data_dir, repo_names)
        kept = dep.write_signing_secrets(env_text, (now or datetime.now()).strftime("%Y%m%d-%H%M%S"))
    except BaseException:
        if volume_created:
            dep.remove_volume()
        _remove_created(created)
        raise
    hermes_zip = source / HERMES_FILE if HERMES_FILE in files else None
    next_steps = [
        "cd deploy/docker && docker-compose up -d",
        "bin/pagentos board-login  # approve in the browser, signed in with your account from the old machine",
        "bin/pagentos apply  # binds the projects, the codex binary and the instructions to this machine",
    ]
    if hermes_zip:
        hermes = parse_env_file(dep.root / "deploy" / "hermes" / ".env").get("PAGENTOS_HERMES_CONTAINER") \
            or "<Hermes container>"
        # docker cp makes the file root's; hermes import refuses while the gateway owns the Hermes home, and a stopped
        # gateway comes back with the container (scripts/setup.sh --restore does the same)
        next_steps += [f"docker cp {hermes_zip} {hermes}:/tmp/hermes-backup.zip && docker exec {hermes} chown "
                       f"{dep.uid}:{dep.gid} /tmp/hermes-backup.zip && bin/hermes gateway stop && bin/hermes import "
                       f"/tmp/hermes-backup.zip && docker restart {hermes}  # replaces this machine's Hermes home with the "
                       "backup",
                       "bin/hermes mcp test paperclip"]
    next_steps.append("stop Paperclip on the old machine: two machines must not work on the same tasks, and Hermes "
                      "there would replay the same MCP refresh token")
    return {
        "data_dir": str(data_dir),
        "deployment": "docker",
        "volume": dep.volume,
        "instance_dir": dep.instance,
        "backup_created_at": manifest.get("created_at"),
        "counts": restored["counts"],
        "repos": repo_names,
        "pagentos_yaml": LOCAL_CONFIG in files,
        "hermes_backup": str(hermes_zip) if hermes_zip else None,
        "signing_secrets": {"file": str(dep.secrets_file), "previous_kept_as": kept},
        "api_url": f"http://127.0.0.1:{dep.port}",
        "company_id": (manifest.get("source") or {}).get("company_id"),
        "next_steps": next_steps,
    }


def _check_archives(source: Path, files: dict[str, Any], tmp: Path, required: tuple[str, ...]) -> dict[str, Any]:
    report: dict[str, Any] = {}
    _extract(source / INSTANCE_FILE, tmp / "instance")
    missing = [name for name in required if not (tmp / "instance" / name).is_file()]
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


def drill(root: Path, source: Path, *, helper: Helper | None = None, dep: Host | Docker | None = None) -> dict[str, Any]:
    """Prove that a backup restores, without touching the running instance: the database goes into a temporary
    PostgreSQL on a temporary port (in a one-off container on the Docker deployment), the archives into a temporary
    directory; both are removed afterwards."""
    source = source.expanduser().resolve()
    manifest = verify_backup(source)
    dep = dep or deployment(root, None, helper)
    restored = dep.drill_database(source / DB_FILE)
    tables, mismatches = _compare(manifest.get("counts") or {}, restored["counts"])
    kind = _source_deployment(manifest)
    with tempfile.TemporaryDirectory(prefix="pagentos-drill-") as tmp:
        archives = _check_archives(source, manifest["files"], Path(tmp), INSTANCE_REQUIRED[kind])
    archives_ok = archives["instance"]["ok"] and all(r["ok"] for r in archives.get("repos", [])) \
        and archives.get("hermes", {"ok": True})["ok"]
    return {
        "ok": not mismatches and archives_ok,
        "backup": str(source),
        "deployment": kind,
        "backup_created_at": manifest.get("created_at"),
        "paperclip_version": manifest.get("paperclip_version"),
        "tables": tables,
        "mismatches": mismatches,
        "restore_seconds": restored.get("restoreSeconds"),
        "archives": archives,
    }
