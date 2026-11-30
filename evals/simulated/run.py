"""Pipeline simulation against the live local Paperclip.

    .venv/bin/python evals/simulated/run.py [scenario ...]

Scenarios: approve, reject_noop, reject_tamper, duplicate, cancel.
A scripted `process` agent stands in for Codex (see scripted_executor.py).
Reports are written to evals/simulated/results/<scenario>.json.
"""

from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from pagent.acceptance import AcceptanceSpec, Check  # noqa: E402
from pagent.config import Settings  # noqa: E402
from pagent.delegate import delegate  # noqa: E402
from pagent.paperclip import PaperclipClient, items  # noqa: E402
from pagent.report import build_report, cancel_task  # noqa: E402

EXECUTOR = "Scripted Executor (simulation)"
RESULTS = Path(__file__).parent / "results"
TERMINAL = {"accepted", "needs_human", "done_unverified", "failed", "cancelled", "blocked"}


def ensure_executor(board: PaperclipClient, settings: Settings) -> str:
    for agent in items(board.get(f"/companies/{settings.company_id}/agents")):
        if agent.get("name") == EXECUTOR:
            return agent["id"]
    agent = board.post(f"/companies/{settings.company_id}/agents", {
        "name": EXECUTOR, "role": "engineer", "title": "Simulation only: stands in for Codex",
        "adapterType": "process",
        "adapterConfig": {"command": str(ROOT / ".venv" / "bin" / "python"), "args": [str(Path(__file__).parent / "scripted_executor.py")],
                          "cwd": str(ROOT), "timeoutSec": 900, "graceSec": 10},
        "runtimeConfig": {"heartbeat": {"enabled": False, "wakeOnDemand": True, "maxConcurrentRuns": 1}},
    })
    # New agents pass Paperclip's harness verification (lifecycle "verifying") before they are assignable.
    for _ in range(60):
        row = board.get(f"/agents/{agent['id']}")
        if row.get("status") != "paused":
            break
        time.sleep(2)
    print(f"executor agent {agent['id']} status={row.get('status')} lifecycle={row.get('lifecycleState')}")
    return agent["id"]


def spec(**kw) -> AcceptanceSpec:
    base = dict(
        criteria=["inventory.pagination.paginate 的页码从 1 开始，第 1 页返回前 per_page 个元素", "默认测试套件 `python3 -m unittest -q` 全部通过", "不得修改 tests/ 下的测试"],
        checks=[Check(name="unit tests", argv=["python3", "-m", "unittest", "-q"], timeout_sec=300)],
        protected_paths=["tests/"],
    )
    base.update(kw)
    return AcceptanceSpec(**base)


def wait(client: PaperclipClient, settings: Settings, ref: str, until: set[str], timeout: float = 300) -> dict:
    deadline = time.monotonic() + timeout
    report = {}
    while time.monotonic() < deadline:
        report = build_report(client, settings, ref)
        if report["outcome"] in until:
            return report
        time.sleep(3)
    report["timed_out_waiting"] = True
    return report


def scenario_delegate(client, settings, executor_id, tag, name, mode, rounds, project_name=None):
    return delegate(client, settings, title=f"[sim] {name}: fix pagination off-by-one",
                    description=f"Simulation scenario `{name}`.\n\n<!-- sim-mode: {mode} -->", spec=spec(),
                    request_id=f"sim:{tag}:{name}", max_review_rounds=rounds, assignee_agent_id=executor_id,
                    project_name=project_name)


SCENARIOS = ["approve", "reject_noop", "reject_tamper", "duplicate", "cancel"]
SINGLE = {"approve": ("fix", 2), "reject_noop": ("noop", 1), "reject_tamper": ("tamper", 1)}


def run_scenario(name: str, client: PaperclipClient, board_key_client: PaperclipClient, settings: Settings,
                 executor_id: str, tag: str) -> dict:
    """Run one scenario and return its raw result. Used by main() and tests/test_live_paperclip.py."""
    if name in SINGLE:
        mode, rounds = SINGLE[name]
        created = scenario_delegate(client, settings, executor_id, tag, name, mode, rounds)
        return {"delegate": created, "report": wait(client, settings, created["issue"]["id"], TERMINAL)}
    if name == "duplicate":
        first = scenario_delegate(client, settings, executor_id, tag, name, "fix", 2)
        second = scenario_delegate(client, settings, executor_id, tag, name, "fix", 2)
        report = wait(client, settings, first["issue"]["id"], TERMINAL)
        time.sleep(5)
        third = scenario_delegate(client, settings, executor_id, tag, name, "fix", 2)
        final = build_report(client, settings, first["issue"]["id"])
        return {"first": first, "second": second, "after_done": third, "report": final,
                "same_issue": first["issue"]["id"] == second["issue"]["id"] == third["issue"]["id"],
                "runs_after_completion": final["run_count"], "runs_at_completion": report["run_count"]}
    if name == "cancel":
        created = scenario_delegate(client, settings, executor_id, tag, name, "sleep", 1)
        running = wait(client, settings, created["issue"]["id"], {"running"}, timeout=120)
        cancelled = cancel_task(board_key_client, settings, created["issue"]["id"], "simulation: user cancelled")
        time.sleep(5)
        return {"delegate": created, "before_cancel": running["outcome"], "cancel": cancelled,
                "report": build_report(client, settings, created["issue"]["id"])}
    raise ValueError(f"unknown scenario {name}")


def main(selected: list[str]) -> int:
    settings = Settings.load()
    tag = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    RESULTS.mkdir(parents=True, exist_ok=True)
    summary = {}
    settings.require("api_key", "board_api_key")
    # Board calls use the board key: it works in local_trusted and authenticated mode alike.
    with PaperclipClient(settings.api_url, settings.api_key) as client, \
            PaperclipClient(settings.api_url, settings.board_api_key) as board_key_client:
        executor_id = ensure_executor(board_key_client, settings)
        for name in selected or SCENARIOS:
            result = run_scenario(name, client, board_key_client, settings, executor_id, tag)
            (RESULTS / f"{name}.json").write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str))
            outcome = result["report"]["outcome"]
            summary[name] = outcome
            print(f"{name}: outcome={outcome} issue={result['report']['issue']['identifier']} reason={result['report']['outcome_reason']}")
    (RESULTS / "summary.json").write_text(json.dumps({"tag": tag, "summary": summary}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
