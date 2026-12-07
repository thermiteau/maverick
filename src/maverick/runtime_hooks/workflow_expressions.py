"""GitHub Actions expressions, read for the workflow-edit check (#169).

Three questions about the strings in a workflow job:

- :func:`credentials`: which credentials does this text reference
  (``secrets.<NAME>``, ``secrets['…']``, ``github.token``,
  ``GITHUB_TOKEN``, ``toJSON(secrets)``, ``toJSON(github)``, any
  ``github[…]`` index)? Names are upper-cased, as expressions ignore case.
- :func:`expressions`: the ``${{ … }}`` expressions in a text, whitespace
  normalised, found by a single linear, quote-aware scan.
- :func:`is_harmless`: does an expression read only contexts that carry
  neither credentials nor untrusted input? Inside a ``run:`` script the
  list is shorter: ``env``, step and job outputs and ``github.ref_name``
  can carry attacker-chosen text, and a shell variable is the safe way to
  use them there.

Every scan here is linear in the text (no pattern can backtrack over an
unbounded span), and results are cached per text: the hook's caller lets a
call through when the hook times out, so a slow scan must not exist.

Matching is textual, like the rest of the guard: it is built to catch an
accidental new secret or untrusted input, not a deliberately disguised one.
"""

from __future__ import annotations

import re
from functools import lru_cache

from maverick.runtime_hooks.workflow_yaml import Refused

_OPEN, _CLOSE, _QUOTE = "${{", "}}", "'"

_CREDENTIAL_PATTERNS = (
    (re.compile(r"\bsecrets\s*\.\s*([A-Za-z_][\w-]{0,200})", re.IGNORECASE), "secrets.{}"),
    (re.compile(r"\bsecrets\s*\[\s*['\"]([^'\"\n]{1,200})['\"]", re.IGNORECASE), "secrets.{}"),
    (re.compile(r"\bsecrets\s*\[(?!\s*['\"])", re.IGNORECASE), "secrets[*]"),
    (re.compile(r"\btoJSON\s*\(\s*secrets\s*\)", re.IGNORECASE), "toJSON(secrets)"),
    (re.compile(r"\btoJSON\s*\(\s*github\s*\)", re.IGNORECASE), "toJSON(github)"),
    (re.compile(r"\bgithub\s*\.\s*token\b", re.IGNORECASE), "github.token"),
    (re.compile(r"\bgithub\s*\[\s*['\"]token['\"]", re.IGNORECASE), "github.token"),
    (re.compile(r"\bgithub\s*\[(?!\s*['\"]token['\"])", re.IGNORECASE), "github[*]"),
    (re.compile(r"\bGITHUB_TOKEN\b", re.IGNORECASE), "GITHUB_TOKEN"),
)
#: ``secrets`` as a whole value (``format('{0}', secrets)``), inside an expression.
_BARE_SECRETS_RE = re.compile(r"\bsecrets\b(?!\s*[.\[])", re.IGNORECASE)

UNTRUSTED_RE = re.compile(
    r"\bgithub\s*(?:\.\s*(?:event|head_ref)\b|\[\s*['\"](?:event|head_ref)['\"])",
    re.IGNORECASE,
)

_STRING_LITERAL_RE = re.compile(r"'(?:[^']|'')*'")
_IDENTIFIER_RE = re.compile(r"[A-Za-z_][\w-]*(?:\s*\.\s*(?:[A-Za-z_][\w-]*|\*))*(\s*\()?")
_HARMLESS_FUNCTIONS = frozenset(
    {"always", "success", "failure", "cancelled", "hashfiles", "contains",
     "startswith", "endswith", "format", "join"}
)
_HARMLESS_LITERALS = frozenset({"true", "false", "null"})
#: Harmless everywhere, scripts included.
_FIXED_GITHUB = frozenset(
    {"sha", "repository", "run_id", "run_number", "workspace", "event_name"}
)
#: Harmless outside a ``run:`` script only: a branch name is chosen by whoever pushes it.
_NAMED_GITHUB = frozenset({"ref", "ref_name"})


@lru_cache(maxsize=4096)
def expressions(text: str) -> tuple[str, ...]:
    """Every ``${{ … }}`` in *text*, in one pass; refuses an unterminated one.

    Quote-aware: a ``}}`` inside a single-quoted literal (``''`` escapes a
    quote) does not close the expression. Each ``find`` starts past the
    previous one, so the scan is linear.
    """
    found: list[str] = []
    position = 0
    while True:
        start = text.find(_OPEN, position)
        if start < 0:
            return tuple(found)
        cursor = start + len(_OPEN)
        close = text.find(_CLOSE, cursor)
        while True:
            if close < 0:
                raise Refused("an expression `${{` is never closed")
            quote = text.find(_QUOTE, cursor, close)
            if quote < 0:
                break
            cursor = _string_end(text, quote + 1)
            if cursor > close:
                close = text.find(_CLOSE, cursor)
        found.append(" ".join(text[start + len(_OPEN):close].split()))
        position = close + len(_CLOSE)


def _string_end(text: str, cursor: int) -> int:
    """The index just past the quote closing a literal opened before *cursor*."""
    while True:
        end = text.find(_QUOTE, cursor)
        if end < 0:
            raise Refused("an expression has an unbalanced quote")
        if text.startswith(_QUOTE * 2, end):
            cursor = end + 2
            continue
        return end + 1


@lru_cache(maxsize=4096)
def credentials(text: str, expression: bool = False) -> frozenset[str]:
    """Credential references in *text*; *expression* when it is one already."""
    found: set[str] = set()
    for pattern, label in _CREDENTIAL_PATTERNS:
        for match in pattern.finditer(text):
            name = match.group(1).upper() if pattern.groups else ""
            found.add(label.format(name))
    scopes = (text,) if expression else expressions(text)
    if any(_BARE_SECRETS_RE.search(scope) for scope in scopes):
        found.add("secrets")
    return frozenset(found)


def untrusted_mentions(text: str) -> int:
    """How often *text*, read raw, names ``github.event`` or ``github.head_ref``."""
    return sum(1 for _ in UNTRUSTED_RE.finditer(text))


@lru_cache(maxsize=4096)
def is_harmless(expression: str, in_script: bool = False) -> bool:
    """True when *expression* reads only contexts free of credentials and untrusted input."""
    code = _STRING_LITERAL_RE.sub("''", expression)
    if "[" in code:
        return False
    for match in _IDENTIFIER_RE.finditer(code):
        token = re.sub(r"\s+", "", match.group(0))
        if token.endswith("("):
            if token[:-1].lower() not in _HARMLESS_FUNCTIONS:
                return False
            continue
        if not _harmless_path(token.lower().split("."), in_script):
            return False
    return True


def _harmless_path(parts: list[str], in_script: bool) -> bool:
    head = parts[0]
    if len(parts) == 1:
        return head in _HARMLESS_LITERALS
    if head in ("matrix", "runner"):
        return True
    if head == "github":
        allowed = _FIXED_GITHUB if in_script else _FIXED_GITHUB | _NAMED_GITHUB
        return len(parts) == 2 and parts[1] in allowed
    if in_script:
        return False
    if head == "env":
        return True
    if head in ("steps", "needs"):
        return len(parts) >= 3 and parts[2] in ("outputs", "outcome", "conclusion", "result")
    return False
