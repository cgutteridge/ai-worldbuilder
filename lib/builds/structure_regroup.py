"""Regroup saved and built structure specs into one road bridge with its pavements (ADR 009).

Built bridges do not change by themselves. Combining one is a regroup: one spec for the road bridge
and its pavement members, the old specs moved to ``site/builds/retired/``, the old features undone
newest first and the combined plan applied.

This tool never writes blocks or the journal. The default is a dry run that plans the combined spec
as if the old features were already undone, reports what blocks the regroup and prints the steps.
``--apply`` writes spec files only. Every live step is a printed command for the usual CLI, with its
own checks, and needs the owner's go-ahead.

  python3 scripts/structure_regroup.py --world WORLD structure_0_0_1 structure_0_0_2
  python3 scripts/structure_regroup.py --world WORLD structure_0_0_1 structure_0_0_2 --apply
  python3 scripts/structure_regroup.py --world WORLD structure_0_0_1       # the steps still left

``--modifies PLAN`` (repeatable) lets the combined spec overwrite an earlier build the report names as
a clash, such as a ground layer or a later build. Only name one when the overlap is intended.

Map ways that are pavements of the named road bridges and are not recorded anywhere join from the
cached map clips. A way recorded by another saved or built feature refuses until that feature is
named too.
"""
from __future__ import annotations

import argparse
import contextlib
import copy
import io
import json
import os
import shlex
import shutil
import sys
from collections import Counter
from pathlib import Path

import pavement_members
import structure_feature as S
import structure_plan
from crossing_feature import NotReady
from structure_evidence import _id_key

# Spec keys the combined spec knows how to carry; another one refuses rather than being dropped.
_CARRIED = frozenset({'kind', 'name', 'cell', 'n', 'members', 'evidence', 'params', 'surface', 'bridge_parts',
                      'building_landings', 'building_join_pins', 'generated_building_join_pins',
                      'join_pins', 'planned_decks', 'build_alone', 'modifies', 'retires'})


def _builds(root) -> Path:
    return Path(root) / 'site' / 'builds'


def _standing(reg, name: str) -> int | None:
    """Journal seq of the latest feature build of ``name`` that is not undone, or None."""
    return max((e.seq for e in reg.entries(plan=name)
                if e.kind == 'build' and e.pass_ == 'feature' and not e.undone), default=None)


def _plan_cells(reg, name: str) -> list:
    """Cells whose plan still holds ``name`` and has not dismissed it."""
    return sorted(cell for cell, view in reg.view().items()
                  if any(f.id == name for f in view.features) and name not in reg.plan_dismissed_ids(cell))


def _way(sid_or_row) -> str:
    return sid_or_row['structure']['osm_id']


def _load_named(root, names) -> list:
    out = []
    for name in names:
        path = _builds(root) / f'{name}.json'
        if S.feature_cell(name) is None or not path.is_file():
            raise S.StructureRefused(f'refusing: {name} is not a saved structure spec under {_builds(root)}')
        spec = S.load_spec(path)
        if spec['name'] != name:
            raise S.StructureRefused(f"refusing: {path} holds {spec['name']}")
        unknown = sorted(set(spec) - _CARRIED)
        if unknown:
            raise S.StructureRefused(f"refusing: {name} has keys a regroup would drop ({', '.join(unknown)})")
        out.append((path, spec))
    return out


def _map_evidence(root, frame) -> tuple:
    """``(records by structure id, connected complexes as id lists, mapped tags)`` from the cached clips."""
    from structure_evidence import to_dict
    from vector_map_clips import vector_map_clip_root
    from world_frame import load_frame
    try:
        sources = sorted(vector_map_clip_root(root).glob('*/*.geojson'))
    except FileNotFoundError:
        sources = []
    if not sources:
        return {}, [], {}
    frame = frame or load_frame(Path(root) / 'config/world-frame.json')
    complexes, mapped = S._grouped_evidence(S._ways_from_clips(sources, frame), None, None)
    records = {s.id: to_dict(s) for group in complexes for s in group}
    return records, [[s.id for s in group] for group in complexes], mapped


def _member_rows(specs: list) -> dict:
    """``{structure id: member row}`` over every spec, spec-level params pushed down to their members."""
    rows: dict = {}
    for spec in specs:
        for member in spec['members']:
            sid = member['structure']['id']
            if sid in rows:
                raise S.StructureRefused(f"refusing: {sid} is recorded by two of the named specs")
            row = copy.deepcopy(member)
            params = {**spec.get('params', {}), **row.get('params', {})}
            if params:
                row['params'] = params
            rows[sid] = row
    return rows


def _add_map_tags(rows: dict, records: dict) -> None:
    """Give a record saved before sidewalk tags the mapped ``sidewalk`` and ``foot`` ones."""
    for sid, row in rows.items():
        tags = records.get(sid, {}).get('tags') or {}
        had = dict(row['structure'].get('tags') or {})
        for prefix in ('sidewalk', 'foot'):
            if not any(k.startswith(prefix) for k in had):
                had.update((k, v) for k, v in tags.items() if k.startswith(prefix))
        if had:
            row['structure']['tags'] = had


def _add_pavements(root, rows: dict, records: dict, complexes: list, terrain) -> list:
    """Judge every footway against the named road bridges and add the unrecorded pavements.

    Sets each footway row's ``pavement_test``. A footway route carrying on from a pavement comes along.

    @returns: ids added from the map
    """
    roads = [row['structure'] for row in rows.values() if pavement_members.is_host(row['structure'])]
    if not roads:
        raise S.StructureRefused('refusing: the named specs hold no road bridge, so there is no host')
    footways = {sid: r for sid, r in records.items() if pavement_members.is_footway(r)}
    footways.update((sid, row['structure']) for sid, row in rows.items()
                    if pavement_members.is_footway(row['structure']))
    overrides, split_out = S._saved_pavement_params(root)
    tests = pavement_members.judge_pavements(
        [*roads, *footways.values()], terrain,
        overrides={k: v for k, v in overrides.items() if 'structure-' + k in footways}, split_out=split_out)
    paved = {'structure-' + way for way, test in tests.items() if test['pavement']}
    wanted = set(paved)
    for group in complexes:
        if paved & set(group):
            wanted |= {sid for sid in group if sid in footways}
    added = sorted(wanted - rows.keys())
    for sid in added:
        way = footways[sid]['osm_id']
        rows[sid] = {'structure': copy.deepcopy(footways[sid]),
                     **({'params': {'pavement_of': overrides[way]}} if way in overrides else {})}
    for sid, row in rows.items():
        if sid in footways:
            row.pop('pavement_test', None)
            if _way(row) in tests:
                row['pavement_test'] = tests[_way(row)]
    return added


def _holders(reg, names: list, ways: set) -> list:
    """Planned names to dismiss: they plan regrouped ways and nothing saved or built.

    @raises StructureRefused: when an unnamed saved or built feature records a regrouped way, or a
        planned one also holds ways outside the regroup
    """
    for entry in S.active_structures(reg):
        built = {str(row.get('osm_id')) for row in entry.meta.get('members', ()) if not row.get('omitted')}
        if entry.plan not in names and built & ways:
            raise S.StructureRefused(f"refusing: way(s) {', '.join(sorted(built & ways))} are also recorded by "
                                     f'{entry.plan}; name it too')
    dismiss = []
    for name, refs in sorted(S._held_refs(reg).items()):
        if name in names or not refs or not refs & ways:
            continue
        shared = ', '.join(sorted(refs & ways))
        if _standing(reg, name) is not None or (_builds(reg.root) / f'{name}.json').exists():
            raise S.StructureRefused(f'refusing: way(s) {shared} are also recorded by {name}; name it too if it '
                                     'is a structure spec, otherwise undo and retire it first')
        if not _plan_cells(reg, name):
            continue
        if not refs <= ways:
            raise S.StructureRefused(f'refusing: the planned {name} holds way(s) {shared} and others outside this '
                                     'regroup; dismiss or re-plan it first')
        dismiss.append(name)
    return dismiss


def _joins_to(value, names: set) -> bool:
    if isinstance(value, dict):
        neighbour = value.get('neighbour')  # a railway track meet records a column here
        return (isinstance(neighbour, str) and neighbour in names) or any(_joins_to(v, names) for v in value.values())
    return isinstance(value, list) and any(_joins_to(v, names) for v in value)


def _refuse_outside_joins(root, names: list, retired: set) -> None:
    """A spec left in place must not wait for, or pin to, a feature the regroup removes."""
    for path in sorted(_builds(root).glob('*.json')):
        if path.stem in names:
            continue
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            continue  # the registry check reports a malformed spec
        if _joins_to(data, retired):
            raise S.StructureRefused(f"refusing: {path.name} records a join with a retired feature "
                                     f"({', '.join(sorted(retired))}); re-save that spec first")


def _check_modifies(reg, extra: set, regrouped: set) -> None:
    """Each newly declared plan must own something and not be one of the regrouped features."""
    for name in sorted(extra):
        if name in regrouped:
            raise S.StructureRefused(f'refusing: --modifies {name} is part of this regroup, which needs no '
                                     'modifies for it')
        if not any(e.kind == 'build' and not e.undone for e in reg.entries(plan=name)):
            raise S.StructureRefused(f'refusing: --modifies {name}: the journal holds no build of it')


def _combine(specs: list, rows: dict, host: dict, retired: set, extra: set) -> dict:
    """The combined spec under the host's name, everything but its planned decks and ``retires``."""
    name = host['name']
    spec = {'kind': S.KIND, 'name': name, 'cell': list(host['cell']), 'n': host['n'],
            'members': [rows[sid] for sid in sorted(rows, key=lambda s: _id_key(rows[s]['structure']['osm_id']))]}
    evidence: dict = {}
    osm: dict = {}
    frames: set = set()
    for old in specs:
        part = old.get('evidence', {})
        evidence.update(part)
        osm.update(part.get('osm', {}))
        frames.update(part.get('frames', ()))
    spec['evidence'] = {**evidence, 'osm': osm, 'frames': sorted(frames)}
    surface: dict = {}
    for old in specs:
        for x, z, y in old.get('surface', ()):
            if surface.setdefault((x, z), y) != y:
                raise S.StructureRefused(f'refusing: the named specs record two surface levels at {[x, z]}')
    if surface:
        spec['surface'] = [[x, z, y] for (x, z), y in sorted(surface.items())]
    for key in ('bridge_parts', 'building_landings', 'building_join_pins', 'generated_building_join_pins'):
        if any(key in old for old in specs):
            spec[key] = [copy.deepcopy(row) for old in specs for row in old.get(key, ())]
            if key.endswith('join_pins'):
                for row in spec[key]:
                    row['neighbour'] = name
    pins = [copy.deepcopy(row) for old in specs for row in old.get('join_pins', ())
            if row['neighbour'] not in retired | {name}]
    if pins:
        spec['join_pins'] = sorted(pins, key=lambda r: (r['member'], r['with']))
    modifies = sorted(({m for old in specs for m in old.get('modifies', ())} | extra) - retired - {name})
    if modifies:
        spec['modifies'] = modifies
    reasons = list(dict.fromkeys(old['build_alone'] for old in specs if old.get('build_alone')))
    if reasons:
        spec['build_alone'] = '; '.join(reasons)
    return spec


def _undo_blockers(reg, order: list) -> list:
    """What stops an undo of ``order`` (newest first), by the journal's own check."""
    from cell_journal import CellJournalError
    out = []
    for i, name in enumerate(order):
        dependents = {e.plan for e in reg.entries() if e.kind == 'build' and not e.undone
                      and name in e.meta.get('requires_features', ())}
        if dependents and dependents <= set(order[:i]):
            continue  # gone by the time this one is undone
        try:
            reg.preview_undo(name)
        except CellJournalError as exc:
            out.append(f'undo {name} is blocked: {exc}')
    return out


def _built_over(reg, order: list) -> list:
    """Later builds holding positions an old feature wrote: its undo leaves their blocks."""
    positions = {p for name in order for e in reg.entries(plan=name)
                 if e.kind == 'build' and not e.undone for p in (reg.cells_at(e.seq) or {})}
    later = Counter(owner for owner, _state in reg.owned(positions, real_only=True).values() if owner not in order)
    return [f'{owner} has since written {n} of the old blocks; the undo leaves them'
            for owner, n in sorted(later.items())]


def _clashes(reg, spec: dict, plan, retiring: list) -> list:
    """Owners the combined plan would still clash with once the old features are undone."""
    owned = reg.owned(plan.cells, exclude=(spec['name'], *retiring, *spec.get('modifies', ())), real_only=True,
                      exclude_by_column=plan.water_modifies)
    found: dict = {}
    for pos, (owner, state) in sorted(owned.items()):
        if state != plan.cells[pos]:
            found.setdefault(owner, []).append(pos)
    return [f'the combined plan would write {len(at)} block(s) owned by {owner}, first at {list(at[0])}; '
            f'the apply would refuse (if the overlap is intended, rerun with --modifies {shlex.quote(owner)})'
            for owner, at in sorted(found.items())]


def rebuild_notes(reg, name: str, removed: list) -> list:
    """The preparation ``element_undo --apply`` will ask for before this undo (read-only)."""
    from element_undo import rebuild_refusals
    from readiness_evidence import policy_for
    try:
        return [line for _cell, _report, line in rebuild_refusals(name, reg, policy_for(reg), removed=removed)]
    except (Exception, SystemExit) as exc:  # element_undo runs the same gate again before it writes
        return [f'readiness for undoing {name} could not be checked here: {exc}']


def _replan_cells(reg, spec: dict) -> list:
    """Cells of the landed railways that still have to be planned under the spec's deck levels."""
    from planned_decks import report_railway_updates
    from railway_feature import active_railways
    with contextlib.redirect_stdout(io.StringIO()):
        behind = {row['railway'] for row in report_railway_updates(spec, reg)}
    return sorted({tuple(e.cell) for e in active_railways(reg) if e.plan in behind}) if behind else []


def _preview(reg, spec: dict, ground, retiring: list, undo_checks, leftover=()) -> dict:
    """Plan the combined spec with ``retiring`` treated as undone, and collect what stands in the way.

    @param leftover: old spec names still to be moved out of ``site/builds``
    """
    plan, doc = S.build(spec, reg, ground, retiring=(*retiring, *leftover), check_rails=False)
    if len(doc['complexes']) != 1:
        parts = ' / '.join(', '.join(m['id'] for m in c['members']) for c in doc['complexes'])
        raise S.StructureRefused(f'refusing: the named specs do not make one structure: {parts}')
    waiting = []
    try:
        S.require_rails_under(spec, reg)
    except (NotReady, S.StructureRefused) as exc:
        waiting.append(str(exc))
    return {'spec': spec, 'doc': doc, 'undo': retiring, 'replan': _replan_cells(reg, spec) if waiting else [],
            'blockers': _undo_blockers(reg, retiring) + _clashes(reg, spec, plan, retiring),
            'later': _built_over(reg, retiring), 'waiting': waiting,
            'readiness': {name: undo_checks(reg, name, retiring[:i]) for i, name in enumerate(retiring)}}


def _rebuilt(reg, spec: dict) -> bool:
    """Whether the combined spec has been built since everything it replaced was undone."""
    newest = max((row['entry'] or 0 for row in spec['retires']), default=0)
    return not S.standing_retired(spec, reg) and (_standing(reg, spec['name']) or 0) > newest


def _leftovers(root, spec: dict) -> list:
    """Old spec files an interrupted save left beside the combined spec.

    Only a file named in ``retires`` whose members the combined spec all holds: a name since used for
    another structure is left alone.
    """
    ids = {m['structure']['id'] for m in spec['members']}
    out = []
    for row in spec.get('retires', ()):
        path = _builds(root) / f"{row['feature']}.json"
        if row['feature'] == spec['name'] or not path.is_file():
            continue
        try:
            members = S.load_spec(path)['members']
        except (OSError, ValueError):
            continue  # the registry check reports a malformed spec
        if {m['structure']['id'] for m in members} <= ids:
            out.append(path)
    return out


def _saved_combined(root, names: list) -> str | None:
    """The named spec that already replaces every other name, as after a save or an interrupted one."""
    for name in names:
        path = _builds(root) / f'{name}.json'
        if S.feature_cell(name) is None or not path.is_file():
            continue
        try:
            spec = S.load_spec(path)
        except (OSError, ValueError):
            continue
        retired = {row['feature'] for row in spec.get('retires', ())}
        leftover = {p.stem for p in _leftovers(root, spec)}
        others = [n for n in names if n != name]
        if retired and all(n in retired and (n in leftover or not (_builds(root) / f'{n}.json').exists())
                           for n in others):
            return name
    return None


def _dismissals(reg, spec: dict, retiring_files: list) -> list:
    """``(name, cell)`` for replaced names still on a cell plan.

    A name that has since come to hold another structure is left alone.

    @param retiring_files: old spec files the regroup moves or still has to move
    """
    ways = {_way(m) for m in spec['members']}
    going = {path.stem for path in retiring_files}
    held = S._held_refs(reg)
    out = []
    for row in spec.get('retires', ()):
        old = row['feature']
        if old == spec['name'] or (old not in going and (_builds(reg.root) / f'{old}.json').exists()):
            continue
        if (held.get(old) and not held[old] <= ways) or (_standing(reg, old) or 0) > (row['entry'] or 0):
            continue
        out.extend((old, cell) for cell in _plan_cells(reg, old))
    return out


def _resume(reg, spec: dict, ground, undo_checks, extra: set) -> dict:
    """The steps left for a combined spec that is already saved, with any newly declared ``modifies``."""
    from planned_decks import report_railway_updates
    extra = extra - set(spec.get('modifies', ()))
    _check_modifies(reg, extra, {spec['name'], *(row['feature'] for row in spec.get('retires', ()))})
    if extra:
        spec = S.load_spec_dict({**spec, 'modifies': sorted({*spec.get('modifies', ()), *extra})})
    order = sorted(S.standing_retired(spec, reg), key=lambda n: -_standing(reg, n))
    leftover = _leftovers(reg.root, spec)
    report_railway_updates(spec, reg)
    ground = S.ground_for_spec(spec) if ground is None else ground
    return {**_preview(reg, spec, ground, order, undo_checks, [p.stem for p in leftover]),
            'saved': True, 'added': [], 'retire': leftover, 'amended': sorted(extra)}


def _require_pavements(specs: list, rows: dict, paved: dict) -> None:
    """Refuse when nothing is a pavement, or a named spec is neither a host nor holds one."""
    def tests(ids):
        return ''.join('; ' + rows[s]['pavement_test']['text'] for s in sorted(ids) if rows[s].get('pavement_test'))

    for spec in specs:
        ids = {m['structure']['id'] for m in spec['members']}
        if not any(sid in paved or pavement_members.is_host(rows[sid]['structure']) for sid in ids):
            raise S.StructureRefused(f"refusing: {spec['name']} holds no road bridge and no pavement of one"
                                     + tests(ids))
    if not paved:
        raise S.StructureRefused('refusing: no footway is a pavement here, so there is nothing to combine'
                                 + tests(rows))


def _require_level_pins(specs: list, doc: dict, paved: dict) -> None:
    """A route pin between two named specs is dropped by the regroup: it has to agree with the deck."""
    plans = {m['id']: m for c in doc['complexes'] for m in c['members']}
    for spec in specs:
        for row in spec.get('join_pins', ()):
            foot = row['member']
            if row['kind'] != 'route' or foot not in paved:
                continue
            levels = {plans['structure-' + w]['level']['top'] for w in paved[foot]}
            if row['level'] not in levels | {j['level'] for j in plans[foot]['joins']}:
                raise S.StructureRefused(f"refusing: {spec['name']} pins {foot} at level {row['level']}, not the "
                                         "road deck's, so it is not a pavement")


def regroup(reg, names, *, ground=None, frame=None, undo_checks=rebuild_notes, modifies=()) -> dict:
    """Plan a regroup. Reads only; :func:`save` writes its specs.

    @param reg: cell journal of the world
    @param names: saved structure spec names; a single already combined one reports the steps left,
        or is regrouped again when the map shows a further pavement
    @param ground: lidar arrays or ``(x, z) -> y``; cached lidar when omitted
    @param frame: world frame for the cached map clips
    @param undo_checks: ``(reg, name, removed) -> lines`` naming preparation an undo will need
    @param modifies: earlier plans the combined spec may also overwrite
    @returns: ``spec``, ``doc``, ``undo`` (newest first), ``retire`` (old spec files), ``added`` (map
        ways joining), ``blockers``, ``later``, ``waiting``, ``readiness``, ``saved`` and, for a saved
        spec, ``amended`` (``modifies`` it does not record yet)
    @raises StructureRefused: when the named specs cannot be combined
    @raises NotReady: when the combined spec waits for a neighbour or line feature
    """
    names = list(dict.fromkeys(names))
    combined = _saved_combined(reg.root, names)
    if combined:
        names = [combined]
    old = _load_named(reg.root, names)
    rebuilt = False
    if len(old) == 1 and old[0][1].get('retires'):
        rebuilt = _rebuilt(reg, old[0][1])
        if not rebuilt:
            return _resume(reg, old[0][1], ground, undo_checks, set(modifies))
    specs = [spec for _path, spec in old]
    records, complexes, mapped = _map_evidence(reg.root, frame)
    rows = _member_rows(specs)
    _add_map_tags(rows, records)
    supplied = None if ground is None else structure_plan.Terrain(ground)
    cached = S._cached_terrain()

    def terrain(x, z):
        y = None if supplied is None else supplied(x, z)
        return cached(x, z) if y is None else y

    added = _add_pavements(reg.root, rows, records, complexes, terrain)
    if rebuilt and not added:  # regrouped before, and the map shows no further pavement
        new = sorted(set(modifies) - set(old[0][1].get('modifies', ())))
        if new:
            raise S.StructureRefused(f"refusing: {old[0][1]['name']} is already built and nothing is left to "
                                     f"regroup, so --modifies {', '.join(new)} has no use")
        return {'spec': old[0][1], 'done': True, 'blockers': [], 'saved': True,
                'retire': _leftovers(reg.root, old[0][1])}
    ways = {_way(row) for row in rows.values()}
    dismiss = _holders(reg, names, ways)
    host = min((_id_key(_way(m)), i) for i, old_spec in enumerate(specs) for m in old_spec['members']
               if pavement_members.is_host(m['structure']))[1]
    host = specs[host]
    built = {n: seq for n in names if (seq := _standing(reg, n)) is not None}
    retired = (set(names) | set(dismiss)) - {host['name']}
    _refuse_outside_joins(reg.root, names, retired)
    extra = set(modifies) - {m for old_spec in specs for m in old_spec.get('modifies', ())}
    _check_modifies(reg, extra, retired | {host['name']})
    spec = _combine(specs, rows, host, retired, extra)
    carried = {row['feature']: row['entry'] for old_spec in specs for row in old_spec.get('retires', ())
               if row['entry'] is not None}
    entries = {**carried, **{n: None for n in retired}, **built}
    spec['retires'] = [{'feature': n, 'entry': entries[n]} for n in sorted(entries)]
    for sid in added:
        osm = _way(rows[sid])
        if osm in mapped:
            spec['evidence']['osm'].setdefault(osm, mapped[osm])
    spec = S.load_spec_dict(spec)
    _require_pavements(specs, rows, S.pavement_hosts(spec))
    order = sorted((n for n in entries if _standing(reg, n) is not None), key=lambda n: -_standing(reg, n))
    ground = S.ground_for_spec(spec) if ground is None else ground
    spec = S.record_planned_decks(spec, ground, reg, retiring=tuple(order))
    result = _preview(reg, spec, ground, order, undo_checks)
    paved = S.paved_members(spec, result['doc'])
    _require_pavements(specs, rows, paved)
    _require_level_pins(specs, result['doc'], paved)
    decks = {k: v for old_spec in specs for k, v in old_spec.get('planned_decks', {}).items()}
    changed = sorted(k for k, v in spec.get('planned_decks', {}).items() if decks.get(k) != v)
    return {**result, 'saved': False, 'added': added, 'retire': [path for path, _spec in old],
            'changed_decks': changed, 'modifies': sorted(extra)}


def _retired_path(root, path: Path) -> Path:
    """A free name under ``site/builds/retired/`` for an old spec."""
    retired = _builds(root) / 'retired'
    retired.mkdir(exist_ok=True)
    to, n = retired / path.name, 0
    while to.exists():
        n += 1
        to = retired / f'{path.stem}.{n}.json'
    return to


def save(result: dict, root) -> list:
    """Write the combined spec and move the old specs to ``site/builds/retired/``. Spec files only.

    An already saved spec is rewritten only to add ``modifies``.

    The old spec under the combined name is copied there first and replaced in one step, so a save
    stopped anywhere leaves a spec under every standing feature's name or a combined spec whose
    :func:`regroup` finishes the moves.

    @param result: :func:`regroup` result; a saved one moves the files still left and records ``amended``
    @returns: the retired files' new paths
    @raises StructureRefused: when the regroup has blockers
    """
    old, moved = list(result['retire']), []
    write = not result['saved'] or bool(result.get('amended'))
    if write:
        if result['blockers']:
            raise S.StructureRefused('refusing: ' + '; '.join(result['blockers']))
        spec = result['spec']
        target = _builds(root) / f"{spec['name']}.json"
        staged = target.with_name(f'.{target.name}.tmp')
        staged.write_text(json.dumps(spec, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    if not result['saved']:
        for path in [p for p in old if p.name == target.name]:
            moved.append(_retired_path(root, path))
            copying = moved[-1].with_name(f'.{moved[-1].name}.tmp')
            shutil.copyfile(path, copying)
            os.replace(copying, moved[-1])  # no partial spec under a retired name
            old.remove(path)
    if write:
        os.replace(staged, target)
    for path in old:
        moved.append(_retired_path(root, path))
        os.replace(path, moved[-1])
    return moved


def _numbered(out: list) -> list:
    lines = []
    for n, (title, commands) in enumerate(out, 1):
        lines.append(f'{n}. {title}')
        lines.extend(f'     {c}' for c in commands)
    return lines


def _dismiss_steps(result: dict, reg, w: str) -> list:
    name = result['spec']['name']
    out = []
    for old, cell in _dismissals(reg, result['spec'], result['retire']):
        dash = '-- ' if cell[0] < 0 else ''
        out.append((f'drop {old} from the cell plan (journal note, no blocks)',
                    [f"python3 scripts/cell_registry.py --world {w} dismiss-feature --feature {old} "
                     f"--reason {shlex.quote('regrouped into ' + name)} {dash}{cell[0]},{cell[1]}"]))
    return out


def _railway_commands(cells: list, w: str, live) -> list:
    """Plan, review and apply a railway under new deck levels; the capitals are for the operator."""
    extracts = '--railway-extract RAILWAY_EXTRACT --points-extract POINTS_EXTRACT --roads-extract ROADS_EXTRACT'
    out = [f'python3 scripts/railway_build.py --world {w} --cell={x},{z} --amend {extracts}' for x, z in cells]
    out = out or [f'python3 scripts/railway_build.py --world {w} --cell=TX,TZ {extracts}']
    build = f'python3 scripts/railway_build.py --world {w} site/builds/SAVED_RAILWAY_SPEC.json'
    return [*out, build, live('apply railway', build)]


def steps(result: dict, reg, world: str, names: list) -> list:
    """The commands left, in order. Each live one is for the owner to approve."""
    spec, name = result['spec'], result['spec']['name']
    w = shlex.quote(world)
    here = f'python3 scripts/structure_regroup.py --world {w}'

    def live(task, command):
        return f'python3 scripts/site_lock.py --world {w} run regroup {shlex.quote(task)} -- {command} --apply'

    out = []
    if not result['saved']:
        flags = ''.join(f' --modifies {shlex.quote(m)}' for m in result.get('modifies', ()))
        out.append(('save the combined spec and retire the old ones (spec files only)',
                    [f"{here} {' '.join(names)}{flags} --apply"]))
    elif result.get('amended'):
        flags = ''.join(f' --modifies {shlex.quote(m)}' for m in result['amended'])
        out.append(('add modifies to the saved spec (spec files only)', [f'{here} {name}{flags} --apply']))
    elif result['retire']:
        out.append((f"move the old specs still beside it: {', '.join(p.stem for p in result['retire'])} "
                    '(spec files only)', [f'{here} {name} --apply']))
    if result.get('done'):
        return _numbered(out + _dismiss_steps(result, reg, w))
    if result['waiting']:
        out.append(('LIVE, needs the go-ahead: before any undo, plan the railway under the recorded deck levels '
                    'with its original extracts, apply the saved plan, then check again: '
                    + '; '.join(result['waiting']),
                    [*_railway_commands(result['replan'], w, live), f'{here} {name}']))
    for old in result['undo']:
        command = f'python3 scripts/element_undo.py --world {w} {old}'
        lines = [command, live(f'undo {old}', command)]
        lines += [f"element_undo will refuse until: {line.replace('<name>', w).replace('<world>', w)}"
                  for line in result['readiness'][old]]
        out.append((f'LIVE, needs the go-ahead: undo {old}', lines))
    out += _dismiss_steps(result, reg, w)
    home = tuple(spec['cell'])
    if not any(f.id == name for view in reg.view().values() for f in view.features):
        dash = '-- ' if home[0] < 0 else ''
        out.append((f'record {name} on its home cell plan (journal note, no blocks)',
                    [f"python3 scripts/cell_registry.py --world {w} note --kind plan_feature --ref {name} "
                     f"--body 'road bridge' {dash}{home[0]},{home[1]}"]))
    cells = [home] + [c for c in (tuple(c) for c in result['doc']['complexes'][0]['cells']) if c != home]
    out.append(('prepare the cells the combined plan touches',
                [f'python3 scripts/cell_registry.py --world {w} prepare --cell={x},{z} --apply '
                 + ('' if (x, z) == home else '--evidence-only ') + f'--feature {name}' for x, z in cells]))
    command = f'python3 scripts/structure_build.py --world {w} site/builds/{name}.json'
    out.append(('LIVE, needs the go-ahead: build the combined bridge', [command, live(f'apply {name}', command)]))
    return _numbered(out)


def report(result: dict, reg, world: str, names: list) -> str:
    """Human summary of a :func:`regroup` result and its steps."""
    spec = result['spec']
    if result.get('done'):
        left = steps(result, reg, world, names)
        if not left:
            return f"{spec['name']}: regrouped and built; nothing left to do"
        return '\n'.join([f"{spec['name']}: regrouped and built; still to tidy:", *left])
    lines = [f"regroup as {spec['name']}: {', '.join(m['structure']['id'] for m in spec['members'])}"]
    if result['added']:
        lines.append(f"  from the map, recorded by no spec: {', '.join(result['added'])}")
    lines.append(S.report(result['doc']))
    if spec.get('modifies'):
        lines.append(f"may overwrite (modifies): {', '.join(spec['modifies'])}")
    if result.get('changed_decks'):
        lines.append(f"planned decks over rails change for way(s) {', '.join(result['changed_decks'])}")
    lines.extend(f'note: {t}' for t in result['later'])
    if result['blockers']:
        lines.extend(f'BLOCKED: {t}' for t in result['blockers'])
        return '\n'.join(lines)
    lines.append('steps (each live write needs the owner\'s go-ahead; run them one at a time):')
    lines.extend(steps(result, reg, world, names))
    return '\n'.join(lines)


def main(argv=None) -> int:
    """Dry-run a regroup, or with ``--apply`` save its specs.

    @param argv: argument vector without the program name
    @returns: 0, or 1 when the regroup is refused or blocked
    """
    import script_env
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    script_env.add_world_arg(ap)
    ap.add_argument('specs', nargs='+', help='saved structure spec names, e.g. structure_0_0_1')
    ap.add_argument('--apply', action='store_true',
                    help='save the combined spec and retire the old ones: files only, no blocks or journal')
    ap.add_argument('--modifies', action='append', default=[], metavar='PLAN',
                    help='earlier build the combined spec may overwrite, for an intended overlap; repeatable')
    args = ap.parse_args(argv)
    script_env.activate_world_from_args(args)
    from cell_registry import view_registry
    reg = view_registry()
    names = [Path(n).name.removesuffix('.json') for n in args.specs]
    try:
        result = regroup(reg, names, modifies=args.modifies)
        unsaved, amended = not result['saved'], bool(result.get('amended'))
        if args.apply and (not result['blockers'] if unsaved or amended else result['retire']):
            for path in save(result, reg.root):
                print(f'retired {path}')
            if unsaved or amended:
                print(f"saved site/builds/{result['spec']['name']}.json")
            print('spec files only: no blocks or journal entries were written')
            result = {**result, 'saved': True, 'retire': [], 'amended': []}
        elif unsaved or amended or result['retire']:
            print('dry run: nothing written')
        print(report(result, reg, args.world, names))
    except (NotReady, S.StructureRefused, ValueError) as exc:
        print(exc, file=sys.stderr)
        return 1
    return 1 if result['blockers'] else 0
