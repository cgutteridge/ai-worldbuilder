#!/usr/bin/env python3
"""Synthetic tests for water along mapped waterway lines (task 695)."""
from __future__ import annotations

import unittest
from types import SimpleNamespace

import stream_water as sw
from cell_readiness import is_stream_water
from cell_journal import Build, Undo
from journal_testkit import JournalWorld
from site_kit import Plan, full

GHOST = 'minecraft:light_gray_concrete'
LINE = [(0.0, 0.5), (40.0, 0.5)]
PATH = [(float(x), 4.5) for x in range(41)]   # the channel, four blocks off the mapped line


def valley(x, z):
    """A three-wide flat channel along z = 4 with rising sides."""
    return 60 + min(6, max(0, abs(z - 4) - 1))


class World:
    """Ghost terrain from a height function, with block overrides."""

    def __init__(self, height=valley):
        self.ground = {(x, z): height(x, z) for x in range(-10, 52) for z in range(-24, 30)}
        self.over = {}

    def block(self, x, y, z):
        if (x, y, z) in self.over:
            return self.over[(x, y, z)]
        g = self.ground.get((x, z))
        if g is None:
            return None
        return 'minecraft:stone' if y < g else GHOST if y == g else 'minecraft:air'

    def pools(self, path=PATH, **kwargs):
        return sw.plan_pools(path, self.ground, self.block, half=1.2, **kwargs)


class Contained(unittest.TestCase):
    def assert_held(self, world, blocks):
        """Every water face, and the block below, holds; no water stands above the ground."""
        def after(p):
            return blocks.get(p) or world.block(*p)

        water = [p for p, s in blocks.items() if s == 'water']
        self.assertTrue(water)
        for x, y, z in water:
            self.assertLessEqual(y, world.ground[(x, z)])
            for p in ((x + 1, y, z), (x - 1, y, z), (x, y, z + 1), (x, y, z - 1), (x, y - 1, z)):
                state = after(p)
                self.assertTrue(state == 'water' or sw.holds(f'minecraft:{sw.material(state)}'), (p, state))


class TestTrace(unittest.TestCase):
    def test_follows_the_lidar_channel_off_the_mapped_line(self):
        world = World()
        path, bankless = sw.trace_channel(LINE, world.ground, 12)
        self.assertEqual({3}, {int(z // 1) for _x, z in path})
        self.assertEqual(set(), bankless)

    def test_flat_ground_is_no_channel(self):
        world = World(lambda x, z: 60)
        path, bankless = sw.trace_channel(LINE, world.ground, 12)
        self.assertEqual(set(range(len(path))), bankless)
        self.assertEqual(([], []), world.pools(path, bankless=bankless))


class TestPools(Contained):
    def test_water_replaces_the_channel_floor_and_is_held(self):
        world = World()
        pools, skips = world.pools()
        self.assertEqual([], skips)
        self.assertEqual([60], [p.level for p in pools])
        blocks = pools[0].blocks
        self.assert_held(world, blocks)
        self.assertEqual({60}, {y for (_x, y, _z), s in blocks.items() if s == 'water'})
        self.assertEqual({59}, {y for (_x, y, _z), s in blocks.items() if s == sw.BED})
        self.assertTrue(all(3 <= z <= 5 for _x, _y, z in blocks))

    def test_a_sloping_channel_steps_down_in_level_pools(self):
        world = World(lambda x, z: valley(x, z) - max(0, min(x, 40)) // 12)
        pools, skips = world.pools()
        self.assertEqual([], skips)
        self.assertEqual([60, 59, 58, 57], [p.level for p in pools])
        blocks = {}
        for pool in pools:
            blocks.update(pool.blocks)
        self.assert_held(world, blocks)

    def test_a_drop_in_the_bed_is_closed_by_a_stone_weir(self):
        world = World(lambda x, z: valley(x, z) - 2 * (x >= 20))
        pools, skips = world.pools()
        self.assertEqual([], skips)
        self.assertEqual([60, 58], [p.level for p in pools])
        upper = pools[0]
        self.assertTrue(upper.weirs)
        self.assertEqual({sw.WEIR}, {upper.blocks[(x, y, z)] for x, z in upper.weirs
                                     for y in (59, 60) if (x, y, z) in upper.blocks})
        self.assert_held(world, {**upper.blocks, **pools[1].blocks})

    def test_a_block_above_the_ground_is_cut_to_the_water_surface(self):
        world = World(lambda x, z: valley(x, z) + (x == 20 and z == 4))
        pools, _ = world.pools()
        self.assertEqual(sw.CLEAR, pools[0].blocks[(20, 61, 4)])
        self.assertEqual('water', pools[0].blocks[(20, 60, 4)])
        self.assert_held(world, pools[0].blocks)

    def test_a_pool_that_would_spill_is_skipped(self):
        world = World(lambda x, z: 55 if (x, z) == (20, 6) else valley(x, z))
        pools, skips = world.pools()
        self.assertEqual([], pools)
        self.assertEqual(['water would spill'], [s.reason for s in skips])
        self.assertEqual((20, 60, 6), skips[0].at)

    def test_unloaded_blocks_beside_the_water_leave_it_dry(self):
        world = World()
        del world.ground[(20, 6)]
        pools, skips = world.pools()
        self.assertEqual([], pools)
        self.assertEqual(1, len(skips))

    def test_taken_positions_and_standing_blocks_are_never_written(self):
        world = World()
        world.over[(20, 61, 4)] = 'minecraft:oak_log'       # a pier or trunk standing in the channel
        world.over[(30, 60, 4)] = 'minecraft:smooth_stone'  # a paved ford
        pools, _ = world.pools(taken={(10, 60, 4)}, excluded={(12, 4)})
        blocks = {}
        for pool in pools:
            blocks.update(pool.blocks)
        for q in ((10, 4), (12, 4), (20, 4), (30, 4)):
            self.assertFalse([p for p in blocks if (p[0], p[2]) == q and blocks[p] != sw.BED], q)
        self.assert_held(world, blocks)

    def test_a_deck_overhead_does_not_stop_the_water(self):
        world = World()
        world.over[(20, 64, 4)] = 'minecraft:oak_planks'
        pools, _ = world.pools()
        self.assertEqual('water', pools[0].blocks[(20, 60, 4)])
        self.assertNotIn((20, 64, 4), pools[0].blocks)

    def test_plants_over_the_water_are_cleared(self):
        world = World()
        world.over[(20, 61, 4)] = 'minecraft:fern[]'
        pools, _ = world.pools()
        self.assertEqual(sw.CLEAR, pools[0].blocks[(20, 61, 4)])

    def test_a_built_pool_is_not_planned_again(self):
        world = World()
        world.over.update({p: f'minecraft:{s}' for p, s in world.pools()[0][0].blocks.items()})
        self.assertEqual(([], []), world.pools())


class TestOtherWater(Contained):
    def test_a_cut_never_opens_existing_water(self):
        # floor 59, one channel column a block higher (to be cut), higher water standing beside it
        world = World(lambda x, z: valley(x, z) - 1 + ((x, z) == (20, 4)))
        world.over[(20, 60, 3)] = 'minecraft:water[level=0]'
        pools, _ = world.pools()
        for pool in pools:
            self.assertNotEqual(sw.CLEAR, pool.blocks.get((20, 60, 4)))
        self.assertTrue(pools)

    def test_a_waterlogged_neighbour_stops_a_cut_too(self):
        world = World(lambda x, z: valley(x, z) + ((x, z) == (20, 4)))
        world.over[(20, 62, 4)] = 'minecraft:oak_slab[waterlogged=true]'
        pools, _ = world.pools()
        self.assertNotIn((20, 61, 4), {p for pool in pools for p in pool.blocks})


class TestCrossCell(Contained):
    """The step at x = 0 is also the cell line, so the two pools build in different cells."""

    LINE = [(float(x), 4.5) for x in range(-40, 41)]

    def world(self):
        world = World(lambda x, z: valley(x, z) - 2 * (x >= 0))
        world.ground = {(x, z): valley(x, z) - 2 * (x >= 0) for x in range(-50, 50) for z in range(-24, 30)}
        return world

    def apply_cell(self, world, cell):
        pools, _ = world.pools(self.LINE)
        here = [p for p in pools if sw.pool_cell(p) == cell]
        blocks = sw.plan_blocks(here, self.LINE, world.ground, world.block, cell=cell,
                                reserved=set().union(*(p.water | p.weirs for p in pools)))
        world.over.update({p: full(s) for p, s in blocks.items()})
        return blocks

    def test_each_cell_alone_is_held_and_leaves_the_other_cells_water_bare(self):
        west, east = (-1, 0), (0, 0)
        pools, _ = self.world().pools(self.LINE)
        self.assertEqual({west, east}, {sw.pool_cell(p) for p in pools})
        wanted = {p for pool in pools for p, s in pool.blocks.items() if s == 'water'}
        for order in ((west, east), (east, west)):
            world = self.world()
            for cell in order:
                blocks = self.apply_cell(world, cell)
                for x, y, z in (p for p, s in world.over.items() if s == 'minecraft:water'):
                    for p in ((x + 1, y, z), (x - 1, y, z), (x, y, z + 1), (x, y, z - 1), (x, y - 1, z)):
                        self.assertTrue(sw.holds(world.block(*p)), (order, cell, p))
                self.assertFalse([p for p in wanted - set(blocks)
                                  if blocks.get(p) == sw.BANK], 'grass on the other cell water')
            self.assertEqual(wanted, {p for p, s in world.over.items() if s == 'minecraft:water'}, order)


class TestUndo(unittest.TestCase):
    def test_undo_puts_ghost_ground_and_layer_plants_back(self):
        world = World(lambda x, z: valley(x, z) + ((x, z) == (30, 4)))   # one column to cut
        grass, fern = 'minecraft:grass_block', 'minecraft:fern'
        channel = {(x, world.ground[(x, 4)], 4): grass for x in range(0, 40)}
        with JournalWorld() as jw:
            before = {(x, y, z): world.block(x, y, z) for x in range(-2, 43) for z in range(-1, 10)
                      for y in range(56, 68)}
            jw.blocks.write_many(before)
            jw.build('ground_0_0', 'ground', channel)
            jw.build('decor_0_0', 'decor', {(20, 61, 4): fern})
            built = {p: jw.blocks.read(p) for p in before}
            owned = jw.reg.owned(built, real_only=True)
            taken, yielding = sw.split_owned(owned, {'ground_0_0': 'ground', 'decor_0_0': 'decor'}.__getitem__)
            pools, _ = sw.plan_pools(PATH, world.ground, lambda x, y, z: jw.blocks.read((x, y, z)),
                                     half=1.2, taken=taken)
            blocks = {p: full(s) for p, s in pools[0].blocks.items()}
            consent: dict = {}
            for p in blocks.keys() & yielding.keys():
                consent.setdefault((p[0], p[2]), set()).add(yielding[p])
            jw.build('stream_w1_0_0', 'feature', blocks,
                     modifies_by_column={q: frozenset(v) for q, v in consent.items()})
            self.assertEqual('minecraft:water', jw.blocks.read((20, 60, 4)))
            self.assertEqual(f'minecraft:{sw.CLEAR}', jw.blocks.read((30, 61, 4)))
            jw.reg.change(Undo('stream_w1_0_0'), jw.apply)
            after = {p: jw.blocks.read(p) for p in before}
            self.assertEqual({}, {p: (built[p], after[p]) for p in before if after[p] != built[p]})


class TestOwnersAndSurfaces(unittest.TestCase):
    def test_doors_signs_ladders_crops_and_rails_neither_hold_nor_yield(self):
        for name in ('oak_door[open=false]', 'oak_trapdoor', 'oak_wall_sign', 'ladder', 'wheat[age=3]',
                     'lily_pad', 'rail', 'powered_rail', 'torch', 'wall_torch'):
            state = f'minecraft:{name}'
            self.assertFalse(sw.holds(state), name)
            self.assertFalse(sw.washable(state), name)
            for owner in ('ground', 'trees', 'decor'):
                taken, _ = sw.split_owned({(0, 0, 0): ('p', state)}, lambda _: owner)
                self.assertTrue(taken, (name, owner))

    def test_stream_bank_grass_gives_way_to_a_later_stream_and_ground_gravel_does_not(self):
        owned = {(0, 0, 0): ('stream_w1_0_0', 'minecraft:grass_block'),
                 (1, 0, 0): ('stream_w1_0_0', 'minecraft:water'),
                 (2, 0, 0): ('ground_0_0', 'minecraft:gravel')}
        taken, yielding = sw.split_owned(owned, lambda p: 'ground' if p.startswith('ground') else 'feature')
        self.assertEqual({(0, 0, 0): 'stream_w1_0_0'}, yielding)
        self.assertEqual({(1, 0, 0), (2, 0, 0)}, taken)

    def test_every_mapped_surface_is_excluded(self):
        vmap = SimpleNamespace(water=set(), feat={}, steps={}, open_paved={(1, 1)},
                               kind={(2, 2): 'gravel', (3, 3): 'grass'}, parking_areas=[{(4, 4)}])
        rows = [({'highway': h}, 'line', [(0.0, z + .5), (9.0, z + .5)])
                for h, z in (('service', 20), ('track', 30), ('primary_link', 40))]
        rows.append(({'highway': 'track', 'bridge': 'yes'}, 'line', [(0.0, 50.5), (9.0, 50.5)]))
        out = sw.surface_columns(rows, vmap)
        self.assertTrue({(1, 1), (2, 2), (4, 4), (5, 20), (5, 30), (5, 40)} <= out)
        self.assertFalse({(3, 3), (5, 50)} & out)

    def test_no_grass_on_mapped_surfaces(self):
        world = World()
        pools, _ = world.pools()
        blocks = sw.plan_blocks(pools, LINE, world.ground, world.block, excluded={(20, 0)})
        self.assertNotIn((20, world.ground[(20, 0)], 0), blocks)

    def test_only_layer_air_plants_and_ground_soil_give_way(self):
        owned = {(0, 0, 0): ('g', 'minecraft:grass_block[snowy=false]'),
                 (1, 0, 0): ('g', 'minecraft:light_gray_concrete'),
                 (2, 0, 0): ('d', 'minecraft:fern'),
                 (3, 0, 0): ('t', 'minecraft:oak_log'),
                 (4, 0, 0): ('s', 'minecraft:air'),
                 (5, 0, 0): ('d', 'minecraft:dirt')}
        passes = {'g': 'ground', 'd': 'decor', 't': 'trees', 's': 'feature'}
        taken, yielding = sw.split_owned(owned, passes.__getitem__)
        self.assertEqual({(0, 0, 0): 'g', (2, 0, 0): 'd'}, yielding)
        self.assertEqual({(1, 0, 0), (3, 0, 0), (4, 0, 0), (5, 0, 0)}, taken)

    def test_ghost_banks_become_grass_and_owned_ones_stay(self):
        world = World()
        pools, _ = world.pools()
        mine = (20, 61, 2)
        blocks = sw.plan_blocks(pools, LINE, world.ground, world.block, taken={mine})
        self.assertEqual(sw.BANK, blocks[(19, 61, 2)])
        self.assertEqual(sw.BANK, blocks[(20, world.ground[(20, 0)], 0)])  # the mapped line's dry strip
        self.assertNotIn(mine, blocks)
        self.assertEqual({}, sw.plan_blocks([], LINE, world.ground, world.block))

    def test_covered_and_dry_season_ways_are_skipped(self):
        self.assertIsNone(sw.open_way_reason({'waterway': 'stream'}))
        for extra in ({'tunnel': 'culvert'}, {'layer': '-1'}, {'bridge': 'aqueduct'},
                      {'intermittent': 'yes'}, {'seasonal': 'winter'}):
            self.assertIsNotNone(sw.open_way_reason({'waterway': 'stream', **extra}), extra)
        self.assertIsNotNone(sw.open_way_reason({'waterway': 'drain'}))

    def test_width_tag_then_class(self):
        self.assertEqual(2.0, sw.half_width({'waterway': 'stream', 'width': '4'}))
        self.assertEqual(3.0, sw.half_width({'waterway': 'river', 'width': '30'}))
        self.assertEqual(1.0, sw.half_width({'waterway': 'ditch', 'width': 'narrow'}))

    def test_water_is_written_after_the_blocks_that_hold_it(self):
        plan = Plan('stream_w1_0_0')
        plan.set(0, 60, 0, 'water')
        plan.set(5, 61, 0, sw.WEIR)
        plan.set(9, 62, 0, 'air')
        self.assertEqual(['minecraft:air', f'minecraft:{sw.WEIR}', 'minecraft:water'],
                         [state for _lo, _hi, state in plan.boxes()])
        plan.set(0, 61, 0, 'lily_pad')
        self.assertEqual('minecraft:lily_pad', plan.boxes()[-1][2])

    def test_readiness_needs_no_cell_plan_entry_for_a_stream_build_only(self):
        build = SimpleNamespace(plan='stream_w1_0_0', meta={'kind': sw.KIND})
        self.assertTrue(is_stream_water(build))
        self.assertFalse(is_stream_water(SimpleNamespace(plan='house_1', meta={'kind': sw.KIND})))
        self.assertFalse(is_stream_water(SimpleNamespace(plan='stream_w1_0_0', meta=None)))


if __name__ == '__main__':
    unittest.main()
