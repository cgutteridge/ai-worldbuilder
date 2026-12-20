"""Crossing, bridge and tunnel features that fill a gap left by line features.

A saved spec is ``site/builds/<kind>_<tx>_<tz>_<n>.json``. ``kind`` is
``crossing``, ``bridge`` or ``tunnel``. Negative cell coordinates use the usual
``m`` prefix, and ``n`` starts at 1. Bridge and tunnel use only the header
below; their geometry is not built here.

Header (every kind):

* ``kind``, ``name``, ``cell`` ``[tx, tz]``, ``n``
* ``abutments``: exactly two. Each names a landed line ``feature``, the
  ``line_id`` and ``source`` (crossing node, or bridge/tunnel ref) of the gap,
  and ``ends``: track index, rail cell ``at``, rail ``level``, and ``direction``
  into the gap. Both ends may belong to one line feature. An end may carry its
  own ``source`` that overrides the abutment's: one road over two tracks has
  one map node per track, so one crossing spec lists both tracks.
  Optional ``min_step_run``, ``run`` and ``continuation`` retain the line's
  gradient limit, distance from the nearest step, and up to nine outward rail
  samples [x, z, rail Y] for structure landing audits. Supplied values must
  match the landed line record.
* ``evidence.osm``: the map tags the equipment flags are checked against.
* ``evidence.frames``: Street View frame ids (may be empty in a fixture).

Crossing body:

* ``road``: ``way_ids``, a ground surface kind, and the columns to pave,
  including every rail column. Optional ``accept_step``: the largest step (in
  blocks) between the deck and the approach ground the owner has accepted.
* ``tracks``: one row per track, ``columns`` ordered from one join to the other.
* ``barrier``, ``light``, ``bell``: present only when the matching OSM tag is
  set. ``flag`` repeats that tag. Barrier ``blocks`` names a block id for each
  ``part`` a position uses (``bar`` and ``post`` are the usual parts). Light
  and bell each carry one ``block``. Positions give x/z and vertical offsets within each column (legacy y values are normalised).
  Each column starts one block above the planned deck or cached ground top.
* ``furniture_y_overrides``: optional rows with ``column`` [x, z], absolute ``base_y``,
  and a nonempty ``reason``. These are the only way to retain an absolute furniture base.
  Overrides and any ``--accept-floating REASON`` are recorded in journal metadata. Ids are checked
  with :func:`block_reference.known_block`. A name in
  :data:`barrier_vocab.BARRIER_KINDS` resolves through that table.

Levels: the rails stay at the recorded join level (the abutting line is already
built there). The deck is the block under the rail, so the road surface is flush
with the rail head. The approach ground is read from the lidar terrain
(:func:`level_report`); a deck that does not meet it is a step, a real UK road
has none, so the builder refuses (``DeckStep``) unless ``road.accept_step``
names the measured step. The dry run prints deck level, rail level and the step.

A mapped road, or any crossing with a barrier, light or bell tag, is this
feature: the line leaves a gap. A footpath or private crossing with none of
those tags is not a gap (:func:`railway_plan.crossing_is_feature`). There is
no default style. The builder refuses (``NotReady``, nothing written) until
both abutting line features are landed and their end records match.

  python3 scripts/crossing_build.py --world WORLD PATH
  python3 scripts/crossing_build.py --world WORLD PATH --apply
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import barrier_vocab as bv
import block_reference
import cellmath
from ground_palette import MATERIAL
from railway_feature import active_railways, place_rails
from railway_plan import RAIL_CLEARANCE, rail_rows
from site_kit import Plan

KIND = 'crossing'
KINDS = ('crossing', 'bridge', 'tunnel')
BUILDER = 'crossing_build'
_FLAGS = (
    ('barrier', 'crossing:barrier'),
    ('light', 'crossing:light'),
    ('bell', 'crossing:bell'),
)


class NotReady(Exception):
    """Abutting line features are not both landed. Nothing is written."""


class FloatingFurniture(ValueError):
    """Furniture has air or unknown ground below it. Nothing is written."""


class DeckStep(ValueError):
    """The deck does not meet the approach ground. Nothing is written."""


def feature_name(kind: str, cell, n: int) -> str:
    """Stable id for one structure that starts in a cell.

    @param kind: ``crossing``, ``bridge`` or ``tunnel``
    @param cell: ``(tx, tz)``
    @param n: index among that kind in the cell, starting at 1
    @returns: ``<kind>_<tx>_<tz>_<n>`` with negatives written ``m``
    """
    slug = '_'.join(str(int(v)).replace('-', 'm') for v in cell)
    return f'{kind}_{slug}_{int(n)}'


def resolve_block(block: str) -> str:
    """Block id to place, resolving a barrier kind through the shared vocabulary.

    @param block: block id, or a :data:`barrier_vocab.BARRIER_KINDS` name
    @returns: short block id, keeping a ``[state]`` suffix on a real block
    @raises ValueError: when the id is not a known block
    """
    short = str(block).strip().removeprefix('minecraft:')
    base, sep, state = short.partition('[')
    if base in bv.BARRIER_KINDS:
        base = bv.DEFAULT_BLOCK[base]
        short = base
    elif sep:
        short = base + sep + state
    if not block_reference.known_block(base):
        raise ValueError(f'not a valid block: {block}')
    return short


def _ints(value, n: int, what: str) -> list:
    if (not isinstance(value, list) or len(value) != n
            or any(isinstance(v, bool) or not isinstance(v, int) for v in value)):
        raise ValueError(what)
    return value


def _words(value, what: str) -> list:
    if (not isinstance(value, list) or not value
            or any(not isinstance(v, str) or not v for v in value)):
        raise ValueError(what)
    return value


def _check_flags(raw: dict) -> None:
    osm = raw['evidence']['osm']
    for name, tag in _FLAGS:
        recorded = osm.get(tag)
        wanted = None if recorded in (None, '', 'no') else str(recorded)
        section = raw.get(name)
        if wanted is None and section is not None:
            raise ValueError(f'{name} is specified but {tag} is not set in the evidence')
        if wanted is not None and section is None:
            raise ValueError(f'{tag} is {recorded!r} but the spec places no {name}')
        if wanted is not None and str(section.get('flag')) != wanted:
            raise ValueError(f'{name} flag {section.get("flag")!r} disagrees with {tag} {recorded!r}')


def _check_equipment(raw: dict) -> None:
    barrier = raw.get('barrier')
    if barrier is not None:
        blocks = barrier.get('blocks')
        if not isinstance(blocks, dict) or not blocks:
            raise ValueError('barrier needs block ids')
        resolved = {part: resolve_block(block) for part, block in blocks.items()}
        if any(not isinstance(part, str) or not part for part in resolved):
            raise ValueError('barrier part names must be strings')
        positions = barrier.get('positions')
        if not isinstance(positions, list) or not positions:
            raise ValueError('barrier needs positions')
        for pos in positions:
            if not isinstance(pos, dict) or pos.get('part') not in resolved:
                raise ValueError('barrier position needs a known part')
            _ints(pos.get('at'), 3, 'barrier position needs integer x, y, z')
        barrier['blocks'] = {part: resolved[part] for part in blocks}
    for name in ('light', 'bell'):
        section = raw.get(name)
        if section is None:
            continue
        section['block'] = resolve_block(section.get('block', ''))
        positions = section.get('positions')
        if not isinstance(positions, list) or not positions:
            raise ValueError(f'{name} needs positions')
        for pos in positions:
            _ints(pos, 3, f'{name} position needs integer x, y, z')


def _parse_abutment(raw) -> dict:
    if not isinstance(raw, dict):
        raise ValueError('abutment must be an object')
    feature = raw.get('feature')
    line_id = raw.get('line_id')
    if not isinstance(feature, str) or not feature or not isinstance(line_id, str) or not line_id:
        raise ValueError('abutment needs a feature id and a line id')
    source = raw.get('source')
    if source is not None and not isinstance(source, str):
        raise ValueError('abutment source must be a string')
    ends = raw.get('ends')
    if not isinstance(ends, list) or not ends:
        raise ValueError('abutment needs join ends')
    parsed = []
    for end in ends:
        if not isinstance(end, dict):
            raise ValueError('join end must be an object')
        track = end.get('track_index')
        if isinstance(track, bool) or not isinstance(track, int) or track < 0:
            raise ValueError('join end needs a track index')
        if end.get('direction') not in cellmath.FACING:
            raise ValueError('join end direction must be a facing')
        end_source = end.get('source')
        if end_source is not None and not isinstance(end_source, str):
            raise ValueError('join end source must be a string')
        row = {
            'track_index': track,
            'at': _ints(end.get('at'), 2, 'join end needs integer x, z'),
            'level': _ints([end.get('level')], 1, 'join end needs an integer level')[0],
            'direction': end['direction'],
        }
        if end_source:
            row['source'] = end_source
        for key in ('min_step_run', 'run'):
            if key in end:
                value = _ints([end[key]], 1, f'join end {key} must be an integer')[0]
                if value < (1 if key == 'min_step_run' else 0):
                    raise ValueError(f'join end {key} is out of range')
                row[key] = value
        if 'continuation' in end:
            samples = end['continuation']
            if not isinstance(samples, list) or not 1 <= len(samples) <= 9:
                raise ValueError('join end continuation needs one to nine rail samples')
            samples = [_ints(s, 3, 'join end continuation needs integer x, z, level') for s in samples]
            if samples[0] != [*row['at'], row['level']] or any(
                    abs(a[0] - b[0]) + abs(a[1] - b[1]) != 1 for a, b in zip(samples, samples[1:])):
                raise ValueError('join end continuation must start at the recorded end and stay adjacent')
            row['continuation'] = samples
        parsed.append(row)
    if len({row['track_index'] for row in parsed}) != len(parsed):
        raise ValueError('an abutment repeats a track')
    return {'feature': feature, 'line_id': line_id, 'source': source or '', 'ends': parsed}


def _check_tracks(raw: dict) -> None:
    left = {end['track_index'] for end in raw['abutments'][0]['ends']}
    right = {end['track_index'] for end in raw['abutments'][1]['ends']}
    if left != right:
        raise ValueError('the two abutments must name the same tracks')
    tracks = raw.get('tracks')
    if not isinstance(tracks, list) or {row.get('track_index') for row in tracks} != left:
        raise ValueError('tracks must match the abutment ends')
    rail_cells = set()
    for track in tracks:
        columns = track.get('columns')
        if not isinstance(columns, list) or not columns:
            raise ValueError('a track needs columns')
        parsed = [_ints(column, 2, 'track column needs integer x, z') for column in columns]
        if len({tuple(column) for column in parsed}) != len(parsed):
            raise ValueError('a track repeats a column')
        for a, b in zip(parsed, parsed[1:]):
            if (b[0] - a[0], b[1] - a[1]) not in cellmath.N4:
                raise ValueError('track is not 4-connected')
        ends = [end for abutment in raw['abutments'] for end in abutment['ends']
                if end['track_index'] == track['track_index']]
        _join_neighbours(ends, parsed)
        track['columns'] = parsed
        rail_cells.update(tuple(column) for column in parsed)
    road = raw.get('road')
    if not isinstance(road, dict):
        raise ValueError('crossing needs a road')
    road['way_ids'] = _words(road.get('way_ids'), 'road needs way ids')
    if road.get('surface') not in MATERIAL:
        raise ValueError('unknown road surface')
    columns = road.get('columns')
    if not isinstance(columns, list) or not columns:
        raise ValueError('road needs columns')
    parsed = [_ints(column, 2, 'road column needs integer x, z') for column in columns]
    if not rail_cells <= {tuple(column) for column in parsed}:
        raise ValueError('the road must cover every rail column')
    road['columns'] = parsed
    accepted = road.get('accept_step', 0)
    if isinstance(accepted, bool) or not isinstance(accepted, int) or accepted < 0:
        raise ValueError('road accept_step must be a nonnegative integer')
    levels = {end['level'] for abutment in raw['abutments'] for end in abutment['ends']}
    if len(levels) != 1:
        raise ValueError('crossing joins are not at one level')


def _join_neighbours(ends, columns):
    """Abutment cells just outside a track, in column order."""
    def hits(end, column):
        step = cellmath.FACING[end['direction']]
        return (end['at'][0] + step[0], end['at'][1] + step[1]) == (column[0], column[1])

    first, last = columns[0], columns[-1]
    if len(columns) == 1:
        if len(ends) != 2 or not all(hits(end, first) for end in ends):
            raise ValueError('track does not meet both recorded joins')
        return ends[0]['at'], ends[1]['at']
    start = [end for end in ends if hits(end, first)]
    finish = [end for end in ends if hits(end, last)]
    if len(start) != 1 or len(finish) != 1 or start[0] is finish[0]:
        raise ValueError('track does not run from one recorded join to the other')
    return start[0]['at'], finish[0]['at']


def _equipment_rows(raw: dict) -> list:
    rows = []
    barrier = raw.get('barrier')
    if barrier:
        for pos in barrier['positions']:
            rows.append((*pos['at'], barrier['blocks'][pos['part']]))
    for name in ('light', 'bell'):
        section = raw.get(name)
        if section:
            for at in section['positions']:
                rows.append((*at, section['block']))
    return rows


def load_spec_dict(raw) -> dict:
    """Validate a crossing, bridge or tunnel spec. No journal and no world calls.

    @param raw: decoded JSON object
    @returns: the same object, with block ids resolved
    @raises ValueError: when the spec is malformed
    """
    if not isinstance(raw, dict) or raw.get('kind') not in KINDS:
        raise ValueError('spec kind must be crossing, bridge or tunnel')
    cell = raw.get('cell')
    _ints(cell, 2, 'cell must be two integers')
    n = raw.get('n')
    if isinstance(n, bool) or not isinstance(n, int) or n < 1:
        raise ValueError('n must be an integer starting at 1')
    if raw.get('name') != feature_name(raw['kind'], cell, n):
        raise ValueError('name must match kind, cell and n')
    abutments = raw.get('abutments')
    if not isinstance(abutments, list) or len(abutments) != 2:
        raise ValueError('spec needs exactly two abutments')
    raw['abutments'] = [_parse_abutment(row) for row in abutments]
    if raw['kind'] == 'crossing' and any(
            not (end.get('source') or row['source']) for row in raw['abutments'] for end in row['ends']):
        raise ValueError('crossing abutment needs a source id')
    evidence = raw.get('evidence')
    if not isinstance(evidence, dict):
        raise ValueError('spec needs evidence')
    osm = evidence.get('osm')
    if not isinstance(osm, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in osm.items()):
        raise ValueError('evidence.osm must be a map of strings')
    frames = evidence.get('frames')
    if not isinstance(frames, list) or any(not isinstance(v, str) or not v for v in frames):
        raise ValueError('evidence.frames must be a list of frame ids')
    if not isinstance(raw.get('modifies', []), list) or any(not isinstance(v, str) for v in raw.get('modifies', ())):
        raise ValueError('modifies must be plan names')
    if raw['kind'] == 'crossing':
        _check_flags(raw)
        _check_equipment(raw)
        _check_tracks(raw)
        columns = {(x, z) for x, _y, z, _block in _equipment_rows(raw)}
        overrides = raw.get('furniture_y_overrides', [])
        if not isinstance(overrides, list):
            raise ValueError('furniture_y_overrides must be a list')
        seen = set()
        for row in overrides:
            if not isinstance(row, dict):
                raise ValueError('furniture y override must be an object')
            column = tuple(_ints(row.get('column'), 2, 'furniture override needs integer x, z'))
            _ints([row.get('base_y')], 1, 'furniture override needs integer base_y')
            if not isinstance(row.get('reason'), str) or not row['reason'].strip():
                raise ValueError('furniture y override needs a reason')
            if column not in columns or column in seen:
                raise ValueError('furniture y override must name one unique furniture column')
            seen.add(column)
    elif any(key in raw for key in ('road', 'tracks', 'barrier', 'light', 'bell')):
        raise ValueError(f'{raw["kind"]} geometry is not part of this spec yet')
    return raw


def load_spec(path) -> dict:
    """Read and validate a saved spec. No world calls.

    @param path: ``site/builds/<name>.json``
    @returns: validated spec
    """
    return load_spec_dict(json.loads(Path(path).read_text()))


def read_joins(reg, feature: str) -> list:
    """Gap records on one landed railway feature.

    @param reg: cell journal
    @param feature: line feature id
    @returns: that feature's gap records, or an empty list when it is not landed
    """
    for entry in active_railways(reg):
        if entry.plan == feature:
            return list(entry.meta.get('gaps') or [])
    return []


def _end_matches(gap, end, abutment, kind: str) -> bool:
    if gap.get('kind') != kind or str(gap.get('line_id')) != abutment['line_id']:
        return False
    if str(gap.get('source') or '') != (end.get('source') or abutment['source']):
        return False
    for recorded in gap.get('ends') or ():
        if (recorded.get('track_index') == end['track_index']
                and list(recorded.get('at')) == list(end['at'])
                and recorded.get('level') == end['level']
                and recorded.get('direction') == end['direction']):
            return all(end[key] == recorded.get(key) for key in ('min_step_run', 'run', 'continuation')
                       if key in end)
    return False


def require_ready(spec, reg) -> None:
    """Refuse until every abutment is a landed line with a matching end.

    @param spec: validated spec
    @param reg: cell journal
    @raises NotReady: when an abutting feature is missing or undone
    @raises ValueError: when a landed feature has no matching end
    """
    if reg is None:
        raise NotReady('not ready: no journal to read abutting line features')
    landed = {}
    for entry in active_railways(reg):
        landed[entry.plan] = list(entry.meta.get('gaps') or [])
    missing = []
    for abutment in spec['abutments']:
        if abutment['feature'] not in landed:
            missing.append(abutment['feature'])
            continue
        for end in abutment['ends']:
            if not any(_end_matches(gap, end, abutment, spec['kind']) for gap in landed[abutment['feature']]):
                raise ValueError(f'abutment on {abutment["feature"]} does not match a recorded gap end')
    if missing:
        names = ', '.join(dict.fromkeys(missing))
        raise NotReady(f'not ready: abutting line features missing ({names})')


def deck_level(spec) -> int:
    """Block Y of the road surface: the block under the rails, so it is flush with the rail head."""
    return next(end['level'] for end in spec['abutments'][0]['ends']) - 1


def _terrain(ground, x: int, z: int):
    """Lidar ground top block Y at one column, or None when not covered."""
    i, j = x - ground['x0'], z - ground['z0']
    array = ground['terrain']
    have = ground.get('have')
    if not (0 <= i < len(array) and 0 <= j < len(array[i])):
        return None
    if have is not None and not have[i][j]:
        return None
    value = array[i][j]
    if value is None or value != value:
        return None
    return int(value)


def furniture_rows(spec, ground) -> list:
    """Anchor each furniture column on the planned deck or the cached ground top.

    Legacy Y values preserve relative heights within a column, across all equipment
    sections. Only a reasoned ``furniture_y_overrides`` row fixes an absolute base.
    Missing ground refuses derivation instead of falling back to a saved Y.
    """
    rows = _equipment_rows(spec)
    lowest = {}
    for x, y, z, _block in rows:
        lowest[(x, z)] = min(y, lowest.get((x, z), y))
    road = {tuple(q) for q in spec['road']['columns']}
    overrides = {tuple(row['column']): row['base_y'] for row in spec.get('furniture_y_overrides', [])}
    bases = {}
    for x, z in lowest:
        if (x, z) in overrides:
            bases[(x, z)] = overrides[(x, z)]
            continue
        if (x, z) in road:
            top = deck_level(spec)
        else:
            top = _terrain(ground, x, z) if ground is not None else None
        if top is None:
            raise NotReady(f'furniture at {x},{z} has no ground evidence; cannot derive base y')
        bases[(x, z)] = top + 1
    return [(x, bases[(x, z)] + y - lowest[(x, z)], z, block) for x, y, z, block in rows]


def furniture_report(spec, plan, ground) -> dict:
    """Check the final planned block below every furniture piece, then cached ground.

    Planned air takes precedence over ground evidence. No live-world reads are used.
    Unknown support is reported separately and also blocks apply.
    """
    floating, unknown = [], []
    air = {'minecraft:air', 'minecraft:cave_air', 'minecraft:void_air'}
    for x, y, z, _block in furniture_rows(spec, ground):
        below = plan.cells.get((x, y - 1, z))
        if below is not None:
            if below.split('[', 1)[0] in air:
                floating.append([x, y, z])
            continue
        top = _terrain(ground, x, z) if ground is not None else None
        if top is None:
            unknown.append([x, y, z])
        elif y - 1 > top:
            floating.append([x, y, z])
    return {'floating': floating, 'unknown_support': unknown}


def level_report(spec, ground) -> dict:
    """Where the deck sits against the approach ground and the abutting line.

    ``edges`` are road columns with a 4-neighbour outside the road: the neighbour's
    lidar ground block minus the deck block (``+1`` means the approach is one block
    above the deck). ``joins`` are the same measure at each recorded join cell, which
    shows whether the line itself was laid off the terrain.

    @param spec: validated crossing spec
    @param ground: arrays with ``x0``, ``z0``, ``terrain`` (and optional ``have``) indexed [x, z]
    @returns: deck, rail, step counts and uncovered edge columns
    """
    deck = deck_level(spec)
    road = {tuple(column) for column in spec['road']['columns']}
    steps, uncovered, worst = {}, [], []
    for x, z in sorted(road):
        for dx, dz in cellmath.N4:
            q = (x + dx, z + dz)
            if q in road:
                continue
            top = _terrain(ground, *q)
            if top is None:
                uncovered.append(q)
                continue
            steps[top - deck] = steps.get(top - deck, 0) + 1
            if top != deck:
                worst.append((x, z))
    joins = {}
    for abutment in spec['abutments']:
        for end in abutment['ends']:
            top = _terrain(ground, *end['at'])
            joins[tuple(end['at'])] = None if top is None else top - (end['level'] - 1)
    return {'deck': deck, 'rail': deck + 1, 'steps': dict(sorted(steps.items())),
            'max_step': max((abs(k) for k in steps), default=0), 'uncovered': uncovered,
            'joins': joins, 'edge_columns': sorted(set(worst))}


def describe_levels(report) -> str:
    """One printable line for the dry run."""
    edges = ', '.join(f'{count} at {step:+d}' for step, count in report['steps'].items()) or 'none'
    joins = sorted({v for v in report['joins'].values() if v is not None})
    return (f"deck y{report['deck']} (top {report['deck'] + 1}.0), rail y{report['rail']}; "
            f"approach step per edge: {edges}; line joins vs ground: {joins or 'unknown'}"
            + (f"; {len(report['uncovered'])} edge columns have no lidar" if report['uncovered'] else ''))


def require_flush(spec, ground) -> dict:
    """Refuse a deck that does not meet the approach ground, unless the spec accepts the step.

    @param spec: validated spec
    @param ground: lidar arrays (see :func:`level_report`)
    @returns: the level report
    @raises DeckStep: when the largest step exceeds ``road.accept_step`` (default 0)
    """
    report = level_report(spec, ground)
    if report['uncovered'] and not report['steps']:
        raise DeckStep('deck level cannot be checked: no lidar ground beside the road columns')
    allowed = spec['road'].get('accept_step', 0)
    if report['max_step'] > allowed:
        raise DeckStep(
            f'deck is not flush with the approach: {describe_levels(report)}. The rails are at the '
            f'recorded join level, so the abutting line sits off the terrain here; re-level the line at '
            f'this gap (join formation equal to ground), or set road.accept_step to '
            f'{report["max_step"]} to build the step knowingly')
    return report


def metadata(spec) -> dict:
    """Journal fields for one crossing, bridge or tunnel.

    @param spec: validated spec
    @returns: meta stored on the build entry
    """
    return {
        'kind': spec['kind'],
        'tiled_backup': True,
        'cell': list(spec['cell']),
        'abutments': spec['abutments'],
        'line_features': list(dict.fromkeys(row['feature'] for row in spec['abutments'])),
        'furniture_y_overrides': spec.get('furniture_y_overrides', []),
    }


def build(raw, reg, ground=None) -> Plan:
    """Place a crossing, or refuse when the line features or the geometry are not ready.

    Bridge and tunnel pass the same gate and then refuse: their geometry is a
    later ticket. A refusal writes nothing.

    @param raw: spec dict
    @param reg: cell journal to read join records from
    @param ground: lidar arrays (``x0``, ``z0``, ``terrain``); needed for furniture outside the deck;
        when given, the deck must meet the approach
    @returns: the site plan, before apply
    @raises NotReady: when an abutting line feature is missing
    @raises DeckStep: when ``ground`` shows a step the spec has not accepted
    @raises ValueError: when the spec does not match the recorded ends, or the kind has no geometry yet
    """
    spec = load_spec_dict(raw)
    require_ready(spec, reg)
    if spec['kind'] != KIND:
        raise ValueError(f'{spec["kind"]} geometry is not implemented')
    level = next(end['level'] for end in spec['abutments'][0]['ends'])
    if ground is not None:
        require_flush(spec, ground)
    plan = Plan(spec['name'], input_cells=[spec['cell']])
    surface = MATERIAL[spec['road']['surface']]
    for x, z in spec['road']['columns']:
        plan.fill((x, level - 3, z), (x, level - 2, z), 'stone')
        plan.set(x, level - 1, z, surface)
    for track in spec['tracks']:
        columns = [tuple(column) for column in track['columns']]
        ends = [end for abutment in spec['abutments'] for end in abutment['ends']
                if end['track_index'] == track['track_index']]
        before, after = _join_neighbours(ends, columns)
        for x, z in columns:
            plan.fill((x, level, z), (x, level - 1 + RAIL_CLEARANCE, z), 'air')
        rails, torches, supports = rail_rows(
            columns, [level - 1] * len(columns), before=tuple(before), after=tuple(after))
        place_rails(plan, rails, torches, supports)
    rails = {(x, level, z) for track in spec['tracks'] for x, z in track['columns']}
    for x, y, z, block in furniture_rows(spec, ground):
        if (x, y, z) in rails:
            raise ValueError('equipment must not replace a rail after deriving furniture heights')
        plan.set(x, y, z, block)
    plan.outside_footprint_ok = 'level crossing; joins and road recorded in the crossing spec'
    plan.capture_inputs()
    return plan


def ground_for_spec(spec) -> dict:
    """Cached lidar ground over road and furniture columns plus a margin; never reads the game."""
    from railway_feature import ground_for_box
    columns = [*spec['road']['columns'], *[(x, z) for x, _y, z, _block in _equipment_rows(spec)]]
    xs = [c[0] for c in columns]
    zs = [c[1] for c in columns]
    return ground_for_box((min(xs) - 2, min(zs) - 2, max(xs) + 2, max(zs) + 2))


def run(path, *, do_apply=False, accept_floating=None, reg=None) -> Plan:
    """Build one saved spec. Apply journals it with a tiled backup and read-back.

    @param path: spec file
    @param do_apply: when False, dry-run through the normal apply path
    @param accept_floating: nonempty reason to apply unsupported furniture, recorded in the journal
    @param reg: journal to read; the active world registry when omitted
    @returns: the plan
    @raises NotReady: when the abutting line features are not landed
    @raises DeckStep: when the deck does not meet the approach ground
    @raises FloatingFurniture: on apply when support is air or unknown without a reasoned override
    """
    if accept_floating is not None and (not isinstance(accept_floating, str) or not accept_floating.strip()):
        raise ValueError('accept_floating needs a reason')
    spec = load_spec(path)
    if reg is None:
        from cell_registry import view_registry
        reg = view_registry()
    ground = ground_for_spec(spec)
    print('crossing levels: ' + describe_levels(level_report(spec, ground)))
    plan = build(spec, reg, ground)
    report = furniture_report(spec, plan, ground)
    print(f"crossing furniture: {len(report['floating'])} floating pieces; "
          f"{len(report['unknown_support'])} pieces with unknown support")
    for key, positions in report.items():
        if positions:
            print(f'!!! {key}: {positions[:20]}'
                  + (f' (first 20 of {len(positions)})' if len(positions) > 20 else ''))
    if do_apply and any(report.values()) and accept_floating is None:
        raise FloatingFurniture('refusing unsupported furniture; use --accept-floating REASON to override')
    from builder_provenance import builder_record, provenance
    from site_kit import apply
    apply(plan, dry=not do_apply, stage='feature-' + spec['name'], cell=spec['cell'],
          modifies=tuple(spec.get('modifies', ())), strict=True, readback_retries=2,
          meta={**metadata(spec), 'furniture_support': report, 'accept_floating': accept_floating,
                'builder': builder_record('spec', path), **provenance(BUILDER, path)})
    return plan


def main(argv=None) -> int:
    """Dry-run or apply a saved crossing, bridge or tunnel spec.

    @param argv: argument vector without the program name
    @returns: 0, or 1 when the feature is not ready
    """
    import script_env
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    script_env.add_world_arg(ap)
    ap.add_argument('spec')
    ap.add_argument('--apply', action='store_true')
    ap.add_argument('--accept-floating', metavar='REASON', help='apply unsupported furniture with a recorded reason')
    args = ap.parse_args(argv)
    script_env.activate_world_from_args(args)
    try:
        run(args.spec, do_apply=args.apply, accept_floating=args.accept_floating)
    except (NotReady, DeckStep, FloatingFurniture) as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0
