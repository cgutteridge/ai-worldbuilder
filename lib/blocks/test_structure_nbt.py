"""#123: parse Java structure ``.nbt`` templates (before_<plan> backups)."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from nbt_testkit import T, BYTE, COMPOUND, INT, LIST, LONG, STRING, write_structure
from nbt_read import BYTE_ARRAY, FLOAT, INT_ARRAY, LONG_ARRAY, Tag
from structure_nbt import (absolute_blocks, palette_state, read_block_entities, read_structure_file,
                           snbt, structure_file_path)

class TestPaletteState(unittest.TestCase):
    def test_name_only(self):
        self.assertEqual(palette_state({'Name': 'minecraft:stone'}), 'minecraft:stone')

    def test_sorted_properties(self):
        self.assertEqual(
            palette_state({
                'Name': 'minecraft:oak_stairs',
                'Properties': {'half': 'bottom', 'facing': 'east'},
            }),
            'minecraft:oak_stairs[facing=east,half=bottom]',
        )


class TestReadStructureFile(unittest.TestCase):
    def test_relative_blocks_and_size(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'before_demo.nbt'
            write_structure(
                path,
                size=(2, 2, 1),
                palette=['minecraft:air', 'minecraft:dirt',
                         ('minecraft:oak_stairs', {'facing': 'north', 'half': 'bottom'})],
                blocks={(0, 0, 0): 1, (1, 0, 0): 2, (0, 1, 0): 0},
            )
            size, rel = read_structure_file(path)
            self.assertEqual(size, (2, 2, 1))
            self.assertEqual(rel[(0, 0, 0)], 'minecraft:dirt')
            self.assertEqual(rel[(1, 0, 0)], 'minecraft:oak_stairs[facing=north,half=bottom]')
            self.assertEqual(rel[(0, 1, 0)], 'minecraft:air')

    def test_absolute_blocks_add_origin(self):
        rel = {(0, 0, 0): 'minecraft:dirt', (1, 2, 3): 'minecraft:stone'}
        abs_ = absolute_blocks(rel, (100, 50, -20))
        self.assertEqual(abs_[(100, 50, -20)], 'minecraft:dirt')
        self.assertEqual(abs_[(101, 52, -17)], 'minecraft:stone')

    def test_structure_file_path(self):
        root = Path('/save')
        self.assertEqual(
            structure_file_path(root, 'worldbuilder:before_house'),
            root / 'generated' / 'worldbuilder' / 'structures' / 'before_house.nbt',
        )


class TestReadBlockEntities(unittest.TestCase):
    def test_snbt_arrays_and_wide_numbers(self):
        self.assertEqual(snbt(Tag(COMPOUND, {
            'f': Tag(FLOAT, 1.5), 'l': Tag(LONG, 9), 'b': Tag(BYTE_ARRAY, bytes([1, 255])),
            'i': Tag(INT_ARRAY, [2, -3]), 'n': Tag(LONG_ARRAY, [4])})),
            '{"f":1.5f,"l":9L,"b":[B;1b,-1b],"i":[I;2,-3],"n":[L;4L]}')

    def test_snbt_keeps_types_and_escapes_text(self):
        sign = {'is_waxed': T(BYTE, 1),
                'front_text': T(COMPOUND, {'messages': T(LIST, (STRING, [T(STRING, 'say "hi"\nbye')])),
                                           'count': T(INT, 3)})}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'before_demo.nbt'
            write_structure(path, size=(2, 1, 1), palette=['minecraft:oak_sign'],
                            blocks={(0, 0, 0): 0, (1, 0, 0): 0}, block_nbt={(1, 0, 0): sign})
            self.assertEqual(read_block_entities(path), {
                (1, 0, 0): '{"is_waxed":1b,"front_text":{"messages":["say \\"hi\\"\\nbye"],"count":3}}'})


if __name__ == '__main__':
    unittest.main()
