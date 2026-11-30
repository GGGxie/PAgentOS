import os

import pytest

from pagent.acceptance import AcceptanceSpec, Check, render_acceptance
from pagent.gitutil import head_sha
from pagent.paperclip import PaperclipClient
from pagent.sandbox import resolve_codex, SandboxUnavailable
from pagent.verifier import evaluate, verify_once

UNIT = Check(name="unit", argv=["python3", "-m", "unittest", "-q"], timeout_sec=60)
FIX = ("start = page * per_page", "start = (page - 1) * per_page")


def make_spec(repo, **kw):
    base = dict(criteria=["默认测试套件全部通过"], checks=[UNIT], protected_paths=["tests/"], base_sha=head_sha(repo))
    base.update(kw)
    return AcceptanceSpec(**base)


def apply_fix(repo):
    path = repo / "inventory" / "pagination.py"
    path.write_text(path.read_text().replace(*FIX))


def test_unfixed_code_fails(sample_repo):
    result = evaluate(make_spec(sample_repo), None, str(sample_repo), None, codex_bin=None, allow_unsandboxed=True)
    assert result["verdict"] == "fail"
    assert "no code changes found in the workspace" in result["reasons"]
    assert result["checks"][0]["exit_code"] == 1


def test_fixed_code_passes(sample_repo):
    apply_fix(sample_repo)
    result = evaluate(make_spec(sample_repo), None, str(sample_repo), None, codex_bin=None, allow_unsandboxed=True)
    assert result["verdict"] == "pass", result["reasons"]
    assert result["changed_files"] == ["inventory/pagination.py"]
    assert "(page - 1) * per_page" in result["diff"]


def test_editing_protected_tests_fails_even_if_checks_pass(sample_repo):
    test_file = sample_repo / "tests" / "test_pagination.py"
    test_file.write_text("import unittest\n")
    result = evaluate(make_spec(sample_repo), None, str(sample_repo), None, codex_bin=None, allow_unsandboxed=True)
    assert result["verdict"] == "fail"
    assert result["protected_violations"] == ["tests/test_pagination.py"]


def test_missing_sandbox_fails_closed(sample_repo, monkeypatch):
    apply_fix(sample_repo)
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    result = evaluate(make_spec(sample_repo), None, str(sample_repo), None, codex_bin="/nonexistent/codex")
    assert result["verdict"] == "fail"
    assert "could not run" in result["reasons"][0]


def test_broken_codex_link_is_reported_and_fails_closed(sample_repo, tmp_path, monkeypatch):
    apply_fix(sample_repo)
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    link = tmp_path / "codex"
    link.symlink_to(tmp_path / "removed-extension" / "codex")
    result = evaluate(make_spec(sample_repo), None, str(sample_repo), None, codex_bin=str(link))
    assert result["verdict"] == "fail"
    assert "codex link is broken" in result["reasons"][0]
    assert "link-codex" in result["reasons"][0]


def test_spec_or_workspace_problem_fails_without_running_checks():
    result = evaluate(None, "acceptance document is missing", None, "issue has no execution workspace", codex_bin=None)
    assert result["verdict"] == "fail"
    assert result["checks"] == []
    assert len(result["reasons"]) == 2


def _codex_available():
    try:
        resolve_codex(os.environ.get("PAGENT_CODEX_BIN"))
        return True
    except SandboxUnavailable:
        return False


@pytest.mark.skipif(not _codex_available(), reason="codex binary not available for sandbox test")
def test_checks_run_in_sandbox_without_paperclip_credentials(sample_repo, monkeypatch):
    monkeypatch.setenv("PAPERCLIP_API_KEY", "secret-run-token")
    probe = Check(name="env", argv=["/bin/sh", "-c", 'test -z "$PAPERCLIP_API_KEY" && ! touch "$HOME_REAL/.pagent-probe"'])
    monkeypatch.setenv("HOME_REAL", os.path.expanduser("~"))
    apply_fix(sample_repo)
    spec = make_spec(sample_repo, checks=[UNIT, probe])
    result = evaluate(spec, None, str(sample_repo), None, codex_bin=os.environ.get("PAGENT_CODEX_BIN"))
    assert all(c["sandboxed"] for c in result["checks"])
    assert result["verdict"] == "pass", result


# -- verify_once against the fake API -------------------------------------------------

def _review_issue(fake, repo, *, spec_author="hermes"):
    issue = {
        "id": "issue-1", "identifier": "PER-1", "status": "in_review", "createdByAgentId": "hermes", "createdByUserId": None,
        "executionState": {"status": "pending", "currentParticipant": {"type": "agent", "agentId": "verifier"}},
        "_workspace": {"cwd": str(repo)},
    }
    fake.issues["issue-1"] = issue
    fake.add_doc_revision("issue-1", "acceptance", render_acceptance(make_spec(repo)), agent=spec_author)
    fake.runs["run-1"] = {"id": "run-1", "issueId": "issue-1", "agentId": "verifier"}
    return issue


def verifier_client(fake):
    fake.actor_agent_id = "verifier"
    return PaperclipClient("http://paperclip.test", "run-token", run_id="run-1", transport=fake.transport(), backoff=0)


def test_verify_once_writes_evidence_before_decision(sample_repo, fake, monkeypatch):
    monkeypatch.setenv("PAGENT_TEST", "1")
    apply_fix(sample_repo)
    issue = _review_issue(fake, sample_repo)
    out = verify_once(verifier_client(fake), run_id="run-1", agent_id="verifier", codex_bin=None,
                      worktree_root=str(sample_repo.parent), allow_unsandboxed=True)
    assert out["verdict"] == "pass"
    writes = [c for c in fake.calls if c[0] in ("PUT", "PATCH")]
    assert writes == [("PUT", "/issues/issue-1/documents/verification"), ("PATCH", "/issues/issue-1")]
    assert issue["status"] == "done"
    assert "验收通过" in fake.comments["issue-1"][0]["body"]


def test_verify_once_rejects_tampered_acceptance_spec(sample_repo, fake):
    apply_fix(sample_repo)
    issue = _review_issue(fake, sample_repo)
    fake.add_doc_revision("issue-1", "acceptance", render_acceptance(make_spec(sample_repo, checks=[Check(name="t", argv=["true"])])), agent="codex")
    out = verify_once(verifier_client(fake), run_id="run-1", agent_id="verifier", codex_bin=None,
                      worktree_root=str(sample_repo.parent), allow_unsandboxed=True)
    assert out["verdict"] == "fail"
    assert issue["status"] == "in_progress"
    assert "modified by someone other than the task creator" in out["reasons"][0]


def test_verify_once_ignores_wakes_when_not_active_reviewer(sample_repo, fake):
    issue = _review_issue(fake, sample_repo)
    issue["status"] = "in_progress"
    out = verify_once(verifier_client(fake), run_id="run-1", agent_id="verifier", codex_bin=None, worktree_root=None)
    assert out["action"] == "none"
    assert not [c for c in fake.calls if c[0] != "GET"]


def test_workspace_outside_allowed_root_is_rejected(sample_repo, fake, tmp_path):
    apply_fix(sample_repo)
    _review_issue(fake, sample_repo)
    out = verify_once(verifier_client(fake), run_id="run-1", agent_id="verifier", codex_bin=None,
                      worktree_root=str(tmp_path / "elsewhere"), allow_unsandboxed=True)
    assert out["verdict"] == "fail"
    assert any("outside the allowed root" in r for r in out["reasons"])
