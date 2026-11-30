"""Acceptance Verifier: a Paperclip `process` agent.

Paperclip wakes this agent when an executor submits an issue whose execution
policy has a review stage naming the verifier. The verifier decides with
deterministic rules only:

  approve  <=> acceptance spec intact AND workspace found AND no protected path
               changed AND (changes present OR not required) AND every check
               exits 0 inside the sandbox (with container isolation: inside the
               Paperclip container, PAGENT_ISOLATION=container).

Evidence is written to the `verification` document before the decision,
because requesting changes reassigns the issue and Paperclip then cancels this
run.
"""

from __future__ import annotations

import json
import os
import signal
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .acceptance import ACCEPTANCE_KEY, VERIFICATION_KEY, VERIFICATION_TAG, AcceptanceSpec, SpecError, parse_acceptance, shell_display
from .gitutil import GitError, collect_changes, is_work_tree, protected_violations
from .paperclip import PaperclipClient, PaperclipError, items
from .sandbox import run_check

APPROVAL_MARKERS = ("## review: approved", "decision: approved", "kind: review")


def log(msg: str) -> None:
    print(f"[pagent-verify] {msg}", flush=True)


def _issue_id_from_run(run: dict[str, Any]) -> str | None:
    return run.get("issueId") or (run.get("contextSnapshot") or {}).get("issueId")


def _participant_agent(issue: dict[str, Any]) -> str | None:
    state = issue.get("executionState") or {}
    participant = state.get("currentParticipant") or {}
    return participant.get("agentId") if participant.get("type") == "agent" else None


def _creator(row: dict[str, Any]) -> tuple[str | None, str | None]:
    return row.get("createdByAgentId"), row.get("createdByUserId")


def load_acceptance(client: PaperclipClient, issue: dict[str, Any]) -> tuple[AcceptanceSpec | None, str | None]:
    """Return (spec, problem). Every revision must be authored by the issue creator."""
    issue_id = issue["id"]
    doc = client.get_optional(f"/issues/{issue_id}/documents/{ACCEPTANCE_KEY}")
    if not doc:
        return None, "acceptance document is missing"
    revisions = items(client.get(f"/issues/{issue_id}/documents/{ACCEPTANCE_KEY}/revisions"))
    creator = _creator(issue)
    if not revisions:
        return None, "acceptance document has no revision history"
    foreign = [r for r in revisions if _creator(r) != creator]
    if foreign:
        who = {"agent": foreign[0].get("createdByAgentId"), "user": foreign[0].get("createdByUserId")}
        return None, f"acceptance document was modified by someone other than the task creator: {who}"
    try:
        return parse_acceptance(doc.get("body") or ""), None
    except SpecError as exc:
        return None, str(exc)


def find_workspace(client: PaperclipClient, issue_id: str, allowed_root: str | None) -> tuple[str | None, str | None]:
    ctx = client.get(f"/issues/{issue_id}/heartbeat-context")
    cwd = (ctx.get("currentExecutionWorkspace") or {}).get("cwd")
    if not cwd:
        return None, "issue has no execution workspace"
    path = Path(cwd).resolve()
    if allowed_root:
        root = Path(allowed_root).resolve()
        if root != path and root not in path.parents:
            return None, f"workspace {path} is outside the allowed root {root}"
    if not is_work_tree(path):
        return None, f"workspace {path} is not a git work tree"
    return str(path), None


def evaluate(spec: AcceptanceSpec | None, problem: str | None, workspace: str | None, ws_problem: str | None,
             *, codex_bin: str | None, sandbox: bool = True) -> dict[str, Any]:
    reasons: list[str] = []
    evidence: dict[str, Any] = {"checks": [], "changed_files": [], "protected_violations": [],
                                "check_isolation": "sandbox" if sandbox else "container"}
    if problem:
        reasons.append(problem)
    if ws_problem:
        reasons.append(ws_problem)
    if spec is None or workspace is None:
        return {"verdict": "fail", "reasons": reasons, **evidence}

    try:
        changes = collect_changes(workspace, spec.base_sha, base_ref=spec.base_ref)
    except GitError as exc:
        reasons.append(f"could not read workspace changes: {exc}")
        return {"verdict": "fail", "reasons": reasons, **evidence}
    violations = protected_violations(changes.changed_files, spec.protected_paths)
    evidence.update(
        workspace=workspace,
        branch=changes.branch,
        head_sha=changes.head_sha,
        base_sha=changes.base_sha,
        base_source=changes.base_source,
        changed_files=changes.changed_files,
        untracked_files=changes.untracked,
        protected_violations=violations,
        diff_stat=changes.diff_stat,
        diff=changes.diff,
        diff_truncated=changes.diff_truncated,
    )
    if violations:
        reasons.append(f"protected paths were modified: {', '.join(violations)}")
    if spec.require_changes and not changes.changed_files:
        reasons.append("no code changes found in the workspace")

    results = []
    for check in spec.checks:
        res = run_check(check.name, check.argv, workspace, check.timeout_sec, codex_bin=codex_bin, sandbox=sandbox)
        results.append(res.to_dict())
        if not res.passed:
            if res.error:
                reasons.append(f"check '{shell_display(check.argv)}' could not run: {res.error}")
            elif res.timed_out:
                reasons.append(f"check '{shell_display(check.argv)}' timed out after {check.timeout_sec}s")
            else:
                reasons.append(f"check '{shell_display(check.argv)}' exited with code {res.exit_code}")
    evidence["checks"] = results
    return {"verdict": "pass" if not reasons else "fail", "reasons": reasons, **evidence}


def render_verification(result: dict[str, Any], meta: dict[str, Any]) -> str:
    verdict = "通过" if result["verdict"] == "pass" else "不通过"
    lines = [f"# 验收结果：{verdict}", "", f"- 验收时间：{meta['verified_at']}", f"- 验收运行：`{meta['run_id']}`"]
    if result.get("head_sha"):
        lines += [f"- 工作区：`{result.get('workspace')}`", f"- 分支：`{result.get('branch')}`",
                  f"- HEAD：`{result.get('head_sha')}`，基线：`{result.get('base_sha')}`（{result.get('base_source')}）"]
    if result.get("check_isolation") == "container":
        lines.append("- 验收命令隔离：Paperclip 容器（isolation=container，未使用 codex sandbox，见 ADR-0007）")
    if result["reasons"]:
        lines += ["", "## 不通过原因", ""] + [f"- {r}" for r in result["reasons"]]
    if result["checks"]:
        lines += ["", "## 验收命令", ""]
        for c in result["checks"]:
            status = "PASS" if c["passed"] else "FAIL"
            lines.append(f"### {status} `{shell_display(c['argv'])}`（exit={c['exit_code']}，{c['duration_sec']}s，sandbox={c['sandboxed']}）")
            tail = (c["stderr_tail"] or "") + (c["stdout_tail"] or "")
            if tail.strip():
                lines += ["", "```text", tail.strip()[-4000:], "```", ""]
    if result.get("changed_files"):
        lines += ["", "## 变更文件", ""] + [f"- `{f}`" for f in result["changed_files"]]
    if result.get("diff_stat"):
        lines += ["", "```text", result["diff_stat"], "```"]
    if result.get("diff"):
        lines += ["", "## Diff" + ("（已截断）" if result.get("diff_truncated") else ""), "", "```diff", result["diff"].rstrip(), "```"]
    machine = {k: v for k, v in result.items() if k != "diff"}
    machine.update(meta)
    lines += ["", "## 机器可读结果", "", f"```json {VERIFICATION_TAG}", json.dumps(machine, ensure_ascii=False, indent=2), "```", ""]
    return "\n".join(lines)


def decision_comment(result: dict[str, Any], identifier: str) -> str:
    checks = result.get("checks") or []
    passed = sum(1 for c in checks if c["passed"])
    summary = f"{passed}/{len(checks)} 项验收命令通过"
    if result["verdict"] == "pass":
        text = (f"Acceptance Verifier：验收通过（{summary}，HEAD `{(result.get('head_sha') or '')[:12]}`）。"
                f"证据见文档 `{VERIFICATION_KEY}`。代码未合并，需人工审阅分支后再合并。")
    else:
        reasons = "\n".join(f"- {r}" for r in result["reasons"][:10])
        text = f"Acceptance Verifier：验收不通过（{summary}），请修改后重新提交。\n\n原因：\n{reasons}\n\n证据见文档 `{VERIFICATION_KEY}`。"
        for marker in APPROVAL_MARKERS:
            text = text.replace(marker, marker.replace(":", " -"))
    return text


def upsert_document(client: PaperclipClient, issue_id: str, key: str, title: str, body: str, summary: str) -> None:
    current = client.get_optional(f"/issues/{issue_id}/documents/{key}")
    payload: dict[str, Any] = {"title": title, "format": "markdown", "body": body, "changeSummary": summary}
    if current and current.get("latestRevisionId"):
        payload["baseRevisionId"] = current["latestRevisionId"]
    client.put(f"/issues/{issue_id}/documents/{key}", payload)


def verify_once(client: PaperclipClient, *, run_id: str, agent_id: str, codex_bin: str | None,
                worktree_root: str | None, sandbox: bool = True) -> dict[str, Any]:
    run = client.get(f"/heartbeat-runs/{run_id}")
    issue_id = _issue_id_from_run(run)
    if not issue_id:
        return {"action": "none", "reason": "run is not bound to an issue"}
    issue = client.get(f"/issues/{issue_id}")
    state = issue.get("executionState") or {}
    if issue.get("status") != "in_review" or state.get("status") != "pending" or _participant_agent(issue) != agent_id:
        return {"action": "none", "reason": f"not the active reviewer (status={issue.get('status')}, review={state.get('status')})",
                "issue": issue.get("identifier")}

    spec, problem = load_acceptance(client, issue)
    workspace, ws_problem = find_workspace(client, issue_id, worktree_root)
    started = time.monotonic()
    result = evaluate(spec, problem, workspace, ws_problem, codex_bin=codex_bin, sandbox=sandbox)
    meta = {"pagent_verification": 1, "run_id": run_id, "issue_id": issue_id, "verifier_agent_id": agent_id,
            "verified_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "duration_sec": round(time.monotonic() - started, 2)}
    upsert_document(client, issue_id, VERIFICATION_KEY, "验收结果", render_verification(result, meta),
                    f"verifier run {run_id}: {result['verdict']}")
    status = "done" if result["verdict"] == "pass" else "in_progress"
    client.patch(f"/issues/{issue_id}", {"status": status, "comment": decision_comment(result, issue.get("identifier") or issue_id)})
    return {"action": "decided", "verdict": result["verdict"], "issue": issue.get("identifier"), "reasons": result["reasons"]}


def main() -> int:
    run_id = os.environ.get("PAPERCLIP_RUN_ID")
    agent_id = os.environ.get("PAPERCLIP_AGENT_ID")
    api_url = os.environ.get("PAPERCLIP_API_URL", "http://127.0.0.1:3100")
    api_key = os.environ.get("PAPERCLIP_API_KEY")
    if not (run_id and agent_id and api_key):
        log("missing PAPERCLIP_RUN_ID / PAPERCLIP_AGENT_ID / PAPERCLIP_API_KEY; this command is run by Paperclip")
        return 2
    # Requesting changes reassigns the issue and Paperclip cancels this run.
    # The decision is already recorded by then, so a termination is a clean exit.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    signal.signal(signal.SIGINT, lambda *_: sys.exit(0))
    with PaperclipClient(api_url, api_key, run_id=run_id) as client:
        try:
            outcome = verify_once(
                client, run_id=run_id, agent_id=agent_id,
                codex_bin=os.environ.get("PAGENT_CODEX_BIN"),
                worktree_root=os.environ.get("PAGENT_WORKTREE_ROOT"),
                # Set by bootstrap in the verifier's adapter env. Only the exact value
                # "container" skips the sandbox; anything else fails closed without it.
                sandbox=os.environ.get("PAGENT_ISOLATION") != "container",
            )
        except PaperclipError as exc:
            log(f"Paperclip API error: {exc}")
            return 1
    log(json.dumps(outcome, ensure_ascii=False))
    return 0
