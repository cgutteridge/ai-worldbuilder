#!/usr/bin/env python3
"""KartaView street photos near an MC point: list, fetch + log, contact sheet (one Read).

API: https://api.kartaview.org/2.0/photo/ (no token; see reference/SOURCES.txt and providers/kartaview/README.md).

  python3 shims/kartaview_fetch.py list --at 6435,-5543 --radius-m 80
  python3 shims/kartaview_fetch.py get 1519868249,1519868121 --place UNI \
      --dir photos/campus [--notes "..."]
  python3 shims/kartaview_fetch.py sheet photos/campus/kartaview-1.jpg,... out.png

`list` prints id, camera MC x,z, heading (deg, 0 = north = -Z), date and distance, nearest
first, one per sequence position so a pass along a road is easy to pick from. `get` skips
ids already in reference/manifest.jsonl, saves the processed JPEG and appends a manifest
row (camera MC point as --at). `sheet` tiles photos at 480 px wide with their id/heading.
"""
import argparse
import json
import math
import subprocess
import sys
import urllib.request
from pathlib import Path

from script_env import ROOT  # noqa: E402
from imagery_download import photo_plan, planned_download, report_download
from world_frame import mc_to_wgs84, wgs84_batch_to_mc  # noqa: E402

REF = ROOT / 'reference'
API = 'https://api.kartaview.org/2.0/photo/'  # api.openstreetcam.org serves a mismatched cert
UA = {'User-Agent': 'worldbuilder/kartaview_fetch (+local build reference)'}


def mc_to_ll(x, z):
    """Minecraft → WGS84 lat/lon via world_frame."""
    return mc_to_wgs84(x, z)


def ll_to_mc(pairs):
    """WGS84 (lat, lon) pairs → Minecraft via world_frame."""
    return wgs84_batch_to_mc(list(pairs))


def _json(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=40) as r:
        return json.load(r)


def query(x, z, radius):
    lat, lon = mc_to_ll(x, z)
    rows = _json(f'{API}?lat={lat}&lng={lon}&radius={min(radius, 200)}&itemsPerPage=100')['result']['data']
    pts = ll_to_mc([(float(r['lat']), float(r['lng'])) for r in rows])
    for r, (cx, cz) in zip(rows, pts):
        r['mc'] = (cx, cz)
        r['d'] = math.hypot(cx - x, cz - z)
    return sorted(rows, key=lambda r: r['d'])


def known():
    ids = set()
    for line in (REF / 'manifest.jsonl').read_text().splitlines():
        if '"kartaview"' in line:
            ids.add(json.loads(line)['path'].rsplit('kartaview-', 1)[-1].split('.')[0])
    return ids


def cmd_list(a):
    x, z = map(int, a.at.split(','))
    have = known()
    for r in query(x, z, a.radius_m)[:a.max]:
        cx, cz = r['mc']
        print(f"{r['id']:>11}  cam {cx},{cz}  head {float(r.get('heading') or 0):5.0f}  "
              f"{r['shotDate'][:10]}  d {r['d']:4.0f}{'  (on disk)' if r['id'] in have else ''}")


def image_record(row, dimensions=None):
    """Normalize image URL/dimensions from photo metadata without guessing size."""
    width, height = dimensions or (row.get('width') or row.get('imageWidth'),
                                   row.get('height') or row.get('imageHeight'))
    return {'url': row['fileurlProc'], 'width': width, 'height': height}


def download_photo(row, out, *, download_authorized=False, dimensions=None):
    """Guard and download one processed photo; used by other imagery tools too."""
    report_download(photo_plan('kartaview', [image_record(row, dimensions)], output=str(out)),
                    download_authorized=download_authorized)
    with urllib.request.urlopen(urllib.request.Request(row['fileurlProc'], headers=UA), timeout=60) as stream:
        raw = stream.read()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(raw)


def cmd_get(a):
    have = known()
    rows = [_json(f'{API}{pid}')['result']['data']
            for pid in a.ids.split(',') if pid not in have]
    if not rows:
        print('all requested photos are on disk')
        return
    dimensions = tuple(map(int, a.image_size.lower().split('x'))) if a.image_size else None
    if dimensions is not None and (len(dimensions) != 2 or min(dimensions) <= 0):
        raise ValueError('--image-size needs positive WIDTHxHEIGHT')
    d = REF / a.dir
    plan = photo_plan('kartaview', [image_record(r, dimensions) for r in rows], output=str(d))
    report_download(plan, download_authorized=a.download_authorized, dry_run=a.dry_run)
    if a.dry_run:
        return
    with planned_download(plan, a.download_authorized):
        for r in rows:
            pid = str(r['id'])
            cx, cz = ll_to_mc([(float(r['lat']), float(r['lng']))])[0]
            out = d / f'kartaview-{pid}.jpg'
            download_photo(r, out, dimensions=dimensions)
            notes = f"cam {cx},{cz} head {float(r.get('heading') or 0):.0f}" + (f'; {a.notes}' if a.notes else '')
            subprocess.run([sys.executable, str(ROOT / 'scripts/ref_manifest.py'), 'add', str(out.relative_to(REF)),
                            '--place', a.place, '--kind', 'street', '--source', 'kartaview',
                            '--useful', a.useful, '--models', 'facade', '--at', f'{cx},{cz}',
                            '--url', f'https://kartaview.org/details/{pid}', '--notes', notes], check=True,
                           capture_output=True)
            print('got', pid, out.relative_to(ROOT), notes)


def cmd_sheet(a):
    from PIL import Image, ImageDraw
    paths = [REF / p if not Path(p).is_absolute() else Path(p) for p in a.paths.split(',')]
    W = 480
    ims = []
    for p in paths:
        im = Image.open(p).convert('RGB')
        im = im.resize((W, int(im.height * W / im.width)))
        ImageDraw.Draw(im).text((6, 6), p.stem.replace('kartaview-', ''), fill=(255, 255, 0))
        ims.append(im)
    cols = min(a.cols, len(ims))
    rows = math.ceil(len(ims) / cols)
    H = max(i.height for i in ims)
    sheet = Image.new('RGB', (cols * W, rows * H), 'black')
    for k, im in enumerate(ims):
        sheet.paste(im, ((k % cols) * W, (k // cols) * H))
    sheet.save(a.out)
    print('wrote', a.out, sheet.size)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('list')
    p.add_argument('--at', required=True)
    p.add_argument('--radius-m', type=int, default=80)
    p.add_argument('--max', type=int, default=40)
    p.set_defaults(f=cmd_list)
    p = sub.add_parser('get')
    p.add_argument('ids')
    p.add_argument('--place', required=True)
    p.add_argument('--dir', required=True)
    p.add_argument('--useful', default='maybe', choices=('yes', 'maybe', 'no'))
    p.add_argument('--notes', default='')
    p.add_argument('--dry-run', action='store_true', help='fetch metadata and describe images only')
    p.add_argument('--download-authorized', action='store_true')
    p.add_argument('--image-size', help='uncompressed WIDTHxHEIGHT per image when metadata omits dimensions')
    p.set_defaults(f=cmd_get)
    p = sub.add_parser('sheet')
    p.add_argument('paths')
    p.add_argument('out')
    p.add_argument('--cols', type=int, default=3)
    p.set_defaults(f=cmd_sheet)
    a = ap.parse_args(argv)
    try:
        a.f(a)
    except (ValueError, PermissionError) as exc:
        ap.error(str(exc))


if __name__ == '__main__':
    main()
