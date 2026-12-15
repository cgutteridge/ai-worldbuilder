"""Reapply command preflights leave existing journal state untouched on failure."""
import io
import json
from types import SimpleNamespace
from contextlib import redirect_stderr, redirect_stdout
import unittest
from unittest import mock
from active_world import world_root
from journal_testkit import JournalWorld
import feature_reapply as reapply_feature


class TestReapply(unittest.TestCase):
    def test_combined_spec_street_reads_are_checked_before_undo(self):
        from build_evidence import street_read_gaps
        from cell_journal import Build, Note, Undo
        from cell_readiness import ReadinessPolicy
        from feature_spec import load_spec
        for reads_present in (False, True):
            with self.subTest(reads_present=reads_present), JournalWorld() as jw:
                path = jw.root / 'demo.json'
                spec = {'name': 'demo', 'ways': {'1': 'A', '2': 'B'},
                        'storeys': {'A': 1, 'B': 1},
                        'roofs': {label: {'kind': 'flat', 'material': 'smooth_stone'}
                                  for label in ('A', 'B')},
                        'groups': [{'nos': ['A', 'B'], 'front': 'N'}],
                        'evidence_reads': {'A': {'street_photos': ['frame-a']}}}
                if reads_present:
                    spec['evidence_reads']['B'] = {'street_photos': ['frame-b']}
                path.write_text(json.dumps(spec))
                cells = {(2, 60, 2): 'minecraft:stone', (3, 60, 2): 'minecraft:stone'}
                jw.seed((0, 0), ghost_ground=True)
                jw.reg.change(Note((0, 0), 'plan_feature', 'synthetic plan', 'demo'))
                jw.build('demo', 'feature', cells,
                         meta={'builder': {'kind': 'spec', 'path': str(path)}})
                evidence = mock.Mock(spec=['facts', 'candidates'])
                evidence.facts.return_value = {'revision': 'synthetic', 'clip_coverage': 1.,
                                              'aerial_coverage': 1., 'lidar_missing': []}
                evidence.candidates.return_value = []
                policy = ReadinessPolicy(jw.reg, evidence)
                policy.validate((0, 0))
                jw.reg.build_policy = policy.enforce
                before = jw.reg.journal_path.read_bytes()
                surveys = []

                def process(cmd, **kwargs):
                    if cmd[1].endswith('element_undo.py'):
                        jw.reg.change(Undo('demo'), jw.apply)
                        return
                    payload = SimpleNamespace(evidence_gaps=street_read_gaps(load_spec(path)))
                    build = Build('demo', 'feature', cells, payload=payload)
                    if '--apply' in cmd:
                        jw.reg.change(build, jw.apply)
                    else:
                        surveys.append(policy.survey_feature(build, {(0, 0)}))

                err = io.StringIO()
                with mock.patch.object(reapply_feature, 'activate_world_from_args'), \
                        mock.patch('site_lock.check'), \
                        mock.patch('site_lock.hold', return_value='held'), \
                        mock.patch('world_discovery.require_running_world'), \
                        mock.patch('cell_readiness.site_lock_status', return_value={}), \
                        mock.patch('readiness_evidence.policy_for', return_value=policy), \
                        mock.patch('element_undo.require_rebuild_ready'), \
                        mock.patch.object(reapply_feature.subprocess, 'run', side_effect=process) as run, \
                        redirect_stderr(err):
                    code = reapply_feature.main(['--world', 'unit-test', 'demo', '--apply', '--locked'])
                self.assertEqual(len(surveys), 1)
                self.assertTrue(all(cell['ready'] for cell in surveys[0]['cells']))
                self.assertEqual(surveys[0]['ready'], reads_present)
                self.assertEqual(code, 0 if reads_present else 1, err.getvalue())
                self.assertEqual(jw.blocks.read_many(cells), cells)
                if reads_present:
                    self.assertEqual(run.call_count, 3)
                    self.assertFalse(jw.reg.entries(plan='demo')[-1].undone)
                    self.assertEqual(jw.reg.entries(plan='demo')[-1].status, 'landed')
                else:
                    self.assertEqual(run.call_count, 1)
                    self.assertEqual(jw.reg.journal_path.read_bytes(), before)
                    self.assertIn('street-level run read missing for B', err.getvalue())
                    self.assertIn('typology_spec.py --world <world> --ways 1 2', err.getvalue())
                    self.assertIn('No undo attempted', err.getvalue())

    def test_deferred_groups_ask_before_undo_and_flag_authorizes_rebuild(self):
        from cell_journal import Note, Undo
        from cell_readiness import ReadinessPolicy
        from deferred_confirmation import CONFIRMED_PLAN_ENV
        for confirmed in (False, True):
            with self.subTest(confirmed=confirmed), JournalWorld() as jw:
                path = jw.root / 'build_demo.py'
                path.write_text("NAME = 'demo'\n")
                cells = {(2, 60, 2): 'minecraft:stone', (129, 60, 2): 'minecraft:stone'}
                for cell in ((0, 0), (1, 0)):
                    jw.seed(cell, ghost_ground=True)
                jw.reg.change(Note((0, 0), 'plan_feature', 'synthetic plan', 'demo'))
                jw.build('demo', 'feature', cells,
                         meta={'builder': {'kind': 'script', 'path': str(path)}})
                evidence = SimpleNamespace(
                    facts=lambda cell: {'revision': 'synthetic', 'clip_coverage': 1.,
                                        'aerial_coverage': 1., 'lidar_missing': []},
                    candidates=lambda reg, cell: [],
                    deferred=lambda cell: [{'kind': 'houses', 'refs': [f'w{cell[0]}'],
                                            'label': 'Synthetic houses', 'state': 'deferred'}])
                policy = ReadinessPolicy(jw.reg, evidence)
                for cell in ((0, 0), (1, 0)):
                    policy.validate(cell)
                before = jw.reg.journal_path.read_bytes()

                def process(cmd, **kwargs):
                    if '--apply' not in cmd:
                        return
                    if cmd[1].endswith('element_undo.py'):
                        jw.reg.change(Undo('demo'), jw.apply)
                    else:
                        self.assertEqual(kwargs['env'][CONFIRMED_PLAN_ENV], 'demo')
                        jw.build('demo', 'feature', cells)

                err = io.StringIO()
                with mock.patch.object(reapply_feature, 'activate_world_from_args'), \
                        mock.patch.dict(reapply_feature.os.environ, {'UNATTENDED': ''}), \
                        mock.patch('site_lock.check'), \
                        mock.patch('site_lock.hold', return_value='held'), \
                        mock.patch('world_discovery.require_running_world'), \
                        mock.patch('readiness_evidence.policy_for', return_value=policy), \
                        mock.patch('element_undo.require_rebuild_ready'), \
                        mock.patch('builtins.input', side_effect=AssertionError('stdin read')), \
                        mock.patch.object(reapply_feature.subprocess, 'run', side_effect=process) as run, \
                        redirect_stderr(err):
                    code = reapply_feature.main(['--world', 'unit-test', 'demo', '--apply', '--locked']
                                                + (['--confirm-deferred'] if confirmed else []))
                self.assertEqual(code, 0 if confirmed else 1, err.getvalue())
                self.assertEqual(run.call_count, 3 if confirmed else 1)
                self.assertEqual(jw.blocks.read_many(cells), cells)
                if not confirmed:
                    self.assertEqual(jw.reg.journal_path.read_bytes(), before)
                    self.assertIn('No undo attempted', err.getvalue())
                    question = json.JSONDecoder().raw_decode(err.getvalue().split('OWNER_QUESTION ', 1)[1])[0]
                    self.assertEqual(question['name'], 'apply-deferred-groups')
                    self.assertEqual({g['cell'] for g in question['deferred']}, {'0,0', '1,0'})
                    self.assertIn('Undo feature demo', question['undo_first'])
                    self.assertIn('scripts/reapply_feature.py --world unit-test demo --apply', question['proceed'])
                    self.assertIn('--confirm-deferred', question['proceed'])

    def test_reapply_after_undo_rebuilds_with_last_recorded_builder(self):
        from cell_journal import Note, Undo
        from cell_readiness import ReadinessPolicy
        from deferred_confirmation import CONFIRMED_PLAN_ENV
        for confirmed in (False, True):
            with self.subTest(confirmed=confirmed), JournalWorld() as jw:
                path = jw.root / 'build_demo.py'
                path.write_text("NAME = 'demo'\n")
                cells = {(2, 60, 2): 'minecraft:stone', (129, 60, 2): 'minecraft:stone'}
                for cell in ((0, 0), (1, 0)):
                    jw.seed(cell, ghost_ground=True)
                jw.reg.change(Note((0, 0), 'plan_feature', 'synthetic plan', 'demo'))
                jw.build('demo', 'feature', cells,
                         meta={'builder': {'kind': 'script', 'path': str(path)}})
                jw.reg.change(Undo('demo'), jw.apply)
                evidence = mock.Mock(spec=['facts', 'candidates'])
                evidence.facts.return_value = {'revision': 'synthetic', 'clip_coverage': 1.,
                                              'aerial_coverage': 1., 'lidar_missing': []}
                evidence.candidates.return_value = []
                policy = ReadinessPolicy(jw.reg, evidence)
                for cell in ((0, 0), (1, 0)):
                    policy.validate(cell)

                def process(cmd, **kwargs):
                    self.assertEqual(cmd[1], str(path.resolve()))
                    if '--apply' in cmd:
                        env = kwargs['env']
                        self.assertEqual(env.get(CONFIRMED_PLAN_ENV), 'demo' if confirmed else None)
                        jw.build('demo', 'feature', cells)

                out, err = io.StringIO(), io.StringIO()
                with mock.patch.object(reapply_feature, 'activate_world_from_args'), \
                        mock.patch.dict(reapply_feature.os.environ, {CONFIRMED_PLAN_ENV: 'other'}), \
                        mock.patch('site_lock.check'), \
                        mock.patch('site_lock.hold', return_value='held'), \
                        mock.patch('world_discovery.require_running_world'), \
                        mock.patch('readiness_evidence.policy_for', return_value=policy), \
                        mock.patch.object(reapply_feature.subprocess, 'run', side_effect=process) as run, \
                        redirect_stdout(out), redirect_stderr(err):
                    code = reapply_feature.main(['--world', 'unit-test', 'demo', '--apply', '--locked']
                                                + (['--confirm-deferred'] if confirmed else []))
                self.assertEqual(code, 0, err.getvalue())
                self.assertEqual(run.call_count, 2)  # dry run and rebuild; no second undo
                self.assertIn('after its landed undo', out.getvalue())
                self.assertEqual(jw.reg.entries(plan='demo')[-1].status, 'landed')
                self.assertFalse(jw.reg.entries(plan='demo')[-1].undone)

    def test_undo_never_recovers_an_older_or_unrecorded_builder(self):
        from cell_journal import Build, Undo
        for latest in ('unrecorded', 'begun', 'mismatched', 'undo-begun', 'undo-mismatched'):
            with self.subTest(latest=latest), JournalWorld() as jw:
                path = jw.root / 'build_demo.py'
                path.write_text("NAME = 'demo'\n")
                cells = {(2, 60, 2): 'minecraft:stone'}
                jw.build('demo', 'feature', cells,
                         meta={'builder': {'kind': 'script', 'path': str(path)}})
                if latest.startswith('undo-'):
                    ticket = jw.reg.begin(Undo('demo', strict=False))
                    if latest == 'undo-mismatched':
                        ticket.finish(jw.blocks.read_many(cells))
                    self.assertIsNone(reapply_feature.undone_feature_build('demo', jw.reg))
                    continue
                jw.reg.change(Undo('demo'), jw.apply)
                if latest == 'unrecorded':
                    jw.build('demo', 'feature', cells)
                    jw.reg.change(Undo('demo'), jw.apply)
                else:
                    ticket = jw.reg.begin(Build('demo', 'feature', cells))
                    if latest == 'mismatched':
                        ticket.finish(jw.blocks.read_many(cells))
                with self.assertRaisesRegex(SystemExit, 'no replayable recorded builder'):
                    reapply_feature.prepare('demo', registry=jw.reg)

    def test_reapply_readiness_names_all_recorded_cells_at_once(self):
        from cell_journal import Note, Undo
        from cell_readiness import ReadinessPolicy
        from readiness_evidence import require_feature_ready
        with JournalWorld() as jw:
            jw.reg.change(Note((0, 0), 'plan_feature', 'synthetic plan', 'demo'))
            jw.build('demo', 'feature', {(2, 60, 2): 'minecraft:stone',
                                        (129, 60, 2): 'minecraft:stone',
                                        (257, 60, 2): 'minecraft:stone'})
            jw.reg.change(Undo('demo'), jw.apply)
            evidence = mock.Mock(spec=['facts', 'candidates'])
            evidence.facts.return_value = {'revision': 'synthetic', 'clip_coverage': 1.,
                                          'aerial_coverage': 1., 'lidar_missing': []}
            evidence.candidates.return_value = []
            policy = ReadinessPolicy(jw.reg, evidence)
            with mock.patch('site_lock.check'), \
                    mock.patch('readiness_evidence.policy_for', return_value=policy):
                with self.assertRaises(SystemExit) as raised:
                    require_feature_ready('demo')
            message = str(raised.exception)
            self.assertIn('required cells: 0,0, 1,0, 2,0', message)
            for cell in ('0,0', '1,0', '2,0'):
                self.assertIn(f'needs-prep {cell}', message)
                self.assertIn(f'prepare --cell {cell} --apply', message)

    def _stale_world(self, jw):
        """A built feature whose cell validation went stale after it was validated (#586)."""
        from cell_readiness import ReadinessPolicy
        path = jw.root / 'demo.json'
        path.write_text(json.dumps({
            'name': 'demo', 'ways': {'1': 'A'}, 'storeys': {'A': 1},
            'roofs': {'A': {'kind': 'flat', 'material': 'smooth_stone'}},
            'groups': [{'nos': ['A'], 'front': 'N'}]}))
        jw.seed((0, 0), ghost_ground=True)
        cells = {(2, 60, 2): 'minecraft:stone'}
        jw.build('demo', 'feature', cells, meta={'builder': {'kind': 'spec', 'path': str(path)}})
        evidence = mock.Mock(spec=['facts', 'candidates'])
        facts = {'revision': 'before', 'clip_coverage': 1., 'aerial_coverage': 1., 'lidar_missing': []}
        evidence.facts.side_effect = lambda cell: dict(facts)
        evidence.candidates.return_value = []
        policy = ReadinessPolicy(jw.reg, evidence)
        policy.validate((0, 0))
        return policy, facts, cells

    def _preview(self, jw, policy, extra=()):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(reapply_feature, 'activate_world_from_args'), \
                mock.patch('site_lock.check') as check, \
                mock.patch('site_lock.hold') as hold, \
                mock.patch('site_lock.run') as run, \
                mock.patch('world_discovery.require_running_world'), \
                mock.patch('readiness_evidence.policy_for', return_value=policy), \
                mock.patch.object(reapply_feature.subprocess, 'run') as process, \
                redirect_stdout(out), redirect_stderr(err):
            code = reapply_feature.main(['--world', 'unit-test', 'demo', *extra])
        return code, out.getvalue(), err.getvalue(), process, (check, hold, run)

    def test_preview_runs_the_registry_gate_read_only_and_reads_not_ready(self):
        # Everything else is clean (valid spec, builder dry run passes) but the cell's validation is stale.
        with JournalWorld() as jw:
            policy, facts, cells = self._stale_world(jw)
            facts['revision'] = 'changed'
            before = jw.reg.journal_path.read_bytes()
            code, out, err, process, locks = self._preview(jw, policy)
            self.assertEqual(code, 1)
            self.assertEqual(process.call_count, 1)               # builder dry run only
            self.assertNotIn('--apply', process.call_args.args[0])
            self.assertIn('NOT ready for --apply', err)
            self.assertIn('0,0', err)
            self.assertIn('validation stale', err)
            self.assertIn('prepare --cell 0,0', err)               # the proceed command
            self.assertNotIn('ready for --apply)', out)
            for lock in locks:
                lock.assert_not_called()                           # no lock check, hold or take
            self.assertEqual(jw.reg.journal_path.read_bytes(), before)
            self.assertEqual(jw.blocks.read_many(cells), cells)

    def test_preview_with_a_clean_registry_reads_ready_and_exits_zero(self):
        with JournalWorld() as jw:
            policy, _facts, cells = self._stale_world(jw)
            before = jw.reg.journal_path.read_bytes()
            code, out, err, process, locks = self._preview(jw, policy)
            self.assertEqual(code, 0, err)
            self.assertIn('registry readiness gates pass (ready for --apply)', out)
            self.assertNotIn('NOT ready', err)
            for lock in locks:
                lock.assert_not_called()
            self.assertEqual(jw.reg.journal_path.read_bytes(), before)

    def test_preview_agrees_with_apply_on_the_stale_validation(self):
        with JournalWorld() as jw:
            policy, facts, _cells = self._stale_world(jw)
            facts['revision'] = 'changed'
            preview_code, *_ = self._preview(jw, policy)
            apply_err = io.StringIO()
            with mock.patch.object(reapply_feature, 'activate_world_from_args'), \
                    mock.patch('site_lock.check'), \
                    mock.patch('world_discovery.require_running_world'), \
                    mock.patch('readiness_evidence.policy_for', return_value=policy), \
                    mock.patch.object(reapply_feature.subprocess, 'run'), \
                    redirect_stderr(apply_err):
                apply_code = reapply_feature.main(['--world', 'unit-test', 'demo', '--apply', '--locked'])
            self.assertEqual((preview_code, apply_code), (1, 1))
            self.assertIn('validation stale', apply_err.getvalue())

    def test_preview_lists_deferred_groups_with_the_confirmation_command(self):
        with JournalWorld() as jw:
            policy, _facts, _cells = self._stale_world(jw)
            with mock.patch('readiness_evidence.require_feature_ready', return_value=[{'kind': 'houses'}]):
                code, out, err, _process, _locks = self._preview(jw, policy)
            self.assertEqual(code, 0, err)
            self.assertIn('1 deferred group(s)', out)
            self.assertIn('--confirm-deferred', out)

    def test_invalid_recorded_spec_stops_before_undo(self):
        root = world_root()
        path = root / 'site/builds/invalid.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({'name': 'feature'}))
        with JournalWorld() as jw:
            jw.build('feature', 'feature', {(1, 60, 1): 'minecraft:stone'},
                     meta={'builder': {'kind': 'spec', 'path': 'site/builds/invalid.json'}})
            with self.assertRaisesRegex(SystemExit, 'storeys|ways'):
                reapply_feature.prepare('feature', registry=jw.reg)
            self.assertFalse(jw.reg.entries(plan='feature')[0].undone)

    def test_missing_or_inferred_builder_does_not_authorize_undo(self):
        with JournalWorld() as jw:
            jw.build('legacy', 'feature', {(2, 60, 2): 'minecraft:stone'})
            with self.assertRaisesRegex(SystemExit, 'no replayable recorded'):
                reapply_feature.prepare('legacy', registry=jw.reg)
            self.assertFalse(jw.reg.entries(plan='legacy')[0].undone)

    def test_valid_recorded_script_uses_argv_not_journal_command_text(self):
        path = world_root() / 'scripts/build_demo.py'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("NAME = 'demo'\n")
        with JournalWorld() as jw:
            jw.build('demo', 'feature', {(2, 60, 2): 'minecraft:stone'},
                     meta={'builder': {'kind': 'script', 'path': str(path)}})
            cmd = reapply_feature.prepare('demo', registry=jw.reg)
            self.assertEqual(cmd, [reapply_feature.sys.executable, str(path.resolve())])
            self.assertFalse(jw.reg.entries(plan='demo')[0].undone)

    def test_changed_or_unknown_script_identity_stops_before_undo(self):
        for source in ("NAME = 'other'\n", "NAME = unknown\n", "pass\n",
                       "NAME = 'demo'\nNAME = 'other'\n", "NAME = (\n"):
            with self.subTest(source=source), JournalWorld() as jw:
                path = jw.root / 'build_demo.py'
                path.write_text(source)
                cells = {(2, 60, 2): 'minecraft:stone'}
                jw.build('demo', 'feature', cells,
                         meta={'builder': {'kind': 'script', 'path': str(path)}})
                before = jw.reg.journal_path.read_bytes()
                err = io.StringIO()
                with mock.patch.object(reapply_feature, 'activate_world_from_args'), \
                        mock.patch('site_lock.check'), \
                        mock.patch('world_discovery.require_running_world'), \
                        mock.patch.object(reapply_feature.subprocess, 'run') as process, \
                        redirect_stderr(err):
                    code = reapply_feature.main(['--world', 'unit-test', 'demo', '--apply', '--locked'])
                self.assertEqual(code, 1)
                process.assert_not_called()
                self.assertEqual(jw.reg.journal_path.read_bytes(), before)
                self.assertEqual(jw.blocks.read_many(cells), cells)
                self.assertIn('No undo attempted', err.getvalue())

    def test_stale_preparation_for_either_builder_stops_before_undo(self):
        from cell_readiness import ReadinessPolicy
        for kind in ('spec', 'script'):
            with self.subTest(kind=kind), JournalWorld() as jw:
                path = jw.root / ('demo.json' if kind == 'spec' else 'build_demo.py')
                path.write_text(json.dumps({
                    'name': 'demo', 'ways': {'1': 'A'}, 'storeys': {'A': 1},
                    'roofs': {'A': {'kind': 'flat', 'material': 'smooth_stone'}},
                    'groups': [{'nos': ['A'], 'front': 'N'}]})
                    if kind == 'spec' else "NAME = 'demo'\n")
                jw.seed((0, 0), ghost_ground=True)
                cells = {(2, 60, 2): 'minecraft:stone'}
                jw.build('demo', 'feature', cells,
                         meta={'builder': {'kind': kind, 'path': str(path)}})
                evidence = mock.Mock(spec=['facts', 'candidates'])
                facts = {'revision': 'before', 'clip_coverage': 1.,
                         'aerial_coverage': 1., 'lidar_missing': []}
                evidence.facts.side_effect = lambda cell: dict(facts)
                evidence.candidates.return_value = []
                policy = ReadinessPolicy(jw.reg, evidence)
                policy.validate((0, 0))
                facts['revision'] = 'changed'
                before = jw.reg.journal_path.read_bytes()
                err = io.StringIO()
                with mock.patch.object(reapply_feature, 'activate_world_from_args'), \
                        mock.patch('site_lock.check'), \
                        mock.patch('world_discovery.require_running_world'), \
                        mock.patch('readiness_evidence.policy_for', return_value=policy), \
                        mock.patch.object(reapply_feature.subprocess, 'run') as process, \
                        redirect_stderr(err):
                    code = reapply_feature.main(['--world', 'unit-test', 'demo', '--apply', '--locked'])
                self.assertEqual(code, 1)
                self.assertEqual(process.call_count, 1)  # Builder dry run only.
                self.assertNotIn('--apply', process.call_args.args[0])
                self.assertEqual(jw.reg.journal_path.read_bytes(), before)
                self.assertEqual(jw.blocks.read_many(cells), cells)
                self.assertIn('validation stale', err.getvalue())
                self.assertIn('No undo attempted', err.getvalue())


class TestRecordedBuilder(unittest.TestCase):
    def spec(self, root, builder_name):
        spec = {'name': 'demo', 'ways': {'1': 'A'},
                'roofs': {'A': 'smooth_stone'},
                'groups': [{'nos': ['A'], 'front': 'N'}],
                'notes': 'Earlier builder: feature_build' if builder_name == 'house_build'
                         else 'Earlier builder: house_build'}
        if builder_name == 'feature_build':
            spec['storeys'] = {'A': 1}
            spec['roofs'] = {'A': {'kind': 'flat', 'material': 'smooth_stone'}}
        path = (root / f'{builder_name}.json').resolve()
        path.write_text(json.dumps(spec))
        return path

    def meta(self, path, builder_name):
        from builder_provenance import provenance
        with mock.patch('builder_provenance.tool_sha', return_value='1' * 40):
            return provenance(builder_name, path)

    def test_dry_run_uses_recorded_builder_for_each_spec_schema(self):
        for builder_name in ('house_build', 'feature_build'):
            with self.subTest(builder=builder_name), JournalWorld() as jw, \
                    mock.patch('active_world.world_root', side_effect=lambda: jw.root):
                path = self.spec(jw.root, builder_name)
                meta = self.meta(path, builder_name)
                self.assertEqual(meta['spec_path'], path.name)
                if builder_name == 'feature_build':
                    meta['builder'] = {'kind': 'spec', 'path': str(path)}
                cells = {(1, 60, 1): 'minecraft:stone'}
                jw.build('demo', 'feature', cells, meta=meta)
                before = jw.reg.journal_path.read_bytes()
                with mock.patch.object(reapply_feature, 'activate_world_from_args'), \
                        mock.patch.object(reapply_feature, 'preview_gate', return_value=0), \
                        mock.patch.object(reapply_feature.subprocess, 'run') as process:
                    code = reapply_feature.main(['--world', 'unit-test', 'demo'])
                self.assertEqual(code, 0)
                process.assert_called_once_with(
                    [reapply_feature.sys.executable,
                     str(reapply_feature.TOOL_ROOT / 'scripts' / f'{builder_name}.py'),
                     str(path), '--world', 'unit-test'],
                    cwd=reapply_feature.TOOL_ROOT, check=True)
                self.assertEqual(jw.reg.journal_path.read_bytes(), before)
                self.assertEqual(jw.blocks.read_many(cells), cells)

    def test_unrecorded_plan_refuses_despite_a_plausible_spec(self):
        with JournalWorld() as jw:
            path = self.spec(jw.root, 'house_build')
            jw.build('demo', 'feature', {(1, 60, 1): 'minecraft:stone'},
                     meta={'spec_path': str(path)})
            before = jw.reg.journal_path.read_bytes()
            err = io.StringIO()
            with mock.patch.object(reapply_feature, 'activate_world_from_args'), \
                    mock.patch.object(reapply_feature.subprocess, 'run') as process, \
                    redirect_stderr(err):
                code = reapply_feature.main(['--world', 'unit-test', 'demo'])
            self.assertEqual(code, 1)
            process.assert_not_called()
            self.assertEqual(jw.reg.journal_path.read_bytes(), before)
            self.assertIn('unrecorded', err.getvalue())
            self.assertIn('builder_audit.py --world', err.getvalue())
            self.assertIn('No undo attempted', err.getvalue())

    def test_unavailable_recorded_builder_refuses_without_fallback(self):
        for missing in ('name', 'launcher'):
            with self.subTest(missing=missing), JournalWorld() as jw:
                path = self.spec(jw.root, 'feature_build')
                builder_name = 'retired_builder' if missing == 'name' else 'feature_build'
                meta = self.meta(path, builder_name)
                meta['builder'] = {'kind': 'spec', 'path': str(path)}
                jw.build('demo', 'feature', {(1, 60, 1): 'minecraft:stone'}, meta=meta)
                before = jw.reg.journal_path.read_bytes()
                err = io.StringIO()
                tool_root = reapply_feature.TOOL_ROOT if missing == 'name' else jw.root / 'missing-tool'
                with mock.patch.object(reapply_feature, 'TOOL_ROOT', tool_root), \
                        mock.patch.object(reapply_feature, 'activate_world_from_args'), \
                        mock.patch.object(reapply_feature.subprocess, 'run') as process, \
                        redirect_stderr(err):
                    code = reapply_feature.main(['--world', 'unit-test', 'demo'])
                self.assertEqual(code, 1)
                process.assert_not_called()
                self.assertEqual(jw.reg.journal_path.read_bytes(), before)
                self.assertIn('recorded builder', err.getvalue())
                self.assertIn(builder_name, err.getvalue())
                self.assertIn('No undo attempted', err.getvalue())

    def test_latest_landed_builder_wins(self):
        with JournalWorld() as jw:
            for builder_name in ('house_build', 'feature_build'):
                path = self.spec(jw.root, builder_name)
                jw.build('demo', 'feature', {(1, 60, 1): 'minecraft:stone'},
                         meta=self.meta(path, builder_name))
            cmd = reapply_feature.prepare('demo', registry=jw.reg)
            self.assertEqual(cmd, [reapply_feature.sys.executable,
                                   str(reapply_feature.TOOL_ROOT / 'scripts/feature_build.py'),
                                   str(path)])

    def test_latest_unrecorded_plan_does_not_reuse_an_older_builder(self):
        with JournalWorld() as jw:
            path = self.spec(jw.root, 'house_build')
            cells = {(1, 60, 1): 'minecraft:stone'}
            jw.build('demo', 'feature', cells, meta=self.meta(path, 'house_build'))
            jw.build('demo', 'feature', cells)
            with self.assertRaisesRegex(SystemExit, 'no replayable recorded builder'):
                reapply_feature.prepare('demo', registry=jw.reg)

    def test_recorded_house_builder_validates_spec_before_execution(self):
        for invalid in ('json', 'identity', 'schema'):
            with self.subTest(invalid=invalid), JournalWorld() as jw:
                path = self.spec(jw.root, 'house_build')
                jw.build('demo', 'feature', {(1, 60, 1): 'minecraft:stone'},
                         meta=self.meta(path, 'house_build'))
                if invalid == 'json':
                    path.write_text('{bad json')
                else:
                    spec = json.loads(path.read_text())
                    spec.update({'name': 'other'} if invalid == 'identity' else {'storeys': {'A': 1}})
                    path.write_text(json.dumps(spec))
                before = jw.reg.journal_path.read_bytes()
                err = io.StringIO()
                with mock.patch.object(reapply_feature, 'activate_world_from_args'), \
                        mock.patch.object(reapply_feature.subprocess, 'run') as process, \
                        redirect_stderr(err):
                    code = reapply_feature.main(['--world', 'unit-test', 'demo'])
                self.assertEqual(code, 1)
                process.assert_not_called()
                self.assertEqual(jw.reg.journal_path.read_bytes(), before)
                self.assertIn('No undo attempted', err.getvalue())


class TestReapplyOutcome(unittest.TestCase):
    """Command exit/output reflects the actual new journal outcome, not exit 0."""

    def test_builder_exit_zero_requires_a_new_landed_feature(self):
        from cell_journal import Build, Undo
        for kind in ('script', 'spec'):
            for outcome in ('mismatched', 'begun', 'no-new', 'landed'):
                with self.subTest(kind=kind, outcome=outcome), JournalWorld() as jw:
                    path = world_root() / ('scripts/build_outcome.py' if kind == 'script'
                                           else 'site/builds/outcome.json')
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text("NAME = 'outcome'\n" if kind == 'script' else json.dumps({
                        'name': 'outcome', 'ways': {'1': 'A'}, 'storeys': {'A': 1},
                        'roofs': {'A': {'kind': 'flat', 'material': 'smooth_stone'}}, 'groups': [{'nos': ['A'], 'front': 'N'}]}))
                    cells = {(1, 60, 1): 'minecraft:stone'}
                    jw.build('outcome', 'feature', cells,
                             meta={'builder': {'kind': kind, 'path': str(path)}})

                    def process(cmd, **kwargs):
                        if '--apply' not in cmd:
                            return
                        if cmd[1].endswith('element_undo.py'):
                            jw.reg.change(Undo('outcome'), jw.apply)
                        elif outcome != 'no-new':
                            ticket = jw.reg.begin(Build('outcome', 'feature', cells))
                            if outcome == 'landed':
                                jw.apply(ticket.writes)
                                ticket.finish(jw.blocks.read_many(cells))
                            elif outcome == 'mismatched':
                                ticket.finish(jw.blocks.read_many(cells))

                    err = io.StringIO()
                    with mock.patch.object(reapply_feature, 'activate_world_from_args'), \
                            mock.patch('site_lock.check'), \
                            mock.patch('world_discovery.require_running_world'), \
                            mock.patch('readiness_evidence.require_feature_ready', return_value=[]), \
                            mock.patch('element_undo.require_rebuild_ready'), \
                            mock.patch('site_lock.hold', return_value='held'), \
                            mock.patch.object(reapply_feature.subprocess, 'run', side_effect=process), \
                            redirect_stderr(err):
                        code = reapply_feature.main(['--world', 'unit-test', 'outcome', '--apply', '--locked'])
                    self.assertEqual(code, 0 if outcome == 'landed' else 1)
                    if outcome != 'landed':
                        self.assertIn('Undo completed', err.getvalue())


class TestRefusalAdvice(unittest.TestCase):
    def test_refusal_reasons_leave_feature_intact_and_give_specific_advice(self):
        from pathlib import Path
        for reason in ('unknown', 'missing', 'invalid', 'wrong-name', 'dry-failure'):
            with self.subTest(reason=reason), JournalWorld() as jw:
                path = world_root() / 'site/builds/refused.json'
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps({
                    'name': 'other' if reason == 'wrong-name' else 'refused',
                    'ways': {'1': 'A'}, 'storeys': {'A': 1},
                    'roofs': {'A': {'kind': 'flat', 'material': 'smooth_stone'}},
                    'groups': [{'nos': ['A'], 'front': 'N'}]}))
                if reason == 'missing':
                    path.unlink()
                elif reason == 'invalid':
                    path.write_text('{bad json')
                meta = {} if reason == 'unknown' else {'builder': {'kind': 'spec', 'path': str(path)}}
                jw.build('refused', 'feature', {(1, 60, 1): 'minecraft:stone'}, meta=meta)
                err = io.StringIO()
                with mock.patch.object(reapply_feature, 'activate_world_from_args'), \
                        mock.patch('site_lock.check'), \
                        mock.patch('world_discovery.require_running_world'), \
                        mock.patch.object(reapply_feature.subprocess, 'run',
                                          side_effect=reapply_feature.subprocess.CalledProcessError(1, ['builder'])) as process, \
                        redirect_stderr(err):
                    code = reapply_feature.main(['--world', 'unit-test', 'refused', '--apply', '--locked'])
                self.assertEqual(code, 1)
                self.assertFalse(jw.reg.entries(plan='refused')[0].undone)
                self.assertEqual(process.call_count, 1 if reason == 'dry-failure' else 0)
                message = err.getvalue()
                self.assertIn('No undo attempted', message)
                self.assertNotIn('site_recover', message)
                self.assertNotIn('reconcile', message)
                self.assertNotIn('undo completed=False', message)
                if reason == 'unknown':
                    self.assertIn('redo (redesign', message)
                elif reason != 'dry-failure':
                    self.assertIn(str(path) if reason != 'wrong-name' else "'other'", message)

    def test_parent_holds_one_lock_for_explicit_world_worker(self):
        with mock.patch.object(reapply_feature, 'activate_world_from_args'), \
                mock.patch('site_lock.run', return_value=17) as run, \
                mock.patch.object(reapply_feature.subprocess, 'run') as process:
            code = reapply_feature.main(['--world', 'unit-test', 'demo', '--apply', '--owner', 'owner'])
        self.assertEqual(code, 17)
        owner, task, cmd = run.call_args.args
        # A unique lock name: another session using the plain name must not release or replace it.
        self.assertEqual(owner, f'owner-{reapply_feature.os.getpid()}')
        self.assertIn('--locked', cmd)
        self.assertEqual(cmd[cmd.index('--world') + 1], 'unit-test')
        self.assertEqual(cmd[cmd.index('--owner') + 1], owner)
        process.assert_not_called()

    def test_parent_passes_only_explicit_deferred_confirmation_to_locked_worker(self):
        for confirmed in (False, True):
            with self.subTest(confirmed=confirmed), \
                    mock.patch.object(reapply_feature, 'activate_world_from_args'), \
                    mock.patch('site_lock.run', return_value=0) as run:
                reapply_feature.main(['--world', 'unit-test', 'demo', '--apply']
                                     + (['--confirm-deferred'] if confirmed else []))
            self.assertEqual('--confirm-deferred' in run.call_args.args[2], confirmed)

    def test_undo_failure_stops_rebuild_and_reports_uncertain_undo(self):
        err = io.StringIO()
        with mock.patch.object(reapply_feature, 'activate_world_from_args'), \
                mock.patch.object(reapply_feature, 'prepare', return_value=['python3', 'builder.py']), \
                mock.patch('site_lock.check'), \
                mock.patch('world_discovery.require_running_world'), \
                mock.patch('readiness_evidence.require_feature_ready', return_value=[]), \
                mock.patch('element_undo.require_rebuild_ready'), \
                mock.patch('site_lock.hold', return_value='held'), \
                mock.patch.object(reapply_feature.subprocess, 'run', side_effect=[
                    None, reapply_feature.subprocess.CalledProcessError(1, ['undo'])]) as process, \
                redirect_stderr(err):
            code = reapply_feature.main(['--world', 'unit-test', 'demo', '--apply', '--locked'])
        self.assertEqual(code, 1)
        self.assertEqual(process.call_count, 2)
        self.assertIn('Undo did not complete cleanly', err.getvalue())
        self.assertIn('No rebuild attempted', err.getvalue())


class TestLockLapseBetweenUndoAndRebuild(unittest.TestCase):
    """#458: another session using the same owner name released the lock between the two steps."""

    OWNER = 'claude-1'

    def _run(self, after_undo, rebuild_checks_lock=True):
        """Drive the locked worker with a real lock file; ``after_undo`` runs once the undo lands."""
        import tempfile
        from pathlib import Path
        import site_lock
        from cell_journal import Build, Undo
        with JournalWorld() as jw, tempfile.TemporaryDirectory() as tmp:
            lock = Path(tmp) / 'LOCK.json'
            path = world_root() / 'site/builds/lapse.json'
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({
                'name': 'lapse', 'ways': {'1': 'A'}, 'storeys': {'A': 1},
                'roofs': {'A': {'kind': 'flat', 'material': 'smooth_stone'}}, 'groups': [{'nos': ['A'], 'front': 'N'}]}))
            cells = {(1, 60, 1): 'minecraft:stone'}
            jw.build('lapse', 'feature', cells, meta={'builder': {'kind': 'spec', 'path': str(path)}})
            calls = []

            def process(cmd, **kwargs):
                if '--apply' not in cmd:
                    return
                if cmd[1].endswith('element_undo.py'):
                    calls.append('undo')
                    jw.reg.change(Undo('lapse'), jw.apply)
                    after_undo(site_lock)
                else:
                    calls.append('rebuild')
                    if rebuild_checks_lock:
                        site_lock.check()   # what every real builder does before it writes
                    ticket = jw.reg.begin(Build('lapse', 'feature', cells))
                    jw.apply(ticket.writes)
                    ticket.finish(jw.blocks.read_many(cells))

            err = io.StringIO()
            with mock.patch.object(site_lock, 'LOCK', lock), \
                    mock.patch.dict(reapply_feature.os.environ, {'SITE_OWNER': self.OWNER}), \
                    mock.patch.object(reapply_feature, 'activate_world_from_args'), \
                    mock.patch('world_discovery.require_running_world'), \
                    mock.patch('readiness_evidence.require_feature_ready', return_value=[]), \
                    mock.patch('element_undo.require_rebuild_ready'), \
                    mock.patch.object(reapply_feature.subprocess, 'run', side_effect=process), \
                    redirect_stderr(err):
                site_lock.claim(self.OWNER, 'reapply lapse')
                code = reapply_feature.main(['--world', 'unit-test', 'lapse', '--apply', '--locked',
                                             '--owner', self.OWNER])
                final = site_lock.read()
            return code, calls, err.getvalue(), final

    def test_lapse_is_reproduced_without_the_fix(self):
        """The old wrapper's sequence: same-name release between the steps, then the builder's check."""
        import tempfile
        from pathlib import Path
        import site_lock
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(site_lock, 'LOCK', Path(tmp) / 'LOCK.json'):
            site_lock.claim('claude', 'reapply w149814013')
            site_lock.claim('claude', 'another session')     # same name: accepted, replaces the lock
            site_lock.release('claude')                       # that session finishes
            with self.assertRaisesRegex(SystemExit, 'World lock not held by claude: None'):
                site_lock.check('claude')

    def test_lock_released_after_undo_is_taken_again_and_rebuild_lands(self):
        code, calls, err, _lock = self._run(lambda site_lock: site_lock.release(self.OWNER))
        self.assertEqual(code, 0, err)
        self.assertEqual(calls, ['undo', 'rebuild'])
        self.assertIn('world lock had lapsed; claimed it again', err)

    def test_lock_taken_by_another_owner_stops_before_rebuild_with_the_relay_command(self):
        def thief(site_lock):
            site_lock.release(self.OWNER)
            site_lock.claim('someone-else', 'their task')
        code, calls, err, lock = self._run(thief)
        self.assertEqual(code, 1)
        self.assertEqual(calls, ['undo'])
        self.assertEqual(lock['owner'], 'someone-else')       # never taken from a fresh holder
        self.assertIn('Undo completed', err)
        self.assertIn('Held by someone-else', err)
        self.assertIn('the plot is left undone until you do', err)
        self.assertIn('python3 scripts/site_lock.py --world unit-test run claude-1 \'re-lay lapse\' -- ', err)
        self.assertTrue(err.rstrip().endswith('--world unit-test --apply'), err)

    def test_unique_lock_owner_survives_a_same_name_session(self):
        import tempfile
        from pathlib import Path
        import site_lock
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(site_lock, 'LOCK', Path(tmp) / 'LOCK.json'):
            site_lock.claim('claude-4242', 'reapply w149814013')
            with self.assertRaisesRegex(SystemExit, 'Held by claude-4242'):
                site_lock.claim('claude', 'another session')
            with self.assertRaisesRegex(SystemExit, 'Not yours'):
                site_lock.release('claude')
            site_lock.check('claude-4242')

    def test_registry_gate_on_a_touched_cell_names_the_gate_and_undoes_nothing(self):
        gate = SystemExit('undo refused before writes: needs-prep\n51,-36: feature plans: 2 eligible groups '
                          'unaccounted for [clear: cell_registry.py prepare --cell 51,-36]')
        err = io.StringIO()
        with JournalWorld() as jw:
            path = world_root() / 'site/builds/gated.json'
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({
                'name': 'gated', 'ways': {'1': 'A'}, 'storeys': {'A': 1},
                'roofs': {'A': {'kind': 'flat', 'material': 'smooth_stone'}}, 'groups': [{'nos': ['A'], 'front': 'N'}]}))
            jw.build('gated', 'feature', {(1, 60, 1): 'minecraft:stone'},
                     meta={'builder': {'kind': 'spec', 'path': str(path)}})
            with mock.patch.object(reapply_feature, 'activate_world_from_args'), \
                    mock.patch('site_lock.check'), \
                    mock.patch('world_discovery.require_running_world'), \
                    mock.patch('readiness_evidence.require_feature_ready', return_value=[]), \
                    mock.patch('element_undo.require_rebuild_ready', side_effect=gate), \
                    mock.patch.object(reapply_feature.subprocess, 'run') as process, \
                    redirect_stderr(err):
                code = reapply_feature.main(['--world', 'unit-test', 'gated', '--apply', '--locked'])
        self.assertEqual(code, 1)
        self.assertEqual(process.call_count, 1)            # the dry run only; no undo
        self.assertIn('registry readiness gate (every touched cell', err.getvalue())
        self.assertIn('51,-36: feature plans: 2 eligible groups unaccounted', err.getvalue())
        self.assertIn('No undo attempted', err.getvalue())


class TestForeignInFlight(unittest.TestCase):
    """#467: another session's begun entry is not this rebuild's failure."""

    def test_foreign_in_flight_entry_does_not_fail_a_clean_rebuild(self):
        import cellmath
        from cell_journal import Build, Undo
        with JournalWorld() as jw:
            path = world_root() / 'site/builds/shop.json'
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({
                'name': 'shop', 'ways': {'1': 'A'}, 'storeys': {'A': 1},
                'roofs': {'A': {'kind': 'flat', 'material': 'smooth_stone'}},
                'groups': [{'nos': ['A'], 'front': 'N'}]}))
            cells = {(1, 60, 1): 'minecraft:stone'}
            jw.build('shop', 'feature', cells, meta={'builder': {'kind': 'spec', 'path': str(path)}})
            # Another cell: a begun entry on the shop's cell would refuse the rebuild.
            foreign_x = 1 + cellmath.cell_size()
            with mock.patch.dict(reapply_feature.os.environ, {'SITE_OWNER': 'claude'}):
                jw.reg.begin(Build('railway_54_m34', 'feature',
                                   {(foreign_x, 60, 1): 'minecraft:oak_planks'}))

            def process(cmd, **kwargs):
                if '--apply' not in cmd:
                    return
                if cmd[1].endswith('element_undo.py'):
                    jw.reg.change(Undo('shop'), jw.apply)
                else:
                    ticket = jw.reg.begin(Build('shop', 'feature', cells))
                    jw.apply(ticket.writes)
                    ticket.finish(jw.blocks.read_many(cells))

            err = io.StringIO()
            with mock.patch.object(reapply_feature, 'activate_world_from_args'), \
                    mock.patch('site_lock.check'), \
                    mock.patch('world_discovery.require_running_world'), \
                    mock.patch('readiness_evidence.require_feature_ready', return_value=[]), \
                    mock.patch('element_undo.require_rebuild_ready'), \
                    mock.patch('site_lock.hold', return_value='held'), \
                    mock.patch.object(reapply_feature.subprocess, 'run', side_effect=process), \
                    redirect_stderr(err):
                code = reapply_feature.main(['--world', 'unit-test', 'shop', '--apply', '--locked',
                                             '--owner', 'reapply-1'])
            message = err.getvalue()
            self.assertEqual(code, 0, message)
            self.assertIn('another session has an in-flight journal entry', message)
            self.assertIn('stage feature plan railway_54_m34 owner claude since ', message)
            self.assertIn('this rebuild is unaffected', message)
            self.assertNotIn('stopped during rebuild', message)
            self.assertNotIn('builder left an in-flight', message)
            flying = [e for e in jw.reg.entries() if e.status == 'begun']
            self.assertEqual([e.plan for e in flying], ['railway_54_m34'])
            landed = [e for e in jw.reg.entries()
                      if e.plan == 'shop' and e.kind == 'build' and not e.undone]
            self.assertTrue(landed)
            self.assertTrue(all(e.status == 'landed' and e.mismatches == 0 for e in landed))


class TestAllowRunSplitFlag(unittest.TestCase):
    """``--allow-run-split`` reaches a feature_build builder only, and needs a reason (#567)."""

    def main_dry(self, argv, builder='feature_build'):
        argv = ['--world', 'unit-test', 'demo'] + argv
        script = f'/tool/scripts/{builder}.py'
        err = io.StringIO()
        with mock.patch.object(reapply_feature, 'activate_world_from_args'), \
                mock.patch.object(reapply_feature, 'prepare', return_value=['python3', script, 'spec.json']), \
                mock.patch.object(reapply_feature, 'undone_feature_build', return_value=None), \
                mock.patch.object(reapply_feature, 'preview_gate', return_value=0), \
                mock.patch('cell_registry.view_registry'), \
                mock.patch.object(reapply_feature.subprocess, 'run') as run, \
                redirect_stderr(err), redirect_stdout(io.StringIO()):
            code = reapply_feature.main(argv)
        return code, run, err.getvalue()

    def test_reason_is_passed_to_the_feature_build_dry_run(self):
        code, run, _err = self.main_dry(['--allow-run-split', ' owner keeps it apart '])
        self.assertEqual(code, 0)
        cmd = run.call_args.args[0]
        self.assertEqual(cmd[-2:], ['--allow-run-split', 'owner keeps it apart'])

    def test_without_the_flag_nothing_is_added(self):
        _code, run, _err = self.main_dry([])
        self.assertNotIn('--allow-run-split', run.call_args.args[0])

    def test_another_builder_refuses_before_running_anything(self):
        code, run, err = self.main_dry(['--allow-run-split', 'why'], builder='railway_build')
        self.assertEqual(code, 1)
        run.assert_not_called()
        self.assertIn('feature_build builder only', err)

    def test_empty_reason_is_refused(self):
        with mock.patch.object(reapply_feature, 'activate_world_from_args'), \
                self.assertRaises(SystemExit):
            reapply_feature.main(['--world', 'unit-test', 'demo', '--allow-run-split', '  '])

    def test_locked_parent_forwards_the_reason_to_its_worker(self):
        import site_lock
        with mock.patch.object(reapply_feature, 'activate_world_from_args'), \
                mock.patch.object(site_lock, 'run', return_value=0) as lock:
            reapply_feature.main(['--world', 'unit-test', 'demo', '--apply', '--allow-run-split', 'why'])
        self.assertEqual(lock.call_args.args[2][-2:], ['--allow-run-split', 'why'])

    def test_deferred_confirmation_command_and_relay_advice_keep_the_flag(self):
        script = '/tool/scripts/feature_build.py'
        seen = {}

        def confirm(_ns, _deferred, confirmed, command, undo):
            seen['command'] = command
            raise SystemExit('ask the owner')

        err = io.StringIO()
        with mock.patch.object(reapply_feature, 'activate_world_from_args'), \
                mock.patch.object(reapply_feature, 'prepare', return_value=['python3', script, 'spec.json']), \
                mock.patch.object(reapply_feature, 'undone_feature_build', return_value=None), \
                mock.patch('cell_registry.view_registry'), \
                mock.patch.dict(reapply_feature.os.environ, {'UNATTENDED': ''}), \
                mock.patch('site_lock.check'), \
                mock.patch('world_discovery.require_running_world'), \
                mock.patch('feature_spec.load_spec', return_value={'ways': {'1': 'A'}}), \
                mock.patch('readiness_evidence.require_feature_ready', return_value=[{'kind': 'houses'}]), \
                mock.patch('deferred_confirmation.confirm_deferred', side_effect=confirm), \
                mock.patch.object(reapply_feature.subprocess, 'run'), \
                redirect_stderr(err):
            code = reapply_feature.main(['--world', 'unit-test', 'demo', '--apply', '--locked',
                                         '--allow-run-split', 'owner keeps it apart'])
        self.assertEqual(code, 1)
        self.assertIn("--allow-run-split 'owner keeps it apart'", seen['command'])

    def test_relay_advice_carries_the_flag_before_apply(self):
        cmd = ['python3', '/tool/scripts/feature_build.py', 'spec.json', '--world', 'w',
               '--allow-run-split', 'owner keeps it apart']
        line = reapply_feature.relay_command('w', 'me', 'demo', cmd)
        self.assertIn("--allow-run-split 'owner keeps it apart' --apply", line)
