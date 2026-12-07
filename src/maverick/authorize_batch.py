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
single form when it starts.
"""

from __future__ import annotations

import json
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

_BRANCH_ISSUE_RE = re.compile(r"(?:issue-)?(\d+)(?:-|$)")


class BatchRequestError(ValueError):
    """The requested issue list is invalid; nothing was checked."""


def parse_issue_list(values: list[str]) -> list[int]:
    """Parse ``--issues`` values (comma-separated, repeatable) in order.

    Rejects anything that is not a positive integer. Duplicates are kept
    here; :func:`normalise_issues` removes them.
    """
    issues: list[int] = []
    for value in values:
        for part in value.split(","):
            token = part.strip().lstrip("#")
            if not token.isdigit() or int(token) <= 0:
                raise BatchRequestError(
                    f"invalid issue number {part.strip()!r} in --issues"
                )
            issues.append(int(token))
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


def _story_worktrees(issues: list[int]) -> dict[int, list[Path]]:
    """Map each issue to the story worktrees whose branch names it."""
    from maverick import worktree

    wanted = set(issues)
    found: dict[int, list[Path]] = {}
    try:
        trees = worktree.list_worktrees()
    except (subprocess.CalledProcessError, OSError):
        return found
    marker = worktree.WORKTREE_ROOT.as_posix()
    for tree in trees:
        if marker not in tree.path.as_posix() or not tree.branch:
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
        row["reason"] = (
            f"{len(trees)} story worktrees match; none written"
            if trees
            else "no story worktree yet; its agent records the grant"
        )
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
    trees = _story_worktrees(issues)
    results = [_one(repo, n, scope, trees.get(n, []), env) for n in issues]
    ok = sum(1 for r in results if r["status"] in OK_STATUSES)
    outcome = "all" if ok == len(results) else ("none" if ok == 0 else "partial")
    return {"repo": repo, "scope": scope, "outcome": outcome, "results": results}
