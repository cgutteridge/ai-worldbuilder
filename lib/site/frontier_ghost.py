"""Preview pending frontier terrain, then explicitly run a bounded, separately logged fill."""
from __future__ import annotations

import argparse
import json
import shlex

import numpy as np


def preview_frontier(registry, *, cells=None, heights_fn=None):
    """Estimate missing terrain from cached height grids without allocating voxel plans.

    Estimates include the solid fill and coloured top, before ownership filtering.
    Missing local lidar stays unknown; preview never downloads it or writes blocks.
    """
    import cellmath
    from lidar_ghost import FILL_BOTTOM
    from lidar_provider import default_heights
    rows = []
    size = registry.cell_size or cellmath.cell_size()
    for cell in registry.pending_ghost_cells(cells):
        x, z = cell[0] * size, cell[1] * size
        row = {'cell': list(cell), 'estimated_blocks': None}
        try:
            data = (heights_fn or default_heights)(x, z, x + size - 1, z + size - 1)
            ground = np.asarray(data['ground_y'])
            if ground.shape != (size, size) or not np.isfinite(ground).all():
                raise ValueError('invalid cached terrain height grid')
            row['estimated_blocks'] = int(np.maximum(0, np.trunc(ground) - FILL_BOTTOM + 1).sum())
        except (LookupError, OSError, ValueError, RuntimeError, ImportError) as exc:
            row['estimate_unavailable'] = str(exc)
        rows.append(row)
    known = sum(r['estimated_blocks'] for r in rows if r['estimated_blocks'] is not None)
    unknown = sum(r['estimated_blocks'] is None for r in rows)
    world = registry.root.name
    argv = ['python3', '-u', 'scripts/frontier_ghost.py', '--world', world, 'apply',
            '--max-cells', str(max(1, len(rows)))]
    for row in rows:
        argv += ['--cell=' + ','.join(map(str, row['cell']))]
    command = shlex.join(argv) if rows else None
    return {'cells': rows, 'cell_count': len(rows), 'estimated_blocks': None if unknown else known,
            'known_estimated_blocks': known, 'unknown_cells': unknown,
            'estimate_basis': 'cached terrain columns before ownership filtering', 'command': command}


def format_preview(preview):
    """One announcement including every pending cell and an explicit execution command."""
    cells = ', '.join(','.join(map(str, r['cell'])) for r in preview['cells']) or '(none)'
    estimate = (str(preview['estimated_blocks']) if not preview['unknown_cells'] else
                f"{preview['known_estimated_blocks']} known; {preview['unknown_cells']} cells unknown")
    command = (f" Run under the world lock: {preview['command']}" if preview['command'] else '')
    return (f"frontier ghost pending: {preview['cell_count']} cells [{cells}]; estimated blocks: {estimate}. "
            f"No ghost blocks written.{command}")


def apply_frontier(registry, writer, preview, *, max_cells=4):
    """Execute only the preview snapshot; each cell gets its own step id and readback.

    The caller owns the normal world lock and live identity gates. A failed or
    skipped cell stops execution; no automatic retries or expansion beyond the snapshot.
    """
    from lidar_ghost import ensure_cells
    from step_log import script_run
    import cellmath
    targets = [tuple(r['cell']) for r in preview['cells']]
    if max_cells < 1 or len(targets) > max_cells:
        raise SystemExit(f'frontier ghost scope is {len(targets)} cells; limit is {max_cells}; '
                         'review the preview and set --max-cells explicitly')
    reports = []
    for n, cell in enumerate(targets, 1):
        print(f'frontier ghost step {n}/{len(targets)}: {cell[0]},{cell[1]}', flush=True)
        with script_run('frontier_ghost.py', ['apply', *cellmath.cell_option(cell).split()],
                        root=registry.root, cell=f'{cell[0]},{cell[1]}',
                        action='frontier-ghost') as run:
            if run is not None:
                run.row['extra_work'] = 'frontier ghost ground'
            result = ensure_cells(registry, [cell], apply=writer)
            reports.extend(result)
            if any(r.get('skipped') or r.get('statuses') != ['landed'] for r in result):
                raise SystemExit(f'frontier ghost stopped at {cell}: {result}')
    return reports


def main(argv=None):
    """Read-only preview by default; explicit apply is bounded and owns no implicit lock."""
    import cellmath
    import cell_registry
    from lidar_ghost import _session, ring_from_env
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('preview', 'apply'), nargs='?', default='preview')
    parser.add_argument('--cell', action='append', help='restrict to this pending cell (repeatable)')
    parser.add_argument('--max-cells', type=int, default=4, help='explicit apply limit (default 4)')
    args = parser.parse_args(argv)
    scope = [cellmath.parse_cell(c) for c in args.cell] if args.cell else None
    # Preview uses a view registry. Apply rechecks under the caller-held world lock.
    if args.action == 'preview':
        reg = cell_registry.open_registry(ghosts=None, ring=ring_from_env(), build_policy=None)
        print(json.dumps(preview_frontier(reg, cells=scope), indent=2))
        return 0
    reg, writer = _session(False, None, ring_from_env())
    preview = preview_frontier(reg, cells=scope)
    print(format_preview(preview), flush=True)
    reports = apply_frontier(reg, writer, preview, max_cells=args.max_cells)
    print(json.dumps({'preview': preview, 'reports': reports}, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
