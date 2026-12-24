#!/usr/bin/env python3
"""Glitch patrol over one cell, or an explicitly requested world sweep.

  python3 scripts/site_patrol.py --world WORLD --cell TX,TZ
  python3 scripts/site_patrol.py --world WORLD sweep
  SITE_OWNER=<you> python3 scripts/site_patrol.py --world WORLD views [N] [seed] [--hires | --midres]

Outputs: <world>/verification/site/patrol/<stamp>/
Findings are nonblocking; file agent/suspected snags using the snag skill.
"""
import argparse
import base64
from datetime import datetime, timezone
import json
import math
import random
import re
import sys
import time
from pathlib import Path

_TOOL = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_TOOL / 'scripts'))
import script_env  # noqa: E402

script_env.ensure_import_paths()

from floaters import cell_glitches  # noqa: E402
from site_kit import World, bid  # noqa: E402
from site_walk import solid  # noqa: E402

_KINDS = ('floating', 'door_to_wall', 'post_on_half_block', 'broken_bed_or_door')
_BATCH_SIZE = 1024
# Minimum gap between progress lines while batches run.
_PROGRESS_SECONDS = 30
# All context consulted by cell_glitches, including a door's adjacent upper blocks.
_CONTEXT = ((0, -1, 0), (0, 0, 0), (0, 1, 0)) + tuple(
    (dx, dy, dz) for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1)) for dy in (0, 1)
)


def _patrol_dir():
    """verification/site/patrol under the active world (after ``--world``)."""
    import site_kit

    site_kit._ensure_world_config()
    return site_kit.OUT / 'patrol'


def latest_cells():
    """Recorded cells of every build in the cell journal; later builds win.

    @returns: {(x,y,z): (owner_name, state)}
    """
    from cell_registry import latest_cells as journal_cells
    return journal_cells()


def sweep():
    """Live glitch sweep over every kit-built cell (owner-started only).

    @returns: (found_dict, links_dict)
    """
    w = World()
    cells = latest_cells()
    found = {kind: [] for kind in _KINDS}
    for (x, y, z), (owner, planned) in cells.items():
        st = w.block(x, y, z) or ''
        for row in cell_glitches(w.block, x, y, z, st, owner=owner):
            kind = row['kind']
            found[kind].append({k: row[k] for k in ('pos', 'block', 'owner', 'why') if k in row})
    return found, {}


def patrol_cell(cell, *, reg=None, world=None, progress=print):
    """Check current real owners in one cell, retaining adjacent block context.

    Registry metadata is folded once; only blobs touching this cell are expanded.
    Live reads are batched, with a one-block horizontal/vertical context halo.
    Inject registry, world and progress sink for synthetic checks.

    @returns: report dict, including findings and selected scope/cost
    """
    from cell_registry import view_registry

    started = time.monotonic()
    label = f'{cell[0]},{cell[1]}'

    def emit(message):
        progress(f'patrol cell {label}: {message} ({time.monotonic() - started:.1f}s)')

    emit('loading cell owners')
    reg = reg if reg is not None else view_registry()
    cells = reg.owners([cell], real_only=True)
    total = len(cells)
    emit(f'{total} owned positions, {len({owner for owner, _ in cells.values()})} owners')
    world = world if world is not None else World()
    found = {kind: [] for kind in _KINDS}
    # Keep batches spatially close so their read boxes do not span the whole cell.
    positions = sorted(cells, key=lambda p: (p[0] >> 4, p[2] >> 4, p[1], p[0], p[2]))
    reads = 0
    last_progress = time.monotonic()
    for start in range(0, total, _BATCH_SIZE):
        batch = positions[start:start + _BATCH_SIZE]
        end = start + len(batch)
        context = {(x + dx, y + dy, z + dz) for x, y, z in batch for dx, dy, dz in _CONTEXT}
        world.prefetch(context)
        reads += len(context)
        try:
            for x, y, z in batch:
                owner, _ = cells[(x, y, z)]
                state = world.block(x, y, z) or ''
                for row in cell_glitches(world.block, x, y, z, state, owner=owner):
                    found[row['kind']].append({k: row[k] for k in ('pos', 'block', 'owner', 'why') if k in row})
        finally:
            world.forget(context)
        if end < total and time.monotonic() - last_progress >= _PROGRESS_SECONDS:
            emit(f'checked {end}/{total}; {sum(len(rows) for rows in found.values())} findings')
            last_progress = time.monotonic()
    emit(f'complete: {total} positions checked; findings are nonblocking')
    return {'cell': list(cell), 'checked_positions': total, 'requested_context_positions': reads,
            'wall_seconds': round(time.monotonic() - started, 3), 'found': found, 'links': {}}


def views(n=8, seed=None, downscale=4):
    """Random client screenshots from walkable kit-built air cells.

    @param n: number of views
    @param seed: optional RNG seed
    @returns: (out_dir, shots_list)
    """
    from mc_paced import UUID, Paced
    from mc_player import move_player
    import site_lock
    site_lock.check()
    R = random.Random(seed)
    w = World()
    cells = [q for q, (o, st) in latest_cells().items() if bid(st) == 'minecraft:air']
    R.shuffle(cells)
    spots = []
    for (x, y, z) in cells:
        if solid(w.block(x, y - 1, z)) and not solid(w.block(x, y, z)) and not solid(w.block(x, y + 1, z)):
            if all(abs(x - a) + abs(z - c) > 25 for a, _, c in spots):
                spots.append((x, y, z))
        if len(spots) >= n:
            break
    if not spots:
        raise SystemExit('No walkable kit-built air cells yet — apply a build first')
    stamp = time.strftime('%Y-%m-%d-%H%M')
    out = _patrol_dir() / stamp
    out.mkdir(parents=True, exist_ok=True)
    m, v = Paced(), Paced(8766)
    info = m.text('player_get_info', {'uuid': UUID})
    mode = re.search(r'gameMode: (\w+)', info).group(1)
    shots = []
    move_player(
        why=f'Patrol: moving you through {len(spots)} spots in spectator for screenshots; your game mode returns after.',
        gamemode='spectator',
        m=m,
    )
    try:
        for i, (x, y, z) in enumerate(spots):
            a = R.uniform(0, 2 * math.pi)
            look = [x + 0.5 + 12 * math.cos(a), y + 1.2, z + 0.5 + 12 * math.sin(a)]
            move_player(
                why=f'Patrol: screenshot {i + 1}/{len(spots)}',
                position=[x + 0.5, y, z + 0.5],
                facing=look,
                m=m,
            )
            time.sleep(4)
            r = v.call('view_capture', {'downscale': downscale, 'close_screen': True})
            for b in r['content']:
                if b['type'] == 'image':
                    pth = out / f'view-{i:02d}_{x}_{y}_{z}.png'
                    pth.write_bytes(base64.b64decode(b['data']))
                    shots.append({'file': pth.name, 'pos': [x, y, z], 'look': [round(c, 1) for c in look]})
    finally:
        move_player(
            why='Patrol finished; game mode restored (you stay at the last spot).',
            gamemode=mode,
            m=m,
        )
    try:
        from contact_sheet import make_sheet
        make_sheet([out / s['file'] for s in shots], out / 'contact.png')
    except Exception:
        pass
    (out / 'views.json').write_text(json.dumps(shots, indent=1))
    return out, shots


def _dispatch():
    """Execute the selected patrol command."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', nargs='?', choices=('sweep', 'views'))
    parser.add_argument('--cell', metavar='TX,TZ', help='check only this cell (findings are nonblocking)')
    args, rest = parser.parse_known_args()
    if args.command != 'views' and rest:
        parser.error('unrecognized arguments: ' + ' '.join(rest))
    if args.command == 'views' and args.cell is not None:
        parser.error('--cell is for patrol, not views')
    if args.cell is not None or args.command == 'sweep':
        if args.cell is not None:
            import cellmath
            try:
                cell = cellmath.parse_cell(args.cell)
            except (SystemExit, ValueError) as exc:
                parser.error(str(exc))
            report = patrol_cell(cell, progress=lambda line: print(line, flush=True))
        else:
            found, links = sweep()
            report = {'found': found, 'links': links}
        found = report['found']
        stamp = datetime.now(timezone.utc).strftime('%Y-%m-%d-%H%M%S-%f')
        out = _patrol_dir() / stamp
        out.mkdir(parents=True, exist_ok=True)
        (out / 'report.json').write_text(json.dumps(report, indent=1) + '\n')
        print(json.dumps({k: len(v) for k, v in found.items()}, indent=1))
        for k, v in found.items():
            for f in v[:6]:
                print(' ', k, f)
        if args.cell is None:
            print('report:', out / 'report.json')
        else:
            total = sum(len(rows) for rows in found.values())
            print(f'patrol cell {cell[0]},{cell[1]}: {total} findings; report: {out / "report.json"}')
    elif args.command == 'views':
        from site_views import pop_downscale
        downscale = pop_downscale(rest)
        n = int(rest[0]) if len(rest) > 0 else 8
        seed = int(rest[1]) if len(rest) > 1 else None
        out, shots = views(n, seed, downscale)
        print(out / 'contact.png', len(shots), 'views')
    else:
        parser.error('select --cell TX,TZ, or explicitly request sweep or views')


def main():
    """Dispatch the patrol CLI after explicit world activation."""
    argv = list(sys.argv[1:])
    root = script_env.prepend_world_activation()
    from step_log import script_run

    with script_run(__file__, argv, root=root):
        _dispatch()


if __name__ == '__main__':
    main()
