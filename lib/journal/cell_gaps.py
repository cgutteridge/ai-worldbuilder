"""Cell completion gaps from journal views, mapped features and canopy review notes.

This is the shared completion check used by status pages and cell orchestration.
The cell registry remains the source of truth (ADR 004).
"""
from __future__ import annotations

TREES_OVER_ROOF = 'trees-over-roof'  # review-note ref: trees-over-roof:x0,z0,x1,z1


class SharedInputs:
    """World-wide inputs of :func:`cell_gaps`, each loaded once on first use.

    They do not depend on the cell, and loading them is nearly all the cost of one check: folding the
    journal, reading the vector map, and decoding the plan of every feature build for the built columns.
    Journal views follow the journal file; the map and the built columns stay as first loaded, so keep
    one instance for one pass over the cells, not longer.
    """

    def __init__(self):
        self._registry = self._index = self._covered = None

    @property
    def registry(self):
        """The view-only cell journal."""
        if self._registry is None:
            from cell_registry import view_registry
            self._registry = view_registry()
        return self._registry

    def view(self, cell):
        """The cell's journal view (``CellRegistry.view``).

        @param cell: (tx, tz)
        @returns: CellView
        """
        return self.registry.cell(tuple(cell))

    @property
    def index(self):
        """The vector-map ``OSMIndex``."""
        if self._index is None:
            from osm_footprints import OSMIndex
            self._index = OSMIndex()
        return self._index

    @property
    def covered(self):
        """Columns touched by any feature build (``cell_features.feature_columns``)."""
        if self._covered is None:
            from cell_features import feature_columns
            self._covered = feature_columns()
        return self._covered


def residual_features(cell, shared=None):
    """Mapped features no feature build covers.

    Empty-world DoD (ADR 003): vector-map footprints still missing a house/feature build.

    @param cell: (tx, tz)
    @param shared: optional :class:`SharedInputs`
    @returns: [{'kind': 'building'|'houses', 'label', 'street', 'refs', 'bbox'}]
    """
    from cell_features import missing_features
    shared = shared or SharedInputs()
    tx, tz = cell
    try:
        return missing_features(tx, tz, shared.index, shared.covered)
    except (OSError, ValueError, KeyError, SystemExit):
        return []


def lidar_lumps(cell):
    """Lidar lumps of a cell (lidar_heightmap: national composite where cached), [] when unavailable.

    @param cell: (tx, tz)
    @returns: lidar_heightmap.lumps() items
    """
    try:
        import lidar_heightmap as lh
        return lh.lumps(lh.reference_world().heightmap(cell))
    except (OSError, ValueError, KeyError, SystemExit, ImportError, LookupError):
        return []


def _inside(inner, outer):
    return inner[0] >= outer[0] and inner[1] >= outer[1] and inner[2] <= outer[2] and inner[3] <= outer[3]


def resolved_trees_over_roof(cell, shared=None):
    """Trees-over-roof decisions journalled as review notes on the cell: [{'bbox': [...], 'reason': str}].

    Recorded with ``cell_registry.py note tx,tz --kind review --ref trees-over-roof:x0,z0,x1,z1 --body <reason>``.

    @param cell: (tx, tz)
    @param shared: optional :class:`SharedInputs`
    @returns: list ([] if none)
    """
    out = []
    for n in (shared or SharedInputs()).view(cell).notes:
        if n.kind == 'review' and n.ref.startswith(TREES_OVER_ROOF + ':'):
            try:
                bbox = [int(v) for v in n.ref.split(':', 1)[1].split(',')]
            except ValueError:
                continue
            if len(bbox) == 4:
                out.append({'bbox': bbox, 'reason': n.body})
    return out


def trees_over_roof_open(cell, lumps=None, shared=None):
    """Lidar lumps with trees over the roof that no journal review note resolves (I-071).

    A lump is resolved when its bbox lies inside a recorded ``trees-over-roof:<bbox>`` review note (a tree-pass
    decision: crown kept over the roof, or the roof rebuilt).

    @param cell: (tx, tz)
    @param lumps: optional lidar_lumps(cell) result
    @param shared: optional :class:`SharedInputs`
    @returns: [lump] still open
    """
    lumps = lidar_lumps(cell) if lumps is None else lumps
    done = [r['bbox'] for r in resolved_trees_over_roof(cell, shared) if r.get('bbox')]
    return [lp for lp in lumps if lp.get('trees_over') and not any(_inside(lp['bbox'], d) for d in done)]


def open_streams(cell, shared=None):
    """Stream water steps left in a cell, in words (#726).

    Anything that cannot be read is one line saying the step is unchecked, never an empty list (#739).
    With no clip tree at all the list is empty, as in readiness, where map coverage reports it.

    @param cell: (tx, tz)
    @param shared: optional :class:`SharedInputs`
    """
    from cell_readiness import stream_steps, stream_text
    from stream_water import open_waterways
    from vector_map_clips import vector_map_clip_root
    unread = (OSError, ValueError, LookupError, RuntimeError, ImportError, AttributeError, TypeError, SystemExit)
    try:
        ways = [f'w{ref}' for ref in open_waterways(cell)]
    except unread as exc:
        try:
            vector_map_clip_root()
        except FileNotFoundError:
            return []
        return [f'map read error (stream water step unchecked): {exc}']
    try:
        return [stream_text(step) for step in stream_steps((shared or SharedInputs()).registry, cell, ways)]
    except unread as exc:
        return [f'stream water step unchecked: {exc}']


def cell_gaps(cell, features=True, shared=None):
    """What keeps a cell from being done (the cell journal is the source of truth — ADR 004).

    Layers, features and in-flight entries come from the cell's journal view. Optional slow
    checks still report residual vector-map buildings and lidar trees-over-roof. In-flight
    entries (``begun``, an aborted apply) are listed so site_recover can finish them.
    Open coverage warnings and a raised marker are listed too: both keep ``done`` false.
    When ``features`` is true, also records built vs unbuilt footprint area (#142); a
    non-empty ``unbuilt_footprint`` means the cell must not show as Completed. ``streams`` names
    the stream water steps left on generated ground.

    @param cell: (tx, tz)
    @param features: also compute residual_features and footprint progress (slow)
    @param shared: optional :class:`SharedInputs`; for several cells use :func:`gaps_by_cell`
    @returns: gaps dict
    """
    shared = shared or SharedInputs()
    v = shared.view(cell)
    layers = []
    if v.ground != 'generated':
        layers.append('ground')
    if v.ground == 'generated' and not v.trees:
        layers.append('trees')
    if v.ground == 'generated' and not v.decor:
        layers.append('decor')
    if v.ground == 'generated' and not v.labels:
        layers.append('labels')
    feature_gaps = [f'{f.id}={f.status}' for f in v.features if f.status != 'built']
    in_flight = [f'in-flight: {f.plan}' for f in v.in_flight]
    stale = False
    if 'trees' not in layers and v.trees:
        from pass_mask import trees_rule_current
        stale = not trees_rule_current(cell)
    footprint = {'built_area': 0, 'unbuilt_area': 0, 'unbuilt': [], 'unbuilt_names': []}
    residual = []
    if features:
        try:
            from cell_features import footprint_progress
            footprint = footprint_progress(int(cell[0]), int(cell[1]), idx=shared.index, covered=shared.covered)
            residual = list(footprint.get('unbuilt') or [])
        except (OSError, ValueError, KeyError, RuntimeError, SystemExit):
            residual = residual_features(cell, shared)
    return {
        'in_flight': in_flight,
        'layers': layers,
        'trees_stale': stale,
        'streams': open_streams(cell, shared) if features and v.ground == 'generated' else [],
        'features': residual + feature_gaps,
        'trees_over_roof': trees_over_roof_open(cell, shared=shared) if features else [],
        'hold': v.hold,
        'coverage_warnings': [n.ref for n in v.notes if n.kind == 'coverage'],
        'marker': v.marker,
        'done': v.done,
        'footprint': footprint,
        'unbuilt_footprint': list(footprint.get('unbuilt_names') or []),
    }


def gaps_by_cell(cells):
    """:func:`cell_gaps` of several cells, loading the world-wide inputs once for all of them.

    @param cells: iterable of (tx, tz)
    @returns: {(tx, tz): gaps dict}
    """
    shared = SharedInputs()
    return {tuple(cell): cell_gaps(cell, shared=shared) for cell in cells}
