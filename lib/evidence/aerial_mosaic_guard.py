"""Apply the shared imagery guard to the world-owned mosaic provider interface.

Providers declare source_for_zoom(), tile_url(), TILE_PX and their mosaic
geometry. No host, source name or tile dimensions are inferred from a vendor.
"""
from functools import wraps
import sys

from imagery_download import authorized_download, download_plan, planned_download, report_download


def guard_provider(provider):
    """Guard CLI and library downloads without editing world-owned packages."""
    if getattr(provider, '_imagery_guarded', False):
        return provider
    required = ('source_for_zoom', 'tile_url', 'TILE_PX', 'mosaic_offsets',
                'resolve_centre', 'place_dir', 'mosaic_path', 'cmd_build',
                'stitch_mosaic', 'fetch_tile', 'main')
    missing = [name for name in required if not hasattr(provider, name)]
    if missing:
        raise ValueError('Imagery provider lacks declared mosaic interface: ' + ', '.join(missing))
    pixels = provider.TILE_PX
    if not isinstance(pixels, int) or pixels <= 0:
        raise ValueError('Imagery provider TILE_PX must declare a positive pixel size')

    def plan(z, cx, cy, size, *, fetch=True, output=None):
        urls = [provider.tile_url(z, cx + dx, cy + dy)
                for dx, dy in provider.mosaic_offsets(size)]
        count = len(urls) if fetch else 0
        return download_plan(provider.source_for_zoom(z), urls, zoom=z,
                             tile_count=count, estimated_bytes=count * pixels * pixels * 3,
                             output=str(output) if output is not None else None)

    original_build, original_stitch = provider.cmd_build, provider.stitch_mosaic
    original_fetch, original_main = provider.fetch_tile, provider.main

    @wraps(original_build)
    def cmd_build(args):
        z, cx, cy = provider.resolve_centre(args)
        output = provider.mosaic_path(provider.place_dir(args), z, cx, cy, args.size)
        request = plan(z, cx, cy, args.size, fetch=not args.no_fetch, output=output)
        report_download(request, dry_run=args.dry_run)
        if args.dry_run:
            return original_build(args)
        with planned_download(request):
            return original_build(args)

    @wraps(original_stitch)
    def stitch_mosaic(out_dir, z, cx, cy, size, *, download_authorized=False, **kwargs):
        request = plan(z, cx, cy, size, fetch=kwargs.get('fetch', True), output=out_dir)
        report_download(request, download_authorized=download_authorized)
        with planned_download(request, download_authorized):
            return original_stitch(out_dir, z, cx, cy, size, **kwargs)

    @wraps(original_fetch)
    def fetch_tile(z, x, y, *, download_authorized=False, **kwargs):
        request = download_plan(provider.source_for_zoom(z), [provider.tile_url(z, x, y)],
                                zoom=z, tile_count=1, estimated_bytes=pixels * pixels * 3)
        report_download(request, download_authorized=download_authorized)
        with planned_download(request, download_authorized):
            return original_fetch(z, x, y, **kwargs)

    @wraps(original_main)
    def main(argv=None):
        argv = list(sys.argv[1:] if argv is None else argv)
        authorized = '--download-authorized' in argv
        argv = [arg for arg in argv if arg != '--download-authorized']
        with authorized_download(authorized):
            return original_main(argv)

    provider.cmd_build, provider.stitch_mosaic = cmd_build, stitch_mosaic
    provider.fetch_tile, provider.main = fetch_tile, main
    provider._imagery_guarded = True
    return provider
