"""#204: a recorded grant is honoured only in the worktree it was verified for."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from maverick import coordinator
from maverick.runtime_hooks import scope_guard, session_grant

from .hook_calls import claude_call
from .hook_calls import edit_call as _edit

AUTONOMOUS = {"MAVERICK_AUTONOMOUS": "1"}
WORKFLOW = ".github/workflows/ci.yml"


def _write_grant(root: Path, grant: dict) -> None:
    (root / ".maverick").mkdir(parents=True, exist_ok=True)
    (root / ".maverick" / "session-auth.json").write_text(json.dumps(grant))


def _resolved(root: Path, env: dict | None = None, call=None) -> scope_guard.Verdict:
    call = call or _edit(WORKFLOW, cwd=str(root))
    verdict = scope_guard.decide(call)
    assert verdict.decision == scope_guard.ASK
    return scope_guard.resolve(verdict, call, env=AUTONOMOUS if env is None else env)


class TestHonoured:
    def test_matching_grant_allows(self, story_checkout):
        root = story_checkout(repo="o/r", branch="feat/42-x")
        _write_grant(root, {"repo": "o/r", "issue": 42, "scopes": ["infra"]})
        assert _resolved(root).decision == scope_guard.ALLOW

    def test_interactive_session_is_not_asked(self, story_checkout):
        root = story_checkout(repo="o/r", branch="feat/42-x")
        _write_grant(root, {"repo": "o/r", "issue": 42, "scopes": ["infra"]})
        assert _resolved(root, env={}).decision == scope_guard.ALLOW

    @pytest.mark.parametrize(
        "recorded",
        ["O/R", "github.com/o/r", "https://github.com/o/r", "https://ghe.example/o/r.git"],
    )
    def test_repo_is_compared_by_owner_and_name_only(self, story_checkout, recorded):
        root = story_checkout(repo="o/r", branch="feat/42-x")
        _write_grant(root, {"repo": recorded, "issue": 42, "scopes": ["infra"]})
        assert _resolved(root).decision == scope_guard.ALLOW

    def test_origin_case_and_ssh_form(self, story_checkout):
        root = story_checkout(repo=None, branch="feat/42-x")
        subprocess.run(
            ["git", "-C", str(root), "remote", "add", "origin", "git@github.com:O/R.git"],
            check=True,
        )
        _write_grant(root, {"repo": "o/r", "issue": 42, "scopes": ["infra"]})
        assert _resolved(root).decision == scope_guard.ALLOW

    @pytest.mark.parametrize("branch", ["issue-42", "fix/issue-42", "42-export", "a/b/42"])
    def test_branch_spellings(self, story_checkout, branch):
        root = story_checkout(repo="o/r", branch=branch)
        _write_grant(root, {"repo": "o/r", "issue": 42, "scopes": ["infra"]})
        assert _resolved(root).decision == scope_guard.ALLOW

    @pytest.mark.parametrize("dirname", ["issue-42", "feat__42-export"])
    def test_worktree_directory_when_the_branch_names_none(
        self, story_checkout, tmp_path, dirname
    ):
        root = story_checkout(
            repo="o/r", branch="main", path=tmp_path / ".maverick" / "worktrees" / dirname
        )
        _write_grant(root, {"repo": "o/r", "issue": 42, "scopes": ["infra"]})
        assert _resolved(root).decision == scope_guard.ALLOW

    def test_issue_recorded_as_a_string(self, story_checkout):
        root = story_checkout(repo="o/r", branch="feat/42-x")
        _write_grant(root, {"repo": "o/r", "issue": "42", "scopes": ["infra"]})
        assert _resolved(root).decision == scope_guard.ALLOW

    @pytest.mark.parametrize(
        "grant",
        [{"issue": 42, "scopes": ["infra"]}, {"repo": "o/r", "scopes": ["infra"]}],
    )
    def test_older_grant_is_checked_on_the_field_it_has(self, story_checkout, grant):
        root = story_checkout(repo="o/r", branch="feat/42-x")
        _write_grant(root, grant)
        assert _resolved(root).decision == scope_guard.ALLOW

    def test_grant_written_by_the_single_form(self, story_checkout, monkeypatch):
        root = story_checkout(repo="o/r", branch="feat/42-x")
        monkeypatch.chdir(root)
        monkeypatch.setattr(coordinator, "verify_authorization", lambda *a, **k: None)
        monkeypatch.setattr(coordinator, "mirror_grant", lambda *a, **k: None)
        coordinator.authorize("o/r", 42, "infra")
        assert _resolved(root).decision == scope_guard.ALLOW

    def test_grant_written_by_the_batch_form(self, story_checkout):
        root = story_checkout(repo="o/r", branch="feat/42-x")
        coordinator.record_grant(root / coordinator.SESSION_AUTH_PATH, "o/r", 42, "infra")
        assert _resolved(root).decision == scope_guard.ALLOW

    def test_subdirectory_of_the_checkout(self, story_checkout):
        root = story_checkout(repo="o/r", branch="feat/42-x")
        sub = root / "app"
        sub.mkdir()
        _write_grant(sub, {"repo": "o/r", "issue": 42, "scopes": ["infra"]})
        assert _resolved(sub).decision == scope_guard.ALLOW


class TestIgnored:
    @pytest.mark.parametrize(
        ("grant", "fragment"),
        [
            ({"repo": "o/r", "issue": 7, "scopes": ["infra"]}, "for #7, but this worktree is for #42"),
            ({"repo": "o/other", "issue": 42, "scopes": ["infra"]}, "for o/other, but this checkout's origin is o/r"),
            ({"repo": "o/r", "issue": "abc", "scopes": ["infra"]}, "its issue 'abc' cannot be read"),
            ({"repo": "o/r", "issue": True, "scopes": ["infra"]}, "cannot be read"),
            ({"repo": "solo", "issue": 42, "scopes": ["infra"]}, "its repo 'solo' cannot be read"),
            ({"repo": 5, "issue": 42, "scopes": ["infra"]}, "cannot be read"),
        ],
    )
    def test_mismatch_is_denied_and_named(self, story_checkout, grant, fragment):
        root = story_checkout(repo="o/r", branch="feat/42-x")
        _write_grant(root, grant)
        resolved = _resolved(root)
        assert resolved.decision == scope_guard.DENY
        assert "was ignored" in resolved.reason
        assert fragment in resolved.reason

    def test_interactive_mismatch_asks(self, story_checkout):
        root = story_checkout(repo="o/r", branch="feat/42-x")
        _write_grant(root, {"repo": "o/r", "issue": 7, "scopes": ["infra"]})
        resolved = _resolved(root, env={})
        assert resolved.decision == scope_guard.ASK
        assert "for #7" in resolved.reason

    def test_no_origin(self, story_checkout):
        root = story_checkout(repo=None, branch="feat/42-x")
        _write_grant(root, {"repo": "o/r", "issue": 42, "scopes": ["infra"]})
        resolved = _resolved(root)
        assert resolved.decision == scope_guard.DENY
        assert "origin cannot be read" in resolved.reason

    def test_branch_without_an_issue(self, story_checkout):
        root = story_checkout(repo="o/r", branch="main")
        _write_grant(root, {"repo": "o/r", "issue": 42, "scopes": ["infra"]})
        resolved = _resolved(root)
        assert resolved.decision == scope_guard.DENY
        assert "name no issue" in resolved.reason

    def test_not_a_git_checkout(self, tmp_path):
        _write_grant(tmp_path, {"repo": "o/r", "issue": 42, "scopes": ["infra"]})
        resolved = _resolved(tmp_path)
        assert resolved.decision == scope_guard.DENY
        assert "was ignored" in resolved.reason

    def test_branch_wins_over_the_directory(self, story_checkout, tmp_path):
        root = story_checkout(
            repo="o/r", branch="feat/7-x", path=tmp_path / ".maverick" / "worktrees" / "issue-42"
        )
        _write_grant(root, {"repo": "o/r", "issue": 42, "scopes": ["infra"]})
        assert _resolved(root).decision == scope_guard.DENY

    def test_unrelated_rule_hits_do_not_mention_the_grant(self, story_checkout):
        root = story_checkout(repo="o/r", branch="feat/42-x")
        _write_grant(root, {"repo": "o/r", "issue": 7, "scopes": ["infra"]})
        call = claude_call(
            {"tool_name": "Bash", "tool_input": {"command": "git push --force"}, "cwd": str(root)}
        )
        resolved = scope_guard.resolve(scope_guard.decide(call), call, env=AUTONOMOUS)
        assert resolved.decision == scope_guard.DENY
        assert "was ignored" not in resolved.reason


class TestLookups:
    def test_no_grant_file_runs_no_git(self, tmp_path, monkeypatch):
        calls = []
        monkeypatch.setattr(session_grant, "_git", lambda *a: calls.append(a))
        assert session_grant.grant(tmp_path) == session_grant.Grant()
        assert calls == []

    def test_memoised_per_hook_run(self, story_checkout, monkeypatch):
        root = story_checkout(repo="o/r", branch="feat/42-x")
        _write_grant(root, {"repo": "o/r", "issue": 42, "scopes": ["infra"]})
        real = session_grant._git
        calls = []

        def counting(*args):
            calls.append(args)
            return real(*args)

        monkeypatch.setattr(session_grant, "_git", counting)
        session_grant.grant(root)
        first = len(calls)
        session_grant.grant(root)
        assert first and len(calls) == first

    def test_no_network(self, story_checkout, monkeypatch):
        root = story_checkout(repo="o/r", branch="feat/42-x")
        _write_grant(root, {"repo": "o/r", "issue": 42, "scopes": ["infra"]})
        real_run = subprocess.run
        seen = []

        def spy(cmd, *a, **k):
            seen.append(cmd)
            return real_run(cmd, *a, **k)

        monkeypatch.setattr(session_grant.subprocess, "run", spy)
        session_grant.grant(root)
        assert seen and all(cmd[0] == "git" for cmd in seen)
        assert not any(w in ("fetch", "ls-remote", "pull") for cmd in seen for w in cmd)
