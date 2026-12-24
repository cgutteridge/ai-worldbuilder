#!/usr/bin/env python3
"""Layered decor pass for one 128² cell — HANDOFF-LAYERED-PASSES §1 (pass 4), §2, §3.

Decor builds from a decor plan (#150): aerial/photo/map/designer barriers and street
furniture, each with shared provenance. Barriers sit anywhere but the carriageway; furniture
sits on paving or lawn, never on a carriageway, water, or a real path. A footway or path
line that crosses a plaza or other paved open area may hold a table. Building-border hedges
from the aerial and boundaries a street file records for one house may sit against a footprint; other barriers and
furniture stay clear of builds. Items the plan
cannot resolve are listed, not silently skipped. Placed only where the live block is air
(or a stem/flower, as in ADR 010) and not owned by a neighbour or by another mask, clipped to
the cell. Items stand on the true ground: the block at lidar terrain Y (``surface_probe.ground_at``), never
the live top block, so a roof or deck over the ground is not ground (#301). A column with no solid unowned
block at terrain Y is unplaced ('no ground at terrain'); an item whose own column holds a feature-owned
block from terrain up to its top (the ground block itself included) is unplaced ('feature above terrain'); where terrain is missing the live
surface is used as before. Then any wall or fence pieces of the same type that one extra block could link
(face to face, diagonal is disjoint) are joined, one block per join, repeating until none
remain; supported spots first, air/flowers only. Writes a decor mask (§3) only after a
clean readback. An empty plan (nothing to place) still lands so the cell can finish (#127).
Garden outbuildings (sheds, garages) are decor plan items too (``outbuildings.py``, #251): mapped
footprint, raw lidar blob or designer trace; each is placed whole or listed unplaced with a reason.
A shed or garage stands on one level (#446): shift up to one block, or fill at most two blocks
under a low column. Hedges, fences and walls still follow the slope.
A rejection (``rejected_items``: one column inside the item) lists that furniture or outbuilding
item unresolved with reason ``owner: not real``, ``agent: not real`` or ``unknown: not real``
(who rejected it); the placer builds nothing for it.

  python3 scripts/decor_layer.py --cell 48,-44            # dry run
  SITE_OWNER=<owner> python3 scripts/decor_layer.py --cell 48,-44 --apply
"""
from __future__ import annotations

import argparse
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any

from layer_common import (AIRS, BLOCK_KIND, cell_contains, ignored_builds,  # noqa: E402
                          is_air, neighbour_owned, neighbour_owned_states, load_masked_positions, probe_y_range)
from block_store import SCAN_VOLUME_CAP, block_id  # noqa: E402
from pass_mask import build_mask, clip_to_cell  # noqa: E402
from place_config import plan_name  # noqa: E402
from site_kit import Plan, World  # noqa: E402
import barrier_vocab as bv  # noqa: E402
import decor_overrides as dov  # noqa: E402
import decor_plan as dplan  # noqa: E402
import outbuildings as ob  # noqa: E402
from stage_timing import timed_stage
import provenance as prov  # noqa: E402
import street_furniture as sf  # noqa: E402


JOINABLE = tuple(sorted(sf.REAL_WALL_BLOCKS)) + ('iron_bars', 'spruce_fence')
NEIGHBOURS = ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1))
# Ground kinds the barrier pass must not sit on (live surface, not only map way columns):
# the carriageway (as for furniture). Paving and brick paths are fair ground for hedges and fences.


WARM_RING = 1                    # columns around each decor column warmed (join candidates sit beside pieces)


def decor_columns(decor_items, furniture_items) -> set[tuple[int, int]]:
    """Columns the decor plan can read: barrier cells and furniture spots, plus a ring."""
    cols: set[tuple[int, int]] = set()
    for item in decor_items:
        if item.get('role') == 'barrier':
            cols.update((int(c[0]), int(c[1])) for c in item.get('cells') or [])
        elif item.get('role') == ob.KIND:
            cols.update((int(c[0]), int(c[1])) for c in item.get('cells') or [])
    cols.update((int(i['x']), int(i['z'])) for i in furniture_items if i.get('kind') not in sf.ROADSIDE_KINDS)
    r = WARM_RING
    out = {(x + a, z + b) for x, z in cols for a in range(-r, r + 1) for b in range(-r, r + 1)}
    for item in furniture_items:
        if item.get('kind') in sf.FOOTPRINTS:
            x, z = int(item['x']), int(item['z'])
            r = WARM_RING + 1     # footprint radius plus the one-block shift
            out.update((x + a, z + b) for a in range(-r, r + 1) for b in range(-r, r + 1))
    r = sf.ROADSIDE_REACH + WARM_RING                    # a post moves off the road node, so its neighbourhood is read
    for i in furniture_items:
        if i.get('kind') in sf.ROADSIDE_KINDS:
            x, z = int(i['x']), int(i['z'])
            out.update((x + a, z + b) for a in range(-r, r + 1) for b in range(-r, r + 1))
    return out


class DecorColumnView:
    """Read-only block view over a world: decor columns come from a local snapshot.

    Reads at snapshotted positions never touch the live scan cache, so later reads
    cannot evict (or be evicted by) one another. Other positions fall through to ``world``.
    """

    def __init__(self, world, blocks: dict[tuple[int, int, int], str | None]):
        self.world = world
        self.blocks = blocks

    def block(self, x, y, z):
        pos = (x, y, z)
        if pos in self.blocks:
            return self.blocks[pos]
        return self.world.block(x, y, z)

    def prefetch(self, positions) -> None:
        warm = getattr(self.world, 'prefetch', None)
        if warm is not None:
            warm(positions)


def snapshot_groups(cols, per_col: int, cap: int = SCAN_VOLUME_CAP) -> list[list[tuple[int, int]]]:
    """Pack columns into groups whose bounding box times ``per_col`` fits one MCP scan (#263).

    Columns run chunk-row by chunk-row, west to east, and a group grows until its x/z
    bounding box would pass ``cap`` blocks. Dense runs share a scan (about three chunks
    at 90 levels); sparse far-apart columns shrink to separate small boxes, so a group
    never scans a big empty area.

    @param cols: iterable of ``(x, z)``
    @param per_col: y levels read per column
    @param cap: MCP scan volume limit
    @returns: groups of columns, each one scan and at most ``cap`` positions
    """
    groups: list[list[tuple[int, int]]] = []
    cur: list[tuple[int, int]] = []
    x0 = x1 = z0 = z1 = 0
    for x, z in sorted(set(cols), key=lambda c: (c[1] >> 4, c[0], c[1])):
        if cur:
            nx0, nx1, nz0, nz1 = min(x0, x), max(x1, x), min(z0, z), max(z1, z)
            if (nx1 - nx0 + 1) * (nz1 - nz0 + 1) * per_col <= cap:
                cur.append((x, z))
                x0, x1, z0, z1 = nx0, nx1, nz0, nz1
                continue
            groups.append(cur)
        cur, x0, x1, z0, z1 = [(x, z)], x, x, z, z
    if cur:
        groups.append(cur)
    return groups


def snapshot_decor_columns(world, cols):
    """Read the blocks decor planning needs once, in few bounded bulk scans.

    One up-front warm of every decor column can exceed the live store's cache cap; the
    store then clears itself on the next cold read and every later read is its own paced
    section scan (a cell with a long fence hung for an hour). Here columns are packed
    into groups that each fill one MCP scan (:func:`snapshot_groups`), warmed just
    before they are copied out, so each position is scanned once and the live cache never
    holds more than one group. Per-scan pacing, not volume, dominates (#263: 122 chunk
    scans took 145 s, of which parsing 10 s), so fewer, fuller scans are faster.

    @param world: :class:`World` or any duck; returned unchanged without ``prefetch``
    @param cols: iterable of ``(x, z)``
    @returns: a world-like with ``block`` / ``prefetch`` serving the columns from memory
    """
    if getattr(world, 'prefetch', None) is None:
        return world
    ylo, yhi = probe_y_range()
    blocks: dict[tuple[int, int, int], str | None] = {}
    for group in snapshot_groups(cols, yhi - ylo + 1):
        world.prefetch((x, y, z) for x, z in group for y in range(ylo, yhi + 1))
        for x, z in group:
            for y in range(ylo, yhi + 1):
                blocks[(x, y, z)] = world.block(x, y, z)
    return DecorColumnView(world, blocks)


def column_ground_kind(world: World, x: int, z: int, lidar_hm: Mapping[str, Any] | None = None) -> str | None:
    """Classified ground kind at the ground block of (x, z), or None if there is none.

    Ground is the block at lidar terrain Y, so a roof over the column does not make it a carriageway
    or paving; the live surface is read only where terrain is missing (#301).
    """
    from surface_probe import ground_at

    top = ground_at(world, lidar_hm, x, z)
    if not top:
        return None
    return BLOCK_KIND.get(top[1])


def on_carriageway(world: World, x: int, z: int, lidar_hm: Mapping[str, Any] | None = None) -> bool:
    """True when a barrier column would sit on the carriageway (tarmac, marking, kerb)."""
    return column_ground_kind(world, x, z, lidar_hm) in sf.ROAD_KINDS


def may_join_at(
    pos: tuple[int, int, int],
    mat: str,
    *,
    cell: tuple[int, int],
    near1: set,
    allow_near1_mats: set[str],
    owned: set,
    masked: set,
    world: World,
    keep_clear=frozenset(),
) -> bool:
    """True when ``join_pieces`` may place ``mat`` at ``pos``.

    Footprint-ring columns (``near1``) are banned by default. Only materials that
    already have ``allow_against_build`` placements (building-border hedges) may
    join into that ring. Live block must be air/flower, and the spot must not be
    owned or masked. There is no ground check: a join across a gap or over water is
    kept on purpose (``test_join_pieces_has_no_terrain_veto``, #307).

    @param pos: candidate (x, y, z)
    @param mat: joinable block id being considered
    @param cell: (tx, tz) cell bounds
    @param near1: footprint and structure columns dilated by 1
    @param allow_near1_mats: materials already placed with allow_against_build
    @param owned: neighbour-owned block positions
    @param masked: positions owned by another pass mask
    @param world: live or planning world
    @param keep_clear: shared entrance openings, routes and approach clearance columns
    @returns: whether the join candidate is allowed
    """
    xz = (pos[0], pos[2])
    if xz in keep_clear:
        return False
    if xz in near1 and mat not in allow_near1_mats:
        return False
    return (cell_contains(cell, pos[0], pos[2])
            and is_air(world.block(*pos)) and pos not in owned and pos not in masked)


def join_pieces(found: dict[tuple[int, int, int], str], live, can_place,
                present: dict[tuple[int, int, int], str] | None = None) -> dict[tuple[int, int, int], str]:
    """Extra blocks that link separate walls/fences of the same type, one block per join.

    Pieces touch only face to face (diagonal is disjoint). A candidate is an empty spot
    (`can_place(pos, mat)`) with face neighbours in two or more different pieces of one type;
    live same-type blocks next to the plan count as pieces too (`live(pos)` -> block id), as
    do `present` blocks (planned spots where that type is already standing).
    Supported candidates (solid block below, or planned) go first, then the lowest x, y, z;
    each placement merges its pieces, so later candidates that would only duplicate that
    join are dropped, and the sweep repeats until nothing more joins.
    """
    added: dict[tuple[int, int, int], str] = {}
    for mat in JOINABLE:
        nodes = {p for p, b in found.items() if b == mat}
        nodes |= {p for p, b in (present or {}).items() if b == mat}
        for p in list(nodes):
            for d in NEIGHBOURS:
                q = (p[0] + d[0], p[1] + d[1], p[2] + d[2])
                if q not in found and block_id(live(q), policy='read') == f'minecraft:{mat}':
                    nodes.add(q)
        parent = {p: p for p in nodes}

        def find(p):
            while parent[p] != p:
                parent[p] = parent[parent[p]]
                p = parent[p]
            return p

        for p in nodes:
            for d in NEIGHBOURS:
                q = (p[0] + d[0], p[1] + d[1], p[2] + d[2])
                if q in parent:
                    parent[find(p)] = find(q)
        while True:
            cands = {(p[0] + d[0], p[1] + d[1], p[2] + d[2]) for p in nodes for d in NEIGHBOURS} - nodes
            cands = [c for c in cands if can_place(c, mat) and c not in found and c not in added]

            def supported(c):
                below = (c[0], c[1] - 1, c[2])
                return below in found or below in added or not is_air(live(below))
            cands.sort(key=lambda c: (not supported(c), c))
            placed = False
            for c in cands:
                roots = {find((c[0] + d[0], c[1] + d[1], c[2] + d[2]))
                         for d in NEIGHBOURS if (c[0] + d[0], c[1] + d[1], c[2] + d[2]) in parent}
                if len(roots) < 2:
                    continue
                added[c] = mat
                parent[c] = c
                nodes.add(c)
                for r in roots:
                    parent[r] = c
                placed = True
                break
            if not placed:
                break
    return added


def level_and_shift(attempt, x: int, z: int) -> dict:
    """Find level support, then try fill at the original anchor (decor #444/#446).

    ``attempt(x, z, support=None)`` checks every guard and returns ``reason``
    (None on success), ``ground`` (column -> (Y, material)) and ``ground_spread``.
    Only an uneven-ground failure permits movement. All eight adjacent columns
    are eligible, nearest first. For a fill retry, this helper supplies level
    ``tops``, support ``voxels`` and ``ground_fill`` metadata; the callback must
    check the support voxels as well as its raised recipe before accepting it.
    """
    result = attempt(x, z)
    result['at'] = (x, z)
    if result['reason'] != 'uneven ground':
        return result
    candidates = sf.roadside_candidates(x, z, reach=2)
    for q in candidates:
        if max(abs(q[0] - x), abs(q[1] - z)) != 1:
            continue
        shifted = attempt(*q)
        if shifted['reason'] is None:
            shifted['at'] = q
            shifted['original_ground_spread'] = result['ground_spread']
            return shifted
    if result['ground_spread'] > 2:
        return result
    ground = result['ground']
    level = max(top[0] for top in ground.values())
    fills = []
    voxels = {}
    for q, (y, material) in ground.items():
        if y < level:
            fills.append({'column': list(q), 'blocks': level - y, 'block': material})
            for height in range(y + 1, level + 1):
                voxels[(q[0], height, q[1])] = material
    support = {'tops': dict.fromkeys(ground, level), 'voxels': voxels,
               'ground_fill': {'columns': fills, 'blocks_added': len(voxels),
                               'max_depth': result['ground_spread']}}
    result = attempt(x, z, support=support)
    result['at'] = (x, z)
    return result


# Narrow mapped lines. A sidewalk is a real footpath. Cycleway, bridleway and a
# pedestrian street stay blocked even where they cross a plaza.
_PLAZA_FOOTPATH_CLASSES = frozenset({'footway', 'path'})


def way_columns(
    *,
    railway=(),
    road=(),
    feat: Mapping | None = None,
    water=(),
    water_line=(),
    path_lines: Sequence | None = None,
    open_paved=(),
) -> set[tuple[int, int]]:
    """Columns decor must not stand on: carriageway, water, and path lines.

    ``feat`` maps a column to the 1-based id of the path line in ``path_lines``
    (the same id ``OSMGround`` stores). Every such column is blocked, except a
    ``footway`` or ``path`` line (not a sidewalk) whose column also lies in
    ``open_paved`` — a pedestrian area or ``area:highway`` polygon. That is the
    one-block footpath line drawn across a plaza or paved open area; a table may
    stand on it. A footway anywhere else is a real footpath and stays blocked, as
    do a cycleway, a carriageway and water.

    Pass an empty ``open_paved`` to keep every path line. Outbuildings, barriers
    and woodland do that. Furniture passes the plaza columns.

    @param railway: reserved railway columns
    @param road: carriageway columns
    @param feat: ``{(x, z): path-line id}``; a column absent from this map has no line id
    @param water: water-polygon columns
    @param water_line: waterway-line columns
    @param path_lines: path lines in feat-id order (``OSMGround.path_lines``)
    @param open_paved: pedestrian-area and area:highway columns
    @returns: columns to refuse
    """
    blocked = set(railway) | set(road) | set(water) | set(water_line)
    paved = set(open_paved)
    lines = list(path_lines or ())
    for column, fid in _feat_pairs(feat):
        if column in blocked or _plaza_footpath(column, fid, lines, paved):
            continue
        blocked.add(column)
    return blocked


def _feat_pairs(feat):
    """Yield ``(column, line id)`` from a feat map, or from a bare column set.

    A set has no line id, so every column stays blocked. An empty set yields nothing.

    @param feat: ``OSMGround.feat`` or a set of columns
    @returns: ``(column, fid or None)`` pairs
    """
    if isinstance(feat, Mapping):
        return feat.items()
    return ((column, None) for column in feat or ())


def _plaza_footpath(column, fid, lines: Sequence, paved: set) -> bool:
    """True when this path-line column is a footpath crossing a paved open area.

    @param column: ``(x, z)``
    @param fid: 1-based index into ``lines``
    @param lines: path-line records with ``highway`` and ``footway``
    @param paved: plaza and other paved-open columns
    @returns: whether furniture may stand on the column
    """
    if column not in paved or isinstance(fid, bool) or not isinstance(fid, int):
        return False
    if not 1 <= fid <= len(lines):
        return False
    line = lines[fid - 1]
    if line.get('footway') == 'sidewalk':
        return False
    return line.get('highway') in _PLAZA_FOOTPATH_CLASSES


def ground_fill_cap(placed: int, depth: int) -> int:
    """How many items placed in one pass may use a fill of ``depth`` blocks.

    One-block fills are capped at 30 percent and two-block fills at 10 percent,
    rounded up, and at least one so a small cell can still fill a single item.
    Furniture and outbuildings each apply this to their own placed set.

    @param placed: items placed in this pass, including those with no fill
    @param depth: 1 or 2
    @returns: maximum count for that depth
    """
    numerator = {1: 3, 2: 1}[depth]
    return max(1, (placed * numerator + 9) // 10)


def furniture_fill_summary(report: list[dict], unplaced: list[dict]) -> dict:
    """Cell shares use the final placed-item denominator, including unfilled items."""
    total = len(report)
    counts = Counter(r.get('ground_fill', {}).get('max_depth', 0) for r in report)
    return {'items_placed': total, 'filled_by_1': counts[1], 'filled_by_2': counts[2],
            'share_1': counts[1] / total if total else 0,
            'share_2': counts[2] / total if total else 0,
            'refused_for_cap': sum(r['provenance']['unresolved_reason'] == 'ground fill cell cap'
                                   for r in unplaced)}


def place_furniture(
    cell: tuple[int, int],
    items: list[dict],
    world: World,
    *,
    way: set,
    near1: set,
    owned: set,
    masked: set,
    lidar_hm: Mapping[str, Any] | None = None,
    keep_clear: set | frozenset = frozenset(),
    barrier_voxels: Mapping[tuple[int, int, int], str] | None = None,
    rejected_items: Sequence = (),
    fallbacks: Sequence[Mapping[str, Any]] = (),
) -> tuple[dict[tuple[int, int, int], str], list[dict], list[dict]]:
    """Place street-furniture recipes on any non-carriageway surface column.

    A kind is a footprint of columns about the item's anchor (:func:`street_furniture.footprint`; a
    single-column kind is one column, a picnic table nine), placed whole or refused whole
    (``docs/specs/decor-furniture-footprints.md``, #305). Every footprint column must pass: inside the
    cell (``crosses the cell edge`` when only the anchor is), off columns in ``way`` (a real
    path, carriageway or water; :func:`way_columns` has already let a footway or path line
    across a plaza through), off
    columns against a build (``near1``; ``allow_against_build`` lifts it), off ``keep_clear``
    (route, clearance and entrance-opening columns), off the carriageway (road, marking, kerb) and on
    level lidar ground (spread 0). On uneven ground try all eight neighbouring anchors, then
    fill low columns at the original anchor using their local surface material, at most two
    blocks per column, never cutting. One- and two-block fills have separate cell caps of
    ceil(30%) and ceil(10%) of final placed items (at least one), smallest fills first.
    Barriers are excluded. Each voxel, including support fill, must be air, not
    owned or masked, not already taken by another furniture item (``overlaps another furniture
    item``) and, for a multi-block kind, not a planned barrier block (``overlaps a planned barrier``).
    Failed rows are returned as unplaced plan-shaped dicts, with ``blocked_column`` on a multi-block one.
    A rejected column inside the item (anchor or footprint) is unplaced with the reason naming who
    rejected it (:data:`street_furniture.NOT_REAL_REASONS`) and builds nothing.

    A ``street_lamp`` stands at the row's ``height`` (:func:`street_furniture.set_lamp_heights`); a
    block overhead shortens it (row ``shortened_from``), down to ``LAMP_MIN_HEIGHT``. With less
    clearance than that it is unplaced, like any other blocked item.

    Road-edge kinds (#334): ``traffic_signals`` and ``crossing`` come from OSM nodes on the carriageway, so
    each stands at the nearest column (within :data:`street_furniture.ROADSIDE_REACH` blocks) that passes
    every check above, reported with ``placed_at`` (``x``, ``z`` stay the mapped node) or refused with
    ``no kerbside column within N blocks``. ``traffic_island`` (mapped only) skips the path-line and
    carriageway refusals and stands where mapped.

    @param cell: (tx, tz)
    @param items: ``{x,z,kind,source}`` from the decor plan; ``rotation`` (degrees clockwise) for a multi-block kind
    @param world: live or planning world
    @param way: carriageway, water and real path columns (:func:`way_columns`)
    @param near1: footprint and structure columns dilated by 1
    @param owned: neighbour-owned block positions
    @param masked: positions owned by another pass mask
    @param lidar_hm: lidar height map; items stand on the block at terrain Y (:func:`surface_probe.ground_at`),
                     not on a roof over it; the live surface is used only where terrain is missing
    @param keep_clear: columns no furniture may use (entrance openings, door routes, clearance)
    @param barrier_voxels: blocks already planned by the barrier pass; a multi-block item refuses to replace them
    @param rejected_items: rejections (:func:`street_furniture.rejected_items`); a column inside
        the item is unplaced with that rejection's reason and builds nothing
    @returns: (placements, report rows that were placed, unplaced rows with reasons)
    """
    from surface_probe import ground_at, ground_missing_reason, raised_over_terrain, terrain_y

    found: dict[tuple[int, int, int], str] = {}
    report: list[dict] = []
    unplaced: list[dict] = []

    def attempt(item, x, z, support=None):
        """Check an entire recipe and its support without changing the world."""
        kind = item['kind']
        allow = bool(item.get('allow_against_build'))
        multi = kind in sf.FOOTPRINTS
        rotation = int(item.get('rotation') or 0) % 360 if multi else 0
        rows = sf.footprint(kind, rotation, item.get('height'))
        columns = list(dict.fromkeys((x + dx, z + dz) for dx, dz, _dy, _block in rows))
        result = {'voxels': None, 'tops': {}, 'columns': columns, 'reason': None, 'shortened_from': None,
                  'bad': None, 'ground_spread': None, 'ground_fill': None}

        def refuse(reason, bad=None):
            result.update(reason=reason, bad=bad)
            return result

        if not cell_contains(cell, x, z):
            return refuse('outside cell')
        edge = next((q for q in columns if not cell_contains(cell, *q)), None)
        if edge is not None:
            return refuse('crosses the cell edge', edge)
        ground = {q: ground_at(world, lidar_hm, *q, owned, masked) for q in columns}
        result['ground'] = ground
        tops = {q: top[0] for q, top in ground.items() if top is not None}
        result['tops'] = tops
        if len(tops) == len(columns):
            result['ground_spread'] = max(tops.values()) - min(tops.values())
        checks = [(lambda q: q in keep_clear, 'entrance opening or route reserved')]
        if kind not in sf.ON_ROAD_KINDS:
            checks.append((lambda q: q in way, 'on path/road/water column'))
        checks.append((lambda q: q in near1 and not allow, 'against build'))
        if kind not in sf.ON_ROAD_KINDS:
            checks.append((lambda q: column_ground_kind(world, *q, lidar_hm) in sf.ROAD_KINDS, 'on carriageway'))
        if 'winners' in item:      # a restored neighbour may not shift onto a vetoed column either
            checks += [(lambda q, r=reason: sf.veto_reason({'x': q[0], 'z': q[1]}, rejected_items) == r,
                        reason) for reason in sf.NOT_REAL_REASONS]
        for test, reason in checks:
            bad = next((q for q in columns if test(q)), None)
            if bad is not None:
                return refuse(reason, bad)
        for q in columns:
            if ground[q] is None:
                return refuse(ground_missing_reason(lidar_hm, *q, owned), q)
        spread = result['ground_spread']
        low = min(tops, key=tops.get)
        if spread and support is None:
            return refuse('uneven ground', low)
        voxels: dict[tuple[int, int, int], str] = {}
        if support is not None:
            voxels.update(support['voxels'])
            result['ground_fill'] = support['ground_fill']
            result['original_ground_spread'] = spread
            result['ground_spread'] = 0
            tops = support['tops']
            result['tops'] = tops
        if kind == 'street_lamp':
            # A canopy or other block overhead shortens the lamp; it does not drop a recorded one.
            clear = 0
            for _dx, _dz, dy, _block in rows:
                pos = (x, tops[(x, z)] + dy, z)
                if pos in owned or pos in found or pos in masked or not is_air(world.block(*pos)):
                    break
                clear = dy
            if sf.LAMP_MIN_HEIGHT <= clear < len(rows):
                rows = sf.footprint(kind, height=clear)
                result['shortened_from'] = item.get('height') or sf.LAMP_HEIGHT
        for dx, dz, dy, block in rows:
            pos = (x + dx, tops[(x + dx, z + dz)] + dy, z + dz)
            voxels[pos] = block
        for pos in voxels:
            why = ''
            if pos in owned:
                why = 'feature above terrain'              # a feature's own block stands in this column over the ground
            elif pos in found:
                why = 'overlaps another furniture item'
            elif multi and pos in (barrier_voxels or ()):
                why = 'overlaps a planned barrier'
            elif not is_air(world.block(*pos)) or pos in masked:
                why = 'blocked by live or owned block'
            if why:
                # A refused fill still reports the measured, unmodified ground.
                result['ground_spread'] = spread
                result['ground_fill'] = None
                return refuse(why, (pos[0], pos[2]))
        result['voxels'] = voxels
        return result

    deferred = []
    accepted = []

    def place(item, allow_fill=False):
        x, z, kind = int(item['x']), int(item['z']), item['kind']
        multi = kind in sf.FOOTPRINTS
        rotation = int(item.get('rotation') or 0) % 360 if multi else 0
        result = level_and_shift(lambda a, b, support=None: attempt(item, a, b, support), x, z)
        if result['reason'] is not None and kind in sf.ROADSIDE_KINDS and result['reason'] != 'outside cell':
            # The mapped node is on the road: stand the post at the nearest column the checks accept.
            for q in sf.roadside_candidates(x, z):
                candidate = attempt(item, *q)
                if candidate['reason'] is None:
                    result = {**candidate, 'at': q}
                    break
            else:
                result.update(reason=f'no kerbside column within {sf.ROADSIDE_REACH} blocks', bad=None)
        voxels, tops, columns = result['voxels'], result['tops'], result['columns']
        why, bad, at = result['reason'], result['bad'], result['at']
        if why is not None:
            row = dplan.mark_unplaced(item, why)
            row['ground_spread'] = result['ground_spread']
            if multi and bad is not None:
                row['blocked_column'] = list(bad)
            unplaced.append(row)
            return
        if result['ground_fill'] and not allow_fill:
            deferred.append((item, result['ground_fill']))
            return
        found.update(voxels)
        row = {'x': x, 'z': z, 'kind': kind, 'source': item.get('source', 'map'),
               'blocks': len(voxels), 'ground_spread': result['ground_spread']}
        if kind == 'street_lamp':
            row['height'] = max(y for _x, y, _z in voxels) - tops[at]
            if result['shortened_from']:
                row['shortened_from'] = result['shortened_from']
        if result['ground_fill']:
            row['ground_fill'] = result['ground_fill']
        if 'original_ground_spread' in result:
            row['original_ground_spread'] = result['original_ground_spread']
        if at != (x, z):
            row['placed_at'] = list(at)                    # x, z stay the mapped node
        if multi:
            row['rotation'] = rotation
            row['footprint'] = [list(q) for q in columns]
        if terrain_y(lidar_hm, *at) is not None:
            row['on_terrain'] = True
            row['moved_to_terrain'] = any(
                terrain_y(lidar_hm, *q) is not None and raised_over_terrain(world, q[0], q[1], tops[q])
                for q in columns)
        if item.get('note'):
            row['note'] = item['note']
        if item.get('plan_id'):
            row['plan_id'] = item['plan_id']
        report.append(row)
        accepted.append((item, row, voxels))

    for item in items:
        reason = sf.veto_reason(item, rejected_items)
        if reason:
            unplaced.append(dplan.mark_unplaced(item, reason))
            continue
        place(item)
    for item, _fill in sorted(deferred, key=lambda entry: (entry[1]['max_depth'], entry[1]['blocks_added'])):
        place(item, allow_fill=True)

    # Removing an item shrinks the denominator: recheck both caps until stable.
    while True:
        over = []
        for depth in (1, 2):
            filled = [entry for entry in accepted if entry[1].get('ground_fill', {}).get('max_depth') == depth]
            if len(filled) > ground_fill_cap(len(report), depth):
                over.extend(filled)
        if not over:
            break
        entry = max(over, key=lambda e: (e[1]['ground_fill']['max_depth'], e[1]['ground_fill']['blocks_added']))
        item, row, voxels = entry
        accepted.remove(entry)
        report.remove(row)
        for pos in voxels:
            del found[pos]
        refused = dplan.mark_unplaced(item, 'ground fill cell cap')
        refused['ground_spread'] = row['original_ground_spread']
        refused['blocked_column'] = row['ground_fill']['columns'][0]['column']
        refused['required_ground_fill'] = row['ground_fill']
        unplaced.append(refused)
    # A suppressed neighbour stands in when none of its mapped winners placed. No ground fill,
    # so the caps above still hold.
    placed = {(row['kind'], row['x'], row['z']) for row in report}
    for item in fallbacks:
        if placed.intersection(item['winners']):
            continue
        if any(sf.veto_reason({'x': x, 'z': z}, rejected_items) for _, x, z in item['winners']):
            continue                          # the rejection is of the object, not just one column
        reason = sf.veto_reason(item, rejected_items)
        if reason:
            unplaced.append(dplan.mark_unplaced(item, reason))
            continue
        waiting = len(deferred)
        place(item)
        if len(deferred) > waiting:
            unplaced.append(dplan.mark_unplaced(item, 'uneven ground'))
    return found, report, unplaced


def is_house_boundary(item: Mapping[str, Any]) -> bool:
    """Whether a barrier row or item is a boundary recorded for one house (a street-file override)."""
    return (item.get('scope') or {}).get('layer') == 'property'


FLIGHT_MAX = 16      # columns followed out from a door along its steps
FACING_WAYS = {'north': (0, -1), 'south': (0, 1), 'west': (-1, 0), 'east': (1, 0)}


def step_flight(states: Mapping[tuple[int, int, int], str], door: tuple[int, int, int], way: tuple[int, int],
                lidar_hm=None) -> list[tuple[int, int]]:
    """Columns of one straight flight of stair or slab steps from a door down to the ground, and its foot.

    Each column outward must hold a feature block level with the last one or one lower, with two
    clear blocks above it. Stairs must rise back towards the door. A flight that ends well above the
    terrain, such as a balcony floor, gives nothing.

    @param states: ``{(x, y, z): block state}`` of landed features
    @param door: lower door half ``(x, y, z)``
    @param way: ``(dx, dz)`` from the door to the side being followed
    @param lidar_hm: lidar height map; without terrain at the last step the flight counts
    @returns: ``[(x, z), ...]`` from the door's neighbour to the foot; empty without a flight
    """
    from surface_probe import terrain_y

    x, y, z = door
    dx, dz = way
    level, columns, last, stepped = y - 1, [], None, False
    uphill = next(name for name, way_of in FACING_WAYS.items() if way_of == (-dx, -dz))
    for k in range(1, FLIGHT_MAX + 1):
        q = (x + k * dx, z + k * dz)
        columns.append(q)
        clear = {by: is_air(states.get((q[0], by, q[1]), 'minecraft:air')) for by in range(level - 1, level + 3)}
        top = next((by for by in (level, level - 1) if not clear[by]), None)
        if top is None or not (clear[top + 1] and clear[top + 2]):
            break
        state = str(states[q[0], top, q[1]])
        block = block_id(state, policy='read')
        stair = block.endswith('_stairs')
        if stair and ('half=top' in state or f'facing={uphill}' not in state):
            break
        step = stair or (block.endswith('_slab') and 'type=double' not in state)
        stepped = stepped or step
        if step or (stepped and top < level):
            last = (k, top, q)
        level = top
    if last is None:
        return []
    k, top, q = last
    terrain = terrain_y(lidar_hm, *q)
    return columns[:k + 1] if terrain is None or top - terrain <= 2 else []


def entrance_columns(states: Mapping[tuple[int, int, int], str], lidar_hm=None) -> set[tuple[int, int]]:
    """Columns a wall must leave open: doorways, their step flights and the foot of their steps.

    Both sides of each ground-level door and the foot of stairs within three columns of it count.
    A straight flight of stairs or slabs leading down from any door counts in full
    (:func:`step_flight`), however high the door or long the flight.

    @param states: ``{(x, y, z): block state}`` of landed features (``neighbour_owned_states``)
    @param lidar_hm: lidar height map; doors and steps away from terrain level are ignored
    @returns: ``{(x, z)}``
    """
    from surface_probe import terrain_y

    def at_ground(x, y, z):
        terrain = terrain_y(lidar_hm, x, z)
        return terrain is None or -1 <= y - terrain <= 3

    doors, steps, flights = {}, [], set()
    for (x, y, z), state in states.items():
        block = block_id(state, policy='read').removeprefix('minecraft:')
        way = next((d for name, d in FACING_WAYS.items() if f'facing={name}' in str(state)), None)
        if way is None:
            continue
        if block.endswith('_door') and 'half=lower' in str(state):
            for s in (1, -1):               # door states face out of houses but into some shops
                flights.update(step_flight(states, (x, y, z), (s * way[0], s * way[1]), lidar_hm))
            if at_ground(x, y, z):
                doors[x, z] = way
        elif block.endswith('_stairs') and 'half=top' not in str(state) and at_ground(x, y, z):
            steps.append((x, z, way))
    clear = flights | {(x + s * dx, z + s * dz) for (x, z), (dx, dz) in doors.items() for s in (1, -1)}
    # Stairs also make sills and eaves, so only those within three columns of a door are its steps.
    near_door = {(x + a, z + b) for x, z in doors for a in range(-3, 4) for b in range(-3, 4)}
    clear |= {(x - dx, z - dz) for x, z, (dx, dz) in steps if (x, z) in near_door}   # stairs face uphill
    return clear


def standing_columns(states: Mapping[tuple[int, int, int], str], lidar_hm=None) -> set[tuple[int, int]]:
    """Columns where a landed feature owns a block from terrain level to head height.

    An eave overhead or a foundation below does not count: a wall can stand there.

    @param states: ``{(x, y, z): block state}`` of landed features (``neighbour_owned_states``)
    @param lidar_hm: lidar height map; a column without terrain counts whatever its height
    @returns: ``{(x, z)}``
    """
    from surface_probe import terrain_y

    found = set()
    for x, y, z in states:
        terrain = terrain_y(lidar_hm, x, z) if (x, z) not in found else None
        if terrain is None or 0 <= y - terrain <= 3:
            found.add((x, z))
    return found


def boundary_refusals(placed: Sequence[Mapping[str, Any]], unplaced: Sequence[Mapping[str, Any]]) -> list[dict]:
    """Per property and boundary layer, how many columns in this cell are placed and why others are refused.

    The layer says where the boundary comes from: ``property`` is recorded for that house; ``street``,
    ``class`` and ``district`` are inferred; ``aerial`` is a hedge strip read from imagery.

    @param placed: barrier report rows, one per placed column
    @param unplaced: unplaced plan items with their reason
    @returns: rows ``{street, property, layer, planned, refused: {reason: columns}}`` with a refusal, by address
    """
    counts: dict[tuple[str, str, str], Counter] = {}

    def key(scope):
        return scope.get('street') or '', scope['property'], scope.get('layer') or 'unknown'

    for row in placed:
        scope = row.get('scope') or {}
        if scope.get('property'):
            counts.setdefault(key(scope), Counter())[''] += 1
    for item in unplaced:
        scope = item.get('scope') or {}
        reason = (item.get('provenance') or {}).get('unresolved_reason') or 'unspecified'
        if item.get('role') == 'barrier' and scope.get('property') and reason != 'outside cell':
            counts.setdefault(key(scope), Counter())[reason] += len(item.get('cells') or ())
    return [{'street': street, 'property': number, 'layer': layer, 'planned': sum(found.values()),
             'refused': {reason: n for reason, n in sorted(found.items()) if reason and n}}
            for (street, number, layer), found in sorted(counts.items())
            if any(r and n for r, n in found.items())]


def print_boundary_refusals(rows: Sequence[Mapping[str, Any]]) -> None:
    """Print the boundary columns a build would leave out, one line per property and boundary layer."""
    total = sum(sum(row['refused'].values()) for row in rows)
    print(f'  refused boundary columns: {total} on {len({(r["street"], r["property"]) for r in rows})} frontages')
    for row in rows:
        why = ', '.join(f'{reason} {n}' for reason, n in row['refused'].items())
        print(f'    {row["street"]} {row["property"]} [{row["layer"]}]: '
              f'{sum(row["refused"].values())} of {row["planned"]} ({why})')


def preview_boundary_refusals(cell: tuple[int, int], world: World, *, skip_changed: bool = False) -> None:
    """Plan decor as if this cell's own decor were undone and print the refused boundary columns.

    Read-only: writes no report, preview or world block.

    @param skip_changed: plan against the undo that leaves drifted mask positions in place; without it
        a drifted position means the undo would not run, so the count is not known
    """
    from layer_planning import plan_after_undo

    undo = plan_after_undo('decor', cell, world, skip_changed=skip_changed)
    if undo.conflicts:
        if not skip_changed:
            print(f'  refused boundary columns not known: {len(undo.conflicts)} decor undo conflicts')
            return
        print(f'  {len(undo.conflicts)} drifted decor position(s) stay in place; '
              'refusals are planned against the partial undo')
    _placed, stats = plan_cell(cell, Plan(f'{plan_name(cell, "decor")}-refusals', input_cells=[cell]), undo.world,
                               masked=undo.masked)
    print_boundary_refusals(boundary_refusals(stats['barrier_report'], stats['unplaced_items']))


def place_barriers_from_plan(
    cell: tuple[int, int],
    items: Sequence[Mapping[str, Any]],
    world: World,
    *,
    way: set,
    near1: set,
    owned: set,
    masked: set,
    lidar_hm: Mapping[str, Any] | None = None,
    keep_clear=frozenset(),
    built=frozenset(),
    entrances=frozenset(),
) -> tuple[dict[tuple[int, int, int], str], list[dict], list[dict]]:
    """Place barrier plan items (hedges, walls, fences) anywhere but the carriageway.

    Which columns exist, and their kind, block and height, come from
    :func:`decor_plan.resolved_barriers`. Building-border hedges with
    ``allow_against_build`` may occupy the near1 ring; other barriers still skip
    it. A boundary recorded for one house may stand beside a building too, but not on
    ``built`` or ``entrances`` columns. Columns that cannot be placed are returned as unplaced copies with an
    unresolved reason.

    @param cell: (tx, tz)
    @param items: barrier role plan items
    @param world: live or planning world
    @param way: mapped road / path / water columns
    @param near1: footprint and structure columns dilated by 1
    @param owned: neighbour-owned block positions
    @param masked: positions owned by another pass mask
    @param lidar_hm: lidar height map; barriers stand on the block at terrain Y (:func:`surface_probe.ground_at`)
    @param keep_clear: columns reserved outside outbuilding doors
    @param built: footprint columns and columns a feature stands on (:func:`standing_columns`)
    @param entrances: columns in front of feature doors and their steps (:func:`entrance_columns`)
    @returns: (placements, placed report rows, unplaced items)
    """
    from surface_probe import ground_at, ground_missing_reason, raised_over_terrain, terrain_y

    found: dict[tuple[int, int, int], str] = {}
    report: list[dict] = []
    unplaced: list[dict] = []
    sources: dict[tuple[int, int], Mapping[str, Any]] = {}
    columns = dplan.resolved_barriers({'items': list(items)}, unplaced, sources)
    for item in items:
        if item.get('role') != 'barrier' or item.get('cells'):
            continue
        if prov.is_unresolved(item.get('provenance')) or item.get('kind') not in bv.BARRIER_KINDS:
            continue
        unplaced.append(dplan.mark_unplaced(item, 'no cells'))
    for q in sorted(columns):
        kind, mat, height = columns[q]
        item = sources[q]
        allow = bool(item.get('allow_against_build'))
        facings = item.get('facing') or {}              # '{x},{z}' -> outward direction (plank panels)
        bases = item.get('facing_basis') or {}
        if not cell_contains(cell, *q):
            unplaced.append(dplan.mark_unplaced(
                {**item, 'cells': [list(q)], 'id': f"{item.get('id', kind)}-{q[0]}-{q[1]}"}, 'outside cell'))
            continue
        if q in keep_clear:
            unplaced.append(dplan.mark_unplaced(
                {**item, 'cells': [list(q)], 'id': f"{item.get('id', kind)}-{q[0]}-{q[1]}"},
                'outbuilding doorway',
            ))
            continue
        if allow and is_house_boundary(item) and (q in built or q in entrances):
            unplaced.append(dplan.mark_unplaced(
                {**item, 'cells': [list(q)], 'id': f"{item.get('id', kind)}-{q[0]}-{q[1]}"},
                'on a built feature' if q in built else 'in front of a door',
            ))
            continue
        if q in near1 and not allow:
            unplaced.append(dplan.mark_unplaced(
                {**item, 'cells': [list(q)], 'id': f"{item.get('id', kind)}-{q[0]}-{q[1]}"},
                'against build',
            ))
            continue
        top = ground_at(world, lidar_hm, *q, owned, masked)
        if not top or q in way:
            unplaced.append(dplan.mark_unplaced(
                {**item, 'cells': [list(q)], 'id': f"{item.get('id', kind)}-{q[0]}-{q[1]}"},
                'on road/path/water or no surface' if q in way or terrain_y(lidar_hm, *q) is None
                else ground_missing_reason(lidar_hm, *q, owned),
            ))
            continue
        if on_carriageway(world, q[0], q[1], lidar_hm):
            unplaced.append(dplan.mark_unplaced(
                {**item, 'cells': [list(q)], 'id': f"{item.get('id', kind)}-{q[0]}-{q[1]}"},
                'on carriageway',
            ))
            continue
        if top[1].endswith('_carpet'):
            unplaced.append(dplan.mark_unplaced(
                {**item, 'cells': [list(q)], 'id': f"{item.get('id', kind)}-{q[0]}-{q[1]}"},
                'on carpet top',
            ))
            continue
        col_ok = False
        excluded = []
        placed_positions = []
        facing = facings.get(f'{q[0]},{q[1]}') if kind == 'plank_fence' else None
        state = dplan.shelf_block(mat, facing) if kind == 'plank_fence' else mat
        for i in range(1, height + 1):
            pos = (q[0], top[0] + i, q[1])
            reason = ('not air' if not is_air(world.block(*pos)) else
                      'owned block' if pos in owned else
                      'masked block' if pos in masked else
                      'overlapping placement' if pos in found else None)
            if reason:
                excluded.append({'position': list(pos), 'reason': reason})
                continue
            found[pos] = state
            placed_positions.append(list(pos))
            col_ok = True
        if col_ok:
            report.append({
                'x': q[0], 'z': q[1], 'kind': kind, 'block': mat, 'height': height,
                **({'state': state, 'facing': facing,
                    'facing_basis': bases.get(f'{q[0]},{q[1]}') or 'no outward evidence: solid plank'}
                   if kind == 'plank_fence' else {}),
                'source': (item.get('provenance') or {}).get('source', ''),
                'provenance': dict(item.get('provenance') or {}),
                'scope': dict(item.get('scope') or {}),
                'reason': item.get('reason', ''),
                'plan_id': item.get('id'),
                'allow_against_build': allow,
                'placed_positions': placed_positions, 'excluded_positions': excluded,
                **({'on_terrain': True, 'moved_to_terrain': raised_over_terrain(world, q[0], q[1], top[0])}
                   if terrain_y(lidar_hm, *q) is not None else {}),
                **({'partial': True} if excluded else {}),   # placed, but some of the column was refused
            })
        else:
            unplaced.append(dplan.mark_unplaced(
                {**item, 'cells': [list(q)], 'id': f"{item.get('id', kind)}-{q[0]}-{q[1]}",
                 'excluded_positions': excluded},
                'feature above terrain' if any(tuple(e['position']) in owned for e in excluded)
                else 'blocked by live or owned block',
            ))
    return found, report, unplaced


def outbuilding_doorstep(door: Mapping[str, Any] | None) -> tuple[int, int] | None:
    """Column immediately outside an outbuilding door, or ``None`` with no door.

    @param door: ``{'cell': [x, z], 'facing': outward side}`` as an outbuilding item records it
    @returns: ``(x, z)``
    """
    if not door:
        return None
    dx, dz = next(step for step, name in ob.FACINGS.items() if name == door['facing'])
    return int(door['cell'][0]) + dx, int(door['cell'][1]) + dz


def outbuilding_clearance(item: Mapping[str, Any], ground: Mapping[tuple[int, int], int],
                          shell: Mapping[tuple[int, int, int], str]) -> tuple[list, list]:
    """Positions an outbuilding needs empty: its doorway and its hollow interior.

    @param item: outbuilding plan item with ``cells`` and ``door``
    @param ground: ``{(x, z): Y of the top ground block}`` for the footprint, after any fill
    @param shell: the recipe's blocks (:func:`outbuildings.voxels`)
    @returns: ``(doorway, interior)``; the doorway is two blocks high each side of the door
    """
    roof: dict[tuple[int, int], int] = {}
    for x, y, z in shell:
        roof[(x, z)] = max(y, roof.get((x, z), y))
    interior = [(x, y, z) for (x, z), top in sorted(roof.items())
                for y in range(ground[(x, z)] + 1, top) if (x, y, z) not in shell]
    out = outbuilding_doorstep(item.get('door'))
    if out is None:
        return [], interior
    x, z = (int(v) for v in item['door']['cell'])
    base = ground[(x, z)]
    inside = (2 * x - out[0], 2 * z - out[1])
    doorway = [(q[0], base + i, q[1]) for q in (out, inside) for i in (1, 2)]
    return [p for p in doorway if p not in shell], interior


def place_outbuildings(
    cell: tuple[int, int],
    items: Sequence[Mapping[str, Any]],
    world: World,
    *,
    way: set,
    houses: set,
    keep_clear: set,
    owned: set,
    masked: set,
    lidar_hm: Mapping[str, Any] | None = None,
    plot_owner: Mapping | None = None,
    door_targets: Sequence | None = None,
) -> tuple[dict[tuple[int, int, int], str], list[dict], list[dict]]:
    """Place resolved ``outbuilding`` plan items whole, or list them unplaced with a reason (#251, #446).

    An outbuilding is all or nothing: a half-built shed is worse than none. Refused when its
    rectangle leaves the cell, spans plots (no plot holds half of it), sits on a route, clearance column or
    entrance opening (``keep_clear``), a mapped road/path/water column (``way``), a house footprint,
    the carriageway, a column with no solid unowned block at lidar terrain Y (``no ground at terrain``),
    or any block that is not air or is owned / masked (``feature above terrain`` when a feature owns it).
    Ground height is lidar terrain, read through :func:`surface_probe.ground_at`; without a lidar ground
    the item is unplaced.

    The hollow interior and the two-block doorway on both sides of the door (:func:`outbuilding_clearance`)
    must pass the same test as the written blocks, or the item is refused (``interior not clear`` /
    ``doorway not clear``). When the doorway fails (a one-block step up outside the door included), the
    other door sides are tried in the same spot before refusing. A later outbuilding may not build into an
    accepted one's clearance (``in clearance reserved by <plan id>``). A refusal for a blocking block
    records its ``blocked_position``.

    The footprint must stand on one level (spread 0). When the only failure is uneven ground,
    :func:`level_and_shift` tries the eight neighbouring positions, then fills low columns at the
    original spot with each column's own surface block (never cut, at most 2 blocks). A move
    recomputes cells, evidence cells, the door and the plot share. One- and two-block fills have
    the same caps as furniture, counted on outbuildings alone. Steeper ground is ``uneven ground``.

    @param cell: (tx, tz)
    @param items: ``outbuilding`` plan items
    @param world: live or planning world
    @param way: mapped road / path / water columns
    @param houses: footprint columns of non-outbuilding buildings and neighbour-owned builds
    @param keep_clear: route, clearance and entrance-opening columns
    @param owned: neighbour-owned block positions
    @param masked: positions owned by another pass mask
    @param lidar_hm: lidar height map with ``terrain``
    @param plot_owner: ``{(x, z): plot id}`` used when a shift recomputes plot share; omitted keeps the recorded plots
    @param door_targets: house and route columns used when a shift recomputes the door; omitted keeps the recorded door
    @returns: (placements, placed report rows, unplaced items)
    """
    from surface_probe import ground_at, ground_missing_reason, terrain_y

    found: dict[tuple[int, int, int], str] = {}
    report: list[dict] = []
    unplaced: list[dict] = []
    plots = None if plot_owner is None else {tuple(k): v for k, v in plot_owner.items()}
    targets = None if door_targets is None else [tuple(t) for t in door_targets]
    deferred: list[tuple[Mapping[str, Any], dict]] = []
    accepted: list[tuple[Mapping[str, Any], dict, dict, set]] = []

    def consider(item, allow_fill=False):
        reserved = {p: entry[0].get('id') for entry in accepted for p in entry[3]}
        raw_cells = [(int(c[0]), int(c[1])) for c in item.get('cells') or []]
        if not raw_cells:
            unplaced.append(dplan.mark_unplaced(item, 'no cells'))
            return
        if lidar_hm is None or 'terrain' not in lidar_hm:
            unplaced.append(dplan.mark_unplaced(item, 'no lidar ground'))
            return
        anchor = (min(c[0] for c in raw_cells), min(c[1] for c in raw_cells))

        def attempt(x, z, support=None):
            dx, dz = x - anchor[0], z - anchor[1]
            moved = ob.translate_item(
                item, dx, dz,
                plot_owner=plots if dx or dz else None,
                targets=targets if dx or dz else None)
            cells = [(int(c[0]), int(c[1])) for c in moved.get('cells') or []]
            result = {'voxels': None, 'reason': None, 'bad': None, 'bad_position': None,
                      'clearance': None, 'ground_spread': None,
                      'ground_fill': None, 'item': moved, 'columns': cells}

            def refuse(reason, bad=None):
                result.update(reason=reason, bad=bad)
                return result

            if not all(cell_contains(cell, *q) for q in cells):
                edge = next(q for q in cells if not cell_contains(cell, *q))
                return refuse('crosses the cell edge', edge)
            if len(moved.get('plot_ids') or ()) > 1 and float(moved.get('plot_share') or 0) < ob.PLOT_MAJORITY:
                return refuse('across a plot line')
            for test, reason in (
                    (lambda q: q in keep_clear, 'on frontage route, clearance or entrance opening'),
                    (lambda q: q in way, 'on path/road/water column'),
                    (lambda q: q in houses, 'on a house footprint'),
                    (lambda q: column_ground_kind(world, *q, lidar_hm) in sf.ROAD_KINDS, 'on carriageway')):
                bad = next((q for q in cells if test(q)), None)
                if bad is not None:
                    return refuse(reason, bad)
            ground = {}
            for q in cells:
                if terrain_y(lidar_hm, *q) is None:
                    return refuse('no lidar ground', q)
                top = ground_at(world, lidar_hm, *q, owned, masked)
                if top is None:
                    return refuse(ground_missing_reason(lidar_hm, *q, owned), q)
                ground[q] = top
            result['ground'] = ground
            tops = {q: top[0] for q, top in ground.items()}
            spread = max(tops.values()) - min(tops.values())
            result['ground_spread'] = spread
            if spread and support is None:
                low = min(tops, key=lambda q: (tops[q], q))
                return refuse('uneven ground', low)
            level_ground = tops
            base: dict[tuple[int, int, int], str] = {}
            if support is not None:
                base.update(support['voxels'])
                level_ground = support['tops']
                result['ground_fill'] = support['ground_fill']
                result['original_ground_spread'] = spread
                result['ground_spread'] = 0

            def taken(p):
                return not is_air(world.block(*p)) or p in owned or p in masked or p in found

            def check(candidate):
                """``(blocks, clearance, None)``, or ``(None, None, (position, reason, at the doorway))``."""
                shell = ob.voxels(candidate, level_ground)
                blocks = {**base, **shell}
                doorway, interior = outbuilding_clearance(candidate, level_ground, shell)
                for positions, why in ((blocks, 'blocked by live or owned block'),
                                       (doorway, 'doorway not clear'), (interior, 'interior not clear')):
                    for p in positions:
                        if taken(p):
                            why = 'feature above terrain' if p in owned else why
                        elif positions is blocks and p in reserved:
                            why = f'in clearance reserved by {reserved[p]}'
                        else:
                            continue
                        return None, None, (p, why, positions is doorway)
                return blocks, set(doorway) | set(interior), None

            blocks, clearance, failure = check(moved)
            if failure is not None and failure[2]:
                # A step or obstruction outside this door: try the other sides before refusing.
                near = targets or [outbuilding_doorstep(moved['door'])]
                for door in ob.doors_for(cells, near, int(moved.get('walls') or 0)):
                    other = {**moved, 'door': door}
                    other_blocks, other_clearance, other_failure = check(other)
                    if other_failure is None:
                        result['item'] = other
                        blocks, clearance, failure = other_blocks, other_clearance, None
                        break
            if failure is not None:
                bad_pos, why, _doorway = failure
                result['ground_spread'] = spread
                result['ground_fill'] = None
                result['bad_position'] = bad_pos
                return refuse(why, (bad_pos[0], bad_pos[2]))
            result['clearance'] = clearance
            result['voxels'] = blocks
            return result

        result = level_and_shift(attempt, *anchor)
        if result['reason'] is not None:
            row = dplan.mark_unplaced(item, result['reason'])
            row['ground_spread'] = result.get('ground_spread')
            if result.get('bad') is not None:
                row['blocked_column'] = list(result['bad'])
            if result.get('bad_position') is not None:
                row['blocked_position'] = list(result['bad_position'])
            unplaced.append(row)
            return
        if result.get('ground_fill') and not allow_fill:
            deferred.append((item, result['ground_fill']))
            return
        voxels = result['voxels']
        moved = result['item']
        cells = result['columns']
        found.update(voxels)
        step = outbuilding_doorstep(moved.get('door'))
        row = {
            'kind': ob.KIND, 'type': moved['type'], 'plan_id': item.get('id'),
            'source': (item.get('provenance') or {}).get('source', ''),
            'confidence': (item.get('provenance') or {}).get('confidence', ''),
            'cells': len(cells), 'size': moved.get('size'), 'walls': moved.get('walls'),
            'roof': moved.get('roof'), 'lidar_height': moved.get('lidar_height'),
            'door': moved.get('door'), 'blocks': len(voxels),
            'doorstep': list(step) if step else None,
            'footprint': [list(c) for c in cells],
            'evidence_cells': moved.get('evidence_cells'),
            'plot_ids': list(moved.get('plot_ids') or []),
            'plot_share': moved.get('plot_share'),
            'x': anchor[0], 'z': anchor[1],
            'ground_spread': result['ground_spread'],
        }
        if result.get('ground_fill'):
            row['ground_fill'] = result['ground_fill']
        if 'original_ground_spread' in result:
            row['original_ground_spread'] = result['original_ground_spread']
        if result['at'] != anchor:
            row['placed_at'] = list(result['at'])
        report.append(row)
        accepted.append((item, row, voxels, result['clearance']))

    for item in items:
        if item.get('role') != ob.KIND or prov.is_unresolved(item.get('provenance')):
            continue
        consider(item)
    for item, _fill in sorted(deferred, key=lambda entry: (entry[1]['max_depth'], entry[1]['blocks_added'])):
        consider(item, allow_fill=True)

    while True:
        over = []
        for depth in (1, 2):
            filled = [entry for entry in accepted if entry[1].get('ground_fill', {}).get('max_depth') == depth]
            if len(filled) > ground_fill_cap(len(report), depth):
                over.extend(filled)
        if not over:
            break
        entry = max(over, key=lambda e: (e[1]['ground_fill']['max_depth'], e[1]['ground_fill']['blocks_added']))
        item, row, voxels, _clearance = entry
        accepted.remove(entry)
        report.remove(row)
        for pos in voxels:
            del found[pos]
        refused = dplan.mark_unplaced(item, 'ground fill cell cap')
        refused['ground_spread'] = row.get('original_ground_spread')
        refused['blocked_column'] = row['ground_fill']['columns'][0]['column']
        refused['required_ground_fill'] = row['ground_fill']
        unplaced.append(refused)
    return found, report, unplaced


def half_slab_positions(placed: Mapping[tuple[int, int, int], str],
                        clipped: Mapping[tuple[int, int, int], str]) -> set[tuple[int, int, int]]:
    """Positions of ``placed`` that survive clipping as bottom-half slabs.

    They go in ``plan.keep_slab_cells``; otherwise ``rewrite_bottom_half_slabs`` turns each into a full block.
    """
    return {p for p in placed if p in clipped and clipped[p].endswith('[type=bottom]')}


def furniture_by_provenance(decor: Mapping[str, Any], report: list[dict], unplaced: list[dict]) -> dict:
    """Furniture counts by provenance source, so an inferred item never reads as observed (#260).

    @param decor: decor plan
    @param report: placed furniture rows (``source`` is the provenance source)
    @param unplaced: furniture rows that failed placement or were held back, with reasons
    @returns: ``{'planned': {...}, 'placed': {...}, 'unplaced': {...}}``, each ``{source: count}``
    """
    def source(row):
        return (row.get(prov.PROVENANCE_KEY) or {}).get('source') or row.get('source') or 'unknown'

    return {
        'planned': dict(Counter(source(i) for i in decor.get('items') or []
                                if i.get('role') == 'furniture' and not prov.is_unresolved(i.get(prov.PROVENANCE_KEY)))),
        'placed': dict(Counter(source(r) for r in report)),
        'unplaced': dict(Counter(source(r) for r in unplaced)),
    }


# Woodland understorey (#351): land_use.WOOD_TAGS and SCRUB_TAGS take woodland_decor when the class ships it.
# Exclusive roll order after bushes; shares come from config/land-use-classes.json.
WOODLAND_PLANT_ROLL = (
    'fern', 'large_fern', 'short_grass', 'short_dry_grass', 'tall_dry_grass', 'leaf_litter',
)
_LEAF_LITTER_FACINGS = ('north', 'south', 'east', 'west')

# Ground blocks a woodland plant survives on (Minecraft's ``dirt`` block tag, plus farmland). A fern or
# grass tuft planted on concrete, stone or sand pops off at once and the readback then finds air.
_PLANT_SOIL = frozenset({
    'grass_block', 'dirt', 'coarse_dirt', 'podzol', 'rooted_dirt', 'mycelium', 'moss_block',
    'mud', 'muddy_mangrove_roots', 'farmland',
})
# Dry grass also takes sand and terracotta (``dry_vegetation_may_place_on``).
_DRY_GRASS_BASE = _PLANT_SOIL | {'sand', 'red_sand', 'terracotta'}
_DRY_GRASS_KINDS = ('short_dry_grass', 'tall_dry_grass')


def _woodland_plant_supported(kind: str, ground: str | None) -> bool:
    """Whether ``ground`` can hold a woodland ground-cover plant of ``kind``.

    Ferns and short grass need soil; dry grasses also take sand and terracotta. Leaf litter needs
    only a solid top, so it is not restricted here.

    @param kind: plant kind key from ``WOODLAND_PLANT_ROLL``
    @param ground: block id of the surface under the plant
    @returns: whether the plant would stay put
    """
    if kind == 'leaf_litter':
        return True
    name = block_id(ground, policy='read').split(':')[-1] if ground else ''
    if kind in _DRY_GRASS_KINDS:
        return name in _DRY_GRASS_BASE or (name.endswith('_terracotta') and 'glazed' not in name)
    return name in _PLANT_SOIL


def _land_class_id(hit) -> str | None:
    """Class id from a ``land_class_columns`` string or an ``area_classes`` tuple.

    ``plan_cell`` passes the string map (park-umbrella aware). Tests and the
    ``area_classes`` fallback still use ``(class, ref, kind)``.

    @param hit: class id string, ``(class, …)`` tuple, or None
    @returns: class id, or None when absent
    """
    if hit is None:
        return None
    if isinstance(hit, str):
        return hit
    if isinstance(hit, (tuple, list)) and hit:
        return hit[0]
    return None


def woodland_decor_columns(cell: tuple[int, int], idx, classes: dict | None = None) -> dict:
    """``{column: class id}`` for woodland understorey columns gated by OSM tag (#351).

    Eligible when the column's land-use class ships ``woodland_decor``, the column sits in
    ``natural=wood``, ``landuse=forest``, or (when that class sets ``scrub`` true)
    ``natural=scrub``, and it is not a lawn. Does not use ``planting`` (null when
    ``frontage.inference`` is false).

    @param cell: ``(tx, tz)``
    @param idx: ``OSMIndex``
    @param classes: ``land_class_columns`` map (``{column: class id}``) or
        ``area_classes`` map (``{column: (class, ref, kind)}``); when omitted,
        ``area_classes`` is loaded for the cell box
    @returns: eligible columns (empty when no class ships woodland decor)
    """
    import land_use
    from coverage import scan_polygon
    import cellmath
    from ground_sources import MARGIN
    from ground_dressing import LAWN_TAGS
    from osm_footprints import osm_tags

    if classes is None:
        from coverage import area_classes
        classes = area_classes(idx, cellmath.bounds(cell, MARGIN))
    rules = {}
    for cid in land_use.CLASSES:
        rule = land_use.woodland_decor(cid)
        if rule:
            rules[cid] = rule
    if not rules:
        return {}
    bbox = cellmath.bounds(cell, MARGIN)
    lawn: set = set()
    wood: set = set()
    scrub: set = set()
    areas = getattr(idx, 'areas', None)
    if not isinstance(areas, (list, tuple)):
        areas = ()
    for rings, props in areas:
        tags = osm_tags(props)
        pairs = [(k, tags[k]) for k in ('landuse', 'leisure', 'natural') if tags.get(k)]
        if any(pair in LAWN_TAGS for pair in pairs):
            lawn.update(scan_polygon(rings, bbox))
            continue
        if any(pair in land_use.WOOD_TAGS for pair in pairs):
            wood.update(scan_polygon(rings, bbox))
        if any(pair in land_use.SCRUB_TAGS for pair in pairs):
            scrub.update(scan_polygon(rings, bbox))
    wood -= lawn
    scrub -= lawn
    eligible = {}
    for q in wood:
        cid = _land_class_id(classes.get(q))
        if cid in rules:
            eligible[q] = cid
    for q in scrub:
        if q in wood:
            continue
        cid = _land_class_id(classes.get(q))
        if not cid or cid not in rules or not rules[cid].get('scrub'):
            continue
        eligible[q] = cid
    return eligible


def _tree_solid(block: str | None) -> bool:
    """True when a live block is a trunk or crown solid that understorey must not enter.

    @param block: full or short block id
    @returns: whether the voxel is owned by a tree body
    """
    if not block or is_air(block):
        return False
    name = block_id(block, policy='read')
    short = name.split(':')[-1]
    return '_log' in short or 'leaves' in short or short.endswith('_wood')


def _woodland_plant_block(kind: str, rnd) -> str | tuple[str, str]:
    """Block id (or lower/upper pair) for one woodland ground-cover kind.

    ``leaf_litter`` uses the historical facing/segment_amount shape from older Mojang
    assets; 26.2 states remain unverified (#347), so the shipped share stays 0 until #318.

    @param kind: plant kind key
    @param rnd: seeded RNG for litter facing
    @returns: one block string, or ``(lower, upper)`` for two-block ferns
    """
    if kind == 'fern':
        return 'fern'
    if kind == 'large_fern':
        return ('large_fern[half=lower]', 'large_fern[half=upper]')
    if kind == 'short_grass':
        return 'short_grass'
    if kind == 'short_dry_grass':
        return 'short_dry_grass'
    if kind == 'tall_dry_grass':
        return 'tall_dry_grass'
    if kind == 'leaf_litter':
        facing = _LEAF_LITTER_FACINGS[rnd.randrange(4)]
        return f'leaf_litter[facing={facing},segment_amount=1]'
    raise ValueError(f'unknown woodland plant kind: {kind}')


def plan_woodland_decor(
    plan: Plan,
    world: World,
    cell: tuple[int, int],
    columns: dict,
    *,
    lidar_hm=None,
    masked=(),
    owned=(),
    clear=(),
    way=(),
    near1=(),
    taken=(),
) -> tuple[dict, dict]:
    """Place woodland understorey bushes and ground cover inside wood polygons (#351).

    Driven by ``woodland_decor`` shares, not by ``planting``. One kind per column, seeded
    per cell and column. Bushes reuse :func:`tree_voxels.bush_voxels` (height 1 or 2
    from ``bush_tall``). Skips roads, water, footprints, clearance, neighbour/feature ownership,
    tree and other pass masks, and any voxel that is not air or that sits in a trunk or crown.
    Counts land in the decor report per kind; placements join the decor mask.

    @param plan: decor plan under construction
    @param world: live world reader (after trees)
    @param cell: ``(tx, tz)`` for seeds
    @param columns: ``{column: class id}`` from :func:`woodland_decor_columns`
    @param lidar_hm: lidar heightmap for terrain Y
    @param masked: tree/decor/other mask positions
    @param owned: feature and neighbour owned positions
    @param clear: reserved route, opening and footprint columns
    @param way: road, path and water columns
    @param near1: building-neighbour clearance columns
    @param taken: positions already claimed by this decor pass
    @returns: ``(placements, report)`` with per-kind counts and item rows
    """
    import random
    import land_use
    import provenance as prov
    from tree_voxels import bush_voxels
    from surface_probe import ground_at

    report = {k: 0 for k in ('bushes',) + WOODLAND_PLANT_ROLL}
    report.update({'skipped': 0, 'items': []})
    found: dict[tuple[int, int, int], str] = {}
    if not columns:
        return found, report
    tx, tz = cell
    protected = set(masked) | set(owned) | set(taken)
    blocked = set(clear) | set(way) | set(near1) | {(x, z) for x, _y, z in protected}
    rules: dict = {}

    def live(p):
        return found[p] if p in found else (plan.cells[p] if p in plan.cells else world.block(*p))

    def free_air(p):
        if p in protected or p in found:
            return False
        block = live(p)
        return block is not None and block_id(block, policy='read') in AIRS

    for q in sorted(columns):
        if q in blocked or not cell_contains(cell, *q):
            report['skipped'] += 1
            continue
        x, z = q
        top = ground_at(world, lidar_hm, x, z, owned, masked)
        if not top:
            report['skipped'] += 1
            continue
        gy, ground = top
        if _tree_solid(ground) or block_id(ground, policy='read').endswith('water'):
            report['skipped'] += 1
            continue
        cid = columns[q]
        if cid not in rules:
            rules[cid] = land_use.woodland_decor(cid)
        rule = rules[cid]
        if not rule:
            report['skipped'] += 1
            continue
        rnd = random.Random(f'woodland_decor:{tx}:{tz}:{x}:{z}')
        roll = rnd.random()
        kind = None
        if roll < rule['bushes']:
            kind = 'bushes'
        else:
            cursor = rule['bushes']
            for name in WOODLAND_PLANT_ROLL:
                cursor += rule[name]
                if roll < cursor:
                    kind = name
                    break
        if kind is None:
            continue
        if kind == 'bushes':
            tall = rnd.random() < rule['bush_tall']
            # Reuse bush_voxels for leaf id and Y+1/+2; keep only this column so neighbours
            # do not fight over the clump's cardinals (trial: 1 or 2 leaf blocks high).
            voxels = {p: b for p, b in bush_voxels(x, z, gy).items() if p[0] == x and p[2] == z}
            if not tall:
                voxels.pop((x, gy + 2, z), None)
            if not voxels or any(not free_air(pos) or _tree_solid(live(pos)) for pos in voxels):
                report['skipped'] += 1
                continue
            for pos, block in voxels.items():
                found[pos] = block
                plan.set(*pos, block)
            report['bushes'] += 1
            report['items'].append({
                'kind': 'bushes', 'position': [x, gy + 1, z], 'block': 'oak_leaves',
                'tall': tall, 'label': 'woodland understorey bush (#351)',
                'provenance': prov.provenance_record(source='inference', confidence='low'),
            })
            continue
        plant = (x, gy + 1, z)
        if not free_air(plant) or not _woodland_plant_supported(kind, ground):
            report['skipped'] += 1
            continue
        block = _woodland_plant_block(kind, rnd)
        if isinstance(block, tuple):
            upper = (x, gy + 2, z)
            if not free_air(upper):
                report['skipped'] += 1
                continue
            lower_b, upper_b = block
            found[plant] = lower_b
            found[upper] = upper_b
            plan.set(*plant, lower_b)
            plan.set(*upper, upper_b)
            placed_block = lower_b.split('[')[0]
        else:
            found[plant] = block
            plan.set(*plant, block)
            placed_block = block.split('[')[0]
        report[kind] += 1
        report['items'].append({
            'kind': kind, 'position': list(plant), 'block': placed_block,
            'label': f'woodland ground cover {kind} (#351)',
            'provenance': prov.provenance_record(source='inference', confidence='low'),
        })
    return found, report


def plan_cell(cell: tuple[int, int], plan: Plan, world: World, *, masked: dict | None = None,
              overrides: dov.HedgeOverrides | None = None):
    """Plan barriers, street furniture and woodland understorey for one cell.

    Builds a decor plan (#150) from aerial, photos, map and designer, then places
    resolved rows plus woodland decor (#351). Unresolved plan items and failed
    placements are listed in stats.

    ``overrides`` (opt-in, #497) drops aerial-inferred hedge columns; the default plans them all.
    """
    from ground_sources import OSMGround
    from coverage import OUTBUILDINGS
    from osm_footprints import OSMIndex
    from surface_probe import ground_at

    with timed_stage('decor source preparation'):
        owned = neighbour_owned(cell, ignored_builds(cell))
        from layer_common import railway_reserved_columns
        railway = railway_reserved_columns(cell)
        owned_cols = {(x, z) for x, _y, z in owned} | railway
        masked = load_masked_positions() if masked is None else masked
        idx = OSMIndex()
        fp = set(idx.cells())
        near = fp | owned_cols
        near1 = {(x + a, z + b) for x, z in near for a in (-1, 0, 1) for b in (-1, 0, 1)}
        vmap = OSMGround(cell)
        way_args = dict(
            railway=railway, road=vmap.road, feat=vmap.feat,
            water=vmap.water, water_line=vmap.water_line, path_lines=vmap.path_lines,
        )
        way = way_columns(**way_args)   # carriageway, water, and every path line

        from lidar_heightmap import reference_world

        lidar_hm = reference_world().heightmap(cell)
        import cellmath

        land_classes = dplan.land_class_columns(idx, cellmath.bounds(cell, 12))
        wood_columns = woodland_decor_columns(cell, idx, land_classes)
        wood_columns = {q: cls for q, cls in wood_columns.items() if q not in railway}
        rejected = sf.rejected_items(cell)
        decor = dplan.build_decor_plan(
            cell,
            map_barriers={'hedge': set(vmap.hedge), 'wall': set(vmap.wall), 'fence': set(vmap.fence)},
            map_furniture=list(vmap.furniture),
            designer_items=sf.designer_items(cell),
            photo_observations=sf.designer_observations(cell),
            lidar_hm=lidar_hm,
            footprint={q for q in fp if cell_contains(cell, *q)},
            outbuilding_footprints=ob.mapped_outbuilding_footprints(idx, cellmath.bounds(cell)),
            lidar_rise=ob.lidar_rise(cell),
            building_columns=set(fp),
            water=set(vmap.water) | set(vmap.water_line),
            rejected_items=rejected,
        )
    shift = decor.pop('outbuilding_shift', None) or {}
    unresolved = list(dplan.unresolved_items(decor))
    with timed_stage('decor surface warm-up'):
        fallbacks = dplan.fallback_furniture(decor)
        warm_cols = (decor_columns(decor['items'], dplan.resolved_furniture(decor) + fallbacks)
                     | set(wood_columns))
        world = snapshot_decor_columns(world, warm_cols)                      # batch reads (#110)

    reserved_gap = {tuple(q) for q in (decor.get('reserved') or {}).get('openings', ())}
    houses = {q for q, k in idx.cells().items()
              if idx.buildings[k][1].get('building') not in OUTBUILDINGS} | owned_cols
    outbuilding_found, outbuilding_report, outbuilding_unplaced = place_outbuildings(
        cell, decor['items'], world, way=way, houses=houses, keep_clear=reserved_gap,
        owned=owned, masked=masked, lidar_hm=lidar_hm,
        plot_owner=shift.get('plot_owner'), door_targets=shift.get('targets'))
    roofs = {tuple(c) for r in outbuilding_report for c in r['footprint']}
    way = way | roofs   # interior too: nothing else goes under a roof
    doorsteps = {tuple(r['doorstep']) for r in outbuilding_report if r['doorstep']}
    # A footway or path line across a plaza is not a path column for furniture.
    # Sheds, barriers and woodland keep the strict set above.
    furniture_way = way_columns(**way_args, open_paved=getattr(vmap, 'open_paved', ())) | roofs
    masked = {**masked, **dict.fromkeys(outbuilding_found, 'outbuilding')}   # barriers and furniture fill only what is left
    barrier_items = [
        i for i in decor['items']
        if i.get('role') == 'barrier' and not prov.is_unresolved(i.get('provenance'))
    ]
    barrier_items, hedge_dropped = dov.apply_hedge_overrides(
        barrier_items, overrides, buildings=near | roofs,
        doors=reserved_gap | dov.outbuilding_door_columns(outbuilding_report),
        footpaths=(way_columns(feat=vmap.feat, path_lines=vmap.path_lines)
                   if overrides is not None and overrides.active() else set()))
    built, entrances = set(fp) | railway, set()
    if owned and any(is_house_boundary(i) for i in barrier_items):
        states = neighbour_owned_states(cell, ignored_builds(cell))
        built |= standing_columns(states, lidar_hm)
        entrances = entrance_columns(states, lidar_hm)
    found, barrier_report, barrier_unplaced = place_barriers_from_plan(
        cell, barrier_items, world, way=way, near1=near1, owned=owned, masked=masked,
        lidar_hm=lidar_hm, keep_clear=doorsteps, built=built, entrances=entrances,
    )
    barrier_unplaced = barrier_unplaced + [
        dplan.mark_unplaced({**item, 'cells': [list(q)], 'id': f"{item.get('id', 'hedge')}-{q[0]}-{q[1]}"}, reason)
        for item, q, reason in hedge_dropped]
    present: dict[tuple[int, int, int], str] = {}
    # Re-scan for present standing pieces (join_pieces needs them).
    for item in barrier_items:
        mat = item.get('block') or bv.DEFAULT_BLOCK.get(item.get('kind') or '', '')
        if item.get('kind') == 'plank_fence':           # panels stand as shelves: same wood, other block id
            mat = dplan.shelf_block(mat, 'north').split('[')[0] if item.get('facing') else mat
        for raw in item.get('cells') or []:
            q = (int(raw[0]), int(raw[1]))
            if not cell_contains(cell, *q):
                continue
            top = ground_at(world, lidar_hm, *q)
            if top and top[1] == mat:
                present[(q[0], top[0], q[1])] = mat
            if top:
                for i in range(1, int(item.get('height') or 1) + 1):
                    pos = (q[0], top[0] + i, q[1])
                    if block_id(world.block(*pos), policy='read') == f'minecraft:{mat}':
                        present[pos] = mat

    # A bridge or raised main road lights its lamps like any other; a tunnel is left out (#719).
    road_lines = [*getattr(vmap, 'road_lines', ()), *getattr(vmap, 'deck_road_lines', ())]
    lamp_heights = sf.observed_lamp_heights(cell)
    furniture, furniture_report, furniture_unplaced = place_furniture(
        cell, sf.set_lamp_heights(dplan.resolved_furniture(decor), road_lines, lamp_heights), world, way=furniture_way, near1=near1, owned=owned, masked=masked,
        lidar_hm=lidar_hm, keep_clear=reserved_gap | doorsteps, barrier_voxels=found, rejected_items=rejected,
        fallbacks=sf.set_lamp_heights(fallbacks, road_lines, lamp_heights),
    )
    # Furniture wins over a barrier block at the same position (rare overlap).
    barrier_positions = len(found)
    overlap_positions = len(found.keys() & furniture.keys())
    found.update(furniture)
    found.update(outbuilding_found)
    woodland_found, woodland_report = plan_woodland_decor(
        plan, world, cell, wood_columns, lidar_hm=lidar_hm, masked=masked, owned=owned,
        clear=reserved_gap | doorsteps | set(fp), way=way, near1=near1, taken=found,
    )
    found.update(woodland_found)

    stats: Counter = Counter()
    stats['candidate_items'] = len(decor['items'])
    stats['accepted_barrier_columns'] = len(barrier_report)
    stats['accepted_furniture_items'] = len(furniture_report)
    stats['furniture_ground_fill'] = furniture_fill_summary(furniture_report, furniture_unplaced)
    stats['barrier_positions'] = barrier_positions
    stats['furniture_positions'] = len(furniture)
    stats['overlap_positions'] = overlap_positions
    stats['furniture'] = len(furniture_report)
    stats['furniture map'] = sum(1 for r in furniture_report if r['source'] == 'vector_map')
    stats['furniture designer'] = sum(1 for r in furniture_report if r['source'] in ('aerial', 'photo_read'))
    stats['furniture inference'] = sum(1 for r in furniture_report if r['source'] == 'inference')
    stats['barriers'] = len(barrier_report)
    stats['unresolved'] = len(unresolved)
    stats['moved_to_terrain'] = (sum(1 for r in furniture_report if r.get('moved_to_terrain'))
                                 + sum(1 for r in barrier_report if r.get('moved_to_terrain')))
    # no lidar terrain for the column: the live surface was used (rows carry on_terrain only with terrain)
    stats['terrain_fallback'] = (sum(1 for r in furniture_report if not r.get('on_terrain'))
                                 + sum(1 for r in barrier_report if not r.get('on_terrain')))
    stats['barrier_partial_columns'] = sum(1 for r in barrier_report if r.get('partial'))
    stats['outbuildings'] = len(outbuilding_report)
    stats['outbuilding_blocks'] = len(outbuilding_found)
    stats['outbuilding_ground_fill'] = furniture_fill_summary(outbuilding_report, outbuilding_unplaced)
    stats['hedge_evidence'] = dov.hedge_evidence(barrier_report, getattr(overrides, 'aerial_date', ''))
    stats['hedge_overrides'] = {'flags': overrides.record() if overrides else {},
                                'dropped': dov.dropped_counts(hedge_dropped)}
    stats['woodland_decor'] = {k: woodland_report[k] for k in woodland_report if k != 'items'}
    stats['woodland_decor_items'] = woodland_report.get('items') or []
    furniture_unplaced = list(furniture_unplaced)
    stats['furniture_by_provenance'] = furniture_by_provenance(decor, furniture_report, furniture_unplaced)
    stats['unplaced'] = len(barrier_unplaced) + len(furniture_unplaced) + len(outbuilding_unplaced)

    # Joins may enter near1 only for materials already placed with allow_against_build. A house's own
    # boundary is planned unbroken, so its material opens the ring to no other wall.
    allow_near1_mats = {
        r['block'] for r in barrier_report
        if r.get('allow_against_build') and r.get('block') and not is_house_boundary(r)
    }

    def can_place(pos, mat=''):
        return may_join_at(
            pos, mat, cell=cell, near1=near1, allow_near1_mats=allow_near1_mats,
            owned=owned, masked=masked, world=world,
            keep_clear=reserved_gap | roofs | doorsteps | entrances,
        )

    joins = join_pieces(found, lambda p: world.block(*p), can_place, present)
    found.update(joins)
    stats['joins'] = len(joins)
    stats['positions_before_clip'] = len(found)
    clipped, dropped = clip_to_cell(found, *cell)
    stats['clipped_positions'] = [{'position': list(p), 'reason': 'outside cell'} for p in found if p not in clipped]
    for p, b in clipped.items():
        plan.set(*p, b)
    roof_slabs = half_slab_positions(outbuilding_found, clipped)
    bench_slabs = half_slab_positions(furniture, clipped)
    plan.keep_slab_cells |= roof_slabs | bench_slabs    # roof and bench slabs stay half height (else rewritten to full blocks)
    unmapped = [r for r in outbuilding_report if r['source'] != 'vector_map']
    if unmapped:                                        # not on a mapped footprint: osm_footprints.guard needs a reason
        plan.outside_footprint_ok = ('garden outbuildings from lidar blob / designer trace evidence: '
                                     + ', '.join(str(r['plan_id']) for r in unmapped))
    stats['dropped_outside_cell'] = dropped
    stats['blocks'] = len(clipped)
    stats['furniture_report'] = furniture_report  # list, not a Counter value; printed by run()
    stats['barrier_report'] = barrier_report
    stats['outbuilding_report'] = outbuilding_report
    stats['unresolved_items'] = unresolved
    stats['unplaced_items'] = barrier_unplaced + furniture_unplaced + outbuilding_unplaced
    stats['decor_plan'] = decor
    return clipped, stats


def _print_plan_notes(stats: dict) -> None:
    """Print counted exclusion reasons; full rows live in the report artifact."""
    from layer_reports import reason_summary
    dplan.print_unresolved_barriers(stats.get('unresolved_items') or [])
    dplan.print_furniture_association(stats.get('decor_plan') or {})
    for key in ('unresolved_items', 'unplaced_items'):
        items = stats.get(key) or []
        reasons = [(i.get('provenance') or {}).get('unresolved_reason', 'unspecified') for i in items]
        print(f'  {key}: {len(items)}; by reason: {reason_summary(reasons)}')
    partial = [p for row in stats.get('barrier_report') or [] for p in row.get('excluded_positions') or []]
    if partial:
        print(f'  barrier position exclusions: {len(partial)}; by reason: {reason_summary(p["reason"] for p in partial)}')


def _print_hedge_evidence(evidence, overrides) -> None:
    """Print the flags that were set, then hedge columns by evidence (aerial ones are 'inferred')."""
    flags = (overrides or {}).get('flags')
    if flags:
        print(f'  hedge overrides: {flags}; dropped: {(overrides or {}).get("dropped") or {}}')
    line = dov.evidence_line(evidence or {})
    if line:
        print(f'  {line}')


def outbuilding_rows(report, unresolved, unplaced) -> list[dict]:
    """One row per outbuilding candidate: id, type, source, confidence, columns, ``accepted`` or the reason.

    Accepted rows also carry ``ground_spread``, and ``placed_at`` or ``ground_fill`` when the
    footprint moved or the ground was filled.
    """
    rows = []
    for r in report:
        row = {'id': r['plan_id'], 'type': r['type'], 'source': r['source'], 'confidence': r['confidence'],
               'cells': r['cells'], 'size': r['size'], 'height': (r['walls'] or 0) + 1, 'status': 'accepted',
               'ground_spread': r.get('ground_spread')}
        if r.get('placed_at'):
            row['placed_at'] = r['placed_at']
        if r.get('ground_fill'):
            row['ground_fill'] = r['ground_fill'].get('max_depth')
        rows.append(row)
    for i in list(unresolved) + list(unplaced):
        if i.get('role') != ob.KIND:
            continue
        p = i.get('provenance') or {}
        status = 'unplaced: ' + p.get('unresolved_reason', '')
        if i.get('ground_spread') is not None:
            status += f" (spread {i['ground_spread']})"
        if i.get('blocked_position'):
            status += ' at ' + ','.join(str(v) for v in i['blocked_position'])
        rows.append({'id': i.get('id'), 'type': i.get('type'), 'source': p.get('source', ''),
                     'confidence': p.get('confidence', ''), 'cells': len(i.get('cells') or ()),
                     'size': i.get('size'), 'height': i.get('height'),
                     'status': status})
    return sorted(rows, key=lambda r: str(r['id']))


def _print_outbuildings(rows) -> None:
    """Print the outbuilding candidate table (source, accepted or the unplaced reason)."""
    print(f'  outbuildings: {sum(r["status"] == "accepted" for r in rows)} accepted of {len(rows)} candidates')
    for r in rows:
        extra = ''
        if r.get('ground_spread') is not None:
            extra += f'  spread {r["ground_spread"]}'
        if r.get('placed_at'):
            extra += f'  placed_at {r["placed_at"]}'
        if r.get('ground_fill'):
            extra += f'  fill {r["ground_fill"]}'
        print(f'    {r["id"]}  {r["type"]}  {r["source"]}/{r["confidence"]}  {r["cells"]} columns  {r["status"]}{extra}')


def run(cell: tuple[int, int], overrides: dov.HedgeOverrides | None = None) -> int:
    """Dry run: plan and run the kit's guards. Never writes the world."""
    from site_kit import apply, fresh_planning_world, preview
    from layer_planning import plan_after_undo
    from layer_reports import artifact_path, write_report

    name = plan_name(cell, 'decor')
    plan = Plan(f'{name}-dry', input_cells=[cell])
    undo = plan_after_undo('decor', cell, fresh_planning_world())
    if undo.conflicts:
        print(f'  {len(undo.conflicts)} decor undo conflicts; planning against the unmodified world')
    placed, stats = plan_cell(cell, plan, undo.world, masked=undo.masked,
                              **({'overrides': overrides} if overrides else {}))
    write_report(name, {'stats': dict(stats), 'placement_positions': len(placed)}, dry=True)
    furniture_report = stats.pop('furniture_report', [])
    barrier_report = stats.pop('barrier_report', [])
    outbuilding_report = stats.pop('outbuilding_report', [])
    unresolved = stats.pop('unresolved_items', [])
    unplaced = stats.pop('unplaced_items', [])
    decor = stats.pop('decor_plan', None)
    stats.pop('clipped_positions', None)
    stats.pop('woodland_decor_items', None)
    kinds = Counter(placed.values())
    by_provenance = stats.pop('furniture_by_provenance', None)
    woodland = stats.pop('woodland_decor', None)
    hedge_evidence = stats.pop('hedge_evidence', None)
    hedge_overrides = stats.pop('hedge_overrides', None)
    print(f'{name}: {dict(stats)}' + (' (empty decor plan)' if not placed else ''))
    from garden_sources import print_frontage_coverage
    print_frontage_coverage((decor or {}).get('frontage_coverage') or {})
    if refusals := boundary_refusals(barrier_report, unplaced):
        print_boundary_refusals(refusals)
    _print_hedge_evidence(hedge_evidence, hedge_overrides)
    if by_provenance is not None:
        print(f'  furniture by provenance: {by_provenance}')
    if woodland is not None:
        print(f'  woodland decor: {woodland}')
    print(f'  by block: {dict(kinds)}')
    _print_plan_notes({
        'furniture_report': furniture_report,
        'barrier_report': barrier_report,
        'unresolved_items': unresolved,
        'unplaced_items': unplaced,
        'decor_plan': decor,
    })
    _print_outbuildings(outbuilding_rows(outbuilding_report, unresolved, unplaced))
    if placed:
        preview(plan, artifact_path(name, 'preview.png', dry=True), scale=2)
        # the simulated undo reads this pass's own earlier build, so its name must be in `modifies`.
        # Pass the same stage as apply_cell so dry-run readiness is a decor pass, not a false
        # "feature plan <name>-dry absent from cell plan" gap (#501).
        apply(plan, dry=True, modifies=(*ignored_builds(cell), name), stage='decor', cell=cell)
    else:
        print('  no preview written: empty decor plan')
    return 0


def apply_cell(cell: tuple[int, int], overrides: dov.HedgeOverrides | None = None) -> int:
    """Live apply: lock first, re-plan from the live world, readback, then the mask.

    An empty placement set still journals a landed decor pass (and an empty mask) so
    a cell with nothing to place can finish; tree generation requires decor again; ground redo preserves completion.
    """
    import os
    from site_kit import apply

    if not os.environ.get('SITE_OWNER'):
        raise SystemExit('SITE_OWNER is not set; claim the lock first (scripts/site_lock.py claim <owner> ...)')
    from readiness_evidence import require_ready
    name = plan_name(cell, 'decor')
    require_ready([cell], 'decor', redoing=(name,))    # a re-apply may pass its own mismatch (#284)
    plan = Plan(name, input_cells=[cell])
    world = World()
    with timed_stage('layer planning (includes surface warm-up)'):
        placed, stats = plan_cell(cell, plan, world, **({'overrides': overrides} if overrides else {}))
    from layer_reports import write_report
    write_report(name, {'stats': dict(stats), 'placement_positions': len(placed)})
    furniture_report = stats.pop('furniture_report', [])
    barrier_report = stats.pop('barrier_report', [])
    outbuilding_report = stats.pop('outbuilding_report', [])
    unresolved = stats.pop('unresolved_items', [])
    unplaced = stats.pop('unplaced_items', [])
    decor = stats.pop('decor_plan', None)
    stats.pop('clipped_positions', None)
    stats.pop('woodland_decor_items', None)
    hedge_evidence = stats.pop('hedge_evidence', None)
    hedge_overrides = stats.pop('hedge_overrides', None)
    warm = getattr(world, 'prefetch', None)
    if warm is not None:
        warm(placed)                                                       # mask air check, batched
    mask = build_mask('decor', cell, name, placed, lambda p: is_air(world.block(*p)))
    print(f'{name}: {len(placed)} blocks ({dict(stats)})' + (' (empty decor pass; journal completion retained)' if not placed else ''))
    _print_plan_notes({
        'furniture_report': furniture_report,
        'barrier_report': barrier_report,
        'unresolved_items': unresolved,
        'unplaced_items': unplaced,
        'decor_plan': decor,
    })
    _print_outbuildings(outbuilding_rows(outbuilding_report, unresolved, unplaced))
    _print_hedge_evidence(hedge_evidence, hedge_overrides)
    meta = {
        'furniture': furniture_report,
        'barriers': barrier_report,
        'outbuildings': outbuilding_report,
        'unresolved': [
            {'id': i.get('id'), 'kind': i.get('kind'),
             'reason': (i.get('provenance') or {}).get('unresolved_reason', '')}
            for i in unresolved
        ],
        'unplaced': [
            {'id': i.get('id'), 'kind': i.get('kind'),
             'reason': (i.get('provenance') or {}).get('unresolved_reason', '')}
            for i in unplaced
        ],
    }
    if decor is not None:
        meta['plan_item_count'] = len(decor.get('items') or [])
    note = dov.journal_note(overrides, hedge_evidence or {}, (hedge_overrides or {}).get('dropped') or {})
    if note:
        meta['note'] = note
        meta['hedge_overrides'] = hedge_overrides
        meta['hedge_evidence'] = hedge_evidence
    rb = apply(plan, modifies=ignored_builds(cell), stage='decor', cell=cell,
               strict=True, meta=meta, mask=mask)
    print(f'readback: {rb["planned"]} planned, {rb["mismatches"]} mismatches')
    return 0


def add_override_args(ap: argparse.ArgumentParser) -> None:
    """Opt-in hedge overrides (#497); with none given the layer plans every aerial hedge as before."""
    ap.add_argument('--hedge-exclude', action='append', choices=dov.HEDGE_EXCLUSIONS, metavar='KIND',
                    help='drop aerial-inferred hedge columns touching buildings|doors|footpaths '
                         '(repeat for several); mapped hedges stay')
    ap.add_argument('--hedge-max-columns', type=int, metavar='N',
                    help='keep at most N aerial-inferred hedge columns (whole strips, best evidence first)')
    ap.add_argument('--aerial-date', metavar='YYYY-MM-DD',
                    help='date of the aerial the hedges were read from; only labels the "inferred" evidence line')


def overrides_from_args(a: argparse.Namespace) -> dov.HedgeOverrides | None:
    """The overrides the flags ask for, or ``None`` when none was given."""
    if not (a.hedge_exclude or a.hedge_max_columns is not None or a.aerial_date):
        return None
    return dov.HedgeOverrides(exclude=tuple(dict.fromkeys(a.hedge_exclude or ())),
                              max_columns=a.hedge_max_columns, aerial_date=a.aerial_date or '')


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--cell', required=True, help='tx,tz e.g. 48,-44')
    ap.add_argument('--apply', action='store_true', help='LIVE: needs SITE_OWNER + claimed lock')
    add_override_args(ap)
    a = ap.parse_args()
    cell = tuple(int(v) for v in a.cell.split(','))
    try:
        overrides = overrides_from_args(a)
    except ValueError as exc:
        ap.error(str(exc))
    return apply_cell(cell, overrides) if a.apply else run(cell, overrides)


if __name__ == '__main__':
    sys.exit(main())
