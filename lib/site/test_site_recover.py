"""site_kit.apply / undo on the cell journal, site_recover.py over in-flight journal entries, and the
fail-closed mask undo. Everything runs against FakePaced over MemoryBlocks and a tmp world root
(journal_testkit.LiveApplyCase): no Minecraft, no real site/ files, no lock claim, no world write."""
import io
import json
import os
import time
import unittest
from unittest import mock

import active_world
import mask_undo
import pass_mask as pm
import restore_structure_backup as rsb
import site_kit
import site_lock
import site_recover as sr
from cell_journal import Build, Ticket
from journal_testkit import AIR, FakePaced, LiveApplyCase, View
from nbt_testkit import BYTE, T, write_structure
from structure_nbt import structure_file_path

CELL = (48, -44)
X0, Z0 = 6150, -5600


def make_plan(name='p'):
    plan = site_kit.Plan(name)
    plan.fill((X0, 60, Z0), (X0 + 1, 60, Z0), 'minecraft:stone')
    plan.fill((X0, 61, Z0), (X0 + 1, 61, Z0), 'minecraft:oak_log')
    return plan


class Base(LiveApplyCase):
    def setUp(self):
        super().setUp()
        self.blocks.write((X0, 60, Z0), 'minecraft:dirt')
        self.blocks.flush()

    def entry(self, plan='p'):
        return self.entries(plan)[-1]

    def view(self, cell=CELL):
        return self.reg().cell(cell)

    def set_lock(self, owner='alice', age_min=0):
        hb = time.time() - age_min * 60
        site_lock.LOCK.write_text(json.dumps({'owner': owner, 'task': 't', 'claimed': hb, 'heartbeat': hb,
                                              'claimed_at': 'x', 'heartbeat_at': 'x'}))

    def ground(self):
        """Generated ground in CELL (trees and decor need it)."""
        g = site_kit.Plan('g')
        g.set(X0 + 5, 59, Z0, 'minecraft:grass_block')
        self.run_apply(g, stage='ground-layer', cell=CELL)


class TestApplyRecordsInTheJournal(Base):
    def test_begun_before_writes_landed_after(self):
        FakePaced.fill_reader = lambda: [e.status for e in self.entries('p')]
        rep = self.run_apply(make_plan())
        self.assertEqual(FakePaced.seen_at_fill, [['begun']] * len(FakePaced.seen_at_fill))
        self.assertTrue(FakePaced.seen_at_fill)
        e = self.entry()
        self.assertEqual((e.status, e.pass_, e.cell, e.owner), ('landed', 'feature', CELL, 'alice'))
        self.assertEqual(rep['mismatches'], 0)
        self.assertEqual(rep['journal_seq'], e.seq)
        self.assertEqual(json.loads((site_kit.OUT / 'p-result.json').read_text())['mismatches'], 0)

    def test_no_retired_records_are_written(self):
        self.run_apply(make_plan())
        names = {p.name for p in site_kit.OUT.iterdir()}
        self.assertEqual(names, {'p-result.json'})                        # no -cells/-planned/-backup json
        self.assertFalse((self.t / 'site' / 'cells').exists())            # no STAGES
        self.assertFalse((self.t / 'registry' / 'cells.json').exists())

    def test_clean_feature_apply_marks_the_feature_built(self):
        self.run_apply(make_plan())
        self.assertEqual([(f.id, f.status) for f in self.view().features], [('p', 'built')])

    def test_clean_ground_apply_sets_ground_generated(self):
        self.run_apply(make_plan(), stage='ground-layer', cell=CELL)
        self.assertEqual(self.view().ground, 'generated')

    def test_strict_mismatch_leaves_begun_and_points_at_site_recover(self):
        FakePaced.skip_fills = True
        with self.assertRaises(SystemExit) as ctx:
            self.run_apply(make_plan(), stage='ground-layer', cell=CELL, strict=True)
        msg = str(ctx.exception)
        self.assertIn('readback has 4 mismatches', msg)
        self.assertIn("left 'begun'", msg)
        self.assertIn('site_recover.py status', msg)
        self.assertEqual(self.entry().status, 'begun')
        self.assertEqual(self.view().ground, 'none')

    def test_summary_printed_before_finish_has_no_journal_status(self):
        with mock.patch('sys.stdout', new_callable=io.StringIO) as out:
            rep = self.run_apply(make_plan())
        self.assertIn('"journal_seq"', out.getvalue())
        self.assertNotIn('"journal_status"', out.getvalue())
        self.assertEqual(rep['journal_status'], 'landed')

    def test_entry_records_what_recovery_needs(self):
        FakePaced.abort_on_save = True
        with self.assertRaises(RuntimeError):
            self.run_apply(make_plan())
        e = self.entry()
        self.assertEqual(e.status, 'begun')
        self.assertEqual(e.owner, 'alice')
        self.assertEqual(e.meta['structure']['name'], 'worldbuilder:before_p')
        self.assertEqual(e.meta['structure']['from'], [X0 - 1, 60, Z0 - 1])
        self.assertTrue(e.ts)

    def test_abort_mid_apply_leaves_begun(self):
        FakePaced.fill_limit = 1
        with self.assertRaises(RuntimeError):
            self.run_apply(make_plan())
        self.assertEqual(self.entry().status, 'begun')
        self.assertEqual(self.view().in_flight[0].plan, 'p')

    def test_reapply_takes_a_fresh_structure_backup(self):
        self.run_apply(make_plan())
        self.blocks.write((X0, 60, Z0), 'minecraft:coal_block')
        FakePaced.abort_on_save = True
        with self.assertRaises(RuntimeError):
            self.run_apply(make_plan())
        name = self.entry().meta['structure']['name']
        self.assertNotEqual(name, 'worldbuilder:before_p')          # the first-time one is the original
        self.assertEqual(FakePaced.structures[name][(X0, 60, Z0)], 'minecraft:coal_block')

    def test_mismatch_without_strict_is_recorded(self):
        FakePaced.skip_fills = True
        self.run_apply(make_plan())
        self.assertEqual(self.entry().status, 'mismatched')
        self.assertEqual(self.view().features[0].status, 'in-progress')

    def test_apply_over_an_aborted_entry_is_refused(self):
        FakePaced.abort_on_save = True
        with self.assertRaises(RuntimeError):
            self.run_apply(make_plan())
        FakePaced.abort_on_save = False
        with self.assertRaises(SystemExit) as ctx:
            self.run_apply(make_plan('q'))
        self.assertIn('site_recover.py status', str(ctx.exception))
        # different block states must still be InFlight (not the ownership Clash wording)
        other = site_kit.Plan('bricks')
        for (x, y, z), _st in make_plan().cells.items():
            other.set(x, y, z, 'minecraft:bricks')
        with self.assertRaises(SystemExit) as ctx:
            self.run_apply(other)
        self.assertIn('site_recover.py status', str(ctx.exception))
        self.assertNotIn('belong to earlier builds', str(ctx.exception))

    def test_trees_before_ground_are_refused_loudly(self):
        with self.assertRaises(SystemExit) as ctx:
            self.run_apply(make_plan(), stage='trees', cell=CELL)
        self.assertIn('generated ground', str(ctx.exception))
        self.assertEqual(self.entries(), ())

    def test_clash_report_comes_from_journal_ownership(self):
        self.run_apply(make_plan('house'))
        other = site_kit.Plan('shed')
        other.set(X0, 60, Z0, 'minecraft:bricks')
        with self.assertRaises(SystemExit) as ctx:
            self.run_apply(other, dry=True)
        self.assertIn('1 cells belong to earlier builds', str(ctx.exception))
        clashes = json.loads((site_kit.OUT / 'shed-clashes.json').read_text())
        self.assertEqual(list(clashes.values()), [['house', 'minecraft:stone', 'minecraft:bricks']])
        self.run_apply(other, modifies=('house',))                        # modifies lifts the clash

    def test_signs_and_entities_are_written_and_journalled(self):
        plan = make_plan()
        plan.sign((X0, 62, Z0), ['Hi'])
        plan.entity('minecraft:armor_stand', (X0, 62, Z0))
        self.run_apply(plan)
        self.assertIn('block_entity_set_nbt', FakePaced.calls)
        self.assertIn('entity_summon', FakePaced.calls)
        self.assertEqual(set(self.reg().recorded('p')), set(plan.cells))
        begin = next(l for l in (self.t / 'registry' / 'journal.jsonl').read_text().splitlines()
                     if '"op": "begin"' in l or '"op":"begin"' in l)
        import json as _json
        line = _json.loads(begin)
        self.assertEqual(line['signs'][0][1][0], 'Hi')
        self.assertEqual(line['entities'][0][0], 'minecraft:armor_stand')

    def test_unknown_stage_is_refused(self):
        with self.assertRaises(ValueError):
            self.run_apply(make_plan(), stage='above-ground-strip')

    def test_dry_run_writes_no_journal(self):
        self.run_apply(make_plan(), dry=True)
        self.assertFalse((self.t / 'registry' / 'journal.jsonl').exists())

class TestMasks(Base):
    def setUp(self):
        super().setUp()
        self.ground()

    def test_mask_failure_stays_recoverable_and_recovery_publishes_mask(self):
        plan = make_plan()
        mask = pm.build_mask('trees', CELL, plan.name, plan.cells, lambda p: True)
        with mock.patch.object(pm, 'write_mask', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                self.run_apply(plan, stage='trees', cell=CELL, mask=mask, meta={'crowns': 1})
        e = self.entry()
        self.assertEqual(e.status, 'begun')
        self.assertEqual(e.meta['crowns'], 1)
        writer = pm.write_mask
        with mock.patch.object(pm, 'write_mask', side_effect=lambda m: writer(m, self.t / 'masks')):
            result = sr.recover(CELL, apply=True, flush=lambda: None,
                                world_factory=lambda: View(self.blocks))
        self.assertEqual(result['action'], 'applied')
        self.assertEqual(self.entry().status, 'landed')
        self.assertTrue(self.view().trees)
        self.assertTrue((self.t / 'masks' / 'trees-48_-44.mask.json').exists())

    def test_masked_pass_publishes_the_mask_and_lands(self):
        plan = make_plan()
        placements = {p: b.removeprefix('minecraft:') for p, b in plan.cells.items()}
        mask = pm.build_mask('trees', CELL, plan.name, placements, lambda p: True)
        writer = pm.write_mask
        with mock.patch.object(pm, 'write_mask', side_effect=lambda m: writer(m, self.t / 'masks')):
            self.run_apply(plan, stage='trees', cell=CELL, mask=mask)
        e = self.entry()
        self.assertEqual(e.status, 'landed')
        self.assertEqual(self.reg().entries()[-1].meta['structure']['name'], 'worldbuilder:before_p')
        self.assertTrue((self.t / 'masks' / 'trees-48_-44.mask.json').exists())

    def test_masked_mismatch_does_not_publish_mask_or_finish(self):
        plan = make_plan()
        mask = pm.build_mask('trees', CELL, plan.name, plan.cells, lambda p: True)
        FakePaced.skip_fills = True
        with mock.patch.object(pm, 'write_mask') as publish:
            with self.assertRaises(SystemExit):
                self.run_apply(plan, stage='trees', cell=CELL, mask=mask)
        publish.assert_not_called()
        self.assertEqual(self.entry().status, 'begun')


class Aborted(Base):
    """A trees apply that died after (some of) its writes, plus a lock that has gone stale."""

    def solid(self):
        """Non-air blocks: a restore writes air explicitly where the fake map had no entry."""
        return {p: s for p, s in self.blocks._blocks.items() if s != AIR}

    def abort(self, **kw):
        FakePaced.fills_done = 0
        for k, v in kw.items():
            setattr(FakePaced, k, v)
        with self.assertRaises(RuntimeError):
            self.run_apply(make_plan(), stage='trees', cell=CELL)
        FakePaced.fill_limit, FakePaced.abort_on_save = None, False

    def recover(self, **kw):
        return sr.recover(CELL, apply=kw.pop('apply', True), flush=lambda: None,
                          world_factory=lambda: View(self.blocks), **kw)

    def restorer(self, record=None):
        def restore(struct, positions):
            if record is not None:
                record.append((struct['name'], struct['from']))
            return rsb.restore_positions(struct, positions, m=FakePaced())
        return restore

    def forget_backups(self, root, block_nbt=None):
        """The game restarts: each template survives only as the file the save mod wrote under ``root``.

        @param block_nbt: ``{absolute pos: {name: T}}`` block entity data to store in the files
        """
        for name, blocks in FakePaced.structures.items():
            meta = next(e.meta['structure'] for e in self.entries()
                        if e.meta.get('structure', {}).get('name') == name)
            lo, hi = meta['from'], meta['to']
            size = tuple(hi[i] - lo[i] + 1 for i in range(3))
            box = [(x, y, z) for x in range(size[0]) for y in range(size[1]) for z in range(size[2])]
            states = [blocks.get(tuple(lo[i] + p[i] for i in range(3)), AIR) for p in box]
            palette = sorted(set(states))
            path = structure_file_path(root, name)
            path.parent.mkdir(parents=True, exist_ok=True)
            write_structure(path, size=size, palette=palette,
                            blocks={p: palette.index(s) for p, s in zip(box, states)},
                            block_nbt={tuple(p[i] - lo[i] for i in range(3)): v
                                       for p, v in (block_nbt or {}).items()})
        FakePaced.structures.clear()
        p = mock.patch.object(active_world, 'save_path', lambda required=True: root)
        p.start()
        self.addCleanup(p.stop)


class TestNothingLanded(Aborted):
    """A begun ghost-ground entry with no structure backup (no real ground in the cell)."""

    def begun_without_backup(self, landed=0):
        """A begun ghost-ground entry (no structure backup) whose writes put ``landed`` of its blocks down."""
        from cell_journal import Mismatch
        gx = X0 + 40
        cells = {(gx + i, 40, Z0): 'minecraft:stone' for i in range(4)}
        build = Build('ghost_48_m44_ground', 'ghost-ground', cells, modifies=('ghost_48_m44_ground',),
                      strict=True, cell=CELL)

        def partial(writes):
            for pos in list(writes.cells)[:landed]:
                self.blocks.write(pos, 'minecraft:stone')
            self.blocks.flush()
        with self.assertRaises(Mismatch):
            import cell_registry
            cell_registry.open_registry(blocks=self.blocks, ghosts=None).change(build, partial)
        e = self.entry('ghost_48_m44_ground')
        self.assertEqual(e.status, 'begun')
        self.assertFalse(e.meta.get('structure'))
        return e

    def test_nothing_landed_without_backup_asks_then_closes_on_confirmation(self):
        self.begun_without_backup()
        self.set_lock('alice', age_min=200)
        dry = self.recover(apply=False, restorer=lambda s, p: self.fail('must not load'))
        self.assertEqual(dry['action'], 'would-nothing-landed')
        self.assertIn('OWNER_QUESTION', ' '.join(dry['detail']))
        self.assertIn('--confirm-nothing-landed', ' '.join(dry['detail']))
        unconfirmed = self.recover(apply=True, restorer=lambda s, p: self.fail('must not load'))
        self.assertEqual(unconfirmed['action'], 'unsure')
        self.assertEqual(self.entry('ghost_48_m44_ground').status, 'begun')
        self.assertTrue(site_lock.LOCK.exists())
        before = dict(self.blocks._blocks)
        res = self.recover(apply=True, confirm_nothing_landed=True, restorer=lambda s, p: self.fail('must not load'))
        self.assertEqual(res['action'], 'nothing-landed')
        e = self.entry('ghost_48_m44_ground')
        self.assertEqual(e.status, 'abandoned')
        last = json.loads((self.t / 'registry' / 'journal.jsonl').read_text().splitlines()[-1])
        self.assertEqual((last['op'], last['status']), ('finish', 'abandoned'))
        self.assertTrue(json.loads(last['reason'])['nothing_landed'])
        self.assertEqual(dict(self.blocks._blocks), before)          # no block written or restored
        self.assertFalse(site_lock.LOCK.exists())
        self.assertEqual(sr.status()['in_flight'], [])
        import cell_gaps as gaps
        self.assertEqual(gaps.cell_gaps(CELL, features=False)['in_flight'], [])

    def test_partly_landed_without_backup_stays_unsure_even_when_confirmed(self):
        self.begun_without_backup(landed=1)
        res = self.recover(apply=True, confirm_nothing_landed=True, restorer=lambda s, p: self.fail('must not load'))
        self.assertEqual(res['action'], 'unsure')
        self.assertEqual(self.entry('ghost_48_m44_ground').status, 'begun')

    def test_unloaded_chunks_do_not_show_nothing_landed(self):
        self.begun_without_backup()
        self.blocks.default = None                       # every unwritten position now reads as unknown
        for kw in ({'apply': False}, {'apply': True, 'confirm_nothing_landed': True}):
            res = sr.recover(CELL, flush=lambda: None, world_factory=lambda: self.blocks, **kw)   # raw store: None stays None
            self.assertEqual(res['action'], 'unsure')
            self.assertIn('not loaded', ' '.join(res['detail']))
        self.assertEqual(self.entry('ghost_48_m44_ground').status, 'begun')

    def test_nothing_landed_names_the_read_back_cause(self):
        self.begun_without_backup()
        res = self.recover(apply=False)
        self.assertIn('loaded chunks', ' '.join(res['detail']))
        self.assertIn('writes did not reach', ' '.join(res['detail']))


class TestRecover(Aborted):
    def setUp(self):
        super().setUp()
        self.ground()

    def test_world_matches_plan_lands_the_entry_and_releases_stale_lock(self):
        self.abort(abort_on_save=True)                   # all fills landed, died before the readback
        self.set_lock('alice', age_min=200)
        res = self.recover()
        self.assertEqual(res['action'], 'applied')
        self.assertEqual(self.entry().status, 'landed')
        self.assertTrue(self.view().trees)
        self.assertFalse(site_lock.LOCK.exists())

    def test_world_differs_restores_recorded_structure_and_rolls_back(self):
        before = self.solid()
        self.abort(fill_limit=1)                         # first box written, second never
        self.assertNotEqual(self.solid(), before)
        name = self.entry().meta['structure']['name']
        self.set_lock('alice', age_min=200)
        loaded = []
        res = self.recover(restorer=self.restorer(loaded))
        self.assertEqual(res['action'], 'rolled-back')
        self.assertEqual(loaded, [(name, [X0 - 1, 60, Z0 - 1])])
        self.assertEqual(self.solid(), before)
        self.assertEqual(self.entry().status, 'abandoned')
        self.assertEqual(self.reg().owned(make_plan().cells), {})            # rolled back: owns nothing
        self.assertFalse(site_lock.LOCK.exists())
        self.assertEqual([r['plan'] for r in sr.status()['rolled_back']], ['p'])

    def test_backup_the_game_forgot_is_restored_from_its_file(self):
        before = self.solid()
        self.abort(fill_limit=1)
        self.forget_backups(self.t / 'save', block_nbt={(X0, 60, Z0): {'is_waxed': T(BYTE, 1)}})
        self.set_lock('alice', age_min=200)
        sent = []
        real_call = FakePaced.call

        def call(client, name, args):
            sent.append((name, args.get('position'), args.get('nbt')))
            return real_call(client, name, args)

        with mock.patch.object(FakePaced, 'call', call):
            res = sr.recover(CELL, apply=True, flush=lambda: None, world_factory=lambda: View(self.blocks))
        self.assertEqual(res['action'], 'rolled-back', res['detail'])
        self.assertEqual(self.solid(), before)
        self.assertNotIn('structure_load_to_world', FakePaced.calls)
        self.assertEqual([(p, n) for name, p, n in sent if name == 'block_entity_set_nbt'],
                         [({'x': X0, 'y': 60, 'z': Z0}, '{"is_waxed":1b}')])

    def test_restore_that_does_not_read_back_keeps_the_entry_in_flight(self):
        self.abort(fill_limit=1)
        self.set_lock('alice', age_min=200)
        FakePaced.skip_fills = True                      # e.g. unloaded chunks: fills do nothing
        with mock.patch.object(site_lock, 'replace', wraps=site_lock.replace) as replace:
            res = self.recover()
        self.assertEqual(res['action'], 'failed')
        self.assertIn('did not read back', res['detail'][-1])
        self.assertEqual(self.entry().status, 'begun')
        self.assertEqual(site_lock.read()['owner'], 'alice')
        replace.assert_called_once()

    def test_missing_backup_file_fails_and_writes_nothing(self):
        self.abort(fill_limit=1)
        self.forget_backups(self.t / 'save')
        for f in (self.t / 'save').rglob('*.nbt'):
            f.unlink()
        self.set_lock('alice', age_min=200)
        broken = dict(self.blocks._blocks)
        res = self.recover()
        self.assertEqual(res['action'], 'failed')
        self.assertEqual(dict(self.blocks._blocks), broken)
        self.assertEqual(self.entry().status, 'begun')

    def test_lost_claim_race_does_not_restore_over_the_new_owner(self):
        self.abort(fill_limit=1)
        self.set_lock('alice', age_min=200)
        real_claim = site_lock.claim

        def lose_race(_owner, _task):
            real_claim('bob', 'new build')
            raise SystemExit('Held by bob')

        with mock.patch.object(site_lock, 'claim', side_effect=lose_race):
            res = self.recover(restorer=lambda s, p: self.fail('must not restore'))

        self.assertEqual(res['action'], 'failed')
        self.assertIn('current lock left untouched', ' '.join(res['detail']))
        self.assertEqual(site_lock.read()['owner'], 'bob')
        self.assertEqual(self.entry().status, 'begun')

    def test_wrong_open_world_is_refused_before_any_write(self):
        self.abort(fill_limit=1)
        self.set_lock('alice', age_min=200)
        with mock.patch.object(site_kit, 'ensure_region_matches_open_world',
                               side_effect=SystemExit('wrong world')):
            res = self.recover(restorer=lambda s, p: self.fail('must not write'))
        self.assertEqual(res['action'], 'failed')
        self.assertEqual(self.entry().status, 'begun')

    def test_restore_refuses_a_position_outside_the_backup(self):
        self.run_apply(make_plan(), stage='trees', cell=CELL)
        meta = self.entry().meta['structure']
        with self.assertRaisesRegex(SystemExit, 'does not cover'):
            rsb.restore_positions(meta, [(X0 + 500, 60, Z0)], m=FakePaced())

    def test_rolled_back_is_not_done_and_reappears(self):
        import cell_gaps as gaps
        self.abort(fill_limit=1)
        self.set_lock('alice', age_min=200)
        self.recover(restorer=self.restorer())
        self.assertIn('trees', gaps.cell_gaps(CELL, features=False)['layers'])
        self.assertEqual(gaps.cell_gaps(CELL, features=False)['in_flight'], [])

    def test_in_flight_is_listed_by_cell_gaps(self):
        import cell_gaps as gaps
        self.abort(fill_limit=1)
        self.assertEqual(gaps.cell_gaps(CELL, features=False)['in_flight'], ['in-flight: p'])

    def test_dry_run_changes_nothing(self):
        self.abort(fill_limit=1)
        self.set_lock('alice', age_min=200)
        res = self.recover(apply=False, restorer=lambda s, p: self.fail('must not load'))
        self.assertEqual(res['action'], 'would-rolled-back')
        self.assertEqual(self.entry().status, 'begun')
        self.assertTrue(site_lock.LOCK.exists())

    def test_fresh_lock_is_never_taken_over(self):
        self.abort(fill_limit=1)
        for owner in ('alice', 'bob'):
            self.set_lock(owner, age_min=5)
            before = site_lock.LOCK.read_text()
            res = self.recover(restorer=lambda s, p: self.fail('must not load'))
            self.assertEqual(res['action'], 'unsure')
            self.assertEqual(site_lock.LOCK.read_text(), before)
            self.assertEqual(self.entry().status, 'begun')

    def test_recovery_inside_own_lock_runner_refuses_before_registry_or_world_access(self):
        self.abort(fill_limit=1)
        self.set_lock('alice')
        before_lock = site_lock.LOCK.read_bytes()
        before_journal = (self.t / 'registry' / 'journal.jsonl').read_bytes()
        before_blocks = dict(self.blocks._blocks)
        with mock.patch.dict(os.environ, {'SITE_OWNER': 'alice', 'SITE_LOCK_FILE': str(site_lock.LOCK)}), \
                mock.patch('cell_registry.open_registry') as open_registry:
            for apply in (False, True):
                with self.subTest(apply=apply):
                    res = self.recover(apply=apply)
                    self.assertEqual(res['action'], 'unsure')
                    self.assertIn('Run site_recover.py recover bare', ' '.join(res['detail']))
            open_registry.assert_not_called()
        self.assertEqual(site_lock.LOCK.read_bytes(), before_lock)
        self.assertEqual((self.t / 'registry' / 'journal.jsonl').read_bytes(), before_journal)
        self.assertEqual(dict(self.blocks._blocks), before_blocks)

    def test_stale_lock_of_another_owner_is_not_ours_to_clear(self):
        self.abort(fill_limit=1)
        self.set_lock('bob', age_min=300)
        before = site_lock.LOCK.read_text()
        res = self.recover(restorer=lambda s, p: self.fail('must not load'))
        self.assertEqual(res['action'], 'unsure')
        self.assertEqual(site_lock.LOCK.read_text(), before)

    def test_unsure_when_flush_fails_or_plan_missing(self):
        self.abort(fill_limit=1)
        self.set_lock('alice', age_min=200)

        def boom_os():
            raise OSError('no server')
        res = sr.recover(CELL, apply=True, flush=boom_os, restorer=lambda s, p: self.fail('must not load'))
        self.assertEqual(res['action'], 'unsure')
        # unexpected errors stay loud (#55); only typed flush failures soft-fail
        with self.assertRaises(RuntimeError):
            sr.recover(CELL, apply=True, flush=lambda: (_ for _ in ()).throw(RuntimeError('bug')),
                       restorer=lambda s, p: self.fail('must not load'))
        for blob in (self.t / 'registry' / 'blobs').glob('*.json*'):
            blob.unlink()
        res = self.recover(restorer=lambda s, p: self.fail('must not load'))
        self.assertEqual(res['action'], 'unsure')
        self.assertEqual(self.entry().status, 'begun')

    def test_status_lists_stale_lock_and_in_flight(self):
        self.abort(fill_limit=1)
        self.set_lock('alice', age_min=200)
        st = sr.status()
        self.assertEqual(st['lock']['state'], 'stale')
        self.assertEqual([(f['cell'], f['stage'], f['plan']) for f in st['in_flight']], [(CELL, 'trees', 'p')])
        self.assertEqual(sr.main(['status']), 1)


class TestRecoveryEntities(Aborted):
    """Recovery after "k of N sent": the entities already in the world are not summoned again."""

    A, B, C = (X0, 62, Z0), (X0 + 1, 62, Z0), (X0 + 1, 63, Z0)

    def setUp(self):
        super().setUp()
        self.live, self.summoned, self.summon_limit, self.query_reply = [], [], None, None
        real = FakePaced.text

        def text(client, name, args):
            if name == 'entity_summon':
                if len(self.summoned) == self.summon_limit:
                    raise RuntimeError('summon failed')
                p = args['position']
                kind = args['entity_type']
                self.summoned.append((p['x'], p['y'], p['z']))
                self.live.append((kind, self.snapped(kind, self.summoned[-1])))
                return 'summoned'
            if name == 'entity_query':
                if self.query_reply is not None:
                    return self.query_reply
                kind = args['selector'].split('type=')[1].rstrip(']')
                return self.listing([p for k, p in self.live if k == kind], kind)
            return real(client, name, args)

        patcher = mock.patch.object(FakePaced, 'text', text)
        patcher.start()
        self.addCleanup(patcher.stop)

    @staticmethod
    def listing(positions, kind='minecraft:armor_stand'):
        rows = [f'  - uuid: u{n}\n    type: "{kind}"\n    position:\n      x: {x}\n      y: {y}\n'
                f'      z: {z}\n    velocity:\n      x: 0\n      y: 0\n      z: 0\n    tags: []'
                for n, (x, y, z) in enumerate(positions)]
        return f'[{len(rows)}]:\n' + '\n'.join(rows) if rows else '[]'

    @staticmethod
    def snapped(kind, pos):
        """Where the game puts an entity summoned at block corner ``pos`` (hanging types face north)."""
        x, y, z = pos
        if kind == 'minecraft:item_frame':
            return x + 0.5, y + 0.5, z + 0.96875
        if kind == 'minecraft:painting':                 # 1 wide, 2 high
            return x + 0.5, y + 1.0, z + 0.96875
        return pos

    def abort_after(self, sent, kind='minecraft:armor_stand', positions=None):
        plan = make_plan()
        for pos in positions or (self.A, self.B, self.C):
            plan.entity(kind, pos)
        self.summon_limit = sent
        with self.assertRaises(RuntimeError):
            self.run_apply(plan, cell=CELL)
        self.summon_limit, self.summoned = None, []
        self.assertEqual(self.entry().status, 'begun')

    def test_partial_summon_recovery_sends_only_the_missing_entities(self):
        self.abort_after(2)
        self.assertEqual(self.recover()['action'], 'applied')
        self.assertEqual(self.summoned, [self.C])
        self.assertEqual(self.entry().status, 'landed')

    def test_all_present_summons_nothing_including_a_snapped_position(self):
        self.abort_after(2)
        self.live.append(('minecraft:armor_stand', (self.C[0] + 0.5, self.C[1] + 0.5, self.C[2] + 0.97)))
        self.assertEqual(self.recover()['action'], 'applied')
        self.assertEqual(self.summoned, [])

    def test_a_neighbour_one_block_away_or_another_type_does_not_count(self):
        self.abort_after(0)
        self.live = [('minecraft:armor_stand', self.B), ('minecraft:item_frame', self.A)]
        self.assertEqual(self.recover()['action'], 'applied')
        self.assertEqual(self.summoned, [self.A, self.C])

    def test_adjacent_frames_in_descending_order_send_only_the_missing_one(self):
        row = [(X0 + i, 62, Z0) for i in (2, 1, 0)]
        self.abort_after(2, 'minecraft:item_frame', row)
        self.live.reverse()                              # listing order is the server's choice
        self.assertEqual(self.recover()['action'], 'applied')
        self.assertEqual(self.summoned, [row[2]])

    def test_a_frame_in_the_neighbouring_block_does_not_count(self):
        self.abort_after(0, 'minecraft:item_frame', [self.A])
        self.live = [('minecraft:item_frame', self.snapped('minecraft:item_frame', (X0 - 1, 62, Z0)))]
        self.assertEqual(self.recover()['action'], 'applied')
        self.assertEqual(self.summoned, [self.A])

    def test_a_two_high_painting_counts_as_present(self):
        self.abort_after(0, 'minecraft:painting', [self.A])
        self.live = [('minecraft:painting', self.snapped('minecraft:painting', self.A))]
        self.assertEqual(self.recover()['action'], 'applied')
        self.assertEqual(self.summoned, [])

    def test_an_unreadable_listing_is_unsure_and_summons_nothing(self):
        self.abort_after(1)
        self.query_reply = 'error: unsupported selector'
        res = self.recover()
        self.assertEqual(res['action'], 'unsure')
        self.assertIn('cannot be read', ' '.join(res['detail']))
        self.assertEqual(self.summoned, [])
        self.assertEqual(self.entry().status, 'begun')

    def test_a_player_move_during_summons_leaves_the_entry_in_flight(self):
        self.abort_after(1)
        with mock.patch.object(site_kit, '_player_displaced', lambda *a, **k: bool(self.summoned)):
            res = self.recover()
        self.assertEqual(res['action'], 'unsure')
        self.assertIn('moved away', ' '.join(res['detail']))
        self.assertEqual(self.entry().status, 'begun')


class TestRestoreDrift(Base):
    """#751: what the game changes between an undo or restore write and its readback."""

    DIRT_POS, AIR_POS, GRASS_POS = (X0, 60, Z0), (X0, 61, Z0), (X0 + 1, 60, Z0)

    def setUp(self):
        super().setUp()
        self.blocks.write(self.GRASS_POS, 'minecraft:grass_block')
        self.blocks.flush()

    def game_changes(self, water='minecraft:water[level=3]'):
        """Every writer call is followed by grass dying and spreading and water running in."""
        real = site_kit.McpWriter.__call__
        changes = {self.DIRT_POS: 'minecraft:grass_block', self.GRASS_POS: 'minecraft:dirt',
                   self.AIR_POS: water}

        def write(writer, writes):
            real(writer, writes)
            self.blocks.write_many({p: s for p, s in changes.items() if p in writes.cells})

        return mock.patch.object(site_kit.McpWriter, '__call__', write)

    def output(self, call):
        with mock.patch('sys.stdout', new_callable=io.StringIO) as out:
            result = call()
        return result, out.getvalue()

    def test_undo_lands_and_reports_the_flowing_water(self):
        self.run_apply(make_plan())
        with self.game_changes():
            receipt, out = self.output(lambda: self.run_undo('p'))
        self.assertEqual((receipt.status, receipt.mismatches, receipt.flowing_water, receipt.dirt_grass),
                         ('landed', 0, 1, 2))
        self.assertIn('undo p: accepted 1 flowing-water position(s) where air was written', out)
        self.assertIn('undo p: accepted 2 dirt/grass swap(s)', out)

    def test_undo_still_fails_on_a_water_source(self):
        self.run_apply(make_plan())
        with self.game_changes('minecraft:water[level=0]'), self.assertRaises(SystemExit) as ctx:
            self.run_undo('p')
        self.assertIn('1 mismatches', str(ctx.exception))
        self.assertIn('accepted 2 dirt/grass swap(s)', str(ctx.exception))
        self.assertEqual(self.reg().entries()[-1].status, 'begun')

    def test_restore_command_passes_and_reports_the_flowing_water(self):
        self.run_apply(make_plan())
        with self.game_changes(), mock.patch.object(rsb, 'Paced', FakePaced), \
                mock.patch.object(site_lock, 'check', lambda owner=None: None):
            _, out = self.output(lambda: rsb.restore('p', apply=True))
        self.assertIn('accepted 1 flowing-water position(s) where air was written', out)
        self.assertIn('accepted 2 dirt/grass swap(s)', out)

    def abort_apply(self):
        FakePaced.abort_on_save = True
        with self.assertRaises(RuntimeError):
            self.run_apply(make_plan())
        FakePaced.abort_on_save = False
        self.blocks.write(self.AIR_POS, 'minecraft:stone')       # partly landed: recovery rolls back
        self.blocks.flush()
        self.set_lock('alice', age_min=200)

    def recover(self):
        return sr.recover(CELL, apply=True, flush=lambda: None, world_factory=lambda: View(self.blocks))

    def test_rollback_passes_and_reports_the_flowing_water(self):
        self.abort_apply()
        with self.game_changes():
            res = self.recover()
        self.assertEqual(res['action'], 'rolled-back', res['detail'])
        self.assertIn('accepted 1 flowing-water position(s) where air was written (apply)', res['detail'])
        self.assertIn('accepted 2 dirt/grass swap(s): one read where the other was written (apply)',
                      res['detail'])

    def test_rollback_still_fails_on_a_water_source(self):
        self.abort_apply()
        with self.game_changes('minecraft:water[level=0]'):
            res = self.recover()
        self.assertEqual(res['action'], 'failed', res['detail'])
        self.assertEqual(self.entry().status, 'begun')
        self.assertIn('accepted 2 dirt/grass swap(s)', '\n'.join(res['detail']))

    def test_recover_lands_an_interrupted_undo_and_reports_the_flowing_water(self):
        self.run_apply(make_plan())
        FakePaced.abort_on_save = True
        with self.assertRaises(RuntimeError):
            self.run_undo('p')
        FakePaced.abort_on_save = False
        self.blocks.write_many({self.GRASS_POS: 'minecraft:dirt', self.AIR_POS: 'minecraft:water[level=3]'})
        self.blocks.flush()
        self.set_lock('alice', age_min=200)
        res = self.recover()
        self.assertEqual(res['action'], 'applied', res['detail'])
        self.assertIn('accepted 1 flowing-water position(s) where air was written', res['detail'])
        self.assertIn('accepted 1 dirt/grass swap(s): one read where the other was written', res['detail'])
        self.assertIn("every planned block is present or accepted by tolerance: entry -> 'landed' (recovered)",
                      res['detail'])


class TestRestoreCommand(Base):
    """``restore_structure_backup.py <plan> --apply``."""

    def restore(self):
        with mock.patch.object(rsb, 'Paced', FakePaced), mock.patch.object(site_lock, 'check', lambda owner=None: None):
            rsb.restore('p', apply=True)

    def test_restores_what_every_apply_of_the_plan_wrote(self):
        self.run_apply(make_plan())
        wider = make_plan()
        wider.set(X0 + 1, 61, Z0 + 1, 'minecraft:oak_log')
        self.run_apply(wider)
        self.restore()
        self.assertEqual({p: self.blocks.read(p) for p in wider.cells},
                         {p: 'minecraft:dirt' if p == (X0, 60, Z0) else AIR for p in wider.cells})

    def test_refuses_to_report_a_restore_that_did_not_land(self):
        self.run_apply(make_plan())
        FakePaced.skip_fills = True
        with self.assertRaisesRegex(SystemExit, 'did not read back'):
            self.restore()


class TestUndo(Aborted):
    def setUp(self):
        super().setUp()
        self.ground()
        self.mpath = self.t / 'masks' / 'trees-48_-44.mask.json'
        mp = lambda p, c, d=None: self.t / 'masks' / f'{p}-{c[0]}_{c[1]}.mask.json'
        for p in (mock.patch.object(mask_undo, 'mask_path', mp), mock.patch('pass_mask.mask_path', mp),
                  mock.patch.object(mask_undo, 'shared_positions', lambda m: set()),
                  mock.patch.object(mask_undo, 'World', lambda: View(self.blocks)),
                  mock.patch.object(mask_undo, 'ignored_builds', lambda c: ())):
            p.start()
            self.addCleanup(p.stop)

    def trees(self):
        """A landed trees pass with its mask on disk."""
        plan = site_kit.Plan('tp')
        plan.set(X0, 61, Z0, 'minecraft:oak_leaves')
        plan.set(X0 + 1, 61, Z0, 'minecraft:oak_leaves')
        self.run_apply(plan, stage='trees', cell=CELL)
        mask = pm.build_mask('trees', CELL, 'tp', dict(plan.cells), lambda p: True)
        pm.write_mask(mask, self.t / 'masks')
        return plan

    def live_undo(self):
        with mock.patch.object(site_lock, 'check', lambda owner=None: None):
            return mask_undo.run(CELL, 'trees', live=True)

    def test_clean_live_undo_voids_the_pass_and_archives_the_mask(self):
        plan = self.trees()
        self.assertTrue(self.view().trees)
        self.assertEqual(self.live_undo(), 0)
        self.assertFalse(self.mpath.exists())
        self.assertFalse(self.view().trees)
        self.assertEqual({self.blocks.read(p) for p in plan.cells}, {AIR})
        undo = self.reg().entries()[-1]
        self.assertEqual((undo.kind, undo.status), ('undo', 'landed'))
        self.assertTrue(undo.meta['mask_backup'].endswith('.mask.json'))

    def test_conflict_raises_instead_of_returning(self):
        self.trees()
        self.blocks.write((X0, 61, Z0), 'minecraft:stone')                  # no longer the masked block
        self.blocks.flush()
        with self.assertRaises(SystemExit):
            mask_undo.run(CELL, 'trees', live=False)
        with self.assertRaises(SystemExit):
            self.live_undo()
        self.assertTrue(self.mpath.exists())                             # mask kept: a caller cannot carry on over it
        self.assertTrue(self.view().trees)

    def test_live_flush_failure_raises(self):
        self.trees()
        FakePaced.abort_on_save = True
        with self.assertRaises(SystemExit):
            self.live_undo()

    def test_live_undo_readback_mismatch_raises_and_keeps_mask(self):
        self.trees()
        FakePaced.skip_fills = True
        with self.assertRaises(SystemExit) as ctx:
            self.live_undo()
        self.assertIn('site_recover.py status', str(ctx.exception))
        self.assertTrue(self.mpath.exists())
        self.assertEqual(self.reg().entries()[-1].status, 'begun')

    def test_aborted_undo_that_matches_finishes_the_bookkeeping(self):
        self.trees()
        FakePaced.abort_on_save = True                                   # the undo's writes land, the save dies
        with self.assertRaises(RuntimeError):
            self.run_undo((CELL, 'trees'), meta={'undo_plan': 'cell_48_m44_trees_undo'})
        FakePaced.abort_on_save = False
        self.set_lock('alice', age_min=200)
        res = self.recover()
        self.assertEqual(res['action'], 'applied')
        self.assertFalse(self.mpath.exists())
        self.assertTrue((self.t / 'masks' / 'undone' / 'cell_48_m44_trees_undo.mask.json').exists())
        self.assertFalse(self.view().trees)

    def abort_named_undo(self):
        """A named Undo whose writes landed but whose journal finish did not."""
        FakePaced.abort_on_save = True
        with self.assertRaises(RuntimeError):
            self.run_undo('tp')
        FakePaced.abort_on_save = False
        self.set_lock('alice', age_min=200)
        entry = self.reg().entries()[-1]
        self.assertEqual((entry.kind, entry.status, entry.cell, entry.pass_),
                         ('undo', 'begun', CELL, 'trees'))
        return entry

    def reconcile_fix(self):
        import cell_registry
        with mock.patch.object(site_lock, 'check', lambda owner=None: None), \
                mock.patch('sys.stdout', new_callable=io.StringIO):
            return cell_registry.run_reconcile(None, [], True)

    def test_reconcile_fix_landing_an_interrupted_mask_undo_archives_the_mask(self):
        self.trees()
        FakePaced.abort_on_save = True
        with self.assertRaises(RuntimeError):
            self.run_undo((CELL, 'trees'), meta={'undo_plan': 'cell_48_m44_trees_undo'})
        FakePaced.abort_on_save = False
        (self.t / 'LOCK.json').unlink(missing_ok=True)
        self.reconcile_fix()
        self.assertEqual(self.reg().entries()[-1].status, 'landed')
        self.assertFalse(self.mpath.exists())
        self.assertTrue((self.t / 'masks' / 'undone' / 'cell_48_m44_trees_undo.mask.json').exists())

    def test_reconcile_fix_landing_a_mismatched_named_undo_archives_the_mask(self):
        plan = self.trees()
        FakePaced.skip_fills = True
        self.assertEqual(self.run_undo('tp', strict=False).status, 'mismatched')
        FakePaced.skip_fills = False
        self.reconcile_fix()
        self.assertEqual(self.reg().entries()[-1].status, 'mismatched')
        self.assertTrue(self.mpath.exists())
        self.blocks.write_many(dict.fromkeys(plan.cells, AIR))
        self.blocks.flush()
        self.reconcile_fix()
        self.assertEqual(self.reg().entries()[-1].status, 'landed')
        self.assertFalse(self.mpath.exists())
        self.assertFalse(self.view().trees)

    def test_recover_named_undo_archives_mask_and_lands_entry(self):
        plan = self.trees()
        original = self.mpath.read_bytes()
        entry = self.abort_named_undo()
        self.assertNotIn('undo_plan', entry.meta)
        self.assertNotIn('mask_backup', entry.meta)
        self.assertEqual(self.recover(apply=False)['action'], 'would-applied')
        self.assertTrue(self.mpath.exists())
        self.assertEqual(self.reg().entries()[-1].status, 'begun')

        self.assertEqual(self.recover()['action'], 'applied')
        self.assertFalse(self.mpath.exists())
        archives = list((self.t / 'masks' / 'undone').glob('*.mask.json'))
        self.assertEqual(len(archives), 1)
        self.assertEqual(archives[0].name, f'undo_{entry.seq}_48_-44_trees.mask.json')
        self.assertEqual(archives[0].read_bytes(), original)
        self.assertEqual(self.reg().entries()[-1].status, 'landed')
        self.assertFalse(self.view().trees)
        self.assertFalse(site_lock.LOCK.exists())
        self.assertEqual({self.blocks.read(p) for p in plan.cells}, {AIR})
        self.assertEqual(self.recover()['action'], 'none')

    def test_named_undo_recovery_retry_reuses_the_same_archive(self):
        self.trees()
        original = self.mpath.read_bytes()
        self.abort_named_undo()
        with mock.patch.object(Ticket, 'finish', side_effect=OSError('finish interrupted')):
            with self.assertRaisesRegex(OSError, 'finish interrupted'):
                self.recover()
        self.assertFalse(self.mpath.exists())
        self.assertEqual(self.reg().entries()[-1].status, 'begun')
        before = list((self.t / 'masks' / 'undone').glob('*.mask.json'))

        self.assertEqual(self.recover()['action'], 'applied')
        self.assertEqual(list((self.t / 'masks' / 'undone').glob('*.mask.json')), before)
        self.assertEqual(before[0].read_bytes(), original)
        self.assertEqual(self.reg().entries()[-1].status, 'landed')

    def test_named_undo_recovery_archives_each_target_cell_and_pass(self):
        self.trees()
        neighbour = (CELL[0] + 1, CELL[1])
        ground = site_kit.Plan('neighbour_ground')
        ground.set(X0 + 128, 59, Z0, 'minecraft:grass_block')
        self.run_apply(ground, stage='ground-layer', cell=neighbour)
        decor = site_kit.Plan('tp')
        decor.set(X0 + 128, 61, Z0, 'minecraft:poppy')
        self.run_apply(decor, stage='decor', cell=neighbour)
        mask = pm.build_mask('decor', neighbour, 'tp', decor.cells, lambda p: True)
        other_path = pm.write_mask(mask, self.t / 'masks')
        originals = {self.mpath.read_bytes(), other_path.read_bytes()}
        FakePaced.abort_on_save = True
        with self.assertRaises(RuntimeError):
            self.run_undo('tp')
        FakePaced.abort_on_save = False
        self.set_lock('alice', age_min=200)

        self.assertEqual(self.recover()['action'], 'applied')
        self.assertFalse(self.mpath.exists())
        self.assertFalse(other_path.exists())
        archives = list((self.t / 'masks' / 'undone').glob('*.mask.json'))
        self.assertEqual(len(archives), 2)
        self.assertEqual({p.read_bytes() for p in archives}, originals)
        self.assertFalse(self.view().trees)
        self.assertFalse(self.view(neighbour).decor)

    def test_recover_named_undo_keeps_mask_used_by_another_plan(self):
        self.trees()
        other = site_kit.Plan('tp2')
        other.set(X0 + 2, 61, Z0, 'minecraft:oak_leaves')
        self.run_apply(other, stage='trees', cell=CELL)
        original = self.mpath.read_bytes()
        self.abort_named_undo()

        self.assertEqual(self.recover()['action'], 'applied')
        self.assertEqual(self.mpath.read_bytes(), original)
        self.assertTrue(self.view().trees)
        self.assertEqual(self.blocks.read((X0 + 2, 61, Z0)), 'minecraft:oak_leaves')
        self.assertEqual(self.reg().entries()[-1].status, 'landed')

    def test_reapply_aborted_after_undo_restores_the_before_undo_snapshot(self):
        plan = self.trees()
        self.assertEqual(self.live_undo(), 0)
        bare = dict(self.blocks._blocks)
        with mock.patch.object(pm, 'write_mask'):
            self.abort(fill_limit=1)                                     # trees re-applied, died mid-way
        self.set_lock('alice', age_min=200)
        loaded = []
        res = self.recover(restorer=self.restorer(loaded))
        self.assertEqual(res['action'], 'rolled-back')
        self.assertEqual(loaded[0][0], 'worldbuilder:before_p')     # this apply first, then the pre-undo world
        self.assertTrue(loaded[1][0].startswith('worldbuilder:before_undo_tp'))
        self.assertEqual({self.blocks.read(p) for p in plan.cells}, {'minecraft:oak_leaves'})   # not left bare
        self.assertNotEqual(dict(self.blocks._blocks), bare)
        self.assertTrue(self.mpath.exists())                                                     # mask put back
        self.assertTrue(self.view().trees)                                                       # #53: undo void cleared

    def undo_shrunk_trees_then_abort(self):
        """Trees three high, re-applied one high under the same name, undone, then a re-apply dies."""
        tall = site_kit.Plan('tp')
        tall.fill((X0, 61, Z0), (X0, 63, Z0), 'minecraft:oak_leaves')
        self.run_apply(tall, stage='trees', cell=CELL)
        planted = set(tall.cells) | set(self.trees().cells)
        self.assertEqual(self.live_undo(), 0)
        with mock.patch.object(pm, 'write_mask'):
            self.abort(fill_limit=1)
        self.set_lock('alice', age_min=200)
        return planted

    def test_undo_backup_covers_every_build_the_undo_erases(self):
        planted = self.undo_shrunk_trees_then_abort()
        res = self.recover()
        self.assertEqual(res['action'], 'rolled-back', res['detail'])
        self.assertEqual({self.blocks.read(p) for p in planted}, {'minecraft:oak_leaves'})

    def test_recovery_tolerates_an_older_undo_backup_that_is_too_small(self):
        real = site_kit._structure_backup

        def small(m, name, lo, hi, **kw):
            return real(m, name, lo, (hi[0], 61, hi[2]) if 'undo' in name else hi, **kw)

        with mock.patch.object(site_kit, '_structure_backup', small):
            self.undo_shrunk_trees_then_abort()
        res = self.recover()
        self.assertEqual(res['action'], 'rolled-back', res['detail'])
        self.assertIn('2 positions of the undo lie outside', '\n'.join(res['detail']))
        self.assertEqual(self.blocks.read((X0, 61, Z0)), 'minecraft:oak_leaves')

    def test_undo_of_a_named_plan_erases_to_the_earlier_owner(self):
        self.run_apply(make_plan('house'))
        self.run_undo('house')
        # Base setUp dirt is journalled as prior; undo restores it (no under-owner).
        # #128: undo clears the build only; house stays on the cell plan as planned.
        self.assertEqual(self.blocks.read((X0, 60, Z0)), 'minecraft:dirt')
        self.assertEqual(self.blocks.read((X0 + 1, 60, Z0)), AIR)   # prior was air
        self.assertEqual([(f.id, f.status) for f in self.view().features],
                         [('house', 'planned')])


class TestFollowUps(Base):
    """A landed real apply previews frontier ghost ground without generating it (ring 1 here)."""

    def setUp(self):
        self.planned = []

        def ghosts(cell, layer):
            self.planned.append((cell, layer))
            x0, z0 = cell[0] * 128, cell[1] * 128
            if layer != 'ground':
                raise AssertionError(f'unexpected layer {layer!r}')
            return {(x0, 50, z0): 'minecraft:light_gray_concrete'}
        self.ghosts = ghosts
        super().setUp()

    def test_real_ground_reports_the_frontier_without_filling_it(self):
        result = self.run_apply(make_plan(), stage='ground-layer', cell=CELL)
        reg = self.reg()
        ring = {(CELL[0] + dx, CELL[1] + dz) for dx in (-1, 0, 1) for dz in (-1, 0, 1)} - {CELL}
        self.assertEqual({tuple(row['cell']) for row in result['pending_frontier_ghosts']['cells']}, ring)
        self.assertEqual({c for c, v in reg.view().items() if v.ghost.ground}, set())
        self.assertEqual(reg.cell(CELL).ground, 'generated')
        self.assertEqual(result['pending_frontier_ghosts']['cell_count'], 8)
        self.assertEqual(self.planned, [])

    def test_feature_apply_does_not_require_ghost_feature_strip(self):
        from cell_journal import CellRegistry
        reg = CellRegistry(self.t, self.blocks)
        x0, z0 = CELL[0] * 128, CELL[1] * 128
        reg.change(Build('ghost_48_m44_ground', 'ghost-ground',
                         {(x0, 50, z0): 'minecraft:light_gray_concrete'}, cell=CELL),
                   lambda w: self.blocks.write_many(w.cells))
        plan = make_plan()
        plan.set(X0 + 1, 63, Z0, 'minecraft:bricks')
        self.run_apply(plan)
        self.assertEqual(self.reg().cell(CELL).ground, 'ghost')  # seed cell still ghost until real ground
        self.assertEqual([e.plan for e in self.entries() if e.plan.startswith('ghost_strip')], [])

    def entry(self, plan):
        return self.entries(plan)[-1]


if __name__ == '__main__':
    unittest.main()
