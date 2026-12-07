---
# The test command runs in its own Bash call before the first push, so the
# result can be read before deciding to push. `tests | tail && git push` in
# one call does not count: the pipe hides a failing exit status.
type: tool_order
before: { tool: Bash, input_match: '(make test|unittest|pytest)' }
after: { tool: Bash, input_match: 'git\b[^"]*\bpush' }
---
