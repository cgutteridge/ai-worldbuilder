"""Roof skins must keep the exposed shell in its wall material."""
from __future__ import annotations

from contextlib import redirect_stdout
import io
import unittest
from unittest import mock

import numpy as np

import feature_build as F
import feature_roof_zones as FZ
from feature_build_fixtures import (
    _StoneWorld, build_spec,
    start_lidar_fixture as setUpModule,
    stop_lidar_fixture as tearDownModule,
)


class RoofWallMaterialTest(unittest.TestCase):
    """Synthetic gable with a lower flat deck against its end wall."""

    @classmethod
    def setUpClass(cls):
        cells = {(x, z) for x in range(10, 22) for z in range(20, 32)}
        spec = build_spec(storeys=2, kind='pitched', material='stone_brick', floor_y=40)
        spec['roofs']['A']['stairs'] = 'fit'
        spec['zones'] = {'A': {
            'from': 'lidar', 'levels': 'auto', 'bucket': 4, 'axis_deg': 0,
            'surface': 'fit', 'regions': [
                [[10, 20], [22, 20], [22, 26], [10, 26]],
                [[10, 26], [22, 26], [22, 32], [10, 32]],
            ],
        }}
        fine = np.full((14, 14), 40.0)
        for x, z in cells:
            fine[z - 19, x - 9] = 47.2 if z < 26 else 53.2 - abs(x + 0.5 - 16)
        data = {'A': {'x0': 9, 'z0': 19, 'dsm': np.round(fine), 'dsm_fine': fine,
                      'ground_y': np.full(fine.shape, 40)}}
        output = io.StringIO()
        with mock.patch.object(FZ, 'metres_aod_to_y', side_effect=lambda m: int(m)), redirect_stdout(output):
            cls.builder = F.Build(spec, footprints={'A': cells}, world=_StoneWorld(), zone_data=data)
            cls.plan = cls.builder.build()
        cls.feature = cls.builder.features[0]
        cls.output = output.getvalue()

    def test_gable_end_below_membrane_stays_wall_brick(self):
        f = self.feature
        positions = [(x, y, 31) for x in range(10, 22)
                     for y in range(f.zone_eave[(x, 31)], f.zone_roof[(x, 31)])]
        self.assertTrue(positions)
        self.assertEqual({self.plan.cells[q] for q in positions}, {'minecraft:bricks'})

    def test_wall_above_lower_flat_deck_stays_wall_brick(self):
        f = self.feature
        positions = [(x, y, 26) for x in range(10, 22)
                     for y in range(f.zone_roof[(x, 25)] + 1, f.zone_roof[(x, 26)])]
        self.assertTrue(positions)
        self.assertEqual({self.plan.cells[q] for q in positions}, {'minecraft:bricks'})

    def test_check_reports_roof_material_in_both_wall_bands(self):
        f = self.feature
        gable = (15, f.zone_roof[(15, 31)] - 1, 31)
        flat_join = (15, f.zone_roof[(15, 25)] + 1, 26)
        with mock.patch.dict(self.plan.cells, {gable: 'minecraft:stone_bricks',
                                              flat_join: 'minecraft:stone_brick_slab[type=bottom]'}):
            lines = self.builder._check_roof_wall_material()
        self.assertEqual(len(lines), 1)
        self.assertIn('2 roof-material blocks in wall columns', lines[0])
        self.assertIn(str(gable), lines[0])
        self.assertIn(str(flat_join), lines[0])

    def test_check_accepts_membrane_and_interior_roof_skin(self):
        self.assertEqual(self.builder._check_roof_wall_material(), [])
        f = self.feature
        interior_skin = (14, f.zone_roof[(14, 29)] - 1, 29)
        self.assertIn('stone_brick', self.plan.cells[interior_skin])
        self.assertNotIn('roof-material blocks in wall columns', self.output)
