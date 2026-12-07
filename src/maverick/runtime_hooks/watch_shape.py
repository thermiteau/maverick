"""What ``watch`` runs, for the scope guard's git and gh rules.

``watch`` hands its command words to ``sh -c`` joined by spaces, so
``watch 'git push origin main'`` runs a script; with ``-x``/``--exec`` it
runs them as argv. One option parse decides where the command starts, so the
script read here and the command the guard judges cannot disagree
(``watch -tn 5 git push``: ``-tn`` takes ``5``).

An option this parse does not know may take a value, so where the command
starts is unknown. The words after ``watch`` are then checked as text for a
guarded git or gh verb (fail closed): no start position is guessed.
"""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass

#: Short options that take no value; ``n`` (the interval) takes one.
_FLAG_LETTERS = "bcCdegptwrxhv"
_SHORT_RE = re.compile(rf"-[{_FLAG_LETTERS}]+")
#: A cluster ending in ``n``: the interval is the next word.
_SHORT_N_RE = re.compile(rf"-[{_FLAG_LETTERS}]*n")
#: ``-n5``, ``-tn0.5``, ``--interval=5``.
_INTERVAL_RE = re.compile(rf"-[{_FLAG_LETTERS}]*n[0-9.]+|--interval=[0-9.]+")
_LONG = frozenset(
    {"--beep", "--color", "--no-color", "--differences", "--errexit", "--chgexit",
     "--precise", "--no-title", "--no-wrap", "--no-rerun", "--exec", "--help", "--version"}
)

#: A git or gh verb the guard's rules judge, anywhere in unread text.
GUARDED_VERB_RE = re.compile(
    r"(?:^|[\s;&|('\"`])(?:\S*/)?git\b.*?\s"
    r"(?:push|commit|reset|branch|clean|checkout|restore|filter-branch|rebase)\b"
    r"|(?:^|[\s;&|('\"`])(?:\S*/)?gh\b.*?\s(?:pr\s+(?:merge|create|edit)|api)\b",
    re.DOTALL,
)


@dataclass(frozen=True)
class Watched:
    """The command after one ``watch`` word."""

    #: The command words, or None when an unknown option hides where they start.
    command: list[str] | None
    #: ``-x``/``--exec``: the words run as argv, not through ``sh -c``.
    exec_argv: bool
    #: Every word after ``watch``.
    rest: list[str]


def parse(rest: list[str]) -> Watched:
    """Read ``watch``'s options from *rest*, the words after ``watch``."""
    exec_argv = False
    i = 0
    while i < len(rest) and rest[i].startswith("-") and rest[i] != "-":
        word = rest[i]
        if word == "--":
            i += 1
            break
        if word in ("-n", "--interval") or _SHORT_N_RE.fullmatch(word):
            exec_argv = exec_argv or "x" in word[1:]
            i += 2
            continue
        if word in _LONG:
            exec_argv = exec_argv or word == "--exec"
        elif _SHORT_RE.fullmatch(word) or _INTERVAL_RE.fullmatch(word):
            exec_argv = exec_argv or (not word.startswith("--") and "x" in word)
        else:
            return Watched(None, exec_argv, rest)
        i += 1
    return Watched(rest[i:], exec_argv, rest)


def script(watched: Watched) -> str | None:
    """The shell text the command amounts to, or None if none can be read."""
    if not watched.command:
        return None
    if watched.exec_argv:
        return shlex.join(watched.command)
    return " ".join(watched.command)


def unread_reason(watched: Watched) -> str | None:
    """Why an unread ``watch`` line must ask: it names a guarded verb."""
    if watched.command is not None:
        return None
    text = " ".join(watched.rest)
    if not GUARDED_VERB_RE.search(text):
        return None
    return (
        "watch has an option the guard does not know, so it cannot tell where "
        "the command starts, and the line names a git or gh command the guard "
        "judges. Use -n/--interval only, or run the command without watch."
    )
