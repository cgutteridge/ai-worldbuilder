"""Synthetic-only tests for front gables and per-house walls (task 707)."""
import hashlib
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import house_build as H
from test_roof_geometry import rotated_rect


def block_cells(x0, z0, x1, z1):
    return {(x, z) for x in range(x0, x1) for z in range(z0, z1)}


def load(spec):
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / 'spec.json'
        path.write_text(json.dumps(spec))
        return H.load_spec(path)


def build(footprints, **changes):
    """Full house build over synthetic footprints ``{label: columns}``, floor y=30, front N by default."""
    front = changes.pop('front', 'N')
    mode = changes.pop('mode', 'each')
    cols = {c: i for i, cells in enumerate(footprints.values()) for c in cells}
    index = mock.Mock()
    index.cells.return_value = cols
    index.buildings = [(None, {'osm_way_id': 1 + i}) for i in range(len(footprints))]
    spec = {'name': 'synthetic_gables', 'ways': {str(1 + i): no for i, no in enumerate(footprints)},
            'roofs': dict.fromkeys(footprints, 'brick'), 'roof_pitch': dict.fromkeys(footprints, 1),
            'groups': [{'nos': list(footprints), 'front': front, 'mode': mode}], 'floor_min': 30}
    spec.update(changes)
    spec = load(spec)
    live = mock.Mock(block=lambda x, y, z: 'minecraft:stone' if y < 30 else 'minecraft:air')
    registry = mock.Mock(owned=lambda *a, **kw: {}, owners=lambda *a, **kw: {}, entries=lambda **kw: [])
    with mock.patch.object(H.osm_footprints, 'OSMIndex', return_value=index), \
            mock.patch.object(H.osm_footprints, 'guard', return_value={'outside': {}}), \
            mock.patch.object(H, 'fresh_planning_world', return_value=live), \
            mock.patch('floor_reference.floor_reference', return_value=30), \
            mock.patch('floor_reference.outside_ground', side_effect=lambda ps: dict.fromkeys(ps, 29)), \
            mock.patch('site_kit.interior_ground_clears', return_value=set()), \
            mock.patch('cell_registry.view_registry', return_value=registry), \
            mock.patch('roof_colour_evidence.building_lines', return_value=[]), \
            redirect_stdout(io.StringIO()):
        return H.build(spec)


def digest(plan):
    rows = sorted((q, s.removeprefix('minecraft:')) for q, s in plan.cells.items())
    return hashlib.sha256(json.dumps(rows).encode()).hexdigest()


def bare(plan, q):
    return plan.cells.get(q, 'minecraft:air').removeprefix('minecraft:')


SEMI = {'A': block_cells(0, 0, 8, 10), 'B': block_cells(8, 0, 16, 10)}
ONE = {'A': block_cells(0, 0, 11, 11)}


class UnchangedTest(unittest.TestCase):
    """Hashes captured before task 707: a spec without the new keys builds the same blocks.

    The rotated hash was recaptured for task 724, which adds glass to angled walls.
    """

    CASES = {
        'semi_pitched': (SEMI, {}),
        'semi_group': (SEMI, {'mode': 'group'}),
        'flatish': (SEMI, {'roof_pitch': {}}),
        'rotated': ({'A': rotated_rect(14, 9, 25)}, {'front': 'S'}),
    }
    EXPECTED = {
        'semi_pitched': 'b027e0fb70d218d067b91601672a2ec3b8698ef9b3a067f841a2bcfca10e876b',
        'semi_group': 'ce7289b81729cddfada4fc832822f49cccdaa27684a5d8e545d4760ce8be5eca',
        'flatish': '4f594c59879c3905cb9d5699f5f11f077abfc3ad99549897d05de2d9e69caf0f',
        'rotated': 'd4ddf4ea6503e91c710f6419b5a77b7ef018b2aaf65ba19b1c648522ab5d38e0',
    }

    def test_specs_without_gables_or_walls_are_unchanged(self):
        for name, (footprints, changes) in self.CASES.items():
            with self.subTest(name):
                self.assertEqual(digest(build(footprints, **changes)), self.EXPECTED[name])
                self.assertEqual(digest(build(footprints, walls={}, gables={}, **changes)),
                                 self.EXPECTED[name])


class SpecValidationTest(unittest.TestCase):
    def spec(self, **changes):
        return {'name': 'x', 'ways': {'1': 'A'}, 'roofs': {'A': 'brick'}, 'roof_pitch': {'A': 1},
                'groups': [{'nos': ['A'], 'front': 'N'}], **changes}

    def test_walls_must_name_a_house_and_a_full_block(self):
        for block in ('white_concrete', 'minecraft:stone_bricks', 'bricks', 'oak_planks', 'red_terracotta'):
            with self.subTest(block=block):
                spec = load(self.spec(walls={'A': block}))
                self.assertEqual(spec['walls']['A'], block.removeprefix('minecraft:'))
        for walls in ([], {'B': 'stone'}):
            with self.subTest(walls=walls), self.assertRaisesRegex(SystemExit, 'walls'):
                load(self.spec(walls=walls))

    def test_walls_refuse_partial_falling_block_entity_and_hazard_blocks(self):
        for block in ('no_such_block', 'brick_slab', 'oak_stairs', 'glass', 'oak_door', 'air', 'stone[x=1]', 1,
                      'chest', 'white_bed', 'end_rod', 'cobweb', 'scaffolding', 'light', 'structure_void',
                      'farmland', 'sand', 'gravel', 'tnt', 'white_concrete_powder', 'magma_block',
                      'infested_stone_bricks', 'furnace', 'bricks ', ' bricks', 'bricks\n', ''):
            with self.subTest(block=block), self.assertRaisesRegex(SystemExit, r"walls\['A'\].*not an allowed"):
                load(self.spec(walls={'A': block}))

    def test_every_allowed_wall_block_is_a_known_whole_block(self):
        from block_reference import is_partial, known_block
        self.assertIn(H.WALL, H.WALL_BLOCKS)
        self.assertEqual([b for b in sorted(H.WALL_BLOCKS) if not known_block(b) or is_partial(b)], [])

    def test_gable_rows_are_checked(self):
        spec = load(self.spec(gables={'A': [{}]}))
        self.assertEqual(spec['gables']['A'], [{'at': 'centre', 'width': 5}])
        for gables in ([], {'B': [{}]}, {'A': []}, {'A': {}}, {'A': [{'at': 'middle'}]},
                       {'A': [{'width': 2}]}, {'A': [{'width': True}]}, {'A': [{'depth': 2}]}, {'A': ['left']}):
            with self.subTest(gables=gables), self.assertRaisesRegex(SystemExit, 'gables'):
                load(self.spec(gables=gables))

    def test_gables_need_a_pitched_column_roof_without_dormers(self):
        for changes in ({'roof_pitch': {'A': 0.5}}, {'roof_fit': {'A': 'octant'}},
                        {'body': {'A': {'dormers': 1}}}):
            with self.subTest(changes=changes), self.assertRaisesRegex(SystemExit, 'gables'):
                load(self.spec(gables={'A': [{}]}, **changes))


class WallsTest(unittest.TestCase):
    def test_each_house_of_one_spec_takes_its_own_wall(self):
        plan = build(SEMI, walls={'A': 'white_concrete', 'B': 'stone_bricks'},
                     chimneys={'A': [{'at': [3, 5]}]})
        for y in (30, 32, 35):
            self.assertEqual(bare(plan, (0, y, 5)), 'white_concrete')
            self.assertEqual(bare(plan, (15, y, 5)), 'stone_bricks')
        # the party wall column belongs to the lower-index house
        self.assertEqual(bare(plan, (7, 33, 5)), 'white_concrete')
        # attic backing under the roof follows the house, the chimney stays brick
        self.assertEqual(bare(plan, (1, 36, 5)), 'white_concrete')
        self.assertEqual(bare(plan, (13, 36, 5)), 'stone_bricks')
        pot = next(q for q, s in plan.cells.items() if 'flower_pot' in s)
        self.assertEqual(bare(plan, (pot[0], pot[1] - 1, pot[2])), 'bricks')

    def test_an_unlisted_house_keeps_brick(self):
        plan = build(SEMI, walls={'B': 'stone_bricks'})
        self.assertEqual(bare(plan, (0, 32, 5)), 'bricks')

    def test_wall_top_course_stays_wall_under_the_roof(self):
        plan = build(ONE, walls={'A': 'white_concrete'})
        for x in (0, 10):
            self.assertEqual(bare(plan, (x, 35, 5)), 'white_concrete')


class GableTest(unittest.TestCase):
    def eave_row(self, plan, z, xs=range(0, 11)):
        """Highest non-air y per x along one row."""
        return [max(y for (qx, y, qz), s in plan.cells.items()
                    if (qx, qz) == (x, z) and not s.endswith('air')) for x in xs]

    def assert_clean(self, plan):
        from roof_lint import stair_shape_mismatches
        H.guard_roof_jogs(plan)   # the main roof under the gables must still be straight
        self.assertEqual(stair_shape_mismatches(plan.cells), [])

    def test_centre_gable_raises_a_wall_triangle_on_the_front(self):
        plain = build(ONE)
        plan = build(ONE, walls={'A': 'white_concrete'}, gables={'A': [{'width': 7}]})
        front = self.eave_row(plan, 0)
        base = self.eave_row(plain, 0)
        self.assertEqual(front[:2] + front[9:], base[:2] + base[9:])
        self.assertEqual([y - base[5] for y in front[2:9]], [0, 1, 2, 3, 2, 1, 0])
        # the front face under the verge is wall, not a second layer of roof
        for x in range(3, 8):
            for y in range(36, front[x]):
                self.assertEqual(bare(plan, (x, y, 0)), 'white_concrete', (x, y))
        # the slopes are stairs climbing to the gable ridge, over the front wall and its overhang
        for z in (-1, 0):
            for x, facing in ((3, 'east'), (4, 'east'), (6, 'west'), (7, 'west')):
                y = self.eave_row(plan, z)[x]
                self.assertIn(f'brick_stairs[facing={facing}', bare(plan, (x, y, z)), (x, z))
        self.assert_clean(plan)

    def test_gable_ridge_runs_back_into_the_main_roof(self):
        plain = build(ONE)
        plan = build(ONE, gables={'A': [{'width': 5}]})
        self.assertGreater(self.eave_row(plan, 0)[5], self.eave_row(plain, 0)[5])
        self.assertGreater(self.eave_row(plan, 1)[5], self.eave_row(plain, 1)[5])
        for z in (6, 8, 10, 11):
            self.assertEqual(self.eave_row(plan, z), self.eave_row(plain, z), z)
        self.assertLessEqual(max(y for _x, y, _z in plan.cells if plan.cells[_x, y, _z] != 'minecraft:air'),
                             max(y for _x, y, _z in plain.cells if plain.cells[_x, y, _z] != 'minecraft:air'))

    def test_left_and_right_are_as_seen_from_the_street(self):
        for front, left_end in (('N', 'high'), ('S', 'low')):
            with self.subTest(front=front):
                face = 0 if front == 'N' else 10
                plain = self.eave_row(build(ONE, front=front), face)
                raised = self.eave_row(build(ONE, front=front, gables={'A': [{'at': 'left', 'width': 5}]}), face)
                changed = [x for x in range(11) if raised[x] != plain[x]]
                self.assertTrue(changed)
                self.assertTrue(all(x >= 5 if left_end == 'high' else x <= 5 for x in changed), changed)

    def test_side_fronts(self):
        for front, face, low_end in (('E', 10, False), ('W', 0, True)):
            with self.subTest(front=front):
                def row(plan):
                    return [max(y for (qx, y, qz), s in plan.cells.items()
                                if (qx, qz) == (face, z) and not s.endswith('air')) for z in range(11)]
                plain = row(build(ONE, front=front))
                raised = row(build(ONE, front=front, gables={'A': [{'at': 'right', 'width': 5}]}))
                changed = [z for z in range(11) if raised[z] != plain[z]]
                self.assertTrue(changed)
                # facing a W front (looking east) the right hand is south; facing E it is north
                self.assertTrue(all(z >= 5 if low_end else z <= 5 for z in changed), changed)

    def test_a_semi_pair_with_one_gable_each_in_one_spec(self):
        for mode in ('each', 'group'):
            with self.subTest(mode=mode):
                plain = build(SEMI, mode=mode)
                plan = build(SEMI, mode=mode, walls={'A': 'white_concrete'},
                             # facing south from the street, A (west) is on the right: both at the outer ends
                             gables={'A': [{'at': 'right', 'width': 5}], 'B': [{'at': 'left', 'width': 5}]})
                xs = range(0, 16)
                front, base = self.eave_row(plan, 0, xs), self.eave_row(plain, 0, xs)
                changed = {x for x in xs if front[x] > base[x]}
                self.assertTrue(changed & set(range(0, 5)) and changed & set(range(11, 16)), changed)
                self.assertFalse(changed & set(range(6, 10)), changed)
                self.assert_clean(plan)

    def test_angled_gables_do_not_trip_the_ridge_jog_guard(self):
        for degrees, size, pitch, front, at in ((21, (14, 9), 1, 'N', 'right'), (35, (14, 9), .75, 'S', 'right'),
                                                (77, (20, 10), 1, 'N', 'right'), (84, (20, 10), 1, 'N', 'left')):
            with self.subTest(degrees=degrees, front=front, at=at):
                build({'A': rotated_rect(*size, degrees)}, front=front, roof_pitch={'A': pitch},
                      gables={'A': [{'at': at}]})

    def test_angled_house_takes_a_gable_along_its_own_front(self):
        cells = {'A': rotated_rect(14, 9, 25)}
        plain = build(cells, front='S')
        plan = build(cells, front='S', gables={'A': [{'width': 7}]})
        self.assertNotEqual(plan.cells, plain.cells)
        self.assert_clean(plan)

    def test_gable_wider_than_the_house_is_narrowed(self):
        cells = {'A': block_cells(0, 0, 7, 9)}
        self.assertEqual(build(cells, gables={'A': [{'width': 15}]}).cells,
                         build(cells, gables={'A': [{'width': 7}]}).cells)


if __name__ == '__main__':
    unittest.main()
