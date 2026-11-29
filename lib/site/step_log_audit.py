"""Optional per-turn metadata and image references; never retain image payloads."""
from __future__ import annotations

from contextlib import ExitStack
import argparse
import base64
import binascii
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile

import step_log
from step_log_transcript import TOKEN_FIELDS, _iso, _log_rows

LEVELS = ('brief', 'audit')
MAX_IMAGE_FILE_BYTES = 32 * 1024 * 1024
_DATA_URL = re.compile(r'data:image/[^;,\s]+;base64,([A-Za-z0-9+/=\s]*)')


def get_level(root):
    """Read this world's explicit level; absent or invalid settings mean brief."""
    try:
        settings = json.loads((Path(root) / 'config/step-log.json').read_text())
        level = settings.get('level') if isinstance(settings, dict) else None
        return level if level in LEVELS else 'brief'
    except (OSError, ValueError):
        return 'brief'


def set_level(root, level):
    """Atomically persist an explicit world's level under the common log lock."""
    if level not in LEVELS:
        raise ValueError('step log level must be brief or audit')
    path = Path(root) / 'config/step-log.json'
    with step_log.transaction(root):
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent,
                                             prefix='.step-log-', delete=False) as stream:
                temporary = Path(stream.name)
                json.dump({'level': level}, stream)
                stream.write('\n')
                stream.flush()
                os.fsync(stream.fileno())
            temporary.replace(path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
    return level


def level_main(argv=None):
    """Show or set a level before a build; require explicit world activation."""
    from script_env import add_world_arg, activate_world_from_args

    parser = argparse.ArgumentParser(description=__doc__)
    add_world_arg(parser)
    parser.add_argument('action', choices=('level',))
    parser.add_argument('level', nargs='?', choices=LEVELS)
    args = parser.parse_args(argv)
    root = activate_world_from_args(args)
    print(set_level(root, args.level) if args.level else get_level(root))
    return 0


def _size(value):
    # Keep ordinary Unicode literal, but JSON-escape lone surrogate code points.
    return len(json.dumps(value, ensure_ascii=False, separators=(',', ':'),
                          sort_keys=True).encode('utf-8', errors='backslashreplace'))


def _images(value, location=''):
    """Yield explicit image blocks with their JSON location, including nested results."""
    if isinstance(value, dict):
        if value.get('type') in ('image', 'image_url', 'input_image'):
            yield value, location
            return
        # Some attachment records carry a file image without an API image block.
        if value.get('type') == 'attachment':
            attachment = value.get('attachment')
            if isinstance(attachment, dict) and attachment.get('type') == 'image':
                yield attachment, location + '/attachment'
                return
        for key, child in value.items():
            key = key.replace('~', '~0').replace('/', '~1')
            yield from _images(child, f'{location}/{key}')
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from _images(child, f'{location}/{index}')


def _image_ref(block, location, transcript, cwd, command=None, file_hint=None):
    source = block.get('source')
    source = source if isinstance(source, dict) else {}
    url = block.get('image_url', block.get('url'))
    if isinstance(url, dict):
        url = url.get('url')
    url = source.get('url', url)
    data = source.get('data', block.get('data'))
    if isinstance(url, str) and url.startswith('data:'):
        match = _DATA_URL.fullmatch(url)
        data = match.group(1) if match else None
        encoding = 'base64' if match else 'unsupported'
    else:
        encoding = source.get('type')
    path = source.get('path', block.get('path', block.get('file_path', block.get('filePath', file_hint))))
    cwd = cwd if isinstance(cwd, str) else None
    ref = {'source': None, 'location': f'{transcript.path}#records/{location}',
           'producing_command': command, 'size_bytes': None, 'sha256': None,
           'status': 'unsupported'}
    if isinstance(path, str) and path and not path.startswith('data:'):
        ref['source'] = path
    if isinstance(data, str) and (encoding in (None, 'base64') or source.get('type') == 'base64'):
        try:
            payload = base64.b64decode(''.join(data.split()), validate=True)
            ref.update(size_bytes=len(payload), sha256=hashlib.sha256(payload).hexdigest(),
                       status='embedded')
        except (ValueError, binascii.Error):
            ref['status'] = 'invalid-base64'
    elif ref['source'] is not None:
        # Only explicitly named local files: no downloads or guessed output names.
        if '://' in path or (not Path(path).is_absolute() and not cwd):
            ref['status'] = 'unsupported-path'
        else:
            image_path = Path(path).expanduser()
            if not image_path.is_absolute():
                image_path = Path(cwd) / image_path
            try:
                info = image_path.stat()
                if not stat.S_ISREG(info.st_mode):
                    ref['status'] = 'non-regular-file'
                    return ref
                if info.st_size > MAX_IMAGE_FILE_BYTES:
                    ref.update(size_bytes=info.st_size, status='file-too-large')
                    return ref
                # A path can change after stat: nonblocking open prevents a
                # replacement FIFO from hanging, and fstat checks the opened file.
                descriptor = os.open(image_path, os.O_RDONLY | os.O_NONBLOCK)
                digest, size = hashlib.sha256(), 0
                with os.fdopen(descriptor, 'rb', buffering=0) as stream:
                    info = os.fstat(stream.fileno())
                    if not stat.S_ISREG(info.st_mode):
                        ref['status'] = 'non-regular-file'
                        return ref
                    if info.st_size > MAX_IMAGE_FILE_BYTES:
                        ref.update(size_bytes=info.st_size, status='file-too-large')
                        return ref
                    while chunk := stream.read(min(1024 * 1024, MAX_IMAGE_FILE_BYTES + 1 - size)):
                        digest.update(chunk)
                        size += len(chunk)
                        if size > MAX_IMAGE_FILE_BYTES:
                            # Growth during reading: exact size is unknown and
                            # a digest over only a prefix would be misleading.
                            ref['status'] = 'file-too-large'
                            return ref
                ref.update(size_bytes=size, sha256=digest.hexdigest(), status='file')
            except (OSError, ValueError):
                ref['status'] = 'missing-file'
    elif isinstance(url, str) and not url.startswith('data:'):
        ref.update(source=url, status='remote-unfetched')
    elif isinstance(url, str):
        ref['status'] = 'unsupported-data-url'
    return ref


def _tools(call):
    tools = []
    for block in call.content:
        if block.get('type') != 'tool_use':
            continue
        value = block.get('input')
        value = value if isinstance(value, dict) else {}
        name = block.get('name')
        command = value.get('command', value.get('cmd'))
        command = command if isinstance(command, str) else None
        files = []
        if isinstance(name, str) and ('read' in name.lower() or 'view_image' in name.lower()):
            for key in ('file_path', 'path', 'file'):
                if isinstance(value.get(key), str):
                    files.append(value[key])
        tool_id = block.get('id')
        result = call.results.get(tool_id, {}) if isinstance(tool_id, str) else {}
        tools.append({'id': tool_id, 'name': name, 'command': command, 'files_read': files,
                      'result_size_bytes': _size(result['content']) if 'content' in result else None,
                      'finished': _iso(result['finished']) if result.get('finished') is not None else None})
    return tools


def _turn_rows(ingestion, selected_ids):
    transcript = ingestion.transcript
    all_calls = [*transcript.calls, *transcript.pending_calls]
    by_id = {call.message_id: call for call in all_calls}
    tool_owners = {block.get('id'): call for call in all_calls for block in call.content
                   if block.get('type') == 'tool_use' and isinstance(block.get('id'), str)}
    rows = {}
    for number, call in enumerate(transcript.calls, 1):
        if call.message_id not in selected_ids:
            continue
        rows[call.message_id] = {'type': 'llm_turn', 'message_id': call.message_id,
                                'transcript_id': ingestion.transcript_id, 'turn': number,
                                'prompt_turn': call.turn, 'model': call.model,
                                'time': _iso(call.started) if call.started is not None else None,
                                'finished': _iso(call.finished) if call.finished is not None else None,
                                'stop_reason': call.stop_reason, 'tools': _tools(call),
                                'images': [], 'pending_tools': [],
                                **{key: call.usage.get(key) if isinstance(call.usage.get(key), int)
                                   and call.usage[key] >= 0 else None for key in TOKEN_FIELDS}}
    if not rows:
        return rows
    # Incoming user/attachment images belong to the next completed API call.
    # Tool-result images stay with the tool's producing call. A usage-free
    # streaming call is metadata on the snapshot's last completed call, never
    # a row. Placement must not change when repairing only a subset of rows.
    next_call = None
    next_by_record = {}
    for index in range(len(transcript.records) - 1, -1, -1):
        record = transcript.records[index]
        message = record.get('message')
        message = message if isinstance(message, dict) else {}
        if (record.get('type') == 'assistant' and isinstance(message.get('id'), str)
                and message['id'] in by_id and by_id[message['id']].usage):
            next_call = message['id']
        next_by_record[index] = next_call
    last_call = transcript.calls[-1].message_id
    seen_images = set()
    payloads = set()
    for index, record in enumerate(transcript.records):
        message = record.get('message')
        message = message if isinstance(message, dict) else {}
        for block, location in _images(record):
            owner, command, hint, result_id = None, None, None, None
            current = record
            for part in location.strip('/').split('/'):
                part = part.replace('~1', '/').replace('~0', '~')
                if isinstance(current, dict) and current.get('type') == 'tool_result':
                    result_id = current.get('tool_use_id')
                    owner = tool_owners.get(result_id) if isinstance(result_id, str) else None
                current = current[int(part)] if isinstance(current, list) else current.get(part)
            if (owner is None and record.get('type') == 'assistant'
                    and isinstance(message.get('id'), str)):
                owner = by_id.get(message.get('id'))
            if owner is not None:
                target = owner.message_id if owner.usage else last_call
            else:
                target = next_by_record[index]
            if target not in rows:
                continue
            if owner:
                for tool in _tools(owner):
                    if tool['id'] == result_id:
                        command = tool['command']
                        hint = tool['files_read'][0] if len(tool['files_read']) == 1 else None
            ref = _image_ref(block, f'{index}{location}', transcript,
                             owner.cwd if owner else record.get('cwd'), command, hint)
            # Split/duplicate native records are the same occurrence; distinct
            # tools or different assistant calls seeing the same image remain distinct.
            occurrence = None
            if owner is None:
                # Native record IDs identify split/replayed records. Without an
                # ID, identical user records can be distinct image occurrences.
                native_id = record.get('uuid', message.get('id'))
                occurrence = ('native', native_id) if isinstance(native_id, str) else ('record', index)
            key = (target, owner.message_id if owner else None, result_id, occurrence, location,
                   hashlib.sha256(json.dumps(block, sort_keys=True).encode()).hexdigest(), command)
            if key not in seen_images:
                rows[target]['images'].append(ref)
                seen_images.add(key)
            for source in (block, block.get('source')):
                if isinstance(source, dict) and isinstance(source.get('data'), str):
                    # Invalid strings contain no decoded image bytes; treating
                    # a tiny one as a global substring would corrupt metadata.
                    if ref['status'] == 'embedded':
                        payloads.add(source['data'])
    for call in transcript.pending_calls:
        tools = _tools(call)
        if tools and last_call in rows:
            rows[last_call]['pending_tools'].append({'message_id': call.message_id, 'tools': tools})
    # Metadata can itself contain a data URL (for example a producing command).
    # Remove known inline payloads before returning any persistable object.
    def safe(value):
        if isinstance(value, str):
            value = _DATA_URL.sub('[image-data-omitted]', value)
            for payload in payloads:
                if payload:
                    value = value.replace(payload, '[image-data-omitted]')
            return value
        if isinstance(value, list):
            return [safe(child) for child in value]
        if isinstance(value, dict):
            return {key: child if key == 'sha256' else safe(child) for key, child in value.items()}
        return value
    return safe(rows)


def write_audit(ingestion):
    """Copy metadata once per native ID, repairing interrupted brief/detail writes.

    Brief rows determine the retained destination, including rolled history.
    Their native IDs are authoritative across copied/resumed transcript paths.
    All scoped world locks are held in canonical order, matching brief ingestion.
    """
    if ingestion is None or not ingestion.routes:
        return 0
    roots = sorted({route.root for route in ingestion.routes.values()})
    with ExitStack() as stack:
        for root in roots:
            stack.enter_context(step_log.transaction(root))
        enabled = {root for root in roots if get_level(root) == 'audit'}
        if not enabled:
            return 0
        seen, destinations = set(), {}
        for root in roots:
            for path, summary in _log_rows(root):
                ids = summary.get('message_ids')
                if summary.get('type') == 'llm' and isinstance(ids, list):
                    for message_id in ids:
                        if not isinstance(message_id, str):
                            continue
                        destinations.setdefault(message_id, (root, path, summary))
            for path in (root / 'steplog').rglob('*.llm.jsonl'):
                try:
                    for line in path.read_text().splitlines():
                        try:
                            row = json.loads(line)
                            if isinstance(row, dict) and isinstance(row.get('message_id'), str):
                                seen.add(row['message_id'])
                        except ValueError:
                            continue
                except OSError:
                    continue
        selected = {message_id for message_id, destination in destinations.items()
                    if message_id not in seen and destination[0] in enabled}
        if not selected:
            return 0
        rows = _turn_rows(ingestion, selected)
        written = 0
        for message_id, row in rows.items():
            destination = destinations.get(message_id)
            if message_id in seen or destination is None or destination[0] not in enabled:
                continue
            _, path, summary = destination
            for key in ('actor', 'agent_id', 'session_id'):
                row[key] = summary.get(key)
            # The shared transaction already owns the roll/append lock.
            step_log._append(path.with_suffix('.llm.jsonl'), row)
            seen.add(message_id)
            written += 1
        return written
