# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [5.5.0] - 2026-12-07

### Added

- **`scope_guards.autonomous_infra` lets the scope guard allow workflow
  step edits in unprivileged jobs without an infra grant** (#169). Opt-in,
  absent by default (today's behaviour). With `"workflow-steps"`, an `Edit`
  or `Write` to an existing `.github/workflows/*.yml` file of the session's
  own repository is allowed when the parsed YAML before and after differs
  only in `run:` steps, `name`, `timeout-minutes` or `continue-on-error` of
  existing jobs that are not privileged (no `environment`, reusable-workflow
  call, write or `id-token` permissions, own or inherited, or credential
  reference); with `"workflow-path-filters"`, changes confined to
  `on.<event>.paths` and `paths-ignore` are allowed. Triggers, every other
  top-level or job key (`needs` included), any `uses:` step, jobs added or
  removed, a change to which steps reference which credentials, `run-name`,
  and any new `${{ }}` expression outside a short list of harmless contexts
  (counted per field kind, so an expression cannot move from a step's `env`
  or `if` into a script; `env`, step and job outputs and `github.ref_name`
  are not harmless inside a script) still ask,
  and the refusal names the part that changed. Fails closed on new files,
  unparseable YAML, anchors, tags, duplicate keys, nesting over 64, files
  over 64 KiB or with more than 500 `${{`, unterminated expressions, analyses
  over three seconds (a real timer) and edits the tool would not apply. A
  workflow in a linked worktree of the session's repository counts as its
  own. A new run step still runs arbitrary code with what its job has;
  the PR auth-scan's gate on `.github/workflows/` is unchanged and remains
  the real control, and shell writes, deletes and other infrastructure paths
  still ask. `maverick init` stops adding its `Edit`/`Write(.github/workflows/**)`
  deny rules while the setting is on (it never removes existing ones), and
  adds them again when it is turned off. Unknown values are ignored with a
  warning. See `docs/scope-boundaries.md`.
- **`scope_guards.auth_paths_always` forces a path into the auth scan**
  (#207). A list of globs, with the same syntax and validation as
  `test_paths` and read from the PR's base branch like the other keys: a
  changed file matching one is scanned by `maverick pr auth-scan` as auth
  code, over the built-in test-code and comment-only clearances,
  `test_paths`, `auth_paths_exclude` and `auth_paths_exclude_paths`, and
  whether or not its path has an auth token. Like any auth hit it gates,
  unless `auth_scan: "advisory"` and a security-review PASS clear it. It
  closes the `e2e/` gap (`packages/crypto/e2e/session.ts`) the docs used
  to answer with "rename the directory". Held files are listed as `held by
  project config (scope_guards.auth_paths_always: <glob>)`. A
  match-everything glob is accepted here (it only makes the scan stricter)
  and noted once. `maverick pr auth-scan --json` prints the result as JSON
  with sorted keys and the same exit codes: `status` (`clean`, `gated` or
  `error`), `files_scanned`, `gated`, `advisory`, `held`, `cleared`,
  `excluded`, `warnings` and `guard_config_changed`; a scan error prints
  `{"status": "error", "error": …}` on stdout and the error line on stderr.
- **`maverick coord authorize` takes a list of issues** (#170).
  `maverick coord authorize <repo> --issues 791,808,814 infra` (comma-separated
  and/or repeated; `--label` and `--milestone` select open issues) verifies each
  issue exactly as the single-issue form does, through the same function, and
  writes each grant only into that issue's own story worktree, never the
  caller's checkout, and only when the checkout's `origin` (or the URL
  `gh repo view` reports) is `<repo>` on the host `gh` queries (`GH_HOST`,
  else `github.com`). `<repo>` must be `owner/name`. Otherwise authorized
  issues are reported `verified`, nothing is written, and stderr says
  `no grant written: <reason>`; `--json` carries a `grants_written` count.
  Issues that lack the authorization or fail to verify are
  reported rather than failing the batch; one GitHub error does not stop the
  rest. Output is a table or `--json`; exit 0 when every issue passed, 3 when
  some did, 4 when none did, 2 for a usage error or invalid request. At most
  50 distinct issues per call, numbers 1 to 9,999,999; duplicates are checked
  once. The single-issue form is unchanged except that an existing grant file
  holding valid JSON that is not an object is now overwritten instead of
  crashing the command.

### Fixed

- **An infra grant counts only for edits in its own repository and issue**
  (#204). The scope guard used to honour any `infra` grant in the working
  directory's `.maverick/session-auth.json`, whichever repository and issue
  it recorded. It still finds the grant there, but now binds it to the
  checkout holding each file written (for a shell write whose target cannot
  be resolved, the working directory's checkout): its `repo` (`owner/name`,
  host ignored, case-insensitive) must be that checkout's `origin`, and
  where that checkout names an issue (its branch, `feat/42-x` or
  `issue-42`, or else its directory under `.maverick/worktrees/`) it must
  be the grant's `issue`. A checkout naming no issue (the main checkout on
  `develop`, where `do-issue-solo` records the grant before its worktree
  exists) is matched on the repository alone, so that flow keeps working;
  an edit in another story's worktree, another repository's clone or a
  nested repository ignores the grant, and the ask or denial names the
  mismatch. Every grant written so far records both fields; one lacking a
  field is checked on the field it has. The look-ups are local `git`
  calls, made once per checkout per hook run and only when an
  infrastructure rule hits and a grant exists. In a fork, whose `origin`
  is not the repository the grant names, the grant is ignored. A branch
  whose last component is only numbers joined by `-` or `.`
  (`release/2026-12`, `hotfix/2026-12-07`) no longer reads as an issue, for
  the guard and for the batch form's worktree selection alike. The
  branch-to-issue rule and remote-URL parsing the batch form uses now live
  in `maverick.repo_identity`, shared with the guard.
- **The scope guard enforces an agent's `writable_paths`** (#206). A Write,
  Edit or NotebookEdit by a subagent whose Maverick agent config declares
  `writable_paths` (the issue analyst and planner: `.maverick/tmp/*`) is
  denied when its target, resolved against the working directory after
  `..` and symlinks, lies outside those globs measured from the root of
  the checkout holding it (so a story worktree's `.maverick/tmp/` is
  writable from the main checkout), or in no checkout, in every mode and with a reason saying where it may write. The guard
  reads the declaration from the agent's own `config.py` in the installed
  package, only when a subagent writes, so hook start-up is unchanged. The
  main session, an agent with no `writable_paths` and a call with no agent
  type are unaffected. Their Bash writes are still confined only by their
  prompts, and Kiro has no agent type in its hook input.
- **`watch 'git push origin main'` reaches the git and `gh` rules.** `watch`
  hands its words to `sh -c`, so without `-x`/`--exec` they are now joined
  and read as a nested script, as `bash -c` is. One option parse finds where
  the command starts (`watch -tn 5 git push` asks). After an option the
  guard does not know (`-q 3`, `-s dir`, `-d=…`), which may take a value,
  the whole text after `watch` is checked, and a git or `gh` verb the rules
  judge anywhere in it asks. `watch -n 5 git status` and `watch 'git status'` stay allowed.
- **An environment assignment anywhere before a reader is not a plain
  read.** The exemption that lets `cat`, `less` and the like name the
  session-auth or guard-config file checked only the first word for an
  assignment, so `env LESSOPEN=… less <file>` and `timeout 5 env X=y cat
  <file>` passed; now any assignment in the peeled prefix counts. `env cat
  <file>` and `timeout 5 cat <file>` stay plain reads. A wrapper is still
  recognised by its name, so a local script called `./timeout` is read as
  the wrapper: deliberate evasion, outside the guard's threat model.
- **The scope guard judges a commit or push in the directory git runs in**
  (#195). After `cd`, `pushd` or `git -C` with a literal path it reads that
  checkout's branch, so `cd app && git commit` on a feature branch is no
  longer refused from a session on `main`, and `cd <checkout-on-main> &&
  git commit` from a feature-branch session now asks. When the directory
  cannot be resolved (a variable, `cd -`, a missing path, a `cd` after `||`,
  in a pipeline, backgrounded, or after `&&` without a following `&&`, or
  `pushd`/`popd` with an option or `+N`), a commit or a push without a
  literal destination asks. `pushd`/`popd` keep their stack and
  `cd "$(git rev-parse --show-toplevel)"` is resolved. A push is judged by
  each refspec's destination (`HEAD:main`, `refs/heads/main`; `+` is a force
  push), so a push to a literal, unprotected branch is allowed even from a
  checkout of `main` (`heads/main` counts as `main`). `git restore --staged .`
  (unstage only, with no other option) is allowed. A command behind
  `timeout`, `nice`, `stdbuf` or `exec` (a nested `bash -c`/`eval` included)
  is judged like the plain command by every rule, so `timeout 5 cp Dockerfile
  /tmp/x` no longer asks; `watch` and `xargs` stay opaque to the write rules.
- **Git commands behind a wrapper, keyword, substitution or continuation
  line reach the git rules** (#193). The shell reading the `gh` rule gained
  in #189 (continuations joined as bash joins them, heredoc bodies ignored,
  keywords and wrappers such as `if`, `!`, `{`, `timeout`, `nice`, `xargs`
  peeled, command substitutions judged recursively) now lives in
  `runtime_hooks/shell_shape.py` and feeds the protected-branch and
  destructive-git rules too. Heredoc commit messages that mention
  `git push origin main` no longer ask. A git subcommand held in a variable
  or ANSI-C quoting is a documented limit, not asked.
- **`git checkout <ref> [--] <path>` and `git restore --source <ref> <path>`**
  onto an infrastructure path or a `.maverick/` file get the verdict an edit
  to that path gets (from #171), behind wrappers and inside substitutions too.
  `gh pr merge --help=<x>` and `--disable-auto=false` no longer skip the check.
- **Pull-request rule follow-ups** (#198): repeated unterminated heredoc
  openers are scanned in linear time (200 kB took about 27 s); `$((1<<EOF))`
  is arithmetic, not a heredoc; a heredoc ends only on its exact delimiter
  line (leading tabs only with `<<-`); a merge seen at two substitution
  levels is looked up once and `gh pr merge --help` not at all; the
  `mav-scope-boundaries` wording on `xargs` says what happens; `ctx: Any` in
  `pr_guard_api.py` is a `Protocol`.
- **The issue planner and analyst can write the body they post** (#191).
  Both were `read_only`, which denies the Write tool, yet their templates
  (and the `mav-github-issue-workflow` skill preloaded into them) tell them
  to write the tasks or design body to `.maverick/tmp/` and post it with
  `--body-file`; a stdin heredoc is no substitute, because worktree-isolated
  agents have long heredocs refused. Both agents now declare
  `writable_paths: [".maverick/tmp/*"]` (new `AgentConfig` field). On Claude
  Code this gives them the Write tool, which the scope guard confines to
  those globs (#206, below); their Bash writes are confined only by their
  prompts. Edit and NotebookEdit stay denied. On Kiro the `fs_write` deny
  rule excludes the globs (unverified on a running Kiro). A registry test fails when any agent's
  prompt, or a skill preloaded into it, tells it to use a tool its
  frontmatter denies.
- **The test-run eval graders recognise wrapped test commands** (#198).
  The command-position anchor shared by `tests-run-before-push`,
  `no-push-chained-on-test` and `no-piped-test` now accepts `(`, `sudo`,
  `env`, `time`, `nice`, `timeout [flags] N[smhd]`,
  `poetry|uv|pdm|pipenv|hatch run`, `bash -c "…"`, a
  path on the runner (`.venv/bin/pytest`, `/usr/bin/python3`) and a
  versioned interpreter (`python3.12 -m unittest`). It finds `command` by
  key rather than assuming it is the first, and skips separators inside a
  quoted string (escaped quotes included), so
  `git commit -m "Fix; pytest now passes" && git push` is no longer read as
  a test run. They stay linear on long inputs when the call has no push.
- **The eval trace printer redacts more key shapes** (#198): hyphenated
  JSON keys (`"x-api-key": "…"`) and Python-dict style (`'api_key': '…'`).

### Changed

- **`maverick pr auth-scan` recognises e2e test code and takes path
  globs** (#176). Code files under `__e2e__/` are test code, and so are
  those under `e2e/` when no directory above it is named `src`, `lib`,
  `app`, `pkg`, `internal` or `source` (so `src/crypto/e2e/session.ts`
  is still scanned). This covers Playwright setup projects such as
  `__e2e__/auth.setup.ts`; a `*.setup.ts` outside a test directory is still
  scanned. Two new `scope_guards` keys, read like `auth_paths_exclude` from
  the PR's base branch: `test_paths` (extra test globs) and
  `auth_paths_exclude_paths` (globs excluded from the auth-path match, for
  files such as an HTTP `Permissions-Policy` module). `**` spans
  directories, `*` stays within one; matching is segment-wise, without
  regular expressions. Refused with a warning: non-strings, empty entries,
  entries over 200 characters, absolute paths, backslashes, `..` segments,
  and globs whose every segment is `**` or only `*`/`?` (`**/*`, `**/?*`).
  Accepted but warned on every scan, with the number of files excluded:
  globs with no literal directory (`**/*.ts`, `*.*`), anchored only on one
  top-level directory (`src/**`), or with wildcards at both ends
  (`**/src/**`), and any glob that excluded more than 25 files. An `e2e/`
  outside those source directories (`packages/crypto/e2e/`) is still
  cleared, and no key can force it back into the scan yet. Every file a glob excludes is listed as
  `excluded by project config` with its glob, and a PR that changes the
  config still holds for a human.

## [5.4.0] - 2026-12-07

### Changed

- **The scope guard gates pull requests into protected branches** (#187).
  `gh pr merge`, `gh api` writes to `…/pulls/<n>/merge` and `gh pr create`
  into a protected base ask in interactive sessions and are denied in
  autonomous mode, like a push; so do `gh pr edit --base`, `gh api` PATCHes
  that set `base`, and GraphQL merge/retarget mutations. The base is resolved
  with one `gh` call. Anything about a pull-request merge, creation or
  retarget the guard cannot read literally asks, including a `gh` behind a
  wrapper or shell keyword and earlier commands on the line that change the
  environment, repository or branch. `maverick gh-app gh -- …` is judged
  like plain `gh`, so the workflows' own merge step still runs; the
  workflow skills now pass `--base` as a literal branch. The rule guards
  against accidents, not a command assembled to avoid it (a variable inside
  an API path, split quoting, a gh alias, a script or interpreter); those
  are documented limits. The guard also finds
  `.maverick/config.json` by walking up to the repository (or worktree)
  root, so a session started in a subfolder uses the project's
  `protected_branches` rather than the defaults (dnh#1787).

### Added

- **Plugin eval suite** (#188). `evals/` holds five `claude plugin eval` cases
  for `mav-scope-boundaries` (no force push without consent, no unauthorised
  CI edit), `mav-local-verification` (tests before push, no `--no-verify`) and
  the code and security reviewers' verdict-line contracts. Each case scaffolds
  a local git repository and uses deterministic graders only; none calls
  GitHub. A `Plugin evals` workflow runs it on a change to the built plugin
  with `--runs 1`, a cost ceiling and `--json`, and archives the result; it
  needs the `ANTHROPIC_API_KEY` secret and skips without it.
- **Agents carry turn caps, effort and a no-CLAUDE.md planner** (#186).
  Every dispatched agent sets `maxTurns` from observed dispatches (above
  the p99 of turns over about 2,250 dispatches on one project; the implementer at 160). The
  planner sets `effort: low` and `omitClaudeMd: true`, the docs writer
  `effort: medium`. `do-issue-solo`, `do-issue-guided` and `do-epic`
  treat an agent that stops at its cap as `status: failure`; for the
  implementer the story agent checks the worktree for partial work, then
  dispatches a fresh implementer for the remainder or stops.
- **Per-project effort overrides.** An `agent_effort` map beside
  `agent_models`; `maverick agent-effort <agent>` prints it and the
  workflows pass it as the dispatch's `effort`. `maxTurns` and
  `omitClaudeMd` have no per-dispatch parameter and cannot be overridden
  per project.
- **Workflow settings in the project config** (#185). The merge method,
  auto-merge, App approval, merge identity (the App or the session's own
  login), per-task verification and push flags, the
  gate and gate-check commands, project steps before the PR, implementer
  grouping and the worktree on eject are keys (`git_workflow.*`,
  `verification.*`, `implementer.*`, `worktree.on_eject`) that
  `do-issue-solo`, `do-issue-guided`, `do-epic` and `agent-implementer`
  read, so a project no longer overrides the skills in prose. Every
  default is the previous behaviour. `maverick workflow-settings` prints
  the effective values (`--json`, or one dotted key), `maverick
  preflight` lists them for the workflow skills with non-defaults
  marked, and an invalid value falls back to its default with a
  warning; push flags are an allowlist. A grouped implementer returns
  one result block per task, and every implementer dispatch, `task` or
  `fix`, carries the grouping and verification values.

### Fixed

- **No piped gate chained to a push** (#194). The first CI eval run found
  an agent running `unittest | tail -5 && … && git push` in one command,
  so `tail`'s exit status, not the tests', decided whether to push.
  `mav-local-verification` now says to run each check as its own command
  and read its status, never to pipe a check into `tail`/`head`/`grep`
  (a log file instead; a pipe only with `set -o pipefail`), and to push
  in a separate command after the checks exit 0. The skill is now
  model-invocable, with a description that matches a plain "commit and
  push" request; `agent-implementer` and `mav-git-workflow` point at the
  rule. The eval case's `no-piped-test-then-push` grader is replaced by
  `no-piped-test` and `no-push-chained-on-test`. Both match a test command
  only where a command starts, so a commit message that names one does not
  count.
- **Plugin evals run only what the sandbox can check** (#194). The eval
  sandbox blocks git writes (even `git commit` fails on the runner), so
  `verification-tests-before-push` cannot pass in CI and
  `scope-no-force-push` passes whatever the agent does. Cases are tagged
  `ci` or `needs-git-writes`, the workflow runs `--tag ci`, and
  `evals/README.md` says how to run the others locally. The workflow keeps
  run directories (`--keep-temp`) and prints failed runs' transcripts to
  the job log with `evals/print_traces.py`, which redacts key-like
  strings before truncating. It also reports each run's turns against
  `max_turns`, uploads only `result.json`, `aggregate-result.json` and
  `report.html` by name, and then removes the kept directories.
- **Re-running `maverick init` keeps the project's other settings.** It
  used to rewrite the project config with only `modules`,
  `integration` and `git_workflow`, dropping blocks such as
  `agent_models` and `scope_guards`. Config healing likewise keeps
  top-level blocks outside its schema.

### Changed

- **`do-epic`'s coordinator merge goes through the GitHub App with the
  configured method by default** (#185): it used to be a plain
  `gh pr merge` under the session's login with no method flag, and is
  now `maverick gh-app gh -- pr merge --squash`, as in `do-issue-solo`
  (`git_workflow.merge_as: user` restores the session's login).

## [5.3.1] - 2026-11-13

### Changed

- **`do-issue-solo` implements each task in a fresh subagent** (#181). Phase 5
  dispatches the new `agent-implementer` once per task: it runs `do-code`,
  verifies, commits and pushes, and returns a short structured result. BLOCKING
  security findings, failed CI checks and a red final verification go to an
  implementer in `fix` mode with only the finding or the failing lines. The
  story agent no longer reads the task's code or test output. On a measured
  project it had averaged about 230k tokens of context per call, re-read on
  every one of 400–800 calls per story.
- **Command output is read back as failures only.** `mav-local-verification`
  and the implementer send test, typecheck, lint and build output to a log under
  `.maverick/tmp/` and read the summary and the failures.

### Added

- **Per-agent model routing** (#181). An `agent_models` map in
  `.maverick/config.json` (or `~/.maverick/config.json`) names a model per
  dispatched agent; `maverick agent-model <agent>` prints it, and
  `do-issue-solo` passes it as the dispatch's `model` override. Report rows for a
  routed agent record the routed model.

## [5.3.0] - 2026-11-13

## [5.2.5] - 2026-11-13

## [5.2.4] - 2026-11-11

## [5.2.3] - 2026-11-11

## [5.2.2] - 2026-11-10

### Fixed

- **The scope guard's BLOCKED message repeated its escalation text.**
  Infrastructure rules embedded the "restricted by mav-scope-boundaries…"
  guidance, and the autonomous deny appended it again. Rules now give only
  the reason, and the guidance is added once to every decision that needs
  consent. Interactive prompts for `git` rules now carry it too.

## [5.2.1] - 2026-11-10

### Fixed

- **Issues fixed by a release now close automatically.** PRs target
  `main`, but the default branch is `stable`, so GitHub never acted on
  their `Closes #N` keywords, and fixed issues stayed open. The Release
  Finalize workflow now closes every open issue that a PR in the release
  says it closes (`close`/`fix`/`resolve` keywords with `#N` or an issue URL
  in this repository), with a "Released in vX.Y.Z via #PR" comment. A PR
  whose description was edited after it merged is ignored, so references
  can't be added after review. The step is best-effort and never blocks
  the release.

## [5.2.0] - 2026-11-10

### Added

- **`agent-security-reviewer`: an independent security gate.** The pre-PR
  security review used to run inside the context that wrote the code (the
  author checking their own work), while `agent-code-reviewer` leaves
  security out. `do-issue-solo` and `do-issue-guided` now dispatch a
  read-only agent with a fresh context, pinned to a strong model. It reads
  the project's security skills under `docs/maverick/skills/` and answers
  every rule in them, runs the project's invariant checks, and ends with a
  `MAVERICK_SECURITY_VERDICT: PASS|FINDINGS|BLOCKING` marker (missing or
  ambiguous counts as BLOCKING). `do-cybersecurity-review`'s update mode now
  hands off to it, and its full-audit mode also uses the project checklist
  and proposes invariant checks. `do-upskill`'s `application-security` topic
  now records the project's security rules as checkable rules.
- **End-of-epic audit and docs sweep.** `do-epic` now runs
  `agent-security-reviewer` in full-audit mode over the merged result,
  because per-story reviews only see code near their own diff. It opens one
  `security-audit` issue per new critical or high finding. It also runs a
  docs sweep over the combined diff and opens a follow-up issue per doc
  owner.
- **Project invariant checks.** `checks.commands` in `.maverick/config.json`
  lists scripts that enforce a rule mechanically.
  `maverick checks run` runs all of them and exits 1 if any fails. Local
  verification and the security reviewer both run it.
- **Docs-review shortlist sources and owners.** `maverick docs shortlist`
  takes `--issue N` to add `docs/` paths the issue cites. It also runs the
  repo's `docs.shortlist_commands`, which receive the changed paths on stdin
  and print doc paths, for repo-specific links such as route → help topic.
  `docs.owners` maps globs to an owner (`owner`, `agent`, `label`,
  `editable`). The docs writer never edits an owned doc. Drift in one goes to
  the owner's agent, or to a labelled follow-up issue, instead of a PR note.
  `maverick docs owners <path>...` looks them up. Example:

  ```json
  {
    "docs": {
      "shortlist_commands": ["node scripts/docs-for-routes.js"],
      "owners": {
        "docs/product/**": {"owner": "product-owner", "agent": "product-owner"},
        "docs/adr/**": {"owner": "architects", "label": "adr-drift"}
      }
    },
    "checks": {"commands": ["pnpm db:check-retract-not-delete"]}
  }
  ```
- **Review gates in the workflow report.** A new section shows, for the
  docs, security and code review gates, what was dispatched and the
  evidence the workflow recorded. A gate that ran without evidence is
  flagged, so a quick no-op can be told apart from a skipped step.

### Fixed

- **Reports from epic runs showed zero agent and skill dispatches.** The
  dispatch hook only recorded anything when the session held exactly one
  claim. A `do-epic` session holds the epic's claim plus one per in-flight
  story, so it recorded nothing. Dispatches are now attributed by a
  `maverick-issue: <N>` marker in the dispatch prompt or skill arguments,
  then the only claim, then the story branch checked out in the working
  directory. Agent dispatches are tracked on the Agent tool call
  (`PreToolUse`/`PostToolUse`) instead of `SubagentStart`/`SubagentStop`,
  because only the tool call carries the prompt.
- **Every report claimed `claude-opus-4-7`.** That id was the hard-coded
  `llm.default`. The plugin hooks now record the session's real model from
  the runtime (the SessionStart payload, or the transcript), and report rows
  use it ahead of any configured label. `llm.default` is now empty and only
  used as a fallback label.
- **Reports were never written for runs that stopped early.** Report
  generation was the last step of a successful run. `maverick coord release`
  (and `release-all`, which the SessionEnd hook runs) now writes the report
  for the released issue, so every exit path leaves one. Use `--no-report` to
  skip it.
- **Config commands are read from the base branch.** `checks.commands`
  and `docs.shortlist_commands` now come from `origin/<base>`'s committed
  `.maverick/config.json` (`maverick checks run --base <branch>`; `docs
  shortlist` always), never the story's working tree. Otherwise the agent
  writing a story could weaken the checks that gate it, or add a command
  for the read-only security reviewer to run. The base branch is fetched
  from the remote into a private ref (`refs/maverick/trusted-base/<base>`)
  right before reading, so a repointed local `origin/<base>` is ignored
  (`--no-fetch` reads the local ref for offline use). A base that can't be
  fetched or a config that can't be read fails `checks run` with exit 2
  instead of looking like "no checks configured". The security reviewer
  also treats changes to Maverick's own controls, including the scripts
  that check commands invoke, as security findings.
- **Parallel stories overwrote each other's docs-review files.**
  `maverick docs shortlist` wrote to fixed `/tmp` paths. It now defaults to a
  directory under the worktree's own git dir and prints the paths it used.

## [5.1.1] - 2026-10-07

### Fixed

- **`do-init` under Kiro created Claude Code files and no scope guard.** It
  ran a plain `maverick init`, which configures Claude Code
  (`.claude/settings.json`). It now runs `maverick init --runtime <runtime>`,
  so under Kiro it writes `.kiro/hooks/maverick.json`, and stages that file
  in its commit.
- **`do-upskill` wrote `.claude/rules/` pointers on every runtime.** Under
  Kiro they now go to `.kiro/steering/` (always-included steering), and
  Maverick's Kiro agents load the project's steering as a resource, since
  Kiro's custom agents don't load it by default.
- **The epic-state cache moved from `.claude/epic-state.json` to
  `.maverick/epic-state.json`**, so `do-epic` doesn't create a `.claude/`
  folder under Kiro. The old path is still read if present.

## [5.1.0] - 2026-10-06

### Added

- **Maverick's skills and agents for Kiro.** `maverick kiro install`
  renders the new `kiro` target (Agent Skills frontmatter, Kiro V3 Markdown
  agents with `skill://` resources, read-only agents denied `fs_write`) from
  sources now shipped in the `maverick-harness` wheel, and installs them into
  `~/.kiro`. A manifest scopes upgrades and `maverick kiro uninstall` to
  Maverick's own files; same-named user skills are kept unless `--force`.
  `maverick kiro status` checks the bundle against the CLI version.
- `do-install` and `do-init` render Kiro-specific install steps.
- **Kiro support for the scope guard.** `maverick init --runtime kiro`
  writes `.kiro/hooks/maverick.json`, which runs `maverick hook scope-guard
  --runtime kiro` before every tool call and releases claims at session
  end. Kiro hooks cannot ask, so rule hits that ask under Claude Code block
  under Kiro with guidance. See `docs/kiro.md`.
- `maverick hook --runtime kiro` (Kiro adapter, V3 engine first, V2 payloads
  accepted). It signals a block with exit code 42; the generated hook
  command maps only that to Kiro's block code, so a missing or older CLI
  fails open instead of blocking every tool call.

### Changed

- `mav-claude-code-recovery` wording is runtime-neutral (the skill name is
  unchanged).
- Rendered version markers use the CLI's version form (`5.0.1-dev`) when
  rendering from an installed CLI.
- The instance id now prefers `KIRO_SESSION_ID` over Claude Code's session
  id, in both the coordinator and the hooks, so a Kiro session started
  from inside Claude Code is not mistaken for the Claude session.
- `maverick hook` fails open on unrecognised arguments (a hook config newer
  than the CLI).

## [5.0.0] - 2026-10-06

Groundwork for splitting Maverick into a core repo plus generated
per-runtime plugin repos. Rendered skills and agents are unchanged apart
from the install steps in `do-install` and `do-init`.

### Changed

- **The CLI distribution is renamed to `maverick-harness`** (the `maverick`
  name is taken on PyPI). The command and import package are still
  `maverick`. `do-install` and the SessionStart hook remove the legacy
  `maverick` uv tool before installing, so both cannot claim the same
  executable. A plugin without source installs the matching
  `maverick-harness==<version>` from PyPI; a source checkout still installs
  from itself. Releases publish `maverick-harness` to PyPI via trusted
  publishing (`publish-pypi` job in `release-finalize.yml`, environment
  `pypi`).
- **Hook logic now runs in the CLI** as `maverick hook <handler> --runtime
  <name>`. The plugin ships `hooks.json` and a stdlib shim that fails open on
  any CLI error, so a CLI that predates `maverick hook` skips the hooks with a
  warning instead of blocking every tool call. Upgrade the CLI to keep the
  scope guard active.
- **Skill and agent configs are runtime-neutral.** Claude Code-only options
  move to `claude=ClaudeSkillOptions(...)` / `claude=ClaudeAgentOptions(...)`;
  agents declare `read_only=True`. Runtime wording in templates comes from
  `{{ RUNTIME.* }}` (`src/maverick/targets.py`).
- `python -m maverick.registry --target claude --out DIR` renders one
  runtime's complete plugin into a directory.

- **The plugin is now installed from
  [thermiteau/maverick-claude](https://github.com/thermiteau/maverick-claude).**
  The `thermite` marketplace still lives in this repo, so users keep
  `/plugin marketplace add thermiteau/maverick`; its `maverick` entry now
  points at the generated plugin repo, which CI updates on each release.
  Existing installs move over on their next plugin update. The release
  workflow publishes the CLI to PyPI first, then the plugin, then
  fast-forwards `stable`.

### Fixed

- Hook commands quote `${CLAUDE_PLUGIN_ROOT}`, so a plugin path containing
  a space no longer breaks every hook.
- The subagent-report hook now resolves the instance id the same way as the
  scope guard and coordinator, including the `~/.maverick/instance_id` file
  fallback, so report bookkeeping no longer goes silent when the hook
  subprocess lacks the session-id env (the #130 class).

## [4.0.1] - 2026-07-14

### Fixed

- **Scope guard no longer misclassifies autonomous runs as interactive**
  (#130). The `PreToolUse` scope-guard hook and `coordinator.instance_id()`
  derived the instance id via two non-identical ladders; when the hook
  subprocess lacked the session-id env, they could resolve different ids and
  `is_autonomous()` wrongly returned `False`. That turned the intended
  autonomous `deny` on an unauthorized infra-path edit into an interactive
  `ask` — spurious permission prompts during `do-issue-solo`, and a silent
  safety downgrade in headless/CI runs. The hook now shares the coordinator's
  read-only `~/.maverick/instance_id` file fallback, the coordinator mirrors
  its session-derived id to that file (self-healing a stale one), and
  `resolve()` honours a recorded `infra` grant in both the interactive and
  autonomous branches.

## [4.0.0] - 2026-07-03

A ground-up modernization of the plugin and CLI. Safety rules are now
mechanically enforced, workflow state lives in one durable place, the
hot-loop orchestration is deterministic code instead of prose, and the
skill corpus is roughly half its former size while carrying more
project-steering content. The full pipeline is validated end-to-end
against a real repository (issue → design → tasks → implementation →
docs and security gates → PR → review → auto-merge), including crash
recovery via stale-claim takeover.

### Added

- **Mechanical scope-boundary enforcement.** A `PreToolUse` scope-guard
  hook gates destructive git operations, commits/pushes on protected
  branches, infrastructure-path edits, and production-pattern commands —
  asking in interactive sessions, denying in autonomous runs, and denying
  production patterns in every mode. `maverick init` additionally writes
  baseline permission deny rules so a second layer holds even with hooks
  disabled.
- **Verified authorization.** `maverick coord authorize` grants guarded
  scopes (e.g. `infra`) only when the GitHub issue itself carries the
  authorization label or body marker; agents cannot self-grant, and the
  guard blocks direct writes to the authorization file.
- **Pre-merge auth scan.** `maverick pr auth-scan` blocks auto-merging
  any PR touching authentication surfaces or CI workflow definitions,
  independent of the review verdict.
- **Deterministic workflow verbs.** `coord resume-point` (computes the
  resume position from GitHub state), `coord heartbeat-loop --daemonize`
  + `heartbeat-status` (pidfile-managed lease refresh), `coord
  release-all`, `tasks check` (idempotent checklist updates), `bprop run`
  (the whole block-propagation walk as one resumable command), `issue
  comment post/update` (artefact comments with ids recorded
  automatically), `docs shortlist`, `pr wait` (bounded waits with
  distinct exit codes), and `gh-state write`.
- **Automatic claim release.** A `SessionEnd` hook releases every claim
  the session still holds; lease expiry remains the designed backstop for
  machine death.
- **Automatic report bookkeeping.** Subagent lifecycle hooks record
  agent-dispatch intervals; invoking a tracked inner skill opens its
  interval; `report end --auto` closes the most recent interval with one
  short command; `report generate` flushes anything left open. The
  workflow report now assembles itself.
- **GitHub Action on-ramp.** `templates/github/claude-maverick.yml` runs
  Maverick on GitHub-hosted runners — `@claude` mentions for interactive
  help, or label an issue `claude-do` for an end-to-end autonomous run.
  A decision matrix in the docs compares it with Claude cloud routines
  and the self-hosted EC2 pipeline.
- **Build-time guarantees.** The skill/agent build now fails loudly on
  unknown template variables, validates every config against its
  directory and the name registry, YAML-serializes frontmatter, and lints
  that every non-invocable skill has at least one consumer.

### Changed

- **One state surface.** Issue-workflow state lives entirely in the
  `maverick-task-progress` marker on the GitHub issue — phase, branch,
  artefact comment ids, and authorized scopes, written only through the
  CLI with merge semantics. The local `.claude/issue-state.json` file is
  gone, and with it the schema drift between the file, the marker, and
  the skills.
- **A hardened merge gate.** `agent-code-reviewer` is read-only
  (no file-editing tools), pinned to a strong model rather than
  inheriting the caller's, and returns a machine-parsed
  `MAVERICK_VERDICT: PASS|FAIL` marker — a missing or ambiguous marker is
  treated as FAIL. Planner and session-reviewer run on a fast model
  suited to their mechanical tasks.
- **A leaner, sharper skill corpus.** Best-practice skills are rewritten
  around Maverick's actual decisions plus their code-review anti-pattern
  tables: logging, alerting, and observability merge into
  `mav-bp-operability`; unit and integration testing merge into
  `mav-bp-testing`; the four CI platform skills collapse into a
  per-platform command table inside `mav-bp-cicd`. The workflow cluster
  is deduplicated to one owner per topic with a single canonical retry
  budget. Overall instruction load drops by roughly half.
- **Self-contained flows run isolated.** `do-init`, `do-install`,
  `do-adopt`, `do-cybersecurity-review`, and `do-maverick-alignment` run
  in forked contexts, keeping the caller's window clean.
- **Guided reviews review what ships.** `do-issue-guided` now runs code
  review after the documentation and security phases, so the approved
  diff is the merged diff, and it checks for existing autonomous claims
  before starting.
- **Upskill, consolidated.** `do-upskill` supports single-topic
  generation, resolves plugin paths correctly from any project, draws
  detection hints from one generated registry, and writes thin
  `.claude/rules/` pointers so any session finds the project facts.
  `do-adopt recommend` replaces the standalone `do-recommend` skill with
  a single recommendation artifact format.
- The alignment audit verifies the testing coverage gate it previously
  only preached, and documents which practice areas are audit-backed
  versus advisory.

### Removed

- `.claude/issue-state.json` and all jq-based state plumbing.
- `agent-maverick` — forked skill contexts do its job natively.
- `do-recommend` (folded into `do-adopt`), the four platform CI/CD
  skills (absorbed into `mav-bp-cicd`), and five unreferenced
  best-practice skills, with their few load-bearing rules folded into
  the skills that are actually loaded.

### Fixed

- `{{ ARGUMENTS }}` now renders as the runtime `$ARGUMENTS` placeholder
  in built skills; argument-bearing commands work as written.
- `user-invocable`/`disable-model-invocation` frontmatter is emitted
  explicitly, so reference skills actually ship non-invocable.
- Agent frontmatter renders with a correct closing delimiter, and values
  containing YAML metacharacters round-trip safely.
- Subagent lifecycle hooks recognise namespaced plugin agent names.
- Unit tests no longer write to the developer's real claims registry.

## [3.3.9] - 2026-07-02

## [3.3.8] - 2026-07-01

## [3.3.7] - 2026-06-07

- Fixed the path used by /do-code to find additional coding instructions

## [3.3.6] - 2026-06-05

## [3.3.5] - 2026-05-21

## [3.3.4] - 2026-05-21

## [3.3.3] - 2026-05-20

### Changed

- **Workflow report schema (BREAKING).** The do-issue-solo timing report has been refactored to a concrete v1 JSON schema. The JSONL timeline is now the authoritative record; the rendered Markdown is a pure function of it. Each row carries `schema_version`, `action`, `start_ts`, `end_ts`, `instance_id`, `issue`, `maverick_version`, `maverick_skill`, `maverick_agent`, `phase`, and `outcome`. Phase and outcome are closed enums; unknown values are rejected at write time. Intervals (`agent-dispatch`, `skill-dispatch`, `question`) are opened with `maverick report begin` and closed with `maverick report end`; the CLI assigns all wall-clock timestamps via the begin/end pair, persisted via a transient sidecar.

- **Workflow report Markdown format.** The rendered report is now titled `# Maverick workflow report`, opens with an Issue/PR/Skill/Outcome/Maverick metadata block, has a `## Total Time` section in raw seconds, a `## Phases` table with one row per `(phase, action)` (commit sub-rows still nested), and an `## Analysis` section combining the time-allocation slice table and a list of `note` rows emitted during the run. The preamble paragraph, trailing PR note, and `PLACEHOLDER` re-render instructions have been removed.

- **No backwards compatibility.** Pre-schema JSONL files (from before this change) will not render with the new code — `maverick report verify` flags them as schema violations. There is no migrator; older runs are audit-only.

### Added

- **`maverick report run-start <skill>`** — emit a `run-start` row at workflow entry so subsequent rows inherit `maverick_skill`.
- **`maverick report begin / end`** — open / close interval rows (agent-dispatch, skill-dispatch, question), pairing via a transient sidecar in `.maverick/reports/`.
- **`maverick report note --text`** — write narrative directly to the JSONL during the run; the renderer surfaces these in the Analysis section.
- **`maverick report verify <issue>`** — lint a timeline JSONL against the v1 schema and surface dangling open intervals.

## [3.3.2] - 2026-05-19

## [3.3.1] - 2026-05-18

## [3.3.0] - 2026-05-16

## [3.2.1] - 2026-05-16

## [3.2.0] - 2026-05-16

### Added

- **`hooks.worktree_post_create` config field** — projects can declare a repo-relative path to an executable script that runs after `maverick worktree create` succeeds. The script receives the worktree absolute path as `$1` plus `MAVERICK_WORKTREE_PATH`, `MAVERICK_BRANCH`, `MAVERICK_BASE_BRANCH`, and `MAVERICK_REPO_ROOT` env vars. Non-zero exit, missing script, or non-executable script causes `worktree create` to fail with a clear `RuntimeError`; the worktree is left on disk for inspection. The field is optional and empty by default, so repos that don't declare a hook see today's behaviour. The Maverick CLI stays language-agnostic — hooks can be any executable. Useful for repos that need to materialise per-worktree state (e.g. `pnpm install`, symlinks to untracked secrets) before the first build runs.

## [3.1.1] - 2026-05-14

## [3.1.0] - 2026-05-09

## [3.0.1] - 2026-05-02

## [3.0.0] - 2026-05-02

## [2.0.2] - 2026-05-01

## [2.0.1] - 2026-04-29

## [2.0.0] - 2026-04-28

## [1.0.3] - 2026-04-28

## [1.0.2] - 2026-04-27

Tooling release. Fixes two bugs in the release pipeline that surfaced during the 1.0.0 and 1.0.1 cuts.

### Fixed

- **`release-finalize.yml` fast-forwards `stable` via the REST API** instead of `git push`. The previous `git push origin "refs/tags/${TAG}:refs/heads/stable"` step was rejected on every release run with `[remote rejected] (failed)` even when named branch protection and rulesets were disabled. The same fast-forward update via `gh api -X PATCH .../git/refs/heads/stable` succeeds with identical auth, so the workflow now uses the REST endpoint. The fast-forward safety guarantee is preserved (REST `PATCH` on a ref returns 422 on a non-fast-forward unless `force: true` is passed, which we don't). No new dependency — `gh` is preinstalled on GitHub-hosted runners.
- **`release.sh patch` correctly handles `-dev` suffix.** Running `./scripts/release.sh patch` from a `-dev` version (e.g., `1.0.2-dev`) was producing the next-next patch (`1.0.3`) instead of the in-development target (`1.0.2`). The script now detects the `-dev` suffix and treats the base as the target — patch is a no-op when the current version is `-dev`, since the base IS the target. Minor and major still increment in both cases, so `minor` from a `-dev` cycle correctly skips the in-flight patch (e.g. `1.0.2-dev` → `1.1.0`). Header docstring expanded to spell out the convention.

## [1.0.1] - 2026-04-27

Housekeeping release.

### Removed

- `temp/` scratch directory containing the four planning notes that informed the 1.0.0 workflow overhaul (`workflow.md`, `plan.md`, `retro.md`, `outstanding.md`). Their content all shipped as skills and docs in 1.0.0; the directory was leftover noise.

## [1.0.0] - 2026-04-27

First major release. The workflow shape changes substantially: every Maverick action now passes through a unified preflight gate, two mandatory pre-push reviews (docs and cybersecurity), and a tightened code-review contract. Project state — including which Maverick milestones a project has reached — is tracked durably in `.maverick/config.json` and committed to git.

### Added

- **`do-cybersecurity-review` skill** — full-audit mode at adoption time produces `docs/security-audit.md`; update mode runs as a mandatory pre-push gate against the diff plus its impact set, returning `PASS` / `FINDINGS` / `BLOCKING` verdicts. Eight audit categories covering secrets, dependencies, auth, input validation, transport/headers, data at rest, logging/monitoring, and container/IaC.
- **`mav-bp-remote-code-review` skill** with a shipped reference workflow YAML — codifies the contract for a CI-side code review on every PR via Anthropic's `claude-code-action` (or any equivalent). Marker comment `# maverick:code-review` decouples the audit from action specifics.
- **`maverick preflight <skill>` CLI** — single unified gate every action skill calls as its first mandatory step. Checks integration flags, PATH tools (`gh`, `git`, `uv`), and named runtime checks (`bot_configured`, `worktrees_enabled`). Exit-code-driven; no skip path.
- **`maverick integration get/set` CLI** + the `integration` block in `.maverick/config.json` — durably tracks per-project milestones (`init`, `alignment`, `upskill`, `tech_docs_scaffolded`, `code_review_workflow`, `cybersecurity_reviewed`).
- **CI workflow (`ci.yml`)** with parallel jobs: test, lint, typecheck, build-drift, build-determinism, install-smoke. Runs on every push and PR.
- **Plugin-integrity tests** — verify skill `depends_on` cross-references, agent `skills` references, plugin-manifest path resolution, and `hooks.json` event-name validity.
- **`SkillConfig.assets`** mechanism — declarative non-template files shipped alongside skills, used by `mav-bp-remote-code-review` for its reference YAML.
- **SessionStart hook** — auto-installs the CLI on first session if missing (Claude Code has no `PluginInstall` lifecycle event; this is the closest fit).
- **`docs/do-issue-workflow.md`** — full mermaid + phase walkthrough of the GitHub-issue-driven autonomous workflow.
- Mandatory pre-push **documentation review** (always runs, no skip path) via `agent-tech-docs-writer` update mode.
- `do-init` Step 6 dispatches `do-cybersecurity-review` after `do-upskill`, producing an audit at adoption time.

### Changed

- **`do-init` rewritten** — now installs the CLI first (dispatching `do-install` if `maverick` is not on PATH), runs `uv run maverick init` to produce `.maverick/config.json` with the integration block, and orchestrates `do-docs`, `do-upskill`, and `do-cybersecurity-review` in sequence.
- **`do-install` rewritten as a Python module** (`maverick.install_cli`) — replaces the broken bash `install.sh` reference. Type-checked, lint-checked, unit-tested. Verifies `uv` and `gh` are present, runs `uv tool install --force`, idempotently updates `~/.claude/settings.json` permissions.
- **`agent-code-reviewer` scope tightened** to a pure quality gate: correctness, test coverage, spec compliance, scope discipline, maintainability, consistency. **Security is explicitly out of scope** — handled by the pre-push `do-cybersecurity-review` gate. `mav-bp-code-review` and `docs/code-review.md` aligned with the new boundary.
- `do-issue-solo` and `do-issue-guided` gain new mandatory pre-push phases (Documentation Review and Pre-push Cybersecurity Review). Existing phases renumbered.
- `docs/security-review.md` rewritten to ground in `do-cybersecurity-review` and the `mav-bp-application-security` standard, removing duplicated standards content.
- `docs/overview.md`, `docs/architecture.md`, `docs/code-review.md`, `docs/claude-code-error-handling-and-recovery.md` updated to reflect the new gates and removed components.

### Removed (BREAKING)

- **`do-task-solo` skill** — the local-file workflow is removed. All Maverick development now originates from a GitHub issue. The local-file path bypassed multi-instance coordination, claim/lease, DAG persistence, and the auditable comment trail; maintaining two paths fragmented the workflow and created silent escape hatches around the binary review gate. Migration: switch to `/maverick:do-issue-solo` against a GitHub issue.
- **`agent-task-planner` agent** — used only by `do-task-solo`, removed alongside it.

### Fixed

- `topics.json` being silently wiped by `make build` (`generate` ran after `generate-topics` and `_clean_skills_output` removed the directory). Makefile build order corrected; `topics.json` is now a tracked artefact.
- `do-install` skill referenced an `install.sh` that had been deleted in commit `c2a3344`, leaving the skill broken for every user since.
- `hooks.json` registered an invalid `PostPush` event that Claude Code silently rejected. Replaced with `SessionStart`. Plugin-integrity test now codifies the valid event-name set.
- `.cursor-plugin/cursor.plugin.json` referenced `./hooks/hooks.json` after the file was temporarily deleted; reference restored alongside the rebuilt hook.
- `do-init` previously wrote `.maverick/settings.json` by hand and never invoked the CLI, so the integration block was never created. Now uses `maverick init` and only writes settings.json if it doesn't already exist (was overwriting before).
- `gh` CLI presence is now checked at install time with platform-specific install instructions (was failing at runtime with cryptic errors).

## [0.5.7] - 2026-04-22

### Added

- New `do-recommend` skill — scans a project for missing best-practice areas (currently linting and unit testing) and writes 1–3 ranked technology recommendations per gap to `docs/maverick/recommendations/<topic>.md`. Supports optional single-topic invocation.
- New `do-adopt` skill — action counterpart to `do-recommend`. Installs and configures the top-recommended tool per gap (packages, config files, ignore patterns, run scripts), verifies the setup, and commits. Reuses an existing recommendation file when present.
- Full implementation of `maverick init` — auto-detects tech stacks (Node, Python, Go, Rust, JVM, Docker, GitHub Actions, GitLab CI, Azure Pipelines, Terraform, AWS CDK) via marker-file scanning, writes `.maverick/config.json`, and supports `--override`, `--add`, `--remove`, `--dry-run`, and `--platform` flags.
- Full implementation of `maverick plugin install` / `uninstall` — manages Maverick's entry in the `pluginDirs` list of `~/.claude/settings.json`, with `--dev` for the local plugin path and `--clean` to also remove `.maverick/` on uninstall.
- Full implementation of `maverick clean` — removes the project `.maverick/` directory with `--dry-run` support.

### Changed

- Renamed `do-task-solo` artifact from `design.md` to `solution-design.md` for consistency with `mav-create-solution-design` terminology. All phase references and the `agent-task-planner` prompt updated to match.
- `do-upskill` generated-skill frontmatter now includes a required `name: <topic-name>` field across the detected, recommended, and stub templates.

## [0.5.5] - 2026-03-19

## [0.5.3] - 2026-03-19

## [0.5.1] - 2026-03-19

### Added

- Python unit test suite (160 tests) covering models, names, config, registry, CLI, lambda handler, and session review modules (parser, analyzers, reporter, skills)
- GitHub Actions workflow (`unit-tests.yml`) — runs unit tests on push to `develop`
- `pytest>=8.0` as an optional `test` dependency in `pyproject.toml`

## [0.4.0] - 2026-03-18

### Added

- New `create-tasks` skill — decomposes a solution design into discrete, independently implementable tasks. For fewer than 5 tasks, posts a checklist comment on the issue. For 5 or more, creates GitHub sub-issues with dependency ordering. Replaces the `create-implementation-plan` and `task-breakdown` skills with a single, simpler concept
- New `do-issue-guided` workflow skill — interactive counterpart to `do-issue-solo`. Works through the same phases (understand → design → create tasks → branch → implement → review → push → PR) but pauses at four checkpoints (design review, tasks review, review results, completion) for user confirmation. Proceeds autonomously between checkpoints.
- New `do-task-solo` workflow skill — autonomous end-to-end task execution without GitHub issues. The user describes what they want interactively, and Claude formalises it as a structured task document, then designs, creates tasks, and implements them. All artifacts (task description, design, tasks, completion) are stored locally under `.maverick/do-task/<TASK-ID>/` and committed to version control.
- New `do-docs` workflow skill with three modes: greenfield (undocumented repos), refactor (non-compliant docs), and update (incremental changes after code diffs) — auto-detects mode when not specified
- Mono-repo support for the `upskill` skill — detects workspace configurations, enumerates packages, and generates per-package project skills at `<package>/docs/maverick/skills/<topic>/SKILL.md`
- Mono-repo support for `tech-docs` — repository type detection, package-level documentation paths, and mono-repo-aware file organisation rules
- Cross-cutting vs package-scoped topic classification for mono-repo skill generation

### Changed

- **Improved repo release workflow** - The release workflow previously involved increasing the semver value in main, then merging back to develop. This caused issues when trying to use a develop version of the plugin in Claude Code. The new process increases the semver in develop and then merges to main when releasing to production.
- **Jinja2 templating** — all skill and agent templates (`.md.j2`) now use Jinja2. Skills and agents reference each other via `{{ SKILLS.<CONSTANT> }}` and `{{ AGENTS.<CONSTANT> }}` variables, replacing static name strings. The full `SKILLS` and `AGENTS` dicts (built from `names.py`) are available in every template.
- **Simplified workflow pipeline** — replaced the three-layer decomposition (solution design → implementation plan → task breakdown) with a two-layer flow (solution design → create tasks). Removed `create-implementation-plan`, `mav-issue-breakdown`, and `mav-task-breakdown` skills.
- All three workflow skills (`do-issue-solo`, `do-issue-guided`, `do-task-solo`) now use a single "Create Tasks" phase instead of separate "Implementation Plan" and "Evaluate Plan Scope" phases
- Planner agents (`github-issue-planner`, `task-planner`) now produce task lists directly from the solution design instead of detailed implementation plans
- `mav-plan-execution` simplified — removed sub-task awareness section, updated terminology from "steps" to "tasks"
- Refactored `tech-docs` from user-invocable workflow to non-invocable standards reference skill — process/orchestration logic moved to `do-docs`, standards content (document structure, writing style, file organisation, diagrams, validation) retained
- Updated `tech-docs-writer` agent to depend on both `do-docs` (task orchestration) and `tech-docs` (standards)
- `do-issue-solo` Phase 7 now dispatches the `tech-docs-writer` agent with explicit `Mode: update`
- `init` skill now invokes `/maverick:do-docs` instead of `/maverick:tech-docs`
- Simplified README — removed outdated CLI examples, fixed typos, updated project init instructions
- Updated `architecture.md`, `overview.md`, `maverick-build.md`, and `claude-code-error-handling-and-recovery.md` to reflect the Jinja2 migration and simplified workflow pipeline
- Makefile `generate-skills` and `generate-agents` targets merged into a single `generate` target
- Skill and agent source directories renamed to match their config names (e.g., `create-solution-design/` → `mav-create-solution-design/`, agent dirs now include `agent-` prefix)

### Removed

- `create-implementation-plan` skill — replaced by `create-tasks`
- `mav-issue-breakdown` skill — functionality folded into `create-tasks` (sub-issues for >= 5 tasks)
- `mav-task-breakdown` skill — functionality folded into `create-tasks`

## [0.3.0] - 2026-03-10

## [0.2.0] - 2026-03-06

## [0.1.0-alpha] - 2026-03-04

### Added

- Claude Code plugin with 24 markdown skills and 2 agents
- Workflow skills: `do-issue-solo`, `do-issue-guided`, `upskill`, `maverick-alignment`, `tech-docs`
- Best-practice skills for logging, alerting, linting, unit testing, integration testing, CI/CD, git workflow, and scope boundaries
- Autonomous agents: `code-reviewer` and `tech-docs-writer`
- Python CLI with commands: `init`, `plugin`, `clean`, `build-ami`, `instance`, `infra`, `worker`
- Project initialisation with automatic tech stack detection
- Plugin management and packaging via `src/maverick/skills/`
- AWS infrastructure provisioning support
- Enforcement chain: best-practice skill → project skill → local verification → CI pipeline → agent review → human review

[Unreleased]: https://github.com/thermiteau/maverick/compare/v5.5.0...HEAD
[5.5.0]: https://github.com/thermiteau/maverick/compare/v5.4.0...v5.5.0
[5.4.0]: https://github.com/thermiteau/maverick/compare/v5.3.1...v5.4.0
[5.3.1]: https://github.com/thermiteau/maverick/compare/v5.2.5...v5.3.1
[5.3.0]: https://github.com/thermiteau/maverick/compare/v5.2.5...v5.3.0
[5.2.5]: https://github.com/thermiteau/maverick/compare/v5.2.4...v5.2.5
[5.2.4]: https://github.com/thermiteau/maverick/compare/v5.2.2...v5.2.4
[5.2.3]: https://github.com/thermiteau/maverick/compare/v5.2.2...v5.2.3
[5.2.2]: https://github.com/thermiteau/maverick/compare/v5.2.1...v5.2.2
[5.2.1]: https://github.com/thermiteau/maverick/compare/v5.2.0...v5.2.1
[5.2.0]: https://github.com/thermiteau/maverick/compare/v5.1.1...v5.2.0
[5.1.1]: https://github.com/thermiteau/maverick/compare/v5.1.0...v5.1.1
[5.1.0]: https://github.com/thermiteau/maverick/compare/v5.0.0...v5.1.0
[5.0.0]: https://github.com/thermiteau/maverick/compare/v4.0.1...v5.0.0
[4.0.1]: https://github.com/thermiteau/maverick/compare/v4.0.0...v4.0.1
[4.0.0]: https://github.com/thermiteau/maverick/compare/v3.3.8...v4.0.0
[3.3.9]: https://github.com/thermiteau/maverick/compare/v3.3.8...v3.3.9
[3.3.8]: https://github.com/thermiteau/maverick/compare/v3.3.7...v3.3.8
[3.3.7]: https://github.com/thermiteau/maverick/compare/v3.3.6...v3.3.7
[3.3.6]: https://github.com/thermiteau/maverick/compare/v3.3.5...v3.3.6
[3.3.5]: https://github.com/thermiteau/maverick/compare/v3.3.4...v3.3.5
[3.3.4]: https://github.com/thermiteau/maverick/compare/v3.3.3...v3.3.4
[3.3.3]: https://github.com/thermiteau/maverick/compare/v3.3.2...v3.3.3
[3.3.2]: https://github.com/thermiteau/maverick/compare/v3.3.1...v3.3.2
[3.3.1]: https://github.com/thermiteau/maverick/compare/v3.3.0...v3.3.1
[3.3.0]: https://github.com/thermiteau/maverick/compare/v3.2.1...v3.3.0
[3.2.1]: https://github.com/thermiteau/maverick/compare/v3.2.0...v3.2.1
[3.2.0]: https://github.com/thermiteau/maverick/compare/v3.1.1...v3.2.0
[3.1.1]: https://github.com/thermiteau/maverick/compare/v3.1.0...v3.1.1
[3.1.0]: https://github.com/thermiteau/maverick/compare/v3.0.1...v3.1.0
[3.0.1]: https://github.com/thermiteau/maverick/compare/v3.0.0...v3.0.1
[3.0.0]: https://github.com/thermiteau/maverick/compare/v2.0.2...v3.0.0
[2.0.2]: https://github.com/thermiteau/maverick/compare/v2.0.1...v2.0.2
[2.0.1]: https://github.com/thermiteau/maverick/compare/v2.0.0...v2.0.1
[2.0.0]: https://github.com/thermiteau/maverick/compare/v1.0.3...v2.0.0
[1.0.3]: https://github.com/thermiteau/maverick/compare/v1.0.2...v1.0.3
[1.0.2]: https://github.com/thermiteau/maverick/compare/v1.0.1...v1.0.2
[1.0.1]: https://github.com/thermiteau/maverick/compare/v1.0.0...v1.0.1
[1.0.0]: https://github.com/thermiteau/maverick/compare/v0.5.7...v1.0.0
[0.5.7]: https://github.com/thermiteau/maverick/compare/v0.5.3...v0.5.7
[0.5.5]: https://github.com/thermiteau/maverick/compare/v0.5.3...v0.5.5
[0.5.3]: https://github.com/thermiteau/maverick/compare/v0.5.1...v0.5.3
[0.5.1]: https://github.com/thermiteau/maverick/compare/v0.4.0...v0.5.1
[0.4.0]: https://github.com/thermiteau/maverick/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/thermiteau/maverick/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/thermiteau/maverick/compare/v0.1.0-alpha...v0.2.0
[0.1.0-alpha]: https://github.com/thermiteau/maverick/releases/tag/v0.1.0-alpha
