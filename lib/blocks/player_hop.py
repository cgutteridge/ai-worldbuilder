"""Load a write area's chunks, sharing one temporary player move per command."""
from contextlib import contextmanager
from contextvars import ContextVar
import math
import re
import time

from stage_timing import timed_stage

_SESSION = ContextVar('player_hop_session', default=None)

# Horizontal distance from the build (or hop) centre within which its chunks stay loaded.
REACH = 80


@contextmanager
def player_hop_session():
    """Defer the exact player restore until the outermost command/apply exits."""
    if _SESSION.get() is not None:
        yield
        return
    session = {'restore': None, 'at': None, 'verified': set(), 'batch_supported': None}
    token = _SESSION.set(session)
    try:
        yield
    finally:
        try:
            if session['restore'] is not None:
                session['restore']()
        finally:
            _SESSION.reset(token)


def forget_loaded_chunks():
    """Drop the shared hop's verified chunks, so the next load check reads them again."""
    session = _SESSION.get()
    if session is not None:
        session['verified'].clear()


def _wait_for_chunks(m, lo, hi, *, positions=None, state=None, timeout=30, interval=0.25):
    """Verify target chunks with bounded, read-only batches; cache during a hop.

    Vanilla chained ``execute if loaded`` conditions return success only when
    every chunk is loaded. At most 64 conditions go in one command (well below
    the command-length cap). No ``run`` or mutating command is dispatched.
    Optional command tools may be absent; only that explicit error falls back
    to full-chunk block reads, with their known pacing added to the deadline.
    Air/aggregate scans cannot prove readiness and are never used here.
    """
    from mc_paced import D, xyz
    if state is None:
        state = {'verified': set(), 'batch_supported': None}
    if positions is None:
        positions = ((max(lo[0], x * 16), lo[1], max(lo[2], z * 16))
                     for x in range(lo[0] // 16, hi[0] // 16 + 1)
                     for z in range(lo[2] // 16, hi[2] // 16 + 1))
    pending = {}
    for pos in positions:
        pos = tuple(math.floor(v) for v in pos)
        chunk = (pos[0] // 16, pos[2] // 16)
        if chunk not in state['verified']:
            pending[chunk] = pos
    total = len(pending)
    started = time.monotonic()
    spacing = max(0, getattr(m, 'interval', 0))
    while pending:
        items = list(pending.items())
        for start in range(0, len(items), 64):
            batch = items[start:start + 64]
            ready = []
            if state['batch_supported'] is not False:
                command = f'execute in {D}' + ''.join(
                    f' if loaded {pos[0]} {pos[1]} {pos[2]}' for _chunk, pos in batch)
                try:
                    text = m.text('command_execute', {'command': command})
                except RuntimeError as exc:
                    if "Tool 'command_execute' is not registered" not in str(exc):
                        raise
                    state['batch_supported'] = False
                else:
                    state['batch_supported'] = True
                    count = re.search(r'(?m)^successCount:\s*(\d+)\s*$', text)
                    error = re.search(r'(?m)^error:\s*(.+)$', text)
                    if (count is None or (error and not re.search(
                            r'(test|condition[a-z ]*) failed', error[1], re.I))):
                        raise RuntimeError(f'Cannot verify loaded chunks: {text[:200]}')
                    if int(count[1]) > 0 and error is None:
                        ready = [chunk for chunk, _pos in batch]
            if state['batch_supported'] is False:
                # Unsupported batch surface: retain the explicit readiness proof.
                # Budget enough paced calls for one complete sweep even on a cell.
                for chunk, pos in batch:
                    try:
                        text = m.text('block_get_state', {'dimension': D, 'position': xyz(pos)})
                    except RuntimeError as exc:
                        if 'not loaded' not in str(exc).lower():
                            raise
                    else:
                        # The live server quotes the id (`id: "minecraft:stone"`);
                        # accept the unquoted form too.
                        if re.search(r'(?m)^\s*id:\s*"?minecraft:[a-z0-9_]+', text):
                            ready.append(chunk)
                        elif 'not loaded' not in text.lower():
                            raise RuntimeError(f'Cannot verify loaded chunk {chunk}: {text[:200]}')
                    if chunk in ready:
                        del pending[chunk]
                        state['verified'].add(chunk)
                    _check_deadline(pending, total, started, timeout + total * spacing)
                ready = []
            for chunk in ready:
                del pending[chunk]
                state['verified'].add(chunk)
            budget = timeout + (total if state['batch_supported'] is False else math.ceil(total / 64)) * spacing
            _check_deadline(pending, total, started, budget)
        if pending:
            time.sleep(interval)


def _check_deadline(pending, total, started, budget):
    """Fail before the writer when readiness cannot be proved within its budget."""
    if pending and time.monotonic() - started >= budget:
        raise RuntimeError(
            f'Timed out after {budget:g}s waiting for loaded chunks '
            f'({total - len(pending)}/{total} loaded, {len(pending)} pending): '
            f'{list(pending)[:8]}; no blocks written by this batch')


def _player_info(m):
    """Return the configured player's ``(x, y, z, yaw, pitch, game mode)``."""
    from mc_paced import UUID
    info = m.text('player_get_info', {'uuid': UUID})
    num = lambda k: float(re.search(rf'{k}: (-?[\d.]+)', info).group(1))
    return (num('x'), num('y'), num('z'), num('yaw'), num('pitch'),
            re.search(r'gameMode: (\w+)', info).group(1))


def player_displaced(m, lo, hi, reach=REACH):
    """True when the player is no longer where a write to this box needs them.

    The site lock covers block writes, not player moves: another session or the player
    can leave mid-write. The game then unloads the chunks, reports each fill as applied
    and changes nothing, so callers check this after writing.

    @param m: MCP client
    @param lo: low corner of the write
    @param hi: high corner of the write
    @param reach: allowed horizontal distance from the shared hop, else the box centre
    @returns: whether the player must be brought back and the write repeated
    """
    session = _SESSION.get()
    at = session['at'] if session is not None else None
    cx, cz = at or ((lo[0] + hi[0]) / 2, (lo[2] + hi[2]) / 2)
    px, _py, pz, *_ = _player_info(m)
    return math.hypot(px - cx, pz - cz) > reach


def bring_player(m, lo, hi, reach=REACH, why=None, *, positions=None):
    """Hop a distant player, verify chunks and return a restore callable or None.

    Inside :func:`player_hop_session`, later batches verify their own chunks and
    reuse the move; their returned restore is deferred until the outer exit. A
    player who left since that move is moved again and keeps the original restore.
    Outside a session the caller must run the returned restore in ``finally``.
    Failed moves or load checks restore immediately before propagating the error.
    """
    from mc_player import move_player, restore_player
    session = _SESSION.get()
    cx, cz = (lo[0] + hi[0]) / 2, (lo[2] + hi[2]) / 2
    why = why or (f'Moving you to {cx:.0f},{cz:.0f} (spectator) so the build '
                  'area loads; I will put you back.')
    if session is not None and session['restore'] is not None:
        if player_displaced(m, lo, hi, reach):
            session['verified'].clear()
            move_player(why=why, position=[cx, hi[1] + 20, cz], gamemode='spectator', m=m)
            session['at'] = (cx, cz)
        with timed_stage('chunk loading'):
            _wait_for_chunks(m, lo, hi, positions=positions, state=session)
        return lambda: None
    with timed_stage('player hop'):
        px, py, pz, yaw, pitch, mode = _player_info(m)
        if math.hypot(px - cx, pz - cz) <= reach:
            _wait_for_chunks(m, lo, hi, positions=positions)
            return None

        def restore():
            with timed_stage('player restore'):
                yr, pr = math.radians(yaw), math.radians(pitch)
                look = [px - math.sin(yr) * math.cos(pr) * 10,
                        py + 1.62 - math.sin(pr) * 10,
                        pz + math.cos(yr) * math.cos(pr) * 10]
                restore_player(position=[px, py, pz], facing=look, gamemode=mode, m=m)

        try:
            move_player(
                why=why, position=[cx, hi[1] + 20, cz], gamemode='spectator', m=m)
            _wait_for_chunks(m, lo, hi, positions=positions, state=session)
        except BaseException:
            restore()
            raise
        print(f'  (moved player to {cx:.0f},{cz:.0f} to load chunks; will put them back)')
    if session is not None:
        session['restore'] = restore
        session['at'] = (cx, cz)
        return lambda: None
    return restore
