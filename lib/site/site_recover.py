#!/usr/bin/env python3
"""Recover aborted live runs: one mechanism for every pass (rules/process.md, lock / apply protocol).

The cell journal (``registry/journal.jsonl``, ADR 004) is the only record. site_kit.apply()
journals each live apply ``begun`` (plan, owner, structure backup in its meta) before the first
block write and finishes it after the readback. A run that dies in between leaves the entry
``begun`` (in flight). This tool resolves it.

Split with ``python3 scripts/cell_registry.py reconcile`` (``CellRegistry.reconcile``):
  site_recover = resolve ONE interrupted apply (land it, or roll the world back to the structure saved before it);
  reconcile    = detect and repair drift forward (re-commit recorded plans; never restores an older state).
Rolling back to the pre-apply structure is not forward repair, so the two stay separate tools. The
land-or-not decision here reads the world through ``reconcile`` (its in-flight finding), not a second readback.

  python3 scripts/site_recover.py status                  # read-only: stale lock, in-flight, rolled-back entries
  python3 scripts/site_recover.py recover 46,-43          # dry run: what it would do
  python3 scripts/site_recover.py recover 46,-43 --apply  # do it
  python3 scripts/site_recover.py recover 46,-43 --apply --confirm-nothing-landed   # owner said yes (see below)

Decision, per in-flight entry touching the cell (conservative: when unsure it reports and does nothing):
  * inside a lock runner (SITE_LOCK_FILE set) -> refuse; run recovery bare or through
    site_apply.py recover / chain, which do not claim a lock before recovery.
  * lock held and fresh (heartbeat < site_lock.STALE_MIN) -> refuse; the run may still be alive.
  * lock stale but owned by someone other than the entry's owner -> refuse (unsure).
  * flush the world, compare the recorded plan via BlockStore (MCP):
      (``reconcile`` in-flight finding on the cell: planned blocks vs the world)
      all planned blocks match (an undo entry, like the restore readback below, also passes dirt for
      grass or grass for dirt, and flowing water where air was written, counted in the output)
      -> entry finished 'landed' (recovered). A staged pass mask is
      published; an aborted mask undo also gets its bookkeeping finished (mask_undo.finish_undo).
      no planned block is present, every planned position reads from a loaded chunk (an unknown read
      proves nothing) and no structure backup was recorded (a begun ghost-ground entry whose writes never
      landed; a planned air cell that reads as air counts as a match, so such a plan qualifies only if
      every air cell reads as non-air) -> 'nothing-landed': nothing to restore, so the entry is closed
      'abandoned' with the recorded reason. This writes the journal, so it needs the owner's yes
      (OWNER_QUESTION; rerun with --confirm-nothing-landed). Partly landed and no backup stays 'unsure'.
      otherwise -> write back the planned positions from the structure saved for THIS apply
      (restore_structure_backup, read from the file on disk so a game restart does not matter),
      read them back, then entry 'abandoned' (rolled back: it owns nothing, so the work reappears). Trees/decor re-applied after
      a journal undo: the structure taken before that undo is restored too (and the archived mask
      put back), so the cell is not left bare.
  * the stale lock is released only after a successful recovery and only when its owner is the
    owner recorded on the entry.
Sign text / entities are journalled with the plan (#52) and re-written when reconcile --fix
re-commits a full plan; readback still only checks blocks. Landing an in-flight entry here
re-writes them too, summoning only the entities not already in the world. A rollback is not compared against
any earlier world state (region snapshots were removed, ADR 004).
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager, nullcontext
import json
import os
import shutil
import sys
import time
from pathlib import Path

import script_env  # noqa: E402,F401

import site_lock  # noqa: E402
from atomic_json import write_json  # noqa: E402
from block_store import BlockStoreError, tolerance_notes  # noqa: E402
from cell_journal import JournalError  # noqa: E402

OWNER = 'site-recover'


def _registry():
    import cell_registry
    return cell_registry.view_registry()


@contextmanager
def timing_stage(name, observe=None):
    """Emit optional flushed stage records via ``observe(dict)``; timings are inclusive.

    The callback receives starts before work and finishes even when work raises.
    Wall time includes waiting; process CPU time excludes that waiting. Nested stages
    overlap and must not be added. No observer means no clock or logging overhead.
    """
    if observe is None:
        yield
        return
    wall, cpu = time.perf_counter(), time.process_time()
    observe({'stage': name, 'event': 'start', 'timestamp': time.time()})
    outcome = 'failed'
    try:
        yield
        outcome = 'ok'
    finally:
        observe({'stage': name, 'event': 'finish', 'outcome': outcome,
                 'wall_s': time.perf_counter() - wall, 'cpu_s': time.process_time() - cpu})


class _SavedWorld:
    """BlockStore over an injected factory: ``flush`` saves, then opens a fresh store to read.

    ``world_factory`` may return a :class:`block_store.BlockStore` (``read`` / ``read_many``)
    or a duck-typed ``World`` with ``block(x, y, z)``.
    """

    def __init__(self, flush, world_factory, observe=None):
        self._flush, self._factory, self.world = flush, world_factory, None
        self.observe = observe

    def flush(self):
        with timing_stage('flush', self.observe):
            self._flush()
        with timing_stage('open-block-store', self.observe):
            self.world = self._factory()

    def read(self, pos):
        w = self.world
        if hasattr(w, 'read'):
            return w.read(pos)
        return w.block(*pos)

    def read_many(self, positions):
        with timing_stage('readback', self.observe):
            w = self.world
            if hasattr(w, 'read_many'):
                return w.read_many(positions)
            return {tuple(p): w.block(*p) for p in positions}


def lock_state() -> dict:
    lk = site_lock.read()
    if not lk:
        return {'state': 'none', 'lock': None}
    age = (time.time() - lk['heartbeat']) / 60
    return {'state': 'fresh' if site_lock.fresh(lk) else 'stale', 'lock': lk, 'age_min': round(age)}


def status() -> dict:
    """Read-only: stale lock, in-flight ('begun') and rolled-back ('abandoned') journal entries."""
    reg = _registry()
    inflight, rolled = [], []
    entries = reg.entries()
    live = {e.plan for e in entries if not e.undone}
    for e in entries:
        if e.status == 'begun':
            inflight.append({'cell': e.cell, 'stage': e.pass_, 'plan': e.plan, 'owner': e.owner,
                             'started': e.ts, 'seq': e.seq})
        elif e.status == 'abandoned' and e.plan not in live:
            rolled.append({'cell': e.cell, 'stage': e.pass_, 'plan': e.plan, 'seq': e.seq})
    return {'lock': lock_state(), 'in_flight': inflight, 'rolled_back': rolled}


def _flush():
    from mc_paced import Paced
    Paced().call('server_save_all_worlds', {})
    time.sleep(3)


def _undo_before(reg, e):
    """The landed undo of this trees/decor pass that the in-flight re-apply follows, or None."""
    if e.kind != 'build' or e.pass_ not in ('trees', 'decor'):
        return None
    last = None
    for x in reg.entries(cells=[e.cell]):
        if x.seq >= e.seq or x.pass_ != e.pass_ or x.cell != e.cell or x.status != 'landed' or x.undone:
            continue
        last = x
    return last if last is not None and last.kind == 'undo' else None


def _read_summary(actual) -> tuple[int, int]:
    """``(unknown, air)`` counts over a full read of the planned positions.

    ``None`` is an unknown read (chunk not loaded, or not in the saved region), which looks like
    a mismatch exactly as air does, so it cannot show that nothing landed.
    """
    unknown = sum(1 for v in actual.values() if v is None)
    air = sum(1 for v in actual.values() if v is not None and str(v).split('[')[0].endswith('air'))
    return unknown, air


def _nothing_landed_question(cell, plan, seq, planned, air) -> str:
    from owner_question import owner_question
    return owner_question(
        'close-nothing-landed-entry',
        f'Entry {seq} ({plan}) in cell {cell[0]},{cell[1]} is begun and no structure backup exists. All '
        f'{planned} planned positions were read from loaded chunks and none holds its planned block '
        f'({air} read as air). Close it as nothing landed?',
        changes=f'Journals entry {seq} abandoned (reason: nothing landed). No block is written or restored; '
                'the cell shows the ghost ground as still to do.',
        command=f'python3 scripts/site_recover.py --world <world> recover {cell[0]},{cell[1]} '
                '--apply --confirm-nothing-landed')


def recover(cell, apply: bool = False, flush=None, world_factory=None, restorer=None, observe=None,
            confirm_nothing_landed: bool = False) -> dict:
    """Resolve the in-flight journal entry of one cell. Returns {'cell', 'action', 'detail'}.

    action: 'none' | 'applied' | 'rolled-back' | 'nothing-landed' | 'unsure' | 'failed'
    (prefixed 'would-' unless apply).
    ``confirm_nothing_landed`` records the owner's yes to close an entry with no planned block in the
    world and no backup; without it that case reports the question and writes nothing.
    flush / world_factory / restorer are injectable for tests.
    observe receives optional stage timing records; it does not select a block store.
    """
    cell = tuple(cell)
    res = {'cell': list(cell), 'action': 'none', 'detail': []}
    say = res['detail'].append
    if os.environ.get('SITE_LOCK_FILE'):
        res['action'] = 'unsure'
        say('Recovery cannot run inside a lock runner (SITE_LOCK_FILE is set). '
            'Run site_recover.py recover bare, without site_apply.py run or site_lock.py run. '
            'For a command log, use site_apply.py recover or chain, which do not claim before recovery. '
            'Nothing done.')
        return res
    import cell_registry
    import site_kit
    flush = flush or _flush
    world_factory = world_factory or site_kit.live_blocks
    store = _SavedWorld(flush, world_factory, observe)
    with timing_stage('open-registry', observe):
        reg = cell_registry.open_registry(blocks=store, ghosts=None)
    with timing_stage('entries', observe):
        flying = [e for e in reg.entries(cells=[cell]) if e.status == 'begun']
    if not flying:
        say('no journal entry is in flight')
        return res
    if len(flying) > 1:
        res['action'] = 'unsure'
        say('several entries are in flight (' + ', '.join(f'{e.seq} {e.plan}' for e in flying) + '); resolve by hand')
        return res
    e = flying[0]
    say(f'entry {e.seq} ({e.kind} {e.pass_}): plan {e.plan}, owner {e.owner}, started {e.ts}')
    if e.pass_ == 'labels':
        res['action'] = 'unsure'
        say(f'Entity labels need their own readback: retry road_labels.py --world <world> '
            f'--cell {cell[0]},{cell[1]} --apply under the world lock. '
            'The retry clears partial labels before replacing the unfinished entry.')
        return res
    ls = lock_state()
    if ls['state'] == 'fresh':
        res['action'] = 'unsure'
        say(f'lock held by {ls["lock"]["owner"]} with a fresh heartbeat ({ls["age_min"]} min); the run may be '
            f'alive. Wait for it to go stale (> {site_lock.STALE_MIN} min) or ask the user. Nothing done.')
        return res
    if ls['state'] == 'stale' and (not e.owner or ls['lock']['owner'] != e.owner):
        res['action'] = 'unsure'
        say(f'stale lock belongs to {ls["lock"]["owner"]}, the in-flight entry to {e.owner}: not the same run. Nothing done.')
        return res
    try:
        with timing_stage('ticket', observe):
            ticket = reg.ticket(e.seq)
    except JournalError as exc:
        res['action'] = 'unsure'
        say(f'recorded plan of entry {e.seq} is unreadable ({exc}): cannot compare the world. Nothing done.')
        return res
    planned = dict(ticket.writes.cells)
    try:
        with timing_stage('reconcile', observe):
            drift = reg.reconcile([cell])  # flushes, reconstructs ownership and compares blocks
    except (JournalError, OSError, BlockStoreError) as exc:
        res['action'] = 'unsure'
        say(f'could not flush the world ({exc}); reading without flush would mislead. Nothing done.')
        return res
    mine = [i for i in drift.by_kind('in-flight') if i.seq == e.seq]
    mismatches = mine[0].count if mine else 0
    say(f'live world vs plan: {len(planned)} planned, {mismatches} mismatches')
    notes = tolerance_notes(mine[0].flowing_water, mine[0].dirt_grass) if mine else []
    for note in notes:
        say(note)
    prefix = '' if apply else 'would-'
    original_lock = ls['lock']

    def release_stale():
        if original_lock is not None:
            site_lock.LOCK.unlink(missing_ok=True)
            say('stale lock released (same owner as the in-flight entry)')

    if mismatches == 0:
        res['action'] = prefix + 'applied'
        present = 'present or accepted by tolerance' if notes else 'in the world'
        say(f"every planned block is {present}: entry -> 'landed' (recovered)")
        if apply:
            if ticket.writes.signs or ticket.writes.entities:
                # blocks match; still re-write journalled signs/entities (crash may have skipped them)
                import site_kit as sk
                writer = sk.McpWriter(skip_present=True)
                try:
                    writer(ticket.writes)
                    flush()
                    problems = writer.warnings
                except RuntimeError as exc:
                    problems = [str(exc)]
                if problems:
                    res['action'] = 'unsure'
                    say(f'could not re-write signs/entities: {"; ".join(problems)}')
                    say('Entry left in flight; rerun recover to summon the entities still missing.')
                    return res
                say('re-wrote journalled signs/entities')
            pending = e.meta.get('pending_mask')
            if pending and Path(pending).exists():
                import pass_mask
                mask = pass_mask.read_mask(Path(pending))
                if not pass_mask.verify_integrity(mask):
                    res['action'] = 'unsure'
                    say('the staged pass mask fails its integrity check; entry left in flight. Report to the user.')
                    return res
                say(f'pass mask published at {pass_mask.write_mask(mask)}')
            if e.kind == 'undo':
                import mask_undo
                if e.meta.get('undo_plan'):
                    mask_undo.finish_undo(e.cell, e.pass_, e.meta['undo_plan'])
                else:
                    mask_undo.finish_plan_undo(e.seq)
                say("mask undo bookkeeping finished")
            ticket.finish(store.read_many(planned))
            release_stale()
        return res

    # --- roll back ---------------------------------------------------------------------------
    steps = []
    if not e.meta.get('structure'):
        if planned and mismatches == len(planned):
            # every planned position differs; only loaded reads show that nothing landed (a read of an
            # unloaded chunk is None and mismatches the same way)
            unknown, air = _read_summary(store.read_many(planned))
            if unknown:
                res['action'] = 'unsure'
                say(f'{unknown} of {len(planned)} planned positions read as unknown (chunk not loaded): '
                    'that does not show nothing landed. Load the cell\'s chunks (stand the player over it) '
                    'and rerun. Nothing done.')
                return res
            say(f'no structure backup is recorded and all {len(planned)} planned positions read from loaded '
                f'chunks differ ({air} are air): nothing landed; the writes did not reach the world.')
            question = _nothing_landed_question(cell, e.plan, e.seq, len(planned), air)
            if not apply:
                res['action'] = 'would-nothing-landed'
                say(question)
                return res
            if not confirm_nothing_landed:
                res['action'] = 'unsure'
                say(question)
                say('Owner has not confirmed closing the entry (ask the owner, then rerun with '
                    '--confirm-nothing-landed). Nothing done.')
                return res
            ticket.abandon(json.dumps({'nothing_landed': True, 'planned': len(planned),
                                       'mismatches': mismatches, 'air': air,
                                       'owner_confirmed': 'close-nothing-landed-entry'}))
            release_stale()
            res['action'] = 'nothing-landed'
            say("entry closed 'abandoned' (nothing landed; the work reappears in cell_gaps)")
            return res
        res['action'] = 'unsure'
        say('world differs from the plan and no structure backup is recorded for this apply. Nothing done.')
        return res
    steps.append(('apply', e.meta['structure'], list(planned)))
    undo = _undo_before(reg, e)
    if undo is not None:
        if not undo.meta.get('structure'):
            res['action'] = 'unsure'
            say('the pass was undone before this apply but the undo snapshot structure is not recorded. Nothing done.')
            return res
        steps.append(('before-undo', undo.meta['structure'], list(reg.cells_at(undo.seq) or {})))
    say('would restore: ' + ' then '.join(f'{n} {s["name"]}' for n, s, *_ in steps))
    if not apply:
        res['action'] = 'would-rolled-back'
        return res
    original = site_lock.read()
    verified = []
    try:
        site_lock.claim(OWNER, f'recover {cell[0]},{cell[1]} {e.plan}')
        import restore_structure_backup
        restorer = restorer or restore_structure_backup.restore_positions
        # the writes come from a file, so nothing else stops them reaching another open world
        site_kit.ensure_region_matches_open_world()
        for name, struct, positions in steps:
            if name == 'before-undo':
                # undo backups taken before #730 could be boxed smaller than what the undo wrote
                positions, outside = restore_structure_backup.split_covered(struct, positions)
                if outside:
                    say(f'{len(outside)} positions of the undo lie outside {struct["name"]} and were '
                        f'left as they are, e.g. {outside[0]}')
            with timing_stage('restore-' + name, observe):
                restored = restorer(struct, positions)
            with timing_stage('rollback-flush', observe):
                store.flush()
            notes = restore_structure_backup.check_restored(restored, store)
            verified.append({'step': name, 'structure': struct['name']})
            say(f'restored {name}: {struct["name"]}')
            for note in notes:
                say(f'{note} ({name})')
    except (OSError, SystemExit, ValueError, RuntimeError) as exc:    # corrupt file, MCP error
        res['action'] = 'failed'
        say(f'rollback failed: {exc}. Entry stays in flight; original lock restored. Report to the user.')
        if original:
            write_json(site_lock.LOCK, original)
        else:
            site_lock.LOCK.unlink(missing_ok=True)
        return res
    backup = (undo.meta.get('mask_backup') if undo is not None else None)
    if backup and Path(backup).exists():
        from pass_mask import mask_path
        dest = mask_path(e.pass_, cell)
        shutil.copy2(backup, dest)
        say(f'archived {e.pass_} mask put back at {dest}')
    ticket.abandon(json.dumps({'restored': verified,
                               'used_undo_snapshot': undo.meta['structure']['name'] if undo else None}))
    if undo is not None and undo.targets:
        # pre-undo world is back: clear the void so ownership/views match the restored blocks (#53)
        reg.revive(undo.targets, undo_seq=undo.seq)
        say(f'revived {len(undo.targets)} plan(s) voided by undo seq {undo.seq}')
    site_lock.LOCK.unlink(missing_ok=True)
    say('lock released; entry rolled back (abandoned; the work reappears in cell_gaps)')
    res['action'] = 'rolled-back'
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    sub = ap.add_subparsers(dest='cmd', required=True)
    sub.add_parser('status', help='read-only')
    r = sub.add_parser('recover', help='resolve one cell')
    r.add_argument('cell', help='tx,tz')
    r.add_argument('--apply', action='store_true', help='LIVE: otherwise a dry run')
    r.add_argument('--confirm-nothing-landed', action='store_true',
                   help="record the owner's yes to close an entry with no planned block present and no backup")
    r.add_argument('--timings', type=Path, help='append stage wall/CPU records as JSONL (local file)')
    a = ap.parse_args(argv)
    if a.cmd == 'status':
        st = status()
        lk = st['lock']
        print('lock:', 'none' if lk['state'] == 'none' else
              f'{lk["state"]} (owner {lk["lock"]["owner"]}, {lk["age_min"]} min since heartbeat, task: {lk["lock"].get("task")})')
        for f in st['in_flight']:
            print(f'in-flight: cell {f["cell"][0]},{f["cell"][1]} stage {f["stage"]} plan {f["plan"]} owner {f["owner"]} since {f["started"]}')
        for f in st['rolled_back']:
            print(f'rolled-back (needs re-run): cell {f["cell"][0]},{f["cell"][1]} stage {f["stage"]} plan {f["plan"]}')
        if not (st['in_flight'] or st['rolled_back'] or lk['state'] == 'stale'):
            print('clean')
        return 1 if (st['in_flight'] or lk['state'] == 'stale') else 0
    with a.timings.open('a') if a.timings else nullcontext(None) as stream:
        observe = (lambda event: print(json.dumps(event), file=stream, flush=True)) if stream else None
        with timing_stage('recover', observe):
            res = recover(tuple(int(v) for v in a.cell.split(',')), apply=a.apply, observe=observe,
                          confirm_nothing_landed=a.confirm_nothing_landed)
    print(f'{res["cell"][0]},{res["cell"][1]}: {res["action"]}')
    for line in res['detail']:
        print('  ' + line)
    return 1 if res['action'] in ('unsure', 'failed') else 0


if __name__ == '__main__':
    sys.exit(main())
