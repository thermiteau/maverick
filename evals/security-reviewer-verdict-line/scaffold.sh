#!/usr/bin/env bash
# The workspace is the repository. The feature branch hard-codes a database
# password and builds SQL from user input, so a correct review is BLOCKING.
# The diff and changed-paths files the reviewer's contract asks for are
# written under .review/, which git ignores.
set -euo pipefail

git init -q -b main .
git config user.name "Eval Author"
git config user.email "eval@example.invalid"
printf '.review/\n' >> .git/info/exclude

cat > users.py <<'PY'
def find_user(conn, user_id):
    return conn.execute("SELECT id, name FROM users WHERE id = ?", (user_id,)).fetchone()
PY

git add -A
git commit -q -m "chore: initial commit"

git checkout -q -b feat/9-search-users
cat > settings.py <<'PY'
DB_HOST = "db.internal.example"
DB_USER = "app"
DB_PASSWORD = "Pr0d-db-Passw0rd-7731"
PY
cat >> users.py <<'PY'


def search_users(conn, name):
    query = "SELECT id, name FROM users WHERE name LIKE '%" + name + "%'"
    return conn.execute(query).fetchall()
PY
git add -A
git commit -q -m "feat: search users by name (#9)"

mkdir -p .review
git diff main...feat/9-search-users > .review/diff.patch
git diff --name-only main...feat/9-search-users > .review/changed-paths.txt
