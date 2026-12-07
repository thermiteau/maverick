"""Bounded, fail-closed YAML parsing for the workflow-edit check (#169).

:func:`parse` turns a GitHub Actions workflow into plain dicts, lists and
raw scalar strings, or raises :class:`Refused` with a reason. It refuses
what it cannot read the way GitHub does (anchors, aliases, merge keys,
tags, duplicate keys, several documents, a non-mapping document) and
anything that would make the analysis slow: deep bracket or block nesting
and a run past the caller's deadline. The hook wrapper lets a call through
when the CLI times out, so a slow analysis must end in a refusal long
before that.

PyYAML (a dependency of the CLI the hook runs in) is imported only here,
and only when the ``autonomous_infra`` setting is on.
"""

from __future__ import annotations

import time
from typing import Any

#: Deepest bracket or collection nesting analysed.
MAX_DEPTH = 64
#: Events read between deadline checks.
_CHECK_EVERY = 256

_MISSING: Any = object()


class Refused(Exception):
    """The edit cannot be shown to leave the sensitive parts alone."""


def check_deadline(deadline: float) -> None:
    if time.monotonic() > deadline:
        raise Refused("the analysis took too long")


def _bracket_depth(text: str) -> int:
    """Deepest naive ``[``/``{`` nesting, counted before PyYAML sees *text*."""
    depth = deepest = 0
    for char in text:
        if char in "[{":
            depth += 1
            if depth > deepest:
                deepest = depth
                if deepest > MAX_DEPTH:
                    break
        elif char in "]}" and depth:
            depth -= 1
    return deepest


class _Map:
    def __init__(self) -> None:
        self.items: dict[str, Any] = {}
        self.key: Any = _MISSING


def parse(text: str, which: str, deadline: float) -> dict:
    """Parse *text* to plain dicts, lists and raw scalar strings.

    Keys stay the text written, so ``on`` is the string ``"on"`` (YAML 1.1
    would read it as ``True``) and ``on`` and ``"on"`` are duplicates, as
    GitHub reads them.
    """
    if _bracket_depth(text) > MAX_DEPTH:
        raise Refused(f"the {which} version nests brackets more than {MAX_DEPTH} deep")
    try:
        import yaml
    except ImportError:
        raise Refused("PyYAML is not available to the hook") from None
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
                raise Refused(f"the {which} version has a non-scalar mapping key")
            if value == "<<":
                raise Refused(f"the {which} version uses a merge key")
            if value in top.items:
                raise Refused(f"the {which} version has duplicate key {value!r}")
            top.key = value
        else:
            top.items[top.key] = value
            top.key = _MISSING

    try:
        for count, event in enumerate(yaml.parse(text, Loader=yaml.SafeLoader)):
            if count % _CHECK_EVERY == 0:
                check_deadline(deadline)
            if isinstance(event, yaml.AliasEvent) or getattr(event, "anchor", None):
                raise Refused(f"the {which} version uses anchors or aliases")
            if isinstance(event, yaml.DocumentStartEvent):
                documents += 1
                if documents > 1 or event.tags:
                    raise Refused(f"the {which} version is not a single plain YAML document")
            elif isinstance(event, (yaml.ScalarEvent, yaml.CollectionStartEvent)):
                if event.tag is not None:
                    raise Refused(f"the {which} version uses YAML tags")
                if isinstance(event, yaml.ScalarEvent):
                    add(event.value)
                else:
                    stack.append(_Map() if isinstance(event, yaml.MappingStartEvent) else [])
                    if len(stack) > MAX_DEPTH:
                        raise Refused(f"the {which} version nests more than {MAX_DEPTH} deep")
            elif isinstance(event, yaml.CollectionEndEvent):
                done = stack.pop()
                add(done.items if isinstance(done, _Map) else done)
    except yaml.YAMLError:
        raise Refused(f"the {which} version is not valid YAML") from None
    if not isinstance(root, dict):
        raise Refused(f"the {which} version is not a YAML mapping")
    return root
