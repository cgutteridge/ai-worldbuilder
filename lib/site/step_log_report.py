"""Read-only cost ledger over append-only step logs, including rolled history."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime
import json
import math
from pathlib import Path
import re
import shlex

from step_log import COVERED_SCRIPTS

TOKENS = ('input_tokens', 'cache_creation_input_tokens', 'cache_read_input_tokens', 'output_tokens')
REFERENCE = {
    'source': 'docs/plans/cost-audit-reference-run-tokens-2026-11-25.md',
    'agents': dict(api_calls=429, input_tokens=884, cache_creation_input_tokens=1824159,
                   cache_read_input_tokens=27275213, output_tokens=104368),
    'orchestrator': dict(api_calls=225, input_tokens=580, cache_creation_input_tokens=850755,
                         cache_read_input_tokens=43712214, output_tokens=150510),
}


def _number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else None


def _stamp(value):
    try:
        return datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp()
    except (AttributeError, TypeError, ValueError, OverflowError):
        return None


def _interval(row, active=False):
    start, end = _stamp(row.get('time')), _stamp(row.get('finished'))
    if start is None or end is None or end < start:
        return None
    if active:
        wall = _number(row.get('wall_seconds'))
        if wall is None or wall < 0:
            return None
        start = max(start, end - wall)
    return start, end


def _union(intervals):
    merged = []
    for start, end in sorted(x for x in intervals if x is not None):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return merged


def _duration(intervals):
    return sum(end - start for start, end in _union(intervals))


def _sum_known(rows, key):
    values = [_number(row.get(key)) for row in rows]
    return sum(values) if values and all(v is not None for v in values) else None


def read_rows(root):
    """Read ledger files only, retaining reset history and malformed-line warnings."""
    rows, warnings = [], []
    base = Path(root) / 'steplog'
    for path in sorted(base.glob('**/*.jsonl')):
        if path.is_symlink() or re.search(r'\.llm(?:\.reset-\d+)?\.jsonl$', path.name):
            continue
        history = 'before-reset' if re.search(r'\.reset-\d+\.jsonl$', path.name) else 'current'
        try:
            lines = path.read_bytes().splitlines()
        except OSError as exc:
            warnings.append(f'{path.relative_to(base)}: {exc}')
            continue
        for line, raw in enumerate(lines, 1):
            try:
                row = json.loads(raw.decode('utf-8'))
                if not isinstance(row, dict):
                    raise ValueError('row is not an object')
            except ValueError as exc:
                warnings.append(f'{path.relative_to(base)}:{line}: {exc}'[:240])
                continue
            invalid_times = [key for key in ('time', 'finished')
                             if key in row and (not isinstance(row[key], str) or _stamp(row[key]) is None)]
            if invalid_times:
                warnings.append(f'{path.relative_to(base)}:{line}: invalid timestamp field(s): '
                                f'{", ".join(invalid_times)}'[:240])
            rows.append({**row, 'log_file': str(path.relative_to(base)),
                         'log_line': line, 'history': history})
    return rows, warnings


def _flags(row, evidence):
    value, reason = 'unknown', None
    if isinstance(evidence.get('script_equivalence'), str) and evidence['script_equivalence'].strip():
        value, reason = 'no-value', evidence['script_equivalence']
    elif (evidence.get('downstream_consumers') == [] and
          evidence.get('consumer_audit_complete') is True and evidence.get('consumer_audit_evidence')):
        value, reason = 'no-value', evidence['consumer_audit_evidence']
    candidate = evidence.get('candidate')
    if candidate not in ('cheaper', 'removable'):
        candidate = None
    if value == 'no-value':
        candidate = candidate or 'removable'
    quality = evidence.get('quality')
    if not (candidate and evidence.get('quality_by') == 'owner' and
            quality in ('better', 'worse', 'same')):
        quality = 'unknown' if candidate else 'not-requested'
    mechanical_evidence = evidence.get('mechanical_evidence')
    mechanical = evidence.get('mechanical') is True and bool(mechanical_evidence)
    if (row.get('type') == 'script' and row.get('command') and
            row.get('actor') not in ('script', 'human', 'human-or-unknown', None)):
        mechanical = True
        mechanical_evidence = 'Captured script command attributed to LLM actor; execution only, no claim about reasoning or replaceability'
    return dict(value_flag=value, value_evidence=reason, candidate=candidate,
                quality_flag=quality, mechanical=mechanical,
                mechanical_evidence=mechanical_evidence if mechanical else None)


def _totals(rows):
    scripts = [r for r in rows if r['type'] == 'script']
    counted = [r for r in scripts if r['resource_counted']]
    llms = [r for r in rows if r['type'] == 'llm' and r['tokens_counted']]
    disk_overlap, folder_end = False, {}
    intervals = sorted([(interval, row) for row in counted
                        if (interval := _interval(row, True)) is not None],
                       key=lambda item: item[0])
    for (start, end), row in intervals:
        folders = row.get('disk_bytes')
        if not isinstance(folders, dict):
            continue
        for folder in folders:
            if folder_end.get(folder, start) > start:
                disk_overlap = True
            folder_end[folder] = max(folder_end.get(folder, end), end)
    disk = [sum(r['disk_bytes'].values()) if isinstance(r.get('disk_bytes'), dict) and
            all(_number(v) is not None for v in r['disk_bytes'].values()) else None for r in counted]
    disk_sum = sum(disk) if disk and all(v is not None for v in disk) else None
    return dict(rows=len(rows), script_steps=len(scripts), llm_summaries=len(llms),
                active_wall_seconds=_duration([_interval(r, True) for r in scripts]) if scripts else None,
                active_intervals_missing=sum(_interval(r, True) is None for r in scripts),
                cpu_seconds=_sum_known(counted, 'cpu_seconds'),
                peak_memory_bytes=max((r['peak_memory_bytes'] for r in scripts if _number(r.get('peak_memory_bytes')) is not None), default=None),
                disk_growth_bytes=None if disk_overlap else disk_sum,
                observed_disk_delta_sum=disk_sum, disk_overlap_uncertain=disk_overlap,
                download_bytes=_sum_known(scripts, 'download_bytes'),
                backup_bytes=_sum_known(scripts, 'backup_bytes'),
                api_calls=None if any(r.get('tokens_partial_overlap') for r in rows) else _sum_known(llms, 'api_calls'),
                **{key: None if any(r.get('tokens_partial_overlap') for r in rows) else _sum_known(llms, key) for key in TOKENS})


def _clock(rows):
    measured = [r for r in rows if r.get('type') in ('script', 'llm')]
    spans = [x for r in measured if (x := _interval(r)) is not None]
    active = _union([_interval(r, True) for r in measured if r['type'] == 'script'])
    missing = sum(_interval(r, True) is None for r in measured if r['type'] == 'script')
    if not spans:
        return dict(machine_seconds=None, active_seconds=0, stall_seconds=None,
                    known_stalls=[], unknown_stall_seconds=None, active_intervals_missing=missing)
    first, last = min(x[0] for x in spans), max(x[1] for x in spans)
    stall = max(0, last - first - _duration(active))
    known, known_intervals = [], []
    for row in rows:
        interval = _interval(row)
        if row.get('type') != 'stall' or not interval or not row.get('cause'):
            continue
        a, b = max(first, interval[0]), min(last, interval[1])
        pieces = [(a, b)] if b > a else []
        for x, y in active:
            pieces = [(p, q) for s, e in pieces for p, q in ((s, min(e, x)), (max(s, y), e)) if q > p]
        known_intervals.extend(pieces)
        known.append({'cause': row['cause'], 'seconds': _duration(pieces)})
    return dict(machine_seconds=last - first, active_seconds=_duration(active), stall_seconds=stall,
                known_stalls=known, unknown_stall_seconds=max(0, stall - _duration(known_intervals)), active_intervals_missing=missing)


def build_report(root, *, tool_root=None):
    """Build a JSON-serializable report without mutating a world or judging quality."""
    raw, warnings = read_rows(root)
    tags, annotations = {}, {}
    # Append corrections order by timestamp, then stable file/line fallback.
    for row in sorted(raw, key=lambda r: (_stamp(r.get('time')) or 0, r['log_file'], r['log_line'])):
        if row.get('type') == 'actor' and row.get('run_id'):
            tags[row['run_id']] = row
        if row.get('type') == 'audit' and row.get('run_id'):
            annotations.setdefault(row['run_id'], {}).update(row)
    ledger, seen_runs, seen_messages = [], set(), set()
    for row in raw:
        if row.get('type') not in ('script', 'llm'):
            continue
        row = dict(row)
        row['active_wall_seconds'] = row.get('wall_seconds') if row['type'] == 'script' else None
        interval = _interval(row)
        row['machine_span_seconds'] = interval[1] - interval[0] if interval else None
        run = row.get('run_id')
        if row['type'] == 'script' and run in seen_runs:
            warnings.append(f'duplicate script run_id {run}; retained first row only')
            continue
        if run:
            seen_runs.add(run)
        if run in tags:
            tag = tags[run]
            for key in ('actor', 'agent_id', 'session_id', 'tool_use_id'):
                if key in tag:
                    row[key] = tag[key]
        row['actor'] = row.get('actor') or 'human-or-unknown'
        outcome = annotations.get(run, {}).get('outcome') or row.get('outcome')
        row['outcome'] = outcome if outcome in ('landed', 'failed', 'redone', 'no-op', 'observed') else (
            'failed' if row.get('exit_status') not in (None, 0) else
            'redone' if row.get('exit_status') == 0 and row.get('action') == 'redo' else
            'observed' if row.get('exit_status') == 0 else 'unknown')
        row.update(_flags(row, annotations.get(run, {})))
        if row['type'] == 'script':
            row['cpu_seconds'] = (row['user_seconds'] + row['system_seconds'] if
                                 all(_number(row.get(k)) is not None for k in ('user_seconds', 'system_seconds')) else None)
            row['tokens_counted'] = False
            row['token_total'] = None
        else:
            ids = row.get('message_ids', [])
            keys = set(ids)
            overlap = keys & seen_messages
            row['tokens_counted'] = not bool(overlap)
            row['tokens_partial_overlap'] = bool(overlap and overlap != keys)
            if overlap:
                warnings.append(f"{row['log_file']}:{row['log_line']}: duplicate/overlapping LLM message ids; tokens excluded, inspect ledger")
            if not keys:
                warnings.append(f"{row['log_file']}:{row['log_line']}: LLM token identity unknown; using summary once")
            seen_messages.update(keys)
            row['token_total'] = sum(row[k] for k in TOKENS) if all(_number(row.get(k)) is not None for k in TOKENS) else None
        ledger.append(row)
    scripts = {r['run_id']: r for r in ledger if r['type'] == 'script' and r.get('run_id')}
    for row in ledger:
        row['resource_counted'] = row['type'] == 'script'
        ancestor, visited = row.get('parent_run_id'), {row.get('run_id')}
        while ancestor in scripts:
            if ancestor in visited:
                warnings.append(f"cyclic parent_run_id for {row.get('run_id')}; resource totals uncertain")
                break
            visited.add(ancestor)
            row['resource_counted'] = False
            row['included_in_run_id'] = ancestor
            ancestor = scripts[ancestor].get('parent_run_id')
        if row.get('parent_run_id') and row['resource_counted']:
            warnings.append(f"missing parent {row['parent_run_id']}; child counted as observed")
    histories = {}
    for history in ('current', 'before-reset'):
        subset = [r for r in ledger if r['history'] == history]
        groups = {}
        for key in ('actor', 'outcome'):
            grouped = defaultdict(list)
            for row in subset:
                grouped[row[key]].append(row)
            groups[key] = {name: _totals(items) for name, items in sorted(grouped.items())}
        histories[history] = dict(totals=_totals(subset), by_actor=groups['actor'],
                                  by_outcome=groups['outcome'], clock=_clock([r for r in raw if r['history'] == history]))
    def top(key, kind):
        return sorted([r for r in ledger if r['type'] == kind and (kind != 'llm' or r['tokens_counted']) and _number(r.get(key)) is not None],
                      key=lambda r: r[key], reverse=True)[:10]
    for row in ledger:
        row['disk_growth_bytes'] = (sum(row['disk_bytes'].values()) if row['type'] == 'script' and
                                     isinstance(row.get('disk_bytes'), dict) and all(_number(v) is not None for v in row['disk_bytes'].values()) else None)
    tool_root = Path(tool_root) if tool_root else Path(__file__).resolve().parents[2]
    inventory = sorted(str(p.relative_to(tool_root)) for folder in ('scripts', 'shims')
                       for p in (tool_root / folder).glob('*.py') if not p.name.startswith(('test_', '_')))
    coverage = dict(converted=[p for p in inventory if Path(p).name in COVERED_SCRIPTS],
                    not_covered=[p for p in inventory if Path(p).name not in COVERED_SCRIPTS],
                    scope='Top-level scripts/*.py and shims/*.py excluding tests/private helpers; direct libraries, world-owned scripts and provider implementations are not covered entry points. Missing rows are not zero cost.')
    mechanical = [r for r in ledger if r['mechanical'] and r['actor'] not in ('script', 'human', 'human-or-unknown')]
    reference_total = {k: REFERENCE['agents'][k] + REFERENCE['orchestrator'][k] for k in ('api_calls', *TOKENS)}
    comparison = {history: {k: dict(observed=group['totals'][k], reference=reference_total[k],
                                   observed_fraction=group['totals'][k] / reference_total[k] if group['totals'][k] is not None else None)
                            for k in reference_total} for history, group in histories.items()}
    return dict(schema=1, ledger=ledger, events=[r for r in raw if r.get('type') not in ('script', 'llm')],
                history=histories, clock=_clock(raw), reference_comparison=comparison,
                mechanical_llm_steps=mechanical,
                mechanical_classification_unknown=sum(not r['mechanical'] for r in ledger),
                rework=[r for r in ledger if r['outcome'] in ('failed', 'redone', 'no-op')],
                top_ten=dict(tokens=top('token_total', 'llm'), active_wall=top('wall_seconds', 'script'),
                             disk_growth=top('disk_growth_bytes', 'script')),
                coverage=coverage, reference=REFERENCE, warnings=warnings,
                limitations=['Success exit status establishes observed execution; landed and no-op require explicit outcome evidence, while successful action=redo establishes redone.',
                             'Token summaries are session/model/route costs; script-level tokens remain unknown without turn attribution.',
                             'Nested ledger rows retain inclusive costs but only enclosing rows contribute CPU/disk totals; actor/outcome groups therefore assign inclusive resources to the enclosing actor/outcome.',
                             'Concurrent snapshots of the same disk folder cannot identify unique growth; totals are unknown when they overlap.',
                             'Mechanical LLM steps identify captured script invocations, not replaceable agent reasoning; their individual tokens remain unknown.',
                             'Active clock is the union of measured script intervals; LLM reasoning and unconverted commands remain unmeasured.',
                             'Reference tokens are whole-run figures; route scope and missing coverage prevent an automatic savings claim.'])


def markdown_report(report):
    """Render a portable Markdown ledger and the required audit roll-ups."""
    def table(headers, rows):
        def cell(v):
            if v is None:
                return 'unknown'
            return str(v).replace('|', '\\|').replace('\n', ' ')
        return '\n'.join(['| ' + ' | '.join(headers) + ' |', '| ' + ' | '.join('---' for _ in headers) + ' |',
                          *['| ' + ' | '.join(cell(v) for v in row) + ' |' for row in rows]])
    def name(row):
        command = row.get('command')
        return shlex.join(command) if isinstance(command, list) else row.get('purpose') or row.get('script') or f"LLM {row.get('model', 'unknown')}"
    def costs(row):
        return [row.get('run_id') or row.get('transcript_id'), row['history'], row['actor'], name(row),
                row.get('active_wall_seconds'), row.get('machine_span_seconds'), row.get('cpu_seconds'), row.get('peak_memory_bytes'),
                row.get('disk_growth_bytes'), row.get('download_bytes'), row.get('downloads'), row.get('download_authorized_by'), row.get('load'),
                row.get('input_tokens'), row.get('cache_creation_input_tokens'), row.get('cache_read_input_tokens'),
                row.get('output_tokens'), row.get('model'), row['outcome'], row['value_flag'], row['quality_flag']]
    parts = ['# Step cost audit', '## Mechanical steps performed by an LLM',
             table(['Step', 'Evidence', 'Tokens'], [[name(r), r['mechanical_evidence'], r['token_total']] for r in report['mechanical_llm_steps']]),
             f"Unclassified rows: {report['mechanical_classification_unknown']}. Script-level tokens are unknown unless independently attributed.",
             '## Rework', table(['Step', 'Outcome', 'History', 'Wall seconds', 'Tokens'],
                                     [[name(r), r['outcome'], r['history'], r.get('wall_seconds'), r['token_total']] for r in report['rework']])]
    for history, group in report['history'].items():
        parts += [f'## {history}', '```json', json.dumps(group, indent=2, sort_keys=True), '```']
    extra = [r for r in report['ledger'] if r.get('extra_work') == 'frontier ghost ground']
    parts += ['## Extra work: frontier ghost ground',
              table(['Step', 'Cell', 'Active wall seconds', 'Outcome'],
                    [[r.get('run_id'), r.get('cell'), r.get('wall_seconds'), r['outcome']] for r in extra])]
    parts += ['## Clock', '```json', json.dumps(report['clock'], indent=2), '```']
    for key, rows in report['top_ten'].items():
        parts += [f'## Top ten: {key}', table(['Step', 'History', 'Tokens', 'Active wall seconds', 'Disk bytes'],
                    [[name(r), r['history'], r['token_total'], r.get('wall_seconds') if r['type'] == 'script' else None, r['disk_growth_bytes']] for r in rows])]
    parts += ['## Reference run', '```json', json.dumps(dict(baseline=report['reference'], comparison=report['reference_comparison']), indent=2), '```', '## Ledger',
              table(['Step', 'History', 'Actor', 'Command/purpose', 'Active wall s', 'Span s', 'CPU s', 'Peak bytes', 'Disk bytes', 'Download bytes',
                     'Download provenance', 'Authorized by', 'Other heavy processes', 'Fresh', 'Cache create', 'Cache read', 'Output', 'Model', 'Outcome', 'Value', 'Quality'],
                    [costs(r) for r in report['ledger']]), '## Coverage', report['coverage']['scope'],
              'Converted: ' + ', '.join(report['coverage']['converted']),
              'Not covered: ' + ', '.join(report['coverage']['not_covered']), '## Limitations',
              *['- ' + s for s in report['limitations']], '## Warnings', *['- ' + s for s in report['warnings']]]
    return '\n\n'.join(parts) + '\n'
