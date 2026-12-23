"""Bounded building-frame acquisition; downloaded frames are not completed reads.

``prepare`` returns JSON-compatible per-building target/candidate/selected records.
``execute`` returns that plan plus per-frame availability and failure reasons. Both
are suitable inputs to the designer brief adapter; neither records evidence reads.
Only packages exposing the existing directed-frame persistence API are executable.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import street_frames as picker
from cellmath import cell_of
from imagery_download import photo_plan, planned_download, report_download

# Written by a provider's optional ``locate_aims``; camera_mc is None when unknown.
POSITION_FIELDS = ('camera_mc', 'camera_ll', 'pano_id', 'captured', 'position_reason')


def selected_provider(source, catalogue=None):
    """Resolve an explicit street-level catalogue row and its package home.

    Unsupported packages stay unavailable; there is no source fallback or listing.
    """
    from cell_sources import load_place_sources, provider_by_id, provider_package_dir
    from _provider_shim import load_provider
    data = catalogue if catalogue is not None else load_place_sources()
    row = provider_by_id(source, data)
    if row is None or 'streetlevel' not in row.get('types', []):
        raise ValueError('select a catalogue streetlevel source explicitly')
    package = provider_package_dir(source, data)
    module = None
    reason = 'selected package has no directed-frame API; metadata discovery not performed'
    if package is not None and (package / 'get' / 'streetview_sample.py').is_file():
        module = load_provider(row['id'], 'get', 'streetview_sample', package_dir=package)
        required = ('frame_url', 'save_frame', 'load_kept', 'kept_path')
        if not all(callable(getattr(module, name, None)) for name in required):
            module = None
            reason = 'selected package has an incomplete directed-frame persistence API'
    return row, module, None if module is not None else reason


def _sample_positions(root, cell):
    """The sampler's ``positions.json`` records for a cell, keyed by frame id."""
    index = Path(root) / 'instance' / 'streetview' / f'{cell[0]}_{cell[1]}' / 'positions.json'
    return json.loads(index.read_text())['frames'] if index.exists() else {}


def _place(row, found):
    """Fill a saved record that lacks a camera from its ``positions.json`` entry, if any."""
    if row.get('camera_mc') or not found:
        return
    if found.get('camera_mc'):
        row.pop('position_reason', None)
    row.update({k: found[k] for k in POSITION_FIELDS if k in found})
    row.setdefault('yaw', found.get('yaw'))


def cached_frames(cell, *, root):
    """List existing sample/kept frame metadata without reading or fetching images.

    Real panorama positions come from the kept record or the sample folder's
    ``positions.json``. A JPEG in neither stays in the report with an unknown
    camera; camera_mc is never inferred from the requested aim point (x/z).
    """
    root = Path(root)
    name = f'{cell[0]}_{cell[1]}'
    kept = root / 'site' / 'cells' / f'{name}-STREETVIEW.json'
    records = json.loads(kept.read_text())['frames'] if kept.exists() else []
    by_id = {row['id']: dict(row) for row in records}
    folder = root / 'instance' / 'streetview' / name
    positions = _sample_positions(root, cell)
    for path in sorted(folder.glob('*.jpg')):
        by_id.setdefault(path.stem, {'id': path.stem, 'camera_mc': None})
    for key, row in by_id.items():
        _place(row, positions.get(key))
    return [by_id[key] for key in sorted(by_id)]


def _share_key(provider, frame):
    """Which uncached frames of one run share a download.

    A provider with ``locate_aims`` turns the fetched yaw to face the target, so
    only frames of one target may share (the id covers source, URL and target).
    Without it the URL alone decides the picture.
    """
    if callable(getattr(provider, 'locate_aims', None)):
        return frame['id']
    return frame['source'], frame['url']


def prepare(buildings, *, source, root, to_latlon, provider=None, catalogue=None):
    """Build one aggregate request from supplied footprints, never fetch metadata/images.

    Buildings supply way_id, cells, front/street and optional disputed_detail.
    Cache reuse requires matching URL, target way and target geometry in kept
    metadata as well as an existing local image. Camera location is not coverage.
    ``provider`` is an optional test double for the selected package API.
    """
    row, resolved, unavailable = selected_provider(source, catalogue)
    provider = provider if provider is not None else resolved
    if provider is not None:
        unavailable = None
    root = Path(root)
    result = {'source': row['id'], 'provider_home': row.get('home'),
              'licence': row.get('licence'), 'metadata_requests': 0,
              'metadata_discovery': 'not needed' if provider else 'not performed',
              'unavailable_reason': unavailable, 'buildings': [], 'selected_count': 0,
              'cached_count': 0, 'image_requests': 0, 'zoom': None}
    pending = {}
    for building in buildings:
        way = str(building['way_id'])
        tgt = picker.target(building['cells'], building.get('front'), building.get('street'))
        ambiguity = building.get('ambiguous_front')
        if ambiguity:
            tgt = None
        entry = {'way_id': way, 'target': tgt,
                 'front': {'cardinal': building.get('front'), 'street': building.get('street'),
                           'source': 'street' if building.get('street') else ('cardinal' if building.get('front') else None),
                           'reason': ambiguity,
                           'status': 'ambiguous' if ambiguity else ('proposed' if tgt else 'absent')},
                 'candidates': [], 'selected': [],
                 'unavailable_reason': ambiguity or unavailable or (None if tgt else 'no front'),
                 'coverage': None, 'occlusion': None}
        result['buildings'].append(entry)
        detail = building.get('disputed_detail')
        if detail is not None and not detail.strip():
            raise ValueError('extra frame needs a named disputed detail')
        if not tgt or not provider:
            continue
        tx, tz = map(int, cell_of(tgt['x'], tgt['z']))
        kept = provider.load_kept(tx, tz)
        for aim in picker.streetview_aims(tgt):
            lat, lon = to_latlon(*aim['aim_mc'])
            url = provider.frame_url(lat, lon, aim['yaw'])
            query = parse_qs(urlsplit(url).query)
            x, z = aim['aim_mc']
            # Rounded aim labels describe geometry, not exact image requests.
            # The target is part of the file name: a provider may turn the fetched yaw to face it.
            request_id = hashlib.sha256(json.dumps([row['id'], url, tgt], sort_keys=True).encode()).hexdigest()
            frame = {**aim, 'aim_id': aim['id'], 'id': f'street-frame-{request_id}',
                     'source': row['id'], 'url': url, 'x': x, 'z': z,
                     'lat': lat, 'lon': lon, 'cell': [tx, tz], 'way_id': way,
                     'target': tgt, 'target_way': way,
                     'width': query.get('w', [None])[0], 'height': query.get('h', [None])[0],
                     'attribution': row.get('licence'), 'captured': None}
            entry['candidates'].append(frame)
        for i, candidate in enumerate(entry['candidates'][:2 if detail else 1]):
            frame = {**candidate, 'role': 'primary' if i == 0 else 'extra',
                     'reason': 'full exterior primary' if i == 0 else detail,
                     'crop': None}
            rel = f"photos/streetview/{tx}_{tz}/{frame['id']}.jpg"
            hit = next((f for f in kept if f.get('source') == frame['source'] and
                        f.get('url') == frame['url'] and
                        str(f.get('target_way')) == way and f.get('target') == tgt and
                        f.get('path') and (root / 'reference' / f['path']).is_file()), None)
            frame.update(path=str(root / 'reference' / (hit['path'] if hit else rel)),
                         reference_path=hit['path'] if hit else rel, cached=bool(hit),
                         status='available' if hit else 'pending')
            if hit:
                frame.update(captured=hit.get('captured'), attribution=hit.get('attribution', frame['attribution']))
                # The saved image faces its recorded yaw, which may not be the requested one.
                frame.update({k: hit[k] for k in (*POSITION_FIELDS, 'yaw', 'requested_yaw') if k in hit})
                _place(frame, _sample_positions(root, (tx, tz)).get(hit['id']))
            entry['selected'].append(frame)
            result['selected_count'] += 1
            result['cached_count'] += int(bool(hit))
            if not hit:
                shared = pending.setdefault(_share_key(provider, frame), frame)
                # Identical requests share the first planned file even across cells.
                frame.update(path=shared['path'], reference_path=shared['reference_path'])
    frames = list(pending.values())
    result['image_requests'] = len(frames)
    if callable(getattr(provider, 'locate_aims', None)):
        result['metadata_requests'] = len({(f['lat'], f['lon']) for f in frames})
        result['metadata_discovery'] = 'panorama position per uncached aim point'
    result['download'] = photo_plan(row['id'], frames) if frames else None
    result['estimated_bytes'] = result['download']['estimated_bytes'] if frames else 0
    result['actual_hosts'] = sorted({urlsplit(f['url']).hostname for b in result['buildings'] for f in b['candidates']})
    return result


def execute(plan, *, provider, root, dry_run=False):
    """Print and log the complete plan, then fetch only selected uncached frames.

    Returns the plan with availability records; provider failure preserves its
    reason and never starts a fallback. A dry run writes only the shared log.
    """
    print(json.dumps(plan))
    download = plan['download']
    if download:
        report_download(download, dry_run=dry_run, root=Path(root))
    locate = getattr(provider, 'locate_aims', None)
    positions = {}
    if download and callable(locate):
        pending = list({_share_key(provider, f): f for b in plan['buildings']
                        for f in b['selected'] if not f['cached']}.items())
        found = locate([f for _, f in pending], dry_run=dry_run, root=Path(root))
        positions = {key: fields for (key, _), fields in zip(pending, found)}
    if dry_run or not download:
        return plan
    done = {}
    with planned_download(download):
        for building in plan['buildings']:
            for frame in building['selected']:
                if frame['cached']:
                    continue
                tx, tz = frame['cell']
                key = _share_key(provider, frame)
                frame.update(positions.get(key, {}))
                if key not in done:
                    try:
                        rel = provider.save_frame(tx, tz, frame, frame['reason'])
                        done[key] = {'status': 'available', 'reference_path': rel,
                                     'path': str(Path(root) / 'reference' / rel)}
                    except picker.BlankFrame as exc:
                        done[key] = {'status': 'unavailable', 'unavailable_reason': str(exc),
                                     'camera_mc': None, 'position_reason': str(exc)}
                    except Exception as exc:
                        done[key] = {'status': 'unavailable', 'unavailable_reason': str(exc)}
                frame.update(done[key])
                if frame['status'] == 'available':
                    kept = provider.load_kept(tx, tz)
                    # Preserve existing attribution and unrelated sampler records.
                    record = {**frame, 'path': frame['reference_path'], 'kept': date.today().isoformat()}
                    kept = [f for f in kept if not (str(f.get('target_way')) == frame['target_way'] and (
                        f['id'] == frame['id'] or
                        (f.get('url') == frame['url'] and f.get('target') == frame['target'])))]
                    kept.append(record)
                    path = provider.kept_path(tx, tz)
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(json.dumps({'cell': f'{tx},{tz}', 'frames': kept}, indent=1) + '\n')
    return plan


def main(argv=None):
    """Run directed acquisition for explicitly selected world, ways and source."""
    from script_env import make_parser, ROOT
    parser = make_parser(__doc__)
    parser.add_argument('--ways', required=True)
    parser.add_argument('--source', required=True)
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--extra', action='append', default=[], metavar='WAY=DETAIL')
    args = parser.parse_args(argv)
    from osm_footprints import OSMIndex
    from typology_spec import load_buildings, _front, _facing, _centroid
    from world_frame import mc_to_wgs84
    ways = args.ways.split(',')
    extras = dict(item.split('=', 1) for item in args.extra)
    if set(extras) - set(ways):
        parser.error('--extra way must occur in --ways')
    buildings, streets = load_buildings(OSMIndex(read_only=True), way_ids=ways,
                                       lidar=lambda _: None, profile_at=lambda *_: None, rises=lambda _: {})
    selected = []
    for b in buildings:
        if b['way_id'] not in ways:
            continue
        front, _ = _front(b['cells'], streets, None) if b['cells'] else (None, None)
        hit = _facing(_centroid(b['cells']), streets) if front else None
        selected.append({**b, 'front': front, 'street': hit[1:] if hit else None,
                         'disputed_detail': extras.get(b['way_id'])})
    row, provider, _ = selected_provider(args.source)
    plan = prepare(selected, source=row['id'], root=ROOT, to_latlon=mc_to_wgs84, provider=provider)
    result = execute(plan, provider=provider, root=ROOT, dry_run=args.dry_run)
    if not args.dry_run:
        print(json.dumps(result))
    return 0
