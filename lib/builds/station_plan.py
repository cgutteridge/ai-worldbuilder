"""Combined station planner: tracks, platforms, station buildings and the bridge over them (#605).

A pure, deterministic planner over a station candidate (:mod:`station_evidence`) and lidar
ground. It places no blocks, reads no world and writes no journal. It composes the planners that
already exist rather than replacing them: the railway feature planner
(:func:`railway_feature.plan_feature`) lays the tracks and the structure complex planner
(:func:`structure_plan.plan_structures`) the bridge. What it adds is the order between them and
the levels they share.

**Order and ownership** (:data:`ORDER`). Each stage plans over what the stages before it fixed:

1. ``tracks``, owned by the railway feature. The formation levels come from the railway planner.
   The bridge's planned deck is handed back to that planner as deck evidence with status
   ``planned`` (:data:`structure_evidence.PLANNED`), so the rails under the span are planned and
   their clearance checked against the deck that will be built. Without it a deck whose lidar
   height is unknown or untrusted (trial 599: the St Denys footbridge) becomes an ``overhead``
   gap with no rails under it. ``rails_under_span`` lists the rails under every planned deck; a
   track column under a deck with no rail is a failure, never left to chance.
2. ``platforms``, owned by the station. Each platform's columns (its area, or its line widened by
   ``platform_half_width``) less the track footprint (:data:`TRACK_CLEAR` columns either side of
   each rail, the railway planner's formation width) and less the station buildings. A platform
   column stands ``platform_rise`` blocks above the formation of the nearest rail, so its top block
   is level with the rail; its headroom is cleared.
3. ``buildings``, owned by the feature builder (the building designer), never built here. Each
   records the floor level it must meet: the level of the platform it touches, else the median
   ground under it (``joins`` kind ``floor``).
4. ``bridge``, owned by the station unless split out. The complex plans over the station surface:
   the journal-owned top solid of landed features, then planned platform and track levels, then
   lidar terrain. Landed embankment slopes keep their actual top instead of the nearest rail level. So a crossing's clearance is measured from the planned formation, and a stair or
   approach that comes down onto a platform stops at the platform's level. A stair or ramp end is
   anchored (``start_level`` / ``end_level``), first, at the top of a level deck it meets, at either
   end of the deck or anywhere along it; else it is left free where it meets another stair or ramp (a
   junction is a landing whose level the joined members fit between them, not the platform polygon it
   stands inside); else, as a lone end on a platform, at the platform top. Explicit member params
   win. A counted flight (``step_count``) whose rise contradicts its anchors drops its deck anchor
   and keeps its mapped rise. A flight raising a deck moves the anchors, so the complex is planned
   again on the planned deck tops until none moves (``ANCHOR_ROUNDS``).
   Bridge blocks never replace a rail or the formation under it (a failure); where a stair foot
   overlaps a platform top the bridge's block is kept. A way a footbridge member meets at one of its
   ends is a landing, not a crossing, so no clearance is held over it there
   (:func:`structure_plan._lands_on`).

The tracks and the bridge depend on each other (the deck clears the formation, the rails clear the
deck). The formation profile does not depend on the deck, so the planner plans the tracks with no
deck evidence, the bridge over that formation, then the tracks again with the planned deck, and
repeats (at most :data:`ROUNDS` times) until the formation under the span no longer changes.

A station with no bridge plans tracks, platforms and buildings. A station whose tracks fail plans
nothing else: every later stage stands on them.

All coordinates are Minecraft x, y, z; a block entry is ``[x, y, z, block]``.
"""
from __future__ import annotations

import copy
import math
import statistics
from types import SimpleNamespace

import structure_evidence as se
import structure_plan as sp
from station_evidence import area_columns

SCHEMA = 1
ORDER = ('tracks', 'platforms', 'buildings', 'bridge')
OWNERS = {'tracks': 'railway_build', 'platforms': 'station_build', 'buildings': 'feature_build',
          'bridge': 'station_build'}
# Columns either side of a rail that the railway planner's formation covers; platforms stop there.
TRACK_CLEAR = 2
ROUNDS = 3
DEFAULTS = {'platform_rise': 1, 'platform_half_width': 2, 'platform_headroom': 3,
            'platform_block': 'minecraft:smooth_stone', 'platform_fill': 'minecraft:stone_bricks'}
_INTS = {'platform_rise': 0, 'platform_half_width': 0, 'platform_headroom': 2}


def resolve_params(overrides=None) -> dict:
    """Station parameters: :data:`DEFAULTS`, then ``overrides``.

    @raises ValueError: on an unknown name, a number below its minimum or a block that is not text
    """
    out = dict(DEFAULTS)
    for key, value in (overrides or {}).items():
        if key not in DEFAULTS:
            raise ValueError(f'unknown station param {key!r}')
        if key in _INTS:
            if isinstance(value, bool) or not isinstance(value, int) or value < _INTS[key]:
                raise ValueError(f'station param {key} must be an integer of at least {_INTS[key]}')
        elif not isinstance(value, str) or not value:
            raise ValueError(f'station param {key} must be a block id')
        out[key] = value
    return out


# ---------------------------------------------------------------- inputs


def _tags(st: dict) -> dict:
    return st.get('tags') or {}


def is_sloped(st: dict, recipe=None) -> bool:
    """Whether a structure member is a stair or graded ramp (the planner's slope rule)."""
    return (sp.recipe_name(st, recipe) == sp.FOOTBRIDGE and st['carrier'] == 'path'
            and (_tags(st).get('highway') == 'steps' or _tags(st).get('ramp') == 'yes'))


def overhead_ways(members) -> list:
    """Road and path bridge members as the overhead ways the railway evidence reads."""
    out = []
    for m in members:
        st = m['structure']
        if st['kind'] != 'bridge' or st['carrier'] not in ('road', 'path'):
            continue
        tags = {**_tags(st), 'highway': st['carrier_tag'], 'bridge': st['style'], 'layer': str(st['layer'])}
        out.append({'osm_id': st['osm_id'], 'tags': tags, 'points': [tuple(p) for p in st['points']]})
    return out


def lines_for(tracks, members) -> tuple:
    """Railway lines over the station's track ways, with the bridge members as overhead spans."""
    from railway_evidence import Way, build_lines, classify
    ways = [Way(str(t['osm_id']), classify(t.get('tags') or {}),
                tuple((int(math.floor(p[0])), int(math.floor(p[1]))) for p in t['points']),
                tuple(sorted((str(k), str(v)) for k, v in (t.get('tags') or {}).items())))
            for t in tracks]
    return build_lines(ways, overhead=overhead_ways(members))


def deck_record(top: int, underside: int, reason: str) -> SimpleNamespace:
    """A stand-in deck evidence record (``.height``, status ``planned``) for the railway planner."""
    return SimpleNamespace(height=se.DeckHeight(se.PLANNED, top, underside, 0, 0, reason))


def planned_decks(bridge_doc, spans) -> dict:
    """``{osm_id: deck}`` for the planned bridge members over the tracks, in the railway's shape.

    Each deck is a :func:`deck_record` that :func:`railway_plan.deck_evidence` reads for the
    overhead span of the same way id. A stair or ramp gives its lowest underside.

    @param spans: way ids of the lines' overhead spans (the members that cross a track)
    """
    out = {}
    for c in (bridge_doc or {}).get('complexes', ()):
        for m in c['members']:
            if m['status'] != 'planned' or m['osm_id'] not in spans:
                continue
            level = m['level']
            thickness = m['params']['deck_thickness']
            low = level['top'] - level.get('rise', 0)
            out[m['osm_id']] = deck_record(low, low - thickness + 1,
                                           f"deck planned by the station at level {level['top']} "
                                           f"({level['source']})")
    return out


# ---------------------------------------------------------------- tracks


def plan_tracks(lines, ground, cell, decks) -> dict:
    """The railway feature's own plan of the station lines, with ``decks`` as overhead evidence.

    @returns: ``{'plans': [...], 'failures': [...]}``; a refused railway plan is one failure
    """
    import railway_feature
    try:
        spec = railway_feature.plan_feature(lines, ground, tuple(cell), structures=decks)
    except ValueError as exc:
        return {'plans': [], 'failures': [{'stage': 'tracks', 'member': 'tracks', 'conflict': str(exc)}]}
    return {'plans': spec['plans'], 'failures': []}


def formation(track_plans) -> dict:
    """``{(x, z): formation Y}`` along every track, gaps included (the continuous profile)."""
    out = {}
    for p in track_plans:
        for t in p['tracks']:
            for (x, z), y in zip(t['path'], t['levels']):
                out[(x, z)] = max(y, out.get((x, z), y))
    return out


def footprint(track_plans, rails: dict) -> dict:
    """``{(x, z): formation Y}`` over the track footprint: planned columns and the clear either side."""
    out = {(c[0], c[1]): c[3] for p in track_plans for c in p['columns']}
    for (x, z), y in rails.items():
        for dx in range(-TRACK_CLEAR, TRACK_CLEAR + 1):
            for dz in range(-TRACK_CLEAR, TRACK_CLEAR + 1):
                out.setdefault((x + dx, z + dz), y)
    return out


# ---------------------------------------------------------------- platforms


def _nearest(col, rails: dict):
    best = min(rails, key=lambda q: ((q[0] - col[0]) ** 2 + (q[1] - col[1]) ** 2, q))
    return best, rails[best]


def plan_platforms(platforms, rails: dict, track_cols: set, building_cols: set, terrain, p) -> tuple:
    """Platform columns, levels and blocks; returns ``(rows, failures)``.

    @param rails: ``{(x, z): formation Y}`` along the tracks (:func:`formation`)
    """
    rows, failures = [], []
    for plat in platforms:
        cols = set(area_columns(plat['points'], p['platform_half_width'])) - track_cols - building_cols
        if not cols:
            failures.append({'stage': 'platforms', 'member': plat['id'],
                             'conflict': 'no platform column is left beside the track footprint'})
            continue
        levels, blocks, clear, missing = {}, [], [], []
        for col in sorted(cols):
            _rail, y = _nearest(col, rails)
            top = y + p['platform_rise']
            levels[col] = top
            g = terrain(*col)
            if g is None:
                missing.append(col)
                continue
            for yy in range(min(g, top - 1) + 1, top):
                blocks.append([col[0], yy, col[1], p['platform_fill']])
            blocks.append([col[0], top, col[1], p['platform_block']])
            for yy in range(top + 1, max(g, top + p['platform_headroom']) + 1):
                clear.append([col[0], yy, col[1]])
        if missing:
            failures.append({'stage': 'platforms', 'member': plat['id'], 'location': list(missing[0]),
                             'conflict': f'no terrain under {len(missing)} platform columns'})
            continue
        rows.append({'id': plat['id'], 'osm_id': plat['osm_id'], 'track': plat.get('track'),
                     'level': {'min': min(levels.values()), 'max': max(levels.values())},
                     'columns': [[x, z, y] for (x, z), y in sorted(levels.items())],
                     'blocks': blocks, 'clear': clear})
    return rows, failures


# ---------------------------------------------------------------- buildings


def plan_buildings(buildings, platform_levels: dict, terrain) -> tuple:
    """Floor joins for the station buildings; returns ``(rows, failures)``."""
    rows, failures = [], []
    owner = {col: pid for pid, cols in platform_levels.items() for col in cols}
    levels = {col: y for cols in platform_levels.values() for col, y in cols.items()}
    for b in buildings:
        cols = area_columns(b['points'], 0.5)
        touching = sorted(q for col in cols for q in ((col[0] + dx, col[1] + dz)
                                                     for dx in (-1, 0, 1) for dz in (-1, 0, 1))
                          if q in levels)
        if touching:
            at = touching[0]
            rows.append({'id': b['id'], 'osm_id': b['osm_id'], 'columns': len(cols),
                         'join': {'member': b['id'], 'kind': 'floor', 'level': levels[at],
                                  'meets': owner[at], 'at': list(at)}})
            continue
        ground = sorted(g for g in (terrain(*c) for c in cols) if g is not None)
        if not ground:
            failures.append({'stage': 'buildings', 'member': b['id'], 'conflict': 'no terrain under the building'})
            continue
        at = min(cols)
        rows.append({'id': b['id'], 'osm_id': b['osm_id'], 'columns': len(cols),
                     'join': {'member': b['id'], 'kind': 'floor', 'level': int(statistics.median_low(ground)),
                              'meets': 'ground', 'at': list(at)}})
    return rows, failures


# ---------------------------------------------------------------- bridge


class _Surface:
    """Built ground, then planned platform tops and track formation, then lidar terrain."""

    def __init__(self, terrain, track: dict, platforms: dict):
        self.terrain, self.track = terrain, track
        built = getattr(terrain, 'columns', {})
        self.platforms = {col: built[col][0] if col in built else y for col, y in platforms.items()}

    def __call__(self, x: int, z: int):
        col = (x, z)
        if col in getattr(self.terrain, 'columns', {}):
            return self.terrain(x, z)
        if col in self.platforms:
            return self.platforms[col]
        if col in self.track:
            return self.track[col]
        return self.terrain(x, z)

    def landing_surface(self, col, out):
        """Audit a platform landing against platform tops, excluding terrain beyond its edge."""
        dx, dz = sp.DIRS[out]
        if any((col[0] + dx * i, col[1] + dz * i) in self.platforms
               for i in range(sp.LANDING_WINDOW[1] + 1)):
            return lambda x, z: self.platforms.get((x, z))
        return self


def _end_col(st: dict, which: int) -> tuple:
    p = st['start'] if which == 0 else st['end']
    return (math.floor(p[0]), math.floor(p[1]))


def _meets(a: tuple, b: tuple) -> bool:
    return max(abs(a[0] - b[0]), abs(a[1] - b[1])) <= 1


def _on_line(col: tuple, points) -> bool:
    """Whether a column is on or beside a way's centre line, any segment, not only its two ends."""
    for a, b in zip(points, points[1:]):
        dx, dz = b[0] - a[0], b[1] - a[1]
        span = dx * dx + dz * dz
        t = 0.0 if not span else max(0.0, min(1.0, ((col[0] - a[0]) * dx + (col[1] - a[1]) * dz) / span))
        if math.hypot(col[0] - (a[0] + t * dx), col[1] - (a[1] + t * dz)) <= 1.5:
            return True
    return False


def _tread_rise_wins(st: dict, params: dict, from_deck: set, from_platform: set, notes: list, extra: dict) -> None:
    """A stair whose tread count contradicts the levels it is anchored to drops its deck anchor.

    A deck level is an estimate, so a counted rise (``step_count``) is better evidence than the
    difference between it and the platform (or a second deck). The deck end is left free (between two
    decks, the high one), the flight keeps the rise it was mapped with, and the deck it joins is
    raised to meet it.
    """
    tags = st.get('tags') or {}
    if from_deck | from_platform != {'start_level', 'end_level'} or not from_deck \
            or tags.get('highway') != 'steps' or not tags.get('step_count'):
        return
    try:
        treads = int(str(tags['step_count']).strip())
        per_metre = sp.resolve_params(sp.FOOTBRIDGE, 'path', {**extra, **params})['steps_per_metre']
        rise = max(1, round(treads / per_metre))
    except (ValueError, KeyError, TypeError):
        return  # the planner reports a bad step_count or parameter with its own message
    apart = abs(params['start_level'] - params['end_level'])
    if abs(rise - apart) <= 1:
        return
    if len(from_deck) == 1:
        high = next(iter(from_deck))
    else:
        incline = str(tags.get('incline') or '').strip().lower()
        low = 'start_level' if incline == 'up' else 'end_level' if incline == 'down' else (
            'start_level' if params['start_level'] <= params['end_level'] else 'end_level')
        high = 'end_level' if low == 'start_level' else 'start_level'
    del params[high]
    notes.append(f"{st['id']} step_count {tags['step_count']} is about {rise} blocks but the decks it joins are "
                 f'{apart} apart: its {high.split("_")[0]} end is left free to meet the rise')


def anchor_members(members, surface: _Surface, deck_tops: dict, overrides=None) -> tuple:
    """Members with stair and ramp ends anchored at platform and deck levels; returns ``(rows, notes)``.

    A free end takes, in this order: the top of a level deck it meets (at either end of the deck or
    anywhere along it); no pin at all where it meets another stair or ramp (a junction is a landing
    whose level the joined members fit between them, never the platform polygon it stands inside);
    else the platform top under it. A counted stair whose rise contradicts its anchors then drops its
    deck anchor (:func:`_tread_rise_wins`). ``overrides`` are the structure params of the station.
    """
    rows, notes = [], []
    extra = overrides or {}
    levels = {m['structure']['id']: m for m in members if not is_sloped(m['structure'], m.get('recipe'))}
    sloped = {m['structure']['id']: m for m in members if is_sloped(m['structure'], m.get('recipe'))}
    for raw in members:
        m = copy.deepcopy(raw)
        st = m['structure']
        params = m.setdefault('params', {})
        if is_sloped(st, m.get('recipe')):
            from_deck, from_platform = set(), set()
            for which, key in ((0, 'start_level'), (1, 'end_level')):
                if params.get(key) is not None:
                    continue
                col = _end_col(st, which)
                # a deck end may stand over a platform: the deck it joins decides that end first
                for other_id, other in sorted(levels.items()):
                    ost = other['structure']
                    if other_id in deck_tops and (any(_meets(col, _end_col(ost, e)) for e in (0, 1))
                                                  or _on_line(col, ost['points'])):
                        params[key] = deck_tops[other_id]
                        from_deck.add(key)
                        notes.append(f"{st['id']} {key.split('_')[0]} end meets {other_id} at deck level "
                                     f'{params[key]}')
                        break
                else:
                    joined = sorted(i for i, o in sloped.items() if i != st['id']
                                    and any(_meets(col, _end_col(o['structure'], e)) for e in (0, 1)))
                    if joined:
                        notes.append(f"{st['id']} {key.split('_')[0]} end is a junction with {', '.join(joined)}: "
                                     'its level is fitted, not taken from a platform')
                    elif col in surface.platforms:
                        params[key] = surface(*col)
                        from_platform.add(key)
                        notes.append(f"{st['id']} {key.split('_')[0]} end lands on a platform at level "
                                     f'{params[key]}')
            _tread_rise_wins(st, params, from_deck, from_platform, notes, extra)
            if not params:
                del m['params']
        rows.append(m)
    return rows, notes


ANCHOR_ROUNDS = 4


def plan_bridge(members, surface: _Surface, params=None) -> tuple:
    """Plan the complex over the station surface; returns ``(plan_structures doc, anchored members, notes)``.

    Stair and ramp ends meeting a level deck are anchored at that deck's top. The first pass plans
    the level decks alone; a joined flight can then raise a deck, so the anchors are re-taken from the
    planned deck tops and the complex planned again until no deck moves (at most ``ANCHOR_ROUNDS``).
    """
    level = [m for m in members if not is_sloped(m['structure'], m.get('recipe'))]
    tops = {}
    if level and len(level) < len(members):
        # This pass establishes deck heights before the flights close their ends. Keep all
        # surface heights, but defer platform landing targets until the combined pass knows joins.
        first = sp.plan_structures(level, lambda x, z: surface(x, z), params=params)
        tops = {m['id']: m['level']['top'] for c in first['complexes'] for m in c['members']
                if m['status'] == 'planned'}
    anchored, notes = anchor_members(members, surface, tops, params)
    doc = sp.plan_structures(anchored, surface, params=params)
    for _ in range(ANCHOR_ROUNDS - 1):
        final = {m['id']: m['level']['top'] for c in doc['complexes'] for m in c['members']
                 if m['status'] == 'planned' and m['id'] in tops}
        if not final or final == {k: tops[k] for k in final}:
            break
        tops = {**tops, **final}
        anchored, notes = anchor_members(members, surface, tops, params)
        doc = sp.plan_structures(anchored, surface, params=params)
    return doc, anchored, notes


def rails_under(track_plans, lines, members: dict, rails: dict) -> tuple:
    """Rails under every planned deck over the tracks; returns ``(rows, failures)``.

    The track columns come from the plan's paths (their positions follow the way geometry, not the
    terrain); the rails are the planned ones, or the landed railway's when the station builds.

    @param members: ``{span way id: member id}`` for the decks the station plans or recorded
    @param rails: ``{(x, z): rail Y}``
    """
    rows, failures = [], []
    for line in lines:
        paths = {tuple(q) for p in track_plans if p['line_id'] == line.id for t in p['tracks'] for q in t['path']}
        for span in line.overhead:
            member = members.get(span.osm_id)
            if member is None:
                continue
            under = sorted(paths & set(span.deck))
            missing = [q for q in under if q not in rails]
            rows.append({'member': member, 'osm_id': span.osm_id, 'line_id': line.id,
                         'columns': len(under), 'rails': [[x, rails[(x, z)], z] for x, z in under if (x, z) in rails]})
            if missing:
                gaps = [g for p in track_plans for g in p['gaps'] if g.get('source') == span.osm_id]
                why = gaps[0]['reason'] if gaps and gaps[0].get('reason') else 'no rail there'
                failures.append({'stage': 'tracks', 'member': member, 'location': list(missing[0]),
                                 'conflict': f'{len(missing)} track columns under the span have no rail: {why}'})
    return rows, failures


# ---------------------------------------------------------------- station


def plan_station(station, ground, *, params=None, skip=(), decks=None, landed=None, landed_columns=(),
                 apart_levels=None, built_surface=None) -> dict:
    """Plan a station as one combined feature.

    @param station: a candidate or saved spec: ``cell``, ``tracks``, ``platforms``, ``buildings``,
        ``structures`` (structure member rows), optional ``params`` (station params) and
        ``structure_params`` (structure params for every bridge member)
    @param ground: lidar mosaic (``x0``, ``z0``, ``terrain``, ``h``, optional ``have`` and ``kind``)
    @param params: station param overrides on top of the station's own
    @param skip: stage names left out. With ``bridge`` skipped (split out to a structure feature) the
        bridge is still planned over the same surface, so the platforms leave every position it owns,
        but it is not part of this plan's order or blocks
    @param decks: ``{way id: {'top', 'underside'}}`` recorded for a bridge built apart; the tracks are
        planned against them and the rails under them still checked
    @param landed: ``{(x, z): rail Y}`` of the landed railway features. When given, the platforms, the
        bridge surface, the clash check and the rails under the spans use these rails, not a re-plan
        (the re-plan then only says which columns are track); a missing rail under a span is then a
        readiness failure (``ready`` false)
    @param landed_columns: ``(x, z)`` columns the landed railway features wrote (bed, slopes, clears);
        platforms leave them to the railway
    @param built_surface: journal-owned top-solid reader; overrides planned bridge ground and
        supplies platform fill ground, with provenance recorded in ``built_surface``
    @param apart_levels: :func:`member_levels` recorded when the bridge was split out; a re-plan that
        differs (a deck top, or the level at either end, such as a stair foot on a platform) is a failure
    @returns: ``{'schema', 'order', 'owners', 'tracks', 'platforms', 'buildings', 'bridge', 'joins',
        'planned_decks', 'bridge_surface', 'inferences', 'failures'}``
    """
    p = resolve_params({**(station.get('params') or {}), **(params or {})})
    terrain = built_surface if built_surface is not None else sp.Terrain(ground)
    structures = [copy.deepcopy(m) for m in station.get('structures', ())]
    split = 'bridge' in skip
    lines = lines_for(station.get('tracks', ()), structures)
    spans = {span.osm_id for ln in lines for span in ln.overhead}
    out = {'schema': SCHEMA, 'order': [s for s in ORDER if s not in skip],
           'owners': {s: OWNERS[s] for s in ORDER if s not in skip},
           'tracks': {'plans': [], 'line_ids': [ln.id for ln in lines], 'rails_under_span': [], 'rounds': 0,
                      'source': 'plan' if landed is None else 'landed'},
           'platforms': [], 'buildings': [], 'bridge': None, 'joins': [], 'planned_decks': {},
           'bridge_surface': [], 'inferences': [], 'failures': []}
    if not lines:
        out['failures'].append({'stage': 'tracks', 'member': 'tracks',
                                'conflict': 'no through railway line among the station tracks'})
        return out
    building_cols = set().union(*[area_columns(b['points'], 0.5) for b in station.get('buildings', ())] or [set()])
    fixed = {} if not split else {k: deck_record(v['top'], v['underside'], 'recorded in the station spec; '
                                                 'the bridge is built apart') for k, v in (decks or {}).items()
                                  if k in spans}
    if split:
        crossing = {m['structure']['osm_id'] for m in structures} & spans
        for key in sorted(crossing - set(fixed)):
            out['failures'].append({'stage': 'tracks', 'member': 'structure-' + key,
                                    'conflict': f'the bridge is built apart but no deck level is recorded for '
                                                f'way {key}: the rails under it cannot be planned'})
        if out['failures']:
            return out
    decks = dict(fixed)
    seen = None
    bridge = None
    anchored: list = []
    notes: list = []
    for rnd in range(1, ROUNDS + 1):
        tracks = plan_tracks(lines, ground, station['cell'], decks)
        out['tracks']['rounds'] = rnd
        if tracks['failures']:
            out['tracks']['plans'] = tracks['plans']
            out['failures'].extend(tracks['failures'])
            return out
        plans = tracks['plans']
        if landed is None:
            form = formation(plans)
            track_cols = footprint(plans, form)
        else:
            form = {k: y - 1 for k, y in landed.items()}
            # Formation levels along the rails still set platform height. Every other railway
            # column gets its actual journal top, including slopes and cutting floors.
            track_cols = ({col: built_surface.columns[col][0] for col in landed_columns
                           if col in built_surface.columns} if built_surface is not None
                          else footprint([], form))
        rows, fails = plan_platforms(station.get('platforms', ()), form,
                                     set(track_cols) | set(landed_columns),
                                     building_cols, terrain, p)
        platform_levels = {r['id']: {(x, z): y for x, z, y in r['columns']} for r in rows}
        surface = _Surface(terrain, track_cols, {c: y for cols in platform_levels.values()
                                                 for c, y in cols.items()})
        if not structures:
            break
        bridge, anchored, notes = plan_bridge(structures, surface, station.get('structure_params'))
        if split or landed is not None:
            break  # the decks or the rails are fixed: nothing to settle
        new = planned_decks(bridge, spans)
        under = {q: form[q] for ln in lines for span in ln.overhead for q in span.deck if q in form}
        settled = new.keys() == decks.keys() and all(
            (new[k].height.top, new[k].height.underside) == (decks[k].height.top, decks[k].height.underside)
            for k in new)
        if settled and under == seen:
            break
        decks, seen = new, under
    else:
        out['failures'].append({'stage': 'tracks', 'member': 'tracks',
                                'conflict': f'the formation under the span and the deck over it did not settle '
                                            f'in {ROUNDS} rounds'})
    out['tracks']['plans'] = plans
    final = fixed if split else (planned_decks(bridge, spans) if bridge is not None else {})
    out['planned_decks'] = {k: {'top': v.height.top, 'underside': v.height.underside, 'reason': v.height.reason}
                            for k, v in sorted(final.items())}
    out['inferences'].extend(notes)
    out['failures'].extend(fails)
    brows, bfails = plan_buildings(station.get('buildings', ()), platform_levels, terrain)
    out['buildings'] = brows
    out['failures'].extend(bfails)
    out['joins'].extend(b['join'] for b in brows)
    rails = dict(landed) if landed is not None else {(r[0], r[2]): r[1] for q in plans for r in q['rails']}
    if bridge is not None and not split:
        by_way = {m['osm_id']: m['id'] for c in bridge['complexes'] for m in c['members'] if m['status'] == 'planned'}
    else:
        by_way = {k: 'structure-' + k for k in fixed}
    rows_under, ufails = rails_under(plans, lines, by_way, rails)
    out['tracks']['rails_under_span'] = rows_under
    out['failures'].extend(dict(f, ready=False) if landed is not None else f for f in ufails)
    if bridge is not None:
        out['inferences'].extend(f"{i['member']}: {i['text']}" for c in bridge['complexes']
                                 for i in c['inferences'] if i['text'].startswith('landing at'))
        out['inferences'].extend(f"{f['member']}: {f['what']}: {f['reason']}" for c in bridge['complexes']
                                 for f in c['fallbacks'] if f['what'] == 'footbridge shifted')
        out['failures'].extend(dict(f, stage='bridge') for f in bridge['failures'])
        out['failures'].extend(_clashes(rails, bridge))
        out['joins'].extend(_bridge_joins(bridge, anchored, surface, platform_levels))
        out['bridge_surface'] = _bridge_surface(structures, station.get('structure_params'), surface)
        if split:
            _reserve(rows, bridge)
            levels = member_levels(bridge)
            if apart_levels is not None and levels != apart_levels:
                out['failures'].append({'stage': 'bridge', 'member': 'bridge',
                                        'conflict': f'the bridge re-plans at {levels} but was split out at '
                                                    f'{apart_levels}: split it out again'})
        else:
            out['bridge'] = bridge
            out['anchored'] = anchored
    out['platforms'] = rows
    out['built_surface'] = built_surface.provenance() if built_surface is not None else []
    return out


def member_levels(bridge) -> dict:
    """``{member id: [deck top, level at each end]}``: what a split-out bridge is cut at and must keep."""
    return {m['id']: [m['level'].get('top')] + [j['level'] for j in m['joins']]
            for c in bridge['complexes'] for m in c['members']}


def _positions(bridge) -> set:
    """Every position a bridge plan writes: blocks, clear air and the air it keeps over a crossed route."""
    out = {tuple(q) for c in bridge['complexes'] for q in c['clear']}
    for c in bridge['complexes']:
        for m in c['members']:
            out.update((x, y, z) for x, y, z, _b in m['blocks'])
            out.update(tuple(q) for q in m['clear_under'])
    return out


def _reserve(rows, bridge) -> None:
    """Leave a split-out bridge's positions to it: the platforms write none of them."""
    taken = _positions(bridge)
    for r in rows:
        r['blocks'] = [b for b in r['blocks'] if tuple(b[:3]) not in taken]
        r['clear'] = [q for q in r['clear'] if tuple(q) not in taken]


def _bridge_surface(structures, structure_params, surface: '_Surface') -> list:
    """``[[x, z, y], ...]``: the station surface (platform tops, formation) around the bridge.

    A bridge split out to a structure spec plans over these levels instead of lidar terrain, so it
    builds exactly the blocks the station planned for it.
    """
    import structure_feature
    x0, z0, x1, z1 = structure_feature.ground_box({'members': structures, 'params': structure_params or {}})
    levels = {**surface.track, **surface.platforms}
    return [[x, z, y] for (x, z), y in sorted(levels.items()) if x0 <= x <= x1 and z0 <= z <= z1
            and (x, z) not in getattr(surface.terrain, 'columns', {})]


def _clashes(rails: dict, bridge) -> list:
    """A bridge block or cleared air on a rail or on the formation under it is a failure.

    @param rails: ``{(x, z): rail Y}``
    """
    taken = {}
    for (x, z), y in rails.items():
        taken[(x, y, z)] = 'rail'
        taken[(x, y - 1, z)] = 'formation'
    out = []
    for c in bridge['complexes']:
        for m in c['members']:
            hits = sorted((x, y, z) for x, y, z, _b in m['blocks'] if (x, y, z) in taken)
            if hits:
                out.append({'stage': 'bridge', 'member': m['id'], 'location': list(hits[0]),
                            'conflict': f'{len(hits)} bridge blocks would replace a {taken[hits[0]]} '
                                        'the railway feature owns'})
        cleared = sorted(tuple(q) for q in c['clear'] if tuple(q) in taken)
        if cleared:
            out.append({'stage': 'bridge', 'member': c['id'], 'location': list(cleared[0]),
                        'conflict': f'{len(cleared)} bridge clearances would cut a {taken[cleared[0]]} '
                                    'the railway feature owns'})
    return out


def _bridge_joins(bridge, anchored, surface: _Surface, platform_levels: dict) -> list:
    """Where bridge members land on platforms, at what level."""
    owner = {col: pid for pid, cols in platform_levels.items() for col in cols}
    by_id = {m['structure']['id']: m['structure'] for m in anchored}
    out = []
    for c in bridge['complexes']:
        for m in c['members']:
            if m['status'] != 'planned':
                continue
            for which, j in enumerate(m['joins']):
                if j.get('joined'):
                    continue  # this end meets another member, not the platform under it
                landing = tuple(j.get('meets') or j['at'])
                # a shifted member has left its mapped end: only the planned end says where it is
                end = tuple(j['at']) if m.get('shift') else _end_col(by_id[m['id']], which)
                col = landing if landing in owner else end
                if col not in owner:
                    continue
                level = j.get('landing', {}).get('surface', j['level'])
                out.append({'member': m['id'], 'kind': 'landing', 'end': ('start', 'end')[which],
                            'level': level, 'meets': owner[col], 'platform_level': surface.platforms[col],
                            'at': list(col), **({'landing': j['landing']} if 'landing' in j else {})})
    return out
