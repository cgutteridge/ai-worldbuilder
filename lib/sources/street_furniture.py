#!/usr/bin/env python3
"""Street furniture kinds for the decor pass: map points, recipes, designer specs.

Mapped OSM point tags (bench, bin, bike rack, lamp, bollard, sign, picnic table, traffic signals,
pedestrian crossing, traffic island) become one furniture kind each. The decor layer places a small block recipe on paving at
that column. Observed imagery or street-view furniture can also be recorded in
``reference/decor-furniture.json`` (same idea as trees-extra-crowns.json).
Road spacing and land-use density never supply unobserved furniture.

Extract presets (GDAL OSM layer + WHERE) live here so world ``osm_extract`` and
tests share one vocabulary for fetching points into ``reference/vector_map``.
"""
from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from pathlib import Path

import cellmath  # noqa: E402
from script_env import ROOT  # noqa: E402

from barrier_vocab import BARRIER_KINDS  # noqa: E402

# Stable kind ids used in recipes, specs, and dry-run reports.
KINDS = (
    'bench',
    'waste_basket',
    'bicycle_parking',
    'street_lamp',
    'bollard',
    'sign',
    'picnic_table',
    'picnic_table_round',
    'traffic_signals',
    'crossing',
    'traffic_island',
)

# Street lamp heights in blocks (about metres), lantern included: a fence column with a lantern on top
# (#718). Residential columns are about 5 to 6 m and main-road ones about 8 m. A designer row or
# observation may record a ``height``; :func:`set_lamp_heights` picks one per lamp. Under a canopy the
# placer shortens a lamp, never below ``LAMP_MIN_HEIGHT``.
LAMP_HEIGHT = 6
MAIN_ROAD_LAMP_HEIGHT = 8
LAMP_MIN_HEIGHT = 3
LAMP_MAX_HEIGHT = 12
MAIN_ROAD_CLASSES = frozenset(
    name + suffix for name in ('motorway', 'trunk', 'primary', 'secondary') for suffix in ('', '_link'))
LAMP_ROAD_REACH = 5     # blocks from a main carriageway's edge within which a lamp is that road's
LAMP_MATCH_REACH = 1    # a recorded height applies to a lamp on its column or one of the eight around it


def lamp_stack(height: int) -> list[tuple[int, str]]:
    """Fence post with a lantern on top, ``height`` blocks in all."""
    return [(dy, 'nether_brick_fence') for dy in range(1, height)] + [(height, 'lantern')]


# Block stacks relative to the live surface: (dy_above_surface, block).
# dy=1 is the first air cell above the top solid.
RECIPES: dict[str, list[tuple[int, str]]] = {
    'waste_basket': [(1, 'cauldron'), (2, 'iron_trapdoor')],
    'bicycle_parking': [(1, 'iron_bars')],
    'street_lamp': lamp_stack(LAMP_HEIGHT),
    'bollard': [(1, 'stone_brick_wall')],
    'sign': [(1, 'oak_sign')],
    # Road-edge kinds (#334). Signal pole and head; a Belisha-style beacon post for a crossing without
    # signals; a raised kerb slab for a mapped island (the only kind that stands on the carriageway).
    'traffic_signals': [(1, 'andesite_wall'), (2, 'andesite_wall'), (3, 'black_concrete')],
    'crossing': [(1, 'white_concrete'), (2, 'orange_concrete')],
    'traffic_island': [(1, 'stone_brick_slab[type=bottom]')],
}

# OSM puts a signal or crossing node on the carriageway centreline, where no post can stand. These kinds
# move to the nearest column the usual checks accept, at most ROADSIDE_REACH blocks away (#334).
ROADSIDE_KINDS = frozenset({'traffic_signals', 'crossing'})
ROADSIDE_REACH = 4
# A mapped island is a raised bed in the road: it skips the path-line and carriageway refusals.
ON_ROAD_KINDS = frozenset({'traffic_island'})

# Multi-block kinds (#305, docs/specs/decor-furniture-footprints.md): rows ``(dx, dz, dy, block)``
# in canonical rotation 0. Every column is within ``FOOTPRINT_RADIUS`` of the anchor
# (``decor_layer.decor_columns`` warms one ring). Directional block states rotate with their offsets.
FOOTPRINT_RADIUS = 1
FOOTPRINTS: dict[str, list[tuple[int, int, int, str]]] = {
    # The observed coordinate is one seat. Rotation 0 faces north and extends east.
    'bench': [
        (0, 0, 1, 'spruce_stairs[facing=north,half=bottom]'),
        (1, 0, 1, 'spruce_stairs[facing=north,half=bottom]'),
    ],
    'picnic_table': (
        [(dx, 0, 1, 'spruce_slab[type=top]') for dx in (-1, 0, 1)]
        + [(dx, dz, 1, 'spruce_slab[type=bottom]') for dz in (-1, 1) for dx in (-1, 0, 1)]),
    'picnic_table_round': [
        (0, 0, 1, 'spruce_slab[type=top]'),
        (-1, 0, 1, 'spruce_slab[type=bottom]'), (1, 0, 1, 'spruce_slab[type=bottom]'),
        (0, -1, 1, 'spruce_slab[type=bottom]'), (0, 1, 1, 'spruce_slab[type=bottom]')],
}
FURNITURE_KINDS = frozenset(RECIPES) | frozenset(FOOTPRINTS)
ROTATIONS = (0, 90, 180, 270)

# Real Minecraft wall blocks used elsewhere in this repo (decor / garden / block ref).
# Recipe ``*_wall`` names must be one of these — ``smooth_stone_wall`` is not a block.
REAL_WALL_BLOCKS = frozenset({
    'brick_wall',
    'stone_brick_wall',
    'cobblestone_wall',
    'andesite_wall',
})

# GDAL OSM extract jobs: (gdal_layer, SQL WHERE, default model tags).
# Installed into world osm_extract ``LAYER_PRESETS['furniture']`` by the tool
# shim (``shims/osm_extract.py``) via :func:`install_furniture_layer_preset`.
EXTRACT_JOBS: list[tuple[str, str, list[str]]] = [
    (
        'points',
        (
            "amenity IN ('bench','waste_basket','bicycle_parking') "
            "OR highway = 'street_lamp' "
            "OR other_tags LIKE '%\"leisure\"=>\"picnic_table\"%' "
            "OR barrier = 'bollard' "
            "OR highway IN ('traffic_signals','crossing') "
            "OR other_tags LIKE '%\"traffic_calming\"=>\"island\"%' "
            "OR traffic_sign IS NOT NULL "
            "OR information IS NOT NULL"
        ),
        ['context'],
    ),
]


def install_furniture_layer_preset(
    layer_presets: dict[str, list[tuple[str, str, list[str]]]],
) -> None:
    """Wire :data:`EXTRACT_JOBS` into an osm_extract ``LAYER_PRESETS`` dict.

    Overwrites any existing ``furniture`` entry so the tool vocabulary is the
    single source of truth for fetching street-furniture points into
    ``reference/vector_map``.

    @param layer_presets: mutable world (or test) ``LAYER_PRESETS`` mapping
    """
    layer_presets['furniture'] = list(EXTRACT_JOBS)

INFERRED = 'inference'   # provenance source that is a guess, never an observation

DESIGNER_SPEC = ROOT / 'reference' / 'decor-furniture.json'

# Live surface kinds that may host street furniture (plaza / paved walk).
# Surfaces furniture must not stand on (car lanes); lawn, gravel, paths and paving are fine.
ROAD_KINDS = frozenset({'tarmac', 'mark', 'kerb'})


# ``crossing=*`` values of a highway=crossing node that carries signals (current and legacy UK names).
SIGNALLED_CROSSINGS = frozenset({'traffic_signals', 'pelican', 'puffin', 'toucan', 'pegasus'})


def classify(tags: dict) -> str | None:
    """Map OSM tags to a furniture kind, or None when not street furniture.

    @param tags: flattened feature properties (including other_tags merges)
    @returns: one of :data:`KINDS`, or None
    """
    amenity = tags.get('amenity')
    if amenity == 'bench':
        return 'bench'
    if amenity == 'waste_basket':
        return 'waste_basket'
    if amenity == 'bicycle_parking':
        return 'bicycle_parking'
    if tags.get('highway') == 'street_lamp':
        return 'street_lamp'
    if tags.get('barrier') == 'bollard':
        return 'bollard'
    if tags.get('leisure') == 'picnic_table':
        return 'picnic_table'
    if tags.get('highway') == 'traffic_signals':
        return 'traffic_signals'
    if tags.get('highway') == 'crossing':
        crossing = tags.get('crossing')
        if crossing == 'unmarked':                       # a dropped kerb, nothing to stand
            return None
        if crossing in SIGNALLED_CROSSINGS or tags.get('crossing:signals') == 'yes':
            return 'traffic_signals'
        return 'crossing'
    if tags.get('traffic_calming') == 'island':
        return 'traffic_island'
    if tags.get('traffic_sign') or tags.get('information') or tags.get('tourism') == 'information':
        return 'sign'
    return None


def roadside_candidates(x: int, z: int, reach: int = ROADSIDE_REACH) -> list[tuple[int, int]]:
    """Columns within ``reach`` blocks of ``(x, z)``, nearest first (ties by x, then z), anchor excluded.

    @param x: mapped node column
    @param z: mapped node column
    @param reach: largest straight-line distance in blocks
    """
    ring = [(x + dx, z + dz) for dx in range(-reach, reach + 1) for dz in range(-reach, reach + 1)
            if (dx or dz) and dx * dx + dz * dz <= reach * reach]
    return sorted(ring, key=lambda q: ((q[0] - x) ** 2 + (q[1] - z) ** 2, q))


def recipe(kind: str) -> list[tuple[int, str]]:
    """Block stack for one furniture kind.

    @param kind: furniture kind id
    @returns: list of (dy_above_surface, block id without ``minecraft:``)
    @raises KeyError: unknown kind
    """
    return list(RECIPES[kind])


def rotate_offset(dx: int, dz: int, rotation: int) -> tuple[int, int]:
    """Offset turned ``rotation`` degrees clockwise seen from above (north is -z): east becomes south."""
    for _ in range((rotation // 90) % 4):
        dx, dz = -dz, dx
    return dx, dz


def rotate_block_state(block: str, rotation: int) -> str:
    """Rotate a block's ``facing`` state clockwise with its footprint offset."""
    name, separator, raw_states = block.partition('[')
    if not separator:
        return block
    states = raw_states.removesuffix(']').split(',')
    facings = ('north', 'east', 'south', 'west')
    turns = (rotation // 90) % 4
    for i, state in enumerate(states):
        key, equals, value = state.partition('=')
        if key == 'facing' and equals and value in facings:
            states[i] = f'facing={facings[(facings.index(value) + turns) % 4]}'
    return f"{name}[{','.join(states)}]"


def footprint(kind: str, rotation: int = 0, height: int | None = None) -> list[tuple[int, int, int, str]]:
    """Rows ``(dx, dz, dy, block)`` of one furniture kind at ``rotation``, about its anchor column.

    A single-column kind is ``[(0, 0, dy, block), ...]`` whatever the rotation, so the placer has one
    code path for every kind.

    @param kind: furniture kind id
    @param rotation: 0, 90, 180 or 270 degrees clockwise from above
    @param height: street lamp height in blocks (default :data:`LAMP_HEIGHT`); other kinds ignore it
    @raises KeyError: unknown kind
    """
    if kind == 'street_lamp' and height:
        return [(0, 0, dy, block) for dy, block in lamp_stack(height)]
    if kind in FOOTPRINTS:
        return [(*rotate_offset(dx, dz, rotation), dy, rotate_block_state(block, rotation))
                for dx, dz, dy, block in FOOTPRINTS[kind]]
    return [(0, 0, dy, block) for dy, block in RECIPES[kind]]


def parse_rotation(raw) -> tuple[int | None, str]:
    """``(rotation, '')`` for a missing (0) or valid value, ``(None, reason)`` for one that is not a multiple of 90."""
    if raw is None or raw == '':
        return 0, ''
    try:
        n = int(raw)
    except (TypeError, ValueError):
        return None, f'rotation {raw!r} is not 0, 90, 180 or 270'
    if isinstance(raw, float) and raw != n or n % 90:
        return None, f'rotation {raw!r} is not 0, 90, 180 or 270'
    return n % 360, ''


OUTBUILDING_KINDS = frozenset({'shed', 'garage'})   # designer traces: ``cells`` plus an evidence id (#251)


def _int_cells(raw) -> list[list[int]]:
    out = []
    for c in raw:
        try:
            out.append([int(c[0]), int(c[1])])
        except (TypeError, ValueError, IndexError):
            continue
    return out


def _load_designer_entry(cell: tuple[int, int], path: Path | None = None) -> dict:
    """Raw designer JSON entry for one cell, or ``{}`` when missing/invalid."""
    spec = Path(path) if path is not None else DESIGNER_SPEC
    if not spec.is_file():
        return {}
    try:
        data = json.loads(spec.read_text())
    except (OSError, json.JSONDecodeError):
        return {}
    entry = data.get(f'{cell[0]},{cell[1]}')
    return entry if isinstance(entry, dict) else {}


def designer_source(item: Mapping, *, require_observation: bool = False) -> tuple[str, str]:
    """Map a designer row to (source, confidence); furniture needs an explicit observation.

    @param item: row with ``source``, ``evidence`` and ``note`` (each optional)
    @param require_observation: a ``designer`` source alone is then an inference
    @returns: ``('photo_read'|'aerial', 'medium')`` or ``('inference', 'low')``
    """
    blob = f"{item.get('evidence') or ''} {item.get('note') or ''}".lower()
    if ('photo' in blob or 'streetview' in blob or 'street view' in blob
            or item.get('source') == 'photo_read'):
        return 'photo_read', 'medium'
    if ('aerial' in blob or item.get('source') == 'aerial'
            or (item.get('source') == 'designer' and not require_observation)):
        return 'aerial', 'medium'
    return INFERRED, 'low'


def designer_items(cell: tuple[int, int], path: Path | None = None) -> list[dict]:
    """Observed furniture and proposed barrier strips for one cell.

    File shape: ``{"tx,tz": {"evidence": "...", "items": [
      {"x","z","kind","note"?,"evidence"?,"source"? (aerial|photo_read),"evidence_ids"?,
       "rotation"? (picnic_table kinds: 0|90|180|270 clockwise; x,z is the centre)},
      {"kind":"hedge","cells":[[x,z],...],"note"?,"allow_against_build"?},
      {"kind":"shed"|"garage","cells":[[x,z],...],"evidence_ids":["<id>"],"note"?}
    ]}}``.
    Missing file or missing cell key → empty list.

    @param cell: (tx, tz)
    @param path: override spec path (tests)
    @returns: item dicts (furniture with ``x``/``z``/``kind``, or barriers with ``cells``)
    """
    entry = _load_designer_entry(cell, path)
    if not entry:
        return []
    evidence = str(entry['evidence']) if entry.get('evidence') else ''
    out: list[dict] = []
    for raw in entry.get('items') or []:
        if not isinstance(raw, dict):
            continue
        kind = raw.get('kind')
        if kind in FURNITURE_KINDS:
            try:
                x, z = int(raw['x']), int(raw['z'])
            except (KeyError, TypeError, ValueError):
                continue
            source = raw.get('source') if raw.get('source') in ('aerial', 'photo_read') else 'designer'
            item = {'x': x, 'z': z, 'kind': kind, 'source': source}
            if kind in FOOTPRINTS:
                rotation, error = parse_rotation(raw.get('rotation'))
                item['rotation'] = rotation if rotation is not None else 0
                if error:
                    item['rotation_error'] = error
            if raw.get('note'):
                item['note'] = str(raw['note'])
            if raw.get('evidence') or evidence:
                item['evidence'] = str(raw.get('evidence') or evidence)
            if raw.get('evidence_ids'):
                item['evidence_ids'] = list(raw['evidence_ids'])
            out.append(item)
            continue
        if kind in OUTBUILDING_KINDS and raw.get('cells'):
            cells = _int_cells(raw['cells'])
            if not cells:
                continue
            item = {'kind': kind, 'cells': cells, 'source': 'designer'}
            ids = raw.get('evidence_ids') or ([raw['evidence_id']] if raw.get('evidence_id') else [])
            if ids:
                item['evidence_ids'] = [str(i) for i in ids]
            if raw.get('note'):
                item['note'] = str(raw['note'])
            if raw.get('evidence') or evidence:
                item['evidence'] = str(raw.get('evidence') or evidence)
            if raw.get('evidence_ids'):
                item['evidence_ids'] = list(raw['evidence_ids'])
            out.append(item)
            continue
        if kind in BARRIER_KINDS and raw.get('cells'):
            cells = []
            for c in raw['cells']:
                try:
                    cells.append([int(c[0]), int(c[1])])
                except (TypeError, ValueError, IndexError):
                    continue
            if not cells:
                continue
            item = {
                'kind': kind,
                'cells': cells,
                'source': 'designer',
                'allow_against_build': bool(raw.get('allow_against_build', kind == 'hedge')),
            }
            if raw.get('note'):
                item['note'] = str(raw['note'])
            if raw.get('evidence') or evidence:
                item['evidence'] = str(raw.get('evidence') or evidence)
            if raw.get('evidence_ids'):
                item['evidence_ids'] = list(raw['evidence_ids'])
            out.append(item)
    return out


def designer_observations(cell: tuple[int, int], path: Path | None = None) -> list[dict]:
    """Photo/aerial observations that classify lidar objects or record uncertainty.

    File shape under the cell key: ``"observations": [{"kind", "note"?,
    "cell": [x,z]?, "source": "photo_read"|"aerial"?, "evidence_ids": [...]?,
    "unresolved_reason"?}]``. Coordinate-bearing permanent furniture labels can
    authorize a detected lidar object's placement; source defaults to photo_read.
    Missing coordinates or unresolved_reason keep observations unresolved.

    @param cell: (tx, tz)
    @param path: override spec path (tests)
    @returns: observation dicts for the decor plan
    """
    entry = _load_designer_entry(cell, path)
    out: list[dict] = []
    for raw in entry.get('observations') or []:
        if not isinstance(raw, dict) or not raw.get('kind'):
            continue
        obs = {'kind': str(raw['kind'])}
        if raw.get('rotation') is not None:
            obs['rotation'] = raw['rotation']
        if raw.get('cell') is not None:
            try:
                obs['cell'] = [int(raw['cell'][0]), int(raw['cell'][1])]
            except (TypeError, ValueError, IndexError):
                continue
        if raw.get('source'):
            obs['source'] = str(raw['source'])
        if raw.get('evidence_ids'):
            obs['evidence_ids'] = list(raw['evidence_ids'])
        if raw.get('note'):
            obs['note'] = str(raw['note'])
        if raw.get('unresolved_reason'):
            obs['unresolved_reason'] = str(raw['unresolved_reason'])
        elif entry.get('evidence'):
            obs['note'] = obs.get('note') or str(entry['evidence'])
        out.append(obs)
    return out


def parse_lamp_height(raw) -> int | None:
    """A recorded lamp height in whole blocks, held to the buildable range; None when missing or not a number."""
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    if not 0 < value < math.inf:
        return None
    return min(LAMP_MAX_HEIGHT, max(LAMP_MIN_HEIGHT, round(value)))


def observed_lamp_heights(cell: tuple[int, int], path: Path | None = None) -> dict[tuple[int, int], int]:
    """Lamp heights a designer read from imagery, by column.

    Reads ``height`` on ``street_lamp`` rows under ``items`` (``x``, ``z``) and ``observations``
    (``cell``) of the designer file. An unresolved row records nothing, and nor does one the decor
    plan reads as inference: an ``items`` row with no photo or aerial in its ``source``, ``note`` or
    evidence (the row's own, else the cell's), or an observation with another ``source``.

    @param cell: (tx, tz)
    @param path: override spec path (tests)
    @returns: ``{(x, z): height}``
    """
    entry = _load_designer_entry(cell, path)
    out: dict[tuple[int, int], int] = {}
    rows = [(raw, False) for raw in entry.get('items') or []]
    rows += [(raw, True) for raw in entry.get('observations') or []]
    for raw, observation in rows:
        if (not isinstance(raw, dict) or raw.get('kind') != 'street_lamp'
                or raw.get('unresolved_reason') or raw.get('source') == INFERRED):
            continue
        if observation:
            source = raw.get('source') or 'photo_read'
        else:
            source = designer_source({**raw, 'evidence': raw.get('evidence') or entry.get('evidence')},
                                     require_observation=True)[0]
        if source not in ('photo_read', 'aerial'):
            continue
        column = _as_column(raw['cell'] if 'cell' in raw else (raw.get('x'), raw.get('z')))
        height = parse_lamp_height(raw.get('height'))
        if column is not None and height is not None:
            out[column] = height
    return out


def on_main_road(x: int, z: int, road_lines: Sequence[Mapping]) -> bool:
    """True when column ``(x, z)`` is within :data:`LAMP_ROAD_REACH` of a main carriageway's edge.

    @param road_lines: ``{'highway', 'points', 'half'}`` per mapped carriageway
        (``OSMGround.road_lines`` and ``deck_road_lines``; tunnels are in neither)
    """
    point = (x + 0.5, z + 0.5)
    return any(
        cellmath.segment_distance(point, a, b)[0] <= line['half'] + LAMP_ROAD_REACH
        for line in road_lines if line.get('highway') in MAIN_ROAD_CLASSES
        for a, b in zip(line['points'], line['points'][1:]))


def set_lamp_heights(
    items: Sequence[Mapping],
    road_lines: Sequence[Mapping] = (),
    observed: Mapping[tuple[int, int], int] | None = None,
) -> list[dict]:
    """Copies of furniture rows, each street lamp given its ``height``.

    A recorded height (the lamp's own column first, then the nearest one) wins over the road class;
    other lamps stand :data:`MAIN_ROAD_LAMP_HEIGHT` beside a main road and :data:`LAMP_HEIGHT` elsewhere.

    @param items: ``{x, z, kind, ...}`` rows for the placer
    @param road_lines: mapped carriageways (:func:`on_main_road`)
    @param observed: :func:`observed_lamp_heights`
    """
    observed = observed or {}
    out = []
    for item in items:
        row = dict(item)
        if row.get('kind') == 'street_lamp':
            x, z = int(row['x']), int(row['z'])
            near = sorted(
                ((a - x) ** 2 + (b - z) ** 2, (a, b)) for a, b in observed
                if max(abs(a - x), abs(b - z)) <= LAMP_MATCH_REACH)
            row['height'] = (observed[near[0][1]] if near
                             else MAIN_ROAD_LAMP_HEIGHT if on_main_road(x, z, road_lines)
                             else LAMP_HEIGHT)
        out.append(row)
    return out


# One list for every furniture and outbuilding kind (#443, I-062). A column inside the
# false item, never a plan id: the id follows the blob's lowest column and can move.
# Who rejected the item is the row's ``by``; a row without one is ``unknown`` (#710).
OWNER_NOT_REAL = 'owner: not real'
AGENT_NOT_REAL = 'agent: not real'
UNKNOWN_NOT_REAL = 'unknown: not real'
# Precedence when several rows name one item: the first of these wins.
NOT_REAL_REASONS = (OWNER_NOT_REAL, AGENT_NOT_REAL, UNKNOWN_NOT_REAL)
_REASON_BY = {'owner': OWNER_NOT_REAL, 'agent': AGENT_NOT_REAL}


def rejected_items(cell: tuple[int, int], path: Path | None = None) -> list[dict]:
    """Rejections for one cell: each names a column inside a false decor item.

    File shape under the cell key, beside ``items`` and ``observations``:
    ``"rejected_items": [{"cell": [x, z], "by": "owner"|"agent", "note": "..."}]``.
    ``by`` says who made the judgement; any other or missing value is left off and the
    rejection reads as unknown. The note is never parsed for it. One list covers every
    furniture and outbuilding kind (shed, garage, table, bin, bench, and any later
    kind). Missing file, cell or list → empty list. A row without a usable column
    is skipped.

    @param cell: (tx, tz)
    @param path: override spec path (tests)
    @returns: ``[{'cell': [x, z], 'by'?, 'note'?}]``
    """
    entry = _load_designer_entry(cell, path)
    out: list[dict] = []
    for raw in entry.get('rejected_items') or []:
        if not isinstance(raw, dict) or raw.get('cell') is None:
            continue
        try:
            column = [int(raw['cell'][0]), int(raw['cell'][1])]
        except (TypeError, ValueError, IndexError):
            continue
        row = {'cell': column}
        if raw.get('by') in _REASON_BY:
            row['by'] = raw['by']
        if raw.get('note'):
            row['note'] = str(raw['note'])
        out.append(row)
    return out


def _as_column(pair) -> tuple[int, int] | None:
    try:
        return int(pair[0]), int(pair[1])
    except (TypeError, ValueError, IndexError):
        return None


def _rejection_columns(rejected) -> dict[tuple[int, int], set[str]]:
    """Reasons recorded against each rejected column; a bare pair is ``unknown``."""
    cols: dict[tuple[int, int], set[str]] = {}
    for raw in rejected or ():
        row = raw if isinstance(raw, Mapping) else {'cell': raw}
        column = _as_column(row.get('cell'))
        if column is not None:
            cols.setdefault(column, set()).add(_REASON_BY.get(row.get('by'), UNKNOWN_NOT_REAL))
    return cols


def _item_columns(item: Mapping) -> set[tuple[int, int]]:
    """Columns inside a decor item: anchor, listed cells, and a furniture footprint.

    @param item: plan item or a thin furniture row (``x`` / ``z`` / ``kind``)
    @returns: columns a veto may name
    """
    cols: set[tuple[int, int]] = set()
    if item.get('cell') is not None:
        column = _as_column(item['cell'])
        if column is not None:
            cols.add(column)
    for key in ('cells', 'evidence_cells', 'lidar_cells'):
        for pair in item.get(key) or ():
            column = _as_column(pair)
            if column is not None:
                cols.add(column)
    kind = item.get('kind')
    anchor = _as_column(item['cell']) if item.get('cell') is not None else None
    if anchor is None and item.get('x') is not None and item.get('z') is not None:
        anchor = _as_column((item.get('x'), item.get('z')))
    if anchor is not None and kind in FURNITURE_KINDS:
        try:
            rotation = int(item.get('rotation') or 0)
        except (TypeError, ValueError):
            rotation = 0
        for dx, dz, _dy, _block in footprint(kind, rotation):
            cols.add((anchor[0] + dx, anchor[1] + dz))
    elif anchor is not None and item.get('cell') is None:
        cols.add(anchor)
    return cols


def veto_reason(item: Mapping, rejected) -> str:
    """Why ``rejected`` stops ``item`` (who called it not real), else ``''``.

    ``rejected`` is the list from :func:`rejected_items`, or bare ``(x, z)`` pairs.
    The match uses the item's columns. The plan id is never consulted.

    @param item: decor plan item, or a dict carrying ``cell``, ``cells`` or ``x`` and ``z``
    @param rejected: rejection entries; empty means no veto
    @returns: one of :data:`NOT_REAL_REASONS` or ``''``
    """
    veto = _rejection_columns(rejected)
    if not veto:
        return ''
    hits: set[str] = set()
    for column in _item_columns(item) & veto.keys():
        hits |= veto[column]
    return next((reason for reason in NOT_REAL_REASONS if reason in hits), '')
