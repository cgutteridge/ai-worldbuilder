"""Redo outcomes are verified against a real in-memory cell journal."""
import unittest
from journal_testkit import JournalWorld
from cell_journal import Undo
from layer_redo import redo


class MemoryLayers:
    def __init__(self, world, fail=None):
        self.world, self.fail = world, fail
        self.calls = []
        self.masks = {'trees', 'decor'}
    def has_mask(self, layer): return layer in self.masks
    def preflight(self, cell, layers, undos, live):
        if self.fail == 'preflight': raise ValueError('mask conflict')
    def hover(self, cell):
        if self.fail == 'hover': raise ValueError('move failed')
    def undo(self, cell, layer):
        self.world.reg.change(Undo((cell, layer)), self.world.apply)
        self.masks.discard(layer)
    def preview(self, cell, layer): pass
    def apply(self, cell, layer):
        if layer == self.fail: raise ValueError('simulated readback failure')
        self.world.build('new_' + layer, layer, {(20, 60, 20): 'minecraft:stone'}, cell=cell)
    def cue(self): pass


class TestRedoOutcomes(unittest.TestCase):
    def test_deferred_question_in_production_preflight_preserves_layers(self):
        import json
        from types import SimpleNamespace
        from unittest import mock
        from layer_redo import LayerCommands
        with JournalWorld() as jw:
            jw.seed((0, 0), ground=True, trees=True, decor=True)
            before = jw.reg.journal_path.read_bytes()
            check = {'ready': True, 'deferred': [{'kind': 'houses', 'refs': ['w1']}]}
            backend = LayerCommands('demo', (0, 0), allow_empty_trees=True)
            with mock.patch.dict('os.environ', {'UNATTENDED': ''}), \
                    mock.patch('world_discovery.require_running_world'), \
                    mock.patch('cell_registry.view_registry', return_value=jw.reg), \
                    mock.patch('readiness_evidence.policy_for', return_value=SimpleNamespace(check=lambda *a, **k: check)), \
                    mock.patch.object(backend, 'has_mask', return_value=True), \
                    mock.patch.object(backend, 'hover') as hover, \
                    mock.patch.object(backend, 'undo') as undo, \
                    mock.patch('builtins.input', side_effect=AssertionError('stdin read')):
                result = redo((0, 0), ['trees', 'decor'], backend, live=True)
            self.assertFalse(result['ok'])
            self.assertEqual(result['failed']['stage'], 'preflight')
            question = json.loads(result['failed']['reason'].split('OWNER_QUESTION ', 1)[1])
            self.assertIn('--layers trees,decor --apply --confirm-deferred --allow-empty-trees', question['proceed'])
            self.assertIn('Undo decor, trees', question['undo_first'])
            self.assertEqual(jw.reg.journal_path.read_bytes(), before)
            hover.assert_not_called()
            undo.assert_not_called()

    def test_layer_confirmation_transports_only_to_its_apply(self):
        from unittest import mock
        from layer_redo import LayerCommands
        from deferred_confirmation import CONFIRMED_PLAN_ENV
        from place_config import plan_name
        backend = LayerCommands('demo', (0, 0), confirm_deferred=True)
        with mock.patch.dict('os.environ', {CONFIRMED_PLAN_ENV: 'unrelated'}), \
                mock.patch('layer_redo.subprocess.run') as run:
            backend.preview((0, 0), 'trees')
            self.assertNotIn(CONFIRMED_PLAN_ENV, run.call_args.kwargs['env'])
            backend.apply((0, 0), 'trees')
            self.assertEqual(run.call_args.kwargs['env'][CONFIRMED_PLAN_ENV], plan_name((0, 0), 'trees'))
            backend.undo((0, 0), 'decor')
            self.assertNotIn(CONFIRMED_PLAN_ENV, run.call_args.kwargs['env'])

    def test_empty_trees_is_allowed_only_on_the_trees_apply_that_asks(self):
        from unittest import mock
        import layer_redo
        for allow in (True, False):
            backend = layer_redo.LayerCommands('demo', (0, 0), allow_empty_trees=allow)
            with self.subTest(allow=allow), mock.patch('layer_redo.subprocess.run') as run:
                for call, layer, want in ((backend.apply, 'trees', allow), (backend.apply, 'decor', False),
                                          (backend.preview, 'trees', False)):
                    call((0, 0), layer)
                    self.assertEqual('--allow-empty' in run.call_args.args[0], want, layer)
        self.assertTrue(layer_redo.restore_command('demo', (0, 0), ['trees'], allow_empty_trees=True)
                        .endswith('--allow-empty-trees'))
        self.assertNotIn('--allow-empty-trees',
                         layer_redo.restore_command('demo', (0, 0), ['decor'], allow_empty_trees=True))
        with mock.patch.dict('os.environ', {'SITE_OWNER': ''}), \
                mock.patch('script_env.activate_world_from_args'), \
                mock.patch('site_lock.run', return_value=0) as run:
            layer_redo.main(['--world', 'unit-test', '--cell', '0,0', '--layers', 'trees',
                             '--apply', '--allow-empty-trees'])
        self.assertIn('--allow-empty-trees', run.call_args.args[2])

    def test_confirmation_flag_survives_the_layer_lock_wrapper(self):
        from unittest import mock
        import layer_redo
        with mock.patch.dict('os.environ', {'SITE_OWNER': ''}), \
                mock.patch('script_env.activate_world_from_args'), \
                mock.patch('site_lock.run', return_value=0) as run:
            code = layer_redo.main(['--world', 'unit-test', '--cell', '0,0', '--layers', 'trees',
                                    '--apply', '--confirm-deferred'])
        self.assertEqual(code, 0)
        self.assertIn('--confirm-deferred', run.call_args.args[2])

    def test_trees_only_preserves_decor_and_its_mask(self):
        with JournalWorld() as jw:
            jw.seed((0, 0), ground=True, trees=True, decor=True)
            result = redo((0, 0), ['trees'], MemoryLayers(jw), live=True)
            self.assertTrue(result['ok'])
            self.assertTrue(jw.reg.cell((0, 0)).trees)
            self.assertTrue(jw.reg.cell((0, 0)).decor)
            self.assertEqual(jw.blocks.read((2, 61, 9)), 'minecraft:poppy')
            self.assertEqual(result['completed'], ['undo trees', 'apply trees'])
            self.assertEqual(result['left_undone'], [])

    def test_preflight_and_hover_failure_leave_journal_intact(self):
        for failure in ('preflight', 'hover'):
            with self.subTest(failure=failure), JournalWorld() as jw:
                jw.seed((0, 0), ground=True, trees=True, decor=True)
                before = jw.reg.entries()
                result = redo((0, 0), ['trees'], MemoryLayers(jw, failure), live=True)
                self.assertFalse(result['ok'])
                self.assertEqual(jw.reg.entries(), before)

    def test_ground_only_preserves_trees_decor_and_masks(self):
        with JournalWorld() as jw:
            jw.seed((0, 0), ground=True, trees=True, decor=True)
            adapter = MemoryLayers(jw)
            result = redo((0, 0), ['ground'], adapter, live=True)
            self.assertTrue(result['ok'])
            self.assertTrue(jw.reg.cell((0, 0)).trees)
            self.assertTrue(jw.reg.cell((0, 0)).decor)
            self.assertEqual(adapter.masks, {'trees', 'decor'})
            self.assertEqual(result['left_undone'], [])

    def test_later_stage_failure_reports_real_undone_state(self):
        with JournalWorld() as jw:
            jw.seed((0, 0), ground=True, trees=True, decor=True)
            result = redo((0, 0), ['decor', 'trees'], MemoryLayers(jw, 'decor'), live=True)
            self.assertFalse(result['ok'])
            self.assertEqual(result['failed']['stage'], 'apply decor')
            self.assertTrue(jw.reg.cell((0, 0)).trees)
            self.assertFalse(jw.reg.cell((0, 0)).decor)
            self.assertEqual(result['left_undone'], ['decor'])
            self.assertEqual(result['pending'], ['apply decor'])

    def test_dry_run_and_invalid_input_never_change_journal(self):
        with JournalWorld() as jw:
            jw.seed((0, 0), ground=True, trees=True, decor=True)
            before = jw.reg.entries()
            adapter = MemoryLayers(jw)
            result = redo((0, 0), ['trees', 'decor'], adapter)
            self.assertTrue(result['ok'])
            self.assertTrue(result['dry_run'])
            for layers in ([], ['unknown'], ['trees', 'trees']):
                with self.assertRaises(ValueError): redo((0, 0), layers, adapter, live=True)
            self.assertEqual(jw.reg.entries(), before)

    def test_interrupt_stops_before_later_stage(self):
        with JournalWorld() as jw:
            jw.seed((0, 0), ground=True, trees=True, decor=True)
            adapter = MemoryLayers(jw)
            adapter.apply = lambda cell, layer: (_ for _ in ()).throw(KeyboardInterrupt())
            result = redo((0, 0), ['trees', 'decor'], adapter, live=True)
            self.assertFalse(result['ok'])
            self.assertTrue(result['interrupted'])
            self.assertFalse(jw.reg.cell((0, 0)).trees)
            self.assertFalse(jw.reg.cell((0, 0)).decor)

    def test_locked_cli_reports_partial_state_on_termination(self):
        import contextlib
        import io
        import json
        import signal
        from unittest import mock
        import layer_redo
        with JournalWorld() as jw:
            jw.seed((0, 0), ground=True, trees=True, decor=True)
            backend = MemoryLayers(jw)
            backend.apply = lambda cell, layer: signal.raise_signal(signal.SIGTERM)
            out = io.StringIO()
            with mock.patch('script_env.activate_world_from_args'), \
                    mock.patch('site_lock.check'), \
                    mock.patch.object(layer_redo, 'LayerCommands', return_value=backend), \
                    contextlib.redirect_stdout(out):
                # Supply a harmless existing handler until the CLI installs its own.
                original = signal.signal(signal.SIGTERM, lambda *args: None)
                try:
                    code = layer_redo.main(['--world', 'unit-test', '--cell', '0,0',
                                            '--layers', 'trees,decor', '--apply', '--locked'])
                finally:
                    signal.signal(signal.SIGTERM, original)
            self.assertEqual(code, 130)
            report = json.loads(out.getvalue()[out.getvalue().index('{\n'):])
            self.assertEqual(report['failed']['stage'], 'apply trees')
            self.assertIn('decor', report['left_undone'])


class TestAdditionalRedoChecks(unittest.TestCase):
    def test_canonical_undo_preview_apply_order_and_optional_cue_failure(self):
        with JournalWorld() as jw:
            jw.seed((0, 0), ground=True, trees=True, decor=True)
            backend = MemoryLayers(jw)
            calls = []
            undo, apply = backend.undo, backend.apply
            backend.hover = lambda cell: calls.append('hover')
            backend.undo = lambda cell, layer: (calls.append('undo ' + layer), undo(cell, layer))
            backend.preview = lambda cell, layer: calls.append('preview ' + layer)
            backend.apply = lambda cell, layer: (calls.append('apply ' + layer), apply(cell, layer))
            backend.cue = lambda: (_ for _ in ()).throw(SystemExit('optional cue unavailable'))
            result = redo((0, 0), ['decor', 'ground', 'trees'], backend, live=True)
            self.assertTrue(result['ok'])
            self.assertIn('optional cue', result['cue_warning'])
            self.assertEqual(calls, ['hover', 'undo decor', 'undo trees', 'preview ground', 'apply ground',
                                     'preview trees', 'apply trees', 'preview decor', 'apply decor', 'hover'])
            self.assertEqual(result['pending'], [])
            self.assertEqual(result['left_undone'], [])

    def test_final_view_failure_is_nonzero_after_completed_layers_and_has_no_cue(self):
        from unittest import mock
        with JournalWorld() as jw:
            jw.seed((0, 0), ground=True, trees=True, decor=True)
            backend = MemoryLayers(jw)
            backend.hover = mock.Mock(side_effect=[None, ValueError('final view lost')])
            backend.cue = mock.Mock()
            result = redo((0, 0), ['trees', 'decor'], backend, live=True)
            self.assertFalse(result['ok'])
            self.assertEqual(result['failed']['stage'], 'hover after')
            self.assertEqual(result['pending'], [])
            self.assertIn('apply decor', result['completed'])
            backend.cue.assert_not_called()

    def test_invalid_cli_layers_refuse_before_activation_or_lock(self):
        from unittest import mock
        import layer_redo
        with mock.patch('script_env.activate_world_from_args') as activate, mock.patch('site_lock.run') as lock:
            with self.assertRaises(SystemExit) as error:
                layer_redo.main(['--world', 'unit-test', '--cell', '0,0', '--layers', 'trees,trees', '--apply'])
            self.assertEqual(error.exception.code, 2)
            activate.assert_not_called()
            lock.assert_not_called()

    def test_existing_site_owner_is_checked_without_claiming_another_lock(self):
        import os
        import time
        from unittest import mock
        import layer_redo
        backend = mock.Mock()
        backend.has_mask.return_value = False
        with mock.patch.dict(os.environ, {'SITE_OWNER': 'outer-owner'}), \
                mock.patch('script_env.activate_world_from_args'), \
                mock.patch('site_lock.read', return_value={'owner': 'outer-owner', 'heartbeat': time.time()}), \
                mock.patch('site_lock.check') as check, \
                mock.patch('site_lock.run') as lock, \
                mock.patch.object(layer_redo, 'LayerCommands', return_value=backend):
            self.assertEqual(layer_redo.main(['--world', 'unit-test', '--cell', '0,0',
                                              '--layers', 'decor', '--apply']), 0)
        check.assert_called_once_with()
        lock.assert_not_called()
        backend.apply.assert_called_once_with((0, 0), 'decor')

    def test_site_owner_without_a_held_lock_claims_it_under_that_name(self):
        """#734: SITE_OWNER alone must not stop --apply for want of a claim."""
        import tempfile
        from pathlib import Path
        from unittest import mock
        import layer_redo
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch('site_lock.LOCK', Path(tmp) / 'LOCK.json'), \
                mock.patch.dict('os.environ', {'SITE_OWNER': 'outer-owner', 'SITE_LOCK_FILE': ''}), \
                mock.patch('script_env.activate_world_from_args'), \
                mock.patch('site_lock.run', return_value=0) as run:
            self.assertEqual(layer_redo.main(['--world', 'unit-test', '--cell', '0,0',
                                              '--layers', 'decor', '--apply']), 0)
        self.assertEqual(run.call_args.args[0], 'outer-owner')
        self.assertIn('--locked', run.call_args.args[2])

    def test_site_owner_does_not_take_another_owners_lock(self):
        import tempfile
        from pathlib import Path
        from unittest import mock
        import layer_redo
        import site_lock
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch('site_lock.LOCK', Path(tmp) / 'LOCK.json'), \
                mock.patch.dict('os.environ', {'SITE_OWNER': 'outer-owner', 'SITE_LOCK_FILE': ''}), \
                mock.patch('script_env.activate_world_from_args'), \
                mock.patch('site_lock.subprocess.Popen') as popen:
            site_lock.claim('someone-else', 'synthetic task')
            with self.assertRaisesRegex(SystemExit, 'Held by someone-else'):
                layer_redo.main(['--world', 'unit-test', '--cell', '0,0', '--layers', 'decor', '--apply'])
            self.assertEqual(site_lock.read()['owner'], 'someone-else')
        popen.assert_not_called()

    def test_child_command_keeps_owner_and_streams_output(self):
        import os
        from unittest import mock
        from layer_redo import LayerCommands
        with mock.patch.dict(os.environ, {'SITE_OWNER': 'redo-owner'}), mock.patch('layer_redo.subprocess.run') as run:
            LayerCommands('demo', (0, 0)).preview((0, 0), 'ground')
        argv = run.call_args.args[0]
        self.assertIn('--world', argv)
        self.assertIn('demo', argv)
        self.assertEqual(run.call_args.kwargs['env']['SITE_OWNER'], 'redo-owner')
        self.assertEqual(run.call_args.kwargs['env']['PYTHONUNBUFFERED'], '1')
        self.assertTrue(run.call_args.kwargs['check'])

    def test_landed_layer_with_missing_mask_refuses_without_changing_journal(self):
        from types import SimpleNamespace
        from unittest import mock
        from layer_redo import LayerCommands
        with JournalWorld() as jw:
            jw.seed((0, 0), ground=True, trees=True)
            before = jw.reg.entries()
            backend = LayerCommands('demo', (0, 0))
            with mock.patch('world_discovery.require_running_world'), \
                    mock.patch('cell_registry.view_registry', return_value=jw.reg), \
                    mock.patch('readiness_evidence.policy_for', return_value=SimpleNamespace(check=lambda *a, **k: {'ready': True})), \
                    mock.patch.object(backend, 'has_mask', return_value=False):
                with self.assertRaisesRegex(ValueError, 'landed layer has no mask'):
                    backend.preflight((0, 0), ['trees'], [], True)
            self.assertEqual(jw.reg.entries(), before)

    def test_layer_redo_passes_its_own_mismatch_and_names_commands_for_the_rest(self):
        from unittest import mock
        from cell_journal import Build
        from cell_readiness import ReadinessPolicy
        from layer_redo import LayerCommands
        from test_cell_readiness import Evidence
        with JournalWorld() as jw:
            jw.seed((0, 0), ghost_ground=True, ground=True)
            jw.reg.change(Build('seed_trees', 'trees', {(1, 61, 8): 'minecraft:oak_log'}, cell=(0, 0)),
                          lambda w: None)                              # a mismatched trees apply
            jw.reg.change(Build('west', 'feature', {(3, 61, 3): 'minecraft:stone'}, cell=(0, 0)),
                          lambda w: None)                              # a mismatched feature apply
            policy = ReadinessPolicy(jw.reg, Evidence())
            backend = LayerCommands('demo', (0, 0))
            with mock.patch('world_discovery.require_running_world'), \
                    mock.patch('cell_registry.view_registry', return_value=jw.reg), \
                    mock.patch('readiness_evidence.policy_for', return_value=policy):
                with self.assertRaisesRegex(ValueError, r'mismatched apply west \[clear: .*reconcile 0,0 --fix'):
                    backend.preflight((0, 0), ['trees'], [], True)
                with self.assertRaises(ValueError) as caught:
                    backend.preflight((0, 0), ['trees'], [], True)
                self.assertNotIn('mismatched apply seed_trees', str(caught.exception))   # its own mismatch is passed

    def test_preview_runs_the_same_readiness_gate_as_apply_and_takes_no_lock(self):
        """#586: a no-apply redo preview reads NOT ready on a stale validation, never taking the lock."""
        from unittest import mock
        from cell_readiness import ReadinessPolicy
        from layer_redo import LayerCommands
        with JournalWorld() as jw:
            jw.seed((0, 0), ghost_ground=True, ground=True)
            evidence = mock.Mock(spec=['facts', 'candidates'])
            facts = {'revision': 'before', 'clip_coverage': 1., 'aerial_coverage': 1., 'lidar_missing': []}
            evidence.facts.side_effect = lambda cell: dict(facts)
            evidence.candidates.return_value = []
            policy = ReadinessPolicy(jw.reg, evidence)
            policy.validate((0, 0))
            facts['revision'] = 'changed'
            before = jw.reg.journal_path.read_bytes()
            results = {}
            for live in (False, True):
                with mock.patch('world_discovery.require_running_world'), \
                        mock.patch('cell_registry.view_registry', return_value=jw.reg), \
                        mock.patch('readiness_evidence.policy_for', return_value=policy), \
                        mock.patch('site_lock.check') as check, \
                        mock.patch.object(LayerCommands, 'hover'), \
                        mock.patch.object(LayerCommands, 'command'):
                    results[live] = redo((0, 0), ['trees'], LayerCommands('demo', (0, 0)), live=live)
                    check.assert_not_called()
            for result in results.values():
                self.assertFalse(result['ok'])
                self.assertEqual(result['failed']['stage'], 'preflight')
                self.assertIn('validation stale', result['failed']['reason'])
            self.assertTrue(results[False]['dry_run'])
            self.assertEqual(jw.reg.journal_path.read_bytes(), before)

    def test_stale_ground_allows_a_trees_only_redo_and_a_ground_redo_says_it_refreshes_it(self):
        """Task 798: a feature landed after the ground; stale ground gates no redo."""
        import contextlib
        import io
        from unittest import mock
        from cell_journal import Note
        from cell_readiness import ReadinessPolicy
        from layer_redo import LayerCommands
        from test_cell_readiness import Evidence
        with JournalWorld() as jw:
            jw.seed((0, 0), ghost_ground=True, ground=True, trees=True)
            jw.reg.change(Note((0, 0), 'plan_feature', 'house', 'house'))
            jw.seed((0, 0), features=('house',))
            policy = ReadinessPolicy(jw.reg, Evidence())
            policy.validate((0, 0))
            backend = LayerCommands('demo', (0, 0))
            with mock.patch('world_discovery.require_running_world'), \
                    mock.patch('cell_registry.view_registry', return_value=jw.reg), \
                    mock.patch('readiness_evidence.policy_for', return_value=policy), \
                    mock.patch.object(LayerCommands, 'has_mask', return_value=True):
                out = io.StringIO()
                with contextlib.redirect_stdout(out), \
                        mock.patch('site_kit.fresh_planning_world'), \
                        mock.patch('pass_mask.read_mask', return_value=None):
                    backend.preflight((0, 0), ['trees'], [], True)
                    with self.assertRaisesRegex(ValueError, 'malformed mask'):   # past readiness: on to the masks
                        backend.preflight((0, 0), ['ground', 'trees'], ['trees'], True)
                self.assertIn('redo: ground stale: ground ', out.getvalue())
                self.assertIn('(this redo refreshes it)', out.getvalue())

    def test_each_layer_apply_may_pass_its_own_mismatch(self):
        import importlib
        import os
        from unittest import mock
        for layer in ('ground', 'trees', 'decor'):
            module = importlib.import_module(f'{layer}_layer')
            with mock.patch.dict(os.environ, {'SITE_OWNER': 'test'}), \
                    mock.patch('readiness_evidence.require_ready', side_effect=SystemExit('stop')) as ready:
                with self.assertRaises(SystemExit):
                    module.apply_cell((3, -4))
            from place_config import plan_name
            self.assertEqual(ready.call_args.kwargs['redoing'], (plan_name((3, -4), layer),), layer)

    def test_undo_mask_drift_is_preflight_failure_before_any_mutation(self):
        from types import SimpleNamespace
        from unittest import mock
        from layer_redo import LayerCommands
        from pass_mask import build_mask
        with JournalWorld() as jw:
            jw.seed((0, 0), ground=True, trees=True)
            name = 'seed_0_0_trees'
            blocks = jw.reg.recorded(name)
            mask = build_mask('trees', (0, 0), name, blocks, lambda p: True)
            pos = next(iter(blocks))
            jw.blocks.write(pos, 'minecraft:stone')
            before = jw.reg.entries()
            backend = LayerCommands('demo', (0, 0))
            with mock.patch('world_discovery.require_running_world'), \
                    mock.patch('cell_registry.view_registry', return_value=jw.reg), \
                    mock.patch('readiness_evidence.policy_for', return_value=SimpleNamespace(check=lambda *a, **k: {'ready': True})), \
                    mock.patch.object(backend, 'has_mask', side_effect=lambda layer: layer == 'trees'), \
                    mock.patch('site_kit.fresh_planning_world', return_value=SimpleNamespace(block=lambda *p: jw.blocks.read(p))), \
                    mock.patch('pass_mask.read_mask', return_value=mask), \
                    mock.patch('pass_mask.shared_positions', return_value=set()):
                with self.assertRaisesRegex(ValueError, 'undo mask conflicts'):
                    backend.preflight((0, 0), ['trees'], ['trees'], True)
            self.assertEqual(jw.reg.entries(), before)
            self.assertEqual(jw.blocks.read(pos), 'minecraft:stone')

    def test_plants_replaced_by_stream_water_are_not_undo_conflicts(self):
        """#726: the stream took them with consent, so a decor redo over it stays possible."""
        from types import SimpleNamespace
        from unittest import mock
        from layer_planning import plan_after_undo
        from layer_redo import mask_check
        from pass_mask import build_mask, write_mask
        with JournalWorld() as jw:
            jw.seed((0, 0), ground=True, trees=True)
            fern = 'minecraft:fern'
            blocks = {(20, 61, 20): fern, (21, 61, 20): fern}
            jw.build('cell_0_0_decor', 'decor', blocks, cell=(0, 0))
            jw.build('stream_w1_0_0', 'feature', {(20, 61, 20): 'minecraft:cave_air', (20, 60, 20): 'minecraft:water'},
                     cell=(0, 0), modifies=('cell_0_0_decor',), meta={'kind': 'stream_water', 'way': 'w1'})
            mask = build_mask('decor', (0, 0), 'cell_0_0_decor', blocks, lambda p: True)
            world = SimpleNamespace(block=lambda *p: jw.blocks.read(p))
            masks = jw.root / 'masks'
            write_mask(mask, masks)
            with mock.patch('pass_mask.read_mask', return_value=mask), \
                    mock.patch('pass_mask.shared_positions', return_value=set()):
                self.assertEqual(mask_check(jw.reg, (0, 0), 'decor', True, lambda layer: True, world), (None, []))
                jw.blocks.write((21, 61, 20), 'minecraft:stone')
                refusal, _ = mask_check(jw.reg, (0, 0), 'decor', True, lambda layer: True, world)
            self.assertIn('1 undo mask conflicts', refusal)             # a hand change still stops it
            jw.blocks.write((21, 61, 20), fern)
            self.assertEqual(plan_after_undo('decor', (0, 0), world, mask_dir=masks).conflicts, [])
            from cell_journal import Undo
            jw.reg.change(Undo('cell_0_0_decor'), jw.apply)
            self.assertEqual(jw.blocks.read((20, 61, 20)), 'minecraft:cave_air')
            self.assertEqual(jw.blocks.read((21, 61, 20)), 'minecraft:air')

    def test_production_hover_refuses_missing_player_or_unconfirmed_view(self):
        from types import SimpleNamespace
        from unittest import mock
        from layer_redo import LayerCommands
        backend = LayerCommands('demo', (0, 0))
        with mock.patch('active_world.load_world_config', return_value={}), mock.patch('mc_paced.Paced'):
            with self.assertRaisesRegex(ValueError, 'explicit player_uuid'):
                backend.hover((0, 0))
        for pitch, success in ((90, True), (0, False)):
            info = f'x: 64\ny: 100\nz: 64\npitch: {pitch}\ngameMode: spectator'
            m = mock.Mock()
            m.text.return_value = info
            with self.subTest(pitch=pitch), \
                    mock.patch('active_world.load_world_config', return_value={'player_uuid': 'selected-player'}), \
                    mock.patch('mc_paced.Paced', return_value=m), \
                    mock.patch('mc_player.move_player') as move, \
                    mock.patch('site_kit.fresh_planning_world'), \
                    mock.patch('surface_probe.surface_y', return_value=(60, 'grass_block')), \
                    mock.patch('cell_registry.view_registry', return_value=SimpleNamespace(entries=lambda **kw: [])):
                if success:
                    backend.hover((0, 0))
                else:
                    with self.assertRaisesRegex(ValueError, 'not hovering'):
                        backend.hover((0, 0))
                move.assert_called_once()
                m.call.assert_called_once_with('player_get_info', {'uuid': 'selected-player'})

    def test_undo_runs_element_undo(self):
        from layer_redo import LayerCommands
        backend = LayerCommands('demo', (3, -4))
        calls = []
        backend.command = lambda *args: calls.append(args)
        backend.undo((3, -4), 'decor')
        self.assertEqual(calls, [
            ('element_undo.py', '--cell', '3,-4', '--pass', 'decor', '--apply'),
        ])


class TestSequenceGates(unittest.TestCase):
    """Task 660: every undo and apply gate, neighbours included, refuses before anything is undone."""

    NEAR, NEXT = (0, 0), (1, 0)

    def world(self, stack, overhang='minecraft:oak_leaves[persistent=true]'):
        """A cell with trees reaching into the next cell, and decor; both cells validated."""
        import cellmath
        from unittest import mock
        from cell_readiness import ReadinessPolicy
        jw = stack.enter_context(JournalWorld())
        for cell in (self.NEAR, self.NEXT):
            jw.seed(cell, ghost_ground=True, ground=True)
        edge = cellmath.bounds(self.NEXT)[0]
        jw.build('near_trees', 'trees', {(edge - 1, 61, 8): 'minecraft:oak_log', (edge, 61, 8): overhang},
                 cell=self.NEAR)
        jw.seed(self.NEAR, decor=True)
        self.facts = {cell: {'revision': 'before', 'clip_coverage': 1., 'aerial_coverage': 1., 'lidar_missing': []}
                      for cell in (self.NEAR, self.NEXT)}
        self.groups = {}
        evidence = mock.Mock(spec=['facts', 'candidates'])
        evidence.facts.side_effect = lambda cell: dict(self.facts[tuple(cell)])
        evidence.candidates.side_effect = lambda reg, cell: list(self.groups.get(tuple(cell), []))
        policy = ReadinessPolicy(jw.reg, evidence)
        policy.validate(self.NEAR)
        policy.validate(self.NEXT)
        return jw, policy

    def run_redo(self, stack, jw, policy, layers=('trees', 'decor'), *, live):
        """The production adapter over the synthetic journal; returns (result, commands run)."""
        from unittest import mock
        from layer_redo import LayerCommands
        backend = LayerCommands('demo', self.NEAR)
        with mock.patch('world_discovery.require_running_world'), \
                mock.patch('garden_sources.frontage_coverage_for_cell', return_value={}), \
                mock.patch('cell_registry.view_registry', return_value=jw.reg), \
                mock.patch('readiness_evidence.policy_for', return_value=policy), \
                mock.patch('site_kit.fresh_planning_world'), \
                mock.patch('layer_redo.mask_check', return_value=(None, [])), \
                mock.patch.object(backend, 'has_mask', return_value=True), \
                mock.patch.object(backend, 'hover'), mock.patch.object(backend, 'cue'), \
                mock.patch.object(backend, 'command') as command:
            return redo(self.NEAR, list(layers), backend, live=live), command.call_args_list

    def assert_refused(self, stack, jw, policy, *texts, layers=('trees', 'decor')):
        """Preview and --apply both stop at preflight, run no command and leave the journal alone."""
        before = jw.reg.journal_path.read_bytes()
        for live in (False, True):
            with self.subTest(live=live):
                result, commands = self.run_redo(stack, jw, policy, layers, live=live)
                self.assertFalse(result['ok'], result)
                self.assertEqual(result['failed']['stage'], 'preflight')
                for text in texts:
                    self.assertIn(text, result['failed']['reason'])
                self.assertEqual((commands, result['completed'], result['left_undone']), ([], [], []))
        self.assertEqual(jw.reg.journal_path.read_bytes(), before)
        return result['failed']['reason']

    def test_unready_neighbour_of_the_second_undo_refuses_before_the_first(self):
        import contextlib
        with contextlib.ExitStack() as stack:
            jw, policy = self.world(stack, 'minecraft:oak_log')
            self.facts[self.NEXT]['revision'] = 'changed'
            self.groups[self.NEXT] = [{'id': 'way-1'}]
            reason = self.assert_refused(
                stack, jw, policy, 'undo trees: 1,0: validation stale (evidence facts changed) [clear: ',
                '1 eligible groups unaccounted for [clear: ', 'prepare --cell 1,0 --apply')
            self.assertNotIn('undo decor', reason)

    def test_unready_leaf_only_neighbour_lets_the_sequence_run(self):
        import contextlib
        with contextlib.ExitStack() as stack:
            jw, policy = self.world(stack)
            self.facts[self.NEXT]['revision'] = 'changed'
            self.groups[self.NEXT] = [{'id': 'way-1'}]
            for live in (False, True):
                result, _commands = self.run_redo(stack, jw, policy, live=live)
                self.assertTrue(result['ok'], result)

    def test_ready_neighbour_lets_the_sequence_run(self):
        import contextlib
        with contextlib.ExitStack() as stack:
            jw, policy = self.world(stack)
            preview, _none = self.run_redo(stack, jw, policy, live=False)
            self.assertTrue(preview['ok'], preview)
            result, commands = self.run_redo(stack, jw, policy, live=True)
            self.assertTrue(result['ok'], result)
            self.assertEqual([c.args[0] for c in commands if '--apply' in c.args],
                             ['element_undo.py', 'element_undo.py', 'trees_layer.py', 'decor_layer.py'])

    def test_trunk_reaching_a_neighbour_needs_it_ready_for_trees_but_leaves_do_not(self):
        import contextlib
        from cell_journal import Note
        for overhang, refused in (('minecraft:oak_log', True), ('minecraft:oak_leaves[persistent=true]', False)):
            with self.subTest(overhang=overhang), contextlib.ExitStack() as stack:
                jw, policy = self.world(stack, overhang)
                jw.reg.change(Note(self.NEXT, 'plan_feature', 'house', 'house'))
                policy.validate(self.NEXT)
                if refused:
                    self.assert_refused(stack, jw, policy,
                                        'apply trees: 1,0: planned features must land before trees: house')
                else:
                    result, _commands = self.run_redo(stack, jw, policy, live=False)
                    self.assertTrue(result['ok'], result)

    def test_mismatched_trees_refuse_the_decor_undo_that_runs_before_their_own(self):
        import contextlib
        from cell_journal import Build
        with contextlib.ExitStack() as stack:
            jw, policy = self.world(stack)
            jw.reg.change(Build('near_trees', 'trees', {(1, 61, 8): 'minecraft:birch_log'}, cell=self.NEAR),
                          lambda writes: None)
            self.assert_refused(stack, jw, policy, 'undo decor: 0,0: recovery: mismatched apply near_trees')
            result, _commands = self.run_redo(stack, jw, policy, ['trees'], live=False)
            self.assertTrue(result['ok'], result)          # its own undo removes the mismatch

    def cli(self, backend, *args):
        """Run the CLI under a held lock; returns (exit code, JSON result, stderr)."""
        import contextlib
        import io
        import json
        from unittest import mock
        import layer_redo
        out, err = io.StringIO(), io.StringIO()
        with mock.patch('script_env.activate_world_from_args'), mock.patch('site_lock.check'), \
                mock.patch.object(layer_redo, 'LayerCommands', return_value=backend), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = layer_redo.main(['--world', 'unit-test', '--cell', '0,0', '--layers', 'trees,decor',
                                    '--locked', *args])
        text = out.getvalue()
        return code, json.loads(text[text.index('{\n'):]), err.getvalue()

    def test_later_refusal_names_the_exact_restore_command(self):
        with JournalWorld() as jw:
            jw.seed((0, 0), ground=True, trees=True, decor=True)
            backend = MemoryLayers(jw)
            undo = backend.undo

            def refuse_trees(cell, layer):
                if layer == 'trees':
                    raise ValueError('undo refused before writes')
                undo(cell, layer)
            backend.undo = refuse_trees
            code, result, err = self.cli(backend, '--apply')
            command = 'python3 scripts/redo_layer.py --world unit-test --cell 0,0 --layers decor --apply'
            self.assertEqual(code, 1)
            self.assertEqual((result['failed']['stage'], result['left_undone']), ('undo trees', ['decor']))
            self.assertEqual(result['restore'], command)
            self.assertIn(command, err)

    def test_restore_after_a_stopped_ground_passes_the_redo_gates(self):
        import contextlib
        from cell_journal import Note
        with contextlib.ExitStack() as stack:
            jw, policy = self.world(stack)
            jw.reg.change(Note(self.NEAR, 'plan_feature', 'house', 'house'))
            jw.seed(self.NEAR, features=('house',))                 # later than the ground: ground is stale
            policy.validate(self.NEAR)
            backend = MemoryLayers(jw, 'ground')
            code, result, _err = self.cli(backend, '--apply', '--layers', 'ground,trees,decor')
            self.assertEqual((code, result['failed']['stage']), (1, 'apply ground'))
            self.assertEqual(result['left_undone'], ['decor', 'trees'])
            layers = result['restore'].split('--layers ')[1].split()[0].split(',')
            self.assertEqual(layers, ['ground', 'trees', 'decor'])

    def test_restore_command_uses_apply_order_and_keeps_the_confirmation(self):
        from layer_redo import restore_command
        self.assertEqual(restore_command('w', (3, -4), ['decor', 'trees'], confirm_deferred=True),
                         'python3 scripts/redo_layer.py --world w --cell 3,-4 --layers trees,decor --apply '
                         '--confirm-deferred')

    def test_refused_preview_exits_nonzero_and_says_nothing_was_undone(self):
        with JournalWorld() as jw:
            code, result, err = self.cli(MemoryLayers(jw, 'preflight'))
            self.assertEqual(code, 1)
            self.assertNotIn('restore', result)
            self.assertIn('NOT ready for --apply; nothing was undone', err)
            self.assertIn('mask conflict', err)


class TestSkipChanged(unittest.TestCase):
    """Task 592: drifted decor mask positions refuse a redo unless --skip-changed leaves them."""

    def drifted_decor(self, jw, drift=2):
        from pass_mask import build_mask
        jw.seed((0, 0), ground=True)
        name = 'seed_0_0_decor'
        jw.build(name, 'decor', {(2 + i, 61, 9): 'minecraft:poppy' for i in range(8)}, cell=(0, 0))
        blocks = jw.reg.recorded(name)
        mask = build_mask('decor', (0, 0), name, blocks, lambda p: True)
        drifted = sorted(blocks)[:drift]
        for pos in drifted:
            jw.blocks.write(pos, 'minecraft:dirt')
        return mask, drifted, len(blocks)

    def patches(self, jw, mask, backend, stack):
        from types import SimpleNamespace
        from unittest import mock
        for target in (
                mock.patch('world_discovery.require_running_world'),
                mock.patch('garden_sources.frontage_coverage_for_cell', return_value={}),
                mock.patch('cell_registry.view_registry', return_value=jw.reg),
                mock.patch('readiness_evidence.policy_for',
                           return_value=SimpleNamespace(check=lambda *a, **k: {'ready': True})),
                mock.patch.object(backend, 'has_mask', side_effect=lambda layer: layer == 'decor'),
                mock.patch('site_kit.fresh_planning_world',
                           return_value=SimpleNamespace(block=lambda *p: jw.blocks.read(p))),
                mock.patch('pass_mask.read_mask', return_value=mask),
                mock.patch('pass_mask.shared_positions', return_value=set()),
                mock.patch.object(backend, 'hover'),
                mock.patch.object(backend, 'cue')):
            stack.enter_context(target)

    def test_without_the_option_drifted_positions_still_refuse_before_any_undo(self):
        import contextlib
        from unittest import mock
        from layer_redo import LayerCommands
        with JournalWorld() as jw, contextlib.ExitStack() as stack:
            mask, _drifted, _total = self.drifted_decor(jw)
            backend = LayerCommands('demo', (0, 0))
            self.patches(jw, mask, backend, stack)
            command = stack.enter_context(mock.patch.object(backend, 'command'))
            for live in (False, True):
                result = redo((0, 0), ['decor'], backend, live=live)
                self.assertFalse(result['ok'])
                self.assertEqual(result['failed']['stage'], 'preflight')
                self.assertIn('2 undo mask conflicts; nothing undone', result['failed']['reason'])
                self.assertIn('--skip-changed', result['failed']['reason'])   # what clears it
                self.assertNotIn('left_changed', result)
            command.assert_not_called()

    def test_mask_preflight_reports_swaps_once_without_hiding_true_conflicts(self):
        import contextlib
        import io
        from unittest import mock
        from layer_redo import LayerCommands
        from pass_mask import build_mask

        a, b, c = (2, 61, 9), (3, 61, 9), (4, 61, 9)
        grass, dirt = 'minecraft:grass_block', 'minecraft:dirt'
        planned = {a: grass, b: dirt, c: grass}
        with JournalWorld() as jw, contextlib.ExitStack() as stack:
            jw.seed((0, 0), ground=True)
            jw.build('seed_0_0_decor', 'decor', planned, cell=(0, 0))
            mask = build_mask('decor', (0, 0), 'seed_0_0_decor', planned, lambda p: True)
            jw.blocks.write_many({a: dirt, b: grass, c: 'minecraft:coarse_dirt'})
            backend = LayerCommands('demo', (0, 0))
            self.patches(jw, mask, backend, stack)
            command = stack.enter_context(mock.patch.object(backend, 'command'))
            for live in (False, True):
                with self.subTest(live=live), contextlib.redirect_stdout(io.StringIO()) as out:
                    refused = redo((0, 0), ['decor'], backend, live=live)
                    self.assertFalse(refused['ok'])
                    self.assertIn('1 undo mask conflicts', refused['failed']['reason'])
                    self.assertEqual(out.getvalue().count('accepted 2 dirt/grass swap(s)'), 1)
            command.assert_not_called()

            backend.skip_changed = True
            with contextlib.redirect_stdout(io.StringIO()) as out:
                preview = redo((0, 0), ['decor'], backend, live=False)
            self.assertTrue(preview['ok'])
            self.assertEqual(preview['left_changed']['decor']['count'], 1)
            self.assertEqual(out.getvalue().count('accepted 2 dirt/grass swap(s)'), 1)

            with contextlib.redirect_stdout(io.StringIO()) as out:
                result = redo((0, 0), ['decor'], backend, live=True)
            self.assertTrue(result['ok'])
            self.assertNotIn('dirt/grass swap(s)', out.getvalue())
            self.assertIn('element_undo.py', [call.args[0] for call in command.call_args_list])

    def test_with_the_option_undo_gets_it_and_the_report_lists_the_left_positions(self):
        import contextlib
        from unittest import mock
        from layer_redo import LayerCommands
        with JournalWorld() as jw, contextlib.ExitStack() as stack:
            mask, drifted, _total = self.drifted_decor(jw)
            backend = LayerCommands('demo', (0, 0), skip_changed=True)
            self.patches(jw, mask, backend, stack)
            command = stack.enter_context(mock.patch.object(backend, 'command'))
            preview = redo((0, 0), ['decor'], backend, live=False)
            command.assert_not_called()
            result = redo((0, 0), ['decor'], backend, live=True)
            for report in (preview, result):
                self.assertTrue(report['ok'], report)
                left = report['left_changed']['decor']
                self.assertEqual(left['count'], 2)
                self.assertEqual([row['pos'] for row in left['positions']], [list(p) for p in drifted])
                self.assertEqual({row['live'] for row in left['positions']}, {'minecraft:dirt'})
            undo = [c.args for c in command.call_args_list if c.args[0] == 'element_undo.py']
            self.assertEqual(undo, [('element_undo.py', '--cell', '0,0', '--pass', 'decor', '--apply',
                                     '--skip-changed')])
            others = [c.args for c in command.call_args_list if c.args[0] != 'element_undo.py']
            self.assertTrue(others)
            for args in others:
                self.assertNotIn('--skip-changed', args)           # only the undo steps get it

    def test_option_without_drift_reports_nothing_left(self):
        import contextlib
        from unittest import mock
        from layer_redo import LayerCommands
        with JournalWorld() as jw, contextlib.ExitStack() as stack:
            mask, _drifted, _total = self.drifted_decor(jw, drift=0)
            backend = LayerCommands('demo', (0, 0), skip_changed=True)
            self.patches(jw, mask, backend, stack)
            stack.enter_context(mock.patch.object(backend, 'command'))
            result = redo((0, 0), ['decor'], backend, live=True)
            self.assertTrue(result['ok'], result)
            self.assertNotIn('left_changed', result)

    def test_cli_flag_reaches_the_backend_and_survives_the_lock_wrapper(self):
        from unittest import mock
        import layer_redo
        with mock.patch.dict('os.environ', {'SITE_OWNER': ''}), \
                mock.patch('script_env.activate_world_from_args'), \
                mock.patch('site_lock.run', return_value=0) as run:
            layer_redo.main(['--world', 'unit-test', '--cell', '0,0', '--layers', 'decor', '--apply',
                             '--skip-changed'])
        self.assertIn('--skip-changed', run.call_args.args[2])
        backend = mock.Mock(left_changed={})
        backend.has_mask.return_value = False
        with mock.patch('script_env.activate_world_from_args'), \
                mock.patch.object(layer_redo, 'LayerCommands', return_value=backend) as made:
            layer_redo.main(['--world', 'unit-test', '--cell', '0,0', '--layers', 'decor', '--skip-changed'])
        self.assertTrue(made.call_args.kwargs['skip_changed'])
