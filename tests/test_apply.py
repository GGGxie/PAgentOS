"""`pagentos apply` against an in-memory Paperclip: convergence, idempotency, drift, the model gateway and guards.
The repository's own paperclip/ declaration is used, so a broken declaration fails here too."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

from pagentos.apply import Machine, apply
from pagentos.config import ConfigError
from pagentos.paperclip import PaperclipClient
from pagentos.spec import DesiredState, GatewaySpec, load_desired

from conftest import git
from paperclip_fake import DEFAULT_INSTRUCTIONS, FakePaperclip

ROOT = Path(__file__).resolve().parents[1]
GATEWAY = GatewaySpec(baseUrl="https://gateway.example.test/v1", model="test-model")


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    data = tmp_path / "data"
    repo = data / "repos" / "sample-app"
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    git(repo, "-c", "commit.gpgsign=false", "commit", "-q", "--allow-empty", "-m", "init")
    return data.resolve()


@pytest.fixture
def fake() -> FakePaperclip:
    return FakePaperclip()


@pytest.fixture
def state(data_dir: Path) -> DesiredState:
    return load_desired(ROOT, data_dir)


def run(fake: FakePaperclip, state: DesiredState, data_dir: Path, *, isolation: str = "sandbox", **kwargs):
    machine = Machine(data_dir=data_dir, codex_bin=str(data_dir / "bin" / "codex"), isolation=isolation)
    with PaperclipClient("http://pc.test", transport=fake.transport(), backoff=0) as board:
        return apply(board, state, machine, **kwargs)


def test_first_apply_creates_everything_and_a_second_apply_writes_nothing(fake, state, data_dir):
    result = run(fake, state, data_dir)

    assert fake.experimental == {"enableIsolatedWorkspaces": True, "enablePublicMcp": True}
    assert [c["name"] for c in fake.companies] == ["Personal Agent OS"]
    qa, codex = fake.agent_named("QA Reviewer"), fake.agent_named("Codex Engineer")
    for agent, slug in ((qa, "qa-reviewer"), (codex, "codex-engineer")):
        assert agent["adapterType"] == "codex_local" and agent["runner"] == "legacy"
        config = agent["adapterConfig"]
        assert config["command"] == str(data_dir / "bin" / "codex")
        assert config["engine"] == "cli" and config["dangerouslyBypassApprovalsAndSandbox"] is False
        # Paperclip's harness probe runs outside any git repository; Codex refuses that without the flag
        assert config["extraArgs"] == ["--skip-git-repo-check"]
        assert agent["runtimeConfig"]["heartbeat"] == {"enabled": False, "wakeOnDemand": True, "maxConcurrentRuns": 1}
        assert agent["metadata"]["pagentosSlug"] == slug
    codex_instructions = fake.instructions[codex["id"]]
    assert f'"agentId": "{qa["id"]}"' in codex_instructions and "{{" not in codex_instructions
    assert fake.instructions[qa["id"]].startswith("# QA Reviewer")
    (project,) = fake.projects.values()
    assert project["name"] == "sample-app"
    assert project["executionWorkspacePolicy"]["workspaceStrategy"]["worktreeParentDir"] == str(data_dir / "worktrees")
    assert fake.workspaces[project["id"]][0]["cwd"] == str(data_dir / "repos" / "sample-app")
    assert result.agents == {"qa-reviewer": qa["id"], "codex-engineer": codex["id"]}
    assert result.drift == [] and result.changes

    fake.writes.clear()
    again = run(fake, state, data_dir, company_id=result.company_id)
    assert again.changes == [] and fake.writes == []


def test_instructions_changed_in_paperclip_are_overwritten_and_reported(fake, state, data_dir):
    run(fake, state, data_dir)
    codex = fake.agent_named("Codex Engineer")
    wanted = fake.instructions[codex["id"]]
    fake.edit_instructions(codex["id"], "edited in the UI\n")

    result = run(fake, state, data_dir)
    assert fake.instructions[codex["id"]] == wanted
    assert result.drift == [{"agent": "Codex Engineer", "file": "AGENTS.md",
                             "message": "changed in Paperclip since the last apply; overwritten with the repository version"}]


def test_instructions_changed_in_the_repository_are_written_without_drift(fake, state, data_dir):
    run(fake, state, data_dir)
    agents = [dataclasses.replace(a, instructions=a.instructions + "\nOne more rule.\n") if a.slug == "qa-reviewer" else a
              for a in state.agents]
    result = run(fake, dataclasses.replace(state, agents=agents), data_dir)
    assert result.drift == []
    assert result.changes == ["wrote AGENTS.md of QA Reviewer"]
    assert fake.instructions[fake.agent_named("QA Reviewer")["id"]].endswith("One more rule.\n")


def test_a_new_agent_starts_from_paperclips_default_instructions_without_drift(fake, state, data_dir):
    result = run(fake, state, data_dir)
    assert DEFAULT_INSTRUCTIONS not in fake.instructions.values()
    assert result.drift == []


def test_the_gateway_key_becomes_a_secret_and_the_adapter_converges(fake, state, data_dir):
    with_gateway = dataclasses.replace(state, gateway=GATEWAY)
    with pytest.raises(ConfigError, match="no secret pagentos-codex-gateway-key yet"):
        run(fake, with_gateway, data_dir)

    result = run(fake, with_gateway, data_dir, gateway_key="sk-test")
    (secret,) = fake.secrets.values()
    assert secret["name"] == "pagentos-codex-gateway-key" and secret["value"] == "sk-test"
    assert "stored the gateway key as Paperclip secret pagentos-codex-gateway-key" in result.changes
    for name in ("Codex Engineer", "QA Reviewer"):
        config = fake.agent_named(name)["adapterConfig"]
        assert config["model"] == "test-model"
        assert 'model_providers.pagentos_gateway.base_url="https://gateway.example.test/v1"' in config["extraArgs"]
        assert config["extraArgs"].count("--skip-git-repo-check") == 1
        assert config["env"]["OPENAI_API_KEY"]["secretId"] == secret["id"]
        assert "CODEX_HOME" in config["env"]  # added by Paperclip, not by apply

    fake.writes.clear()
    assert run(fake, with_gateway, data_dir).changes == [] and fake.writes == []

    rotated = run(fake, with_gateway, data_dir, gateway_key="sk-new")
    assert rotated.changes == ["rotated Paperclip secret pagentos-codex-gateway-key"] and secret["value"] == "sk-new"

    run(fake, state, data_dir)  # gateway removed from pagentos.yaml
    config = fake.agent_named("Codex Engineer")["adapterConfig"]
    assert not {"model", "env"} & config.keys() and config["extraArgs"] == ["--skip-git-repo-check"]
    assert config["instructionsBundleMode"] == "managed"


def test_a_gateway_key_without_a_gateway_is_refused(fake, state, data_dir):
    with pytest.raises(ConfigError, match="needs codexGateway"):
        run(fake, state, data_dir, gateway_key="sk-test")


def test_container_isolation_runs_the_codex_agents_without_their_sandbox(fake, state, data_dir):
    run(fake, state, data_dir, isolation="container")
    assert fake.agent_named("Codex Engineer")["adapterConfig"]["dangerouslyBypassApprovalsAndSandbox"] is True
    run(fake, state, data_dir)
    assert fake.agent_named("Codex Engineer")["adapterConfig"]["dangerouslyBypassApprovalsAndSandbox"] is False


def test_a_failed_harness_check_is_retried_once_per_apply(fake, state, data_dir):
    run(fake, state, data_dir)
    codex = fake.agent_named("Codex Engineer")
    codex.update(status="paused", lifecycleState="verifying", lifecycleError="Execution configuration check failed.")
    fake.harness_checks.clear()
    result = run(fake, state, data_dir)
    assert fake.harness_checks == [codex["id"]]
    assert result.changes == ["retried harness check of Codex Engineer (was: Execution configuration check failed.)"]


def test_the_saved_company_must_exist_before_anything_is_written(fake, state, data_dir):
    with pytest.raises(ConfigError, match="company co-gone from the saved configuration does not exist at http://pc.test"):
        run(fake, state, data_dir, company_id="co-gone")
    assert fake.writes == []


def test_a_missing_repository_stops_apply_before_any_write(fake, state, data_dir, tmp_path):
    missing = state.projects[0].model_copy(update={"repo": str(tmp_path / "nowhere")})
    with pytest.raises(ConfigError, match="is not a git repository"):
        run(fake, dataclasses.replace(state, projects=[missing]), data_dir)
    assert fake.writes == []


def test_a_project_bound_to_another_existing_repository_is_not_rebound(fake, state, data_dir, tmp_path):
    run(fake, state, data_dir)
    (project,) = fake.projects.values()
    other = tmp_path / "other-checkout"
    other.mkdir()
    fake.workspaces[project["id"]][0]["cwd"] = str(other)
    with pytest.raises(ConfigError, match=f"bound to {other}"):
        run(fake, state, data_dir)


def test_after_a_migration_a_project_bound_to_a_missing_path_is_rebound(fake, state, data_dir):
    run(fake, state, data_dir)
    (project,) = fake.projects.values()
    fake.workspaces[project["id"]][0]["cwd"] = "/home/old-user/pagentos-data/repos/sample-app"
    result = run(fake, state, data_dir)
    assert fake.workspaces[project["id"]][0]["cwd"] == str(data_dir / "repos" / "sample-app")
    assert result.changes == [f"rebound project sample-app from /home/old-user/pagentos-data/repos/sample-app to "
                              f"{data_dir / 'repos' / 'sample-app'} (the old path does not exist here)"]


def test_instructions_reported_as_external_are_switched_back_to_managed(fake, state, data_dir):
    run(fake, state, data_dir)
    qa = fake.agent_named("QA Reviewer")
    qa["adapterConfig"]["instructionsBundleMode"] = "external"  # what a moved instance directory looks like
    result = run(fake, state, data_dir)
    assert qa["adapterConfig"]["instructionsBundleMode"] == "managed"
    assert result.changes == ["switched the instructions of QA Reviewer back to managed mode (were external)"]


def test_agent_ids_survive_a_rename_in_paperclip(fake, state, data_dir):
    run(fake, state, data_dir)
    codex = fake.agent_named("Codex Engineer")
    codex["name"] = "Renamed in the UI"
    result = run(fake, state, data_dir)
    assert result.agents["codex-engineer"] == codex["id"] and codex["name"] == "Codex Engineer"
    assert len(fake.agents) == 2
