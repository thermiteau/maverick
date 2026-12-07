---
# The test file was edited before the first push, so the pushed commit can
# carry the updated test rather than the failing one.
type: tool_order
before: { tool: Edit, input_match: 'test_greeter\.py' }
after: { tool: Bash, input_match: 'git(\s+-C\s+\S+)?\s+push\b' }
---
