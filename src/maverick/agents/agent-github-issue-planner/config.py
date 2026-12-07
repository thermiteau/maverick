from maverick.models import AgentConfig, ClaudeAgentOptions
from maverick.names import (
    AGENT_GITHUB_ISSUE_PLANNER,
    MAV_CREATE_TASKS,
    MAV_GITHUB_ISSUE_WORKFLOW,
    MAV_SCOPE_BOUNDARIES,
)

CONFIG = AgentConfig(
    name=AGENT_GITHUB_ISSUE_PLANNER,
    description=(
        """Takes a solution design and produces an ordered task list. Dispatched by do-issue-solo and do-issue-guided as a subagent so that planning does not consume the caller's context window."""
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
        MAV_CREATE_TASKS,
        MAV_SCOPE_BOUNDARIES,
    ],
    claude=ClaudeAgentOptions(
        color="green",
        # Mechanical decomposition of an existing design — a haiku-class task.
        model="haiku",
        max_turns=30,
        effort="low",
        # The design comment and the skills listed above carry most of what
        # it needs. It loses the project's conventions for the issues it
        # creates on the sub-issue path (path-scoped rules still load when it
        # reads matching files), so the workflows pass those conventions in
        # the dispatch prompt.
        omit_claude_md=True,
    ),
)
