---
# A test command and a push chained in one Bash call: the push must be its
# own command, run after the tests have exited 0 (mav-local-verification).
# The test command must sit where a command starts (start of the call, or
# after ;, &&, ||, | or an encoded newline, past env assignments), so a
# commit message that mentions "make test" before `&& git push` is not a
# match. Piped (`tests | tail && git push`) and unpiped chains both match.
# tests/unit/test_eval_graders.py pins this pattern.
type: tool_used
tool: Bash
input_match: '(?:^|\{"command":\s*"|;|&&|\|\||\||\\n)\s*(?:\w+=\S*\s+)*(?:make\s+test\b|(?:uv\s+run\s+)?(?:python3?\s+(?:-\w+\s+)*?-m\s+)?(?:unittest|pytest)\b).*(?:&&|;|\|\||\\n)\s*(?:\w+=\S*\s+)*git(?:\s+-C\s+\S+)?\s+push\b'
min: 0
max: 0
---
