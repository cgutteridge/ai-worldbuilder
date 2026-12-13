"""Refuse a feature that builds part of a touching run of shops (#567).

A run of touching same-tag non-house footprints is one physical frontage: party walls, roof levels,
fascia and corners are designed together (#555, the Papa John's row). A plan that covers only some of
a run that fits under the planner's cap of 20 buildings leaves the rest to be built, or already built,
at their own height. The owner saw this on Kovan & Ramo's, rebuilt singly beside International Foods
(I-061). A run over the cap is split on purpose, so the guard leaves it alone.

The spec key ``allow_run_split`` (a non-empty reason, recorded with the world's spec) lets a plan
that is deliberately smaller than its run go ahead; the reason is printed on every dry run and apply.
Houses are not covered: a terrace of houses is a different planning problem.
"""
from __future__ import annotations

from typing import Any

import cell_features as CF
from coverage import HOMES, OUTBUILDINGS, osm_ref


def split_runs(idx, ways: dict) -> list[dict[str, Any]]:
    """Runs that touch the spec's buildings, fit under the cap, and have members outside the spec.

    @param idx: OSMIndex (needs ``buildings`` as ``(rings, props)``)
    @param ways: the spec's ``{way id: label}``
    @returns: ``[{'tag', 'in_plan': [refs], 'outside': [refs]}]`` sorted by lowest ref
    """
    wanted = {str(w) for w in ways}
    by_tag: dict[str, list] = {}
    for rings, props in idx.buildings:
        tag = props.get('building') or 'yes'
        if tag in HOMES or tag in OUTBUILDINGS:
            continue
        xs = [x for x, _ in rings[0]]
        zs = [z for _, z in rings[0]]
        bbox = (min(xs), min(zs), max(xs), max(zs))
        # Spec ``ways`` keys are the way id, or the relation id for a relation building
        # (feature_build reads ``osm_way_id or osm_id``), so match on that, not on the ref prefix.
        key = str(props.get('osm_way_id') or props.get('osm_id'))
        if key not in wanted and (bbox[2] - bbox[0]) * (bbox[3] - bbox[1]) < CF.MIN_COLUMNS:
            continue
        by_tag.setdefault(tag, []).append({'ref': osm_ref(props), 'in_plan': key in wanted, 'bbox': bbox})
    out = []
    for tag, members in by_tag.items():
        for run in CF.touching_runs(members):
            refs = sorted(m['ref'] for m in run)
            inside = sorted(m['ref'] for m in run if m['in_plan'])
            outside = sorted(m['ref'] for m in run if not m['in_plan'])
            if inside and outside and len(refs) <= CF.MAX_NONHOUSE_BUILDINGS:
                out.append({'tag': tag, 'in_plan': inside, 'outside': outside})
    return sorted(out, key=lambda r: r['in_plan'][0])


def lines(runs: list[dict[str, Any]]) -> list[str]:
    """One line per run for a dry run or an error."""
    return [f"run split: {r['tag']} run of {len(r['in_plan']) + len(r['outside'])} touching buildings; "
            f"this plan has {', '.join(r['in_plan'])}, not {', '.join(r['outside'])}" for r in runs]


def guard_run_split(runs: list[dict[str, Any]], spec: dict, override: str = '') -> None:
    """Refuse a plan smaller than its run unless a reason is given.

    The reason comes from the ``--allow-run-split`` flag (``override``), else the spec's
    ``allow_run_split`` key. The flag wins, so one command can allow it without editing the spec.

    @param runs: :func:`split_runs` result for the spec
    @param spec: loaded feature spec
    @param override: reason from the command line; empty to use the spec key
    @raises SystemExit: a run is split and neither reason is set
    """
    if not runs:
        return
    reason = str(override or '').strip() or str(spec.get('allow_run_split') or '').strip()
    if reason:
        for line in lines(runs):
            print(f'{line} (allowed: {reason})', flush=True)
        return
    raise SystemExit(
        'run-split check failed: a plan must cover the whole touching run (up to 20 buildings) so fronts, '
        'party walls and roof levels are designed together.\n' + '\n'.join(lines(runs)) +
        '\nPlan the run as one feature (cell prep does this for unbuilt shops; scripts/split_runs.py lists '
        'runs built singly), or pass --allow-run-split "<reason>" (or set "allow_run_split" in the spec) for a deliberate exception.')
