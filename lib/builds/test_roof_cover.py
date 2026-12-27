"""Roof covers over mapped roof outlines (#777): canopy, attached cover and porch, on synthetic maps."""
from __future__ import annotations

from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock
import io
import json
import tempfile
import unittest

import numpy as np

import feature_build as F
import feature_spec as FS
import house_build as H
from coverage import scan_polygon
from journal_testkit import JournalWorld
from site_kit import rewrite_bottom_half_slabs

ROOF_Y = 53                       # floor 50 (the grid) + default height 3
SLAB = 'minecraft:smooth_stone_slab[type=bottom]'
GRID = {'ground_y': np.full((40, 60), 50), 'x0': 0, 'z0': 0}


def _square(x0, z0, x1, z1):
    return [[(x0, z0), (x1, z0), (x1, z1), (x0, z1), (x0, z0)]]


def _columns(x0, z0, x1, z1):
    return {(x, z) for x in range(x0, x1) for z in range(z0, z1)}


HALL, PORCH, CANOPY = _square(10, 20, 17, 26), _square(11, 24, 16, 29), _square(30, 20, 36, 24)


class _Index:
    """Single-owner column map like OSMIndex: the later outline takes a shared column."""

    streets, street_props = [], []

    def __init__(self, *buildings):
        self.buildings = [(rings, {'osm_way_id': ref, 'building': tag}) for ref, tag, rings in buildings]

    def cells(self):
        return {c: i for i, (rings, _) in enumerate(self.buildings)
                for c in scan_polygon(rings, (0, 0, 59, 39))}


class _Ghosted:
    """Terrain to y=50 with leftover ghost massing above it."""

    def block(self, x, y, z):
        return 'minecraft:stone' if y <= 53 else 'minecraft:air'


def _spec(**spec):
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / 'spec.json'
        path.write_text(json.dumps({'floor_min': 50, **spec}))
        return FS.load_spec(path)


def _canopy_spec(**row):
    return _spec(name='w200', ways={'200': 'A'}, covers={'A': {'material': 'smooth_stone', **row}})


def _build(spec, index):
    out = io.StringIO()
    with mock.patch.object(F.osm_footprints, 'OSMIndex', return_value=index), \
            mock.patch.object(F.osm_footprints, 'guard', return_value={'outside': {}, 'blind': []}), \
            redirect_stdout(out):
        plan = F.Build(spec, world=_Ghosted(), zone_data={'A': GRID, 'B': GRID}).build()
    return plan, out.getvalue()


class CanopyTest(unittest.TestCase):
    index = _Index(('200', 'roof', CANOPY))

    def test_free_standing_roof_builds_a_roof_on_corner_posts_over_cleared_ghost(self):
        plan, out = _build(_canopy_spec(), self.index)
        columns = _columns(30, 20, 36, 24)
        rewrite_bottom_half_slabs(plan)
        corners = {(30, 20), (35, 20), (30, 23), (35, 23)}
        self.assertEqual({(x, z) for (x, y, z), s in plan.cells.items() if y == ROOF_Y and s == SLAB}, columns)
        self.assertEqual({(x, z) for (x, y, z), s in plan.cells.items() if s == 'minecraft:bricks'}, corners)
        for x, z in columns - corners:
            self.assertEqual({plan.cells[x, y, z] for y in (51, 52, ROOF_Y + 1)}, {'minecraft:air'})
        self.assertFalse(any(y <= 50 for _x, y, _z in plan.cells))
        self.assertIn('cover A: 24 roof column(s) at y=53, 4 post(s)', out)

    def test_cover_with_all_roof_columns_owned_by_another_feature_is_refused(self):
        eaves = {(x, ROOF_Y, z): SLAB for x, z in _columns(30, 20, 36, 24)}
        with JournalWorld() as world:
            world.build('w1', 'feature', eaves, cell=(0, 0))
            with self.assertRaisesRegex(SystemExit, 'w200: cover A places no roof block'):
                _build(_canopy_spec(), self.index)

    def test_cover_with_all_roof_columns_already_planned_is_refused(self):
        with mock.patch.object(F.Build, '_lay_roof_covers', autospec=True) as lay:
            def prefill(builder):
                for x, z in _columns(30, 20, 36, 24):
                    builder.set(x, ROOF_Y, z, 'bricks')
                return F.roof_cover.lay(builder, builder.roof_covers, grids=builder.zone_data,
                                        wall=builder.wall)
            lay.side_effect = prefill
            with self.assertRaisesRegex(SystemExit, 'w200: cover A places no roof block'):
                _build(_canopy_spec(), self.index)

    def test_cover_with_the_last_roof_column_filtered_is_refused(self):
        index = _Index(('200', 'roof', _square(30, 20, 31, 21)))
        with JournalWorld() as world:
            world.build('ground_owner', 'ground', {(30, ROOF_Y, 20): 'minecraft:stone'}, cell=(0, 0))
            with self.assertRaisesRegex(SystemExit, 'w200: cover A places no roof block'):
                _build(_canopy_spec(), index)

    def test_uncatalogued_cover_material_uses_known_full_block(self):
        plan, out = _build(_canopy_spec(material='minecraft:glass'), self.index)
        roof = {(x, ROOF_Y, z) for x, z in _columns(30, 20, 36, 24)}
        rewrite_bottom_half_slabs(plan)
        self.assertEqual({plan.cells[q] for q in roof}, {'minecraft:glass'})
        self.assertFalse(roof & plan.keep_slab_cells)
        self.assertIn('cover A: 24 roof column(s)', out)

    def test_air_materials_are_refused(self):
        for material in ('air', 'minecraft:cave_air', 'void_air'):
            with self.subTest(material=material), self.assertRaisesRegex(SystemExit, 'non-air roof block'):
                _canopy_spec(material=material)

    def test_post_block_can_be_named_or_left_out(self):
        fenced, _ = _build(_canopy_spec(post='oak_fence'), self.index)
        self.assertEqual(fenced.cells[30, 51, 20], 'minecraft:oak_fence')
        hung, _ = _build(_canopy_spec(post='none'), self.index)
        self.assertEqual(hung.cells[30, 51, 20], 'minecraft:air')

    def test_bad_covers_are_refused(self):
        for row in ({'material': 'nonesuch'}, {'height': 2}, {'post': 'nonesuch'}, {'depth': 1}):
            with self.subTest(row=row), self.assertRaisesRegex(SystemExit, r"covers\['A'\]"):
                _canopy_spec(**row)
        with self.assertRaisesRegex(SystemExit, 'leave it out of storeys'):
            _spec(name='w200', ways={'200': 'A'}, storeys={'A': 1},
                  covers={'A': {'material': 'smooth_stone'}})
        with self.assertRaisesRegex(SystemExit, 'not mapped building=roof outlines'):
            _build(_canopy_spec(), _Index(('200', 'yes', CANOPY)))

    def test_a_neighbours_eaves_stay_and_the_ground_it_cleared_is_roofed(self):
        eaves = {(30, ROOF_Y, z): 'minecraft:brick_slab[type=bottom]' for z in range(20, 24)}
        margin = {(31, ROOF_Y, z): 'minecraft:air' for z in range(20, 24)}
        with JournalWorld() as world:
            world.build('w1', 'feature', {**eaves, **margin}, cell=(0, 0))
            plan, out = _build(_canopy_spec(), self.index)
        self.assertIn('cover A: 20 roof column(s)', out)
        self.assertFalse(set(eaves) & set(plan.cells))
        for q in margin:
            self.assertEqual(plan.cells[q], SLAB)

    def test_a_build_listed_in_modifies_is_replaced_by_the_cover(self):
        planks = {(x, ROOF_Y, z): 'minecraft:oak_planks' for x in range(31, 34) for z in range(20, 23)}
        spec = _spec(name='w200', ways={'200': 'A'}, modifies=['w1'],
                     covers={'A': {'material': 'smooth_stone'}})
        with JournalWorld() as world:
            world.build('w1', 'feature', planks, cell=(0, 0))
            plan, out = _build(spec, self.index)
        for q in planks:
            self.assertEqual(plan.cells[q], SLAB)
        self.assertIn('0 position(s) left to earlier features', out)

    def test_a_decor_shed_on_the_outline_is_refused_with_its_undo(self):
        shed = {(x, 51, z): 'minecraft:oak_planks' for x in range(31, 34) for z in range(20, 23)}
        with JournalWorld() as world:
            world.seed((0, 0), ground=True, y=50)
            world.build('house_decor', 'decor', shed, cell=(0, 0))
            with self.assertRaisesRegex(SystemExit, r'house_decor --apply'):
                _build(_canopy_spec(), self.index)


class AttachedCoverTest(unittest.TestCase):
    def test_cover_built_with_its_building_leaves_the_walls_and_posts_only_the_open_side(self):
        spec = _spec(name='w1', ways={'1': 'B', '100': 'A'}, storeys={'B': 2},
                     roofs={'B': {'kind': 'flat', 'material': 'brick'}},
                     groups=[{'nos': ['B'], 'front': 'S'}], covers={'A': {'material': 'smooth_stone'}})
        plan, _ = _build(spec, _Index(('1', 'yes', HALL), ('100', 'roof', PORCH)))
        for x, z in _columns(11, 26, 16, 29):
            self.assertEqual(plan.cells[x, ROOF_Y, z], SLAB)
        for x in range(10, 17):
            self.assertEqual(plan.cells[x, 51, 25].split('[')[0] == 'minecraft:air', False, x)
        self.assertEqual({(x, z) for (x, y, z), s in plan.cells.items()
                          if z > 26 and y == 51 and s == 'minecraft:bricks'}, {(11, 28), (15, 28)})

    def _porch_house(self, **extra):
        index = _Index(('1', 'house', HALL), ('100', 'roof', PORCH))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'house.json'
            path.write_text(json.dumps({
                'name': 'porch_house', 'ways': {'1': 'B', '100': 'A'}, 'roofs': {'B': 'brick'},
                'groups': [{'nos': ['B'], 'front': 'S'}], 'floor_min': 50,
                'covers': {'A': {'material': 'smooth_stone'}}, **extra}))
            spec = H.load_spec(path)

        class Live:
            def block(self, x, y, z):
                return 'minecraft:stone' if y <= 50 else 'minecraft:air'

        with mock.patch.object(H.osm_footprints, 'OSMIndex', return_value=index), \
                mock.patch.object(H.osm_footprints, 'guard', return_value={'outside': {}}), \
                mock.patch.object(H, 'fresh_planning_world', return_value=Live()), \
                mock.patch('floor_reference.floor_reference', return_value=50), \
                mock.patch('floor_reference.outside_ground', side_effect=lambda ps, grid=None: dict.fromkeys(ps)), \
                mock.patch('site_kit.interior_ground_clears', return_value=set()), \
                redirect_stdout(io.StringIO()):
            builder = H.Build(spec)
            return builder, builder.build()

    def test_house_build_lays_a_porch_cover_and_keeps_the_house_columns_under_it(self):
        with JournalWorld():
            builder, plan = self._porch_house()
        rewrite_bottom_half_slabs(plan)
        self.assertEqual(builder.houses[0].cells, _columns(10, 20, 17, 26))
        for x, z in _columns(11, 26, 16, 29):
            self.assertEqual(plan.cells[x, ROOF_Y, z].split('[')[0], 'minecraft:smooth_stone_slab')

    def test_house_build_porch_replaces_a_build_listed_in_modifies(self):
        planks = {(x, ROOF_Y, z): 'minecraft:oak_planks' for x in range(12, 15) for z in range(27, 29)}
        for modifies, material in (([], None), (['old_porch'], 'minecraft:smooth_stone_slab')):
            with self.subTest(modifies=modifies), JournalWorld() as world:
                world.build('old_porch', 'feature', planks, cell=(0, 0))
                _builder, plan = self._porch_house(modifies=modifies)
                for q in planks:
                    self.assertEqual(plan.cells.get(q, '').split('[')[0] or None, material)


if __name__ == '__main__':
    unittest.main()
