"""Tests for ``scope_guards.autonomous_infra`` workflow edits (#169)."""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

import pytest

from maverick.runtime_hooks import scope_guard, workflow_edit, workflow_yaml
from maverick.runtime_hooks import workflow_expressions as expr_mod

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
    "needs changed": ("needs: test", "needs: [test]"),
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

    def test_privileged_job_reason(self, repo):
        _, reason = _judge(_write(repo, _rewrite("if: github.ref", "if: true || github.ref")))
        assert "job `deploy` is privileged (environment, secrets or token)" in reason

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
            {
                "tool_name": "Write",
                "tool_input": {"file_path": str(repo / ".github/workflows/ci.yml")},
                "cwd": str(repo),
            }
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


# ---------------------------------------------------------------------------
# Review round 1: credentials, privileged jobs, triggers, bounds, repository
# ---------------------------------------------------------------------------

BUILD = """\
name: Build
on:
  push:
    branches: [main]
    paths: [src/**]
  workflow_dispatch:
  schedule:
    - cron: "0 3 * * *"
permissions:
  contents: read
jobs:
  build:
    runs-on: ubuntu-latest
    strategy:
      matrix:
        os: [ubuntu-latest]
    steps:
      - uses: actions/checkout@v4
      - name: check no secrets leak
        run: make check
      - run: make build
"""


def _workflow(repo: Path, text: str) -> None:
    (repo / ".github/workflows/ci.yml").write_text(text)


def _build(old: str, new: str) -> str:
    assert old in BUILD, old
    return BUILD.replace(old, new, 1)


class TestCredentials:
    @pytest.mark.parametrize(
        "text,refs",
        [
            ("${{ secrets.npm_token }}", {"secrets.NPM_TOKEN"}),
            ("${{ secrets['AWS_KEY'] }}", {"secrets.AWS_KEY"}),
            ('${{ secrets["AWS_KEY"] }}', {"secrets.AWS_KEY"}),
            ("${{ secrets[matrix.name] }}", {"secrets[*]"}),
            ("${{ github.token }}", {"github.token"}),
            ("${{ github['token'] }}", {"github.token"}),
            ("$GITHUB_TOKEN", {"GITHUB_TOKEN"}),
            ("${{ toJSON(secrets) }}", {"toJSON(secrets)", "secrets"}),
            ("${{ toJSON(github) }}", {"toJSON(github)"}),
            ("${{ github[format('{0}', 'x')] }}", {"github[*]"}),
            ("${{ format('{0}', secrets) }}", {"secrets"}),
            ("check no secrets leak", set()),
            ("${{ matrix.os }}", set()),
        ],
    )
    def test_extraction(self, text, refs):
        assert expr_mod.credentials(text) == refs

    @pytest.mark.parametrize(
        "before,after,same",
        [
            ("NPM_TOKEN", "AWS_PROD_KEY", False),
            ("NPM_TOKEN", "npm_token", True),
        ],
    )
    def test_step_multiset_compares_names(self, before, after, same):
        def job(name):
            return {"steps": [{"run": "x", "env": {"T": "${{ secrets." + name + " }}"}}]}

        assert (workflow_edit._step_credentials(job(before)) == workflow_edit._step_credentials(job(after))) is same

    def test_moving_a_secret_between_steps_changes_the_multiset(self):
        def job(first):
            env = {"env": {"T": "${{ secrets.X }}"}}
            return {"steps": [{"run": "a", **(env if first else {})}, {"run": "b --flag", **({} if first else env)}]}

        assert workflow_edit._step_credentials(job(True)) == workflow_edit._step_credentials(job(False))
        two = {"steps": [{"run": "a", "env": {"T": "${{ secrets.X }}", "U": "${{ secrets.Y }}"}}, {"run": "b"}]}
        split = {"steps": [{"run": "a", "env": {"T": "${{ secrets.X }}"}}, {"run": "b", "env": {"U": "${{ secrets.Y }}"}}]}
        assert workflow_edit._step_credentials(two) != workflow_edit._step_credentials(split)

    @pytest.mark.parametrize(
        "old,new",
        [
            ("        run: make check\n", "        run: make check ${{ secrets.PROD }}\n"),
            ("        run: make check\n", "        run: make check\n        env:\n          T: ${{ secrets['PROD'] }}\n"),
            ("      - run: make build\n", "      - run: make build\n        if: secrets.PROD != ''\n"),
            ("      - run: make build\n", "      - run: echo ${{ toJSON(github) }}\n"),
            ("      - run: make build\n", "      - run: echo ${{ github['token'] }}\n"),
            ("      - run: make build\n", "      - run: gh pr list\n        env:\n          GITHUB_TOKEN: x\n"),
        ],
    )
    def test_new_credential_asks(self, repo, old, new):
        _workflow(repo, BUILD)
        assert not _judge(_write(repo, _build(old, new)))[0]

    @pytest.mark.parametrize(
        "old,new,allowed",
        [
            ("make build", "make build OS=${{ matrix.os }}", True),
            ("make build", "make build SHA=${{ github.sha }} RUN=${{ github.run_id }}", True),
            ("make build", "make build REF=${{ github.ref_name }}", False),
            ("make build", "make build ${{ hashFiles('**/x') }}", True),
            ("make build", "make build ${{ steps.prep.outputs.dir }}", False),
            ("make build", "make build ${{ inputs.target }}", False),
            ("make build", "make build ${{ github.event.inputs.target }}", False),
            ("make build", "make build ${{ github['event']['ref'] }}", False),
            ("make build", "make build ${{ github['head_ref'] }}", False),
            ("make build", "make build ${{ vars.TARGET }}", False),
            ("make build", "make build ${{ fromJSON(env.X) }}", False),
        ],
    )
    def test_new_expressions(self, repo, old, new, allowed):
        _workflow(repo, BUILD)
        got, reason = _judge(_write(repo, _build(old, new)))
        assert got is allowed, reason

    def test_untrusted_reason(self, repo):
        _workflow(repo, BUILD)
        _, reason = _judge(_write(repo, _build("make build", "make ${{ github.event.pull_request.title }}")))
        assert "untrusted input" in reason

    def test_untrusted_index_form_is_detected(self):
        assert expr_mod.UNTRUSTED_RE.search("github['event'].x")
        assert expr_mod.UNTRUSTED_RE.search('github["head_ref"]')

    def test_moving_a_secret_between_steps_asks(self, repo):
        env = "        env:\n          T: ${{ secrets.X }}\n"
        _workflow(repo, _build("        run: make check\n", "        run: make check\n" + env))
        moved = _build("      - run: make build\n", "      - run: make build\n" + env)
        assert not _judge(_write(repo, moved))[0]

    def test_existing_expression_kept_verbatim_is_allowed(self, repo):
        _workflow(repo, _build("make build", "make build ${{ inputs.target }}"))
        new = _build("make build", "make build ${{ inputs.target }}").replace(
            "make check", "make check2"
        )
        assert _judge(_write(repo, new))[0]

    def test_step_named_after_secrets_is_editable(self, repo):
        _workflow(repo, BUILD)
        assert _judge(_edit(repo, "run: make check", "run: make check --strict"))[0]


PRIVILEGED = {
    "job write permission": (
        "    runs-on: ubuntu-latest\n    strategy",
        "    runs-on: ubuntu-latest\n    permissions:\n      contents: write\n    strategy",
        "write permissions",
    ),
    "job write-all": (
        "    runs-on: ubuntu-latest\n    strategy",
        "    runs-on: ubuntu-latest\n    permissions: write-all\n    strategy",
        "write permissions",
    ),
    "inherited write": ("  contents: read\n", "  contents: write\n", "write permissions"),
    "inherited write-all": ("permissions:\n  contents: read\n", "permissions: write-all\n", "write permissions"),
    "top-level id-token": ("  contents: read\n", "  contents: read\n  id-token: write\n", "id-token"),
    "job id-token beside read": (
        "    runs-on: ubuntu-latest\n    strategy",
        "    runs-on: ubuntu-latest\n    permissions:\n      contents: read\n      id-token: write\n    strategy",
        "id-token",
    ),
    "environment": (
        "    runs-on: ubuntu-latest\n    strategy",
        "    runs-on: ubuntu-latest\n    environment: ci\n    strategy",
        "environment",
    ),
    "job env secret": (
        "    runs-on: ubuntu-latest\n    strategy",
        "    runs-on: ubuntu-latest\n    env:\n      T: ${{ secrets.X }}\n    strategy",
        "secrets or token",
    ),
    "top-level env secret": (
        "permissions:\n",
        "env:\n  T: ${{ secrets.X }}\npermissions:\n",
        "secrets or token",
    ),
    "step secret": (
        "      - run: make build\n",
        "      - run: make build\n        env:\n          NPM: ${{ secrets.NPM_TOKEN }}\n",
        "secrets or token",
    ),
}


class TestPrivilegedJobs:
    @pytest.mark.parametrize("case", sorted(PRIVILEGED))
    def test_step_edit_in_privileged_job_asks(self, repo, case):
        old, new, why = PRIVILEGED[case]
        _workflow(repo, _build(old, new))
        allowed, reason = _judge(_edit(repo, "run: make check", "run: make check --strict"))
        assert not allowed
        assert "job `build` is privileged" in reason and why in reason, reason

    def test_reusable_workflow_job(self, repo):
        text = BUILD + "  call:\n    uses: org/repo/.github/workflows/x.yml@v1\n    with:\n      a: b\n"
        _workflow(repo, text)
        assert _judge(_write(repo, text.replace("a: b", "a: c")))[0] is False
        _, reason = _judge(_write(repo, text + "    name: renamed\n"))
        assert "reusable workflow call" in reason

    @pytest.mark.parametrize(
        "permissions",
        ["permissions: read-all\n", "permissions: {}\n", "permissions:\n  contents: read\n  id-token: none\n"],
    )
    def test_read_only_permissions_are_unprivileged(self, repo, permissions):
        text = BUILD.replace("permissions:\n  contents: read\n", permissions)
        _workflow(repo, text)
        assert _judge(_edit(repo, "run: make check", "run: make check --strict"))[0]

    def test_no_permissions_block_is_not_seen(self, repo):
        text = BUILD.replace("permissions:\n  contents: read\n", "")
        _workflow(repo, text)
        assert _judge(_edit(repo, "run: make check", "run: make check --strict"))[0]

    def test_swapping_a_secret_in_a_privileged_job_asks(self, repo):
        text = _build("        run: make check\n", "        run: make check\n        env:\n          T: ${{ secrets.NPM_TOKEN }}\n")
        _workflow(repo, text)
        assert not _judge(_edit(repo, "secrets.NPM_TOKEN", "secrets.AWS_PROD_KEY"))[0]

    @pytest.mark.parametrize(
        "old,new,allowed",
        [
            ("    runs-on: ubuntu-latest\n", "    runs-on: ubuntu-latest\n    timeout-minutes: 5\n", True),
            ("    runs-on: ubuntu-latest\n", "    runs-on: ubuntu-latest\n    continue-on-error: true\n", True),
            ("    runs-on: ubuntu-latest\n", "    runs-on: ubuntu-latest\n    needs: []\n", False),
        ],
    )
    def test_job_keys_on_unprivileged_job(self, repo, old, new, allowed):
        _workflow(repo, BUILD)
        assert _judge(_write(repo, _build(old, new)))[0] is allowed


class TestTriggersWithOtherEvents:
    def test_paths_change_beside_schedule_and_dispatch(self, repo):
        _workflow(repo, BUILD)
        new = _build("paths: [src/**]", "paths: [src/**, lib/**]")
        assert _judge(_write(repo, new), FILTERS)[0]

    def test_schedule_change_asks(self, repo):
        _workflow(repo, BUILD)
        assert not _judge(_write(repo, _build("0 3 * * *", "0 4 * * *")), BOTH)[0]

    def test_dispatch_given_inputs_asks(self, repo):
        _workflow(repo, BUILD)
        new = _build("  workflow_dispatch:\n", "  workflow_dispatch:\n    inputs:\n      x: {}\n")
        assert not _judge(_write(repo, new), BOTH)[0]

    @pytest.mark.parametrize("values,allowed", [(BOTH, True), (FILTERS, False)])
    def test_on_as_a_list_with_a_step_edit(self, repo, values, allowed):
        text = BUILD.replace(BUILD[BUILD.index("on:"):BUILD.index("permissions:")], "on: [push, workflow_dispatch]\n")
        _workflow(repo, text)
        assert _judge(_edit(repo, "run: make check", "run: make check2"), values)[0] is allowed

    def test_on_list_changed_asks(self, repo):
        text = BUILD.replace(BUILD[BUILD.index("on:"):BUILD.index("permissions:")], "on: [push]\n")
        _workflow(repo, text)
        assert not _judge(_edit(repo, "on: [push]", "on: [push, pull_request]"), BOTH)[0]


class TestBounds:
    @pytest.mark.parametrize("depth", [1000, 5000, 60000])
    @pytest.mark.parametrize("side", ["before", "after"])
    def test_deep_flow_nesting_asks_fast(self, repo, depth, side):
        nested = "x: " + "[" * depth + "]" * depth + "\n"
        if side == "before":
            _workflow(repo, CI + nested)
            call = _write(repo, CI)
        else:
            call = _write(repo, CI + nested)
        started = time.monotonic()
        allowed, reason = _judge(call, BOTH)
        assert not allowed and ("deep" in reason or "KiB" in reason), reason
        assert time.monotonic() - started < 1

    def test_deep_block_nesting_asks_fast(self, repo):
        nested = "x:\n" + "".join(" " * (i + 1) + f"k{i}:\n" for i in range(150))
        started = time.monotonic()
        allowed, reason = _judge(_write(repo, CI + nested), BOTH)
        assert not allowed and "deep" in reason
        assert time.monotonic() - started < 1

    def test_moderate_nesting_is_still_analysed(self, repo):
        new = CI.replace("  FOO: bar", "  FOO: bar\n  NESTED: " + "[" * 10 + "]" * 10)
        _, reason = _judge(_write(repo, new), BOTH)
        assert "`env`" in reason

    def test_deadline_ends_in_ask(self, repo, monkeypatch):
        monkeypatch.setattr(workflow_edit, "ANALYSIS_SECONDS", -1.0)
        allowed, reason = _judge(_edit(repo, "make lint", "make lint2"))
        assert not allowed and "too long" in reason


class TestRepositoryScope:
    def test_nested_repository_asks(self, repo):
        nested = repo / "vendor" / "lib"
        (nested / ".git").mkdir(parents=True)
        (nested / ".github" / "workflows").mkdir(parents=True)
        (nested / ".github" / "workflows" / "ci.yml").write_text(CI)
        allowed, reason = _judge(_edit(repo, "make lint", "make lint2", path="vendor/lib/.github/workflows/ci.yml"))
        assert not allowed and "this session's config" in reason

    def test_other_repository_asks(self, repo, tmp_path):
        other = tmp_path / "other"
        (other / ".git").mkdir(parents=True)
        (other / ".github" / "workflows").mkdir(parents=True)
        (other / ".github" / "workflows" / "ci.yml").write_text(CI)
        tool_input = {
            "file_path": str(other / ".github/workflows/ci.yml"),
            "old_string": "make lint",
            "new_string": "make lint2",
        }
        call = claude_call({"tool_name": "Edit", "tool_input": tool_input, "cwd": str(repo)})
        assert not _judge(call)[0]

    def test_session_inside_nested_repository_uses_its_own(self, repo):
        nested = repo / "vendor" / "lib"
        (nested / ".git").mkdir(parents=True)
        (nested / ".github" / "workflows").mkdir(parents=True)
        (nested / ".github" / "workflows" / "ci.yml").write_text(CI)
        tool_input = {
            "file_path": str(nested / ".github/workflows/ci.yml"),
            "old_string": "make lint",
            "new_string": "make lint2",
        }
        call = claude_call({"tool_name": "Edit", "tool_input": tool_input, "cwd": str(nested)})
        assert _judge(call)[0]


# ---------------------------------------------------------------------------
# Review round 2: bounded scanning, expressions by field, run-name, scripts
# ---------------------------------------------------------------------------


def _scripted(body: str) -> str:
    return (
        "name: ci\non: push\npermissions:\n  contents: read\njobs:\n  build:\n"
        "    runs-on: ubuntu-latest\n    steps:\n      - run: |\n          echo "
        + body
        + "\n"
    )


class TestBoundedScanning:
    @pytest.mark.parametrize(
        "body",
        [
            "${{ ]] " * 35_714,  # the reviewer's c9 shape: 250 KB, never closed
            "${{ ]] " * 9_000,  # the same shape under the size cap
            "${{ ]] " * 400,  # under the expression cap: the scanner refuses
            "${{ ' " * 400,  # an unbalanced quote
            "${{ 'a' }} " * 600,  # over the expression cap
            "x" * 70_000,  # over the size cap
        ],
    )
    @pytest.mark.parametrize("side", ["before", "after"])
    def test_hostile_shapes_ask_fast(self, repo, body, side):
        if side == "before":
            _workflow(repo, _scripted(body))
            call = _write(repo, _scripted("ok"))
        else:
            _workflow(repo, _scripted("ok"))
            call = _write(repo, _scripted(body))
        started = time.monotonic()
        allowed, reason = _judge(call, BOTH)
        elapsed = time.monotonic() - started
        assert not allowed, reason
        assert elapsed < 0.5, elapsed

    def test_quoted_close_does_not_end_an_expression(self):
        assert expr_mod.expressions("a ${{ format('}}', github.event.x) }} b") == (
            "format('}}', github.event.x)",
        )
        assert expr_mod.expressions("${{ 'it''s' }}") == ("'it''s'",)

    def test_quoted_close_hiding_untrusted_input_asks(self, repo):
        _workflow(repo, BUILD)
        new = _build("make build", "make build ${{ format('}}', github.event.issue.title) }}")
        assert not _judge(_write(repo, new))[0]

    @pytest.mark.parametrize("text", ["${{ x", "${{ 'x }}", "${{ 'a'' }}"])
    def test_unterminated_or_unbalanced_refuses(self, text):
        with pytest.raises(workflow_yaml.Refused):
            expr_mod.expressions(text)

    def test_scanner_is_linear(self):
        started = time.monotonic()
        expr_mod.expressions.__wrapped__("${{ '' }} " * 200_000)
        assert time.monotonic() - started < 1

    def test_hard_timer_ends_a_stuck_analysis(self, repo, monkeypatch):
        monkeypatch.setattr(workflow_edit, "ANALYSIS_SECONDS", 0.2)
        monkeypatch.setattr(workflow_edit, "_compare", lambda *_a: time.sleep(5))
        started = time.monotonic()
        allowed, reason = _judge(_edit(repo, "make lint", "make lint2"))
        assert not allowed and "too long" in reason
        assert time.monotonic() - started < 1

    def test_timer_restores_the_previous_handler(self, repo):
        import signal

        before = signal.getsignal(signal.SIGALRM)
        _judge(_edit(repo, "make lint", "make lint2"))
        assert signal.getsignal(signal.SIGALRM) is before
        assert signal.getitimer(signal.ITIMER_REAL) == (0.0, 0.0)


class TestExpressionsByField:
    @pytest.mark.parametrize(
        "before_step,after_step",
        [
            (  # inline an env value into the script
                "      - run: echo \"$T\"\n        env:\n          T: ${{ github.event.pull_request.title }}\n",
                "      - run: echo \"${{ github.event.pull_request.title }}\"\n        env:\n          T: ${{ github.event.pull_request.title }}\n",
            ),
            (  # copy an if expression into the script
                "      - run: echo hi\n        if: contains(github.event.head_commit.message, 'x')\n",
                "      - run: echo ${{ github.event.head_commit.message }}\n        if: contains(github.event.head_commit.message, 'x')\n",
            ),
            (  # move from one step's env into another step's script
                "      - run: echo a\n        env:\n          T: ${{ inputs.target }}\n      - run: echo b\n",
                "      - run: echo a\n        env:\n          T: ${{ inputs.target }}\n      - run: echo ${{ inputs.target }}\n",
            ),
            (  # a second copy of a script expression
                "      - run: echo ${{ inputs.target }}\n",
                "      - run: echo ${{ inputs.target }} ${{ inputs.target }}\n",
            ),
        ],
    )
    def test_moving_an_expression_into_a_script_asks(self, repo, before_step, after_step):
        _workflow(repo, _build("      - run: make build\n", before_step))
        assert not _judge(_write(repo, _build("      - run: make build\n", after_step)))[0]

    def test_existing_script_expression_kept_is_allowed(self, repo):
        step = "      - run: echo ${{ inputs.target }}\n"
        _workflow(repo, _build("      - run: make build\n", step))
        new = _build("      - run: make build\n", step).replace("make check", "make check2")
        assert _judge(_write(repo, new))[0]

    def test_script_expression_moved_between_steps_is_allowed(self, repo):
        _workflow(repo, _build("      - run: make build\n", "      - run: echo ${{ inputs.t }}\n"))
        new = _build(
            "      - name: check no secrets leak\n        run: make check\n      - run: make build\n",
            "      - name: check no secrets leak\n        run: make check ${{ inputs.t }}\n      - run: make build\n",
        )
        assert _judge(_write(repo, new))[0]

    @pytest.mark.parametrize(
        "kind,text,allowed",
        [
            ("env", "${{ env.X }}", True),
            ("env", "${{ steps.a.outputs.b }}", True),
            ("env", "${{ needs.a.outputs.b }}", True),
            ("env", "${{ github.ref_name }}", True),
            ("if", "steps.a.outputs.b == 'x'", True),
            ("run", "${{ env.X }}", False),
            ("run", "${{ steps.a.outputs.b }}", False),
            ("run", "${{ needs.a.outputs.b }}", False),
            ("run", "${{ github.ref_name }}", False),
            ("run", "${{ github.base_ref }}", False),
            ("run", "${{ matrix.os }} ${{ runner.os }} ${{ github.sha }}", True),
            ("run", "${{ github.repository }} ${{ github.event_name }}", True),
        ],
    )
    def test_indirect_input_in_scripts(self, repo, kind, text, allowed):
        _workflow(repo, BUILD)
        if kind == "run":
            new = _build("run: make build", f"run: make build {text}")
        elif kind == "env":
            new = _build("      - run: make build\n", f"      - run: make build\n        env:\n          X: {text}\n")
        else:
            new = _build("      - run: make build\n", f"      - run: make build\n        if: {text}\n")
        got, reason = _judge(_write(repo, new))
        assert got is allowed, reason

    def test_raw_untrusted_mention_in_a_script_asks(self, repo):
        _workflow(repo, BUILD)
        new = _build("run: make build", "run: jq .github.event.issue.title \"$GITHUB_EVENT_PATH\"; echo github.event")
        assert not _judge(_write(repo, new))[0]


class TestNames:
    @pytest.mark.parametrize(
        "old,new,allowed",
        [
            ("name: Build\n", "name: Build and test\n", True),
            ("name: Build\n", "name: Build\nrun-name: Build ${{ github.sha }}\n", False),
            ("name: Build\n", "name: Build\nrun-name: ${{ secrets.X }}\n", False),
            ("      - name: check no secrets leak\n", "      - name: check ${{ secrets.X }}\n", False),
            ("      - name: check no secrets leak\n", "      - name: check ${{ inputs.x }}\n", False),
            ("      - name: check no secrets leak\n", "      - name: check ${{ matrix.os }}\n", True),
            ("    runs-on: ubuntu-latest\n", "    runs-on: ubuntu-latest\n    name: ${{ github.event.x }}\n", False),
        ],
    )
    def test_names(self, repo, old, new, allowed):
        _workflow(repo, BUILD)
        assert _judge(_write(repo, _build(old, new)))[0] is allowed


class TestLinkedWorktree:
    @pytest.fixture
    def main_and_worktree(self, tmp_path):
        main = tmp_path / "main"
        main.mkdir()
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com"]
        subprocess.run([*git, "init", "-q", str(main)], check=True)
        (main / ".github" / "workflows").mkdir(parents=True)
        (main / ".github" / "workflows" / "x.yml").write_text(CI)
        subprocess.run([*git, "-C", str(main), "add", "-A"], check=True)
        subprocess.run([*git, "-C", str(main), "commit", "-qm", "init"], check=True)
        tree = main / ".maverick" / "worktrees" / "7"
        subprocess.run(
            [*git, "-C", str(main), "worktree", "add", "-q", "-b", "feat/7", str(tree)], check=True
        )
        return main, tree

    def _call(self, cwd: Path, file: Path):
        tool_input = {"file_path": str(file), "old_string": "make lint", "new_string": "make lint2"}
        return claude_call({"tool_name": "Edit", "tool_input": tool_input, "cwd": str(cwd)})

    def test_cwd_in_main_checkout_file_in_worktree(self, main_and_worktree):
        main, tree = main_and_worktree
        allowed, reason = _judge(self._call(main, tree / ".github/workflows/x.yml"))
        assert allowed, reason

    def test_relative_path_worktree_from_both_ends(self, main_and_worktree, tmp_path):
        main, _ = main_and_worktree
        tree = tmp_path / "rel"
        added = subprocess.run(
            ["git", "-C", str(main), "-c", "worktree.useRelativePaths=true",
             "worktree", "add", "-q", "-b", "feat/8", str(tree)],
            capture_output=True,
        )
        if added.returncode != 0 or (tree / ".git").read_text().startswith("gitdir: /"):
            pytest.skip("this git does not write relative worktree paths")
        allowed, reason = _judge(self._call(main, tree / ".github/workflows/x.yml"))
        assert allowed, reason
        assert _judge(self._call(tree, main / ".github/workflows/x.yml"))[0]

    def test_relative_back_link_naming_another_checkout_asks(self, main_and_worktree):
        main, tree = main_and_worktree
        (main / ".git" / "worktrees" / "7" / "gitdir").write_text("../../../elsewhere/.git\n")
        assert not _judge(self._call(main, tree / ".github/workflows/x.yml"))[0]

    def test_cwd_in_worktree_file_in_main(self, main_and_worktree):
        main, tree = main_and_worktree
        assert _judge(self._call(tree, main / ".github/workflows/x.yml"))[0]

    def test_other_repository_still_asks(self, main_and_worktree, tmp_path):
        main, _ = main_and_worktree
        other = tmp_path / "other"
        subprocess.run(["git", "init", "-q", str(other)], check=True)
        (other / ".github" / "workflows").mkdir(parents=True)
        (other / ".github" / "workflows" / "x.yml").write_text(CI)
        assert not _judge(self._call(main, other / ".github/workflows/x.yml"))[0]

    def test_through_the_scope_guard(self, main_and_worktree):
        main, tree = main_and_worktree
        _configure(main, STEPS)
        call = self._call(main, tree / ".github/workflows/x.yml")
        assert scope_guard.decide(call).decision == scope_guard.ALLOW

    def _forged(self, main: Path, tmp_path: Path, name: str) -> Path:
        forged = tmp_path / "forged"
        (forged / ".github" / "workflows").mkdir(parents=True)
        (forged / ".github" / "workflows" / "x.yml").write_text(CI)
        (forged / ".git").write_text(f"gitdir: {main / '.git' / 'worktrees' / name}\n")
        return forged

    def test_hand_written_git_file_pointing_at_an_existing_worktree_asks(
        self, main_and_worktree, tmp_path
    ):
        main, _ = main_and_worktree
        forged = self._forged(main, tmp_path, "7")
        assert not _judge(self._call(main, forged / ".github/workflows/x.yml"))[0]

    def test_hand_written_git_file_pointing_at_the_common_dir_asks(
        self, main_and_worktree, tmp_path
    ):
        main, _ = main_and_worktree
        forged = tmp_path / "forged2"
        (forged / ".github" / "workflows").mkdir(parents=True)
        (forged / ".github" / "workflows" / "x.yml").write_text(CI)
        (forged / ".git").write_text(f"gitdir: {main / '.git'}\n")
        assert not _judge(self._call(main, forged / ".github/workflows/x.yml"))[0]

    def test_worktree_whose_back_link_is_wrong_asks(self, main_and_worktree):
        main, tree = main_and_worktree
        (main / ".git" / "worktrees" / "7" / "gitdir").write_text("/elsewhere/.git\n")
        assert not _judge(self._call(main, tree / ".github/workflows/x.yml"))[0]


class TestScriptFields:
    @pytest.mark.parametrize(
        "old,new,allowed",
        [
            ("        run: make check\n", "        run: make check\n        shell: bash\n", True),
            ("        run: make check\n", "        run: make check\n        shell: pwsh\n", True),
            ("        run: make check\n", "        run: make check\n        shell: bash -e {0}\n", False),
            (
                "        run: make check\n",
                "        run: make check\n        working-directory: ${{ steps.a.outputs.dir }}\n",
                False,
            ),
            (
                "        run: make check\n",
                "        run: make check\n        working-directory: ${{ matrix.os }}\n",
                True,
            ),
            (
                "        run: make check\n",
                "        run: make check\n        shell: bash ${{ env.X }} {0}\n",
                False,
            ),
        ],
    )
    def test_shell_and_working_directory(self, repo, old, new, allowed):
        _workflow(repo, BUILD)
        got, reason = _judge(_write(repo, _build(old, new)))
        assert got is allowed, reason

    def test_expression_cannot_move_from_working_directory_into_run(self, repo):
        before = _build(
            "        run: make check\n",
            "        run: make check\n        working-directory: ${{ steps.a.outputs.dir }}\n",
        )
        after = _build(
            "        run: make check\n",
            "        run: cd ${{ steps.a.outputs.dir }} && make check\n",
        )
        _workflow(repo, before)
        assert not _judge(_write(repo, after))[0]

    def test_script_edit_beside_an_existing_working_directory_expression(self, repo):
        before = _build(
            "        run: make check\n",
            "        run: make check\n        working-directory: ${{ steps.a.outputs.dir }}\n",
        )
        _workflow(repo, before)
        assert _judge(_edit(repo, "run: make check", "run: make check --strict"))[0]

    def test_existing_custom_shell_kept_is_allowed(self, repo):
        shelled = _build("        run: make check\n", "        run: make check\n        shell: bash -e {0}\n")
        _workflow(repo, shelled)
        assert _judge(_edit(repo, "run: make check", "run: make check --strict"))[0]

    def test_existing_custom_shell_changed_asks(self, repo):
        shelled = _build("        run: make check\n", "        run: make check\n        shell: bash -e {0}\n")
        _workflow(repo, shelled)
        assert not _judge(_edit(repo, "bash -e {0}", "bash -ex {0}"))[0]


class TestAlarmCleanup:
    def test_late_alarm_still_restores_handler_and_outer_timer(self, monkeypatch):
        import signal

        def outer(*_a):
            pass

        previous = signal.signal(signal.SIGALRM, outer)
        signal.setitimer(signal.ITIMER_REAL, 30)
        real = signal.setitimer
        calls = {"n": 0}

        def flaky(which, seconds, *rest):
            calls["n"] += 1
            result = real(which, seconds, *rest)
            if seconds == 0 and calls["n"] == 2:
                raise workflow_yaml.Refused("the analysis took too long")
            return result

        monkeypatch.setattr(workflow_edit.signal, "setitimer", flaky)
        try:
            with pytest.raises(workflow_yaml.Refused):
                with workflow_edit._alarm(5):
                    pass
            assert signal.getsignal(signal.SIGALRM) is outer
            assert real(signal.ITIMER_REAL, 0)[0] > 20
        finally:
            monkeypatch.undo()
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous)
