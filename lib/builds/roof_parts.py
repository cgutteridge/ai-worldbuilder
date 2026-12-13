"""Designer roof-parts table: named roof parts, vocabulary gaps and stale specs (#533).

A designer lists the roof's parts from the street photos and aerial *before* it
picks spec vocabulary. Each part is a row of the optional feature-spec key
``roof_parts``::

    {"part": "main hall", "sources": ["street:40", "aerial", "lidar"],
     "builds": "roofs.w40 region 0 (gable along axis_deg 69)"}
    {"part": "terrace railings", "sources": ["street:40-A"],
     "gap": "no railing detail kind"}

A row has exactly one of ``builds`` (which spec entry builds it) or ``gap``
(why the spec vocabulary cannot express it; the part is then not built rather
than faked). ``roof_rules`` records the :data:`ROOF_RULES_VERSION` the designer
worked against. Both keys are optional: a spec without them still builds, and
the dry run says what is missing.
"""
from __future__ import annotations

# Bump when a roof-rule fix changes how an already-written spec builds, and say
# which fix in rules/building-review.md. A spec whose ``roof_rules`` is older (or
# absent) gets a dry-run warning asking the designer to re-check its roof parts.
ROOF_RULES_VERSION = '2026-12-02'

# A source id that is only lidar is a measurement, not a photo or aerial read.
MEASURED_ONLY = 'lidar'


def validate(spec: dict, path) -> None:
    """Raise SystemExit when ``roof_parts`` or ``roof_rules`` is malformed; absent is fine."""
    rules = spec.get('roof_rules')
    if rules is not None and (not isinstance(rules, str) or not rules.strip()):
        raise SystemExit(f'{path}: roof_rules must be a version string such as {ROOF_RULES_VERSION}')
    rows = spec.get('roof_parts')
    if rows is None:
        return
    if not isinstance(rows, list) or not rows:
        raise SystemExit(f'{path}: roof_parts must be a non-empty list of part rows')
    for i, row in enumerate(rows):
        where = f'{path}: roof_parts[{i}]'
        if not isinstance(row, dict):
            raise SystemExit(f'{where} must be an object')
        if set(row) - {'part', 'sources', 'builds', 'gap'}:
            raise SystemExit(f'{where} has an unknown field (use part, sources, builds or gap)')
        if not isinstance(row.get('part'), str) or not row['part'].strip():
            raise SystemExit(f'{where} needs a part name')
        sources = row.get('sources')
        if (not isinstance(sources, list) or not sources
                or any(not isinstance(s, str) or not s.strip() for s in sources)):
            raise SystemExit(f'{where} needs sources, a non-empty list of evidence ids')
        has_builds, has_gap = 'builds' in row, 'gap' in row
        if has_builds == has_gap:
            raise SystemExit(f'{where} needs exactly one of builds (spec entry) or gap (why not expressible)')
        text = row['builds'] if has_builds else row['gap']
        if not isinstance(text, str) or not text.strip():
            raise SystemExit(f'{where} {"builds" if has_builds else "gap"} must say something')


def has_visual_source(row: dict) -> bool:
    """True when a part cites at least one photo or aerial id, not lidar alone."""
    return any(not s.strip().lower().startswith(MEASURED_ONLY) for s in row['sources'])


def lines(spec: dict) -> list[str]:
    """Dry-run lines: the table summary, each gap, and each stale or unphotographed finding.

    Lines containing ``WARNING`` are the ones the designer must resolve; plain
    lines are information. Nothing here changes the plan.
    """
    name = spec.get('name', 'spec')
    out = []
    rules = spec.get('roof_rules')
    if rules is None or rules < ROOF_RULES_VERSION:
        seen = 'no roof_rules recorded' if rules is None else f'roof_rules {rules}'
        out.append(f'{name} roof rules: WARNING spec predates roof-rule fixes ({seen}, current '
                   f'{ROOF_RULES_VERSION}); re-check its roof parts against the photos, then set roof_rules')
    rows = spec.get('roof_parts')
    if not rows:
        out.append(f'{name} roof parts: WARNING no roof_parts table; the designer must list the roof parts '
                   'from street photos and aerial before choosing spec vocabulary (rules/building-review.md)')
        return out
    gaps = [r for r in rows if 'gap' in r]
    out.append(f'{name} roof parts: {len(rows)} named, {len(rows) - len(gaps)} built, {len(gaps)} not expressible')
    for row in gaps:
        out.append(f'{name} roof gap: WARNING {row["part"]} not built; spec vocabulary cannot express it '
                   f'({row["gap"]}; sources {", ".join(row["sources"])})')
    for row in rows:
        if not has_visual_source(row):
            out.append(f'{name} roof parts: WARNING {row["part"]} cites lidar only; name it from a photo '
                       'or the aerial first')
    return out
