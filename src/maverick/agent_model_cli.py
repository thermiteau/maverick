"""CLI handlers for `maverick agent-model` (#181) and `maverick agent-effort` (#186).

`agent-model` prints the model a workflow should dispatch an agent on, from
the ``agent_models`` map in ``.maverick/config.json`` (repo) merged over
``~/.maverick/config.json`` (user). `agent-effort` prints the effort level
from the neighbouring ``agent_effort`` map, the same way. Workflow skills
call them before each dispatch and pass a non-empty result as the
dispatch's ``model`` / ``effort`` parameter. An empty line means "no
route": dispatch without an override, so the agent keeps its own
frontmatter value or inherits the caller's.
"""

from __future__ import annotations

import json
from argparse import Namespace

from maverick.config import read_agent_effort, read_agent_models


def _print(routes: dict[str, str], args: Namespace) -> int:
    if args.agent:
        value = routes.get(args.agent, "")
        print(json.dumps({args.agent: value or None}) if args.json else value)
        return 0
    if args.json:
        print(json.dumps(routes, indent=2, sort_keys=True))
    else:
        for agent in sorted(routes):
            print(f"{agent}\t{routes[agent]}")
    return 0


def main(args: Namespace) -> int:
    return _print(read_agent_models(), args)


def effort_main(args: Namespace) -> int:
    return _print(read_agent_effort(), args)
