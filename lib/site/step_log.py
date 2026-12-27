"""Append-only per-element script costs; importing this module performs no I/O.

Converted CLIs enter ``script_run`` after explicit world activation. Other
writers (including transcript hooks) use ``append_row`` with the same routing.
All append/roll operations share one advisory lock, including across processes.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import resource
import stat
import subprocess
import sys
import time
from urllib.parse import quote
import uuid

SCHEMA = 1
COVERED_SCRIPTS = (
    'site_apply.py', 'ground_layer.py', 'trees_layer.py', 'decor_layer.py',
    'cell_registry.py', 'cell_marker.py', 'site_patrol.py', 'aerial_mosaic.py',
    'roof_lint.py', 'frontier_ghost.py', 'feature_build.py', 'road_labels.py', 'site_status.py', 'site_recover.py',
)
LAYERS = ('ground', 'trees', 'decor', 'label')
MARKER_CELL_OPTIONS = {'--raise', '--clear', '--stray-clear', '--adopt'}
# These are world-owned artifacts, never the world root or the Minecraft save.
DISK_FOLDERS = {
    'feature': ('site/builds', 'verification/site', 'registry'),
    'ground': ('verification/site', 'registry'),
    'trees': ('verification/site', 'registry'),
    'decor': ('verification/site', 'registry'),
    'label': ('verification/site', 'registry'),
    'cell': ('site/cells', 'verification/site', 'registry'),
    'world': ('site/builds', 'site/cells', 'verification/site', 'registry'),
}
_CURRENT = ContextVar('step_log_run', default=None)
_PARENT_ENV = 'WORLDBUILDER_STEP_PARENT'


def _now():
    return datetime.now(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')


def _identifier(value):
    raw = str(value)
    if not raw or raw in ('.', '..'):
        raise ValueError('step log id must be nonempty and not . or ..')
    return quote(raw, safe=',_-')


def _cell_id(cell):
    parts = cell.split(',') if isinstance(cell, str) else cell
    if len(parts) != 2:
        raise ValueError('step log cell needs tx,tz')
    return ','.join(str(int(x)) for x in parts)


def log_path(root, *, feature=None, layer=None, cell=None):
    """Return the destination, prioritising feature, layer, cell, then world.

    A layer without a cell is world-scoped: there is no per-cell id to name.
    Feature ids are percent-encoded so arbitrary ids cannot escape steplog/.
    """
    base = Path(root) / 'steplog'
    if feature is not None:
        return base / 'feature' / f'{_identifier(feature)}.jsonl'
    if cell is None:
        return base / 'world.jsonl'
    cid = _cell_id(cell)
    if layer is not None and layer not in LAYERS:
        raise ValueError(f'unknown step log layer {layer!r}')
    return base / (layer or 'cell') / f'{cid}.jsonl'


@contextmanager
def _locked(root):
    base = Path(root) / 'steplog'
    base.mkdir(parents=True, exist_ok=True)
    with (base / '.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _append(path, row):
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({'schema': SCHEMA, **row}, separators=(',', ':'), allow_nan=False) + '\n'
    with path.open('a', encoding='utf-8') as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())


def append_row(root, row, *, feature=None, layer=None, cell=None):
    """Append one JSON object durably and return its path; never rewrite rows."""
    path = log_path(root, feature=feature, layer=layer, cell=cell)
    with _locked(root):
        _append(path, row)
    return path


@contextmanager
def transaction(root):
    """Serialize a read-and-append operation with other writers and log rolls.

    The yielded callable has ``append_row``'s row and routing arguments, with
    the root already bound. Use it only inside this context; calling a locking
    writer inside the context would acquire the same lock twice.
    """
    def append(row, **route):
        path = log_path(root, **route)
        _append(path, row)
        return path

    with _locked(root):
        yield append


def roll_log(root, action, journal_seq, *, feature=None, layer=None, cell=None):
    """Roll a purged/redone log and start it with a reset row; retries are safe.

    The journal sequence must identify the actual destructive operation, not a
    guessed next sequence. World-wide logs are never rolled automatically.
    """
    if action not in ('purge', 'redo') or int(journal_seq) < 1:
        raise ValueError('roll needs purge|redo and a positive journal sequence')
    path = log_path(root, feature=feature, layer=layer, cell=cell)
    if path.name == 'world.jsonl':
        raise ValueError('world.jsonl is not rolled automatically')
    rolled = path.with_name(f'{path.stem}.reset-{int(journal_seq)}.jsonl')
    with _locked(root):
        detail = path.with_suffix('.llm.jsonl')
        rolled_detail = rolled.with_suffix('.llm.jsonl')
        if rolled.exists():
            return path
        # Retain optional detail under the same roll lock and archived stem.
        # Move detail first: a retry can finish the brief roll after interruption.
        if detail.exists() and not rolled_detail.exists():
            detail.rename(rolled_detail)
        elif detail.exists():
            # A hook may append more detail after an interrupted detail rename
            # while brief still lives at path. Those rows belong to this same
            # brief history. Native IDs make another interrupted retry safe.
            seen = {json.loads(line).get('message_id')
                    for line in rolled_detail.read_text().splitlines()}
            for line in detail.read_text().splitlines():
                row = json.loads(line)
                if row.get('message_id') not in seen:
                    _append(rolled_detail, row)
                    seen.add(row.get('message_id'))
            detail.unlink()
        if path.exists():
            path.rename(rolled)
        else:
            _append(rolled, {'type': 'empty', 'time': _now()})
        _append(path, {'type': 'reset', 'action': action, 'time': _now(),
                       'journal_seq': int(journal_seq), 'rolled_file': rolled.name})
    return path


def alias_feature(root, old, new, journal_seq=None):
    """Link both feature logs with append-only alias rows; retain both histories."""
    if old == new:
        raise ValueError('feature alias needs distinct ids')
    row = {'type': 'alias', 'time': _now(), 'old': old, 'new': new,
           'journal_seq': journal_seq}
    with _locked(root):
        for feature in (old, new):
            _append(log_path(root, feature=feature), row)


def dismiss_feature(root, feature, journal_seq, reason):
    """Retain a dismissed feature's log and append its journal reference."""
    return append_row(root, {'type': 'dismissed', 'time': _now(),
                            'journal_seq': journal_seq, 'reason': reason}, feature=feature)


def _option(argv, name):
    for i, arg in enumerate(argv):
        if arg.startswith(name + '='):
            return arg.split('=', 1)[1]
        if arg == name and i + 1 < len(argv):
            return argv[i + 1]
    return None


def route_args(script, argv, *, root=None):
    """Infer CLI targets, reading only named JSON specs inside root/site/builds.

    Relative specs belong to the explicit world root, as in feature_build.
    Missing or malformed specs fall back to their filename without affecting
    command execution. Explicit feature/plan options always take precedence.
    Roof lint runs spanning distinct spec features belong to the world log.
    """
    feature = _option(argv, '--feature') or _option(argv, '--plan')
    cells = set()
    cell_options = {'--cell'}
    script_name = Path(script).name
    roof_specs = []
    if script_name == 'roof_lint.py':
        for i, arg in enumerate(argv):
            if arg.startswith('--spec='):
                roof_specs.append(arg.split('=', 1)[1])
            elif arg == '--spec' and i + 1 < len(argv):
                roof_specs.append(argv[i + 1])
    spec_features = {}
    if script_name == 'cell_marker.py':
        cell_options.update(MARKER_CELL_OPTIONS)
    for i, arg in enumerate(argv):
        option, separator, value = arg.partition('=')
        if option in cell_options:
            value = value if separator else argv[i + 1] if i + 1 < len(argv) else ''
            if re.fullmatch(r'-?\d+,-?\d+', value):
                cells.add(_cell_id(value))
    layer = None
    for arg in [str(script), *argv, *roof_specs]:
        name = Path(arg).name
        if name in [f'{x}_layer.py' for x in LAYERS] or name == 'road_labels.py':
            layer = 'label' if name == 'road_labels.py' else name.removesuffix('_layer.py')
        # site_apply wraps world builds; roof_lint can target several specs.
        if feature is None and (arg in roof_specs if roof_specs else
                               re.search(r'(?:^|/)site/builds/[^/]+\.(?:py|json)$', arg)):
            path = Path(arg)
            inferred_feature = path.stem
            identity = ('path', str((Path(root) / path if root is not None else path).resolve()))
            if path.suffix == '.json' and root is not None:
                try:
                    path = (path if path.is_absolute() else Path(root) / path).resolve()
                    if path.parent == (Path(root) / 'site/builds').resolve():
                        spec = json.loads(path.read_text())
                        name = spec.get('name') if isinstance(spec, dict) else None
                        if isinstance(name, str) and name and name not in ('.', '..'):
                            inferred_feature = name
                            identity = ('feature', name)
                except (OSError, ValueError):
                    pass
            if roof_specs:
                spec_features[identity] = inferred_feature
            else:
                feature = inferred_feature
    if roof_specs and feature is None and len(spec_features) == 1:
        feature = next(iter(spec_features.values()))
    # Only known positional-target commands can supply bare coordinates.
    # In particular, next --exclude-cell names a filter, not the charged target.
    if script_name == 'cell_registry.py' and _subcommand(script, argv) in {
            'reconcile', 'hold', 'dismiss-coverage', 'dismiss-clip-coverage',
            'dismiss-feature', 'dismiss-stream', 'restore-stream', 'note', 'approve'}:
        skip = False
        positional_only = False
        for arg in argv:
            if skip:
                skip = False
            elif arg == '--':
                positional_only = True
            elif re.fullmatch(r'-?\d+,-?\d+', arg):
                cells.add(_cell_id(arg))
            elif not positional_only and arg.startswith('--') and '=' not in arg and arg != '--fix':
                skip = True
    cell = next(iter(cells)) if len(cells) == 1 else None
    if script_name == 'roof_lint.py' and feature is None and not roof_specs:
        skip = False
        builds = []
        for arg in argv:
            if skip:
                skip = False
            elif arg == '--world':
                skip = True
            elif not arg.startswith('-'):
                builds.append(arg)
        if len(builds) == 1 and '--all' not in argv:
            feature = builds[0]
    return {'feature': feature, 'layer': layer, 'cell': cell}


def _subcommand(script, argv):
    """Identify command tokens, excluding world/feature/cell option values."""
    options_with_values = {'--world', '--root', '--cell', '--feature', '--plan',
                           '--owner', '--operation', '--ghost-ring', '--y'}
    commands = {
        'site_apply.py': {'run', 'recover', 'chain'},
        'site_patrol.py': {'sweep', 'views'},
        'cell_marker.py': MARKER_CELL_OPTIONS | {'--status'},
        'cell_registry.py': {'status', 'check', 'prepare', 'next', 'query', 'reconcile',
                             'note', 'approve', 'above-ghost', 'propose-features',
                             'duplicate-plans', 'hold', 'dismiss-coverage',
                             'dismiss-clip-coverage', 'dismiss-feature', 'dismiss-stream',
                             'restore-stream', 'verify'},
    }.get(Path(script).name, set())
    skip = False
    for arg in argv:
        if skip:
            skip = False
        elif arg in options_with_values:
            skip = True
        elif arg == '--':
            break
        else:
            option, separator, _value = arg.partition('=')
            if option in commands and (not separator or option in MARKER_CELL_OPTIONS):
                return option
    return None


def _save_path(root):
    try:
        raw = json.loads((root / 'config/world.json').read_text()).get('save_path')
    except (OSError, ValueError):
        return None
    return (root / Path(raw).expanduser()).resolve() if raw else None


def disk_snapshot(root, kind, *, errors=None):
    """Size only the declared folders, skipping saves, symlinks and region data.

    Never recurse into a configured save or a directory marked by level.dat;
    even a misplaced save under an output folder is excluded. Backup byte
    counts come from the writer's explicit ``record_backup`` call instead.
    Entries removed during the walk contribute zero; unreadable folders have
    unknown sizes (None), with details collected in the optional errors dict.
    """
    root = Path(root).resolve()
    save = _save_path(root)

    def size(path, folder):
        if path.name in ('.git', 'region', 'dimensions', 'DIM-1', 'DIM1'):
            return 0
        if save is not None and (path == save or save in path.parents):
            return 0
        try:
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode):
                return 0
            if stat.S_ISDIR(info.st_mode):
                try:
                    (path / 'level.dat').lstat()
                except FileNotFoundError:
                    pass
                else:
                    return 0
                total = 0
                for child in path.iterdir():
                    child_size = size(child, folder)
                    if child_size is None:
                        return None
                    total += child_size
                return total
            if path.suffix in ('.mca', '.mcr') or path.name.startswith('level.dat'):
                return 0
            return info.st_size if stat.S_ISREG(info.st_mode) else 0
        except FileNotFoundError:
            return 0
        except OSError as exc:
            if errors is not None:
                errors.setdefault(folder, []).append({'path': str(path.relative_to(root)),
                                                       'error': type(exc).__name__, 'errno': exc.errno})
            return None

    return {folder: size(root / folder, folder) for folder in DISK_FOLDERS[kind]}


def heavy_processes():
    """Count other processes using >=25% CPU or >=512 MiB RSS; None if unavailable."""
    try:
        result = subprocess.run(['ps', '-axo', 'pid=,pcpu=,rss='], capture_output=True,
                                text=True, check=True, timeout=2)
        return sum(int(pid) != os.getpid() and (float(cpu) >= 25 or int(rss) >= 524288)
                   for pid, cpu, rss in (line.split() for line in result.stdout.splitlines()))
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _usage():
    own = resource.getrusage(resource.RUSAGE_SELF)
    child = resource.getrusage(resource.RUSAGE_CHILDREN)
    return (own.ru_utime + child.ru_utime, own.ru_stime + child.ru_stime,
            int(max(own.ru_maxrss, child.ru_maxrss) * (1 if sys.platform == 'darwin' else 1024)))


class ScriptRun:
    """One brief row; downloads and backups are supplied by the producing code."""

    def __init__(self, script, argv, root, route):
        self.root, self.route = Path(root), route
        self.exit_status = 0
        self.row = {'type': 'script', 'run_id': uuid.uuid4().hex, 'time': _now(),
                    'parent_run_id': os.environ.get(_PARENT_ENV), 'pid': os.getpid(),
                    'script': Path(script).name,
                    'subcommand': _subcommand(script, argv),
                    'argv': list(argv), 'command': [sys.executable, str(script), *argv],
                    'cwd': str(Path.cwd()), 'actor': 'human-or-unknown',
                    'download_bytes': 0, 'backup_bytes': 0, 'load': heavy_processes()}
        path = log_path(root, **route)
        self.kind = path.parent.name if path.name != 'world.jsonl' else 'world'
        self.disk_errors = {'before': {}, 'after': {}}
        self.before = disk_snapshot(root, self.kind, errors=self.disk_errors['before'])
        self.started, self.cpu = time.perf_counter(), _usage()

    def download(self, byte_count, source=None):
        """Add received payload bytes; optionally name their source."""
        if byte_count < 0:
            raise ValueError('download bytes cannot be negative')
        self.row['download_bytes'] += int(byte_count)
        if source:
            self.row.setdefault('downloads', []).append({'source': source, 'bytes': int(byte_count)})

    def backup(self, byte_count):
        """Add sizes of the specific structure templates saved by this command."""
        if byte_count < 0:
            raise ValueError('backup bytes cannot be negative')
        self.row['backup_bytes'] += int(byte_count)

    def finish(self, exit_status):
        """Append exactly one script row after completion (including exceptions)."""
        cpu = _usage()
        after = disk_snapshot(self.root, self.kind, errors=self.disk_errors['after'])
        self.row.update(finished=_now(), wall_seconds=round(time.perf_counter() - self.started, 6),
                        user_seconds=round(max(0, cpu[0] - self.cpu[0]), 6),
                        system_seconds=round(max(0, cpu[1] - self.cpu[1]), 6),
                        peak_memory_bytes=cpu[2], exit_status=exit_status,
                        disk_bytes={key: None if value is None or after[key] is None else after[key] - value
                                    for key, value in self.before.items()})
        if any(self.disk_errors.values()):
            self.row['disk_errors'] = self.disk_errors
        append_row(self.root, self.row, **self.route)


def record_download(byte_count, source=None):
    """Attribute bytes to the active converted CLI; library-only calls do nothing."""
    if (run := _CURRENT.get()) is not None:
        run.download(byte_count, source)


def record_backup(byte_count):
    """Attribute explicit structure backup bytes; never size the Minecraft save."""
    if (run := _CURRENT.get()) is not None:
        run.backup(byte_count)


def record_deferred_groups(groups, *, unattended):
    """Retain deferred candidate names/counts in the active apply's run log."""
    if (run := _CURRENT.get()) is not None:
        rows = run.row.setdefault('deferred_groups', [])
        for item in groups:
            if item not in rows:
                rows.append(item)
        run.row['unattended'] = unattended


def record_journal_begin(journal_seq):
    """Roll an explicitly marked redo at its new Build's journal sequence."""
    if (run := _CURRENT.get()) is not None and run.row.get('action') == 'redo':
        try:
            roll_log(run.root, 'redo', journal_seq, **run.route)
        except (OSError, ValueError):
            pass


def record_structure_backup(name):
    """Stat exactly one newly saved NBT template, with no save traversal."""
    if (run := _CURRENT.get()) is None:
        return
    try:
        from structure_nbt import structure_file_path
        save = _save_path(run.root)
        if save is not None:
            run.backup(structure_file_path(save, name).stat().st_size)
    except (OSError, ValueError):
        pass


def take_action(argv):
    """Strip the wrapper-only redo marker, returning the action and library argv."""
    args = list(argv)
    own = args[:args.index('--')] if '--' in args else args
    action = _option(own, '--step-action')
    if action is not None:
        if action != 'redo':
            raise ValueError('--step-action only accepts redo')
        for i, arg in enumerate(own):
            if arg == '--step-action':
                del args[i:i + 2]
                break
            if arg.startswith('--step-action='):
                del args[i]
                break
    return action, args


@contextmanager
def script_run(script, argv=None, *, root=None, feature=None, layer=None, cell=None, action=None):
    """Wrap a CLI after world activation, preserving output and raised exceptions.

    No selected world means no logging. Logging I/O failures must not alter the
    command's stdout/stderr or exit status. Explicit append/lifecycle APIs raise
    their errors so their callers can report them. CPU includes waited children;
    peak RSS is the larger process high-water mark, not a simultaneous sum.
    """
    if root is None:
        import active_world
        root = active_world.WORLD_ROOT
    argv = list(sys.argv[1:] if argv is None else argv)
    route = route_args(script, argv, root=root)
    route.update({key: value for key, value in dict(feature=feature, layer=layer, cell=cell).items()
                  if value is not None})
    run = None
    try:
        if root is not None:
            run = ScriptRun(script, argv, root, route)
            if action:
                run.row['action'] = action
    except (OSError, ValueError):
        pass
    token = _CURRENT.set(run)
    parent = os.environ.get(_PARENT_ENV)
    if run is not None:
        os.environ[_PARENT_ENV] = run.row['run_id']
    status = 0
    try:
        from player_hop import player_hop_session
        with player_hop_session():
            yield run
    except BaseException as exc:
        status = (exc.code if isinstance(exc.code, int) else 0 if exc.code is None else 1) if isinstance(exc, SystemExit) else 130 if isinstance(exc, KeyboardInterrupt) else 1
        raise
    finally:
        _CURRENT.reset(token)
        if parent is None:
            os.environ.pop(_PARENT_ENV, None)
        else:
            os.environ[_PARENT_ENV] = parent
        if run is not None:
            try:
                run.finish(status or run.exit_status)
            except (OSError, ValueError):
                pass


def run_cli(script, callback, argv=None, *, root=None):
    """Log an integer-returning CLI while preserving its return/exception API."""
    result = None
    with script_run(script, argv, root=root) as run:
        result = callback()
        if run is not None:
            run.exit_status = result if isinstance(result, int) else 0
    return result


def lifecycle_main(argv=None):
    """Explicit lifecycle entry for skill-driven purge and feature id changes."""
    import argparse
    from script_env import add_world_arg, activate_world_from_args

    parser = argparse.ArgumentParser(description=__doc__)
    add_world_arg(parser)
    parser.add_argument('action', choices=('purge', 'redo', 'alias', 'dismiss'))
    parser.add_argument('--journal-seq', required=True, type=int)
    parser.add_argument('--feature')
    parser.add_argument('--layer', choices=LAYERS)
    parser.add_argument('--cell')
    parser.add_argument('--new-id')
    parser.add_argument('--reason', default='')
    args = parser.parse_args(argv)
    if args.journal_seq < 1:
        parser.error('--journal-seq must be positive')
    if args.action in ('alias', 'dismiss') and not args.feature:
        parser.error('alias/dismiss need --feature')
    if args.action == 'alias' and not args.new_id:
        parser.error('alias needs --new-id')
    if args.action == 'dismiss' and not args.reason.strip():
        parser.error('dismiss needs --reason')
    if args.layer and not args.cell:
        parser.error('--layer needs --cell')
    if not args.feature and not args.cell:
        parser.error('lifecycle action needs --feature or --cell')
    root = activate_world_from_args(args)
    if args.action == 'alias':
        alias_feature(root, args.feature, args.new_id, args.journal_seq)
    elif args.action == 'dismiss':
        dismiss_feature(root, args.feature, args.journal_seq, args.reason)
    else:
        roll_log(root, args.action, args.journal_seq, feature=args.feature,
                 layer=args.layer, cell=args.cell)
    return 0
