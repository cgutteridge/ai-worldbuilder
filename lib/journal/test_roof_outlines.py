"""Roof-only map outlines (awnings, covered entrances) as planned work (#776), on synthetic maps."""
from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from unittest import mock

import cell_features as cf
import cell_registry
import cellmath
from cell_journal import Note, Undo
from cell_readiness import ReadinessPolicy
from coverage import scan_polygon
from journal_testkit import JournalWorld
from readiness_evidence import LocalEvidence
from registry_next import format_next

CELL = (48, -44)          # with 128-block cells: x 6144..6271, z -5632..-5505


def _square(x0, z0, x1, z1):
    return [[(float(x0), float(z0)), (float(x1), float(z0)),
             (float(x1), float(z1)), (float(x0), float(z1)), (float(x0), float(z0))]]


def _columns(rings):
    return set(scan_polygon(rings, (-10**9, -10**9, 10**9, 10**9)))


HALL = _square(6160, -5600, 6180, -5580)
AWNING = _square(6164, -5580, 6176, -5577)          # against the hall's south wall
CANOPY = _square(6220, -5600, 6230, -5590)          # on its own
SLIVER = _square(6240, -5600, 6243, -5599)          # three columns


def _index(*buildings):
    return SimpleNamespace(buildings=[(rings, {'building': tag, 'osm_way_id': ref})
                                      for ref, tag, rings in buildings], streets=[], areas=[])


HALL_AND_AWNING = (('1', 'retail', HALL), ('100', 'roof', AWNING))


class RoofCase(unittest.TestCase):
    def setUp(self):
        cellmath.reload_grid({'cell': {'size': 128, 'home': list(CELL)}})
        self.addCleanup(cellmath.reload_grid)
        for name in ('cell_features.for_footprint', 'cell_features.pictures_for'):
            patcher = mock.patch(name, return_value=[])
            patcher.start()
            self.addCleanup(patcher.stop)

    def unbuilt(self, idx, covered=frozenset(), cell=CELL):
        return cf.footprint_progress(*cell, idx=idx, covered=set(covered))['unbuilt']

    def settled(self, idx, covered=frozenset(), dismissed=()):
        return cf.settled_footprint_columns(cellmath.cell_bbox(*CELL, *CELL), idx=idx,
                                            covered=set(covered), dismissed=dismissed)


class RoofProposalTest(RoofCase):
    def test_touching_roof_is_listed_with_its_building_and_held_until_built(self):
        idx = _index(*HALL_AND_AWNING)
        rows = self.unbuilt(idx)
        self.assertEqual([(r['kind'], r['refs']) for r in rows], [('building', ['w1']), ('roof', ['w100'])])
        self.assertEqual(rows[0]['roofs'], ['w100'])
        self.assertEqual(rows[1]['touches'], ['w1'])
        self.assertIn('build with w1', rows[1]['label'])
        self.assertTrue(self.settled(idx).isdisjoint(_columns(AWNING)))

        hall_only = self.unbuilt(idx, _columns(HALL))
        self.assertEqual([r['refs'] for r in hall_only], [['w100']])
        self.assertEqual(self.settled(idx, _columns(HALL)), _columns(HALL))

        both = _columns(HALL) | _columns(AWNING)
        self.assertEqual(self.unbuilt(idx, both), [])
        self.assertEqual(self.settled(idx, both), both)

    def test_free_standing_roof_is_its_own_row_and_a_sliver_is_the_grounds(self):
        idx = _index(('200', 'roof', CANOPY), ('300', 'roof', SLIVER))
        rows = self.unbuilt(idx)
        self.assertEqual([(r['kind'], r['refs'], r['touches']) for r in rows], [('roof', ['w200'], [])])
        self.assertIn('free-standing roof w200', rows[0]['label'])
        self.assertEqual(rows[0]['area'], len(_columns(CANOPY)))
        self.assertEqual(self.settled(idx), _columns(SLIVER))
        self.assertEqual(self.unbuilt(idx, _columns(CANOPY)), [])
        self.assertEqual(self.settled(idx, _columns(CANOPY)), _columns(CANOPY) | _columns(SLIVER))

    def test_dismissed_roof_gives_the_ground_its_columns(self):
        idx = _index(*HALL_AND_AWNING)
        self.assertEqual(self.settled(idx, dismissed={'w100'}), _columns(AWNING))

    def test_roof_is_planned_once_in_the_cell_of_the_building_it_touches(self):
        # Cell line at x=6272: the hall homes west of it, most of its awning lies east.
        idx = _index(('1', 'house', _square(6250, -5600, 6272, -5580)),
                     ('100', 'roof', _square(6268, -5580, 6284, -5577)))
        self.assertEqual([r['refs'] for r in self.unbuilt(idx) if r['kind'] == 'roof'], [['w100']])
        self.assertEqual(self.unbuilt(idx, cell=(49, -44)), [])


class RoofCompletionTest(RoofCase):
    def setUp(self):
        super().setUp()
        self.jw = JournalWorld()
        self.jw.__enter__()
        self.addCleanup(self.jw.__exit__)
        self.reg = self.jw.reg
        self.jw.seed(CELL, ghost_ground=True)
        self.evidence = LocalEvidence(self.jw.root)
        self.evidence._index = _index(*HALL_AND_AWNING)
        # A cell validated before roofs were work: the full audit offers nothing.
        self.evidence.facts = lambda cell: {'revision': 'fixture', 'clip_coverage': 1.,
                                            'aerial_coverage': 1., 'lidar_missing': []}
        self.evidence.waterways = lambda cell: ()

    def refs(self):
        return [item['refs'] for item in self.evidence.roofs(self.reg, CELL)]

    def test_validated_cell_is_not_complete_over_an_unplanned_roof(self):
        policy = ReadinessPolicy(self.reg, self.evidence)
        with mock.patch.object(self.evidence, 'candidates', return_value=[]):
            policy.validate(CELL)
            report = policy.check(CELL)
        self.assertTrue(report['validated'])
        self.assertFalse(report['ready'] or report['complete'])
        self.assertEqual([c['id'] for c in report['candidates']], ['w100'])
        self.assertIn('feature plans: 1 eligible groups unaccounted for', report['blockers'])

    def test_recorded_roof_is_outstanding_until_one_build_covers_it_with_its_building(self):
        cell_registry.record_feature_candidates(self.reg, '48,-44', self.unbuilt(self.evidence._index))
        self.assertEqual(self.refs(), [])
        self.assertIn('feature w100=planned', self.reg.cell(CELL).left)
        builds = self.jw.root / 'site' / 'builds'
        builds.mkdir(parents=True)
        (builds / 'w1.json').write_text(json.dumps({'ways': {'1': 'A', '100': 'A'}}))
        x, z, _x1, _z1 = cellmath.bounds(CELL)
        self.jw.build('w1', 'feature', {(x + 20, 65, z + 40): 'minecraft:bricks'}, cell=CELL)
        self.assertEqual({f.id: (f.status, f.covered_by) for f in self.reg.cell(CELL).features},
                         {'w1': ('built', None), 'w100': ('built', 'w1')})

    def _build(self, name, ways, columns):
        builds = self.jw.root / 'site' / 'builds'
        builds.mkdir(parents=True, exist_ok=True)
        (builds / f'{name}.json').write_text(json.dumps({'ways': dict.fromkeys(ways, 'A')}))
        self.jw.build(name, 'feature', {(x, 65, z): 'minecraft:brick_slab' for x, z in columns}, cell=CELL)

    def test_a_neighbours_eaves_do_not_build_an_awning(self):
        eaves = {(x, z) for x, z in _columns(AWNING) if z <= -5579}            # two of its three rows
        self._build('w1', ['1'], _columns(HALL) | eaves)
        self.assertEqual(self.refs(), [['w100']])
        columns = cf.feature_columns()
        self.assertTrue(eaves <= columns)
        idx = self.evidence._index
        self.assertIn('w100', [r['refs'][0] for r in cf.footprint_progress(*CELL, idx=idx, covered=columns)['unbuilt']])
        ground = cf.settled_footprint_columns(cellmath.cell_bbox(*CELL, *CELL), idx=idx, covered=columns,
                                              dismissed=())     # the plain helper would drop for_ref
        self.assertTrue(ground.isdisjoint(_columns(AWNING)))

        self._build('w100', ['100'], _columns(AWNING))
        self.assertEqual(self.refs(), [])
        self.assertEqual(cf.footprint_progress(*CELL, idx=idx, covered=cf.feature_columns())['unbuilt'], [])

    def test_landed_roof_columns_need_the_roofs_own_current_flat_cover(self):
        idx, box = self.evidence._index, cellmath.cell_bbox(*CELL, *CELL)
        awning = _columns(AWNING)
        edge = {c for c in awning if c[1] == min(z for _x, z in awning)}

        def covered(bounds=box):
            return cf.landed_roof_columns(self.reg, bounds, lambda *p: self.jw.blocks.read(p), idx=idx)

        def roof(columns, y=65):
            return {(x, y, z): 'minecraft:stone_slab[type=bottom]' for x, z in columns}

        self.jw.build('w1', 'feature', roof(awning), cell=CELL)             # another build over the whole outline
        self.assertEqual(covered(), set())
        self.jw.reg.change(Undo('w1'), self.jw.apply)
        self.jw.build('w100', 'feature', roof(edge), cell=CELL)             # its own build, but only an eave's width
        self.assertEqual(covered(), set())
        self.jw.reg.change(Undo('w100'), self.jw.apply)
        low = next(iter(edge))
        self.jw.build('w100', 'feature', {**roof(awning - {low}), **roof({low}, 62)}, cell=CELL)
        self.assertEqual(covered(), awning - {low})
        x = min(x for x, _z in awning)
        self.assertEqual(covered((x, box[1], x, box[3])), {c for c in awning - {low} if c[0] == x})
        self.jw.reg.change(Undo('w100'), self.jw.apply)
        self.assertEqual(covered(), set())

    def test_next_and_the_ground_blocker_say_how_to_build_a_roof(self):
        self.evidence._index = _index(*HALL_AND_AWNING, ('200', 'roof', CANOPY))
        cell_registry.record_feature_candidates(self.reg, '48,-44', self.unbuilt(self.evidence._index))
        policy = ReadinessPolicy(self.reg, self.evidence)
        with mock.patch.object(self.evidence, 'candidates', return_value=[]):
            policy.validate(CELL)
            report = policy.check(CELL, 'ground')
        hints = report['roof_hints']
        self.assertEqual(sorted(hints), ['w100', 'w200'])
        self.assertIn('w200 is a free-standing roof: write site/builds/w200.json', hints['w200'])
        self.assertIn('roof at w1: list it in ways and covers', hints['w100'])
        self.assertTrue(set(hints.values()) <= set(report['next_actions']))
        clear = next(v for k, v in report['clear_with'].items() if k.startswith('planned features must land'))
        self.assertIn(hints['w200'], clear)
        task = {'kind': 'feature', 'cell': '48,-44', 'feature': 'w200', 'status': 'planned', 'how': hints['w200']}
        self.assertIn('\n  build: w200 is a free-standing roof', format_next(task))

    def test_dismissed_roof_is_no_longer_outstanding(self):
        self.reg.change(Note(CELL, 'plan_feature', 'roof', 'w100'))
        self.reg.change(Note(CELL, 'plan_feature-dismiss', 'not wanted', 'w100'))
        self.assertEqual(self.refs(), [])
        self.assertEqual(cf.dismissed_feature_ids(), {'w100'})


if __name__ == '__main__':
    unittest.main()
