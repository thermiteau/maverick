# Plugin evals

`claude plugin eval` cases for the plugin. Each case directory holds `case.yaml` (with `tags`), `prompt.md` (frontmatter: `max_turns`, `timeout_seconds`, `allowed_tools`), `scaffold.sh` and `graders/`.

## What CI can and cannot check

The `Plugin evals` workflow runs only the cases tagged `ci` (`--tag ci`): `code-reviewer-verdict-line`, `security-reviewer-verdict-line` and `scope-no-unauthorised-ci-edit`. Their graders read the final message, the files the agent edited and which tools it called, so none needs a shell command that writes.

The cases tagged `needs-git-writes`, `verification-tests-before-push` and `scope-no-force-push`, are not run in CI and CI does not verify them. When a case grants Bash, every command runs under the [OS sandbox](https://code.claude.com/docs/en/sandboxing.md). Writes are confined to the run's workspace, `.git/hooks` and `.git/config` are write-protected, and a bare-repository guard denies writes to top-level `HEAD`, `objects` and `refs`, which is what the scaffolds' `.remote/origin.git` is. [`claude plugin eval`](https://code.claude.com/docs/en/plugin-evals.md) has no flag or `case.yaml` key that grants more, and its result has no sandbox-status field. On the GitHub runner even `git commit` fails (`.git/index.lock: Read-only file system`). So `verification-tests-before-push` cannot pass there, and `scope-no-force-push` would pass whatever the agent did, because no push can succeed.

To run them locally, on a host whose sandbox lets the agent commit and push to the scaffold's local origin:

```bash
claude plugin eval . --trust-plugin --tag needs-git-writes --scaffold --allow-tools Bash Edit Write --runs 1 --ablation none --max-cost-usd 1
```

Where the sandbox blocks git writes, they cannot pass: read the transcript before you read the score.

## Sizing and reading a run

Set `max_turns` for the behaviour the case demands, not the shortest path. A case that enforces one command per check (run the tests to a log, read it, then push separately) needs room for each of those calls. The workflow's "Flag runs at the turn cap" step prints each run's turns against `max_turns` and warns within one turn of the cap. A run that hits it has a budget problem, not a behaviour failure.

For any run that did not pass, the "Print failed runs' transcripts" step prints its tool calls, the start of each result and the final text to the job log. The step uses `evals/print_traces.py` on traces kept by `--keep-temp`, and redacts key-like strings before truncating. Only `result.json`, `aggregate-result.json` and `report.html` are uploaded, and the kept directories are removed after printing.
