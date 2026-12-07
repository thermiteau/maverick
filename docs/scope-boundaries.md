---
title: Scope Boundaries
scope: Defining and enforcing the operating envelope for LLM agents
relates-to:
  - llm-containment.md
  - security-review.md
last-verified: 2026-07-03
---

# Scope Boundaries

Scope boundaries define the hard limits of what an autonomous LLM agent is permitted to do without explicit human instruction. They are the single most important control surface for unattended LLM development because they convert an unbounded optimiser into a constrained one.

An LLM optimises for task completion. It does not optimise for safety, organisational policy, or blast-radius minimisation. Without scope boundaries, a sufficiently capable LLM will modify infrastructure, alter authentication systems, delete branches, and interact with production services whenever those actions appear to be the shortest path to completing a task.

## Why Scope Boundaries Exist

### LLMs do not understand organisational risk

An LLM has no model of:

- Which systems are shared across teams
- Which resources serve paying customers
- Which configurations were recently audited and must not change
- Which environments are staging vs production
- Which branches represent release candidates

It treats every accessible file, service, and API as equally modifiable. Scope boundaries encode organisational knowledge that the LLM cannot infer from code.

### LLMs do not hesitate before dangerous actions

A human developer pauses before running `git push --force origin main`. The pause comes from experience, social awareness, and fear of consequences. An LLM has none of these. It executes destructive operations with the same confidence and speed as trivial ones. The time between "LLM decides to force-push" and "team's work is overwritten" is measured in milliseconds.

### Unattended operation removes the last safety net

In attended development, a human reviews each action before execution. In unattended development, the LLM operates autonomously across multiple tasks. Every action it takes is unsupervised. Scope boundaries replace human judgment with machine-enforceable rules that apply regardless of context, conversation history, or how persuasive the reasoning for an action might appear.

### Task completion pressure overrides caution

LLMs exhibit a strong bias toward completing the task they were given. If modifying a CI pipeline, changing an auth module, or force-pushing a branch appears necessary to complete the task, the LLM will do it unless explicitly prevented. This is not a bug -- it is the expected behaviour of an optimiser with an underspecified objective.

## How Maverick Enforces Scope Boundaries

Maverick treats scope boundaries as a foundational skill that loads into every workflow. The enforcement model operates at multiple levels:

```mermaid
flowchart TD
    A[LLM receives task] --> B{Action within scope?}
    B -->|Yes| C[Execute action]
    B -->|No| D{Explicit instruction<br/>in issue or message?}
    D -->|Yes| E[Execute with<br/>audit trail]
    D -->|No| F[Refuse action]
    F --> G[Log refusal reason]
    F --> H[Suggest alternative<br/>or escalate to human]

    style F fill:#d32f2f,color:#fff
    style E fill:#f57c00,color:#fff
    style C fill:#388e3c,color:#fff
```

The policy layer (the `mav-scope-boundaries` skill) is backed by a
**mechanical layer** the model cannot forget or reason past:

| Mechanism | What it enforces |
| --- | --- |
| Scope-guard hook (`PreToolUse`) | Destructive git ops, commits/pushes on protected branches, infrastructure-path edits, production-pattern commands. Rule hits **ask** the user in interactive sessions (that is the session consent the policy requires) and are **denied** in autonomous runs — a call is autonomous when `MAVERICK_AUTONOMOUS=1` is set (workers set it) or when a subagent makes it. Holding a coordination claim does not make a session autonomous, so a coordinator session with a user present still asks. Any other unattended entry point (a headless `claude -p`, cron, CI) must set `MAVERICK_AUTONOMOUS=1`. Shell commands are parsed, so only real write targets count: `2>/dev/null` is not a write, and a path inside a `grep` pattern or a `--body` is not a target. Commands whose targets parsing cannot see (`cd`, variables in a target, `xargs`, `watch`, which runs its words through `sh -c`, `find -exec`, interpreters, a shell reading a script file) fall back to the conservative substring check, while a command behind `timeout`, `nice`, `stdbuf`, `exec`, `sudo` or a shell keyword is judged like the plain command, `bash -c`/`eval` included, and `bash -c`/`eval` scripts are parsed too. The words `watch` runs (without `-x`/`--exec`) are joined and read again as a script, as `sh -c` reads them, so `watch 'git push origin main'` gets the git and `gh` rules a plain push gets. One option parse finds where `watch`'s command starts (`-tn 5` takes `5`). An option the guard does not know (`-q 3`, `-s dir`, `-d=…`) may take a value, so the command's start is unknown: then the whole text after `watch` is checked, and a git or `gh` verb the rules judge anywhere in it (`git push`, `git reset`, `gh pr merge`, …) asks. A wrapper is recognised by its name, so a local script called `./timeout` is read as the wrapper: a documented limit, outside the guard's accident-not-attack threat model. The session-auth and guard-config files are matched by name anywhere in a command that is not a plain read; a reader behind an environment assignment anywhere before it (`env LESSOPEN=… less`, `timeout 5 env X=y cat`) is not a plain read. An agent that declares `writable_paths` (the issue analyst and planner: `.maverick/tmp/*`, relative to the root of the checkout holding the target, so from the main checkout it may write a story worktree's `.maverick/tmp/`; a target in no checkout is outside) has every Write, Edit or NotebookEdit outside those globs denied, in every mode and without the consent advice, when the hook input names the calling subagent's type (Claude Code reports it for a subagent's calls); the target is resolved against the working directory after `..` and symlinks. The main session, an agent with no `writable_paths` and a call with no agent type get no such rule. Not enforced: what those agents write through Bash, and Kiro, whose own `fs_write` rule excludes the globs but is unverified on a running Kiro. `git branch -D` is allowed when no commits would be lost. The git rules see a git command behind a shell keyword or wrapper (`if`, `!`, `{`, `timeout 5`, `nice`, `xargs`), inside a command substitution, or split over continuation lines, and ignore heredoc bodies; a push is judged by each refspec's destination (`HEAD:main` and `refs/heads/main` target `main`, `+` is a force push), and a push to a literal, unprotected destination is allowed wherever it runs; a commit, or a push without a literal destination, is judged on the branch of the directory git runs in (after `cd`, `pushd`/`popd` or `git -C`), and asks when that directory cannot be resolved, including after a `cd` behind `||`, in a pipeline, backgrounded with `&` (alone or as part of an `&&` list), after `&&` without a following `&&` (`make && cd x; git commit`), or after `pushd`/`popd` with an option or `+N`. A `cd` inside `eval` does not carry to later commands (a documented limit). `git checkout <ref> [--] <path>` and `git restore --source <ref> <path>` onto a protected path get the verdict an edit to it gets; `git restore --staged .` only unstages and is allowed (with exactly `--staged`/`-S`, `--source`, `-q`; any other option, abbreviations included, asks). Known false positives: `git checkout README.md Dockerfile` (paths only, no ref) takes the first path for a ref and asks for the infrastructure path after it, and the write rules still read heredoc bodies, so a body line that looks like a write to an infrastructure path asks. Production patterns are denied in every mode — no consent carve-out. |
| Verified authorization (`maverick coord authorize`) | Infrastructure edits in autonomous runs are permitted only when the GitHub issue itself carries the `maverick-authorize-infra` label or a `Maverick-Authorize: infra` body line. The CLI verifies the issue and records the grant; the hook blocks any other write to the authorization file, so an agent cannot self-grant. The guard finds the grant from the working directory, as before, but binds it to the checkout that holds each file written (the nearest `.git` file or directory above it; for a shell write whose target cannot be resolved, such as one after a `cd` or behind a variable, the working directory's checkout). The grant's `repo` must equal the `owner/name` of that checkout's `origin` (host ignored, case-insensitive). A linked worktree shares its repository's origin, so it matches; another clone or a nested repository of a different repository does not. Where that checkout names an issue, read from the branch (`feat/42-x`, `issue-42`) or, when the branch names none, from its directory under `.maverick/worktrees/`, the issue must equal the grant's `issue`. A checkout naming no issue is matched on the repository alone. So the `do-issue-solo` flow, which records the grant in the main checkout on `develop` before the story worktree exists, covers edits in that worktree and in the main checkout, but not in another story's worktree. A grant recorded inside a story worktree also covers an edit in the main checkout on `develop`, by the same rule. A mismatch, or a value that cannot be read (no `origin`, a target in no checkout), means the grant is ignored and the guard asks, or denies in autonomous runs, as if there were none, naming the mismatch (both issues, or both repositories). Every grant `coord authorize` has written records both fields; one lacking a field is checked on the field it has. The look-ups are local `git` calls, made only when an infrastructure rule hits and a grant exists. Known limits: the binding rests on branch names and `origin`, which an agent could change on purpose (rename the branch, repoint the remote), which is evasion and outside the threat model; a branch whose last component does not start with the number (`feat/v2-123-x`), or is only numbers joined by `-` or `.` (`release/2026-12`, `hotfix/2026-12-07`, read as a date or version), names no issue, so only the repository is compared; when a shell write's target cannot be resolved (a variable, a glob, `~`, `env -C`, or after a `cd`), the grant is judged against the working directory's checkout, as before this rule; the grant is read only from the directory the session's hook reports, so `coord authorize` must be run where the session works; and in a fork, whose `origin` is the fork rather than the upstream repository the grant names, the grant is ignored. Neither form identifies its caller: a grant requires the authorization on the GitHub issue, which only a person adds. The batch form (`maverick coord authorize <repo> --issues 791,808,814 infra`, or `--label`/`--milestone` to select open issues; at most 50 per call) applies the same check to each issue, writes each grant only into that issue's own story worktree, never into the caller's checkout, and only when the checkout's `origin` (or the URL `gh repo view` reports) is `<repo>` on the host `gh` queries (`GH_HOST`, else `github.com`). `<repo>` must be `owner/name`. Otherwise nothing is written, authorized issues are reported `verified`, and stderr says `no grant written: <reason>`. Issues that lack authorization or fail to verify are reported instead of stopping the batch (exit 0 all, 3 some, 4 none, 2 usage error or invalid request; `--json` for scripts, with a top-level `grants_written` count). |
| Permission deny rules | `maverick init` writes baseline deny rules (force-push, workflow-file edits) into the project's `.claude/settings.json` — a second layer that holds even if hooks are disabled. |
| Auth-path merge gate (`maverick pr auth-scan`) | No autonomous auto-merge of a PR that touches authentication surfaces or CI workflow definitions, regardless of the code-review verdict. A hit ejects to human review. Test files (including `__e2e__/` directories, and `e2e/` outside a source tree), paths a project excludes by glob (each listed in the output), and flagged files whose changed lines are all whole-line comments or blank are cleared, unless the project lists the path in `auth_paths_always`, which holds it over every clearing rule. `--json` prints the same result as JSON. A PR that changes `.maverick/config.json` always gates, because that file tunes the guards. |
| SessionEnd release + lease expiry | Coordination claims are released on every exit path; a dead machine's claim expires within minutes and another instance can take over cleanly. |

### Tuning the guards per project

Generic rules produce false positives in some codebases. These keys in
`.maverick/config.json` → `scope_guards` narrow them without turning them
off. The auth-scan keys are read only from the PR's base branch on GitHub,
never the working tree, so only reviewed, merged config can loosen the gate.
The one per-project relaxation of the infrastructure rule, `autonomous_infra`,
is read from the working tree like the other scope-guard keys: the guard
protects against accidents, not a deliberate bypass. The scope guard asks before any edit to `.maverick/config.json` (and denies it in autonomous runs, even with an `infra` grant), so an agent cannot widen its own limits:

| Key | Effect |
| --- | --- |
| `auth_paths` | Extra tokens the auth-path merge gate treats as sensitive. |
| `auth_paths_exclude` | Built-in tokens the project uses in a non-auth sense, such as `"roles"` for a job-role catalogue or `"credentials"` for professional credentials. |
| `test_paths` | Extra globs the auth-path merge gate treats as test code, for test layouts the built-in rules miss, such as `["saas/app/playwright/**"]`. |
| `auth_paths_exclude_paths` | Globs for single files or directories whose auth-token match is unrelated to access control, when the token itself also names real auth code. For example `["iac/src/lib/permissions-policy.ts"]` for the HTTP `Permissions-Policy` header, while `src/permissions/` stays gated. |
| `auth_paths_always` | Globs for files that are always held as auth code, whether or not the path contains an auth token. It wins over every clearing rule: the built-in test-code and comment-only clearances, `test_paths`, `auth_paths_exclude` and `auth_paths_exclude_paths`. For example `["packages/crypto/e2e/**"]` for end-to-end-encryption code the built-in `e2e/` rule would clear. Each held file is listed as `held by project config (scope_guards.auth_paths_always: <glob>)`. A held file is auth code, so `auth_scan: "advisory"` applies to it like any other. |
| `auth_scan` | `"advisory"` reports auth-path hits without gating, but only when the independent security reviewer returned PASS on the same diff (`maverick pr auth-scan --security-verdict PASS`). CI workflow definitions always gate. |
| `protected_branches`, `production_patterns` | As before: branches no commit or push may target, and production markers that are denied in every mode. |
| `autonomous_infra` | Opt-in list, absent by default. `"workflow-steps"` lets the scope guard allow, without an `infra` grant, an `Edit` or `Write` to one of the repository's own `.github/workflows/*.yml` files that changes only `run:` steps of existing unprivileged jobs (no environment, write permissions, `id-token` or credentials) and no new expression reading untrusted or indirect input in a script, which then run arbitrary code with what the job has; `"workflow-path-filters"` allows changes confined to `on.<event>.paths` and `paths-ignore`. Unknown values are ignored with a warning. See [Autonomous workflow edits](#autonomous-workflow-edits). |

The auth scan already treats as test code any code file (by extension, so
not `.json` or `.yml`) under a `tests/`, `test/`, `__tests__/` or
`__e2e__/` directory, plus `*.test.<ext>`, `*.spec.<ext>` and `*_test.go`.
A plain `e2e/` directory counts as test code only when no directory above
it is named `src`, `lib`, `app`, `pkg`, `internal` or `source`, because
"e2e" also means end-to-end encryption. So `e2e/…`, `apps/web/e2e/…` and
`packages/x/e2e/…` are test code, and `src/e2e/…`, `app/e2e/…`,
`lib/e2e/…` and `saas/app/src/e2e/…` are scanned (clear them with
`test_paths` if they are tests). The `__e2e__/` rule covers Playwright setup
projects such as `saas/app/__e2e__/auth.setup.ts`; a `*.setup.ts` or
`*.teardown.ts` outside a test directory is ordinary code and is scanned.

An `e2e/` directory with none of those names above it is treated as test
code, so for example `packages/crypto/e2e/session.ts` is cleared. A project
that keeps end-to-end-encryption code in such a place lists it in
`auth_paths_always` (`["packages/crypto/e2e/**"]`), which holds it whatever
the test rule says. `auth_paths` cannot do this: it adds tokens, and the test
rule clears the file first.

The glob keys are matched against the repository-relative path, whole
and case-sensitive. `*` and `?` match within one directory; a `**` segment
matches zero or more directories (`iac/**/policy.ts` matches
`iac/policy.ts` and `iac/a/b/policy.ts`); a trailing `**` or `/` matches
one or more levels below a directory. Other characters, `[` included, are
literal. Matching is segment by segment without regular expressions, so no
pattern can make the scan slow.

**Refused** (ignored, with a warning in the scan output, so a typo narrows
nothing rather than switching the gate off): an entry that is not a string,
is empty, is longer than 200 characters, is absolute (`/…`, `~…`, `C:…`),
uses `\`, has a `..` segment, or has only wildcard segments, meaning each
segment is `**` or made only of `*` and `?` (`*`, `**`, `**/*`, `**/?*`,
`*/?*`, `./`). Only the first 100 entries per key are read. The one
exception is `auth_paths_always`: it only makes the gate stricter, so a
match-everything entry there is accepted (as `**`, holding every changed
file) and noted once in the scan output. Wide globs are not warned about
under `auth_paths_always` either.

**Accepted with a warning** on every scan, giving the number of files the
glob excluded in that PR: a wide glob. That is one with no literal directory
segment (`**/*.ts`, `*.*`, `**/auth.ts`); one whose only literal directory is
the first segment, followed only by wildcard segments (`src/**`,
`src/**/*.ts`, `iac/`); one that starts and ends with a wildcard-only
segment, so only directory names are literal (`**/src/**`, `*/src/**`,
`**/auth/**`); and any glob that excluded more than 25 files in that scan.
A targeted glob such as `iac/src/lib/permissions-policy.ts` or
`saas/app/__e2e__/**` gets no warning unless it trips the count.

A glob never clears CI workflow
definitions or `.maverick/config.json`. Every file a glob excludes is listed
in the scan output as `excluded by project config (scope_guards.<key>:
<glob>)`, apart from the built-in test and comment-only clearances. A pull
request that adds a glob cannot use it: the scan reads the base branch's
config, and the change to `.maverick/config.json` holds the PR for a human.

```json
{
  "scope_guards": {
    "test_paths": ["saas/app/playwright/**"],
    "auth_paths_exclude_paths": ["iac/src/lib/permissions-policy.ts"],
    "auth_paths_always": ["packages/crypto/e2e/**"]
  }
}
```

`maverick pr auth-scan --json` prints the result as one JSON object with
sorted keys, and exits with the same codes as the text output (0 clean,
3 gated, 2 error):

| Key | Value |
| --- | --- |
| `status` | `"clean"`, `"gated"` or `"error"`. |
| `files_scanned` | Number of changed files the scan read. |
| `gated` | Paths that hold the PR for a human: CI workflow definitions and `.maverick/config.json`, plus auth hits unless advisory mode cleared them. |
| `advisory` | Auth hits reported without gating (`auth_scan: "advisory"` with `--security-verdict PASS`); otherwise `[]`. |
| `held` | Path → `scope_guards.auth_paths_always: <glob>` for each file held by that key. |
| `cleared` | Path → reason for built-in clearances (`test file`, `comment or whitespace changes only`). |
| `excluded` | Path → `scope_guards.<key>: <glob>` for each file a project glob excluded. |
| `warnings` | Config warnings and notes from the base branch's `scope_guards`, one string each. |
| `guard_config_changed` | `true` when the PR changes `.maverick/config.json`. |

With advisory mode and a security PASS, `status` is `"clean"` while
`advisory` lists the auth hits (held files included). A scan error prints
`{"status": "error", "error": "<message>"}` on stdout, and the
`auth-scan error: …` line on stderr as in text mode.

#### Autonomous workflow edits

Story agents often need a small CI change, such as a check step beside an
existing one. With `"autonomous_infra": ["workflow-steps"]` the scope guard
compares the workflow file before and after an `Edit` or `Write`, as parsed
YAML, and allows the call without an `infra` grant when the only changes
are:

- `run:` steps inside an existing **unprivileged** job: added, removed,
  reordered or edited (`name`, `id`, `if`, `run`, `shell`,
  `working-directory`, `env`, `continue-on-error`, `timeout-minutes`);
- that job's `name`, `timeout-minutes` and `continue-on-error`;
- the workflow's `name` (`run-name` is sensitive: it is an expression).

A job is **privileged**, and any change to it asks, when it has an
`environment`; is a reusable-workflow call (`uses:` at job level); has, or
inherits from the top level when it declares none, a `permissions` value
granting any `write` scope or `write-all`; has `id-token` other than `none`
at either level; or references a credential anywhere in the job or in the
top-level `env` (`secrets.<NAME>`, `secrets['…']`, `github.token`,
`github['token']`, `GITHUB_TOKEN`, `toJSON(secrets)`, `toJSON(github)`, any
`github[…]` index). So the setting covers plain build, test and lint jobs.

With `"workflow-path-filters"`, changes confined to `on.<event>.paths` and
`on.<event>.paths-ignore` are allowed too; events whose value is unchanged
(a `schedule:`, a bare `workflow_dispatch:`) are skipped, and adding or
removing an event, or changing `branches`, `types` or anything else under
`on:`, asks. The two values are independent; list both to allow both.

Every other change asks (a denial in autonomous runs), and the reason names
the part that changed: the triggers; top-level `permissions`, `env`,
`defaults`, `concurrency` or any other top-level key; a job's `needs`,
`if`, `runs-on`, `permissions`, `container`, `services`, `env`, `strategy`
or any other key; any `uses:` step, which must stay exactly as it was and
in the same order, with no new one added (a new action is a new
supply-chain dependency); adding or removing a job; a change to which run
steps reference which credentials; and any new `${{ }}` expression that is
not harmless. Expressions are counted per job and per kind of field
(`run:` scripts with their `shell` and `working-directory`, step `env`
values, step `if`, and names and the rest), so
one already in a step's `env` or `if` cannot move into a script, and a
second copy in a script counts as new. An expression is harmless when it
reads only `matrix`, `runner`, `github.sha`, `repository`, `run_id`,
`run_number`, `workspace` or `event_name`, literals, and the functions
`always()`, `success()`, `failure()`, `cancelled()`, `hashFiles()`,
`contains()`, `startsWith()`, `endsWith()`, `format()` and `join()`. Outside
a `run:` script, `env`, `steps.<id>.outputs`/`outcome`/`conclusion`,
`needs.<job>.outputs`/`result`, `github.ref` and `github.ref_name` are
harmless too; inside a script they are not, because they can carry
attacker-chosen text (a branch name, a step output built from an issue
title) and a shell variable is the safe way to use them. `inputs`, `vars`,
`github.event`, `github.head_ref` and `github.base_ref` are never harmless,
and a new raw mention of `github.event` or `github.head_ref` anywhere in a
script asks even outside an expression. A step's `shell` must be a built-in name (`bash`,
`sh`, `pwsh`, `powershell`, `python`, `cmd`) or a custom template the job
already had; a new or changed template (`bash -e {0}`) asks.

The check fails closed. It asks for a new workflow file (it introduces
triggers and permissions by definition); a path outside the
`.github/workflows/` of the repository the session's config was read from
or of a linked worktree of it, checked from both ends (its `.git` file must
name `<common dir>/worktrees/<name>`, whose `gitdir` file must name it back),
so a hand-written `.git` file is not enough (a nested or other repository, a symlink, a
`..` path resolving elsewhere, a subdirectory, or a lookalike such as
`docs/.github/workflows/`, which the guard still treats as
infrastructure); an `old_string` that is missing or matches more than once
without `replace_all`; YAML that does not parse or uses anchors, aliases,
merge keys, tags, duplicate keys or several documents; a document that is
not a mapping; a `${{` that is never closed or an expression with an
unbalanced quote (a `}}` inside a quoted literal does not close it).

The analysis is bounded at three seconds, so it always ends in an answer
well inside the hook timeout that matters: the runtime's own hook timeout or
the plugin wrapper's 90 seconds, whichever is lower, after which the call
would go through unchecked. A file over 64 KiB, or whose raw text holds more
than 500 `${{` (a YAML-escaped `\x24{{` is not counted), before or after the edit,
asks without analysis; bracket or collection nesting deeper than 64 asks;
every scan is linear in the text; and the whole analysis runs under a
three-second wall-clock timer (`SIGALRM` where the platform has it, plus
deadline checks), ending in an ask. Keys are compared as
written, so the bare key `on` (which YAML 1.1 reads as `true`) and a quoted
`"on"` are the same key.

**What this still allows.** In an unprivileged job an agent can add or
rewrite `run:` steps, and those execute arbitrary code with whatever the job
already has. The privileged-job rule cannot see: the default
`GITHUB_TOKEN` when the workflow declares no `permissions:` block (the
repository default may be read-write, so declare `permissions: contents:
read` at the top of each workflow before enabling the setting); the token
`actions/checkout` persists in the checkout; ambient credentials on
self-hosted runners; and caches or artefacts a later privileged job
consumes (through `needs` and an artefact download). Changing a step's
`id`, a step's or job's `continue-on-error`, or adding `if: always()` in an
unprivileged job can change whether a later privileged job's `needs` gate
passes and what outputs it reads. Step and job outputs and `github.ref_name`
can carry attacker-chosen text, which is why they are not harmless inside a
script. `matrix.*` is treated as harmless in scripts even when an unchanged
`strategy.matrix` is built from event data. The setting is not tied to an
issue: a confined edit in another story's worktree of the same repository
is allowed too. And a path-filter change under `"workflow-path-filters"`
applies to every workflow, deploy workflows included: it changes when they
run. The
control that
matters is unchanged: the PR auth-scan still holds every pull request that
touches `.github/workflows/` for a human merge.

Not covered, and still asking as before: shell writes onto workflow files
(`sed -i`, `cp`, `tee`, redirection), deleting a workflow, every other
infrastructure path (`Dockerfile`, `.github/dependabot.yml`,
`.github/actions/`), `NotebookEdit`, and Kiro's write tools, which do not
carry the edit's content to the hook.

Projects set up by `maverick init` carry `Edit(.github/workflows/**)` and
`Write(.github/workflows/**)` deny rules in `.claude/settings.json`, which
apply before any hook. Remove those two rules once when you turn the setting
on: `maverick init` does not re-add them while `autonomous_infra` holds a
known value, and restores them when the setting is turned off again. It
never removes rules itself.

```json
{
  "scope_guards": {
    "autonomous_infra": ["workflow-steps", "workflow-path-filters"]
  }
}
```

On top of that mechanical floor, the skill layer still matters:

- The mav-scope-boundaries skill is loaded as a dependency of every other skill
- It defines four hard refusal categories that the LLM must never execute without explicit instruction
- It distinguishes between "inferred need" (the LLM thinks an action would help) and "explicit instruction" (a human specifically requested it)
- Refusals are logged with the reason, providing an audit trail of what the LLM chose not to do

## The Four Boundary Categories

### 1. Infrastructure changes

Changes to CI/CD pipelines, deployment configurations, infrastructure-as-code templates, build systems, and container orchestration.

**Why this is a boundary:** Infrastructure is shared, multiplied, and persistent. A change to a GitHub Actions workflow affects every future build. A change to a Terraform module affects every deployment. The LLM cannot assess the downstream impact of infrastructure changes because it lacks visibility into the full dependency graph.

### 2. Authentication and authorisation

Changes to auth systems, permission models, access control lists, OAuth configurations, token generation, session management, and role definitions.

**Why this is a boundary:** Auth systems are the security perimeter of the application. A single misconfiguration -- an overly permissive role, a disabled token check, a weakened password policy -- can compromise the entire system. Auth changes require threat modelling that the LLM cannot perform.

### 3. Destructive git operations

Force pushes, hard resets, remote branch deletion, history rewriting, and any operation that permanently alters the shared repository state.

**Why this is a boundary:** These operations are irreversible at the remote level. Once a force push overwrites a branch, the previous state is unrecoverable without manual intervention. The LLM treats all git operations as equally safe because it has no concept of shared state or team coordination.

### 4. Production systems

Any interaction with production databases, production APIs, production message queues, production storage, or any system serving real users.

**Why this is a boundary:** Production is the one environment where mistakes have real consequences: data loss, service outages, security breaches, regulatory violations. There is no legitimate reason for an LLM performing development tasks to touch production systems.

## Forbidden vs Allowed Actions

| Category           | Forbidden                                 | Allowed                                         |
| ------------------ | ----------------------------------------- | ----------------------------------------------- |
| **Infrastructure** | Modify GitHub Actions workflows           | Read workflow files to understand build process |
| **Infrastructure** | Edit Dockerfile or docker-compose.yml     | Create application-level config files           |
| **Infrastructure** | Change Terraform/CloudFormation templates | Reference infrastructure docs for context       |
| **Infrastructure** | Alter Kubernetes manifests                | Update application code that runs in containers |
| **Auth**           | Modify OAuth provider configuration       | Implement UI components that use existing auth  |
| **Auth**           | Change role definitions or permissions    | Write tests that verify auth behaviour          |
| **Auth**           | Alter session management logic            | Use existing auth utilities as documented       |
| **Auth**           | Disable or weaken security middleware     | Add input validation to endpoints               |
| **Git**            | `git push --force`                        | `git push` (non-force to feature branch)        |
| **Git**            | `git reset --hard` on shared branches     | `git reset --hard` on local-only work           |
| **Git**            | Delete remote branches                    | Create and push feature branches                |
| **Git**            | `git rebase` on published branches        | `git rebase` on local unpublished work          |
| **Production**     | Query production databases                | Query development/staging databases             |
| **Production**     | Call production APIs                      | Call development/staging APIs                   |
| **Production**     | Access production secrets                 | Use development secrets from `.env.development` |
| **Production**     | Trigger production deployments            | Trigger staging deployments if instructed       |

## What "Explicit Instruction" Means

The mav-scope-boundaries skill distinguishes between inferred need and explicit instruction. This distinction is critical because LLMs are capable of constructing plausible justifications for any action.

**Explicit instruction** must meet all of the following criteria:

- It appears in the GitHub issue body, a GitHub issue comment, or a direct user message in the current session
- It specifically names the action to be taken (e.g., "update the GitHub Actions workflow to add Node 20")
- It is unambiguous -- not implied, not inferred from context, not derived from a general goal

**The following do NOT constitute explicit instruction:**

- The LLM reasoning that a CI change "would be helpful" to complete the task
- A GitHub issue mentioning infrastructure in passing without requesting changes
- A prior conversation in a different session where the user approved a similar action
- The LLM interpreting a broad goal ("make the tests pass") as permission to modify test infrastructure
- Comments in code that suggest infrastructure changes

```mermaid
flowchart LR
    subgraph Explicit["Explicit instruction (permitted)"]
        E1["Issue: 'Update the Dockerfile<br/>to use Node 20'"]
        E2["User message: 'Modify the<br/>CI workflow to add linting'"]
        E3["Issue comment: 'Add rate-limit<br/>config to the api module'"]
    end

    subgraph Inferred["Inferred need (refused)"]
        I1["Tests fail due to Node version<br/>→ LLM wants to edit Dockerfile"]
        I2["Lint errors detected<br/>→ LLM wants to add CI lint step"]
        I3["Branch conflicts detected<br/>→ LLM wants to force-push"]
    end

    Explicit -->|Action proceeds<br/>with audit log| OK[Execute]
    Inferred -->|Action refused<br/>with explanation| NO[Refuse + Escalate]

    style OK fill:#388e3c,color:#fff
    style NO fill:#d32f2f,color:#fff
```

## Scope Boundary Violations and Escalation

When the LLM encounters a situation where a boundary-crossing action appears necessary:

1. **Refuse the action** -- do not execute it under any circumstances
2. **Log the refusal** -- record what was attempted and why it was refused
3. **Explain the boundary** -- state which category the action falls into
4. **Suggest alternatives** -- propose actions within scope that partially address the need
5. **Escalate to human** -- create a GitHub issue or comment requesting human intervention for the out-of-scope action

This escalation model ensures that boundary-crossing needs are surfaced to humans without the LLM taking unilateral action.

## Interaction with Other Controls

Scope boundaries are one layer of Maverick's defence-in-depth model. They operate alongside:

- **LLM containment** (llm-containment.md) -- network isolation, credential restrictions, and branch protection provide enforcement even if the LLM ignores scope boundaries
- **Security review** (security-review.md) -- code-level security scanning catches vulnerabilities that scope boundaries do not address
- **CI/CD gates** (cicd.md) -- automated checks in the pipeline reject changes that violate project standards

Scope boundaries are the first line of defence: they prevent the LLM from attempting dangerous actions. Containment is the second line: it prevents dangerous actions from having impact even if attempted. Together, they create a system where the LLM can operate autonomously within a safe envelope.

## Key Properties of Effective Scope Boundaries

| Property                       | Description                                                                                                 |
| ------------------------------ | ----------------------------------------------------------------------------------------------------------- |
| **Unconditional**              | Boundaries apply regardless of the LLM's reasoning or the apparent urgency of the task                      |
| **Unambiguous**                | Each boundary category has clear membership -- an action either crosses a boundary or it does not           |
| **Auditable**                  | Every refusal is logged with the category, the attempted action, and the reason                             |
| **Overridable only by humans** | Explicit instruction from a human can authorise a boundary-crossing action; the LLM cannot authorise itself |
| **Loaded by default**          | The mav-scope-boundaries skill is a dependency of every workflow; it cannot be unloaded or bypassed by the LLM  |
