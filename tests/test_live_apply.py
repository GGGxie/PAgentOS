"""`pagentos apply` against a live Paperclip.

    PAGENTOS_IT=1 PAGENTOS_IT_URL=http://127.0.0.1:3197 uv run pytest -q -m integration

Use a disposable instance in local_trusted mode (docs/deployment.md, "测试用的临时实例"), or a disposable
authenticated one with PAGENTOS_IT_BOARD_KEY set to an instance admin's board key (on the Linux dev machine,
scripts/it-instance.py starts one in Docker and prints the variables and pytest's --basetemp): every run creates a
company named pagentos-it-<time> with the repository's agents and a project bound to a fresh repository in a
temporary data directory. Proves the API behaviors apply relies on: the agents keep their runner, sandbox
setting and managed instructions; a second apply writes nothing; an instruction edit in Paperclip is
reported and overwritten.
"""

from __future__ import annotations

import dataclasses
import os
from datetime import datetime, timezone
from pathlib import Path

import pytest

from pagentos.apply import Machine, apply
from pagentos.paperclip import PaperclipClient, items
from pagentos.spec import CompanySpec, load_desired

from conftest import git

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(os.environ.get("PAGENTOS_IT") != "1", reason="set PAGENTOS_IT=1 and PAGENTOS_IT_URL to a disposable Paperclip"),
]

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def live(tmp_path_factory):
    url = os.environ.get("PAGENTOS_IT_URL", "http://127.0.0.1:3197")
    tag = "pagentos-it-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    data = tmp_path_factory.mktemp("data").resolve()
    repo = data / "repos" / "sample-app"
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    git(repo, "-c", "commit.gpgsign=false", "commit", "-q", "--allow-empty", "-m", "init")
    # The test agents get no model access, so their harness check fails anyway: a stand-in for codex is enough.
    codex = data / "bin" / "codex"
    codex.parent.mkdir()
    codex.write_text("#!/bin/sh\necho 'codex-cli 0.0.0 (pagentos integration test stand-in)'\n")
    codex.chmod(0o755)
    state = load_desired(ROOT, data)
    state = dataclasses.replace(
        state, company=CompanySpec(name=tag, description="pagentos integration test"),
        projects=[state.projects[0].model_copy(update={"name": f"{tag}-sample-app"})])
    machine = Machine(data_dir=data, codex_bin=str(codex))
    with PaperclipClient(url, os.environ.get("PAGENTOS_IT_BOARD_KEY")) as board:
        yield board, state, machine


def test_apply_converges_and_is_idempotent_on_a_live_server(live):
    board, state, machine = live
    first = apply(board, state, machine)
    agents = {a["id"]: a for a in items(board.get(f"/companies/{first.company_id}/agents"))}
    for slug, agent_id in first.agents.items():
        agent = agents[agent_id]
        config = agent["adapterConfig"]
        assert agent["adapterType"] == "codex_local", slug
        assert config["dangerouslyBypassApprovalsAndSandbox"] is False and config["engine"] == "cli"
        assert config["instructionsBundleMode"] == "managed"
        assert agent["metadata"]["pagentosSlug"] == slug
    codex_md = board.get(f"/agents/{first.agents['codex-engineer']}/instructions-bundle/file", params={"path": "AGENTS.md"})
    assert first.agents["qa-reviewer"] in codex_md["content"] and "{{" not in codex_md["content"]
    flags = board.get("/instance/settings/experimental")
    assert flags["enableIsolatedWorkspaces"] and flags["enablePublicMcp"]

    second = apply(board, state, machine, company_id=first.company_id)
    # Only harness retries may repeat: the test agents have no model access, so their check keeps failing.
    assert [c for c in second.changes if not c.startswith("retried harness check")] == []
    assert second.agents == first.agents and second.drift == []


def test_an_instruction_edit_in_paperclip_is_overwritten_and_reported(live):
    board, state, machine = live
    result = apply(board, state, machine)
    qa = result.agents["qa-reviewer"]
    current = board.get(f"/agents/{qa}/instructions-bundle/file", params={"path": "AGENTS.md"})
    board.put(f"/agents/{qa}/instructions-bundle/file",
              {"path": "AGENTS.md", "content": "edited in the UI\n", "baseRevisionId": current["revision"]["id"]})

    again = apply(board, state, machine, company_id=result.company_id)
    assert [d["agent"] for d in again.drift] == ["QA Reviewer"]
    restored = board.get(f"/agents/{qa}/instructions-bundle/file", params={"path": "AGENTS.md"})
    assert restored["content"] == current["content"]
