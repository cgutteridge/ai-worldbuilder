"""Synthetic station fixture for tests (#605). Not a test module.

Two through tracks along z=0 and z=4 on flat ground at Y 30, a platform each side, a station building
behind the north platform with the station node inside it, and a footbridge network over the tracks: a
level deck at x=80 from the north platform to the south one, and a stair down from each deck end along
its platform.
"""
from __future__ import annotations

import numpy as np

import station_evidence as ev

GROUND_Y = 30


def way(osm_id, points, **tags):
    return {'osm_id': str(osm_id), 'tags': tags, 'points': [tuple(p) for p in points]}


def ring(x0, z0, x1, z1):
    return [(x0, z0), (x1, z0), (x1, z1), (x0, z1), (x0, z0)]


def ground(x0=-150, z0=-120, width=600, depth=240, y=GROUND_Y, hill=None):
    terrain = np.full((width, depth), y, dtype=np.int16)
    if hill is not None:
        for i in range(width):
            terrain[i, :] = hill(x0 + i)
    return {'x0': x0, 'z0': z0, 'terrain': terrain, 'h': terrain.copy(),
            'kind': np.zeros((width, depth), dtype=np.int16), 'have': np.ones((width, depth), dtype=bool)}


TRACKS = [way(1, [(0, 0), (200, 0)], railway='rail'), way(2, [(0, 4), (200, 4)], railway='rail')]
PLATFORMS = [way(11, ring(60, -6, 140, -3), railway='platform', public_transport='platform'),
             way(12, ring(60, 7, 140, 11), railway='platform', public_transport='platform')]
BUILDING = way(21, ring(100, -16, 115, -6), building='train_station', name='Fixture Halt')
STATION_NODE = {'osm_id': '31', 'tags': {'railway': 'station', 'name': 'Fixture Halt'}, 'at': (107, -12)}
BRIDGE = [way(41, [(80, -5), (80, 9)], highway='footway', bridge='yes', layer='1'),
          way(42, [(80, -5), (68, -5)], highway='steps', bridge='yes', layer='1'),
          way(43, [(80, 9), (92, 9)], highway='steps', bridge='yes', layer='1')]
ROAD_AWAY = way(51, [(300, -40), (300, 40)], highway='primary')


def station_ways(bridge=True):
    return TRACKS + PLATFORMS + [BUILDING, ROAD_AWAY] + (BRIDGE if bridge else [])


def candidate(bridge=True):
    (cand,) = ev.group_stations(station_ways(bridge), [STATION_NODE], cell_size=128)
    return cand


def save_railway(root, station=None, terrain=None):
    """Save a synthetic planned railway covering the station, including rails under its bridge."""
    import json
    from pathlib import Path
    import station_plan
    import railway_feature
    station = candidate() if station is None else station
    doc = station_plan.plan_station(station, ground() if terrain is None else terrain)
    spec = {'kind': 'railway', 'name': railway_feature.feature_name(station['cell']),
            'cell': list(station['cell']), 'plans': doc['tracks']['plans']}
    railway_feature.load_spec_dict(spec)
    target = Path(root) / 'site' / 'builds' / (spec['name'] + '.json')
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(spec))
    return spec
