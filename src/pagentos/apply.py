"""Converge Paperclip to the desired configuration of paperclip/ (ADR-0008).

Runs as the board: in `local_trusted` mode a loopback request without a token is the board; in
`authenticated` mode the caller passes the board API key of an instance admin. Every step reads the
current state first and writes only what differs, so re-running is safe:

- an agent's adapter configuration is written only when it changed, because Paperclip re-runs its
  harness check (and pauses the agent meanwhile) after every adapter change;
- the repository is the only source of the agents' instructions. When an agent's AGENTS.md was changed
  in Paperclip since the last apply, it is overwritten and reported as drift.

Machine-specific values (the codex binary, repositories, worktrees, the model gateway) come from
`Machine` and the private pagentos.yaml, never from the repository.
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import ConfigError
from .gitutil import current_branch, is_work_tree
from .paperclip import PaperclipClient, PaperclipError, items
from .spec import AgentSpec, DesiredState, GatewaySpec, ProjectSpec, render_instructions

ENTRY_FILE = "AGENTS.md"
META_SLUG = "pagentosSlug"
META_INSTRUCTIONS = "pagentosInstructionsHash"
CODEX_PROVIDER_ID = "pagentos_gateway"
# Codex refuses to start outside a git repository ("Not inside a trusted directory and --skip-git-repo-check was
# not specified", exit 1). Task runs are in git worktrees, but Paperclip's harness probe runs in the server's
# working directory, /app in the Docker image, so without the flag the agents never pass their check (2026-12-29).
# Paperclip does not add the flag a second time when extraArgs carry it.
SKIP_GIT_REPO_CHECK = "--skip-git-repo-check"
# Written by Paperclip itself; kept as they are when the adapter configuration is replaced.
SERVER_ADAPTER_KEYS = ("instructionsBundleMode", "instructionsRootPath", "instructionsEntryFile",
                       "instructionsFilePath", "paperclipSkillSync")
# Paperclip gives a codex_local agent with its own OPENAI_API_KEY an isolated CODEX_HOME (routes/agents.ts,
# applyCodexLocalKeyIsolation).
SERVER_ENV_KEYS = {"CODEX_HOME"}
INACTIVE = ("archived", "terminated")
TRANSITIONAL_LIFECYCLE = {"preparing", "verifying", "resuming"}


@dataclass(frozen=True)
class Machine:
    """Paths of the machine that runs Paperclip and its agents."""

    data_dir: Path
    codex_bin: str
    isolation: str = "sandbox"

    @property
    def worktree_root(self) -> Path:
        return self.data_dir / "worktrees"

    def repo_path(self, repo: str) -> Path:
        path = Path(repo).expanduser()
        return (path if path.is_absolute() else self.data_dir / path).resolve()


@dataclass
class ApplyResult:
    company_id: str
    agents: dict[str, str] = field(default_factory=dict)
    projects: list[dict[str, str]] = field(default_factory=list)
    changes: list[str] = field(default_factory=list)
    drift: list[dict[str, str]] = field(default_factory=list)


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def gateway_overrides(gateway: GatewaySpec, secret_id: str) -> dict[str, Any]:
    """adapterConfig fields that route Codex to the model gateway instead of a ChatGPT login.

    Codex 0.160.0 has no environment variable for a custom endpoint (it ignores OPENAI_BASE_URL), so
    the provider is defined with `-c` overrides in extraArgs, which Paperclip passes to every run and
    to the probe of its harness check. The key is read from OPENAI_API_KEY because Paperclip refuses to
    launch Codex without that variable or a ChatGPT login; the variable references a Paperclip secret.
    """
    provider = f"model_providers.{CODEX_PROVIDER_ID}"
    overrides = {
        "model_provider": CODEX_PROVIDER_ID,
        f"{provider}.name": "Company LLM gateway",
        f"{provider}.base_url": gateway.baseUrl,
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


def ensure_secret(board: PaperclipClient, company_id: str, name: str, api_key: str | None, log: list[str]) -> str:
    """Id of the company secret holding the gateway key; created or rotated only when a key is given."""
    rows = items(board.get(f"/companies/{company_id}/secrets"))
    existing = next((r for r in rows if r.get("name") == name and r.get("status", "active") == "active"), None)
    if existing and api_key:
        board.post(f"/secrets/{existing['id']}/rotate", {"value": api_key})
        log.append(f"rotated Paperclip secret {name}")
        return existing["id"]
    if existing:
        return existing["id"]
    if not api_key:
        raise ConfigError(f"Paperclip has no secret {name} yet: pass --codex-api-key-file FILE once to store the gateway key")
    created = board.post(f"/companies/{company_id}/secrets", {
        "name": name,
        "value": api_key,
        "description": "Model gateway key of the Codex agents (written by pagentos apply)",
    })
    log.append(f"stored the gateway key as Paperclip secret {name}")
    return created["id"]


def desired_adapter_config(spec: AgentSpec, machine: Machine, overrides: dict[str, Any] | None) -> dict[str, Any]:
    config = dict(spec.file.adapterConfig)
    if spec.file.adapterType == "codex_local":
        config["command"] = machine.codex_bin
        if machine.isolation == "container":
            # Docker deployment, choice B of ADR-0007: the container cannot start Codex's sandbox
            # and is the only boundary.
            config["dangerouslyBypassApprovalsAndSandbox"] = True
        overrides = overrides or {}
        config.update({k: v for k, v in overrides.items() if k != "extraArgs"})
        config["extraArgs"] = [SKIP_GIT_REPO_CHECK, *overrides.get("extraArgs", [])]
    return config


def _adapter_differs(current: dict[str, Any], desired: dict[str, Any]) -> bool:
    """Whether the stored adapter configuration differs from the desired one, ignoring what Paperclip adds
    itself: the instruction-bundle keys, the per-agent CODEX_HOME it sets next to an OPENAI_API_KEY, and the
    extra fields it stores on a secret reference."""
    cur = {k: v for k, v in current.items() if k not in SERVER_ADAPTER_KEYS}
    cur_env = dict(cur.pop("env", None) or {})
    want = dict(desired)
    want_env = dict(want.pop("env", None) or {})
    if cur != want:
        return True
    for key in SERVER_ENV_KEYS - want_env.keys():
        cur_env.pop(key, None)
    if cur_env.keys() != want_env.keys():
        return True
    return not all(_contains(cur_env[k], v) for k, v in want_env.items())


def _replacement(current: dict[str, Any], desired: dict[str, Any]) -> dict[str, Any]:
    """The full adapter configuration to store: the desired one plus the instruction-bundle keys Paperclip
    manages. CODEX_HOME is left out: Paperclip sets it again for the current instance directory, which
    differs after a migration (the stored value is redacted, so apply cannot check it)."""
    return {**desired, **{k: current[k] for k in SERVER_ADAPTER_KEYS if k in current}}


def _find_agent(rows: list[dict[str, Any]], spec: AgentSpec) -> dict[str, Any] | None:
    active = [r for r in rows if r.get("status") not in INACTIVE]
    by_slug = [r for r in active if (r.get("metadata") or {}).get(META_SLUG) == spec.slug]
    if len(by_slug) > 1:
        raise ConfigError(f"{len(by_slug)} agents carry {META_SLUG}={spec.slug}; terminate the duplicates in Paperclip")
    if by_slug:
        return by_slug[0]
    return next((r for r in active if r.get("name") == spec.file.name), None)


def ensure_agent(board: PaperclipClient, company_id: str, rows: list[dict[str, Any]], spec: AgentSpec,
                 machine: Machine, overrides: dict[str, Any] | None, log: list[str]) -> dict[str, Any]:
    f = spec.file
    config = desired_adapter_config(spec, machine, overrides)
    row = _find_agent(rows, spec)
    if row is None:
        row = board.post(f"/companies/{company_id}/agents", {
            "name": f.name, "role": f.role, "title": f.title, "capabilities": f.capabilities,
            "adapterType": f.adapterType, "runner": f.runner, "adapterConfig": config,
            "runtimeConfig": f.runtimeConfig, "metadata": {META_SLUG: spec.slug},
        })
        log.append(f"created agent {f.name} {row['id']}")
        return row

    if row.get("adapterType") != f.adapterType:
        raise ConfigError(f"agent {row.get('name')} uses adapter {row.get('adapterType')}, agent.yaml wants {f.adapterType}; "
                          "change it in Paperclip or terminate the agent so apply recreates it")
    current_config = dict(row.get("adapterConfig") or {})
    patch: dict[str, Any] = {}
    for key, want in (("name", f.name), ("role", f.role), ("title", f.title), ("capabilities", f.capabilities)):
        if row.get(key) != want:
            patch[key] = want
    if _adapter_differs(current_config, config):
        patch["adapterConfig"] = _replacement(current_config, config)
        patch["replaceAdapterConfig"] = True
    if (row.get("runtimeConfig") or {}) != f.runtimeConfig:
        patch["runtimeConfig"] = f.runtimeConfig
    metadata = dict(row.get("metadata") or {})
    if metadata.get(META_SLUG) != spec.slug:
        patch["metadata"] = {**metadata, META_SLUG: spec.slug}
    if patch:
        row = board.patch(f"/agents/{row['id']}", patch)
        fields = sorted(k for k in patch if k != "replaceAdapterConfig")
        log.append(f"updated agent {f.name} ({', '.join(fields)})")
    # A failed harness check (e.g. no model access yet) pauses automatic verification; retry it once per apply.
    elif row.get("status") == "paused" and row.get("lifecycleState") == "verifying" and row.get("lifecycleError"):
        board.post(f"/agents/{row['id']}/lifecycle/retry", {})
        log.append(f"retried harness check of {f.name} (was: {str(row['lifecycleError'])[:80]})")
    return row


def ensure_instructions(board: PaperclipClient, row: dict[str, Any], spec: AgentSpec, agent_ids: dict[str, str],
                        log: list[str], drift: list[dict[str, str]]) -> None:
    mode = (row.get("adapterConfig") or {}).get("instructionsBundleMode")
    if mode != "managed":
        # Paperclip reports a managed bundle as external once its root is not under this instance directory,
        # which is what a restored backup from another path looks like. The content lives in Paperclip's
        # revision store and comes back with the managed mode.
        board.patch(f"/agents/{row['id']}/instructions-bundle", {"mode": "managed"})
        log.append(f"switched the instructions of {spec.file.name} back to managed mode (were {mode or 'legacy'})")
    wanted = render_instructions(spec.instructions, agent_ids)
    wanted_hash = sha256(wanted)
    current = board.get(f"/agents/{row['id']}/instructions-bundle/file", params={"path": ENTRY_FILE})
    current_hash = current.get("contentHash") or sha256(current.get("content") or "")
    metadata = dict(row.get("metadata") or {})
    last_applied = metadata.get(META_INSTRUCTIONS)
    if current_hash != wanted_hash:
        if last_applied and current_hash != last_applied:
            drift.append({"agent": spec.file.name, "file": ENTRY_FILE,
                          "message": "changed in Paperclip since the last apply; overwritten with the repository version"})
            log.append(f"overwrote {ENTRY_FILE} of {spec.file.name}: it was changed in Paperclip")
        else:
            log.append(f"wrote {ENTRY_FILE} of {spec.file.name}")
        revision = current.get("revision") or {}
        board.put(f"/agents/{row['id']}/instructions-bundle/file", {
            "path": ENTRY_FILE, "content": wanted, "baseRevisionId": revision.get("id"),
        })
    if last_applied != wanted_hash:
        board.patch(f"/agents/{row['id']}", {"metadata": {**metadata, META_SLUG: spec.slug, META_INSTRUCTIONS: wanted_hash}})


def _contains(current: Any, wanted: Any) -> bool:
    """Every key of `wanted` is in `current` with the same value (dicts compared recursively)."""
    if isinstance(wanted, dict):
        return isinstance(current, dict) and all(k in current and _contains(current[k], v) for k, v in wanted.items())
    return current == wanted


def project_policy(worktree_root: Path, base_ref: str) -> dict[str, Any]:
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


def ensure_project(board: PaperclipClient, company_id: str, project: ProjectSpec, *, repo_path: Path, base_ref: str,
                   worktree_root: Path, log: list[str]) -> dict[str, Any]:
    """Create the project or converge its worktree policy. One project is bound to one repository."""
    policy = project_policy(worktree_root, base_ref)
    workspace = {"name": project.name, "cwd": str(repo_path), "repoRef": base_ref, "isPrimary": True}
    rows = items(board.get(f"/companies/{company_id}/projects"))
    row = next((r for r in rows if r.get("name") == project.name and not r.get("archivedAt")), None)
    if row is None:
        row = board.post(f"/companies/{company_id}/projects", {
            "name": project.name,
            "description": project.description or f"Repository {repo_path}",
            "status": "in_progress",
            "workspace": workspace,
            "executionWorkspacePolicy": policy,
        })
        log.append(f"created project {project.name} {row['id']} ({repo_path}, base {base_ref})")
        return row
    bound = [w for w in items(board.get(f"/projects/{row['id']}/workspaces")) if w.get("cwd")]
    paths = [w["cwd"] for w in bound]
    if bound and str(repo_path) not in paths:
        stale = [w for w in bound if not Path(w["cwd"]).exists()]
        if len(bound) != 1 or not stale:
            raise ConfigError(f"project {project.name} is bound to {', '.join(paths)}, not {repo_path}; rebind the project "
                              "workspace in Paperclip, or point the project's repo at that path")
        # A backup restored on a machine with another data directory: the old path does not exist here.
        board.patch(f"/projects/{row['id']}/workspaces/{bound[0]['id']}", {"cwd": str(repo_path), "repoRef": base_ref})
        log.append(f"rebound project {project.name} from {paths[0]} to {repo_path} (the old path does not exist here)")
    if not _contains(row.get("executionWorkspacePolicy"), policy):
        board.patch(f"/projects/{row['id']}", {"executionWorkspacePolicy": policy})
        log.append(f"updated the worktree policy of project {project.name}")
    if not bound:
        board.post(f"/projects/{row['id']}/workspaces", workspace)
        log.append(f"bound project {project.name} to {repo_path}")
    return row


def ensure_experimental(board: PaperclipClient, wanted: dict[str, bool], log: list[str]) -> None:
    current = board.get("/instance/settings/experimental")
    missing = {k: True for k in wanted if not current.get(k)}
    if missing:
        board.patch("/instance/settings/experimental", missing)
        log.append(f"enabled experimental settings: {', '.join(sorted(missing))}")


def apply(board: PaperclipClient, state: DesiredState, machine: Machine, *, company_id: str | None = None,
          gateway_key: str | None = None) -> ApplyResult:
    """Converge Paperclip. `company_id` is the company this machine applied to before (a guard against a
    different instance answering at the saved address); `gateway_key` stores or rotates the gateway secret."""
    log: list[str] = []
    board.get("/health")
    companies = items(board.get("/companies"))
    if company_id and not any(c.get("id") == company_id for c in companies):
        raise ConfigError(
            f"company {company_id} from the saved configuration does not exist at {board.origin}: the address reaches a "
            "different Paperclip instance, or the instance was reset. Nothing was changed. If the instance was reset on "
            "purpose, remove PAGENTOS_COMPANY_ID from .runtime/pagentos.env and apply again."
        )

    # Check the repositories before the first write.
    projects: list[tuple[ProjectSpec, Path, str]] = []
    for project in state.projects:
        repo = machine.repo_path(project.repo)
        if not is_work_tree(repo):
            raise ConfigError(f"project {project.name}: {repo} is not a git repository (clone it into the data directory first)")
        base_ref = project.baseRef or current_branch(repo)
        if not base_ref:
            raise ConfigError(f"project {project.name}: {repo} has a detached HEAD; set baseRef")
        projects.append((project, repo, base_ref))

    ensure_experimental(board, state.experimental, log)

    company = next((c for c in companies if c.get("name") == state.company.name and c.get("status") not in INACTIVE), None)
    if company is None:
        company = board.post("/companies", {"name": state.company.name, "description": state.company.description})
        log.append(f"created company {state.company.name} {company['id']}")
    cid = company["id"]
    result = ApplyResult(company_id=cid, changes=log)

    overrides = None
    if state.gateway:
        secret_id = ensure_secret(board, cid, state.gateway_secret, gateway_key, log)
        overrides = gateway_overrides(state.gateway, secret_id)
    elif gateway_key:
        raise ConfigError("--codex-api-key-file needs codexGateway (baseUrl, model) in the data directory's pagentos.yaml")

    rows = items(board.get(f"/companies/{cid}/agents"))
    agent_rows = {spec.slug: ensure_agent(board, cid, rows, spec, machine, overrides, log) for spec in state.agents}
    result.agents = {slug: row["id"] for slug, row in agent_rows.items()}
    for spec in state.agents:
        ensure_instructions(board, agent_rows[spec.slug], spec, result.agents, log, result.drift)

    machine.worktree_root.mkdir(parents=True, exist_ok=True)
    for project, repo, base_ref in projects:
        ensure_project(board, cid, project, repo_path=repo, base_ref=base_ref, worktree_root=machine.worktree_root, log=log)
        result.projects.append({"name": project.name, "repo_path": str(repo), "base_ref": base_ref})
    return result


def agent_readiness(board: PaperclipClient, company_id: str, agent_ids: list[str], *, wait_sec: float = 90.0,
                    interval: float = 3.0) -> list[dict[str, Any] | None]:
    """Lifecycle of the given agents after apply.

    Paperclip checks an agent's adapter after it is created or reconfigured (the command exists, the model
    answers); on 2026.1117.0 this took 40-70 s. A failed check keeps the agent paused with `lifecycleError`
    set. Checks still running are waited for, at most `wait_sec`; whatever state remains is reported.
    """
    deadline = time.monotonic() + wait_sec
    while True:
        rows = {a["id"]: a for a in items(board.get(f"/companies/{company_id}/agents"))}
        running = [i for i in agent_ids if rows.get(i, {}).get("lifecycleState") in TRANSITIONAL_LIFECYCLE
                   and not rows[i].get("lifecycleError")]
        if not running or time.monotonic() >= deadline:
            return [_summary(rows.get(i)) for i in agent_ids]
        time.sleep(interval)


def _summary(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {k: row.get(k) for k in ("name", "status", "adapterType", "lifecycleState", "lifecycleError")}


__all__ = ["ApplyResult", "Machine", "PaperclipError", "agent_readiness", "apply", "gateway_overrides"]
