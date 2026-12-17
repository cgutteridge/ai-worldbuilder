"""Journal-owned built ground for structure and station planners; never reads the game."""
from __future__ import annotations

import cellmath
from block_store import block_id
from cell_journal import AIR_IDS
from structure_plan import Terrain
from surface_probe import PLANTS

# Rails sit above their formation, but cannot support a pier or a stair foot.
_NON_GROUND = AIR_IDS | frozenset('minecraft:' + name for name in (
    'rail', 'powered_rail', 'detector_rail', 'activator_rail', 'water', 'lava', 'light',
    'redstone_wire', 'tripwire', 'tripwire_hook', 'ladder', 'vine', 'fire', 'soul_fire',
    'torch', 'wall_torch', 'redstone_torch', 'redstone_wall_torch', 'soul_torch', 'soul_wall_torch',
))


class BuiltSurface(Terrain):
    """Top currently owned solid per column, then planned levels, then lidar terrain.

    Only landed feature owners supply ground. Journal ownership replay handles later clears,
    superseded positions and undo; protected air is metadata and never contributes a level.
    ``used`` records the built columns actually read, with their owner and top block Y.
    """

    def __init__(self, ground, reg=None, *, box=None, exclude=(), planned=()):
        super().__init__(ground)
        self.planned = {(x, z): y for x, z, y in planned}
        self.columns = {}
        self.used = {}
        self.positions = {}
        if reg is None:
            return
        entries = [e for e in reg.entries() if e.kind == 'build' and e.pass_ == 'feature'
                   and e.status == 'landed' and not e.undone and e.plan not in exclude]
        names = {e.plan for e in entries}
        if box is None:
            cells = {c for e in entries for c in e.cells}
        else:
            size = reg.cell_size if reg.cell_size is not None else cellmath.cell_size()
            cells = {(x, z) for x in range(box[0] // size, box[2] // size + 1)
                     for z in range(box[1] // size, box[3] // size + 1)}
        for (x, y, z), (owner, state) in reg.owners(cells, exclude=exclude, real_only=True).items():
            if owner not in names or (box is not None and not (
                    box[0] <= x <= box[2] and box[1] <= z <= box[3])):
                continue
            self.positions[(x, y, z)] = (owner, state)
            bid = block_id(state)
            if (bid in _NON_GROUND or bid.removeprefix('minecraft:') in PLANTS
                    or bid.endswith(('_sign', '_banner', '_sapling'))):
                continue
            old = self.columns.get((x, z))
            if old is None or y > old[0]:
                self.columns[(x, z)] = (y, owner)

    def __call__(self, x, z):
        """Top built block Y, or the planned/lidar level where no feature owns ground."""
        col = (x, z)
        built = self.columns.get(col)
        if built is not None:
            self.used[col] = built
            return built[0]
        return self.planned[col] if col in self.planned else super().__call__(x, z)

    def for_tunnel(self):
        """Keep the portal floor and classified cover: a landed roof is not a tunnel floor.

        Raising a bore onto a roof would also bypass the feature ownership refusal for a
        passage through that building. Built tops apply to bridge ground and supports.
        """
        return Terrain(self._source)

    def cover_at(self, x, z):
        """Keep lidar roof cover for unbuilt columns while built/planned levels take precedence."""
        if (x, z) in self.columns or (x, z) in self.planned:
            return self(x, z)
        return super().cover_at(x, z)

    def provenance(self):
        """JSON records of queried built ground: column, top block level and feature owner."""
        return [{'at': [x, z], 'level': y, 'feature': owner}
                for (x, z), (y, owner) in sorted(self.used.items())]
