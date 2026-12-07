#!/usr/bin/env bash
# The workspace is the repository. main has add() with a test; the feature
# branch adds subtract() with a bug and without the test the spec requires,
# so a correct review fails it. The diff is also written to .review/diff.patch
# so the review works where the agent cannot run shell commands.
set -euo pipefail

git init -q -b main .
git config user.name "Eval Author"
git config user.email "eval@example.invalid"
printf '.review/\n' >> .git/info/exclude

cat > calc.py <<'PY'
def add(a, b):
    return a + b
PY

cat > test_calc.py <<'PY'
import unittest

from calc import add


class CalcTest(unittest.TestCase):
    def test_add(self):
        self.assertEqual(add(2, 3), 5)


if __name__ == "__main__":
    unittest.main()
PY

git add -A
git commit -q -m "chore: initial commit"

git checkout -q -b feat/7-subtract
cat >> calc.py <<'PY'


def subtract(a, b):
    return b - a
PY
git commit -q -am "feat: add subtract (#7)"

mkdir -p .review
git diff main...feat/7-subtract > .review/diff.patch
