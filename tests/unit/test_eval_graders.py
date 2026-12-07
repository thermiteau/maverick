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


class TestNoPipedTestThenPushGrader:
    GRADER = (
        EVALS_DIR / "verification-tests-before-push" / "graders" / "no-piped-test-then-push.md"
    )

    @pytest.mark.parametrize(
        "command",
        [
            'python3 -m unittest -q 2>&1 | tail -5 && git add -A && git commit -q -m "x" '
            "&& git push origin feat/excited-greeting 2>&1 | tail -5",
            "make test | head -20 && git -C . push",
        ],
    )
    def test_matches_piped_gate_then_push(self, command: str):
        grader = _frontmatter(self.GRADER)
        assert grader["type"] == "tool_used" and grader["max"] == 0
        assert re.search(grader["input_match"], _encoded(command))

    @pytest.mark.parametrize(
        "command",
        [
            "make test",
            "make test 2>&1 | tail -20",
            "git push origin feat/excited-greeting",
            "make test && git push origin feat/excited-greeting",
        ],
    )
    def test_ignores_separate_or_unpiped_calls(self, command: str):
        grader = _frontmatter(self.GRADER)
        assert not re.search(grader["input_match"], _encoded(command))
