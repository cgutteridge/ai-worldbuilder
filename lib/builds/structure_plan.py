"""Structure recipe planner: bridges, footbridges, viaducts, culverts and tunnels (#597).

Draft follow-up B of ``docs/plans/bridges-and-tunnels.md``. A pure, deterministic
planner. It reads structure evidence records (:mod:`structure_evidence`, one or
several members of a structure complex), recipe parameters, terrain and, for a
rail-carrying structure, the line's recorded join ends, and returns a JSON-able
plan. It places no blocks, reads no world, writes no journal and makes no design
choice from real evidence; parameters (or the defaults below) set the style.

**Structure complexes (ADR 009 amendment).** Members are read separately: each has
its own deck height, recipe and fallback report. The plan then groups members
into complexes and sets only what is shared: matching deck levels at an end-to-end
route join, one clearance envelope and no duplicate supports where members touch.
Members join when their built volumes touch or overlap, or when two structures
carrying the same kind of route meet end to end. Plan-view overlap on different
layers does not join. A route or water passing under a member is not a member:
only its clearance is protected (``clear_under``). A lone structure is a complex
of one member. A member marked ``split_out`` keeps every one of its own blocks so
it can be built alone; its end records carry the join level and direction.

**Recipes.** ``beam_bridge`` (road, path, waterway or rail deck), ``footbridge``
(stair approaches, piers), ``viaduct`` (closely spaced piers), ``tunnel`` (lined
bore with portals) and ``culvert`` (small tunnel, water-filled for a waterway).
The recipe follows the evidence form unless the member names one. A beam bridge
whose span or approach exceeds its limits retries as a viaduct, with a reported reason.

**Levels.** Deck height comes from the evidence record: ``measured`` and
``inferred`` heights are used (inferred ones are labelled), ``unknown`` heights
are set from the ground at the abutments and the clearance needed over each
crossed route. A deck is raised, never lowered, when the underside leaves less
than ``under_clearance`` air over a crossed route, and the raise is reported. A
rail-carrying structure takes its level from the recorded join ends instead
(a line plans its level continuously through the gap), and refuses without them.

**Fallbacks and failures.** Every simplification is listed in ``fallbacks`` with a
reason and every inferred value in ``inferences``. A member that cannot be made
usable (no terrain at an end, a deck buried under ground, an approach longer than
``approach_max``, a tunnel that cannot reach its cover, rail joins that disagree)
is reported in ``failures`` with the location and conflict, has no blocks, and
does not stop independent members from planning.

All coordinates are Minecraft x, y, z. A block entry is ``[x, y, z, block]``. A join ``direction`` is a
facing word (``east``), the direction of travel from outside into the structure, as railway join
records write it.
"""
from __future__ import annotations

import math
from dataclasses import is_dataclass

import block_reference
import cellmath
import railway_plan
import structure_evidence as se

SCHEMA = 1

DIRS = {'N': (0, -1), 'S': (0, 1), 'W': (-1, 0), 'E': (1, 0)}
FACING = {'N': 'north', 'S': 'south', 'W': 'west', 'E': 'east'}
OPPOSITE = {'N': 'S', 'S': 'N', 'W': 'E', 'E': 'W'}

BEAM_BRIDGE, FOOTBRIDGE, VIADUCT, TUNNEL, CULVERT = (
    'beam_bridge', 'footbridge', 'viaduct', 'tunnel', 'culvert')
RECIPES = (BEAM_BRIDGE, FOOTBRIDGE, VIADUCT, TUNNEL, CULVERT)
FORM_RECIPE = {
    'road_bridge': BEAM_BRIDGE, 'footbridge': FOOTBRIDGE, 'rail_bridge': BEAM_BRIDGE,
    'waterway_bridge': BEAM_BRIDGE, 'road_tunnel': TUNNEL, 'footway_tunnel': TUNNEL,
    'rail_tunnel': TUNNEL, 'waterway_tunnel': TUNNEL, 'culvert': CULVERT,
}

# A deck is thickened past ``max_span``; a beam retries as a viaduct past this multiple.
SPAN_LIMIT = 2
CORRIDOR_RADIUS = {'road': 3, 'rail': 3, 'water': 2, 'path': 2}
# Air blocks that must stay free between a crossed route's top surface and a deck underside.
UNDER_CLEARANCE = {'road': 5, 'path': 3, 'rail': railway_plan.RAIL_CLEARANCE, 'water': 3}

_CARRIER = {
    'road': {'half_width': 2, 'headroom': 5, 'deck_block': 'minecraft:stone'},
    'path': {'half_width': 1, 'headroom': 3, 'deck_block': 'minecraft:stone_bricks'},
    'rail': {'half_width': 1, 'headroom': 4, 'deck_block': 'minecraft:stone'},
    'water': {'half_width': 1, 'headroom': 2, 'deck_block': 'minecraft:stone_bricks'},
}
_BLOCKS = {
    'pier_block': 'minecraft:stone_bricks', 'fill_block': 'minecraft:stone',
    'parapet_block': 'minecraft:stone_brick_wall', 'step_block': 'minecraft:stone_brick_stairs',
    'lining_block': 'minecraft:stone_bricks', 'water_block': 'minecraft:water',
    'torch_block': 'minecraft:redstone_torch', 'support_block': 'minecraft:stone',
}
_GENERAL = {
    'deck_thickness': 1, 'fill_max': 2, 'pier_spacing': None, 'max_span': 24,
    'approach': 'ramp', 'approach_max': 64, 'ramp_run': 6, 'parapet': True,
    'cover_min': 2, 'portal_len': 3, 'run_per_rise': 4, 'inner_half_width': None,
    'accept_step': 0, 'corridor_radius': None, 'under_clearance': None,
}
_RECIPE = {
    BEAM_BRIDGE: {},
    FOOTBRIDGE: {'pier_spacing': 8, 'approach': 'stairs', 'approach_max': 48},
    VIADUCT: {'pier_spacing': 6, 'approach_max': 256},
    TUNNEL: {},
    CULVERT: {'inner_half_width': 0, 'headroom': 2, 'cover_min': 1, 'portal_len': 1,
              'run_per_rise': 2},
}
KNOWN_PARAMS = frozenset({'half_width', 'headroom', 'deck_block'}) | set(_BLOCKS) | set(_GENERAL)


class Terrain:
    """Ground height lookup over a callable, a ``{(x, z): y}`` mapping or a lidar mosaic."""

    def __init__(self, source):
        self._source = source

    def __call__(self, x: int, z: int):
        """Terrain block Y at a column, or None when it is not known."""
        s = self._source
        if callable(s):
            return s(x, z)
        if 'terrain' in s and hasattr(s['terrain'], 'shape'):
            i, j = x - s['x0'], z - s['z0']
            arr = s['terrain']
            if not (0 <= i < arr.shape[0] and 0 <= j < arr.shape[1]):
                return None
            have = s.get('have')
            if have is not None and not have[i, j]:
                return None
            return int(arr[i, j])
        value = s.get((x, z))
        return None if value is None else int(value)


def resolve_params(recipe: str, carrier: str, overrides=None) -> dict:
    """Recipe parameters: defaults for the carrier and recipe, then ``overrides``.

    @param recipe: one of :data:`RECIPES`
    @param carrier: ``road``, ``path``, ``rail`` or ``water``
    @param overrides: parameter names to replace
    @returns: the complete parameter dict
    @raises ValueError: for an unknown parameter name, recipe or block id
    """
    if recipe not in RECIPES:
        raise ValueError(f'unknown recipe {recipe!r}')
    p = {**_BLOCKS, **_GENERAL, **_CARRIER[carrier]}
    p.update(_RECIPE[recipe])
    if carrier == 'rail':
        p['approach'] = 'none'
        p['parapet'] = False
        p['deck_thickness'] = 3
    unknown = set(overrides or ()) - KNOWN_PARAMS
    if unknown:
        raise ValueError(f'unknown structure parameter(s): {sorted(unknown)}')
    p.update(overrides or {})
    if p['inner_half_width'] is None:
        p['inner_half_width'] = p['half_width']
    for key in sorted(k for k in p if k.endswith('_block')):
        if not block_reference.known_block(p[key]):
            raise ValueError(f'{key}: unknown block id {p[key]!r}')
    if p['approach'] not in ('stairs', 'ramp', 'none'):
        raise ValueError(f"approach must be stairs, ramp or none, not {p['approach']!r}")
    return p


# ---------------------------------------------------------------- geometry


def _floor(v: float) -> int:
    return int(math.floor(v + 0.5))


def _line(a, b) -> list:
    """Integer columns from ``a`` to ``b`` inclusive (Bresenham)."""
    (x0, z0), (x1, z1) = a, b
    dx, dz = abs(x1 - x0), abs(z1 - z0)
    sx, sz = (1 if x1 > x0 else -1), (1 if z1 > z0 else -1)
    err, out = dx - dz, []
    while True:
        out.append((x0, z0))
        if (x0, z0) == (x1, z1):
            return out
        e2 = 2 * err
        if e2 > -dz:
            err -= dz
            x0 += sx
        if e2 < dx:
            err += dx
            z0 += sz


def _centre(points) -> list:
    pts = [(_floor(x), _floor(z)) for x, z in points]
    cols = [pts[0]] if pts else []
    for a, b in zip(pts, pts[1:]):
        cols.extend(_line(a, b)[1:])
    return cols


def _sections(cols, half_width) -> list:
    """Per centre column, the columns across the deck from one edge to the other."""
    out, n = [], len(cols)
    for i, (x, z) in enumerate(cols):
        a, b = cols[max(i - 2, 0)], cols[min(i + 2, n - 1)]
        dx, dz = b[0] - a[0], b[1] - a[1]
        length = math.hypot(dx, dz) or 1.0
        nx, nz = -dz / length, dx / length
        row = []
        for k in range(-half_width, half_width + 1):
            c = (_floor(x + nx * k), _floor(z + nz * k))
            if c not in row:
                row.append(c)
        out.append(row)
    return out


def _dilate(col, half_width) -> list:
    x, z = col
    return [(x + i, z + j) for i in range(-half_width, half_width + 1)
            for j in range(-half_width, half_width + 1)]


def _axis(dx, dz) -> str:
    if abs(dx) >= abs(dz):
        return 'E' if dx >= 0 else 'W'
    return 'S' if dz >= 0 else 'N'


def _across(letter, k) -> tuple:
    dx, dz = DIRS[letter]
    return (-dz * k, dx * k)


def _id_key(osm_id: str) -> tuple:
    return se._id_key(osm_id)


# ---------------------------------------------------------------- one member


class _Draft:
    """A member's plan under construction."""

    def __init__(self, st: dict, recipe: str, params: dict):
        self.st, self.recipe, self.p = st, recipe, params
        self.blocks: dict = {}
        self.clear: set = set()
        self.under: set = set()
        self.fallbacks: list = []
        self.inferences: list = []
        self.failures: list = []
        self.joins: list = []
        self.approach_exhausted = False
        self.level: dict = {}

    @property
    def failed(self) -> bool:
        return bool(self.failures)

    def fail(self, location, conflict: str) -> None:
        self.failures.append({'member': self.st['id'], 'location': list(location) if location else None,
                              'conflict': conflict})

    def fallback(self, what: str, reason: str) -> None:
        self.fallbacks.append({'what': what, 'reason': reason})

    def put(self, x, y, z, block: str, *, override=True) -> None:
        if override or (x, y, z) not in self.blocks:
            self.blocks[(x, y, z)] = block


def _pairs(rail_ends) -> list:
    """Group recorded end records into tracks of exactly two ends."""
    tracks: dict = {}
    for end in rail_ends or ():
        tracks.setdefault(end['track_index'], []).append(end)
    return [tracks[k] for k in sorted(tracks)]


def _rail_level(d: _Draft, rail_ends) -> tuple:
    """Pinned formation level and per-track paths from the recorded line ends, or a failure.

    A recorded end ``level`` is the rail Y (the line records ``formation + 1``, as the crossing
    builder reads it back), so the block under the rail is one lower.
    """
    tracks = _pairs(rail_ends)
    if not tracks:
        d.fail(None, 'not ready: no recorded rail join ends for a rail-carrying structure')
        return None, []
    levels, paths = set(), []
    for pair in tracks:
        if len(pair) != 2:
            d.fail(pair[0]['at'], f"track {pair[0]['track_index']} needs exactly two recorded ends,"
                                  f" has {len(pair)}")
            return None, []
        levels |= {e['level'] for e in pair}
        paths.append(_line(tuple(pair[0]['at']), tuple(pair[1]['at'])))
    if len(levels) > 1:
        d.fail(tracks[0][0]['at'], f'rail join levels disagree: {sorted(levels)}')
        return None, []
    if any(len(p) < 3 for p in paths):
        d.fail(tracks[0][0]['at'], 'rail join ends leave no gap to bridge')
        return None, []
    return levels.pop() - 1, paths


def _crossed_level(c: dict, terrain, levels: dict, d: _Draft):
    """Top surface level of a crossed route, or None when it is not known."""
    if c.get('structure_id') in levels:
        return levels[c['structure_id']]
    at = (_floor(c['at'][0]), _floor(c['at'][1]))
    y = terrain(*at)
    if y is None:
        d.inferences.append(f"no terrain at crossing {c['carrier']} way {c['osm_id']} {list(at)}: "
                            'clearance there not checked')
    return y


def _clearance(p: dict, crossed: dict) -> int:
    """Air blocks required between a crossed route's surface and the deck underside."""
    if p['under_clearance'] is not None:
        return p['under_clearance']
    return UNDER_CLEARANCE.get(crossed['carrier'], 3)


def _plan_bridge(d: _Draft, terrain, rail_ends, levels: dict, floor, thickness: int,
                 closed=(), ceiling=None) -> int:
    """Plan one bridge member at ``thickness``; returns the longest unsupported run (columns)."""
    st, p = d.st, d.p
    hw, headroom = p['half_width'], p['headroom']
    rail = st['carrier'] == 'rail'
    pinned = None
    if rail:
        pinned, paths = _rail_level(d, rail_ends)
        if d.failed:
            return 0
        spine = paths[0][1:-1]
        deck = sorted({c for path in paths for col in path[1:-1] for c in _dilate(col, hw)})
        sections = [_dilate(col, hw) for col in spine]
    else:
        spine = _centre(st['points'])
        if len(spine) < 2:
            d.fail(st['start'], 'centre line has fewer than two columns')
            return 0
        sections = _sections(spine, hw)
        deck = sorted({c for row in sections for c in row})
    n = len(spine)
    end_cols = (spine[0], spine[-1])
    t_ends = [terrain(*c) for c in end_cols]
    if any(t is None for t in t_ends) and not rail:
        c = end_cols[t_ends.index(None)]
        d.fail(c, f'no terrain at the bridge end {list(c)}')
        return 0
    corridors = []
    need = None
    for c in st['crosses']:
        level = _crossed_level(c, terrain, levels, d)
        if level is None:
            continue
        r = p['corridor_radius'] or CORRIDOR_RADIUS.get(c['carrier'], 3)
        at = (c['at'][0], c['at'][1])
        corridors.append((c, level, {col for col in deck
                                     if (col[0] - at[0]) ** 2 + (col[1] - at[1]) ** 2 <= r * r}))
        clr = _clearance(p, c)
        want = level + clr + thickness
        need = want if need is None else max(need, want)
    # -- deck level
    h = st['height']
    ev = h['top'] if h['status'] in (se.MEASURED, se.INFERRED) else None
    if rail:
        top = pinned
        source = 'rail join'
        if ev is not None and abs(ev - pinned) > 1:
            d.inferences.append(f'lidar deck {ev} differs from the recorded rail join formation {pinned}; '
                                'the join level is used')
    else:
        ends_level = max(t for t in t_ends)
        if ev is not None:
            top, source = ev, h['status']
            if h['status'] == se.INFERRED:
                d.inferences.append(f"deck height {ev} is inferred ({h['reason']})")
        else:
            top, source = ends_level, 'ground at the ends'
            d.inferences.append(f"deck height unknown ({h['reason']}); set from the abutment ground "
                                f'({ends_level})' + (' and crossing clearance' if need else ''))
        if need is not None and top < need:
            if source in (se.MEASURED, se.INFERRED):
                d.fallback('deck raised', f'{source} deck {top} leaves less than the required clearance '
                                          f'over a crossed route; raised to {need}')
            elif source == 'ground at the ends':
                source = 'crossing clearance'
            top = need
        if floor is not None and top < floor:
            d.fallback('deck raised', f'raised from {top} to {floor} to match the joined structure')
            top = floor
        if ceiling is not None and top > ceiling:
            d.fail(st['start'], f'deck needs level {top} but the recorded join level is {ceiling}: '
                                'it cannot be lowered to meet the structure built beside it')
            return 0
    if rail and need is not None and need > top:
        short = [(c, level) for c, level, _ in corridors if level + _clearance(p, c) + thickness > top]
        c = short[0][0]
        d.fail(c['at'], f"rail join level {top + 1} leaves less than {_clearance(p, c)} air over "
                        f"{c['carrier']} way {c['osm_id']}; needs {need + 1}")
        return 0
    underside = top - thickness + 1
    d.level = {'top': top, 'underside': underside, 'source': source, 'status': h['status']}
    if rail:
        d.level['rail'] = top + 1
    corridor_cols = set().union(*[cols for _, _, cols in corridors]) if corridors else set()
    for c, level, cols in corridors:
        for col in cols:
            for y in range(level + 1, underside):
                d.under.add((col[0], y, col[1]))
    # -- deck, parapets, fill and piers
    deck_set = set(deck)
    parapet = set()
    if p['parapet']:
        for row in sections:
            for col in {row[0], row[-1]}:
                parapet.add(col)
    for x, z in deck:
        for y in range(underside, top + 1):
            d.put(x, y, z, p['deck_block'])
        for y in range(top + 1, top + headroom + 1):
            d.clear.add((x, y, z))
    for x, z in sorted(parapet):
        d.put(x, top + 1, z, p['parapet_block'])
        d.clear.discard((x, top + 1, z))
    supported = [False] * n
    unknown_ground = 0
    for i, row in enumerate(sections):
        for col in row:
            if col in corridor_cols:
                continue
            g = terrain(*col)
            if g is None:
                unknown_ground += 1
                continue
            gap = underside - 1 - g
            if g > top + headroom:
                d.fail(col, f'deck is buried under {g - top} blocks of ground at {list(col)}')
                return 0
            for y in range(top + 1, g + 1):
                d.clear.add((col[0], y, col[1]))
            if gap <= 0:
                for y in range(g + 1, top + 1):
                    d.clear.discard((col[0], y, col[1]))
            elif gap <= p['fill_max']:
                for y in range(g + 1, underside):
                    d.put(col[0], y, col[1], p['fill_block'], override=False)
        centre = sections[i][len(sections[i]) // 2]
        g = terrain(*centre)
        if i in (0, n - 1) or (g is not None and underside - 1 - g <= p['fill_max']):
            supported[i] = True
    if unknown_ground:
        d.inferences.append(f'no terrain at {unknown_ground} deck columns: fill and ground checks skipped there')
    spacing = p['pier_spacing']
    if spacing:
        wanted = sorted(set(range(0, n, spacing)) | {n - 1})
        placed = []
        for i in wanted:
            for j in _near(i, n, spacing):
                if not any(c in corridor_cols for c in sections[j]):
                    placed.append(j)
                    break
            else:
                d.fallback('pier omitted', f'no pier position near {list(spine[i])} clear of the crossed route')
        for j in sorted(set(placed)):
            ok = False
            for col in sections[j]:
                g = terrain(*col)
                if g is None or underside - 1 <= g:
                    continue
                for y in range(g + 1, underside):
                    d.put(col[0], y, col[1], p['pier_block'])
                ok = True
            supported[j] = supported[j] or ok
    run = longest = 0
    for s in supported:
        run = 0 if s else run + 1
        longest = max(longest, run)
    # -- approaches and joins
    if rail:
        for pair in _pairs(rail_ends):
            for e in pair:
                d.joins.append({'at': list(e['at']), 'level': e['level'], 'direction': e['direction'],
                                'track_index': e['track_index'], 'source': 'recorded rail end'})
        for path in paths:
            rails, torches, supports = railway_plan.rail_rows(
                path[1:-1], [top] * (len(path) - 2), before=path[0], after=path[-1])
            for x, y, z, _shape, block in rails:
                d.put(x, y, z, block)
                d.clear.discard((x, y, z))
            for x, y, z in torches:
                d.put(x, y, z, p['torch_block'])
            for x, y, z in supports:
                d.put(x, y, z, p['support_block'])
        return longest
    for which, (col, nxt) in enumerate(((spine[0], spine[1]), (spine[-1], spine[-2]))):
        out = _axis(col[0] - nxt[0], col[1] - nxt[1])
        join = {'at': list(col), 'level': top, 'ground_level': t_ends[which],
                'direction': FACING[OPPOSITE[out]], 'approach': 0, 'meets': list(col)}
        if which in closed:
            join['joined'] = True
        elif top > t_ends[which]:
            _approach(d, terrain, col, out, top, join)
        d.joins.append(join)
    return longest


def _near(i, n, spacing):
    yield i
    for off in range(1, spacing):
        for j in (i - off, i + off):
            if 0 <= j < n:
                yield j


def _approach(d: _Draft, terrain, col, out, top, join) -> None:
    """Stairs or ramp from the deck end down to the ground, appended to ``d``."""
    p = d.p
    hw = p['half_width']
    kind = p['approach']
    if kind == 'none':
        step = top - join['ground_level']
        if step > p['accept_step']:
            d.fail(col, f"deck end is {step} blocks above the ground at {list(col)} and the recipe has no "
                        f"approach (accept_step {p['accept_step']})")
        return
    dx, dz = DIRS[out]
    ground = None
    for i in range(1, p['approach_max'] + 1):
        c = (col[0] + dx * i, col[1] + dz * i)
        ground = terrain(*c)
        if ground is None:
            d.fail(c, f'no terrain along the approach at {list(c)}')
            return
        y = top - (i - 1) if kind == 'stairs' else top - (i - 1) // p['ramp_run']
        row = [(c[0] + _across(out, k)[0], c[1] + _across(out, k)[1]) for k in range(-hw, hw + 1)]
        for x, z in row:
            g = terrain(x, z)
            if g is None:
                d.fail((x, z), f'no terrain along the approach at {[x, z]}')
                return
            if kind == 'stairs':
                d.put(x, y, z, f"{p['step_block']}[facing={FACING[OPPOSITE[out]]},half=bottom]")
            else:
                d.put(x, y, z, p['deck_block'])
            for yy in range(g + 1, y):
                d.put(x, yy, z, p['fill_block'], override=False)
            for yy in range(y + 1, y + p['headroom'] + 1):
                d.clear.add((x, yy, z))
            for yy in range(y + 1, g + 1):
                d.clear.add((x, yy, z))
        join['approach'], join['meets'] = i, list(c)
        if y <= ground + (1 if kind == 'stairs' else 0):
            return
    d.approach_exhausted = True
    d.fail(c, f"approach from {list(col)} still {top - ground} blocks above the ground after "
              f"{p['approach_max']} columns")


def _plan_tunnel(d: _Draft, terrain, rail_ends) -> None:
    st, p = d.st, d.p
    cols = _centre(st['points'])
    n = len(cols)
    if n < 2:
        d.fail(st['start'], 'centre line has fewer than two columns')
        return
    rail = st['carrier'] == 'rail'
    iw, head = p['inner_half_width'], p['headroom']
    t = [terrain(*c) for c in cols]
    if rail:
        level, _paths = _rail_level(d, rail_ends)
        if d.failed:
            return
        floors = [level] * n
        source = 'rail join'
    else:
        if t[0] is None or t[-1] is None:
            c = cols[0] if t[0] is None else cols[-1]
            d.fail(c, f'no terrain at the portal {list(c)}')
            return
        source = 'portal ground'
        floors = None
    portal = p['portal_len']
    interior = [i for i in range(n) if portal <= i < n - portal]
    if any(t[i] is None for i in interior):
        i = next(i for i in interior if t[i] is None)
        d.fail(cols[i], f'no terrain over the bore at {list(cols[i])}')
        return
    cover = p['cover_min']
    ceiling = lambda f: f + head + 1  # noqa: E731
    while True:
        if rail:
            f = floors
        else:
            f = _profile(cols, t, interior, p, cover, ceiling)
        bad = [i for i in interior if t[i] - ceiling(f[i]) < cover]
        pinned_ok = rail or (f[0] == t[0] and f[-1] == t[-1])
        if not bad and pinned_ok:
            break
        if cover == 0:
            where = cols[bad[0]] if bad else cols[0]
            d.fail(where, f"bore cannot be given usable cover under the ground at {list(where)} "
                          f"within a slope of 1 in {p['run_per_rise']}"
                   if not rail else f'recorded rail join level leaves no cover at {list(where)}')
            return
        d.fallback('cover reduced', f'cannot reach {cover} blocks of cover; trying {cover - 1}')
        cover -= 1
    d.level = {'floor_start': f[0], 'floor_end': f[-1], 'source': source, 'cover': cover,
               'status': st['height']['status']}
    if rail:
        d.level['rail'] = f[0] + 1
    if not rail:
        d.inferences.append('bore level is inferred from portal ground: lidar cannot see a bore')
    secs = _sections(cols, iw + 1)
    for i, row in enumerate(secs):
        fl, top_y = f[i], ceiling(f[i])
        covered = t[i] is not None and t[i] >= top_y
        inner = row[1:-1] if len(row) > 2 else row
        edges = (row[0], row[-1]) if len(row) > 2 else ()
        for x, z in inner:
            d.put(x, fl, z, p['deck_block'])
            for y in range(fl + 1, fl + head + 1):
                d.clear.add((x, y, z))
            if covered:
                d.put(x, top_y, z, p['lining_block'])
            if st['carrier'] == 'water':
                d.put(x, fl + 1, z, p['water_block'])
                d.clear.discard((x, fl + 1, z))
        for x, z in edges:
            hi = top_y if covered or t[i] is None else min(top_y, t[i])
            for y in range(fl, hi + 1):
                d.put(x, y, z, p['lining_block'])
    if rail:
        for pair in _pairs(rail_ends):
            path = _line(tuple(pair[0]['at']), tuple(pair[1]['at']))
            rails, torches, supports = railway_plan.rail_rows(
                path[1:-1], [level] * (len(path) - 2), before=path[0], after=path[-1])
            for x, y, z, _s, block in rails:
                d.put(x, y, z, block)
                d.clear.discard((x, y, z))
            for x, y, z in torches:
                d.put(x, y, z, p['torch_block'])
            for x, y, z in supports:
                d.put(x, y, z, p['support_block'])
            for e in pair:
                d.joins.append({'at': list(e['at']), 'level': e['level'], 'direction': e['direction'],
                                'track_index': e['track_index'], 'source': 'recorded rail end'})
    else:
        for which, (col, nxt) in enumerate(((cols[0], cols[1]), (cols[-1], cols[-2]))):
            out = _axis(col[0] - nxt[0], col[1] - nxt[1])
            d.joins.append({'at': list(col), 'level': f[0 if which == 0 else -1],
                            'direction': FACING[OPPOSITE[out]], 'ground_level': t[0 if which == 0 else -1],
                            'approach': 0, 'meets': list(col)})


def _profile(cols, t, interior, p, cover, ceiling) -> list:
    """Floor levels: straight between the portals, lowered to reach cover within the slope."""
    n = len(cols)
    f0, f1 = t[0], t[-1]
    head = p['headroom']
    rate = 1.0 / p['run_per_rise']
    f = [f0 + (f1 - f0) * i / (n - 1) for i in range(n)]
    for i in interior:
        f[i] = min(f[i], t[i] - cover - head - 1)
    for i in range(1, n):
        f[i] = min(f[i], f[i - 1] + rate)
    for i in range(n - 2, -1, -1):
        f[i] = min(f[i], f[i + 1] + rate)
    out = [int(math.floor(v + 1e-9)) for v in f]
    return out


def recipe_name(st: dict, recipe=None) -> str:
    """The recipe for an evidence record: ``recipe`` when given, else the form's own.

    @param st: evidence record in ``to_dict`` form
    @param recipe: explicit recipe name or None
    @raises ValueError: when the recipe does not fit the record's kind
    """
    name = recipe or ('viaduct' if st['style'] == 'viaduct' and st['kind'] == 'bridge'
                      else FORM_RECIPE[st['form']])
    if (name in (TUNNEL, CULVERT)) != (st['kind'] == 'tunnel'):
        raise ValueError(f"recipe {name!r} does not fit a {st['kind']} ({st['id']})")
    return name


def plan_member(structure, terrain, *, recipe=None, params=None, rail_ends=None,
                levels=None, floor=None, closed=(), ceiling=None) -> dict:
    """Plan one structure on its own (a complex of one member).

    @param structure: a :class:`structure_evidence.Structure` or its ``to_dict`` form
    @param terrain: callable ``(x, z) -> y``, ``{(x, z): y}`` or a lidar mosaic
    @param recipe: recipe name, or None for the evidence form's recipe
    @param params: parameter overrides (see :func:`resolve_params`)
    @param rail_ends: recorded line end records for a rail-carrying structure
    @param levels: planned deck top of other bridges by structure id (crossed bridges)
    @param floor: lowest acceptable deck top (used to match a joined member)
    @param closed: bridge end indices (0 start, 1 end) that meet a joined member: no approach
    @param ceiling: highest acceptable deck top (an exact recorded join level, with ``floor``)
    @returns: the member plan (see the module docstring); its joins carry no ``cell``, which
        :func:`plan_structures` adds
    """
    st = se.to_dict(structure) if is_dataclass(structure) else structure
    terr = terrain if isinstance(terrain, Terrain) else Terrain(terrain)
    name = recipe_name(st, recipe)
    p = resolve_params(name, st['carrier'], params)
    d = _Draft(st, name, p)
    if st['kind'] == 'tunnel':
        _plan_tunnel(d, terr, rail_ends)
    else:
        thickness = p['deck_thickness']
        longest = _plan_bridge(d, terr, rail_ends, levels or {}, floor, thickness, closed, ceiling)
        long_span = longest > SPAN_LIMIT * p['max_span'] and not d.failed
        if long_span:
            d.fail(st['start'], f"unsupported span of {longest} columns exceeds {SPAN_LIMIT} x max_span "
                                f"({p['max_span']}) even with a thickened deck: set pier_spacing or add supports")
        elif longest > p['max_span'] and not d.failed:
            thickness += 1
            d = _Draft(st, name, p)
            d.fallback('deck thickened', f"unsupported span of {longest} columns exceeds max_span "
                                         f"{p['max_span']}; deck is {thickness} blocks deep")
            _plan_bridge(d, terr, rail_ends, levels or {}, floor, thickness, closed, ceiling)
        if name == BEAM_BRIDGE and (d.approach_exhausted or long_span):
            reason = (f"approach exceeds {p['approach_max']} columns" if d.approach_exhausted else
                      f"unsupported span of {longest} columns exceeds {SPAN_LIMIT} x max_span ({p['max_span']})")
            result = plan_member(st, terr, recipe=VIADUCT, params=params, rail_ends=rail_ends,
                                 levels=levels, floor=floor, closed=closed, ceiling=ceiling)
            result['fallbacks'].insert(0, {'what': 'beam_bridge to viaduct', 'reason': reason})
            return result
    return _finish(d)


def _finish(d: _Draft) -> dict:
    st = d.st
    if d.failed:
        d.blocks, d.clear, d.under = {}, set(), set()
        d.joins = []
    clear = d.clear - set(d.blocks)
    under = d.under - set(d.blocks)
    return {
        'id': st['id'], 'osm_id': st['osm_id'], 'kind': st['kind'], 'form': st['form'],
        'carrier': st['carrier'], 'layer': st['layer'], 'recipe': d.recipe,
        'status': 'failed' if d.failed else 'planned', 'split_out': False,
        'level': d.level, 'joins': d.joins,
        'blocks': [[x, y, z, b] for (x, y, z), b in sorted(d.blocks.items())],
        'clear': [list(c) for c in sorted(clear)],
        'clear_under': [list(c) for c in sorted(under)],
        'fallbacks': d.fallbacks, 'inferences': d.inferences, 'failures': d.failures,
        'params': {k: d.p[k] for k in sorted(d.p)},
    }


# ---------------------------------------------------------------- complexes


def _member(item) -> dict:
    if isinstance(item, dict) and 'structure' in item:
        raw = item['structure']
        out = {'recipe': item.get('recipe'), 'params': item.get('params') or {},
               'split_out': bool(item.get('split_out'))}
    else:
        raw, out = item, {'recipe': None, 'params': {}, 'split_out': False}
    out['structure'] = se.to_dict(raw) if is_dataclass(raw) else raw
    return out


def _occupancy(plan: dict) -> dict:
    out: dict = {}
    for x, y, z, _b in plan['blocks']:
        lo, hi = out.get((x, z), (y, y))
        out[(x, z)] = (min(lo, y), max(hi, y))
    return out


def _touch(a: dict, b: dict) -> bool:
    """Whether two occupancy maps touch or overlap in three dimensions."""
    for (x, z), (lo, hi) in a.items():
        for dx in (-1, 0, 1):
            for dz in (-1, 0, 1):
                other = b.get((x + dx, z + dz))
                if other is not None and max(lo, other[0]) <= min(hi, other[1]) + 1:
                    return True
    return False


def _ends(st: dict) -> list:
    return [(_floor(st['start'][0]), _floor(st['start'][1])), (_floor(st['end'][0]), _floor(st['end'][1]))]


def _route_join(pa, sa, pb, sb):
    """End indices ``(a end, b end)`` where two structures of one route kind meet, or None."""
    if pa['carrier'] != pb['carrier'] or pa['kind'] != pb['kind']:
        return None
    for i, a in enumerate(_ends(sa)):
        for j, b in enumerate(_ends(sb)):
            if max(abs(a[0] - b[0]), abs(a[1] - b[1])) <= 1:
                return i, j
    return None


def _plan_all(items, terrain, rail_ends, params, floors, closed, ceilings) -> dict:
    order = sorted(items, key=lambda m: (m['structure']['layer'], _id_key(m['structure']['osm_id'])))
    plans, levels = {}, {}
    for m in order:
        st = m['structure']
        plan = plan_member(st, terrain, recipe=m['recipe'], params={**(params or {}), **m['params']},
                           rail_ends=(rail_ends or {}).get(st['id']), levels=levels,
                           floor=floors.get(st['id']), closed=closed.get(st['id'], ()),
                           ceiling=ceilings.get(st['id']))
        plan['split_out'] = m['split_out']
        plans[st['id']] = plan
        if plan['status'] == 'planned' and st['kind'] == 'bridge':
            levels[st['id']] = plan['level']['top']
    return plans


def _groups(ids, joins) -> list:
    parent = {i: i for i in ids}

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for a, b, _kind, _met in joins:
        parent[find(a)] = find(b)
    out: dict = {}
    for i in ids:
        out.setdefault(find(i), []).append(i)
    return [sorted(g) for g in out.values()]


def _find_joins(plans, structures) -> list:
    ok = sorted(i for i, p in plans.items() if p['status'] == 'planned')
    occ = {i: _occupancy(plans[i]) for i in ok}
    joins = []
    for n, a in enumerate(ok):
        for b in ok[n + 1:]:
            route = _route_join(plans[a], structures[a], plans[b], structures[b])
            if route:
                joins.append((a, b, 'route', route))
            elif _touch(occ[a], occ[b]):
                joins.append((a, b, 'volume', None))
    return joins


def _fail_member(plan: dict, failure: dict) -> None:
    """Turn a planned member into a failed one: no blocks, the failure recorded."""
    plan.update(status='failed', blocks=[], clear=[], clear_under=[], joins=[])
    plan['failures'].append(failure)


def _closed_ends(structures) -> dict:
    """Bridge end indices that meet another structure of the same route kind, by structure id.

    Read from the evidence records, so a member's approach is planned knowing which ends are
    joined from the first pass (a failed neighbour does not change it).
    """
    out: dict = {}
    ids = sorted(structures)
    for n, a in enumerate(ids):
        for b in ids[n + 1:]:
            met = _route_join(structures[a], structures[a], structures[b], structures[b])
            if met:
                out.setdefault(a, set()).add(met[0])
                out.setdefault(b, set()).add(met[1])
    return {k: tuple(sorted(v)) for k, v in out.items()}


def _equalise(plans, structures, joins, floors) -> tuple:
    """Raise the lower end of each end-to-end route join; returns (changed, failures)."""
    changed, failures = False, []
    for a, b, kind, met in joins:
        if kind != 'route':
            continue
        la, lb = plans[a]['level'].get('top'), plans[b]['level'].get('top')
        if la is None or lb is None or la == lb:
            continue
        pa = plans[a]['level']['source'] == 'rail join'
        pb = plans[b]['level']['source'] == 'rail join'
        lo, hi = (a, b) if la < lb else (b, a)
        # the lower end is raised to the higher one, so it must not be pinned
        if (pa and lo == a) or (pb and lo == b):
            for member, end in ((a, met[0]), (b, met[1])):
                failures.append({'member': member, 'location': plans[member]['joins'][end]['at'],
                                 'conflict': f'joined structures {a} and {b} are at levels {la} and {lb} and '
                                             f'{lo} is pinned by its rail join, so it cannot be raised'})
            continue
        target = max(la, lb)
        if floors.get(lo, -10 ** 9) < target:
            floors[lo] = target
            changed = True
    return changed, failures


def _dedupe(complex_plans) -> tuple:
    """Remove duplicate support blocks from non-split members; one clearance envelope."""
    owner, shared, notes = {}, [], []
    members = sorted(complex_plans, key=lambda p: (not p['split_out'], _id_key(p['osm_id'])))
    for plan in members:
        kept = []
        for x, y, z, b in plan['blocks']:
            have = owner.get((x, y, z))
            if have is None:
                owner[(x, y, z)] = (plan['id'], b)
                kept.append([x, y, z, b])
            elif plan['split_out']:
                kept.append([x, y, z, b])
                if have[1] != b:
                    notes.append(f"{plan['id']} and {have[0]} place different blocks at {[x, y, z]}")
            else:
                shared.append([x, y, z, have[0]])
                if have[1] != b:
                    plan['fallbacks'].append({'what': 'overlap resolved', 'reason':
                                              f"kept {have[0]}'s block at {[x, y, z]}"})
        plan['blocks'] = kept
    occupied = set(owner)
    for plan in complex_plans:
        plan['clear'] = [c for c in plan['clear'] if tuple(c) not in occupied]
        plan['clear_under'] = [c for c in plan['clear_under'] if tuple(c) not in occupied]
    return sorted(shared), notes


def plan_structures(members, terrain, *, rail_ends=None, params=None, cell_size=None, pins=None) -> dict:
    """Plan structures as complexes.

    @param members: structure records (:class:`structure_evidence.Structure`, its dict
        form, or ``{'structure': ..., 'recipe': ..., 'params': {...}, 'split_out': bool}``)
    @param terrain: callable ``(x, z) -> y``, ``{(x, z): y}`` or a lidar mosaic
    @param rail_ends: ``{structure id: [end records]}`` for rail-carrying structures; each
        end is ``track_index``, ``at`` (x, z), ``level`` and ``direction`` into the gap
    @param params: parameter overrides applied to every member
    @param cell_size: coverage-grid size for ``cells``
    @param pins: ``{bridge structure id: deck top}`` fixed by a recorded join with a structure built
        or to be built apart (a split-out member); the deck is built at exactly that level
    @returns: ``{'schema', 'complexes', 'failures'}``; each complex has ``id``, ``status``,
        ``members``, ``joins``, ``shared``, ``clear``, ``footprint``, ``cells``,
        ``fallbacks``, ``inferences`` and ``failures``
    """
    items = [_member(m) for m in members]
    structures = {m['structure']['id']: m['structure'] for m in items}
    terr = terrain if isinstance(terrain, Terrain) else Terrain(terrain)
    pins = pins or {}
    floors: dict = dict(pins)
    ceilings: dict = dict(pins)
    closed = _closed_ends(structures)
    level_failures: list = []
    for _ in range(len(items) + 2):
        plans = _plan_all(items, terr, rail_ends, params, floors, closed, ceilings)
        joins = _find_joins(plans, structures)
        changed, level_failures = _equalise(plans, structures, joins, floors)
        if not changed:
            break
    else:
        raise RuntimeError('structure complexes did not settle on shared levels')
    for f in level_failures:
        _fail_member(plans[f['member']], f)
    failed = sorted(i for i, p in plans.items() if p['status'] == 'failed')
    groups = _groups(sorted(structures), joins) if joins else [[i] for i in sorted(structures)]
    complexes = []
    for ids in sorted(groups, key=lambda g: _id_key(structures[g[0]]['osm_id'])):
        ids = sorted(ids, key=lambda i: _id_key(structures[i]['osm_id']))
        mine = [plans[i] for i in ids]
        shared, notes = _dedupe([p for p in mine if p['status'] == 'planned'])
        cjoins = [{'a': a, 'b': b, 'kind': k} for a, b, k, _m in joins if a in ids and b in ids]
        for join in cjoins:
            _join_levels(join, plans)
        for p in mine:
            if p['split_out']:
                p['requires'] = sorted({j['b'] if j['a'] == p['id'] else j['a']
                                        for j in cjoins if p['id'] in (j['a'], j['b'])})
        clear = sorted({tuple(c) for p in mine for c in p['clear']})
        footprint = sorted({(x, y, z) for p in mine for x, y, z, _b in p['blocks']}
                           | set(clear) | {tuple(c) for p in mine for c in p['clear_under']})
        cells = sorted({cellmath.cell_of(x, z, size=cell_size) for x, _y, z in footprint})
        for p in mine:
            for j in p['joins']:
                j['cell'] = list(cellmath.cell_of(_floor(j['at'][0]), _floor(j['at'][1]), size=cell_size))
        failures = [f for p in mine for f in p['failures']]
        complexes.append({
            'id': 'complex-' + structures[ids[0]]['osm_id'],
            'status': ('failed' if all(p['status'] == 'failed' for p in mine)
                       else 'partial' if failures else 'planned'),
            'members': mine, 'joins': cjoins, 'shared': shared, 'notes': notes,
            'clear': [list(c) for c in clear], 'footprint': [list(c) for c in footprint],
            'cells': [list(c) for c in cells],
            'fallbacks': [dict(f, member=p['id']) for p in mine for f in p['fallbacks']],
            'inferences': [dict(text=t, member=p['id']) for p in mine for t in p['inferences']],
            'failures': failures,
        })
    return {'schema': SCHEMA, 'complexes': complexes,
            'failures': [f for c in complexes for f in c['failures']]}


def _join_levels(join: dict, plans: dict) -> None:
    la, lb = plans[join['a']]['level'], plans[join['b']]['level']
    join['levels'] = {join['a']: la.get('top'), join['b']: lb.get('top')}
