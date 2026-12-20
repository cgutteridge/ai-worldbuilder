"""Registry rules shared by typed feature proposals, specs and evidence checks.

Member paths name owned ways. Station tracks remain railway-owned; station node
refs remain evidence, not claims on buildable ways.
"""
from __future__ import annotations

from importlib import import_module

# A single rule supplies canonical identity, validation, owned refs and input needs.
FEATURE_KINDS = {
    'railway': {'module': 'railway_feature', 'members': (), 'combined': False},
    'structure': {'module': 'structure_feature', 'members': ('members.structure',), 'combined': True},
    'station': {'module': 'station_feature', 'proposals': 'station_proposals',
                'members': ('platforms', 'buildings', 'structures.structure'),
                'delegated': {'structures': 'bridge', 'buildings': None}, 'combined': True},
}
MAP_LIDAR = frozenset({'map', 'lidar'})


def feature_identity(name):
    """Return ``(kind, home cell)`` for a canonical typed feature name, else None."""
    for kind, rule in FEATURE_KINDS.items():
        if not isinstance(name, str) or not name.startswith(kind + '_'):
            continue
        cell = import_module(rule['module']).feature_cell(name)
        if cell is not None:
            return kind, cell
    return None


def validate_spec(data, name):
    """Validate a typed spec by its name or kind; return whether a rule applies."""
    kind = next((k for k in FEATURE_KINDS if name.startswith(k + '_')), None)
    if kind is None and isinstance(data, dict) and data.get('kind') in FEATURE_KINDS:
        kind = data['kind']
    if kind is None:
        return False
    spec = import_module(FEATURE_KINDS[kind]['module']).load_spec_dict(data)
    if spec['name'] != name:
        raise ValueError(f'{kind} spec name differs from its feature id')
    return True


def member_refs(data):
    """Owned way refs on a typed combined spec/proposal, or None for other shapes."""
    rule = FEATURE_KINDS.get(data.get('kind')) if isinstance(data, dict) else None
    if rule is None or not rule['combined']:
        return None
    refs = set()
    splits = data.get('split')
    split = {row.get('member') for row in splits if isinstance(row, dict)} if isinstance(splits, list) else set()
    for path in rule['members']:
        key, _, nested = path.partition('.')
        if key in rule.get('delegated', {}) and rule['delegated'][key] in split:
            continue
        rows = data.get(key)
        for row in rows if isinstance(rows, list) else []:
            if isinstance(row, dict) and row.get('id') in split:
                continue
            member = row.get(nested) if nested and isinstance(row, dict) else row
            if isinstance(member, dict) and member.get('osm_id'):
                value = str(member['osm_id'])
                refs.add(value if value.startswith(('w', 'r')) else 'w' + value)
    return refs


def rail_span_refs(data):
    """Refs of the rail-carrying members of a structure spec or proposal, else an empty set.

    The railway line plans through such a span and records both ends, so the line feature
    keeps these ways while the structure owns only the span blocks (#643). They are not an
    ownership clash between the railway and the structure.
    """
    refs = set()
    rows = data.get('members') if isinstance(data, dict) and data.get('kind') == 'structure' else None
    splits = data.get('split') if isinstance(data, dict) else None
    split = {row.get('member') for row in splits if isinstance(row, dict)} if isinstance(splits, list) else set()
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict) and row.get('id') in split:
            continue  # a split-out member belongs to another feature, as in member_refs
        st = row.get('structure') if isinstance(row, dict) else None
        if isinstance(st, dict) and st.get('carrier') == 'rail' and st.get('osm_id'):
            value = str(st['osm_id'])
            refs.add(value if value.startswith(('w', 'r')) else 'w' + value)
    return refs


def combined(item):
    """Whether proposals of this kind reserve members together."""
    return item.get('kind') == 'group' or bool(
        FEATURE_KINDS.get(item.get('kind'), {}).get('combined'))
