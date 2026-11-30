from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from pagent.config import Settings
from pagent.paperclip import PaperclipClient

from fakes import FakePaperclip

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "evals" / "fixtures" / "sample-app"
GIT_ENV = {
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
}


def git(repo: Path, *args: str) -> str:
    env = {**os.environ, **GIT_ENV}
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, env=env).stdout


def pinned_codex() -> str | None:
    """The Codex CLI pagent is configured with (PAGENT_CODEX_BIN, from the environment or pagent.env), else the
    host install's .runtime/bin/codex. Never `codex` from PATH: other programs use that name (the dev machine
    has one in /usr/bin)."""
    candidate = Settings.load().codex_bin or str(ROOT / ".runtime" / "bin" / "codex")
    return candidate if os.path.isfile(candidate) and os.access(candidate, os.X_OK) else None


@pytest.fixture
def sample_repo(tmp_path: Path) -> Path:
    """A fresh git repo built from the MVP fixture, with one worktree branch checked out."""
    repo = tmp_path / "repo"
    repo.mkdir()
    for src in FIXTURE.rglob("*"):
        if src.is_file() and "__pycache__" not in src.parts:
            dest = repo / src.relative_to(FIXTURE)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(src.read_bytes())
    (repo / "gitignore").rename(repo / ".gitignore")
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", "-A")
    git(repo, "-c", "commit.gpgsign=false", "commit", "-q", "-m", "init")
    worktree = tmp_path / "worktrees" / "agent-PER-1"
    git(repo, "worktree", "add", "-q", "-b", "agent/PER-1", str(worktree), "main")
    return worktree


@pytest.fixture
def fake() -> FakePaperclip:
    return FakePaperclip()


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        api_url="http://paperclip.test", api_key="k", company_id="co1", project_id="proj1", goal_id="goal1",
        hermes_agent_id="hermes", codex_agent_id="codex", verifier_agent_id="verifier",
    )


@pytest.fixture
def client(fake: FakePaperclip) -> PaperclipClient:
    return PaperclipClient("http://paperclip.test", "k", transport=fake.transport(), backoff=0)
