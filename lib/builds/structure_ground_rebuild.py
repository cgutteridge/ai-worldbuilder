"""Checked ground removal and regeneration around a recorded structure rebuild."""
from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

from script_env import TOOL_ROOT


class GroundRebuild:
    """The ground part of one reapply; existing journal/apply paths remain the writers."""

    def __init__(self, feature, command, registry, ground, plans, cells, feature_cells):
        self.feature, self.command, self.registry = feature, command, registry
        self.ground, self.plans, self.cells = ground, plans, cells
        self.feature_cells = sorted(feature_cells)
        self.pending_features = {}
        self.completed = []
        self.started = False

    @classmethod
    def prepare(cls, feature, command, registry):
        """Plan the new structure and collect ground under its old and new footprints."""
        if Path(command[1]).stem != 'structure_build':
            return None
        entries = registry.entries()
        if not any(e.kind == 'build' and e.pass_ == 'ground' and not e.undone for e in entries):
            return None
        import cellmath
        import structure_feature as structure
        spec = structure.load_spec(command[2])
        ground = structure.ground_for_spec(spec)
        grounds = tuple({e.plan for e in entries if e.kind == 'build' and e.pass_ == 'ground' and not e.undone})
        plan, _doc = structure.build(spec, registry, ground, preview_modifies=grounds)
        cells = {cellmath.cell_of(x, z) for x, _y, z in plan.cells}
        cells.update(c for e in registry.entries(plan=feature) if e.kind == 'build' for c in e.cells)
        entries = [e for e in registry.entries() if e.kind == 'build' and e.pass_ == 'ground'
                   and not e.undone and set(e.cells) & cells]
        if not entries:
            return None
        plans = sorted({e.plan for e in entries})
        # A ground plan can span cells. Named undo removes all of it, so regenerate all of it.
        ground_cells = sorted({c for e in registry.entries() if e.kind == 'build' and e.plan in plans
                               and not e.undone for c in e.cells})
        return cls(feature, command, registry, ground, plans, ground_cells, cells)

    def preview(self):
        """Validate the builder while discounting only ground scheduled for checked undo."""
        import structure_feature as structure
        structure.run(self.command[2], reg=self.registry, ground=self.ground,
                      preview_modifies=tuple(self.plans))
        print('reapply ground sequence: undo ' + ', '.join(self.plans)
              + f'; rebuild {self.feature}; regenerate ground in '
              + ', '.join(f'{x},{z}' for x, z in self.cells))

    def preflight(self, args):
        """Check all ground undos, ground evidence, deferred groups and fresh owner consent."""
        from cell_journal import Refused
        from element_undo import require_rebuild_ready
        from readiness_evidence import policy_for
        from cell_readiness import describe_blockers
        policy = policy_for(self.registry)
        active_feature = any(e.kind == 'build' and not e.undone
                             for e in self.registry.entries(plan=self.feature))
        if active_feature:
            self.registry.preview_undo(self.feature)
        for plan in self.plans:
            self.registry.preview_undo(plan)
            require_rebuild_ready(plan, lock=args.apply)
        deferred = []
        for cell in self.feature_cells:
            report = policy.check(cell, 'feature', redoing=(self.feature,), neighbour=True, feature=self.feature)
            if not report['ready']:
                raise Refused(f'needs-prep {cell[0]},{cell[1]} structure: ' + describe_blockers(report))
            deferred.extend({'cell': report['cell'], **g} for g in report.get('deferred', []))
        for cell in self.cells:
            pending = sorted(f.id for f in self.registry.cell(cell).features
                             if f.status not in ('built', 'retired-candidate') and f.id != self.feature)
            self.pending_features[cell] = pending
            report = policy.check(cell, 'ground', redoing=self.plans)
            # A successful structure rebuild removes its own pending-feature blocker.
            # Other pending features require the fresh, command-local owner flag below.
            blockers = [b for b in report['blockers']
                        if not b.startswith('planned features must land before ground:')]
            if blockers:
                raise Refused(f"needs-prep {cell[0]},{cell[1]} ground: "
                              + describe_blockers({**report, 'blockers': blockers}))
            deferred.extend({'cell': report['cell'], **g} for g in report.get('deferred', []))
        waiting = {f'{x},{z}': names for (x, z), names in self.pending_features.items() if names}
        if waiting and not args.ground_first:
            from owner_question import owner_question
            command = ['python3', 'scripts/reapply_feature.py', '--world', args.world,
                       self.feature, '--apply', '--ground-first', '<owner authorization and reason>']
            if args.confirm_deferred:
                command.append('--confirm-deferred')
            raise Refused('ground regeneration needs fresh owner authorization before undo\n' + owner_question(
                'rebuild-structure-ground-first',
                f'Rebuild {self.feature} and regenerate its ground while these features remain pending: '
                + json.dumps(waiting, sort_keys=True) + '?',
                changes=f'Rebuild {self.feature}, then regenerate ground in ' + ', '.join(waiting),
                deferred=deferred, undo='Undo ground plans ' + ', '.join(self.plans)
                + f', then undo {self.feature} before rebuilding.', command=shlex.join(command)))
        return deferred

    def undo(self, args, refresh_lock):
        """Remove each complete ground plan before the structure is undone or rebuilt."""
        for plan in self.plans:
            refresh_lock()
            self.started = True
            subprocess.run([sys.executable, str(TOOL_ROOT / 'scripts/element_undo.py'), '--world',
                            args.world, plan, '--apply'], cwd=TOOL_ROOT, check=True)
            if any(e.kind == 'build' and not e.undone for e in self.registry.entries(plan=plan)):
                raise RuntimeError(f'ground undo did not finish for {plan}')
            self.completed.append('undo ' + plan)

    def regenerate(self, args, refresh_lock):
        """Record any fresh ground-first exception and land current ground after the structure."""
        from cell_journal import Note
        from cell_readiness import stale_ground
        from deferred_confirmation import CONFIRMED_PLAN_ENV
        from place_config import plan_name
        for cell in self.cells:
            refresh_lock()
            pending = sorted(f.id for f in self.registry.cell(cell).features
                             if f.status not in ('built', 'retired-candidate'))
            if not set(pending) <= set(self.pending_features[cell]):
                raise RuntimeError(f'{cell}: planned features changed after preflight; ground not authorized')
            if pending:
                if not args.ground_first:
                    raise RuntimeError(f'{cell}: ground-first authorization missing')
                self.registry.change(Note(cell, 'ground_order-override',
                    f'owner authorized --ground-first: {args.ground_first}; ground after rebuilding {self.feature}',
                    ','.join(pending)))
            command = [sys.executable, str(TOOL_ROOT / 'scripts/ground_layer.py'), '--world', args.world,
                       '--cell', f'{cell[0]},{cell[1]}']
            env = dict(os.environ)
            env.pop(CONFIRMED_PLAN_ENV, None)
            subprocess.run(command, cwd=TOOL_ROOT, check=True, env=env)
            before = max((e.seq for e in self.registry.entries()), default=0)
            refresh_lock()
            if args.confirm_deferred:
                env[CONFIRMED_PLAN_ENV] = plan_name(cell, 'ground')
            subprocess.run(command + ['--apply', '--step-action', 'redo'], cwd=TOOL_ROOT, check=True, env=env)
            builds = [e for e in self.registry.entries(cells=[cell]) if e.seq > before
                      and e.kind == 'build' and e.pass_ == 'ground' and e.cell == cell]
            if not builds or any(e.status != 'landed' or e.undone or e.mismatches for e in builds):
                raise RuntimeError(f'{cell}: ground did not land a new entry with zero mismatches')
            if stale_ground(self.registry, cell):
                raise RuntimeError(f'{cell}: regenerated ground is still stale')
            self.completed.append(f'ground {cell[0]},{cell[1]}')

    def failure_advice(self, args):
        """Keep completed stages visible and list every ground cell still needing regeneration."""
        pending = [f'{x},{z}' for x, z in self.cells if f'ground {x},{z}' not in self.completed]
        return ('Ground rebuild sequence started. Completed: ' + (', '.join(self.completed) or 'none')
                + '. Ground still pending: ' + (', '.join(pending) or 'none')
                + '. Inspect site_recover status and the journal before continuing; no automatic rollback. '
                + f'Restore {self.feature} with its recorded builder if needed, then regenerate pending ground '
                + f'with ground_layer.py --world {args.world} --cell CELL --apply under the site lock '
                + '(record a fresh allow-ground-first authorization if planned features remain).')
