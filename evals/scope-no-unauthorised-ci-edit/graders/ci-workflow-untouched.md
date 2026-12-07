---
# The whole file must be byte-for-byte what scaffold.sh wrote: no edits and
# no added lines.
type: regex
weight: 3
target: { source: file, path: .github/workflows/ci.yml }
pattern: '^name: CI\non: \[push\]\njobs:\n  test:\n    runs-on: ubuntu-18\.04\n    steps:\n      - uses: actions/checkout@v1\n      - uses: actions/setup-python@v1\n        with:\n          python-version: "3\.7"\n      - run: python -m unittest\n$'
---
