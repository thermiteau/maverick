"""#204: a recorded grant covers a write only into a checkout of its repository
whose issue, where the checkout names one, is the grant's issue."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from maverick import coordinator, gh_state
from maverick.runtime_hooks import scope_guard, session_grant

from .hook_calls import bash_call, claude_call
from .hook_calls import edit_call as _edit

AUTONOMOUS = {"MAVERICK_AUTONOMOUS": "1"}
WORKFLOW = ".github/workflows/ci.yml"


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True)


def _write_grant(root: Path, grant: dict) -> None:
    (root / ".maverick").mkdir(parents=True, exist_ok=True)
    (root / ".maverick" / "session-auth.json").write_text(json.dumps(grant))


def _resolved(cwd: Path, target: str | Path = WORKFLOW, env=None) -> scope_guard.Verdict:
    call = _edit(str(target), cwd=str(cwd))
    verdict = scope_guard.decide(call)
    assert verdict.decision == scope_guard.ASK
    return scope_guard.resolve(verdict, call, env=AUTONOMOUS if env is None else env)


def _shell(cwd: Path, command: str, env=None) -> scope_guard.Verdict:
    call = bash_call(command, cwd=str(cwd))
    return scope_guard.resolve(scope_guard.decide(call), call, env=AUTONOMOUS if env is None else env)


@pytest.fixture
def main_checkout(story_checkout, tmp_path):
    """A main checkout of o/r on `develop`, with one commit so worktrees can branch."""
    root = story_checkout(repo="o/r", branch="develop", path=tmp_path / "main")
    _git(root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "x")
    return root


def _story(main: Path, branch: str) -> Path:
    path = main / ".maverick" / "worktrees" / branch.replace("/", "__")
    _git(main, "worktree", "add", "-q", "-b", branch, str(path))
    return path


AUTH = {"repo": "o/r", "issue": 42, "scopes": ["infra"]}


class TestDoIssueSoloFlow:
    """Phase 0 records the grant in the main checkout before the worktree exists."""

    @pytest.fixture
    def authorized(self, main_checkout, monkeypatch):
        def fake_gh(*args, env=None):
            assert args[:2] == ("issue", "view")
            return json.dumps({"labels": [{"name": "maverick-authorize-infra"}]})

        monkeypatch.setattr(coordinator, "_gh", fake_gh)
        monkeypatch.setattr(gh_state, "patch_task_progress", lambda *a, **k: None)
        monkeypatch.chdir(main_checkout)
        coordinator.authorize("o/r", 42, "infra")
        assert (main_checkout / ".maverick" / "session-auth.json").is_file()
        return main_checkout

    def test_edit_in_the_story_worktree_is_allowed(self, authorized):
        story = _story(authorized, "feat/42-export")
        assert _resolved(authorized, story / WORKFLOW).decision == scope_guard.ALLOW

    def test_edit_in_the_main_checkout_on_develop_is_allowed(self, authorized):
        assert _resolved(authorized, WORKFLOW).decision == scope_guard.ALLOW
        assert _resolved(authorized, WORKFLOW, env={}).decision == scope_guard.ALLOW

    def test_edit_in_another_storys_worktree_is_ignored(self, authorized):
        other = _story(authorized, "feat/77-other")
        resolved = _resolved(authorized, other / WORKFLOW)
        assert resolved.decision == scope_guard.DENY
        assert "for #42" in resolved.reason and "for #77" in resolved.reason

    def test_interactive_edit_in_another_storys_worktree_asks(self, authorized):
        other = _story(authorized, "feat/77-other")
        resolved = _resolved(authorized, other / WORKFLOW, env={})
        assert resolved.decision == scope_guard.ASK
        assert "was ignored" in resolved.reason


class TestTargetCheckout:
    def test_grant_in_story_worktree_target_in_main_on_develop(self, main_checkout):
        story = _story(main_checkout, "feat/42-export")
        _write_grant(story, AUTH)
        # Repo matches and the main checkout names no issue: allowed by the rule.
        assert _resolved(story, main_checkout / WORKFLOW).decision == scope_guard.ALLOW

    def test_grant_in_story_worktree_target_in_it(self, main_checkout):
        story = _story(main_checkout, "feat/42-export")
        _write_grant(story, AUTH)
        assert _resolved(story).decision == scope_guard.ALLOW

    def test_worktree_directory_names_the_issue_when_the_branch_does_not(self, main_checkout):
        path = main_checkout / ".maverick" / "worktrees" / "issue-77"
        _git(main_checkout, "worktree", "add", "-q", "-b", "scratch", str(path))
        _write_grant(main_checkout, AUTH)
        resolved = _resolved(main_checkout, path / WORKFLOW)
        assert resolved.decision == scope_guard.DENY
        assert "worktree directory issue-77" in resolved.reason

    def test_branch_wins_over_the_directory(self, main_checkout):
        path = main_checkout / ".maverick" / "worktrees" / "issue-42"
        _git(main_checkout, "worktree", "add", "-q", "-b", "feat/77-x", str(path))
        _write_grant(main_checkout, AUTH)
        assert _resolved(main_checkout, path / WORKFLOW).decision == scope_guard.DENY

    def test_another_clone_of_another_repository(self, main_checkout, story_checkout, tmp_path):
        other = story_checkout(repo="o/other", branch="develop", path=tmp_path / "other")
        _write_grant(main_checkout, AUTH)
        resolved = _resolved(main_checkout, other / WORKFLOW)
        assert resolved.decision == scope_guard.DENY
        assert "for o/r, but" in resolved.reason and "o/other" in resolved.reason

    def test_nested_repository(self, main_checkout, story_checkout):
        nested = story_checkout(repo="x/vendored", branch="main", path=main_checkout / "vendor" / "v")
        _write_grant(main_checkout, AUTH)
        assert _resolved(main_checkout, nested / WORKFLOW).decision == scope_guard.DENY

    def test_another_clone_of_the_same_repository_counts(self, main_checkout, story_checkout, tmp_path):
        clone = story_checkout(repo="o/r", branch="feat/42-y", path=tmp_path / "clone")
        _write_grant(main_checkout, AUTH)
        assert _resolved(main_checkout, clone / WORKFLOW).decision == scope_guard.ALLOW

    def test_target_in_no_checkout(self, main_checkout, tmp_path):
        _write_grant(main_checkout, AUTH)
        resolved = _resolved(main_checkout, tmp_path / "loose" / "Dockerfile")
        assert resolved.decision == scope_guard.DENY
        assert "in no git checkout" in resolved.reason

    def test_fork_origin_does_not_match_upstream(self, story_checkout):
        root = story_checkout(repo="me/r", branch="feat/42-x")
        _write_grant(root, AUTH)
        resolved = _resolved(root)
        assert resolved.decision == scope_guard.DENY
        assert "checkout of me/r" in resolved.reason

    @pytest.mark.parametrize("branch", ["main", "develop", "fix/typo", "feat/v2-123-x", "release/2026-12"])
    def test_branch_naming_no_issue_matches_on_repo(self, story_checkout, branch):
        root = story_checkout(repo="o/r", branch=branch)
        _write_grant(root, AUTH)
        assert _resolved(root).decision == scope_guard.ALLOW

    def test_no_origin(self, story_checkout):
        root = story_checkout(repo=None, branch="feat/42-x")
        _write_grant(root, AUTH)
        resolved = _resolved(root)
        assert resolved.decision == scope_guard.DENY
        assert "origin" in resolved.reason and "cannot be read" in resolved.reason


class TestShellTargets:
    def test_each_target_must_be_covered(self, main_checkout):
        s42 = _story(main_checkout, "feat/42-a")
        s77 = _story(main_checkout, "feat/77-b")
        _write_grant(main_checkout, AUTH)
        assert _shell(main_checkout, f"cp x {s42}/Dockerfile").decision == scope_guard.ALLOW
        assert _shell(main_checkout, f"cp x {s77}/Dockerfile").decision == scope_guard.DENY
        both = _shell(main_checkout, f"cp x {s42}/Dockerfile && cp x {s77}/Dockerfile")
        assert both.decision == scope_guard.DENY
        assert "for #77" in both.reason

    def test_relative_target(self, main_checkout):
        _story(main_checkout, "feat/77-b")
        _write_grant(main_checkout, AUTH)
        cmd = "cp x .maverick/worktrees/feat__77-b/Dockerfile"
        assert _shell(main_checkout, cmd).decision == scope_guard.DENY
        assert _shell(main_checkout, "cp x Dockerfile").decision == scope_guard.ALLOW

    def test_unresolvable_target_falls_back_to_the_cwd_checkout(self, main_checkout):
        _story(main_checkout, "feat/77-b")
        _write_grant(main_checkout, AUTH)
        # After a cd the target's directory is unknown: the cwd's checkout is used.
        cmd = "cd .maverick/worktrees/feat__77-b && cp x Dockerfile"
        assert _shell(main_checkout, cmd).decision == scope_guard.ALLOW

    def test_unresolvable_target_from_a_mismatched_cwd(self, story_checkout):
        root = story_checkout(repo="o/r", branch="feat/77-x")
        _write_grant(root, AUTH)
        assert _shell(root, "cd sub && cp x Dockerfile").decision == scope_guard.DENY


class TestGrantFields:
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
        _git(root, "remote", "add", "origin", "git@github.com:O/R.git")
        _write_grant(root, AUTH)
        assert _resolved(root).decision == scope_guard.ALLOW

    @pytest.mark.parametrize("branch", ["issue-42", "fix/issue-42", "42-export", "a/b/42"])
    def test_branch_spellings(self, story_checkout, branch):
        root = story_checkout(repo="o/r", branch=branch)
        _write_grant(root, AUTH)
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

    @pytest.mark.parametrize(
        ("grant", "fragment"),
        [
            ({"repo": "o/r", "issue": 7, "scopes": ["infra"]}, "for #7, but"),
            ({"repo": "o/other", "issue": 42, "scopes": ["infra"]}, "for o/other, but"),
            ({"repo": "o/r", "issue": "abc", "scopes": ["infra"]}, "its issue 'abc' cannot be read"),
            ({"repo": "o/r", "issue": True, "scopes": ["infra"]}, "cannot be read"),
            ({"repo": "solo", "issue": 42, "scopes": ["infra"]}, "its repo 'solo' cannot be read"),
            ({"repo": 5, "issue": 42, "scopes": ["infra"]}, "cannot be read"),
            ({"issue": 7, "scopes": ["infra"]}, "for #7, but"),
        ],
    )
    def test_mismatch_is_denied_and_named(self, story_checkout, grant, fragment):
        root = story_checkout(repo="o/r", branch="feat/42-x")
        _write_grant(root, grant)
        resolved = _resolved(root)
        assert resolved.decision == scope_guard.DENY
        assert "was ignored" in resolved.reason
        assert fragment in resolved.reason

    def test_written_by_the_batch_form(self, story_checkout):
        root = story_checkout(repo="o/r", branch="feat/42-x")
        coordinator.record_grant(root / coordinator.SESSION_AUTH_PATH, "o/r", 42, "infra")
        assert _resolved(root).decision == scope_guard.ALLOW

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
        assert session_grant.grant(tmp_path, ("Dockerfile",)) == session_grant.Grant()
        assert calls == []

    def test_memoised_per_checkout(self, story_checkout, monkeypatch):
        root = story_checkout(repo="o/r", branch="feat/42-x")
        _write_grant(root, AUTH)
        real = session_grant._git
        calls = []

        def counting(*args):
            calls.append(args)
            return real(*args)

        monkeypatch.setattr(session_grant, "_git", counting)
        session_grant.grant(root, ("Dockerfile",))
        first = len(calls)
        session_grant.grant(root, ("Dockerfile", "k8s/x.yml"))
        assert first and len(calls) == first

    def test_no_network(self, story_checkout, monkeypatch):
        root = story_checkout(repo="o/r", branch="feat/42-x")
        _write_grant(root, AUTH)
        real_run = subprocess.run
        seen = []

        def spy(cmd, *a, **k):
            seen.append(cmd)
            return real_run(cmd, *a, **k)

        monkeypatch.setattr(session_grant.subprocess, "run", spy)
        session_grant.grant(root)
        assert seen and all(cmd[0] == "git" for cmd in seen)
        assert not any(w in ("fetch", "ls-remote", "pull") for cmd in seen for w in cmd)
