"""Read Claude transcripts and append costs without selecting a default world.

No transcript text is printed or copied into brief logs. The parser retains
merged content and tool results in memory for the optional audit-detail writer.
"""
from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import shlex

import step_log

TOKEN_FIELDS = ('input_tokens', 'cache_creation_input_tokens',
                'cache_read_input_tokens', 'output_tokens')


def _timestamp(value):
    try:
        return datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp()
    except (AttributeError, TypeError, ValueError):
        return None


def _iso(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat().replace('+00:00', 'Z')


def _merge_content(target, blocks):
    if not isinstance(blocks, list):
        return
    existing = {json.dumps(block, sort_keys=True) for block in target}
    for block in blocks:
        if isinstance(block, dict):
            key = json.dumps(block, sort_keys=True)
            if key not in existing:
                target.append(block)
                existing.add(key)


@dataclass
class Call:
    """One API call; split records retain every distinct content block."""
    message_id: str
    model: str = 'unknown'
    usage: dict = field(default_factory=dict)
    content: list = field(default_factory=list)
    results: dict = field(default_factory=dict)
    started: float | None = None
    finished: float | None = None
    cwd: str | None = None
    stop_reason: str | None = None
    turn: int = 0


@dataclass
class Transcript:
    """Parsed snapshot, including source records for future audit extraction."""
    path: Path
    calls: list = field(default_factory=list)
    pending_calls: list = field(default_factory=list)
    records: list = field(default_factory=list)
    invalid_lines: int = 0


def read_transcript(path):
    """Read a JSONL snapshot; tolerate missing files and unfinished records.

    Usage comes from the last usage-bearing record per message id, matching
    the saved reference method. Content is merged across all split records.
    Tool results retain their complete block and timestamp under ``results``.
    """
    transcript = Transcript(Path(path).expanduser().resolve())
    calls = {}
    results = {}
    turn = 0
    try:
        stream = transcript.path.open(encoding='utf-8', errors='replace')
    except OSError:
        return transcript
    with stream:
        for line in stream:
            try:
                row = json.loads(line)
            except (ValueError, UnicodeError):
                transcript.invalid_lines += 1
                continue
            if not isinstance(row, dict):
                continue
            if row.get('type') in ('assistant', 'user', 'attachment'):
                transcript.records.append(row)
            message = row.get('message')
            if not isinstance(message, dict):
                continue
            stamp = _timestamp(row.get('timestamp'))
            content = message.get('content')
            if row.get('type') == 'user' and (isinstance(content, str) or
                    isinstance(content, list) and any(
                        isinstance(block, dict) and block.get('type') != 'tool_result'
                        for block in content)):
                turn += 1
            if row.get('type') == 'assistant' and isinstance(message.get('id'), str):
                call = calls.setdefault(message['id'], Call(message['id'], turn=turn))
                if isinstance(message.get('model'), str) and message['model']:
                    call.model = message['model']
                if isinstance(message.get('usage'), dict):
                    call.usage = message['usage']
                _merge_content(call.content, message.get('content'))
                if stamp is not None:
                    call.started = min(call.started, stamp) if call.started is not None else stamp
                    call.finished = max(call.finished, stamp) if call.finished is not None else stamp
                if isinstance(row.get('cwd'), str) and row['cwd']:
                    call.cwd = row['cwd']
                if isinstance(message.get('stop_reason'), str):
                    call.stop_reason = message['stop_reason']
            if row.get('type') == 'user':
                content = message.get('content')
                for block in content if isinstance(content, list) else []:
                    if isinstance(block, dict) and block.get('type') == 'tool_result':
                        tool_id = block.get('tool_use_id')
                        if isinstance(tool_id, str):
                            result = results.setdefault(tool_id, {'content': [], 'finished': None})
                            _merge_content(result['content'], [block])
                            if stamp is not None:
                                previous = result['finished']
                                result['finished'] = max(previous, stamp) if previous is not None else stamp
    for call in calls.values():
        for block in call.content:
            if (block.get('type') == 'tool_use' and isinstance(block.get('id'), str)
                    and block['id'] in results):
                call.results[block['id']] = results[block['id']]
        # A record still streaming without usage is not yet a billable snapshot.
        if call.usage:
            transcript.calls.append(call)
        else:
            transcript.pending_calls.append(call)
    return transcript


@dataclass(frozen=True)
class Route:
    """Explicit world and one log target; a message is assigned only once."""
    root: Path
    feature: str | None = None
    layer: str | None = None
    cell: str | None = None

    def target(self):
        """Return the shared writer's routing arguments."""
        return {'feature': self.feature, 'layer': self.layer, 'cell': self.cell}


@dataclass
class Command:
    """An unexecuted shell command and its bounded tool invocation."""
    argv: list
    cwd: Path
    started: float | None
    finished: float | None
    tool_use_id: str
    message_id: str


def shell_commands(command, cwd):
    """Tokenize simple shell lists and cd prefixes, never evaluating shell code.

    Pipelines, substitutions, redirects, variables and background commands are
    deliberately omitted rather than guessed. Unknown shell syntax may leave
    costs at world scope and script actors unknown.
    """
    if not isinstance(command, str) or any(x in command for x in ('$', '`', '\\n<<')):
        return []
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=';&|<>()\n')
        lexer.whitespace = ' \t\r'
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        return []
    output, segment = [], []
    current = Path(cwd).expanduser().resolve()
    for token in [*tokens, ';']:
        if token not in (';', '&&', '\n'):
            segment.append(token)
            continue
        if segment:
            if segment[0] == 'cd' and len(segment) == 2:
                current = (current / segment[1]).resolve()
            elif not any(x in segment for x in ('|', '||', '&', '<', '>', '>>', '(', ')', '<<')):
                args = segment[:]
                if args[0] == 'env':
                    args.pop(0)
                while args and re.fullmatch(r'[A-Za-z_][A-Za-z_0-9]*=.*', args[0]):
                    args.pop(0)
                if args:
                    output.append((args, current))
            segment = []
    return output


def commands(transcript, cwd=None):
    """Return Bash tool invocations with matching result times when available."""
    output = []
    for call in [*transcript.calls, *transcript.pending_calls]:
        directory = call.cwd or cwd
        if not directory:
            continue
        for block in call.content:
            if block.get('type') != 'tool_use' or block.get('name') != 'Bash':
                continue
            value = block.get('input')
            if not isinstance(value, dict):
                continue
            tool_id = block.get('id')
            result = call.results.get(tool_id, {})
            for argv, command_cwd in shell_commands(value.get('command'), directory):
                output.append(Command(argv, command_cwd, call.started,
                                      result.get('finished'), tool_id, call.message_id))
    return output


def _world_options(argv):
    names = set()
    for index, arg in enumerate(argv):
        if arg.startswith('--world='):
            names.add(arg[len('--world='):])
        elif arg == '--world':
            names.add(argv[index + 1] if index + 1 < len(argv) else '')
    return names


def _world(name, worlds_dir):
    if not isinstance(name, str) or not name or name in ('.', '..') or '/' in name or '\\' in name:
        return None
    directory = Path(worlds_dir).resolve()
    root = (directory / name).resolve()
    return root if root.parent == directory and root.is_dir() else None


def _python_command(command):
    argv = command.argv
    executable = Path(argv[0]).name
    if re.fullmatch(r'python(?:\d+(?:\.\d+)*)?', executable):
        return len(argv) > 1 and argv[1].endswith('.py')
    return argv[0].endswith('.py')


def _command_route(command, worlds_dir):
    # Only actual argv flags count; quoted Python snippets and prose do not.
    names = _world_options(command.argv)
    if not _python_command(command) or len(names) != 1:
        return None
    root = _world(next(iter(names)), worlds_dir)
    if root is None:
        return None
    target = step_log.route_args(command.argv[0], command.argv[1:], root=root)
    try:
        step_log.log_path(root, **target)
    except (TypeError, ValueError):
        return Route(root)
    return Route(root, **target)


def choose_routes(transcript, command_list, worlds_dir, *, world=None,
                  feature=None, layer=None, cell=None, per_turn=False):
    """Choose one route per call, falling back to world for mixed targets.

    An explicit hook world authorizes its session's calls. Otherwise a call
    without commands inherits only a single unambiguous transcript target.
    Calls with no world evidence, or conflicting world evidence, are skipped.
    """
    explicit = _world(world, worlds_dir) if world is not None else None
    if world is not None and explicit is None:
        return {}
    by_call = {}
    blocked = set()
    for command in command_list:
        route = _command_route(command, worlds_dir)
        if (_python_command(command) and _world_options(command.argv)
                and (route is None or explicit is not None and route.root != explicit)):
            blocked.add(command.message_id)
        if route is not None:
            by_call.setdefault(command.message_id, set()).add(route)
    def default_route(candidates):
        roots = {route.root for route in candidates}
        return (next(iter(candidates)) if len(candidates) == 1 else
                Route(next(iter(roots))) if len(roots) == 1 else None)

    all_routes = set().union(*by_call.values()) if by_call else set()
    turn_routes = {}
    for call in transcript.calls:
        turn_routes.setdefault(call.turn, set()).update(by_call.get(call.message_id, set()))
    if explicit is not None:
        default = Route(explicit, feature, layer, cell)
        step_log.log_path(explicit, **default.target())
    else:
        default = default_route(all_routes)
    chosen = {}
    for call in transcript.calls:
        if call.message_id in blocked:
            continue
        candidates = by_call.get(call.message_id, set())
        roots = {route.root for route in candidates}
        if explicit is not None and roots and roots != {explicit}:
            continue
        if len(roots) > 1:
            continue
        if len(candidates) == 1:
            route = next(iter(candidates))
        elif candidates:
            route = Route(next(iter(roots)))
        else:
            route = (default_route(turn_routes[call.turn])
                     if per_turn and explicit is None else default)
        if route is not None:
            chosen[call.message_id] = route
    return chosen


def _normal_command(argv, cwd):
    if not isinstance(argv, list) or not argv or not all(isinstance(x, str) for x in argv):
        return None
    output = []
    for index, arg in enumerate(argv):
        if index == 0 and re.fullmatch(r'python(?:\d+(?:\.\d+)*)?', Path(arg).name):
            output.append('python')
        elif (index == 0 or arg.endswith('.py')) and not arg.startswith('-'):
            output.append(str((Path(cwd) / arg).resolve()))
        else:
            output.append(arg)
    return tuple(output)


def _matches(row, command, *, allow_open=False):
    started, finished = _timestamp(row.get('time')), _timestamp(row.get('finished'))
    command_end = command.finished
    if allow_open and command_end is None:
        command_end = float('inf')
    if None in (started, finished, command.started, command_end) or not row.get('cwd'):
        return False
    if Path(row['cwd']).resolve() != command.cwd:
        return False
    if not command.started <= started <= finished <= command_end:
        return False
    expected = _normal_command(row.get('command'), command.cwd)
    # site_apply can launch converted children after its -- separator.
    candidates = [command.argv]
    if '--' in command.argv:
        candidates.append(command.argv[command.argv.index('--') + 1:])
    return expected is not None and any(_normal_command(argv, command.cwd) == expected
                                        for argv in candidates)


def _log_rows(root):
    for path in sorted((root / 'steplog').rglob('*.jsonl')):
        if path.name.endswith('.llm.jsonl'):
            continue
        try:
            with path.open(encoding='utf-8') as stream:
                for line in stream:
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(row, dict):
                        yield path, row
        except OSError:
            continue


def _path_target(path):
    from urllib.parse import unquote

    stem = re.sub(r'\.reset-\d+$', '', path.stem)
    if path.parent.name == 'feature':
        return {'feature': unquote(stem)}
    if path.parent.name in (*step_log.LAYERS, 'cell'):
        return {'cell': stem, 'layer': None if path.parent.name == 'cell' else path.parent.name}
    return {}


@dataclass
class Ingestion:
    """Post-ingestion boundary for audit detail, including all chosen calls.

    ``written`` lists newly logged message ids; ``routes`` includes previous
    calls too, so a detail writer can repair an interrupted earlier ingestion.
    """
    transcript: Transcript
    transcript_id: str
    routes: dict
    written: list = field(default_factory=list)
    actor_tags: int = 0


def _competitors(payload, transcript):
    paths = set()
    if transcript.path.parent.name == 'subagents':
        paths.update(transcript.path.parent.glob('agent-*.jsonl'))
    else:
        paths.update((transcript.path.parent / transcript.path.stem / 'subagents').glob('agent-*.jsonl'))
    if payload.get('transcript_path'):
        paths.add(Path(payload['transcript_path']).expanduser().resolve())
    return [command for path in paths if path != transcript.path
            for command in commands(read_transcript(path), payload.get('cwd'))]


def record_hook(payload, *, worlds_dir, world=None, feature=None, layer=None, cell=None):
    """Ingest Stop/SubagentStop once per message, under the shared roll lock.

    No selected-world state or actor environment variable is consulted. Script
    attribution requires one matching completed tool call and one matching
    script run. Competing transcript commands leave attribution unknown.
    """
    event = payload.get('hook_event_name')
    if event not in ('Stop', 'SubagentStop'):
        return None
    subagent = event == 'SubagentStop'
    path = payload.get('agent_transcript_path' if subagent else 'transcript_path')
    if not isinstance(path, str) or not path:
        return None
    actor = payload.get('agent_type') if subagent else 'orchestrator'
    actor = actor if isinstance(actor, str) and actor else 'unknown-agent'
    agent_id = payload.get('agent_id') if subagent else None
    session_id = payload.get('session_id')
    transcript = read_transcript(path)
    identity = json.dumps([str(transcript.path), session_id, agent_id], separators=(',', ':'))
    transcript_id = hashlib.sha256(identity.encode()).hexdigest()
    command_list = commands(transcript, payload.get('cwd'))
    routes = choose_routes(transcript, command_list, worlds_dir, world=world,
                           feature=feature, layer=layer, cell=cell, per_turn=not subagent)
    result = Ingestion(transcript, transcript_id, routes)
    if not routes:
        return result
    competitors = _competitors(payload, transcript)
    # A late split block may refine a previous default route to another
    # explicitly named world. Deduplicate across those roots too, acquiring
    # locks in canonical order so concurrent multi-world hooks cannot deadlock.
    roots = sorted({route.root for route in routes.values()})
    with ExitStack() as stack:
        appenders = {root: stack.enter_context(step_log.transaction(root)) for root in roots}
        histories = {root: list(_log_rows(root)) for root in roots}
        seen = {message_id for rows in histories.values() for _, row in rows
                if row.get('type') == 'llm'
                for message_id in row.get('message_ids', [])}
        for root in roots:
            append = appenders[root]
            rows = histories[root]
            groups = {}
            for call in transcript.calls:
                route = routes.get(call.message_id)
                if route is not None and route.root == root and call.message_id not in seen:
                    groups.setdefault((route, call.model), []).append(call)
            for (route, model), calls in groups.items():
                starts = [call.started for call in calls if call.started is not None]
                ends = [call.finished for call in calls if call.finished is not None]
                row = {'type': 'llm', 'actor': actor, 'agent_id': agent_id,
                       'session_id': session_id, 'transcript_id': transcript_id,
                       'message_ids': [call.message_id for call in calls], 'model': model,
                       'api_calls': len(calls), 'time': _iso(min(starts)) if starts else None,
                       'finished': _iso(max(ends)) if ends else None,
                       'wall_seconds': max(ends) - min(starts) if starts and ends else None,
                       'load': step_log.heavy_processes()}
                for key in TOKEN_FIELDS:
                    row[key] = sum(call.usage.get(key, 0) for call in calls
                                   if isinstance(call.usage.get(key, 0), int)
                                   and call.usage.get(key, 0) >= 0)
                append(row, **route.target())
                result.written.extend(row['message_ids'])
                seen.update(row['message_ids'])
            tagged = {row.get('run_id') for _, row in rows if row.get('type') == 'actor'}
            scripts = [(path, row) for path, row in rows if row.get('type') == 'script'
                       and isinstance(row.get('run_id'), str)]
            matches = {}
            for path, row in scripts:
                if row['run_id'] in tagged or row.get('actor') not in (None, 'human-or-unknown'):
                    continue
                matching = [command for command in command_list if _matches(row, command)]
                # Multiple segments of the same Bash call still have one actor.
                unique = {command.tool_use_id: command for command in matching}
                if len(unique) == 1 and not any(_matches(row, command, allow_open=True)
                                                for command in competitors):
                    matches[row['run_id']] = (path, row, next(iter(unique.values())))
            for run_id, (path, row, command) in matches.items():
                # Same command appearing twice in this tool interval is ambiguous.
                same = [other for _, other in scripts if _matches(other, command)
                        and _normal_command(other.get('command'), command.cwd)
                        == _normal_command(row.get('command'), command.cwd)]
                if len(same) != 1:
                    continue
                append({'type': 'actor', 'run_id': run_id, 'actor': actor,
                        'agent_id': agent_id, 'session_id': session_id,
                        'transcript_id': transcript_id, 'tool_use_id': command.tool_use_id,
                        'time': datetime.now(timezone.utc).isoformat()}, **_path_target(path))
                result.actor_tags += 1
    return result
