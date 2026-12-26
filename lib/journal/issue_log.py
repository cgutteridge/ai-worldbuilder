"""Issues and snags (``registry/issues.json`` plus ``issues-closed.json``): evidence-backed cause tickets (task #120).

An **issue** is one hypothesised cause with one fix. A **snag** is one observation (your words, a
pic, a position, the elements it sits on) and exists only inside an issue; there is no loose snag.
Issues never block a cell and never steer ``cell_registry.py next``.

States: ``open`` -> ``fix-landed`` -> ``confirmed``, plus ``wontfix``.

* ``fix`` logs work on an issue (ticket, branch, summary, merge time, one **check** line per
  affected snag). A fix without check lines is refused.
* ``unfix`` keeps the fix log but marks it **withdrawn** (wrongly claimed); the issue returns to
  ``open`` if it was ``fix-landed`` on that fix.
* A fix id (``F-n``, per issue) is never reused: ``next_fix`` on the issue remembers numbers whose
  fixes were dropped by a snag move.
* ``hold --until #N`` parks an issue until system ticket ``#N`` is archived in ``tasks/done.json``;
  ``digest`` and ``sync`` skip held issues, and the digest says how many are held.
* A snag not judged fixed is **covered** by the last logged fix that has a check for it and is
  neither withdrawn nor judged, so different snags of one issue may be covered by different fixes.
* ``fix-landed`` is derived, never typed: every snag not judged fixed must be covered, and every
  element tagged on those snags must have a new *landed* build in the cell journal after its snag's
  fix merged (the latest of those merges for a shared element), with different content (blob hash)
  from the last build before it. A rerun with unchanged content is not a redesign.
* ``confirmed`` needs the owner's verdict: every snag ``fixed``. Anything less returns the issue to
  ``open`` with the named snags ``unresolved``.
"""
from __future__ import annotations

from copy import deepcopy
import fcntl
from functools import wraps
import json
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from atomic_json import write_json
from script_env import TOOL_ROOT  # noqa: E402

STATUSES = ('open', 'fix-landed', 'confirmed', 'wontfix')
ELEMENT_KINDS = ('feature', 'ground', 'trees', 'decor')
SOURCES = ('user', 'agent')
CONFIDENCES = ('confirmed', 'suspected')
RESOLUTIONS = (None, 'fixed', 'unresolved')
_STOP = frozenset(
    'a an and are as at be but by for from has have in is it its of on or so that the this to was '
    'with not no there these those they are were been into over under than then too very'.split())


class IssueError(Exception):
    """A refused issue operation (bad input or a rule broken); never swallowed."""


def issues_path(root: Path | str) -> Path:
    """Path of ``issues.json`` under a world root.

    @param root: world root
    @returns: path
    """
    return Path(root) / 'registry' / 'issues.json'


def image_dir(root: Path | str) -> Path:
    """Directory holding snag pictures.

    @param root: world root
    @returns: path
    """
    return Path(root) / 'registry' / 'issues' / 'img'


def now_iso() -> str:
    """Current UTC time, second precision, as the journal writes it.

    @returns: ``2026-10-26T03:08:49Z``
    """
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


class _IssueStore(dict):
    """An editable view plus its source records, used to refuse stale writes."""

    def __init__(self, live: dict, closed: dict | None):
        super().__init__(deepcopy(live))
        self.original_live = live
        self.original_closed = closed
        self.closed_ids = {i['id'] for i in closed['issues']} if closed is not None else set()
        if closed is not None:
            self['issues'].extend(deepcopy(closed['issues']))


def closed_path(root: Path | str) -> Path:
    """Path of the closed issue archive (distinct from legacy site/archive text).

    @param root: world root
    @returns: archive JSON path
    """
    return Path(root) / 'registry' / 'issues-closed.json'


def _read_store(path: Path, *, live: bool) -> dict:
    if path.exists():
        return json.loads(path.read_text(encoding='utf-8'))
    return ({'version': 1, 'next_issue': 1, 'next_snag': 1, 'issues': []}
            if live else {'version': 1, 'issues': []})


def load(root: Path | str, *, include_closed: bool = False) -> dict[str, Any]:
    """Load live issues, optionally including archived records for lookup/editing.

    Counters always come from the live file. Listing, digest and sync use only live issues.

    @param root: world root
    @param include_closed: include the archive (show, match and individual mutations)
    @returns: editable issue store
    """
    live = _read_store(issues_path(root), live=True)
    closed = _read_store(closed_path(root), live=False) if include_closed else None
    return _IssueStore(live, closed)


def _locked(operation):
    """Serialize issue mutations across local sessions, including picture allocation."""
    @wraps(operation)
    def run(root, *args, **kwargs):
        directory = Path(root) / 'registry'
        directory.mkdir(parents=True, exist_ok=True)
        with (directory / '.issues.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            return operation(root, *args, **kwargs)
    return run


def _image_moves(root: Path, issues: list[dict], *, closed: bool) -> list[tuple[Path, Path]]:
    """Validate managed image paths and update records before moving any files."""
    moves = []
    directory = 'img-closed' if closed else 'img'
    for issue in issues:
        for snag in issue['snags']:
            image = snag.get('image')
            if not image:
                continue
            rel = Path(image)
            if (len(rel.parts) != 3 or rel.parts[0] != 'issues'
                    or rel.parts[1] not in ('img', 'img-closed') or rel.name in ('.', '..')):
                raise IssueError(f"{snag['id']}: unsafe picture path {image!r}")
            source = root / 'registry' / rel
            target = root / 'registry' / 'issues' / directory / rel.name
            base = (root / 'registry').resolve()
            if (not source.parent.resolve().is_relative_to(base)
                    or not target.parent.resolve().is_relative_to(base) or source.is_symlink()):
                raise IssueError(f"{snag['id']}: picture escapes the registry ({image})")
            if source.resolve() == target.resolve():
                continue
            if not source.is_file():
                raise IssueError(f"{snag['id']}: picture missing ({image})")
            if target.exists():
                raise IssueError(f"{snag['id']}: picture destination already exists ({target})")
            moves.append((source, target))
            snag['image'] = f'issues/{directory}/{rel.name}'
    return moves


def save(root: Path | str, store: dict[str, Any]) -> None:
    """Re-read both files, move pictures, then atomically replace each JSON file.

    Mutating commands hold the issue lock across load/edit/save. A stale view is refused
    if another writer bypassed the lock. Write the destination before removing the source:
    interrupted transfers can leave duplicates (verify catches them), never a lost issue.
    """
    root = Path(root)
    live = _read_store(issues_path(root), live=True)
    closed = _read_store(closed_path(root), live=False)
    if isinstance(store, _IssueStore):
        if live != store.original_live or (store.original_closed is not None
                                          and closed != store.original_closed):
            raise IssueError('issue records changed while editing; reload and retry')
    closed_ids = getattr(store, 'closed_ids', set())
    archived = [i for i in store['issues'] if i['id'] in closed_ids
                and i['status'] in ('confirmed', 'wontfix')]
    active = [i for i in store['issues'] if i not in archived]
    # Live-only sync/save preserves the archive untouched.
    if not isinstance(store, _IssueStore) or store.original_closed is None:
        archived = closed['issues']
    if len({i['id'] for i in active + archived}) != len(active) + len(archived):
        raise IssueError('duplicate issue id across live and closed stores; run verify')
    snags = [s['id'] for i in active + archived for s in i['snags']]
    if len(set(snags)) != len(snags):
        raise IssueError('duplicate snag id across issue stores; run verify')
    moves = _image_moves(root, active, closed=False) + _image_moves(root, archived, closed=True)
    for source, target in moves:
        target.parent.mkdir(parents=True, exist_ok=True)
        source.replace(target)
    final_closed = {'version': closed.get('version', 1), 'issues': archived}
    final_live = {k: v for k, v in store.items() if k != 'issues'}
    final_live['issues'] = active
    issues_path(root).parent.mkdir(parents=True, exist_ok=True)
    # Archive destinations first; keep old closed sources until the live destination is durable.
    interim = {i['id']: i for i in closed['issues']}
    for issue in archived:
        interim.setdefault(issue['id'], issue)
    if list(interim.values()) != closed['issues']:
        write_json(closed_path(root), {'version': final_closed['version'], 'issues': list(interim.values())})
    write_json(issues_path(root), final_live)
    if closed_path(root).exists() and list(interim.values()) != archived:
        write_json(closed_path(root), final_closed)


@_locked
def archive(root: Path | str) -> int:
    """Move confirmed/wontfix issues and pictures to the registry archive.

    Structured issues and pictures stay together in the registry archive.

    @param root: world root
    @returns: number of issues newly archived
    """
    store = load(root, include_closed=True)
    moving = {i['id'] for i in store['issues'] if i['status'] in ('confirmed', 'wontfix')
              and i['id'] not in store.closed_ids}
    if moving:
        store.closed_ids.update(moving)
        save(root, store)
    return len(moving)


# --- elements -----------------------------------------------------------------------------------

def parse_element(spec: str) -> dict[str, Any]:
    """Parse ``feature:<plan>``, or ``ground|trees|decor:<tx,tz>``.

    @param spec: element spec
    @returns: ``{'kind', 'id'}`` for a feature, ``{'kind', 'cell'}`` for a layer
    @raises IssueError: on bad input
    """
    kind, _, rest = str(spec).partition(':')
    if kind not in ELEMENT_KINDS or not rest.strip():
        raise IssueError(f'bad element {spec!r}: use feature:<plan> or ground|trees|decor:<tx,tz>')
    if kind == 'feature':
        return {'kind': 'feature', 'id': rest.strip()}
    m = re.fullmatch(r'\s*(-?\d+)\s*,\s*(-?\d+)\s*', rest)
    if not m:
        raise IssueError(f'bad cell in element {spec!r}: use tx,tz')
    return {'kind': kind, 'cell': [int(m.group(1)), int(m.group(2))]}


def element_label(el: dict[str, Any]) -> str:
    """Plain label for an element.

    @param el: element dict
    @returns: e.g. ``feature q001_x`` or ``trees 48,-44``
    """
    if el['kind'] == 'feature':
        return f"feature {el['id']}"
    return f"{el['kind']} {el['cell'][0]},{el['cell'][1]}"


def _same_element(a: dict[str, Any], b: dict[str, Any]) -> bool:
    return element_label(a) == element_label(b)


# --- journal facts ------------------------------------------------------------------------------

def landed_builds(root: Path | str) -> list[dict[str, Any]]:
    """Landed, not-undone build entries of the cell journal, in order.

    Reads ``registry/journal.jsonl`` directly (read-only) and replays it as ``CellRegistry`` does: a
    ``begin`` of kind ``build`` whose ``finish`` said ``landed``, minus builds voided by a landed undo
    (``targets``), an ``abandoned`` finish, or a ``revive`` that cancels the undo.

    @param root: world root
    @returns: ``[{'seq', 'ts', 'pass', 'plan', 'cell', 'blob'}]``
    """
    path = Path(root) / 'registry' / 'journal.jsonl'
    if not path.exists():
        return []
    begins: dict[int, dict[str, Any]] = {}
    status: dict[int, str] = {}
    undone: set[int] = set()
    for line in path.read_text(encoding='utf-8').splitlines():
        if not line.strip():
            continue
        e = json.loads(line)
        op = e.get('op')
        if op == 'begin':
            begins[e['seq']] = e
        elif op == 'finish':
            ref = e['ref']
            status[ref] = e['status']
            if e['status'] == 'abandoned':
                undone.add(ref)                           # rolled back: counts for nothing
            elif e['status'] == 'landed' and begins.get(ref, {}).get('kind') == 'undo':
                undone.update(begins[ref].get('targets', ()))
        elif op == 'revive':
            undone.difference_update(e.get('targets', ()))
            if e.get('undo') is not None:
                undone.add(e['undo'])
    return [{'seq': s, 'ts': b.get('ts', ''), 'pass': b.get('pass'), 'plan': b.get('plan'),
             'cell': list(b['cell']) if b.get('cell') else None, 'blob': b.get('blob')}
            for s, b in sorted(begins.items())
            if b.get('kind') == 'build' and status.get(s) == 'landed' and s not in undone]


def element_builds(builds: Iterable[dict[str, Any]], el: dict[str, Any]) -> list[dict[str, Any]]:
    """Builds that belong to an element.

    @param builds: from :func:`landed_builds`
    @param el: element dict
    @returns: the element's builds in journal order
    """
    out = []
    for b in builds:
        if el['kind'] == 'feature':
            if b['pass'] == 'feature' and b['plan'] == el['id']:
                out.append(b)
        elif b['pass'] == el['kind'] and b['cell'] == el['cell']:
            out.append(b)
    return out


def redesign_status(root: Path | str, el: dict[str, Any], merged_at: str) -> str:
    """Whether an element was redesigned after a fix merged.

    @param root: world root
    @param el: element dict
    @param merged_at: ISO time the fix merged
    @returns: ``redesigned`` | ``rerun-unchanged`` | ``not-rebuilt``
    """
    mine = element_builds(landed_builds(root), el)
    before = [b for b in mine if b['ts'] <= merged_at]
    after = [b for b in mine if b['ts'] > merged_at]
    if not after:
        return 'not-rebuilt'
    last_before = before[-1]['blob'] if before else None
    return 'redesigned' if any(b['blob'] != last_before for b in after) else 'rerun-unchanged'


# --- lookups ------------------------------------------------------------------------------------

def _norm(prefix: str, ident: Any) -> str:
    """``7``, ``I-7`` and ``I-007`` all name issue 7 (likewise ``S-``)."""
    m = re.fullmatch(rf'(?:{prefix}-)?0*(\d+)', str(ident).strip(), re.I)
    if not m:
        raise IssueError(f'bad id {ident!r}: expected {prefix}-007')
    return f'{prefix}-{int(m.group(1)):03d}'


def _norm_fix(ident: Any) -> str:
    """``1``, ``F-1`` and ``F-01`` all name fix 1."""
    m = re.fullmatch(r'(?:F-)?0*(\d+)', str(ident).strip(), re.I)
    if not m:
        raise IssueError(f'bad fix id {ident!r}: expected F-1')
    return f'F-{int(m.group(1))}'


def _next_fix(issue: dict[str, Any]) -> int:
    """The next fix number of an issue: past every number it is known to have used.

    ``next_fix`` is absent on older records, where the fix list and the history stand in for it.
    History entries starting ``[I-`` came from a merged issue and name that issue's numbers.
    """
    used = [int(f['id'][2:]) for f in issue['fixes']]
    for entry in issue['history']:
        event, detail = entry['event'], entry['detail']
        if event in ('fix-logged', 'fix-withdrawn', 'fix-landed') and not detail.startswith('['):
            # Only fix-landed lists several ids; elsewhere later words are free text.
            named = detail if event == 'fix-landed' else detail.split(' ', 1)[0]
            used += [int(n) for n in re.findall(r'F-(\d+)', named)]
    return max([issue.get('next_fix', 1)] + [n + 1 for n in used])


def _claim_fix_id(issue: dict[str, Any]) -> str:
    """Allocate a fix id on this issue and record that it is taken."""
    number = _next_fix(issue)
    issue['next_fix'] = number + 1
    return f'F-{number}'


def _norm_ticket(ticket: str) -> str:
    """Normalise a system tracker id to ``#140``.

    @param ticket: ``#140`` or ``140``
    @returns: ``#140``
    @raises IssueError: when the string is not a ticket number
    """
    m = re.fullmatch(r'#?(\d+)', str(ticket).strip())
    if not m:
        raise IssueError(f'bad ticket {ticket!r}: expected #140')
    return f'#{int(m.group(1))}'


def ticket_is_archived(ticket: str, *, tool_root: Path | str | None = None) -> bool:
    """Whether a system tracker ticket lives in ``tasks/done.json``.

    @param ticket: ``#140`` or ``140``
    @param tool_root: tool checkout (default: :data:`TOOL_ROOT`)
    @returns: True when the ticket id is in the archive
    """
    want = int(_norm_ticket(ticket).lstrip('#'))
    root = Path(tool_root) if tool_root is not None else Path(TOOL_ROOT)
    path = root / 'tasks' / 'done.json'
    if not path.exists():
        return False
    data = json.loads(path.read_text(encoding='utf-8'))
    return any(t.get('id') == want for t in data.get('tasks', []))


def is_held(issue: dict[str, Any], *, tool_root: Path | str | None = None) -> bool:
    """Whether digests and sync should skip this issue (hold still active).

    @param issue: issue dict
    @param tool_root: tool checkout for the archive check
    @returns: True while ``hold_until`` names a ticket that is not yet archived
    """
    until = issue.get('hold_until')
    if not until:
        return False
    return not ticket_is_archived(until, tool_root=tool_root)


def active_fix(issue: dict[str, Any]) -> dict[str, Any] | None:
    """Latest fix that is not withdrawn (may still be judged).

    @param issue: issue dict
    @returns: fix dict, or None
    """
    for fix in reversed(issue.get('fixes') or []):
        if fix.get('withdrawn'):
            continue
        return fix
    return None


def _checking_fix(issue: dict[str, Any], snag_id: str, *, unjudged: bool = False) -> dict[str, Any] | None:
    """Last logged fix, not withdrawn (and not judged when ``unjudged``), with a check for the snag."""
    for fix in reversed(issue.get('fixes') or []):
        if fix.get('withdrawn') or (unjudged and fix.get('judged')):
            continue
        if snag_id in fix['checks']:
            return fix
    return None


def covering_fixes(issue: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The fix covering each snag not judged fixed: the last logged active, unjudged one with its check.

    @param issue: issue dict
    @returns: ``{snag id: fix}``; a snag judged fixed or without such a fix is absent
    """
    found = {s['id']: _checking_fix(issue, s['id'], unjudged=True)
             for s in issue['snags'] if s['resolution'] != 'fixed'}
    return {sid: fix for sid, fix in found.items() if fix is not None}


def find_issue(store: dict[str, Any], issue_id: str) -> dict[str, Any]:
    """The issue with this id.

    @param store: issue store
    @param issue_id: ``I-007`` (or ``7``)
    @returns: issue dict
    @raises IssueError: when unknown
    """
    want = _norm('I', issue_id)
    for it in store['issues']:
        if it['id'] == want:
            return it
    raise IssueError(f'no issue {issue_id}')


def find_snag(store: dict[str, Any], snag_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """The snag with this id and its issue.

    @param store: issue store
    @param snag_id: ``S-012``
    @returns: (issue, snag)
    @raises IssueError: when unknown
    """
    snag_id = _norm('S', snag_id)
    for it in store['issues']:
        for s in it['snags']:
            if s['id'] == snag_id:
                return it, s
    raise IssueError(f'no snag {snag_id}')


def _touch(issue: dict[str, Any], event: str, detail: str = '') -> None:
    issue['updated'] = now_iso()
    issue['history'].append({'ts': issue['updated'], 'event': event, 'detail': detail})


def _reopen(issue: dict[str, Any]) -> None:
    """Back to ``open``; the fixes so far are judged, so a new fix is needed to reach ``fix-landed``."""
    issue['status'] = 'open'
    for f in issue['fixes']:
        f['judged'] = True


def _new_snag(store: dict[str, Any], *, source: str, words: str, elements: list[dict[str, Any]],
              confidence: str, pos=None, facing=None, cell=None, image: str | None = None,
              agent_notes: str = '', root: Path | str | None = None,
              snag_id: str | None = None) -> dict[str, Any]:
    if source not in SOURCES:
        raise IssueError(f'source must be one of {SOURCES}')
    if confidence not in CONFIDENCES:
        raise IssueError(f'confidence must be one of {CONFIDENCES}')
    if not words.strip():
        raise IssueError('a snag needs the reporter\'s words (or the agent\'s evidence)')
    if not elements:
        raise IssueError('a snag must be tagged with at least one element (feature:<plan>, '
                         'ground|trees|decor:<tx,tz>)')
    if source == 'user' and not image:
        raise IssueError('a snag you report needs a picture (--image PATH); only agent snags may go without')
    sid = snag_id or f"S-{store['next_snag']:03d}"
    if snag_id is None:
        store['next_snag'] += 1
    rel = None
    if image:
        src = Path(image)
        if not src.exists():
            raise IssueError(f'image not found: {image}')
        if root is None:
            raise IssueError('root required to store an image')
        dest_dir = image_dir(root)
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / f'{sid}{src.suffix.lower() or ".png"}'
        if src.resolve() != dest.resolve():
            if dest.exists():
                raise IssueError(f'snag picture already exists: {dest}')
            shutil.copyfile(src, dest)
        rel = f'issues/img/{dest.name}'
    return {'id': sid, 'source': source, 'confidence': confidence, 'words': words.strip(),
            'agent_notes': agent_notes.strip(), 'pos': list(pos) if pos else None,
            'facing': list(facing) if facing else None, 'cell': list(cell) if cell else None,
            'image': rel, 'elements': elements, 'added': now_iso(), 'resolution': None,
            'regression': False}


# --- operations ---------------------------------------------------------------------------------

@_locked
def add_snag(root: Path | str, *, issue_id: str | None, new_title: str | None, **snag_kw: Any) -> tuple[dict, dict]:
    """File one snag: as new evidence on an existing issue, or as the first snag of a new one.

    A snag filed on a ``confirmed`` or ``wontfix`` issue reopens it and is flagged a regression.

    @param root: world root
    @param issue_id: existing issue (None to start a new one)
    @param new_title: plain title of the new issue (when ``issue_id`` is None)
    @param snag_kw: ``source``, ``words``, ``elements``, ``confidence``, ``pos``, ``facing``,
                    ``cell``, ``image``, ``agent_notes``
    @returns: (issue, snag)
    @raises IssueError: on bad input
    """
    if bool(issue_id) == bool(new_title):
        raise IssueError('pass exactly one of an existing issue or a new issue title')
    store = load(root, include_closed=True)
    issue = find_issue(store, issue_id) if issue_id else None
    snag = _new_snag(store, root=root, **snag_kw)
    if issue:
        if issue['status'] in ('confirmed', 'wontfix'):
            snag['regression'] = True
            _touch(issue, 'reopened', f"regression: {snag['id']} filed on a {issue['status']} issue")
        if issue['status'] != 'open':
            _reopen(issue)                    # the new snag is not covered by any fix yet
        _touch(issue, 'snag-added', snag['id'])
    else:
        issue = {'id': f"I-{store['next_issue']:03d}", 'title': new_title.strip(), 'cause': '',
                 'stages': [], 'status': 'open', 'opened': now_iso(), 'updated': now_iso(),
                 'snags': [], 'fixes': [], 'history': []}
        store['next_issue'] += 1
        store['issues'].append(issue)
        _touch(issue, 'opened', snag['id'])
    issue['snags'].append(snag)
    save(root, store)
    return issue, snag


@_locked
def diagnose(root: Path | str, issue_id: str, *, title: str | None = None, cause: str | None = None,
             stages: list[str] | None = None) -> dict[str, Any]:
    """Record a diagnosis: plain title, cause statement, and the stages where the cause lives.

    @param root: world root
    @param issue_id: issue
    @param title: new title (optional)
    @param cause: cause statement (optional)
    @param stages: stage names, free text (optional)
    @returns: the issue
    """
    store = load(root, include_closed=True)
    issue = find_issue(store, issue_id)
    if title:
        issue['title'] = title.strip()
    if cause is not None:
        issue['cause'] = cause.strip()
    if stages is not None:
        issue['stages'] = list(stages)
    _touch(issue, 'diagnosed', cause or '')
    save(root, store)
    return issue


@_locked
def log_fix(root: Path | str, issue_id: str, *, summary: str, merged_at: str, checks: dict[str, str],
            ticket: str = '', branch: str = '') -> dict[str, Any]:
    """Log fix work on an issue. Snags it covers go back to unjudged.

    Earlier fixes on an ``open`` or ``fix-landed`` issue stay unjudged and keep covering their snags.

    @param root: world root
    @param issue_id: issue
    @param summary: what changed, plainly
    @param merged_at: ISO time the fix merged (``YYYY-MM-DDTHH:MM:SSZ``)
    @param checks: ``{snag id: what to look at there to tell it is fixed}``
    @param ticket: tracker ticket, e.g. ``#110``
    @param branch: branch name
    @returns: the fix entry
    @raises IssueError: without a check line per covered snag, or on an unknown snag
    """
    if not summary.strip():
        raise IssueError('a fix needs a summary')
    if not checks or any(not str(v).strip() for v in checks.values()):
        raise IssueError('a fix needs a check line for each snag it covers (what should look different)')
    if not re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ', merged_at):
        raise IssueError('merged_at must look like 2026-10-26T14:20:00Z')
    store = load(root, include_closed=True)
    issue = find_issue(store, issue_id)
    checks = {_norm('S', k): v for k, v in checks.items()}
    have = {s['id']: s for s in issue['snags']}
    for sid in checks:
        if sid not in have:
            raise IssueError(f'{sid} is not a snag of {issue["id"]}')
    fix = {'id': _claim_fix_id(issue), 'ticket': ticket, 'branch': branch,
           'summary': summary.strip(), 'merged_at': merged_at,
           'checks': {_norm('S', k): v.strip() for k, v in checks.items()}, 'logged': now_iso(),
           'judged': False, 'withdrawn': False, 'withdrawn_reason': ''}
    issue['fixes'].append(fix)
    for sid in checks:
        have[sid]['resolution'] = None
    if issue['status'] == 'fix-landed':
        issue['status'] = 'open'              # not a verdict: earlier fixes still cover their snags
    elif issue['status'] != 'open':
        _reopen(issue)
        fix['judged'] = False
    _touch(issue, 'fix-logged', f"{fix['id']} {ticket} {summary.strip()}")
    save(root, store)
    return fix


@_locked
def unfix(root: Path | str, issue_id: str, fix_id: str, *, reason: str) -> dict[str, Any]:
    """Withdraw a wrongly logged fix; keep the log entry.

    The fix stays on the issue with ``withdrawn`` set. If the issue was ``fix-landed`` on that
    (or any now-inactive) fix, it returns to ``open``.

    @param root: world root
    @param issue_id: issue
    @param fix_id: ``F-1``
    @param reason: why the fix is taken back
    @returns: the withdrawn fix entry
    @raises IssueError: unknown fix, empty reason, or already withdrawn
    """
    if not reason.strip():
        raise IssueError('unfix needs a reason')
    store = load(root, include_closed=True)
    issue = find_issue(store, issue_id)
    want = _norm_fix(fix_id)
    fix = next((f for f in issue['fixes'] if f['id'] == want), None)
    if fix is None:
        raise IssueError(f'no fix {fix_id} on {issue["id"]}')
    if fix.get('withdrawn'):
        raise IssueError(f'{want} on {issue["id"]} is already withdrawn')
    fix['withdrawn'] = True
    fix['withdrawn_reason'] = reason.strip()
    if issue['status'] == 'fix-landed':
        # sync must re-evaluate any remaining active fix
        issue['status'] = 'open'
    _touch(issue, 'fix-withdrawn', f"{want}: {reason.strip()}")
    save(root, store)
    return fix


@_locked
def hold(root: Path | str, issue_id: str, *, until: str) -> dict[str, Any]:
    """Hold an issue until a system tracker ticket is archived.

    Digest and sync skip the issue while ``until`` is not in ``tasks/done.json``. Status is
    unchanged (a ``fix-landed`` issue stays ``fix-landed`` but is not offered for review).

    @param root: world root
    @param issue_id: issue
    @param until: system ticket, e.g. ``#140``
    @returns: the issue
    @raises IssueError: bad ticket
    """
    ticket = _norm_ticket(until)
    store = load(root, include_closed=True)
    issue = find_issue(store, issue_id)
    issue['hold_until'] = ticket
    _touch(issue, 'held', f'until {ticket}')
    save(root, store)
    return issue


def rebuild_report(root: Path | str, issue: dict[str, Any]) -> dict[str, Any] | None:
    """Per-element redesign status against the fixes covering the issue's snags.

    Each element is measured from the merge time of its snag's covering fix (see
    :func:`covering_fixes`); an element shared by several snags takes the latest of those times.

    @param root: world root
    @param issue: issue dict
    @returns: ``{'fixes', 'elements': [(label, status)], 'uncovered': [snag id], 'ready'}`` with the
              covering fixes in log order, or None with no active (non-withdrawn) fix
    """
    if active_fix(issue) is None:
        return None
    covering = covering_fixes(issue)
    due: dict[str, tuple[dict[str, Any], str]] = {}
    for snag in issue['snags']:
        fix = covering.get(snag['id'])
        if fix is None:
            continue
        for el in snag['elements']:
            label = element_label(el)
            due[label] = (el, max(fix['merged_at'], due.get(label, (el, ''))[1]))
    rows = [(label, redesign_status(root, el, merged_at)) for label, (el, merged_at) in due.items()]
    uncovered = [s['id'] for s in issue['snags'] if s['id'] not in covering and s['resolution'] != 'fixed']
    fixes = [f for f in issue['fixes'] if any(f is c for c in covering.values())]
    return {'fixes': fixes, 'elements': rows, 'uncovered': uncovered,
            'ready': bool(rows) and not uncovered and all(st == 'redesigned' for _, st in rows)}


@_locked
def sync(root: Path | str, *, tool_root: Path | str | None = None) -> list[str]:
    """Promote ``open`` issues to ``fix-landed`` where the journal shows the elements redesigned.

    Skips issues held until a system ticket that is not yet archived.

    @param root: world root
    @param tool_root: tool checkout for hold checks (default: :data:`TOOL_ROOT`)
    @returns: ids promoted
    """
    store = load(root)
    moved = []
    for issue in store['issues']:
        if issue['status'] != 'open':
            continue
        if is_held(issue, tool_root=tool_root):
            continue
        rep = rebuild_report(root, issue)
        if rep and rep['ready']:
            issue['status'] = 'fix-landed'
            _touch(issue, 'fix-landed', ', '.join(f['id'] for f in rep['fixes']))
            moved.append(issue['id'])
    if moved:
        save(root, store)
    return moved


def review_packet(root: Path | str, issue_id: str) -> dict[str, Any]:
    """Everything the owner needs to judge an issue, snag by snag.

    @param root: world root
    @param issue_id: issue
    @returns: issue facts; ``fixes``, the fixes the checks come from, in log order; and for every snag:
              words, picture, position, elements, check and ``fix`` (the id of that check's fix, or
              None). A snag judged fixed shows its last check.
    @raises IssueError: when the issue has no active fix logged
    """
    store = load(root, include_closed=True)
    issue = find_issue(store, issue_id)
    if active_fix(issue) is None:
        raise IssueError(f'{issue["id"]} has no fix logged; nothing to review')
    covering = covering_fixes(issue)
    snags, shown = [], []
    for s in issue['snags']:
        fix = _checking_fix(issue, s['id']) if s['resolution'] == 'fixed' else covering.get(s['id'])
        if fix is not None:
            shown.append(fix)
        snags.append({**{k: s[k] for k in ('id', 'words', 'agent_notes', 'image', 'pos', 'facing', 'cell',
                                            'source', 'confidence', 'regression', 'resolution')},
                      'elements': [element_label(e) for e in s['elements']],
                      'check': fix['checks'][s['id']] if fix else '(not covered by a fix)',
                      'fix': fix['id'] if fix else None})
    return {'issue': issue['id'], 'title': issue['title'], 'cause': issue['cause'], 'stages': issue['stages'],
            'status': issue['status'],
            'fixes': [{k: f[k] for k in ('id', 'ticket', 'branch', 'summary', 'merged_at')}
                      for f in issue['fixes'] if any(f is c for c in shown)],
            'rebuilds': rebuild_report(root, issue)['elements'], 'snags': snags}


@_locked
def verdict(root: Path | str, issue_id: str, *, fixed: list[str] | None = None, all_fixed: bool = False,
            not_fixed: list[str] | None = None) -> dict[str, Any]:
    """Record the owner's judgement. Only here can an issue become ``confirmed``.

    @param root: world root
    @param issue_id: issue
    @param fixed: snag ids judged fixed
    @param all_fixed: every snag fixed
    @param not_fixed: snag ids still wrong (the rest of the snags must be named fixed or all_fixed)
    @returns: the issue
    @raises IssueError: on conflicting or incomplete verdicts
    """
    store = load(root, include_closed=True)
    issue = find_issue(store, issue_id)
    if issue['status'] != 'fix-landed' or not issue['fixes']:
        raise IssueError(f'{issue["id"]} is {issue["status"]}; a verdict needs a landed fix '
                         '(status fix-landed: a fix logged and its elements redesigned)')
    ids = [s['id'] for s in issue['snags']]
    if all_fixed:
        if fixed or not_fixed:
            raise IssueError('--all-fixed cannot be combined with other verdicts')
        fixed, not_fixed = ids, []
    fixed, not_fixed = [_norm('S', i) for i in fixed or []], [_norm('S', i) for i in not_fixed or []]
    unknown = [i for i in fixed + not_fixed if i not in ids]
    if unknown or set(fixed) & set(not_fixed):
        raise IssueError(f'unknown or doubly-judged snags: {unknown or sorted(set(fixed) & set(not_fixed))}')
    if not not_fixed:
        missing = [s['id'] for s in issue['snags'] if s['id'] not in fixed and s['resolution'] != 'fixed']
        if missing:
            raise IssueError(f'every snag needs a verdict; not judged: {missing} (use --all-fixed or --not-fixed)')
    by = {s['id']: s for s in issue['snags']}
    covering = covering_fixes(issue)          # before the verdict marks snags fixed
    for i in fixed:
        by[i]['resolution'] = 'fixed'
    for i in not_fixed:
        by[i]['resolution'] = 'unresolved'
    if all(s['resolution'] == 'fixed' for s in issue['snags']):
        issue['status'] = 'confirmed'
        for fix in covering.values():
            fix['judged'] = True
        _touch(issue, 'confirmed', 'all snags fixed')
    else:
        _reopen(issue)
        _touch(issue, 'verdict', f'unresolved: {", ".join(not_fixed)}')
    save(root, store)
    return issue


@_locked
def set_wontfix(root: Path | str, issue_id: str, reason: str) -> dict[str, Any]:
    """Close an issue as not worth fixing (the owner's call).

    @param root: world root
    @param issue_id: issue
    @param reason: why
    @returns: the issue
    """
    if not reason.strip():
        raise IssueError('wontfix needs a reason')
    store = load(root, include_closed=True)
    issue = find_issue(store, issue_id)
    issue['status'] = 'wontfix'
    _touch(issue, 'wontfix', reason.strip())
    save(root, store)
    return issue


@_locked
def retag_snag(root: Path | str, snag_id: str, *, from_element: str, to_element: str,
               reason: str) -> dict[str, Any]:
    """Replace one explicitly named element on a live snag, preserving verdicts and fixes.

    @param root: world root
    @param snag_id: snag to retag
    @param from_element: exact existing element spec, parsed by :func:`parse_element`
    @param to_element: replacement element spec
    @param reason: why this explicit mapping is appropriate
    @returns: the issue containing the snag, open for normal sync
    @raises IssueError: empty reason, invalid elements, missing source or closed/archived issue
    """
    if not reason.strip():
        raise IssueError('retag needs a reason')
    old, new = parse_element(from_element), parse_element(to_element)
    store = load(root, include_closed=True)
    issue, snag = find_snag(store, snag_id)
    if issue['id'] in store.closed_ids or issue['status'] not in ('open', 'fix-landed'):
        raise IssueError(f'{issue["id"]} is closed or archived; retag needs a live open or fix-landed issue')
    if not any(_same_element(el, old) for el in snag['elements']):
        raise IssueError(f'{snag["id"]} has no element {element_label(old)}')
    elements = []
    for el in snag['elements']:
        replacement = new if _same_element(el, old) else el
        if _same_element(replacement, new) and any(_same_element(e, new) for e in elements):
            continue
        elements.append(replacement)
    snag['elements'] = elements
    # Re-evaluate the same active fix without judging it or changing any snag verdict.
    issue['status'] = 'open'
    _touch(issue, 'snag-retagged',
           f'{snag["id"]}: {element_label(old)} -> {element_label(new)}; {reason.strip()}')
    save(root, store)
    return issue


@_locked
def move_snag(root: Path | str, snag_id: str, *, to_issue: str | None, new_title: str | None) -> dict[str, Any]:
    """Re-home a snag to another issue or to a new one (a split).

    Across files, both participating records return to live; unmoved snags keep their issue.

    @param root: world root
    @param snag_id: snag
    @param to_issue: destination issue id
    @param new_title: title of a new destination issue
    @returns: destination issue
    @raises IssueError: when it would empty the source issue or the target is unclear
    """
    if bool(to_issue) == bool(new_title):
        raise IssueError('pass exactly one of --to ISSUE or --new TITLE')
    store = load(root, include_closed=True)
    src, snag = find_snag(store, snag_id)
    if len(src['snags']) == 1:
        raise IssueError(f'{snag_id} is the only snag of {src["id"]}; merge or wontfix the issue instead')
    if to_issue:
        dest = find_issue(store, to_issue)
        if dest is src:
            raise IssueError('snag is already on that issue')
    else:
        dest = {'id': f"I-{store['next_issue']:03d}", 'title': new_title.strip(), 'cause': '', 'stages': [],
                'status': 'open', 'opened': now_iso(), 'updated': now_iso(), 'snags': [], 'fixes': [],
                'history': []}
        store['next_issue'] += 1
        store['issues'].append(dest)
    if (src['id'] in store.closed_ids) != (dest['id'] in store.closed_ids):
        store.closed_ids.difference_update((src['id'], dest['id']))
    src['snags'].remove(snag)
    snag['resolution'] = None
    dest['snags'].append(snag)
    if dest['status'] in ('confirmed', 'wontfix'):
        snag['regression'] = True
    if dest['status'] != 'open':
        _reopen(dest)
    snag_id = snag['id']
    for it in src['fixes']:
        it['checks'].pop(snag_id, None)
    src['next_fix'] = _next_fix(src)    # remember the numbers of the fixes about to be dropped
    src['fixes'] = [f for f in src['fixes'] if f['checks']]
    covering = covering_fixes(src)
    if src['status'] == 'fix-landed' and (
            any(x['resolution'] != 'fixed' and x['id'] not in covering for x in src['snags'])
            or not any(_checking_fix(src, x['id']) for x in src['snags'])):
        _reopen(src)                    # no fix covers what is left: it needs a new one
    _touch(src, 'snag-moved-out', f'{snag_id} -> {dest["id"]}')
    _touch(dest, 'snag-moved-in', f'{snag_id} <- {src["id"]}')
    save(root, store)
    return dest


@_locked
def merge_issues(root: Path | str, keep: str, absorb: str) -> dict[str, Any]:
    """Merge ``absorb`` into ``keep`` (same case). The absorbed issue is removed; its history is kept.

    Across files, the merged issue is live, whichever identity the caller chooses to keep.

    @param root: world root
    @param keep: issue that stays
    @param absorb: issue folded into it
    @returns: the kept issue
    """
    store = load(root, include_closed=True)
    a, b = find_issue(store, keep), find_issue(store, absorb)
    if a is b:
        raise IssueError('cannot merge an issue into itself')
    # Across files, keep the caller's chosen identity but fold both into the live store.
    if (a['id'] in store.closed_ids) != (b['id'] in store.closed_ids):
        store.closed_ids.discard(a['id'])
    a['snags'] += b['snags']
    for fix in b['fixes']:
        a['fixes'].append({**fix, 'id': _claim_fix_id(a), 'from': b['id']})
    a['history'] += [{**h, 'detail': f"[{b['id']}] {h['detail']}"} for h in b['history']]
    if not (a['status'] == b['status'] and a['status'] in ('confirmed', 'wontfix')):
        _reopen(a)                      # a merge reopens the question: log a fix covering every snag
    store['issues'].remove(b)
    _touch(a, 'merged', f"absorbed {b['id']} ({b['title']})")
    save(root, store)
    return a


# --- matching -----------------------------------------------------------------------------------

def _tokens(text: str) -> set[str]:
    return {w for w in re.findall(r'[a-z0-9]+', text.lower()) if len(w) > 2 and w not in _STOP}


def match(root: Path | str, *, words: str, elements: list[dict[str, Any]], limit: int = 3) -> list[dict[str, Any]]:
    """Candidate issues a new snag may belong to, closed ones included.

    Scores element overlap (same feature, same layer and cell, same cell) and word overlap with the
    issue title, cause and snag words. The result carries what a person needs to decide.

    @param root: world root
    @param words: the new snag's words
    @param elements: its elements
    @param limit: how many candidates
    @returns: ``[{'issue', 'title', 'cause', 'status', 'score', 'why', 'snags': [{'id','words','image'}], 'last_fix', 'confirmed'}]``
    """
    store = load(root, include_closed=True)
    want = _tokens(words)
    out = []
    for it in store['issues']:
        score, why = 0.0, []
        for el in elements:
            for have in (e for s in it['snags'] for e in s['elements']):
                if _same_element(el, have):
                    score += 3
                    why.append(f'same element ({element_label(el)})')
                    break
                if el['kind'] != 'feature' and have['kind'] != 'feature' and el['cell'] == have['cell']:
                    score += 1
                    why.append(f"same cell ({el['cell'][0]},{el['cell'][1]})")
                    break
        have_words = _tokens(' '.join([it['title'], it['cause']] + [s['words'] for s in it['snags']]))
        shared = sorted(want & have_words)
        if shared:
            score += min(len(shared), 5)
            why.append('shared wording: ' + ', '.join(shared[:5]))
        if score <= 0:
            continue
        last = active_fix(it)
        out.append({'issue': it['id'], 'title': it['title'], 'cause': it['cause'], 'status': it['status'],
                    'score': score, 'why': sorted(set(why)),
                    'snags': [{'id': s['id'], 'words': s['words'], 'image': s['image']} for s in it['snags']],
                    'last_fix': last['summary'] if last else None,
                    'confirmed': it['status'] == 'confirmed'})
    out.sort(key=lambda c: -c['score'])
    return out[:limit]


# --- listing and checks -------------------------------------------------------------------------

def digest(root: Path | str, *, tool_root: Path | str | None = None) -> str:
    """One run-summary line, e.g. ``issues: 6 open, 2 fixes ready for your review, 1 held``.

    Held issues (``hold_until`` ticket not yet archived) are omitted from the open and
    ready-for-review counts and reported separately.

    @param root: world root
    @param tool_root: tool checkout for hold checks (default: :data:`TOOL_ROOT`)
    @returns: line
    """
    sync(root, tool_root=tool_root)
    its = load(root)['issues']
    held = [i for i in its if i['status'] in ('open', 'fix-landed')
            and is_held(i, tool_root=tool_root)]
    held_ids = {i['id'] for i in held}
    n_open = sum(1 for i in its if i['status'] == 'open' and i['id'] not in held_ids)
    n_ready = sum(1 for i in its if i['status'] == 'fix-landed' and i['id'] not in held_ids)
    return (f"issues: {n_open} open, {n_ready} fixes ready for your review, "
            f"{len(held)} held")


def verify(root: Path | str) -> list[str]:
    """Problems in the store (empty when sound).

    @param root: world root
    @returns: messages
    """
    store = load(root, include_closed=True)
    out: list[str] = []
    seen_i, seen_s = set(), set()
    if any(k in store.original_closed for k in ('next_issue', 'next_snag')):
        out.append('closed store must not carry ID counters')
    for it in store['issues']:
        if it['id'] in seen_i:
            out.append(f"duplicate issue id {it['id']}")
        seen_i.add(it['id'])
        if it['id'] in store.closed_ids and it['status'] not in ('confirmed', 'wontfix'):
            out.append(f"{it['id']}: active issue in closed store")
        if it['status'] not in STATUSES:
            out.append(f"{it['id']}: bad status {it['status']!r}")
        if not it['snags']:
            out.append(f"{it['id']}: no snags (an issue exists only to hold snags)")
        for s in it['snags']:
            if s['id'] in seen_s:
                out.append(f"duplicate snag id {s['id']}")
            seen_s.add(s['id'])
            if not s['elements']:
                out.append(f"{s['id']}: no element tagged")
            if s['source'] == 'user' and not s['image']:
                out.append(f"{s['id']}: your snag has no picture")
            directory = 'img-closed' if it['id'] in store.closed_ids else 'img'
            if s['image'] and Path(s['image']).parent.as_posix() != f'issues/{directory}':
                out.append(f"{s['id']}: picture outside {directory} ({s['image']})")
            if s['image'] and not (Path(root) / 'registry' / s['image']).exists():
                out.append(f"{s['id']}: picture missing ({s['image']})")
            if s['resolution'] not in RESOLUTIONS:
                out.append(f"{s['id']}: bad resolution {s['resolution']!r}")
        if it['status'] == 'confirmed' and any(s['resolution'] != 'fixed' for s in it['snags']):
            out.append(f"{it['id']}: confirmed with snags not agreed fixed")
        for f in it['fixes']:
            for sid in f['checks']:
                if sid not in {s['id'] for s in it['snags']}:
                    out.append(f"{it['id']} {f['id']}: check for {sid}, which is not on this issue")
    return out
