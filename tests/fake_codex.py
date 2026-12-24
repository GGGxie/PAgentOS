"""Stand-in for the codex CLI in a disposable Paperclip (tests/test_live_flow.py). No model is called.

Paperclip's codex_local adapter runs it the way it runs Codex: `codex --version`, and `codex exec --json ... -` with
the agent's instructions and the wake prompt on stdin. It answers Paperclip's harness probe ("Respond with hello.")
and, in a run, does what paperclip/agents/*/AGENTS.md tell the agent to do, through the Paperclip API with the
run's own token:

- Codex Engineer: adds a line to fake-change.txt in its working directory (the task's worktree), attaches the QA
  review stage unless the task already has one, and moves the task to in_review with a delivery note and a monitor
  that checks the task again after $FAKE_CODEX_MONITOR_SEC seconds (the instructions say 10 minutes).
- QA Reviewer: reads the task's workspace from heartbeat-context and the uncommitted changes in it; requests
  changes while fake-change.txt has one line, approves once it has two.

Every step, with the HTTP status Paperclip answered and the run's wake reason, is appended as one JSON line to
$FAKE_CODEX_LOG. A run's process can be stopped by Paperclip in the middle of its last request (the task was handed
to another agent), so each request is logged before it is sent.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

CHANGE_FILE = "fake-change.txt"


def log(**entry: object) -> None:
    entry["run"] = os.environ.get("PAPERCLIP_RUN_ID")
    entry["wake"] = os.environ.get("PAPERCLIP_WAKE_REASON")
    with open(os.environ["FAKE_CODEX_LOG"], "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry) + "\n")


def reply(text: str) -> None:
    """The JSONL events Paperclip's Codex parser reads: a thread, one agent message, a finished turn."""
    for event in ({"type": "thread.started", "thread_id": "fake-" + os.environ.get("PAPERCLIP_RUN_ID", "probe")},
                  {"type": "turn.started"},
                  {"type": "item.completed", "item": {"type": "agent_message", "text": text}},
                  {"type": "turn.completed", "usage": {"input_tokens": 1, "cached_input_tokens": 0, "output_tokens": 1}}):
        print(json.dumps(event), flush=True)


def api(method: str, path: str, body: object = None) -> tuple[int, object]:
    base = os.environ["PAPERCLIP_API_URL"].rstrip("/")
    base = base if base.endswith("/api") else base + "/api"
    request = urllib.request.Request(base + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                     headers={"Authorization": "Bearer " + os.environ["PAPERCLIP_API_KEY"],
                                              "X-Paperclip-Run-Id": os.environ.get("PAPERCLIP_RUN_ID", ""),
                                              "Content-Type": "application/json", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=60) as resp:
            status, raw = resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        status, raw = exc.code, exc.read()
    try:
        return status, json.loads(raw) if raw else None
    except ValueError:
        return status, raw.decode(errors="replace")[:300]


def git(*args: str) -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True).stdout.strip()


def engineer(task: str, prompt: str) -> None:
    status, issue = api("GET", f"/issues/{task}")
    stages = (((issue or {}).get("executionPolicy") or {}).get("stages") or []) if isinstance(issue, dict) else []
    log(role="engineer", step="read_task", status=status, stages=len(stages), cwd=os.getcwd(),
        branch=git("rev-parse", "--abbrev-ref", "HEAD"))
    with open(CHANGE_FILE, "a", encoding="utf-8") as fh:
        fh.write("a change by the stand-in Codex Engineer\n")
    if not stages:
        qa = re.search(r'"agentId":\s*"([^"]+)"', prompt)  # the rendered {{agent_id:qa-reviewer}}
        policy = {"executionPolicy": {"stages": [{"type": "review", "participants": [{"type": "agent", "agentId": qa.group(1)}]}],
                                      "maxReviewRounds": 2}}
        log(role="engineer", step="attach_review_stage")
        status, body = api("PATCH", f"/issues/{task}", policy)
        log(role="engineer", step="attach_review_stage_done", status=status, error=body if status >= 400 else None)
    note = (f"Delivered. worktree {os.getcwd()}, branch {git('rev-parse', '--abbrev-ref', 'HEAD')}\n"
            f"git status --porcelain --untracked-files=all:\n{git('status', '--porcelain', '--untracked-files=all')}\n"
            "acceptance: `true` -> exit 0")
    # The task's executionPolicy as Paperclip returns it (stages keep their ids), plus the monitor.
    _, issue = api("GET", f"/issues/{task}")
    policy = dict(issue.get("executionPolicy") or {})
    check_at = datetime.now(timezone.utc) + timedelta(seconds=int(os.environ.get("FAKE_CODEX_MONITOR_SEC", "600")))
    policy["monitor"] = {"nextCheckAt": check_at.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
                         "notes": "Check that QA Reviewer picked up the review."}
    log(role="engineer", step="in_review")
    status, body = api("PATCH", f"/issues/{task}", {"status": "in_review", "comment": note, "executionPolicy": policy})
    log(role="engineer", step="in_review_done", status=status, error=body if status >= 400 else None)
    reply("delivered")


def reviewer(task: str) -> None:
    status, context = api("GET", f"/issues/{task}/heartbeat-context")
    workspace = ((context or {}).get("currentExecutionWorkspace") or {}).get("cwd") if isinstance(context, dict) else None
    changes = git("status", "--porcelain", "--untracked-files=all")
    try:
        with open(CHANGE_FILE, encoding="utf-8") as fh:
            lines = len(fh.read().splitlines())
    except OSError:
        lines = 0
    log(role="qa", step="review", status=status, workspace=workspace, cwd=os.getcwd(), changes=changes, lines=lines)
    if lines >= 2:
        decision = {"status": "done", "comment": f"Approved: `true` exit 0; {CHANGE_FILE} has {lines} lines; changes:\n{changes}"}
    else:
        decision = {"status": "in_progress", "comment": f"Changes requested: {CHANGE_FILE} needs a second line (it has {lines})"}
    log(role="qa", step=decision["status"])
    status, body = api("PATCH", f"/issues/{task}", decision)
    log(role="qa", step=decision["status"] + "_done", status=status, error=body if status >= 400 else None)
    reply("reviewed")


def main(argv: list[str]) -> int:
    if "--version" in argv:
        print("codex-cli 0.0.0 (pagentos integration test stand-in)")
        return 0
    if "exec" not in argv:
        return 0
    prompt = sys.stdin.read()
    task = os.environ.get("PAPERCLIP_TASK_ID")
    if not task:
        reply("hello" if prompt.strip().endswith("Respond with hello.") else "no task")
        return 0
    if "# QA Reviewer" in prompt:
        reviewer(task)
    elif "# Codex Engineer" in prompt:
        engineer(task, prompt)
    else:
        log(step="unknown_agent", task=task)
        reply("unknown agent")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
