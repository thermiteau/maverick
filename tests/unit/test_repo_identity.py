"""The branch-to-issue rule shared by the batch grant writer and the scope guard."""

from __future__ import annotations

from pathlib import Path

import pytest

from maverick import authorize_batch, worktree
from maverick.repo_identity import branch_issue, checkout_root, parse_remote_url


@pytest.mark.parametrize(
    ("branch", "issue"),
    [
        ("feat/123-x", 123),
        ("fix/123", 123),
        ("123-x", 123),
        ("feat/issue-123", 123),
        ("issue-42", 42),
        ("a/b/42", 42),
    ],
)
def test_branches_naming_an_issue(branch, issue):
    assert branch_issue(branch) == issue


@pytest.mark.parametrize(
    "branch",
    ["release/2026-12", "hotfix/2026-12-07", "release/1.2.3", "issue-2026-12",
     "feat/v2-123-x", "main", "develop", "fix/typo"],
)
def test_branches_naming_no_issue(branch):
    assert branch_issue(branch) is None


def test_batch_selection_skips_date_branches(tmp_path, monkeypatch):
    root = tmp_path / worktree.WORKTREE_ROOT
    trees = [
        worktree.Worktree(path=tmp_path, branch="main", head="a"),
        worktree.Worktree(path=root / "hotfix__2026-12-07", branch="hotfix/2026-12-07", head="b"),
        worktree.Worktree(path=root / "feat__2026-x", branch="feat/2026-x", head="c"),
    ]
    for tree in trees[1:]:
        tree.path.mkdir(parents=True)
    monkeypatch.setattr(worktree, "list_worktrees", lambda: trees)
    found = authorize_batch._story_worktrees([2026])
    assert found == {2026: [root / "feat__2026-x"]}


def test_parse_remote_url_forms():
    assert parse_remote_url("git@github.com:O/R.git") == ("github.com", "O/R")
    assert parse_remote_url("https://x@ghe.example:443/o/r") == ("ghe.example", "o/r")
    assert parse_remote_url("/srv/git/o/r.git") is None


def test_checkout_root(tmp_path):
    (tmp_path / "repo" / ".git").mkdir(parents=True)
    deep = tmp_path / "repo" / "a" / "b"
    assert checkout_root(deep) == tmp_path / "repo"
    assert checkout_root(Path("/")) is None or (Path("/") / ".git").exists()
