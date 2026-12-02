"""Surface available entrance and imagery evidence before feature design and review."""
from __future__ import annotations

from pathlib import Path


def _way_id(value):
    """Compare numeric OSM way ids independently of their display prefix."""
    value = str(value)
    return value[1:] if value.startswith('w') and value[1:].isdigit() else value


def building_inputs(ways, *, index, portals_for, manifest, root):
    """Collect per-way register entries and missing local manifest files, without reads.

    ``index`` and ``portals_for`` are the footprint index and optional provider boundary.
    Match by footprint geometry rather than equating a spec label to a register building id.
    Manifest paths are relative to the world's reference directory (or absolute).
    """
    root = Path(root)
    rows = []
    for way, label in ways.items():
        rings = [r for r, props in (index.buildings if index is not None else [])
                 if _way_id(props.get('osm_way_id') or props.get('osm_id')) == _way_id(way)]
        portals = {}
        for footprint in rings:
            for portal in portals_for(footprint) if portals_for is not None else []:
                portals[str(portal['id'])] = portal
        entries = []
        for pid, portal in sorted(portals.items()):
            images = list(portal.get('images') or [])
            cached = root / 'reference' / 'photos' / 'portals'
            local = [str(p) for ext in ('.jpg', '.jpeg', '.png', '.webp')
                     if (p := cached / (pid + ext)).is_file()]
            entries.append({'id': pid, 'label': portal.get('label', ''),
                            'x': portal.get('x'), 'z': portal.get('z'),
                            'photo_paths': local or [str(cached / (pid + '.jpg'))],
                            'images': images})
        points = [p for r in rings for ring in r for p in ring]
        bbox = ((min(p[0] for p in points), min(p[1] for p in points),
                 max(p[0] for p in points), max(p[1] for p in points)) if points else None)
        missing = []
        for item in manifest:
            box = item.get('bbox_mc')
            matches = bbox and box and not (box[2] < bbox[0] or box[0] > bbox[2]
                                           or box[3] < bbox[1] or box[1] > bbox[3])
            if not matches or not item.get('path'):
                continue
            path = root / 'reference' / item['path']
            if not path.is_file():
                missing.append({'id': item.get('id', ''), 'path': str(path)})
        status = ('unconfigured' if portals_for is None else
                  'matched' if rings else 'footprint unavailable; register match not evaluated')
        rows.append({'way_id': str(way), 'label': label, 'portal_status': status,
                     'portals': entries, 'missing_evidence': missing})
    return rows


def load_inputs(ways, *, index):
    """Read this world's optional register and imagery manifest for an existing index."""
    from script_env import ROOT
    from world_provider import load_world_provider
    from ref_manifest import load_manifest
    provider = load_world_provider('entrance_register', 'portals.py', 'portals', optional=True)
    return building_inputs(ways, index=index, portals_for=provider.for_footprint if provider else None,
                           manifest=load_manifest(ROOT / 'reference' / 'manifest.jsonl'), root=ROOT)


def input_lines(rows):
    """Format the same source inventory for designer briefs and feature dry runs."""
    lines = []
    for row in rows:
        prefix = f"{row['label']} (way {row['way_id']})"
        if row['portals']:
            lines.append(f"{prefix}: portal-register entries ({len(row['portals'])}):")
            for p in row['portals']:
                lines.append(f"  {p['id']} {p['label']!r} at {p['x']},{p['z']}; photos: "
                             + ', '.join(p['photo_paths']))
        elif row['portal_status'] in ('matched', 'unconfigured'):
            lines.append(f"{prefix}: no portal-register entries"
                         + (' (provider unconfigured)' if row['portal_status'] == 'unconfigured' else ''))
        else:
            lines.append(f"{prefix}: {row['portal_status']}")
        for item in row['missing_evidence']:
            lines.append(f"  missing local evidence: {item['id']} {item['path']}")
    return lines
