"""Built structure ground from synthetic journal ownership, never a live world."""
from __future__ import annotations

import unittest

from built_surface import BuiltSurface
from cell_journal import Build, Undo
from journal_testkit import JournalWorld
import structure_feature as S
from test_structure_feature import footbridge_spec, ground, record, spec_of, way


class ReaderTests(unittest.TestCase):
    def test_top_owned_solid_with_provenance_and_lidar_fallback(self):
        with JournalWorld() as jw:
            jw.build('railway_a', 'feature', {(1, 12, 1): 'minecraft:stone',
                                            (1, 13, 1): 'minecraft:rail[shape=east_west]',
                                            (2, 14, 1): 'minecraft:stone'}, cell=(0, 0),
                     meta={'protected_air': [[1, 1, 14, 30]]})
            surface = BuiltSurface({(1, 1): 10, (3, 1): 9}, jw.reg)
            self.assertEqual([surface(x, 1) for x in (1, 2, 3)], [12, 14, 9])
            self.assertEqual(surface.provenance(), [
                {'at': [1, 1], 'level': 12, 'feature': 'railway_a'},
                {'at': [2, 1], 'level': 14, 'feature': 'railway_a'}])

    def test_later_air_clears_remove_top_and_whole_column(self):
        with JournalWorld() as jw:
            jw.build('embankment', 'feature', {(1, 11, 1): 'minecraft:stone',
                                             (1, 12, 1): 'minecraft:stone',
                                             (2, 12, 1): 'minecraft:stone'}, cell=(0, 0))
            jw.build('cutting', 'feature', {(1, 12, 1): 'minecraft:air',
                                          (2, 12, 1): 'minecraft:air',
                                          (3, 30, 1): 'minecraft:cave_air'}, cell=(0, 0),
                     modifies=('embankment',))
            surface = BuiltSurface({(2, 1): 10, (3, 1): 8}, jw.reg)
            self.assertEqual(surface(1, 1), 11)
            self.assertEqual(surface(2, 1), 10)
            self.assertEqual(surface(3, 1), 8)
            self.assertEqual(surface.provenance(), [
                {'at': [1, 1], 'level': 11, 'feature': 'embankment'}])

    def test_undo_restores_lidar_and_layers_never_supply_built_ground(self):
        with JournalWorld() as jw:
            jw.build('ground_a', 'ground', {(1, 20, 1): 'minecraft:stone'}, cell=(0, 0))
            jw.build('platform_a', 'feature', {(1, 12, 1): 'minecraft:smooth_stone'}, cell=(0, 0))
            self.assertEqual(BuiltSurface({(1, 1): 10}, jw.reg)(1, 1), 12)
            jw.reg.change(Undo('platform_a'), jw.apply)
            surface = BuiltSurface({(1, 1): 10}, jw.reg)
            self.assertEqual(surface(1, 1), 10)
            self.assertEqual(surface.provenance(), [])

    def test_mismatched_rebuild_does_not_inherit_the_landed_feature_name(self):
        with JournalWorld() as jw:
            low, high = (1, 12, 1), (1, 30, 1)
            jw.build('platform_a', 'feature', {low: 'minecraft:stone'}, cell=(0, 0))
            ticket = jw.reg.begin(Build('platform_a', 'feature', {high: 'minecraft:stone'}, cell=(0, 0)))
            receipt = ticket.finish(jw.blocks.read_many(ticket.writes.cells))
            self.assertEqual(receipt.status, 'mismatched')
            self.assertEqual(jw.blocks.read(high), 'minecraft:air')
            # Default ownership intentionally retains mismatched intended writes. The surface
            # query must filter their exact owning entry without changing that policy.
            self.assertEqual(jw.reg.owners([(0, 0)]), {
                low: ('platform_a', 'minecraft:stone'), high: ('platform_a', 'minecraft:stone')})
            self.assertEqual(jw.reg.owners([(0, 0)], landed_features_only=True), {
                low: ('platform_a', 'minecraft:stone')})
            self.assertEqual(BuiltSurface({(1, 1): 10}, jw.reg)(1, 1), 12)

    def test_mismatched_same_name_replay_keeps_supersession_and_air_cancellation(self):
        for state in ('minecraft:bricks', 'minecraft:air'):
            with self.subTest(state=state), JournalWorld() as jw:
                pos = (1, 12, 1)
                jw.build('platform_a', 'feature', {pos: 'minecraft:stone'}, cell=(0, 0))
                ticket = jw.reg.begin(Build('platform_a', 'feature', {pos: state}, cell=(0, 0)))
                self.assertEqual(ticket.finish(jw.blocks.read_many(ticket.writes.cells)).status, 'mismatched')
                default = jw.reg.owners([(0, 0)])
                self.assertEqual(default, {} if state == 'minecraft:air' else {pos: ('platform_a', state)})
                # Filtering the mismatched entry must never resurrect the earlier landed owner.
                self.assertEqual(jw.reg.owners([(0, 0)], landed_features_only=True), {})
                self.assertEqual(BuiltSurface({(1, 1): 10}, jw.reg)(1, 1), 10)

    def test_begun_then_landed_same_name_rebuild_and_undo(self):
        with JournalWorld() as jw:
            jw.build('platform_a', 'feature', {(1, 12, 1): 'minecraft:stone'}, cell=(0, 0))
            ticket = jw.reg.begin(Build('platform_a', 'feature', {(1, 30, 1): 'minecraft:stone'}, cell=(0, 0)))
            self.assertEqual(BuiltSurface({(1, 1): 10}, jw.reg)(1, 1), 12)
            ticket.abandon('unwritten fixture')
            jw.build('platform_a', 'feature', {(1, 14, 1): 'minecraft:stone'}, cell=(0, 0))
            self.assertEqual(BuiltSurface({(1, 1): 10}, jw.reg)(1, 1), 14)
            jw.reg.change(Undo('platform_a'), jw.apply)
            self.assertEqual(BuiltSurface({(1, 1): 10}, jw.reg)(1, 1), 10)

    def test_same_name_non_feature_owner_does_not_become_feature_ground(self):
        with JournalWorld() as jw:
            pos = (1, 12, 1)
            jw.build('platform_a', 'feature', {pos: 'minecraft:stone'}, cell=(0, 0))
            jw.build('platform_a', 'other', {pos: 'minecraft:bricks'}, cell=(0, 0))
            self.assertEqual(jw.reg.owners([(0, 0)]), {pos: ('platform_a', 'minecraft:bricks')})
            self.assertEqual(BuiltSurface({(1, 1): 10}, jw.reg)(1, 1), 10)

    def test_bounds_and_owner_filter_do_not_resurrect_cleared_positions(self):
        with JournalWorld() as jw:
            jw.build('platform_a', 'feature', {(1, 12, 1): 'minecraft:stone',
                                              (5, 18, 5): 'minecraft:stone'}, cell=(0, 0))
            jw.build('later_ground', 'other', {(1, 12, 1): 'minecraft:air'}, cell=(0, 0),
                     modifies=('platform_a',))
            surface = BuiltSurface({(1, 1): 10}, jw.reg, box=(0, 0, 2, 2))
            self.assertEqual(surface.columns, {})
            self.assertEqual(surface(1, 1), 10)


class StructureGroundTests(unittest.TestCase):
    def test_footbridge_pier_stands_on_actual_embankment_slope(self):
        spec = footbridge_spec()
        with JournalWorld() as jw:
            # Formation beside the pier is higher; this column is the embankment slope.
            jw.build('railway_embankment', 'feature', {(118, 12, 50): 'minecraft:stone',
                                                      (118, 14, 55): 'minecraft:stone',
                                                      (118, 15, 55): 'minecraft:rail'}, cell=(0, 0))
            site, doc = S.build(spec, jw.reg, ground())
            member = doc['complexes'][0]['members'][0]
            pier = [y for x, y, z, b in member['blocks'] if (x, z) == (118, 50)
                    and b == member['params']['pier_block'] and y < member['level']['underside']]
            self.assertEqual(min(pier), 13)
            self.assertNotIn((118, 12, 50), site.cells)
            provenance = {'at': [118, 50], 'level': 12, 'feature': 'railway_embankment'}
            self.assertIn(provenance, doc['built_surface'])
            self.assertIn(provenance, S.metadata(spec, doc)['built_surface'])

    def test_stair_foot_lands_on_platform_and_undo_moves_back_to_lidar(self):
        ways = [way(1, [(20, 50), (28, 50)], highway='steps', bridge='yes', incline='up',
                    step_count='4')]
        spec = spec_of([{'structure': record(ways, 1)}])
        with JournalWorld() as jw:
            jw.build('landed_platform', 'feature', {(20, 13, 50): 'minecraft:smooth_stone'}, cell=(0, 0))
            _site, built = S.build(spec, jw.reg, ground())
            member = built['complexes'][0]['members'][0]
            self.assertEqual(member['joins'][0]['level'], 13)
            self.assertEqual(member['level']['base'], 13)
            jw.reg.change(Undo('landed_platform'), jw.apply)
            _site, undone = S.build(spec, jw.reg, ground())
            self.assertEqual(undone['complexes'][0]['members'][0]['joins'][0]['level'], 10)
            self.assertEqual(undone['built_surface'], [])

    def test_built_ground_wins_saved_surface_at_crossing_and_cleared_column_falls_back(self):
        spec = footbridge_spec()
        spec['surface'] = [[130, 50, 11]]
        with JournalWorld() as jw:
            jw.build('raised_route', 'feature', {(130, 14, 50): 'minecraft:stone'}, cell=(1, 0))
            _site, built = S.build(spec, jw.reg, ground())
            self.assertEqual(built['complexes'][0]['members'][0]['level']['top'], 20)
            jw.build('route_clear', 'feature', {(130, 14, 50): 'minecraft:air'}, cell=(1, 0),
                     modifies=('raised_route',))
            _site, cleared = S.build(spec, jw.reg, ground())
            self.assertEqual(cleared['complexes'][0]['members'][0]['level']['top'], 17)
            self.assertEqual(cleared['built_surface'], [])


if __name__ == '__main__':
    unittest.main()
