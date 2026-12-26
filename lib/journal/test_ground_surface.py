"""A ground rewrite is judged by the surface standing under each layer (task 781). Synthetic only."""
from __future__ import annotations

import unittest

from cell_journal import Note, Undo
from cell_readiness import ReadinessPolicy, format_readiness
from journal_testkit import JournalWorld
from test_cell_readiness import Evidence

GRASS, STONE, AIR = 'minecraft:grass_block', 'minecraft:stone', 'minecraft:air'
UNDER_TREE, UNDER_DECOR, CLEAR = (1, 8), (2, 9), (5, 5)
BASE = {UNDER_TREE: 60, UNDER_DECOR: 60, CLEAR: 60}


def surface(heights, block=GRASS):
    return {(x, y, z): block for (x, z), y in heights.items()}


class GroundSurfaceTest(unittest.TestCase):
    def setUp(self):
        self.world = JournalWorld()
        self.world.__enter__()
        self.addCleanup(self.world.__exit__)
        self.policy = ReadinessPolicy(self.world.reg, Evidence())
        self.ground(surface(BASE))
        self.policy.validate((0, 0))
        self.world.reg.build_policy = self.policy.enforce
        self.world.seed((0, 0), trees=True, decor=True)

    def ground(self, cells, name='ground'):
        modifies = tuple(n for n in (name, 'seed_0_0_trees', 'seed_0_0_decor') if self.world.reg.recorded(n))
        self.world.build(name, 'ground', cells, cell=(0, 0), modifies=modifies)

    def assertStatus(self, **expected):
        report = self.policy.check((0, 0))
        got = {layer: report['layer_states'][layer]['status'] for layer in expected}
        self.assertEqual(got, expected, format_readiness(report))
        return report

    def test_column_left_out_of_a_rewrite_keeps_its_blocks_and_completion(self):
        self.ground(surface({CLEAR: 60}))
        self.assertStatus(trees='current', decor='current')

    def test_height_change_clear_of_the_layers_says_so(self):
        self.ground(surface({**BASE, CLEAR: 61}))
        report = self.assertStatus(trees='dirty', decor='dirty')
        self.assertTrue(report['trees_done'] and report['decor_done'])
        change, = report['dirty_layers']['trees']['changes']
        self.assertEqual((change['changed_columns'], change['overlap_columns']), (1, 0))
        text = format_readiness(report)
        self.assertIn('changed heights in 1 columns clear of this layer', text)
        self.assertNotIn('; ;', text)
        self.policy.clear_dirty((0, 0), ['trees', 'decor'])
        self.assertStatus(trees='current', decor='current')
        # The inspection is the new reference: the same surface again is no change.
        self.ground(surface({**BASE, CLEAR: 61}))
        self.assertStatus(trees='current', decor='current')

    def test_height_change_under_one_layer_dirties_that_layer(self):
        self.ground(surface({**BASE, UNDER_TREE: 59, UNDER_DECOR: 60}, STONE) | {(1, 60, 8): AIR})
        report = self.assertStatus(trees='dirty', decor='dirty')
        self.assertEqual([report['dirty_layers'][layer]['changes'][0]['overlap_columns']
                          for layer in ('trees', 'decor')], [1, 0])

    def test_block_written_below_a_standing_top_changes_no_height(self):
        self.ground({(5, 59, 5): STONE})
        self.assertStatus(trees='current', decor='current')

    def test_top_cleared_to_air_lowers_the_column(self):
        self.ground({(1, 59, 8): STONE, (1, 60, 8): AIR})
        self.assertStatus(trees='dirty', decor='dirty')

    def test_undone_ground_rebuilt_alike_keeps_completion(self):
        self.world.reg.build_policy = None
        self.world.reg.change(Undo('ground'), self.world.apply)
        self.ground(surface(BASE))
        self.assertStatus(trees='current', decor='current')

    def test_undone_ground_rebuilt_without_a_column_loses_that_surface(self):
        self.world.reg.build_policy = None
        self.world.reg.change(Undo('ground'), self.world.apply)
        self.ground(surface({UNDER_TREE: 60, CLEAR: 60}))
        self.assertStatus(trees='dirty', decor='dirty')

    def test_clear_change_does_not_soften_a_changed_plan_list(self):
        self.world.reg.change(Note((0, 0), 'plan_feature', 'hall', 'hall'))
        self.world.reg.build_policy = None          # the gate would refuse ground before the plan is built
        self.ground(surface({**BASE, CLEAR: 61}))
        self.policy.validate((0, 0))
        report = self.assertStatus(trees='dirty', decor='dirty')
        self.assertIn('plan identity changed', report['layer_states']['trees']['causes'][0])

    def test_blocks_left_standing_by_an_earlier_layer_entry_still_count(self):
        self.world.build('seed_0_0_trees', 'trees', {(7, 61, 7): 'minecraft:oak_log'}, cell=(0, 0))
        self.ground(surface({**BASE, UNDER_TREE: 61}))
        self.assertStatus(trees='dirty', decor='dirty')

    def test_one_cause_for_repeated_clear_rewrites(self):
        for _ in range(2):
            self.ground(surface({**BASE, CLEAR: 61}))
        report = self.assertStatus(trees='dirty')
        self.assertEqual(len(report['dirty_layers']['trees']['causes']), 1)


if __name__ == '__main__':
    unittest.main()
