"""Tests for the dormer detail kind (#580): synthetic roofs only, no place data."""

from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path

from block_store import MemoryBlocks
from feature_build_fixtures import (
    _StoneWorld,
    _glazing_plan,
    start_lidar_fixture as setUpModule,
    stop_lidar_fixture as tearDownModule,
)
import feature_build as F
import feature_dormer as D
import feature_spec as FS

BASE = {'name': 'unit_dormer', 'ways': {'99': 'A'}, 'storeys': {'A': 2},
        'roofs': {'A': {'kind': 'pitched', 'material': 'brick'}},
        'groups': [{'nos': ['A'], 'front': 'S'}]}


def row(**over) -> dict:
    """South-facing 3-wide dormer, front wall at z=27 and 6 deep."""
    out = {'kind': 'dormer', 'at': [12, 54, 22], 'size': [3, 2, 6], 'face': 'S',
           'roof': 'brick', 'source': 'aerial fixture'}
    out.update(over)
    return out


def south_slope(x0=10, x1=17, z0=20, z1=30, eave=50) -> dict:
    """Roof tops of a plane that descends toward +z: top = eave + (z1 - z)."""
    return {(x, z): eave + (z1 - z) for x in range(x0, x1 + 1) for z in range(z0, z1 + 1)}


class DormerPlanTest(unittest.TestCase):
    """Seam: plan_dormer turns a validated row and a roof-top map into block states."""

    def plan(self, r=None, tops=None, wall='bricks', roof='brick'):
        return D.plan_dormer(r or row(), tops or south_slope(), wall, roof)

    def test_front_wall_has_window_and_gable_on_the_slope(self):
        cells, lines = self.plan()
        # roof top at the front row z=27 is 53: sill 54, eave 56, 3-wide ridge 56
        self.assertEqual(cells[(12, 54, 27)], 'bricks')
        self.assertEqual(cells[(13, 54, 27)], 'bricks')
        self.assertEqual(cells[(13, 55, 27)], 'glass')
        self.assertEqual(cells[(12, 55, 27)], 'bricks')
        self.assertIn('stairs[facing=east', cells[(12, 56, 27)])
        self.assertIn('stairs[facing=west', cells[(14, 56, 27)])
        self.assertEqual(cells[(13, 56, 27)], 'bricks')
        self.assertIn('sill y=54 eave y=56 ridge y=56', lines[0])

    def test_ridge_climbs_into_the_slope_and_ends_at_the_roof(self):
        cells, _ = self.plan()
        ridge = sorted(z for (x, y, z), s in cells.items() if x == 13 and y == 56)
        # the main roof reaches y=56 at z=24 (top 56): the ridge runs z=27..25
        self.assertEqual(ridge, [25, 26, 27])
        self.assertNotIn((13, 56, 24), cells)

    def test_cheeks_follow_the_slope_and_no_cell_is_inside_the_roof(self):
        tops = south_slope()
        cells, _ = self.plan(tops=tops)
        for (x, y, z) in cells:
            self.assertGreater(y, tops[(x, z)])
        # cheek at the side column z=26: roof top 54, so wall y=55 then the stair at 56
        self.assertEqual(cells[(12, 55, 26)], 'bricks')
        self.assertNotIn((12, 54, 26), cells)
        self.assertIn('stairs', cells[(12, 56, 26)])
        # one column further up the slope the roof top (55) leaves only the stair
        self.assertNotIn((12, 55, 25), cells)
        self.assertIn('stairs', cells[(12, 56, 25)])

    def test_every_dormer_block_rests_on_the_roof_or_a_neighbour(self):
        tops = south_slope()
        cells, _ = self.plan(tops=tops)
        for (x, y, z), state in cells.items():
            held = ((x, y - 1, z) in cells or tops[(x, z)] == y - 1
                    or any((x + dx, y, z + dz) in cells for dx, dz in ((1, 0), (-1, 0))))
            self.assertTrue(held,
                            f'floating {state} at {(x, y, z)}')

    def test_ridge_not_meeting_roof_in_depth_builds_nothing(self):
        cells, lines = self.plan(row(size=[3, 2, 3], at=[12, 54, 25]))
        self.assertEqual(cells, {})
        self.assertIn('does not meet the roof within depth 3; not built', lines[0])

    def test_front_wall_off_the_roof_builds_nothing(self):
        tops = {c: y for c, y in south_slope().items() if c != (13, 27)}
        cells, lines = self.plan(tops=tops)
        self.assertEqual(cells, {})
        self.assertIn('front wall columns off the roof=[(13, 27)]', lines[0])

    def test_unsupported_back_columns_are_clipped_and_reported(self):
        tops = {c: y for c, y in south_slope().items() if c != (12, 22)}
        cells, lines = self.plan(tops=tops)
        self.assertTrue(cells)
        self.assertTrue(any('unsupported cells=1; clipped' in line for line in lines))

    def test_faces_mirror_each_other_on_their_own_slope(self):
        # north-facing: slope descends toward -z; mirror the south roof and the row
        tops = {(x, 60 - z): y for (x, z), y in south_slope().items()}
        cells, _ = D.plan_dormer(row(face='N', at=[12, 54, 33]), tops, 'bricks', 'brick')
        south, _ = self.plan()
        mirrored = {(x, y, 60 - z) for (x, y, z) in south}
        self.assertEqual(set(cells), mirrored)
        self.assertEqual(cells[(13, 55, 33)], 'glass')

    def test_east_facing_gable_runs_across_z(self):
        tops = {(x, z): 50 + (30 - x) for x in range(10, 31) for z in range(10, 20)}
        cells, _ = D.plan_dormer(
            row(face='E', at=[22, 54, 13], size=[6, 2, 3]), tops, 'bricks', 'brick')
        self.assertEqual(cells[(27, 55, 14)], 'glass')
        self.assertIn('stairs[facing=south', cells[(27, 56, 13)])
        self.assertIn('stairs[facing=north', cells[(27, 56, 15)])

    def test_wider_dormer_steps_the_gable_and_glazes_by_window_width(self):
        cells, _ = self.plan(row(size=[5, 3, 6], window_width=3, at=[11, 54, 22]))
        # sill 54, eave 57, half 2: ridge 58; stairs step 57 (outer) and 58 (inner)
        self.assertIn('stairs[facing=east', cells[(11, 57, 27)])
        self.assertIn('stairs[facing=east', cells[(12, 58, 27)])
        self.assertEqual(cells[(13, 58, 27)], 'bricks')
        self.assertEqual(cells[(13, 57, 27)], 'bricks')   # gable fill under the ridge
        for x in (12, 13, 14):
            self.assertEqual(cells[(x, 55, 27)], 'glass')
        self.assertEqual(cells[(11, 55, 27)], 'bricks')

    def test_roof_without_stairs_is_not_built(self):
        cells, lines = self.plan(roof='smooth_stone')
        self.assertEqual(cells, {})
        self.assertIn('has no stair variant', lines[0])


class DormerSpecTest(unittest.TestCase):
    """Seam: load_spec accepts a good dormer row and names every bad key."""

    def load(self, **over):
        spec = copy.deepcopy(BASE)
        spec['details'] = {'A': [row(**over)]}
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'spec.json'
            path.write_text(json.dumps(spec))
            return FS.load_spec(path)

    def test_valid_row_loads_and_dormer_is_a_detail_kind(self):
        self.assertIn('dormer', FS.DETAIL_KINDS)
        self.assertNotIn('dormer', FS.ROOF_DETAIL_KINDS)
        self.assertEqual(self.load()['details']['A'][0]['kind'], 'dormer')

    def test_bad_rows_are_refused_with_the_key_named(self):
        cases = [
            ({'face': None}, 'dormer face'),
            ({'size': [4, 2, 6]}, 'odd and >= 3'),
            ({'size': [3, 2, 1]}, 'depth up the slope'),
            ({'size': [3, 1, 6]}, 'front wall height'),
            ({'face': 'E', 'size': [6, 2, 4]}, 'odd and >= 3'),
            ({'window': 'not_a_block'}, 'dormer window'),
            ({'material': 7}, 'dormer material'),
            ({'roof': 'red_terracotta'}, 'no stair variant'),
            ({'window_width': 2}, 'window_width'),
            ({'window_width': 3}, 'window_width'),
        ]
        for over, text in cases:
            with self.subTest(over=over):
                bad = dict(over)
                if over.get('face', 1) is None:
                    bad = {'face': 'Q'}
                with self.assertRaises(SystemExit) as ctx:
                    self.load(**bad)
                self.assertIn(text, str(ctx.exception))


class DormerBuildTest(unittest.TestCase):
    """Seam: the feature builder places a dormer after the roof and reports it."""

    def build(self, rows, tops):
        spec = {**BASE, 'floor_min': 50, 'step_max': 4, 'door_frame': True, 'keep_edits': False,
                'wall': 'bricks', 'floor': 'smooth_stone', 'ledge_stair': False,
                'modifies': [], 'facade_plan': _glazing_plan({}), 'details': {'A': rows}}
        supports = {(x, y, z): 'brick_stairs[facing=north,half=bottom,shape=straight,waterlogged=false]'
                    for (x, z), y in tops.items()}
        roof = MemoryBlocks(supports, default='air')
        cells = {(x, z) for x in range(10, 18) for z in range(20, 31)}
        builder = F.Build(spec, footprints={'A': cells}, world=_StoneWorld())
        for pos in supports:
            builder.p.set(*pos, roof.read(pos))
        builder.details()
        return builder

    def test_dormer_is_placed_on_the_roof_and_reported(self):
        builder = self.build([row()], south_slope())
        self.assertEqual(builder.p.cells[(13, 55, 27)], 'minecraft:glass')
        self.assertIn('brick_stairs[facing=east', builder.p.cells[(12, 56, 27)])
        self.assertTrue(any('detail dormer at (12,54,22): face S sill y=54' in line
                            for line in builder.detail_report()))
        self.assertIn('detail dormer A at (12,54,22) size 3x2x6 face=S source=aerial fixture',
                      builder.detail_report())

    def test_row_wall_overrides_the_feature_wall(self):
        builder = self.build([row(material='stone_bricks')], south_slope())
        self.assertEqual(builder.p.cells[(12, 54, 27)], 'minecraft:stone_bricks')

    def test_two_dormers_on_one_roof_do_not_interfere(self):
        builder = self.build([row(), row(at=[15, 54, 22])], south_slope())
        self.assertEqual(builder.p.cells[(13, 55, 27)], 'minecraft:glass')
        self.assertEqual(builder.p.cells[(16, 55, 27)], 'minecraft:glass')


if __name__ == '__main__':
    unittest.main()
