#!/usr/bin/env python3
"""Unit tests for scripts/tree_review.py (synthetic height maps, no Minecraft).

  python3 -m unittest scripts/test_tree_review.py
"""
import sys
import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import script_env  # noqa: E402

# Lib dirs must stay ahead of scripts/. Otherwise this file imports the CLI
# wrapper, which has no TREE, whenever nothing else has loaded the library yet.
script_env.ensure_import_paths()
import lidar_heightmap as L  # noqa: E402
import tree_review as T  # noqa: E402


def hmap(trees, x0=0, z0=0, ground=55):
    """128x128 height map with a cone-topped tree at each (i, j, height): kind TREE, h = ground + height."""
    n = 128
    h = np.full((n, n), ground, dtype=np.int16)
    base = np.full((n, n), ground, dtype=np.int16)
    kind = np.zeros((n, n), dtype=np.uint8)
    for i, j, ht in trees:
        for di in range(-2, 3):
            for dj in range(-2, 3):
                d = max(abs(di), abs(dj))
                h[i + di, j + dj] = ground + max(1, ht - d)
                kind[i + di, j + dj] = L.TREE
    return {'x0': x0, 'z0': z0, 'h': h, 'base': base, 'roof': np.zeros((n, n), dtype=np.int16), 'kind': kind}


class ReviewTest(unittest.TestCase):
    def verdicts(self, live, pri):
        return sorted((r['verdict'], tuple(r['centre'])) for r in T.review_cell(hmap(live), hmap(pri)))

    def test_diagonal_plateaus_keep_peak_order_for_equal_distance_matching(self):
        heights = np.zeros((32, 32), dtype=np.int16)
        for x, z in ((1, 1), (2, 2), (10, 1), (11, 2), (20, 1), (21, 2), (22, 3)):
            heights[x, z] = 7
        peaks = T.peaks(heights, 0, 0, radius=0)
        self.assertEqual(peaks, [(21, 2, 7), (2, 2, 7), (10, 2, 7)])
        self.assertEqual(T._near((6, 2, 7), peaks, 8), (2, 2, 7))

    def test_matching_crowns_are_ok(self):
        self.assertEqual(self.verdicts([(20, 20, 10)], [(21, 20, 11)]), [('ok', (21, 20))])

    def test_lidar_crown_without_live_is_missing_with_distance(self):
        rows = T.review_cell(hmap([]), hmap([(40, 40, 12)]))
        self.assertEqual([(r['verdict'], r['live_leaf_dist']) for r in rows], [('MISSING', None)])

    def test_live_crown_without_lidar_is_invented(self):
        self.assertEqual(self.verdicts([(60, 60, 12)], []), [('INVENTED', (60, 60))])

    def test_height_difference_is_low_or_high(self):
        self.assertEqual(self.verdicts([(20, 20, 4)], [(20, 20, 12)])[0][0], 'LOW')
        self.assertEqual(self.verdicts([(20, 20, 16)], [(20, 20, 8)])[0][0], 'HIGH')

    def test_shrubs_below_min_peak_are_ignored(self):
        self.assertEqual(self.verdicts([], [(30, 30, 2)]), [])

    def test_marks_skip_ok_and_cover_a_patch(self):
        rows = [{'centre': [10, 10], 'verdict': 'ok'}, {'centre': [20, 20], 'verdict': 'MISSING'}]
        m = T.marks(rows)
        self.assertEqual(len(m), 9)
        self.assertTrue(all(c == '#ff0000' for _x, _z, c in m))

    def test_zone_cells(self):
        self.assertEqual(T.cells_for_zone(6150, -5787, 6349, -5583), [(48, -46), (49, -46), (48, -45), (49, -45), (48, -44), (49, -44)])

    def test_run_batches_live_columns_into_chunk_sized_scans(self):
        calls = []

        def prefetch(positions):
            positions = list(positions)
            calls.append((len(positions), len({p[0] for p in positions})))
            self.assertGreater(calls[0][1], 1,
                               'first live scan must cover a chunk, not one column')

        class World:
            uniform_air = None

            def prefetch(self, positions):
                prefetch(positions)

            def block(self, x, y, z):
                return 'minecraft:stone'

        world = World()
        reference = mock.Mock()
        reference.heightmap.return_value = hmap([])
        with mock.patch('site_kit.World', return_value=world), \
                mock.patch('block_store.LiveBlocks.from_world_config'), \
                mock.patch('lidar_heightmap.reference_world', return_value=reference):
            self.assertEqual(T.run([(0, 0)]), [])
        chunks = [count for count, _width in calls if count > L.TOP]
        self.assertEqual(len(chunks), 64)
        self.assertTrue(all(count <= 16 * 16 * L.TOP for count in chunks))

    def test_chunk_scan_uses_live_store_once_and_preserves_column_classification(self):
        from block_store import LiveBlocks, MemoryBlocks
        from site_kit import World
        from test_block_store import FakeScanMcp
        blocks = {(x, 1, z): 'minecraft:stone' for x in range(-16, 0) for z in range(-16, 0)}
        blocks.update({(-8, y, -8): 'minecraft:oak_log' for y in range(2, 8)})
        blocks[-8, 8, -8] = 'minecraft:oak_leaves'
        fake = FakeScanMcp(blocks)
        region = Path('/synthetic-tree-review/region')
        store = LiveBlocks(region, allowed=[region], identity_check=lambda _region: None, mcp=fake)
        with mock.patch.object(T.cellmath, 'CELL', 16), mock.patch.object(L, 'TOP', 8):
            live = T.live_heightmap(World(store=store), (-1, -1), float('inf'))
            expected = L.heightmap(World(store=MemoryBlocks(blocks, default='air')), (-1, -1))
        for key in ('h', 'base', 'roof', 'kind'):
            np.testing.assert_array_equal(live[key], expected[key])
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(fake.calls[0][1]['limit'], 16 * 16 * 8)

    def test_chunk_timeouts_retry_once_then_report_cell_and_chunk(self):
        world = mock.Mock()
        world.prefetch.side_effect = RuntimeError('block_scan_region main-thread timeout')
        with mock.patch('tree_review.time.monotonic', return_value=0):
            with self.assertRaisesRegex(RuntimeError, r'cell 1,-1, chunk 128,-128, attempt 2.*--budget-seconds'):
                T.live_heightmap(world, (1, -1), 10)
        self.assertEqual(world.prefetch.call_count, 2)

    def test_expired_budget_prevents_scan_and_retry(self):
        world = mock.Mock()
        with mock.patch('tree_review.time.monotonic', return_value=10):
            with self.assertRaisesRegex(RuntimeError, 'command budget exhausted'):
                T.live_heightmap(world, (0, 0), 10)
        world.prefetch.assert_not_called()

    def test_failed_review_writes_no_partial_json_or_marks(self):
        with tempfile.TemporaryDirectory() as tmp:
            marks = Path(tmp) / 'marks.json'
            marks.write_text('existing marks')
            with mock.patch.object(T, 'activate_world_from_args'), \
                    mock.patch.object(T, 'run', side_effect=RuntimeError('scan budget exhausted')), \
                    contextlib.redirect_stdout(io.StringIO()) as output, \
                    contextlib.redirect_stderr(io.StringIO()) as error:
                code = T.main(['--world', 'unit-test', '--cell', '0,0', '--json', '--marks', str(marks)])
            self.assertEqual(code, 2)
            self.assertEqual(output.getvalue(), '')
            self.assertIn('scan budget exhausted', error.getvalue())
            self.assertEqual(marks.read_text(), 'existing marks')


if __name__ == '__main__':
    unittest.main()
