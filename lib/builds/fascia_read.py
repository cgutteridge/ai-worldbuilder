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
part or a failed ask omits the fascia when presence is unknown. Colour uncertainty keeps the hashed
colour fallback when the fascia or usable front shares establish presence. Door and glass defaults
remain independent; each fallback is recorded.
Frames are fetched into the world's gitignored ``instance/fascia-frames`` and never committed. Nothing here
names a shop: the shop's own ``name`` tag is the only hint the designer gets.

Plug-in sources are ``source(target, out_dir) -> [frame]`` where a frame is ``{id, source, path, crop}`` and
``crop`` is the (left, right) share of the image width that holds the shop. Tests pass doubles.
"""
from __future__ import annotations

import json
import math
import re
import sys
from pathlib import Path

import street_frames as SF
from run_mode import is_unattended
from street_frames import KARTAVIEW_FOV, KARTAVIEW_RANGE_M, STANDOFF_M, COMPASS, bearing, crop_share, _wrap

MAX_FRAMES = 3
SHEET_H = 360                 # px height of each crop on the sheet
SHOP_BAND_ROWS = 4            # rows of a shop's ground-floor band: the class recipe's 2 glass + 2 fascia
MIN_BASE_ROWS = 0.5           # a wall base thinner than this many rows (of SHOP_BAND_ROWS) is no base


def target(ctx) -> dict | None:
    """Footprint target using the supplied street point before the cardinal front."""
    return SF.target(ctx.cells, ctx.front, getattr(ctx, 'loaded', {}).get('street'))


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
    frames, pending = [], []
    rows = query(face_x, face_z, int(KARTAVIEW_RANGE_M[1]))
    for candidate in SF.positioned_candidates(tgt, rows, limit=MAX_FRAMES):
        path = Path(out_dir) / f"{candidate['id']}.jpg"
        if not path.is_file():
            pending.append((candidate['row'], path))
        frames.append({'id': candidate['id'], 'source': 'kartaview', 'path': path, 'crop': candidate['crop']})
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


def streetview_frames(tgt: dict, out_dir: Path, *, fetch=None, to_latlon=None, locate=None) -> list[dict]:
    """Street View frames aimed at the shop from a point in front of it (two yaws a few blocks apart).

    Each point snaps to the nearest pano, which is then turned to face the shop from its real position.
    When that position is unknown the requested yaw stands, so only the middle of the frame is kept. Points
    that snap to one pano give one frame, noted beside it as ``<id>.same.json``. Few requests per shop
    (Google ToS); frames stay under ``out_dir``. A saved view is not fetched again; a missing one is retried,
    and a failed retry leaves the saved views usable. A blank (no imagery) picture is unavailable: it is not
    saved, the reason is printed, and a later run retries it. A blank one saved earlier counts as missing.

    @raises BlankFrame: blank pictures left no usable view
    @param locate: ``frames -> [position fields]``; default is the provider's ``locate_aims`` when it also
        does the fetching
    """
    import streetview_sample as sv
    if fetch is None:
        fetch = sv.fetch_bytes
        locate = locate or sv.locate_aims
    if to_latlon is None:
        from world_frame import mc_to_wgs84 as to_latlon
    aims = [{**aim, 'target': tgt, 'path': Path(out_dir) / f"{aim['id']}.jpg"} for aim in SF.streetview_aims(tgt)]

    def usable(path: Path) -> bool:
        return path.is_file() and not sv.blank_picture(path.read_bytes())

    def noted_same(aim) -> bool:
        """Whether an earlier run found that this aim shows the same view as a saved one."""
        note = aim['path'].with_suffix('.same.json')
        if not note.is_file():
            return False
        data = json.loads(note.read_text())
        return data['target'] == tgt and usable(Path(out_dir) / f"{data['same_as']}.jpg")

    saved = [aim for aim in aims if usable(aim['path'])]
    missing = [aim for aim in aims if aim not in saved and not noted_same(aim)]
    blank = set()                 # URLs that returned no imagery: not asked twice in one run
    if missing:
        for aim in aims:
            aim['lat'], aim['lon'] = to_latlon(*aim['aim_mc'])
        for aim, fields in zip(aims, locate(aims) if locate else ()):
            aim.update(fields)

        def view(aim):
            return aim.get('image_url') or sv.frame_url(aim['lat'], aim['lon'], aim['yaw'])
        views = {view(aim): aim for aim in saved}
        for aim in missing:
            url = view(aim)
            if url in views:
                aim['path'].with_suffix('.same.json').write_text(
                    json.dumps({'same_as': views[url]['id'], 'target': tgt}) + '\n')
                continue
            if url not in blank:
                try:
                    raw = fetch(url)
                except sv.pano_position.FETCH_ERRORS as exc:
                    if not saved:
                        raise
                    print(f"{aim['id']}: not fetched ({exc}); using the saved view", file=sys.stderr)
                    continue
                if not sv.blank_picture(raw):
                    aim['path'].parent.mkdir(parents=True, exist_ok=True)
                    aim['path'].write_bytes(raw)
                    views[url] = aim
                    continue
                blank.add(url)
            print(f"{aim['id']}: unavailable, {sv.BLANK}", file=sys.stderr)
    frames = [{'id': aim['id'], 'source': 'google-streetview', 'path': aim['path'], 'crop': (0.25, 0.75)}
              for aim in aims if usable(aim['path'])]
    if blank and not frames:
        raise SF.BlankFrame(sv.BLANK)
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
            f'"front": {{"visible": true|false, "customer_front": true|false, "base": share, "glass": share, "fascia": share, '
            f'"confident": true|false, "why": "few words"}}}}. '
            f'For front.customer_front say true only when the target shop customer entrance/display frontage is '
            f'visible, not a rear or side service wall. Say visible false for a part when no crop shows it clearly; '
            f'say confident false when lighting, '
            f'distance or a mixed look leaves it in doubt. Top-level confident describes fascia colour '
            f'certainty only; visible describes whether the board is seen. Keep the front shares independent '
            f'of colour confidence, and use fascia 0 when no board is seen on a visible front.')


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
    """Keep visible fascia geometry independently of colour confidence; disclose the hashed colour fallback."""
    if answer.get('visible') is True:
        record['patch']['signs']['fascia_rows'] = 2
    if not answer.get('visible', True) or answer.get('confident') is False:
        record['unsure'].append(f'fascia colour: unsure from {", ".join(used)} '
                                f'({"fascia not visible" if not answer.get("visible", True) else "designer not confident"}): '
                                f'hashed fascia colour fallback if a band is supported')
        return
    colour, note = resolve(answer, table)
    if colour is None:
        record['unsure'].append(f'fascia colour: {note}: hashed fascia colour fallback if a band is supported')
        return
    flags = [note] if note else []
    record['patch']['signs']['fascia_rows'] = 2
    record['fields']['fascia_colour'] = {'value': colour, 'rests_on': 'street-level imagery',
                                         'flags': flags, 'evidence': evidence}
    record['patch'].setdefault('signs', {})['fascia_colour'] = colour
    record['unsure'] += [f'fascia colour: {flag}' for flag in flags]


def rows_from_shares(base, glass, fascia, total: int = SHOP_BAND_ROWS) -> tuple[int, int, int] | None:
    """Whole block rows ``(base, glass, fascia)`` of a shop band from the shares the designer read.

    Positive fascia shares use one or two rows; a zero share omits the board. A wall base is at most two
    (none when thinner than half a row), and glass keeps what is left, between one and three rows.
    Chaiiwala-like 0 / 0.75 / 0.25 gives 0 / 3 / 1; 0.25 / 0.5 / 0.25 gives 1 / 2 / 1.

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
    fascia_rows = min(2, max(1, math.floor(ideal_fascia + 0.5))) if fascia > 0 else 0
    base_rows = min(2, math.floor(ideal_base + 0.5)) if ideal_base >= MIN_BASE_ROWS else 0
    glass_rows = min(3, total - base_rows - fascia_rows)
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
    """Keep usable front shares independently of colour; unseen or unusable shares keep door/glass defaults."""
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


def _frames_record(ctx) -> Path | None:
    """Where the frames behind a building's cached fascia ask are listed, or None without a cache."""
    cache = getattr(ctx, 'cache_dir', None)
    return Path(cache) / f'{ctx.way_id}-fascia-frames.json' if cache else None


def _mark_lost_replay(ctx, record: dict) -> None:
    """Flag a cache-only replay that drops a shop front an earlier run's cached ask answered (#748)."""
    listed = _frames_record(ctx)
    if getattr(ctx, 'cached_only', False) and listed is not None \
            and any(path != listed for path in listed.parent.glob(f'{ctx.way_id}-fascia-*.json')):
        record['shop_front_lost'] = True


def _saved_frames(ctx) -> list[dict]:
    """The frames an earlier read used, only when every one is still on disk; never fetches."""
    record = _frames_record(ctx)
    if record is None or not record.is_file():
        return []
    frames = [{**frame, 'path': Path(frame['path'])} for frame in json.loads(record.read_text())]
    return frames if all(frame['path'].is_file() for frame in frames) else []


def make_step(sources=None, out_dir: Path | None = None):
    """A row-read step ``step(ctx, record)``; ``sources`` and ``out_dir`` default to the world's providers."""
    def step(ctx, record):
        record['patch'].setdefault('signs', {})['fascia_rows'] = 0
        tgt = target(ctx)
        if tgt is None:
            record['unsure'].append('fascia presence unknown: band omitted (no street front to look from); '
                                    'class default door and glass rows')
            return
        frames_dir = out_dir
        cached_only = getattr(ctx, 'cached_only', False)
        frames = _saved_frames(ctx) if cached_only else []
        for source in () if cached_only else sources if sources is not None else default_sources():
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
            _mark_lost_replay(ctx, record)
            record['unsure'].append('fascia presence unknown: band omitted (no street-level frame of the shop front); '
                                    'class default door and glass rows')
            return
        table = catalogue()
        png = ctx.work_dir / f'{ctx.way_id}-fascia.png'
        sheet(frames, png)
        try:
            call = ctx.ask('fascia', png, prompt(ctx.tags, frames, sorted(table)))
            answer = parse_answer(call['text'])
        except (RuntimeError, ValueError) as exc:
            _mark_lost_replay(ctx, record)
            record['unsure'].append(f'fascia presence unknown: band omitted (designer ask failed: {str(exc)[:100]}); '
                                    'class default door and glass rows')
            return
        listed = _frames_record(ctx)
        if listed is not None and not cached_only:
            listed.write_text(json.dumps([{**f, 'path': str(f['path'])} for f in frames]) + '\n')
        used = [f['id'] for f in frames if f['id'] in (answer.get('frames') or [])] or [f['id'] for f in frames]
        record['patch'].setdefault('evidence_reads', {})['street_photos'] = used
        evidence = f"{frames[0]['source']} frames {', '.join(used)}" + (f"; {answer['why']}" if answer.get('why') else '')
        _fascia_part(answer, table, used, evidence, record)
        _door_part(answer, used, record)
        _front_part(answer, used, record)
        front = answer.get('front') or {}
        if (isinstance(front, dict) and front.get('visible') is True and front.get('confident') is True
                and front.get('customer_front') is True):
            # The image verifies the targeted frontage; its map/camera direction supplies
            # the cardinal face. A model cannot infer compass direction from a crop.
            face = max(COMPASS, key=lambda key: COMPASS[key][0] * tgt['fx'] + COMPASS[key][1] * tgt['fz'])
            record['patch']['evidence_reads']['front_street'] = {'face': face, 'evidence_ids': used}
        if record['patch']['signs']['fascia_rows'] == 0:
            record['unsure'].append('fascia presence unknown or no positive fascia share: band omitted')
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
    parser.add_argument('--way', required=True, help='map way id of the shop')
    parser.add_argument('--spec', type=Path, help='spec file to take the label from (read only)')
    parser.add_argument('--read-cache', type=Path, help='cache dir (default: the world instance/row-read-cache)')
    parser.add_argument('--read', action='store_true',
                        help='allow the designer model ask under UNATTENDED, where the default is none')
    args = parser.parse_args(argv)
    if is_unattended() and not args.read:
        parser.error(f'UNATTENDED: no model reads by default; pass --read to ask {resolve_roles().designer}')
    buildings, streets = typology_spec.load_buildings(osm_footprints.OSMIndex(), way_ids=[args.way])
    cache = args.read_cache or Path(ROOT) / 'instance' / 'row-read-cache'
    record = row_read.read_building(args.way, '', loader=lambda way: RR.load(way, (buildings, streets)),
                                    role_id=resolve_roles().designer, cache_dir=cache, steps=[fascia_step])
    label = label_in_spec(json.loads(args.spec.read_text()), args.way) if args.spec else None
    signs = record['patch'].get('signs')
    print(json.dumps({'way': args.way, 'label': label, 'fascia': record['fields'].get('fascia_colour'),
                      'door': record['fields'].get('door'), 'shop_front': record['fields'].get('shop_front'),
                      'spec_patch': {'signs': {label or '<label>': signs}} if signs else None,
                      'unsure': record['unsure'], 'asks': record['asks'], 'cost': row_read.cost(record)}, indent=2))
    return 0
