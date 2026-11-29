"""Unit tests for the opt-in hedge overrides and the 'inferred' hedge label (#497). Synthetic data only."""
from __future__ import annotations

import argparse
import io
import types
import unittest
from contextlib import redirect_stdout
from unittest import mock

import decor_layer as dl
import decor_overrides as dov
from site_kit import Plan, World
from block_store import MemoryBlocks


def hedge(item_id, cells, source='aerial', confidence='medium'):
    return {'id': item_id, 'role': 'barrier', 'kind': 'hedge', 'height': 2,
            'cells': [list(c) for c in cells], 'allow_against_build': True,
            'provenance': {'source': source, 'confidence': confidence, 'evidence_ids': [], 'unresolved_reason': ''}}


def apply(items, overrides, buildings=(), doors=(), footpaths=()):
    return dov.apply_hedge_overrides(items, overrides, buildings=set(buildings), doors=set(doors),
                                     footpaths=set(footpaths))


class TestApplyHedgeOverrides(unittest.TestCase):
    def setUp(self):
        self.strip = hedge('a', [(0, 0), (1, 0), (2, 0), (3, 0), (4, 0)])

    def test_no_flags_returns_everything_unchanged(self):
        for ov in (None, dov.HedgeOverrides(), dov.HedgeOverrides(aerial_date='2022-07-14')):
            kept, dropped = apply([self.strip], ov, buildings={(0, 1)})
            self.assertEqual(kept, [self.strip])
            self.assertEqual(dropped, [])

    def test_buildings_drops_columns_touching_one_including_diagonals(self):
        kept, dropped = apply([self.strip], dov.HedgeOverrides(exclude=('buildings',)), buildings={(0, 1)})
        self.assertEqual(kept[0]['cells'], [[2, 0], [3, 0], [4, 0]])
        self.assertEqual(sorted(q for _i, q, _r in dropped), [(0, 0), (1, 0)])   # (1, 0) touches (0, 1) diagonally
        self.assertEqual({r for *_x, r in dropped}, {'override: hedge touches a building'})

    def test_doors_and_footpaths_each_drop_only_their_own_columns(self):
        kept, dropped = apply([self.strip], dov.HedgeOverrides(exclude=('doors',)), doors={(4, 2)}, footpaths={(0, 1)})
        self.assertEqual(kept, [self.strip])          # doors flag only; the footpath is ignored; (4,2) is two away
        kept, dropped = apply([self.strip], dov.HedgeOverrides(exclude=('doors', 'footpaths')),
                              doors={(4, 1)}, footpaths={(0, 1)})
        self.assertEqual(kept[0]['cells'], [[2, 0]])
        reasons = {q: r for _i, q, r in dropped}
        self.assertEqual(reasons[(4, 0)], 'override: hedge touches a door or entrance')
        self.assertEqual(reasons[(0, 0)], 'override: hedge touches a footpath')

    def test_mapped_and_photo_hedges_are_never_touched(self):
        mapped = hedge('m', [(0, 0), (1, 0)], source='vector_map', confidence='high')
        photo = hedge('p', [(5, 0)], source='photo_read')
        kept, dropped = apply([mapped, photo, self.strip],
                              dov.HedgeOverrides(exclude=('buildings',), max_columns=0), buildings={(0, 1), (5, 1)})
        self.assertEqual([i['id'] for i in kept], ['m', 'p'])
        self.assertEqual(len(dropped), 5)

    def test_non_hedge_items_pass_through(self):
        wall = {'id': 'w', 'role': 'barrier', 'kind': 'brick_wall', 'cells': [[0, 0]],
                'provenance': {'source': 'aerial', 'confidence': 'low'}}
        kept, _ = apply([wall], dov.HedgeOverrides(exclude=('buildings',)), buildings={(0, 0)})
        self.assertEqual(kept, [wall])

    def test_cap_keeps_whole_strips_best_confidence_then_id_first(self):
        low = hedge('b', [(10, 0), (11, 0), (12, 0)], confidence='low')
        med2 = hedge('z', [(20, 0), (21, 0), (22, 0)])
        med1 = hedge('a', [(30, 0), (31, 0)])
        kept, dropped = apply([low, med2, med1], dov.HedgeOverrides(max_columns=5))
        self.assertEqual(sorted(i['id'] for i in kept), ['a', 'z'])
        self.assertEqual({r for *_x, r in dropped}, {'override: hedge column cap reached'})
        self.assertEqual(len(dropped), 3)

    def test_cap_skips_an_oversize_strip_but_still_fits_a_smaller_one(self):
        big = hedge('a', [(i, 0) for i in range(6)])
        small = hedge('b', [(20, 0), (21, 0)], confidence='low')
        kept, _ = apply([big, small], dov.HedgeOverrides(max_columns=3))
        self.assertEqual([i['id'] for i in kept], ['b'])

    def test_cap_counts_columns_left_after_exclusions(self):
        kept, dropped = apply([self.strip], dov.HedgeOverrides(exclude=('buildings',), max_columns=3), buildings={(0, 1)})
        self.assertEqual([i['id'] for i in kept], ['a'])
        self.assertEqual(kept[0]['cells'], [[2, 0], [3, 0], [4, 0]])
        self.assertEqual(dov.dropped_counts(dropped), {'override: hedge touches a building': 2})

    def test_input_items_are_not_mutated(self):
        before = hedge('a', [(0, 0), (1, 0)])
        snapshot = {**before, 'cells': [list(c) for c in before['cells']]}
        apply([before], dov.HedgeOverrides(exclude=('buildings',)), buildings={(0, 1)})
        self.assertEqual(before, snapshot)


class TestFlagsAndLabels(unittest.TestCase):
    def test_invalid_values_are_refused(self):
        with self.assertRaises(ValueError):
            dov.HedgeOverrides(exclude=('roofs',))
        with self.assertRaises(ValueError):
            dov.HedgeOverrides(max_columns=-1)
        with self.assertRaises(ValueError):
            dov.HedgeOverrides(aerial_date='last summer')

    def test_record_lists_only_set_flags(self):
        self.assertEqual(dov.HedgeOverrides().record(), {})
        rec = dov.HedgeOverrides(exclude=('buildings', 'doors'), max_columns=50, aerial_date='2022-07-14').record()
        self.assertEqual(rec, {'hedge_exclude': ['buildings', 'doors'], 'hedge_max_columns': 50, 'aerial_date': '2022-07-14'})

    def test_evidence_counts_by_source_and_labels_aerial_inferred(self):
        rows = [{'kind': 'hedge', 'source': 'aerial'}] * 4 + [{'kind': 'hedge', 'source': 'vector_map'}] * 2 \
            + [{'kind': 'brick_wall', 'source': 'aerial'}]
        ev = dov.hedge_evidence(rows)
        self.assertEqual(ev['columns'], 6)
        self.assertEqual(ev['inferred'], 4)
        line = dov.evidence_line(ev)
        self.assertIn('inferred 4 (aerial date not recorded; aerial colour is not species or density evidence)', line)
        self.assertIn('vector_map 2', line)

    def test_label_states_the_aerial_date_when_known(self):
        ev = dov.hedge_evidence([{'kind': 'hedge', 'source': 'aerial'}], '2022-07-14')
        self.assertIn('inferred 1 (aerial dated 2022-07-14;', dov.evidence_line(ev))

    def test_no_hedges_no_line(self):
        self.assertEqual(dov.hedge_evidence([{'kind': 'brick_wall', 'source': 'vector_map'}]), {})
        self.assertEqual(dov.evidence_line({}), '')
        self.assertEqual(dov.journal_note(None, {}, {}), '')

    def test_journal_note_has_flags_values_drops_and_evidence(self):
        ov = dov.HedgeOverrides(exclude=('buildings', 'doors'), max_columns=50)
        ev = dov.hedge_evidence([{'kind': 'hedge', 'source': 'aerial'}] * 3)
        note = dov.journal_note(ov, ev, {'override: hedge touches a building': 7})
        self.assertIn('hedge_exclude=buildings,doors', note)
        self.assertIn('hedge_max_columns=50', note)
        self.assertIn('override: hedge touches a building 7', note)
        self.assertIn('inferred 3', note)

    def test_cli_flags(self):
        ap = argparse.ArgumentParser()
        dl.add_override_args(ap)
        none = dl.overrides_from_args(ap.parse_args([]))
        self.assertIsNone(none)
        a = ap.parse_args(['--hedge-exclude', 'doors', '--hedge-exclude', 'doors', '--hedge-exclude', 'footpaths',
                           '--hedge-max-columns', '9', '--aerial-date', '2022-07-14'])
        self.assertEqual(dl.overrides_from_args(a),
                         dov.HedgeOverrides(exclude=('doors', 'footpaths'), max_columns=9, aerial_date='2022-07-14'))
        with self.assertRaises(SystemExit), redirect_stdout(io.StringIO()), mock.patch('sys.stderr', io.StringIO()):
            ap.parse_args(['--hedge-exclude', 'roofs'])
        with self.assertRaises(ValueError):
            dl.overrides_from_args(ap.parse_args(['--aerial-date', 'soon']))


class TestPlanCellWiring(unittest.TestCase):
    """plan_cell: the flags drop columns before placement; the default is byte-identical."""

    GY = 64

    def world(self, cols):
        blocks = {}
        for x, z in cols:
            blocks[(x, self.GY, z)] = 'grass_block'
            for y in range(self.GY + 1, self.GY + 4):
                blocks[(x, y, z)] = 'air'
        return World(store=MemoryBlocks(blocks, default='air'))

    def plan(self, overrides=None):
        border = hedge('border', [(10, 20), (11, 20), (12, 20)])               # aerial, beside a house at z=21
        mapped = hedge('map', [(30, 20), (31, 20)], source='vector_map', confidence='high')
        cols = [tuple(c) for i in (border, mapped) for c in i['cells']]
        vmap = types.SimpleNamespace(**{k: set() for k in
            ('road', 'water', 'water_line', 'hedge', 'wall', 'fence', 'marks', 'open_paved')},
            feat={}, furniture=[], road_lines=[], path_lines=[])
        idx = mock.Mock(cells=lambda: {(10, 21): 'b', (11, 21): 'b', (12, 21): 'b'}, buildings={'b': (None, {'building': 'house'})},
                        areas=[])
        kwargs = {'overrides': overrides} if overrides else {}
        with mock.patch('ground_sources.OSMGround', return_value=vmap), \
                mock.patch('osm_footprints.OSMIndex', return_value=idx), \
                mock.patch.object(dl, 'neighbour_owned', return_value=set()), \
                mock.patch.object(dl, 'load_masked_positions', return_value={}), \
                mock.patch.object(dl.dplan, 'land_class_columns', return_value={}), \
                mock.patch.object(dl.dplan, 'build_decor_plan',
                                  return_value={'items': [border, mapped], 'reserved': {'openings': []}}), \
                mock.patch.object(dl.ob, 'mapped_outbuilding_footprints', return_value=[]), \
                mock.patch.object(dl.ob, 'lidar_rise', return_value=None), \
                mock.patch.object(dl.sf, 'designer_items', return_value=[]), \
                mock.patch.object(dl.sf, 'designer_observations', return_value=[]), \
                mock.patch('lidar_heightmap.reference_world', return_value=mock.Mock(heightmap=lambda c: None)):
            return dl.plan_cell((0, 0), Plan('t'), self.world(cols), **kwargs)

    def test_default_places_aerial_and_mapped_hedges_and_labels_them(self):
        placed, stats = self.plan()
        self.assertEqual({(x, z) for x, _y, z in placed}, {(10, 20), (11, 20), (12, 20), (30, 20), (31, 20)})
        self.assertEqual(stats['hedge_evidence']['by_source'], {'aerial': 3, 'vector_map': 2})
        self.assertEqual(stats['hedge_overrides'], {'flags': {}, 'dropped': {}})

    def test_exclude_buildings_drops_the_aerial_strip_only(self):
        placed, stats = self.plan(dov.HedgeOverrides(exclude=('buildings',)))
        self.assertEqual({(x, z) for x, _y, z in placed}, {(30, 20), (31, 20)})
        self.assertEqual(stats['hedge_evidence']['by_source'], {'vector_map': 2})
        self.assertEqual(stats['hedge_overrides']['dropped'], {'override: hedge touches a building': 3})
        reasons = [(i.get('provenance') or {}).get('unresolved_reason') for i in stats['unplaced_items']]
        self.assertEqual(reasons.count('override: hedge touches a building'), 3)

    def test_cap_drops_the_strip_and_records_it(self):
        _placed, stats = self.plan(dov.HedgeOverrides(max_columns=2))
        self.assertEqual(stats['hedge_evidence']['by_source'], {'vector_map': 2})
        self.assertEqual(stats['hedge_overrides']['dropped'], {'override: hedge column cap reached': 3})


class TestApplyJournalsNote(unittest.TestCase):
    def test_apply_cell_writes_flags_and_evidence_into_the_journal_note(self):
        plan = mock.Mock(cells={}, name='p')
        evidence = dov.hedge_evidence([{'kind': 'hedge', 'source': 'aerial'}] * 3, '2022-07-14')
        stats = {'blocks': 0, 'hedge_evidence': evidence,
                 'hedge_overrides': {'flags': {'hedge_exclude': ['doors']}, 'dropped': {'override: hedge touches a door or entrance': 2}}}
        seen = {}
        with mock.patch('readiness_evidence.require_ready'), \
                mock.patch.dict('os.environ', {'SITE_OWNER': 'test'}), \
                mock.patch('site_kit.Plan', return_value=plan), \
                mock.patch('site_kit.World', return_value=mock.Mock()), \
                mock.patch.object(dl, 'plan_cell', return_value=({}, stats)) as planner, \
                mock.patch('layer_reports.write_report'), \
                mock.patch.object(dl, 'build_mask', return_value={}), \
                mock.patch('site_kit.apply', side_effect=lambda *a, **kw: seen.update(kw) or {'planned': 0, 'mismatches': 0}), \
                mock.patch.object(dl, 'is_air', return_value=True), \
                mock.patch.object(dl, 'ignored_builds', return_value=()), \
                redirect_stdout(io.StringIO()) as out:
            dl.apply_cell((0, 0), dov.HedgeOverrides(exclude=('doors',), aerial_date='2022-07-14'))
        self.assertEqual(planner.call_args.kwargs['overrides'].exclude, ('doors',))
        note = seen['meta']['note']
        self.assertIn('hedge_exclude=doors', note)
        self.assertIn('aerial_date=2022-07-14', note)
        self.assertIn('inferred 3 (aerial dated 2022-07-14', note)
        self.assertIn('inferred 3', out.getvalue())

    def test_default_apply_without_hedges_adds_no_note(self):
        plan = mock.Mock(cells={}, name='p')
        seen = {}
        with mock.patch('readiness_evidence.require_ready'), \
                mock.patch.dict('os.environ', {'SITE_OWNER': 'test'}), \
                mock.patch('site_kit.Plan', return_value=plan), \
                mock.patch('site_kit.World', return_value=mock.Mock()), \
                mock.patch.object(dl, 'plan_cell', return_value=({}, {'blocks': 0, 'hedge_evidence': {}})) as planner, \
                mock.patch('layer_reports.write_report'), \
                mock.patch.object(dl, 'build_mask', return_value={}), \
                mock.patch('site_kit.apply', side_effect=lambda *a, **kw: seen.update(kw) or {'planned': 0, 'mismatches': 0}), \
                mock.patch.object(dl, 'is_air', return_value=True), \
                mock.patch.object(dl, 'ignored_builds', return_value=()), \
                redirect_stdout(io.StringIO()):
            dl.apply_cell((0, 0))
        self.assertEqual(planner.call_args.kwargs, {})
        self.assertNotIn('note', seen['meta'])


if __name__ == '__main__':
    unittest.main()
