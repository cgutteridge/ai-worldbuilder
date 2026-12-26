#!/usr/bin/env python3
"""Human-readable progress for the active world: what is done, what happened since X, and a run log.

Read-only except `log`, which appends to site/RUN-LOG.md. Progress comes from the cell
journal (ADR 004): every journal entry is shown as a stage record of its primary cell
(ground-layer, trees, decor, feature-<plan>, ghost-*, <pass>-undo, other-<plan>).

  .venv/bin/python scripts/site_status.py status                       # grid of cells by ring, marker, lock
  .venv/bin/python scripts/site_status.py since "2026-10-15 17:00"     # every journal entry begun since then
  .venv/bin/python scripts/site_status.py log --cell 47,-45 --did "..." --look "6139,-5742: oak" --problem "..."
  .venv/bin/python scripts/site_status.py morning [--since "2026-10-15 17:00"]   # run log + stage activity + eye list + builds of 8 minutes or more

`status` shows whether ground, trees, decor and labels are applied (layers only). `status --gaps` adds the real done-bar,
`cell_gaps.cell_gaps`, per cell (about 20 s).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path

from cellmath import home_cell, ring_distance

from script_env import ROOT  # noqa: E402
CELLS = ROOT / 'site/cells'
MARKER = ROOT / 'site/CURRENT-CELL.json'
LOCK = ROOT / 'site/LOCK.json'
RUN_LOG = ROOT / 'site/RUN-LOG.md'
RUN_BUDGET = ROOT / 'site/run-budget.jsonl'
BUDGET_REPORT_SEC = 8 * 60
STAMP = re.compile(r'(\d{4}-\d\d-\d\d)[ T](\d\d:\d\d)(?::(\d\d))?')


def __getattr__(name: str):
    """``CENTRE`` is the configured home cell (no longer hard-coded)."""
    if name == 'CENTRE':
        return home_cell()
    raise AttributeError(f'module {__name__!r} has no attribute {name!r}')


def ring(cell: tuple[int, int]) -> int:
    return ring_distance(cell, home_cell())


def parse_stamp(s) -> datetime | None:
    m = STAMP.search(str(s or ''))
    return datetime.fromisoformat(f'{m[1]} {m[2]}:{m[3] or "00"}') if m else None


STATUS = {'begun': 'applying', 'landed': 'applied', 'mismatched': 'applied-with-mismatches',
          'abandoned': 'rolled-back'}
PASS_KEY = {'ground': 'ground-layer', 'trees': 'trees', 'decor': 'decor', 'labels': 'labels',
            'ghost-ground': 'ghost-ground'}


def stage_key(e) -> str:
    """Stage-record name of a journal entry (the names the old STAGES files used).

    @param e: ``cell_journal.EntryView``
    @returns: e.g. ``ground-layer``, ``feature-<plan>``, ``trees-undo``, ``other-<plan>``
    """
    if e.kind == 'undo':
        return f'{e.pass_}-undo'
    if e.pass_ in PASS_KEY:
        return PASS_KEY[e.pass_]
    return f'{e.pass_}-{e.plan}'


def load_stages() -> dict:
    """Progress per cell from the cell journal: the latest entry of each stage key.

    @returns: {(tx, tz): {stage key: {'status', 'plan', 'blocks', 'started', 'readback'}}}
    """
    from cell_registry import view_registry
    reg = view_registry()
    views = reg.view()
    out: dict = {cell: {} for cell in views}
    for e in reg.entries():
        status = 'undone' if e.undone and e.status == 'landed' else STATUS[e.status]
        out.setdefault(e.cell, {})[stage_key(e)] = {
            'status': status, 'plan': e.plan, 'blocks': e.n, 'started': e.ts,
            'readback': {'mismatches': e.mismatches} if e.status in ('landed', 'mismatched') else {},
            'note': (e.meta or {}).get('note', '')}
    for cell, view in views.items():
        label = out[cell].get('labels')
        if label and label['status'] in GOOD and not view.labels:
            label['status'] = 'invalidated'
    return out


def stage_time(v: dict) -> datetime | None:
    return parse_stamp(v.get('finished')) or parse_stamp((v.get('readback') or {}).get('checked')) \
        or parse_stamp(v.get('started'))


def events(stages: dict, since: datetime | None = None) -> list[dict]:
    """Every stage entry with a timestamp, oldest first: {when, cell, stage, status, blocks, mismatches, note}."""
    out = []
    for cell, sts in stages.items():
        for name, v in sts.items():
            when = stage_time(v)
            if when is None or (since and when < since):
                continue
            rb = v.get('readback') or {}
            out.append({'when': when, 'cell': cell, 'stage': name, 'status': v.get('status', '?'),
                        'blocks': v.get('blocks'), 'mismatches': rb.get('mismatches'),
                        'note': (v.get('note') or '')})
    return sorted(out, key=lambda e: (e['when'], e['cell'], e['stage']))


LAYER_KEYS = {'ground': ('ground-layer', 'ground'), 'trees': ('trees',), 'decor': ('decor',),
              'labels': ('labels',)}
GOOD = ('applied', 'verified')


def layer_status(sts: dict, layer: str):
    """Status of a layer from the latest-stamped of its aliases (hand-made cells say 'ground', later runs 'ground-layer')."""
    best = None
    for key in LAYER_KEYS[layer]:
        v = sts.get(key)
        if v is None:
            continue
        rank = (stage_time(v) or datetime.min, key == LAYER_KEYS[layer][0])
        if best is None or rank > best[0]:
            best = (rank, v.get('status'))
    return best[1] if best else None


def layer_marks(sts: dict) -> str:
    def mark(layer):
        s = layer_status(sts, layer)
        return '✓' if s in GOOD else {'applying': '!', 'undone': '–', None: '·'}.get(s, '⚠')
    return ' '.join(f'{n} {mark(n)}' for n in LAYER_KEYS)


def layers_applied(sts: dict) -> bool:
    return all(layer_status(sts, n) in GOOD for n in LAYER_KEYS)


def cell_footprint(cell, shared=None) -> dict:
    """Built vs unbuilt vector-map footprint area for a cell (#142).

    Swallows map / world errors the same way ``cell_gaps.residual_features`` does,
    so status and morning stay readable when the clip is missing.

    @param cell: (tx, tz)
    @param shared: optional ``cell_gaps.SharedInputs``; pass one instance for a pass over several cells
    @returns: ``{built_area, unbuilt_area, unbuilt, unbuilt_names}`` (zeros / empty on failure)
    """
    empty = {'built_area': 0, 'unbuilt_area': 0, 'unbuilt': [], 'unbuilt_names': []}
    try:
        from cell_features import footprint_progress
        loaded = {} if shared is None else {'idx': shared.index, 'covered': shared.covered}
        return footprint_progress(int(cell[0]), int(cell[1]), **loaded)
    except (OSError, ValueError, KeyError, RuntimeError, SystemExit):
        return empty


def format_footprint(fp: dict | None) -> str:
    """One-line built / unbuilt footprint summary for status rows and morning (#142).

    @param fp: from :func:`cell_footprint` / ``footprint_progress``
    @returns: e.g. ``400 built / 250 unbuilt (Fixture Hall, West Block)``
    """
    if not fp:
        return '0 built / 0 unbuilt'
    built = int(fp.get('built_area') or 0)
    unbuilt = int(fp.get('unbuilt_area') or 0)
    names = [str(n) for n in (fp.get('unbuilt_names') or []) if n]
    line = f'{built} built / {unbuilt} unbuilt'
    if names:
        line += f" ({', '.join(names)})"
    return line


# cell_gaps keys that describe the cell rather than name remaining work.
NOT_GAPS = ('done', 'footprint')


def gap_summary(cell, shared=None) -> str:
    """Authoritative: cell_gaps.cell_gaps (slow). '' when the cell is truly done.

    @param cell: (tx, tz)
    @param shared: optional ``cell_gaps.SharedInputs``; pass one instance for a pass over several cells
    """
    import cell_gaps
    g = cell_gaps.cell_gaps(cell, **({} if shared is None else {'shared': shared}))
    parts = [k.replace('_', ' ') if v is True else f"{k} {len(v) if isinstance(v, (list, tuple, set, dict)) else v}"
             for k, v in g.items() if v and k not in (*NOT_GAPS, 'in_flight', 'unbuilt_footprint')]
    if g.get('in_flight'):
        parts.insert(0, 'IN FLIGHT')
    fp = g.get('footprint')
    if fp and (fp.get('unbuilt_area') or fp.get('built_area')):
        parts.append('footprint ' + format_footprint(fp))
    elif g.get('unbuilt_footprint'):
        parts.append('unbuilt footprint: ' + ', '.join(str(n) for n in g['unbuilt_footprint']))
    return ', '.join(parts)


def read_json(path: Path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def lock_line() -> str:
    lk = read_json(LOCK)
    if not lk:
        return 'free'
    return f"HELD by {lk.get('owner')} since {lk.get('claimed_at')} (last heartbeat {lk.get('heartbeat_at')}): {lk.get('task')}"


def marker_cell():
    """Focus cell from the cell journal marker note (ticket #31)."""
    from cell_registry import view_registry
    return view_registry().marker_cell()


def fmt_event(e: dict, with_note: bool = False) -> str:
    bits = [e['when'].strftime('%d %b %H:%M'), f"{e['cell'][0]},{e['cell'][1]}", e['stage'], e['status']]
    if e['blocks'] is not None:
        bits.append(f"{e['blocks']} blocks")
    if e['mismatches']:
        bits.append(f"MISMATCHES {e['mismatches']}")
    line = '  ' + ' · '.join(bits)
    if with_note and e['note']:
        line += '\n      ' + e['note'].strip().replace('\n', ' ')[:200]
    return line


def cmd_status(stages: dict, gaps: bool = False) -> str:
    from cell_gaps import SharedInputs
    shared = SharedInputs()          # the map and built columns: loaded once, not once per cell
    here = marker_cell()
    lines = [f'MARKER (where work is): {here[0]},{here[1]}' if here else 'MARKER: none',
             f'LOCK: {lock_line()}', '']
    by_ring: dict[int, list] = {}
    for c in stages:
        by_ring.setdefault(ring(c), []).append(c)
    n_layers = n_done = 0
    for r in sorted(by_ring):
        cs = sorted(by_ring[r])
        la = [c for c in cs if layers_applied(stages[c])]
        n_layers += len(la)
        lines.append(f'Ring {r}: {len(la)}/{len(cs)} have ground+trees+decor+labels applied')
        for c in cs:
            flag = '▶' if c == here else ' '
            bad = sorted({n for n, v in stages[c].items() if v.get('status') in ('applying', 'applied-with-mismatches', 'unreadable')})
            row = f"  {flag} {c[0]:>3},{c[1]:<4} {layer_marks(stages[c])}"
            if bad:
                row += f"   ⚠ {', '.join(bad)}"
            fp = cell_footprint(c, shared)
            row += f'   footprint {format_footprint(fp)}'
            if gaps:
                g = gap_summary(c, shared)
                n_done += not g
                row += f"   {'DONE' if not g else 'gaps: ' + g}"
            lines.append(row)
    lines += ['', f'{n_layers}/{len(stages)} cells have all three layers applied (layers only; says nothing about houses, lumps, canopies).']
    lines.append(f'{n_done}/{len(stages)} pass cell_gaps (the real done-bar).' if gaps else
                 'Add --gaps for the real done-bar (cell_gaps.cell_gaps per cell, about 20 s). Cells the journal never mentions are not listed.')
    return '\n'.join(lines)


def cmd_since(stages: dict, since: datetime) -> str:
    ev = events(stages, since)
    cells = sorted({e['cell'] for e in ev})
    problems = [e for e in ev if e['mismatches'] or e['status'] in ('applying', 'applied-with-mismatches')]
    lines = [f'SINCE {since:%Y-%m-%d %H:%M}: {len(ev)} journal entries across {len(cells)} cells'
             + (f' ({", ".join(f"{a},{b}" for a, b in cells)})' if cells else '')]
    if problems:
        lines.append('PROBLEMS:')
        lines += [fmt_event(e, True) for e in problems]
    lines.append('ACTIVITY (oldest first):')
    lines += [fmt_event(e) for e in ev] or ['  nothing recorded']
    return '\n'.join(lines)


def run_log_blocks(since: datetime | None = None) -> list[str]:
    if not RUN_LOG.exists():
        return []
    blocks = re.split(r'(?m)^(?=## )', RUN_LOG.read_text())
    out = []
    for b in blocks:
        m = re.match(r'## (\d{4}-\d\d-\d\d \d\d:\d\d)', b)
        if m and (since is None or datetime.fromisoformat(m[1]) >= since):
            out.append(b.rstrip())
    return out


def cmd_log(stages: dict, args) -> str:
    cell = tuple(int(v) for v in args.cell.split(','))
    sts = stages.get(cell, {})
    here = marker_cell()
    block = [f'## {datetime.now():%Y-%m-%d %H:%M} — cell {cell[0]},{cell[1]}',
             f'- Did: {args.did}',
             f'- Layers now: {layer_marks(sts)}  ({"all applied" if layers_applied(sts) else "NOT all applied"})']
    for look in args.look or []:
        block.append(f'- Look at: {look}')
    for prob in args.problem or []:
        block.append(f'- Problem / open: {prob}')
    block.append(f"- Marker: {f'{here[0]},{here[1]}' if here else 'none'} · lock: {'free' if not read_json(LOCK) else 'HELD'}")
    text = '\n'.join(block)
    RUN_LOG.parent.mkdir(parents=True, exist_ok=True)
    if not RUN_LOG.exists():
        RUN_LOG.write_text('# Run log\n\nOne block per finished cell, newest last. Written by the orchestrator via '
                           '`scripts/site_status.py log`. Read with `site_status.py morning`.\n')
    with RUN_LOG.open('a') as fh:
        fh.write('\n' + text + '\n')
    return text


def stale_ground_lines(cells) -> list[str]:
    """Cells whose ground is older than a feature landed on it, with the cause and the redo (task 285).

    Information only: the ground stays done and nothing queues the redo (task 798).

    @param cells: cells to check
    @returns: report lines (empty when every ground is current)
    """
    from cell_readiness import ground_redo_command, stale_ground
    from cell_registry import view_registry
    reg = view_registry()
    lines = []
    for c in sorted(cells):
        stale = stale_ground(reg, c)
        if stale:
            lines += [f'  {c[0]},{c[1]}  {cause}' for cause in stale['causes']]
            lines.append(f'  {c[0]},{c[1]}  redo only if the owner agrees: {ground_redo_command(c, stale)}')
    return lines


def load_budget_records() -> list[dict]:
    """Budget verdicts written by ``site_lock.run`` when a budget was set.

    @returns: one dict per well-formed line (blank and broken lines skipped)
    """
    if not RUN_BUDGET.exists():
        return []
    records = []
    for line in RUN_BUDGET.read_text(encoding='utf-8').splitlines():
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(record, dict):
            records.append(record)
    return records


def over_budget_lines(since: datetime | None) -> list[str]:
    """Builds that took 8 minutes or more, for the morning report.

    @param since: keep records at or after this time; a year of 1970 or earlier means all of them
    @returns: report lines (empty when none qualify)
    """
    lines = []
    filtering = since is not None and since.year > 1970
    for record in load_budget_records():
        elapsed = record.get('elapsed_sec')
        if not isinstance(elapsed, (int, float)) or elapsed < BUDGET_REPORT_SEC:
            continue
        if filtering:
            stamped = parse_stamp(record.get('ts'))
            if stamped is None or stamped < since:
                continue
        cell = record.get('cell') or '?'
        verdict = record.get('verdict') or '?'
        task = record.get('task') or ''
        lines.append(f'  {cell}  {elapsed:.0f}s  {verdict}  {task}')
    return lines


def cmd_morning(stages: dict, since: datetime | None) -> str:
    since = since or datetime.fromtimestamp(0)
    blocks = run_log_blocks(since)
    looks = [ln[2:].strip() for b in blocks for ln in b.splitlines() if ln.startswith('- Look at:')]
    probs = [ln[2:].strip() for b in blocks for ln in b.splitlines() if ln.startswith('- Problem')]
    lines = ['MORNING REPORT' + (f' (since {since:%Y-%m-%d %H:%M})' if since.year > 1970 else ''), '',
             f'Marker: {marker_cell()} · Lock: {lock_line()}', '']
    lines += [f'RUN LOG: {len(blocks)} cell entr{"y" if len(blocks) == 1 else "ies"}']
    lines += blocks or ['  (no run-log entries: use `site_status.py since` for raw stage activity)']
    if probs:
        lines += ['', 'PROBLEMS / OPEN:'] + [f'  {p}' for p in probs]
    budgets = over_budget_lines(since)
    if budgets:
        lines += ['', 'OVER BUDGET (8 minutes or more):'] + budgets
    if looks:
        lines += ['', 'NEEDS YOUR EYE:'] + [f'  {l}' for l in looks]
    stale = stale_ground_lines(stages)
    if stale:
        lines += ['', 'STALE GROUND (a feature landed after the ground; it stays done):'] + stale
    lines += ['', 'FOOTPRINT (built vs unbuilt vector-map area per cell):']
    any_fp = False
    from cell_gaps import SharedInputs
    shared = SharedInputs()          # the map and built columns: loaded once, not once per cell
    for c in sorted(stages):
        fp = cell_footprint(c, shared)
        if not (fp.get('built_area') or fp.get('unbuilt_area')):
            continue
        any_fp = True
        lines.append(f"  {c[0]},{c[1]}  {format_footprint(fp)}")
    if not any_fp:
        lines.append('  (no building footprint overlapping journal cells)')
    lines += ['', cmd_since(stages, since)]
    return '\n'.join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('status'); p.add_argument('--gaps', action='store_true')
    p = sub.add_parser('since'); p.add_argument('when')
    p = sub.add_parser('morning'); p.add_argument('--since')
    p = sub.add_parser('log')
    p.add_argument('--cell', required=True)
    p.add_argument('--did', required=True)
    p.add_argument('--look', action='append')
    p.add_argument('--problem', action='append')
    a = ap.parse_args(argv)
    stages = load_stages()
    if a.cmd == 'status':
        print(cmd_status(stages, a.gaps))
    elif a.cmd == 'since':
        w = parse_stamp(a.when)
        if not w:
            sys.exit('give a time like "2026-10-15 17:00"')
        print(cmd_since(stages, w))
    elif a.cmd == 'log':
        print(cmd_log(stages, a))
    else:
        print(cmd_morning(stages, parse_stamp(a.since) if a.since else None))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
