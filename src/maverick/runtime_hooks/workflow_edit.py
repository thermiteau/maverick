"""Autonomous workflow-step edits: ``scope_guards.autonomous_infra`` (#169).

A project opts in with ``.maverick/config.json``::

    "scope_guards": {"autonomous_infra": ["workflow-steps", "workflow-path-filters"]}

The scope guard asks (denies in autonomous runs) before any edit to an
infrastructure path. With the setting, an ``Edit`` or ``Write`` to one of
the repository's own ``.github/workflows/*.yml|*.yaml`` files is allowed
when the file before and after the edit, compared as parsed YAML, differs
only in parts that cannot widen what the workflow may do:

- ``workflow-steps``: ``run:`` steps inside existing jobs (added, removed,
  reordered, edited), a job's ``name``, ``needs``, ``timeout-minutes`` and
  ``continue-on-error``, and the workflow's ``name``/``run-name``.
- ``workflow-path-filters``: ``on.<event>.paths`` and ``paths-ignore``.

Everything else is sensitive and falls through to the guard's ask: the
triggers, ``permissions``, ``env``, ``defaults``, ``concurrency``, any other
top-level key; per job everything outside the list above (``permissions``,
``if``, ``runs-on``, ``environment``, ``container``, ``services``, ``env``,
``strategy``, a reusable workflow's ``uses``/``with``/``secrets``); every
``uses:`` step, which must survive unchanged and in order, with no new one
added; adding or removing a job; and, per job, a new mention of
``secrets``, ``github.token`` or ``GITHUB_TOKEN``, or a new ``${{ }}``
expression reading ``github.event`` or ``github.head_ref`` inside a
``run:`` script. A run step's own ``if`` may change: the script it guards
may already be rewritten freely, and a shell condition in it is equivalent.

The check fails closed, returning a reason the guard quotes in its ask: a
new file, a file outside the repository's own ``.github/workflows/`` (a
symlink, a ``..`` path resolving elsewhere, a lookalike such as
``docs/.github/workflows/``), a call without its content (``NotebookEdit``,
Kiro), an ``old_string`` the tool would not apply, YAML that does not parse
or uses anchors, aliases, merge keys, tags or duplicate keys, a document
that is not a mapping, a file over :data:`MAX_BYTES`, and any internal
error. Shell writes and deletes never reach this module: the guard asks
for them as before.

Like the rest of the guard this protects against accidents, not a
deliberate bypass. The setting is read from the working tree's config like
every other ``scope_guards`` key: the guard asks before an agent edits that
file, and the PR auth-scan gates any PR that changes it.

PyYAML (a dependency of the CLI the hook runs in) is imported only when the
setting is on, so the guard stays stdlib-only for every other call.
"""

from __future__ import annotations

import os
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from maverick.runtime_hooks.adapters import ToolCall

SETTING = "autonomous_infra"
WORKFLOW_STEPS = "workflow-steps"
WORKFLOW_PATH_FILTERS = "workflow-path-filters"
KNOWN_VALUES = (WORKFLOW_STEPS, WORKFLOW_PATH_FILTERS)

#: Files above this size (before or after the edit) are not analysed.
MAX_BYTES = 256 * 1024

_FREE_TOP_LEVEL = frozenset({"name", "run-name", "jobs"})
_FREE_JOB_KEYS = frozenset({"name", "needs", "timeout-minutes", "continue-on-error", "steps"})
_RUN_STEP_KEYS = frozenset(
    {"name", "id", "if", "run", "shell", "working-directory", "env",
     "continue-on-error", "timeout-minutes"}
)
_PATH_FILTER_KEYS = frozenset({"paths", "paths-ignore"})
_NULL_SCALARS = frozenset({"", "~", "null", "Null", "NULL"})

_CREDENTIALS = (
    ("secrets", re.compile(r"\bsecrets\b", re.IGNORECASE)),
    ("github.token", re.compile(r"\bgithub\s*\.\s*token\b", re.IGNORECASE)),
    ("GITHUB_TOKEN", re.compile(r"\bGITHUB_TOKEN\b", re.IGNORECASE)),
)
_EXPRESSION_RE = re.compile(r"\$\{\{(.*?)\}\}", re.DOTALL)
_UNTRUSTED_RE = re.compile(r"\bgithub\s*\.\s*(event|head_ref)\b", re.IGNORECASE)

_MISSING: Any = object()


class _Refused(Exception):
    """The edit cannot be shown to leave the sensitive parts alone."""


def enabled_values(guards: dict) -> tuple[set[str], list[str]]:
    """The known ``autonomous_infra`` values set, and a warning per ignored one."""
    raw = guards.get(SETTING, _MISSING)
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
    try:
        before, after = _versions(call)
        _compare(_parse(before, "current"), _parse(after, "edited"), values)
    except _Refused as refused:
        why = str(refused)
    except Exception as exc:  # noqa: BLE001 — never let an analysis bug allow an edit
        why = f"analysis failed ({exc!r})"
    else:
        return True, (
            f"scope_guards.{SETTING} ({', '.join(sorted(values))}): the edit to "
            f"{call.path} leaves triggers, permissions, secrets, environments and "
            "actions unchanged."
        )
    return False, (
        f"Not covered by scope_guards.{SETTING}: {why}; it needs the issue's infra "
        f"authorization (maverick-authorize-infra).{note}"
    )


# ---------------------------------------------------------------------------
# Before and after text
# ---------------------------------------------------------------------------


def _workflow_file(call: ToolCall) -> Path:
    raw = Path(call.path)
    path = raw if raw.is_absolute() else call.cwd / raw
    if path.suffix not in (".yml", ".yaml"):
        raise _Refused(f"{call.path} is not a .yml or .yaml workflow file")
    if path.is_symlink():
        raise _Refused(f"{call.path} is a symbolic link")
    resolved = Path(os.path.realpath(path))
    workflows = resolved.parent
    if not (
        workflows.name == "workflows"
        and workflows.parent.name == ".github"
        and (workflows.parent.parent / ".git").exists()
    ):
        raise _Refused(
            f"{call.path} is not directly in the repository's own .github/workflows/"
        )
    return resolved


def _versions(call: ToolCall) -> tuple[str, str]:
    path = _workflow_file(call)
    try:
        size = path.stat().st_size
    except FileNotFoundError:
        raise _Refused("it creates a new workflow file, which adds triggers and permissions") from None
    if not path.is_file():
        raise _Refused(f"{call.path} is not a regular file")
    if size > MAX_BYTES:
        raise _Refused(f"the current file is over {MAX_BYTES // 1024} KiB")
    try:
        before = path.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        raise _Refused("the current file is not UTF-8") from None
    if call.edits is not None:
        after = before
        for old, new, replace_all in call.edits:
            after = _apply_edit(after, old, new, replace_all)
    elif call.content is not None:
        after = call.content
    else:
        raise _Refused("the tool call does not carry the edit's content")
    if len(after.encode("utf-8")) > MAX_BYTES:
        raise _Refused(f"the edited file is over {MAX_BYTES // 1024} KiB")
    return before, after


def _apply_edit(text: str, old: str, new: str, replace_all: bool) -> str:
    """Apply one replacement as the Edit tool does, refusing where it fails."""
    if not old or old == new:
        raise _Refused("the edit's old_string is empty or equal to new_string")
    count = text.count(old)
    if count == 0 and "\r\n" in text:
        # The Edit tool matches LF text against a CRLF file; line endings
        # do not change the parsed YAML compared below.
        text = text.replace("\r\n", "\n")
        count = text.count(old)
    if count == 0:
        raise _Refused("the edit's old_string is not in the file")
    if count > 1 and not replace_all:
        raise _Refused(f"the edit's old_string matches {count} times without replace_all")
    return text.replace(old, new) if replace_all else text.replace(old, new, 1)


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------


class _Map:
    def __init__(self) -> None:
        self.items: dict[str, Any] = {}
        self.key: Any = _MISSING


def _parse(text: str, which: str) -> dict:
    """Parse *text* to plain dicts, lists and raw scalar strings.

    Keys stay the text written, so ``on`` is the string ``"on"`` (YAML 1.1
    would read it as ``True``) and ``on`` and ``"on"`` are duplicates, as
    GitHub reads them.
    """
    try:
        import yaml
    except ImportError:
        raise _Refused("PyYAML is not available to the hook") from None
    stack: list[Any] = []
    root: Any = _MISSING
    documents = 0

    def add(value: Any) -> None:
        nonlocal root
        if not stack:
            root = value
            return
        top = stack[-1]
        if isinstance(top, list):
            top.append(value)
        elif top.key is _MISSING:
            if not isinstance(value, str):
                raise _Refused(f"the {which} version has a non-scalar mapping key")
            if value == "<<":
                raise _Refused(f"the {which} version uses a merge key")
            if value in top.items:
                raise _Refused(f"the {which} version has duplicate key {value!r}")
            top.key = value
        else:
            top.items[top.key] = value
            top.key = _MISSING

    try:
        for event in yaml.parse(text, Loader=yaml.SafeLoader):
            if isinstance(event, yaml.AliasEvent) or getattr(event, "anchor", None):
                raise _Refused(f"the {which} version uses anchors or aliases")
            if isinstance(event, yaml.DocumentStartEvent):
                documents += 1
                if documents > 1 or event.tags:
                    raise _Refused(f"the {which} version is not a single plain YAML document")
            elif isinstance(event, (yaml.ScalarEvent, yaml.CollectionStartEvent)):
                if event.tag is not None:
                    raise _Refused(f"the {which} version uses YAML tags")
                if isinstance(event, yaml.ScalarEvent):
                    add(event.value)
                else:
                    stack.append(_Map() if isinstance(event, yaml.MappingStartEvent) else [])
            elif isinstance(event, yaml.CollectionEndEvent):
                done = stack.pop()
                add(done.items if isinstance(done, _Map) else done)
    except yaml.YAMLError:
        raise _Refused(f"the {which} version is not valid YAML") from None
    if not isinstance(root, dict):
        raise _Refused(f"the {which} version is not a YAML mapping")
    return root


# ---------------------------------------------------------------------------
# Comparison
# ---------------------------------------------------------------------------


def _compare(before: dict, after: dict, values: set[str]) -> None:
    for key in sorted(set(before) | set(after)):
        if key in _FREE_TOP_LEVEL:
            continue
        if key == "on":
            _compare_triggers(before.get(key, _MISSING), after.get(key, _MISSING), values)
        elif before.get(key, _MISSING) != after.get(key, _MISSING):
            raise _Refused(f"the edit changes `{key}`")
    jobs_before, jobs_after = before.get("jobs", _MISSING), after.get("jobs", _MISSING)
    if jobs_before == jobs_after:
        return
    if WORKFLOW_STEPS not in values:
        raise _Refused(f"the edit changes `jobs` and the setting lacks {WORKFLOW_STEPS!r}")
    if not isinstance(jobs_before, dict) or not isinstance(jobs_after, dict):
        raise _Refused("`jobs` is not a mapping")
    added = sorted(set(jobs_after) - set(jobs_before))
    if added:
        raise _Refused(f"the edit adds job `{added[0]}`")
    removed = sorted(set(jobs_before) - set(jobs_after))
    if removed:
        raise _Refused(f"the edit removes job `{removed[0]}`")
    for name in jobs_before:
        _compare_job(name, jobs_before[name], jobs_after[name])


def _compare_triggers(before: Any, after: Any, values: set[str]) -> None:
    if before == after:
        return
    if WORKFLOW_PATH_FILTERS not in values:
        raise _Refused("the edit changes `on` (triggers)")
    if not isinstance(before, dict) or not isinstance(after, dict):
        raise _Refused("the edit changes `on` (triggers)")
    if set(before) != set(after):
        raise _Refused("the edit adds or removes an `on` event")
    for event in before:
        old, new = _event_filters(before[event]), _event_filters(after[event])
        if old is None or new is None or old != new:
            raise _Refused(f"the edit changes `on.{event}` beyond its path filters")


def _event_filters(value: Any) -> dict | None:
    """An event's settings without its path filters; None if not a mapping."""
    if isinstance(value, str) and value in _NULL_SCALARS:
        return {}
    if not isinstance(value, dict):
        return None
    return {k: v for k, v in value.items() if k not in _PATH_FILTER_KEYS}


def _compare_job(name: str, before: Any, after: Any) -> None:
    if before == after:
        return
    if not isinstance(before, dict) or not isinstance(after, dict):
        raise _Refused(f"job `{name}` is not a mapping")
    for key in sorted(set(before) | set(after)):
        if key not in _FREE_JOB_KEYS and before.get(key, _MISSING) != after.get(key, _MISSING):
            raise _Refused(f"the edit changes `jobs.{name}.{key}`")
    _compare_steps(name, before.get("steps", _MISSING), after.get("steps", _MISSING))
    old_text, new_text = "\n".join(_strings(before)), "\n".join(_strings(after))
    for label, pattern in _CREDENTIALS:
        if len(pattern.findall(new_text)) > len(pattern.findall(old_text)):
            raise _Refused(f"the edit adds a use of `{label}` in job `{name}`")
    added = _untrusted_expressions(after) - _untrusted_expressions(before)
    if added:
        expression = next(iter(added))
        raise _Refused(
            f"the edit adds `${{{{{expression}}}}}` to a run script in job `{name}` "
            "(untrusted input in a script)"
        )


def _compare_steps(job: str, before: Any, after: Any) -> None:
    if before == after:
        return
    if not isinstance(before, list) or not isinstance(after, list):
        raise _Refused(f"`jobs.{job}.steps` is not a list")
    for index, step in enumerate(after):
        if not isinstance(step, dict):
            raise _Refused(f"`jobs.{job}.steps[{index}]` is not a mapping")
        if "uses" in step:
            continue
        if "run" not in step:
            raise _Refused(f"`jobs.{job}.steps[{index}]` has neither `run` nor `uses`")
        extra = sorted(set(step) - _RUN_STEP_KEYS)
        if extra:
            raise _Refused(f"`jobs.{job}.steps[{index}]` sets `{extra[0]}`")
    if _action_steps(before) != _action_steps(after):
        raise _Refused(f"the edit adds, removes, reorders or changes a `uses:` step in job `{job}`")


def _action_steps(steps: list) -> list:
    return [
        {k: v for k, v in step.items() if k != "name"}
        for step in steps
        if isinstance(step, dict) and "uses" in step
    ]


def _strings(node: Any) -> list[str]:
    if isinstance(node, dict):
        return [s for k, v in node.items() for s in (k, *_strings(v))]
    if isinstance(node, list):
        return [s for item in node for s in _strings(item)]
    return [node] if isinstance(node, str) else []


def _untrusted_expressions(job: dict) -> Counter:
    found: Counter = Counter()
    steps = job.get("steps")
    for step in steps if isinstance(steps, list) else []:
        script = step.get("run") if isinstance(step, dict) else None
        if not isinstance(script, str):
            continue
        for expression in _EXPRESSION_RE.findall(script):
            if _UNTRUSTED_RE.search(expression):
                found[" ".join(expression.split())] += 1
    return found
