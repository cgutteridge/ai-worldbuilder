"""Provider-independent imagery plans, authorization and run-log records."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
import json
from urllib.parse import urlsplit

from run_mode import is_unattended

DOWNLOAD_LIMIT_BYTES = 100_000_000
_AUTHORIZED = ContextVar('imagery_download_authorized', default=False)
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


def require_download_authorization(plan, download_authorized=False):
    """Refuse unknown or >=100 MB aggregate downloads without authorization."""
    size = plan['estimated_bytes']
    if (size is None or size >= DOWNLOAD_LIMIT_BYTES) and not (
            download_authorized or download_is_authorized()):
        raise PermissionError('Imagery download size is unknown or at least 100 MB; '
                              'inspect --dry-run, then pass --download-authorized '
                              '(or supply known image dimensions).')


def report_download(plan, *, download_authorized=False, dry_run=False, root=None):
    """Print and log the exact plan before allowing network or output writes."""
    authorized = download_authorized or download_is_authorized()
    if _PLAN.get() is not None and not dry_run:
        try:
            require_download_authorization(plan, authorized)
        except PermissionError:
            pass  # A refused nested request still needs its own visible/logged plan.
        else:
            return authorized
    print(json.dumps(plan))
    row = {'type': 'imagery', 'time': datetime.now(timezone.utc).isoformat(),
           'dry_run': dry_run, 'download_authorized': bool(authorized), **plan}
    if root is None:
        import script_env
        if script_env.world_bound():
            root = script_env.ROOT
    if root is not None:
        from step_log import append_row
        append_row(root, row)
    if not dry_run:
        require_download_authorization(plan, authorized)
    return authorized


@contextmanager
def authorized_download(download_authorized=False):
    """Forward an aggregate decision to nested image download boundaries."""
    token = _AUTHORIZED.set(download_authorized or download_is_authorized())
    try:
        yield
    finally:
        _AUTHORIZED.reset(token)


def download_is_authorized():
    """Return explicit flag/context or unattended authorization for transport forwarding."""
    return _AUTHORIZED.get() or is_unattended()


def current_download_plan():
    """Return the checked imagery plan inherited by a generic byte transport."""
    return _PLAN.get()


@contextmanager
def planned_download(plan, download_authorized=False):
    """Forward a checked plan and authorization through direct/sidecar transports."""
    require_download_authorization(plan, download_authorized)
    token = _PLAN.set(plan)
    try:
        with authorized_download(download_authorized):
            yield
    finally:
        _PLAN.reset(token)
