#!/usr/bin/env python3
"""Print a read-only audit of the explicitly selected world's step logs."""
from __future__ import annotations

import argparse
import json

from script_env import activate_world_from_args, add_world_arg, ensure_import_paths
ensure_import_paths()
from step_log_report import build_report, markdown_report


def main(argv=None):
    """Require --world and emit JSON or Markdown to stdout; never write logs."""
    parser = argparse.ArgumentParser(description=__doc__)
    add_world_arg(parser)
    parser.add_argument('--format', choices=('json', 'markdown'), default='markdown')
    args = parser.parse_args(argv)
    report = build_report(activate_world_from_args(args))
    print(json.dumps(report, indent=2, sort_keys=True) if args.format == 'json' else markdown_report(report), end='\n' if args.format == 'json' else '')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
