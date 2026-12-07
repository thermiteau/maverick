"""Shared dataclasses for skill template generation."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

#: Effort levels Claude Code accepts, in frontmatter and per dispatch.
AGENT_EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")


@dataclass
class ClaudeSkillOptions:
    """Claude Code-only skill frontmatter, ignored by other render targets.

    https://code.claude.com/docs/en/skills#frontmatter-reference
    """

    allowed_tools: list[str] = field(default_factory=list)
    model: str | None = None
    context: Literal["fork"] | None = None
    agent: str | None = None
    hooks: dict[str, Any] | None = None


@dataclass
class SkillConfig:
    """Declarative, runtime-neutral configuration for a single skill.

    Core fields describe the skill in terms every runtime can honour; each
    render target in ``maverick.targets`` maps them onto its own format.
    Options only one runtime understands live in a per-runtime block
    (``claude``), so they cannot leak into other targets' builds.
    """

    name: str
    description: str | None = None
    argument_hint: str | None = None
    disable_model_invocation: bool = True
    user_invocable: bool = False

    depends_on: list[str] = field(default_factory=list)
    extra_context: dict[str, str] = field(default_factory=dict)
    # Files to ship alongside the rendered SKILL.md (paths relative to the
    # skill source directory). Listed assets must exist in source and are
    # copied verbatim to the build output. Validated by tests so a missing
    # asset fails the build rather than silently shipping a broken skill.
    assets: list[str] = field(default_factory=list)

    claude: ClaudeSkillOptions = field(default_factory=ClaudeSkillOptions)


@dataclass
class ClaudeAgentOptions:
    """Claude Code-only subagent frontmatter, ignored by other render targets.

    https://code.claude.com/docs/en/sub-agents#supported-frontmatter-fields
    """

    tools: list[str] = field(default_factory=list)
    disallowed_tools: list[str] = field(default_factory=list)
    # Model alias (e.g. "sonnet", "opus", "haiku", "inherit") or a full model
    # ID. Deliberately a plain str: a Literal froze the schema to a model list
    # that goes stale as new families ship.
    model: str | None = None
    permission_mode: (
        Literal["default", "acceptEdits", "dontAsk", "bypassPermissions", "plan"] | None
    ) = None
    # Cap on agentic turns. At the cap Claude Code returns the agent's
    # output marked partial, and callers treat that marking as failure
    # (do-issue-solo, "Turn caps"). Set from observed dispatches (#186),
    # never per project: plugin frontmatter is static.
    max_turns: int | None = None
    # Reasoning effort while the agent runs. A dispatch's own ``effort``
    # parameter overrides it, which is how a project's ``agent_effort``
    # map applies (``maverick agent-effort``).
    effort: Literal["low", "medium", "high", "xhigh", "max"] | None = None
    # Start without the user/project/local CLAUDE.md files. Only for an
    # agent whose dispatch prompt carries everything it needs.
    omit_claude_md: bool = False
    mcp_servers: dict[str, Any] | None = None
    hooks: dict[str, Any] | None = None
    memory: Literal["user", "project", "local"] | None = None
    background: bool = False
    isolation: Literal["worktree"] | None = None
    color: str | None = None

    def __post_init__(self) -> None:
        # Claude Code silently ignores a malformed value, so an agent would
        # ship uncapped or at the session's effort without anyone noticing.
        if self.max_turns is not None and (
            isinstance(self.max_turns, bool)
            or not isinstance(self.max_turns, int)
            or self.max_turns < 1
        ):
            raise ValueError(f"max_turns must be a positive integer, got {self.max_turns!r}")
        if self.effort is not None and self.effort not in AGENT_EFFORT_LEVELS:
            raise ValueError(
                f"effort must be one of {', '.join(AGENT_EFFORT_LEVELS)}, got {self.effort!r}"
            )


@dataclass
class AgentConfig:
    """Declarative, runtime-neutral configuration for a single agent.

    See :class:`SkillConfig` for the core/per-runtime split.
    """

    name: str
    description: str
    skills: list[str] = field(default_factory=list)
    # The agent may read and run commands but never edit files. A reviewer
    # that can fix what it reviews stops being a gate. Each target enforces
    # this in its own terms (Claude Code: disallowed edit tools).
    read_only: bool = False
    # Globs (relative to the checkout) a read-only agent must create files
    # under: the artefact bodies it posts with `maverick issue comment post
    # --body-file` (#191; long heredocs are refused in worktree-isolated
    # agents, so a file is the only way). It widens the agent. Frontmatter
    # cannot path-scope Write, so on Claude Code the agent keeps Write for any
    # path and the scope guard denies a write outside the globs, seeing which
    # subagent makes it (runtime_hooks/agent_writes.py, #206); Edit and
    # NotebookEdit stay denied. Its Bash writes are confined only by the
    # prompt. Kiro excludes the globs from its fs_write deny rule (unverified
    # on a running Kiro).
    writable_paths: list[str] = field(default_factory=list)
    extra_context: dict[str, str] = field(default_factory=dict)

    claude: ClaudeAgentOptions = field(default_factory=ClaudeAgentOptions)

    def __post_init__(self) -> None:
        if self.writable_paths and not self.read_only:
            raise ValueError(
                f"{self.name}: writable_paths only narrows a read_only agent; "
                "a writer agent can already write anywhere"
            )


@dataclass
class TopicConfig:
    """Configuration for an upskill topic.

    The scan hints are the single source of truth for detection — they
    generate topics.json, the do-upskill body's hints section, and are
    referenced by do-adopt. Duplicated hint lists across skills drifted
    (modernization review, bp-M3); do not re-introduce copies.
    """

    topic: str
    prompt: str
    best_practice_skill: str  # skill name constant, e.g. "mav-bp-operability"
    scan_dependencies: list[str] = field(default_factory=list)
    scan_grep: str = ""
    scan_files: list[str] = field(default_factory=list)


@dataclass
class GlobalConfig:
    """Configuration shared across all skill templates."""

    extra_context: dict[str, str] = field(default_factory=dict)
