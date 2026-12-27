"""Player moves tell before MCP calls and the CLI respects the site lock."""
import contextlib
import io
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import mc_paced
import mc_player
import site_lock


class _Fake(mc_paced.Paced):
    def __init__(self):
        self.sent = []

    def call(self, name, args):
        self.sent.append((name, args))


class TestMovePlayer(unittest.TestCase):
    def test_empty_why_refused_before_mcp(self):
        m = _Fake()
        with self.assertRaises(ValueError):
            mc_player.move_player(why='  ', position=[1, 2, 3], m=m)
        self.assertEqual(m.sent, [])

    def test_tell_then_teleport_and_gamemode(self):
        m = _Fake()
        mc_player.move_player(
            why='Hovering over oakdene_court so you can see the redo',
            position=[10, 40, -20],
            facing=[10, 20, -20],
            gamemode='spectator',
            m=m,
        )
        names = [n for n, _ in m.sent]
        self.assertEqual(names, ['player_send_message', 'player_set_gamemode', 'entity_teleport'])
        self.assertEqual(
            m.sent[0][1]['message'],
            '[AI-builder] Hovering over oakdene_court so you can see the redo',
        )
        self.assertEqual(m.sent[1][1]['gamemode'], 'spectator')
        self.assertEqual(m.sent[2][1]['position'], {'x': 10, 'y': 40, 'z': -20})
        self.assertEqual(m.sent[2][1]['facing'], {'x': 10, 'y': 20, 'z': -20})

    def test_gamemode_only(self):
        m = _Fake()
        mc_player.move_player(why='Evidence sheet: spectator for captures', gamemode='spectator', m=m)
        self.assertEqual([n for n, _ in m.sent], ['player_send_message', 'player_set_gamemode'])

    def test_needs_position_or_gamemode(self):
        with self.assertRaises(ValueError):
            mc_player.move_player(why='no op', m=_Fake())

    def test_restore_uses_fixed_why(self):
        m = _Fake()
        mc_player.restore_player(position=[1, 2, 3], gamemode='creative', m=m)
        self.assertEqual(m.sent[0][1]['message'], f'[AI-builder] {mc_player.RESTORE_WHY}')
        self.assertEqual([n for n, _ in m.sent], [
            'player_send_message', 'entity_teleport', 'player_set_gamemode',
        ])

    def test_edited_callers_compile(self):
        import importlib.util
        import py_compile

        for mod_name in (
            'site_patrol', 'site_views', 'evidence_sheet',
            'site_kit', 'mc_player',
        ):
            spec = importlib.util.find_spec(mod_name)
            self.assertIsNotNone(spec, mod_name)
            self.assertIsNotNone(spec.origin, mod_name)
            py_compile.compile(spec.origin, doraise=True)


class TestPlayerCLI(unittest.TestCase):
    def setUp(self):
        tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(tempdir.cleanup)
        self.lock = Path(tempdir.name) / 'LOCK.json'
        lock_path = mock.patch.object(site_lock, 'LOCK', self.lock)
        lock_path.start()
        self.addCleanup(lock_path.stop)
        env = mock.patch.dict(os.environ, {'SITE_LOCK_FILE': str(self.lock)})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop('SITE_OWNER', None)

    def write_lock(self, owner, *, age_secs=0):
        self.lock.write_text(json.dumps({
            'owner': owner, 'task': 'rebuild the bridge', 'heartbeat': time.time() - age_secs,
        }), encoding='utf-8')

    def test_cli_move_requires_why(self):
        with self.assertRaises(SystemExit) as cm:
            mc_player.main(['move', '--pos', '1,2,3'])
        self.assertNotEqual(cm.exception.code, 0)

    def test_cli_blank_why_refused(self):
        with mock.patch.object(mc_player, 'Paced', _Fake):
            self.assertEqual(mc_player.main(['move', '--why', '  ', '--pos', '1,2,3']), 2)

    def test_cli_move_ok(self):
        with mock.patch.object(mc_player, 'move_player') as move:
            rc = mc_player.main([
                'move', '--why', 'show redo', '--pos', '1,2,3',
                '--facing', '1,0,3', '--gamemode', 'creative',
            ])
        self.assertEqual(rc, 0)
        move.assert_called_once()
        kwargs = move.call_args.kwargs
        self.assertEqual(kwargs['why'], 'show redo')
        self.assertEqual(kwargs['position'], [1.0, 2.0, 3.0])
        self.assertEqual(kwargs['facing'], [1.0, 0.0, 3.0])
        self.assertEqual(kwargs['gamemode'], 'creative')

    def test_cli_refuses_position_and_gamemode_changes_while_another_owner_holds_lock(self):
        self.write_lock('bridge-builder')
        for operation in (['--pos', '1,2,3'], ['--gamemode', 'spectator']):
            with self.subTest(operation=operation):
                stderr = io.StringIO()
                with mock.patch.object(mc_player, 'Paced') as client, contextlib.redirect_stderr(stderr):
                    rc = mc_player.main(['move', '--why', 'survey', *operation])
                self.assertNotEqual(rc, 0)
                self.assertIn('bridge-builder', stderr.getvalue())
                self.assertIn('rebuild the bridge', stderr.getvalue())
                client.assert_not_called()

    def test_cli_allows_move_for_owner_or_override_and_with_stale_or_merge_lock(self):
        for owner, site_owner, age_secs, options in (
            ('bridge-builder', 'bridge-builder', 0, []),
            ('bridge-builder', 'surveyor', 0, ['--override']),
            ('bridge-builder', 'surveyor', site_lock.STALE_MIN * 60 + 1, []),
            ('merge-123', 'surveyor', 0, []),
        ):
            with self.subTest(owner=owner, site_owner=site_owner, age_secs=age_secs, options=options):
                self.write_lock(owner, age_secs=age_secs)
                client = _Fake()
                with mock.patch.dict(os.environ, {'SITE_OWNER': site_owner}), \
                        mock.patch.object(mc_player, 'Paced', return_value=client):
                    rc = mc_player.main(['move', '--why', 'survey', '--pos', '1,2,3', *options])
                self.assertEqual(rc, 0)
                self.assertEqual([name for name, _ in client.sent], ['player_send_message', 'entity_teleport'])

    def test_cli_tell_during_another_owners_lock(self):
        self.write_lock('bridge-builder')
        client = _Fake()
        with mock.patch.object(mc_player, 'Paced', return_value=client):
            self.assertEqual(mc_player.main(['tell', '--why', 'survey is waiting']), 0)
        self.assertEqual([name for name, _ in client.sent], ['player_send_message'])


class TestTellPrefix(unittest.TestCase):
    def test_paced_tell_uses_ai_builder_prefix(self):
        m = _Fake()
        m.tell('moving you')
        name, args = m.sent[0]
        self.assertEqual(name, 'player_send_message')
        self.assertEqual(args['message'], '[AI-builder] moving you')


if __name__ == '__main__':
    unittest.main()
