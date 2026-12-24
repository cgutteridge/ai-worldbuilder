"""Local XYZ aerial mosaics: coverage, selection and sampling through the world frame.

Discover both centre-named mosaics and legacy northwest-named mosaics. Images
are never fetched here. Solid blocks of exact black (and RGBA transparent pixels
composited to black by ``load_rgb``) mark no-data; dark real evidence, including
scattered or small patches of exact black, still counts.
"""
from __future__ import annotations

import contextlib
import contextvars
import hashlib
import re
from collections import OrderedDict
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view
from PIL import Image

import cellmath
from script_env import ROOT
from world_frame import mc_batch_to_wgs84, wgs84_to_wm_global_px


class CoverageError(ValueError):
    """A cell lacks usable aerial evidence; an empty detector result would be misleading."""


RGB_CACHE_BYTES = 64 * 1024 * 1024
# Side, in image pixels, of the smallest all-black square that reads as missing imagery.
FILL_SIDE = 16
# Farthest, in blocks, that a planner samples beyond its cell (frontage_profile.MAX_REACH).
READ_MARGIN = 40


def _file_stamp(path):
    stat = Path(path).stat()
    return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


class RGBCache:
    """Run-local LRU of decoded images, bounded by retained array bytes."""

    def __init__(self, max_bytes=RGB_CACHE_BYTES):
        if max_bytes < 0:
            raise ValueError('RGB cache byte budget must be nonnegative')
        self.max_bytes = max_bytes
        self.bytes = 0
        self.arrays = OrderedDict()

    def get(self, key):
        """Return a cached decode and mark it recently used."""
        hit = self.arrays.get(key)
        if hit is not None:
            self.arrays.move_to_end(key)
        return hit

    def put(self, key, rgb):
        """Retain a decode only when it fits the budget; discard stale path versions."""
        for old in list(self.arrays):
            if old[0] == key[0]:
                self.bytes -= self.arrays.pop(old).nbytes
        if rgb.nbytes > self.max_bytes:
            return
        while self.bytes + rgb.nbytes > self.max_bytes:
            _, evicted = self.arrays.popitem(last=False)
            self.bytes -= evicted.nbytes
        self.arrays[key] = rgb
        self.bytes += rgb.nbytes


# Active only inside rgb_cache. None means each load_rgb call decodes again.
_rgb_cache: contextvars.ContextVar[RGBCache | None] = (
    contextvars.ContextVar('aerial_rgb_cache', default=None)
)


@contextlib.contextmanager
def rgb_cache(*, cache=None, max_bytes=RGB_CACHE_BYTES) -> Iterator[None]:
    """Reuse aerial RGB decodes until this planning run ends.

    Nested calls share the outer cache. ``require_coverage`` decodes through
    ``samples``, and a trees grid then samples again and decodes the same
    mosaic in the canopy or cover detector. One cache covers that whole run.

    @returns: context manager; no value
    """
    if _rgb_cache.get() is not None:
        yield
        return
    token = _rgb_cache.set(cache if cache is not None else RGBCache(max_bytes))
    try:
        yield
    finally:
        _rgb_cache.reset(token)


def load_rgb(path: Path) -> np.ndarray:
    """Decoded RGB pixels for ``path``.

    Inside ``rgb_cache``, the same resolved path and file stamp returns the
    same read-only array. Outside a run, every call decodes.

    @param path: local image file
    @returns: uint8 array shaped ``(height, width, 3)``
    """
    cache = _rgb_cache.get()
    key = None
    if cache is not None:
        resolved = Path(path).resolve()
        key = (str(resolved), _file_stamp(resolved))
        hit = cache.get(key)
        if hit is not None:
            return hit
    with Image.open(path) as image:
        rgb = np.array(image.convert('RGB'), dtype=np.uint8, copy=True)
    if cache is not None:
        if _file_stamp(resolved) != key[1]:
            raise ValueError(f'aerial mosaic changed while decoding: {path}')
        rgb.setflags(write=False)
        cache.put(key, rgb)
    return rgb


def fill_mask(rgb: np.ndarray) -> np.ndarray:
    """Pixels that are missing imagery rather than black ground.

    A pixel is fill when it lies in an all-black square of ``FILL_SIDE`` pixels
    (clipped to the image size): absent tiles and padding are solid, while
    clipped shadows are speckled or ragged.

    @param rgb: uint8 array shaped ``(height, width, 3)``
    @returns: boolean array shaped ``(height, width)``
    """
    mask = ~rgb.any(axis=2)
    sides = [min(FILL_SIDE, n) for n in mask.shape]
    for axis, side in enumerate(sides):
        mask = sliding_window_view(mask, side, axis=axis).all(axis=-1)
    for axis, side in enumerate(sides):
        pad = [(side - 1, side - 1) if a == axis else (0, 0) for a in range(2)]
        mask = sliding_window_view(np.pad(mask, pad), side, axis=axis).any(axis=-1)
    return mask


class _Coordinates:
    """One query's canonical CRS conversion, shared by all mosaics and zooms."""

    def __init__(self, points):
        self.points = points
        self.ll = None
        self.by_zoom = {}
        self.bounds = {}

    def global_pixels(self, zoom):
        if zoom not in self.by_zoom:
            if not self.points:
                return {}
            if self.ll is None:
                self.ll = mc_batch_to_wgs84([(x + .5, z + .5) for x, z in self.points])
            self.by_zoom[zoom] = dict(zip(self.points, (
                wgs84_to_wm_global_px(lat, lon, zoom) for lat, lon in self.ll)))
            xs, ys = zip(*self.by_zoom[zoom].values())
            self.bounds[zoom] = min(xs), min(ys), max(xs), max(ys)
        return self.by_zoom[zoom]


_coordinates = contextvars.ContextVar('aerial_coordinates', default=None)


@dataclass(frozen=True)
class Mosaic:
    """One local mosaic, located by XYZ northwest tile and logical tile pixel size."""

    path: Path
    zoom: int
    tile_x: int
    tile_y: int
    scale: float = 1.0
    size: tuple[int, int] | None = field(default=None, compare=False)
    stamp: tuple | None = field(default=None, compare=False, repr=False)

    def image(self):
        """The mosaic as an RGB PIL image."""
        return Image.open(self.path).convert('RGB')

    def pixels(self, points):
        """MC column centres to actual image pixels using the canonical CRS/XYZ functions."""
        coordinates = _coordinates.get() or _Coordinates(points)
        pixels = coordinates.global_pixels(self.zoom)
        return {p: ((px - self.tile_x * 256) * self.scale,
                    (py - self.tile_y * 256) * self.scale)
                for p in points for px, py in [pixels[p]]}


def mosaics(root=None):
    """Discover geolocated mosaic PNGs; malformed mosaic names fail visibly."""
    base = Path(root) if root is not None else Path(ROOT)
    out = []
    pattern = re.compile(r'mosaic-z(\d+)-(\d+)x(\d+)-(centre-)?(\d+)-(\d+)(?:-.*)?\.png$')
    for path in sorted((base / 'reference' / 'aerial').rglob('mosaic-z*.png')):
        if path.stem.endswith(('-mask', '-preview', '-annotated')):
            continue
        m = pattern.fullmatch(path.name)
        if not m:
            raise ValueError(f'aerial mosaic has unknown geolocation: {path}')
        zoom, nx, ny = map(int, m.group(1, 2, 3))
        x, y = map(int, m.group(5, 6))
        if m.group(4):
            x, y = x - nx // 2, y - ny // 2
        stamp = _file_stamp(path)
        with Image.open(path) as im:
            size = im.size
            scale = im.width / (nx * 256)
            if not np.isclose(im.height / (ny * 256), scale):
                raise ValueError(f'aerial mosaic dimensions disagree with XYZ grid: {path}')
        if _file_stamp(path) != stamp:
            raise ValueError(f'aerial mosaic changed while discovering: {path}')
        out.append(Mosaic(path, zoom, x, y, scale, size, stamp))
    return sorted(out, key=lambda m: (-m.zoom, str(m.path)))


def cell_columns(cell, margin=0):
    """Columns in one named cell, with optional sampling margin."""
    x0, z0, x1, z1 = cellmath.bounds(cell)
    return [(x, z) for x in range(x0 - margin, x1 + margin + 1)
            for z in range(z0 - margin, z1 + margin + 1)]


def _sample_pixels(points, sources):
    """Yield in-bounds pixels, filtering discovered image extents before decoding."""
    covered = set()
    if not points:
        return
    point_count = len(set(points))
    coordinates = _Coordinates(points)
    token = _coordinates.set(coordinates)
    try:
        for mosaic in sorted(sources, key=lambda m: (-m.zoom, str(m.path))):
            if len(covered) == point_count:
                break
            rgb = None
            if mosaic.size is None:
                # Hand-constructed sources retain their current dimensions.
                rgb = load_rgb(mosaic.path)
                height, width = rgb.shape[:2]
            else:
                if _file_stamp(mosaic.path) != mosaic.stamp:
                    raise ValueError(f'aerial mosaic changed since discovery: {mosaic.path}')
                width, height = mosaic.size
                coordinates.global_pixels(mosaic.zoom)
                x0, y0, x1, y1 = coordinates.bounds[mosaic.zoom]
                left, top = mosaic.tile_x * 256, mosaic.tile_y * 256
                if ((x1 - left) * mosaic.scale < 0 or (x0 - left) * mosaic.scale >= width
                        or (y1 - top) * mosaic.scale < 0 or (y0 - top) * mosaic.scale >= height):
                    continue
            todo = [p for p in points if p not in covered]
            pixels = {p: (px, py) for p, (px, py) in mosaic.pixels(todo).items()
                      if 0 <= px < width and 0 <= py < height}
            if pixels:
                if rgb is None:
                    rgb = load_rgb(mosaic.path)
                if mosaic.stamp is not None and _file_stamp(mosaic.path) != mosaic.stamp:
                    raise ValueError(f'aerial mosaic changed while sampling: {mosaic.path}')
                yield mosaic, pixels, rgb, covered
    finally:
        _coordinates.reset(token)


def samples(points, sources, *, radius=0):
    """Best-resolution usable sample per column as ``(mosaic, px, py, RGB)``.

    Multiple mosaics may jointly cover a cell. Later sources only fill gaps.
    A column is no-data only when every pixel in its sample window is black fill
    (see ``fill_mask``; ``radius`` widens that window); dark evidence counts.
    """
    out = {}
    for mosaic, pixels, rgb, covered in _sample_pixels(list(points), sources):
        fill = None
        for p, (px, py) in pixels.items():
            ix, iy = int(px), int(py)
            window = (slice(max(0, iy - radius), iy + radius + 1),
                      slice(max(0, ix - radius), ix + radius + 1))
            win = rgb[window]
            if win.size == 0:
                continue
            if not win.any():
                if fill is None:
                    fill = fill_mask(rgb)
                if fill[window].all():
                    continue
            colour = tuple(win.reshape(-1, 3).mean(0) / 255)
            out[p] = mosaic, px, py, colour
            covered.add(p)
    return out


def covering_mosaic(points, sources=None):
    """Finest local mosaic whose image holds every point, with the points' pixels.

    @param points: MC columns (their centres are located, as in ``Mosaic.pixels``)
    @param sources: mosaics to choose from; default every local mosaic
    @returns: ``(mosaic, {point: (px, py)})``, or None when no single mosaic covers them all
    """
    points = list(points)
    for mosaic in (mosaics() if sources is None else sorted(
            sources, key=lambda m: (-m.zoom, str(m.path)))):
        with Image.open(mosaic.path) as im:
            width, height = im.size
        pixels = mosaic.pixels(points)
        if all(0 <= px < width and 0 <= py < height for px, py in pixels.values()):
            return mosaic, pixels
    return None


def _usable_pixels(points, sources):
    """Yield ``(columns, xy, usable, rgb)`` per contributing mosaic, finest first.

    ``usable`` marks the columns whose pixel is imagery rather than fill; only those
    are withheld from later mosaics.
    """
    for _, pixels, rgb, covered in _sample_pixels(points, sources):
        keys = list(pixels)
        xy = np.asarray(list(pixels.values()), dtype=int)
        usable = rgb[xy[:, 1], xy[:, 0]].any(axis=1)
        if not usable.all():
            usable |= ~fill_mask(rgb)[xy[:, 1], xy[:, 0]]
        covered.update(p for p, present in zip(keys, usable) if present)
        yield keys, xy, usable, rgb


def coverage_counts(cell, sources=None):
    """Covered and uncovered column counts for a named cell.

    @param cell: ``(tx, tz)`` cell address
    @param sources: mosaics to sample; default every local mosaic
    @returns: ``(covered, uncovered)`` integer column counts
    """
    points = cell_columns(cell)
    covered = set()
    for keys, _, usable, _ in _usable_pixels(points, mosaics() if sources is None else sources):
        covered.update(p for p, present in zip(keys, usable) if present)
    return len(covered), len(points) - len(covered)


def content_digest(cell, sources=None, *, margin=READ_MARGIN):
    """Identity of the imagery planners read for a cell, whichever files hold it.

    One pixel per column of the cell and its read margin, from the mosaic that
    ``samples`` would choose. Another copy of the same tiles (a neighbouring cell's
    overlapping mosaic) leaves it unchanged; imagery elsewhere is never opened.

    @param cell: ``(tx, tz)`` cell address
    @param sources: mosaics to sample; default every local mosaic
    @param margin: blocks beyond the cell that count
    @returns: hex digest, or None when no column has imagery
    """
    points = cell_columns(cell, margin)
    index = {p: i for i, p in enumerate(points)}
    values = np.zeros((len(points), 4), dtype=np.uint8)
    for keys, xy, usable, rgb in _usable_pixels(points, mosaics() if sources is None else sources):
        at = np.asarray([index[p] for p in keys])[usable]
        values[at, :3] = rgb[xy[usable, 1], xy[usable, 0]]
        values[at, 3] = 1
    return hashlib.sha256(values.tobytes()).hexdigest() if values[:, 3].any() else None


class AerialSnapshot:
    """Discovered image extents and a bounded decode cache for one evidence audit."""

    def __init__(self, root, *, max_bytes=RGB_CACHE_BYTES):
        self.sources = mosaics(root)
        self.cache = RGBCache(max_bytes)

    def coverage_counts(self, cell):
        """Covered/uncovered counts without rediscovering image headers per cell."""
        with rgb_cache(cache=self.cache):
            return coverage_counts(cell, self.sources)

    def content_digest(self, cell):
        """:func:`content_digest` over this audit's mosaics and decode cache."""
        with rgb_cache(cache=self.cache):
            return content_digest(cell, self.sources)


def coverage_fraction_text(covered: int, uncovered: int) -> str:
    """Fraction label that does not round a near-miss up to ``100.0%``.

    @param covered: columns with usable aerial evidence
    @param uncovered: columns still missing evidence
    @returns: percentage string for blockers and reports
    """
    total = covered + uncovered
    if not total:
        return '0.0%'
    fraction = covered / total
    text = f'{fraction:.1%}'
    if uncovered and text == '100.0%':
        return f'{fraction:.4%}'
    return text


def coverage(cell, sources=None):
    """Fraction of the cell's columns covered by the union of usable local mosaics."""
    covered, uncovered = coverage_counts(cell, sources)
    total = covered + uncovered
    return covered / total if total else 0.0


def require_coverage(cell, sources=None):
    """Return selected sources or raise with uncovered count and fraction; never download."""
    sources = mosaics() if sources is None else sources
    covered, uncovered = coverage_counts(cell, sources)
    if uncovered:
        raise CoverageError(
            f'needs-prep: aerial coverage {uncovered} uncovered columns '
            f'({coverage_fraction_text(covered, uncovered)}) for cell '
            f'{cell[0]},{cell[1]}; a locally cached mosaic covering the rest '
            f'is required (no implicit download)')
    return sources


def sample_rgb(cell, sources=None, *, margin=0):
    """RGB in [0,1] by MC column; refuse incomplete core-cell evidence."""
    sources = require_coverage(cell, sources)
    return {p: sample[3] for p, sample in samples(cell_columns(cell, margin), sources, radius=2).items()}


def cell_image(cell, sources=None):
    """North-up cell image assembled from every contributing local mosaic."""
    rgb = sample_rgb(cell, sources)
    x0, z0, x1, z1 = cellmath.bounds(cell)
    pixels = np.zeros((z1 - z0 + 1, x1 - x0 + 1, 3), dtype=np.uint8)
    for (x, z), colour in rgb.items():
        pixels[z - z0, x - x0] = np.asarray(colour) * 255
    return Image.fromarray(pixels)
