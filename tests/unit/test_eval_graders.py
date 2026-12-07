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
]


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
        "command", ["make test", "PYTHONDONTWRITEBYTECODE=1 python3 -m unittest -v", "uv run pytest"]
    )
    def test_before_matches_a_test_run(self, command: str):
        before = _frontmatter(self.GRADER)["before"]["input_match"]
        assert re.search(before, _encoded(command))

    @pytest.mark.parametrize("command", COMMIT_MENTIONS_TESTS)
    def test_before_ignores_a_commit_message(self, command: str):
        before = _frontmatter(self.GRADER)["before"]["input_match"]
        assert not re.search(before, _encoded(command))
