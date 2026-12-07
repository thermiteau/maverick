"""The scopes a recorded grant may unlock for one write (#204).

``maverick coord authorize`` records a verified grant in
``.maverick/session-auth.json`` with the repository and issue it was verified
for. The guard still finds the grant from the hook's working directory, but
binds it to the checkout that contains each write *target* (for a call with
no resolvable target, the working directory's checkout):

- the grant's ``repo`` (``owner/name``; a host or URL prefix is ignored)
  must equal the ``owner/name`` of that checkout's ``origin``,
  case-insensitively. A linked worktree shares its repository's origin;
  another clone or a nested repository naming a different repository does
  not match.
- when that checkout names an issue (its branch, ``feat/42-x`` or
  ``issue-42``, or else its directory under ``.maverick/worktrees/``), it
  must equal the grant's ``issue``. A checkout naming no issue (the main
  checkout on ``develop``, where ``do-issue-solo`` records the grant before
  its worktree exists) is matched on the repository alone.

A mismatch, or a value that cannot be read, means the grant is ignored and
the guard judges the call as if there were none, saying why. A grant lacking
``repo`` or ``issue`` is checked on the field it has (every grant
``coord authorize`` has written records both). Look-ups are local (``git``,
no network) and made once per checkout per hook run.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from maverick.repo_identity import branch_issue, checkout_root, parse_remote_url

SESSION_AUTH_REL = ".maverick/session-auth.json"


@dataclass(frozen=True)
class Grant:
    """The scopes honoured for a call, and why a grant was ignored."""

    scopes: frozenset[str] = frozenset()
    #: Set when a grant file holds scopes that are not honoured here.
    ignored: str | None = None


def _git(cwd: Path, *args: str) -> str | None:
    try:
        out = subprocess.run(
            ["git", "-C", str(cwd), *args], capture_output=True, text=True, timeout=5
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() if out.returncode == 0 else None


def _normalised_repo(value: str) -> str | None:
    """``owner/name`` in lower case, from ``owner/name`` or a host/URL form."""
    parts = [p for p in value.strip().removesuffix("/").removesuffix(".git").split("/") if p]
    if len(parts) < 2:
        return None
    return "/".join(parts[-2:]).lower()


@lru_cache(maxsize=16)
def _origin_repo(root: Path) -> str | None:
    url = _git(root, "remote", "get-url", "origin")
    parsed = parse_remote_url(url) if url else None
    return parsed[1].lower() if parsed else None


@lru_cache(maxsize=16)
def _checkout_issue(root: Path) -> tuple[int | None, str]:
    """The issue the checkout at *root* names, and what names it."""
    branch = _git(root, "symbolic-ref", "--short", "-q", "HEAD")
    if branch and (issue := branch_issue(branch)) is not None:
        return issue, f"branch {branch}"
    if root.parent.name == "worktrees" and root.parent.parent.name == ".maverick":
        # worktree.create names the directory after the branch, "/" as "__".
        issue = branch_issue(root.name.replace("__", "/"))
        if issue is not None:
            return issue, f"worktree directory {root.name}"
    return None, ""


def _grant_issue(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().lstrip("#").isdigit():
        return int(value.strip().lstrip("#"))
    return None


def _mismatch(raw: dict, root: Path | None, what: str) -> str | None:
    """Why the grant in *raw* does not cover a write into checkout *root*."""
    if root is None:
        return f"{what} is in no git checkout"
    if "repo" in raw:
        recorded = raw["repo"]
        want = _normalised_repo(recorded) if isinstance(recorded, str) else None
        if want is None:
            return f"its repo {recorded!r} cannot be read"
        here = _origin_repo(root)
        if here is None:
            return f"it is for {want}, but the origin of {root} cannot be read"
        if here != want:
            return f"it is for {want}, but {what} is in a checkout of {here}"
    if "issue" in raw:
        want_issue = _grant_issue(raw["issue"])
        if want_issue is None:
            return f"its issue {raw['issue']!r} cannot be read"
        issue, source = _checkout_issue(root)
        if issue is not None and issue != want_issue:
            return f"it is for #{want_issue}, but {what} is in the checkout for #{issue} ({source})"
    return None


def _target_roots(cwd: Path, targets: tuple[str, ...]) -> list[tuple[Path | None, str]]:
    """The checkout of each write target (or of *cwd*), with how to name it."""
    here = cwd.resolve()
    if not targets:
        return [(checkout_root(here), "this checkout")]
    roots = []
    for target in targets:
        try:
            resolved = (here / target).resolve()
        except (OSError, RuntimeError):
            roots.append((None, target))
            continue
        roots.append((checkout_root(resolved), target))
    return roots


@lru_cache(maxsize=8)
def grant(cwd: Path, targets: tuple[str, ...] = ()) -> Grant:
    """The grant found under *cwd*, if it covers a write to every target."""
    try:
        raw = json.loads((cwd / SESSION_AUTH_REL).read_text())
        scopes = frozenset(str(s) for s in raw.get("scopes", []))
    except (OSError, json.JSONDecodeError, AttributeError, TypeError):
        return Grant()
    if not scopes:
        return Grant()
    for root, what in _target_roots(cwd, targets):
        why = _mismatch(raw, root, what)
        if why:
            return Grant(ignored=f"The grant in {SESSION_AUTH_REL} was ignored: {why}.")
    return Grant(scopes)
