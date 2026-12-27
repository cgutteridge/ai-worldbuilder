#!/usr/bin/env python3
"""Cell registry CLI for the active world, over the cell journal (ADR 004).

The only record is ``<world>/registry/journal.jsonl``, written by
``cell_journal.CellRegistry.change`` (``site_kit.apply`` for builds, ``Note`` for marker / hold /
coverage / review facts). Everything here reads :meth:`CellRegistry.view` and friends; there are
no setters. Open the active world's registry with :func:`open_registry`.

Snags and issues live in ``registry/issues.json`` / ``registry/issues-closed.json`` via ``scripts/issues.py`` (the ``snag`` skill);
they never block a cell and never steer ``next`` (ticket #121). The old ``add-issue`` /
``issues`` CLI and ``site/ISSUES.txt`` I-nnn lines are retired.

Per-cell view (folded, never stored)::

    ground: none | ghost | generated
    trees, decor, labels: bool
    features: (id, planned | in-progress | built) for every feature on the cell plan
    marker: bool (single marker)   hold: reason | None   notes: coverage warnings, reviews
    done / left: ground generated + trees + decor + labels + every planned feature built + no marker + no open
                 coverage warning + nothing in flight; readiness adds the stream water step of each open
                 mapped waterway reaching the cell (``stream_water.py``, #726)

  python3 scripts/cell_registry.py status [--cell tx,tz]
  python3 scripts/cell_registry.py above-ghost [--json]
  python3 scripts/cell_registry.py query --feature <id>
  python3 scripts/cell_registry.py query --cell tx,tz
  python3 scripts/cell_registry.py propose-features --cell tx,tz [--record]
  python3 scripts/cell_registry.py duplicate-plans [--json]
  python3 scripts/cell_registry.py hold set tx,tz --reason R
  python3 scripts/cell_registry.py hold clear tx,tz
  python3 scripts/cell_registry.py dismiss-coverage tx,tz --warning-id ID --reason R
  python3 scripts/cell_registry.py dismiss-clip-coverage tx,tz --reason R
  python3 scripts/cell_registry.py dismiss-stream tx,tz --way ID --reason R
  python3 scripts/cell_registry.py restore-stream tx,tz --way ID --reason R
  python3 scripts/cell_registry.py allow-ground-first tx,tz --authorized-by 'owner words' --reason R
  python3 scripts/cell_registry.py dismiss-feature tx,tz --feature ID --reason R
  python3 scripts/cell_registry.py approve-deferred tx,tz   (owner, interactive terminal only)
  python3 scripts/cell_registry.py note tx,tz --kind review --ref REF --body TEXT
  python3 scripts/cell_registry.py approve tx,tz --layers ghost,buildings,ground,...
  python3 scripts/cell_registry.py next
  python3 scripts/cell_registry.py grow-candidates [--ring N] [--limit K] [--json]
  python3 scripts/cell_registry.py verify
  python3 scripts/cell_registry.py reconcile [CELL ...] [--fix]

reconcile compares the journal with the blocks (dry run by default; ``--fix`` re-commits over MCP).
site_recover = resolve an interrupted apply (land or roll back); reconcile = detect and repair drift forward.

A feature enters the cell plan by a ``plan_feature`` note (``propose-features --record``) or by any
feature Build that touched the cell (including after undo). Undo clears the build only; dismiss
(``dismiss-feature`` / ``plan_feature-dismiss``) is a separate act with a reason (#128).
"""
from __future__ import annotations

import json
import os
import shlex
import sys
from pathlib import Path
from typing import Any, Callable

from script_env import ROOT, make_parser, add_world_arg, activate_world_from_args  # noqa: E402

import cellmath
import plan_refs

from block_store import BlockStoreError, tolerance_notes  # noqa: E402
from cell_journal import APPROVAL_LAYERS, CellJournalError, CellRegistry, CellView, Note  # noqa: E402


def _json_default(obj: Any) -> Any:
    """JSON fallback for ``missing_features`` tuples (bbox) and similar.

    @param obj: non-JSON-native value
    @returns: list when ``obj`` is a tuple
    @raises TypeError: for unsupported types
    """
    if isinstance(obj, tuple):
        return list(obj)
    raise TypeError(f'Object of type {type(obj).__name__} is not JSON serializable')

REGISTRY_ROOT_ENV = 'AI_WORLDBUILDER_REGISTRY_ROOT'


class RegistryError(ValueError):
    """Bad registry CLI input (cell id, note kind)."""


def registry_root(root: Path | str | None = None) -> Path:
    """World root holding ``registry/journal.jsonl``.

    @param root: explicit root (wins)
    @returns: ``root``, else ``$AI_WORLDBUILDER_REGISTRY_ROOT`` (tests), else the active world
    """
    if root is not None:
        return Path(root)
    env = os.environ.get(REGISTRY_ROOT_ENV)
    return Path(env) if env else Path(ROOT)


class _NoReads:
    """Block store of a registry opened only for views: any block read is refused."""

    def read(self, pos):
        raise BlockStoreError('this registry was opened read-only (no block store); pass blocks=')

    def read_many(self, positions):
        raise BlockStoreError('this registry was opened read-only (no block store); pass blocks=')

    def flush(self) -> None:
        return None


def default_ghosts() -> Callable | None:
    """Ghost planner for the active world: lidar ``plan_ghost_*`` builders (tests patch this).

    @returns: ``callable(cell, 'ground'|'features') -> {pos: state} | None``
    """
    import lidar_ghost
    return lidar_ghost.ghost_planner()


def open_registry(root: Path | str | None = None, *, blocks=None, ghosts: Any = 'default',
                  ring: int | None = None, build_policy='default') -> CellRegistry:
    """The active world's :class:`CellRegistry`.

    @param root: world root (default :func:`registry_root`)
    @param blocks: BlockStore for readback / reconcile; None opens a view-only registry
    @param ghosts: ghost planner; ``'default'`` uses :func:`default_ghosts`, None disables ghosts
    @param ring: frontier ring depth (default ``LIDAR_GHOST_RING`` or 2)
    @returns: CellRegistry
    """
    if ghosts == 'default':
        ghosts = default_ghosts()
    if ring is None:
        import lidar_ghost
        ring = lidar_ghost.ring_from_env()
    reg = CellRegistry(registry_root(root), blocks if blocks is not None else _NoReads(), ghosts, ring=ring)
    if build_policy == 'default':
        from readiness_evidence import enforce_live
        reg.build_policy = lambda build, touched: enforce_live(reg, build, touched)
    else:
        reg.build_policy = build_policy
    return reg


def view_registry(root: Path | str | None = None) -> CellRegistry:
    """View-only registry without a ghost planner (fast; for readers that never plan ghosts).

    @param root: world root
    @returns: CellRegistry
    """
    return CellRegistry(registry_root(root), _NoReads(), None)


def is_empty(v: CellView) -> bool:
    """Whether a cell view is still at defaults (old ``RegistryStore.is_empty``).

    @param v: CellView
    @returns: True when nothing is recorded for the cell
    """
    return (v.ground == 'none' and not v.trees and not v.decor and not v.labels and not v.marker and not v.hold
            and not any(n.kind == 'coverage' for n in v.notes) and not v.features and not v.streams
            and not v.in_flight)


def feature_cells(reg: CellRegistry) -> dict[str, dict[str, Any]]:
    """Every feature on a cell plan: ``{id: {'status', 'cells': ['tx,tz', ...]}}``.

    Status is ``planned``, ``in-progress`` or ``built`` (cell views; #128).

    @param reg: registry
    @returns: feature map
    """
    out: dict[str, dict[str, Any]] = {}
    for v in reg.view().values():
        for f in v.features:
            rec = out.setdefault(f.id, {'status': f.status, 'cells': []})
            # Prefer built / in-progress over planned when the same id spans cells.
            if f.status == 'built' or (f.status == 'in-progress' and rec['status'] == 'planned'):
                rec['status'] = f.status
            rec['cells'].append(cellmath.cell_id(v.cell))
    return out


def duplicate_plans(reg: CellRegistry) -> list[dict[str, Any]]:
    """Plan notes whose map refs another, differently named plan already covers (task 293).

    Read-only. Covers every feature plan in the journal, dismissed ones included (flagged), so
    the owner sees what is left to ``dismiss-feature``. A plan counts as dismissed only when
    no cell still has it on its plan.

    @param reg: registry
    @returns: rows from ``plan_refs.duplicate_plans`` (``plan``, ``refs``, ``covered_by``, ``source``,
        ``status``, ``cells``, ``dismissed``)
    """
    from plan_refs import duplicate_plans as find
    plans = {pid: {**rec, 'dismissed': False} for pid, rec in feature_cells(reg).items()}
    for cell in reg.view():
        for pid in reg.plan_dismissed_ids(cell):
            rec = plans.setdefault(pid, {'status': 'dismissed', 'cells': [], 'dismissed': True})
            if rec['dismissed']:
                rec['cells'].append(cellmath.cell_id(cell))
    return find(reg.root, plans)


def format_duplicate_plans(rows: list[dict[str, Any]]) -> str:
    """Plain words for :func:`duplicate_plans` rows.

    @param rows: duplicate rows
    @returns: report text
    """
    if not rows:
        return 'no duplicate plans: every map ref has one plan'
    live = [r for r in rows if not r['dismissed']]
    lines = [f'{len(rows)} duplicate plan note{"s" if len(rows) != 1 else ""} '
             f'({len(live)} not dismissed):']
    for r in rows:
        basis = 'refs on its spec' if r['source'] == 'spec' else 'ref read from its name (no spec)'
        state = 'dismissed' if r['dismissed'] else r['status']
        cells = ' '.join(r['cells'])
        lines.append(f"  {r['plan']} [{state}] in {cells}: covers {','.join(r['refs'])} like {r['covered_by']} ({basis})")
        if not r['dismissed']:
            for c in r['cells']:
                lines.append('    ' + cellmath.cell_command(
                    'python3 scripts/cell_registry.py --world <world> dismiss-feature', c,
                    options=f"--feature {r['plan']} --reason 'duplicate of {r['covered_by']}'"))
    return '\n'.join(lines)


def landed_overlaps(reg: CellRegistry) -> dict[str, list[dict[str, Any]]]:
    """Unbuilt planned features that overlap a landed plan's map refs (#587).

    Read-only; reuses the refs ``duplicate-plans`` reads, never dry-runs a builder.

    @param reg: registry
    @returns: ``{feature id: [{'landed': plan, 'refs': [...]}]}`` for overlapping features only
    """
    from plan_refs import landed_overlaps as find
    plans = feature_cells(reg)
    landed = [pid for pid, rec in plans.items() if rec['status'] == 'built']
    unbuilt = [pid for pid, rec in plans.items() if rec['status'] != 'built']
    if not landed or not unbuilt:
        return {}
    # Covered members are built obligations, but only their covering plan can
    # be undone. Never offer an undo for a member without its own live build.
    entries = reg.entries()
    actual = {e.plan for e in entries if e.kind == 'build' and e.pass_ == 'feature'
              and e.status == 'landed' and not e.undone}
    landed = [pid for pid in landed if pid in actual]
    if not landed:
        return {}
    parents = {e.plan: e.meta['parent_feature'] for e in reg.entries()
               if e.kind == 'build' and e.pass_ == 'feature' and (e.meta or {}).get('parent_feature')}
    modifies: dict[str, set[str]] = {}
    for e in reg.entries():
        if e.kind == 'build' and e.pass_ == 'feature' and e.modifies:
            modifies.setdefault(e.plan, set()).update(e.modifies)
    return find(reg.root, unbuilt, landed, parents, modifies)


def overlap_rows(reg: CellRegistry, cid: str, overlaps: dict[str, list[dict[str, Any]]],
                 features) -> list[dict[str, Any]]:
    """Blocked-needs-owner rows for ``features`` of one cell, with the exact owner commands.

    @param reg: registry (its root directory names the world)
    @param cid: ``tx,tz``
    @param overlaps: :func:`landed_overlaps` result
    @param features: feature ids on that cell
    @returns: rows ``{'cell', 'feature', 'landed', 'refs', 'dismiss', 'undo'}`` sorted by feature
    """
    rows = []
    flagged = sorted(set(features) & overlaps.keys())
    world = Path(reg.root).name if flagged else ''
    for fid in flagged:
        for hit in overlaps[fid]:
            landed = hit['landed']
            rows.append({
                'cell': cid, 'feature': fid, 'landed': landed, 'refs': hit['refs'],
                'dismiss': cellmath.cell_command(
                    f'python3 scripts/cell_registry.py --world {world} dismiss-feature', cid,
                    options=f"--feature {fid} --reason 'overlaps landed {landed}'"),
                'undo': f'python3 scripts/element_undo.py --world {world} {landed} --apply',
            })
    return rows


def format_overlap_rows(rows: list[dict[str, Any]], *, indent: str = '  ') -> list[str]:
    """Plain words for :func:`overlap_rows`: what overlaps and the two ways the owner can clear it.

    @param rows: overlap rows
    @param indent: line prefix
    @returns: lines
    """
    lines = []
    for r in rows:
        lines.append(f"{indent}overlap: planned feature {r['feature']} in cell {r['cell']} covers "
                     f"{','.join(r['refs'])} already built by landed plan {r['landed']} "
                     f"(owner decides: dismiss the feature, or undo the landed plan)")
        lines.append(f"{indent}  dismiss: {r['dismiss']}")
        lines.append(f"{indent}  undo: {r['undo']}")
    return lines


def cells_above_ghost(reg: CellRegistry) -> dict[str, Any]:
    """Every cell with anything above ghost, with per-kind counts (#135).

    Membership matches :meth:`CellRegistry.seeds`: generated ground, trees, decor,
    or a feature that is not merely planned. Ghost-only and planned-only cells are
    omitted. Counts are 0/1 for ground, trees and decor; features is the number of
    non-planned features on the cell plan plus live stream water builds. Totals sum those counts across cells.

    @param reg: registry
    @returns: ``{'cells': [{'cell', 'ground', 'trees', 'decor', 'features'}, ...],
               'totals': {'cells', 'ground', 'trees', 'decor', 'features'}}``
               with cells sorted by id
    """
    rows: list[dict[str, Any]] = []
    for cell in sorted(reg.seeds()):
        v = reg.cell(cell)
        features = sum(1 for f in v.features if f.status != 'planned') + len(v.streams)
        rows.append({
            'cell': cellmath.cell_id(cell),
            'ground': 1 if v.ground == 'generated' else 0,
            'trees': 1 if v.trees else 0,
            'decor': 1 if v.decor else 0,
            'features': features,
        })
    totals = {
        'cells': len(rows),
        'ground': sum(r['ground'] for r in rows),
        'trees': sum(r['trees'] for r in rows),
        'decor': sum(r['decor'] for r in rows),
        'features': sum(r['features'] for r in rows),
    }
    return {'cells': rows, 'totals': totals}


def format_cells_above_ghost(report: dict[str, Any]) -> str:
    """Human text for :func:`cells_above_ghost` (purge counting).

    @param report: return value of :func:`cells_above_ghost`
    @returns: multi-line summary then one line per cell
    """
    t = report['totals']
    lines = [
        f"cells: {t['cells']}",
        f"ground: {t['ground']}  trees: {t['trees']}  decor: {t['decor']}  "
        f"features: {t['features']}",
    ]
    for r in report['cells']:
        lines.append(
            f"{r['cell']}: ground={r['ground']} trees={r['trees']} "
            f"decor={r['decor']} features={r['features']}"
        )
    return '\n'.join(lines)


def latest_entries(reg: CellRegistry, *, prefix: str = '', ghosts: bool = False) -> list:
    """The latest live (not undone) build entry of every plan, oldest first.

    @param reg: registry
    @param prefix: only plan names starting with this
    @param ghosts: include lidar ghost plans
    @returns: [EntryView, ...] in seq order
    """
    latest = {}
    for e in reg.entries():
        if e.kind == 'build' and not e.undone and e.plan.startswith(prefix) and (
                ghosts or not e.pass_.startswith('ghost-')):
            latest[e.plan] = e
    return sorted(latest.values(), key=lambda e: e.seq)


def latest_cells(reg: CellRegistry | None = None, *, prefix: str = '', ghosts: bool = False) -> dict:
    """Every recorded block of the latest plan of each build, later builds win (air included).

    The journal replacement of merging every ``*-cells.json`` by mtime (site_patrol,
    door_audit, osm_footprints).

    @param reg: registry (default: view registry of the active world)
    @param prefix: only plans whose name starts with this
    @param ghosts: include lidar ghost plans (default no: grey massing is not a build)
    @returns: {(x, y, z): (plan, state)}
    """
    reg = reg or view_registry()
    out: dict = {}
    for e in latest_entries(reg, prefix=prefix, ghosts=ghosts):
        for pos, st in (reg.recorded(e.plan) or {}).items():
            out[pos] = (e.plan, st)
    return out


def _ground_floating(reg, cell) -> list:
    """Floating ground columns in a cell with generated ground, each with whose it is and its clear (task 297).

    @returns: ``[{'column', 'surface_y', 'belongs', 'owner', 'clear'}]``
    """
    from ground_float_audit import audit, clear_command
    return [{'column': [r['x'], r['z']], 'surface_y': r['surface_y'], 'belongs': r['belongs'],
             'owner': r['owner'], 'clear': clear_command(reg, cell, r)}
            for r in audit(reg, [cell])[tuple(cell)]]


def _format_status(reg: CellRegistry, cid: str | None, *, policy=None) -> str:
    lines = []
    cur = reg.marker_cell()
    lines.append(f'current_cell: {cellmath.cell_id(cur) if cur else "(none)"}')
    if cid is None:
        views = reg.view()
        lines.append(f'registered_cells: {len(views)}')
        lines.append(f'registered_features: {len(feature_cells(reg))}')
        flying = [e for e in reg.entries() if e.status == 'begun']
        lines.append(f'in_flight: {len(flying)}')
        return '\n'.join(lines)
    v = reg.cell(cellmath.parse_cell(cid))
    lines.append(f'cell {cid}:')
    lines.append(f'  ground={v.ground} trees={v.trees} decor={v.decor} labels={v.labels} '
                 f'marker={"up" if v.marker else "none"} hold={v.hold!r}')
    if policy is None:
        from readiness_evidence import policy_for
        policy = policy_for(reg)
    readiness = policy.check(v.cell)
    lines.append(f"  empty={is_empty(v)} done={readiness['complete']} journal_done={v.done}")
    for blocker in readiness['blockers']:
        lines.append(f'  not complete: {blocker}')
    if readiness.get('candidates'):
        from registry_next import describe_uncovered
        lines.append('  not complete: ' + describe_uncovered(readiness['candidates']))
    for line in deferred_group_lines(readiness.get('deferred', [])):
        lines.append(f'  not complete: {line}')
    for warning in readiness.get('warnings', []):
        lines.append(f'  warning: {warning}')
    for layer in ('trees', 'decor', 'labels'):
        if getattr(v, layer) and not readiness.get(f'{layer}_done', readiness.get(f'{layer}_current')):
            from cell_readiness import invalid_layer_text
            lines.append('  not complete: ' + invalid_layer_text(layer, readiness.get('layer_states', {}).get(layer, {})))
    from cell_readiness import declined_streams, stream_command, stream_text
    for way, reason in sorted(declined_streams(reg, v.cell).items()):
        lines.append(f'  stream {way}: declined ({reason})')
    for step in readiness.get('streams', []):
        lines.append(f'  not complete: {stream_text(step)}')
        if step['status'] == 'pending':
            lines.append(f'    clear: {stream_command(v.cell)}')
    not_built_yet = readiness.get('not_built_yet', {})
    skipped = {f'feature {fid}=planned' for fid in not_built_yet}
    left = [reason for reason in v.left if reason not in skipped]
    lines.append(f'  left: {", ".join(left) if left else "(nothing)"}')
    for f in v.features:
        if f.id in not_built_yet:
            lines.append(f'  feature {f.id}: not built yet ({not_built_yet[f.id]})')
            continue
        covering = f' (covered by built plan {f.covered_by})' if f.covered_by else ''
        lines.append(f'  feature {f.id}: {f.status}{covering}')
        if f.retirement:
            from plan_lifecycle import retirement_reason, retirement_task
            lines.append('    ' + retirement_reason(f.retirement))
            lines.append('    clear: ' + retirement_task(reg, v.cell, f.id, f.retirement)['command'])
        from build_evidence import status_lines
        lines.extend(f'    {line}' for line in status_lines(reg, f.id))
    for plan in v.streams:
        lines.append(f'  stream water {plan}: built')
    # #142 / #154: unbuilt footprint (incl. portals left inside a built outline)
    try:
        from site_status import cell_footprint, format_footprint
        fp = cell_footprint(cellmath.parse_cell(cid))
        if fp.get('built_area') or fp.get('unbuilt_area'):
            lines.append(f'  footprint {format_footprint(fp)}')
    except (OSError, ValueError, KeyError, RuntimeError, SystemExit, ImportError):
        pass
    for n in v.notes:
        label = 'coverage warning' if n.kind == 'coverage' else n.kind
        lines.append(f'  {label} {n.ref}: {n.body}')
    return '\n'.join(lines)


def candidate_plan_id(item: dict[str, Any]) -> str:
    """Stable feature plan id for a ``propose-features`` candidate (#128).

    Buildings and water bodies (#148) use the first vector-map ref (e.g. ``w93729745``
    or ``water_<x>_<z>``); one cell's clip of a water body over cell lines keeps the
    per-cell ``id`` it was proposed with (``w93729745_63_m45``, #321). Touching non-house groups (#328) use the lowest ref among
    the group's ways. Houses use ``houses_<street_slug>`` when a street is known,
    else ``houses_`` plus sorted refs. Build specs should reuse this id as ``name`` so
    the plan matches the Build.

    @param item: one dict from :func:`propose_feature_candidates`
    @returns: feature plan id for a ``plan_feature`` note ``ref``
    @raises RegistryError: when the candidate has no refs to key on
    """
    import re
    if item.get('kind') == 'railway':
        from railway_feature import feature_name
        return feature_name(item['cell'])
    from feature_kinds import FEATURE_KINDS
    if FEATURE_KINDS.get(item.get('kind'), {}).get('combined'):
        from crossing_feature import feature_name
        return feature_name(item['kind'], item['cell'], item['n'])
    refs = [str(r) for r in (item.get('refs') or []) if r]
    if not refs:
        raise RegistryError(f'candidate {item.get("label")!r} has no refs for a plan id')
    if item.get('kind') == 'houses':
        street = (item.get('street') or '').strip()
        if street:
            slug = re.sub(r'[^a-z0-9]+', '_', street.lower()).strip('_') or 'unnamed'
            return f'houses_{slug}'
        return 'houses_' + '_'.join(sorted(refs))
    if item.get('kind') == 'group':
        return min(refs)
    if item.get('kind') == 'water_body' and item.get('clip') and item.get('id'):
        return str(item['id'])
    return refs[0]


def feature_plan_ids(reg: CellRegistry) -> set[str]:
    """Every feature plan id currently on any cell (planned or built).

    @param reg: registry
    @returns: plan ids from every cell view
    """
    return {f.id for v in reg.view().values() for f in v.features}


def plan_ids_for_candidates(reg: CellRegistry, cell: tuple[int, int],
                            items: list[dict[str, Any]]) -> list[str]:
    """Plan id for each candidate, keeping distinct building groups of one street apart.

    ``candidate_plan_id`` keys a house group by street, so two groups on one street
    collide. New street groups always take ``houses_<street>_<lowest ref>`` (stable while
    the group's buildings are unchanged, so re-runs and dismissals hold). That way a plan
    prepare just wrote is never a specless bare id that later looks like unresolved legacy,
    and a second group on the same street can be recorded before the first has a build
    spec (#233). An already-planned or dismissed bare street id whose hand-off spec lists
    every ref of the candidate still means that plan. A dismissal covers those recorded
    refs, not every group sharing the street (#492). A specless bare street id is not reused: the
    candidate gets a suffixed id so callers can flag the bare plan as ambiguous legacy
    without inventing a second claim on the same id. Once that specless legacy plan is
    dismissed, only its opaque id is retired: there are no recorded refs to infer coverage
    from, so newly identified groups remain eligible. Unresolved active legacy plans still
    block candidates through :func:`drop_unresolved_legacy_houses`.

    @param reg: registry
    @param cell: (tx, tz)
    @param items: candidates from :func:`propose_feature_candidates`
    @returns: plan ids, parallel to ``items``
    """
    bases = [candidate_plan_id(i) for i in items]
    streets = [i.get('kind') == 'houses' and bool((i.get('street') or '').strip()) for i in items]
    known = feature_plan_ids(reg)
    dismissed = reg.plan_dismissed_ids(cell)
    out: list[str] = []
    for item, base, is_street in zip(items, bases, streets):
        if not is_street:
            out.append(base)
            continue
        refs = {plan_refs.norm_ref(r) for r in item['refs'] if r}
        if base in known or base in dismissed:
            covered = plan_refs.spec_refs(reg.root, base)
            if covered is not None and refs <= covered:
                out.append(base)
                continue
        out.append(f'{base}_{min(refs)}')
    return out


def _unresolved_legacy_house_pids(reg: CellRegistry, item: dict[str, Any], fid: str,
                                  known: set[str]) -> list[str]:
    """Specless house plan ids that make this candidate an unresolved legacy match (#233).

    Warns only for a real collision with this candidate: a specless bare street id this
    candidate was not assigned (prepare did not just create it under ``fid``), or a specless
    ``houses_<street>_<ref>`` whose trailing name ref sits in the candidate's refs and is not
    merely this candidate's own assigned (already prepared) id. An unrelated prepared group on
    the same street is not legacy ambiguity.

    @param reg: registry
    @param item: ``kind: houses`` candidate
    @param fid: plan id :func:`plan_ids_for_candidates` assigns this item
    @param known: every feature plan id on the registry
    @returns: colliding specless plan ids (may be empty)
    """
    from plan_refs import NAME_REF
    base = candidate_plan_id(item)
    refs = {plan_refs.norm_ref(r) for r in (item.get('refs') or ()) if r}
    out: list[str] = []
    # Same exemption as the suffixed loop: the candidate's own assigned id is not legacy.
    if base in known and base != fid and plan_refs.spec_refs(reg.root, base) is None:
        out.append(base)
    for pid in known:
        if pid == fid or not pid.startswith(f'{base}_'):
            continue
        if plan_refs.spec_refs(reg.root, pid) is not None:
            continue
        m = NAME_REF.search(pid)
        if m and m.group(1) in refs:
            out.append(pid)
    return out


def ambiguous_legacy_house_plans(reg: CellRegistry, cell: tuple[int, int],
                                 items: list[dict[str, Any]]) -> list[str]:
    """Warnings for house candidates that collide with a street plan that has no readable refs.

    A bare ``houses_<street>`` plan, or a specless ``houses_<street>_<ref>`` whose name ref
    lands in the candidate group, cannot be matched to buildings safely. Callers must not
    record another plan for those candidates and must not treat them as silently covered
    (#233). A plan this tool just prepared under the candidate's assigned id is not legacy.

    @param reg: registry
    @param cell: (tx, tz) — reserved for symmetry with other plan helpers; ids are world-wide
    @param items: house (and other) candidates after coverage filtering
    @returns: warning strings, one per ambiguous candidate/plan pair
    """
    known = feature_plan_ids(reg)
    warnings: list[str] = []
    for item, fid in zip(items, plan_ids_for_candidates(reg, cell, items)):
        if item.get('kind') != 'houses':
            continue
        for pid in sorted(set(_unresolved_legacy_house_pids(reg, item, fid, known))):
            warnings.append(
                f'ambiguous legacy plan {pid}: no readable handoff spec; audit refs {item.get("refs")}')
    return warnings


def drop_unresolved_legacy_houses(reg: CellRegistry, cell: tuple[int, int],
                                  items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Candidates minus house groups blocked by an unresolved specless legacy plan (#233).

    @param reg: registry
    @param cell: (tx, tz)
    @param items: candidates after coverage filtering
    @returns: items that may still be recorded or proposed
    """
    return partition_legacy_candidates(reg, cell, items)['eligible']


def unresolved_legacy_nonhouses(reg: CellRegistry, cell: tuple[int, int],
                               items: list[dict[str, Any]]) -> dict[str, set[str]]:
    """Map candidate refs to old combined reservations whose membership is unknown.

    Old notes stored only ``<tag> (N buildings)`` and the lowest ref. Current
    touching components locate possible members, never establish coverage. Work
    across all capped chunks before removing covered refs, so the old anchor
    protects every chunk. Without that anchor, same-tag candidates remain an
    explicit uncertainty rather than silently acquiring invented membership.

    @param reg: registry
    @param cell: cell being proposed
    @param items: complete candidates before ref coverage removes old anchors
    @returns: refs with colliding legacy plan ids; these are not coverage claims
    """
    import re
    from cell_features import _split_runs, TOUCH_GAP
    collisions: dict[str, set[str]] = {}
    for other in reg.view():
        candidates = [i for i in items if i.get('kind') in ('building', 'group')
                      and (candidate_home(i) != tuple(cell) or tuple(other) == tuple(cell))]
        if not candidates:
            continue
        notes = {n['ref']: n for n in reg.notes(other, kinds=('plan_feature',))}
        legacy = {pid: match for pid, note in notes.items()
                  if (match := re.fullmatch(r'(.+) \((\d+) buildings\)', note['body']))
                  and int(match[2]) >= 2}
        if not legacy:
            continue
        active = {f.id for f in reg.cell(other).features} | reg.plan_dismissed_ids(other)
        active -= plan_refs.released_nonhouse_plans(reg, other)
        sources = plan_refs.plan_ref_sources(reg.root, active & legacy.keys(), registry=reg, cells=[other])
        for pid, match in legacy.items():
            if pid not in sources or sources[pid][1] in (plan_refs.SPEC_REFS, plan_refs.NOTE_REFS):
                continue
            rows = []
            for item in candidates:
                label = re.fullmatch(r'(.+) \((\d+) buildings\)', item.get('label', ''))
                tag = item.get('building') or (label[1] if label else None)
                for member in item.get('members') or []:
                    if (member['p'].get('building') or 'yes') == match[1]:
                        rows.append(member)
                if not item.get('members') and tag == match[1]:
                    rows.extend({'ref': ref, 'bbox': item['bbox']} for ref in item.get('refs', []))
            anchor = plan_refs.NAME_REF.search(pid)
            containing = [run for run in _split_runs(rows, gap=TOUCH_GAP)
                          if anchor and any(row['ref'] == anchor[1] for row in run)]
            # Missing members may already be built, splitting the original run.
            # Its count cannot identify which disconnected candidates remain.
            anchored = [row for run in containing for row in run]
            possible = anchored if len(anchored) >= int(match[2]) else rows
            for row in possible:
                collisions.setdefault(row['ref'], set()).add(pid)
    return collisions


def partition_legacy_candidates(reg: CellRegistry, cell: tuple[int, int],
                                items: list[dict[str, Any]], *,
                                nonhouse_collisions: dict[str, set[str]] | None = None
                                ) -> dict[str, list[dict[str, Any]]]:
    """Keep every unaccounted group visible: eligible to plan, or deferred by legacy ambiguity."""
    known = feature_plan_ids(reg)
    if nonhouse_collisions is None:
        nonhouse_collisions = unresolved_legacy_nonhouses(reg, cell, items)
    eligible, deferred = [], []
    for item, fid in zip(items, plan_ids_for_candidates(reg, cell, items)):
        collisions = (_unresolved_legacy_house_pids(reg, item, fid, known)
                      if item.get('kind') == 'houses' else
                      set().union(*(nonhouse_collisions.get(ref, set()) for ref in item.get('refs', []))))
        if item.get('needs_footprint'):
            deferred.append({**item, 'id': fid, 'state': 'deferred',
                             'reason': 'needs footprint: ' + ', '.join(item['needs_footprint'])})
        elif collisions:
            deferred.append({**{key: item[key] for key in ('kind', 'label', 'street', 'refs') if key in item},
                             'id': fid, 'state': 'deferred',
                             'reason': 'ambiguous legacy plan: ' + ', '.join(sorted(collisions))})
        else:
            eligible.append(item)
    return {'eligible': eligible, 'deferred': deferred}


def deferred_group_lines(groups: list[dict[str, Any]]) -> list[str]:
    """Plain names and counts for every deferred candidate group."""
    lines = []
    for item in groups:
        label = item.get('street') or item.get('label') or item.get('id') or 'unnamed group'
        count = len(item.get('refs') or [])
        unit = 'house' if item.get('kind') == 'houses' else 'feature'
        lines.append(f'{count} {unit}{"s" if count != 1 else ""} in {label}: deferred, not planned'
                     + (f' ({item["reason"]})' if item.get('reason') else ''))
    return lines


def propose_feature_candidates(cid: str) -> list[dict[str, Any]]:
    """Propose vector-map building and water-body feature candidates for a cell.

    Calls ``cell_features.missing_features`` for the cell. Errors propagate
    (no silent empty list). Landmark footprints already carry ``landmark`` /
    ``landmark_class`` from ``footprint_progress`` (#335).

    @param cid: ``tx,tz``
    @returns: list of candidate dicts from ``missing_features`` (kind/label/refs/…)
    """
    import cell_features as cf  # noqa: WPS433
    tx, tz = cellmath.parse_cell(cid)
    reg = view_registry()
    return list(cf.missing_features(tx, tz)) + typed_feature_candidates((tx, tz), reg)


def typed_feature_candidates(cell, reg):
    """Proposals for every registered typed kind, shared with readiness audits."""
    from importlib import import_module
    from feature_kinds import FEATURE_KINDS
    return [item for rule in FEATURE_KINDS.values()
            for item in import_module(rule.get('proposals', rule['module'])).proposal(cell, reg)]


def candidate_home(item: dict[str, Any]) -> tuple[int, int] | None:
    """Home cell recorded on a propose candidate.

    @param item: candidate dict (``home`` is ``[tx, tz]`` when the proposer set it)
    @returns: ``(tx, tz)``, or None when the candidate does not name a home
    """
    home = item.get('home')
    if not home or isinstance(home, str):
        return None
    return (int(home[0]), int(home[1]))


def covers_candidate(reg: CellRegistry, cell: tuple[int, int], item: dict[str, Any]) -> set[str]:
    """Plan ids and map refs that already account for ``item`` in ``cell``.

    When the candidate names this cell as its home, only a plan or dismissal in
    this cell counts. A plan or dismissal in another cell is the wrong cell and
    does not hide the feature (task 433). A candidate with no home, or whose home
    is another cell, stays covered by plans and dismissals elsewhere, so a feature
    planned in its real home is not proposed again next door (task 288).

    @param reg: registry
    @param cell: ``(tx, tz)`` being proposed
    @param item: candidate dict
    @returns: ids and refs
    """
    from cell_readiness import planned_elsewhere, planned_here
    cell = tuple(cell)
    if item.get('kind') == 'group' and item.get('members'):
        # Only a real, connected non-house run can reclaim released buildings.
        # A dismissed standalone candidate retains the deliberate exclusion.
        cells = [cell] if candidate_home(item) == cell else list(reg.view())
        out = set()
        for c in cells:
            ids = {f.id for f in reg.cell(c).features} | reg.plan_dismissed_ids(c)
            ids -= plan_refs.released_nonhouse_plans(reg, c)
            out |= plan_refs.covered_by_plans(reg.root, ids, registry=reg, cells=[c])
        return out
    here = planned_here(reg, cell)
    if candidate_home(item) == cell:
        return here
    return here | planned_elsewhere(reg, cell)


def candidate_recorded(reg: CellRegistry, cell: tuple[int, int], item: dict[str, Any],
                       fid: str) -> bool:
    """Whether ``fid`` must not be written again for ``item`` in ``cell``.

    The home cell may record a feature that is planned or dismissed only in
    another cell. A different cell still refuses an id planned anywhere, or
    dismissed in the cell being recorded. A candidate whose home is another
    cell is not recorded here.

    @param reg: registry
    @param cell: ``(tx, tz)``
    @param item: candidate dict
    @param fid: plan id
    @returns: True when record should skip it
    """
    cell = tuple(cell)
    home = candidate_home(item)
    if home is not None and home != cell:
        return True
    if (item.get('kind') == 'group' and item.get('members')
            and fid in plan_refs.released_nonhouse_plans(reg, cell)):
        return False
    on_cell = (any(f.id == fid for f in reg.cell(cell).features)
               or fid in reg.plan_dismissed_ids(cell))
    if home == cell:
        return on_cell
    return on_cell or fid in feature_plan_ids(reg)


def candidate_groups(reg: CellRegistry, cell: tuple[int, int],
                     items: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Candidates minus map-ref features already accounted for (tasks 288, 293, 233, 433).

    A feature crossing a cell line is planned once, in the cell with most of its
    columns. That home cell still proposes it when the only plan or dismissal is
    in another cell. Other cells do not re-propose a feature planned or dismissed
    in its home. A plan covers a candidate by map ref, not only by id:
    ``west_w34391673`` covers ``w34391673`` (``plan_refs``). A ``kind: group`` is
    dropped only when every ref is covered; a partial hit keeps the uncovered refs
    as building candidates (#328). House groups match the same way (#233): a
    spec-backed plan under a different id covers its ways; a partial hit keeps the
    uncovered houses. Old combined non-house notes without membership refs defer
    possible members across capped chunks, without inventing coverage (#555).

    @param reg: registry
    @param cell: (tx, tz)
    @param items: candidates from :func:`propose_feature_candidates` or readiness evidence
    @returns: eligible and deferred groups, plus any unsupported groups for display
    """
    from plan_refs import uncovered_candidates
    from combined_features import proposal_claims, landed_members
    unsupported, supported = [], []
    for item in items:
        if item.get('kind') == 'structure' and item.get('members'):
            from structure_feature import INDOOR_FOOTBRIDGE_REASON, indoor_footbridge_refs
            refs = indoor_footbridge_refs(item)
            if refs and refs == set(item['refs']):
                if (not refs <= covers_candidate(reg, cell, item)
                        and not candidate_recorded(reg, cell, item, item['id'])):
                    unsupported.append({'id': item['id'], 'refs': item['refs'],
                                        'reason': INDOOR_FOOTBRIDGE_REASON})
                continue
        supported.append(item)
    refused = [{**item, 'state': 'deferred', 'reason': item['refusal']}
               for item in supported if item.get('refusal')]
    items = [item for item in supported if not item.get('refusal')]
    items, claimed = proposal_claims(items, root=reg.root)
    regroup = []
    available = []
    identified = list(zip(items, plan_ids_for_candidates(reg, cell, items)))
    landed_by_plan = landed_members(reg, identified)
    for item, fid in identified:
        landed = landed_by_plan.get(fid, [])
        if landed:
            reason = 'owner regroup decision required; already landed: ' + '; '.join(
                row['feature'] + ' (' + ', '.join(row['refs']) + ')' for row in landed)
            regroup.append({**item, 'id': fid, 'state': 'deferred',
                            'landed_members': landed, 'reason': reason})
        else:
            available.append(item)
    items = available
    nonhouse_collisions = unresolved_legacy_nonhouses(reg, cell, items)
    out: list[dict[str, Any]] = []
    for item in items:
        covered = covers_candidate(reg, cell, item)
        # A house plan id already on the registry accounts for that whole candidate when
        # there is no hand-off ways list yet (prepare records the note before a build spec
        # exists). House plans never recover coverage from a name suffix, so this keeps a
        # just-prepared group from being re-proposed on the next run (#233). A readable
        # spec still drives partial splits.
        if item.get('kind') == 'houses':
            fid = plan_ids_for_candidates(reg, cell, [item])[0]
            if fid in covered and plan_refs.spec_refs(reg.root, fid) is None:
                continue
        out.extend(uncovered_candidates(item, covered))
    groups = partition_legacy_candidates(reg, cell, out, nonhouse_collisions=nonhouse_collisions)
    groups['deferred'].extend(regroup)
    groups['deferred'].extend(refused)
    if unsupported:
        groups['not_built_yet'] = unsupported
    if claimed:
        groups['claimed'] = claimed
    return groups


def drop_covered_candidates(reg: CellRegistry, cell: tuple[int, int],
                            items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Eligible candidates after genuine coverage and visible legacy deferrals."""
    return candidate_groups(reg, cell, items)['eligible']


def _release_stray_plan(reg: CellRegistry, home: tuple[int, int], fid: str) -> None:
    """Dismiss ``fid`` on every cell other than its home.

    The home-cell plan is the one that counts (task 433). An active plan left on
    another cell would still look like a second claim.

    @param reg: registry
    @param home: ``(tx, tz)`` that now holds the plan
    @param fid: plan id
    """
    home = tuple(home)
    for other in list(reg.view()):
        if tuple(other) == home:
            continue
        if any(f.id == fid for f in reg.cell(other).features):
            note(reg, other, 'plan_feature-dismiss',
                 'recorded in the home cell (most columns)', fid)


def record_feature_candidates(reg: CellRegistry, cid: str,
                              candidates: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Write ``plan_feature`` notes for propose-features candidates (#128).

    Skips ids already on this cell's plan, and ids dismissed in this cell, so a
    re-run of ``--record`` does not undo a deliberate dismiss here (a fresh
    ``plan_feature`` note would clear the dismissal in the note fold). A feature
    whose home is this cell is still recorded when the only plan or dismissal is
    in another cell, and that stray plan is dismissed (task 433). A candidate
    with no home is skipped when its id is planned in any cell (tasks 233, 288).
    House groups blocked by an unresolved specless legacy plan are skipped (#233).
    Map-ref coverage is applied first by :func:`drop_covered_candidates` (task 293).

    @param reg: registry
    @param cid: ``tx,tz``
    @param candidates: optional precomputed list; default loads via :func:`propose_feature_candidates`
    @returns: list of ``{id, label, kind}`` recorded (skipped when already planned or dismissed)
    """
    cell = cellmath.parse_cell(cid)
    items = candidates if candidates is not None else propose_feature_candidates(cid)
    items = drop_covered_candidates(reg, cell, items)
    released = plan_refs.released_nonhouse_plans(reg, cell) if any(i.get('members') for i in items) else set()
    released_refs = {old: plan_refs.covered_by_plans(reg.root, [old], registry=reg, cells=[cell])
                          - (set() if plan_refs.NAME_REF.fullmatch(old) else {old})
                     for old in released}
    recorded: list[dict[str, Any]] = []
    seen: set[str] = set()
    combined_refs: set[str] = set()
    from feature_kinds import combined
    for item, fid in zip(items, plan_ids_for_candidates(reg, cell, items)):
        if fid in seen or candidate_recorded(reg, cell, item, fid):
            continue
        body = str(item.get('label') or '')
        if combined(item) or item.get('kind') == 'houses':
            body += '\nrefs: ' + ','.join(sorted(item['refs']))
        note(reg, cell, 'plan_feature', body, fid)
        if item.get('kind') == 'group' and item.get('members'):
            combined_refs.update(item['refs'])
        if candidate_home(item) == cell:
            _release_stray_plan(reg, cell, fid)
        seen.add(fid)
        recorded.append({'id': fid, 'label': item.get('label'), 'kind': item.get('kind')})
    for old, refs in sorted(released_refs.items()):
        if (old not in seen and refs and refs <= combined_refs
                and any(f.id == old for f in reg.cell(cell).features)):
            note(reg, cell, 'plan_feature-dismiss', 'regrouped as combined features: ' + ', '.join(sorted(seen)), old)
    return recorded


def grow_candidates(reg: CellRegistry, *, ring: int = 2, limit: int | None = None) -> list[tuple[int, int]]:
    """Cells the journal never mentions, nearest the home cell and the seeds first (read-only).

    ``next`` only walks cells the journal mentions (``CellRegistry.view``), so growing the
    universe means preparing one of these with ``prepare --cell tx,tz --apply``. Order comes from
    :func:`cellmath.ring_candidates` with the home cell first, then each seed in cell order.

    @param reg: cell journal
    @param ring: furthest Chebyshev ring around the home cell or a seed
    @param limit: stop after this many cells
    @returns: unmentioned cells in selection order
    """
    anchors = [cellmath.home_cell()] + [c for c in reg.seeds() if c != cellmath.home_cell()]
    return cellmath.ring_candidates(anchors, reg.view().keys(), max_ring=ring, limit=limit)


def note(reg: CellRegistry, cell: tuple[int, int], kind: str, body: str = '', ref: str = '') -> None:
    """Journal one Note (marker / hold / coverage / plan_feature / review / issue facts).

    @param reg: registry
    @param cell: (tx, tz)
    @param kind: note kind (cell_journal.NOTE_KINDS)
    @param body: text
    @param ref: reference id
    """
    receipt = reg.change(Note(tuple(cell), kind, body, ref))
    if kind == 'plan_feature-dismiss':
        import active_world
        from step_log import dismiss_feature
        if active_world.WORLD_ROOT is not None and reg.dir.parent == active_world.WORLD_ROOT:
            dismiss_feature(active_world.WORLD_ROOT, ref, receipt.seq, body)


DRIFT_ORDER = ('in-flight', 'missing', 'foreign', 'mismatched', 'mismatched-undo', 'ghost-missing', 'ghost-stale')
DRIFT_NOTES = {
    'in-flight': 'an apply began and never finished (site_recover.py can also roll it back)',
    'missing': 'journal owns the block, the world has air / nothing',
    'foreign': 'journal owns the block, the world holds another block',
    'mismatched': 'an apply finished mismatched; preflight blocks its cell while it owns a position '
                  'or cleared space',
    'mismatched-undo': 'an undo finished mismatched; the plans are not voided until its blocks read back',
    'ghost-missing': 'frontier cell lacks ghost ground / features',
    'ghost-stale': 'ghost features still inside a real feature footprint',
}
RECONCILE_HELP = ('compare the journal with the blocks; dry run unless --fix. '
                  'site_recover = resolve an interrupted apply (land or roll back); '
                  'reconcile = detect and repair drift forward')


def mismatch_next_step(item, fix: bool, registry) -> str:
    """The sanctioned next command for a mismatched entry that reconcile did not clear.

    @param item: a ``mismatched`` DriftItem
    @param fix: the run was a ``--fix`` run
    @param registry: the journal that produced the drift
    @returns: one line naming the command
    """
    plan = item.plans[0] if item.plans else '?'
    cells = ' '.join(cellmath.cell_id(c) for c in item.cells)
    if not fix:
        return (f'clear with: {cellmath.cell_command("reconcile", item.cell, options="--fix")} (the entry also touches cell(s) {cells}; '
                'name them all if positions differ there)')
    from cell_readiness import reapply_command
    reapply = reapply_command(plan, item.layer, item.owner or item.cell, registry=registry)
    return (f'still mismatched after repair ({item.count} position(s) differ now; cells {cells}). Next: '
            f'reconcile the other cell(s) above if they drifted, or redo the plan past its own mismatch: {reapply}')


def mismatched_undo_next_step(item, fix: bool) -> str:
    """The sanctioned next command for a mismatched undo.

    @param item: a ``mismatched-undo`` DriftItem
    @param fix: the run was a ``--fix`` run
    @returns: one line naming the command
    """
    if not fix and not item.count:
        command = cellmath.cell_command('reconcile', *item.cells, options='--fix')
        return f'the blocks now read back; land the undo with: {command}'
    again = '; '.join(
        f'python3 scripts/site_lock.py --world <world> run reconcile {shlex.quote("undo " + plan)} -- '
        f'python3 scripts/element_undo.py --world <world> {shlex.quote(plan)} --apply' for plan in item.plans)
    also = (f' (this also removes the newer build of {", ".join(item.newer)}; re-lay it afterwards)'
            if item.newer else '')
    return (f'{item.count} position(s) do not read back; reconcile never re-writes a mismatched undo. '
            f'Next: run the undo again{also}: {again}')


def format_drift(drift, *, registry, fix: bool = False) -> str:
    """Human report of a :class:`cell_journal.Drift`, grouped by kind.

    @param drift: result of ``CellRegistry.reconcile``
    @param fix: the run was a ``--fix`` run (marks each cell fixed / still drifting)
    @param registry: the journal that produced the drift
    @returns: report text
    """
    grass_notes = tolerance_notes(0, drift.dirt_grass)
    if not drift.items and not drift.upgraded:
        return '\n'.join(['reconcile: clean (the journal matches the blocks)', *grass_notes])
    cleared = [f'{plan} (seq {seq})' for plan, seq in drift.cleared]
    lines = []
    for kind in DRIFT_ORDER:
        items = drift.by_kind(kind)
        if not items:
            continue
        lines.append(f'{kind}: {sum(i.count for i in items)} in {len(items)} cell(s), {DRIFT_NOTES[kind]}')
        for i in sorted(items, key=lambda i: (i.cell, i.seq)):
            tag = (' [fixed]' if i.fixed else ' [NOT fixed]') if fix else ''
            notes = tolerance_notes(i.flowing_water, 0, i.fluids)
            if i.count or i.kind != 'in-flight':
                what = f'{i.count} position(s)'
            else:
                what = 'every planned block is present' + (' or accepted by tolerance' if notes or i.dirt_grass else '')
            lines.append(f'  {cellmath.cell_id(i.cell)}  {what}  plans {", ".join(i.plans) or "-"}'
                         f'{f"  seq {i.seq}" if i.seq else ""}{tag}')
            lines.extend(f'      {note}' for note in notes)
            for pos, (want, got) in list(i.sample.items())[:3]:
                lines.append(f'      {pos}: want {want}, got {got}')
            if i.kind == 'mismatched':
                lines.append('      ' + mismatch_next_step(i, fix, registry))
            elif i.kind == 'mismatched-undo':
                lines.append('      ' + mismatched_undo_next_step(i, fix))
    left = [i for i in drift.items if not i.fixed]
    if drift.upgraded:
        lines.append(f'upgraded {drift.upgraded} mismatched entr{"y" if drift.upgraded == 1 else "ies"} to landed: '
                     + ', '.join(cleared) + ' (preflight no longer blocks on it)')
        lines.extend(f'  {note}' for note in tolerance_notes(drift.flowing_water, 0, drift.fluids))
    lines.extend(grass_notes)
    if fix:
        lines.append(f'repaired {len(drift.items) - len(left)} of {len(drift.items)} finding(s)'
                     + ('; journalled signs/entities are re-written with the blocks' if drift.items else ''))
    else:
        lines.append(f'{len(drift.items)} finding(s); dry run, nothing changed. Re-run with --fix to repair over MCP')
    return '\n'.join(lines)


def run_reconcile(root: Path | None, cells: list[str], fix: bool) -> int:
    """The ``reconcile`` command: report drift, and with ``fix`` repair it over MCP.

    Dry run reads the saved world through a read-only registry; ``fix`` goes through
    ``site_kit.live_session`` (region gate and lock).

    @param root: world root (None: active world)
    @param cells: ``tx,tz`` specs (empty: every cell the journal mentions)
    @param fix: repair what is found
    @returns: 0 when nothing is left drifting, 1 otherwise
    """
    import site_kit
    scope = [cellmath.parse_cell(c) for c in cells] or None
    if fix:
        import mask_undo
        reg, writer = site_kit.live_session(root=root)
        drift = reg.reconcile(scope, fix=True, apply=writer,
                              on_undo_land=lambda e: mask_undo.finish_journal_undo(e, registry=reg))
    else:
        reg = open_registry(root, blocks=site_kit.disk_blocks())
        drift = reg.reconcile(scope)
    print(format_drift(drift, registry=reg, fix=fix))
    if not drift.items:
        return 0
    return 0 if fix and drift.clean else 1


def main(argv: list[str] | None = None) -> int:
    """Management CLI for the cell registry.

    @param argv: optional argv override
    @returns: exit code
    """
    ap = make_parser(__doc__)
    add_world_arg(ap)
    ap.add_argument('--root', type=Path, default=None,
                    help='registry root override (default: active world)')
    sub = ap.add_subparsers(dest='cmd', required=True)

    p = sub.add_parser('status', help='print registry summary or one cell')
    p.add_argument('--cell', default=None, help='tx,tz')

    for command in ('check', 'prepare'):
        p = sub.add_parser(command, help='read-only named-cell readiness' if command == 'check'
                           else 'report local preparation; --apply repairs under the world lock')
        p.add_argument('--cell', required=True, help='tx,tz; independent of queue order')
        p.add_argument('--json', action='store_true')
        if command == 'check':
            p.add_argument('--operation', choices=('build', 'ground', 'feature', 'trees', 'decor', 'labels'), default='build')
        else:
            p.add_argument('--apply', action='store_true')
            p.add_argument('--owner', default=None, help='lock owner (default: prepare-<pid>)')
            p.add_argument('--evidence-only', action='store_true',
                           help='cross-cell neighbour: check evidence only; records no feature plans (task 292)')
            p.add_argument('--feature', default=None, metavar='ID',
                           help='journalled railway, structure or station feature this cell serves; no aerial coverage required')

    p = sub.add_parser('clear-dirty', help='owner verdict: inspected dirty layers, fine as built')
    p.add_argument('--cell', required=True)
    p.add_argument('--layers', required=True, help='trees,decor,labels; explicit owner inspection required')

    p = sub.add_parser('above-ghost',
                       help='list cells with anything above ghost and count each kind (#135)')
    p.add_argument('--json', action='store_true', help='print JSON report')

    p = sub.add_parser('query', help='query a feature or what is left in a cell')
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument('--feature', help='feature id (build slug)')
    g.add_argument('--cell', help='tx,tz')

    p = sub.add_parser('propose-features', help='list vector-map feature candidates for a cell')
    p.add_argument('--cell', required=True)
    p.add_argument('--record', action='store_true',
                   help='journal plan_feature notes for each candidate (#128)')

    p = sub.add_parser('duplicate-plans',
                       help='read-only: plan notes whose map ref another plan already covers (task 293)')
    p.add_argument('--json', action='store_true', help='print JSON rows')

    p = sub.add_parser('hold', help='set or clear a cell hold')
    hold_sub = p.add_subparsers(dest='hold_cmd', required=True)
    ps = hold_sub.add_parser('set')
    ps.add_argument('cell')
    ps.add_argument('--reason', required=True)
    pc = hold_sub.add_parser('clear')
    pc.add_argument('cell')

    p = sub.add_parser('dismiss-coverage', help='dismiss a vector-map coverage warning')
    p.add_argument('cell')
    p.add_argument('--warning-id', required=True)
    p.add_argument('--reason', required=True)

    p = sub.add_parser('dismiss-clip-coverage', help='accept incomplete vector-map query coverage')
    p.add_argument('cell')
    p.add_argument('--reason', required=True)

    for command, text in (('dismiss-stream', 'decline a mapped stream in a cell: no water step there (#739)'),
                          ('restore-stream', 'take back a declined mapped stream (#739)')):
        p = sub.add_parser(command, help=text)
        p.add_argument('cell')
        p.add_argument('--way', required=True, help='map way id of the waterway line (w123 or 123)')
        p.add_argument('--reason', required=True)

    p = sub.add_parser('allow-ground-first', help='owner override: ground may land before the cell\'s planned features (#631)')
    p.add_argument('cell')
    p.add_argument('--authorized-by', required=True, help="the owner's words giving the go-ahead, quoted")
    p.add_argument('--reason', required=True)

    p = sub.add_parser('dismiss-feature', help='dismiss a planned feature from the cell plan (#128)')
    p.add_argument('cell')
    p.add_argument('--feature', required=True, help='feature plan id')
    p.add_argument('--reason', required=True)

    p = sub.add_parser('approve-deferred',
                       help='owner approval of a cell\'s deferred house groups, once, in a terminal (task 553)')
    p.add_argument('cell')

    p = sub.add_parser('note', help='journal a review note (e.g. trees over roof resolved)')
    p.add_argument('cell')
    p.add_argument('--kind', choices=('review', 'plan_feature'), default='review',
                   help='plan_feature plans a saved combined feature on its home cell (structure or station), '
                        'or restores a feature plan dismissed from this cell')
    p.add_argument('--ref', required=True, help='note id, e.g. trees-over-roof:x0,z0,x1,z1, or the structure plan name')
    p.add_argument('--body', default='', help='text (the reason)')

    p = sub.add_parser('approve', help='record which layers the owner approved on a cell (#327)')
    p.add_argument('cell')
    p.add_argument('--layers', required=True, metavar='L,L',
                   help='comma-separated, from ' + ', '.join(APPROVAL_LAYERS) + '; replaces the earlier approval')

    p = sub.add_parser('next', help='print the next undone registry work item')
    p.add_argument('--exclude-cell', action='append', default=[], metavar='TX,TZ',
                   help='run-local exclusion; repeat for each blocked cell')
    p.add_argument('--cell', metavar='TX,TZ',
                   help='only this cell: what next would do there (read-only)')

    p.add_argument('--progress', action='store_true',
                   help='flushed readiness scan progress on stderr (about every 5 seconds)')

    p = sub.add_parser('grow-candidates',
                       help='read-only: unmentioned cells nearest home and the seeds, to prepare when next has no work')
    p.add_argument('--ring', type=int, default=2, help='furthest ring around home or a seed (default 2)')
    p.add_argument('--limit', type=int, default=None, help='stop after this many cells')
    p.add_argument('--json', action='store_true')

    p = sub.add_parser('verify', help='registry integrity report (exit 1 on errors)')
    p.add_argument('--json', action='store_true', help='print JSON report')
    p.add_argument('--check-world', action='store_true',
                   help='also check region files for non-empty cells')

    p = sub.add_parser('reconcile', help=RECONCILE_HELP, description=RECONCILE_HELP)
    p.add_argument('cells', nargs='*', metavar='CELL', help='tx,tz (default: every cell in the journal)')
    p.add_argument('--fix', action='store_true',
                   help='re-commit recorded plans over MCP (needs the lock and the region gate); block cells only')

    args = ap.parse_args(argv)
    root = activate_world_from_args(args)
    from step_log import run_cli

    return run_cli(__file__, lambda: _dispatch(args), argv, root=root)


def _dispatch(args):
    """Execute parsed arguments; keep returned failures inside the log boundary."""
    if args.cmd == 'reconcile':
        try:
            return run_reconcile(args.root, args.cells, args.fix)
        except (CellJournalError, OSError, ValueError, LookupError, RuntimeError, ImportError, SystemExit) as exc:
            print(f'registry error: {exc}', file=sys.stderr)
            return 2
    root = registry_root(args.root)
    reg = view_registry(root)

    try:
        if args.cmd == 'clear-dirty':
            import site_lock
            if not os.environ.get('SITE_OWNER'):
                command = [sys.executable, str(Path(__file__).resolve()), '--world', args.world]
                if args.root:
                    command += ['--root', str(args.root)]
                command += ['clear-dirty', *cellmath.cell_option(args.cell).split(), '--layers', args.layers]
                return site_lock.run(f'inspect-{os.getpid()}', f'inspect dirty layers {args.cell}', command)
            site_lock.check()
            from readiness_evidence import policy_for
            from cell_readiness import format_readiness
            report = policy_for(reg).clear_dirty(cellmath.parse_cell(args.cell), args.layers.split(','))
            print(format_readiness(report))
            return 0

        if args.cmd in ('check', 'prepare'):
            from cell_readiness import format_readiness
            from readiness_evidence import policy_for
            cell = cellmath.parse_cell(args.cell)
            if args.cmd == 'prepare' and args.feature:
                from cell_readiness import feature_evidence_kind
                if not feature_evidence_kind(reg, args.feature):
                    from feature_kinds import feature_identity
                    identity = feature_identity(args.feature)
                    guidance = ''
                    if identity is not None:
                        kind, home = identity
                        if kind == 'railway':
                            action = (f'propose-features {cellmath.cell_option(home)} --record '
                                      '(also records other eligible features in that cell)')
                        else:
                            action = cellmath.cell_command(
                                'note', home, options=f'--kind plan_feature --ref {args.feature} --body "<label>"')
                        guidance = (f'; record its home-cell plan first: cell_registry.py --world {args.world} '
                                    + action + ', then retry prepare')
                    raise RegistryError(f'--feature {args.feature}: not a typed feature planned in the journal '
                                        '(railway, structure, station)' + guidance)
            if args.cmd == 'prepare' and args.apply:
                import site_lock
                held = site_lock.read()
                # A SITE_OWNER with no fresh lock of its own holds nothing: lock here too (#700).
                if not (site_lock.fresh(held) and held['owner'] == os.environ.get('SITE_OWNER')):
                    owner = args.owner or f'prepare-{os.getpid()}'
                    command = [sys.executable, str(Path(__file__).resolve()), '--world', args.world]
                    if args.root:
                        command += ['--root', str(args.root)]
                    command += ['prepare', *cellmath.cell_option(args.cell).split(), '--apply']
                    if args.evidence_only:
                        command.append('--evidence-only')
                    if args.feature:
                        command += ['--feature', args.feature]
                    if args.json:
                        command.append('--json')
                    return site_lock.run(owner, f'prepare cell {args.cell}', command)
            policy = policy_for(reg)
            if args.cmd == 'check':
                report = policy.check(cell, args.operation)
                if report.get('ground') == 'generated':
                    report['ground_floating'] = _ground_floating(reg, cell)
                rows = overlap_rows(reg, cellmath.cell_id(cell), landed_overlaps(reg),
                                    [f.id for f in reg.cell(cell).features if f.status != 'built'])
                if rows:
                    report['overlaps'] = rows       # informational: ready and the exit code are unchanged
            else:
                from cell_preparation import prepare_cell
                report = prepare_cell(reg, policy.evidence, cell, apply=args.apply,
                                      evidence_only=args.evidence_only, feature=args.feature)
            print(json.dumps(report, indent=2, sort_keys=True) if args.json else format_readiness(report))
            return 0 if report['ready'] else 1

        if args.cmd == 'status':
            print(_format_status(reg, args.cell))
            return 0

        if args.cmd == 'above-ghost':
            report = cells_above_ghost(reg)
            if args.json:
                print(json.dumps(report, indent=2, sort_keys=True))
            else:
                print(format_cells_above_ghost(report))
            return 0

        if args.cmd == 'query':
            if args.feature:
                feat = feature_cells(reg).get(args.feature)
                if feat is None:
                    print(f'feature {args.feature}: not in the journal', file=sys.stderr)
                    return 1
                print(json.dumps({'id': args.feature, **feat}, indent=2, sort_keys=True))
                print(f'built: {feat.get("status") == "built"}')
                return 0
            print(_format_status(reg, args.cell))
            return 0

        if args.cmd == 'propose-features':
            from cell_features import clip_coverage
            fraction = clip_coverage(cellmath.parse_cell(args.cell))
            print(json.dumps({'cell': args.cell, 'clip_coverage': fraction,
                              'kind': 'clip-query-coverage'}, sort_keys=True))
            groups = candidate_groups(reg, cellmath.parse_cell(args.cell),
                                      propose_feature_candidates(args.cell))
            items = groups['eligible']
            for claim in groups.get('claimed', []):
                print(claim['reason'])
            for line in deferred_group_lines(groups['deferred']):
                print(line)
            for item in groups.get('not_built_yet', []):
                print(f"{item['id']}: not built yet ({item['reason']})")
            for item in items:
                print(json.dumps(item, sort_keys=True, default=_json_default))
            if args.record:
                recorded = record_feature_candidates(reg, args.cell, items)
                for rec in recorded:
                    print(f"recorded plan_feature {rec['id']}: {rec.get('label')}")
                if not recorded and items:
                    print('recorded: (all candidates already on the cell plan)')
                elif not items:
                    print('recorded: (no candidates)')
            return 0

        if args.cmd == 'duplicate-plans':
            rows = duplicate_plans(reg)
            print(json.dumps(rows, indent=2, sort_keys=True) if args.json else format_duplicate_plans(rows))
            return 0

        if args.cmd == 'hold':
            cell = cellmath.parse_cell(args.cell)
            if args.hold_cmd == 'set':
                note(reg, cell, 'hold', args.reason)
                print(f'hold set on {args.cell}: {args.reason}')
            else:
                note(reg, cell, 'hold', '')
                print(f'hold cleared on {args.cell}')
            return 0

        if args.cmd == 'dismiss-coverage':
            note(reg, cellmath.parse_cell(args.cell), 'coverage-dismiss', args.reason, args.warning_id)
            print(f'dismissed {args.warning_id} on {args.cell}')
            return 0

        if args.cmd == 'dismiss-clip-coverage':
            from cell_features import clip_coverage
            cell = cellmath.parse_cell(args.cell)
            if clip_coverage(cell) >= 1:
                raise RegistryError(f'no incomplete clip query coverage on {args.cell}')
            from readiness_evidence import policy_for
            facts = policy_for(reg).evidence.facts(cell)
            note(reg, cell, 'clip_coverage-dismiss', args.reason,
                 facts.get('map_revision', facts['revision']))
            print(f'dismissed clip query coverage on {args.cell}: {args.reason}')
            return 0

        if args.cmd in ('dismiss-stream', 'restore-stream'):
            cell = cellmath.parse_cell(args.cell)
            way = 'w' + args.way.removeprefix('w')
            if args.cmd == 'dismiss-stream':
                from stream_water import open_waterways
                try:
                    ways = [f'w{ref}' for ref in open_waterways(cell)]
                except (OSError, ValueError, LookupError) as exc:
                    raise RegistryError(f'map read error, nothing recorded: {exc}') from exc
                if way not in ways:
                    raise RegistryError(f'no open mapped waterway {way} reaches {args.cell}; '
                                        f'there are: {", ".join(ways) or "none"}')
            kind = 'stream_dismiss' if args.cmd == 'dismiss-stream' else 'stream_restore'
            note(reg, cell, kind, args.reason, way)
            print(f'{"declined" if args.cmd == "dismiss-stream" else "restored"} stream {way} '
                  f'on {args.cell}: {args.reason}')
            if args.cmd == 'dismiss-stream':
                from cell_journal import is_stream_water
                for plan in sorted({e.plan for e in reg.entries(cells=[cell]) if e.kind == 'build' and not e.undone
                                    and e.status != 'abandoned' and is_stream_water(e) and e.meta.get('way') == way}):
                    print(f'  water already built by {plan} stays; to remove it: '
                          f'python3 scripts/element_undo.py --world {args.world} {plan} --apply')
            return 0

        if args.cmd == 'allow-ground-first':
            cell = cellmath.parse_cell(args.cell)
            pending = sorted(f.id for f in reg.cell(cell).features
                             if f.status not in ('built', 'retired-candidate'))
            if not pending:
                raise RegistryError(f'no planned features are waiting on {args.cell}; ground needs no override')
            note(reg, cell, 'ground_order-override', f'owner said: {args.authorized_by}; {args.reason}',
                 ','.join(pending))
            print(f'ground may land before {len(pending)} planned feature(s) on {args.cell}: {", ".join(pending)}')
            return 0

        if args.cmd == 'dismiss-feature':
            note(reg, cellmath.parse_cell(args.cell), 'plan_feature-dismiss',
                 args.reason, args.feature)
            print(f'dismissed feature {args.feature} on {args.cell}: {args.reason}')
            return 0

        if args.cmd == 'approve-deferred':
            import deferred_approvals
            cell = cellmath.parse_cell(args.cell)
            cid = f'{cell[0]},{cell[1]}'
            # The apply gate reads this same readiness report, so the digests agree.
            from readiness_evidence import policy_for
            report = policy_for(reg).check(cell, inspect_candidates=True)
            groups = [{'cell': cid, **item} for item in report.get('deferred', [])]
            if not groups:
                print(f'{cid}: no deferred groups, nothing to approve')
                return 0
            for line in deferred_group_lines(groups):
                print(f'  {line}')
            if not (sys.stdin.isatty() and sys.stdout.isatty()):
                print('approve-deferred needs an interactive terminal: the owner types the answer. '
                      'Nothing recorded.', file=sys.stderr)
                return 2
            try:
                answer = input(f'Approve applies in {cid} with these groups left unbuilt and unplanned? [yes/no] ')
            except EOFError:
                answer = ''
            if answer.strip().lower() != 'yes':
                print('Not approved. Nothing recorded.')
                return 1
            row = deferred_approvals.record(cid, groups)
            print(f'approved {cid}: {row["groups"]} groups, {row["houses"]} houses ({row["digest"]}); '
                  f'valid until that cell\'s deferred groups change')
            return 0

        if args.cmd == 'note':
            if (args.kind == 'plan_feature'
                    and args.ref not in reg.plan_dismissed_ids(cellmath.parse_cell(args.cell))):
                from feature_kinds import FEATURE_KINDS, feature_identity
                identity = feature_identity(args.ref)
                if (identity is None or not FEATURE_KINDS[identity[0]]['combined']
                        or identity[1] != cellmath.parse_cell(args.cell)):
                    raise RegistryError(f'--kind plan_feature takes a combined feature plan on its home cell '
                                        f'(structure or station); {args.ref!r} is not one '
                                        f'for {args.cell}')
            note(reg, cellmath.parse_cell(args.cell), args.kind, args.body, args.ref)
            print(f'{args.kind} {args.ref} on {args.cell}')
            return 0

        if args.cmd == 'approve':
            note(reg, cellmath.parse_cell(args.cell), 'approval', args.layers.replace(' ', ''))
            print(f'approval on {args.cell}: {sorted(reg.approved_layers(cellmath.parse_cell(args.cell)))}')
            return 0

        if args.cmd == 'next':
            from registry_next import format_next, next_task
            task = next_task(reg, root=root, exclude={cellmath.parse_cell(c) for c in args.exclude_cell},
                             cell=cellmath.parse_cell(args.cell) if args.cell else None, progress=args.progress)
            print(format_next(task))
            if task is not None:
                print(json.dumps(task, indent=2, sort_keys=True))
            return 0

        if args.cmd == 'grow-candidates':
            ids = [cellmath.cell_id(c) for c in grow_candidates(reg, ring=args.ring, limit=args.limit)]
            print(json.dumps(ids) if args.json else '\n'.join(ids) if ids else 'grow-candidates: (none within ring)')
            return 0

        if args.cmd == 'verify':
            import registry_verify as RV
            report = RV.run_verify(root=root, check_world=bool(args.check_world))
            if args.json:
                print(json.dumps(report, indent=2, sort_keys=True))
            else:
                print(RV.format_report(report))
            return RV.exit_code(report)
    except (CellJournalError, OSError, ValueError, LookupError, RuntimeError, ImportError, SystemExit) as exc:
        print(f'registry error: {exc}', file=sys.stderr)
        return 2

    return 2


if __name__ == '__main__':
    raise SystemExit(main())
