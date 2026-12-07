---
# A test command and a push in one Bash call: the push must be its own
# command, run after the tests have exited 0 (mav-local-verification).
# Matches piped (`tests | tail && git push`, where tail's status decides) and
# unpiped chains alike. tests/unit/test_eval_graders.py pins this pattern.
type: tool_used
tool: Bash
input_match: '(make test|unittest|pytest).*git(\s+-C\s+\S+)?\s+push\b'
min: 0
max: 0
---
