"""Per-building roof read for generated house and shop rows (#474, #566).

Each building is read on its own, never copied.

``typology_spec.generate`` calls a *reader* for every requested house and every requested building of a
feature-path (commercial) row (and every way of a built plan being replaced). A building not requested takes its
earlier read from the ask cache (``reader.cached``: no ask, no download) or else stays on defaults (#743).
The reader loads that building's lidar and aerial, runs the read step
(:mod:`roof_read`) with one designer ask (plus one bounded house-family retry when needed), and returns a *record*: what was read, what it rests on, what is unsure, what the ask cost, and a *patch* of
spec keys for that building's label. A missing image or a failed ask drops to lidar alone, and a failed
read to the class default; one building's design is never taken from its neighbour.

Plumbing for further per-building fields (fascia colour, roof material from the aerial): write a *step*
``step(ctx, record)`` and append it to :data:`STEPS`. A step may call ``ctx.ask(key, png, prompt)`` (designer
role, cached by building plan + image + prompt, tokens, cost and elapsed time recorded on the record), adds
entries to ``record['fields']`` (value, rests_on, flags, evidence) and keys to ``record['patch']`` (label-keyed
spec keys: ``signs``, ``roofs`` ...; dict values merge over what the generator wrote). Nothing else changes.

Tests pass ``loader`` and ``runner`` doubles; nothing here reads a world unless the default loader is used.
"""
from __future__ import annotations

import hashlib
import json
import tempfile
import time
from pathlib import Path

import numpy as np

import fascia_read as FR
import roof_read as RR

MIN_IMAGE_SHARE = 0.5   # less of the crop covered by aerial than this and no ask is made


def _digest(blob: bytes, role_id: str) -> str:
    """Cache key part for one ask: the image and prompt bytes plus the role that answered."""
    return hashlib.sha256(blob + role_id.encode()).hexdigest()[:20]


def _family(model: str, effort: str | None) -> tuple[str, str | None]:
    """A model without its host prefix and version (``claude-opus-5-5`` -> ``opus``), with its effort."""
    return model.removeprefix('claude-').split('-')[0], effort


class NotCached(RuntimeError):
    """A cache-only read needed an answer that is not stored."""


class Ctx:
    """What a step sees for one building: its evidence, tags, wall and the cached designer ask."""

    def __init__(self, way_id, loaded, wall, role_id, cache_dir, runner, work_dir, cached_only=False):
        self.cached_only = cached_only      # replay stored answers only: no designer ask, no new frames
        self.way_id = str(way_id)
        self.loaded = loaded
        self.evidence = loaded['evidence']
        self.tags = loaded['tags']
        self.is_house = self.tags.get('building') in {
            'house', 'residential', 'terrace', 'semidetached_house', 'detached'}
        self.cells = loaded['cells']
        self.front = loaded.get('front')
        self.wall = wall
        self.role_id = role_id
        self.cache_dir = cache_dir
        self.runner = runner
        self.work_dir = work_dir
        self.asks: list[dict] = []
        self.main_volume = None     # set by roof_step; the colour step reads its measured aerial colour

    def image_share(self) -> float:
        """Share of the aerial crop that has pixels (0 when there is no image)."""
        img = self.evidence.img
        if img is None or img.size == 0:
            return 0.0
        return float(np.isfinite(img[..., 0]).mean())

    def ask(self, key: str, png: Path, prompt: str, validate=None) -> dict:
        """One designer ask, cached by the image bytes, the prompt (which holds the plan) and the role.

        @param validate: optional ``call -> any`` run on a fresh answer before it is cached; it raises
            (``ValueError``) to reject an answer that cannot be used, and a rejected answer is not cached
            (its cost is still recorded on ``asks``)
        @returns: the :func:`designer_ask.ask` result plus ``cached`` and ``elapsed_s``; also appended to ``asks``
        @raises RuntimeError: when the call fails (nothing is cached); :class:`NotCached` on a cache-only miss
        @raises ValueError: when ``validate`` rejects the answer (nothing is cached)
        """
        import designer_ask
        blob = Path(png).read_bytes() + b'\0' + prompt.encode() + b'\0'
        stored = self.cache_dir / f'{self.way_id}-{key}-{_digest(blob, self.role_id)}.json' if self.cache_dir else None
        found = stored if stored is None or stored.is_file() else self._earlier_answer(key, blob) or stored
        if found is not None and found.is_file():
            call = json.loads(found.read_text())
            call['cached'] = True
        elif self.cached_only:
            raise NotCached(f'no cached {key} answer')
        else:
            began = time.monotonic()
            call = designer_ask.ask(Path(png), prompt, role_id=self.role_id, runner=self.runner)
            call['elapsed_s'] = round(time.monotonic() - began, 1)
            call['cached'] = False
        self.asks.append({'key': key, 'model': call.get('model'), 'effort': call.get('effort'),
                          'tokens': call.get('total_tokens'), 'cost_usd': call.get('cost_usd'),
                          'elapsed_s': call.get('elapsed_s'), 'cached': call['cached'],
                          'measured': call.get('measured')})
        if not call['cached']:
            if validate is not None:
                validate(call)      # a rejected answer raises here, before anything is stored
            if stored is not None:
                stored.parent.mkdir(parents=True, exist_ok=True)
                stored.write_text(json.dumps(call, indent=2) + '\n')
        return call

    def _earlier_answer(self, key: str, blob: bytes) -> Path | None:
        """The newest answer to the same image and prompt from another version of the role's model family.

        The role is a family alias (``opus-low``), so an answer stored under a versioned id still counts.
        """
        import designer_ask
        want = _family(*designer_ask.role_model(self.role_id))
        stored = self.cache_dir.glob(f'{self.way_id}-{key}-{"?" * 20}.json')     # not fascia-frames.json
        for path in sorted(stored, key=lambda p: p.stat().st_mtime, reverse=True):
            call = json.loads(path.read_text())
            model, effort = call.get('model'), call.get('effort')
            if not model or _family(model, effort) != want:
                continue
            if path.name == f'{self.way_id}-{key}-{_digest(blob, f"{model}-{effort}" if effort else model)}.json':
                return path
        return None


def _evidence_text(row: dict) -> str:
    """One line of what a trust row rests on and how each source stood."""
    srcs = ', '.join(f'{k} {v}' for k, v in row.items() if k not in ('value', 'rests_on', 'aerial_rgb', 'support'))
    return f"rests on {row['rests_on']}" + (f'; {srcs}' if srcs else '')


def roof_step(ctx: Ctx, record: dict) -> None:
    """Storeys, roof kind and material for the building, from the lidar profile and one image ask."""
    ev = ctx.evidence
    vols = RR.measure(ev, RR.segment(ev))
    types = RR.roof_types()
    question = RR.prompt(vols, types)
    answer = None
    share = ctx.image_share()
    if share < MIN_IMAGE_SHARE:
        record['unsure'].append('no aerial image over the plot: lidar and class default only')
    else:
        png = ctx.work_dir / f'{ctx.way_id}-roof.png'
        RR.crop_png(ev, vols, png)
        try:
            call = ctx.ask('roof', png, question, validate=lambda c: RR.parse_answer(c['text'], vols, types))
            answer = RR.parse_answer(call['text'], vols, types)
        except (RuntimeError, ValueError) as exc:
            record['unsure'].append(f'designer ask failed ({str(exc)[:120]}): lidar and class default only')
    defaults, _wall, body = RR._defaults(ctx.tags)
    result = RR.read(ev, answer, defaults=defaults, tags=ctx.tags, body=body, cells=ctx.cells)
    if ctx.is_house and share >= MIN_IMAGE_SHARE:
        main = next(v for v in result['volumes'] if v['id'] == result['main'])
        from roof_material import roof_blocks
        slope = 'pitched' if any(v['trust']['form']['value'] in RR.PITCHED
                                 for v in result['volumes'] if not v['beyond']) else 'flatish'
        if (main['trust']['colour']['rests_on'] != 'image'
                or not roof_blocks(RR._family(main['trust']['colour']['value']), slope).get('ok')):
            # A separate prompt/key leaves a valid cached first read free on reruns.
            retry = question + ('\nThe house roof family was missing or unusable. Read its roof type from '
                                'the IMAGE again; do not infer colour from measured aerial RGB. '
                                'Use unsure only when the image cannot support a roof type.')
            try:
                call = ctx.ask('roof-family', png, retry,
                               validate=lambda c: RR.parse_answer(c['text'], vols, types))
                answer = RR.parse_answer(call['text'], vols, types)
                result = RR.read(ev, answer, defaults=defaults, tags=ctx.tags, body=body, cells=ctx.cells)
            except (RuntimeError, ValueError) as exc:
                record['unsure'].append(f'house roof family retry failed ({str(exc)[:120]})')
    import feature_roof_zones as FZ
    mass = RR.roof_columns(ctx.cells, ev.columns, mass_m=FZ.ZONE_LIDAR_MASS_M)   # the builder's own zone threshold
    proposal = RR.proposal(result, name='read', way_id=ctx.way_id, front=ctx.front, wall=ctx.wall, mass_cells=mass)
    main = next(v for v in result['volumes'] if v['id'] == result['main'])
    ctx.main_volume = main          # the colour step reads its measured aerial colour
    tr = main['trust']
    roofs = proposal['roofs']['a']
    substituted = False
    if ctx.is_house and tr['colour']['rests_on'] != 'image':
        # RR.read may use measured colour for shops. House colour must come from an image read.
        slope = 'pitched' if roofs['kind'] == 'pitched' else 'flat'
        roofs = {**roofs, 'material': RR._family(defaults['roof'][slope])}
        substituted = True
        record['unsure'].append('house roof family unresolved: image read missing; class default colour')
    if roofs['kind'] == 'pitched':
        from roof_material import roof_blocks
        if not roof_blocks(roofs['material'], 'pitched').get('ok'):
            # the read's colour has no full, slab and stairs triad (a flat-roof material): use the class roof
            record['unsure'].append(f"roof material {roofs['material']} is not a pitched roof triad: class default")
            roofs = {**roofs, 'material': RR._family(defaults['roof']['pitched'])}
            substituted = True
    if (tr['colour']['rests_on'] == 'image' and tr['colour']['measured'] == 'disagree'
            and roofs['material'] == proposal['roofs']['a']['material']):
        record['patch'].setdefault('evidence_reads', {})['roof_colour_override'] = {
            'measured': f'{main["colour_class"]} rgb={main["rgb"]}',
            'image': roofs['material'],
            'reason': _evidence_text(tr['colour']),
        }
    record['fields'].update({
        'storeys': {'value': proposal['storeys']['a'], 'rests_on': tr['storeys']['rests_on'],
                    'flags': list(tr['flags']), 'evidence': _evidence_text(tr['storeys'])},
        'roof_kind': {'value': roofs['kind'], 'rests_on': tr['form']['rests_on'],
                      'flags': list(tr['flags']), 'evidence': _evidence_text(tr['form'])},
        'roof_material': {'value': roofs['material'],
                          'rests_on': 'class default' if substituted else tr['colour']['rests_on'],
                          'flags': list(tr['flags']), 'evidence': _evidence_text(tr['colour'])},
    })
    if ctx.is_house:
        field = record['fields']['roof_material']
        field['look'] = tr['colour']['value'] if field['rests_on'] == 'image' else None
        if substituted:
            field['evidence'] = 'image roof family unavailable; class default colour'
    record['unsure'] += [f'{flag}' for flag in tr['flags']]
    patch = {'storeys': proposal['storeys']['a'], 'roofs': roofs}
    for key in ('zones', 'volumes'):
        if key in proposal:
            patch[key] = proposal[key]['a']
    if 'zones' in patch and not _zone_mass(ctx):
        # the builder refuses a zone with no lidar mass over its threshold; keep a plain roof and say so
        patch.pop('zones')
        patch['roofs'] = {k: v for k, v in roofs.items() if k not in ('stairs', 'finish')}
        record['unsure'].append('lidar shows too little roof mass for roof zones: plain roof of the read kind')
    record['patch'].update(patch)
    record['notes'] = proposal['notes']
    if ctx.is_house:
        field = record['fields']['roof_material']
        record['notes'] = (f"Way {ctx.way_id}: roof colour {roofs['material']} ({field['rests_on']}); "
                           + field['evidence'])
    record['status'] = ('roof family unresolved' if ctx.is_house and substituted
                        else 'read' if answer is not None else 'lidar only')


def _zone_mass(ctx: Ctx) -> bool:
    """True when the footprint keeps roof columns at the builder's zone mass threshold (same helpers)."""
    import feature_roof_zones as FZ
    return bool(RR.roof_columns(ctx.cells, ctx.evidence.columns, mass_m=FZ.ZONE_LIDAR_MASS_M))


def roof_colour_step(ctx: Ctx, record: dict) -> None:
    """Measured aerial colour against the roof material of the main volume (#476, #483); no extra ask.

    The mean colour over the building's roof pixels (cast-corrected against neutral ground in the same crop,
    :func:`roof_read.cast_gain`) names the nearest family through :func:`roof_material.pick_from_colour`.
    It rests on one aerial source, whose season and light differ from the lidar's, so it is not proof:

    - when the designer's image read chose the family, that family stands. The measured colour only
      confirms it (``agree``) or adds an unsure flag (``disagree``); it never replaces it;
    - when nothing was read (lidar only, class default, or a read colour with no pitched triad), the
      measured colour may replace the type-derived material unless that already is the pick (or, for a weak
      pick, its runner-up).

    Houses skip this step: their roof colour comes only from the image read (#566).

    Either way ``fields['roof_material']`` records the family, what it rests on, the measured colour and
    whether the two agree. Nothing is changed when there is no usable colour (no image, leaf cover or deep
    shadow over the volume, or a hidden image read).
    """
    if getattr(ctx, 'is_house', False):
        return
    main = ctx.main_volume
    roofs = record['patch'].get('roofs')
    if not main or not roofs:
        return
    if (main.get('label') or {}).get('hidden'):
        return
    rgb = main.get('rgb')
    if rgb is None or ctx.image_share() < MIN_IMAGE_SHARE:
        return
    if (main.get('green') or 0) > RR.GREEN_MAX:
        record['unsure'].append('roof colour not used: leaf cover over the roof pixels')
        return
    if (main.get('lum_ratio') or 1.0) < RR.SHADOW_RATIO:
        record['unsure'].append('roof colour not used: roof in deep shadow')
        return
    from roof_material import pick_from_colour
    mean = tuple(int(round(float(c) * 255)) for c in rgb)
    slope = 'pitched' if roofs['kind'] == 'pitched' else 'flatish'
    pick = pick_from_colour(mean, slope)
    before = roofs.get('material')
    field = record['fields'].get('roof_material', {})
    flags = list(field.get('flags', []))
    agrees = before == pick['family'] or bool(pick['close'] and before == pick['runner_up'])
    gain = main.get('cast_gain')
    corrected = f" after cast correction {tuple(gain)}" if gain else ', no neutral ground to correct against'
    seen = (f"measured aerial rgb={mean}{corrected}"
            + f", nearest roof look {pick['family']} (distance {pick['distance']}"
            + (f"; weak, {pick['runner_up']} is nearly as near" if pick['close'] else '') + ')')
    if field.get('rests_on') == 'image' and before:
        # the image read decided the family: the measured colour confirms it or flags the disagreement
        agreement = 'agree' if agrees else 'disagree'
        if agrees:
            why = f"read {before} (image); {seen}; agrees"
        else:
            why = f"read {before} (image); {seen}; disagrees, the read stands"
            flags.append(f'roof material: image read says {before}, measured aerial colour says {pick["family"]}'
                         ' (one aerial source: the read stands)')
            record['unsure'].append(f'roof material {before} (image read) differs from the measured aerial '
                                    f'colour ({pick["family"]}): the read stands')
        record['fields']['roof_material'] = {**field, 'value': before, 'rests_on': 'image', 'flags': flags,
                                             'evidence': why, 'read': before, 'measured': pick['family'],
                                             'measured_rgb': list(mean), 'agreement': agreement}
        return
    flags.append('roof material rests on one aerial source (colour picks a family, not proof)')
    chosen = before if agrees else pick['family']
    if not agrees:
        record['patch'].get('evidence_reads', {}).pop('roof_colour_override', None)
    why = f"{seen}; " + ('kept ' + before if agrees else ('replaces ' + before if before else 'picked'))
    record['fields']['roof_material'] = {
        'value': chosen, 'rests_on': 'image (measured colour)', 'flags': flags, 'evidence': why,
        'read': None, 'measured': pick['family'], 'measured_rgb': list(mean),
        'agreement': 'agree' if agrees else 'no read: replaced'}
    record['patch']['roofs'] = {**roofs, 'material': chosen}


# default_reader adds the street-front step unless fascia=False; direct step lists stay explicit
STEPS = [roof_step, roof_colour_step]


def read_building(way_id, wall, *, loader, role_id, cache_dir=None, runner=None, steps=None,
                  cached_only=False) -> dict | None:
    """Read one building. A step that fails is reported as unsure and adds nothing.

    @param loader: ``way_id -> {'evidence', 'tags', 'front', 'cells'}`` (:func:`roof_read.load` shape)
    @param role_id: designer id from ``build_roles``
    @param cache_dir: directory for cached asks, or None for no cache
    @param cached_only: replay an earlier run's read from ``cache_dir``; nothing is asked or downloaded
    @returns: ``{way_id, status, fields, patch, unsure, asks, notes}``; None when ``cached_only`` and no
        stored roof answer matches the building's present evidence
    """
    if cached_only and not (cache_dir and any(Path(cache_dir).glob(f'{way_id}-roof-*.json'))):
        return None
    record = {'way_id': str(way_id), 'status': 'unread', 'fields': {},
              'patch': {'evidence_reads': {'street_photos': []}}, 'unsure': [],
              'asks': [], 'notes': ''}
    try:
        loaded = loader(str(way_id))
    except (SystemExit, Exception) as exc:  # noqa: BLE001 - one building's failure never stops the row
        record['unsure'].append(f'read unavailable ({str(exc)[:120]}): class default')
        return None if cached_only else record
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(cache_dir) if cache_dir else Path(tmp)
        work.mkdir(parents=True, exist_ok=True)
        ctx = Ctx(way_id, loaded, wall, role_id, Path(cache_dir) if cache_dir else None, runner, work, cached_only)
        for step in steps or STEPS:
            if ctx.is_house and step is FR.fascia_step:
                continue
            try:
                step(ctx, record)
            except Exception as exc:  # noqa: BLE001
                record['unsure'].append(f'{step.__name__} failed ({str(exc)[:120]}): class default')
        record['asks'] = ctx.asks
    if cached_only and not any(ask['key'] == 'roof' for ask in ctx.asks):
        return None
    return record


def cost(record: dict) -> dict:
    """Tokens, dollars and seconds the record's asks used this run (a cached ask costs none) and when asked."""
    spent = [a for a in record['asks'] if not a['cached']]
    return {
        'asks': len(record['asks']), 'cached': len(record['asks']) - len(spent),
        'tokens': sum(a['tokens'] or 0 for a in spent),
        'cost_usd': round(sum(a['cost_usd'] or 0 for a in spent), 4),
        'elapsed_s': round(sum(a['elapsed_s'] or 0 for a in spent), 1),
        'tokens_when_asked': sum(a['tokens'] or 0 for a in record['asks']),
    }


def summary_line(record: dict) -> str:
    """One dry-run line: the building, what was read and what it cost."""
    parts = [f"way {record['way_id']}: {record['status']}"]
    for key in ('storeys', 'roof_kind', 'roof_material', 'fascia_colour', 'door', 'shop_front'):
        field = record['fields'].get(key)
        if field:
            extra = ''
            if key == 'roof_material' and field.get('measured'):
                extra = (f"; measured {field['measured']} rgb={tuple(field['measured_rgb'])}, "
                         + (field['agreement'] if field.get('read') else 'no read'))
            parts.append(f"{key} {field['value']} ({field['rests_on']}{extra})")
    c = cost(record)
    if c['asks']:
        models = ', '.join(dict.fromkeys(f"{a['model']} {a['effort']}" for a in record['asks']))
        parts.append(f"{c['asks']} ask{'s' if c['asks'] > 1 else ''} {models}: "
                     + (f"cached ({c['tokens_when_asked']} tokens when asked)" if c['cached'] == c['asks']
                        else f"{c['tokens']} tokens, ${c['cost_usd']}, {c['elapsed_s']} s"
                             + (f" ({c['cached']} cached)" if c['cached'] else '')))
    else:
        parts.append('no ask')
    if record['unsure']:
        parts.append('unsure: ' + '; '.join(dict.fromkeys(record['unsure'])))
    return ' | '.join(parts)


def make_reader(*, loader, role_id, cache_dir=None, runner=None, steps=None):
    """A ``reader(row, streets) -> record`` for :func:`typology_spec.generate`.

    ``reader.cached(row, streets)`` is the earlier run's record, or None, and buys nothing.
    """
    def reader(row, _streets, cached_only=False):
        return read_building(row['way_id'], row['wall'], loader=loader, role_id=role_id,
                             cache_dir=cache_dir, runner=runner, steps=steps, cached_only=cached_only)
    reader.cached = lambda row, streets: reader(row, streets, cached_only=True)
    return reader


def default_reader(streets_buildings, *, role_id=None, cache_dir=None, fascia=True):
    """The world-reading reader the CLI uses: lidar and aerial from the active world, the configured designer.

    @param streets_buildings: ``(buildings, streets)`` already loaded, so the map is read once
    @param fascia: read street-level fronts by default; False is an explicit opt-out
    """
    if role_id is None:
        from build_roles import resolve_roles
        role_id = resolve_roles().designer
    if cache_dir is None:
        from script_env import ROOT
        cache_dir = Path(ROOT) / 'instance' / 'row-read-cache'
    return make_reader(loader=lambda way: RR.load(way, streets_buildings), role_id=role_id, cache_dir=cache_dir,
                       steps=[*STEPS, FR.fascia_step] if fascia else None)
