from pagent.gitutil import collect_changes, head_sha, protected_violations

from conftest import git


def test_clean_worktree_has_no_changes(sample_repo):
    changes = collect_changes(sample_repo, head_sha(sample_repo))
    assert changes.changed_files == []
    assert changes.branch == "agent/PER-1"


def test_tracked_untracked_and_committed_changes_are_collected(sample_repo):
    base = head_sha(sample_repo)
    (sample_repo / "inventory" / "pagination.py").write_text("# changed\n")
    (sample_repo / "notes.txt").write_text("new file\n")
    (sample_repo / "inventory" / "pricing.py").write_text("# committed change\n")
    git(sample_repo, "add", "inventory/pricing.py")
    git(sample_repo, "-c", "commit.gpgsign=false", "commit", "-q", "-m", "wip")

    changes = collect_changes(sample_repo, base)
    assert changes.base_sha == base
    assert changes.changed_files == ["inventory/pagination.py", "inventory/pricing.py", "notes.txt"]
    assert "new file" in changes.diff
    assert "# committed change" in changes.diff
    assert "__pycache__" not in " ".join(changes.changed_files)


def test_unknown_base_falls_back_to_merge_base(sample_repo):
    changes = collect_changes(sample_repo, "0" * 40)
    assert changes.base_source.startswith("merge-base")


def test_fallback_uses_the_project_base_ref(tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    (repo / "a.txt").write_text("a\n")
    git(repo, "init", "-q", "-b", "trunk")
    git(repo, "add", "-A")
    git(repo, "-c", "commit.gpgsign=false", "commit", "-q", "-m", "init")
    git(repo, "checkout", "-q", "-b", "agent/PER-9")
    (repo / "a.txt").write_text("changed\n")
    changes = collect_changes(repo, None, base_ref="trunk")
    assert changes.base_source == "merge-base HEAD trunk"
    assert changes.changed_files == ["a.txt"]


def test_diff_is_truncated(sample_repo):
    (sample_repo / "big.txt").write_text("x" * 5000 + "\n")
    changes = collect_changes(sample_repo, None, max_diff_bytes=1000)
    assert changes.diff_truncated


def test_protected_violations_match_prefixes_only():
    changed = ["tests/test_a.py", "tests_extra/x.py", "inventory/a.py", "tests"]
    assert protected_violations(changed, ["tests/"]) == ["tests", "tests/test_a.py"]
