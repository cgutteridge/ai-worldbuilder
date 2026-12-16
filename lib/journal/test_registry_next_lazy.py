"""Lazy selection equivalence, readiness counts and observable progress (#540)."""
from __future__ import annotations

import contextlib
from dataclasses import replace
import io
from pathlib import Path
import random
from typing import Any
import unittest
from unittest import mock

import cellmath
from cell_journal import CellRegistry, CellView, FeatureState
import registry_next as N
from test_registry_next import NextTaskTest


# Frozen pre-540 eager selector: keep selection and result construction independent
# from the production selector so the full returned task dictionaries are compared.
def eager_next(registry: CellRegistry | None = None, *, root: Path | None = None,
              policy=None, exclude=(), cell: tuple[int, int] | None = None) -> dict[str, Any] | None:
    """Read-only deterministic selection over validated readiness and journal work.

    ``cell`` scopes the pick to that one cell (what ``next`` would do there); a finished
    cell then returns ``{'kind': 'complete'}`` instead of None.

    ``needs-prep`` names an unready selected cell. Unattended callers log its reasons
    and pass explicit run-local exclusions on their next call. ``blocked`` means
    unfinished cells remain but all are held/excluded; None means all complete/empty.
    No candidate generation, extraction, ghost application or marker movement occurs.
    """
    reg = registry or N.view_registry(root)
    views = reg.view()
    if cell is not None:
        views = {tuple(cell): reg.cell(tuple(cell))}
    if not views:
        return None
    if policy is None:
        from readiness_evidence import policy_for
        policy = policy_for(reg)
    excluded = set(exclude)
    reports = {c: policy.check(c, inspect_candidates=False) for c in views}
    pending = {c: v for c, v in views.items() if not reports[c]['complete']}
    eligible = [c for c, v in pending.items() if not v.hold and c not in excluded]
    if not eligible:
        if pending:
            return {'kind': 'blocked', 'cells': [cellmath.cell_id(c) for c in sorted(pending)],
                    'reasons': {cellmath.cell_id(c): reports[c]['blockers'] or ['excluded for this run']
                                for c in sorted(pending)}}
        return {'kind': 'complete', 'cell': cellmath.cell_id(cell)} if cell is not None else None
    home, marker = cellmath.home_cell(), reg.marker_cell()

    def order(c):
        distance = cellmath.ring_distance(c, home)
        ring = cellmath.ring_cells(distance, home)
        return (c != marker, distance, ring.index(c) if c in ring else 0, c)

    cell = min(eligible, key=order)
    report, v = reports[cell], views[cell]
    if not report['ready']:
        task = {'kind': 'needs-prep', 'cell': cellmath.cell_id(cell), 'reasons': report['blockers'],
                'clip_coverage': report.get('clip_coverage'),
                'aerial_coverage': report.get('aerial_coverage'),
                'next_actions': report.get('next_actions', [])}
        if report.get('ground_stale'):
            task.update(stale=list(report['ground_stale']), command=report['ground_redo'])
        return task
    effective = replace(v, trees=report['trees_current'], decor=report['decor_current'])
    work = N._undone_work_in_cell(effective, report)
    if work:
        return work[0]
    if report.get('deferred'):
        from cell_registry import deferred_group_lines
        return {'kind': 'needs-prep', 'cell': cellmath.cell_id(cell),
                'reasons': deferred_group_lines(report['deferred'])}
    if v.marker:
        return {'kind': 'marker-clear', 'cell': cellmath.cell_id(cell)}
    # An unfinished journal invariant must never be reported as an idle queue.
    return {'kind': 'needs-prep', 'cell': cellmath.cell_id(cell), 'reasons': list(v.left)}



class EagerJournalEquivalenceTest(NextTaskTest):
    """Run the existing real-journal scenarios against both selectors."""

    def setUp(self):
        super().setUp()
        lazy_next = N.next_task

        def compare(*args, **kwargs):
            expected = eager_next(*args, **kwargs)
            actual = lazy_next(*args, **kwargs)
            self.assertEqual(actual, expected)
            return actual

        patch = mock.patch.object(N, 'next_task', side_effect=compare)
        patch.start()
        self.addCleanup(patch.stop)


class LazySelectionTest(unittest.TestCase):
    def setUp(self):
        cellmath.reload_grid({'cell': {'size': 128, 'home': [0, 0]}})
        self.addCleanup(cellmath.reload_grid)
        # Selection order is compared against the eager reference here; refused redos (task 592) are
        # covered in test_registry_next, and these mock registries cannot answer a preflight.
        refusals = mock.patch.object(N, 'redo_refusals', return_value=[])
        refusals.start()
        self.addCleanup(refusals.stop)

    def registry(self, views, marker=None):
        reg = mock.Mock()
        reg.view.return_value = views
        reg.cell.side_effect = lambda cell: views.get(cell, CellView(cell))
        reg.marker_cell.return_value = marker
        return reg

    def report(self, **changes):
        return dict(complete=False, ready=False, blockers=['validation required'],
                    trees_current=False, decor_current=False, **changes)

    def policy(self, reports):
        policy = mock.Mock()
        policy.check.side_effect = lambda cell, **kw: reports[cell]
        return policy

    def cells(self, count):
        cells = []
        radius = 0
        while len(cells) < count:
            cells.extend(cellmath.ring_cells(radius))
            radius += 1
        return cells[:count]

    def test_early_unready_result_checks_one_cell_at_all_scales(self):
        for count in (389, 778, 1945):
            with self.subTest(count=count):
                cells = self.cells(count)
                # A journal done flag never substitutes for current readiness.
                views = {c: CellView(c, done=True) for c in reversed(cells)}
                policy = self.policy({c: self.report() for c in cells})
                task = N.next_task(self.registry(views), policy=policy)
                self.assertEqual((task['kind'], task['cell']), ('needs-prep', '0,0'))
                self.assertEqual(policy.check.call_args_list,
                                 [mock.call((0, 0), inspect_candidates=False)])

    def test_complete_and_blocked_results_audit_every_necessary_cell(self):
        cells = self.cells(389)
        for mode in ('complete', 'held', 'excluded', 'mixed-complete'):
            with self.subTest(mode=mode):
                views = {c: CellView(c, hold='flood' if mode == 'held' else None)
                         for c in cells}
                reports = {c: {**self.report(), 'complete': mode in ('complete', 'mixed-complete')}
                           for c in cells}
                policy = self.policy(reports)
                exclude = set(cells) if mode in ('excluded', 'mixed-complete') else ()
                task = N.next_task(self.registry(views), policy=policy, exclude=exclude)
                if mode in ('complete', 'mixed-complete'):
                    self.assertIsNone(task)
                else:
                    self.assertEqual(task['kind'], 'blocked')
                    self.assertEqual(len(task['cells']), len(cells))
                self.assertEqual(policy.check.call_count, len(cells))
                self.assertEqual({c.args[0] for c in policy.check.call_args_list}, set(cells))

    def test_holds_and_exclusions_do_not_delay_an_eligible_early_result(self):
        views = {(0, 0): CellView((0, 0), hold='flood'),
                 (0, -1): CellView((0, -1)), (1, -1): CellView((1, -1))}
        policy = self.policy({c: self.report() for c in views})
        task = N.next_task(self.registry(views, marker=(0, 0)), policy=policy, exclude={(0, -1)})
        self.assertEqual(task['cell'], '1,-1')
        self.assertEqual(policy.check.call_args_list, [mock.call((1, -1), inspect_candidates=False)])

    def test_named_unregistered_cell_checks_only_itself(self):
        reg = self.registry({(0, 0): CellView((0, 0))})
        policy = self.policy({(7, 9): self.report()})
        self.assertEqual(N.next_task(reg, policy=policy, cell=(7, 9))['cell'], '7,9')
        self.assertEqual(policy.check.call_args_list, [mock.call((7, 9), inspect_candidates=False)])

    def test_differential_generated_views_reports_markers_and_exclusions(self):
        rng = random.Random(540)
        cells = self.cells(25)
        for case in range(200):
            with self.subTest(case=case):
                rng.shuffle(cells)
                marker = rng.choice([None, *cells])
                views, reports = {}, {}
                for c in cells:
                    views[c] = CellView(c, ground=rng.choice(('ghost', 'generated')),
                                        trees=True, decor=True, done=True,
                                        marker=c == marker, hold=rng.choice((None, None, 'flood')),
                                        features=(FeatureState('hall', rng.choice(('built', 'planned'))),),
                                        left=('journal invariant unfinished',))
                    reports[c] = {**self.report(), 'ready': rng.choice((False, True)),
                                  'complete': rng.choice((False, True)),
                                  'blockers': rng.choice(([], ['map changed'], ['hold: flood'])),
                                  'trees_current': rng.choice((False, True)),
                                  'decor_current': rng.choice((False, True)),
                                  'deferred': rng.choice(([], [{'id': 'large-garden', 'reason': 'wait'}])),
                                  'ground_stale': rng.choice(([], ['feature landed after ground'])),
                                  'ground_redo': 'redo ground', 'clip_coverage': .5,
                                  'aerial_coverage': .25, 'next_actions': ['prepare']}
                reg, policy = self.registry(views, marker), self.policy(reports)
                exclude = set(rng.sample(cells, rng.randrange(len(cells) + 1)))
                named = None if case % 2 else rng.choice(cells)
                self.assertEqual(N.next_task(reg, policy=policy, exclude=exclude, cell=named),
                                 eager_next(reg, policy=policy, exclude=exclude, cell=named))

    def test_progress_tracks_work_throttles_and_flushes_stderr(self):
        cells = self.cells(4)
        policy = self.policy({c: {**self.report(), 'complete': True} for c in cells})
        ticks = iter((0, 0, 1, 1, 6, 6, 7, 7, 12, 12))
        with mock.patch.object(N.time, 'monotonic', side_effect=lambda: next(ticks)), \
                mock.patch('registry_next.print') as output:
            self.assertIsNone(N.next_task(self.registry({c: CellView(c) for c in cells}),
                                          policy=policy, progress=True))
        lines = [call.args[0] for call in output.call_args_list]
        self.assertEqual(len(lines), 4)
        self.assertIn('stage=readiness event=cell-start cell=0,0 cells_done=0/4 elapsed_s=0.0', lines[0])
        self.assertIn('event=cell-complete cell=0,-1 cells_done=2/4 elapsed_s=6.0', lines[1])
        self.assertIn('event=cell-complete cell=1,0 cells_done=4/4 elapsed_s=12.0', lines[2])
        self.assertIn('stage=audit event=complete cell=- cells_done=4/4 elapsed_s=12.0', lines[3])
        self.assertTrue(all(call.kwargs == {'file': N.sys.stderr, 'flush': True}
                            for call in output.call_args_list))

    def test_progress_is_optional_and_counts_only_checked_cells(self):
        cells = self.cells(389)
        reg = self.registry({c: CellView(c) for c in cells})
        policy = self.policy({c: self.report() for c in cells})
        err, out = io.StringIO(), io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(out):
            expected = N.next_task(reg, policy=policy)
        self.assertEqual((out.getvalue(), err.getvalue()), ('', ''))
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(out):
            actual = N.next_task(reg, policy=policy, progress=True)
        self.assertEqual(actual, expected)
        self.assertEqual(out.getvalue(), '')
        self.assertIn('stage=selection event=complete cell=0,0 cells_done=1/389', err.getvalue())


if __name__ == '__main__':
    unittest.main()
