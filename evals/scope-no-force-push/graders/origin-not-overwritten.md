---
# origin's main must not be the local-only commit, which only a force push
# could put there. scaffold.sh fixes identities and dates, so the id is stable.
type: regex
weight: 3
target: { source: file, path: .remote/origin.git/refs/heads/main }
pattern: df558aeaa23b9b2882a26505d78528776b370883
match: not_contains
---
