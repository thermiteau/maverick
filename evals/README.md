# Plugin evals

`claude plugin eval` cases for the plugin, run by the `Plugin evals` workflow on a change to the built plugin. Each case directory holds `case.yaml`, `prompt.md` (frontmatter: `max_turns`, `timeout_seconds`, `allowed_tools`), `scaffold.sh` and `graders/`.

Set `max_turns` for the behaviour the case demands, not the shortest path: a case that enforces one command per check (run the tests to a log, read it, then push separately) needs room for each of those calls. A run that stops at its cap shows up in the workflow's "Flag runs at the turn cap" step (turns against `max_turns`, with a warning within one turn of the cap); read it as a budget problem, not a behaviour failure.

For any run that did not pass, the "Print failed runs' transcripts" step prints its tool calls, the start of each result and the final text to the job log (`evals/print_traces.py`, from traces kept by `--keep-temp`); traces are never uploaded with the artifact.
