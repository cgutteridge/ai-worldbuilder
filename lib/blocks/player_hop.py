"""Load a write area's chunks, sharing one temporary player move per command."""
from contextlib import contextmanager
from contextvars import ContextVar
import math
import re
import time

from stage_timing import timed_stage

_SESSION = ContextVar('player_hop_session', default=None)


@contextmanager
def player_hop_session():
    """Defer the exact player restore until the outermost command/apply exits."""
    if _SESSION.get() is not None:
        yield
        return
    session = {'restore': None}
    token = _SESSION.set(session)
    try:
        yield
    finally:
        try:
            if session['restore'] is not None:
                session['restore']()
        finally:
            _SESSION.reset(token)


def _wait_for_chunks(m, lo, hi, *, timeout=30, interval=0.25):
    """Probe one block per target chunk until readable; never infer load from air scans.

    ``block_get_state`` resolves a full chunk on the server. Its successful block
    response (including real air) is sufficient; the unloaded error is retried.
    Other errors or malformed responses fail immediately, before any writes.
    """
    from mc_paced import D, xyz
    pending = {(x, z): (max(lo[0], x * 16), lo[1], max(lo[2], z * 16))
               for x in range(lo[0] // 16, hi[0] // 16 + 1)
               for z in range(lo[2] // 16, hi[2] // 16 + 1)}
    total = len(pending)
    deadline = time.monotonic() + timeout
    while pending:
        for chunk, pos in list(pending.items()):
            try:
                text = m.text('block_get_state', {'dimension': D, 'position': xyz(pos)})
            except RuntimeError as exc:
                if 'not loaded' not in str(exc).lower():
                    raise
            else:
                if re.search(r'(?m)^\s*id:\s*minecraft:[a-z0-9_]+', text):
                    del pending[chunk]
                elif 'not loaded' not in text.lower():
                    raise RuntimeError(f'Cannot verify loaded chunk {chunk}: {text[:200]}')
            if pending and time.monotonic() >= deadline:
                raise RuntimeError(
                    f'Timed out after {timeout:g}s waiting for loaded chunks '
                    f'({total - len(pending)}/{total} loaded, {len(pending)} pending): '
                    f'{list(pending)[:8]}; no blocks written by this batch')
        if pending:
            time.sleep(min(interval, max(0, deadline - time.monotonic())))


def bring_player(m, lo, hi, reach=80, why=None):
    """Hop a distant player, verify chunks and return a restore callable or None.

    Inside :func:`player_hop_session`, later batches verify their own chunks and
    reuse the move; their returned restore is deferred until the outer exit.
    Outside a session the caller must run the returned restore in ``finally``.
    Failed moves or load checks restore immediately before propagating the error.
    """
    from mc_paced import UUID
    from mc_player import move_player, restore_player
    session = _SESSION.get()
    if session is not None and session['restore'] is not None:
        with timed_stage('chunk loading'):
            _wait_for_chunks(m, lo, hi)
        return lambda: None
    with timed_stage('player hop'):
        info = m.text('player_get_info', {'uuid': UUID})
        num = lambda k: float(re.search(rf'{k}: (-?[\d.]+)', info).group(1))
        px, py, pz = num('x'), num('y'), num('z')
        yaw, pitch = num('yaw'), num('pitch')
        mode = re.search(r'gameMode: (\w+)', info).group(1)
        cx, cz = (lo[0] + hi[0]) / 2, (lo[2] + hi[2]) / 2
        if math.hypot(px - cx, pz - cz) <= reach:
            _wait_for_chunks(m, lo, hi)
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
                why=why or (f'Moving you to {cx:.0f},{cz:.0f} (spectator) so the build '
                            'area loads; I will put you back.'),
                position=[cx, hi[1] + 20, cz], gamemode='spectator', m=m)
            _wait_for_chunks(m, lo, hi)
        except BaseException:
            restore()
            raise
        print(f'  (moved player to {cx:.0f},{cz:.0f} to load chunks; will put them back)')
    if session is not None:
        session['restore'] = restore
        return lambda: None
    return restore
