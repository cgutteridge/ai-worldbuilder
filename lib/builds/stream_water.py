#!/usr/bin/env python3
"""Water along mapped open waterway lines, set into their own lidar channel (task 695).

Water polygons are the water-body builder's (``water_body``); this step owns the narrow
waterways mapped only as lines.

Extent
  Mapped lines sit some blocks off the lidar, so the channel is traced first: the path of
  lowest ground within ``--search`` blocks of the line, stepping sideways at most one block
  per block of length. Water is a ribbon along that path, as wide as the way's ``width``
  tag, else its class (``HALF_WIDTHS``). A stretch with no higher ground on both sides of
  the path is not a channel and stays dry.

Depth and level
  Lidar over water returns the water surface, so the surface is the channel bed height of
  the terrain (median-smoothed along the path) and water is one block deep, in place of the
  ground block. It never stands above the ground: a column one block above the surface is
  cut down to it, a higher one is bank. Columns that touch at one level form a pool. A
  lower column beside a pool, on the same channel, is raised to the surface by a stone weir.
  A column whose cut would open the side or bed of other water stays solid. Each pool counts
  only on the world and on its own cell's plan, so one cell can be applied alone.
  A pool is skipped whole, and reported, when a water face would meet anything that does not
  hold it, when a weir would be taller than ``MAX_WEIR``, or when it is under ``MIN_POOL``
  columns.

Left alone: tunnel, culvert, covered and underground ways, ``bridge`` (aqueducts),
``intermittent`` and ``seasonal`` ways; every mapped non-bridge highway, car park, paved
or other non-grass area, building footprint and water polygon; anything under a pier, trunk or other block standing in the
channel. Only ghost terrain and soil are replaced. Blocks other builds own are never
written, except that the ground, trees and decor passes give up air and plants, the ground
pass its soil, and another stream plan its bank grass.

Lidar ghost surfaces on the bank strip the ground layer skips (around the mapped line, and
around new water) become grass at the same height, never where a pool of any cell is planned.

One plan per way and cell (``stream_w<id>_<tx>_<tz>``), holding the pools with most of
their columns in that cell, written whole. A pool held only by a weir another cell builds
waits: the run records that cell, and once its stream step lands a later run adds the pool as
``..._2``. So does a stretch meeting a neighbour cell with no terrain, lidar or loaded blocks
yet, until ground lands there, or until its lidar heights are there when they were what
lacked.

A stream declined in a cell (``cell_registry.py dismiss-stream``, #739) gets no new water there
until ``restore-stream``, and no other cell waits for its weir. Pools are built whole, so a pool
with any water or weir column in such a cell is left dry, whichever cell's step it belongs to.
That includes a pool mostly in the declined cell: its columns in the undeclined neighbour stay
dry, and that neighbour counts as done.

The step is queued work (``cell_registry.py next``, task 726) for every cell an open waterway's
channel can reach. ``--apply`` records it: the landed build, or a ``stream_pass`` note when
there is nothing to build.

  python3 scripts/stream_water.py --world <world> --cell 52,-44            # dry run
  python3 scripts/stream_water.py --world <world> --cell 52,-44 --offline  # no server call
  python3 scripts/stream_water.py --world <world> --cell 52,-44 --way 123 --apply
"""
from __future__ import annotations

import argparse
import bisect
import functools
import json
import math
import statistics
from collections import Counter
from pathlib import Path
from typing import NamedTuple

import cellmath
from cell_journal import STREAM_KIND as KIND, STREAM_PREFIX as PLAN_PREFIX
from ground_sources import (PATH_WIDTH, is_open_area, line_cells, load_osm_cells, poly_cells, road_width, tags_of,
                            waterway_is_underground)
from layer_common import column_ring
from surface_probe import PLANTS, short_id
from water_body import clip_plan_id

HALF_WIDTHS = {'stream': 1.2, 'ditch': 1.0, 'river': 2.5, 'canal': 3.0}

SEARCH = 12          # how far either side of the mapped line the lidar channel is looked for
STAY_NEAR = 0.05     # cost per block off the mapped line, against 1 per block of height
SMOOTH = 4           # path points either side in the bed's median window
MIN_POOL = 3         # smaller pools are noise, not a stream
MAX_WEIR = 2         # tallest stone step closing a pool against lower ground
WEIR_REACH = 2       # how far beyond the water ribbon a weir may stand
STRIP = 0.8          # line half-width the ground layer leaves unsurfaced (plus one ring)
BED, WEIR, BANK = 'gravel', 'mossy_cobblestone', 'grass_block'
CLEAR = 'cave_air'   # the journal drops ownership on plain air, so undo could not restore what it cleared
# Natural ground the channel may be set into. Gravel is not one: it may be an unmapped path.
SOIL = frozenset({'grass_block', 'dirt', 'coarse_dirt', 'rooted_dirt', 'podzol', 'moss_block', 'mud', 'stone'})
WASHED = ('_carpet', '_sapling')     # with air, snow and plants: what a stream may replace
# Neither replaced nor trusted to hold water.
UNSAFE = ('torch', 'rail', '_button', 'lever', 'redstone_wire', '_pressure_plate', 'door', '_sign', 'ladder')
CROPS = frozenset({'wheat', 'carrots', 'potatoes', 'beetroots', 'melon_stem', 'pumpkin_stem',
                   'attached_melon_stem', 'attached_pumpkin_stem', 'nether_wart', 'sugar_cane', 'cocoa',
                   'torchflower_crop', 'pitcher_crop', 'lily_pad'})
DECLINED = 'stream declined in a cell it reaches'    # why a pool is left dry (#739)
WET = frozenset({'water', 'bubble_column', 'seagrass', 'tall_seagrass', 'kelp', 'kelp_plant'})


class Pool(NamedTuple):
    """One accepted stretch of level water."""

    level: int
    water: frozenset   # {(x, z)}
    weirs: frozenset   # {(x, z)}
    blocks: dict       # {(x, y, z): block}


class Skip(NamedTuple):
    """One pool left dry, and the first water face that could not be held."""

    reason: str
    columns: int
    at: tuple
    cell: tuple                  # the cell that would build the pool
    waits_on: tuple | None = None    # the cell whose planned pool closes that face once built


def material(state: str | None) -> str:
    """Short block id without properties; empty for an unread block."""
    return short_id(state.split('[', 1)[0]) if state else ''


def washable(state: str | None) -> bool:
    """True for air, plants and other blocks a stream may replace.

    @param state: block state, or None for an unread block (not washable)
    """
    name = material(state)
    return bool(name) and (name.endswith('air') or name in PLANTS or name == 'snow' or name.endswith(WASHED))


def holds(state: str | None) -> bool:
    """True when a block keeps neighbouring water in place (a still source does).

    @param state: block state; None (unread) never holds
    """
    if state is None or washable(state):
        return False
    name = material(state)
    if name != 'water':
        return name not in CROPS and not name.endswith(UNSAFE)
    return state.partition('[')[2] in ('', 'level=0]')


def wet(state: str | None) -> bool:
    """True for a block that carries water and would flow into air opened beside or below it."""
    return material(state) in WET or 'waterlogged=true' in (state or '')


def ghost_materials() -> frozenset:
    """Surface blocks of lidar ghost terrain."""
    from lidar_ghost import FEATURE_HIGH_BLOCK, FEATURE_LOW_BLOCK, GROUND_BLOCK
    return frozenset({GROUND_BLOCK, FEATURE_LOW_BLOCK, FEATURE_HIGH_BLOCK})


def open_way_reason(tags: dict) -> str | None:
    """Why a waterway line gets no water, or None for an open waterway.

    @param tags: vector-map tags of one line
    """
    if tags.get('waterway') not in HALF_WIDTHS:
        return 'not a waterway'
    if waterway_is_underground(tags):
        return 'tunnel, culvert, covered or underground'
    for key in ('bridge', 'intermittent', 'seasonal'):
        if tags.get(key) not in (None, '', 'no'):
            return f'{key}={tags[key]}'
    return None


def half_width(tags: dict) -> float:
    """Half the water ribbon's width: from the ``width`` tag, else the waterway class."""
    try:
        return min(3.0, max(0.8, float(str(tags.get('width')).split()[0]) / 2))
    except ValueError:
        return HALF_WIDTHS[tags['waterway']]


def corridor_columns(pts, half: float) -> tuple[dict, set]:
    """Columns near a line, and those lying past either end of it.

    @param pts: ``[(x, z), ...]`` in block coordinates
    @returns: ``({(x, z): distance along the line}, past_end_columns)``
    """
    near = {q: along for q, (_d, along) in line_cells(pts, half).items()}
    length = sum(math.dist(a, b) for a, b in zip(pts, pts[1:]))
    past = set()
    for (x, z), along in near.items():
        for limit, end, inner in ((0.0, pts[0], pts[1]), (length, pts[-1], pts[-2])):
            if abs(along - limit) < 1e-9 and (
                    (x + .5 - end[0]) * (inner[0] - end[0]) + (z + .5 - end[1]) * (inner[1] - end[1]) < 0):
                past.add((x, z))
    return near, past


def _column(point) -> tuple[int, int]:
    return math.floor(point[0]), math.floor(point[1])


def trace_channel(pts, ground: dict, search: int = SEARCH, blocked=frozenset()) -> tuple[list, set]:
    """The lidar channel beside a mapped line, as points about one block apart.

    @param pts: mapped line in block coordinates
    @param ground: ``{(x, z): lidar ground y}``
    @param search: how far either side of the line to look (0: the mapped line itself)
    @param blocked: columns the channel is not traced through (roads, footprints, polygons)
    @returns: ``(points, indexes of points with no higher ground on both sides)``
    """
    stations = []  # (point, unit normal)
    for a, b in zip(pts, pts[1:]):
        length = math.dist(a, b)
        if not length:
            continue
        normal = ((a[1] - b[1]) / length, (b[0] - a[0]) / length)
        for i in range(math.ceil(length)):
            t = i / math.ceil(length)
            stations.append(((a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t), normal))
    if not stations:
        return [], set()
    stations.append(((pts[-1][0], pts[-1][1]), stations[-1][1]))
    offsets = range(-search, search + 1)

    def point(station, o):
        (x, z), (nx, nz) = station
        return x + nx * o, z + nz * o

    def height(station, o):
        q = _column(point(station, o))
        return None if q in blocked else ground.get(q)

    def cost(station, o):
        y = height(station, o)
        return (10_000 if y is None else y) + STAY_NEAR * abs(o)

    total = {o: cost(stations[0], o) for o in offsets}
    back = []
    for station in stations[1:]:
        step, new = {}, {}
        for o in offsets:
            prev = min((p for p in (o, o - 1, o + 1) if p in total), key=total.__getitem__)
            step[o], new[o] = prev, total[prev] + cost(station, o)
        back.append(step)
        total = new
    o = min(offsets, key=total.__getitem__)
    path = [o]
    for step in reversed(back):
        o = step[o]
        path.append(o)
    path.reverse()

    bankless = set()
    window = max(search, 6)
    for i, (station, o) in enumerate(zip(stations, path)):
        y = ground.get(_column(point(station, o)))
        sides = (range(o - window, o), range(o + 1, o + window + 1))
        if y is None or not all(any(ground.get(_column(point(station, k)), y) > y for k in side)
                                for side in sides):
            bankless.add(i)
    return [point(station, o) for station, o in zip(stations, path)], bankless


def water_levels(path: list, ground: dict, near: dict) -> tuple[dict, dict]:
    """Water surface Y near a traced channel: the bed under the path, median-smoothed.

    @param path: traced points
    @param near: ``{(x, z): distance along the path}``
    @returns: ``({(x, z): y}, {(x, z): index of the nearest path point})``
    """
    along = [0.0]
    for a, b in zip(path, path[1:]):
        along.append(along[-1] + math.dist(a, b))
    bed = [ground.get(_column(p)) for p in path]
    smooth = []
    for i in range(len(path)):
        window = [y for y in bed[max(0, i - SMOOTH):i + SMOOTH + 1] if y is not None]
        smooth.append(statistics.median_low(window) if window else None)
    levels, index = {}, {}
    for q, a in near.items():
        i = min(bisect.bisect_left(along, a), len(along) - 1)
        if i and a - along[i - 1] <= along[i] - a:     # a column belongs to the point behind it on a tie
            i -= 1
        if smooth[i] is not None:
            levels[q], index[q] = smooth[i], i
    return levels, index


def waits_on(skip: Skip, planned: dict) -> tuple | None:
    """The other cell whose accepted pools put a holding block at a skipped pool's open face.

    @param planned: ``{cell: {(x, y, z): block}}`` of the accepted pools
    """
    if skip.reason != 'water would spill':
        return None
    return next((cell for cell, blocks in sorted(planned.items())
                 if cell != skip.cell and holds(blocks.get(skip.at))), None)


def plan_pools(path, ground: dict, block, *, half: float, bankless=frozenset(), excluded=frozenset(),
               taken=frozenset(), barred=frozenset()) -> tuple[list, list]:
    """Pools along a traced channel whose every water face is held.

    @param path: traced points (:func:`trace_channel`)
    @param ground: ``{(x, z): lidar ground y}``; a column without one is left alone
    @param block: ``callable(x, y, z) -> state | None``
    @param half: half the water ribbon's width
    @param bankless: path indexes that are not a channel
    @param excluded: columns never written (roads, footprints, mapped water polygons)
    @param taken: positions that must not be replaced
    @param barred: columns where the stream is declined; a pool with water or a weir on one is skipped
    @returns: ``(pools, skips)``, highest water first
    """
    if len(path) < 2:
        return [], []
    near, past = corridor_columns(path, half)
    banks, _ = corridor_columns(path, half + WEIR_REACH)
    levels, index = water_levels(path, ground, near)
    soil = SOIL | ghost_materials()

    def replaceable(x, y, z):
        state = block(x, y, z)
        return (x, y, z) not in taken and (washable(state) or material(state) in soil)

    def plants_above(x, y, z):
        """Plant positions from ``y`` up, or None when something stands there."""
        out = []
        while True:
            state = block(x, y, z)
            if not washable(state):
                return out if out or y > ground[(x, z)] + 1 else None
            if material(state).endswith('air'):
                return out
            if (x, y, z) in taken:
                return None
            out.append((x, y, z))
            y += 1

    def opens_water(blocks, water=frozenset()):
        """True when the clears in ``blocks`` could let in existing, planned or unread water."""
        return any(state == CLEAR and any(p in water or block(*p) is None or wet(block(*p)) for p in (
            *((x + dx, y, z + dz) for dx, dz in cellmath.N4), (x, y + 1, z)))
            for (x, y, z), state in blocks.items())

    columns = {}  # q -> blocks of one wet column
    for q, level in levels.items():
        x, z = q
        g = ground.get(q)
        if (g is None or q in past or q in excluded or index[q] in bankless or not 0 <= g - level <= 1
                or not holds(block(x, level - 1, z))
                or not all(replaceable(x, y, z) for y in range(level, g + 1))):
            continue
        plants = plants_above(x, g + 1, z)
        if plants is None:
            continue
        out = {(x, y, z): CLEAR for y in range(level + 1, g + 1)}
        out.update({p: CLEAR for p in plants})
        out[(x, level, z)] = 'water'
        if replaceable(x, level - 1, z) and holds(block(x, level - 2, z)):
            out[(x, level - 1, z)] = BED
        if not opens_water(out):
            columns[q] = out

    pools, skips = [], []
    planned: dict = {}   # cell -> blocks its accepted pools write together
    behind: dict = {}    # declined cell -> blocks of the pools it keeps from being built
    water: set = set()   # every accepted water position
    relied: set = set()  # positions an accepted pool needs solid
    used: set = set()    # columns an accepted pool turned into water or weirs
    for level in sorted({levels[q] for q in columns}, reverse=True):
        # a cut must not open the side of higher water
        at_level = {q for q, out in columns.items() if levels[q] == level and q not in used
                    and not any(s == CLEAR and p in relied for p, s in out.items())
                    and not opens_water(out, water)}
        for comp in sorted(cellmath.components(at_level, cellmath.N4), key=min):
            comp = comp - used
            if not comp:
                continue
            weirs, blocks, walls, leak = set(), {}, set(), None
            own = planned.get(cellmath.cells_by_column_count(comp)[0], {})  # written with this pool
            for x, z in sorted(comp):
                blocks.update(columns[(x, z)])
                walls.add((x, level - 1, z))
                for dx, dz in cellmath.N4:
                    n = (x + dx, z + dz)
                    pos = (n[0], level, n[1])
                    if leak or n in comp or own.get(pos) not in (None, CLEAR) or pos in blocks:
                        continue
                    if pos not in own and holds(block(*pos)):
                        walls.add(pos)
                        continue
                    g = ground.get(n)
                    rows = [] if g is None else [y for y in range(g + 1, level + 1)
                                                 if (n[0], y, n[1]) not in own
                                                 and not holds(block(n[0], y, n[1]))]
                    plants = plants_above(n[0], level + 1, n[1]) if rows else None
                    if (pos in own or n not in banks or n in excluded or plants is None
                            or not 0 < level - g <= MAX_WEIR or not holds(block(n[0], g, n[1]))
                            or opens_water({p: CLEAR for p in plants}, water)
                            or any((n[0], y, n[1]) in taken or not washable(block(n[0], y, n[1]))
                                   for y in rows)):
                        leak = pos
                        continue
                    blocks.update({(n[0], y, n[1]): WEIR for y in rows})
                    blocks.update({p: CLEAR for p in plants})
                    weirs.add(n)
            if leak or len(comp) < MIN_POOL:
                skips.append(Skip('water would spill' if leak else 'pool too small', len(comp),
                                  leak or (min(comp)[0], level, min(comp)[1]),
                                  cellmath.cells_by_column_count(comp)[0]))
                continue
            shut = {cellmath.cell_of(*q) for q in (comp | weirs) if q in barred}
            if shut:
                skips.append(Skip(DECLINED, len(comp), (min(comp)[0], level, min(comp)[1]),
                                  cellmath.cells_by_column_count(comp)[0], min(shut)))
                for cell in shut:
                    behind.setdefault(cell, {}).update(blocks)
                continue
            pool = Pool(level, frozenset(comp), frozenset(weirs), blocks)
            pools.append(pool)
            planned.setdefault(pool_cell(pool), {}).update(blocks)
            water.update(p for p, state in blocks.items() if state == 'water')
            relied.update(walls)
            used.update(comp | weirs)
    holding = {cell: {**behind.get(cell, {}), **planned.get(cell, {})} for cell in {*planned, *behind}}
    return pools, [skip if skip.waits_on else skip._replace(waits_on=waits_on(skip, holding)) for skip in skips]


def split_owned(owned: dict, pass_of) -> tuple[set, dict]:
    """Positions the stream must leave alone, and the layer-pass blocks that give way.

    @param owned: ``{pos: (plan, state)}`` real owners
    @param pass_of: ``callable(plan) -> journal pass``
    @returns: ``(taken, {pos: plan})``
    """
    passes: dict = {}
    taken, yielding = set(), {}
    for pos, (plan, state) in owned.items():
        if plan not in passes:
            passes[plan] = pass_of(plan)
        if (passes[plan] in ('ground', 'trees', 'decor') and washable(state)) or (
                passes[plan] == 'ground' and material(state) in SOIL) or (
                plan.startswith(PLAN_PREFIX) and material(state) == BANK):
            yielding[pos] = plan
        else:
            taken.add(pos)
    return taken, yielding


def pool_cell(pool: Pool) -> tuple[int, int]:
    """The cell that builds a pool: most of its columns, ties lowest ``(tx, tz)``."""
    return cellmath.cells_by_column_count(pool.water)[0]


def plan_blocks(pools: list, pts, ground: dict, block, *, cell=None, taken=frozenset(), reserved=frozenset(),
                excluded=frozenset()) -> dict:
    """Blocks for the chosen pools, plus grass on the ghost bank strip.

    @param pts: the mapped line, whose bank strip the ground layer skips
    @param cell: the cell whose stretch of that strip is resurfaced (None: all of it)
    @param reserved: water and weir columns of pools other cells build (no grass there)
    @param excluded: mapped surfaces and footprints (no grass there)
    @returns: ``{(x, y, z): block}``
    """
    out: dict = {}
    wetted, used = set(), set()
    for pool in pools:
        out.update(pool.blocks)
        wetted |= pool.water
        used |= pool.water | pool.weirs
    if not wetted:
        return out
    ghost = ghost_materials()
    strip = column_ring(line_cells(pts, STRIP))
    if cell is not None:
        strip = {q for q in strip if cellmath.cell_of(*q) == tuple(cell)}
    for x, z in (strip | column_ring(wetted)) - used - set(reserved) - set(excluded):
        if (x, z) not in ground:
            continue
        y = ground[(x, z)]
        if (x, y, z) not in taken and material(block(x, y, z)) in ghost and washable(block(x, y + 1, z)):
            out[(x, y, z)] = BANK
    return out


@functools.lru_cache(maxsize=2)
def _waterway_lines(files: tuple, frame: str) -> tuple:
    """Every waterway line in the map clips, as ``(way id, tags, points, length)``.

    @param files: ``((path, mtime_ns, size), ...)`` of the clips
    @param frame: content of the world frame the points are projected with
    """
    from world_frame import osgb_to_mc, transform_epsg
    lines, seen = [], set()
    for path, _mtime, _size in files:
        raw = Path(path).read_text(encoding='utf-8')
        if 'waterway' not in raw:
            continue
        for feature in json.loads(raw)['features']:
            geometry, tags = feature.get('geometry'), tags_of(feature['properties'])
            ref = str(tags.get('osm_id') or tags.get('osm_way_id') or '')
            if not geometry or not ref or tags.get('waterway') not in HALF_WIDTHS:
                continue
            parts = {'LineString': lambda c: [c], 'MultiLineString': list}.get(geometry['type'], lambda c: [])
            for part in parts(geometry['coordinates']):
                key = (ref, json.dumps(part))
                if len(part) > 1 and key not in seen:
                    seen.add(key)
                    lines.append((ref, tags, [tuple(c[:2]) for c in part]))
    if not lines:
        return ()
    projected = iter(transform_epsg([c for _r, _t, part in lines for c in part], 'EPSG:4326', 'EPSG:27700'))
    out = []
    for ref, tags, part in lines:
        pts = [tuple(osgb_to_mc(*next(projected))) for _ in part]
        out.append((ref, tags, pts, sum(math.dist(a, b) for a, b in zip(pts, pts[1:]))))
    return tuple(out)


def _reaches(pts, cell) -> bool:
    """True when the channel searched for along a line can lie in a cell."""
    x0, z0, x1, z1 = cellmath.bounds(cell, SEARCH + math.ceil(max(HALF_WIDTHS.values())))
    x1, z1 = x1 + 1, z1 + 1
    for (ax, az), (bx, bz) in zip(pts, pts[1:]):
        lo, hi = 0.0, 1.0        # clip the segment to the box
        for a, d, low, high in ((ax, bx - ax, x0, x1), (az, bz - az, z0, z1)):
            if not d:
                if not low <= a <= high:
                    break
                continue
            near, far = sorted(((low - a) / d, (high - a) / d))
            lo, hi = max(lo, near), min(hi, far)
        else:
            if lo <= hi:
                return True
    return False


def waterways(cell: tuple[int, int], clips: Path | None = None) -> dict:
    """Waterway lines whose channel can lie in a cell: ``{osm way id: (tags, points)}``.

    Reads the source clips and writes no cache. Clips cut a way at their own edges, so the
    longest geometry reaching the cell counts.

    @param cell: ``(tx, tz)``
    @param clips: vector-map clip tree (default: the active world's)
    @raises FileNotFoundError: no clip tree
    """
    if clips is None:
        from vector_map_clips import vector_map_clip_root
        clips = vector_map_clip_root()
    from world_frame import load_frame
    files = tuple((str(p), p.stat().st_mtime_ns, p.stat().st_size) for p in sorted(Path(clips).glob('*/*.geojson')))
    ways: dict = {}
    for ref, tags, pts, length in _waterway_lines(files, json.dumps(load_frame(), sort_keys=True, default=str)):
        if (ref not in ways or length > ways[ref][2]) and _reaches(pts, cell):
            ways[ref] = (tags, pts, length)
    return {ref: (tags, pts) for ref, (tags, pts, _) in sorted(ways.items())}


def open_waterways(cell: tuple[int, int], clips: Path | None = None) -> dict:
    """The :func:`waterways` that get water: the ways a cell's stream step must cover."""
    return {ref: way for ref, way in waterways(cell, clips).items() if not open_way_reason(way[0])}


def lidar_ground(columns) -> tuple[dict, dict]:
    """Lidar ground Y (the height ghost terrain is built to) of each column.

    @returns: ``({(x, z): y}, {(tx, tz): why})``, the second for cells without cached heights
    """
    from lidar_provider import default_heights
    by_cell: dict = {}
    for q in columns:
        by_cell.setdefault(cellmath.cell_of(*q), []).append(q)
    out, missing = {}, {}
    for cell, members in sorted(by_cell.items()):
        x0, z0, x1, z1 = cellmath.bounds(cell)
        try:
            ground = default_heights(x0, z0, x1, z1)['ground_y']
        except (LookupError, OSError) as exc:
            missing[cell] = str(exc)
            continue
        for x, z in members:
            y = int(ground[x - x0][z - z0])
            if y > 0:
                out[(x, z)] = y
    return out, missing


def has_lidar(cell) -> bool:
    """True when a cell's lidar heights are there to plan from (the read :func:`lidar_ground` makes)."""
    return not lidar_ground([tuple(cellmath.bounds(cell)[:2])])[1]


def surface_columns(features, vmap) -> set:
    """Columns of mapped surfaces water must not replace, in one cell's vector map.

    Every highway line that is not a bridge or tunnel (service roads, tracks and unpaved ones
    included), every ground kind other than grass, paved areas, car parks and water polygons.

    @param features: ``load_osm`` rows
    @param vmap: the cell's ``OSMGround``
    """
    out = set(vmap.water) | set(vmap.feat) | set(vmap.steps) | set(vmap.open_paved)
    out |= {q for q, kind in vmap.kind.items() if kind != 'grass'}
    for area in vmap.parking_areas:
        out |= area
    for tags, geom, pts in features:
        highway = tags.get('highway')
        if (geom != 'line' or not highway or tags.get('bridge') in ('yes', 'viaduct')
                or tags.get('tunnel') == 'yes' or str(tags.get('layer', '')).startswith('-')):
            continue
        out |= set(line_cells(pts, (PATH_WIDTH.get(highway) or road_width(tags)) / 2))
    return out


def map_columns(columns) -> set:
    """Mapped surfaces, footprints and water polygons near ``columns``."""
    from ground_sources import OSMGround
    from osm_footprints import OSMIndex
    excluded = set(OSMIndex().cells())
    cells = sorted({cellmath.cell_of(*q) for q in columns})
    features = load_osm_cells(cells)
    # A water or pedestrian polygon read for one cell counts in every cell it covers, and can be
    # far larger than the stream: rasterise each cell's share, never the whole polygon (#738).
    areas: dict = {}
    for cell in cells:
        areas.update((repr(g), g) for tags, geom, g in features[cell] if geom == 'poly' and is_open_area(tags))
        excluded |= surface_columns(features[cell], OSMGround(cell, features[cell], clip_areas=True))
    for polys in areas.values():
        for cell in cells:
            excluded |= poly_cells(polys, cellmath.bounds(cell))
    return excluded


def missing_terrain(cell, path, half: float, ground: dict, block, bare, *, faces=(), no_lidar=(),
                    bankless=frozenset(), excluded=frozenset(), search=SEARCH) -> list:
    """Cells whose missing terrain can keep a cell's stretch of stream dry.

    A cell counts where the water ribbon or a skipped pool's open face meets it and it has no lidar
    heights, unread blocks, or no ghost or real ground and nothing solid; or where the search for the
    channel's banks ran into missing lidar. Such a stretch is not dry for good, so the step must stay
    open.

    @param path: traced points
    @param half: half the water ribbon's width
    @param bare: ``callable(cell) -> bool``, True when the cell has no ghost or real ground
    @param faces: ``(x, y, z)`` open faces of the cell's skipped pools
    @param no_lidar: cells without cached heights
    @param bankless: path indexes that are not a channel
    @param excluded: columns that never get water
    @param search: the trace's search width
    @returns: ``[(tx, tz), ...]``, sorted
    """
    cell, out = tuple(cell), set()
    ribbon = corridor_columns(path, half)[0] if len(path) > 1 else {}
    beside = {(x + dx, z + dz) for x, z in ribbon if (x, z) not in excluded and cellmath.cell_of(x, z) == cell
              for dx, dz in cellmath.N4}
    checks = [(x, ground.get((x, z)), z) for x, z in beside] + list(faces)
    for x, y, z in checks:
        other = cellmath.cell_of(x, z)
        if other in out:
            continue
        if (x, z) not in ground:
            if other in no_lidar:
                out.add(other)
            continue
        state = block(x, y, z)
        if state is None or (not holds(state) and bare(other)):
            out.add(other)
    reach = max(search, 6) + 1
    for i in bankless:
        x, z = _column(path[i])
        if cellmath.cell_of(x, z) == cell:
            out |= {c for c in no_lidar if (b := cellmath.bounds(c, reach))[0] <= x <= b[2] and b[1] <= z <= b[3]}
    return sorted(out)


class WayPlan(NamedTuple):
    """One way's step in one cell."""

    plan: object | None      # site_kit.Plan, or None: nothing to build
    consent: dict            # {(x, z): plans whose blocks it replaces}
    waiting: list            # 'tx,tz' of the cells whose stream step must land first
    terrain: list            # 'tx,tz' of the cells whose terrain must land first
    lidar: list | tuple = ()  # 'tx,tz' of the cells whose lidar heights are lacking


def plan_name(ref: str, cell, reg) -> str | None:
    """The plan name of a way's next run in a cell, or None when its step is done.

    A step left waiting on another cell adds to the pools already built, under the next free name.

    @param ref: map way id
    @param reg: cell journal
    """
    from cell_readiness import stream_steps
    base = PLAN_PREFIX + clip_plan_id(f'w{ref}', cell)
    live = {e.plan for e in reg.entries(cells=[cell]) if e.kind == 'build' and not e.undone}
    if base not in live:
        return base
    if not stream_steps(reg, cell, [f'w{ref}']):
        return None
    return next(name for n in range(2, len(live) + 3) if (name := f'{base}_{n}') not in live)


def restore_command(cell: str, ref: str) -> str:
    """The command that takes back a declined way in a ``tx,tz`` cell, as printed to the user."""
    return cellmath.cell_command('cell_registry.py --world <world> restore-stream', cell,
                                 options=f'--way {ref} --reason R')


def way_plan(ref: str, tags: dict, pts, cell, world, reg, *, search=SEARCH, half=None) -> WayPlan | None:
    """Plan one way's pools for one cell, and print what was decided.

    @returns: the :class:`WayPlan`, or None when the way needs no step (it gets no water, it is
        declined in the cell, or its step is journalled)
    """
    from cell_readiness import declined_streams
    from site_kit import Plan

    name = plan_name(ref, cell, reg)
    head = f'way {ref} (waterway={tags.get("waterway")})'
    reason = open_way_reason(tags)
    if reason:
        print(f'{head}: skipped, {reason}')
        return None
    declined = declined_streams(reg, cell).get(f'w{ref}')
    if declined is not None:
        print(f'{head}: declined in cell {cell[0]},{cell[1]} ({declined}); '
              f'{restore_command(f"{cell[0]},{cell[1]}", ref)} takes that back')
        return None
    if name is None:
        print(f'{head}: {PLAN_PREFIX}{clip_plan_id(f"w{ref}", cell)} is already journalled; '
              'undo it before planning it again')
        return None
    half = half or half_width(tags)
    band, _ = corridor_columns(pts, 2 * search + half + WEIR_REACH + 1)
    ground, missing = lidar_ground(band)
    excluded = map_columns(band)
    path, bankless = trace_channel(pts, ground, search, excluded)
    around, _ = corridor_columns(path, half + WEIR_REACH)
    strip = column_ring(line_cells(pts, STRIP))
    positions = {(x, y, z) for x, z in set(around) | column_ring(around) | strip if (x, z) in ground
                 for y in range(ground[(x, z)] - MAX_WEIR - 1, ground[(x, z)] + MAX_WEIR + 3)}
    taken, yielding = split_owned(reg.owned(positions, real_only=True),
                                  lambda owner: next(e.pass_ for e in reversed(reg.entries(plan=owner))
                                                     if e.kind == 'build'))
    shut = {c for c in {cellmath.cell_of(*q) for q in around} if f'w{ref}' in declined_streams(reg, c)}
    pools, skips = plan_pools(path, ground, world.block, half=half, bankless=bankless, excluded=excluded,
                              taken=taken, barred={q for q in around if cellmath.cell_of(*q) in shut})
    here = [p for p in pools if pool_cell(p) == tuple(cell)]
    elsewhere = Counter(pool_cell(p) for p in pools if pool_cell(p) != tuple(cell))
    skipped = [s for s in skips if s.cell == tuple(cell)]
    waiting = [f'{tx},{tz}' for tx, tz in sorted({s.waits_on for s in skipped if s.waits_on})]
    mapped = line_cells(pts, search + 1)
    offsets = sorted(mapped[q][0] for p in path
                     if cellmath.cell_of(*(q := _column(p))) == tuple(cell) and q in mapped)
    if offsets:
        print(f'{head}: traced channel lies {offsets[len(offsets) // 2]:.0f} blocks (median, max '
              f'{offsets[-1]:.0f}) off the mapped line in cell {cell[0]},{cell[1]}')
    print(f'{head}: cell {cell[0]},{cell[1]}: {len(here)} pools, {sum(len(p.water) for p in here)} water '
          f'columns, {sum(len(p.weirs) for p in here)} weirs; {len(skipped)} pools left dry '
          f'({sum(s.columns for s in skipped)} columns)')
    held_back = [s for s in skips if s.reason == DECLINED]
    if held_back:
        print(f'  dry: {len(held_back)} pools ({sum(s.columns for s in held_back)} columns) reach a cell where '
              'the stream is declined: ' + ', '.join(f'{tx},{tz}' for tx, tz in sorted(shut)))
    for why, n in sorted(Counter(s.reason for s in skipped if s.reason != DECLINED).items()):
        worst = max((s for s in skipped if s.reason == why), key=lambda s: s.columns)
        print(f'  dry: {n} x {why}; largest {worst.columns} columns, first open face at {worst.at}')
    gaps = missing_terrain(
        cell, path, half, ground, world.block, lambda c: reg.cell(c).ground == 'none',
        faces=[s.at for s in skipped if s.reason == 'water would spill'], no_lidar=missing, bankless=bankless,
        excluded=excluded, search=search)
    terrain = [f'{tx},{tz}' for tx, tz in gaps if (tx, tz) not in missing]
    lidar = [f'{tx},{tz}' for tx, tz in gaps if (tx, tz) in missing]
    if terrain:
        print('  waiting: the stream meets missing terrain or unread blocks in cell ' + ', '.join(terrain))
    if lidar:
        print('  waiting: the stream meets missing lidar heights in cell ' + ', '.join(lidar))
    needy = [s.waits_on for s in skipped if s.waits_on and s.waits_on not in shut]
    if needy:
        print(f'  waiting: {len(needy)} pools need the stream step of cell '
              + ', '.join(f'{tx},{tz}' for tx, tz in sorted(set(needy))))
    if here:
        print(f'  water surface Y {min(p.level for p in here)}..{max(p.level for p in here)}, one block deep')
    if elsewhere:
        print('  pools in other cells: '
              + ', '.join(f'{tx},{tz}: {n}' for (tx, tz), n in sorted(elsewhere.items())))
    for (tx, tz), why in missing.items():
        print(f'  no lidar heights, left alone: cell {tx},{tz}: {why}')
    reserved = set().union(*(p.water | p.weirs for p in pools))
    blocks = plan_blocks(here, pts, ground, world.block, cell=cell, taken=taken, reserved=reserved,
                         excluded=excluded)
    if not blocks:
        return WayPlan(None, {}, waiting, terrain, lidar)
    plan = Plan(name)
    for (x, y, z), state in sorted(blocks.items()):
        plan.set(x, y, z, state)
    plan.capture_inputs()
    consent: dict = {}
    for pos in sorted(blocks.keys() & yielding.keys()):
        consent.setdefault((pos[0], pos[2]), set()).add(yielding[pos])
    if consent:
        owners = sorted(set().union(*consent.values()))
        print(f'  replaces soil, air or plants of {", ".join(owners)} in {len(consent)} columns')
    return WayPlan(plan, {q: frozenset(owners) for q, owners in consent.items()}, waiting, terrain, lidar)


def record_nothing_built(cell, ref: str, waiting: list, terrain: list, lidar=()) -> None:
    """Journal that a way's step ran and had nothing to build in a cell (needs the site lock).

    @param waiting: ``tx,tz`` cells whose stream step must land first, or where the way is declined
    @param terrain: ``tx,tz`` cells whose terrain must land first
    @param lidar: ``tx,tz`` cells whose lidar heights are lacking
    """
    from cell_journal import Note
    from cell_readiness import declined_streams
    from cell_registry import open_registry
    from readiness_evidence import require_ready
    require_ready([cell], 'feature')
    body = json.dumps({'waiting': waiting, 'terrain': terrain, 'lidar': lidar})
    reg = open_registry(ghosts=None)
    reg.change(Note(tuple(cell), 'stream_pass', body, f'w{ref}'))
    declined = [c for c in waiting if f'w{ref}' in declined_streams(reg, parse_cell(c))]
    due = [c for c in waiting if c not in declined]
    holds = [f'the stream step of {", ".join(due)} lands'] if due else []
    holds += [f'{restore_command(c, ref)} reopens it (declined there)' for c in declined]
    print(f'  recorded: nothing to build for way {ref} in cell {cell[0]},{cell[1]}'
          + (f' until {" or once ".join(holds)}' if holds else '')
          + (f' until ground lands in {", ".join(terrain)}' if terrain else '')
          + (f' until lidar heights are there for {", ".join(lidar)}' if lidar else ''))


def parse_cell(text: str) -> tuple[int, int]:
    """``tx,tz`` as a tuple."""
    tx, tz = text.split(',')
    return int(tx), int(tz)


def main(argv=None) -> int:
    """CLI: dry run (default) or ``--apply`` the waterways of one cell.

    @returns: process exit code
    """
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--cell', required=True, type=parse_cell, help='tx,tz')
    ap.add_argument('--way', help='only this map way id (default: every waterway reaching the cell)')
    ap.add_argument('--search', type=int, default=SEARCH, choices=range(0, 17), metavar='0..16',
                    help='blocks either side of the mapped line to look for the channel')
    ap.add_argument('--half-width', type=float, help='half the water width (default: width tag or class)')
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument('--apply', action='store_true', help='write the plan (default: dry run)')
    mode.add_argument('--offline', action='store_true',
                      help='plan from the saved region files with no server call; writes nothing')
    args = ap.parse_args(argv)
    if args.half_width is not None and not 0.8 <= args.half_width <= 3:
        ap.error('--half-width must be 0.8..3')

    from cell_registry import view_registry
    from site_kit import apply, fresh_planning_world, planning_world

    ways = waterways(args.cell)
    if args.way:
        ways = {r: v for r, v in ways.items() if r == args.way.lstrip('w')}
    if not ways:
        print('no mapped waterway line reaches this cell' if not args.way else f'way {args.way} not found')
        return 1
    for ref, (tags, pts) in ways.items():
        world = planning_world() if args.offline else fresh_planning_world(strict=args.apply)
        built = way_plan(ref, tags, pts, args.cell, world, view_registry(), search=args.search,
                         half=args.half_width)
        if built is None:
            continue
        if built.plan is None:
            if args.apply:
                record_nothing_built(args.cell, ref, built.waiting, built.terrain, built.lidar)
            continue
        print(f'  {built.plan.name}: {dict(Counter(built.plan.cells.values()))}')
        if not args.offline:
            done = apply(built.plan, dry=not args.apply, cell=args.cell, modifies_by_column=built.consent,
                         meta={'kind': KIND, 'way': f'w{ref}', 'waiting': built.waiting, 'terrain': built.terrain,
                               'lidar': built.lidar})
            if args.apply and done['mismatches']:
                print(f'  {built.plan.name}: {done["mismatches"]} mismatches; stopped')
                return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
