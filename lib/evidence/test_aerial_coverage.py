"""Mosaic coverage and sampling with tiny synthetic images."""
import tempfile
import os
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image
import numpy as np


def _reference_samples(aerial, points, sources, radius=0):
    """Pre-541 sampling algorithm, kept as an independent output oracle."""
    out = {}
    for mosaic in sorted(sources, key=lambda m: (-m.zoom, str(m.path))):
        todo = [p for p in points if p not in out]
        if not todo:
            break
        rgb = aerial.load_rgb(mosaic.path)
        for p, (px, py) in mosaic.pixels(todo).items():
            if not (0 <= px < rgb.shape[1] and 0 <= py < rgb.shape[0]):
                continue
            ix, iy = int(px), int(py)
            win = rgb[max(0, iy - radius):iy + radius + 1,
                      max(0, ix - radius):ix + radius + 1]
            if win.size and (win.any() or not aerial.fill_mask(rgb)[
                    max(0, iy - radius):iy + radius + 1,
                    max(0, ix - radius):ix + radius + 1].all()):
                out[p] = mosaic, px, py, tuple(win.reshape(-1, 3).mean(0) / 255)
    return out


class MosaicCoverageTest(unittest.TestCase):
    def test_discovered_sources_match_original_samples_at_edges_scales_and_zooms(self):
        import aerial_coverage as aerial
        rng = np.random.default_rng(541)
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / 'reference' / 'aerial'
            folder.mkdir(parents=True)
            for zoom, tile, scale in ((19, 0, 1), (19, 1, .5), (18, 0, .5)):
                n = int(256 * scale)
                rgb = rng.integers(0, 256, (n, n, 3), dtype=np.uint8)
                rgb[:n // 2] = 0
                rgb[n // 2, 0] = (1, 0, 0)
                Image.fromarray(rgb).save(folder / f'mosaic-z{zoom}-1x1-{tile}-0.png')
            points = [(x, z) for x in (-.500001, -.5, -.499999, 0, 63.5, 127.5, 128, 255.5)
                      for z in (-.500001, -.5, 0, 63.5, 127.5, 255.5)]
            with mock.patch.object(aerial, 'mc_batch_to_wgs84', side_effect=lambda ps: ps), \
                    mock.patch.object(aerial, 'wgs84_to_wm_global_px',
                                      side_effect=lambda x, z, zoom: (x * 2 ** (zoom - 18),
                                                                    z * 2 ** (zoom - 18))):
                sources = aerial.mosaics(tmp)
                for radius in (0, 1, 2):
                    expected = _reference_samples(aerial, points, sources, radius)
                    self.assertEqual(aerial.samples(points, list(reversed(sources)), radius=radius),
                                     expected)
                columns = aerial.cell_columns((0, 0))
                expected = _reference_samples(aerial, columns, sources)
                self.assertEqual(aerial.coverage_counts((0, 0), sources),
                                 (len(expected), len(columns) - len(expected)))
                self.assertEqual(aerial.samples([], sources), {})

    def test_distant_mosaic_growth_never_adds_decodes_or_coordinate_conversions(self):
        import aerial_coverage as aerial
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / 'reference' / 'aerial'
            folder.mkdir(parents=True)
            # Keep a gap so every source must be considered for each cell.
            for tile in (0, *range(100, 140)):
                Image.new('RGB', (256, 256), (0, 0, 0)).save(
                    folder / f'mosaic-z19-1x1-{tile}-0.png')
            counts = {'crs': 0, 'xyz': 0}

            def crs(points):
                counts['crs'] += 1
                return points

            def xyz(x, z, zoom):
                counts['xyz'] += 1
                return x, z

            with mock.patch.object(aerial, 'mc_batch_to_wgs84', crs), \
                    mock.patch.object(aerial, 'wgs84_to_wm_global_px',
                                      xyz), \
                    mock.patch.object(aerial, 'load_rgb', wraps=aerial.load_rgb) as decode:
                sources = aerial.mosaics(tmp)
                for cells, mosaics in ((2, 1), (2, 10), (2, 41), (4, 20), (10, 41)):
                    counts.update(crs=0, xyz=0)
                    decode.reset_mock()
                    for x in range(cells):
                        self.assertEqual(aerial.coverage_counts((x, 0), sources[:mosaics]), (0, 16384))
                    self.assertEqual(counts['crs'], cells)
                    self.assertEqual(counts['xyz'], cells * 16384)
                    self.assertEqual(decode.call_count, 2)

    def test_multiple_zooms_share_one_crs_batch(self):
        import aerial_coverage as aerial
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / 'reference' / 'aerial'
            folder.mkdir(parents=True)
            for zoom in (18, 19):
                Image.new('RGB', (256, 256), (0, 0, 0)).save(
                    folder / f'mosaic-z{zoom}-1x1-0-0.png')
            points = [(1, 1), (2, 2)]
            with mock.patch.object(aerial, 'mc_batch_to_wgs84', side_effect=lambda ps: ps) as crs, \
                    mock.patch.object(aerial, 'wgs84_to_wm_global_px',
                                      side_effect=lambda x, z, zoom: (x, z)) as xyz:
                self.assertEqual(aerial.samples(points, aerial.mosaics(tmp)), {})
                self.assertEqual(crs.call_count, 1)
                self.assertEqual(xyz.call_count, len(points) * 2)

    def test_snapshot_discovers_headers_once_and_rejects_changes_until_refresh(self):
        import aerial_coverage as aerial
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / 'reference' / 'aerial'
            folder.mkdir(parents=True)
            path = folder / 'mosaic-z19-1x1-0-0.png'
            Image.new('RGB', (256, 256), (1, 1, 1)).save(path)
            with mock.patch.object(aerial, 'mc_batch_to_wgs84', side_effect=lambda ps: ps), \
                    mock.patch.object(aerial, 'wgs84_to_wm_global_px',
                                      side_effect=lambda x, z, zoom: (x, z)), \
                    mock.patch.object(Image, 'open', wraps=Image.open) as opens:
                snapshot = aerial.AerialSnapshot(tmp)
                self.assertEqual(snapshot.coverage_counts((0, 0)), (16384, 0))
                self.assertEqual(snapshot.coverage_counts((1, 0)), (16384, 0))
                self.assertEqual(opens.call_count, 2)  # one header, one RGB decode
                stamp = path.stat()
                Image.new('RGB', (256, 256), (0, 0, 0)).save(path)
                os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
                with self.assertRaisesRegex(ValueError, 'changed since discovery'):
                    snapshot.coverage_counts((0, 0))
                self.assertEqual(aerial.AerialSnapshot(tmp).coverage_counts((0, 0)), (0, 16384))
                path.unlink()
                with self.assertRaises(FileNotFoundError):
                    snapshot.coverage_counts((0, 0))
                path.write_bytes(b'not a readable image')
                with self.assertRaises(OSError):
                    aerial.AerialSnapshot(tmp)

    def test_local_evidence_refresh_discards_discovery_and_rgb_snapshot(self):
        import aerial_coverage as aerial
        from readiness_evidence import LocalEvidence
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'tile.png'
            Image.new('RGB', (128, 128), (1, 1, 1)).save(path)
            source = aerial.Mosaic(path, 19, 0, 0)
            with mock.patch.object(aerial, 'mosaics', side_effect=[[source], []]) as discover, \
                    mock.patch.object(aerial.Mosaic, 'pixels',
                                      lambda self, points: {p: p for p in points}), \
                    mock.patch.object(LocalEvidence, 'lidar_status', return_value=([], [])), \
                    mock.patch.object(LocalEvidence, 'settings_revision', return_value='settings'), \
                    mock.patch('vector_map_clips.vector_map_clip_root', side_effect=FileNotFoundError):
                evidence = LocalEvidence(tmp)
                self.assertEqual(evidence.facts((0, 0))['aerial_covered'], 16384)
                self.assertEqual(evidence.facts((1, 0))['aerial_covered'], 0)
                self.assertEqual(discover.call_count, 1)
                self.assertGreater(evidence._aerial.cache.bytes, 0)
                evidence.refresh()
                self.assertIsNone(evidence._aerial)
                self.assertEqual(evidence.facts((0, 0))['aerial_covered'], 0)
                self.assertEqual(discover.call_count, 2)

    def test_rgb_lru_budget_oversize_and_preserved_timestamp_rewrite(self):
        import aerial_coverage as aerial
        with tempfile.TemporaryDirectory() as tmp:
            paths = [Path(tmp) / f'{i}.bmp' for i in range(4)]
            for path in paths:
                Image.new('RGB', (4, 4), (10, 20, 30)).save(path)
            cache = aerial.RGBCache(max_bytes=96)
            with aerial.rgb_cache(cache=cache):
                first = aerial.load_rgb(paths[0])
                aerial.load_rgb(paths[1])
                self.assertIs(aerial.load_rgb(paths[0]), first)
                aerial.load_rgb(paths[2])
                self.assertEqual(len(cache.arrays), 2)
                self.assertEqual(cache.bytes, 96)
                self.assertFalse(any(key[0] == str(paths[1]) for key in cache.arrays))
                before = paths[0].stat()
                Image.new('RGB', (4, 4), (1, 2, 3)).save(paths[0])
                os.utime(paths[0], ns=(before.st_atime_ns, before.st_mtime_ns))
                self.assertEqual(tuple(aerial.load_rgb(paths[0])[0, 0]), (1, 2, 3))
                self.assertEqual(cache.bytes, 96)
                Image.new('RGB', (8, 8), (1, 2, 3)).save(paths[3])
                aerial.load_rgb(paths[3])
                self.assertEqual(cache.bytes, 96)
                self.assertFalse(any(key[0] == str(paths[3]) for key in cache.arrays))
            with self.assertRaises(ValueError):
                aerial.RGBCache(-1)

    def test_multiple_mosaics_jointly_cover_the_cell_for_tree_sampling(self):
        import aerial_coverage as aerial
        import trees_layer
        with tempfile.TemporaryDirectory() as tmp:
            sources = []
            for offset in (0, 64):
                path = Path(tmp) / f'{offset}.png'
                Image.new('RGB', (64, 128), (60, 100, 40)).save(path)
                sources.append(aerial.Mosaic(path, 19, offset, 0))
            with mock.patch.object(aerial.Mosaic, 'pixels',
                                   lambda self, pts: {p: (p[0] - self.tile_x, p[1]) for p in pts}), \
                    mock.patch.object(aerial, 'mosaics', return_value=sources):
                self.assertEqual(aerial.coverage((0, 0), [sources[0]]), .5)
                self.assertEqual(aerial.coverage((0, 0)), 1.)
                self.assertGreater(trees_layer.cover_grid((0, 0)).min(), .9)

    def test_tree_detection_refuses_missing_aerial_instead_of_returning_zero_crowns(self):
        import aerial_coverage as aerial
        import trees_layer
        with mock.patch.object(aerial, 'mosaics', return_value=[]):
            with self.assertRaisesRegex(aerial.CoverageError,
                                        r'16384 uncovered columns \(0\.0%\)'):
                trees_layer.canopy_grid((53, -43))

    def test_partial_cell_reports_uncovered_count_and_refuses_silent_empty_detection(self):
        import aerial_coverage as aerial
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'mosaic-z19-1x1-0-0.png'
            Image.new('RGB', (64, 128), (60, 100, 40)).save(path)
            mosaic = aerial.Mosaic(path, 19, 0, 0)
            with mock.patch.object(aerial.Mosaic, 'pixels',
                                   lambda self, pts: {p: (p[0], p[1]) for p in pts}):
                self.assertEqual(aerial.coverage((0, 0), [mosaic]), 0.5)
                self.assertEqual(aerial.coverage_counts((0, 0), [mosaic]), (8192, 8192))
                with self.assertRaisesRegex(aerial.CoverageError,
                                            r'8192 uncovered columns \(50\.0%\)'):
                    aerial.require_coverage((0, 0), [mosaic])
                Image.new('RGB', (128, 128), (60, 100, 40)).save(path)
                self.assertEqual(aerial.coverage((0, 0), [mosaic]), 1.0)
                self.assertEqual(len(aerial.sample_rgb((0, 0), [mosaic])), 128 * 128)

    def test_dark_non_black_pixels_count_as_covered(self):
        """Near-black real evidence must not be treated as missing fill (#422)."""
        import aerial_coverage as aerial
        import numpy as np
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'dark.png'
            im = np.zeros((32, 32, 3), dtype=np.uint8)
            im[1, 1] = (1, 1, 1)          # under the old 1% brightness cut
            im[2, 1] = (8, 4, 2)          # dark asphalt-like (row=z, col=x)
            Image.fromarray(im).save(path)
            mosaic = aerial.Mosaic(path, 19, 0, 0)
            with mock.patch.object(aerial.Mosaic, 'pixels',
                                   lambda self, pts: {p: (p[0], p[1]) for p in pts}):
                out = aerial.samples([(1, 1), (1, 2), (20, 20)], [mosaic])
        self.assertIn((1, 1), out)
        self.assertIn((1, 2), out)
        self.assertNotIn((20, 20), out)

    def test_black_pixels_in_dark_ground_count_as_covered(self):
        """Speckle and small clipped-shadow patches are evidence, not missing imagery (#708)."""
        import aerial_coverage as aerial
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'shadow.png'
            im = np.full((128, 128, 3), 6, dtype=np.uint8)
            im[::3, ::3] = 0                       # speckle
            im[40:55, 40:55] = 0                   # patch one pixel short of fill
            im[80:84, :] = 0                       # long thin shadow line
            Image.fromarray(im).save(path)
            mosaic = aerial.Mosaic(path, 19, 0, 0)
            with mock.patch.object(aerial.Mosaic, 'pixels',
                                   lambda self, pts: {p: (p[0], p[1]) for p in pts}):
                self.assertEqual(aerial.coverage_counts((0, 0), [mosaic]), (16384, 0))
                for radius in (0, 2):
                    out = aerial.samples([(0, 0), (47, 47), (60, 81)], [mosaic], radius=radius)
                    self.assertEqual(len(out), 3)
                self.assertEqual(out[(47, 47)][3], (0.0, 0.0, 0.0))

    def test_solid_black_fill_is_a_gap_even_beside_dark_ground(self):
        import aerial_coverage as aerial
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'gap.png'
            im = np.full((128, 128, 3), 6, dtype=np.uint8)
            im[:, :32] = 0                         # missing strip at the image edge
            im[60:76, 60:76] = 0                   # smallest hole that reads as fill
            im[100, 100] = 0                       # real black speckle
            Image.fromarray(im).save(path)
            mosaic = aerial.Mosaic(path, 19, 0, 0)
            with mock.patch.object(aerial.Mosaic, 'pixels',
                                   lambda self, pts: {p: (p[0], p[1]) for p in pts}):
                gap = 128 * 32 + 16 * 16
                self.assertEqual(aerial.coverage_counts((0, 0), [mosaic]), (16384 - gap, gap))
                points = [(0, 0), (67, 67), (100, 100)]
                for radius in (0, 2):
                    self.assertEqual(set(aerial.samples(points, [mosaic], radius=radius)),
                                     {(100, 100)})

    def test_near_complete_coverage_names_the_uncovered_column(self):
        """One missing column must not round to a 100.0% blocker (#422)."""
        import aerial_coverage as aerial
        import numpy as np
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'almost.png'
            im = np.full((144, 144, 3), 40, dtype=np.uint8)
            im[128:, 128:] = 0
            Image.fromarray(im).save(path)
            mosaic = aerial.Mosaic(path, 19, 0, 0)
            with mock.patch.object(aerial.Mosaic, 'pixels', lambda self, pts: {
                    p: (130, 130) if p == (0, 0) else p for p in pts}):
                self.assertEqual(aerial.coverage_counts((0, 0), [mosaic]), (16383, 1))
                with self.assertRaisesRegex(aerial.CoverageError,
                                            r'1 uncovered columns \(99\.9939%\)'):
                    aerial.require_coverage((0, 0), [mosaic])

    def test_covering_mosaic_picks_the_finest_one_that_holds_every_point(self):
        import aerial_coverage as aerial
        with tempfile.TemporaryDirectory() as tmp:
            small = Path(tmp) / 'small.png'
            big = Path(tmp) / 'big.png'
            Image.new('RGB', (32, 32), (10, 10, 10)).save(small)
            Image.new('RGB', (128, 128), (10, 10, 10)).save(big)
            sources = [aerial.Mosaic(small, 19, 0, 0), aerial.Mosaic(big, 18, 0, 0)]
            with mock.patch.object(aerial.Mosaic, 'pixels',
                                   lambda self, pts: {p: (p[0], p[1]) for p in pts}):
                mosaic, px = aerial.covering_mosaic([(5, 5), (20, 20)], sources)
                self.assertEqual(mosaic.path, small)
                self.assertEqual(px[(20, 20)], (20, 20))
                mosaic, _ = aerial.covering_mosaic([(5, 5), (100, 100)], sources)
                self.assertEqual(mosaic.path, big)
                self.assertIsNone(aerial.covering_mosaic([(5, 5), (500, 500)], sources))

    def test_rgb_cache_returns_the_same_array_inside_one_run(self):
        import aerial_coverage as aerial
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'tile.png'
            Image.new('RGB', (8, 6), (10, 20, 30)).save(path)
            opens = []
            real_open = Image.open

            def counting_open(file, *args, **kwargs):
                opens.append(Path(file))
                return real_open(file, *args, **kwargs)

            with mock.patch.object(Image, 'open', counting_open):
                with aerial.rgb_cache():
                    first = aerial.load_rgb(path)
                    second = aerial.load_rgb(path)
                self.assertIs(first, second)
                self.assertEqual(opens, [path])
                again = aerial.load_rgb(path)
            self.assertIsNot(again, first)
            self.assertEqual(len(opens), 2)
            self.assertTrue((again == first).all())
            self.assertEqual(tuple(again[0, 0]), (10, 20, 30))

    def test_one_trees_run_decodes_each_mosaic_once(self):
        import aerial_coverage as aerial
        import trees_layer
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'mosaic.png'
            Image.new('RGB', (128, 128), (40, 90, 30)).save(path)
            source = aerial.Mosaic(path, 19, 0, 0)
            opens = []
            real_open = Image.open

            def counting_open(file, *args, **kwargs):
                opens.append(Path(file))
                return real_open(file, *args, **kwargs)

            with mock.patch.object(aerial, 'mosaics', return_value=[source]), \
                    mock.patch.object(aerial.Mosaic, 'pixels',
                                      lambda self, pts: {p: (p[0], p[1]) for p in pts}), \
                    mock.patch.object(Image, 'open', counting_open):
                with aerial.rgb_cache():
                    trees_layer.canopy_grid((0, 0))
                    trees_layer.cover_grid((0, 0))
            self.assertEqual(opens, [path])

