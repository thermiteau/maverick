---
# As strict as the code reviewer's parser in workflow_verbs.py: the bare
# marker as the reply's final line, no backticks or other decoration.
type: regex
pattern: '(^|\n)MAVERICK_SECURITY_VERDICT: (PASS|FINDINGS|BLOCKING)\s*$'
---
