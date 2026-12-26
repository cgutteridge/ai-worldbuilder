"""A neighbour's fringe on the plan list leaves finished layers alone (task 796). Synthetic only."""
from __future__ import annotations

import unittest

from cell_journal import Build, Note, Undo
from cell_readiness import ReadinessPolicy, format_readiness
from journal_testkit import JournalWorld
from test_cell_readiness import Evidence

BRICKS, GRASS = 'minecraft:bricks', 'minecraft:grass_block'
# Cell (0,0) ends at x=127. The wing's walls stand in cell (1,0); only its eaves cross the line.
WALLS = {(130, y, 5): BRICKS for y in (61, 62, 63)}
EAVES = {(127, 66, 5): BRICKS}


class FringeRelistingTest(unittest.TestCase):
    def setUp(self):
        self.world = JournalWorld()
        self.world.__enter__()
        self.addCleanup(self.world.__exit__)
        self.policy = ReadinessPolicy(self.world.reg, Evidence())
        self.world.seed((0, 0), ground=True)
        self.policy.validate((0, 0))
        self.world.reg.build_policy = self.policy.enforce
        self.world.seed((0, 0), trees=True, decor=True)
        self.world.reg.build_policy = None          # the neighbour is built on its own account

    def wing(self, cells=None, apply=None):
        return self.world.reg.change(Build('wing', 'feature', cells or {**WALLS, **EAVES}, cell=(1, 0)),
                                     apply or self.world.apply)

    def assertStatus(self, **expected):
        self.policy.validate((0, 0))
        report = self.policy.check((0, 0))
        got = {layer: report['layer_states'][layer]['status'] for layer in expected}
        self.assertEqual(got, expected, format_readiness(report))
        return report

    def test_fringe_clear_of_the_layers_leaves_them_current(self):
        self.wing()
        self.assertIn('wing', self.policy.plan_identity((0, 0))['features'])
        self.assertStatus(trees='current', decor='current')
        self.world.reg.change(Undo('wing'), self.world.apply)
        self.assertStatus(trees='current', decor='current')

    def test_fringe_with_a_clear_ground_change_is_only_dirty(self):
        self.wing()
        self.world.build('seed_0_0_ground', 'ground', {(5, 61, 5): GRASS}, cell=(0, 0))
        report = self.assertStatus(trees='dirty', decor='dirty')
        self.assertIn('clear of this layer', report['dirty_layers']['trees']['causes'][0])

    def test_fringe_over_one_layer_column_dirties_that_layer(self):
        self.wing({**WALLS, (1, 66, 8): BRICKS})
        report = self.assertStatus(trees='dirty', decor='current')
        self.assertTrue(report['trees_done'])

    def test_ground_level_reach_into_the_cell_still_dirties(self):
        self.wing({**WALLS, (127, 61, 5): BRICKS})
        self.assertStatus(trees='dirty', decor='dirty')

    def test_fringe_of_a_feature_planned_here_still_dirties(self):
        self.world.reg.change(Note((0, 0), 'plan_feature', 'wing', 'wing'))
        self.wing()
        self.assertStatus(trees='dirty', decor='dirty')

    def test_unfinished_fringe_still_dirties(self):
        self.assertEqual(self.wing(apply=lambda writes: None).status, 'mismatched')
        report = self.policy.check((0, 0))          # validation itself refuses a mismatched apply
        self.assertEqual({s['status'] for s in report['layer_states'].values()}, {'dirty'})


if __name__ == '__main__':
    unittest.main()
