"""Opt-in prepared street frames for manual and agent feature designers.

This adapter never acquires images or chooses building geometry. A designer
receives the enriched brief before writing a spec and returns explicit read
outcomes separately. Availability and attachment alone never record a read.
"""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path


def prepare_brief(brief: dict, prepared_frames: dict | None = None, *, source_inputs=None) -> dict:
    """Attach at most one primary per way in ``brief['ways']``; preserve uncertainty.

    With no requested preparation the brief is unchanged. The supplied plan is
    the result of street_frame_acquisition.prepare/execute, not an image read.
    """
    result = deepcopy(brief)
    if source_inputs is not None:
        from feature_evidence import input_lines
        result['source_inputs'] = deepcopy(source_inputs)
        result['source_input_lines'] = input_lines(source_inputs)
    if prepared_frames is None:
        return result
    entries = {str(b['way_id']): b for b in prepared_frames['buildings']}
    rows = []
    for way, label in brief['ways'].items():
        building = entries.get(str(way), {})
        primary = next((f for f in building.get('selected', []) if f.get('role') == 'primary'), None)
        reason = building.get('unavailable_reason')
        if not building:
            reason = 'target missing from prepared frames'
        elif primary is None:
            reason = reason or 'no primary frame'
        elif str(primary.get('target_way')) != str(way) or primary.get('target') != building.get('target'):
            reason = 'prepared frame target identity mismatch'
            primary = None
        elif primary.get('status') != 'available':
            reason = primary.get('unavailable_reason') or reason or 'primary frame unavailable'
        elif not primary.get('path') or not Path(primary['path']).is_absolute() or not Path(primary['path']).is_file():
            reason = 'primary frame file unavailable'
        rows.append({'way_id': str(way), 'label': label,
                     'target': deepcopy(building.get('target')), 'front': deepcopy(building.get('front')),
                     'coverage': building.get('coverage'), 'occlusion': building.get('occlusion'),
                     'primary': deepcopy(primary), 'unavailable_reason': reason})
    result['street_frames'] = rows
    result['street_frame_instructions'] = (
        'For each target, check photo/footprint identity before interpretation. '
        'One full exterior primary is attached per building when available. '
        'Coverage and occlusion may be unknown; retain hidden or disputed facts as uncertain. '
        'Return street_frame_reads keyed by label, each a list of '
        '{id, identity: matched|rejected|unknown, status: read|failed|unread, reason}. '
        'Only an explicit matched/read outcome is a completed read. Then write the feature spec.')
    return result


def complete_spec(spec: dict, brief: dict, street_frame_reads: dict | None = None) -> dict:
    """Copy only explicit matched completed reads into the existing evidence schema.

    Missing/rejected/failed reads remain informational and retain reasons in
    spec notes. No prepared brief means legacy evidence fields stay untouched.
    """
    result = deepcopy(spec)
    from lidar_notes import validate_notes
    validate_notes(result, 'feature designer handback')
    if 'street_frames' not in brief:
        return result
    outcomes = street_frame_reads or {}
    for row in brief['street_frames']:
        label, way = row['label'], row['way_id']
        if str(next((w for w, lab in spec['ways'].items() if lab == label), '')) != way:
            raise ValueError(f'designer spec target changed for {label}')
        frame = row['primary']
        completed, reasons = [], []
        if row['unavailable_reason']:
            reasons.append(row['unavailable_reason'])
        for outcome in outcomes.get(label, []):
            if frame is None or outcome.get('id') != frame['id']:
                reasons.append('read outcome does not match attached target frame')
            elif outcome.get('identity') != 'matched':
                reasons.append(outcome.get('reason') or 'designer did not confirm target identity')
            elif outcome.get('status') != 'read':
                reasons.append(outcome.get('reason') or 'designer did not complete frame read')
            elif not row['unavailable_reason']:
                completed.append(frame['id'])
        result.setdefault('evidence_reads', {}).setdefault(label, {})['street_photos'] = sorted(set(completed))
        if not completed and not reasons:
            reasons.append('designer reported no completed street frame read')
        if reasons:
            note = f"Street frame {label} (way {way}): {'; '.join(dict.fromkeys(reasons))}"
            result['notes'] = '\n'.join(filter(None, (result.get('notes', ''), note)))
    from build_evidence import validate_reads
    validate_reads(result, 'feature designer handback')
    return result


def design(brief: dict, *, designer, prepared_frames: dict | None = None, source_inputs=None) -> dict:
    """Call a feature designer with frames before spec writing, or preserve a legacy call.

    Opt-in designers return ``{spec, street_frame_reads}``; legacy designers
    receive their original brief and return their original spec unchanged.
    ``designer`` is the agent integration/test boundary, not an imagery reader.
    """
    if prepared_frames is None:
        return designer(prepare_brief(brief, source_inputs=source_inputs))
    enriched = prepare_brief(brief, prepared_frames, source_inputs=source_inputs)
    handback = designer(enriched)
    return complete_spec(handback['spec'], enriched, handback.get('street_frame_reads'))


def main(argv=None):
    """Print a prepared designer brief or reconcile its explicit read handback.

    Inputs/outputs are explicit local JSON paths; no model, network or world
    mutation occurs. Redirect stdout to the chosen brief/spec destination.
    """
    from script_env import make_parser
    parser = make_parser(__doc__)
    parser.add_argument('action', choices=('prepare', 'complete'))
    parser.add_argument('--brief', required=True, type=Path)
    parser.add_argument('--frames', type=Path)
    parser.add_argument('--spec', type=Path)
    parser.add_argument('--reads', type=Path)
    args = parser.parse_args(argv)
    brief = json.loads(args.brief.read_text())
    if args.action == 'prepare':
        if args.spec or args.reads:
            parser.error('prepare takes --brief and optional --frames')
        frames = json.loads(args.frames.read_text()) if args.frames else None
        from feature_evidence import load_inputs
        from osm_footprints import OSMIndex
        result = prepare_brief(brief, frames, source_inputs=load_inputs(brief['ways'], index=OSMIndex()))
    else:
        if not args.spec or args.frames:
            parser.error('complete requires --spec and optional --reads')
        reads = json.loads(args.reads.read_text()) if args.reads else None
        result = complete_spec(json.loads(args.spec.read_text()), brief, reads)
    print(json.dumps(result, indent=2))
    return 0
