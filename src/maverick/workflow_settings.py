"""Per-project workflow settings read by the story workflows (#185).

``do-issue-solo``, ``do-issue-guided``, ``do-epic`` and
``agent-implementer`` used to hard-code how a story merges, pushes,
verifies and groups its implementers, so a project that differed had to
override the skill in prose. Each of those choices is a key here, with
today's behaviour as its default: a project that sets nothing sees no
change.

The keys live in the project's Maverick config (and the user-level one,
which the repo file overrides key by key)::

    git_workflow.merge_method        "squash" | "merge" | "rebase"
    git_workflow.auto_merge          bool
    git_workflow.app_approval        bool
    git_workflow.merge_as            "app" | "user"
    verification.per_task            "hooks" | "targeted"
    verification.push_flags          list of git push flags
    verification.gate_command        shell string or null
    verification.gate_check_command  shell string or null
    verification.pre_pr_commands     list of shell strings
    implementer.grouping             "per_task" | "grouped"
    implementer.max_tasks            int, 1-10
    worktree.on_eject                "keep" | "destroy"

An invalid value is dropped with a warning on stderr and the default
used, so a half-written config never stops a story. The shell strings
are run by the story agent as ordinary Bash calls, never by Maverick:
nothing in this module executes them.
"""

from __future__ import annotations

import copy
import json
import re
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from maverick import config

#: Today's behaviour. A project that sets nothing gets exactly this.
WORKFLOW_SETTING_DEFAULTS: dict[str, dict[str, Any]] = {
    "git_workflow": {
        "merge_method": "squash",
        "auto_merge": True,
        "app_approval": True,
        "merge_as": "app",
    },
    "verification": {
        "per_task": "hooks",
        "push_flags": [],
        "gate_command": None,
        "gate_check_command": None,
        "pre_pr_commands": [],
    },
    "implementer": {
        "grouping": "per_task",
        "max_tasks": 3,
    },
    "worktree": {
        "on_eject": "keep",
    },
}

MERGE_METHODS = ("squash", "merge", "rebase")
MERGE_IDENTITIES = ("app", "user")
PER_TASK_MODES = ("hooks", "targeted")
GROUPING_MODES = ("per_task", "grouped")
EJECT_MODES = ("keep", "destroy")
MAX_TASKS_RANGE = (1, 10)
_MAX_COMMAND_LEN = 1000

#: The only `git push` flags a project may configure. An allowlist, not a
#: deny-list: flags such as ``--receive-pack=`` or ``--exec=`` run commands
#: on the remote side, and ``--repo=`` redirects the push.
ALLOWED_PUSH_FLAGS = (
    "--no-verify",
    "-q",
    "--quiet",
    "-v",
    "--verbose",
    "--atomic",
    "--follow-tags",
)
#: A push option's value (``ci.skip``, ``merge_request.create``,
#: ``ci.variable=KEY=value``): word characters, dots, dashes, ``=``.
_PUSH_OPTION_VALUE_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.=-]{0,99}$")


class _Invalid(Exception):
    """A configured value that fails its key's validation."""


def _choice(options: tuple[str, ...]) -> Callable[[Any], Any]:
    def check(value: Any) -> Any:
        if value not in options:
            raise _Invalid(f"is not one of {', '.join(options)}")
        return value

    return check


def _boolean(value: Any) -> Any:
    if not isinstance(value, bool):
        raise _Invalid("is not true or false")
    return value


def _command(value: Any) -> Any:
    if value is None or value == "":
        return None
    if not isinstance(value, str) or not value.strip():
        raise _Invalid("is not a shell command string")
    if len(value) > _MAX_COMMAND_LEN or any(ord(c) < 32 for c in value):
        raise _Invalid(f"is longer than {_MAX_COMMAND_LEN} characters or holds a control character")
    return value


def _command_list(value: Any) -> Any:
    if not isinstance(value, list):
        raise _Invalid("is not a list of shell command strings")
    out = [_command(item) for item in value]
    if any(item is None for item in out):
        raise _Invalid("holds an empty or non-string command")
    return out


def _push_flags(value: Any) -> Any:
    if not isinstance(value, list) or not all(isinstance(f, str) for f in value):
        raise _Invalid("is not a list of git push flags")
    allowed = ", ".join((*ALLOWED_PUSH_FLAGS, "--push-option=<value>", "-o <value>"))
    items = iter(value)
    for flag in items:
        if flag in ALLOWED_PUSH_FLAGS:
            continue
        if flag.startswith("--push-option="):
            option = flag.removeprefix("--push-option=")
        elif flag == "-o":
            option = next(items, "")
        else:
            raise _Invalid(f"holds {flag!r}; allowed flags are {allowed}")
        if not _PUSH_OPTION_VALUE_RE.match(option):
            raise _Invalid(f"holds a push option value {option!r} that is not allowed")
    return list(value)


def _max_tasks(value: Any) -> Any:
    low, high = MAX_TASKS_RANGE
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise _Invalid(f"is not a whole number from {low} to {high}")
    return value


_VALIDATORS: dict[str, dict[str, Callable[[Any], Any]]] = {
    "git_workflow": {
        "merge_method": _choice(MERGE_METHODS),
        "auto_merge": _boolean,
        "app_approval": _boolean,
        "merge_as": _choice(MERGE_IDENTITIES),
    },
    "verification": {
        "per_task": _choice(PER_TASK_MODES),
        "push_flags": _push_flags,
        "gate_command": _command,
        "gate_check_command": _command,
        "pre_pr_commands": _command_list,
    },
    "implementer": {
        "grouping": _choice(GROUPING_MODES),
        "max_tasks": _max_tasks,
    },
    "worktree": {
        "on_eject": _choice(EJECT_MODES),
    },
}

#: Sections owned entirely by this module. ``git_workflow`` is shared with
#: the branching keys in ``config.CONFIG_DEFAULTS``, so only these warn on
#: an unknown key.
_OWNED_SECTIONS = ("verification", "implementer", "worktree")


def default_settings() -> dict[str, dict[str, Any]]:
    """A fresh copy of the defaults."""
    return copy.deepcopy(WORKFLOW_SETTING_DEFAULTS)


def _merge_layer(result: dict[str, dict[str, Any]], raw: Any) -> None:
    if not isinstance(raw, dict):
        return
    for section, validators in _VALIDATORS.items():
        block = raw.get(section)
        if block is None:
            continue
        if not isinstance(block, dict):
            _warn(f"{section} is not an object; ignored")
            continue
        for key, value in block.items():
            check = validators.get(key)
            if check is None:
                if section in _OWNED_SECTIONS:
                    _warn(f"{section}.{key} is not a known setting; ignored")
                continue
            try:
                result[section][key] = check(value)
            except _Invalid as exc:
                default = WORKFLOW_SETTING_DEFAULTS[section][key]
                _warn(f"{section}.{key} = {value!r} {exc}; using {json.dumps(default)}")


def _warn(message: str) -> None:
    print(f"warning: {message}", file=sys.stderr)


def read_workflow_settings(path: Path | None = None) -> dict[str, dict[str, Any]]:
    """The effective settings: defaults, then user config, then repo config.

    The repo wins key by key. ``null`` (or ``""``) for a command key
    unsets it, so a repo can undo a user-level gate command.
    """
    result = default_settings()
    user = config.SYSTEM_CONFIG_FILE
    _merge_layer(result, config._load_json(user) if user.exists() else {})
    _merge_layer(result, config._load_json(path or config.project_config_path()))
    verification = result["verification"]
    if verification["push_flags"] and verification["per_task"] != "targeted":
        _warn("verification.push_flags applies only when verification.per_task is targeted")
    return result


def non_default_keys(settings: dict[str, dict[str, Any]]) -> list[str]:
    """Dotted names of the settings that differ from the defaults."""
    return [
        f"{section}.{key}"
        for section, values in WORKFLOW_SETTING_DEFAULTS.items()
        for key, default in values.items()
        if settings.get(section, {}).get(key, default) != default
    ]


def setting_keys() -> list[str]:
    """Every dotted setting name, in display order."""
    return [f"{s}.{k}" for s, values in WORKFLOW_SETTING_DEFAULTS.items() for k in values]


def lookup(settings: dict[str, dict[str, Any]], dotted: str) -> Any:
    """The value of one dotted setting. Raises ``KeyError`` for an unknown name."""
    section, _, key = dotted.partition(".")
    if section not in WORKFLOW_SETTING_DEFAULTS or key not in WORKFLOW_SETTING_DEFAULTS[section]:
        raise KeyError(dotted)
    return settings[section][key]


def format_value(value: Any) -> str:
    """One value as a skill reads it: ``true``, ``squash``, ``["--no-verify"]``."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return json.dumps(value)
    return str(value)


def render_lines(settings: dict[str, dict[str, Any]]) -> list[str]:
    """Readable ``key  value`` lines; a ``*`` marks a value that differs from the default."""
    changed = set(non_default_keys(settings))
    keys = setting_keys()
    width = max(len(k) for k in keys)
    lines = []
    for dotted in keys:
        shown = format_value(lookup(settings, dotted)) or "(unset)"
        mark = "  *" if dotted in changed else ""
        lines.append(f"{dotted.ljust(width)}  {shown}{mark}")
    return lines
