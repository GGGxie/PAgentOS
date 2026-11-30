"""Read-only git helpers used to collect evidence from an execution workspace.

Nothing here writes refs, the index or the object store. External diff drivers
and textconv are disabled because the worktree content is untrusted.
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

GIT_ENV = {"GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C"}
MAX_UNTRACKED_FILES = 50
MAX_UNTRACKED_FILE_BYTES = 256 * 1024


class GitError(RuntimeError):
    pass


def git(repo: str | Path, *args: str, ok_codes: tuple[int, ...] = (0,), timeout: int = 60) -> str:
    env = {**os.environ, **GIT_ENV}
    cmd = ["git", "-C", str(repo), "-c", "core.quotepath=off", "--no-pager", *args]
    proc = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=timeout, errors="replace")
    if proc.returncode not in ok_codes:
        raise GitError(f"git {' '.join(args)} failed ({proc.returncode}): {proc.stderr.strip()[:500]}")
    return proc.stdout


def is_work_tree(path: str | Path) -> bool:
    try:
        return git(path, "rev-parse", "--is-inside-work-tree").strip() == "true"
    except (GitError, FileNotFoundError, NotADirectoryError):
        return False


def head_sha(repo: str | Path) -> str:
    return git(repo, "rev-parse", "HEAD").strip()


def current_branch(repo: str | Path) -> str | None:
    out = git(repo, "rev-parse", "--abbrev-ref", "HEAD").strip()
    return None if out == "HEAD" else out


def is_ancestor(repo: str | Path, ancestor: str, descendant: str = "HEAD") -> bool:
    try:
        git(repo, "merge-base", "--is-ancestor", ancestor, descendant)
        return True
    except GitError:
        return False


def resolve_base(repo: str | Path, preferred: str | None, fallback_ref: str = "main") -> tuple[str, str]:
    """Return (base_sha, how_it_was_chosen)."""
    if preferred and is_ancestor(repo, preferred):
        return git(repo, "rev-parse", preferred).strip(), "acceptance.base_sha"
    try:
        sha = git(repo, "merge-base", "HEAD", fallback_ref).strip()
        return sha, f"merge-base HEAD {fallback_ref}"
    except GitError:
        return head_sha(repo), "HEAD (no base found)"


def _split_z(out: str) -> list[str]:
    return [p for p in out.split("\0") if p]


@dataclass
class WorkspaceChanges:
    base_sha: str
    base_source: str
    head_sha: str
    branch: str | None
    tracked: list[str] = field(default_factory=list)
    untracked: list[str] = field(default_factory=list)
    diff_stat: str = ""
    diff: str = ""
    diff_truncated: bool = False

    @property
    def changed_files(self) -> list[str]:
        return sorted(set(self.tracked) | set(self.untracked))


def collect_changes(repo: str | Path, base_sha: str | None, *, base_ref: str | None = None,
                    max_diff_bytes: int = 200_000) -> WorkspaceChanges:
    base, source = resolve_base(repo, base_sha, base_ref or "main")
    head = head_sha(repo)
    branch = current_branch(repo)
    flags = ["--no-ext-diff", "--no-textconv", "--no-color"]
    tracked = _split_z(git(repo, "diff", *flags, "--name-only", "-z", base))
    untracked = _split_z(git(repo, "ls-files", "--others", "--exclude-standard", "-z"))
    diff_stat = git(repo, "diff", *flags, "--stat", base)
    diff = git(repo, "diff", *flags, base)
    for rel in untracked[:MAX_UNTRACKED_FILES]:
        full = Path(repo) / rel
        try:
            if full.is_symlink() or not full.is_file() or full.stat().st_size > MAX_UNTRACKED_FILE_BYTES:
                diff += f"\n# untracked file not shown (symlink, non-regular or larger than {MAX_UNTRACKED_FILE_BYTES} bytes): {rel}\n"
                continue
        except OSError:
            continue
        diff += git(repo, "diff", *flags, "--no-index", "--", "/dev/null", rel, ok_codes=(0, 1))
    if len(untracked) > MAX_UNTRACKED_FILES:
        diff += f"\n# {len(untracked) - MAX_UNTRACKED_FILES} more untracked files not shown\n"
    truncated = False
    encoded = diff.encode("utf-8")
    if len(encoded) > max_diff_bytes:
        diff = encoded[:max_diff_bytes].decode("utf-8", errors="ignore") + "\n# diff truncated\n"
        truncated = True
    return WorkspaceChanges(
        base_sha=base,
        base_source=source,
        head_sha=head,
        branch=branch,
        tracked=tracked,
        untracked=untracked,
        diff_stat=diff_stat.strip(),
        diff=diff,
        diff_truncated=truncated,
    )


def protected_violations(changed: list[str], protected: list[str]) -> list[str]:
    hits = []
    for path in changed:
        for prefix in protected:
            p = prefix.rstrip("/")
            if path == p or path.startswith(p + "/"):
                hits.append(path)
                break
    return sorted(hits)
