#!/usr/bin/env python3
"""Roof level either side of each shared wall: is a touching run one building or several (#567).

Read-only: reads footprints and the cached lidar, writes nothing. Pass the way ids of the buildings or a
feature spec whose ``ways`` name them. Implementation: ``lib/builds/wall_levels.py``.

    python3 scripts/wall_levels.py --world <name> --ways 122706797 122706815 ...
    python3 scripts/wall_levels.py --world <name> --spec worlds/<name>/site/builds/w113615216.json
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
    script_env.add_world_arg(parser)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--ways', nargs='+', help='buildings: w123 (way), r123 (relation) or a bare id as a spec writes it')
    group.add_argument('--spec', help='feature spec path (its ways are measured)')
    parser.add_argument('--json', action='store_true', help='print the measured pairs as JSON')
    args = parser.parse_args()
    script_env.activate_world_from_args(args)
    from osm_footprints import OSMIndex
    from wall_levels import lidar_rise, report_lines, wall_steps

    from coverage import osm_ref
    if args.spec:
        tokens = [str(w) for w in json.loads(Path(args.spec).read_text())['ways']]
    else:
        tokens = [str(w) for w in args.ways]
    refs = {t for t in tokens if t[:1] in 'wr' and t[1:].isdigit()}
    bare = {t for t in tokens if t.isdigit()}
    index = OSMIndex(read_only=True)
    cells: dict[str, set] = {}
    names: dict[str, str] = {}
    for (x, z), i in index.cells().items():
        props = index.buildings[i][1]
        ref = osm_ref(props)
        if ref in refs or str(props.get('osm_way_id') or props.get('osm_id')) in bare:
            cells.setdefault(ref, set()).add((x, z))
            names[ref] = props.get('name') or props.get('shop') or props.get('building') or ''
    found = {r[1:] for r in cells}
    missing = sorted(t for t in tokens if t.lstrip('wr') not in found)
    if missing:
        print('wall levels: no footprint found for ' + ', '.join(missing), file=sys.stderr)
    if len(cells) < 2:
        raise SystemExit(f'wall levels: found footprints for {len(cells)} of {len(tokens)} buildings; need two')
    steps = wall_steps(cells, lidar_rise(cells))
    print(json.dumps(steps, indent=1) if args.json else '\n'.join(report_lines(steps, names)) or
          'no touching pair with a measurable strip')
