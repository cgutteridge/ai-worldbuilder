#!/usr/bin/env python3
"""Opt-in local engineering-run measurements; no world or service required.

Set AI_WORLDBUILDER_RUN_METRICS_FILE to one JSONL file per run. Test/lock
spans are automatic. Record host-supplied role usage with `record`, then
read observed counts and explicit coverage gaps with `report`.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import contextmanager
import fcntl
import json
import math
import os
from pathlib import Path
import sys
import time
from uuid import uuid4

METRICS_ENV = 'AI_WORLDBUILDER_RUN_METRICS_FILE'
ROLES = ('coordinator', 'worker', 'reviewer')
_WARNED = set()


def _warn(target, exc):
    if str(target) not in _WARNED:
        _WARNED.add(str(target))
        print(f'run_metrics: measurement unavailable for {target}: {exc}', file=sys.stderr)


def configured_path():
    """Return the explicitly configured local ledger, or None when disabled."""
    value = os.environ.get(METRICS_ENV, '').strip()
    if not value:
        return None
    try:
        return Path(value).expanduser()
    except (RuntimeError, OSError) as exc:
        _warn(value, exc)
        return None


def emit(row, *, path=None):
    """Append one locked JSON line; return success, warning on optional failures."""
    target = Path(path) if path is not None else configured_path()
    if target is None:
        return False
    try:
        line = json.dumps({'version': 1, 'time': time.time(), **row}, allow_nan=False) + '\n'
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open('a', encoding='utf-8') as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            stream.write(line)
            stream.flush()
        return True
    except (OSError, ValueError, TypeError) as exc:
        _warn(target, exc)
        return False


@contextmanager
def measure(kind, **metadata):
    """Measure one suite or lock wait, preserving returns and exceptions."""
    state = {}
    path = configured_path()
    if path is None:
        yield state
        return
    identity = {'kind': kind, 'id': uuid4().hex, **metadata}
    started = time.monotonic()
    emit({'event': 'start', **identity}, path=path)
    try:
        yield state
    except BaseException as exc:
        code = 130 if isinstance(exc, KeyboardInterrupt) else (
            exc.code if isinstance(exc, SystemExit) and isinstance(exc.code, int) else 1)
        state.setdefault('exit_code', code)
        state.setdefault('outcome', 'error')
        raise
    finally:
        state.setdefault('exit_code', 0)
        state.setdefault('outcome', 'ok' if state['exit_code'] == 0 else 'failed')
        emit({'event': 'end', **identity, **state,
              'elapsed_seconds': time.monotonic() - started}, path=path)


@contextmanager
def suspend():
    """Keep test fixtures and their subprocesses out of the enclosing run ledger."""
    previous = os.environ.pop(METRICS_ENV, None)
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop(METRICS_ENV, None)
        else:
            os.environ[METRICS_ENV] = previous


def _nonnegative(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0


def read_rows(path):
    """Read a ledger strictly: malformed/incompatible rows cannot become zeros."""
    rows = []

    def require(condition):
        if not condition:
            raise ValueError('invalid measurement field')

    for number, line in enumerate(Path(path).read_text(encoding='utf-8').splitlines(), 1):
        try:
            row = json.loads(line)
            require(isinstance(row, dict) and row.get('version') == 1)
            require(_nonnegative(row['time']))
            if row['event'] == 'role':
                require(row['role'] in ROLES and isinstance(row['actor'], str) and row['actor'].strip())
                require(row['elapsed_seconds'] is None or _nonnegative(row['elapsed_seconds']))
                require(row['tokens'] is None or (type(row['tokens']) is int and row['tokens'] >= 0))
                require(row.get('task') is None or (type(row['task']) is int and row['task'] > 0))
            else:
                require(row['event'] in ('start', 'end') and row['kind'] in ('suite', 'lock'))
                require(isinstance(row['id'], str) and row['id'])
                if row['kind'] == 'suite':
                    require(row['scope'] in ('full', 'focused'))
                if row['event'] == 'end':
                    require(_nonnegative(row['elapsed_seconds']) and type(row['exit_code']) is int)
                    require(isinstance(row['outcome'], str))
        except (ValueError, KeyError, TypeError) as exc:
            raise ValueError(f'{path}:{number}: invalid measurement row') from exc
        rows.append(row)
    return rows


def summarize(rows):
    """Report observed work; incomplete spans and missing role usage stay unknown."""
    starts = {(r['kind'], r['id']): r for r in rows if r['event'] == 'start'}
    ends = {(r['kind'], r['id']): r for r in rows if r['event'] == 'end'}

    def spans(kind, scope=None):
        selected = {key: row for key, row in starts.items()
                    if key[0] == kind and (scope is None or row.get('scope') == scope)}
        finished = [ends[key] for key in selected if key in ends]
        observed = sum(r['elapsed_seconds'] for r in finished)
        incomplete = len(selected) - len(finished)
        return {'started': len(selected), 'finished': len(finished), 'incomplete': incomplete,
                'failed': sum(r['exit_code'] != 0 for r in finished),
                'elapsed_seconds': None if incomplete else observed,
                'observed_elapsed_seconds': observed,
                'outcomes': dict(Counter(r['outcome'] for r in finished))}

    latest_roles = {}
    for row in rows:
        if row['event'] == 'role':
            latest_roles[(row['role'], row['actor'], row.get('task'))] = row
    roles = {}
    for role in ROLES:
        selected = [r for r in latest_roles.values() if r['role'] == role]
        roles[role] = {'reports': len(selected)}
        for field in ('tokens', 'elapsed_seconds'):
            roles[role][field] = (sum(r[field] for r in selected)
                                  if selected and all(r[field] is not None for r in selected) else None)
    known_tokens = sum(r['tokens'] for r in latest_roles.values() if r['tokens'] is not None)
    complete_tokens = all(roles[role]['tokens'] is not None for role in ROLES)
    return {
        'coverage': 'observed events only; role durations are inclusive, not additive wall time',
        'observed_span_seconds': max(r['time'] for r in rows) - min(r['time'] for r in rows) if rows else None,
        'full_suites': spans('suite', 'full'), 'focused_suites': spans('suite', 'focused'),
        'lock_waits': spans('lock'), 'orphan_ends': len(set(ends) - set(starts)),
        'roles': roles, 'tokens': sum(roles[r]['tokens'] for r in ROLES) if complete_tokens else None,
        'known_token_subtotal': known_tokens,
        'missing_roles': [r for r in ROLES if not roles[r]['reports']],
        'unknown_token_reports': sum(r['tokens'] is None for r in latest_roles.values()),
    }


def nonnegative_seconds(value):
    """Parse a finite, nonnegative reported duration."""
    number = float(value)
    if not _nonnegative(number):
        raise argparse.ArgumentTypeError('duration must be finite and nonnegative')
    return number


def nonnegative_tokens(value):
    """Parse a nonnegative integer token count; omitted means unknown."""
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError('tokens must be nonnegative')
    return number


def main(argv=None):
    """Record supplied role usage or print a read-only JSON measurement report."""
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    record = commands.add_parser('record')
    record.add_argument('--file', type=Path, default=None)
    record.add_argument('--role', choices=ROLES, required=True)
    record.add_argument('--actor', required=True, help='chat/session/agent identity')
    record.add_argument('--task', type=int)
    record.add_argument('--elapsed-seconds', type=nonnegative_seconds)
    record.add_argument('--tokens', type=nonnegative_tokens)
    report = commands.add_parser('report')
    report.add_argument('--file', type=Path, default=None)
    args = parser.parse_args(argv)
    path = args.file or configured_path()
    if path is None:
        parser.error(f'supply --file or {METRICS_ENV}')
    if args.command == 'record':
        if not args.actor.strip():
            parser.error('--actor must name a chat/session/agent')
        if args.task is not None and args.task <= 0:
            parser.error('--task must be positive')
        if not emit({'event': 'role', 'role': args.role, 'actor': args.actor.strip(), 'task': args.task,
              'elapsed_seconds': args.elapsed_seconds, 'tokens': args.tokens,
              'method': 'reported' if args.tokens is not None else 'tokens unavailable'}, path=path):
            return 1
    else:
        try:
            print(json.dumps(summarize(read_rows(path)), indent=2))
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
