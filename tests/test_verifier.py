import os
import tempfile

import pytest

from pagent import verifier
from pagent.acceptance import AcceptanceSpec, Check, render_acceptance
from pagent.gitutil import head_sha
from pagent.paperclip import PaperclipClient
from pagent.sandbox import run_check
from pagent.verifier import evaluate, render_verification, verify_once

from conftest import pinned_codex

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
    result = evaluate(make_spec(sample_repo), None, str(sample_repo), None, codex_bin=None, sandbox=False)
    assert result["verdict"] == "fail"
    assert "no code changes found in the workspace" in result["reasons"]
    assert result["checks"][0]["exit_code"] == 1


def test_fixed_code_passes(sample_repo):
    apply_fix(sample_repo)
    result = evaluate(make_spec(sample_repo), None, str(sample_repo), None, codex_bin=None, sandbox=False)
    assert result["verdict"] == "pass", result["reasons"]
    assert result["changed_files"] == ["inventory/pagination.py"]
    assert "(page - 1) * per_page" in result["diff"]


def test_editing_protected_tests_fails_even_if_checks_pass(sample_repo):
    test_file = sample_repo / "tests" / "test_pagination.py"
    test_file.write_text("import unittest\n")
    result = evaluate(make_spec(sample_repo), None, str(sample_repo), None, codex_bin=None, sandbox=False)
    assert result["verdict"] == "fail"
    assert result["protected_violations"] == ["tests/test_pagination.py"]


def test_missing_sandbox_fails_closed(sample_repo, tmp_path, monkeypatch):
    apply_fix(sample_repo)
    # Another `codex` on PATH must not stand in for the configured one.
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "codex").write_text("#!/bin/sh\nexec \"$@\"\n")
    (tmp_path / "bin" / "codex").chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:{os.environ['PATH']}")
    result = evaluate(make_spec(sample_repo), None, str(sample_repo), None, codex_bin="/nonexistent/codex")
    assert result["verdict"] == "fail"
    assert "could not run" in result["reasons"][0]


def test_broken_codex_link_is_reported_and_fails_closed(sample_repo, tmp_path):
    apply_fix(sample_repo)
    link = tmp_path / "codex"
    link.symlink_to(tmp_path / "removed-extension" / "codex")
    result = evaluate(make_spec(sample_repo), None, str(sample_repo), None, codex_bin=str(link))
    assert result["verdict"] == "fail"
    assert "codex link is broken" in result["reasons"][0]
    assert "link-codex" in result["reasons"][0]


def test_container_isolation_runs_checks_directly_and_records_it(sample_repo):
    apply_fix(sample_repo)
    result = evaluate(make_spec(sample_repo), None, str(sample_repo), None, codex_bin="/nonexistent/codex", sandbox=False)
    assert result["verdict"] == "pass", result["reasons"]
    assert result["check_isolation"] == "container"
    assert [c["sandboxed"] for c in result["checks"]] == [False]
    body = render_verification(result, {"verified_at": "t", "run_id": "r"})
    assert "验收命令隔离：Paperclip 容器" in body and "sandbox=False" in body


@pytest.mark.parametrize("value, sandbox", [(None, True), ("sandbox", True), ("container", False), ("Container", True), ("", True)])
def test_verifier_skips_the_sandbox_only_for_container_isolation(monkeypatch, value, sandbox):
    class Client:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

    seen = {}
    monkeypatch.setattr(verifier, "PaperclipClient", Client)
    monkeypatch.setattr(verifier, "verify_once", lambda client, **kw: seen.update(kw) or {"action": "none"})
    monkeypatch.setattr(verifier.signal, "signal", lambda *args: None)
    for key, val in {"PAPERCLIP_RUN_ID": "run-1", "PAPERCLIP_AGENT_ID": "verifier", "PAPERCLIP_API_KEY": "run-token"}.items():
        monkeypatch.setenv(key, val)
    if value is None:
        monkeypatch.delenv("PAGENT_ISOLATION", raising=False)
    else:
        monkeypatch.setenv("PAGENT_ISOLATION", value)
    assert verifier.main() == 0
    assert seen["sandbox"] is sandbox


def test_spec_or_workspace_problem_fails_without_running_checks():
    result = evaluate(None, "acceptance document is missing", None, "issue has no execution workspace", codex_bin=None)
    assert result["verdict"] == "fail"
    assert result["checks"] == []
    assert len(result["reasons"]) == 2


def _sandbox_works() -> bool:
    """The pinned codex exists and `codex sandbox` starts here (on Linux it needs bubblewrap and user namespaces)."""
    codex = pinned_codex()
    if not codex:
        return False
    with tempfile.TemporaryDirectory() as tmp:
        return run_check("probe", ["/bin/sh", "-c", "exit 0"], tmp, 60, codex_bin=codex).passed


@pytest.mark.skipif(not _sandbox_works(), reason="pinned codex not available, or its sandbox cannot start here")
def test_checks_run_in_sandbox_without_paperclip_credentials(sample_repo, monkeypatch):
    monkeypatch.setenv("PAPERCLIP_API_KEY", "secret-run-token")
    probe = Check(name="env", argv=["/bin/sh", "-c", 'test -z "$PAPERCLIP_API_KEY" && ! touch "$HOME_REAL/.pagent-probe"'])
    offline = Check(name="net", argv=["/bin/sh", "-c", "! curl -s -m 5 -o /dev/null https://github.com"])
    monkeypatch.setenv("HOME_REAL", os.path.expanduser("~"))
    apply_fix(sample_repo)
    spec = make_spec(sample_repo, checks=[UNIT, probe, offline])
    result = evaluate(spec, None, str(sample_repo), None, codex_bin=pinned_codex())
    assert all(c["sandboxed"] for c in result["checks"])
    assert result["verdict"] == "pass", result
    exit7 = run_check("exit", ["/bin/sh", "-c", "exit 7"], sample_repo, 60, codex_bin=pinned_codex())
    assert (exit7.exit_code, exit7.sandboxed) == (7, True)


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
                      worktree_root=str(sample_repo.parent), sandbox=False)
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
                      worktree_root=str(sample_repo.parent), sandbox=False)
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
                      worktree_root=str(tmp_path / "elsewhere"), sandbox=False)
    assert out["verdict"] == "fail"
    assert any("outside the allowed root" in r for r in out["reasons"])
