"""Report building evidence and missing street reads for combined feature runs.

The spec records reads, not merely available files. The finished plan supplies
door leaves and window-fit outcomes; apply stores these same lines in its journal.
"""
from __future__ import annotations

from house_footprints import footprint_labels


FACE_NAMES = {'N': 'north', 'E': 'east', 'S': 'south', 'W': 'west'}
# A face losing more than this share of its intended openings is a spec/wall mismatch (#533).
WINDOW_DROP_SHARE = 0.25


def window_fit_summary(candidates, writes: dict, report: dict) -> dict:
    """Count intended connected openings per face, alongside voxel fit outcomes.

    An opening joins adjacent intended glazing along the face or vertically.
    A partly clipped opening is distinct from an opening dropped in full.
    """
    faces = {}
    for window in candidates:
        faces.setdefault(window.face, set()).add(window.pos)
    result = {}
    for face, positions in faces.items():
        remaining = set(positions)
        total = dropped = partial = 0
        dx, dz = (1, 0) if face in 'NS' else (0, 1)
        offsets = ((dx, 0, dz), (-dx, 0, -dz), (0, 1, 0), (0, -1, 0))
        while remaining:
            todo = [remaining.pop()]
            component = set(todo)
            while todo:
                x, y, z = todo.pop()
                for ox, oy, oz in offsets:
                    q = (x + ox, y + oy, z + oz)
                    if q in remaining:
                        remaining.remove(q)
                        component.add(q)
                        todo.append(q)
            kept = sum(p in writes for p in component)
            total += 1
            dropped += int(kept == 0)
            partial += int(0 < kept < len(component))
        result[face] = {'outcomes': dict(report[face]), 'intended_openings': total,
                        'dropped_openings': dropped, 'partial_openings': partial}
    return result


def validate_reads(spec: dict, path) -> None:
    """Validate optional label-keyed evidence_reads; absent reads remain unknown."""
    reads = spec.get('evidence_reads', {})
    if not isinstance(reads, dict):
        raise SystemExit(f'{path}: evidence_reads must be an object')
    for label, row in reads.items():
        if label not in footprint_labels(spec) or not isinstance(row, dict):
            raise SystemExit(f'{path}: evidence_reads[{label}] needs a known label and object')
        if set(row) - {'street_photos', 'front_aerial', 'front_street', 'roof_colour_override', 'roof_colour',
                           'roof_samples'}:
            raise SystemExit(f'{path}: unknown evidence_reads[{label}] field')
        photos = row.get('street_photos', [])
        if not isinstance(photos, list) or any(not isinstance(p, str) or not p.strip() for p in photos):
            raise SystemExit(f'{path}: evidence_reads[{label}].street_photos needs read evidence ids')
        if 'front_aerial' in row and (not isinstance(row['front_aerial'], str) or not row['front_aerial'].strip()):
            raise SystemExit(f'{path}: evidence_reads[{label}].front_aerial needs checked aerial evidence id')
        checked = row.get('front_street')
        if checked is not None and (not isinstance(checked, dict)
                or not isinstance(checked.get('face'), str) or checked['face'] not in FACE_NAMES
                or not isinstance(checked.get('evidence_ids'), list) or not checked['evidence_ids']
                or any(not isinstance(p, str) or not p.strip() or p not in photos for p in checked['evidence_ids'])):
            raise SystemExit(f'{path}: evidence_reads[{label}].front_street needs a face and read street photo ids')
        colour = row.get('roof_colour')
        if colour is not None and (not isinstance(colour, dict)
                or colour.get('source') not in ('image', 'class default', 'district default')
                or not isinstance(colour.get('family'), str) or not colour['family'].strip()):
            raise SystemExit(f'{path}: roof_colour needs an image or default source and family')
        samples = row.get('roof_samples')
        if samples is not None:
            from roof_colour_evidence import validate_block
            if not isinstance(samples, dict):
                raise SystemExit(f'{path}: evidence_reads[{label}].roof_samples must be an object keyed by roof scope')
            for scope, block in samples.items():
                validate_block(block, f'{path}: evidence_reads[{label}].roof_samples[{scope!r}]')
        override = row.get('roof_colour_override')
        if override is not None and (not isinstance(override, dict) or any(
                not isinstance(override.get(k), str) or not override[k].strip()
                for k in ('measured', 'image', 'reason'))):
            raise SystemExit(f'{path}: roof_colour_override needs measured, image and reason')


def _photo_reads(value) -> set[str]:
    """Recognize existing photo-read provenance without treating availability as a read."""
    if isinstance(value, dict):
        prov = value.get('provenance') or {}
        found = set(prov.get('evidence_ids') or []) if (
            prov.get('source') == 'photo_read' and not prov.get('unresolved_reason')) else set()
        for child in value.values():
            found.update(_photo_reads(child))
        return found
    if isinstance(value, list):
        return set().union(*(_photo_reads(v) for v in value)) if value else set()
    return set()


def street_read_gaps(spec: dict) -> list[dict]:
    """Missing per-building photo reads in a combined feature run, with the clear command.

    Availability is insufficient: generated reads or existing resolved photo provenance
    must name an inspected frame. This helper never fetches imagery or calls a designer.
    """
    walled = {way: label for way, label in spec['ways'].items() if label not in (spec.get('covers') or {})}
    if len(walled) < 2:
        return []
    missing = []
    for way, label in walled.items():
        photos = set((spec.get('evidence_reads', {}).get(label) or {}).get('street_photos') or [])
        for key in ('facade_plan', 'details', 'signs'):
            photos.update(_photo_reads((spec.get(key) or {}).get(label)))
        if not photos:
            missing.append((way, label))
    if not missing:
        return []
    import shlex
    ways = ' '.join(shlex.quote(str(way)) for way in spec['ways'])
    return [{'text': 'street-level run read missing for ' + ', '.join(label for _way, label in missing),
             'clear': f'python3 scripts/typology_spec.py --world <world> --ways {ways} '
                      '(read street fronts, review and regenerate the spec)'}]


def read_parts(spec: dict, label: str) -> list[str]:
    """Plain read statements, shared by generated specs and finished plans."""
    reads = (spec.get('evidence_reads') or {}).get(label) or {}
    photos = set(reads.get('street_photos') or [])
    for key in ('facade_plan', 'details', 'signs'):
        photos.update(_photo_reads((spec.get(key) or {}).get(label)))
    if photos:
        street = f'street photo read: {", ".join(sorted(photos))}'
    elif 'street_photos' in reads:
        street = 'street photo absent (none read)'
    else:
        street = 'street photo read unrecorded'
    checked = reads.get('front_street') or {}
    aerial = reads.get('front_aerial')
    front = (f'front checked against aerial: {aerial}' if aerial else
             'front unverified (dry-run output only; aerial check unrecorded)')
    if checked:
        front = f'front {checked["face"]} checked against street photos: ' + ', '.join(checked['evidence_ids'])
    override = reads.get('roof_colour_override')
    roof = (f'roof colour image override: measured {override["measured"]} -> '
            f'{override["image"]} ({override["reason"]})' if override else
            'roof colour image override: none recorded')
    colour = reads.get('roof_colour')
    if colour:
        roof += f"; roof colour {colour['family']} ({colour['source']})"
    from roof_colour_evidence import summary_part
    sampled = summary_part(spec, label)
    if sampled:
        roof += '; ' + sampled
    return [street, front, roof]


def door_columns(plan, building):
    """Final planned door leaves belonging to this building, including displaced panels."""
    own = set(building.cells) | set(getattr(building, 'door_cells', ()) or ())
    return {(x, z) for (x, y, z), state in plan.cells.items()
            if (x, z) in own and state.split('[')[0].endswith('_door')
            and 'half=lower' in state}


def attach_summary(plan, spec: dict, buildings, window_reports: dict) -> list[str]:
    """Attach and print one handback line per building, using finished geometry.

    Door counts are leaves. Missing counts include unresolved/skipped specified
    leaves, or one missing entrance when a building has no specified doors.
    Window counts distinguish whole/partial openings and intended glass voxels
    per face (shared corners count per face).
    """
    lines = []
    for building in buildings:
        label = building.no
        if getattr(building, 'volume_of', None):
            continue
        rows = ((spec.get('facade_plan') or {}).get(label) or {}).get('entrances') or []
        doors = door_columns(plan, building)
        evidence = getattr(building, 'door_provenance', {})
        guessed = sum((evidence.get(c) or {}).get('source') not in
                      ('register_entry', 'given_coordinate', 'photo_read') for c in doors)
        placements = getattr(building, 'entrance_placements', {})
        missing = (sum(max(0, (row.get('leaves') or 1) - len(doors & placements.get(i, set())))
                       for i, row in enumerate(rows)) if rows else int(not doors))
        door = f'doors guessed {guessed}, missing {missing} ({label}; {len(doors)} placed leaves)'
        if not doors:
            door += ('; WARNING: no door; no portal-register entry or photo entrance supplied'
                     if not rows else '; WARNING: no door; supplied entrances unresolved or not fitted')
        dropped = []
        for face, fit in sorted(window_reports.get(label, {}).items()):
            counts = fit['outcomes']
            omitted = sum(n for reason, n in counts.items() if reason not in ('panes', 'solid-glass'))
            if omitted:
                reasons = ', '.join(f'{reason}={n}' for reason, n in sorted(counts.items())
                                    if reason not in ('panes', 'solid-glass'))
                dropped.append(f'{FACE_NAMES[face]} face {fit["dropped_openings"]} of '
                               f'{fit["intended_openings"]} openings dropped, '
                               f'{fit["partial_openings"]} partly dropped; '
                               f'{omitted} of {sum(counts.values())} glass voxels dropped ({reasons})')
        heavy = [FACE_NAMES[face] for face, fit in sorted(window_reports.get(label, {}).items())
                 if fit['intended_openings'] and fit['dropped_openings'] > WINDOW_DROP_SHARE * fit['intended_openings']]
        windows = ('WARNING: windows dropped: ' + ', '.join(dropped) if dropped else
                   'windows dropped: 0 openings' if label in window_reports else 'window fit unrecorded')
        if heavy:
            windows += (f'; WARNING: more than a quarter of the openings dropped on the {", ".join(heavy)} '
                        f'face; the spec window rows do not fit the built wall')
        parts = read_parts(spec, label)
        parts[1:1] = [door, windows]
        lines.append(f'{spec["name"]} / {label} evidence: ' + '; '.join(parts))
    plan.evidence_summary = lines
    # A roof material with no recorded colour sample warns (readiness survey, dry run) and never blocks apply (#572).
    from roof_colour_evidence import warning_lines
    plan.evidence_warnings = warning_lines(spec)
    for line in lines + plan.evidence_warnings:
        print(line)
    return lines


def generated_summary(spec: dict, builder: str) -> list[str]:
    """Report read provenance before geometry is fitted by the named builder."""
    lines = []
    for label in sorted(footprint_labels(spec)):
        parts = read_parts(spec, label)
        parts += [f'door placement and window fit not evaluated; run {builder} dry run for counts']
        lines.append(f'{spec["name"]} / {label} evidence: ' + '; '.join(parts))
    return lines


def status_lines(registry, name: str) -> list[str]:
    """Use only the latest live build's snapshot; never borrow an undone/older read."""
    for entry in reversed(registry.entries(plan=name)):
        if entry.kind == 'build' and entry.status == 'landed' and not entry.undone:
            return entry.meta.get('evidence_summary') or ['evidence summary unrecorded']
    return ['evidence summary unrecorded']
