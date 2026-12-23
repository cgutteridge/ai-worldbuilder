"""Keyless lookup of the real panorama behind a Street View aim point.

The thumbnail URL returns image bytes only and snaps to an unknown panorama. This
module asks the undocumented lookup used by the ``streetlevel`` library for the
nearest official panorama's id and position. It needs no key, is not a supported
Google service and may stop working. Every failure becomes a stated
``position_reason``; a camera position is never inferred from the requested aim.
Keep requests few (ToS); each batch is planned and logged like an image download.
"""
from __future__ import annotations

import http.client
import io
import json
import urllib.request
from pathlib import Path

from PIL import Image, ImageChops, ImageStat

from imagery_download import download_plan
from world_frame import wgs84_to_mc

LOOKUP_URL = ('https://maps.googleapis.com/$rpc/google.internal.maps.mapsjs.v1.'
              'MapsJsInternalService/SingleImageSearch')
HDR = {'Referer': 'https://www.google.com/', 'User-Agent': 'Mozilla/5.0',
       'Content-Type': 'application/json+protobuf'}
RADIUS_M = 100
NO_PANORAMA = 5
INDEX = 'positions.json'
# Mean grey-level difference (0-255). The same panorama re-encoded stays near 0;
# different panoramas along one street measured above 30.
SAME_IMAGE_MAX = 5.0
# The service answers "no imagery" with a uniform black frame, which shows no place.
BLANK_STDDEV_MAX = 2.0
# A truncated response is an HTTPException, not an OSError.
FETCH_ERRORS = (OSError, http.client.HTTPException)


class PanoUnavailable(ValueError):
    """The lookup answered, but supplied no usable panorama position."""


def request_body(lat: float, lon: float, radius: int = RADIUS_M) -> bytes:
    """Encode a nearest-official-panorama request.

    @param lat: latitude
    @param lon: longitude
    @param radius: search radius in metres
    @returns: JSON request body
    """
    official = 2
    return json.dumps([
        ['apiv3', None, None, None, 'US'], [[None, None, lat, lon], radius],
        [None, ['en', 'GB'], None, None, None, None, None, None, [2], None,
         [[[official, True, 2]]]],
        [[1, 2, 3, 4, 6, 8, 12], None, None, None, [], []]]).encode()


def parse_lookup(raw: bytes) -> dict:
    """Read panorama id, position and capture month from a lookup response.

    @param raw: response body
    @returns: {pano_id, lat, lon, captured}; captured is ``YYYY-MM`` or None
    @raises PanoUnavailable: no panorama, or an unrecognised response
    """
    try:
        data = json.loads(raw)
        code = data[0][0]
        if code == NO_PANORAMA:
            raise PanoUnavailable('no panorama near the requested point')
        if code != 0:
            raise PanoUnavailable(f'lookup returned status {code}')
        message = data[1]
        pano_id = message[1][1]
        lat, lon = map(float, message[5][0][1][0][2:4])
    except PanoUnavailable:
        raise
    except (ValueError, TypeError, IndexError, KeyError) as exc:
        raise PanoUnavailable('unrecognised lookup response') from exc
    if not isinstance(pano_id, str) or not pano_id:
        raise PanoUnavailable('unrecognised lookup response')
    try:
        year, month = message[6][7][:2]
        captured = f'{int(year):04d}-{int(month):02d}'
    except (ValueError, TypeError, IndexError):
        captured = None
    return {'pano_id': pano_id, 'lat': lat, 'lon': lon, 'captured': captured}


def fetch_lookup(lat: float, lon: float) -> bytes:
    """Send one lookup request. Callers report the plan first.

    @param lat: latitude
    @param lon: longitude
    @returns: raw response body
    """
    req = urllib.request.Request(LOOKUP_URL, data=request_body(lat, lon), headers=HDR)
    with urllib.request.urlopen(req, timeout=30) as response:
        return response.read()


def lookup_plan(count: int, **details) -> dict:
    """Describe a batch of metadata requests; it fetches no images.

    @param count: number of lookup requests
    @returns: plan for ``report_download``
    """
    return download_plan('google-streetview', [LOOKUP_URL], zoom=None, tile_count=0,
                         estimated_bytes=0, request='panorama positions',
                         metadata_requests=count, **details)


def locate(lat: float, lon: float) -> dict:
    """Position record for the panorama nearest to an aim point.

    @param lat: requested latitude
    @param lon: requested longitude
    @returns: pano_id, camera_ll, camera_mc and captured; or camera_mc None with
        ``position_reason`` when the position cannot be established
    """
    try:
        pano = parse_lookup(fetch_lookup(lat, lon))
    except PanoUnavailable as exc:
        return {'camera_mc': None, 'position_reason': str(exc)}
    except FETCH_ERRORS as exc:
        return {'camera_mc': None, 'position_reason': f'lookup failed: {exc}'}
    return {'pano_id': pano['pano_id'], 'camera_ll': [pano['lat'], pano['lon']],
            'camera_mc': list(wgs84_to_mc(pano['lat'], pano['lon'])),
            'captured': pano['captured']}


def is_blank(raw: bytes) -> bool:
    """Whether an encoded frame is a uniform placeholder rather than a photograph.

    @param raw: encoded image
    @returns: True when it has no visible detail
    """
    return ImageStat.Stat(Image.open(io.BytesIO(raw)).convert('L')).stddev[0] <= BLANK_STDDEV_MAX


def same_image(first: bytes, second: bytes) -> bool:
    """Whether two encoded frames show the same panorama view.

    @param first: encoded image
    @param second: encoded image
    @returns: True for equal-sized images with only encoding-level differences;
        blank placeholders never match, since they identify no panorama
    """
    if is_blank(first) or is_blank(second):
        return False
    a, b = (Image.open(io.BytesIO(raw)).convert('L') for raw in (first, second))
    if a.size != b.size:
        return False
    return ImageStat.Stat(ImageChops.difference(a, b)).mean[0] <= SAME_IMAGE_MAX


def read_index(directory: Path) -> dict[str, dict]:
    """Saved position records for one sample directory, keyed by frame id."""
    path = Path(directory) / INDEX
    return json.loads(path.read_text())['frames'] if path.exists() else {}


def write_index(directory: Path, records: dict[str, dict]) -> Path:
    """Merge position records into a sample directory's index.

    @param directory: ``instance/streetview/<tx>_<tz>``
    @param records: new or replacement records keyed by frame id
    @returns: path of the index
    """
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / INDEX
    merged = {**read_index(directory), **records}
    path.write_text(json.dumps({'frames': dict(sorted(merged.items()))}, indent=1) + '\n')
    return path
