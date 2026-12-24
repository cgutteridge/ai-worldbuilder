"""Choose bounded window openings against a finished shell, before writing any glass."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from cellmath import DIRS
from site_kit import AIR_IDS
from surface_probe import PLANTS


STAIR_TREAD_MAX = 2
"""Longest wall run that counts as one tread of a stair-stepped face: the pier rhythm of
:meth:`FacadePlanning.facade_roles` leaves no window on a run this short."""


@dataclass(frozen=True)
class Window:
    """One intended glazed voxel; corner permission must come from explicit evidence."""
    pos: tuple[int, int, int]
    face: str
    stepped: bool = False
    corner_evidence: bool = False


_NON_STRUCTURAL_EXTRAS = {'water', 'lava', 'iron_bars', 'snow', 'grass', 'short_grass', 'tall_grass', 'vine'}
_NON_STRUCTURAL = set(AIR_IDS) | _NON_STRUCTURAL_EXTRAS


def structural(state):
    """Whether a block can terminate an opening; doors and glazing are never jambs."""
    name = (state or 'air').split('[')[0].split(':')[-1]
    return name not in _NON_STRUCTURAL and name not in PLANTS and not any(
        token in name for token in ('glass', 'door', 'fence', 'leaves', 'torch', 'flower',
                                   'button', 'carpet', 'rail', 'sign', 'chain', 'sapling', 'ladder',
                                   'lantern', 'pressure_plate', 'candle', 'banner'))


def is_tread(c, walls, exposed, step=None):
    """A tread corner of a diagonal staircase: no neighbouring wall cell shares any face it exposes.

    A sharp corner of an L-shape or setback has a straight run along at least one exposed face, so
    it is not a tread and keeps its pier. An outside face is compared with outside faces and a
    zone-step face with zone-step faces, as the two are planned apart.

    @param c: wall column (x, z)
    @param walls: shell wall columns
    @param exposed: callback (column, face) for exterior geometry
    @param step: optional callback (column, face) for a zone-step face
    """
    step = step or (lambda c, d: False)
    outside_faces = [d for d in DIRS if exposed(c, d)]
    for face in outside_faces or [d for d in DIRS if step(c, d)]:
        outside = bool(outside_faces)
        along = ((1, 0), (-1, 0)) if face in 'NS' else ((0, 1), (0, -1))
        if any((c[0] + dx, c[1] + dz) in walls
               and (exposed((c[0] + dx, c[1] + dz), face) if outside
                    else step((c[0] + dx, c[1] + dz), face) and not exposed((c[0] + dx, c[1] + dz), face))
               for dx, dz in along):
            return False
    return True


def corner_pier(c, walls, exposed, *, stepped, evidenced=False, step=None):
    """Whether a column is a corner that stays solid: exposed two ways, not an evidenced corner or tread.

    @param c: wall column (x, z)
    @param stepped: the window's face is stair-stepped
    @param evidenced: explicit evidence glazes this corner
    @returns: True when :func:`choose_windows` refuses glass on this column for its shape
    """
    step = step or (lambda c, d: False)
    outside = sum(exposed(c, d) for d in DIRS)
    corner = outside > 1 or (outside == 0 and sum(step(c, d) for d in DIRS) > 1)
    return corner and not (evidenced or (stepped and is_tread(c, walls, exposed, step)))


def tread_pairs(run, face, exposed):
    """Two-column treads of a slanted front: one corner column and one flat column (#692).

    @param run: ordered run or flight of wall columns on ``face``
    @param face: ``N``/``S``/``E``/``W``
    @param exposed: callback (column, face) for exterior geometry
    @returns: [(index of the flat column, index of the corner column)] in ``run``
    """
    edge = 1 if face in 'NS' else 0
    flat = [sum(exposed(c, d) for d in DIRS) == 1 for c in run]
    pairs = []
    start = 0
    for end in range(1, len(run) + 1):
        if end < len(run) and run[end][edge] == run[start][edge]:
            continue
        if end - start == 2 and flat[start] != flat[start + 1]:
            pairs.append((start, start + 1) if flat[start] else (start + 1, start))
        start = end
    return pairs


def pier_rhythm(face, columns, *, walls, exposed, stepped, keepout=()):
    """Sort one face's wall columns for an every-other-column rhythm that only picks glazeable ones.

    A rhythm column is one with an even coordinate along the face. Corner piers are left out, so
    they are not intended glass. On a stepped face, a two-column tread whose rhythm falls on its
    corner moves to its flat column, and other glazeable columns are offered in reserve. A straight
    face keeps the plain rhythm.

    @param face: ``N``/``S``/``E``/``W``
    @param columns: all wall columns exposed to ``face``
    @param walls: shell wall columns
    @param exposed: callback (column, face) for exterior geometry
    @param stepped: the face is stair-stepped
    @param keepout: columns that take no window (beside an entrance)
    @returns: (rhythm columns, columns moved off a tread corner, other glazeable columns nearest
        the middle of the face first)
    """
    along = 0 if face in 'NS' else 1
    edge = 1 - along
    columns = sorted(columns, key=lambda c: (c[edge], c[along]))
    open_ = [c for c in columns
             if c not in keepout and not corner_pier(c, walls, exposed, stepped=stepped)]
    rhythm = [c for c in open_ if c[along] % 2 == 0]
    runs = []
    for c in columns:
        if runs and c[edge] == runs[-1][-1][edge] and c[along] == runs[-1][-1][along] + 1:
            runs[-1].append(c)
        else:
            runs.append([c])
    moved = [run[i] for run in runs if stepped for i, corner in tread_pairs(run, face, exposed)
             if run[corner][along] % 2 == 0 and run[corner] not in open_ and run[i] in open_]
    moved = [c for c in moved if c not in rhythm]
    spare = [c for c in open_ if stepped and c not in rhythm and c not in moved]
    if spare:
        mid = sum(c[along] for c in open_) / len(open_)
        spare.sort(key=lambda c: (abs(c[along] - mid), c))
    return rhythm, moved, spare


def choose_rhythm_windows(faces, *, openings, choose):
    """Choose glass for a pier rhythm without ever losing glass the plain rhythm selects.

    Moved tread columns are added where they keep every other pane. A face that still has no
    glass then takes the first reserve column that gets some.

    @param faces: {face: (rhythm, moved, spare)} from :func:`pier_rhythm`
    @param openings: callback (column, face) -> Window list for that column, one per glazed row
    @param choose: callback (candidates) -> (writes, report), as :func:`choose_windows`
    @returns: (candidates, writes, report)
    """
    candidates = [w for face, (rhythm, _moved, _spare) in faces.items()
                  for c in rhythm for w in openings(c, face)]
    writes, report = choose(candidates)

    def add(extra, must_glaze):
        nonlocal candidates, writes, report
        if not extra:
            return False
        trial, trial_report = choose(candidates + extra)
        if not writes.keys() <= trial.keys() or (must_glaze and not any(w.pos in trial for w in extra)):
            return False
        candidates, writes, report = candidates + extra, trial, trial_report
        return True

    for face, (_rhythm, moved, _spare) in faces.items():
        for c in moved:
            add(openings(c, face), False)
    for face, (_rhythm, _moved, spare) in faces.items():
        if any(w.face == face and w.pos in writes for w in candidates):
            continue
        for c in spare:
            if add(openings(c, face), True):
                break
    return candidates, writes, report


def choose_windows(candidates, *, block, walls, exposed, outside_ground, protected=(), step=None):
    """Resolve all intended openings against one shell snapshot, independently of write order.

    @param candidates: Window values for all faces/storeys of one mass
    @param block: finished-shell lookup (x, y, z), before any window writes
    @param walls: shell wall columns
    @param exposed: callback (column, face) for exterior geometry
    @param step: optional callback (column, face) for a wall above a lower part of the same
        building (#473); it counts as a face for the tread rule and, on a column with
        no outside face, for corners. On a column that also has an outside face the step face is a
        convex corner of the upper volume: a pier, never glazed; the outside face is judged as before.
    @param outside_ground: mapping exterior (x, z) to known terrain Y or None
    @param protected: door/frame positions that must remain intact
    @returns: (position-to-block writes, per-face Counter of outcomes/reasons).
        Each intended position counts once per face, including shared corners;
        face totals must not be summed to count distinct glass writes. Rejection
        reasons name the first failed check; boundary details apply to the whole
        connected opening, which is accepted or refused together.
    """
    protected = set(protected)
    report = defaultdict(Counter)
    grouped = defaultdict(list)
    for window in candidates:
        grouped[window.pos].append(window)

    def record(pos, reason):
        for face in {v.face for v in grouped[pos]}:
            report[face][reason] += 1

    step = step or (lambda c, d: False)

    active = {}
    for pos, choices in sorted(grouped.items()):
        # A corner with two evidenced faces still has one deterministic material.
        # Prefer an outside face over a zone-step face, so frames and offsets stay where they were.
        x, y, z = pos
        c = (x, z)
        outside = sum(exposed(c, d) for d in DIRS)
        # A zone-step face on a column that also has an outside face is a convex corner of the
        # upper volume: it stays a pier, and the outside face is judged exactly as without steps.
        kept = [v for v in choices if not outside or exposed(c, v.face)]
        pier = not kept
        choices = kept or choices
        w = min(choices, key=lambda v: (not v.corner_evidence, v.face))
        corner = outside > 1 or (outside == 0 and sum(step(c, d) for d in DIRS) > 1)
        evidenced = any(v.corner_evidence for v in choices)
        if pier and pos not in protected and structural(block(*pos)):
            record(pos, 'corner pier / tread too short')
            continue
        if pos in protected:
            reason = 'protected entrance'
        elif not structural(block(*pos)):
            reason = 'non-wall'
        elif corner_pier(c, walls, exposed, stepped=any(v.stepped for v in choices),
                         evidenced=evidenced, step=step):
            reason = 'corner pier / tread too short'
        else:
            heights = [outside_ground.get((x + DIRS[v.face][0], z + DIRS[v.face][1]))
                       for v in choices]
            if any(h is None for h in heights):
                reason = 'outside ground unavailable'
            elif y <= max(heights):
                reason = 'below outside sill'
            else:
                active[pos] = (w, corner)
                continue
        record(pos, reason)

    writes = {}
    remaining = set(active)
    while remaining:
        start = min(remaining)
        w, _corner = active[start]
        def offsets_for(window):
            dx, dz = (1, 0) if window.face in 'NS' else (0, 1)
            return ((dx, 0, dz), (-dx, 0, -dz), (0, 1, 0), (0, -1, 0))
        component, todo = set(), [start]
        while todo:
            p = todo.pop()
            if p in component:
                continue
            component.add(p)
            current = active[p][0]
            offsets = offsets_for(current)
            if current.corner_evidence:
                offsets += tuple((dx, 0, dz) for dx, dz in DIRS.values())
            for ox, oy, oz in offsets:
                q = (p[0] + ox, p[1] + oy, p[2] + oz)
                if q in remaining and q not in component and (
                    active[q][0].face == current.face or current.corner_evidence or active[q][0].corner_evidence
                ):
                    todo.append(q)
        remaining -= component
        missing_bounds = set()
        # Full glass blocks need no frame (jamb, sill, lintel); only panes do. A window on a stepped
        # face or an evidenced corner is always full glass, so it skips the boundary check.
        frameless = any(active[p][0].stepped or active[p][1] for p in component)
        for x, y, z in () if frameless else component:
            current = active[x, y, z][0]
            for ox, oy, oz in offsets_for(current):
                q = (x + ox, y + oy, z + oz)
                if q in component:
                    continue
                supported = q not in active and structural(block(*q)) and (oy != 0 or (q[0], q[2]) in walls)
                if not supported and oy == 0 and active[x, y, z][1] and active[x, y, z][0].corner_evidence:
                    # An explicitly observed wraparound corner terminates against
                    # the perpendicular wall instead of inventing an outside jamb.
                    nx, nz = DIRS[current.face]
                    supported = any((x + sign * nx, z + sign * nz) in walls
                        and ((x + sign * nx, y, z + sign * nz) in component or (
                            (x + sign * nx, y, z + sign * nz) not in active
                            and structural(block(x + sign * nx, y, z + sign * nz)))) for sign in (-1, 1))
                if not supported:
                    boundary = 'lintel' if oy > 0 else 'sill' if oy < 0 else 'jamb'
                    if q in active:
                        missing_bounds.add(f'{boundary} meets another opening')
                    elif oy == 0 and (q[0], q[2]) not in walls:
                        missing_bounds.add('jamb outside wall')
                    else:
                        missing_bounds.add(f'non-structural {boundary}')
        if missing_bounds:
            reason = 'unbounded opening: ' + ', '.join(sorted(missing_bounds))
            for p in component:
                record(p, reason)
            continue
        # Stepped treads and explicitly evidenced corners use full cubes. A pane
        # must not acquire a third arm from an opening in a perpendicular plane.
        solid = any(active[p][0].stepped or active[p][1] for p in component)
        for x, y, z in component:
            nx, nz = DIRS[active[x, y, z][0].face]
            for sign in (-1, 1):
                q = (x + sign * nx, y, z + sign * nz)
                if q in active or structural(block(*q)) or 'glass' in (block(*q) or '') or 'iron_bars' in (block(*q) or ''):
                    solid = True
        axis = 'east=true,west=true' if w.face in 'NS' else 'north=true,south=true'
        state = 'glass' if solid else f'glass_pane[{axis}]'
        writes.update((p, state) for p in component)
        for p in component:
            record(p, 'solid-glass' if solid else 'panes')
    return writes, report


def report_lines(label, report):
    """Compare selected glass with unique intended voxels on each face.

    The percentage measures retention of intended glazing, not glazed wall area.
    Shared corner positions count on each face that requested them.
    """
    lines = []
    for face, counts in sorted(report.items()):
        reasons = {k: v for k, v in counts.items() if k not in ('panes', 'solid-glass')}
        omitted = sum(reasons.values())
        panes, solid = counts.get('panes', 0), counts.get('solid-glass', 0)
        selected = panes + solid
        intended = selected + omitted
        pct = 100 * selected / intended if intended else 0
        detail = ', '.join(f'{k}={v}' for k, v in sorted(reasons.items()))
        lines.append(f'{label} face {face}: windows intended={intended} '
                     f'selected={selected} ({pct:.1f}%) panes={panes} '
                     f'solid-glass={solid} omitted={omitted}'
                     + (f' ({detail})' if detail else ''))
    return lines
