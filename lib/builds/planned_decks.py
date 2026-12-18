"""Saved station and structure deck levels consumed ahead of lidar railway evidence."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import structure_evidence as se


def deck_record(top, underside, reason):
    """A planned deck in the railway evidence shape."""
    return SimpleNamespace(height=se.DeckHeight(se.PLANNED, top, underside, 0, 0, reason))


def validate(rows):
    """Validate a saved ``{way id: {top, underside}}`` deck handoff."""
    if not isinstance(rows, dict):
        raise ValueError('planned_decks must be an object')
    for key, row in rows.items():
        if (not isinstance(key, str) or not isinstance(row, dict)
                or any(isinstance(row.get(k), bool) or not isinstance(row.get(k), int)
                       for k in ('top', 'underside'))):
            raise ValueError(f'planned deck {key} needs an integer top and underside')
        if row['underside'] > row['top']:
            raise ValueError(f'planned deck {key} underside exceeds top')


def recorded_decks(root):
    """Read every saved station and structure deck, refusing conflicts with both names.

    Validation is shared with each feature's loader. Equal handoffs can coexist; a
    structure split from a station therefore keeps the same railway ceiling.
    """
    from station_feature import load_spec as station_spec
    from structure_feature import load_spec as structure_spec
    out, names = {}, {}
    folder = Path(root) / 'site' / 'builds'
    for kind, load in (('station', station_spec), ('structure', structure_spec)):
        for path in sorted(folder.glob(kind + '_*.json')):
            try:
                spec = load(path)
            except (OSError, ValueError) as exc:
                raise ValueError(f'{path}: not a valid {kind} spec, so its planned decks cannot be read: {exc}') from exc
            for key, row in spec.get('planned_decks', {}).items():
                old = out.get(key)
                if old is not None and (old.height.top, old.height.underside) != (row['top'], row['underside']):
                    raise ValueError(f"{names[key]} and {spec['name']} plan deck {key} at different levels")
                out[key] = deck_record(row['top'], row['underside'], f"planned by {spec['name']}")
                names[key] = spec['name']
    return out
