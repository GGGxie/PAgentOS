"""Paperclip sources: selection, isolation, import, and the guards around them.

Every test runs with PAGENTOS_HOME in a temporary directory and the pagent
environment variables removed, so nothing here reads the real `.runtime/` or
contacts a real Paperclip.
"""

from __future__ import annotations

import json
import stat
from pathlib import Path

import httpx
import pytest

from pagent import cli
from pagent.bootstrap import bootstrap
from pagent.config import ConfigError, Settings, list_sources, parse_env_file, resolve_source, write_env_file
from pagent.paperclip import PaperclipClient
from pagent.projects import summarize_project


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("PAGENTOS_HOME", str(tmp_path))
    for key in ("PAGENT_SOURCE", "PAGENT_ENV_FILE", *Settings._KEYS):
        monkeypatch.delenv(key, raising=False)
    return tmp_path.resolve()


def source_file(home: Path, name: str) -> Path:
    return home / ".runtime" / ("pagent.env" if name == "default" else f"sources/{name}.env")


def write(home: Path, name: str, **values: str) -> Path:
    path = source_file(home, name)
    write_env_file(path, values)
    return path


def run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, dict]:
    code = cli.main(list(argv))
    return code, json.loads(capsys.readouterr().out)


# -- selection --------------------------------------------------------------

def test_default_source_is_pagent_env_and_keeps_environment_overrides(home):
    write(home, "default", PAPERCLIP_API_URL="http://127.0.0.1:3100", PAGENT_API_KEY="file-key")
    s = Settings.load(environ={"PAPERCLIP_API_URL": "http://127.0.0.1:3102"})
    assert (s.source, s.env_file) == ("default", source_file(home, "default"))
    assert (s.api_url, s.api_key) == ("http://127.0.0.1:3102", "file-key")


def test_selection_order_is_flag_then_pagent_source_then_default(home):
    write(home, "default", PAPERCLIP_API_URL="http://default")
    write(home, "zt", PAPERCLIP_API_URL="http://zt")
    write(home, "second", PAPERCLIP_API_URL="http://second")
    assert Settings.load(environ={}).api_url == "http://default"
    assert Settings.load(environ={"PAGENT_SOURCE": "zt"}).api_url == "http://zt"
    assert Settings.load("second", environ={"PAGENT_SOURCE": "zt"}).api_url == "http://second"
    assert Settings.load("default", environ={"PAGENT_SOURCE": "zt"}).api_url == "http://default"


def test_pagent_env_file_relocates_only_the_default_source(home):
    elsewhere = home / "elsewhere.env"
    write_env_file(elsewhere, {"PAPERCLIP_API_URL": "http://elsewhere"})
    write(home, "zt", PAPERCLIP_API_URL="http://zt")
    env = {"PAGENT_ENV_FILE": str(elsewhere)}
    assert Settings.load(environ=env).api_url == "http://elsewhere"
    assert Settings.load("zt", environ=env).api_url == "http://zt"


def test_settings_repr_does_not_contain_keys():
    text = repr(Settings(api_key="agent-secret", board_api_key="board-secret", company_id="co"))
    assert "agent-secret" not in text and "board-secret" not in text and "co" in text


def test_named_source_reads_only_its_own_file(home):
    write(home, "zt", PAPERCLIP_API_URL="http://zt", PAGENT_API_KEY="zt-key", PAGENT_COMPANY_ID="zt-co")
    env = {"PAGENT_SOURCE": "zt", "PAPERCLIP_API_URL": "http://127.0.0.1:3100",
           "PAGENT_API_KEY": "local-key", "PAGENT_COMPANY_ID": "local-co"}
    s = Settings.load(environ=env)
    assert (s.source, s.api_url, s.api_key, s.company_id) == ("zt", "http://zt", "zt-key", "zt-co")


def test_unknown_source_is_an_error_and_never_falls_back(home):
    write(home, "default", PAPERCLIP_API_URL="http://default", PAGENT_API_KEY="k")
    write(home, "zt", PAPERCLIP_API_URL="http://zt")
    with pytest.raises(ConfigError, match=r"unknown Paperclip source 'nope'.*known sources: default, zt"):
        Settings.load("nope")
    with pytest.raises(ConfigError, match="unknown Paperclip source 'nope'"):
        Settings.load(environ={"PAGENT_SOURCE": "nope"})


@pytest.mark.parametrize("name", ["Zhongtai", "../x", "a/b", "-x", "a_b", "x" * 41, " "])
def test_invalid_source_names_are_rejected(name):
    with pytest.raises(ConfigError, match="invalid source name"):
        resolve_source(name)


def test_list_sources_puts_default_first_and_skips_other_files(home):
    write(home, "zt", PAPERCLIP_API_URL="http://zt")
    write(home, "a-b", PAPERCLIP_API_URL="http://ab")
    sources = home / ".runtime" / "sources"
    for stray in ("Bad.env", "default.env", "zt.tmp", "notes.txt"):
        (sources / stray).write_text("")
    assert [s.name for s in list_sources()] == ["default", "a-b", "zt"]


def test_named_sources_default_to_their_own_repository_and_worktrees(home):
    assert resolve_source().default_repo_path() == home / ".runtime" / "repos" / "sample-app"
    assert resolve_source().default_worktree_root() == home / ".runtime" / "worktrees"
    assert resolve_source("zt").default_repo_path() == home / ".runtime" / "repos" / "sample-app-zt"
    assert resolve_source("zt").default_worktree_root() == home / ".runtime" / "worktrees-zt"


def test_source_flag_is_accepted_before_or_after_the_command():
    parser = cli.build_parser()
    assert parser.parse_args(["--source", "zt", "list"]).source == "zt"
    assert parser.parse_args(["list", "--source", "zt"]).source == "zt"
    assert parser.parse_args(["delegate", "--source", "zt", "--title", "t", "--criterion", "c", "--check", "true"]).source == "zt"
    assert not hasattr(parser.parse_args(["list"]), "source")


def test_command_on_unknown_source_fails_before_contacting_paperclip(home, capsys, monkeypatch):
    write(home, "default", PAPERCLIP_API_URL="http://default", PAGENT_API_KEY="k", PAGENT_COMPANY_ID="co")

    def no_network(*args, **kwargs):
        raise AssertionError("must not contact Paperclip")

    monkeypatch.setattr(cli, "PaperclipClient", no_network)
    for argv in (["--source", "nope", "list"], ["list", "--source", "nope"], ["--source", "nope", "bootstrap"]):
        code, out = run(capsys, *argv)
        assert code == 1 and not out["ok"]
        assert "unknown Paperclip source 'nope'" in out["error"]["message"]


# -- source add / list ----------------------------------------------------------

@pytest.fixture
def no_probe(monkeypatch):
    monkeypatch.setattr(cli, "probe_source", lambda source, settings: {"name": source.name, "api_url": settings.api_url})


def test_source_add_imports_only_pagent_keys_with_mode_600(home, capsys, no_probe):
    seed = home / "zhongtai.env"
    write_env_file(seed, {"PAPERCLIP_API_URL": "http://127.0.0.1:3101", "PAGENT_API_KEY": "zt-key", "PAGENT_COMPANY_ID": "zt-co",
                          "PAGENT_REPO_PATH": "/home/u/sample-app", "UNRELATED_TOKEN": "x"})
    code, out = run(capsys, "source", "add", "zhongtai", "--url", "http://127.0.0.1:13101/", "--from", str(seed))
    assert code == 0 and out["ok"]
    assert out["imported"] == ["PAGENT_API_KEY", "PAGENT_COMPANY_ID", "PAGENT_REPO_PATH"]
    assert out["ignored"] == ["UNRELATED_TOKEN"]
    assert out["api_url_in_file"] == "http://127.0.0.1:3101"
    target = source_file(home, "zhongtai")
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert parse_env_file(target) == {"PAPERCLIP_API_URL": "http://127.0.0.1:13101", "PAGENT_API_KEY": "zt-key",
                                      "PAGENT_COMPANY_ID": "zt-co", "PAGENT_REPO_PATH": "/home/u/sample-app"}
    s = Settings.load("zhongtai")
    assert (s.api_url, s.api_key, s.company_id) == ("http://127.0.0.1:13101", "zt-key", "zt-co")


def test_source_add_does_not_replace_an_existing_source_without_force(home, capsys, no_probe):
    assert run(capsys, "source", "add", "zt", "--url", "http://a")[0] == 0
    code, out = run(capsys, "source", "add", "zt", "--url", "http://b")
    assert code == 1 and "already exists" in out["error"]["message"]
    assert parse_env_file(source_file(home, "zt"))["PAPERCLIP_API_URL"] == "http://a"
    assert run(capsys, "source", "add", "zt", "--url", "http://b", "--force")[0] == 0
    assert parse_env_file(source_file(home, "zt"))["PAPERCLIP_API_URL"] == "http://b"


@pytest.mark.parametrize("argv, message", [
    (["default", "--url", "http://a"], "cannot be imported"),
    (["Zt", "--url", "http://a"], "invalid source name"),
    (["zt", "--url", "127.0.0.1:3101"], "invalid Paperclip URL"),
    (["zt", "--url", "http://a", "--from", "/nonexistent/pagent.env"], "file not found"),
])
def test_source_add_rejects_bad_input_without_writing(home, capsys, no_probe, argv, message):
    code, out = run(capsys, "source", "add", *argv)
    assert code == 1 and message in out["error"]["message"]
    assert not (home / ".runtime" / "sources").exists()


def test_source_list_marks_the_selected_source(home, capsys, no_probe, monkeypatch):
    write(home, "zt", PAPERCLIP_API_URL="http://zt")
    code, out = run(capsys, "--source", "zt", "source", "list")
    assert code == 0 and out["current"] == "zt"
    assert [(r["name"], r["current"]) for r in out["sources"]] == [("default", False), ("zt", True)]
    monkeypatch.setenv("PAGENT_SOURCE", "nope")
    code, out = run(capsys, "source", "list")
    assert code == 0 and "'nope' does not exist" in out["warning"]


# -- probing -----------------------------------------------------------------

def paperclip(health: dict | str, company_key: str = "k"):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path, request.headers.get("authorization")))
        if request.url.path == "/api/health":
            return httpx.Response(200, json=health) if isinstance(health, dict) else httpx.Response(200, text=health)
        if request.url.path == "/api/companies/co1":
            if request.headers.get("authorization") != f"Bearer {company_key}":
                return httpx.Response(401, json={"error": "Unauthorized"})
            return httpx.Response(200, json={"id": "co1", "name": "Personal Agent OS", "issuePrefix": "PER"})
        return httpx.Response(404, json={"error": "no route"})

    return httpx.MockTransport(handler), calls


def probe(transport, **settings):
    return cli.probe_source(resolve_source("zt"), Settings(api_url="http://pc.test", **settings), transport=transport)


def test_probe_reports_reachability_mode_version_and_company():
    transport, _ = paperclip({"status": "ok", "version": "2026.1117.0", "deploymentMode": "local_trusted"})
    row = probe(transport, api_key="k", company_id="co1")
    assert row["reachable"] and row["version"] == "2026.1117.0" and row["deployment_mode"] == "local_trusted"
    assert row["auth"] == "ok"
    assert row["company"] == {"id": "co1", "name": "Personal Agent OS", "issue_prefix": "PER"}


def test_probe_reports_a_rejected_key_and_missing_version():
    transport, _ = paperclip({"status": "ok", "deploymentMode": "authenticated"})
    row = probe(transport, api_key="local-key", company_id="co1")
    assert row["reachable"] and row["deployment_mode"] == "authenticated" and row["version"] == "unavailable"
    assert row["auth"] == "rejected (HTTP 401)"
    assert row["company"] == {"id": "co1", "name": "unavailable"}


def test_probe_without_key_sends_no_credentials():
    transport, calls = paperclip({"status": "ok", "deploymentMode": "local_trusted"})
    row = probe(transport)
    assert row["auth"] == "missing" and row["company"] == "unavailable"
    assert calls == [("GET", "/api/health", None)]


@pytest.mark.parametrize("answer, message", [
    (httpx.ConnectError("refused"), "unreachable"),
    ("<html>not paperclip</html>", "did not answer like Paperclip"),
])
def test_probe_reports_an_unreachable_or_foreign_server(answer, message):
    if isinstance(answer, Exception):
        def handler(request):
            raise answer
        transport = httpx.MockTransport(handler)
    else:
        transport, _ = paperclip(answer)
    row = probe(transport, api_key="k", company_id="co1")
    assert not row["reachable"] and message in row["error"]
    assert row["auth"] == "unavailable"


# -- bootstrap guards ------------------------------------------------------------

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
    with pytest.raises(ConfigError, match="company co-local recorded for source default does not exist at http://pc.test"):
        bootstrap(board, root=home, repo_path=home, codex_bin="/bin/true", worktree_root=home,
                  existing=Settings(company_id="co-local", api_key="saved-key"),
                  key_checker=lambda key: pytest.fail("saved key must not be sent"))
    assert calls == [("GET", "/api/health"), ("GET", "/api/companies")]


def test_board_credentials_follow_the_deployment_mode():
    zt = resolve_source("zt")
    s = Settings(api_url="http://pc.test", source="zt")
    never = lambda key: pytest.fail("no key check in local_trusted mode")  # noqa: E731
    assert cli._board_key("local_trusted", s, zt, never) is None
    assert cli._board_key(None, s, zt, never) is None
    with pytest.raises(ConfigError, match=r"authenticated mode: bootstrap needs a board API key.*sources/zt\.env"):
        cli._board_key("authenticated", s, zt, lambda key: True)
    s.board_api_key = "bk"
    with pytest.raises(ConfigError, match="was rejected"):
        cli._board_key("authenticated", s, zt, lambda key: False)
    assert cli._board_key("authenticated", s, zt, lambda key: key == "bk") == "bk"


def test_projects_report_whether_the_repository_is_on_this_machine(home):
    row = lambda cwd: {"id": "p", "name": "n", "primaryWorkspace": {"cwd": cwd} if cwd else None}  # noqa: E731
    assert summarize_project(row(str(home)), "p")["repo_local"] is True
    assert summarize_project(row("/nonexistent/zhongtai/sample-app"), "p")["repo_local"] is False
    assert summarize_project(row(None), "p")["repo_local"] is False
