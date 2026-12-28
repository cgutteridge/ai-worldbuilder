"""Evidence-driven feature doors, approaches and entrance covers."""

from __future__ import annotations

from typing import TYPE_CHECKING
import math

import numpy as np

from cellmath import DIRS, OPP
from feature_spec import STOREY_H
from roof_cover import cover_state as cover_block, place_roof_block
from site_kit import ground_scan_range, is_bottom_half_slab
from stoop import DOOR_HEADROOM, FACE, overhead_blocks
from window_openings import STAIR_TREAD_MAX
import provenance as provenance_mod


if TYPE_CHECKING:
    from feature_build import Feature


def pair_hinge(facing: str, low: bool) -> str:
    """Hinge that puts one leaf of a double door on the pair's outer edge.

    Minecraft reads ``left`` and ``right`` looking along the door's ``facing``, so facing
    north or east the leaf at the lower x/z is the left one, and facing south or west the
    right one.

    @param facing: ``facing`` of the leaf block state (``north``, ``south``, ``east`` or ``west``)
    @param low: True for the leaf at the lower x (north/south) or z (east/west)
    @returns: ``left`` or ``right``
    """
    return 'left' if low == (facing in ('north', 'east')) else 'right'


def entrance_wall_candidates(walls, cells, inner, face, exposed, solid=None) -> list:
    """Wall cells on ``face`` that can take a door: interior behind, or through an angled wall.

    On a 45 degree front the column behind every face cell is a wall column too (it
    touches outside diagonally). Only when no cell on the face has interior directly
    behind it, a cell on a stair tread (:data:`STAIR_TREAD_MAX`) counts if the column
    behind is the mass's own, all four sides of it are enclosed and one of them is
    interior: clearing it gives a way in and no other hole. Straight fronts keep the
    direct rule.

    @param walls: wall columns of the mass; the result keeps their iteration order
    @param cells: all columns of the mass
    @param inner: interior columns
    @param face: ``N``/``S``/``E``/``W``
    @param exposed: callback (column, face) for exterior geometry
    @param solid: columns that enclose the column behind (default ``cells``)
    @returns: candidate ``(x, z)`` cells
    """
    dx, dz = DIRS[face]
    lx, lz = abs(dz), abs(dx)
    solid = cells if solid is None else solid
    out = {c for c in walls if exposed(c, face)}

    def on_tread(c: tuple[int, int]) -> bool:
        length = 1
        for sign in (1, -1):
            step = 1
            while (c[0] + sign * step * lx, c[1] + sign * step * lz) in out:
                length += 1
                step += 1
        return length <= STAIR_TREAD_MAX

    def enclosed_way_in(c: tuple[int, int]) -> bool:
        behind = (c[0] - dx, c[1] - dz)
        sides = [(behind[0] + sx, behind[1] + sz) for sx, sz in DIRS.values()]
        return (behind in cells and all(n in solid for n in sides)
                and any(n in inner for n in sides))

    found = [c for c in walls if c in out and (c[0] - dx, c[1] - dz) in inner]
    return found or [c for c in walls if c in out and on_tread(c) and enclosed_way_in(c)]


def missing_jambs(cell, face: str, b: int, is_solid) -> list:
    """Jamb positions beside a door that are not solid at door height (#164).

    @param cell: door wall ``(x, z)``
    @param face: ``N``/``S``/``E``/``W``
    @param b: floor y under the door
    @param is_solid: callback ``(x, y, z)``
    @returns: ``[(x, y, z)]`` on the wall line, at ``b+1``/``b+2``
    """
    lat = ((1, 0), (-1, 0)) if face in 'NS' else ((0, 1), (0, -1))
    return [(cell[0] + lx, y, cell[1] + lz) for lx, lz in lat for y in (b + 1, b + 2)
            if not is_solid(cell[0] + lx, y, cell[1] + lz)]


class DoorPlanning:
    """Evidence-driven feature doors, approaches and entrance covers.

    Used by feature_build.Build; methods share its feature-plan state.
    """

    def doors(self, k: int, f: Feature):
        """Place doors from ``facade_plan`` entrances for this feature's label.

        Unresolved entrances are printed and skipped. No plan entrances means
        no doors (legacy spruce / ``doors`` map removed in #146).

        @param k: feature index (unused; call-site parity)
        @param f: feature mass
        """
        del k
        self.plan_doors(f)

    def _door_jambs_solid(self, cell, face: str, b: int) -> bool:
        """True when both wall-line sides are solid at door height (guard rule).

        Uses block solidity like ``door_frame_issues`` / ``guard_door_frames``,
        not footprint ``f.walls`` membership (#164).

        @param cell: door wall ``(x, z)``
        @param face: ``N``/``S``/``E``/``W``
        @param b: floor y under the door
        @returns: whether both jamb columns are solid at ``b+1`` and ``b+2``
        """
        return not missing_jambs(cell, face, b, self._is_solid)

    def _ensure_door_jambs(self, cell, face: str, b: int) -> None:
        """Build missing jamb solids at ``b+1``/``b+2`` and keep them (#164).

        On stepped / rotated faces a coplanar wall neighbour may be absent; the
        door stays on the register cell and the jambs are written into the plan.

        @param cell: door wall ``(x, z)``
        @param face: ``N``/``S``/``E``/``W``
        @param b: floor y under the door
        """
        for q in missing_jambs(cell, face, b, self._is_solid):
            self.keep.add(q)
            self.set(*q, self.wall)

    def _entrance_wall_candidates(self, f: Feature, face: str, placed: set) -> list:
        """Unused wall cells on ``face`` from :func:`entrance_wall_candidates`.

        Jamb framing is ensured at place time via ``_ensure_door_jambs`` (#164);
        do not drop nearer cells when a framed cell exists elsewhere on the face
        (that jumped doors ~14 blocks on stepped rotated walls).

        @param f: feature mass
        @param face: ``N``/``S``/``E``/``W``
        @param placed: wall cells already used by a door
        @returns: candidate ``(x, z)`` cells
        """
        found = entrance_wall_candidates(f.walls, f.cells, f.inner, face, self.exposed)
        return [c for c in found if c not in placed]

    def _pick_entrance_wall(
        self, f: Feature, face: str, at, placed: set,
    ) -> tuple[int, int] | None:
        """Nearest wall cell on ``face`` to ``at`` (or mid-face when ``at`` absent).

        When choosing among equals by distance, prefer cells that already have
        solid jambs (same solidity rule as the door-frame guard).

        @param f: feature mass
        @param face: entrance face
        @param at: optional ``[x, z]`` from the plan
        @param placed: already used wall cells
        @returns: wall ``(x, z)`` or ``None``
        """
        cand = self._entrance_wall_candidates(f, face, placed)
        if not cand:
            return None

        def jamb_rank(c: tuple[int, int]) -> int:
            if not self.spec['door_frame']:
                return 0
            return 0 if self._door_jambs_solid(c, face, self._column_floor(f, c)) else 1

        if at is not None and isinstance(at, (list, tuple)) and len(at) == 2:
            ax, az = int(at[0]), int(at[1])
            return min(
                cand,
                key=lambda c: (
                    (c[0] - ax) ** 2 + (c[1] - az) ** 2,
                    jamb_rank(c),
                ),
            )
        if face in 'NS':
            mid = sum(c[0] for c in cand) / len(cand)
            return min(cand, key=lambda c: (abs(c[0] - mid), jamb_rank(c)))
        mid = sum(c[1] for c in cand) / len(cand)
        return min(cand, key=lambda c: (abs(c[1] - mid), jamb_rank(c)))

    def _outside_door_floor(
        self, f: Feature, cell, face: str, floor_offset: int,
    ) -> int:
        """Door floor from outside lidar ground; refuse stale live approaches (#204).

        Built work over the approach, such as a neighbour's roof cover, is not ground
        (:func:`stoop.overhead_blocks`, task 795). A raised floor stays low enough to walk under it.

        @param f: feature mass
        @param cell: wall ``(x, z)``
        @param face: facing letter
        @param floor_offset: blocks relative to outside ground (0 = level)
        @returns: floor block y under the door
        """
        dx, dz = DIRS[face]
        st = (cell[0] + dx, cell[1] + dz)
        if f.no in self.zone_data:
            grid = self.zone_data[f.no]
            ground = np.asarray(grid['ground_y'])
            ix, iz = st[0] - grid['x0'], st[1] - grid['z0']
            if not (0 <= iz < ground.shape[0] and 0 <= ix < ground.shape[1]):
                raise ValueError(f'lidar ground unavailable at {st[0]},{st[1]}')
            outside = float(ground[iz, ix])
        else:
            import lidar_provider as lp
            from world_frame import load_frame, mc_grid_to_en
            lidar = lp.tile_client(download=False)
            if lidar.missing('DTM', *lp.mc_box_en(*st, *st)):
                raise ValueError(f'lidar DTM cache missing at {st[0]},{st[1]}')
            frame = load_frame()
            east, north = mc_grid_to_en(np.array([st[0]]), np.array([st[1]]), frame)
            outside = float(np.trunc(lidar.sample('DTM', east, north, True))[0] + frame.y_offset)
        if not math.isfinite(outside):
            raise ValueError(f'lidar ground unavailable at {st[0]},{st[1]}')
        outside = int(outside)
        self._prefetch_live((st[0], y, st[1]) for y in ground_scan_range(outside))
        live_y = self.top_solid(*st, outside)
        if live_y is None or abs(live_y - outside) > 3:
            raise ValueError(
                f'live y={live_y}, lidar y={outside} at {st[0]},{st[1]} '
                '(maximum difference 3 blocks)'
            )
        floor = max(outside + int(floor_offset), outside)
        if floor > outside:
            overhead = overhead_blocks(self.live, *st, outside)
            if overhead:
                floor = min(floor, min(overhead) - DOOR_HEADROOM - 1)
        return min(floor, self._door_floor_cap(f, cell))

    def _door_floor_cap(self, f: Feature, cell: tuple[int, int]) -> int:
        """Highest door floor y that keeps the opening below the roof/lintel at a wall cell."""
        top = (getattr(f, 'zone_roof', None) or {}).get(cell, f.b + f.storeys * STOREY_H)
        return max(self._column_floor(f, cell), top - 3)

    def _column_floor(self, f: Feature, cell: tuple[int, int]) -> int:
        """Floor y at a column (local lidar ground when zoned, else ``f.b``).

        @param f: feature mass
        @param cell: ``(x, z)``
        @returns: floor block y
        """
        gy = getattr(f, 'zone_ground', None)
        if gy is not None and cell in gy:
            return int(gy[cell])
        return f.b

    def _set_door_leaf(self, cell, face: str, block: str, hinge: str, b: int, inward: bool = False):
        """Write one door leaf (lower+upper); clear outside stoop and inward vestibule.

        The inward clear (#143) stops ``door_to_wall`` when a storey floor sits at the
        door opening: air through the leaf height, floor underfoot left alone. Opening
        air/stoop cells are always added to ``keep`` so the earlier-build clash filter
        cannot drop them when ground already owns the column (live jubilee/west fail).
        Missing jamb solids at ``b+1``/``b+2`` are built and kept (#164) so stepped
        rotated walls stay on the register cell instead of jumping to a framed cell.
        Neither clear reaches the roof of a low shell, including its finish.

        @param cell: wall ``(x, z)``
        @param face: facing letter
        @param block: door block id (e.g. ``iron_door``)
        @param hinge: ``left`` or ``right``
        @param b: floor y
        @param inward: write the leaf facing into the building (#513). A closed door panel hugs the block
            edge opposite its facing, so an outward-facing leaf sits 13/16 of a block behind the street
            face of a glass front; an inward-facing leaf has its panel on the street edge, flush with it.
            ``face`` still names the outward side for the stoop and the clear. Shop fronts pass True;
            house and plan doors keep the recessed reveal.
        """
        dx, dz = DIRS[face]
        face_name = FACE[OPP[face]] if inward else FACE[face]
        for y, part in ((b + 1, 'lower'), (b + 2, 'upper')):
            self.set(cell[0], y, cell[1],
                     f'{block}[facing={face_name},half={part},hinge={hinge},open=false]')
        # Lintel on the wall column (shell may have left air at door height on stepped faces).
        self.keep.add((cell[0], b + 3, cell[1]))
        self.set(cell[0], b + 3, cell[1], self.wall)
        self._ensure_door_jambs(cell, face, b)
        st = (cell[0] + dx, cell[1] + dz)
        self.keep.add((st[0], b, st[1]))
        self.set(st[0], b, st[1], 'smooth_stone')
        # Zoned roofs are laid before doors. The third clearance row is at the
        # lintel Y and must not cut through a low deck over the vestibule (#532).
        decks = {c: y for f in getattr(self, 'features', ()) for c, y in getattr(f, 'carpet_cells', {}).items()}
        for f in getattr(self, 'features', ()):
            for c, y in (getattr(f, 'zone_roof', None) or {}).items():
                decks[c] = min(y, decks.get(c, y))
        overhead = overhead_blocks(self.live, *st, b)        # nor through a neighbour's roof cover
        if overhead:
            decks[st] = min(min(overhead), decks.get(st, b + 4))
        for y in range(b + 1, b + 4):
            if y >= decks.get(st, b + 4):
                continue
            self.keep.add((st[0], y, st[1]))
            self.set(st[0], y, st[1], 'air')
        inn = (cell[0] - dx, cell[1] - dz)
        for y in range(b + 1, b + 4):
            if y >= decks.get(inn, b + 4):
                continue
            self.keep.add((inn[0], y, inn[1]))
            self.set(inn[0], y, inn[1], 'air')

    def _pair_door_leaf(
        self, f: Feature, face: str, c0: tuple[int, int], placed: set, at,
    ) -> tuple[int, int] | None:
        """Lateral coplanar wall neighbour for a second leaf (#165).

        Only same-plane offsets (east/west on an N/S face, north/south on an E/W
        face). Diagonal cells across a step are never considered — they put the
        leaves in different planes and fail the frame guard. Step-corner walls
        that lack an ``inner`` cell behind still count: they are wall + exposed
        to ``face``. Jamb / step solids at ``b+1``/``b+2`` are built when the
        leaf is placed (``_ensure_door_jambs``).

        @param f: feature mass
        @param face: entrance face
        @param c0: primary leaf wall cell
        @param placed: wall cells already used by a door
        @param at: optional register ``[x, z]`` (tie-break toward it)
        @returns: pair ``(x, z)`` or ``None``
        """
        lat = (1, 0) if face in 'NS' else (0, 1)
        ax = int(at[0]) if isinstance(at, (list, tuple)) and len(at) == 2 else c0[0]
        az = int(at[1]) if isinstance(at, (list, tuple)) and len(at) == 2 else c0[1]
        opts = [
            (c0[0] + lat[0], c0[1] + lat[1]),
            (c0[0] - lat[0], c0[1] - lat[1]),
        ]
        opts.sort(key=lambda c: (c[0] - ax) ** 2 + (c[1] - az) ** 2)
        for c in opts:
            if c in placed or c not in f.walls:
                continue
            if not self.exposed(c, face):
                continue
            return c
        return None

    def plan_doors(self, f: Feature) -> None:
        """Place doors and queue entrance covers; skip unresolved entrances.

        @param f: feature mass
        """
        body = (self.spec.get('facade_plan') or {}).get(f.no) or {}
        rows = body.get('entrances') or []
        placed: set = set()
        f.door = None
        f.rear = None
        f.door_cells = set()
        f.door_provenance = {}
        f.entrance_placements = {}
        for index, row in enumerate(rows):
            if not isinstance(row, dict):
                continue
            eid = str(row.get('id') or '?')
            if provenance_mod.is_unresolved(row.get(provenance_mod.PROVENANCE_KEY)):
                reason = (row.get(provenance_mod.PROVENANCE_KEY) or {}).get(
                    'unresolved_reason',
                ) or ''
                print(f'door {eid}: unresolved ({reason})')
                continue
            face = row.get('face')
            leaves = row.get('leaves')
            block = row.get('block')
            if face not in DIRS or leaves not in (1, 2) or not isinstance(block, str):
                print(f'door {eid}: incomplete placed entrance: skipped')
                continue
            at = row.get('at')
            c0 = self._pick_entrance_wall(f, face, at, placed)
            if c0 is None:
                print(f'door {eid}: no wall on face {face}: skipped')
                continue
            if at is not None and isinstance(at, (list, tuple)) and len(at) == 2:
                ax, az = int(at[0]), int(at[1])
                moved = abs(c0[0] - ax) + abs(c0[1] - az)
                if moved:
                    print(
                        f'door {eid}: moved {moved} blocks from register '
                        f'{ax},{az} to {c0[0]},{c0[1]}'
                    )
            lat = (1, 0) if face in 'NS' else (0, 1)
            cells = [c0]
            if leaves == 2:
                pair = self._pair_door_leaf(f, face, c0, placed, at)
                if pair is None:
                    print(f'door {eid}: no pair cell; using 1-leaf')
                    leaves = 1
                else:
                    cells = sorted([c0, pair], key=lambda c: c[0] * lat[0] + c[1] * lat[1])
            offset = row.get('floor_offset')
            if not isinstance(offset, int) or isinstance(offset, bool):
                offset = 0
            try:
                floors = [self._outside_door_floor(f, c, face, offset) for c in cells]
            except ValueError as exc:
                print(f'door {eid}: refused ({exc})')
                continue
            # One floor for both leaves (#669): the higher side, so neither sits below the ground
            # outside, unless the lower of the two roofs needs it down.
            b = min([max(floors), *(self._door_floor_cap(f, c) for c in cells)])
            hinges = ('left',) if leaves == 1 else tuple(pair_hinge(FACE[face], low) for low in (True, False))
            for cell, hinge in zip(cells, hinges):
                self._set_door_leaf(cell, face, block, hinge, b)
                placed.add(cell)
                f.door_cells.add(cell)
                f.door_provenance[cell] = row.get('provenance') or {}
                f.entrance_placements.setdefault(index, set()).add(cell)
            cover = row.get('awning_like') or {}
            if cover.get('kind') in ('awning', 'covered_area', 'porch_roof'):
                self._entrance_covers.append((
                    f, eid, cover, face, cells, b + cover.get('height', 3),
                ))
            dx, dz = DIRS[face]
            # Across a slope the two lanes meet the ground at different places: step out both.
            split = min(floors) < max(floors)
            for cell, own in zip(cells if split else cells[:1], floors):
                st = (cell[0] + dx, cell[1] + dz)
                if split:
                    for y in range(own + 1, b):    # no gap under a stoop raised past one block
                        self.kset(st[0], y, st[1], 'stone')
                self.step_out(st, face, b)
            if f.door is None:
                f.door = cells[0]
            print(
                f'door {eid} {leaves}-leaf {block} '
                f'at {cells[0][0]},{b + 1},{cells[0][1]} facing {FACE[face]}'
            )

    def entrance_covers(self) -> None:
        """Place covers queued by ``plan_doors`` after roof and detail passes.

        Slab roofs default to one block beyond each leaf edge; explicit width
        is centered on the leaves, with an odd extra block on the lower x/z side.
        Porch posts stand at the two outer front corners outside the leaf span,
        leaving the door approach walkable.
        Known materials without a slab use their full block and record a warning.

        @returns: None
        """
        self._entrance_cover_reports = []
        for f, eid, cover, face, cells, roof_y in self._entrance_covers:
            depth = cover.get('depth') or 1
            kind = cover['kind']
            dx, dz = DIRS[face]
            lx, lz = (1, 0) if face in 'NS' else (0, 1)
            start = cells[0]
            width = cover.get('width', len(cells) + 2)
            lateral_start = (len(cells) - width) // 2
            lateral_end = lateral_start + width - 1
            requested = {}
            blocked = 0
            raw = f.roof.get('material') or 'smooth_stone'
            cover_state = cover_block(raw, context=f'{self.name}: door {eid} cover')
            if not is_bottom_half_slab(cover_state):
                self._roof_warnings.append(
                    f'roof material {raw!r} has no slab; using full block {cover_state}'
                )
            way = cover.get('way')
            if way is not None:
                columns = self.cover_ways[way][1]
                targets = [(x, z, False) for x, z in sorted(columns)]
                width = max(x * lx + z * lz for x, z in columns) - min(
                    x * lx + z * lz for x, z in columns) + 1
                depth = max(x * dx + z * dz for x, z in columns) - min(
                    x * dx + z * dz for x, z in columns) + 1
            else:
                targets = [
                    (start[0] + lx * lateral + dx * outward,
                     start[1] + lz * lateral + dz * outward,
                     kind == 'porch_roof' and outward == depth
                     and lateral in (lateral_start, lateral_end)
                     and not 0 <= lateral < len(cells))
                    for lateral in range(lateral_start, lateral_end + 1)
                    for outward in range(1, depth + 1)
                ]
            for x, z, post in targets:
                # A mapped roof way is owned by this entrance, but its building's
                # walls and other masses remain protected even where polygons overlap.
                if (x, z) in self.by_no_all_cells and (way is None or (x, z) in self.owner
                                                     or (x, z) in self.cover_foreign):
                    blocked += 1
                    continue
                place_roof_block(self, (x, roof_y, z), cover_state)
                requested[(x, roof_y, z)] = self.p.cells[(x, roof_y, z)]
                if post:
                    ground_y = self.top_solid(x, z, roof_y)
                    if ground_y is not None:
                        for y in range(ground_y + 1, roof_y):
                            self.set(x, y, z, self.wall)
            self._entrance_cover_reports.append((eid, kind, depth, width, roof_y, blocked, requested))

    def entrance_cover_report(self) -> None:
        """Report roof-block counts from the final plan, after ownership filtering."""
        for eid, kind, depth, width, roof_y, blocked, requested in self._entrance_cover_reports:
            placed = sum(self.p.cells.get(q) == state for q, state in requested.items())
            filtered = len(requested) - placed
            print(f'door {eid} cover {kind} depth {depth} width {width} y {roof_y}: '
                  f'placed {placed}, skipped {blocked + filtered} roof blocks '
                  f'(building cells {blocked}, filtered {filtered})')
            if placed == 0:
                print(f'WARNING: door {eid} requested cover places 0 blocks')
