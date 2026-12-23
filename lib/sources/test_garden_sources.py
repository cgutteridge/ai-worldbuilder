"""Unit tests for garden boundary hedge reading (#144).

Aerial dark-green must not count lidar tree-canopy columns as hedges; a designer
``type: none`` veto must beat an aerial hedge call.
"""
from __future__ import annotations

import unittest
from unittest import mock

import barrier_vocab as bv
import decor_layer as dl
import decor_plan as dplan
import garden_sources as gs
from block_store import MemoryBlocks
from site_kit import World


class TestHedgeShareIgnoresCanopy(unittest.TestCase):
    """Canopy (nDSM tree mask) columns are not hedge evidence."""

    def test_shade_under_canopy_does_not_count(self):
        """A strip that is only dark green under tree canopy is not a hedge."""
        cells = [(0, 0), (1, 0), (2, 0), (3, 0), (4, 0)]
        rgb = {q: (20, 80, 20) for q in cells}  # would class as shade
        canopy = {(0, 0), (1, 0), (2, 0), (3, 0), (4, 0)}
        with mock.patch('ground_sources.aerial_class', return_value='shade'):
            self.assertEqual(gs.hedge_share(cells, rgb, canopy=canopy), 0.0)

    def test_shade_outside_canopy_still_counts(self):
        """Dark green on non-canopy columns still contributes to the hedge share."""
        cells = [(0, 0), (1, 0), (2, 0), (3, 0), (4, 0)]
        rgb = {q: (20, 80, 20) for q in cells}
        canopy = {(0, 0), (1, 0)}  # two of five are canopy
        with mock.patch('ground_sources.aerial_class', return_value='shade'):
            # three non-canopy shade cells → share 1.0 among the scored cells
            self.assertEqual(gs.hedge_share(cells, rgb, canopy=canopy), 1.0)

    def test_mixed_ground_without_canopy_unchanged(self):
        """Without a canopy mask, behaviour matches the old shade fraction."""
        cells = [(0, 0), (1, 0), (2, 0), (3, 0)]
        rgb = {q: (20, 80, 20) for q in cells}
        with mock.patch('ground_sources.aerial_class', side_effect=['shade', 'shade', 'lawn', 'lawn']):
            self.assertEqual(gs.hedge_share(cells, rgb), 0.5)

    def test_blue_grey_shadow_is_not_a_hedge(self):
        """Dark saturated blue (building shadow, hue ~215) classes as shade but is not hedge evidence."""
        cells = [(0, 0), (1, 0), (2, 0), (3, 0), (4, 0)]
        rgb = {q: (0.14, 0.17, 0.23) for q in cells}      # southampton 51,-37 shadow under the shop row
        self.assertEqual(gs.hedge_share(cells, rgb), 0.0)

    def test_green_without_lidar_relief_is_not_a_hedge(self):
        """Green columns need 1-3 blocks of lidar relief when lidar is available."""
        cells = [(0, 0), (1, 0), (2, 0), (3, 0)]
        rgb = {q: (0.1, 0.4, 0.1) for q in cells}
        self.assertEqual(gs.hedge_share(cells, rgb, raised=set()), 0.0)
        self.assertEqual(gs.hedge_share(cells, rgb, raised=set(cells)), 1.0)
        self.assertEqual(gs.hedge_share(cells, rgb, raised=None), 1.0)


class TestDesignerVeto(unittest.TestCase):
    """Designer ``type: none`` blocks aerial hedge promotion."""

    def test_aerial_hedge_skipped_when_vetoed(self):
        """garden_barriers must not promote an aerial hedge over an explicit none."""
        cell = (0, 0)
        rgb = {(x, z): (20, 80, 20) for x in range(10) for z in range(10)}
        # One segment: plot 1, side_back, enough near columns with high hedge share.
        cells = [(5, z) for z in range(10)]
        info = {1: {'street': 'Test Road', 'number': '1', 'centre': (5.0, 5.0),
                    'foot': (5, 0), 'map_ref': None}}
        owner = {q: 1 for q in cells}
        street = {}
        seg = {(1, 'side_back'): cells}
        conv = {'side_back': {'type': 'none'}}

        idx = mock.Mock()
        idx.cells.return_value = {}
        with mock.patch.object(gs, 'plots_for', return_value=(owner, info, street, idx)), \
                mock.patch.object(gs, 'segments', return_value=seg), \
                mock.patch.object(gs, 'load_convention', return_value=conv), \
                mock.patch.object(gs, 'hedge_share', return_value=1.0), \
                mock.patch.object(gs, 'straighten', side_effect=lambda c: c), \
                mock.patch('ground_sources.aerial_rgb', return_value=rgb), \
                mock.patch('cellmath.bounds', return_value=(0, 0, 9, 9)), \
                mock.patch.object(gs, 'tree_canopy_columns', return_value=set()):
            out = gs.garden_barriers(cell, rgb=rgb)
        self.assertEqual(out, [])


def _strip():
    """Synthetic street along z=0..; plot behind it (z 3..14, x 0..9); house z 10..13, x 3..6."""
    house = {(x, z) for x in range(3, 7) for z in range(10, 14)}
    plot = {(x, z) for x in range(0, 10) for z in range(3, 15)} - house
    front = [(x, 3) for x in range(0, 10)]
    meta = {'street': 'Test Road', 'number': '7', 'centre': (4.5, 11.5), 'foot': (4, 0), 'map_ref': None}
    return meta, plot, {'front': front}, house


def _side_drive_plot():
    """Plot x 0..11 z 3..14, front z=3; house x 0..3, z 8..12 hugs the west side; door route lands at x=3."""
    house = {(x, z) for x in range(0, 4) for z in range(8, 13)}
    plot = {(x, z) for x in range(0, 12) for z in range(3, 15)} - house
    front = [(x, 3) for x in range(0, 12)]
    meta = {'street': 'Test Road', 'number': '9', 'centre': (2.0, 10.0), 'foot': (4, 0), 'map_ref': None}
    return meta, plot, {'front': front}, house


class TestDriveOpening(unittest.TestCase):
    """Opening is the door column; it widens only for a drive-like strip with evidence (#270, #275)."""

    CONV = {'front': {'type': 'fence'}}

    def _opening(self, xs, z_range=range(3, 9), extra=()):
        meta, plot, roles, house = _strip()
        paved = {(x, z) for x in xs for z in z_range} | set(extra)
        f = gs.frontage(meta, plot, roles, house, self.CONV, paved=paved)
        return f, sorted(q[0] for q in f['opening'])

    def test_fully_paved_forecourt_opens_only_the_door(self):
        f, xs = self._opening(range(0, 10), z_range=range(3, 10))
        self.assertEqual(len(xs), 1)
        self.assertEqual(f['opening_evidence'], 'door_route')
        self.assertIn('no drive evidence', f['opening_provenance']['unresolved_reason'])

    def test_forecourt_strip_without_side_passage_does_not_widen(self):
        f, xs = self._opening(range(3, 6))
        self.assertEqual(len(xs), 1)
        self.assertEqual(f['opening_evidence'], 'door_route')

    def test_single_door_path_reserves_one(self):
        self.assertEqual(self._opening([4])[1], [4])

    def _drive(self, xs, wide_forecourt=False):
        meta, plot, roles, house = _side_drive_plot()
        paved = {(x, z) for x in xs for z in range(3, 15)}
        if wide_forecourt:
            paved |= {(x, z) for x in range(0, 12) for z in range(3, 7)}
        return gs.frontage(meta, plot, roles, house, self.CONV, paved=paved)

    def test_strip_continuing_beside_the_house_opens_three(self):
        f = self._drive([4, 5])
        self.assertEqual(sorted(q[0] for q in f['opening']), [3, 4, 5])
        self.assertEqual(f['opening_evidence'], 'side_passage')
        self.assertEqual(f['opening_provenance']['source'], 'inference')
        self.assertIn('past the side of the house', f['opening_provenance']['unresolved_reason'])

    def test_paved_forecourt_with_a_drive_keeps_the_drive_cap(self):
        f = self._drive([4, 5], wide_forecourt=True)
        self.assertEqual(f['opening_evidence'], 'side_passage')
        self.assertLessEqual(len(f['opening']), gs.MAX_OPENING_WIDTH)

    def test_wide_paved_passage_is_not_a_drive(self):
        f = self._drive(range(4, 12))
        self.assertEqual(f['opening_evidence'], 'door_route')
        self.assertEqual(len(f['opening']), 1)

    def test_neighbours_plot_line_not_crossed(self):
        meta, plot, roles, house = _side_drive_plot()
        paved = {(x, z) for x in (4, 5, 6) for z in range(3, 15)} | {(12, 3), (13, 3), (-1, 3)}
        f = gs.frontage(meta, plot, roles, house, self.CONV, paved=paved)
        self.assertTrue({q[0] for q in f['opening']} <= set(range(0, 12)))

    def test_no_aerial_keeps_default_width(self):
        meta, plot, roles, house = _strip()
        f = gs.frontage(meta, plot, roles, house, self.CONV)
        self.assertEqual(len(f['opening']), gs.OPENING_WIDTH)
        self.assertNotIn('opening_provenance', f)
        self.assertEqual(f['opening_evidence'], 'default_width')


class TestResidentialFrontage(unittest.TestCase):
    """Shared frontage description: extent, boundary, opening, connection, provenance (#240)."""

    CONV = {'front': {'type': 'fence'}}

    def test_inferred_entrance_opening_and_route(self):
        meta, plot, roles, house = _strip()
        f = gs.residential_frontage(meta, plot, roles, house, self.CONV)
        self.assertTrue(f['eligible'])
        self.assertEqual(f['door']['origin'], 'inferred')
        self.assertEqual(f['connection']['status'], 'inferred')
        self.assertNotEqual(f['connection']['status'], 'verified')
        self.assertTrue(f['opening'])
        self.assertTrue(set(f['opening']) <= set(roles['front']))
        self.assertTrue(set(f['route']).isdisjoint(house))
        self.assertEqual(f['provenance']['source'], 'inference')
        self.assertTrue(f['extent'])
        self.assertTrue(all(q[1] < 12 for q in f['extent']))     # front garden only, not the rear

    def test_observed_door_is_verified(self):
        meta, plot, roles, house = _strip()
        f = gs.residential_frontage(meta, plot, roles, house, self.CONV, door=(4, 10))
        self.assertEqual(f['door'], {'cell': [4, 10], 'origin': 'observed'})
        self.assertEqual(f['connection']['status'], 'verified')
        self.assertEqual(f['provenance']['source'], 'vector_map')

    def test_no_convention_means_no_boundary_or_opening(self):
        meta, plot, roles, house = _strip()
        f = gs.residential_frontage(meta, plot, roles, house, None)
        self.assertTrue(f['eligible'])
        self.assertEqual(f['boundary'], [])
        self.assertEqual(f['opening'], [])

    def test_per_house_none_is_open_frontage(self):
        meta, plot, roles, house = _strip()
        conv = {'front': {'type': 'fence'}, 'overrides': {'7': {'front': {'type': 'none'}}}}
        f = gs.residential_frontage(meta, plot, roles, house, conv)
        self.assertTrue(f['open_frontage'])
        self.assertEqual(f['boundary'], [])
        self.assertEqual(f['opening'], [])

    def test_unidentified_property_not_eligible(self):
        meta, plot, roles, house = _strip()
        meta['number'] = ''
        f = gs.residential_frontage(meta, plot, roles, house, self.CONV)
        self.assertFalse(f['eligible'])
        self.assertIn('house number', f['reason'])
        self.assertEqual(f['extent'], [])
        self.assertEqual(gs.private_frontage_columns([f]), set())

    def test_opening_is_target_plus_nearest_neighbour(self):
        meta, plot, roles, house = _strip()
        f = gs.residential_frontage(meta, plot, roles, house, self.CONV)
        self.assertEqual(len(f['opening']), gs.OPENING_WIDTH)
        self.assertIn(f['route'][-1], [tuple(q) for q in f['opening']])

    def test_no_street_evidence_not_eligible(self):
        meta, plot, _roles, house = _strip()
        f = gs.residential_frontage(meta, plot, {}, house, self.CONV)
        self.assertFalse(f['eligible'])
        self.assertIn('frontage evidence', f['reason'])

    def test_route_through_house_is_reported_blocked(self):
        meta, plot, roles, house = _strip()
        blocker = {(4, 9), (4, 8), (4, 7), (4, 6), (4, 5), (4, 4)}
        f = gs.residential_frontage(meta, plot, roles, house | blocker, self.CONV, door=(4, 10))
        self.assertEqual(f['connection']['status'], 'blocked')
        self.assertEqual(f['connection']['pass'], 'ground')
        self.assertEqual(len(f['connection']['endpoints']), 2)
        self.assertEqual(f['opening'], [])

    def test_reserved_and_private_helpers(self):
        meta, plot, roles, house = _strip()
        f = gs.residential_frontage(meta, plot, roles, house, self.CONV)
        self.assertEqual(gs.reserved_openings([f]), {tuple(q) for q in f['opening']})
        self.assertEqual(gs.private_frontage_columns([f]), {tuple(q) for q in f['extent']})


class TestLandedApproach(unittest.TestCase):
    """A landed feature's approach gives the route its start (#240)."""

    CONV = {'front': {'type': 'fence'}}

    def approach(self):
        import entrance_approach as ea
        return ea.entrance_approach((4, 10), 'N', approach_cells=[(4, 9), (4, 8)], base_y=64)

    def test_route_starts_at_outer_end_of_feature_steps(self):
        meta, plot, roles, house = _strip()
        f = gs.residential_frontage(meta, plot, roles, house, self.CONV, approach=self.approach())
        self.assertEqual(f['door'], {'cell': [4, 10], 'origin': 'generated'})
        self.assertEqual(f['connection']['status'], 'built')
        self.assertEqual(f['connection']['endpoints'][0], [4, 7])
        self.assertEqual(f['route'][0], (4, 7))
        self.assertTrue({(4, 9), (4, 8)}.isdisjoint(f['route']))      # never duplicates feature steps
        self.assertEqual({tuple(c) for c in f['clearance']}, {(4, 9), (4, 8), (4, 7)})
        self.assertIn((4, 8), gs.reserved_route([f]))

    def test_approach_attaches_to_the_plot_holding_the_door(self):
        meta, plot, roles, house = _strip()
        idx = mock.Mock()
        idx.cells.return_value = {q: 1 for q in house}
        owner = {q: 1 for q in plot}
        out = gs.frontages_for_plots(owner, {1: meta}, {(1, 'front'): roles['front']}, idx,
                                     approaches=[self.approach()])
        self.assertEqual(out[0]['connection']['status'], 'built')

    def test_rear_door_is_ignored_for_the_street_frontage(self):
        import entrance_approach as ea
        meta, plot, roles, house = _strip()
        rear = ea.entrance_approach((3, 13), 'S', approach_cells=[(3, 14)])    # lower x, faces away
        front = self.approach()
        idx = mock.Mock()
        idx.cells.return_value = {q: 1 for q in house}
        out = gs.frontages_for_plots({q: 1 for q in plot}, {1: meta}, {(1, 'front'): roles['front']},
                                     idx, approaches=[rear, front])
        self.assertEqual(out[0]['door']['cell'], [4, 10])
        self.assertEqual(out[0]['connection']['status'], 'built')

    def test_no_landed_door_stays_inferred(self):
        meta, plot, roles, house = _strip()
        f = gs.residential_frontage(meta, plot, roles, house, self.CONV)
        self.assertEqual(f['connection']['status'], 'inferred')

    def test_landed_approaches_reads_only_landed_feature_builds(self):
        door = 'spruce_door[facing=north,half=lower,hinge=left,open=false]'
        E = lambda plan, **kw: mock.Mock(kind='build', pass_='feature', status='landed', undone=False,
                                          plan=plan, **kw)
        reg = mock.Mock()
        reg.entries.return_value = [E('a'), E('b', undone=True) if False else mock.Mock(
            kind='build', pass_='feature', status='landed', undone=True, plan='b'),
            mock.Mock(kind='build', pass_='ground', status='landed', undone=False, plan='c')]
        reg.recorded.side_effect = lambda plan: {(4, 65, 10): door} if plan == 'a' else {(9, 65, 9): door}
        got = gs.landed_approaches((0, 0), registry=reg, footprint={(4, 10)})
        self.assertEqual([a['door']['cell'] for a in got], [[4, 10]])

    def test_diagonal_cell_edge_route_stays_four_connected_and_clear_of_house(self):
        meta, plot, roles, house = _strip()
        meta['foot'] = (0, 0)                                   # street foot far to one side: diagonal route
        f = gs.residential_frontage(meta, plot, roles, house, self.CONV, door=(3, 10))
        route = f['route']
        self.assertTrue(route and set(route).isdisjoint(house))
        for a, b in zip(route, route[1:]):
            self.assertEqual(abs(a[0] - b[0]) + abs(a[1] - b[1]), 1)

    def test_blocked_connections_report(self):
        meta, plot, roles, house = _strip()
        blocker = {(4, 9), (4, 8), (4, 7), (4, 6), (4, 5), (4, 4)}
        f = gs.residential_frontage(meta, plot, roles, house | blocker, self.CONV, door=(4, 10))
        (row,) = gs.blocked_connections([f])
        self.assertEqual(row['pass'], 'ground')
        self.assertEqual(gs.frontage_route_columns([f]), set())


class TestGardenItemProvenance(unittest.TestCase):
    def garden(self, conv=None, share=1.0):
        meta, plot, roles, house = _strip()
        idx = mock.Mock()
        idx.cells.return_value = {q: 1 for q in house}
        report = {}
        with mock.patch.object(gs, 'plots_for', return_value=({q: 1 for q in plot}, {1: meta}, {}, idx)), \
                mock.patch.object(gs, 'segments', return_value={(1, 'front'): roles['front']}), \
                mock.patch.object(gs, 'load_convention', return_value=conv), \
                mock.patch.object(gs, 'hedge_share', return_value=share), \
                mock.patch.object(gs, 'tree_canopy_columns', return_value=set()), \
                mock.patch.object(gs, 'landed_approaches', return_value=[]):
            return gs.garden_barriers((0, 0), rgb={}, report=report), report

    def test_frontage_read_evidence_is_scoped_to_the_property_front(self):
        photo = {'type': 'brick_wall', 'provenance': {'source': 'photo_read', 'evidence_ids': ['frame-7']}}
        convention = {'evidence_ids': ['frame-7'], 'overrides': {'7': {'front': photo}}}
        _, report = self.garden(convention, share=0)
        row = report['frontage_coverage']['frontages'][0]
        self.assertEqual((row['source'], row['read_frames'], row['unchecked']), ('convention', ['frame-7'], False))
        convention['overrides'] = {'8': {'front': photo}}
        _, report = self.garden(convention, share=0)
        row = report['frontage_coverage']['frontages'][0]
        self.assertEqual((row['source'], row['read_frames'], row['unchecked']), ('none', [], True))

    def test_explicit_open_front_is_convention_but_missing_front_stays_unchecked(self):
        _, report = self.garden({'front': {'type': 'none'}}, share=0)
        self.assertTrue(report['frontages'][0]['open_frontage'])
        row = report['frontage_coverage']['frontages'][0]
        self.assertEqual(row['source'], 'convention')
        self.assertTrue(row['unchecked'])
        _, report = self.garden(share=0)
        self.assertFalse(report['frontages'][0]['open_frontage'])
        self.assertTrue(report['frontage_coverage']['frontages'][0]['unchecked'])

    def test_stone_wall_block_override_resolves_plans_and_places_one_high(self):
        boundary = {'type': 'brick_wall', 'block': 'stone_brick_wall', 'height': 1}
        conv = {'front': boundary, 'evidence_ids': ['street-photo']}
        spec = gs.role_spec(conv, '7', 'front')
        self.assertEqual((spec['type'], spec['block'], spec['height']),
                         ('brick_wall', 'stone_brick_wall', 1))

        items, _ = self.garden(conv, share=0.0)
        (item,) = items
        self.assertEqual((item['kind'], item['block'], item['height']),
                         ('brick_wall', 'stone_brick_wall', 1))
        expected_columns = {tuple(c) for c in item['cells']}
        self.assertTrue(expected_columns)
        unplaced = []
        columns = dplan.resolved_barriers({'items': items}, unplaced)
        self.assertEqual(unplaced, [])
        self.assertEqual(columns, {q: ('brick_wall', 'stone_brick_wall', 1) for q in expected_columns})

        world = World(store=MemoryBlocks({(x, 64, z): 'grass_block' for x, z in expected_columns},
                                         default='air'))
        found, report, unplaced = dl.place_barriers_from_plan(
            (0, 0), items, world, way=set(), near1=set(), owned=set(), masked=set())
        self.assertEqual(unplaced, [])
        self.assertEqual(found, {(x, 65, z): 'stone_brick_wall' for x, z in expected_columns})
        self.assertEqual({(r['x'], r['z']) for r in report}, expected_columns)
        self.assertTrue(all((r['block'], r['height']) == ('stone_brick_wall', 1) for r in report))

    def test_aerial_front_hedge_has_opening_after_straightening(self):
        items, report = self.garden()
        (frontage,) = report['frontages']
        self.assertEqual(len(frontage['opening']), gs.OPENING_WIDTH)
        cols = {tuple(c) for i in items for c in i['cells']}
        self.assertTrue(cols.isdisjoint(gs.reserved_route([frontage])))
        self.assertTrue(cols.isdisjoint(gs.reserved_openings([frontage])))
        self.assertEqual(items[0]['provenance']['source'], 'aerial')
        self.assertEqual(items[0]['scope']['property'], '7')

    def test_same_material_keeps_distinct_street_and_property_provenance(self):
        for override, expected in ((False, 'inference'), (True, 'register_entry')):
            conv = {'front': {'type': 'hedge'}, 'evidence_ids': ['street-photo']}
            if override:
                conv['overrides'] = {'7': {'front': {'type': 'hedge', 'evidence_ids': ['property-photo']}}}
            items, _ = self.garden(conv, share=0.0)
            item = items[0]
            self.assertEqual(item['provenance']['source'], expected)
            self.assertEqual(item['provenance']['evidence_ids'], ['property-photo' if override else 'street-photo'])
            self.assertEqual(item['scope']['layer'], 'property' if override else 'street')
            self.assertTrue(item['reason'])

    def test_street_observation_supports_labelled_inference_at_property(self):
        conv = {'front': {'type': 'hedge', 'provenance': {
            'source': 'photo_read', 'confidence': 'high', 'evidence_ids': ['street-photo']}}}
        items, _ = self.garden(conv, share=0.0)
        self.assertEqual(items[0]['provenance']['source'], 'inference')
        self.assertEqual(items[0]['provenance']['evidence_ids'], ['street-photo'])
        self.assertEqual(items[0]['scope']['layer'], 'street')

    def test_property_override_and_none_win_over_aerial(self):
        items, _ = self.garden({'front': {'type': 'hedge'},
                      'overrides': {'7': {'front': {'type': 'fence'}}}})
        self.assertEqual(items[0]['kind'], 'spruce_fence')
        items, report = self.garden({'overrides': {'7': {'front': {'type': 'none'}}}})
        self.assertEqual(items, [])
        self.assertTrue(report['frontages'][0]['open_frontage'])

    def test_missing_convention_and_no_aerial_authorize_no_boundary(self):
        items, report = self.garden(share=0.0)
        self.assertEqual(items, [])
        self.assertEqual(report['frontages'][0]['opening'], [])

    def test_landed_scan_stops_at_other_mapped_building_and_deduplicates(self):
        from types import SimpleNamespace
        blocks = {(4, 65, 10): 'spruce_door[facing=north,half=lower]',
                  (4, 64, 9): 'smooth_stone', (4, 64, 8): 'bricks'}
        entry = SimpleNamespace(kind='build', pass_='feature', status='landed', undone=False, plan='house')
        registry = mock.Mock()
        registry.entries.return_value = [entry, entry]
        registry.recorded.return_value = blocks
        (approach,) = gs.landed_approaches((0, 0), registry=registry, footprint={(4, 10), (4, 8)})
        self.assertEqual(approach['approach'], [[4, 9]])
        self.assertEqual(approach['connection']['cell'], [4, 8])
        registry.recorded.assert_called_once_with('house')


class TestTreeCanopyColumns(unittest.TestCase):
    """nDSM / lidar tree-kind mask as (x, z) columns."""

    def test_collects_tree_and_tree_over_roof(self):
        import numpy as np
        import lidar_heightmap as L

        kind = np.zeros((4, 4), dtype=np.uint8)
        kind[1, 2] = L.TREE
        kind[3, 0] = L.TREE_OVER_ROOF
        kind[0, 0] = L.ROOF
        hm = {'cell': (1, -1), 'x0': 128, 'z0': -128, 'kind': kind}
        maps = mock.Mock()
        maps.of.return_value = hm
        got = gs.tree_canopy_columns((1, -1), maps=maps)
        self.assertEqual(got, {(129, -126), (131, -128)})


class TestRaisedColumns(unittest.TestCase):
    """Only low vegetation relief in valid terrain can support an aerial hedge."""

    def test_filters_height_kind_and_missing_terrain(self):
        import numpy as np
        import lidar_heightmap as L

        terrain = np.full((3, 4), 30, dtype=np.int16)
        terrain[2, 3] = 0
        relief = np.array([[0, 1, 2, 3], [4, 2, 2, 2], [2, 2, -1, 2]])
        kind = np.zeros((3, 4), dtype=np.uint8)
        kind[1, 1], kind[1, 2], kind[1, 3], kind[2, 0] = L.ROOF, L.TREE, L.TREE_OVER_ROOF, L.STRUCTURE
        maps = mock.Mock()
        maps.of.return_value = {'x0': 128, 'z0': -128, 'h': terrain + relief,
                                'terrain': terrain, 'kind': kind}
        self.assertEqual(gs.raised_columns((1, -1), maps=maps),
                         {(128, -127), (128, -126), (128, -125), (130, -127)})
        maps.of.assert_called_once_with((1, -1))

    def test_unavailable_lidar_preserves_colour_only_fallback(self):
        maps = mock.Mock()
        maps.of.side_effect = LookupError('tiles not cached')
        self.assertIsNone(gs.raised_columns((1, -1), maps=maps))
        maps.of.side_effect = None
        maps.of.return_value = {'h': mock.Mock()}
        self.assertIsNone(gs.raised_columns((1, -1), maps=maps))


class TestFrontCornerJoin(unittest.TestCase):
    """A diagonal run, and two plots' fronts meeting at a corner, leave no missing column (#275)."""

    @staticmethod
    def _connected(cells):
        cells = {tuple(q) for q in cells}
        left, todo = set(cells), [min(cells)]
        left.discard(todo[0])
        while todo:
            q = todo.pop()
            for n in ((q[0] + 1, q[1]), (q[0] - 1, q[1]), (q[0], q[1] + 1), (q[0], q[1] - 1)):
                if n in left:
                    left.discard(n)
                    todo.append(n)
        return not left

    def test_diagonal_run_is_four_connected_between_end_points(self):
        for end in ((9, 4), (9, 9), (4, 9), (9, -4)):
            self.assertTrue(self._connected(gs.line4((0, 0), end)), end)

    @staticmethod
    def _item(plot, cells, kind='brick_wall'):
        return {'id': f'garden-{plot}-front', 'boundary_role': 'front', 'kind': kind,
                'cells': [list(q) for q in cells], 'scope': {'property': str(plot)},
                'provenance': {'source': 'inference'}}

    def test_neighbour_fronts_touching_at_a_corner_get_a_bridge(self):
        a = self._item(1, [(0, 0), (1, 0), (2, 0)])
        b = self._item(2, [(3, 1), (4, 1)])
        owner = {(2, 1): 1}
        added = gs.join_front_diagonals([a, b], set(), owner, set(), set())
        self.assertEqual(added, 1)
        self.assertTrue(self._connected(a['cells'] + b['cells']))
        self.assertIn([2, 1], a['cells'])             # the bridge column belongs to the plot that owns it

    def test_bridge_never_enters_street_house_or_opening(self):
        a = self._item(1, [(0, 0)])
        b = self._item(2, [(1, 1)])
        self.assertEqual(gs.join_front_diagonals([a, b], {(1, 0)}, {}, {(0, 1)}, set()), 0)
        self.assertEqual(len(a['cells']) + len(b['cells']), 2)

    def test_plank_fence_bridge_is_a_cross_shelf_closer(self):
        a = self._item(1, [(0, 0), (1, 0)], 'plank_fence')
        a.update(facing={'0,0': 'south', '1,0': 'south'}, closers=[])
        b = self._item(2, [(2, 1), (3, 1)], 'plank_fence')
        b.update(facing={'2,1': 'south', '3,1': 'south'}, closers=[])
        gs.join_front_diagonals([a, b], set(), {(2, 0): 1}, set(), set())
        self.assertEqual(a['closers'], [[2, 0]])
        self.assertIn('2,0', a['facing'])

    def test_observed_map_item_cells_are_never_changed(self):
        a = self._item(1, [(0, 0)])
        b = self._item(2, [(1, 1)])
        b['provenance'] = {'source': 'vector_map'}
        gs.join_front_diagonals([a, b], set(), {}, set(), set())
        self.assertEqual(b['cells'], [[1, 1]])
        gs.join_front_diagonals([a, b], set(), {(1, 0): 2}, set(), set())   # bridge owned by the map item's plot
        self.assertEqual(b['cells'], [[1, 1]])

    def test_unowned_column_is_not_treated_as_owned(self):
        a = self._item(1, [(0, 0)])
        b = {**self._item(2, [(1, 1)]), 'id': 'unparsed'}
        gs.join_front_diagonals([a, b], set(), {}, set(), set())
        self.assertEqual(len(a['cells']), 2)
        self.assertEqual(b['cells'], [[1, 1]])


class TestFrontJogClosers(unittest.TestCase):
    """At a real jog of any height between two plots' plank fronts there is one closer chain (#277)."""

    @staticmethod
    def _plank(plot, cells):
        return {'id': f'garden-{plot}-front', 'boundary_role': 'front', 'kind': 'plank_fence',
                'cells': [list(q) for q in cells], 'scope': {'property': str(plot)},
                'provenance': {'source': 'inference'}, 'closers': [],
                'facing': {f'{x},{z}': 'north' for x, z in cells}}

    def _pair(self, height, length=4, flip=False):
        """Plot 1 holds row 0 up to x=length-1; plot 2 starts at x=length, ``height`` rows lower."""
        a = self._plank(1, [(x, 0) for x in range(length)])
        b = self._plank(2, [(x, height) for x in range(length, 2 * length)])
        owner = {(x, z): 1 for x in range(2 * length) for z in range(0, height + 3)}
        gs.join_front_diagonals([a, b], set(), owner, set(), set())
        return a, b

    @staticmethod
    def _run(a, b):
        return {'facing': {**a['facing'], **b['facing']}}

    def test_one_closer_chain_per_jog_of_any_height(self):
        for h in (1, 2, 3):
            a, b = self._pair(h)
            closers = {tuple(c) for it in (a, b) for c in it['closers']}
            self.assertEqual(len(closers), h, h)                       # one board edge, h rows tall
            self.assertEqual(len({x for x, _ in closers}), 1, h)       # a single column: one chain
            zs = sorted(z for _, z in closers)
            self.assertEqual(zs, list(range(zs[0], zs[0] + h)), h)     # contiguous
            self.assertEqual(len({a['facing'][f'{x},{z}'] if f'{x},{z}' in a['facing'] else b['facing'][f'{x},{z}']
                                  for x, z in closers}), 1, h)         # shared facing
            self.assertTrue(gs.boards_joined(self._run(a, b)), h)

    def test_flat_neighbours_get_no_sideways_piece(self):
        a = self._plank(1, [(x, 0) for x in range(4)])
        b = self._plank(2, [(x, 0) for x in range(4, 8)])
        self.assertEqual(gs.join_front_diagonals([a, b], set(), {}, set(), set()), 0)
        self.assertEqual(a['closers'] + b['closers'], [])

    def test_opening_between_the_pieces_stays_open(self):
        a = self._plank(1, [(x, 0) for x in range(4)])
        b = self._plank(2, [(x, 3) for x in range(4, 8)])
        gs.join_front_diagonals([a, b], {(3, 2)}, {}, set(), set())      # one chain column is reserved
        self.assertNotIn([3, 2], a['cells'] + b['cells'])

    def test_fuzz_planned_line_is_connected_between_its_ends(self):
        import random
        rng = random.Random(277)
        for _ in range(80):
            rows, z = [], 5
            for _ in range(rng.randint(2, 5)):                          # a few plots, each flat, jogs of 0 to 3 rows
                z += rng.choice((-3, -2, -1, 0, 1, 2, 3))
                rows.append(z)
            x, items = 0, []
            for i, row in enumerate(rows):
                n = rng.randint(2, 5)
                items.append(self._plank(i + 1, [(x + k, row) for k in range(n)]))
                x += n
            owner = {(xx, zz): 1 for xx in range(x) for zz in range(-2, 16)}
            gs.join_front_diagonals(items, set(), owner, set(), set())
            cells = {tuple(c) for it in items for c in it['cells']}
            left, todo = set(cells), [min(cells)]
            left.discard(todo[0])
            while todo:
                q = todo.pop()
                for n in ((q[0] + 1, q[1]), (q[0] - 1, q[1]), (q[0], q[1] + 1), (q[0], q[1] - 1)):
                    if n in left:
                        left.discard(n)
                        todo.append(n)
            self.assertFalse(left, rows)
            self.assertTrue(gs.boards_joined({'facing': {k: f for it in items for k, f in it['facing'].items()}}), rows)

    def test_straightened_run_joins_at_jogs_of_height_1_2_3(self):
        for h in (1, 2, 3):
            n = 10
            cols = [(x, 5) for x in range(n)] + [(n, 5 + k) for k in range(1, h)] + [(x, 5 + h) for x in range(n, 2 * n)]
            top = {}
            for x, z in cols:
                top[x] = min(top.get(x, z), z)
            mx = max(top.values()) + 4
            owner = {(x, z): 1 for x in range(2 * n) for z in range(top[x], mx)}
            street = {(x, z): True for x in range(2 * n) for z in range(top[x] - 3, top[x])}
            r = gs.panel_runs(cols, 1, 'front', owner, street, (n, mx + 20))
            self.assertTrue(gs.boards_joined(r), h)
            closers = {tuple(c) for c in r['closers']}
            self.assertLessEqual(len(closers), h, h)
            self.assertLessEqual(len({x for x, _ in closers}), 1, h)


class OverlayAerialSourceTest(unittest.TestCase):
    """The barrier overlay reads the current local aerial mosaics, not a removed module name."""

    def test_overlay_draws_over_a_covering_mosaic_and_refuses_without_one(self):
        import tempfile
        from pathlib import Path
        from unittest import mock
        from PIL import Image
        import aerial_coverage
        with tempfile.TemporaryDirectory() as tmp:
            tile = Path(tmp) / 'tile.png'
            Image.new('RGB', (4000, 4000), (30, 90, 30)).save(tile)
            mosaic = aerial_coverage.Mosaic(tile, 19, 0, 0)
            png = Path(tmp) / 'out.png'
            with mock.patch('cellmath.bounds', return_value=(1000, 1000, 1003, 1003)), \
                    mock.patch.object(aerial_coverage.Mosaic, 'pixels',
                                      lambda self, pts: {p: (p[0] + .5, p[1] + .5) for p in pts}), \
                    mock.patch.object(aerial_coverage, 'mosaics', return_value=[mosaic]):
                gs.overlay((0, 0), [{'kind': 'fence', 'cells': [(1001, 1001)]}], png)
                self.assertTrue(png.is_file())
            with mock.patch('cellmath.bounds', return_value=(1000, 1000, 1003, 1003)), \
                    mock.patch.object(aerial_coverage, 'mosaics', return_value=[]):
                with self.assertRaises(aerial_coverage.CoverageError):
                    gs.overlay((0, 0), [], Path(tmp) / 'no.png')


if __name__ == '__main__':
    unittest.main()


def _class_meta(cls, **kw):
    meta, plot, roles, house = _strip()
    meta['land_use'] = {'class': cls, 'reason': 'test', 'ref': None}
    meta.update(kw)
    return meta, plot, roles, house


def _row(cls, **frontage):
    import copy
    import land_use as lu
    row = copy.deepcopy(lu.defaults(cls))
    row['frontage'].update(frontage)
    return row


class TestFrontageByClass(unittest.TestCase):
    """One strip per land-use class plus unknown (#254): the class row decides, residential is one row."""

    FENCE = {'type': 'fence', 'height': 2}

    def test_residential_is_the_residential_row(self):
        meta, plot, roles, house = _class_meta('residential')
        a = gs.frontage(meta, plot, roles, house, {'front': {'type': 'fence'}})
        meta2, *_ = _strip()
        b = gs.residential_frontage(meta2, plot, roles, house, {'front': {'type': 'fence'}})
        for k in ('eligible', 'extent', 'boundary', 'opening', 'route', 'door', 'connection'):
            self.assertEqual(a[k], b[k], k)
        self.assertEqual(a['scope']['layer'], 'street')
        self.assertEqual(a['private_surface'], 'grass')

    def test_house_classes_need_no_number_but_a_street_edge(self):
        for cls in ('commercial', 'industrial', 'civic', 'transport', 'parking', 'park'):
            meta, plot, roles, house = _class_meta(cls, number='')
            f = gs.frontage(meta, plot, roles, house, None)
            self.assertTrue(f['eligible'], cls)
            self.assertEqual(f['land_use'], cls)
            self.assertEqual(f['boundary'], [], cls)               # no class ships a fence
            self.assertEqual(f['opening'], [], cls)
            f = gs.frontage(meta, plot, {}, house, None)
            self.assertFalse(f['eligible'], cls)
            self.assertIn('street-facing', f['reason'])

    def test_no_inference_classes_and_unknown_are_never_eligible(self):
        for cls in ('rural', 'natural', 'water', 'unknown'):
            meta, plot, roles, house = _class_meta(cls)
            f = gs.frontage(meta, plot, roles, house, self.CONV_FENCE)
            self.assertFalse(f['eligible'], cls)
            self.assertIn('allows no frontage inference', f['reason'])
            self.assertEqual((f['boundary'], f['opening'], f['route'], f['extent']), ([], [], [], []))

    CONV_FENCE = {'front': {'type': 'fence'}}

    def test_keep_classes_keep_guessed_lawn_paving_classes_do_not(self):
        keep, pave = {}, {}
        for cls in ('park', 'rural', 'natural', 'water', 'unknown', 'residential'):
            meta, plot, roles, house = _class_meta(cls)
            keep[cls] = gs.private_frontage_columns([gs.frontage(meta, plot, roles, house, None)])
        for cls in ('commercial', 'industrial', 'civic', 'transport', 'parking'):
            meta, plot, roles, house = _class_meta(cls)
            pave[cls] = gs.private_frontage_columns([gs.frontage(meta, plot, roles, house, None)])
        self.assertTrue(all(keep.values()), keep)
        self.assertEqual(sum(len(v) for v in pave.values()), 0)

    def test_class_default_fence_builds_labelled_class_and_street_gate_is_reserved(self):
        row = _row('commercial', boundary={**_row('commercial')['frontage']['boundary'], 'front': self.FENCE})
        meta, plot, roles, house = _class_meta('commercial')
        f = gs.frontage(meta, plot, roles, house, None, row=row)
        self.assertEqual(f['scope']['layer'], 'class')
        self.assertEqual(f['boundary'], sorted(roles['front']))
        self.assertEqual(len(f['opening']), gs.OPENING_WIDTH)
        self.assertTrue(set(f['opening']) <= set(roles['front']))
        self.assertEqual(f['route'], [])                           # a street gate is not a door route
        self.assertEqual(gs.role_spec(None, '7', 'front', 'commercial', row)['type'], 'fence')

    def test_same_fence_row_under_unknown_is_refused(self):
        row = _row('unknown', boundary={**_row('unknown')['frontage']['boundary'], 'front': self.FENCE})
        self.assertIsNone(gs.role_spec(None, '7', 'front', 'unknown', row))
        meta, plot, roles, house = _class_meta('unknown')
        f = gs.frontage(meta, plot, roles, house, None, row=row)
        self.assertEqual(f['boundary'], [])
        import land_use as lu
        with self.assertRaises(lu.TableError):                      # and the table refuses to load it
            import copy
            doc = copy.deepcopy(lu.load_table())
            doc = {'classes': list(doc['classes'].values())}
            [r for r in doc['classes'] if r['id'] == 'unknown'][0]['frontage'] = row['frontage']
            lu.validate_table(doc)

    def test_explicit_none_beats_a_class_default(self):
        row = _row('commercial', boundary={**_row('commercial')['frontage']['boundary'], 'front': self.FENCE})
        meta, plot, roles, house = _class_meta('commercial')
        f = gs.frontage(meta, plot, roles, house, {'front': {'type': 'none'}}, row=row)
        self.assertTrue(f['open_frontage'])
        self.assertEqual((f['boundary'], f['opening']), ([], []))
        self.assertEqual(f['scope']['layer'], 'street')

    def test_street_convention_beats_class_default_and_override_beats_both(self):
        row = _row('civic', boundary={**_row('civic')['frontage']['boundary'], 'front': self.FENCE})
        conv = {'front': {'type': 'brick_wall'}, 'overrides': {'7': {'front': {'type': 'hedge'}}}}
        self.assertEqual(gs.role_spec(conv, '7', 'front', 'civic', row)['type'], 'hedge')
        self.assertEqual(gs.role_spec(conv, '8', 'front', 'civic', row)['type'], 'brick_wall')
        self.assertEqual(gs.role_spec({}, '8', 'front', 'civic', row)['type'], 'fence')

    def test_pavement_strip_width_comes_from_the_class(self):
        meta, plot, roles, house = _class_meta('residential')
        f = gs.frontage(meta, plot, roles, house, None)
        self.assertEqual(f['pavement'], sorted({(x, z) for x in range(10) for z in (1, 2)}))
        self.assertEqual(gs.pavement_columns([f]), {tuple(q) for q in f['pavement']})
        wide = _row('residential', pavement=4)
        f = gs.frontage(meta, plot, roles, house, None, row=wide)
        self.assertEqual({z for _x, z in f['pavement']}, {-1, 0, 1, 2})
        self.assertTrue(set(f['pavement']).isdisjoint(plot))       # public strip is outside the plot
        self.assertEqual(gs.forecourt_columns([f]), {tuple(q) for q in f['extent']})


class TestPlotsAreClassified(unittest.TestCase):
    """plots_for gives each plot a land-use class; non-house plots get perimeter edges (#254)."""

    @staticmethod
    def _plots(tags, retail):
        import land_use as lu  # noqa: F401
        from test_land_use import index, sq
        areas = [(sq(0, 0, 60, 60), {'landuse': 'retail'})] if retail else []
        idx = index(areas=areas, buildings=[(sq(20, 20, 24, 24), tags)])
        with mock.patch('osm_footprints.OSMIndex', return_value=idx):
            return gs.plots_for((0, 0, 60, 60), margin=10)

    def test_house_number_inside_retail_land_becomes_commercial(self):
        """Behaviour change (owner-confirmed 2026-11-12): a number alone no longer makes a house residential."""
        tags = {'building': 'yes', 'addr:housenumber': '5', 'addr:street': 'High Street'}
        _o, info, *_ = self._plots(tags, retail=True)
        self.assertEqual({v['land_use']['class'] for v in info.values()}, {'commercial'})
        _o, info, *_ = self._plots(tags, retail=False)
        self.assertEqual({v['land_use']['class'] for v in info.values()}, {'residential'})
        _o, info, *_ = self._plots(dict(tags, building='house'), retail=True)
        self.assertEqual({v['land_use']['class'] for v in info.values()}, {'residential'})   # tag wins

    def test_shop_tagged_building_is_commercial_and_unmapped_yes_is_unknown(self):
        _o, info, *_ = self._plots({'building': 'yes', 'shop': 'bakery'}, retail=False)
        self.assertEqual({v['land_use']['class'] for v in info.values()}, {'commercial'})
        _o, info, *_ = self._plots({'building': 'yes'}, retail=False)
        self.assertEqual({v['land_use']['class'] for v in info.values()}, {'unknown'})

    def test_non_house_edges_to_neighbours_are_perimeter(self):
        from test_land_use import index, sq
        idx = index(buildings=[(sq(10, 20, 14, 24), {'building': 'house', 'addr:housenumber': '1'}),
                               (sq(30, 20, 34, 24), {'building': 'retail'})])
        with mock.patch('osm_footprints.OSMIndex', return_value=idx):
            owner, info, street, idx2 = gs.plots_for((0, 0, 60, 60), margin=10)
        seg = gs.segments(owner, info, street, idx2, (0, 0, 60, 60))
        retail = [i for i, v in info.items() if v['land_use']['class'] == 'commercial'][0]
        house = [i for i, v in info.items() if v['land_use']['class'] == 'residential'][0]
        self.assertIn((retail, 'perimeter'), seg)
        self.assertEqual({r for (i, r) in seg if i == retail}, {'perimeter'})
        self.assertNotIn((house, 'perimeter'), seg)


class TestClassDefaultBoundaryIsLabelled(unittest.TestCase):
    def test_garden_barriers_item_carries_class_layer_and_land_use(self):
        cells = [(x, 3) for x in range(10)]
        info = {1: {'street': 'Test Road', 'number': '', 'centre': (5.0, 12.0), 'foot': (5, 0), 'map_ref': None,
                    'land_use': {'class': 'commercial', 'reason': 'building_tag', 'ref': None}}}
        owner = {q: 1 for q in cells}
        seg = {(1, 'front'): cells}
        row = _row('commercial', boundary={**_row('commercial')['frontage']['boundary'],
                                           'front': {'type': 'fence', 'height': 2}})
        import land_use as lu
        idx = mock.Mock()
        idx.cells.return_value = {}
        with mock.patch.object(gs, 'plots_for', return_value=(owner, info, {}, idx)), \
                mock.patch.object(gs, 'segments', return_value=seg), \
                mock.patch.object(gs, 'load_convention', return_value=None), \
                mock.patch.object(gs, 'hedge_share', return_value=0.0), \
                mock.patch.object(gs, 'straighten', side_effect=lambda c: c), \
                mock.patch.object(lu, 'defaults', return_value=row), \
                mock.patch('ground_sources.aerial_rgb', return_value={}), \
                mock.patch('cellmath.bounds', return_value=(0, 0, 9, 9)), \
                mock.patch.object(gs, 'tree_canopy_columns', return_value=set()):
            out = gs.garden_barriers((0, 0), rgb={})
        (item,) = out
        self.assertEqual(item['scope']['layer'], 'class')
        self.assertEqual(item['scope']['land_use'], 'commercial')
        self.assertEqual(item['provenance']['source'], 'inference')
        self.assertIn('commercial', item['reason'])
        self.assertTrue(set(map(tuple, item['cells'])).isdisjoint(gs.reserved_openings([])))


class TestConventionFenceType(unittest.TestCase):
    """#271: ``type: fence`` is a valid convention type; plank blocks make plank panels."""

    def test_fence_with_plank_block_keeps_block_and_is_one_high(self):
        spec = gs.role_spec({'front': {'type': 'fence', 'block': 'oak_planks'}}, '7', 'front')
        self.assertEqual((spec['block'], spec['height']), ('oak_planks', 1))
        self.assertEqual(bv.barrier_kind(spec['type'], spec['block']), 'plank_fence')

    def test_fence_without_block_is_spruce_fence_two_high(self):
        spec = gs.role_spec({'front': {'type': 'fence'}}, '7', 'front')
        self.assertEqual((spec['block'], spec['height']), ('spruce_fence', 2))
        self.assertEqual(bv.barrier_kind('fence', spec['block']), 'spruce_fence')

    def test_explicit_height_wins_for_plank_panels(self):
        spec = gs.role_spec({'front': {'type': 'fence', 'block': 'birch_planks', 'height': 2}}, '7', 'front')
        self.assertEqual(spec['height'], 2)

    def test_unknown_type_survives_role_spec(self):
        spec = gs.role_spec({'front': {'type': 'picket'}}, '7', 'front')
        self.assertEqual(spec['type'], 'picket')

    def test_a_plan_kind_is_not_filled_from_the_fence_alias(self):
        spec = gs.role_spec({'front': {'type': 'spruce_fence'}}, '7', 'front')
        self.assertEqual((spec['type'], spec['block'], spec['height']), ('spruce_fence', '', 1))


class TestStreetRunConventions(unittest.TestCase):
    """Run-level front/side_front defaults, per-house overrides and vetoes, evidence ids (#267)."""

    FENCE = {'type': 'spruce_fence', 'block': 'oak_planks', 'height': 1}
    PHOTO = {'source': 'photo_read', 'confidence': 'medium', 'evidence_ids': ['sv-1'],
             'unresolved_reason': 'run default'}

    def conv(self):
        return {
            'evidence_ids': ['aer-1', 'sv-1'],
            'front': {**self.FENCE, 'provenance': self.PHOTO},
            'side_front': {**self.FENCE, 'provenance': self.PHOTO},
            'overrides': {
                '42': {'front': {'type': 'none'}},
                '33': {'rear': {'type': 'none'}, 'side_front': {'type': 'none'}},
                '41': {'front': {'type': 'hedge', 'height': 1, 'provenance': {
                    'source': 'aerial', 'confidence': 'low', 'evidence_ids': ['aer-1'],
                    'unresolved_reason': 'shrub strip'}}},
            },
        }

    def test_per_house_front_none_beats_the_run_front(self):
        conv = self.conv()
        self.assertIsNone(gs.role_spec(conv, '42', 'front'))
        self.assertIsNotNone(gs.role_spec(conv, '44', 'front'))

    def test_run_front_applies_to_an_unlisted_house(self):
        spec = gs.role_spec(self.conv(), '99', 'front')
        self.assertEqual((spec['type'], spec['block'], spec['height']), ('spruce_fence', 'oak_planks', 1))
        self.assertEqual(gs.role_spec(self.conv(), '99', 'side_front')['type'], 'spruce_fence')
        self.assertEqual(gs.role_spec(self.conv(), '41', 'front')['type'], 'hedge')

    def test_side_front_veto_is_respected_and_does_not_touch_other_roles(self):
        conv = self.conv()
        self.assertIsNone(gs.role_spec(conv, '33', 'side_front'))
        self.assertIsNotNone(gs.role_spec(conv, '33', 'front'))
        self.assertIsNotNone(gs.role_spec(conv, '35', 'side_front'))

    def garden(self, conv):
        return TestGardenItemProvenance.garden(self, conv, share=0.0)

    def test_run_provenance_and_evidence_reach_the_barrier_record(self):
        items, _ = self.garden(self.conv())
        (item,) = items
        self.assertEqual(item['kind'], 'spruce_fence')
        self.assertEqual(item['block'], 'oak_planks')
        self.assertEqual(item['scope']['layer'], 'street')
        self.assertEqual(item['provenance']['evidence_ids'], ['sv-1'])
        self.assertEqual(item['provenance']['unresolved_reason'], 'run default')
        self.assertEqual(item['provenance']['confidence'], 'medium')

    def test_per_house_provenance_and_evidence_reach_the_barrier_record(self):
        conv = self.conv()
        conv['overrides'] = {'7': conv['overrides']['41']}
        items, _ = self.garden(conv)
        (item,) = items
        self.assertEqual(item['kind'], 'hedge')
        self.assertEqual(item['scope']['layer'], 'property')
        self.assertEqual(item['provenance']['source'], 'aerial')
        self.assertEqual(item['provenance']['evidence_ids'], ['aer-1'])
        self.assertEqual(item['provenance']['unresolved_reason'], 'shrub strip')

    def test_house_front_none_builds_nothing_and_stays_open(self):
        conv = self.conv()
        conv['overrides'] = {'7': conv['overrides']['42']}
        items, report = self.garden(conv)
        self.assertEqual(items, [])
        self.assertTrue(report['frontages'][0]['open_frontage'])

    @staticmethod
    def cited_ids(conv):
        found = set(conv.get('evidence_ids', ()))
        for role in ('front', 'side_front', 'side_back', 'rear'):
            found |= set(((conv.get(role) or {}).get('provenance') or {}).get('evidence_ids', ()))
        for over in (conv.get('overrides') or {}).values():
            for spec in over.values():
                found |= set(((spec or {}).get('provenance') or {}).get('evidence_ids', ()))
        return found

    def test_every_cited_evidence_id_resolves_in_a_manifest(self):
        import json
        import tempfile
        from pathlib import Path
        import ref_manifest
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'manifest.jsonl'
            path.write_text('\n'.join(json.dumps({'id': i}) for i in ('aer-1', 'sv-1')) + '\n')
            known = {r['id'] for r in ref_manifest.load_manifest(path)}
            self.assertEqual(self.cited_ids(self.conv()) - known, set())
            bad = self.conv()
            bad['overrides']['42']['front']['provenance'] = {'evidence_ids': ['missing-1']}
            self.assertEqual(self.cited_ids(bad) - known, {'missing-1'})


class TestEdgeSpans(unittest.TestCase):
    """One plot edge that changes boundary kind along its length (#668)."""
    WALL = {'type': 'brick_wall', 'block': 'stone_brick_wall', 'height': 2}
    FENCE = {'type': 'fence', 'block': 'oak_planks', 'height': 2}

    @staticmethod
    def span(spec, *line, frame=None):
        out = {**spec, 'line': [list(q) for q in line]}
        if frame:
            out['provenance'] = {'source': 'photo_read', 'confidence': 'medium', 'evidence_ids': [frame]}
        return out

    @staticmethod
    def conv(*spans, role='front'):
        return {'overrides': {'7': {role: {'spans': list(spans)}}}}

    def garden(self, conv, edge, plot=None, role='front', house=((10, 8), (11, 8)), neighbour=None,
               extra=None):
        """Plan plot 1 (number 7), whose ``role`` edge is ``edge``; ``neighbour`` adds plot 2's cells.

        ``extra`` maps further roles of plot 1 to their edges.
        """
        plot = plot or {(x, z) for x in range(21) for z in range(10)}
        owner = {q: 1 for q in plot}
        info = {1: _class_meta('residential', number='7', centre=(10, 8), foot=(10, -3))[0]}
        seg = {(1, role): list(edge), **{(1, r): list(cells) for r, cells in (extra or {}).items()}}
        if neighbour:
            owner.update({q: 2 for q in neighbour})
            info[2] = _class_meta('residential', number='9', centre=(10, 14), foot=(10, 20))[0]
            seg[(2, role)] = list(neighbour)
        idx = mock.Mock()
        idx.cells.return_value = {q: 1 for q in house}
        report = {}
        with mock.patch.object(gs, 'plots_for', return_value=(owner, info, {}, idx)), \
                mock.patch.object(gs, 'segments', return_value=seg), \
                mock.patch.object(gs, 'load_convention', return_value=conv), \
                mock.patch.object(gs, 'load_district', return_value=None), \
                mock.patch.object(gs, 'hedge_share', return_value=0.0), \
                mock.patch.object(gs, 'tree_canopy_columns', return_value=set()), \
                mock.patch.object(gs, 'raised_columns', return_value=None), \
                mock.patch.object(gs, 'landed_approaches', return_value=[]):
            return gs.garden_barriers((0, 0), rgb={}, report=report), report

    @staticmethod
    def cols(item):
        return {tuple(q) for q in item['cells']}

    def test_wall_then_fence_on_one_edge(self):
        edge = [(x, 0) for x in range(21)]
        items, report = self.garden(self.conv(
            self.span(self.WALL, (0, 0), (9, 0), frame='f1'), self.span(self.FENCE, (10, 0), (20, 0), frame='f2')), edge)
        wall, fence = items
        self.assertEqual((wall['kind'], wall['block'], wall['height']), ('brick_wall', 'stone_brick_wall', 2))
        self.assertEqual((fence['kind'], fence['block'], fence['height']), ('plank_fence', 'oak_planks', 2))
        (frontage,) = report['frontages']
        opening = {tuple(q) for q in frontage['opening']}
        self.assertEqual(len(opening), gs.OPENING_WIDTH)          # no recorded gap: the entrance is still cut
        self.assertEqual(self.cols(wall), {(x, 0) for x in range(10)} - opening)
        self.assertEqual(self.cols(fence), {(x, 0) for x in range(10, 21)} - opening)
        self.assertNotEqual(wall['id'], fence['id'])
        self.assertEqual([i['provenance']['evidence_ids'] for i in items], [['f1'], ['f2']])
        row = report['frontage_coverage']['frontages'][0]
        self.assertEqual((row['source'], row['read_frames'], row['unchecked']), ('convention', ['f1', 'f2'], False))
        self.assertEqual([(s['type'], s['cells'], s['read_frames']) for s in row['mixed_edges'][0]['spans']],
                         [('brick_wall', 10, ['f1']), ('fence', 11, ['f2'])])

    def test_open_span_between_built_spans_is_the_entrance(self):
        edge = [(x, 0) for x in range(21)]
        items, report = self.garden(self.conv(
            self.span(self.WALL, (0, 0), (12, 0)), self.span({'type': 'none'}, (13, 0), (15, 0)),
            self.span(self.FENCE, (16, 0), (20, 0))), edge)
        self.assertEqual([self.cols(i) for i in items], [{(x, 0) for x in range(13)}, {(x, 0) for x in range(16, 21)}])
        (frontage,) = report['frontages']
        self.assertFalse(frontage['open_frontage'])
        self.assertEqual(frontage['opening'], [])                 # the wall is not cut beside a recorded gap
        self.assertIn(tuple(frontage['connection']['endpoints'][1]), {(13, 0), (14, 0), (15, 0)})

    def test_unreachable_open_span_leaves_the_normal_entrance(self):
        house = {(x, z) for x in range(21) for z in range(3, 9)}      # fills the plot side to side
        meta = _class_meta('residential', number='7', centre=(12, 6), foot=(12, -3))[0]
        front = [(x, 0) for x in range(21)] + [(x, 9) for x in range(21)]
        conv = self.conv(self.span(self.WALL, (0, 0), (20, 0)), self.span({'type': 'none'}, (0, 9), (20, 9)))
        out = gs.frontage(meta, {(x, z) for x in range(21) for z in range(10)} - house, {'front': front}, house, conv,
                          door=(12, 3))
        self.assertEqual(out['connection']['endpoints'][1], [12, 0])
        self.assertEqual(len(out['opening']), gs.OPENING_WIDTH)

    def test_corner_plot_front_covers_two_streets(self):
        edge = [(0, z) for z in range(9, 0, -1)] + [(x, 0) for x in range(21)]
        items, report = self.garden(self.conv(
            self.span(self.WALL, (0, 9), (0, 0)), self.span({'type': 'none'}, (1, 0), (20, 0))), edge)
        (wall,) = items
        self.assertEqual(self.cols(wall), {(0, z) for z in range(10)})
        self.assertEqual(report['frontages'][0]['boundary'], sorted(self.cols(wall)))

    def test_one_span_line_may_turn_the_corner(self):
        edge = [(0, z) for z in range(9, 0, -1)] + [(x, 0) for x in range(21)]
        items, _ = self.garden(self.conv(
            self.span(self.WALL, (0, 9), (0, 0), (6, 0)), self.span({'type': 'none'}, (7, 0), (20, 0))), edge)
        self.assertEqual(self.cols(items[0]), {(0, z) for z in range(10)} | {(x, 0) for x in range(7)})

    def test_uncovered_columns_are_reported_and_never_filled(self):
        import contextlib
        import io
        edge = [(x, 0) for x in range(21)]
        items, report = self.garden(self.conv(self.span(self.WALL, (0, 0), (5, 0), frame='f1')), edge)
        last = 5 + gs.SPAN_REACH
        self.assertLessEqual(self.cols(items[0]), {(x, 0) for x in range(last + 1)})
        row = report['frontage_coverage']['frontages'][0]
        self.assertEqual(row['mixed_edges'][0]['uncovered'], [[x, 0] for x in range(last + 1, 21)])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            gs.print_frontage_coverage(report['frontage_coverage'])
        self.assertIn('front span 1: brick_wall, 9 columns; read=f1', out.getvalue())
        self.assertIn('partly read', out.getvalue())
        self.assertIn(f'front: no span covers {20 - last} columns; nothing planned there', out.getvalue())

    def test_edge_that_moved_a_little_keeps_its_spans(self):
        spans = [self.span(self.WALL, (0, 0), (9, 0)), self.span(self.FENCE, (10, 0), (20, 0))]
        for z in (-2, 2):
            self.assertEqual([gs.span_at((x, z), spans) for x in (0, 9, 10, 20)], [0, 0, 1, 1])
        self.assertIsNone(gs.span_at((5, gs.SPAN_REACH + 1), spans))

    def test_spans_meet_edge_to_edge_on_stepped_edges_of_every_role(self):
        for role in ('front', 'side_front', 'side_back', 'rear'):
            for slope in ((10,) if role == 'front' else (1, 2, 3, 10)):      # a front's entrance may fall on the seam
                for first, second in ((self.WALL, self.FENCE), (self.FENCE, self.WALL), (self.FENCE, self.FENCE)):
                    with self.subTest(role=role, slope=slope, first=first['type'], second=second['type']):
                        edge = [(x, x // slope) for x in range(21)]
                        plot = {(x, z) for x in range(21) for z in range(x // slope, 30)}
                        items, _ = self.garden(self.conv(
                            self.span(first, edge[0], edge[9]), self.span(second, edge[10], edge[20]), role=role),
                            edge, plot=plot, role=role, house=((2, 25),))
                        a, b = map(self.cols, items)
                        self.assertFalse(a & b)
                        self.assertTrue(any((x + dx, z + dz) in b for x, z in a for dx, dz in gs.cellmath.N4))

    def test_nothing_closes_an_open_or_uncovered_stretch(self):
        """A step in the edge beside a gap must not get a closer chain one row inside the plot."""
        edge = [(x, 0) for x in range(9)] + [(x, 1) for x in range(9, 21)]
        plot = {(x, z) for x in range(21) for z in range(12) if z or x < 9}
        none = {'type': 'none'}
        for role in ('front', 'side_front'):
            for second in (self.WALL, self.FENCE):
                items, _ = self.garden(self.conv(
                    self.span(self.WALL, (0, 0), (5, 0)), self.span(none, (6, 0), (8, 0)),
                    self.span(second, (9, 1), (13, 1)), self.span(none, (14, 1), (15, 1)),
                    self.span(second, (16, 1), (20, 1)), role=role), edge, plot=plot, role=role, house=((14, 8), (15, 8)))
                built = set().union(*map(self.cols, items))
                self.assertFalse({q for q in built if 6 <= q[0] <= 8 or 14 <= q[0] <= 15}, (role, second['type']))
        edge = [(x, 0) for x in range(12)] + [(x, 1) for x in range(12, 31)]
        plot = {(x, z) for x in range(31) for z in range(12) if z or x < 12}
        items, _ = self.garden(self.conv(
            self.span(self.WALL, (0, 0), (5, 0)), self.span(self.FENCE, (15, 1), (30, 1))), edge, plot=plot)
        self.assertFalse({q for q in set().union(*map(self.cols, items)) if 9 <= q[0] <= 11})

    def test_way_to_a_recorded_gap_never_cuts_the_wall_beside_it(self):
        front = [(x, 0) for x in range(21)]
        spans = (self.span(self.WALL, (0, 0), (15, 0)), self.span({'type': 'none'}, (16, 0), (18, 0)),
                 self.span(self.FENCE, (19, 0), (20, 0)))
        for depth in (2, 3, 4):                                    # shallow front gardens, drive off to one side
            house = {(x, z) for x in range(1, 9) for z in range(depth, 9)}
            plot = {(x, z) for x in range(21) for z in range(10)} - house
            items, report = self.garden(self.conv(*spans), front, plot=plot, house=tuple(house))
            (frontage,) = report['frontages']
            self.assertEqual([self.cols(i) for i in items], [{(x, 0) for x in range(16)}, {(19, 0), (20, 0)}], depth)
            route = [tuple(q) for q in frontage['route']]
            self.assertIn(route[-1], {(16, 0), (17, 0), (18, 0)})
            self.assertTrue(all(abs(a[0] - b[0]) + abs(a[1] - b[1]) == 1 for a, b in zip(route, route[1:])))
            self.assertFalse(house & set(route))

    def test_ground_and_decor_read_the_same_route_and_boundary(self):
        front = [(x, x // 4) for x in range(21)]
        house = {(x, z) for x in range(1, 9) for z in range(7, 11)}
        plot = {(x, z) for x in range(21) for z in range(x // 4, 14)} - house
        conv = self.conv(self.span(self.WALL, front[0], front[15]), self.span({'type': 'none'}, front[16], front[20]))
        meta = _class_meta('residential', number='7', centre=(5, 9), foot=(5, -3))[0]
        ground = gs.frontage(meta, plot, {'front': front}, house, conv)
        decor = gs.frontage(meta, plot, {'front': front}, house, conv, boundary_cells=[(0, 0)])
        for key in ('route', 'boundary', 'opening', 'open_frontage'):
            self.assertEqual(ground[key], decor[key], key)

    def test_one_wide_gap_is_reserved_so_no_later_join_fills_it(self):
        edge = [(x, 0) for x in range(21)]
        none = {'type': 'none'}
        for role in ('front', 'side_front'):
            items, report = self.garden(self.conv(
                self.span(self.WALL, (0, 0), (5, 0)), self.span(none, (6, 0), (6, 0)), self.span(self.WALL, (7, 0), (13, 0)),
                self.span(none, (14, 0), (15, 0)), self.span(self.WALL, (16, 0), (20, 0)), role=role), edge, role=role)
            self.assertLessEqual({(6, 0), (14, 0), (15, 0)}, set(report['openings']), role)
            self.assertFalse(set().union(*map(self.cols, items)) & {(6, 0), (14, 0), (15, 0)})
        _, report = self.garden(self.conv(self.span(self.WALL, (0, 0), (5, 0))), edge)
        self.assertIn((15, 0), report['openings'])

    def test_one_wide_gap_at_a_step_stays_open(self):
        edge = [(x, 0) for x in range(6)] + [(x, 1) for x in range(6, 21)]
        plot = {(x, z) for x in range(21) for z in range(12) if z or x < 6}
        for spec in (self.WALL, self.FENCE):
            for role in ('front', 'side_front', 'rear'):
                items, _ = self.garden(self.conv(
                    self.span(spec, (0, 0), (5, 0)), self.span({'type': 'none'}, (6, 1), (6, 1)),
                    self.span(spec, (7, 1), (20, 1)), role=role), edge, plot=plot, role=role, house=((6, 8), (7, 8)))
                built = set().union(*map(self.cols, items))
                self.assertFalse({q for q in built if q[0] == 6}, (spec['type'], role))

    def test_open_span_never_drops_a_neighbours_own_boundary(self):
        edge = [(x, 9 + x // 5) for x in range(30)]
        beyond = [(x, z + 1) for x, z in edge]
        plot = {(x, v) for x, z in edge for v in range(z + 1)}
        for spec in (self.WALL, self.FENCE):
            conv = self.conv(self.span(self.WALL, edge[0], edge[7]), self.span({'type': 'none'}, edge[8], edge[29]), role='rear')
            conv['overrides']['9'] = {'rear': dict(spec)}
            items, report = self.garden(conv, edge, plot=plot, role='rear', neighbour=beyond)
            theirs = next(i for i in items if i['scope']['property'] == '9')
            kept = dplan.reserve_openings(items, set(report['openings']))['items']
            after = next(i for i in kept if i['scope']['property'] == '9')
            self.assertEqual(self.cols(after), self.cols(theirs), spec['type'])

    def test_gap_in_the_next_cell_cuts_no_entrance_here(self):
        end = gs.cellmath.bounds((0, 0))[2]                       # the front runs on across this border
        left = end - 12
        plot = {(x, z) for x in range(left, end + 9) for z in range(10)}
        house = ((end - 2, 8), (end - 1, 8))
        spans = (self.span(self.WALL, (left, 0), (end, 0)), self.span({'type': 'none'}, (end + 1, 0), (end + 3, 0)),
                 self.span(self.FENCE, (end + 4, 0), (end + 8, 0)))
        wall = {(x, 0) for x in range(left, end + 1)}
        whole, report = self.garden(self.conv(*spans), [(x, 0) for x in range(left, end + 9)], plot=plot, house=house)
        self.assertEqual(self.cols(whole[0]), wall)
        self.assertEqual(tuple(report['frontages'][0]['route'][-1]), (end + 1, 0))
        clipped, report = self.garden(self.conv(*spans), sorted(wall), plot=plot, house=house)
        self.assertEqual(self.cols(clipped[0]), wall)
        self.assertEqual((report['frontages'][0]['route'], report['frontages'][0]['opening']), ([], []))
        self.assertIn('past the cell border', report['frontages'][0]['connection']['reason'])

    def test_open_span_that_misses_the_front_keeps_the_entrance_and_is_reported(self):
        import contextlib
        import io
        edge = [(x, 40) for x in range(40, 61)]
        plot = {(x, z) for x in range(40, 61) for z in range(40, 50)}
        for gap in (((48, 34), (50, 34)), ((48, 41), (50, 41))):          # rows off; one off and lost to the wall
            items, report = self.garden(self.conv(
                self.span(self.WALL, (40, 40), (60, 40)), self.span({'type': 'none'}, *gap)), edge, plot=plot,
                house=((50, 48), (51, 48)))
            (frontage,) = report['frontages']
            self.assertEqual(len(frontage['opening']), gs.OPENING_WIDTH, gap)
            self.assertTrue(frontage['route'], gap)
            self.assertNotIn('cell border', frontage['connection']['reason'])
            self.assertEqual(self.cols(items[0]), set(edge) - {tuple(q) for q in frontage['opening']})
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                gs.print_frontage_coverage(report['frontage_coverage'])
            self.assertIn('front span 2: none, matches no column in this cell', out.getvalue())

    def test_shared_corner_column_stays_with_the_edge_that_builds_it(self):
        front, side = [(x, 0) for x in range(21)], [(20, z) for z in range(8)]
        none = {'type': 'none'}
        for spec in (self.WALL, self.FENCE):
            open_front = self.conv(self.span(self.WALL, (0, 0), (12, 0)), self.span(none, (13, 0), (20, 0)))
            open_front['overrides']['7']['side_front'] = dict(spec)
            open_side = self.conv(self.span(none, (20, 0), (20, 3)), self.span(self.WALL, (20, 4), (20, 7)), role='side_front')
            open_side['overrides']['7']['front'] = dict(spec)
            for conv, role in ((open_front, 'side_front'), (open_side, 'front')):
                items, report = self.garden(conv, front, extra={'side_front': side})
                kept = dplan.reserve_openings(items, set(report['openings']))['items']
                before, after = (next(i for i in found if i['boundary_role'] == role) for found in (items, kept))
                self.assertIn((20, 0), self.cols(before), (spec['type'], role))
                self.assertEqual(self.cols(after), self.cols(before), (spec['type'], role))
                self.assertIn((15, 0) if role == 'side_front' else (20, 2), report['openings'])

    def test_route_takes_the_nearest_gap_even_round_a_bend(self):
        edge = [(x, 0) for x in range(31)] + [(30, z) for z in range(1, 12)]
        house = {(x, z) for x in range(1, 9) for z in range(2, 9)}
        plot = {(x, z) for x in range(31) for z in range(12)} - house
        none = {'type': 'none'}
        _, report = self.garden(self.conv(
            self.span(self.WALL, (0, 0), (15, 0)), self.span(none, (16, 0), (18, 0)), self.span(self.WALL, (19, 0), (30, 0)),
            self.span(none, (30, 1), (30, 3)), self.span(self.WALL, (30, 4), (30, 11))), edge, plot=plot, house=tuple(house))
        self.assertEqual(tuple(report['frontages'][0]['route'][-1]), (16, 0))

    def test_side_edge_spans_reach_the_coverage_report(self):
        import contextlib
        import io
        _, report = self.garden(self.conv(self.span(self.WALL, (0, 0), (5, 0), frame='s1'), role='side_front'),
                                [(x, 0) for x in range(21)], role='side_front')
        row = report['frontage_coverage']['frontages'][0]
        self.assertTrue(row['unchecked'])                         # the front itself is still unread
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            gs.print_frontage_coverage(report['frontage_coverage'])
        self.assertIn('side_front span 1: brick_wall, 9 columns; read=s1', out.getvalue())
        self.assertIn('side_front: no span covers 12 columns', out.getvalue())

    def test_file_without_spans_reports_and_plans_as_before(self):
        edge = [(x, 0) for x in range(21)]
        items, report = self.garden({'overrides': {'7': {'side_front': {**self.FENCE, 'depth': 1}}}}, edge, role='side_front')
        (item,), (row,) = items, report['segments']
        self.assertEqual((item['id'], sorted(item['scope'])),
                         ('garden-1-side_front', ['land_use', 'layer', 'property', 'street']))
        self.assertEqual(sorted(row), ['boundary_source', 'cells', 'hedge_share', 'number', 'plot', 'read_frames',
                                       'role', 'source', 'street', 'type'])
        self.assertEqual(row['cells'], len(self.cols(item)))      # counted after the depth cut
        self.assertNotIn('mixed_edges', report['frontage_coverage']['frontages'][0])

    def test_neighbour_skips_only_the_shared_columns_a_span_builds(self):
        edge, beyond = [(x, 9) for x in range(21)], [(x, 10) for x in range(21)]
        conv = self.conv(self.span(self.WALL, (0, 9), (9, 9)), self.span({'type': 'none'}, (10, 9), (20, 9)), role='rear')
        conv['overrides']['9'] = {'rear': dict(self.FENCE)}
        items, _ = self.garden(conv, edge, role='rear', neighbour=beyond)
        mine, theirs = items
        self.assertEqual(self.cols(mine), {(x, 9) for x in range(10)})
        self.assertEqual(self.cols(theirs), {(x, 10) for x in range(10, 21)})

    def test_all_open_spans_are_an_open_frontage(self):
        edge = [(x, 0) for x in range(21)]
        items, report = self.garden(self.conv(self.span({'type': 'none'}, (0, 0), (20, 0))), edge)
        self.assertEqual(items, [])
        self.assertTrue(report['frontages'][0]['open_frontage'])

    def test_malformed_spans_are_refused(self):
        good = self.span(self.WALL, (0, 0), (5, 0))
        for role, message in [
                ({'spans': []}, 'nonempty list'),
                ({'type': 'fence', 'spans': [good]}, 'not both'),
                ({'spans': [{**good, 'line': [[0, 0]]}]}, 'two or more'),
                ({'spans': [{**good, 'line': [[0, 0], [1, 'x']]}]}, 'two or more'),
                ({'spans': [{'line': good['line']}]}, 'type is required')]:
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                gs.role_spans({'overrides': {'7': {'front': role}}}, '7', 'front')
        with self.assertRaisesRegex(ValueError, 'need a house number'):
            gs.role_spans({'front': {'spans': [good]}}, '7', 'front')


class TestOutwardFacings(unittest.TestCase):
    """#272: plank panels face out (street / public side), with a labelled fallback."""

    @staticmethod
    def _plot(x0, x1, z0, z1, pid, owner):
        for x in range(x0, x1 + 1):
            for z in range(z0, z1 + 1):
                owner[(x, z)] = pid

    def test_straight_front_run_faces_the_street(self):
        owner = {}
        self._plot(0, 9, 0, 9, 1, owner)          # street is z < 0 (north)
        face, why = gs.outward_facings([(x, 0) for x in range(2, 8)], 1, 'front', owner, (4.5, 4.5))
        self.assertEqual(set(face.values()), {'north'})
        self.assertEqual(set(why.values()), {'street'})

    def test_front_run_on_street_to_the_east_faces_east(self):
        owner = {}
        self._plot(0, 9, 0, 9, 1, owner)
        face, _ = gs.outward_facings([(9, z) for z in range(2, 8)], 1, 'front', owner, (4.5, 4.5))
        self.assertEqual(set(face.values()), {'east'})

    def test_corner_plot_faces_each_street_and_the_corner_picks_one_public_side(self):
        owner = {}
        self._plot(0, 9, 0, 9, 1, owner)          # streets: north (z<0) and east (x>9)
        front, _ = gs.outward_facings([(x, 0) for x in range(1, 8)], 1, 'front', owner, (4.5, 4.5))
        side, why = gs.outward_facings([(9, z) for z in range(1, 8)], 1, 'side_front', owner, (4.5, 4.5))
        self.assertEqual(set(front.values()), {'north'})
        self.assertEqual(set(side.values()), {'east'})
        self.assertEqual(set(why.values()), {'street'})
        corner, _ = gs.outward_facings([(9, 0)], 1, 'front', owner, (4.5, 4.5))
        self.assertIn(corner['9,0'], ('north', 'east'))       # both public; deterministic pick
        again, _ = gs.outward_facings([(9, 0)], 1, 'front', owner, (4.5, 4.5))
        self.assertEqual(corner, again)

    def test_side_boundary_beside_a_public_path_faces_the_path(self):
        owner = {}
        self._plot(0, 9, 0, 9, 1, owner)          # unowned alley to the west (x<0)
        face, why = gs.outward_facings([(0, z) for z in range(2, 8)], 1, 'side_back', owner, (4.5, 4.5))
        self.assertEqual(set(face.values()), {'west'})
        self.assertEqual(set(why.values()), {'public'})

    def test_private_private_fallback_faces_away_from_the_fence_owner_and_is_labelled(self):
        owner = {}
        self._plot(0, 9, 0, 9, 1, owner)
        self._plot(10, 19, 0, 9, 2, owner)        # neighbour on the east
        face, why = gs.outward_facings([(9, z) for z in range(2, 8)], 1, 'side_back', owner, (4.5, 4.5))
        self.assertEqual(set(face.values()), {'east'})
        self.assertTrue(all(w.startswith('fallback: private-private') for w in why.values()))

    def test_column_just_outside_the_plot_faces_away_from_it(self):
        owner = {}
        self._plot(0, 9, 0, 9, 1, owner)
        face, _ = gs.outward_facings([(4, -1)], 1, 'front', owner, (4.5, 4.5))
        self.assertEqual(face['4,-1'], 'north')


class TestFacingIsOutwardNotInward(unittest.TestCase):
    def test_facing_points_to_the_unowned_side_never_into_the_plot(self):
        owner = {(x, z): 1 for x in range(10) for z in range(10)}
        dirs = gs.cellmath.FACING
        runs = {'front': [(x, 0) for x in range(1, 9)],        # street north
                'rear': [(x, 9) for x in range(1, 9)],         # open land south
                'side_back': [(0, z) for z in range(1, 9)]}    # path west
        for role, cols in runs.items():
            face, _ = gs.outward_facings(cols, 1, role, owner, (4.5, 4.5))
            for key, d in face.items():
                x, z = map(int, key.split(','))
                dx, dz = dirs[d]
                self.assertNotEqual(owner.get((x + dx, z + dz)), 1, (role, key, d))   # across = outside
                self.assertEqual(owner.get((x - dx, z - dz)), 1, (role, key, d))      # back = garden


class TestPanelRuns(unittest.TestCase):
    """#273: one facing per panel run, continuous run at diagonal steps, closers kept off road/owned."""

    @staticmethod
    def _setup(dx, dz, n=24):
        """Plot below the boundary line (z grows with x by dz/dx); street above it. Boundary = line4."""
        cols = gs.line4((0, 0), (dx * n, dz * n))
        line = {}
        for x, z in cols:
            line[x] = min(line.get(x, z), z)
        owner, street = {}, {}
        for x in range(-2, dx * n + 3):
            for z in range(-n * dz - 6, n * dz + 8):
                edge = min((zz for xx, zz in cols if xx == x), default=None)
                if edge is None:
                    continue
                if z >= edge:
                    owner[(x, z)] = 1
                elif z >= edge - 2:
                    street[(x, z)] = True
        return cols, owner, street

    def _run(self, dx, dz):
        cols, owner, street = self._setup(dx, dz)
        centre = (dx * 12, dz * 12 + 20)
        return cols, owner, street, gs.panel_runs(cols, 1, 'front', owner, street, centre)

    def test_constant_facing_pointing_away_from_the_plot(self):
        for dx, dz in ((2, 1), (1, 1), (3, 1), (1, 0)):
            _, owner, _, r = self._run(dx, dz)
            faces = {k: f for k, f in r['facing'].items() if k not in r['cross']}   # cross closers excepted
            self.assertEqual(len(set(faces.values())), 1, (dx, dz))
            d = gs.cellmath.FACING[next(iter(faces.values()))]
            for key in faces:
                x, z = map(int, key.split(','))
                self.assertEqual(owner.get((x - d[0], z - d[1])), 1, (dx, dz, key))   # back is the garden

    def test_dominant_axis_of_the_outward_direction(self):
        for dx, dz, want in ((2, 1, 'north'), (3, 1, 'north'), (1, 0, 'north')):
            r = self._run(dx, dz)[3]
            self.assertEqual({f for k, f in r['facing'].items() if k not in r['cross']}, {want}, (dx, dz))

    def test_no_gap_between_consecutive_columns(self):
        for dx, dz in ((2, 1), (1, 1), (3, 1), (1, 0)):
            r = self._run(dx, dz)[3]
            cells = set(map(tuple, r['cells']))
            seen, stack = set(), [min(cells)]
            while stack:                                # face-to-face connectivity only
                q = stack.pop()
                if q in seen:
                    continue
                seen.add(q)
                stack += [(q[0] + a, q[1] + b) for a, b in ((1, 0), (-1, 0), (0, 1), (0, -1))
                          if (q[0] + a, q[1] + b) in cells]
            self.assertEqual(seen, cells, (dx, dz))

    @staticmethod
    def _boards(r):
        """Back-board rectangles in 16ths, ``[(x0, z0, x1, z1)]``, 3/16 flush with the edge opposite the facing."""
        out = []
        for key, f in r['facing'].items():
            x, z = map(int, key.split(','))
            x0, z0 = x * 16, z * 16
            box = {'north': (x0, z0 + 13, x0 + 16, z0 + 16), 'south': (x0, z0, x0 + 16, z0 + 3),
                   'west': (x0 + 13, z0, x0 + 16, z0 + 16), 'east': (x0, z0, x0 + 3, z0 + 16)}[f]
            out.append(box)
        return out

    @staticmethod
    def _joined(boxes):
        """True when the boards form one piece (touching along an edge of positive length counts)."""
        def touch(a, b):
            ox = min(a[2], b[2]) - max(a[0], b[0])
            oz = min(a[3], b[3]) - max(a[1], b[1])
            return (ox >= 0 and oz > 0) or (oz >= 0 and ox > 0)
        seen, stack = {0}, [0]
        while stack:
            i = stack.pop()
            for j in range(len(boxes)):
                if j not in seen and touch(boxes[i], boxes[j]):
                    seen.add(j)
                    stack.append(j)
        return len(seen) == len(boxes)

    def test_closers_never_on_street_or_other_owned_columns(self):
        for dx, dz in ((2, 1), (1, 1)):
            cols, owner, street, r = self._run(dx, dz)
            owner[(0, -1)] = 2
            r = gs.panel_runs(cols, 1, 'front', owner, street, (dx * 12, dz * 12 + 20))
            for q in map(tuple, r['closers']):
                self.assertNotIn(q, street)
                self.assertIn(owner.get(q), (None, 1))
            self.assertNotIn((0, -1), set(map(tuple, r['cells'])))

    def test_closers_are_thin_cross_shelves_never_solid_planks(self):
        for dx, dz in ((2, 1), (1, 1), (3, 1)):
            r = self._run(dx, dz)[3]
            self.assertTrue(r['closers'], (dx, dz))
            run = set(r['facing'].values()) - set(r['cross'].values())
            self.assertEqual(len(run), 1, (dx, dz))                   # one facing for the real shelves
            d = gs.cellmath.FACING[next(iter(run))]
            for key in map(lambda q: f'{q[0]},{q[1]}', r['closers']):
                self.assertIn(key, r['facing'])                       # every cell carries a shelf facing
                f = gs.cellmath.FACING[r['cross'][key]]
                self.assertEqual(f[0] * d[0] + f[1] * d[1], 0, (dx, dz, key))   # perpendicular

    def test_boards_join_into_one_unbroken_line(self):
        for dx, dz in ((2, 1), (1, 1), (3, 1), (1, 0)):             # 27, 45 degrees, 18 degrees, flat
            r = self._run(dx, dz)[3]
            self.assertTrue(self._joined(self._boards(r)), (dx, dz))

    def test_corner_touching_run_gets_a_closer_off_the_street(self):
        cols = [(x, x) for x in range(8)]                          # pure 45 degrees, 8-connected
        owner = {(x, z): 1 for x in range(8) for z in range(8) if z >= x}
        street = {(x, z): True for x in range(8) for z in range(8) if z < x}
        r = gs.panel_runs(cols, 1, 'front', owner, street, (2.0, 6.0))
        run = set(r['facing'].values()) - set(r['cross'].values())
        self.assertEqual(len(run), 1)
        for q in map(tuple, r['closers']):
            self.assertNotIn(q, street)
        self.assertEqual(len(r['closers']), 7)
        self.assertTrue(self._joined(self._boards(r)))

    # --- #276: straight runs, one closer per step -------------------------------------------------

    @staticmethod
    def _edge(rows, flip=False):
        """Plot below a jagged pixel edge (``rows[x]`` = first owned row at column x, mirrored when ``flip``).

        The run is the straightened edge, as in ``garden_barriers``; owner and street follow that run
        (land from its row down, three rows of street above it).
        """
        rows = list(rows)[::-1] if flip else list(rows)
        n = len(rows)
        cols = gs.straighten([(x, rows[x]) for x in range(n)])
        top = {}
        for x, z in cols:
            top[x] = min(top.get(x, z), z)
        owner = {(x, z): 1 for x in range(n) for z in range(top[x], max(top.values()) + 4)}
        street = {(x, z): True for x in range(n) for z in range(top[x] - 3, top[x])}
        return cols, owner, street

    def _steps(self, r):
        """Row of each column of the run's real shelves, and the jog columns (rows differ between neighbours)."""
        cells = set(map(tuple, r['cells']))
        real = {q for q in cells if f'{q[0]},{q[1]}' not in r['cross']}
        rows = {}
        for x, z in real:
            rows.setdefault(x, set()).add(z)
        return cells, real, rows

    def test_jagged_near_axis_edge_becomes_a_straight_run(self):
        rows = [x // 2 for x in range(24)]                       # one-row step every 2 columns
        for flip in (False, True):
            cols, owner, street = self._edge(rows, flip)
            r = gs.panel_runs(cols, 1, 'front', owner, street, (12, 30))
            cells, real, byx = self._steps(r)
            jogs = sum(1 for x in sorted(byx)[1:] if byx[x] != byx[x - 1] or len(byx[x]) > 1)
            self.assertLessEqual(jogs, len(rows) // 4 + 1, flip)
            self.assertLess(len(r['closers']), len(gs.straighten([(x, rows[x]) for x in range(24)])) // 2, flip)
            self.assertTrue(self._joined(self._boards(r)), flip)
            self.assertEqual(len({r['facing'][f'{q[0]},{q[1]}'] for q in real}), 1, flip)
            for q in cells:
                self.assertNotIn(q, street)
                self.assertIn(owner.get(q), (None, 1))

    def test_fitted_run_stays_within_one_column_of_the_boundary(self):
        rows = [x // 2 for x in range(24)]
        cols, owner, street = self._edge(rows)
        r = gs.panel_runs(cols, 1, 'front', owner, street, (12, 30))
        top = {}
        for x, z in cols:
            top[x] = min(top.get(x, z), z)
        for x, z in map(tuple, r['cells']):
            if f'{x},{z}' not in r['cross']:                      # jog columns hold closers down the step
                self.assertTrue(0 <= z - top[x] <= 1, (x, z))      # inside, never on the street side

    def test_pixel_noise_within_tolerance_does_not_step(self):
        rows = [5 + (x % 2) for x in range(20)]                  # zigzag by one row every column
        cols, owner, street = self._edge(rows)
        r = gs.panel_runs(cols, 1, 'front', owner, street, (10, 20))
        self.assertEqual({z for _, z in map(tuple, r['cells'])}, {6})
        self.assertEqual(r['closers'], [])

    def test_steps_once_the_line_drifts_two_columns(self):
        rows = [x // 8 for x in range(32)]                       # gentle slope: 0,0..1..2..3
        cols, owner, street = self._edge(rows)
        r = gs.panel_runs(cols, 1, 'front', owner, street, (16, 20))
        cells, real, byx = self._steps(r)
        self.assertTrue(self._joined(self._boards(r)))
        self.assertGreater(len({z for _, z in cells}), 1)         # it does step eventually
        self.assertLessEqual(len(r['closers']), 3)

    def test_one_closer_per_row_step(self):
        for rows in ([x // 2 for x in range(20)], [x // 3 for x in range(20)], [x for x in range(12)]):
            for flip in (False, True):
                cols, owner, street = self._edge(rows, flip)
                r = gs.panel_runs(cols, 1, 'front', owner, street, (10, 30))
                line = sorted(set(map(tuple, r['cells'])))
                steps = sum(abs(b - a) for a, b in zip(
                    [min(z for x, z in line if x == c) for c in range(len(rows))],
                    [min(z for x, z in line if x == c) for c in range(1, len(rows))]))
                self.assertLessEqual(len(r['closers']), steps + 1, (rows[:4], flip))   # pure 45 degrees: a corner closer each
                self.assertTrue(self._joined(self._boards(r)), (rows[:4], flip))

    def test_noisy_jagged_edges_keep_boards_joined_in_all_orientations(self):
        import random
        rng = random.Random(276)
        cases = [[14, 14, 13, 14, 14, 15], [9, 9, 10, 9, 9, 9, 8, 8, 8, 9, 8, 8, 8, 7, 7, 7, 7, 6, 7]]
        cases.append([8, 8, 9, 8, 7, 7, 7, 7, 8, 9, 8, 8, 8, 7])   # fitting once split this connected run
        for _ in range(60):
            n, base, slope = rng.randint(10, 28), rng.randint(5, 20), rng.choice((0, 0.25, 0.5, 0.5, 0.6))
            rows = []
            for x in range(n):                                  # connected edge: at most 1 row between neighbours
                want = int(base + slope * x) + rng.choice((-1, 0, 0, 1))
                rows.append(want if not rows else max(rows[-1] - 1, min(rows[-1] + 1, want)))
            cases.append(rows)
        for rows in cases:
            for flip in (False, True):
                cols, owner, street = self._edge(rows, flip)
                r = gs.panel_runs(cols, 1, 'front', owner, street, (len(rows) / 2, max(rows) + 20))
                raw = gs.panel_runs(cols, 1, 'front', owner, street, (len(rows) / 2, max(rows) + 20), fit=False)
                pieces = lambda run: len(gs.cellmath.components(map(tuple, run['cells']), gs.cellmath.N8))
                self.assertLessEqual(pieces(r), pieces(raw), (rows, flip))   # fitting never opens a gap
                if gs.boards_joined(raw):                          # steep random jumps can defeat the old closers too
                    self.assertTrue(gs.boards_joined(r), (rows, flip))
                for q in map(tuple, r['cells']):
                    self.assertNotIn(q, street, (rows, flip))
                    self.assertIn(owner.get(q), (None, 1), (rows, flip))

    def test_observed_runs_are_not_straightened(self):
        rows = [x // 2 for x in range(24)]
        cols, owner, street = self._edge(rows)
        raw = gs.panel_runs(cols, 1, 'front', owner, street, (12, 30), fit=False)
        self.assertTrue(set(cols) <= set(map(tuple, raw['cells'])))

    def test_openings_stay_open_in_a_fitted_run(self):
        rows = [x // 2 for x in range(24)]
        cols, owner, street = self._edge(rows)
        clear = {q for q in map(tuple, cols) if 8 <= q[0] <= 10}
        fitted = gs.flatten_panel_run(cols, 1, owner, clear=clear)
        shifted = {q for q in fitted if q[0] in (9,)}                # a column whose original cell is in an opening
        self.assertEqual(shifted - set(cols), set())                 # gets no new cell (the jog may keep an original)
        self.assertTrue({q for q in fitted if q[0] in (5, 13)})      # the rest of the run is still there

    def test_house_footprint_is_never_fitted_onto(self):
        rows = [x // 2 for x in range(24)]
        cols, owner, street = self._edge(rows)
        top = {}
        for x, z in cols:
            top[x] = min(top.get(x, z), z)
        house = {(x, top[x] + 1) for x in range(6, 12)}           # a house one row inside the line
        fitted = gs.flatten_panel_run(cols, 1, owner, avoid=house)
        self.assertFalse((set(fitted) - set(cols)) & house)

    def test_steep_and_45_degree_stretches_are_left_alone(self):
        cols = gs.line4((0, 0), (8, 8))
        owner = {(x, z): 1 for x in range(9) for z in range(9) if z >= x}
        self.assertEqual(sorted(gs.flatten_panel_run(cols, 1, owner)), sorted(cols))

    def test_axis_aligned_run_needs_no_closers(self):
        r = self._run(1, 0)[3]
        self.assertEqual(r['closers'], [])
