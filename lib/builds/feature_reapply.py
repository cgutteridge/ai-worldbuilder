#!/usr/bin/env python3
"""Re-run a feature's recorded or explicitly registered current builder without redesign."""
from __future__ import annotations

import argparse
import ast
import json
import os
import shlex
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from script_env import TOOL_ROOT, add_world_arg, activate_world_from_args
from builder_provenance import BUILDER_NAMES, FEATURE_BUILDER, HOUSE_BUILDER, describe_builder, resolve_builder_path


def undone_feature_build(name, registry):
    """Latest feature build, only when its latest operation is a clean landed undo."""
    entries = registry.entries()
    builds = [e for e in entries if e.plan == name and e.kind == 'build']
    if not builds:
        return None
    latest = builds[-1]
    if latest.pass_ != 'feature' or latest.status != 'landed' or not latest.undone or latest.mismatches:
        return None
    operations = [e for e in entries if e.plan == name or latest.seq in e.targets]
    undo = operations[-1]
    if undo.kind == 'undo' and undo.status == 'landed' and not undo.undone and not undo.mismatches:
        return latest
    return None


def prepare(name: str, registry=None) -> list[str]:
    """Validate recorded provenance and spec before any undo; return builder argv."""
    if registry is None:
        from cell_registry import view_registry
        registry = view_registry()
    restored = undone_feature_build(name, registry)
    entries = registry.entries(plan=name)
    builds = [e for e in entries if e.kind == 'build']
    if restored:
        entries = [replace(restored, undone=False)]
    elif builds and builds[-1].undone:
        # An abandoned build or failed undo cannot authorize replaying an older
        # builder merely because an earlier entry is still live.
        entries = []
    builder = describe_builder(name, entries)
    if builder['source'] not in ('recorded', 'registered'):
        raise SystemExit(f'{name}: no replayable recorded builder; see the unrecorded listing '
                         'from scripts/builder_audit.py --world <world> (#248). Verify and explicitly '
                         'register a legacy spec with scripts/register_builder.py --world <world>, or use redo '
                         '(redesign from evidence). Nothing undone.')
    return builder_command(name, builder)


def builder_command(name: str, builder: dict) -> list[str]:
    """Validate an explicitly identified builder and return argv without executing it."""
    path = resolve_builder_path(builder['path'])
    if not builder['available']:
        raise SystemExit(f'{name}: recorded {builder["kind"]} missing: {path}; restore or correct the recorded builder before reapply. Nothing undone.')
    if builder['kind'] == 'spec':
        builder_name = builder.get('name') or FEATURE_BUILDER
        if builder_name not in BUILDER_NAMES:
            raise SystemExit(f'{name}: recorded builder {builder_name!r} is unavailable or unsupported; refusing undo')
        command = TOOL_ROOT / 'scripts' / f'{builder_name}.py'
        if not command.is_file():
            raise SystemExit(f'{name}: recorded builder missing: {command}; refusing undo')
        if builder_name == 'railway_build':
            from railway_feature import load_spec
        elif builder_name == 'crossing_build':
            from crossing_feature import load_spec
        elif builder_name == 'structure_build':
            from structure_feature import load_spec
        elif builder_name == HOUSE_BUILDER:
            from house_build import load_spec
        else:
            from feature_spec import load_spec
        try:
            spec = load_spec(path)
        except (OSError, ValueError, SystemExit, TypeError, KeyError, AttributeError) as exc:
            raise SystemExit(f'{name}: invalid builder spec {path}: {exc}; nothing undone') from exc
        if spec['name'] != name:
            raise SystemExit(f'{name}: recorded spec names {spec["name"]!r}; refusing undo')
        return [sys.executable, str(command), str(path)]
    if path.suffix != '.py':
        raise SystemExit(f'{name}: recorded script is not a Python file; refusing undo')
    try:
        source = ast.parse(path.read_text(), filename=str(path))
    except (OSError, UnicodeError, SyntaxError) as exc:
        raise SystemExit(f'{name}: invalid builder script {path}: {exc}; refusing undo') from exc
    # Supported scripts declare one literal NAME at module scope. Never execute
    # a builder to discover identity, or guess at dynamic/conditional identities.
    declarations = [node for node in source.body if isinstance(node, (ast.Assign, ast.AnnAssign))
                    and any(isinstance(target, ast.Name) and target.id == 'NAME'
                            for target in (node.targets if isinstance(node, ast.Assign) else [node.target]))]
    writes = [node for node in ast.walk(source)
              if isinstance(node, ast.Name) and node.id == 'NAME' and isinstance(node.ctx, ast.Store)]
    if (len(declarations) != 1 or len(writes) != 1
            or not isinstance(declarations[0].value, ast.Constant)
            or not isinstance(declarations[0].value.value, str)):
        raise SystemExit(f'{name}: recorded script {path} has no supported literal NAME; refusing undo')
    script_name = declarations[0].value.value
    if script_name != name:
        raise SystemExit(f'{name}: recorded script names {script_name!r}; refusing undo')
    return [sys.executable, str(path)]


def relay_command(world: str, owner: str, feature: str, cmd: list[str]) -> str:
    """The exact shell line that re-lays ``feature`` under a fresh world lock.

    @param world: world directory name
    @param owner: lock owner to suggest
    @param feature: feature plan name
    @param cmd: builder argv without ``--apply`` (as returned by :func:`prepare` plus ``--world``)
    @returns: one copy-pasteable command
    """
    def short(part):
        if part == sys.executable:
            return 'python3'
        try:
            return str(Path(part).relative_to(TOOL_ROOT))
        except ValueError:
            return part
    builder = shlex.join([short(part) for part in cmd] + ['--apply'])
    return (f'python3 scripts/site_lock.py --world {shlex.quote(world)} run {shlex.quote(owner)} '
            f'{shlex.quote("re-lay " + feature)} -- {builder}')


def preview_gate(feature, restored, base_owner, allow_run_split=None, *, ground_first=None,
                 extra_deferred=(), replaced=(), skip_changed=False) -> int:
    """Run the registry readiness gates of ``--apply`` read-only, for the no-apply preview (#586).

    Takes no lock, undoes nothing and writes no journal note. A blocked gate prints every blocking
    cell with the command that clears it and returns 1, so a clean preview predicts a clean apply.

    @param feature: feature plan name
    @param restored: the clean landed build when the feature is already undone, else None
    @param base_owner: ``--owner`` value, for the proceed command
    @param allow_run_split: ``--allow-run-split`` reason to keep in the proceed command
    @param replaced: layer plans the sequence undoes first; its own preflight has then already run
        the undo gates, with those layers removed
    @returns: 0 when the gates pass, 1 when any blocks
    """
    from readiness_evidence import require_feature_ready
    from element_undo import require_rebuild_ready
    redoing = {'redoing': tuple(replaced)} if replaced else {}
    gates = [('all required feature cells', lambda: require_feature_ready(feature, lock=False, **redoing))]
    if not restored and not replaced:
        gates.append(('every touched cell, as undo requires', lambda: require_rebuild_ready(feature, lock=False)))
    blocked = []
    deferred = []
    for label, gate in gates:
        try:
            found = gate()
        except SystemExit as exc:
            blocked.append((label, str(exc)))
            break       # the second gate re-checks the same cells; naming them once is enough
        deferred = deferred or found or []
    if blocked:
        print(f'reapply {feature}: NOT ready for --apply; the registry readiness gate would stop it '
              'before any undo (preview took no lock and wrote nothing).', file=sys.stderr)
        seen = set()
        for label, message in blocked:
            for line in message.splitlines():
                if line not in seen and not line.startswith('Use --force'):
                    seen.add(line)
                    print(f'  {line}', file=sys.stderr)
        print('Clear each blocking cell with its command above (prepare --apply per cell, then '
              'propose-features --record or dismiss-feature per unaccounted group), then preview again.',
              file=sys.stderr)
        return 1
    deferred = list({json.dumps(g, sort_keys=True): g for g in deferred + list(extra_deferred)}.values())
    if deferred:
        command = shlex.join(['python3', 'scripts/reapply_feature.py', '--world', '<world>', feature,
                              '--apply', '--owner', base_owner, '--confirm-deferred']
                             + (['--ground-first', ground_first] if ground_first is not None else [])
                             + (['--allow-run-split', allow_run_split.strip()]
                                if allow_run_split is not None else [])
                             + (['--skip-changed'] if skip_changed else []))
        print(f'reapply {feature}: registry readiness gates pass; {len(deferred)} deferred group(s) '
              f'need explicit owner confirmation: {command}')
    else:
        print(f'reapply {feature}: registry readiness gates pass (ready for --apply)')
    return 0


def _hold_lock(owner, feature):
    """Keep the sequence's world lock: refresh it, or take it again if it lapsed.

    @param owner: lock owner given to the locked worker (``--owner``, or SITE_OWNER)
    @param feature: feature plan name, for the claim text
    @raises SystemExit: another owner holds a fresh lock
    """
    import site_lock
    owner = os.environ.get('SITE_OWNER') or owner
    if site_lock.hold(owner, f'reapply {feature}') == 'reclaimed':
        print(f'reapply {feature}: the world lock had lapsed; claimed it again for {owner}', file=sys.stderr)


def main(argv=None) -> int:
    """Preflight and run the builder, optionally undoing first under one world lock."""
    ap = argparse.ArgumentParser(description=__doc__)
    add_world_arg(ap)
    ap.add_argument('feature')
    ap.add_argument('--apply', action='store_true')
    ap.add_argument('--confirm-deferred', action='store_true',
                    help='owner explicitly confirms applying this feature with the listed deferred groups')
    ap.add_argument('--owner', default=None,
                    help='lock owner name; the lock itself is taken as <owner>-<pid> so another session '
                         'using the same name cannot release or replace it mid-sequence')
    ap.add_argument('--allow-run-split', default=None, metavar='REASON',
                    help='pass to a feature_build builder: let a plan smaller than its touching run '
                         'build (non-empty reason required; #567)')
    ap.add_argument('--ground-first', default=None, metavar='REASON',
                    help='owner authorization for this rebuild to regenerate ground '
                         'while other planned features remain; records a fresh one-use override')
    ap.add_argument('--skip-changed', action='store_true',
                    help='undo trees/decor mask positions that still hold their masked block and leave '
                         'the drifted ones')
    ap.add_argument('--locked', action='store_true', help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    if args.allow_run_split is not None and not args.allow_run_split.strip():
        raise SystemExit('--allow-run-split needs a non-empty reason')
    if args.ground_first is not None and not args.ground_first.strip():
        raise SystemExit('--ground-first needs a non-empty owner authorization and reason')
    activate_world_from_args(args)
    base_owner = args.owner or 'reapply'
    if args.apply and not args.locked:
        import site_lock
        lock_owner = f'{base_owner}-{os.getpid()}'
        return site_lock.run(lock_owner, f'reapply {args.feature}', [
            sys.executable, str(TOOL_ROOT / 'scripts/reapply_feature.py'), '--world', args.world,
            args.feature, '--apply', '--locked', '--owner', lock_owner]
            + (['--confirm-deferred'] if args.confirm_deferred else [])
            + (['--ground-first', args.ground_first] if args.ground_first is not None else [])
            + (['--allow-run-split', args.allow_run_split] if args.allow_run_split is not None else [])
            + (['--skip-changed'] if args.skip_changed else []))
    stage = 'preflight'
    undone = False
    cmd = None
    sequence = None
    from cell_journal import CellJournalError, Refused
    try:
        if args.apply:
            import site_lock
            site_lock.check()
            from world_discovery import require_running_world
            require_running_world()
        cmd = prepare(args.feature) + ['--world', args.world]
        from layer_reapply import LAYER_BUILDERS, LayerReapply
        if args.ground_first is not None and Path(cmd[1]).stem not in LAYER_BUILDERS:
            raise SystemExit('--ground-first is only supported for a recorded '
                             + ', '.join(LAYER_BUILDERS) + ' builder')
        if args.allow_run_split is not None:
            if Path(cmd[1]).stem != FEATURE_BUILDER:
                raise SystemExit(f'--allow-run-split applies to the {FEATURE_BUILDER} builder only; '
                                 f'{args.feature} uses {Path(cmd[1]).name}')
            cmd += ['--allow-run-split', args.allow_run_split.strip()]
        from cell_registry import view_registry
        restored = undone_feature_build(args.feature, view_registry())
        if restored:
            print(f'reapply {args.feature}: using recorded builder from build #{restored.seq} '
                  'after its landed undo; no additional undo needed')
        # Full builder dry run happens before undo. Invalid/missing evidence or
        # a changed schema must not clear an existing feature.
        stage = 'builder validation'
        sequence = LayerReapply.prepare(args.feature, cmd, view_registry())
        layer_deferred = []
        if sequence:
            sequence.describe()
            sequence.preview()
            stage = 'layer sequence preflight (every layer gate, before undo)'
            layer_deferred = sequence.preflight(args)
        else:
            subprocess.run(cmd, cwd=TOOL_ROOT, check=True)
        if not args.apply:
            # The preview must predict --apply: same registry gates, read-only (#586).
            return preview_gate(args.feature, restored, base_owner, args.allow_run_split,
                                ground_first=args.ground_first, extra_deferred=layer_deferred,
                                replaced=sequence.names if sequence else (),
                                skip_changed=args.skip_changed)
        if args.apply:
            # A dry run reports evidence gaps without failing. Check the same
            # spec-derived gaps as feature_build before clearing the live feature.
            if Path(cmd[1]).stem == FEATURE_BUILDER:
                from build_evidence import street_read_gaps
                from feature_spec import load_spec
                stage = 'street-read evidence gate (before undo)'
                gaps = street_read_gaps(load_spec(cmd[2]))
                if gaps:
                    raise Refused('; '.join(gap['text'] + ' [clear: ' + gap['clear'] + ']'
                                            for gap in gaps))
                from landmark_gate import feature_cells_for_plan, require_landmark_street_check
                stage = 'landmark street-level image gate (before undo)'
                require_landmark_street_check(load_spec(cmd[2]), cells=feature_cells_for_plan(args.feature))
            from readiness_evidence import require_feature_ready
            stage = 'registry readiness gate (all required feature cells)'
            deferred = require_feature_ready(
                args.feature, **({'redoing': sequence.names} if sequence else {}))
            deferred = list({json.dumps(g, sort_keys=True): g
                             for g in deferred + layer_deferred}.values())
            from run_mode import is_unattended
            if deferred and not is_unattended():
                from deferred_confirmation import confirm_deferred
                stage = 'deferred groups confirmation (before undo)'
                confirm_deferred(
                    SimpleNamespace(plan=args.feature, pass_='feature'), deferred,
                    confirmed=args.confirm_deferred,
                    command=shlex.join(['python3', 'scripts/reapply_feature.py', '--world', args.world,
                                        args.feature, '--apply', '--owner', base_owner, '--confirm-deferred']
                                       + (['--ground-first', args.ground_first]
                                          if args.ground_first is not None else [])
                                       + (['--allow-run-split', args.allow_run_split.strip()]
                                          if args.allow_run_split is not None else [])
                                       + (['--skip-changed'] if args.skip_changed else [])),
                    undo=('Run in order: ' + '; '.join(sequence.steps()) + '.' if sequence else
                          'Nothing; the feature is already undone.' if restored else
                          f'Undo feature {args.feature}, then rebuild it with its recorded builder.'))
            # The same gate element_undo applies to every touched cell, run now so that a blocked
            # neighbouring cell (needs-prep, feature plans unaccounted) refuses before anything is undone.
            # A layer sequence has already run it for each of its undos.
            from element_undo import require_rebuild_ready
            stage = 'registry readiness gate (every touched cell, as undo requires)'
            if not restored and not sequence:
                require_rebuild_ready(args.feature)
            if sequence:
                stage = 'layer undo'
                sequence.undo(args, lambda: _hold_lock(args.owner, args.feature))
            if not restored:
                stage = 'undo'
                _hold_lock(args.owner, args.feature)
                subprocess.run([sys.executable, str(TOOL_ROOT / 'scripts/element_undo.py'),
                                '--world', args.world, args.feature, '--apply'], cwd=TOOL_ROOT, check=True)
                if sequence:
                    sequence.completed.append(f'undo {args.feature}')
            undone = True
            stage = 'rebuild'
            # The world lock can lapse during the undo; take it again before the rebuild runs, or
            # stop with the recovery command rather than let the builder fail on it.
            _hold_lock(args.owner, args.feature)
            from cell_registry import view_registry
            registry = view_registry()
            before_seq = max((e.seq for e in registry.entries()), default=0)
            from build_ownership import PREVIEW_UNDONE_ENV
            from deferred_confirmation import CONFIRMED_PLAN_ENV
            builder_env = dict(os.environ)
            # Consent belongs only to this explicit command and this feature. Never
            # forward a prior command's consent to an unrelated builder.
            builder_env.pop(CONFIRMED_PLAN_ENV, None)
            # Scheduled undos belong to the dry run; an apply must see every owner.
            builder_env.pop(PREVIEW_UNDONE_ENV, None)
            if args.confirm_deferred:
                builder_env[CONFIRMED_PLAN_ENV] = args.feature
            subprocess.run(cmd + ['--apply'], cwd=TOOL_ROOT, check=True, env=builder_env)
            entries = registry.entries()
            # Only this feature, this run's owner, and seqs the rebuild itself wrote.
            # Another session's begun entry (a different plan, owner, or an older seq)
            # is information: it must not fail a rebuild that landed cleanly (#467).
            run_owner = os.environ.get('SITE_OWNER') or args.owner
            ours = [e for e in entries
                    if e.status == 'begun' and e.plan == args.feature
                    and e.owner == run_owner and e.seq > before_seq]
            if ours:
                raise RuntimeError('builder left an in-flight journal entry')
            builds = [e for e in entries if e.seq > before_seq and e.plan == args.feature
                      and e.kind == 'build' and e.pass_ == 'feature']
            if not builds or any(e.status != 'landed' or e.undone or e.mismatches for e in builds):
                raise RuntimeError('builder did not land a new feature entry with zero mismatches')
            if sequence:
                sequence.completed.append(f'rebuild {args.feature}')
                stage = 'layer re-lay'
                sequence.relay(args, lambda: _hold_lock(args.owner, args.feature))
            for e in entries:
                if e.status != 'begun':
                    continue
                print(f'reapply {args.feature}: another session has an in-flight journal entry '
                      f'(cell {e.cell[0]},{e.cell[1]} stage {e.pass_} plan {e.plan} '
                      f'owner {e.owner} since {e.ts}); this rebuild is unaffected',
                      file=sys.stderr)
        return 0
    except (OSError, ValueError, RuntimeError, CellJournalError, subprocess.CalledProcessError, SystemExit,
            KeyboardInterrupt) as exc:
        if sequence and sequence.started:
            advice = sequence.failure_advice(args, relay_command(args.world, base_owner, args.feature, cmd))
        elif undone:
            advice = ('Undo completed; rebuild did not complete cleanly. The feature may remain undone or partly rebuilt. '
                      'Inspect site_recover status for an interrupted write, or reconcile for drift; no rollback attempted. '
                      f'To re-lay it (the plot is left undone until you do), run: '
                      f'{relay_command(args.world, base_owner, args.feature, cmd)}')
        elif stage == 'undo':
            advice = ('Undo did not complete cleanly; inspect site_recover status and the journal before retrying. '
                      'No rebuild attempted.')
        else:
            advice = ('' if args.apply else 'NOT ready for --apply. ') + (
                'No undo attempted; fix the reported validation problem before retrying.')
        print(f'reapply {args.feature}: stopped during {stage}: {exc}. {advice}', file=sys.stderr)
        return 130 if isinstance(exc, KeyboardInterrupt) else 1


if __name__ == '__main__':
    raise SystemExit(main())
