"""Synthetic-only acceptance fixtures for explicit lower rear house masses."""
import hashlib
import io
import json
from contextlib import redirect_stdout
from pathlib import Path
import tempfile
import unittest
import types

import numpy as np
from unittest import mock

import house_build as H
import house_parts as P


def rect(x0, z0, x1, z1):
    return [[x0, z0], [x1, z0], [x1, z1], [x0, z1]]


def request(polygon=None, connection=None, **updates):
    row = {'name': 'rear', 'parent': 'A', 'kind': 'rear_extension',
           'polygon': polygon or rect(2, 10, 6, 14),
           'connection': connection or [[3, 9], [3, 10]], 'wall_height': 3,
           'roof': {'kind': 'flat', 'material': 'brick'},
           'evidence': [{'source': 'synthetic fixture', 'date': '2000-01-01',
                         'supports': ['outline', 'height', 'parent', 'rear', 'connection']}]}
    row.update(updates)
    return row


class ResolveTest(unittest.TestCase):
    def resolve(self, row=None, cells=None, **changes):
        row = row or request()
        cells = cells or P.requested_columns({'polygon': rect(0, 0, 8, 10)})
        part = P.requested_columns(row)
        heights = dict.fromkeys(cells, 38) | dict.fromkeys(part, 30 + row.get('wall_height', 3))
        args = dict(cells=cells, front='N', floor=30, eave=36,
                    way_columns=cells, blocked=set(), owned=set(), heights=heights)
        args.update(changes)
        return P.resolve(row, **args)

    def test_in_way_l_and_outside_way_keep_main_body(self):
        main = P.requested_columns({'polygon': rect(0, 0, 8, 10)})
        part = P.requested_columns(request())
        for cells in (main, main | part):
            result = self.resolve(cells=cells)
            self.assertIsNone(result['reason'])
            self.assertEqual(result['body'], main)
            self.assertEqual(result['part'], part)
            self.assertEqual(result['connection'], ((3, 9), (3, 10)))

    def test_rotated_mirrored_dimensions_heights_and_materials(self):
        for width, depth, height, material in ((8, 10, 3, 'brick'), (11, 7, 4, 'stone')):
            for turn, mirror in ((0, 1), (1, 1), (2, 1), (3, 1), (1, -1)):
                def vector(x, z):
                    x *= mirror
                    for _ in range(turn):
                        x, z = -z, x
                    return x, z
                def polygon(poly):
                    return [list(vector(x, z)) for x, z in poly]
                def cell(x, z):
                    u, v = vector(x + .5, z + .5)
                    return [round(u - .5), round(v - .5)]
                main = P.requested_columns({'polygon': polygon(rect(0, 0, width, depth))})
                row = request(polygon(rect(2, depth, width - 2, depth + 4)),
                              [cell(3, depth - 1), cell(3, depth)], wall_height=height,
                              roof={'kind': 'flat', 'material': material})
                d = vector(0, -1)
                front = next(f for f, delta in P.DIRS.items() if delta == d)
                result = self.resolve(row, main, front=front)
                self.assertIsNone(result['reason'], (turn, mirror, result))
                self.assertEqual(result['body'], main)
                self.assertEqual(result['height'], height)

    def test_oblique_and_concave_main_bodies_keep_their_own_columns(self):
        for polygon in ([[0, 0], [12, 4], [9, 13], [-3, 9]],
                        [[0, 0], [8, 0], [8, 14], [6, 14], [6, 10], [0, 10]]):
            main = P.requested_columns({'polygon': polygon})
            row = request(rect(2, 10, 6, 14), [[3, 9], [3, 10]])
            # Explicit partition: only the caller's low polygon is removed.
            result = self.resolve(row, main | P.requested_columns(row))
            self.assertIsNone(result['reason'], result)
            self.assertEqual(result['body'], main - P.requested_columns(row))

    def test_missing_conflicting_evidence_height_and_unsupported_forms(self):
        for changes in ({'evidence': []}, {'unresolved': ['height']}, {'wall_height': 5},
                        {'roof': {'kind': 'hip', 'material': 'brick'}},
                        {'connection': [[0, 9], [0, 10]]}, {'kind': 'outrigger'}):
            with self.subTest(changes=changes):
                self.assertTrue(self.resolve(request(**changes))['reason'])
        for heights in ({}, {(3, 9): 38}, dict.fromkeys(P.requested_columns(request()), 38)):
            self.assertTrue(self.resolve(heights=heights)['reason'])
        self.assertIn('below main eave', self.resolve(eave=33)['reason'])

    def test_neighbour_ownership_home_movement_and_detachment(self):
        self.assertIn('neighbour', self.resolve(blocked={(3, 11)})['reason'])
        self.assertIn('owned', self.resolve(owned={(3, 11)})['reason'])
        row = request(rect(2, 11, 6, 15))
        self.assertTrue(self.resolve(row)['reason'])
        row = request(rect(2, 128, 6, 260), [[3, 127], [3, 128]])
        main = P.requested_columns({'polygon': rect(0, 118, 8, 128)})
        self.assertIn('home cell', self.resolve(row, main)['reason'])


class SurfaceHeightTest(unittest.TestCase):
    def sample(self, offset, *, missing_pixel=False):
        """Exercise the real provider facade using only a synthetic cached tile."""
        import lidar_provider as lp
        main = P.requested_columns({'polygon': rect(0, 0, 8, 10)})
        part = P.requested_columns(request())
        columns = main | part
        dsm = np.full((8, 14), 38.0 - offset)
        for x, z in part:
            dsm[x, z] = 33.0 - offset
        if missing_pixel:
            dsm[3, 11] = np.nan
        tile = mock.Mock(missing=mock.Mock(return_value=False))
        seen = []

        def sample(client, x0, z0, x1, z1, *, geocraft=True):
            seen.append(geocraft)
            # Model the provider boundary: its default destroys per-pixel no-data.
            return {'dsm': np.nan_to_num(dsm) if geocraft else dsm}

        provider = types.SimpleNamespace(LidarTiles=mock.Mock(return_value=tile),
                                         mc_heights=sample,
                                         mc_box_en=mock.Mock(return_value=(0, 0, 8, 14)))
        with mock.patch.object(lp, 'load_lidar_module', return_value=provider), \
                mock.patch('world_frame.load_frame', return_value=types.SimpleNamespace(y_offset=offset)):
            heights = P.surface_heights(columns)
        provider.LidarTiles.assert_called_once_with(download=False)
        tile.missing.assert_called_once_with('DSM', 0, 0, 8, 14)
        self.assertEqual(seen, [False])
        resolved = P.resolve(request(), cells=main, front='N', floor=30, eave=36,
                             way_columns=main, blocked=set(), owned=set(), heights=heights)
        return heights, resolved

    def test_dsm_metres_aod_are_converted_to_minecraft_y(self):
        for offset in (11, -9):
            with self.subTest(offset=offset):
                heights, resolved = self.sample(offset)
                self.assertEqual(heights[3, 11], 33)
                self.assertEqual(heights[3, 9], 38)
                self.assertIsNone(resolved['reason'])

    def test_cached_tile_with_missing_dsm_pixel_refuses_part(self):
        # At offset 33, zero-filled no-data would masquerade as the requested roof.
        heights, resolved = self.sample(33, missing_pixel=True)
        self.assertTrue(np.isnan(heights[3, 11]))
        self.assertEqual(resolved['reason'], P.MISSING_HEIGHT)


class HouseIntegrationTest(unittest.TestCase):
    def plan(self, parts=None, *, in_way=False, blocked=None, owners=None, height_missing=False,
             builder=H, offset=0, main_polygon=None):
        main = P.requested_columns({'polygon': main_polygon or rect(0, 0, 8, 10)})
        part = P.requested_columns(parts[0] if parts else request())
        main = {(x, z + offset) for x, z in main}
        if not parts:
            part = {(x, z + offset) for x, z in part}
        footprint = main | part if in_way else main
        index = mock.Mock()
        index.cells.return_value = dict.fromkeys(footprint, 0) | dict.fromkeys(blocked or [], 1)
        index.buildings = [(None, {'osm_way_id': 99}), (None, {'osm_way_id': 100})]
        spec = {'name': 'synthetic_rear', 'ways': {'99': 'A'}, 'roofs': {'A': 'brick'},
                'roof_pitch': {'A': .75}, 'chimneys': {'A': 'none'},
                'groups': [{'nos': ['A'], 'front': 'N', 'mode': 'each'}], 'floor_min': 30}
        if parts is not None:
            spec['parts'] = parts
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'spec.json'
            path.write_text(json.dumps(spec))
            spec = builder.load_spec(path)
        live = mock.Mock(block=lambda x, y, z: 'minecraft:stone' if y < 30 else 'minecraft:air')
        heights = dict.fromkeys(main, 38) | dict.fromkeys(part, 33)
        registry = mock.Mock(owned=lambda *a, **kw: owners or {},
                             entries=lambda **kw: [mock.Mock(kind='build', pass_='feature')])
        with mock.patch.object(builder.osm_footprints, 'OSMIndex', return_value=index), \
                mock.patch.object(builder.osm_footprints, 'guard', return_value={'outside': {}}), \
                mock.patch.object(builder, 'fresh_planning_world', return_value=live), \
                mock.patch('floor_reference.floor_reference', return_value=30) as floors, \
                mock.patch('floor_reference.outside_ground', side_effect=lambda ps: dict.fromkeys(ps, 30)), \
                mock.patch('house_parts.surface_heights', return_value={} if height_missing else heights), \
                mock.patch('site_kit.interior_ground_clears', return_value=set()), \
                mock.patch('cell_registry.view_registry', return_value=registry), \
                redirect_stdout(io.StringIO()):
            b = builder.Build(spec)
            plan = b.build()
            return plan, b, floors

    def test_join_low_roof_floor_main_ridge_and_clearing(self):
        baseline, _, _ = self.plan()
        for inside in (False, True):
            plan, b, floors = self.plan([request()], in_way=inside)
            self.assertEqual(plan.part_reports[0]['status'], 'accepted')
            h = b.houses[0]
            self.assertEqual(h.b, 30)
            self.assertEqual(set(floors.call_args.args[2]), h.original_cells)
            self.assertEqual(max(y for (x, y, z), st in plan.cells.items() if st != 'minecraft:air'),
                             max(y for (x, y, z), st in baseline.cells.items() if st != 'minecraft:air'))
            for c in ((3, 9), (3, 10)):
                self.assertEqual(plan.cells[c[0], 30, c[1]], 'minecraft:spruce_planks')
                for y in (31, 32):
                    self.assertEqual(plan.cells[c[0], y, c[1]], 'minecraft:air')
            self.assertEqual(plan.cells[3, 33, 11], 'minecraft:bricks')
            self.assertEqual(plan.cells[3, 36, 11], 'minecraft:air')
            self.assertEqual(plan.cells[3, 29, 11], 'minecraft:stone')
            self.assertIn((3, 14), b.cols)
            self.assertIsNone(h.rear)
            self.assertFalse(any('_door' in st for (x, y, z), st in plan.cells.items() if (x, z) in h.part['part']))

    def test_wide_shallow_main_roof_is_identical_above_the_join(self):
        polygon = rect(0, 0, 12, 4)
        baseline, _, _ = self.plan(main_polygon=polygon)
        row = request(rect(2, 4, 10, 8), [[3, 3], [3, 4]])
        plan, _, _ = self.plan([row], main_polygon=polygon)
        self.assertEqual(plan.part_reports[0]['status'], 'accepted')
        main = P.requested_columns({'polygon': polygon})
        roof = lambda p: {q: st for q, st in p.cells.items()
                          if (q[1] >= 36 or q[1] >= 35 and (q[0], q[2]) not in main)
                          and st != 'minecraft:air'}
        self.assertEqual(roof(plan), roof(baseline))

    def test_refused_requests_preserve_legacy_plan(self):
        baseline, _, _ = self.plan()
        for parts in ([request(parent='missing')], [request(), request(name='overlap')],
                      [request(evidence=[])], [request(unresolved=['date conflict'])]):
            plan, _, _ = self.plan(parts)
            self.assertEqual(plan.cells, baseline.cells)
            self.assertTrue(all(r['status'] == 'refused' for r in plan.part_reports))
        plan, _, _ = self.plan([request()], height_missing=True)
        self.assertEqual(plan.cells, baseline.cells)

    def test_neighbour_and_feature_ownership_refuse_whole_part(self):
        for kw in ({'blocked': {(3, 11)}}, {'owners': {(3, 31, 11): ('neighbour', 'minecraft:bricks')}}):
            plan, b, _ = self.plan([request()], **kw)
            self.assertEqual(plan.part_reports[0]['status'], 'refused')
            self.assertFalse(hasattr(b.houses[0], 'part'))

    def test_cross_cell_requested_inputs_survive_refusal(self):
        row = request(rect(2, 10, 6, 300), unresolved=['height'])
        plan, _, _ = self.plan([row])
        from cellmath import cell_of
        self.assertIn(cell_of(3, 299), plan._input_cells)
        self.assertEqual(plan.part_reports[0]['status'], 'refused')

    def test_accepted_cross_cell_geometry_is_stamped_and_cleared(self):
        row = request(rect(2, 130, 6, 134), [[3, 129], [3, 130]])
        plan, b, _ = self.plan([row], offset=120)
        self.assertEqual(plan.part_reports[0]['status'], 'accepted')
        from cellmath import cell_of
        self.assertIn(cell_of(3, 133), plan._input_cells)
        self.assertIn((3, 133), b.owner)
        self.assertIn((3, 133), b.cols)
        self.assertEqual(plan.cells[3, 33, 133], 'minecraft:bricks')
        self.assertEqual(plan.cells[3, 50, 133], 'minecraft:air')

    def test_no_parts_matches_empty_parts_byte_for_byte(self):
        legacy, _, _ = self.plan()
        empty, _, _ = self.plan([])
        serialize = lambda p: json.dumps(sorted(p.cells.items()), separators=(',', ':')).encode()
        self.assertEqual(serialize(legacy), serialize(empty))
        self.assertEqual(hashlib.sha256(serialize(legacy)).hexdigest(), '69ba5e25f9b64c79629efd88fbc87917bc916cb5dea5bdfcbc1b1c446b2abd60')


if __name__ == '__main__':
    unittest.main()
