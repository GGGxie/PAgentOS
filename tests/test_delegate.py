import pytest

from pagent.acceptance import AcceptanceSpec, Check, parse_acceptance
from pagent.delegate import delegate, idempotency_key
from pagent.paperclip import PaperclipError

SPEC = AcceptanceSpec(criteria=["默认测试套件全部通过"], checks=[Check(name="unit", argv=["python3", "-m", "unittest", "-q"])], protected_paths=["tests/"])


def test_first_call_creates_todo_task_and_writes_spec(client, fake, settings):
    out = delegate(client, settings, title="Fix pagination", description="page 1 is wrong", spec=SPEC)
    issue = fake.issues[out["issue"]["id"]]
    assert out["deduplicated"] is False
    assert issue["status"] == "todo"
    assert issue["assigneeAgentId"] == "codex"
    stage = issue["executionPolicy"]["stages"][0]
    assert stage == {"type": "review", "participants": [{"type": "agent", "agentId": "verifier"}]}
    writes = [c for c in fake.calls if c[0] != "GET"]
    # No PATCH or comment: agent keys outside a heartbeat run may not update issues.
    assert writes == [
        ("POST", "/companies/co1/issues"),
        ("PUT", f"/issues/{issue['id']}/documents/acceptance"),
    ]
    assert parse_acceptance(fake.docs[(issue["id"], "acceptance")]["body"]).fingerprint() == SPEC.fingerprint()
    assert "pagent-request: pagent:v1:" in issue["description"]


def test_create_request_does_not_send_responsible_user(client, fake, settings):
    # Paperclip returns 422 when an agent key sets responsibleUserId (verified live).
    delegate(client, settings, title="Fix pagination", description="", spec=SPEC)
    create_body = fake.bodies[0]
    assert "responsibleUserId" not in create_body
    assert create_body["status"] == "todo" and create_body["idempotencyKey"].startswith("pagent:v1:")


def test_replay_returns_same_issue_without_writes(client, fake, settings):
    first = delegate(client, settings, title="Fix pagination", description="x", spec=SPEC)
    fake.calls.clear()
    second = delegate(client, settings, title="  fix   PAGINATION ", description="different wording", spec=SPEC)
    assert second["issue"]["id"] == first["issue"]["id"]
    assert second["deduplicated"] is True
    assert [c for c in fake.calls if c[0] != "GET"] == [("POST", "/companies/co1/issues")]
    assert "acceptance document already present" in second["steps"]
    assert len(fake.issues) == 1


def test_replay_after_completion_changes_nothing(client, fake, settings):
    first = delegate(client, settings, title="Fix pagination", description="x", spec=SPEC)
    fake.issues[first["issue"]["id"]]["status"] = "done"
    fake.calls.clear()
    again = delegate(client, settings, title="Fix pagination", description="x", spec=SPEC)
    assert again["deduplicated"] is True and again["issue"]["status"] == "done"
    assert [c for c in fake.calls if c[0] != "GET"] == [("POST", "/companies/co1/issues")]


def test_request_id_keys_ignore_content():
    a = idempotency_key("p", "one", SPEC, request_id="msg-1")
    b = idempotency_key("p", "two", SPEC.model_copy(update={"criteria": ["other"]}), request_id="msg-1")
    assert a == b
    assert idempotency_key("p", "one", SPEC) != idempotency_key("p", "one", SPEC, request_id="msg-1")


def test_reused_request_id_with_different_spec_is_rejected(client, fake, settings):
    delegate(client, settings, title="t", description="", spec=SPEC, request_id="msg-9")
    other = SPEC.model_copy(update={"criteria": ["something else"]})
    with pytest.raises(PaperclipError) as err:
        delegate(client, settings, title="t", description="", spec=other, request_id="msg-9")
    assert err.value.code == "acceptance_conflict"


def test_crash_before_spec_write_is_recovered_by_replay(client, fake, settings):
    out = delegate(client, settings, title="t", description="", spec=SPEC)
    issue_id = out["issue"]["id"]
    del fake.docs[(issue_id, "acceptance")]  # pretend the PUT never happened
    again = delegate(client, settings, title="t", description="", spec=SPEC)
    assert again["deduplicated"] is True
    assert "acceptance document written" in again["steps"]
    assert (issue_id, "acceptance") in fake.docs


def test_write_errors_are_not_retried(client, fake, settings):
    fake.fail_on[("POST", "/companies/co1/issues")] = [503]
    with pytest.raises(PaperclipError):
        delegate(client, settings, title="t", description="", spec=SPEC)
    assert fake.calls.count(("POST", "/companies/co1/issues")) == 1
    assert fake.issues == {}


# -- projects ---------------------------------------------------------------------

def _repo_on_branch(tmp_path, branch):
    from conftest import git

    repo = tmp_path / f"repo-{branch}"
    repo.mkdir()
    (repo / "a.txt").write_text("a\n")
    git(repo, "init", "-q", "-b", branch)
    git(repo, "add", "-A")
    git(repo, "-c", "commit.gpgsign=false", "commit", "-q", "-m", "init")
    return repo, git(repo, "rev-parse", branch).strip()


def test_delegate_to_named_project_uses_its_repo_and_base_ref(client, fake, settings, tmp_path):
    repo, sha = _repo_on_branch(tmp_path, "trunk")
    fake.add_project("proj2", "billing-service", repo_path=str(repo), base_ref="trunk")
    out = delegate(client, settings, title="Fix pagination", description="", spec=SPEC, project_name="Billing-Service")
    issue = fake.issues[out["issue"]["id"]]
    assert issue["projectId"] == "proj2"
    assert out["project"] == {"name": "billing-service", "repo_path": str(repo), "base_ref": "trunk"}
    stored = parse_acceptance(fake.docs[(issue["id"], "acceptance")]["body"])
    assert (stored.base_sha, stored.base_ref) == (sha, "trunk")


def test_same_request_in_another_project_is_a_different_task(client, fake, settings, tmp_path):
    fake.add_project("proj2", "billing-service", repo_path=None)
    a = delegate(client, settings, title="t", description="", spec=SPEC)
    b = delegate(client, settings, title="t", description="", spec=SPEC, project_name="billing-service")
    assert a["issue"]["id"] != b["issue"]["id"]


def test_unknown_project_lists_available_names(client, fake, settings):
    from pagent.config import ConfigError

    with pytest.raises(ConfigError) as err:
        delegate(client, settings, title="t", description="", spec=SPEC, project_name="nope")
    assert "available projects: sample-app" in str(err.value)
    assert fake.issues == {}


def test_repository_state_does_not_change_the_fingerprint():
    older = SPEC.model_copy(update={"base_sha": "a" * 40})
    newer = SPEC.model_copy(update={"base_sha": "b" * 40, "base_ref": "trunk"})
    assert older.fingerprint() == newer.fingerprint() == SPEC.fingerprint()


def test_list_covers_all_projects_unless_filtered(client, fake, settings):
    from pagent.report import list_tasks

    fake.add_project("proj2", "billing-service", repo_path=None)
    delegate(client, settings, title="a", description="", spec=SPEC)
    delegate(client, settings, title="b", description="", spec=SPEC, project_name="billing-service")
    everything = list_tasks(client, settings)
    assert sorted(t["project"] for t in everything) == ["billing-service", "sample-app"]
    only = list_tasks(client, settings, project_name="billing-service")
    assert [t["title"] for t in only] == ["b"]
