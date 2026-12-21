"""wrn graph beyond test_warren.py: no-git checkouts, stats, Go, path:qual lookups, depth, worktree edge cases."""
from __future__ import annotations

from pathlib import Path

import pytest

from wrnlib import git, git_repo, wrn

M_PY = "def a():\n    return b()\n\n\ndef b():\n    return c()\n\n\ndef c():\n    return 1\n"
X_GO = "package main\n\nfunc Hello() int { return helper() }\n\nfunc helper() int { return 1 }\n"


@pytest.fixture()
def plain(tmp_path: Path) -> Path:
    """A project that is not a git repository."""
    (tmp_path / "m.py").write_text(M_PY, encoding="utf-8")
    (tmp_path / "x.go").write_text(X_GO, encoding="utf-8")
    assert wrn(tmp_path, "setup").returncode == 0
    return tmp_path


def test_graph_works_without_git_and_builds_lazily(plain: Path) -> None:
    assert not (plain / ".warren" / "graph.db").exists()
    out = wrn(plain, "graph", "stats").stdout  # first query builds the index
    assert "2 files" in out and "symbols" in out
    r = wrn(plain, "graph", "index")
    assert r.returncode == 0 and "base: 2 files" in r.stdout


def test_go_symbols_and_path_qualified_lookup(plain: Path) -> None:
    assert "x.go:3  Hello" in wrn(plain, "graph", "callers", "helper").stdout
    src = wrn(plain, "graph", "source", "m.py:b").stdout
    assert "def b():" in src and "def a" not in src


def test_impact_depth_limits_the_walk(plain: Path) -> None:
    deep = wrn(plain, "graph", "impact", "c").stdout
    assert "d2" in deep and "(→ b)" in deep, deep  # a → b → c
    shallow = wrn(plain, "graph", "impact", "c", "--depth", "1").stdout
    assert "d2" not in shallow and "b" in shallow


def test_search_miss_and_unknown_symbol(plain: Path) -> None:
    r = wrn(plain, "graph", "search", "zzz_nothing")
    assert r.returncode == 0 and "zzz_nothing" in r.stdout
    assert wrn(plain, "graph", "source", "no_such_fn").returncode == 2


def test_changes_needs_a_worktree_and_conflicts_are_quiet_without_one(plain: Path) -> None:
    assert wrn(plain, "graph", "changes").returncode == 2
    r = wrn(plain, "graph", "conflicts")
    assert r.returncode == 0


def test_graph_skips_ignored_and_binary_files(tmp_path: Path) -> None:
    git_repo(tmp_path, {"keep.py": "def keep():\n    pass\n", ".gitignore": "skip.py\n"})
    (tmp_path / "skip.py").write_text("def skipped():\n    pass\n", encoding="utf-8")
    (tmp_path / "blob.py").write_bytes(b"\x00\x01\x02def nope():\n")
    assert wrn(tmp_path, "setup").returncode == 0
    assert wrn(tmp_path, "graph", "index").returncode == 0
    assert "keep" in wrn(tmp_path, "graph", "search", "keep").stdout
    assert "skip.py" not in wrn(tmp_path, "graph", "search", "skipped").stdout


# ── worktree edge cases ──────────────────────────────────────────────────────

def test_worktree_outside_git_is_a_clear_error(proj: Path) -> None:
    r = wrn(proj, "worktree", "list")
    assert r.returncode == 2 and "not a git repository" in r.stderr
    assert wrn(proj, "worktree", "add", "--for", "claude").returncode == 2


def test_worktree_add_is_idempotent_and_remove_cleans_up(proj: Path) -> None:
    git_repo(proj)
    assert wrn(proj, "worktree", "add", "--for", "claude").returncode == 0
    assert wrn(proj, "worktree", "add", "--for", "claude").returncode == 0  # second add: reuse, no error
    wt = proj / ".warren" / "worktrees" / "claude"
    assert wt.is_dir() and "warren/claude" in git(proj, "branch", "--list")
    assert wrn(proj, "worktree", "remove", "--for", "claude").returncode == 0
    assert not wt.exists()
    assert "warren/claude" in git(proj, "branch", "--list")  # the branch (and its commits) survive
    assert wrn(proj, "worktree", "add", "--for", "nobody").returncode == 2
