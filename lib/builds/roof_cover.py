"""Open roof covers over mapped ``building=roof`` outlines: canopies, porches, awnings (#777).

The spec key ``covers`` of both builders: ``{label: {material, height?, post?}}``, where ``label``
names roof ways in ``ways``. A cover is one roof layer over the outline's open columns (the ones
:func:`cell_features.roof_outlines` leaves to a roof build), posts near the outline's corners and
air beneath. It has no walls, floor, storeys or group.
"""
from __future__ import annotations

from dataclasses import dataclass
import math

from roof_material import block_id_names, family_variants

DEFAULT_HEIGHT = 3       # roof layer above the floor reference
MIN_HEIGHT = 3           # walking room under the roof
CLEAR_ABOVE = 8          # ghost massing cleared above the roof layer
POST_GAP = 3             # nearer post sites than this share one post
KEYS = frozenset({'material', 'height', 'post'})


def cover_state(material, *, context: str) -> str:
    """Resolve a cover to a known bottom slab or full block.

    @param material: roof family or block id
    @param context: cover name for a planning or validation error
    @returns: block state
    @raises SystemExit: when the material cannot provide a known non-air roof block
    """
    from site_kit import AIR_IDS

    if isinstance(material, str):
        variants = family_variants(material)
        known = block_id_names()
        slab = variants.get('slab', '').removeprefix('minecraft:')
        if slab.endswith('_slab') and slab in known:
            return f"{variants['slab']}[type=bottom]"
        block = variants['full'].removeprefix('minecraft:')
        if block in known and block not in AIR_IDS:
            return variants['full']
    raise SystemExit(f'{context} material must be a roof family or block id that provides a known non-air roof block')


def covers_only(spec: dict) -> bool:
    """Whether every mapped way in the spec names a declared cover."""
    ways, covers = spec.get('ways'), spec.get('covers')
    return (isinstance(ways, dict) and isinstance(covers, dict)
            and all(isinstance(label, str) and label in covers for label in ways.values()))


def place_roof_block(builder, pos, state: str) -> None:
    """Place a cover roof block and preserve its bottom-half slab through apply."""
    from site_kit import is_bottom_half_slab

    builder.set(*pos, state)
    if is_bottom_half_slab(state):
        builder.p.keep_slab_cells.add(pos)


def _known(block: str) -> bool:
    return block.removeprefix('minecraft:') in block_id_names()


def validate(path, spec: dict) -> dict:
    """Validate the optional ``covers`` table of a spec.

    @param path: spec path (for error text)
    @param spec: spec with ``ways``
    @returns: the table (empty when absent)
    @raises SystemExit: on a bad row, or a label that is also a walled building
    """
    covers = spec.get('covers', {})
    if not isinstance(covers, dict):
        raise SystemExit(f'{path}: covers must be a label-to-object table')
    labels = set((spec.get('ways') or {}).values())
    grouped = {no for g in spec.get('groups') or () for no in g.get('nos', ())}
    for label, row in covers.items():
        pref = f'{path}: covers[{label!r}]'
        if label not in labels:
            raise SystemExit(f'{pref} needs a roof way under that label in ways')
        if label in grouped or any(label in (spec.get(k) or {}) for k in ('storeys', 'roofs', 'facade_plan')):
            raise SystemExit(f'{pref} is a roof with no walls; leave it out of storeys, roofs, groups '
                             'and facade_plan')
        if not isinstance(row, dict) or set(row) - KEYS:
            raise SystemExit(f'{pref} must be an object with keys {", ".join(sorted(KEYS))}')
        cover_state(row.get('material'), context=pref)
        height = row.get('height', DEFAULT_HEIGHT)
        if type(height) is not int or height < MIN_HEIGHT:
            raise SystemExit(f'{pref} height must be an integer >= {MIN_HEIGHT}')
        post = row.get('post')
        if post is not None and (not isinstance(post, str) or (post != 'none' and not _known(post))):
            raise SystemExit(f'{pref} post must be a block id or "none"')
    return covers


def outlines(idx, spec: dict, name: str) -> dict[str, dict]:
    """Open columns, post sites and wall columns of every declared cover.

    @param idx: OSMIndex
    @param spec: spec with ``ways``, ``covers`` and optional ``exclude``
    @param name: plan name (for error text)
    @returns: ``{label: {'columns', 'corners', 'walls'}}``
    @raises SystemExit: a listed way is not a mapped roof outline, or has no open column
    """
    from cell_features import roof_outlines
    from coverage import ROOF_OUTLINE, scan_polygon

    covers = spec.get('covers') or {}
    wanted = {str(way): label for way, label in spec['ways'].items() if label in covers}
    out = {label: {'columns': set(), 'corners': [], 'walls': set()} for label in covers}
    seen = set()
    for rings, props in idx.buildings:
        way = str(props.get('osm_way_id') or props.get('osm_id'))
        if way not in wanted or props.get('building') != ROOF_OUTLINE:
            continue
        xs, zs = zip(*rings[0])
        box = (math.floor(min(xs)), math.floor(min(zs)), math.ceil(max(xs)), math.ceil(max(zs)))
        for _rings, found, columns, contacts in roof_outlines(idx, box):
            if found is not props:
                continue
            seen.add(way)
            row = out[wanted[way]]
            row['columns'] |= columns
            row['corners'] += list(rings[0])
            for _count, other, _props in contacts:
                row['walls'] |= set(scan_polygon(other, (box[0] - 2, box[1] - 2, box[2] + 2, box[3] + 2)))
    missing = sorted(set(wanted) - seen)
    if missing:
        raise SystemExit(f'{name}: cover ways {missing} are not mapped building=roof outlines')
    for label, row in out.items():
        for box in (spec.get('exclude') or {}).get(label, ()):
            row['columns'] -= {c for c in row['columns']
                               if box[0] <= c[0] <= box[2] and box[1] <= c[1] <= box[3]}
        if not row['columns']:
            raise SystemExit(f'{name}: cover {label} has no open columns outside walled buildings')
    return out


def post_columns(corners, columns: set, walls: set) -> list:
    """The open column nearest each outline vertex, except where a wall already holds the roof.

    @param corners: outline vertices
    @param columns: open columns of the cover
    @param walls: walled building columns
    @returns: post columns, at least :data:`POST_GAP` apart
    """
    posts: list = []
    for vx, vz in corners:
        x, z = min(sorted(columns), key=lambda c: (c[0] + .5 - vx) ** 2 + (c[1] + .5 - vz) ** 2)
        if any((x + dx, z + dz) in walls for dx in (-1, 0, 1) for dz in (-1, 0, 1)):
            continue
        if all(max(abs(x - px), abs(z - pz)) >= POST_GAP for px, pz in posts):
            posts.append((x, z))
    return posts


@dataclass
class CoverPlacement:
    """Roof cells written for one declared cover and the counts from planning it."""

    label: str
    roof_y: int
    state: str
    roof_cells: set[tuple[int, int, int]]
    posts: int
    earlier_cells: int


def lay(builder, found: dict, *, grids: dict | None = None, wall: str) -> list[CoverPlacement]:
    """Add every declared cover to a finished plan.

    Planned non-air blocks of the same plan stay, and so do the blocks an earlier feature owns (a
    neighbour's eaves; its cleared air is owned by nobody, so it is roofed), except the builds
    the spec lists in ``modifies``, which the cover replaces. Other real owners (a
    decor shed) are left to the builder's ownership guard, which names the undo.

    @param builder: house or feature ``Build`` with ``name``, ``spec``, ``p`` and ``set``
    @param found: :func:`outlines` result
    @param grids: optional ``{label: lidar ground grid}``
    @param wall: post block when a cover names none
    @returns: roof placements to check against the finished plan
    """
    from build_ownership import preview_undone
    from cell_features import is_feature_build
    from cell_registry import view_registry
    from floor_reference import floor_reference, outside_ground
    from site_kit import full

    placements = []
    for label, outline in found.items():
        row, columns = builder.spec['covers'][label], outline['columns']
        grid = (grids or {}).get(label)
        floor = floor_reference(builder.name, label, columns, builder.spec['floor_min'], grid)
        ground = {c: floor if y is None else y for c, y in outside_ground(columns, grid).items()}
        roof_y = max(floor + row.get('height', DEFAULT_HEIGHT), max(ground.values()) + MIN_HEIGHT)
        state = full(cover_state(row.get('material'), context=f'{builder.name}: cover {label}'))
        cells = {(x, y, z): 'air' for x, z in columns
                 for y in range(ground[x, z] + 1, roof_y + CLEAR_ABOVE + 1)}
        cells.update({(x, roof_y, z): state for x, z in columns})
        post = row.get('post') or wall
        posts = [] if post == 'none' else post_columns(outline['corners'], columns, outline['walls'])
        cells.update({(x, y, z): post for x, z in posts for y in range(ground[x, z] + 1, roof_y)})

        left = 0
        owned = view_registry().owned(cells, exclude={builder.name, *preview_undone()}, real_only=True)
        replaced = set(builder.spec.get('modifies', ()))
        for q, (owner, _state) in owned.items():
            if owner not in replaced and is_feature_build(owner):
                del cells[q]
                left += 1
        roof_cells = set()
        for q, new in cells.items():
            planned = builder.p.cells.get(q)
            if planned is None or planned.split('[', 1)[0].removeprefix('minecraft:') == 'air':
                if q[1] == roof_y:
                    place_roof_block(builder, q, new)
                    roof_cells.add(q)
                else:
                    builder.set(*q, new)
        placements.append(CoverPlacement(label, roof_y, state, roof_cells, len(posts), left))
    return placements


def report(plan, placements: list[CoverPlacement]) -> list[str]:
    """Report surviving roof columns and refuse a cover with no roof in the finished plan."""
    lines = []
    for cover in placements:
        roofed = sum(plan.cells.get(q) == cover.state for q in cover.roof_cells)
        if not roofed:
            raise SystemExit(f'{plan.name}: cover {cover.label} places no roof block at y={cover.roof_y}')
        lines.append(f'cover {cover.label}: {roofed} roof column(s) at y={cover.roof_y}, '
                     f'{cover.posts} post(s); {cover.earlier_cells} position(s) left to earlier features')
    return lines
