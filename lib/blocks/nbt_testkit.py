"""Minimal NBT writer for structure fixtures (production ``nbt_read`` has no write path)."""
from __future__ import annotations

import gzip
import struct
from pathlib import Path

END, BYTE, SHORT, INT, LONG, FLOAT, DOUBLE, BYTE_ARRAY, STRING, LIST, COMPOUND = range(11)


class T:
    def __init__(self, kind, value):
        self.kind, self.value = kind, value


def _w(t: T) -> bytes:
    k, v = t.kind, t.value
    if k == BYTE:
        return struct.pack('>b', v)
    if k == SHORT:
        return struct.pack('>h', v)
    if k == INT:
        return struct.pack('>i', v)
    if k == STRING:
        b = v.encode('utf-8')
        return struct.pack('>H', len(b)) + b
    if k == LIST:
        sub, items = v
        return bytes([sub]) + struct.pack('>i', len(items)) + b''.join(_w(i) for i in items)
    if k == COMPOUND:
        out = b''
        for name, child in v.items():
            nb = name.encode('utf-8')
            out += bytes([child.kind]) + struct.pack('>H', len(nb)) + nb + _w(child)
        return out + b'\x00'
    raise ValueError(k)


def _named_root(compound: T, name: str = '') -> bytes:
    nb = name.encode('utf-8')
    return bytes([compound.kind]) + struct.pack('>H', len(nb)) + nb + _w(compound)


def write_structure(path: Path, *, size, palette, blocks, block_nbt=None) -> None:
    """Write a gzip structure ``.nbt`` with relative ``blocks`` and a ``palette``.

    ``block_nbt`` is ``{pos: {name: T}}`` block entity data.
    """
    pal_tags = []
    for entry in palette:
        if isinstance(entry, str):
            pal_tags.append(T(COMPOUND, {'Name': T(STRING, entry)}))
        else:
            name, props = entry
            prop_map = {k: T(STRING, v) for k, v in props.items()}
            pal_tags.append(T(COMPOUND, {
                'Name': T(STRING, name),
                'Properties': T(COMPOUND, prop_map),
            }))
    block_tags = []
    for (x, y, z), state_i in blocks.items():
        fields = {
            'pos': T(LIST, (INT, [T(INT, x), T(INT, y), T(INT, z)])),
            'state': T(INT, state_i),
        }
        if block_nbt and (x, y, z) in block_nbt:
            fields['nbt'] = T(COMPOUND, block_nbt[(x, y, z)])
        block_tags.append(T(COMPOUND, fields))
    root = T(COMPOUND, {
        'size': T(LIST, (INT, [T(INT, c) for c in size])),
        'palette': T(LIST, (COMPOUND, pal_tags)),
        'blocks': T(LIST, (COMPOUND, block_tags)),
        'entities': T(LIST, (COMPOUND, [])),
        'DataVersion': T(INT, 4903),
    })
    path.write_bytes(gzip.compress(_named_root(root)))
