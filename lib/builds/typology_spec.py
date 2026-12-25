#!/usr/bin/env python3
"""Rule-based specs for house_build and feature_build, with optional per-building image reads.

Rules choose the builder and grouping; a requested reader supplies appearance evidence.
Houses make a row only where their mapped outlines share a wall
(:func:`house_footprints.shares_wall`); without outlines, touching columns decide.
A footprint of any orientation is taken as drawn
(the builder fits it); a sliver or a multi-part shape comes back as needs-designer.
House tags (terrace, semi-detached, detached, or a plain
house whose shared walls make the row obvious) become one house_build spec.
A terrace row uses the terrace recipe (#506): one shared roof (mode group) along
each maximal run of consecutive houses with the same pitch and
a shallow floor step (at most one storey of burial under the shared floor); tile family never breaks a
ridge (#562). A
group of two or more houses uses chimney mode ``party_walls`` (stacks only on
walls inside that group, so a wall between two groups gets none); a one-house
group uses ``none``. Class-default rows keep one family per house from the row
(no pair alternation from ``terrace_roofs``; that class field stays for other
readers such as roof_read). Semi and detached keep mode each and omit chimneys,
so the builder places no stacks.
Any other class the building's own tags name becomes a minimal feature_build
spec, for example a shop with flats above. Missing tags, an odd footprint, or
a class the tags do not name is reported with a reason. A generic building=yes attached
to an ordinary non-house run can take its single known class, with a note; its
geometry, storeys and roof stay its own.
Known non-dwelling amenity and utility tags also need a designer; they must
not inherit the commercial shell or house body without explicit house or shop evidence.

The district profile supplies the palette and, when roof:shape is absent, the
single roof form. Observed tags win. A missing district profile, or a class
the profile does not mention, uses the land-use class default (palette, roofs
and storeys on the class row) and the spec note names that fallback. A pitched
form is only a rise/run the existing builders already send through
pitched_roof_states. house_build's shell is two storeys, so a house whose
storeys are not two is needs-designer rather than a shell of the wrong height.
A missing building:levels takes the profile or class storeys when min and max
agree; a range is needs-designer. Lidar height is a note on the spec, never a
refusal, and a missing lidar height is not a refusal either.

This module writes spec JSON only. It never places blocks.
"""
from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import math
import re
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path

import land_use
import terrace_body
from roof_material import load_catalogue, normalise_material, roof_blocks
from run_mode import is_unattended

# house_build walls run six blocks, two storeys of three. It cannot say otherwise.
HOUSE_STOREYS = 2
STOREY_M = 3.0
# Shared-floor burial limit for a terrace group (#506): one storey (3 blocks).
# Deeper than that would hide a full storey of facade under the group's floor.
TERRACE_FLOOR_SPREAD_MAX = 3
# One storey of slack so a pitched roof's median lidar rise still agrees with building:levels.
LIDAR_TOL_M = 4.0
FRONT_REACH = 40.0
# Footprints are taken as drawn; the builder fits them. A house must fill this much of its bounding box
# (a rotated rectangle fills about half at worst) and a shop only needs this many block columns.
HOUSE_MIN_FILL = 0.45
HOUSE_MIN_CELLS = 9
SHOP_MIN_CELLS = 20
# Footprints with at most this many empty block columns between them belong to one row.
ROW_GAP = 1
# A footprint must survive this many erosion steps (4-neighbour), so a strip under 3 columns thick is a sliver.
THIN_STEPS = 1
# A street whose offset across the facing axis is under this many blocks is beside the end of a row, not in front.
FRONT_MIN_OFFSET = 1.0
# access lanes and footpaths; an ordinary street in reach fronts instead, unless the lane is much nearer
REAR_HIGHWAYS = frozenset({'service', 'track', 'footway', 'path', 'cycleway', 'bridleway', 'steps'})
# a back lane beats an ordinary street only when under this fraction of its distance
REAR_NEARER = 0.5
# a row is spread along one axis when that spread is at least this many times the other
ROW_AXIS_CLEAR = 2.0
# the door drafted for a feature building that neither a street face nor its class recipe gives one
DEFAULT_ENTRANCE = {'block': 'oak_door', 'leaves': 1}
PITCHED_RISE = 0.6
FLAT_RISE = 0.0
HOUSE_TAGS = frozenset({'house', 'residential', 'terrace', 'semidetached_house', 'detached'})
SPECIFIC_HOUSE = {
    'terrace': 'terrace',
    'semidetached_house': 'semi',
    'detached': 'detached',
}
PROFILE_ROOFS = frozenset({'flat', 'gable', 'hip', 'mansard', 'shed'})
PITCHED_FORMS = PROFILE_ROOFS - {'flat'}
ROOF_SHAPES = {
    'flat': 'flat',
    'gabled': 'gable',
    'gambrel': 'gable',
    'half-hipped': 'hip',
    'hipped': 'hip',
    'pyramidal': 'hip',
    'mansard': 'mansard',
    'shed': 'shed',
    'skillion': 'shed',
}
SHOP_BUILDINGS = frozenset({'retail', 'supermarket', 'kiosk', 'commercial'})
# These tags name equipment or service structures, not a generic building shell.
# Keep the rule-path refusals here; other amenity values can still describe occupied buildings.
NON_DWELLING_TAGS = {
    'amenity': frozenset({'bicycle_parking', 'shelter', 'waste_disposal', 'recycling', 'toilets'}),
    'man_made': frozenset({'street_cabinet', 'pumping_station', 'storage_tank'}),
    'power': frozenset({'substation', 'transformer', 'switchgear', 'generator'}),
}


def generate(buildings, streets=(), reader=None, plans=None) -> dict:
    """Turn footprints, lidar height, map tags and a district profile into specs.

    Each building mapping needs ``way_id``, ``cells`` (block columns), ``tags``,
    ``lidar_m`` (median DSM minus DTM, metres, or None) and ``profile`` (a
    validated district document, or None), and optionally ``outline`` (mapped rings). None, and a profile that omits the
    class, fall back to the land-use class default. ``streets`` is a list of
    polylines in block coordinates. Buildings within one block of each other are one row,
    except that houses with outlines must also share a wall.

    @param buildings: one mapping per footprint
    @param streets: polylines, each a sequence of (x, z) points
    @param reader: optional ``(building, streets) -> record`` (:mod:`row_read`), called once per house or building of a
        feature-path (commercial) row, except a building marked ``requested: False`` (kept for geometry only) that no
        built plan in ``plans`` covers. Such a building takes ``reader.cached(building, streets)``, an earlier run's
        read at no cost, when the reader has one, and class or district defaults otherwise; a spec holding one on
        defaults is named ``<name>_partial_<requested ways>`` and says so in its notes (#743). Its storeys, roof and other label keys go into the spec; where it is
        unsure or has no image the building keeps its own lidar and class values, never a neighbour's (#474).
        Houses take only roof kind and image-read colour, retaining house_build storeys and geometry (#566).
    @param plans: optional ``{way_id: plan name}`` of ways a built feature plan already covers (:mod:`plan_specs`).
        Each feature plan keeps all its buildings in one spec under its existing name,
        so ``reapply_feature`` re-lays the complete plan. Houses are not split (#461, #555).
    @returns: ``specs`` (``builder`` plus ``spec``; ``plan`` when the spec is a built plan's), ``needs_designer``
        (``way_id`` plus ``reason``) and, when a reader ran, ``reads`` (one record per read building) and
        ``read_summary`` (dry-run lines). ``read_scope`` says which emitted buildings were not requested, and
        which of those reused an earlier read or stayed on defaults. ``outside_selection`` names houses outside or crossing a requested box.
    """
    buildings = list(buildings)
    prepared = []
    seen = set()
    for raw in buildings:
        way_id = str(raw.get('way_id', '')).strip()
        if not way_id:
            prepared.append({'way_id': '', 'reason': 'missing way id', 'box': None})
            continue
        if way_id in seen:
            prepared.append({'way_id': way_id, 'reason': 'duplicate way id', 'box': None})
            continue
        seen.add(way_id)
        if raw.get('absent'):
            prepared.append({'way_id': way_id, 'reason': 'not in the vector map', 'box': None})
            continue
        prepared.append(_prepare(raw, way_id, streets))
    # Generic mapped neighbours belong to the same run even when their own tag
    # does not name a use. Borrow only the run's class, never its heights or roofs.
    from cell_features import home_cell, joins_nonhouse_run, nonhouse_runs
    by_home = defaultdict(list)
    raw_by_way = {str(raw.get('way_id', '')).strip(): raw for raw in buildings}
    for row in prepared:
        if row.get('box') and joins_nonhouse_run(row['tags']):
            by_home[home_cell(row['cells'])].append({**row, 'p': row['tags'], 'bbox': (row['box'][0], row['box'][1], row['box'][2] + 1, row['box'][3] + 1)})
    for members in by_home.values():
        for run in nonhouse_runs(members):
            classes = {row.get('cls') for row in run if not row.get('reason')}
            if len(classes) != 1 or not classes <= {'commercial', 'industrial'}:
                continue
            cls = next(iter(classes))
            for row in run:
                if row.get('reason') == 'missing tags' and row['tags'].get('building') == 'yes':
                    decided = _prepare(raw_by_way[row['way_id']], row['way_id'], streets, run_class=cls)
                    decided['class_note'] = f" Way {row['way_id']}: {cls} class from attached run; own geometry and height."
                    original = next(p for p in prepared if p['way_id'] == row['way_id'])
                    original.update(decided)
    groups = _components(prepared)
    if plans:
        # Regenerate an existing plan as a whole, including ways in separate
        # components. replace_paths refuses an incomplete plan before any write.
        by_plan = defaultdict(list)
        rest = []
        for group in groups:
            unplanned = []
            for row in group:
                plan = plans.get(row['way_id']) if row['path'] != 'house' else None
                if plan:
                    by_plan[plan].append(row)
                else:
                    unplanned.append(row)
            if unplanned:
                rest.extend(_components(unplanned))
        groups = list(by_plan.values()) + rest
    capped = []
    from cell_features import capped_nonhouse_runs, home_cell
    for group in groups:
        if not _uses_feature_builder(group, reader) or any(row['way_id'] in (plans or {}) for row in group):
            capped.append(group)
            continue
        members = [{**row, 'ref': 'w' + row['way_id'], 'p': row['tags'],
                    'bbox': (min(x for x, z in row['cells']), min(z for x, z in row['cells']),
                             max(x for x, z in row['cells']) + 1, max(z for x, z in row['cells']) + 1)}
                   for row in group]
        original_by_way = {row['way_id']: row for row in group}
        by_home = defaultdict(list)
        for row in members:
            by_home[home_cell(row['cells'])].append(row)
        for rows in by_home.values():
            # Keep the prepared rows so later refusal reasons reach the report.
            capped.extend([[original_by_way[row['way_id']] for row in part]
                           for part in capped_nonhouse_runs(rows)])
    groups = capped
    specs = []
    reads = []
    house_looks = {}
    for row in prepared:
        # A built plan's recorded spec is replaced whole, so every way it covers is read (#461).
        row['read_wanted'] = row.get('requested', True) or bool(
            plans and row['way_id'] in plans and row.get('path') != 'house')
    for group in groups:
        reason, axis = _row_reason(group, streets)
        if reason:
            for row in group:
                row['reason'] = reason
            continue
        if reader is not None and group[0]['path'] == 'house':
            for row in _order(group, axis):
                record = _read_row(row, streets, reader, reads)
                if record is not None:
                    _apply_house_read(row, record, house_looks)
        specs.extend(_emit(group, axis, streets, reader, reads, plans))
    needs = [{'way_id': row['way_id'], 'reason': row['reason']}
             for row in prepared if row.get('reason')]
    for item in specs:
        table = item['spec'].setdefault('evidence_reads', {})
        for label in item['spec']['ways'].values():
            table.setdefault(label, {}).setdefault('street_photos', [])
        if item['builder'] == 'house_build':
            for row in prepared:
                label = item['spec']['ways'].get(row['way_id'])
                if label is not None and row.get('roof_colour'):
                    table[label].update(row.get('read', {}).get('patch', {}).get('evidence_reads', {}))
                    table[label]['roof_colour'] = row['roof_colour']
    explicit = {str(raw['way_id']): raw['footprint'] for raw in buildings if raw.get('footprint')}
    for item in specs:
        spec = item['spec']
        for ref in list(spec['ways']):
            if ref in explicit:
                label = spec['ways'].pop(ref)
                spec.setdefault('footprints', {})[ref] = {**explicit[ref], 'label': label}
    report = {
        'specs': sorted(specs, key=lambda item: item['spec']['name']),
        'needs_designer': sorted(needs, key=lambda item: (item['way_id'], item['reason'])),
    }
    outside = [row['selection_boundary'] for row in buildings if row.get('selection_boundary')]
    if outside:
        report['outside_selection'] = outside
    if reads:
        import row_read
        report['reads'] = reads
        report['read_summary'] = [row_read.summary_line(rec) for rec in reads] + [_read_total(reads)]
    if reader is not None:
        emitted = [way for item in report['specs'] for way in item['spec']['ways']]
        parts = []
        for mark, phrase in (('reused', 'reused from an earlier read'),
                             ('on_default', 'kept for geometry with class or district defaults')):
            marked = {row['way_id'] for row in prepared if row.get(mark)}
            ways = sorted((way for way in emitted if way in marked), key=_way_order)
            if ways:
                parts.append(f"{len(ways)} not requested, {phrase}: ways {', '.join(ways)}")
                if mark == 'on_default':
                    parts.append('the spec is named partial: request every way of the row for a complete spec')
        lost = {row['way_id'] for row in prepared if row.get('shop_front_lost')}
        ways = sorted((way for way in emitted if way in lost), key=_way_order)
        if ways:
            parts.append(f"shop front NOT reused for ways {', '.join(ways)} (saved street frames missing or the "
                         'cached answer no longer matches): no band from that read; request them to read it again')
        if parts:
            report['read_scope'] = '; '.join([f'{len(reads)} building(s) read', *parts])
    from build_evidence import generated_summary
    report['evidence_summary'] = [line for item in report['specs']
                                  for line in generated_summary(item['spec'], item['builder'])]
    from build_evidence import street_read_gaps
    report['readiness_gaps'] = [{'plan': item['spec']['name'], **gap}
                              for item in report['specs'] if item['builder'] == 'feature_build'
                              for gap in street_read_gaps(item['spec'])]
    terrace_lines = [line for item in report['specs'] for line in item.get('group_summary') or []]
    if terrace_lines:
        report['terrace_summary'] = terrace_lines
    return report


def _way_order(way_id: str) -> tuple[int, str]:
    """Numeric map ids in number order."""
    return len(way_id), way_id


def _read_row(row: dict, streets, reader, reads: list[dict]) -> dict | None:
    """This building's read record: bought when requested, else an earlier run's, else None (on defaults)."""
    if row['read_wanted']:
        record = reader(row, streets)
        reads.append(record)
        return record
    cached = getattr(reader, 'cached', None)
    record = cached(row, streets) if cached else None
    row['reused' if record is not None else 'on_default'] = True
    if record and record.get('shop_front_lost'):
        row['shop_front_lost'] = True
    return record


def _partial(name: str, note: str, rows: list[dict]) -> tuple[str, str]:
    """A spec with buildings on defaults is not the whole feature's read: its name and note say so (#743)."""
    left = sorted((row['way_id'] for row in rows if row.get('on_default')), key=_way_order)
    if not left:
        return name, note
    asked = [f'w{way}' if way.isdigit() else _slug(way)
             for way in sorted((row['way_id'] for row in rows if row['read_wanted']), key=_way_order)]
    if len(asked) > 3:
        asked = [asked[0], hashlib.sha256(' '.join(asked).encode()).hexdigest()[:8]]
    return ('_'.join([name, 'partial', *asked]),
            f"{note} Partial read: ways {', '.join(left)} not requested, on class or district defaults.")


def _read_total(reads: list[dict]) -> str:
    """The dry-run total line for a row read: asks, tokens, dollars and seconds actually spent."""
    import row_read
    costs = [row_read.cost(rec) for rec in reads]
    return (f"read total: {len(reads)} building(s), {sum(c['asks'] for c in costs)} ask(s) "
            f"({sum(c['cached'] for c in costs)} cached), {sum(c['tokens'] for c in costs)} tokens, "
            f"${round(sum(c['cost_usd'] for c in costs), 4)}, {round(sum(c['elapsed_s'] for c in costs), 1)} s")


def load_buildings(index, *, way_ids=None, bbox=None, footprints=None, lidar=None, profile_at=None, rises=None):
    """Read the footprints a request needs, including a row that crosses the edge.

    Pass way ids and/or explicit footprint rings, or an inclusive block box. A selected footprint pulls
    in touching houses so a terrace is not cut into a shorter row; a footprint pulled in that way is marked
    ``requested: False`` so :func:`generate` buys no image read for it. Box requests mark each house with
    columns outside the box; generate reports those ways as outside_selection. Explicit
    non-house way lists retain their exact membership. A missing way is returned with ``absent`` set, and
    :func:`generate` reports it as not in the vector map. Lidar and the district
    profile are sampled per footprint that was found.

    @param index: vector-map index with ``buildings``, ``cells()`` and ``streets``
    @param way_ids: map way ids, or None
    @param footprints: optional reference-to-{label, rings} table in Minecraft X/Z; can accompany way ids
    @param bbox: inclusive ``(x0, z0, x1, z1)``, or None
    @param lidar: optional ``cells -> metres or None`` (tests); default reads the cache
    @param profile_at: optional ``(tx, tz) -> profile or None`` (tests)
    @param rises: optional ``cells -> {column: metres}`` (tests); sampled for buildings whose class has a
        body recipe only, default reads the lidar cache
    @returns: ``(building mappings, street polylines)`` for :func:`generate`
    @raises ValueError: when no input is supplied, geometry is invalid, or a box is mixed with ids/rings
    """
    if bbox is not None and (way_ids is not None or footprints is not None):
        raise ValueError('pass way ids/footprints or a bounding box, not both')
    if bbox is None and way_ids is None and footprints is None:
        raise ValueError('pass way ids, footprints or a bounding box')
    from house_footprints import footprint_columns
    explicit = {} if footprints is None else footprints
    explicit_columns = footprint_columns(explicit)
    records = _index_records(index) if way_ids is not None or bbox is not None else []
    if bbox is None:
        way_ids = list(way_ids or [])
    if way_ids is not None:
        wanted = {str(way) for way in way_ids}
        selected = [row for row in records if row['way_id'] in wanted]
    else:
        x0, z0, x1, z1 = bbox
        lo_x, hi_x = min(x0, x1), max(x0, x1)
        lo_z, hi_z = min(z0, z1), max(z0, z1)
        selected = [row for row in records
                    if any(lo_x <= x <= hi_x and lo_z <= z <= hi_z for x, z in row['cells'])]
    requested = {row['way_id'] for row in selected}
    chosen = _touching(records, requested)
    if way_ids is not None:
        # Explicit non-house plans name their complete membership. Pulling a
        # touching neighbour here would consume an existing or separately capped plan.
        chosen = [row for row in chosen if row['way_id'] in wanted
                  or row['tags'].get('building') in HOUSE_TAGS]
    absent = []
    if way_ids is not None:
        present = {row['way_id'] for row in records}
        absent = [{'way_id': str(way), 'cells': set(), 'tags': {}, 'lidar_m': None,
                   'profile': None, 'absent': True}
                  for way in way_ids if str(way) not in present]
    chosen.extend({'way_id': ref, 'cells': cols,
                   'tags': {'building': 'house'}, 'footprint': explicit[ref]}
                  for ref, cols in explicit_columns.items())
    lidar_fn = lidar or _lidar_median
    profile_fn = profile_at or _profile_at
    rises_fn = rises or _lidar_rises
    profiles = {}
    buildings = []
    for row in chosen:
        sample = lidar_fn(row['cells'])
        cell = _cell_of(row['cells'])
        if cell not in profiles:
            profiles[cell] = profile_fn(cell)
        buildings.append({
            'way_id': row['way_id'],
            'cells': row['cells'],
            'tags': row['tags'],
            'lidar_m': sample,
            'profile': profiles[cell],
        })
        if row.get('footprint'):
            buildings[-1]['footprint'] = row['footprint']
        elif row['way_id'] not in requested:
            buildings[-1]['requested'] = False
        if _outline(row):
            buildings[-1]['outline'] = _outline(row)
        if bbox is not None and row['tags'].get('building') in HOUSE_TAGS:
            outside = sum(not (lo_x <= x <= hi_x and lo_z <= z <= hi_z) for x, z in row['cells'])
            if outside:
                buildings[-1]['selection_boundary'] = {
                    'way_id': row['way_id'], 'outside_columns': outside,
                    'total_columns': len(row['cells']),
                    'relation': 'outside' if outside == len(row['cells']) else 'crosses edge',
                }
        if _body_params(row['tags']):
            heights = rises_fn(row['cells'])
            if heights:
                buildings[-1]['rises'] = heights
    buildings.extend(absent)
    streets = _nearby_streets(getattr(index, 'streets', ()) or (), chosen)
    return buildings, streets


def write_specs(report: dict, directory: Path, replace: dict | None = None) -> list[str]:
    """Write each builder spec. An existing spec file is left untouched, except a built plan's own.

    Needs-designer rows stay in the printed report. They are not written as
    spec files.

    @param report: :func:`generate` result
    @param directory: output directory, created when missing
    @param replace: ``{plan: path}`` (:func:`plan_specs.replace_paths`): a spec for one of these plans is
        written over its recorded spec file, wherever that is, so a rebuild of the plan uses it (#461)
    @returns: spec paths written
    @raises SystemExit: when any other spec path already exists
    """
    directory = Path(directory)
    replace = replace or {}
    paths = [Path(replace[item['plan']]) if item.get('plan') in replace
             else directory / f"{item['spec']['name']}.json" for item in report['specs']]
    existing = [path for item, path in zip(report['specs'], paths)
                if path.exists() and item.get('plan') not in replace]
    if existing:
        raise SystemExit(f'{existing[0]}: already exists; not replacing a spec')
    directory.mkdir(parents=True, exist_ok=True)
    for item, path in zip(report['specs'], paths):
        path.write_text(json.dumps(item['spec'], indent=2) + '\n')
    return [str(path) for path in paths]


def brief_report(report: dict) -> dict:
    """The default print: what was drafted and what still needs a designer.

    Spec bodies, per-building read records (``reads``) and ``evidence_summary`` are left out, except the
    evidence parts that say something is missing, kept as ``warnings``.

    @param report: :func:`generate` result, with any ``plan_summary``, ``plans_skipped`` and ``wrote`` added
    @returns: ``specs`` as ``builder``, ``name``, ``ways`` (and ``footprints`` or ``plan`` when set),
        ``warnings`` as ``name / label: ...`` lines, plus the report's short lists unchanged
    """
    specs = []
    for item in report['specs']:
        spec = item['spec']
        row = {'builder': item['builder'], 'name': spec['name'], 'ways': spec['ways']}
        if spec.get('footprints'):
            row['footprints'] = sorted(spec['footprints'])
        if item.get('plan'):
            row['plan'] = item['plan']
        specs.append(row)
    brief = {'specs': specs}
    warnings = []
    for line in report.get('evidence_summary', []):
        where, text = line.split(' evidence: ', 1)
        parts = [p for p in text.split('; ') if 'WARNING' in p or p.startswith('street photo absent')]
        if parts:
            warnings.append(f"{where}: {'; '.join(parts)}")
    brief['warnings'] = warnings
    for key in ('needs_designer', 'outside_selection', 'readiness_gaps', 'read_scope', 'read_summary', 'terrace_summary',
                'plan_summary', 'plans_skipped', 'wrote'):
        if key in report:
            brief[key] = report[key]
    return brief


def main(argv=None) -> int:
    """Print a brief report (``--full`` for all of it); write specs with ``--write``. Never places blocks.

    The world is already selected by the scripts wrapper (``--world``).

    @param argv: arguments after ``--world`` has been taken off
    @returns: process status, 0 on success
    """
    parser = argparse.ArgumentParser(
        description='Write typology specs from footprints, lidar and the district profile. '
                    'Dry run unless --write. Never places blocks.')
    parser.add_argument('--ways', nargs='+', help='map way ids')
    parser.add_argument('--footprints', type=Path, help='JSON reference-to-{label, rings} table in Minecraft X/Z')
    parser.add_argument('--register', nargs='+', help='building-register ids whose outlines supply house footprints')
    parser.add_argument('--bbox', nargs=4, type=int, metavar=('X0', 'Z0', 'X1', 'Z1'),
                        help='inclusive block box')
    parser.add_argument('--out', type=Path, help='spec directory (default: the world site/builds)')
    parser.add_argument('--write', action='store_true', help='write spec files (default: print only)')
    parser.add_argument('--full', action='store_true',
                        help='print the whole report, with spec bodies, read records and evidence lines '
                             '(default: names, needs_designer and summary lines)')
    reads = parser.add_mutually_exclusive_group()
    reads.add_argument('--read', action='store_true',
                       help='ask the designer model for the reads; needed under UNATTENDED, where the default is none')
    reads.add_argument('--no-read', action='store_true',
                       help='skip per-building house roof and shop reads (lidar, aerial and cached designer asks); '
                            'use class and district defaults, omitting unsupported shop fascias')
    parser.add_argument('--read-cache', type=Path,
                        help='directory for cached read asks (default: the world instance/row-read-cache)')
    street_read = parser.add_mutually_exclusive_group()
    street_read.add_argument('--fascia-read', dest='street_read', action='store_true',
                             help='read street-level fronts (default; retained for existing commands)')
    street_read.add_argument('--no-street-read', dest='street_read', action='store_false',
                             help='skip street-level frames and asks; report the missing read as a readiness gap')
    parser.set_defaults(street_read=True)
    parser.add_argument('--replan', action='store_true',
                        help='write one complete spec per built feature plan, named for that plan; '
                             'with --write each replaces the plan\'s recorded spec, so reapply_feature re-lays the '
                             'plan from this read (the world repo\'s git diff is the record). Other ways stay one '
                             'row spec. Never places blocks')
    args = parser.parse_args(argv)
    if args.bbox is not None and any(v is not None for v in (args.ways, args.footprints, args.register)):
        parser.error('pass --bbox or --ways/--footprints/--register')
    if all(v is None for v in (args.bbox, args.ways, args.footprints, args.register)):
        parser.error('pass --ways, --footprints, --register or --bbox')
    footprints = json.loads(args.footprints.read_text()) if args.footprints else None
    if args.register:
        from house_footprints import register_footprints
        registered, missing = register_footprints(args.register)
        if missing:
            parser.error('needs footprint: ' + ', '.join(missing))
        footprints = {**(footprints or {}), **registered}
    if args.replan and footprints:
        parser.error('--replan requires map ways; explicit footprints keep their own plan')
    read = args.read or not (args.no_read or is_unattended())
    if not read and not args.no_read:
        if args.replan and args.write:
            parser.error('UNATTENDED: --replan --write replaces recorded specs; pass --read or --no-read')
        from build_roles import resolve_roles
        print(f'UNATTENDED: model reads skipped; pass --read to ask {resolve_roles().designer}', file=sys.stderr)
    built, way_plan = {}, None
    skipped = []
    if args.replan:
        import plan_specs
        built, skipped = plan_specs.built_plans()
        way_plan, more = plan_specs.way_plans(built)
        skipped += more
        if args.ways:
            selected_plans = {way_plan[way] for way in args.ways if way in way_plan}
            args.ways = sorted(set(args.ways) | {way for plan in selected_plans for way in built[plan]['ways']})
    import osm_footprints
    buildings, streets = load_buildings(
        osm_footprints.OSMIndex(),
        way_ids=args.ways,
        **({'footprints': footprints} if footprints is not None else {}),
        bbox=tuple(args.bbox) if args.bbox is not None else None,
    )
    reader = None
    if read:
        import row_read
        reader = row_read.default_reader((buildings, streets), cache_dir=args.read_cache,
                                        fascia=args.street_read)
    report = generate(buildings, streets, reader, way_plan)
    replace = None
    if args.replan:
        replace = plan_specs.replace_paths(report, built)
        report['plan_summary'] = [plan_specs.summary_line(item, replace.get(item['plan']))
                                  for item in report['specs'] if item.get('plan')]
        report['plans_skipped'] = skipped
    if args.write:
        from script_env import ROOT
        out = args.out or (Path(ROOT) / 'site' / 'builds')
        report = {**report, 'wrote': write_specs(report, out, replace)}
    print(json.dumps(report if args.full else brief_report(report), indent=2))
    return 0


def _prepare(raw: dict, way_id: str, streets=(), *, run_class=None) -> dict:
    """One footprint's decision, or the first reason it cannot be decided."""
    cells = _as_cells(raw.get('cells'))
    base = {'way_id': way_id, 'reason': None, 'box': None, 'cells': cells or set(), 'tags': {},
            'outline': _outline(raw), 'requested': raw.get('requested', True)}
    tags = dict(raw.get('tags') or {})
    box = _footprint(cells, tags.get('building') in HOUSE_TAGS) if cells else None
    base.update(box=box, tags=tags)
    cls, class_reason = _class_of(tags)
    if class_reason == 'missing tags' and run_class is not None:
        cls, class_reason = run_class, None
    if class_reason and _non_dwelling_tag(tags):
        base.update(reason=class_reason, non_dwelling=True)
        return base
    if box is None:
        base['reason'] = 'odd footprint'
        return base
    if class_reason:
        base['reason'] = class_reason
        return base
    section, source, section_reason = _appearance(raw.get('profile'), cls)
    if section_reason:
        base['reason'] = section_reason
        return base
    body = _body_evidence(cls, tags, raw, streets)
    lidar_note = None
    if body:
        # lidar eave and ridge are the body's height truth; building:levels is not needed and does not veto
        levels, level_reason, levels_source = terrace_body.storeys_from_eave(body[0]), None, 'body'
    else:
        levels, level_reason = _levels(tags)
        if level_reason == 'missing building:levels':
            where = 'district profile' if source == 'district' else 'class default'
            levels, level_reason = _single_storey(section, where)
            levels_source = source
        else:
            levels_source = 'tag'
        if level_reason is None:
            lidar_note = _lidar_agrees(raw.get('lidar_m'), levels)
    # An eave count, a tag, or a pinned district default is refused when it sits
    # outside the district range. The class default is only a fallback.
    if level_reason is None and source == 'district' and _outside_storeys(section, levels):
        level_reason = 'storeys outside the district range'
    if level_reason:
        base['reason'] = level_reason
        return base
    house = cls == 'residential' and tags.get('building') in HOUSE_TAGS
    if house and levels != HOUSE_STOREYS:
        base['reason'] = 'house builder is two storeys'
        return base
    form, roof_source, roof_reason = _roof_form(tags, section, source)
    if roof_reason:
        base['reason'] = roof_reason
        return base
    family, wall, material_reason = _material(section)
    if material_reason:
        base['reason'] = material_reason
        return base
    if body and form not in PITCHED_FORMS:
        form = 'gable'   # the lidar ridge says pitched; a district default of flat does not override it
    slope = 'pitched' if form in PITCHED_FORMS else 'flatish'
    resolved = roof_blocks(family, slope)
    if not resolved.get('known') or not resolved.get('ok'):
        base['reason'] = 'palette has no roof material for this slope'
        return base
    if source == 'district':
        profile_name = str((raw.get('profile') or {}).get('name') or '').strip() or 'district'
    else:
        profile_name = 'land-use class default'
    base.update(
        cls=cls, levels=levels, form=form, roof_source=roof_source, family=family, wall=wall,
        path='house' if house else 'body' if body else 'feature',
        rises=raw.get('rises') if body else None, body_params=body[2] if body else None,
        eave_m=body[0] if body else None, ridge_m=body[1] if body else None,
        profile_name=profile_name, section_source=source, levels_source=levels_source,
        lidar_note=lidar_note,
    )
    if house:
        base['roof_colour'] = {'source': source + ' default', 'family': family,
                               'evidence': 'image roof family not read'}
    return base


def _as_cells(raw) -> set[tuple[int, int]] | None:
    """Block columns, or None when the footprint is not a set of integer columns."""
    if not isinstance(raw, (set, list, tuple)) or isinstance(raw, (str, bytes)):
        return None
    cells = set()
    for item in raw:
        if not isinstance(item, (tuple, list)) or len(item) != 2:
            return None
        x, z = item
        if type(x) is not int or type(z) is not int:
            return None
        cells.add((x, z))
    return cells


def _body_params(tags: dict) -> dict | None:
    """The class's terrace-house body recipe for a building's own tags, or None (class has none)."""
    cls, _why = land_use.building_class(tags)
    return land_use.body_recipe(cls) if cls else None


def _body_evidence(cls, tags: dict, raw: dict, streets=()):
    """``(eave_m, ridge_m, recipe)`` when the class has a body recipe and lidar reads as a pitched body, else None.

    Lidar is read over the body columns, not the front strip, using the front the street gives this
    building. A ``roof:shape=flat`` tag, a ridge less than the recipe's ``min_rise_m`` above the eave,
    missing lidar, no street to face, or a footprint wider than the recipe's ``max_span_m`` (a large shop
    or unit is not a house-like body) leaves the building on its ordinary path. Keyed on the land-use
    class table, so a new class gains the typology by adding a ``body`` row, not by code.
    """
    params = land_use.body_recipe(cls) if cls else None
    cells = _as_cells(raw.get('cells'))
    rises = raw.get('rises')
    if params is None or tags.get('roof:shape') == 'flat' or not cells or not isinstance(rises, dict):
        return None
    if terrace_body.wider_than(cells, params['max_span_m']):
        return None
    front, _reason = _front(cells, streets, None)
    heights = terrace_body.eave_ridge(rises, cells, front, params) if front else None
    if heights is None or not terrace_body.reads_pitched(*heights, params):
        return None
    return heights[0], heights[1], params


def _footprint(cells: set[tuple[int, int]], house: bool) -> tuple[int, int, int, int] | None:
    """Bounding box of a footprint the builder can fit, else None (sliver or multi-part shape).

    Any orientation is accepted. A house fills enough of its bounding box; a shop needs enough columns.
    A footprint in more than one separate part is not one building.
    """
    if len(cells) < (HOUSE_MIN_CELLS if house else SHOP_MIN_CELLS) or _parts(cells) != 1 \
            or not _eroded(cells, THIN_STEPS):
        return None
    xs = [x for x, _z in cells]
    zs = [z for _x, z in cells]
    x0, x1, z0, z1 = min(xs), max(xs), min(zs), max(zs)
    if house and len(cells) < HOUSE_MIN_FILL * (x1 - x0 + 1) * (z1 - z0 + 1):
        return None
    return (x0, z0, x1, z1)


def _eroded(cells: set[tuple[int, int]], steps: int) -> set[tuple[int, int]]:
    """Columns left after dropping, ``steps`` times, every column with a 4-neighbour outside the footprint."""
    for _ in range(steps):
        cells = {(x, z) for x, z in cells
                 if all(n in cells for n in ((x + 1, z), (x - 1, z), (x, z + 1), (x, z - 1)))}
    return cells


def _parts(cells: set[tuple[int, int]]) -> int:
    """Number of separate pieces, joining columns that touch at a corner."""
    left = set(cells)
    parts = 0
    while left:
        parts += 1
        stack = [left.pop()]
        while stack:
            x, z = stack.pop()
            for dx in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    if (x + dx, z + dz) in left:
                        left.remove((x + dx, z + dz))
                        stack.append((x + dx, z + dz))
    return parts


def _non_dwelling_tag(tags: dict) -> tuple[str, str] | None:
    """The non-dwelling ``(key, token)``, unless explicit house or shop evidence wins.

    A shop tag on an unspecified building is occupied-building evidence. On a
    shed, roof or service structure it conflicts with the non-dwelling tag, so
    a designer must decide. Semicolon-separated values are matched ignoring case.
    """
    building = tags.get('building')
    if building in HOUSE_TAGS or building in SHOP_BUILDINGS:
        return None
    if building in (None, '', 'yes') and tags.get('shop'):
        return None
    for key, values in NON_DWELLING_TAGS.items():
        for token in str(tags.get(key) or '').split(';'):
            token = token.strip().lower()
            if token in values:
                return key, token
    return None


def _class_of(tags: dict) -> tuple[str | None, str | None]:
    """Class from the building's own tags, or a needs-designer reason.

    A land-use polygon and a house number are not consulted: those would guess
    a class the tags did not name. Known non-dwelling structures need a designer
    rather than the commercial or body defaults, unless explicit house or shop
    evidence overrides them (see :func:`_non_dwelling_tag`).
    """
    refused = _non_dwelling_tag(tags)
    if refused:
        return None, f'non-dwelling structure ({refused[0]}={refused[1]}) needs designer'
    cls, why = land_use.building_class(tags)
    if cls:
        return cls, None
    if tags.get('building') in land_use.OUTBUILDING_VALUES:
        return None, 'outbuilding'
    if why == 'unlisted':
        return None, 'unknown class'
    return None, 'missing tags'


def _appearance(profile, cls: str) -> tuple[dict | None, str | None, str | None]:
    """District class section, or the land-use class default when the profile does not speak.

    A profile that has a section for the class is used as written, including when
    that section cannot supply a palette. A missing profile, or a profile that
    omits the class, falls back to :func:`land_use.typology_defaults`.

    @param profile: district document, or None
    @param cls: land-use class id
    @returns: ``(section, source, reason)``; source is ``district`` or ``class``
    """
    if isinstance(profile, dict):
        classes = profile.get('classes')
        section = classes.get(cls) if isinstance(classes, dict) else None
        if isinstance(section, dict):
            palette = section.get('palette')
            if not isinstance(palette, list) or not palette:
                return None, None, 'no district palette'
            return section, 'district', None
    section = land_use.typology_defaults(cls)
    if not section or not isinstance(section.get('palette'), list) or not section.get('palette'):
        return None, None, 'no class default'
    return section, 'class', None


def _single_storey(section: dict, where: str) -> tuple[int | None, str | None]:
    """The storey count when min and max agree, else a needs-designer reason.

    @param section: district class section or class-default section
    @param where: ``district profile`` or ``class default``, named in the reason
    @returns: ``(levels, None)`` or ``(None, reason)``
    """
    storeys = section.get('storeys') if isinstance(section, dict) else None
    if not isinstance(storeys, dict):
        return None, f'{where} does not give a single storey count'
    low, high = storeys.get('min'), storeys.get('max')
    if type(low) is not int or type(high) is not int or low < 1 or high < 1 or low > high:
        return None, f'{where} does not give a single storey count'
    if low != high:
        return None, f'{where} storeys min and max differ'
    return low, None


def _levels(tags: dict) -> tuple[int | None, str | None]:
    """Whole ``building:levels``, or a reason."""
    raw = tags.get('building:levels')
    if raw is None or raw == '':
        return None, 'missing building:levels'
    if isinstance(raw, bool):
        return None, 'building:levels is not a whole number'
    if isinstance(raw, int) or (isinstance(raw, float) and raw.is_integer()):
        levels = int(raw)
    elif isinstance(raw, str) and raw.isdigit():
        levels = int(raw)
    else:
        return None, 'building:levels is not a whole number'
    if levels < 1:
        return None, 'building:levels is not a whole number'
    return levels, None


def _lidar_agrees(lidar_m, levels: int) -> str | None:
    """Advisory note when median lidar is missing or more than a storey off the count.

    The caller records this on the spec. It is never a reason to refuse the building.
    """
    if isinstance(lidar_m, bool) or not isinstance(lidar_m, (int, float)) or not math.isfinite(lidar_m):
        return 'missing lidar height'
    if abs(float(lidar_m) - levels * STOREY_M) > LIDAR_TOL_M:
        return 'lidar height disagrees with building:levels'
    return None


def _outside_storeys(section: dict, levels: int) -> bool:
    """True when the district section states a storey range and the count sits outside it."""
    storeys = section.get('storeys')
    if storeys is None:
        return False
    if not isinstance(storeys, dict):
        return True
    low, high = storeys.get('min'), storeys.get('max')
    return type(low) is not int or type(high) is not int or not low <= levels <= high


def _roof_form(tags: dict, section: dict, source: str) -> tuple[str | None, str | None, str | None]:
    """Roof form, where it came from, and a reason when it cannot be chosen.

    ``roof:shape`` wins. Otherwise the district or the class default must list
    exactly one form.

    @param source: ``district`` or ``class``, recorded when the form is not from a tag
    """
    raw = tags.get('roof:shape')
    if raw not in (None, ''):
        if not isinstance(raw, str) or raw not in ROOF_SHAPES:
            return None, None, 'unknown roof:shape'
        return ROOF_SHAPES[raw], 'tag', None
    roofs = section.get('roofs')
    if not isinstance(roofs, list) or not roofs:
        return None, None, 'missing roof form' if source == 'district' else 'no class default'
    if len(roofs) != 1:
        if source == 'class':
            return None, None, 'class default lists more than one roof form'
        return None, None, 'district lists more than one roof form'
    if roofs[0] not in PROFILE_ROOFS:
        return None, None, 'unknown roof form'
    return roofs[0], source, None


def _material(section: dict) -> tuple[str | None, str | None, str | None]:
    """First palette entry that is a catalogue roof family, plus its full block.

    The profile lists the palette in choice order. A block that is not a roof
    family is skipped; if none match, the building is needs-designer.
    """
    palette = section.get('palette')
    if not isinstance(palette, list) or not palette:
        return None, None, 'no district palette'
    families = load_catalogue()['families']
    for entry in palette:
        if not isinstance(entry, str) or not entry.strip():
            continue
        key = normalise_material(entry)
        family = key if key in families else next(
            (name for name, row in families.items() if row.get('full') == key), None)
        if family:
            return family, families[family]['full'], None
    return None, None, 'palette has no roof material'


def _outline(row: dict):
    """A building's mapped rings (map record or explicit footprint), or None when only columns are known."""
    return row.get('outline') or (row.get('footprint') or {}).get('rings') or None


def _detached(a: dict, b: dict) -> bool:
    """True when both outlines are known and they share no wall."""
    first, second = _outline(a), _outline(b)
    if not first or not second:
        return False
    from house_footprints import shares_wall
    return not shares_wall(first, second)


def _components(prepared: list[dict]) -> list[list[dict]]:
    """Rows: decided footprints of one kind within ROW_GAP empty columns of each other.

    A house is a neighbour only of what its outline shares a wall with (:func:`_detached`).

    A terrace, semi or detached count depends on every neighbour, so a house row that sits next to a
    refused footprint is refused with it. Shops and bodies are built one by one, so a refused
    neighbour does not hold them back. A refused non-dwelling structure (a shelter or substation) is
    not a terrace or semi neighbour, so it holds no house row back either (#528).
    """
    boxed = [row for row in prepared if row.get('box')]
    by_way = {row['way_id']: row for row in boxed}
    owner = {}
    for row in boxed:
        for cell in row['cells']:
            owner.setdefault(cell, row['way_id'])
    reach = range(-ROW_GAP - 1, ROW_GAP + 2)
    near = {way: set() for way in by_way}
    for row in boxed:
        for x, z in row['cells']:
            for dx, dz in itertools.product(reach, repeat=2):
                other = owner.get((x + dx, z + dz))
                if other and other != row['way_id']:
                    near[row['way_id']].add(other)
    for way, others in near.items():
        others -= {other for other in others
                   if 'house' in (by_way[way].get('path'), by_way[other].get('path'))
                   and _detached(by_way[way], by_way[other])}
    parent = {row['way_id']: row['way_id'] for row in boxed if not row['reason']}

    def find(way_id: str) -> str:
        while parent[way_id] != way_id:
            parent[way_id] = parent[parent[way_id]]
            way_id = parent[way_id]
        return way_id

    for way in parent:
        for other in near[way]:
            if other in parent and _row_kind(by_way[other]) == _row_kind(by_way[way]):
                parent[find(way)] = find(other)
    groups = defaultdict(list)
    for way in parent:
        groups[find(way)].append(by_way[way])
    rows = []
    for group in groups.values():
        if group[0]['path'] == 'house' and any(
                by_way[other]['reason'] and not by_way[other].get('non_dwelling')
                for row in group for other in near[row['way_id']]):
            for row in group:
                row['reason'] = 'attached building cannot be decided'
            continue
        rows.append(group)
    return rows


def _row_axis(group: list[dict]) -> str | None:
    """``x`` or ``z``, the way the row's footprints are spread (centroids), or None for one building."""
    if len(group) < 2:
        return None
    centres = [_centroid(row['cells']) for row in group]
    spread_x = max(c[0] for c in centres) - min(c[0] for c in centres)
    spread_z = max(c[1] for c in centres) - min(c[1] for c in centres)
    return 'x' if spread_x >= spread_z else 'z'


def _row_reason(group: list[dict], streets) -> tuple[str | None, str | None]:
    """Why a clean component still cannot be one spec, and its row axis."""
    axis = _row_axis(group)
    if len({row['profile_name'] for row in group}) > 1:
        return 'districts differ', axis
    if group[0]['path'] == 'house':
        kind = _house_kind(group)
        if kind is None:
            return 'tag disagrees with the footprint', axis
        if len({row['levels'] for row in group}) > 1:
            return 'storeys differ', axis
        if len({row['form'] for row in group}) > 1:
            return 'roof forms differ', axis
    front, front_reason = _row_front(group, streets, axis)
    if front_reason:
        return front_reason, axis
    return None, axis


def _house_kind(group: list[dict]) -> str | None:
    """Terrace, semi or detached when every explicit tag agrees with the row."""
    count = len(group)
    kind = 'detached' if count == 1 else 'semi' if count == 2 else 'terrace'
    specific = {SPECIFIC_HOUSE[row['tags']['building']]
                for row in group if row['tags'].get('building') in SPECIFIC_HOUSE}
    if specific and specific != {kind}:
        return None
    return kind


def _row_front(group: list[dict], streets, axis: str | None) -> tuple[str | None, str | None]:
    """The front a row shares: the one most of its footprints give for the street each faces.

    A row spread clearly along one axis keeps the perpendicular rule for every footprint. A row
    spread about evenly in x and z (a street running at an angle to the grid) is rotated, so each
    footprint takes whichever cardinal its own street direction leans on, and the row follows the
    majority. One building, or no footprint with a front of its own, falls back to the whole row's
    centroid and its reason. A row whose centroid has no front (the nearest street sits off one end)
    can now get one from its footprints; a clearly straight row keeps the perpendicular rule for each.
    """
    whole = _front(_cells_of(group), streets, axis)
    if len(group) < 2:
        return whole
    centres = [_centroid(row['cells']) for row in group]
    spread_x = max(c[0] for c in centres) - min(c[0] for c in centres)
    spread_z = max(c[1] for c in centres) - min(c[1] for c in centres)
    clear = max(spread_x, spread_z) >= ROW_AXIS_CLEAR * min(spread_x, spread_z)
    votes = Counter(_front(row['cells'], streets, axis if clear else None)[0] for row in group)
    votes.pop(None, None)
    if not votes:
        return whole
    best = max(votes.values())
    leaders = [side for side, count in votes.items() if count == best]
    return (whole[0] if whole[0] in leaders else sorted(leaders)[0]), None


def _front(cells: set[tuple[int, int]], streets, axis: str | None) -> tuple[str | None, str | None]:
    """Cardinal facing the nearest street; perpendicular to the row when there is one.

    The street's direction from the centroid picks whichever allowed axis it leans on more, so a
    diagonal road still gives a front. Only no street in reach, or a centroid on the street, has none.
    """
    hit = _facing(_centroid(cells), streets)
    if hit is None or hit[0] > FRONT_REACH:
        return None, 'no street to face'
    _dist, px, pz = hit
    cx, cz = _centroid(cells)
    dx, dz = px - cx, pz - cz
    if axis == 'x' or (axis is None and abs(dz) >= abs(dx)):
        dx = 0.0
    else:
        dz = 0.0
    if max(abs(dx), abs(dz)) < FRONT_MIN_OFFSET:
        return None, 'no clear front'
    if dz:
        return ('S' if dz > 0 else 'N'), None
    return ('E' if dx > 0 else 'W'), None


def _centroid(cells: set[tuple[int, int]]) -> tuple[float, float]:
    """Centre of the block columns."""
    return (sum(x + 0.5 for x, _z in cells) / len(cells),
            sum(z + 0.5 for _x, z in cells) / len(cells))


class RearLine(list):
    """A street polyline for a back lane or footpath (:data:`REAR_HIGHWAYS`): it gives way to an ordinary street."""


def _facing(origin: tuple[float, float], streets) -> tuple[float, float, float] | None:
    """The street point a building at ``origin`` faces: distance and point.

    An ordinary street within FRONT_REACH wins over a back lane, unless the lane is less than
    ``REAR_NEARER`` times as far (a mews or farm on its own service road keeps its lane). With no
    ordinary street in reach, the nearest lane of any kind is used.
    """
    ordinary = _closest(origin, [line for line in streets if not isinstance(line, RearLine)])
    rear = _closest(origin, [line for line in streets if isinstance(line, RearLine)])
    if ordinary is None or ordinary[0] > FRONT_REACH:
        return rear if rear is not None else ordinary
    if rear is not None and rear[0] < REAR_NEARER * ordinary[0]:
        return rear
    return ordinary


def _closest(origin: tuple[float, float], streets) -> tuple[float, float, float] | None:
    """Distance and closest point on any street segment, or None when there are none."""
    ox, oz = origin
    best = None
    for line in streets:
        points = list(line)
        for start, end in zip(points, points[1:]):
            ax, az = start
            bx, bz = end
            dx, dz = bx - ax, bz - az
            denom = dx * dx + dz * dz
            portion = 0.0 if denom == 0 else max(0.0, min(1.0, ((ox - ax) * dx + (oz - az) * dz) / denom))
            px, pz = ax + portion * dx, az + portion * dz
            dist = math.hypot(px - ox, pz - oz)
            if best is None or dist < best[0]:
                best = (dist, px, pz)
    return best


def _row_kind(row: dict) -> str:
    """``house`` or ``shop``: what a row can be grouped with.

    A terrace-body shop and a plain feature shop are both shops: touching ordinary non-house buildings across tags are one run
    (cell prep and the run guard say so), whatever appearance recipe each building takes (#567).
    """
    from cell_features import joins_nonhouse_run
    if row['path'] == 'house':
        return 'house'
    return 'shop' if joins_nonhouse_run(row['tags']) else 'single:' + row['way_id']


def _uses_feature_builder(group: list[dict], reader) -> bool:
    """Whether a run emits one feature spec: any plain feature shop, or bodies with per-building reads.

    A run of terrace-body shops alone, read by nobody, keeps the house_build body recipe. A run that mixes
    body and feature shops is one feature_build spec; each building keeps its own storeys and roof form.
    """
    return any(row['path'] == 'feature' for row in group) or (
        any(row['path'] == 'body' for row in group) and reader is not None)


def _emit(group: list[dict], axis: str | None, streets, reader=None, reads=None, plans=None) -> list[dict]:
    """The house_build or feature_build spec(s) for a decided row: one, or one per built plan plus the rest."""
    ordered = _order(group, axis)
    front, _reason = _row_front(group, streets, axis)
    labels = []
    ways = {}
    for index, row in enumerate(ordered):
        label = chr(ord('a') + index) if index < 26 else f'h{index + 1}'
        labels.append(label)
        ways[row['way_id']] = label
        row['label'] = label
    kind, phrase = _kind(ordered)
    name = _spec_name(kind, ordered, feature=_uses_feature_builder(ordered, reader))
    note = _note(ordered, phrase)
    if ordered[0]['path'] == 'house':
        note = _read_note(ordered, phrase)
        name, note = _partial(name, note, ordered)
        pitch = PITCHED_RISE if ordered[0]['form'] in PITCHED_FORMS else FLAT_RISE
        if kind == 'terrace':
            spec, summary = _terrace_spec(
                name, note, ordered, ways, labels, front, pitch)
            return [{'builder': 'house_build', 'spec': spec, 'group_summary': summary}]
        spec = {
            'name': name,
            'notes': note,
            'ways': ways,
            'roofs': {row['label']: row['family'] for row in ordered},
            'roof_pitch': {row['label']: _terrace_pitch(row, pitch) for row in ordered},
            'groups': [{'nos': labels, 'mode': 'each', 'front': front}],
        }
        return [{'builder': 'house_build', 'spec': spec}]
    if all(row['path'] == 'body' for row in ordered) and reader is None:
        return [{'builder': 'house_build', 'spec': _body_spec(name, note, ordered, ways, front)}]
    # A shop row that would take the terrace-body recipe is read per building instead (#474): the read's
    # storeys, roof kind and zones are feature_build keys; a building with no read keeps the lidar storeys
    # and ridge the body evidence gave it, never a neighbour's.
    if reader is not None:
        for row in ordered:
            record = _read_row(row, streets, reader, reads)
            if record is not None:
                _apply_read(row, record)
        name, note = _partial(name, _read_note(ordered, phrase), ordered)
    spec = {
        'name': name,
        'notes': note,
        'ways': ways,
        'storeys': {row['label']: row['levels'] for row in ordered},
        'roofs': {row['label']: {
            'kind': 'pitched' if row['form'] in PITCHED_FORMS else 'flat',
            'material': row['family'],
        } for row in ordered},
        'groups': [{'nos': labels, 'mode': 'each', 'front': front}],
        'wall': ordered[0]['wall'],
    }
    spec.update(_class_facade(ordered, front))
    for row in ordered:
        _merge_patch(spec, row['label'], row.get('read', {}).get('patch', {}))
        dressed = land_use.street_face_defaults(
            row['cls'], row['tags'], columns=len(row['cells']), height=row['levels'] * STOREY_M)
        if dressed and dressed['kind'] == 'shop':
            signs = spec.setdefault('signs', {}).setdefault(row['label'], {})
            if 'fascia_rows' not in signs:
                signs['fascia_rows'] = 0
            if signs['fascia_rows'] == 0:
                row['fascia_omission'] = (f"way {row['way_id']}: fascia presence unknown: band omitted "
                                         '(no positive fascia presence read)')
                spec['notes'] += '; ' + row['fascia_omission']
    # A corner run can face more than one street. Only a positive customer-front
    # read replaces a building's vote; unverified buildings keep the mapped run front.
    by_front = defaultdict(list)
    for row in ordered:
        checked = (spec.get('evidence_reads', {}).get(row['label']) or {}).get('front_street') or {}
        by_front[checked.get('face', front)].append(row['label'])
    spec['groups'] = [{'nos': nos, 'mode': 'each', 'front': face} for face, nos in by_front.items()]
    _default_roof_stairs(spec)
    return _split_plans(spec, ordered, plans or {}, phrase)


def _read_note(rows: list[dict], phrase: str) -> str:
    """The spec note for these buildings with each one's own read notes appended."""
    return ' '.join([_note(rows, phrase)] + [x['read']['notes'] for x in rows if x.get('read', {}).get('notes')]
                    + [row['fascia_omission'] for row in rows if row.get('fascia_omission')])


def _default_roof_stairs(spec: dict) -> None:
    """Every pitched roof fits its stairs (``stairs: "fit"``, #472) unless a spec already chose a rule or a frame.

    One block higher is an accepted cost, and an unattended run must not ask. A flat roof carries no
    stair rule (the loader refuses one). The read's ``slope`` rule is replaced by the read itself.
    """
    for roof in spec['roofs'].values():
        if roof.get('kind') != 'pitched':
            roof.pop('stairs', None)
        elif 'frame' not in roof:
            roof['stairs'] = 'fit'


def _split_plans(spec: dict, ordered: list[dict], plans: dict, phrase: str) -> list[dict]:
    """One complete spec per built feature plan, then the rest as the row spec.

    A rebuild re-lays each existing plan from its own spec, so a row spec that no plan is named for is
    never built (#461). Each split spec keeps the row's front and each building's
    own tables under fresh labels. With no ``plans`` the row spec comes back whole.
    """
    covered = [row for row in ordered if str(row['way_id']) in plans]
    if not covered:
        return [{'builder': 'feature_build', 'spec': spec}]
    out = []
    by_plan = defaultdict(list)
    for row in covered:
        by_plan[plans[str(row['way_id'])]].append(row)
    for plan, rows in by_plan.items():
        note = _read_note(rows, phrase)
        out.append({'builder': 'feature_build', 'plan': plan,
                    'spec': _subset(spec, plan, note,
                                    {row['label']: chr(ord('a') + i) if i < 26 else f'h{i + 1}'
                                     for i, row in enumerate(rows)})})
    rest = [row for row in ordered if row not in covered]
    if rest:
        name, note = _partial(_spec_name(_kind(rest)[0], rest, feature=True), _read_note(rest, phrase), rest)
        out.append({'builder': 'feature_build',
                    'spec': _subset(spec, name, note, {row['label']: row['label'] for row in rest})})
    return out


def _subset(spec: dict, name: str, note: str, relabel: dict[str, str]) -> dict:
    """A spec holding only the labels in ``relabel`` (old label -> new), with every label-keyed table cut to them.

    A table is label-keyed when it is a mapping whose keys are all labels of the row; any other key
    (``wall``, lists) is copied as it is.
    """
    labels = set(spec['ways'].values())
    out = {'name': name, 'notes': note,
           'ways': {way: relabel[label] for way, label in spec['ways'].items() if label in relabel}}
    for key, value in spec.items():
        if key in ('name', 'notes', 'ways'):
            continue
        if key == 'groups':
            out['groups'] = [{**group, 'nos': [relabel[n] for n in group['nos'] if n in relabel]}
                             for group in value if any(n in relabel for n in group['nos'])]
        elif isinstance(value, dict) and value and set(value) <= labels:
            table = {relabel[label]: item for label, item in value.items() if label in relabel}
            if table:
                out[key] = table
        else:
            out[key] = value
    return out


def _apply_house_read(row: dict, record: dict, looks: dict) -> None:
    """Take only a house's own image roof colour and roof kind; share one family per read look.

    The roof type is the look key, so family spellings cannot create extra tiles for one look.
    Missing image reads retain a clearly recorded class/district fallback, never measured colour.
    """
    row['read'] = record
    field = record.get('fields', {}).get('roof_material') or {}
    roof = record.get('patch', {}).get('roofs') or {}
    source = field.get('rests_on')
    family = roof.get('material')
    look = field.get('look')
    if source == 'image' and family:
        from roof_material import roof_type_blocks
        if look in load_catalogue()['types']:
            family = looks.setdefault(look, roof_type_blocks(look)['family'])
        slope = 'pitched' if roof.get('kind') == 'pitched' else 'flatish'
        if roof_blocks(family, slope).get('ok'):
            row['family'] = family
            row['form'] = 'gable' if roof.get('kind') == 'pitched' else 'flat'
            row['roof_source'] = 'read'
            row['roof_colour'] = {'source': 'image', 'family': family, 'read_family': roof['material'],
                                  'look': look, 'evidence': field.get('evidence', '')}
            return
    record.setdefault('unsure', []).append('house roof colour unresolved: class or district default retained')
    row['roof_colour'] = {'source': row['section_source'] + ' default', 'family': row['family'],
                          'evidence': 'image roof family unavailable'}


def _apply_read(row: dict, record: dict) -> None:
    """Take a building's own read into its row before the spec is written (storeys, roof kind, family).

    The record's ``patch`` carries the label-keyed spec keys; :func:`_merge_patch` writes them after the
    class facade so a read key wins over a class default for that label only.
    """
    row['read'] = record
    patch = record.get('patch') or {}
    if 'storeys' in patch:
        row['levels'] = patch['storeys']
        row['levels_source'] = 'read'
    roofs = patch.get('roofs')
    if roofs:
        row['form'] = 'gable' if roofs.get('kind') == 'pitched' else 'flat'
        row['family'] = roofs.get('material', row['family'])
        row['roof_source'] = 'read'


def _merge_patch(spec: dict, label: str, patch: dict) -> None:
    """Write one building's label-keyed patch into the spec; a dict value merges over the generated one."""
    for key, value in patch.items():
        table = spec.setdefault(key, {})
        old = table.get(label)
        table[label] = {**old, **value} if isinstance(old, dict) and isinstance(value, dict) else value


def _class_facade(ordered: list[dict], front: str | None) -> dict:
    """``signs`` and ``facade_plan`` from each class's shopfront recipe (#431), and a front door.

    A class's ``sign`` palette (wood, text colour) goes into ``signs`` for every label. Its ``facade``
    recipe becomes ``facade_plan`` only for a building the class ``street_face`` recipe does not
    already dress: a storey-1 row on a street face switches the builder's shopfront off, and the
    generator cannot tell which faces the builder will treat as street faces (a corner shop has
    two). A dressed shop keeps the storey window grid above its band and on its other faces (#466).
    A stair-stepped front takes the rows too: the builder runs the rhythm along the steps.
    The builder places doors only from entrances or a dressed shop front, so every other building gets
    one plain entrance (:data:`DEFAULT_ENTRANCE`) on its own front: the one its photo read checked,
    else the row's. A building whose class was borrowed from the attached run gets that entrance alone,
    never the class's shopfront glazing or awning.
    All are defaults; a hand spec replaces a label's row.

    @param ordered: the row's decided buildings with ``label``
    @param front: the row's front, ``N``/``S``/``E``/``W``
    @returns: a mapping with ``signs`` and/or ``facade_plan``, or ``{}``
    """
    signs, plan = {}, {}
    for row in ordered:
        palette = land_use.sign_palette(row['cls'])
        if palette:
            signs[row['label']] = palette
        checked = (row.get('read', {}).get('patch', {}).get('evidence_reads') or {}).get('front_street') or {}
        face = checked.get('face', front)
        if face not in tuple('NSEW'):
            continue
        dressed = land_use.street_face_defaults(
            row['cls'], row['tags'], columns=len(row['cells']), height=row['levels'] * STOREY_M)
        if not dressed:
            recipe = {} if row.get('class_note') else land_use.facade_recipe(row['cls']) or {}
            recipe = {**recipe, 'entrance': recipe.get('entrance') or DEFAULT_ENTRANCE}
            plan[row['label']] = _facade_plan(recipe, row['levels'], face)
    extra = {}
    if signs:
        extra['signs'] = signs
    if plan:
        extra['facade_plan'] = plan
    return extra


def _facade_plan(recipe: dict, storeys: int, front: str) -> dict:
    """One label's ``facade_plan``: glazing rows on every face and one entrance on the front.

    The front takes the ground row on storey 1 and the upper row above it; the other three faces take
    the side row (or the upper row when the recipe has no side row) on every storey. A face with no
    row would get no windows, so a recipe with no glazing at all gives no faces.
    """
    front_rows = recipe.get('front')
    side = recipe.get('side') or (front_rows or {}).get('upper')
    faces = {}
    for face in 'NSEW':
        if face == front and front_rows:
            rows = [{'storey': 1, **front_rows['ground']}] + [
                {'storey': n, **front_rows['upper']} for n in range(2, storeys + 1)]
        elif side:
            rows = [{'storey': n, **side} for n in range(1, storeys + 1)]
        else:
            continue
        faces[face] = {'glazing': rows}
    body = {'faces': faces} if faces else {}
    entrance = recipe.get('entrance')
    if entrance:
        door = {
            'id': 'front', 'face': front, 'leaves': entrance['leaves'], 'block': entrance['block'],
            'provenance': {'source': 'inference', 'confidence': 'low', 'evidence_ids': [],
                           'unresolved_reason': ''},
        }
        if entrance.get('awning'):
            door['awning_like'] = dict(entrance['awning'])
        body['entrances'] = [door]
    return body


def _terrace_spec(
        name: str, note: str, ordered: list[dict], ways: dict, labels: list[str],
        front: str, pitch: float, floor_y=None) -> tuple[dict, list[str]]:
    """House_build terrace recipe: shared ridges along pitch/floor runs (#506, #562).

    Each maximal consecutive run with the same pitch, and with
    floor spread at most ``TERRACE_FLOOR_SPREAD_MAX`` blocks, is one ``mode:
    group`` roof; each house keeps its own family, laid along the shared ridge by
    ``house_build``. Class-default rows keep each house's ordinary family (no pair
    alternation from ``terrace_roofs``). Multi-house groups use chimney mode
    ``party_walls`` (only walls inside the group); a one-house group uses
    ``none``. Ridge jog from a staggered or bent union is out of scope here:
    ``house_build`` already falls back from a rotated roof that would jog, and
    predicting grid-distance jogs needs a planned roof.

    @param floor_y: optional ``(row) -> int`` injector for tests; default is
        ``floor_reference`` under the build name. A missing terrain cache means
        no floor split and ``floor spread unknown`` lines.
    @returns: house_build spec and dry-run group summary lines
    """
    pitches = {row['label']: _terrace_pitch(row, pitch) for row in ordered}
    roofs = {row['label']: row['family'] for row in ordered}
    floors, floor_known = _terrace_floors(name, ordered, floor_y)
    runs = _terrace_runs(ordered, pitches, floors, floor_known)
    groups = []
    chimneys = {}
    summary = []
    for index, run in enumerate(runs, start=1):
        nos = [row['label'] for row in run]
        groups.append({'nos': nos, 'mode': 'group', 'front': front})
        option = 'party_walls' if len(nos) >= 2 else 'none'
        for label in nos:
            chimneys[label] = option
        summary.append(_terrace_group_line(index, run, floors, floor_known))
    return {
        'name': name,
        'notes': note,
        'ways': ways,
        'roofs': roofs,
        'roof_pitch': pitches,
        'groups': groups,
        'chimneys': chimneys,
    }, summary


def _terrace_pitch(row: dict, fallback: float) -> float:
    """Per-house pitch from the row form; ``fallback`` when the form is unset."""
    form = row.get('form')
    if form in PITCHED_FORMS:
        return PITCHED_RISE
    if form == 'flat':
        return FLAT_RISE
    return fallback


def _terrace_floors(name: str, ordered: list[dict], floor_y) -> tuple[dict, bool]:
    """Median lidar floor Y per label, or unknown when terrain is missing.

    @param name: build name passed to ``floor_reference``
    @param ordered: terrace houses left-to-right (or southwards)
    @param floor_y: optional ``(row) -> int``; default calls ``floor_reference``
    @returns: ``{label: y}`` (empty when unknown) and whether floors are known
    """
    sample = floor_y
    if sample is None:
        from floor_reference import floor_reference

        def sample(row):
            return floor_reference(name, row['label'], row['cells'])

    floors = {}
    try:
        for row in ordered:
            floors[row['label']] = int(sample(row))
    except SystemExit:
        # Missing DTM cache (or other floor_reference refusal): lidar is advisory.
        return {}, False
    return floors, True


def _terrace_runs(
        ordered: list[dict], pitches: dict, floors: dict, floor_known: bool) -> list[list[dict]]:
    """Split a terrace into maximal same-pitch, shallow-floor runs (tile family does not split, #562).

    @param ordered: houses left-to-right (or southwards)
    @param pitches: roof pitch per label
    @param floors: floor Y per label when known
    @param floor_known: False skips the burial split (lidar advisory)
    @returns: non-empty runs of consecutive houses
    """
    runs = [[ordered[0]]]
    for row in ordered[1:]:
        prev = runs[-1][-1]
        # Tile material never breaks a ridge (#562): house_build lays each house's own family along one roof.
        split = pitches[row['label']] != pitches[prev['label']]
        if not split and floor_known:
            ys = [floors[item['label']] for item in runs[-1]] + [floors[row['label']]]
            if max(ys) - min(ys) > TERRACE_FLOOR_SPREAD_MAX:
                split = True
        if split:
            runs.append([row])
        else:
            runs[-1].append(row)
    return runs


def _terrace_group_line(
        index: int, run: list[dict], floors: dict, floor_known: bool) -> str:
    """One dry-run line: house count and floor spread for a terrace group."""
    n = len(run)
    houses = 'house' if n == 1 else 'houses'
    if not floor_known:
        return f'terrace group {index}: {n} {houses}, floor spread unknown'
    ys = [floors[row['label']] for row in run]
    lo, hi = min(ys), max(ys)
    return f'terrace group {index}: {n} {houses}, floor y {lo}..{hi} (spread {hi - lo})'


def _body_spec(name: str, note: str, ordered: list[dict], ways: dict, front: str) -> dict:
    """A house_build spec for terrace-house bodies: one roof per building, numbers from lidar and the class recipe (#333)."""
    block = {}
    for row in ordered:
        # re-read the lidar for the row's final front, which can differ from the one a lone building had
        eave, ridge = (terrace_body.eave_ridge(row['rises'], row['cells'], front, row['body_params'])
                       or (row['eave_m'], row['ridge_m']))
        block[row['label']] = terrace_body.recipe(eave, ridge, row['cells'], front, row['body_params'])
    return {
        'name': name,
        'notes': note + ' Terrace-house body from lidar eave and ridge (lib/builds/terrace_body.py).',
        'ways': ways,
        'roofs': {row['label']: row['family'] for row in ordered},
        'roof_pitch': {label: item.pop('roof_pitch') for label, item in block.items()},
        'body': block,
        'groups': [{'nos': [row['label'] for row in ordered], 'mode': 'each', 'front': front}],
    }


def _order(group: list[dict], axis: str | None) -> list[dict]:
    """Left to right, or southwards when the row runs that way."""
    def key(row):
        cx, cz = _centroid(row['cells'])
        return (cz, cx, row['way_id']) if axis == 'z' else (cx, cz, row['way_id'])
    return sorted(group, key=key)


def _kind(group: list[dict]) -> tuple[str, str]:
    """Filename token and the phrase used in the spec note."""
    if group[0]['path'] == 'house':
        kind = _house_kind(group)
        phrase = {'semi': 'semi-detached', 'terrace': 'terrace', 'detached': 'detached'}[kind]
        return kind, phrase
    if group[0]['cls'] == 'commercial' and any(
            row['tags'].get('shop') or row['tags'].get('building') in SHOP_BUILDINGS for row in group):
        if any(row['levels'] >= 2 for row in group):
            return 'shop', 'shop with flats above'
        return 'shop', 'shop'
    return group[0]['cls'], group[0]['cls']


def _note(group: list[dict], phrase: str) -> str:
    """Provenance a person can read. The builders do not interpret it."""
    ways = ', '.join(row['way_id'] for row in group)
    roof = _roof_sentence(group)
    return (f"Typology {phrase}. Ways {ways}. {roof} {_material_sentence(group)}"
            f"{_storey_clause(group)}{_lidar_clause(group)}"
            + "".join(row.get('class_note', '') for row in group))


def _roof_sentence(group: list[dict]) -> str:
    """One sentence naming the roof form and whether a tag, the district or the class default chose it."""
    labels = {
        'tag': 'roof:shape',
        'district': 'the district profile',
        'class': 'the land-use class default',
    }
    sources = {row['roof_source'] for row in group}
    if 'read' in sources:
        unread = [row['way_id'] for row in group if row['roof_source'] != 'read']
        tail = f" Not read, class or district default: ways {', '.join(unread)}." if unread else ''
        if group[0]['path'] == 'house':
            return f"Roof kind per house from its own read (lidar and aerial, where read).{tail}"
        return ("Roof kind and storeys per building from its own read (lidar and aerial, where read), "
                f"not from its neighbours.{tail}")
    if len(sources) == 1:
        source = labels[next(iter(sources))]
    else:
        source = ' or '.join(labels[key] for key in ('tag', 'district', 'class') if key in sources)
    forms = list(dict.fromkeys(row['form'] for row in group))
    if len(forms) == 1:
        return f"Roof {forms[0]} from {source}."
    return "Roofs follow each building's roof:shape."


def _material_sentence(group: list[dict]) -> str:
    """Palette provenance. A class-table fallback is named; a district profile keeps its own name."""
    row = group[0]
    if all(r.get('roof_source') == 'read' for r in group):
        return ''
    if row.get('section_source') == 'class':
        return f"Material {row['family']} from the land-use class default ({row['cls']})."
    return f"Material {row['family']} from the district palette ({row['profile_name']})."


def _storey_clause(group: list[dict]) -> str:
    """Name storeys that were not taken from building:levels. Empty when every count is a tag."""
    rows = [row for row in group if row.get('levels_source') in ('district', 'class')]
    if not rows:
        return ''
    if len(rows) == len(group) and len({(row['levels'], row['levels_source']) for row in rows}) == 1:
        where = 'the district profile' if rows[0]['levels_source'] == 'district' else 'the land-use class default'
        return f" Storeys {rows[0]['levels']} from {where}."
    bits = []
    for row in rows:
        where = 'the district profile' if row['levels_source'] == 'district' else 'the land-use class default'
        bits.append(f"Way {row['way_id']} storeys {row['levels']} from {where}.")
    return ' ' + ' '.join(bits)


def _lidar_clause(group: list[dict]) -> str:
    """Advisory lidar sentences. Missing and disagreeing heights are notes, not refusals."""
    notes = [row.get('lidar_note') for row in group]
    if not any(notes):
        return ''
    phrases = {
        'missing lidar height': 'Lidar height missing.',
        'lidar height disagrees with building:levels': 'Lidar height disagrees with building:levels.',
    }

    def sentence(note: str) -> str:
        return phrases.get(note, note if note.endswith('.') else note + '.')

    if len(set(notes)) == 1 and notes[0]:
        return ' ' + sentence(notes[0])
    bits = [f"Way {row['way_id']}: {sentence(note)}"
            for row, note in zip(group, notes) if note]
    return ' ' + ' '.join(bits)


def _cells_of(group: list[dict]) -> set[tuple[int, int]]:
    cells = set()
    for row in group:
        cells.update(row['cells'])
    return cells


def _spec_name(kind: str, ordered: list[dict], *, feature: bool) -> str:
    """Filename / registry id for a generated spec.

    Rows emitting feature specs use their lowest map ref, matching the cell
    registry's combined plan ID. House specs keep ``typology_<kind>_<slug>``.
    """
    way_id = ordered[0]['way_id']
    if feature:
        from plan_refs import norm_ref
        return min(norm_ref(row['way_id']) for row in ordered)
    return f'typology_{kind}_{_slug(way_id)}'


def _slug(way_id: str) -> str:
    """A filename token from a map way id."""
    cleaned = re.sub(r'[^A-Za-z0-9]+', '_', way_id).strip('_')
    return cleaned or 'way'


def _index_records(index) -> list[dict]:
    """Footprints from a vector-map index, one record per building that has cells."""
    import osm_footprints
    by_index = defaultdict(set)
    for (x, z), i in index.cells().items():
        by_index[i].add((int(x), int(z)))
    records = []
    for i, (_rings, props) in enumerate(index.buildings):
        cells = by_index.get(i)
        if not cells:
            continue
        tags = osm_footprints.osm_tags(props)
        way_id = str(props.get('osm_way_id') or props.get('osm_id') or '')
        if not way_id:
            continue
        records.append({'way_id': way_id, 'cells': cells, 'tags': tags, 'outline': _rings})
    return records


def _touching(records: list[dict], selected: set[str]) -> list[dict]:
    """Selected footprints plus every footprint within ROW_GAP columns of one of them.

    Between two house-tagged footprints the outlines must also share a wall.
    """
    owner = {}
    for row in records:
        for cell in row['cells']:
            owner.setdefault(cell, row['way_id'])
    by_way = {row['way_id']: row for row in records}
    seen = set(selected)
    frontier = set(selected)
    while frontier:
        nxt = set()
        for way_id in frontier:
            row = by_way[way_id]
            for x, z in row['cells']:
                for dx, dz in itertools.product(range(-ROW_GAP - 1, ROW_GAP + 2), repeat=2):
                    other = owner.get((x + dx, z + dz))
                    if other and other not in seen and not (
                            row['tags'].get('building') in HOUSE_TAGS
                            and by_way[other]['tags'].get('building') in HOUSE_TAGS
                            and _detached(row, by_way[other])):
                        seen.add(other)
                        nxt.add(other)
        frontier = nxt
    return [row for row in records if row['way_id'] in seen]


def _cell_of(cells: set[tuple[int, int]]) -> tuple[int, int]:
    """World-grid cell of a footprint's centroid."""
    import cellmath
    xs = [x for x, _z in cells]
    zs = [z for _x, z in cells]
    return cellmath.cell_of(int(sum(xs) / len(xs)), int(sum(zs) / len(zs)))


def _nearby_streets(streets, chosen: list[dict]) -> list[list[tuple[float, float]]]:
    """Street polylines whose segment box meets the selection, padded by the front reach."""
    cells = [cell for row in chosen for cell in row['cells']]
    if not cells:
        return []
    xs = [x for x, _z in cells]
    zs = [z for _x, z in cells]
    x0, x1, z0, z1 = min(xs), max(xs), min(zs), max(zs)
    kept = []
    for _name, highway, points in streets:
        if len(points) < 2:
            continue
        near = False
        for start, end in zip(points, points[1:]):
            min_x, max_x = min(start[0], end[0]), max(start[0], end[0])
            min_z, max_z = min(start[1], end[1]), max(start[1], end[1])
            if max_x >= x0 - FRONT_REACH and min_x <= x1 + FRONT_REACH \
                    and max_z >= z0 - FRONT_REACH and min_z <= z1 + FRONT_REACH:
                near = True
                break
        if near:
            line = [(float(x), float(z)) for x, z in points]
            kept.append(RearLine(line) if highway in REAR_HIGHWAYS else line)
    return kept


def _lidar_median(cells: set[tuple[int, int]]) -> float | None:
    """Median DSM minus DTM over the footprint, or None when the cache cannot say."""
    values = list(_lidar_rises(cells).values())
    return float(statistics.median(values)) if values else None


def _lidar_rises(cells: set[tuple[int, int]]) -> dict[tuple[int, int], float]:
    """DSM minus DTM (metres) at each footprint column the cache covers, or an empty dict."""
    import numpy as np
    import lidar_provider as lp
    xs = [x for x, _z in cells]
    zs = [z for _x, z in cells]
    x0, x1, z0, z1 = min(xs), max(xs), min(zs), max(zs)
    try:
        client = lp.tile_client(download=False)
        east0, north0, east1, north1 = lp.mc_box_en(x0, z0, x1, z1)
        if client.missing('DTM', east0, north0, east1, north1) \
                or client.missing('DSM', east0, north0, east1, north1):
            return {}
        heights = lp.mc_heights_float(client, x0, z0, x1, z1)
    except (LookupError, FileNotFoundError, OSError, RuntimeError):
        return {}
    dsm = np.asarray(heights['dsm'], dtype=float)
    dtm = np.asarray(heights['dtm'], dtype=float)
    values = {}
    for x, z in cells:
        i, j = x - x0, z - z0
        if not (0 <= i < dsm.shape[0] and 0 <= j < dsm.shape[1]):
            continue
        rise = float(dsm[i, j] - dtm[i, j])
        if math.isfinite(rise):
            values[(x, z)] = rise
    if len(values) * 2 < len(cells):
        return {}
    return values


def _profile_at(cell: tuple[int, int]):
    """The active world's district profile for one cell, or None."""
    import garden_sources
    return garden_sources.load_district(cell)


if __name__ == '__main__':
    raise SystemExit(main())
