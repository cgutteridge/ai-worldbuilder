"""Cell-keyed spec files, and recovering what a recorded readiness stamp hashed (task 714).

Readiness hashed these files whole, so an entry for one cell staled every built
cell. A recorded stamp keeps only a file's hash, so an older version is accepted
only when its bytes can be produced again and hash to it.
"""
from __future__ import annotations

import hashlib
import itertools
import json
from pathlib import Path
import subprocess


# Keyed "tx,tz", and every reader takes its own cell's entry alone.
OWN_ENTRY_FILES = ('reference/decor-furniture.json', 'reference/supplement-roads.json',
                   'reference/trees-extra-crowns.json')
_HISTORY_LIMIT = 50


def relevant_row(name, raw, keep):
    """Identity row of the entries of a cell-keyed file that one cell reads.

    @param name: world-relative path
    @param raw: file bytes
    @param keep: ``keep(key, entry)``, whether the cell reads that entry
    @returns: ``(name, content id)``, None when the cell reads nothing, or the whole-file
      identity when the bytes are not a JSON object
    """
    from cell_readiness import content_id
    try:
        data = json.loads(raw)
    except ValueError:
        data = None
    if not isinstance(data, dict):
        return name, hashlib.sha256(raw).hexdigest()
    relevant = {key: entry for key, entry in data.items() if keep(key, entry)}
    return (name, content_id(relevant)) if relevant else None


def _without_last_entries(raw):
    """``raw`` (a JSON object) with its last 0, 1, 2 ... entries cut out, formatting kept."""
    yield raw
    decoder = json.JSONDecoder()
    try:
        text = raw.decode()
        if not isinstance(json.loads(text), dict):
            return
    except ValueError:
        return

    def skip(i):
        while i < len(text) and text[i] in ' \t\r\n':
            i += 1
        return i

    spans = []
    i = skip(skip(0) + 1)
    while text[i] != '}':
        start = i
        _, i = decoder.raw_decode(text, i)
        _, i = decoder.raw_decode(text, skip(skip(i) + 1))
        spans.append((start, i))
        i = skip(i)
        if text[i] == ',':
            i = skip(i + 1)
    for _, end in reversed(spans[:-1]):
        yield (text[:end] + text[spans[-1][1]:]).encode()
    yield from (b'{}', b'{}\n')


def committed_versions(root, name):
    """The file in the world's git history, newest first; empty without one."""
    git = ['git', '-C', str(root)]
    found = []
    try:
        log = subprocess.run([*git, 'log', f'-n{_HISTORY_LIMIT}', '--format=%H', '--', name],
                             capture_output=True, text=True, check=True, timeout=30).stdout
        for commit in log.split():
            shown = subprocess.run([*git, 'show', f'{commit}:./{name}'], capture_output=True, timeout=30)
            if shown.returncode == 0:
                found.append(shown.stdout)
    except (OSError, subprocess.SubprocessError):
        pass
    return found


def find_version(path, digest, history):
    """Bytes of a keyed file that hash to ``digest``: now, before later additions, or committed.

    @param path: the file as it is now
    @param digest: recorded sha256
    @param history: :func:`committed_versions`
    @returns: the bytes, or None when they cannot be produced
    """
    current = [path.read_bytes()] if Path(path).is_file() else []
    for version in itertools.chain(current, history):
        for raw in _without_last_entries(version):
            if hashlib.sha256(raw).hexdigest() == digest:
                return raw
    return None


def log_as_of(path, digest):
    """The leading lines of an append-only log whose bytes hash to ``digest``, or None.

    @param path: the log as it is now
    @param digest: recorded sha256
    @returns: list of byte lines
    """
    if not Path(path).is_file():
        return None
    lines = Path(path).read_bytes().splitlines(keepends=True)
    running = hashlib.sha256()
    for count, line in enumerate(lines, 1):
        running.update(line)
        if running.hexdigest() == digest:
            return lines[:count]
    return None
