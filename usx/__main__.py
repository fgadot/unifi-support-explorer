"""UniFi Support Explorer — command line.

  python3 -m usx [BUNDLE]          index the bundle if needed, then open the web UI
  python3 -m usx index BUNDLE      only build (or refresh) the index
  python3 -m usx serve             open the web UI on bundles already indexed
  python3 -m usx list              list indexed bundles
  python3 -m usx update            install the latest release from GitHub (when installed by the installer, git or pip)
  python3 -m usx --version

BUNDLE is an extracted support folder or the original support-XXXX-....tgz file.
"""
from __future__ import annotations

import argparse
import os
import sys
import threading
import webbrowser


def main(argv=None):
    from . import __version__, indexer, server, updater

    ap = argparse.ArgumentParser(prog='usx', description='UniFi Support Explorer')
    ap.add_argument('cmd_or_bundle', nargs='?', help='index | serve | list | update | path to a support bundle')
    ap.add_argument('bundle', nargs='?', help='path to a support bundle (with the index command)')
    ap.add_argument('--version', action='version', version=f'UniFi Support Explorer {__version__}')
    ap.add_argument('--port', type=int, default=int(os.environ.get('USX_PORT') or 8765))
    ap.add_argument('--host', default=os.environ.get('USX_HOST') or '127.0.0.1',
                    help='address to listen on (default 127.0.0.1; the Docker image uses 0.0.0.0)')
    ap.add_argument('--cache', default=None, help='cache folder (default: ~/Library/Caches/unifi-support-explorer)')
    ap.add_argument('--workers', type=int, default=None, help='parser processes (default: CPU count - 1)')
    ap.add_argument('--reindex', action='store_true', help='rebuild the index even if it is up to date')
    ap.add_argument('--no-browser', action='store_true', help='do not open a browser window')
    a = ap.parse_args(argv)

    cache_root = a.cache or indexer.default_cache_root()
    os.makedirs(cache_root, exist_ok=True)
    cmd = a.cmd_or_bundle
    bundle = None
    if cmd in ('index', 'serve', 'list', 'update'):
        bundle = a.bundle
    elif cmd:
        bundle, cmd = cmd, 'open'
    else:
        cmd = 'serve'

    if cmd == 'list':
        for b in server.list_bundles(cache_root):
            print(f"{b['key']}\n    {b['source']}\n    {b['records']:,} records, indexed {b['indexed_at_str']}")
        return 0

    if cmd == 'update':
        up = updater.Updater(os.path.join(cache_root, 'settings.json'))
        st = up.check(force=True)
        if st['error']:
            print(st['error'])
            return 1
        print(f"installed {st['version']} · latest {st['latest']['version']} · install mode: {st['mode']}")
        if not st['update_available']:
            print('Already up to date.')
            return 0
        if not st['can_install']:
            print(st['instructions'] or 'This install cannot update itself.')
            return 1
        up.install_and_restart(lambda: None)
        print(f"Installed {st['latest']['tag']}. Restart UniFi Support Explorer to use it.")
        return 0

    if cmd == 'index':
        if not bundle:
            ap.error('index needs a bundle path')
        indexer.index_bundle(bundle, cache_root, workers=a.workers, force=a.reindex)
        return 0

    current = None
    if cmd == 'open':
        current = indexer.index_bundle(bundle, cache_root, workers=a.workers, force=a.reindex)

    app = server.App(cache_root, current_dir=current, workers=a.workers)
    httpd = server.make_server(app, a.host, a.port)
    shown = '127.0.0.1' if a.host in ('0.0.0.0', '::') else a.host
    url = f'http://{shown}:{httpd.server_address[1]}/'
    print(f'\nUniFi Support Explorer {__version__} running at {url}  (Ctrl+C to stop)')
    app.updater.background(updater.restart_process)
    if not a.no_browser and os.environ.get('USX_NO_BROWSER') != '1':
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print('\nStopped.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
