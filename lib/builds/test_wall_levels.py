"""Roof level across a shared wall: one building, neighbours, or unclear (#567)."""
from __future__ import annotations

import math
import unittest

import wall_levels as WL


def block(x0, z0, w=6, d=6):
    return {(x, z) for x in range(x0, x0 + w) for z in range(z0, z0 + d)}


def heights(table):
    """rise_at from {ref-owned x range: metres}: a column's height is that of the first range holding it."""
    def at(cell):
        for (x0, x1), h in table.items():
            if x0 <= cell[0] < x1:
                return h
        return math.nan
    return at


class Verdict(unittest.TestCase):
    def test_thresholds(self):
        self.assertEqual(WL.verdict(0.0), WL.LEVEL)
        self.assertEqual(WL.verdict(WL.LEVEL_MAX), WL.LEVEL)
        self.assertEqual(WL.verdict(1.0), WL.UNCLEAR)
        self.assertEqual(WL.verdict(WL.STEP_MIN), WL.STEP)


class Steps(unittest.TestCase):
    cells = {'wa': block(0, 0), 'wb': block(6, 0), 'wc': block(12, 0)}

    def test_equal_roofs_are_level_and_one_building(self):
        steps = WL.wall_steps(self.cells, heights({(0, 18): 8.0}))
        self.assertEqual([(p['a'], p['b'], p['verdict']) for p in steps],
                         [('wa', 'wb', WL.LEVEL), ('wb', 'wc', WL.LEVEL)])
        self.assertEqual(WL.one_building_groups(steps), [{'refs': ['wa', 'wb', 'wc'], 'conflicts': []}])

    def test_a_roof_step_separates_the_neighbours(self):
        steps = WL.wall_steps(self.cells, heights({(0, 6): 8.0, (6, 18): 4.0}))
        self.assertEqual(steps[0]['verdict'], WL.STEP)
        self.assertEqual(steps[0]['step'], 4.0)
        self.assertEqual(steps[1]['verdict'], WL.LEVEL)
        self.assertEqual(WL.one_building_groups(steps), [{'refs': ['wb', 'wc'], 'conflicts': []}])

    def test_chain_with_a_step_inside_is_reported_as_a_conflict(self):
        def pair(a, b, verdict):
            return {'a': a, 'b': b, 'verdict': verdict, 'level_a': 8.0, 'level_b': 8.0, 'step': 0.0, 'pairs': 9}
        steps = [pair('wa', 'wb', WL.LEVEL), pair('wb', 'wc', WL.LEVEL), pair('wa', 'wc', WL.STEP)]
        self.assertEqual(WL.one_building_groups(steps),
                         [{'refs': ['wa', 'wb', 'wc'], 'conflicts': [('wa', 'wc')]}])
        self.assertIn('not settled', '\n'.join(WL.report_lines(steps)))

    def test_buildings_that_do_not_touch_are_not_paired(self):
        cells = {'wa': block(0, 0), 'wb': block(30, 0)}
        self.assertEqual(WL.wall_steps(cells, heights({(0, 60): 8.0})), [])

    def test_comparison_is_made_across_the_wall_not_between_whole_buildings(self):
        """A is tall at the front and a deep low rear, B is a short low block: whole-building medians differ
        by metres, but at the wall (A's rear half meets B) both sides are low."""
        a, b = block(0, 0, 6, 12), block(6, 0, 6, 4)
        cells = {'wa': a, 'wb': b}

        def rise(cell):
            if cell[0] < 6:
                return 9.0 if cell[1] < 4 else 3.0     # A: tall front (z < 4 meets B), low rear
            return 9.0
        # front of A meets B at z < 4 where both are 9 m; whole-building medians: A 3.0, B 9.0
        self.assertEqual(WL.wall_steps(cells, rise)[0]['verdict'], WL.LEVEL)
        whole = abs(WL._median([rise(c) for c in a]) - WL._median([rise(c) for c in b]))
        self.assertGreaterEqual(whole, WL.STEP_MIN)

    def test_corner_only_contact_is_not_a_wall(self):
        cells = {'wa': block(0, 0), 'wb': block(6, 6)}
        self.assertEqual(WL.wall_steps(cells, heights({(0, 20): 8.0})), [])

    def test_a_short_wall_is_not_measured_and_a_long_one_is(self):
        short = {'wa': block(0, 0, 6, 5), 'wb': block(6, 0, 6, 2)}
        self.assertEqual(WL.wall_steps(short, heights({(0, 20): 8.0})), [])
        long = {'wa': block(0, 0, 6, 8), 'wb': block(6, 0, 6, 8)}
        self.assertEqual(len(WL.wall_steps(long, heights({(0, 20): 8.0}))), 1)

    def test_pairs_count_distinct_columns_once(self):
        steps = WL.wall_steps({'wa': block(0, 0), 'wb': block(6, 0)}, heights({(0, 20): 8.0}))
        self.assertLessEqual(steps[0]['pairs'], 2 * 6 * 2)

    def test_a_strip_with_partly_missing_lidar_uses_the_rest(self):
        def rise(cell):
            return math.nan if cell[1] < 2 else 8.0
        steps = WL.wall_steps({'wa': block(0, 0, 6, 12), 'wb': block(6, 0, 6, 12)}, rise)
        self.assertEqual(steps[0]['verdict'], WL.LEVEL)

    def test_verdict_uses_the_unrounded_step(self):
        steps = WL.wall_steps({'wa': block(0, 0), 'wb': block(6, 0)}, heights({(0, 6): 8.0, (6, 12): 7.38}))
        self.assertEqual(steps[0]['step'], 0.62)
        self.assertEqual(steps[0]['verdict'], WL.UNCLEAR)

    def test_no_lidar_means_no_pair(self):
        self.assertEqual(WL.wall_steps(self.cells, lambda _c: math.nan), [])

    def test_a_gap_of_one_column_still_pairs(self):
        cells = {'wa': block(0, 0), 'wb': block(7, 0)}
        steps = WL.wall_steps(cells, heights({(0, 20): 5.0}))
        self.assertEqual(steps[0]['verdict'], WL.LEVEL)

    def test_report_names_each_pair(self):
        steps = WL.wall_steps(self.cells, heights({(0, 6): 8.0, (6, 18): 4.0}))
        lines = WL.report_lines(steps, {'wa': 'Shop A'})
        self.assertIn('wa Shop A | wb', lines[0])
        self.assertIn('step 4.0 m (step;', lines[0])


class LidarRise(unittest.TestCase):
    """Roof height is the float DSM minus the float DTM, not the truncated block ground."""

    def fake(self, dsm, dtm, kind='f'):
        import numpy as np
        from types import SimpleNamespace

        class Tiles:
            def missing(self, *_a):
                return False
        lp = SimpleNamespace(
            tile_client=lambda download=False: Tiles(), mc_box_en=lambda *a: (0, 0, 1, 1),
            mc_heights_float=lambda *a: {'dsm': np.array(dsm, dtype=kind), 'dtm': np.array(dtm, dtype=kind),
                                         'ground_y': np.zeros_like(np.array(dsm), dtype=int)})
        return lp

    def rise_for(self, dsm, dtm, kind='f'):
        import sys
        from unittest import mock
        with mock.patch.dict(sys.modules, {'lidar_provider': self.fake(dsm, dtm, kind)}):
            return WL.lidar_rise({'wa': {(2, 2)}, 'wb': {(3, 2)}})

    def test_uses_the_float_dtm(self):
        rise = self.rise_for([[20.95] * 6] * 6, [[10.95] * 6] * 6)
        self.assertAlmostEqual(rise((2, 2)), 10.0, places=3)

    def test_roofs_over_a_whole_metre_ground_boundary_stay_level(self):
        dsm = [[19.0] * 6 for _ in range(6)]
        dtm = [[10.95] * 6, [10.95] * 6, [10.95] * 6, [11.05] * 6, [11.05] * 6, [11.05] * 6]
        rise = self.rise_for(dsm, dtm)
        self.assertLessEqual(abs(rise((2, 2)) - rise((3, 2))), 0.2)

    def test_missing_dtm_is_nan_not_a_crash(self):
        rise = self.rise_for([[9.0] * 6] * 6, [[float('nan')] * 6] * 6)
        self.assertTrue(math.isnan(rise((2, 2))))

    def test_whole_metre_heights_are_refused(self):
        with self.assertRaises(SystemExit):
            self.rise_for([[9] * 6] * 6, [[3] * 6] * 6, kind='i')


if __name__ == '__main__':
    unittest.main()
