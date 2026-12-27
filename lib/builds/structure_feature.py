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
  optional ``split_out``, and for a path bridge near a road bridge ``pavement_test`` (the recorded
  verdict of :mod:`pavement_members`; ``params.pavement_of``, a way id or false, overrides it). A rail-carrying member also needs ``abutments``, exactly two, in the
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
* ``retires``: written by :mod:`structure_regroup`. Rows of ``feature`` and ``entry`` (the journal seq
  of its build, or null when unbuilt) that this spec replaces; the spec refuses to build while any
  recorded build still stands.
* ``build_alone``: a nonempty reason that lets a member with ``join_pins`` build before its
  neighbour exists (it still builds to the recorded level).
* ``surface``: optional ``[[x, z, y], ...]`` ground levels that replace lidar terrain at those
  columns. A bridge split out of a station (#605) records the station's platform tops and track
  formation here. Current journal-owned built levels take precedence over these planned levels.

**Pavements (ADR 009, bridge parts).** A road bridge and the footway bridges that are its pavements
are proposed as one spec and planned as one deck: carriageway, kerb and pavement strips at one level,
supports across the whole width and edges on the outer outline (:func:`structure_plan.plan_structures`,
``pavements``). A footway whose host is already built without it is refused: it needs a regroup
(:mod:`structure_regroup`). A split-out footway, or one with a route pin at another level than the road
deck, is not a pavement. A host splits out together with its pavements (:func:`split_member`).
The optional spec key ``bridge_parts`` lists parts and gaps (:func:`bridge_parts.validate_rows`); the
dry run prints them with the parts and gaps of the plan.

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
A rail tunnel keeps its own line's bed: where its floor or wall foot lands on a :data:`LINE_BED`
block of that landed line, at or below the floor level, it writes nothing there and the line stays
owner. The entry then names those line features in ``requires_features``, so the journal refuses to
undo or rebuild them until the tunnel is undone. Every other write or clear of an owned position
refuses the tunnel.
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

import bridge_parts
import cellmath
import pavement_members
import structure_plan
from crossing_feature import NotReady, _parse_abutment, feature_name, require_ready as _require_line
from ground_palette import MATERIAL as GROUND_MATERIAL
from site_kit import Plan

KIND = 'structure'
BUILDER = 'structure_build'
INDOOR_FOOTBRIDGE_REASON = 'structure builder does not support indoor footbridges (highway=corridor)'
_CARRIERS = ('road', 'path', 'rail', 'water')
_STATUS = ('measured', 'inferred', 'unknown')
# Full blocks a landed line forms its corridor from; a tunnel may stand on them.
LINE_BED = frozenset(f'minecraft:{name}' for name in ('stone', *GROUND_MATERIAL.values()))
# Minimum terrain margin beyond member points; ground_box also includes recipe approaches.
GROUND_MARGIN = 72
# Extra margin for the approaches of a deck widened by pavement strips.
PAVEMENT_MARGIN = 16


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


def proposals_from_evidence(ways, ground=None, *, frames=(), cell_size=None, settled=None,
                            overrides=None, split_out=()) -> list:
    """Propose complete connected complexes from explicit map and lidar evidence.

    A road bridge and its pavement members (:mod:`pavement_members`) are one complex.
    Home is the cell with most distinct deck columns (cell order breaks ties).
    Number complexes per home in numeric member-id order before filtering by cell.
    Source tags and frame ids travel with the candidate into its saved spec.

    @param settled: terrain lookup ``(x, z) -> y`` for the pavement level test; ``ground`` when omitted
    @param overrides: ``{way id: pavement_of value}`` from saved specs
    @param split_out: way ids saved as split out, never pavements
    """
    return _proposals(_grouped_evidence(ways, ground, cell_size), frames=frames, cell_size=cell_size,
                      terrain=settled if settled is not None else ground,
                      overrides=overrides, split_out=split_out)


def _grouped_evidence(ways, ground, cell_size) -> tuple:
    """``(connected complexes, mapped tags by way id)``: all that depends on the ways alone."""
    from structure_evidence import build_structures, connected_complexes
    mapped = {str(w['osm_id']): copy.deepcopy(w.get('tags') or {}) for w in ways}
    return connected_complexes(build_structures(ways, ground, cell_size=cell_size)), mapped


def _proposals(evidence, *, frames, cell_size, terrain, overrides, split_out, held=None) -> list:
    """Candidates from :func:`_grouped_evidence`, pavements merged into their host's complex.

    Numbers come from the complexes before any merge, and a merged one takes its host's name, so
    a grouping (which depends on cached lidar) never renames another candidate.

    @param held: :func:`_held_refs`; complexes it records apart are not merged
    """
    from collections import Counter
    from structure_evidence import _id_key, to_dict
    complexes, mapped = evidence
    records = {s.osm_id: to_dict(s) for group in complexes for s in group}
    overrides = {k: v for k, v in (overrides or {}).items() if k in records}
    tests = pavement_members.judge_pavements(
        records.values(), None if terrain is None else structure_plan.Terrain(terrain),
        overrides=overrides, split_out=split_out)
    counts, parts = {}, []
    for members in complexes:
        coverage = Counter(cellmath.cell_of(x, z, size=cell_size)
                           for x, z in set().union(*(s.deck for s in members)))
        home = min(coverage, key=lambda c: (-coverage[c], c))
        counts[home] = counts.get(home, 0) + 1
        parts.append({'member_ids': [s.id for s in members], 'home': list(home), 'n': counts[home],
                      'cells': [list(c) for c in sorted(coverage)]})
    ways = [{s.osm_id for s in members} for members in complexes]
    parent = list(range(len(complexes)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    group_of = {osm_id: i for i, group in enumerate(ways) for osm_id in group}
    for osm_id, test in tests.items():
        if test['pavement']:
            for host in test['host']:
                parent[find(group_of[osm_id])] = find(group_of[host])
    merged: dict = {}
    for i in range(len(complexes)):
        merged.setdefault(find(i), []).append(i)
    found = []
    for group in merged.values():
        roads = [i for i in group if any(pavement_members.is_host(records[w]) for w in ways[i])]
        primary = roads[0] if len(group) > 1 else group[0]
        taken, kept = [primary], set(ways[primary])
        for i in sorted((i for i in group if i != primary), key=lambda i: (i not in roads, i)):
            hosted = i in roads or any(set(tests[w]['host']) & kept for w in ways[i]
                                       if tests.get(w, {}).get('pavement'))
            if hosted and _may_merge(held or {}, parts, ways, primary, i):
                taken.append(i)
                kept |= ways[i]
        for one in [sorted(taken), *([i] for i in group if i not in taken)]:
            found.append((min(one), one, primary if len(one) > 1 else one[0]))
    out = []
    for _first, one, named in sorted(found):
        rows = []
        for osm_id in sorted((w for i in one for w in ways[i]), key=_id_key):
            row = {'structure': records[osm_id]}
            if osm_id in overrides:
                row['params'] = {'pavement_of': overrides[osm_id]}
            if osm_id in tests:
                row['pavement_test'] = tests[osm_id]
            rows.append(row)
        cells = sorted({tuple(c) for i in one for c in parts[i]['cells']})
        item = _candidate(rows, parts[named]['home'], parts[named]['n'], cells, mapped, frames)
        if len(one) > 1:
            item['apart'] = [parts[i] for i in one]
        out.append(item)
    return out


def _may_merge(held, parts, ways, primary, other) -> bool:
    """Whether what is already planned, saved or built lets ``other`` join the host's complex.

    A record under the host's name must hold both. Without one, no other record may hold part of
    them: merging would hide the rest behind that record, or claim its ways twice.
    """
    union = ways[primary] | ways[other]
    host, own = (structure_name(parts[i]['home'], parts[i]['n']) for i in (primary, other))
    if host in held:
        return union <= (held[host] or set())
    if own in held and not held[own]:
        return False  # recorded without its ways: it means the complex of that name
    return all(refs is None or not refs & union or union <= refs for refs in held.values())


def _candidate(rows, home, n, cells, mapped, frames) -> dict:
    """One proposal over member rows (in member-id order)."""
    records = [row['structure'] for row in rows]
    columns = {tuple(q) for st in records for q in st['deck']}
    refs = [st['osm_id'] for st in records]
    evidence_ids = set(refs) | {c['osm_id'] for st in records for c in st['crosses']}
    hosted = any(row.get('pavement_test', {}).get('pavement') for row in rows)
    lead = next((st for st in records if hosted and st['form'] == 'road_bridge'), records[0])
    name = structure_name(home, n)
    return {'id': name, 'kind': KIND, 'name': name, 'cell': list(home), 'home': list(home), 'n': n,
            'cells': [list(c) for c in cells],
            'member_ids': [st['id'] for st in records], 'refs': ['w' + r for r in refs],
            'label': f'{lead["form"].replace("_", " ")} ({len(rows)} members)',
            'bbox': [min(x for x, z in columns), min(z for x, z in columns),
                     max(x for x, z in columns), max(z for x, z in columns)],
            'area': len(columns),
            'members': rows,
            'evidence': {'osm': {r: mapped[r] for r in sorted(evidence_ids) if r in mapped},
                         'frames': sorted(set(frames))}}


def indoor_footbridge_refs(item) -> set[str]:
    """Mapped indoor corridor bridges in a proposal or saved structure spec.

    The complete source tags are stored in evidence.osm. A member's own tags
    retain only the traits used by the recipe.
    """
    return _indoor_footbridge_members(item)[0]


def _indoor_footbridge_members(item) -> tuple[set[str], set[str]]:
    """Refs confirmed indoor, and refs with missing tags that cached map evidence can fill."""
    evidence = item.get('evidence')
    tags_by_way = evidence.get('osm') if isinstance(evidence, dict) else None
    tags_by_way = tags_by_way if isinstance(tags_by_way, dict) else {}
    confirmed, unknown = set(), set()
    for row in item['members']:
        structure = row['structure']
        if structure['form'] != 'footbridge':
            continue
        way = structure['osm_id']
        source = tags_by_way.get(way)
        tags = dict(structure.get('tags', {}))
        if isinstance(source, dict):
            tags.update({key: value for key, value in source.items() if isinstance(value, str)})
        highway, indoor = (tags.get(key, '').strip() for key in ('highway', 'indoor'))
        if highway not in ('', 'corridor') or indoor == 'no':
            continue
        if highway == 'corridor' and indoor:
            confirmed.add('w' + way)
        else:
            unknown.add('w' + way)
    return confirmed, unknown


def planned_indoor_footbridges(reg, cell, ids) -> dict[str, str]:
    """Reasons for old plans whose entire saved or recorded membership is unsupported."""
    from plan_refs import plan_ref_sources

    indoor_plans, needs_map, without_spec = {}, {}, []
    for fid in ids:
        path = Path(reg.root) / 'site' / 'builds' / f'{fid}.json'
        try:
            spec = load_spec(path)
        except FileNotFoundError:
            without_spec.append(fid)
        except (OSError, ValueError):
            continue  # unreadable spec cannot establish the eligibility of its members
        else:
            confirmed, unknown = _indoor_footbridge_members(spec)
            if len(confirmed) == len(spec['members']):
                indoor_plans[fid] = INDOOR_FOOTBRIDGE_REASON
            elif len(confirmed | unknown) == len(spec['members']):
                needs_map[fid] = unknown
    if without_spec:
        recorded = plan_ref_sources(reg.root, without_spec, registry=reg, cells=[cell])
        needs_map.update({fid: refs for fid, (refs, _source) in recorded.items() if refs})
    if needs_map:
        indoor = set().union(*(indoor_footbridge_refs(item) for item in proposal(cell, reg)))
        indoor_plans.update({fid: INDOOR_FOOTBRIDGE_REASON for fid, refs in needs_map.items() if refs <= indoor})
    return indoor_plans


def ungroup(item) -> list:
    """The candidates a merged pavement proposal was made of, or nothing for any other."""
    rows = {row['structure']['id']: row for row in item['members']} if item.get('apart') else {}
    return [_candidate([rows[i] for i in part['member_ids']], part['home'], part['n'], part['cells'],
                       item['evidence']['osm'], item['evidence']['frames'])
            for part in item.get('apart', ())]


def _held_refs(reg) -> dict:
    """``{feature name: way ids}`` for every feature planned, dismissed, saved or built that holds ways.

    A structure or station record that names no ways is kept with None. Other names (a note-only plan
    ``road_bridge_w1``, for one) count when their refs name ways.
    """
    from plan_refs import plan_ref_sources
    names = {e.plan for e in reg.entries() if e.kind == 'build' and e.pass_ == 'feature' and not e.undone}
    for cell, view in reg.view().items():
        names |= {f.id for f in view.features} | set(reg.plan_dismissed_ids(cell))
    names |= {path.stem for path in (Path(reg.root) / 'site' / 'builds').glob('*.json')}
    out = {name: {ref[1:] for ref in refs if ref.startswith('w')} or None
           for name, (refs, _source) in plan_ref_sources(reg.root, names, registry=reg).items()}
    return {name: ways for name, ways in out.items() if ways or name.startswith((KIND + '_', 'station_'))}


def proposal(cell, reg, *, source=None, frame=None, frames=(), ground=None) -> list:
    """Read cached map lines and return complexes touching ``cell``; no live calls.

    Combine full ways across clips before grouping so cell boundaries do not cut
    a connected complex into independent proposals. Duplicate ways use the longest
    geometry, with deterministic content tie breaks. Explicit source/frame inputs
    provide the fixture seam. Missing clips yield no proposals.
    The map evidence is reused within a process while the clips are unchanged. Pavement grouping
    also reads cached lidar ground, the ``pavement_of`` / ``split_out`` of saved specs and what is
    already planned or built: ways recorded apart stay separate candidates, and a footway whose host
    is built without it carries a ``refusal`` (deferred, with the regroup reason).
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

    if ground is not None:
        evidence = _grouped_evidence(_ways_from_clips(sources, frame), ground, None)
    else:
        evidence = tuple(memo_over_clips(
            ('structure',), sources, frame,
            lambda: list(_grouped_evidence(_ways_from_clips(sources, frame), None, None)),
            lambda _row: True))
    overrides, split_out = _saved_pavement_params(reg.root)
    found = _proposals(evidence, frames=tuple(frames), cell_size=None,
                       terrain=ground if ground is not None else _cached_terrain(),
                       overrides=overrides, split_out=split_out, held=_held_refs(reg))
    found = [item for item in found if list(cell) in item['cells']]
    _refuse_beside_built_hosts(found, reg, ground)
    return found


def _refuse_beside_built_hosts(items, reg, ground) -> None:
    """Mark proposals of a pavement whose host is already built without it (:func:`built_host_refusal`)."""
    dismissed = {name for c in reg.view() for name in reg.plan_dismissed_ids(c)}
    for item in items:
        hosted = any(row.get('pavement_test', {}).get('pavement') for row in item['members'])
        rail = any(row['structure']['carrier'] == 'rail' for row in item['members'])
        if not hosted or rail or item['name'] in dismissed:
            continue
        reason = built_host_refusal(load_spec_dict(item), reg, ground)
        if reason:
            item['refusal'] = reason


def _saved_pavement_params(root) -> tuple:
    """``({way id: pavement_of}, split-out way ids)`` recorded on saved structure specs."""
    overrides, split_out = {}, set()
    for path in sorted((Path(root) / 'site' / 'builds').glob('structure_*.json')):
        try:
            members = load_spec(path)['members']
        except (OSError, ValueError):
            continue  # the registry check reports a malformed spec
        for member in members:
            osm_id = member['structure']['osm_id']
            value = member.get('params', {}).get('pavement_of')
            if value is not None:
                overrides[osm_id] = value
            if member.get('split_out'):
                split_out.add(osm_id)
    return overrides, split_out


def _cached_terrain():
    """Terrain lookup over cached lidar, loaded per cell; None where there is no usable lidar."""
    held: dict = {}

    def at(x, z):
        cell = cellmath.cell_of(x, z)
        if cell not in held:
            try:
                from railway_feature import ground_for_box
                held[cell] = structure_plan.Terrain(ground_for_box(cellmath.bounds(cell)))
            except Exception:  # no usable lidar: the level stays unknown and the inference line says so
                held[cell] = None
        return None if held[cell] is None else held[cell](x, z)

    return at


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
    for key in ('building_landings', 'building_join_pins', 'generated_building_join_pins', 'bridge_parts'):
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
    if reg is not None:
        refused = built_host_refusal(spec, reg, ground)
        if refused:
            raise ValueError(refused)
    if spec.get('building_landings') and ground is None:
        raise ValueError('recording building landings needs ground to plan their door pins')
    spec = record_planned_decks(spec, ground, reg, refresh_pins=False)
    target = Path(root) / 'site' / 'builds' / (spec['name'] + '.json')
    if target.exists():
        saved = load_spec(target)
        if _comparable(saved, saved) == _comparable(spec, saved):
            return target
        raise ValueError(f'saved structure spec differs: {target}')
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open('x', encoding='utf-8') as fh:
        fh.write(json.dumps(spec, indent=2, sort_keys=True) + '\n')
    return target


def _comparable(spec, saved) -> dict:
    """``spec`` without what a spec saved before pavements could not record.

    That is each member's ``pavement_test``, and the ``sidewalk`` or ``foot`` tags of a member whose
    saved record has none; alone they are no difference.
    """
    had = {m['structure']['id']: m['structure'].get('tags', {}) for m in saved['members']}
    members = []
    for member in spec['members']:
        member = {k: v for k, v in member.items() if k != 'pavement_test'}
        st = dict(member['structure'])
        tags = st.pop('tags', {})
        for prefix in ('sidewalk', 'foot'):
            if not any(k.startswith(prefix) for k in had.get(st['id'], {})):
                tags = {k: v for k, v in tags.items() if not k.startswith(prefix)}
        member['structure'] = {**st, **({'tags': tags} if tags else {})}
        members.append(member)
    return {**{k: v for k, v in spec.items() if k != 'retires'}, 'members': members}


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
    footway = pavement_members.is_footway(st)
    if params.get('pavement_of') is not None:
        if not footway:
            raise ValueError(f"member {st['id']} is not a path bridge and takes no pavement_of")
        if type(params['pavement_of']) is int:
            params['pavement_of'] = str(params['pavement_of'])
    test = raw.get('pavement_test')
    if test is not None and (not footway or not isinstance(test, dict) or not isinstance(test.get('pavement'), bool)
                             or not isinstance(test.get('text'), str)
                             or not (test.get('host') is None or (isinstance(test['host'], list)
                                     and all(isinstance(h, str) for h in test['host'])))
                             or (test['pavement'] and not test.get('host'))):
        raise ValueError(f"member {st['id']}: pavement_test needs a path bridge, pavement, host and text")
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
    if 'pavement_of' in spec.get('params', {}):
        raise ValueError('pavement_of is a member parameter')
    if 'bridge_parts' in spec:
        bridge_parts.validate_rows(spec['bridge_parts'])
    for row in spec.get('join_pins', []):
        _check_pin(row, seen)
    retires = spec.get('retires', [])
    if not isinstance(retires, list) or any(
            not isinstance(row, dict) or not isinstance(row.get('feature'), str) or not row['feature']
            or not (row.get('entry') is None or (type(row['entry']) is int and row['entry'] > 0))
            for row in retires):
        raise ValueError('retires must be rows of a feature name and a journal entry or null')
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


def record_planned_decks(raw, ground=None, reg=None, *, refresh_pins=True, retiring=()) -> dict:
    """Explicitly re-plan a spec's railway deck handoff before saving it.

    Cached ground is loaded only when a deck or building landing needs planning. This
    function does not require the railway to exist: the handoff must precede it.
    Landing pins refresh from saved generated-pin provenance; candidate saves set
    ``refresh_pins=False`` so every supplied pin remains an explicit constraint.
    ``retiring`` is the regroup preview's list of features to be undone (:func:`plan_complex`).
    """
    spec = load_spec_dict(raw)
    if (rail_crossing_members(spec) or spec.get('building_landings')
            or 'generated_building_join_pins' in spec):
        doc = plan_complex(spec, ground if ground is not None else ground_for_spec(spec), reg,
                           retiring=retiring)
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
    if pavement_hosts(spec):
        margin += PAVEMENT_MARGIN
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


def terrain_for(spec, ground, reg=None, *, retiring=()):
    """Built feature ground, then unbuilt recorded surface levels, then lidar terrain."""
    from built_surface import BuiltSurface
    return BuiltSurface(ground, reg, box=ground_box(spec), exclude=(spec['name'], *retiring),
                        planned=spec.get('surface', ()))


def plan_complex(spec, ground, reg=None, *, retiring=()) -> dict:
    """Run the planner over current built ground, with lidar fallback and owner provenance.

    The result has ``bridge_parts`` (rows of built parts and gaps) when the spec has pavements
    or lists parts itself.

    @param retiring: features a regroup preview treats as already undone (dry planning only)
    """
    members = [{'structure': m['structure'], 'recipe': m.get('recipe'), 'params': m.get('params', {}),
                'material_hint': m.get('material_hint'),
                'split_out': m.get('split_out', False)} for m in spec['members']]
    terrain = terrain_for(spec, ground, reg, retiring=retiring)
    paved = pavement_hosts(spec)
    doc = structure_plan.plan_structures(members, terrain, rail_ends=rail_ends(spec), params=spec.get('params'),
                                         pins=pins(spec), pavements=paved,
                                         occupied=neighbour_structure_volume(spec, ground, reg, terrain,
                                                                             retiring=retiring))
    _report_pavements(spec, doc, paved)
    rows = [row for c in doc['complexes'] for row in c.get('bridge_parts', ())]
    rows += copy.deepcopy(spec.get('bridge_parts', []))
    if rows:
        doc['bridge_parts'] = rows
    doc['built_surface'] = terrain.provenance()
    return doc


def pavement_hosts(spec) -> dict:
    """``{member id: host way ids}`` for members this spec plans as pavements.

    The member's ``pavement_of`` overrides its recorded test; a split-out member is never one,
    and the host has to be in the spec.
    """
    roads = {m['structure']['osm_id'] for m in spec['members'] if pavement_members.is_host(m['structure'])}
    out = {}
    for member in spec['members']:
        st, override = member['structure'], member.get('params', {}).get('pavement_of')
        if not pavement_members.is_footway(st) or member.get('split_out') or override is False:
            continue
        test = member.get('pavement_test') or {}
        hosts = [str(override)] if override is not None else (test['host'] if test.get('pavement') else [])
        hosts = [h for h in hosts if h in roads]
        if hosts:
            out[st['id']] = hosts
    return out


def paved_members(spec, doc) -> dict:
    """:func:`pavement_hosts` less the footways the plan kept apart for a route pin at another level."""
    apart = doc.get('off_level', {})
    return {k: v for k, v in pavement_hosts(spec).items() if k not in apart}


def _report_pavements(spec, doc, paved) -> None:
    """Add each footway's pavement test line and what its override did."""
    plans = {m['id']: m for c in doc['complexes'] for m in c['members']}
    for member in spec['members']:
        mid = member['structure']['id']
        plan, test = plans[mid], member.get('pavement_test')
        override = member.get('params', {}).get('pavement_of')
        if test:
            plan['inferences'].append(test['text'])
        if mid in doc.get('off_level', {}):
            plan['inferences'].append(f"not planned as a pavement: its recorded route pin is at level "
                                      f"{doc['off_level'][mid]}, not the road deck's")
        if override is not None:
            plan['inferences'].append(
                'pavement_of is false: not a pavement' if override is False else
                f'pavement_of names road bridge way {override}: ' + ('a pavement of it' if mid in paved else
                'not planned as its pavement (the way is not in this spec, or the member is split out)'))
    for c in doc['complexes']:
        c['inferences'] = [dict(text=t, member=p['id']) for p in c['members'] for t in p['inferences']]


def built_host_refusal(spec, reg, ground=None, *, retiring=()) -> str:
    """Why a footway cannot be built beside a host already built without it, or an empty string.

    A footway that a standing structure entry built, or that this spec's own entry recorded (undone
    or not), may be rebuilt as recorded. Otherwise it is tested against the road bridges of each landed
    structure. A row an older entry marked ``omitted`` was never built. A footway with a route pin at
    another level than the host deck is not its pavement.

    @param spec: validated spec
    @param reg: cell journal
    @param ground: lidar arrays for the settled-ground test; cached lidar fills what they lack
    @param retiring: hosts a regroup preview treats as already undone
    """
    footways = [m for m in spec['members'] if pavement_members.is_footway(m['structure'])
                and not m.get('split_out') and m.get('params', {}).get('pavement_of') is not False]
    if reg is None or not footways:
        return ''
    built = {str(row.get('osm_id')) for e in reg.entries()
             if e.kind == 'build' and e.pass_ == 'feature' and e.status == 'landed' and e.meta.get('kind') == KIND
             for row in e.meta.get('members', ())
             if e.plan == spec['name'] or not (e.undone or row.get('omitted'))}
    footways = [m for m in footways if m['structure']['osm_id'] not in built]
    if not footways:
        return ''
    hosts = []
    for entry in active_structures(reg):
        path = Path(reg.root) / 'site' / 'builds' / f'{entry.plan}.json'
        if entry.meta.get('kind') != KIND or entry.plan in retiring or not path.exists():
            continue
        held = {str(row.get('osm_id')) for row in entry.meta.get('members', ())}
        try:
            roads = [m['structure'] for m in load_spec(path)['members']
                     if pavement_members.is_host(m['structure']) and m['structure']['osm_id'] in held]
        except (OSError, ValueError):
            continue  # the registry check reports a malformed spec
        if roads:
            ways = {r['osm_id'] for r in roads}
            tops = {(row.get('level') or {}).get('top') for row in entry.meta.get('members', ())
                    if str(row.get('osm_id')) in ways} - {None}
            hosts.append((entry.plan, roads, tops))
    if not hosts:
        return ''
    supplied = None if ground is None else structure_plan.Terrain(ground)
    cached = _cached_terrain()

    def terrain(x, z):
        y = None if supplied is None else supplied(x, z)
        return cached(x, z) if y is None else y

    pinned = pins(spec)
    for member in footways:
        st = member['structure']
        override = member.get('params', {}).get('pavement_of')
        for plan, roads, tops in hosts:
            if st['id'] in pinned and tops and pinned[st['id']] not in tops:
                continue
            test = pavement_members.judge_pavements(
                [st, *roads], terrain, overrides={} if override is None else {st['osm_id']: override}
            ).get(st['osm_id'])
            if test and test['pavement']:
                saved = (Path(reg.root) / 'site' / 'builds' / f"{spec['name']}.json").exists()
                names = [plan] + ([spec['name']] if saved and spec['name'] != plan else [])
                return (f"refusing: {st['id']} is a pavement of the road bridge already built as {plan} "
                        'without it, so it is not built beside it. Regroup: one spec for both, retire the old '
                        f"specs, undo the old features newest first, then apply; each live write needs the "
                        f"owner's go-ahead. Dry run: python3 scripts/structure_regroup.py --world WORLD "
                        f"{' '.join(names)} ({test['text']})")
    return ''


def neighbour_structure_volume(spec, ground, reg, terrain, *, retiring=()) -> dict:
    """Landed structure ownership and saved sibling bridge plans for path bridges.

    Landed volume always wins over a saved spec. Unbuilt non-path siblings reserve
    their planned blocks and clearance, so saving both specs makes apply order immaterial.
    """
    if reg is None or not any(m['structure']['kind'] == 'bridge' and m['structure']['carrier'] == 'path'
                              for m in spec['members']):
        return {}
    active = {e.plan: e for e in active_structures(reg) if e.plan != spec['name'] and e.plan not in retiring}
    volume = {pos: owner for pos, (owner, _state) in terrain.positions.items() if owner in active}
    box = ground_box(spec)
    for owner, entry in active.items():
        for x, z, y0, y1 in entry.meta.get('protected_air', ()):
            if box[0] <= x <= box[2] and box[1] <= z <= box[3]:
                volume.update(((x, y, z), owner) for y in range(y0, y1 + 1))
    own_ids = {m['structure']['id'] for m in spec['members']}
    for path in sorted((Path(reg.root) / 'site' / 'builds').glob('structure_*.json')):
        sibling = load_spec(path)
        if sibling['name'] == spec['name'] or sibling['name'] in active or sibling['name'] in retiring:
            continue
        paved = pavement_hosts(sibling)
        members = [m for m in sibling['members'] if m['structure']['kind'] == 'bridge'
                   and (m['structure']['carrier'] != 'path' or m['structure']['id'] in paved)
                   and m['structure']['id'] not in own_ids]
        roads = {m['structure']['osm_id'] for m in members if m['structure']['carrier'] == 'road'}
        paved = {i: hosts for i, hosts in paved.items() if roads & set(hosts)}
        members = [m for m in members if m['structure']['carrier'] != 'path' or m['structure']['id'] in paved]
        if not members:
            continue
        other = ground_box(sibling)
        if other[2] < box[0] or box[2] < other[0] or other[3] < box[1] or box[3] < other[1]:
            continue
        doc = structure_plan.plan_structures(members, terrain_for(sibling, ground, reg, retiring=retiring),
                                             rail_ends=rail_ends(sibling), params=sibling.get('params'),
                                             pins=pins(sibling), pavements=paved)
        if doc['failures']:
            raise StructureRefused(f"refusing: sibling {sibling['name']} cannot reserve its volume: {refusal(doc)}")
        for c in doc['complexes']:
            for m in c['members']:
                if m['id'] in doc.get('off_level', {}):
                    continue  # planned as its own footbridge, which reserves nothing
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


def standing_retired(spec, reg) -> list:
    """The features ``spec`` regroups whose recorded build is still standing.

    @param spec: validated spec
    @param reg: cell journal
    @returns: feature names, in the spec's order
    """
    if reg is None:
        return []
    return [row['feature'] for row in spec.get('retires', ()) if row['entry'] is not None
            and any(e.kind == 'build' and not e.undone and e.seq <= row['entry']
                    for e in reg.entries(plan=row['feature']))]


def _keep_line_bed(spec, doc, reg, exclude=()) -> None:
    """Drop a rail tunnel's floor and wall foot where its own line's bed already stands (#778).

    A tunnel along a skewed line overlaps the line's bed beside and beyond the recorded ends: both
    sit at the formation level. The landed bed is already a solid floor, so it stays and stays the
    line's. Only the deck or lining block of a rail member, at or below its floor level, over a
    :data:`LINE_BED` block of a landed railway carrying a line that member abuts, is dropped.
    Clears, rails, power blocks, higher courses and every other owner are left for the ownership
    check to refuse.

    The owners kept, amendments included, are recorded in ``doc['line_bed_owners']`` for
    :func:`metadata` to require: undoing or rebuilding one under the tunnel would leave holes.

    @param exclude: plan names the ownership check ignores, ignored here too
    """
    rails = rail_ends(spec)
    if reg is None or not rails:
        return
    from railway_feature import active_railways
    landed = list(active_railways(reg))
    abutted = {m['structure']['id']: {str(a['line_id']) for a in m['abutments']}
               for m in spec['members'] if m.get('abutments')}
    kept = set()
    for c in doc['complexes']:
        for m in c['members']:
            if m['kind'] != 'tunnel' or m['id'] not in rails:
                continue
            owners = {name for entry in landed
                      if abutted[m['id']] & {str(i) for i in entry.meta.get('line_ids') or ()}
                      for name in entry.meta.get('railway_owners', (entry.plan,))}
            solid = {m['params']['deck_block'], m['params']['lining_block']}
            floor = m['level']['floor_start']
            feet = {tuple(r[:3]) for r in m['blocks'] if r[1] <= floor and r[3] in solid}
            bed = {pos: owner for pos, (owner, state) in reg.owned(feet, exclude=exclude, real_only=True).items()
                   if owner in owners and state in LINE_BED}
            if not bed:
                continue
            m['blocks'] = [r for r in m['blocks'] if tuple(r[:3]) not in bed]
            names = sorted(set(bed.values()))
            kept.update(names)
            c['inferences'].append({'member': m['id'], 'text':
                                    f"the line's own bed is kept as the tunnel floor and wall foot at {len(bed)} "
                                    f"positions; undo {spec['name']} before undoing or rebuilding {', '.join(names)}"})
    if kept:
        doc['line_bed_owners'] = sorted(kept)


def build(raw, reg, ground, *, preview_modifies=(), retiring=(), check_rails=True) -> tuple:
    """Plan a structure complex, or refuse when it is not ready or any member fails.

    @param raw: spec dict
    @param reg: cell journal to read abutments and neighbours from
    @param ground: lidar arrays (``x0``, ``z0``, ``terrain``)
    @param preview_modifies: ground plans a checked reapply preview schedules for undo;
        only affects planning, never authorizes live writes
    @param retiring: features a regroup preview treats as already undone; dry planning only
    @param check_rails: False leaves :func:`require_rails_under` to the caller (regroup preview)
    @returns: ``(site plan, planner result)``
    @raises NotReady: when an abutting or neighbouring feature is missing
    @raises StructureRefused: when the planner reports a failed member
    """
    spec = load_spec_dict(raw)
    require_ready(spec, reg)
    standing = [n for n in standing_retired(spec, reg) if n not in retiring]
    if standing:
        raise StructureRefused(f"refusing: {spec['name']} regroups {', '.join(standing)}, still built; undo "
                               'the old features newest first (python3 scripts/structure_regroup.py --world '
                               f"WORLD {spec['name']})")
    refused = built_host_refusal(spec, reg, ground, retiring=retiring)
    if refused:
        raise StructureRefused(refused)
    doc = plan_complex(spec, ground, reg, retiring=retiring)
    if doc['failures']:
        raise StructureRefused('refusing: ' + refusal(doc))
    want = spec.get('planned_decks', {})
    got = planned_decks(spec, doc)
    if got != want:
        raise StructureRefused(f'refusing: bridge decks plan at {got}, but the railway handoff records {want}; '
                               're-save the structure spec and re-plan the railway')
    if check_rails:
        require_rails_under(spec, reg)
    _keep_line_bed(spec, doc, reg, (spec['name'], *preview_modifies, *retiring))
    # An air clear cancels a journal owner, so the normal solid-write clash check is insufficient.
    # Refuse the whole passage before any writes rather than leave an obstructed, partial bore.
    tunnel_positions = {tuple(p[:3]) for c in doc['complexes'] for m in c['members']
                        if m['kind'] == 'tunnel' for key in ('blocks', 'clear') for p in m[key]}
    owned = reg.owned(tunnel_positions, exclude=(spec['name'], *preview_modifies, *retiring),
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
    paved = paved_members(spec, doc)
    return {
        'kind': KIND,
        'tiled_backup': True,
        'cell': list(spec['cell']),
        'members': [{'id': m['id'], 'osm_id': m['osm_id'], 'kind': m['kind'], 'form': m['form'],
                     'recipe': m['recipe'], 'split_out': m['split_out'], 'level': m['level'],
                     **({'pavement_of': paved[m['id']]} if m['id'] in paved else {})}
                    for m in members],
        'complexes': [{'id': c['id'], 'members': [m['id'] for m in c['members']], 'joins': c['joins'],
                       'cells': c['cells']} for c in doc['complexes']],
        'built_surface': doc.get('built_surface', []),
        'line_features': line_features(spec),
        **({'requires_features': doc['line_bed_owners']} if 'line_bed_owners' in doc else {}),
        'planned_decks': spec.get('planned_decks', {}),
        **({'bridge_parts': doc['bridge_parts']} if 'bridge_parts' in doc else {}),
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
    for row in doc.get('bridge_parts', ()):
        what = f"gap {row['part']}: {row['gap']}" if 'gap' in row else f"part {row['part']}: {row['builds']}"
        lines.append(f"  {what} ({', '.join(row['sources'])})")
    return '\n'.join(lines)


# ---------------------------------------------------------------- split out


def split_member(raw, member_id: str, n: int, ground) -> tuple:
    """Cut one member out of a complex before anything is built.

    Both specs record the joins that were cut (level, direction, cell) and name each other, so each
    builds alone: a route join to exactly the recorded level, behind a gate that waits for the
    neighbour feature (or ``build_alone``).

    A road bridge takes its pavement members with it, and the other road members that share them;
    they keep the join pins already recorded on them. A pavement member cannot be split out alone:
    it has no supports.

    @param raw: the complex spec
    @param member_id: structure id of the member to split out
    @param n: ``n`` of the new spec, unique among structure specs of its cell
    @param ground: lidar arrays used to plan the joins
    @returns: ``(remaining spec, split-out spec)``
    @raises ValueError: when the member is unknown, alone or a pavement, nothing would remain, or the
        plan fails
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
    group = _split_group(spec, doc, member_id)
    plans = {m['id']: m for c in doc['complexes'] for m in c['members']}
    st = rows[member_id]['structure']
    home = list(cellmath.cell_of(int(st['start'][0]), int(st['start'][1])))
    alone = copy.deepcopy(spec)
    kept_pins = [copy.deepcopy(r) for r in spec.get('join_pins', ()) if r['member'] in group] if len(group) > 1 else []
    alone.update(cell=home, n=n, name=structure_name(home, n),
                 members=[copy.deepcopy(m) for k, m in rows.items() if k in group], join_pins=kept_pins)
    next(m for m in alone['members'] if m['structure']['id'] == member_id)['split_out'] = True
    rest = copy.deepcopy(spec)
    rest['members'] = [copy.deepcopy(m) for k, m in rows.items() if k not in group]
    rest['join_pins'] = [r for r in spec.get('join_pins', ()) if r['member'] not in group]
    for c in doc['complexes']:
        for j in c['joins']:
            if (j['a'] in group) == (j['b'] in group):
                continue
            mine, other = (j['a'], j['b']) if j['a'] in group else (j['b'], j['a'])
            for here, there, spec_here, spec_there in ((mine, other, alone, rest), (other, mine, rest, alone)):
                row = _pin(plans[here], plans[there], j, spec_there['name'])
                spec_here['join_pins'].append(row)
    for s in (alone, rest):
        if rail_crossing_members(s) or 'planned_decks' in spec:
            s['planned_decks'] = planned_decks(s, doc)
        s['join_pins'] = sorted(s['join_pins'], key=lambda r: (r['member'], r['with']))
    _split_building_pins(spec, doc, (rest, alone))
    return load_spec_dict(rest), load_spec_dict(alone)


def _split_group(spec, doc, member_id: str) -> set:
    """``member_id`` and what has to move with it: the pavements of a split road bridge and their hosts."""
    ids = {m['structure']['osm_id']: m['structure']['id'] for m in spec['members']}
    paved = {foot: {ids[w] for w in ways} for foot, ways in paved_members(spec, doc).items()}
    if member_id in paved:
        raise ValueError(f'{member_id} is a pavement member: it has no supports and cannot be split out alone; '
                         f"split out its road bridge ({', '.join(sorted(paved[member_id]))}), which takes it along")
    group = {member_id}
    while True:
        more = set().union(set(), *({foot} | hosts for foot, hosts in paved.items() if hosts & group))
        if more <= group:
            break
        group |= more
    if group >= set(ids.values()):
        raise ValueError(f'splitting out {member_id} takes every member with it: nothing would remain')
    return group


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
        if isinstance(members, (list, tuple)):
            # pavements share their host's level: the host alone gives the hint
            members = [m for m in members if not (isinstance(m, dict) and m.get('pavement_of'))]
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
