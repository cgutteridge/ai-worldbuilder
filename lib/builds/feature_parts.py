"""Opt-in explicit rear-extension parts for the legacy feature builder.

A thin adapter over :mod:`house_parts` (the pure, conservative resolver). It keeps the
parent's feature-path spec, excludes, facade_plan, datums and roof exactly as planned, and
adds one flat, single-storey mass strictly outside the parent's original way. Any doubt
refuses the whole part and leaves the parent plan untouched; there is no partial staging.

Staged late (after the parent's shell, doors, roof, windows and details) so no existing
planner overwrites the mass; the mass never touches parent columns above its own roof
except the shared lower faces it closes. See rules/feature-details.md.
"""
from __future__ import annotations

import json

import house_parts
from cellmath import N4, N8, cell_of, majority_cell
from feature_volumes import feature_build_owners
from roof_material import family_variants
import place_config

OMITTED = ['external entrance, windows and other unrequested details']


def _extent(b: int, height: int) -> tuple[int, int, int]:
    """Return (lowest write y, highest solid write y, highest air-clear y) for a part.

    Staging scans ``lowest..highest solid`` and refuses on any parent block; the air clear
    above the deck only fills cells the parent plan left empty. One source for both sides.
    """
    return b - 4, b + height, b + height + 4


def _name(state) -> str:
    return (state or 'minecraft:air').removeprefix('minecraft:').split('[', 1)[0]


class PartPlanning:
    """Stage explicit ``spec['parts']`` rear extensions; used by feature_build.Build."""

    def stage_parts(self) -> None:
        """Resolve every requested part, then stage the accepted ones.

        Refused parts leave ``self.p.cells`` byte-identical to the no-parts plan. Reports go
        to ``self.p.part_reports`` (journal metadata ``house_parts``) and the dry run.
        """
        rows = self.spec.get('parts')
        if not rows:
            return
        self.part_reports = []
        self.part_input_columns: set = set()
        accepted = []
        by_label = {f.no: f for f in self.features if not f.volume_of}
        for row in rows:
            report = {'name': row.get('name'), 'parent': row.get('parent'), 'status': 'refused',
                      'evidence': row.get('evidence', []), 'omitted': list(OMITTED)}
            self.part_reports.append(report)
            reason = self._resolve_part(row, rows, by_label, report)
            if isinstance(reason, str):
                report['reason'] = reason
            else:
                accepted.append((row, reason, report))
        accepted = self._keep_stable_home_cell(accepted)
        for row, found, report in accepted:
            self._place_part(found, report)
        self.p.capture_inputs({cell_of(x, z) for x, z in self.way_columns | self.part_input_columns})
        self.p.part_reports = self.part_reports
        if accepted:
            self.p.outside_footprint_ok = (
                getattr(self.p, 'outside_footprint_ok', '') +
                '; explicit rear-extension parts outside the map way: ' +
                ', '.join(r['name'] for r in self.part_reports if r['status'] == 'accepted'))
        for report in self.part_reports:
            print('feature part', json.dumps(report, sort_keys=True))

    def _keep_stable_home_cell(self, accepted):
        """Admit parts in spec order while their cumulative union keeps the home cell.

        Each part is already checked alone; several together can still move the plan's
        majority cell. A part that would is refused whole, before any staging.
        """
        home = majority_cell(self.way_columns)
        kept, columns = [], set(self.way_columns)
        for row, found, report in accepted:
            if majority_cell(columns | found['part']) != home:
                report['reason'] = 'combined parts would move the plan home cell; omitted'
                continue
            columns |= found['part']
            kept.append((row, found, report))
        return kept

    def _resolve_part(self, row, rows, by_label, report):
        """Return a refusal reason (str) or the accepted placement dict; never mutates the plan."""
        try:
            cols = house_parts.requested_columns(row)
        except (ValueError, TypeError) as exc:
            return str(exc)
        self.part_input_columns |= cols
        if 'junction' in row:
            return 'junction bands supported only by house_build'
        label, name = row.get('parent'), row.get('name')
        f = by_label.get(label) if isinstance(label, str) else None
        overlapping = False
        for other in rows:
            if other is not row:
                try:
                    overlapping |= bool(cols & house_parts.requested_columns(other))
                except (ValueError, TypeError):
                    pass
        if overlapping:
            return 'overlapping requested parts; omitted'
        if not isinstance(name, str) or not name.strip():
            return 'explicit part name required'
        if f is None:
            return 'missing parent label'
        if sum(r.get('parent') == label for r in rows) != 1:
            return 'only one part per parent supported; omitted'
        if sum(r.get('name') == name for r in rows) != 1:
            return 'part name must be unique'
        if f.group['mode'] != 'each':
            return 'parts require mode each'
        if self._feature_has_zones(f) or getattr(f, 'zone_roof', None) or (self.spec.get('volumes') or {}).get(label):
            return 'parts do not support parents with zones or volumes'
        if cols & self.excluded:
            return 'part overlaps columns excluded from the parent way; excluded columns are protected'
        if cols & self.way_columns:
            return 'part intersects the original way; feature path supports outside masses only'
        floor, eave = f.b, f.b + f.storeys * 3
        context = dict(cells=f.cells, front=f.front, floor=floor, eave=eave,
                       way_columns=self.way_columns,
                       blocked=self.foreign | self.shared | (set(self.owner) - f.cells) | self.excluded)
        # Refuse unsupported/uncertain requests before reading any height context.
        check = house_parts.resolve(row, **context, owned=set(), heights={})
        if check['reason'] != house_parts.MISSING_HEIGHT:
            return check['reason']
        top = floor + 4 + 4
        owned = feature_build_owners(self.name, {(x, y, z) for x, z in cols
                                                 for y in range(place_config.base_y(), top + 1)})
        heights = house_parts.surface_heights(cols | f.cells)
        result = house_parts.resolve(row, **context, owned=set(owned), heights=heights)
        if result['reason']:
            return result['reason']
        return self._check_staging(f, result)

    def _check_staging(self, f, found):
        """Refuse when a parent entrance/detail occupies the mass or its shared face."""
        b, height = f.b, found['height']
        low, solid, _ = _extent(b, height)
        for x, z in found['part']:
            for y in range(low, solid + 1):
                if _name(self.p.cells.get((x, y, z))) != 'air':
                    return 'parent plan already occupies the part columns (entrance, stoop or detail)'
        glazing = 0
        for c in self._contact(f, found):
            for y in range(b + 1, b + height):
                name = _name(self.p.cells.get((c[0], y, c[1])))
                if name == _name(self.wall) or name == 'air':
                    continue
                if 'door' in name:
                    return 'parent entrance on the shared face; part omitted'
                if 'glass' in name:
                    glazing += 1
                else:
                    return 'parent detail on the shared face; part omitted'
        found['suppressed_glazing'] = glazing
        found['parent_no'] = f.no
        found['b'] = b
        return found

    @staticmethod
    def _contact(f, found):
        return {c for c in f.cells if any((c[0] + u, c[1] + v) in found['part'] for u, v in N4)}

    def _place_part(self, found, report):
        b, height, part = found['b'], found['height'], found['part']
        a, join = found['connection']
        f = next(x for x in self.features if x.no == found['parent_no'])
        union = f.cells | part
        walls = {c for c in part if any((c[0] + u, c[1] + v) not in union for u, v in N8)}
        deck = family_variants(found['material'])['full']
        low, _, clear_top = _extent(b, height)
        for x, z in part:
            for y in range(low, b):
                self.set(x, y, z, 'stone')
            for y in range(b, b + height):
                self.set(x, y, z, 'air')
            for y in range(b + height + 1, clear_top + 1):
                # Keep parent geometry (eave overhangs, details) above the lower mass.
                if _name(self.p.cells.get((x, y, z))) == 'air':
                    self.set(x, y, z, 'air')
            for y in range(b, b + height):
                self.set(x, y, z, self.wall if (x, z) in walls else
                         self.floor_mat if y == b else 'air')
            self.set(x, b + height, z, deck)
        # Close the shared lower faces; only the explicit connection stays passable.
        for x, z in self._contact(f, found):
            for y in range(b + 1, b + height):
                self.set(x, y, z, self.wall)
        self.set(a[0], b, a[1], self.floor_mat)
        for y in (b + 1, b + 2):
            self.set(a[0], y, a[1], 'air')
        report.update(status='accepted', reason=None, columns=len(part), floor=b,
                      roof_y=b + height, connection=[list(a), list(join)],
                      suppressed_glazing=found['suppressed_glazing'])
