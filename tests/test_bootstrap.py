"""Bootstrap guards: the saved configuration belongs to one Paperclip instance, board access follows the
deployment mode, and keys never reach output or reprs. No real Paperclip is contacted."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from pagent import cli
from pagent.bootstrap import bootstrap
from pagent.config import ConfigError, Settings
from pagent.paperclip import PaperclipClient, PaperclipError


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("PAGENTOS_HOME", str(tmp_path))
    for key in ("PAGENT_ENV_FILE", *Settings._KEYS):
        monkeypatch.delenv(key, raising=False)
    return tmp_path.resolve()


def test_settings_repr_does_not_contain_keys():
    text = repr(Settings(api_key="agent-secret", board_api_key="board-secret", company_id="co"))
    assert "agent-secret" not in text and "board-secret" not in text and "co" in text


def test_bootstrap_stops_before_any_write_when_the_instance_lacks_the_recorded_company(home):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.url.path == "/api/health":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/api/companies":
            return httpx.Response(200, json=[{"id": "someone-else", "name": "Personal Agent OS", "status": "active"}])
        return httpx.Response(500, json={"error": "unexpected"})

    board = PaperclipClient("http://pc.test", transport=httpx.MockTransport(handler), backoff=0)
    with pytest.raises(ConfigError, match="company co-local from the saved configuration does not exist at http://pc.test"):
        bootstrap(board, root=home, repo_path=home, codex_bin="/bin/true", worktree_root=home,
                  existing=Settings(company_id="co-local", api_key="saved-key"),
                  key_checker=lambda key: pytest.fail("saved key must not be sent"))
    assert calls == [("GET", "/api/health"), ("GET", "/api/companies")]


def test_board_credentials_follow_the_deployment_mode(home):
    env_file = home / ".runtime" / "pagent.env"
    s = Settings(api_url="http://pc.test")
    never = lambda key: pytest.fail("no key check in local_trusted mode")  # noqa: E731
    assert cli._board_key("local_trusted", s, env_file, never) is None
    assert cli._board_key(None, s, env_file, never) is None
    with pytest.raises(ConfigError, match=r"authenticated mode: bootstrap needs a board API key.*pagent\.env"):
        cli._board_key("authenticated", s, env_file, lambda key: True)
    s.board_api_key = "bk"
    with pytest.raises(ConfigError, match="was rejected"):
        cli._board_key("authenticated", s, env_file, lambda key: False)
    assert cli._board_key("authenticated", s, env_file, lambda key: key == "bk") == "bk"


def test_health_check_rejects_a_server_that_is_not_paperclip():
    client = PaperclipClient("http://pc.test", transport=httpx.MockTransport(lambda r: httpx.Response(200, text="<html>")), backoff=0)
    with pytest.raises(PaperclipError, match="did not answer like Paperclip"):
        cli._health(client)


def test_bootstrap_rejects_an_invalid_url_before_contacting_paperclip(home, capsys, monkeypatch):
    monkeypatch.setattr(cli, "PaperclipClient", lambda *a, **k: pytest.fail("must not contact Paperclip"))
    code = cli.main(["bootstrap", "--url", "127.0.0.1:3200"])
    out = json.loads(capsys.readouterr().out)
    assert code == 1 and "invalid Paperclip URL" in out["error"]["message"]
