"""Journalled railway features built from validated, JSON-able corridor plans.

Spec: ``kind: railway``, ``name: railway_<tx>_<tz>``, ``cell: [tx,tz]``,
``plans: [railway_plan.plan_line(...) outputs]``, optional ``modifies`` and
``exclude_boxes`` (inclusive MC boxes covering exactly the columns that landed neighbours built, see
:func:`built_boxes`; never their wider planner boxes). Each plan may carry
``clear_to: [[x,z,y],...]`` from its recorded surface evidence. Metadata keeps
line ids, box cuts and gap end records (``junctions`` lists the ``junction`` gaps for a
person to finish); active journal entries are the coverage record, so normal feature
undo also removes coverage and column reservations.
"""
from __future__ import annotations

import argparse
from dataclasses import replace
import json
import os
from pathlib import Path

import cellmath
from railway_plan import (PLANNER_BOX, RAIL_CLEARANCE, SLOPE_MAX, deck_evidence, junction_corners, junction_gaps, plan_line,
                          share_footprints, validate_plan)
from site_kit import Plan
from tree_species import DEFAULT_LEAVES

KIND = 'railway'
BUILDER = 'railway_build'


def feature_name(cell) -> str:
    """Stable feature id for the cell that starts a corridor box."""
    return 'railway_' + '_'.join(str(int(n)).replace('-', 'm') for n in cell)


def feature_cell(name):
    """Starting cell of a canonical railway feature name, or None for another name."""
    import re
    match = re.fullmatch(r'railway_(m?\d+)_(m?\d+)', name or '')
    if not match:
        return None
    cell = tuple(-int(n[1:]) if n[0] == 'm' else int(n) for n in match.groups())
    return cell if feature_name(cell) == name else None


def _amendment_name(handoff):
    if (not isinstance(handoff, dict) or not isinstance(handoff.get('parent'), str)
            or feature_cell(handoff['parent']) is None
            or type(handoff.get('parent_seq')) is not int or handoff['parent_seq'] <= 0
            or not isinstance(handoff.get('predecessors'), list)
            or any(not isinstance(n, str) for n in handoff['predecessors'])):
        return None
    return handoff['parent'] + '_deck_' + str(handoff['parent_seq']) + '_' + str(len(handoff['predecessors']) + 1)


def active_amendments(reg, parent):
    """Current landed additions tied to this exact original railway entry."""
    latest = {}
    for entry in reg.entries():
        if entry.kind == 'build' and not entry.undone:
            latest[entry.plan] = entry
    return [e for e in latest.values() if e.status == 'landed'
            and e.pass_ == 'feature' and e.meta.get('kind') == 'railway-amendment'
            and _amendment_name(e.meta.get('railway_amendment')) == e.plan
            and parent.plan in e.meta.get('requires_features', ())
            and e.meta.get('railway_amendment', {}).get('parent') == parent.plan
            and e.meta['railway_amendment'].get('parent_seq') == parent.seq
            and e.meta.get('requires_feature_entries', {}).get(parent.plan) == parent.seq]


def active_railways(reg):
    """Landed railways with current amendment metadata projected onto their base."""
    seen = set()
    for entry in reversed(reg.entries()):
        if entry.plan in seen or entry.kind != 'build' or entry.pass_ != 'feature' or entry.undone:
            continue
        seen.add(entry.plan)
        if entry.status == 'landed' and entry.meta.get('kind') == KIND:
            amendments = active_amendments(reg, entry)
            if amendments:
                entry = replace(entry, meta={**amendments[-1].meta, 'kind': KIND,
                                            'railway_owners': [entry.plan] + [e.plan for e in amendments]})
            yield entry


def railway_owners(reg):
    """Map current railway and amendment owner names to their canonical railway."""
    return {name: e.plan for e in active_railways(reg)
            for name in e.meta.get('railway_owners', [e.plan])}


def amendment_scope(reg, build):
    """Exact landed parent whose existing cell plan authorizes a deck addition."""
    meta = build.meta or {}
    handoff = meta.get('railway_amendment', {})
    if (meta.get('kind') != 'railway-amendment' or not isinstance(handoff, dict)
            or handoff.get('parent') not in meta.get('requires_features', ())
            or build.plan != _amendment_name(handoff)
            or meta.get('requires_feature_entries', {}).get(handoff.get('parent')) != handoff.get('parent_seq')):
        return None
    for entry in active_railways(reg):
        if entry.plan == handoff.get('parent') and entry.seq == handoff.get('parent_seq'):
            return entry.plan
    return None


def column_boxes(columns) -> list:
    """Inclusive ``[x0, z0, x1, z1]`` boxes whose union is exactly the given ``(x, z)`` columns.

    Runs of consecutive z per x are merged across consecutive x when the run is identical, so a
    straight corridor is one box and a diagonal one is a staircase of runs.
    """
    by_x = {}
    for x, z in columns:
        by_x.setdefault(x, set()).add(z)
    boxes, open_runs = [], {}
    for x in sorted(by_x):
        zs = sorted(by_x[x])
        runs, start = [], zs[0]
        for prev, z in zip(zs, zs[1:] + [None]):
            if z is None or z != prev + 1:
                runs.append((start, prev))
                start = z
        current = {}
        for run in runs:
            began = open_runs.pop(run)[0] if run in open_runs and open_runs[run][1] == x - 1 else x
            current[run] = (began, x)
        boxes.extend([a, run[0], b, run[1]] for run, (a, b) in open_runs.items())
        open_runs = current
    boxes.extend([a, run[0], b, run[1]] for run, (a, b) in open_runs.items())
    return boxes


def built_columns(entry, reg):
    """``{(x, z)}`` columns a landed railway entry actually built, or None when the journal holds no plan for it."""
    recorded = reg.recorded(entry.plan)
    if recorded is not None:
        recorded = dict(recorded)
        for amendment in active_amendments(reg, entry):
            recorded.update(reg.cells_at(amendment.seq) or {})
    if not recorded:
        return None
    return {(x, z) for x, _y, z in recorded}


def built_boxes(entry, reg) -> list:
    """Boxes over the columns a landed railway entry actually built (its recorded plan positions).

    A neighbour's planner box (512 square) is territory it was allowed, not territory it built: a
    feature that continued from an earlier join builds only part of its box, and the strip it left
    belongs to the feature before it. Falls back to the entry's planner boxes when the journal holds no
    recorded plan for it.
    """
    columns = built_columns(entry, reg)
    if columns is None:
        return [list(box) for box in entry.meta.get('boxes', ())]
    return column_boxes(columns)


def covered(cell, reg) -> bool:
    """Whether an earlier landed box accounts for this whole cell."""
    x0, z0, x1, z1 = cellmath.bounds(cell)
    return any(a <= x0 and x1 <= c and b <= z0 and z1 <= d
               for entry in active_railways(reg) for a, b, c, d in entry.meta.get('boxes', ()))


def reserved_columns(cell, reg=None) -> set:
    """Railway footprint columns near a layer cell, derived from active journal blocks."""
    if reg is None:
        import script_env
        if not script_env.world_bound() and not os.environ.get('AI_WORLDBUILDER_REGISTRY_ROOT'):
            return set()
        from cell_registry import view_registry
        reg = view_registry()
    entries = list(active_railways(reg))
    if not entries:
        return set()
    x0, z0, x1, z1 = cellmath.bounds(cell, 12)
    out = set()
    for entry in entries:
        out.update((x, z) for x, z in (built_columns(entry, reg) or ())
                   if x0 <= x <= x1 and z0 <= z <= z1)
    return out


def _in_boxes(p, boxes) -> bool:
    return any(a <= p[0] <= c and b <= p[1] <= d for a, b, c, d in boxes)


def _unbuilt_in_cell(points, cell, boxes) -> bool:
    """Whether a way has a block in the cell that no landed box covers yet.

    A cell on the edge of a landed box is only partly covered; a line that runs only
    through the covered part needs no feature of its own (the earlier feature's join
    leads the next one on).
    """
    if not boxes:
        return True
    x0, z0, x1, z1 = cellmath.bounds(cell)
    for a, b in zip(points, points[1:]):
        if max(a[0], b[0]) < x0 or min(a[0], b[0]) > x1 + 1 or max(a[1], b[1]) < z0 or min(a[1], b[1]) > z1 + 1:
            continue
        n = max(1, int(max(abs(b[0] - a[0]), abs(b[1] - a[1])) * 2))
        for k in range(n + 1):
            p = (a[0] + (b[0] - a[0]) * k / n, a[1] + (b[1] - a[1]) * k / n)
            if x0 <= p[0] < x1 + 1 and z0 <= p[1] < z1 + 1 and not _in_boxes((int(p[0] // 1), int(p[1] // 1)), boxes):
                return True
    return False


def proposal(cell, reg, *, root=None, source=None, frame=None) -> list:
    """Cheap cell evidence check; no box extract or lidar is opened here.

    Explicit source/frame inputs are the synthetic/recorded fixture seam.
    Production searches only railway-labelled cell clips that overlap this cell.
    """
    if covered(cell, reg):
        return []
    boxes = [tuple(b) for entry in active_railways(reg) for b in entry.meta.get('boxes', ())]
    from railway_evidence import THROUGH, cell_has_railway, extract_railway_box
    from world_frame import load_frame
    if root is None:
        root = reg.root
    if source is None:
        from vector_map_clips import vector_map_clip_root
        try:
            clips = vector_map_clip_root(root)
        except FileNotFoundError:
            return []  # readiness separately reports missing cell evidence
        from osm_footprints import query_bbox
        x0, z0, x1, z1 = cellmath.bounds(cell)
        sources = []
        for path in sorted(clips.glob('*/*.geojson')):
            box = query_bbox(path, 'railway')
            if box and box[0] <= x0 and box[2] >= x1 and box[1] <= z0 and box[3] >= z1:
                sources.append(path)
        sources.sort(key=lambda p: ((lambda b: (b[2]-b[0]+1)*(b[3]-b[1]+1))(query_bbox(p, 'railway')), str(p)))
        sources = sources[:1]  # the smallest complete cell query is authoritative
    else:
        sources = [Path(source)]
    if not sources:
        return []
    refs = set()
    for path in sources:
        # Empty cell evidence needs no frame, and never loads a larger box.
        try:
            present = cell_has_railway(cell, path, frame=frame)
        except ValueError as exc:
            if frame is not None or 'frame is required' not in str(exc):
                raise
            frame = load_frame(Path(root) / 'config/world-frame.json')
            present = cell_has_railway(cell, path, frame=frame)
        if not present:
            continue
        frame = frame or load_frame(Path(root) / 'config/world-frame.json')
        refs.update(w.osm_id for w in extract_railway_box(cellmath.bounds(cell), source=path, frame=frame)
                    if w.kind == THROUGH and _unbuilt_in_cell(w.points, cell, boxes))
        if refs:
            break
    if not refs:
        return []
    return [{'id': feature_name(cell), 'kind': KIND, 'cell': list(cell),
             'label': 'Railway corridor', 'refs': sorted(refs),
             'bbox': list(cellmath.bounds(cell)), 'area': 0}]


def load_spec_dict(raw) -> dict:
    """Validate the entire feature before any Plan or journal write is created."""
    if not isinstance(raw, dict) or raw.get('kind') != KIND:
        raise ValueError('railway spec needs kind: railway')
    cell = raw.get('cell')
    if (not isinstance(cell, list) or len(cell) != 2
            or any(not isinstance(v, int) or isinstance(v, bool) for v in cell)):
        raise ValueError('railway cell must be two integers')
    amendment = raw.get('amendment')
    if amendment is not None:
        parent = feature_name(cell)
        if (_amendment_name(amendment) is None or amendment['parent'] != parent
                or raw.get('name') != _amendment_name(amendment)):
            raise ValueError('invalid railway amendment identity')
        if raw.get('modifies'):
            raise ValueError('railway amendments cannot modify other features')
    elif raw.get('name') != feature_name(cell):
        raise ValueError('railway name must match its starting cell')
    plans = raw.get('plans')
    if not isinstance(plans, list) or not plans:
        raise ValueError('railway spec needs corridor plans')
    for p in plans:
        if not isinstance(p, dict):
            raise ValueError('invalid railway corridor plan')
        if p.get('failures'):
            raise ValueError('railway planning failed: ' + json.dumps(p['failures']))
        try:
            from ground_palette import MATERIAL
            if not isinstance(p['line_id'], str) or not p['line_id']:
                raise ValueError('line_id must be a nonempty string')
            for key, length, coordinates in (('rails', 5, 3), ('columns', 5, 4),
                                             ('surfaces', 3, 2), ('planting', 4, 3),
                                             ('torches', 3, 3), ('torch_supports', 3, 3)):
                if not isinstance(p[key], list):
                    raise ValueError(f'{key} must be a list')
                for row in p[key]:
                    if (not isinstance(row, list) or len(row) != length
                            or any(not isinstance(v, int) or isinstance(v, bool) for v in row[:coordinates])):
                        raise ValueError(f'invalid {key} placement')
            if any(row[2] not in MATERIAL for row in p['surfaces']):
                raise ValueError('unknown railway surface kind')
            if any(row[4] not in ('bed', 'slope') for row in p['columns']):
                raise ValueError('unknown railway column kind')
            if {tuple(r[:2]) for r in p['surfaces']} != {tuple(r[:2]) for r in p['columns']}:
                raise ValueError('railway surface coverage differs from corridor columns')
            if (not isinstance(p['box'], list) or len(p['box']) != 4
                    or any(not isinstance(n, int) or isinstance(n, bool) for n in p['box'])):
                raise ValueError('invalid railway box')
            identities = p.get('track_way_ids')
            if identities is not None and (not isinstance(identities, list)
                    or len(identities) != len(p['tracks'])
                    or any(not isinstance(ids, list) or not ids
                           or any(not isinstance(w, str) or not w for w in ids) for ids in identities)):
                raise ValueError('invalid constituent track way identities')
            validate_plan(p)
            if not p['rails'] or len(p['box']) != 4:
                raise ValueError('empty railway plan or invalid box')
            for row in p.get('clear_to', ()):
                if len(row) != 3 or any(not isinstance(n, int) or isinstance(n, bool) for n in row):
                    raise ValueError('clear_to needs integer x,z,y rows')
        except (AssertionError, KeyError, IndexError, TypeError) as exc:
            raise ValueError(f'invalid railway plan: {exc}') from exc
    for box in raw.get('exclude_boxes', ()):
        if (len(box) != 4 or any(not isinstance(n, int) or isinstance(n, bool) for n in box)
                or box[0] > box[2] or box[1] > box[3]):
            raise ValueError('invalid previously covered box')
    if not isinstance(raw.get('modifies', []), list) or any(not isinstance(s, str) for s in raw.get('modifies', ())):
        raise ValueError('modifies must be plan names')
    return raw


def load_spec(path, *, root=None) -> dict:
    """Read and validate a saved railway feature spec; no world calls."""
    return load_spec_dict(json.loads(Path(path).read_text()))


def place_rails(plan: Plan, rails, torches, supports, *, support='stone') -> None:
    """Shared line/crossing placement seam: solid support, powered torch, exact rail states.

    Input rows are the planner's public placements. Support is y-3, torch y-2,
    formation y-1, rail y. Call after forming and clearing the carried surface.
    """
    for x, y, z in supports:
        plan.set(x, y, z, support)
    for x, y, z in torches:
        from block_store import block_id
        carrier = (x, y + 1, z)
        if block_id(plan.cells.get(carrier, 'minecraft:air')) in ('minecraft:air', 'minecraft:gravel'):
            plan.set(*carrier, support)
        plan.set(x, y, z, 'redstone_torch')
    for x, y, z, _shape, state in rails:
        plan.set(x, y, z, state)


def build(raw) -> Plan:
    """Convert validated corridor placements to the normal site_kit Plan."""
    spec = load_spec_dict(raw)
    from ground_palette import MATERIAL
    plan = Plan(spec['name'], input_cells=[spec['cell']])
    rail_columns = set()
    for corridor in spec['plans']:
        incoming_columns = {(r[0], r[2]) for r in corridor['rails']}
        if rail_columns & incoming_columns:
            raise ValueError('overlapping railway lines need a human')
        rail_columns.update(incoming_columns)
        previous = dict(plan.cells)
        surfaces = {(x, z): kind for x, z, kind in corridor['surfaces']}
        clear_to = {(x, z): y for x, z, y in corridor.get('clear_to', ())}
        for x, z, original, surface, _kind in corridor['columns']:
            plan.fill((x, min(original, surface) - 3, z), (x, surface, z), 'stone')
            plan.set(x, surface, z, MATERIAL[surfaces[(x, z)]])
            top = max(original, surface + RAIL_CLEARANCE, clear_to.get((x, z), surface))
            # clear_to may cap clearing beneath an overhead deck.
            if (x, z) in clear_to:
                top = clear_to[(x, z)]
            if top > surface:
                plan.fill((x, surface + 1, z), (x, top, z), 'air')
        for x, y, z, _kind in corridor['planting']:
            # The game derives leaf distance/waterlogged; plan only what it keeps (readback compares planned props).
            plan.set(x, y, z, DEFAULT_LEAVES)
        place_rails(plan, corridor['rails'], corridor['torches'], corridor['torch_supports'])
        if any(plan.cells.get(p) != b for p, b in previous.items()):
            raise ValueError('railway corridor plans disagree in their overlapping footprint')
    spans = {}
    for a, b, c, d in spec.get('exclude_boxes', ()):
        for x in range(a, c + 1):
            spans.setdefault(x, []).append((b, d))
    for x, y, z in tuple(plan.cells):
        if any(b <= z <= d for b, d in spans.get(x, ())):
            plan.cells.pop((x, y, z), None)
    if not plan.cells:
        raise ValueError('railway plan contains no uncovered positions')
    plan.outside_footprint_ok = 'mapped railway corridor; source ways recorded in railway spec'
    plan.capture_inputs()
    return plan


def metadata(spec) -> dict:
    """Portable railway records for coverage, column ownership and later crossing joins."""
    joins = []
    for corridor in spec['plans']:
        identities = corridor.get('track_way_ids', ())
        for join in corridor['joins']:
            tracks = []
            for record in join['tracks']:
                ti = record['track_index']
                ways = identities[ti] if 0 <= ti < len(identities) else []
                tracks.append({**record, 'way_ids': list(ways)})
            joins.append({**join, 'tracks': tracks})
    gaps = [{**g, 'line_id': p['line_id']} for p in spec['plans'] for g in p['gaps']]
    junctions = [{'line_id': g['line_id'], 'main_line_id': g['source'], 'track_index': g['track_index'],
                  'where': g['where'], 'last': g['columns'][-1], 'ends': g['ends']}
                 for g in gaps if g['kind'] == 'junction']
    amendment = spec.get('amendment')
    extra = ({'kind': 'railway-amendment', 'railway_amendment': amendment,
              'requires_features': [amendment['parent']] + amendment['predecessors'],
              'requires_feature_entries': {amendment['parent']: amendment['parent_seq']}}
             if amendment else {})
    return {'kind': KIND, **extra, 'tiled_backup': True, 'boxes': [p['box'] for p in spec['plans']],
            'line_ids': [p['line_id'] for p in spec['plans']], 'joins': joins,
            'gaps': gaps, 'junctions': junctions,
            'deck_evidence': [d for p in spec['plans'] for d in p.get('decks', ())],
            'track_paths': [{'way_ids': p.get('track_way_ids', [])[i], 'path': t['path'],
                             'rail_levels': [y + 1 for y in t['levels']]}
                            for p in spec['plans'] for i, t in enumerate(p['tracks'])
                            if i < len(p.get('track_way_ids', ()))]}


def _incoming_joins(line, prior, cell, built=None):
    """Match constituent tracks and directed boundary segments, never aggregate ids alone.

    A join whose next column already lies inside a landed box is spent: another feature
    went on from it. Only live joins lead a new feature, so a chain of features can grow
    from either end. Two live joins of one track inside this box (a hole between two
    built features) cannot both fix the profile and are refused.

    ``built`` maps a plan name to the columns that entry built. A join whose ``at`` column its
    entry did not build is not a seam but the entry's planner-box edge, crossed over ground an
    earlier feature owned (the entry excluded it). It leads nowhere; honouring it when that earlier
    feature is re-planned would cut the re-plan down to the part past the phantom join (#590).
    """
    built = built or {}
    spent = [tuple(box) for entry in prior for box in entry.meta.get('boxes', ())]
    from railway_plan import snap_track
    from plan_refs import norm_ref
    x0, z0, x1, z1 = cellmath.bounds(cell)
    cx, cz = (x0+x1+1)//2, (z0+z1+1)//2
    bx, bz, ex, ez = cx-PLANNER_BOX//2, cz-PLANNER_BOX//2, cx+PLANNER_BOX//2-1, cz+PLANNER_BOX//2-1
    by_track = {}
    for ti, poly in enumerate(line.tracks):
        path = snap_track(poly)
        indices = {q: i for i, q in enumerate(path)}
        ways = {norm_ref(w) for w in line.track_way_ids[ti]}
        for entry in prior:
            owned = built.get(entry.plan)
            for join in entry.meta.get('joins', ()):
                for record in join['tracks']:
                    at, nxt = tuple(record['at']), tuple(record['next'])
                    if owned is not None and at not in owned:
                        continue
                    if not (bx <= nxt[0] <= ex and bz <= nxt[1] <= ez) or _in_boxes(nxt, spent):
                        continue
                    old_ways = {norm_ref(w) for w in record.get('way_ids', ())}
                    same_track = bool(old_ways & ways) if old_ways else join.get('line_id') == line.id
                    if nxt not in indices:
                        if same_track:
                            raise ValueError('prior boundary join is not on the current constituent track')
                        continue
                    i = indices[nxt]
                    neighbours = {path[j] for j in (i-1, i+1) if 0 <= j < len(path)}
                    direction = cellmath.FACING.get(record['direction'])
                    aligned = ((nxt[0]-at[0], nxt[1]-at[1]) == direction
                               and (at in neighbours or at not in indices and i in (0, len(path)-1)))
                    if not aligned:
                        if same_track:
                            raise ValueError('prior boundary join direction cannot connect to the current track')
                        continue
                    if not same_track:
                        raise ValueError('prior boundary join lacks matching constituent track identity')
                    distance = (nxt[0]-cx)**2+(nxt[1]-cz)**2
                    candidate = {**record, 'track_index': ti}
                    if ti in by_track and candidate != by_track[ti][1]:
                        raise ValueError('conflicting prior boundary joins for one constituent track: '
                                         f'{list(by_track[ti][1]["next"])} and {list(nxt)}; '
                                         'start from a cell whose box holds only one of them')
                    by_track[ti] = distance, candidate
    return [{'line_id': line.id, 'tracks': [record]} for _distance, record in by_track.values()]


def _check_continuations(corridor, incoming, excludes):
    """The first rail remaining after overlap removal must meet the recorded old endpoint."""
    if corridor['failures']:
        return  # the normal spec validator reports the precise planner failure
    profiles = {track['track_index']: track for track in corridor['tracks']}
    rails = {(x, z): y for x, y, z, _shape, _block in corridor['rails']}
    for join in incoming:
        for record in join['tracks']:
            track = profiles.get(record['track_index'])
            if track is None:
                raise ValueError('prior boundary join has no continuation profile')
            uncovered = [tuple(q) for q in track['path']
                         if tuple(q) in rails and not any(a <= q[0] <= c and b <= q[1] <= d
                                                         for a, b, c, d in excludes)]
            if track['gap'][0]:
                # The track starts inside a gap (a junction or structure at the cut): the gap's
                # first end record is the earlier feature's last rail, so check that instead.
                joined = (tuple(track['path'][0]) == tuple(record['next'])
                          and track['levels'][0] + 1 == record['level'] and track['before'] == record['at']
                          and any(e.get('from_join') for g in corridor['gaps'] if g['track_index'] == record['track_index']
                                  for e in g['ends']))
            else:
                joined = (bool(uncovered) and uncovered[0] == tuple(record['next'])
                          and rails[uncovered[0]] == record['level'] and track['before'] == record['at'])
            if not joined:
                raise ValueError('first uncovered rail does not connect to its recorded boundary join')


def _check_seams(plan, incoming, excludes):
    """A track that runs from an earlier box into new ground needs a recorded join.

    Without one the new rails would start at an unrelated level where the old ones
    stop. The usual cause is a start cell whose box misses the join; start from the
    cell of that join instead (docs/plans/railway.md decision 17).
    """
    if not excludes or plan['failures']:
        return
    joined = {r['track_index'] for join in incoming for r in join['tracks']}
    rails = {(x, z) for x, _y, z, _shape, _block in plan['rails']}
    for track in plan['tracks']:
        cells = [tuple(q) for q in track['path']]
        covered_cells = [q for q in cells if _in_boxes(q, excludes)]
        if (track['track_index'] not in joined and covered_cells
                and any(q in rails and not _in_boxes(q, excludes) for q in cells)):
            at = covered_cells[0]
            raise ValueError(
                f'{plan["line_id"]} track {track["track_index"]} meets an earlier railway box at '
                f'{at[0]},{at[1]} but no recorded join leads into this box; start from the cell of '
                'the live join (see the join cells in the earlier feature metadata)')


def plan_feature(lines, ground, cell, *, reg=None, crossing_roads=None, road_surfaces=None,
                 structures=None, inferred_deck_usable=None, amend=False) -> dict:
    """Plan one feature from explicit evidence arrays and immutable through lines.

    ``structures`` is ``structure_evidence.by_osm_id`` for the overhead decks; unknown
    deck heights become railway gaps (see ``railway_plan.deck_evidence``). Lines that
    share rail columns are resolved here: the main line keeps its rails and the side
    track leaves ``junction`` gaps (``railway_plan.junction_gaps``); shared ground goes
    to one owner (``railway_plan.share_footprints``). Anything else still refuses.
    """
    prior = list(active_railways(reg)) if reg is not None else []
    parent = next((e for e in prior if e.plan == feature_name(cell)), None)
    if amend and parent is None:
        raise ValueError('railway amendment needs its original landed railway')
    if amend:
        prior = [e for e in prior if e.plan != parent.plan]
    owned = {e.plan: built_columns(e, reg) for e in prior}
    excludes = []
    for e in prior:
        cols = owned[e.plan]
        excludes.extend(column_boxes(cols) if cols is not None else [list(b) for b in e.meta.get('boxes', ())])
    joined = [_incoming_joins(line, prior, cell, owned) if prior else [] for line in lines]

    def plan_one(i, junctions=None):
        return plan_line(lines[i], ground, tuple(cell), joined[i], crossing_roads=crossing_roads,
                         road_surfaces=road_surfaces, structures=structures,
                         inferred_deck_usable=inferred_deck_usable, junction_gaps=junctions)

    plans = [plan_one(i) for i in range(len(lines))]
    if len(plans) > 1 and not any(p['failures'] for p in plans):
        # Lines that share rail columns: the main line keeps them, side tracks leave gaps.
        for i, side in junction_gaps(plans).items():
            plans[i] = plan_one(i, side)
        junction_corners(plans)
    if len(plans) > 1 and not any(p['failures'] for p in plans):
        share_footprints(plans)
    for line, joins, p in zip(lines, joined, plans):
        under, _decks = deck_evidence(line, structures, inferred_deck_usable)
        _check_seams(p, joins, excludes)
        _check_continuations(p, joins, excludes)
        p['track_way_ids'] = [list(ways) for ways in line.track_way_ids]
        deck = {tuple(q) for span in line.overhead for q in span.deck}
        p['clear_to'] = []
        for x, z, original, surface, _kind in p['columns']:
            i, j = x - ground['x0'], z - ground['z0']
            h = int(ground['h'][i][j])
            top = max(original, surface + RAIL_CLEARANCE, h)
            if (x, z) in deck or ('kind' in ground and ground['kind'][i][j] == 4):
                ceiling = under.get((x, z), None)
                if ceiling is None:
                    ceiling = int(ground.get('deck_y', ground['h'])[i][j])
                top = min(top, ceiling - 1)
            p['clear_to'].append([x, z, top])
    spec = {'kind': KIND, 'name': feature_name(cell), 'cell': list(cell),
            'plans': plans, 'exclude_boxes': excludes, 'modifies': []}
    if amend:
        predecessors = [e.plan for e in active_amendments(reg, parent)]
        spec['amendment'] = {'parent': parent.plan, 'parent_seq': parent.seq,
                             'predecessors': predecessors}
        spec['name'] = _amendment_name(spec['amendment'])
        amendment_plan(spec, build(spec), reg)  # fail before saving a destructive re-plan
    return load_spec_dict(spec)


def amendment_plan(spec, plan, reg):
    """Reduce a complete re-plan to conflict-free new positions; never rewrite owners."""
    handoff = spec['amendment']
    parent = next((e for e in active_railways(reg) if e.plan == handoff['parent']
                   and e.seq == handoff['parent_seq']), None)
    if parent is None:
        raise ValueError('railway amendment needs its original landed railway')
    prior = [e for e in active_amendments(reg, parent) if e.plan != spec['name']]
    if [e.plan for e in prior] != handoff['predecessors']:
        raise ValueError('railway amendment predecessors changed; re-plan the amendment')
    old = dict(reg.cells_at(parent.seq) or {})
    for entry in prior:
        old.update(reg.cells_at(entry.seq) or {})
    if not old or any(plan.cells.get(q) != state for q, state in old.items()):
        raise ValueError('railway amendment is not additive: original positions changed or disappeared')
    additions = {q: state for q, state in plan.cells.items() if q not in old}
    owned = reg.owned(additions, exclude=(spec['name'],), real_only=True)
    from block_store import block_id
    headroom = {(x, y + rise, z) for corridor in spec['plans']
                for x, y, z, _shape, _state in corridor['rails']
                for rise in range(1, RAIL_CLEARANCE)}
    entries = {}
    for entry in reg.entries():
        if entry.kind == 'build' and not entry.undone:
            entries.setdefault(entry.plan, []).append(entry)
    for q, (owner, state) in owned.items():
        entry = next(e for e in reversed(entries[owner]) if q in (reg.cells_at(e.seq) or {}))
        if (block_id(additions[q]) == 'minecraft:air' and entry.pass_ == 'feature'
                and entry.status == 'landed' and entry.seq > parent.seq
                and (q not in headroom or block_id(state) in
                     ('minecraft:air', 'minecraft:cave_air', 'minecraft:void_air'))):
            additions.pop(q)  # later station/crossing clearance remains its own
        else:
            raise ValueError(f'railway amendment conflicts with {owner} at {q}')
    if not additions:
        raise ValueError('railway amendment adds no positions')
    plan.cells = additions
    return plan


def ground_for_box(box, *, world=None) -> dict:
    """Mosaic cached lidar height maps across a planner box; never download or read the game."""
    import numpy as np
    from lidar_heightmap import reference_world
    world = world or reference_world()
    x0, z0, x1, z1 = box
    result = {'x0': x0, 'z0': z0}
    for key in ('terrain', 'h', 'kind'):
        result[key] = np.zeros((x1-x0+1, z1-z0+1), dtype=np.int16)
    result['have'] = np.zeros(result['terrain'].shape, dtype=bool)
    c0, c1 = cellmath.cell_of(x0, z0), cellmath.cell_of(x1, z1)
    for tx in range(c0[0], c1[0]+1):
        for tz in range(c0[1], c1[1]+1):
            hm = world.heightmap((tx, tz))
            hx, hz = hm['x0'], hm['z0']
            a, b = max(x0, hx), max(z0, hz)
            c, d = min(x1+1, hx+len(hm['h'])), min(z1+1, hz+len(hm['h'][0]))
            dst = (slice(a-x0, c-x0), slice(b-z0, d-z0))
            src = (slice(a-hx, c-hx), slice(b-hz, d-hz))
            for key in ('terrain', 'h', 'kind'):
                result[key][dst] = hm[key][src]
            result['have'][dst] = np.isfinite(hm['terrain'][src]) & np.isfinite(hm['h'][src])
    return result


def previous_landed(name, reg):
    """The latest landed (even if since undone) feature entry of a plan name, or None."""
    entries = [e for e in reg.entries(plan=name)
               if e.kind == 'build' and e.pass_ == 'feature' and e.status == 'landed']
    return entries[-1] if entries else None


def _explain_dropped(dropped, spec, plan) -> tuple:
    """Split landed positions the re-plan dropped under no neighbour into the two recorded rules (#593).

    ``regraded``: the column is still built but the dropped position lies below the re-plan's lowest position in
    it, at most three blocks below. The stone foundation sits three blocks under the lower of ground and surface, so a bed re-levelled upward
    (the #573 join pin lifts a whole approach ramp by one block) moves the foundation base up with it.
    ``released``: the column is gone from the re-plan but lies within ``SLOPE_MAX`` blocks of the re-plan's own
    bed (rail and gap columns): within reach of the re-levelled bed; cause not verified per column. Missing
    ground evidence or a skipped support, gap or deck column can also explain absence. Both rules require
    undoing the earlier entry before apply. A column far from every bed column matches neither rule.

    @returns: ``(regraded, released)`` position counts; the rest of ``dropped`` is unaccounted
    """
    import numpy as np
    lowest = {}
    for x, y, z in plan.cells:
        lowest[(x, z)] = min(y, lowest.get((x, z), y))
    bed = {(r[0], r[2]) for p in spec['plans'] for r in p['rails']}
    bed.update(tuple(q) for p in spec['plans'] for gap in p['gaps'] for q in gap['columns'])
    bed = np.array(sorted(bed), dtype=float).reshape(-1, 2)
    regraded = released = 0
    near = {}
    for x, y, z in dropped:
        if (x, z) in lowest:
            regraded += 1 <= lowest[(x, z)] - y <= 3
            continue
        if (x, z) not in near:
            near[(x, z)] = bool(len(bed)) and bool((np.hypot(bed[:, 0] - x, bed[:, 1] - z) <= SLOPE_MAX).any())
        released += near[(x, z)]
    return int(regraded), int(released)


def position_report(spec, plan, reg) -> dict:
    """Planned position count against the latest landed entry of the same feature, with the drop explained.

    A re-plan that drops territory (a neighbour's exclusion or join eating the feature's own strip) still
    passes the clash and readback gates, so the count is the signal. When the journal still holds the earlier
    entry's cells, every dropped position is attributed: under columns a landed neighbour built (it owns them
    now), by a recorded re-level rule (:func:`_explain_dropped`), or unaccounted. ``elsewhere`` is the gross
    count under no neighbour (``regraded`` + ``released`` + ``unaccounted``). ``shrunk`` is true only for a net
    drop larger than what neighbours rebuilt (#590), so ``unexplained`` is net while ``elsewhere`` is gross;
    ``unaccounted`` gross losses also block apply, regardless of net growth. ``text`` is the lines to print.
    """
    planned = len(plan.cells)
    earlier = previous_landed(spec['name'], reg)
    if earlier is None:
        return {'planned': planned, 'landed': None, 'shrunk': False,
                'text': f"{spec['name']}: {planned:,} positions planned; no earlier landed entry"}
    landed, drop = earlier.n, earlier.n - planned
    state = 'undone' if earlier.undone else 'live'
    text = f"{spec['name']}: {planned:,} positions planned; earlier landed entry (seq {earlier.seq}, {state}) holds {landed:,}"
    report = {'planned': planned, 'landed': landed, 'dropped': None, 'rebuilt': {}, 'unexplained': max(drop, 0)}
    old = reg.cells_at(earlier.seq)
    if old is not None:
        neighbours = {e.plan: cols for e in active_railways(reg) if e.plan != spec['name']
                      for cols in [built_columns(e, reg)] if cols}
        dropped = [q for q in old if q not in plan.cells]
        rebuilt, free = {}, []
        for q in dropped:
            owner = next((name for name, cols in neighbours.items() if (q[0], q[2]) in cols), None)
            if owner:
                rebuilt[owner] = rebuilt.get(owner, 0) + 1
            else:
                free.append(q)
        regraded, released = _explain_dropped(free, spec, plan)
        added = sum(1 for q in plan.cells if q not in old)
        report.update(dropped=len(dropped), rebuilt=rebuilt, added=added, elsewhere=len(free), regraded=regraded,
                      released=released, unaccounted=len(free) - regraded - released,
                      unexplained=max(drop - sum(rebuilt.values()), 0))
        if dropped or added:
            under = ', '.join(f'{name} {n:,}' for name, n in sorted(rebuilt.items())) or 'none'
            text += (f"\n  {len(dropped):,} landed positions not in the re-plan ({len(dropped) - len(free):,} under columns a "
                     f"neighbour built: {under}; {len(free):,} elsewhere: {regraded:,} re-levelled foundation under a column "
                     f"still built, {released:,} positions within reach of the re-levelled bed; cause not verified per column, "
                     f"{report['unaccounted']:,} "
                     f"unaccounted); {added:,} planned positions are new")
        if released and not earlier.undone:
            text += ('\n  released positions keep the earlier cut or fill unless the landed entry is undone first '
                     '(docs/plans/railway.md, Territory a re-plan keeps, #590)')
        if report['unaccounted']:
            text += (f"\n!!! {report['unaccounted']:,} landed positions are in no neighbour's columns and match no re-level "
                     'rule: a corridor moved or its evidence changed; find the cause before applying '
                     '(apply refuses without --accept-shrink)')
    if report['unexplained'] > 0:
        text += (f"\n!!! SHRUNK RE-PLAN: {drop:,} fewer positions than the landed entry, {report['unexplained']:,} of them not "
                 'under columns a neighbour built. A changed corridor or an unrelated exclusion dropped territory; find it '
                 'before applying (apply refuses without --accept-shrink)')
    report.update(shrunk=report['unexplained'] > 0, text=text)
    return report


def join_report(spec) -> list:
    """One line per crossing, bridge or tunnel gap: pinned flush, or why not and how far off flush."""
    lines = []
    for p in spec['plans']:
        for g in p['gaps']:
            if 'join_pinned' not in g:
                continue
            where = f"{p['line_id']} {g['kind']} at {g['where'][0]},{g['where'][1]} (track {g['track_index']})"
            if g['join_pinned']:
                short = g.get('join_pin_run')
                note = (f'; flat run cut to {short} cells so the one-block step sits on the nearest straight cell '
                        'before the abutment' if short else '')
                moved = g.get('join_stagger')
                if moved:
                    note += (f'; {moved["cells"]} staircase cells at {moved["at"][0]},{moved["at"][1]} regrouped '
                             f'(up to {moved["shift"]} blocks off the mapped line) so a straight cell takes the one-block step')
                lines.append(f'{where}: deck pinned flush with the banks{note}')
                continue
            why = g.get('join_unpinned')
            if why is None:
                lines.append(f'{where}: NOT pinned (reason not recorded; re-plan to see why)')
                continue
            lines.append(f"{where}: NOT pinned ({why['reason']}): {why['detail']}; "
                         f"banks {why['banks']}, deck {why['deck']}")
    return lines


def run(path, *, do_apply=False, accept_shrink=False, reg=None) -> Plan:
    """Build one saved spec through the normal guarded, backed-up apply path.

    Prints the join pin report and the planned-versus-landed position count; a shrunken re-plan or one with unaccounted dropped positions is
    refused on apply unless ``accept_shrink``.
    """
    spec = load_spec(path)
    plan = build(spec)
    for line in join_report(spec):
        print(line)
    if reg is None:
        from cell_registry import view_registry
        reg = view_registry()
    amendment = spec.get('amendment')
    if amendment:
        plan = amendment_plan(spec, plan, reg)
        print(f"{spec['name']}: {len(plan.cells):,} additive positions; original and later owners preserved")
        report = {'shrunk': False, 'text': 'journalled railway deck amendment'}
    else:
        report = position_report(spec, plan, reg)
    print(report['text'])
    if (report['shrunk'] or report.get('unaccounted', 0)) and do_apply and not accept_shrink:
        raise SystemExit(f"{spec['name']}: refusing to apply a shrunken re-plan or unaccounted dropped positions; use --accept-shrink to override")
    from builder_provenance import builder_record, provenance
    from site_kit import apply
    apply(plan, dry=not do_apply, stage='feature-' + spec['name'], cell=spec['cell'],
          modifies=tuple(spec.get('modifies', ())), strict=True, readback_retries=2,
          meta={**metadata(spec), 'builder': builder_record('spec', path), **provenance(BUILDER, path)})
    return plan


def main(argv=None) -> int:
    """Build a saved railway spec, or create one from explicit cached evidence."""
    import script_env
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    script_env.add_world_arg(ap)
    ap.add_argument('spec', nargs='?')
    ap.add_argument('--cell')
    ap.add_argument('--railway-extract', type=Path)
    ap.add_argument('--points-extract', type=Path)
    ap.add_argument('--roads-extract', type=Path)
    ap.add_argument('--apply', action='store_true')
    ap.add_argument('--amend', action='store_true', help='save an addition-only deck amendment over a landed railway')
    ap.add_argument('--accept-shrink', action='store_true',
                    help='accept net shrinkage or unaccounted dropped positions from the earlier landed entry')
    args = ap.parse_args(argv)
    script_env.activate_world_from_args(args)
    if args.spec:
        if args.amend:
            ap.error('--amend is for planning; saved amendments carry their own identity')
        run(args.spec, do_apply=args.apply, accept_shrink=args.accept_shrink)
        return 0
    if not all((args.cell, args.railway_extract, args.points_extract, args.roads_extract)):
        ap.error('use a saved spec, or --cell with railway, points and roads extracts')
    if args.apply:
        ap.error('planning writes a spec only; review it then apply the saved spec')
    from cell_registry import view_registry
    from railway_evidence import extract_railway_box, read_map_points, build_lines, read_wgs84_features
    from world_frame import load_frame, wgs84_to_mc
    from osm_footprints import osm_tags
    from ground_sources import line_cells, road_width, SURFACE_KIND
    cell = cellmath.parse_cell(args.cell)
    reg = view_registry()
    if covered(cell, reg) and not args.amend:
        print('already covered by an earlier railway feature')
        return 0
    try:
        extracts = {path: read_wgs84_features(path) for path in
                    (args.railway_extract, args.points_extract, args.roads_extract)}
    except ValueError as exc:
        ap.error(str(exc))
    frame = load_frame()
    if not args.amend and not proposal(cell, reg, source=args.railway_extract, frame=frame):
        print('no through railway in this cell')
        return 0
    x0, z0, x1, z1 = cellmath.bounds(cell)
    cx, cz = (x0+x1+1)//2, (z0+z1+1)//2
    box = (cx-PLANNER_BOX//2, cz-PLANNER_BOX//2, cx+PLANNER_BOX//2-1, cz+PLANNER_BOX//2-1)
    roads = []
    for feat in extracts[args.roads_extract]:
        tags, geom = osm_tags(feat.get('properties') or {}), feat.get('geometry') or {}
        if not tags.get('highway') or geom.get('type') != 'LineString':
            continue
        roads.append({'osm_id': str(tags.get('osm_id') or tags.get('osm_way_id') or ''),
                      'tags': tags, 'points': [wgs84_to_mc(lat, lon, frame) for lon, lat, *_ in geom['coordinates']]})
    points = read_map_points(args.points_extract, frame)
    ways = extract_railway_box(box, source=args.railway_extract, frame=frame)
    lines = build_lines(ways, points, overhead=roads)
    surfaces, crossing_roads = {}, {}
    for road in roads:
        tags = road['tags']
        columns = line_cells(road['points'], road_width(tags)/2)
        if tags.get('bridge') not in ('yes', 'viaduct') and tags.get('tunnel') != 'yes':
            surfaces.update({q: SURFACE_KIND.get(tags.get('surface'), 'tarmac') for q in columns})
        for point in points:
            if tuple(point.at) in columns:
                crossing_roads[point.osm_id] = tags
    ground = ground_for_box(box)
    from structure_evidence import build_structures, by_osm_id
    rail_ways = [{'osm_id': w.osm_id, 'tags': dict(w.tags), 'points': list(w.points)} for w in ways]
    structures = by_osm_id(build_structures(roads + rail_ways, ground))
    # Saved station and structure decks take precedence over lidar evidence (#612).
    from planned_decks import recorded_decks
    structures.update(recorded_decks(script_env.ROOT))
    spec = plan_feature(lines, ground, cell, reg=reg, crossing_roads=crossing_roads,
                        road_surfaces=surfaces, structures=structures, amend=args.amend)
    out = Path(script_env.ROOT) / 'site/builds' / (spec['name']+'.json')
    if out.exists():
        raise SystemExit(f'{out} exists; preserve the recorded spec or choose its explicit rebuild path')
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(spec, indent=1)+'\n')
    print(out)
    for line in join_report(spec):
        print(line)
    if spec.get('amendment'):
        print(f"{len(amendment_plan(spec, build(spec), reg).cells):,} additive positions; original and later owners preserved")
    else:
        print(position_report(spec, build(spec), reg)['text'])
    return 0
