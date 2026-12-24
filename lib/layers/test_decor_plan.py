"""Decor plan from aerial/photos with provenance (#150)."""
from __future__ import annotations

import copy
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import barrier_vocab as bv
import decision_record as dr
import decor_plan as dp
import provenance as prov
import street_furniture as sf


class TestBuildingBorderHedges(unittest.TestCase):
    """Aerial dark-green ring outside a footprint becomes hedge plan items."""

    def test_shade_ring_around_footprint_becomes_hedge_with_aerial_provenance(self):
        # Tall footprint; shade columns on the west face outside (≥ min_cells).
        footprint = {(x, z) for x in range(4, 7) for z in range(4, 9)}
        border = [(3, z) for z in range(4, 9)]  # west of footprint, 5 columns
        rgb = {q: (0.1, 0.4, 0.1) for q in border}
        with mock.patch('ground_sources.aerial_class', return_value='shade'):
            items = dp.aerial_building_border_hedges(
                footprint, rgb, canopy=set(), evidence_ids=['aerial1'],
            )
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(item['kind'], 'hedge')
        self.assertEqual(item['role'], 'barrier')
        self.assertTrue(item['allow_against_build'])
        self.assertEqual(sorted(tuple(c) for c in item['cells']), border)
        self.assertEqual(item['provenance']['source'], 'aerial')
        self.assertEqual(item['provenance']['confidence'], 'medium')
        self.assertEqual(item['provenance']['evidence_ids'], ['aerial1'])
        self.assertFalse(prov.is_unresolved(item['provenance']))

    def test_blue_grey_shadow_ring_is_not_a_hedge(self):
        """Shadow beside a shopfront (hue ~215, classed shade) makes no hedge item (2026-12 51,-37)."""
        footprint = {(x, z) for x in range(4, 7) for z in range(4, 9)}
        border = [(3, z) for z in range(4, 9)]
        rgb = {q: (0.14, 0.17, 0.23) for q in border}
        self.assertEqual(dp.aerial_building_border_hedges(footprint, rgb, canopy=set()), [])

    def test_green_strip_without_lidar_relief_is_unresolved(self):
        """Green colour on flat lidar ground is listed unresolved, not built; raised strips stay resolved."""
        import numpy as np
        footprint = {(x, z) for x in range(4, 7) for z in range(4, 9)}
        border = [(3, z) for z in range(4, 9)]
        rgb = {q: (0.1, 0.4, 0.1) for q in border}

        def hm(raise_):
            n = 12
            return {'x0': 0, 'z0': 0, 'h': np.full((n, n), 30 + raise_), 'terrain': np.full((n, n), 30),
                    'kind': np.zeros((n, n), dtype=int)}
        with mock.patch('ground_sources.aerial_class', return_value='shade'):
            flat = dp.aerial_building_border_hedges(footprint, rgb, canopy=set(), lidar_hm=hm(0))
            raised = dp.aerial_building_border_hedges(footprint, rgb, canopy=set(), lidar_hm=hm(2))
        self.assertTrue(prov.is_unresolved(flat[0]['provenance']))
        self.assertIn('lidar', flat[0]['provenance']['unresolved_reason'])
        self.assertFalse(prov.is_unresolved(raised[0]['provenance']))

    def test_canopy_columns_are_not_building_border_hedges(self):
        footprint = {(5, 5)}
        border = [(4, 5), (6, 5), (5, 4), (5, 6)]
        rgb = {q: (0.1, 0.4, 0.1) for q in border}
        canopy = set(border)
        with mock.patch('ground_sources.aerial_class', return_value='shade'):
            items = dp.aerial_building_border_hedges(footprint, rgb, canopy=canopy)
        self.assertEqual(items, [])

    def test_short_fragment_becomes_unresolved_not_silent(self):
        """A one-column shade touch is listed unresolved instead of dropped."""
        footprint = {(5, 5)}
        rgb = {(4, 5): (0.1, 0.4, 0.1)}
        with mock.patch('ground_sources.aerial_class', return_value='shade'):
            items = dp.aerial_building_border_hedges(
                footprint, rgb, canopy=set(), min_cells=4,
            )
        self.assertEqual(len(items), 1)
        self.assertTrue(prov.is_unresolved(items[0]['provenance']))
        self.assertIn('too short', items[0]['provenance']['unresolved_reason'])


class TestFreeStandingHedges(unittest.TestCase):
    """Dark-green strips away from buildings become hedges (I-035)."""

    SHADE = (0.1, 0.4, 0.1)

    def hedges(self, cols, *, canopy=(), footprint=(), taken=(), hm=None):
        rgb = {q: self.SHADE for q in cols}
        with mock.patch('ground_sources.aerial_class', return_value='shade'):
            return dp.aerial_free_hedges(
                set(footprint), rgb, set(canopy), set(taken), lidar_hm=hm,
                evidence_ids=['aerial1'])

    def hm(self, raised):
        import numpy as np
        hm = {'x0': 0, 'z0': 0, 'terrain': np.full((20, 20), 64),
              'h': np.full((20, 20), 64), 'kind': np.zeros((20, 20))}
        for x, z in raised:
            hm['h'][x, z] = 66
        return hm

    def test_thin_strip_is_a_resolved_aerial_hedge(self):
        strip = [(5, z) for z in range(2, 9)]
        items = self.hedges(strip)
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual((item['kind'], item['role']), ('hedge', 'barrier'))
        self.assertEqual(sorted(tuple(c) for c in item['cells']), strip)
        self.assertEqual(item['provenance']['source'], 'aerial')
        self.assertFalse(prov.is_unresolved(item['provenance']))
        self.assertFalse(item.get('allow_against_build'))

    def test_short_or_wide_shade_is_not_a_hedge(self):
        self.assertEqual(self.hedges([(5, z) for z in range(2, 5)]), [])
        blob = [(x, z) for x in range(2, 8) for z in range(2, 8)]
        self.assertEqual(self.hedges(blob), [])

    def test_canopy_footprint_and_taken_columns_are_excluded(self):
        strip = [(5, z) for z in range(2, 9)]
        self.assertEqual(self.hedges(strip, canopy=strip), [])
        self.assertEqual(self.hedges(strip, footprint=strip), [])
        self.assertEqual(self.hedges(strip, taken=strip[:4]), [])

    def test_lidar_must_show_the_strip_raised_one_to_three(self):
        strip = [(5, z) for z in range(2, 9)]
        self.assertEqual(len(self.hedges(strip, hm=self.hm(strip))), 1)
        self.assertEqual(self.hedges(strip, hm=self.hm([])), [])

    def test_tree_kind_columns_do_not_confirm_a_hedge(self):
        from lidar_heightmap import TREE
        strip = [(5, z) for z in range(2, 9)]
        hm = self.hm(strip)
        for x, z in strip:
            hm['kind'][x, z] = TREE
        self.assertEqual(self.hedges(strip, hm=hm), [])

    def test_designer_strip_outranks_aerial_free_hedge(self):
        strip = [(5, z) for z in range(2, 9)]
        rgb = {q: self.SHADE for q in strip}
        designer = [{'kind': 'iron_bars', 'cells': [list(c) for c in strip]}]
        with mock.patch('ground_sources.aerial_class', return_value='shade'):
            plan = dp.build_decor_plan(
                (0, 0), map_barriers={}, garden={}, rgb=rgb, footprint=set(),
                canopy=set(), designer_items=designer, free_hedges=True)
        self.assertEqual([i['kind'] for i in plan['items']], ['iron_bars'])

    def test_lidar_confirmed_hedge_leaves_no_unresolved_lidar_object(self):
        strip = [(5, z) for z in range(2, 9)]
        rgb = {q: self.SHADE for q in strip}
        with mock.patch('ground_sources.aerial_class', return_value='shade'):
            plan = dp.build_decor_plan(
                (0, 0), map_barriers={}, garden={}, rgb=rgb, footprint=set(),
                canopy=set(), lidar_hm=self.hm(strip), free_hedges=True)
        self.assertEqual([i['id'] for i in plan['items']], ['hedge-free-5-2'])
        self.assertEqual(dp.unresolved_items(plan), [])

    def test_free_hedges_are_off_unless_asked(self):
        strip = [(5, z) for z in range(2, 9)]
        rgb = {q: self.SHADE for q in strip}
        with mock.patch('ground_sources.aerial_class', return_value='shade'):
            plan = dp.build_decor_plan(
                (0, 0), map_barriers={}, garden={}, rgb=rgb, footprint=set(), canopy=set())
        self.assertEqual(plan['items'], [])

    def test_build_decor_plan_includes_free_hedges_but_not_over_map_hedges(self):
        strip = [(5, z) for z in range(2, 9)]
        rgb = {q: self.SHADE for q in strip}
        with mock.patch('ground_sources.aerial_class', return_value='shade'):
            plan = dp.build_decor_plan(
                (0, 0), map_barriers={'hedge': {(5, 2), (5, 3)}, 'wall': set(), 'fence': set()},
                garden={}, rgb=rgb, footprint=set(), canopy=set(), free_hedges=True)
        free = [i for i in plan['items'] if str(i['id']).startswith('hedge-free')]
        self.assertEqual(len(free), 1)
        self.assertEqual(sorted(tuple(c) for c in free[0]['cells']), strip[2:])
        self.assertIn((5, 8), dp.resolved_barriers(plan))


class TestLidarIsOnlyAHint(unittest.TestCase):
    """Lidar sizes and places what OSM/photo/designer name; a lone lump is ignored."""

    def hm(self, raised):
        import numpy as np
        hm = {'x0': 0, 'z0': 0, 'terrain': np.full((16, 16), 64),
              'h': np.full((16, 16), 64), 'kind': np.zeros((16, 16))}
        for (x, z), d in raised.items():
            hm['h'][x, z] = 64 + d
        return hm

    def plan(self, raised, **kw):
        kw.setdefault('map_barriers', {})
        return dp.build_decor_plan(
            (0, 0), garden={}, rgb={}, footprint=set(), canopy=set(),
            lidar_hm=self.hm(raised), **kw)

    def test_lone_lidar_lump_adds_nothing_to_the_plan(self):
        plan = self.plan({(4, 4): 1, (4, 5): 1, (10, 10): 2})
        self.assertEqual(plan['items'], [])
        self.assertEqual(dp.unresolved_items(plan), [])

    def test_map_furniture_on_a_lump_is_kept_with_a_lidar_hint(self):
        plan = self.plan({(4, 4): 1, (4, 5): 1}, map_furniture=[(4, 4, 'bench')])
        rows = dp.resolved_furniture(plan)
        self.assertEqual([(r['x'], r['z'], r['kind']) for r in rows], [(4, 4, 'bench')])
        item = next(i for i in plan['items'] if i['role'] == 'furniture')
        self.assertEqual(item['lidar_height'], 1)
        self.assertEqual(sorted(tuple(c) for c in item['lidar_cells']), [(4, 4), (4, 5)])

    def test_furniture_off_any_lump_has_no_hint(self):
        plan = self.plan({(10, 10): 1}, map_furniture=[(4, 4, 'bench')])
        item = next(i for i in plan['items'] if i['role'] == 'furniture')
        self.assertNotIn('lidar_height', item)
        self.assertEqual(len(dp.resolved_furniture(plan)), 1)

    def test_a_vehicle_label_still_vetoes_map_furniture_on_that_lump(self):
        plan = self.plan({(4, 4): 1, (4, 5): 1}, map_furniture=[(4, 5, 'bench')],
                         photo_observations=[{'kind': 'vehicle', 'cell': [4, 4]}])
        self.assertEqual(dp.resolved_furniture(plan), [])

    def test_barrier_height_follows_lidar_when_the_columns_are_raised(self):
        cols = {(5, z): 2 for z in range(2, 7)}
        plan = self.plan(cols, map_barriers={'wall': set(cols)})
        wall = next(i for i in plan['items'] if i['kind'] == 'brick_wall')
        self.assertEqual(wall['height'], 2)
        self.assertEqual(dp.resolved_barriers(plan)[(5, 3)][2], 2)

    def test_barrier_keeps_default_height_when_lidar_shows_nothing_raised(self):
        cells = {(5, z) for z in range(2, 7)}
        plan = self.plan({}, map_barriers={'wall': cells})
        wall = next(i for i in plan['items'] if i['kind'] == 'brick_wall')
        self.assertEqual(wall['height'], bv.DEFAULT_HEIGHT['brick_wall'])

    def test_explicit_garden_height_beats_lidar(self):
        cols = {(5, z): 1 for z in range(2, 7)}
        plan = dp.build_decor_plan(
            (0, 0), map_barriers={}, rgb={}, footprint=set(), canopy=set(),
            lidar_hm=self.hm(cols),
            garden=[{'id': 'garden-wall', 'role': 'barrier', 'kind': 'brick_wall',
                     'cells': [list(q) for q in cols], 'block': 'brick_wall', 'height': 3,
                     'provenance': {'source': 'register_entry', 'confidence': 'high',
                                    'evidence_ids': [], 'unresolved_reason': ''}}])
        wall = next(i for i in plan['items'] if i['kind'] == 'brick_wall')
        self.assertEqual(wall['height'], 3)

    def test_structure_and_off_grid_columns_do_not_size_a_barrier(self):
        from lidar_heightmap import STRUCTURE
        cols = {(5, z): 2 for z in range(2, 7)}
        hm = self.hm(cols)
        for q in cols:
            hm['kind'][q] = STRUCTURE
        self.assertIsNone(dp.lidar_barrier_height(hm, cols))
        self.assertIsNone(dp.lidar_barrier_height(
            self.hm(cols), list(cols) + [(40, z) for z in range(10)]))

    def test_labelled_compatible_object_carries_lidar_hint_and_is_not_doubled(self):
        plan = self.plan({(4, 4): 1, (4, 5): 1}, map_furniture=[(4, 5, 'bench')],
                         photo_observations=[{'kind': 'bench', 'cell': [4, 4]}])
        objs = [i for i in plan['items'] if i['role'] == 'furniture']
        self.assertEqual(len(objs), 1)
        self.assertEqual(objs[0]['lidar_height'], 1)
        self.assertEqual(len(objs[0]['lidar_cells']), 2)

    def test_tall_or_tree_columns_do_not_size_a_barrier(self):
        from lidar_heightmap import TREE
        cols = {(5, z): 2 for z in range(2, 7)}
        hm = self.hm(cols)
        for q in cols:
            hm['kind'][q] = TREE
        plan = dp.build_decor_plan(
            (0, 0), map_barriers={'wall': set(cols)}, garden={}, rgb={},
            footprint=set(), canopy=set(), lidar_hm=hm)
        wall = next(i for i in plan['items'] if i['kind'] == 'brick_wall')
        self.assertEqual(wall['height'], bv.DEFAULT_HEIGHT['brick_wall'])
        taller = {q: 9 for q in cols}
        plan = self.plan(taller, map_barriers={'wall': set(cols)})
        wall = next(i for i in plan['items'] if i['kind'] == 'brick_wall')
        self.assertEqual(wall['height'], bv.DEFAULT_HEIGHT['brick_wall'])


class TestBuildDecorPlan(unittest.TestCase):
    """Full plan merges map, garden, aerial borders, designer; lists unresolved."""

    def setUp(self):
        self._d = tempfile.TemporaryDirectory()
        self.root = Path(self._d.name)
        dr.add_evidence('aerial1', type='aerial', provider='p', title='Aerial', root=self.root)
        dr.add_evidence('sv1', type='streetview', provider='p', title='Street', root=self.root)

    def tearDown(self):
        self._d.cleanup()

    def test_merges_sources_with_provenance_and_lists_unresolved(self):
        cell = (0, 0)
        footprint = {(10, z) for z in range(10, 14)} | {(11, z) for z in range(10, 14)}
        border = [(9, z) for z in range(10, 14)]  # west face, 4 columns
        rgb = {q: (0.1, 0.4, 0.1) for q in border}

        map_furniture = [(20, 20, 'bench'), (30, 30, 'traffic_signals')]
        designer = [
            {'x': 21, 'z': 20, 'kind': 'bicycle_parking', 'source': 'designer',
             'note': 'bike-rack fences in aerial image'},
        ]
        observations = [
            {'kind': 'bench', 'note': 'plaza seating in photo',
             'unresolved_reason': 'photo shows seating but no MC coordinate'},
        ]
        garden = [{'id': 'garden-hedge', 'role': 'barrier', 'kind': 'hedge',
                   'cells': [[30, 30]], 'block': 'oak_leaves[persistent=true]', 'height': 2,
                   'provenance': {'source': 'inference', 'confidence': 'medium',
                                  'evidence_ids': [], 'unresolved_reason': ''}}]

        with mock.patch('ground_sources.aerial_class', return_value='shade'):
            plan = dp.build_decor_plan(
                cell,
                map_barriers={'hedge': {(40, 40)}, 'wall': set(), 'fence': set()},
                map_furniture=map_furniture,
                designer_items=designer,
                photo_observations=observations,
                garden=garden,
                footprint=footprint,
                canopy=set(),
                evidence_ids=['aerial1'],
                root=self.root,
                rgb=rgb,
            )

        kinds = {(i['kind'], i['role']) for i in plan['items']}
        self.assertIn(('hedge', 'barrier'), kinds)
        self.assertIn(('bench', 'furniture'), kinds)
        self.assertIn(('bicycle_parking', 'furniture'), kinds)
        self.assertIn(('traffic_signals', 'furniture'), kinds)
        signal = next(i for i in plan['items'] if i['kind'] == 'traffic_signals')
        self.assertEqual(signal['cell'], [30, 30])                  # the mapped node, before any move off the road
        self.assertEqual(signal['provenance']['source'], 'vector_map')

        bike = next(i for i in plan['items'] if i['kind'] == 'bicycle_parking')
        self.assertEqual(bike['provenance']['source'], 'aerial')
        self.assertEqual(bike['cell'], [21, 20])

        unresolved = dp.unresolved_items(plan)
        self.assertTrue(any(i.get('kind') == 'bench' and 'plaza' in (i.get('note') or '')
                            for i in unresolved))
        border_items = [
            i for i in plan['items']
            if i.get('allow_against_build') and i['kind'] == 'hedge'
            and sorted(tuple(c) for c in i.get('cells', [])) == border
        ]
        self.assertEqual(len(border_items), 1)

    def test_border_hedge_rechecks_relief_after_barrier_overlap(self):
        """Raised columns claimed by another barrier cannot support the surviving hedge."""
        import numpy as np

        border = [(9, z) for z in range(10, 18)]
        occupied, remaining = border[:4], border[4:]
        rgb = {q: (0.1, 0.4, 0.1) for q in border}
        for source in ('map', 'garden'):
            for raised_remaining in (False, True):
                with self.subTest(source=source, raised_remaining=raised_remaining):
                    hm = {'x0': 0, 'z0': 0, 'terrain': np.full((32, 32), 30),
                          'h': np.full((32, 32), 30), 'kind': np.zeros((32, 32), dtype=int)}
                    for x, z in occupied + (remaining if raised_remaining else []):
                        hm['h'][x, z] = 32
                    garden = []
                    if source == 'garden':
                        garden = [prov.attach_provenance(
                            {'id': 'garden-wall', 'kind': 'brick_wall', 'role': 'barrier',
                             'cells': [list(q) for q in occupied], 'block': 'bricks', 'height': 2},
                            source='photo_read', confidence='high', evidence_ids=['sv1'], root=self.root)]
                    plan = dp.build_decor_plan(
                        (0, 0), map_barriers={'wall': set(occupied)} if source == 'map' else {},
                        garden=garden, rgb=rgb, footprint={(10, z) for z in range(10, 18)},
                        canopy=set(), lidar_hm=hm, evidence_ids=['aerial1'], root=self.root)
                    item, = [i for i in plan['items'] if i['id'].startswith('hedge-border-')]
                    self.assertEqual(item['cells'], [list(q) for q in remaining])
                    self.assertEqual(prov.is_unresolved(item['provenance']), not raised_remaining)
                    self.assertEqual(item['provenance']['evidence_ids'], ['aerial1'])
                    barriers = dp.resolved_barriers(plan)
                    self.assertTrue(all(barriers[q][0] == 'brick_wall' for q in occupied))
                    if raised_remaining:
                        self.assertTrue(all(barriers[q][0] == 'hedge' for q in remaining))
                    else:
                        self.assertIn('lidar', item['provenance']['unresolved_reason'])
                        self.assertIn(item, dp.unresolved_items(plan))
                        self.assertTrue(all(q not in barriers for q in remaining))

    def test_resolved_barrier_and_furniture_feeds_layer_inputs(self):
        """resolved_barriers / resolved_furniture drop unresolved rows."""
        items = [
            prov.attach_provenance(
                {'id': 'h1', 'kind': 'hedge', 'role': 'barrier',
                 'cells': [[1, 2], [1, 3]], 'block': 'oak_leaves[persistent=true]',
                 'height': 2, 'allow_against_build': True},
                source='aerial', confidence='medium',
            ),
            prov.attach_provenance(
                {'id': 'b1', 'kind': 'bench', 'role': 'furniture', 'cell': [5, 6]},
                source='vector_map', confidence='high',
            ),
            prov.attach_provenance(
                {'id': 'u1', 'kind': 'bench', 'role': 'furniture', 'note': 'guess'},
                source='photo_read', confidence='low',
                unresolved_reason='no coordinate',
            ),
        ]
        plan = {'cell': [0, 0], 'items': items}
        barriers = dp.resolved_barriers(plan)
        self.assertEqual(barriers[(1, 2)], ('hedge', 'oak_leaves[persistent=true]', 2))
        furniture = dp.resolved_furniture(plan)
        self.assertEqual(len(furniture), 1)
        self.assertEqual(furniture[0]['kind'], 'bench')
        self.assertEqual(furniture[0]['x'], 5)
        self.assertEqual(dp.unresolved_items(plan)[0]['id'], 'u1')


class TestPicnicTablePlan(unittest.TestCase):
    """#306: picnic tables are furniture plan rows carrying a rotation, from map, designer and photo labels."""

    def plan(self, **kw):
        return dp.build_decor_plan((0, 0), map_barriers={}, garden=[], rgb={}, footprint=set(), canopy=set(), **kw)

    @staticmethod
    def tables(plan):
        return [i for i in plan['items'] if i.get('role') == 'furniture' and i['kind'].startswith('picnic_table')]

    def test_a_map_table_is_a_high_confidence_row_at_rotation_zero(self):
        item, = self.tables(self.plan(map_furniture=[(10, 20, 'picnic_table')]))
        self.assertEqual((item['cell'], item['rotation'], item['rotation_source']), ([10, 20], 0, 'default'))
        self.assertEqual((item['provenance']['source'], item['provenance']['confidence']), ('vector_map', 'high'))
        row, = dp.resolved_furniture(self.plan(map_furniture=[(10, 20, 'picnic_table')]))
        self.assertEqual((row['kind'], row['rotation']), ('picnic_table', 0))

    def test_a_designer_table_carries_its_rotation_and_both_kinds_plan(self):
        plan = self.plan(designer_items=[
            {'x': 10, 'z': 20, 'kind': 'picnic_table', 'rotation': 90, 'source': 'designer', 'evidence': 'aerial z20'},
            {'x': 30, 'z': 20, 'kind': 'picnic_table_round', 'source': 'designer', 'evidence': 'aerial z20'}])
        rect, rnd = self.tables(plan)
        self.assertEqual((rect['rotation'], rect['rotation_source']), (90, 'designer'))
        self.assertEqual(rnd['rotation'], 0)
        self.assertEqual({i['provenance']['source'] for i in (rect, rnd)}, {'aerial'})
        self.assertEqual({r['x']: r['rotation'] for r in dp.resolved_furniture(plan)}, {10: 90, 30: 0})

    def test_benches_default_to_rotation_zero_while_single_column_kinds_have_none(self):
        item, = [i for i in self.plan(map_furniture=[(4, 4, 'bench')])['items'] if i['role'] == 'furniture']
        self.assertEqual((item['rotation'], item['rotation_source']), (0, 'default'))
        self.assertEqual(dp.resolved_furniture(self.plan(map_furniture=[(4, 4, 'bench')]))[0]['rotation'], 0)
        item, = [i for i in self.plan(map_furniture=[(4, 4, 'bollard')])['items'] if i['role'] == 'furniture']
        self.assertNotIn('rotation', item)
        self.assertNotIn('rotation', dp.resolved_furniture(self.plan(map_furniture=[(4, 4, 'bollard')]))[0])

    def test_the_same_anchor_from_map_and_designer_is_one_row_and_the_map_wins(self):
        plan = self.plan(map_furniture=[(10, 20, 'picnic_table')], designer_items=[
            {'x': 10, 'z': 20, 'kind': 'picnic_table', 'rotation': 90, 'source': 'designer'}])
        item, = self.tables(plan)
        self.assertEqual((item['provenance']['source'], item['rotation']), ('vector_map', 0))

    def test_a_bad_designer_rotation_is_unresolved_with_the_reason(self):
        plan = self.plan(designer_items=[
            {'x': 10, 'z': 20, 'kind': 'picnic_table', 'rotation': 0, 'rotation_error': 'rotation 45 is not 0, 90, 180 or 270',
             'source': 'designer', 'evidence': 'aerial image'}])
        item, = self.tables(plan)
        self.assertEqual(item['provenance']['unresolved_reason'], 'rotation 45 is not 0, 90, 180 or 270')
        self.assertEqual(dp.resolved_furniture(plan), [])

    def test_a_labelled_lump_places_the_table_at_the_label_with_its_rotation(self):
        import numpy as np
        hm = {'x0': 0, 'z0': 0, 'terrain': np.full((16, 16), 64), 'h': np.full((16, 16), 64),
              'kind': np.zeros((16, 16))}
        hm['h'][4, 4] = hm['h'][4, 5] = 65
        plan = self.plan(lidar_hm=hm, photo_observations=[
            {'kind': 'picnic_table', 'cell': [4, 5], 'source': 'aerial', 'rotation': 90}])
        item, = self.tables(plan)
        self.assertEqual((item['cell'], item['rotation'], item['rotation_source']), ([4, 5], 90, 'observation'))
        self.assertFalse(prov.is_unresolved(item['provenance']))

    def test_an_unlumped_observation_keeps_its_rotation_and_a_bad_one_is_unresolved(self):
        plan = self.plan(photo_observations=[
            {'kind': 'picnic_table', 'cell': [4, 5], 'source': 'aerial', 'rotation': 90},
            {'kind': 'picnic_table', 'cell': [8, 5], 'source': 'aerial', 'rotation': 45}])
        good, bad = self.tables(plan)
        self.assertEqual((good['rotation'], prov.is_unresolved(good['provenance'])), (90, False))
        self.assertTrue(prov.is_unresolved(bad['provenance']))
        self.assertEqual([r['rotation'] for r in dp.resolved_furniture(plan)], [90])

class TestObservedStreetFurniture(unittest.TestCase):
    """#652: furniture needs an observation, never road or area defaults."""

    def plan(self, **kw):
        return dp.build_decor_plan(
            (0, 0), garden=[], rgb={}, footprint=set(), canopy=set(), **kw)

    def test_road_and_path_evidence_never_creates_furniture(self):
        way = {'highway': 'residential', 'points': [(0, 64), (127, 64)],
               'half': 3, 'lit': 'yes'}
        path = {'highway': 'footway', 'points': [(0, 30), (127, 30)],
                'half': 1, 'lit': 'yes'}
        vmap = mock.Mock(hedge=set(), wall=set(), fence=set(), furniture=[],
                         road_lines=[way], path_lines=[path])
        with mock.patch('ground_sources.OSMGround', return_value=vmap):
            plan = self.plan()
        self.assertEqual(dp.resolved_furniture(plan), [])
        self.assertEqual(plan['items'], [])
        self.assertNotIn('furniture_inference', plan)

    def test_mapped_and_imagery_observations_keep_every_furniture_kind(self):
        for kind in sf.FURNITURE_KINDS:
            with self.subTest(kind=kind):
                plan = self.plan(map_barriers={}, map_furniture=[(10, 10, kind)],
                                 designer_items=[{'x': 20, 'z': 20, 'kind': kind,
                                                  'source': 'designer', 'evidence': 'aerial image',
                                                  'evidence_ids': ['aerial-item']}],
                                 photo_observations=[{'kind': kind, 'cell': [30, 30],
                                                      'source': 'photo_read', 'evidence_ids': ['street-photo']},
                                                     {'kind': kind, 'cell': [40, 40], 'source': 'aerial'}])
                rows = dp.resolved_furniture(plan)
                self.assertEqual([(r['x'], r['z'], r['source']) for r in rows],
                                 [(10, 10, 'vector_map'), (20, 20, 'aerial'),
                                  (30, 30, 'photo_read'), (40, 40, 'aerial')])
                self.assertEqual(plan['items'][1]['provenance']['evidence_ids'], ['aerial-item'])

    def test_unobserved_proposal_does_not_hide_a_later_observed_designer_item(self):
        plan = self.plan(map_barriers={}, designer_items=[
            {'x': 20, 'z': 20, 'kind': 'bench', 'source': 'designer'},
            {'x': 20, 'z': 20, 'kind': 'bench', 'evidence': 'street-view photo'}])
        self.assertEqual([(r['x'], r['z'], r['source']) for r in dp.resolved_furniture(plan)],
                         [(20, 20, 'photo_read')])

    def test_unobserved_designer_and_inferred_observation_rows_are_unresolved(self):
        for kind in sf.FURNITURE_KINDS:
            with self.subTest(kind=kind):
                plan = self.plan(map_barriers={}, designer_items=[
                    {'x': 20, 'z': 20, 'kind': kind, 'source': 'designer'},
                    {'x': 30, 'z': 30, 'kind': kind, 'note': 'area convention'}],
                    photo_observations=[{'kind': kind, 'cell': [40, 40], 'source': 'inference'}])
                self.assertEqual(dp.resolved_furniture(plan), [])
                self.assertEqual(len(dp.unresolved_items(plan)), 3)
                self.assertTrue(all('observation' in i['provenance']['unresolved_reason']
                                    for i in plan['items']))


class TestCrossSourceFurniture(unittest.TestCase):
    """#656: nearby mapped and designer observations of one object are not placed twice."""

    def plan(self, **kw):
        return dp.build_decor_plan(
            (0, 0), map_barriers={}, garden=[], rgb={}, footprint=set(), canopy=set(), **kw)

    @staticmethod
    def designer(x, z, kind='bench', **kw):
        return {'x': x, 'z': z, 'kind': kind, 'source': 'aerial', **kw}

    @staticmethod
    def placed(plan):
        return [(r['x'], r['z'], r['kind'], r['source']) for r in dp.resolved_furniture(plan)]

    def test_aerial_bench_between_two_mapped_benches_is_suppressed_as_ambiguous(self):
        plan = self.plan(map_furniture=[(10, 11, 'bench'), (9, 10, 'bench')], designer_items=[
            self.designer(10, 10, evidence_ids=['air1'], note='dark bench')])
        self.assertEqual(self.placed(plan), [(10, 11, 'bench', 'vector_map'), (9, 10, 'bench', 'vector_map')])
        row, = plan['suppressed_observations']
        self.assertEqual((row['kind'], row['cell'], row['source'], row['evidence_ids'], row['note']),
                         ('bench', [10, 10], 'aerial', ['air1'], 'dark bench'))
        self.assertEqual(sorted(w['cell'] for w in row['winners']), [[9, 10], [10, 11]])
        self.assertEqual(row['distance'], 1.0)
        self.assertIn('group', row['reason'])
        conflict, = plan['observation_conflicts']
        self.assertEqual((conflict['type'], conflict['outcome']), ('ambiguous', 'suppressed'))

    def test_separate_aerial_benches_are_kept(self):
        plan = self.plan(map_furniture=[(10, 10, 'bench')], designer_items=[
            self.designer(11, 11), self.designer(9, 10), self.designer(12, 10), self.designer(30, 30)])
        self.assertEqual([r[:2] for r in self.placed(plan)], [(10, 10), (11, 11), (12, 10), (30, 30)])
        row, = plan['suppressed_observations']
        self.assertEqual((row['cell'], row['winners'][0]['cell']), ([9, 10], [10, 10]))
        conflict, = plan['observation_conflicts']
        self.assertEqual((conflict['type'], conflict['cell'], conflict['outcome']),
                         ('ambiguous', [11, 11], 'kept'))

    def test_a_single_candidate_observation_claims_before_an_ambiguous_one(self):
        plan = self.plan(map_furniture=[(10, 10, 'bench'), (12, 10, 'bench')], designer_items=[
            self.designer(11, 10), self.designer(9, 10)])
        self.assertEqual([r[:2] for r in self.placed(plan)], [(10, 10), (12, 10)])
        self.assertEqual(len(plan['suppressed_observations']), 2)

    def test_identical_anchor_suppression_is_recorded_and_takes_the_mapped_point(self):
        plan = self.plan(map_furniture=[(10, 10, 'bench')], designer_items=[
            self.designer(10, 10, evidence_ids=['air1']), self.designer(11, 10)])
        self.assertEqual([r[:2] for r in self.placed(plan)], [(10, 10), (11, 10)])
        row, = plan['suppressed_observations']
        self.assertEqual((row['distance'], row['evidence_ids'], row['winners'][0]['cell']),
                         (0.0, ['air1'], [10, 10]))

    def test_different_kind_evidence_is_kept_nearby_and_reported_at_the_same_anchor(self):
        plan = self.plan(map_furniture=[(10, 10, 'bench'), (20, 20, 'bench')], designer_items=[
            self.designer(11, 10, 'waste_basket'), self.designer(20, 20, 'bollard')])
        self.assertEqual([r[:3] for r in self.placed(plan)],
                         [(10, 10, 'bench'), (20, 20, 'bench'), (11, 10, 'waste_basket')])
        self.assertEqual({(c['type'], c['kind'], c['outcome']) for c in plan['observation_conflicts']},
                         {('different_kind', 'waste_basket', 'kept'),
                          ('different_kind', 'bollard', 'suppressed')})
        row, = plan['suppressed_observations']
        self.assertEqual((row['kind'], row['winners'][0]['kind']), ('bollard', 'bench'))

    def test_photo_observation_rows_are_associated_too(self):
        plan = self.plan(map_furniture=[(10, 10, 'bench')], photo_observations=[
            {'kind': 'bench', 'cell': [11, 10], 'source': 'aerial', 'evidence_ids': ['air1']}])
        self.assertEqual(self.placed(plan), [(10, 10, 'bench', 'vector_map')])
        self.assertEqual(plan['suppressed_observations'][0]['source'], 'aerial')

    def test_two_mapped_points_and_unobserved_rows_are_left_alone(self):
        plan = self.plan(map_furniture=[(10, 10, 'bench'), (11, 10, 'bench')],
                         designer_items=[{'x': 10, 'z': 11, 'kind': 'bench'}])
        self.assertEqual(len(self.placed(plan)), 2)
        self.assertEqual(len(dp.unresolved_items(plan)), 1)
        self.assertEqual(plan['suppressed_observations'], [])
        self.assertEqual(plan['observation_conflicts'], [])


class TestSuppressedNeighbours(unittest.TestCase):
    """#659: unobserved rows, vetoed or unplaced winners, lidar filtering and the console count."""

    plan = TestCrossSourceFurniture.plan
    designer = staticmethod(TestCrossSourceFurniture.designer)
    placed = staticmethod(TestCrossSourceFurniture.placed)

    def place(self, plan, *, keep_clear=frozenset(), rejected=(), surface=None):
        from decor_layer import place_furniture
        world = mock.Mock()
        world.block.return_value = 'minecraft:air'
        with mock.patch('decor_layer.column_ground_kind', return_value='paving'), \
                mock.patch('surface_probe.surface_y',
                           side_effect=surface or (lambda *a, **kw: (64, 'stone'))):
            _, report, _ = place_furniture(
                (0, 0), dp.resolved_furniture(plan), world, way=set(), near1=set(), owned=set(),
                masked=set(), keep_clear=keep_clear, rejected_items=rejected,
                fallbacks=dp.fallback_furniture(plan))
        return [(r['x'], r['z']) for r in report]

    def test_unobserved_row_at_the_anchor_does_not_take_the_mapped_point(self):
        plan = self.plan(map_furniture=[(10, 10, 'bench')], designer_items=[
            {'x': 10, 'z': 10, 'kind': 'bench'}, self.designer(11, 10)])
        self.assertEqual([r[:2] for r in self.placed(plan)], [(10, 10)])

    def test_vetoed_mapped_point_keeps_its_neighbour_suppressed(self):
        plan = self.plan(map_furniture=[(10, 10, 'bench')], designer_items=[self.designer(11, 10)],
                         rejected_items=[(10, 10)])
        self.assertEqual(self.placed(plan), [])
        self.assertEqual(len(plan['suppressed_observations']), 1)
        self.assertEqual(dp.fallback_furniture(plan), [])
        self.assertEqual(self.place(plan, rejected=[(10, 10)]), [])

    def test_restored_neighbour_never_lands_on_a_vetoed_column(self):
        plan = self.plan(map_furniture=[(10, 10, 'picnic_table')],
                         designer_items=[self.designer(11, 10, 'picnic_table')])
        # x=10 stands a block high, so the neighbour must shift east, onto x=13.
        surface = lambda w, x, z, *a, **kw: (65 if x == 10 else 64, 'stone')
        kw = {'keep_clear': {(9, 10)}, 'surface': surface}
        self.assertEqual(self.place(plan, **kw), [(11, 10)])
        self.assertEqual(self.place(plan, **kw, rejected=[(13, 10)]), [])

    def test_neighbour_is_placed_only_when_the_mapped_point_is_not(self):
        plan = self.plan(map_furniture=[(10, 10, 'bench')], designer_items=[self.designer(11, 10)])
        self.assertEqual(self.place(plan), [(10, 10)])
        self.assertEqual(self.place(plan, keep_clear={(10, 10)}), [(11, 10)])
        self.assertEqual(self.place(plan, keep_clear={(10, 10)}, rejected=[(11, 10)]), [])

    def test_lidar_object_drops_records_at_its_columns_and_counts_are_printed(self):
        import numpy as np
        hm = {'x0': 0, 'z0': 0, 'terrain': np.full((16, 16), 64),
              'h': np.full((16, 16), 64), 'kind': np.zeros((16, 16))}
        hm['h'][4, 4] = 65
        kw = {'map_furniture': [(4, 4, 'bench'), (10, 10, 'bench')], 'designer_items': [
            self.designer(4, 4, 'bollard'), self.designer(10, 10, 'bollard')]}
        both = self.plan(**kw)
        plan = self.plan(**kw, lidar_hm=hm,
                         photo_observations=[{'kind': 'vehicle', 'cell': [4, 4]}])
        for key in ('suppressed_observations', 'observation_conflicts'):
            self.assertEqual(len(both[key]), 2)
            self.assertEqual([r['cell'] for r in plan[key]], [[10, 10]])
        with redirect_stdout(io.StringIO()) as output:
            dp.print_furniture_association(plan)
            dp.print_furniture_association({})
        self.assertEqual(output.getvalue(), '  furniture observations: 1 suppressed, 1 conflicts\n')


class TestLandClassColumns(unittest.TestCase):
    """Area polygons and buildings become a column to class map; unknown claims nothing."""

    class Idx:
        def __init__(self, areas, buildings):
            self.areas, self.buildings = areas, buildings

        def cells(self):
            return {(x, z): 0 for x in range(20, 24) for z in range(20, 24)} if self.buildings else {}

        def layer_covered(self, layer, x, z):
            return True

    def test_park_polygon_and_a_house_over_it(self):
        ring = lambda x0, z0, x1, z1: [[(x0, z0), (x1, z0), (x1, z1), (x0, z1), (x0, z0)]]
        idx = self.Idx(areas=[(ring(0, 0, 40, 40), {'leisure': 'park', 'osm_way_id': 1}),
                              (ring(60, 60, 70, 70), {'landuse': 'military', 'osm_way_id': 2})],
                       buildings=[(ring(20, 20, 24, 24), {'building': 'retail', 'osm_way_id': 3})])
        cols = dp.land_class_columns(idx, (0, 0, 80, 80))
        self.assertEqual(cols[(5, 5)], 'park')
        self.assertEqual(cols[(21, 21)], 'commercial')            # the building's own class
        self.assertNotIn((65, 65), cols)                          # unlisted value claims nothing
        self.assertNotIn((50, 50), cols)

    def test_park_is_an_umbrella_over_nested_meadow_and_wood(self):
        """#322: meadow and wood inside a park polygon retain the park class."""
        ring = lambda x0, z0, x1, z1: [[(x0, z0), (x1, z0), (x1, z1), (x0, z1), (x0, z0)]]
        idx = self.Idx(areas=[(ring(0, 0, 80, 80), {'leisure': 'park', 'osm_way_id': 1}),
                              (ring(10, 10, 30, 30), {'landuse': 'meadow', 'osm_way_id': 2}),
                              (ring(40, 40, 60, 60), {'natural': 'wood', 'osm_way_id': 3}),
                              (ring(60, 10, 70, 20), {'leisure': 'nature_reserve', 'osm_way_id': 4}),
                              (ring(200, 0, 220, 20), {'landuse': 'meadow', 'osm_way_id': 5})],
                       buildings=[])
        cols = dp.land_class_columns(idx, (0, 0, 230, 80))
        self.assertEqual(cols[(20, 20)], 'park')                  # meadow nested in the park
        self.assertEqual(cols[(50, 50)], 'park')                  # wood is cover: the park use polygon holds it
        self.assertEqual(cols[(65, 15)], 'park')                  # nested reserve
        self.assertEqual(cols[(210, 10)], 'rural')                # meadow outside any park stays rural

    def test_grass_cover_and_other_classes_are_not_an_umbrella(self):
        ring = lambda x0, z0, x1, z1: [[(x0, z0), (x1, z0), (x1, z1), (x0, z1), (x0, z0)]]
        idx = self.Idx(areas=[(ring(0, 0, 80, 80), {'landuse': 'grass', 'osm_way_id': 1}),
                              (ring(10, 10, 30, 30), {'landuse': 'meadow', 'osm_way_id': 2}),
                              (ring(100, 0, 180, 80), {'landuse': 'residential', 'osm_way_id': 3}),
                              (ring(110, 10, 130, 30), {'landuse': 'orchard', 'osm_way_id': 4})],
                       buildings=[])
        cols = dp.land_class_columns(idx, (0, 0, 200, 80))
        self.assertEqual(cols[(20, 20)], 'rural')                 # grass cover is no umbrella
        self.assertEqual(cols[(120, 20)], 'rural')                # nor is a residential polygon


class TestUnresolvedBarrierReporting(unittest.TestCase):
    def barrier(self, item_id='boundary', reason='', **extra):
        return prov.attach_provenance(
            {'id': item_id, 'role': 'barrier', 'kind': 'hedge',
             'cells': [[10, 20], [11, 20]], 'height': 1, **extra},
            source='inference', confidence='medium', evidence_ids=['synthetic-boundary'],
            unresolved_reason=reason)

    def test_unresolved_barrier_is_skipped_and_reported_without_changing_plan(self):
        item = self.barrier(reason='boundary height needs confirmation')
        original = copy.deepcopy(item)
        unplaced = []
        self.assertEqual(dp.resolved_barriers({'items': [item]}, unplaced), {})
        self.assertEqual(len(unplaced), 1)
        self.assertEqual(unplaced[0]['id'], item['id'])
        self.assertEqual(unplaced[0]['cells'], item['cells'])
        self.assertEqual(unplaced[0]['provenance'], {
            **item['provenance'], 'unresolved_reason':
            'barrier skipped: provenance carries an unresolved reason: boundary height needs confirmation'})
        self.assertEqual(item, original)
        self.assertEqual(dp.resolved_barriers({'items': [item]}), {})

    def test_plain_leaf_block_is_placed_persistent(self):
        from decor_layer import place_barriers_from_plan

        world = mock.Mock()
        world.block.return_value = 'minecraft:air'
        for named in ('oak_leaves', 'oak_leaves[persistent=false]', 'oak_leaves[persistent=true]'):
            with self.subTest(named=named), \
                    mock.patch('surface_probe.surface_y', return_value=(64, 'grass_block')), \
                    mock.patch('decor_layer.on_carriageway', return_value=False):
                item = {**self.barrier(), 'block': named}
                item.pop('provenance')
                found, _, _ = place_barriers_from_plan(
                    (0, 0), [item], world, way=set(), near1=set(), owned=set(), masked={})
                self.assertEqual(set(found.values()), {'oak_leaves[persistent=true]'})

    def test_placed_block_leaves_other_blocks_alone(self):
        self.assertEqual(bv.placed_block('minecraft:birch_leaves[waterlogged=false]'),
                         'minecraft:birch_leaves[persistent=true,waterlogged=false]')
        self.assertEqual(bv.placed_block('brick_wall'), 'brick_wall')
        self.assertEqual(bv.placed_block('spruce_stairs[facing=south]'), 'spruce_stairs[facing=south]')

    def test_resolved_barrier_is_placed_and_not_reported(self):
        from decor_layer import place_barriers_from_plan

        item = self.barrier()
        unplaced = []
        self.assertEqual(dp.resolved_barriers({'items': [item]}, unplaced), {
            (10, 20): ('hedge', bv.HEDGE_BLOCK, 1),
            (11, 20): ('hedge', bv.HEDGE_BLOCK, 1)})
        self.assertEqual(unplaced, [])
        world = mock.Mock()
        world.block.return_value = 'minecraft:air'
        with mock.patch('surface_probe.surface_y', return_value=(64, 'grass_block')), \
                mock.patch('decor_layer.on_carriageway', return_value=False):
            found, report, unplaced = place_barriers_from_plan(
                (0, 0), [item], world, way=set(), near1=set(), owned=set(), masked={})
        self.assertEqual(found, {(10, 65, 20): bv.HEDGE_BLOCK, (11, 65, 20): bv.HEDGE_BLOCK})
        self.assertEqual(len(report), 2)
        self.assertEqual(unplaced, [])
        with redirect_stdout(io.StringIO()) as output:
            dp.print_unresolved_barriers([item])
        self.assertEqual(output.getvalue(), '')

    def test_later_resolved_barrier_wins_a_shared_column(self):
        first = {'id': 'first', 'role': 'barrier', 'kind': 'hedge', 'block': 'oak_leaves',
                 'height': 2, 'cells': [[1, 1], [2, 1]]}
        second = {'id': 'second', 'role': 'barrier', 'kind': 'brick_wall', 'block': 'brick_wall',
                  'height': 1, 'cells': [[2, 1]]}
        sources = {}
        got = dp.resolved_barriers({'items': [first, second]}, sources=sources)
        self.assertEqual(got[(1, 1)], ('hedge', 'oak_leaves[persistent=true]', 2))
        self.assertEqual(got[(2, 1)], ('brick_wall', 'brick_wall', 1))
        self.assertEqual(sources[(1, 1)]['id'], 'first')
        self.assertEqual(sources[(2, 1)]['id'], 'second')

    def test_none_opening_and_unresolved_furniture_are_not_reported_as_barriers(self):
        opening = self.barrier('opening', reason='deliberate open frontage', kind='none')
        furniture = self.barrier('bench', reason='coordinate missing', role='furniture', kind='bench')
        items = [opening, furniture]
        unplaced = []
        self.assertEqual(dp.resolved_barriers({'items': items}, unplaced), {})
        self.assertEqual(unplaced, [])
        with redirect_stdout(io.StringIO()) as output:
            dp.print_unresolved_barriers(items)
        self.assertEqual(output.getvalue(), '')

    def test_summary_counts_runs_instead_of_columns_and_bounds_ids(self):
        skipped = [self.barrier(f'boundary-{n}', reason='height unconfirmed') for n in range(8)]
        items = [self.barrier('resolved'), *skipped,
                 self.barrier('opening', reason='deliberate opening', kind='none'),
                 self.barrier('bench', reason='coordinate missing', role='furniture', kind='bench')]
        unplaced = []
        dp.resolved_barriers({'items': items}, unplaced)
        self.assertEqual([i['id'] for i in unplaced], [i['id'] for i in skipped])
        with redirect_stdout(io.StringIO()) as output:
            dp.print_unresolved_barriers(items)
        self.assertEqual(output.getvalue(),
                         '  8 barrier runs skipped as unresolved: '
                         'boundary-0, boundary-1, boundary-2, boundary-3, boundary-4, ...\n')

    def test_decor_report_prints_warning_and_saves_original_reason(self):
        import decor_layer as dl
        from layer_reports import write_report

        item = self.barrier(reason='boundary height needs confirmation')
        stats = {'blocks': 0, 'unresolved_items': [item], 'unplaced_items': []}
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(dl, 'plan_cell', return_value=({}, stats)), \
                mock.patch('site_kit.fresh_planning_world'), \
                mock.patch('layer_reports.write_report',
                           side_effect=lambda n, r, **kw: write_report(n, r, Path(tmp), **kw)), \
                redirect_stdout(io.StringIO()) as output:
            self.assertEqual(dl.run((0, 0)), 0)
            saved = json.loads((Path(tmp) / 'cell_0_0_decor-dry-report.json').read_text())
        self.assertEqual(saved['stats']['unresolved_items'], [item])
        self.assertEqual(output.getvalue().count('1 barrier runs skipped as unresolved: boundary'), 1)


class TestLidarFurniture(unittest.TestCase):
    """Photo/aerial labels identify lidar objects; lidar alone never identifies cars."""

    def plan(self, observations, *, footprint=None, canopy=None, map_furniture=()):
        import numpy as np
        hm = {'x0': 0, 'z0': 0, 'terrain': np.full((16, 16), 64),
              'h': np.full((16, 16), 64), 'kind': np.zeros((16, 16))}
        for x, z in ((4, 4), (4, 5), (10, 10)):
            hm['h'][x, z] = 65
        return dp.build_decor_plan(
            (0, 0), map_barriers={}, map_furniture=map_furniture,
            garden={}, rgb={}, footprint=footprint or set(),
            canopy=canopy or set(), lidar_hm=hm, photo_observations=observations,
        )

    def test_photo_furniture_places_one_recipe_per_object_and_vehicle_does_not(self):
        from decor_layer import place_furniture
        plan = self.plan([
            {'kind': 'waste_basket', 'cell': [4, 4], 'evidence_ids': ['photo1']},
            {'kind': 'vehicle', 'cell': [10, 10], 'evidence_ids': ['photo1']},
        ])
        rows = dp.resolved_furniture(plan)
        self.assertEqual([(r['x'], r['z'], r['kind']) for r in rows],
                         [(4, 4, 'waste_basket')])
        world = mock.Mock()
        world.block.return_value = 'minecraft:air'
        with mock.patch('decor_layer.column_ground_kind', return_value='paving'), \
                mock.patch('surface_probe.surface_y', return_value=(64, 'stone')):
            placed, _, _ = place_furniture(
                (0, 0), rows, world, way=set(), near1=set(), owned=set(), masked=set())
        self.assertEqual(placed, {(4, 65, 4): 'cauldron', (4, 66, 4): 'iron_trapdoor'})

    def test_unlabelled_or_conflicting_object_never_places(self):
        for observations in ([], [
            {'kind': 'bench', 'cell': [4, 4]},
            {'kind': 'vehicle', 'cell': [4, 5]},
        ]):
            plan = self.plan(observations)
            self.assertEqual(dp.resolved_furniture(plan), [])
            self.assertEqual(len(dp.unresolved_items(plan)), 1 if observations else 0)

    def test_vehicle_label_overrides_generic_map_furniture(self):
        plan = self.plan([{'kind': 'vehicle', 'cell': [4, 4]}],
                         map_furniture=[(4, 5, 'bench')])
        self.assertEqual(dp.resolved_furniture(plan), [])

    def test_footprints_and_tree_canopy_excluded(self):
        # Labels on excluded columns do not turn them into lidar objects.
        plan = self.plan([{'kind': 'bench', 'cell': [4, 4]}, {'kind': 'bench', 'cell': [10, 10]}],
                         footprint={(4, 4), (4, 5)}, canopy={(10, 10)})
        self.assertEqual([i for i in plan['items'] if str(i['id']).startswith('lidar-object')], [])

    def test_aerial_label_resolves_and_other_sources_do_not(self):
        for source, count in [('aerial', 1), ('vector_map', 0)]:
            plan = self.plan([{'kind': 'bollard', 'cell': [4, 4], 'source': source}])
            self.assertEqual(len(dp.resolved_furniture(plan)), count)


class TestPlaceRespectsBuildingBorder(unittest.TestCase):
    """Building-border hedges may sit in the near1 ring; other barriers may not."""

    def test_allow_against_build_skips_near1(self):
        from decor_layer import place_barriers_from_plan

        surface_y = 64
        live = {}
        for x, z in ((10, 20), (11, 20)):
            live[(x, surface_y, z)] = 'minecraft:grass_block'
            live[(x, surface_y + 1, z)] = 'minecraft:air'
            live[(x, surface_y + 2, z)] = 'minecraft:air'

        world = mock.Mock()
        world.block = lambda x, y, z: live.get((x, y, z), 'minecraft:air')

        items = [
            {'kind': 'hedge', 'role': 'barrier', 'cells': [[10, 20]],
             'block': 'oak_leaves[persistent=true]', 'height': 2,
             'allow_against_build': True,
             'provenance': {'source': 'aerial', 'confidence': 'medium',
                            'evidence_ids': [], 'unresolved_reason': ''}},
            {'kind': 'hedge', 'role': 'barrier', 'cells': [[11, 20]],
             'block': 'oak_leaves[persistent=true]', 'height': 2,
             'allow_against_build': False,
             'provenance': {'source': 'vector_map', 'confidence': 'high',
                            'evidence_ids': [], 'unresolved_reason': ''}},
        ]
        near1 = {(10, 20), (11, 20)}  # both against a build
        with mock.patch('surface_probe.surface_y',
                        side_effect=lambda w, x, z: (surface_y, 'grass_block')), \
                mock.patch('decor_layer.on_carriageway', return_value=False):
            found, report, unplaced = place_barriers_from_plan(
                (0, 0), items, world,
                way=set(), near1=near1, owned=set(), masked=set(),
            )
        self.assertIn((10, surface_y + 1, 20), found)
        self.assertNotIn((11, surface_y + 1, 20), found)
        self.assertEqual(len(unplaced), 1)
        self.assertIn('against build', unplaced[0]['provenance']['unresolved_reason'])


if __name__ == '__main__':
    unittest.main()


class TestReserveOpenings(unittest.TestCase):
    """Entrance gaps stay clear of inferred barriers; mapped boundaries are kept and reported (#240)."""

    def _item(self, iid, source, cells):
        return {'id': iid, 'role': 'barrier', 'kind': 'fence', 'cells': [list(c) for c in cells],
                'provenance': {'source': source, 'confidence': 'medium', 'evidence_ids': [],
                               'unresolved_reason': ''}}

    def test_mapped_boundary_across_widened_opening_is_listed(self):
        out = dp.reserve_openings([self._item('m', 'vector_map', [(2, 3), (3, 3), (4, 3), (5, 3)])],
                                  {(3, 3), (4, 3), (5, 3)})
        self.assertEqual(out['conflicts'][0]['cells'], [[3, 3], [4, 3], [5, 3]])
        self.assertEqual(len(out['items'][0]['cells']), 4)

    def test_inferred_barrier_loses_opening_columns(self):
        out = dp.reserve_openings([self._item('g', 'register_entry', [(0, 3), (1, 3), (2, 3)])], {(1, 3)})
        self.assertEqual(out['items'][0]['cells'], [[0, 3], [2, 3]])
        self.assertEqual(out['conflicts'][0]['cells'], [[1, 3]])

    def test_emptied_item_is_dropped(self):
        out = dp.reserve_openings([self._item('g', 'aerial', [(1, 3)])], {(1, 3)})
        self.assertEqual(out['items'], [])

    def test_mapped_boundary_kept_and_explained(self):
        item = self._item('m', 'vector_map', [(0, 3), (1, 3)])
        out = dp.reserve_openings([item], {(1, 3)})
        self.assertEqual(out['items'], [item])
        self.assertIn('explicit observation', out['conflicts'][0]['reason'])

    def test_non_barrier_untouched(self):
        item = {'id': 'f', 'role': 'furniture', 'cells': [[1, 3]]}
        self.assertEqual(dp.reserve_openings([item], {(1, 3)})['items'], [item])


class GardenProvenanceTransportTest(unittest.TestCase):
    def test_identical_hedges_retain_separate_property_evidence_in_decor(self):
        garden = []
        for number, source, x in (('1', 'inference', 20), ('3', 'register_entry', 21)):
            garden.append({'id': 'property-' + number, 'role': 'barrier', 'kind': 'hedge',
                           'cells': [[x, 20]], 'block': 'oak_leaves[persistent=true]', 'height': 2,
                           'scope': {'street': 'Test Road', 'property': number},
                           'reason': 'street convention' if source == 'inference' else 'property observation',
                           'provenance': {'source': source, 'confidence': 'medium',
                                          'evidence_ids': ['evidence-' + number], 'unresolved_reason': ''}})
        plan = dp.build_decor_plan((0, 0), map_barriers={}, garden=garden,
                                   rgb={}, footprint=set(), canopy=set())
        rows = [i for i in plan['items'] if i['id'].startswith('property-')]
        self.assertEqual(rows, garden)
        self.assertEqual([i['provenance']['source'] for i in rows], ['inference', 'register_entry'])


class TestConventionFenceReachesPlacement(unittest.TestCase):
    """#271: a convention fence is resolved, and an unknown barrier kind is reported."""

    @staticmethod
    def _garden(kind, block, height):
        return [{'id': 'garden-0-front', 'role': 'barrier', 'kind': kind, 'block': block,
                 'height': height, 'cells': [[5, 8], [6, 8]],
                 'provenance': {'source': 'inference', 'confidence': 'medium',
                                'evidence_ids': ['e'], 'unresolved_reason': ''}}]

    def _plan(self, garden):
        return dp.build_decor_plan((0, 0), map_barriers={}, garden=garden,
                                   rgb={}, footprint=set(), canopy=set())

    def test_plank_fence_resolves_with_block_and_height(self):
        plan = self._plan(self._garden('plank_fence', 'oak_planks', 1))
        self.assertEqual(dp.resolved_barriers(plan)[(5, 8)], ('plank_fence', 'oak_planks', 1))

    def test_plank_fence_defaults_to_oak_one_high(self):
        plan = {'items': [{'role': 'barrier', 'kind': 'plank_fence', 'cells': [[1, 1]]}]}
        self.assertEqual(dp.resolved_barriers(plan)[(1, 1)], ('plank_fence', 'oak_planks', 1))

    def test_unknown_kind_is_reported_unplaced_with_reason(self):
        plan = self._plan(self._garden('picket', 'oak_planks', 1))
        row = next(i for i in plan['items'] if i['id'] == 'garden-0-front')
        self.assertIn('unknown barrier kind', row['provenance']['unresolved_reason'])
        self.assertEqual(dp.resolved_barriers(plan), {})
        self.assertIn(row, dp.unresolved_items(plan))

    def test_resolved_barriers_reports_unknown_kind(self):
        plan = {'items': [{'role': 'barrier', 'kind': 'picket', 'cells': [[1, 1]],
                           'provenance': {'source': 'inference', 'confidence': 'medium',
                                          'evidence_ids': ['e'], 'unresolved_reason': ''}}]}
        lost: list = []
        self.assertEqual(dp.resolved_barriers(plan, lost), {})
        self.assertIn('unknown barrier kind', lost[0]['provenance']['unresolved_reason'])

    def test_barrier_kind_and_tone_table(self):
        self.assertEqual(bv.barrier_kind('fence', 'minecraft:spruce_planks'), 'plank_fence')
        self.assertEqual(bv.barrier_kind('fence', None), 'spruce_fence')
        self.assertEqual(bv.barrier_kind('picket'), 'picket')
        self.assertEqual(bv.PLANK_TONES['oak'], ('oak_planks',))
        self.assertIn('mangrove_planks', bv.PLANK_TONES['reddy'])


class TestShelfBlock(unittest.TestCase):
    """#272: plank-style panels are wooden shelves facing out; no outward evidence keeps the solid plank."""

    def test_shelf_state_syntax_and_wood_follow_the_tone(self):
        self.assertEqual(dp.shelf_block('oak_planks', 'north'), 'oak_shelf[facing=north]')
        self.assertEqual(dp.shelf_block('minecraft:pale_oak_planks', 'east'), 'pale_oak_shelf[facing=east]')
        self.assertEqual(dp.shelf_block('dark_oak_planks', 'south'), 'dark_oak_shelf[facing=south]')
        self.assertEqual(dp.shelf_block('birch_planks', 'west'), 'birch_shelf[facing=west]')

    def test_every_tone_plank_has_a_shelf_variant(self):
        shelves = {'oak', 'spruce', 'dark_oak', 'jungle', 'acacia', 'mangrove', 'birch', 'pale_oak'}
        for blocks in bv.PLANK_TONES.values():
            for b in blocks:
                self.assertIn(b.removesuffix('_planks'), shelves)
                self.assertIn('_shelf[facing=north]', dp.shelf_block(b, 'north'))

    def test_no_outward_facing_keeps_the_solid_plank(self):
        self.assertEqual(dp.shelf_block('oak_planks', None), 'oak_planks')
        self.assertEqual(dp.shelf_block('oak_planks', 'up'), 'oak_planks')

    def test_pale_oak_is_a_plank_tone(self):
        self.assertEqual(bv.barrier_kind('fence', 'pale_oak_planks'), 'plank_fence')

    def test_facing_survives_planning(self):
        garden = [{'id': 'garden-0-front', 'role': 'barrier', 'kind': 'plank_fence', 'block': 'oak_planks',
                   'height': 1, 'cells': [[5, 8], [6, 8]], 'facing': {'5,8': 'north', '6,8': 'north'},
                   'facing_basis': {'5,8': 'street', '6,8': 'street'},
                   'provenance': {'source': 'inference', 'confidence': 'medium',
                                  'evidence_ids': ['e'], 'unresolved_reason': ''}}]
        plan = dp.build_decor_plan((0, 0), map_barriers={}, garden=garden, rgb={}, footprint=set(), canopy=set())
        item = [i for i in plan['items'] if i['id'] == 'garden-0-front'][0]
        self.assertEqual(item['facing']['5,8'], 'north')


class TestPanelVersusPicketKinds(unittest.TestCase):
    """#272: only close-boarded panels (plank block) become shelves; other fences keep the fence block."""

    @staticmethod
    def _plan(kind, block):
        item = {'id': 'g', 'role': 'barrier', 'kind': kind, 'block': block, 'height': 1,
                'cells': [[5, 8]], 'facing': {'5,8': 'north'},
                'provenance': {'source': 'inference', 'confidence': 'medium',
                               'evidence_ids': ['e'], 'unresolved_reason': ''}}
        return dp.build_decor_plan((0, 0), map_barriers={}, garden=[item], rgb={}, footprint=set(), canopy=set())

    def test_convention_author_choice(self):
        self.assertEqual(bv.barrier_kind('fence', 'oak_planks'), 'plank_fence')       # panel
        self.assertEqual(bv.barrier_kind('fence', 'pale_oak_planks'), 'plank_fence')
        self.assertEqual(bv.barrier_kind('fence', None), 'spruce_fence')              # picket / slatted
        self.assertEqual(bv.barrier_kind('fence', 'oak_fence'), 'spruce_fence')
        self.assertEqual(bv.barrier_kind('fence', 'spruce_fence'), 'spruce_fence')

    def test_panel_and_picket_resolve_independently(self):
        panel = dp.resolved_barriers(self._plan('plank_fence', 'oak_planks'))[(5, 8)]
        picket = dp.resolved_barriers(self._plan('spruce_fence', 'oak_fence'))[(5, 8)]
        self.assertEqual(panel[:2], ('plank_fence', 'oak_planks'))
        self.assertEqual(picket[:2], ('spruce_fence', 'oak_fence'))
        self.assertEqual(dp.shelf_block(picket[1], 'north'), 'oak_fence')              # never a shelf


class TestTracedFencePanels(unittest.TestCase):
    """Designer-traced plank fences stand as joined shelf panels, not solid planks (#737)."""

    # Two columns touching at a corner: the run faces east, the inner closer is (10, 11), the other (11, 10).
    STEP = [(10, 10), (11, 11)]

    @staticmethod
    def _plan(cells, *, row=None, **kw):
        args = {'map_barriers': {}, 'garden': [], 'rgb': {}, 'canopy': set(), 'footprint': set(), **kw}
        return dp.build_decor_plan(
            (0, 0), designer_items=[{'kind': 'plank_fence', 'source': 'designer',
                                     'cells': [list(c) for c in cells], **(row or {})}], **args)

    def _fence(self, cells, **kw):
        [item] = [i for i in self._plan(cells, **kw)['items'] if i['id'].startswith('designer-plank_fence-')]
        return item

    def _added(self, **kw):
        return {tuple(c) for c in self._fence(self.STEP, **kw)['cells']} - set(self.STEP)

    def test_traced_runs_of_every_shape_have_joined_boards(self):
        import garden_sources as gs

        loop = {(x, z) for x in range(2, 9) for z in (2, 6)} | {(x, z) for x in (2, 8) for z in range(2, 7)}
        shapes = {
            'straight': [(x, 5) for x in range(2, 9)],
            'north-south': [(5, z) for z in range(2, 9)],
            'diagonal': [(x, x) for x in range(2, 9)],
            'shallow diagonal': [(x, x // 2) for x in range(2, 14)],
            'L': [(x, 2) for x in range(2, 11)] + [(2, z) for z in range(3, 7)],
            'closed loop': sorted(loop),
        }
        for name, cells in shapes.items():
            with self.subTest(name):
                item = self._fence(cells)
                columns = {f'{x},{z}' for x, z in item['cells']}
                closers = {f'{x},{z}' for x, z in item['closers']}
                self.assertLessEqual(set(cells), {tuple(c) for c in item['cells']})   # nothing moved
                self.assertEqual(set(item['facing']), columns)
                self.assertTrue(gs.boards_joined(item))
                for key, basis in item['facing_basis'].items():
                    if key in closers:
                        self.assertIn('closing piece', basis)
                    else:
                        self.assertEqual(basis, dp.TRACED_RUN_BASIS)

    def test_bent_runs_at_an_angle_to_the_grid_have_joined_boards(self):
        import garden_sources as gs

        turned_l = [(0, 0), (1, -1), (2, -2), (3, -1), (4, 0), (5, 1), (6, 2)]
        two_leg = [(0, 0), (1, 0), (2, 1), (3, 1), (4, 2), (5, 2), (6, 2), (7, 3), (8, 3),
                   (8, 4), (7, 5), (7, 6), (6, 7), (6, 8), (6, 9), (5, 10), (5, 11)]   # (0,0)-(8,3)-(5,11)
        row = [(x, 30) for x in range(2, 9)]
        for name, cells in (('turned L', turned_l), ('two legs', two_leg),
                            ('two pieces', turned_l + row)):
            with self.subTest(name):
                item = self._fence(cells)
                self.assertLessEqual(set(cells), {tuple(c) for c in item['cells']})
                self.assertEqual(set(item['facing']), {f'{x},{z}' for x, z in item['cells']})
                self.assertTrue(gs.boards_joined(item))
        # The row needs no other side, so the bent piece beside it does not move it.
        self.assertEqual({self._fence(turned_l + row)['facing'][f'{x},30'] for x, _ in row}, {'south'})

    def test_collinear_traces_take_the_same_side(self):
        for cells, side in ((([(5, z) for z in range(2, 5)], [(5, z) for z in range(20, 24)]), 'east'),
                            (([(x, 5) for x in range(2, 5)], [(x, 5) for x in range(20, 24)]), 'south')):
            faces = {f for run in cells for f in self._fence(run)['facing'].values()}
            self.assertEqual(faces, {side})

    def _assert_joined(self, traces, **kw):
        import garden_sources as gs

        rows = [{'kind': 'plank_fence', 'source': 'designer', 'cells': [list(c) for c in t], **kw.get('row', {})}
                for t in traces]
        items = dp.build_decor_plan((0, 0), map_barriers={}, garden=[], rgb={}, canopy=set(), footprint=set(),
                                    designer_items=rows, way=kw.get('way'))['items']
        self.assertEqual(len(items), len(traces))
        face = {}
        for trace, item in zip(traces, items):
            columns = {tuple(c) for c in item['cells']}
            keys = {f'{x},{z}' for x, z in columns}
            self.assertLessEqual(set(trace), columns)                  # nothing moved between items
            self.assertEqual(set(item['facing']), keys)
            self.assertEqual(set(item['facing_basis']), keys)
            self.assertFalse(face.keys() & keys)                       # each closer goes to one item
            face.update(item['facing'])
            for x, z in item['closers']:
                self.assertIn('closing piece', item['facing_basis'][f'{x},{z}'])
        self.assertTrue(gs.boards_joined({'facing': face}))
        return items

    def test_hairpins_and_turned_u_shapes_turn_side_at_their_corners(self):
        import garden_sources as gs

        def trace(*corners):
            return list(dict.fromkeys(q for a, b in zip(corners, corners[1:]) for q in gs.line4(a, b)))

        shapes = {
            'turned U': trace((0, 0), (3, 6), (-1, 8), (-3, 4), (2, 1)),
            'hairpin': trace((0, 0), (9, 4), (8, 6), (0, 3)),
            'slanted U': trace((-4, 6), (7, 0), (9, -1), (-1, -2), (0, -6), (-1, -9)),
        }
        for name, cells in shapes.items():
            with self.subTest(name):
                [item] = self._assert_joined([cells])
                self.assertGreater(len(set(item['facing'].values())), 1)
                way = {(x + 4, z) for x, z in cells} - set(cells)
                closers = {tuple(c) for c in self._fence(cells, way=way)['closers']}
                self.assertFalse(closers & way)

    def test_separate_traces_that_touch_are_joined(self):
        row, column = [(x, 5) for x in range(2, 9)], [(9, z) for z in range(5, 12)]
        leg = [(x, x + 4) for x in range(2, 8)]
        for name, traces in (('corner', [row, column]),
                             ('end on the side', [row, [(5, z) for z in range(6, 10)]]),
                             ('diagonal end', [row, [(9, 6), (10, 7), (11, 8)]]),
                             ('three legs', [row, column, leg]),
                             ('lone column', [row, [(9, 6)]])):
            with self.subTest(name):
                self._assert_joined(traces)

    def test_a_touching_trace_allowed_against_a_build_opens_only_its_own_closer(self):
        rows = [{'kind': 'plank_fence', 'source': 'designer', 'cells': [list(q)], 'allow_against_build': allowed}
                for q, allowed in zip(self.STEP, (False, False))]
        for allowed, closer in ((False, (11, 10)), (True, (10, 11))):
            rows[0]['allow_against_build'] = allowed
            items = dp.build_decor_plan((0, 0), map_barriers={}, garden=[], rgb={}, canopy=set(),
                                        footprint={(9, 12)}, designer_items=rows)['items']
            cells = {tuple(c) for i in items for c in i['cells'] if i['id'].startswith('designer-')}
            self.assertEqual(cells - set(self.STEP), {closer})

    def test_an_item_keeps_a_column_stranded_from_the_rest_of_it(self):
        row = [(x, 0) for x in range(8)]
        for name, cells, kw, left in (
                ('entrance opening', row, {'openings': {(6, 0)}}, (7, 0)),
                ('detached column', [(0, 0), (1, 0), (2, 0), (10, 10)], {}, (10, 10))):
            with self.subTest(name):
                item = self._fence(cells, **kw)
                self.assertIn(list(left), item['cells'])
                self.assertEqual(set(item['facing']), {f'{x},{z}' for x, z in item['cells']})
                self.assertEqual(set(item['facing_basis']), set(item['facing']))

    def test_a_closer_beside_a_build_goes_to_the_touching_item_that_allows_it(self):
        from decor_layer import place_barriers_from_plan

        rows = [{'kind': 'plank_fence', 'source': 'designer', 'cells': [list(q)], 'allow_against_build': allowed}
                for q, allowed in zip(self.STEP, (False, True))]
        items = dp.build_decor_plan((0, 0), map_barriers={}, garden=[], rgb={}, canopy=set(),
                                    footprint={(9, 12)}, designer_items=rows)['items']
        [first, second] = [i for i in items if i['id'].startswith('designer-')]
        self.assertEqual(first['closers'], [])
        self.assertEqual(second['closers'], [[10, 11]])
        world = mock.Mock()
        world.block = lambda x, y, z: 'minecraft:grass_block' if y <= 64 else 'minecraft:air'
        with mock.patch('surface_probe.surface_y', return_value=(64, 'grass_block')), \
                mock.patch('decor_layer.on_carriageway', return_value=False):
            _, report, _ = place_barriers_from_plan(
                (0, 0), items, world, way=set(), near1={(10, 11)}, owned=set(), masked=set())
        self.assertIn((10, 11), {(row['x'], row['z']) for row in report})

    def test_a_closer_never_goes_to_a_separate_item_beside_it(self):
        lone, step = [(-1, 2)], [(0, 0), (1, 1)]
        rows = [{'kind': 'plank_fence', 'source': 'designer', 'cells': [list(q) for q in c]} for c in (lone, step)]
        items = dp.build_decor_plan((0, 0), map_barriers={}, garden=[], rgb={}, canopy=set(), footprint=set(),
                                    designer_items=rows)['items']
        [first, second] = [i for i in items if i['id'].startswith('designer-')]
        self.assertEqual((first['cells'], first['facing_basis']), ([[-1, 2]], {'-1,2': 'solid plank'}))
        self.assertEqual(second['closers'], [[0, 1]])

    def test_placed_columns_are_shelves(self):
        from decor_layer import place_barriers_from_plan

        world = mock.Mock()
        world.block = lambda x, y, z: 'minecraft:grass_block' if y <= 64 else 'minecraft:air'
        items = self._plan([(x, x // 2) for x in range(2, 9)])['items']
        with mock.patch('surface_probe.surface_y', return_value=(64, 'grass_block')), \
                mock.patch('decor_layer.on_carriageway', return_value=False):
            found, report, unplaced = place_barriers_from_plan(
                (0, 0), items, world, way=set(), near1=set(), owned=set(), masked=set())
        self.assertEqual(unplaced, [])
        self.assertTrue(report)
        self.assertTrue(all('_shelf[' in row['state'] for row in report))
        self.assertTrue(all('_shelf[' in state for state in found.values()))

    def test_a_lone_column_stays_a_solid_plank(self):
        item = self._fence([(10, 10)])
        self.assertNotIn('facing', item)
        self.assertEqual(item['facing_basis'], {'10,10': 'solid plank'})

    def test_an_added_closer_keeps_off_blocked_columns(self):
        import garden_sources as gs

        inner, other = (10, 11), (11, 10)
        self.assertEqual(self._added(), {inner})
        lamp = [(*inner, 'street_lamp')]
        for name, kw in (
                ('road or path', {'way': {inner}}),
                ('water', {'water': {inner}}),
                ('beside a building', {'footprint': {(9, 12)}}),
                ('beside another build', {'owned_columns': {(9, 12)}}),
                ('another barrier', {'map_barriers': {'wall': {inner}}}),
                ('furniture', {'map_furniture': lamp}),
                ('entrance opening', {'openings': {inner}})):
            with self.subTest(name):
                self.assertEqual(self._added(**kw), {other})
                self.assertTrue(gs.boards_joined(self._fence(self.STEP, **kw)))
        self.assertEqual(self._added(way={inner, other}), set())

    def test_an_allowed_fence_may_close_beside_a_building_but_not_on_it(self):
        allowed = {'allow_against_build': True}
        self.assertEqual(self._added(row=allowed, footprint={(9, 12)}), {(10, 11)})
        self.assertEqual(self._added(row=allowed, footprint={(10, 11)}), {(11, 10)})

    def test_mapped_fences_and_other_designer_barriers_get_no_facing(self):
        cells = [[x, 20] for x in range(2, 8)]
        plan = dp.build_decor_plan(
            (0, 0), map_barriers={'fence': {(x, 5) for x in range(2, 8)}}, garden=[], rgb={},
            canopy=set(), footprint=set(),
            designer_items=[{'kind': 'brick_wall', 'source': 'designer', 'cells': cells}])
        self.assertEqual(len(plan['items']), 2)
        self.assertTrue(all('facing' not in i and 'facing_basis' not in i for i in plan['items']))
