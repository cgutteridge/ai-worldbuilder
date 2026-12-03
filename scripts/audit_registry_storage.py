#!/usr/bin/env python3
"""Read-only registry storage audit; advisory budgets never change the exit status."""
from __future__ import annotations

import json
import sys

from script_env import add_world_arg, activate_world_from_args, make_parser
from registry_storage import MIB, StorageBudgets, audit_storage


def main(argv=None) -> int:
    """Print a bounded summary or a complete JSON report; refuse unreadable input."""
    parser = make_parser(__doc__)
    add_world_arg(parser)
    parser.add_argument('--json', action='store_true', help='emit full machine-readable report')
    parser.add_argument('--registry-mib', type=float, default=1024)
    parser.add_argument('--history-mib-per-cell', type=float, default=0.5,
                        help='journal plus blobs per registered cell')
    parser.add_argument('--screenshot-mib', type=float, default=1)
    parser.add_argument('--screenshot-width', type=int, default=1600)
    parser.add_argument('--screenshot-height', type=int, default=1000)
    args = parser.parse_args(argv)
    try:
        budgets = StorageBudgets(args.registry_mib * MIB, args.history_mib_per_cell * MIB,
                                 args.screenshot_mib * MIB, args.screenshot_width,
                                 args.screenshot_height)
        root = activate_world_from_args(args)
        report = audit_storage(root, budgets)
    except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
        print(f'audit_registry_storage: {exc}', file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, sort_keys=True, indent=2))
        return 0
    print(f"Registry storage: {report['total']['bytes'] / MIB:.2f} MiB "
          f"({report['total']['files']} files; logical bytes)")
    for name, row in report['components'].items():
        print(f"  {name}: {row['bytes'] / MIB:.3f} MiB ({row['files']} files)")
    journal = report['journal']
    print(f"Registered cells: {journal['registered_cells']}; "
          f"build attempts: {journal['build_attempts']}; "
          f"landed: {journal['landed_build_attempts']}; unfinished: {journal['unfinished_entries']}")
    for name, value in report['rates'].items():
        print(f"  {name}: {value:.2f}" if value is not None else f'  {name}: n/a')
    for name, row in journal['by_pass'].items():
        print(f"  pass {name}: {row['entries']} begins; {row['line_bytes']} line bytes; "
              f"{row['metadata_bytes_estimate']} estimated metadata bytes")
        for field, values in sorted(row['fields'].items(),
                                    key=lambda pair: -pair[1]['value_bytes_estimate'])[:5]:
            print(f"    {field}: {values['value_bytes_estimate']} estimated value bytes; "
                  f"{values['items']} items")
    blobs = report['blobs']
    print(f"Blob references: plan={blobs['plan_references']} prior={blobs['prior_references']}; "
          f"missing IDs={len(blobs['missing_ids'])}; directly unreferenced="
          f"{len(blobs['directly_unreferenced_files'])} files / "
          f"{blobs['directly_unreferenced_bytes']} bytes (not deletion candidates)")
    print(f"Missing issue image links: {len(report['image_links']['missing_paths'])}")
    print(f"Advisory warnings: {len(report['warnings'])} (nonblocking)")
    for warning in report['warnings'][:10]:
        print(f'  {warning}')
    if len(report['warnings']) > 10:
        print('  Additional warnings and all image dimensions/bytes: use --json')
    print('Exclusions: ' + '; '.join(report['exclusions']))
    print(f"Excluded entries: {len(report['excluded_entries'])}; "
          'metadata field sizes are estimates, not additive disk totals.')
    print(report['snapshot'])
    print(report['retention'])
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
