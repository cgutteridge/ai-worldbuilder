"""Structure complexes as journalled features: spec, readiness, apply, undo (#598).

Follow-up C of ``docs/plans/bridges-and-tunnels.md``. A saved spec is
``site/builds/structure_<tx>_<tz>_<n>.json`` (negative cell coordinates use the usual
``m`` prefix). It holds one structure complex: its members' evidence records, recipe
parameters, and, for a rail-carrying member, the line features it abuts. The builder runs the
pure planner (:mod:`structure_plan`) over journal-owned built ground with cached lidar fallback at apply time, turns the plan
into a :class:`site_kit.Plan`, and applies it through the same path as a crossing: one named
feature across every touched cell, a tiled structure backup, read-back with retry, and one
undo. Nothing here replaces the writers in :mod:`site_kit`.

Header:

* ``kind`` ``structure``, ``name``, ``cell`` ``[tx, tz]`` (the cell the feature is listed
  under), ``n`` (starts at 1; ``name`` is ``structure_<tx>_<tz>_<n>``)
* ``members``: one row per structure: ``structure`` (a :func:`structure_evidence.to_dict`
  record), optional ``recipe`` and ``params`` (see :func:`structure_plan.resolve_params`),
  optional ``material_hint`` (block parameters read from the evidence frames, under ``params``),
  optional ``split_out``. A rail-carrying member also needs ``abutments``, exactly two, in the
  crossing form (``feature``, ``line_id``, ``source``, ``ends``): the landed railway features
  whose recorded gap ends the structure must fit.
* ``generated_building_join_pins``: optional provenance for the generated portion of
  ``building_join_pins``. Explicit resaves replace only those generated columns;
  explicit pins remain constraints. Legacy flat-deck pins can be recovered from
  the saved deck level; uncertain legacy endpoint histories refuse before saving.
* ``planned_decks``: planned top and underside by way id for members over a railway.
  The shared :mod:`planned_decks` reader supplies these to the railway planner ahead
  of lidar. Changed levels require an explicit ``--resave-decks`` then railway re-plan.
* ``params``: overrides for every member. ``evidence``: free map tags and frame ids.
* ``join_pins``: written by :func:`split_member`. Each row records a join cut when a member
  was split out of a complex: ``member``, ``with``, ``neighbour`` (the other feature's name),
  ``kind`` (``route`` or ``volume``), ``at``, ``level`` (route joins), ``direction`` and
  ``cell``. A route join with a ``level`` builds exactly at that level.
* ``build_alone``: a nonempty reason that lets a member with ``join_pins`` build before its
  neighbour exists (it still builds to the recorded level).
* ``surface``: optional ``[[x, z, y], ...]`` ground levels that replace lidar terrain at those
  columns. A bridge split out of a station (#605) records the station's platform tops and track
  formation here. Current journal-owned built levels take precedence over these planned levels.

**Readiness.** A rail-carrying member refuses (:class:`NotReady`, nothing written) until both
abutting line features are landed and their recorded ends match. A member with ``join_pins``
refuses until each neighbour feature is landed, unless ``build_alone`` is set. A bridge
over rails requires current landed rails under every crossed track at the saved deck
clearance; missing paths or stale deck metadata require a railway re-plan.

**Ownership.** The journal owns the plan's solid blocks in three dimensions. Its clear air (headroom
over decks and approaches, cuttings, bores) is written as air, and the air over a crossed route
(``clear_under``) is not written at all, because the crossed route's own blocks live there. An air
write never owns a position in the journal, so every protected air position is also recorded in the
entry's ``protected_air`` meta and added to the layers' owned view (:func:`protected_states`). Ground,
trees and decor read the journal's owned positions, so ground stays below a bridge and above a tunnel
and crowns outside the volume are kept. Undo restores the entry's own prior state, a tree cleared
from the volume included.
Path bridges yield columns that collide with landed structure volume or a saved non-path sibling
bridge's blocks and clearance. The inference report names the owner; separate bridge specs can then
be applied in either order without replacing the road deck or its parapet.
Yielding must preserve the evidence centre line and approaches through their landings. A collision
there, including one confined to supports below the deck, refuses the member for replanning.

  python3 scripts/structure_build.py --world WORLD PATH
  python3 scripts/structure_build.py --world WORLD PATH --apply
"""
from __future__ import annotations

import argparse
import copy
import json
import math
import os
import sys
from pathlib import Path

import cellmath
import structure_plan
from crossing_feature import NotReady, _parse_abutment, feature_name, require_ready as _require_line
from site_kit import Plan

KIND = 'structure'
BUILDER = 'structure_build'
_CARRIERS = ('road', 'path', 'rail', 'water')
_STATUS = ('measured', 'inferred', 'unknown')
# Minimum terrain margin beyond member points; ground_box also includes recipe approaches.
GROUND_MARGIN = 72


class StructureRefused(ValueError):
    """The plan has a failed member. Nothing is written."""


def feature_cell(name):
    """Home cell of a canonical structure feature name, or None for another name.

    @param name: plan name, for example ``structure_53_m33_1``
    @returns: ``(tx, tz)`` whose :func:`structure_name` with the trailing number is ``name``
    """
    import re
    match = re.fullmatch(r'structure_(m?\d+)_(m?\d+)_(\d+)', name or '')
    if not match:
        return None
    tx, tz, n = match.groups()
    cell = tuple(-int(v[1:]) if v[0] == 'm' else int(v) for v in (tx, tz))
    return cell if structure_name(cell, int(n)) == name else None


def structure_name(cell, n: int) -> str:
    """Stable id for the complex that starts in a cell: ``structure_<tx>_<tz>_<n>``."""
    return feature_name(KIND, cell, n)


def proposals_from_evidence(ways, ground=None, *, frames=(), cell_size=None) -> list:
    """Propose complete connected complexes from explicit map and lidar evidence.

    Home is the cell with most distinct deck columns (cell order breaks ties).
    Number complexes per home in numeric member-id order before filtering by cell.
    Source tags and frame ids travel with the candidate into its saved spec.
    """
    from collections import Counter
    from structure_evidence import build_structures, connected_complexes, to_dict
    mapped = {str(w['osm_id']): copy.deepcopy(w.get('tags') or {}) for w in ways}
    counts, out = {}, []
    for members in connected_complexes(build_structures(ways, ground, cell_size=cell_size)):
        columns = set().union(*(s.deck for s in members))
        coverage = Counter(cellmath.cell_of(x, z, size=cell_size) for x, z in columns)
        home = min(coverage, key=lambda c: (-coverage[c], c))
        n = counts.get(home, 0) + 1
        counts[home] = n
        name = structure_name(home, n)
        refs = [s.osm_id for s in members]
        evidence_ids = set(refs) | {c.osm_id for s in members for c in s.crosses}
        out.append({'id': name, 'kind': KIND, 'name': name, 'cell': list(home),
                    'home': list(home), 'n': n, 'cells': [list(c) for c in sorted(coverage)],
                    'member_ids': [s.id for s in members], 'refs': ['w' + r for r in refs],
                    'label': f'{members[0].form.replace("_", " ")} ({len(members)} members)',
                    'bbox': [min(x for x, z in columns), min(z for x, z in columns),
                             max(x for x, z in columns), max(z for x, z in columns)],
                    'area': len(columns),
                    'members': [{'structure': to_dict(s)} for s in members],
                    'evidence': {'osm': {r: mapped[r] for r in sorted(evidence_ids) if r in mapped},
                                 'frames': sorted(set(frames))}})
    return out


def proposal(cell, reg, *, source=None, frame=None, frames=(), ground=None) -> list:
    """Read cached map lines and return complexes touching ``cell``; no live calls.

    Combine full ways across clips before grouping so cell boundaries do not cut
    a connected complex into independent proposals. Duplicate ways use the longest
    geometry, with deterministic content tie breaks. Explicit source/frame inputs
    provide the fixture seam. Missing clips yield no proposals.
    The cell-independent complexes are reused within a process while the clips are unchanged.
    """
    from vector_map_clips import memo_over_clips
    from world_frame import load_frame
    if source is None:
        from vector_map_clips import vector_map_clip_root
        try:
            sources = sorted(vector_map_clip_root(reg.root).glob('*/*.geojson'))
        except FileNotFoundError:
            return []
    else:
        sources = [Path(source)]
    if not sources:
        return []
    frame = frame or load_frame(Path(reg.root) / 'config/world-frame.json')
    frames = tuple(frames)

    def build():
        return proposals_from_evidence(_ways_from_clips(sources, frame), ground, frames=frames)

    def touches(item):
        return list(cell) in item['cells']

    if ground is not None:
        return [p for p in build() if touches(p)]
    return memo_over_clips(('structure', frames), sources, frame, build, touches)


def _ways_from_clips(sources, frame) -> list:
    """Every mapped way in the clips, one geometry per way id."""
    from structure_evidence import read_map_ways
    ways = {}
    def rank(way):
        length = sum(math.dist(a, b) for a, b in zip(way['points'], way['points'][1:]))
        return length, len(way['points']), json.dumps(way, sort_keys=True)
    for path in sources:
        for way in read_map_ways(path, frame):
            key = str(way['osm_id'])
            old = ways.get(key)
            if old is None or rank(way) > rank(old):
                ways[key] = way
    return list(ways.values())


# Blocks between a rail member's end column and the landed line's last inside rail cell.
END_REACH = 6.0


def landed_abutments(member, reg):
    """The two abutments of a rail-carrying member, read from landed line gap records.

    A landed railway feature records each bridge or tunnel gap it leaves with its rail ends
    (track, cell, level, direction into the gap). The landed end nearest each of the member's
    two end columns (within :data:`END_REACH`) gives that end's abutment, naming the feature
    that recorded it: one feature when the gap lies in one planning box. No match, or two ends
    about equally near, gives None, so the caller refuses and nothing is guessed (#643).

    @param member: validated member row of a rail-carrying structure
    @param reg: cell journal
    @returns: two abutment dicts in start, end order, or None
    """
    st = member['structure']
    if reg is None or st['carrier'] != 'rail':
        return None
    from railway_feature import active_railways
    landed = list(active_railways(reg))
    rows = []
    for point in (st['start'], st['end']):
        near = sorted(((math.dist(end['at'], point), entry.plan, gap, end)
                       for entry in landed for gap in entry.meta.get('gaps') or ()
                       if gap.get('kind') == st['kind'] for end in gap.get('ends') or ()
                       if math.dist(end['at'], point) <= END_REACH), key=lambda row: row[0])
        if not near or (len(near) > 1 and near[1][0] - near[0][0] < 1.0):
            return None
        rows.append(near[0])
    if rows[0][3]['at'] == rows[1][3]['at'] and rows[0][1] == rows[1][1]:
        return None
    if rows[0][3]['track_index'] != rows[1][3]['track_index']:
        return None  # one rail-carrying member runs on one track; never pair two tracks' ends
    keys = ('track_index', 'at', 'level', 'direction', 'source', 'min_step_run', 'run', 'continuation')
    return [{'feature': plan, 'line_id': str(gap['line_id']), 'source': str(gap.get('source') or ''),
             'ends': [{k: copy.deepcopy(end[k]) for k in keys if k in end}]}
            for _dist, plan, gap, end in rows]


def write_candidate_spec(candidate, root, ground=None, *, abutments=None, reg=None) -> Path:
    """Validate and save a candidate's complete evidence-derived spec, idempotently.

    ``root`` is the destination world checkout. Rail members take abutments keyed by member
    id, or read them from the landed line gap records when ``reg`` is supplied
    (:func:`landed_abutments`); missing joins refuse before creating a file.
    Over-rail decks are planned over the supplied ground (cached lidar when omitted)
    and current landed ground when ``reg`` is supplied. Existing differing specs
    are preserved and refused rather than overwritten.
    """
    if candidate.get('kind') != KIND:
        raise ValueError('candidate kind must be structure')
    spec = {k: copy.deepcopy(candidate[k]) for k in
            ('kind', 'name', 'cell', 'n', 'members', 'evidence')}
    for key in ('building_landings', 'building_join_pins', 'generated_building_join_pins'):
        if key in candidate:
            spec[key] = copy.deepcopy(candidate[key])
    for member in spec['members']:
        joins = (abutments or {}).get(member['structure']['id'])
        if joins is None and reg is not None and member['structure']['carrier'] == 'rail':
            joins = landed_abutments(member, reg)
            if joins is None:
                raise ValueError(
                    f"rail-carrying member {member['structure']['id']}: no single landed railway "
                    f"feature records a {member['structure']['kind']} gap with ends at its two "
                    'end columns; land the line feature first')
        if joins is not None:
            member['abutments'] = copy.deepcopy(joins)
    spec = load_spec_dict(spec)
    if spec.get('building_landings') and ground is None:
        raise ValueError('recording building landings needs ground to plan their door pins')
    spec = record_planned_decks(spec, ground, reg, refresh_pins=False)
    target = Path(root) / 'site' / 'builds' / (spec['name'] + '.json')
    if target.exists():
        if load_spec(target) == spec:
            return target
        raise ValueError(f'saved structure spec differs: {target}')
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open('x', encoding='utf-8') as fh:
        fh.write(json.dumps(spec, indent=2, sort_keys=True) + '\n')
    return target


# ---------------------------------------------------------------- spec


def _ints(value, n: int, why: str) -> list:
    if (not isinstance(value, (list, tuple)) or len(value) != n
            or any(isinstance(v, bool) or not isinstance(v, int) for v in value)):
        raise ValueError(why)
    return [int(v) for v in value]


def _point(value, why: str) -> None:
    if (not isinstance(value, (list, tuple)) or len(value) != 2
            or any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in value)):
        raise ValueError(why)


def _check_structure(st) -> None:
    if not isinstance(st, dict):
        raise ValueError('member structure must be an evidence record')
    for key in ('id', 'osm_id', 'kind', 'form', 'carrier', 'style', 'points', 'start', 'end',
                'crosses', 'height', 'layer'):
        if key not in st:
            raise ValueError(f'member structure needs {key!r}')
    if st['kind'] not in ('bridge', 'tunnel'):
        raise ValueError('member structure kind must be bridge or tunnel')
    if st['carrier'] not in _CARRIERS:
        raise ValueError('member structure carrier must be road, path, rail or water')
    if not isinstance(st['id'], str) or not st['id'] or not isinstance(st['osm_id'], str):
        raise ValueError('member structure needs string ids')
    if not isinstance(st['points'], list) or len(st['points']) < 2:
        raise ValueError('member structure needs a centre line of at least two points')
    for p in (*st['points'], st['start'], st['end']):
        _point(p, 'member structure points must be x, z numbers')
    if not isinstance(st['height'], dict) or st['height'].get('status') not in _STATUS:
        raise ValueError('member structure height needs a status of measured, inferred or unknown')
    tags = st.get('tags', {})
    if not isinstance(tags, dict) or any(not isinstance(k, str) or not isinstance(v, str)
                                         for k, v in tags.items()):
        raise ValueError('member structure tags must map names to text')
    if not isinstance(st['crosses'], list):
        raise ValueError('member structure crosses must be a list')
    for c in st['crosses']:
        if (not isinstance(c, dict) or c.get('carrier') not in _CARRIERS
                or not isinstance(c.get('osm_id'), str)):
            raise ValueError('a crossed way needs a carrier and an id')
        _point(c.get('at'), 'a crossed way needs an x, z crossing point')
        if isinstance(c.get('layer'), bool) or not isinstance(c.get('layer'), int):
            raise ValueError('a crossed way needs an integer layer')


def _check_member(raw, seen: set) -> dict:
    if not isinstance(raw, dict):
        raise ValueError('member must be an object')
    st = raw.get('structure')
    _check_structure(st)
    if st['id'] in seen:
        raise ValueError(f"member {st['id']} is listed twice")
    seen.add(st['id'])
    recipe = raw.get('recipe')
    if recipe is not None and recipe not in structure_plan.RECIPES:
        raise ValueError(f'unknown recipe {recipe!r}')
    params = raw.get('params', {})
    if not isinstance(params, dict):
        raise ValueError('member params must be an object')
    hint = structure_plan.split_material_hint(raw.get('material_hint'))
    structure_plan.resolve_params(structure_plan.recipe_name(st, recipe), st['carrier'],
                                  {**hint, **params})
    if not isinstance(raw.get('split_out', False), bool):
        raise ValueError('split_out must be true or false')
    abutments = raw.get('abutments') or []
    if st['carrier'] == 'rail':
        if not isinstance(abutments, list) or len(abutments) != 2:
            raise ValueError(f"rail-carrying member {st['id']} needs exactly two abutments")
        raw['abutments'] = [_parse_abutment(a) for a in abutments]
    elif abutments:
        raise ValueError(f"member {st['id']} carries no rail and takes no abutments")
    return raw


def _check_pin(row, ids: set) -> None:
    if not isinstance(row, dict):
        raise ValueError('join pin must be an object')
    if row.get('member') not in ids:
        raise ValueError('join pin names a member this spec does not hold')
    if not isinstance(row.get('with'), str) or not isinstance(row.get('neighbour'), str):
        raise ValueError('join pin needs the other member and feature names')
    if row.get('kind') not in ('route', 'volume'):
        raise ValueError('join pin kind must be route or volume')
    _ints(row.get('at'), 2, 'join pin needs an integer x, z')
    _ints(row.get('cell'), 2, 'join pin needs a cell')
    level = row.get('level')
    if level is not None and (isinstance(level, bool) or not isinstance(level, int)):
        raise ValueError('join pin level must be an integer or null')
    if row['kind'] == 'route' and level is None:
        raise ValueError('a route join pin needs its level')
    if row.get('direction') not in cellmath.FACING:
        raise ValueError('join pin direction must be a facing')


def load_spec_dict(raw) -> dict:
    """Validate a structure complex spec. No journal and no world calls.

    @param raw: decoded JSON object
    @returns: a validated copy
    @raises ValueError: when the spec is malformed
    """
    if not isinstance(raw, dict) or raw.get('kind') != KIND:
        raise ValueError('spec kind must be structure')
    spec = copy.deepcopy(raw)
    _ints(spec.get('cell'), 2, 'cell must be two integers')
    n = spec.get('n')
    if isinstance(n, bool) or not isinstance(n, int) or n < 1:
        raise ValueError('n must be an integer starting at 1')
    if spec.get('name') != structure_name(spec['cell'], n):
        raise ValueError('name must match kind, cell and n')
    members = spec.get('members')
    if not isinstance(members, list) or not members:
        raise ValueError('spec needs at least one member')
    seen: set = set()
    spec['members'] = [_check_member(m, seen) for m in members]
    if not isinstance(spec.get('params', {}), dict):
        raise ValueError('params must be an object')
    structure_plan.resolve_params(structure_plan.BEAM_BRIDGE, 'road', spec.get('params', {}))
    for row in spec.get('join_pins', []):
        _check_pin(row, seen)
    from building_joins import validate as validate_building_pins
    if 'building_join_pins' in spec:
        spec['building_join_pins'] = validate_building_pins(
            spec['building_join_pins'], neighbour=spec['name'])
        for row in spec['building_join_pins']:
            if 'member' in row and (not isinstance(row['member'], str) or row['member'] not in seen):
                raise ValueError('building join pin names a member this spec does not hold')
    if 'generated_building_join_pins' in spec:
        spec['generated_building_join_pins'] = validate_building_pins(
            spec['generated_building_join_pins'], neighbour=spec['name'])
    landings = spec.get('building_landings', [])
    if not isinstance(landings, list):
        raise ValueError('building_landings must be a list')
    for row in landings:
        if not isinstance(row, dict) or row.get('member') not in seen:
            raise ValueError('building landing names a member this spec does not hold')
        if (isinstance(row.get('end'), bool) or not isinstance(row.get('end'), int)
                or row['end'] not in (0, 1)):
            raise ValueError('building landing end must be 0 or 1')
        validate_building_pins([{'neighbour': spec['name'], 'kind': 'door', 'level': 0,
                                 'building': row.get('building'), 'columns': row.get('columns')}])
    surface = spec.get('surface', [])
    if not isinstance(surface, list):
        raise ValueError('surface must be a list of x, z, y rows')
    for row in surface:
        _ints(row, 3, 'surface rows must be three integers x, z, y')
    from planned_decks import validate
    validate(spec.get('planned_decks', {}))
    alone = spec.get('build_alone')
    if alone is not None and (not isinstance(alone, str) or not alone.strip()):
        raise ValueError('build_alone needs a reason')
    if not isinstance(spec.get('evidence', {}), dict):
        raise ValueError('evidence must be an object')
    return spec


def load_spec(path) -> dict:
    """Read and validate a saved spec.

    @param path: spec file
    @raises ValueError: when the file is not a valid structure spec
    """
    from builder_provenance import resolve_builder_path
    return load_spec_dict(json.loads(resolve_builder_path(path).read_text()))


def rail_ends(spec) -> dict:
    """Recorded line ends per rail-carrying member, in the planner's shape."""
    return {m['structure']['id']: [{**end} for a in m['abutments'] for end in a['ends']]
            for m in spec['members'] if m.get('abutments')}


def line_features(spec) -> list:
    """Names of the railway features the spec's rail members abut."""
    return list(dict.fromkeys(a['feature'] for m in spec['members'] for a in m.get('abutments', ())))


def rail_crossing_members(spec) -> list:
    """Bridge members over a railway; rail carriers retain their abutment contract."""
    return [m for m in spec['members'] if m['structure']['kind'] == 'bridge'
            and m['structure']['carrier'] != 'rail'
            and any(c['carrier'] == 'rail' for c in m['structure']['crosses'])]


def planned_decks(spec, doc) -> dict:
    """Lowest planned top and underside per over-rail member, including thickening."""
    ids = {m['structure']['id'] for m in rail_crossing_members(spec)}
    return {m['osm_id']: {'top': m['level']['top'] - m['level'].get('rise', 0),
                           'underside': m['level']['underside'] - m['level'].get('rise', 0)}
            for c in doc['complexes'] for m in c['members']
            if m['id'] in ids and m['status'] == 'planned'}


def record_planned_decks(raw, ground=None, reg=None, *, refresh_pins=True) -> dict:
    """Explicitly re-plan a spec's railway deck handoff before saving it.

    Cached ground is loaded only when a deck or building landing needs planning. This
    function does not require the railway to exist: the handoff must precede it.
    Landing pins refresh from saved generated-pin provenance; candidate saves set
    ``refresh_pins=False`` so every supplied pin remains an explicit constraint.
    """
    spec = load_spec_dict(raw)
    if (rail_crossing_members(spec) or spec.get('building_landings')
            or 'generated_building_join_pins' in spec):
        doc = plan_complex(spec, ground if ground is not None else ground_for_spec(spec), reg)
        if doc['failures']:
            raise StructureRefused('refusing: ' + refusal(doc))
        if spec.get('building_landings') or 'generated_building_join_pins' in spec:
            derived = spec.get('generated_building_join_pins') if refresh_pins else []
            if derived is None:
                derived = _legacy_landing_pins(spec)
            _record_building_pins(spec, doc, derived)
        if rail_crossing_members(spec):
            spec['planned_decks'] = planned_decks(spec, doc)
    from planned_decks import report_railway_updates
    report_railway_updates(spec, reg)
    return spec


def resave_decks(path, ground=None, reg=None) -> dict:
    """Explicitly replace a saved deck handoff; the railway must then be re-planned."""
    from builder_provenance import resolve_builder_path
    target = resolve_builder_path(path)
    spec = record_planned_decks(load_spec(target), ground, reg)
    target.write_text(json.dumps(spec, indent=2, sort_keys=True) + '\n')
    return spec


# ---------------------------------------------------------------- readiness


def landed(reg, name: str) -> bool:
    """Whether a feature of that name is landed and not undone."""
    for entry in reversed(reg.entries(plan=name)):
        if entry.kind == 'build' and entry.pass_ == 'feature' and not entry.undone:
            return entry.status == 'landed'
    return False


def require_ready(spec, reg) -> None:
    """Refuse until every rail abutment and every split-out neighbour is landed.

    @param spec: validated spec
    @param reg: cell journal
    @raises NotReady: when an abutting line feature or a neighbour feature is missing
    @raises ValueError: when a landed line feature has no matching end
    """
    for member in spec['members']:
        if member.get('abutments'):
            _require_line({'kind': member['structure']['kind'], 'abutments': member['abutments']}, reg)
    if spec.get('join_pins') and not spec.get('build_alone'):
        if reg is None:
            raise NotReady('not ready: no journal to read neighbouring structure features')
        missing = sorted({row['neighbour'] for row in spec['join_pins'] if not landed(reg, row['neighbour'])})
        if missing:
            raise NotReady('not ready: neighbouring structure features missing ('
                           + ', '.join(missing) + '); build them first or set build_alone with a reason')


def require_rails_under(spec, reg) -> None:
    """Require current landed rails along every crossed track at the saved ceiling.

    Railway metadata preserves paths through overhead gaps, so an absent rail is
    distinguishable from a track that does not pass under this span. Old entries
    lacking those paths must be re-planned, rather than accepting nearby rails.
    """
    from railway_feature import active_railways, railway_owners
    from railway_plan import RAIL_CLEARANCE
    members = rail_crossing_members(spec)
    if not members:
        return
    if reg is None:
        raise NotReady('not ready: no journal to read railway rails under the span')
    entries = list(active_railways(reg))
    box = ground_box(spec)
    size = reg.cell_size if reg.cell_size is not None else cellmath.cell_size()
    cells = {(x, z) for x in range(box[0] // size, box[2] // size + 1)
             for z in range(box[1] // size, box[3] // size + 1)}
    owners = reg.owners(cells, landed_features_only=True)
    rails_by_owner = {}
    aliases = railway_owners(reg)
    for (x, y, z), (owner, state) in owners.items():
        if state.split('[', 1)[0].endswith('rail'):
            rails_by_owner.setdefault((aliases.get(owner, owner), x, z), []).append(y)
    for member in members:
        st = member['structure']
        saved = spec.get('planned_decks', {}).get(st['osm_id'])
        if saved is None:
            raise StructureRefused(f"refusing: {st['id']} has no recorded planned deck; "
                                   're-save the structure spec and re-plan the railway')
        deck = {tuple(q) for q in st['deck']}
        for crossing in (c for c in st['crosses'] if c['carrier'] == 'rail'):
            paths = [(e, t) for e in entries for t in e.meta.get('track_paths', ())
                     if crossing['osm_id'] in t['way_ids'] and 'rail_levels' in t
                     and deck.intersection(map(tuple, t['path']))]
            if not paths:
                raise NotReady(f"not ready: {st['id']} has no landed railway track path under the span "
                               f"for way {crossing['osm_id']}; build or re-plan the railway")
            for entry, track in paths:
                evidence = [d for d in entry.meta.get('deck_evidence', ()) if d['osm_id'] == st['osm_id']]
                if not evidence or any(d['status'] != 'planned'
                                       or any(d.get(k) != saved[k] for k in ('top', 'underside'))
                                       for d in evidence):
                    raise NotReady(f"not ready: {entry.plan} was not planned under {st['id']} at the "
                                   'recorded deck level; re-plan the railway')
                expected = {tuple(q): y for q, y in zip(track['path'], track['rail_levels'])}
                for x, z in deck.intersection(map(tuple, track['path'])):
                    rails = rails_by_owner.get((entry.plan, x, z), [])
                    if expected[(x, z)] not in rails or expected[(x, z)] + RAIL_CLEARANCE > saved['underside']:
                        raise NotReady(f"not ready: {entry.plan} lacks a rail under {st['id']} at {[x, z]} "
                                       'with the recorded deck clearance; re-plan the railway')


# ---------------------------------------------------------------- plan


def ground_box(spec) -> tuple:
    """Bounds of member points plus terrain for their approaches, including viaduct fallback."""
    xs = [p[0] for m in spec['members'] for p in m['structure']['points']]
    zs = [p[1] for m in spec['members'] for p in m['structure']['points']]
    margin = GROUND_MARGIN
    for member in spec['members']:
        st = member['structure']
        recipe = structure_plan.recipe_name(st, member.get('recipe'))
        recipes = (recipe, structure_plan.VIADUCT) if recipe == structure_plan.BEAM_BRIDGE else (recipe,)
        overrides = {**spec.get('params', {}), **member.get('params', {})}
        for candidate in recipes:
            params = structure_plan.resolve_params(candidate, st['carrier'], overrides)
            if st['kind'] == 'bridge' and params['approach'] != 'none':
                # a road bridge's derived half width (#629) is read from evidence, so allow its largest
                half = max(params['half_width'], structure_plan.MAX_ROAD_HALF_WIDTH if st['carrier'] == 'road' else 0)
                margin = max(margin, params['approach_max'] + half + 2)
    return (int(min(xs)) - margin, int(min(zs)) - margin,
            int(max(xs)) + margin, int(max(zs)) + margin)


def ground_for_spec(spec) -> dict:
    """Cached lidar ground over the structures plus a margin; never reads the game."""
    from railway_feature import ground_for_box
    return ground_for_box(ground_box(spec))


def pins(spec) -> dict:
    """``{member id: deck top}`` from the route join pins, for a deck built to a recorded level."""
    members = {m['structure']['id']: m['structure'] for m in spec['members']}
    out: dict = {}
    for row in spec.get('join_pins', ()):
        st = members[row['member']]
        if row['kind'] == 'route' and st['kind'] == 'bridge' and st['carrier'] != 'rail':
            out[row['member']] = row['level']
    return out


def terrain_for(spec, ground, reg=None):
    """Built feature ground, then unbuilt recorded surface levels, then lidar terrain."""
    from built_surface import BuiltSurface
    return BuiltSurface(ground, reg, box=ground_box(spec), exclude=(spec['name'],),
                        planned=spec.get('surface', ()))


def recorded_joins(spec) -> tuple:
    """Where a spec records a join, so that no member is shifted away from it.

    A ``route`` join pin, a building landing or a building join pin naming a member holds that
    member. A ``volume`` pin only says two members touched, so it holds nothing. A building
    join pin naming no member is returned as columns, for the planner to match to member ends.

    @returns: ``(member ids, (x, z) columns)``
    """
    building = spec.get('building_join_pins', ())
    members = {row['member'] for row in spec.get('join_pins', ()) if row['kind'] == 'route'}
    members |= {row['member'] for row in (*spec.get('building_landings', ()), *building) if 'member' in row}
    return members, {tuple(c) for row in building if 'member' not in row for c in row['columns']}


def plan_complex(spec, ground, reg=None) -> dict:
    """Run the planner over current built ground, with lidar fallback and owner provenance."""
    members = [{'structure': m['structure'], 'recipe': m.get('recipe'), 'params': m.get('params', {}),
                'material_hint': m.get('material_hint'),
                'split_out': m.get('split_out', False)} for m in spec['members']]
    terrain = terrain_for(spec, ground, reg)
    fixed, pinned_columns = recorded_joins(spec)
    doc = structure_plan.plan_structures(
        members, terrain, rail_ends=rail_ends(spec),
        params=spec.get('params'), pins=pins(spec),
        occupied=neighbour_structure_volume(spec, ground, reg, terrain),
        fixed=fixed, pinned_columns=pinned_columns)
    doc['built_surface'] = terrain.provenance()
    return doc


def neighbour_structure_volume(spec, ground, reg, terrain) -> dict:
    """Landed structure ownership and saved sibling bridge plans for path bridges.

    Landed volume always wins over a saved spec. Unbuilt non-path siblings reserve
    their planned blocks and clearance, so saving both specs makes apply order immaterial.
    """
    if reg is None or not any(m['structure']['kind'] == 'bridge' and m['structure']['carrier'] == 'path'
                              for m in spec['members']):
        return {}
    active = {e.plan: e for e in active_structures(reg) if e.plan != spec['name']}
    volume = {pos: owner for pos, (owner, _state) in terrain.positions.items() if owner in active}
    box = ground_box(spec)
    for owner, entry in active.items():
        for x, z, y0, y1 in entry.meta.get('protected_air', ()):
            if box[0] <= x <= box[2] and box[1] <= z <= box[3]:
                volume.update(((x, y, z), owner) for y in range(y0, y1 + 1))
    own_ids = {m['structure']['id'] for m in spec['members']}
    for path in sorted((Path(reg.root) / 'site' / 'builds').glob('structure_*.json')):
        sibling = load_spec(path)
        if sibling['name'] == spec['name'] or sibling['name'] in active:
            continue
        members = [m for m in sibling['members'] if m['structure']['kind'] == 'bridge'
                   and m['structure']['carrier'] != 'path' and m['structure']['id'] not in own_ids]
        if not members:
            continue
        other = ground_box(sibling)
        if other[2] < box[0] or box[2] < other[0] or other[3] < box[1] or box[3] < other[1]:
            continue
        doc = structure_plan.plan_structures(members, terrain_for(sibling, ground, reg),
                                             rail_ends=rail_ends(sibling), params=sibling.get('params'),
                                             pins=pins(sibling))
        if doc['failures']:
            raise StructureRefused(f"refusing: sibling {sibling['name']} cannot reserve its volume: {refusal(doc)}")
        for c in doc['complexes']:
            for m in c['members']:
                for key in ('blocks', 'clear'):
                    for row in m[key]:
                        volume.setdefault(tuple(row[:3]), sibling['name'])
    return volume


def refusal(plan_doc) -> str:
    """One line per failed member: its location and conflict."""
    return '; '.join(f"{f['member']}: {f['conflict']}" + (f" at {f['location']}" if f.get('location') else '')
                     for f in plan_doc['failures'])


def _runs(positions) -> list:
    """Compact ``[x, z, y0, y1]`` runs for a set of ``(x, y, z)`` positions."""
    by_col: dict = {}
    for x, y, z in positions:
        by_col.setdefault((x, z), []).append(y)
    rows = []
    for (x, z), ys in sorted(by_col.items()):
        ys.sort()
        lo = prev = ys[0]
        for y in ys[1:]:
            if y != prev + 1:
                rows.append([x, z, lo, prev])
                lo = y
            prev = y
        rows.append([x, z, lo, prev])
    return rows


def build(raw, reg, ground, *, preview_modifies=()) -> tuple:
    """Plan a structure complex, or refuse when it is not ready or any member fails.

    @param raw: spec dict
    @param reg: cell journal to read abutments and neighbours from
    @param ground: lidar arrays (``x0``, ``z0``, ``terrain``)
    @param preview_modifies: ground plans a checked reapply preview schedules for undo;
        only affects planning, never authorizes live writes
    @returns: ``(site plan, planner result)``
    @raises NotReady: when an abutting or neighbouring feature is missing
    @raises StructureRefused: when the planner reports a failed member
    """
    spec = load_spec_dict(raw)
    require_ready(spec, reg)
    doc = plan_complex(spec, ground, reg)
    if doc['failures']:
        raise StructureRefused('refusing: ' + refusal(doc))
    want = spec.get('planned_decks', {})
    got = planned_decks(spec, doc)
    if got != want:
        raise StructureRefused(f'refusing: bridge decks plan at {got}, but the railway handoff records {want}; '
                               're-save the structure spec and re-plan the railway')
    require_rails_under(spec, reg)
    # An air clear cancels a journal owner, so the normal solid-write clash check is insufficient.
    # Refuse the whole passage before any writes rather than leave an obstructed, partial bore.
    tunnel_positions = {tuple(p[:3]) for c in doc['complexes'] for m in c['members']
                        if m['kind'] == 'tunnel' for key in ('blocks', 'clear') for p in m[key]}
    owned = reg.owned(tunnel_positions, exclude=(spec['name'], *preview_modifies),
                      real_only=True) if tunnel_positions else {}
    if owned:
        pos = min(owned)
        owner, _state = owned[pos]
        raise StructureRefused(f'refusing: tunnel would write or clear owned position {list(pos)} '
                               f'belonging to {owner}')
    water_modifies = supports_through_water(spec['name'], [m for c in doc['complexes'] for m in c['members']],
                                            reg)
    plan = Plan(spec['name'], input_cells=[spec['cell']])
    plan.water_modifies = water_modifies
    for c in doc['complexes']:
        for x, y, z in c['clear']:
            plan.set(x, y, z, 'minecraft:air')
    for c in doc['complexes']:
        for m in c['members']:
            for x, y, z, block in m['blocks']:
                plan.set(x, y, z, block)
    plan.outside_footprint_ok = 'bridge or tunnel structure; evidence and recipe recorded in the structure spec'
    plan.capture_inputs()
    return plan, doc


def supports_through_water(name, members, reg) -> dict:
    """Extend the planned supports through built water; return its owners by support column.

    The added rows join the member holding each column, so the plan and its recorded support
    bases both carry them.
    """
    import water_supports
    bases = {(x, z): (y, block) for x, z, y, block in water_supports.column_bases(members)}
    if not bases:
        return {}
    rows, owners = water_supports.through_water(reg, name, bases)
    for x, y, z, block in rows:
        holder = next(m for m in members if [x, bases[(x, z)][0], z] in m['supports'])
        holder['blocks'].append([x, y, z, block])
        holder['supports'].append([x, y, z])
    return owners


def building_pins(spec, doc) -> list:
    """Door sill pins at declared building landings, from the planned member ends."""
    from building_joins import validate
    members = {m['id']: m for c in doc['complexes'] for m in c['members']}
    generated = []
    for row in spec.get('building_landings', ()):
        member = members[row['member']]
        joins = member['joins']
        if len(joins) != 2:
            raise ValueError(f"{row['member']}: building landing needs two planned route ends")
        generated.append({'neighbour': spec['name'], 'building': row['building'], 'kind': 'door',
                          'level': joins[row['end']]['level'], 'columns': row['columns']})
    return validate(list(spec.get('building_join_pins', ())) + generated, neighbour=spec['name'])


def _without_derived_building_pins(rows, derived) -> list:
    """Keep explicit pins and unclaimed columns while removing proved generated pins."""
    columns = {(r['building'], r['kind'], r['level'], tuple(col))
               for r in derived for col in r['columns']}
    out = []
    for row in rows:
        cols = [copy.deepcopy(col) for col in row['columns']
                if 'member' in row or (row['building'], row['kind'], row['level'], tuple(col)) not in columns]
        if cols:
            out.append({**copy.deepcopy(row), 'columns': cols})
    return out


def _record_building_pins(spec, doc, derived) -> None:
    """Refresh generated landing pins, retaining explicit constraints and provenance."""
    explicit = _without_derived_building_pins(spec.get('building_join_pins', ()), derived)
    generated = building_pins({**spec, 'building_join_pins': []}, doc)
    # Validate before replacing either field: an explicit constraint cannot be silently removed.
    pins = building_pins({**spec, 'building_join_pins': explicit}, doc)
    spec['building_join_pins'] = pins
    spec['generated_building_join_pins'] = _without_derived_building_pins(generated, explicit)


def _legacy_landing_pins(spec) -> list:
    """Recover only unambiguous legacy flat-deck pins; refuse uncertain endpoint history."""
    members = {m['structure']['id']: m for m in spec['members']}
    derived = []
    for landing in spec.get('building_landings', ()):
        cols = {tuple(c) for c in landing['columns']}
        candidates = [r for r in spec.get('building_join_pins', ())
                      if 'member' not in r and r['building'] == landing['building']
                      and r['kind'] == 'door' and cols.intersection(map(tuple, r['columns']))]
        if not candidates:
            continue
        member = members[landing['member']]
        st, params = member['structure'], {**spec.get('params', {}), **member.get('params', {})}
        tags = st.get('tags', {})
        old = spec.get('planned_decks', {}).get(st['osm_id'])
        if (old is None or tags.get('highway') == 'steps' or tags.get('ramp') == 'yes'
                or any(params.get(k) is not None for k in ('start_level', 'end_level'))):
            raise ValueError(f"{st['id']}: cannot identify legacy generated building landing pins; "
                             'preserve explicit constraints by marking their member, and remove stale '
                             'generated pins before resaving')
        derived.append({'neighbour': spec['name'], 'building': landing['building'], 'kind': 'door',
                        'level': old['top'], 'columns': landing['columns']})
    return derived


def metadata(spec, doc) -> dict:
    """Journal fields for one structure feature.

    @param spec: validated spec
    @param doc: :func:`plan_complex` result
    @returns: meta stored on the build entry
    """
    from water_supports import column_bases
    members = [m for c in doc['complexes'] for m in c['members']]
    return {
        'kind': KIND,
        'tiled_backup': True,
        'cell': list(spec['cell']),
        'members': [{'id': m['id'], 'osm_id': m['osm_id'], 'kind': m['kind'], 'form': m['form'],
                     'recipe': m['recipe'], 'split_out': m['split_out'], 'level': m['level']}
                    for m in members],
        'complexes': [{'id': c['id'], 'members': [m['id'] for m in c['members']], 'joins': c['joins'],
                       'cells': c['cells']} for c in doc['complexes']],
        'built_surface': doc.get('built_surface', []),
        'line_features': line_features(spec),
        'planned_decks': spec.get('planned_decks', {}),
        'join_pins': spec.get('join_pins', []),
        'building_join_pins': building_pins(spec, doc),
        'build_alone': spec.get('build_alone'),
        'supports': column_bases(members),
        'fallbacks': [f for c in doc['complexes'] for f in c['fallbacks']],
        'inferences': [f for c in doc['complexes'] for f in c['inferences']],
        'protected_air': _runs({tuple(p) for c in doc['complexes'] for p in c['clear']}
                               | {tuple(p) for m in members for p in m['clear_under']}),
    }


def report(doc) -> str:
    """Human summary of the plan: members, fallbacks and inferences."""
    lines = []
    for c in doc['complexes']:
        lines.append(f"{c['id']}: {len(c['members'])} member(s), {len(c['footprint'])} positions, "
                     f"cells {c['cells']}")
        for m in c['members']:
            lines.append(f"  {m['id']} {m['recipe']} level {m['level']}")
        lines.extend(f"  fallback {f['member']}: {f['what']}: {f['reason']}" for f in c['fallbacks'])
        lines.extend(f"  inferred {i['member']}: {i['text']}" for i in c['inferences'])
    return '\n'.join(lines)


# ---------------------------------------------------------------- split out


def split_member(raw, member_id: str, n: int, ground) -> tuple:
    """Cut one member out of a complex before anything is built.

    Both specs record the joins that were cut (level, direction, cell) and name each other, so each
    builds alone: a route join to exactly the recorded level, behind a gate that waits for the
    neighbour feature (or ``build_alone``).

    @param raw: the complex spec
    @param member_id: structure id of the member to split out
    @param n: ``n`` of the new spec, unique among structure specs of its cell
    @param ground: lidar arrays used to plan the joins
    @returns: ``(remaining spec, split-out spec)``
    @raises ValueError: when the member is unknown, alone, or the plan fails
    """
    spec = load_spec_dict(raw)
    rows = {m['structure']['id']: m for m in spec['members']}
    if member_id not in rows:
        raise ValueError(f'no member {member_id}')
    if len(rows) == 1:
        raise ValueError('a complex of one member has nothing to split out')
    doc = plan_complex(spec, ground)
    if doc['failures']:
        raise ValueError('cannot split a plan with failed members: ' + refusal(doc))
    plans = {m['id']: m for c in doc['complexes'] for m in c['members']}
    st = rows[member_id]['structure']
    home = list(cellmath.cell_of(int(st['start'][0]), int(st['start'][1])))
    alone = copy.deepcopy(spec)
    alone.update(cell=home, n=n, name=structure_name(home, n), members=[copy.deepcopy(rows[member_id])],
                 join_pins=[])
    alone['members'][0]['split_out'] = True
    rest = copy.deepcopy(spec)
    rest['members'] = [copy.deepcopy(m) for k, m in rows.items() if k != member_id]
    rest['join_pins'] = [r for r in spec.get('join_pins', ()) if r['member'] != member_id]
    for c in doc['complexes']:
        for j in c['joins']:
            if member_id not in (j['a'], j['b']):
                continue
            other = j['b'] if j['a'] == member_id else j['a']
            for here, there, spec_here, spec_there in ((member_id, other, alone, rest),
                                                       (other, member_id, rest, alone)):
                row = _pin(plans[here], plans[there], j, spec_there['name'])
                spec_here['join_pins'].append(row)
    for s in (alone, rest):
        if rail_crossing_members(s) or 'planned_decks' in spec:
            s['planned_decks'] = planned_decks(s, doc)
        s['join_pins'] = sorted(s['join_pins'], key=lambda r: (r['member'], r['with']))
    _split_building_pins(spec, doc, (rest, alone))
    return load_spec_dict(rest), load_spec_dict(alone)


def _split_building_pins(spec, doc, outputs) -> None:
    """Partition outgoing building joins and regenerate each child's recorder identity."""
    if not any(key in spec for key in ('building_landings', 'building_join_pins')):
        return
    members = {m['id']: m for c in doc['complexes'] for m in c['members']}
    owners = {m['structure']['id']: index for index, child in enumerate(outputs) for m in child['members']}
    columns = {mid: {(x, z) for x, _y, z, _block in plan['blocks']}
               | {tuple(j['at']) for j in plan['joins']} for mid, plan in members.items()}
    derived = spec.get('generated_building_join_pins')
    if derived is None:
        derived = building_pins({**spec, 'building_join_pins': []}, doc)
    for child in outputs:
        if 'building_landings' in spec:
            held = {m['structure']['id'] for m in child['members']}
            child['building_landings'] = [copy.deepcopy(row) for row in spec['building_landings']
                                          if row['member'] in held]
        child['building_join_pins'] = []
    for row in _without_derived_building_pins(spec.get('building_join_pins', ()), derived):
        parts = [[] for _ in outputs]
        for col in row['columns']:
            if 'member' in row:
                owner = owners[row['member']]
            else:
                exact = {owners[mid] for mid, cols in columns.items() if tuple(col) in cols}
                if exact:
                    candidates = exact
                else:
                    distances = {mid: min((col[0] - x) ** 2 + (col[1] - z) ** 2 for x, z in cols)
                                 for mid, cols in columns.items()}
                    nearest = min(distances.values())
                    candidates = {owners[mid] for mid, distance in distances.items() if distance == nearest}
                if len(candidates) != 1:
                    raise ValueError(f'building join pin at {col} has ambiguous split ownership; '
                                     'set its member to identify the recording structure member')
                owner = candidates.pop()
            parts[owner].append(copy.deepcopy(col))
        for child, cols in zip(outputs, parts):
            if cols:
                child['building_join_pins'].append({**copy.deepcopy(row), 'neighbour': child['name'],
                                                    'columns': cols})
    for child in outputs:
        _record_building_pins(child, doc, [])


def _pin(here: dict, there: dict, join: dict, neighbour: str) -> dict:
    """The join record on ``here`` that faces ``there`` (the nearest end of ``here`` to it)."""
    ends = here['joins']
    other = [tuple(e['at']) for e in there['joins']]
    best = min(ends, key=lambda e: min(abs(e['at'][0] - o[0]) + abs(e['at'][1] - o[1]) for o in other))
    level = best['level'] if join['kind'] == 'route' else None
    return {'member': here['id'], 'with': there['id'], 'neighbour': neighbour, 'kind': join['kind'],
            'at': [int(best['at'][0]), int(best['at'][1])], 'level': level,
            'direction': best['direction'], 'cell': list(best['cell'])}


# ---------------------------------------------------------------- reserved volume


# Feature kinds whose entries record ``protected_air``: a station (#605) builds its bridge and platforms.
PROTECTING_KINDS = (KIND, 'station')


def active_structures(reg):
    """Latest active, landed structure (and station) entries; an undone feature reserves nothing."""
    seen = set()
    for entry in reversed(reg.entries()):
        if entry.plan in seen or entry.kind != 'build' or entry.pass_ != 'feature' or entry.undone:
            continue
        seen.add(entry.plan)
        if entry.status == 'landed' and entry.meta.get('kind') in PROTECTING_KINDS:
            yield entry


def landed_bridge_columns(reg, bounds, block_at, exclude=()) -> set:
    """Columns with a current bridge block at a deck level recorded on its landed entry.

    The journal stores blocks for the whole complex. A single bridge with usable levels
    can supply a hint even when the mapped outline is narrower. Records with several
    members or missing levels leave the ground layer's mapped fallback in place.
    """
    x0, z0, x1, z1 = bounds
    tx0, tz0 = cellmath.cell_of(x0, z0)
    tx1, tz1 = cellmath.cell_of(x1, z1)
    wanted = {(tx, tz) for tx in range(tx0, tx1 + 1) for tz in range(tz0, tz1 + 1)}
    bridges = []
    for entry in active_structures(reg):
        touched = wanted.intersection(entry.cells)
        if not touched or entry.plan in exclude or entry.meta.get('kind') != KIND:
            continue
        members = entry.meta.get('members')
        if not isinstance(members, (list, tuple)) or len(members) != 1:
            continue
        member = members[0]
        if not isinstance(member, dict) or member.get('kind') != 'bridge':
            continue
        level = member.get('level')
        if not isinstance(level, dict):
            continue
        top, underside, rise = level.get('top'), level.get('underside'), level.get('rise', 0)
        if any(type(y) is not int for y in (top, underside, rise)) or underside > top or rise < 0:
            continue
        band = (underside - rise, top)
        if level.get('source') == 'rail join':
            end_tops = level.get('end_tops')
            if (level.get('rail') != top + 1 or not isinstance(end_tops, (list, tuple)) or len(end_tops) != 2
                    or any(type(y) is not int or y > top for y in end_tops)):
                continue
            # The rail recipe writes only in deck columns. Its graded wings follow the
            # per-column formation, whose lowest level can differ from the recorded top.
            band = None
        bridges.append((entry, touched, band))
    if not bridges:
        return set()

    from block_store import block_id, same_state
    from site_kit import AIR_IDS

    owners = reg.owners({cell for _, touched, _ in bridges for cell in touched}, exclude=exclude,
                        landed_features_only=True)
    out = set()
    for entry, _, band in bridges:
        anchors = {}
        for pos, state in reg.cells_at(entry.seq).items():
            x, y, z = pos
            q = (x, z)
            if (q in out or not (x0 <= x <= x1 and z0 <= z <= z1)
                    or (band is not None and not band[0] <= y <= band[1])
                    or block_id(state).removeprefix('minecraft:') in AIR_IDS):
                continue
            if q not in anchors or y > anchors[q][0][1]:
                anchors[q] = pos, state
        for q, (pos, state) in anchors.items():
            if owners.get(pos) == (entry.plan, state) and same_state(state, block_at(*pos)):
                out.add(q)
    return out


def protected_states(reg, cells, exclude=()) -> dict:
    """Air positions landed structures keep clear inside whole cells, as owned ``air`` states.

    The journal lets an air write cancel earlier owners but never own the position, so the clear volume
    (headroom over decks and approaches, cuttings, bores) and the air over a crossed route would be open
    to trees, decor and ground. The structure's entry records them in ``protected_air``; the layers'
    owned-state view (:func:`layer_common.neighbour_owned_states`) adds them. This is a volume, not a
    whole column: ground and plants under a deck, and crowns outside the volume, are untouched.

    @param reg: cell journal
    @param cells: whole cells to read
    @param exclude: plan names that do not count
    @returns: ``{(x, y, z): 'minecraft:air'}``
    """
    wanted = {tuple(c) for c in cells}
    out: dict = {}
    for entry in active_structures(reg):
        if entry.plan in exclude:
            continue
        for x, z, y0, y1 in entry.meta.get('protected_air', ()):
            if cellmath.cell_of(x, z) in wanted:
                out.update(((x, y, z), 'minecraft:air') for y in range(y0, y1 + 1))
    return out


# ---------------------------------------------------------------- run


def run(path, *, do_apply=False, reg=None, ground=None, preview_modifies=()) -> Plan:
    """Build one saved spec. Apply journals it with a tiled backup and read-back.

    @param path: spec file
    @param do_apply: when False, dry-run through the normal apply path
    @param reg: journal to read; the active world registry when omitted
    @param ground: lidar arrays; the cached ground for the spec when omitted
    @param preview_modifies: ground plans scheduled for undo by checked reapply; dry-run only
    @returns: the site plan
    @raises NotReady: when an abutting or neighbouring feature is not landed
    @raises StructureRefused: when a member cannot be planned
    """
    if do_apply and preview_modifies:
        raise ValueError('preview_modifies is only valid for a dry run')
    spec = load_spec(path)
    if reg is None:
        from cell_registry import view_registry
        reg = view_registry()
    if ground is None:
        ground = ground_for_spec(spec)
    plan, doc = build(spec, reg, ground, preview_modifies=preview_modifies)
    print(report(doc))
    from builder_provenance import builder_record, provenance
    from site_kit import apply
    apply(plan, dry=not do_apply, stage='feature-' + spec['name'], cell=spec['cell'],
          modifies=tuple(spec.get('modifies', ())) + tuple(preview_modifies),
          modifies_by_column=plan.water_modifies,
          strict=True, readback_retries=2,
          meta={**metadata(spec, doc), 'builder': builder_record('spec', path), **provenance(BUILDER, path)})
    return plan


def main(argv=None) -> int:
    """Dry-run or apply a saved structure complex spec.

    @param argv: argument vector without the program name
    @returns: 0, or 1 when the feature is not ready or a member cannot be planned
    """
    import script_env
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    script_env.add_world_arg(ap)
    ap.add_argument('spec')
    ap.add_argument('--apply', action='store_true')
    ap.add_argument('--resave-decks', action='store_true', help='explicitly re-save planned decks, then re-plan the railway')
    args = ap.parse_args(argv)
    script_env.activate_world_from_args(args)
    try:
        if args.resave_decks:
            if args.apply:
                ap.error('--resave-decks cannot be combined with --apply')
            from cell_registry import view_registry
            resave_decks(args.spec, reg=view_registry())
            print('saved planned decks; re-plan the railway before building the structure')
        else:
            run(args.spec, do_apply=args.apply)
    except (NotReady, StructureRefused) as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0
