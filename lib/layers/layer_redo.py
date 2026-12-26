"""Checked layer redo orchestration over existing mask/journal commands."""
from __future__ import annotations

import argparse
import json
import os
import re
import signal
import shlex
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

from script_env import TOOL_ROOT
from cellmath import cell_option
from stage_timing import timed_stage

LAYERS = ('ground', 'trees', 'decor')


def redo(cell, layers, backend, *, live=False) -> dict:
    """Return completed, pending and undone stages, stopping at the first failure.

    The backend is the command boundary: production uses existing CLIs; tests
    exercise the same outcomes with a cell journal over MemoryBlocks. A backend that
    leaves drifted mask positions in place (``--skip-changed``) lists them in
    ``backend.left_changed`` (``layer -> [(pos, masked, live)]``) and the result reports
    them under ``left_changed``.
    """
    if not layers or len(set(layers)) != len(layers) or set(layers) - set(LAYERS):
        raise ValueError('layers must be unique names from ground,trees,decor')
    layers = [layer for layer in LAYERS if layer in layers]
    undos = undo_layers(layers, backend.has_mask)
    steps = [f'undo {layer}' for layer in undos] + [f'apply {layer}' for layer in layers]
    result = {'ok': False, 'dry_run': not live, 'completed': [], 'pending': list(steps),
              'left_undone': [], 'failed': None, 'timings_seconds': {}}
    stage = 'preflight'
    try:
        with timed_stage('preflight', result['timings_seconds']):
            backend.preflight(cell, layers, undos, live)
        left_changed = getattr(backend, 'left_changed', None)
        if isinstance(left_changed, dict) and left_changed:
            result['left_changed'] = {layer: left_report(rows) for layer, rows in left_changed.items()}
        if not live:
            result['ok'] = True
            return result
        stage = 'hover before'
        with timed_stage(stage, result['timings_seconds']):
            backend.hover(cell)
        for layer in undos:
            stage = f'undo {layer}'
            with timed_stage(stage, result['timings_seconds']):
                backend.undo(cell, layer)
            result['completed'].append(stage)
            result['pending'].remove(stage)
            result['left_undone'].append(layer)
        for layer in layers:
            stage = f'preview {layer}'
            with timed_stage(stage, result['timings_seconds']):
                backend.preview(cell, layer)
            stage = f'apply {layer}'
            with timed_stage(stage, result['timings_seconds']):
                backend.apply(cell, layer)
            result['completed'].append(stage)
            result['pending'].remove(stage)
            if layer in result['left_undone']:
                result['left_undone'].remove(layer)
        stage = 'hover after'
        with timed_stage(stage, result['timings_seconds']):
            backend.hover(cell)
        result['ok'] = True
        try:
            backend.cue()
        except (Exception, SystemExit, KeyboardInterrupt) as exc:
            result['cue_warning'] = str(exc) or 'cue interrupted after successful build'
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, SystemExit, KeyboardInterrupt) as exc:
        result['failed'] = {'stage': stage, 'reason': str(exc) or 'interrupted'}
        result['interrupted'] = isinstance(exc, KeyboardInterrupt)
        result['recovery'] = 'Inspect site_recover status for unfinished writes; reconcile for drift. No automatic retry or rollback.'
    return result


LEFT_CAP = 100      # drifted mask positions listed in a report; the count is always complete


def undo_layers(layers, has_mask):
    """Selected layers to undo first: decor, then trees, when each has a mask.

    @param layers: layers being redone
    @param has_mask: callable ``layer -> bool``
    @returns: layer names in undo order
    """
    return [layer for layer in ('decor', 'trees')
            if layer in layers and has_mask(layer)]


def readiness_checks(reg, policy, cell, layers, undos=()):
    """Readiness gate of every undo and apply in a redo, in run order, before any of them runs.

    Each undo asks :func:`element_undo.rebuild_refusals`, so the neighbour cells its recorded
    blocks touch are checked too (#660); a trees undo needs full readiness only in the cells
    :func:`cell_readiness.required_cells` returns, and its leaf-only neighbours refuse only for
    an unfinished apply (#753). Each apply asks the cell's layer readiness, and trees also
    ask it for the neighbours their recorded trunks and branches reach. A stage may pass the
    mismatched applies that it, or an earlier stage, replaces (#284). A ground redone first also
    refreshes a stale ground before trees/decor (task 285).

    The new plan does not exist yet: its own footprint and geometry are checked only at apply.

    @param undos: layers the redo undoes first, in undo order
    @returns: ``(checks, refusal)``: the apply reports (the cell's own first), and every refusing
      stage and cell with its clearing commands as ``needs-prep: ...``, or None when all are ready
    """
    from cell_readiness import describe_blockers, required_cells
    from element_undo import rebuild_refusals
    cell = tuple(cell)
    own = {layer: {e.plan for e in reg.entries(cells=[cell]) if e.kind == 'build' and e.pass_ == layer
                   and e.cell == cell and not e.undone and e.status != 'begun'}
           for layer in {*layers, *undos}}
    checks, lines, seen, replaced = [], [], set(), set()

    def refuse(stage, where, report, line):
        blockers = {(where, blocker) for blocker in report['blockers']}
        if not blockers or blockers - seen:
            lines.append(f'{stage}: {line}')
        seen.update(blockers)

    for layer in undos:
        if own[layer]:                      # mask_check refuses a mask with no journal owner
            for where, report, line in rebuild_refusals((cell, layer), reg, policy, removed=replaced):
                refuse(f'undo {layer}', where, report, line)
        replaced |= own[layer]
    for layer in layers:
        replaced |= own[layer]
        required = {cell}
        if layer == 'trees' and layer in undos:
            for plan in own[layer]:
                required |= required_cells(layer, cell, (), reg.recorded(plan) or {}, reg.cell_size)
        for where in [cell, *sorted(required - {cell})]:
            report = policy.check(where, layer, redoing=replaced)
            checks.append(report)
            if not report['ready']:
                refuse(f'apply {layer}', where, report, f'{where[0]},{where[1]}: {describe_blockers(report)}')
    return checks, 'needs-prep: ' + '\n'.join(lines) if lines else None


def mask_check(reg, cell, layer, undone, has_mask, world, skip_changed=False):
    """Refusal for one trees/decor layer's mask and its undo, or the positions left in place.

    @param reg: cell journal
    @param cell: ``(tx, tz)``
    @param layer: trees or decor
    @param undone: whether this layer is in the redo's undo list
    @param has_mask: callable ``layer -> bool``
    @param world: object with ``block(x, y, z)``; None skips the live conflict read
    @param skip_changed: leave positions that no longer hold the masked block instead of refusing
    @returns: ``(refusal or None, left)``; ``left`` lists ``(pos, masked, live)`` positions an undo
      with ``skip_changed`` would leave in place
    """
    from pass_mask import mask_path, read_mask, plan_undo, shared_positions, stream_positions
    entries = [e for e in reg.entries(cells=[cell]) if e.kind == 'build' and e.pass_ == layer
               and e.cell == cell and e.status == 'landed' and not e.undone]
    if entries and not has_mask(layer):
        return f'{layer}: landed layer has no mask; inspect recovery before redo', []
    if not undone:
        return None, []
    mask = read_mask(mask_path(layer, cell))
    if not isinstance(mask, dict):
        return f'{layer}: malformed mask; expected an object', []
    try:
        if tuple(mask['cell']) != tuple(cell) or mask['pass'] != layer:
            return f'{layer}: mask belongs to another cell/pass', []
        if not entries or mask['plan'] not in {e.plan for e in entries}:
            return f'{layer}: mask has no matching landed journal owner', []
        if world is None:
            return None, []
        _clear, conflicts = plan_undo(mask, lambda p: world.block(*p),
                                       shared_positions(mask) | stream_positions(mask, reg))
    except (KeyError, TypeError, IndexError, ValueError) as exc:
        return f'{layer}: malformed mask; nothing undone ({exc})', []
    if conflicts and not skip_changed:
        return (f'{layer}: {len(conflicts)} undo mask conflicts; nothing undone '
                f'[clear: add --skip-changed to undo the rest and leave these {len(conflicts)} '
                f'drifted position(s) in place]'), []
    return None, conflicts


def left_report(left):
    """Report rows for positions an undo leaves in place: count plus the first ``LEFT_CAP``.

    @param left: ``(pos, masked, live)`` tuples from :func:`mask_check`
    @returns: ``{'count', 'positions': [{'pos', 'mask', 'live'}], 'truncated'}``
    """
    return {'count': len(left), 'truncated': len(left) > LEFT_CAP,
            'positions': [{'pos': list(pos), 'mask': want, 'live': got} for pos, want, got in left[:LEFT_CAP]]}


def redo_refusal(reg, policy, cell, layers, *, world=None, has_mask=None, skip_changed=False):
    """Why ``redo_layer`` would refuse this redo, read-only (None when it would go ahead).

    Reuses the preflight's own checks, so ``next`` and ``check`` can say the same thing a redo
    would. The deferred-group question and the live player are not checked here.

    @param reg: cell journal
    @param policy: readiness policy
    @param cell: ``(tx, tz)``
    @param layers: layers the redo covers
    @param world: block reader for undo mask conflicts; None skips that live read
    @param has_mask: callable ``layer -> bool`` (default: the mask file exists)
    @param skip_changed: as the redo option
    @returns: refusal text, or None
    """
    from pass_mask import mask_path
    layers = [layer for layer in LAYERS if layer in layers]
    has_mask = has_mask or (lambda layer: mask_path(layer, cell).exists())
    undos = undo_layers(layers, has_mask)
    _checks, refusal = readiness_checks(reg, policy, cell, layers, undos)
    if refusal:
        return refusal
    for layer in ('trees', 'decor'):
        refusal, _left = mask_check(reg, cell, layer, layer in undos, has_mask, world, skip_changed)
        if refusal:
            return refusal
    return None


def restore_layers(result):
    """Layers that put a stopped redo back: those left undone, after any ground it had yet to apply.

    A stale ground refuses trees and decor, so a pending ground must be redone with them.

    @param result: :func:`redo` result
    @returns: layer names in apply order; empty when nothing was left undone
    """
    left = set(result['left_undone'])
    if left and 'apply ground' in result['pending']:
        left.add('ground')
    return [layer for layer in LAYERS if layer in left]


def restore_command(world, cell, layers, *, confirm_deferred=False, allow_empty_trees=False):
    """The command that puts back layers a stopped redo left undone.

    @param layers: from :func:`restore_layers`
    @returns: command text, layers in apply order
    """
    return shlex.join(['python3', 'scripts/redo_layer.py', '--world', world, *cell_option(cell).split(),
                       '--layers', ','.join(layer for layer in LAYERS if layer in layers), '--apply']
                      + (['--confirm-deferred'] if confirm_deferred else [])
                      + (['--allow-empty-trees'] if allow_empty_trees and 'trees' in layers else []))


class LayerCommands:
    """Production adapter: explicit-world subprocesses, current evidence and masks."""

    def __init__(self, world: str, cell, *, confirm_deferred=False, skip_changed=False,
                 allow_empty_trees=False):
        self.world, self.cell = world, cell
        self.confirm_deferred = confirm_deferred
        self.skip_changed = skip_changed
        self.allow_empty_trees = allow_empty_trees
        self.left_changed = {}

    def command(self, script: str, *args: str, confirmed_plan=None) -> None:
        """Run synchronously with streamed output, preserving nonzero exits."""
        print(f'redo: {script} --world {self.world} ' + ' '.join(args), flush=True)
        from deferred_confirmation import CONFIRMED_PLAN_ENV
        env = {**os.environ, 'PYTHONUNBUFFERED': '1'}
        env.pop(CONFIRMED_PLAN_ENV, None)
        if confirmed_plan:
            env[CONFIRMED_PLAN_ENV] = confirmed_plan
        subprocess.run([sys.executable, str(TOOL_ROOT / 'scripts' / script),
                        '--world', self.world, *args], cwd=TOOL_ROOT, check=True,
                       env=env)

    def has_mask(self, layer):
        """Whether a mask exists for this cell and layer."""
        from pass_mask import mask_path
        return mask_path(layer, self.cell).exists()

    def preflight(self, cell, layers, undos, live):
        """Check identity, readiness and every prospective undo before mutation."""
        from world_discovery import require_running_world
        from cell_registry import view_registry
        from readiness_evidence import policy_for
        from site_kit import fresh_planning_world
        require_running_world()
        if not live and 'decor' in layers:
            from garden_sources import frontage_coverage_for_cell, print_frontage_coverage
            # Source coverage remains useful when readiness refuses the redo.
            # This does not preview placements or bypass the readiness checks.
            print_frontage_coverage(frontage_coverage_for_cell(cell))
        reg = view_registry()
        policy = policy_for(reg)
        checks, refusal = readiness_checks(reg, policy, cell, layers, undos)
        if refusal:
            raise ValueError(refusal)
        from run_mode import is_unattended
        label = f'{cell[0]},{cell[1]}'
        groups = [{'cell': check.get('cell', label), **group}
                  for check in checks for group in check.get('deferred', [])]
        deferred = list({json.dumps(group, sort_keys=True): group for group in groups}.values())
        if not live and deferred:
            print(f'redo: {len(deferred)} deferred group(s) need explicit owner confirmation before an '
                  'attended --apply (--confirm-deferred)', flush=True)
        if live and deferred and not is_unattended():
            from cell_journal import Refused
            from deferred_confirmation import confirm_deferred
            try:
                confirm_deferred(
                    SimpleNamespace(plan=f'{cell[0]},{cell[1]} ({",".join(layers)})', pass_='layers'), deferred,
                    confirmed=self.confirm_deferred,
                    command=shlex.join(['python3', 'scripts/redo_layer.py', '--world', self.world,
                                        *cell_option(cell).split(), '--layers', ','.join(layers),
                                        '--apply', '--confirm-deferred']
                                       + (['--allow-empty-trees'] if self.allow_empty_trees and 'trees' in layers
                                          else [])),
                    undo='Undo ' + ', '.join(undos) + ' in this cell before rebuilding the selected layers.'
                         if undos else 'Nothing; apply the selected layers in this cell.')
            except Refused as exc:
                raise ValueError(str(exc)) from exc
        for cause in checks[0].get('ground_stale', []):
            print(f'redo: ground stale: {cause} (this redo refreshes it)', flush=True)
        world = None
        self.left_changed = {}
        for layer in ('trees', 'decor'):
            if layer in undos:
                world = world or fresh_planning_world(strict=True)
            refusal, left = mask_check(reg, cell, layer, layer in undos, self.has_mask, world, self.skip_changed)
            if refusal:
                raise ValueError(refusal)
            if left:
                self.left_changed[layer] = left
                print(f'redo: {layer}: --skip-changed leaves {len(left)} drifted mask position(s) in place', flush=True)
        if not live and 'decor' in layers:
            self.refusal_preview(cell, layers, world)

    def refusal_preview(self, cell, layers, world=None):
        """Print the boundary columns a decor redo would leave out, on the world after the decor undo.

        Information only: evidence missing for the plan is reported and leaves the readiness result alone.
        """
        from decor_layer import preview_boundary_refusals
        from site_kit import fresh_planning_world
        others = [layer for layer in layers if layer != 'decor']
        if others:
            print(f'redo: boundary preview keeps {" and ".join(others)} as they stand now', flush=True)
        try:
            world = world or fresh_planning_world(strict=True)      # a failed save raises SystemExit
            preview_boundary_refusals(cell, world, skip_changed=self.skip_changed)
        except (LookupError, OSError, RuntimeError, ValueError, SystemExit) as exc:
            print(f'redo: refused boundary columns not known: {type(exc).__name__}: {exc}', flush=True)

    def undo(self, cell, layer):
        """Undo one trees or decor pass through element_undo."""
        self.command('element_undo.py', '--cell', f'{cell[0]},{cell[1]}', '--pass', layer, '--apply',
                     *(['--skip-changed'] if self.skip_changed else []))

    def preview(self, cell, layer):
        """Plan the layer after its prerequisite undos."""
        self.command(f'{layer}_layer.py', '--cell', f'{cell[0]},{cell[1]}')

    def apply(self, cell, layer):
        """Apply with the existing layer journal/readback gates."""
        from place_config import plan_name
        empty = ['--allow-empty'] if layer == 'trees' and self.allow_empty_trees else []
        self.command(f'{layer}_layer.py', '--cell', f'{cell[0]},{cell[1]}', '--apply',
                     '--step-action', 'redo', *empty,
                     confirmed_plan=plan_name(cell, layer) if self.confirm_deferred else None)

    def hover(self, cell):
        """Move the configured online player, then verify position, mode and pitch."""
        from active_world import load_world_config
        from mc_paced import Paced
        from mc_player import move_player
        from cellmath import bounds
        from site_kit import fresh_planning_world
        from surface_probe import surface_y
        from cell_registry import view_registry
        m = Paced()
        uuid = load_world_config().get('player_uuid')
        if not uuid:
            raise ValueError('redo needs an explicit player_uuid in world.json')
        # An offline/missing player must fail before any undo.
        m.call('player_get_info', {'uuid': uuid})
        x0, z0, x1, z1 = bounds(cell)
        x, z = (x0 + x1 + 1) / 2, (z0 + z1 + 1) / 2
        ground = surface_y(fresh_planning_world(strict=True), int(x), int(z))
        if not ground:
            raise ValueError('cannot establish hover ground height')
        reg = view_registry()
        top = max([ground[0]] + [p[1] for e in reg.entries(cells=[cell])
                                if e.kind == 'build' and e.status == 'landed' and not e.undone
                                for p in (reg.recorded(e.plan) or {})])
        y = top + 40
        move_player(why=f'Hovering over cell {cell[0]},{cell[1]} for the layer redo',
                    position=[x, y, z], facing=[x, ground[0], z], gamemode='spectator', m=m)
        info = m.text('player_get_info', {'uuid': uuid})
        def number(key):
            found = re.search(rf'\b{key}:\s*(-?[\d.]+)', info)
            if not found:
                raise ValueError(f'cannot verify player {key}; no hover confirmed')
            return float(found.group(1))
        if (abs(number('x') - x) > 2 or abs(number('z') - z) > 2
                or abs(number('y') - y) > 3 or number('pitch') < 85
                or not re.search(r'gameMode:\s*"?spectator\b', info)):
            raise ValueError('player is not hovering above the cell looking down; redo stopped')

    def cue(self):
        """Play the optional success cue after all checked stages."""
        cue = Path.home() / 'Projects/agent-soundboard/scripts/play.py'
        if cue.is_file():
            subprocess.run([sys.executable, str(cue), 'party-cheer'], check=False)


def main(argv=None) -> int:
    """CLI: preview the operation list, or run one locked live sequence."""
    from script_env import add_world_arg, activate_world_from_args
    from cellmath import parse_cell
    ap = argparse.ArgumentParser(description=__doc__)
    add_world_arg(ap)
    ap.add_argument('--cell', required=True, help='cell tx,tz')
    ap.add_argument('--layers', required=True, help='comma-separated ground,trees,decor; executed in that order')
    ap.add_argument('--apply', action='store_true', help='run live under one lock; default only previews the sequence')
    ap.add_argument('--confirm-deferred', action='store_true',
                    help='owner explicitly confirms the selected layers with the listed deferred groups')
    ap.add_argument('--skip-changed', action='store_true',
                    help='undo trees/decor mask positions that still hold their masked block and leave the '
                         'drifted ones (e.g. grass turned to dirt under decor); the report lists them')
    ap.add_argument('--allow-empty-trees', action='store_true',
                    help='record an empty trees pass when there is nothing to plant (re-lay after a rebuild)')
    ap.add_argument('--owner', default=f'redo-layer-{os.getpid()}',
                    help='lock owner for the live sequence when SITE_OWNER is unset')
    ap.add_argument('--locked', action='store_true', help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    cell = parse_cell(args.cell)
    layers = args.layers.split(',')
    if not layers or len(set(layers)) != len(layers) or set(layers) - set(LAYERS):
        ap.error('--layers needs unique names from ground,trees,decor')
    activate_world_from_args(args)
    if args.apply and not args.locked:
        import site_lock
        outer = os.environ.get('SITE_OWNER')
        lk = site_lock.read() if outer else None
        # A lock SITE_OWNER already holds is the caller's: check it below and leave it held.
        if not (site_lock.fresh(lk) and lk['owner'] == outer):
            owner = outer or args.owner
            return site_lock.run(owner, f'redo layers {args.cell}', [
                sys.executable, str(TOOL_ROOT / 'scripts/redo_layer.py'), '--world', args.world,
                '--cell', args.cell, '--layers', args.layers, '--apply', '--locked', '--owner', owner]
                + (['--confirm-deferred'] if args.confirm_deferred else [])
                + (['--skip-changed'] if args.skip_changed else [])
                + (['--allow-empty-trees'] if args.allow_empty_trees else []))
    if args.apply:
        import site_lock
        site_lock.check()
    backend = LayerCommands(args.world, cell, confirm_deferred=args.confirm_deferred,
                            skip_changed=args.skip_changed, allow_empty_trees=args.allow_empty_trees)
    def terminate(signum, frame):
        raise KeyboardInterrupt()
    previous = signal.signal(signal.SIGTERM, terminate) if args.apply else None
    try:
        result = redo(cell, layers, backend, live=args.apply)
    finally:
        if previous is not None:
            signal.signal(signal.SIGTERM, previous)
    if not result['ok'] and result.get('left_undone'):
        result['restore'] = restore_command(args.world, cell, restore_layers(result),
                                            confirm_deferred=args.confirm_deferred,
                                            allow_empty_trees=args.allow_empty_trees)
    print(json.dumps(result, indent=2), flush=True)
    if (result.get('failed') or {}).get('stage') == 'preflight':
        print(f"redo {args.cell}: NOT ready for --apply; nothing was undone.\n{result['failed']['reason']}",
              file=sys.stderr, flush=True)
    if not result['ok'] and result.get('left_undone'):
        stage = (result.get('failed') or {}).get('stage', 'interrupted')
        print(f"WARNING: redo stopped at '{stage}'; left undone: {', '.join(result['left_undone'])}. "
              f"Check `site_recover.py status` for an unfinished write, clear the refusal if it names one of "
              f"these layers, then restore with: {result['restore']}",
              file=sys.stderr, flush=True)
    return 0 if result['ok'] else 130 if result.get('interrupted') else 1
