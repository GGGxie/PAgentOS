"""Idempotent provisioning of the Paperclip objects Personal Agent OS needs.

Runs as the board: in `local_trusted` mode a request without a bearer token
from localhost is the board user; in `authenticated` mode the caller passes a
board API key. Bootstrap must run on the Paperclip host because the agent
configuration it writes (codex binary, verifier command, repository and
worktree locations) consists of paths on the machine that executes the agents.
In the Docker deployment it runs on the Docker host: deploy/docker mounts the
checkout and the data directory into the container at the same paths.
Re-running converges existing objects to the desired configuration and keeps
their IDs.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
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
CODEX_SECRET_NAME = "pagent-codex-gateway-key"
CODEX_PROVIDER_ID = "pagent_gateway"


@dataclass(frozen=True)
class CodexGateway:
    """OpenAI-compatible model gateway (Responses API) used by the Codex Engineer instead of a ChatGPT login."""

    base_url: str
    model: str
    # Only set when the Paperclip secret is created or rotated.
    api_key: str | None = field(default=None, repr=False)


def codex_gateway_config(gateway: CodexGateway, secret_id: str) -> dict[str, Any]:
    """adapterConfig fields that route Codex to the gateway.

    Codex 0.160.0 has no environment variable for a custom endpoint (it ignores
    OPENAI_BASE_URL), so the provider is defined with `-c` overrides in
    extraArgs. Paperclip passes extraArgs to every run and to the hello probe of
    its harness check; PAPERCLIP_CODEX_PROVIDERS reaches runs but not the probe,
    which would leave the agent paused. The key is read from OPENAI_API_KEY
    because Paperclip refuses to launch Codex without that variable or a
    ChatGPT login. The variable is a reference to a Paperclip secret.
    """
    provider = f"model_providers.{CODEX_PROVIDER_ID}"
    overrides = {
        "model_provider": CODEX_PROVIDER_ID,
        f"{provider}.name": "Company LLM gateway",
        f"{provider}.base_url": gateway.base_url,
        f"{provider}.env_key": "OPENAI_API_KEY",
        f"{provider}.wire_api": "responses",
    }
    extra_args: list[str] = []
    for key, value in overrides.items():
        extra_args += ["-c", f"{key}={json.dumps(value)}"]  # a JSON string is a valid TOML basic string
    return {
        "model": gateway.model,
        "extraArgs": extra_args,
        "env": {"OPENAI_API_KEY": {"type": "secret_ref", "secretId": secret_id, "version": "latest"}},
    }


def ensure_codex_secret(board: PaperclipClient, company_id: str, api_key: str | None, log: list[str]) -> str:
    """Id of the company secret holding the gateway key; created or rotated only when a key is given."""
    rows = items(board.get(f"/companies/{company_id}/secrets"))
    existing = next((r for r in rows if r.get("name") == CODEX_SECRET_NAME and r.get("status", "active") == "active"), None)
    if existing and api_key:
        board.post(f"/secrets/{existing['id']}/rotate", {"value": api_key})
        log.append(f"rotated Paperclip secret {CODEX_SECRET_NAME}")
        return existing["id"]
    if existing:
        return existing["id"]
    if not api_key:
        raise ConfigError(f"Paperclip has no secret {CODEX_SECRET_NAME} yet: pass --codex-api-key-file FILE once to store the gateway key")
    created = board.post(f"/companies/{company_id}/secrets", {
        "name": CODEX_SECRET_NAME,
        "value": api_key,
        "description": "Model gateway key of the Codex Engineer (written by pagent bootstrap)",
    })
    log.append(f"stored the gateway key as Paperclip secret {CODEX_SECRET_NAME}")
    return created["id"]


def desired_agents(root: Path, codex_bin: str, worktree_root: Path,
                   codex_overrides: dict[str, Any] | None = None, *, isolation: str = "sandbox") -> dict[str, dict[str, Any]]:
    """Agent specs. Container isolation is for a Docker deployment whose container cannot start the
    Codex sandbox: Codex runs without it and the Paperclip container is the boundary (ADR-0007)."""
    container = isolation == "container"
    codex_config: dict[str, Any] = {
        "engine": "cli",
        "command": codex_bin,
        "dangerouslyBypassApprovalsAndSandbox": container,
        "timeoutSec": 1800,
        "graceSec": 20,
        **(codex_overrides or {}),
    }
    codex_title = ("Coding agent (OpenAI Codex CLI, git worktree, isolated by the Paperclip container)" if container
                   else "Coding agent (OpenAI Codex CLI, sandboxed git worktree)")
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
            "title": codex_title,
            "capabilities": "Implements code changes and runs tests inside an isolated git worktree.",
            "adapterType": "codex_local",
            "runner": "legacy",
            "adapterConfig": codex_config,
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
                    "PAGENT_ISOLATION": isolation,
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


def agent_summary(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {k: row.get(k) for k in ("name", "status", "adapterType", "lifecycleState", "lifecycleError")}


TRANSITIONAL_LIFECYCLE = {"preparing", "verifying", "resuming"}


def agent_readiness(board: PaperclipClient, settings: Settings, *, wait_sec: float = 90.0,
                    interval: float = 3.0) -> list[dict[str, Any] | None]:
    """Lifecycle of the three provisioned agents.

    Paperclip checks an agent's adapter after it is created or reconfigured
    (the command exists on the Paperclip host, the CLI is logged in); on
    2026.1117.0 this took 40-70 s for new agents. A failed check keeps the
    agent paused with `lifecycleError` set. Checks still running are waited
    for, at most `wait_sec`; whatever state remains is reported as is.
    """
    wanted = [settings.hermes_agent_id, settings.codex_agent_id, settings.verifier_agent_id]
    deadline = time.monotonic() + wait_sec
    while True:
        rows = {a["id"]: a for a in items(board.get(f"/companies/{settings.company_id}/agents"))}
        running = [i for i in wanted if rows.get(i, {}).get("lifecycleState") in TRANSITIONAL_LIFECYCLE
                   and not rows[i].get("lifecycleError")]
        if not running or time.monotonic() >= deadline:
            return [agent_summary(rows.get(i)) for i in wanted]
        time.sleep(interval)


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
    codex_gateway: CodexGateway | None = None,
    isolation: str = "sandbox",
) -> tuple[Settings, list[str]]:
    """Return (settings, log). `key_checker(key) -> agent_id | None` validates a saved key.

    The default project (PROJECT_NAME, `repo_path`) is always converged; `extra_project`
    (name, repo path, base ref) adds or converges one more repository-bound project.
    With `codex_gateway`, the Codex Engineer calls that gateway with a key kept in a
    Paperclip secret; without it, Codex uses its own login (ChatGPT). `isolation` is one
    of config.ISOLATION_MODES; with "container" the caller has checked that every path
    lies in the directory mounted into the container.
    """
    log: list[str] = []
    board.get("/health")

    companies = items(board.get("/companies"))
    # The saved configuration belongs to exactly one instance. If its address
    # now reaches another Paperclip (a port forward took the port, or the
    # instance was reset), stop before the first write and before any saved
    # key is sent.
    if existing.company_id and not any(c.get("id") == existing.company_id for c in companies):
        raise ConfigError(
            f"company {existing.company_id} from the saved configuration does not exist at {board.origin}: "
            "the address reaches a different Paperclip instance, or the instance was reset. Nothing was changed. "
            "Check PAPERCLIP_API_URL in .runtime/pagent.env; if the instance was reset on purpose, delete that file and bootstrap again."
        )

    flags = board.get("/instance/settings/experimental")
    if not flags.get("enableIsolatedWorkspaces"):
        board.patch("/instance/settings/experimental", {"enableIsolatedWorkspaces": True})
        log.append("enabled experimental isolated workspaces")

    company = _find(companies, "name", COMPANY_NAME)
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

    codex_overrides = None
    if codex_gateway:
        secret_id = ensure_codex_secret(board, cid, codex_gateway.api_key, log)
        codex_overrides = codex_gateway_config(codex_gateway, secret_id)

    agents = items(board.get(f"/companies/{cid}/agents"))
    ids: dict[str, str] = {}
    for name, spec in desired_agents(root, codex_bin, worktree_root, codex_overrides, isolation=isolation).items():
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
        repo_path=str(repo_path),
        worktree_root=str(worktree_root),
        codex_bin=codex_bin,
        codex_base_url=codex_gateway.base_url if codex_gateway else None,
        codex_model=codex_gateway.model if codex_gateway else None,
        isolation=isolation,
    )
    return settings, log
