"""Shell text as bash reads it, shared by the scope guard's git and gh rules.

The tokenizer in :mod:`.scope_guard` splits on newlines and keeps a quoted
string as one word. That is right for most rules, but the git and gh rules
must also know:

- that heredoc bodies are text, not commands (:func:`prepare` removes them);
- that a backslash-newline joins two lines, as bash does, except inside
  single quotes, inside a comment, or after an escaped backslash;
- that ``$((1<<EOF))`` is arithmetic, not a heredoc opener;
- which commands run inside a double-quoted ``$( … )`` or backticks, so they
  can be judged like any other command (:func:`substitutions`, and
  :func:`walk`, which applies both recursively up to :data:`MAX_DEPTH`);
- which command a keyword or wrapper runs (:func:`peel`: ``if``, ``!``,
  ``{``, ``timeout 5``, ``nice``, ``xargs``, ``exec``, ``stdbuf``, ``watch``);
- which text is executable at all, for the gh rule's regex fallback on
  lines the tokenizer cannot read (:func:`executable_text`).

The scanners are small state machines over quotes, comments and
substitutions. They never raise on odd input; unbalanced text just ends in
whatever state it reached. Each is linear in the length of the text.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Generic, TypeVar

_OPENER_RE = re.compile(r"<<(-?)[ \t]*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\2")
_WORD_BREAK = frozenset(" \t\n;&|(")

#: How deep :func:`walk` follows substitutions inside substitutions.
MAX_DEPTH = 3

#: Shell keywords, and wrappers that run the rest of their words as a
#: command (with the options that take a value). :func:`peel` removes them
#: so ``timeout 5 git push`` is judged as ``git push``.
KEYWORDS = frozenset({"if", "then", "do", "else", "elif", "while", "until", "!", "{"})
WRAPPERS: dict[str, tuple[str, ...]] = {
    "timeout": ("-s", "--signal", "-k", "--kill-after"),
    "nice": ("-n", "--adjustment"),
    "xargs": ("-n", "-I", "-L", "-P", "-d", "-s", "-E", "-a", "--max-args", "--replace",
              "--max-lines", "--max-procs", "--delimiter", "--arg-file", "--eof"),
    "stdbuf": ("-i", "-o", "-e", "--input", "--output", "--error"),
    "watch": ("-n", "--interval"),
    "exec": ("-a",),
}

#: A wrapper option that changes directory before running the command
#: (``env -C dir``, ``env --chdir=dir``, ``sudo -D dir``): like a ``cd``.
CHDIR_FLAG_RE = re.compile(r"^(-[A-Za-z]*[CD].*|--chdir(=.*)?)$")


@lru_cache(maxsize=4096)
def command_name(word: str) -> str:
    """``Path(word).name``, cached: it runs for every word of every command."""
    return Path(word).name


def _comment_starts(command: str, i: int) -> bool:
    return command[i] == "#" and (i == 0 or command[i - 1] in _WORD_BREAK)


def _heredoc_end(command: str, start: int, delimiter: str, strip_tabs: bool) -> int | None:
    """Index of the newline ending *delimiter*'s line at or after *start*.

    As strict as bash: the line is exactly the delimiter, or, for ``<<-``,
    the delimiter after leading tabs.
    """
    j = start
    while j <= len(command):
        k = command.find("\n", j)
        end = len(command) if k < 0 else k
        line = command[j:end]
        if (line.lstrip("\t") if strip_tabs else line) == delimiter:
            return end
        if k < 0:
            return None
        j = k + 1
    return None


def prepare(command: str) -> str:
    """*command* as bash reads it: continuations joined, heredoc bodies gone.

    A heredoc opener counts only outside quotes, comments and arithmetic
    (inside a ``$( … )`` it counts, as it does in bash). A body is removed
    only when its closing delimiter is found; an unterminated one stays to be
    judged.
    """
    out: list[str] = []
    stack = ["code"]
    pending: list[tuple[str, bool]] = []
    # Delimiters already searched for to the end of the text without a
    # match: every later search would fail too, so none is repeated (#198).
    unterminated: set[tuple[str, bool]] = set()
    i = 0
    n = len(command)
    while i < n:
        state, ch = stack[-1], command[i]
        if state == "sq":
            if ch == "'":
                stack.pop()
        elif state == "comment":
            if ch == "\n":
                stack.pop()
                continue
        elif ch == "\\":
            if command.startswith("\\\n", i):
                i += 2  # a continuation: bash drops both characters
                continue
            out.append(command[i:i + 2])
            i += 2
            continue
        elif state in ("arith", "aparen"):
            if ch == "(":
                stack.append("aparen")
            elif ch == ")" and state == "arith" and command.startswith("))", i):
                stack.pop()
                out.append("))")
                i += 2
                continue
            elif ch == ")":
                stack.pop()
        elif state == "dq":
            if ch == '"':
                stack.pop()
            elif command.startswith("$((", i):
                stack.append("arith")
                out.append("$((")
                i += 3
                continue
            elif command.startswith("$(", i):
                stack.append("sub")
                out.append("$(")
                i += 2
                continue
            elif ch == "`":
                stack.append("bt")
        elif command.startswith("$((", i) or command.startswith("((", i):
            stack.append("arith")
            width = 3 if ch == "$" else 2
            out.append(command[i:i + width])
            i += width
            continue
        elif ch == "'":
            stack.append("sq")
        elif ch == '"':
            stack.append("dq")
        elif ch == "`":
            if state == "bt":
                stack.pop()
            else:
                stack.append("bt")
        elif ch == "(":
            stack.append("paren")
        elif ch == ")" and state in ("sub", "paren"):
            stack.pop()
        elif _comment_starts(command, i):
            stack.append("comment")
        elif command.startswith("<<", i) and not command.startswith("<<<", i):
            match = _OPENER_RE.match(command, i)
            if match and command[i - 1:i] != "<":
                pending.append((match.group(3), match.group(1) == "-"))
                out.append(match.group(0))
                i = match.end()
                continue
        elif ch == "\n" and pending:
            out.append("\n")
            i += 1
            for heredoc in pending:
                end = None if heredoc in unterminated else _heredoc_end(command, i, *heredoc)
                if end is None:
                    unterminated.add(heredoc)
                    break  # unterminated: leave the text to be judged
                i = end
            pending = []
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def substitutions(command: str) -> list[str]:
    """The commands inside double-quoted ``$( … )`` and inside backticks.

    Only the outermost of each; the caller judges them recursively. An
    unquoted ``$( … )`` is not listed: the tokenizer already splits it into
    its own commands. Arithmetic (``"$((1+2))"``) is not a command.
    """
    found: list[str] = []
    # Each entry: (state, start of a recorded capture or -1).
    stack: list[tuple[str, int]] = [("code", -1)]
    captures = 0
    i = 0
    n = len(command)
    while i < n:
        state, ch = stack[-1][0], command[i]
        if state == "sq":
            if ch == "'":
                stack.pop()
        elif state == "comment":
            if ch == "\n":
                stack.pop()
                continue
        elif ch == "\\":
            i += 2
            continue
        elif state == "dq" and command.startswith("$((", i):
            stack.extend([("paren", -1), ("paren", -1)])
            i += 3
            continue
        elif state == "dq" and command.startswith("$(", i):
            stack.append(("sub", i + 2 if captures == 0 else -1))
            captures += 1
            i += 2
            continue
        elif state == "dq" and ch == '"':
            stack.pop()
        elif ch == "`" and state == "bt":
            _, start = stack.pop()
            captures -= 1
            if start >= 0:
                found.append(command[start:i])
        elif ch == "`":
            stack.append(("bt", i + 1 if captures == 0 else -1))
            captures += 1
        elif state == "dq":
            pass
        elif ch == "'":
            stack.append(("sq", -1))
        elif ch == '"':
            stack.append(("dq", -1))
        elif ch == "(":
            stack.append(("paren", -1))
        elif ch == ")" and state in ("sub", "paren"):
            _, start = stack.pop()
            if state == "sub":
                captures -= 1
                if start >= 0:
                    found.append(command[start:i])
        elif _comment_starts(command, i):
            stack.append(("comment", -1))
        i += 1
    return found


T = TypeVar("T")


@dataclass
class Text(Generic[T]):
    """One shell text to judge: the command itself or a substitution in it."""

    #: As bash reads it (:func:`prepare`), or raw when ``too_deep``.
    text: str
    #: 0 for the command, 1 for a substitution in it, and so on.
    depth: int
    #: The tokenizer's result, or None when it could not read the text.
    parsed: T | None
    #: A substitution past :data:`MAX_DEPTH`: not prepared or tokenized.
    too_deep: bool = False


def walk(command: str, tokenize: Callable[[str], T | None], depth: int = 0) -> Iterator[Text[T]]:
    """*command* and every command substitution inside it, innermost first.

    Each text is prepared and tokenized with *tokenize*. The substitutions of
    a text the tokenizer cannot read are not listed (the caller's fallback
    judges the text whole); one nested past :data:`MAX_DEPTH` is listed with
    ``too_deep`` set, for the caller to decide.
    """
    text = prepare(command)
    parsed = tokenize(text)
    if parsed is not None:
        for inner in substitutions(text):
            if depth >= MAX_DEPTH:
                yield Text(inner, depth + 1, None, too_deep=True)
            else:
                yield from walk(inner, tokenize, depth + 1)
    yield Text(text, depth, parsed)


def peel(words: list[str], strip: Callable[[list[str]], list[str]]) -> tuple[list[str], bool]:
    """*words* without leading keywords and wrappers; True if xargs feeds them.

    *strip* drops env assignments and transparent wrappers (``sudo``,
    ``env``); it runs after each word peeled, so ``if sudo git push`` is
    judged as ``git push``.
    """
    from_xargs = False
    while words:
        name = command_name(words[0])
        if words[0] in KEYWORDS:
            words = strip(words[1:])
        elif name in WRAPPERS:
            takes_value = WRAPPERS[name]
            words = words[1:]
            while words and words[0].startswith("-") and words[0] != "-":
                flag = words.pop(0)
                if flag in takes_value and words:
                    words.pop(0)
            if name == "timeout" and words:
                words = words[1:]  # the duration
            from_xargs = from_xargs or name == "xargs"
            words = strip(words)
        else:
            break
    return words, from_xargs


def executable_text(command: str) -> str:
    """*command* with quoted text blanked, keeping command substitutions.

    ``"ready to merge"`` becomes a blank; ``"$(gh pr merge 1)"`` keeps
    ``$(gh pr merge 1)``, which the shell runs.
    """
    out: list[str] = []
    quote = None
    i = 0
    n = len(command)
    while i < n:
        ch = command[i]
        if quote == "'":
            if ch == "'":
                quote = None
                out.append(" ")
        elif quote == '"':
            if ch == "\\":
                i += 1
            elif ch == '"':
                quote = None
                out.append(" ")
            elif command.startswith("$(", i) or ch == "`":
                end = _substitution_end(command, i)
                out.append(" " + command[i:end] + " ")
                i = end - 1
        elif ch == "\\":
            out.append(command[i:i + 2])
            i += 1
        elif ch in "'\"":
            quote = ch
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def _substitution_end(command: str, start: int) -> int:
    """Index just past the ``$( … )`` or backtick span starting at *start*."""
    if command[start] == "`":
        end = command.find("`", start + 1)
        return len(command) if end < 0 else end + 1
    depth = 0
    for j in range(start + 1, len(command)):
        if command[j] == "(":
            depth += 1
        elif command[j] == ")":
            depth -= 1
            if depth == 0:
                return j + 1
    return len(command)
