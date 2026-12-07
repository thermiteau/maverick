from maverick.models import AgentConfig, ClaudeAgentOptions
from maverick.names import (
    AGENT_IMPLEMENTER,
    MAV_LOCAL_VERIFICATION,
    MAV_SCOPE_BOUNDARIES,
)

CONFIG = AgentConfig(
    name=AGENT_IMPLEMENTER,
    description=(
        "Implements one task (or a group of tasks, per the project's implementer.grouping"
        " setting), or a round of fixes, of a story in its worktree: runs do-code,"
        " verifies locally, commits and pushes, then returns a short structured summary"
        " per task. Dispatched by do-issue-solo so that source files, test output"
        " and fix iterations never enter the story agent's context window."
    ),
    skills=[
        MAV_LOCAL_VERIFICATION,
        MAV_SCOPE_BOUNDARIES,
    ],
    claude=ClaudeAgentOptions(
        color="green",
        # p95 110, p99 137 turns over 713 dispatches (#186): the cap bounds a
        # runaway, not a long grouped task. At the cap the caller treats the
        # dispatch as failed and checks the worktree for partial work.
        max_turns=160,
    ),
)
