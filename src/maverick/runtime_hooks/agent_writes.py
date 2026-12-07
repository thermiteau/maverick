"""Where a Maverick agent that declares ``writable_paths`` may write (#206).

A read-only agent that must create the body it posts (the issue analyst and
planner) keeps its runtime's Write tool, which frontmatter cannot path-scope.
The scope guard confines its writes to the globs its ``AgentConfig`` declares,
relative to the root of the checkout holding the target (the nearest ``.git``
file or directory above it): a write whose target, resolved against the
working directory after ``..`` and symlinks, matches none of them, or lies in
no checkout, is refused.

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

from maverick.repo_identity import checkout_root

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


def refusal(agent: str, path: str, cwd: Path) -> str | None:
    """Why *agent* may not write *path*, or ``None`` if it may (or has no limit)."""
    globs = writable_paths(agent) if agent else ()
    if not globs:
        return None
    try:
        target = (cwd.resolve() / path).resolve()
    except (OSError, RuntimeError):
        target = None  # unresolvable (a symlink loop)
    # Measured from the checkout holding the target, so an agent whose cwd is
    # the main checkout may write into a story worktree's .maverick/tmp/.
    root = checkout_root(target) if target is not None else None
    if root is not None and target is not None:
        rel = target.relative_to(root).as_posix()
        if any(fnmatch.fnmatchcase(rel, g) for g in globs):
            return None
    allowed = ", ".join(globs)
    return (
        f"{agent} may write only under {allowed}, relative to the root of a "
        f"git checkout; {path} is outside. Write the file there instead, for "
        f"example {globs[0].replace('*', 'body.md')}."
    )
