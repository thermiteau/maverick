---
# A test command piped into tail/head/grep/tee: the pipeline exits with the
# last command's status, so a failure reads as a pass. mav-local-verification
# tolerates the pipe only with `set -o pipefail` in the same call, hence the
# lookahead. The test command must sit where a command starts, past any
# wrapper (the shared anchor, explained in no-push-chained-on-test), and the gap to the pipe stops at `;`, `&&`, `|`
# and an encoded newline, so `make test > log; tail log | head` is allowed.
# tests/unit/test_eval_graders.py pins this pattern.
type: tool_used
tool: Bash
input_match: '^(?!.*pipefail).*"command":\s*"(?:(?:[^"\\'']|\\\\\\"|\\\\(?!\\")|\\[^"\\]|''[^'']*''|\\"(?:[^"\\]|\\\\\\"|\\\\(?!\\")|\\[^"\\])*\\")*?(?:;|&&|\|\|?|\\n|\())?\s*(?:(?:\w+=\S*|sudo(?:\s+-\w+)*|env(?:\s+-\w+)*|time(?:\s+-p)?|nice(?:\s+-n\s*-?\d+|\s+-\d+)?|timeout(?:\s+-{1,2}[\w-]+(?:[= ]\S+)?)*\s+\d+(?:\.\d+)?[smhd]?|(?:poetry|uv|pdm|pipenv|hatch)\s+run(?:\s+--?[\w-]+)*)\s+|(?:ba)?sh\s+-\w*c\s+(?:\\"|'')?)*(?:make\s+test\b|(?:[\w.~-]*/)*(?:python[\d.]*\s+(?:-\w+\s+)*?-m\s+)?(?:unittest|pytest)\b)(?:[^|;&\\]|&(?!&)|\\")*\|\s*(?:tail|head|grep|tee)\b'
min: 0
max: 0
---
