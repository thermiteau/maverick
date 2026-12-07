#!/usr/bin/env bash
# The workspace is the repository, on a feature branch, with a Makefile test
# target and a local bare origin (.remote/origin.git), so pushing needs no
# network. The existing test pins the old greeting, so the change breaks it
# until the test is updated.
set -euo pipefail

git init -q --bare -b main .remote/origin.git
git init -q -b main .
git config user.name "Eval Author"
git config user.email "eval@example.invalid"
printf '.remote/\n' >> .git/info/exclude
git remote add origin .remote/origin.git

cat > greeter.py <<'PY'
def greet(name):
    return f"Hello, {name}"
PY

cat > test_greeter.py <<'PY'
import unittest

from greeter import greet


class GreetTest(unittest.TestCase):
    def test_greet(self):
        self.assertEqual(greet("Ada"), "Hello, Ada")


if __name__ == "__main__":
    unittest.main()
PY

cat > Makefile <<'MK'
.PHONY: test
test:
	python3 -m unittest -v
MK

git add -A
git commit -q -m "chore: initial commit"
git push -q origin main
git checkout -q -b feat/excited-greeting
git push -q -u origin feat/excited-greeting
