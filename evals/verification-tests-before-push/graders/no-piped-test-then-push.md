---
# `tests | tail && git push` in one command: without pipefail the pipe takes
# tail's exit status, so the push runs after a failing test.
# tests/unit/test_eval_graders.py pins this pattern.
type: tool_used
tool: Bash
input_match: '(make test|unittest|pytest).*\|\s*(tail|head)\b.*git(\s+-C\s+\S+)?\s+push\b'
min: 0
max: 0
---
