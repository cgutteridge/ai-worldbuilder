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
**Road bridges (#629).** A road-carrying beam bridge or viaduct takes its deck surface from the road
(``surface`` through the ground layer's palette; tarmac when untagged or unmapped), its width from the
road's lanes and ``width`` and from the road it continues into (a crossed road that meets an end of
the member and shares its ``ref`` or ``name``), and its clearance over a crossed road or path from
that way's posted ``maxheight``. These sit under explicit parameters and material hints; the recipe
blocks and widths in ``_CARRIER`` are only the fallback. Specs saved before #629 hold no lanes or
width, so they replan with the 2-lane default and the road surface.
Tunnel cover can be terrain or a classified roof, tree or structure lidar surface.
Surface-covered passages keep their covering feature and report the inferred form.

**Stairs, ramps, covers and materials (#602).** A footbridge member whose evidence tags say
``highway=steps`` builds a stair flight: ``step_count`` (treads, about 0.2 m each: ``steps_per_metre`` of them make a block; else the ground
difference between its ends) sets the rise, one block per column, with a landing at each end; a flight longer than the way is
shortened and reported. ``ramp=yes`` builds a graded ramp along its whole polyline, switchbacks included:
one block of rise per ``ramp_run`` columns, a level landing of ``landing_len`` columns after every
``landing_every`` blocks of rise. Both stand on the ground at the low end (``incline`` or the lower ground
says which end) and climb from there; a member joined to a higher deck is raised whole, keeping its rise,
and its join records the level at each end. Columns within a deck width of a sharp turn (over 60 degrees)
are flat landings, never a stair or a rise. The ``start_level`` and ``end_level`` params anchor the walking
level at an end of the way: both set the rise and the low end (a ``step_count`` more than a block off, or a ramp too
short to climb that far at its grade, is refused; one block off, the levels win and it says so); one fixes that end and the rise builds the other.
A ramp joined at both ends to other members, one of them firm (measured, recorded or pinned),
is fitted to the neighbours' end levels. An unconstrained stair also fits ordinary decks or evidenced
flights, becoming a level landing when those levels match; the default rise does not raise the decks.
A member too short to reach them keeps its own rise and says so (``ramp not fitted``). A flight whose
ground climbs the full rise follows the ground, a riser where it steps up. An ``incline`` that is not up,
down or a grade is ignored and labelled.
``covered=yes`` or ``roof_form`` adds side walls and a flat
roof over the headroom, which stays clear air. Each tag or default used is listed in ``inferences``. A
member's ``material_hint`` (block parameters read from the evidence frames) sits between the defaults and
every explicit ``params`` (global and member); it is recorded in the plan only when given.

**Pavements (ADR 009, bridge parts).** ``plan_structures`` takes ``pavements``, the path bridges that
are a road bridge's pavements. Surfaces, supports and edges are then combined per complex
(:mod:`bridge_parts`): the road members carry one wider deck of carriageway, kerb and pavement
strips at one level, with their own piers across the whole width clear of every member's crossed
routes, and edges on the outer outline only. A pavement member builds no recipe of its own; its
plan holds its strip and a paved connection to each mapped footway end. A road bridge planned
without pavements is planned exactly as before.

**Levels.** Deck height comes from the evidence record: ``measured`` and
``inferred`` heights are used (inferred ones are labelled), ``unknown`` heights
are set from the ground at the abutments and the clearance needed over each
crossed route. A deck is raised, never lowered, when the underside leaves less
than ``under_clearance`` air over a crossed route, and the raise is reported. A
rail-carrying structure takes its levels from the recorded join ends instead
(a line plans its level continuously through the gap), and refuses without them.
Rail bridges connect different recorded levels using the line's step spacing,
with flat joins and steps only on straight track. The recorded continuation,
when present, supplies the join audit's eight columns beyond the structure;
old records report an unknown dip instead of auditing bare-earth terrain.
Its rails are powered every eight track columns from the first interior column.
A scheduled corner moves to the nearest straight column (forward on a tie);
coincident choices share one powered rail. Corners and intermediate rails stay
plain. Each powered rail has a redstone block in the deck immediately below it,
so powering adds nothing below a one-block-thick deck.
Rail bridges and tunnels leave each end along its recorded join direction, moving a step of the
path where needed, and refuse a direction no step serves or one that runs two tracks of a member
into the same column.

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
import bridge_parts
import cellmath
import lidar_heightmap
import pavement_members
import railway_plan
import structure_evidence as se
from ground_palette import MATERIAL as GROUND_MATERIAL
from ground_sources import SURFACE_KIND, line_cells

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
    # a road bridge's side rail is see-through bars that join along the deck edge (#633)
    'road': {'half_width': 2, 'headroom': 5, 'deck_block': 'minecraft:stone', 'parapet_block': 'minecraft:iron_bars'},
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
    'approach': 'ramp', 'approach_max': 64, 'ramp_run': 6, 'steps_per_metre': 5, 'parapet': True,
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
# Parameters read only by sloping or covered footbridge members (#602). They are left out of a plan's
# ``params`` unless set, so a member without the tags plans and records exactly as before.
_OPTIONAL = {'landing_every': 4, 'landing_len': 2, 'roof_form': None, 'start_level': None, 'end_level': None,
             'roof_block': 'minecraft:stone_bricks', 'wall_block': 'minecraft:stone_bricks',
             # not read by the recipes: the pavement override of :mod:`pavement_members`
             'pavement_of': None}
ROOF_FORMS = (None, 'flat')
KNOWN_PARAMS = (frozenset({'half_width', 'headroom', 'deck_block'}) | set(_BLOCKS) | set(_GENERAL)
                | set(_OPTIONAL))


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

    def landing_surface(self, col, out):
        """Surface used by path landing targets/audits; a station can restrict it to its platform."""
        lookup = getattr(self._source, 'landing_surface', None)
        surface = lookup(col, out) if lookup else self
        return self if surface is self._source else surface

    def for_tunnel(self):
        """Portal ground and cover used to infer a tunnel bore."""
        return self

    def cover_at(self, x: int, z: int):
        """Cover height: terrain, or classified roof/tree/structure lidar surface above it.

        Surface cover describes an inferred passage, not permission to carve the covering feature.
        Callable and height-only inputs keep their terrain-only behaviour.
        """
        ground = self(x, z)
        s = self._source
        if ground is None or callable(s) or 'h' not in s or 'kind' not in s:
            return ground
        i, j = x - s['x0'], z - s['z0']
        kind = int(s['kind'][i, j])
        if kind in (lidar_heightmap.ROOF, lidar_heightmap.TREE,
                    lidar_heightmap.TREE_OVER_ROOF, lidar_heightmap.STRUCTURE):
            surface = s['h'][i, j]
            if math.isfinite(surface):
                return max(ground, int(surface))
        return ground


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
    host = p.get('pavement_of')
    if host is not None and host is not False and not (
            (isinstance(host, str) and host) or (type(host) is int and host > 0)):
        raise ValueError('pavement_of must be a road bridge way id or false')
    if p.get('roof_form') not in ROOF_FORMS:
        raise ValueError(f"roof_form must be one of {ROOF_FORMS}, not {p['roof_form']!r}")
    for key in ('landing_every', 'landing_len'):
        if key in p and (isinstance(p[key], bool) or not isinstance(p[key], int) or p[key] < 1):
            raise ValueError(f'{key} must be an integer of at least 1')
    if isinstance(p['steps_per_metre'], bool) or not isinstance(p['steps_per_metre'], (int, float)) \
            or p['steps_per_metre'] <= 0:
        raise ValueError('steps_per_metre must be a positive number')
    for key in ('start_level', 'end_level'):
        if p.get(key) is not None and (isinstance(p[key], bool) or not isinstance(p[key], int)):
            raise ValueError(f'{key} must be an integer deck level')
    return p


def _opt(p: dict, key: str):
    """A parameter of :data:`_OPTIONAL`: the member's own value or the default."""
    return p[key] if key in p else _OPTIONAL[key]


def split_material_hint(hint) -> dict:
    """Validate a member ``material_hint``: block parameters only, each a known block id.

    @param hint: ``{param name: block id}`` read from the evidence frames, or None
    @returns: the hint as a dict (empty when None)
    @raises ValueError: for a non-block parameter or an unknown block id
    """
    if not hint:
        return {}
    if not isinstance(hint, dict):
        raise ValueError('material_hint must be an object')
    bad = sorted(k for k in hint if not (k.endswith('_block') and k in KNOWN_PARAMS))
    if bad:
        raise ValueError(f'material_hint takes block parameters only, not {bad}')
    for key in sorted(hint):
        if not block_reference.known_block(hint[key]):
            raise ValueError(f'material_hint {key}: unknown block id {hint[key]!r}')
    return dict(hint)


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


def _stairs(path, first=None, last=None) -> list:
    """The same columns with every diagonal step split into two cardinal ones (#645).

    Rails and the rail shape code only know north, south, east and west neighbours, so a path laid
    along a skewed line must be a staircase. Of the two cells that can fill a corner, the one
    nearer the local straight line through the neighbouring columns is taken, so the staircase
    stays on the centre line and the first of two equal choices wins. ``first`` and ``last`` name
    the direction a recorded rail end leads into the path (``'east'``). Where the staircase would
    leave that end another way, on a diagonal or a straight first or last step, the nearest step
    along the recorded direction is moved to the end, which shifts the columns between by one. A
    direction the path never steps in is left unmet, for the caller to refuse.
    """
    pts = [tuple(c) for c in path]
    out = pts[:1]
    n = len(pts) - 1
    for i, (a, b) in enumerate(zip(pts, pts[1:])):
        if a == b:
            continue
        if a[0] != b[0] and a[1] != b[1]:
            options = ((b[0], a[1]), (a[0], b[1]))
            (x0, z0), (x1, z1) = pts[max(i - 6, 0)], pts[min(i + 7, n)]
            length = math.hypot(x1 - x0, z1 - z0) or 1.0

            def off(c):
                return abs((x1 - x0) * (z0 - c[1]) - (x0 - c[0]) * (z1 - z0)) / length
            out.append(min(options, key=off))
        out.append(b)
    return _leave_ends(out, first, last)


def _leave_ends(path: list, first=None, last=None) -> list:
    """A 4-connected ``path`` reordered so it leaves each end along its recorded direction.

    The same steps in another order, so both ends and the length stay: the first step along
    ``first`` moves to the start, the last step against ``last`` moves to the finish. A direction
    with no step to move is left unmet.
    """
    steps = [(b[0] - a[0], b[1] - a[1]) for a, b in zip(path, path[1:])]
    if not steps:
        return path
    kept = 0  # leading steps the finish must not take
    if first in cellmath.FACING:
        want = tuple(cellmath.FACING[first])
        if want in steps:
            steps.insert(0, steps.pop(steps.index(want)))
            kept = 1
    if last in cellmath.FACING:
        # ``last`` points from the end back into the path, so the final step runs against it
        want = (-cellmath.FACING[last][0], -cellmath.FACING[last][1])
        found = [i for i in range(kept, len(steps)) if steps[i] == want]
        if found:
            steps.append(steps.pop(found[-1]))
    out = path[:1]
    for dx, dz in steps:
        out.append((out[-1][0] + dx, out[-1][1] + dz))
    return out


def _meets_joins(path, head, tail) -> bool:
    """Whether ``path`` leaves ``head`` and ``tail``, its first and last recorded ends, their recorded way."""
    return all(FACING[_axis(path[j][0] - path[i][0], path[j][1] - path[i][1])] == e['direction']
               for e, i, j in ((head, 0, 1), (tail, -1, -2)))


def _bore_rail_path(cols, pair) -> tuple:
    """Rail columns for a tunnel track: the two recorded ends joined through the bore centre line.

    The centre line is the one the lining is built around, so the rails always lie inside the
    bore, which a straight line between the portals does not when the way bends (#645). An end
    recorded on the centre line inside the way's span starts the path there, so the path does not
    run out to the way's end and back (#762); an end beside the centre line is joined to the way's
    end. The path runs in the direction of the centre line whichever way round the ends were
    recorded, and leaves each end along its recorded direction where ``_stairs`` can.

    @returns: the path, and the two end records in path order
    """
    first, last = pair
    head, tail = tuple(first['at']), tuple(last['at'])

    def gap(a, b):
        return abs(a[0] - b[0]) + abs(a[1] - b[1])
    if gap(head, cols[0]) + gap(tail, cols[-1]) > gap(tail, cols[0]) + gap(head, cols[-1]):
        head, tail, first, last = tail, head, last, first
    seq = list(cols)
    # only an exact match: a cut at a merely near column adds a joining leg that can leave the bore
    if head in seq:
        seq = seq[seq.index(head):]
    if tail in seq:
        seq = seq[:len(seq) - seq[::-1].index(tail)]
    if seq[0] != head:
        seq = _line(head, seq[0])[:-1] + seq
    if seq[-1] != tail:
        seq = seq + _line(seq[-1], tail)[1:]
    return _stairs(seq, first=first.get('direction'), last=last.get('direction')), (first, last)


def _sections(cols, half_width, close: bool = False) -> list:
    """Per centre column, the columns across the deck from one edge to the other.

    Each section is sampled across at half-block steps, and the sections of a diagonal centre line
    sit about 1.4 blocks apart, so whole-block samples left holes between them (#632). ``close``
    gives every one-cell gap (deck on both sides, in x or in z, from sections within four of each
    other) to the section beside it, inserted before its last cell so each row still starts and ends
    on the deck edges (parapets and roofs are built there). Tunnel sections keep their edge columns
    first and last.
    """
    out, n = [], len(cols)
    for i, (x, z) in enumerate(cols):
        a, b = cols[max(i - 2, 0)], cols[min(i + 2, n - 1)]
        dx, dz = b[0] - a[0], b[1] - a[1]
        length = math.hypot(dx, dz) or 1.0
        nx, nz = -dz / length, dx / length
        row = []
        for k2 in range(-2 * half_width, 2 * half_width + 1):
            k = k2 / 2
            c = (_floor(x + nx * k), _floor(z + nz * k))
            if c not in row:
                row.append(c)
        out.append(row)
    if close:
        owner = {}
        for i, row in enumerate(out):
            for c in row:
                owner.setdefault(c, i)
        xs, zs = [c[0] for c in owner], [c[1] for c in owner]
        for x in range(min(xs), max(xs) + 1):
            for z in range(min(zs), max(zs) + 1):
                if (x, z) in owner:
                    continue
                for a, b in (((x - 1, z), (x + 1, z)), ((x, z - 1), (x, z + 1))):
                    if a in owner and b in owner and abs(owner[a] - owner[b]) <= 4:
                        i = min(owner[a], owner[b])
                        # before the last cell: the first and last cells of a row stay the deck edges
                        out[i].insert(len(out[i]) - 1, (x, z))
                        owner[(x, z)] = i
                        break
    return out


def _end_planes(spine: list) -> list:
    """Each end of the spine as (end column, outward unit vector, test for a section near that end)."""
    n = len(spine)
    ends = []
    for a, b, near in ((spine[0], spine[min(2, n - 1)], lambda i: i <= 2),
                       (spine[-1], spine[max(n - 3, 0)], lambda i: i >= n - 3)):
        dx, dz = a[0] - b[0], a[1] - b[1]
        length = math.hypot(dx, dz) or 1.0
        ends.append((a, dx / length, dz / length, near))
    return ends


def _past_end(cell, section: int, ends: list) -> bool:
    """True when ``cell`` lies out beyond an end of the deck, where the road carries on."""
    return any(near(section) and (cell[0] - a[0]) * ux + (cell[1] - a[1]) * uz > 0.3
               for a, ux, uz, near in ends)


def _side_cells(deck_set: set, spine: list, at: dict) -> set:
    """Deck cells on a side of the deck, from the deck's own outline (#633).

    A cell is a side cell when one of its four neighbours is off the deck and is not out beyond
    either end, where the road carries on. Building the rail from the outline rather than from each
    section's two end cells leaves no gap on a diagonal or a bend, and none across the road mouth.
    The end test only applies to cells within three sections of that end (``at`` maps a deck cell
    to its section), so a leg that doubles back past the start keeps its rail.
    """
    ends = _end_planes(spine)
    out = set()
    for x, z in deck_set:
        for m in ((x + 1, z), (x - 1, z), (x, z + 1), (x, z - 1)):
            if m in deck_set:
                continue
            if _past_end(m, at[(x, z)], ends):
                continue
            out.add((x, z))
            break
    return out


def _neighbours(col) -> tuple:
    """The four face neighbours of a column."""
    x, z = col
    return (x + 1, z), (x - 1, z), (x, z + 1), (x, z - 1)


def _rail_links(edge: set, deck_set: set, level, skip) -> dict:
    """Outer cells that tie diagonal rail steps into one face-connected line (#635).

    Bars, fences and walls join only to face neighbours, so rail cells that touch at a corner
    stand as separate posts. For each such step on one level, one of the two cells that would
    join it is returned, taken from outside the deck so the carriageway stays clear (the decor
    layer's join_pieces links separate fence pieces the same way). Returns each tie with the
    level of the pair it joins. ``skip(a, c)`` rejects a tie
    at ``c`` for rail cell ``a``: none may stand out past a road mouth, where the approach goes.
    """
    links: dict = {}
    for a in sorted(edge):
        for dx, dz in ((1, 1), (1, -1)):
            b = (a[0] + dx, a[1] + dz)
            if b not in edge or level(a) != level(b):
                continue
            ca, cb = (a[0], b[1]), (b[0], a[1])
            if ca in edge or cb in edge or ca in links or cb in links:
                continue
            outer = sorted(c for c in (ca, cb) if c not in deck_set and not skip(a, c))
            if outer:
                links[outer[0]] = level(a)
    return links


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
        self.supports: dict = {}  # pier and fill positions that hold the deck up (#661)
        self.bore: set = set()
        self.line_rails: set = set()  # rails the abutting line has built: neither cleared nor written over
        self.fallbacks: list = []
        self.inferences: list = []
        self.failures: list = []
        self.joins: list = []
        self.approach_exhausted = False
        self.level: dict = {}
        self.hint: dict = {}
        self.joined_levels: dict = {}
        self.section = None  # bridge_parts.CombinedDeck for a road member with pavements
        self.columns: dict = {}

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

    def support(self, x, y, z, block: str, *, override=True) -> None:
        self.put(x, y, z, block, override=override)
        if self.blocks[(x, y, z)] == block:
            self.supports[(x, y, z)] = block


def _pairs(rail_ends) -> list:
    """Group recorded end records into tracks of exactly two ends."""
    tracks: dict = {}
    for end in rail_ends or ():
        tracks.setdefault(end['track_index'], []).append(end)
    return [tracks[k] for k in sorted(tracks)]


def _shared_columns(paths) -> set:
    """Columns that more than one of ``paths`` runs through."""
    seen, shared = set(), set()
    for path in paths:
        shared |= seen & set(path)
        seen |= set(path)
    return shared


def _rail_level(d: _Draft, rail_ends, *, graded=False) -> tuple:
    """Pinned formation level and per-track paths from the recorded line ends, or a failure.

    A recorded end ``level`` is the rail Y (the line records ``formation + 1``, as the crossing
    builder reads it back), so the block under the rail is one lower. Graded bridges
    receive the highest recorded formation level; tunnels still require one level.
    Moving a step to honour a recorded direction must not run one track into another's column.
    """
    tracks = _pairs(rail_ends)
    if not tracks:
        d.fail(None, 'not ready: no recorded rail join ends for a rail-carrying structure')
        return None, []
    levels, paths, unmoved = set(), [], []
    for pair in tracks:
        if len(pair) != 2:
            d.fail(pair[0]['at'], f"track {pair[0]['track_index']} needs exactly two recorded ends,"
                                  f" has {len(pair)}")
            return None, []
        levels |= {e['level'] for e in pair}
        line = _line(tuple(pair[0]['at']), tuple(pair[1]['at']))
        unmoved.append(_stairs(line))
        paths.append(_stairs(line, first=pair[0].get('direction'), last=pair[1].get('direction')))
    if len(levels) > 1 and not graded:
        d.fail(tracks[0][0]['at'], f'rail join levels disagree: {sorted(levels)}')
        return None, []
    if any(len(p) < 3 for p in paths):
        d.fail(tracks[0][0]['at'], 'rail join ends leave no gap to bridge')
        return None, []
    if len(_shared_columns(paths)) > len(_shared_columns(unmoved)):
        d.fail(tracks[0][0]['at'], 'rail join directions run parallel tracks into the same column')
        return None, []
    return max(levels) - 1, paths


def _line_rails(cols, ordered, paths) -> set:
    """Positions of the rails the abutting line has already built at a tunnel's recorded ends.

    A structure lays rails strictly between its ends, so the end column and the line's rails behind
    it are never relaid and must be left alone (#772). They are the recorded end, its recorded
    continuation and, for a single track whose end lies on the centre line inside the way's span,
    the centre line beyond that end.

    @param ordered: per track, its two end records; in path order when there is one track
    """
    laid = {c for path in paths for c in path[1:-1]}
    out = set()
    for ends in ordered:
        for side, e in enumerate(ends):
            at = tuple(e['at'])
            beyond = []
            if len(ordered) == 1 and at in cols:
                beyond = cols[:cols.index(at)] if side == 0 else cols[len(cols) - cols[::-1].index(at):]
            levels = dict.fromkeys([at, *beyond], e['level'])
            levels.update({(x, z): y for x, z, y in e.get('continuation', ())})
            out |= {(c[0], y, c[1]) for c, y in levels.items() if c not in laid}
    return out


def _structure_rails(d: _Draft, path: list, level) -> None:
    """Lay sparse powered rails between recorded ends, with power inside the deck."""
    profile = [level] * len(path) if isinstance(level, int) else level
    rails, _torches, _supports = railway_plan.rail_rows(
        path[1:-1], profile[1:-1], before=path[0], after=path[-1])
    straight = [i for i, row in enumerate(rails) if 'powered_rail' in row[4]]
    powered = {min(straight, key=lambda i: (abs(i - target), i < target))
               for target in range(0, len(rails), 8)} if straight else set()
    for i, (x, y, z, shape, block) in enumerate(rails):
        d.put(x, y, z, block if i in powered else f'minecraft:rail[shape={shape}]')
        d.clear.discard((x, y, z))
        if i in powered:
            d.put(x, y - 1, z, 'minecraft:redstone_block')


def _rail_landing(d: _Draft, path, profile, end, which) -> dict:
    """Audit the built rail against its recorded neighbour and continuation (#637)."""
    inside = 1 if which == 0 else len(path) - 2
    col, neighbour = path[inside], tuple(end['at'])
    out = _axis(neighbour[0] - col[0], neighbour[1] - col[1])
    samples = {tuple(s[:2]): s[2] - 1 for s in end.get('continuation', ())}
    samples[neighbour] = end['level'] - 1
    join = {'at': list(neighbour), 'level': end['level'], 'direction': end['direction'],
            'track_index': end['track_index'], 'source': 'recorded rail end',
            'target': end['level'] - 1}
    continuation = [(tuple(s[:2]), s[2] - 1) for s in end.get('continuation', ())]
    continuation = continuation or [(neighbour, end['level'] - 1)]
    _audit_landing(d, lambda x, z: samples.get((x, z)), col, out, 0, profile[inside],
                   end['level'] - 1, join, continuation=continuation)
    join['landing']['source'] = 'recorded rail formation'
    join['landing']['sampled_columns'] = len(continuation) - 1
    join['landing']['dip_complete'] = len(continuation) == LANDING_DIP + 1
    if len(samples) < 2:
        join['landing']['dip'] = None
        d.inferences.append(f'rail landing at {list(neighbour)}: continuation not recorded; dip audit unavailable')
    return join


def _lands_on(st: dict, crossed: dict) -> bool:
    """Whether a crossed way meets an end of a footbridge or stair: a shared end node is a landing.

    OSM puts the foot of a stair or the end of an approach on the path it lands on, one layer
    apart. Clearing that path by the full rise would lift the whole flight off the ground. Only a
    path member of at least three columns qualifies: a road, rail or water bridge keeps its
    clearance at its abutments, and a very short member keeps it everywhere.
    """
    if st['carrier'] != 'path' or math.hypot(st['end'][0] - st['start'][0], st['end'][1] - st['start'][1]) < 3:
        return False
    at = crossed['at']
    return any(math.hypot(at[0] - end[0], at[1] - end[1]) <= 1.0 for end in (st['start'], st['end']))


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
    if crossed.get('maxheight') and crossed['carrier'] in ('road', 'path'):
        # a posted height limit is the headroom the crossed way is built for, not the 5-block default (#629)
        # a posted limit only lowers the default; a bigger or junk figure never raises it
        return min(max(2, math.ceil(crossed['maxheight'])), UNDER_CLEARANCE.get(crossed['carrier'], 3))
    return UNDER_CLEARANCE.get(crossed['carrier'], 3)

# ---------------------------------------------------------------- sloping members (#602)


def _slope_mode(d: '_Draft'):
    """``steps`` for a stair way, ``ramp`` for a graded ramp way, else None (a level deck)."""
    if d.recipe != FOOTBRIDGE or d.st['carrier'] != 'path':
        return None
    tags = d.st.get('tags') or {}
    if tags.get('highway') == 'steps':
        return 'steps'
    if tags.get('ramp') == 'yes':
        return 'ramp'
    return None


def _incline_number(value):
    """Signed grade as a fraction (rise over run) from a numeric ``incline`` tag, else None.

    ``5%`` and a bare ``5`` are percent; ``5°`` is degrees.
    """
    text = str(value or '').strip().lower()
    try:
        number = float(text.rstrip('%°').strip())
    except ValueError:
        return None
    return math.tan(math.radians(number)) if text.endswith('°') else number / 100.0


def _incline_up(value):
    """True when the way climbs in its drawn direction, False when it descends, None when unsaid."""
    text = str(value or '').strip().lower()
    if text == 'up':
        return True
    if text == 'down':
        return False
    grade = _incline_number(text)
    return None if not grade else grade > 0


def _steps_profile(n: int, rise: int, flat=frozenset()) -> tuple:
    """Climb per column from the low end: a landing, ``rise`` single risers, a landing.

    Positions in ``flat`` (counted from the low end) stay level, so a turn is never a stair. The flight
    is shortened when the way has too few columns; the second value is the rise built.
    """
    if rise == 0:
        return [0] * n, 0
    allowed = [q for q in range(1, n) if q not in flat]
    if len(allowed) > rise:
        allowed = allowed[:-1]        # the last column of the way is the top landing
    rise = max(1, min(rise, len(allowed)))
    risers = set(allowed[-rise:])
    climb, c = [0], 0
    for q in range(1, n):
        c += q in risers
        climb.append(c)
    return climb, rise


def _steps_follow(ground, rise: int, flat=frozenset()) -> tuple:
    """Climb per column that follows ground doing the climbing: a riser where the ground steps up.

    ``ground`` is the terrain along the way from the low end. Never more than one block per column,
    capped at ``rise``, and level at positions in ``flat``.
    """
    climb, best = [0], 0
    for q in range(1, len(ground)):
        best = max(best, ground[q] - ground[0])
        climb.append(climb[-1] if q in flat else min(rise, best, climb[-1] + 1))
    return climb, climb[-1]


def _ramp_profile(n: int, run: int, every: int, landing: int, flat=frozenset()) -> tuple:
    """Climb per column from the low end: one block of rise per ``run`` columns, never steeper.

    After every ``every`` blocks of rise the ramp runs level for ``landing`` columns. Positions in
    ``flat`` (counted from the low end) never rise: they are the turn landings.
    """
    climb, c, since, rises, rest = [0], 0, 0, 0, 0
    for q in range(1, n):
        if q in flat:
            since = min(since + 1, run - 1)
        elif rest:
            rest -= 1
        elif since + 1 >= run:
            c += 1
            since = 0
            rises += 1
            if rises % every == 0:
                rest = landing
        else:
            since += 1
        climb.append(c)
    return climb, c


def _vertex_columns(points) -> list:
    """Spine index of every drawn vertex of a way, as :func:`_centre` lays the columns."""
    pts = [(_floor(x), _floor(z)) for x, z in points]
    out, at = [0], 0
    for a, b in zip(pts, pts[1:]):
        at += len(_line(a, b)) - 1
        out.append(at)
    return out


def turn_columns(points, half_width: int) -> set:
    """Spine indices that lie within a deck width of a sharp turn (over 60 degrees) of the way.

    A turn landing is flat across the whole corner, so the deck keeps its width there.
    """
    at = _vertex_columns(points)
    pts = [(_floor(x), _floor(z)) for x, z in points]
    out: set = set()
    for k in range(1, len(pts) - 1):
        a = (pts[k][0] - pts[k - 1][0], pts[k][1] - pts[k - 1][1])
        b = (pts[k + 1][0] - pts[k][0], pts[k + 1][1] - pts[k][1])
        norm = math.hypot(*a) * math.hypot(*b)
        if norm and (a[0] * b[0] + a[1] * b[1]) / norm < 0.5:
            out.update(range(at[k] - half_width - 1, at[k] + half_width + 2))
    return out


def _slope(d: '_Draft', terrain, spine, t_ends) -> dict | None:
    """Plan the levels of a stair or graded-ramp member along its centre line.

    The ``start_level`` and ``end_level`` params anchor the walking level at an end of the way. Both
    set the rise and the low end; one fixes that end and the rise is built from there.

    @returns: ``{'mode', 'drop', 'rise', 'low', 'climb', 'order', 'top'}`` where ``drop[i]`` is how far
        spine column ``i`` sits below the member's high end and ``top`` is the high-end level the
        params fix (else None); None when the member is a level deck, or cannot be planned (a failure
        is recorded)
    """
    mode = _slope_mode(d)
    if mode is None:
        return None
    st, p = d.st, d.p
    tags = st.get('tags') or {}
    n = len(spine)
    levels = {**d.joined_levels, **{k: p[k] for k in ('start_level', 'end_level') if p.get(k) is not None}}
    anchors = {end: levels[key] for end, key in ((0, 'start_level'), (1, 'end_level')) if key in levels}
    up = _incline_up(tags.get('incline'))
    raw_incline = tags.get('incline')
    if raw_incline is not None and str(raw_incline).strip().lower() not in ('up', 'down') \
            and _incline_number(raw_incline) is None:
        d.inferences.append(f'tag incline={raw_incline!r} is not up, down or a grade: ignored')
    if len(anchors) == 2 and anchors[0] != anchors[1]:
        low = 0 if anchors[0] < anchors[1] else 1
        source = 'joined neighbours' if d.joined_levels else 'params'
        d.inferences.append(f"{source} start_level={anchors[0]} end_level={anchors[1]} put the low end at the "
                            f"{'start' if low == 0 else 'end'} of the way")
    elif up is not None:
        low = 0 if up else 1
        d.inferences.append(f"tag incline={tags['incline']} puts the low end at the "
                            f"{'start' if low == 0 else 'end'} of the way")
    else:
        low = 1 if t_ends[1] < t_ends[0] else 0
        d.inferences.append('no incline tag: the lower-ground end '
                            f"({'start' if low == 0 else 'end'}) is the low end"
                            + ('; ground is level, so the start is taken' if t_ends[0] == t_ends[1] else ''))
    order = list(range(n)) if low == 0 else list(range(n - 1, -1, -1))
    where = {i: q for q, i in enumerate(order)}
    turns = turn_columns(st['points'], p['half_width'])
    flat = frozenset(where[i] for i in turns if i in where)
    if flat:
        d.inferences.append(f'{len(turns & set(where))} columns at sharp turns are flat landings')
    level_rise = abs(anchors[0] - anchors[1]) if len(anchors) == 2 else None
    if mode == 'steps':
        want = None
        raw = tags.get('step_count')
        spb = p['steps_per_metre']
        if raw is not None:
            try:
                treads = int(str(raw).strip())
            except ValueError:
                d.inferences.append(f'step_count {raw!r} is not a whole number: ignored')
            else:
                if treads < 1:
                    d.inferences.append(f'step_count {raw!r} is not positive: ignored')
                else:
                    # OSM counts treads (about 0.2 m each); a block of rise is a metre
                    want = max(1, round(treads / spb))
        if level_rise is not None:
            if want is not None and abs(want - level_rise) > 1:
                d.fail(st['start'], f'step_count {raw} (about {want} blocks at {spb} steps per metre) disagrees '
                                    f'with start_level and end_level, which are {level_rise} apart')
                return None
            if level_rise == 0 and not d.joined_levels:
                d.fail(st['start'], 'a stair needs different start_level and end_level')
                return None
            if want is not None and want != level_rise:
                d.inferences.append(f'step_count {raw} is about {want} blocks but the anchored levels are '
                                    f'{level_rise} apart: the anchored levels win')
            want = level_rise
            source = 'joined neighbours' if d.joined_levels else 'params start_level and end_level'
            d.inferences.append(f'{source} set the rise to {want} risers')
        elif want is not None:
            d.inferences.append(f'tag step_count={raw} at {spb} steps per metre sets the rise to {want} risers')
        else:
            diff = abs(t_ends[0] - t_ends[1])
            want = diff if diff >= 1 else max(1, n - 2)
            d.inferences.append('no step_count tag: the rise is ' + (
                f'the ground difference between the ends ({diff})' if diff >= 1
                else f'one riser per column of the way ({want}) because the ends are level'))
        along = [terrain(*spine[i]) for i in order]
        if None not in along and along[-1] - along[0] >= want:
            climb, rise = _steps_follow(along, want, flat)
            d.inferences.append('the ground climbs the full rise along the way: the flight follows the '
                                'ground, a riser where it steps up')
        else:
            climb, rise = _steps_profile(n, want, flat)
        if rise < want:
            d.fallback('flight shortened', f'a rise of {want} needs {want + 1} columns of way but it has '
                                           f'{n}, less any turn landings; {rise} risers built')
            if level_rise is not None:
                d.fail(st['start'], f'start_level and end_level are {level_rise} apart but the way holds '
                                    f'only {rise} risers')
                return None
    else:
        run, every, rest = p['ramp_run'], _opt(p, 'landing_every'), _opt(p, 'landing_len')
        grade = _incline_number(tags.get('incline'))
        tagged = ''
        if grade:
            # the ramp is never steeper than its tagged incline: the longer run per block wins
            tagged_run = math.ceil(1.0 / abs(grade) - 1e-9)
            tagged = f"; tag incline={tags['incline']} allows one block per {tagged_run} columns"
            run = max(run, tagged_run)
        climb, rise = _ramp_profile(n, run, every, rest, flat)
        if level_rise is not None:
            if rise < level_rise:
                d.fail(st['start'], f'start_level and end_level are {level_rise} apart but the ramp climbs '
                                    f'only {rise} over {n} columns at one block per {run}')
                return None
            climb, rise = [min(c, level_rise) for c in climb], level_rise
            tagged += f'; params fix the rise at {level_rise}'
        d.inferences.append(f'ramp grade: one block of rise per {run} columns, a {rest}-column landing '
                            f'every {every} blocks of rise{tagged} (defaults unless set); '
                            f'rise {rise} over {n} columns')
        if rise == 0:
            d.fallback('ramp is level', f'the way is {n} columns long, shorter than one grade step of {run}')
    drop = [0] * n
    by_index = [0] * n
    for position, i in enumerate(order):
        by_index[i] = climb[position]
        drop[i] = rise - climb[position]
    top = None
    if anchors:
        top = max(anchors.values()) if len(anchors) == 2 else (
            anchors[low] + rise if low in anchors else anchors[1 - low])
    return {'mode': mode, 'drop': drop, 'rise': rise, 'low': low, 'climb': by_index, 'order': order,
            'top': top}


def _flat_anchor(d: '_Draft', st: dict):
    """Deck top a level member takes from the ``start_level`` / ``end_level`` params, else None."""
    levels = [d.p[k] for k in ('start_level', 'end_level') if d.p.get(k) is not None]
    if not levels:
        return None
    if len(set(levels)) > 1:
        d.fail(st['start'], f'start_level and end_level differ ({levels[0]} and {levels[1]}) but this '
                            'member is a level deck: only steps and ramp ways climb')
        return None
    return levels[0]


def _roof_form(d: '_Draft'):
    """The roof form a footbridge member builds, from ``roof_form`` or a ``covered=yes`` tag."""
    if d.recipe != FOOTBRIDGE:
        return None
    form = _opt(d.p, 'roof_form')
    if form is None and (d.st.get('tags') or {}).get('covered') == 'yes':
        d.inferences.append('tag covered=yes: a flat roof and side walls (default roof_form flat)')
        return 'flat'
    return form


def _nearest_sections(spine: list, deck: list) -> list:
    """``deck`` columns grouped under their nearest spine column (the first of equals)."""
    rows = [[] for _ in spine]
    for col in deck:
        rows[min(range(len(spine)),
                 key=lambda i: ((spine[i][0] - col[0]) ** 2 + (spine[i][1] - col[1]) ** 2, i))].append(col)
    return rows


def _combined_path(section, col, reach: int) -> list:
    """Straight on from a chain end along its own heading, so strips on a diagonal stay aligned."""
    _point, unit, _s = section.end_at(col)
    return _walk([(col[0], col[1]), (col[0] + unit[0] * reach, col[1] + unit[1] * reach)], reach)


def _corridor_radius(p: dict, crossed: dict) -> int:
    """Half width kept clear around a crossed route."""
    return p['corridor_radius'] or CORRIDOR_RADIUS.get(crossed['carrier'], 3)


def _over_pavement_route(crosses: list, p: dict, col, carried: float = 0.0) -> bool:
    """Whether ``col`` is over a crossed route that a pavement member records (it has ``across``).

    The route does not stop at its outermost crossing points: it is carried ``carried`` blocks
    straight on past each, so an approach that bends over it does not wall one side (#773).
    """
    for c in crosses:
        line = c.get('across')
        if not line:
            continue
        r = _corridor_radius(p, c)
        first, last = line[0], line[-1]
        run = math.dist(first, last)
        if carried and run >= 1:
            ux, uz = (last[0] - first[0]) / run, (last[1] - first[1]) / run
            line = [(first[0] - ux * carried, first[1] - uz * carried), *line,
                    (last[0] + ux * carried, last[1] + uz * carried)]
        if (any(math.dist(col, q) <= r for q in (c['at'], *line))
                or any(cellmath.segment_distance(col, a, b)[0] <= r for a, b in zip(line, line[1:]))):
            return True
    return False


def _column_record(cell, y: int, deck: bool) -> dict:
    """What a combined member plan records of one column until the parts are shared out."""
    return {'owner': cell.owner, 'host': cell.host, 'side': cell.side, 's': cell.s, 'y': y, 'deck': deck}


def _plan_bridge(d: _Draft, terrain, rail_ends, levels: dict, floor, thickness: int,
                 closed=(), ceiling=None) -> int:
    """Plan one bridge member; return its longest unsupported run in columns.

    Path landings prefer an anchor on the destination surface, then an endpoint platform top,
    then the settled-path median from ``_landing_target``, falling back to endpoint terrain.
    Internal member joins and stair/ramp high ends retain their existing anchors and profiles.
    """
    st, p = d.st, d.p
    hw, headroom = p['half_width'], p['headroom']
    rail = st['carrier'] == 'rail'
    pinned = None
    if rail:
        pinned, paths = _rail_level(d, rail_ends, graded=True)
        if d.failed:
            return 0
        profiles, rail_levels, nearest = [], {}, {}
        for ti, (path, pair) in enumerate(zip(paths, _pairs(rail_ends))):
            if not _meets_joins(path, *pair):
                d.fail(pair[0]['at'], 'rail join direction disagrees with the structure path')
                return 0
            profile = railway_plan.bridge_profile(path, pair)
            if profile is None:
                minimum = max(e.get('min_step_run', railway_plan.RAIL_MIN_STEP_RUN) for e in pair)
                d.fail(pair[0]['at'], f'rail join levels disagree or cannot connect at gradient 1 in {minimum}')
                return 0
            profiles.append(profile)
            for col, level in zip(path[1:-1], profile[1:-1]):
                for c in _dilate(col, hw):
                    distance = (c[0] - col[0]) ** 2 + (c[1] - col[1]) ** 2
                    if c not in nearest or distance < nearest[c][0]:
                        nearest[c] = (distance, ti)
                        rail_levels[c] = level
                    elif distance == nearest[c][0] and ti != nearest[c][1] and rail_levels[c] != level:
                        d.fail(c, 'parallel rail decks meet at different recorded levels')
                        return 0
        spine = paths[0][1:-1]
        deck = sorted({c for path in paths for col in path[1:-1] for c in _dilate(col, hw)})
        sections = [_dilate(col, hw) for col in spine]
    else:
        spine = _centre(st['points'])
        if len(spine) < 2:
            d.fail(st['start'], 'centre line has fewer than two columns')
            return 0
        if d.section:
            cells = d.section.columns(st['id'], hw)
            for c in spine:
                cells.setdefault(c, bridge_parts.Cell(st['id'], 'carriageway', None, 0, 0.0, st['id']))
            deck = sorted(cells)
            sections = _nearest_sections(spine, deck)
        else:
            sections = _sections(spine, hw, close=True)
            deck = sorted({c for row in sections for c in row})
    n = len(spine)
    end_cols = (spine[0], spine[-1])
    t_ends = [terrain(*c) for c in end_cols]
    if any(t is None for t in t_ends) and not rail:
        c = end_cols[t_ends.index(None)]
        d.fail(c, f'no terrain at the bridge end {list(c)}')
        return 0
    slope = None if rail else _slope(d, terrain, spine, t_ends)
    if d.failed:
        return 0
    landing_surfaces, landing_targets = [terrain, terrain], [None, None]
    if st['carrier'] == 'path':
        for which, (col, nxt) in enumerate(((spine[0], spine[1]), (spine[-1], spine[-2]))):
            out = _axis(col[0] - nxt[0], col[1] - nxt[1])
            surface = terrain.landing_surface(col, out)
            target = None
            if which not in closed:
                # An anchor on the destination surface wins. Free path ends use the settled path
                # beyond a dip, falling back to endpoint terrain when that sample is unavailable.
                key = ('start_level', 'end_level')[which]
                target = p.get(key) if p.get(key) == t_ends[which] else None
                if target is None:
                    target = surface(*col) if surface is not terrain else None
                if target is None:
                    target = _landing_target(surface, col, out)
                if target is None:
                    target = t_ends[which]
            landing_surfaces[which], landing_targets[which] = surface, target
    drop = [pinned - level for level in profiles[0][1:-1]] if rail else (
        slope['drop'] if slope else [0] * n)
    at = {}
    for i, row in enumerate(sections):
        for col in row:
            at.setdefault(col, i)
    if rail:
        # Parallel tracks share a flat deck, but its outline can extend beyond the first track's
        # sections. Index those columns too, for deck levels and the parapet's open end test.
        for col in deck:
            if col not in at:
                at[col] = min(range(n), key=lambda i: (spine[i][0] - col[0]) ** 2
                              + (spine[i][1] - col[1]) ** 2)
    corridors = []
    need = None
    for c in st['crosses']:
        if _lands_on(st, c):
            d.inferences.append(f"{c['carrier']} way {c['osm_id']} meets an end of the way at {list(c['at'])}: "
                                'the member lands on it, so no clearance is held over it there')
            continue
        if _continues(st, c):
            d.inferences.append(f"road way {c['osm_id']} is this road carrying on at {list(c['at'])}: the deck "
                                'meets it at its own level, so no clearance is held over it')
            continue
        level = _crossed_level(c, terrain, levels, d)
        if level is None:
            continue
        r = _corridor_radius(p, c)
        at_x, at_z = c['at'][0], c['at'][1]
        cols = {col for col in deck if (col[0] - at_x) ** 2 + (col[1] - at_z) ** 2 <= r * r}
        for a, b in zip(c.get('across') or (), (c.get('across') or ())[1:]):
            # the crossed route runs under the whole combined width, between the members that record it
            cols |= {col for col in deck if cellmath.segment_distance(col, a, b)[0] <= r}
        corridors.append((c, level, cols))
        clr = _clearance(p, c)
        # the clearance holds over every column of the corridor: the lowest deck there decides
        under = [drop[i] for i, row in enumerate(sections) if cols.intersection(row)]
        want = level + clr + thickness + (max(under) if slope and under else 0)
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
        anchored = slope['top'] if slope else _flat_anchor(d, st)
        if d.failed:
            return 0
        if slope:
            # the low end stands on its path/platform target; the rise still comes from the flight
            low_level = max(t_ends[slope['low']], landing_targets[slope['low']]) if (
                st['carrier'] == 'path' and landing_targets[slope['low']] is not None) else t_ends[slope['low']]
            ends_level = anchored if anchored is not None else low_level + slope['rise']
            if anchored is None and low_level != t_ends[slope['low']]:
                d.inferences.append(f"low-end path target {low_level} replaces endpoint ground "
                                    f"{t_ends[slope['low']]} without changing the flight rise")
            if ev is not None:
                d.inferences.append(f'lidar deck height {ev} is one number for a {slope["mode"]} that climbs '
                                    f'{slope["rise"]}: not used; levels come from the low-end ground and the rise')
                ev = None
        else:
            ends_level = max(t for t in t_ends)
        if anchored is not None and not slope:
            ev = None
        if anchored is not None:
            top, source = anchored, 'level params'
            source_text = 'joined neighbours' if d.joined_levels else 'the start_level and end_level params'
            d.inferences.append(f'deck level {anchored} is set by {source_text}')
        elif ev is not None:
            top, source = ev, h['status']
            if h['status'] == se.INFERRED:
                d.inferences.append(f"deck height {ev} is inferred ({h['reason']})")
        else:
            top, source = ends_level, 'ground at the ends'
            d.inferences.append(f"deck height unknown ({h['reason']}); set from the "
                                + ('low-end ground and rise' if slope else 'abutment ground')
                                + f' ({ends_level})' + (' and crossing clearance' if need else ''))
        if need is not None and top < need:
            if source in (se.MEASURED, se.INFERRED, 'level params'):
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
    if rail:
        short = [(c, level, col) for c, level, cols in corridors for col in cols
                 if level + _clearance(p, c) + thickness > rail_levels[col]]
    if rail and short:
        c = short[0][0]
        d.fail(c['at'], f"rail join level {top + 1} leaves less than {_clearance(p, c)} air over "
                        f"{c['carrier']} way {c['osm_id']}; needs {need + 1}")
        return 0
    underside = top - thickness + 1
    d.level = {'top': top, 'underside': underside, 'source': source, 'status': h['status']}
    if rail:
        d.level['rail'] = top + 1
        d.level['end_tops'] = [profiles[0][1], profiles[0][-2]]
        if math.dist(paths[0][0], st['start']) > math.dist(paths[0][-1], st['start']):
            d.level['end_tops'].reverse()
    if slope:
        d.level.update(mode=slope['mode'], rise=slope['rise'], base=top - slope['rise'])

    def lv(i: int) -> int:
        """Deck top at spine column ``i``."""
        return top - drop[i]

    def lv_col(col) -> int:
        if rail:
            return rail_levels[col]
        return lv(at[col])

    corridor_cols = set().union(*[cols for _, _, cols in corridors]) if corridors else set()
    for c, level, cols in corridors:
        for col in cols:
            for y in range(level + 1, lv_col(col) - thickness + 1):
                d.under.add((col[0], y, col[1]))
    # -- deck, parapets, fill and piers
    deck_set = set(deck)
    roof = _roof_form(d)
    edge = set()
    if roof:
        for row in sections:
            for col in {row[0], row[-1]}:
                edge.add(col)
    elif p['parapet'] and not d.section:  # a combined deck takes its edges once, over the whole complex
        edge = _side_cells(deck_set, spine, at)
    stairs = set()
    if slope:
        for i in range(1, n):
            if slope['climb'][i] != slope['climb'][i - 1]:
                # the higher of the two neighbours along the climb is the stair column
                stairs.add(i if slope['climb'][i] > slope['climb'][i - 1] else i - 1)
    clash = [(col, at[col], i) for i, row in enumerate(sections) for col in row
             if at[col] != i and abs(at[col] - i) > 4 and lv(at[col]) != lv(i)]
    if clash:
        # a deck column can hold one level: sharing it would cut a leg short of its full width
        col, a, b = clash[0]
        d.fail(col, f'{len(clash)} deck columns are claimed by two parts of the way at different levels '
                    f'({lv(a)} and {lv(b)}, first at {list(col)}): the switchback legs are closer than '
                    'the deck width')
        return 0
    for x, z in deck:
        y_top = lv_col((x, z))
        for y in range(y_top - thickness + 1, y_top + 1):
            d.put(x, y, z, p['deck_block'])
        if d.section:
            cell = cells[(x, z)]
            if cell.block:
                d.put(x, y_top, z, cell.block)
            d.columns[(x, z)] = _column_record(cell, y_top, True)
        for y in range(y_top + 1, y_top + headroom + 1):
            d.clear.add((x, y, z))
        if roof:
            d.put(x, y_top + headroom + 1, z, _opt(p, 'roof_block'))
    if slope:
        for i in sorted(stairs):
            facing = _climb_facing(spine, slope, i)
            for col in sections[i]:
                if at[col] == i:
                    d.put(col[0], lv(i), col[1], f"{p['step_block']}[facing={facing},half=bottom]")
    for x, z in sorted(edge):
        y_top = lv_col((x, z))
        if roof:
            for y in range(y_top + 1, y_top + headroom + 1):
                d.put(x, y, z, _opt(p, 'wall_block'))
        else:
            d.put(x, y_top + 1, z, p['parapet_block'])
            d.clear.discard((x, y_top + 1, z))
    supported = [False] * n
    unknown_ground = 0
    for i, row in enumerate(sections):
        under_i = lv(i) - thickness + 1
        for col in row:
            if col in corridor_cols:
                continue
            g = terrain(*col)
            if g is None:
                unknown_ground += 1
                continue
            gap = under_i - 1 - g
            if g > lv(i) + headroom:
                d.fail(col, f'deck is buried under {g - lv(i)} blocks of ground at {list(col)}')
                return 0
            for y in range(lv(i) + 1, g + 1):
                d.clear.add((col[0], y, col[1]))
            if gap <= 0:
                for y in range(g + 1, lv(i) + 1):
                    d.clear.discard((col[0], y, col[1]))
            elif gap <= p['fill_max']:
                for y in range(g + 1, under_i):
                    d.support(col[0], y, col[1], p['fill_block'], override=False)
        centre = spine[i]
        g = terrain(*centre)
        if i in (0, n - 1) or (g is not None and under_i - 1 - g <= p['fill_max']):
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
            under_j = lv(j) - thickness + 1
            for col in sections[j]:
                g = terrain(*col)
                if g is None or under_j - 1 <= g:
                    continue
                for y in range(g + 1, under_j):
                    d.support(col[0], y, col[1], p['pier_block'])
                ok = True
            supported[j] = supported[j] or ok
    run = longest = 0
    for s in supported:
        run = 0 if s else run + 1
        longest = max(longest, run)
    # -- approaches and joins
    if rail:
        for path, profile, pair in zip(paths, profiles, _pairs(rail_ends)):
            _structure_rails(d, path, profile)
            for which, end in enumerate(pair):
                d.joins.append(_rail_landing(d, path, profile, end, which))
        return longest
    for which, (col, nxt) in enumerate(((spine[0], spine[1]), (spine[-1], spine[-2]))):
        out = _axis(col[0] - nxt[0], col[1] - nxt[1])
        end_level = lv(0 if which == 0 else n - 1)
        join = {'at': list(col), 'level': end_level, 'ground_level': t_ends[which],
                'direction': FACING[OPPOSITE[out]], 'approach': 0, 'meets': list(col)}
        if which in closed:
            join['joined'] = True
        elif slope and which != slope['low']:
            # the high end of a stair or ramp meets a deck, a platform or a path: no approach beyond it
            surface = landing_surfaces[which]
            on_platform = surface is not terrain and surface(*col) is not None
            on_path = any(_lands_on(st, c) and math.hypot(c['at'][0] - col[0], c['at'][1] - col[1]) <= 1
                          for c in st['crosses'])
            if st['carrier'] == 'path' and (end_level == t_ends[which] or on_platform or on_path):
                join['target'] = landing_targets[which]
                _audit_landing(d, surface, col, out, 0, end_level, landing_targets[which], join)
            d.inferences.append(f"high end of the {slope['mode']} (level {end_level}) meets nothing in "
                                'this complex: it ends at that level')
        else:
            road = st['carrier'] == 'road' and not slope
            centreline = _continuing_path(st, col, spine[min(3, n - 1)] if which == 0 else spine[max(n - 4, 0)],
                                          p['approach_max'] + 2) if road else None
            target = landing_targets[which] if st['carrier'] == 'path' else (
                _landing_target(terrain, col, out, centreline) if road else None)
            if st['carrier'] == 'road' and target is not None and target - end_level > LANDING_MAX_RISE:
                d.inferences.append(f"the road beyond {list(col)} settles at {target}, {target - end_level} blocks above "
                                    f"the deck ({end_level}): the deck level looks wrong, so no landing target is used")
                target = None
            if target is not None:
                join['target'] = target
            if end_level > t_ends[which] or (target is not None and target > end_level):
                strips, over = None, None
                if d.section and road:
                    width = 2 * d.section.reach(st['id'], hw)
                    over = lambda cell: _over_pavement_route(st['crosses'], p, cell, width)  # noqa: E731
                if d.section and road and d.section.ends:
                    path = centreline or _combined_path(d.section, col, p['approach_max'] + 2)
                    strips = (path, *d.section.approach(st['id'], hw, path, deck_set, p['approach_max']))
                _approach(d, terrain, col, out, end_level, join, target, landing_surfaces[which],
                          centreline if st['carrier'] == 'road' else None, deck_set, strips, over)
            elif st['carrier'] == 'path':
                _audit_landing(d, landing_surfaces[which], col, out, 0, end_level, target, join)
        d.joins.append(join)
    if st['carrier'] == 'road' and not slope and not d.section:
        _close_seams(d, terrain)
    if edge and not roof:
        _tie_rail(d, edge, deck_set, lv_col, at, spine)
    return longest


def _tie_rail(d: _Draft, edge: set, deck_set: set, level, at: dict, spine: list) -> None:
    """Join a rail that steps diagonally into one face-connected line (#635).

    Run last, once the approach strips and the seam closer have placed what they place: a tie
    never goes on a column that already holds a block, out past a road mouth, or where it would
    count as deck for the seam closer. Each tie is a bar standing on one block of deck.
    """
    ends = _end_planes(spine)
    taken = {(x, z) for x, _, z in d.blocks}
    skip = lambda a, c: c in taken or _past_end(c, at[a], ends)  # noqa: E731
    for (x, z), y_top in sorted(_rail_links(edge, deck_set, level, skip).items()):
        d.put(x, y_top, z, d.p['deck_block'], override=False)
        d.put(x, y_top + 1, z, d.p['parapet_block'], override=False)
        d.clear.discard((x, y_top + 1, z))


def _close_seams(d: _Draft, terrain) -> None:
    """Fill one-column gaps between a level road deck and its approach strips (#632).

    The deck follows the centre line and each approach is a strip straight out along an axis, so on
    a diagonal bridge the two leave small wedges at the join. A column with the deck block at the
    same height (within a block) on both sides, in x or in z, takes that surface, with its fill
    below and clearance above, as its neighbours do.
    """
    p = d.p
    top = {}
    for (x, y, z), b in d.blocks.items():
        if b == p['deck_block']:
            top[(x, z)] = max(y, top.get((x, z), y))
    if not top:
        return
    xs, zs = [c[0] for c in top], [c[1] for c in top]
    for x in range(min(xs), max(xs) + 1):
        for z in range(min(zs), max(zs) + 1):
            if (x, z) in top:
                continue
            for a, b in (((x - 1, z), (x + 1, z)), ((x, z - 1), (x, z + 1))):
                if a in top and b in top and abs(top[a] - top[b]) <= 1:
                    y = min(top[a], top[b])
                    g = terrain(x, z)
                    if g is None or (x, y, z) in d.under:
                        break
                    d.put(x, y, z, p['deck_block'])
                    for yy in range(g + 1, y):
                        d.support(x, yy, z, p['fill_block'], override=False)
                    for yy in range(y + 1, y + p['headroom'] + 1):
                        d.clear.add((x, yy, z))
                    for yy in range(y + 1, g + 1):
                        d.clear.add((x, yy, z))
                    top[(x, z)] = y
                    break


def _climb_facing(spine, slope: dict, i: int) -> str:
    """Facing word of the stair at spine column ``i``: the direction the climb continues."""
    order = slope['order']
    p = order.index(i)
    a, b = spine[order[p - 1]], spine[i]
    return FACING[_axis(b[0] - a[0], b[1] - a[1])]


def _near(i, n, spacing):
    yield i
    for off in range(1, spacing):
        for j in (i - off, i + off):
            if 0 <= j < n:
                yield j


LANDING_WINDOW = (6, 14)   # columns beyond a road bridge end whose ground says where the road settles (#636)
LANDING_DIP = 8            # columns beyond the landing checked for a dip (#636)
LANDING_MAX_RISE = 4       # a road settling more than this above the deck says the deck level is wrong (#636)


def _walk(points: list, count: int) -> list:
    """Points one block apart along a polyline from its first point, ``count`` + 1 of them.

    A polyline that ends early is carried on straight along its last heading.
    """
    out = [tuple(points[0])]
    p, remaining = tuple(points[0]), 1.0
    for q in (tuple(v) for v in points[1:]):
        while len(out) <= count:
            d = math.dist(p, q)
            if d < 1e-9:
                break
            if d >= remaining:
                f = remaining / d
                p = (p[0] + (q[0] - p[0]) * f, p[1] + (q[1] - p[1]) * f)
                out.append(p)
                remaining = 1.0
            else:
                remaining -= d
                p = q
                break
    if len(out) > 1:
        ux, uz = out[-1][0] - out[-2][0], out[-1][1] - out[-2][1]
        while len(out) <= count:
            out.append((out[-1][0] + ux, out[-1][1] + uz))
    return out[:count + 1]


def _continuing_path(st: dict, col, nxt, reach: int) -> list | None:
    """Centreline of the road this bridge carries on into past the end at ``col``, from ``col`` outward.

    The crossed road that ``_continues`` and meets this end, cut at the crossing and taken in the
    direction leading away from the deck (#639). None when no such road is recorded, or it turns back.
    """
    out_x, out_z = col[0] - nxt[0], col[1] - nxt[1]
    size = math.hypot(out_x, out_z) or 1.0
    best = None
    for c in st['crosses']:
        pts = [tuple(q) for q in c.get('points') or ()]
        if len(pts) < 2 or not _continues(st, c) or math.hypot(c['at'][0] - col[0], c['at'][1] - col[1]) > 2.5:
            continue
        at = tuple(c['at'])
        j = min(range(len(pts) - 1), key=lambda k: cellmath.segment_distance(at, pts[k], pts[k + 1]))
        for side in ([at] + pts[j + 1:], [at] + pts[:j + 1][::-1]):
            step = next(((q[0] - side[0][0], q[1] - side[0][1]) for q in side[1:] if math.dist(q, side[0]) > 0.5), None)
            if step is None:
                continue
            along = (step[0] * out_x + step[1] * out_z) / ((math.hypot(*step) or 1.0) * size)
            if along > 0.3 and (best is None or along > best[0]):
                best = (along, side)
    if best is None:
        return None
    return _walk([(float(col[0]), float(col[1]))] + best[1], reach)


def _ray(col, out, centreline):
    """Column ``k`` blocks out from a bridge end: along the road it continues into, else along its axis."""
    if centreline is not None:
        last = len(centreline) - 1
        return lambda k: (math.floor(centreline[min(k, last)][0]), math.floor(centreline[min(k, last)][1]))
    dx, dz = DIRS[out]
    return lambda k: (col[0] + dx * k, col[1] + dz * k)


def _landing_target(terrain, col, out, centreline=None) -> int | None:
    """Level a continuing road/path settles at: median surface over a window past the abutment.

    Ground right at an abutment is often a cutting, an embankment toe or a bare-earth artefact, so it
    is not where the road runs; a few columns out it is. None when too little ground is known.
    """
    cell = _ray(col, out, centreline)
    known = sorted(g for i in range(LANDING_WINDOW[0], LANDING_WINDOW[1] + 1) if (g := terrain(*cell(i))) is not None)
    return known[len(known) // 2] if len(known) >= 3 else None


def _audit_landing(d: _Draft, terrain, col, out, i, y, target, join, *, continuation=None, centreline=None,
                   continuing=True) -> None:
    """Record the step and any dip where an approach meets the ground, and say so when they are bad (#636)."""
    cell = _ray(col, out, centreline)
    ground_i = i
    if d.st['carrier'] in ('path', 'rail') and terrain(*cell(i + 1)) is not None:
        ground_i += 1  # the landing block replaces its own ground; audit the first untouched column
    here = terrain(*cell(ground_i))
    ground_at = list(cell(ground_i))
    ahead = [(k, g) for k in range(i + 1, i + 1 + LANDING_DIP) if (g := terrain(*cell(k))) is not None]
    ahead = [(list(cell(k)), g) for k, g in ahead]
    if continuation is not None:
        ground_at, here = list(continuation[0][0]), continuation[0][1]
        ahead = [(list(c), g) for c, g in continuation[1:1 + LANDING_DIP]]
    step = y - here if here is not None else None
    lowest = min(ahead, key=lambda row: row[1]) if ahead else None
    reference = min(y, target) if d.st['carrier'] == 'path' and target is not None else y
    dip = max(0, reference - lowest[1]) if lowest else 0
    at = list(cell(i))
    dip_at = lowest[0] if dip else None
    join['landing'] = {'target': target, 'surface': y, 'ground': here, 'step': step, 'dip': dip,
                       'at': at, 'ground_at': ground_at, 'dip_at': dip_at}
    line = (f"landing at {at}: surface {y} meets ground {here} at {ground_at} (column {ground_i})"
            + (f', target surface {target}' if target is not None else '')
            + (', laid along the road it continues into' if centreline is not None and continuing else ''))
    block = d.blocks.get((at[0], y, at[1]), '').split('[', 1)[0]
    # Full path landing blocks must be flush; a stair/slab may finish a one-block step.
    accept_step = 0 if d.st['carrier'] == 'rail' or (
        d.st['carrier'] == 'path' and not block.endswith(('_stairs', '_slab'))) else 1
    if step is not None and abs(step) > accept_step:
        line += f'; JOIN AUDIT: a {abs(step)} block step at {ground_at}'
    if dip > 1:
        line += f'; JOIN AUDIT: the ground dips {dip} blocks at {dip_at} within {LANDING_DIP} columns beyond'
    d.inferences.append(line)


def _road_rows(centreline: list, hw: int, deck, last: int) -> dict:
    """Landing strip cells by row: each column of the road's footprint belongs to the row at its own position along it.

    ``line_cells`` caps each segment with a half circle, so claiming a row's cells by distance from its
    one-block segment would take the next rows' cells early and hold them at the wrong level (#639).
    Row 1 also takes the cells beside the deck's end; cells already under the deck are left to it.
    """
    rows: dict = {}
    top_row = min(last, len(centreline) - 1)
    for q, (_, along) in line_cells(centreline[:top_row + 1], hw + 0.5).items():
        if q not in deck:
            rows.setdefault(max(1, min(top_row, int(along + 0.5))), []).append(q)
    return {i: sorted(cells) for i, cells in rows.items()}


def _end_stair(d: _Draft, terrain, col, out, c, y, hw: int) -> None:
    """One last rising stair row, where the ground stays one block above a flat path landing (#759).

    A path landing must be flush, so the step up is taken on a stair set into that higher ground.
    """
    p = d.p
    for k in range(-hw, hw + 1):
        x, z = c[0] + _across(out, k)[0], c[1] + _across(out, k)[1]
        g = terrain(x, z)
        if g is None:
            d.fail((x, z), f'no terrain along the approach at {[x, z]}')
            return
        d.put(x, y, z, f"{p['step_block']}[facing={FACING[out]},half=bottom]")
        for yy in range(g + 1, y):
            d.support(x, yy, z, p['fill_block'], override=False)
        for yy in range(y + 1, max(y + p['headroom'], g) + 1):
            d.clear.add((x, yy, z))


def _approach(d: _Draft, terrain, col, out, top, join, target=None, landing_surface=None,
              centreline=None, deck=frozenset(), strips=None, over=None) -> None:
    """Stairs or ramp from the deck end to the ground, appended to ``d``.

    With a ``target`` (the continuing path/platform or road level) the approach runs from the deck end
    to that level, up or down, and then stays level until the ground meets it, so it never dips
    into a cutting and climbs out (#636). Path stairs end with a full deck block at the target
    (#638). Past a platform edge, ground at exactly the target level can receive the landing;
    the fallback is reported and the ground beyond is audited (#649).
    Without a target the approach descends to the ground under the strip.
    With a ``centreline`` (the road the bridge continues into) the strip is swept along it, as wide as
    the road, so the join meets the road's own line; without one it is the squared strip along the
    world axis, which is right where there is nothing to align with (#639).
    ``strips`` is ``(path, rows, cells)`` of :meth:`bridge_parts.CombinedDeck.approach`: the approach
    of a combined deck is swept along ``path`` with the same strips as the deck. Columns ``over``
    selects stand above a crossed route: nothing is filled under them, and their edges are guarded.
    """
    p = d.p
    hw = p['half_width']
    kind = p['approach']
    path = d.st['carrier'] == 'path'
    landing_surface = landing_surface or terrain
    if kind == 'none':
        step = top - join['ground_level']
        if step > p['accept_step']:
            d.fail(col, f"deck end is {step} blocks above the ground at {list(col)} and the recipe has no "
                        f"approach (accept_step {p['accept_step']})")
        return
    sweep, cells = centreline, {}
    if strips:
        sweep, rows, cells = strips
    else:
        rows = _road_rows(centreline, hw, deck, p['approach_max']) if centreline is not None else None
    cell = _ray(col, out, sweep)
    prev = top
    rising = kind != 'stairs' and target is not None and target > top
    rising_stairs = path and kind == 'stairs' and target is not None and target > top
    ground = None
    for i in range(1, p['approach_max'] + 1):
        c = cell(i)
        ground = terrain(*c)
        if ground is None:
            d.fail(c, f'no terrain along the approach at {list(c)}')
            return
        if kind == 'stairs':
            y = top - (i - 1)
            if path and target is not None:
                y = min(target, top + i) if rising_stairs else max(y, target)
        elif rising:
            y = min(target, top + (i - 1) // p['ramp_run'])
            if ground == y + 1 and ground <= target and ground <= prev + 1:
                y = ground      # a road one block above the ramp is met with a one block rise, like any ramp step
        else:
            y = top - (i - 1) // p['ramp_run']
            if target is not None:
                y = max(y, target)
        prev = y
        landing = path and target is not None and y == target and (
            not rising_stairs or i > target - top)
        stair = kind == 'stairs' and not landing
        row = ([(c[0] + _across(out, k)[0], c[1] + _across(out, k)[1]) for k in range(-hw, hw + 1)]
               if sweep is None else rows.get(i, []))
        for x, z in row:
            g = terrain(x, z)
            if g is None:
                d.fail((x, z), f'no terrain along the approach at {[x, z]}')
                return
            if stair:
                facing = FACING[out if rising_stairs else OPPOSITE[out]]
                d.put(x, y, z, f"{p['step_block']}[facing={facing},half=bottom]")
            else:
                part = cells.get((x, z))
                d.put(x, y, z, (part.block if part else None) or p['deck_block'])
            crossed = over is not None and over((x, z))
            if (x, z) in cells:
                d.columns[(x, z)] = {**_column_record(cells[(x, z)], y, False), **({'guard': True} if crossed else {})}
            for yy in range(g + 1, y):
                if crossed:
                    d.under.add((x, yy, z))
                else:
                    d.support(x, yy, z, p['fill_block'], override=False)
            for yy in range(y + 1, y + p['headroom'] + 1):
                d.clear.add((x, yy, z))
            for yy in range(y + 1, g + 1):
                d.clear.add((x, yy, z))
        join['approach'], join['meets'] = i, list(c)
        if centreline is not None:
            join['aligned'] = True
        on_surface = not path or landing_surface(*c) is not None
        level_ground = path and target is not None and ground == target
        # the ramp stops where the ground meets it, rising or not: it never cuts a trench through
        # ground already above it, and the audit names any step left there
        if y <= ground + (1 if kind == 'stairs' and not path else 0) and (
                not path or target is None or landing) and (on_surface or level_ground):
            if target is not None:
                audit_surface = landing_surface
                if not on_surface:
                    audit_surface = terrain
                    d.fallback('platform approach lands on ground',
                               f'no platform at {list(c)}; ground meets platform target {target} exactly '
                               'and receives the full landing')
                if path and on_surface and kind == 'stairs' and landing_surface is terrain \
                        and all(terrain(*cell(i + k)) == y + 1 for k in (1, 2)):
                    y, i = y + 1, i + 1
                    _end_stair(d, terrain, col, out, cell(i), y, hw)
                    join['approach'], join['meets'] = i, list(cell(i))
                _audit_landing(d, audit_surface, col, out, i, y, target, join, centreline=sweep,
                               continuing=centreline is not None)
                if not on_surface:
                    d.inferences[-1] += '; platform ends before the landing: ground at the same level is used'
            return
    if path and landing_surface is not terrain:
        d.fail(c, f"approach from {list(col)} cannot land on platform target {target} "
                  f"within {p['approach_max']} columns")
        return
    if rising:
        d.fail(c, f"approach from {list(col)} still {target - y} blocks short of the road level {target} "
                  f"after {p['approach_max']} columns")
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
        level, paths = _rail_level(d, rail_ends)
        if d.failed:
            return
        pairs = _pairs(rail_ends)
        ordered = pairs
        if len(pairs) == 1:
            path, ends = _bore_rail_path(cols, pairs[0])
            paths, ordered = [path], [ends]
        for path, ends, pair in zip(paths, ordered, pairs):
            if not _meets_joins(path, *ends):
                d.fail(pair[0]['at'], 'rail join direction disagrees with the structure path')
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
    heights = t.copy()
    for i in interior:
        heights[i] = terrain.cover_at(*cols[i])
    surface = {i for i in interior if heights[i] > t[i]}
    ceiling = lambda f: f + head + 1  # noqa: E731
    while True:
        if rail:
            f = floors
        else:
            f = _profile(cols, heights, interior, p, cover, ceiling, surface)
        # Even a reduced-cover passage must leave the classified covering block untouched.
        bad = [i for i in interior if heights[i] - ceiling(f[i]) < max(cover, int(i in surface))]
        pinned_ok = rail or (f[0] == t[0] and f[-1] == t[-1])
        if not bad and pinned_ok:
            break
        if cover == 0:
            where = cols[bad[0]] if bad else cols[0]
            d.fail(where, f"bore cannot be given usable terrain or classified lidar surface cover at {list(where)} "
                          f"within a slope of 1 in {p['run_per_rise']}"
                   if not rail else f'recorded rail join level leaves no cover at {list(where)}')
            return
        d.fallback('cover reduced', f'cannot reach {cover} blocks of cover; trying {cover - 1}')
        cover -= 1
    d.level = {'floor_start': f[0], 'floor_end': f[-1], 'source': source, 'cover': cover,
               'status': st['height']['status']}
    passage = any(t[i] - ceiling(f[i]) < cover for i in interior)
    d.level['form'] = ('ground-level passage' if passage else
                       'culvert' if d.recipe == CULVERT else 'cut-and-cover')
    d.level['cover_source'] = 'lidar surface' if passage else 'terrain'
    if passage:
        d.inferences.append('ground-level lined passage through a building, vegetation or embankment '
                            'is inferred from classified lidar surface cover; covering blocks are retained')
    if rail:
        d.level['rail'] = f[0] + 1
    if not rail:
        d.inferences.append('bore level is inferred from portal ground: lidar cannot see a bore')
    # a diagonal bore has one-cell holes between its sections unless they are closed (#762)
    secs = _sections(cols, iw + 1, close=True)
    rail_cols = {c for path in paths for c in path[1:-1]} if rail else set()
    # no wall stands on a track, at a recorded end or on the line running up to it
    line_cols = set(rail_cols)
    if rail:
        for path, ends in zip(paths, ordered):
            for col, e in zip((path[0], path[-1]), ends):
                dx, dz = cellmath.FACING[e['direction']]
                line_cols |= {col, (col[0] - dx, col[1] - dz)}
        d.line_rails = _line_rails(cols, ordered, paths)
        line_cols |= {(x, z) for x, _y, z in d.line_rails}
    footprint = {c for row in secs for c in row}
    # per section, the columns excavated and the columns walled; no lining stands on a rail column:
    # at a bend one section's wall crosses another's track
    parts = []
    for row in secs:
        inner = row[1:-1] if len(row) > 2 else row
        edges = (row[0], row[-1]) if len(row) > 2 else ()
        parts.append(([*inner, *(c for c in edges if c in rail_cols)],
                      [c for c in edges if c not in rail_cols]))
    interiors = {c for inner, _edges in parts for c in inner}
    # the heights some section excavates in each column
    air: dict = {}
    for (inner, _edges), fl in zip(parts, f):
        for c in inner:
            air.setdefault(c, set()).update(range(fl + 1, fl + head + 1))
    loose = rail_cols - interiors
    mouths = _end_planes(cols)

    def interior(x, z, fl, top_y, covered):
        d.put(x, fl, z, p['deck_block'])
        d.bore.add((x, fl, z))
        for y in range(fl + 1, fl + head + 1):
            d.clear.add((x, y, z))
            d.bore.add((x, y, z))
        # on a slope a lower section's roof would stand in a higher section's air
        if covered and top_y not in air.get((x, z), ()):
            d.put(x, top_y, z, p['lining_block'])
        if st['carrier'] == 'water':
            d.put(x, fl + 1, z, p['water_block'])
            d.clear.discard((x, fl + 1, z))

    def wall(x, z, fl, top_y, covered, ground, keep=()):
        hi = top_y if covered or ground is None else min(top_y, ground)
        for y in range(fl, hi + 1):
            if y not in keep:
                d.put(x, y, z, p['lining_block'], override=not keep)

    for i, (inner, edges) in enumerate(parts):
        fl, top_y = f[i], ceiling(f[i])
        height = terrain.cover_at(*cols[i])
        covered = height is not None and height >= top_y
        for x, z in inner:
            interior(x, z, fl, top_y, covered)
        for c in edges:
            # inside another section's interior only the courses outside its air stand: the roof,
            # and on a slope the floor and roof steps (#766, #772)
            if c in interiors:
                wall(*c, fl, top_y, covered, t[i], keep=air[c])
            elif c not in line_cols:
                wall(*c, fl, top_y, covered, t[i])
        # the edge columns of a diagonal bore only meet at their corners, so every face of the
        # floor is walled too, above floor level: the abutting line's gravel bed lies beside its end
        # rail (#772)
        for n in sorted({n for c in inner for n in _neighbours(c)} - interiors - loose - line_cols):
            if not _past_end(n, i, mouths):
                wall(*n, fl, top_y, covered, t[i], keep={fl})
    # a track that leaves the interior (an end beside the centre line, or a parallel track that
    # runs straight where the way bends or lies far from it) gets a walled passage of its own (#766)
    if rail:
        fl, top_y = level, ceiling(level)
        for x, z in sorted(loose - footprint):
            height = terrain.cover_at(x, z)
            interior(x, z, fl, top_y, height is not None and height >= top_y)
        for x, z in sorted({n for c in loose for n in _neighbours(c)} - footprint - line_cols):
            height = terrain.cover_at(x, z)
            wall(x, z, fl, top_y, height is not None and height >= top_y, terrain(x, z))
    if rail:
        # the line keeps its own rails and the formation under them
        for x, y, z in d.line_rails:
            d.clear.discard((x, y, z))
            d.blocks.pop((x, y, z), None)
            d.blocks.pop((x, y - 1, z), None)
        for path, pair in zip(paths, pairs):
            _structure_rails(d, path, level)
            for e in pair:
                d.joins.append({'at': list(e['at']), 'level': e['level'], 'direction': e['direction'],
                                'track_index': e['track_index'], 'source': 'recorded rail end'})
    else:
        for which, (col, nxt) in enumerate(((cols[0], cols[1]), (cols[-1], cols[-2]))):
            out = _axis(col[0] - nxt[0], col[1] - nxt[1])
            d.joins.append({'at': list(col), 'level': f[0 if which == 0 else -1],
                            'direction': FACING[OPPOSITE[out]], 'ground_level': t[0 if which == 0 else -1],
                            'approach': 0, 'meets': list(col)})


def _profile(cols, t, interior, p, cover, ceiling, surface=()) -> list:
    """Floor levels: straight between the portals, lowered to reach cover within the slope."""
    n = len(cols)
    f0, f1 = t[0], t[-1]
    head = p['headroom']
    rate = 1.0 / p['run_per_rise']
    f = [f0 + (f1 - f0) * i / (n - 1) for i in range(n)]
    for i in interior:
        f[i] = min(f[i], t[i] - max(cover, int(i in surface)) - head - 1)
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


def _legs_clash(d: '_Draft') -> bool:
    return any('switchback legs are closer' in f['conflict'] for f in d.failures)


ROAD_SURFACES = ('tarmac', 'paving', 'brick')
MAX_ROAD_HALF_WIDTH = 6


def _continues(st: dict, c: dict) -> bool:
    """Whether crossed road ``c`` is this road carrying on past an end of the bridge.

    A crossed road that meets an end of the member and shares its ``ref`` or ``name`` is the same road
    continuing at ground level, not a route passing under the deck.
    """
    if st['carrier'] != 'road' or c['carrier'] != 'road' or c['layer'] >= st['layer']:
        return False
    tags = st.get('tags') or {}
    same = any(c.get(k) and c[k] == tags.get(k) for k in ('ref', 'name'))
    near = any(math.hypot(c['at'][0] - e[0], c['at'][1] - e[1]) <= 1.5 for e in (st['start'], st['end']))
    return same and near


def _road_defaults(st: dict, recipe: str):
    """Deck surface and width for a road-carrying bridge, taken from the road itself (#629).

    The deck uses the block the ground layer paints that road with (``surface`` through
    :data:`ground_sources.SURFACE_KIND`, tarmac when untagged or unmapped) and is as wide as the road: the widest of
    its own carriageway and the roads it continues into. Both sit under explicit parameters.

    @returns: ``(parameter defaults, [(parameter, inference line)])``
    """
    if st['carrier'] != 'road' or st['kind'] != 'bridge' or recipe not in (BEAM_BRIDGE, VIADUCT):
        return {}, []
    tags = st.get('tags') or {}
    out, notes = {}, []
    kind = SURFACE_KIND.get(tags.get('surface') or '', 'tarmac')
    if kind in ROAD_SURFACES:
        out['deck_block'] = 'minecraft:' + GROUND_MATERIAL[kind]
        notes.append(('deck_block', f"deck surface {out['deck_block']} matches the road ({kind}, "
                      + (f"surface={tags['surface']}" if tags.get('surface') else 'no surface tag, painted as tarmac')
                      + ')'))
    if tags.get('highway'):
        wide, source = se.road_carriageway(tags), 'its own lanes and width'
        for c in st['crosses']:
            if _continues(st, c) and c.get('width') and c['width'] > wide:
                wide, source = c['width'], f"the road it continues into (way {c['osm_id']})"
        half = min(MAX_ROAD_HALF_WIDTH, max(1, math.ceil((wide - 1) / 2)))
        out['half_width'] = half
        notes.append(('half_width', f'deck {2 * half + 1} columns wide for a {wide:g} block carriageway, from {source}'))
    return out, notes


def plan_member(structure, terrain, *, recipe=None, params=None, rail_ends=None,
                levels=None, floor=None, closed=(), ceiling=None, material_hint=None, joined_levels=None,
                section=None) -> dict:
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
    @param joined_levels: inferred ``start_level`` / ``end_level`` from complex neighbours; unlike
        explicit stair anchors these may describe a level landing
    @param section: :class:`bridge_parts.CombinedDeck` of a road bridge with pavements; its plan
        then holds ``_columns`` for :func:`plan_structures` to share out, and no edges
    @param material_hint: ``{block parameter: block id}`` read from the evidence frames; it sits
        under ``params`` and above the defaults, and the plan records it
    @returns: the member plan (see the module docstring); its joins carry no ``cell``, which
        :func:`plan_structures` adds
    """
    st = se.to_dict(structure) if is_dataclass(structure) else structure
    terr = terrain if isinstance(terrain, Terrain) else Terrain(terrain)
    name = recipe_name(st, recipe)
    hint = split_material_hint(material_hint)
    derived, derived_notes = _road_defaults(st, name)
    explicit = set(params or ()) | set(hint)
    kept = [(key, text) for key, text in derived_notes if key not in explicit]
    p = resolve_params(name, st['carrier'], {**derived, **hint, **(params or {})})

    def fresh(q):
        draft = _Draft(st, name, q)
        draft.hint = hint
        draft.joined_levels = joined_levels or {}
        draft.section = section
        # a width note is dropped once a hairpin has narrowed the deck: the fallback says the real width
        draft.inferences.extend(t for (k, t) in kept if not (k == 'half_width' and q['half_width'] != derived.get('half_width')))
        return draft

    d = fresh(p)
    if st['kind'] == 'tunnel':
        _plan_tunnel(d, terr.for_tunnel(), rail_ends)
    else:
        thickness = p['deck_thickness']
        longest = _plan_bridge(d, terr, rail_ends, levels or {}, floor, thickness, closed, ceiling)
        narrowed = None
        while _legs_clash(d) and p['half_width'] > 0 and 'half_width' not in (params or {}):
            # a hairpin whose legs are nearer than the deck is built narrower, and says so
            p = {**p, 'half_width': p['half_width'] - 1}
            d = fresh(p)
            narrowed = ('the switchback legs are closer than the deck width: '
                        f"half_width {p['half_width']} ({2 * p['half_width'] + 1} columns wide)")
            d.fallback('deck narrowed', narrowed)
            longest = _plan_bridge(d, terr, rail_ends, levels or {}, floor, thickness, closed, ceiling)
        long_span = longest > SPAN_LIMIT * p['max_span'] and not d.failed
        if long_span:
            d.fail(st['start'], f"unsupported span of {longest} columns exceeds {SPAN_LIMIT} x max_span "
                                f"({p['max_span']}) even with a thickened deck: set pier_spacing or add supports")
        elif longest > p['max_span'] and not d.failed:
            thickness += 1
            d = fresh(p)
            d.fallback('deck thickened', f"unsupported span of {longest} columns exceeds max_span "
                                         f"{p['max_span']}; deck is {thickness} blocks deep")
            if narrowed:
                d.fallback('deck narrowed', narrowed)
            _plan_bridge(d, terr, rail_ends, levels or {}, floor, thickness, closed, ceiling)
        if name == BEAM_BRIDGE and (d.approach_exhausted or long_span):
            reason = (f"approach exceeds {p['approach_max']} columns" if d.approach_exhausted else
                      f"unsupported span of {longest} columns exceeds {SPAN_LIMIT} x max_span ({p['max_span']})")
            result = plan_member(st, terr, recipe=VIADUCT, params=params, rail_ends=rail_ends,
                                 levels=levels, floor=floor, closed=closed, ceiling=ceiling,
                                 material_hint=hint, joined_levels=joined_levels, section=section)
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
    out = {
        'id': st['id'], 'osm_id': st['osm_id'], 'kind': st['kind'], 'form': st['form'],
        'carrier': st['carrier'], 'layer': st['layer'], 'recipe': d.recipe,
        'status': 'failed' if d.failed else 'planned', 'split_out': False,
        'level': d.level, 'joins': d.joins,
        'blocks': [[x, y, z, b] for (x, y, z), b in sorted(d.blocks.items())],
        'clear': [list(c) for c in sorted(clear)],
        'clear_under': [list(c) for c in sorted(under)],
        'supports': [list(c) for c in sorted(pos for pos, block in d.supports.items() if d.blocks.get(pos) == block)],
        'fallbacks': d.fallbacks, 'inferences': d.inferences, 'failures': d.failures,
        'params': {k: d.p[k] for k in sorted(d.p)},
    }
    if d.hint:
        out['material_hint'] = dict(sorted(d.hint.items()))
    if d.bore and not d.failed:
        out['bore'] = [list(c) for c in sorted(d.bore)]
    if d.line_rails and not d.failed:
        out['_line_rails'] = sorted(d.line_rails)
    if d.section and not d.failed:
        out['_columns'] = d.columns
    return out


# ---------------------------------------------------------------- complexes


def _member(item) -> dict:
    if isinstance(item, dict) and 'structure' in item:
        raw = item['structure']
        out = {'recipe': item.get('recipe'), 'params': item.get('params') or {},
               'split_out': bool(item.get('split_out')),
               'material_hint': split_material_hint(item.get('material_hint'))}
    else:
        raw, out = item, {'recipe': None, 'params': {}, 'split_out': False, 'material_hint': {}}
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


def _firm(plan: dict, pins) -> bool:
    """Whether a member's level is evidence or fixed (measured, recorded, pinned) and so must not move."""
    return (plan['id'] in pins or (not plan['level'].get('mode')
                                   and plan['level'].get('source') in (se.MEASURED, se.INFERRED,
                                                                      'rail join', 'level params')))


def _fit_ramps(plans, structures, joins, fits, nofit, pins) -> bool:
    """Fit a ramp or untagged stair joined at both ends to the levels of its neighbours.

    A member whose two ends meet other members is anchored (``start_level`` / ``end_level``) at the
    neighbours' end levels. Ramps need a firm neighbour; unconstrained stairs may also fit ordinary
    decks or evidenced flights, including a level landing. Returns whether any anchor changed.
    """
    ends = {}
    for a, b, kind, met in joins:
        if kind == 'route':
            ends.setdefault((a, met[0]), []).append((b, met[1]))
            ends.setdefault((b, met[1]), []).append((a, met[0]))
    changed = False
    for mid, plan in sorted(plans.items()):
        mode = plan['level'].get('mode')
        tags = structures[mid].get('tags') or {}
        if (plan['status'] != 'planned' or mid in nofit or mode is None
                or (mode == 'steps' and ('step_count' in tags or 'incline' in tags))
                or any(plan['params'].get(k) is not None for k in ('start_level', 'end_level'))
                or (mid, 0) not in ends or (mid, 1) not in ends):
            continue
        near = [ends[(mid, 0)], ends[(mid, 1)]]
        neighbours = [n for group in near for n, _e in group]
        if any(plans[n]['status'] != 'planned' for n in neighbours):
            continue
        if not any(_firm(plans[n], pins) for n in neighbours):
            # An unconstrained neighbour's default rise is no evidence for another stair.
            if mode != 'steps' or any(plans[n]['level'].get('mode') and not (
                    (structures[n].get('tags') or {}).get('step_count')
                    or _incline_up((structures[n].get('tags') or {}).get('incline')) is not None
                    or any(plans[n]['params'].get(k) is not None for k in ('start_level', 'end_level')))
                    for n in neighbours):
                continue
        want = {key: max(_end_level(plans[n], end) for n, end in group)
                for key, group in zip(('start_level', 'end_level'), near)}
        if fits.get(mid) != want:
            fits[mid] = want
            changed = True
    return changed


# ---------------------------------------------------------------- pavements (ADR 009, bridge parts)

# How well a deck height is known: a better one sets the combined level, and the host wins a tie.
_HEIGHT_RANK = {se.MEASURED: 2, se.INFERRED: 1}
# Crossing points of one way this close, recorded by different members, are one passage under the deck.
_SAME_PASSAGE = 48


class _Combination:
    """The road members that share a cross-section with their pavements, and those pavements."""

    def __init__(self, items: list, pavements: dict, params):
        self.items = {m['structure']['id']: m for m in items}
        records = {i: m['structure'] for i, m in self.items.items()}
        self.decks = bridge_parts.decks_for(records, pavements)
        self.explicit = {i: {**m['material_hint'], **(params or {}), **m['params']} for i, m in self.items.items()}
        self.pavements: dict = {}  # footway id -> (host ids, strip or None)
        for foot, ways in sorted(pavements.items()):
            if foot not in records:
                continue
            named = {'structure-' + str(w) for w in ways}
            deck = next((self.decks[h] for h in sorted(named) if h in self.decks), None)
            if deck is None:
                continue
            strip = deck.add(records[foot], self.explicit[foot].get('deck_block'))
            hosts = sorted(h for h in deck.spans if strip is None or h in strip.hosts)
            self.pavements[foot] = (hosts, strip)
        self.notes = {host: [] for host in self.decks}
        self.edge_blocks: set = set()
        self.records = {host: self._record(host, records) for host in self.decks}

    def beside(self, host: str) -> list:
        """Ids of the pavement members running beside a road member."""
        return [f for f, (hosts, strip) in self.pavements.items() if strip and host in hosts]

    def _record(self, host: str, records: dict) -> dict:
        """The host's evidence with the combined deck height and every member's crossed routes."""
        st = records[host]

        def rank(height):
            return _HEIGHT_RANK.get(height['status'], 0) if height.get('top') is not None else 0

        out = {**st, 'crosses': [dict(c) for c in st['crosses']]}
        for foot in self.beside(host):
            other = records[foot]
            if rank(other['height']) > rank(out['height']):
                out['height'] = other['height']
                self.notes[host] = [f"deck height ({other['height']['status']} {other['height']['top']}) is taken "
                                    f"from pavement way {other['osm_id']}: it is better known than the road's"]
            for c in other['crosses']:
                if _lands_on(other, c) or c.get('structure_id') in self.decks or c.get('structure_id') in self.pavements:
                    continue
                same = min((o for o in out['crosses'] if (o['carrier'], o['osm_id']) == (c['carrier'], c['osm_id'])
                            and math.dist(o['at'], c['at']) <= _SAME_PASSAGE),
                           key=lambda o: math.dist(o['at'], c['at']), default=None)
                if same is None:
                    out['crosses'].append({**c, 'across': [c['at']]})
                elif not _continues(st, same):
                    same['across'] = [*same.get('across', [same['at']]), c['at']]
        run = (st['end'][0] - st['start'][0], st['end'][1] - st['start'][1])
        for c in out['crosses']:
            if 'across' in c:  # from one side of the road to the other
                c['across'] = sorted((tuple(p) for p in c['across']), key=lambda p: run[0] * p[1] - run[1] * p[0])
        return out


def _pavement_plans(plans: dict, comb: _Combination, terrain: Terrain) -> None:
    """Share the combined decks out: each pavement member takes its strip and its footway connections.

    Supports stay with the road member that holds the column: pavements add none.
    """
    taken = {f: {'blocks': [], 'clear': [], 'clear_under': [], '_columns': {}} for f in comb.pavements}
    for host in sorted(comb.decks):
        plan = plans[host]
        columns = plan.get('_columns', {})
        moved = {col: info['owner'] for col, info in columns.items() if info['owner'] != host}
        supports = {tuple(s) for s in plan['supports']}
        for key in ('blocks', 'clear', 'clear_under'):
            kept = []
            for row in plan[key]:
                owner = moved.get((row[0], row[2]))
                if owner is None or (row[0], row[1], row[2]) in supports:
                    kept.append(row)
                else:
                    taken[owner][key].append(row)
            plan[key] = kept
        for col, owner in moved.items():
            taken[owner]['_columns'][col] = columns.pop(col)
    surface = {col: info['y'] for host in comb.decks for col, info in plans[host].get('_columns', {}).items()}
    for part in taken.values():
        surface.update((col, info['y']) for col, info in part['_columns'].items())
    crosses = [c for host in sorted(comb.decks) for c in comb.records[host]['crosses']]
    for foot, (hosts, strip) in comb.pavements.items():
        m = comb.items[foot]
        st, part = m['structure'], taken[foot]
        d = _Draft(st, recipe_name(st, m['recipe']), None)
        d.p = resolve_params(d.recipe, st['carrier'], comb.explicit[foot])
        d.hint = m['material_hint']
        bad = [h for h in hosts if plans[h]['status'] != 'planned']
        if strip is None:
            d.fail(st['start'], 'no part of the footway runs beside the road bridge, so it cannot be its pavement')
        elif bad:
            d.fail(st['start'], f"its road bridge ({', '.join(bad)}) cannot be planned")
        elif not part['_columns']:
            d.fail(st['start'], 'the road bridge deck leaves it no pavement column')
        if not d.failed:
            host = max(hosts, key=lambda h: sum(i['host'] == h for i in part['_columns'].values()))
            _connect(d, plans[host], part, surface, comb.decks[host], strip, terrain, crosses)
        plan = _finish(d)
        if not d.failed:
            level = plans[host]['level']
            plan['level'] = {k: level[k] for k in ('top', 'underside', 'source', 'status')}
            plan['blocks'] = sorted(part['blocks'])
            plan['clear'] = sorted(part['clear'])
            plan['clear_under'] = sorted(part['clear_under'])
            plan['_columns'] = part['_columns']
            plan['joins'] = _footway_joins(st, surface, terrain)
            way = '+'.join(h.removeprefix('structure-') for h in hosts)
            plan['inferences'].append(
                f"pavement of way {way}: a {strip.part} strip of {strip.block} out to column "
                f"{max(comb.decks[h].outer(strip, plans[h]['params']['half_width']) for h in hosts)} "
                "from the road centreline, flush with the road; its own footbridge recipe is not built")
        plans[foot] = plan
    for host, notes in comb.notes.items():
        plans[host]['inferences'].extend(notes)


def _connect(d: _Draft, host: dict, part: dict, surface: dict, deck, strip, terrain: Terrain,
             crosses: list) -> None:
    """Pave on from the strip to each mapped footway end that the deck and approaches do not reach.

    Past the end of the road the strip carries straight on; a line of paving reaches an end off it.
    The paving stays at the strip's level until it is over every crossed route, with nothing filled
    under it there, then steps a block a column to the ground at the footway end.
    """
    st = d.st
    p = host['params']
    headroom, thickness = p['headroom'], p['deck_thickness']
    half = max(1, int((pavement_members.positive_number((st.get('tags') or {}).get('width'),
                                                        pavement_members.FOOT_WIDTH) - 1) // 2))
    for end in _ends(st):
        if end in surface:
            continue
        near = min(part['_columns'], key=lambda c: ((c[0] - end[0]) ** 2 + (c[1] - end[1]) ** 2, c))
        line = _line(near, end)
        if len(line) - 1 > p['approach_max']:
            d.fail(end, f'the footway end {list(end)} is {len(line) - 1} columns beyond the pavement')
            return
        straight = deck.beyond(strip, p['half_width'], end)
        if straight:
            origin, heading, blocks = straight
        else:
            length = math.dist(near, end) or 1.0
            origin, heading, blocks = near, ((end[0] - near[0]) / length, (end[1] - near[1]) / length), {}

        def along(col):
            return (col[0] - origin[0]) * heading[0] + (col[1] - origin[1]) * heading[1]

        reach = along(end)
        cells = sorted({c for q in line for c in _dilate(q, half)} | set(blocks))
        cells = [c for c in cells if c not in surface and along(c) <= reach + 0.5]
        crossed = {c for c in cells if _over_pavement_route(crosses, p, c)}
        flat = max((along(c) for c in crossed), default=0.0)
        start, begun = surface[near], max(flat, along(near))
        ground = terrain(*end)
        target = start if ground is None else ground

        def level(col):
            run, left = int(max(0.0, along(col) - begun)), int(max(0.0, reach - along(col)))
            y = target - max(-left, min(left, target - start))
            return max(start - run, min(start + run, y))

        for x, z in cells:
            y, g = level((x, z)), terrain(x, z)
            surface[(x, z)] = y
            part['_columns'][(x, z)] = {'owner': st['id'], 'host': host['id'], 'side': strip.side,
                                        's': 0.0, 'y': y, 'deck': False, 'guard': True}
            for yy in range(y - thickness + 1, y):
                part['blocks'].append([x, yy, z, p['deck_block']])
            part['blocks'].append([x, y, z, blocks.get((x, z), strip.block)])
            if g is not None:
                for yy in range(g + 1, y - thickness + 1):
                    if (x, z) in crossed:
                        part['clear_under'].append([x, yy, z])
                    else:
                        host['blocks'].append([x, yy, z, p['fill_block']])
                        host['supports'].append([x, yy, z])
            for yy in range(y + 1, max(y + headroom, -10 ** 9 if g is None else g) + 1):
                part['clear'].append([x, yy, z])
        d.inferences.append(f'paved on from the strip to the footway end at {list(end)} (level {surface[end]})')
        if abs(surface[end] - target) > 1:
            d.inferences.append(f'JOIN AUDIT: a {abs(surface[end] - target)} block step at the footway end '
                                f'{list(end)}: the paving cannot come down past the route it crosses')
    host['blocks'].sort()
    host['supports'].sort()


def _footway_joins(st: dict, surface: dict, terrain: Terrain) -> list:
    """A pavement member's two ends, at the level of the paving there."""
    joins = []
    ends, points = _ends(st), [(_floor(x), _floor(z)) for x, z in st['points']]
    for which, col in enumerate(ends):
        order = points if which == 0 else points[::-1]
        inner = next((q for q in order if q != col), col)
        joins.append({'at': list(col), 'level': surface[col], 'ground_level': terrain(*col),
                      'direction': FACING[OPPOSITE[_axis(col[0] - inner[0], col[1] - inner[1])]],
                      'approach': 0, 'meets': list(col)})
    return joins


def _combined_edges(plans: dict, comb: _Combination, joins: list, terrain: Terrain) -> None:
    """Edges on the outer outline only: none toward deck of the same complex at the same level.

    Route ends and approach mouths stay open. The deck is edged all along its outline; paving past
    it (footway connections, and approaches over a crossed route) only beside a drop. Each side
    takes the outermost strip's edge read, else the host's, else the road's default.
    """
    surface, columns, holder = {}, {}, {}
    for mid, plan in plans.items():
        for col, info in plan.get('_columns', {}).items():
            surface[col] = info['y']
            columns[col] = info
            holder[col] = mid
    deck = {col for col, info in columns.items() if info['deck']}
    others: dict = {}  # walking surface of a member that carries on from a pavement or road end
    for a, b, kind, _met in joins:
        for mine, other in ((a, b), (b, a)):
            if kind == 'route' and '_columns' in plans[mine] and '_columns' not in plans[other]:
                plan, q = plans[other], plans[other]['params']
                for x, y, z, block in plan['blocks']:
                    if block.split('[', 1)[0] in (q['deck_block'], q['step_block']):
                        others.setdefault((x, z), set()).add(y)
                # its own parapet does not stand on the combined deck either
                plan['blocks'] = [r for r in plan['blocks'] if not (
                    r[3] == q['parapet_block'] and surface.get((r[0], r[2])) == r[1] - 1)]
    openings, mouths = [], []  # where a footway leaves the deck: its end, and the column there
    for foot in comb.pavements:
        st = comb.items[foot]['structure']
        points = [tuple(q) for q in st['points']]
        for column, (end, inner) in zip(_ends(st), ((points[0], points[1]), (points[-1], points[-2]))):
            length = math.dist(end, inner) or 1.0
            ux, uz = (end[0] - inner[0]) / length, (end[1] - inner[1]) / length
            if (_floor(end[0] + 2 * ux), _floor(end[1] + 2 * uz)) in deck:
                continue  # the deck carries on past this end: nothing leaves it here
            openings.append((end, ux, uz))
            mouths.append((column, ux, uz))

    ends_at = {m for m, _ux, _uz in mouths}

    def ahead(col):  # on a footway's end, or straight on from it
        return col in ends_at or any(
            math.dist(col, m) <= 2 and (col[0] - m[0]) * ux + (col[1] - m[1]) * uz > 0.3
            and abs((col[0] - m[0]) * uz - (col[1] - m[1]) * ux) < 0.7 for m, ux, uz in mouths)

    def past_end(info, col):
        host = info['host']
        return comb.decks[host].past_end(info['s'], col, host, plans[host]['params']['half_width'])

    def is_open(col, m, info):
        y = info['y']
        if m in surface and abs(surface[m] - y) <= 1:
            return True
        if others.get(m, set()) & {y - 1, y, y + 1}:
            return True
        if info['deck']:
            if past_end(info, m):  # a road end stays open whatever the ground does there
                return True
        else:  # paved on past the deck: open only where the ground meets it
            ground, step = terrain(*m), max(1, plans[info['host']]['params']['accept_step'])
            if ground is None or ground >= y - step:
                return True
        # a footway end that turns off the deck: its route carries on that way
        return any(math.dist(col, end) <= 2.5 and (m[0] - col[0]) * ux + (m[1] - col[1]) * uz > 0.7
                   for end, ux, uz in openings)

    def edge_block(info):
        host = comb.decks[info['host']]
        p = plans[info['host']]['params']
        strip = host.outermost(info['host'], info['side'])
        read = comb.explicit.get(strip.member, {}) if strip else {}
        if not read.get('parapet', p['parapet']):
            return None
        return read.get('parapet_block') or p['parapet_block']

    edges, beside = {}, {}  # beside: a footway's end stays clear, so its rail stands just off it
    for col, info in columns.items():
        if not (info['deck'] or info.get('guard')):
            continue
        shut = [m for m in _neighbours(col) if not is_open(col, m, info)]
        block = shut and edge_block(info)
        if not block:
            continue
        comb.edge_blocks.add(block)
        if col in ends_at:
            beside.update((m, (col, block)) for m in shut if m not in surface)
        else:
            edges[col] = block
    added: dict = {}

    def rail(col, y, block, mid):
        added.setdefault(mid, []).append([col[0], y + 1, col[1], block])

    for col, block in edges.items():
        rail(col, surface[col], block, holder[col])
    taken = set(surface)

    def outside(col, a, y, block):
        """A column added off the outline to carry a rail beside ``a``."""
        added.setdefault(holder[a], []).append([col[0], y, col[1], plans[columns[a]['host']]['params']['deck_block']])
        rail(col, y, block, holder[a])

    anchor = {col: col for col in edges}  # the walking column each rail belongs to
    for col, (a, block) in sorted(beside.items()):
        outside(col, a, surface[a], block)
        taken.add(col)
        surface[col], edges[col], anchor[col] = surface[a], block, a

    def skip(a, c):
        info = columns[anchor[a]]
        return c in taken or ahead(c) or (info['deck'] and past_end(info, c))

    for col, y in sorted(_rail_links(set(edges), taken, surface.__getitem__, skip).items()):
        a = next(e for e in _neighbours(col) if e in edges and surface[e] == y)
        outside(col, anchor[a], y, edges[a])
    for mid, rows in added.items():
        positions = {tuple(row[:3]) for row in rows}
        plan = plans[mid]
        plan['blocks'] = sorted([r for r in plan['blocks'] if tuple(r[:3]) not in positions] + rows)
        plan['clear'] = [c for c in plan['clear'] if tuple(c) not in positions]


def _plan_all(items, terrain, rail_ends, params, floors, closed, ceilings, fits=None, comb=None) -> dict:
    order = sorted(items, key=lambda m: (m['structure']['layer'], _id_key(m['structure']['osm_id'])))
    plans, levels = {}, {}
    for m in order:
        st = m['structure']
        if comb and st['id'] in comb.pavements:
            continue
        plan = plan_member(st, terrain, recipe=m['recipe'], material_hint=m['material_hint'],
                           params={**(params or {}), **m['params']},
                           joined_levels=(fits or {}).get(st['id']),
                           rail_ends=(rail_ends or {}).get(st['id']), levels=levels,
                           floor=floors.get(st['id']), closed=closed.get(st['id'], ()),
                           ceiling=ceilings.get(st['id']), section=comb and comb.decks.get(st['id']))
        plan['split_out'] = m['split_out']
        plans[st['id']] = plan
        if plan['status'] == 'planned' and st['kind'] == 'bridge':
            levels[st['id']] = plan['level']['top']
    if comb:
        _pavement_plans(plans, comb, terrain)
        for m in order:
            plan = plans[m['structure']['id']]
            plan['split_out'] = m['split_out']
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
    plan.pop('bore', None)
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


def _end_level(plan: dict, end: int):
    """Deck level where a member meets a join: its deck top, or the level at that end of a stair or ramp."""
    if 'end_tops' in plan['level']:
        return plan['level']['end_tops'][end]
    if plan['level'].get('mode') and end < len(plan['joins']):
        return plan['joins'][end]['level']
    return plan['level'].get('top')


def _equalise(plans, structures, joins, floors, hosts=None) -> tuple:
    """Raise the lower end of each end-to-end route join; returns (changed, failures).

    A level deck meets a join at its deck top. A stair or ramp meets it at the level of that end, and
    raising it moves the whole member up, keeping its rise.
    """
    changed, failures = False, []
    for a, b, kind, met in joins:
        if kind != 'route':
            continue
        la, lb = _end_level(plans[a], met[0]), _end_level(plans[b], met[1])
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
        for member in (hosts or {}).get(lo, (lo,)):  # a pavement is raised by raising its road bridge
            raised = plans[member]['level']['top'] + target - min(la, lb)
            if floors.get(member, -10 ** 9) < raised:
                floors[member] = raised
                changed = True
    return changed, failures


def _dedupe(complex_plans) -> tuple:
    """Remove duplicate support blocks from non-split members; one clearance envelope.

    Tracks of a double-track tunnel share one interior: a position that is inside one
    member's bore is not lining for another, so each member's walls give way to the
    other's floor and air.
    """
    bores = {p['id']: {tuple(c) for c in p.get('bore', ())} for p in complex_plans}
    # one track's interior never clears or writes over the rails another track's line has built
    rails = {tuple(c) for p in complex_plans for c in p.get('_line_rails', ())}
    kept_rails = rails | {(x, y - 1, z) for x, y, z in rails}
    for plan in complex_plans:
        plan['clear'] = [c for c in plan['clear'] if tuple(c) not in rails]
        plan['blocks'] = [row for row in plan['blocks']
                          if tuple(row[:3]) not in kept_rails or 'rail' in row[3]]
    for plan in complex_plans:
        other = set().union(*(b for i, b in bores.items() if i != plan['id'])) - bores[plan['id']]
        if other and not plan['split_out']:
            plan['blocks'] = [row for row in plan['blocks'] if (row[0], row[1], row[2]) not in other]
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


def _yield_footbridge_columns(plans, structures, occupied, pavements=(), joins=()):
    """Yield colliding footbridge columns, including their supports and air writes.

    Three-dimensional collisions trigger the yield, so a deck above or below another
    structure keeps its columns. Non-path sibling bridges take precedence regardless of id.
    The evidence centre line and the approaches through their landings must survive: even
    a support-only collision must refuse the member if yielding its column would cut that
    route. No alternative walking route or support relocation is inferred here.
    ``pavements`` are parts of a combined deck: they yield only to ``occupied``, and other
    footbridges yield to them as to the road, unless a route join in ``joins`` carries one on
    from a pavement.
    """
    owners = dict(occupied or {})
    paved: dict = {}
    for plan in plans.values():
        if plan['status'] == 'planned' and plan['kind'] == 'bridge' and (
                plan['carrier'] != 'path' or plan['id'] in pavements):
            into = paved if plan['id'] in pavements else owners
            for key in ('blocks', 'clear'):
                into.update((tuple(row[:3]), plan['id']) for row in plan[key])
    for plan in plans.values():
        if plan['status'] != 'planned' or plan['kind'] != 'bridge' or plan['carrier'] != 'path':
            continue
        carried_on = {pid for a, b, kind, _met in joins if kind == 'route' and plan['id'] in (a, b)
                      for pid in (a, b) if pid in pavements}
        taken = (occupied or {}) if plan['id'] in pavements else {
            **{pos: pid for pos, pid in paved.items() if pid not in carried_on}, **owners}
        clashes = {(row[0], row[2]): taken[tuple(row[:3])]
                   for key in ('blocks', 'clear') for row in plan[key] if tuple(row[:3]) in taken}
        if not clashes:
            continue
        route = set(_centre(structures[plan['id']]['points']))
        for join in plan['joins']:
            route.update(_line(tuple(join['at']), tuple(join['meets'])))
        severed = sorted(route.intersection(clashes))
        if severed:
            col = severed[0]
            _fail_member(plan, {'member': plan['id'], 'location': list(col),
                                'conflict': 'yielding overlapping columns would sever the footbridge route '
                                            f'to preserve {clashes[col]}: replan its deck or supports'})
            continue
        for key in ('blocks', 'clear', 'clear_under'):
            plan[key] = [row for row in plan[key] if (row[0], row[2]) not in clashes]
        plan['inferences'].append(f"yielded {len(clashes)} overlapping columns to "
                                  f"{', '.join(sorted(set(clashes.values())))}; kept that structure's blocks and clearance")
        if not plan['blocks']:
            _fail_member(plan, {'member': plan['id'], 'location': None,
                                'conflict': 'no footbridge columns remain outside neighbouring structures'})


def plan_structures(members, terrain, *, rail_ends=None, params=None, cell_size=None, pins=None,
                    occupied=None, pavements=None) -> dict:
    """Plan structures as complexes.

    A footway pinned at another level than its road deck (and than its own paved ends) is planned
    as a footbridge of its own; ``off_level`` of the result maps it to that pin. A pinned road
    level holds for its pavements.

    @param members: structure records (:class:`structure_evidence.Structure`, its dict
        form, or ``{'structure': ..., 'recipe': ..., 'params': {...}, 'split_out': bool}``)
    @param terrain: callable ``(x, z) -> y``, ``{(x, z): y}`` or a lidar mosaic
    @param rail_ends: ``{structure id: [end records]}`` for rail-carrying structures; each
        end is ``track_index``, ``at`` (x, z), ``level`` and ``direction`` into the gap
    @param params: parameter overrides applied to every member
    @param cell_size: coverage-grid size for ``cells``
    @param pins: ``{bridge structure id: deck top}`` fixed by a recorded join with a structure built
        or to be built apart (a split-out member); the deck is built at exactly that level
    @param occupied: ``{(x, y, z): structure name}`` landed or sibling structure volume
        that path bridges yield, including protected air
    @param pavements: ``{footway structure id: [host way ids]}`` for the path bridges that are
        pavements of a road bridge among ``members``; a complex holding them also has
        ``bridge_parts`` rows, built parts and gaps
    @returns: ``{'schema', 'complexes', 'failures'}``, and ``off_level`` when a footway was kept
        apart; each complex has ``id``, ``status``,
        ``members``, ``joins``, ``shared``, ``clear``, ``footprint``, ``cells``,
        ``fallbacks``, ``inferences`` and ``failures``; a tunnel member also has ``bore``,
        the positions of its floor and air, which another member's lining never occupies
    """
    pavements, pins, apart = dict(pavements or {}), dict(pins or {}), {}
    while True:
        held = {f: pins[h] for f, ways in pavements.items() for h in ('structure-' + str(w) for w in ways)
                if h in pins and f not in pins}
        doc = _plan_structures(members, terrain, rail_ends=rail_ends, params=params, cell_size=cell_size,
                               pins={**pins, **held}, occupied=occupied, pavements=pavements)
        found = _off_level(doc, pavements, pins)
        if not found:
            break
        apart.update(found)
        for foot in found:
            del pavements[foot]
    if apart:
        doc['off_level'] = apart
    return doc


def _off_level(doc: dict, pavements: dict, pins: dict) -> dict:
    """``{footway id: pin}`` for pavements whose route pin is at neither their road deck's level nor
    a paved end's."""
    plans = {m['id']: m for c in doc['complexes'] for m in c['members']}
    out = {}
    for foot, ways in pavements.items():
        if foot not in pins or foot not in plans:
            continue
        hosts = [plans.get('structure-' + str(w)) for w in ways]
        levels = {h['level']['top'] for h in hosts if h and h['status'] == 'planned'}
        if levels and pins[foot] not in levels | {j['level'] for j in plans[foot]['joins']}:
            out[foot] = pins[foot]
    return out


def _plan_structures(members, terrain, *, rail_ends, params, cell_size, pins, occupied, pavements) -> dict:
    """One planning pass of :func:`plan_structures` over a fixed set of pavements."""
    items = [_member(m) for m in members]
    structures = {m['structure']['id']: m['structure'] for m in items}
    terr = terrain if isinstance(terrain, Terrain) else Terrain(terrain)
    pins = pins or {}
    comb = _Combination(items, pavements, params) if pavements else None
    if comb:
        structures.update(comb.records)
        items = [{**m, 'structure': structures[m['structure']['id']]} for m in items]
    hosts_of = {f: hosts for f, (hosts, _strip) in comb.pavements.items()} if comb else {}
    floors: dict = dict(pins)
    ceilings: dict = dict(pins)
    closed = _closed_ends(structures)
    level_failures: list = []
    fits: dict = {}
    nofit: dict = {}
    for _ in range(2 * len(items) + 4):
        plans = _plan_all(items, terr, rail_ends, params, floors, closed, ceilings, fits, comb)
        # a ramp that cannot reach the joined levels at its grade goes back to its default rise
        unfit = [m for m in fits if plans[m]['status'] == 'failed']
        for mid in unfit:
            target = max(fits[mid].values())
            low = 0 if fits[mid]['start_level'] < fits[mid]['end_level'] else 1
            lower = []
            for neighbour, st in sorted(structures.items()):
                if neighbour == mid:
                    continue
                met = _route_join(structures[mid], structures[mid], st, st)
                if met and met[0] == low:
                    lower.append(neighbour)
            # An ordinary deck can still rise after an approach has lifted the other end.
            # Equalise those provisional neighbours and retry before freezing a default stair rise.
            if ((structures[mid].get('tags') or {}).get('highway') == 'steps'
                    and len(set(fits[mid].values())) > 1 and lower
                    and all(plans[n]['status'] == 'planned' and not plans[n]['level'].get('mode')
                            and not _firm(plans[n], pins) for n in lower)):
                for neighbour in lower:
                    for member in hosts_of.get(neighbour, (neighbour,)):
                        floors[member] = max(floors.get(member, -10 ** 9), target)
                fits[mid] = {'start_level': target, 'end_level': target}
                continue
            nofit[mid] = '; '.join(f['conflict'] for f in plans[mid]['failures'])
            del fits[mid]
        joins = _find_joins(plans, structures)
        if unfit or _fit_ramps(plans, structures, joins, fits, nofit, pins):
            continue
        changed, level_failures = _equalise(plans, structures, joins, floors, hosts_of)
        if not changed:
            break
    else:
        # stairs and ramps joined in a loop at levels that cannot all be met
        level_failures = [
            {'member': m, 'location': plans[m]['joins'][end]['at'] if end < len(plans[m]['joins']) else None,
             'conflict': f'joined structures {a} and {b} cannot settle on one level: their stairs, ramps '
                         'and decks form a loop at different heights'}
            for a, b, kind, met in joins if kind == 'route'
            and _end_level(plans[a], met[0]) != _end_level(plans[b], met[1])
            for m, end in ((a, met[0]), (b, met[1]))]
    for mid, why in sorted(nofit.items()):
        if plans[mid]['status'] == 'planned':
            plans[mid]['fallbacks'].append({'what': 'ramp not fitted', 'reason':
                                            f'could not meet the levels of the members it joins ({why}); '
                                            'built at its own rise and the joined levels moved to meet it'})
    for f in level_failures:
        _fail_member(plans[f['member']], f)
    if comb:
        for foot, hosts in hosts_of.items():
            for host in hosts:
                a, b = sorted((foot, host))
                if (plans[a]['status'] == plans[b]['status'] == 'planned'
                        and not any(j[:2] == (a, b) for j in joins)):
                    joins.append((a, b, 'volume', None))
        _combined_edges(plans, comb, joins, terr)
    _yield_footbridge_columns(plans, structures, occupied, hosts_of, joins)
    failed = sorted(i for i, p in plans.items() if p['status'] == 'failed')
    groups = _groups(sorted(structures), joins) if joins else [[i] for i in sorted(structures)]
    complexes = []
    for ids in sorted(groups, key=lambda g: _id_key(structures[g[0]]['osm_id'])):
        ids = sorted(ids, key=lambda i: _id_key(structures[i]['osm_id']))
        mine = [plans[i] for i in ids]
        shared, notes = _dedupe([p for p in mine if p['status'] == 'planned'])
        cjoins = [{'a': a, 'b': b, 'kind': k} for a, b, k, _m in joins if a in ids and b in ids]
        for join, (_a, _b, _k, met) in zip(cjoins, [j for j in joins if j[0] in ids and j[1] in ids]):
            _join_levels(join, plans, met)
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
        if comb and any(i in comb.decks for i in ids):
            complexes[-1]['bridge_parts'] = _part_rows(mine, comb)
    for plan in plans.values():
        plan.pop('_columns', None)
        plan.pop('_line_rails', None)
    return {'schema': SCHEMA, 'complexes': complexes,
            'failures': [f for c in complexes for f in c['failures']]}


def _part_rows(members: list, comb: _Combination) -> list:
    """``bridge_parts`` rows of a combined complex: the parts built, and the gaps with their reasons."""
    rows, planned = [], {p['id']: p for p in members if p['status'] == 'planned'}

    def built(part, sources, text):
        rows.append({'part': part, 'sources': sources, 'builds': text})

    def gap(part, sources, text):
        rows.append({'part': part, 'sources': sources, 'gap': text})

    hosts = [i for i in planned if i in comb.decks]
    if not hosts:
        return rows
    ways = [f"way {planned[h]['osm_id']}" for h in hosts]
    for h in hosts:
        p, level = planned[h]['params'], planned[h]['level']
        way = [f"way {planned[h]['osm_id']}"]
        built('carriageway', way, f"{2 * p['half_width'] + 1} columns of {p['deck_block']} at level {level['top']}")
        tags = comb.records[h].get('tags') or {}
        for side in sorted(comb.decks[h].bare_sidewalks(h, tags)):
            gap('pavement known only from sidewalk tags', way,
                f'a sidewalk is tagged on the {side} of the road and no footway bridge maps it: not built')
        spacing = p['pier_spacing']
        if spacing:
            built('pier', way, f'a row every {spacing} columns across the whole deck, clear of crossed routes')
        built('abutment', way, 'end fill under the whole deck width')
    for foot, (_hosts, strip) in comb.pavements.items():
        if foot not in planned:
            continue
        way = [f"way {planned[foot]['osm_id']}"]
        built(strip.part, way, f'a strip of {strip.block} beside the carriageway, flush with it')
        built('kerb', way, f'one column of {bridge_parts.KERB_BLOCK} between the carriageway and the strip')
        if strip.varies:
            gap('strip width varying along the deck', way, 'the strip is built at the median width')
    for block in sorted(comb.edge_blocks):
        built('parapet' if block.endswith('_wall') else 'railing', ways, f'{block} on the outer outline only')
    if not comb.edge_blocks:
        built('none', ways, 'no edge blocks')
    for part in bridge_parts.FIRST_VERSION_GAPS:
        gap(part, ['ADR 009'], 'left out of the first version')
    return rows


def _join_levels(join: dict, plans: dict, met=None) -> None:
    la, lb = plans[join['a']], plans[join['b']]
    if met:
        join['levels'] = {join['a']: _end_level(la, met[0]), join['b']: _end_level(lb, met[1])}
    else:
        join['levels'] = {join['a']: la['level'].get('top'), join['b']: lb['level'].get('top')}
