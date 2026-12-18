"""Provider-independent imagery plans and run-log records."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
import json
from urllib.parse import urlsplit

_PLAN = ContextVar('imagery_download_plan', default=None)


def download_plan(source, urls, *, zoom, tile_count, estimated_bytes, **details):
    """Describe aggregate uncompressed RGB size; None means unknown, never zero."""
    if tile_count < 0 or (estimated_bytes is not None and estimated_bytes < 0):
        raise ValueError('imagery counts and size must be nonnegative')
    hosts = {urlsplit(url).hostname for url in urls}
    if not source or not hosts or any(not host for host in hosts):
        raise ValueError('imagery plan needs a source name and image host')
    return {**details, 'source': source, 'host': ','.join(sorted(hosts)), 'zoom': zoom,
            'tile_count': tile_count, 'estimated_bytes': estimated_bytes,
            'estimated_mb': None if estimated_bytes is None else estimated_bytes / 1_000_000,
            'size_note': 'Uncompressed RGB estimate; compressed transfer and saved file sizes vary.'}


def photo_plan(source, frames, *, dimensions=None, **details):
    """Plan photos from URLs and declared width/height, or mark size unknown."""
    sizes = [dimensions or (f.get('width'), f.get('height')) for f in frames]
    known = all(w and h and int(w) > 0 and int(h) > 0 for w, h in sizes)
    return download_plan(source, [f['url'] for f in frames], zoom=None,
                         tile_count=len(frames),
                         estimated_bytes=sum(int(w) * int(h) * 3 for w, h in sizes) if known else None,
                         **details)


def report_download(plan, *, dry_run=False, root=None):
    """Print and log the exact plan before any network or output writes.

    An unknown size is reported as unknown; nothing is refused. A real (not dry)
    request nested inside `planned_download` inherits the outer plan and stays quiet.
    """
    if _PLAN.get() is not None and not dry_run:
        return
    print(json.dumps(plan))
    row = {'type': 'imagery', 'time': datetime.now(timezone.utc).isoformat(),
           'dry_run': dry_run, **plan}
    if root is None:
        import script_env
        if script_env.world_bound():
            root = script_env.ROOT
    if root is not None:
        from step_log import append_row
        append_row(root, row)


def current_download_plan():
    """Return the checked imagery plan inherited by a generic byte transport."""
    return _PLAN.get()


@contextmanager
def planned_download(plan):
    """Forward a reported plan through direct/sidecar transports."""
    token = _PLAN.set(plan)
    try:
        yield
    finally:
        _PLAN.reset(token)
