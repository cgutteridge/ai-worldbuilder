"""Which map refs a planned or built feature covers (tasks 293, 328, 233).

A feature plan is named for what it is, not always for the map way it builds: ``west_w34391673``
builds way ``w34391673``, and the candidate list proposes that way as ``w34391673``. Comparing plan
ids with candidate ids literally proposed it a second time. Every "is this candidate already
accounted for" check asks this module instead — including house groups, which match by recorded
building refs rather than street name alone (#233).

Refs come from the plan's hand-off spec (``site/builds/<plan>.json``, its ``ways``): that is what the
build actually covers. A non-house plan with no readable spec falls back to the trailing ``w<id>`` or
``r<id>`` of its name; a spec's ways always win over the name. House plans (``houses_*``) never use
that name fallback: a trailing ref is not a reliable record of a terrace's extent (#233).
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

NAME_REF = re.compile(r'(?:^|_)([wr]\d+)$')
SPEC_REFS, NOTE_REFS, NAME_REFS, NO_REFS = 'spec', 'note', 'name', 'none'
# spec path -> (file signature, refs): specs change without the journal, so each file is its own revision
_SPEC_CACHE: dict[str, tuple[tuple[int, ...], frozenset[str]]] = {}


def norm_ref(ref) -> str:
    """Map ref in comparable form: ``w123`` (a bare ``123`` from a spec is a way id)."""
    r = str(ref)
    return r if r[:1] in ('w', 'r') else 'w' + r


def _file_refs(path) -> set[str] | None:
    """:func:`refs_from_spec` of a spec file, parsed again only when the file changes.

    @param path: spec JSON path
    @returns: a fresh set, or None when the spec names no refs
    @raises OSError: the file cannot be read
    @raises ValueError: it is not JSON (never cached)
    """
    st = os.stat(path)
    seen = st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns
    got = _SPEC_CACHE.get(str(path))
    if got is None or got[0] != seen:
        refs = refs_from_spec(json.loads(Path(path).read_text(encoding='utf-8')))
        got = _SPEC_CACHE[str(path)] = seen, frozenset(refs or ())
    return set(got[1]) or None


def spec_refs(root, plan_id: str) -> set[str] | None:
    """Refs recorded on a plan's hand-off spec (its ``ways``).

    @param root: world root
    @param plan_id: feature plan id
    @returns: refs like ``w176658456``, or None when there is no readable spec to say
    """
    try:
        return _file_refs(Path(root) / 'site' / 'builds' / f'{plan_id}.json')
    except (OSError, ValueError):
        return None


def refs_from_spec(data):
    """Owned refs from either ordinary ways or a registered combined feature spec."""
    from feature_kinds import member_refs
    owned = member_refs(data)
    if owned is not None:
        return owned or None
    ways = data.get('ways') if isinstance(data, dict) else None
    footprints = data.get('footprints') if isinstance(data, dict) else None
    refs = {norm_ref(k) for k in ways} if isinstance(ways, dict) else set()
    if isinstance(footprints, dict):
        refs.update(norm_ref(k) for k in footprints)
    return refs or None


def plan_refs(root, plan_id: str) -> tuple[set[str], str]:
    """Map refs a plan covers, and where they came from.

    @param root: world root
    @param plan_id: feature plan id
    @returns: ``(refs, source)``; source is ``spec`` (refs stored on the build spec), ``name`` (no
        refs stored: the trailing ref of a non-house plan name) or ``none`` (neither; refs is empty).
        House plans without a readable ``ways`` list always return ``none`` (#233).
    """
    refs = spec_refs(root, plan_id)
    if refs:
        return refs, SPEC_REFS
    # A houses_<street>[_<ref>] name does not record which buildings the plan holds.
    if str(plan_id).startswith('houses_'):
        return set(), NO_REFS
    m = NAME_REF.search(plan_id)
    return ({m.group(1)}, NAME_REFS) if m else (set(), NO_REFS)


def plan_ref_sources(root, plan_ids, *, registry=None, cells=None) -> dict[str, tuple[set[str], str]]:
    """Refs and their source, including recorded builder specs and preparation notes.

    Consumers can distinguish durable membership from a legacy name fallback.

    @param root: world root
    @param plan_ids: feature plan ids
    @param registry: optional registry for landed builder provenance and notes
    @param cells: optional cells whose preparation notes apply
    @returns: plan ids mapped to refs and ``spec``, ``note``, ``name`` or ``none``
    """
    from feature_kinds import FEATURE_KINDS, feature_identity
    plan_ids = set(plan_ids)
    refs_by_plan = {pid: plan_refs(root, pid) for pid in plan_ids}
    if registry is not None:
        builds = {e.plan: e for e in registry.entries() if e.kind == 'build' and e.pass_ == 'feature'}
        from builder_provenance import describe_builder, resolve_builder_path
        for pid in plan_ids & builds.keys():
            build = builds[pid]
            builder = describe_builder(pid, registry.entries(plan=pid))
            if builder['kind'] == 'spec' and builder['available']:
                try:
                    refs = _file_refs(resolve_builder_path(builder['path']))
                    if refs:
                        refs_by_plan[pid] = (refs, SPEC_REFS)
                except (OSError, ValueError, AttributeError):
                    pass  # Legacy name/spec coverage remains available.
        for cell in cells if cells is not None else registry.view():
            latest = {note['ref']: note for note in registry.notes(cell, kinds=('plan_feature',))}
            for note in latest.values():
                pid = note['ref']
                if pid not in plan_ids:
                    continue
                identity = feature_identity(pid)
                if (refs_by_plan[pid][1] == SPEC_REFS and identity is not None
                        and FEATURE_KINDS[identity[0]]['combined']):
                    # Typed saved membership includes explicit split decisions. The
                    # earlier proposal note remains fallback only; it cannot reclaim
                    # members that the saved spec has delegated to another feature.
                    continue
                build = builds.get(pid)
                if build is not None and build.finish_seq >= note['seq']:
                    continue
                # Group membership is a journal fact even before a builder spec exists.
                _label, sep, refs = note['body'].rpartition('\nrefs: ')
                if sep:
                    refs_by_plan[pid] = ({norm_ref(ref) for ref in refs.split(',') if ref}, NOTE_REFS)
    return refs_by_plan


def covered_by_plans(root, plan_ids, *, registry=None, cells=None) -> set[str]:
    """Plan ids themselves plus every map ref those plans cover.

    The ids stay in the set so a candidate keyed by a non-ref id (``water_<x>_<z>``) still matches
    its own plan literally.

    @param root: world root
    @param plan_ids: feature plan ids (planned, built or dismissed)
    @returns: ids and refs
    """
    plan_ids = set(plan_ids)
    sources = plan_ref_sources(root, plan_ids, registry=registry, cells=cells)
    return plan_ids | {ref for refs, _source in sources.values() for ref in refs}


def released_nonhouse_plans(registry, cell) -> set[str]:
    """Plans that can yield buildings to a newly combined non-house feature.

    Live or interrupted builds stay protected, including dismissed builds. A
    clean undo releases its ways until a newer preparation note reserves them.
    Ordinary dismissals retain their existing meaning outside combined runs.
    """
    entries = registry.entries()
    by_seq = {e.seq: e for e in entries}
    latest, operations, live = {}, {}, set()
    for e in entries:
        if e.kind == 'build' and e.pass_ == 'feature':
            latest[e.plan] = e
            if not e.undone and e.status != 'abandoned':
                live.add(e.plan)
        operations[e.plan] = e
        for target in e.targets:
            if target in by_seq:
                operations[by_seq[target].plan] = e
    notes = {n['ref']: n for n in registry.notes(cell, kinds=('plan_feature',))}
    released = set(registry.plan_dismissed_ids(cell)) - live
    for plan, build in latest.items():
        operation = operations[plan]
        if (plan not in live and build.undone and build.status == 'landed'
                and not build.mismatches and operation.kind == 'undo'
                and operation.status == 'landed' and not operation.undone and not operation.mismatches
                and notes.get(plan, {}).get('seq', 0) < operation.finish_seq):
            released.add(plan)
    return released


def candidate_covered(item, covered) -> bool:
    """Whether a candidate is fully covered by planned/built refs.

    House groups and ``kind: group`` rows are covered only when every ref is covered (#233, #328).
    A single building or water body matches if its id or any ref is covered. Street name alone
    never covers a house group: matching is by handoff ``ways`` (house plans do not recover a
    trailing name ref as coverage).

    @param item: candidate dict (``kind``, ``id`` and/or ``refs``)
    @param covered: :func:`covered_by_plans` result
    @returns: bool
    """
    refs = {norm_ref(r) for r in item.get('refs') or () if r}
    from feature_kinds import FEATURE_KINDS
    if FEATURE_KINDS.get(item.get('kind'), {}).get('combined'):
        return item.get('id') in covered or bool(refs) and refs <= set(covered)
    if item.get('kind') in ('houses', 'group'):
        return bool(refs) and refs <= set(covered)
    keys = {str(item['id'])} if item.get('id') else set()
    keys |= refs
    return bool(keys & covered)


def _houses_remainder(item, left: list) -> dict:
    """A house-group candidate keeping only still-uncovered map refs (#233).

    @param item: original ``kind: houses`` candidate
    @param left: uncovered map refs (same spelling as ``item['refs']``)
    @returns: houses candidate with ``refs``/``label`` (and proportional ``area``) updated
    """
    street = item.get('street')
    n = len(left)
    out = dict(item)
    out['refs'] = left
    if 'footprints' in item:
        out['footprints'] = {ref: row for ref, row in item['footprints'].items() if ref in left}
    if 'needs_footprint' in item:
        out['needs_footprint'] = [ref for ref in item['needs_footprint'] if ref in left]
    out['label'] = f'{street or "unnamed street"} ({n} houses)'
    if 'area' in item:
        total = max(1, len([r for r in (item.get('refs') or ()) if r]))
        out['area'] = max(1, int(item.get('area') or 0) * n // total)
    if item.get('home') is not None:
        out['home'] = item['home']
    return out


def uncovered_candidates(item, covered) -> list:
    """Still-needed candidates after plans in ``covered``: drop full hits; split partial groups.

    A ``kind: group`` whose refs are only partly covered becomes one ``kind: building`` row
    per uncovered ref (regrouping happens on the next propose from the map). A ``kind: houses``
    row that is only partly covered keeps one houses candidate with the uncovered refs (#233).
    Fully covered candidates yield an empty list; untouched candidates are returned unchanged.

    @param item: candidate dict (``kind``, ``refs``, …)
    @param covered: :func:`covered_by_plans` result
    @returns: zero or more candidate dicts
    """
    if item.get('kind') == 'houses':
        refs = [r for r in (item.get('refs') or ()) if r]
        left = [r for r in refs if norm_ref(r) not in covered]
        if not left:
            return []
        if len(left) == len(refs):
            return [item]
        return [_houses_remainder(item, left)]
    if item.get('kind') == 'group':
        refs = [r for r in (item.get('refs') or ()) if r]
        left = [r for r in refs if norm_ref(r) not in covered]
        if not left:
            return []
        if len(left) == len(refs):
            return [item]
        if item.get('members'):
            from cell_features import _package_unbuilt
            members = [m for m in item['members'] if norm_ref(m['ref']) not in covered]
            return _package_unbuilt(members, [], [])
        rows = []
        for r in left:
            row = {
                'kind': 'building',
                'label': str(item.get('label') or r),
                'street': None,
                'refs': [r],
                'bbox': item.get('bbox', (0, 0, 0, 0)),
                'area': item.get('area', 0),
                'portals': list(item.get('portals') or ()),
                'pictures': list(item.get('pictures') or ()),
            }
            if item.get('home') is not None:
                row['home'] = item['home']
            rows.append(row)
        return rows
    return [] if candidate_covered(item, covered) else [item]


def duplicate_plans(root, plans: dict[str, dict]) -> list[dict]:
    """Plans whose refs another, differently named plan already covers.

    @param root: world root
    @param plans: ``{plan id: {'status': ..., 'cells': [...], 'dismissed': bool}}``
    @returns: rows ``{'plan', 'refs', 'covered_by', 'source', 'status', 'cells', 'dismissed'}``, one per
        plan/cover pair, sorted by plan then cover. The plan with a spec is the cover; of two
        name-only plans neither is: both are listed so the owner can choose.
    """
    info = {pid: plan_refs(root, pid) for pid in plans}
    rows = []
    for pid, (refs, source) in info.items():
        for other, (orefs, osource) in info.items():
            shared = refs & orefs
            if other == pid or not shared:
                continue
            if osource != SPEC_REFS and source == SPEC_REFS:
                continue            # the spec'd plan is the original; the name-only one is the copy
            if osource == source and pid > other:
                continue            # same standing: list the pair once
            rows.append({'plan': pid, 'refs': sorted(shared), 'covered_by': other, 'source': source,
                         'status': plans[pid].get('status'), 'cells': plans[pid].get('cells', []),
                         'dismissed': bool(plans[pid].get('dismissed'))})
    return sorted(rows, key=lambda r: (r['plan'], r['covered_by']))


def spec_modifies(root, plan_id: str) -> set[str]:
    """Plans a plan's hand-off spec says it may overwrite (its ``modifies`` list).

    @param root: world root
    @param plan_id: feature plan id
    @returns: plan ids; empty when there is no readable spec
    """
    try:
        data = json.loads((Path(root) / 'site' / 'builds' / f'{plan_id}.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return set()
    mods = data.get('modifies') if isinstance(data, dict) else None
    return {str(m) for m in mods} if isinstance(mods, list) else set()


def landed_overlaps(root, unbuilt, landed, parents=None, modifies=None) -> dict[str, list[dict]]:
    """Unbuilt plans that share map refs with a landed (built) plan (#587).

    Read-only and cheap: it reuses the refs ``duplicate_plans`` reads (spec ways, else the name's ref),
    through an index from ref to landed plan, and runs no builder. Unlike ``duplicate_plans`` the
    landed plan is always the cover, whatever the sort order of the two ids. A plan whose own spec
    lists the landed plan in ``modifies`` overlaps on purpose and is not reported.

    @param root: world root
    @param unbuilt: ids of planned or in-progress feature plans
    @param landed: ids of built feature plans
    @param parents: ``{plan: parent plan}`` (a dressing plan's recorded ``parent_feature``): a plan with
        no refs of its own covers its parent's. The parent itself is never reported: a follow-up
        extends its parent on purpose.
    @param modifies: ``{plan: plans its journal builds were allowed to modify}``; like the spec's
        ``modifies`` it authorizes an overlap (follow-ups made by ``reset_to_base`` have no spec)
    @returns: ``{unbuilt plan: [{'landed': plan, 'refs': [shared refs]}, ...]}`` for plans with an
        overlap only; entries sorted by landed plan
    """
    index: dict[str, set[str]] = {}
    for pid in landed:
        for ref in plan_refs(root, pid)[0]:
            index.setdefault(ref, set()).add(pid)
    out: dict[str, list[dict]] = {}
    for pid in unbuilt:
        refs = plan_refs(root, pid)[0]
        if not refs and parents and parents.get(pid):
            refs = plan_refs(root, parents[pid])[0]
        hits: dict[str, set[str]] = {}
        for ref in refs:
            for other in index.get(ref, ()):
                if other != pid:
                    hits.setdefault(other, set()).add(ref)
        if not hits:
            continue
        mods = spec_modifies(root, pid) | set((modifies or {}).get(pid, ())) | {(parents or {}).get(pid)}
        rows = [{'landed': other, 'refs': sorted(shared)} for other, shared in sorted(hits.items())
                if other not in mods]
        if rows:
            out[pid] = rows
    return out
