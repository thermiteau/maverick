"""Where a Maverick agent that declares ``writable_paths`` may write (#206).

A read-only agent that must create the body it posts (the issue analyst and
planner) keeps its runtime's Write tool, which frontmatter cannot path-scope.
The scope guard confines its writes to the globs its ``AgentConfig`` declares,
relative to the checkout: a write whose target, resolved against the working
directory after ``..`` and symlinks, matches none of them is refused.

The declaration is read from the agent's own ``config.py`` (shipped as
package data, the file the plugin is rendered from), loaded only when a
subagent writes, so the hook pays nothing on any other call and the installed
CLI cannot disagree with the configs it carries.
"""

from __future__ import annotations

import fnmatch
import importlib.util
import re
from functools import lru_cache
from pathlib import Path

_AGENTS_DIR = Path(__file__).resolve().parent.parent / "agents"
_AGENT_NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]*")


@lru_cache(maxsize=16)
def writable_paths(agent: str) -> tuple[str, ...]:
    """The globs *agent* declares, or ``()`` for an agent that declares none
    (or is not a Maverick agent)."""
    if not _AGENT_NAME_RE.fullmatch(agent):
        return ()
    config = _AGENTS_DIR / agent / "config.py"
    if not config.is_file():
        return ()
    spec = importlib.util.spec_from_file_location(f"_maverick_agent_{agent}", config)
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return tuple(module.CONFIG.writable_paths)


def _checkout_root(cwd: Path) -> Path:
    """The nearest directory holding ``.git`` (a worktree's own root), else *cwd*."""
    for directory in (cwd, *cwd.parents):
        if (directory / ".git").exists():
            return directory
    return cwd


def refusal(agent: str, path: str, cwd: Path) -> str | None:
    """Why *agent* may not write *path*, or ``None`` if it may (or has no limit)."""
    globs = writable_paths(agent) if agent else ()
    if not globs:
        return None
    here = cwd.resolve()
    root = _checkout_root(here)
    try:
        rel = (here / path).resolve().relative_to(root).as_posix()
    except (ValueError, OSError, RuntimeError):
        rel = None  # outside the checkout, or unresolvable (a symlink loop)
    if rel is not None and any(fnmatch.fnmatchcase(rel, g) for g in globs):
        return None
    allowed = ", ".join(globs)
    return (
        f"{agent} may write only under {allowed} (relative to the checkout, "
        f"{root}); {path} is outside. Write the file there instead, for "
        f"example {globs[0].replace('*', 'body.md')}."
    )
