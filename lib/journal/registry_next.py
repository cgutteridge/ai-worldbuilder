"""Deterministic ``next`` work picker for the cell registry (ticket #31).

Read-only and idempotent: the next undone registry item (ISSUES.txt / I-nnn no
longer steers this; snags live in ``registry/issues.json`` / ``registry/issues-closed.json`` via ``scripts/issues.py``
and never block a cell — ticket #121).

Cell choice: marker cell if not DONE, else nearest undone non-held cell to the
configured home cell (Chebyshev distance, then clockwise ring order from north), over the
cell journal views (``CellRegistry.view()``).
Unready cells return needs-prep before any build. A planned feature that shares map refs with a
landed plan is never offered (#587): ``next`` skips it, and a cell left with nothing but such features
(its ground, trees and decor wait on them) is reported ``blocked`` for the owner with the exact
dismiss-feature and element_undo commands, once no other cell has work. Prepared-cell order is features (by id,
built on the lidar ghost ground) → ground (once, fitted around the landed features; task 286) →
stream (the water step of each open mapped waterway, #726) → trees → decor → labels →
marker-clear. A built layer is never offered again (task 798): a redo starts only when the owner
agrees or a sherlock review calls for it. A stream step whose pools wait on another cell's, on terrain or on lidar heights
is not offered; the cell is not complete until that lands. A cell with no planned features gets its
ground first. Callers explicitly exclude blocked cells.

The build task raises the marker; ``next`` does not.
"""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import sys
import time
from typing import Any

import cellmath
from cell_journal import CellRegistry, CellView
from cell_registry import view_registry


def _undone_work_in_cell(v: CellView, report: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Ordered remaining work items inside one cell (excluding holds).

    Features come first, on the ghost ground, then the cell's ground once (task 286), so ground
    fits around finished features instead of being redone.

    @param v: the cell's journal view
    @param report: the cell's readiness report
    @returns: list of task dicts
    """
    if v.hold:
        return []
    cid = cellmath.cell_id(v.cell)
    out: list[dict[str, Any]] = []
    unsupported = (report or {}).get('not_built_yet', {})
    for feat in v.features:
        if feat.status not in ('built', 'retired-candidate') and feat.id not in unsupported:
            out.append({
                'kind': 'feature',
                'cell': cid,
                'feature': feat.id,
                'status': feat.status,
                'name': feat.id,
            })
    if v.ground != 'generated':
        out.append({'kind': 'layer', 'cell': cid, 'layer': 'ground'})
        return out  # ground once, after the features; trees and decor wait for it
    ways = [step['way'] for step in (report or {}).get('streams', ()) if step['status'] == 'pending']
    if ways:
        from cell_readiness import stream_command
        out.append({'kind': 'stream', 'cell': cid, 'ways': ways, 'command': stream_command(v.cell)})
    if not v.trees:
        out.append({'kind': 'layer', 'cell': cid, 'layer': 'trees'})
    if not v.decor:
        out.append({'kind': 'layer', 'cell': cid, 'layer': 'decor'})
    if not v.labels:
        out.append({'kind': 'layer', 'cell': cid, 'layer': 'labels'})
    return out


def unplanned_footprint_candidates(reg: CellRegistry, cid: str) -> list[dict[str, Any]]:
    """Vector-map buildings still missing a ``plan_feature`` / feature build (#140).

    Uses ``propose_feature_candidates`` (same as ``propose-features``), then drops
    ids already on the cell plan, planned in another cell (task 288), covered by a plan's map refs
    (task 293) or deliberately dismissed.

    @param reg: cell journal
    @param cid: ``tx,tz``
    @returns: candidate dicts each with an ``id`` plan key
    @raises RuntimeError: when propose-features fails for a reason other than no world
    """
    import cell_registry as CR  # noqa: WPS433
    cell = cellmath.parse_cell(cid)
    items = CR.drop_covered_candidates(reg, cell, CR.propose_feature_candidates(cid))
    skip = {f.id for f in reg.cell(cell).features} | reg.plan_dismissed_ids(cell)
    out: list[dict[str, Any]] = []
    for item, fid in zip(items, CR.plan_ids_for_candidates(reg, cell, items)):
        if fid in skip:
            continue
        out.append({'id': fid, **item})
    return out


def describe_uncovered(candidates: list[dict[str, Any]]) -> str:
    """Plain words for footprints no planned or built feature covers ('' when none).

    @param candidates: from :func:`unplanned_footprint_candidates`
    @returns: e.g. ``41 building footprints in 4 groups not covered by any planned or built feature (...)``
    """
    if not candidates:
        return ''
    refs = sorted({str(r) for c in candidates for r in c.get('refs') or ()})
    shown = ', '.join(refs[:8]) + (f', ... {len(refs) - 8} more' if len(refs) > 8 else '')
    return (f'{len(refs)} building footprint{"s" if len(refs) != 1 else ""} in '
            f'{len(candidates)} group{"s" if len(candidates) != 1 else ""} not covered by any '
            f'planned or built feature ({shown})')


def needs_clip_coverage(reg: CellRegistry, cell: tuple[int, int]) -> dict[str, Any] | None:
    """Undismissed incomplete query coverage, shared by next and verify.

    @param reg: cell journal
    @param cell: (tx, tz)
    @returns: needs-clip-coverage task, or None when complete or dismissed
    """
    from cell_features import clip_coverage
    if reg.clip_coverage_dismissed(cell):
        return None
    fraction = clip_coverage(cell)
    if fraction >= 1:
        return None
    return {'kind': 'needs-clip-coverage', 'cell': cellmath.cell_id(cell), 'clip_coverage': fraction}


class _ScanProgress:
    """Throttled stderr observations of completed work, never timer heartbeats."""

    def __init__(self, enabled):
        self.enabled = enabled
        self.started = time.monotonic()
        self.last = None
        self.done = 0
        self.total = 0

    def emit(self, stage, event, cell=None, *, force=False):
        if not self.enabled:
            return
        now = time.monotonic()
        if not force and self.last is not None and now - self.last < 5:
            return
        cid = cellmath.cell_id(cell) if cell is not None else '-'
        print(f'next: stage={stage} event={event} cell={cid} '
              f'cells_done={self.done}/{self.total} elapsed_s={now - self.started:.1f}',
              file=sys.stderr, flush=True)
        self.last = now

    def check(self, policy, cell):
        self.emit('readiness', 'cell-start', cell)
        report = policy.check(cell, inspect_candidates=False)
        self.done += 1
        self.emit('readiness', 'cell-complete', cell)
        return report


def _drop_overlapping(reg: CellRegistry, cell: tuple[int, int], work: list[dict[str, Any]],
                      cache: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split a cell's work into offerable items and planned features overlapping a landed plan (#587).

    The overlap evidence (landed plans' map refs) is computed once per ``reg`` and only when a
    cell actually has an unbuilt feature to offer, so ``next`` stays cheap.

    @param reg: cell journal
    @param cell: (tx, tz)
    @param work: from :func:`_undone_work_in_cell`
    @param cache: per-call scratch dict holding the overlap index under ``'overlaps'``
    @returns: ``(work without the overlapping features, owner-needed overlap rows)``
    """
    features = [w['feature'] for w in work if w['kind'] == 'feature']
    if not features:
        return work, []
    import cell_registry as CR  # noqa: WPS433
    if 'overlaps' not in cache:
        cache['overlaps'] = CR.landed_overlaps(reg)
    rows = CR.overlap_rows(reg, cellmath.cell_id(cell), cache['overlaps'], features)
    if not rows:
        return work, []
    bad = {r['feature'] for r in rows}
    return [w for w in work if not (w['kind'] == 'feature' and w['feature'] in bad)], rows


def _with_skipped(task: dict[str, Any], skipped: list[dict[str, Any]]) -> dict[str, Any]:
    """Attach the overlap rows ``next`` skipped on the way to ``task`` (#587).

    @param task: the chosen task
    @param skipped: overlap rows from cells passed over
    @returns: ``task`` (with ``overlap_skipped`` when anything was skipped)
    """
    if skipped:
        task['overlap_skipped'] = skipped
    return task


def next_task(registry: CellRegistry | None = None, *, root: Path | None = None,
              policy=None, exclude=(), cell: tuple[int, int] | None = None,
              progress: bool = False) -> dict[str, Any] | None:
    """Read-only deterministic selection over validated readiness and journal work.

    ``cell`` scopes the pick to that one cell (what ``next`` would do there); a finished
    cell then returns ``{'kind': 'complete'}`` instead of None.

    ``needs-prep`` names an unready selected cell. Unattended callers log its reasons
    and pass explicit run-local exclusions on their next call. ``blocked`` means
    unfinished cells remain but all are held/excluded; None means all complete/empty.
    Readiness is evaluated lazily in marker/radial order, never inferred from journal
    ``done``. Held/excluded cells need checks only when producing the full blocked/idle
    verdict. Worst case still checks every cell. ``progress`` enables flushed, throttled
    stderr observations at actual readiness boundaries; stdout is unchanged.
    No candidate generation, extraction, ghost application or marker movement occurs.
    """
    scan = _ScanProgress(progress)
    reg = registry or view_registry(root)
    views = reg.view()
    if cell is not None:
        views = {tuple(cell): reg.cell(tuple(cell))}
    scan.total = len(views)
    if not views:
        scan.emit('audit', 'complete', force=True)
        return None
    if policy is None:
        from readiness_evidence import policy_for
        policy = policy_for(reg)
    excluded = set(exclude)
    home, marker = cellmath.home_cell(), reg.marker_cell()

    def order(c):
        distance = cellmath.ring_distance(c, home)
        ring = cellmath.ring_cells(distance, home)
        return (c != marker, distance, ring.index(c) if c in ring else 0, c)

    eligible = [c for c, v in views.items() if not v.hold and c not in excluded]
    selected = None
    work: list[dict[str, Any]] = []
    overlap_blocked: dict[tuple[int, int], list[dict[str, Any]]] = {}
    skipped: list[dict[str, Any]] = []
    stream_waiting: dict[tuple[int, int], list[str]] = {}
    overlap_cache: dict[str, Any] = {}
    for candidate in sorted(eligible, key=order):
        # Report a mechanical journal cleanup before offering its obsolete builder.
        retired = [f for f in views[candidate].features if f.retirement]
        if retired:
            from plan_lifecycle import retirement_task
            feature = retired[0]
            return _with_skipped(retirement_task(reg, candidate, feature.id, feature.retirement),
                                 skipped)
        report = scan.check(policy, candidate)
        if report['complete']:
            continue
        if report['ready']:
            work = _undone_work_in_cell(replace(views[candidate], trees=report.get('trees_done', report['trees_current']),
                                                decor=report.get('decor_done', report['decor_current']),
                                                labels=report.get('labels_done', views[candidate].labels)), report)
            work, stuck = _drop_overlapping(reg, candidate, work, overlap_cache)
            skipped += stuck
            if stuck and not any(w['kind'] == 'feature' for w in work):
                overlap_blocked[candidate] = stuck       # ground/trees/decor wait on those features
                continue
            if (not work and report.get('streams') and not views[candidate].marker
                    and not report.get('deferred')):
                from cell_readiness import stream_text
                stream_waiting[candidate] = [stream_text(step) for step in report['streams']]
                continue                                 # only another cell's stream step, terrain or lidar can move it
        selected = candidate
        break
    if selected is None:
        # No selectable work: audit skipped cells to distinguish complete from blocked,
        # and retain every unfinished cell's original blockers in canonical order.
        pending = {}
        for candidate, v in views.items():
            if v.hold or candidate in excluded:
                report = scan.check(policy, candidate)
                if not report['complete']:
                    pending[candidate] = report
        scan.emit('audit', 'complete', force=True)
        if pending or overlap_blocked or stream_waiting:
            reasons = {cellmath.cell_id(c): pending[c]['blockers'] or ['excluded for this run'] for c in pending}
            for c, rows in overlap_blocked.items():
                reasons[cellmath.cell_id(c)] = [
                    f"planned feature {r['feature']} overlaps landed plan {r['landed']}: owner decision needed"
                    for r in rows]
            for c, lines in stream_waiting.items():
                reasons[cellmath.cell_id(c)] = lines
            blocked = {'kind': 'blocked',
                       'cells': sorted(reasons, key=lambda cid: cellmath.parse_cell(cid)),
                       'reasons': dict(sorted(reasons.items(), key=lambda kv: cellmath.parse_cell(kv[0])))}
            if skipped:
                blocked['overlaps'] = skipped
            if stream_waiting:
                blocked['streams_waiting'] = [f'cell {cellmath.cell_id(c)}: {line}'
                                              for c, lines in sorted(stream_waiting.items()) for line in lines]
            return blocked
        return {'kind': 'complete', 'cell': cellmath.cell_id(cell)} if cell is not None else None
    cell, v = selected, views[selected]
    scan.emit('selection', 'complete', cell, force=True)
    if not report['ready']:
        task = {'kind': 'needs-prep', 'cell': cellmath.cell_id(cell), 'reasons': report['blockers'],
                'clip_coverage': report.get('clip_coverage'),
                'aerial_coverage': report.get('aerial_coverage'),
                'next_actions': report.get('next_actions', [])}
        return _with_skipped(task, skipped)
    if work:
        how = report.get('roof_hints', {}).get(work[0].get('feature'))
        return _with_skipped({**work[0], 'how': how} if how else work[0], skipped)
    if report.get('deferred'):
        from cell_registry import deferred_group_lines
        return _with_skipped({'kind': 'needs-prep', 'cell': cellmath.cell_id(cell),
                              'reasons': deferred_group_lines(report['deferred'])}, skipped)
    if v.marker:
        return _with_skipped({'kind': 'marker-clear', 'cell': cellmath.cell_id(cell)}, skipped)
    # An unfinished journal invariant must never be reported as an idle queue.
    return _with_skipped({'kind': 'needs-prep', 'cell': cellmath.cell_id(cell), 'reasons': list(v.left)}, skipped)


def format_next(task: dict[str, Any] | None) -> str:
    """Human-readable one-liner for a next task, plus any overlap-skipped features (#587).

    @param task: from :func:`next_task`
    @returns: text
    """
    text = _format_task(task)
    if task and task.get('overlap_skipped'):
        from cell_registry import format_overlap_rows
        text += '\n' + '\n'.join(['  skipped (not offered; owner decides):']
                                  + format_overlap_rows(task['overlap_skipped'], indent='    '))
    return text


def _format_task(task: dict[str, Any] | None) -> str:
    """One-liner for the chosen task.

    @param task: from :func:`next_task`
    @returns: text
    """
    if task is None:
        return 'next: (nothing — registry idle)'
    if task.get('kind') == 'feature':
        return (
            f"next: feature {task['feature']} in cell {task['cell']} "
            f"(status={task.get('status')})"
        ) + (f"\n  build: {task['how']}" if task.get('how') else '')
    if task.get('kind') == 'retired-candidate':
        return (f"next: retired-candidate {task['feature']} in cell {task['cell']}: {task['reason']}"
                f"\n  clear: {task['command']}")
    if task.get('kind') == 'needs-prep':
        return f"next: needs-prep in cell {task['cell']}: " + '; '.join(task['reasons'])
    if task.get('kind') == 'stream':
        return (f"next: stream water in cell {task['cell']} ({', '.join(task['ways'])})"
                f"\n  run: {task['command']}")
    if task.get('kind') == 'complete':
        return f"next: (nothing in cell {task['cell']} — complete)"
    if task.get('kind') == 'blocked':
        if task.get('overlaps'):
            from cell_registry import format_overlap_rows
            return '\n'.join(['next: blocked (unfinished cells are held or excluded for this run, or need the '
                              'owner: planned features overlap a landed plan)']
                             + format_overlap_rows(task['overlaps']))
        return '\n    '.join(['next: blocked (unfinished cells are held or excluded for this run)',
                              *task.get('streams_waiting', ())])
    if task.get('kind') == 'marker-clear':
        return f"next: marker-clear in cell {task['cell']}"
    return f"next: cell {task['cell']} {task['layer']}"
