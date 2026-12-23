#!/usr/bin/env python3
"""DEFRA LIDAR composite DTM / DSM: our own source, same method as Geocraft (lib/Elevation/UKDEFRA.pm).

Catalogue provider id: ``ukdefra-lidar`` (aliases ``ukdefra-dtm`` / ``ukdefra-dsm`` in
``config/system-providers.json``). DTM and last-return DSM are one feed, two products.

Why: this fetches the open DEFRA (Environment Agency) 1 m LIDAR composites itself, so heights exist for
any place the data covers. England only: Scotland and Wales publish their own LIDAR, which would be a second
source with the same interface (``crs``, ``sample(model, e, n)``).

Method (matches Geocraft, so a column here equals the column Geocraft drew):
  catalogue   POST a GeoJSON polygon (WGS84) to the DEFRA tiles catalogue; it lists the products per 5 km tile.
  tiles       one zip per 5 km tile and product, holding a 5000 x 5000 float32 GeoTIFF in EPSG:27700 at 1 m.
  products    DTM = lidar_composite_dtm, DSM = lidar_composite_last_return_dsm (Geocraft's choice),
              DSM_FIRST = lidar_composite_first_return_dsm (sees treetops and roofs rather than gaps).
  sampling    Geocraft rounds every pixel to a whole metre (gdal_translate -ot Int32), treats each pixel value
              as sitting at the pixel's south-west corner, and bilinearly interpolates between four corners.
              Anything below 0 (including no-data) becomes 0. ``geocraft=True`` (default) does exactly that;
              ``geocraft=False`` keeps float heights and NaN for no-data.
  blocks      ground Y = SEA_LEVEL + int(DTM); diff / feature height = int(DSM - DTM); top Y = ground Y + diff.
  noise       Unfiltered DSM can be noisy: strip cars/trains; keep street furniture where practical
              (rules/evidence-order.md). For maps of DTM, DSM or their difference use
              shims/lidar_query.py (--layers dtm,dsm,diff).

CRS: DEFRA data is British National Grid, so this module speaks eastings/northings. The Minecraft frame is the
only place that knows the world offsets (scripts/osgb.py, ``mc_heights`` below). A world elsewhere in the
world needs its own source and frame; nothing here assumes one place's offsets.

  python3 shims/defra_lidar.py tiles --cell 48,-44          # which 5 km tiles, cached or not
  python3 shims/defra_lidar.py fetch --cell 48,-44          # download what is missing (large: ~75 MB a tile)
  python3 shims/defra_lidar.py probe 6140,-3760             # DTM, DSM, diff (DSM−DTM) and Y at one column
  # Area maps / highs-lows: shims/lidar_query.py --cell TX,TZ --layers dtm,dsm,diff

Cached under downloads/defra-lidar/ (gitignored). Needs Pillow, numpy, and pyproj (catalogue
polygon via world_frame). GDAL remains useful for bulk raster tooling elsewhere,
not for this point conversion. Open Government Licence v3: attribute "Contains Environment
Agency information (c) Environment Agency and/or database right".
"""
from __future__ import annotations

import io
import json
import math
import struct
import sys
import time
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlsplit

import numpy as np
from PIL import Image

import cellmath
from atomic_json import write_json
from script_env import ROOT, make_parser  # noqa: E402

Image.MAX_IMAGE_PIXELS = None           # a DEFRA tile is 25 M pixels

DEFRA_CRS = 'EPSG:27700'
CACHE = ROOT / 'downloads' / 'defra-lidar'
CATALOGUE_URL = 'https://environment.data.gov.uk/backend/catalog/api/tiles/collections/survey/search'
KEY = 'subscription-key=public'         # the public key the DEFRA data portal itself uses
USER_AGENT = 'worldbuilder/defra_lidar'
TILE_M = 5000                           # DEFRA 5 km tiles
INSET_M = 50                            # catalogue polygon sits this far inside the tile, so neighbours are not returned
PRODUCTS = {
    'DTM': 'lidar_composite_dtm',
    'DSM': 'lidar_composite_last_return_dsm',
    'DSM_FIRST': 'lidar_composite_first_return_dsm',
}
RESOLUTION = '1'                        # metres; Geocraft's sampling assumes 1
WINDOW_PIXELS = 512 * 512               # largest lookup read as a window of a tile
WINDOW_READS = 64                       # window reads before a tile is decoded whole


@dataclass
class Tile:
    """One cached GeoTIFF: ``e0`` west edge, ``n_top`` north edge, square pixels of ``cell`` metres."""
    path: Path
    e0: float
    n_top: float
    ncols: int
    nrows: int
    cell: float
    nodata: float | None
    _data: np.ndarray | None = None
    _stamp: tuple | None = None
    _layout: dict | None = None
    _windows: int = 0

    def check_unchanged(self):
        """Fail closed when a discovered input changes during this client snapshot."""
        if self._stamp is not None and _file_stamp(self.path) != self._stamp:
            raise ValueError(f'{self.path}: lidar input changed; start a new evidence check')

    @property
    def n0(self) -> float:
        return self.n_top - self.nrows * self.cell

    def data(self) -> np.ndarray:
        """float32 array [row, col] with no-data as NaN, decoded once."""
        self.check_unchanged()
        if self._data is None:
            with Image.open(self.path) as im:
                a = np.array(im, dtype=np.float32)
            bad = ~np.isfinite(a) | (a < -1e30)
            if self.nodata is not None:
                bad |= a == np.float32(self.nodata)
            a[bad] = np.nan
            self._data = a
        self.check_unchanged()
        return self._data

    def pixels(self, rows, cols) -> np.ndarray:
        """Values at pixel positions, as ``data()[rows, cols]``.

        A small cluster reads only its storage blocks, so a few lookups do not decode the
        whole tile. A large one, or a tile asked often, decodes the tile once and keeps it.
        """
        top, left = int(rows.min()), int(cols.min())
        bottom, right = int(rows.max()) + 1, int(cols.max()) + 1
        if (self._data is None and self._layout is not None and self._windows < WINDOW_READS
                and (bottom - top) * (right - left) <= WINDOW_PIXELS):
            self._windows += 1
            return self.window((left, top, right, bottom))[rows - top, cols - left]
        return self.data()[rows, cols]

    def window(self, box):
        """Decode intersecting TIFF storage blocks through Pillow's public reader.

        Single-band float32 strips/tiles use their original compressed bytes and
        byte order in a small standard TIFF wrapper. Unsupported layouts use a
        public Pillow crop (whole-image internal decode). No arrays are retained.
        """
        self.check_unchanged()
        left, top, right, bottom = box
        if self._layout is None:
            with Image.open(self.path) as im:
                a = np.array(im.crop(box), dtype=np.float32)
        else:
            layout = self._layout
            width, height = layout['width'], layout['height']
            across = (self.ncols + width-1) // width
            a = np.empty((bottom-top, right-left), dtype=np.float32)
            with self.path.open('rb') as stream:
                for y in range(top//height, (bottom-1)//height+1):
                    for x in range(left//width, (right-1)//width+1):
                        index = y*across+x
                        rows = height if layout['tiled'] else min(height, self.nrows-y*height)
                        offset, count = layout['offsets'][index], layout['counts'][index]
                        stream.seek(offset)
                        encoded = stream.read(count)
                        if len(encoded) != count:
                            raise ValueError(f'{self.path}: truncated lidar TIFF block')
                        block = _decode_block(encoded, width, rows, layout)
                        x0, x1 = max(left, x*width), min(right, (x+1)*width)
                        y0, y1 = max(top, y*height), min(bottom, y*height+rows)
                        a[y0-top:y1-top, x0-left:x1-left] = block[
                            y0-y*height:y1-y*height, x0-x*width:x1-x*width]
        if a.shape != (bottom-top, right-left):
            raise ValueError(f'{self.path}: lidar window has unexpected shape {a.shape}')
        bad = ~np.isfinite(a) | (a < -1e30)
        if self.nodata is not None:
            bad |= a == np.float32(self.nodata)
        a[bad] = np.nan
        self.check_unchanged()
        return a


def _decode_block(encoded, width, height, layout):
    """Wrap one TIFF storage block as one strip, preserving codec and byte order."""
    endian = layout['endian']
    tags = {256: (4, width), 257: (4, height), 258: (3, 32),
            259: (3, layout['compression']), 262: (3, 1), 266: (3, layout['fillorder']),
            273: (4, 0), 277: (3, 1), 278: (4, height), 279: (4, len(encoded)),
            284: (3, 1), 317: (3, layout['predictor']), 339: (3, 3)}
    tags[273] = (4, 8 + 2 + 12*len(tags) + 4)
    header = (b'II' if endian == '<' else b'MM') + struct.pack(endian+'HIH', 42, 8, len(tags))
    for tag, (kind, value) in sorted(tags.items()):
        field = struct.pack(endian+('H' if kind == 3 else 'I'), value).ljust(4, b'\0')
        header += struct.pack(endian+'HHI', tag, kind, 1) + field
    with Image.open(io.BytesIO(header + struct.pack(endian+'I', 0) + encoded)) as image:
        return np.array(image, dtype=np.float32)


def _file_stamp(path):
    """Input identity guard, including preserved-mtime rewrites and replacements."""
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def read_tile(path: Path) -> Tile:
    """Georeferencing of a GeoTIFF from its tags, without decoding the pixels."""
    stamp = _file_stamp(path)
    with Image.open(path) as im:
        scale = im.tag_v2.get(33550)                 # ModelPixelScale
        tie = im.tag_v2.get(33922)                   # ModelTiepoint: (i, j, k, E, N, 0)
        nodata = im.tag_v2.get(42113)                # GDAL_NODATA, text
        if not scale or not tie:
            raise ValueError(f'{path.name}: not a georeferenced GeoTIFF')
        if abs(scale[0] - scale[1]) > 1e-9:
            raise ValueError(f'{path.name}: pixels are not square')
        ncols, nrows = im.size
        tags = im.tag_v2
        layout = None
        if (tags.get(258) == (32,) and tags.get(339) == (3,) and
                tags.get(277, 1) == 1 and tags.get(262, 1) == 1 and
                tags.get(284, 1) == 1 and tags.get(274, 1) == 1 and
                tags.get(259, 1) in (1, 5, 8, 32946, 32773)):
            tiled = 324 in tags
            width = int(tags[322]) if tiled else ncols
            height = int(tags[323]) if tiled else int(tags.get(278, nrows))
            if width <= 0 or height <= 0:
                raise ValueError(f'{path.name}: invalid lidar TIFF block dimensions')
            offsets = tuple(tags[324 if tiled else 273])
            counts = tuple(tags[325 if tiled else 279])
            blocks = ((ncols+width-1)//width) * ((nrows+height-1)//height)
            if len(offsets) != blocks or len(counts) != blocks:
                raise ValueError(f'{path.name}: invalid lidar TIFF storage layout')
            with path.open('rb') as stream:
                endian = '<' if stream.read(2) == b'II' else '>'
            layout = dict(width=width, height=height, offsets=offsets, counts=counts,
                          compression=tags.get(259, 1), predictor=tags.get(317, 1),
                          fillorder=tags.get(266, 1), tiled=tiled, endian=endian)
    tile = Tile(path, float(tie[3]), float(tie[4]), ncols, nrows, float(scale[0]),
                float(nodata) if nodata else None, _stamp=stamp, _layout=layout)
    tile.check_unchanged()
    return tile


def tile_origin(e: float, n: float) -> tuple[int, int]:
    """South-west corner of the 5 km DEFRA tile holding (e, n)."""
    return int(math.floor(e / TILE_M) * TILE_M), int(math.floor(n / TILE_M) * TILE_M)


def tiles_for(e0: float, n0: float, e1: float, n1: float) -> list[tuple[int, int]]:
    """South-west corners of every 5 km tile touching the E/N box (plus one metre east and north for bilinear corners)."""
    (a, b), (c, d) = tile_origin(e0, n0), tile_origin(e1 + 1, n1 + 1)
    return [(e, n) for e in range(a, c + 1, TILE_M) for n in range(b, d + 1, TILE_M)]


TILE_MB = 75                            # rough size of one tile zip, for the wait warnings
PROGRESS_EVERY_S = 5                    # seconds between byte-progress lines on a long download


def _read_with_progress(r, label: str) -> bytes:
    """Read a response in chunks, printing 'label  done/total MB' to stderr every few seconds."""
    total = int(r.headers.get('Content-Length') or 0)
    parts, done, last = [], 0, time.monotonic()
    while chunk := r.read(1 << 20):
        parts.append(chunk)
        done += len(chunk)
        if time.monotonic() - last >= PROGRESS_EVERY_S:
            last = time.monotonic()
            of = f'/{total / 1e6:.0f}' if total else ''
            print(f'    {label}  {done / 1e6:.0f}{of} MB', file=sys.stderr, flush=True)
    if total and done != total:
        raise urllib.error.URLError(f'short read: {done} of {total} bytes')    # retried by _http
    return b''.join(parts)


def _http(url: str, data: bytes | None = None, headers: dict | None = None, tries: int = 3,
          label: str | None = None) -> bytes:
    """GET/POST with retries; ``label`` turns on byte-progress lines (for the big tile zips)."""
    req = urllib.request.Request(url, data=data, headers={'User-Agent': USER_AGENT, **(headers or {})})
    for k in range(tries):
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                return _read_with_progress(r, label) if label else r.read()
        except (urllib.error.URLError, TimeoutError):
            if k == tries - 1:
                raise
            time.sleep(2 ** k)
    raise AssertionError('unreachable')


def catalogue_polygon(e: int, n: int) -> dict:
    """GeoJSON polygon (lon, lat) just inside the 5 km tile at south-west corner (e, n)."""
    from world_frame import osgb_batch_to_wgs84
    a, b, c, d = e + INSET_M, n + INSET_M, e + TILE_M - INSET_M, n + TILE_M - INSET_M
    ll = osgb_batch_to_wgs84([(a, b), (c, b), (c, d), (a, d), (a, b)])
    return {'type': 'Polygon', 'coordinates': [[[lon, lat] for lat, lon in ll]]}


def pick_uri(catalogue: dict, model: str) -> str | None:
    """Download URL for ``model`` at 1 m from a catalogue answer: the latest year, or None if not published here."""
    want = PRODUCTS[model]
    found = {}
    for r in catalogue.get('results', []):
        if r['product']['id'] == want and r['resolution']['id'] == RESOLUTION:
            found[r['year']['id']] = r['uri']
    return f'{found[max(found)]}?{KEY}' if found else None


class DefraLidar:
    """DEFRA composite LIDAR by easting/northing, fetching and caching tiles as needed.

    @param cache: directory for catalogue answers and tiles
    @param download: fetch missing tiles; False raises LookupError for them instead (tests, offline work)
    """
    crs = DEFRA_CRS

    def __init__(self, cache: Path = CACHE, download: bool = True):
        self.cache = Path(cache)
        self.download = download
        self._tiles: dict[str, dict[tuple[int, int], Tile]] = {}

    # ---- cache -----------------------------------------------------------------------------------------------

    def _dir(self, model: str) -> Path:
        return self.cache / model

    def tiles(self, model: str) -> dict[tuple[int, int], Tile]:
        """Cached tiles of one model keyed by south-west corner (re-read when files are added)."""
        d = self._dir(model)
        files = sorted(d.glob('*.tif')) if d.is_dir() else []
        got = self._tiles.get(model, {})
        for tile in got.values():
            tile.check_unchanged()
        have = {t.path for t in got.values()}
        if have != set(files):
            fresh = {}
            for p in files:
                t = next((t for t in got.values() if t.path == p), None) or read_tile(p)
                fresh[(int(round(t.e0)), int(round(t.n0)))] = t
            self._tiles[model] = got = fresh
        return got

    def missing(self, model: str, e0: float, n0: float, e1: float, n1: float) -> list[tuple[int, int]]:
        """Tiles under the box that are not cached for ``model``."""
        have = self.tiles(model)
        return [t for t in tiles_for(e0, n0, e1, n1) if t not in have]

    def tile_status(self, e0: float, n0: float, e1: float, n1: float,
                    models=('DTM', 'DSM')) -> tuple[list[dict], list[Path]]:
        """Read-only readiness metadata for required tiles, including interpolation edges.

        @returns: (missing rows with filename/tile/estimated_mb, cached input paths).
            Never queries the network; filenames may be unknown without a cached catalogue.
        """
        needed = tiles_for(e0, n0, e1, n1)
        missing, paths = [], []
        for model in models:
            cached = self.tiles(model)
            for e, n in needed:
                if (e, n) in cached:
                    paths.append(cached[(e, n)].path)
                    continue
                catalogue = self.cache / 'catalogue' / f'{e}E-{n}N.json'
                uri = pick_uri(json.loads(catalogue.read_text()), model) if catalogue.is_file() else None
                filename = (unquote(Path(urlsplit(uri).path).name) if uri else
                            'provider filename unknown (catalogue not cached)')
                missing.append({'filename': filename, 'tile': f'{model} {e}E-{n}N',
                                'estimated_mb': TILE_MB})
        return missing, paths

    # ---- fetching --------------------------------------------------------------------------------------------

    def catalogue(self, e: int, n: int) -> dict:
        """Catalogue answer for the tile at (e, n), cached as catalogue/<E>E-<N>N.json."""
        p = self.cache / 'catalogue' / f'{e}E-{n}N.json'
        if p.is_file():
            return json.loads(p.read_text())
        body = json.dumps(catalogue_polygon(e, n)).encode()
        raw = _http(CATALOGUE_URL, body, {'Content-type': 'application/geo+json'})
        answer = json.loads(raw)                 # parse before caching so an error page is never stored
        if 'results' not in answer:
            raise RuntimeError(f'DEFRA catalogue gave no results for {e},{n}: {raw[:200]!r}')
        write_json(p, answer)
        return answer

    def fetch_tile(self, model: str, e: int, n: int, step: str = '') -> Path | None:
        """Download the zip for one tile and unpack its GeoTIFF; None when DEFRA publishes none there (sea, Wales).

        @param step: progress prefix such as ``[2/4]``, printed with each status line
        """
        name = f'{model} {e}E-{n}N'
        lead = f'  {step} ' if step else '  '
        if not (self.cache / 'catalogue' / f'{e}E-{n}N.json').is_file():
            print(f'{lead}{name}  looking up in the DEFRA catalogue', file=sys.stderr, flush=True)
        uri = pick_uri(self.catalogue(e, n), model)
        if uri is None:
            return None
        print(f'{lead}{name}  downloading (about {TILE_MB} MB)  {uri.split("?")[0]}', file=sys.stderr, flush=True)
        z = zipfile.ZipFile(io.BytesIO(_http(uri, label=name)))
        out = None
        for member in z.namelist():
            if member.lower().endswith('.tif'):
                dest = self._dir(model) / Path(member).name      # basename only: never trust paths inside a zip
                dest.parent.mkdir(parents=True, exist_ok=True)
                tmp = dest.with_name(dest.name + '.part')
                tmp.write_bytes(z.read(member))
                tmp.replace(dest)
                out = dest
        self._tiles.pop(model, None)
        return out

    def ensure(self, e0: float, n0: float, e1: float, n1: float, models=('DTM', 'DSM')) -> list[tuple[str, int, int]]:
        """Fetch every missing tile under the box. Returns the (model, e, n) with no data published."""
        absent = []
        todo = [(model, e, n) for model in models for e, n in self.missing(model, e0, n0, e1, n1)]
        if todo and not self.download:
            model, e, n = todo[0]
            raise LookupError(f'{model} tile {e}E-{n}N is not cached and download is off')
        if todo:
            print(f'lidar: {len(todo)} tile download(s) needed ({", ".join(models)}; about {TILE_MB} MB each, '
                  f'this can take several minutes)', file=sys.stderr, flush=True)
        began = time.monotonic()
        for i, (model, e, n) in enumerate(todo, 1):
            t0 = time.monotonic()
            if self.fetch_tile(model, e, n, step=f'[{i}/{len(todo)}]') is None:
                absent.append((model, e, n))
                print(f'  [{i}/{len(todo)}] {model} {e}E-{n}N  none published here', file=sys.stderr, flush=True)
            else:
                print(f'  [{i}/{len(todo)}] {model} {e}E-{n}N  done in {time.monotonic() - t0:.0f} s',
                      file=sys.stderr, flush=True)
        if todo:
            print(f'lidar: fetch finished in {time.monotonic() - began:.0f} s', file=sys.stderr, flush=True)
        return absent

    # ---- sampling --------------------------------------------------------------------------------------------

    def readiness_samples(self, e, n):
        """Raw DTM/DSM at shared coordinates, reading each intersecting window once.

        Retains no raster arrays between checks. Scalar extent rejection precedes
        per-column indexing, preserving the normal sampler's tile order and its
        four-corner NaN propagation (including zero-weight no-data corners).
        """
        e, n = np.broadcast_arrays(np.asarray(e, dtype=np.float64), np.asarray(n, dtype=np.float64))
        ce, cn = np.floor(e).astype(np.int64), np.floor(n).astype(np.int64)
        fe, fn = e-ce, n-cn
        corners = [(ce+de, cn+dn) for de, dn in ((0, 0), (0, 1), (1, 1), (1, 0))]
        emin, emax = int(ce.min()), int(ce.max())+1
        nmin, nmax = int(cn.min()), int(cn.max())+1
        result = {}
        for model in ('DTM', 'DSM'):
            values = [np.full(e.shape, np.nan, dtype=np.float64) for _ in corners]
            for tile in self.tiles(model).values():
                tile.check_unchanged()
                if tile.cell != 1:
                    raise ValueError(f'{tile.path.name}: {tile.cell} m pixels, sampling needs 1 m')
                west, north = int(tile.e0), int(tile.n_top)
                if (emax < west or emin >= west+tile.ncols or
                        nmax < north-tile.nrows or nmin >= north):
                    continue
                left, right = max(0, emin-west), min(tile.ncols, emax-west+1)
                top, bottom = max(0, north-nmax-1), min(tile.nrows, north-nmin)
                data = tile.window((left, top, right, bottom))
                for out, (ec, nc) in zip(values, corners):
                    col, row = ec-west, north-nc-1
                    mask = ((col >= 0) & (col < tile.ncols) &
                            (row >= 0) & (row < tile.nrows))
                    out[mask] = data[row[mask]-top, col[mask]-left]
            sw, nw, ne, se = values
            south = sw + (se-sw)*fe
            north = nw + (ne-nw)*fe
            result[model.lower()] = south + (north-south)*fn
        return result

    def _corners(self, model: str, ce: np.ndarray, cn: np.ndarray) -> np.ndarray:
        """Pixel value at integer corner (ce, cn): the pixel spanning [ce, ce+1) x [cn, cn+1). NaN where no tile."""
        out = np.full(ce.shape, np.nan, dtype=np.float64)
        for (te, tn), t in self.tiles(model).items():
            if t.cell != 1:
                raise ValueError(f'{t.path.name}: {t.cell} m pixels, sampling needs 1 m')
            col, row = ce - int(t.e0), int(t.n_top) - cn - 1
            m = (col >= 0) & (col < t.ncols) & (row >= 0) & (row < t.nrows)
            if m.any():
                out[m] = t.pixels(row[m], col[m])
        return out

    def sample(self, model: str, e, n, geocraft: bool = True) -> np.ndarray:
        """Height of ``model`` ('DTM', 'DSM', 'DSM_FIRST') at eastings ``e`` and northings ``n`` (arrays or scalars).

        Bilinear between the four surrounding corners, like Geocraft's raw_en. With ``geocraft`` the pixels are
        rounded to whole metres first and anything below 0 or without data is 0; without it heights are float
        and no-data is NaN. Tiles must already be cached (``ensure``).
        """
        e, n = np.broadcast_arrays(np.asarray(e, dtype=np.float64), np.asarray(n, dtype=np.float64))
        ce, cn = np.floor(e).astype(np.int64), np.floor(n).astype(np.int64)
        fe, fn = e - ce, n - cn

        def corner(de, dn):
            v = self._corners(model, ce + de, cn + dn)
            return np.floor(v + 0.5) if geocraft else v

        sw, nw, ne, se = corner(0, 0), corner(0, 1), corner(1, 1), corner(1, 0)
        south = sw + (se - sw) * fe
        north = nw + (ne - nw) * fe
        h = south + (north - south) * fn
        if geocraft:
            h = np.where(np.isfinite(h) & (h > 0), h, 0.0)
        return h


# Type-facing name for lib/sources/lidar_provider.py (catalogue modules.tiles).
LidarTiles = DefraLidar


# ---- the Minecraft frame (offsets from the active world's world frame) ------------------------------------------

def mc_box_en(x0: int, z0: int, x1: int, z1: int) -> tuple[float, float, float, float]:
    """E/N box (south-west, north-east) of an inclusive block box; north is -Z."""
    from osgb import to_osgb
    ea, na = to_osgb(x0, z1)
    eb, nb = to_osgb(x1, z0)
    return ea, na, eb, nb


def mc_heights(lidar: DefraLidar, x0: int, z0: int, x1: int, z1: int, sea_level: int | None = None,
               geocraft: bool = True) -> dict:
    """Per-column heights for an inclusive block box, arrays indexed [x - x0, z - z0].

    @param sea_level: block Y of DTM 0 (default: y_offset from config/world-frame.json)
    @returns: dtm, dsm (metres), diff and feature (same array: int(dsm - dtm), never below 0),
              ground_y (sea_level + int(dtm)), top_y (ground_y + diff)
    """
    from world_frame import load_frame, mc_grid_to_en
    f = load_frame()
    if sea_level is None:
        sea_level = f.y_offset
    xs, zs = np.meshgrid(np.arange(x0, x1 + 1), np.arange(z0, z1 + 1), indexing='ij')
    e, n = mc_grid_to_en(xs, zs, f)
    dtm = lidar.sample('DTM', e, n, geocraft)
    dsm = lidar.sample('DSM', e, n, geocraft)
    diff = np.maximum(np.trunc(dsm - dtm), 0)         # DSM can sit below DTM in the composites: nothing stands there
    ground = sea_level + np.trunc(dtm)
    if geocraft:                                      # no NaN possible: whole-block integers
        diff, ground = diff.astype(np.int64), ground.astype(np.int64)
    return {'dtm': dtm, 'dsm': dsm, 'diff': diff, 'feature': diff, 'ground_y': ground, 'top_y': ground + diff}


def mc_readiness_heights(lidar: DefraLidar, x0: int, z0: int, x1: int, z1: int):
    """Raw sampling-edge heights without full-tile decoding or block derivations."""
    from world_frame import mc_grid_to_en
    xs, zs = np.meshgrid(np.arange(x0, x1+1), np.arange(z0, z1+1), indexing='ij')
    return lidar.readiness_samples(*mc_grid_to_en(xs, zs))


def _bbox_from_args(a) -> tuple[int, int, int, int]:
    if a.cell:
        return cellmath.bounds(cellmath.parse_cell(a.cell), a.margin)
    parts = [int(p) for p in a.bbox_mc.split(',')]
    if len(parts) != 4:
        raise SystemExit('--bbox-mc wants x0,z0,x1,z1')
    return min(parts[0], parts[2]), min(parts[1], parts[3]), max(parts[0], parts[2]), max(parts[1], parts[3])


def main(argv: list[str] | None = None) -> int:
    ap = make_parser(__doc__)
    sub = ap.add_subparsers(dest='cmd', required=True)
    for name in ('tiles', 'fetch'):
        p = sub.add_parser(name)
        g = p.add_mutually_exclusive_group(required=True)
        g.add_argument('--cell', help='coverage cell tx,tz')
        g.add_argument('--bbox-mc', help='x0,z0,x1,z1 inclusive blocks')
        p.add_argument('--margin', type=int, default=0, help='grow the cell by this many blocks')
        p.add_argument('--cache', type=Path, default=CACHE)
    pr = sub.add_parser('probe')
    pr.add_argument('xz', help='x,z block column')
    pr.add_argument('--cache', type=Path, default=CACHE)
    pr.add_argument('--float', action='store_true', help='float heights, not Geocraft whole-metre rounding')
    a = ap.parse_args(argv)

    if a.cmd == 'probe':
        x, z = (int(v) for v in a.xz.split(','))
        lidar = DefraLidar(a.cache, download=False)
        try:
            lidar.ensure(*mc_box_en(x, z, x, z))
        except LookupError as exc:
            print(f'{exc}; run fetch first', file=sys.stderr)
            return 1
        h = mc_heights(lidar, x, z, x, z, geocraft=not a.float)
        # Prefer diff in the printed keys; feature stays for older readers (same value).
        keys = ('dtm', 'dsm', 'diff', 'feature', 'ground_y', 'top_y')
        print(json.dumps({k: float(h[k][0, 0]) for k in keys} | {'x': x, 'z': z}))
        return 0

    box = _bbox_from_args(a)
    en = mc_box_en(*box)
    lidar = DefraLidar(a.cache, download=a.cmd == 'fetch')
    if a.cmd == 'tiles':
        for model in ('DTM', 'DSM'):
            gone = set(lidar.missing(model, *en))
            for t in tiles_for(*en):
                print(f'{model} {t[0]}E-{t[1]}N  {"MISSING" if t in gone else "cached"}')
        return 0
    if a.cmd == 'fetch':
        absent = lidar.ensure(*en)
        for m, e, n in absent:
            print(f'no {m} published for {e}E-{n}N', file=sys.stderr)
        return 1 if absent else 0
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
