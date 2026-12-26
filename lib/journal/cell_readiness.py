"""Shared cell input and operation policy; checks never acquire data or write blocks.

Provider I/O is supplied by ``LocalEvidence``. Validation is a journal note, tied to
content identities and the cell plan; it is never a second progress database.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shlex

from cell_journal import CANCEL, GHOST_PASSES, Note, Refused, is_stream_water
from block_store import block_id
from cellmath import cell_command, cell_option
from plan_refs import covered_by_plans, uncovered_candidates


POLICY_VERSION = 2
CLI = 'python3 scripts/cell_registry.py --world <world>'


# Evidence a feature kind consumes (task 454). Map query coverage and the lidar cache are
# always required; the table only says whether aerial coverage is. A kind not listed, and
# every non-feature pass, needs all three. The railway planner reads railway lines, map
# points, roads, lidar terrain/surface and earlier railway joins, never aerial imagery. The
# structure planner (bridges, footbridges, tunnels; #598) reads mapped ways, lidar terrain and
# surface and the crossed routes' records, also never aerial imagery (task 600).
ALL_EVIDENCE = frozenset({'map', 'lidar', 'aerial'})
from feature_kinds import FEATURE_KINDS, MAP_LIDAR, feature_identity

FEATURE_EVIDENCE = {kind: MAP_LIDAR for kind in FEATURE_KINDS}


def feature_evidence_kind(reg, plan):
    """Feature kind of a journalled plan whose evidence needs differ from the default.

    A railway feature is the plan ``railway_<tx>_<tz>`` (``railway_feature.feature_name`` of
    its starting cell), a structure feature is ``structure_<tx>_<tz>_<n>``
    (``structure_feature.structure_name``); station features use ``station_<tx>_<tz>_<n>``.
    Each must stand on its home cell's plan in the
    journal; the name alone, or a plan absent from the journal, is not enough.

    @param reg: cell journal
    @param plan: plan / feature id, or None
    @returns: registered kind (railway, structure, station), or None (default evidence needs)
    """
    identity = feature_identity(plan)
    if identity is None:
        return None
    kind, cell = identity
    return kind if any(f.id == plan for f in reg.cell(cell).features) else None


def _stream_way(entry) -> str | None:
    """Map ref (``w<id>``) of a journalled stream water build, or None."""
    return entry.meta.get('way') if entry.kind == 'build' and is_stream_water(entry) else None


def declined_streams(reg, cell) -> dict:
    """``{way ref: reason}`` of the mapped streams declined in a cell and not restored (#739)."""
    out = {}
    for n in reg.notes(tuple(cell), kinds=('stream_dismiss', 'stream_restore')):
        if n['kind'] == 'stream_dismiss':
            out[n['ref']] = n['body']
        else:
            out.pop(n['ref'], None)
    return out


def stream_steps(reg, cell, ways, *, has_lidar=None):
    """The stream water step of each mapped waterway that is not finished in a cell (#726).

    The step's record is its latest landed build, or the ``stream_pass`` note of a run that
    planned nothing. Either may list cells whose own stream step must build a weir first
    (``waiting``), where a later stream record makes the step runnable again, cells whose
    terrain was missing beside the water (``terrain``), where later landed ghost or real ground
    does, or cells without lidar heights (``lidar``), where the heights being there does. A step
    is offered once per such change, never on its own. Undoing a stream build voids the records
    before the undo. A way declined in a cell (:func:`declined_streams`) has no step there, and
    no other cell waits for it; restoring it makes the steps that recorded that cell runnable again.

    @param reg: cell journal
    @param cell: ``(tx, tz)``
    @param ways: map refs (``w<id>``) of the open waterways that reach the cell
    @param has_lidar: ``callable(cell) -> bool`` (default: ``stream_water.has_lidar``)
    @returns: ``[{'way', 'status': 'pending' | 'waiting', 'cells': [stream cell 'tx,tz', ...],
        'terrain': [terrain cell 'tx,tz', ...], 'lidar': [lidar cell 'tx,tz', ...]}, ...]``
    """
    cell = tuple(cell)
    out = []
    for way in sorted(set(ways) - set(declined_streams(reg, cell))):
        record = _stream_record(reg, cell, way)
        if record is None:
            out.append({'way': way, 'status': 'pending', 'cells': [], 'terrain': [], 'lidar': []})
            continue
        seq, waiting, terrain, lidar = record
        if not (waiting or terrain or lidar):
            continue
        if lidar and has_lidar is None:
            from stream_water import has_lidar
        moved = (any((later := _stream_record(reg, _cell_of_text(other), way)) and later[0] > seq
                     for other in waiting)
                 or any(_restored(reg, _cell_of_text(other), way) > seq for other in waiting)
                 or any(_terrain_landed(reg, _cell_of_text(other)) > seq for other in terrain)
                 or any(has_lidar(_cell_of_text(other)) for other in lidar))
        waiting = [other for other in waiting if way not in declined_streams(reg, _cell_of_text(other))]
        if moved or waiting or terrain or lidar:
            out.append({'way': way, 'status': 'pending' if moved else 'waiting', 'cells': waiting,
                        'terrain': list(terrain), 'lidar': list(lidar)})
    return out


def _cell_of_text(text):
    return tuple(map(int, text.split(',')))


def _restored(reg, cell, way) -> int:
    """Journal seq at which a declined way was last restored in a cell, 0 when it never was."""
    return max((n['seq'] for n in reg.notes(cell, kinds=('stream_restore',)) if n['ref'] == way), default=0)


def _terrain_landed(reg, cell) -> int:
    """Journal seq at which a cell's ghost or real ground last landed, 0 when it never did."""
    return max((e.finish_seq for e in reg.entries(cells=[cell]) if e.kind == 'build' and e.cell == cell
                and e.pass_ in ('ghost-ground', 'ground') and e.status == 'landed' and not e.undone), default=0)


def _stream_record(reg, cell, way):
    """``(seq, stream cells, terrain cells, lidar cells)`` of a way's current stream step record in a cell, or None."""
    builds, undone_at = {}, 0
    for e in reg.entries(cells=[cell]):
        if e.cell == cell and _stream_way(e) == way:
            builds[e.seq] = e
        elif e.kind == 'undo' and e.status == 'landed' and builds.keys() & set(e.targets):
            undone_at = e.seq
    def row(seq, body):
        return seq, *(tuple(body.get(key, ())) for key in ('waiting', 'terrain', 'lidar'))
    records = [row(e.seq, e.meta) for e in builds.values()
               if not e.undone and e.status in ('landed', 'mismatched')]
    records += [row(n['seq'], json.loads(n['body']))
                for n in reg.notes(cell, kinds=('stream_pass',)) if n['ref'] == way]
    latest = max(records, default=None)
    return latest if latest and latest[0] > undone_at else None


def stream_command(cell):
    """The command that runs a cell's stream water step under the site lock."""
    c = f'{cell[0]},{cell[1]}'
    return (f'python3 scripts/site_apply.py --world <world> run --owner <owner> --task "stream {c}" -- '
            f'python3 scripts/stream_water.py --world <world> {cell_option(cell)} --apply')


def stream_text(step):
    """One unfinished stream step in words.

    @param step: a :func:`stream_steps` row
    """
    if step['status'] == 'waiting':
        waits = [f"{what} of cell {', '.join(cells)}" for what, cells in (
            ('the stream step', step['cells']), ('the missing terrain', step['terrain']),
            ('the lidar heights', step['lidar'])) if cells]
        rerun = ' (rerun the stream step if that terrain is already there)' if step['terrain'] else ''
        return f"stream {step['way']}: pools wait on {' and '.join(waits)}{rerun}"
    return f"stream {step['way']}: water step pending"


def needs_aerial(kind) -> bool:
    """Whether a feature kind (None: no feature scope) requires aerial coverage."""
    return 'aerial' in FEATURE_EVIDENCE.get(kind, ALL_EVIDENCE)


def _aerial_coverage_blocker(facts: dict) -> str:
    """User-facing aerial gap line with an uncovered column count when known.

    @param facts: readiness evidence facts including ``aerial_coverage``
    @returns: blocker string that names uncovered columns when ``aerial_uncovered`` is set
    """
    uncovered = facts.get('aerial_uncovered')
    covered = facts.get('aerial_covered')
    if uncovered is None or covered is None:
        return f"aerial coverage: {facts['aerial_coverage']:.1%}"
    from aerial_coverage import coverage_fraction_text
    return (f'aerial coverage: {uncovered} uncovered columns '
            f'({coverage_fraction_text(covered, uncovered)})')


def aerial_download_action(cell, *, registry):
    """Name the planned mosaic download for the centre of this journal cell."""
    import cellmath
    size = registry.cell_size or cellmath.cell_size()
    x, z = (axis * size + size // 2 for axis in cell)
    command = (f'python3 shims/aerial_mosaic.py --world <world> --at={x},{z} '
               f'--zoom 19 --size 5 --dir aerial/cell-{cell[0]}-{cell[1]}-z19 '
               f'--place cell-{cell[0]}-{cell[1]} --add')
    return f'{command} --dry-run, then {command}'


def reapply_command(plan, layer, cell, *, registry):
    """The command that re-applies ``plan`` (a ``layer`` entry whose own cell is ``cell``).

    @param registry: the journal being checked (also used by reapply's provenance preflight)
    @returns: replayable feature command or evidence-led redo, redo_layer for ground/trees/decor,
      else undo and rebuild
    """
    if layer == 'feature' and any(e.kind == 'build' and is_stream_water(e) for e in registry.entries(plan=plan)):
        return f'python3 scripts/element_undo.py --world <world> {plan} --apply, then {stream_command(cell)}'
    if layer == 'feature':
        from feature_reapply import prepare
        try:
            prepare(plan, registry=registry)
        except SystemExit as exc:
            return (f'use the redo skill for feature {plan} (redesign from evidence); '
                    f'reapply not offered: {exc}')
        return f'python3 scripts/reapply_feature.py --world <world> {plan} --apply'
    if layer in ('ground', 'trees', 'decor'):
        return f'python3 scripts/redo_layer.py --world <world> {cell_option(cell)} --layers {layer} --apply'
    if layer == 'labels':
        return f'python3 scripts/road_labels.py --world <world> {cell_option(cell)} --apply'
    return f'python3 scripts/element_undo.py --world <world> {plan} --apply, then rebuild it'


STALE_VERB = {'landed': 'landed', 'mismatched': 'applied mismatched', 'begun': 'begun (unfinished)'}


def stale_ground(reg, cell):
    """Why the cell's ground is stale: feature entries that changed the cell after its last landed ground.

    The ground pass shapes the surface around the features standing when it ran, so a feature
    built, rebuilt or begun after it leaves the ground stale (task 285), unless it still meets
    that ground the same way (``feature_unchanged``, task 775). Order is the journal's
    begin order (the ``ts`` shown), not landing order: ``reconcile --fix`` can land an old entry
    much later without re-planning it. Every live feature entry touching the cell counts, a
    neighbour's feature included. Undone and abandoned entries do not; mismatched and begun ones
    are reported with their status, because they wrote blocks too.

    @param reg: cell journal
    @param cell: ``(tx, tz)``
    @returns: ``{'plan', 'ts', 'causes': [text, ...], 'trees', 'decor'}`` or None when the ground
      is current or not generated; ``trees``/``decor`` say whether those layers have landed entries
    """
    cell = tuple(cell)
    entries = [e for e in reg.entries(cells=[cell]) if e.kind == 'build' and not e.undone]
    grounds = [e for e in entries if e.pass_ == 'ground' and e.cell == cell and e.status == 'landed']
    if not grounds:
        return None
    ground = max(grounds, key=lambda e: e.seq)
    later = {}
    for e in entries:
        if (e.pass_ == 'feature' and e.status in STALE_VERB and e.seq > ground.seq
                and not is_stream_water(e)):    # planned against that ground (#726)
            later[e.plan] = e                               # entries come in seq order: keep the latest
    later = {plan: e for plan, e in later.items()
             if not reg.feature_unchanged(plan, cell, ground.seq)}     # task 775
    if not later:
        return None
    causes = [f'ground {ground.ts[:16]} is older than feature {e.plan} {STALE_VERB[e.status]} {e.ts[:16]}'
              for e in sorted(later.values(), key=lambda e: e.seq)]
    landed = {e.pass_ for e in entries if e.cell == cell and e.status == 'landed'}
    return {'plan': ground.plan, 'ts': ground.ts, 'causes': causes,
            'trees': 'trees' in landed, 'decor': 'decor' in landed}


def ground_redo_command(cell, stale):
    """The redo that refreshes a stale ground, with the cell's landed trees/decor redone after it.

    The ground pass does not count the cell's own trees and decor as owners, so they are undone and
    re-applied in the same checked sequence.

    @param cell: ``(tx, tz)``
    @param stale: :func:`stale_ground` result
    @returns: command text
    """
    layers = ['ground'] + [layer for layer in ('trees', 'decor') if stale.get(layer)]
    return f'python3 scripts/redo_layer.py --world <world> {cell_option(cell)} --layers {",".join(layers)} --apply'


def planned_elsewhere(reg, cell):
    """Feature ids and map refs planned or dismissed in any other cell: a cross-cell feature is one thing (task 288).

    A map-ref feature (a building or water body) planned, or deliberately dismissed, in its
    home cell is accounted for in every other cell its footprint touches. House groups match
    by the same recorded map refs (#233), so two terraces that share a street name stay
    distinct when their ways differ. A plan named ``<prefix>_w<osmid>`` covers ``w<osmid>``
    too (task 293, see ``plan_refs``).

    @param reg: cell journal
    @param cell: ``(tx, tz)``
    @returns: set of feature ids and the map refs those plans cover
    """
    cell = tuple(cell)
    ids = {fid for c, v in reg.view().items() if c != cell
           for fid in {f.id for f in v.features} | reg.plan_dismissed_ids(c)}
    return covered_by_plans(reg.root, ids, registry=reg, cells=[c for c in reg.view() if c != cell])


def planned_here(reg, cell):
    """Feature ids and map refs planned, built or dismissed in this cell (task 293).

    @param reg: cell journal
    @param cell: ``(tx, tz)``
    @returns: set of feature ids and the map refs those plans cover
    """
    cell = tuple(cell)
    return covered_by_plans(reg.root, {f.id for f in reg.cell(cell).features} | reg.plan_dismissed_ids(cell),
                            registry=reg, cells=[cell])


def clearing_command(cell, blocker, *, registry, plan=None, layer=None, ref=None, owner_cell=None, stale=None,
                     feature=None):
    """The sanctioned command that clears one preflight blocker, or what only the owner can supply.

    Every blocker ``ReadinessPolicy.check`` raises is answered here, so a refusal never
    leaves hand-editing blocks or the journal as the only way forward (task 284).

    @param cell: ``(tx, tz)``
    @param blocker: the blocker text
    @param registry: the journal being checked
    @param plan: owning plan, for a mismatched apply
    @param layer: journal pass of that plan (feature, ground, trees, decor)
    @param ref: note ref, for a coverage warning
    @param owner_cell: the mismatched entry's own cell (a neighbour's entry may touch ``cell``)
    @param stale: :func:`stale_ground` result, for a stale-ground blocker
    @param feature: railway feature id the check was scoped to; prepare repeats it
    @returns: command text
    """
    c = f'{cell[0]},{cell[1]}'
    at = cell_option(cell)
    scope = f' --feature {feature}' if feature else ''
    if blocker.startswith('ground stale:'):
        return ground_redo_command(cell, stale or {})
    if blocker.startswith('recovery: mismatched apply'):
        return (f'{cell_command(f"{CLI} reconcile", c, options="--fix")} (re-writes the blocks the entry owns, not the space '
                'it cleared, and lands it once both read back); '
                f'if it reports still mismatched, {reapply_command(plan, layer, owner_cell or cell, registry=registry)} '
                '(a redo is allowed past its own mismatch)')
    if blocker == 'recovery: unfinished apply':
        return cell_command('python3 scripts/site_recover.py --world <world> recover', c, options='--apply')
    if blocker.startswith('hold:'):
        return f'{cell_command(f"{CLI} hold clear", c)} (only once the owner who set the hold agrees)'
    if blocker.startswith('coverage warning '):
        return cell_command(f'{CLI} dismiss-coverage', c, options=f'--warning-id {ref} --reason "<why>"')
    if blocker.startswith(('map query coverage', 'map coverage dismissal stale')):
        command = cell_command(f'{CLI} dismiss-clip-coverage', c, options='--reason "<why>"')
        return f'{command} (or fix the map extract, then prepare)'
    if blocker.startswith('evidence validation'):
        return f'{CLI} prepare {at} --apply --evidence-only{scope} (records no feature plans)'
    if blocker.startswith('feature plans:'):
        dismiss = cell_command('dismiss-feature', c, options='--feature <id> --reason "<why>"')
        return f'{CLI} propose-features {at} --record, then {dismiss} for any you reject'
    if blocker.startswith('map read error'):
        return f'{CLI} check {at} (fix the named map or lidar input first; no command applies)'
    if blocker.startswith(('validation', 'terrain:', 'candidate evidence error')):
        return f'{CLI} prepare {at} --apply{scope}'
    if blocker.startswith('aerial coverage'):
        return aerial_download_action(cell, registry=registry) + f', then {CLI} prepare {at} --apply{scope}'
    if blocker.startswith('lidar cache'):
        return f'acquire the listed missing local lidar files, then {CLI} prepare {at} --apply{scope}'
    if blocker == 'generated ground required':
        return f'python3 scripts/ground_layer.py --world <world> {at} --apply'
    if blocker.startswith('planned features must land'):
        return f'{CLI} next {at} (builds the planned features of the cell)'
    return f'{CLI} check {at} (read the blocker; none of the known commands applies)'


def describe_blockers(report):
    """One refusal line: each blocker followed by the command that clears it.

    @param report: a ``ReadinessPolicy.check`` report
    @returns: blocker text, followed by named questions for decisions that need an owner
    """
    clear = report.get('clear_with', {})
    text = '; '.join(f'{b} [clear: {clear[b]}]' if b in clear else b for b in report['blockers'])
    from owner_question import owner_question
    for blocker in report['blockers']:
        if blocker.startswith('hold:'):
            world = shlex.quote(Path(report['world']).name) if report.get('world') else '<world>'
            command = clear[blocker].split(' (only once', 1)[0].replace('<world>', world)
            text += '\n' + owner_question(
                'clear-cell-hold', f'Does the owner who set the hold agree to clear it in cell {report["cell"]}?',
                changes=f'Clear only this hold: {blocker}', command=command,
                choices=('owner agrees to clear this hold', 'keep held'))
    return text


def content_id(value) -> str:
    """Stable identity for JSON-able policy inputs."""
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def validation_staleness(accepted, parts):
    """Explain changed validation inputs without altering their combined identity.

    @param accepted: the last readiness note's decoded body
    @param parts: current policy, evidence facts identity and cell plan inputs
    @returns: stale blocker text, including plan ids added, changed or removed
    """
    previous = accepted.get('revision_parts')
    if previous is None:
        return 'validation stale (cause unknown: validation predates cause tracking)'
    causes = []
    if previous['policy'] != parts['policy']:
        causes.append(f"policy version changed: {previous['policy']} -> {parts['policy']}")
    if previous['evidence'] != parts['evidence']:
        causes.append('evidence facts changed')
    old, new = previous['plans'], parts['plans']
    if content_id(old) != content_id(new):
        old_ids, new_ids = set(old['features']), set(new['features'])
        added, removed = new_ids - old_ids, old_ids - new_ids
        histories = []
        for plan in (old, new):
            by_id = {}
            for note in plan['notes']:
                if note['kind'] in ('plan_feature', 'plan_feature-dismiss'):
                    by_id.setdefault(note['ref'], []).append(note)
            histories.append(by_id)
        before, after = histories
        changed = {fid for fid in before.keys() | after.keys() if before.get(fid) != after.get(fid)}
        changed -= added | removed
        details = [f'{label}: {", ".join(sorted(ids))}' for label, ids in
                   (('added', added), ('changed', changed), ('removed', removed)) if ids]
        if ([n for n in old['notes'] if n['kind'] == 'clip_coverage-dismiss'] !=
                [n for n in new['notes'] if n['kind'] == 'clip_coverage-dismiss']):
            details.append('coverage dismissal changed')
        causes.append('plan identity changed' + (': ' + '; '.join(details) if details else ''))
    if not causes and accepted.get('revision') != content_id([parts['policy'], parts['evidence'], parts['plans']]):
        causes.append('revision identity changed')
    return 'validation stale (' + '; '.join(causes) + ')'


def evidence_identity(parts):
    """Identity of a cell's evidence alone: policy version and evidence facts, no plans (task 292)."""
    return content_id([parts['policy'], parts['evidence']])


def evidence_staleness(previous, parts):
    """Blocker for a cross-cell neighbour whose evidence is not current.

    @param previous: ``revision_parts`` of the latest evidence check or full validation, or None
    @param parts: current ``revision_parts``
    @returns: blocker text
    """
    if previous is None:
        return 'evidence validation required'
    causes = []
    if previous['policy'] != parts['policy']:
        causes.append(f"policy version changed: {previous['policy']} -> {parts['policy']}")
    if previous['evidence'] != parts['evidence']:
        causes.append('evidence facts changed')
    return 'evidence validation stale (' + '; '.join(causes or ['cause unknown']) + ')'


def changed_evidence_inputs(previous, current):
    """Bounded changed-file explanation; older stamps never imply a known filename."""
    if 'evidence_inputs' not in previous or 'evidence_inputs' not in current:
        return 'source paths were not recorded in this build stamp'
    old, new = dict(previous['evidence_inputs']), dict(current['evidence_inputs'])
    changes = [f'{"added" if path not in old else "removed" if path not in new else "changed"} {path}'
               for path in sorted(old.keys() | new.keys()) if old.get(path) != new.get(path)]
    if len(changes) > 8:
        changes = changes[:8] + [f'{len(changes) - 8} more changed inputs']
    return '; '.join(changes) if changes else 'evidence facts changed; recorded source files are unchanged'


def required_cells(pass_, primary, touched, positions, cell_size):
    """Cells that must be ready before a build of ``pass_`` may begin.

    Canopy overhang is owned by the trunk cell. Neighbour preparation must not stop
    leaves; other writes retain the normal readiness gate. The journal still tracks
    every touched cell for flight/ownership/undo.

    @param positions: planned ``{(x, y, z): state}``
    @returns: set of ``(tx, tz)``
    """
    if pass_ != 'trees':
        return set(touched)
    import cellmath
    return {primary} | {cellmath.cell_of(x, z, cell_size) for (x, _y, z), state in positions.items()
                        if not block_id(state).endswith('_leaves')}


class ReadinessPolicy:
    """Evaluate one named cell against provider facts and journal prerequisites."""

    def __init__(self, registry, evidence, *, require_plan_identity=False):
        self.reg = registry
        self.evidence = evidence
        self.require_plan_identity = require_plan_identity

    def check(self, cell, operation='build', *, inspect_candidates=True, require_validation=True,
              redoing=(), neighbour=False, feature=None):
        """Read-only report, including cells never mentioned in the journal.

        ``neighbour`` checks a cell that a cross-cell feature touches but is not planned in
        (task 292): it needs only its evidence current (a ``readiness_evidence`` note, or a full
        validation whose policy and evidence parts still match), never its own feature groups
        accounted for. Its other blockers (coverage, terrain, hold, recovery) are unchanged.

        ``build`` checks preparation prerequisites. Ground requires all planned features
        landed; trees/decor additionally require generated, current ground.

        ``redoing`` names plans about to be re-applied: a plan's own mismatched apply does not
        block its redo (the redo's undo and new readback replace it). A mismatched entry that
        later landed entries have wholly superseded (it owns no position) blocks nothing.
        Every blocker has its clearing command in ``clear_with``.

        ``feature`` names the journalled feature this check serves. When it is a railway
        (:func:`feature_evidence_kind`) aerial coverage is not required, for the primary cell and
        its neighbours alike (task 454); map coverage, lidar and terrain still are. Without it,
        or for any other feature, nothing changes.

        A feature entry later than the cell's last landed ground makes the ground stale
        (``ground_stale`` causes, ``ground_redo`` command): the cell is not complete, and trees/decor
        are refused until the ground is redone (unless the redo names the ground plan in
        ``redoing``). It never blocks ground or feature work, so ``next`` can offer the redo.

        ``streams`` lists the stream water steps left on generated ground (:func:`stream_steps`):
        they block no operation, but the cell is not complete.
        """
        cell = tuple(cell)
        v = self.reg.cell(cell)
        blockers, warnings = [], []
        kind = feature_evidence_kind(self.reg, feature)
        aerial = needs_aerial(kind)
        feature = feature if kind else None
        try:
            facts = self.evidence.facts(cell)
        except (OSError, ValueError, LookupError, RuntimeError, ImportError, AttributeError,
                TypeError) as exc:
            return {'world': str(self.reg.root), 'cell': f'{cell[0]},{cell[1]}',
                    'operation': operation, 'ground': v.ground, 'revision': None,
                    'blockers': [f'evidence error: {exc}'], 'warnings': [],
                    'clear_with': {f'evidence error: {exc}': f'{CLI} check {cell_option(cell)} '
                                   '(fix the named input; no command applies)'},
                    'ready': False, 'complete': False, 'validated': False}
        parts = {'policy': POLICY_VERSION, 'evidence': facts['revision'], 'plans': self.plan_identity(cell)}
        if 'input_identities' in facts:
            parts['evidence_inputs'] = facts['input_identities']  # Diagnostics only; combined identity stays unchanged.
        revision = content_id([parts['policy'], parts['evidence'], parts['plans']])
        validations = self.reg.notes(cell, kinds=('readiness',))
        accepted = json.loads(validations[-1]['body']) if validations else None
        if accepted:
            stamp, recorded = self._restated(cell, accepted.get('revision'), accepted.get('revision_parts'),
                                             revision, parts)
            accepted = {**accepted, 'revision': recorded, **({'revision_parts': stamp} if stamp else {})}
        validated = bool(accepted and accepted.get('revision') == revision)
        if validated and not (inspect_candidates and accepted.get('deferred')):
            warnings += accepted.get('warnings', [])
        checks = self.reg.notes(cell, kinds=('readiness_evidence',))
        records = [self._restated(cell, None, p, revision, parts)[0] for p in (
            (accepted or {}).get('revision_parts'),
            json.loads(checks[-1]['body'])['revision_parts'] if checks else None) if p]
        previous = records[-1] if records else None
        evidence_validated = validated or any(evidence_identity(p) == evidence_identity(parts)
                                              for p in records)
        if neighbour:
            inspect_candidates = False
            if require_validation and not evidence_validated:
                blockers.append(evidence_staleness(previous, parts))
        elif require_validation and not validated:
            blockers.append(validation_staleness(accepted, parts) if accepted else 'validation required')
        candidates = []
        deferred = list((accepted or {}).get('deferred', [])) if validated else []
        audit = None
        full_audit = not validated or bool(deferred)
        if inspect_candidates:
            # A validated cell still answers for its roof outlines (#776): cells validated before
            # roofs were offered as work must not read as complete over one.
            audit = self.evidence.candidates if full_audit else getattr(self.evidence, 'roofs', None)
        if audit is not None:
            try:
                candidates = audit(self.reg, cell)
                if full_audit:
                    deferred = getattr(self.evidence, 'deferred', lambda c: [])(cell)
                accounted = planned_here(self.reg, cell)
                elsewhere = planned_elsewhere(self.reg, cell)
                covered = accounted | elsewhere
                kept = []
                for c in candidates:
                    if c['id'] in accounted:
                        continue
                    for part in uncovered_candidates(c, covered):
                        kept.append(part)
                candidates = kept
            except (OSError, ValueError, LookupError, RuntimeError, ImportError) as exc:
                blockers.append(f'candidate evidence error: {exc}')
            if candidates:
                blockers.append(f'feature plans: {len(candidates)} eligible groups unaccounted for')
            evidence_warnings = getattr(self.evidence, 'warnings', None)
            if full_audit and evidence_warnings is not None:
                warnings += evidence_warnings(cell)
        streams = []
        waterways = getattr(self.evidence, 'waterways', None)
        if waterways is not None and v.ground == 'generated' and not neighbour:
            try:
                streams = stream_steps(self.reg, cell, waterways(cell))
            except (OSError, ValueError, LookupError, RuntimeError, ImportError, AttributeError,
                    TypeError, SystemExit) as exc:
                blockers.append(f'map read error (stream water step unchecked): {exc}')
        if facts['clip_coverage'] < 1 and not self.reg.clip_coverage_dismissed(cell):
            blockers.append(f"map query coverage: {facts['clip_coverage']:.1%}")
        if self.reg.clip_coverage_dismissed(cell):
            dismissals = self.reg.notes(cell, kinds=('clip_coverage-dismiss',))
            if not dismissals[-1].get('ref'):
                warnings.append('legacy unversioned map coverage dismissal; audit its reason')
            # A complete query needs no dismissal; dismiss-clip-coverage rightly refuses it.
            elif facts['clip_coverage'] < 1 and dismissals[-1]['ref'] != facts.get('map_revision', facts['revision']):
                blockers.append('map coverage dismissal stale')
        if aerial and facts['aerial_coverage'] < 1:
            blockers.append(_aerial_coverage_blocker(facts))
        if facts['lidar_missing']:
            blockers.append('lidar cache: missing local tiles')
        if v.ground not in ('ghost', 'generated'):
            blockers.append('terrain: focus ghost baseline required')
        if v.hold:
            blockers.append(f'hold: {v.hold}')
        if v.in_flight:
            blockers.append('recovery: unfinished apply')
        latest = {}
        for entry in self.reg.entries(cells=[cell]):
            if entry.kind == 'build' and not entry.undone:
                latest[entry.plan] = entry
        stuck = [e for e in latest.values() if e.status == 'mismatched' and e.plan not in redoing
                 and self.reg.mismatch_open(e.seq, first=cell)]
        blockers += [f'recovery: mismatched apply {e.plan}' for e in stuck]
        blockers += [f'coverage warning {n.ref}: {n.body}' for n in v.notes if n.kind == 'coverage']
        if operation in ('ground', 'trees', 'decor', 'labels'):
            pending = sorted(f.id for f in v.features if f.status not in ('built', 'retired-candidate'))
            override = self.reg.ground_order_override(cell) if operation == 'ground' else None
            if override and any(e.kind == 'build' and e.pass_ == 'ground' and not e.undone and e.seq > override[2]
                                for e in self.reg.entries(cells=[cell])):
                override = None     # one ground write per authorisation: a redo asks the owner again
            if pending and override and set(pending) <= override[0]:
                # The owner chose ground first (#631), once: the ground it allowed ends it. Ground only: trees and decor never take this,
                # and a feature planned later is not covered, so it blocks again until re-authorised.
                # The ground goes stale when a listed feature lands, so the redo path stays open.
                warnings.append('ground written before planned features land (owner override: '
                                f'{override[1]}): ' + ', '.join(pending))
            elif pending:
                covered = sorted(f'{f.id} -> {f.covered_by}' for f in v.features if f.covered_by)
                detail = '; covered by built plan: ' + ', '.join(covered) if covered else ''
                blockers.append(f'planned features must land before {operation}: ' + ', '.join(pending) + detail)
        if operation in ('trees', 'decor', 'labels'):
            if v.ground != 'generated':
                blockers.append('generated ground required')
        stale = stale_ground(self.reg, cell)
        if stale and operation in ('trees', 'decor', 'labels') and stale['plan'] not in redoing:
            blockers += [f'ground stale: {cause}' for cause in stale['causes']]
        states = {layer: self.layer_state(cell, layer, revision, parts) for layer in ('trees', 'decor', 'labels')}
        current = {layer: state['status'] == 'current' for layer, state in states.items()}
        done = {layer: state['status'] in ('current', 'dirty') for layer, state in states.items()}
        dirty = {layer: state for layer, state in states.items() if state['status'] == 'dirty'}
        if operation == 'labels':
            for layer in ('trees', 'decor'):
                if not done[layer]:
                    blockers.append(f'current {layer} required before labels')
        dirty_warnings = [dirty_layer_text(layer, state) for layer, state in dirty.items()]
        warnings += dirty_warnings
        if neighbour:
            actions = ([] if evidence_validated else
                       [f'prepare {cell_option(cell)} --apply --evidence-only'
                        + (f' --feature {feature}' if feature else '')])
        else:
            actions = ([f'prepare {cell_option(cell)} --apply' + (f' --feature {feature}' if feature else '')]
                       if not validated else [])
        if not neighbour and not validated:
            actions.append('Full prepare records feature plans; evidence-only preparation does not. '
                           'Resolve any deferred-group owner questions before applying.')
        if aerial and facts['aerial_coverage'] < 1:
            actions.append(aerial_download_action(cell, registry=self.reg))
        if facts['lidar_missing']:
            actions.append('acquire the listed lidar files explicitly before prepare --apply')
        if v.in_flight or stuck:
            actions.append('resolve interrupted/mismatched work with site_recover or reconcile')
        actions += [stream_text(step) for step in streams]
        # A roof with no walls has its own build form (#777): say it wherever one is outstanding.
        roof_hints = {}
        hinter = getattr(self.evidence, 'roof_hints', None)
        if hinter is not None and not neighbour:
            unbuilt = [f.id for f in v.features if f.status not in ('built', 'retired-candidate')]
            unbuilt += [c['id'] for c in candidates if c.get('kind') == 'roof']
            try:
                roof_hints = hinter(cell, sorted(set(unbuilt)))
            except (OSError, ValueError, LookupError, RuntimeError, ImportError) as exc:
                warnings.append(f'roof build advice unavailable: {exc}')
            actions += [roof_hints[i] for i in sorted(roof_hints)]
        redo = ground_redo_command(cell, stale) if stale else None
        if stale:
            actions.append(f'redo the stale ground (offered, never started automatically): {redo}')
        by_plan = {e.plan: e for e in stuck}
        refs = {f'coverage warning {n.ref}: {n.body}': n.ref for n in v.notes if n.kind == 'coverage'}
        clear_with = {}
        for b in blockers:
            e = by_plan.get(b.removeprefix('recovery: mismatched apply '))
            clear_with[b] = clearing_command(cell, b, registry=self.reg, plan=e.plan if e else None,
                                             layer=e.pass_ if e else None, ref=refs.get(b),
                                             owner_cell=e.cell if e else None, stale=stale,
                                             feature=feature)
            if roof_hints and b.startswith('planned features must land'):
                clear_with[b] += '; ' + '; '.join(roof_hints[i] for i in sorted(roof_hints))
        return {'world': str(self.reg.root), 'cell': f'{cell[0]},{cell[1]}',
                **({'roof_hints': roof_hints} if roof_hints else {}),
                **facts, **({'feature_evidence': kind} if kind else {}),
                'revision': revision, 'revision_parts': parts, 'evidence_revision': facts['revision'],
                'journal_revision': self.reg.planning_revision([cell]),
                'validated': validated, 'evidence_validated': evidence_validated,
                'scope': 'evidence' if neighbour else 'full', 'operation': operation, 'ground': v.ground,
                'candidates': candidates, 'deferred': deferred, 'next_actions': actions,
                'trees_current': current['trees'], 'decor_current': current['decor'],
                'trees_done': done['trees'], 'decor_done': done['decor'], 'dirty_layers': dirty,
                'labels_current': current['labels'], 'labels_done': done['labels'],
                'layer_states': states, 'dirty_warnings': dirty_warnings,
                'blockers': blockers, 'clear_with': clear_with, 'warnings': warnings,
                'ground_stale': stale['causes'] if stale else [], 'ground_redo': redo,
                'streams': streams,
                'ready': not blockers,
                'complete': (validated and v.done and not blockers and not stale and not deferred and not streams
                             and done['trees'] and done['decor'] and done['labels'])}

    def layer_state(self, cell, layer, revision, parts):
        """Fold landed input identity, hard support changes and owner inspection notes."""
        entries = [e for e in self.reg.entries(cells=[cell]) if e.kind == 'build'
                   and e.pass_ == layer and e.cell == cell and not e.undone and e.status != 'abandoned']
        latest = max(entries, key=lambda e: e.seq, default=None)
        invalid = {'status': 'invalid', 'causes': [f'no landed {layer} build']}
        if not latest or latest.status != 'landed' or not getattr(self.reg.cell(cell), layer):
            return invalid
        original = latest.meta.get('readiness_revision')
        if not original:
            return {**invalid, 'entry_seq': latest.seq,
                    'causes': [f'legacy build {latest.plan} has no readiness stamp'],
                    'redo': reapply_command(latest.plan, layer, cell, registry=self.reg)}
        stamp = latest.meta.get('readiness_parts')
        if stamp is None:
            # Existing stamped journals need no migration: recover the matching validation.
            for note in self.reg.notes(cell, kinds=('readiness',)):
                body = json.loads(note['body'])
                if note['seq'] < latest.seq and body.get('revision') == original:
                    stamp = body.get('revision_parts')
        since = latest.finish_seq
        stamped_revision = original
        for note in self.reg.notes(cell, kinds=('layer_inspected',)):
            body = json.loads(note['body'])
            if note['ref'] == layer and body.get('entry_seq') == latest.seq:
                stamp, stamped_revision, since = body['revision_parts'], body['revision'], note['seq']
        stamp, stamped_revision = self._restated(cell, stamped_revision, stamp, revision, parts)
        writes = self.reg.layer_changes(cell, latest.seq, since)
        # A rebuild that changed nothing the layer met is no change (task 775); a legacy build
        # without recorded parts keeps every write.
        changes = [c for c in writes if not c.get('unchanged')] if stamp else writes
        state = {'status': 'invalid', 'entry_seq': latest.seq, 'built_revision': original,
                 'accepted_revision': stamped_revision, 'changes': changes,
                 'causes': [], 'redo': reapply_command(latest.plan, layer, cell, registry=self.reg)}
        # A height change under the layer is hard; one clear of it only marks the layer dirty.
        if any(c['kind'] == 'ground' and c['overlap_columns'] for c in changes):
            state['causes'] = [c['cause'] for c in changes if c['kind'] == 'ground']
            return state
        if stamp and (stamp.get('policy'), stamp.get('evidence')) != (parts['policy'], parts['evidence']):
            if stamp.get('policy') != parts['policy']:
                state['causes'].append(f"policy changed after build: {stamp.get('policy')} -> {parts['policy']}")
            if stamp.get('evidence') != parts['evidence']:
                state['causes'].append('evidence changed after build: ' + changed_evidence_inputs(stamp, parts))
            return state
        # Equal combined revisions are sufficient for existing journals with no recoverable parts.
        # A revision mismatch needs a known unchanged evidence identity before softening.
        relisted = (stamped_revision != revision
                    and not self._only_relisted(cell, latest.seq, since, stamp, parts))
        if relisted:
            changes = writes        # the plan list really changed: report every write
        # A ground change clear of the layer explains no plan change, so it cannot soften one.
        if relisted and (not stamp or all(c['kind'] == 'ground' for c in changes)):
            state['causes'] = [('readiness identity changed; legacy stamp cannot identify which evidence changed'
                                if not stamp else 'plan identity changed after build')]
            return state
        if changes:
            if not stamp:
                state['causes'] = ['legacy stamp cannot establish unchanged evidence after later writes']
                return state
            causes = []
            for c in changes:       # repeated ground rewrites read the same; one line is enough
                if c['kind'] != 'ground' or c['cause'] not in causes:
                    causes.append(c['cause'])
            state.update(status='dirty', causes=causes,
                         redo=reapply_command(latest.plan, layer, cell, registry=self.reg))
        else:
            state['status'] = 'current'
        return state

    def _only_relisted(self, cell, layer_seq, since, stamp, parts):
        """Whether a plan-list change leaves the layer's inputs as they were (tasks 775, 796).

        True when every feature id added, removed or re-noted either stood around the layer and
        stands unchanged now, or is named by no changed note and only clips the cell as a fringe
        (:meth:`CellRegistry.feature_only_clips`). Any other plan not built, or a note naming no
        feature, changes what a layer may fill.
        """
        old, new = (stamp or {}).get('plans'), parts['plans']
        if old is None:
            return False
        notes = {json.dumps(n, sort_keys=True): n.get('ref', '') for n in [*old['notes'], *new['notes']]}
        kept = ({json.dumps(n, sort_keys=True) for n in old['notes']}
                & {json.dumps(n, sort_keys=True) for n in new['notes']})
        ids = set(old['features']) ^ set(new['features'])
        noted = {ref for key, ref in notes.items() if key not in kept}
        ids |= noted
        return bool(ids) and all(self.reg.feature_unchanged(i, cell, layer_seq, since)
                                 or (i not in noted and self.reg.feature_only_clips(i, cell, layer_seq))
                                 for i in ids)

    def _restated(self, cell, recorded, stamp, revision, parts):
        """A recorded (stamp, revision) in today's terms when the cell reads the same (task 714).

        @param recorded: recorded combined revision, or None
        @param stamp: recorded ``revision_parts``, or None when none can be recovered
        @returns: ``(stamp, revision)``; unchanged unless the evidence provider proves equivalence
        """
        restate = getattr(self.evidence, 'restate', None)
        if restate is None:
            return stamp, recorded
        if stamp is None:
            if recorded != revision and recorded == content_id(
                    [parts['policy'], self.evidence.whole_file_revision(cell), parts['plans']]):
                return parts, revision
            return stamp, recorded
        if stamp.get('evidence') == parts['evidence']:
            return stamp, recorded
        new = restate(cell, stamp)
        if (new.get('evidence') == parts['evidence'] and 'plans' in stamp
                and recorded == content_id([stamp['policy'], stamp['evidence'], stamp['plans']])):
            recorded = content_id([new['policy'], new['evidence'], new['plans']])
        return new, recorded

    def clear_dirty(self, cell, layers):
        """Record an explicit owner inspected-fine verdict; never accept hard-invalid layers."""
        cell = tuple(cell)
        layers = tuple(dict.fromkeys(layers))
        if not layers or any(layer not in ('trees', 'decor') for layer in layers):
            raise Refused('clear-dirty requires trees and/or decor')
        report = self.check(cell)
        if not report['ready']:
            raise Refused('clear-dirty needs current preparation: ' + describe_blockers(report))
        if any(layer not in report.get('dirty_layers', {}) for layer in layers):
            raise Refused('clear-dirty accepts only dirty layers; regenerate hard-invalid layers')
        for layer in layers:
            state = report['dirty_layers'][layer]
            self.reg.change(Note(cell, 'layer_inspected', json.dumps({
                'entry_seq': state['entry_seq'], 'revision': report['revision'],
                'revision_parts': report['revision_parts'], 'verdict': 'inspected, fine',
                'causes': state['causes'], 'built_revision': state['built_revision']}), layer))
        return self.check(cell)

    def plan_identity(self, cell):
        """Plan/dismissal inputs, deliberately excluding ground/tree/decor apply history."""
        return {'features': sorted(f.id for f in self.reg.cell(cell).features),
                'notes': self.reg.notes(cell, kinds=('plan_feature', 'plan_feature-dismiss',
                                                     'clip_coverage-dismiss'))}

    def validate(self, cell, *, feature=None):
        """Journal successful preparation against the actual inputs; refuse remaining gaps."""
        report = self.check(cell, require_validation=False, feature=feature)
        if not report['ready']:
            raise Refused('; '.join(report['blockers']), report)
        previous = self.reg.notes(cell, kinds=('readiness',))
        accepted_deferred = json.loads(previous[-1]['body']).get('deferred', []) if previous else []
        if not report['validated'] or accepted_deferred != report['deferred']:
            self.reg.change(Note(tuple(cell), 'readiness', json.dumps({'revision': report['revision'],
                                                                     'revision_parts': report['revision_parts'],
                                                                     'policy': POLICY_VERSION,
                                                                     'warnings': [w for w in report['warnings']
                                                                                  if w not in report.get('dirty_warnings', [])],
                                                                     'deferred': report['deferred']})))
        return self.check(cell, feature=feature)

    def validate_evidence(self, cell, *, feature=None):
        """Journal a cross-cell neighbour's current evidence; writes no plans and validates none (task 292)."""
        report = self.check(cell, require_validation=False, neighbour=True, feature=feature)
        if not report['ready']:
            raise Refused('; '.join(report['blockers']), report)
        if not report['evidence_validated']:
            parts = {k: report['revision_parts'][k] for k in ('policy', 'evidence')}
            self.reg.change(Note(tuple(cell), 'readiness_evidence', json.dumps(
                {'revision': evidence_identity(parts), 'revision_parts': parts, 'policy': POLICY_VERSION})))
        return self.check(cell, neighbour=True, feature=feature)

    def _plan_stamp_cells(self, build, primary, required):
        """Cells whose evidence/journal identity the plan stamped.

        Feature re-apply enlarges ``touched`` with the previous build's cells so undo
        and flight cover overhang that the new plan no longer writes. Identity
        comparison must still use the plan's own stamp (``Plan._input_cells`` or the
        new geometry), otherwise a smaller re-apply is refused as stale forever
        (task 232). Trees keep the readiness scope (trunk + non-leaf writes), not
        leaf-only neighbour cells.

        @param build: the ``Build`` about to begin
        @param primary: owning ``(tx, tz)``
        @param required: cells that readiness already checked for this apply
        @returns: sorted list of ``(tx, tz)`` cells for stamp comparison
        """
        payload = build.payload
        stamped = getattr(payload, '_input_cells', None) if payload is not None else None
        if stamped is not None:
            return sorted({tuple(c) for c in stamped})
        if build.pass_ == 'trees':
            return sorted(required)
        import cellmath
        cells = {tuple(primary)}
        if build.cells:
            cells |= {cellmath.cell_of(x, z, self.reg.cell_size) for x, _y, z in build.cells}
        return sorted(cells)

    def enforce(self, build, touched):
        """Guard readiness before begin; tree leaf overhang needs only its owning cell ready.

        A feature's neighbour cells (touched, not its primary cell) need only current evidence
        (``check(neighbour=True)``); their unplanned feature groups do not block it (tasks 288, 292).
        """
        if build.pass_ in GHOST_PASSES:
            return {}
        if build.pass_ == 'feature' and getattr(build.payload, 'evidence_gaps', None):
            raise Refused('; '.join(gap['text'] + ' [clear: ' + gap['clear'] + ']'
                                    for gap in build.payload.evidence_gaps))
        operation = (build.meta or {}).get('operation')
        strip = (build.pass_ == 'other' and operation == 'cleanup' and bool(build.cells)
                 and all(block_id(s) in CANCEL for s in build.cells.values()))
        marker = (build.pass_ == 'other' and build.plan.startswith('cell_marker_')
                  and operation == 'marker'
                  and all(block_id(s) in CANCEL or block_id(s) in
                          ('minecraft:black_wool', 'minecraft:yellow_wool') for s in build.cells.values()))
        if strip or marker:
            return {}
        if build.pass_ == 'other':
            raise Refused('ordinary builds cannot bypass readiness with pass other')
        primary = build.cell
        if primary is None:
            import cellmath
            # Same rule as the journal: a feature's plan holder (task 752), else most distinct
            # columns, tie lowest (tx, tz) (task 288).
            primary = (self.reg.feature_home(build.plan, build.cells) if build.pass_ == 'feature'
                       else cellmath.majority_cell(build.cells, self.reg.cell_size))
        parent = ((build.meta or {}).get('parent_feature')
                  or getattr(build.payload, 'parent_feature', None))
        required = required_cells(build.pass_, primary, touched, build.cells, self.reg.cell_size)
        if build.pass_ == 'feature':
            required.add(tuple(primary))    # the plan holder may have no written column
        # A feature is one build across cell lines (tasks 288, 292): each touched neighbour needs
        # current evidence, not its own feature groups planned or its plans validated.
        # Apply re-runs checks under the lock and refreshes validation when those checks pass
        # (task 232); hold/coverage/recovery blockers still refuse, and plan identities are
        # checked after refresh so an outdated plan is never approved by a fresh readiness note.
        # A railway or structure feature (the build records that kind, and its plan is the
        # journalled railway_<tx>_<tz> or structure_<tx>_<tz>_<n>) needs no aerial coverage in any
        # cell it touches (tasks 454, 600).
        from railway_feature import amendment_scope
        amendment = amendment_scope(self.reg, build) if build.pass_ == 'feature' else None
        feature = amendment or (build.plan if build.pass_ == 'feature'
                   and (build.meta or {}).get('kind') in FEATURE_EVIDENCE else None)
        reports = []
        for cell in sorted(required):
            neighbour = build.pass_ == 'feature' and cell != primary
            report = self.check(cell, build.pass_, redoing=(build.plan,), neighbour=neighbour, feature=feature)
            if not report['ready'] and self._refresh_validation_if_ready(cell, build.pass_,
                    redoing=(build.plan,), neighbour=neighbour, feature=feature):
                report = self.check(cell, build.pass_, redoing=(build.plan,), neighbour=neighbour,
                                    feature=feature)
            if build.pass_ == 'feature' and cell == primary:
                features = {f.id: f.status for f in self.reg.cell(cell).features}
                if parent:
                    if features.get(parent) != 'built':
                        report['blockers'].append(f'parent feature {parent} must be built')
                    if parent not in build.modifies:
                        report['blockers'].append(f'parent feature {parent} must be listed in modifies')
                elif (amendment or build.plan) not in features and not is_stream_water(build):
                    report['blockers'].append(f'feature plan {build.plan} absent from cell plan')
            if report['blockers']:
                raise Refused(f"needs-prep {report['cell']}: " + describe_blockers(report), report)
            reports.append(report)
        expected = (build.meta or {}).get('evidence_revision') or getattr(build.payload, 'evidence_revision', None)
        if self.require_plan_identity and not expected:
            raise Refused('plan has no evidence identity; construct Plan against current inputs '
                          'or supply Build.meta evidence_revision from check source_revision')
        # Compare identities against the plan stamp's cells, not previous.cells on re-apply.
        stamp_cells = self._plan_stamp_cells(build, primary, required) or sorted(required)
        report_by_cell = {tuple(map(int, r['cell'].split(','))): r for r in reports}
        evidence_now = []
        for cell in stamp_cells:
            report = report_by_cell.get(cell)
            if report is None:
                evidence_now.append(self.evidence.facts(cell)['revision'])
            else:
                evidence_now.append(report.get('source_revision', report['evidence_revision']))
        evidence_id = evidence_now[0] if len(evidence_now) == 1 else content_id(evidence_now)
        if expected and expected != evidence_id:
            # Legacy Plan(name) (no cell list) stamps whole-world source_revision(); accept
            # that stamp when it still matches so water_body / reset_to_base / hand plans
            # apply until callers re-scope via capture_inputs (task 232).
            whole_evidence = getattr(self.evidence, 'source_revision', None)
            if not (callable(whole_evidence) and expected == whole_evidence()):
                raise Refused('stale plan: evidence changed since planning; re-plan against current inputs')
        expected_journal = ((build.meta or {}).get('journal_revision')
                            or getattr(build.payload, 'journal_revision', None))
        if self.require_plan_identity and not expected_journal:
            raise Refused('plan has no journal identity; construct Plan against current inputs '
                          'or supply Build.meta journal_revision from check')
        journal_now = self.reg.planning_revision(stamp_cells)
        if expected_journal and expected_journal != journal_now:
            if expected_journal != self.reg.planning_revision():
                raise Refused('stale plan: journal geometry or planning assumptions changed; re-plan')
        deferred = [{'cell': r['cell'], **item} for r in reports for item in r.get('deferred', [])]
        if deferred:
            from cell_registry import deferred_group_lines
            from run_mode import is_unattended
            from step_log import record_deferred_groups
            unattended = is_unattended()
            for cell in sorted({item['cell'] for item in deferred}):
                print(f'cell {cell}:')
                for line in deferred_group_lines([item for item in deferred if item['cell'] == cell]):
                    print(f'  {line}')
            record_deferred_groups(deferred, unattended=unattended)
            if unattended:
                print('Unattended apply proceeds with these deferred groups recorded in the run log.')
            else:
                from deferred_confirmation import confirm_deferred
                confirm_deferred(build, deferred)
        revisions = {r['cell']: r['revision'] for r in reports}
        return {'readiness_revision': revisions[f'{primary[0]},{primary[1]}'],
                'readiness_cells': revisions,
                'readiness_parts': next(r['revision_parts'] for r in reports
                                        if r['cell'] == f'{primary[0]},{primary[1]}'),
                **({'parent_feature': parent} if parent else {}),
                **({'deferred_groups': deferred} if deferred else {})}

    def survey_feature(self, build, touched):
        """Read-only: every readiness gap across touched cells for a feature dry-run (task 479).

        Collects ghost, evidence, journal and lock gaps in one report. Never writes journal
        notes and never refreshes validation (unlike :meth:`enforce`).

        @param build: the ``Build`` the dry-run would apply
        @param touched: cells the footprint covers (and any previous feature cells)
        @returns: survey dict with ``ready``, ``plan``, ``lock``, ``cells``, ``gaps``
        """
        if build.pass_ != 'feature':
            raise ValueError('survey_feature is only for feature builds')
        primary = build.cell
        if primary is None:
            primary = self.reg.feature_home(build.plan, build.cells)
        primary = tuple(primary)
        parent = ((build.meta or {}).get('parent_feature')
                  or getattr(build.payload, 'parent_feature', None))
        from railway_feature import amendment_scope
        amendment = amendment_scope(self.reg, build)
        feature = amendment or (build.plan if (build.meta or {}).get('kind') in FEATURE_EVIDENCE else None)
        kind = feature_evidence_kind(self.reg, feature)
        feature = feature if kind else None
        lock = site_lock_status()
        cells = []
        gaps = []
        if lock.get('gap'):
            gaps.append({'cell': None, 'text': lock['gap'], 'clear': lock.get('clear')})
        for cell in sorted(set(map(tuple, touched)) | {primary}):
            neighbour = cell != primary
            report = self.check(cell, 'feature', redoing=(build.plan,), neighbour=neighbour,
                                feature=feature)
            blockers = list(report.get('blockers', []))
            clear_with = dict(report.get('clear_with', {}))
            if not neighbour:
                features = {f.id: f.status for f in self.reg.cell(cell).features}
                if parent:
                    if features.get(parent) != 'built':
                        blockers.append(f'parent feature {parent} must be built')
                    if parent not in build.modifies:
                        blockers.append(f'parent feature {parent} must be listed in modifies')
                elif (amendment or build.plan) not in features and not is_stream_water(build):
                    blockers.append(f'feature plan {build.plan} absent from cell plan')
                    clear_with[blockers[-1]] = (
                        f'{CLI} propose-features {cell_option(cell)} --record '
                        f'(or plan_feature for {build.plan})')
            journal = feature_journal_state(self.reg, build.plan, cell)
            if journal.get('recover') and not any(b == 'recovery: unfinished apply' for b in blockers):
                # Begun entry for this plan may already be in blockers via in_flight.
                pass
            evidence = evidence_kinds_status(report, kind)
            if report.get('scope') == 'evidence':
                validation = ('validated' if report.get('evidence_validated')
                              else 'unvalidated')
            else:
                validation = 'validated' if report.get('validated') else 'unvalidated'
            ready = not blockers
            cell_row = {
                'cell': f'{cell[0]},{cell[1]}',
                'ghost': report.get('ground', 'none'),
                'evidence': evidence,
                'evidence_validation': validation,
                'journal': journal,
                'blockers': blockers,
                'clear_with': clear_with,
                'ready': ready,
                'scope': report.get('scope', 'full'),
            }
            cells.append(cell_row)
            for blocker in blockers:
                gaps.append({'cell': cell_row['cell'], 'text': f"{cell_row['cell']}: {blocker}",
                             'clear': clear_with.get(blocker)})
        if self.require_plan_identity:
            expected = ((build.meta or {}).get('evidence_revision')
                        or getattr(build.payload, 'evidence_revision', None))
            if not expected:
                text = 'plan has no evidence identity; construct Plan against current inputs'
                gaps.append({'cell': None, 'text': text, 'clear': None})
            expected_journal = ((build.meta or {}).get('journal_revision')
                                or getattr(build.payload, 'journal_revision', None))
            if not expected_journal:
                text = 'plan has no journal identity; construct Plan against current inputs'
                gaps.append({'cell': None, 'text': text, 'clear': None})
        gaps.extend({'cell': None, **gap} for gap in getattr(build.payload, 'evidence_gaps', ()))
        ready = not gaps
        # Warnings never change ``ready`` and ``enforce`` ignores them: a roof material with no
        # recorded colour sample ('colour unsampled', #572) is shown, not refused, so specs written
        # before the record existed still reapply.
        warnings = list(getattr(build.payload, 'evidence_warnings', None) or ())
        return {'plan': build.plan, 'primary': f'{primary[0]},{primary[1]}',
                'ready': ready, 'lock': lock, 'cells': cells, 'gaps': gaps, 'warnings': warnings,
                'feature_evidence': kind}

    def _refresh_validation_if_ready(self, cell, operation, *, redoing=(), neighbour=False, feature=None):
        """Rewrite a stale readiness note when every non-validation check already passes.

        Only refreshes when a previous readiness / readiness_evidence note exists: a cell
        that was never prepared still needs an explicit prepare. Hold, coverage and
        recovery blockers are preserved because the probe keeps them.

        @returns: True when a readiness or readiness_evidence note was written
        """
        if neighbour:
            prior = self.reg.notes(cell, kinds=('readiness_evidence', 'readiness'))
        else:
            prior = self.reg.notes(cell, kinds=('readiness',))
        if not prior:
            return False
        probe = self.check(cell, operation, require_validation=False, redoing=redoing,
                           neighbour=neighbour, feature=feature)
        if not probe['ready']:
            return False
        if neighbour:
            if probe['evidence_validated']:
                return False
            self.validate_evidence(cell, feature=feature)
            return True
        if probe['validated']:
            return False
        self.validate(cell, feature=feature)
        return True


def evidence_kinds_status(report, kind=None):
    """Per-kind evidence presence for a check report (task 479).

    @param report: a ``ReadinessPolicy.check`` report (may omit coverage keys on evidence error)
    @param kind: feature evidence kind (``'railway'``, ``'structure'``) or None for the default set
    @returns: ``{map|lidar|aerial: 'present'|'missing'|'waived'}``
    """
    needed = FEATURE_EVIDENCE.get(kind, ALL_EVIDENCE)
    status = {}
    for name in ('map', 'lidar', 'aerial'):
        if name not in needed:
            status[name] = 'waived'
        elif name == 'map':
            status[name] = 'missing' if report.get('clip_coverage', 1) < 1 else 'present'
        elif name == 'lidar':
            status[name] = 'missing' if report.get('lidar_missing') else 'present'
        else:
            status[name] = 'missing' if report.get('aerial_coverage', 1) < 1 else 'present'
    return status


def feature_journal_state(reg, plan, cell):
    """Journal view of ``plan`` on ``cell`` for a feature dry-run (task 479).

    @param reg: cell journal
    @param plan: feature plan id
    @param cell: ``(tx, tz)``
    @returns: ``{plan, apply, recover}`` where ``plan`` is planned/built/in-progress/absent,
      ``apply`` is begun/landed/mismatched/none, and ``recover`` is the recover command or None
    """
    cell = tuple(cell)
    features = {f.id: f.status for f in reg.cell(cell).features}
    plan_status = features.get(plan, 'absent')
    latest = None
    for entry in reg.entries(plan=plan):
        if entry.kind != 'build' or entry.undone or entry.pass_ != 'feature':
            continue
        if cell not in entry.cells and entry.cell != cell:
            continue
        latest = entry
    apply_status = latest.status if latest is not None else 'none'
    recover = None
    if apply_status == 'begun' or any(f.plan == plan for f in reg.cell(cell).in_flight):
        recover = cell_command('python3 scripts/site_recover.py --world <world> recover', cell, options='--apply')
    return {'plan': plan_status, 'apply': apply_status, 'recover': recover}


def site_lock_status():
    """Read-only site lock summary for a dry-run (never refreshes the heartbeat).

    @returns: ``{state, owner, task, claimed_at, gap, clear}`` where ``state`` is
      ``free``, ``held``, ``held-by-other``, or ``stale``
    """
    import os
    import site_lock
    lk = site_lock.read()
    owner = os.environ.get('SITE_OWNER')
    if not site_lock.fresh(lk):
        if lk is None:
            return {'state': 'free', 'owner': None, 'task': None, 'claimed_at': None,
                    'gap': None, 'clear': None}
        return {'state': 'stale', 'owner': lk.get('owner'), 'task': lk.get('task'),
                'claimed_at': lk.get('claimed_at'), 'gap': None, 'clear': None}
    if owner and lk['owner'] == owner:
        return {'state': 'held', 'owner': lk['owner'], 'task': lk.get('task'),
                'claimed_at': lk.get('claimed_at'), 'gap': None, 'clear': None}
    gap = (f"site lock held by {lk['owner']} since {lk.get('claimed_at')} "
           f"for: {lk.get('task')}")
    return {'state': 'held-by-other', 'owner': lk['owner'], 'task': lk.get('task'),
            'claimed_at': lk.get('claimed_at'), 'gap': gap,
            'clear': 'python3 scripts/site_lock.py --world <world> status '
                     '(wait for that owner to release; do not take over a fresh lock)'}


def format_feature_dry_readiness(survey):
    """Printable all-gaps report for a feature dry-run (task 479).

    @param survey: return value of :meth:`ReadinessPolicy.survey_feature`
    @returns: multi-line text ending with the ready / not-ready verdict
    """
    lines = [f"feature dry-run readiness: {survey['plan']} "
             f"({'ready' if survey['ready'] else 'not ready'})"]
    lock = survey['lock']
    if lock['state'] == 'free':
        lines.append('  site lock: free (claim before --apply)')
    elif lock['state'] == 'held':
        lines.append(f"  site lock: held by you ({lock['owner']}) for: {lock.get('task')}")
    elif lock['state'] == 'stale':
        lines.append(f"  site lock: stale (last owner {lock.get('owner')}); claim before --apply")
    else:
        lines.append(f"  site lock: {lock['gap']}")
        if lock.get('clear'):
            lines.append(f"    clear: {lock['clear']}")
    for cell in survey['cells']:
        ghost = 'present' if cell['ghost'] in ('ghost', 'generated') else 'missing'
        lines.append(f"  cell {cell['cell']}: ghost={ghost} ground={cell['ghost']} "
                     f"scope={cell.get('scope', 'full')} "
                     f"{'ready' if cell['ready'] else 'needs-prep'}")
        evid = cell['evidence']
        val = cell['evidence_validation']
        kinds = ', '.join(f'{k}={v}' for k, v in evid.items())
        lines.append(f"    evidence: {kinds}; validation={val}")
        journal = cell['journal']
        recover = f"; recover: {journal['recover']}" if journal.get('recover') else ''
        lines.append(f"    journal: plan={journal['plan']} apply={journal['apply']}{recover}")
        for blocker in cell.get('blockers', []):
            clear = cell.get('clear_with', {}).get(blocker)
            if clear:
                lines.append(f"    gap: {blocker} [clear: {clear}]")
            else:
                lines.append(f"    gap: {blocker}")
    if survey['gaps']:
        lines.append(f"  gaps ({len(survey['gaps'])}):")
        for gap in survey['gaps']:
            if gap.get('clear'):
                lines.append(f"    - {gap['text']} [clear: {gap['clear']}]")
            else:
                lines.append(f"    - {gap['text']}")
    if survey.get('warnings'):
        lines.append(f"  warnings ({len(survey['warnings'])}, not blocking):")
        lines.extend(f'    - {text}' for text in survey['warnings'])
    lines.append(f"  verdict: {'ready' if survey['ready'] else 'not ready'}")
    if not survey['ready']:
        lines.append('  next: run each clear command above, then dry-run again before --apply')
    return '\n'.join(lines)


def dirty_layer_text(layer, state):
    """Owner-facing dirty cause, original revision, footprint overlap and explicit redo."""
    overlaps = '; '.join(f"{c['plan']}: {c.get('overlap_columns', 0)} overlapping columns, "
                         f"{c.get('overwritten_blocks', 0)} overwritten blocks; "
                         f"columns {c.get('overlap_sample', [])}"
                         for c in state['changes'] if 'plan' in c)
    footprint = f'{overlaps}; ' if overlaps else ''
    return (f"{layer} dirty (done): {'; '.join(state['causes'])}; built against "
            f"{state['built_revision']}; {footprint}owner redo: {state['redo']}")


def invalid_layer_text(layer, state):
    """Explain hard invalidation and its explicit redo without guessing historical causes."""
    text = f"{layer} invalid: {'; '.join(state.get('causes') or ['input cause unavailable in legacy stamp'])}"
    if state.get('redo'):
        text += f"; redo: {state['redo']}"
    return text


def format_readiness(report):
    """Concise named-cell report with actionable blockers and input fractions."""
    lines = [f"cell {report['cell']}: {'ready' if report['ready'] else 'needs-prep'} "
             f"complete={report['complete']} ground={report['ground']}"]
    if report.get('scope') == 'evidence':
        lines.append(f"  scope: evidence only (cross-cell neighbour); records no feature plans; "
                     f"the cell's own builds still need prepare {cell_option(report['cell'])} --apply")
    if 'clip_coverage' in report:
        lines.append(f"  clip_coverage: {report['clip_coverage']:.1%}")
    if 'aerial_coverage' in report:
        uncovered = report.get('aerial_uncovered')
        covered = report.get('aerial_covered')
        if uncovered and covered is not None:
            from aerial_coverage import coverage_fraction_text
            lines.append(f"  aerial_coverage: {uncovered} uncovered columns "
                         f"({coverage_fraction_text(covered, uncovered)})")
        else:
            lines.append(f"  aerial_coverage: {report['aerial_coverage']:.1%}")
    from cell_registry import deferred_group_lines
    lines += [f'  not complete: {line}' for line in deferred_group_lines(report.get('deferred', []))]
    for key in ('blockers', 'warnings', 'prepare_actions', 'next_actions'):
        lines += [f'  {key}: {item}' for item in report.get(key, [])]
    lines += [f'  clear: {b} -> {cmd}' for b, cmd in report.get('clear_with', {}).items()]
    lines += [f'  ground_stale: {cause}' for cause in report.get('ground_stale', [])]
    lines += [f'  not complete: {invalid_layer_text(layer, state)}'
              for layer, state in report.get('layer_states', {}).items()
              if state['status'] == 'invalid' and state.get('entry_seq')]
    if report.get('ground_redo') and not any(b.startswith('ground stale:') for b in report.get('blockers', [])):
        lines.append(f"  clear: ground stale -> {report['ground_redo']}")
    if report.get('overlaps'):
        from cell_registry import format_overlap_rows
        lines += format_overlap_rows(report['overlaps'])
    if report.get('redo_refused'):
        from registry_next import format_redo_rows
        lines += format_redo_rows(report['redo_refused'])
    for row in report.get('ground_floating', []):
        whose = f"feature {row['owner']}'s" if row['belongs'] == 'feature' else "ground's"
        lines.append(f"  ground floating: ({row['column'][0]},{row['column'][1]}) y{row['surface_y']} is {whose} "
                     f"-> clear: {row['clear']}")
    for item in report.get('lidar_missing', []):
        lines.append(f"  missing: {item.get('tile', '')} {item['filename']} "
                     f"(about {item['estimated_mb']} MB; explicit acquisition required)")
    return '\n'.join(lines)
