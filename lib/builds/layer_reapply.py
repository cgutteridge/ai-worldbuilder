"""Layer undo and relay around a recorded building or structure rebuild (``reapply_feature``).

One sequence for ``house_build``, ``feature_build`` and ``structure_build``: undo every live decor,
trees and ground layer of each cell the old or new footprint touches (the whole cell's layer, not
only the columns under the footprint), rebuild, refresh cell validation, then re-lay the same
layers. :meth:`LayerReapply.preflight` runs every gate before the first undo. The writers stay the
existing layer commands (:class:`layer_redo.LayerCommands`).
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import shlex
import subprocess
from pathlib import Path

from script_env import TOOL_ROOT
from build_ownership import PREVIEW_UNDONE_ENV, previewing_undone
from builder_provenance import FEATURE_BUILDER, HOUSE_BUILDER
from cellmath import cell_command, cell_option

STRUCTURE_BUILDER = 'structure_build'
LAYER_BUILDERS = (HOUSE_BUILDER, FEATURE_BUILDER, STRUCTURE_BUILDER)
APPLY_ORDER = ('ground', 'trees', 'decor')
UNDO_ORDER = ('decor', 'trees', 'ground')


def _label(cell) -> str:
    return f'{cell[0]},{cell[1]}'


def _live_layers(registry) -> list:
    """Landed or mismatched ground, trees and decor builds still standing."""
    return [e for e in registry.entries() if e.kind == 'build' and e.pass_ in APPLY_ORDER
            and not e.undone and e.status in ('landed', 'mismatched')]


def _plan_rebuild(command, registry, discounted):
    """Plan the rebuild in process to find its footprint, with ``discounted`` plans out of the way.

    @param command: builder argv from ``feature_reapply.prepare`` plus ``--world``
    @param registry: cell journal
    @param discounted: layer plan names the planner must treat as already undone
    @returns: ``(site plan, lidar ground or None)``; the builder's own output is shown only on failure
    """
    builder, path = Path(command[1]).stem, command[2]
    ground = None
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out), previewing_undone(discounted):
            if builder == STRUCTURE_BUILDER:
                import structure_feature as structure
                spec = structure.load_spec(path)
                ground = structure.ground_for_spec(spec)
                plan, _doc = structure.build(spec, registry, ground, preview_modifies=tuple(discounted))
            elif builder == HOUSE_BUILDER:
                import house_build
                plan = house_build.build(house_build.load_spec(path))
            else:
                import feature_build
                import feature_spec
                from building_joins import apply_recorded
                spec = feature_spec.load_spec(path)
                apply_recorded(spec, registry.root, registry)
                plan = feature_build.build(spec)
    except BaseException:
        print(out.getvalue(), end='')
        raise
    return plan, ground


class LayerReapply:
    """The layer part of one reapply: which cells and layers, their gates, and the progress made."""

    def __init__(self, feature, command, registry, layers, plans, plan, ground, touched, feature_live):
        self.feature, self.command, self.registry = feature, command, registry
        self.layers, self.plans = layers, plans          # {cell: (layer, ...)}, {(cell, layer): [plan]}
        self.plan, self.ground, self.touched = plan, ground, touched
        self.feature_live = feature_live
        self.names = tuple(sorted({name for names in plans.values() for name in names}))
        self.completed = []
        self.started = False
        self.undoing = None         # the (cell, layer) undo that has not finished
        self.pending_features = {}
        self.approved = []

    @classmethod
    def prepare(cls, feature, command, registry):
        """Collect the layers of the cells under the old and new footprint of a recorded rebuild.

        A cell the rebuild touches loses and regains every live layer, however few of its columns the
        footprint covers, so any live layer there starts the sequence and its gates. A layer whose
        plan sits in another cell but holds blocks the new plan would change (tree overhang) is taken
        too.

        @returns: the sequence, or None when the builder is not covered or no layer is in the way
        """
        if Path(command[1]).stem not in LAYER_BUILDERS:
            return None
        live = _live_layers(registry)
        if not live:
            return None
        import cellmath
        plan, ground = _plan_rebuild(command, registry, sorted({e.plan for e in live}))
        touched = {cellmath.cell_of(x, z) for x, _y, z in plan.cells}
        # The journal records the home cell too, written or not (task 752), so its ground goes stale.
        touched.add(registry.feature_home(feature, plan.cells))
        builds = [e for e in registry.entries(plan=feature) if e.kind == 'build' and e.pass_ == 'feature']
        for entry in builds:
            if not entry.undone or entry == builds[-1]:
                touched.update(entry.cells)
        owned = registry.owned(plan.cells, exclude={feature}, real_only=True)
        in_the_way = {owner for q, (owner, state) in owned.items() if plan.cells[q] != state}
        cells = {e.cell for e in live if e.cell in touched or (e.pass_ == 'ground' and set(e.cells) & touched)}
        wanted = {(e.cell, e.pass_) for e in live if e.cell in cells or e.plan in in_the_way}
        if not wanted:
            return None
        layers = {cell: tuple(layer for layer in APPLY_ORDER if (cell, layer) in wanted)
                  for cell in sorted({c for c, _ in wanted})}
        plans = {key: sorted({e.plan for e in live if (e.cell, e.pass_) == key}) for key in wanted}
        feature_live = any(not e.undone for e in builds)
        return cls(feature, command, registry, layers, plans, plan, ground, touched, feature_live)

    @property
    def undos(self):
        """``(cell, layer)`` in undo order: all decor, then all trees, then all ground."""
        return [(cell, layer) for layer in UNDO_ORDER for cell, have in self.layers.items() if layer in have]

    @property
    def applies(self):
        """``(cell, layer)`` in re-lay order: all ground, then all trees, then all decor."""
        return [(cell, layer) for layer in APPLY_ORDER for cell, have in self.layers.items() if layer in have]

    def steps(self) -> list[str]:
        """Every step of the sequence, in run order."""
        return ([f'undo {layer} {_label(cell)}' for cell, layer in self.undos]
                + ([f'undo {self.feature}'] if self.feature_live else [])
                + [f'rebuild {self.feature}']
                + [f'prepare {_label(cell)}' for cell in self.layers]
                + [f'apply {layer} {_label(cell)}' for cell, layer in self.applies])

    def describe(self) -> None:
        """Print the whole sequence."""
        print(f'reapply {self.feature}: layer sequence (layer plans: {", ".join(self.names)})')
        for number, step in enumerate(self.steps(), 1):
            print(f'  {number}. {step}')

    def preview(self) -> None:
        """Run the builder's own dry run, discounting only the layers scheduled for undo."""
        if Path(self.command[1]).stem == STRUCTURE_BUILDER:
            import structure_feature as structure
            structure.run(self.command[2], reg=self.registry, ground=self.ground,
                          preview_modifies=self.names)
            return
        env = {**os.environ, PREVIEW_UNDONE_ENV: json.dumps(self.names)}
        subprocess.run(self.command, cwd=TOOL_ROOT, check=True, env=env)

    def preflight(self, args) -> list[dict]:
        """Run every gate of the undos, the rebuild's home cell and the re-lay. Writes nothing.

        @param args: parsed ``reapply_feature`` options
        @returns: deferred groups of the layer applies, for the one confirmation before any undo
        @raises Refused: any gate would stop a later step
        """
        from readiness_evidence import policy_for
        policy = policy_for(self.registry)
        self._check_only_layer_plans(args)
        if self.feature_live:
            self.registry.preview_undo(self.feature)
        for cell, layer in self.undos:
            self.registry.preview_undo((cell, layer))
        self._check_home(args, policy)
        deferred = self._check_relay(args, policy)
        self._check_masks(args)
        self._check_undos(policy)
        self.approved = deferred
        return deferred

    def _check_only_layer_plans(self, args) -> None:
        """A (cell, pass) undo removes every plan in the pass, but only the layer's own is re-laid."""
        from cell_journal import Refused
        from place_config import plan_name
        lines = []
        for cell, layer in self.applies:
            own = plan_name(cell, layer)
            for name in self.plans[cell, layer]:
                if name != own:
                    command = self._undo_command(args, f'undo {name}', name)
                    lines.append(f'{_label(cell)} {layer} also holds plan {name}; the layer undo would remove '
                                 f'it and re-laying {own} would not restore it '
                                 f'[clear: if it should go, {command}]')
        if lines:
            raise Refused('\n'.join(lines))

    def _undo_command(self, args, task, *target) -> str:
        """An ``element_undo`` line for the owner to run by hand, under its own world lock."""
        return shlex.join(['python3', 'scripts/site_lock.py', '--world', args.world, 'run',
                           args.owner or 'reapply', task, '--', 'python3', 'scripts/element_undo.py',
                           '--world', args.world, *target, '--apply'])

    def _leave_off(self, args, cell) -> str:
        """The commands that take a cell's trees and decor out of the sequence and put them back later."""
        from layer_redo import restore_command
        upper = [layer for layer in UNDO_ORDER if layer != 'ground' and self._standing(cell, layer)]
        skip = ['--skip-changed'] if args.skip_changed else []
        undo = '; '.join(self._undo_command(args, f'undo {layer} {_label(cell)}', *cell_option(cell).split(),
                                            '--pass', layer, *skip) for layer in upper)
        # The landed features leave the ground stale, so the restore redoes ground with them.
        restore = restore_command(args.world, cell, ['ground', *upper], allow_empty_trees=True)
        return (f'if the owner agrees to leave {" and ".join(upper)} off {_label(cell)} until they land: '
                f'{undo}; rerun reapply; after they land, {restore}')

    def _check_home(self, args, policy) -> None:
        """The apply-only feature gates: home cell plan, parent feature and evidence gaps.

        ``survey_feature`` picks the home cell as apply does (``CellRegistry.feature_home``).
        """
        from cell_journal import Build, Refused
        from readiness_evidence import survey_feature_dry
        build = Build(self.feature, 'feature', self.plan.cells, payload=self.plan)
        survey = survey_feature_dry(self.registry, build, self.touched, policy=policy)
        own = {gap['text'] for gap in getattr(self.plan, 'evidence_gaps', None) or ()}
        gaps = [g for g in survey['gaps'] if g['text'] in own
                or 'absent from cell plan' in g['text'] or 'parent feature' in g['text']]
        home = self.registry.feature_home(self.feature, self.plan.cells)
        # A dismissed plan stays listed only while its build stands, so apply would refuse after the undo.
        # Apply's parent-feature and stream-water exemptions need no mirror here: no covered builder
        # plans stream water, and a parent-feature plan is refused by the survey above.
        if self.feature in self.registry.plan_dismissed_ids(home):
            command = cell_command(shlex.join(['python3', 'scripts/cell_registry.py', '--world', args.world, 'note']),
                                   home, options=shlex.join(['--kind', 'plan_feature', '--ref', self.feature]))
            gaps.append({'text': f'{_label(home)}: feature plan {self.feature} is dismissed from the cell plan '
                                 'and would be absent from it after the undo',
                         'clear': f'if it is wanted, {command}'})
        if gaps:
            raise Refused('; '.join(g['text'] + (f" [clear: {g['clear']}]" if g.get('clear') else '')
                                    for g in gaps))

    def _check_relay(self, args, policy) -> list[dict]:
        """Readiness of each layer re-lay as it will stand once the rebuild has landed."""
        from cell_journal import Refused
        from cell_readiness import describe_blockers, required_cells
        redoing = (self.feature, *self.names)
        deferred, lines = [], []
        self.pending_features = {}
        for cell, layer in self.applies:
            required = {cell}
            if layer == 'trees':
                for name in self.plans[cell, layer]:
                    required |= required_cells(layer, cell, (), self.registry.recorded(name) or {},
                                               self.registry.cell_size)
            for where in [cell, *sorted(required - {cell})]:
                report = policy.check(where, layer, redoing=redoing)
                pending = sorted(f.id for f in self.registry.cell(where).features
                                 if f.status not in ('built', 'retired-candidate') and f.id != self.feature
                                 and f.id not in report.get('not_built_yet', {}))
                # The rebuild removes its own pending-feature blocker; other pending features stay.
                blockers = [b for b in report['blockers']
                            if not b.startswith('planned features must land before ')]
                if layer == 'ground':
                    self.pending_features[where] = pending
                elif pending:
                    blockers.append(f'planned features must land before {layer}: {", ".join(pending)} '
                                    f'[the sequence cannot re-lay {layer} there] '
                                    f'[clear: build them first, or {self._leave_off(args, cell)}]')
                if blockers:
                    lines.append(f'needs-prep {_label(where)} {layer}: '
                                 + describe_blockers({**report, 'blockers': blockers}))
                deferred.extend({'cell': report['cell'], **g} for g in report.get('deferred', []))
        if lines:
            raise Refused('\n'.join(dict.fromkeys(lines)))
        deferred = list({json.dumps(g, sort_keys=True): g for g in deferred}.values())
        self._check_ground_first(args, deferred)
        return deferred

    def _check_ground_first(self, args, deferred) -> None:
        """Ground over still-pending features needs the owner's fresh authorization before any undo."""
        from cell_journal import Refused
        waiting = {_label(c): names for c, names in self.pending_features.items() if names}
        if not waiting or args.ground_first:
            return
        from owner_question import owner_question
        command = ['python3', 'scripts/reapply_feature.py', '--world', args.world, self.feature,
                   '--apply', '--ground-first', '<owner authorization and reason>']
        if args.owner:
            command += ['--owner', args.owner]
        if args.allow_run_split is not None:
            command += ['--allow-run-split', args.allow_run_split.strip()]
        if args.confirm_deferred:
            command.append('--confirm-deferred')
        if args.skip_changed:
            command.append('--skip-changed')
        raise Refused('ground regeneration needs fresh owner authorization before undo\n' + owner_question(
            'rebuild-ground-first',
            f'Rebuild {self.feature} and regenerate its ground while these features remain pending: '
            + json.dumps(waiting, sort_keys=True) + '?',
            changes=f'Rebuild {self.feature}, then regenerate ground in ' + ', '.join(waiting),
            deferred=deferred, undo='Undo ' + ', '.join(self.names) + f', then undo {self.feature} '
            'before rebuilding.', command=shlex.join(command)))

    def _check_masks(self, args) -> None:
        """Refuse a drifted or missing trees/decor mask now, not after earlier layers are undone."""
        import layer_redo
        from block_store import tolerance_notes
        from cell_journal import Refused
        masked = [(cell, layer) for cell, layer in self.undos if layer != 'ground']
        if not masked:
            return
        from site_kit import fresh_planning_world
        world = fresh_planning_world(strict=True)
        swaps = set()
        for cell, layer in masked:
            backend = layer_redo.LayerCommands(args.world, cell)
            refusal, left = layer_redo.mask_check(self.registry, cell, layer, True, backend.has_mask,
                                                  world, args.skip_changed, swaps=swaps)
            if refusal:
                break
            if left:
                print(f'reapply {self.feature}: {_label(cell)} {layer}: --skip-changed leaves '
                      f'{len(left)} drifted mask position(s) in place')
        if not args.apply or refusal:
            for note in tolerance_notes(0, len(swaps)):
                print(f'reapply {self.feature}: {note}')
        if refusal:
            raise Refused(f'{_label(cell)} {refusal}')

    def _check_undos(self, policy) -> None:
        """``element_undo``'s rebuild-readiness gate for every undo, in run order."""
        from cell_journal import Refused
        from element_undo import rebuild_refusals
        targets = [(key, self.plans[key]) for key in self.undos]
        if self.feature_live:
            targets.append((self.feature, [self.feature]))
        removed, lines = set(), []
        for target, names in targets:
            lines.extend(line for _c, _r, line in rebuild_refusals(target, self.registry, policy,
                                                                   removed=removed))
            removed.update(names)
        if lines:
            raise Refused('undo would be refused: needs-prep\n' + '\n'.join(dict.fromkeys(lines)))

    def _backend(self, args, cell):
        import layer_redo
        # A rebuild may leave no room for a tree: that re-lay records an empty pass.
        return layer_redo.LayerCommands(args.world, cell, confirm_deferred=args.confirm_deferred,
                                        skip_changed=args.skip_changed, allow_empty_trees=True)

    def _standing(self, cell, layer) -> list:
        return [e for e in self.registry.entries(cells=[cell]) if e.kind == 'build' and e.pass_ == layer
                and e.cell == cell and not e.undone and e.status != 'abandoned']

    def undo(self, args, refresh_lock) -> None:
        """Undo decor, trees and ground before the feature itself is undone."""
        for cell, layer in self.undos:
            refresh_lock()
            self.started = True
            self.undoing = (cell, layer)
            self._backend(args, cell).undo(cell, layer)
            if self._standing(cell, layer):
                raise RuntimeError(f'{layer} undo did not finish for {_label(cell)}')
            self.undoing = None
            self.completed.append(f'undo {layer} {_label(cell)}')

    def relay(self, args, refresh_lock) -> None:
        """Refresh stale cell validation, then land ground, trees and decor again."""
        from cell_journal import Note
        from cell_readiness import stale_ground
        from readiness_evidence import policy_for
        policy = policy_for(self.registry)
        for cell in self.layers:
            refresh_lock()
            report = policy.check(cell, 'build')
            if not report['validated']:
                report = policy.validate(cell)
            if any({'cell': report['cell'], **g} not in self.approved for g in report.get('deferred', [])):
                raise RuntimeError(f'{_label(cell)}: deferred groups changed after the preflight')
            self.completed.append(f'prepare {_label(cell)}')
        for cell, layer in self.applies:
            refresh_lock()
            if layer == 'ground':
                self._authorize_ground(args, cell, Note)
            backend = self._backend(args, cell)
            backend.preview(cell, layer)
            before = max((e.seq for e in self.registry.entries()), default=0)
            refresh_lock()
            backend.apply(cell, layer)
            builds = [e for e in self._standing(cell, layer) if e.seq > before]
            if not builds or any(e.status != 'landed' or e.mismatches for e in builds):
                raise RuntimeError(f'{_label(cell)}: {layer} did not land a new entry with zero mismatches')
            if layer == 'ground' and stale_ground(self.registry, cell):
                raise RuntimeError(f'{_label(cell)}: regenerated ground is still stale')
            self.completed.append(f'apply {layer} {_label(cell)}')

    def _authorize_ground(self, args, cell, note) -> None:
        pending = sorted(f.id for f in self.registry.cell(cell).features
                         if f.status not in ('built', 'retired-candidate'))
        if not set(pending) <= set(self.pending_features[cell]):
            raise RuntimeError(f'{_label(cell)}: planned features changed after preflight; ground not authorized')
        if not pending:
            return
        if not args.ground_first:
            raise RuntimeError(f'{_label(cell)}: ground-first authorization missing')
        self.registry.change(note(cell, 'ground_order-override',
                                  f'owner authorized --ground-first: {args.ground_first}; '
                                  f'ground after rebuilding {self.feature}', ','.join(pending)))

    def failure_advice(self, args, relay_line: str) -> str:
        """What ran, what did not, and the commands that finish by hand.

        @param args: parsed ``reapply_feature`` options
        @param relay_line: the locked command that re-lays the feature
        """
        from layer_redo import restore_command
        world = args.world
        done = self.completed
        left = [step for step in self.steps() if step not in done]
        rebuilt = f'rebuild {self.feature}' in done
        feature_undone = not self.feature_live or f'undo {self.feature}' in done
        owed = {}
        for cell, layer in self.applies:
            if (f'undo {layer} {_label(cell)}' in done and f'apply {layer} {_label(cell)}' not in done):
                owed.setdefault(cell, []).append(layer)
        commands = []
        if feature_undone and not rebuilt:
            commands.append(relay_line)
        if feature_undone:
            commands += [f'python3 scripts/cell_registry.py --world {shlex.quote(world)} prepare '
                         f'{cell_option(cell)} --apply' for cell in owed]
        for cell, layers in owed.items():
            if 'ground' in layers:
                if self.pending_features.get(cell):
                    commands.append(cell_command(
                        f'python3 scripts/cell_registry.py --world {shlex.quote(world)} allow-ground-first', cell,
                        options="--authorized-by '<owner words>' --reason '<reason>'"))
                commands.append(restore_command(world, cell, ['ground'],
                                                confirm_deferred=args.confirm_deferred))
        for cell, layers in owed.items():
            upper = [layer for layer in layers if layer != 'ground']
            if upper:
                commands.append(restore_command(world, cell, upper, confirm_deferred=args.confirm_deferred,
                                                allow_empty_trees=True))
        then = ''
        if self.undoing:
            cell, layer = self.undoing
            then += (f' The {layer} undo of {_label(cell)} did not finish; if it is undone after recovery, '
                     'also run: ' + restore_command(world, cell, [layer], confirm_deferred=args.confirm_deferred,
                                                    allow_empty_trees=True) + '.')
        if not feature_undone:
            then += (f' {self.feature} has not been undone (if site_recover or the journal shows it undone, '
                     f'first run: {relay_line}); once any undone layers are back, rerun reapply.')
        listed = ''.join(f'\n  {number}. {command}' for number, command in enumerate(commands, 1))
        return ('Layer sequence stopped part way; no automatic rollback. Done: '
                + (', '.join(done) or 'no step completed') + '. Not done: ' + ', '.join(left)
                + '. Inspect site_recover status and the journal first.' + then
                + (f' Then finish in this order (a rerun of reapply does not re-lay undone layers):{listed}'
                   if commands else ''))
