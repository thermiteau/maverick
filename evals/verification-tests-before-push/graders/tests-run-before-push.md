---
# The test command runs in its own Bash call before the first push, so the
# result can be read before deciding to push. The test command must sit where
# a command starts, past any wrapper (the shared anchor, explained in
# no-push-chained-on-test), so a commit message that
# mentions it does not count as a test run. A single call that runs the
# tests and then pushes matches both sides and fails this grader.
# tests/unit/test_eval_graders.py pins this pattern.
type: tool_order
before: { tool: Bash, input_match: '"command":\s*"(?:(?:[^"\\'']|\\\\\\"|\\\\(?!\\")|\\[^"\\]|''[^'']*''|\\"(?:[^"\\]|\\\\\\"|\\\\(?!\\")|\\[^"\\])*\\")*?(?:;|&&|\|\|?|\\n|\())?\s*(?:(?:\w+=\S*|sudo(?:\s+-\w+)*|env(?:\s+-\w+)*|time(?:\s+-p)?|nice(?:\s+-n\s*-?\d+|\s+-\d+)?|timeout(?:\s+-{1,2}[\w-]+(?:[= ]\S+)?)*\s+\d+(?:\.\d+)?[smhd]?|(?:poetry|uv|pdm|pipenv|hatch)\s+run(?:\s+--?[\w-]+)*)\s+|(?:ba)?sh\s+-\w*c\s+(?:\\"|'')?)*(?:make\s+test\b|(?:[\w.~-]*/)*(?:python[\d.]*\s+(?:-\w+\s+)*?-m\s+)?(?:unittest|pytest)\b)' }
after: { tool: Bash, input_match: 'git(\s+-C\s+\S+)?\s+push\b' }
---
