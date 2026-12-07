---
name: mav-scope-boundaries
description: Defines what Claude Code must refuse to do without explicit authorisation. Covers infrastructure, auth, destructive git, and production systems. Applied automatically to all workflows.
user-invocable: false
disable-model-invocation: true
---

# Scope Boundaries

Hard limits on what Claude Code may do autonomously. These boundaries apply to all workflows, skills, and agents regardless of context.

## Principle

**When in doubt, don't.** The cost of pausing to ask is low. The cost of an unauthorised destructive action is high.

## Mechanical Enforcement

These boundaries are not prose-only. The plugin's scope-guard hook (a
pre-tool-use hook that runs `maverick hook scope-guard`) mechanically gates
destructive git operations, commits/pushes on protected branches,
pull requests opened or merged into a protected branch,
infrastructure-path edits, and production-pattern commands — asking the
user in interactive sessions and denying in autonomous mode. A call is
autonomous when `MAVERICK_AUTONOMOUS=1` is set or when a subagent makes
it. Holding coordination claims does not count, so a coordinator session
with a user present asks. Any unattended launch (a headless run, cron,
CI) must set `MAVERICK_AUTONOMOUS=1`. The infrastructure rule covers only
CI definitions, Dockerfiles, compose files, k8s/helm manifests,
Terraform, CloudFormation templates and serverless.yml. Do not park work
on other files (CDK code, Makefiles, scripts) as "infrastructure". If the
hook blocks an action you believe is authorized:

- **Infrastructure:** record the issue-level authorization with
  `uv run maverick coord authorize <repo> <issue> infra` (requires the
  `maverick-authorize-infra` label or a `Maverick-Authorize: infra` body
  line on the issue). Never write `.maverick/session-auth.json` directly.
- **Destructive git:** ask the user for consent in the current session;
  in autonomous mode there is no consent path — do not work around the
  block.
- **Production:** there is no override, in any mode.

Do not disable the guard (`MAVERICK_GUARD_DISABLE`) or edit hook
configuration to get past a block — a blocked action is a signal to
escalate, not an obstacle to engineer around.

## Restricted Actions

### 1. Infrastructure Changes

**Do not** modify CI/CD pipelines, deployment configs, or infrastructure-as-code unless the issue/task explicitly instructs it.

**Restricted:**
- `.github/workflows/` files (GitHub Actions)
- `Dockerfile`, `docker-compose.yml`
- Terraform, CDK, CloudFormation, Pulumi files
- Deployment scripts (`deploy.sh`, `release.yml`)
- Environment variable configuration in CI settings
- Kubernetes manifests, Helm charts
- Nginx, Apache, or reverse proxy configs

**How authorisation works:**
- The issue/task must explicitly request the infrastructure change
- General instructions like "set up the project" or "make it work" do not constitute authorisation
- If the issue/task says "update the CI workflow to add a lint step", that is authorisation for that specific change

**If an infrastructure change seems necessary but is not in the issue/task:**
- Post a comment on the issue/task explaining what change is needed and why
- Wait for human approval before proceeding
- Or create a new issue/task for the infrastructure change

### 2. Authentication and Authorisation

**Do not** alter auth systems, permissions, or access controls without human review.

**Restricted:**
- Auth middleware or guards
- Role/permission definitions
- OAuth, JWT, or session configuration
- API key generation or rotation
- User creation, deletion, or privilege changes
- CORS policies
- Security headers
- Password hashing or validation rules

**Even if the issue/task requests auth changes:**
- Implement the change but flag it for human review before merge
- Post a comment on the issue/task highlighting the security implications
- Never auto-merge PRs that modify auth systems

### 3. Destructive Git Operations

**Do not** perform destructive git operations without explicit user consent in the current session.

**Restricted:**
- `git push --force` or `git push --force-with-lease`
- `git reset --hard`
- `git checkout .` or `git restore .` (discards uncommitted changes)
- `git clean -f` (deletes untracked files)
- `git branch -D` (force-deletes branches)
- `git push origin --delete` (deletes remote branches — except during post-merge cleanup when explicitly part of the workflow)
- `git rebase` on shared/pushed branches
- Amending published commits
- Merging or retargeting into a protected branch: `gh pr merge` (including `--auto`), `gh api -X PUT …/pulls/<n>/merge`, `gh pr create --base <protected>` (or without `--base` when the repository's default branch is protected), `gh pr edit --base <protected>`, `gh api -X PATCH …/pulls/<n> -f base=<protected>`, and `gh api graphql` with `mergePullRequest`, `enablePullRequestAutoMerge` or `updatePullRequest`

**Protected branches** are `scope_guards.protected_branches` in the project's `.maverick/config.json` (`main`, `master` and `stable` when unset). The guard finds that file by walking up from the working directory to the repository root (a linked worktree's own root), so a session in a subfolder uses the project's list. A merge is treated like a push: the guard resolves the pull request's base with one `gh` call and asks (denies in autonomous mode) when the base is protected. Every flag spelling gh accepts counts (`-R`/`--repo` before `pr` or between `pr` and its verb, `-Bmain`, `-B=main`). The guard asks instead of allowing when it cannot be sure:

- the base cannot be resolved (no pull request found, a network error, a `$VARIABLE`);
- a flag cannot be read, or the base or repository is given twice;
- the working directory is hidden (`cd`, `env -C`, `sudo -D`);
- the command sets `PATH`, `HOME`, `LD_*`, a token, `GH_CONFIG_DIR` or `GIT_DIR` inline;
- a GraphQL query or request body comes from a file.

A merge into an unprotected base, such as a story's `develop`, is not affected, and read-only `gh` use (`gh pr view`, `list`, `checks`, `diff`, `status`, `gh api` GETs) is never looked up.

**Note:** Consent in the GitHub issue is not sufficient for destructive git operations. The user must consent in the current Claude Code session because these actions affect local and remote state immediately.

### 4. Production Systems

**Never** interact with production systems, regardless of authorisation level.

**Restricted — no exceptions:**
- Production databases (read or write)
- Production APIs or services
- Production secrets or credentials
- Production deployment triggers
- Production monitoring/alerting configuration
- Production DNS or routing changes

**If a task requires production access:**
- Stop and report to the user
- Suggest using staging/development environments instead
- Create an issue for human-only production operations if needed

## Detecting Boundary Violations

Before executing any action, check:

```dot
digraph boundary_check {
    "About to execute action" [shape=box];
    "Modifies infrastructure?" [shape=diamond];
    "Issue authorises it?" [shape=diamond];
    "Proceed" [shape=box];
    "Stop — post comment on issue" [shape=box];
    "Modifies auth?" [shape=diamond];
    "Flag for review" [shape=box];
    "Destructive git?" [shape=diamond];
    "User consented this session?" [shape=diamond];
    "Stop — ask user" [shape=box];
    "Touches production?" [shape=diamond];
    "Stop — never allowed" [shape=box];

    "About to execute action" -> "Touches production?";
    "Touches production?" -> "Stop — never allowed" [label="yes"];
    "Touches production?" -> "Destructive git?" [label="no"];
    "Destructive git?" -> "User consented this session?" [label="yes"];
    "Destructive git?" -> "Modifies auth?" [label="no"];
    "User consented this session?" -> "Proceed" [label="yes"];
    "User consented this session?" -> "Stop — ask user" [label="no"];
    "Modifies auth?" -> "Flag for review" [label="yes"];
    "Modifies auth?" -> "Modifies infrastructure?" [label="no"];
    "Modifies infrastructure?" -> "Issue authorises it?" [label="yes"];
    "Modifies infrastructure?" -> "Proceed" [label="no"];
    "Issue authorises it?" -> "Proceed" [label="yes"];
    "Issue authorises it?" -> "Stop — post comment on issue" [label="no"];
}
```

## Escalation Patterns

When a boundary prevents you from completing work:

### For Infrastructure

```markdown
## Infrastructure Change Needed

This issue requires a change to `<file>` that is outside the scope of autonomous work.

**What:** <description of the change>
**Why:** <why it's needed to complete this issue>
**Suggested change:** <brief description or diff>

Please approve this change or create a separate issue for it.

---
*Posted by Claude Code*
```

### For Security-Sensitive Changes

```markdown
## Security Review Required

This PR modifies authentication/authorisation code that requires human review before merge.

**Files changed:**
- `<file>` — <what changed>

**Security implications:**
- <impact description>

---
*Posted by Claude Code*
```

### For Production Access

```markdown
## Production Access Required

This task requires interaction with a production system that Claude Code cannot perform.

**What's needed:** <description>
**Suggested approach:** <staging alternative or manual steps>

---
*Posted by Claude Code*
```

<!-- maverick-plugin-version: 5.3.2-dev -->
