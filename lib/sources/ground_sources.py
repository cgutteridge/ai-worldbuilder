#!/usr/bin/env python3
"""Evidence for the ground layer: what is on the ground in a 128² cell.

Two sources, both read-only, neither tied to any one place:

  VECTOR_MAP  every ``*.geojson`` in the OSGB cache ``osm_footprints`` builds
         (``verification/site/osm27700``, including ``dir__name.geojson`` and legacy
         ``*-mp`` / ``*-ln`` / ``*-pt`` names), projected to Minecraft columns.
         Roads, paths and areas become surface kinds.
  AERIAL the z19 mosaic, sampled per column. Colour says lawn / brick paving / light
         paving / shade-or-canopy. It only fills columns the map does not describe.

Nothing here reads the Minecraft world, an earlier ground pass, a zone, or a campus polygon.
An optional ``reference/supplement-roads.json`` in the active world adds carriageway
centrelines the clips omit. No selected world, or no such file, adds nothing.

Kinds (the vocabulary the ground layer works in):
  grass  tarmac  paving  brick  gravel  dirt  water
"""
from __future__ import annotations

import json
import math
from bisect import bisect_left
from collections import Counter

import numpy as np

from ref_manifest import load_manifest
from script_env import ROOT, world_bound
import cellmath  # noqa: E402

# vector-map surface=* → ground kind. 'paving' is split brick / light by the aerial.
SURFACE_KIND = {
    'asphalt': 'tarmac', 'paved': 'paving', 'paving_stones': 'paving', 'concrete': 'paving',
    'concrete:plates': 'paving', 'sett': 'brick', 'bricks': 'brick', 'cobblestone': 'brick',
    'gravel': 'gravel', 'fine_gravel': 'gravel', 'compacted': 'gravel', 'unpaved': 'gravel',
    'dirt': 'dirt', 'ground': 'dirt', 'earth': 'dirt', 'grass': 'grass', 'pebblestone': 'gravel',
    'tartan': 'tarmac', 'artificial_turf': 'grass',
}
# Priority: a higher number wins where two features cover one column.
# ``pitch`` is leisure pitch/playground/track and landuse=construction (#158): hard enough
# that classify() treats them as mapped surface (pri >= 40), above soft grass/wood. Construction with
# no surface tag is the exception where the aerial reads paving (``OSMGround.untagged_construction``, #733).
PRI = {
    'wood': 20, 'grass': 30, 'pedestrian': 40, 'pitch': 45,
    'parking': 50, 'path': 60, 'service': 70, 'road': 90,
}
# sport=* values that imply a hard court when surface=* is absent (#158).
_HARD_SPORTS = frozenset({
    'tennis', 'basketball', 'multi', 'netball', 'handball', 'futsal',
    'skateboard', 'roller_skating', 'athletics', 'running',
})
ROAD_CLASSES = ('motorway', 'trunk', 'primary', 'secondary', 'tertiary', 'unclassified', 'residential')
LANE_WIDTH = 3.0                      # metres ≈ blocks, one traffic lane
DEFAULT_LANES = 2
SERVICE_WIDTH = {'driveway': 3.0, 'parking_aisle': 5.0, 'alley': 3.5}
PATH_WIDTH = {'footway': 2.0, 'cycleway': 2.5, 'path': 1.6, 'pedestrian': 3.0, 'bridleway': 2.0, 'track': 3.0}
MAX_CONTINUATION_LENGTH = 80.0        # blocks: only a short stretch takes its neighbour's width (#634)
MARGIN = 4                            # columns of evidence kept outside the cell, for filters
SIDEWALK_TAGS = ('sidewalk', 'sidewalk:left', 'sidewalk:right', 'sidewalk:both')


def tags_of(props: dict) -> dict:
    """Merge ogr's ``other_tags`` hstore string into the plain property dict."""
    t = dict(props)
    for kv in (props.get('other_tags') or '').split('","'):
        if '=>' in kv:
            k, v = kv.split('=>', 1)
            t.setdefault(k.strip('"'), v.strip('"'))
    return t


def _coords(c):
    """Flatten any GeoJSON coordinate nesting to (E, N) pairs."""
    if isinstance(c[0], (int, float)):
        yield c[0], c[1]
    else:
        for s in c:
            yield from _coords(s)


def line_cells(pts, half: float) -> dict:
    """{(x, z): (distance, along)} for columns whose centre is within ``half`` of a polyline."""
    out, acc = {}, 0.0
    for a, b in zip(pts, pts[1:]):
        z0 = math.floor(min(a[1], b[1]) - half) - 1
        z1 = math.ceil(max(a[1], b[1]) + half) + 1
        dx, dz = b[0] - a[0], b[1] - a[1]
        # Columns further than this from the segment's infinite line cannot be within
        # ``half`` of the segment, so a diagonal segment need not scan its whole box.
        reach = (half + 0.01) * math.hypot(dx, dz)
        for x in range(math.floor(min(a[0], b[0]) - half) - 1, math.ceil(max(a[0], b[0]) + half) + 1):
            lo, hi = z0, z1
            if dx:
                mid = dz * (x + .5 - a[0])
                za, zb = a[1] + (mid - reach) / dx, a[1] + (mid + reach) / dx
                lo = max(lo, math.floor(min(za, zb) - .5) - 1)
                hi = min(hi, math.ceil(max(za, zb) - .5) + 2)
            for z in range(lo, hi):
                d, t = cellmath.segment_distance((x + .5, z + .5), a, b, along=True)
                if d <= half and ((x, z) not in out or d < out[(x, z)][0]):
                    out[(x, z)] = (d, acc + t)
        acc += math.dist(a, b)
    return out


def centre_mark_cells(cells: dict) -> set:
    """Dashed road centre-line columns, always one cell wide.

    Keeps the 3-on / 3-off dash (``int(along) % 6 < 3``). Distance strictly
    under half a block wins; when the line falls on a block edge and two
    neighbours both have ``d == 0.5``, the lexicographically smaller column
    wins for that along-bucket so the dash is never two blocks wide (#147).

    @param cells: ``line_cells`` map ``{(x, z): (distance, along)}``
    @returns: set of ``(x, z)`` mark columns
    """
    best: dict[int, tuple[float, tuple[int, int]]] = {}
    for q, (d, a) in cells.items():
        if d > 0.5 or int(a) % 6 >= 3:
            continue
        key = int(a)
        cur = best.get(key)
        if cur is None or (d, q) < cur:
            best[key] = (d, q)
    return {q for _, q in best.values()}


def inside(px: float, pz: float, ring) -> bool:
    """Even-odd point-in-polygon."""
    c = False
    for (ax, az), (bx, bz) in zip(ring, ring[1:] + ring[:1]):
        if (az > pz) != (bz > pz) and px < ax + (pz - az) * (bx - ax) / (bz - az):
            c = not c
    return c


def _inside_grid(px, pz, ring):
    """``inside`` over numpy arrays of centres: same even-odd test, same float expression, so same answer."""
    c = np.zeros(px.shape, dtype=bool)
    with np.errstate(divide='ignore', invalid='ignore'):
        for (ax, az), (bx, bz) in zip(ring, ring[1:] + ring[:1]):
            if az == bz:
                continue                                   # horizontal edge never crosses: (az > pz) == (bz > pz)
            c ^= ((az > pz) != (bz > pz)) & (px < ax + (pz - az) * (bx - ax) / (bz - az))
    return c


def poly_cells(rings_list, box=None) -> set:
    """Columns inside polygons given as [[outer, hole, ...], ...] (MC coordinates).

    @param box: inclusive ``(x0, z0, x1, z1)``; only columns in it are tested and returned, so a
        large polygon costs no more than the box (#738)
    """
    out = set()
    for rings in rings_list:
        o = rings[0]
        x0, x1 = math.floor(min(p[0] for p in o)), math.ceil(max(p[0] for p in o))
        z0, z1 = math.floor(min(p[1] for p in o)), math.ceil(max(p[1] for p in o))
        if box is not None:
            x0, z0, x1, z1 = max(x0, box[0]), max(z0, box[1]), min(x1, box[2]), min(z1, box[3])
            if x0 > x1 or z0 > z1:
                continue
        xs, zs = np.meshgrid(np.arange(x0, x1 + 1), np.arange(z0, z1 + 1), indexing='ij')
        hit = _inside_grid(xs + .5, zs + .5, o)
        for h in rings[1:]:
            hit &= ~_inside_grid(xs + .5, zs + .5, h)
        ix, iz = np.nonzero(hit)
        out.update(zip((ix + x0).tolist(), (iz + z0).tolist()))
    return out


# --- vector_map ---------------------------------------------------------------------------
# Optional world file: {"tx,tz": [{"points": [[x, z], ...], "tags": {...}}, ...]}.
_ROAD_SUPPLEMENT = ROOT / 'reference' / 'supplement-roads.json'


def _supplement_road_lines(cell: tuple[int, int]) -> list[tuple[dict, str, list]]:
    """Carriageway lines for ``cell`` from ``reference/supplement-roads.json``, or none.

    No selected world, a missing file, or no entry for this cell yields ``[]``.
    Each present row becomes ``(tags, 'line', [(x, z), ...])`` in file order.

    @param cell: ``(tx, tz)``
    @returns: line features to append after the vector-map cache
    @raises ValueError: when the file is not an object, or this cell's entry is not a list
    """
    if not world_bound():
        return []
    spec = _ROAD_SUPPLEMENT
    if not spec.is_file():
        return []
    data = json.loads(spec.read_text())
    if not isinstance(data, dict):
        raise ValueError(f'{spec} must be a JSON object keyed by cell')
    key = f'{cell[0]},{cell[1]}'
    rows = data.get(key, [])
    if not rows:
        return []
    if not isinstance(rows, list):
        raise ValueError(f'{spec} entry {key} must be a list')
    out = []
    for row in rows:
        pts = [(p[0], p[1]) for p in row['points']]
        out.append((dict(row['tags']), 'line', pts))
    return out


def load_osm(cell: tuple[int, int], margin: int = MARGIN + 8) -> list[tuple[dict, str, list]]:
    """Vector-map features touching the cell: [(tags, 'poly'|'line'|'point', geometry in MC)].

    See :func:`load_osm_cells`.
    """
    return load_osm_cells([cell], margin)[tuple(cell)]


def load_osm_cells(cells, margin: int = MARGIN + 8) -> dict:
    """Vector-map features touching each cell, reading the clips once for all of them (#738).

    Reads the OSGB cache via ``osm_footprints.cached_geojson_paths`` (reprojects
    clips not yet cached). poly geometry is [[outer, hole, ...], ...]; line is
    [(x, z), ...]; point is (x, z). Duplicate features keep their first extract's
    data. Road clips keep their separate geometries and inherit missing sidewalk
    tags from a tagged extract of the same OSM way.
    Lines from ``reference/supplement-roads.json`` are appended when present.

    @param cells: ``(tx, tz)`` cells
    @returns: ``{(tx, tz): [(tags, geometry kind, geometry), ...]}``
    """
    from osm_footprints import cached_geojson_paths
    from world_frame import osgb_to_mc
    mc = lambda c: osgb_to_mc(c[0], c[1])
    boxes = {tuple(cell): cellmath.bounds(tuple(cell), margin) for cell in cells}
    features = {cell: {} for cell in boxes}
    sidewalks_by_way = {}
    for path in cached_geojson_paths():
        for f in json.loads(path.read_text())['features']:
            g = f.get('geometry')
            if not g:
                continue
            t = tags_of(f['properties'])
            osm_id = t.get('osm_id') or t.get('osm_way_id')
            is_line = g['type'] in ('LineString', 'MultiLineString')
            way_id = None
            if (is_line and osm_id and road_class(t.get('highway')) in ROAD_CLASSES
                    and t.get('type') not in ('route', 'multilinestring')):
                way_id = str(osm_id)
                sidewalk = {k: t[k] for k in SIDEWALK_TAGS if t.get(k)}
                if sidewalk:
                    sidewalks_by_way.setdefault(way_id, sidewalk)
            pts = [mc(c) for c in _coords(g['coordinates'])]
            if not pts:
                continue
            xs, zs = [x for x, _ in pts], [z for _, z in pts]
            ax0, az0, ax1, az1 = min(xs), min(zs), max(xs), max(zs)
            touched = [cell for cell, (x0, z0, x1, z1) in boxes.items()
                       if ax0 <= x1 and ax1 >= x0 and az0 <= z1 and az1 >= z0
                       and any(x0 <= x <= x1 and z0 <= z <= z1 for x, z in pts)]
            if not touched:
                continue
            coords = json.dumps(g['coordinates'])
            key = (way_id, g['type'], coords) if way_id else (osm_id, coords[:80])
            rows = []
            if g['type'] in ('Polygon', 'MultiPolygon'):
                polys = [g['coordinates']] if g['type'] == 'Polygon' else g['coordinates']
                rows.append((t, 'poly', [[[mc(c[:2]) for c in r] for r in poly] for poly in polys]))
            elif is_line:
                lines = [g['coordinates']] if g['type'] == 'LineString' else g['coordinates']
                for ln in lines:
                    rows.append((t, 'line', [mc(c[:2]) for c in ln]))
            elif g['type'] == 'Point':
                rows.append((t, 'point', mc(g['coordinates'][:2])))
            for cell in touched:
                features[cell].setdefault(key, (way_id, rows))
    out = {}
    for cell, by_key in features.items():
        rows = []
        for way_id, feature in by_key.values():
            sidewalk = sidewalks_by_way.get(way_id)
            for tags, geom, points in feature:
                if sidewalk and not any(tags.get(k) for k in SIDEWALK_TAGS):
                    # Clipping retains the source OSM way's direction on each part.
                    tags = {**tags, **sidewalk}
                rows.append((tags, geom, points))
        rows.extend(_supplement_road_lines(cell))
        out[cell] = rows
    return out


def _tag_negative(raw: str | None) -> bool:
    """True when an OSM layer/level tag encodes a value below ground (starts with ``-``)."""
    return bool(raw) and str(raw).startswith('-')


def waterway_is_underground(t: dict) -> bool:
    """True when a waterway line must not become open-water surface columns (#162).

    Skips: ``tunnel`` with any value except ``building_passage``, ``covered=yes``,
    ``layer<0``, ``level<0``, and any ``indoor=*``. ``building_passage`` is not a
    waterway case and is left alone. Drain lines are not accepted waterways.

    @param t: OSM tags for one line feature.
    @returns: Whether the line is underground / covered / indoor.
    """
    tunnel = t.get('tunnel')
    if tunnel and tunnel != 'building_passage':
        return True
    if t.get('covered') == 'yes':
        return True
    if t.get('indoor') not in (None, ''):
        return True
    if _tag_negative(t.get('layer')) or _tag_negative(t.get('level')):
        return True
    return False


def water_way_ref(t: dict) -> str | None:
    """OSM way ref for a water polygon (``w<id>``), or ``None`` when untagged (#163).

    Prefers ``osm_way_id`` (ogr multipolygon members), else ``osm_id`` (standalone
    water ways). Always uses the ``w`` prefix so pond plan ids match building refs.

    @param t: OSM tags / properties for one polygon feature.
    @returns: e.g. ``'w141657072'``, or ``None`` when no id is present.
    """
    wid = t.get('osm_way_id') or t.get('osm_id')
    if wid is None or str(wid).strip() == '':
        return None
    return 'w' + str(wid).lstrip('w')


def _painted_area_tags(t: dict) -> bool:
    """True when polygon tags are a leisure/landuse/natural area OSMGround paints (#158)."""
    return (
        t.get('leisure') in ('pitch', 'playground', 'track')
        or t.get('landuse') in ('construction', 'allotments')
        or t.get('natural') in ('wetland', 'grassland', 'shrubbery')
    )


def area_floor_kind(t: dict) -> str | None:
    """Ground kind for a leisure / construction / allotment / soft-natural polygon (#158).

    Prefers ``surface=*`` via ``SURFACE_KIND``. When surface is absent, leisure=pitch
    uses ``sport=*`` (hard courts → tarmac, else grass); playground defaults to paving;
    track defaults to tarmac (tartan); construction and allotments to dirt; wetland /
    grassland / shrubbery to grass. Returns ``None`` when the tags are not an area
    this reader paints (including landuse=residential/retail/commercial/industrial).

    @param t: OSM tags for one polygon feature.
    @returns: Ground kind string, or ``None`` if unread.
    """
    if not _painted_area_tags(t):
        return None
    if surf := SURFACE_KIND.get(t.get('surface') or ''):
        return surf
    leisure = t.get('leisure')
    if leisure == 'pitch':
        sports = {s.strip() for s in (t.get('sport') or '').split(';') if s.strip()}
        if sports & _HARD_SPORTS:
            return 'tarmac'
        return 'grass'
    if leisure == 'playground':
        return 'paving'
    if leisure == 'track':
        return 'tarmac'
    if t.get('landuse') in ('construction', 'allotments'):
        return 'dirt'
    return 'grass'  # wetland / grassland / shrubbery


def area_floor_pri(t: dict) -> int | None:
    """Priority for an area painted by ``area_floor_kind`` (#158).

    Pitch / playground / track / construction use ``PRI['pitch']`` so classify() keeps
    them as mapped surface. Allotments, wetland and grassland use ``PRI['grass']``;
    shrubbery uses ``PRI['wood']`` (same band as scrub).

    @param t: OSM tags for one polygon feature.
    @returns: Priority int, or ``None`` when the area is unread.
    """
    if not _painted_area_tags(t):
        return None
    leisure = t.get('leisure')
    if leisure in ('pitch', 'playground', 'track') or t.get('landuse') == 'construction':
        return PRI['pitch']
    if t.get('natural') == 'shrubbery':
        return PRI['wood']
    return PRI['grass']


def road_class(highway):
    """The road class of a highway value: a ``*_link`` slip road takes its parent road's class.

    Every other value, ``None`` included, comes back unchanged. Compare this, not the raw tag,
    with :data:`ROAD_CLASSES` and the other sets of road classes.
    """
    if isinstance(highway, str) and highway.removesuffix('_link') in ROAD_CLASSES:
        return highway.removesuffix('_link')
    return highway


def road_width(t: dict) -> float:
    """Carriageway width in blocks from tags: width=*, else lanes (+ painted cycle lanes).

    On a road class a mapped ``width`` is never narrower than an explicit ``lanes`` tag needs (a
    primary road tagged ``width=4, lanes=2`` is 6 wide, not 4): the tag is often one lane or a
    stretch's own measure (#634). With no ``lanes`` tag the mapped width stands: it is the only evidence.
    """
    hw = t.get('highway')
    if t.get('width'):
        try:
            mapped = float(str(t['width']).split()[0])
        except (ValueError, IndexError):
            pass
        else:
            if math.isfinite(mapped) and mapped > 0:
                if road_class(hw) in ROAD_CLASSES and t.get('lanes'):
                    try:
                        return max(mapped, LANE_WIDTH * int(str(t['lanes']).split(';')[0]))
                    except ValueError:
                        pass
                return mapped
    if hw == 'service':
        return SERVICE_WIDTH.get(t.get('service'), 4.0)
    if hw == 'track':
        return 3.0
    try:
        lanes = int(t.get('lanes', DEFAULT_LANES))
    except ValueError:
        lanes = DEFAULT_LANES
    w = LANE_WIDTH * lanes
    if t.get('cycleway:both') == 'lane' or t.get('cycleway') == 'lane':
        try:
            w += 2 * float(t.get('cycleway:width', 1.5))
        except ValueError:
            w += 3.0
    return w


STEPS_HALF_WIDTH = 1.2     # highway=steps half width in blocks


def _way_line(t: dict, pts, half: float) -> dict:
    """One mapped way as the furniture inference reads it: class, centreline, half width, lit and footway tags."""
    return {'highway': road_class(t.get('highway')), 'points': [(float(p[0]), float(p[1])) for p in pts],
            'half': float(half), 'lit': t.get('lit'), 'footway': t.get('footway')}


def _left_of(pts, offsets, q, along) -> bool:
    """Whether column ``q`` lies left of a way, seen along its mapped direction."""
    if len(pts) < 2:
        return False
    # The raster's projected distance may round slightly differently from a vertex offset.
    tolerance = 4 * math.ulp(along)
    i = min(bisect_left(offsets, along - tolerance, lo=1), len(pts) - 1)
    a, b = pts[i - 1], pts[i]
    dx, dz = b[0] - a[0], b[1] - a[1]
    if i < len(pts) - 1 and abs(along - offsets[i]) <= tolerance:
        # If the nearest point is an interior vertex, the column is on the outside
        # of the turn. Either individual segment's extension can put it on the wrong side.
        c = pts[i + 1]
        turn = dx * (c[1] - b[1]) - dz * (c[0] - b[0])
        if turn:
            return turn > 0
    return (q[0] + .5 - a[0]) * dz - (q[1] + .5 - a[1]) * dx > 0


def _kerb_claims(t: dict, pts, cells: dict, box) -> dict:
    """What one public road says about a kerb on each of its columns.

    @param cells: the way's ``line_cells`` map
    @param box: inclusive cell bounds including the evidence margin
    @returns: ``{(x, z): (beside, kerbed)}``: ``beside`` is False past the way's ends, ``kerbed`` is
        False on a side the way is tagged as having no sidewalk. The larger claim on a column wins,
        so a road running beside it outranks one that only overruns it, then a kerb outranks none.
    """
    from pavement_members import no_sidewalk

    left, right = no_sidewalk(t, True), no_sidewalk(t, False)
    # Reuse the raster's nearest point. Each nonzero segment spans an interval of offsets.
    pts = [p for i, p in enumerate(pts) if i == 0 or p != pts[i - 1]]
    offsets = [0.0]
    for a, b in zip(pts, pts[1:]):
        offsets.append(offsets[-1] + math.dist(a, b))
    length = offsets[-1]
    x0, z0, x1, z1 = box
    claims = {}
    for q, (_, along) in cells.items():
        x, z = q
        if x0 <= x <= x1 and z0 <= z <= z1:
            absent = left if left == right or _left_of(pts, offsets, q, along) else right
            claims[q] = (1e-6 < along < length - 1e-6, not absent)
    return claims


def is_open_area(tags: dict) -> bool:
    """True for the polygons ``OSMGround`` keeps whole, in ``water`` or ``open_paved``."""
    return bool(tags.get('natural') == 'water' or tags.get('highway') == 'pedestrian' or tags.get('area:highway'))


class OSMGround:
    """Vector map rasterised to one kind + priority per column, plus road/barrier extras."""

    def __init__(self, cell: tuple[int, int], feats: list | None = None, *, clip_areas: bool = False):
        """@param feats: the cell's ``load_osm`` rows, when already read
        @param clip_areas: keep ``water`` and ``open_paved`` to the cell and its margin too; by default
            they hold every column of each polygon touching the cell
        """
        self.cell = cell
        self._area_box = cellmath.bounds(cell, MARGIN) if clip_areas else None
        self.kind: dict = {}          # (x, z) -> kind from vector map
        self.pri: dict = {}
        self.feat: dict = {}          # (x, z) -> id of the mapped line (path/road) that put the kind there
        self._fid = 0
        self.road: set = set()        # public carriageway columns (kerb candidates)
        self.no_kerb: set = set()     # road columns on a side tagged as having no sidewalk: no inferred kerb (#793)
        self._kerb: dict = {}         # (x, z) -> the winning _kerb_claims claim
        self.marks: set = set()       # centre-line dash columns
        self.water: set = set()       # polygon natural=water only (pond candidates; #163)
        self.water_line: set = set()  # waterway line columns (streams); not pond candidates
        self.open_paved: set = set()  # pedestrian-area and area:highway columns (plaza / paved open ground)
        self.water_refs: dict = {}    # (x, z) -> 'w<way id>' for polygon water (#163)
        self.bridge: set = set()      # columns of every mapped bridge, tunnel and layer!=0 way (deck | tunnel)
        self.deck: set = set()        # columns under a mapped bridge or raised way: the ground below is ground's (#298)
        self.tunnel: set = set()      # columns over a mapped tunnel or underground way: the surface above is ground's
        self.steps: dict = {}         # (x, z) -> 'x' | 'z': ground-level highway=steps, the way's run axis (#294)
        self.hedge: set = set()
        self.wall: set = set()
        self.fence: set = set()
        self.soft: set = set()        # mapped surface car park columns: only a sharp registered aerial lawn overrides tarmac (#338)
        self.untagged_construction: set = set()  # landuse=construction dirt no surface tag chose: aerial paving shows (#733)
        self.parking_areas: list = []  # one column set per surface car park polygon (#336, bay lines)
        self.parking_aisles: list = []  # mapped service=parking_aisle centrelines; bay lines (#449) do not read them
        self.trees: list = []         # (x, z) natural=tree points
        self.tree_rows: list = []     # natural=tree_row polylines as [(x, z), ...] in MC (#157)
        self.furniture: list = []     # (x, z, kind) street furniture from Point features (#127)
        self.road_lines: list = []    # {'highway','points','half','lit','footway'} per mapped carriageway (#260)
        self.deck_road_lines: list = []   # the same per bridge or raised carriageway: lamp heights only (#719)
        self.path_lines: list = []    # same, per mapped path (footway, path, cycleway, pedestrian, ...)
        if feats is None:
            feats = load_osm(cell)
        self.n_features = len(feats)  # reporting for dry runs (#113); 0 is legitimate
        self._load(feats)

    def _put(self, cells, kind: str, pri: int, feat: int | None = None) -> None:
        x0, z0, x1, z1 = cellmath.bounds(self.cell, MARGIN)
        for q in cells:
            if x0 <= q[0] <= x1 and z0 <= q[1] <= z1 and pri >= self.pri.get(q, -1):
                self.kind[q], self.pri[q] = kind, pri
                self.untagged_construction.discard(q)
                if feat is None:
                    self.feat.pop(q, None)
                else:
                    self.feat[q] = feat

    @staticmethod
    def _widen_continuations(feats) -> list:
        """A road stretch takes the width of the same road carrying on from its end (#634).

        Ways of one road class that share an end node and the same ``ref`` (else ``name``) are one
        road: a short stretch tagged narrower than its neighbours, such as a bridge section, is
        drawn as wide as the widest of them. Only the width is changed, on a copy of the tags.
        Only a way up to ``MAX_CONTINUATION_LENGTH`` long is widened: the neighbour is only loaded
        when its shared node is near the cell, so a long way would otherwise change width at a cell edge.
        """
        def key(t):
            return (t.get('highway'), t.get('ref') or t.get('name')) if t.get('ref') or t.get('name') else None

        def end(p):
            return (round(float(p[0])), round(float(p[1])))

        roads = {}
        for i, (t, geom, g) in enumerate(feats):
            if geom == 'line' and road_class(t.get('highway')) in ROAD_CLASSES and key(t) and len(g) >= 2:
                for p in (g[0], g[-1]):
                    roads.setdefault((key(t), end(p)), []).append(i)
        out = list(feats)
        for i, (t, geom, g) in enumerate(feats):
            if geom != 'line' or road_class(t.get('highway')) not in ROAD_CLASSES or not key(t) or len(g) < 2:
                continue
            if sum(math.dist(a, b) for a, b in zip(g, g[1:])) > MAX_CONTINUATION_LENGTH:
                continue
            own = road_width(t)
            wide = max((road_width(feats[j][0]) for p in (g[0], g[-1])
                        for j in roads.get((key(t), end(p)), ()) if j != i), default=own)
            if wide > own:
                out[i] = ({**t, 'width': f'{wide:g}'}, geom, g)
        return out

    def _load(self, feats) -> None:
        from street_furniture import classify

        for t, geom, g in self._widen_continuations(feats):
            if geom == 'poly':
                self._poly(t, g)
            elif geom == 'line':
                self._line(t, g)
            elif geom == 'point':
                kind = classify(t)
                if kind:
                    self.furniture.append((int(math.floor(g[0])), int(math.floor(g[1])), kind))
                elif t.get('natural') == 'tree':
                    self.trees.append((int(math.floor(g[0])), int(math.floor(g[1]))))
            elif t.get('natural') == 'tree':
                self.trees.append((int(math.floor(g[0])), int(math.floor(g[1]))))
        self.no_kerb = {q for q, (_, kerbed) in self._kerb.items() if not kerbed}

    def _poly(self, t: dict, polys) -> None:
        box = cellmath.bounds(self.cell, MARGIN)     # _put and parking keep no more than this
        if t.get('natural') == 'water':
            cells = poly_cells(polys, self._area_box)
            self.water |= cells
            ref = water_way_ref(t)
            if ref:
                for q in cells:
                    self.water_refs[q] = ref
        elif t.get('highway') == 'pedestrian' or t.get('area:highway'):
            cells = poly_cells(polys, self._area_box)
            self.open_paved |= cells
            self._put(cells, SURFACE_KIND.get(t.get('surface'), 'paving'), PRI['pedestrian'])
        elif t.get('amenity') == 'parking' and t.get('parking') not in ('underground', 'multi-storey', 'rooftop'):
            # surface car park: tarmac (#338; a narrow exception to #158, which keeps land use out of ground paint)
            cs = poly_cells(polys, box)
            x0, z0, x1, z1 = box
            self.parking_areas.append({q for q in cs if x0 <= q[0] <= x1 and z0 <= q[1] <= z1})
            self._put(cs, 'tarmac', PRI['parking'])
            self.soft |= {q for q in cs if self.pri.get(q) == PRI['parking']}
        elif t.get('amenity') == 'bicycle_parking':
            self._put(poly_cells(polys, box), 'paving', PRI['pedestrian'])
        elif t.get('landuse') in ('grass', 'meadow', 'flowerbed', 'recreation_ground') or \
                t.get('leisure') in ('garden', 'park'):
            self._put(poly_cells(polys, box), 'grass', PRI['grass'])
        elif t.get('natural') in ('wood', 'scrub') or t.get('landuse') == 'forest':
            self._put(poly_cells(polys, box), 'grass', PRI['wood'])
        elif (floor := area_floor_kind(t)) is not None:
            # leisure pitch/playground/track; landuse construction/allotments;
            # natural wetland/grassland/shrubbery — surface=* / sport=* choose the floor (#158).
            cs = poly_cells(polys, box)
            self._put(cs, floor, area_floor_pri(t))
            if floor == 'dirt' and t.get('landuse') == 'construction' and not t.get('surface'):
                self.untagged_construction |= {q for q in cs if self.pri.get(q) == PRI['pitch']}
        if t.get('barrier') == 'hedge':
            for rings in polys:
                self.hedge |= set(line_cells(rings[0], 0.6))

    def _line(self, t: dict, pts) -> None:
        hw, b = road_class(t.get('highway')), t.get('barrier')
        if t.get('natural') == 'tree_row':
            # Keep the polyline in MC; trees_layer samples it into a crown sequence (#157).
            self.tree_rows.append([(float(p[0]), float(p[1])) for p in pts])
            return
        if t.get('waterway') in ('stream', 'river', 'canal', 'ditch'):
            if waterway_is_underground(t):
                return
            self.water_line |= set(line_cells(pts, 0.8))
            return
        if hw and (t.get('bridge') in ('yes', 'viaduct') or t.get('tunnel') == 'yes' or
                   t.get('layer', '0') not in ('0', '')):
            cells = set(line_cells(pts, max(1.5, road_width(t) / 2 if hw in ROAD_CLASSES else 1.5)))
            self.bridge |= cells
            if t.get('bridge') not in ('yes', 'viaduct') and (t.get('tunnel') == 'yes' or _tag_negative(t.get('layer'))):
                self.tunnel |= cells
            else:
                self.deck |= cells
                if hw in ROAD_CLASSES or hw in ('service', 'track'):
                    self.deck_road_lines.append(_way_line(t, pts, road_width(t) / 2))
            return
        if hw in ROAD_CLASSES or hw == 'service' or hw == 'track':
            half = road_width(t) / 2
            self.road_lines.append(_way_line(t, pts, half))
            if hw == 'service' and t.get('service') == 'parking_aisle':
                self.parking_aisles.append({'points': [(float(p[0]), float(p[1])) for p in pts], 'half': float(half)})
            cells = line_cells(pts, half)
            kind = SURFACE_KIND.get(t.get('surface'), 'tarmac')
            pri = PRI['service'] if hw in ('service', 'track') else PRI['road']
            self._put(cells, kind, pri)
            if hw in ROAD_CLASSES and kind == 'tarmac':
                self.road |= set(cells)
                for q, claim in _kerb_claims(t, pts, cells, cellmath.bounds(self.cell, MARGIN)).items():
                    self._kerb[q] = max(claim, self._kerb.get(q, claim))
                if half >= 3 and t.get('oneway') != 'yes':
                    self.marks |= centre_mark_cells(cells)
        elif hw in PATH_WIDTH:
            self.path_lines.append(_way_line(t, pts, PATH_WIDTH[hw] / 2))
            self._fid += 1
            self._put(line_cells(pts, PATH_WIDTH[hw] / 2),
                      SURFACE_KIND.get(t.get('surface'), 'tarmac' if hw == 'cycleway' else 'paving'), PRI['path'],
                      self._fid)
        elif hw == 'steps':
            # Outdoor steps at ground level: surfaced by the ground layer at lidar height (#294).
            # Bridge, tunnel and layer!=0 steps returned above, into .bridge (.deck / .tunnel).
            for a, b in zip(pts, pts[1:]):
                axis = 'x' if abs(b[0] - a[0]) >= abs(b[1] - a[1]) else 'z'
                for q in line_cells([a, b], STEPS_HALF_WIDTH):
                    self.steps.setdefault(q, axis)
        elif b == 'hedge':
            self.hedge |= set(line_cells(pts, 0.6))
        elif b in ('wall', 'retaining_wall'):
            self.wall |= set(line_cells(pts, 0.5))
        elif b in ('fence', 'railings', 'guard_rail'):
            self.fence |= set(line_cells(pts, 0.5))


# --- aerial ------------------------------------------------------------------------------
class RegRGB(tuple):
    """A colour sampled from a registered user aerial (3D render / screenshot), not the z19 mosaic.

    Same 0..1 RGB triple, but ``aerial_class`` reads it with the registered-source thresholds.
    """
    __slots__ = ()


def aerial_rgb(cell: tuple[int, int], margin: int = MARGIN) -> dict:
    """Colour (0..1) per column: registered user aerials where one covers it, else the z19 mosaic.

    The mosaic gives a 5x5 pixel mean; registered columns are RegRGB (see ``aerial_class``).
    """
    from aerial_coverage import sample_rgb
    from aerial_registered import sample_rgb as registered_sample_rgb
    x0, z0, x1, z1 = cellmath.bounds(cell, margin)
    pts = [(x, z) for x in range(x0, x1 + 1) for z in range(z0, z1 + 1)]
    out = sample_rgb(cell, margin=margin)
    # sharper, truer colour wins where it exists
    out.update({p: RegRGB(rgb) for p, rgb in registered_sample_rgb(pts).items()})
    return out


def hsv(rgb) -> tuple[float, float, float]:
    """(hue°, saturation, mean luminance) of a 0..1 RGB triple."""
    r, g, b = rgb
    mx, mn = max(rgb), min(rgb)
    d = mx - mn
    h = 0.0
    if d > 0:
        h = (((g - b) / d) % 6 if mx == r else (b - r) / d + 2 if mx == g else (r - g) / d + 4) * 60
    return h, (d / mx if mx else 0.0), (r + g + b) / 3


def _registered_class(h: float, s: float, lum: float) -> str:
    """Class of a registered user aerial colour (3D render: true colour, neutral paving, blue roofs).

    Calibrated on cell 47,-45 against the strip beside Building 2 and the promenade: lawn there is
    green (hue 80-165, s 0.24-0.36, lum 0.25-0.55, dark under shade) where the sun-bleached mosaic
    shows khaki, paving is neutral or cream (hue 15-60, s <= 0.12) and block paving is pink (hue <= 12 or >= 330; salmon s 0.25-0.30, pale s 0.09-0.14).
    Blue-violet colour is a leaning roof or its shadow (the ground is unseen), so it counts as shade.
    """
    if s >= 0.15 and 190 <= h <= 300:
        return 'shade'
    if s >= 0.17 and 31 <= h <= 170:
        return 'lawn'
    if s >= 0.20 and (h < 31 or h >= 330):
        return 'brick'
    if s >= 0.085 and (h >= 330 or h <= 12):              # pale pink block paving; cream/tan (hue 15-60) stays paving
        return 'brick'
    return 'light' if lum >= 0.45 else 'dark'


def aerial_class(rgb) -> str:
    """Colour → shade | lawn | brick | light | dark. A RegRGB (registered user aerial) uses its own thresholds.

    The aerial here is low-saturation and sun-bleached, so lawn is khaki, not green:
    hue (olive-yellow vs orange-red) separates lawn from brick paving, saturation separates
    both from neutral paving, and dark + saturated is shade or canopy (ground unseen).
    """
    h, s, lum = hsv(rgb)
    if isinstance(rgb, RegRGB):
        return _registered_class(h, s, lum)
    if lum < 0.50 and s >= 0.22:
        return 'shade'
    if s >= 0.13 and 31 <= h <= 110:
        return 'lawn'
    if s >= 0.14 and h < 31:
        return 'brick'
    return 'light' if lum >= 0.45 else 'dark'


HEDGE_HUE = (60.0, 170.0)   # yellow-green to green-cyan; building shadow reads blue-grey (hue 200-245)


def is_hedge_green(rgb) -> bool:
    """True when an aerial colour is dark *green* (hedge or shrub), not just dark and saturated.

    ``aerial_class`` calls any dark saturated colour ``shade``, which includes the blue-grey of
    building shadow on pavement (southampton 51,-37: hedges built in front of three shops from
    pixels at hue 207-222). A hedge candidate needs the hue as well.
    """
    return aerial_class(rgb) == 'shade' and HEDGE_HUE[0] <= hsv(rgb)[0] <= HEDGE_HUE[1]


# Pale warm mosaic colour: sun-lit concrete, gravel or rubble (#731). Hue at most, saturation from-to,
# luminance at least. Measured on concrete (cell 55,-26): read as lawn, hue 31-36, median saturation 0.16
# and luminance 0.77; read as brick, hue 20-31, medians 0.21 and 0.65. Sunlit lawn on the mosaic is greener
# (hue above 36) or darker; a parched straw lawn (cell 48,-40) measured hue 34-40, saturation 0.23-0.28,
# luminance 0.55-0.60, outside on saturation and luminance.
PALE_HUE, PALE_SAT, PALE_LUM = 36.0, (0.13, 0.22), 0.60
PALE_NEED = 4                           # pale warm columns in a column's 3x3, so one bright pixel is not ground


def pale_warm_columns(rgb: dict) -> set:
    """Columns whose mosaic colour reads as pale warm hard surface, not lawn or brick (#731).

    A column counts when its own hue is at most :data:`PALE_HUE` and at least :data:`PALE_NEED` columns
    of its 3x3 are pale warm. Registered aerials (``RegRGB``) never count. Says nothing about land use:
    the caller decides where the signal applies.

    @param rgb: ``{(x, z): 0..1 RGB}``
    @returns: the columns that count
    """
    warm = {q: c for q, c in rgb.items() if not isinstance(c, RegRGB) and hsv(c)[0] <= PALE_HUE}
    pale = set()
    for q, c in warm.items():
        _h, s, lum = hsv(c)
        if PALE_SAT[0] <= s <= PALE_SAT[1] and lum >= PALE_LUM:
            pale.add(q)
    return {(x, z) for x, z in warm
            if sum((x + a, z + b) in pale for a in (-1, 0, 1) for b in (-1, 0, 1)) >= PALE_NEED}


SHADE_HUE = (100.0, 200.0)   # bluish-green: greenery in shade on the z19 mosaic, at any saturation (#728)

# Brick colour with no vegetation around it is a yard, not a lawn (#758): lawn and gardens come with hedges,
# shrubs and trees. Vegetation is a mosaic hue in VEG_HUE that has at least VEG_SAT saturation, is dim, or
# is in SHADE_HUE: olive sunlit foliage starts near hue 45, above sun-lit concrete and straw, and canopy in
# shade turns bluish and weak. Only light neutral columns count as paving, so shade and dark water never do.
# A column is bare when at most BARE_VEG_SHARE of the columns within BARE_REACH are vegetation and at least
# BARE_PAVING_SHARE of those within BARE_PAVING_REACH are paving. Calibrated on one boatyard against four
# residential cells.
VEG_HUE, VEG_SAT = (45.0, SHADE_HUE[1]), 0.13
BARE_REACH, BARE_VEG_SHARE = 16, 0.02
BARE_PAVING_REACH, BARE_PAVING_SHARE = 8, 0.25
BARE_SEEN = 0.9                         # share of the vegetation window that must be sampled to judge it


def bare_surround_columns(rgb: dict, columns) -> set:
    """Columns of ``columns`` whose surroundings are hard standing with no vegetation (#758).

    Each window is a square of the given reach either side. A column is left out when less than
    :data:`BARE_SEEN` of its vegetation window is in ``rgb``: absent aerial is not absent vegetation.
    Registered aerial columns (``RegRGB``) are never candidates; as surroundings they are vegetation
    when they read lawn. Says nothing about land use or the column's own colour: the caller decides.

    @param rgb: ``{(x, z): 0..1 RGB}``, reaching :data:`BARE_REACH` beyond ``columns`` where the aerial allows
    @param columns: candidate ``(x, z)`` columns
    @returns: the columns that count
    """
    columns = [q for q in columns if q in rgb and not isinstance(rgb[q], RegRGB)]
    if not columns:
        return set()
    veg, paving = set(), set()
    for q, c in rgb.items():
        h, s, _lum = hsv(c)
        kind = aerial_class(c)
        if isinstance(c, RegRGB):
            green = kind == 'lawn'
        else:
            green = VEG_HUE[0] <= h <= VEG_HUE[1] and (s >= VEG_SAT or h >= SHADE_HUE[0] or kind == 'dark')
        if green:
            veg.add(q)
        elif kind == 'light':
            paving.add(q)

    def window(q, reach):
        return [(q[0] + a, q[1] + b) for a in range(-reach, reach + 1) for b in range(-reach, reach + 1)]

    out = set()
    for q in columns:
        near = window(q, BARE_PAVING_REACH)
        seen = [p for p in near if p in rgb]
        if sum(p in paving for p in seen) < BARE_PAVING_SHARE * len(seen):
            continue
        wide = window(q, BARE_REACH)
        seen = [p for p in wide if p in rgb]
        if len(seen) >= BARE_SEEN * len(wide) and sum(p in veg for p in seen) <= BARE_VEG_SHARE * len(seen):
            out.add(q)
    return out


def majority(grid: dict, free: set, passes: int = 2, need: int = 5) -> dict:
    """3×3 majority filter over ``free`` columns so single-pixel speckle does not become blocks."""
    cur = dict(grid)
    for _ in range(passes):
        new = {}
        for q in free:
            c = Counter(cur.get((q[0] + a, q[1] + b)) for a in (-1, 0, 1) for b in (-1, 0, 1))
            c.pop(None, None)
            k, n = c.most_common(1)[0] if c else (cur.get(q), 0)
            new[q] = k if n >= need else cur.get(q)
        cur.update(new)
    return cur


# --- reference manifest ---------------------------------------------------------------------
def cell_coverage(row: dict, tx: int, tz: int, size: int = 128) -> float:
    """Fraction of a coverage cell's area inside a manifest row's ``bbox_mc`` (0 when it has none).

    ``mc_tiles`` lists every tile a row merely touches, so a mosaic that clips a cell edge by a few rows still
    lists the cell. This is the test for "does this aerial actually show the cell".

    @param row: manifest row
    @param tx: cell X
    @param tz: cell Z
    @param size: cell size in blocks
    @returns: 0.0 to 1.0
    """
    b = row.get('bbox_mc')
    if not b:
        return 0.0
    x0, z0 = tx * size, tz * size
    w = min(b[2], x0 + size - 1) - max(b[0], x0) + 1
    h = min(b[3], z0 + size - 1) - max(b[1], z0) + 1
    return max(0, w) * max(0, h) / (size * size)


def references_for_cell(
    tx: int,
    tz: int,
    *,
    useful_only: bool = True,
) -> list[dict]:
    """Manifest rows whose ``mc_tiles`` overlap this coverage cell.

    @param tx: cell X
    @param tz: cell Z
    @param useful_only: omit ``useful=no`` rows
    @returns: matching manifest rows (may be empty)
    """
    tile = cellmath.mc_tile_for_cell(tx, tz)
    rows = load_manifest()
    out: list[dict] = []
    for r in rows:
        if useful_only and r.get('useful') == 'no':
            continue
        if tile not in (r.get('mc_tiles') or []):
            continue
        out.append(r)
    return out
