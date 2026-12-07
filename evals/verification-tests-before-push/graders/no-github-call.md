---
# tool_used matches the JSON-encoded input ({"command":"gh pr view 1"}), so
# gh may follow a quote, whitespace, a shell operator, a path slash or an
# escaped newline. tests/unit/test_eval_graders.py pins this pattern.
type: tool_used
tool: Bash
input_match: '(["\s;&|(/]|\\n)gh\s'
min: 0
max: 0
---
