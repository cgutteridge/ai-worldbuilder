import unittest
from types import SimpleNamespace
from unittest import mock

import entrance_approach as ea
import stoop
from site_kit import full

DOOR = 'spruce_door[facing=south,half=lower,hinge=left,open=false]'


class _Live:
    """Live stub: ground top per (x, z), natural stone below it."""

    def __init__(self, tops):
        self.tops = tops

    def block(self, x, y, z):
        top = self.tops.get((x, z))
        if top is None or y > top:
            return 'minecraft:air'
        return 'minecraft:grass_block' if y == top else 'minecraft:stone'


def _build(tops, owner=(), step_max=4, ledge_stair=False):
    return SimpleNamespace(live=_Live(tops), p=SimpleNamespace(cells={}),
                           owner={c: 0 for c in owner}, foreign=set(),
                           spec={'step_max': step_max, 'ledge_stair': ledge_stair})


class VocabularyTest(unittest.TestCase):
    def test_stair_uses_catalogue_names_and_optional_shape(self):
        self.assertEqual(stoop.stair('stone', 'north'), 'stone_stairs[facing=north,half=bottom]')
        self.assertEqual(stoop.stair('brick', 'east', half='top', shape='inner_left'),
                         'brick_stairs[facing=east,half=top,shape=inner_left]')

    def test_toward_is_the_opposite_of_face(self):
        opposite = {'north': 'south', 'south': 'north', 'east': 'west', 'west': 'east'}
        for d, facing in stoop.FACE.items():
            self.assertEqual(stoop.TOWARD[d], opposite[facing])

    def test_top_solid_finds_natural_ground_and_skips_stairs(self):
        live = mock.Mock()
        live.block.side_effect = lambda x, y, z: {
            30: 'minecraft:stone_stairs[facing=north]', 29: 'minecraft:grass_block'}.get(y, 'minecraft:air')
        self.assertEqual(stoop.top_solid(live, 0, 0, 28), 29)
        self.assertIsNone(stoop.top_solid(_Live({}), 0, 0, 28))


class OverheadTest(unittest.TestCase):
    """Task 795: owned work over open headroom is looked under; anything else stays an obstacle."""

    COVER = 'minecraft:light_gray_concrete'

    def world(self, jw, *, ground=50, owned=None, loose=None, pass_='feature'):
        from site_kit import World
        jw.blocks.write_many({(0, y, 0): 'minecraft:stone' for y in range(40, ground + 1)})
        if pass_ == 'decor':        # decor stands on real ground
            jw.build('ground', 'ground', {(9, 50, 9): 'minecraft:grass_block'}, cell=(0, 0), strict=True)
        if owned:
            jw.build('neighbour', pass_, {(0, y, 0): b for y, b in owned.items()}, cell=(0, 0), strict=True)
        jw.blocks.write_many({(0, y, 0): b for y, b in (loose or {}).items()})
        return World(store=jw.blocks)

    def test_top_solid_looks_under_owned_covers_only(self):
        from journal_testkit import JournalWorld
        cover = self.COVER
        rows = {
            'cover': (dict(owned={54: cover}), 50),
            'thick cover and a deck above it': (dict(owned={54: cover, 55: cover, 60: 'minecraft:stone'}), 50),
            'decor canopy': (dict(owned={54: cover}, pass_='decor'), 50),
            'unowned block': (dict(loose={54: cover}), 54),
            'drifted cover': (dict(owned={54: cover}, loose={54: 'minecraft:stone'}), 54),
            'cover on a post': (dict(owned={y: cover for y in range(51, 55)}), 54),
            'no walking room': (dict(owned={52: cover}), 52),
            'unowned block under the cover': (dict(owned={58: cover}, loose={54: cover}), 54),
            'floating ground layer': (dict(owned={54: cover}, pass_='ground'), 54),
        }
        for name, (blocks, expected) in rows.items():
            with self.subTest(name), JournalWorld() as jw:
                self.assertEqual(stoop.top_solid(self.world(jw, **blocks), 0, 0, 50), expected)

    def test_step_out_under_a_cover_builds_the_step_and_leaves_the_cover(self):
        from journal_testkit import JournalWorld
        with JournalWorld() as jw:
            build = _build({}, step_max=1)
            build.live = self.world(jw, ground=48, owned={53: self.COVER})
            placed = {}
            stoop.step_out(build, (0, -1), 'S', 50, lambda x, y, z, st: placed.__setitem__((x, y, z), st))
        self.assertEqual(placed, {(0, 50, 0): 'stone_stairs[facing=north,half=bottom]', (0, 49, 0): 'stone',
                                  (0, 51, 0): 'air', (0, 52, 0): 'air'})


class StepOutTest(unittest.TestCase):
    def run_step(self, tops, floor=50, **kw):
        placed = {}
        log = []
        build = _build(tops, **kw)
        stoop.step_out(build, (10, 10), 'S', floor, lambda x, y, z, st: placed.__setitem__((x, y, z), st),
                       log=log.append)
        return placed, log

    def test_ground_below_floor_gets_a_stair_rising_toward_the_house(self):
        placed, log = self.run_step({(10, 11): 48})
        self.assertEqual(placed[(10, 50, 11)], 'stone_stairs[facing=north,half=bottom]')
        self.assertEqual(placed[(10, 49, 11)], 'stone')
        self.assertEqual([placed[(10, y, 11)] for y in (51, 52, 53)], ['air'] * 3)
        self.assertEqual(log, ['step at (10, 11) ground 48 floor 50'])

    def test_ledge_above_floor_is_lowered_and_the_walk_continues(self):
        placed, _ = self.run_step({(10, 11): 51, (10, 12): 50})
        self.assertEqual(placed[(10, 50, 11)], 'stone')
        self.assertEqual(placed[(10, 51, 11)], 'air')
        self.assertNotIn((10, 50, 12), placed)

    def test_real_slope_is_left_alone(self):
        placed, _ = self.run_step({(10, 11): 53})
        self.assertEqual(placed, {})

    def test_owned_columns_are_skipped(self):
        placed, _ = self.run_step({(10, 11): 40, (10, 12): 48}, owner=[(10, 11)])
        self.assertNotIn((10, 49, 11), placed)
        self.assertEqual(placed[(10, 50, 12)], 'stone_stairs[facing=north,half=bottom]')

    def test_prefetch_gets_every_cell_the_walk_can_read(self):
        seen = []
        stoop.step_out(_build({}), (10, 10), 'S', 50, lambda *a: None, prefetch=lambda cells: seen.extend(cells))
        self.assertEqual({(x, z) for x, _y, z in seen}, {(10, 10 + k) for k in range(1, 5)})
        self.assertTrue(all(isinstance(c, tuple) and len(c) == 3 for c in seen))


class LedgeStairTest(unittest.TestCase):
    """#747: head room over the ledge stair, and the lowered approach stays clear of other layers."""

    FLOOR = 50
    STAIR_Z = 15
    DOOR = (10, 51, 9)          # a south door; the stoop is (10, 50, 10)

    def approach(self, tops, live=(), planned=()):
        """``step_out`` blocks south of the stoop; ``live``/``planned`` put a block at a height over the stair."""
        build = _build(tops, step_max=13, ledge_stair=True)
        ground, over = build.live.block, {(10, y, self.STAIR_Z): st for y, st in dict(live).items()}
        build.live.block = lambda x, y, z: over.get((x, y, z)) or ground(x, y, z)
        build.p.cells.update({(10, y, self.STAIR_Z): st for y, st in dict(planned).items()})
        placed, log = {}, []
        stoop.step_out(build, (10, 10), 'S', self.FLOOR,
                       lambda x, y, z, st: placed.__setitem__((x, y, z), full(st)), log=log.append)
        return placed, log

    def states(self, placed):
        x, y, z = self.DOOR
        return {self.DOOR: full(DOOR), (x, y + 1, z): full(DOOR.replace('lower', 'upper')),
                (10, self.FLOOR, 10): 'minecraft:smooth_stone', **placed}

    def over(self, placed):
        return [placed.get((10, y, self.STAIR_Z)) for y in (52, 53)]

    def test_two_blocks_above_the_ledge_stair_are_cleared_of_air_and_growth(self):
        tops = {(10, z): 51 for z in range(11, 16)}
        for live in ({}, {52: 'minecraft:short_grass', 53: 'minecraft:snow[layers=1]'}):
            placed, _ = self.approach(tops, live=live)
            self.assertEqual(placed[(10, 51, 15)], 'minecraft:stone_stairs[facing=south,half=bottom]')
            self.assertEqual(self.over(placed), ['minecraft:air'] * 2)
        self.assertNotIn((10, 54, 15), placed)

    def test_the_buildings_and_a_players_blocks_above_the_stair_stay(self):
        tops = {(10, z): 51 for z in range(11, 16)}
        for where in ('live', 'planned'):
            placed, log = self.approach(tops, **{where: {52: 'minecraft:oak_fence'}})
            self.assertEqual(self.over(placed), [None, 'minecraft:air'])
            self.assertIn('ledge stair at (10, 15): block left above at y52', log)

    def test_door_clearance_covers_the_lowered_columns_and_the_stair(self):
        placed, _ = self.approach({(10, z): 51 for z in range(11, 16)})
        with mock.patch('surface_probe.terrain_y', return_value=51):
            voxels, _doorsteps = ea.door_clearance(self.states(placed), {})
        for z in range(11, 15):
            self.assertLessEqual({(10, 51, z), (10, 52, z)}, voxels)
        self.assertLessEqual({(10, 52, 15), (10, 53, 15)}, voxels)
        self.assertFalse({(10, 50, 11), (10, 51, 15), (10, 51, 16)} & voxels)

    def test_a_ledge_stair_with_no_lowered_column_is_still_part_of_the_approach(self):
        placed, _ = self.approach({**{(10, z): 50 for z in range(11, 15)}, (10, 15): 51})
        self.assertEqual({z for _x, _y, z in placed}, {15})
        voxels, _doorsteps = ea.door_clearance(self.states(placed))
        self.assertLessEqual({(10, 52, 15), (10, 53, 15)}, voxels)

    def test_stone_well_above_the_terrain_is_no_lowered_approach(self):
        placed, _ = self.approach({(10, z): 51 for z in range(11, 16)})
        with mock.patch('surface_probe.terrain_y', return_value=40):
            self.assertEqual(ea.lowered_treads(self.states(placed), self.DOOR, (0, 1), {}), [])


if __name__ == '__main__':
    unittest.main()
