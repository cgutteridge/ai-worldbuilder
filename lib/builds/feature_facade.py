"""Feature facade glazing, street faces, shopfronts and their diagnostics."""

from __future__ import annotations

from typing import TYPE_CHECKING
import hashlib
import math
import re
import statistics
import textwrap

from cellmath import DIRS, N4, N8, OPP, segment_distance
from feature_doors import pair_hinge
from feature_spec import STOREY_H
from site_kit import AIR_IDS, bid
from stoop import FACE
from window_openings import STAIR_TREAD_MAX
import facade_plan as facade_plan_mod
import land_use
import sign_options


if TYPE_CHECKING:
    from feature_build import Feature


FASCIA_COLOURS = ('blue', 'green', 'red', 'cyan', 'orange', 'purple')


# Light concrete bands. Name lettering is chosen against the sign board.
LIGHT_FASCIA = frozenset({'cyan', 'orange', 'lime', 'yellow', 'white', 'pink'})


# Facade exposure intentionally excludes void_air; volume checks include it.
_OUTSIDE_AIR_EXCLUSIONS = frozenset({'void_air'})


_OUTSIDE_AIRS = tuple('minecraft:' + name for name in AIR_IDS if name not in _OUTSIDE_AIR_EXCLUSIONS)


_AIRS = tuple('minecraft:' + name for name in AIR_IDS)


def fascia_colour(key: str) -> str:
    """Stable fascia colour from a mapped name or feature label.

    @param key: name, brand, unit or feature label
    @returns: a concrete colour name
    """
    digest = hashlib.sha256(key.encode()).digest()
    return FASCIA_COLOURS[int.from_bytes(digest[:4], 'big') % len(FASCIA_COLOURS)]


def contrasting_sign_colour(fascia: str = '', *, wood: str = 'oak') -> str:
    """Dye colour that reads on the sign board (map-colour contrast).

    Text is judged against the board, not the fascia band. ``fascia`` is
    accepted for older call sites and ignored.

    @param fascia: unused (legacy)
    @param wood: sign wood family (default oak)
    @returns: dye name with enough contrast on that board
    """
    return sign_options.resolve_text_colour(wood or sign_options.default_wood(), None)


# A one-step notch is filled; deeper recesses begin a separate facade run.
MAX_SHOP_STEP = 2
SHOP_FASCIA_ROWS = 2          # the class shopfront's fascia board height; a building's own read may say 1


# Square a shop row only when it lies this close to a cardinal axis.
# Measured 2026-11-23 from the Portswood Road parade (trial #257, cell 51,-37),
# British National Grid to the world frame (easting 436248, northing 109608):
# shop long edges sit 36.7°–44.9° off the nearest axis (median 42.5°); the long
# road run through the cell is 42.7°. 15° is under half that shallowest front.
# A 1-in-5 drift measures about 11° and still squares; a 1-in-3 stair measures
# about 18° and keeps its steps. A one-block notch on a straight row is about 0.4°.
# A grid-aligned corner is not judged by that row angle: each arm is measured
# on its own, so an L still squares when the whole front is about 45°, and a
# one-block notch stays on the arm it steps off.
SHOP_SQUARE_MAX_ANGLE = 15


# Cells in a contiguous cardinal run of this length form a wall arm.
# Two cells is a corner return. One cell is a step, not an arm.
_CORNER_ARM = 2


def front_row_angle(cells) -> float:
    """Degrees of these columns from the nearest cardinal axis.

    One column, or none, is 0. Otherwise this is the major axis of the column
    centres, folded into 0–45 (0 along the grid, 45 on a diagonal).

    @param cells: ``(x, z)`` columns
    @returns: angle in degrees
    """
    pts = list(cells)
    if len(pts) < 2:
        return 0.0
    mx = sum(p[0] for p in pts) / len(pts)
    mz = sum(p[1] for p in pts) / len(pts)
    sxx = sum((p[0] - mx) ** 2 for p in pts)
    szz = sum((p[1] - mz) ** 2 for p in pts)
    sxz = sum((p[0] - mx) * (p[1] - mz) for p in pts)
    angle = abs(math.degrees(0.5 * math.atan2(2 * sxz, sxx - szz))) % 180
    angle = min(angle, 180 - angle)
    return min(angle, 90 - angle)


def _contiguous_runs(values: list[int]) -> list[list[int]]:
    """Split sorted unique coordinates into adjacent runs.

    @param values: coordinates along one axis
    @returns: runs of values that differ by 1
    """
    ordered = sorted(set(values))
    if not ordered:
        return []
    runs = [[ordered[0]]]
    for value in ordered[1:]:
        if value == runs[-1][-1] + 1:
            runs[-1].append(value)
        else:
            runs.append([value])
    return runs


def _corner_arms(cells: set) -> tuple[set, set]:
    """East-west and north-south runs of at least :data:`_CORNER_ARM` cells.

    @param cells: front columns
    @returns: ``(horizontal, vertical)`` columns on those runs
    """
    by_z: dict[int, list[int]] = {}
    by_x: dict[int, list[int]] = {}
    for x, z in cells:
        by_z.setdefault(z, []).append(x)
        by_x.setdefault(x, []).append(z)
    horizontal = {
        (x, z)
        for z, xs in by_z.items()
        for run in _contiguous_runs(xs)
        if len(run) >= _CORNER_ARM
        for x in run
    }
    vertical = {
        (x, z)
        for x, zs in by_x.items()
        for run in _contiguous_runs(zs)
        if len(run) >= _CORNER_ARM
        for z in run
    }
    return horizontal, vertical


def _cells_touching(arm: set, spare: set) -> set:
    """Spare columns that share a side or a corner with ``arm``.

    A one-block notch on a straight arm touches that arm only at the
    corners beside the gap. The front component is 8-connected, so the
    notch is still part of the arm.

    @param arm: columns already on a wall arm
    @param spare: columns on neither arm
    @returns: spare columns one block off the arm
    """
    if not arm or not spare:
        return set()
    return {
        (x + dx, z + dz)
        for x, z in arm
        for dx, dz in N8
        if (x + dx, z + dz) in spare
    }


def _axis_aligned_corner(cells: set) -> bool:
    """True when the columns are two grid-aligned arms, one east-west and one north-south.

    An L measures about 45° on its principal axis, so the row angle cannot
    see the arms. Each arm is measured on its own. A one-block notch stays
    with the arm it steps off, and an arm may be only two cells. A diagonal
    stair has no second arm, or that arm is itself steep, so the row angle
    decides.

    @param cells: one connected component of front columns
    @returns: whether the component is a grid-aligned corner
    """
    horizontal, vertical = _corner_arms(cells)
    if not horizontal or not vertical:
        return False
    spare = cells - horizontal - vertical
    horizontal = horizontal | _cells_touching(horizontal, spare)
    vertical = vertical | _cells_touching(vertical, spare)
    if not cells <= horizontal | vertical:
        return False
    limit = SHOP_SQUARE_MAX_ANGLE
    return front_row_angle(horizontal) <= limit and front_row_angle(vertical) <= limit


def _square_shop_row(cells: set) -> bool:
    """True when this connected front should snap onto straight runs.

    A short front with one step is not squared (#514): it follows the wall steps like any
    steeper row, and the door takes its frame from the steps (see ``_frame_shop_door``).

    @param cells: one connected component of front columns
    @returns: whether the row is near a cardinal axis, or is a grid-aligned corner
    """
    if _axis_aligned_corner(cells):
        return True
    return front_row_angle(cells) <= SHOP_SQUARE_MAX_ANGLE


def fit_straight_runs(fronts: dict) -> list[dict]:
    """Square near-axis shop fronts and leave a steep row as wall steps.

    A connected front within :data:`SHOP_SQUARE_MAX_ANGLE` of a cardinal axis,
    and a grid-aligned corner, become straight runs. One run per stretch whose
    recess is at most :data:`MAX_SHOP_STEP` blocks. An already straight front is
    unchanged. Each stretch snaps to its own streetward edge, and every block
    between a recessed column and that edge is fill, so the fascia above the
    glass meets wall rather than a gap.

    A steeper row is not squared. Each column stays a step with its own face
    and no fill. The glass, the fascia and the door then sit on that step, one
    block outward along its face, so they still touch the wall.

    @param fronts: ``{(x, z): 'N'|'S'|'E'|'W'}``
    @returns: list of ``{'face', 'line', 'fill', 'sources'}``; ``line`` is ordered
        along the run, ``fill`` is the cells to build that are not already front
        columns, ``sources`` is the front columns the run came from
    """
    if not fronts:
        return []
    remaining = set(fronts)
    runs = []
    while remaining:
        start = min(remaining)
        comp = {start}
        remaining.remove(start)
        todo = [start]
        while todo:
            x, z = todo.pop()
            for dx in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    if not dx and not dz:
                        continue
                    nxt = (x + dx, z + dz)
                    if nxt in remaining:
                        remaining.remove(nxt)
                        comp.add(nxt)
                        todo.append(nxt)
        if _square_shop_row(comp):
            runs.extend(_runs_within_step(comp, fronts))
        else:
            runs.extend(_stepped_shop_runs(comp, fronts))
    return runs


def _runs_within_step(cells: set, fronts: dict) -> list[dict]:
    """Split one connected front wherever the recess exceeds :data:`MAX_SHOP_STEP`.

    @param cells: front columns in one component
    @param fronts: face of every front column
    @returns: straight runs, each no deeper than the step limit
    """
    horizontal = sum(fronts[c] in 'NS' for c in cells) >= sum(fronts[c] in 'EW' for c in cells)

    def cross(cell):
        return cell[1] if horizontal else cell[0]

    def along(cell):
        return cell[0] if horizontal else cell[1]

    ordered = sorted(cells, key=lambda cell: (along(cell), cross(cell)))
    groups = []
    current = []
    for cell in ordered:
        trial = current + [cell]
        span = max(cross(c) for c in trial) - min(cross(c) for c in trial)
        if current and span > MAX_SHOP_STEP:
            groups.append(current)
            current = [cell]
        else:
            current.append(cell)
    if current:
        groups.append(current)
    return [_straight_run(set(group), fronts) for group in groups]


def _straight_run(cells: set, fronts: dict) -> dict:
    """Snap one connected front onto its streetward edge.

    @param cells: front columns in one component
    @param fronts: face of every front column
    @returns: ``{'face', 'line', 'fill', 'sources'}``
    """
    horizontal = sum(fronts[c] in 'NS' for c in cells) >= sum(fronts[c] in 'EW' for c in cells)
    if horizontal:
        face = 'N' if sum(fronts[c] == 'N' for c in cells) >= sum(fronts[c] == 'S' for c in cells) else 'S'
        street_low = face == 'N'
        alongs = sorted({c[0] for c in cells})
        outer = min(c[1] for c in cells) if street_low else max(c[1] for c in cells)
        line = [(along, outer) for along in alongs]
    else:
        face = 'W' if sum(fronts[c] == 'W' for c in cells) >= sum(fronts[c] == 'E' for c in cells) else 'E'
        street_low = face == 'W'
        alongs = sorted({c[1] for c in cells})
        outer = min(c[0] for c in cells) if street_low else max(c[0] for c in cells)
        line = [(outer, along) for along in alongs]
    step = -1 if street_low else 1
    fill = set()
    for cell in cells:
        cursor = cell[1] if horizontal else cell[0]
        along = cell[0] if horizontal else cell[1]
        while cursor != outer:
            cursor += step
            fill.add((along, cursor) if horizontal else (cursor, along))
    fill -= set(cells)
    return {'face': face, 'line': line, 'fill': fill, 'sources': set(cells)}


def _stepped_shop_runs(cells: set, fronts: dict) -> list[dict]:
    """Leave a steep shop row as one run per wall step.

    Nothing is filled and nothing is snapped to a streetward line. Each column
    keeps the face it was given. The glass and the fascia go one block outward
    along that face, and a door stays on the step.

    @param cells: front columns in one component
    @param fronts: face of every front column
    @returns: runs shaped like :func:`_straight_run`, with empty fill
    """
    return [
        {'face': fronts[cell], 'line': [cell], 'fill': set(), 'sources': {cell}}
        for cell in sorted(cells)
    ]


def _stair_flights(runs: list, face: str) -> list[list]:
    """Join consecutive short treads of a stair-stepped face into flights for glazing rows.

    A rotated front exposes one or two columns per wall step, so a pier on both
    ends of every run leaves no window (#466). Treads whose columns follow on
    along the face become one flight, and the row's rhythm runs along the flight
    instead; its two ends stay piers. A longer straight run keeps its own rhythm.
    Only the pier rhythm uses flights: an explicit ``rhythm`` string already
    glazes a short run from its first letter.

    @param runs: ordered runs from :meth:`FacadePlanning.face_runs`
    @param face: ``N``/``S``/``E``/``W``
    @returns: runs and flights, each ordered along the face
    """
    along = 0 if face in 'NS' else 1
    out, flight = [], []
    for run in sorted(runs, key=lambda r: r[0][along]):
        if len(run) > STAIR_TREAD_MAX:
            out.append(run)
            continue
        if flight and run[0][along] != flight[-1][along] + 1:
            out.append(flight)
            flight = []
        flight = flight + list(run)
    if flight:
        out.append(flight)
    return out


def _shop_door_cell(runs: list) -> tuple[int, int]:
    """Column for a shop door when the plan did not register one.

    A squared run uses its middle cell. A stepped front has no straight run,
    so the door sits on the wall step nearest the middle of the row.

    @param runs: dressed runs with at least one line cell
    @returns: ``(x, z)``
    """
    longest = max(runs, key=lambda run: (len(run['line']), run['line']))
    if len(longest['line']) > 1:
        return longest['line'][len(longest['line']) // 2]
    lines = [cell for run in runs for cell in run['line']]
    cx = statistics.mean(cell[0] for cell in lines)
    cz = statistics.mean(cell[1] for cell in lines)
    return min(lines, key=lambda cell: (abs(cell[0] - cx) + abs(cell[1] - cz), cell))


class FacadePlanning:
    """Feature facade glazing, street faces, shopfronts and their diagnostics.

    Used by feature_build.Build; methods share its feature-plan state.
    """

    def step_sill(self, f: Feature, c: tuple[int, int], face: str) -> int | None:
        """Top y of the lower part of the same feature beside a wall column, else ``None``.

        A zone step (#473): the neighbour in ``face`` direction belongs to this feature
        and its roof is lower, so the wall between them is a window face above that roof.
        Only windows use it; :meth:`exposed` (doors, house builds) is unchanged. The
        sill counts a finish carpet laid on the lower deck.

        @param f: feature mass
        @param c: wall column ``(x, z)``
        @param face: ``N``/``S``/``E``/``W``
        @returns: highest solid y of the lower neighbour, or ``None`` when not a step face
        """
        roof = getattr(f, 'zone_roof', None)
        if not roof or c not in roof:
            return None
        dx, dz = DIRS[face]
        n = (c[0] + dx, c[1] + dz)
        if n not in roof or n not in f.cells or roof[n] >= roof[c]:
            return None
        return roof[n] + (1 if n in (getattr(f, 'carpet_cells', None) or {}) else 0)

    def face_runs(self, f: Feature, face: str, steps: bool = False) -> list[list]:
        """Contiguous straight wall runs exposed to ``face``, each sorted along the face.

        An L-shaped or notched mass yields several runs (one per constant edge
        coordinate), so pier rhythm applies per straight stretch — not across a
        courtyard notch. Corner cells stay in their run (craftsmanship end piers).

        @param f: feature mass
        @param face: ``N``/``S``/``E``/``W``
        @param steps: keep only the columns whose ``face`` side is a lower part of the
            same feature (:meth:`step_sill`) instead of the outside ones; window planning only.
            The glazing-share report counts outside faces only.
        @returns: list of ordered ``(x, z)`` runs
        """
        def wanted(c):
            if steps:
                return self.step_sill(f, c, face) is not None and not self.exposed(c, face)
            return self.exposed(c, face)
        cand = [c for c in f.walls if wanted(c)]
        if not cand:
            return []
        by_edge: dict = {}
        if face in 'NS':
            for c in cand:
                by_edge.setdefault(c[1], []).append(c)
            along = 0
        else:
            for c in cand:
                by_edge.setdefault(c[0], []).append(c)
            along = 1
        runs = []
        for _edge, cells in sorted(by_edge.items()):
            cells = sorted(cells, key=lambda c: c[along])
            run = [cells[0]]
            for c in cells[1:]:
                prev = run[-1]
                if c[along] == prev[along] + 1:
                    run.append(c)
                else:
                    runs.append(run)
                    run = [c]
            runs.append(run)
        return runs

    def face_run(self, f: Feature, face: str) -> list:
        """All wall cells exposed to ``face`` (concat of ``face_runs``), for share totals.

        @param f: feature mass
        @param face: ``N``/``S``/``E``/``W``
        @returns: ordered ``(x, z)`` cells
        """
        out = []
        for run in self.face_runs(f, face):
            out.extend(run)
        return out

    @staticmethod
    def facade_roles(row: dict, n: int) -> list[str]:
        """Expand a facade row into per-cell roles (``W`` glaze, ``B`` balcony, ``_`` pier).

        Without ``rhythm``, uses 2-wide windows and ``pier`` solids; end cells are piers.

        @param row: facade table row
        @param n: face length in cells
        @returns: list of length ``n``
        """
        if n <= 0:
            return []
        rhythm = row.get('rhythm')
        if rhythm:
            chars = list(rhythm)
            roles = (chars * ((n // len(chars)) + 1))[:n]
        else:
            pier = row['pier']
            win_w = 2
            period = win_w + pier
            roles = []
            for i in range(n):
                if period > 0 and (i % period) < win_w:
                    roles.append('W')
                else:
                    roles.append('_')
            roles[0] = '_'
            if n > 1:
                roles[-1] = '_'
        return roles

    def _door_keepout(self, f: Feature) -> set:
        """Wall cells that must not become glass (every placed door leaf).

        @param f: feature mass
        @returns: set of ``(x, z)``
        """
        cells = set(getattr(f, 'door_cells', ()) or ())
        for q in (getattr(f, 'door', None), getattr(f, 'rear', None)):
            if q:
                cells.add(q)
        return cells

    def _column_roof_y(self, f: Feature, cell: tuple[int, int]) -> int | None:
        """Roof y for a column when zoned; ``None`` means uniform-storey shell.

        @param f: feature mass
        @param cell: ``(x, z)``
        @returns: roof block y or ``None``
        """
        roof = getattr(f, 'zone_roof', None)
        if roof is None:
            return None
        return roof.get(cell)

    def _band_top(self, f: Feature, cell: tuple[int, int]) -> int:
        """Highest row a street-face band may write on a column.

        The row under the roof, or the deck row itself when a carpet finish made it the
        wall top course (#455): there the fascia is that top course.

        @param f: feature mass
        @param cell: ``(x, z)``
        @returns: block y
        """
        roof_y = self._column_roof_y(f, cell)
        roof_y = roof_y if roof_y is not None else f.b + f.storeys * STOREY_H
        return roof_y if cell in (getattr(f, 'carpet_cells', None) or {}) else roof_y - 1

    def _tread_roles(self, run: list, face: str, roles: list[str], keep=()) -> list[str]:
        """Move the rhythm of a two-column tread off its corner onto its flat column (#692).

        On a front at a slant such as one in two, each tread is one corner column (exposed two
        ways, not glazed) and one flat column. A rhythm that lands on the corner loses the
        window, so the flat column takes it. A tread the rhythm leaves solid stays solid,
        and so does one whose corner glazing is evidenced. The two ends of the run stay
        piers. One-column treads and straight runs keep their roles.

        @param run: ordered flight or run of wall cells on ``face``
        @param face: ``N``/``S``/``E``/``W``
        @param roles: roles from :meth:`facade_roles`
        @param keep: corner cells with evidenced glazing
        @returns: roles with each tread window on the flat column
        """
        edge = 1 if face in 'NS' else 0
        flat = [sum(self.exposed(c, d) for d in DIRS) == 1 for c in run]
        out = list(roles)
        start = 0
        for end in range(1, len(run) + 1):
            if end < len(run) and run[end][edge] == run[start][edge]:
                continue
            if end - start == 2 and flat[start] != flat[start + 1] and 'W' in roles[start:end]:
                i, corner = (start, start + 1) if flat[start] else (start + 1, start)
                if run[corner] in keep:
                    start = end
                    continue
                out[corner] = '_'
                out[i] = 'W' if 0 < i < len(run) - 1 else '_'
            start = end
        return out

    def windows(self, f: Feature):
        """Resolve intended glazing as complete bounded openings before writing glass."""
        from floor_reference import outside_ground
        from window_openings import Window, choose_windows, report_lines
        self.window_reports[f.no] = {}
        facades = facade_plan_mod.glazing_by_face(self.spec.get('facade_plan'), f.no)
        if not facades and self._suppress_window_grid(f):
            return  # an industrial or big-box street face replaces the unevidenced all-face storey grid
        shop_band = self._shop_band_tops(f)
        door = self._door_keepout(f)
        candidates = []
        # Preserve actual door leaves and their lateral framing, including jambs
        # that were already solid before the door builder ran.
        protected = set(self.keep)
        for pos, state in self.p.cells.items():
            if '_door[' in state:
                x, y, z = pos
                protected.add(pos)
                for dx, dz in DIRS.values():
                    protected.add((x + dx, y, z + dz))
        for face in sorted(facades or DIRS):
            edge = 1 if face in 'NS' else 0
            # A zone-step wall (#473) is planned apart from the outside wall: its own runs,
            # pier rhythm and staircase test, so outside windows stay where they were.
            groups = [(runs, len({c[edge] for run in runs for c in run}) > 1)
                      for runs in (self.face_runs(f, face), self.face_runs(f, face, steps=True))]
            rows = {r['storey']: r for r in facades.get(face, [])}
            for storey in range(f.storeys):
                row = rows.get(storey + 1)
                if facades and not row:
                    continue
                base = f.b + storey * STOREY_H
                for run, stepped in ((r, stepped) for runs, stepped in groups
                                     for r in (_stair_flights(runs, face)
                                               if row and stepped and not row.get('rhythm') else runs)):
                    roles = self.facade_roles(row, len(run)) if row else [
                        'W' if (c[0] if face in 'NS' else c[1]) % 2 == 0 else '_' for c in run]
                    corner_cells = {tuple(v['at']) for v in (row or {}).get('corner_glazing', [])}
                    if row and stepped and not row.get('rhythm'):
                        roles = self._tread_roles(run, face, roles, corner_cells)
                    for c, role in zip(run, roles):
                        if c in door:
                            continue
                        if not row and any(abs(c[0] - q[0]) + abs(c[1] - q[1]) < 3 for q in door):
                            continue
                        ry = self._column_roof_y(f, c)
                        sill = self.step_sill(f, c, face)
                        for dy in range(STOREY_H):
                            y = base + dy
                            if ry is not None and y >= ry:
                                continue
                            if sill is not None and y <= sill:
                                continue  # below the lower roof of the same building
                            if c in shop_band and y <= shop_band[c]:
                                continue  # the shopfront band owns this part of the street face
                            pos = (c[0], y, c[1])
                            if row and row.get('wall') and pos not in protected and c not in door:
                                self.set(*pos, row['wall'])
                            wanted = role == 'W' and (dy >= STOREY_H - row['glazed_h'] if row else dy == 2)
                            if wanted:
                                candidates.append(Window(pos, face, stepped, c in corner_cells))
        positions = {(w.pos[0] + DIRS[w.face][0], w.pos[2] + DIRS[w.face][1])
                     for w in candidates}
        ground = outside_ground(positions, self.zone_data.get(f.no))
        for w in candidates:
            sill = self.step_sill(f, (w.pos[0], w.pos[2]), w.face)
            if sill is not None:  # the lower roof is the sill, not terrain
                ground[w.pos[0] + DIRS[w.face][0], w.pos[2] + DIRS[w.face][1]] = sill
        def step_face(c, d):
            return self.step_sill(f, c, d) is not None
        def block(x, y, z):
            return self.p.cells.get((x, y, z), 'minecraft:air')
        writes, report = choose_windows(candidates, block=block, walls=f.walls,
            exposed=self.exposed, outside_ground=ground, protected=protected, step=step_face)
        for pos, state in writes.items():
            self.set(*pos, state)
        self._window_lines.extend(report_lines(f.no, report))
        from build_evidence import window_fit_summary
        self.window_reports[f.no] = window_fit_summary(candidates, writes, report)

    def _street_face_rule(self, f: Feature) -> dict | None:
        tags = self.building_tags.get(f.no, {})
        cls = self.land_uses.get(f.no, land_use.classify_building(tags)['class'])
        roof = getattr(f, 'zone_roof', None)
        height = max(roof[c] - self._column_floor(f, c) for c in f.cells) if roof else f.storeys * STOREY_H
        own = sign_options.label_sign_options(self.spec, f.no)
        rule = land_use.street_face_defaults(
            cls, tags, columns=len(f.cells), height=height, shopfront=own.get('shopfront'))
        return self._own_shop_look(f, rule) if rule and rule['kind'] == 'shop' else rule

    def _own_shop_look(self, f: Feature, rule: dict) -> dict:
        """The class shop recipe with this building's own ground-floor look laid over it (#512).

        ``signs[label]`` may carry ``base_rows`` (wall under the glass), ``glass_rows`` and ``fascia_rows``, read
        from the building's own street-level frames. A key that is absent keeps the class recipe; there is no
        look shared between buildings. Zero fascia rows omit the band without increasing the glass rows.
        ``glass_height`` is the whole opening from the shop floor to the underside
        of the fascia, so base and glass together, which is what band fitting and window planning measure.
        ``pier_every`` (glass columns between piers) and ``pier_width`` (pier columns, default 1) are read from the
        same row (#583) and passed on only when ``pier_every`` is set.

        @param f: feature mass
        @param rule: shop recipe from :func:`land_use.street_face_defaults`
        @returns: the recipe with ``base_rows``, ``glass_rows``, ``fascia_rows`` and ``glass_height`` set
        """
        own = sign_options.label_sign_options(self.spec, f.no)
        base = own.get('base_rows', 0)
        glass = own.get('glass_rows', rule['glass_height'])
        glass = max(glass, sign_options.SHOP_DOOR_ROWS - base)    # never under the door's own two rows
        look = {**rule, 'base_rows': base, 'glass_rows': glass, 'glass_height': base + glass,
                'fascia_rows': own.get('fascia_rows', SHOP_FASCIA_ROWS)}
        if own.get('pier_every'):    # brick piers between units (#583); absent keeps one continuous glass run
            look['pier_every'] = own['pier_every']
            look['pier_width'] = own.get('pier_width', 1)
        return self._low_eave_look(f, look)

    def _low_eave_look(self, f: Feature, look: dict) -> dict:
        """One fascia row for a shop that would otherwise be skipped for a low eave (#518).

        Only when no front column has room for the wanted fascia rows and at least one has room for a single
        row; a shop that is dressed with its wanted rows is left exactly as it was.

        @param f: feature mass
        @param look: the recipe with this building's own look laid over it
        @returns: ``look``, or a copy with ``fascia_rows`` 1 and ``low_eave`` set
        """
        wanted = look['fascia_rows']
        if wanted <= 1:
            return look
        fronts = self._fronts_for(f)
        if not fronts:
            return look
        if any(self._shop_band_fits(f, cell, look['glass_height'], fascia_rows=wanted) for cell in fronts):
            return look
        if any(self._shop_band_fits(f, cell, look['glass_height'], fascia_rows=1) for cell in fronts):
            return {**look, 'fascia_rows': 1, 'low_eave': True}
        return look

    def _fronts_for(self, f: Feature) -> dict:
        """Street-face columns for this feature, using the mapped address street when set.

        @param f: feature mass
        @returns: ``{(x, z): face}`` from :func:`facade_plan.front_columns`
        """
        tags = self.building_tags.get(f.no, {})
        return facade_plan_mod.front_columns(
            f.cells, self.streets, occupied=self.by_no_all_cells,
            street_name=tags.get('addr:street'), normal_context=self._frontage_context)

    def _shop_band_fits(
        self, f: Feature, cell: tuple[int, int], glass_height: int, floor: int | None = None,
        fascia_rows: int | None = None,
    ) -> bool:
        """True when a column has room for the opening and the fascia rows under the roof.

        On a carpet-finished deck (#455) the deck row is the band's top course, and one fascia
        row is enough.

        @param f: feature mass
        @param cell: ``(x, z)``
        @param glass_height: opening height in blocks from the shop recipe (base and glass rows)
        @param floor: band floor y; defaults to the column floor
        @param fascia_rows: the building's own fascia rows (#512); the class two rows when None
        @returns: whether the fascia band fits below the roof
        """
        floor = self._column_floor(f, cell) if floor is None else floor
        wanted = SHOP_FASCIA_ROWS if fascia_rows is None else fascia_rows
        rows = min(1, wanted) if cell in (getattr(f, 'carpet_cells', None) or {}) else wanted
        return floor + glass_height + rows <= self._band_top(f, cell)

    def _shop_front_fits(self, f: Feature, fronts: dict, rule: dict) -> bool:
        """True when at least one front column can take the shop fascia band.

        @param f: feature mass
        @param fronts: street-face columns
        @param rule: shop recipe
        @returns: whether the shell is tall enough to dress
        """
        return any(self._shop_band_fits(f, cell, rule['glass_height'], fascia_rows=rule.get('fascia_rows'))
                   for cell in fronts)

    def _suppress_window_grid(self, f: Feature) -> bool:
        """Whether the unevidenced storey grid should stay off this shell.

        Industrial and big-box rules replace that grid. A shop never does: its
        dressed band owns only the ground storey of the street face
        (:meth:`_shop_band_tops`), and upper storeys and the other faces keep
        their windows (#466).

        @param f: feature mass
        @returns: True when the grid must not run
        """
        rule = self._street_face_rule(f)
        return bool(rule) and rule['kind'] != 'shop'

    def _shop_dressing(self, f: Feature):
        """Street-face columns and recipe when a shopfront will be dressed on this shell.

        A shop is dressed when it has a mapped street front, the shell is tall
        enough for the fascia band, and no evidenced facade row glazes storey 1 of
        a street-facing face (that row wins). Facade rows on upper storeys or other
        faces add glazing around the shopfront (#466).

        @param f: feature mass
        @returns: ``(fronts, rule)`` or ``None``
        """
        rule = self._street_face_rule(f)
        if not rule or rule['kind'] != 'shop':
            return None
        fronts = self._fronts_for(f)
        if not fronts or not self._shop_front_fits(f, fronts, rule):
            return None
        facades = facade_plan_mod.glazing_by_face(self.spec.get('facade_plan'), f.no)
        street = set(fronts.values())
        if any(row.get('storey') == 1 for face in street for row in facades.get(face, [])):
            return None
        return fronts, rule

    def _shop_band_tops(self, f: Feature) -> dict:
        """Top row the dressed shopfront owns on each street-face column, for window planning.

        The band runs from the shop floor through the glass and both fascia rows,
        and never ends below the ground storey: windows stay off it, so the upper
        storeys and the other faces keep theirs.

        @param f: feature mass
        @returns: ``{(x, z): top y}``; empty when no shopfront is dressed
        """
        dressing = self._shop_dressing(f)
        if dressing is None:
            return {}
        fronts, rule = dressing
        glass_h = rule['glass_height']
        rows = rule.get('fascia_rows', SHOP_FASCIA_ROWS)
        ground_top = f.b + STOREY_H - 1
        return {
            cell: max(ground_top, self._shop_floor(f, cell, face, glass_h, rows) + glass_h + rows)
            for cell, face in fronts.items()
        }

    def _shop_column_ok(self, f: Feature, cell: tuple[int, int]) -> bool:
        """False when a squared-front cell belongs to another building or the room inside.

        @param f: feature mass
        @param cell: ``(x, z)``
        @returns: whether the shop front may build here
        """
        if cell in getattr(f, 'inner', ()):
            return False
        from roof_passage import passage_columns  # a passage mouth stays open (#581)
        if cell in passage_columns(self):
            return False
        if cell in f.cells:
            return True
        return cell not in self.by_no_all_cells

    def _placed_door(self, cell: tuple[int, int]):
        """Block id, floor y, face and hinge of a door leaf already written on ``cell``.

        @param cell: wall ``(x, z)``
        @returns: ``(block, floor_y, face, hinge)`` or ``None``
        """
        facing = {'north': 'N', 'south': 'S', 'east': 'E', 'west': 'W'}
        for (x, y, z), state in self.p.cells.items():
            if (x, z) != cell or '_door[' not in state or 'half=lower' not in state:
                continue
            block = state.split('[', 1)[0].removeprefix('minecraft:')
            face = next((letter for name, letter in facing.items() if f'facing={name}' in state), 'N')
            hinge = 'right' if 'hinge=right' in state else 'left'
            return block, y - 1, face, hinge
        return None

    def _release_door(self, cell: tuple[int, int], face: str, floor: int) -> None:
        """Take a door off its column so the shop front can place it again (moved or raised).

        Drops the keep marks on the leaf, its stoop and its inward clear, and turns
        the leaf back into wall. The stoop is often the run line, and a kept air
        block there would stop the fascia.

        @param cell: door ``(x, z)``
        @param face: door facing letter
        @param floor: floor y under the leaf
        """
        dx, dz = DIRS[face]
        for y in range(floor, floor + 4):
            for ox, oz in ((0, 0), (dx, dz), (-dx, -dz)):
                pos = (cell[0] + ox, y, cell[1] + oz)
                self.keep.discard(pos)
                if '_door[' in self.p.cells.get(pos, ''):
                    self.p.cells[pos] = self.wall

    def _shop_floor(self, f: Feature, cell: tuple[int, int], face: str, glass_height: int,
                    fascia_rows: int | None = None) -> int:
        """Floor under a shopfront column: the pavement outside when it is above the column floor.

        A shop's floor is the median lidar ground of its footprint, so on a site that falls
        away from the street the front stands one block under the pavement and the door
        opens below it (#436). The front band (glass, door, fascia) stands on the outside
        lidar ground instead, the same reference plan doors use (``_outside_door_floor``,
        #204), but never below the column floor and only while the band still fits under
        the roof. A refused outside reading keeps the column floor.

        @param f: feature mass
        @param cell: front line ``(x, z)``
        @param face: street-facing letter
        @param glass_height: opening height in blocks from the shop recipe
        @param fascia_rows: the building's own fascia rows (#512); the class two rows when None
        @returns: floor block y for the band and door on this column
        """
        floor = self._column_floor(f, cell)
        try:
            outside = self._outside_door_floor(f, cell, face, 0)
        except ValueError:
            return floor
        if outside > floor and self._shop_band_fits(f, cell, glass_height, outside, fascia_rows):
            return outside
        return floor

    def _shop_door_floors(self, f: Feature, runs: list, glass_height: int,
                          fascia_rows: int | None = None) -> tuple[dict, dict, list]:
        """Band and leaf floors of each plan door on the shop front (#669, #674, #680).

        Both columns of a double door share them. A door moved to a squared line takes the higher
        shop floor, lowered only until the band fits. A door already on the line keeps the floor
        :meth:`plan_doors` gave it, unless the shop floor is higher (pavement below the column
        floor), when the door rises to it. Its band columns rise to the door floor, so the fascia
        never cuts into a leaf, but never past the highest floor where the band fits: there the door
        is kept where it is and reported. Where no band fits over the door, it keeps that floor with
        no raised step, and is reported. A column not listed keeps its own shop floor.

        @param f: feature mass
        @param runs: dressed runs
        @param glass_height: opening height in blocks from the shop recipe
        @param fascia_rows: the building's own fascia rows (#512); the class two rows when None
        @returns: ``({line_cell: band_floor}, {line_cell: leaf_floor}, [(line_cell, face, leaf_floor)])``;
            the list holds the leaves of moved or raised doors that need a step out
        """
        band_of, leaf_of, steps = {}, {}, []
        for doors in (getattr(f, 'entrance_placements', None) or {}).values():
            hits = [(door, self._shop_line_for_door(runs, door)) for door in sorted(doors)]
            if not all(hit for _door, hit in hits):
                continue
            lines = [hit for _door, hit in hits]
            own = [self._shop_floor(f, cell, face, glass_height, fascia_rows) for cell, face in lines]
            pavement = [self._shop_pavement(f, cell, face) for cell, face in lines]
            placed = [self._placed_door(door) for door, (cell, _face) in hits if door == cell]
            anchor = max((leaf[1] for leaf in placed if leaf), default=None)

            def fits(floor):
                return all(self._shop_band_fits(f, cell, glass_height, floor, fascia_rows)
                           for cell, _face in lines)

            floor = max(own) if anchor is None else max(anchor, *own)
            while floor > min(own) and not fits(floor):
                floor -= 1
            banded = fits(floor)
            if anchor is None:
                leaf = floor
            else:
                leaf = max(anchor, floor) if banded else anchor
            if anchor is None or banded:
                band_of.update((cell, floor) for cell, _face in lines)
            leaf_of.update((cell, leaf) for cell, _face in lines)
            where = ', '.join(str(cell) for cell, _face in lines)
            if anchor is not None and not banded:
                print(f'{f.no} shop door {where}: no fascia band fits over the door; door kept at floor y={leaf}')
            elif leaf > floor:
                print(f'{f.no} shop door {where}: the fascia band cannot rise to the door floor y={leaf}; door kept')
            elif leaf < max(pavement):
                print(f'{f.no} shop door {where}: door floor y={leaf} is below the pavement y={max(pavement)}')
            raised = anchor is not None and leaf > min(leaf_row[1] for leaf_row in placed if leaf_row)
            if raised or len(placed) < len(hits):
                # the column floor can hide a slope that both floors were raised over (#678)
                if min(own) < max(own) or min(pavement) < max(pavement) or min(pavement) < leaf:
                    steps.extend((cell, face, leaf) for cell, face in lines)
        return band_of, leaf_of, steps

    def _shop_pavement(self, f: Feature, cell: tuple[int, int], face: str) -> int:
        """Ground outside a shop door column; the column floor when the reading is refused.

        @param f: feature mass
        @param cell: door column on the shop line
        @param face: street-facing letter
        @returns: pavement block y
        """
        try:
            return self._outside_door_floor(f, cell, face, 0)
        except ValueError:
            return self._column_floor(f, cell)

    def _step_to_shop_door(self, f: Feature, cell: tuple[int, int], face: str, floor: int) -> None:
        """Ground one lane of a moved or raised shop door (#674, #680).

        Stone closes any gap under a raised stoop, the door gets a block to stand on (clearing the
        old, lower position can leave air there), then the approach steps out to the door floor, as
        :meth:`plan_doors` does for a split pair.

        @param f: feature mass
        @param cell: door column on the shop line
        @param face: street-facing letter
        @param floor: the door's floor y
        """
        ground = self._shop_pavement(f, cell, face)
        dx, dz = DIRS[face]
        st = (cell[0] + dx, cell[1] + dz)
        for y in range(ground + 1, floor):
            self.kset(st[0], y, st[1], 'stone')
        for y in range(min(ground + 1, floor), floor + 1):
            if not self._is_solid(cell[0], y, cell[1]):
                self.keep.add((cell[0], y, cell[1]))
                self.set(cell[0], y, cell[1], self.wall)
        self.step_out(st, face, floor)

    def _shop_line_for_door(self, runs: list, door: tuple[int, int]):
        """Line cell in front of a door that sits on a squared run.

        @param runs: dressed runs with ``sources`` and ``line``
        @param door: registered door ``(x, z)``
        @returns: ``(line_cell, face)`` or ``None`` when the door is not on this front
        """
        for run in runs:
            owned = set(run['sources']) | set(run['line']) | set(run['fill'])
            if door not in owned:
                continue
            horizontal = run['face'] in 'NS'
            along = door[0] if horizontal else door[1]
            for cell in run['line']:
                if (cell[0] if horizontal else cell[1]) == along:
                    return cell, run['face']
        return None

    def _hinge_shop_pairs(self, f: Feature, runs: list) -> None:
        """Hinge each double door on the shop front on its outer edges (#678).

        Moving a leaf onto the line and framing it both turn its ``facing``, so the letter is
        picked from the facing the lower half ends with. Single doors are left alone.

        @param f: feature mass
        @param runs: dressed runs
        """
        low_of = {}
        for doors in (getattr(f, 'entrance_placements', None) or {}).values():
            if len(doors) == 2:
                for door, low in zip(sorted(doors), (True, False)):
                    hit = self._shop_line_for_door(runs, door)
                    low_of[hit[0] if hit else door] = low
        leaves = [(pos, state) for pos, state in self.p.cells.items()
                  if (pos[0], pos[2]) in low_of and '_door[' in state]
        for (x, y, z), state in leaves:
            if 'half=lower' not in state:
                continue
            hinge = pair_hinge(re.search(r'facing=(\w+)', state)[1], low_of[x, z])
            for pos in ((x, y, z), (x, y + 1, z)):
                self.p.cells[pos] = re.sub(r'hinge=\w+', f'hinge={hinge}', self.p.cells[pos])

    def _stair_risers(self, f: Feature, runs: list, rows: dict, jambs: set) -> dict:
        """Wall blocks between two treads of a stepped shopfront, with the band rows of their treads.

        A steep row keeps one run per wall step (:func:`fit_straight_runs`), so the shell is a
        staircase of treads joined by risers. A riser left as brick sits behind the glass and
        beside the door like a frame (#471); it takes the same glass and fascia as the treads
        it joins. A squared run has no risers, and a run's end riser (one tread only) stays wall.

        @param f: feature mass
        @param runs: dressed runs
        @param rows: ``{(x, z): (floor, fascia_y, fascia_top)}`` of the dressed line cells
        @param jambs: cells beside a shop door; the door builder would otherwise add a brick jamb there
        @returns: ``{(x, z): (floor, fascia_y, fascia_top)}`` for each riser
        """
        treads = {
            cell for run in runs if not run['fill'] and len(run['line']) == 1
            for cell in run['line'] if cell in rows
        }
        out = {}
        candidates = {
            (tread[0] + dx, tread[1] + dz) for tread in treads for dx, dz in N4
        } - treads - set(rows) - self._door_keepout(f)
        for cell in sorted(candidates):
            joined = sorted((cell[0] + dx, cell[1] + dz) for dx, dz in N4 if (cell[0] + dx, cell[1] + dz) in treads)
            floor = rows[joined[0]][0] + 1 if joined else 0
            if len(joined) >= 2 and self._shop_column_ok(f, cell) and (
                    cell in jambs or self._is_solid(cell[0], floor, cell[1])):
                out[cell] = rows[joined[0]]
        return out

    @staticmethod
    def _shop_pier_cells(rows: dict, face_of: dict, every: int, width: int, keep_glass: set) -> set:
        """Glass columns of a shop front that become wall piers between units (#583).

        Columns are counted along each face over unbroken stretches of dressed columns, a stair-stepped
        front included, so the spacing follows the street and not the wall steps. A stretch starts with
        ``every`` glass columns, then ``width`` pier columns, and repeats. The stretch ends are glass
        and a pier is never the last block of a stretch. A pier that would land on a door column or the
        glass or frame beside a door is dropped whole, so the door stays a unit divider of its own.

        @param rows: dressed front columns ``{(x, z): row}``
        @param face_of: face of every dressed column
        @param every: glass columns between piers
        @param width: pier columns in a row of piers
        @param keep_glass: columns that must stay glass or door (door columns and the cells beside them)
        @returns: set of ``(x, z)`` pier columns
        """
        piers = set()
        for face in sorted(set(face_of.values())):
            along = 0 if face in 'NS' else 1
            by_along = {}
            for cell in sorted(rows):
                if face_of.get(cell) == face:
                    by_along.setdefault(cell[along], cell)
            stretch = []
            for key in sorted(by_along) + [None]:
                if stretch and (key is None or key != stretch[-1][along] + 1):
                    start = every
                    while start + width < len(stretch):    # at least one glass column after the pier
                        pier = stretch[start:start + width]
                        if not any(cell in keep_glass for cell in pier):
                            piers.update(pier)
                        start += every + width
                    stretch = []
                if key is not None:
                    stretch.append(by_along[key])
        return piers

    def _dress_shop_front(self, f: Feature, fronts: dict, rule: dict, name: str) -> None:
        """Glass, a pavement-level door and a fascia band (#470: no awning, no wall sign).

        The street-face storey 1 is glass and the door only, with the glass in place of the wall
        (#471): no brick jamb beside the door, no wall behind the glass, and the fascia runs
        unbroken over the door. A near-axis row is squared onto straight runs first
        (:func:`fit_straight_runs`); glass, door and fascia sit on that line, the stair-step
        between a recessed column and the line is filled solid above the glass, and the fill and
        recessed wall behind the glass are opened. A steeper row keeps each wall step: the same
        pieces sit on the step, and the risers between steps are glass too (:meth:`_stair_risers`).
        Side, alley and party walls are not in ``fronts`` and stay shell, so a building corner
        still shows wall behind its end column. The band and the door stand on the pavement or
        the column floor, whichever is higher (:meth:`_shop_floor`); plan doors, and the two columns of
        a double door, are reconciled with it in :meth:`_shop_door_floors`. The door block is
        ``signs[label].door`` or the class shop door. The rows are the class recipe (two glass, two fascia)
        unless the building's own read set ``base_rows`` (wall under the glass, not in the door column),
        ``glass_rows`` or ``fascia_rows`` (#512; see :meth:`_own_shop_look`). ``pier_every`` breaks the glass run with
        wall piers between units (#583; :meth:`_shop_pier_cells`); absent, the glass runs unbroken.

        @param f: feature mass
        @param fronts: ``{(x, z): 'N'|'S'|'E'|'W'}`` from :func:`facade_plan.front_columns`
        @param rule: shop recipe from :func:`land_use.street_face_defaults`
        @param name: mapped name (kept for the fascia colour hash; no sign is placed)
        """
        runs = []
        for run in fit_straight_runs(fronts):
            line = [cell for cell in run['line'] if self._shop_column_ok(f, cell)]
            if not line:
                continue
            runs.append({
                'face': run['face'],
                'line': line,
                'fill': {cell for cell in run['fill'] if self._shop_column_ok(f, cell)},
                'sources': set(run['sources']),
            })
        if not runs:
            return
        face_of = {cell: run['face'] for run in runs for cell in run['line']}
        line_cells = set(face_of)
        sign = sign_options.resolve_label_sign(
            self.spec, f.no, hash_key=name or f.no, hash_colour=fascia_colour,
        )
        door_block = sign['door'] or rule['door']
        fascia_rows = rule.get('fascia_rows', SHOP_FASCIA_ROWS)
        base_rows = rule.get('base_rows', 0)
        band_floor, leaf_floor, step_leaves = self._shop_door_floors(f, runs, rule['glass_height'], fascia_rows)
        door_line = []
        replaced = []
        for door in list(getattr(f, 'door_cells', ()) or ()):
            hit = self._shop_line_for_door(runs, door)
            if hit is None:
                continue
            line_cell, face = hit
            door_line.append(line_cell)
            placed = self._placed_door(door)
            floor = leaf_floor.get(line_cell)
            if line_cell == door and (floor is None or not placed or placed[1] >= floor):
                continue
            if floor is None:
                floor = self._shop_floor(f, line_cell, face, rule['glass_height'], fascia_rows)
            block = placed[0] if placed else door_block
            old_floor = placed[1] if placed else self._column_floor(f, door)
            old_face = placed[2] if placed else fronts.get(door, face)
            hinge = placed[3] if placed else 'left'
            replaced.append((door, old_face, old_floor, line_cell, face, block, hinge, floor))
        # every old leaf comes off first, so one leaf of a pair is not left in the other's way
        for door, old_face, old_floor, *_new in replaced:
            self._release_door(door, old_face, old_floor)
            f.door_cells.discard(door)
        for door, _old_face, _old_floor, line_cell, face, block, hinge, floor in replaced:
            if getattr(f, 'door', None) == door:
                f.door = line_cell
            self._set_door_leaf(line_cell, face, block, hinge, floor, inward=True)
            f.door_cells.add(line_cell)
        for cell, face, floor in step_leaves:
            self._step_to_shop_door(f, cell, face, floor)
        place_centre = not door_line
        door_cell = _shop_door_cell(runs) if place_centre else None
        if door_cell is not None:
            door_line.append(door_cell)
        colour = sign['fascia_colour']
        fascia = f'{colour}_concrete'
        glass_h = rule['glass_height']
        rows = {}
        for cell in line_cells:
            if not self._shop_band_fits(f, cell, glass_h, fascia_rows=fascia_rows):
                continue
            floor = band_floor.get(cell)
            if floor is None:
                floor = self._shop_floor(f, cell, face_of[cell], glass_h, fascia_rows)
            top_y = floor + glass_h + 1
            rows[cell] = (floor, top_y, min(top_y + fascia_rows - 1, self._band_top(f, cell)))
        if door_cell not in rows:
            door_cell = None
        jambs = set()
        for cell in door_line:
            lateral = (1, 0) if face_of[cell] in 'NS' else (0, 1)
            jambs.update((cell[0] + lateral[0] * side, cell[1] + lateral[1] * side) for side in (1, -1))
        risers = self._stair_risers(f, runs, rows, jambs)
        doors = self._door_keepout(f)
        piers = set()
        if rule.get('pier_every'):
            piers = self._shop_pier_cells(
                rows, face_of, rule['pier_every'], rule.get('pier_width', 1),
                set(door_line) | jambs | doors,
            )
        protected = set(self.keep)
        for (x, y, z), state in self.p.cells.items():
            if '_door[' in state:
                protected.update((x + dx, y, z + dz) for dx, dz in ((0, 0), *N4))
        # A jamb on the line is glass like the rest of the front, not a brick frame (#471); a jamb
        # off the line (a corner) stays the solid the door builder put there.
        door_floor = {}
        for cell in door_line:
            if cell not in rows:
                continue
            placed = self._placed_door(cell)
            door_floor[cell] = placed[1] if placed else rows[cell][0]
            top = rows[cell][0] + glass_h
            if door_floor[cell] > rows[cell][0]:
                top = max(top, door_floor[cell] + 2)     # a kept door reaches into the fascia (#680)
            lateral = (1, 0) if face_of[cell] in 'NS' else (0, 1)
            for side in (1, -1):
                for y in range(rows[cell][0] + 1, top + 1):
                    pos = (cell[0] + lateral[0] * side, y, cell[1] + lateral[1] * side)
                    protected.discard(pos)
                    self.keep.discard(pos)

        def write(cell, y, state):
            pos = (cell[0], y, cell[1])
            if y <= self._band_top(f, cell) and pos not in protected and cell not in doors:
                self.set(*pos, state)

        for run in runs:
            sample = next((cell for cell in run['line'] if cell in rows), None)
            if sample is None:
                continue
            floor, _glass_top, fascia_top = rows[sample]
            for cell in run['fill']:
                if cell in line_cells:
                    write(cell, floor, self.wall)
                    continue
                for y in range(floor, fascia_top + 1):
                    write(cell, y, self.wall)
        for cell, (floor, fascia_y, _fascia_top) in {**risers, **rows}.items():
            if cell != door_cell:
                # an inside-corner block is empty (#514): the forward pane is the frame, not more glass
                state = 'air' if cell in risers and cell not in rows else 'glass'
                if cell in piers:
                    state = self.wall    # a brick pier between two units (#583), full glass height
                for y in range(floor + 1, fascia_y):
                    # a wall base (#512) under the glass, never in the door's own column
                    base = (y <= floor + base_rows and state == 'glass' and cell not in door_line)
                    write(cell, y, self.wall if base else state)
        for run in runs:
            # Glass replaces the wall (#471): nothing stands directly behind it. A line cell that
            # was filled out to the run opens the fill and the recessed wall behind it; an
            # inner cell that is wall only because it touches a notch diagonally goes too.
            dx, dz = DIRS[run['face']]
            for cell in run['line']:
                if cell not in rows:
                    continue
                behind = (cell[0] - dx, cell[1] - dz)
                if cell in run['fill']:
                    chain = []
                    while behind in run['fill'] or behind in run['sources']:
                        # a side or party wall is not behind the glass: never open a cell that
                        # touches the outside, or the room leaks at a run end
                        if not all((behind[0] + ox, behind[1] + oz) in f.cells
                                   or (behind[0] + ox, behind[1] + oz) in rows for ox, oz in N4):
                            break
                        chain.append(behind)
                        behind = (behind[0] - dx, behind[1] - dz)
                elif (behind in f.cells and behind not in rows and behind not in risers
                      and all((behind[0] + ox, behind[1] + oz) in f.cells for ox, oz in N4)):
                    chain = [behind]
                else:
                    continue
                for opened in chain:
                    for y in range(rows[cell][0] + 1, rows[cell][1]):
                        write(opened, y, 'air')
        if place_centre and door_cell is not None:
            floor = rows[door_cell][0]
            self._set_door_leaf(door_cell, face_of[door_cell], door_block, 'left', floor, inward=True)
            f.door_cells.add(door_cell)
            if getattr(f, 'door', None) is None:
                f.door = door_cell
            for cell, (rfloor, rfascia_y, _top) in risers.items():
                if cell in rows:
                    continue
                # the door builder's brick jambs went in where the corner blocks are empty (#514): clear them
                for y in range(rfloor + 1, rfascia_y):
                    self.keep.discard((cell[0], y, cell[1]))
                    if '_door[' not in self.p.cells.get((cell[0], y, cell[1]), ''):
                        self.set(cell[0], y, cell[1], 'air')
        for cell, (floor, fascia_y, fascia_top) in {**risers, **rows}.items():
            if not fascia_rows:
                # Projected panes and inside corners have no shell above them. A wall lintel
                # closes the opening even when no sign board is evidenced (#567, I-086).
                write(cell, fascia_y, self.wall)
            for y in range(fascia_y, fascia_top + 1):
                write(cell, y, fascia)
            if cell in door_line:
                # the door's lintel is fascia too, so the band is unbroken over the door (#471)
                for y in range(fascia_y, fascia_top + 1):
                    if '_door[' not in self.p.cells.get((cell[0], y, cell[1]), ''):    # a kept door (#680)
                        self.set(cell[0], y, cell[1], fascia)
        unframed = set()    # a double door with one column left undressed keeps both leaves as written (#680)
        for doors in (getattr(f, 'entrance_placements', None) or {}).values():
            cells = {hit[0] for hit in (self._shop_line_for_door(runs, door) for door in doors) if hit}
            if not cells <= set(rows):
                unframed |= cells
        for cell in door_line:
            if cell in rows and cell not in unframed:
                self._frame_shop_door(f, cell, face_of[cell], rows[cell], fascia, door_block, base_rows,
                                      door_floor.get(cell))
        self._hinge_shop_pairs(f, runs)
        finish_cells = set(rows) | set(risers) | {cell for run in runs for cell in run['fill']}
        for cell in door_line:
            lx, lz = (1, 0) if face_of[cell] in 'NS' else (0, 1)
            finish_cells.update((cell[0] + lx * side, cell[1] + lz * side) for side in (-1, 1))
        if fascia_rows:
            self._finish_shop_fascia(f, finish_cells, fascia)

    def _finish_shop_fascia(self, f: Feature, cells: set, fascia: str) -> None:
        """Continue a roof carpet onto exposed fascia tops outside its footprint (#515).

        Squared runs, risers and door frames can add fascia columns beyond the roof's
        carpet map. Copy the adjacent finish without changing the band's row count.
        A higher roof or an occupied top is left alone.

        @param f: feature mass
        @param cells: columns dressed by this shopfront, including door framing
        @param fascia: fascia concrete block
        """
        carpets = dict(getattr(f, 'carpet_cells', None) or {})
        if not carpets:
            return
        tops = {}
        for (x, y, z), state in self.p.cells.items():
            cell = (x, z)
            if cell in cells and cell not in f.cells and state == bid(fascia):
                tops[cell] = max(y, tops.get(cell, y))
        for (x, z), top in sorted(tops.items()):
            above = (x, top + 1, z)
            held = self.p.cells.get(above)
            if held is None:
                held = self.live.block(*above)
            if held not in _AIRS:
                continue
            for dx, dz in N8:
                source = (x + dx, z + dz)
                deck = carpets.get(source)
                if deck is None or abs(deck - top) > 1:
                    continue
                carpet = self.p.cells.get((source[0], deck + 1, source[1]), '')
                if carpet.endswith('_carpet'):
                    self.set(*above, carpet)
                    f.carpet_cells[(x, z)] = top
                    break

    def _is_framing(self, cell: tuple[int, int], y: int) -> bool:
        """True when the plan holds a non-air block at ``cell`` and ``y`` (a framing block beside a door)."""
        state = self.p.cells.get((cell[0], y, cell[1]))
        return bool(state) and state.replace('minecraft:', '') not in AIR_IDS

    def _door_framed(self, cell: tuple[int, int], face: str, layers: tuple, inward: bool) -> list:
        """Sides (+1 or -1 along the front) of a shop door that have no frame at some door layer.

        A side is framed at a layer when the block directly beside the door, or the diagonal block on the
        panel's side (street side for a street-edge panel, inner side otherwise), is non-air.

        @param cell: door column
        @param face: street-facing letter
        @param layers: the door's two block layers
        @param inward: True for a street-edge panel, False for an inner-edge panel
        @returns: the sides lacking a frame, empty when the door is framed on both
        """
        dx, dz = DIRS[face]
        lx, lz = (1, 0) if face in 'NS' else (0, 1)
        gap = []
        for side in (1, -1):
            beside = (cell[0] + lx * side, cell[1] + lz * side)
            diagonal = (beside[0] + dx, beside[1] + dz) if inward else (beside[0] - dx, beside[1] - dz)
            if not all(self._is_framing(beside, y) or self._is_framing(diagonal, y) for y in layers):
                gap.append(side)
        return gap

    def _glaze_beside(self, beside: tuple[int, int], layers: tuple, floor: int, fascia_y: int, fascia_top: int,
                      fascia: str, base_rows: int = 0) -> None:
        """Glass in line beside a door, a floor block under it and the fascia over it.

        The glass runs from the door's first layer up to the fascia, so an opening taller than the door (a
        building's own tall glass, #512) has no gap above the door height; the building's wall base rows
        under the glass are wall, as along the rest of its front. A cell that already holds a door leaf
        (the other leaf of a double door) is left alone.
        """
        if any('_door[' in self.p.cells.get((beside[0], y, beside[1]), '') for y in layers):
            return
        for y in range(layers[0], fascia_y):
            self.set(beside[0], y, beside[1], self.wall if y <= floor + base_rows else 'glass')
        if not self._is_framing(beside, floor):
            self.set(beside[0], floor, beside[1], 'smooth_stone')
        for y in range(fascia_y, fascia_top + 1):
            self.set(beside[0], y, beside[1], fascia)

    def _frame_shop_door(self, f: Feature, cell: tuple[int, int], face: str, row: tuple, fascia: str,
                         door_block: str, base_rows: int = 0, door_floor: int | None = None) -> None:
        """Put the door panel on the edge that frames it, and glaze a missing frame (#514).

        The owner's rule: a door needs a frame block on each side at both layers, beside it or on the
        diagonal at the panel side. The street edge is tried first (flush with the glass), then the inner
        edge. When neither frames both sides (a mixed step), the panel stays on the street edge and glass
        goes in line beside the door on each side that lacks one. The vertical conditions are checked and
        reported: a solid block under the door, a solid block or bottom slab over it, air in front and behind.

        @param f: feature mass
        @param cell: door column
        @param face: street-facing letter (the shop door was written facing in, panel on the street edge)
        @param row: ``(floor, fascia_y, fascia_top)`` of the door column
        @param fascia: fascia block
        @param door_block: door block id
        @param base_rows: wall base rows under the glass (#512), 0 for the class front
        @param door_floor: floor under the leaf when it stands above the band floor (#680); the row's when None
        """
        floor, fascia_y, fascia_top = row
        door_floor = floor if door_floor is None else door_floor
        layers = (door_floor + 1, door_floor + 2)
        lx, lz = (1, 0) if face in 'NS' else (0, 1)
        for side in (1, -1):
            # a brick jamb the door builder added beside the door outside the walls is a frame of glass here
            beside = (cell[0] + lx * side, cell[1] + lz * side)
            jamb = str(self.wall).replace('minecraft:', '')
            if beside not in f.cells and self._shop_column_ok(f, beside) and any(
                    self.p.cells.get((beside[0], y, beside[1]), '').replace('minecraft:', '').split('[')[0] == jamb
                    for y in layers):
                self._glaze_beside(beside, layers, floor, fascia_y, fascia_top, fascia, base_rows)
        street_gap = self._door_framed(cell, face, layers, True)
        inner_framed = not self._door_framed(cell, face, layers, False)
        street_edge = not (street_gap and inner_framed)      # the inner edge only when it alone frames both sides
        # facing in puts the panel on the street edge, facing out on the inner edge
        facing = FACE[OPP[face]] if street_edge else FACE[face]
        for y in layers:
            pos = (cell[0], y, cell[1])
            if '_door[' in self.p.cells.get(pos, ''):
                self.p.cells[pos] = re.sub(r'facing=\w+', f'facing={facing}', self.p.cells[pos])
        if street_gap and street_edge:     # neither edge frames both sides: glass beside the door
            for side in street_gap:
                beside = (cell[0] + lx * side, cell[1] + lz * side)
                if not self._shop_column_ok(f, beside):
                    print(f'{f.no} shop door {cell}: no frame on one side and no room to add glass')
                    continue
                self._glaze_beside(beside, layers, floor, fascia_y, fascia_top, fascia, base_rows)
        dx, dz = DIRS[face]
        for y in layers:
            for ahead in ((cell[0] + dx, cell[1] + dz), (cell[0] - dx, cell[1] - dz)):
                if self._is_framing(ahead, y):
                    print(f'{f.no} shop door {cell}: not air in front or behind it at y={y}')
                    break
        if not self._is_framing(cell, door_floor) and self.p.cells.get((cell[0], door_floor, cell[1])) is not None:
            print(f'{f.no} shop door {cell}: no solid block under the door')
        above = self.p.cells.get((cell[0], door_floor + 3, cell[1]), '')
        if not self._is_framing(cell, door_floor + 3) and 'slab' not in above:
            print(f'{f.no} shop door {cell}: no solid block or bottom slab over the door')

    def street_face(self, f: Feature) -> None:
        """Dress an inferred industrial, big-box or shop street face.

        Evidenced facade rows win. Uses mapped names, street lines and the class table
        only. Shop fronts get fascia only (#470). Full blocks support diagonal frontages; writes
        stay below each column's roof. Loading marks replace yard surfaces, never buildings
        or an unevidenced lawn.
        """
        rule = self._street_face_rule(f)
        if not rule:
            return
        has_faces = bool((self.spec.get('facade_plan') or {}).get(f.no, {}).get('faces'))
        if has_faces and rule['kind'] != 'shop':
            return
        tags = self.building_tags.get(f.no, {})
        fronts = self._fronts_for(f)
        if not fronts:
            if not has_faces:
                print(f'{f.no} street face {rule["kind"]}: no mapped street front')
            return
        name = tags.get('name') or tags.get('brand') or tags.get('addr:unit') or ''
        if rule['kind'] == 'shop':
            if self._shop_dressing(f) is None:
                if not has_faces:
                    print(f'{f.no} street face shop: shell too low for a fascia band; left the window grid')
                return
            self._dress_shop_front(f, fronts, rule, name)
            band = 'fascia only' if rule.get('fascia_rows', SHOP_FASCIA_ROWS) else 'fascia omitted (zero rows)'
            print(
                f'{f.no} street face shop: {len(fronts)} columns; '
                f'kind={rule.get("shop_kind")}; {band} (no awning, no wall sign); name={name}'
            )
            return
        sign = sign_options.resolve_label_sign(
            self.spec, f.no, hash_key=name or f.no, hash_colour=fascia_colour,
        )
        colour = sign['fascia_colour']
        fascia = f'{colour}_concrete'
        doors = self._door_keepout(f)
        protected = set(self.keep)
        for (x, y, z), state in self.p.cells.items():
            if '_door[' in state:
                protected.update((x + dx, y, z + dz) for dx, dz in ((0, 0), *N4))

        def write(c, y, state):
            pos = (c[0], y, c[1])
            if y <= self._band_top(f, c) and pos not in protected and c not in doors:
                self.set(*pos, state)

        fascia_h = (rule['shutter_height'] + 1 if rule['kind'] == 'industrial' else
                    rule['glazed_storeys'] * STOREY_H)
        fascia_y = {}
        for c in fronts:
            floor = self._column_floor(f, c)
            fascia_y[c] = min(floor + fascia_h, self._band_top(f, c))
            if rule['kind'] == 'big_box':
                for y in range(floor + 1, fascia_y[c]):
                    write(c, y, 'light_blue_stained_glass')
            write(c, fascia_y[c], fascia)
        if rule['kind'] == 'industrial':
            # The longest connected frontage gives each mapped unit one central shutter.
            remaining = set(fronts) - doors
            runs = []
            while remaining:
                run = {remaining.pop()}
                todo = list(run)
                while todo:
                    x, z = todo.pop()
                    for dx, dz in N8:
                        c = (x + dx, z + dz)
                        if c in remaining:
                            remaining.remove(c)
                            run.add(c)
                            todo.append(c)
                runs.append(run)
            if runs:
                run = sorted(max(runs, key=lambda r: (len(r), sorted(r))))
                if max(z for x, z in run) - min(z for x, z in run) > max(x for x, z in run) - min(x for x, z in run):
                    run.sort(key=lambda c: (c[1], c[0]))
                width = min(rule['shutter_width'], max(0, len(run) - 2))
                start = (len(run) - width) // 2
                opening = run[start:start + width]
                for c in opening:
                    for y in range(self._column_floor(f, c) + 1, fascia_y[c]):
                        write(c, y, 'gray_concrete')
                if opening:
                    self._loading_bay(f, opening, fronts, rule['bay_depth'])
        elif name:
            # A wall sign is attached to a real fascia cell, including on stepped frontages.
            cx = statistics.mean(x for x, z in fronts)
            cz = statistics.mean(z for x, z in fronts)
            for c in sorted(fronts, key=lambda c: (abs(c[0] - cx) + abs(c[1] - cz), c)):
                y = fascia_y[c]
                dx, dz = DIRS[fronts[c]]
                pos = (c[0] + dx, y, c[1] + dz)
                outside = self.p.cells.get(pos)
                if outside is None:
                    outside = self.live.block(*pos)
                if (self.p.cells.get((c[0], y, c[1])) == bid(fascia) and
                        outside in _OUTSIDE_AIRS):
                    self.set(
                        *pos,
                        f"{sign['wall_sign']}[facing={FACE[fronts[c]]}]",
                    )
                    self.p.sign(
                        pos, textwrap.wrap(name, width=15)[:4],
                        colour=sign['text_colour'], glow=True,
                    )
                    break
        print(f'{f.no} street face {rule["kind"]}: {len(fronts)} columns; name={name}')

    def _loading_bay(self, f: Feature, opening: list, fronts: dict, depth: int) -> None:
        """Paint a bay on continuous forecourt, stopping before roads and obstacles."""
        from ground_sources import ROAD_CLASSES, road_width
        paving = {'gray_concrete', 'black_concrete', 'light_gray_concrete', 'stone',
                  'smooth_stone', 'andesite', 'gravel', 'gray_terracotta'}
        rays = []
        for c in opening:
            dx, dz = DIRS[fronts[c]]
            rays.append([(c[0] + dx * step, c[1] + dz * step) for step in range(1, depth + 1)])
        if not rays:
            return
        cells = {c for ray in rays for c in ray}
        x0, x1 = min(x for x, z in cells), max(x for x, z in cells)
        z0, z1 = min(z for x, z in cells), max(z for x, z in cells)
        roads = []
        for highway, points, tags in self.streets:
            if highway.removesuffix('_link') not in ROAD_CLASSES and highway not in (
                    'service', 'living_street', 'track', 'road'):
                continue
            half = road_width(dict(tags, highway=highway)) / 2
            for a, b in zip(points, points[1:]):
                if (max(a[0], b[0]) + half >= x0 + 0.5 and min(a[0], b[0]) - half <= x1 + 0.5 and
                        max(a[1], b[1]) + half >= z0 + 0.5 and min(a[1], b[1]) - half <= z1 + 0.5):
                    roads.append((a, b, half))
        surfaces = []
        for c, ray in zip(opening, rays):
            available = []
            for x, z in ray:
                if ((x, z) in self.by_no_all_cells or any(
                        segment_distance((x + 0.5, z + 0.5), a, b)[0] <= half
                        for a, b, half in roads)):
                    break
                # Ground is beneath the opening; use local surface height on slopes.
                floor = self._column_floor(f, c)
                surface = None
                for y in range(floor + 1, floor - 5, -1):
                    state = self.p.cells.get((x, y, z))
                    if state is None:
                        state = self.live.block(x, y, z)
                    state = state or 'minecraft:air'
                    if state not in _AIRS:
                        if (bid(state)[10:] in paving and
                                not any(self._is_solid(x, y + dy, z) for dy in (1, 2))):
                            surface = (x, y, z)
                        break
                if surface is None:
                    break
                available.append(surface)
            surfaces.append(available)
        # One short ray limits the whole bay, including its far edge and unpainted interior.
        available_depth = min(map(len, surfaces))
        for i, ray in enumerate(surfaces):
            for step, pos in enumerate(ray[:available_depth], 1):
                if i in (0, len(opening) - 1) or step == available_depth:
                    self.set(*pos, 'yellow_concrete')
                    self.keep.add(pos)

    def glazed_share_report(self) -> list[str]:
        """Glazed share of each storey on every exposed face (dry-run photo compare).

        Lists every face with wall cells exposed that way, including faces
        with no facade table rows. Those are marked ``no evidence read``
        (report only — not a gate).

        @returns: human-readable lines
            ``<label> face <F> storey <n>: glazed a/b (p%)``
            or the same with `` — no evidence read`` when that face has no
            facade rows in the spec
        """
        lines = []
        for f in self.features:
            if getattr(f, 'volume_of', None):
                continue  # volumes outside the map way are plain masses with no glazing
            facades = facade_plan_mod.glazing_by_face(self.spec.get('facade_plan'), f.no) or {}
            for face in sorted('NSEW'):
                run = self.face_run(f, face)
                if not run:
                    continue
                has_rows = bool(facades.get(face))
                for s in range(f.storeys):
                    base = f.b + s * STOREY_H
                    total = glazed = 0
                    for c in run:
                        for dy in range(STOREY_H):
                            st = self.p.cells.get((c[0], base + dy, c[1]), '')
                            name = st.split('[')[0]
                            if name.endswith('_door') or name == 'air':
                                continue
                            total += 1
                            if 'glass' in name:
                                glazed += 1
                    if total == 0:
                        continue
                    pct = 100 * glazed // total
                    rule = self._street_face_rule(f)
                    suffix = (f' — {rule["kind"]} class default' if rule and not facades else
                              ' — no evidence read' if not has_rows else '')
                    lines.append(
                        f'{f.no} face {face} storey {s + 1}: '
                        f'glazed {glazed}/{total} ({pct}%){suffix}')
        return lines
