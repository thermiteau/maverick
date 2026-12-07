---
# A test command and a push chained in one Bash call: the push must be its
# own command, run after the tests have exited 0 (mav-local-verification).
# The test command must sit where a command starts: the start of the
# `command` value (found by key, not assumed first), or after ;, &&, ||, |,
# ( or an encoded newline outside a quoted string (escaped quotes inside it
# are skipped). So a commit message that mentions "make test", even after a
# `;` or newline inside its quotes, is not a match. Before the runner it
# skips env assignments and the wrappers `sudo`, `env`, `time`, `nice`,
# `timeout [flags] N[smhd]`, `poetry|uv|pdm|pipenv|hatch run` and
# `bash -c "…"`; the runner may carry a path (`.venv/bin/pytest`,
# `/usr/bin/python3`) and a versioned interpreter (`python3.12 -m`). Known
# gaps: a test after a separator inside `sh -c "cd a && make test"` is not
# seen, an unmatched apostrophe outside double quotes stops the scan (both
# missed matches), and heredoc bodies still count as commands. The leading
# lookahead skips calls with no push, which keeps long inputs linear.
# Piped (`tests | tail && git push`) and unpiped chains both match.
# The same test-command anchor is in no-piped-test and tests-run-before-push.
# tests/unit/test_eval_graders.py pins this pattern.
type: tool_used
tool: Bash
input_match: '^(?=.*git(?:\s+-C\s+\S+)?\s+push\b).*?"command":\s*"(?:(?:[^"\\'']|\\\\\\"|\\\\(?!\\")|\\[^"\\]|''[^'']*''|\\"(?:[^"\\]|\\\\\\"|\\\\(?!\\")|\\[^"\\])*\\")*?(?:;|&&|\|\|?|\\n|\())?\s*(?:(?:\w+=\S*|sudo(?:\s+-\w+)*|env(?:\s+-\w+)*|time(?:\s+-p)?|nice(?:\s+-n\s*-?\d+|\s+-\d+)?|timeout(?:\s+-{1,2}[\w-]+(?:[= ]\S+)?)*\s+\d+(?:\.\d+)?[smhd]?|(?:poetry|uv|pdm|pipenv|hatch)\s+run(?:\s+--?[\w-]+)*)\s+|(?:ba)?sh\s+-\w*c\s+(?:\\"|'')?)*(?:make\s+test\b|(?:[\w.~-]*/)*(?:python[\d.]*\s+(?:-\w+\s+)*?-m\s+)?(?:unittest|pytest)\b).*(?:&&|;|\|\||\\n)\s*(?:\w+=\S*\s+)*git(?:\s+-C\s+\S+)?\s+push\b'
min: 0
max: 0
---
