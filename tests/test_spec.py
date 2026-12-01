"""The declaration in paperclip/ and the private pagentos.yaml: what is accepted and what is refused."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from pagentos.config import ConfigError
from pagentos.spec import load_desired, render_instructions

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """A copy of the repository's paperclip/ declaration that a test may edit."""
    copy = tmp_path / "checkout"
    shutil.copytree(ROOT / "paperclip", copy / "paperclip")
    return copy


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    data = tmp_path / "data"
    data.mkdir()
    return data


def test_the_repository_declaration_loads(data_dir):
    state = load_desired(ROOT, data_dir)
    assert [a.slug for a in state.agents] == ["qa-reviewer", "codex-engineer"]
    assert {a.file.adapterType for a in state.agents} == {"codex_local"}
    assert {a.file.runner for a in state.agents} == {"legacy"}
    assert all(a.file.adapterConfig["dangerouslyBypassApprovalsAndSandbox"] is False for a in state.agents)
    assert [p.name for p in state.projects] == ["sample-app"]
    assert state.experimental == {"enableIsolatedWorkspaces": True, "enablePublicMcp": True}
    assert state.gateway is None


def test_private_projects_and_the_gateway_come_from_the_data_directory(data_dir):
    (data_dir / "pagentos.yaml").write_text(
        "codexGateway:\n  baseUrl: https://gw.example.test/v1\n  model: m-1\n"
        "projects:\n  - name: my-service\n    repo: repos/my-service\n")
    state = load_desired(ROOT, data_dir)
    assert [p.name for p in state.projects] == ["sample-app", "my-service"]
    assert state.gateway and state.gateway.baseUrl == "https://gw.example.test/v1" and state.gateway.model == "m-1"


def test_the_example_private_file_is_valid(data_dir):
    shutil.copy(ROOT / "paperclip" / "pagentos.example.yaml", data_dir / "pagentos.yaml")
    assert load_desired(ROOT, data_dir).gateway is not None


@pytest.mark.parametrize("content, message", [
    ("projects:\n  - name: sample-app\n    repo: repos/x\n", "declared twice"),
    ("codexGateway:\n  baseUrl: http://gw.example.test/v1\n  model: m\n", "must use https"),
    ("codexGateway:\n  baseUrl: https://gw.example.test/v1\n  model: m\n  apiKey: sk\n", "apiKey: Extra inputs are not permitted"),
])
def test_invalid_private_files_are_refused(data_dir, content, message):
    (data_dir / "pagentos.yaml").write_text(content)
    with pytest.raises(ConfigError, match=message):
        load_desired(ROOT, data_dir)


def test_machine_specific_adapter_keys_are_refused(root, data_dir):
    agent = root / "paperclip" / "agents" / "codex-engineer" / "agent.yaml"
    agent.write_text(agent.read_text().replace("  engine: cli\n", "  engine: cli\n  command: /usr/local/bin/codex\n"))
    with pytest.raises(ConfigError, match="command are written by apply for this machine"):
        load_desired(root, data_dir)


def test_instructions_may_only_refer_to_declared_agents(root, data_dir):
    instructions = root / "paperclip" / "agents" / "codex-engineer" / "AGENTS.md"
    instructions.write_text(instructions.read_text() + "\nAsk {{agent_id:ghost}}.\n")
    with pytest.raises(ConfigError, match="refers to unknown agents: ghost"):
        load_desired(root, data_dir)


def test_experimental_settings_can_only_be_enabled(root, data_dir):
    company = root / "paperclip" / "company.yaml"
    company.write_text(company.read_text().replace("enablePublicMcp: true", "enablePublicMcp: false"))
    with pytest.raises(ConfigError, match="experimental.enablePublicMcp"):
        load_desired(root, data_dir)


def test_render_instructions_fills_agent_ids():
    assert render_instructions('"agentId": "{{agent_id:qa-reviewer}}" {{ agent_id:qa-reviewer }}', {"qa-reviewer": "a1"}) \
        == '"agentId": "a1" a1'
