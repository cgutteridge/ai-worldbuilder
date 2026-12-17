"""Station candidates: the station, its platforms, buildings, tracks and bridges as one group (#605).

A footbridge planned on its own (trial #599, St Denys) left no rails under its span and took no
account of the platforms its stairs land on or the station building beside them. A station is
planned as one combined feature, the way a parade of shops is one combined plan. This module only
groups the evidence; :mod:`station_plan` plans it and :mod:`station_feature` builds it. Nothing
here places blocks, reads the live world or makes a design choice.

**Inputs.** ``ways`` are ``{'osm_id', 'tags', 'points'}`` entries in Minecraft x, z: railway
lines, roads and paths (bridges included), platforms and station buildings. A closed way (first
point equal to the last, four points or more) is an area. ``points`` are map nodes
``{'osm_id', 'tags', 'at'}``. ``ground`` is the lidar mosaic :mod:`structure_evidence` reads
for deck heights (optional).

**What belongs to a station.**

* *Seeds*: a node tagged ``railway=station`` or ``halt`` (or ``public_transport=station``), a way
  tagged ``building=train_station`` or ``railway=station``. Seeds within :data:`SEED_MERGE` of each
  other are one station (the node usually sits inside or beside the building).
* *Platforms*: ``railway=platform``, or ``public_transport=platform`` not tagged for buses or trams.
  A platform belongs to a station within :data:`STATION_RADIUS` of a seed, or within
  :data:`PLATFORM_GAP` of a platform that belongs. A platform with no track within
  :data:`PLATFORM_TRACK_GAP` is not a rail platform: it is listed in ``skipped`` with that reason.
  Platforms with no seed near them still make a station (an unmapped station node is common).
* *Tracks*: ``railway=rail`` ways within :data:`PLATFORM_TRACK_GAP` of a platform. Each platform
  records the nearest one it faces.
* *Bridges*: a structure complex (:func:`structure_evidence.connected_complexes`) joins when a member
  crosses a station track within :data:`BRIDGE_REACH` of a platform, or a member end lies within
  :data:`BRIDGE_REACH` of a platform or station building. The complex stays whole: the station
  composes it, it does not cut it up (task 601 owns complexes). A complex that carries rail is
  never a station member: it needs its line's abutments, which a structure feature records.
* *Buildings*: the station buildings among the seeds. Other buildings are not station members.

Each candidate is named ``station_<tx>_<tz>_<n>``: home is the cell of the platforms' mean point
(the seeds' when there are no platforms), numbered per home in member-id order.
"""
from __future__ import annotations

import math

import cellmath
import structure_evidence as se
from crossing_feature import feature_name

KIND = 'station'
# Seeds this close are one station: the station node beside or inside its building.
SEED_MERGE = 100.0
# A platform this close to a seed belongs to its station.
STATION_RADIUS = 200.0
# A platform this close to a station platform belongs to the same station.
PLATFORM_GAP = 30.0
# A rail platform has a track this close; the tracks this close to a platform are the station's.
PLATFORM_TRACK_GAP = 8.0
# A bridge crossing or end this close to a platform (or an end this close to the building) joins.
BRIDGE_REACH = 12.0
_NOT_RAIL = ('bus', 'tram', 'trolleybus', 'share_taxi')


def is_closed(points) -> bool:
    """Whether a way is a closed ring (an area)."""
    pts = [tuple(p) for p in points]
    return len(pts) >= 4 and pts[0] == pts[-1]


def is_seed_point(tags: dict) -> bool:
    """A station or halt node."""
    return tags.get('railway') in ('station', 'halt') or (
        tags.get('public_transport') == 'station' and tags.get('train') != 'no')


def is_station_building(tags: dict) -> bool:
    """A station building or a station area way."""
    return tags.get('building') == 'train_station' or tags.get('railway') == 'station'


def is_platform(tags: dict) -> bool:
    """A railway platform way (bus and tram platforms are not)."""
    if tags.get('railway') == 'platform':
        return True
    return (tags.get('public_transport') == 'platform' and tags.get('highway') != 'bus_stop'
            and not any(tags.get(k) == 'yes' for k in _NOT_RAIL))


def is_track(tags: dict) -> bool:
    """A railway line (through or service track)."""
    return tags.get('railway') == 'rail'


# ---------------------------------------------------------------- geometry


def _seg_dist(p, a, b) -> float:
    ax, az = a
    bx, bz = b
    dx, dz = bx - ax, bz - az
    n = dx * dx + dz * dz
    t = 0.0 if n == 0 else max(0.0, min(1.0, ((p[0] - ax) * dx + (p[1] - az) * dz) / n))
    return math.dist(p, (ax + t * dx, az + t * dz))


def _segs(points):
    pts = [tuple(p) for p in points]
    return list(zip(pts, pts[1:])) if len(pts) > 1 else [(pts[0], pts[0])]


def _cross(a, b, c, d) -> bool:
    def side(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
    s1, s2, s3, s4 = side(a, b, c), side(a, b, d), side(c, d, a), side(c, d, b)
    return s1 * s2 < 0 and s3 * s4 < 0


def inside(p, ring) -> bool:
    """Whether a point lies inside a closed ring (even-odd rule)."""
    pts = [tuple(q) for q in ring]
    hit = False
    for (ax, az), (bx, bz) in zip(pts, pts[1:]):
        if (az > p[1]) != (bz > p[1]):
            x = ax + (p[1] - az) * (bx - ax) / (bz - az)
            if p[0] < x:
                hit = not hit
    return hit


def distance(a, b) -> float:
    """Least distance between two geometries (points, polylines or rings); 0 when they meet."""
    sa, sb = _segs(a), _segs(b)
    for p, q in sa:
        for r, s in sb:
            if _cross(p, q, r, s):
                return 0.0
    if is_closed(a) and any(inside(p, a) for p in b):
        return 0.0
    if is_closed(b) and any(inside(p, b) for p in a):
        return 0.0
    best = min(_seg_dist(p, r, s) for p in (tuple(q) for q in a) for r, s in sb)
    return min(best, min(_seg_dist(p, r, s) for p in (tuple(q) for q in b) for r, s in sa))


def area_columns(points, half_width: float = 2.0) -> set:
    """Columns a platform or building covers: those whose centre is inside a ring, or a line widened.

    A ring too thin to hold a column centre falls back to the columns along its edge.
    """
    from ground_sources import line_cells
    pts = [tuple(p) for p in points]
    if not is_closed(pts):
        return set(line_cells(pts, half_width))
    cols = set()
    xs, zs = [p[0] for p in pts], [p[1] for p in pts]
    for x in range(math.floor(min(xs)), math.ceil(max(xs)) + 1):
        for z in range(math.floor(min(zs)), math.ceil(max(zs)) + 1):
            if inside((x + 0.5, z + 0.5), pts):
                cols.add((x, z))
    return cols or set(line_cells(pts, 0.5))


# ---------------------------------------------------------------- grouping


def _key(osm_id) -> tuple:
    base = str(osm_id).split('#')[0]
    return (not base.isdigit(), int(base) if base.isdigit() else 0, str(osm_id))


def _union(n: int, edges) -> list:
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for a, b in edges:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)
    groups: dict = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)
    return sorted(groups.values())


def _way(w) -> dict:
    return {'osm_id': str(w['osm_id']), 'tags': dict(w.get('tags') or {}),
            'points': [list(p) for p in w['points']]}


def group_stations(ways, points=(), *, ground=None, cell_size=None) -> list:
    """Station candidates from map ways and nodes; see the module docstring for the rules.

    @param ways: ``{'osm_id', 'tags', 'points'}`` in Minecraft x, z
    @param points: ``{'osm_id', 'tags', 'at'}`` map nodes
    @param ground: lidar mosaic for deck heights, or None (every deck height unknown)
    @param cell_size: coverage-grid size, or cellmath's configured size
    @returns: candidates (see :func:`candidate`), ordered by name
    """
    ways = [w for w in ways if len(w.get('points') or ()) >= 2]
    tracks = sorted((w for w in ways if is_track(w.get('tags') or {})), key=lambda w: _key(w['osm_id']))
    seeds = [('node', p, [tuple(p['at'])]) for p in points if is_seed_point(p.get('tags') or {})]
    seeds += [('way', w, [tuple(q) for q in w['points']]) for w in ways
              if is_station_building(w.get('tags') or {})]
    seeds.sort(key=lambda s: (s[0], _key(s[1]['osm_id'])))
    skipped, platforms = [], []
    for w in sorted((w for w in ways if is_platform(w.get('tags') or {})), key=lambda w: _key(w['osm_id'])):
        geom = [tuple(q) for q in w['points']]
        near = sorted(((distance(geom, t['points']), _key(t['osm_id']), t) for t in tracks),
                      key=lambda r: r[:2])
        if not near or near[0][0] > PLATFORM_TRACK_GAP:
            skipped.append({'osm_id': str(w['osm_id']), 'why': f'no railway track within {PLATFORM_TRACK_GAP:g} '
                                                               'blocks: not a rail platform'})
            continue
        platforms.append((w, geom, [t for d, _k, t in near if d <= PLATFORM_TRACK_GAP], near[0][2]))
    items = [('seed', s[1], s[2]) for s in seeds] + [('platform', p[0], p[1]) for p in platforms]
    edges = []
    for i, a in enumerate(items):
        for j in range(i + 1, len(items)):
            b = items[j]
            limit = {('seed', 'seed'): SEED_MERGE, ('platform', 'platform'): PLATFORM_GAP}.get(
                (a[0], b[0]), STATION_RADIUS)
            if distance(a[2], b[2]) <= limit:
                edges.append((i, j))
    complexes = se.connected_complexes(se.build_structures(ways, ground, cell_size=cell_size))
    found = []
    for group in _union(len(items), edges):
        found.append(_candidate([items[i] for i in group], platforms, complexes, cell_size))
    counts: dict = {}
    out = []
    for cand in sorted(found, key=lambda c: (tuple(c['home']), c['first'])):
        home = tuple(cand['home'])
        counts[home] = counts.get(home, 0) + 1
        cand['n'] = counts[home]
        cand['name'] = cand['id'] = feature_name(KIND, home, cand['n'])
        cand['cell'] = list(home)
        del cand['first']
        cand['skipped'] = [s for s in skipped if any(
            distance([tuple(q) for q in w['points']], c) <= STATION_RADIUS
            for w in ways if str(w['osm_id']) == s['osm_id'] for c in _anchor_geoms(cand))]
        out.append(cand)
    return sorted(out, key=lambda c: c['name'])


def _anchor_geoms(cand) -> list:
    geoms = [[tuple(p['at'])] for p in cand['stations']]
    geoms += [[tuple(q) for q in m['points']] for m in cand['buildings'] + cand['platforms']]
    return geoms


def _candidate(members, platforms, complexes, cell_size) -> dict:
    by_id = {str(p[0]['osm_id']): p for p in platforms}
    nodes = [m[1] for m in members if m[0] == 'seed' and 'at' in m[1]]
    buildings = [m[1] for m in members if m[0] == 'seed' and 'points' in m[1]]
    plats = [by_id[str(m[1]['osm_id'])] for m in members if m[0] == 'platform']
    tracks: dict = {}
    for _w, _g, near, _first in plats:
        for t in near:
            tracks[str(t['osm_id'])] = t
    track_ids = set(tracks)
    plat_geoms = [g for _w, g, _n, _f in plats]
    anchor_geoms = plat_geoms + [[tuple(q) for q in b['points']] for b in buildings]
    bridges = []
    for cx in complexes:
        if any(st.carrier == 'rail' for st in cx):
            continue  # a rail bridge needs its line's abutments: a structure feature builds it
        joins = False
        for st in cx:
            ends = [[tuple(st.start)], [tuple(st.end)]]
            if any(distance(e, g) <= BRIDGE_REACH for e in ends for g in anchor_geoms):
                joins = True
            elif any(c.osm_id in track_ids and any(distance([tuple(c.at)], g) <= BRIDGE_REACH
                                                   for g in plat_geoms) for c in st.crosses):
                joins = True
            if joins:
                break
        if joins:
            bridges.append(cx)
    if plat_geoms:
        pts = [p for g in plat_geoms for p in g]
    else:
        pts = [p for g in ([[tuple(n['at'])] for n in nodes] + [[tuple(q) for q in b['points']]
                                                               for b in buildings]) for p in g]
    mx, mz = sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)
    home = cellmath.cell_of(math.floor(mx), math.floor(mz), size=cell_size)
    structures = [{'structure': se.to_dict(s)} for cx in bridges for s in cx]
    label = next((n['tags'].get('name') for n in nodes if n.get('tags', {}).get('name')), None) or next(
        (b['tags'].get('name') for b in buildings if b.get('tags', {}).get('name')), None)
    cells = set()
    for g in anchor_geoms:
        cells.update(cellmath.cell_of(math.floor(x), math.floor(z), size=cell_size) for x, z in g)
    for row in structures:
        cells.update(tuple(c) for c in row['structure']['cells'])
    ids = [str(m[1]['osm_id']) for m in members]
    return {
        'kind': KIND, 'home': list(home), 'first': min(_key(i) for i in ids),
        'label': (label or 'station') + f' ({len(plats)} platform(s), {len(bridges)} bridge complex(es))',
        'cells': [list(c) for c in sorted(cells)],
        'stations': [{'osm_id': str(n['osm_id']), 'tags': dict(n.get('tags') or {}), 'at': list(n['at'])}
                     for n in nodes],
        'buildings': [dict(_way(b), id='building-' + str(b['osm_id'])) for b in buildings],
        'platforms': [dict(_way(w), id='platform-' + str(w['osm_id']), area=is_closed(g),
                           track=str(first['osm_id'])) for w, g, _n, first in plats],
        'tracks': [_way(tracks[k]) for k in sorted(tracks, key=_key)],
        'structures': structures,
        'refs': sorted({f"osm:node/{n['osm_id']}" for n in nodes} | {f'osm:way/{i}' for i in ids if i not in
                                                                    {str(n['osm_id']) for n in nodes}}
                       | {f'osm:way/{k}' for k in tracks} | {f"osm:way/{r['structure']['osm_id']}"
                                                            for r in structures}),
    }
