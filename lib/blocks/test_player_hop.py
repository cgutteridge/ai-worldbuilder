"""Synthetic chunk-readiness and command-scoped player restoration checks."""
import io
import math
import re
import tempfile
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest import mock

import player_hop
from journal_testkit import FakePaced, LiveApplyCase
from site_kit import McpWriter


class FakeMcp:
    def __init__(self, *, loaded_after=1, near=False, error=None, batch_supported=True, interval=0,
                 state_reply='id: minecraft:air\nlightLevel: 15'):
        self.calls = []
        self.probes = {}
        self.loaded_after = loaded_after
        self.at = (160, 65.5, -2.75) if near else (1.25, 65.5, -2.75)
        self.leave_after = {}  # tool name -> times another session takes the player away after it
        self.landed = []       # writes sent while the player was over the build
        self.error = error
        self.batch_supported = batch_supported
        self.interval = interval
        self.unloaded = set()
        self.state_reply = state_reply

    def tell(self, message):
        self.calls.append(('tell', message))

    def call(self, name, args):
        self.calls.append((name, args))
        if name == 'entity_teleport':
            self.at = tuple(args['position'][k] for k in 'xyz')
        self.wrote(name, args)
        return {'content': [{'text': 'ok'}]}

    def wrote(self, name, args):
        """Record a write that took effect, then move the player away if the test asks."""
        if name.startswith('block_') and name != 'block_get_state' and self.at[0] > 100:
            self.landed.append((name, args))
        if self.leave_after.get(name):
            self.leave_after[name] -= 1
            self.at = (-900.0, 70.0, 900.0)

    def text(self, name, args):
        player_hop.time.sleep(self.interval)
        self.calls.append((name, args))
        if name == 'command_execute':
            if not self.batch_supported:
                raise RuntimeError("Tool 'command_execute' is not registered")
            if self.error:
                raise RuntimeError(self.error)
            positions = [tuple(map(int, pos)) for pos in re.findall(
                r'if loaded (-?\d+) (-?\d+) (-?\d+)', args['command'])]
            self.assert_read_only(args['command'], positions)
            loaded = True
            for pos in positions:
                self.probes[pos] = self.probes.get(pos, 0) + 1
                if ((pos[0] // 16, pos[2] // 16) in self.unloaded
                        or self.loaded_after is None or self.probes[pos] < self.loaded_after):
                    loaded = False
            return 'successCount: 1' if loaded else 'successCount: 0\nerror: Test failed'
        if name == 'player_get_info':
            return (f'x: {self.at[0]}\ny: {self.at[1]}\nz: {self.at[2]}\n'
                    'yaw: 123.5\npitch: -17.25\ngameMode: creative')
        if name == 'block_get_state':
            pos = tuple(args['position'][k] for k in 'xyz')
            self.probes[pos] = self.probes.get(pos, 0) + 1
            if self.error:
                raise RuntimeError(self.error)
            if self.loaded_after is None or self.probes[pos] < self.loaded_after:
                raise RuntimeError('Block position not loaded')
            return self.state_reply
        self.wrote(name, args)
        return 'filled'

    @staticmethod
    def assert_read_only(command, positions):
        expected = 'execute in minecraft:overworld' + ''.join(
            f' if loaded {x} {y} {z}' for x, y, z in positions)
        if not positions or command != expected:
            raise AssertionError(f'not a pure loaded check: {command}')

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

    def test_loaded_full_cell_with_realistic_pacing_uses_one_check(self):
        m = FakeMcp(interval=1.1)
        batch = writes(256)
        batch.cells = {(x, 64, z): 'minecraft:stone'
                       for x in range(256, 384) for z in range(128)}
        with player_hop.player_hop_session():
            writer = McpWriter(m)
            writer(batch)
            writer(batch)
        checks = [args['command'] for name, args in m.calls if name == 'command_execute']
        self.assertEqual(len(checks), 1)
        self.assertEqual(len(m.probes), 64)
        self.assertEqual(set(m.probes.values()), {1})
        self.assertNotIn('block_get_state', [name for name, _args in m.calls])
        self.assertLess(self.now, 10)
        self.assertEqual(len(m.teleports()), 2)

    def test_sparse_writer_skips_irrelevant_bounding_box_chunks(self):
        m = FakeMcp(interval=1.1)
        batch = writes()
        batch.cells[(336, 64, 176)] = 'minecraft:stone'
        McpWriter(m)(batch)
        self.assertEqual(set(m.probes), {(160, 64, 0), (336, 64, 176)})

    def test_unloaded_interior_chunk_blocks_full_cell_write(self):
        m = FakeMcp(interval=1.1)
        m.unloaded.add((19, 3))
        batch = writes()
        batch.cells = {(x, 64, z): 'minecraft:stone'
                       for x in range(256, 384) for z in range(128)}
        with self.assertRaisesRegex(RuntimeError, 'Timed out.*64 pending'):
            McpWriter(m)(batch)
        self.assertNotIn('block_fill_batch', [name for name, _args in m.calls])
        self.assertEqual(len(m.teleports()), 2)

    def test_large_check_batches_have_a_bounded_command_size(self):
        m = FakeMcp(interval=1.1)
        player_hop._wait_for_chunks(m, (0, 64, 0), (255, 64, 255))
        checks = [args['command'] for name, args in m.calls if name == 'command_execute']
        self.assertEqual(len(checks), 4)
        self.assertEqual(len(m.probes), 256)
        self.assertTrue(all(command.count('if loaded') <= 64 for command in checks))
        self.assertLess(self.now, 6)

    def test_missing_optional_command_tool_falls_back_without_false_cell_timeout(self):
        m = FakeMcp(interval=1.1, batch_supported=False)
        with player_hop.player_hop_session():
            restore = player_hop.bring_player(m, (256, 64, 0), (383, 64, 127))
            restore()
            restore = player_hop.bring_player(m, (256, 64, 0), (383, 64, 127))
            restore()
        self.assertEqual(len(m.probes), 64)
        self.assertEqual(set(m.probes.values()), {1})
        self.assertEqual([name for name, _args in m.calls].count('command_execute'), 1)
        self.assertGreater(self.now, 64 * 1.1)
        self.assertEqual(len(m.teleports()), 2)

    def test_fallback_accepts_the_servers_quoted_id(self):
        m = FakeMcp(batch_supported=False, state_reply='lightLevel: 7\nid: "minecraft:yellow_wool"')
        restore = player_hop.bring_player(m, (160, 64, 0), (160, 64, 0))
        self.assertEqual(list(m.probes.values()), [1])
        restore()
        self.assertEqual(len(m.teleports()), 2)

    def test_fallback_not_loaded_text_reply_is_not_ready(self):
        m = FakeMcp(interval=1.1, batch_supported=False, state_reply='Block position not loaded')
        with self.assertRaisesRegex(RuntimeError, 'Timed out.*0/1 loaded'):
            player_hop.bring_player(m, (160, 64, 0), (160, 64, 0))
        self.assertEqual(len(m.teleports()), 2)

    def test_fallback_unrecognised_reply_still_fails_loudly(self):
        m = FakeMcp(batch_supported=False, state_reply='something else entirely')
        with self.assertRaisesRegex(RuntimeError, 'Cannot verify loaded chunk'):
            player_hop.bring_player(m, (160, 64, 0), (160, 64, 0))

    def test_fallback_unloaded_chunk_still_times_out_without_writes(self):
        m = FakeMcp(interval=1.1, batch_supported=False, loaded_after=None)
        with self.assertRaisesRegex(RuntimeError, 'Timed out.*0/1 loaded'):
            McpWriter(m)(writes())
        self.assertNotIn('block_fill_batch', [name for name, _args in m.calls])
        self.assertEqual(len(m.teleports()), 2)

    def test_unrelated_probe_error_is_not_treated_as_unloaded(self):
        m = FakeMcp(error='wrong dimension')
        with self.assertRaisesRegex(RuntimeError, 'wrong dimension'):
            player_hop.bring_player(m, (160, 64, 0), (160, 64, 0))
        self.assertEqual(self.now, 0)
        self.assertEqual(len(m.teleports()), 2)

    def test_success_shaped_error_is_not_accepted_as_loaded(self):
        m = FakeMcp()
        text = m.text
        m.text = lambda name, args: 'successCount: 0\nerror: invalid position' if name == 'command_execute' else text(name, args)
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

    # A fill into unloaded chunks reports success and changes nothing (task 735).
    def test_fill_is_sent_again_when_the_player_was_taken_away(self):
        m = FakeMcp()
        # Taken away while the chunks are being checked, before the fill goes out.
        m.leave_after = {'command_execute': 1}
        text = m.text

        def checked(name, args):
            reply = text(name, args)
            if name == 'command_execute':
                m.wrote(name, args)
            return reply
        m.text = checked
        McpWriter(m)(writes())
        self.assertEqual([name for name, _ in m.calls].count('block_fill_batch'), 2)
        self.assertEqual([name for name, _ in m.landed], ['block_fill_batch'])
        self.assertEqual(m.at, (1.25, 65.5, -2.75))   # where they were before the apply

    def test_only_the_interrupted_slab_group_is_placed_again(self):
        from site_kit import SLAB_CHECK_EVERY
        m = FakeMcp()
        m.leave_after = {'block_set_state': 1}
        w = writes()
        w.cells = {(150, 64, z): 'minecraft:brick_slab[type=bottom,waterlogged=false]'
                   for z in range(SLAB_CHECK_EVERY + 5)}
        McpWriter(m)(w)
        placed = {args['position']['z'] for name, args in m.landed if name == 'block_set_state'}
        self.assertEqual(placed, set(range(SLAB_CHECK_EVERY + 5)))
        self.assertEqual([name for name, _ in m.calls].count('block_set_state'),
                         2 * SLAB_CHECK_EVERY + 5)
        self.assertEqual([name for name, _ in m.calls].count('block_fill_batch'), 1)

    def test_nearby_player_taken_away_is_brought_back_then_restored(self):
        m = FakeMcp(near=True)
        m.leave_after = {'block_fill_batch': 1}
        McpWriter(m)(writes())
        self.assertEqual(len(m.landed), 2)
        self.assertEqual(m.at, (-900.0, 70.0, 900.0))   # back where the other move put them

    def test_session_moves_a_departed_player_again_and_keeps_the_first_restore(self):
        m = FakeMcp()
        with player_hop.player_hop_session():
            McpWriter(m)(writes())
            m.at = (-900.0, 70.0, 900.0)
            McpWriter(m)(writes(176))
            self.assertEqual(len(m.landed), 2)
        self.assertEqual(m.at, (1.25, 65.5, -2.75))

    def test_player_who_keeps_leaving_stops_the_write_and_is_restored(self):
        m = FakeMcp()
        m.leave_after = {'block_fill_batch': 99}
        with self.assertRaisesRegex(RuntimeError, 'moved away from the build'):
            McpWriter(m)(writes())
        self.assertEqual([name for name, _ in m.calls].count('block_fill_batch'), 4)
        self.assertEqual(m.at, (1.25, 65.5, -2.75))

    # Pull-backs are capped per journal entry, not only per write step (task 741).
    def slab_writes(self, groups, seq=None):
        from site_kit import SLAB_CHECK_EVERY
        w = writes()
        w.seq = seq
        w.cells = {(150, 64, z): 'minecraft:brick_slab[type=bottom,waterlogged=false]'
                   for z in range(SLAB_CHECK_EVERY * groups)}
        return w

    def leave_once_per_slab_group(self, m):
        from site_kit import SLAB_CHECK_EVERY
        call, seen = m.call, set()

        def flying(name, args):
            reply = call(name, args)
            if name == 'block_set_state':
                z = args['position']['z']
                if z % SLAB_CHECK_EVERY == 0 and z not in seen:
                    seen.add(z)
                    m.at = (-900.0, 70.0, 900.0)
            return reply
        m.call = flying
        return seen

    def test_pull_backs_are_capped_for_the_whole_apply(self):
        from site_kit import PULL_BACKS_PER_APPLY
        m = FakeMcp()
        left = self.leave_once_per_slab_group(m)
        with self.assertRaisesRegex(RuntimeError, f'after {PULL_BACKS_PER_APPLY} pull-backs'):
            McpWriter(m)(self.slab_writes(PULL_BACKS_PER_APPLY + 3))
        self.assertEqual(len(left), PULL_BACKS_PER_APPLY + 1)
        # first hop, each pull-back, final restore
        self.assertEqual(len(m.teleports()), PULL_BACKS_PER_APPLY + 2)
        self.assertEqual(m.at, (1.25, 65.5, -2.75))

    def test_pull_back_count_spans_retries_of_one_entry_only(self):
        from site_kit import PULL_BACKS_PER_APPLY
        m = FakeMcp()
        writer = McpWriter(m)
        self.leave_once_per_slab_group(m)
        writer(self.slab_writes(PULL_BACKS_PER_APPLY, seq=7))
        m.leave_after = {'block_fill_batch': 1}
        with self.assertRaisesRegex(RuntimeError, 'pull-backs'):
            writer(SimpleNamespace(**{**vars(writes()), 'seq': 7}))   # a readback retry
        m.leave_after = {'block_fill_batch': 1}
        writer(SimpleNamespace(**{**vars(writes()), 'seq': 8}))       # the next entry

    def test_repeat_checks_chunks_again_when_the_player_is_already_back(self):
        m = FakeMcp()
        with mock.patch('site_kit._player_displaced', side_effect=[True, False]):
            McpWriter(m)(writes())
        names = [name for name, _ in m.calls]
        self.assertEqual(names.count('command_execute'), 2)
        self.assertEqual(names.count('block_fill_batch'), 2)

    def leave_before_first(self, m, tool, failure):
        """The player leaves as the first ``tool`` call goes out, and that call fails."""
        call, done = m.call, []

        def unloaded(name, args):
            if name == tool and not done:
                done.append(True)
                m.calls.append((name, args))
                m.at = (-900.0, 70.0, 900.0)
                return failure()
            return call(name, args)
        m.call = unloaded

    def test_sign_and_block_data_errors_on_unloaded_chunks_are_repeated(self):
        def refuse():
            raise RuntimeError('That position is not loaded')

        for field, value in (('signs', (((160, 64, 0), ['a'], 'black', False),)),
                             ('block_nbt', (((160, 64, 0), '{}'),))):
            with self.subTest(field):
                m = FakeMcp()
                self.leave_before_first(m, 'block_entity_set_nbt', refuse)
                w = writes()
                setattr(w, field, value)
                McpWriter(m)(w)
                self.assertEqual([name for name, _ in m.landed],
                                 ['block_fill_batch', 'block_entity_set_nbt'])

    def test_slab_error_on_unloaded_chunk_is_repeated(self):
        m = FakeMcp()
        self.leave_before_first(m, 'block_set_state',
                                lambda: {'content': [{'text': 'Failed: position is not loaded'}]})
        McpWriter(m)(self.slab_writes(1))
        self.assertEqual(len([1 for name, _ in m.landed if name == 'block_set_state']),
                         len(self.slab_writes(1).cells))

    def test_write_error_with_the_player_present_is_not_repeated(self):
        m = FakeMcp()

        def refuse(name, args):
            if name == 'block_entity_set_nbt':
                m.calls.append((name, args))
                raise RuntimeError('bad nbt')
            return {'content': [{'text': 'ok'}]} if name != 'entity_teleport' else \
                FakeMcp.call(m, name, args)
        m.call = refuse
        w = writes()
        w.block_nbt = (((160, 64, 0), '{'),)
        with self.assertRaisesRegex(RuntimeError, '^bad nbt$'):
            McpWriter(m)(w)
        self.assertEqual([name for name, _ in m.calls].count('block_entity_set_nbt'), 1)

    def entity_writes(self):
        w = writes()
        w.entities = tuple(('minecraft:armor_stand', (160, 65, z), None) for z in (0, 1))
        return w

    def test_move_during_entity_summons_is_reported_without_summoning_again(self):
        m = FakeMcp()
        m.leave_after = {'entity_summon': 1}
        writer = McpWriter(m)
        writer(self.entity_writes())
        self.assertEqual([name for name, _ in m.calls].count('entity_summon'), 2)
        self.assertEqual(len(writer.warnings), 1)
        self.assertIn('moved away during 2 entity summons', writer.warnings[0])
        self.assertIn(writer.warnings[0], self.output.getvalue())
        quiet = McpWriter(FakeMcp())
        quiet(self.entity_writes())
        self.assertEqual(quiet.warnings, [])

    def test_summon_that_fails_after_a_move_says_the_player_left(self):
        m = FakeMcp()
        text = m.text

        def summon(name, args):
            if name == 'entity_summon':
                m.at = (-900.0, 70.0, 900.0)
                raise RuntimeError('That position is not loaded')
            return text(name, args)
        m.text = summon
        with self.assertRaisesRegex(RuntimeError, r'during entity summons \(0 of 2 sent\)'):
            McpWriter(m)(self.entity_writes())


class TestApplyHop(LiveApplyCase):
    def test_direct_apply_readback_retry_shares_one_hop(self):
        from site_kit import Plan
        m = FakeMcp()
        plan = Plan('retry_hop')
        plan.set(160, 64, 0, 'stone')
        original = FakePaced.text
        dropped = []

        def text(client, name, args):
            if name in ('player_get_info', 'block_get_state', 'command_execute'):
                return m.text(name, args)
            result = original(client, name, args)
            if name == 'block_fill_batch' and not dropped:
                dropped.append(True)
                self.blocks.write((160, 64, 0), 'minecraft:air')
            return result

        def teleport(**kw):
            m.call('entity_teleport', {'position': dict(zip('xyz', kw['position']))})

        with mock.patch('site_kit._bring_player', player_hop.bring_player), \
                mock.patch('site_kit._player_displaced', player_hop.player_displaced), \
                mock.patch.object(FakePaced, 'text', text), \
                mock.patch('mc_player.move_player', side_effect=teleport), \
                mock.patch('mc_player.restore_player', side_effect=teleport), \
                redirect_stdout(io.StringIO()):
            report = self.run_apply(plan, readback_retries=1)
        self.assertEqual(report['mismatches'], 0)
        self.assertEqual(report['readback_retries'], [{'attempt': 1, 'positions': 1}])
        self.assertEqual(len(m.teleports()), 2)
        self.assertEqual(FakePaced.fills_done, 2)


if __name__ == '__main__':
    unittest.main()
