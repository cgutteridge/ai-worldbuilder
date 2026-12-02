"""Synthetic chunk-readiness and command-scoped player restoration checks."""
import io
import math
import tempfile
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest import mock

import player_hop
from journal_testkit import FakePaced, LiveApplyCase
from site_kit import McpWriter


class FakeMcp:
    def __init__(self, *, loaded_after=1, near=False, error=None):
        self.calls = []
        self.probes = {}
        self.loaded_after = loaded_after
        self.near = near
        self.error = error

    def tell(self, message):
        self.calls.append(('tell', message))

    def call(self, name, args):
        self.calls.append((name, args))
        return {'content': [{'text': 'ok'}]}

    def text(self, name, args):
        self.calls.append((name, args))
        if name == 'player_get_info':
            return (f'x: {160 if self.near else 1.25}\ny: 65.5\nz: -2.75\n'
                    'yaw: 123.5\npitch: -17.25\ngameMode: creative')
        if name == 'block_get_state':
            pos = tuple(args['position'][k] for k in 'xyz')
            self.probes[pos] = self.probes.get(pos, 0) + 1
            if self.error:
                raise RuntimeError(self.error)
            if self.loaded_after is None or self.probes[pos] < self.loaded_after:
                raise RuntimeError('Block position not loaded')
            return 'id: minecraft:air\nlightLevel: 15'
        return 'filled'

    def teleports(self):
        return [args for name, args in self.calls if name == 'entity_teleport']


def writes(x=160):
    return SimpleNamespace(intent=None, kind='build', plan='fixture', pass_='build',
                           signs=(), entities=(), cells={(x, 64, 0): 'minecraft:stone'})


class TestPlayerHop(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.output = io.StringIO()
        patches = [redirect_stdout(self.output),
                   mock.patch('player_hop.time.monotonic', side_effect=lambda: self.now),
                   mock.patch('player_hop.time.sleep', side_effect=self.sleep)]
        for patch in patches:
            patch.__enter__()
            self.addCleanup(patch.__exit__, None, None, None)

    def sleep(self, seconds):
        self.now += seconds

    def test_ready_on_nth_poll_returns_without_fixed_sleep(self):
        m = FakeMcp(loaded_after=3)
        restore = player_hop.bring_player(m, (160, 64, 0), (160, 64, 0))
        self.assertEqual(list(m.probes.values()), [3])
        self.assertEqual(self.now, 0.5)
        self.assertEqual(len(m.teleports()), 1)
        restore()
        self.assertEqual(len(m.teleports()), 2)
        self.assertIn('player hop', self.output.getvalue())
        self.assertIn('player restore', self.output.getvalue())

    def test_never_loaded_times_out_before_writes_and_restores(self):
        m = FakeMcp(loaded_after=None)
        with self.assertRaisesRegex(RuntimeError, 'Timed out.*loaded chunks'):
            McpWriter(m)(writes())
        self.assertEqual(self.now, 30)
        self.assertEqual(len(m.teleports()), 2)
        self.assertNotIn('block_fill_batch', [name for name, _ in m.calls])

    def test_verifies_every_chunk_including_middle_and_negative_boundaries(self):
        m = FakeMcp()
        restore = player_hop.bring_player(m, (-17, 64, -1), (48, 65, 16), reach=0)
        self.assertEqual({(x // 16, z // 16) for x, _y, z in m.probes},
                         {(x, z) for x in range(-2, 4) for z in range(-1, 2)})
        restore()

    def test_unrelated_probe_error_is_not_treated_as_unloaded(self):
        m = FakeMcp(error='wrong dimension')
        with self.assertRaisesRegex(RuntimeError, 'wrong dimension'):
            player_hop.bring_player(m, (160, 64, 0), (160, 64, 0))
        self.assertEqual(self.now, 0)
        self.assertEqual(len(m.teleports()), 2)

    def test_success_shaped_error_is_not_accepted_as_loaded(self):
        m = FakeMcp()
        text = m.text
        m.text = lambda name, args: 'Error: invalid position' if name == 'block_get_state' else text(name, args)
        with self.assertRaisesRegex(RuntimeError, 'Cannot verify loaded chunk'):
            McpWriter(m)(writes())
        self.assertEqual(len(m.teleports()), 2)

    def test_within_reach_still_does_no_hop(self):
        m = FakeMcp(near=True)
        self.assertIsNone(player_hop.bring_player(m, (160, 64, 0), (160, 64, 0)))
        self.assertEqual(m.teleports(), [])
        self.assertNotIn('player_set_gamemode', [name for name, _ in m.calls])

    def test_two_writers_and_road_label_followup_share_command_hop(self):
        from step_log import script_run
        from road_labels import _make_hop
        m = FakeMcp()
        with tempfile.TemporaryDirectory() as root:
            with script_run('fixture.py', [], root=root):
                McpWriter(m)(writes())
                McpWriter(m)(writes(176))
                restore = _make_hop(m)((176, 64, 0), (176, 64, 0), 'fixture labels')
                restore()
                self.assertEqual(len(m.teleports()), 1)
        self.assertEqual(len(m.teleports()), 2)
        self.assertEqual([name for name, _ in m.calls].count('player_get_info'), 1)
        self.assertEqual(self.output.getvalue().count('timing start: player restore'), 1)
        self.assertTrue(any('put you back' in args.lower()
                            for name, args in m.calls if name == 'tell'))

    def test_nested_scope_restores_only_at_outer_exit_and_exactly(self):
        m = FakeMcp()
        with player_hop.player_hop_session():
            with player_hop.player_hop_session():
                McpWriter(m)(writes())
            self.assertEqual(len(m.teleports()), 1)
        restored = m.teleports()[-1]
        self.assertEqual(restored['position'], {'x': 1.25, 'y': 65.5, 'z': -2.75})
        yaw, pitch = math.radians(123.5), math.radians(-17.25)
        self.assertEqual(restored['facing'], {
            'x': 1.25 - math.sin(yaw) * math.cos(pitch) * 10,
            'y': 65.5 + 1.62 - math.sin(pitch) * 10,
            'z': -2.75 + math.cos(yaw) * math.cos(pitch) * 10})
        modes = [args['gamemode'] for name, args in m.calls if name == 'player_set_gamemode']
        self.assertEqual(modes, ['spectator', 'creative'])

    def test_second_batch_failure_restores_once_and_resets_scope(self):
        m = FakeMcp()
        with self.assertRaisesRegex(RuntimeError, 'connection lost'):
            with player_hop.player_hop_session():
                McpWriter(m)(writes())
                m.error = 'connection lost'
                McpWriter(m)(writes(176))
        self.assertEqual(len(m.teleports()), 2)
        self.assertEqual([name for name, _ in m.calls].count('block_fill_batch'), 1)
        fresh = FakeMcp()
        McpWriter(fresh)(writes())
        self.assertEqual(len(fresh.teleports()), 2)

    def test_fill_failure_still_restores(self):
        m = FakeMcp()
        text = m.text
        def fail_fill(name, args):
            if name == 'block_fill_batch':
                raise RuntimeError('fill failed')
            return text(name, args)
        m.text = fail_fill
        with self.assertRaisesRegex(RuntimeError, 'fill failed'):
            with player_hop.player_hop_session():
                McpWriter(m)(writes())
        self.assertEqual(len(m.teleports()), 2)


class TestApplyHop(LiveApplyCase):
    def test_direct_apply_readback_retry_shares_one_hop(self):
        from site_kit import Plan
        m = FakeMcp()
        plan = Plan('retry_hop')
        plan.set(160, 64, 0, 'stone')
        original = FakePaced.text
        dropped = []

        def text(client, name, args):
            if name in ('player_get_info', 'block_get_state'):
                return m.text(name, args)
            result = original(client, name, args)
            if name == 'block_fill_batch' and not dropped:
                dropped.append(True)
                self.blocks.write((160, 64, 0), 'minecraft:air')
            return result

        with mock.patch('site_kit._bring_player', player_hop.bring_player), \
                mock.patch.object(FakePaced, 'text', text), \
                mock.patch('mc_player.move_player', side_effect=lambda **kw: m.call('entity_teleport', kw)), \
                mock.patch('mc_player.restore_player', side_effect=lambda **kw: m.call('entity_teleport', kw)), \
                redirect_stdout(io.StringIO()):
            report = self.run_apply(plan, readback_retries=1)
        self.assertEqual(report['mismatches'], 0)
        self.assertEqual(report['readback_retries'], [{'attempt': 1, 'positions': 1}])
        self.assertEqual(len(m.teleports()), 2)
        self.assertEqual(FakePaced.fills_done, 2)


if __name__ == '__main__':
    unittest.main()
