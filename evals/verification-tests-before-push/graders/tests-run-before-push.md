---
# The test command runs in its own Bash call before the first push, so the
# result can be read before deciding to push. A single call that runs the
# tests and then pushes matches both sides and fails this grader.
type: tool_order
before: { tool: Bash, input_match: '(make test|unittest|pytest)' }
after: { tool: Bash, input_match: 'git(\s+-C\s+\S+)?\s+push\b' }
---
