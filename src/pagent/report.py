"""Evidence reports, status, listing and cancellation.

The report only restates what Paperclip recorded. Fields Paperclip does not
provide are reported as "unavailable" with a reason; nothing is estimated.
`outcome` is computed by fixed rules (see docs/architecture.md).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from .acceptance import ACCEPTANCE_KEY, VERIFICATION_KEY, VERIFICATION_TAG, SpecError, parse_acceptance, parse_tagged_json
from .config import Settings
from .delegate import summarize_issue
from .paperclip import PaperclipClient, PaperclipError, items
from .projects import list_projects, resolve_project

UNAVAILABLE = "unavailable"
ACTIVE_RUN_STATUSES = {"queued", "scheduled_retry", "running"}
FAILED_RUN_STATUSES = {"failed", "timed_out", "interrupted"}
MAX_RUN_DETAILS = 5


def _ts(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _duration(start: Any, end: Any) -> float | None:
    a, b = _ts(start), _ts(end)
    return round((b - a).total_seconds(), 1) if a and b else None


def _agent_names(client: PaperclipClient, settings: Settings) -> dict[str, str]:
    try:
        return {a["id"]: a.get("name", a["id"]) for a in items(client.get(f"/companies/{settings.company_id}/agents"))}
    except PaperclipError:
        return {}


def _usage(run: dict[str, Any]) -> Any:
    usage = run.get("usageJson") or run.get("usage")
    return usage if usage else UNAVAILABLE


def _cost(run: dict[str, Any]) -> Any:
    result = run.get("resultJson") or {}
    for key in ("costUsd", "cost_usd", "total_cost_usd"):
        if isinstance(result, dict) and isinstance(result.get(key), (int, float)):
            return result[key]
    return UNAVAILABLE


RUN_NOTES = {
    "issue_reassigned": "正常交接：执行者提交后 Paperclip 把任务转给评审者并结束执行者的运行",
    "process_lost": "进程丢失（通常是 Paperclip 重启）；Paperclip 会按策略最多重试一次",
    "timeout": "运行超时",
}


def summarize_run(run: dict[str, Any], names: dict[str, str]) -> dict[str, Any]:
    agent_id = run.get("agentId")
    return {
        "id": run.get("id"),
        "agent": names.get(agent_id, agent_id),
        "status": run.get("status"),
        "invocation": run.get("invocationSource") or run.get("source"),
        "wake_reason": (run.get("contextSnapshot") or {}).get("wakeReason") or run.get("wakeReason"),
        "started_at": run.get("startedAt"),
        "finished_at": run.get("finishedAt"),
        "duration_sec": _duration(run.get("startedAt"), run.get("finishedAt")),
        "exit_code": run.get("exitCode"),
        "error_code": run.get("errorCode"),
        "error": run.get("error"),
        "note": RUN_NOTES.get(run.get("errorCode") or ""),
        "session_id": run.get("sessionIdAfter") or run.get("sessionIdBefore"),
        "retry_of": run.get("retryOfRunId"),
        "usage": _usage(run),
        "cost_usd": _cost(run),
    }


def _doc_authors(client: PaperclipClient, issue_id: str, key: str) -> list[dict[str, Any]]:
    try:
        revisions = items(client.get(f"/issues/{issue_id}/documents/{key}/revisions"))
    except PaperclipError:
        return []
    return [{"agent": r.get("createdByAgentId"), "user": r.get("createdByUserId"), "run": r.get("createdByRunId")} for r in revisions]


def read_verification(client: PaperclipClient, issue_id: str, verifier_id: str | None) -> dict[str, Any]:
    doc = client.get_optional(f"/issues/{issue_id}/documents/{VERIFICATION_KEY}")
    if not doc:
        return {"present": False}
    authors = _doc_authors(client, issue_id, VERIFICATION_KEY)
    latest = authors[0] if authors else {}
    # Revisions are listed newest first; fall back to scanning if order differs.
    trusted = bool(authors) and all(a.get("agent") == verifier_id for a in authors)
    try:
        data = parse_tagged_json(doc.get("body") or "", VERIFICATION_TAG)
    except SpecError as exc:
        return {"present": True, "trusted_author": trusted, "parse_error": str(exc)}
    return {
        "present": True,
        "trusted_author": trusted,
        "latest_author": latest,
        "verdict": data.get("verdict"),
        "reasons": data.get("reasons", []),
        "verified_at": data.get("verified_at"),
        "run_id": data.get("run_id"),
        "head_sha": data.get("head_sha"),
        "base_sha": data.get("base_sha"),
        "base_source": data.get("base_source"),
        "branch": data.get("branch"),
        "workspace": data.get("workspace"),
        "changed_files": data.get("changed_files", []),
        "protected_violations": data.get("protected_violations", []),
        "diff_stat": data.get("diff_stat"),
        "diff_truncated": data.get("diff_truncated"),
        "checks": [
            {k: c.get(k) for k in ("argv", "exit_code", "passed", "timed_out", "duration_sec", "sandboxed", "error", "stdout_tail", "stderr_tail")}
            for c in data.get("checks", [])
        ],
        "_body": doc.get("body") or "",
    }


def compute_outcome(issue: dict[str, Any], runs: list[dict[str, Any]], verification: dict[str, Any], verifier_id: str | None) -> tuple[str, str]:
    status = issue.get("status")
    state = issue.get("executionState") or {}
    participant = state.get("currentParticipant") or {}
    latest = runs[0] if runs else None

    if status == "cancelled":
        return "cancelled", "task was cancelled"
    if status == "done":
        approved = state.get("status") == "completed" and state.get("lastDecisionOutcome") == "approved"
        if approved and verification.get("trusted_author") and verification.get("verdict") == "pass":
            return "accepted", "verifier approved: all acceptance checks passed"
        missing = []
        if not approved:
            missing.append("no approved review decision")
        if not verification.get("present"):
            missing.append("no verification document")
        elif not verification.get("trusted_author"):
            missing.append("verification document not written by the verifier agent")
        elif verification.get("verdict") != "pass":
            missing.append(f"verification verdict is {verification.get('verdict')}")
        return "done_unverified", "issue is done but not accepted: " + "; ".join(missing)
    if status == "in_review":
        if participant.get("type") == "user":
            return "needs_human", "verification rounds exhausted or human review required; waiting for the responsible user"
        if participant.get("agentId") == verifier_id:
            return "verifying", "acceptance verifier is reviewing the submission"
        return "in_review", "waiting for a reviewer"
    if status == "blocked":
        return "blocked", "task is blocked"
    if state.get("status") == "changes_requested":
        reason = "verifier rejected the last submission"
        if verification.get("reasons"):
            reason += ": " + "; ".join(verification["reasons"][:3])
        if latest and latest.get("status") in ACTIVE_RUN_STATUSES:
            return "changes_requested", reason + " (executor is working on it)"
        return "changes_requested", reason
    if latest and latest.get("status") in ACTIVE_RUN_STATUSES:
        return "running", f"latest run is {latest.get('status')}"
    if latest and latest.get("status") in FAILED_RUN_STATUSES:
        return "failed", f"latest run {latest.get('status')}: {latest.get('error_code') or ''} {latest.get('error') or ''}".strip()
    if status in ("todo", "backlog"):
        return "queued", "waiting for the assignee to start"
    return status or "unknown", "see issue status"


def build_report(client: PaperclipClient, settings: Settings, ref: str, *, detail: bool = True,
                 include_diff: bool = False, log_bytes: int = 0) -> dict[str, Any]:
    issue = client.get(f"/issues/{ref}")
    issue_id = issue["id"]
    names = _agent_names(client, settings)
    run_rows = items(client.get(f"/issues/{issue_id}/runs"))
    for row in run_rows:
        row.setdefault("id", row.get("runId"))
    run_rows.sort(key=lambda r: r.get("createdAt") or r.get("startedAt") or "", reverse=True)
    details = []
    for row in run_rows[: MAX_RUN_DETAILS if detail else 1]:
        try:
            details.append({**row, **client.get(f"/heartbeat-runs/{row['id']}")})
        except PaperclipError:
            details.append(row)
    runs = [summarize_run(r, names) for r in details]
    verification = read_verification(client, issue_id, settings.verifier_agent_id)
    outcome, reason = compute_outcome(issue, runs, verification, settings.verifier_agent_id)
    state = issue.get("executionState") or {}
    assignee_id = issue.get("assigneeAgentId")

    report: dict[str, Any] = {
        "issue": {
            **summarize_issue(issue, client.origin),
            "priority": issue.get("priority"),
            "assignee": names.get(assignee_id, assignee_id) if assignee_id else issue.get("assigneeUserId"),
            "created_by": names.get(issue.get("createdByAgentId"), issue.get("createdByAgentId")) or issue.get("createdByUserId"),
            "created_at": issue.get("createdAt"),
            "updated_at": issue.get("updatedAt"),
            "completed_at": issue.get("completedAt"),
        },
        "outcome": outcome,
        "outcome_reason": reason,
        "review": {
            "state": state.get("status") or UNAVAILABLE,
            "current_reviewer": names.get((state.get("currentParticipant") or {}).get("agentId"))
            or (state.get("currentParticipant") or {}).get("userId"),
            "last_decision": state.get("lastDecisionOutcome"),
            "changes_requested_count": state.get("changesRequestedCount", 0),
        },
        "runs": runs if detail else runs[:1],
        "run_count": len(run_rows),
    }
    if not detail:
        report["verification"] = {k: verification.get(k) for k in ("present", "verdict", "reasons")}
        return report

    acceptance_doc = client.get_optional(f"/issues/{issue_id}/documents/{ACCEPTANCE_KEY}")
    if acceptance_doc:
        try:
            spec = parse_acceptance(acceptance_doc.get("body") or "")
            report["acceptance"] = spec.model_dump()
        except SpecError as exc:
            report["acceptance"] = {"error": str(exc)}
    else:
        report["acceptance"] = UNAVAILABLE

    body = verification.pop("_body", "")
    if include_diff and body:
        start = body.find("```diff")
        if start >= 0:
            end = body.find("\n```", start + 7)
            verification["diff"] = body[start + 8 : end if end > 0 else None]
    report["verification"] = verification if verification.get("present") else UNAVAILABLE

    try:
        comments = items(client.get(f"/issues/{issue_id}/comments", limit=8, order="desc"))
    except PaperclipError:
        comments = []
    report["comments"] = [
        {
            "author": names.get(c.get("authorAgentId"), c.get("authorAgentId")) or c.get("authorUserId"),
            "created_at": c.get("createdAt"),
            "body": (c.get("body") or "")[:800],
        }
        for c in comments
    ]
    if log_bytes and run_rows:
        report["latest_run_log_tail"] = _log_tail(client, run_rows[0], log_bytes)

    unavailable = []
    if any(r["cost_usd"] == UNAVAILABLE for r in runs):
        unavailable.append("cost_usd: Paperclip 未记录美元成本（订阅认证的 Codex 只上报 token；验收器不调用模型）")
    if any(r["usage"] == UNAVAILABLE for r in runs):
        unavailable.append("usage: 部分运行没有 token 用量记录")
    if not verification.get("present"):
        unavailable.append("verification: 尚无验收结果")
    report["unavailable"] = unavailable
    return report


def _log_tail(client: PaperclipClient, run: dict[str, Any], limit: int) -> Any:
    try:
        total = run.get("logBytes")
        offset = max(0, int(total) - limit) if isinstance(total, int) else 0
        chunk = client.get(f"/heartbeat-runs/{run['id']}/log", offset=offset, limitBytes=limit)
        return chunk.get("content", chunk) if isinstance(chunk, dict) else chunk
    except (PaperclipError, ValueError, TypeError):
        return UNAVAILABLE


def list_tasks(client: PaperclipClient, settings: Settings, *, project_name: str | None = None,
               status: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
    """Tasks of one project, or of every project in the company when project_name is None."""
    projects = {p["id"]: p["name"] for p in list_projects(client, settings)}
    project_id = resolve_project(client, settings, project_name)["id"] if project_name else None
    rows = items(client.get(f"/companies/{settings.company_id}/issues", projectId=project_id, status=status, limit=limit))
    names = _agent_names(client, settings)
    return [
        {
            "identifier": r.get("identifier"),
            "id": r.get("id"),
            "project": projects.get(r.get("projectId"), r.get("projectId")),
            "title": r.get("title"),
            "status": r.get("status"),
            "assignee": names.get(r.get("assigneeAgentId"), r.get("assigneeAgentId")) or r.get("assigneeUserId"),
            "review": (r.get("executionState") or {}).get("status"),
            "updated_at": r.get("updatedAt"),
        }
        for r in rows
    ]


def cancel_task(client: PaperclipClient, settings: Settings, ref: str, reason: str) -> dict[str, Any]:
    """Cancel as the board user. Paperclip then cancels the issue's active run.

    `client` must carry the board key: agent keys cannot update issues outside a run.
    """
    issue = client.get(f"/issues/{ref}")
    if issue.get("status") in ("done", "cancelled"):
        return {"issue": summarize_issue(issue, client.origin), "changed": False, "note": f"already {issue.get('status')}"}
    updated = client.patch(f"/issues/{issue['id']}", {"status": "cancelled", "comment": f"Cancelled via pagent: {reason}"})
    updated = updated.get("issue", updated) if isinstance(updated, dict) else issue
    return {"issue": summarize_issue(updated, client.origin), "changed": True}
