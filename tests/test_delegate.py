import pytest

from pagent.acceptance import AcceptanceSpec, Check, parse_acceptance
from pagent.delegate import delegate, idempotency_key
from pagent.paperclip import PaperclipError

SPEC = AcceptanceSpec(criteria=["默认测试套件全部通过"], checks=[Check(name="unit", argv=["python3", "-m", "unittest", "-q"])], protected_paths=["tests/"])


def test_first_call_creates_backlog_writes_spec_then_releases(client, fake, settings):
    out = delegate(client, settings, title="Fix pagination", description="page 1 is wrong", spec=SPEC)
    issue = fake.issues[out["issue"]["id"]]
    assert out["deduplicated"] is False
    assert issue["status"] == "todo"
    assert issue["assigneeAgentId"] == "codex"
    stage = issue["executionPolicy"]["stages"][0]
    assert stage == {"type": "review", "participants": [{"type": "agent", "agentId": "verifier"}]}
    writes = [c for c in fake.calls if c[0] != "GET"]
    assert writes == [
        ("POST", "/companies/co1/issues"),
        ("PUT", f"/issues/{issue['id']}/documents/acceptance"),
        ("PATCH", f"/issues/{issue['id']}"),
    ]
    assert parse_acceptance(fake.docs[(issue["id"], "acceptance")]["body"]).fingerprint() == SPEC.fingerprint()
    assert "pagent-request: pagent:v1:" in issue["description"]


def test_create_request_does_not_send_responsible_user(client, fake, settings):
    # Paperclip returns 422 when an agent key sets responsibleUserId (verified live).
    delegate(client, settings, title="Fix pagination", description="", spec=SPEC)
    create_body = fake.bodies[0]
    assert "responsibleUserId" not in create_body
    assert create_body["status"] == "backlog" and create_body["idempotencyKey"].startswith("pagent:v1:")


def test_replay_returns_same_issue_without_writes(client, fake, settings):
    first = delegate(client, settings, title="Fix pagination", description="x", spec=SPEC)
    fake.calls.clear()
    second = delegate(client, settings, title="  fix   PAGINATION ", description="different wording", spec=SPEC)
    assert second["issue"]["id"] == first["issue"]["id"]
    assert second["deduplicated"] is True
    assert [c for c in fake.calls if c[0] != "GET"] == [("POST", "/companies/co1/issues")]
    assert len(fake.issues) == 1


def test_request_id_keys_ignore_content():
    a = idempotency_key("p", "one", SPEC, request_id="msg-1")
    b = idempotency_key("p", "two", SPEC.model_copy(update={"criteria": ["other"]}), request_id="msg-1")
    assert a == b
    assert idempotency_key("p", "one", SPEC) != idempotency_key("p", "one", SPEC, request_id="msg-1")


def test_reused_request_id_with_different_spec_is_rejected(client, fake, settings):
    out = delegate(client, settings, title="t", description="", spec=SPEC, request_id="msg-9")
    # Simulate a crash after creation but before release, then a replay with another spec.
    fake.issues[out["issue"]["id"]]["status"] = "backlog"
    other = SPEC.model_copy(update={"criteria": ["something else"]})
    with pytest.raises(PaperclipError) as err:
        delegate(client, settings, title="t", description="", spec=other, request_id="msg-9")
    assert err.value.code == "acceptance_conflict"


def test_crash_between_create_and_release_is_recovered_by_replay(client, fake, settings):
    fake.fail_next = []
    out = delegate(client, settings, title="t", description="", spec=SPEC)
    issue = fake.issues[out["issue"]["id"]]
    issue["status"] = "backlog"  # pretend the PATCH never happened
    again = delegate(client, settings, title="t", description="", spec=SPEC)
    assert again["issue"]["status"] == "todo"
    assert "acceptance document already present" in again["steps"]


def test_write_errors_are_not_retried(client, fake, settings):
    fake.fail_next = [503]
    with pytest.raises(PaperclipError):
        delegate(client, settings, title="t", description="", spec=SPEC)
    assert fake.calls.count(("POST", "/companies/co1/issues")) == 1
    assert fake.issues == {}
