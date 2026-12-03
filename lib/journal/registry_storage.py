"""Read-only logical-byte inventory and advisory budgets for a world's registry.

No registry writer, block store or live-world client is opened. Historical references
are deliberately retained, including undone, abandoned and unfinished entries.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass
import json
import math
import os
from pathlib import Path
import statistics

from PIL import Image, UnidentifiedImageError

MIB = 1024 * 1024
COMPONENTS = ('journal', 'blobs', 'images_open', 'images_closed', 'issues',
              'evidence', 'decisions', 'other')
EXCLUSIONS = ('Outside registry/: game saves, Git history, downloads, reference media, '
              'verification output and site/build scripts',
              'Symlinks (files and directories), nested .git entries and non-regular files')


@dataclass(frozen=True)
class StorageBudgets:
    """Configurable, nonblocking thresholds; equality does not exceed a budget."""

    registry_bytes: float = 1024 * MIB
    journal_blob_bytes_per_cell: float = 0.5 * MIB
    screenshot_bytes: float = MIB
    screenshot_width: int = 1600
    screenshot_height: int = 1000

    def __post_init__(self):
        for name, value in asdict(self).items():
            if not math.isfinite(value) or value <= 0:
                raise ValueError(f'{name} must be finite and greater than zero')


def _component(relative: Path) -> str:
    if relative == Path('journal.jsonl'):
        return 'journal'
    if relative.parts[0] in ('blobs', 'evidence', 'decisions'):
        return relative.parts[0]
    if relative in (Path('issues.json'), Path('issues-closed.json')):
        return 'issues'
    if relative.parts[:2] == ('issues', 'img'):
        return 'images_open'
    if relative.parts[:2] == ('issues', 'img-closed'):
        return 'images_closed'
    return 'other'


def _inventory(directory: Path) -> tuple[dict, list[str]]:
    files, excluded = {}, []
    if directory.is_symlink():
        raise ValueError('registry/ must not be a symlink')
    if not directory.exists():
        return files, excluded
    if directory.exists() and not directory.is_dir():
        raise ValueError('registry/ must be a directory')

    def walk_error(error):
        raise error

    for current, dirs, names in os.walk(directory, followlinks=False, onerror=walk_error):
        parent = Path(current)
        for name in sorted(dirs + names):
            path = parent / name
            relative = path.relative_to(directory)
            if path.is_symlink() or name == '.git':
                excluded.append(str(relative))
                if name in dirs:
                    dirs.remove(name)
            elif path.is_file():
                files[relative.as_posix()] = path.stat()
            elif name not in dirs:
                excluded.append(str(relative))
    return files, sorted(excluded)


def _json_bytes(value) -> int:
    # Same compact UTF-8 encoding as the journal writer; estimates exclude field keys.
    return len(json.dumps(value, sort_keys=True, separators=(',', ':')).encode('utf-8'))


def _journal(path: Path | None, expected_size: int) -> dict:
    cells, begins, finishes = set(), {}, {}
    passes, ops = {}, Counter()
    refs = {'blob': Counter(), 'prior': Counter()}
    if path is not None:
        with path.open('rb') as stream:
            before = os.fstat(stream.fileno())
            for number, raw in enumerate(stream, 1):
                if not raw.strip():
                    continue
                try:
                    row = json.loads(raw)
                    op = row['op']
                    if not isinstance(op, str):
                        raise ValueError('op must be a string')
                    ops[op] += 1
                    if op == 'note':
                        cells.add(tuple(row['cell']))
                    if op == 'finish':
                        finishes[row['ref']] = row['status']
                    if op != 'begin':
                        continue
                    begins[row['seq']] = row['kind']
                    cells.update(tuple(cell) for cell in row['cells'])
                    pass_name = row['pass']
                    stats = passes.setdefault(pass_name, {
                        'entries': 0, 'line_bytes': 0, 'metadata_bytes_estimate': 0,
                        'fields': {},
                    })
                    stats['entries'] += 1
                    stats['line_bytes'] += len(raw)
                    meta = row.get('meta') or {}
                    stats['metadata_bytes_estimate'] += _json_bytes(meta)
                    for key, value in meta.items():
                        field = stats['fields'].setdefault(key, {'entries': 0, 'items': 0,
                                                               'value_bytes_estimate': 0})
                        field['entries'] += 1
                        field['items'] += len(value) if isinstance(value, (list, dict)) else 1
                        field['value_bytes_estimate'] += _json_bytes(value)
                    for key in refs:
                        if row.get(key):
                            refs[key][row[key]] += 1
                except (ValueError, KeyError, TypeError, AttributeError) as exc:
                    raise ValueError(f'{path.name}:{number}: invalid journal record: {exc}') from exc
            after = os.fstat(stream.fileno())
        if (before.st_size != expected_size or before.st_size != after.st_size
                or before.st_mtime_ns != after.st_mtime_ns):
            raise ValueError('journal changed during audit; retry against a quiet registry')
    applies = sum(kind == 'build' for kind in begins.values())
    return {
        'registered_cells': len(cells), 'build_attempts': applies,
        'landed_build_attempts': sum(kind == 'build' and finishes.get(seq) == 'landed'
                                     for seq, kind in begins.items()),
        'unfinished_entries': sum(seq not in finishes for seq in begins),
        'operations': dict(ops), 'by_pass': dict(sorted(passes.items())),
        'references': {key: dict(sorted(counts.items())) for key, counts in refs.items()},
    }


def _blob_id(name: str) -> str | None:
    for suffix in ('.json.zst', '.json.gz', '.json'):
        if name.endswith(suffix):
            return name[:-len(suffix)]
    return None


def _images(directory: Path, files: dict, component: str, budgets: StorageBudgets) -> dict:
    images = []
    for name, stat in sorted(files.items()):
        if _component(Path(name)) != component:
            continue
        item = {'path': name, 'bytes': stat.st_size}
        try:
            with Image.open(directory / name) as picture:
                item.update(width=picture.width, height=picture.height, format=picture.format)
        except (OSError, ValueError, UnidentifiedImageError, Image.DecompressionBombError) as exc:
            item['header_error'] = str(exc)
        item['over_byte_budget'] = stat.st_size > budgets.screenshot_bytes
        item['over_dimension_budget'] = (item.get('width', 0) > budgets.screenshot_width
                                         or item.get('height', 0) > budgets.screenshot_height)
        images.append(item)
    sizes = [item['bytes'] for item in images]
    return {'files': len(images), 'bytes': sum(sizes),
            'median_bytes': statistics.median(sizes) if sizes else None,
            'max_bytes': max(sizes, default=None), 'captures': images}


def audit_storage(world_root: Path | str, budgets: StorageBudgets | None = None) -> dict:
    """Inventory registry bytes, history references and gross growth ratios without writing.

    Counts regular files once per path using ``st_size`` (not allocated disk bytes).
    Missing registry directories return an empty report and are never created. This
    is a non-atomic snapshot: stop concurrent registry writers for reproducible totals.
    Metadata field estimates are not additive exact on-disk contributions. No content
    hash or semantic validity checks are performed on blobs.
    """
    budgets = budgets or StorageBudgets()
    directory = Path(world_root) / 'registry'
    files, excluded = _inventory(directory)
    components = {name: {'files': 0, 'bytes': 0} for name in COMPONENTS}
    for name, stat in files.items():
        bucket = components[_component(Path(name))]
        bucket['files'] += 1
        bucket['bytes'] += stat.st_size
    journal = _journal(directory / 'journal.jsonl' if 'journal.jsonl' in files else None,
                       components['journal']['bytes'])
    references = journal.pop('references')
    blob_files = {}
    for name, stat in files.items():
        if _component(Path(name)) == 'blobs' and (key := _blob_id(Path(name).name)):
            blob_files.setdefault(key, []).append({'path': name, 'bytes': stat.st_size})
    referenced = set(references['blob']) | set(references['prior'])
    unreferenced = [item for key, items in sorted(blob_files.items())
                    if key not in referenced for item in items]
    blob_report = {
        'plan_references': sum(references['blob'].values()),
        'prior_references': sum(references['prior'].values()),
        'unique_plan_ids': len(references['blob']), 'unique_prior_ids': len(references['prior']),
        'unique_referenced_ids': len(referenced), 'stored_ids': len(blob_files),
        'missing_ids': sorted(referenced - blob_files.keys()),
        'directly_unreferenced_files': unreferenced,
        'directly_unreferenced_bytes': sum(item['bytes'] for item in unreferenced),
        'multiple_encodings': {key: items for key, items in sorted(blob_files.items())
                               if len(items) > 1},
        'references': references,
    }
    images = {state: _images(directory, files, component, budgets)
              for state, component in [('open', 'images_open'), ('closed', 'images_closed')]}
    image_links = Counter()
    for name in ('issues.json', 'issues-closed.json'):
        if name in files:
            store = json.loads((directory / name).read_text(encoding='utf-8'))
            for issue in store['issues']:
                for snag in issue['snags']:
                    if snag.get('image'):
                        image_links[snag['image']] += 1
    total = sum(row['bytes'] for row in components.values())
    history = components['journal']['bytes'] + components['blobs']['bytes']
    cells, applies = journal['registered_cells'], journal['build_attempts']
    rates = {
        'registry_bytes_per_registered_cell': total / cells if cells else None,
        'journal_blob_bytes_per_registered_cell': history / cells if cells else None,
        'journal_blob_bytes_per_build_attempt': history / applies if applies else None,
        'build_attempts_per_registered_cell': applies / cells if cells else None,
        'image_bytes_per_build_attempt': sum(i['bytes'] for i in images.values()) / applies
            if applies else None,
    }
    warnings = []
    if total > budgets.registry_bytes:
        warnings.append('registry_bytes')
    if cells and history / cells > budgets.journal_blob_bytes_per_cell:
        warnings.append('journal_blob_bytes_per_registered_cell')
    captures = [item for group in images.values() for item in group['captures']]
    for item in captures:
        if item['over_byte_budget'] or item['over_dimension_budget']:
            warnings.append(f"screenshot_budget:{item['path']}")
        if 'header_error' in item:
            warnings.append(f"image_header:{item['path']}")
    return {
        'scope': str(directory), 'byte_basis': 'logical stored file bytes (st_size), MiB=1048576',
        'snapshot': 'non-atomic; journal changes during reading are refused; use a quiet registry',
        'exclusions': list(EXCLUSIONS), 'excluded_entries': excluded,
        'total': {'files': len(files), 'bytes': total}, 'components': components,
        'journal': journal, 'blobs': blob_report, 'images': images,
        'image_links': {'references': sum(image_links.values()),
                        'missing_paths': sorted(set(image_links) - files.keys())},
        'rates': rates, 'budgets': asdict(budgets), 'warnings': warnings,
        'retention': 'Inventory only: no deletion, compression, archival or world writes. '
                     'Unreferenced does not mean safe to delete; preserve planning, prior, undo, '
                     'recovery history and issue image links.',
    }
