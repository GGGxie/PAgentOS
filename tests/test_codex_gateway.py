"""Codex Engineer on a company model gateway: generated config, key handling, and the real CLI's routing."""

from __future__ import annotations

import http.server
import json
import os
import shutil
import subprocess
import threading
from argparse import Namespace
from pathlib import Path

import httpx
import pytest

from pagent import cli
from pagent.bootstrap import CODEX_SECRET_NAME, CodexGateway, codex_gateway_config, desired_agents, ensure_codex_secret
from pagent.config import ConfigError, Settings, check_gateway_url, read_key_file
from pagent.paperclip import PaperclipClient

DUMMY_KEY = "pagent-dummy-gateway-key"
GATEWAY = CodexGateway("https://gateway.example.test/v1", "gateway-model-1", DUMMY_KEY)


def overrides(config: dict) -> dict[str, str]:
    args = config["extraArgs"]
    assert args[0::2] == ["-c"] * (len(args) // 2)
    pairs = dict(a.split("=", 1) for a in args[1::2])
    return {k: json.loads(v) for k, v in pairs.items()}


def test_gateway_config_routes_codex_through_a_custom_provider_with_a_secret_reference():
    config = codex_gateway_config(GATEWAY, "secret-1")
    assert config["model"] == "gateway-model-1"
    assert overrides(config) == {
        "model_provider": "pagent_gateway",
        "model_providers.pagent_gateway.name": "Company LLM gateway",
        "model_providers.pagent_gateway.base_url": "https://gateway.example.test/v1",
        "model_providers.pagent_gateway.env_key": "OPENAI_API_KEY",
        "model_providers.pagent_gateway.wire_api": "responses",
    }
    assert config["env"] == {"OPENAI_API_KEY": {"type": "secret_ref", "secretId": "secret-1", "version": "latest"}}
    assert DUMMY_KEY not in json.dumps(config)
    assert DUMMY_KEY not in repr(GATEWAY)


def test_gateway_keeps_the_codex_sandbox_settings():
    codex = desired_agents(Path("/root"), "/bin/codex", Path("/wt"), codex_gateway_config(GATEWAY, "s"))["Codex Engineer"]
    assert codex["runner"] == "legacy"
    assert codex["adapterConfig"]["engine"] == "cli"
    assert codex["adapterConfig"]["dangerouslyBypassApprovalsAndSandbox"] is False
    assert codex["adapterConfig"]["command"] == "/bin/codex"
    assert "env" not in desired_agents(Path("/root"), "/bin/codex", Path("/wt"))["Codex Engineer"]["adapterConfig"]


# -- Paperclip secret --------------------------------------------------------------

def secrets_api(existing: list[dict]):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        calls.append((request.method, request.url.path, body))
        if request.method == "GET" and request.url.path == "/api/companies/co1/secrets":
            return httpx.Response(200, json=existing)
        if request.method == "POST" and request.url.path == "/api/companies/co1/secrets":
            return httpx.Response(201, json={"id": "new-secret", "name": body["name"]})
        if request.method == "POST" and request.url.path.endswith("/rotate"):
            return httpx.Response(200, json={"id": request.url.path.split("/")[-2], "latestVersion": 2})
        return httpx.Response(404, json={"error": "no route"})

    return PaperclipClient("http://pc.test", transport=httpx.MockTransport(handler), backoff=0), calls


def test_secret_is_created_once_from_the_key():
    board, calls = secrets_api([])
    log: list[str] = []
    assert ensure_codex_secret(board, "co1", DUMMY_KEY, log) == "new-secret"
    assert calls[-1] == ("POST", "/api/companies/co1/secrets",
                         {"name": CODEX_SECRET_NAME, "value": DUMMY_KEY,
                          "description": "Model gateway key of the Codex Engineer (written by pagent bootstrap)"})
    assert all(DUMMY_KEY not in line for line in log)


def test_existing_secret_is_reused_without_a_key_and_rotated_with_one():
    board, calls = secrets_api([{"id": "s1", "name": CODEX_SECRET_NAME, "status": "active"}])
    assert ensure_codex_secret(board, "co1", None, []) == "s1"
    assert [c[0] for c in calls] == ["GET"]
    assert ensure_codex_secret(board, "co1", DUMMY_KEY, []) == "s1"
    assert calls[-1] == ("POST", "/api/secrets/s1/rotate", {"value": DUMMY_KEY})


def test_first_bootstrap_without_a_key_explains_how_to_store_it():
    board, _ = secrets_api([{"id": "old", "name": CODEX_SECRET_NAME, "status": "archived"}])
    with pytest.raises(ConfigError, match="--codex-api-key-file"):
        ensure_codex_secret(board, "co1", None, [])


# -- inputs ---------------------------------------------------------------------------

def key_file(tmp_path: Path, content: str, mode: int = 0o600) -> Path:
    path = tmp_path / "gateway.key"
    path.write_text(content)
    path.chmod(mode)
    return path


def test_key_file_must_be_private_and_hold_one_value(tmp_path):
    assert read_key_file(key_file(tmp_path, DUMMY_KEY + "\n")) == DUMMY_KEY
    for content, mode, message in ((DUMMY_KEY, 0o644, "chmod 600"), ("", 0o600, "only the key"),
                                   ("two words", 0o600, "only the key")):
        with pytest.raises(ConfigError, match=message) as err:
            read_key_file(key_file(tmp_path, content, mode))
        assert DUMMY_KEY not in str(err.value)
    with pytest.raises(ConfigError, match="cannot read key file"):
        read_key_file(tmp_path / "missing.key")


@pytest.mark.parametrize("url, ok", [
    ("https://gw.example.test/v1", True), ("http://127.0.0.1:18931/v1", True), ("http://localhost:8080/v1", True),
    ("http://gw.example.test/v1", False), ('https://gw.example.test/v1"x', False), ("ftp://gw.example.test", False),
])
def test_gateway_url_requires_https_off_loopback(url, ok):
    if ok:
        assert check_gateway_url(url) == url
    else:
        with pytest.raises(ConfigError):
            check_gateway_url(url)


def gateway_args(**kw) -> Namespace:
    return Namespace(**{"codex_base_url": None, "codex_model": None, "codex_api_key_file": None, **kw})


def test_gateway_flags_and_saved_settings(tmp_path):
    assert cli._codex_gateway(gateway_args(), Settings()) is None
    with pytest.raises(ConfigError, match="both --codex-base-url and --codex-model"):
        cli._codex_gateway(gateway_args(codex_base_url="https://gw.example.test/v1"), Settings())
    with pytest.raises(ConfigError, match="both"):
        cli._codex_gateway(gateway_args(codex_api_key_file=str(key_file(tmp_path, DUMMY_KEY))), Settings())
    saved = Settings(codex_base_url="https://gw.example.test/v1", codex_model="m1")
    assert cli._codex_gateway(gateway_args(), saved) == CodexGateway("https://gw.example.test/v1", "m1", None)
    flagged = cli._codex_gateway(gateway_args(codex_model="m2", codex_api_key_file=str(key_file(tmp_path, DUMMY_KEY))), saved)
    assert (flagged.model, flagged.api_key) == ("m2", DUMMY_KEY)


# -- the pinned Codex CLI accepts the generated arguments --------------------------------

def codex_binary() -> str | None:
    candidate = os.environ.get("PAGENT_CODEX_BIN") or str(Path(__file__).resolve().parents[1] / ".runtime" / "bin" / "codex")
    return candidate if os.path.isfile(candidate) and os.access(candidate, os.X_OK) else shutil.which("codex")


@pytest.mark.skipif(codex_binary() is None, reason="codex binary not available")
def test_codex_sends_requests_to_the_gateway_with_the_key_from_the_environment(tmp_path):
    seen: list[tuple[str, str, str]] = []

    class Gateway(http.server.BaseHTTPRequestHandler):
        def _reply(self):
            seen.append((self.command, self.path, self.headers.get("Authorization", "")))
            body = b'{"error": {"message": "test gateway rejects every request", "type": "invalid_request_error"}}'
            self.send_response(400)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = _reply

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Gateway)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        gateway = CodexGateway(f"http://127.0.0.1:{server.server_port}/v1", "gateway-model-1")
        config = codex_gateway_config(gateway, "unused")
        home = tmp_path / "codex-home"
        home.mkdir()
        env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "CODEX_HOME": str(home), "OPENAI_API_KEY": DUMMY_KEY}
        retries = ["-c", "model_providers.pagent_gateway.request_max_retries=0",
                   "-c", "model_providers.pagent_gateway.stream_max_retries=0"]
        proc = subprocess.run([codex_binary(), "exec", "--skip-git-repo-check", "-m", config["model"],
                               *config["extraArgs"], *retries, "Respond with hello"],
                              cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120)
    finally:
        server.shutdown()
    assert proc.returncode != 0  # the test gateway rejects the request
    posts = [s for s in seen if s[0] == "POST"]
    assert posts, proc.stderr[-2000:]
    assert all(path == "/v1/responses" and auth == f"Bearer {DUMMY_KEY}" for _, path, auth in posts)
