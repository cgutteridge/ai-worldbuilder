"""Mechanical coverage and supersession evidence for cell-plan obligations."""
from __future__ import annotations

import json
import shlex
from pathlib import Path


def covered_features(registry, plan, cells, *, meta=None, before_seq=None):
    """Fully covered planned members, scoped to the combined build's cells.

    Only explicit multi-ref membership establishes coverage. An overlapping single
    ref or a partial group stays an independent obligation. Build-time snapshots
    survive later spec edits; legacy builds can recover membership from their spec.

    @returns: cell ids mapped to sorted member feature ids
    """
    from plan_refs import NOTE_REFS, SPEC_REFS, plan_ref_sources, refs_from_spec, spec_modifies
    cells = [tuple(c) for c in cells]
    members = {cell: registry._plan_feature_ids(cell) - {plan} for cell in cells}
    ids = {plan} | set().union(*members.values())
    sources = plan_ref_sources(registry.root, ids, registry=registry, cells=cells)
    refs, source = sources[plan]
    if source == NOTE_REFS and before_seq is not None:
        if any(n['seq'] > before_seq for cell in cells
               for n in registry.notes(cell, kinds=('plan_feature',)) if n['ref'] == plan):
            return {}  # A post-build proposal cannot establish what the old build covered.
    builder = (meta or {}).get('builder', {})
    path = (meta or {}).get('spec_path') or (builder.get('path') if builder.get('kind') == 'spec' else None)
    if path:
        path = Path(path)
        if not path.is_absolute():
            path = registry.root / path
        try:
            refs = refs_from_spec(json.loads(path.read_text())) or set()
            source = SPEC_REFS
        except (OSError, ValueError):
            return {}
    if source not in (NOTE_REFS, SPEC_REFS) or len(refs) < 2:
        return {}
    entries = registry.entries()
    live = {e.plan for e in entries if e.kind == 'build' and not e.undone
            and e.status != 'abandoned'}
    out = {}
    for cell, candidates in members.items():
        covered = []
        for candidate in sorted(candidates - live):
            candidate_refs = sources[candidate][0]
            # Follow-up patches deliberately modify their base and remain separate.
            builds = [e for e in entries if e.kind == 'build' and e.plan == candidate]
            modifies = spec_modifies(registry.root, candidate) | {p for e in builds for p in e.modifies}
            if candidate_refs and candidate_refs <= refs and plan not in modifies:
                covered.append(candidate)
        if covered:
            out[f'{cell[0]},{cell[1]}'] = covered
    return out


def retirement_candidates(registry, cell):
    """Undone ground patches whose complete footprint was later regenerated.

    Arbitrary undone buildings, partial regeneration, interrupted or revived
    undos and newer preparation notes never establish retirement.

    @returns: feature ids mapped to durable build, undo and ground sequence evidence
    """
    from block_store import block_id
    from cell_journal import CANCEL
    cell = tuple(cell)
    entries = registry.entries()
    notes = {n['ref']: n['seq'] for n in registry.notes(cell, kinds=('plan_feature',))}
    out = {}
    for plan in sorted(registry._plan_feature_ids(cell)):
        builds = [e for e in entries if e.kind == 'build' and e.plan == plan and e.status != 'abandoned']
        if len(builds) != 1:
            continue
        build = builds[0]
        if build.pass_ != 'feature' or build.status != 'landed' or not build.undone or build.mismatches:
            continue
        undos = [e for e in entries if e.kind == 'undo' and build.seq in e.targets
                 and e.status == 'landed' and not e.undone and not e.mismatches]
        if not undos:
            continue
        undo = max(undos, key=lambda e: e.finish_seq)
        if notes.get(plan, 0) > undo.finish_seq:
            continue
        # Recorded plans remain readable after undo, unlike the live ownership view.
        positions = registry._blob(registry._entries[build.seq].blob)
        if not positions or not (build.meta.get('ground_layer') is True
                                 or all(block_id(state) in CANCEL for state in positions.values())):
            continue
        columns = {(x, z) for x, _y, z in positions}
        grounds = [e for e in entries if e.kind == 'build' and e.pass_ == 'ground'
                   and e.status == 'landed' and not e.undone and not e.mismatches
                   and e.seq > undo.finish_seq]
        # One later apply must regenerate every patch column, including cross-cell patches.
        for ground in reversed(grounds):
            generated = registry._blob(registry._entries[ground.seq].blob)
            tops = {}
            for (x, y, z), state in generated.items():
                if block_id(state) not in CANCEL:
                    tops[x, z] = max(tops.get((x, z), y), y)
            if not columns <= tops.keys():
                continue
            # Cancellation alone could also describe demolishing a building. A
            # legacy strip proves ground purpose only at the regenerated surface.
            near_ground = all(abs(y - tops[x, z]) <= 1 for x, y, z in positions)
            if build.meta.get('ground_layer') is True or near_ground:
                out[plan] = {'build_seq': build.seq, 'undo_seq': undo.seq,
                             'ground_seq': ground.seq, 'ground_plan': ground.plan}
                break
    return out


def retirement_reason(evidence):
    """Durable supersession reason shared by explicit and post-ground dismissals."""
    return (f"superseded: patch build seq {evidence['build_seq']} undone by seq {evidence['undo_seq']}; "
            f"later ground redo {evidence['ground_plan']} seq {evidence['ground_seq']} regenerated every patch column")


def retirement_task(registry, cell, feature, evidence):
    """Read-only next action; mechanical dismissal needs no additional owner decision."""
    import cellmath
    world = shlex.quote(Path(registry.root).name)
    cid = f'{cell[0]},{cell[1]}'
    return {'kind': 'retired-candidate', 'cell': cid, 'feature': feature, **evidence,
            'reason': retirement_reason(evidence),
            'command': cellmath.cell_command(f'python3 scripts/cell_registry.py --world {world} dismiss-feature',
                                             cid, options=f'--feature {shlex.quote(feature)} --reason superseded')}
