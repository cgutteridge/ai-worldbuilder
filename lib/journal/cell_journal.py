"""Cell journal: one append-only record of what is built, and the views folded from it (ADR 004).

``CellRegistry(world_root, blocks)`` is the only writer of ``<world>/registry/journal.jsonl``:

- ``change(intent)`` is the single entry point (intents :class:`Build`, :class:`Undo`, :class:`Note`).
  A block-writing change is journalled ``begun`` (fsynced) BEFORE the caller writes any block, then
  ``landed`` or ``mismatched`` after the blocks are read back. A strict/mask readback failure raises
  :class:`Mismatch` and leaves the entry ``begun`` for :meth:`CellRegistry.reconcile`.
- ``view(cells)`` returns frozen :class:`CellView` records (ground, ghost, trees, decor, labels, features,
  in-flight, marker, hold, notes, done, left). They are folded from the journal, so they cannot disagree.
- ``reconcile(cells, fix=)`` compares the journal with the blocks and, with ``fix``, re-commits the
  recorded plans through a caller-supplied ``apply`` callable.

Ownership (later build wins, air cancels, ghost owners yield and never clash; real ground drops ghost
owners only above its per-column top) is a private projection rebuilt from the journal and the plan
blobs in ``registry/blobs/<hash>.json[.zst|.gz]``. Build begins may store a ``prior`` blob for undo.
Nothing here restores or snapshots regions (ADR 004 decision a).

Journal lines (JSON, one per line; ``seq`` strictly increasing)::

    {"op":"begin","seq":n,"kind":"build|undo","plan":..,"pass":..,"cell":[tx,tz],"cells":[..],"blob":h,
     "prior":h?,...}   # prior = optional world snapshot at planned positions (build only)
    {"op":"finish","seq":m,"ref":n,"status":"landed|mismatched|abandoned","mismatches":k}
    {"op":"note","seq":n,"cell":[tx,tz],"kind":..,"ref":..,"body":..}
    {"op":"repair","seq":n,...}     # informational: reconcile re-wrote drifted blocks
"""
from __future__ import annotations

import fcntl
import gzip
import hashlib
import json
import os
import sys
import time
import zlib
from collections import OrderedDict
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Mapping

try:  # Python 3.14+: about 6x smaller than gzip on plan blobs, same load speed
    from compression import zstd as _zstd
except ImportError:
    _zstd = None

# Corrupt or truncated compressed data surfaces as these; re-typed to OSError so callers see JournalError.
_DECOMPRESS_ERRORS: tuple[type[Exception], ...] = (EOFError, zlib.error) + (
    (_zstd.ZstdError,) if _zstd is not None else ())

from site_kit import AIR_IDS as _AIR_SHORT_IDS, full
import cellmath
from block_store import BlockStore, Pos, block_id, check_mismatches, dirt_grass_swap, same_state

Cell = tuple[int, int]

# Elements: lasting place-content kinds (GLOSSARY Element). Wire strings stay stable.
ELEMENTS = ('feature', 'ground', 'trees', 'decor')
REAL_PASSES = ELEMENTS  # alias: journal/API still say "real passes" vs ghost
# ghost-features remains readable for old journal lines (ownership still yields) but new
# ghost-features Builds are refused — volumetric feature ghosts are withdrawn (task #68).
GHOST_PASSES = ('ghost-ground', 'ghost-features')
NEUTRAL_PASSES = ('other',)        # owns blocks, no progress meaning (cell markers, clean-ups)
PASSES = ELEMENTS + ('labels',) + GHOST_PASSES + NEUTRAL_PASSES
# plan_feature / plan_feature-dismiss: cell plan (#128). Undo clears the build only;
# dismiss is a separate deliberate note with a reason. readiness_evidence: a cross-cell
# neighbour's evidence check, which validates no plans (task 292).
NOTE_KINDS = ('marker', 'hold', 'coverage', 'coverage-dismiss', 'review', 'issue', 'close',
              'plan_feature', 'plan_feature-dismiss', 'clip_coverage-dismiss', 'readiness',
              'readiness_evidence', 'builder_registration', 'approval', 'layer_inspected',
              'ground_order-override', 'stream_pass', 'stream_dismiss', 'stream_restore')
# Layers a cell approval can cover (#327). An approval says which of these the owner signed off;
# it never stands in for the pass itself (ground-layer work needs a landed ground pass).
# ``labels`` is a required entity layer, separate from the four physical Elements.
APPROVAL_LAYERS = ('ghost', 'buildings', 'ground', 'trees', 'decor', 'dressing', 'labels')
# stream_pass: one way's stream water step planned nothing to build in the cell (#726).
# stream_dismiss / stream_restore: a mapped stream declined in the cell, or taken back (#739).
STREAM_KIND = 'stream_water'
STREAM_PREFIX = 'stream_'
DRIFT_KINDS = ('in-flight', 'missing', 'foreign', 'mismatched', 'mismatched-undo', 'ghost-missing')
AIR = 'minecraft:air'
# Cancellation is an exact sentinel policy, not the volume definition of air.
_CANCEL_AIR_EXCLUSIONS = frozenset({'cave_air', 'void_air'})
_CANCEL_EXTRAS = frozenset({'minecraft:light'})
CANCEL = (frozenset(full(name) for name in _AIR_SHORT_IDS if name not in _CANCEL_AIR_EXCLUSIONS)
          | _CANCEL_EXTRAS)
AIR_IDS = frozenset(full(name) for name in _AIR_SHORT_IDS)
# Fluids can refill cleared space for ever, so a mismatched build's read-back accepts them (#780).
# What arrives by itself in space a build cleared: fluids, snow layers, fire and falling blocks
# (plus every ``*_concrete_powder``). A feature undo restores over these there (#711).
_FLUID_IDS = frozenset(full(name) for name in ('water', 'lava', 'bubble_column'))
_PHYSICS_IDS = frozenset(full(name) for name in (
    'water', 'lava', 'bubble_column', 'snow', 'fire', 'soul_fire',
    'sand', 'red_sand', 'gravel', 'suspicious_sand', 'suspicious_gravel'))
DEFAULT_RING = 2
# Begin-line schema: 1 = legacy (no ``schema`` key), 2 = adds ``schema`` and, on feature builds,
# optional provenance in meta (builder_name, builder_sha, spec_hash). Older lines load unchanged.
JOURNAL_SCHEMA = 2
SAMPLE = 10
# Large ghost plans must not multiply retained memory across cells.
MAX_CACHED_BLOB_BLOCKS = 262144


def is_stream_water(build) -> bool:
    """A mapped-waterway fill (``stream_water``): generated from the map line, never a cell-plan feature.

    It is planned against the finished ground and gives way only over air, plants and soil, so it
    neither stales the ground nor reopens trees, decor or labels.

    @param build: a Build or a journalled entry
    """
    return (build.meta or {}).get('kind') == STREAM_KIND and build.plan.startswith(STREAM_PREFIX)


# --- errors (all loud; nothing is swallowed) -----------------------------------------------------
class CellJournalError(Exception):
    """Base class for every journal refusal or failure."""


class Refused(CellJournalError):
    """The change breaks a rule; nothing was journalled and no block was touched."""

    def __init__(self, reason: str, detail: Any = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.detail = detail


class InFlight(CellJournalError):
    """A ``begun`` entry covers one of the cells; resolve it with ``reconcile(fix=True)`` first."""

    def __init__(self, cells: Iterable[Cell], seqs: Iterable[int]) -> None:
        self.cells = tuple(sorted(cells))
        self.seqs = tuple(sorted(seqs))
        super().__init__(f'cells {list(self.cells)} have unfinished entries {list(self.seqs)}')


class Clash(CellJournalError):
    """Planned blocks collide with a real earlier owner not listed in ``modifies``."""

    def __init__(self, clashes: Mapping[Pos, tuple[str, str, str]]) -> None:
        self.clashes = dict(clashes)
        sample = list(self.clashes.items())[:3]
        super().__init__(f'{len(self.clashes)} cells belong to earlier builds, e.g. {sample}')


class Mismatch(CellJournalError):
    """Strict/mask readback failed; the entry stays ``begun`` for reconcile.

    ``flowing_water`` and ``dirt_grass`` count the positions accepted by tolerance.
    """

    def __init__(self, seq: int, mismatches: int, sample: Mapping[str, list], *,
                 flowing_water: int = 0, dirt_grass: int = 0) -> None:
        self.flowing_water = flowing_water
        self.dirt_grass = dirt_grass
        self.seq = seq
        self.mismatches = mismatches
        self.sample = dict(sample)
        super().__init__(f'entry {seq}: readback has {mismatches} mismatches; left begun')


class JournalError(CellJournalError):
    """The journal or a plan blob cannot be read or written."""


# --- intents and results -------------------------------------------------------------------------
@dataclass(frozen=True, eq=False)
class Build:
    """Journal intent for one block or entity plan.

    @param plan: plan name (feature id, ``ground_48_m44`` ...); same name = same owner
    @param pass_: one of :data:`PASSES`
    @param cells: planned ``{(x, y, z): state}``
    @param modifies: earlier owners this plan may overwrite without a clash
    @param protect: ``callable(pos, existing_state) -> bool``; True refuses (never journalled)
    @param strict: a readback mismatch raises :class:`Mismatch` and leaves the entry ``begun``
    @param mask: opaque pass mask (JSON-able); a mask also makes mismatches strict
    @param cell: primary cell (default: the cell holding most planned columns)
    @param payload: opaque object for the caller's apply (e.g. the ``site_kit.Plan``); never journalled
    @param meta: small JSON-able dict journalled on the ``begin`` line (structure backup, notes ...)
    @param signs: ``((pos, lines, colour, glow), ...)`` journalled and replayed on reconcile/recover
    @param entities: ``((entity_type, pos, snbt|None), ...)`` journalled and replayed on reconcile/recover
    @param ground_layer: the plan writes ground-layer things (markings, surfaces); refused unless every
        cell it writes into has a landed ground pass (#327). Moot for the ground pass itself.
    @param modifies_by_column: additional owners this build may overwrite in each (x, z) column
    """

    plan: str
    pass_: str
    cells: Mapping[Pos, str]
    modifies: tuple[str, ...] = ()
    protect: Callable[[Pos, str | None], bool] | None = None
    strict: bool = False
    mask: Any = None
    cell: Cell | None = None
    payload: Any = None
    meta: Mapping[str, Any] | None = None
    signs: tuple = ()
    entities: tuple = ()
    ground_layer: bool = False
    modifies_by_column: Mapping[tuple[int, int], frozenset[str]] = field(default_factory=dict)


@dataclass(frozen=True, eq=False)
class Undo:
    """Void earlier Build entries; the registry computes the blocks that put the world back.

    @param target: plan name, or ``(cell, pass_)``
    @param strict: leave the entry ``begun`` when the erase readback fails (default True)
    @param meta: small JSON-able dict journalled on the ``begin`` line
    @param keep_changed: leave hand-changed blocks (see :meth:`CellRegistry._drop_changed`).
        Without it, a feature undo still leaves those in space the build cleared (#711)
    @param restore_cleared: restore over hand-changed blocks in cleared space too (no effect
        with ``keep_changed``)
    """

    target: str | tuple[Cell, str]
    strict: bool = True
    meta: Mapping[str, Any] | None = None
    keep_changed: bool = False
    restore_cleared: bool = False


@dataclass(frozen=True)
class Note:
    """Journal-only fact: marker, hold, coverage warning, review, issue or cell-plan note.

    @param cell: (tx, tz)
    @param kind: one of :data:`NOTE_KINDS`
    @param body: ``up|none`` (marker), reason (hold, coverage-dismiss, plan_feature-dismiss),
        label (plan_feature), comma-separated :data:`APPROVAL_LAYERS` (approval), text otherwise
    @param ref: warning / feature / note id (coverage, coverage-dismiss, plan_feature,
        plan_feature-dismiss, review, issue, close)
    """

    cell: Cell
    kind: str
    body: str = ''
    ref: str = ''


@dataclass(frozen=True, eq=False)
class Writes:
    """What the caller's ``apply`` must write: the recorded plan of one entry.

    @param plan: owner name
    @param pass_: pass of the entry (``undo`` entries use the target's pass)
    @param cells: ``{pos: state}`` to write
    @param kind: ``build``, ``undo`` or ``repair``
    @param intent: the originating intent (``Build.payload`` rides on it), None for recovery
    @param seq: journal seq of the ``begun`` entry (None for repair)
    @param signs: recorded sign text to rewrite after the blocks (empty for undo/repair of cells only)
    @param entities: recorded summons to rewrite after the blocks
    @param ghost_filled: undo positions restored to ghost ground instead of the (air) prior
    @param kept: hand-changed positions an undo leaves out of ``cells`` (see :class:`Undo`)
    @param unwound: undo positions restored past the block of a build undone since the prior snapshot
    @param dirt_grass: undo positions where a dirt/grass swap was accepted during checks
    @param block_nbt: ``(pos, snbt)`` block entity data to merge after the blocks (rollback from a backup)
    """

    plan: str
    pass_: str
    cells: Mapping[Pos, str]
    kind: str = 'build'
    intent: Any = None
    seq: int | None = None
    signs: tuple = ()
    entities: tuple = ()
    ghost_filled: frozenset = frozenset()
    kept: frozenset = frozenset()
    unwound: frozenset = frozenset()
    block_nbt: tuple = ()
    dirt_grass: frozenset[Pos] = frozenset()


@dataclass(frozen=True, eq=False)
class Receipt:
    """Result of a change.

    @param seq: journal seq of the entry
    @param status: ``landed`` or ``mismatched`` (notes: ``landed``)
    @param planned: number of planned positions
    @param mismatches: readback mismatches
    @param sample: up to 10 ``{"x,y,z": [planned, actual]}``
    @param follow_ups: Build intents still needed (strips, ghost ensure), for the caller to apply
    @param followed: receipts of follow-ups applied by ``change(..., cascade=True)``
    @param flowing_water: undo only: positions accepted holding flowing water where air was written
    @param dirt_grass: positions accepted holding dirt for grass or grass for dirt
    """

    seq: int
    status: str
    planned: int = 0
    mismatches: int = 0
    sample: Mapping[str, list] = field(default_factory=dict)
    follow_ups: tuple[Build, ...] = ()
    followed: tuple['Receipt', ...] = ()
    flowing_water: int = 0
    dirt_grass: int = 0


@dataclass(frozen=True)
class GhostView:
    """Whether ghost ground is expected in the world now (DTM placeholder with coloured tops)."""

    ground: bool = False


@dataclass(frozen=True)
class FeatureState:
    """A planned, in-progress, built or mechanically retired-candidate feature.

    ``planned`` means the cell must have it (a ``plan_feature`` note, or a prior
    feature Build including an undone one) but no live Build owns it now.
    ``covered_by`` names the live combined build satisfying a member obligation.
    ``retirement`` records proof that an undone ground patch is superseded.
    """

    id: str
    status: str
    covered_by: str | None = None
    retirement: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class InFlightView:
    """An unfinished (``begun``) entry covering a cell."""

    seq: int
    plan: str
    pass_: str


@dataclass(frozen=True)
class EntryView:
    """One journalled build or undo entry (read-only; for recovery tools and plan listings).

    @param status: ``begun``, ``landed``, ``mismatched`` or ``abandoned`` (rolled back by a recovery tool)
    @param undone: voided by a landed Undo, or abandoned
    @param ts: UTC time of the ``begin`` line
    @param meta: the intent's ``meta`` dict
    """

    seq: int
    kind: str
    plan: str
    pass_: str
    cell: Cell
    cells: tuple[Cell, ...]
    status: str
    undone: bool
    n: int
    owner: str | None
    ts: str
    meta: Mapping[str, Any]
    targets: tuple[int, ...] = ()
    mismatches: int = 0
    finish_seq: int = 0
    schema: int = 1
    modifies: tuple[str, ...] = ()      # earlier owners the build was allowed to overwrite


@dataclass(frozen=True)
class NoteView:
    """An open note: coverage warning, review or issue."""

    kind: str
    ref: str
    body: str


@dataclass(frozen=True)
class CellView:
    """Frozen per-cell state folded from the journal (mirrors the old RegistryStore record).

    @param ground: ``none|ghost|generated``
    @param ghost: whether ghost ground is expected in the world now
    @param features: cell-plan features (``planned`` / ``in-progress`` / ``built``); undo leaves
        ``planned``, dismiss removes
    @param done: ground generated, trees, decor, labels, every planned feature built, no marker, no warnings,
        nothing in flight
    @param left: short human reasons work remains (same wording as ``what_is_left``)
    @param streams: live stream water plans writing in the cell (never cell-plan features)
    """

    cell: Cell
    ground: str = 'none'
    ghost: GhostView = GhostView()
    trees: bool = False
    decor: bool = False
    features: tuple[FeatureState, ...] = ()
    in_flight: tuple[InFlightView, ...] = ()
    marker: bool = False
    hold: str | None = None
    notes: tuple[NoteView, ...] = ()
    done: bool = False
    left: tuple[str, ...] = ()
    labels: bool = False
    streams: tuple[str, ...] = ()


@dataclass(frozen=True)
class DriftItem:
    """One finding of :meth:`CellRegistry.reconcile`.

    @param cell: cell the finding belongs to
    @param kind: one of :data:`DRIFT_KINDS`
    @param seq: highest journal seq involved (0 when none)
    @param count: positions (or cells for ghost kinds) affected
    @param sample: up to 5 ``{"x,y,z": [expected, actual]}``
    @param plans: owner names involved
    @param fixed: re-committed or resolved by ``fix=True``
    @param cells: every cell of the entry (``mismatched`` kinds only: repair needs all of them in scope)
    @param layer: journal pass of the entry (``mismatched`` kinds only: names the re-apply command)
    @param owner: the entry's own cell (``mismatched`` kinds only: a redo runs there)
    @param flowing_water: ``in-flight`` and ``mismatched-undo`` only: flowing-water positions accepted
        where air was written
    @param dirt_grass: dirt/grass swaps accepted in the check for this finding
    @param newer: ``mismatched-undo`` only: plans built again since the undo, which running it again
        would also remove
    @param fluids: ``mismatched`` only: water or lava positions accepted in cleared space
    """

    cell: Cell
    kind: str
    seq: int = 0
    count: int = 0
    sample: Mapping[str, list] = field(default_factory=dict)
    plans: tuple[str, ...] = ()
    fixed: bool = False
    cells: tuple[Cell, ...] = ()
    layer: str = ''
    owner: Cell | None = None
    flowing_water: int = 0
    dirt_grass: int = 0
    newer: tuple[str, ...] = ()
    fluids: int = 0


@dataclass(frozen=True)
class Drift:
    """Result of ``reconcile``: findings plus the mismatched entries upgraded to landed.

    @param upgraded: how many mismatched entries were upgraded
    @param cleared: ``(plan, seq)`` of each upgraded entry (they no longer block preflight)
    @param flowing_water: flowing-water positions accepted in the readback of the upgraded undos
    @param dirt_grass: unique positions accepted as dirt/grass swaps across the reconcile
    @param fluids: water or lava positions accepted in space the upgraded builds cleared
    """

    items: tuple[DriftItem, ...] = ()
    upgraded: int = 0
    cleared: tuple[tuple[str, int], ...] = ()
    flowing_water: int = 0
    dirt_grass: int = 0
    fluids: int = 0

    def __iter__(self) -> Iterator[DriftItem]:
        return iter(self.items)

    def __len__(self) -> int:
        return len(self.items)

    @property
    def clean(self) -> bool:
        """True when nothing is left unfixed."""
        return all(i.fixed for i in self.items)

    def by_kind(self, kind: str) -> tuple[DriftItem, ...]:
        """Findings of one kind."""
        return tuple(i for i in self.items if i.kind == kind)


GhostPlanner = Callable[[Cell, str], 'Mapping[Pos, str] | None']
"""``planner(cell, layer)`` for layer ``ground`` or ``features``: ``{pos: state}`` (empty = nothing to
place), or None when the cell cannot be planned (no data)."""

Apply = Callable[[Writes], None]
"""Caller-supplied writer: puts ``Writes.cells`` into the world (MCP), nothing else."""


# --- internals -----------------------------------------------------------------------------------
def _signature(st: os.stat_result) -> tuple[int, ...]:
    """Cheap journal revision: any write, truncate or replace by any process moves one of these."""
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


class _ReadOnlyMeta(dict):
    """``EntryView.meta``: one object is shared by every caller of a journal revision, so writes fail.

    Still a ``dict`` for ``isinstance``, JSON and ``{**meta}``; copying or pickling gives a plain dict.
    """

    def _refuse(self, *args, **kwargs):
        raise TypeError('journal entry meta is read-only; copy it with dict(meta)')

    __setitem__ = __delitem__ = __ior__ = _refuse
    clear = pop = popitem = setdefault = update = _refuse

    def __reduce__(self):
        return dict, (dict(self),)


@dataclass
class _Entry:
    seq: int
    kind: str                   # build | undo
    plan: str
    pass_: str
    cell: Cell
    cells: tuple[Cell, ...]
    blob: str
    n: int
    modifies: tuple[str, ...] = ()
    strict: bool = False
    masked: bool = False
    strip: bool = False
    targets: tuple[int, ...] = ()
    status: str = 'begun'       # begun | landed | mismatched | abandoned
    finish_seq: int = 0
    mismatches: int = 0
    undone: bool = False
    reopened: tuple[Cell, ...] = ()
    # Cells whose trees/decor this feature invalidates (task 234). None = legacy: all ``cells``.
    layout_cells: tuple[Cell, ...] | None = None
    owner: str | None = None
    ts: str = ''
    meta: dict = field(default_factory=dict)
    signs: tuple = ()
    entities: tuple = ()
    prior: str | None = None    # optional blob of world blocks at begin (undo fallback)
    schema: int = 1


@dataclass(frozen=True)
class _Owner:
    seq: int
    plan: str
    state: str
    ghost: bool
    pass_: str


@dataclass(frozen=True)
class _Prepared:
    record: dict
    writes: Writes
    strict: bool
    prior: Mapping[Pos, str] | None = None
    observed: Mapping[Pos, str | None] | None = None


def _token(tz: int) -> str:
    return f"{'m' if tz < 0 else ''}{abs(tz)}"


def ghost_name(cell: Cell, layer: str) -> str:
    """Owner name of a cell's ghost plan, e.g. ``ghost_48_m44_ground``.

    @param cell: (tx, tz)
    @param layer: ``ground`` (or legacy ``features`` when reading old journal lines)
    @returns: plan name
    """
    return f'ghost_{cell[0]}_{_token(cell[1])}_{layer}'


def announce_ghost_generation(n: int) -> None:
    """One non-interactive stderr notice before ghost ground is generated (never prompts).

    Silent when ``n`` is 0. Timing is the ground-pass figure in ``rules/slow-commands.md``.

    @param n: ghost cells about to be applied
    """
    if n <= 0:
        return
    noun = 'cell' if n == 1 else 'cells'
    print(f'ghosts: generating {n} ghost {noun} (placeholder ground); this will take a while '
          f'(ground passes alone run 25-55 s per cell).', file=sys.stderr, flush=True)


def _encode_runs(cells: Mapping[Pos, str]) -> list[list]:
    """Column run-length form of a plan: sorted ``[x, z, y0, y1, state]`` runs of identical vertical blocks."""
    runs: list[list] = []
    for x, z, y, state in sorted((p[0], p[2], p[1], st) for p, st in cells.items()):
        last = runs[-1] if runs else None
        if last and last[0] == x and last[1] == z and last[3] == y - 1 and last[4] == state:
            last[3] = y
        else:
            runs.append([x, z, y, y, state])
    return runs


def _decode_runs(runs: Iterable[list]) -> dict[Pos, str]:
    out: dict[Pos, str] = {}
    for x, z, y0, y1, state in runs:
        for y in range(y0, y1 + 1):
            out[(x, y, z)] = state
    return out


def _blob_key(cells: Mapping[Pos, str]) -> tuple[str, bytes]:
    body = json.dumps({'rle': _encode_runs(cells)}, separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(body).hexdigest()[:32], body


def _norm_sign(item) -> tuple:
    """Canonical sign attachment: ``(pos, lines, colour, glow)``."""
    pos, lines, colour, glow = item
    return (tuple(pos), list(lines), colour, bool(glow))


def _norm_entity(item) -> tuple:
    """Canonical entity attachment: ``(kind, pos, snbt)``."""
    kind, pos, snbt = item
    return (kind, tuple(pos), snbt)


def _attachments(b: Build) -> tuple[tuple, tuple]:
    """Signs/entities from ``Build`` fields, or from a Plan-like ``payload`` when those are empty.

    @param b: build intent
    @returns: ``(signs, entities)`` as tuples of the shapes :class:`Writes` stores
    """
    signs = tuple(_norm_sign(s) for s in (b.signs or ()))
    entities = tuple(_norm_entity(e) for e in (b.entities or ()))
    payload = b.payload
    if payload is not None and not signs and not entities:
        signs = tuple(_norm_sign(s) for s in (getattr(payload, 'signs', ()) or ()))
        entities = tuple(_norm_entity(e) for e in (getattr(payload, 'entities', ()) or ()))
    return signs, entities


def _signs_json(signs: tuple) -> list:
    """JSON form of sign attachments for a begin line."""
    return [[list(pos), list(lines), colour, bool(glow)] for pos, lines, colour, glow in signs]


def _entities_json(entities: tuple) -> list:
    """JSON form of entity attachments for a begin line."""
    return [[kind, list(pos), snbt] for kind, pos, snbt in entities]


def _signs_from_json(raw: list | None) -> tuple:
    """Parse journalled signs back into Writes shape."""
    if not raw:
        return ()
    return tuple(_norm_sign(item) for item in raw)


def _entities_from_json(raw: list | None) -> tuple:
    """Parse journalled entities back into Writes shape."""
    if not raw:
        return ()
    return tuple(_norm_entity(item) for item in raw)


def _writes_for(e: _Entry, cells: Mapping[Pos, str], *, kind: str | None = None,
                intent: Any = None, seq: int | None = None, full_plan: bool = True) -> Writes:
    """Build a :class:`Writes` for an entry, including journalled attachments.

    Entities are only attached when ``full_plan`` is true so a partial cell repair does not
    re-summon duplicates; signs are always attached (``block_entity_set_nbt`` is idempotent).
    """
    return Writes(
        e.plan, e.pass_, cells, kind or e.kind, intent,
        e.seq if seq is None and e.status == 'begun' else seq,
        e.signs, e.entities if full_plan else ())


class Ticket:
    """A begun entry. Write the blocks, flush, read back, then ``finish(readback)`` exactly once.

    @param registry: owning registry
    @param seq: journal seq of the ``begun`` line
    @param writes: what the caller must write
    """

    def __init__(self, registry: 'CellRegistry', seq: int, writes: Writes, strict: bool,
                 before: Mapping[Pos, str | None] | None = None) -> None:
        self.registry = registry
        self.seq = seq
        self.writes = writes
        self.strict = strict
        self._before = before

    def prewrite(self) -> dict[Pos, str | None]:
        """Return the original begin's observed states without another block read.

        @returns: an independent position/state map, preserving unknown (None); empty for empty builds
        @raises Refused: the ticket has no original observations (undo or resumed entry)
        """
        if self._before is None:
            raise Refused('this ticket has no pre-write snapshot')
        return dict(self._before)

    def finish(self, readback: Mapping[Pos, str | None]) -> Receipt:
        """Compare ``readback`` with the plan and journal ``landed`` / ``mismatched``.

        @param readback: ``{pos: state}`` read from the block store after a flush
        @returns: Receipt
        @raises Mismatch: strict/mask entry with mismatches (entry stays ``begun``)
        @raises Refused: the entry was already finished
        @raises JournalError: the finish line could not be written (entry stays ``begun``)
        """
        return self.registry._finish(self, readback)

    def abandon(self, reason: str = '') -> None:
        """Void a ``begun`` entry whose blocks a recovery tool put back (it owns nothing afterwards).

        @param reason: short text journalled on the finish line
        @raises Refused: the entry was already finished
        @raises JournalError: the finish line could not be written
        """
        self.registry._abandon(self, reason)


# --- the registry --------------------------------------------------------------------------------
SIDES = ((1, 0), (-1, 0), (0, 1), (0, -1))      # the four columns beside a door


class CellRegistry:
    """Journal-backed cell registry.

    @param world_root: world checkout; the journal lives in ``<world_root>/registry/``
    @param blocks: :class:`block_store.BlockStore` used for readback and reconcile
    @param ghosts: optional :data:`GhostPlanner`; without it no ghost Builds are produced
    @param cell_size: cell edge in blocks (default: ``cellmath.cell_size()``)
    @param ring: Chebyshev depth of the ghost frontier (default 2)
    """

    def __init__(self, world_root: Path | str, blocks: BlockStore, ghosts: GhostPlanner | None = None,
                 *, cell_size: int | None = None, ring: int = DEFAULT_RING, build_policy=None) -> None:
        self.root = Path(world_root)
        self.dir = self.root / 'registry'
        self.journal_path = self.dir / 'journal.jsonl'
        self.blob_dir = self.dir / 'blobs'
        self.blocks = blocks
        self.ghosts = ghosts
        self.cell_size = cell_size
        self.ring = ring
        self.build_policy = build_policy
        self._blob_cache: OrderedDict[str, dict[Pos, str]] = OrderedDict()
        # blob key -> (cell size, cells touched, cancelling states); content-addressed, never stale
        self._blob_meta: dict[str, tuple[int, frozenset[Cell], frozenset[str]]] = {}
        self._cancel_memo: dict[str, bool] = {}
        self._reset_state()

    # ---- folding ---------------------------------------------------------------------------
    def _reset_state(self) -> None:
        self._offset = 0
        self._digest = hashlib.sha256()         # of the journal bytes folded so far (up to _offset)
        self._signature: tuple[int, ...] | None = None
        self._torn = 0
        self._seq = 0
        self._entries: dict[int, _Entry] = {}
        self._by_cell: dict[Cell, list[int]] = {}
        self._plans: dict[str, list[int]] = {}
        self._begun: set[int] = set()
        self._notes: list[dict] = []
        self._touch()

    def _touch(self) -> None:
        """Drop derived caches after the folded state changed."""
        self._derived: dict[Cell, CellView] = {}
        self._owner_cache: dict[Cell, dict[Pos, _Owner]] = {}
        self._table_cache: dict[Cell, tuple[dict[Pos, str], dict[Pos, int]]] = {}
        self._note_cache: dict | None = None
        self._planning_revision: dict[frozenset[Cell] | None, str] = {}
        self._entry_views: dict[int, EntryView] = {}
        self._all_entries: tuple[EntryView, ...] | None = None
        self._cell_notes: dict[Cell, list[dict]] | None = None

    def _cell_of(self, pos: Pos) -> Cell:
        return cellmath.cell_of(pos[0], pos[2], self.cell_size)

    def _cells_of(self, positions: Iterable[Pos]) -> set[Cell]:
        size = self.cell_size
        return {cellmath.cell_of(x, z, size) for x, _y, z in positions}

    @staticmethod
    def _feature_ground_plan(positions: Mapping[Pos, str]
                             ) -> tuple[int | None, set[tuple[int, int]]]:
        """Feature ground level and xz footprint from its own plan (task 234).

        Footprint columns are those with a write at the plan's lowest non-air Y. Roof or eaves
        beyond that footprint are harmless fringe when every write in the neighbour column sits
        above that ground level. No fixed horizontal allowance; neighbour terrain is unused.

        @param positions: planned ``{(x, y, z): state}``
        @returns: ``(ground_y, footprint_xz)``; ``ground_y`` is None when there are no solids
        """
        ground_y: int | None = None
        solids: list[Pos] = []
        for pos, state in positions.items():
            if block_id(state) in CANCEL:
                continue
            x, y, z = pos
            solids.append((x, y, z))
            if ground_y is None or y < ground_y:
                ground_y = y
        if ground_y is None:
            return None, set()
        return ground_y, {(x, z) for x, y, z in solids if y == ground_y}

    def _substantive_feature_overlap(self, footprint: set[tuple[int, int]], ground_y: int,
                                     positions: Iterable[Pos]) -> bool:
        """Whether feature writes in a neighbour are footprint / foundation / ground-level.

        A neighbour column is fringe only when it lies outside ``footprint`` and every write
        there sits above ``ground_y`` (the feature's own lowest planned Y).

        @param footprint: feature ground-footprint columns from ``_feature_ground_plan``
        @param ground_y: feature's own lowest non-air planned Y
        @param positions: non-air planned positions that fall in the neighbour cell
        @returns: True when trees/decor on that neighbour must be marked stale
        """
        for x, y, z in positions:
            if (x, z) in footprint:
                return True
            if y <= ground_y:
                return True
        return False

    def feature_home(self, plan: str, positions: Iterable[Pos]) -> Cell | None:
        """Primary cell of a feature build: the cell whose plan holds it (task 752).

        A cell holds a feature through a live ``plan_feature`` note, so the written blocks
        may lie mostly elsewhere. A landed build alone does not count: it lists every cell it
        touched. When several cells hold the plan, the one with most written columns wins
        (ties lowest ``(tx, tz)``), or the lowest holder when none is written. With no holder
        (parent additions, stream water, unplanned features) it is the majority cell of the
        written columns (task 288).

        @param plan: feature plan id
        @param positions: planned ``(x, y, z)`` positions
        @returns: ``(tx, tz)``, or None when nothing holds the plan and nothing is written
        """
        self._sync()
        holders = {c for c, plans in self._note_state()['plan'].items() if plan in plans}
        ranked = cellmath.cells_by_column_count(positions, self.cell_size)
        if not holders:
            return ranked[0] if ranked else None
        return next((c for c in ranked if c in holders), min(holders))

    def _feature_layout_cells(self, primary: Cell,
                              positions: Mapping[Pos, str]) -> tuple[Cell, ...]:
        """Cells whose trees/decor a feature landing invalidates (task 234).

        The primary cell always. Neighbours only when the feature's own ground footprint,
        foundations or ground-level writes enter them — not roof/eaves-only fringe beyond
        that footprint. Classification uses the feature plan alone (not neighbour terrain).

        @param primary: feature home cell
        @param positions: planned ``{(x, y, z): state}``
        @returns: sorted layout cells
        """
        ground_y, footprint = self._feature_ground_plan(positions)
        by_cell: dict[Cell, list[Pos]] = {}
        for pos, state in positions.items():
            if block_id(state) in CANCEL:
                continue
            by_cell.setdefault(self._cell_of(pos), []).append(tuple(pos))
        out: set[Cell] = {primary}
        if ground_y is None:
            return tuple(sorted(out))
        for cell, plist in by_cell.items():
            if cell == primary:
                continue
            if self._substantive_feature_overlap(footprint, ground_y, plist):
                out.add(cell)
        return tuple(sorted(out))

    def _fold(self, d: dict) -> None:
        """Apply one parsed journal line to the folded state (deterministic, no I/O)."""
        try:
            op, seq = d['op'], d['seq']
        except (KeyError, TypeError) as exc:
            raise JournalError(f'journal line without op/seq: {d!r}') from exc
        if seq != self._seq + 1:
            raise JournalError(f'journal seq gap: expected {self._seq + 1}, found {seq}')
        self._seq = seq
        if op == 'begin':
            self._fold_begin(d)
        elif op == 'finish':
            self._fold_finish(d)
        elif op == 'note':
            self._notes.append(d)
            if d['kind'] == 'builder_registration':
                try:
                    entry = self._entries[int(d['ref'])]
                    registration = dict(json.loads(d['body']), seq=seq, ts=d.get('ts', ''))
                except (KeyError, TypeError, ValueError) as exc:
                    raise JournalError(f'invalid builder registration at seq {seq}') from exc
                entry.meta['builder_registration'] = registration
        elif op == 'revive':
            self._fold_revive(d)
        elif op != 'repair':
            raise JournalError(f'unknown journal op {op!r} at seq {seq}')
        self._touch()

    def _fold_begin(self, d: dict) -> None:
        cells = tuple(tuple(c) for c in d['cells'])
        layout_raw = d.get('layout_cells')
        layout_cells = (tuple(tuple(c) for c in layout_raw)
                        if layout_raw is not None else None)
        e = _Entry(
            seq=d['seq'], kind=d['kind'], plan=d['plan'], pass_=d['pass'], cell=tuple(d['cell']),
            cells=cells, blob=d['blob'], n=d['n'], modifies=tuple(d.get('modifies', ())),
            strict=bool(d.get('strict')), masked=bool(d.get('mask')), strip=bool(d.get('strip')),
            targets=tuple(d.get('targets', ())), owner=d.get('owner'), ts=d.get('ts', ''),
            meta=dict(d.get('meta') or {}),
            signs=_signs_from_json(d.get('signs')), entities=_entities_from_json(d.get('entities')),
            prior=d.get('prior'), schema=int(d.get('schema', 1)), layout_cells=layout_cells)
        if e.schema > JOURNAL_SCHEMA:
            raise JournalError(f'journal entry {e.seq} has schema {e.schema}; this tool reads up to {JOURNAL_SCHEMA}')
        if e.kind == 'build' and e.pass_ == 'feature':
            earlier = self._last_landed_feature(e.plan)
            if earlier is not None:
                earlier_layout = self._layout_cells_of(earlier)
                new_layout = self._layout_cells_of(e)
                e.reopened = tuple(sorted(set(earlier_layout) | set(new_layout)))
        self._entries[e.seq] = e
        self._begun.add(e.seq)
        for c in cells:
            self._by_cell.setdefault(c, []).append(e.seq)
        self._plans.setdefault(e.plan, []).append(e.seq)

    @staticmethod
    def _layout_cells_of(e: _Entry) -> tuple[Cell, ...]:
        """Cells whose trees/decor a feature entry invalidates (task 234).

        @param e: feature build entry
        @returns: layout cells; legacy entries without ``layout_cells`` use every touched cell
        """
        if e.layout_cells is not None:
            return e.layout_cells
        return e.cells

    def _fold_finish(self, d: dict) -> None:
        e = self._entries.get(d['ref'])
        if e is None:
            raise JournalError(f'finish for unknown entry {d["ref"]}')
        status = d['status']
        if status not in ('landed', 'mismatched', 'abandoned') or e.status in ('landed', 'abandoned') or (
                e.status == 'mismatched' and status != 'landed'):
            raise JournalError(f'bad finish {e.status} -> {status} for entry {e.seq}')
        e.status, e.finish_seq, e.mismatches = status, d['seq'], int(d.get('mismatches', 0))
        self._begun.discard(e.seq)
        if status == 'abandoned':
            e.undone = True                             # rolled back: owns nothing, counts for nothing
            return
        if e.kind == 'undo' and status == 'landed':
            for t in e.targets:
                if t in self._entries:
                    self._entries[t].undone = True

    def _fold_revive(self, d: dict) -> None:
        """Clear ``undone`` on targets (and cancel the undo) after a recover that restored pre-undo blocks."""
        for t in d.get('targets', ()):
            if t in self._entries:
                self._entries[t].undone = False
        u = d.get('undo')
        if u is not None and u in self._entries:
            self._entries[u].undone = True

    def _latest(self, plan: str) -> _Entry | None:
        for seq in reversed(self._plans.get(plan, ())):
            e = self._entries[seq]
            if not e.undone and e.kind == 'build':
                return e
        return None

    def _last_landed_feature(self, plan: str) -> _Entry | None:
        """Previous feature footprint, including a build undone before its replacement."""
        for seq in reversed(self._plans.get(plan, ())):
            entry = self._entries[seq]
            if entry.kind == 'build' and entry.pass_ == 'feature' and entry.status == 'landed':
                return entry
        return None

    def _sync(self) -> None:
        """Bring the folded state up to date with the journal file, whoever wrote it and however.

        An unchanged :func:`_signature` keeps the folded state and its caches. When it moves, the file
        is read and the bytes already folded are compared by hash: the same means an append, so only
        the new lines are folded (torn tail ignored); anything else (edit in place, truncate,
        replace) refolds from the start.
        """
        try:
            if _signature(os.stat(self.journal_path)) == self._signature:
                return
            with self.journal_path.open('rb') as fh:
                seen = _signature(os.fstat(fh.fileno()))  # before reading: a later write moves it again
                data = fh.read()
        except FileNotFoundError:
            if self._offset or self._seq:
                self._reset_state()
            return
        except OSError as exc:
            raise JournalError(f'cannot read {self.journal_path}: {exc}') from exc
        view = memoryview(data)
        digest = hashlib.sha256(view[:self._offset])
        if len(data) < self._offset or digest.digest() != self._digest.digest():
            self._reset_state()
            digest = hashlib.sha256()
        start, end = self._offset, data.rfind(b'\n') + 1
        try:
            for raw in data[start:end].split(b'\n'):
                if not raw.strip():
                    continue
                try:
                    d = json.loads(raw)
                except ValueError as exc:
                    raise JournalError(f'corrupt journal line after seq {self._seq}: {raw[:80]!r}') from exc
                self._fold(d)
        except Exception:
            self._reset_state()                 # never keep a half-folded state: the next call fails too
            raise
        digest.update(view[start:end])
        self._offset, self._digest = end, digest
        self._torn = len(data) - end
        self._signature = seen

    def _resync(self) -> None:
        """:meth:`_sync` that compares the file content even if the signature looks unchanged.

        Used before block writes are planned: ownership must not rest on file timestamps alone,
        which some filesystems round coarsely enough to hide a same-size edit.
        """
        self._signature = None
        self._sync()

    def _append(self, record: dict) -> int:
        """Append one line durably (flock, drop a torn tail, write, fsync) and fold it.

        @param record: line without ``seq``/``ts``
        @returns: its seq
        @raises JournalError: on any I/O failure (nothing was folded)
        """
        try:
            fresh = not self.journal_path.exists()
            self.dir.mkdir(parents=True, exist_ok=True)
            fd = os.open(self.journal_path, os.O_RDWR | os.O_CREAT, 0o644)
        except OSError as exc:
            raise JournalError(f'cannot open {self.journal_path}: {exc}') from exc
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            self._sync()
            if self._torn:
                os.ftruncate(fd, self._offset)         # an unacknowledged partial line; never durable
                self._torn = 0
            line = dict(record, seq=self._seq + 1, ts=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()))
            payload = (json.dumps(line, sort_keys=True, separators=(',', ':')) + '\n').encode('utf-8')
            os.lseek(fd, 0, os.SEEK_END)
            written = os.write(fd, payload)
            if written != len(payload):
                raise OSError(f'short write {written}/{len(payload)}')
            os.fsync(fd)
            if fresh:
                self._fsync_dir()
            self._offset += len(payload)
            self._digest.update(payload)       # the signature has moved: the next _sync re-verifies
            self._fold(json.loads(payload))
            return line['seq']
        except OSError as exc:
            note = ''
            try:
                os.ftruncate(fd, self._offset)         # undo a line that may be half-durable
            except OSError as rollback:
                note = f'; rollback failed: {rollback}'
            raise JournalError(f'journal write failed: {exc}{note}') from exc
        finally:
            os.close(fd)

    def _fsync_dir(self) -> None:
        fd = os.open(self.dir, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    # ---- plan blobs ------------------------------------------------------------------------
    def _blob_paths(self, key: str) -> list[Path]:
        """Every on-disk spelling of a blob, preferred first (``.json`` is the legacy uncompressed form)."""
        return [self.blob_dir / f'{key}.json{ext}' for ext in ('.zst', '.gz', '')]

    def _store_blob(self, cells: Mapping[Pos, str]) -> str:
        key, body = _blob_key(cells)
        try:
            if any(p.exists() for p in self._blob_paths(key)):
                return key
            self.blob_dir.mkdir(parents=True, exist_ok=True)
            if _zstd is not None:
                path, data = self.blob_dir / f'{key}.json.zst', _zstd.compress(body, level=3)
            else:
                path, data = self.blob_dir / f'{key}.json.gz', gzip.compress(body, 6, mtime=0)
            tmp = path.with_name(f'.{key}.{os.getpid()}.tmp')
            with open(tmp, 'wb') as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            tmp.replace(path)
        except OSError as exc:
            raise JournalError(f'cannot store plan blob {key}: {exc}') from exc
        return key

    def _read_blob_bytes(self, key: str) -> bytes:
        """Decompressed bytes of a blob. Raises ``OSError`` when missing, corrupt, or ``.zst`` on Python < 3.14.

        Portability limit: ``.zst`` blobs (written on 3.14+) are unreadable on older Pythons; the gzip
        fallback is only what older interpreters *write*. Open a registry with the interpreter that wrote it.
        """
        for path in self._blob_paths(key):
            try:
                data = path.read_bytes()
            except FileNotFoundError:
                continue
            try:
                if path.suffix == '.zst':
                    if _zstd is None:
                        raise OSError(f'{path.name} needs Python 3.14+ (compression.zstd)')
                    return _zstd.decompress(data)
                return gzip.decompress(data) if path.suffix == '.gz' else data
            except _DECOMPRESS_ERRORS as exc:
                raise OSError(f'{path.name} is corrupt: {exc}') from exc
        raise FileNotFoundError(f'no blob file for {key}')

    def _blob(self, key: str) -> dict[Pos, str]:
        got = self._blob_cache.get(key)
        if got is not None:
            self._blob_cache.move_to_end(key)
            return got
        try:
            raw = json.loads(self._read_blob_bytes(key))
            if 'rle' in raw and len(raw) == 1:
                got = _decode_runs(raw['rle'])
            else:  # legacy keys are "x,y,z" strings, so they can never be exactly {'rle'}
                got = {tuple(int(v) for v in k.split(',')): s for k, s in raw.items()}
                if any(len(pos) != 3 for pos in got):
                    raise ValueError('legacy blob key is not "x,y,z"')
        except (OSError, ValueError, TypeError, AttributeError, LookupError) as exc:
            raise JournalError(f'plan blob {key} unreadable: {exc}') from exc
        self._blob_cache[key] = got
        while (len(self._blob_cache) > 16
               or sum(map(len, self._blob_cache.values())) > MAX_CACHED_BLOB_BLOCKS):
            self._blob_cache.popitem(last=False)
        return got

    def _blob_columns(self, key: str) -> set[tuple[int, int]]:
        """XZ columns of a blob, read from its vertical runs without expanding them into blocks.

        Expanding every block is most of the cost of :meth:`touched`. A blob already decoded, or one
        in the legacy per-block form, goes through :meth:`_blob`.

        @param key: blob key
        @returns: ``{(x, z), ...}``
        """
        if key not in self._blob_cache:
            try:
                raw = json.loads(self._read_blob_bytes(key))
                if 'rle' in raw and len(raw) == 1:
                    return {(x, z) for x, z, y0, y1, _state in raw['rle'] if y0 <= y1}
            except (OSError, ValueError, TypeError, AttributeError, LookupError) as exc:
                raise JournalError(f'plan blob {key} unreadable: {exc}') from exc
        return {(x, z) for x, _y, z in self._blob(key)}

    # ---- ownership projection (private, rebuilt from the journal) --------------------------
    def _is_cancel(self, state: str) -> bool:
        """Whether a planned state cancels ownership (``CANCEL``), memoised per distinct state."""
        got = self._cancel_memo.get(state)
        if got is None:
            got = self._cancel_memo[state] = block_id(state) in CANCEL
        return got

    def _blob_slice(self, key: str, cell: Cell, size: int) -> tuple[Mapping[Pos, str], list[Pos]]:
        """The part of a blob inside one cell, split into owning writes and cancelling positions.

        Both keep blob order. A blob wholly inside ``cell`` with no cancelling state is returned
        as-is (no copy). Per-blob metadata (cells touched, cancelling states) is small and kept
        for the life of the registry: blob keys are content hashes, so it never goes stale.

        @param key: blob key
        @param cell: cell to slice
        @param size: cell edge in blocks
        @returns: ``(puts, cancels)``; ``puts`` is ``{pos: state}`` without cancelling states
        """
        blob = self._blob(key)
        meta = self._blob_meta.get(key)
        if meta is None:
            cells = {(x // size, z // size) for x, _y, z in blob}
            cancel = frozenset(s for s in set(blob.values()) if self._is_cancel(s))
            meta = self._blob_meta[key] = (size, frozenset(cells), cancel)
        msize, cells, cancel = meta
        if msize != size:                               # only if cell_size changed mid-run
            del self._blob_meta[key]
            return self._blob_slice(key, cell, size)
        if cell not in cells:
            return {}, []
        if len(cells) == 1:
            items = blob.items()
        else:
            x0, z0 = cell[0] * size, cell[1] * size
            x1, z1 = x0 + size, z0 + size
            items = [(p, s) for p, s in blob.items() if x0 <= p[0] < x1 and z0 <= p[2] < z1]
        if not cancel:
            return (blob if len(cells) == 1 else dict(items)), []
        return ({p: s for p, s in items if s not in cancel},
                [p for p, s in items if s in cancel])

    def _cell_table(self, cell: Cell, *, exclude: frozenset[str] = frozenset(),
                    skip: frozenset[int] = frozenset()) -> tuple[dict[Pos, str], dict[Pos, int]]:
        """Ownership of one cell as plain dicts, folded from the journal (task 343).

        Later builds win per position; a cancelling state (``CANCEL``) drops the owner; undone,
        begun, skipped and excluded builds own nothing. A landed real ground plan in its own
        cell drops ghost-ground owners above the real top in each column it wrote (ghost
        substrate below that top, and ghost columns it did not write, stay). Bulk dict updates
        over per-blob cell slices replace the old per-position ``_Owner`` replay.

        @param cell: (tx, tz)
        @param exclude: plan names that own nothing
        @param skip: entry seqs that own nothing
        @returns: ``(states, seqs)``: ``{pos: state}`` and ``{pos: owning seq}``, same keys and order
        """
        cacheable = not exclude and not skip
        if cacheable and cell in self._table_cache:
            return self._table_cache[cell]
        size = self.cell_size if self.cell_size is not None else cellmath.cell_size()
        states: dict[Pos, str] = {}
        seqs: dict[Pos, int] = {}
        ghost_ground: set[int] = set()
        for seq in self._by_cell.get(cell, ()):
            e = self._entries[seq]
            if e.kind != 'build' or e.undone or e.status == 'begun' or seq in skip or e.plan in exclude:
                continue
            puts, cancels = self._blob_slice(e.blob, cell, size)
            # Positions are unique within a blob, so cancels and puts are disjoint: applying
            # them as two bulk steps matches the old per-position replay, order included.
            for p in cancels:
                if states.pop(p, None) is not None:
                    del seqs[p]
            if not puts:
                continue
            states.update(puts)
            seqs.update(dict.fromkeys(puts, seq))
            if e.pass_ == 'ghost-ground':
                ghost_ground.add(seq)
            # Real ground supersedes ghost only in columns it wrote: drop ghost above that
            # column's real top (exact positions already lost via later-wins). Keep ghost
            # substrate below the top and every ghost column the ground plan did not cover.
            if e.pass_ == 'ground' and e.status == 'landed' and e.cell == cell and ghost_ground:
                tops: dict[tuple[int, int], int] = {}   # (x, z) -> max Y written by this ground plan
                for x, y, z in puts:
                    if y > tops.get((x, z), -10 ** 9):
                        tops[(x, z)] = y
                no_top = float('inf')
                for p in [p for p, s in seqs.items()
                          if s in ghost_ground and p[1] > tops.get((p[0], p[2]), no_top)]:
                    del states[p], seqs[p]
        if cacheable:
            # Ownership is reconstructed independently per cell; retain only the latest.
            self._table_cache.clear()
            self._table_cache[cell] = (states, seqs)
        return states, seqs

    def _owner(self, seq: int, state: str) -> _Owner:
        e = self._entries[seq]
        return _Owner(seq, e.plan, state, e.pass_ in GHOST_PASSES, e.pass_)

    def _cell_owners(self, cell: Cell, *, exclude: frozenset[str] = frozenset(),
                     skip: frozenset[int] = frozenset()) -> dict[Pos, _Owner]:
        cacheable = not exclude and not skip
        if cacheable and cell in self._owner_cache:
            return self._owner_cache[cell]
        states, seqs = self._cell_table(cell, exclude=exclude, skip=skip)
        made: dict[tuple[int, str], _Owner] = {}
        owners: dict[Pos, _Owner] = {}
        for p, s in states.items():
            k = (seqs[p], s)
            o = made.get(k)
            if o is None:
                o = made[k] = self._owner(*k)
            owners[p] = o
        if cacheable:
            self._owner_cache.clear()
            self._owner_cache[cell] = owners
        return owners

    def _owners_in(self, positions: Iterable[Pos], *, exclude: frozenset[str] = frozenset(),
                   skip: frozenset[int] = frozenset(),
                   exclude_by_column: Mapping[tuple[int, int], frozenset[str]] | None = None) -> dict[Pos, _Owner]:
        size = self.cell_size if self.cell_size is not None else cellmath.cell_size()
        no_scope = frozenset()
        by_cell: dict[tuple[Cell, frozenset[str]], list[Pos]] = {}
        for p in positions:
            x, _, z = p
            scoped = exclude_by_column.get((x, z), no_scope) if exclude_by_column else no_scope
            by_cell.setdefault(((x // size, z // size), scoped), []).append(p)
        out: dict[Pos, _Owner] = {}
        for (cell, scoped), plist in by_cell.items():
            states, seqs = self._cell_table(cell, exclude=exclude | scoped if scoped else exclude, skip=skip)
            for p in plist:
                s = states.get(p)
                if s is not None:
                    out[p] = self._owner(seqs[p], s)
        return out

    def owned(self, within: Iterable[Pos], exclude: Iterable[str] = (), *,
              real_only: bool = False,
              exclude_by_column: Mapping[tuple[int, int], frozenset[str]] | None = None) -> dict[Pos, tuple[str, str]]:
        """Current owners of positions, like the old ``built_cells(exclude, within)``.

        @param within: positions to look up
        @param exclude: plan names to ignore (their blocks show earlier owners)
        @param real_only: drop ghost owners (they yield and never clash)
        @param exclude_by_column: additional plan names to ignore in a given (x, z) column
        @returns: ``{pos: (plan, state)}`` for owned positions (ghost owners included unless ``real_only``)
        """
        self._sync()
        got = self._owners_in(within, exclude=frozenset(exclude), exclude_by_column=exclude_by_column)
        return {p: (o.plan, o.state) for p, o in got.items() if not (real_only and o.ghost)}

    def owned_with_pass(self, within: Iterable[Pos], exclude: Iterable[str] = (), *,
                        real_only: bool = False) -> dict[Pos, tuple[str, str, str]]:
        """Ownership as in ``owned``, with the pass of each exact owning entry.

        @param within: positions to look up
        @param exclude: plan names to ignore (their blocks show earlier owners)
        @param real_only: drop ghost owners (they yield and never clash)
        @returns: ``{pos: (plan, state, pass)}`` for owned positions
        """
        self._sync()
        got = self._owners_in(within, exclude=frozenset(exclude))
        return {p: (o.plan, o.state, o.pass_) for p, o in got.items() if not (real_only and o.ghost)}

    def owners(self, cells: Iterable[Cell], exclude: Iterable[str] = (), *,
               real_only: bool = False, landed_features_only: bool = False) -> dict[Pos, tuple[str, str]]:
        """Every owned position inside whole cells (the old full ``built_cells()`` merge, per cell).

        @param cells: cells to scan
        @param exclude: plan names to ignore
        @param real_only: drop ghost owners
        @param landed_features_only: keep only current owners whose exact build entry is a
            landed feature. Applied after replay: clears and superseding entries still hide
            earlier owners, even when their own entries do not pass this query filter.
        @returns: ``{pos: (plan, state)}``
        """
        self._sync()
        ex = frozenset(exclude)
        out: dict[Pos, tuple[str, str]] = {}
        for cell in {tuple(c) for c in cells}:
            states, seqs = self._cell_table(cell, exclude=ex)
            plan_of = {seq: self._entries[seq].plan for seq in set(seqs.values())}
            if landed_features_only:
                eligible = {seq for seq in plan_of if self._entries[seq].pass_ == 'feature'
                            and self._entries[seq].status == 'landed'}
                out.update({p: (plan_of[seqs[p]], s) for p, s in states.items() if seqs[p] in eligible})
            elif real_only:
                ghost = {seq for seq in plan_of if self._entries[seq].pass_ in GHOST_PASSES}
                out.update({p: (plan_of[seqs[p]], s) for p, s in states.items() if seqs[p] not in ghost})
            else:
                out.update({p: (plan_of[seqs[p]], s) for p, s in states.items()})
        return out

    def owner_states(self, cells: Iterable[Cell], exclude: Iterable[str] = (), *,
                     real_only: bool = False) -> dict[Pos, str]:
        """Owned block state per position inside whole cells: ``owners`` without the plan names.

        Same positions, states and order as ``{p: s for p, (_plan, s) in owners(...).items()}``,
        without building a tuple per position (task 343: neighbour lookups span millions).

        @param cells: cells to scan
        @param exclude: plan names to ignore
        @param real_only: drop ghost owners
        @returns: ``{pos: state}``
        """
        self._sync()
        ex = frozenset(exclude)
        out: dict[Pos, str] = {}
        for cell in {tuple(c) for c in cells}:
            states, seqs = self._cell_table(cell, exclude=ex)
            if real_only:
                ghost = {seq for seq in set(seqs.values()) if self._entries[seq].pass_ in GHOST_PASSES}
                if ghost:
                    out.update({p: s for p, s in states.items() if seqs[p] not in ghost})
                    continue
            out.update(states)
        return out

    def recorded(self, plan: str) -> dict[Pos, str] | None:
        """The recorded plan of the latest live (not undone) build entry of ``plan`` (the old ``*-cells.json``).

        @param plan: plan name
        @returns: ``{pos: state}`` copy, or None when the journal has no such build
        """
        self._sync()
        e = self._latest(plan)
        return None if e is None else dict(self._blob(e.blob))

    def cells_at(self, seq: int) -> dict[Pos, str] | None:
        """Plan cells stored on journal entry ``seq`` (build or undo blob).

        @param seq: begin-line seq of the entry
        @returns: ``{pos: state}`` copy, or None when there is no blob-bearing entry at ``seq``
        """
        self._sync()
        e = self._entries.get(int(seq))
        if e is None or not e.blob:
            return None
        return dict(self._blob(e.blob))

    def touched(self, passes: Iterable[str] = REAL_PASSES) -> dict[str, set[tuple[int, int]]]:
        """XZ columns of each plan's latest live build entry (the old ``touched_by_build``).

        @param passes: passes to include (default: Elements / ``REAL_PASSES``)
        @returns: ``{plan: {(x, z), ...}}``
        """
        self._sync()
        want = frozenset(passes)
        out: dict[str, set[tuple[int, int]]] = {}
        for plan in self._plans:
            e = self._latest(plan)
            if e is not None and e.pass_ in want:
                out[plan] = self._blob_columns(e.blob)
        return out

    def entries(self, cells: Iterable[Cell] | None = None, plan: str | None = None) -> tuple[EntryView, ...]:
        """Journalled build/undo entries in seq order (read-only; shared until the journal changes).

        @param cells: only entries touching one of these cells
        @param plan: only entries of this plan name
        @returns: EntryView tuple
        """
        self._sync()
        if cells is None and plan is None:
            if self._all_entries is None:
                self._all_entries = tuple(map(self._entry_view, self._entries))  # folded in seq order
            return self._all_entries
        scope = None if cells is None else {tuple(c) for c in cells}
        if plan is None:
            seqs = sorted({seq for c in scope for seq in self._by_cell.get(c, ())})
        else:
            seqs = self._plans.get(plan, ())
            if scope is not None:
                seqs = [seq for seq in seqs if scope & set(self._entries[seq].cells)]
        return tuple(map(self._entry_view, seqs))

    def _entry_view(self, seq: int) -> EntryView:
        got = self._entry_views.get(seq)
        if got is None:
            e = self._entries[seq]
            got = self._entry_views[seq] = EntryView(
                e.seq, e.kind, e.plan, e.pass_, e.cell, e.cells, e.status, e.undone, e.n, e.owner, e.ts,
                _ReadOnlyMeta(e.meta), e.targets, e.mismatches, e.finish_seq, e.schema, tuple(e.modifies))
        return got

    def _standing_blocks(self, plan: str, before: int | None = None) -> dict[Pos, str] | None:
        """The planned blocks of one feature as it stood, later entries over earlier ones.

        @param before: journal seq: entries begun before it and not undone before it; None = now
        @returns: ``{pos: state}`` with cancelling states; empty when absent; None when an entry
            standing then is unfinished or mismatched, so the blocks are not known
        """
        if before is None:
            gone = {seq for seq in self._plans.get(plan, ()) if self._entries[seq].undone}
        else:
            gone = {target for e in self._entries.values()
                    if e.kind == 'undo' and e.status == 'landed' and e.seq < before for target in e.targets}
        blocks: dict[Pos, str] = {}
        for seq in self._plans.get(plan, ()):
            e = self._entries[seq]
            if (e.kind != 'build' or e.pass_ != 'feature' or e.status == 'abandoned' or seq in gone
                    or (before is not None and seq >= before)):
                continue
            if e.status != 'landed':
                return None
            blocks.update(self._blob(e.blob))
        return blocks

    def _footing(self, blocks: Mapping[Pos, str], bounds: tuple[int, int, int, int]) -> tuple:
        """What the layers around a feature meet: column bases, doors with sills, and step treads."""
        from entrance_approach import door_step_treads
        x0, z0, x1, z1 = bounds
        solid = {pos: state for pos, state in blocks.items() if not self._is_cancel(state)}
        base: dict[tuple[int, int], int] = {}
        doors = {}
        for (x, y, z), state in solid.items():
            if not (x0 <= x <= x1 and z0 <= z <= z1):
                continue
            base[x, z] = min(y, base.get((x, z), y))
            if block_id(state).endswith('_door') and 'half=lower' in state:
                facing = state.split('facing=')[-1].split(',')[0].rstrip(']')
                sills = tuple(block_id(solid.get((x + dx, y - 1, z + dz), 'air')).split(':')[-1]
                              for dx, dz in SIDES)
                doors[x, y, z] = (facing, sills)
        treads = {q: tops for q, tops in door_step_treads(solid).items()
                  if x0 <= q[0] <= x1 and z0 <= q[1] <= z1}
        return base, doors, treads

    def feature_unchanged(self, plan: str, cell: Cell, layer_seq: int, since: int | None = None) -> bool:
        """Whether a layer still meets the feature it was built around (task 775).

        Compares the feature standing at ``since`` with the one standing now, within the cell and
        its 2-block margin: the same columns with the same lowest block, the same doors, sills and
        step treads, every block or clear written then still written as a block or a clear, and no
        block the layer placed written over or removed. A feature absent at either end, unfinished
        or mismatched counts as changed.

        @param layer_seq: the ground, trees or decor entry
        @param since: compare from this journal seq; default ``layer_seq``
        @returns: True when the layer needs no redo on this feature's account
        """
        self._sync()
        cell = tuple(cell)
        layer = self._entries[layer_seq]
        then = self._standing_blocks(plan, before=layer_seq if since is None else since)
        now = self._standing_blocks(plan)
        if not then or not now:
            return False
        bounds = cellmath.bounds(cell, 2, size=self.cell_size)
        x0, z0, x1, z1 = bounds
        # A write the rebuild dropped leaves what the undo restored: a hole, or a blocked door.
        if not all((x, y, z) in now and self._is_cancel(now[x, y, z]) == self._is_cancel(state)
                   for (x, y, z), state in then.items() if x0 <= x <= x1 and z0 <= z <= z1):
            return False
        footing = self._footing(now, bounds)
        if self._footing(then, bounds) != footing:
            return False
        # Ground keeps doorway sills (task 666), so a rebuild restoring one it paved does no damage.
        sills = ({(x + dx, y - 1, z + dz) for (x, y, z), (_facing, beside) in footing[1].items()
                  for (dx, dz), block in zip(SIDES, beside) if block == 'smooth_stone'}
                 if layer.pass_ == 'ground' else set())
        placed: dict[Pos, str] = {}
        for seq in self._plans.get(layer.plan, ()):
            e = self._entries[seq]
            if e.kind == 'build' and e.cell == layer.cell and e.status == 'landed' and not e.undone:
                placed.update(self._blob(e.blob))
        return all(pos in now and same_state(placed[pos], now[pos])
                   for pos in placed.keys() & (then.keys() | now.keys()) - sills)

    def _layer_columns(self, layer: _Entry) -> set[tuple[int, int]]:
        """Columns holding a layer's blocks: every standing entry, as one applied over another leaves them."""
        return {(x, z) for seq in self._plans.get(layer.plan, ())
                if (e := self._entries[seq]).kind == 'build' and e.cell == layer.cell
                and e.status == 'landed' and not e.undone
                for x, _y, z in self._blob(e.blob)}

    def feature_only_clips(self, plan: str, cell: Cell, layer_seq: int) -> bool:
        """Whether a feature only ever reached a cell as a fringe, clear of a layer (task 796).

        True when no entry of the feature has the cell among its layout cells, none is unfinished,
        and none writes a column holding the layer's blocks.

        @param plan: feature plan id
        @param layer_seq: the trees or decor entry
        @returns: False when the feature has no entry, so nothing shows it is a fringe
        """
        self._sync()
        cell = tuple(cell)
        entries = [e for seq in self._plans.get(plan, ())
                   if (e := self._entries[seq]).kind == 'build' and e.pass_ == 'feature'
                   and e.status != 'abandoned']
        if not entries or any(cell in set(self._layout_cells_of(e)) | set(e.reopened)
                              or (e.status != 'landed' and not e.undone) for e in entries):
            return False
        columns = self._layer_columns(self._entries[layer_seq])
        return not any((x, z) in columns for e in entries for x, _y, z in self._blob(e.blob))

    def layer_changes(self, cell: Cell, layer_seq: int, since: int) -> list[dict]:
        """Durable layout changes since a layer stamp, including footprint overlap.

        A ground build counts when the surface standing after it differs in height from the one
        standing at ``since`` (task 781): later entries over earlier ones, undone entries gone, so
        a column a rewrite leaves out keeps its blocks. ``overlap_columns`` of a ground change
        counts the changed columns that hold layer blocks. Equal-height rewrites preserve
        completion. Feature roof-only fringes keep their existing exemption.
        A feature change marked ``unchanged`` met :meth:`feature_unchanged` (task 775).
        """
        self._sync()
        layer = self._entries[layer_seq]
        layer_blocks = None
        columns = None
        changes = []
        previous_ground = before = occupied = None
        grounds, undone_at = [], {}
        for seq in self._by_cell.get(cell, ()):
            e = self._entries[seq]
            if e.kind == 'undo' and e.status == 'landed' and not e.undone:
                undone_at.update(dict.fromkeys(e.targets, e.finish_seq))
            elif e.kind == 'build' and e.pass_ == 'ground' and e.status == 'landed' and e.cell == cell:
                grounds.append(e)

        def tops(standing):
            blocks = {}
            for entry in standing:
                blocks.update(self._blob(entry.blob))
            result = {}
            for (x, y, z), state in blocks.items():
                if not self._is_cancel(state):
                    result[x, z] = max(y, result.get((x, z), y))
            return result

        def surface(at):
            return tops([g for g in grounds
                         if g.finish_seq <= at and undone_at.get(g.seq, at + 1) > at])

        def layer_columns():
            nonlocal layer_blocks, columns
            if layer_blocks is None:
                layer_blocks = self._blob(layer.blob)
                columns = {(x, z) for x, _y, z in layer_blocks}
            return columns

        entries = sorted((self._entries[seq] for seq in self._by_cell.get(cell, ())
                          if (e := self._entries[seq]).kind == 'build' and e.status == 'landed'
                          and (not e.undone or e.pass_ == 'ground')),
                         key=lambda e: e.finish_seq)
        for e in entries:
            if e.pass_ == 'ground' and e.cell == cell:
                if e.finish_seq > since and previous_ground is not None:
                    if before is None:
                        # No ground stood at the stamp: the last one built is all there is to compare.
                        before = surface(since) or tops([previous_ground])
                    now = surface(e.finish_seq)
                    changed = {c for c in before.keys() | now.keys() if before.get(c) != now.get(c)}
                    if changed:
                        if occupied is None:
                            occupied = self._layer_columns(layer)
                        under = sorted(changed & occupied)
                        clear = '' if under else f' in {len(changed)} columns clear of this layer'
                        changes.append({'kind': 'ground', 'cause': f'ground {e.plan} changed heights{clear}',
                                        'seq': e.seq, 'finish_seq': e.finish_seq,
                                        'changed_columns': len(changed), 'overlap_columns': len(under),
                                        'overlap_sample': under[:8]})
                previous_ground = e
                continue
            if e.finish_seq <= since:
                continue
            if is_stream_water(e):
                continue
            if e.pass_ == 'feature' and cell in set(self._layout_cells_of(e)) | set(e.reopened):
                cause = f'feature {e.plan} new/rebuilt; may have overwritten layer blocks'
            elif e.pass_ == 'trees' and e.cell == cell and layer.pass_ == 'decor':
                cause = f'trees {e.plan} regenerated; may have overwritten decor blocks'
            else:
                continue
            layer_columns()
            blocks = self._blob(e.blob)
            overlap = sorted(columns & {(x, z) for x, _y, z in blocks})
            overwritten = sorted(p for p in blocks.keys() & layer_blocks.keys()
                                 if blocks[p] != layer_blocks[p])
            # Begun before the stamp and landed after it: not what the layer was built around.
            same = (e.pass_ == 'feature' and e.seq > since
                    and self.feature_unchanged(e.plan, cell, layer_seq, since))
            changes.append({'kind': e.pass_, 'cause': cause, 'plan': e.plan, 'unchanged': same,
                            'seq': e.seq, 'finish_seq': e.finish_seq,
                            'overlap_columns': len(overlap), 'overlap_sample': overlap[:8],
                            'overwritten_blocks': len(overwritten), 'overwritten_sample': overwritten[:8]})
        return changes

    def planning_revision(self, cells: Iterable[Cell] | None = None) -> str:
        """Identity of durable geometry and planning assumptions for an unexecuted plan.

        This is separate from completion: a ground redo changes future planning
        inputs without invalidating already landed trees/decor. Begun, mismatched
        and abandoned attempts, markers and validation/review notes are excluded.

        When ``cells`` is set, only landings and plan/dismissal/coverage notes that
        touch those cells count (task 232): unrelated neighbouring prepare work does
        not invalidate a plan that does not depend on them. Pass every cell a
        cross-cell plan touches so genuine neighbour geometry still counts.

        @param cells: optional iterable of ``(tx, tz)``; ``None`` keeps the whole-world hash
        @returns: hex digest of the scoped planning inputs
        """
        self._sync()
        key: frozenset[Cell] | None = None if cells is None else frozenset(tuple(c) for c in cells)
        cached = self._planning_revision.get(key)
        if cached is not None:
            return cached
        geometry = [(e.seq, e.finish_seq, e.kind, e.plan, e.pass_, e.blob, e.cells,
                     e.undone, e.targets) for e in self._entries.values()
                    if e.status == 'landed' and e.pass_ in REAL_PASSES + GHOST_PASSES
                    and (key is None or key & set(e.cells))]
        assumptions = [n for n in self._notes
                       if n['kind'] in ('plan_feature', 'plan_feature-dismiss', 'clip_coverage-dismiss',
                                        'coverage', 'coverage-dismiss')
                       and (key is None or tuple(n['cell']) in key)]
        body = json.dumps([geometry, assumptions], sort_keys=True, separators=(',', ':')).encode()
        digest = hashlib.sha256(body).hexdigest()
        self._planning_revision[key] = digest
        return digest

    def ticket(self, seq: int) -> 'Ticket':
        """Re-open the ticket of a ``begun`` entry (recovery: read back, then ``finish`` or ``abandon``).

        @param seq: journal seq of the begun entry
        @returns: Ticket whose ``writes`` is the recorded plan
        @raises Refused: no such begun entry
        """
        self._sync()
        e = self._entries.get(seq)
        if e is None or e.status != 'begun':
            raise Refused(f'entry {seq} is not in flight')
        return Ticket(self, seq, _writes_for(e, self._blob(e.blob), seq=seq), e.strict or e.masked)

    # ---- views -----------------------------------------------------------------------------
    def _note_state(self) -> dict:
        if self._note_cache is not None:
            return self._note_cache
        st: dict = {
            'marker': None, 'holds': {}, 'warn': {}, 'open': {}, 'cells': set(),
            'plan': {}, 'plan_dismissed': {}, 'clip_dismissed': set(), 'approved': {},
            'ground_override': {},
        }
        for n in self._notes:
            cell, kind, ref, body = tuple(n['cell']), n['kind'], n.get('ref', ''), n.get('body', '')
            if kind not in ('stream_dismiss', 'stream_restore'):    # declining a stream opens no cell (#739)
                st['cells'].add(cell)
            if kind == 'marker':
                if body == 'up':
                    st['marker'] = cell
                elif st['marker'] == cell:
                    st['marker'] = None
            elif kind == 'hold':
                if body:
                    st['holds'][cell] = body
                else:
                    st['holds'].pop(cell, None)
            elif kind == 'coverage':
                st['warn'].setdefault(cell, {}).setdefault(ref, body)
            elif kind == 'coverage-dismiss':
                st['warn'].get(cell, {}).pop(ref, None)
            elif kind == 'clip_coverage-dismiss':
                st['clip_dismissed'].add(cell)
            elif kind == 'ground_order-override':       # latest note replaces: it names the features it covers
                st['ground_override'][cell] = (frozenset(x.strip() for x in ref.split(',') if x.strip()), body, n['seq'])
            elif kind == 'approval':              # latest approval replaces: it names the layers now covered
                st['approved'][cell] = frozenset(x for x in body.split(',') if x)
            elif kind == 'plan_feature':
                st['plan'].setdefault(cell, {})[ref] = body
                st['plan_dismissed'].get(cell, {}).pop(ref, None)
            elif kind == 'plan_feature-dismiss':
                st['plan'].get(cell, {}).pop(ref, None)
                st['plan_dismissed'].setdefault(cell, {})[ref] = body
            elif kind in ('review', 'issue'):
                st['open'].setdefault(cell, {})[ref or f'#{n["seq"]}'] = NoteView(kind, ref, body)
            elif kind == 'close':
                st['open'].get(cell, {}).pop(ref, None)
        self._note_cache = st
        return st

    def _derive(self, cell: Cell) -> CellView:
        got = self._derived.get(cell)
        if got is not None:
            return got
        real = ghost_ground = trees = decor = labels = False
        landed: list[_Entry] = []
        flight: list[InFlightView] = []
        for seq in self._by_cell.get(cell, ()):
            e = self._entries[seq]
            if e.status == 'begun':
                flight.append(InFlightView(e.seq, e.plan, e.pass_))
            if e.kind == 'build' and not e.undone and e.status == 'landed' and not is_stream_water(e):
                landed.append(e)
        # A standing layer stays built whatever lands, fails or is undone around it (task 798);
        # readiness says what changed. Only its own undo takes the flag away.
        for e in sorted(landed, key=lambda e: e.finish_seq):
            mine = e.cell == cell
            if e.pass_ == 'ground' and mine:
                real, ghost_ground = True, False
            elif e.pass_ == 'trees' and mine:
                trees = True
            elif e.pass_ == 'decor' and mine:
                decor = True
            elif e.pass_ == 'labels' and mine:
                labels = True
            elif e.pass_ == 'ghost-ground' and mine:
                ghost_ground = not real
            # ghost-features journal lines (legacy) do not affect ground/ghost views
        ns = self._note_state()
        live: dict[str, str] = {}
        ever: set[str] = set()
        streams: set[str] = set()
        for seq in self._by_cell.get(cell, ()):
            e = self._entries[seq]
            if e.kind != 'build' or e.pass_ != 'feature' or cell not in e.cells:
                continue
            if e.status == 'abandoned':
                continue
            if is_stream_water(e):
                if not e.undone:
                    streams.add(e.plan)
                continue
            ever.add(e.plan)
        for plan in ever:
            e = self._latest(plan)
            if e is not None and e.pass_ == 'feature' and cell in e.cells:
                live[plan] = 'built' if e.status == 'landed' else 'in-progress'
        dismissed = set(ns['plan_dismissed'].get(cell, ()))
        planned_notes = set(ns['plan'].get(cell, ()))
        ids = (ever | planned_notes | set(live)) - dismissed
        # A live Build still shows even if earlier dismissed (dismiss clears the
        # obligation only once the build is gone).
        ids |= set(live)
        from plan_lifecycle import covered_features, retirement_candidates
        covered = {}
        unresolved = ids - live.keys()
        for plan, status in live.items():
            if not unresolved or status != 'built':
                continue
            entry = self._latest(plan)
            claims = entry.meta.get('covered_features')
            if claims is None:  # Existing combined builds need no journal migration.
                claims = covered_features(self, plan, entry.cells, meta=entry.meta, before_seq=entry.finish_seq)
            for fid in claims.get(f'{cell[0]},{cell[1]}', ()):
                # A new preparation note after the landing asks for new work.
                latest_note = max((n['seq'] for n in self._notes_in(cell)
                                   if n['kind'] == 'plan_feature' and n['ref'] == fid), default=0)
                if fid in ids and fid not in live and latest_note < entry.finish_seq:
                    covered[fid] = plan
        retired = retirement_candidates(self, cell) if ids - live.keys() - covered.keys() else {}
        feats = [FeatureState(fid, live.get(fid, 'built' if fid in covered else
                                           'retired-candidate' if fid in retired else 'planned'),
                              covered.get(fid), retired.get(fid)) for fid in ids]
        ground = 'generated' if real else ('ghost' if ghost_ground else 'none')
        warns = ns['warn'].get(cell, {})
        notes = tuple(NoteView('coverage', k, v) for k, v in warns.items()) + tuple(
            ns['open'].get(cell, {}).values())
        marker = ns['marker'] == cell
        hold = ns['holds'].get(cell)
        feats.sort(key=lambda f: f.id)
        left = []
        if ground != 'generated':
            left.append(f'ground={ground}')
        left += [f'feature {f.id}={f.status}' for f in feats if f.status != 'built']
        if ground == 'generated' and not trees:
            left.append('trees')
        if ground == 'generated' and not decor:
            left.append('decor')
        if ground == 'generated' and not labels:
            left.append('labels')
        if marker:
            left.append('marker up')
        left += [f'coverage warning {k}' for k in warns]
        # Historical journal issue/close notes are kept in ``notes`` but do not
        # block DONE (#121); snags live in registry/issues.json (closed: issues-closed.json) via scripts/issues.py.
        if hold:
            left.append(f'hold: {hold}')
        left += [f'in-flight: {f.plan}' for f in flight]
        done = (ground == 'generated' and trees and decor and labels and not marker and not warns
                and all(f.status == 'built' for f in feats) and not flight)
        view = CellView(cell, ground, GhostView(ghost_ground), trees, decor, tuple(feats),
                        tuple(flight), marker, hold, notes, done, tuple(left), labels,
                        tuple(sorted(streams)))
        self._derived[cell] = view
        return view

    def _known_cells(self) -> list[Cell]:
        return sorted(set(self._by_cell) | self._note_state()['cells'])

    def view(self, cells: Iterable[Cell] | None = None) -> dict[Cell, CellView]:
        """Frozen per-cell views folded from the journal.

        @param cells: cells wanted (each gets a view, empty by default); None = every cell the journal mentions
        @returns: ``{cell: CellView}``
        """
        self._sync()
        wanted = self._known_cells() if cells is None else [tuple(c) for c in cells]
        return {c: self._derive(c) for c in wanted}

    def cell(self, cell: Cell) -> CellView:
        """One cell's view (empty defaults when the journal never mentions it).

        @param cell: (tx, tz)
        @returns: CellView
        """
        return self.view([cell])[tuple(cell)]

    def marker_cell(self) -> Cell | None:
        """The cell with the marker up, or None."""
        self._sync()
        return self._note_state()['marker']

    def seeds(self) -> list[Cell]:
        """Cells with any Element started (generated ground, trees, decor, or a begun feature).

        Planned-only cell-plan notes do not seed the frontier (#128).
        """
        self._sync()
        out = []
        for c in self._known_cells():
            v = self._derive(c)
            started = any(f.status != 'planned' for f in v.features)
            if v.ground == 'generated' or v.trees or v.decor or started or v.streams:
                out.append(c)
        return out

    def frontier(self, ring: int | None = None) -> frozenset[Cell]:
        """Seeds plus every cell within Chebyshev ``ring`` of a seed (default ring 2).

        @param ring: depth override
        @returns: frontier cells
        """
        depth = self.ring if ring is None else ring
        if depth < 0:
            raise Refused(f'ring must be >= 0, got {depth}')
        out: set[Cell] = set()
        for s in self.seeds():
            out.add(s)
            for r in range(1, depth + 1):
                out.update(cellmath.ring_cells(r, home=s))
        return frozenset(out)

    # ---- writing: prepare / begin / finish -------------------------------------------------
    def _prepare(self, intent: Build | Undo) -> _Prepared:
        if isinstance(intent, Build):
            return self._prepare_build(intent)
        if isinstance(intent, Undo):
            return self._prepare_undo(intent)
        raise Refused(f'unknown intent {type(intent).__name__}')

    def _check_flight(self, cells: Iterable[Cell]) -> None:
        cells = set(cells)
        hits = {s for s in self._begun if cells & set(self._entries[s].cells)}
        if hits:
            raise InFlight({c for s in hits for c in self._entries[s].cells if c in cells}, hits)

    def _feature_dependents(self, names):
        """Live feature additions that must be undone before their prerequisites."""
        return [e for e in self._entries.values() if e.kind == 'build' and not e.undone
                and set(e.meta.get('requires_features', ())) & set(names)]

    def _prepare_build(self, b: Build) -> _Prepared:
        self._resync()
        if b.pass_ not in PASSES:
            raise Refused(f'unknown pass {b.pass_!r}; want one of {list(PASSES)}')
        if not b.plan:
            raise Refused('plan name is required')
        positions = {tuple(p): s for p, s in b.cells.items()}
        ghost = b.pass_ in GHOST_PASSES
        # Empty trees/decor/labels (and ghost) are allowed when the cell is named: a reviewed
        # "nothing to place" pass must still finish the cell (#127 / S-012).
        empty_ok = b.cell is not None and (ghost or b.pass_ in ('trees', 'decor', 'labels'))
        if b.pass_ == 'labels' and positions:
            raise Refused('labels are entities and may not write blocks')
        if not positions and not empty_ok:
            raise Refused(f'{b.plan}: empty plan')
        if b.cell is not None:
            primary = tuple(b.cell)
        else:
            # Features: the cell whose plan holds them (task 752). Else most distinct columns,
            # tie lowest (tx, tz), the same rule as propose (task 288).
            primary = (self.feature_home(b.plan, positions) if b.pass_ == 'feature'
                       else cellmath.majority_cell(positions, self.cell_size))
            if primary is None:
                raise Refused(f'{b.plan}: empty plan')
        dependencies = (b.meta or {}).get('requires_features', ())
        if (not isinstance(dependencies, (list, tuple))
                or any(not isinstance(name, str) or name == b.plan for name in dependencies)):
            raise Refused('requires_features must name other landed features')
        required_entries = (b.meta or {}).get('requires_feature_entries', {})
        if (not isinstance(required_entries, dict)
                or any(name not in dependencies or type(seq) is not int or seq <= 0
                       for name, seq in required_entries.items())):
            raise Refused('requires_feature_entries must pin prerequisite feature sequences')
        for name in dependencies:
            entry = self._latest(name)
            required_seq = required_entries.get(name)
            if (entry is None or entry.status != 'landed' or entry.pass_ != 'feature'
                    or (required_seq is not None and entry.seq != required_seq)):
                raise Refused(f'{b.plan}: prerequisite feature {name} is not landed')
        dependents = self._feature_dependents({b.plan})
        if dependents:
            raise Refused(f'{b.plan}: undo dependent features first: ' + ', '.join(sorted({e.plan for e in dependents})))
        touched = self._cells_of(positions) | {primary}
        if b.pass_ == 'feature':
            # The live attempt preserves in-flight exclusion; landed history preserves
            # the previous footprint through the normal undo-before-rebuild sequence.
            for previous in (self._latest(b.plan), self._last_landed_feature(b.plan)):
                if previous is not None and previous.pass_ == 'feature':
                    touched.update(previous.cells)
        self._check_flight(touched)
        policy_meta = self.build_policy(b, touched) if self.build_policy is not None else {}
        view = self._derive(primary)
        strip = bool(positions) and all(block_id(s) in CANCEL for s in positions.values())
        if b.pass_ in ('trees', 'decor') and view.ground != 'generated':
            raise Refused(f'{b.pass_} only on generated ground (cell {list(primary)} has ground={view.ground})')
        if b.pass_ == 'labels' and (view.ground != 'generated' or not view.trees or not view.decor):
            raise Refused('labels require generated ground, trees and decor first')
        if b.pass_ == 'ghost-ground' and view.ground == 'generated':
            raise Refused(f'ghost ground over real ground (cell {list(primary)})')
        if b.ground_layer and b.pass_ != 'ground' and b.pass_ not in GHOST_PASSES:
            bare = sorted(c for c in self._cells_of(positions) | {primary} if self._derive(c).ground != 'generated')
            if bare:
                state = ', '.join(f'{list(c)} ground={self._derive(c).ground} '
                                  f'approved={sorted(self.approved_layers(c))}' for c in bare)
                raise Refused(f'{b.plan}: ground-layer work needs a landed ground pass first ({state}); '
                              'run the ground pass there, or drop the ground-layer blocks')
        if b.pass_ == 'ghost-features':
            raise Refused('ghost-features is withdrawn; use coloured ghost ground tops (task #68)')
        owners = self._owners_in(positions, exclude=frozenset(b.modifies) | {b.plan},
                                 exclude_by_column=b.modifies_by_column)
        # ``payload.keep`` (door openings / keep_edits) may overwrite earlier owners (#143).
        keep = set(getattr(b.payload, 'keep', ()) or ()) if b.payload is not None else set()
        clash = {p: (o.plan, o.state, positions[p]) for p, o in owners.items()
                 if not o.ghost and o.state != positions[p] and p not in keep}
        if clash:
            raise Clash(clash)
        actual = self.blocks.read_many(positions) if positions else {}
        if b.protect is not None and positions:
            hits = {p: actual[p] for p in positions if b.protect(p, actual[p])}
            if hits:
                raise Refused(f'{len(hits)} protected cells would change', hits)
        # Snapshot world blocks at planned positions so undo can restore unowned substrate
        # (legacy begin lines omit ``prior`` and keep under-owner-else-air).
        prior = {p: (s if (s := actual.get(p)) is not None else AIR) for p in positions} if positions else None
        record = {
            'op': 'begin', 'kind': 'build', 'plan': b.plan, 'pass': b.pass_, 'cell': list(primary),
            'cells': [list(c) for c in sorted(touched)], 'n': len(positions),
            'modifies': sorted(b.modifies), 'strict': bool(b.strict), 'strip': strip,
            'owner': os.environ.get('SITE_OWNER'), 'schema': JOURNAL_SCHEMA,
        }
        if b.pass_ == 'feature':
            layout = self._feature_layout_cells(primary, positions)
            record['layout_cells'] = [list(c) for c in layout]
        if b.mask is not None:
            record['mask'] = b.mask
        if b.meta or policy_meta:
            record['meta'] = {**(b.meta or {}), **(policy_meta or {})}
        if b.pass_ == 'feature':
            from plan_lifecycle import covered_features
            if 'meta' in record:
                record['meta'].pop('covered_features', None)
            claims = covered_features(self, b.plan, touched, meta=record.get('meta'))
            # Empty is still a snapshot. Only legacy builds without this field
            # may recover claims from a spec that could have changed since apply.
            record.setdefault('meta', {})['covered_features'] = claims
            if b.ground_layer:
                record.setdefault('meta', {})['ground_layer'] = True
        signs, entities = _attachments(b)
        if signs:
            record['signs'] = _signs_json(signs)
        if entities:
            record['entities'] = _entities_json(entities)
        writes = Writes(b.plan, b.pass_, positions, 'build', b, signs=signs, entities=entities)
        return _Prepared(record, writes, bool(b.strict or b.mask is not None), prior, actual)

    def _resolve_targets(self, target: str | tuple[Cell, str]) -> list[_Entry]:
        out = []
        for e in self._entries.values():
            if e.kind != 'build' or e.undone or e.status == 'begun':
                continue
            if isinstance(target, str):
                if e.plan == target:
                    out.append(e)
            else:
                cell, pass_ = tuple(target[0]), target[1]
                if e.pass_ == pass_ and (e.cell == cell or (pass_ == 'feature' and cell in e.cells)):
                    out.append(e)
        return out

    def _cleared_by(self, targets: Iterable[_Entry]) -> dict[Pos, str]:
        """Positions whose latest live build write is a cancelling one (``CANCEL``) by a target (#704).

        Such writes own nothing, so the ownership table cannot name them.

        @param targets: build entries about to be undone
        @returns: ``{pos: cancelling state written}``
        """
        size = self.cell_size if self.cell_size is not None else cellmath.cell_size()
        tseqs = {e.seq for e in targets}
        first = min(tseqs)
        out: dict[Pos, str] = {}
        for cell in {c for e in targets for c in e.cells}:
            cleared: dict[Pos, str] = {}
            for seq in self._by_cell.get(cell, ()):
                e = self._entries[seq]
                if seq < first or e.kind != 'build' or e.undone or e.status == 'begun':
                    continue
                puts, cancels = self._blob_slice(e.blob, cell, size)
                for p in puts.keys() & cleared.keys():
                    del cleared[p]
                if seq not in tseqs:
                    for p in cancels:
                        cleared.pop(p, None)
                elif cancels:
                    blob = self._blob(e.blob)
                    cleared.update((p, blob[p]) for p in cancels)
            out.update(cleared)
        return out

    def _unwind_undone(self, restore: dict[Pos, str], taken: Mapping[Pos, int]) -> tuple[set[Pos], set[Pos]]:
        """Rewrite prior-snapshot restores that hold the block of a build undone since (#704).

        That build's undo left the position alone because a later build had it, so the block
        must not come back: its own prior is used instead, down the chain. A snapshot block it
        did not put there (a hand change), or one of a build undone before the snapshot, stays.
        Dirt/grass swaps still belong to the build that placed the original block. The undo
        writes that build's recorded prior state verbatim.

        @param restore: ``{pos: state}`` to write; edited in place for the positions in ``taken``
        @param taken: ``{pos: seq of the build whose begin took the snapshot}``
        @returns: positions changed and positions accepted as dirt/grass swaps
        """
        size = self.cell_size if self.cell_size is not None else cellmath.cell_size()
        # Dated by the landing line: reconcile can land a mismatched undo after later builds.
        undone_at = {t: e.finish_seq for e in self._entries.values()
                     if e.kind == 'undo' and e.status == 'landed' and not e.undone for t in e.targets}
        queue: dict[int, list[Pos]] = {}
        for p, seq in taken.items():
            queue.setdefault(seq, []).append(p)
        changed: set[Pos] = set()
        swapped: set[Pos] = set()
        while queue:
            at = max(queue)
            by_cell: dict[Cell, set[Pos]] = {}
            for p in queue.pop(at):
                by_cell.setdefault((p[0] // size, p[2] // size), set()).add(p)
            moved: dict[int, list[Pos]] = {}
            for cell, wanted in by_cell.items():
                # Builds standing when the snapshot was taken, oldest first.
                live = [e for seq in self._by_cell.get(cell, ()) if seq < at
                        and (e := self._entries[seq]).kind == 'build' and e.status in ('landed', 'mismatched')
                        and (not e.undone or undone_at.get(seq, 0) > at)]
                first = next((i for i, e in enumerate(live) if e.undone), None)
                if first is None:
                    continue
                last: dict[Pos, tuple[_Entry, str]] = {}
                for e in live[first:]:
                    blob = self._blob(e.blob)
                    last.update((p, (e, blob[p])) for p in wanted & blob.keys())
                for p, (e, state) in last.items():
                    if not e.undone:
                        continue
                    if same_state(state, restore[p]):
                        moved.setdefault(e.seq, []).append(p)
                    elif dirt_grass_swap(state, restore[p]):
                        moved.setdefault(e.seq, []).append(p)
                        swapped.add(p)
            for seq, positions in moved.items():
                prior = self._entries[seq].prior
                cells = self._blob(prior) if prior is not None else {}
                restore.update((p, cells.get(p, AIR)) for p in positions)
                changed.update(positions)
                queue.setdefault(seq, []).extend(positions)
        return changed, swapped

    def _drop_changed(self, erase: dict[Pos, str], wrote: Mapping[Pos, str], *,
                      in_cleared_space: bool = False) -> tuple[list[Pos], set[Pos]]:
        """Remove hand-changed positions from an undo's erase plan (#677).

        A position is hand-changed when its block is not air and no longer matches what the targeted
        build put there; a block that cannot be read is left alone too. Air positions stay
        in the plan. The targets are still voided whole, so a kept block goes to the owner underneath,
        or to no owner.

        @param erase: ``{pos: state}`` the undo would write; edited in place
        @param wrote: state the targeted build left; only erase positions in it are checked
        @param in_cleared_space: ``wrote`` holds only cleared positions (#711): a block that already
            reads as the state to restore, or that physics moves in (``_PHYSICS_IDS``), is not a
            hand change, and a position that cannot be read refuses the undo
        @returns: sorted removed positions and positions accepted as dirt/grass swaps
        @raises Refused: ``in_cleared_space`` and a checked position cannot be read
        """
        checked = [p for p in erase if p in wrote]
        if not checked:
            return [], set()
        self.blocks.flush()
        actual = self.blocks.read_many(checked)
        if in_cleared_space:
            unread = sorted(p for p in checked if actual[p] is None)
            if unread:
                raise Refused(f'{len(unread)} cleared position(s) cannot be read, e.g. {unread[0]}; '
                              'load the area and retry', unread[:SAMPLE])

        swapped: set[Pos] = set()

        def hand_changed(p: Pos) -> bool:
            now = actual[p]
            if same_state(wrote[p], now):
                return False
            if now is None:
                return True
            bid = block_id(now)
            if bid in AIR_IDS:
                return False
            expected = erase[p] if in_cleared_space else wrote[p]
            if dirt_grass_swap(expected, now):
                swapped.add(p)
                return False
            return not (in_cleared_space and (same_state(expected, now) or bid in _PHYSICS_IDS
                                              or bid.endswith('_concrete_powder')))

        kept = sorted(p for p in checked if hand_changed(p))
        for p in kept:
            del erase[p]
        return kept, swapped

    def _prepare_undo(self, u: Undo, *, keep_cleared: bool = True) -> _Prepared:
        self._resync()
        targets = self._resolve_targets(u.target)
        if not targets:
            raise Refused(f'nothing to undo for {u.target!r}')
        cells = {c for e in targets for c in e.cells}
        self._check_flight(cells)
        tseqs = frozenset(e.seq for e in targets)
        dependents = [e for e in self._feature_dependents({e.plan for e in targets}) if e.seq not in tseqs]
        if dependents:
            raise Refused('undo dependent features first: ' + ', '.join(sorted({e.plan for e in dependents})))
        # Per position: earliest targeted build that wrote it — its prior is the world
        # before any of the targeted rebuilds (#138). Using the current (latest) owner's
        # prior would restore the first build instead of the pre-first world.
        earliest: dict[Pos, _Entry] = {}
        positions: set[Pos] = set()
        for e in sorted(targets, key=lambda ent: ent.seq):
            for p in self._blob(e.blob):
                positions.add(p)
                earliest.setdefault(p, e)
        current = self._owners_in(positions)
        under = self._owners_in(positions, skip=tseqs)
        # What the targets left in the world: blocks they still own, plus their air/light writes.
        cleared = self._cleared_by(targets)
        wrote = {p: o.state for p, o in current.items() if o.seq in tseqs}
        wrote.update(cleared)
        erase: dict[Pos, str] = {}
        by_prior: dict[str, list[Pos]] = {}
        taken: dict[Pos, int] = {}                       # restored from a snapshot: its build
        for p in wrote:
            if p in under:
                erase[p] = under[p].state
            else:
                src = earliest[p]
                if src.prior is not None:
                    by_prior.setdefault(src.prior, []).append(p)
                    taken[p] = src.seq
                else:
                    erase[p] = AIR                      # legacy begin: no prior blob
        for prior, fallback in by_prior.items():
            # A prior larger than the cache budget is evicted immediately. Hold it only
            # for this group so undo decodes it once, without retaining all prior blobs.
            prior_cells = self._blob(prior)
            erase.update((p, prior_cells.get(p, AIR)) for p in fallback)
            del prior_cells
        unwound, swapped = self._unwind_undone(erase, taken)
        # A clear whose restore is what it wrote (air over air) changed nothing.
        for p, state in cleared.items():
            if same_state(erase[p], state):
                del erase[p]
        kept: list[Pos] = []
        checked_swaps: set[Pos] = set()
        if u.keep_changed:
            kept, checked_swaps = self._drop_changed(erase, wrote)
        elif keep_cleared and not u.restore_cleared and any(e.pass_ == 'feature' for e in targets):
            # #711: a block put by hand into space a feature cleared survives its undo.
            kept, checked_swaps = self._drop_changed(erase, cleared, in_cleared_space=True)
        # A feature built before its cell's ghost left those columns outside the ghost plan, so
        # nothing owns them and the prior is air: undo would dig a pit under the footprint.
        # Fall back to the ghost (lidar height) the cell is meant to have.
        ghost_plan: dict[Cell, Mapping[Pos, str]] = {}
        ghost_filled: set[Pos] = set()
        # Undoing a ghost plan itself must erase it, not rewrite it.
        if not any(e.pass_ in GHOST_PASSES for e in targets):
            for p, state in erase.items():
                if block_id(state) not in AIR_IDS or p in under:
                    continue
                cell = self._cell_of(p)
                if cell not in ghost_plan:
                    want = self.ghosts(cell, 'ground') if self.ghosts is not None and self._derive(cell).ground == 'ghost' else None
                    ghost_plan[cell] = {tuple(q): s for q, s in (want or {}).items()}
                fill = ghost_plan[cell].get(p)
                if fill is not None and block_id(fill) not in AIR_IDS:
                    erase[p] = fill
                    ghost_filled.add(p)
        names = sorted({e.plan for e in targets})
        first = targets[-1]
        record = {
            'op': 'begin', 'kind': 'undo', 'plan': f'undo:{",".join(names)}', 'pass': first.pass_,
            'cell': list(first.cell), 'cells': [list(c) for c in sorted(cells)], 'n': len(erase),
            'targets': sorted(tseqs), 'strict': bool(u.strict), 'owner': os.environ.get('SITE_OWNER'),
        }
        if u.meta:
            record['meta'] = dict(u.meta)
        if kept:
            record.setdefault('meta', {})['kept'] = [list(p) for p in kept]
        writes = Writes(record['plan'], first.pass_, erase, 'undo', u,
                        ghost_filled=frozenset(ghost_filled), kept=frozenset(kept),
                        unwound=frozenset(unwound), dirt_grass=frozenset(swapped | checked_swaps))
        return _Prepared(record, writes, bool(u.strict))

    def _begin(self, prep: _Prepared) -> Ticket:
        record = dict(prep.record, blob=self._store_blob(prep.writes.cells))
        if prep.prior is not None:
            record['prior'] = self._store_blob(prep.prior)
        seq = self._append(record)
        return Ticket(self, seq, replace(prep.writes, seq=seq), prep.strict,
                      prep.observed if record['kind'] == 'build' else None)

    def preview_undo(self, target: str | tuple[Cell, str], *, keep_changed: bool = False) -> Writes:
        """Check an undo and return its erase plan without journalling or writing blocks.

        Uses the live undo's target, in-flight and dependency checks. Callers must
        still use ``begin(Undo(...))`` at apply time to recheck the current journal.
        Without ``keep_changed`` it reads no blocks, so a view-only registry can call it;
        hand changes in cleared space (#711) are then only left out at apply.
        """
        return self._prepare_undo(Undo(target, keep_changed=keep_changed), keep_cleared=False).writes

    def begin(self, intent: Build | Undo) -> Ticket:
        """Journal ``begun`` (fsynced) and return the ticket; no block has been written yet.

        @param intent: Build or Undo
        @returns: Ticket (write ``ticket.writes``, flush, read back, ``ticket.finish(readback)``)
        @raises Refused: a rule is broken (bad pass, trees without ground, protect hit, ...)
        @raises InFlight: a ``begun`` entry covers the cells
        @raises Clash: planned blocks belong to a real earlier owner
        @raises JournalError: the begin line was not written (so no block may be written)
        """
        return self._begin(self._prepare(intent))

    def _finish(self, t: Ticket, readback: Mapping[Pos, str | None]) -> Receipt:
        self._sync()
        e = self._entries[t.seq]
        if e.status != 'begun':
            raise Refused(f'entry {t.seq} is already {e.status}')
        bad, flowing, swapped = check_mismatches(t.writes.cells, readback, restoring=e.kind == 'undo')
        grass_count = len(swapped | t.writes.dirt_grass)
        sample = {f'{x},{y},{z}': v for (x, y, z), v in list(bad.items())[:SAMPLE]}
        if bad and t.strict:
            raise Mismatch(t.seq, len(bad), sample, flowing_water=flowing, dirt_grass=grass_count)
        status = 'mismatched' if bad else 'landed'
        self._append({'op': 'finish', 'ref': t.seq, 'status': status, 'mismatches': len(bad)})
        if status == 'landed' and e.kind == 'build' and e.pass_ == 'ground':
            from plan_lifecycle import retirement_candidates, retirement_reason
            for cell in e.cells:
                for plan, evidence in retirement_candidates(self, cell).items():
                    self._note(Note(cell, 'plan_feature-dismiss', retirement_reason(evidence), plan))
        return Receipt(t.seq, status, len(t.writes.cells), len(bad), sample, flowing_water=flowing,
                       dirt_grass=grass_count)

    def _abandon(self, t: Ticket, reason: str) -> None:
        self._sync()
        e = self._entries[t.seq]
        if e.status != 'begun':
            raise Refused(f'entry {t.seq} is already {e.status}')
        self._append({'op': 'finish', 'ref': t.seq, 'status': 'abandoned', 'mismatches': 0, 'reason': reason})

    def revive(self, targets: Iterable[int], *, undo_seq: int | None = None) -> None:
        """Clear ``undone`` on Build entries after a recover restored the pre-undo world.

        Journals a ``revive`` line so ownership/views match the restored blocks. When ``undo_seq``
        is set, that undo entry is itself marked undone (cancelled).

        @param targets: journal seqs of the Builds the undo had voided
        @param undo_seq: optional seq of the landed Undo that is being cancelled
        @raises JournalError: the revive line could not be written
        """
        self._sync()
        record: dict = {'op': 'revive', 'targets': sorted({int(t) for t in targets})}
        if undo_seq is not None:
            record['undo'] = int(undo_seq)
        self._append(record)

    def change(self, intent: Build | Undo | Note, apply: Apply | None = None, *,
               cascade: bool = False) -> Receipt:
        """The only writer: journal, let ``apply`` write the blocks, read back, finish.

        @param intent: :class:`Build`, :class:`Undo` or :class:`Note`
        @param apply: callable that writes ``Writes.cells`` (required when blocks change)
        @param cascade: also apply the follow-up Builds (strips, ghost ensure) after a landed change
        @returns: Receipt (``follow_ups`` lists what is still needed after a landed real change)
        @raises Refused: see :meth:`begin`; also when blocks must change but ``apply`` is None
        @raises Mismatch: strict/mask readback failed (entry stays ``begun``)
        """
        if isinstance(intent, Note):
            return self._note(intent)
        prep = self._prepare(intent)
        entity_pass = isinstance(intent, Build) and intent.pass_ == 'labels' and bool(intent.entities)
        if (prep.writes.cells or entity_pass) and apply is None:
            raise Refused('an apply callable is required for world writes')
        ticket = self._begin(prep)
        if ticket.writes.cells or entity_pass:
            apply(ticket.writes)
            mark = getattr(self.blocks, 'mark_written', None)
            if mark is not None:
                mark()                                  # LiveBlocks: refuse reads until flush
            self.blocks.flush()
        receipt = ticket.finish(self.blocks.read_many(ticket.writes.cells) if ticket.writes.cells else {})
        if receipt.status != 'landed':
            return receipt
        if prep.record['kind'] == 'undo' or prep.record['pass'] in REAL_PASSES:
            receipt = replace(receipt, follow_ups=self.follow_ups())
            if cascade:
                receipt = replace(receipt, followed=tuple(self.ensure(apply)))
        return receipt

    def _note(self, n: Note) -> Receipt:
        self._sync()
        if n.kind not in NOTE_KINDS:
            raise Refused(f'unknown note kind {n.kind!r}; want one of {list(NOTE_KINDS)}')
        cell = tuple(n.cell)
        if n.kind == 'marker' and n.body not in ('up', 'none'):
            raise Refused(f'marker body must be up|none, got {n.body!r}')
        if n.kind in ('coverage', 'coverage-dismiss', 'close',
                      'plan_feature', 'plan_feature-dismiss') and not n.ref:
            raise Refused(f'{n.kind} needs a ref')
        if n.kind == 'coverage-dismiss':
            if not n.body.strip():
                raise Refused('dismissing a coverage warning needs a reason')
            if n.ref not in self._note_state()['warn'].get(cell, {}):
                raise Refused(f'no open coverage warning {n.ref!r} on cell {list(cell)}')
        if n.kind == 'plan_feature-dismiss':
            if not n.body.strip():
                raise Refused('dismissing a planned feature needs a reason')
            open_ids = self._plan_feature_ids(cell)
            if n.ref not in open_ids:
                raise Refused(f'no planned feature {n.ref!r} on cell {list(cell)}')
            from plan_lifecycle import retirement_candidates, retirement_reason
            evidence = retirement_candidates(self, cell).get(n.ref)
            if evidence:
                n = replace(n, body=retirement_reason(evidence))
        if n.kind == 'approval':
            layers = [x for x in n.body.split(',') if x]
            bad = [x for x in layers if x not in APPROVAL_LAYERS]
            if not layers or bad:
                raise Refused(f'approval body must list layers from {list(APPROVAL_LAYERS)}, got {n.body!r}')
        if n.kind == 'clip_coverage-dismiss' and not n.body.strip():
            raise Refused('dismissing clip query coverage needs a reason')
        if n.kind in ('stream_dismiss', 'stream_restore'):
            if not n.ref or not n.body.strip():
                raise Refused(f'{n.kind} needs a way ref and a reason')
            if n.kind == 'stream_restore':
                last = [r['kind'] for r in self.notes(cell, kinds=('stream_dismiss', 'stream_restore'))
                        if r['ref'] == n.ref]
                if last[-1:] != ['stream_dismiss']:
                    raise Refused(f'stream {n.ref} is not declined on cell {list(cell)}')
        if n.kind == 'ground_order-override' and (not n.body.strip() or not n.ref.strip()):
            raise Refused('a ground-order override needs the owner authorisation and reason in its body '
                          'and the planned feature ids it covers in its ref')
        if n.kind == 'builder_registration':
            self._check_builder_registration(n)
        seq = self._append({'op': 'note', 'cell': list(cell), 'kind': n.kind, 'ref': n.ref, 'body': n.body})
        return Receipt(seq, 'landed')

    def _check_builder_registration(self, n: Note) -> None:
        """Bind a registration to the reviewed live feature entry without rewriting its history."""
        try:
            target = int(n.ref)
            body = json.loads(n.body)
            builder = body['builder']
            valid = (builder['kind'] == 'spec' and bool(builder['path'].strip())
                     and bool(builder['name'].strip()) and bool(body['reason'].strip())
                     and len(body['spec_hash']) == 64
                     and all(c in '0123456789abcdef' for c in body['spec_hash']))
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise Refused('builder registration needs a builder, spec hash and verification reason') from exc
        if not valid:
            raise Refused('builder registration needs a builder, spec hash and verification reason')
        e = self._entries.get(target)
        if (e is None or e.kind != 'build' or e.pass_ != 'feature' or e.status != 'landed'
                or e.undone or self._latest(e.plan) is not e or tuple(n.cell) != e.cell):
            raise Refused(f'entry {target} is not the latest live landed feature build in this cell')
        if (e.meta.get('builder') or e.meta.get('builder_registration')
                or (e.meta.get('builder_name') and e.meta.get('spec_path'))):
            raise Refused(f'entry {target} already has a recorded or registered builder')
        flying = [seq for seq in self._begun if set(self._entries[seq].cells) & set(e.cells)]
        if flying:
            raise InFlight(e.cells, flying)

    def approved_layers(self, cell: Cell) -> frozenset[str]:
        """Layers the latest approval note for this cell covers (#327).

        @param cell: (tx, tz)
        @returns: layer names from :data:`APPROVAL_LAYERS`; empty when the cell has no approval note
        """
        self._sync()
        return self._note_state()['approved'].get(tuple(cell), frozenset())

    def ground_order_override(self, cell: Cell) -> tuple[frozenset, str, int] | None:
        """The owner's logged permission to write ground before planned features land (#631).

        @param cell: (tx, tz)
        @returns: ``(covered feature ids, authorisation and reason, journal seq)`` of the latest
          override, or None
        """
        self._sync()
        return self._note_state()['ground_override'].get(tuple(cell))

    def clip_coverage_dismissed(self, cell: Cell) -> bool:
        """Whether incomplete query coverage was deliberately accepted for this cell.

        @param cell: (tx, tz)
        @returns: True when a clip_coverage-dismiss note exists
        """
        self._sync()
        return tuple(cell) in self._note_state()['clip_dismissed']

    def _notes_in(self, cell: Cell) -> list[dict]:
        """One cell's note lines in journal order (indexed once per journal revision; do not mutate)."""
        if self._cell_notes is None:
            self._cell_notes = {}
            for n in self._notes:
                self._cell_notes.setdefault(tuple(n['cell']), []).append(n)
        return self._cell_notes.get(tuple(cell), [])

    def notes(self, cell: Cell, *, kinds: Iterable[str] | None = None) -> tuple[dict, ...]:
        """Copies of durable notes, including superseded validation and dismissal history."""
        self._sync()
        return tuple(dict(n) for n in self._notes_in(cell) if kinds is None or n['kind'] in kinds)

    def plan_dismissed_ids(self, cell: Cell) -> set[str]:
        """Feature ids deliberately dismissed from the cell plan (#128).

        A later ``plan_feature`` note clears a dismissal; ``propose-features --record``
        must skip these ids so a re-run does not undo the dismiss.

        @param cell: (tx, tz)
        @returns: dismissed feature plan ids for the cell
        """
        self._sync()
        return set(self._note_state()['plan_dismissed'].get(tuple(cell), ()))

    def _plan_feature_ids(self, cell: Cell) -> set[str]:
        """Feature ids still on the cell plan (notes + ever-built, minus dismissals).

        @param cell: (tx, tz)
        @returns: open plan feature ids (excludes live-only that were dismissed while built)
        """
        ns = self._note_state()
        dismissed = set(ns['plan_dismissed'].get(cell, ()))
        ever: set[str] = set()
        for seq in self._by_cell.get(cell, ()):
            e = self._entries[seq]
            if (e.kind == 'build' and e.pass_ == 'feature' and cell in e.cells
                    and e.status != 'abandoned' and not is_stream_water(e)):
                ever.add(e.plan)
        return (ever | set(ns['plan'].get(cell, ()))) - dismissed

    # ---- follow-ups: ghost ground ensure ---------------------------------------------------
    def _ghost_needs(self, scope: set[Cell] | None = None) -> list[tuple[Cell, str]]:
        needs = []
        for cell in sorted(self.frontier()):
            if scope is not None and cell not in scope:
                continue
            v = self._derive(cell)
            if v.in_flight:
                continue
            if v.ground == 'none':
                needs.append((cell, 'ground'))
        return needs

    def _ghost_build(self, cell: Cell, layer: str) -> Build | None:
        if layer != 'ground':
            return None
        planned = self.ghosts(cell, layer) if self.ghosts is not None else None
        if planned is None:
            return None
        positions = {tuple(p): s for p, s in planned.items()}
        owners = self._owners_in(positions)
        positions = {p: s for p, s in positions.items() if p not in owners or owners[p].ghost}
        name = ghost_name(cell, layer)
        return Build(name, f'ghost-{layer}', positions, modifies=(name,), strict=True, cell=cell)

    def pending_ghost_cells(self, cells: Iterable[Cell] | None = None) -> tuple[Cell, ...]:
        """Snapshot missing frontier terrain without planning blocks or writing the journal."""
        self._sync()
        scope = None if cells is None else {tuple(c) for c in cells}
        return tuple(cell for cell, _layer in self._ghost_needs(scope))

    def follow_ups(self, cells: Iterable[Cell] | None = None) -> tuple[Build, ...]:
        """Builds still needed: ghost ground for every frontier cell that lacks it (needs a
        ``ghosts`` planner). Idempotent and derived: applying them removes them from this list.

        @param cells: restrict to these cells (default all)
        @returns: Build intents for the caller to ``change``
        """
        self._sync()
        scope = None if cells is None else {tuple(c) for c in cells}
        out: list[Build] = []
        for cell, layer in self._ghost_needs(scope):
            b = self._ghost_build(cell, layer)
            if b is not None:
                out.append(b)
        return tuple(out)

    def ensure(self, apply: Apply, *, cells: Iterable[Cell] | None = None, rounds: int = 8) -> list[Receipt]:
        """Apply follow-ups until none are left (frontier ghost ground).

        @param apply: block writer
        @param cells: restrict to these cells
        @param rounds: safety bound
        @returns: receipts in application order
        @raises Refused: follow-ups did not settle within ``rounds``
        """
        out: list[Receipt] = []
        warned = False
        for _ in range(rounds):
            pending = self.follow_ups(cells)
            if not pending:
                return out
            if not warned:
                announce_ghost_generation(len(pending))
                warned = True
            for b in pending:
                out.append(self.change(b, apply))
        if self.follow_ups(cells):
            raise Refused(f'follow-ups did not settle after {rounds} rounds')
        return out

    # ---- reconcile -------------------------------------------------------------------------
    def _classify(self, owners: Mapping[Pos, _Owner]) -> tuple[dict[Pos, list], dict[Pos, list], set[Pos]]:
        planned = {p: o.state for p, o in owners.items()}
        bad, _, swapped = check_mismatches(planned, self.blocks.read_many(planned))
        missing, foreign = {}, {}
        for pos, states in bad.items():
            _, got = states
            (missing if got is None or got in AIR_IDS or block_id(got) in AIR_IDS else foreign)[pos] = states
        return missing, foreign, swapped

    def _finish_line(self, seq: int, status: str, mismatches: int) -> None:
        self._append({'op': 'finish', 'ref': seq, 'status': status, 'mismatches': mismatches})

    def reconcile(self, cells: Iterable[Cell] | None = None, *, fix: bool = False,
                  apply: Apply | None = None,
                  on_undo_land: Callable[[EntryView], None] | None = None) -> Drift:
        """Compare the journal with the blocks (flushes the store first).

        An in-flight or mismatched undo has not voided its targets yet, so the positions it writes or
        keeps as hand-changed are not reported (or repaired) as drift of the plan being undone; the
        positions it writes are judged by its own ``in-flight`` / ``mismatched-undo`` finding. A
        mismatched undo is judged only on the positions no later build has written since; it is no
        longer live, and is left alone, once its targets are all voided or none of those are left.

        Kinds: ``in-flight`` (a ``begun`` entry), ``missing`` / ``foreign`` (a position the fold owns is
        absent / holds another block), ``ghost-missing`` (frontier cell lacks ghost ground or features;
        reported only when a ``ghosts`` planner is set), ``ghost-stale`` (ghost features still owned
        inside a real feature's footprint), ``mismatched`` (a build finished mismatched),
        ``mismatched-undo`` (an undo finished mismatched; its targets still stand).

        With ``fix`` (needs ``apply``): begun entries are read back and landed, re-writing the recorded plan
        first when it does not match (an undo that still mismatches stays begun); missing/foreign
        positions are re-written from their current owner (journalled as an informational ``repair``
        line); mismatched builds whose owned blocks and cleared positions (any water or lava in them
        accepted) now read back are upgraded to ``landed``; a mismatched undo is upgraded, voiding its
        targets, only when every block it writes that no later build has written reads back (it is never
        re-written: run the undo again); follow-up Builds are applied. Re-written plans carry journalled signs (always) and entities (when the full
        plan is re-committed, not on a partial cell repair).

        @param cells: cells in scope (default: every cell the journal mentions)
        @param fix: repair what is found
        @param apply: block writer, required with ``fix``
        @param on_undo_land: called with an undo entry that read back, before ``fix`` journals it
            ``landed`` (the caller's mask bookkeeping); if it raises, the entry is left as it was
        @returns: Drift
        @raises Refused: ``fix`` without ``apply``
        """
        if fix and apply is None:
            raise Refused('reconcile(fix=True) needs an apply callable')
        self._sync()
        scope = None if cells is None else {tuple(c) for c in cells}
        self.blocks.flush()
        items: list[DriftItem] = []
        swaps: set[Pos] = set()
        # 1. in-flight entries
        for seq in sorted(self._begun):
            e = self._entries[seq]
            hit = set(e.cells) if scope is None else set(e.cells) & scope
            if not hit:
                continue
            writes = _writes_for(e, self._blob(e.blob), seq=e.seq)
            bad, flowing, swapped = self._readback(writes.cells, restoring=e.kind == 'undo')
            fixed = False
            if fix and e.pass_ != 'labels':
                if bad or writes.signs or writes.entities:
                    # blocks may already match while signs/entities were skipped mid-apply
                    apply(writes)
                    self._flush_after_write()
                    bad, flowing, swapped = self._readback(writes.cells, restoring=e.kind == 'undo')
                # An undo stays begun until it reads back: reconcile re-writes a begun entry only.
                if not (bad and e.kind == 'undo'):
                    if e.kind == 'undo' and on_undo_land is not None:
                        on_undo_land(self._entry_view(seq))
                    self._finish_line(seq, 'mismatched' if bad else 'landed', len(bad))
                fixed = not bad
            swaps.update(swapped)
            items.append(DriftItem(min(hit), 'in-flight', seq, len(bad) if bad else 0,
                                   {f'{x},{y},{z}': v for (x, y, z), v in list(bad.items())[:5]},
                                   (e.plan,), fixed, flowing_water=flowing, dirt_grass=len(swapped)))
        # 2. missing / foreign blocks under landed or mismatched entries
        upgraded = 0
        undoing = self._held_by_undos(scope)
        for cell in self._known_cells():
            if scope is not None and cell not in scope:
                continue
            owners = {p: o for p, o in self._cell_owners(cell).items()
                      if o.seq not in self._begun and p not in undoing.get(o.seq, ())}
            missing, foreign, swapped = self._classify(owners)
            swaps.update(swapped)
            repaired = 0
            for kind, found in (('missing', missing), ('foreign', foreign)):
                if not found:
                    continue
                plans = sorted({owners[p].plan for p in found})
                seq = max(owners[p].seq for p in found)
                sample = {f'{x},{y},{z}': list(v) for (x, y, z), v in list(found.items())[:5]}
                fixed = False
                if fix:
                    by_owner: dict[int, dict[Pos, str]] = {}
                    for p in found:
                        by_owner.setdefault(owners[p].seq, {})[p] = owners[p].state
                    for oseq, part in sorted(by_owner.items()):
                        o = self._entries[oseq]
                        full = set(part) == set(self._blob(o.blob))
                        apply(_writes_for(o, part, kind='repair', seq=None, full_plan=full))
                    repaired += len(found)
                    self._flush_after_write()
                    bad, _, swapped = self._readback({p: owners[p].state for p in found})
                    swaps.update(swapped)
                    fixed = not bad
                items.append(DriftItem(cell, kind, seq, len(found), sample, tuple(plans), fixed))
            if repaired:
                self._append({'op': 'repair', 'cell': list(cell), 'count': repaired})
        cleared: list[tuple[str, int]] = []
        flowing_water = fluids = 0
        if fix:
            cleared, fluids = self._upgrade_mismatched(scope, swaps)
            undone, flowing_water = self._land_read_back_undos(scope, on_undo_land, swaps)
            cleared += undone
            upgraded = len(cleared)
        # 2b. entries still mismatched: each is its own finding (a build blocks preflight until landed)
        items += self._mismatched_items(scope, swaps) + self._mismatched_undo_items(scope, swaps)
        # 3. ghosts
        if self.ghosts is not None:
            for cell, layer in self._ghost_needs(scope):
                items.append(DriftItem(cell, 'ghost-missing', 0, 1, {}, (ghost_name(cell, layer),), False))
        if fix:
            self.ensure(apply, cells=scope)
            need = {c for c, _l in self._ghost_needs(scope)}
            items = [replace(i, fixed=True) if (i.kind == 'ghost-missing' and i.cell not in need)
                     else i for i in items]
        return Drift(tuple(items), upgraded, tuple(cleared), flowing_water, len(swaps), fluids)

    def _held_by_undos(self, scope: set[Cell] | None) -> dict[int, set[Pos]]:
        """``{target seq: positions}`` that a begun or live mismatched undo in scope writes or keeps as
        hand-changed."""
        held: dict[int, set[Pos]] = {}
        flying = [u for seq in self._begun if (u := self._entries[seq]).kind == 'undo'
                  and (scope is None or set(u.cells) & scope)]
        for u in flying + [u for u, _left in self._mismatched_undos(scope)]:
            positions = set(self._blob(u.blob)) | {tuple(p) for p in u.meta.get('kept', ())}
            for t in u.targets:
                held.setdefault(t, set()).update(positions)
        return held

    def _readback(self, planned: Mapping[Pos, str], *, restoring: bool = False
                  ) -> tuple[dict[Pos, list], int, set[Pos]]:
        return check_mismatches(planned, self.blocks.read_many(planned), restoring=restoring)

    def _flush_after_write(self) -> None:
        mark = getattr(self.blocks, 'mark_written', None)
        if mark is not None:
            mark()
        self.blocks.flush()

    def _mismatch_mine(self, seq: int, e: _Entry) -> dict[Pos, str]:
        """Positions a mismatched entry still owns in the fold (superseded ones are not its to answer for)."""
        mine: dict[Pos, str] = {}
        for cell in e.cells:
            mine.update({p: o.state for p, o in self._cell_owners(cell).items() if o.seq == seq})
        return mine

    def _mismatch_read(self, seq: int, e: _Entry) -> dict[Pos, str]:
        """What a mismatched build is read back on: the positions it still owns and the cleared ones no
        later build has written (#771, #780). A rebuilt plan's older build is read on what it owns
        only: its latest build replaces the clears. Empty: nothing left to answer for."""
        mine = self._mismatch_mine(seq, e)
        if self._latest(e.plan) is not e:
            return mine
        return {**self._cleared_by([e]), **mine}

    def _mismatch_bad(self, read: Mapping[Pos, str]) -> tuple[dict[Pos, list], int, set[Pos]]:
        """Readback for a mismatched build, accepting any water or lava where it cleared (#780): a
        source can refill, so a redo could mismatch for ever.

        @returns: mismatches, fluid count and positions accepted as dirt/grass swaps
        """
        bad, _, swapped = self._readback(read)
        wet = [p for p, (want, got) in bad.items()
               if got is not None and block_id(want) in AIR_IDS and block_id(got) in _FLUID_IDS]
        for p in wet:
            del bad[p]
        return bad, len(wet), swapped

    def owned_count(self, seq: int) -> int:
        """Positions the entry ``seq`` still owns after later landed entries (0: fully superseded).

        @param seq: journal seq of a build entry
        @returns: owned position count across all the entry's cells
        """
        self._sync()
        e = self._entries.get(seq)
        return len(self._mismatch_mine(seq, e)) if e is not None else 0

    def owns_any(self, seq: int, first: Cell | None = None) -> bool:
        """Whether the entry ``seq`` still owns any position; stops at the first cell where it does.

        Cheaper than :meth:`owned_count` for a yes/no (each cell fold costs seconds on a big world).

        @param seq: journal seq of a build entry
        @param first: cell to fold first (the caller's cell, most likely to answer yes)
        @returns: False when later landed entries wholly supersede it (or it is unknown)
        """
        self._sync()
        e = self._entries.get(seq)
        if e is None:
            return False
        cells = sorted(e.cells, key=lambda c: c != first)
        return any(o.seq == seq for c in cells for o in self._cell_owners(c).values())

    def mismatch_open(self, seq: int, first: Cell | None = None) -> bool:
        """Whether a mismatched build still has something to answer for: a position it owns or, being
        its plan's latest live build, space it cleared (#780). ``reconcile`` reports each such build.

        @param seq: journal seq of a build entry
        @param first: cell to fold first (see :meth:`owns_any`)
        @returns: False when later entries wholly supersede it (or it is unknown)
        """
        if self.owns_any(seq, first=first):
            return True
        e = self._entries.get(seq)
        return e is not None and self._latest(e.plan) is e and bool(self._cleared_by([e]))

    def _upgrade_mismatched(self, scope: set[Cell] | None, swaps: set[Pos]
                            ) -> tuple[list[tuple[str, int]], int]:
        """Land mismatched builds whose :meth:`_mismatch_read` positions read back. A wholly superseded
        one has none and lands: left mismatched it would keep its feature in-progress or its footing
        unknown (undos: see :meth:`_land_read_back_undos`).

        @returns: ``(cleared (plan, seq), fluid positions accepted)``
        """
        cleared, fluids = [], 0
        for seq, e in list(self._entries.items()):
            if e.kind != 'build' or e.status != 'mismatched' or e.undone:
                continue
            if scope is not None and not set(e.cells) & scope:
                continue
            bad, wet, swapped = self._mismatch_bad(self._mismatch_read(seq, e))
            if not bad:
                swaps.update(swapped)
                self._finish_line(seq, 'landed', 0)
                cleared.append((e.plan, seq))
                fluids += wet
        return cleared, fluids

    def _mismatched_items(self, scope: set[Cell] | None, swaps: set[Pos]) -> list[DriftItem]:
        """One finding per mismatched latest live build of a plan that still owns a position or cleared
        space (a wholly superseded one has neither and blocks nothing, #284)."""
        latest: dict[str, int] = {}
        for seq, e in self._entries.items():
            if e.kind == 'build' and not e.undone:
                latest[e.plan] = max(seq, latest.get(e.plan, 0))
        out = []
        for seq, e in self._entries.items():
            if e.kind != 'build' or e.status != 'mismatched' or e.undone or latest.get(e.plan) != seq:
                continue
            if scope is not None and not set(e.cells) & scope:
                continue
            read = self._mismatch_read(seq, e)
            if not read:
                continue
            bad, fluids, swapped = self._mismatch_bad(read)
            swaps.update(swapped)
            sample = {f'{x},{y},{z}': v for (x, y, z), v in list(bad.items())[:5]}
            out.append(DriftItem(e.cell or min(e.cells), 'mismatched', seq, len(bad), sample,
                                 (e.plan,), False, tuple(sorted(e.cells)), e.pass_, e.cell,
                                 dirt_grass=len(swapped), fluids=fluids))
        return out

    def _live_targets(self, u: _Entry) -> list[_Entry]:
        return [e for t in u.targets if (e := self._entries.get(t)) is not None and not e.undone]

    def _mismatched_undos(self, scope: set[Cell] | None) -> list[tuple[_Entry, dict[Pos, str]]]:
        """``(undo, {pos: state})`` per undo finished mismatched whose targets still stand: the writes
        no later build has written since (begun ones do not count). Undos with none left are omitted."""
        out = []
        for u in self._entries.values():
            if u.kind != 'undo' or u.status != 'mismatched' or u.undone or not self._live_targets(u):
                continue
            if scope is not None and not set(u.cells) & scope:
                continue
            left = dict(self._blob(u.blob))
            for seq in sorted({s for c in u.cells for s in self._by_cell.get(c, ()) if s > u.seq}):
                b = self._entries[seq]
                if b.kind == 'build' and not b.undone and b.status != 'begun':
                    for p in left.keys() & self._blob(b.blob).keys():
                        del left[p]
            if left:
                out.append((u, left))
        return out

    def _land_read_back_undos(self, scope: set[Cell] | None, on_undo_land: Callable[[EntryView], None] | None,
                              swaps: set[Pos]) -> tuple[list[tuple[str, int]], int]:
        """Land each live mismatched undo whose uncovered writes now read back by the undo's own rule.

        @returns: cleared (plan, seq) pairs and flowing-water count
        """
        cleared: list[tuple[str, int]] = []
        flowing = 0
        for u, left in self._mismatched_undos(scope):
            if not self._live_targets(u):                      # an earlier one in this loop voided them
                continue
            bad, water, swapped = self._readback(left, restoring=True)
            if bad:
                continue
            if on_undo_land is not None:
                on_undo_land(self._entry_view(u.seq))
            self._finish_line(u.seq, 'landed', 0)
            cleared.append((u.plan, u.seq))
            flowing += water
            swaps.update(swapped)
        return cleared, flowing

    def _mismatched_undo_items(self, scope: set[Cell] | None, swaps: set[Pos]) -> list[DriftItem]:
        """One finding per live mismatched undo; its ``plans`` are the plans still to be undone."""
        out = []
        for u, left in self._mismatched_undos(scope):
            bad, flowing, swapped = self._readback(left, restoring=True)
            swaps.update(swapped)
            sample = {f'{x},{y},{z}': v for (x, y, z), v in list(bad.items())[:5]}
            plans = tuple(sorted({e.plan for e in self._live_targets(u)}))
            newer = tuple(plan for plan in plans
                          if any(seq > u.seq and (b := self._entries[seq]).kind == 'build' and not b.undone
                                 for seq in self._plans.get(plan, ())))
            out.append(DriftItem(u.cell or min(u.cells), 'mismatched-undo', u.seq, len(bad), sample, plans,
                                 False, tuple(sorted(u.cells)), u.pass_, u.cell, flowing, len(swapped), newer))
        return out

    # ---- housekeeping ----------------------------------------------------------------------
    def reset(self) -> Path | None:
        """Start a fresh journal: the current file is renamed ``journal-<stamp>.jsonl`` (blobs are kept).

        @returns: path of the archived journal, or None when there was none
        @raises JournalError: the rename failed
        """
        self._sync()
        if not self.journal_path.exists():
            return None
        stamp = time.strftime('%Y%m%dT%H%M%S', time.gmtime())
        target = self.journal_path.with_name(f'journal-{stamp}-{self._seq}.jsonl')
        try:
            self.journal_path.replace(target)
            self._fsync_dir()
        except OSError as exc:
            raise JournalError(f'cannot archive journal: {exc}') from exc
        self._reset_state()
        return target
