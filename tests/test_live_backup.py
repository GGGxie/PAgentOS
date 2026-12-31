"""Backup, drill, restore and start of the Docker deployment against a live Paperclip in Docker.

    uv run python scripts/it-instance.py start
    set -a; . DIR/it.env; set +a
    uv run pytest -q -m integration --basetemp DIR/work/pytest

Needs the container of scripts/it-instance.py: its it.env names it (PAGENTOS_IT_CONTAINER), its signing secrets
(PAGENTOS_IT_SECRETS) and its admin's sign-in (PAGENTOS_IT_ADMIN). pagentos.backup.Docker is pointed at that
container through a stand-in checkout: what scripts/docker-setup.sh leaves there (deploy/docker/.env naming the
container, paperclip.env) and docker-compose.yml with the image of that container. So the test proves, on the image
that runs, what a backup and a restore of the Docker deployment rely on (https://github.com/GGGxie/PAgentOS/issues/42):

- scripts/paperclip-db.mjs loads the image's @paperclipai/db sources with tsx in the running container, counts the
  records and dumps the database there;
- the instance files are read with tar in the container; the signing secrets become the archive's .env;
- drill restores the dump in a one-off container without network;
- restore fills a new Docker volume, without config.json and .env, and puts the backup's signing secrets into
  paperclip.env in place of the new checkout's (kept next to it);
- docker-compose up -d starts a Paperclip on that volume, where the source's board key, companies and browser
  session are valid; the session only with the same BETTER_AUTH_SECRET.

Run it when the pinned image changes. The restored Paperclip runs under another name, port and volume, and is removed
at the end. A host install's backup is covered by tests/test_backup.py with a stand-in for the database script.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import tarfile
import time
from pathlib import Path

import httpx
import pytest

from pagentos import backup as bk
from pagentos.config import parse_env_file, parse_env_text
from pagentos.paperclip import PaperclipClient, items

from conftest import git

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not (os.environ.get("PAGENTOS_IT") == "1" and os.environ.get("PAGENTOS_IT_CONTAINER")),
                       reason="set PAGENTOS_IT=1 and PAGENTOS_IT_CONTAINER: a disposable Paperclip of scripts/it-instance.py"),
]

ROOT = Path(__file__).resolve().parents[1]
IDLE_TIMEOUT_SEC = 120
HEALTH_TIMEOUT_SEC = 300


def docker(*args: str) -> str:
    return subprocess.run(["docker", *args], check=True, capture_output=True, text=True).stdout.strip()


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def stand_in_checkout(base: Path, container: str, image: str, data: Path, port: int, signing_secrets: str) -> Path:
    """The files pagentos.backup.Docker and docker-compose read from a checkout of the Docker deployment."""
    root = base / f"checkout-{container}"
    deploy = root / "deploy" / "docker"
    deploy.mkdir(parents=True)
    (root / "scripts").mkdir()
    (root / "deploy" / "paperclip").mkdir()
    shutil.copy(ROOT / "scripts" / "paperclip-db.mjs", root / "scripts")
    shutil.copy(ROOT / "deploy" / "docker" / "pagentos-entrypoint.sh", deploy)
    shutil.copy(ROOT / "deploy" / "paperclip" / "package.json", root / "deploy" / "paperclip")
    compose, pinned = re.subn(r"(?m)^([ \t]*image:[ \t]*)\S+[ \t]*$", lambda m: m.group(1) + image,
                              (ROOT / "deploy" / "docker" / "docker-compose.yml").read_text(encoding="utf-8"))
    assert pinned == 1
    (deploy / "docker-compose.yml").write_text(compose, encoding="utf-8")
    (deploy / "paperclip.env").write_text(signing_secrets)
    (deploy / "paperclip.env").chmod(0o600)
    (deploy / ".env").write_text(f"COMPOSE_PROJECT_NAME=pagentos_{container}\nPAGENTOS_CONTAINER={container}\n"
                                 f"PAGENTOS_PORT={port}\nPAGENTOS_TRUSTED_ORIGINS=\n"
                                 f"PAGENTOS_UID={os.getuid()}\nPAGENTOS_GID={os.getgid()}\nPAGENTOS_DATA_DIR={data}\n")
    return root


def wait_until_idle(dep: bk.Docker) -> None:
    """The other integration tests leave runs that finish on their own; a backup is refused while one is active."""
    deadline = time.monotonic() + IDLE_TIMEOUT_SEC
    while dep.stats()["activeRuns"] and time.monotonic() < deadline:
        time.sleep(3)


def wait_for_health(url: str, container: str) -> None:
    deadline = time.monotonic() + HEALTH_TIMEOUT_SEC
    while time.monotonic() < deadline:
        try:
            if httpx.get(f"{url}/api/health", timeout=5).json().get("status") == "ok":
                return
        except (httpx.HTTPError, ValueError, AttributeError):
            pass
        assert docker("inspect", "--format", "{{.State.Running}}", container) == "true", docker("logs", container)
        time.sleep(2)
    pytest.fail(f"the restored Paperclip was not ready at {url} within {HEALTH_TIMEOUT_SEC}s")


def sign_in(url: str, admin: dict[str, str]) -> str:
    """A browser session of the admin, as the Cookie header the browser would send."""
    with httpx.Client(base_url=url, headers={"Origin": url, "Accept": "application/json"}, timeout=30) as browser:
        resp = browser.post("/api/auth/sign-in/email", json={"email": admin["email"], "password": admin["password"]})
        assert resp.status_code == 200, resp.text[:300]
        return "; ".join(f"{c.name}={c.value}" for c in browser.cookies.jar)


def session_email(url: str, cookie: str) -> str | None:
    resp = httpx.get(f"{url}/api/auth/get-session", headers={"Cookie": cookie, "Accept": "application/json"}, timeout=30)
    return ((resp.json() or {}).get("user") or {}).get("email") if resp.status_code == 200 else None


def identity(url: str, key: str) -> tuple[dict, set[str]]:
    """The board key's /cli-auth/me and the ids of the companies it sees."""
    with PaperclipClient(url, key) as client:
        return client.get("/cli-auth/me"), {c["id"] for c in items(client.get("/companies"))}


def test_backup_drill_restore_and_start_of_the_docker_deployment(tmp_path):
    missing = [k for k in ("PAGENTOS_IT_URL", "PAGENTOS_IT_BOARD_KEY", "PAGENTOS_IT_SECRETS", "PAGENTOS_IT_ADMIN")
               if not os.environ.get(k)]
    assert not missing, f"{', '.join(missing)} not set: DIR/it.env of an older scripts/it-instance.py? Start a new instance"
    container, url, key = (os.environ[k] for k in ("PAGENTOS_IT_CONTAINER", "PAGENTOS_IT_URL", "PAGENTOS_IT_BOARD_KEY"))
    image = docker("inspect", "--format", "{{.Config.Image}}", container)
    source_secrets = Path(os.environ["PAGENTOS_IT_SECRETS"]).read_text()
    admin = json.loads(Path(os.environ["PAGENTOS_IT_ADMIN"]).read_text())
    cookie = sign_in(url, admin)
    assert session_email(url, cookie) == admin["email"]
    _, companies = identity(url, key)

    data = (tmp_path / "data").resolve()
    repo = data / "repos" / "sample-app"
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    git(repo, "-c", "commit.gpgsign=false", "commit", "-q", "--allow-empty", "-m", "init")
    root = stand_in_checkout(tmp_path, container, image, data, int(url.rsplit(":", 1)[1]), source_secrets)
    dep = bk.Docker(root, data)
    wait_until_idle(dep)

    result = bk.backup(root, data, tmp_path / "backups", company_id="it", dep=dep)
    out = Path(result["backup"])
    manifest = bk.verify_backup(out)
    assert manifest["deployment"] == "docker" and manifest["repos"] == ["sample-app"]
    assert manifest["paperclip_version"] == dep.version() == bk._release(image)
    with tarfile.open(out / bk.INSTANCE_FILE, "r:gz") as tar:
        names = set(tar.getnames())
    assert {".env", "secrets/master.key"} <= names
    assert not {n for n in names if n.split("/")[0] in ("db", "locks", "logs") or n.startswith(("./", "data/backups"))}
    assert docker("exec", container, "sh", "-c", "ls /tmp | grep -c pagentos-backup || true") == "0"

    drill = bk.drill(root, out, dep=dep)
    assert drill["ok"] is True and drill["mismatches"] == [], drill

    # restore as on a new machine: a checkout where scripts/docker-setup.sh wrote other signing secrets, and a
    # container and volume that do not exist yet
    target_name = f"{container}-restore-{secrets.token_hex(3)}"
    new_data = (tmp_path / "new-data").resolve()
    (new_data / "repos").mkdir(parents=True)
    new_secrets = "".join(f"{name}={secrets.token_hex(32)}\n" for name in bk.SIGNING_SECRETS)
    port = free_port()
    target = bk.Docker(stand_in_checkout(tmp_path, target_name, image, new_data, port, new_secrets), new_data)
    assert not target.volume_exists() and not target.container_exists()
    try:
        restored = bk.restore(target.root, out, new_data, dep=target)
        assert restored["counts"] == manifest["counts"] and restored["repos"] == ["sample-app"]
        assert (new_data / "repos" / "sample-app" / ".git").is_dir()
        kept = restored["signing_secrets"]["previous_kept_as"]
        assert kept and Path(kept).read_text() == new_secrets
        expected = {k: v for k, v in parse_env_text(source_secrets).items() if k in bk.SIGNING_SECRETS}
        assert {k: v for k, v in parse_env_file(target.secrets_file).items() if k in bk.SIGNING_SECRETS} == expected
        listing = docker("run", "--rm", "--network", "none", "--entrypoint", "sh", "-v", f"{target.volume}:/paperclip:ro",
                         image, "-c", "cd /paperclip/instances/default && ls -A && stat -c '%u %a' secrets/master.key db")
        assert {"db", "secrets"} <= set(listing.split()) and not {"config.json", ".env"} & set(listing.split())
        assert listing.splitlines()[-2:] == [f"{os.getuid()} 600", f"{os.getuid()} 700"]

        # the next step after a restore
        up = subprocess.run(["docker-compose", "up", "-d"], cwd=target.root / "deploy" / "docker", capture_output=True,
                            text=True)
        assert up.returncode == 0, up.stderr[-2000:]
        new_url = f"http://127.0.0.1:{port}"
        wait_for_health(new_url, target_name)
        me, restored_companies = identity(new_url, key)
        assert me.get("isInstanceAdmin") and me.get("source") == "board_key", me
        assert restored_companies == companies
        assert session_email(new_url, cookie) == admin["email"]
    finally:
        subprocess.run(["docker", "rm", "--force", target_name], capture_output=True)
        target.remove_volume()
    assert not target.container_exists() and not target.volume_exists()
