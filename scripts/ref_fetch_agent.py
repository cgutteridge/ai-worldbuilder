#!/usr/bin/env python3
"""Optional localhost fetch sidecar for reference imagery (Cursor sandbox escape).

NOT required at handoff. Prefer: run aerial_mosaic.py once in Terminal when
a mosaic is missing, then let the agent use on-disk reference/.

This process binds 127.0.0.1 only (on NO_PROXY) so a sandboxed agent can
pull bytes while the sidecar uses the host network. Start it only if you
want agent-driven downloads; never as a per-session chore.

  python3 scripts/ref_fetch_agent.py --world <name>
  python3 scripts/ref_fetch_agent.py --world <name> --health
  python3 scripts/ref_fetch_agent.py --world <name> --get URL [-o PATH]

  from ref_fetch_agent import fetch_bytes          # used by aerial_mosaic
                                                   # (that caller has already selected a world)

Env:
  REF_FETCH_PORT   listen / client port (default 18765)
  REF_FETCH_URL    override base, e.g. http://127.0.0.1:18765
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Mapping
from urllib.parse import urlparse

DEFAULT_PORT = 18765
DEFAULT_UA = 'worldbuilder/ref_fetch_agent (+local build reference)'

# National hosts the sidecar may fetch (SSRF guard). A world adds its own
# tile hosts under ``fetch_hosts`` in config/world.json.
ALLOWED_HOSTS = frozenset({
    'api.kartaview.org',
    'api.openstreetcam.org',
    'openstreetcam.org',
    'www.openstreetcam.org',
    'kartaview.org',
    'www.kartaview.org',
    'www.geograph.org.uk',
    'geograph.org.uk',
})


def base_url() -> str:
    """Return the sidecar base URL.

    @returns: http://127.0.0.1:<port> (or REF_FETCH_URL)
    """
    override = os.environ.get('REF_FETCH_URL', '').strip()
    if override:
        return override.rstrip('/')
    port = int(os.environ.get('REF_FETCH_PORT', DEFAULT_PORT))
    return f'http://127.0.0.1:{port}'


def listen_port() -> int:
    """Port the HTTP server should bind.

    @returns: TCP port
    """
    return int(os.environ.get('REF_FETCH_PORT', DEFAULT_PORT))


def _place_config():
    """Import place config once library paths are on ``sys.path``.

    The sidecar process starts with ``scripts/`` on the path and does not
    select a world. A caller that has already selected one (``fetch_bytes``
    from aerial mosaic) keeps that world; this does not choose one.

    @returns: the ``place_config`` module
    """
    import script_env
    script_env.ensure_import_paths()
    import place_config
    return place_config


def host_allowed(url: str) -> bool:
    """Return whether url's host is on the allowlist.

    National hosts are always allowed. A bound world's ``fetch_hosts`` are
    allowed as well. With no world selected, only the national list applies.

    @param url: absolute http(s) URL
    @returns: True if fetch is permitted
    """
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    if parsed.scheme not in ('http', 'https'):
        return False
    host = (parsed.hostname or '').lower()
    extra = _place_config().extra_fetch_hosts()
    return host in ALLOWED_HOSTS or host in extra


def looks_like_sandbox_proxy_error(exc: BaseException) -> bool:
    """Heuristic: failure is the Cursor allowlist proxy, not the remote host.

    @param exc: exception from urllib
    @returns: True if a sidecar retry is warranted
    """
    text = str(exc).lower()
    needles = (
        'tunnel connection failed',
        '403 forbidden',
        'nodename nor servname',
        'name or service not known',
        'temporary failure in name resolution',
        'proxy',
    )
    return any(n in text for n in needles)



def _imagery_guard(url):
    """Check standalone requests; provider calls inherit their declared pixel plan."""
    import script_env
    script_env.ensure_import_paths()
    from imagery_download import current_download_plan, photo_plan, report_download
    plan = current_download_plan()
    if plan is None:
        plan = photo_plan('reference-imagery', [{'url': url}])
        report_download(plan)
    if urlparse(url).hostname not in plan['host'].split(','):
        raise ValueError('imagery plan host does not match requested image host')
    return plan


def direct_fetch(url: str, headers: Mapping[str, str] | None, timeout: float) -> bytes:
    """Fetch url with the process network (no sidecar).

    @param url: absolute URL
    @param headers: optional request headers
    @param timeout: seconds
    @returns: response body
    """
    if not host_allowed(url):
        raise PermissionError(f'host not allowlisted: {urlparse(url).hostname}')
    _imagery_guard(url)
    hdrs = {'User-Agent': DEFAULT_UA, 'Accept': '*/*'}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, headers=hdrs)
    # Bypass ambient HTTP(S)_PROXY for the allowlisted origin when possible.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout) as resp:
        return resp.read()


def sidecar_fetch(url: str, headers: Mapping[str, str] | None, timeout: float) -> bytes:
    """Fetch url via the localhost sidecar.

    @param url: absolute URL
    @param headers: optional request headers
    @param timeout: seconds
    @returns: response body
    """
    plan = _imagery_guard(url)
    from imagery_download import download_is_authorized
    payload = json.dumps({'url': url, 'headers': dict(headers or {}),
                          'imagery_plan': plan, 'download_authorized': download_is_authorized()}).encode()
    req = urllib.request.Request(
        base_url() + '/v1/fetch',
        data=payload,
        headers={'Content-Type': 'application/json', 'Accept': 'application/octet-stream'},
        method='POST',
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout) as resp:
        return resp.read()


def sidecar_up(timeout: float = 1.5) -> bool:
    """Return True if the sidecar answers /health.

    @param timeout: seconds
    @returns: whether healthy
    """
    try:
        req = urllib.request.Request(base_url() + '/health', headers={'Accept': 'application/json'})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode())
        return bool(data.get('ok'))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
        return False


def fetch_bytes(
    url: str,
    headers: Mapping[str, str] | None = None,
    *,
    timeout: float = 30.0,
    prefer_sidecar: bool | None = None,
) -> bytes:
    """Fetch allowlisted URL: direct first, then localhost sidecar.

    @param url: absolute http(s) URL
    @param headers: optional headers (Referer, User-Agent, …)
    @param timeout: seconds
    @param prefer_sidecar: if True, skip direct; if None, auto (sidecar when up
        and CURSOR sandbox proxy env looks active)
    @returns: response body bytes
    @raises: RuntimeError with start instructions when both paths fail
    """
    if not host_allowed(url):
        raise PermissionError(f'host not allowlisted: {urlparse(url).hostname}')

    _imagery_guard(url)
    sandboxish = bool(os.environ.get('CURSOR_SANDBOX') or os.environ.get('HTTPS_PROXY'))
    use_sidecar_first = prefer_sidecar if prefer_sidecar is not None else (
        sandboxish and sidecar_up()
    )

    errors: list[str] = []
    order = ('sidecar', 'direct') if use_sidecar_first else ('direct', 'sidecar')
    for mode in order:
        try:
            if mode == 'direct':
                return direct_fetch(url, headers, timeout)
            if not sidecar_up():
                errors.append('sidecar: down')
                continue
            return sidecar_fetch(url, headers, timeout)
        except Exception as exc:  # noqa: BLE001 — surface both attempts
            errors.append(f'{mode}: {exc}')
            if mode == 'direct' and not looks_like_sandbox_proxy_error(exc):
                # Remote 404/500 etc. — do not hide behind sidecar retry noise
                # unless sidecar might still help (rare); still try sidecar once.
                pass

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    start = (
        'Cursor sandbox cannot reach Hub. Prefer a one-shot in Terminal:\n'
        f'  cd {root}\n'
        '  python3 shims/aerial_mosaic.py --at X,Z --place PLACE '
        '--dir aerial/… --size 3 --add\n'
        '(Optional sidecar only if you want agent-driven fetches — not at handoff.)\n'
        f'Detail: {"; ".join(errors)}'
    )
    raise RuntimeError(start)


class Handler(BaseHTTPRequestHandler):
    """Minimal JSON/binary fetch API."""

    def log_message(self, fmt: str, *args) -> None:
        """Log to stderr without client host spam reduction issues.

        @param fmt: printf-style format
        @param args: format args
        """
        sys.stderr.write('%s - %s\n' % (self.address_string(), fmt % args))

    def _send(self, code: int, body: bytes, content_type: str) -> None:
        """Write an HTTP response.

        @param code: status
        @param body: bytes
        @param content_type: Content-Type value
        """
        self.send_response(code)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        """Handle /health and /v1/fetch?url=.

        @returns: None
        """
        parsed = urlparse(self.path)
        if parsed.path == '/health':
            body = json.dumps({
                'ok': True,
                'service': 'ref_fetch_agent',
                'allowed_hosts': sorted(ALLOWED_HOSTS),
            }).encode()
            self._send(200, body, 'application/json')
            return
        if parsed.path == '/v1/fetch':
            qs = urllib.parse.parse_qs(parsed.query)
            url = (qs.get('url') or [''])[0]
            try:
                data = direct_fetch(url, None, timeout=60.0)
            except Exception as exc:  # noqa: BLE001
                self._send(400, json.dumps({'ok': False, 'error': str(exc)}).encode(), 'application/json')
                return
            self._send(200, data, 'application/octet-stream')
            return
        self._send(404, b'not found', 'text/plain')

    def do_POST(self) -> None:
        """Handle POST /v1/fetch with JSON body.

        @returns: None
        """
        if urlparse(self.path).path != '/v1/fetch':
            self._send(404, b'not found', 'text/plain')
            return
        length = int(self.headers.get('Content-Length', '0'))
        raw = self.rfile.read(length) if length else b'{}'
        try:
            msg = json.loads(raw.decode() or '{}')
            url = msg['url']
            headers = msg.get('headers') or {}
            from imagery_download import planned_download
            plan = msg.get('imagery_plan')
            if plan is None:
                data = direct_fetch(url, headers, timeout=60.0)
            else:
                from imagery_download import report_download
                report_download(plan, download_authorized=bool(msg.get('download_authorized')))
                with planned_download(plan, bool(msg.get('download_authorized'))):
                    data = direct_fetch(url, headers, timeout=60.0)
        except Exception as exc:  # noqa: BLE001
            self._send(400, json.dumps({'ok': False, 'error': str(exc)}).encode(), 'application/json')
            return
        self._send(200, data, 'application/octet-stream')


def _probe_request() -> tuple[str, dict[str, str]] | None:
    """URL and headers for the world's configured connectivity probe.

    @returns: ``(url, headers)``, or None when ``fetch_probe`` is unset
    """
    probe = _place_config().fetch_probe()
    if probe is None:
        return None
    headers = {'User-Agent': DEFAULT_UA}
    if probe['referer']:
        headers['Referer'] = probe['referer']
    return probe['url'], headers


def probe_host_network() -> tuple[bool, str]:
    """Probe whether this process can reach the world's configured tile host.

    Worlds without ``fetch_probe`` skip the check.

    @returns: (ok, detail)
    """
    request = _probe_request()
    if request is None:
        return True, 'no fetch_probe configured'
    url, headers = request
    try:
        data = direct_fetch(
            url,
            headers,
            timeout=20.0,
        )
        if len(data) > 100 and data[:8] == b'\x89PNG\r\n\x1a\n':
            return True, f'ok ({len(data)} byte PNG)'
        return False, f'non-PNG response ({len(data)} bytes)'
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)


def serve() -> int:
    """Run the sidecar until killed.

    @returns: exit code
    """
    port = listen_port()
    ok, detail = probe_host_network()
    if not ok:
        if '--download-authorized' in detail:
            print(detail, file=sys.stderr)
            return 2
        print(
            'ERROR: this process cannot reach the configured fetch probe\n'
            f'  ({detail})\n'
            'You started the sidecar inside the Cursor agent sandbox.\n'
            'Stop it, then start from macOS Terminal / iTerm instead:\n'
            '  scripts/start-ref-fetch.command <world>\n'
            'or:\n'
            '  python3 scripts/ref_fetch_agent.py --world <name>\n',
            file=sys.stderr,
            flush=True,
        )
        return 3
    server = ThreadingHTTPServer(('127.0.0.1', port), Handler)
    print(
        f'ref_fetch_agent listening on http://127.0.0.1:{port}  (Ctrl+C to stop)\n'
        f'host network: {detail}\n'
        f'health: curl -s http://127.0.0.1:{port}/health\n'
        f'or: scripts/start-ref-fetch.command <world>',
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print('\nstopped', flush=True)
    finally:
        server.server_close()
    return 0


def main(argv: list[str] | None = None) -> int:
    """CLI entry.

    @param argv: args without program name
    @returns: exit code
    """
    import script_env
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    script_env.add_world_arg(p)
    p.add_argument('--health', action='store_true', help='check sidecar and exit')
    p.add_argument(
        '--probe',
        action='store_true',
        help='test whether THIS process can reach the configured fetch probe (no server)',
    )
    p.add_argument('--dry-run', action='store_true', help='describe --get without fetching')
    p.add_argument('--download-authorized', action='store_true')
    p.add_argument('--source', default='reference-imagery', help='imagery source name for --get')
    p.add_argument('--image-size', help='uncompressed WIDTHxHEIGHT for --get')
    p.add_argument('--get', metavar='URL', help='fetch URL (via sidecar if needed) to stdout or -o')
    p.add_argument('-o', '--output', help='write --get bytes to this path')
    p.add_argument('--direct', action='store_true', help='with --get, force process-direct fetch')
    p.add_argument('--port', type=int, help=f'override listen/client port (default {DEFAULT_PORT})')
    args = p.parse_args(argv)
    if args.dry_run and not args.get:
        p.error('--dry-run requires --get')
    script_env.activate_world_from_args(args)
    from imagery_download import authorized_download
    with authorized_download(args.download_authorized):
        return _run_cli(args)


def _run_cli(args):
    """Run the selected sidecar action under the explicit download authorization."""
    if args.port:
        os.environ['REF_FETCH_PORT'] = str(args.port)

    if args.probe:
        ok, detail = probe_host_network()
        print(json.dumps({'ok': ok, 'detail': detail}, indent=2))
        return 0 if ok else 1

    if args.health:
        ok = sidecar_up()
        usable = False
        detail = 'sidecar down'
        if ok:
            # Sidecar may be "up" but sandboxed — probe via a real fetch.
            request = _probe_request()
            if request is None:
                usable = True
                detail = 'no fetch_probe configured'
            else:
                url, headers = request
                try:
                    data = sidecar_fetch(url, headers, timeout=20.0)
                    usable = len(data) > 100 and data[:8] == b'\x89PNG\r\n\x1a\n'
                    detail = f'{len(data)} byte PNG' if usable else 'bad body'
                except Exception as exc:  # noqa: BLE001
                    detail = str(exc)
        print(json.dumps({
            'ok': ok,
            'usable': usable,
            'base': base_url(),
            'detail': detail,
            'hint': None if usable else (
                'Start outside Cursor: scripts/start-ref-fetch.command <world>'
            ),
        }, indent=2))
        return 0 if usable else 1

    if args.get:
        try:
            from imagery_download import photo_plan, planned_download, report_download
            dimensions = tuple(map(int, args.image_size.lower().split('x'))) if args.image_size else None
            if dimensions is not None and (len(dimensions) != 2 or min(dimensions) <= 0):
                raise ValueError('--image-size needs positive WIDTHxHEIGHT')
            plan = photo_plan(args.source, [{'url': args.get}], dimensions=dimensions, output=args.output)
            # Keep binary stdout usable when no output filename is requested.
            from contextlib import redirect_stdout
            with redirect_stdout(sys.stderr):
                report_download(plan, download_authorized=args.download_authorized, dry_run=args.dry_run)
            if args.dry_run:
                return 0
            with planned_download(plan, args.download_authorized):
                data = (
                    direct_fetch(args.get, None, 60.0)
                    if args.direct
                    else fetch_bytes(args.get, timeout=60.0)
                )
        except Exception as exc:  # noqa: BLE001
            print(exc, file=sys.stderr)
            return 2
        if args.output:
            with open(args.output, 'wb') as fh:
                fh.write(data)
            print(f'wrote {args.output} ({len(data)} bytes)', flush=True)
        else:
            sys.stdout.buffer.write(data)
        return 0

    return serve()


if __name__ == '__main__':
    raise SystemExit(main())
