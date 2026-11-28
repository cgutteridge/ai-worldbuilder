#!/usr/bin/env python3
"""Record a step-log lifecycle event for an explicitly selected world."""
from script_env import ensure_import_paths

ensure_import_paths()

from step_log import lifecycle_main

if __name__ == '__main__':
    raise SystemExit(lifecycle_main())
