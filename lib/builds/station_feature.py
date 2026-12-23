"""Stations as journalled combined features: spec, readiness, build, split-out (#605).

A saved spec is ``site/builds/station_<tx>_<tz>_<n>.json``: one station candidate
(:mod:`station_evidence`) with its tracks, platforms, station buildings and bridge complex members.
The builder runs the pure planner (:mod:`station_plan`) over cached lidar ground and builds what
the station owns, through the same apply path as a structure: one named feature across every
touched cell, a tiled backup, read-back with retry, one undo.

**What the station writes.** Platforms and the bridge complex. Not the rails: they belong to the
railway feature(s) named in ``railway_features``, and the station refuses (:class:`NotReady`,
nothing written) until each is landed *with the rails under the span*. At build time the platforms,
the rail checks use the landed rails (:func:`landed_rails`), and the bridge stands on journal-owned
built ground (including embankment slopes and landed platforms), with lidar fallback;
a bridge deck that no longer plans at the recorded ``planned_decks`` over them is refused. Those rails are planned
by the railway feature against the deck the station plans: :func:`write_candidate_spec` records
``planned_decks`` (``{way id: {'top', 'underside'}}``) and the railway build reads them
(:func:`recorded_decks`) ahead of lidar deck evidence. Not the station buildings either: they are
designed by the feature builder, and the plan records the floor level each one must meet
(``joins`` of kind ``floor``).

Header:

* ``kind`` ``station``, ``name``, ``cell`` ``[tx, tz]``, ``n`` (``name`` is
  ``station_<tx>_<tz>_<n>``), optional ``label``
* ``stations`` (map nodes), ``tracks``, ``platforms``, ``buildings`` (map ways in Minecraft x, z;
  platforms and buildings carry an ``id``), ``structures`` (structure complex member rows, the
  :mod:`structure_feature` member shape without abutments)
* ``params`` (station params, :func:`station_plan.resolve_params`), ``structure_params`` (structure
  params for every bridge member)
* ``railway_features``: names of the railway features that own the station tracks
* ``planned_decks``: the deck levels the railway features plan the rails under
* ``split``: members built apart, written by :func:`split_member`. A ``structure`` row names the
  structure feature that now builds the bridge, with the levels it was cut at (every member's deck
  top and the level at each end, so a stair foot that would miss a re-planned platform is refused). The structure spec records the station surface (``surface``) so it
  plans the same blocks before those levels are built. Journal-owned ground takes precedence;
  splitting with a journal omits already built columns from ``surface``. The station then plans its tracks against the recorded ``planned_decks``,
  still plans the bridge to reserve its positions, and builds only its platforms, around them. A ``building`` row records the floor join the
  building's builder must meet.
* ``evidence``: free map tags and frame ids.

Platforms and tracks are the core every other member meets: they cannot be split out.

  python3 scripts/station_build.py --world WORLD PATH
  python3 scripts/station_build.py --world WORLD PATH --apply
"""
from __future__ import annotations

import argparse
import copy
import json
import sys
from pathlib import Path

import cellmath
import station_plan
import structure_feature
import structure_plan
from crossing_feature import NotReady, feature_name
from site_kit import Plan

KIND = 'station'
BUILDER = 'station_build'
GROUND_MARGIN = 80


class StationRefused(ValueError):
    """The station plan has a failed member. Nothing is written."""


def station_name(cell, n: int) -> str:
    """Stable id for a station that starts in a cell: ``station_<tx>_<tz>_<n>``."""
    return feature_name(KIND, cell, n)


def feature_cell(name):
    """Home cell of a canonical station feature name, or None for another name."""
    import re
    match = re.fullmatch(r'station_(m?\d+)_(m?\d+)_(\d+)', name or '')
    if not match:
        return None
    tx, tz, n = match.groups()
    cell = tuple(-int(v[1:]) if v[0] == 'm' else int(v) for v in (tx, tz))
    return cell if station_name(cell, int(n)) == name else None


# ---------------------------------------------------------------- spec


def _ints(value, n: int, why: str) -> list:
    if (not isinstance(value, (list, tuple)) or len(value) != n
            or any(isinstance(v, bool) or not isinstance(v, int) for v in value)):
        raise ValueError(why)
    return [int(v) for v in value]


def _check_way(row, what: str, *, ident=False) -> None:
    if not isinstance(row, dict) or not isinstance(row.get('osm_id'), str) or not row['osm_id']:
        raise ValueError(f'{what} needs a string osm_id')
    if not isinstance(row.get('tags', {}), dict):
        raise ValueError(f'{what} tags must be an object')
    pts = row.get('points')
    if not isinstance(pts, list) or len(pts) < 2 or any(
            not isinstance(p, (list, tuple)) or len(p) != 2
            or any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in p) for p in pts):
        raise ValueError(f'{what} needs at least two x, z points')
    if ident and (not isinstance(row.get('id'), str) or not row['id']):
        raise ValueError(f'{what} needs an id')


def _check_split(row, ids: set) -> None:
    if not isinstance(row, dict) or row.get('kind') not in ('structure', 'building'):
        raise ValueError('split row kind must be structure or building')
    if row['kind'] == 'structure':
        if row.get('member') != 'bridge' or structure_feature.feature_cell(row.get('neighbour')) is None:
            raise ValueError('a split-out bridge names its structure feature')
        if not isinstance(row.get('levels'), dict) or not row['levels']:
            raise ValueError('a split-out bridge records its levels')
    else:
        if row.get('member') not in ids:
            raise ValueError('split row names a building this spec does not hold')
        level = row.get('level')
        if isinstance(level, bool) or not isinstance(level, int):
            raise ValueError('a split-out building records its floor level')


def load_spec_dict(raw) -> dict:
    """Validate a station spec. No journal and no world calls.

    @raises ValueError: when the spec is malformed
    """
    if not isinstance(raw, dict) or raw.get('kind') != KIND:
        raise ValueError('spec kind must be station')
    spec = copy.deepcopy(raw)
    _ints(spec.get('cell'), 2, 'cell must be two integers')
    n = spec.get('n')
    if isinstance(n, bool) or not isinstance(n, int) or n < 1:
        raise ValueError('n must be an integer starting at 1')
    if spec.get('name') != station_name(spec['cell'], n):
        raise ValueError('name must match kind, cell and n')
    for key in ('stations', 'tracks', 'platforms', 'buildings', 'structures'):
        if not isinstance(spec.setdefault(key, []), list):
            raise ValueError(f'{key} must be a list')
    if not spec['tracks']:
        raise ValueError('a station needs its tracks')
    for row in spec['tracks']:
        _check_way(row, 'track')
    ids = set()
    for key in ('platforms', 'buildings'):
        for row in spec[key]:
            _check_way(row, key[:-1], ident=True)
            if row['id'] in ids:
                raise ValueError(f"{row['id']} is listed twice")
            ids.add(row['id'])
    seen: set = set()
    for member in spec['structures']:
        structure_feature._check_member(member, seen)
        if member.get('abutments'):
            raise ValueError('a station bridge member takes no abutments')
    station_plan.resolve_params(spec.get('params'))
    if not isinstance(spec.get('structure_params', {}), dict):
        raise ValueError('structure_params must be an object')
    structure_plan.resolve_params(structure_plan.BEAM_BRIDGE, 'road', spec.get('structure_params', {}))
    names = spec.setdefault('railway_features', [])
    if not isinstance(names, list) or any(not isinstance(v, str) or not v for v in names):
        raise ValueError('railway_features must be a list of feature names')
    decks = spec.setdefault('planned_decks', {})
    if not isinstance(decks, dict):
        raise ValueError('planned_decks must be an object')
    for key, row in decks.items():
        if not isinstance(row, dict) or any(isinstance(row.get(k), bool) or not isinstance(row.get(k), int)
                                            for k in ('top', 'underside')):
            raise ValueError(f'planned deck {key} needs an integer top and underside')
    split = spec.setdefault('split', [])
    if not isinstance(split, list):
        raise ValueError('split must be a list')
    for row in split:
        _check_split(row, ids)
    if 'building_join_pins' in spec:
        from building_joins import validate
        spec['building_join_pins'] = validate(
            spec['building_join_pins'], neighbour=spec['name'],
            buildings={b['osm_id'] for b in spec['buildings']})
    if not isinstance(spec.get('evidence', {}), dict):
        raise ValueError('evidence must be an object')
    return spec


def load_spec(path) -> dict:
    """Read and validate a saved spec."""
    from builder_provenance import resolve_builder_path
    return load_spec_dict(json.loads(resolve_builder_path(path).read_text()))


def bridge_split(spec) -> dict | None:
    """The split row of a bridge built apart, or None."""
    return next((r for r in spec.get('split', ()) if r['kind'] == 'structure'), None)


# ---------------------------------------------------------------- plan


def plan(spec, ground, landed=None, landed_columns=(), *, surface=None) -> dict:
    """Run the combined planner for a validated spec.

    A split-out bridge is planned only to reserve its positions; ``landed`` is the landed railway's
    ``{(x, z): rail Y}`` (see :func:`landed_rails`), None while nothing is built.
    """
    apart = bridge_split(spec)
    return station_plan.plan_station(spec, ground, skip=('bridge',) if apart else (),
                                     decks=spec.get('planned_decks') if apart else None, landed=landed,
                                     landed_columns=landed_columns, built_surface=surface,
                                     apart_levels=apart['levels'] if apart else None)


def refusal(doc) -> str:
    """One line per failure: stage, member, conflict and location."""
    return '; '.join(f"{f['stage']} {f['member']}: {f['conflict']}" + (f" at {f['location']}" if f.get('location') else '')
                     for f in doc['failures'])


def write_candidate_spec(candidate, root, ground, *, railway_features=(), reg=None) -> Path:
    """Plan a candidate and save its spec with the planned decks, idempotently.

    Explicit overhead gaps bounded by the same railway may await these planned decks;
    build-time readiness still requires every rail.

    @param candidate: a :func:`station_evidence.group_stations` candidate
    @param root: destination world checkout
    @param ground: lidar mosaic for planning the decks
    @param railway_features: names of the railway features that own the station tracks
    @param reg: journal view (defaults to the explicit destination root); landed ownership wins over specs
    @raises StationRefused: when the plan or railway coverage fails (nothing is saved)
    @raises ValueError: when a saved spec of that name differs
    """
    spec = {k: copy.deepcopy(candidate[k]) for k in ('kind', 'name', 'cell', 'n', 'stations', 'tracks',
                                                     'platforms', 'buildings', 'structures')}
    spec['label'] = candidate.get('label', '')
    spec['railway_features'] = list(railway_features)
    spec['evidence'] = {'refs': list(candidate.get('evidence_refs', candidate.get('refs', ()))), 'skipped': list(candidate.get('skipped', ()))}
    spec = load_spec_dict(spec)
    doc = station_plan.plan_station(spec, ground)
    if doc['failures']:
        raise StationRefused('refusing: ' + refusal(doc))
    spec['planned_decks'] = {k: {'top': v['top'], 'underside': v['underside']}
                             for k, v in doc['planned_decks'].items()}
    spec['building_join_pins'] = building_pins(spec, doc)
    if spec['railway_features']:
        if reg is None:
            from cell_registry import view_registry
            reg = view_registry(root)
        _require_railway_coverage(spec, reg, root=root, error=StationRefused)
    from planned_decks import report_railway_updates
    report_railway_updates(spec, reg, root=root)
    target = Path(root) / 'site' / 'builds' / (spec['name'] + '.json')
    if target.exists():
        if load_spec(target) == spec:
            return target
        raise ValueError(f'saved station spec differs: {target}')
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open('x', encoding='utf-8') as fh:
        fh.write(json.dumps(spec, indent=2, sort_keys=True) + '\n')
    return target


def recorded_decks(root) -> dict:
    """Compatibility entry point for the shared station and structure deck reader."""
    from planned_decks import recorded_decks as read
    return read(root)


# ---------------------------------------------------------------- readiness


def _is_rail(state: str) -> bool:
    return state.split('[', 1)[0].endswith('rail')


def landed_rails(reg, names, box=None) -> tuple:
    """Currently owned rails and solid columns of named railway features, inside ``box`` when given.

    @param box: inclusive ``(x0, z0, x1, z1)``, normally :func:`ground_box`
    @returns: ``({(x, z): rail Y}, {(x, z) of solid railway columns})``
    """
    from built_surface import BuiltSurface
    surface = BuiltSurface({}, reg, box=box)
    from railway_feature import railway_owners
    aliases = railway_owners(reg)
    rails = {}
    cols = set()
    for (x, y, z), (owner, state) in surface.positions.items():
        if aliases.get(owner, owner) not in names:
            continue
        if (x, z) in surface.columns:
            cols.add((x, z))
        if _is_rail(state):
            rails[(x, z)] = max(y, rails.get((x, z), y))
    return rails, cols


def _track_paths(spec) -> list:
    """Ordered station tracks inside the same planning box as the railway planner."""
    from railway_plan import PLANNER_BOX, snap_track
    x0, z0, x1, z1 = cellmath.bounds(tuple(spec['cell']))
    cx, cz = (x0 + x1 + 1) // 2, (z0 + z1 + 1) // 2
    half = PLANNER_BOX // 2
    return [[col for col in snap_track(track)
             if cx - half <= col[0] < cx + half and cz - half <= col[1] < cz + half]
            for line in station_plan.lines_for(spec['tracks'], spec['structures']) for track in line.tracks]


def _covered_track_columns(paths, rails) -> set:
    """Exact rails plus staircase deviations bounded by a continuous route of this owner.

    A deviation must stay edge-adjacent to the snapped path, between two exact rail
    matches on that track. Both routes must take the shortest path across a diagonal
    step; nearby rails alone cannot excuse a gap or supply a different parallel track.
    Only actual rails anchor the check, never columns inferred by another deviation.
    """
    covered = set()
    adjacent = {(x + dx, z + dz) for x, z in rails for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1))}
    for path in paths:
        previous = None
        for i, col in enumerate(path):
            if col not in rails:
                continue
            covered.add(col)
            start, previous = previous, i
            if start is None or i == start + 1:
                continue
            a, b = path[start], col
            dx, dz = b[0] - a[0], b[1] - a[1]
            gap = path[start + 1:i]
            if not dx or not dz or abs(dx) + abs(dz) != i - start or not set(gap) <= adjacent:
                continue
            # Search only real rails, moving towards the far endpoint within one column
            # of this track segment. A missing rail breaks this alternate route too.
            segment = set(path[start:i + 1])
            near = segment | {(x + ox, z + oz) for x, z in segment
                              for ox, oz in ((1, 0), (-1, 0), (0, 1), (0, -1))}
            pending, reached = [a], {a}
            while pending:
                x, z = pending.pop()
                for p in ((x + (1 if dx > 0 else -1), z), (x, z + (1 if dz > 0 else -1))):
                    if (min(a[0], b[0]) <= p[0] <= max(a[0], b[0])
                            and min(a[1], b[1]) <= p[1] <= max(a[1], b[1])
                            and p in rails and p in near and p not in reached):
                        reached.add(p)
                        pending.append(p)
            if b in reached:
                covered.update(gap)
    return covered


def _deck_handoff_columns(spec, gaps, rails, excluded=()) -> set:
    """Explicit station-deck gaps bounded by two rails of the same railway, only for saving."""
    spans = {}
    for line in station_plan.lines_for(spec['tracks'], spec['structures']):
        for span in line.overhead:
            if span.osm_id in spec['planned_decks']:
                spans.setdefault(span.osm_id, set()).update(span.deck)
    columns = set()
    for gap in gaps:
        sources = gap.get('source', '').split('+')
        if gap.get('kind') != 'overhead' or not all(source in spans for source in sources):
            continue
        cols = {tuple(col) for col in gap.get('columns', ())}
        ends = gap.get('ends', ())
        if (cols and len(ends) == 2 and all(tuple(end['at']) in rails for end in ends)
                and cols <= set().union(*(spans[source] for source in sources))):
            columns.update((x, z) for x, z in cols
                           if not any(a <= x <= c and b <= z <= d for a, b, c, d in excluded))
    return columns


def _require_railway_coverage(spec, reg, *, root=None, error=NotReady) -> None:
    """Match track columns to journal rail owners, with unbuilt plans allowed only when saving.

    Way ids and corridor boxes describe evidence and planning scope, never ownership.
    Every named feature must contribute; together they must cover all track columns exactly once,
    allowing connected alternate staircase corners on the same track.
    When saving, explicit overhead gaps can await the deck this spec hands to the railway.
    """
    from built_surface import BuiltSurface
    import railway_feature
    paths = _track_paths(spec)
    required = {col for path in paths for col in path}
    names = spec['railway_features']
    columns = {}
    aliases = railway_feature.railway_owners(reg)
    for (x, _y, z), (owner, state) in BuiltSurface({}, reg, box=ground_box(spec)).positions.items():
        if (_is_rail(state)
                and railway_feature.feature_cell(aliases.get(owner, owner)) is not None):
            columns.setdefault(aliases.get(owner, owner), set()).add((x, z))
    columns = {name: _covered_track_columns(paths, rails) for name, rails in columns.items()}
    if root is not None:
        # A current journal entry remains authoritative even after a clear or a failed re-apply.
        journalled = {e.plan for e in reg.entries() if e.kind == 'build' and not e.undone}
        owned = set().union(*columns.values()) if columns else set()
        for entry in railway_feature.active_railways(reg):
            rails = columns.get(entry.plan, set())
            handoff = _deck_handoff_columns(spec, entry.meta.get('gaps', ()), rails)
            if handoff:
                columns.setdefault(entry.plan, set()).update((handoff & required) - owned)
        owned = set().union(*columns.values()) if columns else set()
        for path in sorted((Path(root) / 'site' / 'builds').glob('railway_*.json')):
            if path.stem in journalled:
                continue
            planned = railway_feature.load_spec(path, root=root)
            cols = {(x, z) for p in planned['plans'] for x, _y, z, _shape, _state in p['rails']
                    if not any(a <= x <= c and b <= z <= d
                               for a, b, c, d in planned.get('exclude_boxes', ()))}
            gaps = [g for p in planned['plans'] for g in p['gaps']]
            cols |= _deck_handoff_columns(spec, gaps, cols, planned.get('exclude_boxes', ()))
            columns[planned['name']] = _covered_track_columns(paths, cols) - owned
    empty = [name for name in names if not columns.get(name)]
    if empty:
        raise error('railway features do not cover station track columns: ' + ', '.join(empty))
    claims = {}
    for name, cols in columns.items():
        for col in cols:
            claims.setdefault(col, set()).add(name)
    ambiguous = sorted(col for col, owners in claims.items() if len(owners) > 1)
    if ambiguous:
        col = ambiguous[0]
        raise error(f'ambiguous railway coverage at {col}: ' + ', '.join(sorted(claims[col])))
    covered = set().union(*(columns[name] for name in names))
    missing = required - covered
    if missing:
        raise error(f'railway features lack rails at {len(missing)} station track columns '
                    f'(first {min(missing)}); check railway_features against journal ownership')


def require_ready(spec, reg) -> tuple:
    """Refuse until the railway features that own the station tracks are landed.

    @returns: their landed rails and columns around the station (:func:`landed_rails`), which the
        station plans its platforms, bridge surface and checks against
    @raises NotReady: when no railway feature is named, or one is not landed
    """
    names = spec.get('railway_features') or []
    if not names:
        raise NotReady('not ready: name the railway feature(s) that own the station tracks (railway_features)')
    if reg is None:
        raise NotReady('not ready: no journal to read the railway features')
    missing = [n for n in names if not structure_feature.landed(reg, n)]
    if missing:
        raise NotReady('not ready: railway features missing (' + ', '.join(missing) + '); build them first')
    _require_railway_coverage(spec, reg)
    return landed_rails(reg, names, ground_box(spec))


# ---------------------------------------------------------------- build


def _bridge_members(doc) -> list:
    return [m for c in (doc.get('bridge') or {}).get('complexes', ()) for m in c['members']]


def build(raw, reg, ground) -> tuple:
    """Plan a station and turn what it owns into one site plan, or refuse.

    @returns: ``(site plan, planner result)``
    @raises StationRefused: when any stage has a failure
    @raises NotReady: when the railway features are missing or lack the rails under a span
    """
    spec = load_spec_dict(raw)
    landed, columns = require_ready(spec, reg)
    from built_surface import BuiltSurface
    apart = bridge_split(spec)
    exclude = (spec['name'],) + ((apart['neighbour'],) if apart else ())
    surface = BuiltSurface(ground, reg, box=ground_box(spec), exclude=exclude)
    doc = plan(spec, ground, landed, columns, surface=surface)
    waiting = [f for f in doc['failures'] if f.get('ready') is False]
    if waiting:
        raise NotReady('not ready: the landed railway features lack rails the station needs: ' + refusal(
            {'failures': waiting}) + "; re-plan them (the railway build reads this spec's planned decks)")
    if doc['failures']:
        raise StationRefused('refusing: ' + refusal(doc))
    if not bridge_split(spec):
        want = {k: (v['top'], v['underside']) for k, v in spec['planned_decks'].items()}
        got = {k: (v['top'], v['underside']) for k, v in doc['planned_decks'].items()}
        if got != want:
            raise StationRefused(f'refusing: over the landed rails the bridge decks plan at {got}, but the railway '
                                 f'was planned under {want}; re-save the station spec and re-plan the railway')
    water_modifies = structure_feature.supports_through_water(spec['name'], _bridge_members(doc), reg)
    site = Plan(spec['name'], input_cells=[spec['cell']])
    site.water_modifies = water_modifies
    bridge = doc.get('bridge') or {'complexes': []}
    # clear air first, then platform solids, then bridge solids: a stair foot keeps its own block
    for p in doc['platforms']:
        for x, y, z in p['clear']:
            site.set(x, y, z, 'minecraft:air')
    for c in bridge['complexes']:
        for x, y, z in c['clear']:
            site.set(x, y, z, 'minecraft:air')
    for p in doc['platforms']:
        for x, y, z, block in p['blocks']:
            site.set(x, y, z, block)
    for m in _bridge_members(doc):
        for x, y, z, block in m['blocks']:
            site.set(x, y, z, block)
    site.outside_footprint_ok = 'station platforms and bridge; evidence recorded in the station spec'
    site.capture_inputs()
    return site, doc


def building_pins(spec, doc) -> list:
    """Floor support-block pins on the building's columns, never the platform outside it."""
    from building_joins import validate
    buildings = {b['id']: b for b in spec['buildings']}
    rows = []
    for row in doc['buildings']:
        building = buildings[row['id']]
        columns = station_plan.area_columns(building['points'], 0.5)
        rows.append({'neighbour': spec['name'], 'building': building['osm_id'], 'kind': 'floor',
                     'level': row['join']['level'], 'columns': [list(c) for c in sorted(columns)]})
    return validate(rows, neighbour=spec['name'])


def metadata(spec, doc) -> dict:
    """Journal fields for one station feature."""
    members = _bridge_members(doc)
    clear = {tuple(p) for c in (doc.get('bridge') or {}).get('complexes', ()) for p in c['clear']}
    clear |= {tuple(p) for m in members for p in m['clear_under']}
    clear |= {tuple(p) for p in (q for plat in doc['platforms'] for q in plat['clear'])}
    from water_supports import column_bases
    return {
        'kind': KIND,
        'supports': column_bases(members),
        'tiled_backup': True,
        'cell': list(spec['cell']),
        'order': doc['order'],
        'owners': doc['owners'],
        'built_surface': doc.get('built_surface', []),
        'railway_features': list(spec['railway_features']),
        'platforms': [{'id': p['id'], 'level': p['level']} for p in doc['platforms']],
        'members': [{'id': m['id'], 'osm_id': m['osm_id'], 'recipe': m['recipe'], 'level': m['level']}
                    for m in members],
        'joins': doc['joins'],
        'building_join_pins': building_pins(spec, doc),
        'planned_decks': doc['planned_decks'],
        'split': spec.get('split', []),
        'protected_air': structure_feature._runs(clear),
    }


def report(doc) -> str:
    """Human summary: the order, platforms, landings, building floors and rails under the spans."""
    lines = ['order: ' + ' > '.join(f"{s} ({doc['owners'][s]})" for s in doc['order'])]
    for p in doc['platforms']:
        lines.append(f"{p['id']}: level {p['level']['min']}" + (
            f"-{p['level']['max']}" if p['level']['max'] != p['level']['min'] else '')
                     + f", {len(p['columns'])} columns, faces track {p['track']}")
    for row in doc['tracks']['rails_under_span']:
        lines.append(f"rails under {row['member']}: {len(row['rails'])} of {row['columns']} track columns")
    for j in doc['joins']:
        lines.append(f"{j['kind']} {j['member']} at level {j['level']} meets {j['meets']}")
    lines.extend(f'note: {n}' for n in doc['inferences'])
    return '\n'.join(lines)


# ---------------------------------------------------------------- split out


def split_member(raw, member_id: str, ground, *, n: int = 1, reg=None) -> tuple:
    """Record a member as built apart, with the levels it was cut at.

    ``bridge`` hands the whole complex to a structure spec whose every member is pinned at its
    planned level (``start_level`` / ``end_level``), so it builds to those levels alone; the station
    keeps planning its tracks against the recorded decks. A building id records its floor join for
    the feature builder.

    @param raw: the station spec
    @param member_id: ``bridge`` or a building id
    @param ground: lidar arrays used to plan the levels
    @param n: ``n`` of the new structure spec, unique among structure specs of its cell
    @param reg: optional journal; landed ground replaces planned levels when splitting after a build
    @returns: ``(station spec, split-out spec or floor join row)``
    @raises ValueError: when the member is unknown, cannot be split or the plan fails
    """
    spec = load_spec_dict(raw)
    if member_id in {p['id'] for p in spec['platforms']} or member_id == 'tracks':
        raise ValueError('platforms and tracks are the core every other member meets: they are not split out')
    if any(r['member'] == member_id for r in spec['split']):
        raise ValueError(f'{member_id} is already split out')
    if reg is None:
        doc = plan(spec, ground)
    else:
        from built_surface import BuiltSurface
        landed, columns = require_ready(spec, reg)
        surface = BuiltSurface(ground, reg, box=ground_box(spec), exclude=(spec['name'],))
        doc = plan(spec, ground, landed, columns, surface=surface)
    if doc['failures']:
        raise ValueError('cannot split a plan with failures: ' + refusal(doc))
    if member_id == 'bridge' and bridge_split(spec):
        raise ValueError('bridge is already split out')
    out = copy.deepcopy(spec)
    if member_id == 'bridge':
        if not spec['structures']:
            raise ValueError('this station has no bridge to split out')
        planned = {m['id']: m for m in _bridge_members(doc)}
        members = []
        for row in doc['anchored']:
            m = copy.deepcopy(row)
            pm = planned[m['structure']['id']]
            ends = [j['level'] for j in pm['joins']] or [pm['level']['top']] * 2
            m['params'] = {**m.get('params', {}), 'start_level': ends[0], 'end_level': ends[-1]}
            members.append(m)
        st = members[0]['structure']
        home = list(cellmath.cell_of(int(st['start'][0]), int(st['start'][1])))
        apart = {'kind': 'structure', 'name': structure_feature.structure_name(home, n), 'cell': home, 'n': n,
                 'members': members, 'params': copy.deepcopy(spec.get('structure_params', {})),
                 'surface': copy.deepcopy(doc['bridge_surface']), 'evidence': {'station': spec['name']},
                 'planned_decks': {k: {'top': v['top'], 'underside': v['underside']}
                                   for k, v in doc['planned_decks'].items()}}
        if reg is not None:
            # The current station's platforms may already be landed. Its old bridge must not
            # set the re-plan's terrain, but every already built column can leave the fallback.
            built = BuiltSurface(ground, reg, box=ground_box(spec)).columns
            apart['surface'] = [row for row in apart['surface'] if tuple(row[:2]) not in built]
        apart = structure_feature.load_spec_dict(apart)
        out['planned_decks'] = {k: {'top': v['top'], 'underside': v['underside']}
                                for k, v in doc['planned_decks'].items()}
        out['split'].append({'member': 'bridge', 'kind': 'structure', 'neighbour': apart['name'],
                             'levels': station_plan.member_levels(doc['bridge']),
                             'landings': [j for j in doc['joins'] if j['kind'] == 'landing']})
        return load_spec_dict(out), apart
    row = next((b['join'] for b in doc['buildings'] if b['id'] == member_id), None)
    if row is None:
        raise ValueError(f'no member {member_id}')
    out['split'].append({**row, 'kind': 'building', 'builder': 'feature_build'})
    out['building_join_pins'] = building_pins(spec, doc)
    way = next(b['osm_id'] for b in spec['buildings'] if b['id'] == member_id)
    pin = next(p for p in out['building_join_pins'] if p['building'] == way)
    return load_spec_dict(out), {**copy.deepcopy(row), **copy.deepcopy(pin)}


# ---------------------------------------------------------------- run


def ground_box(spec) -> tuple:
    """Bounds of every member's points plus a margin for approaches."""
    pts = [p for key in ('tracks', 'platforms', 'buildings') for row in spec[key] for p in row['points']]
    pts += [p for m in spec['structures'] for p in m['structure']['points']]
    xs, zs = [p[0] for p in pts], [p[1] for p in pts]
    return (int(min(xs)) - GROUND_MARGIN, int(min(zs)) - GROUND_MARGIN,
            int(max(xs)) + GROUND_MARGIN, int(max(zs)) + GROUND_MARGIN)


def ground_for_spec(spec) -> dict:
    """Cached lidar ground over the station plus a margin; never reads the game."""
    from railway_feature import ground_for_box
    return ground_for_box(ground_box(spec))


def run(path, *, do_apply=False, reg=None, ground=None) -> Plan:
    """Build one saved station spec. Apply journals it with a tiled backup and read-back."""
    spec = load_spec(path)
    if reg is None:
        from cell_registry import view_registry
        reg = view_registry()
    if ground is None:
        ground = ground_for_spec(spec)
    site, doc = build(spec, reg, ground)
    print(report(doc))
    from builder_provenance import builder_record, provenance
    from site_kit import apply
    apply(site, dry=not do_apply, stage='feature-' + spec['name'], cell=spec['cell'],
          modifies=tuple(spec.get('modifies', ())), modifies_by_column=site.water_modifies,
          strict=True, readback_retries=2,
          meta={**metadata(spec, doc), 'builder': builder_record('spec', path), **provenance(BUILDER, path)})
    return site


def main(argv=None) -> int:
    """Dry-run or apply a saved station spec."""
    import script_env
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    script_env.add_world_arg(ap)
    ap.add_argument('spec')
    ap.add_argument('--apply', action='store_true')
    args = ap.parse_args(argv)
    script_env.activate_world_from_args(args)
    try:
        run(args.spec, do_apply=args.apply)
    except (NotReady, StationRefused) as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0
