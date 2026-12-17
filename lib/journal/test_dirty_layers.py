"""Dirty landed layers use synthetic journal/evidence fixtures only."""
from __future__ import annotations

import contextlib
import io
import unittest
from unittest import mock

from cell_journal import Build, CellRegistry, Note, Refused
from cell_readiness import ReadinessPolicy, format_readiness
from journal_testkit import JournalWorld
from test_cell_readiness import Evidence


class DirtyLayersTest(unittest.TestCase):
    def setUp(self):
        self.world = JournalWorld()
        self.world.__enter__()
        self.addCleanup(self.world.__exit__)
        self.evidence = Evidence()
        self.policy = ReadinessPolicy(self.world.reg, self.evidence)
        self.world.seed((0, 0), ground=True)
        self.policy.validate((0, 0))
        self.world.reg.build_policy = self.policy.enforce
        self.world.seed((0, 0), trees=True, decor=True)

    def feature(self):
        self.world.reg.change(Note((0, 0), 'plan_feature', 'hall', 'hall'))
        self.policy.validate((0, 0))
        self.world.reg.change(Build('hall', 'feature', {(1, 61, 8): 'minecraft:bricks'},
                                    cell=(0, 0), modifies=('seed_0_0_trees',)), self.world.apply)
        self.policy.validate((0, 0))
        return self.policy.check((0, 0))

    def test_feature_landing_keeps_content_dirty_warns_and_does_not_queue_layers(self):
        from registry_next import next_task
        from registry_verify import check_readiness
        report = self.feature()
        self.assertEqual(set(report['dirty_layers']), {'trees', 'decor'})
        self.assertFalse(report['trees_current'] or report['decor_current'])
        self.assertTrue(report['trees_done'] and report['decor_done'])
        tree = report['dirty_layers']['trees']
        self.assertEqual(tree['changes'][0]['overlap_columns'], 1)
        self.assertEqual(tree['changes'][0]['overwritten_blocks'], 1)
        self.assertEqual(tree['changes'][0]['overlap_sample'], [(1, 8)])
        self.assertIn('may have overwritten', tree['causes'][0])
        self.assertIn('--layers trees', tree['redo'])
        self.assertEqual(self.world.blocks.read((2, 61, 9)), 'minecraft:poppy')
        text = format_readiness(report)
        self.assertIn('trees dirty (done)', text)
        self.assertIn(tree['built_revision'], text)
        issues = check_readiness(self.world.reg, policy=self.policy)
        self.assertEqual(len(issues), 2)
        self.assertEqual({i['severity'] for i in issues}, {'warn'})
        # Stale ground remains a separately offered owner decision.
        self.assertIn(next_task(self.world.reg, policy=self.policy)['kind'], ('ground-redo', 'blocked'))
        self.world.seed((0, 0), ground=True)  # same heights, resolves the ground warning
        report = self.policy.check((0, 0))
        self.assertTrue(report['complete'])
        with mock.patch.dict('os.environ', {'UNATTENDED': '1'}):
            self.assertIsNone(next_task(self.world.reg, policy=self.policy))

    def test_cli_status_check_verify_next_share_dirty_completion(self):
        import cell_registry
        self.feature()
        self.world.seed((0, 0), ground=True)
        with mock.patch('cell_registry.view_registry', return_value=self.world.reg), \
                mock.patch('registry_verify.view_registry', return_value=self.world.reg), \
                mock.patch('cell_registry.activate_world_from_args', return_value=self.world.root), \
                mock.patch('readiness_evidence.policy_for', return_value=self.policy), \
                mock.patch('cell_registry._ground_floating', return_value=[]), \
                mock.patch('site_status.cell_footprint', return_value={}), \
                mock.patch('build_evidence.status_lines', return_value=[]), \
                mock.patch('registry_verify.check_feature_specs', return_value=[]):
            for command in (['status', '--cell', '0,0'], ['check', '--cell', '0,0'], ['verify'], ['next']):
                with self.subTest(command=command), contextlib.redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(cell_registry.main(['--world', 'unit-test', *command]), 0)
                    if command[0] in ('status', 'check', 'verify'):
                        self.assertIn('trees dirty (done)', output.getvalue())
                        self.assertIn('decor dirty (done)', output.getvalue())
                    if command[0] == 'verify':
                        self.assertNotIn('ERROR', output.getvalue())
                    if command[0] == 'next':
                        self.assertNotIn('layer', output.getvalue())

    def test_revalidation_does_not_persist_dynamic_dirty_warnings(self):
        self.feature()
        self.world.reg.change(Note((0, 0), 'plan_feature', 'shed', 'shed'))
        self.policy.validate((0, 0))
        self.world.reg.change(Build('shed', 'feature', {(6, 61, 6): 'minecraft:bricks'},
                                    cell=(0, 0)), self.world.apply)
        self.policy.clear_dirty((0, 0), ['trees', 'decor'])
        self.assertEqual(self.policy.check((0, 0))['warnings'], [])

    def test_current_layers_do_not_load_geometry_blobs(self):
        with mock.patch.object(self.world.reg, '_blob', side_effect=AssertionError('unneeded geometry read')):
            self.assertTrue(self.policy.check((0, 0))['complete'])

    def test_feature_rebuild_and_multiple_causes_are_durable(self):
        self.feature()
        self.world.reg.change(Build('hall', 'feature', {(1, 61, 8): 'minecraft:stone'},
                                    cell=(0, 0), modifies=('seed_0_0_trees',)), self.world.apply)
        fresh = CellRegistry(self.world.root, self.world.blocks)
        report = ReadinessPolicy(fresh, self.evidence).check((0, 0))
        self.assertEqual(len(report['dirty_layers']['trees']['causes']), 2)
        self.assertTrue(fresh.cell((0, 0)).trees and fresh.cell((0, 0)).decor)

    def test_regeneration_clears_own_dirty_and_trees_dirty_decor(self):
        self.feature()
        self.world.seed((0, 0), ground=True)
        self.world.reg.change(Build('new-trees', 'trees', {(10, 61, 8): 'minecraft:oak_log'},
                                    cell=(0, 0)), self.world.apply)
        report = self.policy.check((0, 0))
        self.assertTrue(report['trees_current'])
        self.assertIn('decor', report['dirty_layers'])
        self.assertTrue(any('trees ' in c for c in report['dirty_layers']['decor']['causes']))
        self.world.seed((0, 0), decor=True)
        self.assertEqual(self.policy.check((0, 0))['dirty_layers'], {})
        self.assertTrue(self.policy.check((0, 0))['complete'])

    def test_explicit_inspection_restamps_exact_entry_and_preserves_history(self):
        self.feature()
        before = self.world.reg.journal_path.read_bytes()
        report = self.policy.clear_dirty((0, 0), ['trees', 'decor'])
        self.assertTrue(report['trees_current'] and report['decor_current'])
        self.assertTrue(self.world.reg.journal_path.read_bytes().startswith(before))
        notes = self.world.reg.notes((0, 0), kinds=('layer_inspected',))
        self.assertEqual(len(notes), 2)
        self.assertIn('feature hall', notes[0]['body'])
        self.world.reg.change(Note((0, 0), 'plan_feature', 'shed', 'shed'))
        self.policy.validate((0, 0))
        self.world.reg.change(Build('shed', 'feature', {(5, 61, 5): 'minecraft:stone'},
                                    cell=(0, 0)), self.world.apply)
        self.assertEqual(set(self.policy.check((0, 0))['dirty_layers']), {'trees', 'decor'})

    def test_inspection_cli_requires_explicit_layer_list(self):
        import cell_registry
        self.feature()
        with mock.patch('cell_registry.view_registry', return_value=self.world.reg), \
                mock.patch('cell_registry.activate_world_from_args', return_value=self.world.root), \
                mock.patch.dict('os.environ', {'SITE_OWNER': 'synthetic-inspection'}), \
                mock.patch('site_lock.check'), \
                mock.patch('readiness_evidence.policy_for', return_value=self.policy), \
                contextlib.redirect_stdout(io.StringIO()):
            result = cell_registry.main(['--world', 'unit-test', 'clear-dirty', '--cell', '0,0',
                                         '--layers', 'trees,decor'])
        self.assertEqual(result, 0)
        self.assertEqual(self.policy.check((0, 0))['dirty_layers'], {})

    def test_evidence_change_is_hard_invalid_even_after_inspection_and_revalidation(self):
        self.feature()
        self.policy.clear_dirty((0, 0), ['trees', 'decor'])
        self.evidence.revision = 'new-evidence'
        self.policy.validate((0, 0))
        report = self.policy.check((0, 0))
        self.assertEqual(report['dirty_layers'], {})
        self.assertFalse(report['trees_done'] or report['decor_done'])
        with self.assertRaisesRegex(Refused, 'only dirty'):
            self.policy.clear_dirty((0, 0), ['trees'])

    def test_changed_ground_heights_hard_invalidate_even_after_inspection(self):
        self.feature()
        self.policy.clear_dirty((0, 0), ['trees', 'decor'])
        self.world.seed((0, 0), ground=True, y=62)
        report = self.policy.check((0, 0))
        self.assertEqual(report['dirty_layers'], {})
        self.assertFalse(report['trees_done'] or report['decor_done'])
        with self.assertRaisesRegex(Refused, 'only dirty'):
            self.policy.clear_dirty((0, 0), ['trees', 'decor'])

    def test_legacy_layers_never_soften(self):
        self.world.reg.build_policy = None
        self.world.seed((0, 0), trees=True, decor=True)
        report = self.feature()
        self.assertFalse(report['trees_done'] or report['decor_done'])
        self.assertEqual(report['dirty_layers'], {})

    def test_mismatched_or_begun_layer_never_softens_or_accepts_inspection(self):
        self.feature()
        self.world.seed((0, 0), ground=True)
        receipt = self.world.reg.change(Build('failed-trees', 'trees', {(10, 70, 10): 'minecraft:oak_log'},
                                              cell=(0, 0)), lambda writes: None)
        self.assertEqual(receipt.status, 'mismatched')
        self.assertFalse(self.policy.check((0, 0))['trees_done'])
        with self.assertRaisesRegex(Refused, 'preparation'):
            self.policy.clear_dirty((0, 0), ['trees'])

    def test_site_map_reads_dirty_producer_without_stage_cache(self):
        import site_map
        self.feature()
        with mock.patch('cell_registry.view_registry', return_value=self.world.reg), \
                mock.patch('readiness_evidence.policy_for', return_value=self.policy):
            details = site_map.load_details({})
        layers = {r['name']: r['status'] for r in details[(0, 0)]['layers']}
        self.assertEqual((layers['trees'], layers['decor']), ('dirty', 'dirty'))
