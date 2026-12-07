---
title: Issue-driven Autonomous Workflow
scope: End-to-end workflow for GitHub-issue-driven development, single story and epic
relates-to:
  - overview.md
  - architecture.md
  - git-workflow.md
  - code-review.md
  - cicd.md
  - claude-code-error-handling-and-recovery.md
last-verified: 2026-07-03
---

# Issue-driven Autonomous Workflow

## When This Runs

This is the end-to-end flow Maverick executes when work is requested via a GitHub issue and run autonomously by `do-issue-solo` — either standalone (a single story) or under `do-epic` (a multi-story epic decomposed into a dependency DAG).

The same per-story execution path is used in both cases. Epics add a planning stage and a wave-based dispatch loop; everything downstream of "pick a story" is identical. The flow is designed to be:

- **Multi-instance safe** — multiple Claude Code instances can act on the same epic concurrently without stepping on each other. All claim, lease, block, and state data is written to GitHub so any instance can read another's progress.
- **Crash-safe** — if a machine dies mid-flow, leases expire and another instance can take over without losing committed work. GitHub is the source of truth; local files are a derivable cache.
- **Binary at the review gate** — `agent-code-reviewer` either passes (auto-merge) or fails (eject to human). There is no fix-and-re-review loop.

All Maverick development work originates from a GitHub issue. There is no local-file-only workflow.

## The Workflow

```mermaid
flowchart TD
    Start([GitHub issue exists])

    %% ─────────────── Preflight ───────────────
    PREFLIGHT[uv run maverick preflight do-issue-solo<br/>integration flags + tools + runtime checks]
    PREFLIGHT_FAIL([Abort: prerequisites not met])
    PREFLIGHT_OK{Preflight<br/>exits 0?}

    Start --> PREFLIGHT --> PREFLIGHT_OK
    PREFLIGHT_OK -- No --> PREFLIGHT_FAIL
    PREFLIGHT_OK -- Yes --> COLD

    %% ─────────────── Coordination ───────────────
    subgraph COORD[Coordination — claim and crash safety]
        direction TB
        COLD[Cold-start: coord resume-point<br/>marker + PR + CI + verdict state]
        BLOCKED{Issue carries<br/>blocked-by label?}
        ABORT_BLOCKED([Abort: needs human resolution])
        TAKEN{Already claimed by<br/>another instance?}
        ABORT_TAKEN([Abort: in progress elsewhere])
        CLAIM[Atomic claim<br/>label + lease + heartbeat daemon]

        COLD --> BLOCKED
        BLOCKED -- Yes --> ABORT_BLOCKED
        BLOCKED -- No --> TAKEN
        TAKEN -- Valid lease held --> ABORT_TAKEN
        TAKEN -- No / lease expired --> CLAIM
    end

    CLAIM --> ANALYSE

    %% ─────────────── Pre-development ───────────────
    subgraph DESIGN[Pre-development — understand and decompose]
        direction TB
        ANALYSE[mav-create-solution-design]
        DECOMPOSE[mav-create-tasks]
        SHAPE{Epic or<br/>single story?}

        ANALYSE --> DECOMPOSE --> SHAPE
    end

    SHAPE -- Single story --> SOLO_WT[Create one worktree off the base branch story_base]
    SHAPE -- Epic --> DAG

    %% ─────────────── Epic planning ───────────────
    subgraph EPIC_PLAN[Epic planning — only when epic]
        direction TB
        DAG[Build dependency DAG<br/>persist as maverick-dag comment]
        WAVES[Group stories into execution waves]
        STATE[Initialise epic-state<br/>mirror to maverick-state comment]

        DAG --> WAVES --> STATE
    end

    STATE --> SELECT

    %% ─────────────── Wave loop ───────────────
    subgraph WAVE_LOOP[Wave dispatch — epic path]
        direction TB
        SELECT[Select next wave<br/>exclude blocked-by stories]
        WT_PER_STORY[One git worktree per unblocked story]
        DISPATCH{Parallel<br/>subagents allowed?}
        PAR[Dispatch one subagent per worktree<br/>concurrent per-story flows]
        SER[Process worktrees serially]

        SELECT --> WT_PER_STORY --> DISPATCH
        DISPATCH -- Yes --> PAR
        DISPATCH -- No --> SER
    end

    PAR --> REVERIFY
    SER --> REVERIFY
    SOLO_WT --> REVERIFY

    %% ─────────────── Per-story flow (do-issue-solo) ───────────────
    subgraph STORY[Per-story execution — do-issue-solo]
        direction TB
        REVERIFY{Claim still held<br/>and not blocked?}
        STACKED{Sibling PR<br/>open and unmerged?}
        BR_DEV[Branch from story_base]
        BR_SIBLING[Branch from sibling PR<br/>stacked PR]
        TASK[Implement next task]
        VERIFY[Local verify<br/>lint, typecheck, tests]
        OK{Pass?}
        DEBUG[Diagnose root cause<br/>per mav-systematic-debugging]
        COMMIT[Conventional commit + push<br/>per-task durability]
        MORE{More tasks?}
        FULL[Run full verification suite]
        DOCS_REVIEW[Mandatory: dispatch agent-tech-docs-writer<br/>update mode against the diff]
        SEC_REVIEW[Mandatory: dispatch agent-security-reviewer<br/>fresh context — diff + impact set + project checklist]
        SEC_VERDICT{Security verdict?}
        BLOCKING_HALT[Halt, surface findings, route<br/>back to implementation]
        RETARGET{Stacked branch:<br/>sibling base merged?}
        RT[Retarget PR base to story_base]
        CI_PUSH[Pre-push verification, push final state]
        CI_WAIT[Bounded CI wait<br/>maverick pr wait --checks]
        CI_OK{CI passes?}
        CI_FIX[Read failure logs, fix locally]
        OPEN_PR[Open PR ready-for-review]

        REVERIFY -- No --> ABORT_STORY([Abort story, release worktree])
        REVERIFY -- Yes --> STACKED
        STACKED -- Yes --> BR_SIBLING
        STACKED -- No --> BR_DEV
        BR_DEV --> TASK
        BR_SIBLING --> TASK
        TASK --> VERIFY --> OK
        OK -- No --> DEBUG --> TASK
        OK -- Yes --> COMMIT --> MORE
        MORE -- Yes --> TASK
        MORE -- No --> FULL --> DOCS_REVIEW
        DOCS_REVIEW --> SEC_REVIEW --> SEC_VERDICT
        SEC_VERDICT -- BLOCKING --> BLOCKING_HALT --> TASK
        SEC_VERDICT -- PASS or FINDINGS --> RETARGET
        RETARGET -- Yes --> RT --> CI_PUSH
        RETARGET -- No --> CI_PUSH
        CI_PUSH --> CI_WAIT --> CI_OK
        CI_OK -- No --> CI_FIX --> CI_PUSH
        CI_OK -- Yes --> OPEN_PR
    end

    OPEN_PR --> REVIEW

    %% ─────────────── Code review — binary gate ───────────────
    REVIEW[**HARD GATE** — read-only agent-code-reviewer<br/>spec compliance, then code quality]
    VERDICT{MAVERICK_VERDICT?<br/>missing/ambiguous = FAIL}
    REVIEW --> VERDICT

    %% ─── Approve path ───
    VERDICT -- PASS --> AUTHSCAN{pr auth-scan:<br/>auth/CI paths touched?}
    AUTHSCAN -- Yes --> EJECT
    AUTHSCAN -- No --> APPROVE[Maverick GitHub App posts gh pr review --approve<br/>auditable agent-reviewed trail]
    APPROVE --> AUTOMERGE[Auto-merge PR<br/>squash to story_base]
    AUTOMERGE --> RELEASE[Release claim on this story]
    RELEASE --> EPIC_OK{Story belongs<br/>to an epic?}

    EPIC_OK -- No --> END([END])
    EPIC_OK -- Yes --> WAVE_DONE{All stories<br/>in wave resolved?}
    WAVE_DONE -- No --> REVERIFY
    WAVE_DONE -- Yes --> NEXT_WAVE{More waves<br/>and not all blocked?}
    NEXT_WAVE -- Yes --> SELECT
    NEXT_WAVE -- No --> END

    %% ─── Eject path ───
    VERDICT -- FAIL --> EJECT[Apply needs-human label<br/>request human review on PR<br/>release claim]
    EJECT --> EPIC_FAIL{Story belongs<br/>to an epic?}
    EPIC_FAIL -- No --> END
    EPIC_FAIL -- Yes --> PROPAGATE[Propagate block to all transitive descendants<br/>walk the DAG, label each blocked-by]
    PROPAGATE --> CANCEL[Cancel any in-flight subagents<br/>on now-blocked stories]
    CANCEL --> WAVE_DONE
```

## Phase Walkthrough

### Preflight

The very first step of every action skill is `uv run maverick preflight <skill-name>`. The CLI checks three classes of prerequisite: integration flags from `.maverick/config.json` (e.g. `init`, `code_review_workflow`), required tools on PATH (`gh`, `git`, `uv`), and named runtime checks (e.g. `gh_app_configured`, `worktrees_enabled`). Exit 0 means proceed; exit 1 means halt and report the missing prerequisites verbatim to the user. There is no skip path — the exit code is the gate.

### Coordination

Before any work begins, the workflow hydrates its view of the world from GitHub — the DAG comment on the parent epic (if any), the rolling state snapshot, every claim and lease comment, every `blocked-by` label. Local files are treated as a stale cache.

The issue is then claimed atomically: a `claude-in-progress` label, a `maverick-claim` marker comment, and a lease comment with an instance id and expiry timestamp. The lease is refreshed by a **pidfile-managed heartbeat daemon** (`coord heartbeat-loop --daemonize`, checked with `coord heartbeat-status`) at a short interval (1–2 min) with a short TTL (5–10 min) so machine death is detected quickly. If another instance already holds a valid lease, the workflow aborts cleanly without modifying the issue. If the lease is stale, the new instance posts a takeover comment and proceeds.

Release is layered: explicit `coord release` at workflow boundaries, a SessionEnd hook that runs `coord release-all` on any exit path, and lease expiry as the machine-death backstop.

If the issue explicitly authorizes guarded work (the `maverick-authorize-infra` label or a `Maverick-Authorize: infra` body line), the instance records it with `maverick coord authorize` — the scope-guard hook permits those edits in autonomous mode only against that verified grant. A coordinator starting a backlog run can grant it for every story at once once their worktrees exist, for example `maverick coord authorize <repo> --issues 791,808,814 infra`; the same check runs for each issue, each grant lands only in that story's worktree, and issues lacking authorization are listed rather than failing the batch.

**Resume is computed, not reconstructed.** A fresh instance runs `maverick coord resume-point`, which reads the `maverick-task-progress` marker (the single state surface: phase, branch, artefact comment ids), finds the PR via the recorded branch, inspects CI and the review-verdict marker, and returns exactly where to continue. Every phase below ends with a marker checkpoint, so re-entry advances one boundary at a time.

### Pre-development

The issue is read by `mav-create-solution-design` to produce a structured design, then `mav-create-tasks` decomposes it. If the resulting work is small enough for one branch and PR it stays a single story; if it's large it becomes an epic with child stories created as separate GitHub issues.

### Epic planning

For epics only: cross-story dependencies and shared-file collisions are analysed into a dependency DAG, persisted to the epic issue as a pinned `maverick-dag` JSON comment. Stories are grouped into execution waves — siblings without shared dependencies share a wave. Epic state (merged / in-flight / blocked per story) is initialised and mirrored to a rolling `maverick-state` JSON comment so any instance can read current truth from GitHub.

### Wave dispatch

For each wave: stories carrying `blocked-by` labels are filtered out, a worktree is created per surviving story off the base branch (`story_base`, defaulting to the repo's default branch), and execution dispatches either in parallel (one subagent per worktree) or serially. The same per-story flow runs in each worktree.

For a standalone story (non-epic) the flow is the same minus the wave layer — a single worktree, a single per-story flow, no wave coordination.

### Per-story flow (`do-issue-solo`)

This is the core loop and is identical for epic-driven and standalone work:

1. **Re-verify the claim.** A late `blocked-by` propagation from a sibling ejection or an expired lease aborts the story before any push.
2. **Branch.** From `story_base` (the repo's default branch unless overridden) for an independent story; from a sibling branch when the story depends on a sibling whose PR is open but not yet merged (stacked PR pattern).
3. **Implement task by task.** Each task (or, under `implementer.grouping: grouped`, each run of consecutive tasks in one area; see [Project workflow settings](#project-workflow-settings)) goes to a fresh `agent-implementer` subagent, dispatched in the foreground: it runs `do-code`, verifies locally (lint, typecheck, tests), makes a conventional commit referencing the issue, **pushes immediately**, and returns a short structured result (status, commit, files, verification, anything unexpected). The story agent then logs the commit and checks the task off durably (`maverick tasks check`). Pushing per task is a durability checkpoint — if the machine dies between tasks, the work survives. Fixes take the same route: a BLOCKING security finding, a failed CI check or a red final verification goes to an implementer in `fix` mode with only the finding or the failing lines.

   The story agent's context is re-read on every call it makes, so it is kept for coordination. Measured on one project, story agents averaged about 230k tokens of context per call over 400–800 calls per story, and that context re-read was about two-thirds of all usage. Code, test output and fix iterations now stay in the implementer's short-lived context. Command output is written to a log under `.maverick/tmp/` and read back as the summary and the failures, never the whole log. Dispatch intervals for the workflow report are recorded automatically by the plugin's lifecycle hooks; the implementer closes the `do-code` interval it opened.
4. **Wrap up.** After the last task: the project's `pre_pr_commands`, if any, and full verification (the project's `gate_command`, if set), then two mandatory pre-push reviews (always run, no skip path):
   - **Documentation review** builds the diff and a candidate-doc shortlist in one deterministic step (`maverick docs shortlist`), then dispatches `agent-tech-docs-writer` in `update` mode — updating stale docs and creating new ones for new components. The shortlist combines words from the diff, `docs/` paths the issue cites, and the repo's own `docs.shortlist_commands` (for example a route → help-topic map), and is written to a per-worktree directory so parallel stories never collide. Docs that belong to someone else (`docs.owners`, e.g. product specs or accepted ADRs) are never edited by the writer: drift in them goes to the owner's agent, or to a labelled follow-up issue. "No changes required" is a valid outcome but is recorded explicitly, with an evidence note in the workflow report.
   - **Security review** dispatches `agent-security-reviewer`, a read-only agent with a fresh context, so the author never reviews their own work. It applies the project's security checklist from `docs/maverick/skills/`, runs `maverick checks run`, and reviews the changed code AND the code that could be impacted by it (callers, importers, dependents — bounded to one or two hops). Returns PASS / FINDINGS / BLOCKING. **BLOCKING halts the workflow** and routes the user back to implementation. After two BLOCKING rounds on the same file or mechanism, the agent stops point-patching: it switches that mechanism to a fail-closed design or ejects to a human. FINDINGS are folded into the PR description so the human reviewer and `agent-code-reviewer` see them; PASS is recorded as `Security review: no concerns.`
   - Then: stacked-PR retarget guard if applicable, final push, and a **bounded** CI wait (`maverick pr wait --checks --timeout 30m` — distinct exit codes for green, failed, and timed-out checks; no unbounded polling). The PR opens as a **draft**: GitHub refuses to merge a draft, so nobody can merge it while the agent is still gating it.

### Model routing per agent

A project can run each dispatched agent on a different model with an `agent_models` map in `.maverick/config.json` (or `~/.maverick/config.json`, which the repo file overrides by key):

```json
{
  "agent_models": {
    "agent-issue-analyst": "sonnet",
    "agent-github-issue-planner": "sonnet",
    "agent-tech-docs-writer": "sonnet"
  }
}
```

Before each dispatch the workflow runs `maverick agent-model <agent>` and passes a non-empty result as the dispatch's `model` override; an unrouted agent keeps its own pinned model or inherits the caller's. `inherit` removes a user-level route for one repo. Report rows for a routed agent record the routed model. The analyst, planner and docs writer run well on a cheaper model. Leave the reviewers and the implementer, whose work decides what merges, on the strongest one: `agent-code-reviewer` is pinned to a strong model for that reason, and a route overrides the pin.

### Turn caps, effort and project instructions per agent

Each agent's frontmatter sets `maxTurns`, and some set `effort` or `omitClaudeMd` (#186):

| Agent | `maxTurns` | `effort` | `omitClaudeMd` |
| --- | ---: | --- | --- |
| `agent-implementer` | 160 | default | no |
| `agent-issue-analyst` | 100 | default | no |
| `agent-security-reviewer` | 80 | default | no |
| `agent-tech-docs-writer` | 80 | `medium` | no |
| `agent-code-reviewer` | 60 | default | no |
| `agent-github-issue-planner` | 30 | `low` | yes |
| `agent-session-reviewer` | none | default | no |

The caps sit above the 99th percentile of turns observed over about 2,250 dispatches on one project, so they bound a runaway rather than cut off a long task. An agent that stops at its cap returns output marked partial; the workflows treat that as `status: failure`, never as done. For an implementer, the story agent checks the worktree for partial work and dispatches one fresh implementer for the remainder, or stops if that one hits the cap too. The planner starts without the project's `CLAUDE.md`, because the design comment and its skills carry most of what it needs. What it loses is the project's conventions for the issues it creates on the sub-issue path. Path-scoped rules still load when it reads matching files, so the workflows pass it any task or issue conventions the design relies on.

A project can override **`effort`** per agent with an `agent_effort` map beside `agent_models`, in the same files and with the same layering and `inherit` rule:

```json
{
  "agent_effort": {
    "agent-implementer": "xhigh",
    "agent-tech-docs-writer": "low"
  }
}
```

Levels are `low`, `medium`, `high`, `xhigh` and `max`. Before each dispatch the workflow runs `maverick agent-effort` and passes a listed level as the dispatch's `effort` parameter, which takes precedence over the frontmatter (the `CLAUDE_CODE_EFFORT_LEVEL` environment variable beats both).

**`maxTurns` and `omitClaudeMd` cannot be overridden per project.** A plugin's agent frontmatter is fixed when the plugin is built, and the Agent tool takes only `model` and `effort` per dispatch. A copy of an agent under another name in a project's `.claude/agents/` would not help, because the workflows dispatch Maverick's agents by their fixed names. A project that needs different values has to change the default in Maverick, for every project.

### Project workflow settings

How a story pushes, verifies, groups its implementers, merges and cleans up is configuration, not prose a project has to write over the skill (#185). Each choice is a key in `.maverick/config.json` (or `~/.maverick/config.json`, which the repo file overrides key by key). The default is the workflow as it was before the keys existed, so a project that sets none of them sees no change.

| Key | Default | Values | What it changes |
| --- | --- | --- | --- |
| `git_workflow.merge_method` | `squash` | `squash`, `merge`, `rebase` | The `gh pr merge --<method>` flag in Phase 10. |
| `git_workflow.auto_merge` | `true` | bool | `true`: enable auto-merge (`--auto`). `false`: merge directly once Phase 10 has confirmed the checks, for a repository with auto-merge switched off. |
| `git_workflow.app_approval` | `true` | bool | Whether the Maverick GitHub App approves the PR before the merge. |
| `git_workflow.merge_as` | `app` | `app`, `user` | Who merges: the Maverick GitHub App (`maverick gh-app gh -- pr merge`) or the session's own `gh` login (`gh pr merge`). Disabling auto-merge on eject uses the same identity. |
| `verification.per_task` | `hooks` | `hooks`, `targeted` | `hooks`: the implementer verifies per `mav-local-verification` and pushes through the full pre-push hooks. `targeted`: it runs only the checks for what the task touched, then pushes with `push_flags`; the full gate runs once, before the PR. |
| `verification.push_flags` | `[]` | list of `git push` flags | Flags for every push under `targeted`, e.g. `["--no-verify"]`. Only these are accepted: `--no-verify`, `-q`, `--quiet`, `-v`, `--verbose`, `--atomic`, `--follow-tags`, `--push-option=<value>` and `-o <value>` (a value of letters, digits, `_`, `.`, `-` and `=`). A single flag outside this list makes the whole `push_flags` list fall back to `[]`, with a warning. Ignored (with a warning) under `hooks`. |
| `verification.gate_command` | unset | shell string | The project's full verification, run after the last task and again before the PR if commits landed since it passed. Unset: "the full verification suite" per `mav-local-verification`. |
| `verification.gate_check_command` | unset | shell string | Run after the push and before `maverick pr ready` in Phase 10 (and by a coordinator before it merges a story PR). It must pass. |
| `verification.pre_pr_commands` | `[]` | list of shell strings | Project steps after the last task, before the gate, and again before the PR if commits landed since they ran: each one's findings go to a `fix`-mode implementer, or get a one-line reason in the PR body. |
| `implementer.grouping` | `per_task` | `per_task`, `grouped` | `grouped`: one implementer takes consecutive tasks in the same area, commits each with a subject ending `(#<issue>, task <n>)` and returns one result block per task attempted; one `fix` dispatch takes a security round's findings together. If a grouped implementer hits its turn cap, the story agent recovers the finished tasks from `git log` and re-dispatches the rest one task at a time. |
| `implementer.max_tasks` | `3` | 1–10 | The most tasks one grouped implementer takes. Read only under `grouped`. |
| `worktree.on_eject` | `keep` | `keep`, `destroy` | On eject, keep the worktree for the human, or destroy it (without force) once everything is committed and pushed. |

For example, a repository with auto-merge off, merge commits, no required approval and a single gate script:

```json
{
  "git_workflow": {
    "merge_method": "merge",
    "auto_merge": false,
    "app_approval": false,
    "merge_as": "user"
  },
  "verification": {
    "per_task": "targeted",
    "push_flags": ["--no-verify"],
    "gate_command": "node scripts/story-gate.mjs",
    "gate_check_command": "node scripts/story-gate.mjs --check"
  },
  "implementer": { "grouping": "grouped", "max_tasks": 3 },
  "worktree": { "on_eject": "destroy" }
}
```

`uv run maverick workflow-settings` prints every effective value, with `*` marking those that differ from the default; `--json` prints the same as nested JSON, and a dotted key (`maverick workflow-settings git_workflow.merge_method`) prints one value. `maverick preflight` lists them for `do-issue-solo`, `do-issue-guided` and `do-epic`, so a story's output shows what it ran under, and `do-issue-solo` records the changed ones as a report note. An invalid value is ignored with a warning and the default used; an unknown key in `verification`, `implementer` or `worktree` is reported. `maverick init` never writes these keys and keeps them when it re-runs.

Every `agent-implementer` dispatch, in `task` or `fix` mode, passes the grouping and verification values. An implementer dispatched without them reads them itself with `maverick workflow-settings` rather than assuming the defaults.

`do-issue-guided` reads only the `verification` keys: it implements inline and leaves the merge to a person. The commit trailer is not a setting: where a project asks for `Co-Authored-By`, the agents name the model they are running as, from their own system prompt.

**Trust.** `gate_command`, `gate_check_command` and `pre_pr_commands` are shell commands that an agent runs with your privileges. That is the same trust as the repository's own `Makefile` and scripts, which the agents already run: the commands come from the project config, which is reviewed and merged like any other change. Maverick's scope guard refuses agent edits to that file (it asks a human to approve one, and refuses outright in an autonomous run), so a story cannot plant or weaken a command for itself. **A reviewer of a pull request that changes these keys should read them as code**, as they would a change to a build script. Maverick itself never executes them; the story agent runs each as an ordinary Bash call, where the scope guard and the runtime's permission rules see it like any other command.

### Code review — binary gate

`agent-code-reviewer` — read-only, pinned to a strong model — runs in two stages against the open PR: **spec compliance** (does this implement what the issue actually asked for?) then **code quality** (correctness, test coverage of changed behaviour, scope discipline, maintainability). Security is explicitly *not* part of this gate — it is handled by the pre-push `do-cybersecurity-review` (Phase 7) and findings are already in the PR body by the time the agent reviews. The verdict is a machine-parsed marker line — `MAVERICK_VERDICT: PASS` or `MAVERICK_VERDICT: FAIL`, nothing in between — and a missing or ambiguous marker is treated as FAIL: the gate fails safe.

- **PASS** → the **auth-path gate** runs first: `maverick pr auth-scan` blocks the merge if the PR touches authentication surfaces or CI workflow definitions, ejecting to human review regardless of the verdict. On a clean scan, `maverick pr ready --expect-head <sha>` marks the PR ready, but only if its pushed head is the reviewed commit and every check on it passed. Then, by default, the Maverick GitHub App posts `gh pr review --approve` (via `maverick gh-app gh -- pr review`) and the PR auto-merges (`gh pr merge --auto --squash`), with a bounded `pr wait` for the merge to land. A project can skip the approval, merge directly instead of through auto-merge, choose the merge method, merge as the session's own login instead of the App, and run its own gate check before `pr ready` ([Project workflow settings](#project-workflow-settings)). The claim is released.
- **FAIL** → the PR is ejected: a `needs-human` label is applied to the issue and PR, the review is posted as a comment, auto-merge is turned off and the PR is marked ready (it now waits on a person), and the claim is released. The agent does **not** attempt to fix and retry.

**Draft means the agent's turn; ready means a person's (or the merge's).** Any push after the PR is marked ready — a fix, a conflict resolution, a base merge, a regenerated migration — first puts it back to draft and turns auto-merge off (`maverick pr ready --undo`), then goes back through CI and review. After marking ready, the agent waits for checks once more before approving, since a project's CI may skip drafts (it must then trigger on `ready_for_review`). Under `do-epic`, the coordinator never marks a story PR ready on the story's behalf.

**Follow-up issues are batched.** Low and informational reviewer notes the PR didn't fix go into one checklist issue per story. Only an unfixed medium-or-worse finding, or a defect in code the story didn't touch, gets its own issue, and the agent searches for an existing open issue before filing.

### Block propagation (epic path only)

When a story in an epic is ejected, `maverick bprop run` labels every transitive descendant in the DAG `blocked-by:#<ejected-story>` — the whole marker-write-walk-clear protocol is one idempotent, resumable command rather than an agent-executed graph walk. Any in-flight subagent working on a now-blocked story has its claim released and its work discarded — that work would have been built on a foundation that's not landing. A crash mid-walk leaves the `maverick-bprop` marker; re-running the command resumes exactly where the walk stopped.

### Termination

- **Standalone story:** PASS → merged → done. FAIL → ejected → done.
- **Epic:** the wave loop continues until every wave is resolved (every story either merged or ejected). If all remaining waves are blocked by ejections, the epic halts and reports blockers to the user.
- **Epic completion:** once every story is terminal, two epic-wide passes run against the merged result. `agent-security-reviewer` audits the whole codebase (per-story reviews only see code near their own diff) and each new critical or high finding becomes a `security-audit` issue. A docs sweep over the combined diff finds drift that built up across stories and opens one follow-up issue per doc owner.
- **Workflow report:** releasing a claim writes the story's report (`.maverick/reports/do-issue-solo-<N>.md`), so every exit path — merge, eject, halt, or the SessionEnd hook — leaves one. Its **Review gates** section shows, per gate, what was dispatched and the evidence the workflow recorded (verdict, files reviewed, docs updated), and flags a gate that ran without evidence. Rows carry the model the session actually ran on, which the plugin hooks detect from the runtime.

## Key Invariants

| Invariant                                              | Why it matters                                                                           |
| ------------------------------------------------------ | ---------------------------------------------------------------------------------------- |
| GitHub is the source of truth                          | Any instance can recover full state by reading the epic issue's comments and labels      |
| Lease + heartbeat with short TTL                       | Machine death is detected within minutes, not hours; another instance can take over      |
| Push after every task                                  | Work survives machine death at task granularity, not story granularity                   |
| Each task runs in a fresh implementer subagent         | The story agent's context stays small, so its hundreds of calls stay cheap               |
| Code review is binary and the only merge gate           | No silent low-quality merges; rejection routes to human, not back to the agent           |
| The verdict is a parsed marker, absent ⇒ FAIL          | The most consequential parse in the system cannot be gamed by persuasive prose           |
| A PR is a draft until the agent is done                | GitHub refuses to merge a draft, so a human can't merge a PR mid-gate                     |
| Auth-touching PRs never auto-merge                     | `pr auth-scan` enforces human review of auth and CI-definition changes mechanically       |
| Coordination and state live in CLI verbs, not prose    | Claims, resume, checklists, block walks, and waits are deterministic code with exit codes |
| Block propagation is idempotent and resumable          | A crash mid-walk leaves a marker; the next instance resumes the walk without duplication |
| Re-verify claim and block label before each push       | Late-arriving block propagations are honoured without orphaning a doomed branch          |
