"""Where water meets structure supports, the support reaches the bed (#661).

A structure plans its piers and fill from the lidar surface, which over water is the water
surface, so water built under one would leave it standing on water. The support carries on
down instead: a real pier stands on the bed, and leaving the ghost column in place would
show placeholder blocks under it. Both build orders are covered:

* structure first: the structure's entry records each support column's lowest block
  (``meta['supports']``), and the water build places that block, not water, down to its bed
  (:func:`structure_supports`). Those blocks belong to the water body's entry, which requires
  the structure (:func:`required_structures`): the water is undone before the structure.
* water first: the structure build extends its own support down through the owned water
  (:func:`through_water`) and names that water in ``modifies``; undoing it restores the water.
"""
from __future__ import annotations

from surface_probe import is_water

from structure_feature import active_structures

REACH = 32  # how far below or above a support's base to look for water or unrecorded blocks
AIR = ('minecraft:air', 'minecraft:cave_air')


class SupportsUnknown(ValueError):
    """A structure stands over the water but its entry does not record its supports."""


def _wet(state: str) -> bool:
    return is_water(state.split('[', 1)[0])


def column_bases(members) -> list:
    """``[[x, z, y, block]]``: the lowest support block of each column, for journal meta.

    @param members: planned members with ``blocks`` rows and ``supports`` positions; a
        support position another block plan no longer holds (deduplicated) is ignored
    """
    low: dict = {}
    for member in members:
        supports = {tuple(p) for p in member.get('supports', ())}
        for x, y, z, block in member['blocks']:
            if (x, y, z) in supports and ((x, z) not in low or y < low[(x, z)][0]):
                low[(x, z)] = (y, block)
    return [[x, z, y, block] for (x, z), (y, block) in sorted(low.items())]


def structure_supports(reg, columns) -> dict:
    """``{(x, z): (base_y, block)}`` for landed structures' recorded supports in ``columns``."""
    out: dict = {}
    for entry in active_structures(reg):
        rows = [r for r in entry.meta.get('supports', ()) if (r[0], r[1]) in columns]
        owned = reg.owned({(x, y, z) for x, z, y, _ in rows})
        for x, z, y, block in rows:
            if owned.get((x, y, z), ('',))[0] == entry.plan and ((x, z) not in out or y < out[(x, z)][0]):
                out[(x, z)] = (y, block)
    return out


def required_structures(reg, cells, supports: dict) -> list:
    """The structures whose support blocks a water plan itself writes.

    The water entry must name them in ``requires_features``: undoing (or re-applying) such a
    structure first would leave the blocks the water wrote standing in the water, so the
    journal refuses it until the water is undone. A support that already reaches the bed
    writes nothing and requires nothing.

    @param cells: the water plan's ``{(x, y, z): state}``
    @param supports: :func:`structure_supports` result
    """
    used = {(x, base, z) for (x, y, z), state in cells.items() if (x, z) in supports
            for base, block in [supports[(x, z)]] if y < base and state.split('[', 1)[0] == block.split('[', 1)[0]}
    return sorted({owner for owner, _ in reg.owned(used).values()})


def check_recorded(reg, columns: dict) -> None:
    """Refuse when a structure without a support record owns solid blocks over the water.

    @param columns: ``{(x, z): range of y}`` the water build writes in
    @raises SupportsUnknown: naming the structures to re-apply
    """
    unknown = {e.plan for e in active_structures(reg) if 'supports' not in e.meta}
    if not unknown:
        return
    owned = reg.owned({(x, y, z) for (x, z), ys in columns.items() for y in ys})
    hit = sorted({owner for owner, state in owned.values()
                  if owner in unknown and state.split('[', 1)[0] not in AIR and not _wet(state)})
    if hit:
        raise SupportsUnknown(f"refusing: {', '.join(hit)} stands over this water and records no supports; "
                              're-apply that structure spec, then run the water build again')


def through_water(reg, name: str, supports: dict) -> tuple:
    """Blocks that carry supports down through water other builds own, and those owners.

    @param name: the structure's plan name; its own earlier writes are looked through
    @param supports: ``{(x, z): (base_y, block)}``
    @returns: ``([(x, y, z, block)], (owner, ...))``
    """
    positions = {(x, y, z) for (x, z), (base, _) in supports.items()
                 for y in range(base - REACH, base + REACH)}
    water = {p: owner for p, (owner, state) in
             reg.owned(positions, exclude=(name,), real_only=True).items() if _wet(state)}
    blocks, owners = [], set()
    for (x, z), (base, block) in sorted(supports.items()):
        ys = [y for y in range(base - REACH, base + REACH) if (x, y, z) in water]
        if not ys:
            continue
        owners.update(water[(x, y, z)] for y in ys)
        below = [y for y in ys if y < base]
        if not below:
            continue
        low = max(below)
        while (x, low - 1, z) in water:
            low -= 1
        blocks += [(x, y, z, block) for y in range(low, base)]
    return blocks, tuple(sorted(owners))

