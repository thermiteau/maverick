"""Shell text for the pull-request rule: what bash would run, before tokenizing.

The shared tokenizer in :mod:`.scope_guard` splits on newlines and keeps a
quoted string as one word. That is right for most rules, but this rule must
also know:

- that heredoc bodies are text, not commands (:func:`prepare` removes them);
- that a backslash-newline joins two lines, as bash does, except inside
  single quotes, inside a comment, or after an escaped backslash;
- which commands run inside a double-quoted ``$( … )`` or backticks, so they
  can be judged like any other command (:func:`substitutions`);
- which text is executable at all, for the regex fallback on lines the
  tokenizer cannot read (:func:`executable_text`).

All of it is one small state machine over quotes, comments and
substitutions. It never raises on odd input; unbalanced text just ends in
whatever state it reached.
"""

from __future__ import annotations

import re

_OPENER_RE = re.compile(r"<<-?[ \t]*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")
_WORD_BREAK = frozenset(" \t\n;&|(")


def _comment_starts(command: str, i: int) -> bool:
    return command[i] == "#" and (i == 0 or command[i - 1] in _WORD_BREAK)


def _heredoc_end(command: str, start: int, delimiter: str) -> int | None:
    """Index of the newline ending *delimiter*'s line at or after *start*."""
    j = start
    while j <= len(command):
        k = command.find("\n", j)
        end = len(command) if k < 0 else k
        if command[j:end].strip() == delimiter:
            return end
        if k < 0:
            return None
        j = k + 1
    return None


def prepare(command: str) -> str:
    """*command* as bash reads it: continuations joined, heredoc bodies gone.

    A heredoc opener counts only outside quotes and comments (inside a
    ``$( … )`` it counts, as it does in bash). A body is removed only when
    its closing delimiter is found; an unterminated one stays to be judged.
    """
    out: list[str] = []
    stack = ["code"]
    pending: list[str] = []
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
        elif state == "dq":
            if ch == '"':
                stack.pop()
            elif command.startswith("$(", i):
                stack.append("sub")
                out.append("$(")
                i += 2
                continue
            elif ch == "`":
                stack.append("bt")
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
                pending.append(match.group(2))
                out.append(match.group(0))
                i = match.end()
                continue
        elif ch == "\n" and pending:
            out.append("\n")
            i += 1
            for delimiter in pending:
                end = _heredoc_end(command, i, delimiter)
                if end is None:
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
    its own commands.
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
