"""Integration tests against the live local Paperclip.

    PAGENT_IT=1 uv run pytest -q -m integration

Requires a running Paperclip (`scripts/paperclip.sh start`, or the container of
deploy/docker) and `bin/pagent bootstrap`. Board calls use the saved board key.
A scripted `process` agent stands in for Codex, so a pass proves the
Paperclip + pagent side of the pipeline, not the Codex integration
(see evals/simulated/README.md). Each run creates new issues in the instance.
"""

from __future__ import annotations

import importlib.util
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from pagent.bootstrap import ensure_project
from pagent.config import Settings
from pagent.paperclip import PaperclipClient

from conftest import FIXTURE, git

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
def ctx():
    settings = Settings.load()
    settings.require("api_key", "board_api_key", "company_id", "project_id", "verifier_agent_id", "worktree_root", "repo_path")
    sim = _load_simulation()
    tag = "it-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    # Board calls use the board key, which works in local_trusted and authenticated mode alike.
    with PaperclipClient(settings.api_url, settings.api_key) as client, \
            PaperclipClient(settings.api_url, settings.board_api_key) as board_key:
        executor_id = sim.ensure_executor(board_key, settings)
        yield SimpleNamespace(settings=settings, sim=sim, tag=tag, client=client, board_key=board_key, executor_id=executor_id)


@pytest.fixture(scope="module")
def live(ctx):
    def run(name: str) -> dict:
        return ctx.sim.run_scenario(name, ctx.client, ctx.board_key, ctx.settings, ctx.executor_id, ctx.tag)

    return run, ctx.settings


def test_fixed_code_is_accepted_with_trusted_evidence(live):
    run, settings = live
    report = run("approve")["report"]
    assert report["outcome"] == "accepted", report["outcome_reason"]
    verification = report["verification"]
    assert verification["trusted_author"] and verification["verdict"] == "pass"
    assert verification["changed_files"] == ["inventory/pagination.py"]
    assert verification["workspace"].startswith(settings.worktree_root)
    assert verification["branch"].startswith("agent/")
    # Container isolation runs checks inside the Paperclip container without codex sandbox (ADR-0007).
    container = settings.isolation == "container"
    assert verification["check_isolation"] == ("container" if container else "sandbox")
    assert all(c["exit_code"] == 0 and c["sandboxed"] is not container for c in verification["checks"])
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


SECOND_PROJECT = "it-second-app"


def _second_repo(settings: Settings) -> Path:
    """A second local repository whose base branch is `trunk`, built once from the fixture next to the
    default repository (in the Docker deployment that directory is mounted into the container)."""
    repo = Path(settings.repo_path).parent / SECOND_PROJECT
    if not (repo / ".git").exists():
        shutil.copytree(FIXTURE, repo, ignore=shutil.ignore_patterns("__pycache__"))
        (repo / "gitignore").rename(repo / ".gitignore")
        git(repo, "init", "-q", "-b", "trunk")
        git(repo, "add", "-A")
        git(repo, "-c", "commit.gpgsign=false", "commit", "-q", "-m", "init")
    return repo


def test_second_repository_project_on_non_main_branch(ctx):
    repo = _second_repo(ctx.settings)
    trunk_before = git(repo, "rev-parse", "trunk").strip()
    project = ensure_project(ctx.board_key, ctx.settings.company_id, ctx.settings.goal_id, name=SECOND_PROJECT,
                             repo_path=repo, base_ref="trunk", worktree_root=Path(ctx.settings.worktree_root), log=[])

    created = ctx.sim.scenario_delegate(ctx.client, ctx.settings, ctx.executor_id, ctx.tag, "second-project", "fix", 2,
                                        project_name=SECOND_PROJECT)
    assert created["project"] == {"name": SECOND_PROJECT, "repo_path": str(repo), "base_ref": "trunk"}
    report = ctx.sim.wait(ctx.client, ctx.settings, created["issue"]["id"], ctx.sim.TERMINAL)

    assert report["outcome"] == "accepted", report["outcome_reason"]
    issue = ctx.client.get(f"/issues/{created['issue']['id']}")
    assert issue["projectId"] == project["id"]
    assert report["acceptance"]["base_ref"] == "trunk"
    assert report["acceptance"]["base_sha"] == trunk_before
    verification = report["verification"]
    assert verification["base_source"] == "acceptance.base_sha"
    assert verification["workspace"].startswith(ctx.settings.worktree_root)
    assert verification["changed_files"] == ["inventory/pagination.py"]
    assert git(repo, "rev-parse", "trunk").strip() == trunk_before
