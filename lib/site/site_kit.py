"""Build kit: plan cells offline, preview, back up, batch-fill, read back.

A Plan maps (x, y, z) -> block state string ('minecraft:' optional). Every planned
cell is written, including air (so excavation is explicit). apply():
  1. runs the guards (floating posts, vector-map footprint, door frames, roof jogs, clashes
     with earlier owners in the cell journal, protect),
  2. saves one structure template of the plan's bounding box (+1 margin)
     as <structure_namespace>:before_<name> (the first time; timestamped afterwards),
  3. journals the plan 'begun' in the cell journal (registry/journal.jsonl, ADR 004),
  4. writes merged boxes with block_fill_batch (<= FILL_BATCH entries/call),
     skipping cells the journal begin snapshot already matches, solids first
     and attachable blocks (doors, signs, torches...) after, then sign text
     and entities,
  5. saves the world, reads every planned cell back through the BlockStore and finishes the
     journal entry, then previews pending frontier ghost ground (explicit separate command).
Guard and readback reports land in verification/site/<name>-*.json.
"""
import json, math, re, time
from stage_timing import timed_stage
from player_hop import (bring_player as _bring_player, player_displaced as _player_displaced,
                        forget_loaded_chunks as _forget_loaded_chunks, player_hop_session)
from pathlib import Path

import script_env  # noqa: E402
from block_store import block_id as bid, check_mismatches, same_state, state_props, tolerance_notes
from place_config import clear_place_config, structure_namespace
from deferred_confirmation import confirmation_scope

_CFG = None
REGION = None
STRUCTURE_NS = None
OUT = None
D = 'minecraft:overworld'


def clear_world_config() -> None:
    """Drop cached ``world.json`` fields so the next access reloads."""
    global _CFG, REGION, STRUCTURE_NS, OUT
    _CFG = None
    REGION = None
    STRUCTURE_NS = None
    OUT = None
    clear_place_config()


def reload_world_config() -> None:
    """Load ``REGION`` / ``STRUCTURE_NS`` / ``OUT`` from the active world.

    @raises RuntimeError: when no world is selected
    """
    global _CFG, REGION, STRUCTURE_NS, OUT
    if not script_env.world_bound():
        raise RuntimeError(
            'no world selected; pass --world <name> (a directory under worlds/)'
        )
    root = Path(script_env.ROOT)
    _CFG = json.loads((root / 'config/world.json').read_text())
    import active_world
    save = active_world.resolve_save(_CFG.get('save_path'), False)
    REGION = (save / 'dimensions' / 'minecraft' / 'overworld' / 'region') if save else (root / 'save' / 'region')
    raw_ns = _CFG.get('structure_namespace')
    ns = raw_ns.strip() if isinstance(raw_ns, str) else ''
    STRUCTURE_NS = ns or None
    OUT = root / 'verification/site'


def _ensure_world_config() -> None:
    """Reload world config when it has not been loaded yet."""
    if _CFG is None:
        reload_world_config()


if script_env.world_bound():
    reload_world_config()
ATTACH = ('door', 'sign', 'torch', 'lantern', 'pane', 'bars', 'bed', 'button', 'lever',
          'trapdoor', 'end_rod', 'chain', 'carpet', 'rail', 'ladder', 'vine', 'banner',
          'flower_pot', 'potted', 'candle', 'rod', 'campfire', 'scaffolding', 'sapling')
# Placed after water: each pops off, or cannot be placed, before the water is there.
NEEDS_WATER = frozenset(f'minecraft:{n}' for n in ('lily_pad', 'sugar_cane', 'seagrass', 'kelp', 'frogspawn'))


def full(s):
    return s if ':' in s.split('[')[0] else 'minecraft:' + s



# Wood slab short names → planks (stripping ``_slab`` alone yields invalid ids).
_WOOD_SLAB = frozenset({
    'oak', 'spruce', 'birch', 'jungle', 'acacia', 'dark_oak', 'mangrove',
    'cherry', 'bamboo', 'crimson', 'warped',
})


def is_bottom_half_slab(state: str) -> bool:
    """True for bottom-half slabs (including default states); false for top-half / double.

    ``block_fill_batch`` often leaves bottom-half slab cells unchanged (air stays
    air). Top-half slabs are left alone.

    @param state: block state string
    @returns: whether this is a bottom-half slab
    """
    st = full(state)
    name = bid(st)
    if not name.endswith('_slab'):
        return False
    if 'type=top' in st or 'type=double' in st:
        return False
    return True


def full_block_for_bottom_half_slab(state: str) -> str | None:
    """Full-block twin for a bottom-half slab, or None if not a bottom-half slab.

    @param state: block state string
    @returns: full block id, or None
    """
    if not is_bottom_half_slab(state):
        return None
    name = bid(state)[len('minecraft:'):-len('_slab')]
    if name in _WOOD_SLAB:
        return f'minecraft:{name}_planks'
    if name == 'deepslate_tile':
        return 'minecraft:deepslate_tiles'
    if name == 'brick':
        return 'minecraft:bricks'
    if name.endswith('_brick'):
        return f'minecraft:{name}s'
    return f'minecraft:{name}'


def rewrite_bottom_half_slabs(plan: 'Plan') -> int:
    """Replace bottom-half slabs with full blocks so ``block_fill`` can place them.

    Skipped when ``plan.keep_bottom_half_slabs`` is truthy (rare; ``McpWriter``
    then places each bottom-half slab with ``block_set_state``, slow). Top-half and double slabs are unchanged. Cells in
    ``plan.keep_slab_cells`` (pitched-roof odd-half-height steps, #207) keep their
    bottom-half slab; ``McpWriter`` places those with ``block_set_state`` after the fills.

    @param plan: plan to mutate
    @returns: number of cells rewritten
    """
    if getattr(plan, 'keep_bottom_half_slabs', False):
        return 0
    n = 0
    keep = plan.keep_slab_cells
    for pos, st in list(plan.cells.items()):
        if pos in keep:
            continue
        twin = full_block_for_bottom_half_slab(st)
        if twin is None or twin == st:
            continue
        plan.cells[pos] = twin
        n += 1
    return n


GROUND_SCAN_UP = 20
GROUND_SCAN_DOWN = 30


def ground_scan_range(near):
    """Live Y values to scan for natural ground around a known height, top down.

    @param near: a height the caller already knows (floor, door floor or lidar ground)
    @returns: descending ``range`` of Y values
    """
    return range(near + GROUND_SCAN_UP, near - GROUND_SCAN_DOWN, -1)


def interior_ground_clears(plan, floors):
    """Return floor+1 interior air cells allowed to cancel older real ground.

    @param plan: generated plan, before earlier-owner pruning
    @param floors: mapping of interior (x, z) columns to floor block Y
    @returns: positions to include in the plan's keep set
    """
    from cell_registry import view_registry
    registry = view_registry()
    positions = {(x, y + 1, z) for (x, z), y in floors.items()
                 if plan.cells.get((x, y + 1, z)) == 'minecraft:air'}
    ground = {e.plan for e in registry.entries()
              if e.kind == 'build' and e.pass_ == 'ground'
              and e.status == 'landed' and not e.undone}
    return {q for q, (owner, _) in registry.owned(
        positions, exclude={plan.name}, real_only=True).items() if owner in ground}


class Plan:
    """Blocks, signs and entities for one named apply.

    ``ground_layer`` (#327): True once the plan writes a ground-layer thing (a marking or surface laid
    on the ground: car-park bay lines, kerb or crossing paint). The journal then refuses the apply
    unless every cell it writes into has a landed ground pass. Do not set it by hand: write such blocks
    through :meth:`ground_marking` / :meth:`ground_marking_fill`, which flag the plan themselves, so the
    gate does not depend on the author remembering. :func:`apply` reads the attribute directly; there
    is no fallback, so a rename fails loudly.
    """

    def __init__(self, name, *, input_cells=None):
        """Create an empty plan and stamp the evidence/journal inputs it depends on.

        @param name: plan id written to the journal
        @param input_cells: optional ``(tx, tz)`` cells whose evidence and journal geometry
          this plan depends on (task 232). Prefer naming them when known so unrelated
          neighbouring prepares do not invalidate the stamp; call :meth:`capture_inputs`
          once the final touched set is known.
        """
        from readiness_evidence import planning_inputs
        self.ground_layer = False   # see class docstring: set by ground_marking*, read by apply
        self.parent_feature = None  # explicit built parent for named follow-ups; also list it in modifies
        self.name = name
        self.cells = {}
        self.signs = []      # (pos, [4 lines], colour, glowing)
        self.entities = []   # (entity_type, (x,y,z), snbt or None)
        self.keep_slab_cells = set()  # bottom-half slabs exempt from rewrite_bottom_half_slabs (roof steps)
        self._input_cells = tuple(tuple(c) for c in input_cells) if input_cells is not None else None
        # Evidence errors fail loudly. The only soft path is incomplete unit-test
        # lidar fixtures (no tile_status), which leave no identity rather than a
        # whole-world stamp that can never match scoped apply checks (task 232).
        try:
            self.evidence_revision, self.journal_revision = planning_inputs(self._input_cells)
        except AttributeError:
            self.evidence_revision = self.journal_revision = None

    def capture_inputs(self, cells=None):
        """Re-stamp evidence and journal identity for the cells this plan depends on.

        Call after planning fills ``cells`` (or with an explicit cell list) so the apply
        gate compares against the same scope (task 232). Raises on evidence errors;
        with no selected world, stamps ``(None, None)``. Incomplete unit-test lidar
        fixtures (no ``tile_status``) keep the previous stamp.

        @param cells: optional iterable of ``(tx, tz)``; default is cells touched by
          ``self.cells`` plus any ``input_cells`` from construction
        @returns: ``None``
        """
        from readiness_evidence import planning_inputs
        if cells is None:
            import cellmath
            found = {cellmath.cell_of(x, z) for x, _y, z in self.cells}
            if self._input_cells:
                found.update(self._input_cells)
            cells = found
        self._input_cells = tuple(sorted({tuple(c) for c in cells})) if cells else None
        try:
            self.evidence_revision, self.journal_revision = planning_inputs(self._input_cells)
        except AttributeError:
            return

    # --- primitives -------------------------------------------------------
    def set(self, x, y, z, s):
        """Record one block in the plan.

        @param x: block X
        @param y: block Y
        @param z: block Z
        @param s: block id or short name
        @raises SystemExit: if ``s`` is a sapling (project rule: never build saplings)
        """
        st = full(s)
        if 'sapling' in st and not getattr(self, 'allow_saplings', False):
            raise SystemExit(
                f'{self.name}: sapling blocks are forbidden ({st} at {x},{y},{z}); '
                'they grow on random tick (not idempotent) — use static log+leaves or clear only',
            )
        self.cells[(x, y, z)] = st
        self.keep_slab_cells.discard((x, y, z))  # a later write replaces the kept slab

    def fill(self, a, b, s):
        """Fill an axis-aligned box with one block state.

        @param a: corner [x,y,z]
        @param b: opposite corner
        @param s: block id or short name
        @raises SystemExit: if ``s`` is a sapling
        """
        (x0, x1), (y0, y1), (z0, z1) = (sorted((a[i], b[i])) for i in range(3))
        st = full(s)
        if 'sapling' in st and not getattr(self, 'allow_saplings', False):
            raise SystemExit(f'{self.name}: sapling blocks are forbidden in fill ({st})')
        for x in range(x0, x1 + 1):
            for y in range(y0, y1 + 1):
                for z in range(z0, z1 + 1):
                    self.cells[(x, y, z)] = st
                    self.keep_slab_cells.discard((x, y, z))

    def ground_marking(self, x, y, z, s):
        """Record one ground-layer block (marking or surface) and flag the plan as ground-layer work.

        The journal then refuses the apply on any written cell without a landed ground pass (#327).
        Use this, not :meth:`set`, for bay lines, paint and similar things laid on the ground.

        @param x: block X
        @param y: block Y
        @param z: block Z
        @param s: block id or short name
        """
        self.set(x, y, z, s)
        self.ground_layer = True

    def ground_marking_fill(self, a, b, s):
        """Fill an axis-aligned box of ground-layer blocks and flag the plan (see :meth:`ground_marking`).

        @param a: corner [x,y,z]
        @param b: opposite corner
        @param s: block id or short name
        """
        self.fill(a, b, s)
        self.ground_layer = True

    def get(self, x, y, z):
        return self.cells.get((x, y, z))

    def sign(self, pos, lines, colour='black', glow=False):
        self.signs.append((tuple(pos), (list(lines) + ['', '', '', ''])[:4], colour, glow))

    def entity(self, kind, pos, snbt=None):
        self.entities.append((kind, tuple(pos), snbt))

    def bounds(self):
        xs, ys, zs = zip(*self.cells)
        return (min(xs), min(ys), min(zs)), (max(xs), max(ys), max(zs))

    # --- compression into boxes ------------------------------------------
    def boxes(self, cells=None):
        """Greedy merge of ``cells`` into axis-aligned boxes.

        Runs along x, then z, then y. Air is first, then solids bottom-up, then water
        (so its bed and walls stand before it can flow), then attachables and blocks that
        need water, so a clear is never placed under a block still to be removed.

        @param cells: ``{pos: state}`` to merge; default is every cell in the plan
        @returns: ``[(lo, hi, state)]``
        """
        src = self.cells if cells is None else cells
        rows = {}
        for (x, y, z), s in src.items():
            rows.setdefault((y, z), []).append((x, s))
        runs = []
        for (y, z), xs in rows.items():
            xs.sort()
            start, prev, cur = xs[0][0], xs[0][0], xs[0][1]
            for x, s in xs[1:]:
                if x == prev + 1 and s == cur:
                    prev = x
                    continue
                runs.append((start, prev, y, z, cur))
                start, prev, cur = x, x, s
            runs.append((start, prev, y, z, cur))
        # merge along z
        byk = {}
        for x0, x1, y, z, s in runs:
            byk.setdefault((x0, x1, y, s), []).append(z)
        slabs = []
        for (x0, x1, y, s), zs in byk.items():
            zs.sort()
            a = p = zs[0]
            for z in zs[1:]:
                if z == p + 1:
                    p = z
                    continue
                slabs.append((x0, x1, a, p, y, s)); a = p = z
            slabs.append((x0, x1, a, p, y, s))
        # merge along y
        byk = {}
        for x0, x1, z0, z1, y, s in slabs:
            byk.setdefault((x0, x1, z0, z1, s), []).append(y)
        out = []
        for (x0, x1, z0, z1, s), ys in byk.items():
            ys.sort()
            a = p = ys[0]
            for y in ys[1:]:
                if y == p + 1:
                    p = y
                    continue
                out.append(((x0, a, z0), (x1, p, z1), s)); a = p = y
            out.append(((x0, a, z0), (x1, p, z1), s))
        attach = lambda s: any(k in bid(s) for k in ATTACH) or bid(s) in NEEDS_WATER
        # clear (air) first, then solids bottom-up, then attachables: surfaces such as
        # dirt_path or crops are never placed under terrain that is still to be cleared
        out.sort(key=lambda b: (attach(b[2]), bid(b[2]) != 'minecraft:air', bid(b[2]) == 'minecraft:water',
                                b[0][1], b[0][0], b[0][2]))
        return out

    def summary(self):
        from collections import Counter
        c = Counter(bid(s) for s in self.cells.values())
        lo, hi = self.bounds()
        return {'name': self.name, 'cells': len(self.cells), 'boxes': len(self.boxes()),
                'bounds': [lo, hi], 'materials': dict(c.most_common()),
                'signs': len(self.signs), 'entities': len(self.entities)}


# --- offline preview ------------------------------------------------------
# Named colours for top-down preview and for roof-colour suggestions (#126).
PREVIEW_COLOURS: list[tuple[str, tuple[int, int, int]]] = [
    ('black_concrete', (25, 25, 30)), ('gray_concrete', (60, 64, 68)),
    ('light_gray_concrete', (125, 125, 115)), ('white_concrete', (210, 214, 215)),
    ('deepslate', (70, 70, 75)), ('blackstone', (45, 40, 48)), ('tinted', (45, 35, 55)),
    ('magenta', (200, 60, 190)), ('pink', (235, 140, 170)), ('cyan', (30, 150, 160)),
    ('light_blue', (90, 170, 220)), ('lime', (120, 200, 30)), ('purple', (120, 40, 170)),
    ('yellow', (240, 200, 40)), ('orange', (230, 110, 20)), ('red', (160, 40, 35)),
    ('sea_lantern', (200, 230, 225)), ('froglight', (240, 220, 200)), ('glowstone', (250, 210, 120)),
    ('iron_chain', (60, 60, 70)), ('end_rod', (240, 240, 240)), ('iron', (200, 200, 200)),
    ('copper', (90, 160, 140)), ('stone_brick', (120, 120, 120)), ('glass', (170, 200, 210)),
    ('andesite', (135, 135, 135)), ('smooth_stone', (160, 160, 160)), ('stone', (125, 125, 125)),
    ('spruce', (100, 75, 45)), ('oak', (160, 130, 80)), ('dark_oak', (65, 45, 25)),
    ('bed', (180, 40, 40)), ('barrel', (120, 90, 50)), ('lantern', (250, 200, 100)),
]


def colour(s):
    b = bid(s)[10:]
    if b in (*AIR_IDS[:2], *_LIGHT_EXTRAS, *AIR_IDS[2:]):
        return None
    for k, c in PREVIEW_COLOURS:
        if k in b:
            return c
    return (150, 120, 150)


def preview(plan, path, scale=4):
    """Top view plus the four elevations, written as one PNG (needs matplotlib)."""
    import numpy as np
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    (x0, y0, z0), (x1, y1, z1) = plan.bounds()
    W, H, L = x1 - x0 + 1, y1 - y0 + 1, z1 - z0 + 1
    vox = {}
    for (x, y, z), s in plan.cells.items():
        c = colour(s)
        if c:
            vox[(x - x0, y - y0, z - z0)] = c

    def project(axes, depth_axis, rev, shape):
        img = np.ones(shape + (3,)) * 0.08
        dep = np.full(shape, -1e9)
        for p, c in vox.items():
            u, v = p[axes[0]], p[axes[1]]
            d = p[depth_axis] * (-1 if rev else 1)
            if d > dep[v, u]:
                dep[v, u] = d
                img[v, u] = np.array(c) / 255
        return img

    views = {
        'top (north up)': project((0, 2), 1, False, (L, W)),
        'east face (looking west)': project((2, 1), 0, False, (H, L))[::-1, ::-1],
        'south face (looking north)': project((0, 1), 2, False, (H, W))[::-1],
        'west face (looking east)': project((2, 1), 0, True, (H, L))[::-1],
        'north face (looking south)': project((0, 1), 2, True, (H, W))[::-1, ::-1],
    }
    fig, axs = plt.subplots(1, 5, figsize=(5 * 4, 6), dpi=110)
    for ax, (t, im) in zip(axs, views.items()):
        ax.imshow(im, interpolation='nearest')
        ax.set_title(t, fontsize=9)
        ax.set_xticks([]); ax.set_yticks([])
    fig.suptitle(f'{plan.name}: X{x0}..{x1} Y{y0}..{y1} Z{z0}..{z1}')
    plt.tight_layout()
    plt.savefig(path)
    plt.close(fig)


# --- region-file readback --------------------------------------------------
_LIGHT_EXTRAS = ('light',)  # full cubes with no support or attachment surface
AIR_IDS = ('air', 'cave_air', 'void_air')      # matched exactly: a substring test also hit *_stairs (Q-181)


class PlannedWorld:
    """Read a stable plan snapshot over a saved world, optionally clearing undone positions.

    Explicit planned air wins over saved blocks. Snapshotting keeps callers' subsequent
    edits from changing the geometry they are still reading.
    """
    def __init__(self, plan, world, ignore=()):
        self.cells = dict(plan.cells)
        self.world = world
        self.ignore = frozenset(ignore)

    def block(self, x, y, z):
        pos = (x, y, z)
        if pos in self.cells:
            return self.cells[pos]
        return 'minecraft:air' if pos in self.ignore else self.world.block(x, y, z)

    def prefetch(self, positions) -> None:
        """Warm the underlying world for positions not served from the plan overlay.

        Positions in ``self.cells`` (or ``ignore``) are answered locally and must not
        trigger live MCP scans.

        @param positions: iterable of ``(x, y, z)``
        """
        warm = getattr(self.world, 'prefetch', None)
        if warm is None:
            return
        warm(p for p in positions if p not in self.cells and p not in self.ignore)


def resolve_region(region=None) -> Path:
    """Region folder for World readback: explicit arg, else active world config.

    The save always comes from the active world's ``config/world.json``
    (selected via ``--world``). Pass ``region`` only for tests or
    one-off probes against another folder.

    @param region: optional region directory (wins over config)
    @returns: absolute path to the ``…/overworld/region`` folder
    """
    if region is not None:
        return Path(region)
    _ensure_world_config()
    return Path(REGION)


def gameworld_id_from_region(region: Path) -> str:
    """Save-folder identity for a region path (``…/saves/<id>/dimensions/…/region``).

    @param region: overworld region directory
    @returns: save folder name (e.g. ``bakeoff``, ``my-world``)
    @raises ValueError: when the path does not contain a ``saves/<id>/`` segment
    """
    parts = Path(region).resolve().parts
    for i, part in enumerate(parts):
        if part == 'saves' and i + 1 < len(parts):
            return parts[i + 1]
    raise ValueError(f'cannot derive gameworld id from region path: {region}')


def mcp_reported_gameworld(*, region: Path | None = None) -> str | None:
    """Identity of the Minecraft save the MCP bridge is currently serving.

    MCP runs inside the open client world. That save holds ``session.lock`` under
    the same ``instance/saves/`` tree as ``region``. Returns None when MCP is
    down or no lock is found.

    @param region: region used to locate the instance ``saves/`` parent
    @returns: save folder name, or None when unknown
    """
    import mcp_probe

    if not mcp_probe.mcp_world_reachable():
        return None
    try:
        region_path = resolve_region(region).resolve()
    except OSError:
        return None
    saves_root = region_path
    while saves_root.name != 'saves' and saves_root != saves_root.parent:
        saves_root = saves_root.parent
    if saves_root.name != 'saves' or not saves_root.is_dir():
        return None
    open_names = [
        child.name
        for child in saves_root.iterdir()
        if child.is_dir() and (child / 'session.lock').is_file()
    ]
    if len(open_names) == 1:
        return open_names[0]
    return None


def ensure_region_matches_open_world(region=None) -> None:
    """Refuse when World region identity differs from the MCP-open save.

    @param region: optional region directory (same rules as :func:`resolve_region`)
    @raises SystemExit: when the open world and region target disagree
    """
    target = resolve_region(region)
    try:
        expected = gameworld_id_from_region(target)
    except ValueError:
        return
    reported = mcp_reported_gameworld(region=target)
    if reported is None:
        return
    if reported.casefold() == expected.casefold():
        return
    raise SystemExit(
        f'refuse apply: World region targets {expected!r} but MCP is serving '
        f'{reported!r}. Pass --world for the world whose config/world.json '
        f'matches the open save (or open the matching world).'
    )


def warm_reads(world, positions) -> None:
    """Prefetch ``positions`` when ``world`` supports it; no-op for stubs.

    Call before a loop of ``block(x, y, z)`` over a known set so LiveBlocks can batch
    MCP ``block_scan_region`` calls (one scan per tile, not one per block).

    @param world: :class:`World`, :class:`PlannedWorld`, or any duck with optional ``prefetch``
    @param positions: iterable of ``(x, y, z)``
    """
    warm = getattr(world, 'prefetch', None)
    if warm is not None:
        warm(positions)


def forget_reads(world, positions) -> None:
    """Drop ``positions`` from a live scan cache when ``world`` supports it; no-op for stubs.

    Pair with :func:`warm_reads` for strip-bounded probes so retained cache does not
    grow to the full bbox.

    @param world: :class:`World` or any duck with optional ``forget``
    @param positions: iterable of ``(x, y, z)``
    """
    cool = getattr(world, 'forget', None)
    if cool is not None:
        cool(positions)


def planning_world(region=None) -> 'World':
    """``World`` over :class:`region_blocks.RegionBlocks` for dry-run / planner reads.

    Prefer :func:`fresh_planning_world` so a server save runs first. Live applies keep
    :func:`World` / :class:`~block_store.LiveBlocks` (#111). Missing chunks return ``None``
    (unlike live MCP, which lists air).

    @param region: optional region directory (default: active world)
    @returns: World facade over a read-only region-file store
    """
    from region_blocks import RegionBlocks
    store = RegionBlocks(resolve_region(region)) if region is not None else RegionBlocks.from_world_config()
    return World(region=store.region, store=store)


def fresh_planning_world(region=None, *, strict: bool = False) -> 'World':
    """``server_save_all_worlds`` then :func:`planning_world` so disk matches the open world.

    @param region: optional region directory (default: active world)
    @param strict: when True, a failed save raises ``SystemExit``; otherwise print and continue
    @returns: World over on-disk region files
    """
    try:
        from mc_paced import Paced
        Paced().call('server_save_all_worlds', {})
    except Exception as exc:  # noqa: BLE001 — MCP may be down during offline dry runs
        if strict:
            raise SystemExit(f'could not flush the world before reading it: {exc}') from exc
        print(f'  (could not flush the world before reading: {exc})')
    return planning_world(region)


class World:
    """Duck-typed block access over a :class:`block_store.BlockStore`.

    Default store is :class:`block_store.LiveBlocks` (MCP ``block_scan_region``) for the
    active world (live apply / readback). Inject ``store=`` in tests, or use
    :func:`planning_world` for dry-run / planner reads over on-disk ``.mca`` after a save
    (#111). Unloaded / omitted chunks follow the BlockStore contract (``None`` under
    FakeScanMcp with ``loaded_chunks`` or a missing region chunk; live MCP lists
    ``minecraft:air`` — see ``docs/archive/region-block-reads.md`` §7).
    """

    def __init__(self, region=None, *, store=None):
        """
        @param region: region directory for identity / ``self.region`` (ignored when ``store``
            already carries a ``region``)
        @param store: BlockStore to read; default is lazy LiveBlocks for the active world
        """
        self._store = store
        self._region_arg = region
        if store is not None and getattr(store, 'region', None) is not None:
            self.region = Path(store.region)
        else:
            self.region = resolve_region(region)

    def _blocks(self):
        """Lazy LiveBlocks so ``World().region`` works in unit tests without MCP."""
        if self._store is None:
            from block_store import LiveBlocks
            if self._region_arg is not None:
                self._store = LiveBlocks(self.region)
            else:
                self._store = LiveBlocks.from_world_config()
        return self._store

    def prefetch(self, positions) -> None:
        """Warm the store cache for many positions in as few MCP scans as possible.

        Call this before a loop of :meth:`block` over a known set (plan cells, a column, …).

        @param positions: iterable of ``(x, y, z)``
        """
        self._blocks().read_many(positions)

    def forget(self, positions) -> None:
        """Drop ``positions`` from the store scan cache when the store supports it.

        No-op for :class:`~block_store.MemoryBlocks`. Used with strip-warm probes so
        retained LiveBlocks memory stays bounded.

        @param positions: iterable of ``(x, y, z)``
        """
        cool = getattr(self._blocks(), 'forget', None)
        if cool is not None:
            cool(positions)

    def block(self, x, y, z):
        """Block state at ``(x, y, z)``, or None when the store reports unloaded/unknown.

        Prefer :meth:`prefetch` or :meth:`ground` for columns / plan volumes so MCP is batched.

        @param x: block X
        @param y: block Y
        @param z: block Z
        @returns: canonical state string, or None
        """
        return self._blocks().read((x, y, z))

    def uniform_air(self, x, y, z, airs) -> bool:
        """True when every block in the 16-high section is unloaded or its id is in ``airs``.

        Replaces the old section-palette shortcut: samples the column via ``read_many``.

        @param x: block X
        @param y: any Y in the section
        @param z: block Z
        @param airs: set/tuple of namespaced air ids (e.g. ``minecraft:air``)
        @returns: True when the section may be skipped in a top-down scan
        """
        y0 = (y >> 4) << 4
        positions = [(x, yy, z) for yy in range(y0, y0 + 16)]
        for st in self._blocks().read_many(positions).values():
            if st is None:
                continue
            if st.split('[')[0] not in airs:
                return False
        return True

    def light(self, x, y, z, kind='BlockLight'):
        """Light level via the store when supported (LiveBlocks: MCP ``block_get_state``).

        SkyLight and BlockLight are not distinguished on the MCP tool (one ``lightLevel``).
        Stores without light support return None.

        @param x: block X
        @param y: block Y
        @param z: block Z
        @param kind: ignored (kept for call-site compatibility)
        @returns: 0–15, or None when unavailable
        """
        del kind  # MCP exposes a single lightLevel
        store = self._blocks()
        fn = getattr(store, 'light', None)
        if fn is None:
            return None
        return fn((x, y, z))

    def ground(self, x, z, top=140, bottom=40):
        """Highest non-air, non-plant Y in the column (same skip list as before).

        Batches the column with ``read_many`` (one MCP tile set, not one scan per Y).

        @param x: block X
        @param z: block Z
        @param top: scan start Y
        @param bottom: scan floor Y
        @returns: ground Y, or ``bottom`` when none found
        """
        from surface_probe import PLANTS, short_id
        skip = ('water', 'leaves', '_log', 'short_grass', 'tall_grass', 'fern', 'flower', 'tulip', 'poppy',
                'dandelion', 'kelp', 'seagrass', 'bush', 'litter', 'vine', 'daisy', 'bluet', 'orchid',
                'allium', 'cornflower', 'lily', 'sugar_cane', 'mushroom')
        column = [(x, y, z) for y in range(top, bottom - 1, -1)]
        # Batch via BlockStore when this is a real World (has ``_store`` from __init__).
        # Test fakes that only override ``block`` and skip __init__ stay on the per-Y path.
        if hasattr(self, '_store'):
            states = self._blocks().read_many(column)
            def at(yy):
                return states.get((x, yy, z))
        else:
            def at(yy):
                return self.block(x, yy, z)
        for y in range(top, bottom, -1):
            b = at(y)
            if b and short_id(b) not in AIR_IDS and short_id(b) not in PLANTS and not any(k in b for k in skip):
                return y
        return bottom


def same(planned, actual):
    """Whether the block matches the plan, ignoring properties derived by the game."""
    return same_state(planned, actual)


# --- the cell journal (ADR 004) ----------------------------------------------
# Plan -> Build: Build(plan.name, pass, plan.cells, modifies, strict, mask summary, cell,
# payload=plan, meta={structure, pending_mask, caller meta}). Signs and entities on the Plan are
# journalled on the begin line (and on Writes) so reconcile/recover can rewrite them; block cells
# stay in the plan blob.
STAGE_PASS = {
    'ground-layer': 'ground', 'ground': 'ground', 'trees': 'trees', 'decor': 'decor', 'other': 'other',
}


def stage_pass(stage: str | None) -> str:
    """Journal pass for an ``apply(stage=...)`` key.

    @param stage: None / ``feature-<name>`` (feature), ``ground-layer`` / ``ground``, ``trees``,
        ``decor``, ``other`` (blocks with no progress meaning: markers, clean-ups)
    @returns: cell_journal pass name
    @raises ValueError: unknown stage (undo goes through :func:`undo`, ghosts through lidar_ghost)
    """
    if stage is None or stage.startswith('feature-'):
        return 'feature'
    if stage in STAGE_PASS:
        return STAGE_PASS[stage]
    raise ValueError(f'unknown apply stage {stage!r}; want feature-<name>, '
                     f'{", ".join(sorted(STAGE_PASS))} (undo: site_kit.undo)')


def primary_cell(positions) -> tuple[int, int]:
    """The cell that owns a build: most distinct columns, ties lowest ``(tx, tz)``.

    Each ``(x, z)`` counts once, whatever its Y stack. Same rule as
    ``cell_features.home_cell`` (task 288).

    @param positions: iterable of (x, y, z)
    @returns: (tx, tz)
    @raises ValueError: when ``positions`` is empty
    """
    import cellmath
    cell = cellmath.majority_cell(positions)
    if cell is None:
        raise ValueError('primary cell needs at least one column')
    return cell


def live_blocks():
    """BlockStore over the active world via MCP ``block_scan_region`` (tests patch this).

    @returns: ``block_store.LiveBlocks``
    """
    from block_store import LiveBlocks
    return LiveBlocks.from_world_config()


def disk_blocks():
    """Save and settle the active world, then return its read-only region store.

    Uses the live identity gate and flusher; save failures abort the dry run.

    @returns: ``region_blocks.RegionBlocks``
    """
    from region_blocks import RegionBlocks
    live = live_blocks()
    live.flush()
    return RegionBlocks(live.region)


def _block_arg(state: str) -> dict:
    """``block_set_state`` ``block`` argument from a block state string.

    @param state: e.g. ``minecraft:brick_slab[type=bottom,waterlogged=false]``
    @returns: ``{'id': ..., 'properties': {...}}``
    """
    st = full(state)
    props = state_props(st, syntax='argument')
    return {'id': bid(st), 'properties': props}


# Minecraft's block_fill_batch accepts at most this many box fills per call.
FILL_BATCH = 8000

# Seconds between the one-by-one bottom-half slab calls. The server allows each IP 600 calls a
# minute with a 600-call burst (docs/archive/389-minecraft-rate-limit-waits.md); 0.2 s is half
# that rate, leaving the rest for other clients. At the default 1.1 s a pitched-roof row of
# 965 slabs took 18 of the 23 minutes its apply held the site lock (#693).
SLAB_INTERVAL = 0.2
SLAB_PROGRESS_EVERY = 100
# Slabs between checks that the player is still over the build (about 5 s at SLAB_INTERVAL).
SLAB_CHECK_EVERY = 25
# Attempts at one write when the player keeps being moved away from the build.
WRITE_ATTEMPTS = 4
# Times one journal entry's writes, all steps and readback retries together, pull the player back.
PULL_BACKS_PER_APPLY = 6


def _place_slabs(m, cells, slabs, in_place) -> None:
    """Set each bottom-half slab with ``block_set_state``, paced at :data:`SLAB_INTERVAL`.

    The client's own interval is restored afterwards, and progress is printed every
    :data:`SLAB_PROGRESS_EVERY` slabs so a long run is not silent.

    @param m: MCP client; an ``interval`` attribute, when present, is lowered for this loop
    @param cells: planned ``{pos: state}``
    @param slabs: positions to place, in order
    @param in_place: runs a repeatable write, again if the player was moved away during it
    @raises RuntimeError: a slab placement reports failure
    """
    if not slabs:
        return
    from mc_paced import xyz
    total = len(slabs)
    print(f'slabs: {total} to place one by one, about {total * SLAB_INTERVAL:.0f} s', flush=True)
    normal = getattr(m, 'interval', None)
    if isinstance(normal, (int, float)):
        m.interval = min(normal, SLAB_INTERVAL)
    start = time.monotonic()
    try:
        for done in range(0, total, SLAB_CHECK_EVERY):
            group = slabs[done:done + SLAB_CHECK_EVERY]

            def place():
                for pos in group:
                    res = m.call('block_set_state', {'dimension': D, 'position': xyz(pos),
                                                     'block': _block_arg(cells[pos])})
                    McpWriter._check_slab(pos, res)

            in_place(place)
            n = done + len(group)
            if n % SLAB_PROGRESS_EVERY == 0 or n == total:
                print(f'slabs: {n}/{total} placed in {time.monotonic() - start:.0f} s', flush=True)
    finally:
        if isinstance(normal, (int, float)):
            m.interval = normal


def cells_to_fill(cells, observed):
    """Positions the begin snapshot does not already accept as the plan.

    ``observed is None`` (undo, recovery, or a writer with no snapshot) sends
    every position. A known state that :func:`same` accepts is left out — the
    comparison ignores properties such as open doors and game-derived stair
    shapes while preserving the planned block type. Unknown (``None``) and positions missing
    from the snapshot are sent. Callers merge the subset with :meth:`Plan.boxes`,
    so a box goes out only when it still contains a cell that must change.

    @param cells: planned ``{pos: state}``
    @param observed: begin snapshot ``{pos: state | None}``, or None
    @returns: the subset to merge into fill boxes
    """
    if observed is None:
        return cells
    return {
        p: s for p, s in cells.items()
        if p not in observed or observed[p] is None or not same(s, observed[p])
    }


# The server's largest listing. A full one cannot be told from a truncated one (the header
# counts the rows returned), so it always counts as cut off.
_ENTITY_QUERY_LIMIT = 1024
# The game moves these to a point inside their block, whatever position was asked for.
_SNAPPED_IN_BLOCK = ('minecraft:item_frame', 'minecraft:glow_item_frame', 'minecraft:leash_knot')


def _same_place(kind, live, pos) -> bool:
    """Whether a live entity at ``live`` can be the one journalled at ``pos``.

    Snapped types must be in the same block. A painting's centre is measured from its block
    corner and reaches the far edge for an even width or height. Others must be less than
    one block away on every axis.

    @param kind: namespaced entity type
    @param live: ``(x, y, z)`` of the entity in the world
    @param pos: journalled ``(x, y, z)``
    """
    if kind in _SNAPPED_IN_BLOCK:
        return all(math.floor(a) == math.floor(b) for a, b in zip(live, pos))
    if kind == 'minecraft:painting':
        x, y, z = (a - math.floor(b) for a, b in zip(live, pos))
        return 0 <= x <= 1 and 0 < y <= 1 and 0 <= z <= 1
    return all(abs(a - b) < 1 for a, b in zip(live, pos))


def _entities_missing(m, entities):
    """The journalled entities that are not in the world yet (recovery of an interrupted apply).

    Present means a loaded entity of the same type in the same place (:func:`_same_place`).
    Each live entity accounts for one journalled entity, closest pairs first.

    @param m: paced MCP client
    @param entities: ``(entity_type, (x, y, z), snbt or None)`` items; their chunks must be loaded
    @returns: the items still to summon
    @raises RuntimeError: a listing that cannot be read, or one cut off while entities are unmatched
    """
    full_type = [kind if ':' in kind else f'minecraft:{kind}' for kind, _pos, _snbt in entities]
    pairs, cut = [], set()
    for kind in sorted(set(full_type)):
        listing = m.text('entity_query', {
            'dimension': D, 'selector': f'@e[type={kind}]', 'limit': _ENTITY_QUERY_LIMIT}).strip()
        if listing == '[]':
            continue
        head = re.match(r'\[(\d+)\]', listing)
        rows = listing.split('- uuid:')[1:]
        if head is None or len(rows) != int(head.group(1)):
            raise RuntimeError(f'entity_query listing for {kind} cannot be read; no entity summoned')
        if len(rows) >= _ENTITY_QUERY_LIMIT:
            cut.add(kind)
        for n, row in enumerate(rows):
            found = re.search(r'type:\s*"?([\w:./-]+)', row)
            at = re.search(r'position:\s*x:\s*(\S+)\s*y:\s*(\S+)\s*z:\s*(\S+)', row)
            if not found or not at:
                raise RuntimeError(f'entity_query entry for {kind} has no type or position; no entity summoned')
            if found.group(1) != kind:
                continue
            live = [float(v) for v in at.groups()]
            for i, (_kind, pos, _snbt) in enumerate(entities):
                if full_type[i] == kind and _same_place(kind, live, pos):
                    pairs.append((math.dist(live, pos), i, (kind, n)))
    have, used = set(), set()
    for _distance, i, live in sorted(pairs):
        if i not in have and live not in used:
            have.add(i)
            used.add(live)
    missing = [i for i in range(len(entities)) if i not in have]
    unsure = sorted(cut & {full_type[i] for i in missing})
    if unsure:
        raise RuntimeError(f'entity_query hit its {_ENTITY_QUERY_LIMIT} entity cap for {", ".join(unsure)}; '
                           'present entities cannot be told apart from missing ones; no entity summoned')
    return [entities[i] for i in missing]


class McpWriter:
    """``apply`` callable for :class:`cell_journal.CellRegistry`: writes ``Writes.cells`` over MCP.

    Boxes are merged with :meth:`Plan.boxes` (air first, attachables last) and sent with
    ``block_fill_batch`` (<= :data:`FILL_BATCH` per call). When ``observed`` is set from
    the journal begin snapshot, cells that snapshot already accepts are left out and
    the rest are merged again. Signs and entities come from ``Writes`` (journalled
    on begin) or, for a live apply, from a :class:`Plan` payload. The player is hopped
    over far builds so their chunks load (:func:`_bring_player`). If anything moves them
    away during a write, they are brought back and that write is sent again, at most
    :data:`PULL_BACKS_PER_APPLY` times for one journal entry. Entity summons are not
    repeatable: a move during them is reported in ``warnings``.

    @param m: MCP client (default: a new ``mc_paced.Paced``)
    @param skip_present: summon only entities not already in the world (recovery re-runs a
        journalled apply that may have summoned some of them)
    """

    def __init__(self, m=None, *, skip_present=False):
        self.m = m
        self.skip_present = skip_present
        self.fill_results: list = []
        self.entities: list = []
        self.warnings: list = []
        self._pull_backs = 0
        self._pull_back_seq = None
        # One-shot begin snapshot. apply() sets this from ticket.prewrite()
        # immediately before the call; __call__ clears it so a later ensure()
        # does not skip against a stale map.
        self.observed = None

    @staticmethod
    def _check_slab(pos, res) -> None:
        """Fail loudly when a ``block_set_state`` slab placement reports failure.

        ``Client.call`` already raises on ``isError``; this catches a success-shaped
        result whose text starts with ``error`` / ``failed``.

        @param pos: slab cell
        @param res: raw MCP tool result
        @raises RuntimeError: with the slab position when the text reports failure
        """
        text = '\n'.join(x.get('text', '') for x in (res or {}).get('content', []))
        if text.lstrip().lower().startswith(('error', 'failed')):
            raise RuntimeError(f'bottom-half slab at {pos} not placed: {text[:200]}')

    def __call__(self, writes) -> None:
        from mc_paced import Paced, xyz
        observed = self.observed
        self.observed = None
        # A readback retry reuses the entry's seq and so its pull-back count.
        seq = getattr(writes, 'seq', None)
        if seq is None or seq != self._pull_back_seq:
            self._pull_backs, self._pull_back_seq = 0, seq
        m = self.m = self.m or Paced()
        payload = getattr(writes.intent, 'payload', None)
        plan = payload if isinstance(payload, Plan) and writes.kind == 'build' else None
        if plan is None:
            plan = Plan(writes.plan)
            plan.cells = {tuple(p): full(s) for p, s in writes.cells.items()}
        if not plan.cells:
            return
        pending = cells_to_fill(plan.cells, observed)
        boxes = plan.boxes(pending)
        # block_fill leaves bottom-half slab cells as air: any bottom-half slab that survived the
        # apply rewrite (pitched-roof steps, #207) is placed one by one, unless the snapshot
        # already accepts it.
        slabs = [pos for pos, st in sorted(plan.cells.items())
                 if is_bottom_half_slab(st) and pos in pending]
        signs = writes.signs or (plan.signs if plan is payload else ())
        entities = writes.entities or (plan.entities if plan is payload else ())
        block_nbt = getattr(writes, 'block_nbt', ())
        if observed is not None and len(pending) != len(plan.cells):
            print(
                f'fill: left {len(plan.cells) - len(pending)} already-correct '
                f'cells unsent ({len(boxes)} boxes)'
            )
        if not boxes and not slabs and not signs and not entities and not block_nbt:
            return
        lo, hi = plan.bounds()
        label = getattr(plan, 'name', None) or writes.plan
        pass_ = getattr(writes, 'pass_', None) or 'build'
        why = f'Applying {label} ({pass_})'
        # fills into unloaded chunks silently do nothing: if the player is far from the build,
        # hop them (spectator) over it while filling, then put them back exactly
        from itertools import chain
        positions = list(chain(pending, (sign[0] for sign in signs), (item[0] for item in block_nbt),
                               (entity[1] for entity in entities)))
        restore = _bring_player(
            m, lo, hi,
            why=f'{why}: moving you over the build so chunks load; I will put you back.',
            positions=positions,
        )

        def in_place(send):
            """Run a repeatable write until the player is still over the build after it.

            A write that fails because the player left (unloaded chunks) is repeated too.
            """
            nonlocal restore
            for attempt in range(1, WRITE_ATTEMPTS + 1):
                error = None
                try:
                    send()
                except RuntimeError as exc:
                    error = exc
                if not _player_displaced(m, lo, hi):
                    if error is not None:
                        raise error
                    return
                if attempt == WRITE_ATTEMPTS:
                    stopped = f'during {WRITE_ATTEMPTS} attempts at one write'
                    break
                if self._pull_backs >= PULL_BACKS_PER_APPLY:
                    stopped = f'again after {PULL_BACKS_PER_APPLY} pull-backs in this apply'
                    break
                self._pull_backs += 1
                print('player was moved away during the write; bringing them back and '
                      'sending it again', flush=True)
                _forget_loaded_chunks()
                again = _bring_player(
                    m, lo, hi, positions=positions,
                    why=f'{why}: you were moved away before it finished, so moving you back over '
                        'the build; I will put you back.')
                restore = restore or again
            raise RuntimeError(
                f'{label}: the player was moved away from the build {stopped}, so blocks may be '
                'missing. Stop other sessions moving the player, then recover this entry'
                + (f' (last error: {str(error)[:200]})' if error else '')) from error

        def summon():
            """Summon each entity once; report a move that may have lost some of them."""
            sent, todo = 0, entities
            try:
                if self.skip_present:
                    todo = _entities_missing(m, entities)
                    if _player_displaced(m, lo, hi):     # unloaded entities read as missing
                        raise RuntimeError('entity presence check is unreliable; no entity summoned')
                    print(f'entities: {len(entities) - len(todo)} of {len(entities)} already present, '
                          'not summoned again', flush=True)
                for kind, pos, snbt in todo:
                    args = {'dimension': D, 'entity_type': kind, 'position': xyz(pos)}
                    if snbt:
                        args['nbt'] = snbt
                    self.entities.append(m.text('entity_summon', args))
                    sent += 1
            except RuntimeError as exc:
                if not _player_displaced(m, lo, hi):
                    raise
                raise RuntimeError(
                    f'{label}: the player was moved away from the build during entity summons '
                    f'({sent} of {len(todo)} sent): {str(exc)[:200]}') from exc
            if todo and _player_displaced(m, lo, hi):
                warning = (f'{label}: the player was moved away during {len(todo)} entity '
                           'summons, so some entities may be missing; they are not sent again. '
                           'Check them in the world.')
                self.warnings.append(warning)
                print(f'WARNING: {warning}', flush=True)

        if restore is None:
            from mc_player import tell_player
            tell_player(why, m=m)
        try:
            with timed_stage('fills, slabs, signs and entities'):
                for i in range(0, len(boxes), FILL_BATCH):
                    chunk = boxes[i:i + FILL_BATCH]

                    def fill():
                        res = m.text('block_fill_batch', {'dimension': D, 'fills': [
                            {'from': list(a), 'to': list(b), 'block': s} for a, b, s in chunk]})
                        self.fill_results.append(res)
                        print(f'fill: {i + len(chunk)}/{len(boxes)} boxes;', res.replace('\n', '; ')[:300],
                              flush=True)

                    in_place(fill)
                _place_slabs(m, plan.cells, slabs, in_place)

                def block_data():
                    for pos, lines, col, glow in signs:
                        nbt = ('{is_waxed:1b,front_text:{messages:[' + ','.join(json.dumps(t) for t in lines) +
                               f'],color:"{col}",has_glowing_text:{1 if glow else 0}b}},back_text:{{messages:[' +
                               ','.join(json.dumps(t) for t in lines) + f'],color:"{col}",has_glowing_text:{1 if glow else 0}b}}}}')
                        m.call('block_entity_set_nbt', {'dimension': D, 'position': xyz(pos), 'nbt': nbt})
                    for pos, nbt in block_nbt:
                        m.call('block_entity_set_nbt', {'dimension': D, 'position': xyz(pos), 'nbt': nbt})

                if signs or block_nbt:
                    in_place(block_data)
                # Summoning is not repeatable, so make sure of the player first.
                if entities:
                    in_place(lambda: None)
                    summon()
        finally:
            if restore:
                restore()


def live_session(*, ghosts='default', ring=None, root=None):
    """Registry over the live world plus an MCP writer, after the apply gates (region, lock).

    For journal changes outside :func:`apply` (ghost Builds, follow-ups).

    @param ghosts: ghost planner (``'default'``: lidar)
    @param ring: frontier depth override
    @param root: world root of the registry (default: the active world)
    @returns: (CellRegistry, McpWriter)
    @raises SystemExit: region / lock gate refused
    """
    import cell_registry
    import site_lock
    ensure_region_matches_open_world()
    site_lock.check()
    return cell_registry.open_registry(root, blocks=live_blocks(), ghosts=ghosts, ring=ring), McpWriter()


def _structure_backup(m, name, lo, hi, positions=None, *, tiled=False):
    """Save the affected volume before writes, tiling wide/long features sparsely.

    Small legacy backups retain their wire shape. A tiled logical backup stores
    ``tiles`` with the same individual name/from/to shape, consumed by recovery
    and exact undo verification. Each tile has at most 128 blocks per dimension.
    """
    from mc_paced import box
    a = [lo[0] - 1, lo[1], lo[2] - 1]
    b = [hi[0] + 1, hi[1], hi[2] + 1]
    if not tiled:
        res = m.text('structure_save_from_world', {'name': name, 'dimension': D, 'box': box(a, b)})
        if 'saved' not in res:
            raise SystemExit('Backup failed: ' + res)
        from step_log import record_structure_backup
        record_structure_backup(name)
        return {'name': name, 'from': a, 'to': b}, res
    groups = {}
    if positions is None:
        raise SystemExit('large structure backup needs the explicit affected positions')
    # 126-column groups leave room for the existing one-column horizontal margin.
    for p in positions:
        key = tuple(p[i] // 126 for i in range(3))
        if key not in groups:
            groups[key] = [list(p), list(p)]
        else:
            lower, upper = groups[key]
            for i in range(3):
                lower[i], upper[i] = min(lower[i], p[i]), max(upper[i], p[i])
    tiles = []
    for n, (_key, (lower, upper)) in enumerate(sorted(groups.items())):
        lower[0] -= 1
        lower[2] -= 1
        upper[0] += 1
        upper[2] += 1
        tile_name = f'{name}_tile_{n}'
        result = m.text('structure_save_from_world',
                        {'name': tile_name, 'dimension': D, 'box': box(lower, upper)})
        if 'saved' not in result:
            raise SystemExit('Backup failed: ' + result)
        from step_log import record_structure_backup
        record_structure_backup(tile_name)
        tiles.append({'name': tile_name, 'from': lower, 'to': upper})
    return {'name': name, 'from': a, 'to': b, 'tiles': tiles}, f'saved {len(tiles)} tiles'


def _journal_refusal(name, exc):
    """SystemExit for a journal refusal at begin (nothing journalled, no block written)."""
    from cell_journal import InFlight
    if isinstance(exc, InFlight):
        return SystemExit(f'{name}: {exc}; an earlier apply was aborted '
                          '(python scripts/site_recover.py status)')
    return SystemExit(f'{name}: cell journal refused the apply: {exc}')


def reset_to_base(build, records):
    """Plan that restores follow-up record cells from the base build's recorded plan.

    For every cell written by any name in ``records``, put back the state recorded for
    ``build`` in the cell journal (or air if that cell was not in the base). Never uses the
    merged ownership: an earlier step's air can cancel the roof there and leave holes
    (FEATURE FOLLOW-UP STEPS in rules/craftsmanship.md). Apply with
    ``modifies=(build, *records)``. The returned plan records ``parent_feature=build``
    so readiness accounts for the existing feature while checking every touched cell.

    @param build: base feature name (e.g. ``hall_west``)
    @param records: iterable of follow-up record names (e.g. ``hall_west-lower``)
    @returns: Plan named ``{build}-reset``
    @raises SystemExit: if the base build is not in the journal
    """
    import cell_registry
    reg = cell_registry.view_registry()
    plan = Plan(f'{build}-reset')
    plan.parent_feature = build
    base = reg.recorded(build)
    if base is None:
        raise SystemExit(f'reset_to_base: no recorded build {build!r} in the cell journal')
    for name in records:
        for q in reg.recorded(name) or {}:
            plan.set(*q, base.get(q, 'minecraft:air'))
    plan.capture_inputs()
    return plan


def door_frame_issues(plan, block):
    """Doors in a plan that are not framed: a lower door half with no frame on a side (along the wall) at either
    door height, or whose upper half is missing (the cell above the lower half is not the same door block's upper
    half: a roof or wall overwrote it, #579), or whose lintel (the cell above the upper half) is air (user,
    2026-10-16: a door set in a stepped corner had no jamb).

    A side is framed (user rule, 2026-11-30) by a non-air block directly beside the door or by the non-air diagonal
    block on the panel's side: a closed door panel hugs the edge opposite its ``facing``, so that diagonal is the
    beside cell moved one block against the facing. A forward pane of a stepped shopfront frames the door that way
    and the inside-corner block beside the door can stay empty.

    @param plan: Plan to check
    @param block: callable (x, y, z) -> block id/state or None, used for cells the plan does not set (the live world)
    @returns: [(x, y, z, 'jamb west' | 'jamb east' | ... | 'lintel')] one entry per missing piece
    """
    def solid(x, y, z):
        st = plan.cells.get((x, y, z))
        if st is None:
            st = block(x, y, z)
        return bool(st) and bid(st)[10:] not in AIR_IDS

    toward = {'north': (0, -1), 'south': (0, 1), 'west': (-1, 0), 'east': (1, 0)}
    out = []
    for (x, y, z), st in plan.cells.items():
        n = bid(st)[10:]
        if not n.endswith('_door') or 'half=lower' not in st:
            continue
        face = st.split('facing=')[1].split(',')[0].rstrip(']')
        fx, fz = toward[face]
        sides = ((1, 0), (-1, 0)) if face in ('north', 'south') else ((0, 1), (0, -1))
        for dx, dz in sides:
            for dy in (0, 1):
                beside = solid(x + dx, y + dy, z + dz)
                diagonal = solid(x + dx - fx, y + dy, z + dz - fz)
                if not (beside or diagonal):
                    out.append((x, y + dy, z, f'jamb {"east" if dx > 0 else "west" if dx < 0 else "south" if dz > 0 else "north"}'))
        above = plan.cells.get((x, y + 1, z))
        if above is None:
            above = block(x, y + 1, z)
        if not (above and bid(above)[10:] == n and 'half=upper' in above):
            out.append((x, y + 1, z, 'upper half'))        # a lower leaf alone is a broken door (#579)
        if not solid(x, y + 2, z):
            out.append((x, y + 2, z, 'lintel'))
    return out


def guard_door_frames(plan, block):
    """Refuse a plan with unframed doors: every door needs a jamb either side and a lintel (a door in air
    can be walked round). Shared by the live apply and the offline plan step so the refusal is identical.

    @param plan: Plan to check
    @param block: callable (x, y, z) -> block id/state or None for cells the plan does not set
    @raises SystemExit: when pieces are missing and ``plan.allow_unframed_doors`` is not set
    """
    bad = door_frame_issues(plan, block)
    if bad and not getattr(plan, 'allow_unframed_doors', False):
        OUT.mkdir(parents=True, exist_ok=True)
        (OUT / f'{plan.name}-door-frames.json').write_text(json.dumps([list(b) for b in bad], indent=1))
        raise SystemExit(f'{len(bad)} door frame piece(s) missing, e.g. {bad[:3]}; see {plan.name}-door-frames.json. '
                         'Doors go in a wall with a jamb each side and a lintel above. '
                         'A door that is really free-standing: set plan.allow_unframed_doors = "<reason>".')


def guard_roof_jogs(plan):
    """Refuse a plan whose roof ridge shifts sideways between rows (I-034: it zig-zags every stair on the seam).
    Shared by the live apply and the offline plan step so the refusal is identical.

    @param plan: Plan to check
    @raises SystemExit: when ridges jog and ``plan.roof_jog_ok`` is not set. A front gable's
        ridge meeting the main roof is not a jog, so a gabled roof's columns in
        ``plan.roof_under_gables`` (``{(x, z): (y, state)}``) are judged without its gables
    """
    import roof_lint
    cells = plan.cells
    under = getattr(plan, 'roof_under_gables', None)
    if under:
        cells = {q: s for q, s in cells.items()
                 if (q[0], q[2]) not in under or q[1] < under[q[0], q[2]][0]}
        cells.update({(x, y, z): s for (x, z), (y, s) in under.items()})
    jogs = roof_lint.ridge_jogs(cells)
    if jogs:
        OUT.mkdir(parents=True, exist_ok=True)
        (OUT / f'{plan.name}-roof-jogs.json').write_text(json.dumps(jogs, indent=1))
        why = getattr(plan, 'roof_jog_ok', None)
        if not why:
            raise SystemExit(
                f'{len(jogs)} roof ridge(s) jog sideways between rows; see {plan.name}-roof-jogs.json. '
                'Keep each roof on one straight ridge line (square the footprint, do not step it '
                'with the vector-map rotation). Real offset roofs (evidence in hand): set '
                'plan.roof_jog_ok = "<reason + evidence id>".')
        print(f'roof jog guard overridden ({len(jogs)} seams): {why}')


def ensure_live_identity(m) -> str:
    """Require world identity and an online player before a journal begin.

    A missing ``player_uuid`` or ``structure_namespace`` stops the command and
    names that key. An offline player stops it too, so the failure cannot leave
    a begun entry.

    @param m: paced MCP client
    @returns: configured player UUID
    @raises SystemExit: missing key, or that player is not online
    """
    global STRUCTURE_NS
    from mc_paced import require_player_uuid
    try:
        uuid = require_player_uuid()
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from exc
    try:
        ns = structure_namespace()
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    STRUCTURE_NS = ns
    try:
        m.call('player_get_info', {'uuid': uuid})
    except Exception as exc:
        raise SystemExit(
            f'player_uuid {uuid} is not online ({exc}); nothing journalled'
        ) from exc
    return uuid


def keep_failed_result(path: Path, seq) -> None:
    """Rename an earlier failed apply's result report before this apply writes its own.

    Failed means unfinished or not ``landed``, with mismatches or an accounting error, or
    unreadable. The kept file is ``<plan>-seq<journal seq>-result.json``.

    @param path: the plan's ``<plan>-result.json``
    @param seq: journal seq of the apply about to write
    """
    if not path.is_file():
        return
    try:
        old = json.loads(path.read_text())
        failed = bool(old.get('journal_status', 'landed') != 'landed'
                      or old.get('mismatches') or old.get('accounting_error'))
        old_seq = old.get('journal_seq')
    except (ValueError, AttributeError):
        failed, old_seq = True, None
    if not failed or old_seq == seq:
        return
    tag = old_seq if old_seq is not None else time.strftime('%Y%m%d%H%M%S')
    kept = path.with_name(f'{path.name.removesuffix("-result.json")}-seq{tag}-result.json')
    path.replace(kept)
    print(f'  kept the earlier failed result report: {kept}')


@confirmation_scope()
@player_hop_session()
def apply(plan, protect=None, dry=False, modifies=(), stage=None, cell=None, meta=None, strict=False, mask=None,
          readback_retries=0, *, modifies_by_column=None):
    """protect: optional callable(pos, existing_state) -> bool; True = refuse to overwrite.
    Cells owned by earlier builds are always protected unless that build is in `modifies`.
    `modifies_by_column` supplies additional consent for specific (x, z) columns.

    Recording (ADR 004): the cell journal (``cell_journal.CellRegistry``) is the only record.
    Before the first live block write the plan is journalled ``begun`` (fsynced) as a Build of
    the pass named by ``stage`` (default and 'feature-<plan>': feature; 'ground-layer' / 'ground',
    'trees', 'decor', 'other'). After the flush and readback it is finished ``landed`` (or
    ``mismatched``); landed applies report pending frontier terrain for explicit generation.
    Real ground supersedes ghost ground in the view. An abort leaves the entry ``begun``
    for site_recover.py. ``cell`` defaults to the cell
    holding most of the plan; ``meta`` is journalled with the entry. ``strict``: a readback with
    mismatches raises and leaves the entry 'begun'. ``mask``: optional pass mask, durably staged
    before writes and published only after a clean readback; publication failure leaves the
    entry 'begun' for recovery. A feature apply fails closed on unplanned ghost feature blocks
    left in its columns. Before the journal begin, :func:`ensure_live_identity` requires
    ``player_uuid`` and ``structure_namespace`` and checks that player is online.

    A feature dry-run (``dry=True``, feature pass) first prints an all-gaps readiness survey
    (ghost, evidence, journal, site lock) with a single ready/not-ready verdict (task 479),
    then continues the usual dry-run plan preview. Fix every gap before ``--apply``."""
    from mc_paced import Paced
    import cell_registry
    from cell_journal import Build, CellJournalError, Clash, InFlight, Refused
    if (not isinstance(readback_retries, int) or isinstance(readback_retries, bool)
            or not 0 <= readback_retries <= 3):
        raise ValueError('readback_retries must be an integer from 0 to 3')
    _ensure_world_config()
    modifies_by_column = modifies_by_column or {}
    pass_ = stage_pass(stage)
    timings = {}
    input_cells = dict(plan.cells)
    import cellmath
    readiness_view = cell_registry.view_registry()
    touched = {cellmath.cell_of(x, z) for x, _y, z in plan.cells}
    if cell is not None:
        touched.add(tuple(cell))
    previous = next((e for e in reversed(readiness_view.entries(plan=plan.name))
                     if e.kind == 'build' and not e.undone), None)
    if pass_ == 'feature' and previous is not None and previous.pass_ == 'feature':
        touched.update(previous.cells)
    if dry and pass_ == 'feature':
        # Task 479: list every readiness gap before the plan preview; keep previewing
        # so the builder still sees the design. Live --apply still enforces readiness.
        from cell_readiness import format_feature_dry_readiness
        from readiness_evidence import survey_feature_dry
        survey = survey_feature_dry(
            readiness_view,
            Build(plan.name, pass_, plan.cells, cell=cell, payload=plan, meta=meta,
                  modifies=tuple(modifies), modifies_by_column=modifies_by_column),
            touched)
        print(format_feature_dry_readiness(survey))
        if not survey['ready']:
            print(f"{plan.name}: not ready ({len(survey['gaps'])} readiness gaps); "
                  'fix each clear command above before --apply')
    if not dry:
        with timed_stage('identity and readiness', timings):
            ensure_region_matches_open_world()
            # Fail before live prefetch, lint scans, backup or begin. The live registry
            # repeats this under the lock immediately before it stages the build.
            from readiness_evidence import enforce_live
            try:
                enforce_live(readiness_view, Build(plan.name, pass_, plan.cells, cell=cell,
                                                   payload=plan, meta=meta, modifies=tuple(modifies),
                                                   modifies_by_column=modifies_by_column), touched)
            except CellJournalError as exc:
                raise _journal_refusal(plan.name, exc) from exc
    OUT.mkdir(parents=True, exist_ok=True)
    empty = not plan.cells
    # Empty trees/decor plans need an explicit cell (journalled "nothing to place", #127).
    if empty and cell is None:
        raise SystemExit(f'{plan.name}: empty plan needs cell=')
    lo = hi = None
    if not empty:
        lo, hi = plan.bounds()
    # Live path: MCP LiveBlocks after the region/open-world gate. Dry path: read-only
    # region files after a server save (#111) — no MCP warm-up.
    if dry:
        w = fresh_planning_world()
    else:
        w = World()
        if not empty:
            warm = set(plan.cells)
            warm.update((x, y - 1, z) for x, y, z in plan.cells)
            for (x, y, z), st in plan.cells.items():
                n = bid(st)[10:]
                if n.endswith('_door') and 'half=lower' in st:
                    face = st.split('facing=')[1].split(',')[0].rstrip(']')
                    sides = ((1, 0), (-1, 0)) if face in ('north', 'south') else ((0, 1), (0, -1))
                    for dx, dz in sides:
                        for dy in (0, 1):
                            warm.add((x + dx, y + dy, z + dz))
                    warm.add((x, y + 2, z))
            with timed_stage('surface warm-up', timings):
                w.prefetch(warm)
    # lint: posts (fences, walls, bars) over half-height blocks float by half a block
    floats = []
    for (x, y, z), st in plan.cells.items():
        n = bid(st)[10:]
        if (n.endswith(('_fence', '_wall')) or n == 'iron_bars') and 'gate' not in n:
            below = plan.cells.get((x, y - 1, z)) or w.block(x, y - 1, z) or ''
            if ('_slab' in below and 'type=bottom' in below) or bid(below).endswith('_carpet'):
                floats.append((x, y, z))
    if floats and not getattr(plan, 'allow_float', False):
        raise SystemExit(f'{len(floats)} posts would float over half-height blocks, e.g. {floats[:5]}; '
                         'extend them down or put a full block under them (or set plan.allow_float)')
    # guard (I-009): building-like blocks standing >2 above lidar ground outside every vector-map
    # footprint are almost always a façade built on the pavement / front garden
    import osm_footprints
    fp = osm_footprints.guard(plan.cells)
    if fp['outside'] or fp['blind']:
        (OUT / f'{plan.name}-footprint-hits.json').write_text(json.dumps(
            {'outside': {str(q): v for q, v in fp['outside'].items()},
             'blind': [list(q) for q in fp['blind']]}, indent=1))
        why = getattr(plan, 'outside_footprint_ok', None)
        if not why:
            raise SystemExit(
                f'{len(fp["outside"])} building-like cells stand outside vector-map footprints and '
                f'{len(fp["blind"])} have no map clip; see {plan.name}-footprint-hits.json. House fronts '
                'go on the vector-map footprint line (scripts/osm_footprints.py frontage), not at the kerb. '
                'Missing clip: shims/osm_extract.py --at x,z --cell (full CELL_EXTRACT_LAYERS). '
                'Genuinely unmapped structure '
                '(evidence in hand): set plan.outside_footprint_ok = "<reason + evidence id>".')
        print(f'footprint guard overridden ({len(fp["outside"]) + len(fp["blind"])} cells): {why}')
    guard_door_frames(plan, w.block)
    guard_roof_jogs(plan)
    # in-flight (begun) first: point at site_recover, not the ownership Clash wording (#54)
    import cellmath
    view = cell_registry.view_registry()
    touched = {cellmath.cell_of(x, z) for x, _y, z in plan.cells}
    if cell is not None:
        touched.add(tuple(cell))
    flight = [f for c in touched for f in view.cell(c).in_flight]
    if flight:
        plans = ', '.join(sorted({f.plan for f in flight}))
        raise SystemExit(f'{plan.name}: cells are in an aborted apply ({plans}); '
                         'python scripts/site_recover.py status')
    # clash report from the journal's ownership: ghost owners yield (never clash); begun excluded.
    # ``plan.keep`` (door openings / keep_edits stoops) may overwrite earlier builds (#143).
    keep = set(getattr(plan, 'keep', ()) or ())
    owned = view.owned(plan.cells, exclude=set(modifies) | {plan.name}, real_only=True,
                       exclude_by_column=modifies_by_column)
    clash = {str(q): [owned[q][0], owned[q][1], st] for q, st in plan.cells.items()
             if q in owned and owned[q][1] != st and q not in keep}
    if clash:
        (OUT / f'{plan.name}-clashes.json').write_text(json.dumps(clash, indent=1))
        raise SystemExit(f'{len(clash)} cells belong to earlier builds; see {plan.name}-clashes.json')
    if protect:
        hits = {str(p): w.block(*p) for p in plan.cells if protect(p, w.block(*p))}
        if hits:
            (OUT / f'{plan.name}-protect-hits.json').write_text(json.dumps(hits, indent=1))
            raise SystemExit(f'{len(hits)} protected cells would change; see {plan.name}-protect-hits.json')
    # block_fill often cannot place bottom-half slabs (cell stays air → mass readback mismatch).
    bottom_n = sum(1 for p, st in plan.cells.items()
                   if is_bottom_half_slab(st) and p not in plan.keep_slab_cells)
    if bottom_n:
        if getattr(plan, 'keep_bottom_half_slabs', False):
            print(f'{plan.name}: {bottom_n} bottom-half slabs kept (keep_bottom_half_slabs); '
                  f'placed one by one over MCP (about {SLAB_INTERVAL} s each)')
        else:
            rewritten = rewrite_bottom_half_slabs(plan)
            print(
                f'{plan.name}: rewrote {rewritten} bottom-half slabs → full blocks '
                '(block_fill cannot place them; set plan.keep_bottom_half_slabs to place them one by one)'
            )
    if input_cells.keys() - plan.cells.keys():
        raise SystemExit(f'{plan.name}: guards dropped input positions without an exclusion reason; refusing before writes')
    boxes = plan.boxes()
    if empty:
        print(f'{plan.name}: 0 cells (empty {pass_} pass); no clashes')
    else:
        print(f'{plan.name}: {len(plan.cells)} cells in {len(boxes)} boxes; bounds {lo}..{hi}; no clashes')
    if dry:
        return
    import site_lock
    with timed_stage('site_lock.check', timings):
        site_lock.check()                       # single-builder rule: refuse without the world lock
    m = Paced()
    ensure_live_identity(m)
    blocks = live_blocks()
    with timed_stage('open_registry', timings):
        registry = cell_registry.open_registry(blocks=blocks)
    with timed_stage('structure backup', timings):
        if empty:
            structure = None
        elif not registry.entries(plan=plan.name):
            structure, res = _structure_backup(m, f'{STRUCTURE_NS}:before_{plan.name}', lo, hi, positions=plan.cells,
                                               tiled=bool((meta or {}).get('tiled_backup')))
            print('backup:', res)
        else:
            # the first-time backup is the original state; recovery needs the state before THIS apply
            structure, _res = _structure_backup(
                m, f'{STRUCTURE_NS}:before_{plan.name}_{time.strftime("%Y%m%d%H%M%S")}', lo, hi,
                positions=plan.cells, tiled=bool((meta or {}).get('tiled_backup')))
    if cell:
        cell = tuple(cell)
    elif pass_ == 'feature':
        cell = registry.feature_home(plan.name, plan.cells)     # the plan holder (task 752)
    else:
        cell = primary_cell(plan.cells)
    record = {**(meta or {}), 'structure': structure}
    if pass_ == 'feature' and 'builder' not in record:
        from builder_provenance import script_builder
        builder = script_builder(plan.name)
        if builder:
            record['builder'] = builder

    mask_ref = None
    if mask is not None:
        from pass_mask import verify_integrity, mask_placements
        if tuple(mask['cell']) != cell or mask['plan'] != plan.name or not verify_integrity(mask):
            raise ValueError('mask does not belong to this plan or failed integrity check')
        if {p: full(b) for p, b in mask_placements(mask).items()} != plan.cells:
            raise ValueError('mask placements differ from the plan')
        from atomic_json import write_json
        pending_mask = OUT / f'{plan.name}-pending-mask.json'
        write_json(pending_mask, mask)
        record['pending_mask'] = str(pending_mask)
        mask_ref = {'pass': mask['pass'], 'cell': list(mask['cell']), 'plan': mask['plan'],
                    'count': mask.get('count'), 'sha256': mask.get('sha256')}
    build = Build(plan.name, pass_, dict(plan.cells), modifies=tuple(sorted(set(modifies))), strict=bool(strict),
                  mask=mask_ref, cell=cell, payload=plan, meta=record,
                  ground_layer=plan.ground_layer, modifies_by_column=modifies_by_column)
    try:
        with timed_stage('registry.begin guard reads and journal write', timings):
            ticket = registry.begin(build)       # journal 'begun' (fsynced) before the first block write
            from step_log import record_journal_begin
            record_journal_begin(ticket.seq)
    except (InFlight, Clash, Refused) as exc:
        raise _journal_refusal(plan.name, exc) from exc
    from layer_reports import apply_counts
    # Begin already read these positions. Reuse that snapshot for the report and
    # so the writer can skip cells it already accepts, instead of probing an
    # evicted live cache a second time.
    before = ticket.prewrite()
    if dict(ticket.writes.cells) != plan.cells:
        raise SystemExit(f'{plan.name}: journal writes differ from final guarded plan; nothing written; '
                         f'entry {ticket.seq} left begun (python scripts/site_recover.py status)')
    writer = McpWriter(m)
    writer.observed = before
    with timed_stage('writer total', timings):
        writer(ticket.writes)
    mark = getattr(blocks, 'mark_written', None)
    if mark is not None:
        mark()                              # LiveBlocks: refuse reads until the flush
    with timed_stage('flush', timings):
        blocks.flush()                          # server_save_all_worlds, settle, fresh region reads
    with timed_stage('readback', timings):
        actual, rail_audit = _apply_readback(plan, blocks)
    rail_audits = [rail_audit] if rail_audit is not None else []
    # Re-send only mismatches within this same begun entry. The initial prior and
    # structure backup remain authoritative; a retry never creates a second Build.
    retries = []
    for attempt in range(readback_retries):
        bad, _, _ = check_mismatches(plan.cells, actual)
        pending = {p: plan.cells[p] for p in bad}
        if not pending:
            break
        from dataclasses import replace
        retry = replace(ticket.writes, cells=pending, intent=None, signs=(), entities=())
        writer(retry)
        if mark is not None:
            mark()
        blocks.flush()
        actual, rail_audit = _apply_readback(plan, blocks)
        if rail_audit is not None:
            rail_audits.append(rail_audit)
        retries.append({'attempt': attempt + 1, 'positions': len(pending)})
    rep = _readback_report(plan, actual)
    if readback_retries:
        rep['readback_retries'] = retries
    if rail_audits:
        rep['rail_audits'] = rail_audits
    accounting_error = None
    try:
        rep['counts'] = apply_counts(plan.cells, ticket.writes.cells, before, actual)
        rep['counts'].update({
            'input_plan_positions': len(input_cells),
            'guard_added_positions': len(plan.cells.keys() - input_cells.keys()),
            'guard_rewritten_positions': sum(input_cells[p] != plan.cells[p] for p in input_cells),
        })
    except ValueError as exc:
        accounting_error = str(exc)
        rep['accounting_error'] = accounting_error
    rep['count_semantics'] = (
        'Counts are unique block positions. Already-correct positions (compared with observations made '
        'at journal begin, with unknown states counted separately) remain journal writes but are left '
        'out of the fill batch. Fill results count transport requests/changed blocks and '
        'are not an independent planned-position total. Readback verifies every final plan position.'
    )
    rep['timings_seconds'] = timings
    rep.update({'fill_results': writer.fill_results, 'entities': writer.entities, 'journal_seq': ticket.seq,
                'journal_status': 'begun'})
    if writer.warnings:
        rep['writer_warnings'] = writer.warnings
    keep_failed_result(OUT / f'{plan.name}-result.json', ticket.seq)
    (OUT / f'{plan.name}-result.json').write_text(json.dumps(rep, indent=1))
    print(f'  result report: {OUT / f"{plan.name}-result.json"}')
    print(json.dumps({k: v for k, v in rep.items() if k not in ('mismatch_sample', 'rail_audits', 'journal_status')},
                     indent=1)[:1500])
    for note in tolerance_notes(0, rep['dirt_grass']):
        print(f'{plan.name}: {note}')
    if accounting_error:
        raise SystemExit(f'{plan.name}: {accounting_error}; entry {ticket.seq} left begun '
                         '(python scripts/site_recover.py status)')
    if rep['mismatches'] and (strict or mask is not None or pass_ in ('ground', 'trees', 'decor')):
        raise SystemExit(f'{plan.name}: readback has {rep["mismatches"]} mismatches; journal entry '
                         f"{ticket.seq} left 'begun' (python scripts/site_recover.py status)")
    if mask is not None:
        import pass_mask
        pass_mask.write_mask(mask)          # publish only after a clean readback
    with timed_stage('journal finish', timings):
        receipt = ticket.finish(actual)
    rep['journal_status'] = receipt.status
    if receipt.status == 'landed':
        from frontier_ghost import preview_frontier, format_preview
        with timed_stage('frontier ghost preview', timings):
            pending = preview_frontier(registry)
        rep['pending_frontier_ghosts'] = pending
        print(format_preview(pending), flush=True)
    (OUT / f'{plan.name}-result.json').write_text(json.dumps(rep, indent=1))
    return rep


def diff_against_before(expected, actual, *, accepted_swaps=None):
    """Compare a footprint to an expected before_<plan> map (#123).

    Independent of the undo's own erase plan: catches restores that match the
    journalled write list yet disagree with the pre-build world snapshot.

    @param expected: ``{pos: state}`` from the before_<plan> structure (or equivalent)
    @param actual: ``{pos: state | None}`` read from the world after undo
    @param accepted_swaps: optional set collecting positions accepted as dirt/grass swaps
    @returns: ``{'checked', 'mismatches', 'mismatch_sample', 'checked_at', 'dirt_grass'}``
    """
    bad, _, swapped = check_mismatches(
        expected, {p: 'minecraft:air' if actual.get(p) is None else actual[p] for p in expected})
    if accepted_swaps is not None:
        accepted_swaps.update(swapped)
    return {
        'checked': len(expected),
        'mismatches': len(bad),
        'mismatch_sample': {str(p): states for p, states in list(bad.items())[:60]},
        'dirt_grass': len(swapped),
        'checked_at': time.strftime('%Y-%m-%d %H:%M:%S'),
    }


def load_before_structure_blocks(structure_meta, m=None, save_root=None):
    """Absolute world blocks from a site_kit ``before_<plan>`` structure save.

    Tests: FakePaced keeps an in-memory absolute map under ``structures[name]``.
    Live: gzip ``.nbt`` under ``<save>/generated/<ns>/structures/<local>.nbt``, read from disk
    because the game cannot load it after a restart (see ``structure_nbt.structure_file_path``).

    @param structure_meta: ``{'name', 'from', 'to'}`` from a build entry's meta
    @param m: paced MCP client (or FakePaced); used to find in-memory structures
    @param save_root: Minecraft save directory; default ``world.json`` ``save_path``
    @returns: ``{(x, y, z): canonical state}``
    @raises SystemExit: structure cannot be loaded
    """
    if structure_meta.get('tiles'):
        out = {}
        for tile in structure_meta['tiles']:
            out.update(load_before_structure_blocks(tile, m=m, save_root=save_root))
        return out
    name = structure_meta['name']
    structs = getattr(type(m), 'structures', None) if m is not None else None
    if isinstance(structs, dict) and name in structs:
        return dict(structs[name])
    from structure_nbt import absolute_blocks, read_structure_file
    _size, rel = read_structure_file(_structure_backup_file(name, save_root))
    return absolute_blocks(rel, structure_meta['from'])


def load_before_block_entities(structure_meta, m=None, save_root=None):
    """Block entity data of a ``before_<plan>`` backup, as SNBT at absolute positions.

    Parameters as :func:`load_before_structure_blocks`; the in-memory test maps hold none.

    @returns: ``{(x, y, z): snbt}``
    @raises SystemExit: structure cannot be loaded
    """
    if structure_meta.get('tiles'):
        out = {}
        for tile in structure_meta['tiles']:
            out.update(load_before_block_entities(tile, m=m, save_root=save_root))
        return out
    name = structure_meta['name']
    structs = getattr(type(m), 'structures', None) if m is not None else None
    if isinstance(structs, dict) and name in structs:
        return {}
    from structure_nbt import absolute_blocks, read_block_entities
    return absolute_blocks(read_block_entities(_structure_backup_file(name, save_root)), structure_meta['from'])


def _structure_backup_file(name, save_root=None):
    """The on-disk ``.nbt`` of a backup; SystemExit when there is none."""
    _ensure_world_config()
    import active_world
    root = save_root or active_world.save_path(required=False)
    if not root:
        raise SystemExit(f'cannot load structure {name}: no save_path in world.json')
    from structure_nbt import structure_file_path
    path = structure_file_path(root, name)
    if not path.is_file():
        raise SystemExit(f'cannot load structure {name}: missing {path}')
    return path


def verify_erase_matches_before(footprints, erase, m, *, save_root=None, ghost_filled=frozenset(),
                                unwound=frozenset(), accepted_swaps=None):
    """Fail closed when the undo erase plan disagrees with before_<plan> (#123).

    Compared against the journalled erase values *before* any block write, so a
    mismatch can abandon the begun entry instead of landing a pit.

    @param footprints: ``[(plan_name, structure_meta, positions), ...]`` captured
        while the builds were still live
    @param erase: ``{pos: state}`` the undo ticket will write
    @param m: paced client (for FakePaced structure maps)
    @param save_root: optional save directory override
    @param ghost_filled: erase positions journal undo deliberately restored to ghost ground
        (``before_<plan>`` has air there); exempt from the comparison
    @param unwound: erase positions journal undo restored past a build since undone, whose block
        ``before_<plan>`` still holds (#704); exempt likewise
    @param accepted_swaps: optional set collecting positions accepted as dirt/grass swaps
    @raises SystemExit: any footprint position in ``erase`` differs from the structure
    """
    for plan_name, structure_meta, positions in footprints:
        if not positions:
            continue
        expected_all = load_before_structure_blocks(structure_meta, m=m, save_root=save_root)
        # Air in before_<plan> where undo wrote ghost ground is deliberate (feature built before
        # its ghost); the guard is for any other disagreement, e.g. ground the erase would lose.
        expected = {p: expected_all.get(p, 'minecraft:air') for p in positions
                    if p in erase and p not in ghost_filled and p not in unwound}
        if not expected:
            continue
        rep = diff_against_before(expected, erase, accepted_swaps=accepted_swaps)
        if rep['mismatches']:
            sample = json.dumps(rep['mismatch_sample'], indent=1)[:800]
            raise SystemExit(
                f'undo {plan_name}: erase plan differs from {structure_meta["name"]} '
                f'({rep["mismatches"]}/{rep["checked"]} mismatches); refusing before write — '
                f'see sample:\n{sample}'
            )


def _before_footprints(registry, names):
    """Capture each live plan's structure meta and cells before an undo voids them.

    Aligns with journal undo (#138): each position is checked against the
    ``before_<plan>`` of the earliest live build that *wrote* it (not merely whose
    structure box contains it). Positions with a non-targeted owner underneath are
    skipped — journal erase restores that under-owner state, not ``before_<plan>``,
    so binding them to the earliest writer's snapshot false-refuses (shared column
    written by g1 → other plan → g2). Positions no live writer covers are skipped.

    @param registry: open CellRegistry
    @param names: plan names about to be undone
    @returns: ``[(plan, structure_meta, positions), ...]``
    """
    out = []
    for n in names:
        latest = registry.recorded(n) or {}
        live = [e for e in registry.entries(plan=n)
                if e.kind == 'build' and not e.undone and e.status != 'begun'
                and e.meta.get('structure')]
        # Same under-owner set journal undo restores; do not check those against before_<plan>.
        under = registry.owned(latest, exclude=names) if latest else {}
        claimed = set()
        for e in live:
            written = registry.cells_at(e.seq) or {}
            mine = [p for p in latest
                    if p in written and p not in claimed and p not in under]
            if mine:
                out.append((n, dict(e.meta['structure']), mine))
                claimed.update(mine)
    return out


def undo(target, *, strict=True, meta=None, keep_changed=False, restore_cleared=False, checked_swaps=()):
    """Live Undo through the cell journal: erase a plan (name) or a cell pass ``((tx, tz), pass)``
    back to the earlier owners (air where none), with the same gates as :func:`apply`.

    The registry computes the erase from the recorded plans; the entry is journalled ``begun``
    before any write and finished after the readback. A structure template of the erased box is
    saved first (recorded in the entry's meta). Before writes, the erase plan is compared to each
    plan's apply-time ``before_<plan>`` structure (per position: the earliest live build that
    wrote it, skipping under-owner columns that journal restores to the owner below — #138);
    a difference abandons the begun entry (#123 — journal readback alone can pass while the
    world would become a pit).

    @param target: plan name or ``(cell, pass_)``
    @param strict: a readback mismatch raises and leaves the entry 'begun'
    @param meta: extra meta journalled with the entry
    @param keep_changed: leave hand-changed blocks in the world (``cell_journal.Undo``); a feature
        undo leaves those in space the build cleared even without it
    @param restore_cleared: restore over hand-changed blocks in cleared space too
    @returns: Receipt
    @param checked_swaps: dirt/grass swaps accepted by the mask conflict check
    @raises SystemExit: refused, nothing to undo, readback mismatch, or before_<plan> drift
    """
    _ensure_world_config()
    from mc_paced import Paced
    import cell_registry
    from cell_journal import CellJournalError, InFlight, Mismatch, Refused, Undo
    ensure_region_matches_open_world()
    import site_lock
    site_lock.check()
    m = Paced()
    ensure_live_identity(m)
    blocks = live_blocks()
    registry = cell_registry.open_registry(blocks=blocks)
    label = target if isinstance(target, str) else f'{target[0][0]},{target[0][1]} {target[1]}'
    if isinstance(target, str):
        names = [target]
    else:
        cell, pass_ = tuple(target[0]), target[1]
        names = sorted({e.plan for e in registry.entries(cells=[cell])
                        if e.kind == 'build' and e.pass_ == pass_ and not e.undone and e.status != 'begun'
                        and (e.cell == cell or pass_ == 'feature')})
    footprints = _before_footprints(registry, names)
    # The undo writes what every live build of these names wrote, not only the latest one, and the
    # backup box must cover all of it for recovery (#730).
    written = [p for n in names for e in registry.entries(plan=n)
               if e.kind == 'build' and not e.undone and e.status != 'begun'
               for p in (registry.cells_at(e.seq) or {})]
    positions = list(dict.fromkeys([p for n in names for p in (registry.recorded(n) or {})] + written))
    record = dict(meta or {})
    if positions:
        box_plan = Plan('undo')
        box_plan.cells = dict.fromkeys(positions, 'minecraft:air')
        lo, hi = box_plan.bounds()
        name = f'{STRUCTURE_NS}:before_undo_{"_".join(names)[:80]}_{time.strftime("%Y%m%d%H%M%S")}'
        record['structure'], _res = _structure_backup(
            m, name, lo, hi, positions=positions, tiled=any(st.get('tiles') for _n, st, _p in footprints))
    writer = McpWriter(m)
    try:
        ticket = registry.begin(Undo(target, strict=strict, meta=record, keep_changed=keep_changed,
                                     restore_cleared=restore_cleared))
    except (InFlight, Refused) as exc:
        raise _journal_refusal(f'undo {label}', exc) from exc
    accepted = set(ticket.writes.dirt_grass)
    accepted.update(checked_swaps)
    try:
        verify_erase_matches_before(footprints, ticket.writes.cells, m,
                                    ghost_filled=ticket.writes.ghost_filled,
                                    unwound=ticket.writes.unwound, accepted_swaps=accepted)
    except SystemExit:
        ticket.abandon(reason='erase plan differs from before_<plan> structure (#123)')
        for note in tolerance_notes(0, len(accepted)):
            print(f'undo {label}: {note}')
        raise
    from dataclasses import replace
    ticket.writes = replace(ticket.writes, dirt_grass=frozenset(accepted))
    try:
        writer(ticket.writes)
        mark = getattr(blocks, 'mark_written', None)
        if mark is not None:
            mark()
        blocks.flush()
        actual = blocks.read_many(ticket.writes.cells) if ticket.writes.cells else {}
        receipt = ticket.finish(actual)
    except Mismatch as exc:
        noted = ''.join(f'; {note}' for note in tolerance_notes(exc.flowing_water, exc.dirt_grass))
        raise SystemExit(f'undo {label}: readback has {exc.mismatches} mismatches; journal entry '
                         f"{exc.seq} left 'begun' (python scripts/site_recover.py status){noted}") from exc
    from frontier_ghost import preview_frontier, format_preview
    print(format_preview(preview_frontier(registry)), flush=True)
    print(f'undo {label}: entry {receipt.seq} {receipt.status}, {receipt.planned} blocks')
    for note in tolerance_notes(receipt.flowing_water, receipt.dirt_grass):
        print(f'undo {label}: {note}')
    if ticket.writes.kept:
        kept = sorted(ticket.writes.kept)
        shown = ', '.join(f'({x},{y},{z})' for x, y, z in kept[:5]) + (', ...' if len(kept) > 5 else '')
        print(f'undo {label}: left {len(kept)} hand-changed block(s) in place at {shown}; all are listed '
              f'in meta.kept of registry/journal.jsonl entry {receipt.seq}')
        if not keep_changed:
            print(f'undo {label}: element_undo --restore-cleared restores over them, but only when given '
                  'on the undo itself (this one has landed). A later ground undo, including the ground '
                  'step of a whole-cell undo, can still overwrite them.')
    return receipt

def _apply_readback(plan, blocks):
    """Read the full plan, then freshly audit rails after the broad scan.

    A rail read early in a long scan may disappear before it finishes. Evict
    only rail positions so the audit reaches MCP, then use those newer states
    for retry and journal finish. Retain every audited state in the result file;
    this is point-in-time evidence, not a guarantee against later world edits.

    @returns: (full readback with fresh rail states, rail audit or None)
    """
    actual = dict(blocks.read_many(plan.cells))
    rails = {p: s for p, s in plan.cells.items()
             if bid(s) in ('minecraft:rail', 'minecraft:powered_rail',
                           'minecraft:detector_rail', 'minecraft:activator_rail')}
    if not rails:
        return actual, None
    forget = getattr(blocks, 'forget', None)
    if forget is not None:
        forget(rails)
    fresh = blocks.read_many(rails)
    actual.update((p, fresh.get(p)) for p in rails)
    return actual, {
        'checked': len(rails),
        'mismatches': sum(not same(s, fresh.get(p)) for p, s in rails.items()),
        'checked_at': time.strftime('%Y-%m-%d %H:%M:%S'),
        'states': {','.join(map(str, p)): fresh.get(p) for p in rails},
    }


def _readback_report(plan, actual):
    """Readback report from ``{pos: state}`` read after a flush.

    @param plan: applied plan
    @param actual: block states keyed by plan position
    @returns: {'planned', 'mismatches', 'mismatch_sample', 'checked'}
    """
    bad, _, swapped = check_mismatches(plan.cells, actual)
    from build_ownership import preserved_report
    return {'planned': len(plan.cells), 'mismatches': len(bad),
            'mismatch_sample': {str(p): states for p, states in list(bad.items())[:60]},
            'dirt_grass': len(swapped),
            'expected_preserved': preserved_report(plan),
            'checked': time.strftime('%Y-%m-%d %H:%M:%S')}


def readback(plan, world=None):
    """Read every planned cell back (default: :class:`World` over LiveBlocks / MCP).

    Prefer :func:`live_blocks` + ``read_many`` for journal finish; this helper remains for
    one-off probes that pass a duck-typed ``world.block``.

    @param plan: Plan
    @param world: object with ``block(x, y, z)`` (default: :class:`World`)
    @returns: {'planned', 'mismatches', 'mismatch_sample', 'checked'}
    """
    w = world or World()
    return _readback_report(plan, {p: w.block(*p) for p in plan.cells})


def main(argv: list | None = None) -> int:
    """Thin CLI: ``undo <plan>`` (bake-off / recovery convenience).

    @param argv: optional arg list (defaults to ``sys.argv[1:]``)
    @returns: exit code
    """
    import argparse

    ap = argparse.ArgumentParser(
        description='site_kit CLI (undo a recorded plan through the cell journal)',
    )
    sub = ap.add_subparsers(dest='cmd', required=True)
    p_undo = sub.add_parser('undo', help='erase a plan name via site_kit.undo')
    p_undo.add_argument('plan', help='plan name as recorded in the journal')
    p_undo.add_argument(
        '--round',
        default=None,
        help='optional bake-off round id stored in undo meta',
    )
    p_undo.add_argument(
        '--no-strict',
        action='store_true',
        help='pass strict=False to undo (default: strict)',
    )
    args = ap.parse_args(argv)
    if args.cmd == 'undo':
        meta = {'round': args.round} if args.round else None
        receipt = undo(args.plan, strict=not args.no_strict, meta=meta)
        print(f'undo {args.plan}: seq={receipt.seq} status={receipt.status}')
        return 0
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
