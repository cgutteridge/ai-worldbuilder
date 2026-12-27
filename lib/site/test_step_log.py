"""Step logs use synthetic worlds, real append locks and no live providers."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import active_world
from script_env import TOOL_ROOT
import step_log as log


class StepLogTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def rows(self, **route):
        return [json.loads(line) for line in log.log_path(self.root, **route).read_text().splitlines()]

    def test_route_precedence_and_encoded_ids(self):
        cases = [({'feature': 'bridge/one', 'layer': 'ground', 'cell': [3, -4]}, 'feature/bridge%2Fone.jsonl'),
                 ({'layer': 'trees', 'cell': '03,-04'}, 'trees/3,-4.jsonl'),
                 ({'cell': (3, -4)}, 'cell/3,-4.jsonl'),
                 ({}, 'world.jsonl'), ({'layer': 'decor'}, 'world.jsonl')]
        for route, expected in cases:
            self.assertEqual(log.log_path(self.root, **route), self.root / 'steplog' / expected)
        self.assertEqual(log.route_args('site_apply.py', ['run', '--', 'python3',
                         '/tmp/world/site/builds/house.py', '--cell=3,-4'])['feature'], 'house')
        self.assertEqual(log.route_args('site_apply.py', ['run', '--', 'ground_layer.py',
                         '--cell', '3,-4']), {'feature': None, 'layer': 'ground', 'cell': '3,-4'})

    def test_marker_clear_options_log_the_same_subcommand_with_joined_values(self):
        for option in ('--clear', '--stray-clear'):
            for args in ([option, '3,4'], [f'{option}=-3,4']):
                with self.subTest(args=args):
                    with log.script_run('scripts/cell_marker.py', ['--world', 'fixture', *args],
                                        root=self.root) as run:
                        pass
                    self.assertEqual(run.row['subcommand'], option)

    def test_json_feature_specs_route_relative_and_absolute_commands(self):
        builds = self.root / 'site/builds'
        builds.mkdir(parents=True)
        for filename, name in [('house', 'house'), ('filename', 'actual/feature')]:
            spec = builds / f'{filename}.json'
            spec.write_text(json.dumps({'name': name, 'ways': {}, 'storeys': {},
                                        'roofs': {}, 'groups': {}}))
            for path in (str(spec.relative_to(self.root)), str(spec)):
                with self.subTest(path=path):
                    argv = ['--world', 'fixture', 'run', '--', 'python3',
                            '/tool/scripts/feature_build.py', '--world', 'fixture', path,
                            '--apply']
                    with log.script_run('/tool/scripts/site_apply.py', argv, root=self.root):
                        pass
                    self.assertEqual(self.rows(feature=name)[-1]['argv'], argv)
                    self.assertFalse(log.log_path(self.root).exists())
                    for option in ('--feature', '--plan'):
                        route = log.route_args('site_apply.py', [*argv, option, 'explicit',
                                               '--cell', '3,-4', 'ground_layer.py'], root=self.root)
                        self.assertEqual(route, {'feature': 'explicit', 'layer': 'ground',
                                                 'cell': '3,-4'})

    def test_json_routing_reads_only_named_world_build_specs(self):
        builds = self.root / 'site/builds'
        builds.mkdir(parents=True)
        outside = self.root / 'other.json'
        outside.write_text(json.dumps({'name': 'unrelated'}))
        (builds / 'link.json').symlink_to(outside)
        for arg in (str(outside), str(builds / 'link.json'),
                    str(builds / '../builds/link.json')):
            with self.subTest(arg=arg), mock.patch.object(Path, 'read_text') as read:
                log.route_args('site_apply.py', [arg], root=self.root)
                read.assert_not_called()
        for content in ('invalid json', '[]', '{}', '{"name": 42}'):
            spec = builds / 'fallback.json'
            spec.write_text(content)
            self.assertEqual(log.route_args('site_apply.py', [str(spec)], root=self.root)['feature'],
                             'fallback')
        self.assertEqual(log.route_args('site_apply.py', ['site/builds/missing.json'],
                                       root=self.root)['feature'], 'missing')

    def test_roof_spec_routing_charges_distinct_features_once_to_world(self):
        argv = ['--world', 'fixture', '--spec', 'site/builds/a.json',
                '--spec', 'site/builds/b.json']
        with log.script_run('scripts/roof_lint.py', argv, root=self.root):
            pass
        row, = self.rows()
        self.assertEqual(row['argv'], argv)
        self.assertEqual(list((self.root / 'steplog').rglob('*.jsonl')),
                         [log.log_path(self.root)])
        for option in ('--feature', '--plan'):
            self.assertEqual(log.route_args('scripts/roof_lint.py',
                                           [*argv, option, 'explicit'], root=self.root)['feature'],
                             'explicit')

    def test_roof_single_and_repeated_specs_keep_feature_route(self):
        builds = self.root / 'site/builds'
        builds.mkdir(parents=True)
        (builds / 'a.json').write_text(json.dumps({'name': 'actual/feature'}))
        for targets in (['--spec', 'site/builds/a.json'],
                        ['--spec', 'site/builds/a.json', '--spec=site/builds/a.json']):
            argv = ['--world', 'fixture', *targets]
            with self.subTest(argv=argv):
                with log.script_run('scripts/roof_lint.py', argv, root=self.root):
                    pass
                self.assertEqual(self.rows(feature='actual/feature')[-1]['argv'], argv)
                self.assertFalse(log.log_path(self.root).exists())

    def test_roof_unverified_same_basename_paths_are_distinct_targets(self):
        paths = [self.root / 'a/roof.json', self.root / 'b/roof.json']
        for path, name in zip(paths, ('feature_a', 'feature_b')):
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps({'name': name}))
        argv = ['--spec', str(paths[0]), '--spec', str(paths[1])]
        with mock.patch.object(Path, 'read_text', side_effect=AssertionError('outside builds')):
            self.assertIsNone(log.route_args('roof_lint.py', argv, root=self.root)['feature'])
            repeated = ['--spec', str(paths[0]), '--spec', str(paths[0])]
            self.assertEqual(log.route_args('roof_lint.py', repeated, root=self.root)['feature'], 'roof')

    def test_one_row_resources_downloads_backup_and_disk_delta(self):
        output = self.root / 'verification/site'
        output.mkdir(parents=True)
        (output / 'old').write_bytes(b'123456')
        with mock.patch.object(log, 'heavy_processes', return_value=2):
            with log.script_run('/tool/scripts/ground_layer.py', ['--world', 'demo', '--cell', '3,-4'],
                                root=self.root) as run:
                (output / 'old').unlink()
                (output / 'new').write_bytes(b'abc')
                log.record_download(19, 'fixture')
                log.record_backup(7)
        row, = self.rows(layer='ground', cell=(3, -4))
        self.assertEqual(row['disk_bytes']['verification/site'], -3)
        self.assertEqual((row['download_bytes'], row['backup_bytes'], row['load']), (19, 7, 2))
        self.assertEqual(row['exit_status'], 0)
        self.assertEqual(row['actor'], 'human-or-unknown')
        self.assertEqual(row['command'][1:], ['/tool/scripts/ground_layer.py', '--world', 'demo', '--cell', '3,-4'])
        self.assertIsNone(row['subcommand'])
        for field in ('wall_seconds', 'user_seconds', 'system_seconds', 'peak_memory_bytes'):
            self.assertGreaterEqual(row[field], 0)
        self.assertLessEqual(row['time'], row['finished'])
        self.assertEqual(run.row['run_id'], row['run_id'])

    def test_exception_status_and_output_are_preserved(self):
        cases = [(SystemExit(7), 7), (SystemExit('bad command'), 1), (SystemExit(), 0),
                 (KeyboardInterrupt(), 130), (RuntimeError('broken'), 1)]
        for exc, expected in cases:
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                with self.assertRaises(type(exc)) as raised:
                    with log.script_run('fixture.py', [], root=self.root):
                        print('ordinary stdout')
                        print('ordinary stderr', file=sys.stderr)
                        raise exc
            self.assertIs(raised.exception, exc)
            self.assertEqual(self.rows()[-1]['exit_status'], expected)
            self.assertEqual(out.getvalue(), 'ordinary stdout\n')
            self.assertEqual(err.getvalue(), 'ordinary stderr\n')

    def test_no_world_and_library_calls_do_not_log(self):
        with mock.patch.object(active_world, 'WORLD_ROOT', None):
            with log.script_run('fixture.py', []):
                log.record_download(12)
                log.record_backup(20)
                log.record_journal_begin(2)
        self.assertFalse((self.root / 'steplog').exists())

    def test_logging_failure_does_not_change_success_or_exception(self):
        with mock.patch.object(log, 'disk_snapshot', side_effect=OSError('unreadable')):
            with log.script_run('fixture.py', [], root=self.root):
                pass
        with mock.patch.object(log, 'append_row', side_effect=OSError('full disk')):
            with self.assertRaisesRegex(RuntimeError, 'real error'):
                with log.script_run('fixture.py', [], root=self.root):
                    raise RuntimeError('real error')

    def test_disk_never_walks_a_save_or_symlink(self):
        output = self.root / 'verification/site'
        output.mkdir(parents=True)
        save = output / 'configured-save'
        save.mkdir()
        (save / 'precious').write_bytes(b'ignored')
        unconfigured = output / 'other-save'
        unconfigured.mkdir()
        (unconfigured / 'level.dat').write_bytes(b'ignored')
        (unconfigured / 'precious').write_bytes(b'ignored')
        config = self.root / 'config'
        config.mkdir()
        (config / 'world.json').write_text(json.dumps({'save_path': str(save)}))
        (output / 'link').symlink_to(save, target_is_directory=True)
        (output / 'leaked.mca').write_bytes(b'ignored')
        (output / 'artifact').write_bytes(b'12345')
        original = Path.iterdir
        def guarded(path):
            self.assertNotIn(path, (save, unconfigured), 'a Minecraft save was traversed')
            return original(path)
        with mock.patch.object(Path, 'iterdir', guarded):
            self.assertEqual(log.disk_snapshot(self.root, 'ground')['verification/site'], 5)

    def test_cost_row_survives_file_removed_during_sizing(self):
        output = self.root / 'verification/site'
        output.mkdir(parents=True)
        artifact = (output / 'disappearing').resolve()
        remaining = output / 'remaining'
        original = Path.stat

        def remove_before_stat(path, *args, **kwargs):
            if path == artifact:
                remover.submit(artifact.unlink, missing_ok=True).result(timeout=5)
            return original(path, *args, **kwargs)

        for phase in ('before', 'after'):
            with self.subTest(phase=phase):
                remaining.write_bytes(b'12345')
                if phase == 'before':
                    artifact.write_bytes(b'12345')
                with (
                    ThreadPoolExecutor(max_workers=1) as remover,
                    mock.patch.object(Path, 'stat', remove_before_stat),
                    mock.patch.object(Path, 'lstat', lambda path: remove_before_stat(path, follow_symlinks=False)),
                ):
                    with log.script_run('fixture.py', [], root=self.root):
                        remaining.write_bytes(b'abc')
                        if phase == 'after':
                            artifact.write_bytes(b'12345')
                        log.record_download(19, 'fixture')
                self.assertTrue(log.log_path(self.root).exists(), 'sizing discarded the cost row')
                row = self.rows()[-1]
                self.assertFalse(artifact.exists(), 'the sizing race was not triggered')
                self.assertEqual(row['download_bytes'], 19)
                self.assertEqual(row['exit_status'], 0)
                self.assertEqual(row['disk_bytes']['verification/site'], -2)
                self.assertNotIn('disk_errors', row)

    def test_cost_row_survives_directory_removed_before_iteration(self):
        output = (self.root / 'verification/site').resolve()
        output.mkdir(parents=True)
        artifact = output / 'disappearing'
        artifact.write_bytes(b'12345')
        original = Path.iterdir

        def remove_before_iteration(path):
            if path == output:
                artifact.unlink()
                output.rmdir()
            return original(path)

        with mock.patch.object(Path, 'iterdir', remove_before_iteration):
            with log.script_run('fixture.py', [], root=self.root):
                log.record_backup(7)
        row, = self.rows()
        self.assertEqual(row['backup_bytes'], 7)
        self.assertEqual(row['disk_bytes']['verification/site'], 0)

    def test_unreadable_output_keeps_cost_row_with_unknown_disk_delta(self):
        output = (self.root / 'verification/site').resolve()
        output.mkdir(parents=True)
        (output / 'known').write_bytes(b'12345')
        registry = self.root / 'registry'
        registry.mkdir()
        original = Path.iterdir
        unreadable = False

        def deny_iteration(path):
            if path == output and unreadable:
                raise PermissionError(13, 'Permission denied', str(path))
            return original(path)

        for phase in ('before', 'after'):
            with self.subTest(phase=phase):
                unreadable = phase == 'before'
                with mock.patch.object(Path, 'iterdir', deny_iteration):
                    with log.script_run('fixture.py', [], root=self.root):
                        unreadable = phase == 'after'
                        (registry / phase).write_bytes(b'abc')
                        log.record_download(19, 'fixture')
                self.assertTrue(log.log_path(self.root).exists(), 'sizing discarded the cost row')
                row = self.rows()[-1]
                self.assertEqual(row['download_bytes'], 19)
                self.assertIsNone(row['disk_bytes']['verification/site'])
                self.assertEqual(row['disk_bytes']['registry'], 3)
                error, = row['disk_errors'][phase]['verification/site']
                self.assertEqual(error['path'], 'verification/site')
                self.assertEqual(error['error'], 'PermissionError')
                self.assertEqual(error['errno'], 13)

    def test_unreadable_entry_does_not_look_like_exact_zero(self):
        output = (self.root / 'verification/site').resolve()
        output.mkdir(parents=True)
        artifact = output / 'unreadable'
        artifact.write_bytes(b'12345')
        original = Path.stat

        def deny_stat(path, *args, **kwargs):
            if path == artifact:
                raise PermissionError(13, 'Permission denied', str(path))
            return original(path, *args, **kwargs)

        with (
            mock.patch.object(Path, 'stat', deny_stat),
            mock.patch.object(Path, 'lstat', lambda path: deny_stat(path, follow_symlinks=False)),
        ):
            self.assertIsNone(log.disk_snapshot(self.root, 'ground')['verification/site'])

    def test_interrupted_walk_does_not_report_partial_size_as_exact(self):
        output = (self.root / 'verification/site').resolve()
        output.mkdir(parents=True)
        artifact = output / 'known'
        artifact.write_bytes(b'12345')
        original = Path.iterdir

        def interrupted_iteration(path):
            if path == output:
                yield artifact
                raise OSError(5, 'Input/output error', str(path))
            yield from original(path)

        errors = {}
        with mock.patch.object(Path, 'iterdir', interrupted_iteration):
            snapshot = log.disk_snapshot(self.root, 'ground', errors=errors)
        self.assertIsNone(snapshot['verification/site'])
        self.assertEqual(snapshot['registry'], 0)
        self.assertEqual(errors['verification/site'][0]['errno'], 5)

    def test_roll_retains_history_and_refine_appends(self):
        route = {'feature': 'house'}
        log.append_row(self.root, {'type': 'script', 'script': 'old.py'}, **route)
        log.roll_log(self.root, 'purge', 7, **route)
        log.roll_log(self.root, 'purge', 7, **route)
        first, = self.rows(**route)
        self.assertEqual((first['type'], first['action'], first['journal_seq']), ('reset', 'purge', 7))
        rolled = log.log_path(self.root, **route).with_name(first['rolled_file'])
        self.assertEqual(json.loads(rolled.read_text())['script'], 'old.py')
        with log.script_run('refine.py', [], root=self.root, **route):
            pass
        self.assertEqual([r['type'] for r in self.rows(**route)], ['reset', 'script'])
        log.roll_log(self.root, 'redo', 12, **route)
        self.assertEqual(self.rows(**route)[0]['action'], 'redo')
        with self.assertRaises(ValueError):
            log.roll_log(self.root, 'purge', 15)

    def test_append_concurrency_keeps_every_complete_row(self):
        code = '''import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import step_log
for i in range(30):
    step_log.append_row(Path(sys.argv[2]), {'type':'fixture', 'worker':sys.argv[3], 'i':i}, feature='house')
'''
        children = [subprocess.Popen([sys.executable, '-c', code, str(Path(log.__file__).parent),
                                     str(self.root), str(i)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                    for i in range(6)]
        for child in children:
            stdout, stderr = child.communicate(timeout=30)
            self.assertEqual(child.returncode, 0, (stdout, stderr))
        rows = self.rows(feature='house')
        self.assertEqual(len(rows), 180)
        self.assertEqual(len({(r['worker'], r['i']) for r in rows}), 180)

    def test_alias_and_dismiss_lifecycle_cli(self):
        with mock.patch('script_env.activate_world_from_args', return_value=self.root):
            for action in (['purge', '--feature', 'house'], ['alias', '--feature', 'house', '--new-id', 'home'],
                           ['dismiss', '--feature', 'home', '--reason', 'duplicate']):
                self.assertEqual(log.lifecycle_main(['--world', 'fixture', '--journal-seq', '9', *action]), 0)
        self.assertEqual([r['type'] for r in self.rows(feature='house')], ['reset', 'alias'])
        self.assertEqual([r['type'] for r in self.rows(feature='home')], ['alias', 'dismissed'])
        self.assertEqual(self.rows(feature='home')[-1]['reason'], 'duplicate')

    def test_existing_dismiss_note_writes_only_for_selected_world(self):
        import cell_registry
        from cell_journal import CellRegistry, Note
        from block_store import MemoryBlocks
        reg = CellRegistry(self.root, MemoryBlocks(), None)
        with mock.patch.object(active_world, 'WORLD_ROOT', self.root):
            reg.change(Note((0, 0), 'plan_feature', 'House', 'house'))
            cell_registry.note(reg, (0, 0), 'plan_feature-dismiss', 'duplicate', 'house')
        row, = self.rows(feature='house')
        self.assertEqual((row['type'], row['journal_seq']), ('dismissed', 2))
        with mock.patch.object(active_world, 'WORLD_ROOT', None):
            reg.change(Note((0, 0), 'plan_feature', 'House', 'other'))
            cell_registry.note(reg, (0, 0), 'plan_feature-dismiss', 'duplicate', 'other')
        self.assertFalse(log.log_path(self.root, feature='other').exists())

    def test_redo_build_begin_rolls_current_layer_and_parent_links_are_restored(self):
        log.append_row(self.root, {'type': 'old'}, layer='ground', cell=(3, -4))
        with mock.patch.dict(os.environ, {log._PARENT_ENV: 'outer'}):
            with log.script_run('ground_layer.py', ['--cell', '3,-4'], root=self.root, action='redo') as run:
                log.record_journal_begin(19)
                self.assertEqual(os.environ[log._PARENT_ENV], run.row['run_id'])
            self.assertEqual(os.environ[log._PARENT_ENV], 'outer')
        reset, row = self.rows(layer='ground', cell=(3, -4))
        self.assertEqual(reset['journal_seq'], 19)
        self.assertEqual(row['parent_run_id'], 'outer')
        import layer_redo
        backend = layer_redo.LayerCommands('fixture', (3, -4))
        with mock.patch.object(backend, 'command') as command:
            backend.apply((3, -4), 'ground')
        self.assertEqual(command.call_args.args[-2:], ('--step-action', 'redo'))

    def test_each_converted_wrapper_logs_once_and_preserves_argv(self):
        import script_env
        for script in log.COVERED_SCRIPTS:
            if script in ('cell_registry.py', 'cell_marker.py', 'site_patrol.py', 'aerial_mosaic.py'):
                continue  # Other entry-point shapes are covered by test_step_log_report.
            path = TOOL_ROOT / 'scripts' / script
            spec = importlib.util.spec_from_file_location('converted_' + path.stem, path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            argv = [str(path), '--world', 'fixture', '--cell', '3,-4']
            with mock.patch.object(sys, 'argv', argv), \
                 mock.patch.object(script_env, 'prepend_world_activation', return_value=self.root), \
                 mock.patch.object(module.runpy, 'run_path', side_effect=SystemExit(4)):
                with self.assertRaises(SystemExit) as raised:
                    module.main()
            self.assertEqual(raised.exception.code, 4)
            route = log.route_args(script, argv[1:])
            row = self.rows(**route)[-1]
            self.assertEqual(row['script'], script)
            self.assertEqual(row['argv'], argv[1:])
            self.assertEqual(row['exit_status'], 4)


if __name__ == '__main__':
    unittest.main()
