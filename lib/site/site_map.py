#!/usr/bin/env python3
"""One-page map of the active world's cells coloured by build status, built only from files that already exist.

Default: site/pages/map.html, the cells drawn as translucent squares over OpenStreetMap (Leaflet; the browser loads
Leaflet from unpkg and tiles from tile.openstreetmap.org when the page is opened, so it needs a network). Cell corners
come from the world frame (lib/geo/world_frame.py), so the squares sit where the cells really are.
--grid instead writes site/pages/map-grid.html: a plain offline north-up grid (z grows southward, x eastward).
Both pages show one square per registry cell, coloured by the same status buckets as the cell index (In progress,
Completed, Built items remaining, Layers incomplete), plus a faint square for not-started cells near home. Each
square links to its cell page and has a hover tooltip listing the cell-plan features and their statuses,
plus decor, trees, labels and ground. The marker cell (where work is) is outlined.
Nothing is rendered in the game; nothing is downloaded by this tool.

  python3 scripts/site_map.py --world <name>            # reuse gaps from the last full site_pages run (fast)
  python3 scripts/site_map.py --world <name> --fresh    # recompute cell_gaps for every cell (about 20 s)
  python3 scripts/site_map.py --world <name> --grid     # offline grid page instead of the OpenStreetMap overlay
  python3 scripts/site_map.py --world <name> --out PATH # write somewhere other than the default path
  python3 scripts/site_map.py --world <name> --serve    # also serve it on http://localhost:8242 and open the browser

--serve is for browsers that block OpenStreetMap tiles on file:// pages. It serves the folder holding the map on
127.0.0.1 only (--port changes the port; --no-open skips opening the browser) until Ctrl-C. Reload the tab after
re-running the tool without --serve to see new data; the page is a snapshot of when it was written.

Without a gaps cache and without --fresh, built cells show as "not checked" rather than guessing.
Hover details always read the current journal and local readiness inputs, independently of that cache.
Labels with no journal record show "not recorded". Explicit dirty statuses are preserved; deciding when
a layer becomes dirty belongs to the registry/readiness model, not the map.
"""
from __future__ import annotations

import argparse
import functools
import html
import http.server
import json
import webbrowser
from datetime import datetime
from pathlib import Path

import cellmath
import world_frame as wf

from script_env import ROOT  # noqa: E402
import site_pages as sp  # noqa: E402
import site_status as ss  # noqa: E402

SQ = 24          # square size in px
GAP = 2          # gap between squares
MARGIN_L, MARGIN_T = 44, 30

COLOURS = {
    'Completed': '#2e7d32',
    'Built, items remaining': '#64b5f6',
    'Layers incomplete': '#ef6c00',
    'In progress': '#fdd835',
    'Not started': '#e0e0e0',
}
LEGEND_TEXT = {
    'Completed': 'Completed',
    'Built, items remaining': 'Built, items remaining',
    'Layers incomplete': 'Layers incomplete',
    'In progress': 'In progress (marker, lock or stage in flight)',
    'Not started': 'Not started (within the ring around home)',
}

GUIDE_SECTIONS = (
    ('Feature states', (
        ('planned', 'On the cell plan, but no completed build is recorded.'),
        ('in-progress', 'A build has started but has not finished successfully; it may need recovery.'),
        ('built', 'The build finished successfully in the saved progress record.'),
    )),
    ('Layer states', (
        ('current', 'Built and still matches the current inputs.'),
        ('generated', 'Finished ground has been placed.'),
        ('dirty', 'Content is kept as done but flagged for inspection after other work. The owner chooses whether to redo it.'),
        ('invalidated', 'An earlier apply exists, but later work cleared its completion state.'),
        ('stale inputs', 'Applied against older inputs, or missing a record of those inputs; no longer current.'),
        ('stale', 'Ground is older than a later feature build; a redo is offered for owner review.'),
        ('applied / verified', 'Recorded as placed / checked. This alone does not establish that its inputs are current.'),
        ('applied (inputs not checked)', 'Content is recorded, but its current input check was unavailable.'),
        ('applying', 'An apply has started and has not finished.'),
        ('applied-with-mismatches', 'Checking the placed blocks found differences from the plan.'),
        ('undone / rolled-back', 'Removed or restored to an earlier state; not a completed layer.'),
        ('none / not generated', 'No generated layer is recorded.'),
        ('ghost', 'Temporary placeholder ground, not finished terrain.'),
        ('not recorded', 'No saved status is available. In particular, labels may exist without a progress record.'),
    )),
    ('Map colours', (
        ('Completed', 'The last completion check found no remaining work.'),
        ('Built, items remaining', 'Layers were applied, but completion checks still list work.'),
        ('Layers incomplete', 'Layer or completion checks still show missing or unfinished work.'),
        ('In progress', 'The marker, a world lock or an unfinished apply identifies this cell as active.'),
        ('Not started', 'No cell work is recorded in this nearby square.'),
    )),
    ('Terms', (
        ('Cell', 'One grid square of the build area. Click it to open its detailed page.'),
        ('Coordinates (x,z)', 'The cell address: x increases eastward and z increases southward.'),
        ('Ring / home', 'The home point is the centre of the area. Higher ring numbers mean cells farther from home.'),
        ('Feature', 'A planned item such as a building, road or bridge. It can cross several cells.'),
        ('Plan', 'A recorded intention to build something; it does not mean it has been placed.'),
        ('Layer', 'Cell-wide ground, trees or decor. Labels are optional floating road names.'),
        ('Inputs / readiness', 'The evidence and plans used for a build, and checks that they still match.'),
        ('Registry / journal', 'The saved progress record used by this page.'),
        ('Marker', 'The black outline shows the cell where work is focused.'),
        ('Lock', 'A command has reserved the world while it works.'),
        ('Stage / in flight', 'One apply step; in flight means it began without a final recorded result.'),
        ('Apply / read-back', 'Place the planned blocks, then read them back to check that they match.'),
        ('Recovery', 'Finish or roll back an interrupted or mismatched apply.'),
        ('Redo', 'Regenerate a layer using its current inputs.'),
    )),
)


def map_guide() -> str:
    """Keyboard-accessible top-bar glossary shared by the geographic map and offline grid."""
    sections = ''.join(f'<h2>{html.escape(title)}</h2><dl>' + ''.join(
        f'<dt>{html.escape(term)}</dt><dd>{html.escape(meaning)}</dd>' for term, meaning in entries) + '</dl>'
        for title, entries in GUIDE_SECTIONS)
    return ('<details class="map-help"><summary>Help &amp; states</summary><div class="map-guide">'
            '<p>Hover a cell for its planned features and layer states. Click a cell for details.</p>'
            '<p>Colours can use saved completion checks. Hover details are read when the page is generated. '
            'The page is a snapshot; regenerate it to refresh after work.</p>'
            f'{sections}</div></details>')


GUIDE_CSS = (
    '.map-heading{display:flex;align-items:flex-start;justify-content:space-between;gap:16px}'
    '.map-heading h1{min-width:0;overflow-wrap:anywhere}'
    '.map-help{position:relative;z-index:1100;flex:none;font-size:14px}'
    '.map-help summary{cursor:pointer;border:1px solid #aaa;border-radius:5px;padding:5px 10px;background:#fff}'
    '.map-help summary:focus-visible{outline:3px solid #1976d2;outline-offset:2px}'
    '.map-guide{position:absolute;right:0;top:calc(100% + 8px);width:min(580px,calc(100vw - 32px));'
    'box-sizing:border-box;max-height:70vh;overflow:auto;padding:12px 16px;border:1px solid #bbb;'
    'border-radius:6px;background:#fff;color:#222;box-shadow:0 3px 12px #0003;line-height:1.45}'
    '.map-guide h2{font-size:16px;margin:16px 0 8px}.map-guide p{margin:0 0 10px}'
    '.map-guide dl{margin:0}.map-guide dt{font-weight:600;margin-top:8px}.map-guide dd{margin:2px 0 8px}'
)


def classify_cells(stages: dict, gaps_by_key: dict | None, here, lock_task: str) -> dict:
    """Return {cell: status} for every registry cell; ``gaps_by_key`` is keyed "tx,tz" or None for not checked."""
    out = {}
    for cell, sts in stages.items():
        gaps = (gaps_by_key or {}).get(f'{cell[0]},{cell[1]}')
        out[cell] = sp.classify(cell, sts, gaps, here, lock_task)
    return out


def load_details(stages: dict) -> dict:
    """Read cell-plan features and layer states without changing the journal or generating work."""
    from cell_registry import view_registry
    from readiness_evidence import policy_for
    reg = view_registry()
    policy = policy_for(reg)
    details = {}
    for cell, view in reg.view().items():
        sts = stages.get(cell, {})
        report = policy.check(cell, inspect_candidates=False) if view.ground == 'generated' else {}
        layers = []
        for layer in ('decor', 'trees', 'labels', 'ground'):
            if layer == 'labels':
                records = [v for k, v in sts.items()
                           if k == 'labels' or (k.startswith('labels-') and k != 'labels-undo')]
                latest = max(records, key=lambda v: ss.stage_time(v) or datetime.min, default={})
                status = latest.get('status') or 'not recorded'
            else:
                status = ss.layer_status(sts, layer)
                if status is None or status in ss.GOOD:
                    if layer == 'ground':
                        status = 'stale' if report.get('ground_stale') else view.ground
                    elif layer in report.get('dirty_layers', {}):
                        status = 'dirty'
                    elif not getattr(view, layer):
                        status = 'invalidated' if status in ss.GOOD else 'not generated'
                    elif f'{layer}_current' not in report:
                        status = 'applied (inputs not checked)'
                    else:
                        status = 'current' if report[f'{layer}_current'] else 'stale inputs'
            layers.append({'name': layer, 'status': status})
        details[cell] = {'features': [{'id': f.id, 'status': f.status} for f in view.features],
                         'layers': layers}
    return details


def tooltip_text(cell, status: str, here, detail: dict | None = None) -> str:
    """Plain text shared by the SVG title and Leaflet tooltip; preserve explicit dirty states."""
    lines = [f'{cell[0]},{cell[1]}: {status}' + (' (marker here)' if cell == here else ''), '',
             'Planned features:']
    features = (detail or {}).get('features', [])
    lines.extend(f"  {f['id']}: {f['status']}" for f in features)
    if not features:
        lines.append('  None recorded')
    lines += ['', 'Layers:']
    layers = {r['name']: r['status'] for r in (detail or {}).get('layers', [])}
    lines.extend(f"  {name}: {layers.get(name, 'not recorded')}"
                 for name in ('decor', 'trees', 'labels', 'ground'))
    return '\n'.join(lines)


def map_html(statuses: dict, not_started: list, here, title: str = 'Cell map', details: dict | None = None) -> str:
    """Render the map page as one self-contained HTML string (inline SVG, no scripts)."""
    cells = list(statuses) + [c for c in not_started if c not in statuses]
    if not cells:
        return (f'<!doctype html><meta charset="utf-8"><title>{html.escape(title)}</title>'
                f'<h1>{html.escape(title)}</h1><p>No cells in the registry yet.</p>')
    xs, zs = [c[0] for c in cells], [c[1] for c in cells]
    x0, x1, z0, z1 = min(xs), max(xs), min(zs), max(zs)
    step = SQ + GAP
    width = MARGIN_L + (x1 - x0 + 1) * step + 8
    height = MARGIN_T + (z1 - z0 + 1) * step + 8
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{width}" height="{height}" '
             f'role="img" aria-label="Map of cells by build status">']
    for x in range(x0, x1 + 1):
        px = MARGIN_L + (x - x0) * step + SQ / 2
        parts.append(f'<text x="{px}" y="{MARGIN_T - 8}" text-anchor="middle" font-size="9" fill="#555">{x}</text>')
    for z in range(z0, z1 + 1):
        py = MARGIN_T + (z - z0) * step + SQ / 2 + 3
        parts.append(f'<text x="{MARGIN_L - 6}" y="{py}" text-anchor="end" font-size="9" fill="#555">{z}</text>')
    for cell in sorted(cells, key=lambda c: (c[1], c[0])):
        status = statuses.get(cell, 'Not started')
        px, py = MARGIN_L + (cell[0] - x0) * step, MARGIN_T + (cell[1] - z0) * step
        outline = ' stroke="#000" stroke-width="2.5"' if cell == here else ' stroke="#fff" stroke-width="0"'
        tooltip = tooltip_text(cell, status, here, (details or {}).get(cell))
        rect = (f'<rect x="{px}" y="{py}" width="{SQ}" height="{SQ}" rx="3" fill="{COLOURS[status]}"{outline}>'
                f'<title>{html.escape(tooltip)}</title></rect>')
        if cell in statuses:
            parts.append(f'<a href="cell-{cell[0]}_{cell[1]}.html">{rect}</a>')
        else:
            parts.append(rect)
    parts.append('</svg>')
    counts = {s: sum(1 for v in statuses.values() if v == s) for s in COLOURS if s != 'Not started'}
    counts['Not started'] = sum(1 for c in not_started if c not in statuses)
    legend = ''.join(
        f'<li><span class="sw" style="background:{COLOURS[s]}"></span>{html.escape(LEGEND_TEXT[s])}: {counts[s]}</li>'
        for s in COLOURS)
    if here is not None:
        legend += '<li><span class="sw" style="background:#fff;border:2.5px solid #000"></span>Marker cell (where work is)</li>'
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        f'<title>{html.escape(title)}</title>'
        '<style>body{font-family:system-ui,sans-serif;margin:24px;color:#222}'
        'ul{list-style:none;padding:0;display:flex;flex-wrap:wrap;gap:6px 18px}'
        '.sw{display:inline-block;width:14px;height:14px;border-radius:3px;margin-right:6px;vertical-align:-2px}'
        'p.muted{color:#666;font-size:13px}rect:hover{opacity:.75}'
        f'{GUIDE_CSS}</style></head><body>'
        f'<div class="map-heading"><h1>{html.escape(title)}</h1>{map_guide()}</div>'
        '<p class="muted">North is up (z grows southward), east is right. Click a square for its cell page. '
        f'<a href="index.html">Cell index</a></p><ul>{legend}</ul>{"".join(parts)}</body></html>')


def cell_corners(cell: tuple[int, int]) -> list[list[float]]:
    """Four [lat, lon] corners (NW, NE, SE, SW) of a cell, from the active world frame."""
    x0, z0, x1, z1 = cellmath.bounds(cell)
    pts = [(x0, z0), (x1 + 1, z0), (x1 + 1, z1 + 1), (x0, z1 + 1)]
    return [list(p) for p in wf.mc_batch_to_wgs84(pts)]


def osm_html(statuses: dict, not_started: list, here, corners, title: str = 'Cell map',
             details: dict | None = None) -> str:
    """Render the OpenStreetMap overlay page. ``corners(cell)`` returns four [lat, lon] points."""
    cells = list(statuses) + [c for c in not_started if c not in statuses]
    data = [{'cell': f'{c[0]},{c[1]}', 'status': statuses.get(c, 'Not started'),
             'href': f'cell-{c[0]}_{c[1]}.html' if c in statuses else None,
             'here': c == here, 'poly': corners(c),
             'tooltip': tooltip_text(c, statuses.get(c, 'Not started'), here, (details or {}).get(c))}
            for c in sorted(cells)]
    counts = {s: sum(1 for d in data if d['status'] == s) for s in COLOURS}
    legend = ''.join(
        f'<li><span class="sw" style="background:{COLOURS[s]}"></span>{html.escape(LEGEND_TEXT[s])}: {counts[s]}</li>'
        for s in COLOURS)
    payload = json.dumps({'cells': data, 'colours': COLOURS}).replace('<', '\\u003c')
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        f'<title>{html.escape(title)}</title>'
        '<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css">'
        '<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>'
        '<style>body{font-family:system-ui,sans-serif;margin:0;color:#222}'
        'header{padding:10px 16px}h1{font-size:18px;margin:0 0 4px}'
        'ul{list-style:none;padding:0;margin:4px 0 0;display:flex;flex-wrap:wrap;gap:4px 18px;font-size:13px}'
        '.sw{display:inline-block;width:14px;height:14px;border-radius:3px;margin-right:6px;vertical-align:-2px}'
        '#map{height:calc(100vh - 86px)}'
        '.cell-tooltip{width:min(440px,calc(100vw - 32px));box-sizing:border-box}'
        '.cell-tooltip>div{white-space:pre-wrap;max-height:65vh;overflow:auto;'
        'overflow-wrap:anywhere}'
        f'{GUIDE_CSS}</style></head><body>'
        f'<header><div class="map-heading"><h1>{html.escape(title)}</h1>{map_guide()}</div>'
        f'<ul>{legend}</ul></header><div id="map"></div>'
        f'<script id="d" type="application/json">{payload}</script>'
        '<script>const D=JSON.parse(document.getElementById("d").textContent);'
        'const map=L.map("map");'
        'L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png",{maxZoom:19,'
        'attribution:"&copy; OpenStreetMap contributors"}).addTo(map);'
        'const all=[];D.cells.forEach(c=>{const col=D.colours[c.status];'
        'const p=L.polygon(c.poly,{color:c.here?"#000":col,weight:c.here?3:1,fillColor:col,'
        'fillOpacity:c.status==="Not started"?0.15:0.5}).addTo(map);'
        'const tip=document.createElement("div");tip.textContent=c.tooltip;'
        'p.bindTooltip(tip,{sticky:true,direction:"top",className:"cell-tooltip"});'
        'if(c.href)p.on("click",()=>{location.href=c.href});all.push(p)});'
        'if(all.length)map.fitBounds(L.featureGroup(all).getBounds());else map.setView([0,0],2);'
        '</script></body></html>')


def build(fresh: bool = False, out: Path | None = None, grid: bool = False) -> Path:
    """Read the registry, classify cells, write the map, return its path."""
    stages = ss.load_stages()
    here = ss.marker_cell()
    lock_task = (ss.read_json(ss.LOCK) or {}).get('task', '')
    gaps = None
    if fresh:
        import cell_gaps
        gaps = {f'{c[0]},{c[1]}': cell_gaps.cell_gaps(c) for c in stages}
    elif sp.GAPS_CACHE.exists():
        gaps = ss.read_json(sp.GAPS_CACHE) or None
    statuses = classify_cells(stages, gaps, here, lock_task)
    details = load_details(stages)
    not_started = [c for c in sp.ring_cells() if c not in stages and ss.ring(c) <= sp.RING_LIMIT]
    path = out or (sp.PAGES / ('map-grid.html' if grid else 'map.html'))
    path.parent.mkdir(parents=True, exist_ok=True)
    title = f'{ROOT.name}: cell map'
    path.write_text(map_html(statuses, not_started, here, title, details) if grid
                    else osm_html(statuses, not_started, here, cell_corners, title, details))
    counts = {s: sum(1 for v in statuses.values() if v == s) for s in COLOURS if s != 'Not started'}
    print(f'wrote {path}; {len(statuses)} cells; {json.dumps(counts)}; not started {len(not_started)}'
          + ('' if gaps is not None else '; gaps not checked (no cache; use --fresh)'))
    return path


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    """Static file handler that does not log every request to the terminal."""

    def log_message(self, format, *args):  # noqa: A002 - signature fixed by the base class
        pass


def make_server(directory: Path, port: int) -> http.server.ThreadingHTTPServer:
    """A static file server for ``directory`` bound to 127.0.0.1 only (port 0 picks a free port)."""
    handler = functools.partial(_QuietHandler, directory=str(directory))
    return http.server.ThreadingHTTPServer(('127.0.0.1', port), handler)


def serve(path: Path, port: int = 8242, open_browser: bool = True, opener=webbrowser.open) -> int:
    """Serve the folder holding ``path`` until Ctrl-C, opening the page in the default browser. Returns an exit code."""
    try:
        server = make_server(path.parent, port)
    except OSError as err:
        print(f'cannot serve on port {port}: {err} (is it already in use? try --port)')
        return 1
    url = f'http://localhost:{server.server_address[1]}/{path.name}'
    print(f'serving {path.parent} at {url} (Ctrl-C to stop)')
    if open_browser:
        opener(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--fresh', action='store_true', help='recompute cell_gaps instead of using the cache (slow)')
    ap.add_argument('--grid', action='store_true', help='plain offline grid instead of the OpenStreetMap overlay')
    ap.add_argument('--out', type=Path, help='output path (default site/pages/map.html, or map-grid.html with --grid)')
    ap.add_argument('--serve', action='store_true', help='serve the page on http://localhost and open the browser')
    ap.add_argument('--port', type=int, default=8242, help='port for --serve (default 8242)')
    ap.add_argument('--no-open', action='store_true', help='with --serve, do not open the browser')
    a = ap.parse_args(argv)
    path = build(fresh=a.fresh, out=a.out, grid=a.grid)
    if a.serve:
        return serve(path, a.port, open_browser=not a.no_open)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
