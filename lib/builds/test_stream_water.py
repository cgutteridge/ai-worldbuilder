#!/usr/bin/env python3
"""Synthetic tests for water along mapped waterway lines (task 695)."""
from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import cellmath
import stream_water as sw
from cell_readiness import is_stream_water, stream_steps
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


class TestQueuedStep(unittest.TestCase):
    """#726: which cells a way's step covers, and what a run records."""

    def clips(self, root, *features):
        folder = root / 'vector_map' / 'clip'
        folder.mkdir(parents=True)
        (folder / 'lines.geojson').write_text(json.dumps({'features': [
            {'properties': {'osm_id': ref, 'waterway': 'stream', **tags},
             'geometry': {'type': 'LineString', 'coordinates': pts}} for ref, tags, pts in features]}))
        return root / 'vector_map'

    def test_open_waterways_cover_every_cell_the_channel_can_reach(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch('world_frame.transform_epsg', lambda pairs, *_: list(pairs)), \
                mock.patch('world_frame.osgb_to_mc', lambda e, n: (e, n)), \
                mock.patch('world_frame.load_frame', return_value='synthetic'), \
                mock.patch.object(sw.cellmath, 'bounds',
                                  lambda c, m=0: (c[0] * 128 - m, c[1] * 128 - m, c[0] * 128 + 127 + m, c[1] * 128 + 127 + m)):
            clips = self.clips(Path(tmp), ('1', {}, [[-300, 120], [300, 120]]),     # no vertex inside 0,0
                               ('2', {'other_tags': '"tunnel"=>"culvert"'}, [[10, 10], [20, 20]]))
            cells = {c: sorted(sw.open_waterways(c, clips)) for c in ((0, 0), (0, 1), (0, -1), (0, 2))}
            self.assertEqual({(0, 0): ['1'], (0, 1): ['1'], (0, -1): [], (0, 2): []}, cells)
            self.assertEqual(['1', '2'], sorted(sw.waterways((0, 0), clips)))

    def test_a_pool_that_needs_another_cells_weir_waits_for_that_cell(self):
        # The east pool stands a block higher. Its weir belongs in the hole at (-1, 5), whose tall
        # plant the west pool may not clear: that would open the east water.
        line, west, east = TestCrossCell.LINE, (-1, 0), (0, 0)
        world = World()
        world.ground = {(x, z): valley(x, z) + (x >= 0) for x in range(-50, 50) for z in range(-24, 30)}
        world.ground[(-1, 5)] = 59
        world.over.update({(-1, y, 5): 'minecraft:large_fern' for y in (60, 61)})
        pools, skips = world.pools(line)
        self.assertEqual({east}, {sw.pool_cell(p) for p in pools})
        self.assertEqual([(west, east)], [(s.cell, s.waits_on) for s in skips if s.reason == 'water would spill'])
        world.over.update({p: full(b) for pool in pools for p, b in pool.blocks.items()})
        pools, skips = world.pools(line)
        self.assertIn(west, {sw.pool_cell(p) for p in pools})
        self.assertFalse([s for s in skips if s.waits_on])

    def test_a_pool_its_own_cell_or_no_cell_can_close_waits_for_nobody(self):
        skip = sw.Skip('water would spill', 9, (0, 60, 2), (-1, 0))
        self.assertIsNone(sw.waits_on(skip, {(-1, 0): {(0, 60, 2): sw.WEIR}}))
        self.assertIsNone(sw.waits_on(skip, {(0, 0): {(0, 60, 2): sw.CLEAR}}))
        self.assertIsNone(sw.waits_on(skip._replace(reason='pool too small'), {(0, 0): {(0, 60, 2): sw.WEIR}}))

    def test_missing_neighbour_terrain_keeps_the_stretch_beside_it_open(self):
        line, west, east = TestCrossCell.LINE, (-1, 0), (0, 0)

        def missing(world, bare=(), **kwargs):
            return sw.missing_terrain(east, line, 1.2, world.ground, world.block, lambda c: c in bare, **kwargs)
        world = World()
        world.ground = {(x, z): valley(x, z) for x in range(-50, 50) for z in range(-24, 30)}
        self.assertEqual([], missing(world, bare=[west]))                       # solid natural terrain holds
        solid = world.block
        for state in ('minecraft:air', None):
            world.block = lambda x, y, z, state=state: solid(x, y, z) if x >= 0 else state
            self.assertEqual([west], missing(world, bare=[west]))
            pools, skips = world.pools(line)
            self.assertFalse(pools)
            self.assertEqual([None], [s.waits_on for s in skips])
        self.assertEqual([west], missing(world))                                # unread, whatever the journal says
        world.block = lambda x, y, z: solid(x, y, z) if x >= 0 else 'minecraft:air'
        self.assertEqual([], missing(world))                                    # built terrain with a real gap
        world.block = solid
        world.ground = {q: y for q, y in world.ground.items() if q[0] >= 0}
        self.assertEqual([west], missing(world, no_lidar=[west]))
        self.assertEqual([], missing(world))                                    # cached lidar without data there

    def test_unread_blocks_in_the_own_cell_or_at_a_face_keep_the_step_open(self):
        line = TestCrossCell.LINE
        world = World()
        world.ground = {(x, z): valley(x, z) for x in range(-50, 50) for z in range(-24, 30)}
        solid, face = world.block, (-20, 58, 3)
        args = (line, 1.2, world.ground)
        self.assertEqual([], sw.missing_terrain((0, 0), *args, solid, lambda c: False, faces=[face]))
        self.assertEqual([(-1, 0)], sw.missing_terrain(
            (0, 0), *args, lambda *p: None if p == face else solid(*p), lambda c: False, faces=[face]))
        self.assertIn((0, 0), sw.missing_terrain(
            (0, 0), *args, lambda x, y, z: None if x >= 0 else solid(x, y, z), lambda c: False))

    def test_missing_lidar_in_the_bank_search_keeps_the_step_open(self):
        path = [(4.5, float(z)) for z in range(20, 60)]                         # four blocks from the cell line
        world = World()
        args = (path, 1.2, {}, world.block, lambda c: False)
        self.assertEqual([(-1, 0)], sw.missing_terrain((0, 0), *args, no_lidar=[(-1, 0), (5, 5)], bankless={3}))
        self.assertEqual([], sw.missing_terrain((0, 0), *args, no_lidar=[(-1, 0)]))

    def test_a_planned_way_reports_the_neighbour_without_terrain(self):
        synthetic = World()
        synthetic.ground = {(x, z): valley(x, z) for x in range(-70, 70) for z in range(-24, 30)}
        solid = synthetic.block

        def terrain(jw, block):
            world = SimpleNamespace(block=block, prefetch=lambda positions: None)
            with mock.patch.object(sw, 'map_columns', return_value=set()), \
                    mock.patch.object(sw, 'lidar_ground', return_value=(synthetic.ground, {})), \
                    mock.patch.object(Plan, 'capture_inputs'), contextlib.redirect_stdout(io.StringIO()):
                return sw.way_plan('1', {'waterway': 'stream'}, [(-40.0, 4.5), (40.0, 4.5)],
                                   (0, 0), world, jw.reg).terrain
        with JournalWorld() as jw:
            jw.seed((0, 0), ghost_ground=True)
            self.assertEqual(['-1,0'], terrain(jw, lambda *p: solid(*p) if p[0] >= 0 else 'minecraft:air'))
            jw.seed((-1, 0), ghost_ground=True)
            self.assertEqual([], terrain(jw, solid))

    def test_an_apply_with_mismatches_exits_nonzero(self):
        plan = Plan('stream_w1_0_0')
        plan.set(0, 60, 0, 'water')
        with mock.patch.object(sw, 'waterways', return_value={'1': ({'waterway': 'stream'}, LINE)}), \
                mock.patch.object(sw, 'way_plan', return_value=sw.WayPlan(plan, {}, [], ['-1,0'])), \
                mock.patch('cell_registry.view_registry'), mock.patch('site_kit.fresh_planning_world'), \
                mock.patch('site_kit.apply') as apply, contextlib.redirect_stdout(io.StringIO()):
            for bad, code in ((0, 0), (2, 1)):
                apply.return_value = {'planned': 1, 'mismatches': bad}
                self.assertEqual(code, sw.main(['--cell', '0,0', '--apply']))
            self.assertEqual(['-1,0'], apply.call_args.kwargs['meta']['terrain'])

    def test_a_waiting_step_adds_to_its_pools_under_a_new_plan(self):
        with JournalWorld() as jw:
            self.assertEqual('stream_w1_0_0', sw.plan_name('1', (0, 0), jw.reg))
            jw.build('stream_w1_0_0', 'feature', {(1, 60, 1): 'minecraft:water'}, cell=(0, 0),
                     meta={'kind': sw.KIND, 'way': 'w1', 'waiting': ['1,0']})
            self.assertEqual('stream_w1_0_0_2', sw.plan_name('1', (0, 0), jw.reg))
            jw.build('stream_w1_0_0_2', 'feature', {(2, 60, 1): 'minecraft:water'}, cell=(0, 0),
                     meta={'kind': sw.KIND, 'way': 'w1', 'waiting': []})
            self.assertIsNone(sw.plan_name('1', (0, 0), jw.reg))

    def test_only_an_apply_records_that_nothing_was_built(self):
        with JournalWorld() as jw, \
                mock.patch.object(sw, 'waterways', return_value={'1': ({'waterway': 'stream'}, LINE)}), \
                mock.patch.object(sw, 'way_plan', return_value=sw.WayPlan(None, {}, ['1,0'], ['0,1'])), \
                mock.patch('site_kit.fresh_planning_world'), mock.patch('site_kit.planning_world'), \
                mock.patch('cell_registry.open_registry', return_value=jw.reg), \
                mock.patch('readiness_evidence.require_ready') as ready, \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(0, sw.main(['--cell', '0,0', '--offline']))
            self.assertEqual((), jw.reg.notes((0, 0)))
            self.assertEqual(0, sw.main(['--cell', '0,0', '--apply']))
            ready.assert_called_once_with([(0, 0)], 'feature')
            self.assertEqual([{'way': 'w1', 'status': 'waiting', 'cells': ['1,0'], 'terrain': ['0,1'],
                               'lidar': []}], stream_steps(jw.reg, (0, 0), ['w1']))

    def test_a_record_held_by_a_declined_cell_names_restore_stream(self):
        """#748: no stream step lands in a cell where the way is declined."""
        from cell_journal import Note
        with JournalWorld() as jw, mock.patch('cell_registry.open_registry', return_value=jw.reg), \
                mock.patch('readiness_evidence.require_ready'), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            jw.reg.change(Note((-1, 0), 'stream_dismiss', 'culverted', 'w1'))
            sw.record_nothing_built((0, 0), '1', ['-1,0'], [])
            alone = out.getvalue()
            sw.record_nothing_built((0, 0), '1', ['-1,0', '1,0'], [])
        command = 'cell_registry.py --world <world> restore-stream --way 1 --reason R -- -1,0'
        self.assertIn(f'until {command} reopens it', alone)
        self.assertNotIn('lands', alone)
        self.assertIn(f'until the stream step of 1,0 lands or once {command} reopens it', out.getvalue()[len(alone):])
        self.assert_cli_parses(alone[alone.index('cell_registry.py'):alone.index(' reopens')], '-1,0')

    def assert_cli_parses(self, command, cell):
        """The registry CLI's own parser accepts a printed command; nothing is run."""
        import cell_registry
        with mock.patch.object(cell_registry, 'activate_world_from_args') as activate, \
                mock.patch('step_log.run_cli', return_value=0):
            cell_registry.main(command.split()[1:])
        args = activate.call_args.args[0]
        self.assertEqual(('restore-stream', cell, '1'), (args.cmd, args.cell, args.way))

    def test_missing_lidar_is_recorded_apart_from_missing_terrain(self):
        """#739"""
        synthetic = World()
        synthetic.ground = {(x, z): valley(x, z) for x in range(-70, 70) for z in range(-24, 30)}
        ground = {q: y for q, y in synthetic.ground.items() if q[0] >= 0}
        world = SimpleNamespace(block=synthetic.block, prefetch=lambda positions: None)
        with JournalWorld() as jw, mock.patch.object(sw, 'map_columns', return_value=set()), \
                mock.patch.object(sw, 'lidar_ground', return_value=(ground, {(-1, 0): 'no tile'})), \
                mock.patch.object(Plan, 'capture_inputs'), contextlib.redirect_stdout(io.StringIO()):
            jw.seed((0, 0), ghost_ground=True)
            built = sw.way_plan('1', {'waterway': 'stream'}, [(-40.0, 4.5), (40.0, 4.5)], (0, 0), world, jw.reg)
        self.assertEqual(([], ['-1,0']), (built.terrain, built.lidar))

    def test_has_lidar_reads_what_a_run_reads(self):
        """#739"""
        with mock.patch.object(sw, 'lidar_ground', return_value=({}, {(1, 0): 'no tile'})) as read:
            self.assertFalse(sw.has_lidar((1, 0)))
            read.return_value = ({}, {})
            self.assertTrue(sw.has_lidar((1, 0)))
        self.assertEqual([(1, 0)], [sw.cellmath.cell_of(*q) for q in read.call_args.args[0]])

    def test_no_pool_reaching_a_declined_cell_is_built_by_a_neighbour(self):
        """#739: two cells, one stretch level across their edge and a higher one wholly in the run cell."""
        from cell_journal import Note
        synthetic = World()
        synthetic.ground = {(x, z): valley(x, z) + (x >= 40) for x in range(-90, 140) for z in range(-24, 30)}
        world = SimpleNamespace(block=synthetic.block, prefetch=lambda positions: None)
        line = [(-30.0, 4.5), (80.0, 4.5)]

        def run(*declined):
            with JournalWorld() as jw, mock.patch.object(sw, 'map_columns', return_value=set()), \
                    mock.patch.object(sw, 'lidar_ground', return_value=(synthetic.ground, {})), \
                    mock.patch.object(Plan, 'capture_inputs'), contextlib.redirect_stdout(io.StringIO()) as out:
                jw.seed((0, 0), ghost_ground=True)
                for cell in declined:
                    jw.reg.change(Note(cell, 'stream_dismiss', 'culverted', 'w1'))
                built = sw.way_plan('1', {'waterway': 'stream'}, line, (0, 0), world, jw.reg)
            wet = {(x, z) for (x, _y, z), state in built.plan.cells.items()
                   if 'water' in state or sw.WEIR in state}
            return built, wet, out.getvalue()

        built, wet, _ = run()
        self.assertTrue(any(x < 0 for x, _z in wet))
        self.assertEqual([], built.waiting)
        built, held, said = run((-1, 0))
        self.assertTrue(held)
        self.assertTrue(held < wet)
        self.assertEqual({(0, 0)}, {sw.cellmath.cell_of(*q) for q in held})
        self.assertGreaterEqual(min(x for x, _z in held), 39)           # the level stretch across the edge is dry
        self.assertEqual(['-1,0'], built.waiting)                       # so that a restore reopens this step
        self.assertIn('reach a cell where the stream is declined: -1,0', said)
        self.assertNotIn('pools need the stream step', said)

    def test_a_declined_way_is_not_planned(self):
        """#739"""
        from cell_journal import Note
        with JournalWorld() as jw, contextlib.redirect_stdout(io.StringIO()) as out:
            jw.reg.change(Note((0, 0), 'stream_dismiss', 'culverted', 'w1'))
            self.assertIsNone(sw.way_plan('1', {'waterway': 'stream'}, LINE, (0, 0), None, jw.reg))
        said = out.getvalue()
        self.assertIn('declined in cell 0,0 (culverted)', said)
        self.assert_cli_parses(said[said.index('cell_registry.py'):said.index(' takes that back')], '0,0')


class TestPlanCost(unittest.TestCase):
    """A cell's plan reads the map once and never rasterises a whole large polygon (task 738)."""

    def map_columns(self, features, columns):
        import ground_sources
        import osm_footprints
        sizes = []

        def poly_cells(rings_list, box=None, _real=ground_sources.poly_cells):
            out = _real(rings_list, box)
            sizes.append(len(out))
            return out

        with tempfile.TemporaryDirectory() as td:
            cache = Path(td) / 'clip.geojson'
            cache.write_text(json.dumps({'type': 'FeatureCollection', 'features': features}))
            with mock.patch.object(osm_footprints, 'cached_geojson_paths', return_value=[cache]) as read, \
                    mock.patch.object(osm_footprints, 'OSMIndex') as index, \
                    mock.patch('world_frame.osgb_to_mc', side_effect=lambda e, n: (e, n)), \
                    mock.patch.object(ground_sources, 'poly_cells', poly_cells), \
                    mock.patch.object(sw, 'poly_cells', poly_cells):
                index.return_value.cells.return_value = {}
                out = sw.map_columns(columns)
        self.assertEqual(1, read.call_count)
        return out, max(sizes)

    def test_a_polygon_read_for_one_cell_still_counts_in_every_cell_it_covers(self):
        size = cellmath.CELL
        for tags in ({'natural': 'water'}, {'highway': 'pedestrian'}):
            with self.subTest(**tags):
                # Vertices in the first cell only, apart from the far end nine cells east.
                ring = [[2, 2], [2, 12], [size * 9, 12], [size * 9, 2], [2, 2]]
                feature = {'type': 'Feature', 'properties': tags,
                           'geometry': {'type': 'Polygon', 'coordinates': [ring]}}
                columns = [(5, 6), (size * 4 + 5, 6), (size * 4 + 5, 40)]
                out, largest = self.map_columns([feature], columns)
                self.assertEqual({(5, 6), (size * 4 + 5, 6)}, out & set(columns))
                self.assertLessEqual(largest, (size + 16) ** 2)

    def test_the_mapped_line_is_rasterised_a_fixed_number_of_times(self):
        world = World()
        solid = world.block
        with JournalWorld() as jw:
            jw.seed((0, 0), ghost_ground=True)
            with mock.patch.object(sw, 'map_columns', return_value=set()), \
                    mock.patch.object(sw, 'lidar_ground', return_value=(world.ground, {})), \
                    mock.patch.object(sw, 'line_cells', wraps=sw.line_cells) as raster, \
                    mock.patch.object(Plan, 'capture_inputs'), contextlib.redirect_stdout(io.StringIO()):
                sw.way_plan('1', {'waterway': 'stream'}, LINE, (0, 0), SimpleNamespace(block=solid),
                            jw.reg)
        self.assertLessEqual(raster.call_count, 8)


if __name__ == '__main__':
    unittest.main()
