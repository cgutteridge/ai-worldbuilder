"""Deferred candidate groups stay visible without forbidding an acknowledged apply."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest import mock

import cell_registry as CR
from cell_journal import Build, Note, Refused
from cell_preparation import prepare_cell
from cell_readiness import ReadinessPolicy, format_readiness
from journal_testkit import JournalWorld
from readiness_evidence import LocalEvidence
from registry_next import next_task
import step_log


CELL = (0, 0)
LEGACY = 'houses_welbeck_avenue'


def houses(refs):
    """A synthetic group whose name collides with the old street-wide plan."""
    return {'kind': 'houses', 'street': 'Welbeck Avenue', 'label': 'Welbeck Avenue houses',
            'refs': refs, 'area': len(refs), 'bbox': (0, 0, 1, 1)}


GROUPS = [houses([f'w{n}' for n in range(start, end)])
          for start, end in ((10, 15), (20, 24), (30, 35))]


class DeferredGroupsTest(unittest.TestCase):
    def setUp(self):
        self.world = JournalWorld()
        self.world.__enter__()
        self.addCleanup(self.world.__exit__)
        self.reg = self.world.reg
        self.world.seed(CELL, features=(LEGACY,))
        self.world.seed(CELL, ground=True)
        self.evidence = LocalEvidence(self.world.root)
        self.evidence._index = SimpleNamespace(areas=[], buildings=[], streets=[])
        patches = [
            mock.patch.object(self.evidence, 'facts', return_value={
                'revision': 'synthetic', 'clip_coverage': 1., 'aerial_coverage': 1., 'lidar_missing': []}),
            mock.patch.object(self.evidence, 'refresh'),
            mock.patch('cell_features.footprint_progress', side_effect=lambda *a, **k: {'unbuilt': list(GROUPS)}),
            mock.patch('cell_features.missing_water_bodies', return_value=[]),
            mock.patch('railway_feature.proposal', return_value=[]),
            mock.patch.dict(os.environ, {'UNATTENDED': ''}),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.policy = ReadinessPolicy(self.reg, self.evidence)

    def prepare(self):
        repairs = SimpleNamespace(preflight=lambda *a: {'inputs': [], 'blockers': []})
        return prepare_cell(self.reg, self.evidence, CELL, apply=True, repairs=repairs,
                            check_lock=lambda: None)

    def layer(self, layer='ground'):
        cells = {} if layer == 'labels' else {(15, 65, 15): 'minecraft:stone'}
        return Build(f'test_{layer}', layer, cells, cell=CELL)

    def test_prepare_and_status_name_every_deferred_group_without_planning_it(self):
        report = self.prepare()
        self.assertTrue(report['ready'])
        self.assertTrue(report['validated'])
        self.assertFalse(report['complete'])
        self.assertEqual(report['candidates'], [])
        self.assertEqual([len(row['refs']) for row in report['deferred']], [5, 4, 5])
        self.assertEqual([f.id for f in self.reg.cell(CELL).features], [LEGACY])
        for output in (format_readiness(report), CR._format_status(self.reg, '0,0', policy=self.policy)):
            self.assertEqual(output.count('deferred, not planned'), 3)
            self.assertIn('5 houses in Welbeck Avenue', output)
            self.assertIn('4 houses in Welbeck Avenue', output)

    def test_propose_lists_deferred_groups_even_when_recording_no_candidates(self):
        out = io.StringIO()
        with mock.patch.object(CR, 'activate_world_from_args', return_value=self.world.root), \
                mock.patch.object(CR, 'view_registry', return_value=self.reg), \
                mock.patch.object(CR, 'propose_feature_candidates', return_value=GROUPS), \
                mock.patch('cell_features.clip_coverage', return_value=1.), redirect_stdout(out):
            code = CR.main(['--world', 'unit-test', 'propose-features', '--cell', '0,0', '--record'])
        self.assertEqual(code, 0)
        self.assertEqual(out.getvalue().count('deferred, not planned'), 3)
        self.assertNotIn('recorded plan_feature', out.getvalue())

    def test_deferred_prevents_completion_and_queue_retains_the_reason_without_candidate_audit(self):
        self.prepare()
        self.reg.build_policy = self.policy.enforce
        with mock.patch.dict(os.environ, {'UNATTENDED': '1'}), redirect_stdout(io.StringIO()):
            for layer in ('trees', 'decor', 'labels'):
                self.reg.change(self.layer(layer), self.world.apply)
        self.assertTrue(self.reg.cell(CELL).done)
        with mock.patch.object(self.evidence, 'candidates', side_effect=AssertionError('queue audited')):
            report = self.policy.check(CELL, inspect_candidates=False)
            task = next_task(self.reg, policy=self.policy, cell=CELL)
        self.assertFalse(report['complete'])
        self.assertTrue(report['ready'])
        self.assertEqual(task['kind'], 'needs-prep')
        self.assertIn('deferred, not planned', task['reasons'][0])

    def test_all_layer_applies_require_confirmation_before_writes(self):
        self.prepare()
        self.reg.build_policy = self.policy.enforce
        for layer in ('ground', 'trees', 'decor'):
            with self.subTest(layer=layer):
                before = self.reg.journal_path.read_bytes()
                out = io.StringIO()
                with mock.patch('builtins.input', side_effect=AssertionError('stdin read')) as prompt, redirect_stdout(out):
                    with self.assertRaises(Refused) as raised:
                        self.reg.change(self.layer(layer), self.world.apply)
                prompt.assert_not_called()
                message = str(raised.exception)
                question = json.loads(message.split('OWNER_QUESTION ', 1)[1])
                self.assertEqual(question['name'], 'apply-deferred-groups')
                self.assertIn(f'Apply {layer}', question['question'])
                self.assertEqual(len(question['deferred']), 3)
                self.assertIn(f'AI_WORLDBUILDER_CONFIRMED_DEFERRED_PLAN=test_{layer}', question['proceed'])
                self.assertEqual(question['undo_first'], 'Nothing')
                self.assertEqual(before, self.reg.journal_path.read_bytes())
                self.assertEqual(out.getvalue().count('deferred, not planned'), 3)

    def test_tty_and_non_tty_refuse_without_stdin_and_explicit_yes_allows_ground(self):
        import deferred_confirmation
        self.prepare()
        self.reg.build_policy = self.policy.enforce
        for tty in (False, True):
            with mock.patch('sys.stdin.isatty', return_value=tty), \
                    mock.patch('builtins.input', side_effect=AssertionError('stdin read')), \
                    redirect_stdout(io.StringIO()):
                with self.assertRaisesRegex(Refused, 'owner confirmation'):
                    self.reg.change(self.layer(), self.world.apply)
        with mock.patch.object(deferred_confirmation, '_explicit_plan', 'test_ground'), \
                mock.patch('builtins.input', side_effect=AssertionError('stdin read')) as prompt, \
                redirect_stdout(io.StringIO()):
            receipt = self.reg.change(self.layer(), self.world.apply)
        prompt.assert_not_called()
        self.assertEqual(receipt.status, 'landed')
        self.assertEqual(len(self.reg.entries()[-1].meta['deferred_groups']), 3)

    def test_unattended_bypass_retains_group_list_in_run_log_and_journal(self):
        self.prepare()
        self.reg.build_policy = self.policy.enforce
        out = io.StringIO()
        with mock.patch.dict(os.environ, {'UNATTENDED': 'true'}), \
                mock.patch('builtins.input', side_effect=AssertionError('unattended asked')), \
                step_log.script_run('scripts/ground_layer.py', ['--cell', '0,0', '--apply'],
                                    root=self.world.root), redirect_stdout(out):
            self.reg.change(self.layer(), self.world.apply)
        row = json.loads(step_log.log_path(self.world.root, layer='ground', cell=CELL).read_text())
        self.assertTrue(row['unattended'])
        self.assertEqual(len(row['deferred_groups']), 3)
        self.assertEqual(sum(len(g['refs']) for g in row['deferred_groups']), 14)
        self.assertEqual(row['deferred_groups'], self.reg.entries()[-1].meta['deferred_groups'])
        self.assertIn('Unattended apply proceeds', out.getvalue())

    def test_explicit_confirmation_is_scoped_to_its_feature(self):
        import deferred_confirmation
        self.prepare()
        self.reg.build_policy = self.policy.enforce
        build = self.layer()
        with mock.patch.object(deferred_confirmation, '_explicit_plan', build.plan), \
                mock.patch('builtins.input', side_effect=AssertionError('explicit yes asked again')), \
                redirect_stdout(io.StringIO()):
            receipt = self.reg.change(build, self.world.apply)
        self.assertEqual(receipt.status, 'landed')
        with mock.patch.object(deferred_confirmation, '_explicit_plan', 'unrelated-feature'), \
                mock.patch('builtins.input', side_effect=EOFError) as prompt, \
                redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(Refused, 'owner confirmation'):
                self.reg.change(self.layer(), self.world.apply)
        prompt.assert_not_called()

    def test_builder_consumes_confirmation_before_starting_other_processes(self):
        from deferred_confirmation import CONFIRMED_PLAN_ENV
        child = subprocess.run([sys.executable, '-c',
                                'import script_env; import deferred_confirmation as consent; '
                                'import os; '
                                'assert consent._explicit_plan == "test-feature"; '
                                'assert consent.CONFIRMED_PLAN_ENV not in os.environ'],
                               cwd=Path(__file__).resolve().parents[2] / 'scripts',
                               env={**os.environ, CONFIRMED_PLAN_ENV: 'test-feature'},
                               capture_output=True, text=True, timeout=10)
        self.assertEqual(child.returncode, 0, child.stderr)

    def test_explicit_confirmation_covers_only_identical_groups_within_one_apply(self):
        import deferred_confirmation
        self.prepare()
        build = self.layer()
        for changed in (False, True):
            with self.subTest(changed=changed), \
                    mock.patch.object(deferred_confirmation, '_explicit_plan', build.plan), \
                    deferred_confirmation.confirmation_scope(), \
                    mock.patch('builtins.input', side_effect=EOFError) as prompt, \
                    redirect_stdout(io.StringIO()):
                self.policy.enforce(build, [CELL])
                if changed:
                    groups = [{**group, 'refs': [*group['refs'], 'w100']} for group in GROUPS]
                    with mock.patch.object(self.evidence, 'deferred', return_value=groups):
                        with self.assertRaisesRegex(Refused, 'owner confirmation'):
                            self.policy.enforce(build, [CELL])
                    prompt.assert_not_called()
                else:
                    self.policy.enforce(build, [CELL])
                    prompt.assert_not_called()

    def test_explicit_confirmation_expires_after_one_apply_even_without_deferred_groups(self):
        import deferred_confirmation
        self.prepare()
        build = self.layer()
        for initially_deferred in (False, True):
            with self.subTest(initially_deferred=initially_deferred), \
                    mock.patch.object(deferred_confirmation, '_explicit_plan', build.plan), \
                    mock.patch('builtins.input', side_effect=EOFError) as prompt, \
                    redirect_stdout(io.StringIO()):
                with deferred_confirmation.confirmation_scope():
                    if initially_deferred:
                        self.policy.enforce(build, [CELL])
                    else:
                        with mock.patch.object(self.evidence, 'deferred', return_value=[]):
                            self.policy.enforce(build, [CELL])
                prompt.assert_not_called()
                with deferred_confirmation.confirmation_scope():
                    with self.assertRaisesRegex(Refused, 'owner confirmation'):
                        self.policy.enforce(build, [CELL])
                prompt.assert_not_called()

    def test_changed_groups_need_new_consent_at_the_second_guard(self):
        import deferred_confirmation
        from deferred_confirmation import confirmation_scope
        self.prepare()
        build = self.layer()
        with mock.patch.object(deferred_confirmation, '_explicit_plan', build.plan), \
                confirmation_scope(), mock.patch('builtins.input', side_effect=AssertionError('stdin read')) as prompt, \
                redirect_stdout(io.StringIO()):
            self.policy.enforce(build, [CELL])
            changed = [{**group, 'refs': [*group['refs'], 'w100']} for group in GROUPS]
            with mock.patch.object(self.evidence, 'deferred', return_value=changed):
                with self.assertRaisesRegex(Refused, 'owner confirmation'):
                    self.policy.enforce(build, [CELL])
        prompt.assert_not_called()

    def test_recorded_owner_approval_covers_every_apply_until_the_groups_change(self):
        import deferred_approvals
        self.prepare()
        self.reg.build_policy = self.policy.enforce
        deferred_approvals.record(f'{CELL[0]},{CELL[1]}', GROUPS)
        with mock.patch('builtins.input', side_effect=AssertionError('asked despite approval')), \
                redirect_stdout(io.StringIO()) as out:
            first = self.reg.change(self.layer(), self.world.apply)
            second = self.reg.change(self.layer(), self.world.apply)
        self.assertEqual((first.status, second.status), ('landed', 'landed'))
        self.assertIn('approval on record', out.getvalue())
        changed = [{**group, 'refs': [*group['refs'], 'w100']} for group in GROUPS]
        with mock.patch.object(self.evidence, 'deferred', return_value=changed), \
                redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(Refused, 'owner confirmation'):
                self.reg.change(self.layer(), self.world.apply)

    def test_approval_is_per_cell_and_ignores_group_order_and_other_cells(self):
        import deferred_approvals as da
        cell = f'{CELL[0]},{CELL[1]}'
        deferred = [{'cell': cell, **group} for group in GROUPS]
        self.assertFalse(da.covers(deferred))
        da.record('9,9', GROUPS)
        self.assertFalse(da.covers(deferred))
        da.record(cell, list(reversed(GROUPS)))
        self.assertTrue(da.covers(deferred))
        self.assertTrue(da.covers(list(reversed(deferred))))
        self.assertFalse(da.covers([*deferred, {'cell': '8,8', **GROUPS[0]}]))
        self.assertFalse(da.covers([]))
        self.assertFalse(da.covers([dict(GROUPS[0])]))

    def test_approve_deferred_command_needs_an_interactive_terminal(self):
        self.prepare()
        with redirect_stdout(io.StringIO()), mock.patch('sys.stdin.isatty', return_value=False), \
                mock.patch('builtins.input', side_effect=AssertionError('stdin read')), \
                mock.patch.object(CR, 'activate_world_from_args', return_value=self.world.root), \
                mock.patch('readiness_evidence.policy_for', return_value=self.policy):
            code = CR.main(['--world', 'unit-test', 'approve-deferred', f'{CELL[0]},{CELL[1]}'])
        self.assertEqual(code, 2)
        self.assertFalse((self.world.root / 'registry' / 'deferred-approvals.jsonl').exists())

    def test_approve_deferred_records_only_an_owner_yes_at_a_terminal(self):
        import deferred_approvals
        self.prepare()
        record = self.world.root / 'registry' / 'deferred-approvals.jsonl'
        for answer, code in (('no', 1), ('yes', 0)):
            with redirect_stdout(io.StringIO()), mock.patch('sys.stdin.isatty', return_value=True), \
                    mock.patch('sys.stdout.isatty', return_value=True), \
                    mock.patch('builtins.input', return_value=answer), \
                    mock.patch.object(CR, 'activate_world_from_args', return_value=self.world.root), \
                    mock.patch('readiness_evidence.policy_for', return_value=self.policy):
                self.assertEqual(CR.main(['--world', 'unit-test', 'approve-deferred', '0,0']), code)
            self.assertEqual(record.exists(), answer == 'yes')
        # The approval the command recorded must match what the apply gate sees.
        gate_view = [{'cell': r['cell'], **item}
                     for r in [self.policy.check(CELL)] for item in r.get('deferred', [])]
        self.assertTrue(gate_view)
        self.assertTrue(deferred_approvals.covers(gate_view))

    def test_malformed_approval_rows_are_ignored_not_fatal(self):
        import deferred_approvals as da
        path = self.world.root / 'registry' / da.FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('[]\nnot json\n{"cell": ["x"], "digest": {}}\n{"cell": "0,0"}\n')
        self.assertFalse(da.covers([{'cell': '0,0', **GROUPS[0]}]))

    def test_suffixed_legacy_collision_is_deferred_and_accounted_refs_are_not(self):
        builds = self.world.root / 'site' / 'builds'
        builds.mkdir(parents=True)
        (builds / f'{LEGACY}.json').write_text(json.dumps({'ways': {'999': 'old house'}}))
        self.reg.change(Note(CELL, 'plan_feature-dismiss', 'retire legacy', LEGACY))
        suffix = LEGACY + '_w13'
        self.reg.change(Note(CELL, 'plan_feature', 'another opaque legacy', suffix))
        groups = CR.candidate_groups(self.reg, CELL, GROUPS)
        self.assertEqual([g['refs'] for g in groups['deferred']], [GROUPS[0]['refs']])
        self.assertEqual(groups['eligible'], GROUPS[1:])
        (builds / f'{suffix}.json').write_text(json.dumps({'ways': {'13': 'covered'}}))
        self.reg.change(Note(CELL, 'plan_feature-dismiss', 'covered house only', suffix))
        groups = CR.candidate_groups(self.reg, CELL, GROUPS)
        self.assertEqual(groups['deferred'], [])
        self.assertEqual(groups['eligible'][0]['refs'], ['w10', 'w11', 'w12', 'w14'])

    def test_explicit_prepare_refreshes_a_resolved_deferred_snapshot(self):
        self.prepare()
        builds = self.world.root / 'site' / 'builds'
        builds.mkdir(parents=True)
        refs = [ref for group in GROUPS for ref in group['refs']]
        (builds / f'{LEGACY}.json').write_text(json.dumps({'ways': {ref[1:]: ref for ref in refs}}))
        report = self.prepare()
        self.assertTrue(report['ready'])
        self.assertEqual(report['deferred'], [])
        self.assertEqual(self.policy.check(CELL, inspect_candidates=False)['deferred'], [])
