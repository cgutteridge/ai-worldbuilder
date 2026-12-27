"""Brief reading and validated editing of site build specs (#685).

Paths are dot separated (``roofs.A.material``, ``groups.0.front``); ``*`` matches every
key or index, and ``\\.`` is a literal dot. A write is checked by the builder's own
``load_spec`` on a copy first, so a refused edit leaves the file untouched. Loader
defaults are never written back.
"""
from __future__ import annotations

import copy
import fnmatch
import json
import math
import os
import re
import tempfile
from pathlib import Path

import spec_reference
from roof_cover import covers_only

BUILDS = Path('site/builds')
WIDTH = 600


def resolve(arg: str, root) -> list[Path]:
    """Spec files named by a path, a world-relative path, a bare name or a glob of names.

    @param arg: spec argument
    @param root: world checkout
    @returns: matching files, sorted
    @raises SystemExit: when nothing matches
    """
    for path in (Path(root) / BUILDS / arg, Path(root) / BUILDS / f'{arg}.json', Path(root) / arg, Path(arg)):
        if path.is_file():
            return [path]
    if any(c in arg for c in '*?['):
        found = sorted(p for p in (Path(root) / BUILDS).glob('*.json')
                       if fnmatch.fnmatch(p.name, arg) or fnmatch.fnmatch(p.stem, arg))
        if found:
            return found
    raise SystemExit(f'no spec {arg!r} (tried it as a path and under {Path(root) / BUILDS})')


def read(path) -> dict:
    """Parse one spec file, without validation or defaults."""
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, ValueError) as exc:
        raise SystemExit(f'{path}: {exc}') from exc
    if not isinstance(data, dict):
        raise SystemExit(f'{path}: not a JSON object')
    return data


def kind_of(spec: dict) -> str:
    """``feature``, ``house`` or ``other`` (no builder spec shape)."""
    roofs = spec.get('roofs')
    if spec.get('ways') and not spec.get('footprints') and covers_only(spec):
        return 'feature'
    if not isinstance(roofs, dict) or 'groups' not in spec:
        return 'other'
    if ('storeys' in spec or 'facade_plan' in spec
            or str(spec.get('notes', '')).lstrip().startswith('FEATURE PATH')
            or any(not isinstance(v, str) for v in roofs.values())):
        return 'feature'
    return 'house'


def split_path(text: str) -> list[str]:
    """Split a dot path, honouring ``\\.``."""
    parts = [p.replace('\\.', '.') for p in re.split(r'(?<!\\)\.', text)]
    if not all(parts):
        raise SystemExit(f'bad path {text!r}')
    return parts


def _children(node):
    if isinstance(node, dict):
        return list(node.items())
    if isinstance(node, list):
        return [(str(i), v) for i, v in enumerate(node)]
    return []


def matches(spec, path: str) -> list[tuple[list[str], object]]:
    """Every ``(parts, value)`` the path reaches; empty when absent."""
    found = [([], spec)]
    for part in split_path(path):
        found = [([*parts, key], value)
                 for parts, node in found
                 for key, value in _children(node)
                 if part == '*' or key == part]
    return found


def _count(noun: str, n: int) -> str:
    return f'{n} {noun}' + ('' if n == 1 else 's')


def brief(value, width: int = WIDTH) -> str:
    """Compact JSON, or the shape of a value too long to print (``width`` 0 = whole)."""
    text = json.dumps(value, ensure_ascii=False, separators=(',', ':'))
    if not width or len(text) <= width:
        return text
    if isinstance(value, dict):
        keys = ','.join(value)
        keys = keys if len(keys) <= width else keys[:width] + '...'
        return f'{{{keys}}} ({_count("key", len(value))}, {len(text)} chars; go deeper or --full)'
    if isinstance(value, list):
        return f'[{_count("item", len(value))}, {len(text)} chars] {text[:width]}... (index in or --full)'
    return f'{text[:width]}... ({len(text)} chars; --full)'


def summary(spec: dict) -> list[str]:
    """A few lines naming what a spec holds."""
    kind = kind_of(spec)
    head = f'{kind} name={spec.get("name")}'
    if spec.get('modifies'):
        head += f' modifies={brief(spec["modifies"], 200)}'
    if kind == 'other':
        return [head, *(f'  {k}: {brief(v, 80)}' for k, v in spec.items() if k not in ('name', 'modifies'))]
    out = [head]
    ways = spec.get('ways') or {}
    labels = {}
    for way, label in ways.items():
        labels.setdefault(label, []).append(way)
    for ref, row in (spec.get('footprints') or {}).items():
        labels.setdefault(row.get('label'), []).append(ref)
    fronts = {no: f'{g.get("front")}/{g.get("mode", "each")}'
              for g in spec.get('groups') or [] for no in g.get('nos', [])}
    roofs = spec.get('roofs') or {}
    covers = spec.get('covers')
    for label, ids in labels.items():
        if isinstance(covers, dict) and label in covers:
            cover = covers[label]
            material = cover.get('material') if isinstance(cover, dict) else brief(cover, 80)
            out.append(f'  {label}: ways {",".join(ids)}; cover {material}')
            continue
        roof = roofs.get(label)
        if isinstance(roof, dict):
            roof = f'{roof.get("kind")} {roof.get("material")}'
        storeys = (spec.get('storeys') or {}).get(label)
        out.append(f'  {label}: ways {",".join(ids)}; roof {roof}'
                   + (f'; storeys {storeys}' if storeys is not None else '')
                   + f'; front/mode {fronts.get(label)}')
    shown = {'name', 'modifies', 'ways', 'footprints', 'roofs', 'storeys', 'groups', 'covers'}
    rest = [f'{k}({len(v)} chars)' if isinstance(v, str) and len(v) > 40 else
            f'{k}={{{",".join(v)}}}' if isinstance(v, dict) else
            f'{k}[{len(v)}]' if isinstance(v, list) else f'{k}={json.dumps(v)}'
            for k, v in spec.items() if k not in shown]
    if rest:
        out.append('  also: ' + ' '.join(rest))
    return out


def find(term: str, root) -> list[str]:
    """Specs under the world whose way ids, footprint refs, name or labels match.

    @param term: way id (``123`` or ``w123``), register ref, name fragment or label
    @param root: world checkout
    @returns: one line per matching spec
    """
    ident = term[1:] if re.fullmatch(r'w\d+', term) else term
    out = []
    for path in sorted((Path(root) / BUILDS).glob('*.json')):
        try:
            spec = json.loads(path.read_text())
            ids = {**(spec.get('ways') or {}),
                   **{ref: row.get('label') for ref, row in (spec.get('footprints') or {}).items()}}
            hits = [f'{i}->{label}' for i, label in ids.items() if ident in (i, label)]
            if hits or term in str(spec.get('name', '')) or term in path.stem:
                out.append(f'{path.stem}: {kind_of(spec)} {" ".join(hits)}'.rstrip())
        except (OSError, ValueError, AttributeError):
            continue
    return out


def parse_value(text: str):
    """JSON when it parses, else the text; ``@file`` reads JSON from a file (``@-`` stdin).

    NaN and infinity are refused: they are not JSON and the builders cannot use them.
    """
    if text.startswith('@'):
        source = '/dev/stdin' if text == '@-' else text[1:]
        try:
            value = json.loads(Path(source).read_text())
        except (OSError, ValueError) as exc:
            raise SystemExit(f'{text}: {exc}') from exc
    else:
        try:
            value = json.loads(text)
        except ValueError as exc:
            if text.lstrip().startswith(('{', '[')):
                raise SystemExit(f'bad JSON value {text[:80]!r}: {exc}') from exc
            return text
    try:
        json.dumps(value, allow_nan=False)
    except ValueError:
        raise SystemExit(f'{text[:80]!r}: NaN and infinity are not allowed') from None
    return value


def _targets(spec, path: str, create: bool):
    """``(parent, key)`` pairs for a write; missing objects are made when ``create``."""
    parts = split_path(path)
    nodes = [spec]
    for i, part in enumerate(parts[:-1]):
        nxt = []
        for node in nodes:
            if part == '*':
                nxt.extend(v for _k, v in _children(node))
            elif isinstance(node, dict) and (part in node or create):
                nxt.append(node.setdefault(part, {}))
            elif isinstance(node, list) and part.isdigit() and int(part) < len(node):
                nxt.append(node[int(part)])
            else:
                raise SystemExit(f'{path}: no {".".join(parts[:i + 1])}')
        nodes = nxt
    last = parts[-1]
    out = []
    for node in nodes:
        if isinstance(node, dict):
            out.extend((node, k) for k in (list(node) if last == '*' else [last]))
        elif isinstance(node, list) and (last == '*' or (last.isdigit() and int(last) < len(node))):
            out.extend((node, i) for i in (range(len(node)) if last == '*' else [int(last)]))
        else:
            raise SystemExit(f'{path}: no list index or object key {last!r} there')
    if not out:
        raise SystemExit(f'{path}: matches nothing')
    return out


def apply_edits(spec: dict, assignments, unset=()) -> tuple[dict, list[str]]:
    """A changed copy of ``spec`` and one line per change.

    ``path=value`` sets; ``path+=value`` appends to a list (a list value extends it) or to text.

    @param spec: parsed spec (not modified)
    @param assignments: ``path=value`` strings
    @param unset: paths to delete
    @returns: ``(new_spec, changes)``
    """
    new = copy.deepcopy(spec)
    changes = []
    for item in assignments:
        path, sep, text = item.partition('=')
        if not sep:
            raise SystemExit(f'{item!r}: expected path=value or path+=value')
        append = path.endswith('+')
        path = path.removesuffix('+')
        value = parse_value(text)
        for parent, key in _targets(new, path, create=True):
            old = parent.get(key) if isinstance(parent, dict) else parent[key]
            if not append:
                parent[key] = copy.deepcopy(value)
                changes.append(f'{path}: {brief(old, 100)} -> {brief(value, 100)}')
                continue
            if isinstance(old, str) or (old is None and path == 'notes'):
                if isinstance(value, str):
                    added = value
                elif text.startswith('@'):
                    raise SystemExit(f'{path}: {text} must hold a JSON string to append to text')
                else:
                    added = text
                parent[key] = f'{old} {added}' if old else added
            elif old is None or isinstance(old, list):
                parent[key] = [*(old or []), *(value if isinstance(value, list) else [value])]
            else:
                raise SystemExit(f'{path}: += needs a list or text there')
            changes.append(f'{path}: appended {brief(value, 100)}')
    for path in unset:
        found = _targets(new, path, create=False)
        for parent, key in reversed(found):
            if isinstance(parent, dict) and key not in parent:
                raise SystemExit(f'{path}: not present')
            del parent[key]
        changes.append(f'{path}: removed')
    return new, changes


def validate(spec: dict, kind: str, label: str) -> None:
    """Run the builder's ``load_spec`` over a temporary copy.

    @param spec: candidate spec
    @param kind: ``house`` or ``feature``
    @param label: name used in the refusal text
    @raises SystemExit: with the loader's reason
    """
    if kind == 'house':
        from house_build import load_spec
    else:
        from feature_spec import load_spec
    floor = spec.get('floor_min')
    if floor is not None and (isinstance(floor, bool) or not isinstance(floor, (int, float))
                              or not math.isfinite(floor)):
        raise SystemExit(f'refused, {label} unchanged: floor_min must be a number or null, not {floor!r}')
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / 'spec.json'
        path.write_text(json.dumps(spec))
        try:
            load_spec(path)
        except SystemExit as exc:
            raise SystemExit(f'refused, {label} unchanged: {str(exc).replace(str(path), label)}') from None
        except Exception as exc:  # a malformed shape the loader does not name
            raise SystemExit(f'refused, {label} unchanged: {type(exc).__name__}: {exc}') from exc


def unknown_keys(old: dict, new: dict, kind: str) -> list[str]:
    """Warnings for keys an edit introduced that the reference does not list (likely typos)."""
    out = [f'WARNING new key {k!r} is not in `schema {kind}`'
           for k in new if k not in old and k not in spec_reference.KINDS[kind]]
    known = spec_reference.SUBKEYS.get((kind, 'roofs'))
    if known:
        for label, roof in new.get('roofs', {}).items():
            before = old.get('roofs', {}).get(label) or {}
            out.extend(f'WARNING new key roofs.{label}.{k!r} is not in `schema {kind} roofs`'
                       for k in roof if k not in before and k not in known)
    return out


def _write(path: Path, raw: str, spec: dict) -> None:
    """Atomic write keeping the file's indent, escaping and final newline."""
    indent = re.search(r'\n([ \t]+)\S', raw)
    text = json.dumps(spec, indent=indent.group(1) if indent else None, ensure_ascii=raw.isascii())
    if raw.endswith('\n'):
        text += '\n'
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=f'.{path.name}.', suffix='.tmp')
    temp = Path(name)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            stream.write(text)
        temp.chmod(path.stat().st_mode)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def writable(path, root) -> Path:
    """The file to edit, only when it really is a spec in the world's ``site/builds``.

    @param path: resolved spec argument
    @param root: world checkout
    @returns: the real path
    @raises SystemExit: for a symlink or a file outside ``site/builds``
    """
    path = Path(path)
    if path.is_symlink():
        raise SystemExit(f'{path}: is a symlink; set edits only plain files')
    real = path.resolve()
    builds = (Path(root) / BUILDS).resolve()
    if not real.is_relative_to(builds):
        raise SystemExit(f'{path}: set edits only files under {builds}')
    return real


def edit(path, assignments, unset=(), *, root, dry_run: bool = False) -> list[str]:
    """Edit one spec file, validating before the write.

    @param path: spec file under the world's ``site/builds``
    @param root: world checkout
    @param assignments: ``path=value`` / ``path+=value`` strings
    @param unset: paths to delete
    @param dry_run: validate and report without writing
    @returns: report lines
    @raises SystemExit: on a bad edit or a spec the builder would refuse
    """
    path = writable(path, root)
    raw = path.read_text()
    spec = read(path)
    new, changes = apply_edits(spec, assignments, unset)
    if not changes:
        raise SystemExit('nothing to change: give path=value or --unset path')
    kind = kind_of(spec)
    if kind == 'other':
        kind = kind_of(new)
    if kind == 'other':
        raise SystemExit(f'{path.name}: only house and feature specs can be validated, so it is not edited')
    validate(new, kind, path.name)
    if not dry_run:
        _write(path, raw, new)
    return [*changes, *unknown_keys(spec, new, kind),
            f'{"valid, not saved (--dry-run)" if dry_run else "saved"}: {path.name} ({kind} spec)']
