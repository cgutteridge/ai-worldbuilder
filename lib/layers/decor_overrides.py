"""Opt-in hedge overrides for the decor layer, and the evidence label for hedges (#497).

Hedges read from the aerial (a dark-green strip) are inference, not mapped fact: the aerial
is stitched from different dates, so patch colour is not species or density evidence. By
default every aerial hedge is planted. A builder who has a designer note about them (hedges
against buildings, garage doors, footpaths) can opt in to drop some columns instead of
all-or-nothing. Only hedges whose provenance source is ``aerial`` are touched; mapped
(``vector_map``) and photo-read hedges are observed evidence and always stay.

Pure functions: no world, no I/O. ``decor_layer.plan_cell`` supplies the column sets.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any, Iterable, Mapping, Sequence

import provenance as prov

HEDGE_EXCLUSIONS = ('buildings', 'doors', 'footpaths')
INFERRED = 'inferred'
_CONFIDENCE_RANK = {'high': 0, 'medium': 1, 'low': 2}
_REASON = {
    'buildings': 'override: hedge touches a building',
    'doors': 'override: hedge touches a door or entrance',
    'footpaths': 'override: hedge touches a footpath',
    'cap': 'override: hedge column cap reached',
}


@dataclass(frozen=True)
class HedgeOverrides:
    """Flags for dropping aerial-inferred hedge columns; the default changes nothing.

    @param exclude: any of ``HEDGE_EXCLUSIONS``; drop inferred columns touching those
    @param max_columns: keep at most this many inferred hedge columns (whole strips, best evidence first)
    @param aerial_date: ISO date of the aerial the hedges were read from, when known (label only)
    """

    exclude: tuple[str, ...] = ()
    max_columns: int | None = None
    aerial_date: str = ''

    def __post_init__(self):
        bad = [e for e in self.exclude if e not in HEDGE_EXCLUSIONS]
        if bad:
            raise ValueError(f'hedge exclusion must be one of {HEDGE_EXCLUSIONS}, got {bad}')
        if self.max_columns is not None and self.max_columns < 0:
            raise ValueError('hedge max columns must be zero or more')
        if self.aerial_date:
            date.fromisoformat(self.aerial_date)

    def active(self) -> bool:
        """True when any column-dropping flag is set (the aerial date alone only labels)."""
        return bool(self.exclude) or self.max_columns is not None

    def record(self) -> dict[str, Any]:
        """The flags that were set, for the journal note; empty when none were."""
        out: dict[str, Any] = {}
        if self.exclude:
            out['hedge_exclude'] = list(self.exclude)
        if self.max_columns is not None:
            out['hedge_max_columns'] = self.max_columns
        if self.aerial_date:
            out['aerial_date'] = self.aerial_date
        return out


def is_inferred_hedge(item: Mapping[str, Any]) -> bool:
    """True for a hedge barrier whose evidence is the aerial."""
    return (item.get('role') == 'barrier' and item.get('kind') == 'hedge'
            and (item.get(prov.PROVENANCE_KEY) or {}).get('source') == 'aerial')


def touches(q: tuple[int, int], columns: set[tuple[int, int]]) -> bool:
    """True when ``q`` is in ``columns`` or one of its eight neighbours is."""
    return any((q[0] + dx, q[1] + dz) in columns for dx in (-1, 0, 1) for dz in (-1, 0, 1))


def outbuilding_door_columns(report: Iterable[Mapping[str, Any]]) -> set[tuple[int, int]]:
    """Door cells of placed outbuildings (``door.cell``), where a row has one."""
    out: set[tuple[int, int]] = set()
    for row in report:
        cell = (row.get('door') or {}).get('cell')
        if cell:
            out.add((int(cell[0]), int(cell[1])))
    return out


def apply_hedge_overrides(
    items: Sequence[Mapping[str, Any]],
    overrides: HedgeOverrides | None,
    *,
    buildings: set[tuple[int, int]],
    doors: set[tuple[int, int]],
    footpaths: set[tuple[int, int]],
) -> tuple[list[dict[str, Any]], list[tuple[dict[str, Any], tuple[int, int], str]]]:
    """Drop aerial-inferred hedge columns the flags exclude.

    Exclusions run first, per column (first matching reason wins: buildings, doors,
    footpaths). The cap then keeps whole strips, higher confidence then plan id first, and
    skips a strip that would pass the cap. Items that are not inferred hedges pass through.

    @param items: barrier plan items
    @param overrides: flags; ``None`` or inactive returns the items unchanged
    @param buildings: building columns (touching means the column or a neighbour is one)
    @param doors: door and entrance columns
    @param footpaths: path-line columns
    @returns: ``(kept items, [(item, column, reason)] dropped columns)``
    """
    if overrides is None or not overrides.active():
        return list(items), []
    sets = {'buildings': buildings, 'doors': doors, 'footpaths': footpaths}
    dropped: list[tuple[dict[str, Any], tuple[int, int], str]] = []
    kept: list[dict[str, Any]] = []
    for item in items:
        if not is_inferred_hedge(item):
            kept.append(dict(item))
            continue
        cols = []
        for raw in item.get('cells') or []:
            q = (int(raw[0]), int(raw[1]))
            why = next((e for e in HEDGE_EXCLUSIONS
                        if e in overrides.exclude and touches(q, sets[e])), None)
            if why:
                dropped.append((dict(item), q, _REASON[why]))
            else:
                cols.append(list(q))
        if cols:
            kept.append({**item, 'cells': cols})
    if overrides.max_columns is not None:
        inferred = sorted((i for i in kept if is_inferred_hedge(i)),
                          key=lambda i: (_CONFIDENCE_RANK.get((i.get(prov.PROVENANCE_KEY) or {}).get('confidence'), 3),
                                         str(i.get('id'))))
        room = overrides.max_columns
        drop_ids = set()
        for item in inferred:
            n = len(item['cells'])
            if n <= room:
                room -= n
            else:
                drop_ids.add(id(item))
                dropped.extend((dict(item), (int(c[0]), int(c[1])), _REASON['cap']) for c in item['cells'])
        kept = [i for i in kept if id(i) not in drop_ids]
    return kept, dropped


def hedge_evidence(barrier_report: Iterable[Mapping[str, Any]], aerial_date: str = '') -> dict[str, Any]:
    """Placed hedge columns by evidence source; aerial ones are labelled ``inferred``.

    @param barrier_report: placed barrier rows (one per column, with ``kind`` and ``source``)
    @param aerial_date: ISO date of the aerial, when known
    @returns: ``{'columns', 'by_source', 'inferred', 'aerial_date'}``; empty dict when no hedges
    """
    by_source: dict[str, int] = {}
    for row in barrier_report:
        if row.get('kind') == 'hedge':
            src = row.get('source') or 'unknown'
            by_source[src] = by_source.get(src, 0) + 1
    if not by_source:
        return {}
    return {'columns': sum(by_source.values()), 'by_source': by_source,
            'inferred': by_source.get('aerial', 0), 'aerial_date': aerial_date or None}


def aerial_phrase(aerial_date: str | None) -> str:
    """The caveat that goes with an aerial-inferred label."""
    when = f'aerial dated {aerial_date}' if aerial_date else 'aerial date not recorded'
    return f'{when}; aerial colour is not species or density evidence'


def evidence_line(evidence: Mapping[str, Any]) -> str:
    """One summary line: hedge columns by source, the aerial ones labelled ``inferred``."""
    if not evidence:
        return ''
    parts = []
    for src, n in sorted(evidence['by_source'].items()):
        if src == 'aerial':
            parts.append(f'{INFERRED} {n} ({aerial_phrase(evidence.get("aerial_date"))})')
        else:
            parts.append(f'{src} {n}')
    return f'hedges: {evidence["columns"]} columns; ' + ', '.join(parts)


def journal_note(overrides: HedgeOverrides | None, evidence: Mapping[str, Any],
                 dropped: Mapping[str, int]) -> str:
    """The decor journal note: flags with their values, columns dropped by reason, hedge evidence."""
    bits = []
    record = overrides.record() if overrides else {}
    if record:
        bits.append('overrides: ' + ', '.join(f'{k}={v if not isinstance(v, list) else ",".join(v)}'
                                              for k, v in record.items()))
    if dropped:
        bits.append('hedge columns dropped: ' + ', '.join(f'{r} {n}' for r, n in sorted(dropped.items())))
    line = evidence_line(evidence)
    if line:
        bits.append(line)
    return '; '.join(bits)


def dropped_counts(dropped: Iterable[tuple[Any, Any, str]]) -> dict[str, int]:
    """Dropped columns counted by reason."""
    out: dict[str, int] = {}
    for _item, _q, reason in dropped:
        out[reason] = out.get(reason, 0) + 1
    return out
