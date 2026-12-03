"""Coverage queries load only spatially relevant plans and follow latest live geometry."""
from types import SimpleNamespace
import unittest
from unittest import mock

from cell_journal import Build, Undo
from feature_coverage import FeatureCoverage
from journal_testkit import JournalWorld


class FeatureCoverageTest(unittest.TestCase):
    def test_unrelated_plans_are_not_decoded_and_queries_reuse_loaded_plan(self):
        entries = [SimpleNamespace(kind='build', pass_='feature', status='landed', undone=False,
                                   plan=f'plan_{i}', cells=((i, 0),)) for i in range(10000)]
        reg = SimpleNamespace(cell_size=128, entries=lambda: entries,
                              recorded=mock.Mock(return_value={(3, 60, 4): 'stone'}))
        covered = FeatureCoverage(reg)
        self.assertIn((3, 4), covered)
        self.assertNotIn((4, 4), covered)
        reg.recorded.assert_called_once_with('plan_0')
        self.assertNotIn((-1, -1), covered)
        reg.recorded.assert_called_once()

    def test_matches_historical_union_after_reapply_and_undo(self):
        with JournalWorld() as world:
            reg = world.reg
            world.reg.change(Build('pond', 'feature', {(3, 60, 4): 'minecraft:stone'},
                                   cell=(0, 0)), world.apply)
            world.reg.change(Build('pond', 'feature', {(130, 60, 4): 'minecraft:stone'},
                                   cell=(1, 0)), world.apply)
            world.reg.change(Build('other', 'other', {(5, 60, 5): 'minecraft:stone'},
                                   cell=(0, 0)), world.apply)
            for undo in (False, True):
                if undo:
                    reg.change(Undo('pond'), world.apply)
                expected = set()
                for e in reg.entries():
                    if e.kind == 'build' and e.pass_ == 'feature' and not e.undone and e.status == 'landed':
                        expected.update((x, z) for x, _y, z in (reg.recorded(e.plan) or {}))
                covered = FeatureCoverage(reg)
                for point in ((3, 4), (130, 4), (5, 5), (-1, -1)):
                    self.assertEqual(point in covered, point in expected)

    def test_latest_live_geometry_is_indexed_even_when_not_landed_or_feature(self):
        # Preserve recorded(plan)'s semantics rather than indexing an earlier landed footprint.
        old = SimpleNamespace(kind='build', pass_='feature', status='landed', undone=False,
                              plan='pond', cells=((0, 0),))
        new = SimpleNamespace(kind='build', pass_='other', status='begun', undone=False,
                              plan='pond', cells=((1, 0),))
        reg = SimpleNamespace(cell_size=128, entries=lambda: [old, new],
                              recorded=mock.Mock(return_value={(130, 60, 4): 'stone'}))
        covered = FeatureCoverage(reg)
        self.assertNotIn((3, 4), covered)
        reg.recorded.assert_not_called()
        self.assertIn((130, 4), covered)
        self.assertEqual(covered.count_spans([(4, 0, 150)]), 1)

    def test_membership_uses_registry_grid_for_metadata_index(self):
        entry = SimpleNamespace(kind='build', pass_='feature', status='landed', undone=False,
                                plan='pond', cells=((1, 0),))
        reg = SimpleNamespace(cell_size=64, entries=lambda: [entry],
                              recorded=lambda name: {(65, 60, 4): 'stone'})
        coverage = FeatureCoverage(reg)
        self.assertIn((65, 4), coverage)
        self.assertEqual(coverage.count_spans([(4, 64, 70)]), 1)

    def test_local_evidence_keeps_neighbour_and_refreshes_coverage_after_undo(self):
        from readiness_evidence import LocalEvidence
        with JournalWorld() as world:
            ring = [(125, 20), (135, 20), (135, 30), (125, 30)]
            evidence = LocalEvidence(world.root)
            evidence._index = SimpleNamespace(areas=[([ring], {'natural': 'water', 'osm_way_id': '7'})],
                                              buildings=[], streets=[])
            world.build('east', 'feature', {(x, 60, z): 'minecraft:stone'
                                            for x in range(128, 135) for z in range(20, 30)}, cell=(1, 0))
            world.build('far', 'feature', {(1024, 60, 0): 'minecraft:stone'}, cell=(8, 0))
            with mock.patch.object(world.reg, 'recorded', wraps=world.reg.recorded) as recorded:
                west = evidence.candidates(world.reg, (0, 0))
                self.assertEqual([(b['id'], b['area']) for b in west], [('w7_0_0', 30)])
                recorded.assert_not_called()
                self.assertEqual(evidence.candidates(world.reg, (1, 0)), [])
                recorded.assert_called_once_with('east')
            world.reg.change(Undo('east'), world.apply)
            self.assertEqual([b['id'] for b in evidence.candidates(world.reg, (1, 0))], ['w7_1_0'])
