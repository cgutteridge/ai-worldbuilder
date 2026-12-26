"""Feature spec loading and validation. Schema: rules/feature-builds.md."""

from __future__ import annotations

from pathlib import Path
import json
import math

from cellmath import DIRS
from chimney import validate_chimney
from feature_dormer import validate_dormer
from fascia_band import validate_fascia_band
from roof_passage import validate_passages
import block_reference
import facade_plan as facade_plan_mod
import roof_cover
import sign_options as sign_options_mod


STOREY_H = 3


ROOF_KINDS = frozenset({'flat', 'pitched'})


EDGE_WHERE = frozenset({'outer', 'all'})


ZONE_FROM = frozenset({'lidar'})


ROOF_DETAIL_KINDS = frozenset({
    'plant_room', 'vent', 'louvred_vent', 'skylight', 'solar_panel', 'lift_overrun', 'chimney',
})


FACADE_DETAIL_KINDS = frozenset({
    'drainpipe', 'sign', 'awning_like', 'ledge', 'fascia_band',
})


# A dormer seats on the built roof like a roof kind but is its own recipe (feature_dormer, #580).
DORMER_DETAIL_KINDS = frozenset({'dormer'})


DETAIL_KINDS = ROOF_DETAIL_KINDS | FACADE_DETAIL_KINDS | DORMER_DETAIL_KINDS


def load_spec(path) -> dict:
    """Read and validate a feature build spec; fill defaults.

    @param path: spec JSON path
    @returns: spec dict
    @raises SystemExit: on missing/invalid keys
    """
    spec = json.loads(Path(path).read_text())
    covers = spec.get('covers')
    if (isinstance(covers, dict) and isinstance(spec.get('ways'), dict)
            and set(spec['ways'].values()) <= set(covers)):
        for k in ('storeys', 'roofs'):                  # only covers: no walled building to describe
            spec.setdefault(k, {})
        spec.setdefault('groups', [])
    for k in ('name', 'ways', 'storeys', 'roofs', 'groups'):
        if k not in spec:
            raise SystemExit(f'{path}: missing "{k}"')
    spec.setdefault('modifies', [])
    spec.setdefault('allow_run_split', '')
    if not isinstance(spec['allow_run_split'], str):
        raise SystemExit(f'{path}: allow_run_split must be a reason string')
    spec.setdefault('floor_min', None)
    spec.setdefault('step_max', 4)
    spec.setdefault('ledge_stair', False)
    spec.setdefault('keep_edits', False)
    spec.setdefault('door_frame', True)
    spec.setdefault('wall', 'bricks')
    spec.setdefault('floor', 'smooth_stone')
    spec.setdefault('facade_plan', {})
    spec.setdefault('details', {})
    spec.setdefault('signs', {})
    spec.setdefault('zones', {})
    spec.setdefault('exclude', {})
    spec.setdefault('volumes', {})
    if 'facades' in spec:
        raise SystemExit(f'{path}: "facades" was removed; use facade_plan[label].faces[face].glazing')
    if 'doors' in spec:
        raise SystemExit(
            f'{path}: "doors" was removed; place entrances on facade_plan '
            f'(lib/builds/facade_plan.py)'
        )
    labels = set(spec['ways'].values())
    from building_joins import validate as validate_building_pins
    try:
        if 'join_pins' in spec:
            spec['join_pins'] = validate_building_pins(
                spec['join_pins'], buildings=set(spec['ways']), conflicts=False)
        if 'building_join_pins' in spec:
            spec['building_join_pins'] = validate_building_pins(
                spec['building_join_pins'], neighbour=spec['name'])
        alone = spec.get('build_alone')
        if alone is not None and (not isinstance(alone, str) or not alone.strip()):
            raise ValueError('build_alone needs a reason')
    except ValueError as exc:
        raise SystemExit(f'{path}: {exc}') from exc
    if 'parts' in spec and (not isinstance(spec['parts'], list)
                            or any(not isinstance(p, dict) for p in spec['parts'])):
        raise SystemExit(f'{path}: parts must be a list of named rear-extension objects')
    from build_evidence import validate_reads
    validate_reads(spec, path)
    from lidar_notes import validate_notes
    try:
        validate_notes(spec, path)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    from roof_parts import validate as validate_roof_parts
    validate_roof_parts(spec, path)
    for lab, n in spec['storeys'].items():
        if lab not in labels:
            raise SystemExit(f'{path}: storeys label {lab} has no way')
        if not isinstance(n, int) or n < 1:
            raise SystemExit(f'{path}: storeys[{lab}] must be int >= 1')
    for lab, roof in spec['roofs'].items():
        if lab not in labels:
            raise SystemExit(f'{path}: roofs label {lab} has no way')
        if not isinstance(roof, dict) or roof.get('kind') not in ROOF_KINDS or not roof.get('material'):
            raise SystemExit(f'{path}: roofs[{lab}] needs {{kind: flat|pitched, material: ...}}')
        _validate_roof_edge(path, lab, roof)
        _validate_flat_tol(path, lab, roof)
        _validate_zone_materials(path, lab, roof)
        _validate_pv_arrays(path, lab, roof)
    for g in spec['groups']:
        if g['front'] not in DIRS or g.get('mode', 'each') not in ('each', 'group'):
            raise SystemExit(f'{path}: bad group {g}')
        g.setdefault('mode', 'each')
        for no in g['nos']:
            if no not in labels or no not in spec['storeys'] or no not in spec['roofs']:
                raise SystemExit(f'{path}: label {no} needs a way, storeys and roof')
    roof_cover.validate(path, spec)
    _validate_facade_plan(path, spec, labels)
    _validate_details(path, spec, labels)
    _validate_signs(path, spec, labels)
    _validate_zones(path, spec, labels)
    _validate_roof_stairs(path, spec)
    _validate_roof_frame(path, spec)
    _validate_roof_finish(path, spec)
    _validate_exclude(path, spec, labels)
    validate_passages(path, spec, labels)
    _validate_volumes(path, spec, labels)
    _validate_material_regions(path, spec)
    return spec


def _validate_signs(path, spec: dict, labels: set) -> None:
    """Validate optional per-label sign wood, fascia and text colour.

    @param path: spec path (for error text)
    @param spec: feature spec being loaded
    @param labels: known way labels
    @raises SystemExit: on invalid signs entries
    """
    signs = spec.get('signs') or {}
    if not isinstance(signs, dict):
        raise SystemExit(f'{path}: signs must be an object')
    for lab, row in signs.items():
        if lab not in labels:
            raise SystemExit(f'{path}: signs label {lab} has no way')
        try:
            sign_options_mod.validate_sign_row(
                row, context=f'{path}: signs[{lab}]', strict_keys=True,
            )
        except ValueError as exc:
            raise SystemExit(str(exc)) from exc


def _validate_facade_plan(path, spec: dict, labels: set) -> None:
    """Validate optional ``facade_plan`` via ``lib/builds/facade_plan.py``.

    @param path: spec path (for error text)
    @param spec: feature spec being loaded
    @param labels: labels declared in ``ways``
    @raises SystemExit: on invalid facade_plan
    """
    try:
        facade_plan_mod.validate_facade_plan(
            spec.get('facade_plan') or {},
            labels=labels,
            storeys=spec.get('storeys') or {},
            portal_ids=None,
            path=f'{path}: facade_plan',
        )
    except facade_plan_mod.FacadePlanError as exc:
        raise SystemExit(str(exc)) from exc
    for label, body in (spec.get('facade_plan') or {}).items():
        for row in body.get('entrances', []):
            way = (row.get('awning_like') or {}).get('way')
            if way is not None and spec['ways'].get(way) != label:
                raise SystemExit(f'{path}: entrance cover way {way} must be listed in ways under {label}')


def _validate_flat_tol(path, lab: str, roof: dict) -> None:
    """Validate optional ``roofs[label].flat_tol_m`` (absent = ``FLAT_TOL_M`` default).

    @param path: spec path (for error text)
    @param lab: roof label
    @param roof: roofs[lab] dict
    @raises SystemExit: when not a finite number in [0, 3], or set on a flat roof
    """
    if 'flat_tol_m' not in roof:
        return
    tol = roof['flat_tol_m']
    if roof.get('kind') != 'pitched':
        raise SystemExit(f'{path}: roofs[{lab}].flat_tol_m only applies to pitched roofs')
    if (isinstance(tol, bool) or not isinstance(tol, (int, float))
            or not math.isfinite(tol) or not 0 <= tol <= 3):
        raise SystemExit(f'{path}: roofs[{lab}].flat_tol_m must be a finite number of metres in [0, 3]')


def _validate_roof_stairs(path, spec: dict) -> None:
    """Validate optional ``roofs[label].stairs`` (absent = the heightfield's own stairs).

    ``"slope"`` keeps stairs only on the roof rim or on a real fitted slope (#434). It reads the
    zone volumes, so it needs a pitched roof with ``zones[label]``. ``"fit"`` designs the roof as a
    half-block-cell volume and fits stairs, slabs and blocks to it (#472, ``feature_roof_fit``); it
    works with or without zones but not with ``frame: "plot"`` (another hip design).

    @param path: spec path (for error text)
    @param spec: feature spec being loaded (zones already validated)
    @raises SystemExit: on an unknown value, a flat roof, ``slope`` without zones or ``fit`` with a frame
    """
    for lab, roof in spec['roofs'].items():
        if 'stairs' not in roof:
            continue
        if roof['stairs'] not in ('slope', 'fit'):
            raise SystemExit(f'{path}: roofs[{lab}].stairs must be "slope" or "fit" when given')
        if roof.get('kind') != 'pitched':
            raise SystemExit(f'{path}: roofs[{lab}].stairs only applies to pitched roofs')
        if roof['stairs'] == 'slope' and lab not in (spec.get('zones') or {}):
            raise SystemExit(f'{path}: roofs[{lab}].stairs "slope" needs zones[{lab}] (it reads the roof volumes)')
        if roof['stairs'] == 'fit' and 'frame' in roof:
            raise SystemExit(f'{path}: roofs[{lab}].stairs "fit" designs its own hip; drop frame "plot"')


def _validate_roof_frame(path, spec: dict) -> None:
    """Validate optional ``roofs[label].frame`` (absent = the grid hip from the outline).

    ``"plot"`` designs an unzoned pitched roof as a hip on the footprint's own fitted rectangle (#463).

    @param path: spec path (for error text)
    @param spec: feature spec being loaded (zones already validated)
    @raises SystemExit: on an unknown value, a flat roof or a zoned label
    """
    for lab, roof in spec['roofs'].items():
        if 'frame' not in roof:
            continue
        if roof['frame'] != 'plot':
            raise SystemExit(f'{path}: roofs[{lab}].frame must be "plot" when given')
        if roof.get('kind') != 'pitched':
            raise SystemExit(f'{path}: roofs[{lab}].frame only applies to pitched roofs')
        if lab in (spec.get('zones') or {}):
            raise SystemExit(f'{path}: roofs[{lab}].frame "plot" is for roofs without zones[{lab}] '
                             '(a zoned roof follows its lidar)')


def _validate_roof_finish(path, spec: dict) -> None:
    """Validate optional ``roofs[label].finish`` (absent = the deck is the roof material).

    ``"carpet"`` (colour from each roof material's catalogue ``carpet``) or ``"<dye>_carpet"``
    lays a carpet over flat deck columns, whose deck row becomes the wall top course (#455).
    Flat roofs only: a pitched roof needs ``zones[label]``, and only its flat columns take it.
    An unzoned flat roof needs a full-block material (its slab deck would rise half a block).

    @param path: spec path (for error text)
    @param spec: feature spec being loaded (zones already validated)
    @raises SystemExit: on a bad value, a material with no carpet colour, or an unzoned pitched roof
    """
    from roof_material import carpet_block, family_variants

    for lab, roof in spec['roofs'].items():
        if 'finish' not in roof:
            continue
        finish = roof['finish']
        if not isinstance(finish, str):
            raise SystemExit(f'{path}: roofs[{lab}].finish must be "carpet" or "<dye>_carpet"')
        zoned = lab in (spec.get('zones') or {})
        if roof['kind'] == 'flat' and not zoned and 'slab' in family_variants(str(roof['material'])):
            raise SystemExit(
                f'{path}: roofs[{lab}].finish: carpet on an unzoned slab-deck flat roof would raise it '
                f'half a block; zone the roof or use a full-block roof material'
            )
        if roof['kind'] == 'pitched' and not zoned:
            raise SystemExit(
                f'{path}: roofs[{lab}].finish needs a flat roof; a pitched roof takes it only with '
                f'zones[{lab}], on its flat columns'
            )
        materials = [roof['material'], *(roof.get('zone_materials') or {}).values(),
                     *(row.get('material') for row in roof.get('material_regions') or ()
                       if isinstance(row, dict))]
        for material in materials:
            try:
                carpet_block(str(material), finish)
            except ValueError as exc:
                raise SystemExit(f'{path}: roofs[{lab}].finish: {exc}') from None


def _validate_roof_edge(path, lab: str, roof: dict) -> None:
    """Validate optional ``roofs[label].edge`` (absent = no edging).

    When present must be ``{block: <mat>, where: outer|all}``. ``outer`` skips
    zone steps; ``all`` edges every step including zone drops.

    @param path: spec path (for error text)
    @param lab: roof label
    @param roof: roofs[lab] dict
    @raises SystemExit: on invalid edge entries
    """
    edge = roof.get('edge')
    if edge is None:
        return
    if not isinstance(edge, dict):
        raise SystemExit(f'{path}: roofs[{lab}].edge must be an object')
    block = edge.get('block')
    where = edge.get('where')
    if not isinstance(block, str) or not block.strip():
        raise SystemExit(f'{path}: roofs[{lab}].edge.block must be a non-empty material name')
    if where not in EDGE_WHERE:
        raise SystemExit(
            f'{path}: roofs[{lab}].edge.where must be one of {sorted(EDGE_WHERE)}')


def _validate_zone_materials(path, lab: str, roof: dict) -> None:
    """Validate optional ``roofs[label].zone_materials`` (per-plateau mat override).

    Keys are plateau levels (metres AOD, int or numeric string); values are
    non-empty material names. Absent = every zone uses ``roofs[label].material``.

    @param path: spec path (for error text)
    @param lab: roof label
    @param roof: roofs[lab] dict
    @raises SystemExit: on invalid zone_materials entries
    """
    zm = roof.get('zone_materials')
    if zm is None:
        return
    if not isinstance(zm, dict):
        raise SystemExit(f'{path}: roofs[{lab}].zone_materials must be an object')
    for key, mat in zm.items():
        try:
            float(key)
        except (TypeError, ValueError):
            raise SystemExit(
                f'{path}: roofs[{lab}].zone_materials key {key!r} must be a plateau level'
            ) from None
        if not isinstance(mat, str) or not mat.strip():
            raise SystemExit(
                f'{path}: roofs[{lab}].zone_materials[{key!r}] must be a non-empty material name'
            )


PV_ARRAY_KEYS = frozenset({'box', 'rows', 'pitch', 'source'})


def _validate_pv_arrays(path, lab: str, roof: dict) -> None:
    """Validate optional flat-roof ``pv_arrays`` rows; fill the default pitch.

    @param path: spec path (for error text)
    @param lab: roof label
    @param roof: roofs[lab] dict (rows gain ``pitch`` 2 when absent)
    @raises SystemExit: on a malformed row or a non-flat roof
    """
    if 'pv_arrays' not in roof:
        return
    rows = roof['pv_arrays']
    context = f'{path}: roofs[{lab}].pv_arrays'
    if not isinstance(rows, list):
        raise SystemExit(f'{context} must be a list')
    if rows and roof.get('kind') != 'flat':
        raise SystemExit(f'{context} needs a flat roof')
    for i, row in enumerate(rows):
        pref = f'{context}[{i}]'
        if not isinstance(row, dict):
            raise SystemExit(f'{pref} must be an object')
        unknown = sorted(set(row) - PV_ARRAY_KEYS)
        if unknown:
            raise SystemExit(f'{pref} unknown keys {unknown}')
        box = row.get('box')
        if (not isinstance(box, list) or len(box) != 4
                or not all(isinstance(v, int) and not isinstance(v, bool) for v in box)
                or box[0] > box[2] or box[1] > box[3]):
            raise SystemExit(f'{pref} box must be [x0, z0, x1, z1] ints with x0 <= x1, z0 <= z1')
        if row.get('rows') not in ('x', 'z'):
            raise SystemExit(f'{pref} rows must be "x" or "z"')
        pitch = row.setdefault('pitch', 2)
        if not isinstance(pitch, int) or isinstance(pitch, bool) or pitch < 1:
            raise SystemExit(f'{pref} pitch must be an int >= 1')
        source = row.get('source')
        if not isinstance(source, str) or not source.strip():
            raise SystemExit(f'{pref} source must be a non-empty string')


def _validate_material_regions(path, spec: dict) -> None:
    """Validate explicit pitched-roof membership; raster checks need the footprint.

    @param path: spec path used in diagnostics
    @param spec: validated roof and lidar-zone configuration
    @raises SystemExit: on malformed region, polygon or unknown plateau
    """
    for lab, roof in spec['roofs'].items():
        if 'material_regions' not in roof:
            continue
        rows = roof['material_regions']
        context = f'{path}: roofs[{lab}].material_regions'
        if not isinstance(rows, list):
            raise SystemExit(f'{context} must be a list')
        if roof['kind'] != 'pitched' or lab not in spec['zones']:
            raise SystemExit(f'{context} requires a pitched roof with zones')
        configured = spec['zones'][lab]['levels']
        for i, row in enumerate(rows):
            prefix = f'{context}[{i}]'
            if not isinstance(row, dict) or not {'level', 'polygon'} <= set(row) <= {'level', 'polygon', 'material'}:
                raise SystemExit(f'{prefix} needs {{level, polygon}} and optionally material')
            if 'material' in row and (not isinstance(row['material'], str) or not row['material'].strip()):
                raise SystemExit(f'{prefix}.material must be a non-empty material name')
            level = row['level']
            if isinstance(level, bool) or not isinstance(level, (int, float)) or not math.isfinite(level):
                raise SystemExit(f'{prefix}.level must be a finite plateau number')
            if configured != 'auto' and level not in configured:
                raise SystemExit(f'{prefix}: unknown plateau {level}')
            polygon = row['polygon']
            if not isinstance(polygon, list) or len(polygon) < 3:
                raise SystemExit(f'{prefix}.polygon needs at least three vertices')
            for point in polygon:
                if (not isinstance(point, list) or len(point) != 2
                        or any(isinstance(v, bool) or not isinstance(v, (int, float))
                               or not math.isfinite(v) for v in point)):
                    raise SystemExit(f'{prefix}.polygon vertices must be finite [x, z] numbers')
            if len({tuple(p) for p in polygon}) < 3:
                raise SystemExit(f'{prefix}.polygon needs three distinct vertices')


def _validate_zones(path, spec: dict, labels: set) -> None:
    """Validate optional per-label lidar roof-zone config.

    @param path: spec path (for error text)
    @param spec: feature spec being loaded
    @param labels: known way labels
    @raises SystemExit: on invalid zone entries
    """
    zones = spec.get('zones') or {}
    if not isinstance(zones, dict):
        raise SystemExit(f'{path}: zones must be an object')
    for lab, row in zones.items():
        if lab not in labels:
            raise SystemExit(f'{path}: zones label {lab} has no way')
        if not isinstance(row, dict):
            raise SystemExit(f'{path}: zones[{lab}] must be an object')
        if row.get('from') not in ZONE_FROM:
            raise SystemExit(f'{path}: zones[{lab}].from must be one of {sorted(ZONE_FROM)}')
        levels = row.get('levels')
        if levels != 'auto':
            if not isinstance(levels, list) or not levels:
                raise SystemExit(f'{path}: zones[{lab}].levels must be a non-empty list or \"auto\"')
            for lv in levels:
                if not isinstance(lv, (int, float)):
                    raise SystemExit(f'{path}: zones[{lab}].levels entries must be numbers')
        bucket = row.get('bucket', 4)
        if not isinstance(bucket, int) or bucket < 1:
            raise SystemExit(f'{path}: zones[{lab}].bucket must be int >= 1')
        row.setdefault('bucket', 4)
        axis = row.get('axis_deg', 'auto')
        if axis != 'auto' and not isinstance(axis, (int, float)):
            raise SystemExit(f'{path}: zones[{lab}].axis_deg must be \"auto\" or a number')
        row.setdefault('axis_deg', 'auto')
        _validate_zone_regions(path, lab, row.get('regions'))
        surface = row.get('surface')
        if surface not in (None, 'fit'):
            raise SystemExit(f'{path}: zones[{lab}].surface must be "fit" when given')
        roof = spec['roofs'].get(lab) or {}
        if surface == 'fit' and roof.get('kind') != 'pitched':
            raise SystemExit(f'{path}: zones[{lab}].surface "fit" needs roofs[{lab}].kind pitched')
        _validate_sloped_ends(path, lab, row, roof)
        if roof.get('kind') not in ROOF_KINDS:
            raise SystemExit(
                f'{path}: zones[{lab}] needs roofs[{lab}].kind flat|pitched '
                f'(got {roof.get("kind")!r})'
            )


def _validate_sloped_ends(path, lab: str, row: dict, roof: dict) -> None:
    """Validate explicit fitted-region end caps before any build work."""
    if 'sloped_ends' not in row:
        return
    context = f'{path}: zones[{lab}].sloped_ends'
    ends = row['sloped_ends']
    if (row.get('surface') != 'fit' or not row.get('regions')
            or roof.get('stairs') != 'fit'):
        raise SystemExit(f'{context} needs regions, surface "fit" and stairs "fit"')
    if not isinstance(ends, list) or not ends:
        raise SystemExit(f'{context} must be a non-empty list')
    for i, end in enumerate(ends):
        prefix = f'{context}[{i}]'
        if not isinstance(end, dict) or set(end) != {'regions', 'edge', 'level', 'pitch'}:
            raise SystemExit(f'{prefix} needs regions, edge, level and pitch')
        ids = end['regions']
        if (not isinstance(ids, list) or not ids
                or any(type(n) is not int or not 0 <= n < len(row['regions']) for n in ids)
                or len(set(ids)) != len(ids)):
            raise SystemExit(f'{prefix}.regions needs distinct valid region indices')
        edge = end['edge']
        if (not isinstance(edge, list) or len(edge) != 2
                or any(not isinstance(p, list) or len(p) != 2
                       or any(type(v) not in (int, float) or not math.isfinite(v) for v in p)
                       for p in edge) or edge[0] == edge[1]):
            raise SystemExit(f'{prefix}.edge needs two distinct finite [x, z] points')
        for key in ('level', 'pitch'):
            value = end[key]
            if (type(value) not in (int, float) or not math.isfinite(value)
                    or (key == 'pitch' and value <= 0)):
                raise SystemExit(f'{prefix}.{key} must be finite' + (' and positive' if key == 'pitch' else ''))


def _validate_zone_regions(path, lab: str, regions) -> None:
    """Validate optional aerial-drawn zone polygons: ``zones[label].regions``.

    Each region is a polygon ``[[x, z], ...]`` in MC block coordinates. The image says
    where a roof zone is; lidar still sets its level.

    @param path: spec path (for error text)
    @param lab: way label
    @param regions: the ``regions`` value, or None when absent
    @raises SystemExit: on a malformed polygon
    """
    if regions is None:
        return
    context = f'{path}: zones[{lab}].regions'
    if not isinstance(regions, list) or not regions:
        raise SystemExit(f'{context} must be a non-empty list of polygons')
    for i, polygon in enumerate(regions):
        _validate_polygon(f'{context}[{i}]', polygon)


def _validate_polygon(context: str, polygon) -> None:
    """Refuse a polygon that is not three or more distinct finite ``[x, z]`` vertices.

    @param context: error-text prefix naming the polygon
    @param polygon: the value to check
    @raises SystemExit: on a malformed polygon
    """
    if not isinstance(polygon, list) or len(polygon) < 3:
        raise SystemExit(f'{context} needs at least three vertices')
    for point in polygon:
        ok = (isinstance(point, list) and len(point) == 2
              and all(isinstance(v, (int, float)) and not isinstance(v, bool)
                      and math.isfinite(v) for v in point))
        if not ok:
            raise SystemExit(f'{context} vertices must be finite [x, z] numbers')
    if len({tuple(p) for p in polygon}) < 3:
        raise SystemExit(f'{context} needs three distinct vertices')


VOLUME_KEYS = frozenset({'polygon', 'kind', 'storeys', 'material', 'mass_m', 'source'})


def _validate_volumes(path, spec: dict, labels: set) -> None:
    """Validate optional masses outside the map way: ``volumes[label]`` (#456).

    Each entry is ``{polygon: [[x, z], ...], kind: flat|pitched, storeys: int >= 1,
    material?: str, mass_m?: number > 0, source?: str}``.

    @param path: spec path (for error text)
    @param spec: feature spec being loaded
    @param labels: labels declared in ``ways``
    @raises SystemExit: on a malformed entry
    """
    volumes = spec.get('volumes') or {}
    if not isinstance(volumes, dict):
        raise SystemExit(f'{path}: volumes must be an object')
    for lab, rows in volumes.items():
        if lab not in labels or lab not in spec['roofs']:
            raise SystemExit(f'{path}: volumes label {lab} has no way')
        if not isinstance(rows, list) or not rows:
            raise SystemExit(f'{path}: volumes[{lab}] must be a non-empty list')
        for i, row in enumerate(rows):
            context = f'{path}: volumes[{lab}][{i}]'
            if not isinstance(row, dict):
                raise SystemExit(f'{context} must be an object')
            extra = set(row) - VOLUME_KEYS
            if extra:
                raise SystemExit(f'{context}: unknown keys {sorted(extra)}')
            _validate_polygon(f'{context}.polygon', row.get('polygon'))
            if row.get('kind') not in ROOF_KINDS:
                raise SystemExit(f'{context}.kind must be flat or pitched')
            storeys = row.get('storeys')
            if not isinstance(storeys, int) or isinstance(storeys, bool) or storeys < 1:
                raise SystemExit(f'{context}.storeys must be int >= 1')
            if 'material' in row and (not isinstance(row['material'], str) or not row['material']):
                raise SystemExit(f'{context}.material must be a block name')
            mass = row.get('mass_m', 1)
            if not isinstance(mass, (int, float)) or isinstance(mass, bool) or not math.isfinite(mass) or mass <= 0:
                raise SystemExit(f'{context}.mass_m must be a number > 0')


def _validate_exclude(path, spec: dict, labels: set) -> None:
    """Validate optional per-label footprint exclusion boxes.

    @param path: spec path (for error text)
    @param spec: feature spec being loaded
    @param labels: labels declared in ``ways``
    @raises SystemExit: on invalid boxes
    """
    exclude = spec.get('exclude') or {}
    if not isinstance(exclude, dict):
        raise SystemExit(f'{path}: exclude must be an object')
    for lab, boxes in exclude.items():
        if lab not in labels:
            raise SystemExit(f'{path}: exclude label {lab} has no way')
        if not isinstance(boxes, list):
            raise SystemExit(f'{path}: exclude[{lab}] must be a list of [x0, z0, x1, z1]')
        for box in boxes:
            ok = (isinstance(box, list) and len(box) == 4
                  and all(isinstance(v, int) and not isinstance(v, bool) for v in box)
                  and box[0] <= box[2] and box[1] <= box[3])
            if not ok:
                raise SystemExit(f'{path}: exclude[{lab}] box {box} must be [x0, z0, x1, z1] ints, min <= max')


def _validate_details(path, spec: dict, labels: set) -> None:
    """Validate optional per-label roof/facade detail (greeblie) rows.

    Each row needs ``kind``, ``at`` ``[x,y,z]``, ``size`` ``[sx,sy,sz]`` (>=1),
    and a non-empty ``source``. Facade kinds also need ``face`` in N/S/E/W.

    @param path: spec path (for error text)
    @param spec: feature spec being loaded
    @param labels: known way labels
    @raises SystemExit: on invalid details structure
    """
    details = spec.get('details') or {}
    if not isinstance(details, dict):
        raise SystemExit(f'{path}: details must be an object')
    for lab, rows in details.items():
        if lab not in labels:
            raise SystemExit(f'{path}: details label {lab} has no way')
        if not isinstance(rows, list):
            raise SystemExit(f'{path}: details[{lab}] must be a list')
        for i, row in enumerate(rows):
            pref = f'{path}: details[{lab}][{i}]'
            if not isinstance(row, dict):
                raise SystemExit(f'{pref} must be an object')
            kind = row.get('kind')
            if kind == 'canopy':
                raise SystemExit(
                    f'{pref} kind \'canopy\' is renamed to \'awning_like\' '
                    f'(allowed: {sorted(DETAIL_KINDS)})'
                )
            if kind not in DETAIL_KINDS:
                raise SystemExit(
                    f'{pref} kind must be one of {sorted(DETAIL_KINDS)}')
            at = row.get('at')
            if (
                not isinstance(at, (list, tuple)) or len(at) != 3
                or not all(isinstance(v, int) and not isinstance(v, bool) for v in at)
            ):
                raise SystemExit(f'{pref} at must be [x, y, z] ints')
            if kind == 'chimney':
                validate_chimney(row, pref)
            size = row.get('size')
            if (
                not isinstance(size, (list, tuple)) or len(size) != 3
                or not all(isinstance(v, int) and not isinstance(v, bool) and v >= 1 for v in size)
            ):
                raise SystemExit(f'{pref} size must be [sx, sy, sz] ints >= 1')
            source = row.get('source')
            if not isinstance(source, str) or not source.strip():
                raise SystemExit(f'{pref} source must be a non-empty string')
            if kind in FACADE_DETAIL_KINDS:
                face = row.get('face')
                if face not in DIRS:
                    raise SystemExit(f'{pref} face must be one of N/S/E/W')
            if kind == 'awning_like':
                if 'material' in row and (not isinstance(row['material'], str)
                                          or not block_reference.known_block(row['material'])):
                    raise SystemExit(f'{pref} material must be a known block id')
                if type(row.get('depth', 1)) is not int or row.get('depth', 1) < 1:
                    raise SystemExit(f'{pref} depth must be an integer >= 1')
                if 'path' in row:
                    points = row['path']
                    if (not isinstance(points, list) or not points
                            or any(not isinstance(p, (list, tuple)) or len(p) != 2
                                   or any(type(v) is not int for v in p) for p in points)):
                        raise SystemExit(f'{pref} path must be a non-empty list of [x, z] ints')
                    if any(max(abs(a[0] - b[0]), abs(a[1] - b[1])) > 1
                           for a, b in zip(points, points[1:])):
                        raise SystemExit(f'{pref} path must follow adjacent wall columns')
            if kind == 'fascia_band':
                validate_fascia_band(row, pref)
            if kind == 'dormer':
                validate_dormer(row, pref)
            if kind in ('sign', 'fascia_band'):
                try:
                    sign_options_mod.validate_sign_row(
                        {k: row[k] for k in ('wood', 'fascia_colour', 'text_colour')
                         if k in row},
                        context=pref,
                    )
                except ValueError as exc:
                    raise SystemExit(str(exc)) from exc
