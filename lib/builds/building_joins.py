"""Building floor and door join pins shared by feature builders (#614).

``level`` is the integer Y of the supporting floor/sill block, not the air
above it. ``building`` is the map way id in the receiving spec's ``ways``.
Outgoing ``building_join_pins`` live on neighbour specs and journal metadata;
incoming ``join_pins`` may also be recorded directly on the building spec.
"""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path


def validate(rows, *, neighbour=None, buildings=None, conflicts=True) -> list:
    """Validate and copy pins, refusing ambiguous levels at a shared column."""
    if not isinstance(rows, list):
        raise ValueError('building join pins must be a list')
    out, held = [], {}
    for raw in rows:
        if not isinstance(raw, dict):
            raise ValueError('building join pin must be an object')
        row = deepcopy(raw)
        for key in ('neighbour', 'building'):
            if not isinstance(row.get(key), str) or not row[key].strip():
                raise ValueError(f'building join pin needs {key}')
        if neighbour is not None and row['neighbour'] != neighbour:
            raise ValueError('building join pin neighbour must name its recording feature')
        if buildings is not None and row['building'] not in buildings:
            raise ValueError(f"building join pin names unknown building {row['building']}")
        if row.get('kind') not in ('floor', 'door'):
            raise ValueError('building join pin kind must be floor or door')
        if isinstance(row.get('level'), bool) or not isinstance(row.get('level'), int):
            raise ValueError('building join pin level must be an integer floor/sill block Y')
        cols = row.get('columns')
        if not isinstance(cols, list) or not cols or any(
                not isinstance(c, (list, tuple)) or len(c) != 2
                or any(isinstance(v, bool) or not isinstance(v, int) for v in c) for c in cols):
            raise ValueError('building join pin needs nonempty integer x, z columns')
        row['columns'] = [list(c) for c in sorted({tuple(c) for c in cols})]
        for col in row['columns']:
            key = row['building'], row['kind'], tuple(col)
            old = held.get(key)
            if conflicts and old is not None and old['level'] != row['level']:
                raise ValueError(f"building {row['building']} {row['kind']} pin at {col}: "
                                 f"{old['neighbour']} requires {old['level']}, "
                                 f"{row['neighbour']} requires {row['level']}")
            held[key] = row
        if row not in out:
            out.append(row)
    return out


def _history(reg) -> dict:
    history = {}
    if reg is not None:
        for entry in reg.entries():
            if entry.kind == 'build' and entry.pass_ == 'feature':
                history.setdefault(entry.plan, []).append(entry)
    return history


def recorded(spec, root, reg) -> list:
    """Read pins for these ways, preferring live journal facts over saved plans.

    An unbuilt saved neighbour supplies a pin and a readiness dependency. Once
    every build of that neighbour is undone, none of its saved or copied pins
    applies. A later live build replaces its earlier pin set, including removal.
    """
    ways = set(spec['ways'])
    history = _history(reg)
    sources, saved = {}, {}
    for path in sorted((Path(root) / 'site' / 'builds').glob('*.json')):
        raw = json.loads(path.read_text())
        if not isinstance(raw, dict):
            continue
        name = raw.get('name')
        saved[name] = raw
        entries = history.get(name, ())
        if entries and all(e.undone or e.status == 'abandoned' for e in entries):
            continue
        if 'building_join_pins' in raw:
            sources[name] = validate(raw['building_join_pins'], neighbour=name)
        elif raw.get('kind') == 'station':
            from station_feature import building_pins
            rows = [{'id': r['member'], 'join': r} for r in raw.get('split', ())
                    if r.get('kind') == 'building']
            sources[name] = building_pins(raw, {'buildings': rows})
    for name, entries in history.items():
        active = [e for e in entries if not e.undone and e.status != 'abandoned']
        if not active:
            sources[name] = []
        elif active[-1].status == 'landed':
            meta = active[-1].meta
            if 'building_join_pins' in meta:
                sources[name] = validate(list(meta['building_join_pins']), neighbour=name)
            elif meta.get('kind') == 'station' and name in saved:
                from station_feature import building_pins
                rows = [{'id': r['member'], 'join': r} for r in meta.get('joins', ())
                        if r.get('kind') == 'floor']
                sources[name] = building_pins(saved[name], {'buildings': rows})
    rows = [r for pins in sources.values() for r in pins if r['building'] in ways]
    for row in validate(spec.get('join_pins', []), buildings=ways, conflicts=False):
        entries = history.get(row['neighbour'], ())
        if entries and all(e.undone or e.status == 'abandoned' for e in entries):
            continue
        # A copied pin must not resurrect a join removed by a newer live build.
        active = [e for e in entries if not e.undone and e.status == 'landed']
        if active and 'building_join_pins' in active[-1].meta:
            continue
        rows.append(row)
    return validate(rows, buildings=ways)


def apply_recorded(spec, root, reg) -> None:
    """Put the :func:`recorded` pins on a spec before it is planned."""
    incoming = recorded(spec, root, reg)
    if incoming or 'join_pins' in spec:
        spec['join_pins'] = incoming


def require_ready(spec, reg) -> None:
    """Wait for the recording neighbours, unless build_alone gives a reason."""
    if spec.get('build_alone') or not spec.get('join_pins'):
        return
    from crossing_feature import NotReady
    history = _history(reg)
    missing = []
    for name in sorted({r['neighbour'] for r in spec['join_pins']}):
        entries = history.get(name, ())
        if entries and all(e.undone or e.status == 'abandoned' for e in entries):
            continue
        active = [e for e in entries if not e.undone and e.status != 'abandoned']
        if not active or active[-1].status != 'landed':
            missing.append(name)
    if missing:
        raise NotReady('not ready: neighbouring features missing (' + ', '.join(missing)
                       + '); build them first or set build_alone with a reason')


def check_plan(builder, *, doors=False) -> None:
    """Refuse mismatched floors or final door leaves before any live write."""
    by_label = {f.no: f for f in builder.features if not f.volume_of}
    for row in builder.spec.get('join_pins', ()):
        if (row['kind'] == 'door') != doors:
            continue
        feature = by_label.get(builder.spec['ways'][row['building']])
        if feature is None:
            raise ValueError(f"{row['neighbour']}: pinned building {row['building']} is missing from the plan")
        for col in map(tuple, row['columns']):
            if col not in feature.cells:
                raise ValueError(f"{row['neighbour']}: {row['kind']} pin column {col} "
                                 f"is outside building {row['building']}")
            if doors:
                levels = [y - 1 for (x, y, z), state in builder.p.cells.items()
                          if (x, z) == col and '_door[' in state and 'half=lower' in state]
                actual = levels[0] if len(levels) == 1 else None
            else:
                actual = builder._column_floor(feature, col)
            if actual != row['level']:
                difference = f'{actual - row["level"]:+d}' if actual is not None else 'missing door'
                raise ValueError(f"building {row['building']} {row['kind']} at {col}: planned {actual}, "
                                 f"{row['neighbour']} pins {row['level']} (difference {difference})")
