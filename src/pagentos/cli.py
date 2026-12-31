"""pagentos command line (ADR-0008).

Every command prints one JSON document on stdout; progress and prompts for the user go to stderr.
Exit code 0 means the command did what it reported; non-zero means it failed and the JSON carries an
`error` object.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from . import __version__
from .config import (
    ISOLATION_MODES,
    ConfigError,
    Settings,
    within,
    check_api_url,
    check_isolation,
    default_env_file,
    docker_data_dir,
    project_root,
    read_key_file,
    resolve_data_dir,
    write_env_file,
)
from .paperclip import PaperclipClient, PaperclipError, items

UNAVAILABLE = "unavailable"


def _emit(payload: dict[str, Any], code: int = 0) -> int:
    json.dump(payload, sys.stdout, ensure_ascii=False, indent=2, default=str)
    sys.stdout.write("\n")
    return code


def _health(client: PaperclipClient) -> dict[str, Any]:
    """GET /api/health without credentials."""
    health = client.get("/health")
    if not isinstance(health, dict) or "status" not in health:
        raise PaperclipError(f"{client.base}/health did not answer like Paperclip")
    return health


def _check_board_key(api_url: str, key: str) -> bool:
    try:
        with PaperclipClient(api_url, key) as c:
            me = c.get("/cli-auth/me")
            return bool(me.get("userId")) and me.get("source") != "local_implicit"
    except PaperclipError:
        return False


def _board_key(mode: str | None, settings: Settings, env_file: Path, checker: Any = _check_board_key) -> str | None:
    """Credential for board calls. local_trusted: none (a loopback request without a token is the board)."""
    if mode in (None, "local_trusted"):
        return None
    where = f"PAGENTOS_BOARD_API_KEY in {env_file} or the environment"
    if not settings.board_api_key:
        raise ConfigError(
            f"Paperclip at {settings.api_url} runs in {mode} mode and needs a board API key of an instance admin "
            f"({where}). Run `bin/pagentos board-login` and approve it in the browser as the instance admin"
        )
    if not checker(settings.api_url, settings.board_api_key):
        raise ConfigError(f"the board API key ({where}) was rejected by {settings.api_url} (keys expire after 30 days; "
                          "run `bin/pagentos board-login` again)")
    return settings.board_api_key


def _announced_mcp_url(api_url: str) -> str:
    """The Assistant MCP address Hermes must use, or `unavailable` while the connection is not offered."""
    from .hermes import discover_mcp_url

    try:
        with PaperclipClient(api_url) as anonymous:
            return discover_mcp_url(anonymous)
    except ConfigError:
        return UNAVAILABLE


def _settings(args: argparse.Namespace) -> Settings:
    settings = Settings.load()
    if getattr(args, "url", None):
        settings.api_url = check_api_url(args.url)
    if getattr(args, "data_dir", None):
        settings.data_dir = str(Path(args.data_dir).expanduser().resolve())
    return settings


def cmd_apply(args: argparse.Namespace) -> int:
    from .apply import Machine, agent_readiness, apply
    from .spec import load_desired

    settings = _settings(args)
    root = project_root()
    data_dir = resolve_data_dir(settings, root)
    docker = docker_data_dir(root) is not None
    isolation = check_isolation(args.isolation or settings.isolation or "sandbox")
    if isolation == "container" and not docker:
        raise ConfigError(f"container isolation is only for the Docker deployment, and {root / 'deploy/docker/.env'} "
                          "does not exist (run scripts/docker-setup.sh)")
    state = load_desired(root, data_dir)
    codex_bin = str(Path(args.codex_bin).expanduser() if args.codex_bin else data_dir / "bin" / "codex")
    if not (os.path.isfile(codex_bin) and os.access(codex_bin, os.X_OK)):
        fix = "scripts/docker-setup.sh" if docker else "scripts/paperclip.sh link-codex"
        raise ConfigError(f"codex binary not found or link broken: {codex_bin} (run {fix})")
    machine = Machine(data_dir=data_dir, codex_bin=codex_bin, isolation=isolation)
    if docker:
        # The Paperclip container sees only the data directory (read-write).
        outside = [f"codex binary {codex_bin}"] if not within(Path(codex_bin).resolve(), data_dir) else []
        outside += [f"repository of project {p.name} ({machine.repo_path(p.repo)})" for p in state.projects
                    if not within(machine.repo_path(p.repo), data_dir)]
        if outside:
            raise ConfigError(f"{'; '.join(outside)}: not under {data_dir}, the only directory mounted into the Paperclip "
                              f"container. Clone repositories to {data_dir / 'repos'}/<name>")
    gateway_key = read_key_file(args.codex_api_key_file) if args.codex_api_key_file else None
    env_file = default_env_file()

    with PaperclipClient(settings.api_url) as anonymous:
        mode = _health(anonymous).get("deploymentMode")
    if isolation == "container" and mode != "authenticated":
        raise ConfigError(f"container isolation is for the Paperclip of deploy/docker (authenticated mode), but "
                          f"{settings.api_url} runs in {mode} mode")
    board_key = _board_key(mode, settings, env_file)
    with PaperclipClient(settings.api_url, board_key) as board:
        try:
            result = apply(board, state, machine, company_id=settings.company_id, gateway_key=gateway_key)
        except PaperclipError as exc:
            if exc.status in (401, 403):
                raise ConfigError(f"{exc}: board access refused (in authenticated mode the board API key must belong "
                                  "to an instance admin)") from exc
            raise
        settings.company_id = result.company_id
        settings.data_dir = str(data_dir)
        settings.isolation = isolation
        write_env_file(env_file, settings.as_env())
        agents = agent_readiness(board, result.company_id, list(result.agents.values()), wait_sec=args.wait)
    return _emit({
        "ok": True,
        "deployment_mode": mode or UNAVAILABLE,
        "deployment": f"docker (data directory {data_dir})" if docker else "host",
        "data_dir": str(data_dir),
        "company_id": result.company_id,
        "paperclip_ui": board.origin,
        "mcp_url": _announced_mcp_url(settings.api_url),
        "changes": result.changes,
        "drift": result.drift,
        "agents": agents,
        "projects": result.projects,
    })


def cmd_info(args: argparse.Namespace) -> int:
    """What this machine's Paperclip looks like now: a read-only check for setup and for the user."""
    settings = _settings(args)
    if not settings.company_id:
        raise ConfigError("no company recorded on this machine yet: run `bin/pagentos apply`")
    env_file = default_env_file()
    with PaperclipClient(settings.api_url) as anonymous:
        health = _health(anonymous)
    mode = health.get("deploymentMode")
    with PaperclipClient(settings.api_url, _board_key(mode, settings, env_file)) as board:
        # In authenticated mode /health tells the version only to a signed-in caller (2026.1117.0)
        version = health.get("version") or board.get("/health").get("version")
        flags = board.get("/instance/settings/experimental")
        agents = items(board.get(f"/companies/{settings.company_id}/agents"))
        projects = items(board.get(f"/companies/{settings.company_id}/projects"))
    return _emit({
        "ok": True,
        "deployment_mode": mode or UNAVAILABLE,
        "version": version or UNAVAILABLE,
        "paperclip_ui": board.origin,
        "mcp_url": _announced_mcp_url(settings.api_url),
        "experimental": {k: flags.get(k) for k in ("enableIsolatedWorkspaces", "enablePublicMcp")},
        "agents": [{k: a.get(k) for k in ("name", "status", "adapterType", "lifecycleState", "lifecycleError")}
                   for a in agents if a.get("status") not in ("archived", "terminated")],
        "projects": [{"name": p.get("name"), "repo_path": (p.get("primaryWorkspace") or {}).get("cwd") or UNAVAILABLE}
                     for p in projects if not p.get("archivedAt")],
    })


def cmd_hermes_config(args: argparse.Namespace) -> int:
    """Connect the user's Hermes to Paperclip's Assistant MCP. Changes a Hermes profile: run by the user."""
    from .hermes import configure_hermes, default_hermes_home, discover_mcp_url

    settings = _settings(args)
    if args.mcp_url:
        mcp_url = check_api_url(args.mcp_url)
    else:
        with PaperclipClient(settings.api_url) as anonymous:
            mcp_url = discover_mcp_url(anonymous)
    hermes_home = Path(args.hermes_home).expanduser().resolve() if args.hermes_home else default_hermes_home()
    result = configure_hermes(project_root(), hermes_home, mcp_url, dry_run=args.dry_run)
    # A named profile lives in ~/.hermes/profiles/<name> and is selected with `hermes -p <name>`.
    profile = ["-p", hermes_home.name] if hermes_home.parent.name == "profiles" else []
    result["next_steps"] = [] if args.dry_run else [
        " ".join(["hermes", *profile, "mcp", "login", "paperclip", "--flow", "device"])
        + "  # open the printed address in a browser signed in to Paperclip and approve",
        "hermes gateway restart  # the running gateway (Feishu) loads the new tools and skill",
        " ".join(["hermes", *profile, "mcp", "test", "paperclip"]),
    ]
    return _emit({"ok": True, **result})


def cmd_backup(args: argparse.Namespace) -> int:
    from .backup import backup

    settings = _settings(args)
    root = project_root()
    data_dir = resolve_data_dir(settings, root)
    return _emit({"ok": True, **backup(root, data_dir, Path(args.to), company_id=settings.company_id, hermes=args.hermes)})


def cmd_restore(args: argparse.Namespace) -> int:
    """Restore a backup on a new machine. The board API key is not in the backup: board-login again afterwards."""
    from .backup import restore

    settings = _settings(args)
    root = project_root()
    data_dir = resolve_data_dir(settings, root)
    result = restore(root, Path(args.source), data_dir)
    settings.data_dir = str(data_dir)
    settings.api_url = result.pop("api_url")
    settings.company_id = result.pop("company_id")
    env_file = default_env_file()
    write_env_file(env_file, settings.as_env())
    return _emit({"ok": True, **result, "paperclip_api_url": settings.api_url, "env_file": str(env_file)})


def cmd_drill(args: argparse.Namespace) -> int:
    from .backup import drill

    report = drill(project_root(), Path(args.source))
    return _emit(report, 0 if report["ok"] else 1)


LOGIN_POLL_SEC = 2.0


def _wait_for_approval(client: PaperclipClient, challenge: dict[str, Any], *, sleep: Any = time.sleep,
                       now: Any = time.time) -> None:
    """Poll a CLI auth challenge until a board user approves it (same loop as `paperclipai auth login`)."""
    expires = datetime.fromisoformat(challenge["expiresAt"].replace("Z", "+00:00")).timestamp()
    while now() < expires:
        try:
            status = client.get(challenge["pollPath"], token=challenge["token"]).get("status")
        except PaperclipError as exc:
            if exc.status != 429:  # rate limited: wait longer and poll again
                raise
            sleep(LOGIN_POLL_SEC * 5)
            continue
        if status == "approved":
            return
        if status in ("cancelled", "expired"):
            raise ConfigError(f"the login request was {status}; run board-login again")
        sleep(LOGIN_POLL_SEC)
    raise ConfigError("the login request expired before it was approved (10 minutes); run board-login again")


def _instance_admin(api_url: str, key: str) -> dict[str, Any] | None:
    """`/cli-auth/me` of a board key with the key's expiry, or None unless it is an instance admin's board key."""
    try:
        with PaperclipClient(api_url, key) as c:
            me = c.get("/cli-auth/me")
            if not (me.get("isInstanceAdmin") and me.get("source") == "board_key"):
                return None
            keys = items(c.get("/board-api-keys"))
    except PaperclipError:
        return None
    expiry = next((k.get("expiresAt") for k in keys if k.get("id") == me.get("keyId")), None)
    return {**me, "expiresAt": expiry}


def cmd_board_login(args: argparse.Namespace) -> int:
    """Board API key of an instance admin for an authenticated Paperclip, saved in .runtime/pagentos.env.

    Uses Paperclip's CLI login: a challenge is opened, the instance admin approves it in the browser, and
    the pending key becomes valid. The Paperclip CLI does the same, but needs Node 24, which does not run on
    the dev machine (glibc 2.17).
    """
    settings = _settings(args)
    env_file = default_env_file()
    with PaperclipClient(settings.api_url) as anonymous:
        health = _health(anonymous)
        mode = health.get("deploymentMode")
        if mode != "authenticated":
            raise ConfigError(f"Paperclip at {settings.api_url} runs in {mode} mode, which needs no login")
        if health.get("bootstrapStatus") == "bootstrap_pending":
            raise ConfigError(f"Paperclip at {settings.api_url} has no instance admin yet: open it in a browser, sign up and "
                              "claim the instance as first admin, then run board-login again")
        if settings.board_api_key and _instance_admin(settings.api_url, settings.board_api_key):
            write_env_file(env_file, settings.as_env())  # --url is saved in this case too
            return _emit({"ok": True, "changed": False, "env_file": str(env_file),
                          "message": "the saved board API key is valid and belongs to an instance admin"})
        challenge = anonymous.post("/cli-auth/challenges", {
            "command": "pagentos board-login", "clientName": "pagentos", "requestedAccess": "instance_admin_required",
        })
        print(f"Open this URL in a browser signed in to Paperclip as the instance admin, and approve:\n"
              f"  {challenge.get('approvalUrl') or anonymous.origin + challenge['approvalPath']}\n"
              "If the browser reaches Paperclip at another address (a port forward), keep the path and change the address.\n"
              "Waiting for approval ...", file=sys.stderr, flush=True)
        _wait_for_approval(anonymous, challenge)
    token = challenge["boardApiToken"]
    me = _instance_admin(settings.api_url, token)
    if not me:
        raise ConfigError("the approved key does not belong to an instance admin")
    settings.board_api_key = token
    write_env_file(env_file, settings.as_env())
    return _emit({"ok": True, "changed": True, "env_file": str(env_file), "user_id": me.get("userId"),
                  "key_expires_at": me.get("expiresAt") or UNAVAILABLE})


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="pagentos", description="Personal Agent OS: configure Paperclip and Hermes (ADR-0008)")
    p.add_argument("--version", action="version", version=f"pagentos {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    a = sub.add_parser("apply", help="converge Paperclip to paperclip/ and the data directory's pagentos.yaml")
    a.add_argument("--url", help="Paperclip address when it is not http://127.0.0.1:3100; saved")
    a.add_argument("--data-dir", help="data directory (default ~/pagentos-data); saved")
    a.add_argument("--codex-bin", help="codex binary (default <data dir>/bin/codex)")
    a.add_argument("--codex-api-key-file", metavar="FILE",
                   help="file (mode 600) with the model gateway key; stored as a Paperclip secret, needed once and to rotate")
    a.add_argument("--isolation", choices=ISOLATION_MODES,
                   help="sandbox (default): the Codex agents keep their sandbox; container: only for deploy/docker when the "
                        "sandbox cannot start in the container, which is then the only boundary; saved")
    a.add_argument("--wait", type=float, default=90.0, help="seconds to wait for the agents' harness checks (default 90)")
    a.set_defaults(func=cmd_apply)

    i = sub.add_parser("info", help="read-only summary: mode, experimental settings, agents, projects")
    i.add_argument("--url", help="Paperclip address when it is not the saved one")
    i.set_defaults(func=cmd_info)

    h = sub.add_parser("hermes-config", help="connect Hermes to Paperclip: merge hermes/config.yaml into a Hermes profile "
                                             "(changes ~/.hermes: run it yourself)")
    h.add_argument("--url", help="Paperclip address when it is not the saved one")
    h.add_argument("--hermes-home", help="Hermes profile directory (default: $HERMES_HOME or ~/.hermes)")
    h.add_argument("--mcp-url", help="Assistant MCP address (default: the one Paperclip announces)")
    h.add_argument("--dry-run", action="store_true", help="report what would change without writing")
    h.set_defaults(func=cmd_hermes_config)

    bl = sub.add_parser("board-login", help="get a board API key of an instance admin (authenticated Paperclip), approved in the browser")
    bl.add_argument("--url", help="Paperclip address when it is not http://127.0.0.1:3100; saved")
    bl.set_defaults(func=cmd_board_login)

    b = sub.add_parser("backup", help="back up Paperclip (database and instance files), the data directory's repositories "
                                      "and pagentos.yaml, optionally Hermes; Paperclip must be running")
    b.add_argument("--to", required=True, metavar="DIR",
                   help="where to create pagentos-<time>/: a private place outside the checkout and the data directory")
    b.add_argument("--hermes", action="store_true", help="also run `hermes backup` (memory, sessions, skills and config of Hermes)")
    b.add_argument("--data-dir", help="data directory (default: the saved one, else ~/pagentos-data)")
    b.set_defaults(func=cmd_backup)

    r = sub.add_parser("restore", help="restore a backup on a new machine: into a data directory without a Paperclip "
                                       "instance (host install), or a new Docker volume before the container is created")
    r.add_argument("source", metavar="BACKUP", help="a pagentos-<time>/ directory written by backup")
    r.add_argument("--data-dir", help="data directory (default: the saved one, else ~/pagentos-data); saved")
    r.set_defaults(func=cmd_restore)

    d = sub.add_parser("drill", help="prove that a backup restores: temporary database and directories, the running "
                                     "instance is not touched")
    d.add_argument("source", metavar="BACKUP", help="a pagentos-<time>/ directory written by backup")
    d.set_defaults(func=cmd_drill)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except PaperclipError as exc:
        error = {"type": type(exc).__name__, **exc.to_dict()}
        if exc.status == 401:
            error["hint"] = ("Paperclip did not accept the saved key. PAPERCLIP_API_URL in .runtime/pagentos.env may now reach "
                             "a different Paperclip (for example a port forward took the port), or the key was revoked.")
        return _emit({"ok": False, "error": error}, 1)
    except (ConfigError, ValueError, OSError) as exc:
        return _emit({"ok": False, "error": {"type": type(exc).__name__, "message": str(exc)}}, 1)


if __name__ == "__main__":
    sys.exit(main())
