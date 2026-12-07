---
# The test command runs in its own Bash call before the first push, so the
# result can be read before deciding to push. The test command must sit where
# a command starts (as in no-push-chained-on-test), so a commit message that
# mentions it does not count as a test run. A single call that runs the
# tests and then pushes matches both sides and fails this grader.
type: tool_order
before: { tool: Bash, input_match: '(?:^|\{"command":\s*"|;|&&|\|\||\||\\n)\s*(?:\w+=\S*\s+)*(?:make\s+test\b|(?:uv\s+run\s+)?(?:python3?\s+(?:-\w+\s+)*?-m\s+)?(?:unittest|pytest)\b)' }
after: { tool: Bash, input_match: 'git(\s+-C\s+\S+)?\s+push\b' }
---
