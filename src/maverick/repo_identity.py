"""Which repository a checkout is, and which issue a branch is for.

Shared by ``maverick coord authorize --issues`` (:mod:`maverick.authorize_batch`),
which writes a grant into a story worktree, and by the scope guard
(:mod:`maverick.runtime_hooks.session_grant`), which checks that grant against
the worktree it is read from. One definition, so the two always agree on
which worktree an issue's grant belongs in.

Pure stdlib and import-light: the scope guard runs on every tool call.
"""

from __future__ import annotations

import re
from pathlib import Path

#: The issue a story branch is for, read from the branch's last path
#: component: ``feat/42-export`` and ``issue-42`` are #42.
BRANCH_ISSUE_RE = re.compile(r"(?:issue-)?([0-9]+)(?:-|$)")

_PATH_RE = r"(?P<owner>[^/:\s]+)/(?P<name>[^/\s]+?)(?:\.git)?/?$"
#: ``scheme://[user@]host[:port]/owner/name`` (HTTPS, ``ssh://``).
_URL_REMOTE_RE = re.compile(
    r"^[a-z][a-z0-9+.-]*://(?:[^@/\s]+@)?(?P<host>[^/:@\s]+)(?::[0-9]*)?/" + _PATH_RE
)
#: scp-like ``user@host:owner/name``. Local paths match neither form.
_SCP_REMOTE_RE = re.compile(r"^[^@/\s]+@(?P<host>[^:/\s]+):" + _PATH_RE)


def parse_remote_url(url: str) -> tuple[str, str] | None:
    """``(host, owner/name)`` from a remote URL; credentials are dropped."""
    url = url.strip()
    m = _URL_REMOTE_RE.match(url) or _SCP_REMOTE_RE.match(url)
    if not m:
        return None
    return m.group("host").lower(), f"{m.group('owner')}/{m.group('name')}"


def checkout_root(path: Path) -> Path | None:
    """The nearest directory at or above *path* holding a ``.git`` entry.

    A linked worktree's ``.git`` is a file, so its own root is found, not
    the main checkout's. ``None`` when *path* is in no checkout.
    """
    for directory in (path, *path.parents):
        try:
            if (directory / ".git").exists():
                return directory
        except OSError:
            return None
    return None


def branch_issue(branch: str) -> int | None:
    """The issue number *branch* names in its last path component, if any.

    A component made only of numbers joined by ``-`` or ``.`` (``2026-12``,
    ``2026-12-07``) is a date or version, not an issue; a lone number
    (``fix/123``) is an issue.
    """
    last = branch.rsplit("/", 1)[-1]
    if _DATE_LIKE_RE.fullmatch(last.removeprefix("issue-")):
        return None
    m = BRANCH_ISSUE_RE.match(last)
    return int(m.group(1)) if m else None


_DATE_LIKE_RE = re.compile(r"[0-9]+(?:[-.][0-9]+)+")
