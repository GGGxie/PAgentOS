"""pagent command line.

Every command prints one JSON document on stdout. Exit code 0 means the
command did what it reported; non-zero means it failed and the JSON carries an
`error` object. Hermes parses this output; humans can pipe it to `jq`.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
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
    check_api_url,
    check_gateway_url,
    check_isolation,
    check_model_id,
    default_env_file,
    parse_env_file,
    project_root,
    read_key_file,
    write_env_file,
)
from .paperclip import PaperclipClient, PaperclipError, items

UNAVAILABLE = "unavailable"


def _emit(payload: dict[str, Any], code: int = 0) -> int:
    json.dump(payload, sys.stdout, ensure_ascii=False, indent=2, default=str)
    sys.stdout.write("\n")
    return code


def _client(settings: Settings) -> PaperclipClient:
    settings.require("api_key")
    return PaperclipClient(settings.api_url, settings.api_key)


def _read_text_arg(value: str | None) -> str | None:
    if value is None:
        return None
    if value == "-":
        return sys.stdin.read()
    if value.startswith("@"):
        return Path(value[1:]).read_text(encoding="utf-8")
    return value


def _health(client: PaperclipClient) -> dict[str, Any]:
    """GET /api/health without credentials."""
    health = client.get("/health")
    if not isinstance(health, dict) or "status" not in health:
        raise PaperclipError(f"{client.base}/health did not answer like Paperclip")
    return health


def _board_key(mode: str | None, settings: Settings, env_file: Path, checker: Any) -> str | None:
    """Credential for board calls. local_trusted: none (a loopback request without a token is the board)."""
    if mode in (None, "local_trusted"):
        return None
    where = f"PAGENT_BOARD_API_KEY in {env_file} or the environment"
    if not settings.board_api_key:
        raise ConfigError(
            f"Paperclip at {settings.api_url} runs in {mode} mode: bootstrap needs a board API key of an instance admin "
            f"in {where}. Run `bin/pagent board-login` and approve it in the browser as the instance admin"
        )
    if not checker(settings.board_api_key):
        raise ConfigError(f"the board API key ({where}) was rejected by {settings.api_url} (keys expire after 30 days; "
                          "run `bin/pagent board-login` again)")
    return settings.board_api_key


def _codex_gateway(args: argparse.Namespace, settings: Settings) -> Any:
    """Gateway for the Codex Engineer from flags or the saved configuration; None keeps Codex's own login."""
    from .bootstrap import CodexGateway

    base_url = args.codex_base_url or settings.codex_base_url
    model = args.codex_model or settings.codex_model
    if not (base_url or model or args.codex_api_key_file):
        return None
    if not (base_url and model):
        raise ConfigError("the Codex gateway needs both --codex-base-url and --codex-model")
    api_key = read_key_file(args.codex_api_key_file) if args.codex_api_key_file else None
    return CodexGateway(check_gateway_url(base_url), check_model_id(model), api_key)


COMPOSE_ENV = Path("deploy") / "docker" / ".env"


def _within(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def _docker_data_dir(root: Path) -> Path | None:
    """Docker deployment: the host directory deploy/docker mounts into the Paperclip container
    (PAGENT_DATA_DIR of the .env that scripts/docker-setup.sh writes). None for a host install."""
    compose_env = root / COMPOSE_ENV
    value = parse_env_file(compose_env).get("PAGENT_DATA_DIR")
    if not value:
        return None
    data_dir = Path(value).expanduser().resolve()
    if _within(data_dir, root):
        raise ConfigError(f"PAGENT_DATA_DIR {data_dir} in {compose_env} is inside the checkout, which the container mounts read-only")
    # It is mounted read-write: it must not expose the home directory or the checkout.
    for inner in (Path.home().resolve(), root):
        if _within(inner, data_dir):
            raise ConfigError(f"PAGENT_DATA_DIR {data_dir} in {compose_env} contains {inner}; use a dedicated directory")
    return data_dir


def _require_mounted(data_dir: Path, paths: dict[str, Path]) -> None:
    """Docker deployment: agents see only the data directory (read-write) and the checkout (read-only)."""
    outside = [f"{label} {path}" for label, path in paths.items() if not _within(path.resolve(), data_dir)]
    if outside:
        raise ConfigError(
            f"{'; '.join(outside)}: not under {data_dir}, the only writable directory mounted into the Paperclip container. "
            f"Clone repositories to {data_dir / 'repos'}/<name>; a value saved in .runtime/pagent.env from another setup "
            "(PAGENT_REPO_PATH, PAGENT_WORKTREE_ROOT, PAGENT_CODEX_BIN) has to be removed first"
        )


def cmd_bootstrap(args: argparse.Namespace, settings: Settings) -> int:
    from .bootstrap import agent_readiness, bootstrap
    from .gitutil import current_branch, is_work_tree

    if args.url:
        settings.api_url = check_api_url(args.url)
    root = project_root()
    isolation = check_isolation(args.isolation or settings.isolation or "sandbox")
    container = isolation == "container"
    # Host install: everything under .runtime. Docker deployment: under the mounted data directory.
    docker_data = _docker_data_dir(root)
    if container and not docker_data:
        raise ConfigError(f"container isolation is only for the Docker deployment, and {root / COMPOSE_ENV} does not exist "
                          "(run scripts/docker-setup.sh)")
    data_dir = docker_data or root / ".runtime"
    if bool(args.project) != bool(args.repo):
        raise ConfigError("--project and --repo must be given together (the default project is always the sample repo)")
    repo = Path(settings.repo_path or data_dir / "repos" / "sample-app").resolve()
    extra_repo = Path(args.repo).expanduser().resolve() if args.project else None
    codex_bin = args.codex_bin or settings.codex_bin or str(data_dir / "bin" / "codex")
    worktrees = Path(settings.worktree_root or data_dir / "worktrees").resolve()
    if docker_data:
        mounted = {"repository": repo, "worktree root": worktrees, "codex binary": Path(codex_bin)}
        if extra_repo:
            mounted[f"repository of project {args.project}"] = extra_repo
        _require_mounted(docker_data, mounted)
    if not (repo / ".git").exists():
        if docker_data:
            make = "scripts/docker-setup.sh"
        elif repo == (data_dir / "repos" / "sample-app").resolve():
            make = "scripts/make-sample-repo.sh"
        else:
            make = f"PAGENT_REPO_PATH={shlex.quote(str(repo))} scripts/make-sample-repo.sh"
        raise ConfigError(f"repository not found: {repo} (run {make})")
    extra = None
    if extra_repo:
        if not is_work_tree(extra_repo):
            raise ConfigError(f"not a git repository: {extra_repo}")
        base_ref = args.base_ref or current_branch(extra_repo)
        if not base_ref:
            raise ConfigError(f"{extra_repo} has a detached HEAD; pass --base-ref")
        extra = (args.project.strip(), extra_repo, base_ref)
    if not (os.path.isfile(codex_bin) and os.access(codex_bin, os.X_OK)):
        fix = "scripts/docker-setup.sh" if docker_data else "scripts/paperclip.sh link-codex"
        raise ConfigError(f"codex binary not found or link broken: {codex_bin} (run {fix})")
    gateway = _codex_gateway(args, settings)
    env_file = Path(os.environ.get("PAGENT_ENV_FILE") or default_env_file())

    def check_key(key: str) -> str | None:
        try:
            with PaperclipClient(settings.api_url, key) as c:
                return c.get("/agents/me").get("id")
        except PaperclipError:
            return None

    def check_board_key(key: str) -> bool:
        try:
            with PaperclipClient(settings.api_url, key) as c:
                me = c.get("/cli-auth/me")
                return bool(me.get("userId")) and me.get("source") != "local_implicit"
        except PaperclipError:
            return False

    with PaperclipClient(settings.api_url) as anonymous:
        mode = _health(anonymous).get("deploymentMode")
    if container and mode != "authenticated":
        # deploy/docker always runs authenticated; local_trusted means a host install
        # (scripts/paperclip.sh), where Codex without its sandbox has the user's whole account.
        raise ConfigError(f"container isolation is for the Paperclip of deploy/docker (authenticated mode), but {settings.api_url} "
                          f"runs in {mode} mode; use --isolation sandbox for a host install")
    board_key = _board_key(mode, settings, env_file, check_board_key)
    worktrees.mkdir(parents=True, exist_ok=True)

    with PaperclipClient(settings.api_url, board_key) as board:
        try:
            new, log = bootstrap(
                board, root=root, repo_path=repo, codex_bin=codex_bin, worktree_root=worktrees,
                existing=settings, key_checker=check_key, board_key_checker=check_board_key, extra_project=extra,
                codex_gateway=gateway, isolation=isolation,
            )
        except PaperclipError as exc:
            if exc.status in (401, 403):
                raise ConfigError(f"{exc}: board access refused (in authenticated mode the board API key must belong to an instance admin)") from exc
            raise
        write_env_file(env_file, new.as_env())
        agents = agent_readiness(board, new)
    public = {k: v for k, v in new.as_env().items() if not k.endswith("API_KEY")}
    return _emit({
        "ok": True, "env_file": str(env_file), "deployment_mode": mode or UNAVAILABLE,
        "deployment": f"docker (data directory {docker_data})" if docker_data else "host",
        "settings": public, "changes": log, "agents": agents,
    })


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


def cmd_board_login(args: argparse.Namespace, settings: Settings) -> int:
    """Board API key of an instance admin for an authenticated Paperclip, saved in pagent.env.

    Uses Paperclip's CLI login: pagent opens a challenge, the instance admin approves it in the
    browser, and the pending key becomes valid. The Paperclip CLI does the same, but needs
    Node 24, which does not run on the dev machine (glibc 2.17).
    """
    if args.url:
        settings.api_url = check_api_url(args.url)
    env_file = Path(os.environ.get("PAGENT_ENV_FILE") or default_env_file())
    with PaperclipClient(settings.api_url) as anonymous:
        health = _health(anonymous)
        mode = health.get("deploymentMode")
        if mode != "authenticated":
            raise ConfigError(f"Paperclip at {settings.api_url} runs in {mode} mode, which needs no login")
        if health.get("bootstrapStatus") == "bootstrap_pending":
            raise ConfigError(f"Paperclip at {settings.api_url} has no instance admin yet: open it in a browser, sign up and "
                              "claim the instance as first admin, then run board-login again")
        if settings.board_api_key and _instance_admin(settings.api_url, settings.board_api_key):
            return _emit({"ok": True, "changed": False, "env_file": str(env_file),
                          "message": "the saved board API key is valid and belongs to an instance admin"})
        challenge = anonymous.post("/cli-auth/challenges", {
            "command": "pagent board-login", "clientName": "pagent", "requestedAccess": "instance_admin_required",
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


def cmd_delegate(args: argparse.Namespace, settings: Settings) -> int:
    from .acceptance import AcceptanceSpec, Check
    from .delegate import delegate

    checks = [Check(name=f"check {i}", argv=_split(c), timeout_sec=args.check_timeout) for i, c in enumerate(args.check, 1)]
    spec = AcceptanceSpec(
        criteria=args.criterion,
        checks=checks,
        protected_paths=args.protect or [],
        require_changes=not args.allow_no_changes,
    )
    with _client(settings) as client:
        result = delegate(
            client, settings,
            title=args.title,
            description=_read_text_arg(args.description) or "",
            spec=spec,
            request_id=args.request_id,
            priority=args.priority,
            max_review_rounds=args.max_review_rounds,
            project_name=args.project,
        )
    return _emit({"ok": True, **result})


def cmd_list(args: argparse.Namespace, settings: Settings) -> int:
    from .report import list_tasks

    with _client(settings) as client:
        tasks = list_tasks(client, settings, project_name=args.project, status=args.status, limit=args.limit)
    return _emit({"ok": True, "tasks": tasks})


def cmd_status(args: argparse.Namespace, settings: Settings) -> int:
    from .report import build_report

    with _client(settings) as client:
        report = build_report(client, settings, args.issue, detail=False)
    return _emit({"ok": True, **report})


def cmd_report(args: argparse.Namespace, settings: Settings) -> int:
    from .report import build_report

    with _client(settings) as client:
        report = build_report(client, settings, args.issue, detail=True, include_diff=args.diff, log_bytes=args.log_bytes)
    return _emit({"ok": True, **report})


def cmd_cancel(args: argparse.Namespace, settings: Settings) -> int:
    from .report import cancel_task

    settings.require("board_api_key")
    with PaperclipClient(settings.api_url, settings.board_api_key) as client:
        return _emit({"ok": True, **cancel_task(client, settings, args.issue, args.reason)})


def cmd_info(args: argparse.Namespace, settings: Settings) -> int:
    from .bootstrap import agent_summary
    from .projects import list_projects

    settings.require("company_id")
    with _client(settings) as client:
        projects = list_projects(client, settings)
        agents = client.get(f"/companies/{settings.company_id}/agents")
    by_id = {a["id"]: a for a in agents}
    return _emit({
        "ok": True,
        "paperclip_ui": client.origin,
        "projects": projects,
        "executor": agent_summary(by_id.get(settings.codex_agent_id)),
        "verifier": agent_summary(by_id.get(settings.verifier_agent_id)),
        "rules": [
            "Tasks are verified by running the acceptance commands in the task's git worktree; only outcome=accepted means done.",
            "Nothing is merged or pushed automatically; the user reviews the agent branch and merges manually.",
        ],
    })


def cmd_verify(args: argparse.Namespace, settings: Settings | None) -> int:
    from .verifier import main as verifier_main

    return verifier_main()


def _split(command: str) -> list[str]:
    argv = shlex.split(command)
    if not argv:
        raise ValueError("empty --check command")
    return argv


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="pagent", description="Personal Agent OS integration layer")
    p.add_argument("--version", action="version", version=f"pagent {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    b = sub.add_parser("bootstrap", help="provision Paperclip company/projects/agents (run on the machine that runs Paperclip)")
    b.add_argument("--url", help="Paperclip address when it is not http://127.0.0.1:3100; saved in .runtime/pagent.env")
    b.add_argument("--project", help="also create or converge this project (requires --repo)")
    b.add_argument("--repo", help="local git repository bound to --project")
    b.add_argument("--base-ref", help="branch worktrees start from (default: the repository's current branch)")
    b.add_argument("--codex-bin", help="absolute path of the codex binary")
    b.add_argument("--codex-base-url", help="OpenAI-compatible model gateway (Responses API) for Codex instead of a ChatGPT login; saved")
    b.add_argument("--codex-model", help="model id served by that gateway; saved")
    b.add_argument("--codex-api-key-file", metavar="FILE",
                   help="file (mode 600) with the gateway key; stored as a Paperclip secret, needed once and to rotate")
    b.add_argument("--isolation", choices=ISOLATION_MODES,
                   help="sandbox (default): Codex keeps its sandbox and checks run in `codex sandbox`; container: only for "
                        "deploy/docker when the sandbox cannot start in the container, which is then the only boundary; saved")
    b.set_defaults(func=cmd_bootstrap)

    bl = sub.add_parser("board-login", help="get a board API key of an instance admin (authenticated Paperclip), approved in the browser")
    bl.add_argument("--url", help="Paperclip address when it is not http://127.0.0.1:3100; saved in .runtime/pagent.env")
    bl.set_defaults(func=cmd_board_login)

    d = sub.add_parser("delegate", help="create a verified coding task for Codex (idempotent)")
    d.add_argument("--title", required=True)
    d.add_argument("--project", help="project name from `pagent info` (default: the default project)")
    d.add_argument("--description", help="task description; '-' reads stdin, '@file' reads a file")
    d.add_argument("--criterion", action="append", required=True, help="acceptance criterion (repeatable)")
    d.add_argument("--check", action="append", required=True, help="acceptance command, e.g. 'python3 -m unittest -q' (repeatable)")
    d.add_argument("--check-timeout", type=int, default=600)
    d.add_argument("--protect", action="append", help="repo-relative path that must not change (repeatable)")
    d.add_argument("--allow-no-changes", action="store_true", help="accept even when the diff is empty")
    d.add_argument("--request-id", help="stable id of the originating request (e.g. chat message id)")
    d.add_argument("--priority", choices=["critical", "high", "medium", "low"], default="medium")
    d.add_argument("--max-review-rounds", type=int, default=2)
    d.set_defaults(func=cmd_delegate)

    i = sub.add_parser("info", help="projects, repository paths and agents (no secrets)")
    i.set_defaults(func=cmd_info)

    ls = sub.add_parser("list", help="list tasks (all projects unless --project)")
    ls.add_argument("--project", help="only this project")
    ls.add_argument("--status", help="comma separated statuses")
    ls.add_argument("--limit", type=int, default=20)
    ls.set_defaults(func=cmd_list)

    for name, func, helptext in (("status", cmd_status, "short status of one task"), ("report", cmd_report, "evidence report of one task")):
        s = sub.add_parser(name, help=helptext)
        s.add_argument("issue", help="issue id or identifier (e.g. PAG-3)")
        if name == "report":
            s.add_argument("--diff", action="store_true", help="include the verified diff")
            s.add_argument("--log-bytes", type=int, default=0, help="include the last N bytes of the latest run log")
        s.set_defaults(func=func)

    c = sub.add_parser("cancel", help="cancel a task (stops its active run)")
    c.add_argument("issue")
    c.add_argument("--reason", required=True)
    c.set_defaults(func=cmd_cancel)

    # The verifier uses only what Paperclip injects (PAPERCLIP_API_URL, run token).
    v = sub.add_parser("verify", help="acceptance verifier entrypoint (run by Paperclip)")
    v.set_defaults(func=cmd_verify, needs_settings=False)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        settings = Settings.load() if getattr(args, "needs_settings", True) else None
        return args.func(args, settings)
    except PaperclipError as exc:
        error = {"type": type(exc).__name__, **exc.to_dict()}
        if exc.status == 401:
            error["hint"] = ("Paperclip did not accept the saved key. PAPERCLIP_API_URL in .runtime/pagent.env may now reach a "
                             "different Paperclip (for example a port forward took the port), or the key was revoked.")
        return _emit({"ok": False, "error": error}, 1)
    except (ConfigError, ValueError, OSError) as exc:
        return _emit({"ok": False, "error": {"type": type(exc).__name__, "message": str(exc)}}, 1)


if __name__ == "__main__":
    sys.exit(main())
