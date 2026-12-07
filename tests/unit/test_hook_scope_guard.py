"""Tests for the PreToolUse scope-guard hook.

The guard is the mechanical layer of mav-scope-boundaries: rule hits ask
in interactive sessions, deny in autonomous mode, and production patterns
deny everywhere. It must fail open on anything it does not understand.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from maverick.runtime_hooks import claims, pr_guard, scope_guard

from .hook_calls import asks_then_denies as _asks_then_denies
from .hook_calls import bash_call as _bash
from .hook_calls import claude_call as _claude
from .hook_calls import edit_call as _edit

#: The real lookup, before the autouse stub replaces it.
_REAL_GH_OUTPUT = pr_guard._gh_output


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, monkeypatch):
    """Keep the real ~/.maverick out of every test."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))


@pytest.fixture(scope="module")
def guard():
    return scope_guard


# ---------------------------------------------------------------------------
# Destructive git
# ---------------------------------------------------------------------------


class TestDestructiveGit:
    @pytest.mark.parametrize(
        "command",
        [
            "git push --force origin feat/x",
            "git push -f",
            "git push origin --force feat/x",
            "cd /tmp && git push --force",
            "GIT_TRACE=1 git push -f origin feat/x",
            "git -C /repo push --force",
            "git push --force-with-lease",
            "git push --mirror backup",
            "git push origin --delete old-branch",
            "git push origin :dead-branch",
            "git reset --hard HEAD~3",
            "git branch -D feature",
            "git clean -fd",
            "git checkout .",
            "git checkout -- .",
            "git restore .",
            "git filter-branch --tree-filter 'rm -f secrets'",
        ],
    )
    def test_hits(self, guard, command):
        verdict = guard.decide(_bash(command))
        assert verdict.decision == guard.ASK, command

    @pytest.mark.parametrize(
        "command",
        [
            "git push origin feat/42-export",
            "git push --force-if-includes-not-a-thing",  # not a recognized flag combo
            "git status",
            "git branch -d merged-branch",
            "git checkout feat/42",
            "git restore src/app.py",
            "git clean -n",
            "git log --oneline -5",
            "echo 'git push --force' > notes.md || true",  # not a git invocation
            "grep -r 'git reset --hard' docs/",
        ],
    )
    def test_safe_commands_pass(self, guard, command):
        verdict = guard.decide(_bash(command))
        # None of these are git invocations of a destructive form; infra/write
        # rules may still fire for redirects, so only assert not a git hit.
        assert "history" not in verdict.reason
        assert "irreversib" not in verdict.reason

    def test_compound_command_second_position(self, guard):
        verdict = guard.decide(_bash("make test && git push --force origin x"))
        assert verdict.decision == guard.ASK


class TestProtectedBranches:
    def test_commit_on_protected_branch(self, guard, monkeypatch):
        monkeypatch.setattr(guard, "_current_branch", lambda cwd: "main")
        verdict = guard.decide(_bash("git commit -m 'x'"))
        assert verdict.decision == guard.ASK
        assert "protected branch 'main'" in verdict.reason

    def test_commit_on_feature_branch(self, guard, monkeypatch):
        monkeypatch.setattr(guard, "_current_branch", lambda cwd: "feat/42-x")
        verdict = guard.decide(_bash("git commit -m 'x'"))
        assert verdict.decision == guard.ALLOW

    def test_push_refspec_targeting_protected(self, guard, monkeypatch):
        monkeypatch.setattr(guard, "_current_branch", lambda cwd: "feat/42-x")
        verdict = guard.decide(_bash("git push origin feat/42-x:stable"))
        assert verdict.decision == guard.ASK
        assert "stable" in verdict.reason

    def test_push_positional_protected(self, guard, monkeypatch):
        monkeypatch.setattr(guard, "_current_branch", lambda cwd: "feat/42-x")
        verdict = guard.decide(_bash("git push origin main"))
        assert verdict.decision == guard.ASK

    def test_custom_protected_list(self, guard, tmp_path, monkeypatch):
        (tmp_path / ".maverick").mkdir()
        (tmp_path / ".maverick" / "config.json").write_text(
            json.dumps({"scope_guards": {"protected_branches": ["develop"]}})
        )
        monkeypatch.setattr(guard, "_current_branch", lambda cwd: "develop")
        verdict = guard.decide(_bash("git commit -m x", cwd=str(tmp_path)))
        assert verdict.decision == guard.ASK
        # main is no longer protected when the project overrides the list
        monkeypatch.setattr(guard, "_current_branch", lambda cwd: "main")
        verdict = guard.decide(_bash("git commit -m x", cwd=str(tmp_path)))
        assert verdict.decision == guard.ALLOW


def _checkout(path: Path, branch: str) -> Path:
    """A real git repository at *path* with *branch* checked out."""
    path.mkdir(parents=True, exist_ok=True)

    def git(*args):
        subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "a")
    if branch != "main":
        git("checkout", "-q", "-b", branch)
    return path


class TestBranchAfterDirectoryChange:
    """#195: commit and push judge the branch where git runs, not the session's."""

    @pytest.fixture
    def dirs(self, tmp_path):
        session_main = _checkout(tmp_path / "on-main", "main")
        _checkout(session_main / "app", "feat/1-app")
        session_feat = _checkout(tmp_path / "on-feat", "feat/2-x")
        (session_feat / "sub").mkdir()
        _checkout(tmp_path / "other-main", "main")
        return session_main, session_feat

    @pytest.mark.parametrize(
        "command",
        [
            "cd app && git commit -m x",
            "cd app\ngit commit -m x",
            "cd ./app && git push",
            "pushd app && git commit -m x",
            "git -C app commit -m x",
            "cd app && timeout 5 git commit -m x",
            "if cd app; then git commit -m x; fi",
        ],
    )
    def test_feature_checkout_under_a_main_session_is_allowed(self, guard, dirs, command):
        session_main, _ = dirs
        assert guard.decide(_bash(command, cwd=str(session_main))).decision == guard.ALLOW

    @pytest.mark.parametrize(
        "command",
        [
            "cd ../other-main && git commit -m x",
            "cd {root}/other-main && git commit -m x",
            "cd ../other-main && git push",
            "cd ../other-main && git push origin HEAD",
            "cd ../other-main && git push origin $BRANCH",  # no literal destination
            "pushd ../other-main && pushd ../on-feat; popd && git commit -m x",  # back on main
            'cd sub && cd "$(git rev-parse --show-toplevel)/../other-main" && git commit -m x',
            "pushd ../other-main && git commit -m x",
            "pushd ../other-main >/dev/null 2>&1 && git commit -m x",
            "make build && cd ../other-main && git commit -m x",
            "cd ../other-main || exit 1; git commit -m x",
            "git -C ../other-main commit -m x",
            "git -C {root}/other-main push",
            "cd ../other-main; timeout 5 git commit -m x",
            'cd ../other-main && echo "$(git commit -m x)"',
            "bash -c 'cd ../other-main && git commit -m x'",
            'echo "$(cd ../other-main && git commit -m x)"',
        ],
    )
    def test_main_checkout_under_a_feature_session_asks(self, guard, dirs, tmp_path, command):
        _, session_feat = dirs
        call = _bash(command.format(root=tmp_path), cwd=str(session_feat))
        verdict = guard.decide(call)
        assert verdict.decision == guard.ASK, command
        resolved = guard.resolve(verdict, call, env={"MAVERICK_AUTONOMOUS": "1"})
        assert resolved.decision == guard.DENY, command

    @pytest.mark.parametrize(
        "command",
        [
            "cd $REPO && git commit -m x",
            "cd - && git commit -m x",
            "cd && git commit -m x",
            "popd && git commit -m x",
            "cd no-such-dir && git commit -m x",
            "cd $REPO && git push",
            "cd $REPO && git push origin",
            "cd $REPO && git push origin HEAD",
            "env -C ../other-main git commit -m x",
            "git -C $REPO commit -m x",
            "cd $REPO 'unbalanced && git commit -m x",
            'cd "$DIR" && git push origin "$BRANCH"',  # unknown directory and refspec
            # A cd that may not move the next command's shell (#205 review).
            "false || cd ../other-main; git commit -m x",
            "cd ../other-main | cat; git commit -m x",
            "cd ../other-main & git commit -m x",
            "pushd ../other-main | cat; git commit -m x",
            # Stack options and rotations are not emulated (#205 second review).
            "popd -n && git commit -m x",
            "pushd -n ../other-main && git commit -m x",
            "pushd +1 && git commit -m x",
            "popd +1 && git commit -m x",
            # A cd that ran only if an earlier command passed.
            "make build && cd ../other-main; git commit -m x",
            # The operator before a newline still counts.
            "cd ../other-main &\ngit commit -m x",
            "false ||\ncd ../other-main; git commit -m x",
            "cd ../other-main |\ncat; git commit -m x",
            # The whole and-or list runs in the background.
            "cd ../other-main && make build & git commit -m x",
        ],
    )
    def test_unresolvable_directory_asks_for_commit_and_bare_push(self, guard, dirs, command):
        _, session_feat = dirs
        verdict = guard.decide(_bash(command, cwd=str(session_feat)))
        assert verdict.decision == guard.ASK, command
        assert "directory change" in verdict.reason, command

    @pytest.mark.parametrize(
        "command",
        [
            "cd $REPO && git push origin feat/2-x",  # an explicit refspec says what is pushed
            "cd $REPO && git status && git log --oneline",
            "(cd ../other-main && git status) && git commit -m x",  # the cd ends with the subshell
            "(cd ../other-main); (git commit -m x)",
            "cd ../other-main && cd ../on-feat && git commit -m x",
            "cd ../other-main && git push origin feat/2-x",  # a literal, unprotected destination
            "git -C ../other-main push origin HEAD:feat/2-x",
            "cd $REPO && git push origin refs/heads/feat/2-x",
            "pushd ../other-main >/dev/null && git status && popd && git commit -m x",
            "pushd ../other-main && pushd ../on-feat && git commit -m x",
            'cd sub && cd "$(git rev-parse --show-toplevel)" && git commit -m x',
            "cd sub && cd $(git rev-parse --show-toplevel) && git commit -m x",
            "cd sub && cd `git rev-parse --show-toplevel` && git commit -m x",
            "pushd sub >/dev/null && make build && popd >/dev/null && git commit -m x",
            "cd sub &&\ngit commit -m x",
            "make build && cd sub && git commit -m x",
            "cd sub || exit 1; git commit -m x",
            "cd sub && cd .. && git commit -m x",
        ],
    )
    def test_unaffected_forms_stay_allowed(self, guard, dirs, command):
        _, session_feat = dirs
        assert guard.decide(_bash(command, cwd=str(session_feat))).decision == guard.ALLOW, command


#: The accidental forms of #193: a git command behind a wrapper, keyword,
#: substitution or continuation line.
_WRAPPED_PUSHES = [
    "timeout 5 git push {ref}",
    "timeout -s KILL 5 git push {ref}",
    "nice git push {ref}",
    "nice -n 5 git push {ref}",
    "xargs git push {ref}",
    "exec git push {ref}",
    "stdbuf -oL git push {ref}",
    "watch -n 5 git push {ref}",
    "! git push {ref}",
    "{{ git push {ref}; }}",
    "if make test; then git push {ref}; fi",
    "for r in origin; do git push {ref}; done",
    "while false; do :; done && git push {ref}",
    'echo "$(git push {ref})"',
    '"$(git push {ref})"',
    "x=`git push {ref}`",
    "git push \\\n{ref}",
    "git \\\n  push {ref}",
    "if sudo git push {ref}; then :; fi",
]


class TestGitBehindWrappers:
    """#193: wrapped git commands reach the same structured rules."""

    @pytest.fixture(autouse=True)
    def _feature_branch(self, guard, monkeypatch):
        monkeypatch.setattr(guard, "_current_branch", lambda cwd: "feat/1-x")

    @pytest.mark.parametrize("form", _WRAPPED_PUSHES)
    def test_push_to_protected_branch_asks_then_denies(self, guard, form):
        _asks_then_denies(guard, form.format(ref="origin main"))
        _asks_then_denies(guard, form.format(ref="origin feat/1-x:main"))

    @pytest.mark.parametrize("form", _WRAPPED_PUSHES)
    def test_push_of_a_feature_branch_is_allowed(self, guard, form):
        command = form.format(ref="origin feat/1-x")
        assert guard.decide(_bash(command)).decision == guard.ALLOW, command

    @pytest.mark.parametrize(
        "command",
        [
            "git reset \\\n--hard HEAD~1",
            "git push \\\n--force origin feat/1-x",
            "timeout 5 git reset --hard HEAD~1",
            "if true; then git branch -D feat/old; fi",
            "! git clean -fd",
            '{ git checkout .; }',
            'echo "$(git restore .)"',
            "nice git filter-branch --tree-filter 'rm -f x'",
            "xargs git push --force origin feat/1-x",
            "echo main | xargs git push origin",  # xargs supplies the refspec
        ],
    )
    def test_destructive_forms_ask_then_deny(self, guard, command):
        _asks_then_denies(guard, command)

    @pytest.mark.parametrize(
        "command",
        [
            "timeout 5 git status",
            "xargs git log",
            "git log \\\n  --oneline",
            'git commit -m "git push later"',
            'echo "git push origin main"',
            'grep -r "git push" docs/',
            "grep -rn 'git reset --hard' docs/",
            "if git diff --quiet; then echo clean; fi",
            "for f in $(git ls-files); do echo $f; done",
            "git log --oneline | head",
            "git ls-files -m | xargs git add",
            "nice git gc",
            'echo "$(git rev-parse --abbrev-ref HEAD)"',
            "git commit -F - <<'EOF'\nfix: guard (#193)\n\nRun git push origin main and\n"
            "git reset --hard HEAD~1 only by hand.\nEOF",
            "git commit -F - <<'EOF'\ndon't git push origin main\ngit branch -D x\nEOF",
            'git commit -m "$(cat <<\'EOF\'\nfix: x\n\ngit push origin main\n'
            'git reset --hard\nEOF\n)"',
        ],
    )
    def test_routine_work_stays_allowed(self, guard, command):
        assert guard.decide(_bash(command)).decision == guard.ALLOW, command


class TestCheckoutOntoProtectedPaths:
    """#171 (accidental form): copying a file from a ref over a protected path
    gets the verdict an edit to that path gets."""

    @pytest.mark.parametrize(
        ("command", "target"),
        [
            ("git checkout main -- .github/workflows/ci.yml", ".github/workflows/ci.yml"),
            ("git checkout origin/main -- src/app.py Dockerfile", "Dockerfile"),
            ("git restore --source main -- infra/main.tf", "infra/main.tf"),
            ("git restore --source=HEAD~1 Dockerfile", "Dockerfile"),
            ("git restore -s main --worktree --staged docker-compose.yml", "docker-compose.yml"),
            # Without `--` (#205 review): every operand after the ref is a path.
            ("git checkout origin/main Dockerfile", "Dockerfile"),
            ("git checkout main .github/workflows/ci.yml", ".github/workflows/ci.yml"),
            ("git checkout HEAD~1 src/app.py infra/main.tf", "infra/main.tf"),
            # Behind a wrapper or keyword, or in a substitution, as the git rules see it.
            ("timeout 5 git checkout main -- Dockerfile", "Dockerfile"),
            ("if true; then git checkout main -- Dockerfile; fi", "Dockerfile"),
            ('echo "$(git restore --source main Dockerfile)"', "Dockerfile"),
            ("git checkout main \\\n  -- Dockerfile", "Dockerfile"),
        ],
    )
    def test_infra_paths_ask_like_an_edit(self, guard, command, target):
        verdict = guard.decide(_bash(command))
        assert verdict.decision == guard.ASK, command
        assert repr(target) in verdict.reason
        assert guard.decide(_edit(target)).decision == guard.ASK

    def test_guard_config_asks_like_an_edit(self, guard):
        config = ".maverick/" + "config.json"
        assert guard.decide(_bash(f"git checkout main -- {config}")).decision == guard.ASK
        assert guard.decide(_edit(config)).decision == guard.ASK

    def test_session_auth_is_denied_like_an_edit(self, guard):
        grant = ".maverick/" + "session-auth.json"
        verdict = guard.decide(_bash(f"git restore --source main -- {grant}"))
        assert verdict.decision == guard.DENY and verdict.always_deny
        assert guard.decide(_edit(grant)).decision == guard.DENY

    @pytest.mark.parametrize(
        "command",
        [
            "git checkout main -- src/app.py",
            "git checkout feat/1-x",
            "git checkout -- Dockerfile",  # from the index: not a ref copied over
            "git restore Dockerfile",
            "git restore --source main --staged Dockerfile",  # the index only
            "git checkout main",
            "git checkout -b feat/y",
            "git checkout -b feat/y origin/main",  # a start point, not a path
            "git checkout -B feat/y main",
            "git checkout --orphan gh-pages main",
            "timeout 5 git checkout main -- src/app.py",
            'echo "$(git checkout feat/1-x)"',
        ],
    )
    def test_other_forms_are_unchanged(self, guard, command):
        assert guard.decide(_bash(command)).decision == guard.ALLOW, command


class TestPushDestinations:
    """#205 review: a refspec is judged by its destination, wherever git runs."""

    @pytest.mark.parametrize("branch", ["feat/1-x", "main"])
    @pytest.mark.parametrize(
        "command",
        [
            "git push origin HEAD:main",
            "git push origin feat/1-x:refs/heads/main",
            "git push origin refs/heads/main",
            "git push origin @:refs/heads/stable",
            "cd $REPO && git push origin HEAD:main",
            "cd $REPO && git push origin feat/1-x:refs/heads/main",
            "git push origin +feat/1-x",  # a force push
            "git push origin +feat/1-x:feat/1-x",
            "git push -o ci.skip origin main",
            "git push origin feat/1-x:heads/main",
            "git push origin heads/main",
        ],
    )
    def test_protected_or_forced_destination_asks(self, guard, monkeypatch, branch, command):
        monkeypatch.setattr(guard, "_current_branch", lambda cwd: branch)
        _asks_then_denies(guard, command)

    @pytest.mark.parametrize(
        "command",
        [
            "git push origin feat/1-x",
            "git push -u origin feat/1-x",
            "git push origin HEAD:feat/1-x",
            "git push origin refs/heads/feat/1-x",
            "git push -o ci.skip origin feat/1-x",
            "cd $REPO && git push origin feat/1-x",
            "git push origin heads/feat/1-x",
        ],
    )
    def test_literal_unprotected_destination_is_allowed_from_main(
        self, guard, monkeypatch, command
    ):
        # Pushing feat/1-x does not write main, even with main checked out.
        monkeypatch.setattr(guard, "_current_branch", lambda cwd: "main")
        assert guard.decide(_bash(command)).decision == guard.ALLOW, command

    @pytest.mark.parametrize(
        "command",
        ["git push", "git push origin", "git push origin HEAD", "git push origin $BRANCH",
         "git push -u origin @"],
    )
    def test_current_branch_still_decides_without_a_literal_destination(
        self, guard, monkeypatch, command
    ):
        monkeypatch.setattr(guard, "_current_branch", lambda cwd: "main")
        _asks_then_denies(guard, command)
        monkeypatch.setattr(guard, "_current_branch", lambda cwd: "feat/1-x")
        assert guard.decide(_bash(command)).decision == guard.ALLOW, command


class TestWrappedCopies:
    """#205 second review: a wrapped copy is judged like a plain one."""

    @pytest.mark.parametrize(
        "command",
        ["cp Dockerfile /tmp/x", "timeout 5 cp Dockerfile /tmp/x", "nice cp Dockerfile /tmp/x",
         "stdbuf -oL cp Dockerfile /tmp/x", "if true; then cp Dockerfile /tmp/x; fi"],
    )
    def test_reading_an_infra_file_is_allowed(self, guard, command):
        assert guard.decide(_bash(command)).decision == guard.ALLOW, command

    @pytest.mark.parametrize(
        "command",
        ["timeout 5 cp /tmp/x Dockerfile", "nice cp /tmp/x .github/workflows/ci.yml",
         "xargs cp Dockerfile"],  # xargs appends the destination
    )
    def test_writing_an_infra_file_asks(self, guard, command):
        _asks_then_denies(guard, command)


#: Wrappers and keywords every rule must see through the same way.
_PARITY_WRAPPERS = [
    "timeout 5 {c}", "timeout -k 3 60 {c}", "nice {c}", "nice -n 5 {c}", "stdbuf -oL {c}",
    "exec {c}", "watch -n 5 {c}", "xargs {c}", "sudo {c}", "env FOO=1 {c}", "time {c}",
    "nohup {c}", "command {c}", "if true; then {c}; fi", "! {c}", "{{ {c}; }}",
    "sudo timeout 5 {c}", "timeout 5 nice {c}",
]
_PARITY_INNER = [
    "cp x Dockerfile", "cp Dockerfile /tmp/x", "rm .github/workflows/ci.yml", "tee Dockerfile",
    "cat Dockerfile", "make test", "bash deploy.sh",
    "bash -c 'cp x Dockerfile'", "bash -c 'make test'", "bash -c 'cat Dockerfile'",
    "eval 'cp x Dockerfile'", "sh -c 'git push origin main'", "bash -c 'git reset --hard'",
    "git push origin main", "git push origin feat/1-x", "git reset --hard", "git status",
    "git checkout main -- Dockerfile", "cat .maverick/config.json",
    "sed -i s/a/b/ .maverick/config.json",
]
_RANK = {scope_guard.ALLOW: 0, scope_guard.ASK: 1, scope_guard.DENY: 2}


class TestWrapperParity:
    """#205 security review: a wrapper peeled for one rule is peeled for all,
    so a wrapped command is judged like the plain one, or more strictly."""

    @pytest.fixture(autouse=True)
    def _feature_branch(self, guard, monkeypatch):
        monkeypatch.setattr(guard, "_current_branch", lambda cwd: "feat/1-x")

    @pytest.mark.parametrize("inner", _PARITY_INNER)
    @pytest.mark.parametrize("wrapper", _PARITY_WRAPPERS)
    def test_wrapped_is_never_looser(self, guard, wrapper, inner):
        plain = guard.decide(_bash(inner)).decision
        wrapped = guard.decide(_bash(wrapper.format(c=inner))).decision
        assert _RANK[wrapped] >= _RANK[plain], (wrapper, inner)

    @pytest.mark.parametrize(
        "wrapper",
        ["timeout 5 {c}", "nice {c}", "stdbuf -oL {c}", "exec {c}", "sudo {c}",
         "timeout 5 nice {c}", "! {c}"],
    )
    @pytest.mark.parametrize(
        "inner",
        ["cp x Dockerfile", "cp Dockerfile /tmp/x", "bash -c 'cp x .github/workflows/ci.yml'",
         "bash -c 'make test'", "bash -c 'cat Dockerfile'", "eval 'cp x Dockerfile'",
         "bash -c 'git reset --hard'", "git push origin main", "git status"],
    )
    def test_transparent_wrappers_match_exactly(self, guard, wrapper, inner):
        plain = guard.decide(_bash(inner)).decision
        assert guard.decide(_bash(wrapper.format(c=inner))).decision == plain, (wrapper, inner)

    @pytest.mark.parametrize(
        "command",
        [
            "timeout 60 bash -c 'cp x Dockerfile'",
            "nice sh -c 'cp x .github/workflows/ci.yml'",
            "exec bash -c 'rm Dockerfile'",
            "timeout 5 eval 'cp x Dockerfile'",
            "timeout 60 bash -c 'git push origin main'",
            "timeout 5 bash -c 'git reset --hard'",
            "watch 'cp x Dockerfile'",  # watch runs its words through sh -c
            "watch -n 5 'rm .github/workflows/ci.yml'",
            "watch git push origin main",
        ],
    )
    def test_wrapped_nested_writes_ask(self, guard, command):
        _asks_then_denies(guard, command)

    @pytest.mark.parametrize(
        "command",
        ["timeout 60 bash -c 'make test'", "timeout 60 bash -c 'cat Dockerfile'",
         "nice sh -c 'git status'", "watch -n 5 git status", "watch -n 5 'git log -1'"],
    )
    def test_wrapped_harmless_commands_allow(self, guard, command):
        assert guard.decide(_bash(command)).decision == guard.ALLOW, command


class TestRestoreStagedOnly:
    """#205 review: unstaging everything writes only the index."""

    @pytest.mark.parametrize(
        "command",
        ["git restore --staged .", "git restore -S .", "git restore --staged -- .",
         "git restore --source HEAD --staged -q .", "git restore -sHEAD -S --quiet ."],
    )
    def test_unstage_all_is_allowed(self, guard, command):
        assert guard.decide(_bash(command)).decision == guard.ALLOW, command

    @pytest.mark.parametrize(
        "command",
        ["git restore .", "git checkout .", "git restore --staged --worktree .",
         "git restore -SW .", "git checkout -- .",
         # git takes abbreviations: only the exact index-only options count.
         "git restore --work --staged .", "git restore --stag .", "git restore --staged -p ."],
    )
    def test_working_tree_discards_still_ask(self, guard, command):
        _asks_then_denies(guard, command)


class TestPullRequestsIntoProtectedBranches:
    """#187: merging into a protected branch is gated like pushing to it."""

    @pytest.mark.parametrize(
        "command",
        [
            "gh pr merge 42 --squash",
            "gh pr merge https://github.com/o/r/pull/42 --merge --delete-branch",
            "gh pr merge feat/42-x -R o/r --auto --squash",
            "gh pr merge",
            "gh api -X PUT repos/o/r/pulls/42/merge",
            "gh api --method=PUT /repos/{owner}/{repo}/pulls/42/merge -f merge_method=squash",
            "gh api repos/o/r/pulls/42/merge -f merge_method=squash",
            "make test && gh pr merge 42",
            "bash -c 'gh pr merge 42 --squash'",
        ],
    )
    def test_merge_into_protected_base_asks(self, guard, gh_base, command):
        calls = gh_base("main")
        verdict = guard.decide(_bash(command))
        assert verdict.decision == guard.ASK, command
        assert "protected branch 'main'" in verdict.reason
        assert len(calls) == 1

    @pytest.mark.parametrize(
        "command",
        [
            "gh pr merge 42 --squash",
            "gh api -X PUT repos/o/r/pulls/42/merge",
        ],
    )
    def test_merge_into_unprotected_base_allowed_with_one_call(
        self, guard, gh_base, command
    ):
        calls = gh_base("develop")
        verdict = guard.decide(_bash(command))
        assert verdict.decision == guard.ALLOW, command
        assert len(calls) == 1

    def test_merge_resolves_the_named_pull_request(self, guard, gh_base):
        calls = gh_base("develop")
        guard.decide(_bash("gh pr merge 42 -R o/r --squash"))
        assert calls == [
            ["pr", "view", "-R", "o/r", "--json", "baseRefName", "--jq", ".baseRefName", "--", "42"]
        ]
        calls.clear()
        guard.decide(_bash("gh api -X PUT repos/o/r/pulls/42/merge"))
        assert calls == [["api", "repos/o/r/pulls/42", "--jq", ".base.ref"]]

    @pytest.mark.parametrize(
        "command",
        [
            "gh pr merge 42 --squash",
            "gh api -X PUT repos/o/r/pulls/42/merge",
            "gh pr create --title x --body y",
        ],
    )
    def test_unresolvable_base_is_refused(self, guard, command):
        # The autouse stub answers None, as a network error or no PR would.
        verdict = guard.decide(_bash(command))
        assert verdict.decision == guard.ASK, command
        assert "cannot resolve the base branch" in verdict.reason

    @pytest.mark.parametrize(
        "command",
        [
            "gh pr merge $PR --squash",
            "cd elsewhere && gh pr merge 42",
            "gh api -X PUT repos/{owner}/{repo}/pulls/$N/merge",
        ],
    )
    def test_unknown_target_fails_closed_without_a_call(self, guard, gh_base, command):
        calls = gh_base("develop")
        verdict = guard.decide(_bash(command))
        assert verdict.decision == guard.ASK, command
        assert calls == []

    @pytest.mark.parametrize(
        "command",
        [
            "gh pr create --base main --title x --body y",
            "gh pr create -B stable --fill",
            "gh pr create --base=master --fill",
        ],
    )
    def test_create_into_protected_base_asks_without_a_call(
        self, guard, gh_base, command
    ):
        calls = gh_base("develop")
        verdict = guard.decide(_bash(command))
        assert verdict.decision == guard.ASK, command
        assert "gh pr create targets protected branch" in verdict.reason
        assert calls == []

    def test_create_into_unprotected_base_allowed(self, guard, gh_base):
        calls = gh_base("main")
        verdict = guard.decide(_bash("gh pr create --base develop --fill"))
        assert verdict.decision == guard.ALLOW
        assert calls == []

    def test_create_without_base_resolves_default_branch(self, guard, gh_base):
        calls = gh_base(lambda args: "stable")
        verdict = guard.decide(_bash("gh pr create --fill"))
        assert verdict.decision == guard.ASK
        assert calls == [
            ["repo", "view", "--json", "defaultBranchRef", "--jq", ".defaultBranchRef.name"]
        ]

    @pytest.mark.parametrize(
        "command",
        [
            "gh pr view 42",
            "gh pr merge 42 --disable-auto",
            "gh api repos/o/r/pulls/42/merge",  # GET: is it merged?
            "gh api repos/o/r/pulls/42",
            "gh pr list --base main",
        ],
    )
    def test_reads_pass_without_a_call(self, guard, gh_base, command):
        calls = gh_base("main")
        assert guard.decide(_bash(command)).decision == guard.ALLOW, command
        assert calls == []

    def test_project_protected_list_applies(self, guard, gh_base, tmp_path):
        (tmp_path / ".maverick").mkdir()
        (tmp_path / ".maverick" / "config.json").write_text(
            json.dumps({"scope_guards": {"protected_branches": ["staging", "demo"]}})
        )
        gh_base("staging")
        verdict = guard.decide(_bash("gh pr merge 7", cwd=str(tmp_path)))
        assert verdict.decision == guard.ASK
        gh_base("main")
        verdict = guard.decide(_bash("gh pr merge 7", cwd=str(tmp_path)))
        assert verdict.decision == guard.ALLOW

    def test_autonomous_merge_into_protected_is_denied(self, guard, gh_base):
        gh_base("main")
        call = _bash("gh pr merge 42 --squash")
        resolved = guard.resolve(guard.decide(call), call, env={"MAVERICK_AUTONOMOUS": "1"})
        assert resolved.decision == guard.DENY
        assert "autonomous" in resolved.reason

    def test_infra_grant_does_not_unlock_a_protected_merge(self, guard, gh_base, tmp_path):
        (tmp_path / ".maverick").mkdir()
        (tmp_path / ".maverick" / "session-auth.json").write_text(
            json.dumps({"scopes": ["infra"]})
        )
        gh_base("main")
        call = _bash("gh pr merge 42", cwd=str(tmp_path))
        resolved = guard.resolve(guard.decide(call), call, env={"MAVERICK_AUTONOMOUS": "1"})
        assert resolved.decision == guard.DENY


class TestPullRequestFlagSpellings:
    """#187 review: every spelling pflag accepts is read, and doubt asks."""

    @pytest.mark.parametrize(
        "command",
        [
            "gh -R o/r pr merge 1",
            "gh --repo o/r pr merge 1",
            "gh --repo=o/r pr merge 1",
            "gh pr -R o/r merge 1",
            "gh pr --repo o/r merge 1",
            "gh pr -Ro/r merge 1",
            "gh pr merge 1 -Ro/r",
            "gh pr merge 1 -R=o/r",
            "gh pr merge --auto --squash 1",
            "gh pr merge 1 -ds",
        ],
    )
    def test_merge_spellings_resolve_and_ask(self, guard, gh_base, command):
        calls = gh_base("main")
        verdict = guard.decide(_bash(command))
        assert verdict.decision == guard.ASK, command
        assert "protected branch 'main'" in verdict.reason
        assert len(calls) == 1

    def test_global_repo_is_carried_into_the_lookup(self, guard, gh_base):
        calls = gh_base("develop")
        assert guard.decide(_bash("gh -R o/r pr merge 1")).decision == guard.ALLOW
        assert calls == [
            ["pr", "view", "-R", "o/r", "--json", "baseRefName", "--jq", ".baseRefName", "--", "1"]
        ]

    @pytest.mark.parametrize(
        "command",
        [
            "gh -R o/r pr create -B main --fill",
            "gh --repo o/r pr create --base main",
            "gh pr -R o/r create -B main",
            "gh pr create -Bmain --fill",
            "gh pr create -B=main --fill",
            "gh pr create -dB main",
            "gh pr edit 5 --base main",
            "gh pr edit 5 -Bmain",
            "gh pr -R o/r edit 5 -B=main",
        ],
    )
    def test_create_and_edit_spellings_ask_without_a_call(self, guard, gh_base, command):
        calls = gh_base("develop")
        verdict = guard.decide(_bash(command))
        assert verdict.decision == guard.ASK, command
        assert "protected branch 'main'" in verdict.reason
        assert calls == []

    @pytest.mark.parametrize(
        "command",
        [
            "gh pr create --base develop --base main",
            "gh pr create -B",
            "gh pr merge 1 -R o/r --repo x/y",
            "gh -R o/r pr merge 1 -R x/y",
            "gh pr merge 1 --repoo o/r",
            "gh pr merge 1 --unknown-flag",
            "gh pr merge 1 2",
            "gh --bogus pr merge 1",
            "gh pr edit 5 --base",
            "gh api -X PUT repos/o/r/pulls/1/merge --hostname a.com --hostname b.com",
            "gh api repos/o/r/pulls/1/merge -X PUT -X GET",
        ],
    )
    def test_unreadable_or_ambiguous_flags_ask(self, guard, gh_base, command):
        calls = gh_base("develop")
        verdict = guard.decide(_bash(command))
        assert verdict.decision == guard.ASK, command
        assert calls == []

    @pytest.mark.parametrize(
        "command",
        [
            "gh api -XPUT repos/o/r/pulls/1/merge",
            "gh api -X=PUT repos/o/r/pulls/1/merge",
            "gh --hostname ghe.example.com api -X PUT repos/o/r/pulls/1/merge",
        ],
    )
    def test_api_spellings_resolve(self, guard, gh_base, command):
        calls = gh_base("main")
        assert guard.decide(_bash(command)).decision == guard.ASK, command
        assert len(calls) == 1

    def test_api_hostname_is_carried_into_the_lookup(self, guard, gh_base):
        calls = gh_base("develop")
        guard.decide(_bash("gh api --hostname ghe.example.com -X PUT repos/o/r/pulls/1/merge"))
        assert calls == [
            ["api", "repos/o/r/pulls/1", "--hostname", "ghe.example.com", "--jq", ".base.ref"]
        ]


class TestPullRequestWorkingDirectoryAndEnv:
    @pytest.mark.parametrize(
        "command",
        [
            "env -C ../other gh pr merge 1",
            "env --chdir=../other gh pr merge 1",
            "env -C../other gh pr merge 1",
            "sudo -D /other gh pr merge 1",
            "sudo --chdir=/other gh pr merge 1",
            "env -C ../other gh pr create --fill",
            "env -C ../other gh api -X PUT repos/{owner}/{repo}/pulls/1/merge",
        ],
    )
    def test_hidden_chdir_fails_closed_without_a_call(self, guard, gh_base, command):
        calls = gh_base("develop")
        verdict = guard.decide(_bash(command))
        assert verdict.decision == guard.ASK, command
        assert calls == []

    def test_hidden_chdir_with_explicit_repo_still_resolves(self, guard, gh_base):
        calls = gh_base("develop")
        assert guard.decide(_bash("env -C ../x gh pr merge 1 -R o/r")).decision == guard.ALLOW
        assert len(calls) == 1

    @pytest.mark.parametrize(
        "assignment",
        [
            "PATH=/tmp/evil",
            "LD_PRELOAD=/tmp/x.so",
            "GH_CONFIG_DIR=/tmp/cfg",
            "GH_TOKEN=abc",
            "GITHUB_TOKEN=abc",
            "GH_ENTERPRISE_TOKEN=abc",
            "GIT_DIR=/tmp/g",
            "GIT_WORK_TREE=/tmp/w",
            "HOME=/tmp/h",
            "GH_REPO='o/r;rm'",
            "GH_HOST=a/b",
        ],
    )
    def test_unsafe_inline_env_skips_the_lookup(self, guard, gh_base, assignment):
        calls = gh_base("develop")
        verdict = guard.decide(_bash(f"{assignment} gh pr merge 1"))
        assert verdict.decision == guard.ASK, assignment
        assert calls == []

    def test_only_validated_gh_repo_and_host_reach_the_lookup(self, guard, monkeypatch):
        seen = []
        monkeypatch.setattr(
            pr_guard, "_gh_output", lambda cwd, args, extra_env: seen.append(extra_env) or "develop"
        )
        verdict = guard.decide(_bash("GH_REPO=o/r GH_HOST=github.com FOO=1 gh pr merge 1"))
        assert verdict.decision == guard.ALLOW
        assert seen == [{"GH_REPO": "o/r", "GH_HOST": "github.com"}]

    def test_lookup_runs_the_resolved_binary_with_the_hooks_env(self, monkeypatch, tmp_path):
        captured = {}

        def fake_run(argv, **kwargs):
            captured["argv"] = argv
            captured["env"] = kwargs["env"]
            return subprocess.CompletedProcess(argv, 0, stdout="main\n", stderr="")

        monkeypatch.setattr(pr_guard, "_GH_BINARY", ["/opt/bin/gh"])
        monkeypatch.setattr(pr_guard.subprocess, "run", fake_run)
        monkeypatch.setenv("PATH", "/usr/bin")
        out = _REAL_GH_OUTPUT(tmp_path, ["pr", "view"], {"GH_REPO": "o/r"})
        assert out == "main"
        assert captured["argv"][0] == "/opt/bin/gh"
        assert captured["env"]["PATH"] == "/usr/bin"
        assert captured["env"]["GH_REPO"] == "o/r"

    def test_missing_gh_binary_fails_closed(self, guard, monkeypatch):
        monkeypatch.setattr(pr_guard, "_GH_BINARY", [None])
        assert _REAL_GH_OUTPUT(Path("."), ["pr", "view"], {}) is None


class TestPullRequestRuleFailsClosed:
    def test_internal_error_asks(self, guard, monkeypatch):
        def boom(*args, **kwargs):
            raise RuntimeError("bug")

        monkeypatch.setattr(pr_guard, "_reason", boom)
        verdict = guard.decide(_bash("gh pr merge 1"))
        assert verdict.decision == guard.ASK
        assert "cannot fully read" in verdict.reason

    def test_config_walk_survives_a_symlink_loop(self, guard, monkeypatch, tmp_path):
        def loop(self, strict=False):
            raise RuntimeError("Symlink loop")

        monkeypatch.setattr(scope_guard.Path, "resolve", loop)
        assert guard._project_config_path(tmp_path) == tmp_path / ".maverick" / "config.json"


class TestPullRequestLiteralOrAsk:
    """#187 round 3: anything about a PR merge the guard cannot read literally asks."""

    @pytest.mark.parametrize(
        "command",
        [
            # Non-literal command path.
            "gh pr $VERB 1",
            "gh pr $'merge' 1",
            "gh $CMD merge 1",
            "gh pr {merge,view} 1",
            # Non-literal values the decision depends on.
            "gh pr create -B {main,x} --fill",
            "gh pr create --base {main,develop}",
            "gh pr edit 5 --base $BASE",
            'gh pr merge "$URL"',
            "gh pr merge 1 -R $REPO",
            'gh api -X PUT "repos/$REPO/pulls/$PR/merge"',
            "gh api -X $METHOD repos/o/r/pulls/1/merge",
            'gh api graphql -f query="$Q"',
            'gh api graphql -F query="$(cat f)"',
            "gh api -X PUT repos/o/r/pulls/*/merge",
        ],
    )
    def test_non_literal_asks_without_a_call(self, guard, gh_base, command):
        calls = gh_base("develop")
        _asks_then_denies(guard, command)
        assert calls == []

    @pytest.mark.parametrize(
        "command",
        [
            "gh api -X PATCH repos/o/r/pulls/5 -f base=develop -f base=main",
            "gh api -X PATCH repos/o/r/pulls/5 -f base=main -F base[]=develop",
            "gh api -X PATCH repos/o/r/pulls/5 -f 'base[]=main'",
            "gh api repos/o/r/pulls -f head=feat/x -f base=main",
            "gh api repos/o/r/pulls -f head=feat/x",
            "gh api repos/o/r/pulls --input pr.json",
        ],
    )
    def test_base_fields_ask(self, guard, gh_base, command):
        calls = gh_base("develop")
        _asks_then_denies(guard, command)
        assert calls == []

    def test_create_pr_via_api_into_unprotected_base_allowed(self, guard, gh_base):
        calls = gh_base("main")
        verdict = guard.decide(_bash("gh api repos/o/r/pulls -f head=feat/x -f base=develop"))
        assert verdict.decision == guard.ALLOW
        assert calls == []

    @pytest.mark.parametrize(
        "endpoint",
        [
            "graphql",
            "/graphql",
            "api/graphql",
            "/api/graphql",
            "https://api.github.com/graphql",
            "https://ghe.example.com/api/graphql",
            "graphql?x=1",
        ],
    )
    @pytest.mark.parametrize(
        "mutation",
        [
            "mergePullRequest", "enablePullRequestAutoMerge", "updatePullRequest",
            "enqueuePullRequest", "mergeBranch", "createCommitOnBranch", "updateRef",
            "updateRefs", "createRef",
        ],
    )
    def test_graphql_mutations_in_every_spelling_ask(self, guard, gh_base, endpoint, mutation):
        calls = gh_base("develop")
        _asks_then_denies(
            guard, f"gh api {endpoint} -f query='mutation {{ {mutation}(input: {{}}) {{ x }} }}'"
        )
        assert calls == []

    @pytest.mark.parametrize(
        "command",
        [
            "gh api repos/o/r/merges -f base=main -f head=feat/x",
            "gh api -X POST /repos/o/r/merges -f base=develop -f head=x",
            "gh api repos/o/r/git/refs -f ref=refs/heads/main -f sha=abc",
            "gh api repos/o/r/git/refs -f sha=abc",
            "gh api -X PATCH repos/o/r/git/refs/heads/main -f sha=abc -F force=true",
            "gh api -X DELETE repos/o/r/git/refs/heads/stable",
            "gh api -X PUT repos/o/r/branches/main/protection --input p.json",
            "gh api -X POST repos/o/r/branches/main/rename -f new_name=x",
            "gh api -X PUT https://api.github.com/repos/o/r/merges",
            "gh api -X PUT 'https://x.example.com/https://y/repos/o/r/pulls/1/merge'",
        ],
    )
    def test_branch_writes_ask(self, guard, gh_base, command):
        gh_base("develop")
        _asks_then_denies(guard, command)

    @pytest.mark.parametrize(
        "command",
        [
            "gh api repos/o/r/git/refs -f ref=refs/heads/feat/x -f sha=abc",
            "gh api repos/o/r/git/refs -f ref=refs/tags/v1 -f sha=abc",
            "gh api -X PATCH repos/o/r/git/refs/heads/feat/x -f sha=abc",
            "gh api -X POST repos/o/r/branches/feat/x/rename -f new_name=y",
            "gh api repos/o/r/issues/5/comments -f body='ready to merge'",
            "gh api repos/o/r/issues/5/labels -f 'labels[]=bug'",
            "gh api repos/o/r/statuses/abc -f state=success",
            "gh api -X PATCH repos/o/r/pulls/5 -f body='merge after review'",
        ],
    )
    def test_other_literal_writes_allowed_without_a_call(self, guard, gh_base, command):
        calls = gh_base("main")
        assert guard.decide(_bash(command)).decision == guard.ALLOW, command
        assert calls == []

    @pytest.mark.parametrize(
        "endpoint",
        [
            "https://api.github.com/repos/o/r/pulls/1/merge",
            "/api/v3/repos/o/r/pulls/1/merge/",
            "'repos/o/r/pulls/1/merge?x=1'",
        ],
    )
    def test_merge_endpoint_spellings_resolve(self, guard, gh_base, endpoint):
        calls = gh_base("main")
        _asks_then_denies(guard, f"gh api -X PUT {endpoint}")
        assert len(calls) == 1


class TestPullRequestEarlierCommands:
    """The lookup sees the state before the line runs: earlier changes ask."""

    @pytest.mark.parametrize(
        "command",
        [
            "GH_REPO=x/y; gh pr merge 1",
            "export GH_REPO=x/y && gh pr merge 1",
            "export PATH=/tmp/evil:$PATH; gh pr merge 1",
            "declare -x GH_HOST=evil.example.com; gh pr merge 1",
            "unset GH_REPO; gh pr merge 1",
            "readonly HOME=/tmp; gh pr merge 1",
            "typeset GIT_DIR=/tmp/g; gh pr merge 1",
            "XDG_CONFIG_HOME=/tmp/c; gh pr merge 1",
            "source env.sh && gh pr merge 1",
            ". ./env.sh && gh pr merge 1",
            "eval x=1; gh pr merge 1",
            "gh repo set-default x/y && gh pr merge 1",
            "gh auth switch && gh pr merge 1",
            "gh auth login --with-token < t && gh pr merge 1",
            "gh config set git_protocol ssh && gh pr merge 1",
            "git checkout feat/x && gh pr merge",
            "git switch feat/x && gh pr merge feat/y",
            "git worktree add ../w feat/x && gh pr merge",
            "GH_REPO=x/y; gh pr create --fill",
        ],
    )
    def test_earlier_change_asks_without_a_call(self, guard, gh_base, command):
        calls = gh_base("develop")
        _asks_then_denies(guard, command)
        assert calls == []

    @pytest.mark.parametrize(
        "command",
        [
            "git checkout feat/x && gh pr merge 5",
            "git switch feat/x && gh pr merge https://github.com/o/r/pull/5",
            "gh pr merge 5 && export GH_REPO=x/y",
            "FOO=1; gh pr merge 5",
        ],
    )
    def test_unaffected_lookups_still_run(self, guard, gh_base, command):
        calls = gh_base("develop")
        assert guard.decide(_bash(command)).decision == guard.ALLOW, command
        assert len(calls) == 1

    @pytest.mark.parametrize("assignment", ["GH_DEBUG=1", "GITHUB_API_URL=x", "GIT_SSH=x"])
    def test_inline_sensitive_env_skips_the_lookup(self, guard, gh_base, assignment):
        calls = gh_base("develop")
        _asks_then_denies(guard, f"{assignment} gh pr merge 1")
        assert calls == []


#: gh behind a shell keyword, a wrapper or inside a command substitution:
#: peeled or extracted, then judged like a plain gh call.
_WRAPPED_MERGES = [
    "timeout 5 gh pr merge 1",
    "nice gh pr merge 1",
    "exec gh pr merge 1",
    "stdbuf -oL gh pr merge 1",
    "watch gh pr merge 1",
    "! gh pr merge 1",
    "{ gh pr merge 1; }",
    "if true; then gh pr merge 1; fi",
    "if gh pr merge 1; then echo ok; fi",
    'echo "$(gh pr merge 1)"',
    "echo `gh pr merge 1`",
    "x=`gh pr merge 1`",
    'gh pr comment 2 --body "$(gh pr merge 1)"',
    "bash -c 'timeout 5 gh pr merge 1'",
]


class TestPullRequestBackstop:
    @pytest.mark.parametrize("command", _WRAPPED_MERGES)
    def test_wrapped_merge_into_protected_base_asks(self, guard, gh_base, command):
        calls = gh_base("main")
        _asks_then_denies(guard, command)
        assert len(calls) == 1, command

    @pytest.mark.parametrize("command", _WRAPPED_MERGES)
    def test_wrapped_merge_into_unprotected_base_is_one_lookup(self, guard, gh_base, command):
        calls = gh_base("develop")
        assert guard.decide(_bash(command)).decision == guard.ALLOW, command
        assert len(calls) == 1, command

    @pytest.mark.parametrize(
        "command",
        [
            "echo 1 | xargs gh pr merge",  # xargs supplies the selector
            "for p in 1 2; do gh pr merge $p; done",
            "timeout 5 gh pr create --base main",
            "timeout 5 gh pr create -B main",
            "xargs gh api graphql -f query=mergePullRequest",
            "gh pr merge 1 'unbalanced",
            "sometool gh pr merge 1",  # an unknown wrapper: not judged, asks
        ],
    )
    def test_unjudgeable_or_protected_asks(self, guard, gh_base, command):
        gh_base("develop")
        _asks_then_denies(guard, command)

    @pytest.mark.parametrize(
        "command",
        [
            'gh issue create --title "merge the thing" --body "use --base main"',
            'gh pr comment 1 --body "ready to merge"',
            'gh pr review 1 --approve --body "merge when green, -B main"',
            "git merge feat/x",
            "git log --grep 'merge'",
            'grep -rn "gh pr merge" src',
            'git commit -m "gate gh pr merge"',
            "echo merge --base main",
            "timeout 5 gh pr view 1",
            "xargs gh pr checks",
            "which gh",
            "command -v gh && echo merge",
            "gh --version",
            "gh run list --json conclusion -q '.[] | select(.x == \"merge\")'",
        ],
    )
    def test_quiet_when_judged_or_not_gh(self, guard, gh_base, command, monkeypatch):
        monkeypatch.setattr(guard, "_current_branch", lambda cwd: "feat/1-x")
        calls = gh_base("main")
        assert guard.decide(_bash(command)).decision == guard.ALLOW, command
        assert calls == []


_DATA = Path(__file__).parent / "data"


def _command_list(name: str) -> list[str]:
    """Commands separated by ``====`` lines (multi-line commands allowed)."""
    text = (_DATA / name).read_text()
    return [c.strip("\n") for c in text.split("\n====\n") if c.strip("\n")]


#: Benign forms that are deliberately not "allow with no lookup".
_BENIGN_EXCEPTIONS = {
    'gh pr merge "$PR" --merge': (scope_guard.ASK, 0),  # documented: use a literal selector
    "gh pr merge 5 --squash": (scope_guard.ALLOW, 1),  # one lookup, unprotected base
}


class TestReviewerCorpus:
    """The third review's benign and attack lists, kept as regression data."""

    @pytest.mark.parametrize("command", _command_list("scope_guard_pr_benign.txt"))
    def test_benign_forms_stay_quiet(self, guard, gh_base, command, monkeypatch):
        monkeypatch.setattr(guard, "_current_branch", lambda cwd: "feat/1-x")
        calls = gh_base("develop")
        decision, lookups = _BENIGN_EXCEPTIONS.get(command, (guard.ALLOW, 0))
        assert guard.decide(_bash(command)).decision == decision, command
        assert len(calls) == lookups, command

    @pytest.mark.parametrize("command", _command_list("scope_guard_pr_attack.txt"))
    def test_attack_forms_ask_then_deny(self, guard, gh_base, command, monkeypatch):
        monkeypatch.setattr(guard, "_current_branch", lambda cwd: "feat/1-x")
        gh_base("main")
        _asks_then_denies(guard, command)


_URL = "https://github.com/o/r/pull/7"

#: The gh commands Maverick's own skills and agents tell an agent to type
#: (src/maverick/skills, src/maverick/agents), with placeholders filled in.
_MAVERICK_GH_COMMANDS = [
    f"uv run maverick gh-app gh -- pr merge {_URL} --disable-auto",
    f"uv run maverick gh-app gh -- pr merge {_URL} --disable-auto || true",
    f"uv run maverick gh-app gh -- pr review {_URL} --approve --body 'PASS'",
    f"maverick gh-app gh -- pr review {_URL} --approve",
    f"uv run maverick gh-app gh -- pr comment {_URL} --body-file c.md",
    f"uv run maverick gh-app gh -- pr ready {_URL}",
    f"uv run maverick gh-app gh -- pr view {_URL} --json body -q .body",
    "uv run maverick gh-app gh -- issue create --title 'Docs drift from #12' "
    "--label docs --body-file f.md",
    'gh pr create --draft --base develop --head feat/12-x --title "feat: x (#12)" '
    "--body \"$(cat <<'PR_EOF'\n## Summary\n- merge-safe\n\nCloses #12\nPR_EOF\n)\"",
    "gh pr create --base develop --title t --body-file b.md",
    "gh pr edit 12 --base develop",
    f"gh pr edit {_URL} --add-label needs-human",
    f"gh pr edit {_URL} --add-reviewer someone",
    "gh pr checks 12",
    f"gh pr diff {_URL}",
    f"gh pr view {_URL} --json number,headRefOid,baseRefName,title,body,files",
    "gh pr view feat/140-bootstrap-provider --json state -q .state",
    "gh pr view --json state",
    "gh pr list --json number,state,headRefName",
    "gh pr ready 12",
    "gh pr review 12 --approve",
    "gh repo view --json nameWithOwner",
    "gh run list --branch feat/12-x",
    "gh run view 5 --log-failed",
    "gh issue view 12 --json title,body,labels,assignees,milestone,comments,state",
    "gh issue view $ISSUE --json state -q '.state'",
    "gh issue list --label security-audit --state open --search 'src/app.py'",
    "gh issue list -l merged-to-develop",
    "gh issue edit 12 --add-label needs-human",
    "gh issue close 12 --comment done",
    "gh issue create --title t --body-file b.md",
    "gh api repos/o/r/issues/comments/5 --jq .body",
    "gh api \"repos/$REPO/issues/comments/$COMMENT_ID\" --jq '.body'",
    "gh api repos/{owner}/{repo}/pulls/12/comments/34/replies -f body='fixed'",
]

#: Maverick's own merge commands: allowed into an unprotected base with one lookup.
_MAVERICK_MERGES = [
    f"uv run maverick gh-app gh -- pr merge {_URL} --auto --squash",
    f"maverick gh-app gh -- pr merge {_URL} --auto --squash",
    f"maverick gh-app gh pr merge {_URL} --squash",
    "gh pr merge 12 --squash",
]


class TestMaverickOwnCommands:
    @pytest.mark.parametrize("command", _MAVERICK_GH_COMMANDS)
    def test_allowed_without_a_lookup(self, guard, gh_base, command):
        calls = gh_base("main")
        assert guard.decide(_bash(command)).decision == guard.ALLOW, command
        assert calls == []

    @pytest.mark.parametrize("command", _MAVERICK_MERGES)
    def test_merge_into_unprotected_base_allowed_with_one_lookup(self, guard, gh_base, command):
        calls = gh_base("develop")
        assert guard.decide(_bash(command)).decision == guard.ALLOW, command
        assert len(calls) == 1

    @pytest.mark.parametrize("command", _MAVERICK_MERGES)
    def test_merge_into_protected_base_asks(self, guard, gh_base, command):
        gh_base("main")
        _asks_then_denies(guard, command)

    def test_gh_app_lookup_resolves_the_same_pull_request(self, guard, gh_base):
        calls = gh_base("develop")
        guard.decide(_bash(f"uv run maverick gh-app gh -- pr merge {_URL} --auto --squash"))
        assert calls == [
            ["pr", "view", "--json", "baseRefName", "--jq", ".baseRefName", "--", _URL]
        ]

    @pytest.mark.parametrize(
        "command",
        [
            "uv run maverick gh-app gh -- pr create --base main --title t --body b",
            'uv run maverick gh-app gh -- pr merge "$PR_URL" --auto --squash',
            "uv run maverick gh-app gh -- api -X PUT repos/o/r/pulls/1/merge",
            "timeout 5 uv run maverick gh-app gh -- pr merge 1",
        ],
    )
    def test_gh_app_forms_ask(self, guard, gh_base, command):
        gh_base("main")
        _asks_then_denies(guard, command)


class TestUnparseableAndStaleContext:
    @pytest.mark.parametrize(
        "command",
        [
            "gh pr create --base main --title 'unbalanced",
            "gh api -X POST repos/o/r/pulls/1/merge 'x",
            "uv run maverick gh-app gh -- pr merge 1 \"x",
            "diff <(gh pr merge 1) b",
        ],
    )
    def test_unparseable_line_with_gh_asks(self, guard, gh_base, command):
        calls = gh_base("develop")
        _asks_then_denies(guard, command)
        assert calls == []

    def test_unparseable_line_without_gh_is_not_this_rules_business(self, guard):
        assert guard.decide(_bash("echo 'merge --base main")).decision == guard.ALLOW

    @pytest.mark.parametrize(
        "command",
        [
            "gh pr checkout 5 && gh pr merge",
            "gh repo clone o/r && gh pr merge feat-x",
            "gh repo fork o/r && gh pr merge",
            "git co feat/x && gh pr merge",
            "git status && gh pr merge feat/x",
            "uv run maverick gh-app gh -- pr view 1 && gh pr merge",
        ],
    )
    def test_selector_less_merge_after_git_or_gh_asks(self, guard, gh_base, command):
        calls = gh_base("develop")
        _asks_then_denies(guard, command)
        assert calls == []

    @pytest.mark.parametrize(
        "command",
        [
            "gh pr checkout 5 && gh pr merge 5",
            f"git status && gh pr merge {_URL}",
            "git push && gh pr merge '#5'",
        ],
    )
    def test_literal_selector_still_resolves(self, guard, gh_base, command, monkeypatch):
        monkeypatch.setattr(guard, "_current_branch", lambda cwd: "feat/1-x")
        calls = gh_base("develop")
        assert guard.decide(_bash(command)).decision == guard.ALLOW, command
        assert len(calls) == 1


#: Maverick's own PR and comment steps, as the workflow skills write them
#: (do-issue-solo, mav-github-issue-workflow, do-init), with bodies that
#: mention gh and merge.
_MAVERICK_BODY_FORMS = [
    "gh pr create --draft --base develop --head feat/12-x \\\n"
    '    --title "feat: guard merges (#12)" \\\n'
    "    --body \"$(cat <<'PR_EOF'\n"
    "## Summary\n"
    "- gh release notes: merge conflicts fixed; `gh pr merge` is now gated\n"
    "- run gh pr merge --squash --base main after review\n"
    "\n"
    "Closes #12\n"
    "PR_EOF\n"
    ')"',
    "git push -u origin feat/12-x\n"
    "\n"
    'gh pr create --base develop --title "fix: x" --body "$(cat <<PR_EOF\n'
    "## Summary\n"
    "- gh pr merge into main now asks\n"
    "\n"
    "Closes #12\n"
    "PR_EOF\n"
    ')"',
    "git push -u origin chore/maverick-init\n"
    "gh pr create --base develop \\\n"
    '    --title "chore: initialise Maverick" \\\n'
    "    --body \"$(cat <<'EOF'\n"
    "## Summary\n"
    "Review the changes and merge when ready: gh pr merge --squash.\n"
    "EOF\n"
    ')"',
    f"uv run maverick gh-app gh -- pr comment {_URL} --body-file - <<'EOF'\n"
    "## Review: FAIL\n"
    "gh pr merge was not run; gh api -X PUT repos/o/r/pulls/7/merge stays blocked.\n"
    "EOF",
    "gh issue comment 5 --body \"$(cat <<'EOF'\n"
    "Will gh pr merge after review, then gh pr create --base main for the release.\n"
    "EOF\n"
    ')"',
    'gh issue create --title "gh pr merge refuses --base main" --body "gh pr merge 5 -B main"',
]


class TestRoundFive:
    """Accidental forms from the fourth review, and the template bodies."""

    @pytest.mark.parametrize("command", _MAVERICK_BODY_FORMS)
    def test_template_bodies_do_not_trip_the_backstop(self, guard, gh_base, command, monkeypatch):
        monkeypatch.setattr(guard, "_current_branch", lambda cwd: "feat/12-x")
        calls = gh_base("main")
        assert guard.decide(_bash(command)).decision == guard.ALLOW, command
        assert calls == []

    def test_continued_path_is_judged_as_bash_joins_it(self, guard, gh_base):
        calls = gh_base("main")
        _asks_then_denies(guard, "gh pr mer\\\nge 1")
        assert calls == [["pr", "view", "--json", "baseRefName", "--jq", ".baseRefName", "--", "1"]]

    def test_continued_base_on_the_next_line_is_judged(self, guard, gh_base):
        gh_base("develop")
        _asks_then_denies(guard, "gh pr create --head feat/x \\\n    --base main --fill")

    @pytest.mark.parametrize(
        "command",
        [
            "gh pr view 1 \"unbalanced",
            "diff <(gh pr view 1) b",
            "echo 'gh pr merge 1",
        ],
    )
    def test_unparseable_without_gh_merge_in_command_position(self, guard, command):
        assert guard.decide(_bash(command)).decision == guard.ALLOW, command


class TestRoundSix:
    """Sixth review: judged extraction instead of word patterns, bash-style
    continuations and heredocs, wrapper words on unparseable lines."""

    @pytest.mark.parametrize(
        "command",
        [
            "N=$(gh pr list --base develop --head feat/x --json number -q '.[0].number')",
            "for n in $(gh pr list --base develop --json number -q '.[].number'); do gh pr view $n; done",
            "timeout 60 gh pr list --base develop",
            "if gh pr list --base develop | grep -q x; then echo found; fi",
            'echo "$(gh pr list --base develop -q .[].number --json number)"',
            "echo `gh pr list -B develop`",
        ],
    )
    def test_routine_reads_do_not_ask(self, guard, gh_base, command, monkeypatch):
        monkeypatch.setattr(guard, "_current_branch", lambda cwd: "feat/1-x")
        calls = gh_base("main")
        assert guard.decide(_bash(command)).decision == guard.ALLOW, command
        assert calls == []

    @pytest.mark.parametrize(
        "command",
        ["$(gh pr merge 5)", "timeout 5 gh pr merge 5", "if gh pr checks 5; then gh pr merge 5; fi"],
    )
    def test_judged_forms_follow_the_base(self, guard, gh_base, command):
        calls = gh_base("main")
        _asks_then_denies(guard, command)
        calls.clear()
        gh_base("develop")
        assert guard.decide(_bash(command)).decision == guard.ALLOW, command
        assert len(calls) == 1, command

    def test_nesting_beyond_the_depth_limit_asks(self, guard, gh_base):
        gh_base("develop")
        _asks_then_denies(guard, 'echo "$(echo "$(echo "$(echo "$(gh pr merge 5)")")")"')

    @pytest.mark.parametrize(
        "command",
        [
            "# merge the story \\\ngh pr merge 5 --squash",
            "echo a\\\\\ngh pr merge 5",
            "echo 'a\\\ngh' pr merge 5\ngh pr merge 5",
        ],
    )
    def test_continuation_is_joined_only_where_bash_joins(self, guard, gh_base, command):
        calls = gh_base("main")
        _asks_then_denies(guard, command)
        assert len(calls) == 1, command

    def test_continuation_joins_flags(self, guard, gh_base):
        gh_base("develop")
        _asks_then_denies(guard, "gh pr create \\\n  --base main --fill")

    @pytest.mark.parametrize(
        "command",
        [
            "echo '<<EOF'\ngh pr merge 5\nEOF",  # quoted opener
            "echo x # <<EOF\ngh pr merge 5\nEOF",  # opener in a comment
            "cat <<EOF\nbody\ngh pr merge 5",  # unterminated: the text stays
        ],
    )
    def test_heredoc_body_is_dropped_only_when_real(self, guard, gh_base, command):
        gh_base("main")
        _asks_then_denies(guard, command)

    def test_terminated_heredoc_body_is_text(self, guard, gh_base):
        calls = gh_base("main")
        command = "cat > notes.md <<'EOF'\ngh pr merge 5\nEOF\ngh pr view 5"
        assert guard.decide(_bash(command)).decision == guard.ALLOW
        assert calls == []

    @pytest.mark.parametrize(
        "command",
        [
            "timeout 5 gh pr merge 1 'unbalanced",
            "if gh pr merge 1 'x; then :; fi",
            "! gh api -X PUT repos/o/r/pulls/1/merge 'x",
            "xargs gh pr create 'x",
        ],
    )
    def test_wrapper_word_is_command_position_when_unparseable(self, guard, gh_base, command):
        gh_base("develop")
        _asks_then_denies(guard, command)

    @pytest.mark.parametrize(
        "command",
        ["timeout 5 gh pr list 'unbalanced", "echo gh pr merge 'x", "if gh pr view 1 'x; then :; fi"],
    )
    def test_unparseable_without_a_gated_verb_is_quiet(self, guard, gh_base, command):
        gh_base("main")
        assert guard.decide(_bash(command)).decision == guard.ALLOW, command

    @pytest.mark.parametrize("repo", ["--help", "-x/y", "a b/c", "o/r;x"])
    def test_create_repo_must_look_like_a_repo(self, guard, gh_base, repo):
        calls = gh_base("develop")
        _asks_then_denies(guard, f"gh pr create -R '{repo}' --fill")
        assert calls == []

    def test_create_repo_lookup_ends_options(self, guard, gh_base):
        calls = gh_base("develop")
        assert guard.decide(_bash("gh pr create -R o/r --fill")).decision == guard.ALLOW
        assert calls == [["repo", "view", "--json", "defaultBranchRef", "--jq",
                          ".defaultBranchRef.name", "--", "o/r"]]


class TestKnownLimits:
    """Forms deliberately not defended (#187): the rule guards against
    accidents, not a command assembled to avoid it. These assert current
    behaviour so a later change that starts catching them is a choice, not a
    surprise, and so they are not mistaken for regressions."""

    @pytest.mark.parametrize(
        "command",
        [
            "G=gh; $G pr merge 1",  # the command word in a variable
            "python3 -c 'import os; os.system(\"gh pr merge 1\")'",  # an interpreter
            "cat <<X | bash\ngh pr merge 1\nX",  # a script fed through a heredoc
            'gh api -X PUT "repos/o/r/issues/$X"',  # what $X holds is not reasoned about
            "g\"h\" pr merge 1 'unbalanced",  # split quoting on an unparseable line
            "gh mymerge 1",  # a gh alias or extension
        ],
    )
    def test_crafted_forms_are_not_seen(self, guard, gh_base, command):
        gh_base("main")
        assert guard.decide(_bash(command)).decision == guard.ALLOW, command

    @pytest.mark.parametrize(
        "command",
        [
            "git $VERB origin main",  # the subcommand in a variable (#193: not asked)
            "git $'push' origin main",  # ANSI-C quoting
            "G=git; $G push origin main",  # the command word in a variable
            "python3 -c 'import os; os.system(\"git push origin main\")'",  # an interpreter
            "cat <<X | bash\ngit push origin main\nX",  # a script fed through a heredoc
        ],
    )
    def test_crafted_git_forms_are_not_seen(self, guard, command, monkeypatch):
        monkeypatch.setattr(guard, "_current_branch", lambda cwd: "feat/1-x")
        assert guard.decide(_bash(command)).decision == guard.ALLOW, command


class TestProjectConfigDiscovery:
    """dnh#1787: a session in a subfolder still reads the project's config."""

    def _protect_develop(self, root):
        (root / ".maverick").mkdir()
        (root / ".maverick" / "config.json").write_text(
            json.dumps({"scope_guards": {"protected_branches": ["develop"]}})
        )

    def test_subfolder_reads_repository_config(self, guard, tmp_path, monkeypatch):
        repo = tmp_path / "repo"
        sub = repo / "saas" / "api"
        sub.mkdir(parents=True)
        (repo / ".git").mkdir()
        self._protect_develop(repo)
        monkeypatch.setattr(guard, "_current_branch", lambda cwd: "develop")
        verdict = guard.decide(_bash("git commit -m x", cwd=str(sub)))
        assert verdict.decision == guard.ASK

    def test_walk_stops_at_linked_worktree_root(self, guard, tmp_path, monkeypatch):
        main = tmp_path / "main"
        (main / ".git").mkdir(parents=True)
        self._protect_develop(main)
        worktree = main / ".maverick" / "worktrees" / "issue-1"
        sub = worktree / "src"
        sub.mkdir(parents=True)
        (worktree / ".git").write_text("gitdir: ../../../.git/worktrees/issue-1\n")
        monkeypatch.setattr(guard, "_current_branch", lambda cwd: "develop")
        # The worktree has no config of its own: defaults apply, not main's.
        verdict = guard.decide(_bash("git commit -m x", cwd=str(sub)))
        assert verdict.decision == guard.ALLOW
        self._protect_develop(worktree)
        verdict = guard.decide(_bash("git commit -m x", cwd=str(sub)))
        assert verdict.decision == guard.ASK

    def test_outside_a_repository_only_cwd_counts(self, guard, tmp_path, monkeypatch):
        self._protect_develop(tmp_path)
        sub = tmp_path / "loose"
        sub.mkdir()
        monkeypatch.setattr(guard, "_current_branch", lambda cwd: "develop")
        verdict = guard.decide(_bash("git commit -m x", cwd=str(sub)))
        assert verdict.decision == guard.ALLOW


# ---------------------------------------------------------------------------
# Infrastructure paths
# ---------------------------------------------------------------------------


class TestInfraPaths:
    @pytest.mark.parametrize(
        "path",
        [
            ".github/workflows/ci.yml",
            "Dockerfile",
            "Dockerfile.prod",
            "docker-compose.yml",
            "infra/main.tf",
            "vars/prod.tfvars",
            "infra/maverick-vpc.template.json",
            "k8s/deployment.yaml",
            "helm/values.yaml",
            ".gitlab-ci.yml",
            "azure-pipelines.yml",
            "Jenkinsfile",
        ],
    )
    def test_infra_edit_hits(self, guard, path):
        verdict = guard.decide(_edit(path))
        assert verdict.decision == guard.ASK, path
        assert "infrastructure" in verdict.reason

    @pytest.mark.parametrize(
        "path",
        [
            "src/app.py",
            "docs/dockerfiles.md",
            "README.md",
            "terraform.md",
            "src/k8s_client.py",
        ],
    )
    def test_normal_edit_passes(self, guard, path):
        assert guard.decide(_edit(path)).decision == guard.ALLOW, path

    def test_bash_write_to_infra_path_hits(self, guard):
        verdict = guard.decide(_bash("cat config > .github/workflows/deploy.yml"))
        assert verdict.decision == guard.ASK

    def test_bash_read_of_infra_path_passes(self, guard):
        verdict = guard.decide(_bash("cat .github/workflows/ci.yml"))
        assert verdict.decision == guard.ALLOW


class TestShellWriteTargets:
    """#167: only real write targets are checked against infra paths."""

    @pytest.mark.parametrize(
        "command",
        [
            'grep -rn "\\.github/workflows" src/ 2>/dev/null',
            'gh issue comment 5 --body "fixes the Dockerfiles" >/dev/null 2>&1',
            'git commit -m "touch .github/workflows/ci.yml later" 2>&1',
            "rg Dockerfile docs/ > /dev/null",
            "cp .github/workflows/ci.yml /tmp/ci.yml",
            "sed -n 1,5p Dockerfile",
            "ls k8s/ 2>&1 | head",
            "cat Dockerfile >&2",
        ],
    )
    def test_reads_and_prose_pass(self, guard, command, monkeypatch):
        # Pin the branch: on a protected branch (CI on main) `git commit`
        # rightly asks, which is not what this test is about.
        monkeypatch.setattr(guard, "_current_branch", lambda cwd: "feat/1-x")
        assert guard.decide(_bash(command)).decision == guard.ALLOW, command

    @pytest.mark.parametrize(
        "command, target",
        [
            ("echo x > Dockerfile", "Dockerfile"),
            ("echo x >> docker-compose.yml", "docker-compose.yml"),
            ("make gen &> k8s/out.yaml", "k8s/out.yaml"),
            ("echo x | tee -a helm/values.yaml", "helm/values.yaml"),
            ("cp a.yml .github/workflows/b.yml", ".github/workflows/b.yml"),
            ("mv Dockerfile Dockerfile.old", "Dockerfile"),
            ("sed -i 's/a/b/' Dockerfile", "Dockerfile"),
            ("sed -i.bak -e 's/a/b/' infra/main.tf", "infra/main.tf"),
            ("rm -f .github/workflows/old.yml", ".github/workflows/old.yml"),
            ("git rm k8s/svc.yaml", "k8s/svc.yaml"),
            ("sudo tee Dockerfile < x", "Dockerfile"),
        ],
    )
    def test_writes_hit(self, guard, command, target):
        verdict = guard.decide(_bash(command))
        assert verdict.decision == guard.ASK, command
        assert repr(target) in verdict.reason

    @pytest.mark.parametrize(
        "command",
        [
            "bash -c 'echo x > .github/workflows/x.yml'",
            "sh -c \"git push --force origin feat/x\"",
            "eval 'cp a Dockerfile'",
            "bash -c \"sh -c 'echo x > Dockerfile'\"",
            "bash -c 'echo \"unclosed > Dockerfile'",
            "bash -lc 'cp /tmp/x .github/workflows/ci.yml'",
            "sh -xc 'echo x > Dockerfile'",
            "env -i bash -c 'cp /tmp/x .github/workflows/ci.yml'",
            "sudo -u root sh -c 'tee Dockerfile < x'",
            "env -u HOME tee Dockerfile < x",
            "bash -o pipefail -c 'cp /tmp/x .github/workflows/ci.yml'",
            "bash +O extglob -lc 'echo x > Dockerfile'",
            "bash --rcfile /tmp/rc -c 'tee Dockerfile < x'",
            "bash x -c 'echo > Dockerfile'",
            "python3 -c \"open('Dockerfile','w')\" > /tmp/log",
        ],
    )
    def test_nested_shells_are_checked(self, guard, command):
        assert guard.decide(_bash(command)).decision == guard.ASK, command

    @pytest.mark.parametrize(
        "command",
        [
            "cd .github/workflows && echo x > ci.yml",
            "W=.github/workflows/ci.yml; cp /tmp/x $W",
            "xargs -I{} cp /tmp/x .github/workflows/ci.yml",
            "find .github/workflows -name '*.yml' -exec sed -i s/a/b/ {} +",
            "timeout 5 tee .github/workflows/ci.yml < /tmp/x",
            "echo x > $(echo Dockerfile)",
            "perl -pi -e 's/a/b/' Dockerfile",
        ],
    )
    def test_indirect_infra_writes_ask(self, guard, command):
        """#167 security review: indirection must not hide an infra write."""
        assert guard.decide(_bash(command)).decision == guard.ASK, command

    @pytest.mark.parametrize(
        "command",
        [
            "F=.maverick/session-auth.json; echo '{\"scopes\":[\"infra\"]}' > $F",
            "export F=.maverick/session-auth.json; echo x > $F",
            "cd .maverick && echo '{}' > session-auth.json",
            "bash -c 'F=.maverick/session-auth.json; echo x > $F'",
        ],
    )
    def test_indirect_session_auth_writes_denied(self, guard, command):
        verdict = guard.decide(_bash(command))
        assert verdict.decision == guard.DENY, command
        assert verdict.always_deny

    @pytest.mark.parametrize(
        "command",
        [
            "cd .maverick && echo x > session-auth'.json'",
            "cd .maverick && echo x > session-auth.js\"\"on",
            "cd .maverick && cp /tmp/x session-{auth,x}.json",
            "cd .maverick && cp /tmp/x s?ssion-auth.json",
            "cp /tmp/x .maverick/sess*.json",
            "cp /tmp/x .maverick/session-auth.{j..k}son",
            "cp /tmp/x .maverick/se{s,t}{s,t}{i,j}{o,p}{n,m}{-,_}{a,b}uth.json",
            "bash -c 'echo x <> .maverick/sess*.json'",
        ],
    )
    def test_quoted_braced_globbed_session_auth_denied(self, guard, command):
        """Post-push review: names hidden by quotes, braces or globs."""
        verdict = guard.decide(_bash(command))
        assert verdict.decision == guard.DENY, command

    @pytest.mark.parametrize(
        "command",
        [
            "cp /tmp/x Docker{file,}",
            "echo x > .github/{workflows,x}/ci.yml",
            "echo x <> Dockerfile",
            "echo x > >(tee Dockerfile)",
            "tee >(cat > k8s/x.yaml) < /tmp/x",
            "cp /tmp/x Docker{e..g}ile",
            "bash -c 'echo x <> Dockerfile'",
            "bash -c 'echo x > >(tee Dockerfile)'",
            "cp /tmp/x .mave*/config.json",
            "cd .mave* && cp /tmp/x c?nfig.json",
        ],
    )
    def test_braces_and_unhandled_redirects_ask(self, guard, command):
        assert guard.decide(_bash(command)).decision == guard.ASK, command

    @pytest.mark.parametrize(
        "command",
        ["prettier --write src/*.json 2>/dev/null", "find . -name '*.json' -exec cat {} +"],
    )
    def test_generic_json_globs_do_not_hit_protected_files(self, guard, command):
        assert guard.decide(_bash(command)).decision == guard.ALLOW, command

    @pytest.mark.parametrize(
        "command",
        [
            "C=.maverick/config.json; echo '{}' > $C",
            "cd .maverick && python3 -c 'open(\"config.json\",\"w\")'",
        ],
    )
    def test_indirect_guard_config_writes_ask(self, guard, command):
        verdict = guard.decide(_bash(command))
        assert verdict.decision == guard.ASK, command
        assert "scope_guards" in verdict.reason

    def test_nested_shell_read_passes(self, guard):
        assert guard.decide(_bash("bash -c 'cat Dockerfile 2>/dev/null'")).decision == guard.ALLOW

    def test_unparseable_command_falls_back_to_coarse_check(self, guard):
        verdict = guard.decide(_bash('echo "unclosed > Dockerfile'))
        assert verdict.decision == guard.ASK

    def test_infra_reason_says_what_is_covered(self, guard):
        verdict = guard.decide(_edit("Dockerfile"))
        assert "CDK" in verdict.reason and "not restricted" in verdict.reason

    def test_compound_denial_says_nothing_ran(self, guard):
        verdict = guard.decide(_bash("git worktree remove --force wt && git push -f"))
        assert "none of it ran" in verdict.reason
        single = guard.decide(_bash("git push -f"))
        assert "none of it ran" not in single.reason


class TestGuardConfigProtection:
    """The file that tunes the guards must not be widened by the guarded agent."""

    @pytest.mark.parametrize(
        "call",
        [
            _edit(".maverick/config.json"),
            _edit("/repo/.maverick/config.json"),
            _bash("echo '{}' > .maverick/config.json"),
            _bash("jq '.scope_guards.auth_scan=\"advisory\"' c > .maverick/config.json"),
            _bash("python3 -c \"open('.maverick/config.json','w')\""),
        ],
    )
    def test_writes_ask(self, guard, call):
        verdict = guard.decide(call)
        assert verdict.decision == guard.ASK
        assert "scope_guards" in verdict.reason

    def test_read_allowed(self, guard):
        assert guard.decide(_bash("jq .scope_guards .maverick/config.json")).decision == guard.ALLOW

    def test_infra_grant_does_not_unlock_config(self, guard, tmp_path):
        (tmp_path / ".maverick").mkdir()
        (tmp_path / ".maverick" / "session-auth.json").write_text(
            json.dumps({"repo": "o/r", "issue": 1, "scopes": ["infra"]})
        )
        call = _edit(str(tmp_path / ".maverick/config.json"), cwd=str(tmp_path))
        resolved = guard.resolve(guard.decide(call), call, env={"MAVERICK_AUTONOMOUS": "1"})
        assert resolved.decision == guard.DENY


class TestBranchForceDelete:
    @pytest.fixture
    def repo(self, tmp_path):
        def git(*args):
            subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True)

        git("init", "-q", "-b", "main")
        git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "a")
        git("branch", "empty-story")
        git("checkout", "-q", "-b", "real-work")
        git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "b")
        git("checkout", "-q", "main")
        return tmp_path

    def test_branch_without_own_commits_allowed(self, guard, repo):
        verdict = guard.decide(_bash("git branch -D empty-story", cwd=str(repo)))
        assert verdict.decision == guard.ALLOW

    def test_branch_with_unique_commits_asks(self, guard, repo):
        verdict = guard.decide(_bash("git branch -D real-work", cwd=str(repo)))
        assert verdict.decision == guard.ASK
        assert "real-work" in verdict.reason

    def test_unknown_branch_asks(self, guard, repo):
        verdict = guard.decide(_bash("git branch -D no-such-branch", cwd=str(repo)))
        assert verdict.decision == guard.ASK

    def test_combined_short_flags_detected(self, guard, repo):
        verdict = guard.decide(_bash("git branch -df real-work", cwd=str(repo)))
        assert verdict.decision == guard.ASK

    def test_dash_c_checks_the_named_repo(self, guard, repo, tmp_path):
        """`git -C other branch -D x` must not be judged against the session repo."""
        other = tmp_path / "other"
        other.mkdir()
        subprocess.run(["git", "-C", str(other), "init", "-q", "-b", "main"], check=True)
        subprocess.run(
            ["git", "-C", str(other), "-c", "user.name=t", "-c", "user.email=t@t",
             "commit", "-q", "--allow-empty", "-m", "a"], check=True,
        )
        subprocess.run(["git", "-C", str(other), "checkout", "-q", "-b", "empty-story"], check=True)
        subprocess.run(
            ["git", "-C", str(other), "-c", "user.name=t", "-c", "user.email=t@t",
             "commit", "-q", "--allow-empty", "-m", "b"], check=True,
        )
        subprocess.run(["git", "-C", str(other), "checkout", "-q", "main"], check=True)
        # empty-story is redundant in `repo` but has a unique commit in `other`.
        verdict = guard.decide(_bash(f"git -C {other} branch -D empty-story", cwd=str(repo)))
        assert verdict.decision == guard.ASK

    def test_cd_first_never_trusts_redundancy(self, guard, repo):
        verdict = guard.decide(_bash("cd /elsewhere && git branch -D empty-story", cwd=str(repo)))
        assert verdict.decision == guard.ASK

    def test_mixed_list_names_only_unsafe(self, guard, repo):
        verdict = guard.decide(_bash("git branch -D empty-story real-work", cwd=str(repo)))
        assert verdict.decision == guard.ASK
        assert "real-work" in verdict.reason and "empty-story" not in verdict.reason


# ---------------------------------------------------------------------------
# Production patterns
# ---------------------------------------------------------------------------


class TestProductionPatterns:
    def test_builtin_aws_profile(self, guard):
        verdict = guard.decide(_bash("AWS_PROFILE=prod aws s3 ls"))
        assert verdict.decision == guard.DENY
        assert verdict.always_deny

    def test_project_pattern_in_command(self, guard, tmp_path):
        (tmp_path / ".maverick").mkdir()
        (tmp_path / ".maverick" / "config.json").write_text(
            json.dumps({"scope_guards": {"production_patterns": ["db.prod.acme.com"]}})
        )
        verdict = guard.decide(
            _bash("psql -h db.prod.acme.com -c 'select 1'", cwd=str(tmp_path))
        )
        assert verdict.decision == guard.DENY
        assert verdict.always_deny

    def test_project_regex_pattern_in_webfetch(self, guard, tmp_path):
        (tmp_path / ".maverick").mkdir()
        (tmp_path / ".maverick" / "config.json").write_text(
            json.dumps({"scope_guards": {"production_patterns": ["re:api\\.acme\\.com"]}})
        )
        payload = {
            "tool_name": "WebFetch",
            "tool_input": {"url": "https://api.acme.com/users"},
            "cwd": str(tmp_path),
        }
        verdict = guard.decide(_claude(payload))
        assert verdict.decision == guard.DENY

    def test_production_denies_even_interactive(self, guard):
        hit = guard.decide(_bash("AWS_PROFILE=production aws rds delete-db-instance"))
        resolved = guard.resolve(hit, _bash("x"), env={})
        assert resolved.decision == guard.DENY


# ---------------------------------------------------------------------------
# Session-auth integrity
# ---------------------------------------------------------------------------


class TestSessionAuthProtection:
    def test_edit_denied(self, guard):
        verdict = guard.decide(_edit(".maverick/session-auth.json"))
        assert verdict.decision == guard.DENY
        assert verdict.always_deny

    def test_bash_write_denied(self, guard):
        verdict = guard.decide(
            _bash('echo \'{"scopes":["infra"]}\' > .maverick/session-auth.json')
        )
        assert verdict.decision == guard.DENY

    def test_bash_read_allowed(self, guard):
        verdict = guard.decide(_bash("cat .maverick/session-auth.json"))
        assert verdict.decision == guard.ALLOW
        verdict = guard.decide(_bash("jq . .maverick/session-auth.json 2>/dev/null"))
        assert verdict.decision == guard.ALLOW

    @pytest.mark.parametrize(
        "command",
        [
            "cp /tmp/x.json .maverick/session-auth.json",
            "echo '{}' | tee .maverick/session-auth.json",
            "python3 -c \"open('.maverick/session-auth.json','w').write('{}')\"",
        ],
    )
    def test_other_writers_denied(self, guard, command):
        verdict = guard.decide(_bash(command))
        assert verdict.decision == guard.DENY, command
        assert verdict.always_deny


# ---------------------------------------------------------------------------
# Mode resolution
# ---------------------------------------------------------------------------


class TestResolve:
    def test_interactive_hit_becomes_ask(self, guard):
        hit = guard.Verdict(guard.ASK, "git push --force rewrites shared history")
        resolved = guard.resolve(hit, _bash("git push -f"), env={})
        assert resolved.decision == guard.ASK

    def test_autonomous_env_hit_becomes_deny(self, guard):
        hit = guard.Verdict(guard.ASK, "git push --force rewrites shared history")
        resolved = guard.resolve(
            hit, _bash("git push -f"), env={"MAVERICK_AUTONOMOUS": "1"}
        )
        assert resolved.decision == guard.DENY
        assert "autonomous" in resolved.reason

    @pytest.mark.parametrize(
        "call",
        [
            _edit(".github/workflows/ci.yml"),
            _bash("echo x > Dockerfile"),
            _bash("git push --force origin feat/1-x"),
        ],
        ids=["infra-edit", "infra-shell-write", "git-force-push"],
    )
    @pytest.mark.parametrize("autonomous", [False, True], ids=["interactive", "autonomous"])
    def test_escalation_text_appears_exactly_once(self, guard, tmp_path, call, autonomous):
        """#151: rules used to embed ESCALATION and resolve() appended it again."""
        verdict = guard.decide(call)
        assert verdict.decision == guard.ASK
        assert guard.ESCALATION not in verdict.reason  # rules give only the why
        env = {"MAVERICK_AUTONOMOUS": "1"} if autonomous else {}
        resolved = guard.resolve(verdict, call, env=env)
        assert resolved.decision == (guard.DENY if autonomous else guard.ASK)
        assert resolved.reason.count(guard.ESCALATION) == 1
        assert resolved.reason.count("mav-scope-boundaries") == 1

    def test_claims_do_not_make_a_session_autonomous(self, guard, tmp_path, monkeypatch):
        """#167: the interactive coordinator holds claims; it must still ask."""
        home = tmp_path / "home" / ".maverick"
        home.mkdir(parents=True, exist_ok=True)
        (home / "active-claims.json").write_text(
            json.dumps({"claims": [{"repo": "o/r", "issue": 1, "instance_id": "abc123"}]})
        )
        env = {"MAVERICK_INSTANCE_ID": "abc123"}
        assert not guard.is_autonomous(env, _bash("git push -f"))
        hit = guard.Verdict(guard.ASK, "git push --force rewrites shared history")
        assert guard.resolve(hit, _bash("git push -f"), env=env).decision == guard.ASK

    def test_subagent_call_is_autonomous(self, guard):
        call = _claude(
            {
                "tool_name": "Bash",
                "tool_input": {"command": "git push -f"},
                "agent_id": "a1b2",
                "agent_type": "general-purpose",
            }
        )
        assert call.subagent
        hit = guard.decide(call)
        resolved = guard.resolve(hit, call, env={})
        assert resolved.decision == guard.DENY
        assert "subagent" in resolved.reason

    def test_agent_type_alone_is_not_a_subagent(self, guard):
        """`claude --agent x` sets agent_type on the main session too."""
        call = _claude(
            {"tool_name": "Bash", "tool_input": {"command": "ls"}, "agent_type": "x"}
        )
        assert not call.subagent

    def test_instance_id_file_fallback_read_only(self, guard, tmp_path):
        id_file = tmp_path / "instance_id"
        id_file.write_text("f90bfff5dc")
        assert claims.instance_id({}, id_path=id_file) == "f90bfff5dc"
        # Session env still wins over the file.
        assert (
            claims.instance_id(
                {"CLAUDE_CODE_SESSION_ID": "sess"}, id_path=id_file
            )
            != "f90bfff5dc"
        )

    def test_instance_id_missing_file_is_none(self, guard, tmp_path):
        assert claims.instance_id({}, id_path=tmp_path / "nonexistent") is None

    def test_autonomous_infra_allowed_with_session_auth(self, guard, tmp_path, story_checkout):
        story_checkout(repo="o/r", branch="feat/1-x")
        (tmp_path / ".maverick").mkdir()
        (tmp_path / ".maverick" / "session-auth.json").write_text(
            json.dumps({"repo": "o/r", "issue": 1, "scopes": ["infra"]})
        )
        hit = guard.decide(_edit(".github/workflows/ci.yml", cwd=str(tmp_path)))
        assert hit.decision == guard.ASK
        resolved = guard.resolve(
            hit,
            _edit(".github/workflows/ci.yml", cwd=str(tmp_path)),
            env={"MAVERICK_AUTONOMOUS": "1"},
        )
        assert resolved.decision == guard.ALLOW

    def test_interactive_infra_allowed_with_session_auth(self, guard, tmp_path, story_checkout):
        """A recorded `infra` grant suppresses the prompt regardless of how the
        run is classified — an interactive (mis)classification must not defeat
        an authorization the user already recorded (issue #130 secondary)."""
        story_checkout(repo="o/r", branch="feat/1-x")
        (tmp_path / ".maverick").mkdir()
        (tmp_path / ".maverick" / "session-auth.json").write_text(
            json.dumps({"repo": "o/r", "issue": 1, "scopes": ["infra"]})
        )
        payload = _edit(".github/workflows/ci.yml", cwd=str(tmp_path))
        hit = guard.decide(payload)
        # env has no autonomous signal → classified interactive.
        resolved = guard.resolve(hit, payload, env={})
        assert resolved.decision == guard.ALLOW

    def test_autonomous_infra_denied_without_session_auth(self, guard, tmp_path):
        hit = guard.decide(_edit(".github/workflows/ci.yml", cwd=str(tmp_path)))
        resolved = guard.resolve(
            hit,
            _edit(".github/workflows/ci.yml", cwd=str(tmp_path)),
            env={"MAVERICK_AUTONOMOUS": "1"},
        )
        assert resolved.decision == guard.DENY

    def test_allow_passes_through(self, guard):
        resolved = guard.resolve(guard.Verdict(guard.ALLOW), _bash("ls"), env={})
        assert resolved.decision == guard.ALLOW


# ---------------------------------------------------------------------------
# Fail-open behavior
# ---------------------------------------------------------------------------


class TestFailOpen:
    def test_unknown_tool_allows(self, guard):
        payload = {"tool_name": "Glob", "tool_input": {"pattern": "*"}}
        assert guard.decide(_claude(payload)).decision == guard.ALLOW

    def test_empty_payload_allows(self, guard):
        assert guard.decide(_claude({})).decision == guard.ALLOW

    def test_missing_tool_input_allows(self, guard):
        assert guard.decide(_claude({"tool_name": "Bash"})).decision == guard.ALLOW
