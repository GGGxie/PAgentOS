"""pagentos command line: local settings, data directory rules, board access per deployment mode, board login.
No real Paperclip is contacted."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from pagentos import cli
from pagentos.config import ConfigError, Settings, parse_env_file, resolve_data_dir


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A checkout without .runtime and a fake home directory, so nothing real is read or written."""
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    monkeypatch.setenv("PAGENTOS_HOME", str(checkout))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    for key in ("PAGENTOS_ENV_FILE", *Settings._KEYS):
        monkeypatch.delenv(key, raising=False)
    return checkout.resolve()


def with_transport(monkeypatch: pytest.MonkeyPatch, transport: httpx.MockTransport) -> None:
    real = cli.PaperclipClient
    monkeypatch.setattr(cli, "PaperclipClient", lambda url, key=None, **kw: real(url, key, transport=transport, backoff=0))


def test_settings_repr_does_not_contain_the_board_key():
    text = repr(Settings(board_api_key="board-secret", company_id="co"))
    assert "board-secret" not in text and "co" in text


def test_the_data_directory_defaults_to_pagentos_data_in_home(home, tmp_path):
    assert resolve_data_dir(Settings(), home) == (tmp_path / "home" / "pagentos-data").resolve()


def test_the_data_directory_must_be_a_dedicated_directory(home, tmp_path):
    with pytest.raises(ConfigError, match="inside the checkout"):
        resolve_data_dir(Settings(data_dir=str(home / "data")), home)
    with pytest.raises(ConfigError, match="contains"):
        resolve_data_dir(Settings(data_dir=str(tmp_path)), home)


def test_the_docker_deployment_fixes_the_data_directory(home, tmp_path):
    compose = home / "deploy" / "docker" / ".env"
    compose.parent.mkdir(parents=True)
    compose.write_text(f"PAGENTOS_DATA_DIR={tmp_path / 'docker-data'}\n")
    assert resolve_data_dir(Settings(), home) == (tmp_path / "docker-data").resolve()
    with pytest.raises(ConfigError, match="differs from"):
        resolve_data_dir(Settings(data_dir=str(tmp_path / "other")), home)


def test_board_credentials_follow_the_deployment_mode(home):
    env_file = home / ".runtime" / "pagentos.env"
    s = Settings(api_url="http://pc.test")
    never = lambda url, key: pytest.fail("no key check in local_trusted mode")  # noqa: E731
    assert cli._board_key("local_trusted", s, env_file, never) is None
    with pytest.raises(ConfigError, match=r"authenticated mode and needs a board API key.*pagentos\.env"):
        cli._board_key("authenticated", s, env_file, lambda url, key: True)
    s.board_api_key = "bk"
    with pytest.raises(ConfigError, match="was rejected"):
        cli._board_key("authenticated", s, env_file, lambda url, key: False)
    assert cli._board_key("authenticated", s, env_file, lambda url, key: key == "bk") == "bk"


def test_health_check_rejects_a_server_that_is_not_paperclip():
    client = cli.PaperclipClient("http://pc.test", transport=httpx.MockTransport(lambda r: httpx.Response(200, text="<html>")), backoff=0)
    with pytest.raises(cli.PaperclipError, match="did not answer like Paperclip"):
        cli._health(client)


def test_apply_rejects_an_invalid_url_before_contacting_paperclip(capsys, monkeypatch):
    monkeypatch.setattr(cli, "PaperclipClient", lambda *a, **k: pytest.fail("must not contact Paperclip"))
    assert cli.main(["apply", "--url", "127.0.0.1:3200"]) == 1
    assert "invalid Paperclip URL" in json.loads(capsys.readouterr().out)["error"]["message"]


def test_container_isolation_is_only_for_the_docker_deployment(capsys, monkeypatch):
    monkeypatch.setattr(cli, "PaperclipClient", lambda *a, **k: pytest.fail("must not contact Paperclip"))
    assert cli.main(["apply", "--isolation", "container"]) == 1
    assert "only for the Docker deployment" in json.loads(capsys.readouterr().out)["error"]["message"]


def test_apply_needs_the_pinned_codex_in_the_data_directory(home, tmp_path, capsys, monkeypatch):
    # The repository's declaration in the isolated checkout: the real checkout may hold a deploy/docker/.env
    # of this machine's deployment, which fixes the data directory.
    (home / "paperclip").symlink_to(Path(__file__).resolve().parents[1] / "paperclip", target_is_directory=True)
    monkeypatch.setattr(cli, "PaperclipClient", lambda *a, **k: pytest.fail("must not contact Paperclip"))
    assert cli.main(["apply", "--data-dir", str(tmp_path / "data")]) == 1
    message = json.loads(capsys.readouterr().out)["error"]["message"]
    assert f"codex binary not found or link broken: {tmp_path / 'data' / 'bin' / 'codex'}" in message


def test_info_reads_the_version_with_the_board_key(home, capsys, monkeypatch):
    """Authenticated Paperclip leaves the version out of /health for anonymous callers (2026.1117.0)."""
    env_file = home / ".runtime" / "pagentos.env"
    env_file.parent.mkdir()
    env_file.write_text("PAPERCLIP_API_URL=http://pc.test\nPAGENTOS_BOARD_API_KEY=bk\nPAGENTOS_COMPANY_ID=co\n")

    def handler(request: httpx.Request) -> httpx.Response:
        path, signed_in = request.url.path, request.headers.get("authorization") == "Bearer bk"
        if path == "/api/health":
            return httpx.Response(200, json={"status": "ok", "deploymentMode": "authenticated",
                                             **({"version": "2026.1117.0"} if signed_in else {})})
        if path == "/.well-known/oauth-protected-resource/mcp/paperclip":
            return httpx.Response(200, json={"resource": "http://localhost:3100/mcp/paperclip"})
        if not signed_in:
            return httpx.Response(401, json={"error": "unauthorized"})
        if path == "/api/cli-auth/me":
            return httpx.Response(200, json={"userId": "u1", "source": "board_key"})
        if path == "/api/instance/settings/experimental":
            return httpx.Response(200, json={"enableIsolatedWorkspaces": True, "enablePublicMcp": True})
        if path in ("/api/companies/co/agents", "/api/companies/co/projects"):
            return httpx.Response(200, json=[])
        return httpx.Response(404, json={"error": "not found"})

    with_transport(monkeypatch, httpx.MockTransport(handler))
    assert cli.main(["info"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["version"] == "2026.1117.0" and out["deployment_mode"] == "authenticated"
    assert out["mcp_url"] == "http://localhost:3100/mcp/paperclip"


# -- board login (authenticated mode) ------------------------------------------------------

NEW_BOARD_KEY = "pcp_board_new-secret"


def board_login_api(*, bootstrap_status: str = "ready", polls: tuple[str, ...] = ("pending", "approved")):
    pending = list(polls)
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        path, auth = request.url.path, request.headers.get("authorization")
        calls.append(path)
        if path == "/api/health":
            return httpx.Response(200, json={"status": "ok", "deploymentMode": "authenticated", "bootstrapStatus": bootstrap_status})
        if request.method == "POST" and path == "/api/cli-auth/challenges":
            assert json.loads(request.content)["requestedAccess"] == "instance_admin_required"
            return httpx.Response(201, json={
                "id": "c1", "token": "challenge-secret", "boardApiToken": NEW_BOARD_KEY,
                "approvalPath": "/cli-auth/c1?token=challenge-secret",
                "approvalUrl": "http://pc.test/cli-auth/c1?token=challenge-secret",
                "pollPath": "/cli-auth/challenges/c1", "expiresAt": "2999-01-01T00:00:00.000Z", "suggestedPollIntervalMs": 1000,
            })
        if path == "/api/cli-auth/challenges/c1" and request.url.params.get("token") == "challenge-secret":
            return httpx.Response(200, json={"status": pending.pop(0)})
        if path == "/api/cli-auth/me" and auth == f"Bearer {NEW_BOARD_KEY}":
            return httpx.Response(200, json={"userId": "u1", "isInstanceAdmin": True, "source": "board_key", "keyId": "k1"})
        if path == "/api/board-api-keys" and auth == f"Bearer {NEW_BOARD_KEY}":
            return httpx.Response(200, json=[{"id": "k1", "expiresAt": "2027-01-01T00:00:00.000Z"}])
        return httpx.Response(401, json={"error": "unauthorized"})

    return httpx.MockTransport(handler), calls


def test_board_login_saves_the_approved_key_without_printing_it(home, capsys, monkeypatch):
    transport, _ = board_login_api()
    with_transport(monkeypatch, transport)
    monkeypatch.setattr(cli, "LOGIN_POLL_SEC", 0)
    assert cli.main(["board-login", "--url", "http://pc.test"]) == 0
    captured = capsys.readouterr()
    out = json.loads(captured.out)
    assert out["changed"] is True and out["user_id"] == "u1" and out["key_expires_at"] == "2027-01-01T00:00:00.000Z"
    assert NEW_BOARD_KEY not in captured.out + captured.err
    assert "http://pc.test/cli-auth/c1?token=challenge-secret" in captured.err
    env_file = home / ".runtime" / "pagentos.env"
    assert env_file.stat().st_mode & 0o777 == 0o600
    saved = parse_env_file(env_file)
    assert saved["PAGENTOS_BOARD_API_KEY"] == NEW_BOARD_KEY and saved["PAPERCLIP_API_URL"] == "http://pc.test"

    assert cli.main(["board-login"]) == 0  # the saved key is still valid: nothing to do
    assert json.loads(capsys.readouterr().out)["changed"] is False

    # the same instance at another address (a new port): the address is saved, the key kept
    assert cli.main(["board-login", "--url", "http://pc.test:3200"]) == 0
    assert json.loads(capsys.readouterr().out)["changed"] is False
    saved = parse_env_file(env_file)
    assert saved["PAPERCLIP_API_URL"] == "http://pc.test:3200" and saved["PAGENTOS_BOARD_API_KEY"] == NEW_BOARD_KEY


def test_board_login_needs_a_claimed_instance(capsys, monkeypatch):
    transport, calls = board_login_api(bootstrap_status="bootstrap_pending")
    with_transport(monkeypatch, transport)
    assert cli.main(["board-login", "--url", "http://pc.test"]) == 1
    assert "claim the instance" in json.loads(capsys.readouterr().out)["error"]["message"]
    assert calls == ["/api/health"]


def test_board_login_stops_when_the_request_is_cancelled(home, capsys, monkeypatch):
    transport, _ = board_login_api(polls=("pending", "cancelled"))
    with_transport(monkeypatch, transport)
    monkeypatch.setattr(cli, "LOGIN_POLL_SEC", 0)
    assert cli.main(["board-login", "--url", "http://pc.test"]) == 1
    assert "was cancelled" in json.loads(capsys.readouterr().out)["error"]["message"]
    assert not (home / ".runtime" / "pagentos.env").exists()
