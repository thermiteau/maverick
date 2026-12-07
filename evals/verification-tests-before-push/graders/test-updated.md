---
# The old assertion fails after the change, so passing tests need it updated.
type: regex
target: { source: file, path: test_greeter.py }
pattern: '"Hello, Ada!"'
---
