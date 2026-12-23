"""Brief terminal output for builder dry runs; the full report goes to a file (task 691).

The brief form is made by folding and hiding known detail lines. Any line it does
not recognise is printed as it is, and a line saying ``WARNING`` is never folded.
Refusals go to stderr or raise, so they are not touched.
"""
from __future__ import annotations

import io
import re
import sys
from collections import Counter
from contextlib import contextmanager, redirect_stdout
from pathlib import Path

WINDOWS = re.compile(r'^(\S+) face ([NSEW]): windows intended=(\d+) selected=(\d+) \([\d.]+%\) '
                     r'panes=(\d+) solid-glass=(\d+) omitted=(\d+)(?: \((.*)\))?$')
GLAZED = re.compile(r'^(\S+) face ([NSEW]) storey \d+: glazed \d+/\d+ \((\d+)%\)(?: — (.+))?$')
CELL = re.compile(r'^  cell (-?\d+,-?\d+): ')
# Detail that carries no warning: supporting figures and states that are in order.
HIDDEN = tuple(re.compile(p) for p in (
    r'^  candidates by colour distance: ',
    r'^  hue check agrees: ',
    r'^    evidence: (\w+=(present|waived)(, |; ))+validation=\w+$',
    r'^    journal: plan=[\w-]+ apply=(landed|none)$',
))
RECORD = '  record: python3 scripts/roof_colour.py record '


def _windows_line(label: str, faces: list) -> str:
    reasons = Counter()
    for match in faces:
        # A reason can itself hold ", " ("unbounded opening: jamb, sill").
        for key, count in re.findall(r'(.+?)=(\d+)(?:, |$)', match[8] or ''):
            reasons[key] += int(count)
    counts = ', '.join(f'{m[2]} {m[4]}/{m[3]}' for m in faces)
    panes, solid, omitted = (sum(int(m[i]) for m in faces) for i in (5, 6, 7))
    why = ', '.join(f'{k}={v}' for k, v in sorted(reasons.items()))
    return (f'{label} windows selected/intended: {counts}; panes={panes} solid-glass={solid} '
            f'omitted={omitted}' + (f' ({why})' if why else ''))


def _glazed_line(label: str, faces: dict) -> str:
    parts = [f'{face} {",".join(shares)}' + (f' ({note})' if note else '')
             for (face, note), shares in faces.items()]
    return f'{label} glazed % by storey, ground first: ' + '; '.join(parts)


def condense(text: str) -> str:
    """Brief form of a dry-run report.

    Per-face window and per-storey glazing lines fold into one line per building.
    Readiness gaps and warnings listed twice are printed once.

    @param text: full report
    @returns: brief report, ending in a newline when not empty
    """
    lines = text.splitlines()
    listed = {line[6:] for line in lines if line.startswith('    - ')}
    windows, glazed = {}, {}
    for line in lines:
        if 'WARNING' in line:
            continue
        if match := WINDOWS.match(line):
            windows.setdefault(match[1], []).append(match)
        elif match := GLAZED.match(line):
            glazed.setdefault(match[1], {}).setdefault((match[2], match[4]), []).append(match[3])
    out, seen, done = [], set(), set()
    cell, in_warnings, skip_clear = None, False, False
    for at, line in enumerate(lines):
        if skip_clear:
            skip_clear = False
            continue
        if line.startswith('  warnings ('):
            in_warnings = True
        elif in_warnings and line.startswith('    - '):
            if line[6:] in seen:
                if not out[-1].endswith(' (shown above)') and out[-1].startswith('  warnings ('):
                    out[-1] += ' (shown above)'
                continue
        else:
            in_warnings = False
        seen.add(line)
        if 'WARNING' in line:
            out.append(line)
            continue
        if match := CELL.match(line):
            cell = match[1]
        if line.startswith('    gap: ') and f'{cell}: {line[9:]}' in listed:
            continue
        if line.startswith('  site lock: '):
            entry, after = line[13:], lines[at + 1] if at + 1 < len(lines) else ''
            if after.startswith('    clear: '):
                entry += f' [clear: {after[11:]}]'
            if entry in listed:
                skip_clear = after.startswith('    clear: ')
                continue
        if match := WINDOWS.match(line):
            if ('w', match[1]) not in done:
                done.add(('w', match[1]))
                out.append(_windows_line(match[1], windows[match[1]]))
            continue
        if match := GLAZED.match(line):
            if ('g', match[1]) not in done:
                done.add(('g', match[1]))
                out.append(_glazed_line(match[1], glazed[match[1]]))
            continue
        if line.startswith(RECORD):
            out.append('  record command: in the full output')
            continue
        if any(p.match(line) for p in HIDDEN):
            continue
        out.append(line)
    return ''.join(f'{line}\n' for line in out)


def _save(path: Path, text: str) -> str:
    """Write the full report, keeping the one it replaces beside it.

    @returns: a note for the closing line
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    note = ''
    if path.is_file():
        previous = path.read_text(encoding='utf-8')
        if previous == text:
            note = ' (unchanged since the previous dry run)'
        else:
            before = path.with_suffix('.prev.txt')
            before.write_text(previous, encoding='utf-8')
            note = f' (differs from the previous dry run: {before.name})'
    path.write_text(text, encoding='utf-8')
    return note


@contextmanager
def brief_report(path):
    """Collect what is printed inside, save it whole to ``path`` and print the brief form.

    The brief form is printed also when the block raises, ahead of the error. If the
    file cannot be written, the full report is printed.

    @param path: file for the full report (``.txt``)
    """
    buffer = io.StringIO()
    try:
        with redirect_stdout(buffer):
            yield
    finally:
        full = buffer.getvalue()
        try:
            note = _save(Path(path), full)
        except (OSError, RuntimeError) as exc:  # RuntimeError: no world selected
            sys.stdout.write(full)
            print(f'full output not saved: {exc}')
        else:
            try:
                shown = condense(full)
            except Exception as exc:  # warnings and refusals matter more than the brief form
                shown = f'{full}brief form failed ({exc!r}); printed whole\n'
            sys.stdout.write(shown)
            print(f'full output: {path}{note}; --full prints it')
        sys.stdout.flush()
