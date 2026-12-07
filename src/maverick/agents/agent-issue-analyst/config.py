from maverick.models import AgentConfig, ClaudeAgentOptions
from maverick.names import (
    AGENT_ISSUE_ANALYST,
    MAV_CREATE_SOLUTION_DESIGN,
    MAV_GITHUB_ISSUE_WORKFLOW,
    MAV_SCOPE_BOUNDARIES,
)

CONFIG = AgentConfig(
    name=AGENT_ISSUE_ANALYST,
    description=(
        "Reads a GitHub issue, explores the codebase, and produces a solution design."
        " Dispatched by do-issue-solo and do-issue-guided as a subagent so that"
        " codebase exploration does not consume the caller's context window."
    ),
    # Prose already says "do not modify source code": Edit is denied. It
    # needs Write for the body it posts (#191). disallowedTools cannot
    # path-scope Write, so on the default target the scope guard confines it
    # to .maverick/tmp/, where `maverick issue comment post` deletes posted
    # bodies (#206); its Bash writes are confined only by the prompt.
    read_only=True,
    writable_paths=[".maverick/tmp/*"],
    skills=[
        MAV_GITHUB_ISSUE_WORKFLOW,
        MAV_CREATE_SOLUTION_DESIGN,
        MAV_SCOPE_BOUNDARIES,
    ],
    claude=ClaudeAgentOptions(
        color="cyan",
        # Turn caps sit above the p99 of observed dispatches (#186).
        max_turns=100,
    ),
)
