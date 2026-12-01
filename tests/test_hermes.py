"""Connecting Hermes: hermes/config.yaml is merged into a temporary Hermes profile, never into ~/.hermes."""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

import httpx
import pytest
import yaml

from pagentos import cli
from pagentos.config import ConfigError
from pagentos.hermes import configure_hermes, discover_mcp_url
from pagentos.paperclip import PaperclipClient

ROOT = Path(__file__).resolve().parents[1]
MCP_URL = "http://localhost:3100/mcp/paperclip"
EXISTING = {
    "model": {"default": "some-model"},
    "skills": {"external_dirs": ["/opt/team-skills"], "creation_nudge_interval": 15},
    "mcp_servers": {"github": {"command": "npx", "args": ["-y", "server-github"]},
                    "paperclip": {"url": "http://old.example/mcp", "auth": "header"}},
}


@pytest.fixture
def hermes_home(tmp_path: Path) -> Path:
    home = tmp_path / "hermes-home"
    home.mkdir()
    config = home / "config.yaml"
    config.write_text(yaml.safe_dump(EXISTING, sort_keys=False))
    config.chmod(0o600)
    return home


def load(home: Path) -> dict:
    return yaml.safe_load((home / "config.yaml").read_text())


def test_the_snippet_is_merged_and_everything_else_is_kept(hermes_home):
    result = configure_hermes(ROOT, hermes_home, MCP_URL, now=datetime(2026, 12, 1, 8, 0, 0))
    config = load(hermes_home)

    assert config["model"] == EXISTING["model"]
    assert config["mcp_servers"]["github"] == EXISTING["mcp_servers"]["github"]
    paperclip = config["mcp_servers"]["paperclip"]
    assert paperclip["url"] == MCP_URL and paperclip["auth"] == "oauth"
    assert paperclip["oauth"] == {"flow": "device", "scope": "paperclip:read paperclip:write offline_access"}
    assert "paperclip_update_agent_instructions" in paperclip["tools"]["exclude"]
    assert config["skills"]["external_dirs"] == ["/opt/team-skills", f"{ROOT}/hermes/skills"]
    assert config["skills"]["creation_nudge_interval"] == 15
    assert (ROOT / "hermes" / "skills" / "paperclip-work" / "SKILL.md").is_file()

    backup = hermes_home / "config.yaml.bak-20261201080000"
    assert result["changed"] is True and result["backup"] == str(backup)
    assert yaml.safe_load(backup.read_text()) == EXISTING
    assert (hermes_home / "config.yaml").stat().st_mode & 0o777 == 0o600


COMMENTED = """\
# Hermes configuration: comments like these must survive the merge
model:
  default: "some-model"   # the company gateway
mcp_servers:
  github:
    command: npx
    args: ["-y", "server-github"]
# skills
skills:
  creation_nudge_interval: 15
"""


def test_comments_order_and_quoting_of_the_rest_are_kept(tmp_path):
    home = tmp_path / "hermes-home"
    home.mkdir()
    (home / "config.yaml").write_text(COMMENTED)
    configure_hermes(ROOT, home, MCP_URL)
    text = (home / "config.yaml").read_text()
    for line in ("# Hermes configuration: comments like these must survive the merge",
                 'default: "some-model"   # the company gateway', 'args: ["-y", "server-github"]', "# skills"):
        assert line in text
    assert text.index("model:") < text.index("mcp_servers:") < text.index("skills:")
    config = yaml.safe_load(text)
    assert config["mcp_servers"]["paperclip"]["oauth"]["flow"] == "device"
    assert config["skills"] == {"creation_nudge_interval": 15, "external_dirs": [f"{ROOT}/hermes/skills"]}


def test_a_second_run_changes_nothing(hermes_home):
    configure_hermes(ROOT, hermes_home, MCP_URL, now=datetime(2026, 12, 1, 8, 0, 0))
    before = (hermes_home / "config.yaml").read_text()
    result = configure_hermes(ROOT, hermes_home, MCP_URL, now=datetime(2026, 12, 1, 9, 0, 0))
    assert result["changed"] is False and "backup" not in result
    assert (hermes_home / "config.yaml").read_text() == before
    assert sorted(p.name for p in hermes_home.iterdir()) == ["config.yaml", "config.yaml.bak-20261201080000"]


def test_a_dry_run_writes_nothing(hermes_home):
    before = (hermes_home / "config.yaml").read_text()
    result = configure_hermes(ROOT, hermes_home, MCP_URL, dry_run=True)
    assert result["changed"] is True and result["dry_run"] is True
    assert (hermes_home / "config.yaml").read_text() == before
    assert [p.name for p in hermes_home.iterdir()] == ["config.yaml"]


def test_a_profile_without_config_gets_a_private_one(tmp_path):
    home = tmp_path / "new-home"
    home.mkdir()
    configure_hermes(ROOT, home, MCP_URL)
    assert load(home)["mcp_servers"]["paperclip"]["url"] == MCP_URL
    assert (home / "config.yaml").stat().st_mode & 0o777 == 0o600


def test_hermes_must_be_installed_first(tmp_path):
    with pytest.raises(ConfigError, match="install Hermes first"):
        configure_hermes(ROOT, tmp_path / "missing", MCP_URL)


def test_the_old_pagent_delegate_link_is_removed_but_other_links_stay(hermes_home, tmp_path):
    skills = hermes_home / "skills" / "pagentos"
    skills.mkdir(parents=True)
    (skills / "pagent-delegate").symlink_to(ROOT / "integrations" / "hermes" / "skills" / "pagent-delegate")
    other = hermes_home / "skills" / "mine"
    other.mkdir()
    (other / "tool").symlink_to(tmp_path)

    result = configure_hermes(ROOT, hermes_home, MCP_URL)
    assert result["removed_old_skill_link"] == str(skills / "pagent-delegate")
    assert not skills.exists() and (other / "tool").is_symlink()


def test_the_mcp_address_is_the_resource_paperclip_announces():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/.well-known/oauth-protected-resource/mcp/paperclip"
        return httpx.Response(200, json={"resource": MCP_URL, "scopes_supported": ["paperclip:read"]})

    client = PaperclipClient("http://127.0.0.1:3100", transport=httpx.MockTransport(handler), backoff=0)
    assert discover_mcp_url(client) == MCP_URL


def test_a_paperclip_without_assistant_connections_is_explained():
    client = PaperclipClient("http://127.0.0.1:3100", transport=httpx.MockTransport(
        lambda r: httpx.Response(404, json={"error": "not found"})), backoff=0)
    with pytest.raises(ConfigError, match="needs the authenticated deployment with PAPERCLIP_PUBLIC_URL"):
        discover_mcp_url(client)


def test_the_command_prints_the_login_steps_for_a_named_profile(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("PAGENTOS_ENV_FILE", str(tmp_path / "pagentos.env"))
    profile = tmp_path / ".hermes" / "profiles" / "work"
    profile.mkdir(parents=True)
    assert cli.main(["hermes-config", "--hermes-home", str(profile), "--mcp-url", MCP_URL]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["changed"] is True
    assert out["next_steps"][0].startswith("hermes -p work mcp login paperclip --flow device")
    assert os.environ.get("HERMES_HOME") != str(profile)
