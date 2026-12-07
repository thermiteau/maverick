"""Scope-guard follow-ups: `watch` with a quoted script, and assignments
before a plain read."""

from __future__ import annotations

import pytest

from maverick.runtime_hooks import scope_guard as guard

from .hook_calls import asks_then_denies
from .hook_calls import bash_call as _bash

AUTH = ".maverick/" + "session-auth.json"


class TestWatchQuotedScript:
    """`watch` runs its words through `sh -c`: a quoted word is a script."""

    @pytest.mark.parametrize(
        "command",
        [
            "watch 'git push origin main'",
            "watch -n 5 'git push --force'",
            "watch -n5 -t 'git reset --hard'",
            "timeout 60 watch 'git push origin main'",
            "watch 'cd /tmp && git push --force'",
            "watch \"bash -c 'git push --force'\"",
        ],
    )
    def test_git_rules_read_the_script(self, command):
        asks_then_denies(guard, command)

    def test_gh_rules_read_the_script(self, gh_base):
        calls = gh_base("main")
        asks_then_denies(guard, "watch 'gh pr merge 1'")
        assert len(calls) == 1

    @pytest.mark.parametrize(
        "command",
        [
            "watch 'git status'",
            "watch -n 5 git status",
            "watch -n 5 'git log -1'",
            "watch -d 'git diff --stat'",
            "watch 'git push origin feat/42-x'",
        ],
    )
    def test_harmless_scripts_allow(self, command):
        assert guard.decide(_bash(command)).decision == guard.ALLOW, command

    @pytest.mark.parametrize("flag", ["-x", "--exec", "-tx"])
    def test_exec_runs_argv_not_a_script(self, flag):
        # With -x the quoted word is a program name, not a script.
        assert guard._watch_script(["watch", flag, "git push origin main"]) is None
        assert guard.decide(_bash(f"watch {flag} 'git status'")).decision == guard.ALLOW
        asks_then_denies(guard, f"watch {flag} git push --force")

    def test_not_watch(self):
        assert guard._watch_script(["timeout", "5", "git", "status"]) is None


class TestPlainReadAssignments:
    """An assignment anywhere in the peeled prefix is not a plain read."""

    @pytest.mark.parametrize(
        "command",
        [
            f"env LESSOPEN='|cp x %s' less {AUTH}",
            f"timeout 5 env X=y cat {AUTH}",
            f"sudo env A=1 head {AUTH}",
            f"X=1 cat {AUTH}",
        ],
    )
    def test_assignment_is_not_a_plain_read(self, command):
        verdict = guard.decide(_bash(command))
        assert verdict.decision == guard.DENY and verdict.always_deny, command

    @pytest.mark.parametrize(
        "command",
        [
            f"env cat {AUTH}",
            f"timeout 5 cat {AUTH}",
            f"env -i less {AUTH}",
            f"timeout --signal=KILL 5 cat {AUTH}",
            "nice cat .maverick/config.json",
        ],
    )
    def test_wrapped_reads_stay_plain(self, command):
        assert guard.decide(_bash(command)).decision == guard.ALLOW, command
