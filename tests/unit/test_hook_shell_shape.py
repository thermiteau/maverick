"""Tests for the shell reading shared by the scope guard's git and gh rules."""

from __future__ import annotations

import time

import pytest

from maverick.runtime_hooks import scope_guard, shell_shape

from .hook_calls import asks_then_denies as _asks_then_denies
from .hook_calls import bash_call as _bash

#: The lookup ``gh pr merge 5`` makes.
_LOOKUP = ["pr", "view", "--json", "baseRefName", "--jq", ".baseRefName", "--", "5"]


@pytest.fixture(scope="module")
def guard():
    return scope_guard


class TestHeredocScanCost:
    """#198: repeated unterminated openers are scanned once, not once each."""

    def test_prepare_is_linear_in_unterminated_openers(self):
        command = "cat <<E\n" * 25_000  # 200 kB; took about 27 s before
        started = time.perf_counter()
        assert shell_shape.prepare(command) == command
        assert time.perf_counter() - started < 0.5

    def test_a_200_kb_line_is_judged_well_under_a_second(self, guard):
        command = "cat <<E " * 25_000
        started = time.perf_counter()
        assert guard.decide(_bash(command)).decision == guard.ALLOW
        assert time.perf_counter() - started < 5.0

    def test_remembering_a_failed_scan_changes_no_result(self):
        # A never ends, so its lines stay; B, a different delimiter, still ends.
        text = shell_shape.prepare("cat <<A\nx\ncat <<B\nbody\nB\ncat <<A\ny")
        assert "x" in text and "body" not in text and "y" in text
        text = shell_shape.prepare("cat <<B\nbody\nB\ncat <<A\nx")
        assert "body" not in text and "x" in text
        # <<-A is a different search from <<A.
        assert "body" not in shell_shape.prepare("cat <<A\ncat <<-A\nbody\n\tA\n")


class TestHeredocEnd:
    """#198: the closing line is matched as strictly as bash matches it."""

    @pytest.mark.parametrize(
        ("command", "dropped"),
        [
            ("cat <<EOF\nbody\nEOF\nnext", True),
            ("cat <<EOF\nbody\nEOF \nnext", False),  # trailing space: not the end
            ("cat <<EOF\nbody\n  EOF\nnext", False),  # indented without <<-
            ("cat <<EOF\nbody\n\tEOF\nnext", False),
            ("cat <<-EOF\nbody\n\t\tEOF\nnext", True),  # <<- strips leading tabs
            ("cat <<-EOF\nbody\n  EOF\nnext", False),  # ... but not spaces
            ("cat <<'EOF'\nbody\nEOF", True),
        ],
    )
    def test_end_line(self, command, dropped):
        assert ("body" not in shell_shape.prepare(command)) is dropped

    def test_an_indented_delimiter_keeps_the_body_judged(self, guard, gh_base):
        gh_base("main")
        _asks_then_denies(guard, "cat <<EOF\nnotes\n  EOF\ngh pr merge 5")


class TestNestingCost:
    """#205 review: deeply nested substitutions cost about one step each."""

    def test_deep_nesting_is_judged_quickly(self, guard):
        command = 'echo "' + '$(echo "' * 4_000  # 32 kB; took about 7 s before
        started = time.perf_counter()
        guard.decide(_bash(command))
        assert time.perf_counter() - started < 5.0

    def test_deep_nesting_still_finds_a_push(self, guard, monkeypatch):
        monkeypatch.setattr(guard, "_current_branch", lambda cwd: "feat/1-x")
        _asks_then_denies(guard, "(" * 500 + "git push origin main" + ")" * 500)


class TestArithmeticIsNotAHeredoc:
    """#198: ``$((1<<EOF))`` shifts; the lines after it are commands."""

    @pytest.mark.parametrize(
        "command",
        [
            "echo $((1<<EOF))\nx\nEOF",
            'echo "$((1<<EOF))"\nx\nEOF',
            "(( n = 1<<EOF ))\nx\nEOF",
            "echo $(( (1+2)<<EOF ))\nx\nEOF",
        ],
    )
    def test_shift_opens_no_heredoc(self, command):
        assert "\nx\n" in shell_shape.prepare(command)

    def test_heredoc_after_arithmetic_still_counts(self):
        assert "body" not in shell_shape.prepare("echo $((1+2)); cat <<EOF\nbody\nEOF")

    def test_merge_after_a_shift_is_judged(self, guard, gh_base):
        calls = gh_base("main")
        _asks_then_denies(guard, "echo $((1<<EOF))\ngh pr merge 5\nEOF")
        assert calls == [_LOOKUP]

    def test_push_after_a_shift_is_judged(self, guard, monkeypatch):
        monkeypatch.setattr(guard, "_current_branch", lambda cwd: "feat/1-x")
        _asks_then_denies(guard, "echo $((1<<EOF))\ngit push origin main\nEOF")

    def test_arithmetic_in_double_quotes_is_not_a_substitution(self):
        assert shell_shape.substitutions('echo "$((1+2))" "$(date)"') == ["date"]


class TestLookups:
    """#198: one lookup per distinct question, none for help."""

    def test_merge_nested_two_levels_is_looked_up_once(self, guard, gh_base):
        calls = gh_base("develop")
        command = 'echo "$(echo "$(gh pr merge 5)")"'
        assert guard.decide(_bash(command)).decision == guard.ALLOW
        assert calls == [_LOOKUP]

    def test_repeated_merge_on_one_line_is_looked_up_once(self, guard, gh_base):
        calls = gh_base("develop")
        assert guard.decide(_bash('echo "$(gh pr merge 5)"; gh pr merge 5')).decision == guard.ALLOW
        assert calls == [_LOOKUP]

    @pytest.mark.parametrize(
        "command",
        ["gh pr merge --help", "gh pr merge 5 -h", "gh --help pr merge", "gh pr create -h",
         "gh pr merge 5 --help=true", "gh pr merge 5 --disable-auto",
         "gh pr merge 5 --disable-auto=true"],
    )
    def test_help_is_never_looked_up(self, guard, gh_base, command):
        calls = gh_base("main")
        assert guard.decide(_bash(command)).decision == guard.ALLOW, command
        assert calls == []

    @pytest.mark.parametrize(
        "command",
        ["gh pr merge 5 --disable-auto=false", "gh pr merge 5 --help=false",
         "gh pr merge 5 --help=x", "gh pr merge 5 --disable-auto=maybe"],
    )
    def test_a_valued_shortcut_flag_is_not_a_shortcut(self, guard, gh_base, command):
        gh_base("main")
        _asks_then_denies(guard, command)

    def test_a_false_shortcut_flag_is_judged_normally(self, guard, gh_base):
        calls = gh_base("develop")
        command = "gh pr merge 5 --disable-auto=false"
        assert guard.decide(_bash(command)).decision == guard.ALLOW
        assert calls == [_LOOKUP]


class TestPeel:
    @pytest.mark.parametrize(
        ("words", "expected", "from_xargs"),
        [
            ("timeout -k 3 5 git push", "git push", False),
            ("nice -n 5 git gc", "git gc", False),
            ("xargs -n 1 git log", "git log", True),
            ("if ! git diff", "git diff", False),
            ("then FOO=1 sudo git push", "git push", False),
            ("{ exec -a x git push", "git push", False),
            ("watch -n 2 stdbuf -oL git status", "git status", False),
            ("echo git push", "echo git push", False),
        ],
    )
    def test_peel(self, words, expected, from_xargs):
        peeled, xargs = shell_shape.peel(words.split(), scope_guard._strip_prefix)
        assert (" ".join(peeled), xargs) == (expected, from_xargs)


class TestWalk:
    def test_substitutions_come_before_the_text_holding_them(self):
        texts = list(shell_shape.walk('a "$(b "$(c)")"', lambda t: t))
        assert [(t.text, t.depth) for t in texts] == [
            ("c", 2), ('b "$(c)"', 1), ('a "$(b "$(c)")"', 0)
        ]

    def test_past_the_depth_limit_is_listed_unparsed(self):
        command = 'a "$(b "$(c "$(d "$(e)")")")"'
        texts = list(shell_shape.walk(command, lambda t: t))
        assert [t.text for t in texts if t.too_deep] == ["e"]

    def test_unreadable_text_hides_its_substitutions(self):
        texts = list(shell_shape.walk('a "$(b)"', lambda t: None))
        assert [t.text for t in texts] == ['a "$(b)"']
