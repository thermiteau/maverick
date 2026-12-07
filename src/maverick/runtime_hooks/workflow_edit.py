"""Autonomous workflow-step edits: ``scope_guards.autonomous_infra`` (#169).

A project opts in with its Maverick config::

    "scope_guards": {"autonomous_infra": ["workflow-steps", "workflow-path-filters"]}

The scope guard asks (denies in autonomous runs) before any edit to an
infrastructure path. With the setting, an ``Edit`` or ``Write`` to an
existing ``.github/workflows/*.yml|*.yaml`` file of the session's own
repository is allowed when the file before and after the edit, compared as
parsed YAML, differs only in:

- ``workflow-steps``: ``run:`` steps (added, removed, reordered, edited)
  and ``timeout-minutes``/``continue-on-error``/``name`` of an existing,
  *unprivileged* job, plus the workflow's ``name``. A job is
  privileged when it has an ``environment``, is a reusable-workflow call,
  has (or inherits from the top level) ``write`` or ``write-all``
  permissions, has ``id-token`` at either level other than ``none``, or
  references a credential anywhere, top-level ``env`` included. Any change
  to a privileged job asks.
- ``workflow-path-filters``: ``on.<event>.paths`` and ``paths-ignore``.

Everything else asks: the triggers and every other top-level key; a job's
other keys (``needs``, ``if``, ``runs-on``, ``permissions``, ...); any
``uses:`` step, which must stay unchanged and in order, with none added;
jobs added or removed; a change to which run steps reference which
credentials; a new expression that is not harmless
(:mod:`.workflow_expressions`), counted per job and per field kind (``run:``
scripts, step ``env``, step ``if``, names and the rest) so one cannot move
into a script from an ``env`` or ``if``; and a new raw mention of
``github.event``/``github.head_ref`` in a script.

What it still allows is real: a new or rewritten ``run:`` step executes
arbitrary code with whatever the unprivileged job already has, including a
default ``GITHUB_TOKEN`` when no ``permissions:`` block is declared, a
token persisted by ``actions/checkout``, a self-hosted runner's ambient
credentials, and caches or artefacts a later privileged job consumes. The
PR auth-scan still holds every PR that touches ``.github/workflows/`` for a
human merge; that is the real control.

The check fails closed with a reason the guard quotes: a new file, a file
outside the session repository's own ``.github/workflows/``, a call without
its content (``NotebookEdit``, Kiro), an ``old_string`` the tool would not
apply, YAML :mod:`.workflow_yaml` refuses, a file over :data:`MAX_BYTES`
or with more than :data:`MAX_EXPRESSIONS` ``${{``, an analysis over
:data:`ANALYSIS_SECONDS` (a real timer where the platform has one, plus
deadline checks), and any internal error. Shell writes and deletes never
reach this module. A workflow in a linked worktree of the session's
repository counts as the session's own.

Like the rest of the guard this protects against accidents, not a
deliberate bypass. The setting is read from the working tree's config like
every other ``scope_guards`` key: the guard asks before an agent edits that
file, and the PR auth-scan gates any PR that changes it.
"""

from __future__ import annotations

import os
import signal
import sys
import threading
import time
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from maverick.runtime_hooks import workflow_expressions as expr
from maverick.runtime_hooks.adapters import ToolCall
from maverick.runtime_hooks.workflow_yaml import Refused, check_deadline, parse

SETTING = "autonomous_infra"
WORKFLOW_STEPS = "workflow-steps"
WORKFLOW_PATH_FILTERS = "workflow-path-filters"
KNOWN_VALUES = (WORKFLOW_STEPS, WORKFLOW_PATH_FILTERS)

#: Files above this size (before or after the edit) are not analysed.
MAX_BYTES = 64 * 1024
#: Files with more ``${{`` than this (before or after the edit) are not analysed.
MAX_EXPRESSIONS = 500
#: Wall-clock budget for one analysis; the hook wrapper's own timeout is 90 s.
ANALYSIS_SECONDS = 3.0

_FREE_TOP_LEVEL = frozenset({"name", "jobs"})
_FREE_JOB_KEYS = frozenset({"name", "timeout-minutes", "continue-on-error", "steps"})
#: ``shell`` values GitHub runs without a custom template.
_BUILTIN_SHELLS = frozenset({"bash", "sh", "pwsh", "powershell", "python", "cmd"})
#: Step fields that become part of the command line, judged like the script.
_SCRIPT_KEYS = frozenset({"run", "shell", "working-directory"})
_RUN_STEP_KEYS = frozenset(
    {"name", "id", "if", "run", "shell", "working-directory", "env",
     "continue-on-error", "timeout-minutes"}
)
_PATH_FILTER_KEYS = frozenset({"paths", "paths-ignore"})
_NULL_SCALARS = frozenset({"", "~", "null", "Null", "NULL"})

_MISSING: Any = object()


def enabled_values(guards: Any) -> tuple[set[str], list[str]]:
    """The known ``autonomous_infra`` values set, and a warning per ignored one."""
    raw = guards.get(SETTING, _MISSING) if isinstance(guards, dict) else _MISSING
    if raw is _MISSING or raw is None:
        return set(), []
    if not isinstance(raw, list):
        return set(), [f"scope_guards.{SETTING} is not a list; ignored"]
    values: set[str] = set()
    warnings: list[str] = []
    for value in raw:
        if isinstance(value, str) and value in KNOWN_VALUES:
            values.add(value)
        else:
            warnings.append(
                f"scope_guards.{SETTING}: ignored unknown value {str(value)[:80]!r} "
                f"(known: {', '.join(KNOWN_VALUES)})"
            )
    return values, warnings


def judge(call: ToolCall, guards: dict) -> tuple[bool, str]:
    """``(True, reason)`` to allow the infrastructure write *call*.

    Otherwise ``(False, why)``: *why* is empty when the setting is off, so
    the guard's ask reads exactly as it did before the setting existed.
    """
    values, warnings = enabled_values(guards)
    for warning in warnings:
        print(f"maverick scope-guard: warning: {warning}", file=sys.stderr)
    note = "".join(f" ({w})" for w in warnings)
    if not values:
        return False, note.strip()
    deadline = time.monotonic() + ANALYSIS_SECONDS
    try:
        # The timer's exception can surface anywhere in the block, its own
        # clean-up included; every path lands in the excepts below (ask).
        with _alarm(ANALYSIS_SECONDS):
            before, after = _versions(call)
            old = parse(before, "current", deadline)
            new = parse(after, "edited", deadline)
            _compare(old, new, values, deadline)
            check_deadline(deadline)
    except Refused as refused:
        why = str(refused)
    except Exception as exc:  # noqa: BLE001 — never let an analysis bug allow an edit
        why = f"analysis failed ({exc!r})"
    else:
        return True, (
            f"scope_guards.{SETTING} ({', '.join(sorted(values))}): the edit to "
            f"{call.path} changes only what the setting leaves free: run steps, "
            "names, timeouts and continue-on-error of unprivileged jobs, the "
            "workflow name, or path filters. Run steps execute arbitrary code "
            "with what their job has; the PR still needs a human merge."
        )
    return False, (
        f"Not covered by scope_guards.{SETTING}: {why}; it needs the issue's infra "
        f"authorization (maverick-authorize-infra).{note}"
    )


@contextmanager
def _alarm(seconds: float) -> Iterator[None]:
    """Raise :class:`Refused` after *seconds* of wall-clock time, where possible.

    Uses ``SIGALRM`` on the main thread of a platform with ``setitimer``;
    elsewhere the deadline checks in the analysis are the only bound.
    """
    if not hasattr(signal, "setitimer") or threading.current_thread() is not threading.main_thread():
        yield
        return

    def on_alarm(_signum: int, _frame: Any) -> None:
        raise Refused("the analysis took too long")

    previous = signal.signal(signal.SIGALRM, on_alarm)
    pending = signal.setitimer(signal.ITIMER_REAL, max(seconds, 0.001))
    try:
        yield
    finally:
        # A late alarm can raise out of the cancel; the inner finally still
        # restores the handler and any outer timer, and the caller turns the
        # Refused into an ask.
        try:
            signal.setitimer(signal.ITIMER_REAL, 0)
        finally:
            signal.signal(signal.SIGALRM, previous)
            if pending[0] > 0:
                signal.setitimer(signal.ITIMER_REAL, *pending)


# ---------------------------------------------------------------------------
# Before and after text
# ---------------------------------------------------------------------------


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return None


def _linked_gitdir(root: Path) -> Path | None:
    """The per-worktree git directory a ``.git`` file at *root* names."""
    text = _read(root / ".git")
    if text is None or not text.startswith("gitdir:"):
        return None
    gitdir = Path(text[len("gitdir:"):].strip())
    return Path(os.path.realpath(gitdir if gitdir.is_absolute() else root / gitdir))


def _common_dir(root: Path) -> Path | None:
    """The git common directory of the checkout at *root*, read from disk."""
    marker = root / ".git"
    if marker.is_dir():
        return Path(os.path.realpath(marker))
    gitdir = _linked_gitdir(root)
    if gitdir is None:
        return None
    common = _read(gitdir / "commondir")
    if common is None:
        return gitdir
    common_path = Path(common)
    return Path(os.path.realpath(common_path if common_path.is_absolute() else gitdir / common_path))


def _same_repository(checkout: Path, cwd: Path) -> bool:
    """*checkout* is the cwd's repository, or a linked worktree of it.

    A linked worktree is checked from both ends: its ``.git`` file must
    name ``<common dir>/worktrees/<name>``, and that directory's ``gitdir``
    file must name the checkout's ``.git`` back, so a hand-written ``.git``
    file pointing at the repository is not enough.
    """
    session = _repository_root(cwd)
    if session is None or not (checkout / ".git").exists():
        return False
    if checkout == session:
        return True
    common = _common_dir(session)
    if common is None:
        return False
    if (checkout / ".git").is_dir():
        return Path(os.path.realpath(checkout / ".git")) == common
    gitdir = _linked_gitdir(checkout)
    if gitdir is None or gitdir.parent != common / "worktrees":
        return False
    back = _read(gitdir / "gitdir")
    if back is None:
        return False
    back_path = Path(back)
    if not back_path.is_absolute():
        # git writes this relative to the worktree's gitdir (worktree.useRelativePaths).
        back_path = gitdir / back_path
    return Path(os.path.realpath(back_path)) == Path(os.path.realpath(checkout / ".git"))


def _repository_root(cwd: Path) -> Path | None:
    """The repository the session works in: the first ancestor with ``.git``."""
    start = Path(os.path.realpath(cwd))
    for directory in (start, *start.parents):
        if (directory / ".git").exists():
            return directory
    return None


def _workflow_file(call: ToolCall) -> Path:
    raw = Path(call.path)
    path = raw if raw.is_absolute() else call.cwd / raw
    if path.suffix not in (".yml", ".yaml"):
        raise Refused(f"{call.path} is not a .yml or .yaml workflow file")
    if path.is_symlink():
        raise Refused(f"{call.path} is a symbolic link")
    resolved = Path(os.path.realpath(path))
    workflows = resolved.parent
    if not (workflows.name == "workflows" and workflows.parent.name == ".github"):
        raise Refused(f"{call.path} is not directly in a .github/workflows/ directory")
    if not _same_repository(workflows.parent.parent, call.cwd):
        raise Refused(
            f"{call.path} is not in the .github/workflows/ of the repository this "
            "session's config was read from"
        )
    return resolved


def _versions(call: ToolCall) -> tuple[str, str]:
    path = _workflow_file(call)
    try:
        size = path.stat().st_size
    except FileNotFoundError:
        raise Refused("it creates a new workflow file, which adds triggers and permissions") from None
    if not path.is_file():
        raise Refused(f"{call.path} is not a regular file")
    if size > MAX_BYTES:
        raise Refused(f"the current file is over {MAX_BYTES // 1024} KiB")
    try:
        before = path.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        raise Refused("the current file is not UTF-8") from None
    if call.edits is not None:
        after = before
        for old, new, replace_all in call.edits:
            after = _apply_edit(after, old, new, replace_all)
    elif call.content is not None:
        after = call.content
    else:
        raise Refused("the tool call does not carry the edit's content")
    if len(after.encode("utf-8")) > MAX_BYTES:
        raise Refused(f"the edited file is over {MAX_BYTES // 1024} KiB")
    for which, text in (("current", before), ("edited", after)):
        if text.count("${{") > MAX_EXPRESSIONS:
            raise Refused(f"the {which} file has more than {MAX_EXPRESSIONS} expressions")
    return before, after


def _apply_edit(text: str, old: str, new: str, replace_all: bool) -> str:
    """Apply one replacement as the Edit tool does, refusing where it fails."""
    if not old or old == new:
        raise Refused("the edit's old_string is empty or equal to new_string")
    count = text.count(old)
    if count == 0 and "\r\n" in text:
        # The Edit tool matches LF text against a CRLF file; line endings
        # do not change the parsed YAML compared below.
        text = text.replace("\r\n", "\n")
        count = text.count(old)
    if count == 0:
        raise Refused("the edit's old_string is not in the file")
    if count > 1 and not replace_all:
        raise Refused(f"the edit's old_string matches {count} times without replace_all")
    return text.replace(old, new) if replace_all else text.replace(old, new, 1)


# ---------------------------------------------------------------------------
# Workflow and triggers
# ---------------------------------------------------------------------------


def _compare(before: dict, after: dict, values: set[str], deadline: float) -> None:
    for key in sorted(set(before) | set(after)):
        if key in _FREE_TOP_LEVEL:
            continue
        if key == "on":
            _compare_triggers(before.get(key, _MISSING), after.get(key, _MISSING), values)
        elif before.get(key, _MISSING) != after.get(key, _MISSING):
            raise Refused(f"the edit changes `{key}`")
    jobs_before, jobs_after = before.get("jobs", _MISSING), after.get("jobs", _MISSING)
    if jobs_before == jobs_after:
        return
    if WORKFLOW_STEPS not in values:
        raise Refused(f"the edit changes `jobs` and the setting lacks {WORKFLOW_STEPS!r}")
    if not isinstance(jobs_before, dict) or not isinstance(jobs_after, dict):
        raise Refused("`jobs` is not a mapping")
    added = sorted(set(jobs_after) - set(jobs_before))
    if added:
        raise Refused(f"the edit adds job `{added[0]}`")
    removed = sorted(set(jobs_before) - set(jobs_after))
    if removed:
        raise Refused(f"the edit removes job `{removed[0]}`")
    for name in jobs_before:
        check_deadline(deadline)
        _compare_job(name, (jobs_before[name], before), (jobs_after[name], after))


def _compare_triggers(before: Any, after: Any, values: set[str]) -> None:
    if before == after:
        return
    if WORKFLOW_PATH_FILTERS not in values:
        raise Refused("the edit changes `on` (triggers)")
    if not isinstance(before, dict) or not isinstance(after, dict):
        raise Refused("the edit changes `on` (triggers)")
    if set(before) != set(after):
        raise Refused("the edit adds or removes an `on` event")
    for event in before:
        if before[event] == after[event]:
            continue
        old, new = _event_filters(before[event]), _event_filters(after[event])
        if old is None or new is None or old != new:
            raise Refused(f"the edit changes `on.{event}` beyond its path filters")


def _event_filters(value: Any) -> dict | None:
    """An event's settings without its path filters; None if not a mapping."""
    if isinstance(value, str) and value in _NULL_SCALARS:
        return {}
    if not isinstance(value, dict):
        return None
    return {k: v for k, v in value.items() if k not in _PATH_FILTER_KEYS}


# ---------------------------------------------------------------------------
# Jobs
# ---------------------------------------------------------------------------


def _compare_job(name: str, before: tuple[Any, dict], after: tuple[Any, dict]) -> None:
    (old, old_top), (new, new_top) = before, after
    if old == new:
        return
    if not isinstance(old, dict) or not isinstance(new, dict):
        raise Refused(f"job `{name}` is not a mapping")
    for job, top in ((old, old_top), (new, new_top)):
        why = _privilege(job, top)
        if why:
            raise Refused(f"job `{name}` is privileged ({why}), so no edit to it is covered")
    for key in sorted(set(old) | set(new)):
        if key not in _FREE_JOB_KEYS and old.get(key, _MISSING) != new.get(key, _MISSING):
            raise Refused(f"the edit changes `jobs.{name}.{key}`")
    _compare_steps(name, old.get("steps", _MISSING), new.get("steps", _MISSING))
    if _step_credentials(old) != _step_credentials(new):
        raise Refused(f"the edit changes which run steps reference credentials in job `{name}`")
    added = _risky_expressions(new) - _risky_expressions(old)
    if added:
        kind, expression = sorted(added)[0]
        label = "untrusted input" if expr.UNTRUSTED_RE.search(expression) else "expression"
        raise Refused(
            f"the edit adds {label} `${{{{ {expression} }}}}` in a `{kind}` field of job `{name}`"
        )
    if _script_mentions(new) > _script_mentions(old):
        raise Refused(f"the edit adds a mention of github.event or github.head_ref to a run script in job `{name}`")


def _privilege(job: dict, top: dict) -> str:
    """Why *job* is privileged (comma-separated), or ``""``."""
    reasons: list[str] = []
    if "environment" in job:
        reasons.append("environment")
    if "uses" in job:
        reasons.append("reusable workflow call")
    effective = job.get("permissions", top.get("permissions", _MISSING))
    if effective is not _MISSING and _grants_write(effective):
        reasons.append("write permissions")
    if any(_grants_id_token(p) for p in (job.get("permissions"), top.get("permissions"))):
        reasons.append("id-token")
    if any(
        expr.credentials(text, expression=bare)
        for text, bare in (*_strings(job), *_strings(top.get("env")))
    ):
        reasons.append("secrets or token")
    return ", ".join(reasons)


def _grants_write(permissions: Any) -> bool:
    if isinstance(permissions, dict):
        return any(value not in ("read", "none") for value in permissions.values())
    return permissions != "read-all"


def _grants_id_token(permissions: Any) -> bool:
    return isinstance(permissions, dict) and permissions.get("id-token", "none") != "none"


def _compare_steps(job: str, before: Any, after: Any) -> None:
    if before == after:
        return
    if not isinstance(before, list) or not isinstance(after, list):
        raise Refused(f"`jobs.{job}.steps` is not a list")
    for index, step in enumerate(after):
        if not isinstance(step, dict):
            raise Refused(f"`jobs.{job}.steps[{index}]` is not a mapping")
        if "uses" in step:
            continue
        if "run" not in step:
            raise Refused(f"`jobs.{job}.steps[{index}]` has neither `run` nor `uses`")
        extra = sorted(set(step) - _RUN_STEP_KEYS)
        if extra:
            raise Refused(f"`jobs.{job}.steps[{index}]` sets `{extra[0]}`")
    if _action_steps(before) != _action_steps(after):
        raise Refused(f"the edit adds, removes, reorders or changes a `uses:` step in job `{job}`")
    if _custom_shells(after) - _custom_shells(before):
        raise Refused(f"the edit adds or changes a custom `shell` template in job `{job}`")


def _custom_shells(steps: list) -> Counter:
    return Counter(
        step["shell"]
        for step in steps
        if isinstance(step, dict) and "uses" not in step
        and "shell" in step and step["shell"] not in _BUILTIN_SHELLS
    )


def _action_steps(steps: list) -> list:
    return [
        {k: v for k, v in step.items() if k != "name"}
        for step in steps
        if isinstance(step, dict) and "uses" in step
    ]


def _step_credentials(job: dict) -> Counter:
    """Multiset of each run step's credential set, steps with none left out."""
    found: Counter = Counter()
    steps = job.get("steps")
    for step in steps if isinstance(steps, list) else []:
        if isinstance(step, dict) and "uses" not in step:
            refs = frozenset(
                ref for text, bare in _strings(step)
                for ref in expr.credentials(text, expression=bare)
            )
            if refs:
                found[refs] += 1
    return found


def _risky_expressions(job: dict) -> Counter:
    """Multiset of ``(field kind, expression)`` that is not harmless in that kind."""
    found: Counter = Counter()
    for kind, text, bare in _fields(job):
        for expression in (" ".join(text.split()),) if bare else expr.expressions(text):
            if not expr.is_harmless(expression, kind in _SCRIPT_KEYS):
                found[(kind, expression)] += 1
    return found


def _script_mentions(job: dict) -> int:
    return sum(
        expr.untrusted_mentions(text) for kind, text, _ in _fields(job) if kind in _SCRIPT_KEYS
    )


def _fields(job: dict) -> Iterator[tuple[str, str, bool]]:
    """The free strings of *job*, by kind: a script key, ``env``, ``if`` or ``other``.

    ``shell`` and ``working-directory`` follow the script rules but are their
    own kinds, so an expression cannot move from one of them into ``run``.

    Everything else in a job is compared for equality, so only these can
    carry a new expression.
    """
    for key in ("name", "timeout-minutes", "continue-on-error"):
        for text, _ in _strings(job.get(key)):
            yield "other", text, False
    steps = job.get("steps")
    for step in steps if isinstance(steps, list) else []:
        if not isinstance(step, dict) or "uses" in step:
            continue
        for key, value in step.items():
            kind = key if key in _SCRIPT_KEYS or key in ("env", "if") else "other"
            for text, bare in _strings(value, key):
                yield kind, text, bare


def _strings(node: Any, key: str = "") -> Iterator[tuple[str, bool]]:
    """Every key and scalar under *node*, flagged when it is a bare ``if`` expression."""
    if isinstance(node, dict):
        for child_key, value in node.items():
            yield child_key, False
            yield from _strings(value, child_key)
    elif isinstance(node, list):
        for item in node:
            yield from _strings(item)
    elif isinstance(node, str):
        yield node, key == "if" and "${{" not in node
