"""The Paperclip REST client: only reads are retried; writes rely on apply converging on the next run."""

from __future__ import annotations

import httpx
import pytest

from pagentos.paperclip import PaperclipClient, PaperclipError, PaperclipUnavailable, items, normalize_api_base


def make(handler):
    return PaperclipClient("http://pc.test", "key", transport=httpx.MockTransport(handler), backoff=0)


def test_base_url_normalization():
    assert normalize_api_base("http://h:3100") == "http://h:3100/api"
    assert normalize_api_base("http://h:3100/api/") == "http://h:3100/api"
    assert PaperclipClient("http://h:3100/api").origin == "http://h:3100"


def test_get_retries_transient_errors():
    calls = []

    def handler(req):
        calls.append(req)
        return httpx.Response(503) if len(calls) < 3 else httpx.Response(200, json={"ok": True})

    assert make(handler).get("/health") == {"ok": True}
    assert len(calls) == 3


@pytest.mark.parametrize("method", ["post", "patch", "put"])
def test_writes_are_never_retried(method):
    calls = []

    def handler(req):
        calls.append(req)
        return httpx.Response(503, json={"error": "busy"})

    with pytest.raises(PaperclipError) as err:
        getattr(make(handler), method)("/companies/c/agents", {"name": "n"})
    assert len(calls) == 1
    assert err.value.status == 503


def test_errors_carry_message_code_and_the_key_is_sent_as_bearer():
    seen = {}

    def handler(req):
        seen.update(req.headers)
        return httpx.Response(409, json={"error": {"message": "stale base revision", "code": "INSTRUCTION_REVISION_CONFLICT"}})

    with pytest.raises(PaperclipError) as err:
        make(handler).put("/agents/a/instructions-bundle/file", {"content": "x"})
    assert err.value.code == "INSTRUCTION_REVISION_CONFLICT" and "stale base revision" in str(err.value)
    assert err.value.to_dict()["status"] == 409
    assert seen["authorization"] == "Bearer key"


def test_connection_failure_is_reported_as_unavailable():
    def handler(req):
        raise httpx.ConnectError("refused")

    with pytest.raises(PaperclipUnavailable):
        make(handler).get("/health")


def test_items_accepts_only_a_bare_list():
    assert items([{"id": 1}]) == [{"id": 1}]
    assert items({"items": [{"id": 1}]}) == []
