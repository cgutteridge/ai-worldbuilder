"""Cached-map station proposals for the cell registry; no world or planner calls."""
from __future__ import annotations

import json
import math
from pathlib import Path

from feature_kinds import member_refs
from osm_footprints import osm_tags
from railway_evidence import read_wgs84_features
from station_evidence import group_stations
from vector_map_clips import memo_over_clips
from world_frame import load_frame, wgs84_batch_to_mc, wgs84_to_mc


def proposals_from_evidence(ways, points=(), *, ground=None, cell_size=None):
    """Group stations and distinguish owned way claims from all source evidence refs."""
    out = group_stations(ways, points, ground=ground, cell_size=cell_size)
    for item in out:
        item['evidence_refs'] = item['refs']
        item['refs'] = item['claims'] = sorted(member_refs(item))
        if not item['platforms']:
            item['refusal'] = (f"{item['label']}: no railway platform evidence; "
                               'extract railway platform areas and nearby tracks before proposing the station')
    return out


def proposal(cell, reg, *, source=None, frame=None, ground=None):
    """Read complete cached ways/nodes, deduplicate clips, then select touching stations.

    Polygon exteriors supply station buildings and platform areas. Full ways are
    combined before grouping so a station keeps the same identity across cells.
    Explicit ``source`` and ``frame`` are the synthetic fixture seam.
    The cell-independent grouping is reused within a process while the clips are unchanged.
    """
    if source is None:
        from vector_map_clips import vector_map_clip_root
        try:
            sources = sorted(vector_map_clip_root(reg.root).glob('*/*.geojson'))
        except FileNotFoundError:
            return []
    else:
        sources = [Path(source)]
    if not sources:
        return []
    frame = frame or load_frame(Path(reg.root) / 'config/world-frame.json')

    def touches(item):
        return list(cell) in item['cells'] or list(cell) == item['home']

    if ground is not None:
        return [item for item in _from_clips(sources, frame, ground) if touches(item)]
    return memo_over_clips('station', sources, frame, lambda: _from_clips(sources, frame, None), touches)


def _from_clips(sources, frame, ground):
    """Every station in the clips, for all cells."""
    ways, nodes = {}, {}
    for path in sources:
        for feat in read_wgs84_features(path):
            tags = osm_tags(feat.get('properties') or {})
            ident = str(tags.get('osm_id') or tags.get('osm_way_id') or '')
            if not ident:
                continue
            geom = feat.get('geometry') or {}
            kind, coords = geom.get('type'), geom.get('coordinates') or []
            if kind == 'Point' and len(coords) >= 2:
                node = {'osm_id': ident, 'tags': tags, 'at': list(wgs84_to_mc(coords[1], coords[0], frame))}
                if ident not in nodes or json.dumps(node, sort_keys=True) > json.dumps(nodes[ident], sort_keys=True):
                    nodes[ident] = node
                continue
            if kind == 'LineString':
                parts = [coords]
            elif kind == 'MultiLineString':
                parts = coords
            elif kind == 'Polygon':
                parts = coords[:1]
            elif kind == 'MultiPolygon':
                parts = [polygon[0] for polygon in coords if polygon]
            else:
                continue
            for i, part in enumerate(parts):
                if len(part) < 2:
                    continue
                key = ident if len(parts) == 1 else f'{ident}#{i}'
                way = {'osm_id': key, 'tags': tags,
                       'points': wgs84_batch_to_mc([(c[1], c[0]) for c in part], frame)}
                def rank(row):
                    return (sum(math.dist(a, b) for a, b in zip(row['points'], row['points'][1:])),
                            json.dumps(row, sort_keys=True))
                if key not in ways or rank(way) > rank(ways[key]):
                    ways[key] = way
    return proposals_from_evidence(list(ways.values()), list(nodes.values()), ground=ground)
