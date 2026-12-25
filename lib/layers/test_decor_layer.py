"""Unit tests for decor_layer (join_pieces + street furniture + empty apply + woodland #351)."""
from __future__ import annotations

import json
import os
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

import barrier_vocab as bv
import decor_layer as dl
import land_use
import street_furniture as sf
from block_store import MemoryBlocks
from pass_mask import build_mask, mask_placements
from site_kit import Plan, World

B = 'brick_wall'


def world(grid0, grid1):
    """Live blocks from two ASCII layers (y=0 and y=1), rows along z, columns along x."""
    live = {}
    for y, grid in ((0, grid0), (1, grid1)):
        for z, row in enumerate(grid):
            for x, ch in enumerate(row):
                live[(x, y, z)] = {'G': 'minecraft:grass_block', 'B': f'minecraft:{B}',
                                   'F': 'minecraft:poppy', '_': 'minecraft:air',
                                   'P': 'minecraft:light_gray_concrete'}[ch]
    return live


class TestJoinPieces(unittest.TestCase):
    """Joins of same-type walls and fences."""

    def setUp(self):
        self.live = world(['GGGBB', 'GB___'], ['GFB__', 'B____'])
        self.get = lambda p: self.live.get(p, 'minecraft:air')
        self.can = lambda p, _mat='': p[1] in (0, 1) and 0 <= p[0] <= 4 and 0 <= p[2] <= 1 and \
            dl.is_air(self.get(p))

    def pieces(self):
        return {p: B for p, b in self.live.items() if b == f'minecraft:{B}'}

    def test_example_joins_everything_with_one_block_per_join(self):
        """Pass 1 adds two stacked blocks, pass 2 exactly one of the two diagonal spots."""
        found = {p: B for p, b in self.pieces().items() if p[1] == 0}
        found[(2, 1, 0)] = B
        found[(0, 1, 1)] = B
        added = dl.join_pieces(found, self.get, self.can)
        self.assertEqual(set(added), {(3, 1, 0), (1, 1, 1), (1, 1, 0)})

    def test_prefers_supported_candidate(self):
        """(2,1,1) floats over air, (1,1,0) sits on grass: the grass one wins."""
        added = dl.join_pieces({(2, 1, 0): B, (1, 1, 1): B}, self.get, self.can)
        self.assertEqual(added, {(1, 1, 0): B})

    def test_all_real_wall_blocks_join_two_runs_across_one_column(self):
        for mat in sorted(sf.REAL_WALL_BLOCKS):
            with self.subTest(block=mat):
                found = {(x, 1, 0): mat for x in (0, 1, 3, 4)}
                live = lambda p: 'minecraft:grass_block' if p[1] == 0 else 'minecraft:air'
                added = dl.join_pieces(found, live, lambda p, _mat: dl.is_air(live(p)))
                self.assertEqual(added, {(2, 1, 0): mat})

    def test_diagonal_only_is_disjoint_and_other_type_not_joined(self):
        """A different block type between two walls is not bridged."""
        found = {(0, 1, 0): B, (2, 1, 0): 'iron_bars'}
        self.assertEqual(dl.join_pieces(found, self.get, self.can), {})

    def test_cannot_replace_grass(self):
        """Only air and flowers may be replaced."""
        live = world(['GGG'], ['B_B'])
        live[(1, 1, 0)] = 'minecraft:stone'
        found = {(0, 1, 0): B, (2, 1, 0): B}
        self.assertEqual(dl.join_pieces(found, lambda p: live.get(p, 'minecraft:air'),
                                        lambda p, _m='': dl.is_air(live.get(p, 'minecraft:air'))), {})


class TestMayJoinAtNear1(unittest.TestCase):
    """plan_cell join gate: near1 banned unless the material has allow_against_build."""

    def setUp(self):
        self.world = mock.Mock()
        self.world.block = lambda x, y, z: 'minecraft:air'

    def test_bans_near1_by_default(self):
        self.assertFalse(dl.may_join_at(
            (10, 65, 20), 'brick_wall',
            cell=(0, 0), near1={(10, 20)}, allow_near1_mats=set(),
            owned=set(), masked=set(), world=self.world,
        ))

    def test_allows_near1_for_allow_against_build_mat(self):
        mat = 'oak_leaves[persistent=true]'
        self.assertTrue(dl.may_join_at(
            (10, 65, 20), mat,
            cell=(0, 0), near1={(10, 20)}, allow_near1_mats={mat},
            owned=set(), masked=set(), world=self.world,
        ))

    def test_outside_near1_still_ok_for_ordinary_mat(self):
        self.assertTrue(dl.may_join_at(
            (11, 65, 20), 'brick_wall',
            cell=(0, 0), near1={(10, 20)}, allow_near1_mats=set(),
            owned=set(), masked=set(), world=self.world,
        ))

    def test_reserved_entrance_survives_final_join(self):
        w = mock.Mock()
        w.block = lambda x, y, z: 'minecraft:stone' if y == 64 else 'minecraft:air'
        found = {(10, 65, 20): 'spruce_fence', (12, 65, 20): 'spruce_fence'}
        def allowed(pos, mat, keep_clear):
            return dl.may_join_at(pos, mat, cell=(0, 0), near1=set(), allow_near1_mats=set(),
                                  owned=set(), masked=set(), world=w, keep_clear=keep_clear)
        baseline = dl.join_pieces(found, lambda p: w.block(*p), lambda p, m: allowed(p, m, set()))
        self.assertIn((11, 65, 20), baseline)
        reserved = dl.join_pieces(found, lambda p: w.block(*p),
                                  lambda p, m: allowed(p, m, {(11, 20)}))
        self.assertNotIn((11, 65, 20), reserved)

    def test_join_pieces_respects_near1_ban(self):
        """Two wall stubs separated by a near1 gap must not be bridged."""
        live = {(0, 0, 0): 'minecraft:grass_block', (1, 0, 0): 'minecraft:grass_block',
                (2, 0, 0): 'minecraft:grass_block',
                (0, 1, 0): 'minecraft:air', (1, 1, 0): 'minecraft:air', (2, 1, 0): 'minecraft:air'}
        found = {(0, 1, 0): B, (2, 1, 0): B}
        near1 = {(1, 0)}
        world = mock.Mock()
        world.block = lambda x, y, z: live.get((x, y, z), 'minecraft:air')
        can = lambda pos, mat='': dl.may_join_at(
            pos, mat, cell=(0, 0), near1=near1, allow_near1_mats=set(),
            owned=set(), masked=set(), world=world,
        )
        self.assertEqual(dl.join_pieces(found, lambda p: live.get(p, 'minecraft:air'), can), {})


class TestPlaceFurniture(unittest.TestCase):
    """Parts (2)+(3)+(4): recipes on paving, never on a path line or against a build."""

    def setUp(self):
        # Cell (0,0) covers x,z in 0..127. Surface at y=64 paving; air above.
        self.surface_y = 64
        self.paving = {(10, 20), (11, 20), (12, 20), (13, 20), (14, 20)}
        self.path_line = {(11, 20)}          # mapped footway column
        self.near_build = {(12, 20)}
        self.live = {}
        for x, z in self.paving:
            self.live[(x, self.surface_y, z)] = 'minecraft:light_gray_concrete'
            for dy in range(1, 5):
                self.live[(x, self.surface_y + dy, z)] = 'minecraft:air'

        def block(x, y, z):
            return self.live.get((x, y, z), 'minecraft:air')

        def surface_y(world, x, z):
            if (x, z) not in self.paving:
                return None
            return (self.surface_y, 'light_gray_concrete')

        self.world = mock.Mock()
        self.world.block = block
        self._surface = surface_y

    def _place(self, items, *, way=None, near1=None):
        with mock.patch('decor_layer.column_ground_kind',
                        side_effect=lambda w, x, z, hm=None: 'paving' if (x, z) in self.paving else None), \
                mock.patch('surface_probe.surface_y', self._surface):
            return dl.place_furniture(
                (0, 0), items, self.world,
                way=way if way is not None else set(self.path_line),
                near1=near1 if near1 is not None else set(self.near_build),
                owned=set(), masked=set(),
            )

    def test_places_map_and_designer_items_with_source(self):
        items = [
            {'x': 10, 'z': 20, 'kind': 'bench', 'source': 'map'},
            {'x': 13, 'z': 20, 'kind': 'waste_basket', 'source': 'designer'},
        ]
        found, report, unplaced = self._place(items, way=set(), near1=set())
        self.assertEqual(unplaced, [])
        self.assertIn((10, self.surface_y + 1, 20), found)
        self.assertEqual(found[(10, self.surface_y + 1, 20)],
                         'spruce_stairs[facing=north,half=bottom]')
        self.assertEqual(found[(11, self.surface_y + 1, 20)],
                         'spruce_stairs[facing=north,half=bottom]')
        self.assertEqual(found[(13, self.surface_y + 1, 20)], 'cauldron')
        sources = {(r['x'], r['z'], r['source'], r['kind']) for r in report}
        self.assertEqual(sources, {
            (10, 20, 'map', 'bench'),
            (13, 20, 'designer', 'waste_basket'),
        })

    def test_allows_lawn_but_not_carriageway(self):
        items = [
            {'x': 10, 'z': 20, 'kind': 'bench', 'source': 'map'},
            {'x': 13, 'z': 20, 'kind': 'bench', 'source': 'map'},
        ]
        kinds = {10: None, 11: None, 13: 'tarmac', 14: None}
        with mock.patch('decor_layer.column_ground_kind',
                        side_effect=lambda w, x, z, hm=None: kinds[x]), \
                mock.patch('surface_probe.surface_y', self._surface):
            _, report, unplaced = dl.place_furniture(
                (0, 0), items, self.world, way=set(), near1=set(), owned=set(), masked=set())
        self.assertEqual({(r['x'], r['z']) for r in report}, {(10, 20)})
        self.assertEqual([u['provenance']['unresolved_reason'] for u in unplaced],
                         ['on carriageway'])

    def test_skips_path_line_and_near_build(self):
        items = [
            {'x': 11, 'z': 20, 'kind': 'bench', 'source': 'map'},       # path line
            {'x': 12, 'z': 20, 'kind': 'bollard', 'source': 'map'},     # against build
            {'x': 10, 'z': 20, 'kind': 'street_lamp', 'source': 'map'},
        ]
        found, report, unplaced = self._place(items)
        self.assertEqual({(r['x'], r['z']) for r in report}, {(10, 20)})
        self.assertEqual(len(unplaced), 2)
        self.assertEqual(
            {(u['x'], u['z'], u['provenance']['unresolved_reason']) for u in unplaced},
            {(11, 20, 'on path/road/water column'), (12, 20, 'against build')},
        )
        for dy, block in sf.recipe('street_lamp'):
            self.assertEqual(found[(10, self.surface_y + dy, 20)], block)

    def test_lamp_stands_at_its_row_height(self):
        items = [{'x': 10, 'z': 20, 'kind': 'street_lamp', 'source': 'map', 'height': 8}]
        found, report, _ = self._place(items)
        self.assertEqual(len(found), 8)
        self.assertEqual(found[(10, self.surface_y + 8, 20)], 'lantern')
        self.assertEqual(report[0]['height'], 8)
        self.assertNotIn('shortened_from', report[0])

    def test_canopy_shortens_a_lamp_instead_of_dropping_it(self):
        self.live[(10, self.surface_y + 5, 20)] = 'minecraft:oak_leaves'
        self.live[(13, self.surface_y + 3, 20)] = 'minecraft:oak_leaves'
        items = [{'x': x, 'z': 20, 'kind': 'street_lamp', 'source': 'map'} for x in (10, 13)]
        found, report, unplaced = self._place(items, way=set(), near1=set())
        self.assertEqual(found, {
            **{(10, self.surface_y + dy, 20): 'nether_brick_fence' for dy in (1, 2, 3)},
            (10, self.surface_y + 4, 20): 'lantern'})
        self.assertEqual([(r['height'], r['shortened_from']) for r in report], [(4, 6)])
        self.assertEqual([(u['x'], u['provenance']['unresolved_reason']) for u in unplaced],
                         [(13, 'blocked by live or owned block')])

    def test_owner_veto_builds_nothing_for_each_furniture_kind(self):
        kinds = list(sf.KINDS)
        anchors = [(20 + i * 4, 24) for i in range(len(kinds))]
        paving = {(x + dx, z + dz) for x, z in anchors for dx in range(-1, 2) for dz in range(-1, 2)}
        live = {}
        for x, z in paving:
            live[(x, self.surface_y, z)] = 'minecraft:light_gray_concrete'
            for dy in range(1, 5):
                live[(x, self.surface_y + dy, z)] = 'minecraft:air'
        world = mock.Mock()
        world.block = lambda x, y, z: live.get((x, y, z), 'minecraft:air')

        def surface_y(world, x, z):
            if (x, z) not in paving:
                return None
            return (self.surface_y, 'light_gray_concrete')

        def place(items, rejected):
            with mock.patch('decor_layer.column_ground_kind',
                            side_effect=lambda w, x, z, hm=None: 'paving' if (x, z) in paving else None), \
                    mock.patch('surface_probe.surface_y', surface_y):
                return dl.place_furniture(
                    (0, 0), items, world, way=set(), near1=set(), owned=set(), masked=set(),
                    rejected_items=rejected)

        items = [{'x': x, 'z': z, 'kind': kind, 'source': 'map'}
                 for (x, z), kind in zip(anchors, kinds)]
        found, report, unplaced = place(items, [])
        self.assertEqual(unplaced, [])
        self.assertEqual({r['kind'] for r in report}, set(kinds))
        self.assertTrue(found)

        outside = [{'cell': [x + 2, z], 'note': 'outside'} for (x, z), kind in zip(anchors, kinds)]
        found, report, unplaced = place(items, outside)
        self.assertEqual(unplaced, [])
        self.assertEqual({r['kind'] for r in report}, set(kinds))

        rejected = []
        for (x, z), kind in zip(anchors, kinds):
            column = [x + 1, z] if kind in sf.FOOTPRINTS else [x, z]
            rejected.append({'cell': column, 'by': 'owner', 'note': kind})
        found, report, unplaced = place(items, rejected)
        self.assertEqual(found, {})
        self.assertEqual(report, [])
        self.assertEqual(
            {(u['kind'], u['provenance']['unresolved_reason']) for u in unplaced},
            {(kind, sf.OWNER_NOT_REAL) for kind in kinds})


class TestFurnitureByProvenance(unittest.TestCase):
    """#260: the decor report counts furniture by provenance source; inferred never reads as mapped."""

    @staticmethod
    def item(source, kind='street_lamp', reason=''):
        return {'role': 'furniture', 'kind': kind, 'cell': [1, 1],
                'provenance': {'source': source, 'confidence': 'low', 'evidence_ids': [], 'unresolved_reason': reason}}

    def test_planned_placed_and_unplaced_are_split_by_source(self):
        decor = {'items': [self.item('vector_map'), self.item('inference'), self.item('inference'),
                           self.item('aerial', reason='no coordinate'),
                           {'role': 'barrier', 'provenance': {'source': 'inference', 'unresolved_reason': ''}}]}
        report = [{'source': 'vector_map'}, {'source': 'inference'}]
        unplaced = [self.item('inference', reason='against build')]
        self.assertEqual(dl.furniture_by_provenance(decor, report, unplaced), {
            'planned': {'vector_map': 1, 'inference': 2},
            'placed': {'vector_map': 1, 'inference': 1},
            'unplaced': {'inference': 1}})


class TestRoadEdgeFurniture(unittest.TestCase):
    """#334: signals and crossings come from nodes on the carriageway and stand at its edge; islands stand in it."""

    GROUND = 64

    def setUp(self):
        # Tarmac carriageway on x <= 11, paving beyond; the whole tarmac area is a way column.
        self.tarmac = {(x, z) for x in range(0, 12) for z in range(0, 60)}
        self.world = mock.Mock()
        self.world.block.side_effect = lambda x, y, z: 'minecraft:air' if y > self.GROUND else 'minecraft:stone'

    def place(self, items, **kw):
        kinds = lambda _w, x, z, _hm=None: 'tarmac' if (x, z) in self.tarmac else 'paving'
        args = dict(way=set(self.tarmac), near1=set(), owned=set(), masked=set())
        args.update(kw)
        with mock.patch('decor_layer.column_ground_kind', side_effect=kinds), \
                mock.patch('surface_probe.surface_y', return_value=(self.GROUND, 'stone')):
            return dl.place_furniture((0, 0), items, self.world, **args)

    def test_signal_node_on_the_road_stands_at_the_nearest_roadside_column(self):
        found, report, unplaced = self.place([{'x': 9, 'z': 20, 'kind': 'traffic_signals', 'source': 'vector_map'}])
        self.assertEqual(unplaced, [])
        self.assertEqual([(r['x'], r['z'], r['placed_at']) for r in report], [(9, 20, [12, 20])])
        self.assertEqual(found, {(12, 65, 20): 'andesite_wall', (12, 66, 20): 'andesite_wall',
                                 (12, 67, 20): 'black_concrete'})

    def test_crossing_post_uses_its_own_recipe(self):
        found, report, _ = self.place([{'x': 10, 'z': 30, 'kind': 'crossing', 'source': 'vector_map'}])
        self.assertEqual(report[0]['placed_at'], [12, 30])
        self.assertEqual(set(found.values()), {'white_concrete', 'orange_concrete'})

    def test_node_already_off_the_road_does_not_move(self):
        found, report, _ = self.place([{'x': 14, 'z': 20, 'kind': 'traffic_signals', 'source': 'vector_map'}])
        self.assertNotIn('placed_at', report[0])
        self.assertIn((14, 65, 20), found)

    def test_no_roadside_column_in_reach_is_refused_with_a_reason(self):
        _, report, unplaced = self.place([{'x': 3, 'z': 20, 'kind': 'traffic_signals', 'source': 'vector_map'}])
        self.assertEqual(report, [])
        self.assertEqual([u['provenance']['unresolved_reason'] for u in unplaced],
                         [f'no kerbside column within {sf.ROADSIDE_REACH} blocks'])

    def test_reserved_and_built_columns_are_skipped_when_moving(self):
        _, report, _ = self.place(
            [{'x': 10, 'z': 20, 'kind': 'traffic_signals', 'source': 'vector_map'}],
            keep_clear={(12, z) for z in range(60)}, near1={(13, 20)})   # a reserved strip, then a built column
        self.assertEqual(report[0]['placed_at'], [13, 19])

    def test_two_signals_never_share_a_column(self):
        found, report, unplaced = self.place([
            {'x': 10, 'z': 20, 'kind': 'traffic_signals', 'source': 'vector_map'},
            {'x': 10, 'z': 21, 'kind': 'crossing', 'source': 'vector_map'}])
        self.assertEqual(unplaced, [])
        self.assertEqual(len({tuple(r['placed_at']) for r in report}), 2)

    def test_signal_outside_the_cell_is_refused_without_a_search(self):
        _, _, unplaced = self.place([{'x': 200, 'z': 20, 'kind': 'traffic_signals', 'source': 'vector_map'}])
        self.assertEqual([u['provenance']['unresolved_reason'] for u in unplaced], ['outside cell'])

    def test_mapped_island_stands_on_the_carriageway_where_mapped(self):
        found, report, unplaced = self.place([{'x': 9, 'z': 20, 'kind': 'traffic_island', 'source': 'vector_map'}])
        self.assertEqual(unplaced, [])
        self.assertNotIn('placed_at', report[0])
        self.assertEqual(found, {(9, 65, 20): 'stone_brick_slab[type=bottom]'})

    def test_other_furniture_is_still_refused_on_the_carriageway(self):
        _, report, unplaced = self.place([{'x': 9, 'z': 20, 'kind': 'bollard', 'source': 'vector_map'}])
        self.assertEqual(report, [])
        self.assertEqual(unplaced[0]['provenance']['unresolved_reason'], 'on path/road/water column')

    def test_island_slab_is_kept_half_height(self):
        found, _, _ = self.place([{'x': 9, 'z': 20, 'kind': 'traffic_island', 'source': 'vector_map'}])
        self.assertEqual(dl.half_slab_positions(found, found), set(found))

    def test_warm_columns_cover_the_search_area_of_a_road_node(self):
        cols = dl.decor_columns([], [{'x': 50, 'z': 50, 'kind': 'traffic_signals'}])
        self.assertIn((50 + sf.ROADSIDE_REACH, 50), cols)
        self.assertIn((50 - sf.ROADSIDE_REACH - 1, 50 + sf.ROADSIDE_REACH + 1), cols)
        near = dl.decor_columns([], [{'x': 50, 'z': 50, 'kind': 'bench'}])
        self.assertNotIn((50 + sf.ROADSIDE_REACH, 50), near)


class TestPicnicFootprints(unittest.TestCase):
    """#306: a picnic table is a whole footprint of columns, placed whole or refused whole with a reason."""

    GROUND = 64

    def setUp(self):
        self.live = {}
        self.hm = {'x0': 0, 'z0': 0, 'terrain': np.full((128, 128), self.GROUND)}
        self.options = dict(way=set(), near1=set(), masked=set(), owned=set())
        self.kind = {}

        def block(x, y, z):
            if (x, y, z) in self.live:
                return self.live[(x, y, z)]
            return 'minecraft:grass_block' if y <= self.GROUND else 'minecraft:air'

        self.world = mock.Mock()
        self.world.block = block

    def raise_ground(self, x, z, by):
        self.hm['terrain'][x, z] = self.GROUND + by
        for y in range(self.GROUND + 1, self.GROUND + by + 1):
            self.live[(x, y, z)] = 'minecraft:grass_block'
        for y in range(self.GROUND + by + 1, self.GROUND + 4):
            self.live.pop((x, y, z), None)

    def place(self, items, **kw):
        with mock.patch('decor_layer.column_ground_kind',
                        side_effect=lambda w, x, z, hm=None: self.kind.get((x, z))):
            return dl.place_furniture((0, 0), items, self.world, lidar_hm=self.hm, **{**self.options, **kw})

    @staticmethod
    def reasons(unplaced):
        return [u['provenance']['unresolved_reason'] for u in unplaced]

    def table(self, x=10, z=20, kind='picnic_table', **extra):
        return {'x': x, 'z': z, 'kind': kind, 'source': 'designer', 'plan_id': f'{kind}-{x}-{z}', **extra}

    def test_rectangular_table_is_placed_whole_on_lawn(self):
        found, report, unplaced = self.place([self.table()])
        self.assertEqual(unplaced, [])
        y = self.GROUND + 1
        self.assertEqual(len(found), 9)
        self.assertEqual({p[1] for p in found}, {y})
        self.assertEqual({found[(x, y, 20)] for x in (9, 10, 11)}, {'spruce_slab[type=top]'})
        self.assertEqual({found[(x, y, z)] for x in (9, 10, 11) for z in (19, 21)}, {'spruce_slab[type=bottom]'})
        row = report[0]
        self.assertEqual((row['x'], row['z'], row['kind'], row['blocks'], row['rotation']),
                         (10, 20, 'picnic_table', 9, 0))
        self.assertEqual(len(row['footprint']), 9)
        self.assertEqual(row['plan_id'], 'picnic_table-10-20')
        self.assertTrue(row['on_terrain'] and not row['moved_to_terrain'])

    def test_rotation_swaps_the_long_axis(self):
        found, report, _u = self.place([self.table(rotation=90)])
        y = self.GROUND + 1
        self.assertEqual({found[(10, y, z)] for z in (19, 20, 21)}, {'spruce_slab[type=top]'})
        self.assertEqual({found[(x, y, z)] for x in (9, 11) for z in (19, 20, 21)}, {'spruce_slab[type=bottom]'})
        self.assertEqual(report[0]['rotation'], 90)

    def test_round_table_is_a_plus_of_five(self):
        found, _r, unplaced = self.place([self.table(kind='picnic_table_round')])
        self.assertEqual(unplaced, [])
        self.assertEqual({(p[0], p[2]) for p in found}, {(10, 20), (9, 20), (11, 20), (10, 19), (10, 21)})
        self.assertEqual(found[(10, self.GROUND + 1, 20)], 'spruce_slab[type=top]')

    def test_a_carriageway_under_one_bench_column_refuses_the_whole_table(self):
        self.kind[(11, 21)] = 'tarmac'
        found, report, unplaced = self.place([self.table()])
        self.assertEqual((found, report), ({}, []))
        self.assertEqual(self.reasons(unplaced), ['on carriageway'])
        self.assertEqual(unplaced[0]['blocked_column'], [11, 21])
        self.assertEqual(unplaced[0]['rotation'] if 'rotation' in unplaced[0] else 0, 0)

    def test_each_per_column_filter_refuses_the_whole_table(self):
        cases = [({'way': {(9, 19)}}, 'on path/road/water column'),
                 ({'near1': {(11, 20)}}, 'against build'),
                 ({'keep_clear': {(10, 21)}}, 'entrance opening or route reserved')]
        for opts, reason in cases:
            found, _r, unplaced = self.place([self.table()], **opts)
            self.assertEqual(found, {}, reason)
            self.assertEqual(self.reasons(unplaced), [reason])

    def test_table_on_a_footway_line_column_is_refused(self):
        """A real footway (no plaza under it) still refuses the whole table (#445)."""
        blocked = (11, 21)
        way = dl.way_columns(
            feat={blocked: 1},
            path_lines=[{'highway': 'footway', 'footway': None}],
        )
        self.assertIn(blocked, way)
        found, report, unplaced = self.place([self.table()], way=way)
        self.assertEqual((found, report), ({}, []))
        self.assertEqual(self.reasons(unplaced), ['on path/road/water column'])
        self.assertEqual(unplaced[0]['blocked_column'], [11, 21])

    def test_table_on_a_column_with_no_feat_id_is_placed(self):
        """Paved open ground with no path-line id is not a path column (#445)."""
        way = dl.way_columns(
            feat={},
            path_lines=[],
            open_paved={(10, 20), (11, 21)},
        )
        self.assertNotIn((10, 20), way)
        self.assertNotIn((11, 21), way)
        found, _report, unplaced = self.place([self.table()], way=way)
        self.assertEqual(unplaced, [])
        self.assertEqual(len(found), 9)

    def test_table_on_a_footway_crossing_a_plaza_is_placed(self):
        """A footway line across a paved open area does not refuse the table (#445)."""
        crossing = (11, 21)
        way = dl.way_columns(
            feat={crossing: 1},
            path_lines=[{'highway': 'footway', 'footway': None}],
            open_paved={crossing},
        )
        self.assertNotIn(crossing, way)
        found, _report, unplaced = self.place([self.table()], way=way)
        self.assertEqual(unplaced, [])
        self.assertEqual(len(found), 9)

    def test_cycleway_sidewalk_and_water_stay_path_columns(self):
        """A cycleway, a sidewalk and water stay refused on a plaza (#445)."""
        cycle, walk, wet = (11, 21), (9, 19), (10, 21)
        way = dl.way_columns(
            feat={cycle: 1, walk: 2},
            water={wet},
            path_lines=[
                {'highway': 'cycleway', 'footway': None},
                {'highway': 'footway', 'footway': 'sidewalk'},
            ],
            open_paved={cycle, walk, wet},
        )
        self.assertEqual(way, {cycle, walk, wet})

    def test_allow_against_build_lifts_only_the_near1_filter(self):
        found, _r, unplaced = self.place([self.table(allow_against_build=True)], near1={(11, 20)})
        self.assertEqual((len(found), unplaced), (9, []))

    def test_footprint_crossing_the_cell_edge_is_refused_not_halved(self):
        found, _r, unplaced = self.place([self.table(x=127)])
        self.assertEqual(found, {})
        self.assertEqual(self.reasons(unplaced), ['crosses the cell edge'])
        self.assertEqual(unplaced[0]['blocked_column'], [128, 20])
        _f, _r, unplaced = self.place([self.table(x=200)])
        self.assertEqual(self.reasons(unplaced), ['outside cell'])

    def test_uneven_table_moves_one_block_to_a_level_spot(self):
        self.raise_ground(11, 21, 2)
        found, rows, unplaced = self.place([self.table()])
        self.assertEqual(unplaced, [])
        self.assertEqual(rows[0]['placed_at'], [9, 20])
        self.assertEqual(rows[0]['ground_spread'], 0)
        self.assertEqual(rows[0]['original_ground_spread'], 2)
        self.assertEqual({p[1] for p in found}, {self.GROUND + 1})

    def test_diagonal_shift_is_allowed_and_covered_by_snapshot(self):
        self.raise_ground(10, 20, 1)
        found, rows, unplaced = self.place([self.table(kind='picnic_table_round')])
        self.assertEqual(unplaced, [])
        self.assertEqual(rows[0]['placed_at'], [9, 19])
        self.assertEqual({p[1] for p in found}, {self.GROUND + 1})
        warm = dl.decor_columns([], [self.table(kind='picnic_table_round')])
        self.assertTrue({(p[0], p[2]) for p in found} <= warm)

    def test_opposite_arms_at_plus_and_minus_one_share_one_level(self):
        for x in range(8, 13):
            for z in range(18, 23):
                height = x % 3
                self.raise_ground(x, z, height)
        found, rows, unplaced = self.place([self.table(kind='picnic_table_round')])
        self.assertEqual(unplaced, [])
        self.assertEqual(rows[0]['original_ground_spread'], 2)
        self.assertEqual(rows[0]['ground_spread'], 0)
        slabs = {p[1] for p, block in found.items() if 'slab' in block}
        self.assertEqual(slabs, {self.GROUND + 3})

    def test_no_level_spot_fills_only_low_columns_with_local_material(self):
        self.raise_ground(10, 20, 2)
        self.live[(9, self.GROUND, 19)] = 'minecraft:dirt'
        found, rows, unplaced = self.place([self.table()])
        self.assertEqual(unplaced, [])
        fill = rows[0]['ground_fill']
        self.assertEqual((fill['max_depth'], fill['blocks_added']), (2, 16))
        self.assertEqual(found[(9, self.GROUND + 1, 19)], 'dirt')
        self.assertEqual(found[(9, self.GROUND + 2, 19)], 'dirt')
        self.assertEqual({p[1] for p, b in found.items() if 'slab' in b}, {self.GROUND + 3})
        self.assertNotIn('placed_at', rows[0])

    def test_more_than_two_blocks_cannot_be_filled(self):
        self.raise_ground(10, 20, 3)
        found, rows, unplaced = self.place([self.table()])
        self.assertEqual((found, rows), ({}, []))
        self.assertEqual(self.reasons(unplaced), ['uneven ground'])
        self.assertEqual(unplaced[0]['ground_spread'], 3)
        self.assertIn('blocked_column', unplaced[0])

    def test_fill_checks_support_and_raised_recipe_for_obstacles(self):
        self.raise_ground(10, 20, 2)
        self.live[(9, self.GROUND + 1, 19)] = 'minecraft:stone'
        found, rows, unplaced = self.place([self.table()])
        self.assertEqual((found, rows), ({}, []))
        self.assertEqual(self.reasons(unplaced), ['blocked by live or owned block'])
        self.assertEqual(unplaced[0]['ground_spread'], 2)

    def test_shift_rechecks_clearance_and_fill_cannot_bypass_it(self):
        self.raise_ground(11, 21, 3)
        # Only west and north could escape the raised corner; reserve their new columns.
        clear = {(8, z) for z in range(18, 23)} | {(x, 18) for x in range(8, 13)}
        found, rows, unplaced = self.place([self.table()], keep_clear=clear)
        self.assertEqual((found, rows), ({}, []))
        self.assertEqual(self.reasons(unplaced), ['uneven ground'])

    def test_fill_caps_use_final_denominator_and_keep_smallest_first(self):
        for depth, flat_count, fill_count, expected in ((1, 6, 4, 3), (2, 8, 2, 1)):
            with self.subTest(depth=depth):
                self.setUp()
                items = [self.table(x=10 + 5 * i, z=20) for i in range(fill_count)]
                for item in items:
                    self.raise_ground(item['x'], item['z'], depth)
                # This item needs less fill and must survive despite being last.
                self.raise_ground(items[-1]['x'] + 1, 20, depth)
                items += [self.table(x=10 + 5 * i, z=40) for i in range(flat_count)]
                found, rows, unplaced = self.place(items)
                filled = [r for r in rows if r.get('ground_fill')]
                self.assertEqual(len(filled), expected)
                self.assertIn(items[fill_count - 1]['plan_id'], [r['plan_id'] for r in filled])
                self.assertEqual(self.reasons(unplaced), ['ground fill cell cap'])
                summary = dl.furniture_fill_summary(rows, unplaced)
                self.assertEqual(summary['items_placed'], flat_count + expected)
                self.assertEqual(summary[f'filled_by_{depth}'], expected)
                self.assertEqual(summary['refused_for_cap'], 1)
                rejected = unplaced[0]
                self.assertFalse(any(abs(p[0] - rejected['x']) <= 1 and abs(p[2] - rejected['z']) <= 1 for p in found))

    def test_small_cell_allows_one_fill_of_each_depth(self):
        items = [self.table(x=10), self.table(x=20)]
        self.raise_ground(10, 20, 1)
        self.raise_ground(20, 20, 2)
        _found, rows, unplaced = self.place(items)
        self.assertEqual(unplaced, [])
        summary = dl.furniture_fill_summary(rows, unplaced)
        self.assertEqual((summary['filled_by_1'], summary['filled_by_2']), (1, 1))

    def test_removing_two_block_fill_rechecks_the_one_block_cap(self):
        items = [self.table(x=10 + 5 * i) for i in range(7)]
        for i, item in enumerate(items[:5]):
            self.raise_ground(item['x'], item['z'], 1 if i < 3 else 2)
        _found, rows, unplaced = self.place(items)
        summary = dl.furniture_fill_summary(rows, unplaced)
        self.assertEqual(summary['items_placed'], 5)
        self.assertEqual((summary['filled_by_1'], summary['filled_by_2']), (2, 1))
        self.assertEqual(summary['refused_for_cap'], 2)

    def test_fence_on_a_slope_keeps_following_ground(self):
        self.raise_ground(10, 20, 1)
        item = {'role': 'barrier', 'kind': 'spruce_fence', 'block': 'spruce_fence',
                'cells': [[10, 20], [11, 20]], 'height': 1,
                'provenance': {'source': 'aerial', 'confidence': 'high'}}
        with mock.patch('decor_layer.on_carriageway', return_value=False):
            found, _rows, unplaced = dl.place_barriers_from_plan(
                (0, 0), [item], self.world, lidar_hm=self.hm, **self.options)
        self.assertEqual(unplaced, [])
        self.assertEqual({p[1] for p in found}, {self.GROUND + 1, self.GROUND + 2})

    def test_missing_ground_under_one_column_names_its_reason(self):
        self.live[(9, self.GROUND, 19)] = 'minecraft:air'
        found, _r, unplaced = self.place([self.table()])
        self.assertEqual(found, {})
        self.assertEqual(self.reasons(unplaced), ['no ground at terrain'])
        self.assertEqual(unplaced[0]['blocked_column'], [9, 19])

    def test_owned_and_live_blocks_in_the_footprint_refuse_it(self):
        found, _r, unplaced = self.place([self.table()], owned={(9, self.GROUND + 1, 21)})
        self.assertEqual((found, self.reasons(unplaced)), ({}, ['feature above terrain']))
        self.live[(11, self.GROUND + 1, 19)] = 'minecraft:stone'
        found, _r, unplaced = self.place([self.table()])
        self.assertEqual((found, self.reasons(unplaced)), ({}, ['blocked by live or owned block']))
        found, _r, unplaced = self.place([self.table(x=20)], masked={(19, self.GROUND + 1, 19): 'outbuilding'})
        self.assertEqual((found, self.reasons(unplaced)), ({}, ['blocked by live or owned block']))

    def test_overlapping_tables_get_their_own_reason_and_the_first_stands(self):
        found, report, unplaced = self.place([self.table(x=10), self.table(x=11)])
        self.assertEqual(len(found), 9)
        self.assertEqual([r['x'] for r in report], [10])
        self.assertEqual(self.reasons(unplaced), ['overlaps another furniture item'])

    def test_a_single_column_item_inside_a_table_overlaps_it_too(self):
        _f, _r, unplaced = self.place([self.table(), {'x': 10, 'z': 21, 'kind': 'waste_basket', 'source': 'map'}])
        self.assertEqual(self.reasons(unplaced), ['overlaps another furniture item'])
        self.assertNotIn('blocked_column', unplaced[0])                # only multi-block rows carry it

    def test_second_bench_seat_blocked_or_outside_cell_refuses_both_seats(self):
        self.live[(11, self.GROUND + 1, 20)] = 'minecraft:stone'
        for x, reason in [(10, 'blocked by live or owned block'), (127, 'crosses the cell edge')]:
            with self.subTest(x=x):
                bench = {'x': x, 'z': 20, 'kind': 'bench', 'source': 'map'}
                found, report, unplaced = self.place([bench])
                self.assertEqual((found, report), ({}, []))
                self.assertEqual(self.reasons(unplaced), [reason])
                self.assertEqual(unplaced[0]['blocked_column'], [x + 1, 20])

    def test_overlapping_observed_benches_retain_both_records(self):
        benches = [{'x': x, 'z': 20, 'kind': 'bench', 'source': 'map'} for x in (10, 11)]
        found, report, unplaced = self.place(benches)
        self.assertEqual(set(found), {(x, self.GROUND + 1, 20) for x in (10, 11)})
        self.assertEqual([row['x'] for row in report], [10])
        self.assertEqual([row['x'] for row in unplaced], [11])
        self.assertEqual(self.reasons(unplaced), ['overlaps another furniture item'])

    def test_a_multi_block_item_never_replaces_a_planned_barrier(self):
        barrier = {(11, self.GROUND + 1, 21): 'oak_fence'}
        found, _r, unplaced = self.place([self.table()], barrier_voxels=barrier)
        self.assertEqual((found, self.reasons(unplaced)), ({}, ['overlaps a planned barrier']))
        found, _r, unplaced = self.place([{'x': 11, 'z': 21, 'kind': 'bicycle_parking', 'source': 'map'}],
                                        barrier_voxels=barrier)
        self.assertEqual((len(found), unplaced), (1, []))              # single column: furniture wins, as before

    def test_bench_slabs_are_picked_for_keep_slab_cells_and_top_slabs_are_not(self):
        found, _r, _u = self.place([self.table()])
        slabs = dl.half_slab_positions(found, dict(found))
        self.assertEqual(len(slabs), 6)
        self.assertTrue(all(found[p].endswith('[type=bottom]') for p in slabs))
        clipped = {p: b for p, b in found.items() if p[0] != 9}
        self.assertEqual(len(dl.half_slab_positions(found, clipped)), 4)      # clipped-away slabs are not kept

    def test_keep_clear_reaches_single_column_items_with_the_old_reason(self):
        _f, _r, unplaced = self.place([{'x': 10, 'z': 20, 'kind': 'bench', 'source': 'map'}], keep_clear={(10, 20)})
        self.assertEqual(self.reasons(unplaced), ['entrance opening or route reserved'])


class TestTerrainGround(unittest.TestCase):
    """#301: decor stands on the block at lidar terrain Y, never on the roof over it; nothing is skipped for a roof."""

    GROUND = 64
    ROOF = 70

    def setUp(self):
        self.live = {}
        self.owned = set()
        self.hm = {'x0': 0, 'z0': 0, 'terrain': np.full((128, 128), self.GROUND)}
        self.options = dict(way=set(), near1=set(), masked=set())

        def block(x, y, z):
            if (x, y, z) in self.live:
                return self.live[(x, y, z)]
            return 'minecraft:grass_block' if y <= self.GROUND else 'minecraft:air'

        self.world = mock.Mock()
        self.world.block = block

    def roof(self, xs=(10,), z=20, y=ROOF):
        """A roof slab over the column(s), owned by a feature."""
        for x in xs:
            self.live[(x, y, z)] = 'minecraft:red_concrete'
            self.owned.add((x, y, z))

    def furniture(self, items, **kw):
        return dl.place_furniture((0, 0), items, self.world, owned=self.owned, lidar_hm=self.hm, **{**self.options, **kw})

    def test_furniture_under_an_overhang_is_placed_at_terrain_height(self):
        self.roof(xs=(10, 11), y=self.GROUND + 8)
        found, report, unplaced = self.furniture([{'x': 10, 'z': 20, 'kind': 'bench'}])
        self.assertEqual(unplaced, [])
        self.assertEqual({p[1] for p in found}, {self.GROUND + 1})
        self.assertEqual({p[:1] + p[2:] for p in found}, {(10, 20), (11, 20)})
        self.assertTrue(all(r['moved_to_terrain'] for r in report))

    def test_furniture_is_never_put_on_a_roof(self):
        self.roof(y=self.GROUND + 8)
        found, _r, _u = self.furniture([{'x': 10, 'z': 20, 'kind': 'bench'}])
        self.assertTrue(found)
        self.assertTrue(all(p[1] < self.GROUND + 8 for p in found))

    def test_plain_ground_is_not_moved(self):
        found, report, _u = self.furniture([{'x': 11, 'z': 20, 'kind': 'bench'}])
        self.assertEqual(set(found), {(11, self.GROUND + 1, 20), (12, self.GROUND + 1, 20)})
        self.assertFalse(report[0]['moved_to_terrain'])

    def test_furniture_blocked_by_a_feature_block_in_its_column_is_feature_above_terrain(self):
        self.roof(y=self.GROUND + 1)                        # directly over the ground: a low roof
        found, report, unplaced = self.furniture([{'x': 10, 'z': 20, 'kind': 'bench'}])
        self.assertEqual((found, report), ({}, []))
        self.assertEqual([u['provenance']['unresolved_reason'] for u in unplaced], ['feature above terrain'])

    def test_unowned_live_block_in_the_column_stays_blocked_by_live(self):
        self.live[(10, self.GROUND + 1, 20)] = 'minecraft:stone'
        _f, _r, unplaced = self.furniture([{'x': 10, 'z': 20, 'kind': 'bench'}])
        self.assertEqual([u['provenance']['unresolved_reason'] for u in unplaced], ['blocked by live or owned block'])

    def test_owned_and_masked_blocks_are_never_overwritten(self):
        self.owned.add((10, self.GROUND + 1, 20))
        found, _r, unplaced = self.furniture([{'x': 10, 'z': 20, 'kind': 'bench'}])
        self.assertNotIn((10, self.GROUND + 1, 20), found)
        found, _r, unplaced = self.furniture([{'x': 11, 'z': 20, 'kind': 'bench'}],
                                             masked={(11, self.GROUND + 1, 20): 'decor 0,0'})
        self.assertEqual(found, {})
        self.assertEqual(len(unplaced), 1)

    def test_floating_base_is_no_ground_at_terrain(self):
        self.live[(10, self.GROUND, 20)] = 'minecraft:air'           # air at terrain, a deck floats above
        self.live[(10, self.GROUND + 3, 20)] = 'minecraft:oak_planks'
        found, _r, unplaced = self.furniture([{'x': 10, 'z': 20, 'kind': 'bench'}])
        self.assertEqual(found, {})
        self.assertEqual([u['provenance']['unresolved_reason'] for u in unplaced], ['no ground at terrain'])

    def test_barriers_stand_on_terrain_under_a_roof(self):
        self.roof(xs=(10, 11), y=self.GROUND + 6)
        item = {'id': 'hedge', 'role': 'barrier', 'kind': 'hedge', 'cells': [[10, 20], [11, 20]], 'height': 2,
                'allow_against_build': True}
        found, report, unplaced = dl.place_barriers_from_plan(
            (0, 0), [item], self.world, owned=self.owned, lidar_hm=self.hm,
            **{**self.options, 'near1': {(10, 20), (11, 20)}})
        self.assertEqual(unplaced, [])
        self.assertEqual(set(found), {(x, self.GROUND + i, 20) for x in (10, 11) for i in (1, 2)})
        self.assertTrue(all(r['moved_to_terrain'] for r in report))

    def test_barrier_column_under_a_low_roof_is_feature_above_terrain(self):
        self.roof(y=self.GROUND + 1)
        item = {'id': 'hedge', 'role': 'barrier', 'kind': 'hedge', 'cells': [[10, 20]], 'height': 1}
        found, _r, unplaced = dl.place_barriers_from_plan(
            (0, 0), [item], self.world, owned=self.owned, lidar_hm=self.hm, **self.options)
        self.assertEqual(found, {})
        self.assertEqual([u['provenance']['unresolved_reason'] for u in unplaced], ['feature above terrain'])

    def test_barrier_column_with_a_refused_part_is_marked_partial(self):
        self.roof(y=self.GROUND + 2)          # a feature owns the second block of a 2-high hedge (a solid block, so 'not air')
        item = {'id': 'hedge', 'role': 'barrier', 'kind': 'hedge', 'cells': [[10, 20]], 'height': 2}
        found, report, unplaced = dl.place_barriers_from_plan(
            (0, 0), [item], self.world, owned=self.owned, lidar_hm=self.hm, **self.options)
        self.assertEqual(set(found), {(10, self.GROUND + 1, 20)})
        self.assertEqual(unplaced, [])
        self.assertTrue(report[0]['partial'])
        self.assertEqual([e['reason'] for e in report[0]['excluded_positions']], ['not air'])

    def test_whole_barrier_column_is_not_marked_partial(self):
        item = {'id': 'hedge', 'role': 'barrier', 'kind': 'hedge', 'cells': [[10, 20]], 'height': 2}
        _f, report, _u = dl.place_barriers_from_plan(
            (0, 0), [item], self.world, owned=self.owned, lidar_hm=self.hm, **self.options)
        self.assertNotIn('partial', report[0])

    def test_barrier_on_floating_ground_is_unplaced(self):
        self.live[(10, self.GROUND, 20)] = 'minecraft:air'
        item = {'id': 'hedge', 'role': 'barrier', 'kind': 'hedge', 'cells': [[10, 20]], 'height': 1}
        found, _r, unplaced = dl.place_barriers_from_plan(
            (0, 0), [item], self.world, owned=self.owned, lidar_hm=self.hm, **self.options)
        self.assertEqual(found, {})
        self.assertEqual([u['provenance']['unresolved_reason'] for u in unplaced], ['on road/path/water or no surface'
                                                                                  if False else 'no ground at terrain'])

    def test_carriageway_is_read_at_terrain_not_on_the_roof(self):
        self.roof(y=self.GROUND + 8)
        self.live[(10, self.ROOF - 3, 20)] = 'minecraft:black_concrete'   # a tarmac-coloured deck is not the road
        self.assertFalse(dl.on_carriageway(self.world, 10, 20, self.hm))
        self.live[(10, self.GROUND, 20)] = 'minecraft:black_concrete'
        self.assertEqual(dl.column_ground_kind(self.world, 10, 20, self.hm), dl.BLOCK_KIND.get('black_concrete'))

    def test_join_pieces_has_no_terrain_veto(self):
        found = {(9, self.GROUND + 1, 20): B, (11, self.GROUND + 1, 20): B}

        def can_place(pos, mat):
            return dl.may_join_at(pos, mat, cell=(0, 0), near1=set(), allow_near1_mats=set(),
                                  owned=set(), masked=set(), world=self.world)

        self.assertEqual(dl.join_pieces(found, lambda p: self.world.block(*p), can_place),
                         {(10, self.GROUND + 1, 20): B})

    def test_missing_terrain_keeps_todays_live_surface_for_every_placer(self):
        self.live = {(10, 65, 20): 'minecraft:light_gray_concrete', **{(10, y, 20): 'minecraft:air' for y in range(66, 72)}}
        item = {'x': 10, 'z': 20, 'kind': 'bench'}
        barrier = {'role': 'barrier', 'kind': 'hedge', 'cells': [[10, 20]], 'height': 1}
        self.world.block = lambda x, y, z: self.live.get((x, y, z), 'minecraft:air' if y > 65 else 'minecraft:stone')
        for hm in (None, {'x0': 0, 'z0': 0}, {**self.hm, 'terrain': np.zeros((128, 128), dtype=int)}):
            with self.subTest(hm=hm):
                furniture, report, unplaced = dl.place_furniture(
                    (0, 0), [item], self.world, lidar_hm=hm, owned=set(), **self.options)
                self.assertEqual(set(furniture), {(10, 66, 20), (11, 66, 20)})
                self.assertEqual(unplaced, [])
                self.assertNotIn('on_terrain', report[0])
                barriers, _, unplaced = dl.place_barriers_from_plan(
                    (0, 0), [barrier], self.world, lidar_hm=hm, owned=set(), **self.options)
                self.assertEqual(set(barriers), {(10, 66, 20)})
                self.assertEqual(unplaced, [])


class TestOnCarriageway(unittest.TestCase):
    """Barriers are refused only on the carriageway: tarmac, marking and kerb."""

    def carriageway(self, kinds, at=(10, 20)):
        with mock.patch.object(dl, 'column_ground_kind',
                               side_effect=lambda _w, x, z, _hm=None: kinds.get((x, z))):
            return dl.on_carriageway(mock.Mock(), *at)

    def test_tarmac_marking_and_kerb_are_carriageway(self):
        for kind in ('tarmac', 'mark', 'kerb'):
            self.assertTrue(self.carriageway({(10, 20): kind}), kind)

    def test_paving_brick_and_other_soft_ground_are_not_carriageway(self):
        for kind in ('paving', 'brick', 'grass', 'gravel', 'dirt', None):
            self.assertFalse(self.carriageway({(10, 20): kind}), kind)

    def test_nearby_road_or_paving_does_not_count(self):
        kinds = {(10, 20): 'grass', (11, 20): 'tarmac', (12, 20): 'brick', (10, 21): 'paving'}
        self.assertFalse(self.carriageway(kinds))


class TestEmptyDecorApply(unittest.TestCase):
    """Part (5): --apply with nothing to place still records the decor pass."""

    def test_apply_cell_records_empty_pass_instead_of_exiting(self):
        plan = mock.Mock()
        plan.cells = {}
        plan.name = 'cell_0_0_decor'
        world = mock.Mock()
        mask = {'pass': 'decor', 'cell': [0, 0], 'plan': plan.name, 'count': 0, 'sha256': 'x'}
        apply_calls = []

        def fake_apply(p, **kw):
            apply_calls.append((p, kw))
            return {'planned': 0, 'mismatches': 0}

        with mock.patch('readiness_evidence.require_ready'), \
                mock.patch.dict(os.environ, {'SITE_OWNER': 'test'}), \
                mock.patch('site_kit.Plan', return_value=plan), \
                mock.patch('site_kit.World', return_value=world), \
                mock.patch.object(dl, 'plan_cell', return_value=({}, {'blocks': 0})), \
                mock.patch.object(dl, 'build_mask', return_value=mask) as build_mask, \
                mock.patch('site_kit.apply', side_effect=fake_apply), \
                mock.patch.object(dl, 'is_air', return_value=True), \
                mock.patch.object(dl, 'ignored_builds', return_value=()):
            rc = dl.apply_cell((0, 0))
        self.assertEqual(rc, 0)
        self.assertEqual(len(apply_calls), 1)
        _p, kw = apply_calls[0]
        self.assertEqual(kw.get('stage'), 'decor')
        self.assertEqual(kw.get('cell'), (0, 0))
        self.assertIs(kw.get('mask'), mask)
        build_mask.assert_called_once()


class FakeLive:
    """Live-world stand-in: flat grass at y=64; a block() read outside prefetch is a paced MCP call."""

    def __init__(self):
        self.warmed: set = set()
        self.prefetch_calls = 0
        self.cold_reads = 0
        self.reads = 0

    def prefetch(self, positions):
        self.prefetch_calls += 1
        self.warmed.update(tuple(p) for p in positions)

    def block(self, x, y, z):
        self.reads += 1
        if (x, y, z) not in self.warmed:
            self.cold_reads += 1
        return 'minecraft:grass_block' if y <= 64 else 'minecraft:air'


class TestPrefetchBatching(unittest.TestCase):
    """The live apply must batch its reads: a block() per position is ~1.1 s each."""

    def barrier_items(self):
        # ~200 barrier columns: two long hedges/fences in cell (0, 0) with a gap to join.
        cells = [[x, 10] for x in range(5, 105)] + [[x, 12] for x in range(5, 105)]
        return [{'role': 'barrier', 'kind': 'spruce_fence', 'block': 'spruce_fence', 'height': 1,
                 'id': 'f1', 'cells': cells, 'provenance': {'source': 'map'}}]

    def test_columns_cover_cells_furniture_and_ring(self):
        cols = dl.decor_columns(self.barrier_items(), [{'x': 50, 'z': 50}])
        self.assertIn((5, 10), cols)
        self.assertIn((51, 49), cols)
        self.assertIn((4, 11), cols)                      # ring beside the first piece
        self.assertNotIn((50, 60), cols)

    def test_plan_of_200_placements_makes_bounded_cold_reads(self):
        from pass_mask import clip_to_cell
        items = self.barrier_items()
        w = FakeLive()
        view = dl.snapshot_decor_columns(w, dl.decor_columns(items, []))   # what plan_cell does (#263)
        found, _rep, _un = dl.place_barriers_from_plan(
            (0, 0), items, view, way=set(), near1=set(), owned=set(), masked=set())
        self.assertEqual(len(found), 200)
        joins = dl.join_pieces(found, lambda p: view.block(*p),
                               lambda pos, mat='': dl.is_air(view.block(*pos)), {})
        found.update(joins)
        placed, _ = clip_to_cell(found, 0, 0)
        w.prefetch(placed)                                # what apply_cell does before build_mask
        self.assertTrue(all(dl.is_air(w.block(*p)) for p in placed))
        self.assertGreater(w.reads, 1000)                 # many block() reads in total ...
        self.assertLessEqual(w.cold_reads, 5)             # ... almost all served from prefetch
        self.assertLessEqual(w.prefetch_calls, 20)

    def test_apply_cell_prefetches_placements_for_mask(self):
        plan = mock.Mock()
        plan.name = 'x_decor'
        w = FakeLive()
        placed = {(1, 65, 1): 'spruce_fence', (2, 65, 1): 'spruce_fence'}
        mask = {'pass': 'decor', 'cell': [0, 0], 'plan': plan.name, 'count': 2, 'sha256': 'x'}
        with mock.patch('readiness_evidence.require_ready'), \
                mock.patch.dict(os.environ, {'SITE_OWNER': 'test'}), \
                mock.patch.object(dl, 'Plan', return_value=plan), \
                mock.patch.object(dl, 'World', return_value=w), \
                mock.patch.object(dl, 'plan_cell', return_value=(placed, {'blocks': 2})), \
                mock.patch('site_kit.apply', return_value={'planned': 2, 'mismatches': 0}), \
                mock.patch.object(dl, 'ignored_builds', return_value=()):
            self.assertEqual(dl.apply_cell((0, 0)), 0)
        self.assertEqual(w.cold_reads, 0)
        self.assertEqual(w.warmed, set(placed))


class CappedLive:
    """LiveBlocks stand-in: flat grass at y=64, same cache cap and clear-on-overflow, counts section scans."""

    CAP = 65536
    EDGE = 16

    def __init__(self):
        self.cache: dict = {}
        self.scans: dict = {}                  # section (or box) -> times scanned
        self.box_scans: list = []              # (lo, hi) of each prefetch scan
        self.pos_scans: dict = {}              # position -> times fetched by prefetch

    def _scan(self, section, positions):
        self.scans[section] = self.scans.get(section, 0) + 1
        for p in positions:
            self.cache[p] = 'minecraft:grass_block' if p[1] <= 64 else 'minecraft:air'

    @staticmethod
    def _section(p):
        return (p[0] >> 4, p[1] >> 4, p[2] >> 4)

    def prefetch(self, positions):             # LiveBlocks.read_many: one scan per capped box
        from block_store import scan_tiles
        batch = [tuple(p) for p in positions]
        if len(self.cache) + len(batch) > self.CAP:
            self.cache.clear()
        need = [p for p in batch if p not in self.cache]
        if not need:
            return
        xs, ys, zs = zip(*need)
        for lo, hi in scan_tiles(min(xs), min(ys), min(zs), max(xs), max(ys), max(zs)):
            self.box_scans.append((lo, hi))
            self.scans[('box', len(self.box_scans))] = 1
            for p in need:
                if all(lo[i] <= p[i] <= hi[i] for i in range(3)):
                    self.cache[p] = 'minecraft:grass_block' if p[1] <= 64 else 'minecraft:air'
                    self.pos_scans[p] = self.pos_scans.get(p, 0) + 1

    def block(self, x, y, z):                  # LiveBlocks.read
        p = (x, y, z)
        if p not in self.cache:
            if len(self.cache) + self.EDGE ** 3 > self.CAP:
                self.cache.clear()
            sec = self._section(p)
            self._scan(sec, [(sec[0] * 16 + a, sec[1] * 16 + b, sec[2] * 16 + c)
                             for a in range(16) for b in range(16) for c in range(16)])
        return self.cache[p]

    @property
    def total_scans(self):
        return sum(self.scans.values())


class TestChunkedSnapshot(unittest.TestCase):
    """A long fence must not thrash the live cache."""

    def items(self):
        cells = [[x, z] for z in (10, 40, 70, 100) for x in range(2, 126)]
        return [{'role': 'barrier', 'kind': 'spruce_fence', 'block': 'spruce_fence', 'height': 2,
                 'id': 'f1', 'cells': cells, 'provenance': {'source': 'map'}}]

    def plan(self, w, items, view):
        found, rep, un = dl.place_barriers_from_plan(
            (0, 0), items, view, way=set(), near1=set(), owned=set(), masked=set())
        return found, rep, un

    def test_snapshot_bounds_cold_scans_and_keeps_placements(self):
        items = self.items()
        cols = dl.decor_columns(items, [])
        self.assertGreater(len(cols) * 90, 65536)                # more columns than one scan can hold

        baseline = FakeLive()                                   # direct reads, no cache cap
        before = self.plan(baseline, items, baseline)

        live = CappedLive()                                     # chunk-wise snapshot
        view = dl.snapshot_decor_columns(live, cols)
        after = self.plan(live, items, view)

        self.assertEqual(len(after[0]), 4 * 124 * 2)
        self.assertEqual(after, before)                          # same placements and reports
        chunks = {(x >> 4, z >> 4) for x, z in cols}
        self.assertLessEqual(max(live.scans.values()), 1)        # no section or box scanned twice
        self.assertLessEqual(max(live.pos_scans.values()), 1)    # every position fetched once
        self.assertLessEqual(live.total_scans, len(chunks) * 7)  # y 31..120 spans 7 sections
        self.assertLess(len(live.box_scans), len(chunks))        # fewer scans than one per chunk (#263)
        for lo, hi in live.box_scans:
            vol = (hi[0] - lo[0] + 1) * (hi[1] - lo[1] + 1) * (hi[2] - lo[2] + 1)
            self.assertLessEqual(vol, 65536)                     # MCP volume cap

    def test_groups_bound_volume_and_cover_every_column(self):
        cols = {(x, z) for x in range(0, 132) for z in range(0, 132)}
        groups = dl.snapshot_groups(cols, 90)
        self.assertEqual(sorted(c for g in groups for c in g), sorted(cols))
        for g in groups:
            xs, zs = [c[0] for c in g], [c[1] for c in g]
            self.assertLessEqual((max(xs) - min(xs) + 1) * (max(zs) - min(zs) + 1) * 90, 65536)
        self.assertLessEqual(len(groups), 9 * 3 + 9)             # 81 chunks; was one scan each
        self.assertLess(len(groups), 81 * 0.5)

    def test_sparse_columns_do_not_share_a_big_empty_box(self):
        groups = dl.snapshot_groups({(0, 0), (500, 500), (2000, 0)}, 90)
        self.assertEqual(len(groups), 3)

    def test_outbuilding_and_fence_columns_both_snapshotted(self):
        w = CappedLive()
        cols = {(x, 10) for x in range(2, 126)} | {(60, z) for z in range(20, 40)}
        view = dl.snapshot_decor_columns(w, cols)
        self.assertEqual(view.block(60, 64, 30), 'minecraft:grass_block')
        before = w.total_scans
        for x, z in cols:
            view.block(x, 70, z)
        self.assertEqual(w.total_scans, before)                  # all served from the snapshot

    def test_view_falls_through_outside_snapshot(self):
        w = CappedLive()
        view = dl.snapshot_decor_columns(w, {(5, 5)})
        self.assertEqual(view.block(5, 64, 5), 'minecraft:grass_block')
        self.assertEqual(view.block(900, 70, 900), 'minecraft:air')   # not snapshotted: live read

    def test_world_without_prefetch_is_returned_unchanged(self):
        w = object()
        self.assertIs(dl.snapshot_decor_columns(w, {(0, 0)}), w)


class HouseBoundaryPlacement(unittest.TestCase):
    """A boundary recorded for one house may stand beside a building, never on it or in its doorway (#673)."""
    GROUND = 64
    CELLS = [[x, 20] for x in range(10, 16)]

    def item(self, layer='property', **extra):
        return {'id': 'garden-1-front', 'role': 'barrier', 'kind': 'brick_wall', 'block': 'brick_wall', 'height': 2,
                'cells': self.CELLS, 'allow_against_build': layer == 'property',
                'scope': {'street': 'Test Road', 'property': '7', 'layer': layer},
                'provenance': {'source': 'photo_read', 'confidence': 'medium', 'evidence_ids': ['f1'],
                               'unresolved_reason': ''}, **extra}

    def place(self, item, live=None, **options):
        live = live or {}
        world = types.SimpleNamespace(block=lambda x, y, z: live.get(
            (x, y, z), 'minecraft:grass_block' if y == self.GROUND else
            'minecraft:dirt' if y < self.GROUND else 'minecraft:air'))
        near = options.pop('near', {(12, 21)})
        near1 = {(x + a, z + b) for x, z in near for a in (-1, 0, 1) for b in (-1, 0, 1)}
        found, report, unplaced = dl.place_barriers_from_plan(
            (0, 0), [item], world, **{'way': set(), 'near1': near1, 'owned': set(), 'masked': {}, 'built': near, **options})
        return {(x, z) for x, _y, z in found}, report, [
            (tuple(u['cells'][0]), u['provenance']['unresolved_reason']) for u in unplaced]

    def test_house_boundary_stands_beside_a_building(self):
        placed, _r, refused = self.place(self.item())
        self.assertEqual((placed, refused), ({(x, 20) for x in range(10, 16)}, []))

    def test_other_boundaries_still_keep_one_block_off(self):
        for layer in ('street', 'class', 'district', 'aerial'):
            placed, _r, refused = self.place(self.item(layer))
            self.assertEqual(placed, {(10, 20), (14, 20), (15, 20)}, layer)
            self.assertEqual(refused, [((x, 20), 'against build') for x in (11, 12, 13)], layer)

    def test_house_boundary_never_takes_a_building_door_way_or_owned_column(self):
        carriageway = {(13, self.GROUND, 20): 'minecraft:gray_concrete'}
        placed, _r, refused = self.place(
            self.item(), live=carriageway, near={(10, 20), (12, 21)}, entrances={(11, 20)}, way={(12, 20)},
            keep_clear={(14, 20)}, owned={(15, self.GROUND + i, 20) for i in (1, 2)})
        self.assertEqual(placed, set())
        reasons = dict(refused)
        self.assertEqual(reasons[10, 20], 'on a built feature')
        self.assertEqual(reasons[11, 20], 'in front of a door')
        self.assertIn('path', reasons[12, 20])
        self.assertEqual(reasons[13, 20], 'on carriageway')
        self.assertEqual(reasons[14, 20], 'outbuilding doorway')
        self.assertIn((15, 20), reasons)

    def test_entrance_columns_are_doorways_and_the_foot_of_their_steps(self):
        ground = 64
        states = {
            (10, ground + 2, 10): 'minecraft:oak_door[facing=south,half=lower,open=false]',
            (10, ground + 3, 10): 'minecraft:oak_door[facing=south,half=upper,open=false]',
            (10, ground + 1, 8): 'minecraft:stone_stairs[facing=south,half=bottom,shape=straight]',
            (30, ground + 1, 8): 'minecraft:stone_stairs[facing=south,half=bottom,shape=straight]',     # a sill
            (11, ground + 1, 9): 'minecraft:stone_stairs[facing=south,half=top,shape=straight]',        # upside down
            (20, ground + 9, 10): 'minecraft:oak_door[facing=east,half=lower,open=false]',              # a balcony
        }
        with mock.patch('surface_probe.terrain_y', return_value=ground):
            self.assertEqual(dl.entrance_columns(states), {(10, 9), (10, 11), (10, 7)})

    def test_the_approach_step_out_lowers_is_left_open(self):
        from types import SimpleNamespace
        from site_kit import full
        import stoop

        # #747: ground one above the door floor y64; step_out lowers it and ends in a ledge stair
        live = SimpleNamespace(block=lambda x, y, z: 'minecraft:grass_block' if y <= 65 else 'minecraft:air')
        build = SimpleNamespace(live=live, p=SimpleNamespace(cells={}), owner={}, foreign=set(),
                                spec={'step_max': 13, 'ledge_stair': True})
        states = {(10, 65, 10): 'minecraft:oak_door[facing=south,half=lower,open=false]',
                  (10, 64, 11): 'minecraft:smooth_stone'}
        stoop.step_out(build, (10, 11), 'S', 64, lambda x, y, z, st: states.__setitem__((x, y, z), full(st)))
        with mock.patch('surface_probe.terrain_y', return_value=65):
            columns = dl.entrance_columns(states)
        self.assertLessEqual({(10, z) for z in range(11, 17)}, columns)

    def flight(self, door_y, treads, facing='south'):
        """Entrance columns for a door at (10, door_y, 10) and ``treads`` {z: (y, block state)}."""
        states = {(10, door_y, 10): f'minecraft:oak_door[facing={facing},half=lower,open=false]',
                  (10, door_y + 1, 10): f'minecraft:oak_door[facing={facing},half=upper,open=false]'}
        states.update({(10, y, z): state for z, (y, state) in treads.items()})
        with mock.patch('surface_probe.terrain_y', return_value=self.GROUND):
            return dl.entrance_columns(states)

    STAIR = 'minecraft:stone_stairs[facing=north,half=bottom,shape=straight]'     # rises back to the door

    def test_high_door_flight_is_left_open_to_its_foot(self):
        g = self.GROUND
        treads = {10 + k: (g + 5 - k, self.STAIR) for k in range(1, 5)}            # door 5 up, 4 steps
        expected = {(10, z) for z in range(11, 16)}
        self.assertEqual(self.flight(g + 5, treads), expected)
        self.assertEqual(self.flight(g + 5, treads, facing='north'), expected)    # a door state facing inward
        placed, _r, refused = self.place(
            self.item(cells=[[10, 15], [11, 15]]), near=set(), entrances=expected)
        self.assertEqual((placed, refused), ({(11, 15)}, [((10, 15), 'in front of a door')]))

    def test_slab_steps_are_followed_to_their_foot(self):
        g = self.GROUND
        low, high = 'minecraft:stone_slab[type=bottom]', 'minecraft:stone_slab[type=top]'
        treads = {11: (g + 3, low), 12: (g + 2, high), 13: (g + 2, low), 14: (g + 1, high), 15: (g + 1, low)}
        self.assertEqual(self.flight(g + 4, treads), {(10, z) for z in range(11, 17)})

    def test_steps_beyond_a_long_landing_are_followed(self):
        g = self.GROUND
        treads = {z: (g + 2, 'minecraft:stone_bricks') for z in range(11, 16)}
        treads[16] = (g + 1, self.STAIR)
        self.assertLessEqual({(10, 16), (10, 17)}, self.flight(g + 3, treads))
        treads[14] = (g + 3, 'minecraft:stone_bricks')                              # a wall across the path
        treads[15] = (g + 4, 'minecraft:stone_bricks')
        self.assertNotIn((10, 17), self.flight(g + 3, treads))

    def test_floors_and_stairs_that_do_not_reach_the_ground_are_not_a_flight(self):
        g = self.GROUND
        balcony = {11: (g + 8, 'minecraft:stone_slab[type=bottom]'), 12: (g + 8, 'minecraft:stone_slab[type=bottom]')}
        self.assertEqual(self.flight(g + 9, balcony), set())
        self.assertEqual(self.flight(g + 9, {11: (g + 8, self.STAIR), 12: (g + 7, self.STAIR)}), set())
        eave = 'minecraft:stone_stairs[facing=south,half=bottom,shape=straight]'    # rises away from the door
        self.assertEqual(self.flight(g + 5, {10 + k: (g + 5 - k, eave) for k in range(1, 5)}), set())

    def test_joins_keep_off_the_columns_in_front_of_a_door(self):
        ground = self.GROUND
        world = types.SimpleNamespace(block=lambda x, y, z: 'minecraft:grass_block' if y <= ground
                                      else 'minecraft:air')
        vmap = types.SimpleNamespace(**{k: set() for k in
            ('road', 'feat', 'water', 'water_line', 'hedge', 'wall', 'fence', 'marks', 'open_paved')},
            furniture=[], road_lines=[], path_lines=[])
        door = {(11, ground + 1, 21): 'minecraft:oak_door[facing=south,half=lower,open=false]'}

        def planned(layer):
            item = self.item(layer, cells=[[10, 20], [12, 20]], allow_against_build=True, height=1)
            with mock.patch('ground_sources.OSMGround', return_value=vmap), \
                    mock.patch('osm_footprints.OSMIndex', return_value=mock.Mock(cells=lambda: {}, buildings={})), \
                    mock.patch('layer_common.railway_reserved_columns', return_value=set()), \
                    mock.patch.object(dl, 'neighbour_owned', return_value=set(door)), \
                    mock.patch.object(dl, 'neighbour_owned_states', return_value=door), \
                    mock.patch.object(dl, 'ignored_builds', return_value=frozenset()), \
                    mock.patch.object(dl, 'load_masked_positions', return_value={}), \
                    mock.patch.object(dl.dplan, 'land_class_columns', return_value={}), \
                    mock.patch.object(dl.dplan, 'build_decor_plan', return_value={'items': [item]}), \
                    mock.patch.object(dl.ob, 'mapped_outbuilding_footprints', return_value=[]), \
                    mock.patch.object(dl.ob, 'lidar_rise', return_value=None), \
                    mock.patch.object(dl.sf, 'rejected_items', return_value=[]), \
                    mock.patch.object(dl.sf, 'designer_items', return_value=[]), \
                    mock.patch.object(dl.sf, 'designer_observations', return_value=[]), \
                    mock.patch('lidar_heightmap.reference_world', return_value=mock.Mock(heightmap=lambda c: None)):
                found, _stats = dl.plan_cell((0, 0), Plan('joins'), world)
            return {(x, z) for x, _y, z in found}

        self.assertEqual(planned('property'), {(10, 20), (12, 20)})
        # Without a house override no door column is read, so the join is made as before.
        self.assertEqual(planned('street'), {(10, 20), (11, 20), (12, 20)})

    def test_refusal_rows_name_the_boundary_layer(self):
        import io
        from contextlib import redirect_stdout
        unplaced = [dl.dplan.mark_unplaced(self.item(layer, cells=[[x, 20]]), 'against build')
                    for x, layer in enumerate(('property', 'class'))]
        rows = dl.boundary_refusals([], unplaced)
        self.assertEqual([r['layer'] for r in rows], ['class', 'property'])
        out = io.StringIO()
        with redirect_stdout(out):
            dl.print_boundary_refusals(rows)
        self.assertIn('2 on 1 frontages', out.getvalue())
        self.assertIn('Test Road 7 [class]: 1 of 1', out.getvalue())
        self.assertIn('Test Road 7 [property]: 1 of 1', out.getvalue())

    def test_eaves_and_foundations_leave_room_for_a_wall(self):
        ground = 64
        states = {(1, ground + 4, 0): 'minecraft:brick_stairs', (2, ground - 1, 0): 'minecraft:stone',
                  (3, ground, 0): 'minecraft:stone', (4, ground + 3, 0): 'minecraft:bricks'}
        with mock.patch('surface_probe.terrain_y', return_value=ground):
            self.assertEqual(dl.standing_columns(states), {(3, 0), (4, 0)})

    def test_refusals_are_counted_per_property_without_the_next_cell(self):
        import io
        from contextlib import redirect_stdout
        item = {**self.item(), 'cells': [[x, 20] for x in range(120, 132)]}
        near1 = {(124, 20), (125, 20), (126, 20)}
        world = types.SimpleNamespace(block=lambda x, y, z: 'minecraft:grass_block' if y == self.GROUND else
                                      'minecraft:dirt' if y < self.GROUND else 'minecraft:air')
        _f, report, unplaced = dl.place_barriers_from_plan(
            (0, 0), [item], world, way={(120, 20)}, near1=near1, owned=set(), masked={}, entrances={(124, 20)})
        rows = dl.boundary_refusals(report, unplaced)
        self.assertEqual([(r['street'], r['property'], r['planned']) for r in rows], [('Test Road', '7', 8)])
        self.assertEqual(sorted(rows[0]['refused'].values()), [1, 1])
        out = io.StringIO()
        with redirect_stdout(out):
            dl.print_boundary_refusals(rows)
        self.assertIn('refused boundary columns: 2 on 1 frontages', out.getvalue())
        self.assertIn('Test Road 7 [property]: 2 of 8 (', out.getvalue())
        self.assertIn('in front of a door 1', out.getvalue())
        self.assertEqual(dl.boundary_refusals(report, []), [])


if __name__ == '__main__':
    unittest.main()


class TestReporting(unittest.TestCase):
    def test_summary_is_bounded_but_full_hedge_exclusions_are_saved(self):
        import io
        import json
        import tempfile
        from contextlib import redirect_stdout
        from pathlib import Path
        from layer_reports import write_report
        items = [{'id': f'hedge-{n}', 'kind': 'hedge',
                  'provenance': {'unresolved_reason': 'feature above terrain'}} for n in range(40)]
        stats = {'blocks': 0, 'unplaced_items': items}
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(dl, 'plan_cell', return_value=({}, stats)), \
                mock.patch('site_kit.fresh_planning_world'), \
                mock.patch('layer_reports.write_report', side_effect=lambda n, r, **kw: write_report(n, r, Path(tmp), **kw)), \
                redirect_stdout(io.StringIO()) as output:
            self.assertEqual(dl.run((0, 0)), 0)
            saved = json.loads((Path(tmp) / 'cell_0_0_decor-dry-report.json').read_text())
            self.assertEqual(saved['stats']['unplaced_items'], items)
        self.assertIn("'feature above terrain': 40", output.getvalue())
        self.assertIn('full report:', output.getvalue())
        self.assertIn('empty decor plan', output.getvalue())
        self.assertNotIn('hedge-39', output.getvalue())
        self.assertLess(len(output.getvalue().splitlines()), 10)

    def test_partial_barrier_records_each_excluded_position_without_changing_placement(self):
        world = mock.Mock()
        world.block.return_value = 'minecraft:air'
        item = {'id': 'hedge', 'role': 'barrier', 'kind': 'hedge', 'height': 2, 'cells': [[10, 20]]}
        with mock.patch('surface_probe.surface_y', return_value=(64, 'grass_block')), \
                mock.patch.object(dl, 'on_carriageway', return_value=False):
            found, report, unplaced = dl.place_barriers_from_plan(
                (0, 0), [item], world, way=set(), near1=set(), owned={(10, 65, 20)}, masked={})
        self.assertEqual(set(found), {(10, 66, 20)})
        self.assertEqual(unplaced, [])
        self.assertEqual(report[0]['placed_positions'], [[10, 66, 20]])
        self.assertEqual(report[0]['excluded_positions'], [{'position': [10, 65, 20], 'reason': 'owned block'}])


class GardenPlacementProvenanceTest(unittest.TestCase):
    def test_placed_report_retains_scope_reason_and_evidence(self):
        item = {'id': 'front-7', 'role': 'barrier', 'kind': 'hedge', 'height': 2,
                'cells': [[10, 20]], 'scope': {'street': 'Test Road', 'property': '7', 'layer': 'street'},
                'reason': 'same-street convention',
                'provenance': {'source': 'inference', 'confidence': 'medium',
                               'evidence_ids': ['street-photo'], 'unresolved_reason': ''}}
        world = mock.Mock()
        world.block.side_effect = lambda x, y, z: 'minecraft:stone' if y <= 64 else 'minecraft:air'
        with mock.patch('surface_probe.surface_y', return_value=(64, 'stone')):
            _, rows, _ = dl.place_barriers_from_plan((0, 0), [item], world, way=set(),
                                                    near1=set(), owned=set(), masked=set())
        self.assertEqual(len(rows), 1)
        for key in ('provenance', 'scope', 'reason'):
            self.assertEqual(rows[0][key], item[key])


class ShelfFencePlacementTest(unittest.TestCase):
    """#272: plank_fence columns are written as facing shelves; no facing keeps the solid plank."""

    def _place(self, item, **kw):
        world = mock.Mock()
        world.block.side_effect = lambda x, y, z: 'minecraft:stone' if y <= 64 else 'minecraft:air'
        with mock.patch('surface_probe.surface_y', return_value=(64, 'stone')), \
                mock.patch.object(dl, 'on_carriageway', return_value=False):
            return dl.place_barriers_from_plan((0, 0), [item], world, way=set(), near1=set(),
                                               owned=set(), masked=set(), **kw)

    @staticmethod
    def _item(**extra):
        return {'id': 'p', 'role': 'barrier', 'kind': 'plank_fence', 'block': 'oak_planks', 'height': 1,
                'cells': [[10, 20], [11, 20], [12, 20]], **extra}

    def test_front_run_writes_the_exact_shelf_state(self):
        item = self._item(facing={'10,20': 'north', '11,20': 'north', '12,20': 'north'},
                          facing_basis={'10,20': 'street', '11,20': 'street', '12,20': 'street'})
        found, rows, _ = self._place(item)
        self.assertEqual(set(found.values()), {'oak_shelf[facing=north]'})
        self.assertEqual(rows[0]['facing'], 'north')
        self.assertEqual(rows[0]['facing_basis'], 'street')

    def test_corner_columns_keep_their_own_facing_and_tone(self):
        item = self._item(block='pale_oak_planks',
                          facing={'10,20': 'north', '11,20': 'north', '12,20': 'east'})
        found, _, _ = self._place(item)
        self.assertEqual(found[(10, 65, 20)], 'pale_oak_shelf[facing=north]')
        self.assertEqual(found[(12, 65, 20)], 'pale_oak_shelf[facing=east]')

    def test_opening_columns_are_simply_absent(self):
        item = self._item(facing={'10,20': 'north', '12,20': 'north'})
        item['cells'] = [[10, 20], [12, 20]]                       # entrance gap at 11 already removed
        found, _, _ = self._place(item)
        self.assertEqual({p[0] for p in found}, {10, 12})

    def test_no_outward_evidence_falls_back_to_the_solid_plank_labelled(self):
        found, rows, _ = self._place(self._item(facing={'10,20': 'north'}))
        self.assertEqual(found[(10, 65, 20)], 'oak_shelf[facing=north]')
        self.assertEqual(found[(11, 65, 20)], 'oak_planks')
        self.assertIsNone(rows[1]['facing'])
        self.assertIn('solid plank', rows[1]['facing_basis'])

    def test_other_barrier_kinds_are_unchanged(self):
        item = {'id': 'h', 'role': 'barrier', 'kind': 'hedge', 'height': 1, 'cells': [[10, 20]]}
        found, rows, _ = self._place(item)
        self.assertEqual(set(found.values()), {bv.HEDGE_BLOCK})
        self.assertNotIn('facing', rows[0])


class PicketKeepsFenceBlockTest(ShelfFencePlacementTest):
    def test_picket_fence_places_the_plain_fence_block_even_with_a_facing(self):
        item = {'id': 'f', 'role': 'barrier', 'kind': 'spruce_fence', 'block': 'oak_fence', 'height': 1,
                'cells': [[10, 20]], 'facing': {'10,20': 'north'}}
        found, rows, _ = self._place(item)
        self.assertEqual(set(found.values()), {'oak_fence'})
        self.assertNotIn('state', rows[0])

    def test_panel_output_is_unchanged_by_a_picket_beside_it(self):
        panel = self._item(facing={'10,20': 'north'}); panel['cells'] = [[10, 20]]
        alone, _, _ = self._place(panel)
        picket = {'id': 'f', 'role': 'barrier', 'kind': 'spruce_fence', 'block': 'oak_fence', 'height': 1,
                  'cells': [[13, 20]]}
        both = {**self._place(panel)[0], **self._place(picket)[0]}
        self.assertEqual(both[(10, 65, 20)], alone[(10, 65, 20)])


class TestDryRunUndo(unittest.TestCase):
    """Built decor is previewed against a simulated undo; apply artifacts survive."""

    def test_built_cell_matches_empty_world_and_preserves_apply_artifacts(self):
        import io
        import json
        import tempfile
        import types
        from contextlib import ExitStack, redirect_stdout
        from pathlib import Path
        from layer_reports import artifact_path
        from pass_mask import build_mask, write_mask
        from site_kit import Plan

        class Ground:
            def __init__(self, blocks=None):
                self.blocks = blocks or {}

            def block(self, x, y, z):
                return self.blocks.get((x, y, z), 'minecraft:grass_block' if y <= 64 else 'minecraft:air')

        empty = Ground()
        item = {'id': 'front', 'role': 'barrier', 'kind': 'hedge', 'height': 2, 'cells': [[10, 20], [11, 20]]}
        vmap = types.SimpleNamespace(**{k: set() for k in
            ('road', 'feat', 'water', 'water_line', 'hedge', 'wall', 'fence', 'marks', 'open_paved')},
            furniture=[], road_lines=[], path_lines=[])
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack, redirect_stdout(io.StringIO()):
            directory = Path(tmp)
            masks = directory / 'masks'
            masks.mkdir()
            stack.enter_context(mock.patch('pass_mask.MASK_DIR', masks))
            stack.enter_context(mock.patch('ground_sources.OSMGround', return_value=vmap))
            stack.enter_context(mock.patch('osm_footprints.OSMIndex', return_value=mock.Mock(cells=lambda: {}, buildings={})))
            stack.enter_context(mock.patch.object(dl, 'neighbour_owned', return_value=set()))
            stack.enter_context(mock.patch.object(dl, 'load_masked_positions', return_value={}))
            stack.enter_context(mock.patch.object(dl.dplan, 'land_class_columns', return_value={}))
            stack.enter_context(mock.patch.object(dl.dplan, 'build_decor_plan', return_value={'items': [item]}))
            stack.enter_context(mock.patch.object(dl.ob, 'mapped_outbuilding_footprints', return_value=[]))
            stack.enter_context(mock.patch.object(dl.ob, 'lidar_rise', return_value=None))
            stack.enter_context(mock.patch.object(dl.sf, 'designer_items', return_value=[]))
            stack.enter_context(mock.patch.object(dl.sf, 'designer_observations', return_value=[]))
            stack.enter_context(mock.patch('lidar_heightmap.reference_world', return_value=mock.Mock(heightmap=lambda c: None)))
            expected, _ = dl.plan_cell((0, 0), Plan('empty'), empty)
            self.assertGreater(len(expected), 0)
            write_mask(build_mask('decor', (0, 0), 'old', expected, lambda p: True), masks)
            built = Ground({p: 'minecraft:' + b for p, b in expected.items()})
            from place_config import plan_name
            name = plan_name((0, 0), 'decor')
            originals = {directory / f'{name}-{suffix}': b'last apply' for suffix in ('report.json', 'preview.png')}
            for path, data in originals.items():
                path.write_bytes(data)
            stack.enter_context(mock.patch('site_kit.fresh_planning_world', return_value=built))
            apply = stack.enter_context(mock.patch('site_kit.apply', return_value={}))
            stack.enter_context(mock.patch('layer_reports.artifact_path', side_effect=lambda n, a, **kw:
                artifact_path(n, a, **{**kw, 'directory': directory})))
            self.assertEqual(dl.run((0, 0)), 0)
            report = json.loads((directory / f'{name}-dry-report.json').read_text())
            self.assertEqual(report['placement_positions'], len(expected))
            self.assertEqual(report['stats']['unplaced_items'], [])
            self.assertTrue((directory / f'{name}-dry-preview.png').exists())
            apply.assert_called_once()
            # #501: dry-run uses the decor stage so readiness matches apply (no false feature gap).
            self.assertEqual(apply.call_args.kwargs.get('stage'), 'decor')
            self.assertEqual(apply.call_args.kwargs.get('cell'), (0, 0))
            for path, data in originals.items():
                self.assertEqual(path.read_bytes(), data)

    def test_refusal_preview_plans_the_partial_undo_or_says_the_count_is_not_known(self):
        import io
        import tempfile
        from contextlib import redirect_stdout
        from pathlib import Path
        from pass_mask import build_mask, write_mask

        kept, drifted = (10, 65, 20), (11, 65, 20)
        live = types.SimpleNamespace(block=lambda *p: {kept: 'minecraft:oak_leaves',
                                                       drifted: 'minecraft:stone'}.get(p, 'minecraft:air'))
        planned = {'barrier_report': [], 'unplaced_items': []}
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            write_mask(build_mask('decor', (0, 0), 'old', {kept: 'oak_leaves', drifted: 'oak_leaves'},
                                  lambda p: True), directory)
            with mock.patch('pass_mask.MASK_DIR', directory), \
                    mock.patch.object(dl, 'plan_cell', return_value=({}, planned)) as planner:
                with redirect_stdout(io.StringIO()) as output:
                    dl.preview_boundary_refusals((0, 0), live)
                planner.assert_not_called()
                self.assertIn('refused boundary columns not known: 1 decor undo conflicts', output.getvalue())
                with redirect_stdout(io.StringIO()) as output:
                    dl.preview_boundary_refusals((0, 0), live, skip_changed=True)
            world = planner.call_args.args[2]
            self.assertEqual((world.block(*kept), world.block(*drifted)), ('minecraft:air', 'minecraft:stone'))
            self.assertEqual(planner.call_args.kwargs['masked'], {})
            self.assertIn('planned against the partial undo', output.getvalue())
            self.assertIn('refused boundary columns: 0 on 0 frontages', output.getvalue())

    def test_conflicting_undo_is_reported_and_world_is_unchanged(self):
        import io
        import tempfile
        from contextlib import redirect_stdout
        from pathlib import Path
        from pass_mask import build_mask, write_mask

        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()) as output:
            directory = Path(tmp)
            pos = (10, 65, 20)
            write_mask(build_mask('decor', (0, 0), 'old', {pos: 'oak_leaves'}, lambda p: True), directory)
            live = mock.Mock(block=lambda *p: 'minecraft:stone')
            with mock.patch('pass_mask.MASK_DIR', directory), \
                    mock.patch('site_kit.fresh_planning_world', return_value=live), \
                    mock.patch('layer_reports.write_report'), \
                    mock.patch.object(dl, 'plan_cell', return_value=({}, {'blocks': 0})) as planner:
                self.assertEqual(dl.run((0, 0)), 0)
            self.assertIs(planner.call_args.args[2], live)
            self.assertIn(pos, planner.call_args.kwargs['masked'])
            self.assertIn('undo conflicts; planning against the unmodified world', output.getvalue())


class TestWoodlandDecor(unittest.TestCase):
    """Woodland understorey bushes and ground cover inside wood polygons (#351)."""

    SIDE = 64
    CELL = (0, 0)
    GY = 40

    def square(self, *, trunks=(), crowns=(), extra=None):
        cols = [(x, z) for x in range(self.SIDE) for z in range(self.SIDE)]
        blocks = {}
        for x, z in cols:
            blocks[(x, self.GY, z)] = 'grass_block'
            blocks[(x, self.GY - 1, z)] = 'stone'
            for y in range(self.GY + 1, self.GY + 5):
                blocks[(x, y, z)] = 'air'
        for x, z in trunks:
            blocks[(x, self.GY + 1, z)] = 'oak_log'
            blocks[(x, self.GY + 2, z)] = 'oak_log'
        for x, z in crowns:
            blocks[(x, self.GY + 1, z)] = 'oak_leaves[persistent=true]'
            blocks[(x, self.GY + 2, z)] = 'oak_leaves[persistent=true]'
        if extra:
            blocks.update(extra)
        plan = Plan('woodland-decor-test')
        world = World(store=MemoryBlocks(blocks, default='air'))
        return cols, plan, world

    def place(self, plan, world, columns, **kwargs):
        return dl.plan_woodland_decor(plan, world, self.CELL, columns, **kwargs)

    def test_shares_exclusions_air_and_seed(self):
        cols, plan, world = self.square(trunks=((10, 10),), crowns=((11, 11),))
        columns = {q: 'natural' for q in cols}
        held = {(10, 10), (11, 11), (12, 12), (13, 13), (14, 14), (15, 15)}
        found, report = self.place(
            plan, world, columns,
            owned={(12, self.GY, 12)},
            masked={(13, self.GY + 1, 13): 'trees 0,0'},
            clear={(14, 14)},
            way={(15, 15)},
            near1={(16, 16)},
        )
        free = [q for q in cols if q not in held and q != (16, 16)]
        placed_cols = {(p[0], p[2]) for p in found}
        self.assertTrue(placed_cols)
        self.assertTrue(placed_cols.isdisjoint(held | {(16, 16)}))
        self.assertNotIn((10, self.GY + 1, 10), found)
        self.assertNotIn((11, self.GY + 1, 11), found)
        n = len(free)
        self.assertAlmostEqual(report['bushes'] / n, 0.07, delta=0.03)
        self.assertAlmostEqual(report['fern'] / n, 0.15, delta=0.04)
        self.assertAlmostEqual(report['short_grass'] / n, 0.08, delta=0.03)
        self.assertAlmostEqual(report['short_dry_grass'] / n, 0.03, delta=0.02)
        self.assertAlmostEqual(report['tall_dry_grass'] / n, 0.02, delta=0.02)
        self.assertEqual(report['leaf_litter'], 0)
        self.assertEqual(report['large_fern'], 0)
        for pos, block in found.items():
            self.assertGreaterEqual(pos[1], self.GY + 1)
            live = world.block(*pos)
            self.assertTrue(dl.is_air(live), msg=f'{pos} was {live}')
        for item in report['items']:
            self.assertEqual(item['provenance']['source'], 'inference')
            self.assertIn('#351', item['label'])
        again_cols, again_plan, again_world = self.square(trunks=((10, 10),), crowns=((11, 11),))
        again_found, again = self.place(
            again_plan, again_world, {q: 'natural' for q in again_cols},
            owned={(12, self.GY, 12)},
            masked={(13, self.GY + 1, 13): 'trees 0,0'},
            clear={(14, 14)},
            way={(15, 15)},
            near1={(16, 16)},
        )
        self.assertEqual(again, report)
        self.assertEqual(again_found, found)
        self.assertEqual(again_plan.cells, plan.cells)

    def test_outside_wood_and_key_off(self):
        cols, plan, world = self.square()
        wood = {(x, z) for x in range(32) for z in range(32)}
        outside = {(x, z) for x in range(40, 56) for z in range(40, 56)}
        found, report = self.place(plan, world, {q: 'natural' for q in wood})
        self.assertTrue(report['bushes'] + report['fern'] + report['short_grass'] > 0)
        self.assertTrue(all((p[0], p[2]) in wood for p in found))
        self.assertFalse(any((p[0], p[2]) in outside for p in found))
        empty_plan = Plan('woodland-off')
        none, report_off = self.place(empty_plan, world, {})
        self.assertEqual(none, {})
        self.assertEqual(report_off['bushes'], 0)
        with mock.patch('land_use.woodland_decor', return_value=None):
            silent, report_silent = self.place(
                Plan('woodland-silent'), world, {q: 'natural' for q in wood})
        self.assertEqual(silent, {})
        self.assertEqual(report_silent['bushes'], 0)

    def test_existing_plants_are_not_air_for_woodland_placement(self):
        rule = dict.fromkeys(('bushes', 'bush_tall', 'fern', 'large_fern',
                              'short_grass', 'short_dry_grass', 'tall_dry_grass',
                              'leaf_litter'), 0.0)
        rule.update(bushes=1.0, bush_tall=1.0, scrub=True)
        for height in (1, 2):
            for plant in ('fern', 'short_grass', 'leaf_litter'):
                with self.subTest(height=height, plant=plant):
                    pos = (1, self.GY + height, 1)
                    _, plan, world = self.square(extra={pos: plant})
                    with mock.patch('land_use.woodland_decor', return_value=rule):
                        found, report = self.place(plan, world, {(1, 1): 'natural'})
                    self.assertEqual(found, {})
                    self.assertEqual(plan.cells, {})
                    self.assertEqual(report['bushes'], 0)
                    self.assertTrue(world.block(*pos).endswith(plant))

    def test_ground_cover_needs_supporting_ground(self):
        """A fern or tuft on concrete would pop off at once (readback finds air), so it is skipped."""
        base = dict.fromkeys(('bushes', 'bush_tall', 'fern', 'large_fern', 'short_grass',
                              'short_dry_grass', 'tall_dry_grass', 'leaf_litter'), 0.0)
        cases = (
            ('fern', 'gray_concrete', False), ('fern', 'stone', False), ('fern', 'sand', False),
            ('fern', 'grass_block', True), ('fern', 'coarse_dirt', True), ('fern', 'podzol', True),
            ('large_fern', 'gray_concrete', False), ('large_fern', 'dirt', True),
            ('short_grass', 'smooth_stone', False), ('short_grass', 'grass_block', True),
            ('short_dry_grass', 'sand', True), ('tall_dry_grass', 'red_terracotta', True),
            ('short_dry_grass', 'gray_concrete', False),
            ('short_dry_grass', 'gray_glazed_terracotta', False),
            ('leaf_litter', 'gray_concrete', True),
        )
        for kind, ground, placed in cases:
            with self.subTest(kind=kind, ground=ground):
                rule = dict(base, scrub=True)
                rule[kind] = 1.0
                _, plan, world = self.square(extra={(1, self.GY, 1): ground})
                with mock.patch('land_use.woodland_decor', return_value=rule):
                    found, report = self.place(plan, world, {(1, 1): 'natural'})
                self.assertEqual(bool(found), placed)
                self.assertEqual(report[kind], 1 if placed else 0)
                self.assertEqual(report['skipped'], 0 if placed else 1)

    def test_bushes_do_not_need_soil(self):
        rule = dict.fromkeys(('bushes', 'bush_tall', 'fern', 'large_fern', 'short_grass',
                              'short_dry_grass', 'tall_dry_grass', 'leaf_litter'), 0.0)
        rule.update(bushes=1.0, scrub=True)
        _, plan, world = self.square(extra={(1, self.GY, 1): 'gray_concrete'})
        with mock.patch('land_use.woodland_decor', return_value=rule):
            found, report = self.place(plan, world, {(1, 1): 'natural'})
        self.assertTrue(found)
        self.assertEqual(report['bushes'], 1)

    def test_true_air_variants_still_allow_woodland_placement(self):
        rule = dict.fromkeys(('bushes', 'bush_tall', 'fern', 'large_fern',
                              'short_grass', 'short_dry_grass', 'tall_dry_grass',
                              'leaf_litter'), 0.0)
        rule.update(bushes=1.0, bush_tall=1.0, scrub=True)
        for air in ('air', 'cave_air', 'void_air'):
            with self.subTest(air=air):
                _, plan, world = self.square(extra={
                    (1, self.GY + 1, 1): air, (1, self.GY + 2, 1): air})
                with mock.patch('land_use.woodland_decor', return_value=rule):
                    found, report = self.place(plan, world, {(1, 1): 'natural'})
                self.assertEqual(set(found), {(1, self.GY + 1, 1), (1, self.GY + 2, 1)})
                self.assertEqual(report['bushes'], 1)

    def test_bush_height_share_and_mask_round_trip(self):
        cols, plan, world = self.square()
        rule = {
            'bushes': 1.0, 'bush_tall': 0.40, 'fern': 0.0, 'large_fern': 0.0,
            'short_grass': 0.0, 'short_dry_grass': 0.0, 'tall_dry_grass': 0.0,
            'leaf_litter': 0.0, 'scrub': True,
        }
        columns = {q: 'natural' for q in cols}
        with mock.patch('land_use.woodland_decor', return_value=rule):
            found, report = self.place(plan, world, columns)
        self.assertEqual(report['bushes'], len(cols))
        tall = sum(1 for item in report['items'] if item.get('tall'))
        self.assertAlmostEqual(tall / len(cols), 0.40, delta=0.05)
        for item in report['items']:
            x, y, z = item['position']
            self.assertIn((x, y, z), found)
            self.assertIn('leaves', found[(x, y, z)])
            if item['tall']:
                self.assertIn((x, y + 1, z), found)
            else:
                self.assertNotIn((x, y + 1, z), found)
        mask = build_mask('decor', self.CELL, 'woodland-mask', found, lambda _p: True)
        self.assertEqual(mask_placements(mask), found)

    def test_tags_and_scrub_gate(self):
        def sq(x0, z0, x1, z1):
            return [[(x0, z0), (x1, z0), (x1, z1), (x0, z1), (x0, z0)]]

        areas = [
            (sq(0, 0, 40, 40), {'natural': 'wood', 'osm_way_id': '1'}),
            (sq(50, 0, 70, 20), {'landuse': 'grass', 'osm_way_id': '2'}),
            (sq(50, 50, 70, 70), {'natural': 'scrub', 'osm_way_id': '3'}),
            (sq(0, 80, 20, 100), {'landuse': 'forest', 'osm_way_id': '4'}),
        ]
        classes = {}
        for x in range(0, 110):
            for z in range(0, 110):
                if x >= 50 and z < 30:
                    classes[(x, z)] = ('park', 'lawn', 'cover')
                else:
                    classes[(x, z)] = ('natural', 'cover', 'cover')
        idx = SimpleNamespace(areas=areas)
        got = dl.woodland_decor_columns((0, 0), idx, classes)
        self.assertEqual(got[(32, 32)], 'natural')
        self.assertEqual(got[(10, 90)], 'natural')
        self.assertNotIn((60, 10), got)
        self.assertEqual(got[(60, 60)], 'natural')
        residential = {q: ('residential', 'r', 'use') for q in classes}
        self.assertEqual(dl.woodland_decor_columns((0, 0), idx, residential), {})
        real = land_use.woodland_decor

        def scrub_off(cid):
            rule = real(cid)
            if not rule:
                return rule
            return dict(rule, scrub=False)

        with mock.patch('land_use.woodland_decor', side_effect=scrub_off):
            no_scrub = dl.woodland_decor_columns((0, 0), idx, classes)
        self.assertNotIn((60, 60), no_scrub)
        self.assertEqual(no_scrub[(32, 32)], 'natural')

    def test_land_class_columns_string_shape(self):
        """plan_cell passes land_class_columns ({column: class id}), not area_classes tuples."""
        def sq(x0, z0, x1, z1):
            return [[(x0, z0), (x1, z0), (x1, z1), (x0, z1), (x0, z0)]]

        wood = {(x, z) for x in range(0, 40) for z in range(0, 40)}
        classes = {q: 'natural' for q in wood}  # string shape from decor_plan.land_class_columns
        idx = SimpleNamespace(areas=[(sq(0, 0, 40, 40), {'natural': 'wood', 'osm_way_id': '1'})])
        got = dl.woodland_decor_columns((0, 0), idx, classes)
        self.assertEqual(got[(20, 20)], 'natural')
        self.assertGreater(len(got), 100)
        # First letter of "natural" must not be treated as the class id.
        self.assertNotIn('n', {dl._land_class_id(v) for v in classes.values()})


class TestWoodlandDecorPlanCell(unittest.TestCase):
    """plan_cell wiring: land_class_columns shape, stats, and key-off."""

    GY = 64

    def _world(self, cols):
        blocks = {}
        for x, z in cols:
            blocks[(x, self.GY, z)] = 'grass_block'
            for y in range(self.GY + 1, self.GY + 4):
                blocks[(x, y, z)] = 'air'
        return World(store=MemoryBlocks(blocks, default='air'))

    def test_plan_cell_places_woodland_and_key_off_leaves_unchanged(self):
        import types
        from site_kit import Plan

        def sq(x0, z0, x1, z1):
            return [[(x0, z0), (x1, z0), (x1, z1), (x0, z1), (x0, z0)]]

        wood = {(x, z) for x in range(8, 24) for z in range(8, 24)}
        world = self._world(wood | {(10, 20), (11, 20)})
        land_classes = {q: 'natural' for q in wood}  # real land_class_columns shape
        item = {'id': 'front', 'role': 'barrier', 'kind': 'hedge', 'height': 2,
                'cells': [[10, 20], [11, 20]]}
        vmap = types.SimpleNamespace(**{k: set() for k in
            ('road', 'feat', 'water', 'water_line', 'hedge', 'wall', 'fence', 'marks', 'open_paved')},
            furniture=[], road_lines=[], path_lines=[])
        idx = mock.Mock(cells=lambda: {}, buildings={},
                        areas=[(sq(8, 8, 24, 24), {'natural': 'wood', 'osm_way_id': 'w1'})])
        with mock.patch('ground_sources.OSMGround', return_value=vmap), \
                mock.patch('osm_footprints.OSMIndex', return_value=idx), \
                mock.patch.object(dl, 'neighbour_owned', return_value=set()), \
                mock.patch.object(dl, 'load_masked_positions', return_value={}), \
                mock.patch.object(dl.dplan, 'land_class_columns', return_value=land_classes), \
                mock.patch.object(dl.dplan, 'build_decor_plan',
                                  return_value={'items': [item], 'reserved': {'openings': []}}), \
                mock.patch.object(dl.ob, 'mapped_outbuilding_footprints', return_value=[]), \
                mock.patch.object(dl.ob, 'lidar_rise', return_value=None), \
                mock.patch.object(dl.sf, 'designer_items', return_value=[]), \
                mock.patch.object(dl.sf, 'designer_observations', return_value=[]), \
                mock.patch('lidar_heightmap.reference_world',
                           return_value=mock.Mock(heightmap=lambda c: None)):
            placed, stats = dl.plan_cell((0, 0), Plan('woodland-wire'), world)
        self.assertIn('woodland_decor', stats)
        wood_count = (stats['woodland_decor']['bushes']
                      + stats['woodland_decor']['fern']
                      + stats['woodland_decor']['short_grass']
                      + stats['woodland_decor']['short_dry_grass']
                      + stats['woodland_decor']['tall_dry_grass'])
        self.assertGreater(wood_count, 0)
        hedge_cols = {(10, 20), (11, 20)}
        woodland_only = [p for p in placed if (p[0], p[2]) not in hedge_cols]
        self.assertTrue(woodland_only, msg='woodland plants must land outside the hedge')

        with mock.patch('ground_sources.OSMGround', return_value=vmap), \
                mock.patch('osm_footprints.OSMIndex', return_value=idx), \
                mock.patch.object(dl, 'neighbour_owned', return_value=set()), \
                mock.patch.object(dl, 'load_masked_positions', return_value={}), \
                mock.patch.object(dl.dplan, 'land_class_columns', return_value=land_classes), \
                mock.patch.object(dl.dplan, 'build_decor_plan',
                                  return_value={'items': [item], 'reserved': {'openings': []}}), \
                mock.patch.object(dl.ob, 'mapped_outbuilding_footprints', return_value=[]), \
                mock.patch.object(dl.ob, 'lidar_rise', return_value=None), \
                mock.patch.object(dl.sf, 'designer_items', return_value=[]), \
                mock.patch.object(dl.sf, 'designer_observations', return_value=[]), \
                mock.patch('lidar_heightmap.reference_world',
                           return_value=mock.Mock(heightmap=lambda c: None)), \
                mock.patch('land_use.woodland_decor', return_value=None):
            off_placed, off_stats = dl.plan_cell((0, 0), Plan('woodland-off'), world)
        self.assertEqual(off_stats['woodland_decor']['bushes'], 0)
        self.assertEqual(off_stats['woodland_decor']['fern'], 0)
        # Barriers still place when the woodland key is off.
        self.assertTrue(any('leaves' in b for b in off_placed.values()))


class TestFenceCloserColumnsPlanCell(unittest.TestCase):
    """plan_cell tells the plan which columns a traced fence must not close over (#737)."""

    def test_plan_cell_passes_way_and_owned_columns(self):
        import io
        from contextlib import redirect_stdout

        vmap = SimpleNamespace(**{k: set() for k in
            ('road', 'feat', 'water', 'water_line', 'hedge', 'wall', 'fence', 'marks', 'open_paved')},
            furniture=[], path_lines=[], road_lines=[])
        vmap.road = {(3, 3)}
        world = mock.Mock(spec=['block'])
        world.block = lambda x, y, z: 'minecraft:air'
        with mock.patch('ground_sources.OSMGround', return_value=vmap), \
                mock.patch('osm_footprints.OSMIndex',
                           return_value=mock.Mock(cells=lambda: {}, buildings={})), \
                mock.patch.object(dl, 'neighbour_owned', return_value={(4, 65, 4)}), \
                mock.patch.object(dl, 'load_masked_positions', return_value={}), \
                mock.patch.object(dl.dplan, 'land_class_columns', return_value={}), \
                mock.patch.object(dl.dplan, 'build_decor_plan', return_value={'items': []}) as planned, \
                mock.patch.object(dl.ob, 'mapped_outbuilding_footprints', return_value=[]), \
                mock.patch.object(dl.ob, 'lidar_rise', return_value=None), \
                mock.patch.object(dl.sf, 'designer_items', return_value=[]), \
                mock.patch.object(dl.sf, 'designer_observations', return_value=[]), \
                mock.patch('lidar_heightmap.reference_world',
                           return_value=mock.Mock(heightmap=lambda c: None)), \
                redirect_stdout(io.StringIO()):
            dl.plan_cell((0, 0), Plan('empty'), world)
        self.assertIn((3, 3), planned.call_args.kwargs['way'])
        self.assertEqual(planned.call_args.kwargs['owned_columns'], {(4, 4)})


class TestLampHeightsPlanCell(unittest.TestCase):
    """plan_cell gives resolved and fallback lamps their road and recorded heights (#719)."""

    GY = 64

    def test_resolved_and_fallback_lamps_take_road_and_recorded_heights(self):
        def lamp(x, z):
            return {'role': 'furniture', 'kind': 'street_lamp', 'id': f'lamp-{x}-{z}', 'cell': [x, z],
                    'provenance': {'source': 'vector_map'}}

        def spare(x, z):
            return {'kind': 'street_lamp', 'cell': [x, z], 'source': 'photo_read', 'distance': 1.0,
                    'winners': [{'kind': 'street_lamp', 'cell': [x + 1, z], 'id': 'winner'}]}

        def road(z, highway='primary'):
            return {'highway': highway, 'points': [(0.0, z), (100.0, z)], 'half': 3.0}

        plan = {'items': [lamp(10, 12), lamp(20, 40), lamp(30, 12), lamp(40, 72)],
                'suppressed_observations': [spare(50, 12), spare(60, 72), spare(70, 40)]}
        vmap = SimpleNamespace(**{k: set() for k in
            ('road', 'feat', 'water', 'water_line', 'hedge', 'wall', 'fence', 'marks', 'open_paved')},
            furniture=[], path_lines=[], road_lines=[road(8.0)], deck_road_lines=[road(78.0)])
        world = mock.Mock(spec=['block'])
        world.block = lambda x, y, z: 'minecraft:grass_block' if y <= self.GY else 'minecraft:air'
        spec = {'0,0': {'evidence': 'street view', 'observations': [
            {'kind': 'street_lamp', 'cell': [30, 12], 'height': 5},
            {'kind': 'street_lamp', 'cell': [70, 40], 'height': 4}]}}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'decor-furniture.json'
            path.write_text(json.dumps(spec))
            with mock.patch('ground_sources.OSMGround', return_value=vmap), \
                    mock.patch('osm_footprints.OSMIndex',
                               return_value=mock.Mock(cells=lambda: {}, buildings=[], areas=[])), \
                    mock.patch.object(dl, 'neighbour_owned', return_value=set()), \
                    mock.patch.object(dl, 'load_masked_positions', return_value={}), \
                    mock.patch.object(dl.dplan, 'build_decor_plan', return_value=plan), \
                    mock.patch.object(dl.ob, 'mapped_outbuilding_footprints', return_value=[]), \
                    mock.patch.object(dl.ob, 'lidar_rise', return_value=None), \
                    mock.patch.object(dl.sf, 'DESIGNER_SPEC', path), \
                    mock.patch.object(dl.sf, 'rejected_items', return_value=[]), \
                    mock.patch.object(dl.sf, 'designer_items', return_value=[]), \
                    mock.patch.object(dl.sf, 'designer_observations', return_value=[]), \
                    mock.patch.object(dl, 'place_furniture', return_value=({}, [], [])) as place, \
                    mock.patch('lidar_heightmap.reference_world',
                               return_value=mock.Mock(heightmap=lambda c: None)):
                dl.plan_cell((0, 0), Plan('lamp-heights'), world)

        def heights(rows):
            return {(r['x'], r['z']): r['height'] for r in rows}

        self.assertEqual(heights(place.call_args.args[1]),
                         {(10, 12): 8, (20, 40): 6, (30, 12): 5, (40, 72): 8})
        self.assertEqual(heights(place.call_args.kwargs['fallbacks']),
                         {(50, 12): 8, (60, 72): 8, (70, 40): 4})


class TestOutbuildingReservation(unittest.TestCase):
    """plan_cell keeps later barriers and joins out of an accepted shed and its doorstep."""

    GY = 64

    def test_doorstep_and_footprint_are_reserved_and_other_joins_stay(self):
        cells = [[x, z] for x in range(30, 33) for z in range(30, 33)]
        shed = {'role': 'outbuilding', 'kind': 'outbuilding', 'type': 'shed', 'id': 'shed',
                'cells': cells, 'evidence_cells': cells, 'walls': 2, 'roof': 'pitched', 'size': [3, 3],
                'door': {'cell': [30, 31], 'facing': 'west'},
                'provenance': {'source': 'lidar', 'confidence': 'medium'}}
        # One wall run across the doorstep (29, 31), another with a gap clear of the shed.
        fence = {'id': 'run', 'role': 'barrier', 'kind': 'brick_wall', 'block': B, 'height': 1,
                 'cells': [[29, 30], [29, 31], [29, 32], [40, 40], [42, 40]]}
        vmap = SimpleNamespace(**{k: set() for k in
            ('road', 'feat', 'water', 'water_line', 'hedge', 'wall', 'fence', 'marks', 'open_paved')},
            furniture=[], road_lines=[], path_lines=[])
        world = mock.Mock(spec=['block'])
        world.block = lambda x, y, z: 'minecraft:grass_block' if y <= self.GY else 'minecraft:air'
        hm = {'x0': 0, 'z0': 0, 'terrain': np.full((128, 128), self.GY),
              'h': np.full((128, 128), self.GY)}
        with mock.patch('ground_sources.OSMGround', return_value=vmap), \
                mock.patch('osm_footprints.OSMIndex',
                           return_value=mock.Mock(cells=lambda: {}, buildings=[], areas=[])), \
                mock.patch.object(dl, 'neighbour_owned', return_value=set()), \
                mock.patch.object(dl, 'load_masked_positions', return_value={}), \
                mock.patch.object(dl.dplan, 'build_decor_plan',
                                  return_value={'items': [shed, fence], 'reserved': {'openings': []}}), \
                mock.patch.object(dl.ob, 'mapped_outbuilding_footprints', return_value=[]), \
                mock.patch.object(dl.ob, 'lidar_rise', return_value=None), \
                mock.patch.object(dl.sf, 'designer_items', return_value=[]), \
                mock.patch.object(dl.sf, 'designer_observations', return_value=[]), \
                mock.patch.object(dl, 'on_carriageway', return_value=False), \
                mock.patch.object(dl, 'column_ground_kind', return_value='grass'), \
                mock.patch('lidar_heightmap.reference_world',
                           return_value=mock.Mock(heightmap=lambda c: hm)):
            placed, stats = dl.plan_cell((0, 0), Plan('doorstep'), world)
        self.assertEqual(stats['outbuildings'], 1)
        self.assertFalse([p for p in placed if (p[0], p[2]) == (29, 31)])
        self.assertNotIn((31, self.GY + 1, 31), placed)
        self.assertIn((29, self.GY + 1, 30), placed)
        self.assertIn((41, self.GY + 1, 40), placed)
        self.assertIn('outbuilding doorway',
                      [u['provenance']['unresolved_reason'] for u in stats['unplaced_items']])


class TestWoodlandDecorTable(unittest.TestCase):
    """Config schema for woodland_decor (#351)."""

    def test_shipped_open_land_only(self):
        got = {cid: land_use.woodland_decor(cid) for cid in land_use.CLASSES}
        for cid in ('park', 'rural', 'natural'):
            self.assertEqual(got[cid]['bushes'], 0.07)
            self.assertEqual(got[cid]['bush_tall'], 0.40)
            self.assertEqual(got[cid]['fern'], 0.15)
            self.assertEqual(got[cid]['short_grass'], 0.08)
            self.assertEqual(got[cid]['leaf_litter'], 0.0)
            self.assertTrue(got[cid]['scrub'])
        self.assertIsNone(got['residential'])
        self.assertIsNone(land_use.woodland_decor('banana'))


class TestOutbuildingLevel(unittest.TestCase):
    """Sheds reuse the furniture level helper (#446)."""

    GROUND = 64

    def setUp(self):
        self.live = {}
        self.hm = {'x0': 0, 'z0': 0, 'terrain': np.full((80, 80), self.GROUND)}
        self.world = mock.Mock()
        self.world.block = lambda x, y, z: self.live.get(
            (x, y, z), 'minecraft:grass_block' if y <= self.GROUND else 'minecraft:air')

    def shed(self, x=30, z=30):
        cells = [[x + dx, z + dz] for dx in range(3) for dz in range(3)]
        return {'role': 'outbuilding', 'kind': 'outbuilding', 'type': 'shed', 'id': f'shed-{x}-{z}',
                'cells': cells, 'evidence_cells': [list(c) for c in cells], 'walls': 2, 'roof': 'pitched',
                'size': [3, 3], 'provenance': {'source': 'lidar', 'confidence': 'medium'}}

    def place(self, items):
        return dl.place_outbuildings(
            (0, 0), items, self.world, way=set(), houses=set(), keep_clear=set(),
            owned=set(), masked=set(), lidar_hm=self.hm)

    def test_shed_shifts_one_block_onto_level_ground(self):
        self.hm['terrain'][30, 30] = self.GROUND - 1
        self.live[(30, self.GROUND, 30)] = 'minecraft:air'
        item = self.shed()
        found, report, unplaced = self.place([item])
        self.assertEqual(unplaced, [])
        self.assertEqual(report[0]['placed_at'], [30, 31])
        self.assertEqual(report[0]['ground_spread'], 0)
        self.assertEqual(report[0]['original_ground_spread'], 1)
        self.assertNotIn((30, 30), {tuple(c) for c in report[0]['footprint']})
        self.assertTrue({tuple(c) for c in report[0]['footprint']} <= dl.decor_columns([item], []))
        self.assertTrue(found)
        self.assertTrue(all(y >= self.GROUND + 1 for _x, y, _z in found))

    def test_no_level_neighbour_steeper_than_two_blocks_is_refused(self):
        item = self.shed(30, 40)
        for x in range(0, 70, 2):
            for z in range(36, 52):
                self.hm['terrain'][x, z] = self.GROUND + 3
                for y in range(self.GROUND + 1, self.GROUND + 4):
                    self.live[(x, y, z)] = 'minecraft:grass_block'
        found, report, unplaced = self.place([item])
        self.assertEqual((found, report), ({}, []))
        self.assertEqual(unplaced[0]['provenance']['unresolved_reason'], 'uneven ground')
        self.assertEqual(unplaced[0]['ground_spread'], 3)

    def test_schema_checked(self):
        import copy
        import json
        from pathlib import Path
        doc = json.loads(Path(land_use.TABLE_PATH).read_text())
        good = land_use.woodland_decor('natural')
        row = next(r for r in doc['classes'] if r['id'] == 'natural')
        row.pop('woodland_decor', None)
        land_use.validate_table(doc)
        row['woodland_decor'] = good
        land_use.validate_table(doc)
        for bad in (False, [], {'bushes': 0.1}, dict(good, bushes=1.5),
                    dict(good, scrub='yes'), dict(good, fern=0.9)):
            with self.subTest(bad=bad):
                row['woodland_decor'] = copy.deepcopy(bad) if isinstance(bad, dict) else bad
                with self.assertRaisesRegex(land_use.TableError, 'woodland_decor'):
                    land_use.validate_table(doc)
