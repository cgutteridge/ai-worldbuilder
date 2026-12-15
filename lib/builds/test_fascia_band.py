"""Task #582: fascia_band brick-family material, wall-following path and course height."""
from __future__ import annotations

from contextlib import redirect_stdout
from pathlib import Path
import io
import json
import tempfile
import unittest

from feature_build_fixtures import (
    _StoneWorld,
    _glazing_plan,
    start_lidar_fixture as setUpModule,
    stop_lidar_fixture as tearDownModule,
)
import fascia_band as FB
import feature_build as F
import feature_spec as FS


def band(**extra):
    return {'kind': 'fascia_band', 'at': [11, 53, 21], 'size': [3, 1, 1], 'face': 'S',
            'source': 'street photo brick course', **extra}


class FasciaBandUnitTest(unittest.TestCase):
    """Pure helpers: slab names, validation, cells and block states."""

    def test_brick_slab_names(self):
        for block, slab in (('bricks', 'brick_slab'), ('stone_bricks', 'stone_brick_slab'),
                            ('polished_blackstone_bricks', 'polished_blackstone_brick_slab'),
                            ('minecraft:deepslate_bricks[x=1]', 'deepslate_brick_slab'),
                            ('brick_slab', 'brick_slab'), ('brick_stairs', 'brick_slab')):
            self.assertEqual(FB.brick_slab(block), slab, block)
        self.assertIsNone(FB.brick_slab('brick_wall_nope'))

    def test_default_row_is_unchanged(self):
        row = band()
        FB.validate_fascia_band(row, 'p')
        self.assertEqual(FB.band_block(row, 'minecraft:gray_concrete'), 'minecraft:gray_concrete')
        self.assertEqual(FB.band_cells(row), [(11, 53, 21), (12, 53, 21), (13, 53, 21)])

    def test_block_states(self):
        self.assertEqual(FB.band_block(band(material='polished_blackstone_bricks'), 'x'),
                         'polished_blackstone_bricks')
        self.assertEqual(FB.band_block(band(material='bricks', course='half',
                                            size=[3, 1, 1]), 'x'), 'brick_slab[type=bottom]')
        self.assertEqual(FB.band_block(band(material='bricks', course='half',
                                            course_side='top'), 'x'), 'brick_slab[type=top]')
        self.assertEqual(FB.band_block(band(material='iron_trapdoor', course='thin'), 'x'),
                         'iron_trapdoor[half=bottom,open=false]')

    def test_path_follows_a_diagonal_wall_and_stacks_rows(self):
        row = band(path=[[10, 20], [11, 21], [12, 22], [12, 22]], size=[1, 2, 1])
        FB.validate_fascia_band(row, 'p')
        self.assertEqual(FB.band_cells(row), [
            (10, 53, 20), (11, 53, 21), (12, 53, 22),
            (10, 54, 20), (11, 54, 21), (12, 54, 22)])

    def refused(self, row, text):
        with self.assertRaises(SystemExit) as ctx:
            FB.validate_fascia_band(row, 'ctx')
        self.assertIn(text, str(ctx.exception))

    def test_refusals(self):
        self.refused(band(material='stone'), 'brick-family')
        self.refused(band(material='not_a_block_bricks'), 'known block')
        self.refused(band(material='bricks', fascia_colour='gray'), 'exclusive')
        self.refused(band(course='half'), 'needs a material')
        self.refused(band(course='quarter', material='bricks'), 'course must be')
        self.refused(band(material='bricks', course='half', size=[1, 2, 1]), 'size[1] must be 1')
        self.refused(band(material='bricks', course_side='top'), 'course_side needs')
        self.refused(band(material='bricks', course='half', course_side='mid'), 'bottom or top')
        self.refused(band(material='bricks', course='thin'), 'trapdoor')
        self.refused(band(path=[]), 'non-empty')
        self.refused(band(path=[[1, 1], [3, 1]]), 'adjacent')
        self.refused(band(path=[[1, 1.5]]), 'non-empty list of [x, z] ints')


class FasciaBandBuildTest(unittest.TestCase):
    """Seam: spec loading validates, the plan carries the band cells."""

    def setUp(self):
        self.cells = {(x, z) for x in range(10, 18) for z in range(20, 25)}

    def spec(self, rows):
        return {
            'name': 'unit_band', 'ways': {'99': 'A'}, 'storeys': {'A': 2},
            'roofs': {'A': {'kind': 'flat', 'material': 'smooth_stone'}},
            'groups': [{'nos': ['A'], 'front': 'S', 'mode': 'each'}],
            'modifies': [], 'floor_min': 50, 'step_max': 4, 'door_frame': True,
            'keep_edits': False, 'wall': 'bricks', 'floor': 'smooth_stone',
            'ledge_stair': False, 'facade_plan': _glazing_plan({}), 'details': {'A': rows},
        }

    def build(self, rows):
        with redirect_stdout(io.StringIO()):
            return F.build(self.spec(rows), footprints={'A': self.cells}, world=_StoneWorld())

    def test_brick_path_band_lands_on_the_diagonal(self):
        row = band(at=[10, 55, 20], size=[1, 1, 1], material='polished_blackstone_bricks',
                   path=[[10, 20], [11, 21], [12, 22], [13, 23]])
        plan = self.build([row])
        for x, z in ((10, 20), (11, 21), (12, 22), (13, 23)):
            self.assertEqual(plan.cells.get((x, 55, z)), 'minecraft:polished_blackstone_bricks')
        self.assertNotEqual(plan.cells.get((12, 55, 21)), 'minecraft:polished_blackstone_bricks')

    def test_half_course_places_a_slab(self):
        plan = self.build([band(at=[10, 55, 20], material='bricks', course='half')])
        self.assertEqual(plan.cells.get((11, 55, 20)), 'minecraft:brick_slab[type=bottom]')

    def test_legacy_row_still_concrete(self):
        plan = self.build([band(at=[10, 55, 20], fascia_colour='black')])
        self.assertEqual(plan.cells.get((10, 55, 20)), 'minecraft:black_concrete')

    def test_load_spec_refuses_a_non_brick_material(self):
        spec = self.spec([band(material='stone')])
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'band.json'
            path.write_text(json.dumps(spec))
            with self.assertRaises(SystemExit) as ctx:
                FS.load_spec(path)
        self.assertIn('brick-family', str(ctx.exception))


if __name__ == '__main__':
    unittest.main()
