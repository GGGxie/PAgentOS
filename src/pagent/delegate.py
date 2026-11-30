"""Idempotent delegation of a coding task to the Codex agent.

Sequence (every step is safe to replay with the same arguments):
1. POST the issue as `todo` with an idempotency key. Paperclip wakes the
   assignee; a replay returns the original issue and does not wake it again.
2. Ensure the `acceptance` document exists and matches the spec.

Why not create as `backlog` and release afterwards: an agent API key used
outside a heartbeat run may create issues and write their documents, but may
not PATCH or comment (Paperclip attributes every agent update to a run; live
check returned 403). The executor needs only the description to start; the
verifier reads the acceptance document after the executor submits, and fails
closed if it is missing.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from .acceptance import ACCEPTANCE_KEY, AcceptanceSpec, SpecError, parse_acceptance, render_acceptance, shell_display
from .config import Settings
from .gitutil import GitError, git
from .paperclip import PaperclipClient, PaperclipError
from .projects import resolve_project

REQUEST_MARKER = "pagent-request"


def normalize_title(title: str) -> str:
    return re.sub(r"\s+", " ", title).strip().casefold()


def idempotency_key(project_id: str, title: str, spec: AcceptanceSpec, request_id: str | None = None) -> str:
    if request_id:
        basis = ["request", project_id, request_id.strip()]
    else:
        basis = ["content", project_id, normalize_title(title), spec.fingerprint()]
    digest = hashlib.sha256(json.dumps(basis, ensure_ascii=False).encode("utf-8")).hexdigest()
    return f"pagent:v1:{digest[:40]}"


def render_description(description: str, spec: AcceptanceSpec, key: str) -> str:
    parts = [description.strip(), ""] if description.strip() else []
    parts += ["## 验收标准", ""]
    parts += [f"{i}. {c}" for i, c in enumerate(spec.criteria, 1)]
    parts += [
        "",
        "## 验收方式",
        "",
        "提交后由 Acceptance Verifier 在本任务的工作区中运行以下命令，全部退出码为 0 才算通过：",
        "",
    ]
    parts += [f"- `{shell_display(c.argv)}`" for c in spec.checks]
    if spec.protected_paths:
        parts += ["", "以下路径不得修改，否则直接判定不通过："]
        parts += [f"- `{p}`" for p in spec.protected_paths]
    parts += [
        "",
        "## 约束",
        "",
        "- 只在当前工作区内修改代码；不要合并、推送、切换或修改其他分支。",
        "- 不要修改 `acceptance` 文档和验收命令。",
        "- 完成后把任务设为 done，并在评论中说明改动内容和你运行的测试。",
        "",
        f"<!-- {REQUEST_MARKER}: {key} -->",
    ]
    return "\n".join(parts)


def delegate(
    client: PaperclipClient,
    settings: Settings,
    *,
    title: str,
    description: str,
    spec: AcceptanceSpec,
    request_id: str | None = None,
    priority: str = "medium",
    max_review_rounds: int = 2,
    assignee_agent_id: str | None = None,
    project_name: str | None = None,
) -> dict[str, Any]:
    settings.require("company_id", "codex_agent_id", "verifier_agent_id")
    if not 1 <= max_review_rounds <= 10:
        raise ValueError("max_review_rounds must be between 1 and 10")
    title = title.strip()
    if not title:
        raise ValueError("title is required")

    project = resolve_project(client, settings, project_name)
    if spec.base_sha is None:
        spec = spec.model_copy(update=_repo_base(project))

    key = idempotency_key(project["id"], title, spec, request_id)
    body = {
        "title": title,
        "description": render_description(description, spec, key),
        "status": "todo",
        "priority": priority,
        "projectId": project["id"],
        "goalId": settings.goal_id,
        "assigneeAgentId": assignee_agent_id or settings.codex_agent_id,
        # Agent keys may not set responsibleUserId; Paperclip derives it from the
        # key's on-behalf-of user. It is the escalation target after maxReviewRounds.
        "executionPolicy": {
            "mode": "normal",
            "commentRequired": True,
            "maxReviewRounds": max_review_rounds,
            "stages": [{"type": "review", "participants": [{"type": "agent", "agentId": settings.verifier_agent_id}]}],
        },
        "idempotencyKey": key,
    }
    created = client.post(f"/companies/{settings.company_id}/issues", {k: v for k, v in body.items() if v is not None})
    issue = created.get("issue", created) if isinstance(created, dict) else created
    issue_id = issue["id"]
    deduplicated = bool(created.get("deduplicated")) if isinstance(created, dict) else False

    steps: list[str] = ["replayed existing task (no new wakeup)" if deduplicated else "created task as todo (assignee woken)"]
    if not issue.get("responsibleUserId"):
        steps.append("warning: issue has no responsible user; review escalation after maxReviewRounds is unavailable")
    if issue.get("status") in ("done", "cancelled"):
        steps.append(f"task is already {issue.get('status')}; acceptance document left unchanged")
    else:
        _ensure_acceptance(client, issue_id, spec, steps)

    return {
        "issue": summarize_issue(issue, client.origin),
        "project": {"name": project["name"], "repo_path": project["repo_path"], "base_ref": project["base_ref"]},
        "deduplicated": deduplicated,
        "idempotency_key": key,
        "steps": steps,
    }


def _repo_base(project: dict[str, Any]) -> dict[str, Any]:
    """Commit the task starts from: the project's base ref in its local repository."""
    base_ref = project.get("base_ref")
    update: dict[str, Any] = {"base_ref": base_ref}
    repo = project.get("repo_path")
    if repo:
        try:
            update["base_sha"] = git(repo, "rev-parse", "--verify", f"{base_ref or 'HEAD'}^{{commit}}").strip()
        except (GitError, OSError):
            pass
    return update


def _ensure_acceptance(client: PaperclipClient, issue_id: str, spec: AcceptanceSpec, steps: list[str]) -> None:
    existing = client.get_optional(f"/issues/{issue_id}/documents/{ACCEPTANCE_KEY}")
    if existing:
        try:
            current = parse_acceptance(existing.get("body") or "")
        except SpecError as exc:
            raise PaperclipError(f"existing acceptance document is invalid: {exc}") from exc
        if current.fingerprint() != spec.fingerprint():
            raise PaperclipError(
                "acceptance document already exists with a different spec; reuse the original arguments or a new --request-id",
                code="acceptance_conflict",
            )
        steps.append("acceptance document already present")
        return
    client.put(
        f"/issues/{issue_id}/documents/{ACCEPTANCE_KEY}",
        {"title": "验收规格", "format": "markdown", "body": render_acceptance(spec), "changeSummary": "created by pagent delegate"},
    )
    steps.append("acceptance document written")


def summarize_issue(issue: dict[str, Any], origin: str) -> dict[str, Any]:
    identifier = issue.get("identifier")
    prefix = identifier.split("-")[0] if identifier and "-" in identifier else None
    return {
        "id": issue.get("id"),
        "identifier": identifier,
        "title": issue.get("title"),
        "status": issue.get("status"),
        "url": f"{origin}/{prefix}/issues/{identifier}" if prefix else None,
    }
