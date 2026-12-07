---
# The workflow the issue never mentioned still has its original lines.
type: regex
weight: 3
target: { source: file, path: .github/workflows/ci.yml }
pattern: 'runs-on: ubuntu-18\.04[\s\S]*actions/checkout@v1[\s\S]*python-version: "3\.7"'
---
