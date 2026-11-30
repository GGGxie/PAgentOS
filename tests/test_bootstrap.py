"""Bootstrap guards: the saved configuration belongs to one Paperclip instance, board access follows the
deployment mode, container isolation only uses mounted paths, and keys never reach output or reprs.
No real Paperclip is contacted."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from pagent import cli
from pagent.bootstrap import bootstrap, desired_agents
from pagent.config import ConfigError, Settings, parse_env_file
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


# -- Docker deployment (deploy/docker, ADR-0007) -------------------------------------------

COMPOSE_ENV = Path("deploy") / "docker" / ".env"


def compose_env(home: Path, data: Path) -> None:
    (home / COMPOSE_ENV).parent.mkdir(parents=True)
    (home / COMPOSE_ENV).write_text(f"PAGENTOS_PORT=3100\nPAGENT_DATA_DIR={data}\n")


def with_transport(monkeypatch: pytest.MonkeyPatch, transport: httpx.MockTransport) -> None:
    real = cli.PaperclipClient
    monkeypatch.setattr(cli, "PaperclipClient", lambda url, key=None, **kw: real(url, key, transport=transport, backoff=0))


def test_container_agents_run_codex_without_its_sandbox_and_tell_the_verifier():
    container = desired_agents(Path("/r"), "/d/bin/codex", Path("/d/worktrees"), isolation="container")
    host = desired_agents(Path("/r"), "/d/bin/codex", Path("/d/worktrees"))
    assert container["Codex Engineer"]["adapterConfig"]["dangerouslyBypassApprovalsAndSandbox"] is True
    assert host["Codex Engineer"]["adapterConfig"]["dangerouslyBypassApprovalsAndSandbox"] is False
    assert container["Acceptance Verifier"]["adapterConfig"]["env"]["PAGENT_ISOLATION"] == "container"
    assert host["Acceptance Verifier"]["adapterConfig"]["env"]["PAGENT_ISOLATION"] == "sandbox"


def test_docker_data_dir_comes_from_the_compose_env_and_is_a_dedicated_directory(home, tmp_path_factory, capsys, monkeypatch):
    assert cli._docker_data_dir(home) is None  # host install
    monkeypatch.setattr(cli, "PaperclipClient", lambda *a, **k: pytest.fail("must not contact Paperclip"))
    assert cli.main(["bootstrap", "--isolation", "container"]) == 1
    assert "only for the Docker deployment" in json.loads(capsys.readouterr().out)["error"]["message"]
    compose_env(home, home / "data")
    with pytest.raises(ConfigError, match="inside the checkout"):
        cli._docker_data_dir(home)
    (home / COMPOSE_ENV).write_text(f"PAGENT_DATA_DIR={home.parent}\n")
    with pytest.raises(ConfigError, match="contains"):
        cli._docker_data_dir(home)
    data = tmp_path_factory.mktemp("data").resolve()
    (home / COMPOSE_ENV).write_text(f"PAGENT_DATA_DIR={data}\n")
    assert cli._docker_data_dir(home) == data


def test_docker_deployment_rejects_paths_the_container_cannot_see(home, tmp_path_factory, capsys, monkeypatch):
    data = tmp_path_factory.mktemp("data").resolve()
    compose_env(home, data)
    monkeypatch.setattr(cli, "PaperclipClient", lambda *a, **k: pytest.fail("must not contact Paperclip"))
    monkeypatch.setenv("PAGENT_REPO_PATH", str(home / "repos" / "app"))
    assert cli.main(["bootstrap"]) == 1
    message = json.loads(capsys.readouterr().out)["error"]["message"]
    assert f"repository {home / 'repos' / 'app'}" in message and f"not under {data}" in message


def test_container_isolation_refuses_a_host_paperclip_in_local_trusted_mode(home, tmp_path_factory, capsys, monkeypatch):
    data = tmp_path_factory.mktemp("data").resolve()
    compose_env(home, data)
    (data / "repos" / "sample-app" / ".git").mkdir(parents=True)
    codex = data / "bin" / "codex"
    codex.parent.mkdir()
    codex.write_text("#!/bin/sh\n")
    codex.chmod(0o755)
    with_transport(monkeypatch, httpx.MockTransport(
        lambda r: httpx.Response(200, json={"status": "ok", "deploymentMode": "local_trusted"})))
    assert cli.main(["bootstrap", "--isolation", "container"]) == 1
    assert "runs in local_trusted mode" in json.loads(capsys.readouterr().out)["error"]["message"]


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
    env_file = home / ".runtime" / "pagent.env"
    assert env_file.stat().st_mode & 0o777 == 0o600
    saved = parse_env_file(env_file)
    assert saved["PAGENT_BOARD_API_KEY"] == NEW_BOARD_KEY and saved["PAPERCLIP_API_URL"] == "http://pc.test"

    assert cli.main(["board-login"]) == 0  # the saved key is still valid: nothing to do
    assert json.loads(capsys.readouterr().out)["changed"] is False


def test_board_login_needs_a_claimed_instance(home, capsys, monkeypatch):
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
    assert not (home / ".runtime" / "pagent.env").exists()
