"""Reapply over generated ground, trees and decor: real journal with synthetic builder commands."""
import contextlib
import io
import json
import os
from pathlib import Path
import shlex
from types import SimpleNamespace
import unittest
from unittest import mock

from build_ownership import PREVIEW_UNDONE_ENV
from cell_journal import Note, Undo
import cell_registry
from cell_readiness import ReadinessPolicy, stale_ground
import deferred_confirmation
import feature_reapply
import layer_redo
from journal_testkit import JournalWorld
from place_config import plan_name
from site_kit import Plan

FEATURE = 'structure_0_0_1'
CELLS = ((0, 0), (1, 0))
OLD, NEW, DECK = (1, 10, 1), (130, 10, 1), (1, 15, 1)
SURFACES = {(0, 0): {OLD: 'minecraft:grass_block', (2, 10, 1): 'minecraft:grass_block'},
            (1, 0): {NEW: 'minecraft:gray_concrete', (131, 10, 1): 'minecraft:grass_block'}}
TREE = {(4, 14, 4): 'minecraft:oak_leaves'}
DECOR = {(2, 11, 1): 'minecraft:poppy'}


class LayerReapplyTests(unittest.TestCase):
    def run_rebuild(self, *, builder='structure_build', changed=True, pending=False, authorized=False,
                    fail=None, live=True, blocked=False, dependent=False, prior_override=False,
                    already_undone=False, upper=False, drift=False, deferred=False, confirmed=False,
                    overhang=False, stale_validation=False, unplanned=False, holder=None, extra_plan=False,
                    dismissed=False, no_room=False, pins=(), leaked=False, extra_args=()):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        jw = stack.enter_context(JournalWorld())
        # ``holder`` is a cell whose plan holds the feature although it writes no column there.
        cells_used = CELLS + (((0, 1),) if overhang or holder else ())
        for cell in cells_used:
            jw.seed(cell, ghost_ground=True)
        for cell in () if unplanned else ((holder,) if holder else CELLS):
            jw.reg.change(Note(cell, 'plan_feature', 'synthetic feature', FEATURE))
        jw.blocks.write(OLD, 'minecraft:black_concrete')
        command = ['python3', str(Path(feature_reapply.TOOL_ROOT) / f'scripts/{builder}.py'),
                   str(jw.root / 'feature.json')]
        meta = {'builder_name': builder, 'builder': {'kind': 'spec', 'path': command[2]},
                **({'kind': 'structure'} if builder == 'structure_build' else {})}
        jw.build(FEATURE, 'feature', {OLD: 'minecraft:stone', DECK: 'minecraft:stone'}, meta=meta)
        if dependent:
            jw.build('dependent', 'feature', {(3, 15, 1): 'minecraft:stone'},
                     meta={'requires_features': [FEATURE]})
        ground = {(0, 0): {(2, 10, 1): SURFACES[0, 0][2, 10, 1]}, (1, 0): SURFACES[1, 0]}
        for cell in CELLS:
            jw.build(plan_name(cell, 'ground'), 'ground', ground[cell], cell=cell)
        if holder:
            jw.build(plan_name(holder, 'ground'), 'ground', {(5, 10, 200): 'minecraft:grass_block'},
                     cell=holder)
        if upper:
            jw.build(plan_name((0, 0), 'trees'), 'trees', TREE, cell=(0, 0))
            jw.build(plan_name((0, 0), 'decor'), 'decor', DECOR, cell=(0, 0))
        if extra_plan:
            jw.build('trial_roughgrass', 'decor', {(6, 11, 6): 'minecraft:short_grass'}, cell=(0, 0))
        # A neighbour's canopy hanging into the new footprint; its own cell is not touched.
        hanging = (5, 16, 127)
        if overhang:
            jw.build(plan_name((0, 1), 'ground'), 'ground', {(5, 10, 200): 'minecraft:grass_block'},
                     cell=(0, 1))
            jw.build(plan_name((0, 1), 'trees'), 'trees', {hanging: 'minecraft:oak_leaves'}, cell=(0, 1))
        if pending:
            jw.reg.change(Note((1, 0) if pending is True else pending, 'plan_feature',
                               'waiting for the other feature', 'annex'))
        if prior_override:
            jw.reg.change(Note((1, 0), 'ground_order-override', 'owner: earlier ground authorization', 'annex'))
        if already_undone:
            jw.reg.change(Undo(FEATURE), jw.apply)
        groups = [{'kind': 'houses', 'refs': ['w1'], 'label': 'Synthetic houses', 'state': 'deferred'}]
        evidence = SimpleNamespace(
            facts=lambda cell: {'revision': 'synthetic', 'clip_coverage': 1.,
                                'aerial_coverage': 1., 'lidar_missing': []},
            candidates=lambda reg, cell: [],
            deferred=lambda cell: list(groups) if deferred and cell == (1, 0) else [])
        policy = ReadinessPolicy(jw.reg, evidence)
        for cell in cells_used:
            policy.validate(cell)
        for cell in CELLS if dismissed else ():
            jw.reg.change(Note(cell, 'plan_feature-dismiss', 'synthetic reason', FEATURE))
        if dismissed:
            for cell in cells_used:
                policy.validate(cell)
        if blocked:
            jw.reg.change(Note((1, 0), 'hold', 'owner hold'))
        jw.reg.build_policy = policy.enforce
        target = {DECK: 'minecraft:stone'}
        if changed:
            target[NEW] = 'minecraft:stone_bricks'
        if overhang:
            target[hanging] = 'minecraft:stone'
        if unplanned:
            # Most columns now lie in (1, 0), which no note and no earlier build gives the feature.
            target[132, 12, 1] = 'minecraft:stone'
        plan = Plan(FEATURE)
        plan.cells = target
        calls, scripts, commands = [], [], []

        def refuse(cmd):
            raise feature_reapply.subprocess.CalledProcessError(1, cmd)

        def validate_builder(discounted):
            owners = jw.reg.owned(target, exclude=(FEATURE, *discounted), real_only=True)
            if any(owners[p][1] != state for p, state in target.items() if p in owners):
                refuse(command)

        def preview(path, *, reg, ground, preview_modifies=(), **kwargs):
            calls.append('builder preview')
            validate_builder(preview_modifies)

        def build_with_consent(env, asked_for, name, *build_args, **build_kwargs):
            """What the real subprocess does with the one-command consent in its environment."""
            consent = name if env.get(deferred_confirmation.CONFIRMED_PLAN_ENV) == asked_for else None
            with mock.patch.object(deferred_confirmation, '_explicit_plan', consent):
                jw.build(name, *build_args, **build_kwargs)

        def process(cmd, **kwargs):
            script = Path(cmd[1]).stem
            apply = '--apply' in cmd
            env = kwargs.get('env') or {}
            scripts.append((script, apply, env))
            commands.append(cmd)
            if script == 'element_undo':
                if '--cell' in cmd:
                    cell = tuple(map(int, cmd[cmd.index('--cell') + 1].split(',')))
                    layer = cmd[cmd.index('--pass') + 1]
                    calls.append(f'undo {layer} {cell[0]},{cell[1]}')
                    if fail == f'{layer}-undo':
                        refuse(cmd)
                    jw.reg.change(Undo((cell, layer)), jw.apply)
                else:
                    calls.append('undo feature')
                    if fail == 'feature-undo':
                        refuse(cmd)
                    jw.reg.change(Undo(cmd[-2]), jw.apply)
            elif script == builder:
                calls.append('builder apply' if apply else 'builder preview')
                validate_builder(json.loads(env.get(PREVIEW_UNDONE_ENV, '[]')))
                if apply:
                    if fail == 'rebuild':
                        refuse(cmd)
                    if stale_validation:
                        jw.reg.change(Note((0, 0), 'clip_coverage-dismiss', 'synthetic reason', 'synthetic'))
                    if fail != 'rebuild-no-entry':
                        build_with_consent(env, FEATURE, FEATURE, 'feature', target, meta=meta)
            elif script.endswith('_layer'):
                layer = script.removesuffix('_layer')
                cell = tuple(map(int, cmd[cmd.index('--cell') + 1].split(',')))
                label = f'{cell[0]},{cell[1]}'
                calls.append(f'{"apply" if apply else "preview"} {layer} {label}')
                if apply:
                    if fail == f'{layer}-apply':
                        refuse(cmd)
                    if fail == f'{layer}-no-entry':
                        return
                    if no_room and layer == 'trees':
                        if '--allow-empty' not in cmd:
                            refuse(cmd)     # nothing to plant
                        jw.build(plan_name(cell, layer), layer, {}, cell=cell)
                        return
                    cells = {'ground': {p: s for p, s in SURFACES.get(cell, {}).items() if p not in target},
                             'trees': TREE, 'decor': DECOR}[layer]
                    if cell == (0, 1):
                        cells = {'ground': {(5, 10, 200): 'minecraft:grass_block'},
                                 'trees': {(5, 16, 140): 'minecraft:oak_leaves'}}[layer]
                    build_with_consent(env, plan_name(cell, layer), plan_name(cell, layer), layer, cells,
                                       cell=cell)
            else:
                raise AssertionError(cmd)

        def mask_check(reg, cell, layer, undone, has_mask, world, skip_changed=False, *, swaps=None):
            if drift and layer == 'trees' and not skip_changed:
                return 'trees: 3 undo mask conflicts; nothing undone', []
            return None, []

        spec = {'name': FEATURE, 'modifies': [], 'ways': {}}
        for patcher in (
            mock.patch.dict(os.environ, {'UNATTENDED': '',
                                         **({PREVIEW_UNDONE_ENV: '["leaked"]'} if leaked else {})}),
            mock.patch('building_joins.recorded', return_value=list(pins)),
            mock.patch.object(feature_reapply, 'activate_world_from_args'),
            mock.patch.object(feature_reapply, 'prepare', return_value=command),
            mock.patch('cell_registry.view_registry', return_value=jw.reg),
            mock.patch('site_lock.check'), mock.patch('site_lock.hold', return_value='held'),
            mock.patch('world_discovery.require_running_world'),
            mock.patch('readiness_evidence.policy_for', return_value=policy),
            mock.patch('cell_readiness.site_lock_status', return_value={}),
            mock.patch('layer_redo.mask_check', side_effect=mask_check),
            mock.patch('site_kit.fresh_planning_world'),
            mock.patch('structure_feature.load_spec', return_value=spec),
            mock.patch('structure_feature.ground_for_spec', return_value={}),
            mock.patch('structure_feature.build', return_value=(plan, {})),
            mock.patch('structure_feature.run', side_effect=preview),
            mock.patch('house_build.load_spec', return_value=spec),
            mock.patch('house_build.build', return_value=plan),
            mock.patch('feature_spec.load_spec', return_value=spec),
            mock.patch('feature_build.build', return_value=plan),
            mock.patch('build_evidence.street_read_gaps', return_value=[]),
            mock.patch('landmark_gate.require_landmark_street_check'),
            mock.patch('landmark_gate.feature_cells_for_plan', return_value=list(CELLS)),
            mock.patch.object(feature_reapply.subprocess, 'run', side_effect=process),
        ):
            stack.enter_context(patcher)
        before = jw.reg.journal_path.read_bytes()
        out, err = io.StringIO(), io.StringIO()
        args = ['--world', 'unit-test', FEATURE] + (['--apply', '--locked'] if live else [])
        if authorized:
            args += ['--ground-first', 'owner approved ground after this rebuild']
        if confirmed:
            args += ['--confirm-deferred']
        args += list(extra_args)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = feature_reapply.main(args)
        return SimpleNamespace(code=code, jw=jw, calls=calls, scripts=scripts, before=before,
                               error=err.getvalue(), output=out.getvalue(), target=target,
                               commands=commands, spec=spec, policy=policy)

    def writes(self, result):
        return [c for c in result.calls if not c.startswith(('builder preview', 'preview '))]

    def assert_untouched(self, result):
        self.assertEqual(result.code, 1, result.output)
        self.assertEqual(result.jw.reg.journal_path.read_bytes(), result.before)
        self.assertEqual(self.writes(result), [])

    def test_every_builder_runs_one_ordered_sequence(self):
        for builder in ('structure_build', 'house_build', 'feature_build'):
            with self.subTest(builder=builder):
                result = self.run_rebuild(builder=builder, upper=True)
                self.assertEqual(result.code, 0, result.error)
                self.assertEqual(self.writes(result), [
                    'undo decor 0,0', 'undo trees 0,0', 'undo ground 0,0', 'undo ground 1,0',
                    'undo feature', 'builder apply',
                    'apply ground 0,0', 'apply ground 1,0', 'apply trees 0,0', 'apply decor 0,0'])
                for cell in CELLS:
                    self.assertIsNone(stale_ground(result.jw.reg, cell))
                self.assertEqual(result.jw.blocks.read(OLD), 'minecraft:grass_block')
                self.assertEqual(result.jw.blocks.read(NEW), 'minecraft:stone_bricks')

    def test_scheduled_undos_reach_the_dry_run_only(self):
        for builder in ('house_build', 'feature_build'):
            with self.subTest(builder=builder):
                result = self.run_rebuild(builder=builder)
                envs = {apply: env for script, apply, env in result.scripts if script == builder}
                grounds = sorted(e.plan for e in result.jw.reg.entries() if e.pass_ == 'ground' and not e.undone
                                 and e.kind == 'build')
                self.assertEqual(json.loads(envs[False][PREVIEW_UNDONE_ENV]), grounds)
                self.assertNotIn(PREVIEW_UNDONE_ENV, envs[True])
                self.assertNotIn(PREVIEW_UNDONE_ENV, os.environ)

    def test_preview_is_read_only_and_lists_the_full_sequence(self):
        result = self.run_rebuild(builder='house_build', live=False, upper=True)
        self.assertEqual(result.code, 0, result.error)
        self.assert_journal_unchanged(result)
        self.assertEqual(result.calls, ['builder preview'])
        steps = [line.split('. ', 1)[1] for line in result.output.splitlines()
                 if line.startswith('  ') and '. ' in line]
        self.assertEqual(steps, [
            'undo decor 0,0', 'undo trees 0,0', 'undo ground 0,0', 'undo ground 1,0', f'undo {FEATURE}',
            f'rebuild {FEATURE}', 'prepare 0,0', 'prepare 1,0',
            'apply ground 0,0', 'apply ground 1,0', 'apply trees 0,0', 'apply decor 0,0'])

    def assert_journal_unchanged(self, result):
        self.assertEqual(result.jw.reg.journal_path.read_bytes(), result.before)

    def test_unanswered_deferred_group_undoes_nothing(self):
        for gated_by_feature in (True, False):
            with self.subTest(gated_by_feature=gated_by_feature):
                # With the feature gate silenced, the question must still come from the layer gates.
                with contextlib.nullcontext() if gated_by_feature else mock.patch(
                        'readiness_evidence.require_feature_ready', return_value=[]):
                    result = self.run_rebuild(deferred=True, upper=True)
                self.assert_untouched(result)
                self.assertIn('OWNER_QUESTION', result.error)
                self.assertIn('--confirm-deferred', result.error)
                self.assertIn('No undo attempted', result.error)

    def test_confirmed_deferred_group_runs_the_sequence(self):
        result = self.run_rebuild(deferred=True, confirmed=True)
        self.assertEqual(result.code, 0, result.error)
        self.assertIn('apply ground 1,0', result.calls)

    def test_rebuild_refreshes_old_and_new_ground(self):
        result = self.run_rebuild()
        self.assertEqual(result.code, 0, result.error)
        self.assertLess(result.calls.index('undo ground 1,0'), result.calls.index('builder apply'))
        self.assertLess(result.calls.index('builder apply'), result.calls.index('apply ground 0,0'))

    def test_shrinking_structure_restores_surface_in_its_old_cell(self):
        result = self.run_rebuild(changed=False)
        self.assertEqual(result.code, 0, result.error)
        self.assertEqual(result.jw.blocks.read(OLD), 'minecraft:grass_block')
        self.assertIsNone(stale_ground(result.jw.reg, (0, 0)))

    def test_neighbour_canopy_in_the_way_redoes_only_those_trees(self):
        result = self.run_rebuild(builder='house_build', overhang=True)
        self.assertEqual(result.code, 0, result.error)
        self.assertIn('undo trees 0,1', result.calls)
        self.assertIn('apply trees 0,1', result.calls)
        self.assertNotIn('undo ground 0,1', result.calls)

    def test_validation_made_stale_by_the_rebuild_is_refreshed_before_relay(self):
        result = self.run_rebuild(builder='house_build', stale_validation=True)
        self.assertEqual(result.code, 0, result.error)
        dismissal = result.jw.reg.notes((0, 0), kinds=('clip_coverage-dismiss',))[-1]
        refreshed = result.jw.reg.notes((0, 0), kinds=('readiness',))[-1]
        self.assertGreater(refreshed['seq'], dismissal['seq'])

    def test_ground_first_question_leaves_every_build_intact(self):
        result = self.run_rebuild(pending=True)
        self.assert_untouched(result)
        self.assertIn('OWNER_QUESTION', result.error)
        self.assertIn('rebuild-ground-first', result.error)
        self.assertIn('--ground-first', result.error)

    def test_ground_first_command_keeps_the_owner_and_run_split_reason(self):
        result = self.run_rebuild(builder='feature_build', pending=True,
                                  extra_args=['--owner', 'claude', '--allow-run-split', 'one unit'])
        self.assert_untouched(result)
        self.assertIn("--owner claude --allow-run-split 'one unit'", result.error)

    def test_explicit_ground_first_reason_records_a_fresh_override_after_the_rebuild(self):
        result = self.run_rebuild(builder='house_build', pending=True, authorized=True)
        self.assertEqual(result.code, 0, result.error)
        override = result.jw.reg.ground_order_override((1, 0))
        self.assertEqual(override[0], frozenset({'annex'}))
        feature = result.jw.reg.entries(plan=FEATURE)[-1]
        ground = result.jw.reg.entries(cells=[(1, 0)])[-1]
        self.assertEqual(ground.pass_, 'ground')
        self.assertLess(feature.seq, override[2])
        self.assertLess(override[2], ground.seq)
        self.assertIn('owner approved ground after this rebuild', override[1])

    def test_previous_ground_first_override_does_not_authorize_this_rebuild(self):
        result = self.run_rebuild(pending=True, prior_override=True)
        self.assert_untouched(result)
        self.assertIn('fresh owner authorization', result.error)

    def test_blocked_preview_says_not_ready(self):
        result = self.run_rebuild(builder='house_build', blocked=True, live=False)
        self.assert_untouched(result)
        self.assertIn('NOT ready for --apply', result.error)

    def test_gates_stop_before_any_undo(self):
        for options, reason in (({'blocked': True}, 'owner hold'),
                                ({'dependent': True}, 'undo dependent features first'),
                                ({'upper': True, 'drift': True}, 'mask conflicts')):
            with self.subTest(reason=reason):
                result = self.run_rebuild(**options)
                self.assert_untouched(result)
                self.assertIn(reason, result.error)

    def test_unplanned_feature_stops_before_any_undo(self):
        for live in (True, False):
            with self.subTest(live=live):
                result = self.run_rebuild(builder='house_build', unplanned=True, live=live)
                self.assert_untouched(result)
                self.assertIn(f'feature plan {FEATURE} absent from cell plan', result.error)
                self.assertIn('layer sequence preflight', result.error)

    def test_dismissed_plan_stops_before_the_undo_that_would_drop_it(self):
        result = self.run_rebuild(builder='house_build', dismissed=True)
        self.assert_untouched(result)
        self.assertIn('is dismissed from the cell plan', result.error)
        # The printed command restores a house plan, not only a combined feature.
        clear = result.error.split('if it is wanted, ')[1].split(']')[0]
        argv = shlex.split(clear)
        self.assertEqual(argv[:2], ['python3', 'scripts/cell_registry.py'])
        home = result.jw.reg.feature_home(FEATURE, result.target)
        with mock.patch.object(cell_registry, 'activate_world_from_args', return_value=result.jw.root), \
                mock.patch.object(cell_registry, 'view_registry', return_value=result.jw.reg), \
                mock.patch('step_log.run_cli', side_effect=lambda _script, run, *_a, **_k: run()), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cell_registry.main(argv[2:]), 0)
        self.assertNotIn(FEATURE, result.jw.reg.plan_dismissed_ids(home))

    def test_pending_feature_refusal_names_the_commands_that_take_the_layers_off(self):
        result = self.run_rebuild(upper=True, pending=(0, 0), authorized=True)
        self.assert_untouched(result)
        self.assertIn('planned features must land before trees: annex', result.error)
        undo = ('python3 scripts/site_lock.py --world unit-test run reapply \'undo {0} 0,0\' -- '
                'python3 scripts/element_undo.py --world unit-test --cell 0,0 --pass {0} --apply')
        self.assertIn(undo.format('decor') + '; ' + undo.format('trees'), result.error)
        printed = self.restore('0,0', 'ground,trees,decor') + ' --allow-empty-trees'
        self.assertIn(printed, result.error)
        # Follow the printed commands, then ask redo_layer's own gate about the restore.
        jw = result.jw
        for layer in ('decor', 'trees'):
            jw.reg.change(Undo(((0, 0), layer)), jw.apply)
        jw.build('annex', 'feature', {(8, 15, 8): 'minecraft:stone'})
        layers = printed.split('--layers ')[1].split()[0].split(',')
        _checks, refusal = layer_redo.readiness_checks(jw.reg, result.policy, (0, 0), layers)
        self.assertIsNone(refusal)
        # A stale ground does not force a ground redo on a trees and decor one (ADR 011).
        _checks, refusal = layer_redo.readiness_checks(jw.reg, result.policy, (0, 0), ['trees', 'decor'])
        self.assertIsNone(refusal)

    def test_rebuild_leaving_no_room_for_trees_records_an_empty_pass_and_relays_decor(self):
        result = self.run_rebuild(upper=True, no_room=True)
        self.assertEqual(result.code, 0, result.error)
        self.assertEqual(self.writes(result)[-2:], ['apply trees 0,0', 'apply decor 0,0'])
        trees = result.jw.reg.entries(cells=[(0, 0)])[-2]
        self.assertEqual((trees.pass_, trees.status), ('trees', 'landed'))
        self.assertEqual(result.jw.reg.recorded(plan_name((0, 0), 'trees')), {})

    def test_plan_for_the_footprint_reads_the_recorded_join_pins(self):
        pin = {'neighbour': 'next_door', 'building': 'w1'}
        result = self.run_rebuild(builder='feature_build', pins=[pin])
        self.assertEqual(result.code, 0, result.error)
        self.assertEqual(result.spec['join_pins'], [pin])

    def test_apply_does_not_inherit_scheduled_undos_from_the_environment(self):
        result = self.run_rebuild(builder='house_build', leaked=True)
        self.assertEqual(result.code, 0, result.error)
        envs = [env for script, apply, env in result.scripts if script == 'house_build' and apply]
        self.assertEqual(len(envs), 1)
        self.assertNotIn(PREVIEW_UNDONE_ENV, envs[0])

    def test_home_cell_with_no_written_column_has_its_layers_redone_too(self):
        result = self.run_rebuild(builder='house_build', holder=(0, 1))
        self.assertEqual(result.code, 0, result.error)
        self.assertIn('undo ground 0,1', result.calls)
        self.assertIn('apply ground 0,1', result.calls)
        self.assertIsNone(stale_ground(result.jw.reg, (0, 1)))

    def test_another_plan_in_an_undone_pass_stops_before_any_undo(self):
        result = self.run_rebuild(upper=True, extra_plan=True)
        self.assert_untouched(result)
        self.assertIn('0,0 decor also holds plan trial_roughgrass', result.error)
        self.assertIn("site_lock.py --world unit-test run reapply 'undo trial_roughgrass' -- "
                      'python3 scripts/element_undo.py --world unit-test trial_roughgrass --apply', result.error)

    def test_reapply_after_a_clean_feature_undo_still_refreshes_ground(self):
        result = self.run_rebuild(already_undone=True)
        self.assertEqual(result.code, 0, result.error)
        self.assertNotIn('undo feature', result.calls)
        self.assertEqual(result.jw.blocks.read(OLD), 'minecraft:grass_block')
        self.assertIsNone(stale_ground(result.jw.reg, (0, 0)))

    def restore(self, cell, layers):
        return (f'redo_layer.py --world unit-test --cell {cell} --layers {layers} --apply')

    def test_layer_undo_failure_restores_what_was_undone_then_reruns(self):
        result = self.run_rebuild(upper=True, fail='trees-undo')
        self.assertEqual(result.code, 1)
        self.assertIn('Done: undo decor 0,0.', result.error)
        self.assertIn(self.restore('0,0', 'decor'), result.error)
        self.assertIn('if it is undone after recovery, also run: python3 scripts/' + self.restore('0,0', 'trees'),
                      result.error)
        self.assertIn('rerun reapply', result.error)
        self.assertNotIn('site_lock.py', result.error.split('Then finish')[1])
        self.assertNotIn('builder apply', result.calls)

    def test_rebuild_failure_lists_the_relay_then_every_layer_in_order(self):
        for fail in ('rebuild', 'rebuild-no-entry'):
            with self.subTest(fail=fail):
                result = self.run_rebuild(upper=True, fail=fail)
                self.assertEqual(result.code, 1)
                self.assertIn('no automatic rollback', result.error)
                finish = result.error.split('Then finish')[1]
                order = [finish.index(text) for text in (
                    're-lay ' + FEATURE, self.restore('0,0', 'ground'), self.restore('1,0', 'ground'),
                    self.restore('0,0', 'trees,decor'))]
                self.assertEqual(order, sorted(order))
                self.assertFalse(any(c.startswith('apply ') for c in result.calls))

    def test_relay_failure_names_only_the_layers_still_owed(self):
        for fail in ('trees-apply', 'trees-no-entry'):
            with self.subTest(fail=fail):
                result = self.run_rebuild(upper=True, fail=fail)
                self.assertEqual(result.code, 1)
                self.assertIn('apply ground 1,0', result.error.split('Not done:')[0])
                finish = result.error.split('Then finish')[1]
                self.assertIn(self.restore('0,0', 'trees,decor') + ' --allow-empty-trees', finish)
                self.assertNotIn('--layers ground', finish)
                self.assertNotIn('site_lock.py', finish)

    def test_locked_parent_forwards_ground_first_and_skip_changed(self):
        with mock.patch.object(feature_reapply, 'activate_world_from_args'), \
                mock.patch('site_lock.run', return_value=0) as run:
            self.assertEqual(feature_reapply.main([
                '--world', 'unit-test', FEATURE, '--apply', '--ground-first', 'owner reason',
                '--skip-changed']), 0)
        argv = run.call_args.args[2]
        self.assertEqual(argv[argv.index('--ground-first') + 1], 'owner reason')
        self.assertIn('--skip-changed', argv)

    def test_ground_first_reason_cannot_be_empty(self):
        with self.assertRaisesRegex(SystemExit, 'non-empty'):
            feature_reapply.main(['--world', 'unit-test', FEATURE, '--ground-first', ' '])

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


if __name__ == '__main__':
    unittest.main()
