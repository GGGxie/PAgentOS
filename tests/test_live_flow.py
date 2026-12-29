"""The review-gate flow of paperclip/agents/*/AGENTS.md on a live Paperclip, with a scripted stand-in for codex.

    PAGENTOS_IT=1 PAGENTOS_IT_URL=http://127.0.0.1:3197 uv run pytest -q -m integration

Use the same disposable instance as tests/test_live_apply.py (docs/deployment.md, "测试用的临时实例"; on the
Linux dev machine scripts/it-instance.py, with pytest's --basetemp in the directory it mounts). The test
company's agents run tests/fake_codex.py instead of Codex, so no model is called: the stand-in does through the
Paperclip API, with each run's own token, what the instructions tell the agent to do. It proves the Paperclip
behaviors the instructions rely on, not what Codex or QA Reviewer would decide:

- a task assigned to Codex Engineer runs in a git worktree of the project's repository, on an agent/ branch;
- the engineer's run token may attach the QA review stage to its own task, and in_review hands the task to QA;
- QA Reviewer runs in the same worktree and sees the uncommitted change;
- "Changes requested" (status in_progress) wakes the engineer again; the second in_review goes back to QA;
- QA's "done" passes the stage, and nothing is committed to the repository's main branch.

Paperclip usually does not wake QA at the hand-off (https://github.com/GGGxie/PAgentOS/issues/43): the engineer's
status change cancels its own run, and QA's wake is refused because that run has not released its environment
lease yet. The monitor the engineer schedules at the hand-off wakes QA later; here it is due after
MONITOR_SEC instead of 10 minutes. Every review that only the monitor started is reported as a warning.
"""

from __future__ import annotations

import dataclasses
import json
import os
import shlex
import shutil
import sys
import time
import warnings
from datetime import datetime, timezone
from pathlib import Path

import pytest

from pagentos.apply import Machine, agent_readiness, apply
from pagentos.paperclip import PaperclipClient, items
from pagentos.spec import CompanySpec, GatewaySpec, load_desired

from conftest import git

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(os.environ.get("PAGENTOS_IT") != "1", reason="set PAGENTOS_IT=1 and PAGENTOS_IT_URL to a disposable Paperclip"),
]

ROOT = Path(__file__).resolve().parents[1]
FAKE_CODEX = Path(__file__).resolve().parent / "fake_codex.py"
# Paperclip does not start a codex_local run without OPENAI_API_KEY or a ChatGPT login; the stand-in never uses it.
GATEWAY = GatewaySpec(baseUrl="https://gateway.invalid/v1", model="pagentos-it-model")
MONITOR_SEC = 20
# Two review rounds, each of which may wait for its monitor; Paperclip's scheduler looks at monitors every 30 s.
FLOW_TIMEOUT_SEC = 240
NORMAL_REVIEW_WAKE = "execution_review_requested"
MONITOR_WAKE = "issue_monitor_due"


def steps(log: Path) -> list[dict]:
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def test_the_review_gate_flow_of_the_agent_instructions(tmp_path):
    url = os.environ.get("PAGENTOS_IT_URL", "http://127.0.0.1:3197")
    tag = "pagentos-it-flow-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    data = (tmp_path / "data").resolve()
    repo = data / "repos" / "sample-app"
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    (repo / "README.md").write_text("sample\n")
    git(repo, "add", "-A")
    git(repo, "-c", "commit.gpgsign=false", "commit", "-q", "-m", "init")
    base = git(repo, "rev-parse", "main").strip()
    log = tmp_path / "fake-codex.jsonl"
    codex = data / "bin" / "codex"  # named codex: Paperclip runs its hello probe only for a command called codex
    codex.parent.mkdir()
    # The stand-in goes into the data directory, the only directory a Docker deployment mounts into the Paperclip
    # container. The agents run it with this test's Python on a host install; in the container that path does
    # not exist, and the image's python3 runs it.
    stand_in = shlex.quote(str(shutil.copy(FAKE_CODEX, codex.parent / FAKE_CODEX.name)))
    python = shlex.quote(sys.executable)
    codex.write_text(f"#!/bin/sh\nexport FAKE_CODEX_LOG={shlex.quote(str(log))} FAKE_CODEX_MONITOR_SEC={MONITOR_SEC}\n"
                     f"if [ -x {python} ]; then exec {python} {stand_in} \"$@\"; fi\n"
                     f"exec python3 {stand_in} \"$@\"\n")
    codex.chmod(0o755)
    state = load_desired(ROOT, data)
    state = dataclasses.replace(
        state, company=CompanySpec(name=tag, description="pagentos integration test: review-gate flow"),
        projects=[state.projects[0].model_copy(update={"name": f"{tag}-sample-app"})], gateway=GATEWAY)

    with PaperclipClient(url, os.environ.get("PAGENTOS_IT_BOARD_KEY")) as board:
        result = apply(board, state, Machine(data_dir=data, codex_bin=str(codex)), gateway_key="pagentos-it-not-a-key")
        agents = agent_readiness(board, result.company_id, list(result.agents.values()), wait_sec=120)
        assert [a["lifecycleState"] for a in agents] == ["ready", "ready"], agents
        project = next(p for p in items(board.get(f"/companies/{result.company_id}/projects")) if p["name"] == f"{tag}-sample-app")
        issue = board.post(f"/companies/{result.company_id}/issues", {
            "title": "Add a second line", "status": "todo", "projectId": project["id"],
            "assigneeAgentId": result.agents["codex-engineer"],
            "description": "## 目标\nfake-change.txt has two lines.\n## 验收标准\n- two lines\n## 验收命令\n`true`\n"
                           "## 受保护路径\n`tests/`\n## 基线分支\nmain\n",
        })
        deadline = time.monotonic() + FLOW_TIMEOUT_SEC
        while (row := board.get(f"/issues/{issue['id']}"))["status"] != "done" and time.monotonic() < deadline:
            time.sleep(2)

    log_steps = steps(log)
    assert row["status"] == "done", (f"not done after {FLOW_TIMEOUT_SEC}s: {json.dumps({k: row.get(k) for k in ('status', 'executionState')})}; "
                                     f"stand-in steps: {json.dumps(log_steps)}")
    by_step: dict[tuple, list[dict]] = {}
    for s in log_steps:
        by_step.setdefault((s.get("role"), s["step"]), []).append(s)
    reads = by_step[("engineer", "read_task")]
    worktree = reads[0]["cwd"]
    assert Path(worktree).is_relative_to(data / "worktrees") and reads[0]["branch"].startswith("agent/")
    assert [s["stages"] for s in reads] == [0, 1]  # the second run finds the stage the first one attached
    assert [s["status"] for s in by_step[("engineer", "attach_review_stage_done")]] == [200]
    reviews = by_step[("qa", "review")]
    assert [(s["cwd"], s["workspace"], s["lines"]) for s in reviews] == [(worktree, worktree, 1), (worktree, worktree, 2)]
    assert all("fake-change.txt" in s["changes"] for s in reviews)
    # A status change that hands the task to another agent can end the caller's run before the response arrives,
    # so the decisions are checked by what followed them: a second engineer run, then the approved stage.
    assert [s["step"] for s in log_steps if s.get("role") == "qa" and s["step"] in ("in_progress", "done")] == ["in_progress", "done"]
    assert row["executionState"]["status"] == "completed" and row["executionState"]["lastDecisionOutcome"] == "approved"
    assert git(repo, "rev-parse", "main").strip() == base
    assert git(Path(worktree), "status", "--porcelain").strip() == "?? fake-change.txt"

    wakes = [s["wake"] for s in reviews]
    assert set(wakes) <= {NORMAL_REVIEW_WAKE, MONITOR_WAKE}, wakes
    for n, wake in enumerate(wakes, 1):
        if wake == MONITOR_WAKE:
            warnings.warn(f"review {n} of task {issue.get('identifier')} started only when the hand-off monitor was due: "
                          "Paperclip did not wake QA Reviewer at the hand-off (https://github.com/GGGxie/PAgentOS/issues/43)",
                          stacklevel=1)
