"""Differential and growth gates for bounded raw lidar readiness sampling."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

import numpy as np
from PIL import Image, TiffImagePlugin

import defra_lidar as dl
from test_defra_lidar import write_tif


def write_tiled(path, grid, endian):
    """Geolocated float32 TIFF with padded 16px raw tiles and explicit byte order."""
    size = 16
    chunks = []
    for y in range(0, grid.shape[0], size):
        for x in range(0, grid.shape[1], size):
            block = np.zeros((size, size), dtype=np.float32)
            part = grid[y:y+size, x:x+size]
            block[:part.shape[0], :part.shape[1]] = part
            chunks.append(block.astype(endian+'f4').tobytes())
    prefix = b'II' if endian == '<' else b'MM'
    directory = TiffImagePlugin.ImageFileDirectory_v2(prefix=prefix)
    for key, value in {256: grid.shape[1], 257: grid.shape[0], 258: (32,),
                       259: 1, 262: 1, 277: 1, 284: 1, 339: (3,),
                       322: size, 323: size, 324: (0,)*len(chunks),
                       325: tuple(map(len, chunks)), 33550: (1., 1., 0.),
                       33922: (0., 0., 0., 100., 140., 0.)}.items():
        directory[key] = value
    offset = 8+len(directory.tobytes(8))
    directory[324] = tuple(offset+index*size*size*4 for index in range(len(chunks)))
    import struct
    path.write_bytes(prefix+struct.pack(endian+'HI', 42, 8)+directory.tobytes(8)+b''.join(chunks))


class ReadinessWindows(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cache = Path(self.tmp.name)

    def tile(self, name='a', e=100, north=108, grid=None):
        if grid is None:
            grid = np.arange(64).reshape(8, 8).astype(np.float32) / 3 - 4
        for model in ('DTM', 'DSM'):
            write_tif(self.cache / model / f'{name}.tif', grid, e, north)

    def compare(self, e, n):
        client = dl.DefraLidar(self.cache, download=False)
        expected = {model.lower(): client.sample(model, e, n, geocraft=False)
                    for model in ('DTM', 'DSM')}
        actual = client.readiness_samples(e, n)
        for model in expected:
            np.testing.assert_array_equal(actual[model], expected[model])

    def test_exact_corners_halo_overlaps_gaps_and_nodata(self):
        grid = np.arange(64).reshape(8, 8).astype(np.float32) / 3 - 4
        grid[1, 2] = -3.4028235e38
        grid[4, 4] = np.inf
        grid[6, 0] = np.nan
        self.tile(grid=grid)
        self.tile('east', e=108)
        self.tile('overlap', e=104, north=112, grid=grid+1)
        e, n = np.meshgrid(np.arange(98, 118, .25), np.arange(98, 114, .5))
        self.compare(e, n)

    def test_blocks_match_full_reader_for_compression_and_nodata(self):
        for compression in ('raw', 'tiff_lzw', 'tiff_adobe_deflate'):
            grid = np.arange(64).reshape(8, 8).astype(np.float32) / 3
            grid[0, 1] = -3.4028235e38
            self.tile(grid=grid)
            for path in self.cache.glob('*/*.tif'):
                with Image.open(path) as image:
                    image.save(path.with_suffix('.part'), format='TIFF',
                               tiffinfo=image.tag_v2, compression=compression)
                path.with_suffix('.part').replace(path)
            e, n = np.meshgrid(np.arange(99, 109, .5), np.arange(99, 109, .25))
            self.compare(e, n)

    def test_tiled_padding_and_both_byte_orders(self):
        grid = np.arange(37*35).reshape(37, 35).astype(np.float32)/7
        grid[15:17, 15:17] = np.nan
        for endian in ('<', '>'):
            for model in ('DTM', 'DSM'):
                path = self.cache / model / 'a.tif'
                path.parent.mkdir(exist_ok=True)
                write_tiled(path, grid, endian)
            e, n = np.meshgrid(np.arange(99, 137, .5), np.arange(102, 141, .5))
            self.compare(e, n)

    @unittest.skipUnless(shutil.which('gdal_translate'), 'optional fixture writer unavailable')
    def test_compressed_tiled_predictors_and_byte_orders(self):
        self.tile(grid=np.arange(37*35).reshape(37, 35).astype(np.float32)/7)
        original = self.cache / 'DTM' / 'a.tif'
        for endian, predictor in (('LITTLE', 1), ('BIG', 2), ('LITTLE', 3)):
            output = self.cache / 'fixture.tif'
            subprocess.run(['gdal_translate', '-q', '-co', 'TILED=YES',
                            '-co', 'BLOCKXSIZE=16', '-co', 'BLOCKYSIZE=16',
                            '-co', 'COMPRESS=LZW', '-co', f'ENDIANNESS={endian}',
                            '-co', f'PREDICTOR={predictor}', str(original), str(output)],
                           capture_output=True, check=True, timeout=30)
            (self.cache / 'DSM' / 'a.tif').write_bytes(output.read_bytes())
            e, n = np.meshgrid(np.arange(99, 137, .5), np.arange(70, 109, .5))
            self.compare(e, n)

    def test_fixed_cell_work_is_independent_of_distant_tiles(self):
        self.tile()
        e, n = np.meshgrid(np.arange(101, 106, .25), np.arange(101, 106, .25))
        for count in (0, 10, 40):
            for index in range(count):
                self.tile(str(index), e=1000+index*10)
            client = dl.DefraLidar(self.cache, download=False)
            windows = []
            original = dl.Tile.window

            def window(tile, box):
                windows.append(box)
                return original(tile, box)

            with mock.patch.object(dl.Tile, 'window', window), \
                    mock.patch.object(dl.Tile, 'data', side_effect=AssertionError('full decode')), \
                    mock.patch.object(dl.np, 'floor', wraps=np.floor) as floors:
                client.readiness_samples(e, n)
            self.assertEqual(floors.call_count, 2)  # shared DTM/DSM coordinate preparation
            self.assertEqual(windows, [(1, 1, 7, 7)] * 2)
            self.assertTrue(all(tile._data is None for model in client._tiles.values()
                                for tile in model.values()))

    def test_proportional_cells_decode_proportional_blocks(self):
        self.tile(grid=np.ones((8, 64), dtype=np.float32))
        for cells in (1, 2, 4):
            client = dl.DefraLidar(self.cache)
            with mock.patch.object(dl, '_decode_block', wraps=dl._decode_block) as decode:
                for x in range(cells):
                    client.readiness_samples([101+x*12.25], [102.25])
            self.assertEqual(decode.call_count, 2*cells)

    def test_readiness_complete_missing_nodata_and_fresh_identity(self):
        import lidar_provider
        import world_frame
        from types import SimpleNamespace
        from readiness_evidence import LocalEvidence
        frame = SimpleNamespace(offset_e=5.25, offset_n=10.75, y_offset=63)
        self.tile(e=0, north=16, grid=np.ones((16, 16), dtype=np.float32))
        with mock.patch.object(lidar_provider, 'load_lidar_module', return_value=dl), \
                mock.patch.object(lidar_provider, 'tile_client',
                                  side_effect=lambda **kw: dl.DefraLidar(self.cache)), \
                mock.patch.object(world_frame, 'load_frame', return_value=frame), \
                mock.patch.object(dl.cellmath, 'bounds', return_value=(0, 0, 3, 3)):
            evidence = LocalEvidence(self.cache)
            complete = evidence.lidar_status((0, 0))
            with mock.patch.object(dl, 'mc_readiness_heights',
                                   side_effect=lambda *args: dl.mc_heights(*args, geocraft=False)):
                self.assertEqual(LocalEvidence(self.cache).lidar_status((0, 0)), complete)
            path = self.cache / 'DSM' / 'a.tif'
            stamp = path.stat()
            self.tile(e=0, north=16, grid=np.full((16, 16), 2, dtype=np.float32))
            os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            evidence.refresh()
            self.assertNotEqual(evidence.lidar_status((0, 0))[1], complete[1])
            grid = np.ones((16, 16), dtype=np.float32)
            grid[5, 5] = np.nan
            self.tile(e=0, north=16, grid=grid)
            with self.assertRaisesRegex(ValueError, 'no-data'):
                LocalEvidence(self.cache).lidar_status((0, 0))
            path.unlink()
            missing, identities = LocalEvidence(self.cache).lidar_status((0, 0))
            self.assertEqual(missing, [{'filename': 'provider filename unknown (catalogue not cached)',
                                        'tile': 'DSM 0E-0N', 'estimated_mb': dl.TILE_MB}])
            self.assertEqual(len(identities), 1)

    def test_mc_raw_frame_and_fractional_offsets_match(self):
        import world_frame
        from types import SimpleNamespace
        self.tile()
        frame = SimpleNamespace(offset_e=101.25, offset_n=106.75, y_offset=63,
                                crs='EPSG:27700')
        client = dl.DefraLidar(self.cache, download=False)
        with mock.patch.object(world_frame, 'load_frame', return_value=frame):
            expected = dl.mc_heights(client, -1, -1, 4, 4, geocraft=False)
            actual = dl.mc_readiness_heights(client, -1, -1, 4, 4)
        for key in actual:
            np.testing.assert_array_equal(actual[key], expected[key])

    def test_non_unit_scale_is_rejected_even_when_distant(self):
        self.tile()
        self.tile('distant', e=1000)
        path = self.cache / 'DSM' / 'distant.tif'
        with Image.open(path) as image:
            tags = dict(image.tag_v2)
            tags[33550] = (2., 2., 0.)
            image.save(path.with_suffix('.part'), format='TIFF', tiffinfo=tags)
        path.with_suffix('.part').replace(path)
        with self.assertRaisesRegex(ValueError, 'sampling needs 1 m'):
            dl.DefraLidar(self.cache).readiness_samples([101.5], [102.5])

    def test_snapshot_rejects_same_timestamp_rewrite_and_missing_distant_input(self):
        self.tile()
        self.tile('distant', e=1000)
        for change in ('rewrite', 'remove'):
            self.tile('distant', e=1000)
            client = dl.DefraLidar(self.cache)
            client.tiles('DTM')
            path = self.cache / 'DTM' / 'distant.tif'
            stamp = path.stat()
            if change == 'rewrite':
                path.write_bytes(path.read_bytes() + b'changed')
                os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            else:
                path.unlink()
            with self.assertRaises((ValueError, FileNotFoundError)):
                client.readiness_samples([101.5], [102.5])

    def test_unreadable_and_corrupt_block_fail_closed(self):
        self.tile()
        tile = dl.read_tile(self.cache / 'DTM' / 'a.tif')
        with mock.patch.object(dl.Image, 'open', side_effect=OSError('unreadable')):
            with self.assertRaisesRegex(OSError, 'unreadable'):
                tile.window((1, 1, 3, 3))
        with self.assertRaises((ValueError, OSError)):
            dl._decode_block(b'corrupt', 8, 8, tile._layout)

    def test_content_change_during_block_decode_fails_closed(self):
        self.tile()
        tile = dl.read_tile(self.cache / 'DTM' / 'a.tif')
        original = dl._decode_block

        def changed(*args):
            block = original(*args)
            stamp = tile.path.stat()
            tile.path.write_bytes(tile.path.read_bytes()+b'changed')
            os.utime(tile.path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            return block

        with mock.patch.object(dl, '_decode_block', changed), \
                self.assertRaisesRegex(ValueError, 'input changed'):
            tile.window((1, 1, 3, 3))

    def test_unsupported_layout_uses_public_crop_without_retained_data(self):
        self.tile()
        tile = dl.read_tile(self.cache / 'DTM' / 'a.tif')
        expected = tile.window((1, 1, 3, 3))
        tile._layout = None
        with mock.patch.object(dl, '_decode_block', side_effect=AssertionError('block path')):
            np.testing.assert_array_equal(tile.window((1, 1, 3, 3)), expected)
        self.assertIsNone(tile._data)


if __name__ == '__main__':
    unittest.main()
