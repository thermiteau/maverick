"""Tests for ``scope_guards.autonomous_infra`` workflow edits (#169)."""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

import pytest

from maverick.runtime_hooks import scope_guard, workflow_edit

from .hook_calls import claude_call

STEPS = ["workflow-steps"]
FILTERS = ["workflow-path-filters"]
BOTH = ["workflow-steps", "workflow-path-filters"]

CI = """\
name: CI
on:
  push:
    branches: [main]
  pull_request:
    paths: ["src/**"]
permissions:
  contents: read
env:
  FOO: bar
jobs:
  test:
    runs-on: ubuntu-latest
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - name: Lint
        run: make lint
      - name: Test
        run: make test
  deploy:
    needs: test
    if: github.ref == 'refs/heads/main'
    runs-on: ubuntu-latest
    environment: production
    steps:
      - uses: actions/checkout@v4
      - run: ./deploy.sh
        env:
          TOKEN: ${{ secrets.DEPLOY_TOKEN }}
"""


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))


@pytest.fixture
def repo(tmp_path) -> Path:
    root = tmp_path / "repo"
    (root / ".git").mkdir(parents=True)
    (root / ".github" / "workflows").mkdir(parents=True)
    (root / ".github" / "workflows" / "ci.yml").write_text(CI)
    return root


def _guards(values) -> dict:
    return {} if values is None else {"autonomous_infra": values}


def _edit(repo: Path, old: str, new: str, path: str = ".github/workflows/ci.yml", **extra):
    tool_input = {"file_path": str(repo / path), "old_string": old, "new_string": new, **extra}
    return claude_call({"tool_name": "Edit", "tool_input": tool_input, "cwd": str(repo)})


def _write(repo: Path, content: str, path: str = ".github/workflows/ci.yml"):
    tool_input = {"file_path": str(repo / path), "content": content}
    return claude_call({"tool_name": "Write", "tool_input": tool_input, "cwd": str(repo)})


def _judge(call, values=STEPS) -> tuple[bool, str]:
    return workflow_edit.judge(call, _guards(values))


def _rewrite(old: str, new: str) -> str:
    assert old in CI, old
    return CI.replace(old, new, 1)


# ---------------------------------------------------------------------------
# Allowed with workflow-steps; asked for without the setting
# ---------------------------------------------------------------------------

ALLOWED_EDITS = {
    "add a run step beside an existing one": (
        "      - name: Test\n        run: make test\n",
        "      - name: Test\n        run: make test\n"
        "      - name: DB check\n        run: make db-check\n",
    ),
    "edit a run script": ("run: make lint", "run: make lint && make format-check"),
    "reorder run steps": (
        "      - name: Lint\n        run: make lint\n      - name: Test\n        run: make test\n",
        "      - name: Test\n        run: make test\n      - name: Lint\n        run: make lint\n",
    ),
    "change timeout-minutes": ("timeout-minutes: 10", "timeout-minutes: 20"),
    "remove a run step": ("      - name: Lint\n        run: make lint\n", ""),
    "rename the workflow": ("name: CI\n", "name: Continuous integration\n"),
    "change needs": ("needs: test", "needs: [test]"),
    "run step env without secrets": (
        "        run: make test\n",
        "        run: make test\n        env:\n          CI: 'true'\n",
    ),
    "run step if": ("        run: make lint\n", "        if: always()\n        run: make lint\n"),
}


class TestAllowed:
    @pytest.mark.parametrize("case", sorted(ALLOWED_EDITS))
    def test_enabled_allows(self, repo, case):
        old, new = ALLOWED_EDITS[case]
        allowed, reason = _judge(_edit(repo, old, new))
        assert allowed, reason
        assert "scope_guards.autonomous_infra" in reason

    @pytest.mark.parametrize("case", sorted(ALLOWED_EDITS))
    @pytest.mark.parametrize("values", [None, [], FILTERS, ["bogus"]])
    def test_without_workflow_steps_asks(self, repo, case, values):
        if case == "rename the workflow" and values == FILTERS:
            pytest.skip("a name change is free under either value")
        old, new = ALLOWED_EDITS[case]
        allowed, _ = _judge(_edit(repo, old, new), values)
        assert not allowed

    def test_disabled_reason_is_empty(self, repo):
        assert _judge(_edit(repo, "make lint", "make lint2"), None) == (False, "")

    def test_write_of_identical_content_allows(self, repo):
        assert _judge(_write(repo, CI))[0]

    def test_write_with_crlf_and_no_trailing_newline_allows(self, repo):
        assert _judge(_write(repo, CI.replace("\n", "\r\n").rstrip()))[0]

    def test_edit_on_crlf_file_with_lf_old_string(self, repo):
        (repo / ".github/workflows/ci.yml").write_bytes(CI.replace("\n", "\r\n").encode())
        assert _judge(_edit(repo, "run: make lint\n", "run: make lint2\n"))[0]

    def test_yaml_extension(self, repo):
        (repo / ".github/workflows/ci.yaml").write_text(CI)
        call = _edit(repo, "make lint", "make lint2", path=".github/workflows/ci.yaml")
        assert _judge(call)[0]

    def test_relative_path(self, repo):
        tool_input = {
            "file_path": ".github/workflows/ci.yml",
            "old_string": "make lint",
            "new_string": "make lint2",
        }
        call = claude_call({"tool_name": "Edit", "tool_input": tool_input, "cwd": str(repo)})
        assert _judge(call)[0]

    def test_replace_all(self, repo):
        assert _judge(_edit(repo, "make ", "uv run make ", replace_all=True))[0]


# ---------------------------------------------------------------------------
# Sensitive parts always ask
# ---------------------------------------------------------------------------

SENSITIVE = {
    "on trigger added": ("  pull_request:\n", "  workflow_dispatch:\n  pull_request:\n"),
    "top-level permissions": ("  contents: read\n", "  contents: write\n"),
    "top-level env": ("  FOO: bar", "  FOO: baz"),
    "top-level defaults": ("env:\n  FOO", "defaults:\n  run:\n    shell: bash\nenv:\n  FOO"),
    "top-level concurrency": ("env:\n  FOO", "concurrency: ci\nenv:\n  FOO"),
    "job permissions": (
        "    runs-on: ubuntu-latest\n    timeout",
        "    runs-on: ubuntu-latest\n    permissions: write-all\n    timeout",
    ),
    "job runs-on": ("    runs-on: ubuntu-latest\n    timeout", "    runs-on: self-hosted\n    timeout"),
    "job environment": ("environment: production", "environment: staging"),
    "job if": ("if: github.ref == 'refs/heads/main'", "if: always()"),
    "job env": (
        "    runs-on: ubuntu-latest\n    timeout",
        "    runs-on: ubuntu-latest\n    env:\n      X: y\n    timeout",
    ),
    "job container": (
        "    runs-on: ubuntu-latest\n    timeout",
        "    runs-on: ubuntu-latest\n    container: node:20\n    timeout",
    ),
    "job services": (
        "    runs-on: ubuntu-latest\n    timeout",
        "    runs-on: ubuntu-latest\n    services:\n      db:\n        image: postgres\n    timeout",
    ),
    "action pin changed": ("actions/setup-python@v5", "actions/setup-python@v6"),
    "action with changed": ('python-version: "3.12"', 'python-version: "3.13"'),
    "action step removed": ("      - uses: actions/setup-python@v5\n        with:\n          python-version: \"3.12\"\n", ""),
    "action step added": (
        "      - name: Lint\n",
        "      - uses: evil/action@v1\n      - name: Lint\n",
    ),
    "action steps reordered": (
        "      - uses: actions/checkout@v4\n      - uses: actions/setup-python@v5\n"
        "        with:\n          python-version: \"3.12\"\n",
        "      - uses: actions/setup-python@v5\n        with:\n          python-version: \"3.12\"\n"
        "      - uses: actions/checkout@v4\n",
    ),
    "action step if": (
        "      - uses: actions/setup-python@v5\n",
        "      - if: always()\n        uses: actions/setup-python@v5\n",
    ),
    "new secrets use in a run step": ("run: make lint", "run: make lint ${{ secrets.NPM }}"),
    "second use of the same secret": (
        "          TOKEN: ${{ secrets.DEPLOY_TOKEN }}\n",
        "          TOKEN: ${{ secrets.DEPLOY_TOKEN }}\n          AGAIN: ${{ secrets.DEPLOY_TOKEN }}\n",
    ),
    "github.token in a run step": ("run: make test", "run: GH=${{ github.token }} make test"),
    "GITHUB_TOKEN in env": (
        "        run: make test\n",
        "        run: make test\n        env:\n          T: ${{ secrets.GITHUB_TOKEN }}\n",
    ),
    "github.event in a run script": (
        "run: make lint",
        'run: echo "${{ github.event.pull_request.title }}"',
    ),
    "github.head_ref in a run script": ("run: make lint", "run: git checkout ${{ github.head_ref }}"),
    "job added": ("  deploy:\n", "  extra:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo\n  deploy:\n"),
    "job removed": (CI[CI.index("  deploy:\n"):], ""),
    "run step with an unknown key": ("        run: make lint\n", "        run: make lint\n        with: {a: b}\n"),
}


class TestSensitive:
    @pytest.mark.parametrize("case", sorted(SENSITIVE))
    @pytest.mark.parametrize("values", [None, STEPS, BOTH])
    def test_asks(self, repo, case, values):
        old, new = SENSITIVE[case]
        allowed, reason = _judge(_write(repo, _rewrite(old, new)), values)
        assert not allowed, case
        if values:
            assert reason.startswith("Not covered by scope_guards.autonomous_infra"), reason

    def test_reason_names_the_part(self, repo):
        _, reason = _judge(_write(repo, _rewrite("contents: read", "contents: write")))
        assert "`permissions`" in reason

    def test_job_if_reason(self, repo):
        _, reason = _judge(_write(repo, _rewrite("if: github.ref", "if: true || github.ref")))
        assert "`jobs.deploy.if`" in reason

    def test_on_parsed_as_true_by_yaml_1_1(self, repo):
        # PyYAML's safe_load reads the bare key `on` as True; a parse that
        # dropped it would see two equal, trigger-less workflows.
        new = _rewrite("on:\n  push:", "on:\n  workflow_run:\n    workflows: [x]\n  push:")
        assert not _judge(_write(repo, new), BOTH)[0]

    def test_quoted_and_bare_on_are_duplicates(self, repo):
        new = CI + '"on": [workflow_dispatch]\n'
        allowed, reason = _judge(_write(repo, new))
        assert not allowed and "duplicate" in reason


# ---------------------------------------------------------------------------
# workflow-path-filters
# ---------------------------------------------------------------------------


class TestPathFilters:
    def test_paths_change_allowed(self, repo):
        new = _rewrite('paths: ["src/**"]', 'paths: ["src/**", "tests/**"]')
        assert _judge(_write(repo, new), FILTERS)[0]

    def test_paths_ignore_added_to_bare_event(self, repo):
        (repo / ".github/workflows/ci.yml").write_text(CI.replace("  pull_request:\n    paths: [\"src/**\"]\n", "  pull_request:\n"))
        call = _edit(repo, "  pull_request:\n", "  pull_request:\n    paths-ignore: [docs/**]\n")
        assert _judge(call, FILTERS)[0]

    def test_paths_change_asks_with_only_workflow_steps(self, repo):
        new = _rewrite('paths: ["src/**"]', 'paths: ["lib/**"]')
        assert not _judge(_write(repo, new), STEPS)[0]

    @pytest.mark.parametrize(
        "old,new",
        [
            ("  pull_request:\n", "  workflow_dispatch:\n  pull_request:\n"),
            ("branches: [main]", "branches: [main, develop]"),
            ('    paths: ["src/**"]\n', '    paths: ["src/**"]\n    types: [opened]\n'),
            ("  push:\n    branches: [main]\n", ""),
        ],
    )
    def test_other_trigger_changes_ask(self, repo, old, new):
        assert not _judge(_write(repo, _rewrite(old, new)), BOTH)[0]

    def test_steps_change_asks_with_only_filters(self, repo):
        assert not _judge(_edit(repo, "make lint", "make lint2"), FILTERS)[0]

    def test_both_together(self, repo):
        new = _rewrite('paths: ["src/**"]', 'paths: ["lib/**"]').replace("make lint", "make lint2")
        assert _judge(_write(repo, new), BOTH)[0]
        assert not _judge(_write(repo, new), STEPS)[0]


# ---------------------------------------------------------------------------
# Fail closed
# ---------------------------------------------------------------------------


class TestFailClosed:
    def test_new_file(self, repo):
        allowed, reason = _judge(_write(repo, CI, path=".github/workflows/new.yml"))
        assert not allowed and "new workflow file" in reason

    @pytest.mark.parametrize("side", ["before", "after"])
    @pytest.mark.parametrize(
        "text,why",
        [
            ("jobs: [unclosed\n", "not valid YAML"),
            ("- a\n- b\n", "not a YAML mapping"),
            ("", "not a YAML mapping"),
            ("x: &a 1\ny: *a\n", "anchors"),
            ("base: &b {runs-on: x}\njobs:\n  t:\n    <<: *b\n", "anchors"),
            ("jobs:\n  t:\n    <<: {runs-on: x}\n", "merge key"),
            ("name: !!str CI\n", "tags"),
            ("name: a\nname: b\n", "duplicate"),
            ("name: a\n---\nname: b\n", "single plain YAML document"),
            ("? [a, b]\n: c\n", "non-scalar"),
        ],
    )
    def test_unparseable(self, repo, side, text, why):
        if side == "before":
            (repo / ".github/workflows/ci.yml").write_text(text)
            call = _write(repo, CI)
        else:
            call = _write(repo, text)
        allowed, reason = _judge(call, BOTH)
        assert not allowed and why in reason, reason

    def test_old_string_missing(self, repo):
        allowed, reason = _judge(_edit(repo, "make nothing", "x"))
        assert not allowed and "not in the file" in reason

    def test_old_string_ambiguous(self, repo):
        allowed, reason = _judge(_edit(repo, "uses: actions/checkout@v4", "uses: actions/checkout@v4"))
        assert not allowed
        allowed, reason = _judge(_edit(repo, "runs-on: ubuntu-latest", "runs-on: ubuntu-24.04"))
        assert not allowed and "matches 2 times" in reason

    def test_empty_old_string(self, repo):
        assert not _judge(_edit(repo, "", "name: x\n"))[0]

    def test_notebook_edit_and_missing_content(self, repo):
        call = claude_call(
            {"tool_name": "Write", "tool_input": {"file_path": str(repo / ".github/workflows/ci.yml")}}
        )
        allowed, reason = _judge(call)
        assert not allowed and "content" in reason

    @pytest.mark.parametrize(
        "path",
        [
            "Dockerfile",
            ".github/dependabot.yml",
            ".github/actions/x/action.yml",
            "docs/.github/workflows/x.yml",
            ".github/workflows/sub/x.yml",
            ".github/workflows/notes.md",
        ],
    )
    def test_not_a_workflow_file(self, repo, path):
        target = repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(CI)
        allowed, _ = _judge(_write(repo, CI, path=path))
        assert not allowed

    def test_symlinked_workflow(self, repo):
        real = repo / "elsewhere.yml"
        real.write_text(CI)
        os.symlink(real, repo / ".github/workflows/link.yml")
        allowed, reason = _judge(_write(repo, CI, path=".github/workflows/link.yml"))
        assert not allowed and "symbolic link" in reason

    def test_dotdot_resolving_elsewhere(self, repo):
        (repo / "src").mkdir()
        (repo / "src" / "x.yml").write_text(CI)
        allowed, _ = _judge(_write(repo, CI, path=".github/workflows/../../src/x.yml"))
        assert not allowed

    def test_size_cap(self, repo):
        padding = "".join(f"      - run: echo {i:07d} {'x' * 40}\n" for i in range(20000))
        big = CI.replace("      - name: Lint\n", padding + "      - name: Lint\n")
        assert len(big) > 1_000_000
        (repo / ".github/workflows/ci.yml").write_text(big)
        started = time.monotonic()
        allowed, reason = _judge(_edit(repo, "make lint", "make lint2"))
        assert not allowed and "KiB" in reason
        allowed, reason = _judge(_write(repo, big, path=".github/workflows/ci.yml"))
        assert not allowed
        assert time.monotonic() - started < 2

    def test_edit_grows_past_cap(self, repo):
        allowed, reason = _judge(_edit(repo, "make lint", "make lint " + "x" * 300_000))
        assert not allowed and "KiB" in reason

    def test_analysis_error_fails_closed(self, repo, monkeypatch):
        def boom(*_args, **_kwargs):
            raise RuntimeError("bug")

        monkeypatch.setattr(workflow_edit, "_compare", boom)
        allowed, reason = _judge(_edit(repo, "make lint", "make lint2"))
        assert not allowed and "analysis failed" in reason


class TestSetting:
    @pytest.mark.parametrize(
        "raw,values,warned",
        [
            (None, set(), 0),
            ([], set(), 0),
            (["workflow-steps"], {"workflow-steps"}, 0),
            (["workflow-steps", "nope", 3], {"workflow-steps"}, 2),
            ("workflow-steps", set(), 1),
        ],
    )
    def test_enabled_values(self, raw, values, warned):
        guards = {} if raw is None else {"autonomous_infra": raw}
        got, warnings = workflow_edit.enabled_values(guards)
        assert got == values and len(warnings) == warned

    def test_unknown_value_warns_on_stderr_and_in_reason(self, repo, capsys):
        allowed, reason = _judge(_edit(repo, "make lint", "make lint2"), ["workflow-stepz"])
        assert not allowed and "workflow-stepz" in reason
        assert "workflow-stepz" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# Through the scope guard
# ---------------------------------------------------------------------------


@pytest.fixture
def git_repo(tmp_path) -> Path:
    root = tmp_path / "gitrepo"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    (root / ".github" / "workflows").mkdir(parents=True)
    (root / ".github" / "workflows" / "ci.yml").write_text(CI)
    (root / "Dockerfile").write_text("FROM python:3.12\n")
    return root


def _configure(root: Path, values) -> None:
    (root / ".maverick").mkdir(exist_ok=True)
    (root / ".maverick" / "config.json").write_text(json.dumps({"scope_guards": _guards(values)}))


AUTONOMOUS = {"MAVERICK_AUTONOMOUS": "1"}


class TestScopeGuard:
    def test_disabled_denies_in_autonomous_mode_as_before(self, git_repo):
        call = _edit(git_repo, "make lint", "make lint2")
        verdict = scope_guard.decide(call)
        assert verdict.decision == scope_guard.ASK
        assert "Not covered" not in verdict.reason
        assert scope_guard.resolve(verdict, call, AUTONOMOUS).decision == scope_guard.DENY

    def test_enabled_allows_a_run_step_edit(self, git_repo):
        _configure(git_repo, STEPS)
        call = _edit(git_repo, "make lint", "make lint2")
        verdict = scope_guard.decide(call)
        assert verdict.decision == scope_guard.ALLOW
        assert scope_guard.resolve(verdict, call, AUTONOMOUS).decision == scope_guard.ALLOW

    def test_enabled_from_a_subfolder(self, git_repo):
        _configure(git_repo, STEPS)
        (git_repo / "src").mkdir()
        tool_input = {
            "file_path": str(git_repo / ".github/workflows/ci.yml"),
            "old_string": "make lint",
            "new_string": "make lint2",
        }
        call = claude_call(
            {"tool_name": "Edit", "tool_input": tool_input, "cwd": str(git_repo / "src")}
        )
        assert scope_guard.decide(call).decision == scope_guard.ALLOW

    def test_enabled_sensitive_edit_still_denied_and_says_why(self, git_repo):
        _configure(git_repo, STEPS)
        call = _edit(git_repo, "contents: read", "contents: write")
        verdict = scope_guard.resolve(scope_guard.decide(call), call, AUTONOMOUS)
        assert verdict.decision == scope_guard.DENY
        assert "`permissions`" in verdict.reason
        assert "infrastructure" in verdict.reason

    @pytest.mark.parametrize(
        "command",
        [
            "sed -i 's/make lint/make lint2/' .github/workflows/ci.yml",
            "cp /tmp/ci.yml .github/workflows/ci.yml",
            "echo x >> .github/workflows/ci.yml",
            "rm .github/workflows/ci.yml",
        ],
    )
    def test_shell_writes_still_ask(self, git_repo, command):
        _configure(git_repo, BOTH)
        call = claude_call({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(git_repo)})
        assert scope_guard.decide(call).decision == scope_guard.ASK

    def test_other_infra_paths_still_ask(self, git_repo):
        _configure(git_repo, BOTH)
        call = _write(git_repo, "FROM python:3.13\n", path="Dockerfile")
        assert scope_guard.decide(call).decision == scope_guard.ASK

    @pytest.mark.parametrize("values", [None, STEPS])
    def test_infra_grant_still_allows_everything(self, git_repo, values):
        if values is not None:
            _configure(git_repo, values)
        (git_repo / ".maverick").mkdir(exist_ok=True)
        (git_repo / ".maverick" / "session-auth.json").write_text(json.dumps({"scopes": ["infra"]}))
        for call in (
            _edit(git_repo, "contents: read", "contents: write"),
            _write(git_repo, CI, path=".github/workflows/new.yml"),
            _write(git_repo, "FROM x\n", path="Dockerfile"),
        ):
            verdict = scope_guard.resolve(scope_guard.decide(call), call, AUTONOMOUS)
            assert verdict.decision == scope_guard.ALLOW
