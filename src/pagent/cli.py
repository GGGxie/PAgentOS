"""pagent command line.

Every command prints one JSON document on stdout. Exit code 0 means the
command did what it reported; non-zero means it failed and the JSON carries an
`error` object. Hermes parses this output; humans can pipe it to `jq`.

`--source NAME` (or $PAGENT_SOURCE) selects the Paperclip instance; see
`pagent source list` and config.py.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .config import (
    DEFAULT_SOURCE,
    ConfigError,
    Settings,
    Source,
    check_api_url,
    check_gateway_url,
    check_model_id,
    list_sources,
    parse_env_file,
    project_root,
    read_key_file,
    resolve_source,
    validate_source_name,
    write_env_file,
)
from .paperclip import PaperclipClient, PaperclipError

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


def _source_arg(args: argparse.Namespace) -> str | None:
    return getattr(args, "source", None)


def _health(client: PaperclipClient) -> dict[str, Any]:
    """GET /api/health without credentials."""
    health = client.get("/health")
    if not isinstance(health, dict) or "status" not in health:
        raise PaperclipError(f"{client.base}/health did not answer like Paperclip")
    return health


def _board_key(mode: str | None, settings: Settings, source: Source, checker: Any) -> str | None:
    """Credential for board calls. local_trusted: none (a loopback request without a token is the board)."""
    if mode in (None, "local_trusted"):
        return None
    where = f"PAGENT_BOARD_API_KEY in {source.env_file}" + (" or the environment" if source.is_default else "")
    if not settings.board_api_key:
        raise ConfigError(
            f"Paperclip at {settings.api_url} runs in {mode} mode: bootstrap needs a board API key of an instance admin "
            f"in {where}. `paperclipai auth login --api-base {settings.api_url} --instance-admin` creates one and stores it "
            "in ~/.paperclip/auth.json"
        )
    if not checker(settings.board_api_key):
        raise ConfigError(f"the board API key ({where}) was rejected by {settings.api_url}")
    return settings.board_api_key


def _codex_gateway(args: argparse.Namespace, settings: Settings) -> Any:
    """Gateway for the Codex Engineer from flags or the source file; None keeps Codex's own login."""
    from .bootstrap import CodexGateway

    base_url = args.codex_base_url or settings.codex_base_url
    model = args.codex_model or settings.codex_model
    if not (base_url or model or args.codex_api_key_file):
        return None
    if not (base_url and model):
        raise ConfigError("the Codex gateway needs both --codex-base-url and --codex-model")
    api_key = read_key_file(args.codex_api_key_file) if args.codex_api_key_file else None
    return CodexGateway(check_gateway_url(base_url), check_model_id(model), api_key)


def cmd_bootstrap(args: argparse.Namespace, _settings: Settings | None) -> int:
    from .bootstrap import agent_readiness, bootstrap
    from .gitutil import current_branch, is_work_tree

    source = resolve_source(_source_arg(args))
    if not source.is_default and not source.exists() and not args.url:
        raise ConfigError(
            f"unknown Paperclip source {source.name!r}: pass --url to create it (run this on the Paperclip host), "
            "or import a source bootstrapped elsewhere with `pagent source add`"
        )
    settings = Settings.load(source.name, allow_new=True)
    if args.url:
        settings.api_url = check_api_url(args.url)

    root = project_root()
    if bool(args.project) != bool(args.repo):
        raise ConfigError("--project and --repo must be given together (the default project is always the sample repo)")
    repo = Path(settings.repo_path or source.default_repo_path()).resolve()
    if not (repo / ".git").exists():
        script_default = (root / ".runtime" / "repos" / "sample-app").resolve()
        make = "scripts/make-sample-repo.sh" if repo == script_default else f"PAGENT_REPO_PATH={shlex.quote(str(repo))} scripts/make-sample-repo.sh"
        raise ConfigError(f"repository not found: {repo} (run {make})")
    extra = None
    if args.project:
        extra_repo = Path(args.repo).expanduser().resolve()
        if not is_work_tree(extra_repo):
            raise ConfigError(f"not a git repository: {extra_repo}")
        base_ref = args.base_ref or current_branch(extra_repo)
        if not base_ref:
            raise ConfigError(f"{extra_repo} has a detached HEAD; pass --base-ref")
        extra = (args.project.strip(), extra_repo, base_ref)
    codex_bin = args.codex_bin or settings.codex_bin or str(root / ".runtime" / "bin" / "codex")
    if not (os.path.isfile(codex_bin) and os.access(codex_bin, os.X_OK)):
        raise ConfigError(f"codex binary not found or link broken: {codex_bin} (run scripts/paperclip.sh link-codex)")
    worktrees = Path(settings.worktree_root or source.default_worktree_root()).resolve()
    gateway = _codex_gateway(args, settings)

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
    board_key = _board_key(mode, settings, source, check_board_key)
    worktrees.mkdir(parents=True, exist_ok=True)

    with PaperclipClient(settings.api_url, board_key) as board:
        try:
            new, log = bootstrap(
                board, root=root, repo_path=repo, codex_bin=codex_bin, worktree_root=worktrees,
                existing=settings, key_checker=check_key, board_key_checker=check_board_key, extra_project=extra,
                codex_gateway=gateway,
            )
        except PaperclipError as exc:
            if exc.status in (401, 403):
                raise ConfigError(f"{exc}: board access refused (in authenticated mode the board API key must belong to an instance admin)") from exc
            raise
        write_env_file(source.env_file, new.as_env())
        agents = agent_readiness(board, new)
    public = {k: v for k, v in new.as_env().items() if not k.endswith("API_KEY")}
    return _emit({
        "ok": True, "source": source.name, "env_file": str(source.env_file), "deployment_mode": mode or UNAVAILABLE,
        "settings": public, "changes": log, "agents": agents,
    })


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
        "source": {"name": settings.source, "api_url": settings.api_url},
        "paperclip_ui": client.origin,
        "projects": projects,
        "executor": agent_summary(by_id.get(settings.codex_agent_id)),
        "verifier": agent_summary(by_id.get(settings.verifier_agent_id)),
        "rules": [
            "Tasks are verified by running the acceptance commands in the task's git worktree; only outcome=accepted means done.",
            "Nothing is merged or pushed automatically; the user reviews the agent branch and merges manually.",
        ],
    })


def probe_source(source: Source, settings: Settings, *, timeout: float = 3.0, transport: Any = None) -> dict[str, Any]:
    """One `source list` row: unauthenticated health check, then the source's agent key reads its company. No retries."""
    row: dict[str, Any] = {
        "name": source.name, "env_file": str(source.env_file), "configured": source.exists(), "api_url": settings.api_url,
        "reachable": False, "version": UNAVAILABLE, "deployment_mode": UNAVAILABLE,
        "company": {"id": settings.company_id, "name": UNAVAILABLE} if settings.company_id else UNAVAILABLE,
        "auth": UNAVAILABLE if settings.api_key else "missing", "error": None,
    }
    opts = {"timeout": timeout, "get_retries": 0, "transport": transport}
    try:
        with PaperclipClient(settings.api_url, **opts) as anonymous:
            health = _health(anonymous)
    except PaperclipError as exc:
        row["error"] = str(exc)
        return row
    row.update(reachable=True, version=health.get("version") or UNAVAILABLE,
               deployment_mode=health.get("deploymentMode") or UNAVAILABLE)
    if settings.api_key and settings.company_id:
        try:
            with PaperclipClient(settings.api_url, settings.api_key, **opts) as client:
                company = client.get(f"/companies/{settings.company_id}")
        except PaperclipError as exc:
            row["auth"] = f"rejected (HTTP {exc.status})" if exc.status in (401, 403) else UNAVAILABLE
            row["error"] = str(exc)
        else:
            row["auth"] = "ok"
            row["company"] = {"id": company.get("id"), "name": company.get("name"), "issue_prefix": company.get("issuePrefix")}
    return row


def cmd_source_list(args: argparse.Namespace, _settings: Settings | None) -> int:
    current = resolve_source(_source_arg(args))
    rows = [{"current": src.name == current.name, **probe_source(src, Settings.load(src.name))} for src in list_sources()]
    out: dict[str, Any] = {"ok": True, "current": current.name, "sources": rows}
    if not any(row["current"] for row in rows):
        out["warning"] = f"the selected source {current.name!r} does not exist ({current.env_file})"
    return _emit(out)


def cmd_source_add(args: argparse.Namespace, _settings: Settings | None) -> int:
    name = validate_source_name(args.name.strip())
    if name == DEFAULT_SOURCE:
        raise ConfigError("'default' is the Paperclip bootstrapped on this machine (.runtime/pagent.env) and cannot be imported; choose another name")
    url = check_api_url(args.url)
    source = resolve_source(name)
    if source.exists() and not args.force:
        raise ConfigError(f"source {name} already exists ({source.env_file}); pass --force to replace it")
    values: dict[str, str] = {}
    ignored: list[str] = []
    if args.from_file:
        path = Path(args.from_file).expanduser()
        if not path.is_file():
            raise ConfigError(f"file not found: {path}")
        for key, value in parse_env_file(path).items():
            if key in Settings._KEYS and value:
                values[key] = value
            else:
                ignored.append(key)
    # The host writes the address it reaches Paperclip at; this machine may
    # reach it through a tunnel on another port.
    file_url = values.get("PAPERCLIP_API_URL")
    values["PAPERCLIP_API_URL"] = url
    write_env_file(source.env_file, values)
    out: dict[str, Any] = {
        "ok": True,
        "source": probe_source(source, Settings.load(name)),
        "imported": sorted(k for k in values if k != "PAPERCLIP_API_URL"),
        "ignored": sorted(ignored),
    }
    if file_url and file_url != url:
        out["api_url_in_file"] = file_url
    return _emit(out)


def cmd_verify(args: argparse.Namespace, settings: Settings | None) -> int:
    from .verifier import main as verifier_main

    return verifier_main()


def _split(command: str) -> list[str]:
    argv = shlex.split(command)
    if not argv:
        raise ValueError("empty --check command")
    return argv


def build_parser() -> argparse.ArgumentParser:
    # Accepted before or after the command: `pagent --source x list` and `pagent list --source x`.
    source_opt = argparse.ArgumentParser(add_help=False)
    source_opt.add_argument("--source", metavar="NAME", default=argparse.SUPPRESS,
                            help="Paperclip source (default: $PAGENT_SOURCE, else 'default'); see `pagent source list`")

    p = argparse.ArgumentParser(prog="pagent", description="Personal Agent OS integration layer", parents=[source_opt])
    p.add_argument("--version", action="version", version=f"pagent {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    b = sub.add_parser("bootstrap", parents=[source_opt], help="provision Paperclip company/projects/agents (run on the Paperclip host)")
    b.add_argument("--url", help="Paperclip address; creates a named source that does not exist yet, or changes the address of the same instance")
    b.add_argument("--project", help="also create or converge this project (requires --repo)")
    b.add_argument("--repo", help="local git repository bound to --project")
    b.add_argument("--base-ref", help="branch worktrees start from (default: the repository's current branch)")
    b.add_argument("--codex-bin", help="absolute path of the codex binary")
    b.add_argument("--codex-base-url", help="OpenAI-compatible model gateway (Responses API) for Codex instead of a ChatGPT login; saved in the source")
    b.add_argument("--codex-model", help="model id served by that gateway; saved in the source")
    b.add_argument("--codex-api-key-file", metavar="FILE",
                   help="file (mode 600) with the gateway key; stored as a Paperclip secret, needed once and to rotate")
    b.set_defaults(func=cmd_bootstrap, needs_settings=False)

    sp = sub.add_parser("source", help="list or import Paperclip sources (one source = one Paperclip instance)")
    ssub = sp.add_subparsers(dest="source_command", required=True)
    sl = ssub.add_parser("list", help="every source with address, reachability, version, deployment mode and company")
    sl.set_defaults(func=cmd_source_list, needs_settings=False)
    sa = ssub.add_parser("add", help="import a source that `pagent bootstrap` wrote on its Paperclip host")
    sa.add_argument("name", help="lowercase letters, digits and '-'")
    sa.add_argument("--url", required=True, help="that Paperclip as reached from this machine, e.g. http://127.0.0.1:3101 through an SSH tunnel")
    sa.add_argument("--from", dest="from_file", metavar="FILE", help="env file written by bootstrap on the Paperclip host; only pagent keys are imported")
    sa.add_argument("--force", action="store_true", help="replace an existing source")
    sa.set_defaults(func=cmd_source_add, needs_settings=False)

    d = sub.add_parser("delegate", parents=[source_opt], help="create a verified coding task for Codex (idempotent)")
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

    i = sub.add_parser("info", parents=[source_opt], help="source, projects, repository paths and agents (no secrets)")
    i.set_defaults(func=cmd_info)

    ls = sub.add_parser("list", parents=[source_opt], help="list tasks (all projects unless --project)")
    ls.add_argument("--project", help="only this project")
    ls.add_argument("--status", help="comma separated statuses")
    ls.add_argument("--limit", type=int, default=20)
    ls.set_defaults(func=cmd_list)

    for name, func, helptext in (("status", cmd_status, "short status of one task"), ("report", cmd_report, "evidence report of one task")):
        s = sub.add_parser(name, parents=[source_opt], help=helptext)
        s.add_argument("issue", help="issue id or identifier (e.g. PAG-3)")
        if name == "report":
            s.add_argument("--diff", action="store_true", help="include the verified diff")
            s.add_argument("--log-bytes", type=int, default=0, help="include the last N bytes of the latest run log")
        s.set_defaults(func=func)

    c = sub.add_parser("cancel", parents=[source_opt], help="cancel a task (stops its active run)")
    c.add_argument("issue")
    c.add_argument("--reason", required=True)
    c.set_defaults(func=cmd_cancel)

    # The verifier uses only what Paperclip injects (PAPERCLIP_API_URL, run token); no source.
    v = sub.add_parser("verify", help="acceptance verifier entrypoint (run by Paperclip)")
    v.set_defaults(func=cmd_verify, needs_settings=False)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        settings = Settings.load(_source_arg(args)) if getattr(args, "needs_settings", True) else None
        return args.func(args, settings)
    except PaperclipError as exc:
        error = {"type": type(exc).__name__, **exc.to_dict()}
        if exc.status == 401:
            error["hint"] = ("Paperclip did not accept this source's key. The address may now reach a different Paperclip "
                             "(for example a port forward took the port), or the key was revoked; check `pagent source list`.")
        return _emit({"ok": False, "error": error}, 1)
    except (ConfigError, ValueError, OSError) as exc:
        return _emit({"ok": False, "error": {"type": type(exc).__name__, "message": str(exc)}}, 1)


if __name__ == "__main__":
    sys.exit(main())
