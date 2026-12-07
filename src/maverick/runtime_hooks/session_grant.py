"""The scopes a worktree's recorded grant may unlock (#204).

``maverick coord authorize`` records a verified grant in
``.maverick/session-auth.json`` with the repository and issue it was verified
for. The single form writes it into whatever directory it is run from, so the
grant is honoured only in a checkout of that repository working on that
issue:

- the grant's ``repo`` (``owner/name``; a host or URL prefix is ignored)
  must equal the ``origin`` remote's ``owner/name``, case-insensitively;
- its ``issue`` must equal the issue the worktree is for: the number its
  branch names (``feat/42-x``, ``issue-42``), or, when the branch names
  none, the number its directory under ``.maverick/worktrees/`` names.

A mismatch, or a value on either side that cannot be read, means the grant is
ignored and the guard judges the call as if there were none, saying why. A
grant lacking ``repo`` or ``issue`` is checked on the field it has (every
grant ``coord authorize`` has written records both). Look-ups are local
(``git``, no network) and made once per hook run.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from maverick.repo_identity import branch_issue, parse_remote_url

SESSION_AUTH_REL = ".maverick/session-auth.json"


@dataclass(frozen=True)
class Grant:
    """The scopes honoured in a directory, and why a grant was ignored."""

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


def _origin_repo(cwd: Path) -> str | None:
    url = _git(cwd, "remote", "get-url", "origin")
    parsed = parse_remote_url(url) if url else None
    return parsed[1].lower() if parsed else None


def _directory_issue(cwd: Path) -> int | None:
    """The issue a story worktree's directory names (``.maverick/worktrees/issue-42``)."""
    top = _git(cwd, "rev-parse", "--show-toplevel")
    if not top:
        return None
    root = Path(top)
    if root.parent.name != "worktrees" or root.parent.parent.name != ".maverick":
        return None
    # worktree.create names the directory after the branch, "/" as "__".
    return branch_issue(root.name.replace("__", "/"))


def _worktree_issue(cwd: Path) -> tuple[int | None, str]:
    """The issue the checkout at *cwd* is for, and what it was read from."""
    branch = _git(cwd, "symbolic-ref", "--short", "-q", "HEAD")
    if branch and (issue := branch_issue(branch)) is not None:
        return issue, f"its branch {branch}"
    issue = _directory_issue(cwd)
    if issue is not None:
        return issue, "its worktree directory"
    return None, f"its branch ({branch or 'detached HEAD'}) and directory name no issue"


def _grant_issue(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().lstrip("#").isdigit():
        return int(value.strip().lstrip("#"))
    return None


def _mismatch(raw: dict, cwd: Path) -> str | None:
    """Why the grant in *raw* does not belong to the checkout at *cwd*."""
    if "repo" in raw:
        recorded = raw["repo"]
        want = _normalised_repo(recorded) if isinstance(recorded, str) else None
        if want is None:
            return f"its repo {recorded!r} cannot be read"
        here = _origin_repo(cwd)
        if here is None:
            return f"it is for {want}, but this checkout's origin cannot be read"
        if here != want:
            return f"it is for {want}, but this checkout's origin is {here}"
    if "issue" in raw:
        want_issue = _grant_issue(raw["issue"])
        if want_issue is None:
            return f"its issue {raw['issue']!r} cannot be read"
        issue, source = _worktree_issue(cwd)
        if issue is None:
            return f"it is for #{want_issue}, but {source}"
        if issue != want_issue:
            return f"it is for #{want_issue}, but this worktree is for #{issue} ({source})"
    return None


@lru_cache(maxsize=8)
def grant(cwd: Path) -> Grant:
    """The grant recorded under *cwd*, if it belongs to this checkout."""
    try:
        raw = json.loads((cwd / SESSION_AUTH_REL).read_text())
        scopes = frozenset(str(s) for s in raw.get("scopes", []))
    except (OSError, json.JSONDecodeError, AttributeError, TypeError):
        return Grant()
    if not scopes:
        return Grant()
    why = _mismatch(raw, cwd)
    if why:
        return Grant(ignored=f"The grant in {SESSION_AUTH_REL} was ignored: {why}.")
    return Grant(scopes)
