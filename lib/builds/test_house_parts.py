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
             builder=H, offset=0, main_polygon=None, band_height=36, omit=(), fit=None,
             main_cells=None, retry=False, heights_update=None):
        main = P.requested_columns({'polygon': main_polygon or rect(0, 0, 8, 10)})
        part = P.requested_columns(parts[0] if parts else request())
        main = {(x, z + offset) for x, z in main}
        if main_cells is not None:
            main = set(main_cells)
        band = set()
        if parts and 'junction' in parts[0]:
            band = {tuple(c) for c in parts[0]['junction'].get('columns', [])
                    if isinstance(c, list) and len(c) == 2 and all(type(v) is int for v in c)}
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
        if fit:
            spec['roof_fit'] = {'A': fit}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'spec.json'
            path.write_text(json.dumps(spec))
            spec = builder.load_spec(path)
        live = mock.Mock(block=lambda x, y, z: 'minecraft:stone' if y < 30 else 'minecraft:air')
        heights = dict.fromkeys(main, 38) | dict.fromkeys(part, 33) | dict.fromkeys(band, band_height)
        heights.update(heights_update or {})
        for c in omit:
            heights.pop(c, None)
        self.height_calls = []
        registry = mock.Mock(owners=lambda *a, **kw: {}, owned=lambda *a, **kw: owners or {},
                             entries=lambda **kw: [mock.Mock(kind='build', pass_='feature')])
        with mock.patch.object(builder.osm_footprints, 'OSMIndex', return_value=index), \
                mock.patch.object(builder.osm_footprints, 'guard', return_value={'outside': {}}), \
                mock.patch.object(builder, 'fresh_planning_world', return_value=live), \
                mock.patch('floor_reference.floor_reference', return_value=30) as floors, \
                mock.patch('floor_reference.outside_ground', side_effect=lambda ps: dict.fromkeys(ps, 30)), \
                mock.patch('house_parts.surface_heights',
                           side_effect=lambda cols: self.height_calls.append(cols) or
                           ({} if height_missing else heights)), \
                mock.patch('site_kit.interior_ground_clears', return_value=set()), \
                mock.patch('cell_registry.view_registry', return_value=registry), \
                redirect_stdout(io.StringIO()):
            if retry:   # the public entry point, including the coverage retry
                return builder.build(spec), None, floors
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


def jrequest(columns=None, polygon=None, connection=None, junction=None, **updates):
    """Rear part behind a one-column roof-overhang band, evidence complete (synthetic)."""
    band = {'kind': 'roof_overhang', 'columns': columns or [[x, 10] for x in range(2, 6)],
            'evidence': [{'source': 'synthetic band', 'date': '2000-01-01',
                          'supports': ['extent', 'surface_height', 'roof_overhang', 'low_room']}],
            'unresolved': []}
    band.update(junction or {})
    return request(polygon or rect(2, 11, 6, 15), connection or [[3, 9], [3, 10]], junction=band, **updates)


class SpyHeights(dict):
    """Fails the test if resolve reads any height for a request that must refuse first."""
    def get(self, *args):
        raise AssertionError('height read before refusal')


class JunctionResolveTest(unittest.TestCase):
    MAIN = P.requested_columns({'polygon': rect(0, 0, 8, 10)})

    def resolve(self, row=None, cells=None, heights=None, **changes):
        row = row or jrequest()
        cells = cells or self.MAIN
        band = {tuple(c) for c in (row.get('junction') if isinstance(row.get('junction'), dict) else {}).get('columns', [])
                if isinstance(c, list) and len(c) == 2 and all(type(v) is int for v in c)}
        if heights is None:
            heights = (dict.fromkeys(cells, 38) | dict.fromkeys(P.requested_columns(row), 33)
                       | dict.fromkeys(band, 36))
        args = dict(cells=cells, front='N', floor=30, eave=36, way_columns=cells,
                    blocked=set(), owned=set(), heights=heights)
        args.update(changes)
        return P.resolve(row, **args)

    def test_supported_band_is_accepted_with_separate_semantics(self):
        r = self.resolve()
        self.assertIsNone(r['reason'], r)
        self.assertEqual(r['body'], self.MAIN)
        self.assertEqual(r['junction'], {(x, 10) for x in range(2, 6)})
        self.assertEqual(r['low'], r['part'] | r['junction'])
        self.assertTrue(r['junction'].isdisjoint(r['body'] | r['part']))
        self.assertEqual(r['junction_heights'], dict.fromkeys(r['junction'], 36))
        self.assertEqual(r['connection'], ((3, 9), (3, 10)))
        self.assertEqual(r['upper'], {(x, 9) for x in range(1, 7)})

    def test_without_the_key_the_same_geometry_keeps_the_legacy_refusal(self):
        row = jrequest()
        del row['junction']
        legacy = self.resolve(row)
        self.assertIn('cross the rear main-to-part boundary', legacy['reason'])
        merged = jrequest(polygon=rect(2, 10, 6, 15))
        del merged['junction']
        low = self.resolve(merged, heights=dict.fromkeys(self.MAIN, 38)
                           | dict.fromkeys(P.requested_columns(merged), 36))
        self.assertIn('lidar height conflicts', low['reason'])

    def test_unproven_or_malformed_junction_refuses_before_any_height_read(self):
        full = ['extent', 'surface_height', 'roof_overhang', 'low_room']
        cols = [[x, 10] for x in range(2, 6)]
        bad = [None, [], 'x', {'kind': 'parent_body'}, {'kind': None}, {'columns': []},
               {'columns': cols + [[2, 10]]}, {'columns': [[2.0, 10]]},
               {'columns': [[True, 10]]}, {'columns': [[2]]}, {'columns': 'x'},
               {'columns': [[x, 10] for x in range(2, 2 + 65)]},
               {'evidence': []}, {'evidence': None},
               {'unresolved': ['wall or overhang']}, {'unresolved': None}, {'unresolved': 'x'}]
        bad += [{'evidence': [{'source': 's', 'date': '2000', 'supports': [a for a in full if a != m]}]}
                for m in full]
        bad += [{'evidence': [{'source': 's', 'date': '', 'supports': full}]},
                {'evidence': [{'source': ' ', 'date': '2000', 'supports': full}]},
                {'evidence': [{'source': 's', 'date': '2000'}]},
                {'evidence': [{'source': 's', 'date': '2000', 'supports': [1]}]},
                {'evidence': ['s']}]
        for junction in bad:
            row = jrequest()
            if isinstance(junction, dict):
                row['junction'] = {**row['junction'], **junction}
            else:
                row['junction'] = junction
            with self.subTest(junction=junction):
                r = self.resolve(row, heights=SpyHeights())
                self.assertIn('junction', r['reason'])

    def test_valid_request_still_reports_missing_height_for_the_precheck(self):
        self.assertEqual(self.resolve(heights={})['reason'], P.MISSING_HEIGHT)

    def test_band_heights_must_be_finite_and_a_main_roof_overhang(self):
        part = P.requested_columns(jrequest())
        base = dict.fromkeys(self.MAIN, 38) | dict.fromkeys(part, 33)
        band = {(x, 10) for x in range(2, 6)}
        for value, expect in ((None, 'MISSING'), (float('nan'), 'MISSING'), (float('inf'), 'MISSING'),
                              (34, 'overhang'), (39, 'overhang'), (35, None), (38, None)):
            heights = base | dict.fromkeys(band, value)
            if value is None:
                heights.pop((3, 10))
                heights |= dict.fromkeys(band - {(3, 10)}, 36)
            with self.subTest(value=value):
                r = self.resolve(heights=heights)
                if expect == 'MISSING':
                    self.assertEqual(r['reason'], P.MISSING_HEIGHT)
                elif expect:
                    self.assertIn(expect, r['reason'])
                else:
                    self.assertIsNone(r['reason'])

    def test_true_high_low_part_column_and_narrow_passage_still_refuse(self):
        part = P.requested_columns(jrequest())
        heights = dict.fromkeys(self.MAIN, 38) | dict.fromkeys(part, 33) | dict.fromkeys(
            {(x, 10) for x in range(2, 6)}, 36)
        heights[(3, 12)] = 36
        self.assertIn('lidar height conflicts', self.resolve(heights=heights)['reason'])
        narrow = jrequest(columns=[[3, 10]])
        self.assertIn('interior clearance', self.resolve(narrow)['reason'])

    def test_band_must_be_one_bounded_connected_rear_strip(self):
        cases = {
            'front': [[x, -1] for x in range(2, 6)],
            'side': [[8, z] for z in range(5, 9)],
            'rear corner': [[8, 9], [3, 10]],
            'remote': [[x, 12] for x in range(2, 6)],
            'two deep': [[x, 10] for x in range(2, 6)] + [[3, 11]],
            'disconnected': [[2, 10], [5, 10]],
            'overlaps parent': [[3, 9], [3, 10]],
            'overlaps part': [[3, 10], [3, 11]],
            'too wide': [[x, 10] for x in range(-1, 9)],
        }
        for name, cols in cases.items():
            with self.subTest(name):
                part = rect(2, 11, 6, 15)
                r = self.resolve(jrequest(columns=cols, polygon=part))
                self.assertTrue(r['reason'] and 'junction' in r['reason'], r)

    def test_notch_predicate_admits_a_recess_but_not_a_side_or_corner_column(self):
        body = self.MAIN - {(4, 8), (4, 9)}
        geometry = lambda band, front='N': P._junction_geometry(
            band, body, {(4, 10), (3, 10), (5, 10)}, front, set(), set(), body)
        geometry({(4, 9)})
        geometry({(4, 8), (4, 9)})
        for band in ({(8, 9)}, {(8, 5)}, {(4, 11)}):
            with self.subTest(band=band), self.assertRaises(ValueError):
                geometry(band)

    def test_protection_and_home_cell_cover_the_band(self):
        for kw in ({'blocked': {(3, 10)}}, {'owned': {(3, 10)}}):
            with self.subTest(kw=kw):
                self.assertIn('junction intersects', self.resolve(**kw)['reason'])
        main = P.requested_columns({'polygon': rect(0, 118, 8, 128)})
        row = jrequest([[x, 128] for x in range(2, 6)], rect(2, 129, 6, 133), [[3, 127], [3, 128]])
        part_only = {tuple(c) for c in P.requested_columns(row)}
        way = main | part_only
        r = self.resolve(row, main, way_columns=main | {(2, 129)})
        self.assertIsNone(r['reason'], r)
        row = jrequest([[x, 128] for x in range(2, 6)] + [[x, 129] for x in range(2, 6)],
                       rect(2, 130, 6, 134), [[3, 127], [3, 128]])
        r = self.resolve(row, main, way_columns=main, heights=SpyHeights())
        self.assertIsNotNone(r['reason'])


class JunctionIntegrationTest(unittest.TestCase):
    """Normal ``Build`` with the real roof planner; only footprints, heights and world are doubles."""

    helper = HouseIntegrationTest()
    BAND = {(x, 10) for x in range(2, 6)}

    def plan(self, parts=None, **kw):
        return self.helper.plan(parts, **kw)

    def test_supported_band_is_accepted_with_unchanged_main_roof(self):
        baseline, _, _ = self.plan()
        plan, b, _ = self.plan([jrequest()])
        self.assertEqual(plan.part_reports[0]['status'], 'accepted', plan.part_reports)
        report = plan.part_reports[0]
        self.assertEqual(report['junction_kind'], 'roof_overhang')
        self.assertEqual(report['junction_columns'], sorted(map(list, self.BAND)))
        self.assertTrue(report['junction_evidence'])
        h = b.houses[0]
        self.assertEqual(h.part['junction'], self.BAND)
        self.assertEqual(h.body, P.requested_columns({'polygon': rect(0, 0, 8, 10)}))
        # parent's own roof covers each band column at the observed height
        for c in self.BAND:
            y, state = h.parent_roof[c]
            self.assertLessEqual(abs(y - 36), 1)
            self.assertGreaterEqual(y, 35)
            self.assertEqual(plan.cells[c[0], y, c[1]].split('[')[0].replace('minecraft:', ''),
                             state.split('[')[0].replace('minecraft:', ''))
        # floor, air, walls and a fully passable connection
        solid = lambda st: not st.endswith('air')
        for x, z in self.BAND | P.requested_columns(jrequest()):
            self.assertEqual(plan.cells[x, 29, z], 'minecraft:stone')
            self.assertEqual(plan.cells[x, 30, z] != 'minecraft:air', True)
        for c in ((3, 10), (4, 10)):
            self.assertEqual(plan.cells[c[0], 30, c[1]], 'minecraft:spruce_planks')
            for y in (31, 32):
                self.assertEqual(plan.cells[c[0], y, c[1]], 'minecraft:air')
        for c in ((2, 10), (5, 10)):   # band ends are exterior low-room walls, part height
            self.assertTrue(all(solid(plan.cells[c[0], y, c[1]]) for y in (30, 31, 32)))
            self.assertEqual(plan.cells[c[0], 33, c[1]], 'minecraft:bricks')
        for q in ((3, 8), (3, 9), (3, 10), (3, 11)):   # walkable path through the join
            self.assertEqual(plan.cells[q[0], 30, q[1]], 'minecraft:spruce_planks', q)
            for y in (31, 32):
                self.assertEqual(plan.cells[q[0], y, q[1]], 'minecraft:air', (q, y))
        for a in ((3, 9), (3, 10)):    # both connection columns have full N8 clearance, all built
            for dx in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    q = (a[0] + dx, a[1] + dz)
                    self.assertIn((q[0], q[1]), b.owner)
                    self.assertTrue(solid(plan.cells[q[0], 30, q[1]]), q)
        # main roof, eave and fringe are identical to the same body without any part
        main = P.requested_columns({'polygon': rect(0, 0, 8, 10)})
        roof = lambda p: {q: st for q, st in p.cells.items()
                          if (q[1] >= 36 or q[1] >= 35 and (q[0], q[2]) not in main)
                          and st != 'minecraft:air'}
        self.assertEqual(roof(plan), roof(baseline))
        self.assertEqual(max(y for (x, y, z), st in plan.cells.items() if st != 'minecraft:air'),
                         max(y for (x, y, z), st in baseline.cells.items() if st != 'minecraft:air'))
        # nothing new is built outside the low room and its own fringe
        fringe = {(x + dx, z + dz) for x, z in h.part['low'] for dx in (-1, 0, 1) for dz in (-1, 0, 1)}
        live = lambda p: {(x, z) for (x, y, z), st in p.cells.items() if st != 'minecraft:air'}
        self.assertTrue(live(plan) - live(baseline) <= fringe | h.part['low'])
        self.assertIsNone(h.rear)

    def test_missing_or_unresolved_evidence_and_bad_types_keep_the_legacy_plan(self):
        baseline, _, _ = self.plan()
        no_key = jrequest()
        del no_key['junction']
        variants = [no_key, jrequest(junction={'unresolved': ['wall or overhang']}),
                    jrequest(junction={'evidence': [{'source': 's', 'date': '2000',
                                                     'supports': ['extent']}]}),
                    jrequest(junction={'kind': 'parent_body'}), jrequest(columns=[[2.5, 10]]),
                    jrequest(junction={'columns': 'x'})]
        for row in variants:
            with self.subTest(row=row.get('junction')):
                plan, b, _ = self.plan([row])
                self.assertEqual(plan.cells, baseline.cells)
                self.assertEqual(plan.part_reports[0]['status'], 'refused')
                self.assertNotIn('junction_kind', plan.part_reports[0])
                self.assertFalse(hasattr(b.houses[0], 'part'))

    def test_foreign_fringe_owned_missing_and_true_high_columns_refuse_whole_part(self):
        cases = [dict(blocked={(3, 10)}),
                 dict(owners={(3, 31, 10): ('neighbour', 'minecraft:bricks')}),
                 dict(omit={(3, 10)}), dict(band_height=34), dict(band_height=40)]
        for kw in cases:
            with self.subTest(kw=kw):
                baseline, _, _ = self.plan(**{k: v for k, v in kw.items()
                                              if k in ('blocked', 'owners')})
                plan, b, _ = self.plan([jrequest()], **kw)
                self.assertEqual(plan.cells, baseline.cells)
                self.assertEqual(plan.part_reports[0]['status'], 'refused')
        # a genuinely high low-part column is still refused despite the band
        baseline, _, _ = self.plan()
        plan, _, _ = self.plan([jrequest()], heights_update={(3, 12): 36})
        self.assertEqual(plan.cells, baseline.cells)
        self.assertEqual(plan.part_reports[0]['status'], 'refused')

    def test_octant_parent_refuses_before_any_height_is_read(self):
        helper = HouseIntegrationTest()
        baseline, _, _ = helper.plan(fit='octant')
        plan, _, _ = helper.plan([jrequest()], fit='octant')
        self.assertEqual(plan.cells, baseline.cells)
        self.assertEqual(plan.part_reports[0]['reason'], 'junction needs column roof planner')
        self.assertEqual(helper.height_calls, [])

    def test_uncovered_band_rebuilds_the_exact_legacy_plan(self):
        baseline, _, _ = self.plan()
        # DSM says 38; the real eave roof is at 35-36, so the parent roof cannot cover it.
        with self.assertRaises(H.JunctionCoverage):
            self.plan([jrequest()], band_height=38)   # a single Build refuses loudly
        plan, _, _ = self.plan([jrequest()], band_height=38, retry=True)
        self.assertEqual(plan.cells, baseline.cells)
        report = plan.part_reports[0]
        self.assertEqual(report['status'], 'refused')
        self.assertEqual(report['reason'], 'main roof does not cover junction band; omitted')
        self.assertNotIn('junction_kind', report)

    def test_coverage_comes_from_the_parent_roof_not_other_blocks(self):
        plan, b, _ = self.plan([jrequest()])
        h = b.houses[0]
        # An unrelated tall block in the band column must not stand in for roof coverage.
        h.parent_roof = {}
        b.p.set(3, 36, 10, 'minecraft:stone_bricks')
        with self.assertRaises(H.JunctionCoverage):
            b.check_junctions()

    def test_retries_are_bounded_per_part_name(self):
        seen = []

        class Fake:
            def __init__(self, spec, refused=frozenset()):
                seen.append(refused)
                self.refused = refused

            def build(self):
                for name in ('a', 'b'):
                    if name not in self.refused:
                        raise H.JunctionCoverage([name])
                return 'plan'

        with mock.patch.object(H, 'Build', Fake):
            self.assertEqual(H.build({'parts': [{}, {}]}), 'plan')
            self.assertEqual(seen, [frozenset(), frozenset('a'), frozenset('ab')])
        class Stubborn(Fake):
            def build(self):
                raise H.JunctionCoverage(['a'])
        seen.clear()
        with mock.patch.object(H, 'Build', Stubborn), self.assertRaises(H.JunctionCoverage):
            H.build({'parts': [{}, {}]})
        self.assertEqual(len(seen), 2)

    def multi(self, parts, retry=False, band_heights=None):
        """Three far-apart parents A, B, C through the real roof planner (synthetic doubles)."""
        mains = {'A': P.requested_columns({'polygon': rect(0, 118, 8, 128)}),
                 'B': P.requested_columns({'polygon': rect(20, 118, 28, 128)}),
                 'C': P.requested_columns({'polygon': rect(40, 140, 54, 150)})}
        index = mock.Mock()
        index.cells.return_value = {c: i for i, cols in enumerate(mains.values()) for c in cols}
        index.buildings = [(None, {'osm_way_id': 99 + i}) for i in range(3)]
        spec = {'name': 'synthetic_multi', 'ways': {'99': 'A', '100': 'B', '101': 'C'},
                'roofs': dict.fromkeys('ABC', 'brick'), 'roof_pitch': dict.fromkeys('ABC', .75),
                'chimneys': dict.fromkeys('ABC', 'none'), 'parts': parts,
                'groups': [{'nos': ['A', 'B', 'C'], 'front': 'N', 'mode': 'each'}], 'floor_min': 30}
        if not parts:
            del spec['parts']
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'spec.json'
            path.write_text(json.dumps(spec))
            spec = H.load_spec(path)
        heights = {}
        for row in parts:
            heights |= dict.fromkeys(P.requested_columns(row), 33)
            band = map(tuple, row.get('junction', {}).get('columns', []))
            heights |= dict.fromkeys(band, (band_heights or {}).get(row['name'], 36))
        for cols in mains.values():
            heights |= dict.fromkeys(cols, 38)
        live = mock.Mock(block=lambda x, y, z: 'minecraft:stone' if y < 30 else 'minecraft:air')
        registry = mock.Mock(owners=lambda *a, **kw: {}, owned=lambda *a, **kw: {},
                             entries=lambda **kw: [mock.Mock(kind='build', pass_='feature')])
        with mock.patch.object(H.osm_footprints, 'OSMIndex', return_value=index), \
                mock.patch.object(H.osm_footprints, 'guard', return_value={'outside': {}}), \
                mock.patch.object(H, 'fresh_planning_world', return_value=live), \
                mock.patch('floor_reference.floor_reference', return_value=30), \
                mock.patch('floor_reference.outside_ground', side_effect=lambda ps: dict.fromkeys(ps, 30)), \
                mock.patch('house_parts.surface_heights', return_value=heights), \
                mock.patch('site_kit.interior_ground_clears', return_value=set()), \
                mock.patch('cell_registry.view_registry', return_value=registry), \
                redirect_stdout(io.StringIO()):
            if retry:
                return H.build(spec), mains
            builder = H.Build(spec)
            return builder.build(), builder

    def jpart(self, label, x, name):
        """Junction row: 4-column band at z=128 plus a 4x2 part; adds 12 columns to cell (0, 1)."""
        return jrequest([[x + i, 128] for i in range(2, 6)], rect(x + 2, 129, x + 6, 131),
                        [[x + 3, 127], [x + 3, 128]], name=name, parent=label)

    def lpart(self, label, x, name):
        """Legacy row: 4x4 part from z=128; alone it keeps home, with a junction it would not."""
        return request(rect(x + 2, 128, x + 6, 132), [[x + 3, 127], [x + 3, 128]],
                       name=name, parent=label)

    @staticmethod
    def home(owner):
        from cellmath import majority_cell
        return majority_cell(set(owner))

    def test_two_individually_safe_junctions_cannot_combine_to_move_home(self):
        ra, rb = self.jpart('A', 0, 'ra'), self.jpart('B', 20, 'rb')
        for single in (ra, rb):   # each is safe alone
            plan, b = self.multi([single])
            self.assertEqual([r['status'] for r in plan.part_reports], ['accepted'], plan.part_reports)
            self.assertEqual(self.home(b.owner), (0, 0))
        for order in ([ra, rb], [rb, ra]):
            plan, b = self.multi(order)
            by = {r['name']: r for r in plan.part_reports}
            first, second = order[0]['name'], order[1]['name']
            # junction rows are decided in request order, so the first listed is kept
            self.assertEqual(by[first]['status'], 'accepted')
            self.assertEqual(by[second]['status'], 'refused')
            self.assertIn('home cell', by[second]['reason'])
            self.assertEqual([r['name'] for r in plan.part_reports], [first, second])
            self.assertEqual(self.home(b.owner), (0, 0))   # combined final geometry keeps home

    def test_mixed_legacy_and_junction_rows_keep_home_in_both_orders(self):
        ja, lb = self.jpart('A', 0, 'ra'), self.lpart('B', 20, 'rb')
        alone, b = self.multi([lb])
        self.assertEqual(alone.part_reports[0]['status'], 'accepted')
        for order in ([ja, lb], [lb, ja]):
            plan, b = self.multi(order)
            by = {r['name']: r for r in plan.part_reports}
            self.assertEqual(by['ra']['status'], 'accepted')
            self.assertEqual(by['rb']['status'], 'refused')
            self.assertIn('home cell', by['rb']['reason'])
            self.assertEqual([r['name'] for r in plan.part_reports], [r['name'] for r in order])
            self.assertEqual(self.home(b.owner), (0, 0))

    def test_pure_legacy_and_all_refused_junctions_match_the_ordinary_plan(self):
        # Legacy rows keep their independent per-part home check: both are accepted.
        legacy = [self.lpart('A', 0, 'ra'), self.lpart('B', 20, 'rb')]
        plan, _ = self.multi(legacy)
        self.assertEqual([r['status'] for r in plan.part_reports], ['accepted', 'accepted'])
        ordinary, _ = self.multi([])
        refused = [self.jpart('A', 0, 'ra'), self.jpart('B', 20, 'rb')]
        for row in refused:
            row['junction']['unresolved'] = ['wall or overhang']
        again, _ = self.multi(refused)
        self.assertEqual([r['status'] for r in again.part_reports], ['refused', 'refused'])
        self.assertEqual(again.cells, ordinary.cells)
        mixed, _ = self.multi([refused[0], self.lpart('B', 20, 'rb')])
        self.assertEqual({r['name']: r['status'] for r in mixed.part_reports},
                         {'ra': 'refused', 'rb': 'accepted'})
        only_legacy, _ = self.multi([self.lpart('B', 20, 'rb')])
        self.assertEqual(mixed.cells, only_legacy.cells)

    def test_failed_junction_rebuild_restores_the_home_refused_legacy_part(self):
        ja, lb = self.jpart('A', 0, 'ra'), self.lpart('B', 20, 'rb')
        # Band DSM 38 cannot be covered by the real roof, so the junction fails after acceptance.
        for order in ([ja, lb], [lb, ja]):
            plan, _ = self.multi(order, retry=True, band_heights={'ra': 38})
            by = {r['name']: r for r in plan.part_reports}
            self.assertEqual(by['ra']['status'], 'refused')
            self.assertEqual(by['ra']['reason'], 'main roof does not cover junction band; omitted')
            self.assertEqual(by['rb']['status'], 'accepted')
            fresh, _ = self.multi([lb])
            self.assertEqual(plan.cells, fresh.cells)   # no clear/write leak from the failed band
        both_fail, _ = self.multi([ja], retry=True, band_heights={'ra': 38})
        ordinary, _ = self.multi([])
        self.assertEqual(both_fail.cells, ordinary.cells)

    def test_chimney_over_a_band_refuses_and_replans_the_exact_fallback(self):
        original = H.load_spec

        def chimney(at):
            def load(path):
                spec = original(path)
                spec['chimneys'] = {'A': [{'at': at}]}
                return spec
            return load

        helper = HouseIntegrationTest()
        with mock.patch.object(H, 'load_spec', chimney([3, 10])):
            baseline, _, _ = helper.plan()
            plan, _, _ = helper.plan([jrequest()], retry=True)
        self.assertEqual(plan.cells, baseline.cells)
        self.assertEqual(plan.part_reports[0]['status'], 'refused')
        self.assertEqual(plan.part_reports[0]['reason'], 'main roof does not cover junction band; omitted')
        self.assertIn('minecraft:flower_pot', baseline.cells.values())   # the chimney is real
        # control: an ordinary chimney elsewhere on the parent does not block the band
        with mock.patch.object(H, 'load_spec', chimney([3, 3])):
            control, b, _ = helper.plan([jrequest()])
        self.assertEqual(control.part_reports[0]['status'], 'accepted')
        self.assertIn('minecraft:flower_pot', control.cells.values())
        for c in self.BAND:
            y, state = b.houses[0].parent_roof[c]
            self.assertTrue(H.same_roof_block(state, control.cells[c[0], y, c[1]]))

    def test_roof_identity_allows_only_prefix_and_stair_shape_differences(self):
        same = H.same_roof_block
        self.assertTrue(same('brick_slab[type=bottom]', 'minecraft:brick_slab[type=bottom,waterlogged=false]'))
        self.assertTrue(same('minecraft:bricks', 'bricks'))
        stair = 'brick_stairs[facing=north,half=bottom,shape=straight]'
        self.assertTrue(same(stair, 'minecraft:brick_stairs[facing=north,half=bottom,shape=inner_left,waterlogged=false]'))
        for expected, actual in (
                ('brick_slab[type=bottom]', 'minecraft:bricks'),
                ('brick_slab[type=bottom]', 'minecraft:brick_slab[type=top]'),
                ('brick_slab[type=bottom]', 'minecraft:stone_brick_slab[type=bottom]'),
                ('brick_slab[type=bottom]', 'minecraft:air'),
                ('brick_slab[type=bottom]', 'minecraft:flower_pot'),
                (stair, 'minecraft:brick_stairs[facing=south,half=bottom,shape=straight]'),
                (stair, 'minecraft:brick_stairs[facing=north,half=top,shape=straight]'),
                (stair, 'minecraft:brick_slab[type=bottom]')):
            with self.subTest(actual=actual):
                self.assertFalse(same(expected, actual))

    def test_legacy_parts_without_a_junction_report_nothing_new(self):
        plan, _, _ = self.plan([request()])
        self.assertEqual(plan.part_reports[0]['status'], 'accepted')
        self.assertFalse({'junction_kind', 'junction_columns', 'junction_evidence'}
                         & set(plan.part_reports[0]))


if __name__ == '__main__':
    unittest.main()
