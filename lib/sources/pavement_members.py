"""Which footway bridge is a pavement of a road bridge (ADR 009, bridge parts).

Pure geometry over structure evidence records in :func:`structure_evidence.to_dict` form and a
terrain lookup. No world, no journal, no blocks.

A **host** is a road bridge, or the chain of road bridges joined end to end (one layer). A path
bridge is a **pavement member** of a host only when all of these hold, sampled every block along
the footway:

* beside: the clear gap (centreline distance less half the mapped carriageway width less half the
  footway width, ``width`` tag else :data:`FOOT_WIDTH`) is at most :data:`BESIDE_GAP`;
* parallel: local bearings differ by at most :data:`PARALLEL_DEGREES`, and the footway stays on
  one side of the host centreline between the host's ends;
* within the span: both pass, between the host's ends (:data:`OVERRUN` blocks allowed), for at
  least :data:`MIN_SHARE` of the footway;
* same level: same ``layer``; deck heights within :data:`DECK_STEP` when both are known, else the
  settled ground beyond each footway end within :data:`SETTLED_STEP` of that beyond the matching
  host end;
* plain walkway: not steps, ``ramp``, ``incline`` or ``covered``, and the road is not tagged as
  having no sidewalk on that side.

A ``pavement_of`` override (a way id, or False) replaces the test; a split-out member is never a
pavement.
"""
from __future__ import annotations

import math
import statistics

from structure_evidence import road_carriageway

BESIDE_GAP = 2.0
PARALLEL_DEGREES = 20.0
OVERRUN = 8.0
MIN_SHARE = 0.9
FOOT_WIDTH = 3.0
DECK_STEP = 1
SETTLED_STEP = 2
# Settled ground is the median over this many columns continuing outward from an end.
SETTLED_COLUMNS = 15
# Fewer known columns than this (a lidar gap) leaves the settled ground unknown.
SETTLED_MIN = 8
# A footway this close to a host (clear gap) is reported with an inference line, pavement or not.
NEAR_GAP = 8.0


def is_host(record: dict) -> bool:
    """Whether a structure record is a road bridge."""
    return record['kind'] == 'bridge' and record['carrier'] == 'road'


def is_footway(record: dict) -> bool:
    """Whether a structure record is a path bridge."""
    return record['kind'] == 'bridge' and record['carrier'] == 'path'


def judge_pavements(records, terrain, *, overrides=None, split_out=()) -> dict:
    """Test every path bridge near a road bridge.

    @param records: structure evidence records (dict form)
    @param terrain: callable ``(x, z) -> y`` or None for unknown; None when there is no ground
    @param overrides: ``{footway way id: host way id or False}``
    @param split_out: way ids of split-out members, never pavements
    @returns: ``{footway way id: {'pavement', 'host', 'gap', 'share', 'level', 'text'}}`` for each
        footway near a host or named by an override; ``host`` is the host chain's way ids or None
    """
    records = list(records)
    overrides = overrides or {}
    split_out = set(split_out)
    chains = host_chains([r for r in records if is_host(r)])
    out = {}
    for foot in sorted((r for r in records if is_footway(r)), key=lambda r: r['osm_id']):
        override = overrides.get(foot['osm_id'])
        rows = [row for row in (_measure(foot, chain) for chain in chains
                                if override is not None or _in_reach(foot, chain)) if row is not None]
        if override not in (None, False):
            named = [row for row in rows if str(override) in row['chain']['ids']]
            if not named:
                out[foot['osm_id']] = _result(
                    False, None, None, None, None,
                    f'pavement_of names way {override}, which is not a road bridge here: separate footbridge')
                continue
            rows = named
        else:
            rows = [row for row in rows if row['near']]
        if not rows:
            continue
        for row in rows:
            _judge(foot, row, terrain)
        passing = [row for row in rows if not row['reasons']]
        best = min(passing or rows, key=lambda row: (row['gap'], row['chain']['ids']))
        if foot['osm_id'] in split_out:
            verdict, why = False, 'split out: separate footbridge'
        elif override is False:
            verdict, why = False, 'pavement_of is false: separate footbridge'
        elif override is not None:
            verdict, why = True, 'pavement (set by pavement_of)'
        elif best['reasons']:
            verdict, why = False, 'separate footbridge: ' + '; '.join(best['reasons'])
        else:
            verdict, why = True, 'pavement'
        ids = list(best['chain']['ids'])
        text = (f"pavement test against road bridge way {'+'.join(ids)}: gap {best['gap']:.1f} blocks, "
                f"alongside {math.floor(best['share'] * 100)}%, level by {best['level']}: {why}")
        out[foot['osm_id']] = _result(verdict, ids, round(best['gap'], 1), round(best['share'], 3),
                                      best['level'], text)
    return out


def _result(pavement, host, gap, share, level, text) -> dict:
    return {'pavement': pavement, 'host': host, 'gap': gap, 'share': share, 'level': level, 'text': text}


# ---------------------------------------------------------------- host chains


def _column(p) -> tuple:
    return math.floor(p[0]), math.floor(p[1])


def _meet(p, q) -> bool:
    """The planner's route join: floored end columns differ by at most one in either axis."""
    a, b = _column(p), _column(q)
    return max(abs(a[0] - b[0]), abs(a[1] - b[1])) <= 1


def _levels_differ(a: dict, b: dict) -> bool:
    ha, hb = a['height'], b['height']
    if ha.get('status') != 'measured' or hb.get('status') != 'measured':
        return False
    return abs(ha['top'] - hb['top']) > (ha.get('uncertainty') or 0) + (hb.get('uncertainty') or 0) + 1


def host_chains(hosts: list) -> list:
    """Road bridges joined end to end. A node where three or more ends meet joins nothing.

    @returns: ``{'ids', 'segments', 'ends'}``; segments are ``(a, b, record, reversed)`` in chain
        order, ``ends`` is ``[(point, outward unit), ...]`` for start and end, or None for a loop
    """
    hosts = sorted(hosts, key=lambda r: r['osm_id'])
    ends = [(i, e) for i in range(len(hosts)) for e in (0, 1)]

    def point(end):
        i, e = end
        return hosts[i]['points'][0 if e == 0 else -1]

    link = {}
    for end in ends:
        meeting = [o for o in ends if o[0] != end[0] and _meet(point(end), point(o))]
        if (len(meeting) == 1 and hosts[meeting[0][0]]['layer'] == hosts[end[0]]['layer']
                and not _levels_differ(hosts[end[0]], hosts[meeting[0][0]])):
            back = [o for o in ends if o[0] != meeting[0][0] and _meet(point(meeting[0]), point(o))]
            if back == [end]:
                link[end] = meeting[0]
    chains, seen = [], set()
    # free ends first, so a simple path is walked from one of its two ends; loops come last
    for start in sorted(ends, key=lambda end: (end in link, end)):
        if start[0] in seen:
            continue
        segments, ids, end = [], [], start
        while end is not None and end[0] not in seen:
            i, entered = end
            seen.add(i)
            points = [tuple(p) for p in hosts[i]['points']]
            if entered == 1:
                points.reverse()
            segments += [(a, b, hosts[i], entered == 1) for a, b in zip(points, points[1:])
                         if math.dist(a, b) > 1e-6]
            ids.append(hosts[i]['osm_id'])
            end = link.get((i, 1 - entered))
        if not segments:
            continue
        outer = None
        if start not in link:
            a, b = segments[0][0], segments[0][1]
            c, d = segments[-1][0], segments[-1][1]
            outer = [(a, _unit(b, a)), (d, _unit(c, d))]
        chains.append({'ids': tuple(ids), 'segments': segments, 'ends': outer,
                       'box': _box([p for a, b, _r, _v in segments for p in (a, b)]),
                       'half': max(road_carriageway(r.get('tags', {})) for _a, _b, r, _v in segments) / 2})
    return chains


def _box(points) -> tuple:
    xs, zs = [p[0] for p in points], [p[1] for p in points]
    return min(xs), min(zs), max(xs), max(zs)


def _in_reach(foot: dict, chain: dict) -> bool:
    """A cheap bounds test: False only when no sample of the footway can be near the chain."""
    reach = NEAR_GAP + OVERRUN + chain['half'] + positive_number(foot.get('tags', {}).get('width'), FOOT_WIDTH) / 2
    a, b = _box(foot['points']), chain['box']
    return a[0] <= b[2] + reach and b[0] <= a[2] + reach and a[1] <= b[3] + reach and b[1] <= a[3] + reach


def _unit(a, b) -> tuple:
    length = math.dist(a, b)
    return (b[0] - a[0]) / length, (b[1] - a[1]) / length


# ---------------------------------------------------------------- measuring


def line_samples(points) -> list:
    """``(point, unit direction)`` every block or less along a polyline."""
    segments = [(a, b) for a, b in zip(points, points[1:]) if math.dist(a, b) > 1e-6]
    total = sum(math.dist(a, b) for a, b in segments)
    if not segments:
        return []
    count = max(1, math.ceil(total))
    step, out, done, k = total / count, [], 0.0, 0
    for a, b in segments:
        length = math.dist(a, b)
        while k < count and (k + 0.5) * step <= done + length + 1e-9:
            t = ((k + 0.5) * step - done) / length
            out.append(((a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t), _unit(a, b)))
            k += 1
        done += length
    return out


def _project(p, segments) -> dict:
    """Nearest place on a chain whose end segments run on by :data:`OVERRUN`.

    ``s`` is arc length from the chain start, ``inside`` is False past the overrun, ``left`` is
    positive left of the chain direction.
    """
    best, walked = None, 0.0
    for n, (a, b, record, reversed_) in enumerate(segments):
        length = math.dist(a, b)
        ux, uz = _unit(a, b)
        raw = (p[0] - a[0]) * ux + (p[1] - a[1]) * uz
        lo = -OVERRUN if n == 0 else 0.0
        hi = length + OVERRUN if n == len(segments) - 1 else length
        t = min(hi, max(lo, raw))
        dist = math.dist(p, (a[0] + ux * t, a[1] + uz * t))
        inside = not ((n == 0 and raw < lo - 1e-9) or (n == len(segments) - 1 and raw > hi + 1e-9))
        row = {'dist': dist, 's': walked + t, 'inside': inside, 'record': record, 'reversed': reversed_,
               'unit': (ux, uz), 'left': (p[0] - a[0]) * uz - (p[1] - a[1]) * ux}
        if best is None or (row['dist'], not row['inside']) < (best['dist'], not best['inside']):
            best = row
        walked += length
    return best


def positive_number(value, default: float) -> float:
    """The leading number of a tag value, or ``default`` when there is no positive finite one."""
    try:
        number = float(str(value).split()[0])
    except (ValueError, IndexError):
        return default
    return number if math.isfinite(number) and number > 0 else default


def _measure(foot: dict, chain: dict) -> dict | None:
    """Per-sample figures of one footway against one host chain, or None without a centre line."""
    samples = line_samples([tuple(p) for p in foot['points']])
    if not samples:
        return None
    half_foot = positive_number(foot.get('tags', {}).get('width'), FOOT_WIDTH) / 2
    cosine = math.cos(math.radians(PARALLEL_DEGREES))
    rows = []
    for p, (ux, uz) in samples:
        row = _project(p, chain['segments'])
        row['gap'] = row['dist'] - road_carriageway(row['record'].get('tags', {})) / 2 - half_foot
        parallel = abs(ux * row['unit'][0] + uz * row['unit'][1]) >= cosine - 1e-9
        row['alongside'] = row['inside'] and parallel and row['gap'] <= BESIDE_GAP + 1e-9
        rows.append(row)
    spanned = [r for r in rows if r['inside']]
    return {'chain': chain, 'rows': rows, 'spanned': spanned,
            'share': sum(r['alongside'] for r in rows) / len(rows),
            'gap': statistics.median(r['gap'] for r in (spanned or rows)),
            'near': any(r['gap'] <= NEAR_GAP for r in spanned)}


# ---------------------------------------------------------------- judging


def _judge(foot: dict, row: dict, terrain) -> None:
    """Add ``reasons`` (empty for a pavement) and the ``level`` basis to a measured row."""
    reasons = []
    tags = foot.get('tags', {})
    if tags.get('highway') == 'steps' or any(tags.get(k) not in (None, 'no')
                                             for k in ('ramp', 'incline', 'covered')):
        reasons.append('not a plain walkway (steps, ramp, incline or covered)')
    alongside = [r for r in row['rows'] if r['alongside']]
    beside = alongside or row['spanned'] or row['rows']
    hosts = {r['record']['osm_id']: r['record'] for r in beside}
    if any(h['layer'] != foot['layer'] for h in hosts.values()):
        reasons.append('other layer')
    sides = {r['left'] > 0 for r in row['spanned'] if abs(r['left']) > 1e-6}
    if len(sides) > 1:
        reasons.append('crosses the host centreline')
    if row['share'] < MIN_SHARE - 1e-9:
        reasons.append(f'alongside for under {round(MIN_SHARE * 100)}% (gap at most {BESIDE_GAP:g}, bearings '
                       f'within {PARALLEL_DEGREES:g} degrees, between the host ends)')
    if any(_no_sidewalk(r['record'].get('tags', {}), (r['left'] > 0) != r['reversed']) for r in alongside):
        reasons.append('the road is tagged as having no sidewalk on that side')
    level_ok, row['level'] = _level(foot, row, list(hosts.values()), terrain)
    if not level_ok:
        reasons.append('not shown to be at the same level')
    row['reasons'] = reasons


def _no_sidewalk(tags: dict, left: bool) -> bool:
    """Whether a road is tagged as having no sidewalk on its own left (or right) side."""
    side, other = ('left', 'right') if left else ('right', 'left')
    for key in (f'sidewalk:{side}', 'sidewalk:both'):
        if tags.get(key):
            return tags[key] in ('no', 'none')
    return tags.get('sidewalk') in ('no', 'none', other)


def _known_top(record: dict):
    height = record['height']
    return height.get('top') if height.get('status') in ('measured', 'inferred') else None


def _level(foot: dict, row: dict, hosts: list, terrain) -> tuple:
    """``(same level, basis in words)`` from deck heights, else settled ground at both ends."""
    top = _known_top(foot)
    tops = [_known_top(h) for h in hosts]
    if top is not None and all(t is not None for t in tops):
        road = '/'.join(str(t) for t in sorted(set(tops)))
        return all(abs(top - t) <= DECK_STEP for t in tops), f'deck heights (footway {top}, road {road})'
    chain = row['chain']
    points = [tuple(p) for p in foot['points']]
    line = [p for i, p in enumerate(points) if i == 0 or math.dist(p, points[i - 1]) > 1e-6]
    if chain['ends'] is None or len(line) < 2 or terrain is None:
        return False, 'settled ground (unknown)'
    ends = [(line[0], _unit(line[1], line[0])), (line[-1], _unit(line[-2], line[-1]))]
    ends.sort(key=lambda end: _project(end[0], chain['segments'])['s'])
    pairs = [(_settled(terrain, *mine), _settled(terrain, *theirs)) for mine, theirs in zip(ends, chain['ends'])]
    shown = ', '.join(' against '.join('unknown' if v is None else f'{v:g}' for v in pair) for pair in pairs)
    ok = all(a is not None and b is not None and abs(a - b) <= SETTLED_STEP for a, b in pairs)
    return ok, f'settled ground (footway against road at each end: {shown})'


def _settled(terrain, point, out):
    """Median ground over the columns continuing outward from an end, or None."""
    columns = dict.fromkeys(_column((point[0] + out[0] * k, point[1] + out[1] * k))
                            for k in range(1, SETTLED_COLUMNS + 1))
    values = [y for y in (terrain(x, z) for x, z in columns) if y is not None]
    return statistics.median(values) if len(values) >= min(SETTLED_MIN, len(columns)) else None
