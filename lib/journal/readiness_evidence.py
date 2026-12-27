"""Read-only local evidence adapter for readiness and preparation.

A snapshot hashes source contents once per command/run, including additions and
same-timestamp edits. Queue selection never generates candidates. A fresh adapter
is constructed under the world lock at each apply. External edits during a run
require a new check/prepare (or a new queue invocation); no timestamp-only trust.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import cell_keyed_evidence
import cellmath
from cell_readiness import ReadinessPolicy, content_id, describe_blockers


_CLIP_SUFFIXES = ('.json', '.jsonl', '.geojson', '.png')
_TERRAIN_SUFFIXES = ('.tif', '.tiff', '.asc')
# Cell-scoped map extracts (handled by cell_map_inputs); everything else under
# reference/ is shared planning evidence (decor, trees, buildings, portals, …).
_MAP_CLIP_DIRNAMES = frozenset({'vector_map', 'osm'})
# Cell-keyed hand-read crowns (see trees_layer.aerial_crowns), handled by cell_crown_inputs.
_CROWN_READS = 'trees-aerial-crowns.json'
# Imagery and its download log grow with every fetch anywhere; handled per cell by
# cell_aerial_inputs and cell_manifest_inputs (task 713).
_IMAGERY_DIRNAMES = frozenset({'aerial', 'photos'})
_MANIFEST = 'manifest.jsonl'
_AERIAL_ROWS = 'reference/aerial/'
_AERIAL_PIXELS = 'reference/aerial pixels'
_PHOTO_ROWS = 'reference/photos/'


def _touches_cell(rings, cell):
    """Whether a polygon's outer-ring bbox comes within a clip's reach of the cell (#321).

    Skips scanning far-off water; water within ``CLIP_REACH`` may still need a clip
    here (bank-only only when the default bank width reaches the cell, #353).
    """
    from water_body import CLIP_REACH
    x0, z0, x1, z1 = cellmath.bounds(cell, margin=CLIP_REACH)
    xs = [x for x, _ in rings[0]]
    zs = [z for _, z in rings[0]]
    return min(xs) <= x1 and max(xs) >= x0 and min(zs) <= z1 and max(zs) >= z0


def _clip_extent(path):
    """Inclusive MC query bbox encoded in a clip filename or folder, if any.

    Layer prefixes are ignored so highways-only and multi-layer cell extracts both count.
    """
    import re
    for name in (Path(path).stem, Path(path).parent.name):
        match = re.search(r'(?:^|-)bbox-(-?\d+)-(-?\d+)-(-?\d+)-(-?\d+)$', name)
        if match:
            x0, z0, x1, z1 = map(int, match.groups())
            if x0 <= x1 and z0 <= z1:
                return x0, z0, x1, z1
        match = re.search(r'(?:^|-)r(\d+)m-at-(-?\d+)-(-?\d+)$', name)
        if match:
            radius, x, z = map(int, match.groups())
            return x - radius, z - radius, x + radius, z + radius
        match = re.search(r'(?:^|-)cell-(-?\d+)-(-?\d+)$', name)
        if match:
            x, z = map(int, match.groups())
            return x, z, x + 127, z + 127
    return None


def _extent_meets_cell(extent, cell):
    """Whether an inclusive clip bbox overlaps the cell's block bounds."""
    if extent is None:
        return False
    x0, z0, x1, z1 = cellmath.bounds(cell)
    cx0, cz0, cx1, cz1 = extent
    return cx0 <= x1 and cx1 >= x0 and cz0 <= z1 and cz1 >= z0


def _crown_read_meets_cell(entry, cell):
    """Whether a crown entry's zones or crowns reach the cell; True when it cannot be read."""
    x0, z0, x1, z1 = cellmath.bounds(cell)
    try:
        boxes = list(entry.get('zones', []))
        boxes += [(int(c['x']), int(c['z'])) * 2 for c in entry['crowns']]
        return any(a <= x1 and c >= x0 and b <= z1 and d >= z0 for a, b, c, d in boxes)
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        return True


def _manifest_row_meets_cell(row, cell, tile):
    """Whether an imagery log row concerns the cell; True when it cannot be placed.

    Aerial mosaic rows never count: the pixels themselves are audited.
    """
    try:
        if row.get('kind') == 'aerial' and str(row.get('path', '')).startswith('aerial/'):
            return False
        tiles, box = row.get('mc_tiles'), row.get('bbox_mc')
        if not tiles and not box:
            return True
        return tile in (tiles or ()) or bool(box) and _extent_meets_cell(box, cell)
    except (AttributeError, TypeError, ValueError):
        return True


def _registered_meets_cell(source, cell):
    """Whether a registered user aerial's image reaches the cell's read margin."""
    from aerial_coverage import READ_MARGIN
    from PIL import Image
    x0, z0, x1, z1 = cellmath.bounds(cell, margin=READ_MARGIN)
    us, vs = zip(*source.pixels([(x0, z0), (x0, z1), (x1, z0), (x1, z1)]).values())
    with Image.open(source.image_path) as image:
        width, height = image.size
    return max(us) >= 0 and min(us) < width and max(vs) >= 0 and min(vs) < height


def file_identity(path):
    """Hash bytes, including changes whose timestamps were deliberately preserved."""
    with Path(path).open('rb') as stream:
        digest = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1 << 20), b''):
            digest.update(chunk)
        return digest.hexdigest()


class LocalEvidence:
    """Snapshot of this world's cached evidence; never downloads or projects to disk."""

    def __init__(self, root):
        self.root = Path(root)
        self._revision = None
        self._settings = None
        self._settings_inputs = []
        self._facts = {}
        self._index = None
        self._file_ids = {}
        self._warnings = {}
        self._deferred = {}
        self._lidar_client = None
        self._aerial = None
        self._manifest = None
        self._inputs = {}
        self._history = {}
        self._versions = {}
        self._pixels = {}

    def file_id(self, path):
        """Hash each file once per snapshot; a new command/refresh always rehashes bytes."""
        path = Path(path)
        if path not in self._file_ids:
            self._file_ids[path] = file_identity(path)
        return self._file_ids[path]

    def settings_revision(self):
        """Shared settings and reference evidence every cell's plans depend on.

        Hashes ``config/`` plus shared ``reference/`` inputs (buildings, portals, TPO, aerial sheets, …). Cell-scoped map clip
        trees (``reference/vector_map`` and legacy ``reference/osm``) are omitted
        here and audited per cell by :meth:`cell_map_inputs` so a neighbour prepare
        does not invalidate this cell (task 232). Aerial crown reads are likewise
        audited per cell, by :meth:`cell_crown_inputs` (task 709), and so are aerial
        imagery and the imagery log, by :meth:`cell_aerial_inputs` and
        :meth:`cell_manifest_inputs` (task 713), and the other cell-keyed spec files by
        :meth:`cell_entry_inputs` (task 714).
        """
        if self._settings is None:
            rows = []
            config = self.root / 'config'
            if config.is_dir():
                rows.extend((str(p.relative_to(self.root)), self.file_id(p))
                            for p in sorted(config.rglob('*'))
                            if p.is_file() and p.suffix.lower() in _CLIP_SUFFIXES)
            reference = self.root / 'reference'
            if reference.is_dir():
                for path in sorted(reference.rglob('*')):
                    if not path.is_file() or path.suffix.lower() not in _CLIP_SUFFIXES:
                        continue
                    rel = path.relative_to(reference)
                    if rel.parts and (rel.parts[0] in _MAP_CLIP_DIRNAMES | _IMAGERY_DIRNAMES
                                      or rel.as_posix() in (_CROWN_READS, _MANIFEST)
                                      or f'reference/{rel.as_posix()}' in cell_keyed_evidence.OWN_ENTRY_FILES):
                        continue
                    rows.append((str(path.relative_to(self.root)), self.file_id(path)))
            self._settings = content_id(rows)
            self._settings_inputs = rows
        return self._settings

    def source_revision(self):
        """Hash evidence inputs once at run startup; build specs belong to plans.

        Kept for broad audits and legacy plan stamps. Cell readiness and new plan
        identities use :meth:`settings_revision` plus per-cell map/lidar facts (task 232).
        """
        if self._revision is None:
            roots = [self.root / 'config', self.root / 'reference']
            paths = sorted({p for directory in roots for p in directory.rglob('*')
                            if p.is_file() and p.suffix.lower() in _CLIP_SUFFIXES})
            paths += sorted(p for p in (self.root / 'downloads').rglob('*')
                            if p.is_file() and p.suffix.lower() in _TERRAIN_SUFFIXES)
            self._revision = content_id([(str(p.relative_to(self.root)), self.file_id(p)) for p in paths])
        return self._revision

    def refresh(self):
        """Start a new content audit after a local extraction or preparation repair."""
        self._revision = self._settings = None
        self._facts, self._index, self._file_ids, self._warnings = {}, None, {}, {}
        self._deferred = {}
        self._lidar_client = None
        self._aerial = None
        self._manifest = None
        self._inputs, self._history, self._versions, self._pixels = {}, {}, {}, {}

    def lidar_status(self, cell):
        """Required DTM/DSM sampling-edge tiles, with filenames/costs and content identities."""
        import numpy as np
        from lidar_provider import mc_box_en, mc_readiness_heights, tile_client
        if self._lidar_client is None:
            self._lidar_client = tile_client(download=False)
        client = self._lidar_client
        x0, z0, x1, z1 = cellmath.bounds(cell)
        en = mc_box_en(x0 - 2, z0 - 2, x1 + 2, z1 + 2)
        missing, paths = client.tile_status(*en)
        identities = [(str(path), self.file_id(path)) for path in paths]
        if not missing:
            heights = mc_readiness_heights(client, x0 - 1, z0 - 1, x1 + 1, z1 + 1)
            if not all(np.isfinite(heights[k]).all() for k in ('dtm', 'dsm')):
                raise ValueError('lidar DTM/DSM has no-data in the cell or its sampling edge')
        return missing, identities

    def cell_map_inputs(self, cell, clips):
        """Map-clip identities this cell's readiness and plans depend on.

        Clips whose query bbox meets the cell count; clips with no encoded extent are
        treated as shared (they feed every OSMIndex load). Far prepared-* extracts for
        other cells are omitted so unrelated neighbour prepares do not invalidate this
        cell (task 232).

        @param cell: ``(tx, tz)``
        @param clips: vector-map clip tree root
        @returns: sorted ``(relative path, content id)`` rows including world-frame
        """
        cell = tuple(cell)
        shared, local = [], []
        for path in sorted(clips.glob('*/*.geojson')):
            row = (str(path.relative_to(self.root)), self.file_id(path))
            extent = _clip_extent(path)
            if extent is None:
                shared.append(row)
            elif _extent_meets_cell(extent, cell):
                local.append(row)
        frame = self.root / 'config' / 'world-frame.json'
        shared.append(('world-frame', self.file_id(frame)))
        return shared + local

    def cell_crown_inputs(self, cell):
        """Identity of the aerial crown reads that can affect this cell (task 709).

        Counts the cell's own entry and any other entry whose zones or crowns reach
        into the cell. Entries that cannot be placed (odd key or shape) count for every
        cell, and an unreadable file counts whole.

        @param cell: ``(tx, tz)``
        @returns: no rows, or one ``(relative path, content id)`` row
        """
        return self._keyed_file_rows(f'reference/{_CROWN_READS}', cell)

    def cell_entry_inputs(self, cell):
        """Identity of this cell's own entries in the other cell-keyed spec files (task 714).

        As for the crown reads, a key that is not a cell counts for every cell.

        @param cell: ``(tx, tz)``
        @returns: ``(relative path, content id)`` rows
        """
        return [row for name in cell_keyed_evidence.OWN_ENTRY_FILES
                for row in self._keyed_file_rows(name, cell)]

    def _keyed_file_rows(self, name, cell):
        path = self.root / name
        row = self._keyed_row(name, path.read_bytes(), cell) if path.is_file() else None
        return [row] if row else []

    def _keyed_row(self, name, raw, cell):
        """The row one version of a cell-keyed file contributes to this cell, or None."""
        own = f'{cell[0]},{cell[1]}'
        reaches = name == f'reference/{_CROWN_READS}'

        def keep(key, entry):
            return (key == own or not re.fullmatch(r'-?\d+,-?\d+', key)
                    or (reaches and _crown_read_meets_cell(entry, cell)))
        return cell_keyed_evidence.relevant_row(name, raw, keep)

    def cell_aerial_inputs(self, cell):
        """Identity of the aerial imagery planners read for this cell (task 713).

        Mosaics count by the pixels over the cell and its read margin, so fetching a
        neighbour's overlapping copy of the same tiles changes nothing. Registered user
        aerials that reach the margin count by file.

        @param cell: ``(tx, tz)``
        @returns: ``(relative path, content id)`` rows
        """
        from aerial_coverage import AerialSnapshot
        from aerial_registered import registered
        if self._aerial is None:
            self._aerial = AerialSnapshot(self.root)
        digest = self._aerial.content_digest(cell)
        rows = [('reference/aerial pixels', digest)] if digest else []
        for source in registered(self.root):
            if _registered_meets_cell(source, cell):
                for path in (source.path, source.image_path):
                    name = path.relative_to(self.root) if path.is_relative_to(self.root) else path
                    rows.append((str(name), self.file_id(path)))
        return rows

    def cell_manifest_inputs(self, cell):
        """Identity of the imagery log rows that concern this cell (task 713).

        Rows with no recorded position count for every cell, and an unreadable log
        counts whole.

        @param cell: ``(tx, tz)``
        @returns: no rows, or one ``(relative path, content id)`` row
        """
        path = self.root / 'reference' / _MANIFEST
        if not path.is_file():
            return []
        name = str(path.relative_to(self.root))
        if self._manifest is None:
            try:
                self._manifest = [json.loads(line) for line in path.read_text().splitlines()
                                  if line.strip()]
            except ValueError:
                return [(name, self.file_id(path))]
        return self._log_rows(name, self._manifest, cell)

    def _log_rows(self, name, rows, cell):
        tile = cellmath.mc_tile_for_cell(*cell)
        relevant = [row for row in rows if _manifest_row_meets_cell(row, cell, tile)]
        return [(name, content_id(relevant))] if relevant else []

    def restate(self, cell, stamp):
        """A recorded stamp in today's terms, when this cell reads the same content (task 714).

        A stamp with per-file hashes matches when each input it hashed by an older rule
        can be produced again and gives the cell what it reads now. A stamp without them
        matches only when nothing it hashed under the previous rules has changed.

        @param cell: ``(tx, tz)``
        @param stamp: recorded ``revision_parts``
        @returns: the stamp carrying today's evidence id and inputs when equivalent; otherwise
          the stamp with the inputs that read no differently restated, for the cause
        """
        cell = tuple(cell)
        revision = self.facts(cell)['revision']
        current = self._inputs[cell]['rows']
        now = {**stamp, 'evidence': revision, 'evidence_inputs': current}
        if 'evidence_inputs' not in stamp:
            return now if stamp.get('evidence') == self.whole_file_revision(cell) else stamp
        old, new = dict(stamp['evidence_inputs']), dict(current)
        self._restate_keyed(cell, old, new)
        self._restate_log(cell, old, new)
        self._restate_imagery(cell, old, new)
        return now if old == new else {**stamp, 'evidence_inputs': sorted(old.items())}

    def _restate_keyed(self, cell, old, new):
        """Replace whole-file hashes of cell-keyed files with what the cell read of them."""
        for name in (*cell_keyed_evidence.OWN_ENTRY_FILES, f'reference/{_CROWN_READS}'):
            if name not in old or old[name] == new.get(name):
                continue
            key = (name, old[name])
            if key not in self._versions:
                if name not in self._history:
                    self._history[name] = cell_keyed_evidence.committed_versions(self.root, name)
                self._versions[key] = cell_keyed_evidence.find_version(
                    self.root / name, old[name], self._history[name])
            raw = self._versions[key]
            if raw is None:
                continue
            row = self._keyed_row(name, raw, cell)
            if row:
                old[name] = row[1]
            else:
                del old[name]

    def _restate_log(self, cell, old, new):
        """Replace a whole imagery-log hash with the rows that concerned the cell then."""
        name = f'reference/{_MANIFEST}'
        if name not in old or old[name] == new.get(name):
            return
        lines = cell_keyed_evidence.log_as_of(self.root / name, old[name])
        if lines is None:
            return
        try:
            rows = [json.loads(line) for line in lines if line.strip()]
        except ValueError:
            return
        del old[name]
        old.update(self._log_rows(name, rows, cell))

    def _restate_imagery(self, cell, old, new):
        """Replace whole imagery files (stamps before task 713) with the pixels read then.

        Proven only when every mosaic, registration and registered image recorded is still
        there unchanged, so what the cell read can be worked out again.
        """
        aerial = {name: digest for name, digest in old.items() if name.startswith(_AERIAL_ROWS)}
        photos = [name for name in old if name.startswith(_PHOTO_ROWS)]
        if _AERIAL_PIXELS in old or not (aerial or photos):
            return
        for name, digest in aerial.items():
            file = name.rsplit('/', 1)[-1]
            registration = file.endswith('.registration.json')
            if not (registration or file.startswith('mosaic-z')):
                continue
            path = self.root / name
            if not path.is_file() or self.file_id(path) != digest:
                return
            if registration and not self._registered_image_unchanged(path, old):
                return
        digest = self._pixels_of(cell, frozenset(aerial))
        for name in (*aerial, *photos):
            if old[name] != new.get(name):
                del old[name]
        if digest:
            old[_AERIAL_PIXELS] = digest

    def _registered_image_unchanged(self, registration, old):
        """Whether the image a recorded registration names is still the one the stamp hashed."""
        from aerial_registered import load_registered
        try:
            image = load_registered(registration, self.root).image_path
        except (OSError, KeyError, ValueError, TypeError):
            return True                     # an unreadable registration was never used
        name = str(image.relative_to(self.root)) if image.is_relative_to(self.root) else str(image)
        return image.is_file() and old.get(name) == self.file_id(image)

    def _pixels_of(self, cell, files):
        """:func:`aerial_coverage.content_digest` over the mosaics among ``files``."""
        if (cell, files) not in self._pixels:
            from aerial_coverage import content_digest, rgb_cache
            then = [mosaic for mosaic in self._aerial.sources
                    if str(mosaic.path.relative_to(self.root)) in files]
            with rgb_cache(cache=self._aerial.cache):
                self._pixels[cell, files] = content_digest(cell, then)
        return self._pixels[cell, files]

    def whole_file_revision(self, cell):
        """The evidence id the rules before task 714 give for the files as they are now.

        @param cell: ``(tx, tz)``
        @returns: content id
        """
        cell = tuple(cell)
        self.facts(cell)
        inputs = self._inputs[cell]
        rows = self._settings_inputs + [
            (name, self.file_id(self.root / name))
            for name in cell_keyed_evidence.OWN_ENTRY_FILES if (self.root / name).is_file()]
        rows.sort(key=lambda row: (not row[0].startswith('config/'), Path(row[0]).parts))
        return content_id([content_id(rows), inputs['map'], inputs['lidar']]
                          + ([inputs['cell']] if inputs['cell'] else []))

    def facts(self, cell):
        """Coverage and local cache availability for a named cell."""
        cell = tuple(cell)
        if cell not in self._facts:
            from aerial_coverage import AerialSnapshot
            from osm_footprints import clip_coverage
            from vector_map_clips import vector_map_clip_root
            missing, lidar_ids = self.lidar_status(cell)
            try:
                clips = vector_map_clip_root(self.root)
                fraction = clip_coverage(cell, root=clips)
                map_ids = self.cell_map_inputs(cell, clips)
            except FileNotFoundError:
                fraction = 0.0
                frame = self.root / 'config' / 'world-frame.json'
                map_ids = [('world-frame', self.file_id(frame))] if frame.is_file() else []
            if self._aerial is None:
                self._aerial = AerialSnapshot(self.root)
            aerial_covered, aerial_uncovered = self._aerial.coverage_counts(cell)
            aerial_total = aerial_covered + aerial_uncovered
            entry_ids = self.cell_entry_inputs(cell)
            previous_ids = (self.cell_crown_inputs(cell) + self.cell_aerial_inputs(cell)
                            + self.cell_manifest_inputs(cell))
            cell_ids = previous_ids + entry_ids
            revision = content_id([self.settings_revision(), map_ids, lidar_ids]
                                  + ([cell_ids] if cell_ids else []))
            rows = sorted(set(self._settings_inputs + map_ids + lidar_ids + cell_ids))
            self._inputs[cell] = {'rows': rows, 'map': map_ids, 'lidar': lidar_ids, 'cell': previous_ids}
            self._facts[cell] = {'revision': revision,
                                 'input_identities': rows,
                                 'source_revision': revision,
                                 'map_revision': content_id(map_ids),
                                 'clip_coverage': fraction,
                                 'aerial_coverage': (aerial_covered / aerial_total
                                                     if aerial_total else 0.0),
                                 'aerial_covered': aerial_covered,
                                 'aerial_uncovered': aerial_uncovered,
                                 'lidar_missing': missing}
        return dict(self._facts[cell])

    def candidates(self, reg, cell):
        """Eligible unaccounted map groups, retaining stable IDs and deliberate dismissals.

        A dismissal or plan in the wrong cell does not hide a feature from its home
        cell (task 433). A dismissal in the home cell still does.
        """
        from cell_features import footprint_progress
        from cell_registry import (ambiguous_legacy_house_plans, candidate_recorded,
                                   candidate_groups,
                                   plan_ids_for_candidates)
        from coverage import osm_ref
        from feature_coverage import FeatureCoverage
        from osm_footprints import OSMIndex, osm_tags
        from vector_map_clips import vector_map_clip_root
        from water_candidates import polygon_water_candidates
        if self._index is None:
            self._index = OSMIndex(vector_map_clip_root(self.root), read_only=True)
        covered = FeatureCoverage(reg)
        items = footprint_progress(*cell, idx=self._index, covered=covered)['unbuilt']
        polygons = []
        for rings, props in self._index.areas:
            if osm_tags(props).get('natural') == 'water' and _touches_cell(rings, cell):
                polygons.append((rings, osm_ref(props)))
        items += polygon_water_candidates(polygons, tuple(cell), covered)
        from cell_registry import typed_feature_candidates
        items += typed_feature_candidates(cell, reg)
        # Keep the complete runs until legacy reservations have been matched;
        # removing their lowest ref first loses the only old membership anchor.
        groups = candidate_groups(reg, cell, items)
        self._warnings[tuple(cell)] = ambiguous_legacy_house_plans(
            reg, cell, groups['eligible'] + groups['deferred']) + [
                claim['reason'] for claim in groups.get('claimed', [])] + [
                f"{row['id']}: not built yet ({row['reason']})" for row in groups.get('not_built_yet', [])]
        self._deferred[tuple(cell)] = groups['deferred']
        items = groups['eligible']
        ids = plan_ids_for_candidates(reg, cell, items)
        return [{**item, 'id': fid} for item, fid in zip(items, ids)
                if not candidate_recorded(reg, cell, item, fid)]

    def not_built_yet(self, reg, cell, pending):
        """Nonblocking reasons for existing structure plans with unsupported members."""
        from feature_kinds import feature_identity
        ids = [fid for fid in pending if (identity := feature_identity(fid)) and identity[0] == 'structure']
        if not ids:
            return {}
        from structure_feature import planned_indoor_footbridges
        return planned_indoor_footbridges(reg, cell, ids)

    def roofs(self, reg, cell):
        """Unaccounted mapped roof outlines of a cell (#776), the one audit a validated cell repeats.

        With no clip tree there are none to name; the map query coverage blocker reports the gap.
        """
        from cell_features import roof_progress
        from cell_registry import candidate_groups, candidate_recorded, plan_ids_for_candidates
        from feature_coverage import FeatureCoverage
        if not self._has_roofs(cell):
            return []
        rows = roof_progress(tuple(cell), self._index, FeatureCoverage(reg))[0]
        items = candidate_groups(reg, cell, rows)['eligible']
        ids = plan_ids_for_candidates(reg, cell, items)
        return [{**item, 'id': fid} for item, fid in zip(items, ids)
                if not candidate_recorded(reg, cell, item, fid)]

    def _has_roofs(self, cell) -> bool:
        """Whether a mapped roof outline reaches the cell; loads the index on first use."""
        from cell_features import has_roof_outline
        from osm_footprints import OSMIndex
        from vector_map_clips import vector_map_clip_root
        if self._index is None:
            try:
                clips = vector_map_clip_root(self.root)
            except FileNotFoundError:
                return False
            self._index = OSMIndex(clips, read_only=True)
        return has_roof_outline(self._index, tuple(cell))

    def roof_hints(self, cell, ids) -> dict:
        """``{id: how to build it}`` for the ids that are roof outlines (#777)."""
        from cell_features import roof_build_hints
        if not ids or not self._has_roofs(cell):
            return {}
        return roof_build_hints(self._index, tuple(cell), ids)

    def waterways(self, cell):
        """Map refs of the open waterway lines whose stream water step reaches this cell (#726).

        A clip that cannot be read raises: it is never "no waterways" (#739). With no clip tree at
        all there are none to name, and the map query coverage blocker (0%) reports the gap.
        """
        from stream_water import open_waterways
        from vector_map_clips import vector_map_clip_root
        try:
            clips = vector_map_clip_root(self.root)
        except FileNotFoundError:
            return ()
        return tuple(f'w{ref}' for ref in open_waterways(cell, clips))

    def deferred(self, cell):
        """Groups suppressed by the most recent candidate audit, never silently covered."""
        return self._deferred.get(tuple(cell), [])

    def warnings(self, cell):
        """Ambiguous legacy accounting found during candidate audit."""
        return self._warnings.get(tuple(cell), [])


def policy_for(registry):
    """Production policy; require the selected world to match the registry root."""
    from active_world import world_root
    if world_root().resolve() != registry.root.resolve():
        raise ValueError('readiness registry root does not match the selected world')
    from world_frame import load_frame
    load_frame(reload=True)
    cellmath.reload_grid()
    return ReadinessPolicy(registry, LocalEvidence(registry.root), require_plan_identity=True)


def planning_inputs(cells=None):
    """Capture evidence and journal inputs for a new Plan before geometry is planned.

    When ``cells`` is set, identities cover only the settings, map/lidar and journal
    geometry those cells depend on (task 232). Omitting ``cells`` keeps the legacy
    whole-world hashes for callers that have not named a cell yet.

    Pure plans may exist before a world is selected; a live apply still requires
    both identities. Reload the canonical frame before stamping its source bytes.

    @param cells: optional iterable of ``(tx, tz)`` the plan will touch
    @returns: ``(evidence_revision, journal_revision)`` or ``(None, None)`` with no world
    """
    from active_world import WORLD_ROOT
    if WORLD_ROOT is None:
        return None, None
    from cell_registry import view_registry
    from world_frame import load_frame
    load_frame(reload=True)
    evidence = LocalEvidence(WORLD_ROOT)
    if cells is None:
        return evidence.source_revision(), view_registry().planning_revision()
    scoped = sorted({tuple(c) for c in cells})
    if not scoped:
        return evidence.settings_revision(), view_registry().planning_revision(())
    revisions = [evidence.facts(c)['revision'] for c in scoped]
    evidence_id = revisions[0] if len(revisions) == 1 else content_id(revisions)
    return evidence_id, view_registry().planning_revision(scoped)


def enforce_live(registry, build, touched):
    """Fresh evidence under the lock, including callers using live_session/begin directly."""
    import site_lock
    site_lock.check()
    return policy_for(registry).enforce(build, touched)


def require_ready(cells, operation, redoing=(), *, lock=True):
    """Fail before a layer/feature planner makes expensive live reads.

    @param redoing: plans about to be re-applied; their own mismatched apply does not block them
    @param lock: require (and heartbeat) the world lock; False for a read-only no-apply preview (#586)
    @returns: ready reports, including deferred groups for an undo sequence's consent preflight
    """
    from cell_registry import view_registry
    if lock:
        import site_lock
        site_lock.check()
    reg = view_registry()
    policy = policy_for(reg)
    cells = sorted(set(cells))
    refused = []
    reports = []
    for cell in cells:
        report = policy.check(cell, operation, redoing=redoing)
        reports.append(report)
        if not report['ready']:
            refused.append(f"needs-prep {report['cell']}: " + describe_blockers(report))
    if refused:
        required = ', '.join(f'{x},{z}' for x, z in cells)
        raise SystemExit(f'required cells: {required}\n' + '\n'.join(refused))
    return reports


def require_feature_ready(plan, *, lock=True, redoing=()):
    """Check every required cell; return cell-labelled deferred groups before any undo.

    @param lock: require the world lock; False runs the same checks read-only for a preview (#586)
    @param redoing: further plans the caller's sequence undoes first; their mismatched apply does not block
    """
    from cell_registry import view_registry
    registry = view_registry()
    planned_cells = {c for c, v in registry.view().items() if any(f.id == plan for f in v.features)}
    cells = set(planned_cells)
    # Undo requires full preparation of every touched cell, including neighbours.
    # Include the recorded footprint even after undo removes its live ownership.
    builds = [e for e in registry.entries(plan=plan) if e.kind == 'build' and e.pass_ == 'feature']
    for entry in builds:
        if entry.status == 'landed' and (not entry.undone or entry == builds[-1]):
            cells.update(entry.cells)
    if not planned_cells:
        if '_partial_' in plan and not builds:     # typology_spec's name for a partial row read (#743)
            raise SystemExit(f'feature {plan} is a partial spec with no cell plan, and prepare creates none: request '
                             'every way of the row (the spec notes list the ways left out; typology_spec.py --ways) '
                             'and apply the complete spec')
        required = ', '.join(f'{x},{z}' for x, z in sorted(cells)) or 'its named cell'
        commands = '; '.join(f'cell_registry.py --world <world> prepare {cellmath.cell_option((x, z))} --apply'
                             for x, z in sorted(cells))
        raise SystemExit(f'needs-prep: feature {plan} has no cell plan; prepare {required} first'
                         + (f': {commands}' if commands else ''))
    # Additions use the exact original railway's existing proposal/evidence scope,
    # including when the child has just been undone for a recorded-builder replay.
    from railway_feature import amendment_scope
    scope = amendment_scope(registry, builds[-1]) if builds else None
    if scope:
        import site_lock
        from cell_readiness import describe_blockers
        if lock:
            site_lock.check()
        policy = policy_for(registry)
        reports = [policy.check(c, 'feature', redoing=(plan,), neighbour=True, feature=scope)
                   for c in sorted(cells)]
        refused = [f"{r['cell']}: {describe_blockers(r)}" for r in reports if not r['ready']]
        if refused:
            raise SystemExit('needs-prep: ' + '; '.join(refused))
    else:
        reports = require_ready(cells, 'feature', redoing=(plan, *redoing), lock=lock)
    return [{'cell': report['cell'], **group}
            for report in reports for group in report.get('deferred', [])]


def survey_feature_dry(registry, build, touched, *, policy=None):
    """Read-only all-gaps readiness survey for a feature dry-run (task 479).

    Does not claim or refresh the site lock and does not write journal notes.

    @param registry: cell journal (view is enough)
    @param build: the ``Build`` the dry-run would apply
    @param touched: cells the footprint covers
    @param policy: optional ``ReadinessPolicy`` (tests inject a synthetic one)
    @returns: survey dict from :meth:`ReadinessPolicy.survey_feature`
    """
    from cell_readiness import ReadinessPolicy
    if policy is None:
        policy = policy_for(registry)
    elif not isinstance(policy, ReadinessPolicy):
        raise TypeError('policy must be a ReadinessPolicy')
    return policy.survey_feature(build, touched)
