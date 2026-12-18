"""Roof colour evidence: the sampled aerial data behind every roof material choice (#572).

A roof material picked by eye ("red-brown clay tile" -> ``cinnabar_brick``) leaves
no data for the owner or the next reader. Every roof material in a feature or
house spec therefore carries a **colour evidence block** under
``evidence_reads[label].roof_samples[scope]`` (scope ``main``, ``zone <level>`` or
``region <i>``):

``rgb`` / ``samples`` / ``columns`` / ``window``
    median aerial colour (0..255 per channel) over the roof columns that yielded
    a sample, how many did of how many asked, and how a column was sampled. When the
    catalogue's ``aerial_cast`` names a gain for the aerial file (#578), ``rgb`` is the
    cast-corrected colour, and ``rgb_raw`` (median before the gain) and ``cast_gain``
    (``{aerial file: [gr, gg, gb]}``) record what was applied; both are absent when no gain applies
``aerial`` / ``aerial_date``
    mosaic file names the samples came from; the date only when the designer knows it
``spread``
    inter-quartile range of the sampled channel values (mixed roof, shadow, leaf)
``candidates``
    catalogue families ranked by colour distance, each with its ``basis``: ``sampled``
    (the family's ``aerial_sampled`` colour, the median of roofs whose material is certain,
    read by this same sampler), ``aerial`` (the family's measured look from the air, set by eye) or
    ``block`` (only the block's own texture colour is known, so the comparison is rougher)
``pick``
    the ``roof_material.pick_from_colour`` answer (aerial-look palette only)
``chosen``, ``chosen_rank``, ``chosen_distance``, ``chosen_basis``
    the spec's material and where the colour put it
``hue``
    the hue check (#578): ``r_minus_g`` of ``rgb``, what that ``reads`` (red/clay, neutral or ambiguous),
    what the chosen family ``expects`` (from the block's own colour) and the ``check``
    (``agrees``, ``ambiguous``, ``DISAGREES`` or ``n/a``). Distance alone cannot separate a clay
    tile from a slate on a hazy aerial; the red-green gap does, so it is printed beside the rank.
    A recorded block without ``hue`` has it computed when printed
``caveat``
    shadow, leaf cover, partial coverage, aerial season or date, one source

Sampling reuses ``feature_roof_zones.sample_columns_rgb`` (``aerial_coverage.samples``);
there is no second sampler. The block is evidence, not a verdict: the chosen
material stands, the block only shows what it rested on. A material with no recorded
block is **colour unsampled**: the dry run and the readiness survey warn about it.
It warns rather than blocks because specs written before this record would
all refuse to reapply, and a block that was never sampled is still better shown
than hidden. The warning never goes silent.
"""
from __future__ import annotations

import json
import statistics
from pathlib import Path

from house_footprints import footprint_labels


CANDIDATE_LIMIT = 5
HUE_RED = 12              # R minus G at or above this reads red/clay (cinnabar, mud, brick, terracotta)
HUE_NEUTRAL = 6           # R minus G at or below this reads neutral or cool (slate, stone, concrete)
DARK_LUMA = 60            # median luma below this: shadow or a dark roof
SPREAD_MAX = 35           # channel inter-quartile range above this: mixed colours in the roof window
GREEN_LEAN = 6            # green above both other channels by this: leaf cover or moss
MIN_SHARE = 0.9           # share of roof columns the aerial should cover
WINDOW = ('mean of a 5x5 pixel window per column (aerial_coverage.samples, radius 2); '
          'median over the roof columns')
UNSAMPLED = 'colour unsampled'
SCOPE_MAIN = 'main'
BLOCK_KEYS = ('rgb', 'samples', 'columns', 'window', 'candidates', 'chosen', 'caveat')


def _slope(kind: str | None) -> str:
    from roof_material import roof_class_for_kind
    return roof_class_for_kind(kind or 'flat')


def roof_sites(spec: dict, label: str) -> list[dict]:
    """Every roof material a spec names for one building label, with its scope and slope class.

    Features carry ``roofs[label] = {kind, material, zone_materials, material_regions}``;
    houses carry ``roofs[label] = "<material>"`` and ``roof_pitch[label]``. A feature roof
    with no ``material`` key uses the builder default and is still a site (``material`` None).

    @param spec: feature or house spec
    @param label: building label
    @returns: rows ``{scope, material, slope}`` (main first, then zones, then regions)
    """
    roof = (spec.get('roofs') or {}).get(label)
    if roof is None:
        return []
    if isinstance(roof, str):
        from roof_material import roof_class
        pitch = (spec.get('roof_pitch') or {}).get(label, 0.5)
        return [{'scope': SCOPE_MAIN, 'material': roof, 'slope': roof_class(pitch, 1)}]
    if not isinstance(roof, dict):
        return []
    slope = _slope(roof.get('kind'))
    rows = [{'scope': SCOPE_MAIN, 'material': roof.get('material'), 'slope': slope}]
    for level, material in (roof.get('zone_materials') or {}).items():
        rows.append({'scope': f'zone {level}', 'material': str(material), 'slope': slope})
    for i, region in enumerate(roof.get('material_regions') or []):
        if isinstance(region, dict) and region.get('material'):
            rows.append({'scope': f'region {i}', 'material': str(region['material']), 'slope': slope})
    return rows


def recorded_block(spec: dict, label: str, scope: str = SCOPE_MAIN) -> dict | None:
    """The recorded colour block for one roof scope, or None when absent."""
    row = (spec.get('evidence_reads') or {}).get(label) or {}
    return (row.get('roof_samples') or {}).get(scope)


def unsampled_sites(spec: dict) -> list[dict]:
    """Roof materials with no recorded colour block (``colour unsampled``).

    A feature roof with no explicit ``material`` is skipped: nothing was chosen, so
    there is no choice to evidence.
    """
    rows = []
    for label in sorted(footprint_labels(spec)):
        for site in roof_sites(spec, label):
            if site['material'] and recorded_block(spec, label, site['scope']) is None:
                rows.append({'label': label, **site})
    return rows


def warning_lines(spec: dict) -> list[str]:
    """One ``colour unsampled`` warning per roof material without a recorded block."""
    return [f"WARNING: roof {UNSAMPLED}: {s['label']} {s['scope']} material {s['material']}; "
            f"no aerial sample recorded in evidence_reads[{s['label']}].roof_samples['{s['scope']}'] "
            '(chosen by eye, not from data)' for s in unsampled_sites(spec)]


def _distance(a, b) -> float:
    return sum((x - y) ** 2 for x, y in zip(a, b)) ** 0.5


def rank_candidates(rgb, slope: str, *, chosen: str | None = None,
                    limit: int = CANDIDATE_LIMIT, catalogue: dict | None = None) -> list[dict]:
    """Catalogue families nearest a measured colour, with the basis of each comparison.

    A family with an ``aerial_sampled`` colour (calibrated from certain-material roofs, same
    sampler) is compared on that, then one with an ``aerial`` colour on how it reads from the air; one
    with neither (``cinnabar_brick`` and most others) on the block's own ``colour``, which is rougher and
    says so. Only families the slope accepts (a pitched roof needs a triad) compete. The
    chosen family is always listed, with its true rank, even beyond ``limit``.

    @param rgb: median aerial colour, 0..255
    @param slope: ``flatish`` or ``pitched``
    @param chosen: spec material to include whatever its rank
    @param limit: rows to keep
    @param catalogue: optional loaded catalogue
    @returns: rows ``{family, distance, basis, rank}``, nearest first
    """
    from roof_material import load_catalogue, normalise_material, roof_blocks
    cat = catalogue or load_catalogue()
    scored = []
    for fam_id, fam in cat['families'].items():
        if not roof_blocks(fam_id, slope, catalogue=cat)['ok']:
            continue
        if fam.get('aerial_sampled') is not None:
            basis, ref = 'sampled', fam['aerial_sampled']
        elif fam.get('aerial') is not None:
            basis, ref = 'aerial', fam['aerial']
        else:
            basis, ref = 'block', fam.get('colour')
        if ref is None:
            continue
        scored.append((_distance(ref, rgb), fam_id, basis))
    scored.sort()
    rows = [{'family': f, 'distance': round(d, 1), 'basis': b, 'rank': i + 1}
            for i, (d, f, b) in enumerate(scored)]
    keep = rows[:limit]
    want = normalise_material(chosen) if chosen else None
    if want and all(r['family'] != want for r in keep):
        keep += [r for r in rows if r['family'] == want]
    return keep


def cast_table(catalogue: dict | None = None) -> dict[str, tuple]:
    """Per-aerial cast gains from the catalogue's ``aerial_cast`` (``{aerial file: (gr, gg, gb)}``), empty by default."""
    from roof_material import load_catalogue
    cat = catalogue or load_catalogue()
    return {name: tuple(row['gain']) for name, row in (cat.get('aerial_cast') or {}).items()}


def fit_cast_gain(measured, expected) -> tuple:
    """Gain that turns the colour measured over a surface of known true colour into that colour.

    The one honest source of a cast gain is a reference surface whose real colour is known (neutral
    road or pavement, or a roof of certain material) measured in the same aerial file. The result is
    a candidate ``aerial_cast`` entry; record which surface it came from in the entry's ``basis``.

    @param measured: median aerial colour over the reference, 0..255
    @param expected: the colour the reference really has, 0..255
    @returns: per-channel gains rounded to three places
    @raises ValueError: when a gain falls outside ``roof_material.CAST_GAIN_LIMITS`` (a bad reference)
    """
    from roof_material import CAST_GAIN_LIMITS
    gain = tuple(round(e / max(m, 1), 3) for m, e in zip(measured, expected))
    if min(gain) < CAST_GAIN_LIMITS[0] or max(gain) > CAST_GAIN_LIMITS[1]:
        raise ValueError(f'cast gain {gain} is outside {CAST_GAIN_LIMITS}: not a cast but a wrong reference')
    return gain


def _hue_class(r_minus_g: float) -> str:
    return 'red' if r_minus_g >= HUE_RED else 'neutral' if r_minus_g <= HUE_NEUTRAL else 'ambiguous'


def hue_check(rgb, chosen: str | None, catalogue: dict | None = None) -> dict:
    """The red-green hue check for a roof colour against the chosen family (#578).

    A blue cast lifts B by 20..50 over a clay roof, so distance alone ranks a slate and a clay tile
    alike. The gap R minus G does not move with a blue cast: clay and brick lean red (>= ``HUE_RED``),
    slate, stone and concrete read neutral or cool (<= ``HUE_NEUTRAL``), in between is ambiguous. The
    family's expectation comes from the R-G of its block ``colour``.

    @param rgb: median aerial colour, 0..255 (cast-corrected when a gain applies)
    @param chosen: spec material (family id or block name)
    @returns: ``r_minus_g``, ``reads``, ``expects`` (``red``, ``neutral`` or None) and ``check``
        (``agrees``, ``ambiguous`` when the roof reads in between, ``DISAGREES`` for the opposite hue, ``n/a``
        when the family expects neither or is unknown)
    """
    from roof_material import load_catalogue, normalise_material
    cat = catalogue or load_catalogue()
    gap = int(rgb[0]) - int(rgb[1])
    reads = _hue_class(gap)
    fam = cat['families'].get(normalise_material(chosen)) if chosen else None
    expects = _hue_class(fam['colour'][0] - fam['colour'][1]) if fam else None
    if expects == 'ambiguous':
        expects = None
    if expects is None:
        check = 'n/a'
    elif reads == 'ambiguous':
        check = 'ambiguous'
    else:
        check = 'agrees' if reads == expects else 'DISAGREES'
    return {'r_minus_g': gap, 'reads': reads, 'expects': expects, 'check': check}


def hue_text(hue: dict, chosen: str) -> str:
    """One printable statement of a hue check (sits beside the distance rank)."""
    exp = hue['expects'] or 'no clear hue'
    return (f"hue check {hue['check']}: R-G={hue['r_minus_g']:+d} reads {hue['reads']}; "
            f"{chosen} expects {exp} (red >= {HUE_RED}, neutral <= {HUE_NEUTRAL})")


def _quartile_spread(values) -> float:
    if len(values) < 4:
        return 0.0
    q = statistics.quantiles(values, n=4)
    return q[2] - q[0]


def _caveat(rgb, spread, n, columns, aerial_date, cast=None) -> str:
    notes = []
    if cast:
        notes.append('cast gain applied (' + '; '.join(f"{k} x{tuple(v)}" for k, v in sorted(cast.items())) + ')')
    luma = 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]
    if luma < DARK_LUMA:
        notes.append(f'dark (luma {luma:.0f}): shadow or a dark roof, not separated')
    if spread > SPREAD_MAX:
        notes.append(f'wide spread ({spread:.0f}): mixed colours (shadow, leaf, ridge lines or a second roof)')
    if rgb[1] - max(rgb[0], rgb[2]) > GREEN_LEAN:
        notes.append('green-leaning: leaf cover or moss over the roof, not roof material')
    if columns and n / columns < MIN_SHARE:
        notes.append(f'aerial covers only {n} of {columns} roof columns')
    notes.append(f'aerial date {aerial_date}' if aerial_date else
                 'aerial date unrecorded: season and sun differ from the lidar')
    notes.append('one aerial source: colour picks a family and is not proof of the material')
    return '; '.join(notes)


def build_block(samples, columns: int, chosen: str, slope: str, *, sources=(),
                aerial_date: str | None = None, cast: dict | None = None,
                catalogue: dict | None = None) -> dict | None:
    """Colour evidence block from per-column aerial samples.

    @param samples: per-column ``(r, g, b)`` in 0..1 (as ``sample_columns_rgb`` returns)
    @param columns: roof columns asked for (so partial coverage shows)
    @param chosen: the spec's roof material (family id or block name)
    @param slope: ``flatish`` or ``pitched``
    @param sources: aerial file names the samples came from (one per sample when ``cast`` is given)
    @param aerial_date: capture date when known, else left unrecorded
    @param cast: optional ``{aerial file: (gr, gg, gb)}`` colour-cast gains, applied per sample by its
        aerial file before the median, ranking and hue check; the block records ``rgb_raw`` and ``cast_gain``
    @param catalogue: optional loaded catalogue
    @returns: the block, or None when there are no samples
    @raises ValueError: when ``cast`` is given and ``sources`` is not one name per sample
    """
    from roof_material import normalise_material, pick_from_colour
    samples = list(samples)
    if not samples:
        return None
    chans = [[s[i] * 255 for s in samples] for i in range(3)]
    rgb_raw = [int(round(statistics.median(c))) for c in chans]
    applied = {}
    if cast:
        names = list(sources)
        if len(names) != len(samples):
            raise ValueError('cast gain needs one aerial file name per sample')
        gains = [cast.get(n) for n in names]
        applied = {n: [float(g) for g in cast[n]] for n in sorted(set(names)) if cast.get(n)}
        chans = [[min(255.0, max(0.0, c * (g[i] if g else 1.0))) for c, g in zip(chans[i], gains)]
                 for i in range(3)]
    rgb = [int(round(statistics.median(c))) for c in chans]
    spread = round(max(_quartile_spread(c) for c in chans), 1)
    ranked = rank_candidates(rgb, slope, chosen=chosen, catalogue=catalogue)
    want = normalise_material(chosen)
    row = next((r for r in ranked if r['family'] == want), None)
    pick = pick_from_colour(tuple(rgb), slope, catalogue=catalogue)
    cast_record = {'rgb_raw': rgb_raw, 'cast_gain': applied} if applied else {}
    return {
        'rgb': rgb, **cast_record, 'samples': len(samples), 'columns': columns, 'window': WINDOW,
        'aerial': sorted(set(sources)), 'aerial_date': aerial_date, 'spread': spread,
        'candidates': ranked, 'pick': pick,
        'chosen': chosen, 'chosen_rank': row['rank'] if row else None,
        'chosen_distance': row['distance'] if row else None,
        'chosen_basis': row['basis'] if row else 'not in catalogue',
        'hue': hue_check(rgb, chosen, catalogue),
        'caveat': _caveat(rgb, spread, len(samples), columns, aerial_date, applied),
    }


def sample_block(cells, chosen: str, slope: str, *, rgb_map: dict | None = None,
                 aerial_date: str | None = None, cast: dict | None = None,
                 catalogue: dict | None = None) -> dict | None:
    """Sample the local aerial over roof columns and build the block.

    Reuses ``feature_roof_zones.sample_columns_detail`` (the one aerial sampler).

    @param cells: roof columns ``(x, z)``
    @param rgb_map: injected ``{(x, z): (r, g, b) 0..1}`` (tests); the source name is then ``injected``
    @param cast: ``{aerial file: gain}`` override; default is the catalogue's ``aerial_cast`` (usually empty)
    @raises feature_roof_zones.AerialSourceMissing: when no local aerial mosaic exists
    @returns: block, or None when no column yielded a colour
    """
    cells = list(cells)
    if rgb_map is not None:
        found = {c: ('injected', rgb_map[c]) for c in cells if c in rgb_map}
    else:
        from feature_roof_zones import sample_columns_detail
        found = sample_columns_detail(cells)
    sources = [v[0] for v in found.values()]
    table = cast if cast is not None else cast_table(catalogue)
    return build_block([v[1] for v in found.values()], len(cells), chosen, slope,
                       sources=sources, aerial_date=aerial_date,
                       cast={n: table[n] for n in set(sources) if n in table} or None,
                       catalogue=catalogue)


def block_lines(label: str, scope: str, material: str | None, block: dict, *, live: bool = False) -> list[str]:
    """Printable lines for one block (dry run, evidence summary)."""
    head = f"roof colour evidence {label} {scope} ({'live aerial sample' if live else 'recorded'})"
    rgb = tuple(block['rgb'])
    first = (f"{head}: median rgb={rgb} over {block['samples']} of {block['columns']} columns, "
             f"spread {block.get('spread', '?')}; {block['window']}")
    if block.get('aerial'):
        first += f"; aerial {', '.join(block['aerial'])}"
    cands = ', '.join(f"{c['family']} {c['distance']:g} ({c['basis']})" for c in block['candidates'])
    rank = block.get('chosen_rank')
    chosen = (f"chosen {block['chosen']}: rank {rank}, distance {block['chosen_distance']:g}, "
              f"basis {block['chosen_basis']}" if rank else
              f"chosen {block['chosen']}: not ranked ({block['chosen_basis']})")
    pick = block.get('pick') or {}
    pick_text = (f"; aerial-palette pick {pick['family']} ({pick['distance']:g}"
                 + (f"; weak, {pick['runner_up']} is nearly as near" if pick.get('close') else '') + ')'
                 if pick else '')
    if block.get('cast_gain'):
        first += (f"; raw rgb={tuple(block['rgb_raw'])} corrected by cast gain "
                  + ', '.join(f"{k} x{tuple(v)}" for k, v in sorted(block['cast_gain'].items())))
    hue = block.get('hue') or hue_check(block['rgb'], block['chosen'])
    return [first, f"  candidates by colour distance: {cands}", f"  {chosen}{pick_text}",
            f"  {hue_text(hue, block['chosen'])}", f"  caveat: {block['caveat']}"]


def summary_part(spec: dict, label: str) -> str:
    """Short roof-colour statement for the building's evidence line (read_parts)."""
    sites = roof_sites(spec, label)
    if not sites or not any(s['material'] for s in sites):
        return ''
    bits = []
    for site in sites:
        if not site['material']:
            continue
        block = recorded_block(spec, label, site['scope'])
        if block is None:
            bits.append(f"WARNING: roof {site['scope']} {site['material']} {UNSAMPLED}")
            continue
        rank = f"rank {block['chosen_rank']}" if block.get('chosen_rank') else 'unranked'
        bits.append(f"roof {site['scope']} sampled median rgb={tuple(block['rgb'])} n={block['samples']}"
                    f" chose {block['chosen']} ({rank}, distance {block.get('chosen_distance')}); "
                    f"{hue_text(block.get('hue') or hue_check(block['rgb'], block['chosen']), block['chosen'])}; "
                    f"caveat: {block['caveat']}")
    return '; '.join(bits)


def building_lines(spec: dict, buildings, *, rgb_map: dict | None = None,
                   aerial_date: str | None = None) -> list[str]:
    """Dry-run lines: a live aerial sample for every building's roof materials.

    The main scope samples the whole footprint; ``zone <level>`` and ``region <i>`` scopes
    are covered by the zone lines (``feature_roof_zones.roof_zone_colour_lines``), which share
    the same sampler. Missing aerial or an empty sample is said, never silently skipped.
    A recorded block is printed by the evidence summary; this is what the aerial shows now.

    @param spec: feature or house spec
    @param buildings: objects with ``no`` and ``cells``
    @param rgb_map: injected column colours (tests)
    @returns: printable lines, then one record hint per building with no recorded block
    """
    from feature_roof_zones import AerialSourceMissing
    lines = []
    for b in buildings:
        if getattr(b, 'volume_of', None):
            continue
        for site in roof_sites(spec, b.no):
            if site['scope'] != SCOPE_MAIN or not site['material']:
                continue
            try:
                block = sample_block(b.cells, site['material'], site['slope'], rgb_map=rgb_map,
                                     aerial_date=aerial_date)
            except AerialSourceMissing as exc:
                lines.append(f"roof colour evidence {b.no} main: no live sample ({exc})")
                return lines
            if block is None:
                lines.append(f"roof colour evidence {b.no} main: no aerial colour over the roof columns; "
                             'material rests on no sample')
                continue
            lines += block_lines(b.no, site['scope'], site['material'], block, live=True)
            if recorded_block(spec, b.no, site['scope']) is None:
                lines.append(f"  record: python3 scripts/roof_colour.py record <spec> --label {b.no} "
                             f"--scope '{site['scope']}' --block '{json.dumps(block, separators=(',', ':'))}'")
    return lines


def notes_line(label: str, scope: str, block: dict) -> str:
    """One sentence for the spec ``notes`` field."""
    cands = ', '.join(f"{c['family']} {c['distance']:g}" for c in block['candidates'])
    return (f"Roof colour {label} {scope}: aerial median rgb={tuple(block['rgb'])} over {block['samples']} of "
            f"{block['columns']} columns; candidates {cands}; chose {block['chosen']} "
            f"(rank {block.get('chosen_rank')}); "
            f"{hue_text(block.get('hue') or hue_check(block['rgb'], block['chosen']), block['chosen'])}; "
            f"{block['caveat']}.")


def validate_block(block, where: str) -> None:
    """Shape check for a recorded block (``build_evidence.validate_reads``).

    @raises SystemExit: when the block lacks the evidence a reader needs
    """
    if not isinstance(block, dict) or any(k not in block for k in BLOCK_KEYS):
        raise SystemExit(f'{where}: roof_samples block needs {", ".join(BLOCK_KEYS)}')
    rgb = block['rgb']
    if (not isinstance(rgb, list) or len(rgb) != 3
            or any(isinstance(c, bool) or not isinstance(c, int) or not 0 <= c <= 255 for c in rgb)):
        raise SystemExit(f'{where}: roof_samples rgb must be three 0..255 integers')
    for key in ('samples', 'columns'):
        if isinstance(block[key], bool) or not isinstance(block[key], int) or block[key] < 0:
            raise SystemExit(f'{where}: roof_samples {key} must be a count')
    if block['samples'] < 1 or block['samples'] > block['columns']:
        raise SystemExit(f'{where}: roof_samples needs 1..columns samples')
    if not isinstance(block['candidates'], list) or not block['candidates']:
        raise SystemExit(f'{where}: roof_samples needs ranked candidates')
    for text in ('window', 'chosen', 'caveat'):
        if not isinstance(block[text], str) or not block[text].strip():
            raise SystemExit(f'{where}: roof_samples {text} must be text')


def patch_spec(path, label: str, scope: str, block: dict) -> None:
    """Record a block in a spec: ``evidence_reads[label].roof_samples[scope]`` plus a ``notes`` sentence.

    Other keys stay. A repeat for the same scope replaces its block and its notes sentence
    (matched by its ``Roof colour <label> <scope>:`` prefix).

    @param path: spec JSON
    @param label: building label
    @param scope: ``main``, ``zone <level>`` or ``region <i>``
    @param block: block from :func:`sample_block`
    @raises SystemExit: when the label is unknown or the block is malformed
    """
    path = Path(path)
    spec = json.loads(path.read_text())
    if label not in footprint_labels(spec):
        raise SystemExit(f'{path}: unknown label {label!r}')
    if scope not in [s['scope'] for s in roof_sites(spec, label)]:
        raise SystemExit(f'{path}: {label} has no roof scope {scope!r}')
    validate_block(block, f'{path} {label}')
    reads = spec.setdefault('evidence_reads', {}).setdefault(label, {})
    reads.setdefault('roof_samples', {})[scope] = block
    prefix = f'Roof colour {label} {scope}:'
    sentence = notes_line(label, scope, block)
    old = str(spec.get('notes') or '')
    kept = ' '.join(s for s in old.split('\n') if s and not s.startswith(prefix))
    spec['notes'] = (kept + '\n' if kept else '') + sentence
    path.write_text(json.dumps(spec, indent=1) + '\n')


def main(argv=None) -> int:
    """``record`` a block printed by a dry run into a spec (CLI)."""
    import argparse
    ap = argparse.ArgumentParser(description='Record roof colour evidence (#572) in a feature or house spec.')
    sub = ap.add_subparsers(dest='cmd', required=True)
    rec = sub.add_parser('record', help='store a dry-run block under evidence_reads[label].roof_samples')
    rec.add_argument('spec')
    rec.add_argument('--label', required=True)
    rec.add_argument('--scope', default=SCOPE_MAIN)
    rec.add_argument('--block', required=True, help='JSON block as printed by the dry run')
    rec.add_argument('--aerial-date', help='capture date of the aerial, when known')
    args = ap.parse_args(argv)
    block = json.loads(args.block)
    if args.aerial_date:
        block['aerial_date'] = args.aerial_date
        block['caveat'] = block['caveat'].replace(
            'aerial date unrecorded: season and sun differ from the lidar', f'aerial date {args.aerial_date}')
    patch_spec(args.spec, args.label, args.scope, block)
    print(f'{args.spec}: recorded roof colour for {args.label} {args.scope}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
