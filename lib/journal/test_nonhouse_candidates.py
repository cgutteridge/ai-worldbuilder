"""Differential and bounded-work fixtures for non-house candidate discovery."""
from __future__ import annotations

from types import SimpleNamespace
import unittest
from unittest import mock

import cell_features as cf
from cell_features import (COVERED_FRAC, HOMES, MIN_COLUMNS, OUTBUILDINGS, TOUCH_GAP,
                           _building_item, _gap, _WHOLE, home_cell)
from cell_journal import Note, Undo
from coverage import osm_ref, scan_polygon, scan_polygon_spans
from feature_coverage import FeatureCoverage
from journal_testkit import JournalWorld
from readiness_evidence import LocalEvidence


def rectangle(x0, z0, x1, z1):
    """One synthetic polygon ring."""
    return [[(x0, z0), (x1, z0), (x1, z1), (x0, z1)]]


def original_expand(seeds: list, idx, covered: set) -> list:
    """Grow ``seeds`` with unbuilt same-tag non-house buildings that touch the set (any cell).

    Each member keeps its own home cell. :func:`_package_unbuilt` groups only
    members that share a home, so a shop whose majority cell is next door is
    not pulled into this cell (#288 / #433).

    @param seeds: unbuilt non-house items overlapping the cell being planned
    @param idx: OSM index
    @param covered: feature-build columns
    @returns: seeds plus touching same-tag members from other cells
    """
    if not seeds:
        return seeds
    by_ref = {s['ref']: s for s in seeds}
    pool: list = []
    for rings, p in idx.buildings:
        if p.get('building') in OUTBUILDINGS or p.get('building') in HOMES:
            continue
        ref = osm_ref(p)
        if ref in by_ref:
            continue
        full = list(scan_polygon(rings, _WHOLE))
        if len(full) < MIN_COLUMNS:
            continue
        if sum(c in covered for c in full) >= COVERED_FRAC * len(full):
            continue
        pool.append(_building_item(rings, p, area=len(full), home=home_cell(full)))
    active = list(seeds)
    changed = True
    while changed:
        changed = False
        for cand in pool:
            if cand['ref'] in by_ref:
                continue
            tag = cand['p'].get('building')
            if any(o['p'].get('building') == tag and _gap(cand['bbox'], o['bbox']) <= TOUCH_GAP
                   for o in active):
                by_ref[cand['ref']] = cand
                active.append(cand)
                changed = True
    return list(by_ref.values())


class NonhouseCandidatesTest(unittest.TestCase):
    def setUp(self):
        self.providers = mock.patch.multiple(cf, for_footprint=mock.DEFAULT, pictures_for=mock.DEFAULT)
        providers = self.providers.start()
        self.addCleanup(self.providers.stop)
        providers['for_footprint'].return_value = []
        providers['pictures_for'].return_value = [{'source': 'synthetic-register', 'id': 'photo'}]

    def index(self):
        # Reversed order forces another expansion pass. The distant hall is large
        # but disconnected; the long spanning neighbour keeps whole-area/home rules.
        buildings = [(rectangle(150, 10, 170, 30), {'building': 'retail', 'osm_way_id': '3'}),
                     (rectangle(130, 10, 150, 30), {'building': 'retail', 'osm_way_id': '2'}),
                     (rectangle(110, 10, 130, 30), {'building': 'retail', 'osm_way_id': '1'}),
                     (rectangle(110, 60, 600, 80), {'building': 'university', 'osm_way_id': '4'}),
                     (rectangle(60, 20, 80, 40), {'building': 'church', 'osm_way_id': '5'}),
                     (rectangle(900, 900, 1500, 1500), {'building': 'retail', 'osm_way_id': '6'})]
        return SimpleNamespace(buildings=buildings, streets=[], areas=[
            (rectangle(125, 128, 135, 140), {'natural': 'water', 'osm_way_id': '7'})])

    def assert_candidates_equal(self, world, evidence, cells):
        for cell in cells:
            actual = evidence.candidates(world.reg, cell)
            with mock.patch.object(cf, '_expand_touching_nonhouses', original_expand):
                expected = evidence.candidates(world.reg, cell)
            self.assertEqual(actual, expected)
        return actual

    def test_complete_candidates_after_landing_dismissal_reapply_and_undo(self):
        with JournalWorld() as world:
            evidence = LocalEvidence(world.root)
            evidence._index = self.index()
            cells = [(0, 0), (1, 0), (2, 0), (0, 1), (1, 1)]
            self.assert_candidates_equal(world, evidence, cells)
            initial = evidence.candidates(world.reg, (0, 0))
            self.assertTrue(any(c.get('landmark') for c in initial))
            bank = evidence.candidates(world.reg, (1, 0))
            self.assertTrue(any(c.get('clip') and c['area'] == 0 for c in bank))
            world.reg.change(Note((0, 0), 'plan_feature', 'Synthetic church', 'w5'))
            world.reg.change(Note((0, 0), 'plan_feature-dismiss', 'synthetic dismissal', 'w5'))
            self.assert_candidates_equal(world, evidence, cells)
            self.assertNotIn('w5', [c['id'] for c in evidence.candidates(world.reg, (0, 0))])
            for lo, hi in ((130, 150), (150, 170)):
                world.build('shop', 'feature', {(x, 60, z): 'minecraft:stone'
                                              for x in range(lo, hi) for z in range(10, 30)}, cell=(1, 0))
                self.assert_candidates_equal(world, evidence, cells)
            world.reg.change(Undo('shop'), world.apply)
            self.assert_candidates_equal(world, evidence, cells)

    def test_compact_whole_area_home_and_holes_match_columns(self):
        for rings in (rectangle(-200, -150, 350, 300),
                      rectangle(-200, -150, 350, 300) + rectangle(-100, -100, 200, 200),
                      [[(-1.2, 2.7), (350.5, 40.5), (230.8, 260.2), (-200.2, 30.4)]]):
            columns = list(scan_polygon(rings, _WHOLE))
            spans, area, home = cf._span_footprint(rings)
            self.assertEqual(area, len(columns))
            self.assertEqual(home, home_cell(columns))
            self.assertEqual(area, sum(hi - lo + 1 for _z, lo, hi in spans))

    def test_disconnected_geometry_and_history_do_not_expand_or_decode(self):
        counts = []
        for growth in (1, 20):
            idx = SimpleNamespace(buildings=[
                (rectangle(110, 10, 130, 30), {'building': 'retail', 'osm_way_id': '1'}),
                (rectangle(130, 10, 150, 30), {'building': 'retail', 'osm_way_id': '2'})] + [
                (rectangle(1000 + i * 5000, 1000, 2000 + i * 5000, 1000 + growth * 500),
                 {'building': 'retail', 'osm_way_id': str(10 + i)}) for i in range(growth * 10)], streets=[])
            entries = [SimpleNamespace(kind='build', pass_='feature', status='landed', undone=False,
                                       plan=f'p{i}', cells=((i + 10, 10),)) for i in range(growth * 100)]
            entries.append(SimpleNamespace(kind='build', pass_='feature', status='landed', undone=False,
                                           plan='near', cells=((1, 0),)))
            reg = SimpleNamespace(cell_size=128, entries=lambda: entries,
                                  recorded=mock.Mock(return_value={(140, 60, 15): 'stone'}))
            covered = FeatureCoverage(reg)
            expanded = []

            def counted(rings, bbox):
                for point in scan_polygon(rings, bbox):
                    expanded.append(point)
                    yield point

            with mock.patch.object(cf, '_span_footprint', wraps=cf._span_footprint) as whole, \
                    mock.patch.object(cf, 'scan_polygon', side_effect=counted) as raster:
                result = cf.footprint_progress(0, 0, idx=idx, covered=covered)
            self.assertEqual(result['unbuilt'][0]['refs'], ['w1'])
            self.assertTrue(all(call.args[1] != _WHOLE for call in raster.call_args_list
                                if call.args[0] is not idx.buildings[0][0]))
            reg.recorded.assert_called_once_with('near')
            counts.append((whole.call_count, reg.recorded.call_count, len(expanded)))
        self.assertEqual(counts, [(1, 1, 760), (1, 1, 760)])

    def test_spans_count_union_and_reuse_only_relevant_plans(self):
        entries = [SimpleNamespace(kind='build', pass_='feature', status='landed', undone=False,
                                   plan=name, cells=cells) for name, cells in
                   [('a', ((-1, 0), (0, 0))), ('b', ((0, 0),)), ('far', ((2, 2),))]]
        plans = {'a': {(-1, 60, 3): 'stone', (0, 60, 3): 'stone', (1, 60, 3): 'stone'},
                 'b': {(0, 61, 3): 'stone', (3, 60, 3): 'stone'}}
        reg = SimpleNamespace(cell_size=128, entries=lambda: entries,
                              recorded=mock.Mock(side_effect=lambda name: plans[name]))
        covered = FeatureCoverage(reg)
        spans = [(3, -2, 0), (3, 3, 8), (4, 1, 10)]
        expected = sum((x, z) in covered for z, lo, hi in spans for x in range(lo, hi + 1))
        self.assertEqual(expected, 3)
        self.assertEqual(covered.count_spans(spans), expected)
        self.assertEqual(covered.count_spans(spans), expected)
        self.assertEqual(reg.recorded.call_count, 2)

    def test_wide_touching_polygon_uses_row_spans_without_membership_expansion(self):
        for width in (1000, 100000):
            rings = rectangle(130, 10, 130 + width, 30)
            props = {'building': 'retail', 'osm_way_id': '2'}
            seed = _building_item(rectangle(110, 10, 130, 30),
                                  {'building': 'retail', 'osm_way_id': '1'}, area=360, home=(0, 0))
            reg = SimpleNamespace(cell_size=128, entries=lambda: [], recorded=mock.Mock())
            covered = FeatureCoverage(reg)
            spans = []

            def counted(*args):
                for span in scan_polygon_spans(*args):
                    spans.append(span)
                    yield span

            with mock.patch.object(cf, 'scan_polygon_spans', side_effect=counted), \
                    mock.patch.object(FeatureCoverage, '__contains__',
                                      side_effect=AssertionError('column expansion')):
                result = cf._expand_touching_nonhouses([seed], SimpleNamespace(buildings=[(rings, props)]), covered)
            self.assertEqual(len(spans), 20)
            self.assertEqual(result[1]['area'], width * 20)
            self.assertEqual(result[1]['_home'], (2, 0))
            reg.recorded.assert_not_called()
