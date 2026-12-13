"""Touching non-house runs that were built one plan at a time, and a regroup proposal (#567).

Cell prep plans a run of touching same-tag non-house buildings as one feature (#328, #555), but
only for buildings no plan covers. A run built one building at a time stays split: each shop is
rebuilt at its own height and party walls, roofs and corners are never designed together. This
module finds such runs and proposes one combined feature per run. It is read-only: it never
records a plan, writes a spec or touches the world. Applying a proposal means undoing the plans
it replaces and building the combined one, which is the owner's call per run.

Contact is the planner's own: same ``building=`` tag, bbox gap at most ``TOUCH_GAP``
(:func:`cell_features._split_runs`), so a run found here is a run cell prep would have grouped.

Member states, per building of a run:

* ``single``    in a landed one-way ``feature_build`` plan (can be replaced)
* ``multi``     in a landed multi-way ``feature_build`` plan (left alone)
* ``other``     covered by some build that has no replaceable recorded spec (house_build,
                railway_build, a plan without a spec file): left alone
* ``protected`` in a plan the owner approved (:func:`load_approved`): left alone, never replaced
* ``unbuilt``   covered by no build (joins the combined feature)

Approval is explicit. ``registry/approved-builds.json`` in the world names each approved plan with the
owner's reason; nothing is inferred from closed issues (a confirmed fix on a snag is not approval of the
whole building) and an agent writes an entry only on the owner's word. A protected plan is removed from
the run like a multi-way plan, so a proposal never contains or replaces it; buildings it separated stay
in one proposal only while they still touch each other.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import cell_features as CF

SINGLE, MULTI, OTHER, UNBUILT, PROTECTED = 'single', 'multi', 'other', 'unbuilt', 'protected'
APPROVED_FILE = 'approved-builds.json'
LEFT_ALONE = (MULTI, OTHER, PROTECTED)


def load_approved(root: Path | str) -> dict[str, dict[str, str]]:
    """Owner-approved plans from ``<root>/registry/approved-builds.json``.

    The file is ``{"plans": {"<plan>": {"reason": "...", "date": "YYYY-MM-DD"}}}``. A missing file
    means nothing is approved; a file that is not valid JSON of that shape is an error, because
    silently ignoring it would drop the protection.

    @param root: world root
    @returns: ``{plan: {'reason', 'date'}}``
    @raises ValueError: when the file exists but cannot be read as above
    """
    path = Path(root) / 'registry' / APPROVED_FILE
    if not path.is_file():
        return {}
    try:
        plans = json.loads(path.read_text())['plans']
        if not isinstance(plans, dict) or not all(isinstance(v, dict) for v in plans.values()):
            raise TypeError('plans must map a plan id to an object')
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ValueError(f'{path}: cannot read approved plans: {exc}') from exc
    return plans


def member_state(ref: str, way_plan: dict[str, str], plan_ways: dict[str, list[str]],
                 covered_refs: set[str], approved=frozenset()) -> tuple[str, str | None]:
    """State of one building and the plan that holds it.

    @param ref: map ref, e.g. ``w122706815``
    @param way_plan: ``{way id: plan}`` for replaceable landed plans (``plan_specs.way_plans``)
    @param plan_ways: ``{plan: [way ids]}`` of the same plans (``built_plans``)
    @param covered_refs: refs whose footprint is mostly under any feature build
    @param approved: plan ids the owner approved
    @returns: ``(state, plan or None)``
    """
    plan = way_plan.get(ref[1:]) if ref.startswith('w') else None
    if plan is not None:
        if plan in approved:
            return PROTECTED, plan
        return (SINGLE if len(plan_ways[plan]) == 1 else MULTI), plan
    if ref in covered_refs:
        return OTHER, None
    return UNBUILT, None


def find_runs(items: list[dict[str, Any]], way_plan: dict[str, str],
              plan_ways: dict[str, list[str]], covered_refs: set[str] = frozenset(),
              approved=frozenset()) -> list[dict[str, Any]]:
    """Touching same-tag non-house runs of two or more buildings that mix plans.

    A run is reported when two or more of its buildings sit in different landed plans
    (``split``), or when one plan holds some of it and other members are unbuilt (``partial``).
    A run built as one plan, or not built at all, is not reported.

    @param items: ``{'ref', 'p': {'building': tag}, 'bbox': (x0, z0, x1, z1), 'label'?}`` per building
    @param way_plan: ``{way id: plan}`` for replaceable landed plans
    @param plan_ways: ``{plan: [way ids]}`` of the same plans
    @param covered_refs: refs covered by a build that is not in ``way_plan``
    @param approved: plan ids the owner approved (members are ``protected``)
    @returns: run dicts sorted by lowest ref: ``kind``, ``tag``, ``refs``, ``members``, ``plans``
    """
    by_tag: dict[str, list] = {}
    for it in items:
        by_tag.setdefault(it['p'].get('building') or 'yes', []).append(it)
    runs = []
    for tag, members in by_tag.items():
        for run in CF._split_runs(members, gap=CF.TOUCH_GAP):
            if len(run) < 2:
                continue
            rows = []
            for it in sorted(run, key=lambda o: o['ref']):
                state, plan = member_state(it['ref'], way_plan, plan_ways, covered_refs, approved)
                rows.append({'ref': it['ref'], 'label': it.get('label') or it['ref'],
                             'state': state, 'plan': plan})
            plans = sorted({r['plan'] for r in rows if r['plan']})
            unbuilt = [r for r in rows if r['state'] == UNBUILT]
            if len(plans) >= 2:
                kind = 'split'
            elif len(plans) == 1 and unbuilt:
                kind = 'partial'
            else:
                continue
            runs.append({'kind': kind, 'tag': tag, 'refs': [r['ref'] for r in rows],
                         'members': rows, 'plans': plans})
    return sorted(runs, key=lambda r: min(r['refs']))


def regroup_proposals(runs: list[dict[str, Any]], items: list[dict[str, Any]], streets=(),
                      ) -> list[dict[str, Any]]:
    """One combined-feature proposal per part of each ``split`` run, split at the 20-building cap.

    Only one-way plans are replaced; ``multi``, ``other`` and ``protected`` members stay as they
    are, so a proposal never undoes a build it cannot rebuild from a recorded spec or one the
    owner approved. Unbuilt members of
    the same run join. A part needs at least two replaced plans, otherwise nothing is split.

    @param runs: :func:`find_runs` result
    @param items: the same items passed to :func:`find_runs` (geometry for the cap split)
    @param streets: ``OSMIndex.streets`` for the cap's street-change preference
    @returns: dicts with ``id`` (lowest ref, the cell-prep group id), ``refs``, ``tag``,
        ``replaces`` (plans to undo and supersede, sorted), ``joins`` (unbuilt refs),
        ``left_alone`` (``{'ref', 'state', 'plan'}``) and ``cell_note``
    """
    by_ref = {it['ref']: it for it in items}
    out = []
    for run in runs:
        if run['kind'] != 'split':
            continue
        state = {m['ref']: m for m in run['members']}
        left = [m for m in run['members'] if m['state'] in LEFT_ALONE]
        joinable = [by_ref[m['ref']] for m in run['members'] if m['state'] in (SINGLE, UNBUILT)]
        # Dropping left-alone members can disconnect the rest, so cluster again before the cap.
        for part in [part for connected in CF._split_runs(joinable, gap=CF.TOUCH_GAP)
                     for part in CF.capped_nonhouse_runs(connected, streets)]:
            replaces = sorted({state[o['ref']]['plan'] for o in part if state[o['ref']]['state'] == SINGLE})
            if len(replaces) < 2:
                continue
            refs = sorted(o['ref'] for o in part)
            out.append({
                'id': min(refs), 'tag': run['tag'], 'refs': refs, 'replaces': replaces,
                'joins': sorted(o['ref'] for o in part if state[o['ref']]['state'] == UNBUILT),
                'left_alone': [{'ref': m['ref'], 'state': m['state'], 'plan': m['plan']} for m in left],
                'cell_note': f'{run["tag"]} ({len(refs)} buildings)',
            })
    return sorted(out, key=lambda p: p['id'])


def scan_world(cell: tuple[int, int] | None = None) -> dict[str, Any]:
    """Run the detection against the active world. Read-only.

    @param cell: keep only runs with a member whose footprint centre lies in this cell
    @returns: ``runs``, ``proposals``, ``skipped_plans`` (plans no regroup can see or replace)
    """
    import active_world
    import cellmath
    from coverage import OUTBUILDINGS, HOMES, osm_ref
    from osm_footprints import OSMIndex
    from plan_specs import built_plans, way_plans

    idx = OSMIndex(read_only=True)
    approved = load_approved(active_world.world_root())
    plans, skipped = built_plans()
    mapping, conflicts = way_plans(plans)
    plan_ways = {name: info['ways'] for name, info in plans.items()}
    covered = CF.feature_columns()
    items, covered_refs = [], set()
    for rings, p in idx.buildings:
        tag = p.get('building')
        if tag in OUTBUILDINGS or tag in HOMES:
            continue
        spans, area, _home = CF._span_footprint(rings)
        if area < CF.MIN_COLUMNS:
            continue
        ref = osm_ref(p)
        xs = [x for x, _ in rings[0]]
        zs = [z for _, z in rings[0]]
        items.append({'ref': ref, 'p': p, 'label': CF.property_label(p),
                      'bbox': (min(xs), min(zs), max(xs), max(zs))})
        touched = sum((x, z) in covered for z, lo, hi in spans for x in range(lo, hi + 1))
        if touched >= CF.COVERED_FRAC * area:
            covered_refs.add(ref)
    runs = find_runs(items, mapping, plan_ways, covered_refs, set(approved))
    proposals = regroup_proposals(runs, items, idx.streets)
    if cell is not None:
        by_ref = {it['ref']: it for it in items}

        def home(ref):
            b = by_ref[ref]['bbox']
            return cellmath.cell_of((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
        runs = [r for r in runs if any(tuple(home(ref)) == tuple(cell) for ref in r['refs'])]
        proposals = [p for p in proposals if any(tuple(home(ref)) == tuple(cell) for ref in p['refs'])]
    return {'runs': runs, 'proposals': proposals, 'skipped_plans': skipped + conflicts,
            'approved': sorted(approved)}


def format_report(result: dict[str, Any]) -> str:
    """Plain-text report: each run with member states, then each regroup proposal."""
    lines = []
    for run in result['runs']:
        lines.append(f"{run['kind']} run, {run['tag']}, {len(run['refs'])} buildings, plans {', '.join(run['plans'])}")
        for m in run['members']:
            lines.append(f"  {m['ref']:>12} {m['state']:<8} {m['plan'] or '-':<14} {m['label']}")
    for prop in result['proposals']:
        lines.append(f"proposal {prop['id']}: one {prop['tag']} feature of {len(prop['refs'])} buildings; "
                     f"replaces {len(prop['replaces'])} plans ({', '.join(prop['replaces'])})"
                     + (f"; joins unbuilt {', '.join(prop['joins'])}" if prop['joins'] else '')
                     + (f"; leaves {', '.join(a['ref'] for a in prop['left_alone'])}" if prop['left_alone'] else ''))
    skipped = result['skipped_plans']
    if result.get('approved'):
        lines.append(f"{len(result['approved'])} owner-approved plans are protected from replacement")
    lines.append(f"{len(result['runs'])} mixed runs, {len(result['proposals'])} proposals; "
                 f"{len(skipped)} plans cannot be replaced from a recorded spec and are left alone")
    return '\n'.join(lines)
