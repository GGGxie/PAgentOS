"""pagent command line.

Every command prints one JSON document on stdout. Exit code 0 means the
command did what it reported; non-zero means it failed and the JSON carries an
`error` object. Hermes parses this output; humans can pipe it to `jq`.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .config import ConfigError, Settings, default_env_file, project_root, write_env_file
from .paperclip import PaperclipClient, PaperclipError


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


def cmd_bootstrap(args: argparse.Namespace, settings: Settings) -> int:
    from .bootstrap import bootstrap

    from .gitutil import current_branch, is_work_tree

    root = project_root()
    if bool(args.project) != bool(args.repo):
        raise ConfigError("--project and --repo must be given together (the default project is always the sample repo)")
    repo = Path(settings.repo_path or root / ".runtime" / "repos" / "sample-app").resolve()
    if not (repo / ".git").exists():
        raise ConfigError(f"repository not found: {repo} (run scripts/make-sample-repo.sh)")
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
    worktrees = Path(settings.worktree_root or root / ".runtime" / "worktrees").resolve()
    worktrees.mkdir(parents=True, exist_ok=True)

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

    with PaperclipClient(settings.api_url) as board:
        new, log = bootstrap(
            board, root=root, repo_path=repo, codex_bin=codex_bin, worktree_root=worktrees,
            existing=settings, key_checker=check_key, board_key_checker=check_board_key, extra_project=extra,
        )
    env_file = Path(os.environ.get("PAGENT_ENV_FILE") or default_env_file())
    write_env_file(env_file, new.as_env())
    public = {k: v for k, v in new.as_env().items() if not k.endswith("API_KEY")}
    return _emit({"ok": True, "env_file": str(env_file), "settings": public, "changes": log})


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
    from .projects import list_projects

    settings.require("company_id")
    with _client(settings) as client:
        projects = list_projects(client, settings)
        agents = client.get(f"/companies/{settings.company_id}/agents")
    by_id = {a["id"]: a for a in agents}
    pick = lambda aid: {k: by_id.get(aid, {}).get(k) for k in ("name", "status", "adapterType")} if aid else None  # noqa: E731
    return _emit({
        "ok": True,
        "paperclip_ui": client.origin,
        "projects": projects,
        "executor": pick(settings.codex_agent_id),
        "verifier": pick(settings.verifier_agent_id),
        "rules": [
            "Tasks are verified by running the acceptance commands in the task's git worktree; only outcome=accepted means done.",
            "Nothing is merged or pushed automatically; the user reviews the agent branch and merges manually.",
        ],
    })


def cmd_verify(args: argparse.Namespace, settings: Settings) -> int:
    from .verifier import main as verifier_main

    return verifier_main()


def _split(command: str) -> list[str]:
    import shlex

    argv = shlex.split(command)
    if not argv:
        raise ValueError("empty --check command")
    return argv


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="pagent", description="Personal Agent OS integration layer")
    p.add_argument("--version", action="version", version=f"pagent {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    b = sub.add_parser("bootstrap", help="provision Paperclip company/projects/agents (board, localhost)")
    b.add_argument("--project", help="also create or converge this project (requires --repo)")
    b.add_argument("--repo", help="local git repository bound to --project")
    b.add_argument("--base-ref", help="branch worktrees start from (default: the repository's current branch)")
    b.add_argument("--codex-bin", help="absolute path of the codex binary")
    b.set_defaults(func=cmd_bootstrap)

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

    i = sub.add_parser("info", help="project, repository path and agents (no secrets)")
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

    v = sub.add_parser("verify", help="acceptance verifier entrypoint (run by Paperclip)")
    v.set_defaults(func=cmd_verify)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        settings = Settings.load()
        return args.func(args, settings)
    except PaperclipError as exc:
        return _emit({"ok": False, "error": {"type": type(exc).__name__, **exc.to_dict()}}, 1)
    except (ConfigError, ValueError, OSError) as exc:
        return _emit({"ok": False, "error": {"type": type(exc).__name__, "message": str(exc)}}, 1)


if __name__ == "__main__":
    sys.exit(main())
