"""Idempotent provisioning of the Paperclip objects Personal Agent OS needs.

Runs as the board. In `local_trusted` mode a request without a bearer token
from localhost is the board user; that is the only reason bootstrap must run
on the Paperclip host. Re-running converges existing objects to the desired
configuration and keeps their IDs.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .config import ConfigError, Settings
from .paperclip import PaperclipClient, PaperclipError, items

COMPANY_NAME = "Personal Agent OS"
GOAL_TITLE = "Phase 1 MVP: delegate coding work with verified results"
PROJECT_NAME = "sample-app"
HERMES_AGENT = "Hermes"
CODEX_AGENT = "Codex Engineer"
VERIFIER_AGENT = "Acceptance Verifier"
KEY_NAME = "pagent-cli"
BOARD_KEY_NAME = "pagent-board-cancel"


def desired_agents(root: Path, codex_bin: str, worktree_root: Path) -> dict[str, dict[str, Any]]:
    return {
        HERMES_AGENT: {
            "role": "general",
            "title": "Personal assistant (API identity for pagent; never executed by Paperclip)",
            "capabilities": "Plans work and delegates tasks on behalf of the user through pagent.",
            "adapterType": "process",
            "adapterConfig": {"command": "/usr/bin/false", "timeoutSec": 5},
            "runtimeConfig": {"heartbeat": {"enabled": False, "wakeOnDemand": False, "wakeOnAssignment": False}},
        },
        CODEX_AGENT: {
            "role": "engineer",
            "title": "Coding agent (OpenAI Codex CLI, sandboxed git worktree)",
            "capabilities": "Implements code changes and runs tests inside an isolated git worktree.",
            "adapterType": "codex_local",
            "runner": "legacy",
            "adapterConfig": {
                "engine": "cli",
                "command": codex_bin,
                "dangerouslyBypassApprovalsAndSandbox": False,
                "timeoutSec": 1800,
                "graceSec": 20,
            },
            "runtimeConfig": {"heartbeat": {"enabled": False, "wakeOnDemand": True, "maxConcurrentRuns": 1}},
        },
        VERIFIER_AGENT: {
            "role": "qa",
            "title": "Deterministic acceptance verifier (pagent verify)",
            "capabilities": "Runs the acceptance commands of a task in its workspace and approves or requests changes.",
            "adapterType": "process",
            "adapterConfig": {
                "command": str(root / "bin" / "pagent-verify"),
                "args": [],
                "cwd": str(root),
                "env": {
                    "PAGENTOS_HOME": str(root),
                    "PAGENT_CODEX_BIN": codex_bin,
                    "PAGENT_WORKTREE_ROOT": str(worktree_root),
                },
                "timeoutSec": 1800,
                "graceSec": 15,
            },
            "runtimeConfig": {"heartbeat": {"enabled": False, "wakeOnDemand": True, "maxConcurrentRuns": 1}},
        },
    }


def project_policy(worktree_root: Path, base_ref: str = "main") -> dict[str, Any]:
    return {
        "enabled": True,
        "defaultMode": "isolated_workspace",
        "allowIssueOverride": False,
        "workspaceStrategy": {
            "type": "git_worktree",
            "baseRef": base_ref,
            "branchTemplate": "agent/{{issue.identifier}}-{{slug}}",
            "worktreeParentDir": str(worktree_root),
        },
    }


def ensure_project(board: PaperclipClient, company_id: str, goal_id: str, *, name: str, repo_path: Path,
                   base_ref: str, worktree_root: Path, log: list[str], description: str | None = None) -> dict[str, Any]:
    """Create the project or converge its worktree policy. One project is bound to one repository."""
    policy = project_policy(worktree_root, base_ref)
    workspace = {"name": name, "cwd": str(repo_path), "repoRef": base_ref, "isPrimary": True}
    project = _find(items(board.get(f"/companies/{company_id}/projects")), "name", name)
    if not project:
        project = board.post(f"/companies/{company_id}/projects", {
            "name": name,
            "description": description or f"Repository {repo_path}",
            "goalIds": [goal_id],
            "status": "in_progress",
            "workspace": workspace,
            "executionWorkspacePolicy": policy,
        })
        log.append(f"created project {name} {project['id']} ({repo_path}, base {base_ref})")
        return project
    bound = [w.get("cwd") for w in items(board.get(f"/projects/{project['id']}/workspaces")) if w.get("cwd")]
    if bound and str(repo_path) not in bound:
        raise ConfigError(f"project {name} is already bound to {', '.join(bound)}; choose another project name")
    board.patch(f"/projects/{project['id']}", {"executionWorkspacePolicy": policy})
    if not bound:
        board.post(f"/projects/{project['id']}/workspaces", workspace)
        log.append(f"added workspace {repo_path} to project {name}")
    return project


def _find(rows: list[dict[str, Any]], field: str, value: str) -> dict[str, Any] | None:
    for row in rows:
        if row.get(field) == value and row.get("status") not in ("archived", "terminated"):
            return row
    return None


def bootstrap(
    board: PaperclipClient,
    *,
    root: Path,
    repo_path: Path,
    codex_bin: str,
    worktree_root: Path,
    existing: Settings,
    key_checker: Any = None,
    board_key_checker: Any = None,
    base_ref: str = "main",
    extra_project: tuple[str, Path, str] | None = None,
) -> tuple[Settings, list[str]]:
    """Return (settings, log). `key_checker(key) -> agent_id | None` validates a saved key.

    The default project (PROJECT_NAME, `repo_path`) is always converged; `extra_project`
    (name, repo path, base ref) adds or converges one more repository-bound project.
    """
    log: list[str] = []
    board.get("/health")

    flags = board.get("/instance/settings/experimental")
    if not flags.get("enableIsolatedWorkspaces"):
        board.patch("/instance/settings/experimental", {"enableIsolatedWorkspaces": True})
        log.append("enabled experimental isolated workspaces")

    me = board.get("/cli-auth/me")
    board_user_id = me.get("userId") or (me.get("user") or {}).get("id")

    company = _find(items(board.get("/companies")), "name", COMPANY_NAME)
    if not company:
        company = board.post("/companies", {"name": COMPANY_NAME, "description": "Personal agent control plane (Hermes -> Paperclip -> Codex)."})
        log.append(f"created company {company['id']}")
    cid = company["id"]

    goal = _find(items(board.get(f"/companies/{cid}/goals")), "title", GOAL_TITLE)
    if not goal:
        goal = board.post(f"/companies/{cid}/goals", {"title": GOAL_TITLE, "level": "company", "status": "active"})
        log.append(f"created goal {goal['id']}")

    project = ensure_project(board, cid, goal["id"], name=PROJECT_NAME, repo_path=repo_path, base_ref=base_ref,
                             worktree_root=worktree_root, log=log, description="MVP test repository (local git, no remote).")
    pid = project["id"]
    if extra_project:
        extra_name, extra_repo, extra_ref = extra_project
        ensure_project(board, cid, goal["id"], name=extra_name, repo_path=extra_repo, base_ref=extra_ref,
                       worktree_root=worktree_root, log=log)

    agents = items(board.get(f"/companies/{cid}/agents"))
    ids: dict[str, str] = {}
    for name, spec in desired_agents(root, codex_bin, worktree_root).items():
        row = _find(agents, "name", name)
        if not row:
            row = board.post(f"/companies/{cid}/agents", {"name": name, **spec})
            log.append(f"created agent {name} {row['id']}")
        else:
            patch = {k: spec[k] for k in ("title", "capabilities", "adapterConfig", "runtimeConfig")}
            board.patch(f"/agents/{row['id']}", patch)
            # A harness check that failed (e.g. Codex not logged in yet) pauses
            # automatic verification; re-running bootstrap retries it once.
            if row.get("status") == "paused" and row.get("lifecycleState") == "verifying" and row.get("lifecycleError"):
                board.post(f"/agents/{row['id']}/lifecycle/retry", {})
                log.append(f"retried harness verification for {name} (was: {row['lifecycleError'][:80]})")
        ids[name] = row["id"]

    api_key = existing.api_key
    if not (api_key and key_checker and key_checker(api_key) == ids[HERMES_AGENT]):
        created = board.post(f"/agents/{ids[HERMES_AGENT]}/keys", {"name": KEY_NAME, "scope": {"kind": "standard"}})
        api_key = created.get("token")
        if not api_key:
            raise PaperclipError("key creation returned no token")
        log.append("created Hermes API key")

    # Board key: used only by `pagent cancel` (acting as the user). Agent keys
    # cannot update issues outside a heartbeat run.
    board_key = existing.board_api_key
    if not (board_key and board_key_checker and board_key_checker(board_key)):
        created = board.post("/board-api-keys", {"name": BOARD_KEY_NAME, "requestedCompanyId": cid})
        board_key = created.get("token") or created.get("key")
        if not board_key:
            raise PaperclipError("board key creation returned no token")
        log.append("created board API key for cancellation")

    settings = Settings(
        api_url=existing.api_url,
        api_key=api_key,
        board_api_key=board_key,
        company_id=cid,
        project_id=pid,
        goal_id=goal["id"],
        hermes_agent_id=ids[HERMES_AGENT],
        codex_agent_id=ids[CODEX_AGENT],
        verifier_agent_id=ids[VERIFIER_AGENT],
        responsible_user_id=board_user_id,
        repo_path=str(repo_path),
        worktree_root=str(worktree_root),
        codex_bin=codex_bin,
    )
    return settings, log
