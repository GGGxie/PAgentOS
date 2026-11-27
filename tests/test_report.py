import pytest

from pagent.report import build_report, compute_outcome

TRUSTED_PASS = {"present": True, "trusted_author": True, "verdict": "pass"}


def issue(status, state=None):
    return {"status": status, "executionState": state}


COMPLETED = {"status": "completed", "lastDecisionOutcome": "approved"}


@pytest.mark.parametrize(
    "iss, runs, verification, expected",
    [
        (issue("done", COMPLETED), [], TRUSTED_PASS, "accepted"),
        (issue("done", None), [], TRUSTED_PASS, "done_unverified"),
        (issue("done", COMPLETED), [], {"present": True, "trusted_author": False, "verdict": "pass"}, "done_unverified"),
        (issue("done", COMPLETED), [], {"present": True, "trusted_author": True, "verdict": "fail"}, "done_unverified"),
        (issue("done", COMPLETED), [], {"present": False}, "done_unverified"),
        (issue("in_review", {"status": "pending", "currentParticipant": {"type": "agent", "agentId": "verifier"}}), [], {"present": False}, "verifying"),
        (issue("in_review", {"status": "pending", "currentParticipant": {"type": "user", "userId": "local-board"}}), [], {"present": True}, "needs_human"),
        (issue("in_progress", {"status": "changes_requested"}), [{"status": "running"}], {"present": True, "reasons": ["x"]}, "changes_requested"),
        (issue("in_progress"), [{"status": "running"}], {"present": False}, "running"),
        (issue("todo"), [{"status": "timed_out", "error_code": "timeout", "error": "Timed out"}], {"present": False}, "failed"),
        (issue("todo"), [], {"present": False}, "queued"),
        (issue("cancelled"), [{"status": "cancelled"}], {"present": False}, "cancelled"),
        (issue("blocked"), [], {"present": False}, "blocked"),
    ],
)
def test_outcome_rules(iss, runs, verification, expected):
    outcome, _ = compute_outcome(iss, runs, verification, "verifier")
    assert outcome == expected


def test_report_marks_missing_cost_and_verification_unavailable(client, fake, settings):
    fake.issues["issue-1"] = {"id": "issue-1", "identifier": "PER-1", "title": "t", "status": "in_progress",
                              "assigneeAgentId": "codex", "createdByAgentId": "hermes", "executionState": None}
    fake.runs["r1"] = {"id": "r1", "issueId": "issue-1", "agentId": "codex", "status": "running",
                       "usageJson": {"inputTokens": 10}, "resultJson": {}, "createdAt": "2026-11-27T00:00:00Z"}
    report = build_report(client, settings, "PER-1")
    assert report["outcome"] == "running"
    assert report["runs"][0]["agent"] == "Codex Engineer"
    assert report["runs"][0]["cost_usd"] == "unavailable"
    assert report["verification"] == "unavailable"
    assert any(u.startswith("cost_usd") for u in report["unavailable"])
