"""Resolve member claims before registry coverage can split or hide proposals."""
from __future__ import annotations

from feature_kinds import combined, member_refs, rail_span_refs
from plan_refs import norm_ref, plan_ref_sources, spec_refs


def proposal_claims(items, *, root=None):
    """Return disjoint candidates and explanations for withheld member proposals.

    Larger combined proposals win. Equal-size ties use the stable proposal id;
    input order never chooses ownership. Standalone proposals cannot claim a group.
    """
    prepared = []
    for item in items:
        item = dict(item)
        refs = member_refs(item)
        if refs is not None and root is not None and item.get('id'):
            recorded = spec_refs(root, item['id'])
            if recorded is not None:
                refs = recorded
                item['refs'] = sorted(refs)
                if 'claims' in item:
                    item['claims'] = sorted(refs)
        refs = refs if refs is not None else {norm_ref(r) for r in item.get('refs', [])}
        prepared.append((item, refs))
    owners, withheld, keep = {}, [], set()
    # A railway proposal may hold the ways of a rail-carrying structure span it sits beside: the
    # line keeps them and the structure builds the span (#643). Only the kept structure that
    # owns the way earns this; a group or station that owns it still withholds the railway.
    rail_owned = {}
    order = sorted(range(len(prepared)), key=lambda i: (
        not combined(prepared[i][0]), -len(prepared[i][1]),
        str(prepared[i][0].get('id') or prepared[i][0].get('name') or min(prepared[i][1], default=''))))
    for i in order:
        item, refs = prepared[i]
        free = {ref for ref in refs if item.get('kind') == 'railway' and ref in owners
                and rail_owned.get(ref) == owners[ref]}
        hits = sorted({owners[ref] for ref in refs if ref in owners and ref not in free})
        name = str(item.get('id') or item.get('name') or min(refs, default=item.get('label', 'feature')))
        if hits:
            withheld.append({'id': name, 'refs': sorted((refs & owners.keys()) - free), 'claimed_by': hits,
                             'reason': f'{name} withheld: members claimed by ' + ', '.join(hits)})
            continue
        keep.add(i)
        if combined(item):
            owners.update({ref: name for ref in refs})
            rail_owned.update({ref: name for ref in map(norm_ref, rail_span_refs(item)) if ref in refs})
    return [item for i, (item, _refs) in enumerate(prepared) if i in keep], withheld


def landed_members(reg, candidates):
    """Index independently landed members for ``(proposal, id)`` pairs; change nothing."""
    # Rows already preserve landed buildings by trimming to their unbuilt remainder.
    # Typed complexes stay whole and require an owner decision before regrouping.
    candidates = [(item, fid) for item, fid in candidates if member_refs(item) is not None]
    if not candidates:
        return {}
    landed = {e.plan for e in reg.entries() if e.kind == 'build' and e.pass_ == 'feature'
              and e.status == 'landed' and not e.undone}
    sources = plan_ref_sources(reg.root, landed, registry=reg)
    index = {}
    for plan, (refs, _source) in sources.items():
        for ref in refs:
            index.setdefault(ref, set()).add(plan)
    railways = {e.plan for e in reg.entries() if e.kind == 'build' and e.pass_ == 'feature'
                and e.status == 'landed' and not e.undone and e.meta.get('kind') == 'railway'}
    out = {}
    for item, fid in candidates:
        hits = {}
        line_kept = {norm_ref(r) for r in rail_span_refs(item)}
        for ref in item.get('claims', item.get('refs', [])):
            for plan in index.get(norm_ref(ref), set()) - {fid}:
                if plan in railways and norm_ref(ref) in line_kept:
                    continue  # the landed line keeps the span's ways (#643)
                hits.setdefault(plan, set()).add(norm_ref(ref))
        out[fid] = [{'feature': plan, 'refs': sorted(refs)} for plan, refs in sorted(hits.items())]
    return out
