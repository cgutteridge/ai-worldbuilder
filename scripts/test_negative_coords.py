"""A negative cell must survive relaunches and printed commands on older argparse (task 779)."""
import contextlib
import io
import re
import shlex
import time
import unittest
from unittest import mock

import cell_registry
import cellmath
import layer_redo

CELL = (-3, 4)


class NegativeCoordinatesTest(unittest.TestCase):
    def assert_old_argparse_takes(self, argv):
        """Before ``--``, older argparse reads a token such as ``-3,4`` as an unknown option."""
        head = argv[:argv.index('--')] if '--' in argv else argv
        self.assertEqual([a for a in head if re.match(r'-\.?\d', a) and not re.fullmatch(r'-\d+|-\d*\.\d+', a)], [])

    def registry(self, *argv, dispatch=None):
        """Run ``cell_registry.main`` on a synthetic world; ``dispatch`` replaces the command body."""
        patches = [mock.patch.object(cell_registry, 'activate_world_from_args', return_value=None),
                   mock.patch.object(cell_registry, 'registry_root'),
                   mock.patch.object(cell_registry, 'view_registry'),
                   mock.patch('step_log.run_cli', side_effect=lambda f, fn, argv, root=None: fn())]
        if dispatch:
            patches.append(mock.patch.object(cell_registry, '_dispatch', side_effect=dispatch))
        with contextlib.ExitStack() as stack:
            for patch in patches:
                stack.enter_context(patch)
            return cell_registry.main(['--world', 'synthetic', *argv])

    def test_forms(self):
        self.assertEqual(cellmath.cell_option((3, -4), '--clear'), '--clear 3,-4')
        self.assertEqual(cellmath.cell_option(CELL, '--clear'), '--clear=-3,4')
        self.assertEqual(cellmath.cell_command('note', (3, -4), options='--ref a'), 'note 3,-4 --ref a')
        self.assertEqual(cellmath.cell_command('note', CELL, options='--ref a'), 'note --ref a -- -3,4')
        self.assertEqual(cellmath.cell_command('reconcile', (1, 2), CELL, options='--fix'),
                         'reconcile --fix -- 1,2 -3,4')

    def test_positional_hints_parse_to_the_same_cell(self):
        hints = [
            ('dismiss-feature', '--feature w1 --reason superseded', 'cell'),
            ('note', "--kind plan_feature --ref w1 --body 'x'", 'cell'),
            ('hold clear', '', 'cell'),
            ('dismiss-coverage', '--warning-id w --reason r', 'cell'),
            ('dismiss-clip-coverage', '--reason r', 'cell'),
            ('restore-stream', '--way w1 --reason r', 'cell'),
            ('allow-ground-first', '--authorized-by owner --reason r', 'cell'),
            ('reconcile', '--fix', 'cells'),
        ]
        for verb, options, field in hints:
            argv = shlex.split(cellmath.cell_command(verb, CELL, options=options))
            seen = []
            with self.subTest(verb=verb):
                self.assert_old_argparse_takes(argv)
                self.registry(*argv, dispatch=lambda args: seen.append(getattr(args, field)) or 0)
                self.assertEqual(seen, [['-3,4'] if field == 'cells' else '-3,4'])

    def test_locked_registry_relaunches_keep_the_cell_joined(self):
        for argv in (['prepare', '--cell=-3,4', '--apply'],
                     ['clear-dirty', '--cell=-3,4', '--layers', 'trees']):
            with self.subTest(argv=argv), mock.patch.dict('os.environ', {'SITE_OWNER': ''}), \
                    mock.patch('site_lock.read', return_value=None), \
                    mock.patch('site_lock.run', return_value=0) as run:
                self.assertEqual(self.registry(*argv), 0)
                command = run.call_args.args[2]
                self.assertIn('--cell=-3,4', command)
                self.assert_old_argparse_takes(command)

    def test_layer_redo_commands_keep_the_cell_joined(self):
        backend = layer_redo.LayerCommands('synthetic', CELL)
        with mock.patch('layer_redo.subprocess.run') as run, mock.patch('place_config.plan_name', return_value='p'), \
                contextlib.redirect_stdout(io.StringIO()):
            for call in (backend.undo, backend.preview, backend.apply):
                call(CELL, 'trees')
                self.assertIn('--cell=-3,4', run.call_args.args[0])
                self.assert_old_argparse_takes(run.call_args.args[0])
        with mock.patch.dict('os.environ', {'SITE_OWNER': ''}), \
                mock.patch('site_lock.read', return_value={'owner': 'other', 'heartbeat': time.time()}), \
                mock.patch('script_env.activate_world_from_args'), \
                mock.patch('site_lock.run', return_value=0) as run:
            layer_redo.main(['--world', 'synthetic', '--cell=-3,4', '--layers', 'trees', '--apply'])
        self.assertIn('--cell=-3,4', run.call_args.args[2])
        self.assert_old_argparse_takes(run.call_args.args[2])


if __name__ == '__main__':
    unittest.main()
