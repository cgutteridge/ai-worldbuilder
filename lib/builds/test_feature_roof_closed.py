"""Closed roof regressions over a low deck beside a pitched mass."""

from contextlib import redirect_stdout
from unittest import mock
import io
import json
from pathlib import Path
import tempfile
import unittest

import numpy as np

from feature_build_fixtures import (
    PitchedZonesFixture, _StoneWorld, _entrance_row, build_spec,
    start_lidar_fixture as setUpModule,
    stop_lidar_fixture as tearDownModule,
)
import feature_build as F
import feature_roof_zones as FZ
from feature_roof_closed import closed_roof_gaps, closed_roof_lines, guard_closed_roof


class _GroundWorld:
    def block(self, x, y, z):
        return 'minecraft:stone' if y < 40 else 'minecraft:air'


class ClosedRoofTest(PitchedZonesFixture, unittest.TestCase):
    """A valid two-block entrance must leave its overhead roof intact."""

    def _deck_inputs(self):
        spec = self._spec('pitched', [43, 48], material='stone_brick')
        # A one-storey flat strip beside a taller pitched region. The entrance
        # clears an inward vestibule beneath the strip, including its lintel Y.
        spec['facade_plan'] = {'A': {'entrances': [
            _entrance_row(face='W', at=[10, 22], leaves=2),
        ]}}
        dsm = np.full((7, 11), 43.0)
        for i, height in enumerate([43, 43, 43, 48, 49, 51, 50, 49, 48]):
            dsm[:, i + 1] = height
        data = {'A': {**self.ridge_zone_data['A'], 'dsm': dsm}}
        return spec, data

    def _build_deck(self):
        spec, data = self._deck_inputs()
        out = io.StringIO()
        builder = F.Build(spec, footprints={'A': self.cells},
                          world=_GroundWorld(), zone_data=data)
        with mock.patch.object(FZ, 'metres_aod_to_y', side_effect=int), redirect_stdout(out):
            plan = builder.build()
        return builder, plan, out.getvalue()

    def test_entrance_clear_keeps_the_flat_roof_over_its_vestibule(self):
        builder, plan, out = self._build_deck()
        self.assertTrue(builder.features[0].door_cells, out)
        feature = builder.features[0]
        cleared = [(x, y, z) for (x, z), y in feature.zone_roof.items()
                   if plan.cells.get((x, y, z)) == 'minecraft:air']
        self.assertEqual(cleared, [])
        self.assertEqual(plan.roof_gaps, [])
        self.assertTrue(any('_stairs[' in state for state in plan.cells.values()))
        # The roof and lintel stay above two blocks of clear vestibule air.
        for z in (22, 23):
            self.assertEqual(plan.cells[(11, 42, z)], 'minecraft:air')
            self.assertNotEqual(plan.cells[(11, 43, z)], 'minecraft:air')

    def test_final_deck_gap_fails_cli_before_preview_or_apply(self):
        spec, data = self._deck_inputs()
        real = F.Build.street_face

        def carve(builder, f):
            real(builder, f)
            for z in (22, 23):
                builder.set(11, f.zone_roof[(11, z)], z, 'air')

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'spec.json'
            path.write_text(json.dumps(spec))
            with mock.patch.object(F.Build, 'street_face', carve), \
                    mock.patch.object(FZ, 'metres_aod_to_y', side_effect=int), \
                    mock.patch.object(F, 'preview') as preview, \
                    mock.patch.object(F, 'apply') as apply, redirect_stdout(io.StringIO()):
                with self.assertRaisesRegex(SystemExit, r'closed-roof check failed:.*') as failure:
                    F.run(path, footprints={'A': self.cells}, world=_GroundWorld(), zone_data=data)
            self.assertIn('gap 2 column(s)', str(failure.exception))
            self.assertIn('A/level 43', str(failure.exception))
            preview.assert_not_called()
            apply.assert_not_called()

    def test_missing_deleted_and_air_membranes_have_separate_gap_records(self):
        builder, plan, _ = self._build_deck()
        for z in (22, 23):
            del plan.cells[(11, 43, z)]
        plan.set(18, builder.features[0].zone_roof[(18, 22)], 22, 'cave_air')
        gaps = builder._closed_roof_gaps()
        self.assertEqual(sorted(g['size'] for g in gaps), [1, 2])
        self.assertIn('bounds (11, 43, 22, 11, 43, 23)', '\n'.join(closed_roof_lines(gaps)))
        with self.assertRaises(SystemExit):
            guard_closed_roof(gaps)

    def test_solid_skylight_replacement_closes_a_roof_but_carpet_alone_does_not(self):
        builder, plan, _ = self._build_deck()
        point = (11, 43, 22)
        plan.set(*point, 'glass')
        self.assertEqual(builder._closed_roof_gaps(), [])
        plan.set(*point, 'gray_carpet')
        self.assertEqual(builder._closed_roof_gaps()[0]['size'], 1)

    def test_join_gap_names_both_adjoining_regions(self):
        roof = {'A': {(x, 0): 5 for x in range(4)}}
        regions = {('A', (x, 0)): 'flat deck' if x < 2 else 'cross gable' for x in range(4)}
        gaps = closed_roof_gaps({(0, 5, 0): 'stone', (3, 5, 0): 'stone'},
                                roof, regions, lambda state: state == 'stone')
        self.assertEqual(len(gaps), 1)
        self.assertEqual(gaps[0]['size'], 2)
        self.assertEqual(gaps[0]['regions'], ['cross gable', 'flat deck'])

    def test_unzoned_flat_and_pitched_roofs_also_detect_later_clears(self):
        cells = {(x, z) for x in range(10, 17) for z in range(20, 27)}
        for kind in ('flat', 'pitched'):
            with self.subTest(kind=kind), redirect_stdout(io.StringIO()):
                builder = F.Build(build_spec(kind=kind, material='stone_brick'),
                                  footprints={'A': cells}, world=_StoneWorld())
                plan = builder.build()
                self.assertEqual(plan.roof_gaps, [])
                y = builder._roof_levels[(13, 23)]
                plan.set(13, y, 23, 'air')
                self.assertEqual(builder._closed_roof_gaps(), [
                    {'size': 1, 'bounds': (13, y, 23, 13, y, 23), 'regions': ['A']},
                ])
