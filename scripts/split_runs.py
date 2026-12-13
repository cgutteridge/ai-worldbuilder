#!/usr/bin/env python3
"""Report touching non-house runs built one plan at a time, with a regroup proposal (#567).

Read-only: no plan is recorded, no spec written, no block placed.
Implementation: ``lib/journal/split_runs.py``.

    python3 scripts/split_runs.py --world <name> [--cell tx,tz] [--json]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if __name__ == "__main__":
    tool = Path(__file__).resolve().parent.parent
    if str(tool) not in sys.path:
        sys.path.insert(0, str(tool))
    import script_env

    script_env.ensure_import_paths()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--world', required=True, help='world directory under worlds/')
    parser.add_argument('--cell', help='only runs with a building in this cell (tx,tz)')
    parser.add_argument('--json', action='store_true', help='print the result as JSON')
    args = parser.parse_args()
    from active_world import set_world

    set_world(args.world)
    import cellmath
    from split_runs import format_report, scan_world

    result = scan_world(cellmath.parse_cell(args.cell) if args.cell else None)
    print(json.dumps(result, indent=1) if args.json else format_report(result))
