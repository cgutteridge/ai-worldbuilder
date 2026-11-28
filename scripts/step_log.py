#!/usr/bin/env python3
"""Configure step-log detail or record lifecycle events for an explicit world."""
from script_env import ensure_import_paths

ensure_import_paths()

import argparse
import sys

from step_log import lifecycle_main
from step_log_audit import level_main


def main(argv=None):
    """Dispatch the explicit-world level command or existing lifecycle commands."""
    argv = list(sys.argv[1:] if argv is None else argv)
    scope = argparse.ArgumentParser(add_help=False)
    scope.add_argument('--world')
    _, remaining = scope.parse_known_args(argv)
    command = level_main if remaining and remaining[0] == 'level' else lifecycle_main
    return command(argv)

if __name__ == '__main__':
    raise SystemExit(main())
