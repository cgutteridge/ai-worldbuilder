"""Offline building street-frame planning, sharing fascia geometry (#522).

Inputs are supplied footprint cells, front evidence, positioned rows and a coordinate
converter. This module never lists, downloads, reads photos, asks a model or writes.
Selected frames are proposals: target coverage and occlusion remain unknown.
"""
from __future__ import annotations

import math

KARTAVIEW_FOV = 70.0          # assumed, not measured calibration
KARTAVIEW_RANGE_M = (6.0, 38.0)
STANDOFF_M = 12.0
COMPASS = {'N': (0.0, -1.0), 'S': (0.0, 1.0), 'E': (1.0, 0.0), 'W': (-1.0, 0.0)}


class BlankFrame(ValueError):
    """A fetched picture shows no place: the frame is unavailable and has no camera."""


def target(cells, front=None, street=None) -> dict | None:
    """Where the footprint is and which way it faces, in block coordinates.

    @returns: ``{x, z, fx, fz, half_width, depth}`` (``fx, fz`` the unit vector from the footprint towards the
        street), or None when the building has no front
    """
    if not cells:
        return None
    cx = sum(x + 0.5 for x, _z in cells) / len(cells)
    cz = sum(z + 0.5 for _x, z in cells) / len(cells)
    if street:
        dx, dz = street[0] - cx, street[1] - cz
        norm = math.hypot(dx, dz)
        vec = (dx / norm, dz / norm) if norm > 1e-6 else None
    else:
        vec = COMPASS.get(front or '')
    if vec is None:
        return None
    along = [(x + 0.5 - cx) * vec[0] + (z + 0.5 - cz) * vec[1] for x, z in cells]
    across = [-(x + 0.5 - cx) * vec[1] + (z + 0.5 - cz) * vec[0] for x, z in cells]
    return {'x': cx, 'z': cz, 'fx': vec[0], 'fz': vec[1],
            'half_width': (max(across) - min(across)) / 2 + 0.5, 'depth': max(along) + 0.5}


def bearing(from_x: float, from_z: float, to_x: float, to_z: float) -> float:
    """Compass bearing in degrees (0 = north = -Z, clockwise)."""
    return math.degrees(math.atan2(to_x - from_x, -(to_z - from_z))) % 360


def aim_yaw(camera_mc, tgt: dict) -> int | None:
    """Whole-degree yaw from a real camera to a target.

    @param camera_mc: (x, z) of the panorama
    @param tgt: target with x and z
    @returns: yaw, or None when the camera stands on the target and no direction exists
    """
    if math.dist(camera_mc, (tgt['x'], tgt['z'])) < 1:
        return None
    return round(bearing(*camera_mc, tgt['x'], tgt['z'])) % 360


def _wrap(angle: float) -> float:
    return (angle + 180) % 360 - 180


def crop_share(offset_deg: float, half_angle_deg: float, fov_deg: float) -> tuple[float, float] | None:
    """Left and right share of a rectilinear frame covering ``offset +- half_angle``; None when off-frame."""
    half_fov = fov_deg / 2
    lo, hi = offset_deg - half_angle_deg, offset_deg + half_angle_deg
    if lo <= -half_fov or hi >= half_fov:
        return None
    scale = 2 * math.tan(math.radians(half_fov))

    def share(deg):
        return 0.5 + math.tan(math.radians(deg)) / scale
    return round(share(lo), 4), round(share(hi), 4)


def match_plot_edges(frames, edges) -> dict:
    """Match supplied actual camera positions/yaws to street-facing plot columns.

    Edges supply id, cells and interior_mc (a point inside the plot). Positions
    are column centres in MC coordinates. Requested aim_mc/x/z are deliberately
    ignored: Street View snaps to an unknown panorama. Matches are geometric
    proposals, including partial edges, never image reads or occlusion checks.
    The shared picker range and assumed FOV apply unless a frame supplies fov.
    """
    edges = list(edges)
    matches = {edge['id']: [] for edge in edges}
    unmatched = []
    for frame in frames:
        fid = frame['id']
        camera = frame.get('camera_mc')
        yaw = frame.get('yaw')
        reason = 'panorama position unavailable' if camera is None else (
            'frame yaw unavailable' if yaw is None else '')
        if camera is None and frame.get('position_reason'):
            reason += f": {frame['position_reason']}"
        if reason:
            unmatched.append({'id': fid, 'reason': reason})
            continue
        cx, cz = camera
        hit = False
        for edge in edges:
            ix, iz = edge['interior_mc']
            for x, z in edge['cells']:
                x, z = x + .5, z + .5
                distance = math.hypot(x - cx, z - cz)
                if not 0 < distance <= KARTAVIEW_RANGE_M[1]:
                    continue
                if (cx - x) * (ix - x) + (cz - z) * (iz - z) >= 0:
                    continue                    # camera is inside/behind this plot edge
                offset = _wrap(bearing(cx, cz, x, z) - float(yaw))
                if abs(offset) <= float(frame.get('fov') or KARTAVIEW_FOV) / 2:
                    matches[edge['id']].append(fid)
                    hit = True
                    break
        if not hit:
            unmatched.append({'id': fid, 'reason': 'faces no plot edge within picker range/FOV'})
    return {'matched_frames': {key: sorted(set(ids)) for key, ids in matches.items()},
            'unmatched_frames': unmatched, 'occlusion': None}


def positioned_candidates(tgt: dict, rows, *, limit: int = 3) -> list[dict]:
    """Rank supplied rows using fascia distance/FOV rules and 4 m separation.

    Rows carry id, mc, heading and optionally fileurlProc; absent URLs remain
    unknown. No provider metadata is queried. The returned crop is a derivative
    target hint, never proof of coverage or an instruction to crop the original.
    """
    if limit < 1:
        raise ValueError('candidate limit must be positive')
    scored = []
    for row in rows:
        cam_x, cam_z = row['mc']
        dist = math.hypot(cam_x - tgt['x'], cam_z - tgt['z'])
        if not KARTAVIEW_RANGE_M[0] <= dist <= KARTAVIEW_RANGE_M[1]:
            continue
        if (cam_x - tgt['x']) * tgt['fx'] + (cam_z - tgt['z']) * tgt['fz'] <= tgt['depth']:
            continue                                     # the camera is not on the street side of the shop
        heading = float(row.get('heading') or 0)
        offset = _wrap(bearing(cam_x, cam_z, tgt['x'], tgt['z']) - heading)
        half = math.degrees(math.atan2(tgt['half_width'] * 1.4, dist)) + 4
        crop = crop_share(offset, half, KARTAVIEW_FOV)
        if crop is None:
            continue
        scored.append((dist + 0.4 * abs(offset), str(row['id']), row, crop))
    frames, used = [], []
    for score, rid, row, crop in sorted(scored, key=lambda s: s[:2]):
        if any(math.hypot(row['mc'][0] - ux, row['mc'][1] - uz) < 4 for ux, uz in used):
            continue
        frames.append({'id': f'kartaview-{rid}', 'source': 'kartaview',
                       'url': row.get('fileurlProc'), 'mc': row['mc'], 'row': row,
                       'crop': crop, 'score': score, 'coverage': None, 'occlusion': None})
        used.append(row['mc'])
        if len(frames) == limit:
            break
    return frames


def streetview_aims(tgt: dict) -> list[dict]:
    """Two requested aim points; nearest-pano snapping leaves camera positions unknown."""
    aims = []
    side = (-tgt['fz'], tgt['fx'])
    for slide in (0.0, 9.0):
        cam_x = tgt['x'] + tgt['fx'] * (tgt['depth'] + STANDOFF_M) + side[0] * slide
        cam_z = tgt['z'] + tgt['fz'] * (tgt['depth'] + STANDOFF_M) + side[1] * slide
        yaw = round(bearing(cam_x, cam_z, tgt['x'], tgt['z']))
        aims.append({'id': f'streetview-{round(cam_x)}_{round(cam_z)}-y{yaw}',
                     'source': 'google-streetview', 'aim_mc': (cam_x, cam_z), 'yaw': yaw,
                     'camera_mc': None, 'coverage': None, 'occlusion': None})
    return aims


def streetview_candidates(tgt: dict, *, to_latlon) -> list[dict]:
    """Add provider URLs using a supplied converter, normally world_frame.mc_to_wgs84.

    Supply an explicit WorldFrame via the converter for planning without reading
    active-world configuration. URL generation performs no request.
    """
    import streetview_sample as sv
    frames = streetview_aims(tgt)
    for frame in frames:
        lat, lon = to_latlon(*frame['aim_mc'])
        frame.update(lat=lat, lon=lon, url=sv.frame_url(lat, lon, frame['yaw']))
    return frames


def plan(cells, *, source: str, to_latlon=None, front=None, street=None,
         positioned_rows=(), ambiguous_front: str | None = None,
         disputed_detail: str | None = None) -> dict:
    """Plan one uncropped exterior primary, plus an extra for a named dispute.

    source is explicit: kartaview or google-streetview; no automatic fallback.
    street overrides a cardinal front, as for fascia. ambiguous_front names an
    unresolved front (corner/courtyard, for example), withholding selection even
    if a geometric street proposal exists. Neither front source proves identity.
    to_latlon is required for Street View; positioned rows need no conversion.
    Candidates are alternatives, not acquisition authorization or confirmed images.
    """
    if source not in ('kartaview', 'google-streetview'):
        raise ValueError('source must be kartaview or google-streetview')
    if disputed_detail is not None and not disputed_detail.strip():
        raise ValueError('extra frame needs a named disputed detail')
    if ambiguous_front is not None and not ambiguous_front.strip():
        raise ValueError('ambiguous front needs a reason')
    tgt = target(cells, front, street) if not ambiguous_front else None
    front_source = 'street' if street else ('cardinal' if front in COMPASS else None)
    result = {'source': source, 'target': tgt,
              'front': {'source': front_source, 'status': 'ambiguous' if ambiguous_front else
                        ('proposed' if tgt else 'absent'), 'reason': ambiguous_front,
                        'street': street, 'cardinal': front},
              'candidates': [], 'selected': [], 'coverage': None, 'occlusion': None}
    if tgt is None:
        return result
    if source == 'google-streetview':
        if to_latlon is None:
            raise ValueError('Street View planning needs an explicit coordinate converter')
        frames = streetview_candidates(tgt, to_latlon=to_latlon)
    else:
        frames = positioned_candidates(tgt, positioned_rows)
    result['candidates'] = frames
    for index, frame in enumerate(frames[:2 if disputed_detail else 1]):
        result['selected'].append({**frame, 'target_crop': frame.get('crop'), 'crop': None,
                                   'role': 'primary' if index == 0 else 'extra',
                                   'reason': 'full exterior primary' if index == 0 else disputed_detail})
    return result
