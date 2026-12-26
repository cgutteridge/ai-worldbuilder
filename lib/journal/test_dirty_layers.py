"""Dirty landed layers use synthetic journal/evidence fixtures only."""
from __future__ import annotations

import contextlib
import io
import json
import unittest
from unittest import mock

from cell_journal import Build, CellRegistry, Clash, Note, Refused, Undo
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

    def test_feature_landing_keeps_every_built_layer_done_with_warnings(self):
        from registry_next import next_task
        from registry_verify import check_readiness
        report = self.feature()
        self.assertEqual(set(report['dirty_layers']), {'trees', 'decor', 'labels'})
        self.assertFalse(report['trees_current'] or report['decor_current'])
        self.assertTrue(report['trees_done'] and report['decor_done'] and report['labels_done'])
        tree = report['dirty_layers']['trees']
        self.assertEqual(tree['changes'][0]['overlap_columns'], 1)
        self.assertEqual(tree['changes'][0]['overwritten_blocks'], 1)
        self.assertEqual(tree['changes'][0]['overlap_sample'], [(1, 8)])
        self.assertIn('may have overwritten', '; '.join(tree['causes']))
        self.assertIn('--layers trees', tree['redo'])
        self.assertEqual(self.world.blocks.read((2, 61, 9)), 'minecraft:poppy')
        text = format_readiness(report)
        self.assertIn('trees dirty (done)', text)
        self.assertIn(tree['built_revision'], text)
        issues = check_readiness(self.world.reg, policy=self.policy)
        self.assertEqual({i['severity'] for i in issues}, {'warn'})
        self.assertEqual(sum('dirty (done)' in i['message'] for i in issues), 4)    # three layers and ground
        self.assertIn('ground dirty (done)', text)
        self.assertTrue(report['complete'])
        with mock.patch.dict('os.environ', {'UNATTENDED': '1'}):
            self.assertIsNone(next_task(self.world.reg, policy=self.policy))

    def test_cli_status_check_verify_next_share_dirty_completion(self):
        import cell_registry
        self.feature()
        self.world.seed((0, 0), ground=True)
        self.world.seed((0, 0), labels=True)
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
        warnings = self.policy.check((0, 0))['warnings']
        self.assertEqual({w.split(' dirty (done)')[0] for w in warnings}, {'trees', 'decor', 'labels', 'ground'})
        self.assertEqual(json.loads(self.world.reg.notes((0, 0), kinds=('readiness',))[-1]['body'])['warnings'], [])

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
        self.world.seed((0, 0), decor=True, labels=True)
        self.assertEqual(self.policy.check((0, 0))['dirty_layers'], {})
        self.assertTrue(self.policy.check((0, 0))['complete'])

    def test_real_trees_redo_preserves_decor_owner_mask_and_marks_it_dirty(self):
        from layer_redo import redo
        from test_redo_layer import MemoryLayers
        from registry_next import next_task
        decor = [e for e in self.world.reg.entries() if e.pass_ == 'decor'][-1]
        backend = MemoryLayers(self.world)
        result = redo((0, 0), ['trees'], backend, live=True)
        self.assertTrue(result['ok'], result)
        self.assertEqual(result['completed'], ['undo trees', 'apply trees'])
        self.assertEqual(result['left_undone'], [])
        self.assertIn('decor', backend.masks)
        landed = [e for e in self.world.reg.entries() if e.seq == decor.seq][0]
        self.assertFalse(landed.undone)
        self.assertEqual(self.world.blocks.read((2, 61, 9)), 'minecraft:poppy')
        self.assertEqual(self.world.reg.owners([(0, 0)])[(2, 61, 9)], (decor.plan, 'minecraft:poppy'))
        report = self.policy.check((0, 0))
        self.assertTrue(report['trees_current'])
        self.assertEqual(set(report['dirty_layers']), {'decor'})
        self.assertTrue(report['complete'])
        self.assertIsNone(next_task(self.world.reg, policy=self.policy))

    def test_real_trees_redo_preserves_decor_when_replacement_hits_its_owner(self):
        from layer_redo import redo
        from test_redo_layer import MemoryLayers
        backend = MemoryLayers(self.world)
        backend.apply = lambda cell, layer: self.world.build(
            'tree-on-decor', 'trees', {(2, 61, 9): 'minecraft:oak_log'}, cell=cell)
        with self.assertRaises(Clash):
            redo((0, 0), ['trees'], backend, live=True)
        self.assertFalse(self.world.reg.cell((0, 0)).trees)
        self.assertIn('decor', backend.masks)
        self.assertTrue(self.world.reg.cell((0, 0)).decor)
        self.assertEqual(self.world.blocks.read((2, 61, 9)), 'minecraft:poppy')
        self.assertEqual(self.world.reg.owners([(0, 0)])[(2, 61, 9)], ('seed_0_0_decor', 'minecraft:poppy'))

    def test_undo_then_smaller_feature_rebuild_dirties_previous_cell_after_reload(self):
        from cell_registry import _format_status
        from registry_next import next_task
        with JournalWorld() as world:
            for cell in ((0, 0), (1, 0)):
                world.seed(cell, ground=True)
            world.reg.change(Note((0, 0), 'plan_feature', 'bridge', 'bridge'))
            policy = ReadinessPolicy(world.reg, Evidence())
            for cell in ((0, 0), (1, 0)):
                policy.validate(cell)
            world.reg.build_policy = policy.enforce
            world.reg.change(Build('bridge', 'feature', {(4, 61, 4): 'minecraft:bricks',
                                                         (132, 61, 4): 'minecraft:bricks'},
                                   cell=(0, 0)), world.apply)
            for cell in ((0, 0), (1, 0)):
                world.seed(cell, ground=True, trees=True, decor=True)
                self.assertTrue(policy.check(cell)['complete'])
            world.reg.change(Undo('bridge'), world.apply)
            world.reg.change(Build('bridge', 'feature', {(4, 61, 4): 'minecraft:bricks'},
                                   cell=(0, 0)), world.apply)
            # Re-open the journal: prior-footprint scope must survive replay after undo.
            reg = CellRegistry(world.root, world.blocks)
            policy = ReadinessPolicy(reg, Evidence())
            rebuilt = reg.entries(plan='bridge')[-1]
            self.assertIn((1, 0), rebuilt.cells)
            report = policy.check((1, 0))
            self.assertEqual(set(report['dirty_layers']), {'trees', 'decor', 'labels'})
            self.assertTrue(all('bridge' in state['causes'][0] for state in report['dirty_layers'].values()))
            with mock.patch('site_status.cell_footprint', return_value={}), \
                    mock.patch('build_evidence.status_lines', return_value=[]):
                self.assertIn('trees dirty (done)', _format_status(reg, '1,0', policy=policy))
            # Ground is an independent owner decision. Same-height redo leaves only dirty layers.
            world.reg = reg
            world.seed((1, 0), ground=True)
            reg.build_policy = policy.enforce
            world.seed((1, 0), labels=True)
            self.assertTrue(policy.check((1, 0))['complete'])
            self.assertEqual(next_task(reg, policy=policy, cell=(1, 0))['kind'], 'complete')

    def test_explicit_inspection_restamps_exact_entry_and_preserves_history(self):
        self.feature()
        before = self.world.reg.journal_path.read_bytes()
        report = self.policy.clear_dirty((0, 0), ['trees', 'decor', 'labels'])
        self.assertTrue(report['trees_current'] and report['decor_current'] and report['labels_current'])
        self.assertTrue(self.world.reg.journal_path.read_bytes().startswith(before))
        notes = self.world.reg.notes((0, 0), kinds=('layer_inspected',))
        self.assertEqual(len(notes), 3)
        self.assertIn('feature hall', notes[0]['body'])
        self.world.reg.change(Note((0, 0), 'plan_feature', 'shed', 'shed'))
        self.policy.validate((0, 0))
        self.world.reg.change(Build('shed', 'feature', {(5, 61, 5): 'minecraft:stone'},
                                    cell=(0, 0)), self.world.apply)
        self.assertEqual(set(self.policy.check((0, 0))['dirty_layers']), {'trees', 'decor', 'labels'})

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
                                         '--layers', 'trees,decor,labels'])
        self.assertEqual(result, 0)
        self.assertEqual(self.policy.check((0, 0))['dirty_layers'], {})

    def test_evidence_change_stays_done_with_a_warning_after_inspection_and_revalidation(self):
        self.feature()
        self.policy.clear_dirty((0, 0), ['trees', 'decor'])
        self.evidence.revision = 'new-evidence'
        self.policy.validate((0, 0))
        report = self.policy.check((0, 0))
        self.assertTrue(report['trees_done'] and report['decor_done'] and report['complete'])
        self.assertIn('evidence changed', '; '.join(report['dirty_layers']['trees']['causes']))
        self.assertIn('--layers trees', report['dirty_layers']['trees']['redo'])
        self.assertIn('trees dirty (done): evidence changed', format_readiness(report))
        from registry_verify import check_readiness
        issues = check_readiness(self.world.reg, policy=self.policy)
        self.assertEqual({i['severity'] for i in issues}, {'warn'})
        import cell_registry
        with mock.patch('site_status.cell_footprint', return_value={}), \
                mock.patch('build_evidence.status_lines', return_value=[]):
            self.assertIn('trees dirty (done): evidence changed',
                          cell_registry._format_status(self.world.reg, '0,0', policy=self.policy))

    def test_new_stamps_name_changed_decor_veto_without_guessing_legacy_paths(self):
        original_facts = self.evidence.facts
        input_ids = [['reference/decor-furniture.json', 'before']]
        self.evidence.facts = lambda cell: {**original_facts(cell), 'input_identities': input_ids}
        self.policy.validate((0, 0))
        self.world.seed((0, 0), trees=True)
        built = self.policy.check((0, 0))
        input_ids = [['reference/decor-furniture.json', 'after']]
        self.evidence.revision = 'decor-veto-changed'
        self.policy.validate((0, 0))
        report = self.policy.check((0, 0))
        self.assertIn('changed reference/decor-furniture.json',
                      '; '.join(report['dirty_layers']['trees']['causes']))
        self.assertTrue(report['trees_done'])
        self.assertNotEqual(built['revision'], report['revision'])

    def test_changed_ground_heights_under_a_layer_stay_done_and_say_so(self):
        self.feature()
        self.policy.clear_dirty((0, 0), ['trees', 'decor'])
        self.world.build('seed_0_0_ground', 'ground',
                         {(1, 62, 8): 'minecraft:grass_block', (2, 62, 9): 'minecraft:grass_block'}, cell=(0, 0))
        report = self.policy.check((0, 0))
        self.assertTrue(report['trees_done'] and report['decor_done'])
        self.assertEqual(report['dirty_layers']['trees']['changes'][0]['overlap_columns'], 1)
        self.assertIn('ground moved under 1 of its columns', format_readiness(report))

    def test_legacy_layers_stay_done_and_can_be_inspected(self):
        self.world.reg.build_policy = None
        self.world.seed((0, 0), trees=True, decor=True)
        report = self.feature()
        self.assertTrue(report['trees_done'] and report['decor_done'])
        self.assertIn('no readiness stamp', report['dirty_layers']['trees']['causes'][0])
        report = self.policy.clear_dirty((0, 0), ['trees', 'decor'])
        self.assertTrue(report['trees_current'] and report['decor_current'])

    def test_undone_and_never_built_layers_are_not_done(self):
        self.world.reg.change(Undo('seed_0_0_trees'), self.world.apply)
        report = self.policy.check((0, 0))
        self.assertFalse(report['trees_done'] or report['complete'])
        self.assertEqual(report['layer_states']['trees'], {'status': 'invalid', 'causes': ['no landed trees build']})
        self.assertTrue(report['decor_done'] and report['labels_done'])
        with self.assertRaisesRegex(Refused, 'carry a dirty warning'):
            self.policy.clear_dirty((0, 0), ['trees'])
        self.world.reg.build_policy = None
        self.world.seed((1, 0), ground=True)
        self.assertFalse(self.policy.check((1, 0))['decor_done'])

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
