"""Structure reapply over generated ground: real journal with synthetic builder commands."""
import contextlib
import io
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest import mock

from cell_journal import Note, Undo
from cell_readiness import ReadinessPolicy, stale_ground
import feature_reapply
from journal_testkit import JournalWorld
from site_kit import Plan


class StructureGroundRebuildTests(unittest.TestCase):
    def run_rebuild(self, *, changed=True, pending=False, authorized=False, fail=None, live=True,
                    blocked=False, dependent=False, prior_override=False, already_undone=False):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        jw = stack.enter_context(JournalWorld())
        feature = 'structure_0_0_1'
        old = (1, 10, 1)
        new = (130, 10, 1)
        deck = (1, 15, 1)
        for cell in ((0, 0), (1, 0)):
            jw.seed(cell, ghost_ground=True)
            jw.reg.change(Note(cell, 'plan_feature', 'synthetic bridge', feature))
        jw.blocks.write(old, 'minecraft:black_concrete')
        command = ['python3', str(Path(feature_reapply.TOOL_ROOT) / 'scripts/structure_build.py'),
                   str(jw.root / 'bridge.json')]
        meta = {'kind': 'structure', 'builder_name': 'structure_build',
                'builder': {'kind': 'spec', 'path': command[2]}}
        jw.build(feature, 'feature', {old: 'minecraft:stone', deck: 'minecraft:stone'}, meta=meta)
        if dependent:
            jw.build('dependent', 'feature', {(3, 15, 1): 'minecraft:stone'},
                     meta={'requires_features': [feature]})
        surfaces = {old: 'minecraft:grass_block', (2, 10, 1): 'minecraft:grass_block',
                    new: 'minecraft:gray_concrete', (131, 10, 1): 'minecraft:grass_block'}
        for cell, cells in (((0, 0), {(2, 10, 1): surfaces[(2, 10, 1)]}),
                            ((1, 0), {new: surfaces[new], (131, 10, 1): surfaces[(131, 10, 1)]})):
            jw.build('ground_' + str(cell[0]), 'ground', cells, cell=cell)
        if pending:
            jw.reg.change(Note((1, 0), 'plan_feature', 'waiting for the other feature', 'annex'))
        if prior_override:
            jw.reg.change(Note((1, 0), 'ground_order-override', 'owner: earlier ground authorization', 'annex'))
        if already_undone:
            jw.reg.change(Undo(feature), jw.apply)
        evidence = SimpleNamespace(
            facts=lambda cell: {'revision': 'synthetic', 'clip_coverage': 1.,
                                'aerial_coverage': 1., 'lidar_missing': []},
            candidates=lambda reg, cell: [])
        policy = ReadinessPolicy(jw.reg, evidence)
        for cell in ((0, 0), (1, 0)):
            policy.validate(cell)
        if blocked:
            jw.reg.change(Note((1, 0), 'hold', 'owner hold'))
        jw.reg.build_policy = policy.enforce
        target = {deck: 'minecraft:stone'}
        if changed:
            target[new] = 'minecraft:stone_bricks'
        plan = Plan(feature)
        plan.cells = target
        calls = []

        def validate_structure(preview_modifies=()):
            owners = jw.reg.owned(target, exclude=(feature, *preview_modifies), real_only=True)
            if any(owners[p][1] != state for p, state in target.items() if p in owners):
                raise feature_reapply.subprocess.CalledProcessError(1, command)

        def preview(path, *, reg, ground, preview_modifies=(), **kwargs):
            calls.append('structure preview')
            validate_structure(preview_modifies)

        def process(cmd, **kwargs):
            script = Path(cmd[1]).stem
            apply = '--apply' in cmd
            if script == 'element_undo':
                name = cmd[-2]
                calls.append('undo ' + name)
                if fail == 'undo':
                    raise feature_reapply.subprocess.CalledProcessError(1, cmd)
                jw.reg.change(Undo(name), jw.apply)
            elif script == 'structure_build':
                calls.append('structure apply' if apply else 'structure preview')
                validate_structure()
                if apply and fail != 'structure-no-entry':
                    jw.build(feature, 'feature', target, meta=meta)
            elif script == 'ground_layer':
                cell = tuple(map(int, cmd[cmd.index('--cell') + 1].split(',')))
                calls.append(('ground apply ' if apply else 'ground preview ') + str(cell[0]))
                if apply:
                    if fail == 'ground':
                        raise feature_reapply.subprocess.CalledProcessError(1, cmd)
                    if fail != 'ground-no-entry':
                        cells = {p: state for p, state in surfaces.items() if p[0] // 128 == cell[0]
                                 and p not in target}
                        jw.build('ground_' + str(cell[0]), 'ground', cells, cell=cell)
            else:
                raise AssertionError(cmd)

        for patcher in (
            mock.patch.object(feature_reapply, 'activate_world_from_args'),
            mock.patch.object(feature_reapply, 'prepare', return_value=command),
            mock.patch('cell_registry.view_registry', return_value=jw.reg),
            mock.patch('site_lock.check'), mock.patch('site_lock.hold', return_value='held'),
            mock.patch('world_discovery.require_running_world'),
            mock.patch('readiness_evidence.policy_for', return_value=policy),
            mock.patch('cell_readiness.site_lock_status', return_value={}),
            mock.patch('structure_feature.load_spec', return_value={'name': feature}),
            mock.patch('structure_feature.ground_for_spec', return_value={}),
            mock.patch('structure_feature.build', return_value=(plan, {})),
            mock.patch('structure_feature.run', side_effect=preview),
            mock.patch.object(feature_reapply.subprocess, 'run', side_effect=process),
        ):
            stack.enter_context(patcher)
        before = jw.reg.journal_path.read_bytes()
        out, err = io.StringIO(), io.StringIO()
        args = ['--world', 'unit-test', feature] + (['--apply', '--locked'] if live else [])
        if authorized:
            args += ['--ground-first', 'owner approved ground after this bridge rebuild']
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = feature_reapply.main(args)
        return SimpleNamespace(code=code, jw=jw, calls=calls, before=before, error=err.getvalue(),
                               output=out.getvalue(), old=old, new=new, target=target)

    def test_rebuild_refreshes_old_and_new_ground_after_changed_landing(self):
        result = self.run_rebuild()
        self.assertEqual(result.code, 0, result.error)
        self.assertEqual(result.jw.blocks.read(result.old), 'minecraft:grass_block')
        self.assertEqual(result.jw.blocks.read(result.new), 'minecraft:stone_bricks')
        for cell in ((0, 0), (1, 0)):
            self.assertIsNone(stale_ground(result.jw.reg, cell))
        self.assertLess(result.calls.index('undo ground_1'), result.calls.index('structure apply'))
        self.assertLess(result.calls.index('structure apply'), result.calls.index('ground apply 0'))

    def test_shrinking_structure_restores_surface_in_its_old_cell(self):
        result = self.run_rebuild(changed=False)
        self.assertEqual(result.code, 0, result.error)
        self.assertEqual(result.jw.blocks.read(result.old), 'minecraft:grass_block')
        self.assertIsNone(stale_ground(result.jw.reg, (0, 0)))

    def test_ground_first_question_leaves_every_build_intact(self):
        result = self.run_rebuild(pending=True)
        self.assertEqual(result.code, 1)
        self.assertIn('OWNER_QUESTION', result.error)
        self.assertIn('rebuild-structure-ground-first', result.error)
        self.assertIn('--ground-first', result.error)
        self.assertEqual(result.jw.reg.journal_path.read_bytes(), result.before)
        self.assertEqual(result.calls, [])

    def test_explicit_ground_first_reason_records_a_fresh_override_after_the_rebuild(self):
        result = self.run_rebuild(pending=True, authorized=True)
        self.assertEqual(result.code, 0, result.error)
        override = result.jw.reg.ground_order_override((1, 0))
        self.assertEqual(override[0], frozenset({'annex'}))
        feature = result.jw.reg.entries(plan='structure_0_0_1')[-1]
        ground = result.jw.reg.entries(plan='ground_1')[-1]
        self.assertLess(feature.seq, override[2])
        self.assertLess(override[2], ground.seq)
        self.assertIn('owner approved ground after this bridge rebuild', override[1])

    def test_preview_is_read_only_and_describes_the_ground_sequence(self):
        result = self.run_rebuild(live=False)
        self.assertEqual(result.code, 0, result.error)
        self.assertEqual(result.jw.reg.journal_path.read_bytes(), result.before)
        self.assertEqual(result.calls, ['structure preview'])
        self.assertIn('regenerate ground', result.output)

    def test_ground_neighbour_hold_stops_before_any_undo(self):
        result = self.run_rebuild(blocked=True)
        self.assertEqual(result.code, 1)
        self.assertIn('owner hold', result.error)
        self.assertEqual(result.jw.reg.journal_path.read_bytes(), result.before)
        self.assertEqual(result.calls, [])

    def test_dependent_structure_refuses_before_ground_is_removed(self):
        result = self.run_rebuild(dependent=True)
        self.assertEqual(result.code, 1)
        self.assertIn('undo dependent features first', result.error)
        self.assertEqual(result.jw.reg.journal_path.read_bytes(), result.before)
        self.assertEqual(result.calls, [])

    def test_previous_ground_first_override_does_not_authorize_this_rebuild(self):
        result = self.run_rebuild(pending=True, prior_override=True)
        self.assertEqual(result.code, 1)
        self.assertIn('fresh owner authorization', result.error)
        self.assertEqual(result.jw.reg.journal_path.read_bytes(), result.before)

    def test_reapply_after_a_clean_structure_undo_still_refreshes_ground(self):
        result = self.run_rebuild(already_undone=True)
        self.assertEqual(result.code, 0, result.error)
        self.assertNotIn('undo structure_0_0_1', result.calls)
        self.assertEqual(result.jw.blocks.read(result.old), 'minecraft:grass_block')
        self.assertIsNone(stale_ground(result.jw.reg, (0, 0)))

    def test_journal_undo_preview_uses_real_before_values_without_writing(self):
        with JournalWorld() as jw:
            pos = (1, 10, 1)
            jw.blocks.write(pos, 'minecraft:black_concrete')
            jw.build('structure', 'feature', {pos: 'minecraft:stone'})
            before = jw.reg.journal_path.read_bytes()
            preview = jw.reg.preview_undo('structure')
            self.assertEqual(preview.cells[pos], 'minecraft:black_concrete')
            self.assertEqual(jw.reg.journal_path.read_bytes(), before)
            self.assertEqual(jw.blocks.read(pos), 'minecraft:stone')

    def test_structure_and_ground_failures_report_pending_ground_without_rollback(self):
        for fail in ('undo', 'structure-no-entry', 'ground', 'ground-no-entry'):
            with self.subTest(fail=fail):
                result = self.run_rebuild(fail=fail)
                self.assertEqual(result.code, 1, result.error)
                self.assertIn('Ground still pending:', result.error)
                self.assertIn('no automatic rollback', result.error)
                if fail in ('undo', 'structure-no-entry'):
                    self.assertFalse(any(call.startswith('ground apply') for call in result.calls))

    def test_locked_parent_forwards_ground_first_authorization(self):
        with mock.patch.object(feature_reapply, 'activate_world_from_args'), \
                mock.patch('site_lock.run', return_value=0) as run:
            self.assertEqual(feature_reapply.main([
                '--world', 'unit-test', 'structure_0_0_1', '--apply', '--ground-first', 'owner reason']), 0)
        argv = run.call_args.args[2]
        self.assertEqual(argv[argv.index('--ground-first') + 1], 'owner reason')

    def test_ground_first_reason_cannot_be_empty(self):
        with self.assertRaisesRegex(SystemExit, 'non-empty'):
            feature_reapply.main(['--world', 'unit-test', 'structure_0_0_1', '--ground-first', ' '])

