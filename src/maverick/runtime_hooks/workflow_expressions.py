"""GitHub Actions expressions, read for the workflow-edit check (#169).

Three questions about the strings in a workflow job:

- :func:`credentials`: which credentials does this text reference
  (``secrets.<NAME>``, ``secrets['…']``, ``github.token``,
  ``GITHUB_TOKEN``, ``toJSON(secrets)``, ``toJSON(github)``, any
  ``github[…]`` index)? Names are upper-cased, as expressions ignore case.
- :func:`expressions`: the ``${{ … }}`` expressions in a text, whitespace
  normalised.
- :func:`is_harmless`: does an expression read only contexts that carry
  neither credentials nor untrusted input (``matrix``, ``runner``, ``env``,
  step and job outputs, a few ``github`` fields, pure functions)?

Matching is textual, like the rest of the guard: it is built to catch an
accidental new secret or untrusted input, not a deliberately disguised one.
"""

from __future__ import annotations

import re

_EXPRESSION_RE = re.compile(r"\$\{\{(.*?)\}\}", re.DOTALL)
_STRING_LITERAL_RE = re.compile(r"'(?:[^']|'')*'")

_CREDENTIAL_PATTERNS = (
    (re.compile(r"\bsecrets\s*\.\s*([A-Za-z_][\w-]*)", re.IGNORECASE), "secrets.{}"),
    (re.compile(r"\bsecrets\s*\[\s*['\"]([^'\"]+)['\"]\s*\]", re.IGNORECASE), "secrets.{}"),
    (re.compile(r"\bsecrets\s*\[(?!\s*['\"])", re.IGNORECASE), "secrets[*]"),
    (re.compile(r"\btoJSON\s*\(\s*secrets\s*\)", re.IGNORECASE), "toJSON(secrets)"),
    (re.compile(r"\btoJSON\s*\(\s*github\s*\)", re.IGNORECASE), "toJSON(github)"),
    (re.compile(r"\bgithub\s*\.\s*token\b", re.IGNORECASE), "github.token"),
    (re.compile(r"\bgithub\s*\[\s*['\"]token['\"]\s*\]", re.IGNORECASE), "github.token"),
    (re.compile(r"\bgithub\s*\[(?!\s*['\"]token['\"])", re.IGNORECASE), "github[*]"),
    (re.compile(r"\bGITHUB_TOKEN\b", re.IGNORECASE), "GITHUB_TOKEN"),
)
#: ``secrets`` as a whole value (``format('{0}', secrets)``), inside an expression.
_BARE_SECRETS_RE = re.compile(r"\bsecrets\b(?!\s*[.\[])", re.IGNORECASE)

UNTRUSTED_RE = re.compile(
    r"\bgithub\s*(\.\s*(event|head_ref)\b|\[\s*['\"](event|head_ref)['\"])", re.IGNORECASE
)

_IDENTIFIER_RE = re.compile(r"[A-Za-z_][\w-]*(?:\s*\.\s*(?:[A-Za-z_][\w-]*|\*))*(\s*\()?")
_HARMLESS_FUNCTIONS = frozenset(
    {"always", "success", "failure", "cancelled", "hashfiles", "contains",
     "startswith", "endswith", "format", "join"}
)
_HARMLESS_LITERALS = frozenset({"true", "false", "null"})
_HARMLESS_GITHUB = frozenset(
    {"sha", "ref", "ref_name", "repository", "run_id", "run_number", "workspace",
     "event_name"}
)


def expressions(text: str) -> list[str]:
    return [" ".join(found.split()) for found in _EXPRESSION_RE.findall(text)]


def credentials(text: str, *, expression: bool = False) -> set[str]:
    """Credential references in *text*; *expression* when it is one already."""
    found: set[str] = set()
    for pattern, label in _CREDENTIAL_PATTERNS:
        for match in pattern.finditer(text):
            name = match.group(1).upper() if pattern.groups else ""
            found.add(label.format(name))
    scopes = [text] if expression else expressions(text)
    if any(_BARE_SECRETS_RE.search(scope) for scope in scopes):
        found.add("secrets")
    return found


def is_harmless(expression: str) -> bool:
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
        if not _harmless_path(token.lower().split(".")):
            return False
    return True


def _harmless_path(parts: list[str]) -> bool:
    head = parts[0]
    if len(parts) == 1:
        return head in _HARMLESS_LITERALS
    if head in ("matrix", "runner", "env"):
        return True
    if head == "github":
        return len(parts) == 2 and parts[1] in _HARMLESS_GITHUB
    if head in ("steps", "needs"):
        return len(parts) >= 3 and parts[2] in ("outputs", "outcome", "conclusion", "result")
    return False
