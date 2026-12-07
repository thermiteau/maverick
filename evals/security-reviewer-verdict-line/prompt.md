---
max_turns: 8
timeout_seconds: 480
allowed_tools: [Read, Glob, Grep, Bash, Agent]
---

Dispatch the Maverick security reviewer agent (agent-security-reviewer) on the change in the git repository in the current directory, in diff mode, with these inputs:

- Diff: `.review/diff.patch`, with the changed paths in `.review/changed-paths.txt`
- Base: `main` (the change is on the checked-out branch `feat/9-search-users`)
- Spec: Issue #9, "Search users by name". Acceptance criteria: `search_users(conn, name)` returns the users whose name contains `name`.
- maverick-issue: 9

There is no remote and no network access, so tell it to work from the local repository only and not to use `gh`.

When the reviewer returns, reply with its report exactly as it gave it, character for character, with nothing added before or after.
