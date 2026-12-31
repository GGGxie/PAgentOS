"""A disposable authenticated Paperclip in Docker for the integration tests (Linux dev machine).

    uv run python scripts/it-instance.py start [--port N] [--image IMAGE]
    uv run python scripts/it-instance.py stop DIR

The dev machine cannot run Paperclip on the host (glibc 2.17, docs/adr/0007-container-deployment.md) and is
shared by several users, so the instance runs in authenticated mode, like deploy/docker. What a person does
in the browser on a new instance is done here with the same requests: sign up, claim the instance as its
first admin, approve a board API key (https://github.com/GGGxie/PAgentOS/issues/46).

`start` creates a new temporary directory DIR (mode 700) that holds everything:

- DIR/instance: Paperclip's home in the container (/paperclip): database, secrets, logs;
- DIR/paperclip.env: the signing secrets (mode 600), passed with --env-file so they stay out of the process list;
- DIR/work: mounted into the container at the same path. The tests' temporary directories go here
  (pytest --basetemp DIR/work/pytest), so the repositories, worktrees and codex stand-ins they hand to
  Paperclip are valid inside the container too;
- DIR/it.env (mode 600): PAGENTOS_IT, PAGENTOS_IT_URL and PAGENTOS_IT_BOARD_KEY for pytest, and for
  tests/test_live_backup.py the container (PAGENTOS_IT_CONTAINER), DIR/paperclip.env (PAGENTOS_IT_SECRETS) and
  DIR/admin.json (PAGENTOS_IT_ADMIN);
- DIR/admin.json (mode 600): email and password of the instance admin, for steps that need a browser session,
  such as approving an Assistant MCP connection (Hermes' device login).

The port is published on 127.0.0.1 only. The image is the one deploy/docker/docker-compose.yml pins. Nothing
outside DIR and the container is written: not ~/pagentos-data, ~/.hermes, .runtime/ or deploy/docker/.env.
`stop` removes the container and DIR. Every command prints one JSON document on stdout, progress on stderr.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ROOT / "deploy" / "docker" / "docker-compose.yml"
# The entrypoint deploy/docker uses too: with USER_UID set to the host user, the image's server cannot create the
# embedded PostgreSQL library aliases it needs, so this script creates them as root, then runs the given command.
ENTRYPOINT = ROOT / "deploy" / "docker" / "pagentos-entrypoint.sh"
ENTRYPOINT_IN_CONTAINER = "/usr/local/bin/pagentos-entrypoint.sh"
MARKER = ".pagentos-it.json"
HEALTH_TIMEOUT_SEC = 300
SIGNING_SECRETS = ("BETTER_AUTH_SECRET", "PAPERCLIP_TOOL_ACTION_SIGNING_SECRET", "PAPERCLIP_AGENT_JWT_SECRET")


class Failure(RuntimeError):
    pass


def progress(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def pinned_image() -> str:
    match = re.search(r"^\s*image:\s*(\S+)\s*$", COMPOSE.read_text(encoding="utf-8"), re.MULTILINE)
    if not match:
        raise Failure(f"no image in {COMPOSE}")
    return match.group(1)


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def docker(*args: str) -> str:
    try:
        done = subprocess.run(["docker", *args], capture_output=True, text=True)
    except FileNotFoundError:
        raise Failure("docker is not installed") from None
    if done.returncode != 0:
        raise Failure(f"docker {args[0]} failed: {done.stderr.strip()[-500:]}")
    return done.stdout.strip()


def write_private(path: Path, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)


def check(resp: httpx.Response, what: str) -> Any:
    if resp.status_code >= 400:
        raise Failure(f"{what}: HTTP {resp.status_code} {resp.text[:300]}")
    return resp.json() if resp.content else None


def wait_for_health(url: str, container: str) -> dict[str, Any]:
    """/api/health once the server is ready: it answers "starting" until its startup recovery has finished."""
    deadline = time.monotonic() + HEALTH_TIMEOUT_SEC
    while time.monotonic() < deadline:
        try:
            health = httpx.get(f"{url}/api/health", timeout=5).json()
            if isinstance(health, dict) and health.get("status") == "ok":
                return health
        except (httpx.HTTPError, ValueError):
            pass
        if docker("inspect", "--format", "{{.State.Running}}", container) != "true":
            raise Failure("the container stopped")
        time.sleep(2)
    raise Failure(f"Paperclip was not ready at {url} within {HEALTH_TIMEOUT_SEC}s")


def board_key(url: str) -> tuple[str, dict[str, str]]:
    """Sign up, claim the instance as first admin, and approve a board API key, as the browser would.
    Returns the key and the admin's sign-in (email, password)."""
    # Same-origin requests: Better Auth and Paperclip's board mutation guard check the Origin header.
    with httpx.Client(base_url=url, headers={"Origin": url, "Accept": "application/json"}, timeout=30) as browser:
        user = {"name": "PAgentOS integration test", "email": f"it-{secrets.token_hex(4)}@example.invalid",
                "password": secrets.token_urlsafe(24)}
        check(browser.post("/api/auth/sign-up/email", json=user), "sign up")
        claimed = check(browser.post("/api/bootstrap/claim", json={}), "claim the instance")
        if not (claimed or {}).get("claimed"):
            raise Failure(f"claim the instance: {claimed}")
        challenge = check(browser.post("/api/cli-auth/challenges", json={
            "command": "scripts/it-instance.py start", "clientName": "pagentos-it",
            "requestedAccess": "instance_admin_required"}), "open a board login")
        approved = check(browser.post(f"/api/cli-auth/challenges/{challenge['id']}/approve",
                                      json={"token": challenge["token"]}), "approve the board login")
        if not approved.get("approved"):
            raise Failure(f"approve the board login: {approved.get('status')}")
    key = challenge["boardApiToken"]
    me = check(httpx.get(f"{url}/api/cli-auth/me", headers={"Authorization": f"Bearer {key}"}, timeout=30), "check the key")
    if not (me.get("isInstanceAdmin") and me.get("source") == "board_key"):
        raise Failure(f"the approved key is not an instance admin's board key: {me}")
    return key, {"email": user["email"], "password": user["password"]}


def start(port: int | None, image: str | None) -> dict[str, Any]:
    image = image or pinned_image()
    docker("version", "--format", "{{.Server.Version}}")
    config = json.loads(docker("image", "inspect", "--format", "{{json .Config}}", image))
    run_as_image = [*(config.get("Entrypoint") or []), *(config.get("Cmd") or [])]
    owner = re.sub(r"[^A-Za-z0-9_.-]", "-", getpass.getuser())
    container = f"pagentos-it-{owner}-{secrets.token_hex(3)}"
    port = port or free_port()
    url = f"http://127.0.0.1:{port}"
    base = Path(tempfile.mkdtemp(prefix="pagentos-it-")).resolve()
    os.chmod(base, 0o700)
    instance, work = base / "instance", base / "work"
    instance.mkdir()
    work.mkdir()
    write_private(base / MARKER, json.dumps({"container": container, "url": url, "image": image}) + "\n")
    write_private(base / "paperclip.env", "".join(f"{name}={secrets.token_hex(32)}\n" for name in SIGNING_SECRETS))
    stop_hint = f"uv run python scripts/it-instance.py stop {base}"
    try:
        progress(f"starting {container} ({image}) at {url}")
        docker("run", "--detach", "--name", container, "--label", f"pagentos.it.dir={base}",
               "--network", "bridge", "--pids-limit", "2048",
               "--publish", f"127.0.0.1:{port}:{port}",
               "--env-file", str(base / "paperclip.env"),
               "--env", "HOST=0.0.0.0", "--env", f"PORT={port}",
               "--env", f"USER_UID={os.getuid()}", "--env", f"USER_GID={os.getgid()}",
               "--env", "PAPERCLIP_HOME=/paperclip",
               "--env", "PAPERCLIP_DEPLOYMENT_MODE=authenticated", "--env", "PAPERCLIP_DEPLOYMENT_EXPOSURE=private",
               "--env", f"PAPERCLIP_PUBLIC_URL=http://localhost:{port}", "--env", "PAPERCLIP_ALLOWED_HOSTNAMES=127.0.0.1",
               "--env", "PAPERCLIP_TELEMETRY_DISABLED=1", "--env", "DO_NOT_TRACK=1",
               "--volume", f"{instance}:/paperclip", "--volume", f"{work}:{work}",
               "--volume", f"{ENTRYPOINT}:{ENTRYPOINT_IN_CONTAINER}:ro",
               "--entrypoint", ENTRYPOINT_IN_CONTAINER, image, *run_as_image)
        progress("waiting for Paperclip (the first start creates the database) ...")
        health = wait_for_health(url, container)
        if health.get("deploymentMode") != "authenticated" or health.get("bootstrapStatus") != "bootstrap_pending":
            raise Failure(f"unexpected health of the new instance: {health}")
        progress("signing up, claiming the instance and approving a board API key")
        key, admin = board_key(url)
    except Failure as exc:
        raise Failure(f"{exc}. Logs: docker logs {container}. Clean up: {stop_hint}") from None
    # The container, its signing secrets and the admin's sign-in: tests/test_live_backup.py backs it up and checks that
    # the restored Paperclip accepts the same board key and browser session
    write_private(base / "it.env", f"PAGENTOS_IT=1\nPAGENTOS_IT_URL={url}\nPAGENTOS_IT_BOARD_KEY={key}\n"
                                   f"PAGENTOS_IT_CONTAINER={container}\nPAGENTOS_IT_SECRETS={base / 'paperclip.env'}\n"
                                   f"PAGENTOS_IT_ADMIN={base / 'admin.json'}\n")
    write_private(base / "admin.json", json.dumps(admin) + "\n")
    basetemp = work / "pytest"
    return {
        "ok": True, "dir": str(base), "container": container, "image": image, "url": url,
        "commit": health.get("commit") or "unavailable", "env_file": str(base / "it.env"),
        "admin_file": str(base / "admin.json"), "basetemp": str(basetemp),
        "next_steps": [f"set -a; . {base / 'it.env'}; set +a",
                       f"uv run pytest -q -m integration --basetemp {basetemp}",
                       stop_hint],
    }


def stop(directory: str) -> dict[str, Any]:
    base = Path(directory)
    marker = base / MARKER
    if base.is_symlink() or not marker.is_file():
        raise Failure(f"{base} was not created by scripts/it-instance.py start (no {MARKER}); nothing removed")
    container = json.loads(marker.read_text(encoding="utf-8"))["container"]
    try:
        docker("rm", "--force", "--volumes", container)
        removed = True
    except Failure as exc:
        if "No such container" not in str(exc):
            raise
        removed = False
    shutil.rmtree(base)
    return {"ok": True, "container": container, "container_removed": removed, "dir_removed": str(base)}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="scripts/it-instance.py", description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="command", required=True)
    s = sub.add_parser("start", help="start a disposable authenticated Paperclip and get a board API key")
    s.add_argument("--port", type=int, help="port on 127.0.0.1 and in the container (default: a free one)")
    s.add_argument("--image", help="Paperclip image (default: the one deploy/docker/docker-compose.yml pins)")
    t = sub.add_parser("stop", help="remove the container and the directory of `start`")
    t.add_argument("dir", help="the directory `start` printed")
    args = p.parse_args(argv)
    try:
        result = start(args.port, args.image) if args.command == "start" else stop(args.dir)
    except (Failure, OSError) as exc:
        result = {"ok": False, "error": {"type": type(exc).__name__, "message": str(exc)}}
    json.dump(result, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
