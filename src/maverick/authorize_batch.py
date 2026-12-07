"""Batch form of ``maverick coord authorize`` (#170).

A coordinator starting a backlog run verifies a guarded scope for a list of
issues in one call instead of one ``coord authorize`` per issue. Each issue
is checked with :func:`coordinator.verify_authorization`, the same rule and
the same GitHub calls as the single form, so the batch can never grant what
the single form would refuse.

A grant is written only into the issue's own story worktree (a worktree
under ``.maverick/worktrees/`` whose branch names the issue), never into the
caller's working directory: the coordinator's checkout gains no scope. An
issue that is authorized but has no worktree yet is reported as
``verified``; its story agent records the grant in its own worktree with the
single form when it starts. Worktrees are matched by issue number, so
nothing is written unless the checkout's ``origin`` is the repository named,
on the host ``gh`` queries for it (``GH_HOST``, else ``github.com``).

The batch does not identify its caller, and neither does the single form:
a grant requires the authorization on the GitHub issue, which only a person
adds.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

from maverick import coordinator

#: Upper bound on issues per call, after de-duplication.
MAX_BATCH_ISSUES = 50

GRANTED = "granted"
VERIFIED = "verified"
NOT_AUTHORIZED = "not_authorized"
ERROR = "error"

#: Statuses that count as success for the exit code.
OK_STATUSES = frozenset({GRANTED, VERIFIED})

#: Highest issue number accepted in ``--issues``.
MAX_ISSUE_NUMBER = 9_999_999

_BRANCH_ISSUE_RE = re.compile(r"(?:issue-)?([0-9]+)(?:-|$)")
_ISSUE_TOKEN_RE = re.compile(r"#?([0-9]{1,7})")
_PATH_RE = r"(?P<owner>[^/:\s]+)/(?P<name>[^/\s]+?)(?:\.git)?/?$"
#: ``scheme://[user@]host[:port]/owner/name`` (HTTPS, ``ssh://``).
_URL_REMOTE_RE = re.compile(
    r"^[a-z][a-z0-9+.-]*://(?:[^@/\s]+@)?(?P<host>[^/:@\s]+)(?::[0-9]*)?/" + _PATH_RE
)
#: scp-like ``user@host:owner/name``. Local paths match neither form.
_SCP_REMOTE_RE = re.compile(r"^[^@/\s]+@(?P<host>[^:/\s]+):" + _PATH_RE)
#: What ``<repo>`` must look like: ``owner/name``, as ``gh --repo`` takes it
#: without a host. Neither part may start with ``-`` and the owner may not
#: start with ``.``, so the value can never be read as an option or a relative
#: path; a name may start with a dot (``acme/.github``) but is never ``.`` or
#: ``..``.
_REPO_OWNER = r"[A-Za-z0-9_][A-Za-z0-9_.-]*"
_REPO_NAME = r"(?!\.{1,2}$)[A-Za-z0-9_.][A-Za-z0-9_.-]*"
_REPO_ARG_RE = re.compile(rf"{_REPO_OWNER}/{_REPO_NAME}")


class BatchRequestError(ValueError):
    """The requested issue list is invalid; nothing was checked."""


def parse_issue_list(values: list[str]) -> list[int]:
    """Parse ``--issues`` values (comma-separated, repeatable) in order.

    Accepts ASCII digits only, optionally prefixed ``#``, from 1 to
    :data:`MAX_ISSUE_NUMBER`. Duplicates are kept here;
    :func:`normalise_issues` removes them.
    """
    issues: list[int] = []
    for value in values:
        for part in value.split(","):
            m = _ISSUE_TOKEN_RE.fullmatch(part.strip())
            number = int(m.group(1)) if m else 0
            if not 1 <= number <= MAX_ISSUE_NUMBER:
                raise BatchRequestError(
                    f"invalid issue number {part.strip()!r} in --issues: "
                    f"expected a whole number from 1 to {MAX_ISSUE_NUMBER:,}"
                )
            issues.append(number)
    return issues


def normalise_issues(issues: list[int]) -> list[int]:
    """De-duplicate (first occurrence wins) and enforce the batch bounds."""
    unique = list(dict.fromkeys(issues))
    if not unique:
        raise BatchRequestError("no issues selected")
    if len(unique) > MAX_BATCH_ISSUES:
        raise BatchRequestError(
            f"{len(unique)} issues selected; at most {MAX_BATCH_ISSUES} per call"
        )
    return unique


def select_open_issues(
    repo: str, labels: list[str], milestone: str | None
) -> list[int]:
    """Open issues matching every *label* and the *milestone*, in one call.

    Asks for one more than the maximum so an oversized selection is refused
    rather than silently truncated.
    """
    cmd = [
        "issue", "list", "--repo", repo, "--state", "open",
        "--json", "number", "--limit", str(MAX_BATCH_ISSUES + 1),
    ]
    for label in labels:
        cmd += ["--label", label]
    if milestone:
        cmd += ["--milestone", milestone]
    try:
        rows = json.loads(coordinator._gh(*cmd))
    except (subprocess.CalledProcessError, OSError, ValueError) as e:
        raise BatchRequestError(f"could not list issues: {_error_text(e)}") from e
    return [int(row["number"]) for row in rows]


def validate_repo(repo: str) -> None:
    """Refuse a ``<repo>`` that is not a bare ``owner/name``."""
    if not _REPO_ARG_RE.fullmatch(repo):
        raise BatchRequestError(
            f"<repo> must be owner/name, not {repo!r}; for a host other than "
            "github.com set GH_HOST, as for gh"
        )


def expected_host() -> str:
    """The host ``gh`` queries for a bare ``owner/name``."""
    return (os.environ.get("GH_HOST") or "github.com").strip().lower()


def _parse_remote_url(url: str) -> tuple[str, str] | None:
    """``(host, owner/name)`` from a remote URL; credentials are dropped."""
    url = url.strip()
    m = _URL_REMOTE_RE.match(url) or _SCP_REMOTE_RE.match(url)
    if not m:
        return None
    return m.group("host").lower(), f"{m.group('owner')}/{m.group('name')}"


def checkout_repo() -> tuple[str, str] | None:
    """``(host, owner/name)`` of the current checkout, or ``None`` if unknown.

    Parsed locally from the ``origin`` remote URL; falls back to the ``url``
    from ``gh repo view`` only when that cannot be read or parsed.
    """
    try:
        url = subprocess.run(
            ["git", "remote", "get-url", "origin"],
            capture_output=True, text=True, check=True,
        ).stdout
        parsed = _parse_remote_url(url)
        if parsed:
            return parsed
    except (subprocess.CalledProcessError, OSError):
        pass
    try:
        out = coordinator._gh("repo", "view", "--json", "url")
        return _parse_remote_url(str(json.loads(out).get("url") or ""))
    except (subprocess.CalledProcessError, OSError, ValueError, AttributeError):
        return None


def _write_refusal(repo: str) -> str | None:
    """Why no grant may be written from this checkout, or ``None`` if one may."""
    host = expected_host()
    here = checkout_repo()
    if here is None:
        return "could not determine this checkout's repository"
    if here[0] != host:
        return f"this checkout is on {here[0]}, not {host}"
    if here[1].lower() != repo.lower():
        return f"this checkout is not {repo}"
    return None


def _story_worktrees(issues: list[int]) -> dict[int, list[Path]]:
    """Map each issue to the story worktrees whose branch names it."""
    from maverick import worktree

    wanted = set(issues)
    found: dict[int, list[Path]] = {}
    try:
        trees = worktree.list_worktrees()
    except (subprocess.CalledProcessError, OSError):
        return found
    if not trees:
        return found
    # `git worktree list` always lists the main worktree first.
    root = (trees[0].path / worktree.WORKTREE_ROOT).resolve()
    for tree in trees[1:]:
        path = tree.path.resolve()
        if path == root or not path.is_relative_to(root) or not tree.branch:
            continue
        m = _BRANCH_ISSUE_RE.match(tree.branch.rsplit("/", 1)[-1])
        if m and int(m.group(1)) in wanted:
            found.setdefault(int(m.group(1)), []).append(tree.path)
    return found


def _error_text(exc: BaseException) -> str:
    if isinstance(exc, subprocess.CalledProcessError):
        detail = (exc.stderr or "").strip().splitlines()
        return detail[0] if detail else f"gh exited {exc.returncode}"
    return str(exc) or type(exc).__name__


def _one(
    repo: str,
    issue: int,
    scope: str,
    trees: list[Path],
    env: dict[str, str] | None,
    elsewhere: str | None = None,
) -> dict[str, Any]:
    row: dict[str, Any] = {"issue": issue, "status": ERROR, "worktree": None}
    try:
        coordinator.verify_authorization(repo, issue, scope, env=env)
    except coordinator.AuthorizationRejected as e:
        row.update(status=NOT_AUTHORIZED, reason=str(e))
        return row
    except (subprocess.CalledProcessError, OSError, ValueError, KeyError) as e:
        row["reason"] = f"could not verify: {_error_text(e)}"
        return row

    scopes = [scope]
    if len(trees) == 1:
        try:
            auth = coordinator.record_grant(
                trees[0] / coordinator.SESSION_AUTH_PATH, repo, issue, scope
            )
        except OSError as e:
            row["reason"] = f"verified, but the grant could not be written: {e}"
            return row
        scopes = auth["scopes"]
        row.update(status=GRANTED, worktree=str(trees[0]))
    else:
        row["status"] = VERIFIED
        if elsewhere:
            row["reason"] = elsewhere
        elif trees:
            row["reason"] = f"{len(trees)} story worktrees match; none written"
        else:
            row["reason"] = "no story worktree yet; its agent records the grant"
    coordinator.mirror_grant(repo, issue, scopes, env=env)
    return row


def authorize_batch(
    repo: str,
    issues: list[int],
    scope: str,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Verify and grant *scope* for each issue; one failure never stops the rest."""
    scope = scope.strip().lower()
    issues = normalise_issues(issues)
    validate_repo(repo)
    # Worktrees are matched by issue number alone, so a grant may only be
    # written when this checkout is the repository the issues were verified in.
    elsewhere = _write_refusal(repo)
    trees = {} if elsewhere else _story_worktrees(issues)
    results = [
        _one(repo, n, scope, trees.get(n, []), env, elsewhere) for n in issues
    ]
    ok = sum(1 for r in results if r["status"] in OK_STATUSES)
    outcome = "all" if ok == len(results) else ("none" if ok == 0 else "partial")
    written = sum(1 for r in results if r["status"] == GRANTED)
    return {
        "repo": repo,
        "scope": scope,
        "outcome": outcome,
        "grants_written": written,
        "results": results,
    }
