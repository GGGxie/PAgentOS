"""Integration tests against the live local Paperclip.

    PAGENT_IT=1 uv run pytest -q -m integration

Requires a running Paperclip (`scripts/paperclip.sh start`) and `bin/pagent
bootstrap`. A scripted `process` agent stands in for Codex, so a pass proves the
Paperclip + pagent side of the pipeline, not the Codex integration
(see evals/simulated/README.md). Each run creates new issues in the instance.
"""

from __future__ import annotations

import importlib.util
import os
from datetime import datetime, timezone
from pathlib import Path

import pytest

from pagent.config import Settings
from pagent.paperclip import PaperclipClient

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(os.environ.get("PAGENT_IT") != "1", reason="set PAGENT_IT=1 with a running local Paperclip"),
]

ROOT = Path(__file__).resolve().parents[1]


def _load_simulation():
    spec = importlib.util.spec_from_file_location("pagent_simulation", ROOT / "evals" / "simulated" / "run.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def live():
    settings = Settings.load()
    settings.require("api_key", "board_api_key", "company_id", "project_id", "verifier_agent_id", "worktree_root")
    sim = _load_simulation()
    tag = "it-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    with PaperclipClient(settings.api_url) as board, \
            PaperclipClient(settings.api_url, settings.api_key) as client, \
            PaperclipClient(settings.api_url, settings.board_api_key) as board_key:
        executor_id = sim.ensure_executor(board, settings)

        def run(name: str) -> dict:
            return sim.run_scenario(name, client, board_key, settings, executor_id, tag)

        yield run, settings


def test_fixed_code_is_accepted_with_trusted_evidence(live):
    run, settings = live
    report = run("approve")["report"]
    assert report["outcome"] == "accepted", report["outcome_reason"]
    verification = report["verification"]
    assert verification["trusted_author"] and verification["verdict"] == "pass"
    assert verification["changed_files"] == ["inventory/pagination.py"]
    assert verification["workspace"].startswith(settings.worktree_root)
    assert verification["branch"].startswith("agent/")
    assert all(c["exit_code"] == 0 and c["sandboxed"] for c in verification["checks"])
    assert report["review"]["last_decision"] == "approved"


def test_submission_without_changes_is_rejected_and_escalated(live):
    run, _ = live
    report = run("reject_noop")["report"]
    assert report["outcome"] == "needs_human"
    assert "no code changes found in the workspace" in report["verification"]["reasons"]
    assert any(c["exit_code"] == 1 for c in report["verification"]["checks"])


def test_edited_tests_are_rejected(live):
    run, _ = live
    report = run("reject_tamper")["report"]
    assert report["outcome"] == "needs_human"
    assert report["verification"]["protected_violations"] == ["tests/test_pagination.py"]


def test_replayed_delegation_creates_one_task_and_no_new_runs(live):
    run, _ = live
    result = run("duplicate")
    assert result["same_issue"]
    assert [result[k]["deduplicated"] for k in ("first", "second", "after_done")] == [False, True, True]
    assert result["runs_after_completion"] == result["runs_at_completion"]
    assert result["report"]["outcome"] == "accepted"


def test_cancel_stops_the_running_task(live):
    run, _ = live
    result = run("cancel")
    assert result["before_cancel"] == "running"
    assert result["cancel"]["changed"] is True
    assert result["report"]["outcome"] == "cancelled"
    assert result["report"]["runs"][0]["status"] == "cancelled"
