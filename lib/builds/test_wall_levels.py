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
        """Tall front, low rear on both: whole-building medians differ, the wall's two sides agree."""
        a, b = block(0, 0, 6, 12), block(6, 0, 6, 12)
        cells = {'wa': a, 'wb': b}

        def rise(cell):
            return 9.0 if cell[1] < 6 else 3.0
        steps = WL.wall_steps(cells, rise)
        self.assertEqual(steps[0]['verdict'], WL.LEVEL)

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


if __name__ == '__main__':
    unittest.main()
