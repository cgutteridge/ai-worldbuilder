"""Bridge, footbridge, culvert and tunnel evidence with measured deck heights.

Draft follow-up A of ``docs/plans/bridges-and-tunnels.md``. Turns mapped ways
(any carrier: road, path, rail or waterway) and recorded lidar height columns
into one :class:`Structure` record per mapped bridge or tunnel. Nothing here
places blocks, reads the live world or makes a design choice.

**Inputs.** ``ways`` are ``{'osm_id', 'tags', 'points'}`` entries already in
Minecraft x, z (:func:`read_map_ways` reads a GeoJSON extract). ``ground`` is the
planner's lidar mosaic: ``x0``, ``z0`` and arrays indexed [x, z] for ``terrain``
(DTM block Y), ``h`` (surface block Y), ``kind`` (4 = composite-lidar structure)
and optional ``have``. A way tagged ``bridge`` or ``tunnel`` is a structure.

**Deck height is evidence, never a guess.** Only lidar ``kind`` 4 columns that
stand at least :data:`MIN_DECK_RISE` above the DTM count. Tree and roof columns
over a deck (kind 1 to 3) are never read as a deck, and the terrain beneath is
never read as one. Each record carries a :class:`DeckHeight` whose ``status`` is

* ``measured``: at least :data:`MEASURED_MIN_COLUMNS` structure columns whose
  heights agree within :data:`MEASURED_SPREAD` blocks. ``top`` is their median.
* ``inferred``: some structure columns, but too few or in conflict. ``top`` is
  the lowest of them (the safe value to clear under) and ``uncertainty`` is the
  spread. The reason says which.
* ``unknown``: no usable structure column (too few columns, no lidar, a deck
  that only repeats a higher deck, or a tunnel, whose bore lidar cannot see).
  ``top`` and ``underside`` are None.

A fourth status, ``planned``, is never read from lidar: a combined plan (a station, task 605) that
plans a deck's level itself hands that level to the railway planner as a :class:`DeckHeight` with
this status, so the rails under the span are planned against the deck that will be built.

``underside`` is the Y of the lowest deck block, the lowest structure column
less :data:`DECK_THICKNESS` blocks plus one. Lidar sees tops, so the thickness
is an assumption and the record says so.

**What a way is.** A record carries the map tags that say what the way is (:data:`TRAIT_TAGS`: highway,
ramp, incline, step_count, covered, surface, material, handrail, railing and their ``:material``; lanes, width, name and ref say how wide a road is and which road it continues; the ``sidewalk`` tags say which sides of a road have no pavement; a cycleway's ``foot`` says whether it is
open to pedestrians) as ``tags``, only those tagged.
The recipe planner reads them to build stairs, graded ramps and covered decks.

**Layers.** A bridge's layer defaults to 1 and a tunnel's to -1 when untagged
(``layer_tagged`` says which). A bridge crosses a way whose layer is lower and a
tunnel one whose layer is higher; equal layers are a junction, not a crossing. A rail way that
shares an end node of a rail structure is that line carrying on (or branching) and is not crossed
there; a road or path meeting an end stays listed, because its points drive the landing.
Where two decks share columns, the lower-layer bridge ignores the shared
columns, because lidar there shows the upper deck.
"""
from __future__ import annotations

import json
import math
import re
import statistics
from dataclasses import dataclass
from pathlib import Path

import cellmath
import world_frame as wf
from osm_footprints import osm_tags
from railway_evidence import _deck_columns, _geom_lines, _polyline_hits, _seg_intersect

MEASURED = 'measured'
INFERRED = 'inferred'
UNKNOWN = 'unknown'
# Set by a combined plan that plans the deck itself, not read from lidar (see the module docstring).
PLANNED = 'planned'

# A lidar structure column must stand this far above the DTM to be a deck.
MIN_DECK_RISE = 2
MEASURED_MIN_COLUMNS = 8
INFERRED_MIN_COLUMNS = 2
# Structure columns of one deck may differ by this many blocks and still agree.
MEASURED_SPREAD = 2
# Lidar sees only deck tops; this is the assumed beam or slab depth under it.
DECK_THICKNESS = 1
# Half width of a deck column corridor for carriers the road rule does not cover.
RAIL_HALF_WIDTH = 2.0
WATER_HALF_WIDTH = 2.0

DEFAULT_BRIDGE_LAYER = 1
DEFAULT_TUNNEL_LAYER = -1
# Map tags that say what a bridge or tunnel way is made of; copied to the record only when tagged.
TRAIT_TAGS = ('highway', 'ramp', 'incline', 'step_count', 'covered', 'surface', 'material',
              'handrail', 'handrail:material', 'railing', 'railing:material',
              'lanes', 'width', 'name', 'ref',
              'sidewalk', 'sidewalk:left', 'sidewalk:right', 'sidewalk:both')
# ``railway`` values on ways that are places, not routes: a deck over a platform does not clear rail over it.
NOT_RAIL_ROUTES = ('platform', 'platform_edge', 'station', 'halt', 'stop', 'turntable', 'traverser',
                   'wash', 'roundhouse', 'signal_box', 'buffer_stop')
FOOT_HIGHWAYS = ('footway', 'path', 'cycleway', 'pedestrian', 'steps', 'bridleway', 'corridor')


@dataclass(frozen=True)
class DeckHeight:
    """Measured deck height with its uncertainty.

    @param status: ``measured``, ``inferred`` or ``unknown``
    @param top: top block Y of the deck, or None when unknown
    @param underside: Y of the lowest deck block, or None when unknown
    @param uncertainty: spread in blocks of the structure columns used, or None
    @param columns: structure columns used
    @param reason: why this status, in words
    """

    status: str
    top: int | None
    underside: int | None
    uncertainty: int | None
    columns: int
    reason: str


END_REACH = 2.5   # a crossed road this close to an end of a road structure may be the road carrying on (#639)


@dataclass(frozen=True)
class Crossed:
    """A way a structure passes over (bridge) or under (tunnel).

    @param carrier: ``road``, ``path``, ``rail`` or ``water``
    @param osm_id: way id of the crossed way
    @param layer: layer of the crossed way
    @param at: crossing point (x, z), which may sit between blocks
    @param structure_id: id of the crossed way's own structure record, or None
    @param name: ``name`` tag of a crossed road, or None
    @param ref: ``ref`` tag of a crossed road, or None
    @param width: carriageway width in blocks of a crossed road (``width`` tag, else lanes), or None
    @param maxheight: posted height limit in metres of a crossed road or path, or None
    @param points: centreline of a crossed road that meets an end of the structure, so a bridge can land
        along it (#639); None for any other crossing
    """

    carrier: str
    osm_id: str
    layer: int
    at: tuple[float, float]
    structure_id: str | None
    name: str | None = None
    ref: str | None = None
    width: float | None = None
    maxheight: float | None = None
    points: tuple | None = None


@dataclass(frozen=True)
class Structure:
    """One mapped bridge or tunnel.

    @param id: stable id, ``structure-<osm_id>``
    @param osm_id: way id (``<id>#<n>`` for one part of a multi-part geometry)
    @param kind: ``bridge`` or ``tunnel``
    @param form: ``road_bridge``, ``footbridge``, ``rail_bridge``, ``waterway_bridge``,
        ``road_tunnel``, ``footway_tunnel``, ``rail_tunnel``, ``culvert`` or ``waterway_tunnel``
    @param carrier: what the structure carries: ``road``, ``path``, ``rail`` or ``water``
    @param carrier_tag: the ``highway``, ``railway`` or ``waterway`` value
    @param layer: ``layer`` tag, or the kind's default
    @param layer_tagged: whether the layer came from the map
    @param style: ``bridge`` or ``tunnel`` tag value (``yes``, ``viaduct``, ``culvert`` ...)
    @param points: centre line, Minecraft x, z
    @param start: first point (a bridge end or tunnel portal)
    @param end: last point (a bridge end or tunnel portal)
    @param deck: columns the structure covers, as the ground layer builds them
    @param cells: coverage cells the structure touches, sorted
    @param crosses: ways crossed, in way-id order
    @param height: measured deck height and its uncertainty
    @param refs: evidence references (map ways and lidar columns)
    @param tags: the map tags that say what the way is (:data:`TRAIT_TAGS`), only those
        present, as sorted ``(key, value)`` pairs
    """

    id: str
    osm_id: str
    kind: str
    form: str
    carrier: str
    carrier_tag: str
    layer: int
    layer_tagged: bool
    style: str
    points: tuple[tuple[float, float], ...]
    start: tuple[float, float]
    end: tuple[float, float]
    deck: frozenset[tuple[int, int]]
    cells: tuple[tuple[int, int], ...]
    crosses: tuple[Crossed, ...]
    height: DeckHeight
    refs: tuple[str, ...]
    tags: tuple[tuple[str, str], ...] = ()


def read_map_ways(path: Path, frame: wf.WorldFrame) -> tuple[dict, ...]:
    """Read highway, railway and waterway lines from an OSM GeoJSON extract.

    @param path: GeoJSON FeatureCollection from the vector-map extract
    @param frame: world frame for lat/lon to Minecraft
    @returns: ``{'osm_id', 'tags', 'points'}`` entries; a multi-part geometry
        becomes ``<id>#<n>`` parts
    @raises ValueError: when ``path`` is not a FeatureCollection
    """
    data = json.loads(Path(path).read_text())
    if not isinstance(data, dict) or data.get('type') != 'FeatureCollection':
        raise ValueError(f'{path} is not a GeoJSON FeatureCollection')
    out = []
    for feat in data.get('features') or ():
        tags = osm_tags(feat.get('properties') or {})
        if not any(tags.get(k) for k in ('highway', 'railway', 'waterway')):
            continue
        osm_id = str(tags.get('osm_id') or tags.get('osm_way_id') or '')
        parts = _geom_lines(feat.get('geometry') or {})
        for i, part in enumerate(parts):
            points = wf.wgs84_batch_to_mc([(c[1], c[0]) for c in part if len(c) >= 2], frame)
            if len(points) >= 2:
                out.append({'osm_id': osm_id if len(parts) == 1 else f'{osm_id}#{i}',
                            'tags': tags, 'points': points})
    return tuple(out)


def build_structures(
    ways: list[dict] | tuple[dict, ...],
    ground: dict | None = None,
    *,
    cell_size: int | None = None,
) -> tuple[Structure, ...]:
    """One record per mapped bridge or tunnel, with measured deck heights.

    @param ways: mapped ways in Minecraft coordinates; the structures and every
        route or water they may cross
    @param ground: lidar mosaic described in the module docstring, or None
        (every height is then unknown)
    @param cell_size: coverage-grid size, or cellmath's configured size
    @returns: structures sorted by way id
    """
    items = []
    for way in ways:
        item = _classify(way)
        if item is not None:
            items.append(item)
    items.sort(key=lambda s: _id_key(s['osm_id']))
    for item in items:
        item['deck'] = _columns(item)
    # A way's layer decides what it crosses, structure or not.
    layers = {str(w.get('osm_id') or ''): _layer(w.get('tags') or {}, None)[0] for w in ways}
    ids = {item['osm_id']: 'structure-' + item['osm_id'] for item in items}
    routes = _routes(ways)
    built = []
    for item in items:
        crosses = _crossings(item, routes, layers, ids)
        masked = set()
        if item['kind'] == 'bridge':
            for other in items:
                if other is not item and other['kind'] == 'bridge' and other['layer'] > item['layer']:
                    masked |= other['deck'] & item['deck']
        height = _height(item, ground, masked)
        deck = item['deck']
        cells = sorted({cellmath.cell_of(x, z, size=cell_size) for x, z in deck})
        built.append(Structure(
            ids[item['osm_id']], item['osm_id'], item['kind'], item['form'], item['carrier'],
            item['carrier_tag'], item['layer'], item['layer_tagged'], item['style'],
            tuple(item['points']), tuple(item['points'][0]), tuple(item['points'][-1]),
            deck, tuple(cells), crosses, height, _refs(item, crosses, height), _traits(item['tags'])))
    return tuple(built)


def by_osm_id(structures) -> dict[str, Structure]:
    """Index structure records by their way id (the key railway overhead spans carry)."""
    return {s.osm_id: s for s in structures}


def _measured_decks_touch(a: Structure, b: Structure) -> bool:
    """Whether measured deck volumes touch, using the planner's 3D tolerance."""
    if (a.height.status != MEASURED or b.height.status != MEASURED
            or a.height.top is None or b.height.top is None
            or a.height.underside is None or b.height.underside is None):
        return False
    if max(a.height.underside, b.height.underside) > min(a.height.top, b.height.top) + 1:
        return False
    return any((x + dx, z + dz) in b.deck
               for x, z in a.deck for dx in (-1, 0, 1) for dz in (-1, 0, 1))


TWIN_GAP = 1


def _twin_tracks(a: Structure, b: Structure) -> bool:
    """Whether two rail tunnels run side by side so their linings would share or overlap a wall.

    A double-track tunnel is mapped as one way per track. Planned alone each bore would
    wall off the other, so tracks whose deck columns (which include the lining) overlap or
    lie within ``TWIN_GAP`` column of each other are one complex and are given one interior.
    """
    if (a.kind, a.carrier) != ('tunnel', 'rail') or (b.kind, b.carrier) != ('tunnel', 'rail'):
        return False
    near = TWIN_GAP + 1
    if (min(x for x, _ in a.deck) > max(x for x, _ in b.deck) + near
            or max(x for x, _ in a.deck) < min(x for x, _ in b.deck) - near
            or min(z for _, z in a.deck) > max(z for _, z in b.deck) + near
            or max(z for _, z in a.deck) < min(z for _, z in b.deck) - near):
        return False
    reach = range(-TWIN_GAP, TWIN_GAP + 1)
    return any((x + dx, z + dz) in b.deck for x, z in a.deck for dx in reach for dz in reach)


def connected_complexes(structures) -> tuple[tuple[Structure, ...], ...]:
    """Group connected structures of one kind, layer and carrier.

    Uses the planner's route-join rule: floored endpoint columns may differ by
    at most one in either axis. Path carriers include footways, steps and ramps.
    Measured decks also join where their volumes touch in three dimensions.
    Rail tunnels side by side (a double-track tunnel mapped as one way per track) join too.
    Measured deck intervals that clearly differ vertically cannot join by route.
    Unknown heights establish no volume contact; mapped endpoint connections still count.
    Members and complexes are ordered by numeric OSM id, independent of input order.
    """
    ordered = sorted(structures, key=lambda s: _id_key(s.osm_id))
    groups = []
    remaining = set(range(len(ordered)))
    while remaining:
        first = min(remaining)
        remaining.remove(first)
        component, pending = [first], [first]
        while pending:
            a = ordered[pending.pop()]
            for i in sorted(remaining):
                b = ordered[i]
                if (a.kind, a.layer, a.carrier) != (b.kind, b.layer, b.carrier):
                    continue
                volume_contact = _measured_decks_touch(a, b) or _twin_tracks(a, b)
                if (a.height.status == b.height.status == MEASURED
                        and a.height.top is not None and b.height.top is not None
                        and abs(a.height.top - b.height.top)
                        > (a.height.uncertainty or 0) + (b.height.uncertainty or 0) + 1
                        and not volume_contact):
                    continue
                if volume_contact or any(max(abs(math.floor(p[0]) - math.floor(q[0])),
                                             abs(math.floor(p[1]) - math.floor(q[1]))) <= 1
                                         for p in (a.start, a.end) for q in (b.start, b.end)):
                    remaining.remove(i)
                    pending.append(i)
                    component.append(i)
        groups.append(tuple(ordered[i] for i in sorted(component)))
    return tuple(groups)


def to_dict(structure: Structure) -> dict:
    """JSON-able form of one record, deck columns sorted."""
    return {
        'id': structure.id, 'osm_id': structure.osm_id, 'kind': structure.kind,
        'form': structure.form, 'carrier': structure.carrier, 'carrier_tag': structure.carrier_tag,
        'layer': structure.layer, 'layer_tagged': structure.layer_tagged, 'style': structure.style,
        'points': [list(p) for p in structure.points],
        'start': list(structure.start), 'end': list(structure.end),
        'deck': [list(p) for p in sorted(structure.deck)],
        'cells': [list(c) for c in structure.cells],
        'crosses': [{'carrier': c.carrier, 'osm_id': c.osm_id, 'layer': c.layer,
                     'at': list(c.at), 'structure_id': c.structure_id,
                     **{k: v for k, v in (('name', c.name), ('ref', c.ref), ('width', c.width),
                                          ('maxheight', c.maxheight))
                        if v is not None},
                     **({'points': [list(p) for p in c.points]} if c.points else {})}
                    for c in structure.crosses],
        'height': {'status': structure.height.status, 'top': structure.height.top,
                   'underside': structure.height.underside,
                   'uncertainty': structure.height.uncertainty,
                   'columns': structure.height.columns, 'reason': structure.height.reason},
        'refs': list(structure.refs),
        **({'tags': dict(structure.tags)} if structure.tags else {}),
    }


def _traits(tags: dict) -> tuple[tuple[str, str], ...]:
    """The :data:`TRAIT_TAGS` a way carries, as sorted pairs; empty values are not tags.

    A cycleway also keeps ``foot``, which says whether a bridge strip is a pavement or a cycle lane.
    """
    keys = TRAIT_TAGS + (('foot',) if tags.get('highway') == 'cycleway' else ())
    return tuple(sorted((k, str(tags[k]).strip()) for k in keys
                        if tags.get(k) is not None and str(tags[k]).strip()))


def _tag_set(tags: dict, key: str) -> str | None:
    """A bridge or tunnel tag value, or None when absent or ``no``."""
    value = tags.get(key)
    return None if value in (None, '', 'no') else str(value)


def parse_maxheight(value) -> float | None:
    """A ``maxheight`` tag in metres (``3.5``, ``3.5 m``, ``8'9"``, ``9'``), else None."""
    if value is None:
        return None
    text = str(value).strip().lower()
    feet = re.fullmatch(r"(\d+)'\s*(?:(\d+(?:\.\d+)?)(?:\"|''))?", text)
    if feet:
        return round((int(feet.group(1)) * 12 + float(feet.group(2) or 0)) * 0.0254, 3)
    metres = re.fullmatch(r'(\d+(?:\.\d+)?)\s*(?:m)?', text)
    return float(metres.group(1)) if metres else None


def road_carriageway(tags: dict) -> float:
    """Carriageway width in blocks of a mapped road: the wider of ``width`` and the lanes.

    A mapped ``width`` is often one lane or a nominal figure, so it never narrows the road
    below its lanes (``lanes`` times :data:`ground_sources.LANE_WIDTH`). Only ``width``, ``lanes`` and
    the way's class are read; a non-finite or non-positive figure is ignored.
    """
    from ground_sources import LANE_WIDTH, road_width
    tags = {k: str(v).strip() for k, v in tags.items() if v is not None and str(v).strip()}
    wide = road_width(tags)
    if not math.isfinite(wide) or wide <= 0:
        wide = road_width({k: v for k, v in tags.items() if k != 'width'})
    try:
        lanes = int(str(tags.get('lanes')).split(';')[0])
    except ValueError:
        return float(wide)
    return float(max(wide, max(lanes, 0) * LANE_WIDTH))


def _carrier(tags: dict) -> tuple[str, str] | None:
    """What a way carries, as (class, tag value), or None for an unrelated way."""
    if tags.get('highway'):
        return ('path' if tags['highway'] in FOOT_HIGHWAYS else 'road'), str(tags['highway'])
    if tags.get('railway') and str(tags['railway']) not in NOT_RAIL_ROUTES:
        return 'rail', str(tags['railway'])
    if tags.get('waterway'):
        return 'water', str(tags['waterway'])
    return None


def _layer(tags: dict, kind: str | None) -> tuple[int, bool]:
    """Layer and whether the map gave it. Untagged or unreadable gets the kind's default."""
    default = {'bridge': DEFAULT_BRIDGE_LAYER, 'tunnel': DEFAULT_TUNNEL_LAYER}.get(kind, 0)
    try:
        return int(str(tags.get('layer')).strip()), True
    except ValueError:
        return default, False


def _classify(way: dict) -> dict | None:
    """The working record for a mapped bridge or tunnel way, else None."""
    tags = way.get('tags') or {}
    points = [tuple(p) for p in way.get('points') or ()]
    carrier = _carrier(tags)
    if carrier is None or len(points) < 2:
        return None
    bridge, tunnel = _tag_set(tags, 'bridge'), _tag_set(tags, 'tunnel')
    if bridge is None and tunnel is None:
        return None
    kind = 'bridge' if bridge is not None else 'tunnel'
    style = bridge if kind == 'bridge' else tunnel
    cls, tag = carrier
    if kind == 'bridge':
        form = {'road': 'road_bridge', 'path': 'footbridge', 'rail': 'rail_bridge',
                'water': 'waterway_bridge'}[cls]
    elif style == 'culvert':
        form = 'culvert'
    else:
        form = {'road': 'road_tunnel', 'path': 'footway_tunnel', 'rail': 'rail_tunnel',
                'water': 'waterway_tunnel'}[cls]
    layer, tagged = _layer(tags, kind)
    return {'osm_id': str(way.get('osm_id') or ''), 'tags': tags, 'points': points, 'kind': kind,
            'form': form, 'carrier': cls, 'carrier_tag': tag, 'layer': layer,
            'layer_tagged': tagged, 'style': style}


def _columns(item: dict) -> frozenset[tuple[int, int]]:
    """Columns a structure covers: the overhead-deck rule for roads and paths."""
    if item['carrier'] in ('road', 'path'):
        return _deck_columns({'highway': item['carrier_tag'], **item['tags']}, item['points'])
    from ground_sources import line_cells
    half = RAIL_HALF_WIDTH if item['carrier'] == 'rail' else WATER_HALF_WIDTH
    return frozenset(line_cells(item['points'], half))


def _routes(ways) -> list[tuple]:
    """Each way that carries something, prepared once: (id, tags, carrier, points, bounds)."""
    out = []
    for way in ways:
        tags = way.get('tags') or {}
        carrier = _carrier(tags)
        pts = [tuple(p) for p in way.get('points') or ()]
        if carrier is not None and pts:
            out.append((str(way.get('osm_id') or ''), tags, carrier, pts, _bounds(pts)))
    return out


def _crossings(item: dict, routes: list, layers: dict, ids: dict) -> tuple[Crossed, ...]:
    """Ways this structure passes over (bridge) or under (tunnel), by layer."""
    found = []
    line = item['points']
    reach = _bounds(line)
    for osm_id, tags, carrier, pts, box in routes:
        if _boxes_apart(reach, box) or osm_id == item['osm_id']:
            continue
        other = layers[osm_id]
        if item['kind'] == 'bridge' and not other < item['layer']:
            continue
        if item['kind'] == 'tunnel' and not other > item['layer']:
            continue
        joined = ()
        if carrier[0] == item['carrier'] == 'rail':
            # a track sharing an end node is the line carrying on or branching there, not passing under
            joined = tuple(e for e in (line[0], line[-1]) if any(_same_node(e, p) for p in pts))
        at = _first_crossing(line, pts, joined)
        if at is not None:
            extra = {}
            if carrier[0] == 'road':
                extra = {'name': tags.get('name') or None, 'ref': tags.get('ref') or None,
                         'width': road_carriageway(tags)}
            if carrier[0] in ('road', 'path') and (limit := parse_maxheight(tags.get('maxheight'))) is not None:
                extra['maxheight'] = limit
            if carrier[0] == 'road' and item['carrier'] == 'road' and any(
                    math.hypot(at[0] - e[0], at[1] - e[1]) <= END_REACH for e in (item['points'][0], item['points'][-1])):
                extra['points'] = tuple((float(p[0]), float(p[1])) for p in pts)
            found.append(Crossed(carrier[0], osm_id, other, at, ids.get(osm_id), **extra))
    found.sort(key=lambda c: (_id_key(c.osm_id), c.at))
    return tuple(found)


def _bounds(points) -> tuple[float, float, float, float]:
    """(min x, min z, max x, max z) of a line."""
    xs, zs = [p[0] for p in points], [p[1] for p in points]
    return min(xs), min(zs), max(xs), max(zs)


def _boxes_apart(a, b) -> bool:
    """Whether two bounds are too far apart for their segments to meet.

    The margin is well above the intersection test's endpoint tolerance, so skipping
    never changes a result.
    """
    return a[0] > b[2] + 0.01 or b[0] > a[2] + 0.01 or a[1] > b[3] + 0.01 or b[1] > a[3] + 0.01


def _same_node(a, b) -> bool:
    """Whether two points are one map node, within the intersection test's tolerance."""
    return math.hypot(a[0] - b[0], a[1] - b[1]) <= 0.01


def _first_crossing(a, b, joined=()) -> tuple[float, float] | None:
    """Where two centre lines first meet along ``a`` away from the ``joined`` nodes, or None."""
    rows = [(r, s, _bounds((r, s))) for r, s in zip(b, b[1:])]
    for p, q in zip(a, a[1:]):
        span = _bounds((p, q))
        for r, s, box in rows:
            if _boxes_apart(span, box):
                continue
            got = _seg_intersect(p, q, r, s)
            if got is not None and not any(_same_node(got[0], node) for node in joined):
                return got[0]
    return None


def _height(item: dict, ground: dict | None, masked: set) -> DeckHeight:
    """Deck height from the lidar structure columns under the deck."""
    if item['kind'] == 'tunnel':
        return DeckHeight(UNKNOWN, None, None, None, 0,
                          'tunnel: lidar sees the ground above the bore, not the bore')
    if ground is None:
        return DeckHeight(UNKNOWN, None, None, None, 0, 'no lidar height columns supplied')
    seen, tops = 0, []
    for p in sorted(item['deck'] - masked):
        got = _column(ground, p)
        if got is None:
            continue
        seen += 1
        terrain, h, kind = got
        if kind == 4 and h - terrain >= MIN_DECK_RISE:
            tops.append(h)
    shared = len(item['deck'] & masked)
    note = f'; {shared} columns shared with a higher deck were ignored' if shared else ''
    if len(tops) < INFERRED_MIN_COLUMNS:
        return DeckHeight(UNKNOWN, None, None, None, len(tops),
                          f'{len(tops)} lidar structure columns under {seen} deck columns '
                          f'with lidar{note}')
    lowest, spread = min(tops), max(tops) - min(tops)
    underside = lowest - DECK_THICKNESS + 1
    if len(tops) >= MEASURED_MIN_COLUMNS and spread <= MEASURED_SPREAD:
        return DeckHeight(MEASURED, int(statistics.median_low(tops)), underside, spread, len(tops),
                          f'{len(tops)} lidar structure columns agree within {spread} blocks; '
                          f'underside assumes a {DECK_THICKNESS}-block deck{note}')
    why = (f'only {len(tops)} lidar structure columns' if spread <= MEASURED_SPREAD
           else f'lidar structure columns disagree by {spread} blocks')
    return DeckHeight(INFERRED, lowest, underside, spread, len(tops),
                      f'{why}; the lowest is used; underside assumes a '
                      f'{DECK_THICKNESS}-block deck{note}')


def _column(ground: dict, p) -> tuple[int, int, int] | None:
    """(terrain, h, kind) at a column, or None without lidar there."""
    i, j = p[0] - ground['x0'], p[1] - ground['z0']
    terrain = ground['terrain']
    if not (0 <= i < len(terrain) and 0 <= j < len(terrain[i])):
        return None
    have = ground.get('have')
    if have is not None and not have[i][j]:
        return None
    return int(terrain[i][j]), int(ground['h'][i][j]), int(ground['kind'][i][j])


def _refs(item: dict, crosses, height: DeckHeight) -> tuple[str, ...]:
    """Evidence references: the map way, crossed ways and the lidar columns."""
    refs = [f"osm:way/{item['osm_id']}"]
    refs += [f'osm:way/{c.osm_id}' for c in crosses]
    if item['kind'] == 'bridge' and height.columns:
        refs.append(f'lidar:structure-columns/{height.columns}')
    return tuple(refs)


def _id_key(osm_id: str) -> tuple:
    """Numeric way ids in number order, anything else after them."""
    base = str(osm_id).split('#')[0]
    return (not base.isdigit(), int(base) if base.isdigit() else 0, str(osm_id))
