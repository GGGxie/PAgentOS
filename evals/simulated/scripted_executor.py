"""Scripted executor for pipeline simulation (NOT a coding agent).

Runs as a Paperclip `process` agent in place of Codex so the Paperclip side of
the pipeline (wake on assignment, git worktree, review-stage interception,
verifier, report) can be exercised deterministically. The behavior is chosen
by a marker in the issue description: <!-- sim-mode: fix|noop|tamper|sleep -->.
Results produced with this executor are simulation evidence, never evidence of
a working Codex integration.
"""

from __future__ import annotations

import os
import re
import signal
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from pagent.paperclip import PaperclipClient  # noqa: E402

FIX = ("start = page * per_page", "start = (page - 1) * per_page")


def log(msg: str) -> None:
    print(f"[scripted-executor] {msg}", flush=True)


def main() -> int:
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    run_id, agent_id = os.environ["PAPERCLIP_RUN_ID"], os.environ["PAPERCLIP_AGENT_ID"]
    with PaperclipClient(os.environ.get("PAPERCLIP_API_URL", "http://127.0.0.1:3100"), os.environ["PAPERCLIP_API_KEY"], run_id=run_id) as c:
        run = c.get(f"/heartbeat-runs/{run_id}")
        issue_id = run.get("issueId") or (run.get("contextSnapshot") or {}).get("issueId")
        if not issue_id:
            log("run has no issue")
            return 0
        issue = c.get(f"/issues/{issue_id}")
        if issue.get("assigneeAgentId") != agent_id or issue.get("status") not in ("todo", "in_progress"):
            log(f"nothing to do: status={issue.get('status')}")
            return 0
        mode = (re.search(r"sim-mode:\s*(\w+)", issue.get("description") or "") or [None, "noop"])[1]
        c.post(f"/issues/{issue_id}/checkout", {"agentId": agent_id, "expectedStatuses": ["todo", "in_progress", "backlog", "blocked"]})
        ctx = c.get(f"/issues/{issue_id}/heartbeat-context")
        cwd = Path((ctx.get("currentExecutionWorkspace") or {}).get("cwd") or ".")
        log(f"mode={mode} workspace={cwd}")
        if mode == "fix":
            target = cwd / "inventory" / "pagination.py"
            target.write_text(target.read_text().replace(*FIX))
        elif mode == "tamper":
            target = cwd / "tests" / "test_pagination.py"
            text = target.read_text().replace("list(range(10)))", "list(range(10, 20)))").replace("[20, 21, 22, 23, 24]", "[]")
            target.write_text(text)
        elif mode == "sleep":
            time.sleep(600)
        c.patch(f"/issues/{issue_id}", {"status": "done", "comment": f"Scripted executor (simulation, mode={mode}) finished; submitting for review."})
    return 0


if __name__ == "__main__":
    sys.exit(main())
