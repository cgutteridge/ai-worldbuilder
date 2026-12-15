"""Task #581: passages carve a through-passage under a roof; exclude stays full height."""
from __future__ import annotations

from contextlib import redirect_stdout
from pathlib import Path
import io
import json
import tempfile
import unittest

from unittest import mock

import numpy as np

from feature_build_fixtures import (
    PitchedZonesFixture,
    _StoneWorld,
    start_lidar_fixture as setUpModule,
    stop_lidar_fixture as tearDownModule,
)
import feature_build as F
import feature_roof_zones as FZ
import feature_spec as FS
import roof_passage as RP

FLOOR = 50
CELLS = {(x, z) for x in range(10, 18) for z in range(20, 25)}


def row(**extra):
    return {'box': [13, 20, 14, 24], 'height': 2, 'source': 'aerial and street photo: passage under sign',
            **extra}


def spec(rows=None, storeys=1, exclude=None):
    out = {
        'name': 'unit_passage', 'ways': {'99': 'A'}, 'storeys': {'A': storeys},
        'roofs': {'A': {'kind': 'flat', 'material': 'smooth_stone'}},
        'groups': [{'nos': ['A'], 'front': 'S', 'mode': 'each'}],
        'modifies': [], 'floor_min': FLOOR, 'step_max': 4, 'door_frame': True,
        'keep_edits': False, 'wall': 'bricks', 'floor': 'smooth_stone', 'ledge_stair': False,
    }
    if rows is not None:
        out['passages'] = {'A': rows}
    if exclude is not None:
        out['exclude'] = exclude
    return out


def build(s, cells=CELLS):
    out = io.StringIO()
    with redirect_stdout(out):
        plan = F.build(s, footprints={'A': set(cells)}, world=_StoneWorld())
    return plan, out.getvalue()


def is_air(plan, x, y, z):
    return plan.cells.get((x, y, z), 'minecraft:air') in ('air', 'minecraft:air')


class ValidationTest(unittest.TestCase):
    def refused(self, rows, text, storeys=1):
        s = spec(rows, storeys)
        s['facade_plan'] = {}
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 's.json'
            path.write_text(json.dumps(s))
            with self.assertRaises(SystemExit) as ctx:
                FS.load_spec(path)
        self.assertIn(text, str(ctx.exception))

    def test_good_row_loads(self):
        s = spec([row(floor='stone_bricks')])
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 's.json'
            path.write_text(json.dumps(s))
            self.assertEqual(FS.load_spec(path)['passages']['A'][0]['height'], 2)

    def test_refusals(self):
        self.refused([row(box=[5, 0, 1, 1])], 'box must be')
        self.refused([row(box=[0, 0, 1])], 'box must be')
        self.refused([row(height=1)], 'height must be')
        self.refused([row(height=4)], 'height must be')
        self.refused([row(height=True)], 'height must be')
        self.refused([row(source='')], 'source')
        self.refused([row(floor='not_a_block')], 'known block')
        self.refused([row(extra=1)], 'unknown keys')
        self.refused([], 'non-empty')
        self.refused(['x'], 'must be an object')

    def test_unknown_label_and_shape_refused(self):
        for bad in ({'Z': [row()]}, [row()]):
            s = spec()
            s['passages'] = bad
            s['facade_plan'] = {}
            with tempfile.TemporaryDirectory() as temp:
                path = Path(temp) / 's.json'
                path.write_text(json.dumps(s))
                with self.assertRaises(SystemExit):
                    FS.load_spec(path)

    def test_storey_bound(self):
        RP.validate_passages('p', spec([row(height=5)], storeys=2), {'A'})
        with self.assertRaises(SystemExit):
            RP.validate_passages('p', spec([row(height=7)], storeys=2), {'A'})


class CarveBuildTest(unittest.TestCase):
    def test_walls_and_windows_cleared_roof_kept(self):
        plan, out = build(spec([row()]))
        for x in (13, 14):
            for z in range(20, 25):
                self.assertEqual(plan.cells.get((x, FLOOR, z)), 'minecraft:smooth_stone')
                self.assertTrue(is_air(plan, x, FLOOR + 1, z), (x, z))
                self.assertTrue(is_air(plan, x, FLOOR + 2, z), (x, z))
                self.assertFalse(is_air(plan, x, FLOOR + 3, z), f'roof lost at {(x, z)}')
        self.assertIn('passage A box [13, 20, 14, 24]: 10 columns', out)

    def test_passage_side_walls_and_rest_of_wall_stay(self):
        plan, _ = build(spec([row()]))
        self.assertFalse(is_air(plan, 12, FLOOR + 1, 20))      # wall beside the passage mouth
        self.assertFalse(is_air(plan, 15, FLOOR + 1, 24))
        self.assertFalse(is_air(plan, 10, FLOOR + 1, 22))

    def test_floor_block_option(self):
        plan, _ = build(spec([row(floor='stone_bricks')]))
        self.assertEqual(plan.cells.get((13, FLOOR, 20)), 'minecraft:stone_bricks')

    def test_two_storeys_keep_the_first_floor_slab(self):
        plan, _ = build(spec([row()], storeys=2))
        self.assertFalse(is_air(plan, 13, FLOOR + 3, 22))      # storey slab bridges the passage
        self.assertFalse(is_air(plan, 13, FLOOR + 6, 22))      # roof

    def test_tall_cut_keeps_the_roof_only(self):
        plan, _ = build(spec([row(height=5)], storeys=2))
        for y in range(FLOOR + 1, FLOOR + 6):
            self.assertTrue(is_air(plan, 13, y, 22), y)
        self.assertFalse(is_air(plan, 13, FLOOR + 6, 22))

    def test_no_lid_is_refused(self):
        # a 1-storey shell has its roof at +3; 3 air blocks would open the roof (spec-level
        # bound is loose for zoned roofs, so the plan check is the definitive guard)
        s = spec([row(height=3)], storeys=1)
        with self.assertRaises(SystemExit) as ctx:
            build(s)
        self.assertIn('no roof or ceiling', str(ctx.exception))

    def test_box_outside_footprint_refused(self):
        with self.assertRaises(SystemExit) as ctx:
            build(spec([row(box=[30, 30, 31, 31])]))
        self.assertIn('covers no footprint column', str(ctx.exception))

    def test_sealed_passage_warns(self):
        _, out = build(spec([row(box=[13, 22, 14, 22])]))
        self.assertIn('WARNING', out)

    def test_without_passages_plan_is_identical(self):
        a, _ = build(spec())
        b, _ = build(spec(rows=None))
        self.assertEqual(a.cells, b.cells)

    def test_exclude_still_cuts_the_full_height(self):
        plan, _ = build(spec(exclude={'A': [[13, 20, 14, 24]]}))
        self.assertTrue(is_air(plan, 13, FLOOR + 3, 22))       # the roof goes with the columns


class ZonedCarveTest(PitchedZonesFixture, unittest.TestCase):
    """Zoned shell: the cut follows each column's lidar ground and keeps the zone roof."""

    def test_zoned_passage_keeps_the_deck(self):
        s = self._spec('flat', [45, 50])
        s['passages'] = {'A': [row(box=[16, 20, 17, 24], height=2)]}
        buf = io.StringIO()
        with mock.patch.object(FZ, 'metres_aod_to_y', side_effect=lambda m: int(m)), \
                redirect_stdout(buf):
            plan = F.build(s, footprints={'A': self.cells}, world=_StoneWorld(),
                           zone_data=self.flat_zone_data)
        self.assertIn('passage A', buf.getvalue())
        for z in range(20, 25):
            for y in (41, 42):
                self.assertTrue(is_air(plan, 16, y, z), (y, z))
            self.assertFalse(is_air(plan, 16, 43, z), 'storey slab lost')
            self.assertFalse(is_air(plan, 16, 50, z), 'plateau deck lost')


class ShopFrontPassageTest(unittest.TestCase):
    """A shop front on the street face must not re-close the passage mouth (#581)."""

    def setUp(self):
        self.cells = {(x, z) for x in range(10, 25) for z in range(20, 30)}

    def build(self, rows, shop=True):
        import feature_build_fixtures as fixtures
        s = fixtures.build_spec(storeys=2)
        s['passages'] = {'A': rows}
        tags = {'building': 'retail', 'name': 'Books', **({'shop': 'books'} if shop else {})}
        builder = F.Build(
            s, footprints={'A': self.cells}, world=_StoneWorld(), building_tags={'A': tags},
            zone_data={'A': {'ground_y': np.full((60, 60), 49), 'x0': -10, 'z0': -10}},
            streets=[('service', [(-30, 10), (50, 10)], {})])
        out = io.StringIO()
        with redirect_stdout(out):
            plan = builder.build()
        return builder, plan, out.getvalue()

    def test_mouth_stays_open_and_no_door_inside_the_passage(self):
        _, plan, out = self.build([row(box=[16, 20, 17, 29])])
        self.assertIn('street face shop:', out)          # the shop front still dresses the rest
        self.assertNotIn('WARNING passage', out)
        for x in (16, 17):
            for z in range(20, 30):
                for y in (FLOOR + 1, FLOOR + 2):
                    self.assertTrue(is_air(plan, x, y, z), (x, y, z))
        doors = [p for p, st in plan.cells.items() if 'door' in st and 16 <= p[0] <= 17]
        self.assertEqual(doors, [])
        glass = {p for p, st in plan.cells.items() if 'glass' in st}
        self.assertTrue(glass)                           # shop glass elsewhere on the face
        self.assertTrue(all(not (16 <= x <= 17) for x, y, z in glass if z == 20 and y <= FLOOR + 3))

    def test_overwrite_is_reported_from_the_final_plan(self):
        builder, plan, _ = self.build([row(box=[16, 20, 17, 29])])
        plan.cells[(16, FLOOR + 1, 20)] = 'minecraft:glass'      # a later step re-closes the mouth
        lines = RP.passage_report(builder)
        self.assertTrue(any(l.startswith('WARNING passage A') and 'glass at 16,51,20' in l
                            for l in lines), lines)

    def test_planned_door_inside_the_passage_is_reported(self):
        builder, _, _ = self.build([row(box=[16, 20, 17, 29])])
        builder.features[0].door_cells = {(16, 20)}
        self.assertTrue(any('removes the planned door at 16,20' in l
                            for l in RP.passage_report(builder)))


class SlopedGroundTest(PitchedZonesFixture, unittest.TestCase):
    """Height counts from each column's own ground; storey slabs sit at the median."""

    def run_build(self, ground_x):
        s = self._spec('flat', [45, 50])
        s['passages'] = {'A': [row(box=[16, 20, 16, 24], height=2)]}
        data = {k: dict(v) for k, v in self.flat_zone_data.items()}
        data['A']['ground_y'] = np.full((7, 11), 40)
        data['A']['ground_y'][:, 16 - 9] = ground_x
        with mock.patch.object(FZ, 'metres_aod_to_y', side_effect=lambda m: int(m)), \
                redirect_stdout(io.StringIO()):
            return F.build(s, footprints={'A': self.cells}, world=_StoneWorld(), zone_data=data)

    def test_cut_on_the_median_ground_works(self):
        plan = self.run_build(40)
        self.assertTrue(is_air(plan, 16, 41, 22))

    def test_cut_on_higher_ground_that_removes_the_slab_is_refused(self):
        with self.assertRaises(SystemExit) as ctx:
            self.run_build(41)
        self.assertIn('no roof or ceiling', str(ctx.exception))


if __name__ == '__main__':
    unittest.main()
