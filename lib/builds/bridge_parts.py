"""Bridge parts (ADR 009): the closed vocabulary and the strips of a road bridge with pavements.

Pure geometry over structure evidence records. It places no blocks: :mod:`structure_plan` builds
the deck, supports and edges from the columns assigned here.

**Vocabulary.** A bridge is planned as surfaces (strips along the deck), supports (under the whole
deck) and edges (on the outer outline). The vocabulary is closed (:data:`PARTS`); anything else is
a stated gap, recorded with a reason and not built. A spec may list ``bridge_parts`` rows, each
with ``part``, ``sources`` and exactly one of ``builds`` or ``gap``.

**Strips.** Columns are assigned by their distance from the host centreline (a road bridge, or the
chain of road bridges joined end to end): carriageway up to the host's half width, then one kerb
column, then the pavement out to the footway's median outer offset. A side with a pavement is at
least a kerb column and two walkable columns. Distances are measured to the mapped line, not stepped
across it, so a diagonal deck has no holes.
"""
from __future__ import annotations

import math
import statistics
from dataclasses import dataclass

import pavement_members
from ground_palette import MATERIAL
from ground_sources import SURFACE_KIND

SURFACE_PARTS = ('carriageway', 'pavement', 'cycle_lane', 'kerb')
SUPPORT_PARTS = ('pier', 'abutment')
EDGE_PARTS = ('railing', 'parapet', 'wall', 'none')
PARTS = SURFACE_PARTS + SUPPORT_PARTS + EDGE_PARTS
# Left out of the first version by the owner (ADR 009, bridge parts); listed on every combined deck.
FIRST_VERSION_GAPS = ('continuous top rail', 'kerb bollards', 'lamp posts')
KERB_BLOCK = 'minecraft:' + MATERIAL['kerb']
# A kerb column and two walkable columns.
MIN_STRIP = 3
# Footway surfaces laid on a deck; anything else (loose material would fall) is paving.
_DECK_SURFACES = ('tarmac', 'paving', 'brick')


def validate_rows(rows) -> None:
    """Check a spec's ``bridge_parts`` table.

    @param rows: the ``bridge_parts`` value of a spec
    @raises ValueError: for a malformed row, or one that builds a part outside the vocabulary
    """
    if not isinstance(rows, list) or not rows:
        raise ValueError('bridge_parts must be a non-empty list of part rows')
    for i, row in enumerate(rows):
        where = f'bridge_parts[{i}]'
        if not isinstance(row, dict) or set(row) - {'part', 'sources', 'builds', 'gap'}:
            raise ValueError(f'{where} takes part, sources and builds or gap')
        if not isinstance(row.get('part'), str) or not row['part'].strip():
            raise ValueError(f'{where} needs a part name')
        sources = row.get('sources')
        if (not isinstance(sources, list) or not sources
                or any(not isinstance(s, str) or not s.strip() for s in sources)):
            raise ValueError(f'{where} needs sources, a non-empty list of evidence ids')
        if ('builds' in row) == ('gap' in row):
            raise ValueError(f'{where} needs exactly one of builds (what builds it) or gap (why it is not built)')
        text = row.get('builds', row.get('gap'))
        if not isinstance(text, str) or not text.strip():
            raise ValueError(f'{where} builds or gap must say something')
        if 'builds' in row and row['part'] not in PARTS:
            raise ValueError(f"{where}: {row['part']!r} is not in the bridge part vocabulary "
                             f"({', '.join(PARTS)}); record it as a gap")


def strip_part(tags: dict) -> str:
    """``cycle_lane`` for a cycleway the map closes to pedestrians, else ``pavement``."""
    return 'cycle_lane' if tags.get('highway') == 'cycleway' and tags.get('foot') == 'no' else 'pavement'


def strip_block(tags: dict) -> str:
    """Block of a pavement strip from the footway's ``surface`` tag, paving when untagged."""
    kind = SURFACE_KIND.get(tags.get('surface') or '', 'paving')
    return 'minecraft:' + MATERIAL[kind if kind in _DECK_SURFACES else 'paving']


def _round(point) -> list:
    return [int(math.floor(v + 0.5)) for v in point]


def _unit(a, b) -> tuple:
    length = math.dist(a, b) or 1.0
    return (b[0] - a[0]) / length, (b[1] - a[1]) / length


def _project(p, segments) -> tuple:
    """``(distance, arc length, side, segment index, past)`` of a column on a polyline.

    ``side`` is 1 left of the direction of travel, -1 right, 0 on the line. The first and last
    segments run on by half a block; ``past`` is True beyond that.
    """
    best, walked, last = None, 0.0, len(segments) - 1
    for n, (a, b) in enumerate(segments):
        length = math.dist(a, b)
        ux, uz = _unit(a, b)
        dx, dz = p[0] - a[0], p[1] - a[1]
        raw = dx * ux + dz * uz
        t = min(length + 0.5 if n == last else length, max(-0.5 if n == 0 else 0.0, raw))
        dist = math.hypot(dx - ux * t, dz - uz * t)
        past = (n == 0 and raw < -0.5 - 1e-9) or (n == last and raw > length + 0.5 + 1e-9)
        if best is None or (dist, past) < (best[0] - 1e-9, best[4]):
            cross = dx * uz - dz * ux
            best = (dist, walked + t, 1 if cross > 1e-6 else -1 if cross < -1e-6 else 0, n, past)
        walked += length
    return best


def _around(points, reach: float) -> set:
    """Columns that may lie within ``reach`` of a polyline."""
    r = int(math.ceil(reach)) + 1
    out = set()
    for a, b in zip(points, points[1:]):
        steps = max(1, math.ceil(math.dist(a, b) / r))
        for k in range(steps + 1):
            x, z = _round((a[0] + (b[0] - a[0]) * k / steps, a[1] + (b[1] - a[1]) * k / steps))
            out.update((x + i, z + j) for i in range(-r, r + 1) for j in range(-r, r + 1))
    return out


@dataclass(frozen=True)
class Strip:
    """The strip one pavement member gives its host.

    @param member: structure id of the pavement member
    @param side: 1 left of the chain direction, -1 right
    @param lo, hi: arc length along the chain that the footway runs beside
    @param outer: column offset of the footway's median outer edge from the host centreline
    @param hosts: structure ids of the road bridges it runs beside
    @param varies: whether that offset moves by 2 blocks or more along the footway
    """

    member: str
    osm_id: str
    side: int
    lo: float
    hi: float
    outer: int
    part: str
    block: str
    hosts: frozenset
    varies: bool


@dataclass(frozen=True)
class Cell:
    """What one deck column is: its owner member, part, surface block (None for the host's deck
    block), chain side, arc length and the host member it lies on."""

    owner: str
    part: str
    block: str | None
    side: int
    s: float
    host: str


class CombinedDeck:
    """The cross-section of one host chain with its pavement strips."""

    def __init__(self, chain: dict):
        """@param chain: one row of :func:`pavement_members.host_chains`"""
        self.segments = [(a, b) for a, b, _record, _reversed in chain['segments']]
        self.hosts = [record['id'] for _a, _b, record, _reversed in chain['segments']]
        self.ends = chain['ends']
        self.reversed = {record['id']: flipped for _a, _b, record, flipped in chain['segments']}
        self.spans, walked = {}, 0.0
        for (a, b), host in zip(self.segments, self.hosts):
            lo, _hi = self.spans.get(host, (walked, walked))
            walked += math.dist(a, b)
            self.spans[host] = (lo, walked)
        self.length = walked
        self.strips: list = []

    def add(self, footway: dict, block: str | None = None) -> Strip | None:
        """Measure a pavement member's strip; None when no part of it runs beside the chain.

        @param footway: its evidence record
        @param block: surface block that replaces the one from the ``surface`` tag
        """
        tags = footway.get('tags') or {}
        half = pavement_members.positive_number(tags.get('width'), pavement_members.FOOT_WIDTH) / 2
        rows = [_project(p, self.segments)
                for p, _d in pavement_members.line_samples([tuple(q) for q in footway['points']])]
        inside = [r for r in rows if not r[4]]
        side = 1 if sum(r[2] for r in inside) >= 0 else -1
        same = [r for r in inside if r[2] == side]
        if not same:
            return None
        lo, hi = min(r[1] for r in same), max(r[1] for r in same)
        hosts = frozenset(h for h, (a, b) in self.spans.items() if min(b, hi) - max(a, lo) > 1)
        outers = sorted(math.floor(r[0] + half) for r in same)
        tenth = len(outers) // 10
        strip = Strip(footway['id'], footway['osm_id'], side, lo, hi,
                      math.floor(statistics.median(r[0] for r in same) + half), strip_part(tags),
                      block or strip_block(tags), hosts or frozenset({self.hosts[same[len(same) // 2][3]]}),
                      outers[-1 - tenth] - outers[tenth] >= 2)
        self.strips.append(strip)
        return strip

    def bare_sidewalks(self, host: str, tags: dict) -> set:
        """Sides (``left``, ``right`` of the road way) tagged with a sidewalk that no strip covers."""
        both = tags.get('sidewalk') in ('yes', 'both') or tags.get('sidewalk:both') == 'yes'
        out = set()
        for name, side in (('left', 1), ('right', -1)):
            if not (both or tags.get('sidewalk') == name or tags.get(f'sidewalk:{name}') == 'yes'):
                continue
            chain_side = -side if self.reversed[host] else side
            if not any(t.side == chain_side and host in t.hosts for t in self.strips):
                out.add(name)
        return out

    def outer(self, strip: Strip, half_width: int) -> int:
        """Outermost column offset of a strip beside a carriageway of ``half_width``."""
        return max(half_width + MIN_STRIP, strip.outer)

    def outermost(self, host: str, side: int) -> Strip | None:
        """The strip that forms the outer edge of a host member's side, or None."""
        mine = [s for s in self.strips if s.side == side and host in s.hosts]
        return max(mine, key=lambda s: (s.outer, s.osm_id), default=None)

    def reach(self, host: str, half_width: int) -> float:
        """Furthest column distance from the centreline on a host member."""
        return max([half_width] + [self.outer(s, half_width) for s in self.strips if host in s.hosts]) + 0.5

    def classify(self, host: str, side: int, distance: float, s: float, half_width: int) -> Cell | None:
        """The part a column ``distance`` from the centreline is, or None off the deck.

        Of the strips on that side, those alongside at ``s`` (else the nearest along) count, and the
        narrowest one that reaches the column owns it, so strips side by side nest and footways end
        to end take turns. A strip runs on at most :data:`pavement_members.OVERRUN` blocks past
        where its footway stops.
        """
        if distance <= half_width + 0.5:
            return Cell(host, 'carriageway', None, side, s, host)
        mine = [t for t in self.strips if t.side == side and host in t.hosts]
        if not mine:
            return None
        near = min(max(0.0, t.lo - s, s - t.hi) for t in mine)
        if near > pavement_members.OVERRUN + 0.5:
            return None
        reaching = [t for t in mine if max(0.0, t.lo - s, s - t.hi) <= near + 0.5
                    and distance <= self.outer(t, half_width) + 0.5]
        if not reaching:
            return None
        strip = min(reaching, key=lambda t: (t.outer, t.osm_id))
        if distance <= half_width + 1.5:
            return Cell(strip.member, 'kerb', KERB_BLOCK, side, s, host)
        return Cell(strip.member, strip.part, strip.block, side, s, host)

    def columns(self, host: str, half_width: int) -> dict:
        """``{(x, z): Cell}`` for the deck columns on one host member."""
        reach = self.reach(host, half_width)
        out = {}
        for i, (segment, owner) in enumerate(zip(self.segments, self.hosts)):
            if owner != host:
                continue
            for col in _around(segment, reach):
                if col in out:
                    continue
                dist, s, side, n, past = _project(col, self.segments)
                if past or self.hosts[n] != host:
                    continue
                cell = self.classify(host, side, dist, s, half_width)
                if cell:
                    out[col] = cell
        return out

    def end_at(self, col) -> tuple:
        """``(point, outward unit, arc length)`` of the chain end nearest a column."""
        point, unit = min(self.ends, key=lambda end: math.dist(end[0], col))
        return point, unit, 0.0 if point == self.ends[0][0] else self.length

    def beyond(self, strip: Strip, half_width: int, footway_end) -> tuple | None:
        """The strip carried straight on past a chain end, as far as a footway end that lies beyond it.

        @returns: ``(chain end, outward unit, {column: surface block})``, or None when the footway
            end is not past the end of the chain
        """
        if self.ends is None:
            return None
        point, unit, s = self.end_at(footway_end)
        reach = (footway_end[0] - point[0]) * unit[0] + (footway_end[1] - point[1]) * unit[1]
        if reach <= 0.5:
            return None
        outer = self.outer(strip, half_width)
        far = (point[0] + unit[0] * reach, point[1] + unit[1] * reach)
        columns = {}
        for col in _around([point, far], outer + 0.5):
            dx, dz = col[0] - point[0], col[1] - point[1]
            along = dx * unit[0] + dz * unit[1]
            # left of the chain direction is positive: the outward unit runs against it at the start
            left = (dx * unit[1] - dz * unit[0]) * (1 if s else -1)
            if (0.5 < along <= reach + 0.5 and left * strip.side > 0
                    and half_width + 0.5 < abs(left) <= outer + 0.5):
                columns[col] = KERB_BLOCK if abs(left) <= half_width + 1.5 else strip.block
        return point, unit, columns

    def approach(self, host: str, half_width: int, path: list, deck, last: int) -> tuple:
        """The strips carried on along an approach.

        @param path: approach centreline from the deck end outward, one point a block
        @param deck: deck columns, left to the deck
        @param last: longest approach in columns
        @returns: ``({row: [columns]}, {column: Cell})``, rows numbered from 1
        """
        top = min(last, len(path) - 1)
        line = path[:top + 1]
        segments = [(a, b) for a, b in zip(line, line[1:]) if math.dist(a, b) > 1e-6]
        point, unit, s = self.end_at(path[0])
        heading = _unit(line[0], line[min(3, top)])
        forward = unit if s else (-unit[0], -unit[1])
        flip = -1 if heading[0] * forward[0] + heading[1] * forward[1] < 0 else 1
        rows, cells = {}, {}
        for col in sorted(_around(line, self.reach(host, half_width))):
            if col in deck:
                continue
            dist, along, side, _n, past = _project(col, segments)
            side *= flip
            if past and along <= 0:
                # behind a path that turns away at the abutment: the outside of the bend, past the deck
                if (col[0] - point[0]) * unit[0] + (col[1] - point[1]) * unit[1] <= 0:
                    continue
                dist, along = math.dist(col, line[0]), 0.0
            cell = self.classify(host, side, dist, s, half_width)
            if cell:
                rows.setdefault(max(1, min(top, int(along + 0.5))), []).append(col)
                cells[col] = cell
        return rows, cells

    def past_end(self, s: float, col, host: str, half_width: int) -> bool:
        """True when ``col``, beside a deck column at arc length ``s``, is where the deck would run on.

        Beyond a chain end, and a column the deck would hold if it carried straight on: one off the
        side of a slanting end is not past it.
        """
        if self.ends is None:
            return False
        for (p, u), end in zip(self.ends, (0.0, self.length)):
            dx, dz = col[0] - p[0], col[1] - p[1]
            if abs(s - end) > 2.5 or dx * u[0] + dz * u[1] <= 0.5:
                continue
            left = (dx * u[1] - dz * u[0]) * (1 if end else -1)
            if self.classify(host, 1 if left > 0 else -1, abs(left), end, half_width):
                return True
        return False


def decks_for(records: dict, pavements: dict) -> dict:
    """``{road member id: CombinedDeck}`` for the chains that carry a pavement, and those touching them.

    @param records: ``{structure id: evidence record}``
    @param pavements: ``{footway structure id: host way ids}``
    """
    roads = [{**st, 'points': [_round(p) for p in st['points']]}
             for st in records.values() if pavement_members.is_host(st)]
    chains = pavement_members.host_chains(roads)
    wanted = {way for foot in pavements if foot in records for way in map(str, pavements[foot])}
    taken = [c for c in chains if wanted & set(c['ids'])]
    deck_of = {c['ids']: {tuple(q) for way in c['ids'] for q in records['structure-' + way].get('deck', ())}
               for c in chains}
    grown = True
    while grown:
        grown = False
        near = {(x + i, z + j) for c in taken for x, z in deck_of[c['ids']] for i in (-1, 0, 1) for j in (-1, 0, 1)}
        for chain in chains:
            if chain not in taken and near & deck_of[chain['ids']]:
                taken.append(chain)
                grown = True
    out = {}
    for chain in taken:
        deck = CombinedDeck(chain)
        out.update({host: deck for host in deck.hosts})
    return out
