"""CLI handler for `maverick workflow-settings` (#185).

Prints every effective workflow setting once, so a story agent looks them
up at the start of a story instead of once per key. With a dotted key it
prints that one value (an empty line for an unset command), for a skill
that needs it inline. Exit 2 for an unknown key.
"""

from __future__ import annotations

import json
import sys
from argparse import Namespace

from maverick.workflow_settings import (
    format_value,
    lookup,
    read_workflow_settings,
    render_lines,
    setting_keys,
)


def main(args: Namespace) -> int:
    settings = read_workflow_settings()
    if args.key:
        try:
            value = lookup(settings, args.key)
        except KeyError:
            print(
                f"unknown workflow setting {args.key!r}; known: {', '.join(setting_keys())}",
                file=sys.stderr,
            )
            return 2
        print(json.dumps({args.key: value}) if args.json else format_value(value))
        return 0
    if args.json:
        print(json.dumps(settings, indent=2))
    else:
        print("\n".join(render_lines(settings)))
    return 0
