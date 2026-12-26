"""Compact spec key reference for house, feature and facade-plan specs (#685).

One line per key, printed by ``scripts/site_spec.py schema``. Enumerations come from the
validating modules, so they cannot drift. The full behaviour stays in ``rules/``.
"""
from __future__ import annotations

import facade_plan
import feature_spec
import provenance
from fascia_band import COURSES
from roof_parts import ROOF_RULES_VERSION


def _words(values) -> str:
    return '|'.join(sorted(values))


_SHARED = {
    'name': 'plan / journal name (required)',
    'ways': '{"<osm way id>": label} footprints; labels key most tables below',
    'groups': '[{nos: [labels], mode: each|group, front: N|S|E|W}] (required)',
    'modifies': '[earlier build names this plan may overwrite]',
    'notes': 'provenance text, never read by code',
    'floor_min': 'int world Y or null; raises a low floor',
    'step_max': 'int, door stoop reach (default 4)',
    'ledge_stair': 'bool, rising stair at a 1-block ledge (default false)',
    'door_frame': 'bool (default true)',
    'keep_edits': 'bool, keep stoop/step cells over earlier builds (default false)',
    'evidence_reads': '{label: {street_photos: [ids], front_aerial: id, front_street: {face, evidence_ids},'
                      ' roof_colour: {source: image|class default|district default, family},'
                      ' roof_colour_override: {measured, image, reason}, roof_samples}}',
    'lidar_heights': '{label: {datum: above_ground|raw_dsm, eave_m, ridge_m, method, columns,'
                     ' raw_dsm_m, dtm_m, dtm_range_m, y_offset}}',
    'parts': '[rear_extension {name, parent, kind, polygon, wall_height, roof, connection,'
             ' evidence, unresolved}]',
    'covers': '{label: {material, height?: >=3 (default 3), post?: block|"none" (default wall)}} open roof over'
              ' building=roof ways listed under label; no storeys, roofs or group for it. A feature spec'
              ' of covers only (name, ways, covers) is a free-standing canopy',
}

HOUSE = {
    **_SHARED,
    'footprints': '{"<register ref>": {label, rings: [[[x,z]...]]}} instead of or with ways',
    'roofs': '{label: "<material>"} (required); a feature-style object is refused',
    'roof_pitch': '{label: rise per run 0..1} (default 0.5; above 0.5 is pitched)',
    'roof_fit': '{label: columns|octant}; octant needs pitch > 0.5 and mode each',
    'body': '{label: {storeys, front_depth, dormers 0-3, bay, bay_storey}}',
    'walls': '{label: "<plain solid block>"} per-house wall material (default bricks); house_build.WALL_BLOCKS',
    'gables': '{label: [{at: left|centre|right, width: 3..15}]} front gables; pitched columns roof only',
    'chimneys': '{label: per_house|per_pair|party_walls|none|[{at: [x,z]}]}',
}

FEATURE = {
    **_SHARED,
    'storeys': '{label: int >= 1}, 3 blocks each (required)',
    'roofs': '{label: {kind, material, ...}} (required); see `schema feature roofs`',
    'wall': 'wall material (default bricks)',
    'floor': 'floor material (default smooth_stone)',
    'facade_plan': '{label: {faces, entrances}}; see `schema facade`',
    'signs': '{label: shopfront options}; see `schema facade signs`',
    'details': '{label: [greeblie rows]}; see `schema facade details`',
    'zones': '{label: {from: lidar, levels: [m AOD]|"auto", bucket: 4, axis_deg: "auto"|deg,'
             ' regions?: [polygons], surface?: "fit", sloped_ends?: [{regions, edge, level, pitch}]}}',
    'exclude': '{label: [[x0,z0,x1,z1]...]} boxes cut from the map footprint',
    'passages': '{label: [{box, height, source, floor?}]} through-passages under the roof',
    'volumes': '{label: [{polygon, kind: flat|pitched, storeys, material?, mass_m?, source?}]}',
    'roof_parts': '[{part, sources: [ids], builds | gap}]',
    'roof_rules': f'roof-rule version checked against (current {ROOF_RULES_VERSION})',
    'allow_run_split': 'reason string for leaving an attached run partly unplanned',
    'join_pins': '[{neighbour, building, kind: floor|door, level, columns: [[x,z]]}]',
    'building_join_pins': 'same rows; neighbour = this spec name',
    'build_alone': 'reason string for ignoring join pins',
}

SUBKEYS = {
    ('feature', 'roofs'): {
        'kind': _words(feature_spec.ROOF_KINDS) + ' (required)',
        'material': 'roof material (required); pitched needs a slab+stairs+block family',
        'edge': f'{{block, where: {_words(feature_spec.EDGE_WHERE)}}} parapet',
        'flat_tol_m': 'pitched only, 0..3; rise below this stays flat (default 1.5)',
        'stairs': 'slope (needs zones) | fit; pitched only',
        'frame': '"plot": unzoned pitched hip on the fitted rectangle',
        'finish': '"carpet" | "<dye>_carpet" on flat deck columns',
        'zone_materials': '{"<level m AOD>": material}',
        'material_regions': '[{level, polygon, material?}]; pitched with zones',
        'pv_arrays': '[{box: [x0,z0,x1,z1], rows: x|z, pitch?: 2, source}]; flat only',
    },
}

FACADE = {
    'facade_plan': '{label: {faces: {N|S|E|W: {glazing: [rows]}}, entrances: [rows]}}',
    'glazing': f'{{storey: 1..n, glazed_h: 1..{facade_plan.STOREY_H}, pier: >=0, wall?, rhythm?: W/B/_,'
               ' corner_glazing?: [{at, provenance}]}',
    'entrances': '{id, face: N|S|E|W, leaves: 1|2, block: "*_door", provenance, portal_id?, at?: [x,z],'
                 ' steps?, floor_offset?, cell?, cells?, awning_like?};'
                 ' face/leaves/block optional when unresolved',
    'awning_like': f'{{kind: {_words(facade_plan.AWNING_LIKE_KINDS)}, depth?, height?: >=3, width?: >=1,'
                   ' way?: "<roof way id listed in ways>"}',
    'provenance': f'{{source: {"|".join(provenance.SOURCES)}, confidence: {"|".join(provenance.CONFIDENCES)},'
                  ' evidence_ids: [], unresolved_reason: ""}',
    'signs': '{label: {wood?, fascia_colour?, text_colour?, door?, shopfront?, base_rows?: 0-2,'
             ' glass_rows?: 1-3, fascia_rows?: 0-2, pier_every?: 2-12, pier_width?: 1-2}}',
    'details': f'{{label: [{{kind, at: [x,y,z], size: [sx,sy,sz], source, face? (facade kinds)}}]}};'
               f' roof: {_words(feature_spec.ROOF_DETAIL_KINDS)}; facade:'
               f' {_words(feature_spec.FACADE_DETAIL_KINDS)}; also dormer',
    'dormer': 'details row: face, at, size (width odd >=3, wall >=2, depth >=2), material?, roof?,'
              ' window?, window_width?',
    'chimney': 'details row: base_diameter, top_diameter, height, shape?: round|square, material?, rim?,'
               ' band?: {offset, block}; size derived',
    'fascia_band': f'details row: course?: {_words(COURSES)}, course_side?: bottom|top, material?,'
                   ' path?: [[x,z]], fascia_colour?',
    'awning_detail': 'details row kind awning_like: material?, depth?, path?: [[x,z]]',
}

KINDS = {'house': HOUSE, 'feature': FEATURE, 'facade': FACADE}
RULES = {
    'house': 'rules/house-builds.md (scripts/house_build.py)',
    'feature': 'rules/feature-builds.md and rules/feature-*.md (scripts/feature_build.py)',
    'facade': 'rules/feature-builds.md "Spec keys", rules/feature-details.md, rules/feature-signs.md',
}


def render(kind: str | None = None, key: str | None = None) -> list[str]:
    """Reference lines for a spec kind, or one key of it.

    @param kind: ``house``, ``feature``, ``facade`` or None for the index
    @param key: optional key; a key with sub-keys lists them too
    @returns: printable lines
    @raises SystemExit: on an unknown kind or key
    """
    if kind is None:
        return [f'{name}: {", ".join(rows)}' for name, rows in KINDS.items()]
    if kind not in KINDS:
        raise SystemExit(f'unknown spec kind {kind!r}; one of {", ".join(KINDS)}')
    rows = KINDS[kind]
    if key is None:
        return [*(f'{k}: {text}' for k, text in rows.items()), f'full rules: {RULES[kind]}']
    if key not in rows:
        raise SystemExit(f'{kind} has no key {key!r}; keys: {", ".join(rows)}')
    return [f'{key}: {rows[key]}',
            *(f'  {key}.<label>.{k}: {text}' for k, text in SUBKEYS.get((kind, key), {}).items())]
