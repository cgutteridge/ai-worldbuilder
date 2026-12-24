"""Read Java-edition structure ``.nbt`` templates (site_kit ``before_<plan>`` backups).

Gzip-compressed named compounds with ``size``, ``palette``, and ``blocks`` (relative
``pos`` + palette index). Used to compare a post-undo world against the pre-build
snapshot (#123). Read-only — never writes structure files.
"""
from __future__ import annotations

import gzip
from pathlib import Path
from typing import Mapping

from block_store import Pos, canonical_state
from nbt_read import (BYTE, BYTE_ARRAY, COMPOUND, DOUBLE, FLOAT, INT, INT_ARRAY, LIST, LONG, LONG_ARRAY, SHORT,
                      STRING, Tag, read_named_root)


def palette_state(entry: Mapping) -> str:
    """Canonical block state from a structure palette entry (dict or NBT-decoded map).

    @param entry: ``{'Name': id}`` or ``{'Name': id, 'Properties': {k: v}}``
        (values may be plain strings or ``Tag`` with ``.value``)
    @returns: canonical ``minecraft:...`` state string
    """
    name = _plain(entry['Name'])
    props = entry.get('Properties')
    if not props:
        return canonical_state(name)
    raw = props.value if hasattr(props, 'value') else props
    pairs = {str(k): str(_plain(v)) for k, v in raw.items()}
    prop_s = ','.join(f'{k}={pairs[k]}' for k in sorted(pairs))
    return canonical_state(f'{name}[{prop_s}]')


def structure_file_path(save_root: Path | str, namespaced: str) -> Path:
    """On-disk path for a namespaced structure id under a world save.

    This is where the save mod writes (``structures``). The game itself reads ``structure``
    (26.2), so it cannot load these files once it has dropped them from memory: read them here.

    @param save_root: Minecraft save directory (contains ``generated/``)
    @param namespaced: e.g. ``worldbuilder:before_house``
    @returns: ``…/generated/<ns>/structures/<local>.nbt``
    """
    ns, _, local = namespaced.partition(':')
    if not ns or not local:
        raise ValueError(f'expected namespace:local structure id, got {namespaced!r}')
    return Path(save_root) / 'generated' / ns / 'structures' / f'{local}.nbt'


def read_structure_file(path: Path | str) -> tuple[tuple[int, int, int], dict[Pos, str]]:
    """Decode a gzip structure template into size and relative block map.

    @param path: ``.nbt`` file (gzip-compressed)
    @returns: ``((sx, sy, sz), {(x, y, z): canonical_state})`` with positions relative
        to the structure origin
    @raises OSError: file missing or unreadable
    @raises ValueError: NBT shape is not a structure template
    """
    root = _root(path)
    try:
        size_tags = root['size'].value[1]
        size = (int(size_tags[0].value), int(size_tags[1].value), int(size_tags[2].value))
        palette = [palette_state(_tag_map(e)) for e in root['palette'].value[1]]
        blocks: dict[Pos, str] = {}
        for b in root['blocks'].value[1]:
            bm = _tag_map(b)
            pos_tags = bm['pos'].value[1] if hasattr(bm['pos'], 'value') else bm['pos']
            x, y, z = (int(_plain(pos_tags[0])), int(_plain(pos_tags[1])), int(_plain(pos_tags[2])))
            state_i = int(_plain(bm['state']))
            blocks[(x, y, z)] = palette[state_i]
    except (KeyError, IndexError, TypeError, AttributeError) as exc:
        raise ValueError(f'not a structure template: {path}: {exc}') from exc
    return size, blocks


def read_block_entities(path: Path | str) -> dict[Pos, str]:
    """Block entity data (sign text, container items, ...) stored in a structure template.

    @param path: ``.nbt`` file (gzip-compressed)
    @returns: ``{relative pos: SNBT compound}``, only for blocks that carry data
    @raises OSError: file missing or unreadable
    @raises ValueError: NBT shape is not a structure template
    """
    root = _root(path)
    try:
        out: dict[Pos, str] = {}
        for b in root['blocks'].value[1]:
            bm = _tag_map(b)
            if 'nbt' in bm and bm['nbt'].value:
                pos = tuple(int(_plain(v)) for v in bm['pos'].value[1])
                out[pos] = snbt(bm['nbt'])
    except (KeyError, IndexError, TypeError, AttributeError) as exc:
        raise ValueError(f'not a structure template: {path}: {exc}') from exc
    return out


_SUFFIX = {BYTE: 'b', SHORT: 's', INT: '', LONG: 'L', FLOAT: 'f', DOUBLE: 'd'}
_ARRAY = {BYTE_ARRAY: ('B', 'b'), INT_ARRAY: ('I', ''), LONG_ARRAY: ('L', 'L')}


def snbt(tag: Tag) -> str:
    """SNBT text of one tag, keeping its numeric type (for ``block_entity_set_nbt``).

    @param tag: decoded NBT value
    @returns: e.g. ``{"is_waxed":1b}``
    """
    kind, v = tag.kind, tag.value
    if kind in _SUFFIX:
        return f'{v}{_SUFFIX[kind]}'
    if kind == STRING:
        return _quoted(v)
    if kind == COMPOUND:
        return '{' + ','.join(f'{_quoted(k)}:{snbt(child)}' for k, child in v.items()) + '}'
    if kind == LIST:
        return '[' + ','.join(snbt(child) for child in v[1]) + ']'
    if kind in _ARRAY:
        head, suffix = _ARRAY[kind]
        items = [n - 256 if n > 127 else n for n in v] if kind == BYTE_ARRAY else v
        return f'[{head};' + ','.join(f'{n}{suffix}' for n in items) + ']'
    raise ValueError(f'unknown NBT tag kind {kind}')


def _quoted(text: str) -> str:
    # the value ends up in a one-line /data command, so line breaks are escaped too
    for char, escape in (('\\', '\\\\'), ('"', '\\"'), ('\n', '\\n'), ('\r', '\\r'), ('\t', '\\t')):
        text = text.replace(char, escape)
    return f'"{text}"'


def _root(path: Path | str) -> Mapping:
    raw = Path(path).read_bytes()
    try:
        data = gzip.decompress(raw)
    except OSError:
        data = raw
    return read_named_root(data).value


def absolute_blocks(relative: Mapping[Pos, str], origin: tuple[int, int, int] | list[int]) -> dict[Pos, str]:
    """Translate relative structure positions to absolute world coordinates.

    @param relative: ``{(dx, dy, dz): state}`` from :func:`read_structure_file`
    @param origin: structure save ``from`` corner ``[x, y, z]``
    @returns: ``{(x, y, z): state}`` in world space
    """
    ox, oy, oz = int(origin[0]), int(origin[1]), int(origin[2])
    return {(ox + x, oy + y, oz + z): s for (x, y, z), s in relative.items()}


def _plain(v):
    return v.value if hasattr(v, 'value') else v


def _tag_map(tag) -> dict:
    """Compound tag → plain dict (``Tag`` values kept for nested lists)."""
    raw = tag.value if hasattr(tag, 'value') else tag
    if not isinstance(raw, dict):
        raise TypeError(f'expected compound, got {type(raw)!r}')
    return raw
