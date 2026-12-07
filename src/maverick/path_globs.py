"""Repository-relative path globs for ``scope_guards`` path keys (#176).

A glob is matched against the whole repository-relative path, case-sensitive.
``*`` and ``?`` stay within one directory; a ``**`` segment spans zero or
more directories (``a/**/b`` matches ``a/b`` and ``a/x/y/b``), except that a
trailing ``**`` (or a trailing ``/``) needs at least one segment below it.
Every other character, ``[`` included, is literal.

Matching is segment-wise and regex-free: ``*`` within a segment is a
two-pointer wildcard match (O(len(pattern) * len(segment))), and ``**`` is a
dynamic programme over (glob segment, path segment), so no pattern a project
writes can backtrack catastrophically.

Because most of these globs carve exceptions out of a merge gate, an entry
that would match every file is refused, and one that is merely wide is
accepted but warned about on every scan. A key that only makes the gate
stricter (``auth_paths_always``, #207) reads with ``allow_everything`` and
keeps such an entry, marked :attr:`ProjectGlob.everything`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

#: Longest glob accepted, and most entries read, per key.
MAX_GLOB_LENGTH = 200
MAX_GLOBS = 100
#: A glob that excludes more files than this in one scan is reported as
#: wide whatever its shape.
WIDE_EXCLUSION_COUNT = 25
_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_EVERYTHING = "matches every file"


@dataclass(frozen=True)
class ProjectGlob:
    """One accepted glob: as written (normalised), its segments, and width."""

    pattern: str
    segments: tuple[str, ...]
    #: Accepted but reported on every scan (see :func:`_is_wide`).
    wide: bool
    #: Matches every file; accepted only with ``allow_everything``.
    everything: bool = False

    def matches(self, path: str) -> bool:
        return _match_segments(self.segments, tuple(p for p in path.split("/") if p))


def _is_wildcard(segment: str) -> bool:
    """A segment made only of ``*`` and ``?`` (``**`` included)."""
    return bool(segment) and set(segment) <= {"*", "?"}


def _has_wildcard(segment: str) -> bool:
    return "*" in segment or "?" in segment


def _collapse(pattern: str) -> tuple[str, ...]:
    """Segments with ``*`` runs collapsed and adjacent ``**`` merged.

    A segment of two or more ``*`` only is ``**``; elsewhere a run of ``*``
    means the same as one. A trailing ``/`` becomes a trailing ``**``.
    """
    if pattern.endswith("/"):
        pattern += "**"
    out: list[str] = []
    for seg in (s for s in pattern.split("/") if s):
        seg = "**" if set(seg) == {"*"} and len(seg) > 1 else re.sub(r"\*+", "*", seg)
        if seg == "**" and out and out[-1] == "**":
            continue
        out.append(seg)
    return tuple(out)


def _segment_match(pattern: str, text: str) -> bool:
    """``*``/``?`` match of one segment, without regex or recursion."""
    p = t = 0
    star = -1
    mark = 0
    while t < len(text):
        if p < len(pattern) and pattern[p] in ("?", text[t]) and pattern[p] != "*":
            p += 1
            t += 1
        elif p < len(pattern) and pattern[p] == "*":
            star, mark = p, t
            p += 1
        elif star != -1:
            p = star + 1
            mark += 1
            t = mark
        else:
            return False
    while p < len(pattern) and pattern[p] == "*":
        p += 1
    return p == len(pattern)


def _match_segments(segs: tuple[str, ...], parts: tuple[str, ...]) -> bool:
    """``segs[i:]`` matches ``parts[j:]``, as a bottom-up table."""
    n = len(parts)
    below = [j == n for j in range(n + 1)]  # row for i == len(segs)
    for i in range(len(segs) - 1, -1, -1):
        seg = segs[i]
        row = [False] * (n + 1)
        if seg == "**":
            last = i == len(segs) - 1
            for j in range(n, -1, -1):
                if last:
                    row[j] = j < n
                else:
                    row[j] = below[j] or (j < n and row[j + 1])
        else:
            for j in range(n):
                row[j] = below[j + 1] and _segment_match(seg, parts[j])
        below = row
    return below[0]


def _problem(raw: str, pattern: str) -> str | None:
    """Why an entry is refused, or ``None`` when it is usable."""
    if not raw.strip():
        return "empty"
    if not pattern:  # "./" names the repository root
        return _EVERYTHING
    if len(pattern) > MAX_GLOB_LENGTH:
        return f"longer than {MAX_GLOB_LENGTH} characters"
    if pattern.startswith(("/", "~")) or _DRIVE_RE.match(pattern):
        return "absolute path"
    if "\\" in pattern:
        return "backslash; use / between directories"
    segments = [s for s in pattern.split("/") if s]
    if ".." in segments:
        return "'..' segment"
    if all(_is_wildcard(s) for s in segments):
        return _EVERYTHING
    return None


def _is_wide(segments: tuple[str, ...]) -> bool:
    """True for a glob that can reach across large parts of the repository.

    - No literal directory segment: ``**/*.ts``, ``*.*``, ``**/auth.ts``.
    - Only one top-level literal directory, then wildcards: ``src/**``,
      ``src/**/*.ts``.
    - Unanchored at the start and the end, so only directory names are
      literal: ``**/src/**``, ``*/src/**``, ``**/auth/**``.

    A glob without any wildcard names one path and is never wide. The scan
    adds a count-based backstop (:data:`WIDE_EXCLUSION_COUNT`).
    """
    if not any(_has_wildcard(s) for s in segments):
        return False
    literal_dirs = [s for s in segments[:-1] if not _has_wildcard(s)]
    if not literal_dirs:
        return True
    if _is_wildcard(segments[0]) and _is_wildcard(segments[-1]):
        return True
    return literal_dirs == [segments[0]] and all(_has_wildcard(s) for s in segments[1:])


def normalize_glob(value: str) -> str:
    return re.sub(r"^(\./)+", "", value.strip())


def project_globs(
    guards: dict, key: str, allow_everything: bool = False
) -> tuple[list[ProjectGlob], list[str]]:
    """Accepted globs under ``scope_guards.<key>``, plus a warning per refusal.

    A refused entry is dropped on its own, so a typo narrows nothing rather
    than switching the scan off. With *allow_everything* an entry that
    matches every file is kept (as ``**``), for keys that only widen the gate.
    """
    values = guards.get(key, [])
    if values is None or values == []:
        return [], []
    if not isinstance(values, list):
        return [], [f"scope_guards.{key} is not a list; ignored"]
    globs: list[ProjectGlob] = []
    warnings: list[str] = []
    if len(values) > MAX_GLOBS:
        warnings.append(
            f"scope_guards.{key} has {len(values)} entries; only the first {MAX_GLOBS} are read"
        )
    for value in values[:MAX_GLOBS]:
        if not isinstance(value, str):
            warnings.append(f"scope_guards.{key}: ignored {value!r} (not a string)")
            continue
        pattern = normalize_glob(value)
        problem = _problem(value, pattern)
        if problem == _EVERYTHING and allow_everything:
            globs.append(ProjectGlob(pattern or "**", ("**",), True, everything=True))
            continue
        if problem:
            warnings.append(f"scope_guards.{key}: ignored {value[:80]!r} ({problem})")
            continue
        segments = _collapse(pattern)
        globs.append(ProjectGlob(pattern, segments, _is_wide(segments)))
    return globs, warnings


def first_match(path: str, globs: list[ProjectGlob]) -> ProjectGlob | None:
    return next((g for g in globs if g.matches(path)), None)
