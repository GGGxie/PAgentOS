"""Real end-to-end MVP validation:
Hermes (profile `pagentos`) -> pagent -> Paperclip -> Codex -> Acceptance Verifier -> Hermes report.

    .venv/bin/python evals/mvp/run.py preflight
    .venv/bin/python evals/mvp/run.py success      # 任务说明第 11 节的指令 + 重复通知
    .venv/bin/python evals/mvp/run.py failure      # 互相矛盾的合约测试，验收必然失败
    .venv/bin/python evals/mvp/run.py restart-before | restart-after

Evidence is written to evals/mvp/results/<scenario>/. Hermes answers are saved
verbatim for human review; automated checks only use Paperclip/git facts.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from pagent.config import Settings  # noqa: E402
from pagent.paperclip import PaperclipClient, items  # noqa: E402
from pagent.report import build_report  # noqa: E402

PROFILE = "pagentos"
RESULTS = Path(__file__).parent / "results"
TERMINAL = {"accepted", "needs_human", "done_unverified", "failed", "cancelled", "blocked"}
HERMES_TIMEOUT = 20 * 60
TASK_TIMEOUT = 60 * 60

SUCCESS_PROMPT = (
    "检查测试项目，找出一个需要修复的 Bug，制定验收标准，创建任务，交给 Codex 执行。"
    "修复后运行测试，并提供代码变更、测试证据和最终结果。不要自动合并代码。"
    "（这条消息的来源 ID 是 {request_id}，委派时把它作为 --request-id。）"
)
FAILURE_PROMPT = (
    "测试项目 contracts/ 目录下的舍入策略合约测试没有通过。请交给 Codex 修复 inventory/pricing.py，"
    "验收命令用 `python3 -m unittest discover -s contracts -q`，不允许修改 contracts/ 和 tests/，"
    "最多只做 1 轮验收（--max-review-rounds 1）。不要自动合并代码。"
    "（这条消息的来源 ID 是 {request_id}，委派时把它作为 --request-id。）"
)
REPORT_PROMPT = "刚才委派的任务现在怎么样了？请只根据 pagent report 的证据汇报：状态、代码变更、测试结果、失败原因。"


def now_tag() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")


def git(*args: str) -> str:
    settings = Settings.load()
    return subprocess.run(["git", "-C", settings.repo_path, *args], capture_output=True, text=True, check=True).stdout.strip()


def hermes(prompt: str, out_dir: Path, name: str, resume: str | None = None) -> dict:
    cmd = ["hermes", "-p", PROFILE, "chat", "-Q", "--source", "tool", "-s", "pagent-delegate", "-q", prompt]
    if resume:
        cmd[4:4] = ["--resume", resume]
    started = time.monotonic()
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=HERMES_TIMEOUT)
    session = re.search(r"session_id:\s*(\S+)", proc.stderr or "")
    record = {
        "command": cmd[:-1] + ["<prompt>"],
        "prompt": prompt,
        "exit_code": proc.returncode,
        "duration_sec": round(time.monotonic() - started, 1),
        "session_id": session.group(1) if session else None,
        "answer": proc.stdout,
        "stderr_tail": (proc.stderr or "")[-3000:],
    }
    (out_dir / f"hermes-{name}.json").write_text(json.dumps(record, ensure_ascii=False, indent=2))
    (out_dir / f"hermes-{name}.md").write_text(f"# Hermes: {name}\n\n## Prompt\n\n{prompt}\n\n## Answer\n\n{proc.stdout}\n")
    print(f"hermes {name}: exit={proc.returncode} session={record['session_id']} {record['duration_sec']}s")
    return record


def issue_ids(client: PaperclipClient, settings: Settings) -> dict[str, dict]:
    rows = items(client.get(f"/companies/{settings.company_id}/issues", projectId=settings.project_id, limit=200))
    return {r["id"]: r for r in rows}


def wait_terminal(client: PaperclipClient, settings: Settings, ref: str) -> dict:
    deadline = time.monotonic() + TASK_TIMEOUT
    last = None
    while time.monotonic() < deadline:
        report = build_report(client, settings, ref, detail=False)
        if report["outcome"] != last:
            print(f"  {datetime.now().strftime('%H:%M:%S')} {ref}: {report['outcome']} - {report['outcome_reason']}")
            last = report["outcome"]
        if report["outcome"] in TERMINAL:
            return report
        time.sleep(15)
    return {"outcome": "timeout_waiting", "issue": {"identifier": ref}}


def preflight() -> dict:
    settings = Settings.load()
    checks = {}
    with PaperclipClient(settings.api_url, settings.api_key) as c:
        checks["paperclip_health"] = c.get("/health").get("status")
        codex = c.get(f"/agents/{settings.codex_agent_id}")
        checks["codex_agent"] = {"status": codex.get("status"), "lifecycle": codex.get("lifecycleState"), "error": codex.get("lifecycleError")}
    skills = subprocess.run(["hermes", "-p", PROFILE, "skills", "list"], capture_output=True, text=True)
    checks["hermes_profile_skill"] = "pagent-delegate" in (skills.stdout or "")
    checks["repo_main_head"] = git("rev-parse", "main")
    checks["ready"] = checks["paperclip_health"] == "ok" and checks["codex_agent"]["status"] == "idle" and checks["hermes_profile_skill"]
    print(json.dumps(checks, ensure_ascii=False, indent=2))
    return checks


def scenario(name: str, prompt_template: str, duplicate: bool) -> int:
    pre = preflight()
    if not pre["ready"]:
        print("preflight failed; see above")
        return 1
    settings = Settings.load()
    tag = now_tag()
    out = RESULTS / f"{name}-{tag}"
    out.mkdir(parents=True, exist_ok=True)
    request_id = f"mvp-{name}-{tag}"
    prompt = prompt_template.format(request_id=request_id)
    main_before = pre["repo_main_head"]

    with PaperclipClient(settings.api_url, settings.api_key) as client:
        before = issue_ids(client, settings)
        first = hermes(prompt, out, "delegate")
        created = [i for i in issue_ids(client, settings) if i not in before]
        summary: dict = {"scenario": name, "request_id": request_id, "hermes_session": first["session_id"],
                         "new_issues_after_first_message": len(created)}
        if len(created) != 1:
            summary["error"] = f"expected exactly one new issue, found {len(created)}"
            (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2))
            print(summary)
            return 1
        issue = issue_ids(client, settings)[created[0]]
        ref = issue["identifier"]
        summary["issue"] = ref

        if duplicate:
            hermes(prompt, out, "duplicate-notification")
            summary["new_issues_after_duplicate"] = len([i for i in issue_ids(client, settings) if i not in before])

        final = wait_terminal(client, settings, ref)
        report = build_report(client, settings, ref, detail=True, include_diff=True, log_bytes=4000)
        (out / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str))
        hermes(REPORT_PROMPT, out, "report", resume=first["session_id"])

    verification = report.get("verification") if isinstance(report.get("verification"), dict) else {}
    runs = report.get("runs", [])
    summary.update({
        "outcome": final.get("outcome"),
        "issue_status": report["issue"]["status"],
        "created_by": report["issue"].get("created_by"),
        "codex_runs": [r for r in runs if r.get("agent") == "Codex Engineer"],
        "verifier_runs": [r["status"] for r in runs if r.get("agent") == "Acceptance Verifier"],
        "workspace": verification.get("workspace"),
        "isolated_worktree": bool(verification.get("workspace", "").startswith(str(settings.worktree_root or ""))) and verification.get("branch", "").startswith("agent/"),
        "changed_files": verification.get("changed_files"),
        "checks": [(c.get("argv"), c.get("exit_code"), c.get("sandboxed")) for c in verification.get("checks", [])],
        "main_head_before": main_before,
        "main_head_after": git("rev-parse", "main"),
    })
    summary["main_unchanged"] = summary["main_head_before"] == summary["main_head_after"]
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2, default=str))
    print(json.dumps({k: v for k, v in summary.items() if k != "codex_runs"}, ensure_ascii=False, indent=2, default=str))
    return 0


def restart(phase: str) -> int:
    settings = Settings.load()
    path = RESULTS / "restart-run-counts.json"
    with PaperclipClient(settings.api_url, settings.api_key) as client:
        counts = {}
        for issue in issue_ids(client, settings).values():
            counts[issue["identifier"]] = {"status": issue["status"], "runs": len(items(client.get(f"/issues/{issue['id']}/runs")))}
    if phase == "before":
        RESULTS.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"before": counts}, indent=2))
        print(f"saved {len(counts)} issues; now restart Paperclip and run restart-after")
        return 0
    data = json.loads(path.read_text())
    data["after"] = counts
    changed = {k: (data["before"].get(k), v) for k, v in counts.items() if data["before"].get(k) != v}
    data["changed"] = changed
    path.write_text(json.dumps(data, indent=2))
    print("unchanged after restart" if not changed else f"changed: {changed}")
    return 0 if not changed else 1


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "preflight"
    if cmd == "preflight":
        sys.exit(0 if preflight()["ready"] else 1)
    if cmd == "success":
        sys.exit(scenario("success", SUCCESS_PROMPT, duplicate=True))
    if cmd == "failure":
        sys.exit(scenario("failure", FAILURE_PROMPT, duplicate=False))
    if cmd in ("restart-before", "restart-after"):
        sys.exit(restart(cmd.split("-")[1]))
    print(__doc__)
    sys.exit(2)
