#!/usr/bin/env python3
"""Sample Street View frames for one 128×128 coverage cell and keep the useful ones.

``sample`` and ``keep`` first look up the nearest panorama (see ``pano_position``),
then fetch frames by panorama id, so each frame records its real camera position.
If the lookup fails, the thumbnail URL's ``ll=<lat>,<lon>`` form still returns a
frame; its position stays unknown with a reason.

``sample`` downloads thumbnails, writes a PNG contact sheet under
``instance/streetview/`` (gitignored), and prints frame ids so you can ``Read`` the
sheet and ``keep`` the useful ones. ``keep`` saves ONLY those frames to
``reference/photos/streetview/<tx>_<tz>/<id>.jpg`` (local, gitignored, per user
decision 2026-10-14), logs each in ``reference/manifest.jsonl``, and records URL +
params + note in a small committed JSON file. Do not open a browser for this.

  python3 shims/streetview_sample.py sample --cell 48,-44            # 3×3 points × 4 yaws
  python3 shims/streetview_sample.py sample --cell 48,-44 --grid 4 --yaws 0,90,180,270
  python3 shims/streetview_sample.py keep --cell 48,-44 --ids n3-g01-y90,n3-g11-y180 --note "brick frontage"
  python3 shims/streetview_sample.py show --cell 48,-44              # sheet of kept frames only
  python3 shims/streetview_sample.py list --cell 48,-44
  python3 shims/streetview_sample.py positions --cell 48,-44 --dry-run   # older frames

Frame ids carry the grid size (``n3-g01-y90``): point ``g01`` is a different place in
each grid. A blank (no imagery) picture gets no camera, and ``keep`` does not
save it. An earlier kept record for that id loses its camera and is marked
unavailable only when its own saved picture is here and blank. ``positions`` finds
cameras for frames saved without one. It accepts a panorama only when that
panorama's own frame matches the saved image.

Sheet: instance/streetview/<tx>_<tz>-sheet.png. Kept: site/cells/<tx>_<tz>-STREETVIEW.json.
Do not loop this over many cells/panos at once (ToS); keep grids small.
"""
from __future__ import annotations

import argparse
import io
import json
import math
import re
import sys
import urllib.request
from urllib.parse import parse_qs, urlsplit
from datetime import date
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from script_env import ROOT  # noqa: E402
from _provider_shim import load_provider  # noqa: E402
from imagery_download import photo_plan, planned_download, report_download

from cellmath import cell_bbox, cell_option  # noqa: E402
from world_frame import osgb_batch_to_wgs84  # noqa: E402
from osgb import to_osgb  # noqa: E402
from street_frames import BlankFrame, aim_yaw  # noqa: E402
from ref_manifest import REF, append_manifest, find_dup, load_manifest, sha256_file  # noqa: E402

pano_position = load_provider('google-streetview', 'get', 'pano_position')

BASE = 'https://streetviewpixels-pa.clients6.google.com/v1/thumbnail?cb_client=maps_sv.tactile'
SHEETS = ROOT / 'instance' / 'streetview'
CELLS = ROOT / 'site' / 'cells'
BLANK = 'image is blank (no imagery)'
HDR = {'Referer': 'https://www.google.com/', 'User-Agent': 'Mozilla/5.0'}
THUMB_W, THUMB_H = 450, 300
SHEET_COLS = 4


def parse_cell(spec: str) -> tuple[int, int]:
    """Parse ``tx,tz`` cell indices.

    @param spec: comma-separated integers
    @returns: (tx, tz)
    """
    a, b = spec.split(',')
    return int(a), int(b)


def kept_path(tx: int, tz: int) -> Path:
    """Committed kept-frames file for a cell.

    @param tx: cell X index
    @param tz: cell Z index
    @returns: path under site/cells/
    """
    return CELLS / f'{tx}_{tz}-STREETVIEW.json'


def sample_dir(tx: int, tz: int) -> Path:
    """Directory for downloaded sample thumbs for a cell.

    @param tx: cell X index
    @param tz: cell Z index
    @returns: path under instance/streetview/
    """
    return SHEETS / f'{tx}_{tz}'


def _font(size: int = 14):
    """Label font for contact-sheet captions.

    @param size: point size
    @returns: PIL font
    """
    try:
        return ImageFont.truetype('DejaVuSans.ttf', size)
    except OSError:
        return ImageFont.load_default()


def fetch_bytes(url: str) -> bytes:
    """Download URL bytes with Google-ish headers.

    @param url: image URL
    @returns: raw response body
    """
    query = parse_qs(urlsplit(url).query)
    plan = photo_plan('google-streetview', [{'url': url,
                      'width': query.get('w', [None])[0], 'height': query.get('h', [None])[0]}])
    report_download(plan)
    req = urllib.request.Request(url, headers=HDR)
    return urllib.request.urlopen(req, timeout=30).read()



def imagery_plan(frames, *, thumbnail=False, **details):
    """Estimate actual request URLs, including custom frame pixel dimensions."""
    records = []
    for frame in frames:
        url = frame.get('image_url') or frame['url']
        url = thumb_url(url) if thumbnail else url
        query = parse_qs(urlsplit(url).query)
        records.append({'url': url, 'width': query.get('w', [None])[0],
                        'height': query.get('h', [None])[0]})
    return photo_plan('google-streetview', records, **details)

def method(f: dict) -> str:
    """How a frame's image was requested: by known panorama or by aim point."""
    return 'panoid-method' if f.get('image_url') else 'll-method'


def blank_picture(raw: bytes) -> bool:
    """``pano_position.is_blank``, treating undecodable bytes as not known to be blank."""
    try:
        return pano_position.is_blank(raw)
    except OSError:
        return False


def withdraw_camera(record: dict) -> dict | None:
    """A kept record marked unavailable as blank, for an id whose new picture is blank.

    @param record: earlier kept record
    @returns: the record without a camera, or None unless its own saved picture is
        on this machine and blank
    """
    image = REF / record['path'] if record.get('path') else None
    if not (image and image.exists() and blank_picture(image.read_bytes())):
        return None
    kept = {k: v for k, v in record.items() if k not in ('camera_ll', 'pano_id')}
    return {**kept, 'camera_mc': None, 'position_reason': BLANK,
            'status': 'unavailable', 'unavailable_reason': BLANK}


def save_frame(tx: int, tz: int, f: dict, note: str) -> str:
    """Download one kept frame under reference/photos and log it in the manifest.

    @param tx: cell X index
    @param tz: cell Z index
    @param f: frame record (id, url, x, z, yaw)
    @param note: why it is useful
    @returns: path relative to reference/
    @raises BlankFrame: no imagery; nothing is written or logged
    """
    dest = REF / 'photos' / 'streetview' / f'{tx}_{tz}' / f"{f['id']}.jpg"
    url = f.get('image_url') or f['url']
    raw = fetch_bytes(url)
    if blank_picture(raw):
        raise BlankFrame(BLANK)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(raw)
    rel = str(dest.relative_to(REF))
    sha = sha256_file(dest)
    if not find_dup(load_manifest(), url, sha):
        append_manifest({
            'id': re.sub(r'[^a-zA-Z0-9]+', '-', rel).strip('-').lower(),
            'place': f'CELL_{tx}_{tz}', 'path': rel, 'kind': 'street', 'source': 'google-streetview',
            'url': url, 'sha256': sha, 'captured': f.get('captured') or '', 'added': str(date.today()), 'useful': 'yes',
            'models': ['facade', 'materials'], 'not_for': ['private_interior'],
            'notes': f"{note} (x{f['x']} z{f['z']} yaw {f['yaw']}; {method(f)})"[:200],
            'mc_tiles': [], 'bbox_mc': [f['x'], f['z'], f['x'], f['z']],
        })
    return rel


def frame_url(lat: float, lon: float, yaw: int, w: int = 900, h: int = 600, pitch: int = 0) -> str:
    """Thumbnail URL for the nearest pano to lat/lon at a heading.

    @param lat: latitude
    @param lon: longitude
    @param yaw: heading in degrees (0 = north, 90 = east)
    @param w: image width
    @param h: image height
    @param pitch: pitch in degrees
    @returns: URL (download via ``fetch_bytes`` / ``save_frame``; do not open in a browser)
    """
    return f'{BASE}&w={w}&h={h}&pitch={pitch}&yaw={yaw}&ll={lat:.6f},{lon:.6f}'


def pano_url(pano_id: str, yaw: int, w: int = 900, h: int = 600, pitch: int = 0) -> str:
    """Thumbnail URL for one known panorama at a heading.

    @param pano_id: panorama id from ``pano_position``
    @param yaw: heading in degrees (0 = north, 90 = east)
    @param w: image width
    @param h: image height
    @param pitch: pitch in degrees
    @returns: URL
    """
    return f'{BASE}&w={w}&h={h}&pitch={pitch}&yaw={yaw}&panoid={pano_id}'


def locate_aims(frames: list[dict], *, dry_run: bool = False, root=None, **details) -> list[dict]:
    """Look up the real camera for frames, once per distinct aim point.

    Prints and logs the metadata plan first. A located frame also gets
    ``image_url``, which fetches that exact panorama. A frame with a ``target`` is
    turned to face it from the real camera: ``yaw`` is then the direction fetched
    and ``requested_yaw`` the one worked out from the aim point.

    @param frames: records with lat, lon and yaw, and optionally target (x, z)
    @param dry_run: report the plan only
    @param root: world root for the log (default: selected world)
    @returns: position fields per frame, in order; empty for a dry run
    """
    points = list(dict.fromkeys((f['lat'], f['lon']) for f in frames))
    if not points:
        return []
    plan = pano_position.lookup_plan(len(points), **details)
    report_download(plan, dry_run=dry_run, root=root)
    if dry_run:
        return []
    found = {point: pano_position.locate(*point) for point in points}
    out = []
    for f in frames:
        fields = dict(found[f['lat'], f['lon']])
        if fields.get('pano_id'):
            yaw = aim_yaw(fields['camera_mc'], f['target']) if f.get('target') else None
            if yaw is not None:
                fields.update(yaw=yaw, requested_yaw=f['yaw'])
            fields['image_url'] = pano_url(fields['pano_id'], fields.get('yaw', f['yaw']))
        out.append(fields)
    return out


def thumb_url(url: str) -> str:
    """Contact-sheet sized variant of a full frame URL.

    @param url: full-size thumbnail URL
    @returns: URL with sheet dimensions
    """
    return url.replace(f'w=900&h=600', f'w={THUMB_W}&h={THUMB_H}')


def sample_points(tx: int, tz: int, grid: int) -> list[dict]:
    """Evenly spaced sample points inside a cell, with lat/lon.

    @param tx: cell X index
    @param tz: cell Z index
    @param grid: points per side (grid × grid, centred in equal sub-squares)
    @returns: list of {pid, x, z, lat, lon}
    """
    x0, z0, x1, z1 = cell_bbox(tx, tz, tx, tz)
    step_x, step_z = (x1 - x0 + 1) / grid, (z1 - z0 + 1) / grid
    pts = [(r, c, int(x0 + (c + 0.5) * step_x), int(z0 + (r + 0.5) * step_z))
           for r in range(grid) for c in range(grid)]
    en = [to_osgb(x, z) for _, _, x, z in pts]
    ll = osgb_batch_to_wgs84(en)
    return [{'pid': f'g{r}{c}', 'x': x, 'z': z, 'lat': lat, 'lon': lon}
            for (r, c, x, z), (lat, lon) in zip(pts, ll)]


def load_kept(tx: int, tz: int) -> list[dict]:
    """Read kept frames for a cell.

    @param tx: cell X index
    @param tz: cell Z index
    @returns: list of frame records (empty if none)
    """
    p = kept_path(tx, tz)
    return json.loads(p.read_text())['frames'] if p.exists() else []


def build_frames(tx: int, tz: int, grid: int, yaws: list[int]) -> list[dict]:
    """All candidate frames (points × yaws) for a cell.

    @param tx: cell X index
    @param tz: cell Z index
    @param grid: points per side
    @param yaws: headings to sample at each point
    @returns: list of frame records with id and url
    """
    return [{'id': f"n{grid}-{p['pid']}-y{y}", 'x': p['x'], 'z': p['z'], 'lat': round(p['lat'], 6),
             'lon': round(p['lon'], 6), 'yaw': y, 'url': frame_url(p['lat'], p['lon'], y)}
            for p in sample_points(tx, tz, grid) for y in yaws]


def download_thumb(frame: dict, dest: Path) -> Image.Image:
    """Download a sheet-sized thumb for a frame and cache it.

    @param frame: frame record with url
    @param dest: jpeg path to write
    @returns: RGB image
    """
    raw = fetch_bytes(thumb_url(frame.get('image_url') or frame['url']))
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(raw)
    return Image.open(io.BytesIO(raw)).convert('RGB')


def load_frame_image(frame: dict, cache_dir: Path | None = None) -> Image.Image:
    """Load a frame image from a kept path, sample cache, or download.

    @param frame: frame record (may include ``path`` relative to reference/)
    @param cache_dir: optional sample-thumb directory
    @returns: RGB image at sheet thumb size
    """
    if frame.get('path'):
        p = REF / frame['path']
        if p.exists():
            im = Image.open(p).convert('RGB')
            return im.resize((THUMB_W, THUMB_H), Image.Resampling.BILINEAR)
    if cache_dir is not None:
        cached = cache_dir / f"{frame['id']}.jpg"
        if cached.exists():
            return Image.open(cached).convert('RGB')
    return download_thumb(frame, (cache_dir or SHEETS) / f"{frame['id']}.jpg")


def contact_sheet(frames: list[dict], images: list[Image.Image], cols: int = SHEET_COLS) -> Image.Image:
    """Tile labelled thumbs into one RGB contact sheet.

    @param frames: frame records (ids / coords for captions)
    @param images: one RGB image per frame (already sized)
    @param cols: columns in the grid
    @returns: RGB contact sheet
    """
    if not frames:
        raise ValueError('no frames for contact sheet')
    cols = max(1, min(cols, len(frames)))
    rows = math.ceil(len(frames) / cols)
    caption_h = 28
    cell_h = THUMB_H + caption_h
    sheet = Image.new('RGB', (cols * THUMB_W, rows * cell_h), (17, 17, 17))
    draw = ImageDraw.Draw(sheet)
    font = _font(13)
    for k, (f, im) in enumerate(zip(frames, images)):
        if im.size != (THUMB_W, THUMB_H):
            im = im.resize((THUMB_W, THUMB_H), Image.Resampling.BILINEAR)
        x, y = (k % cols) * THUMB_W, (k // cols) * cell_h
        sheet.paste(im, (x, y))
        label = f"{f['id']}  x{f['x']} z{f['z']}  yaw {f['yaw']}"
        draw.rectangle([x, y + THUMB_H, x + THUMB_W, y + cell_h], fill=(34, 34, 34))
        draw.text((x + 6, y + THUMB_H + 6), label, fill=(221, 221, 221), font=font)
    return sheet


def write_sheet(tx: int, tz: int, frames: list[dict], stem: str,
                cache: bool = True) -> Path:
    """Download (or reuse) thumbs, write a PNG contact sheet.

    @param tx: cell X index
    @param tz: cell Z index
    @param frames: frame records to show
    @param stem: file stem (without ``.png``)
    @param cache: when True, store thumbs under ``instance/streetview/<tx>_<tz>/``
    @returns: path of the written PNG
    """
    plan = imagery_plan(frames, thumbnail=True, output=str(SHEETS / f'{stem}.png'))
    report_download(plan)
    SHEETS.mkdir(parents=True, exist_ok=True)
    cache_dir = sample_dir(tx, tz) if cache else None
    with planned_download(plan):
        images = [load_frame_image(f, cache_dir) for f in frames]
    out = SHEETS / f'{stem}.png'
    contact_sheet(frames, images).save(out, format='PNG')
    return out


def cmd_sample(a: argparse.Namespace) -> int:
    """Download thumbs and write the contact sheet for a cell.

    @param a: parsed args
    @returns: exit code
    """
    tx, tz = parse_cell(a.cell)
    yaws = [int(y) for y in a.yaws.split(',')]
    frames = build_frames(tx, tz, a.grid, yaws)
    folder = sample_dir(tx, tz)
    dry_run = getattr(a, 'dry_run', False)
    # A saved image keeps the record it was fetched with; only new images are located.
    new = [f for f in frames if not (folder / f"{f['id']}.jpg").exists()]
    positions = locate_aims(new, dry_run=dry_run, cell=a.cell)
    for f, fields in zip(new, positions):
        f.update(fields)
    plan = imagery_plan(frames, thumbnail=True, cell=a.cell, output=str(SHEETS / f'{tx}_{tz}-sheet.png'))
    report_download(plan, dry_run=dry_run)
    if dry_run:
        return 0
    if new:
        # Written before the images, so an interrupted run never leaves an image unrecorded.
        pano_position.write_index(folder, {f['id']: f for f in new})
    with planned_download(plan):
        path = write_sheet(tx, tz, frames, f'{tx}_{tz}-sheet', cache=True)
    # Every saved image, not only new ones: an interrupted run may have left a blank one unchecked.
    known = pano_position.read_index(folder)
    blank = {f['id']: {**f, **known.get(f['id'], {}), 'camera_mc': None, 'position_reason': BLANK}
             for f in frames if (folder / f"{f['id']}.jpg").exists()
             and blank_picture((folder / f"{f['id']}.jpg").read_bytes())}
    if blank:
        pano_position.write_index(folder, blank)
        print(f'{len(blank)} blank frames (no imagery): {",".join(blank)}')
    ids = ','.join(f['id'] for f in frames)
    print(f'{len(frames)} frames ({a.grid}x{a.grid} points x {len(yaws)} yaws)')
    print(f'Read: {path}')
    print(f'keep: python3 shims/streetview_sample.py keep {cell_option((tx, tz))} --ids <ids> --note "..."')
    print(f'ids: {ids}')
    return 0


def cmd_keep(a: argparse.Namespace) -> int:
    """Record chosen frames (by id) in the committed kept file. Re-derives from args so ids stay stable.

    @param a: parsed args
    @returns: exit code
    """
    tx, tz = parse_cell(a.cell)
    yaws = [int(y) for y in a.yaws.split(',')]
    by_id = {f['id']: f for f in build_frames(tx, tz, a.grid, yaws)}
    ids = [i for i in a.ids.split(',') if i]
    if any(fid not in by_id for fid in ids):
        raise ValueError('unknown id (use the same --grid/--yaws as sample)')
    dry_run = getattr(a, 'dry_run', False)
    known = pano_position.read_index(sample_dir(tx, tz))
    by_id.update({fid: {**by_id[fid], **known[fid]} for fid in ids if fid in known})
    frames = [by_id[fid] for fid in ids]
    missing = [f for f in frames if not f.get('camera_mc')]
    for f, fields in zip(missing, locate_aims(missing, dry_run=dry_run, cell=a.cell)):
        f.update(fields)
        if fields.get('camera_mc'):
            f.pop('position_reason', None)
    plan = imagery_plan(frames, cell=a.cell)
    report_download(plan, dry_run=dry_run)
    if dry_run:
        return 0
    kept = {f['id']: f for f in load_kept(tx, tz)}
    blank = {}
    with planned_download(plan):
        for fid in ids:
            try:
                path = save_frame(tx, tz, by_id[fid], a.note)
            except BlankFrame:
                blank[fid] = {**by_id[fid], 'camera_mc': None, 'position_reason': BLANK}
                continue
            kept[fid] = {**by_id[fid], 'note': a.note, 'kept': date.today().isoformat(),
                         'method': f'{method(by_id[fid])}, working-copy', 'path': path}
    if blank:
        pano_position.write_index(sample_dir(tx, tz), blank)
        print(f'{len(blank)} blank frames (no imagery), not kept: {",".join(blank)}')
    withdrawn = {fid: record for fid in blank if fid in kept and (record := withdraw_camera(kept[fid]))}
    if withdrawn:
        kept.update(withdrawn)
        print(f'earlier kept records marked unavailable: {",".join(withdrawn)}')
    if kept:
        p = kept_path(tx, tz)
        p.write_text(json.dumps({'cell': f'{tx},{tz}', 'frames': list(kept.values())}, indent=1) + '\n')
        print(f'{len(kept)} kept frames -> {p.relative_to(ROOT)}')
    return 0


def unplaced_frames(tx: int, tz: int, grids: list[int]) -> list[dict]:
    """Saved frames without a camera, each with the aim points it may have used.

    Older sample ids omit the grid, so the same id is tried in every given grid.

    @param tx: cell X index
    @param tz: cell Z index
    @param grids: grid sizes that may have produced ids without one
    @returns: list of {id, yaw, image (Path), aims: [{x, z, lat, lon}]}. An id that
        was also kept appears once, as the kept image with its own recorded aim.
    """
    folder = sample_dir(tx, tz)
    known = pano_position.read_index(folder)
    points = {n: {p['pid']: p for p in sample_points(tx, tz, n)} for n in grids}
    kept = load_kept(tx, tz)
    kept_ids = {f['id'] for f in kept}
    out = []
    for path in sorted(folder.glob('*.jpg')):
        match = re.fullmatch(r'(?:n(\d+)-)?(g\d+)-y(\d+)', path.stem)
        if not match or path.stem in kept_ids or known.get(path.stem, {}).get('camera_mc'):
            continue
        n, pid, yaw = match.groups()
        by_grid = [{p['pid']: p for p in sample_points(tx, tz, int(n))}] if n else points.values()
        aims = [{k: g[pid][k] for k in ('x', 'z', 'lat', 'lon')} for g in by_grid if pid in g]
        out.append({'id': path.stem, 'yaw': int(yaw), 'image': path, 'aims': aims})
    for f in kept:
        image = REF / f['path'] if f.get('path') else None
        if f.get('camera_mc') or known.get(f['id'], {}).get('camera_mc') or not (image and image.exists()):
            continue
        out.append({'id': f['id'], 'yaw': f['yaw'], 'image': image,
                    'aims': [{k: f[k] for k in ('x', 'z', 'lat', 'lon')}]})
    return out


def kept_without_image(tx: int, tz: int) -> list[str]:
    """Ids of kept frames that lack a camera and have no local image to match.

    @param tx: cell X index
    @param tz: cell Z index
    @returns: frame ids
    """
    known = pano_position.read_index(sample_dir(tx, tz))
    return [f['id'] for f in load_kept(tx, tz)
            if not (f.get('camera_mc') or known.get(f['id'], {}).get('camera_mc'))
            and not (f.get('path') and (REF / f['path']).exists())]


def cmd_positions(a: argparse.Namespace) -> int:
    """Establish cameras for saved frames by matching them to panorama frames.

    @param a: parsed args
    @returns: exit code
    """
    tx, tz = parse_cell(a.cell)
    frames = unplaced_frames(tx, tz, [int(n) for n in a.grids.split(',')])
    lost = kept_without_image(tx, tz)
    for fid in lost:
        print(f'  {fid}: kept image is not on this machine; not placed')
    if not frames:
        if not lost:
            print('no saved frames without a position')
        return 0
    sizes, unusable = {}, {}
    for f in frames:
        try:
            if pano_position.is_blank(f['image'].read_bytes()):
                unusable[f['id']] = BLANK
            else:
                sizes[f['id']] = Image.open(f['image']).size
        except OSError as exc:
            unusable[f['id']] = f'saved image unreadable: {exc}'
    # Unusable images can match nothing, so they cost no requests.
    tries = [{**aim, 'yaw': f['yaw'], 'of': f['id']} for f in frames if f['id'] in sizes for aim in f['aims']]

    def plan_images(rows, **details):
        """Plan comparison frames at each saved image's own size."""
        return photo_plan('google-streetview', [
            {'url': BASE, 'width': sizes[t['of']][0], 'height': sizes[t['of']][1]} for t in rows],
            cell=a.cell, request='panorama match check', **details)

    if a.dry_run:
        for fid, reason in unusable.items():
            print(f'  {fid}: {reason}; no request')
        if not tries:
            print(f'{len(frames)} saved frames without a position; none can be matched, nothing to request')
        else:
            locate_aims(tries, dry_run=True, cell=a.cell)
            report_download(plan_images(tries, count_note='upper limit; shared panoramas are fetched once'),
                            dry_run=True)
        return 0
    for t, fields in zip(tries, locate_aims(tries, cell=a.cell)):
        t.update(fields)
    unique = {(t['pano_id'], t['yaw'], sizes[t['of']]): t for t in tries if t.get('pano_id')}
    if unique:
        report_download(plan_images(unique.values(), count_note='upper limit; stops at the first match'))
    fetched, records = {}, {}

    def matches(image: Path, t: dict) -> bool:
        """Compare a saved image with the located panorama's own frame."""
        w, h = sizes[t['of']]
        key = (t['pano_id'], t['yaw'], (w, h))
        if key not in fetched:
            fetched[key] = fetch_bytes(pano_url(t['pano_id'], t['yaw'], w, h))
        return pano_position.same_image(image.read_bytes(), fetched[key])

    try:
        with planned_download(plan_images(unique.values()) if unique else pano_position.lookup_plan(0)):
            for f in frames:
                reasons = [unusable[f['id']]] if f['id'] in unusable else []
                for t in (t for t in tries if t['of'] == f['id']):
                    fields = {k: v for k, v in t.items() if k != 'of'}
                    if not t.get('pano_id'):
                        reasons.append(t['position_reason'])
                        continue
                    try:
                        if matches(f['image'], t):
                            records[f['id']] = {'id': f['id'], **fields}
                            break
                        reasons.append('saved image differs from the panorama now at its aim point')
                    except pano_position.FETCH_ERRORS as exc:
                        reasons.append(f'match check failed: {exc}')
                else:
                    records[f['id']] = {'id': f['id'], 'yaw': f['yaw'], 'camera_mc': None,
                                        'position_reason': '; '.join(dict.fromkeys(reasons)) or 'no aim point for this id'}
    finally:
        # An interrupted run keeps the frames it already settled.
        path = pano_position.write_index(sample_dir(tx, tz), records)
    placed = sum(bool(r['camera_mc']) for r in records.values())
    print(f'{placed} of {len(frames)} saved frames placed; {len(fetched)} comparison frames fetched -> {path}')
    for fid, r in records.items():
        if not r['camera_mc']:
            print(f"  {fid}: {r['position_reason']}")
    return 0


def cmd_show(a: argparse.Namespace) -> int:
    """Contact sheet of kept frames only.

    @param a: parsed args
    @returns: exit code
    """
    tx, tz = parse_cell(a.cell)
    frames = load_kept(tx, tz)
    if not frames:
        print('no kept frames')
        return 1
    plan = imagery_plan(frames, thumbnail=True, cell=a.cell)
    report_download(plan, dry_run=getattr(a, 'dry_run', False))
    if getattr(a, 'dry_run', False):
        return 0
    with planned_download(plan):
        path = write_sheet(tx, tz, frames, f'{tx}_{tz}-kept', cache=False)
    print(f'Read: {path}')
    return 0


def cmd_list(a: argparse.Namespace) -> int:
    """Print kept frames.

    @param a: parsed args
    @returns: exit code
    """
    tx, tz = parse_cell(a.cell)
    for f in load_kept(tx, tz):
        print(f"{f['id']}  x{f['x']} z{f['z']} yaw {f['yaw']}  {f['note']}\n  {f['url']}")
    return 0


def main(argv=None) -> int:
    """CLI entry point.

    @returns: exit code
    """
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    for name, fn in (('sample', cmd_sample), ('keep', cmd_keep), ('show', cmd_show), ('list', cmd_list),
                     ('positions', cmd_positions)):
        p = sub.add_parser(name)
        p.add_argument('--cell', required=True)
        p.add_argument('--dry-run', action='store_true', help='describe imagery without fetching')
        p.add_argument('--grid', type=int, default=3)
        p.add_argument('--yaws', default='0,90,180,270')
        if name == 'keep':
            p.add_argument('--ids', required=True)
            p.add_argument('--note', default='')
        if name == 'positions':
            p.add_argument('--grids', default='3,4,5', help='grid sizes older ids may have used')
        p.set_defaults(fn=fn)
    a = ap.parse_args(argv)
    try:
        return a.fn(a)
    except ValueError as exc:
        ap.error(str(exc))


if __name__ == '__main__':
    raise SystemExit(main())
