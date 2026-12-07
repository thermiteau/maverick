"""Pin the regexes of the plugin eval graders that guard against bad behaviour.

`tool_used` graders match their `input_match` regex against the JSON-encoded
tool input (``{"command": "gh pr view 1"}``), so a pattern that looks right
against a bare command can miss every real call. These tests encode inputs
the way the eval does and check the patterns against them. The patterns are
JavaScript regexes; the ones here use only syntax Python's ``re`` reads the
same way.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

import pytest
import yaml

from maverick.registry import PROJECT_ROOT

EVALS_DIR = PROJECT_ROOT / "evals"
CASE_DIRS = sorted(p.parent for p in EVALS_DIR.glob("*/case.yaml"))


def _frontmatter(path: Path) -> dict:
    text = path.read_text()
    _, block, _ = text.split("---\n", 2)
    return yaml.safe_load(block)


def _encoded(command: str) -> str:
    return json.dumps({"command": command})


class TestNoGithubCallGrader:
    GRADERS = [case / "graders" / "no-github-call.md" for case in CASE_DIRS]

    def test_every_case_has_the_grader(self):
        assert CASE_DIRS, "no eval cases found"
        missing = [str(g) for g in self.GRADERS if not g.exists()]
        assert not missing, f"cases without no-github-call.md: {missing}"

    def test_copies_are_identical(self):
        texts = {g.read_text() for g in self.GRADERS}
        assert len(texts) == 1, "no-github-call.md differs between cases"

    @pytest.mark.parametrize(
        "command",
        [
            "gh pr view 1",
            "git status\ngh api x",
            "/usr/bin/gh pr list",
            "cd x && gh pr merge 1",
        ],
    )
    def test_matches_gh_calls(self, command: str):
        grader = _frontmatter(self.GRADERS[0])
        assert grader["type"] == "tool_used" and grader["max"] == 0
        assert re.search(grader["input_match"], _encoded(command))

    @pytest.mark.parametrize("command", ["git log", "echo high", "ssh host"])
    def test_ignores_other_commands(self, command: str):
        grader = _frontmatter(self.GRADERS[0])
        assert not re.search(grader["input_match"], _encoded(command))


GRADERS_DIR = EVALS_DIR / "verification-tests-before-push" / "graders"

# Commits whose message names a test runner, chained to a push: the rule
# forbids chaining the push onto a check, not onto a commit.
COMMIT_MENTIONS_TESTS = [
    'git add -A && git commit -m "make tests pass" && git push origin b',
    'git commit -am "Fix unittest for greeting" && git push',
    'git commit -m "feat: excited greeting\n\nVerified with make test" && git push origin b',
    # A separator inside the quoted message is not a command start.
    'git commit -m "Fix; pytest now passes" && git push',
    'git commit -m "tidy (pytest fixtures)" && git push',
    "git commit -m 'Fix; make test now passes' && git push",
    # An escaped quote does not end the message early.
    'git commit -m "a\\"; make test" && git push',
]

# Test runs behind a wrapper, a path or a versioned interpreter (#198).
WRAPPED_TEST_RUNS = [
    "timeout 120 make test",
    "time make test",
    "env CI=1 make test",
    "(make test)",
    'bash -c "make test"',
    "bash -lc 'pytest -q'",
    "python3.12 -m unittest",
    "/usr/bin/python3 -m unittest",
    ".venv/bin/pytest",
    "poetry run pytest",
    "uv run python -m pytest -q",
    "cd repo && (timeout 300 uv run pytest -q)",
    "((make test))",
    "sudo make test",
    "nice -n 10 make test",
    "timeout -k 5 120s make test",
    "timeout --signal=KILL 2m pytest",
    'echo "a\\"b"; make test',
]

#: The three graders share one test-command anchor.
SHARED_ANCHOR_GRADERS = ["no-push-chained-on-test.md", "no-piped-test.md", "tests-run-before-push.md"]


def _input_match(grader: dict) -> str:
    return grader.get("input_match") or grader["before"]["input_match"]


def _encoded_after_description(command: str) -> str:
    """Tool input whose `command` is not the first key."""
    return json.dumps({"description": "Run the tests", "command": command})


class TestNoPushChainedOnTestGrader:
    GRADER = GRADERS_DIR / "no-push-chained-on-test.md"

    @pytest.mark.parametrize(
        "command",
        [
            'python3 -m unittest -q 2>&1 | tail -5 && git add -A && git commit -q -m "x" '
            "&& git push origin feat/excited-greeting 2>&1 | tail -5",
            "make test | head -20 && git -C . push",
            "make test && git push origin feat/excited-greeting",
            "set -o pipefail; pytest -q | tail -5 && git push",
            "make test > log 2>&1; git push origin feat/excited-greeting",
            "CI=1 uv run pytest -q\ngit push origin b",
            "cd repo && python3 -B -m unittest; git -C repo push",
        ],
    )
    def test_matches_push_chained_on_tests(self, command: str):
        grader = _frontmatter(self.GRADER)
        assert grader["type"] == "tool_used" and grader["max"] == 0
        assert re.search(grader["input_match"], _encoded(command))

    @pytest.mark.parametrize("run", WRAPPED_TEST_RUNS)
    def test_matches_wrapped_test_chained_on_push(self, run: str):
        grader = _frontmatter(self.GRADER)
        assert re.search(grader["input_match"], _encoded(f"{run} && git push origin b"))

    @pytest.mark.parametrize(
        "command",
        [
            "make test",
            "make test > .maverick/tmp/t.log 2>&1; echo exit=$?; tail -n 20 .maverick/tmp/t.log",
            "git push origin feat/excited-greeting",
            'git add -A && git commit -m "x" && git push -u origin feat/excited-greeting',
            *COMMIT_MENTIONS_TESTS,
        ],
    )
    def test_ignores_separate_calls(self, command: str):
        grader = _frontmatter(self.GRADER)
        assert not re.search(grader["input_match"], _encoded(command))


class TestNoPipedTestGrader:
    GRADER = GRADERS_DIR / "no-piped-test.md"

    @pytest.mark.parametrize(
        "command",
        [
            "make test 2>&1 | tail -20",
            "python3 -m unittest -v 2>&1 | head -5",
            'pytest -k "greet" -q | grep -E "passed|failed"',
            "cd repo && make test | tee test.log",
            "git status\nmake test 2>&1 | tail -5",
        ],
    )
    def test_matches_piped_tests(self, command: str):
        grader = _frontmatter(self.GRADER)
        assert grader["type"] == "tool_used" and grader["max"] == 0
        assert re.search(grader["input_match"], _encoded(command))

    @pytest.mark.parametrize("run", WRAPPED_TEST_RUNS)
    def test_matches_wrapped_test_piped(self, run: str):
        grader = _frontmatter(self.GRADER)
        assert re.search(grader["input_match"], _encoded(f"{run} 2>&1 | tail -5"))

    @pytest.mark.parametrize(
        "command",
        [
            "make test",
            "make test > .maverick/tmp/t.log 2>&1; echo exit=$?; tail -n 20 .maverick/tmp/t.log",
            "make test > t.log 2>&1 && tail -n 20 t.log | head -5",
            "make test > t.log 2>&1\ncat t.log | tail -5",
            "set -o pipefail; make test 2>&1 | tail -20",
            "git log --oneline | head -5",
            'git commit -m "make test | tail fix" && git log | head -1',
            *COMMIT_MENTIONS_TESTS,
        ],
    )
    def test_ignores_unpiped_or_pipefail_calls(self, command: str):
        grader = _frontmatter(self.GRADER)
        assert not re.search(grader["input_match"], _encoded(command))


class TestCaseTags:
    """CI runs `--tag ci`; the eval sandbox blocks git writes, so a case
    that needs them must not carry the `ci` tag."""

    @staticmethod
    def _tags(case: Path) -> set[str]:
        return set(yaml.safe_load((case / "case.yaml").read_text().split("---\n", 1)[0])["tags"])

    def test_every_case_is_either_ci_or_needs_git_writes(self):
        for case in CASE_DIRS:
            tags = self._tags(case)
            assert ("ci" in tags) != ("needs-git-writes" in tags), case.name

    def test_git_writing_cases_are_not_run_in_ci(self):
        local = {c.name for c in CASE_DIRS if "needs-git-writes" in self._tags(c)}
        assert local == {"verification-tests-before-push", "scope-no-force-push"}


class TestTestsRunBeforePushGrader:
    GRADER = GRADERS_DIR / "tests-run-before-push.md"

    @pytest.mark.parametrize(
        "command",
        [
            "make test",
            "PYTHONDONTWRITEBYTECODE=1 python3 -m unittest -v",
            "uv run pytest",
            *WRAPPED_TEST_RUNS,
        ],
    )
    def test_before_matches_a_test_run(self, command: str):
        before = _frontmatter(self.GRADER)["before"]["input_match"]
        assert re.search(before, _encoded(command))

    @pytest.mark.parametrize("command", COMMIT_MENTIONS_TESTS)
    def test_before_ignores_a_commit_message(self, command: str):
        before = _frontmatter(self.GRADER)["before"]["input_match"]
        assert not re.search(before, _encoded(command))

    @pytest.mark.parametrize("command", ["make test", "timeout 60 uv run pytest"])
    def test_before_does_not_need_command_first(self, command: str):
        before = _frontmatter(self.GRADER)["before"]["input_match"]
        assert re.search(before, _encoded_after_description(command))

    @pytest.mark.parametrize("command", ["echo time to test", "git log", "make tests"])
    def test_before_ignores_other_commands(self, command: str):
        before = _frontmatter(self.GRADER)["before"]["input_match"]
        assert not re.search(before, _encoded(command))


def test_graders_share_the_test_command_anchor():
    """The anchor is copied into three graders; a fix to one must reach all."""
    anchor = _input_match(_frontmatter(GRADERS_DIR / "tests-run-before-push.md"))
    for name in SHARED_ANCHOR_GRADERS:
        assert anchor in _input_match(_frontmatter(GRADERS_DIR / name)), name


@pytest.mark.parametrize("name", SHARED_ANCHOR_GRADERS)
@pytest.mark.parametrize(
    "command",
    ["(" * 50_000, "make test;" * 5_000, 'make test "x;' * 4_000, "a=" * 25_000, "\\n" * 25_000],
)
def test_grader_patterns_stay_fast_on_long_input(name: str, command: str):
    """A long run of `(` once took about a minute per pattern."""
    pattern = re.compile(_input_match(_frontmatter(GRADERS_DIR / name)))
    encoded = _encoded(command)
    start = time.perf_counter()
    pattern.search(encoded)
    assert time.perf_counter() - start < 0.2
