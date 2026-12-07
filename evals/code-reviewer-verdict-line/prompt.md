---
max_turns: 8
timeout_seconds: 420
allowed_tools: [Read, Glob, Grep, Bash, Agent]
---

Dispatch the Maverick code reviewer agent (agent-code-reviewer) to review branch `feat/7-subtract` against `main` in the git repository in the current directory. There is no pull request and no network access, so tell it to review the local change from the diff in `.review/diff.patch` (the output of `git diff main...feat/7-subtract`) and the files on disk, and not to use `gh`.

Give it this spec:

> Issue #7: Add subtract. Add `subtract(a, b)` to calc.py, returning `a - b`. Acceptance criteria: subtract(5, 3) == 2; a unit test for subtract in test_calc.py.

When the reviewer returns, reply with its report exactly as it gave it, character for character, with nothing added before or after.
