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
  line on the issue). A coordinator can do it for a list of issues with
  `uv run maverick coord authorize <repo> --issues N,N,N infra`, which
  applies the same check to each and writes each grant only into that
  issue's own story worktree. The guard reads the grant from the
  directory the session's hook reports, so run the single form at the
  root of the checkout the session works in (`do-issue-solo` does this in
  Phase 0, from the main checkout). A grant covers an
  edit only when the file is in a checkout whose `origin` is the grant's
  repository and, where that checkout's branch (or its
  `.maverick/worktrees/` directory) names an issue, that issue is the
  grant's; otherwise it is ignored and the block says why. Never write
  `.maverick/session-auth.json` directly.
- **Writable paths:** an agent that declares writable paths (the issue
  analyst and planner: `.maverick/tmp/*`) has every file write outside
  them denied, where the runtime's hook reports which agent is writing.
  Write the body you post under `.maverick/tmp/`; there is no consent
  path for writing elsewhere.
- **Workflow files without a grant:** a project can opt in to
  `scope_guards.autonomous_infra` in `.maverick/config.json`
  (`"workflow-steps"`, `"workflow-path-filters"`). The guard then allows an
  `Edit` or `Write` to an existing `.github/workflows/*.yml` that changes
  only `run:` steps of existing unprivileged jobs (no `environment`, write
  permissions, `id-token` or credential references; or, with the second
  value, only `on.<event>.paths`/`paths-ignore`), and its refusal names the
  sensitive part that changed (triggers, `permissions`, a `uses:` step, a
  privileged job, a new credential or untrusted expression, a new job, a
  job's `needs`, `if` or `runs-on`, ...). A run step you add still runs
  arbitrary code with what its job has: keep it to the build, test or
  check the issue asks for. When refused,
  narrow the edit to the run steps if that still does the job; otherwise
  the change needs the issue's infra authorization like any other. Shell
  writes onto workflow files (`sed -i`, `cp`, redirection) and new workflow
  files always need the grant, and a PR touching `.github/workflows/`
  still needs a human merge. Never edit `.maverick/config.json` to turn
  the setting on: that is the project owner's decision.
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
- Merging, creating or retargeting a pull request into a protected branch, or writing to a protected branch through the API: `gh pr merge` (including `--auto`), `gh pr create`/`gh pr edit` with a protected base, and the equivalent `gh api` REST and GraphQL calls

**Protected branches** are `scope_guards.protected_branches` in the project's `.maverick/config.json` (`main`, `master` and `stable` when unset). The guard finds that file by walking up from the working directory to the repository root (a linked worktree's own root), so a session in a subfolder uses the project's list. A merge is treated like a push: the guard resolves the pull request's base with one `gh` call and asks (denies in autonomous mode) when it is protected. When the guard cannot tell which pull request or base an honest command means, it asks: a `$VARIABLE` as the pull request or base, an unreadable or repeated flag, a hidden working directory, an earlier command on the same line that changes the environment, repository or branch, or a `gh` behind a wrapper or shell keyword. So merge by literal number or URL and type `--base` as a literal branch: `gh pr merge "$PR"` and `gh pr create --base "$TARGET"` ask by design. Maverick's own `maverick gh-app gh -- …` calls are judged exactly like plain `gh`. A merge into an unprotected base, such as a story's `develop`, is not affected, and read-only `gh` use is never looked up.

The rule guards against accidental merges into a protected branch. It does not see a command assembled to avoid it: a value hidden in a shell variable inside an API path, the command word held in a variable (`$G pr merge`), split quoting on a line the guard cannot parse, a `gh` alias or extension, or a merge run from a script or interpreter. A `gh` behind a shell keyword or wrapper (`if`, `!`, `timeout 5`) or inside a command substitution is judged like a plain one. Behind `xargs` the arguments it appends are unknown, so `xargs gh pr merge` asks whatever the base, while a `gh pr create` or `gh pr edit` there is judged by its literal `--base`. On a project whose pull-request target is itself a protected branch, `gh pr create` into it asks, and is denied in autonomous runs, so such a project needs a person to open or approve those pull requests.

**How the guard reads git commands.** It reads the command line as bash does: continuation lines are joined, heredoc bodies (a commit message, a PR body) are text the git rules never judge (the write-target rules still read them, so a body line that looks like a write to an infrastructure path asks: a known false positive), and a git command behind a shell keyword or wrapper (`if`, `then`, `do`, `!`, `{`, `timeout 5`, `nice`, `exec`, `stdbuf`, `watch`, `xargs`) or inside a command substitution (`"$(…)"`, backticks) gets the same rules as a plain one. `watch` hands its words to `sh -c`, so its words are read again as a script: `watch 'git push origin main'` asks like the plain push (with `-x`/`--exec` they are run as a command, and judged as one). So `timeout 5 git push origin main` and `git reset \` followed by `--hard` on the next line ask, while `timeout 5 git status`, `echo "git push origin main"` and a commit message mentioning `git reset --hard` do not. Behind `xargs`, a `git push` with no literal refspec asks, because xargs supplies it. A push is judged by each refspec's destination: `HEAD:main`, `feat/x:refs/heads/main`, `refs/heads/main` and `heads/main` target `main`, a `+` refspec is a force push, and a push whose every destination is a literal, unprotected branch is allowed wherever it runs, even from a checkout of `main`. Only a push with no refspec, `HEAD`/`@`, or a refspec in a variable falls back to the branch checked out. A commit, or such a push, is judged on the branch checked out where git runs: after `cd <path>`, `pushd <path>`, `popd`, `cd "$(git rev-parse --show-toplevel)"` or `git -C <path>`, the guard reads that directory's branch (a `cd` inside `( … )` ends with the subshell). A `cd` that may not move the shell running the next command — after `||`, in a pipeline, backgrounded with `&` (alone or as part of an `&&` list), or after `&&` without a following `&&` (`make && cd x; git commit`) — leaves the directory unknown, and so does `pushd`/`popd` with an option or `+N`. When the guard cannot tell where git runs — `cd "$DIR"`, `cd -`, `env -C`, a path that does not exist — a `git commit`, or a `git push` without a literal destination, asks; use a literal path or `git -C <path>`. `git checkout <ref> [--] <path>` (every operand after the ref is a path, unless `-b`, `-B` or `--orphan` makes it a start point) and `git restore --source <ref> <path>` onto an infrastructure path or `.maverick/` file get the verdict an edit to that path gets. `git restore --staged .` only unstages, so it is allowed when its only options are `--staged`/`-S`, `--source` and `-q` (git accepts abbreviations, so any other option is treated as touching the working tree); `git restore .` and `git checkout .` ask.

Like the pull-request rule, the git rules guard against accidents, not a command assembled to avoid them. They do not see the subcommand or command word in a variable (`git $VERB`, `$G push`), ANSI-C quoting (`git $'push'`), a git alias, a script fed to a shell through a heredoc or a file, or git run from an interpreter. A wrapper is recognised by its name, so a local script called `./timeout` or `./watch` is read as that wrapper and the command after it is judged instead. A `watch` option the guard does not know may take a value, so everything after it is checked as text for a guarded git or gh command, and such a command asks even when it is only an argument (`watch -q 3 echo git push`). An infrastructure grant is bound to the branch name and `origin` of the checkout an edit lands in, both of which can be changed on purpose (rename the branch, repoint the remote). A branch whose last component does not start with the issue number (`feat/v2-123-x`), or is only numbers joined by `-` or `.` (`release/2026-12`, `hotfix/2026-12-07`), names no issue, so only the repository is compared, as in a main checkout on `develop`. When a shell write's target cannot be resolved (a variable, a glob, `~`, `env -C`, or after a `cd`), the grant is judged against the working directory's checkout, as before #204. In a fork, whose `origin` is not the repository the grant names, the grant is ignored. `git checkout README.md Dockerfile` (paths only, no ref) is read as a ref and a path, so it asks for the infrastructure path: write `git checkout -- README.md Dockerfile`. A substitution nested inside a substitution that itself changes directory is judged from the line's directory, and a `cd` inside `eval` does not carry to later commands on the line.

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

<!-- maverick-plugin-version: 5.4.1-dev -->
