"""Shop front read from street-level imagery (#475, #512): a row-read step, one designer ask per shop.

Today ``signs.<label>.fascia_colour``, ``door`` and the ground-floor rows are hand-written world data or the
land-use class recipe. This step finds street-level frames that look at the shop front (KartaView first, then
Street View, the configured ``streetlevel`` providers; no new host), crops each to the shop, tiles up to
:data:`MAX_FRAMES` crops on one sheet, and asks the designer one question with three answers about that shop:

* its fascia colour, mapped to the nearest ``config/sign-options.json`` fascia colour (#475);
* its door, one block of the door catalogue in the same file, glazed or solid noted as evidence (#512);
* the proportion of its ground floor, as shares of wall base under the glass, glass and fascia, turned into
  whole block rows by :func:`rows_from_shares` (#512).

They are written as ``record['patch']['signs'] = {'fascia_colour', 'door', 'base_rows', 'glass_rows',
'fascia_rows'}`` with the frame ids as evidence. Each answer has its own sure/unsure flag: no frame, an unseen
part, a failed ask or an unsure answer keeps the class default for that part and says so on the record.
Frames are fetched into the world's gitignored ``instance/fascia-frames`` and never committed. Nothing here
names a shop: the shop's own ``name`` tag is the only hint the designer gets.

Plug-in sources are ``source(target, out_dir) -> [frame]`` where a frame is ``{id, source, path, crop}`` and
``crop`` is the (left, right) share of the image width that holds the shop. Tests pass doubles.
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path

MAX_FRAMES = 3
SHEET_H = 360                 # px height of each crop on the sheet
KARTAVIEW_FOV = 70.0          # horizontal field of view assumed for a KartaView frame, degrees
KARTAVIEW_RANGE_M = (6.0, 38.0)
STANDOFF_M = 12.0             # Street View aim point: this far in front of the shop face
SHOP_BAND_ROWS = 4            # rows of a shop's ground-floor band: the class recipe's 2 glass + 2 fascia
MIN_BASE_ROWS = 0.5           # a wall base thinner than this many rows (of SHOP_BAND_ROWS) is no base
COMPASS = {'N': (0.0, -1.0), 'S': (0.0, 1.0), 'E': (1.0, 0.0), 'W': (-1.0, 0.0)}


def target(ctx) -> dict | None:
    """Where the shop is and which way it faces, in block coordinates.

    @returns: ``{x, z, fx, fz, half_width, depth}`` (``fx, fz`` the unit vector from the shop towards the
        street), or None when the building has no front
    """
    cells = ctx.cells
    if not cells:
        return None
    cx = sum(x + 0.5 for x, _z in cells) / len(cells)
    cz = sum(z + 0.5 for _x, z in cells) / len(cells)
    street = getattr(ctx, 'loaded', {}).get('street')
    if street:
        dx, dz = street[0] - cx, street[1] - cz
        norm = math.hypot(dx, dz)
        vec = (dx / norm, dz / norm) if norm > 1e-6 else None
    else:
        vec = COMPASS.get(ctx.front or '')
    if vec is None:
        return None
    along = [(x + 0.5 - cx) * vec[0] + (z + 0.5 - cz) * vec[1] for x, z in cells]
    across = [-(x + 0.5 - cx) * vec[1] + (z + 0.5 - cz) * vec[0] for x, z in cells]
    return {'x': cx, 'z': cz, 'fx': vec[0], 'fz': vec[1],
            'half_width': (max(across) - min(across)) / 2 + 0.5, 'depth': max(along) + 0.5}


def bearing(from_x: float, from_z: float, to_x: float, to_z: float) -> float:
    """Compass bearing in degrees (0 = north = -Z, clockwise)."""
    return math.degrees(math.atan2(to_x - from_x, -(to_z - from_z))) % 360


def _wrap(angle: float) -> float:
    return (angle + 180) % 360 - 180


def crop_share(offset_deg: float, half_angle_deg: float, fov_deg: float) -> tuple[float, float] | None:
    """Left and right share of a rectilinear frame covering ``offset +- half_angle``; None when off-frame."""
    half_fov = fov_deg / 2
    lo, hi = offset_deg - half_angle_deg, offset_deg + half_angle_deg
    if lo <= -half_fov or hi >= half_fov:
        return None
    scale = 2 * math.tan(math.radians(half_fov))

    def share(deg):
        return 0.5 + math.tan(math.radians(deg)) / scale
    return round(share(lo), 4), round(share(hi), 4)


def kartaview_frames(tgt: dict, out_dir: Path, *, query=None, fetch=None) -> list[dict]:
    """The nearest KartaView frames that face the shop from its street side, with the crop that holds it.

    @param query: ``(x, z, radius_m) -> rows`` (rows carry ``id``, ``mc``, ``heading``, ``d``); default is
        :func:`kartaview_fetch.query`
    @param fetch: ``(row, path) -> None`` saves the processed JPEG; default downloads ``fileurlProc``
    """
    if query is None:
        import kartaview_fetch as kv
        query = kv.query
    default_fetch = fetch is None
    if default_fetch:
        fetch = _kartaview_download
    face_x, face_z = tgt['x'] + tgt['fx'] * tgt['depth'], tgt['z'] + tgt['fz'] * tgt['depth']
    scored = []
    for row in query(face_x, face_z, int(KARTAVIEW_RANGE_M[1])):
        cam_x, cam_z = row['mc']
        dist = math.hypot(cam_x - tgt['x'], cam_z - tgt['z'])
        if not KARTAVIEW_RANGE_M[0] <= dist <= KARTAVIEW_RANGE_M[1]:
            continue
        if (cam_x - tgt['x']) * tgt['fx'] + (cam_z - tgt['z']) * tgt['fz'] <= tgt['depth']:
            continue                                     # the camera is not on the street side of the shop
        heading = float(row.get('heading') or 0)
        offset = _wrap(bearing(cam_x, cam_z, tgt['x'], tgt['z']) - heading)
        half = math.degrees(math.atan2(tgt['half_width'] * 1.4, dist)) + 4
        crop = crop_share(offset, half, KARTAVIEW_FOV)
        if crop is None:
            continue
        scored.append((dist + 0.4 * abs(offset), str(row['id']), row, crop))
    frames, used, pending = [], [], []
    for _score, rid, row, crop in sorted(scored, key=lambda s: s[:2]):
        if any(math.hypot(row['mc'][0] - ux, row['mc'][1] - uz) < 4 for ux, uz in used):
            continue
        path = Path(out_dir) / f'kartaview-{rid}.jpg'
        if not path.is_file():
            pending.append((row, path))
        frames.append({'id': f'kartaview-{rid}', 'source': 'kartaview', 'path': path, 'crop': crop})
        used.append(row['mc'])
        if len(frames) == MAX_FRAMES:
            break
    if default_fetch and pending:
        import kartaview_fetch as kv
        from imagery_download import photo_plan, report_download
        pending = [(row if row.get('fileurlProc') else kv._json(f"{kv.API}{row['id']}")['result']['data'], path)
                   for row, path in pending]
        plan = photo_plan('kartaview', [kv.image_record(row) for row, _ in pending], output=str(out_dir))
        report_download(plan)
        from imagery_download import planned_download
        with planned_download(plan):
            for row, path in pending:
                fetch(row, path)
    else:
        for row, path in pending:
            fetch(row, path)
    return frames


def _kartaview_download(row: dict, path: Path) -> None:
    import kartaview_fetch as kv
    if not row.get('fileurlProc'):
        row = kv._json(f"{kv.API}{row['id']}")['result']['data']
    kv.download_photo(row, path)


def streetview_frames(tgt: dict, out_dir: Path, *, fetch=None, to_latlon=None) -> list[dict]:
    """Street View frames aimed at the shop from a point in front of it (two yaws a few blocks apart).

    The thumbnail service returns the nearest pano facing the yaw, so the camera is nominal and only the
    middle of the frame is kept. Few requests per shop (Google ToS); frames stay under ``out_dir``.
    """
    import streetview_sample as sv
    if fetch is None:
        fetch = sv.fetch_bytes
    if to_latlon is None:
        from world_frame import mc_to_wgs84 as to_latlon
    frames = []
    side = (-tgt['fz'], tgt['fx'])
    for slide in (0.0, 9.0):
        cam_x = tgt['x'] + tgt['fx'] * (tgt['depth'] + STANDOFF_M) + side[0] * slide
        cam_z = tgt['z'] + tgt['fz'] * (tgt['depth'] + STANDOFF_M) + side[1] * slide
        yaw = round(bearing(cam_x, cam_z, tgt['x'], tgt['z']))
        fid = f'streetview-{round(cam_x)}_{round(cam_z)}-y{yaw}'
        path = Path(out_dir) / f'{fid}.jpg'
        if not path.is_file():
            lat, lon = to_latlon(cam_x, cam_z)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(fetch(sv.frame_url(lat, lon, yaw)))
        frames.append({'id': fid, 'source': 'google-streetview', 'path': path, 'crop': (0.25, 0.75)})
    return frames


def default_sources():
    """KartaView first; Street View only when KartaView has no frame of the shop."""
    return [kartaview_frames, streetview_frames]


def sheet(frames: list[dict], path: Path) -> Path:
    """Tile the crops of ``frames`` side by side, each captioned with its id."""
    from PIL import Image, ImageDraw
    tiles = []
    for frame in frames:
        img = Image.open(frame['path']).convert('RGB')
        left, right = frame['crop']
        img = img.crop((int(left * img.width), 0, int(right * img.width), img.height))
        tile = img.resize((max(1, round(img.width * SHEET_H / img.height)), SHEET_H))
        ImageDraw.Draw(tile).text((6, 6), frame['id'], fill=(255, 255, 0))
        tiles.append(tile)
    out = Image.new('RGB', (sum(t.width for t in tiles), SHEET_H), 'black')
    x = 0
    for tile in tiles:
        out.paste(tile, (x, 0))
        x += tile.width
    out.save(path)
    return path


def catalogue() -> dict:
    """Fascia colour name to RGB from ``config/sign-options.json``."""
    import sign_options
    return {name: row['map_colour'] for name, row in sign_options.load_catalogue()['fascia_colours'].items()}


def door_words() -> str:
    """The door catalogue as one line of ``block (look)`` entries for the question."""
    import sign_options
    return '; '.join(f'{block} ({row["look"]})' for block, row in sign_options.door_catalogue().items())


def prompt(tags: dict, frames: list[dict], names: list[str]) -> str:
    """The one question for a shop: fascia colour, door and ground-floor proportion, with honesty about doubt."""
    shop = tags.get('name')
    which = f'the shop named "{shop}"' if shop else 'the shop in the middle of each crop'
    return (f"The image shows {len(frames)} street-level crop(s) side by side, captioned with frame ids. "
            f'Each should show the front of {which}, centred. Look only at that shop, never its neighbours. '
            f'Fascia: the board or band above its window that carries the shop sign (not the awning or window '
            f'frames). Door: the shop\'s own customer door; choose the catalogue door whose colour and material '
            f'is closest to the door\'s leaf and frame (a glass door takes the colour of its frame, '
            f'and no catalogue door is glazed, so say glazed true when the leaf is mostly glass): '
            f'{door_words()}. Front: split the height of the shop front, from the pavement to the top of the '
            f'fascia board, into three shares that add up to 1: base = solid wall (brick, stone, tile or panel) '
            f'under the window glass, 0 when the glass reaches the pavement; glass = the window and door zone; '
            f'fascia = the sign board. '
            f'Answer with a JSON object and nothing else: '
            f'{{"visible": true|false, "fascia_colour": one of {json.dumps(names)}, "rgb": [r, g, b] 0-255 of '
            f'the board itself, "confident": true|false, "frames": [ids you used], "why": "few words", '
            f'"door": {{"visible": true|false, "block": one of the door blocks above, "glazed": true|false, '
            f'"confident": true|false, "why": "few words"}}, '
            f'"front": {{"visible": true|false, "base": share, "glass": share, "fascia": share, '
            f'"confident": true|false, "why": "few words"}}}}. '
            f'Say visible false for a part when no crop shows it clearly; say confident false when lighting, '
            f'distance or a mixed look leaves it in doubt.')


def parse_answer(text: str) -> dict:
    """The JSON object in the designer's text.

    @raises ValueError: when there is none
    """
    match = re.search(r'\{.*\}', text, re.S)
    if match is None:
        raise ValueError('no JSON object in the answer')
    data = json.loads(match.group(0))
    if not isinstance(data, dict):
        raise ValueError('answer is not an object')
    return data


def nearest(rgb, table: dict) -> str:
    """The catalogue colour closest to ``rgb`` (Euclidean in sRGB)."""
    return min(table, key=lambda name: sum((a - b) ** 2 for a, b in zip(rgb, table[name])))


def resolve(answer: dict, table: dict) -> tuple[str | None, str | None]:
    """The catalogue colour an answer names, or the one nearest its rgb; ``(colour, note)``.

    @returns: ``(None, reason)`` when the answer gives neither a catalogue name nor a usable rgb
    """
    name = answer.get('fascia_colour')
    rgb = answer.get('rgb')
    usable = isinstance(rgb, (list, tuple)) and len(rgb) == 3 and all(isinstance(c, (int, float)) for c in rgb)
    if name in table:
        near = nearest(rgb, table) if usable else None
        return name, (f'named {name}, rgb nearest {near}' if near and near != name else None)
    if usable:
        return nearest(rgb, table), f'{name!r} is not a catalogue colour: nearest to rgb'
    return None, f'answer names no catalogue colour ({name!r})'


def _fascia_part(answer: dict, table: dict, used: list[str], evidence: str, record: dict) -> None:
    """The fascia colour from its part of the answer; the class palette stays when unseen or unsure."""
    if not answer.get('visible', True) or answer.get('confident') is False:
        record['unsure'].append(f'fascia colour: unsure from {", ".join(used)} '
                                f'({"fascia not visible" if not answer.get("visible", True) else "designer not confident"}): '
                                f'class default fascia')
        return
    colour, note = resolve(answer, table)
    if colour is None:
        record['unsure'].append(f'fascia colour: {note}: class default fascia')
        return
    flags = [note] if note else []
    record['fields']['fascia_colour'] = {'value': colour, 'rests_on': 'street-level imagery',
                                         'flags': flags, 'evidence': evidence}
    record['patch'].setdefault('signs', {})['fascia_colour'] = colour
    record['unsure'] += [f'fascia colour: {flag}' for flag in flags]


def rows_from_shares(base, glass, fascia, total: int = SHOP_BAND_ROWS) -> tuple[int, int, int] | None:
    """Whole block rows ``(base, glass, fascia)`` of a shop band from the shares the designer read.

    The shares are normalised and turned into rows of a ``total``-row band: a fascia is always at least one
    row and at most two, a wall base is at most two (none when thinner than half a row), and glass keeps what
    is left, never less than one row. Chaiiwala-like 0 / 0.75 / 0.25 gives 0 / 3 / 1; 0.25 / 0.5 / 0.25 gives 1 / 2 / 1.

    @returns: None when a share is not a non-negative number or all are zero
    """
    shares = (base, glass, fascia)
    try:
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= 0
                   for v in shares):
            return None
    except OverflowError:       # a huge JSON integer
        return None
    whole = sum(shares)
    if whole <= 0:
        return None
    ideal_base, _ideal_glass, ideal_fascia = (v / whole * total for v in shares)
    fascia_rows = min(2, max(1, math.floor(ideal_fascia + 0.5)))
    base_rows = min(2, math.floor(ideal_base + 0.5)) if ideal_base >= MIN_BASE_ROWS else 0
    glass_rows = total - base_rows - fascia_rows
    if glass_rows < 1:
        base_rows -= 1 - glass_rows
        glass_rows = 1
    return base_rows, glass_rows, fascia_rows


def _unsure_flag(what: str, part: dict, used: list[str]) -> list[str]:
    """The unsure flag of a seen part. A part the frames show is used even when the designer is not confident
    (the class default is known to be wrong for most shops); the flag keeps the doubt on the record."""
    if part.get('confident') is False:
        return [f'{what}: unsure from {", ".join(used)} (designer not confident; the read is kept)'
                + (f': {part["why"]}' if part.get('why') else '')]
    return []


def _door_part(answer: dict, used: list[str], record: dict) -> None:
    """The shop's door from its part of the answer; the class door stays when it is unseen, unsure or unknown."""
    import sign_options
    part = answer.get('door')
    if not isinstance(part, dict):
        record['unsure'].append('door: no answer: class default door')
        return
    if not part.get('visible', True):
        record['unsure'].append(f'door: not visible in {", ".join(used)}: class default door')
        return
    block = part.get('block')
    if not isinstance(block, str) or block not in sign_options.door_catalogue():
        record['unsure'].append(f'door: {block!r} is not a catalogue door: class default door')
        return
    glazed = part.get('glazed')
    flags = _unsure_flag('door', part, used)
    why = f"{'glazed' if glazed is True else 'solid'} door in the photo" + (f"; {part['why']}" if part.get('why') else '')
    record['fields']['door'] = {'value': block, 'rests_on': 'street-level imagery', 'flags': flags,
                                'evidence': f'{", ".join(used)}; {why}',
                                'glazed': glazed is True}
    record['patch'].setdefault('signs', {})['door'] = block
    record['unsure'] += flags


def _front_part(answer: dict, used: list[str], record: dict) -> None:
    """The shop's wall base, glass and fascia rows from its shares; the class recipe stays when unsure."""
    part = answer.get('front')
    if not isinstance(part, dict):
        record['unsure'].append('shop front rows: no answer: class default rows')
        return
    if not part.get('visible', True):
        record['unsure'].append(f'shop front rows: not visible in {", ".join(used)}: class default rows')
        return
    rows = rows_from_shares(part.get('base'), part.get('glass'), part.get('fascia'))
    if rows is None:
        record['unsure'].append(f'shop front rows: unusable shares {part.get("base")!r}/{part.get("glass")!r}/'
                                f'{part.get("fascia")!r}: class default rows')
        return
    base_rows, glass_rows, fascia_rows = rows
    value = {'base_rows': base_rows, 'glass_rows': glass_rows, 'fascia_rows': fascia_rows}
    flags = _unsure_flag('shop front rows', part, used)
    record['fields']['shop_front'] = {
        'value': value, 'rests_on': 'street-level imagery', 'flags': flags,
        'evidence': f'{", ".join(used)}; shares base {part["base"]} glass {part["glass"]} fascia {part["fascia"]}'
                    + (f"; {part['why']}" if part.get('why') else '')}
    record['patch'].setdefault('signs', {}).update(value)
    record['unsure'] += flags


def make_step(sources=None, out_dir: Path | None = None):
    """A row-read step ``step(ctx, record)``; ``sources`` and ``out_dir`` default to the world's providers."""
    def step(ctx, record):
        tgt = target(ctx)
        if tgt is None:
            record['unsure'].append('fascia colour: no street front to look from: class default fascia, door and rows')
            return
        frames_dir = out_dir
        frames = []
        for source in sources if sources is not None else default_sources():
            if frames_dir is None:  # resolved only when a source is about to run
                from script_env import ROOT
                frames_dir = Path(ROOT) / 'instance' / 'fascia-frames'
            try:
                frames = source(tgt, frames_dir)
            except Exception as exc:  # noqa: BLE001 - a provider failing means the next one, then the default
                record['unsure'].append(f'fascia colour: {getattr(source, "__name__", "source")} failed '
                                        f'({str(exc)[:100]})')
                continue
            if frames:
                break
        if not frames:
            record['unsure'].append('fascia colour: no street-level frame of the shop front: class default fascia, door and rows')
            return
        table = catalogue()
        png = ctx.work_dir / f'{ctx.way_id}-fascia.png'
        sheet(frames, png)
        try:
            call = ctx.ask('fascia', png, prompt(ctx.tags, frames, sorted(table)))
            answer = parse_answer(call['text'])
        except (RuntimeError, ValueError) as exc:
            record['unsure'].append(f'fascia colour: designer ask failed ({str(exc)[:100]}): class default fascia, door and rows')
            return
        used = [f['id'] for f in frames if f['id'] in (answer.get('frames') or [])] or [f['id'] for f in frames]
        record['patch'].setdefault('evidence_reads', {})['street_photos'] = used
        evidence = f"{frames[0]['source']} frames {', '.join(used)}" + (f"; {answer['why']}" if answer.get('why') else '')
        _fascia_part(answer, table, used, evidence, record)
        _door_part(answer, used, record)
        _front_part(answer, used, record)
    step.__name__ = 'fascia_step'
    return step


fascia_step = make_step()


def label_in_spec(spec: dict, way_id: str) -> str | None:
    """The label a spec gives a map way (``ways`` maps way id or ``w<id>`` plan to label)."""
    ways = spec.get('ways') or {}
    return ways.get(str(way_id)) or ways.get(f'w{way_id}')


def main(argv=None) -> int:
    """Read one shop's fascia colour, door and ground-floor rows and print the ``signs`` patch; never edits a spec.

    For a hand-specced shop: run it with ``--spec`` (a spec file, read only) to get the label-keyed patch to
    apply by hand or through the owner's spec edit.
    """
    import argparse

    import osm_footprints
    import roof_read as RR
    import row_read
    import typology_spec
    from build_roles import resolve_roles
    from script_env import ROOT
    parser = argparse.ArgumentParser(description=main.__doc__)
    parser.add_argument('--download-authorized', action='store_true', help='authorize large or unknown-size imagery')
    parser.add_argument('--way', required=True, help='map way id of the shop')
    parser.add_argument('--spec', type=Path, help='spec file to take the label from (read only)')
    parser.add_argument('--read-cache', type=Path, help='cache dir (default: the world instance/row-read-cache)')
    args = parser.parse_args(argv)
    buildings, streets = typology_spec.load_buildings(osm_footprints.OSMIndex(), way_ids=[args.way])
    cache = args.read_cache or Path(ROOT) / 'instance' / 'row-read-cache'
    from imagery_download import authorized_download
    with authorized_download(args.download_authorized):
        record = row_read.read_building(args.way, '', loader=lambda way: RR.load(way, (buildings, streets)),
                                       role_id=resolve_roles().designer, cache_dir=cache, steps=[fascia_step])
    label = label_in_spec(json.loads(args.spec.read_text()), args.way) if args.spec else None
    signs = record['patch'].get('signs')
    print(json.dumps({'way': args.way, 'label': label, 'fascia': record['fields'].get('fascia_colour'),
                      'door': record['fields'].get('door'), 'shop_front': record['fields'].get('shop_front'),
                      'spec_patch': {'signs': {label or '<label>': signs}} if signs else None,
                      'unsure': record['unsure'], 'asks': record['asks'], 'cost': row_read.cost(record)}, indent=2))
    return 0
