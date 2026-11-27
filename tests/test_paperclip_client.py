import httpx
import pytest

from pagent.paperclip import PaperclipClient, PaperclipError, PaperclipUnavailable, normalize_api_base


def make(handler):
    return PaperclipClient("http://pc.test", "key", transport=httpx.MockTransport(handler), backoff=0)


def test_base_url_normalization():
    assert normalize_api_base("http://h:3100") == "http://h:3100/api"
    assert normalize_api_base("http://h:3100/api/") == "http://h:3100/api"


def test_get_retries_transient_errors():
    calls = []

    def handler(req):
        calls.append(req)
        return httpx.Response(503) if len(calls) < 3 else httpx.Response(200, json={"ok": True})

    assert make(handler).get("/health") == {"ok": True}
    assert len(calls) == 3


def test_writes_are_never_retried():
    calls = []

    def handler(req):
        calls.append(req)
        return httpx.Response(503, json={"error": "busy"})

    with pytest.raises(PaperclipError) as err:
        make(handler).post("/companies/c/issues", {"title": "t"})
    assert len(calls) == 1
    assert err.value.status == 503


def test_error_body_and_run_id_header():
    seen = {}

    def handler(req):
        seen.update(req.headers)
        return httpx.Response(422, json={"error": "Only the active reviewer can advance", "code": "x"})

    client = PaperclipClient("http://pc.test", "key", run_id="run-9", transport=httpx.MockTransport(handler))
    with pytest.raises(PaperclipError) as err:
        client.patch("/issues/1", {"status": "done"})
    assert err.value.code == "x" and "active reviewer" in str(err.value)
    assert seen["x-paperclip-run-id"] == "run-9"
    assert seen["authorization"] == "Bearer key"


def test_connection_failure_is_reported_as_unavailable():
    def handler(req):
        raise httpx.ConnectError("refused")

    with pytest.raises(PaperclipUnavailable):
        make(handler).get("/health")
