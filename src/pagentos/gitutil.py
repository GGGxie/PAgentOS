"""Read-only git helpers for checking the repositories bound to projects."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

GIT_ENV = {"GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C"}


class GitError(RuntimeError):
    pass


def git(repo: str | Path, *args: str, timeout: int = 60) -> str:
    env = {**os.environ, **GIT_ENV}
    cmd = ["git", "-C", str(repo), "-c", "core.quotepath=off", "--no-pager", *args]
    proc = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=timeout, errors="replace")
    if proc.returncode != 0:
        raise GitError(f"git {' '.join(args)} failed ({proc.returncode}): {proc.stderr.strip()[:500]}")
    return proc.stdout


def is_work_tree(path: str | Path) -> bool:
    try:
        return git(path, "rev-parse", "--is-inside-work-tree").strip() == "true"
    except (GitError, FileNotFoundError, NotADirectoryError):
        return False


def current_branch(repo: str | Path) -> str | None:
    out = git(repo, "rev-parse", "--abbrev-ref", "HEAD").strip()
    return None if out == "HEAD" else out
