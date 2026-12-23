"""Local web server: JSON API + static single-page UI."""
from __future__ import annotations

import glob
import gzip
import json
import mimetypes
import os
import re
import shutil
import sqlite3
import threading
import time
import traceback
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import __version__
from . import catalog
from . import db as D
from . import indexer
from .store import BadRequest, Bundle
from .updater import Updater, restart_process

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static')
ALLOWED_HOSTS = {'127.0.0.1', 'localhost', '[::1]'}
# extra host names the UI may be reached by (e.g. a NAS running the Docker image): comma list, or * for any
EXTRA_HOSTS = {h.strip().lower() for h in os.environ.get('USX_ALLOWED_HOSTS', '').split(',') if h.strip()}
MAX_UPLOAD = 20 * 1024 ** 3
UPLOAD_EXT = r'\.(tgz|tar\.gz|tar|zip|tar\.zst|tzst|tar\.xz|txz|tar\.bz2|tbz2?|gz|zst|xz|bz2)$'


def list_bundles(cache_root: str) -> list[dict]:
    out = []
    for d in sorted(glob.glob(os.path.join(cache_root, '*'))):
        p = os.path.join(d, 'index.db')
        if d.endswith('.building') or not os.path.exists(p):
            continue
        try:
            con = sqlite3.connect(f'file:{p}?mode=ro', uri=True)
            meta = {k: v for k, v in con.execute('SELECT k, v FROM meta')}
            con.close()
        except sqlite3.Error:
            continue
        if meta.get('complete') != '1':
            continue
        ia = int(meta.get('indexed_at') or 0)
        out.append({
            'key': os.path.basename(d), 'dir': d, 'name': meta.get('bundle_name'), 'source': meta.get('source'),
            'source_exists': os.path.exists(meta.get('source') or ''),
            'records': int(meta.get('records') or 0), 'indexed_at': ia,
            'indexed_at_str': datetime.fromtimestamp(ia).strftime('%Y-%m-%d %H:%M') if ia else '?',
            'capture_ms': int(meta['capture_us']) // 1000 if meta.get('capture_us') else None,
            'stale': meta.get('schema') != D.SCHEMA_VERSION,
            'size_mb': round(sum(os.path.getsize(os.path.join(r, f)) for r, _, fs in os.walk(d) for f in fs) / 1e6),
        })
    out.sort(key=lambda b: -(b['capture_ms'] or 0))
    return out


class App:
    def __init__(self, cache_root: str, current_dir: str | None = None, workers=None):
        self.cache_root = cache_root
        self.workers = workers
        self.bundle: Bundle | None = None
        self.lock = threading.Lock()
        self.indexing: dict = {'running': False}
        self.updater = Updater(os.path.join(cache_root, 'settings.json'), busy=lambda: bool(self.indexing.get('running')))
        if current_dir:
            self.bundle = Bundle(current_dir)
        else:
            last = self.updater.settings.get('last_bundle')
            bs = [b for b in list_bundles(cache_root) if not b['stale']]
            pick = next((b for b in bs if b['key'] == last), bs[0] if bs else None)
            if pick:
                self.bundle = Bundle(pick['dir'])

    def remember(self):
        if self.bundle:
            try:
                self.updater.save_settings(last_bundle=os.path.basename(self.bundle.dir))
            except OSError:
                pass

    def upload_dir(self):
        d = os.path.join(self.cache_root, 'uploads')
        os.makedirs(d, exist_ok=True)
        return d

    def select(self, key: str):
        d = os.path.join(self.cache_root, os.path.basename(key))
        if not os.path.exists(os.path.join(d, 'index.db')):
            raise BadRequest('unknown bundle')
        with self.lock:
            if self.bundle is not None:
                self.bundle.close()
            self.bundle = Bundle(d)
        self.remember()

    def remove(self, key: str):
        """Delete a cached index (never the support bundle itself)."""
        root = os.path.abspath(self.cache_root)
        d = os.path.abspath(os.path.join(root, os.path.basename(key or '')))
        if os.path.dirname(d) != root or not os.path.exists(os.path.join(d, 'index.db')):
            raise BadRequest('unknown bundle')
        if self.indexing.get('running'):
            raise BadRequest('wait for indexing to finish')
        source = None
        try:
            con = sqlite3.connect(f'file:{os.path.join(d, "index.db")}?mode=ro', uri=True)
            source = D.get_meta(con, 'source')
            con.close()
        except sqlite3.Error:
            pass
        with self.lock:
            if self.bundle and os.path.abspath(self.bundle.dir) == d:
                old, self.bundle = self.bundle, None
                old.close()
        shutil.rmtree(d)
        # a bundle that was uploaded through the browser lives in the cache too: remove it with its index
        up = os.path.abspath(self.upload_dir())
        if source and os.path.abspath(source).startswith(up + os.sep) and os.path.exists(source):
            if os.path.isdir(source):
                shutil.rmtree(source)
            else:
                os.remove(source)

    def start_index(self, path: str, force=False):
        path = os.path.abspath(os.path.expanduser(path.strip()))
        if not os.path.exists(path):
            raise BadRequest(f'path not found: {path}')
        if self.indexing.get('running'):
            raise BadRequest('another bundle is being indexed')
        done = None if force else indexer.is_indexed(path, self.cache_root)
        if done:
            self.select(os.path.basename(done))
            return {'switched': True}
        target = os.path.abspath(indexer.bundle_dir(path, self.cache_root))
        with self.lock:
            if self.bundle and os.path.abspath(self.bundle.dir) == target:
                old, self.bundle = self.bundle, None      # rebuilding the open bundle: let go of its files first
                old.close()
        status = {'running': True, 'path': path, 'phase': 'starting', 'percent': 0, 'log': [], 'started': time.time()}
        self.indexing = status

        def log(msg):
            status['log'] = (status['log'] + [msg])[-200:]

        def run():
            try:
                out = indexer.index_bundle(path, self.cache_root, workers=self.workers, log=log, status=status,
                                           force=force)
                with self.lock:
                    self.bundle = Bundle(out)
                self.remember()
                status.update(running=False, phase='done', percent=100, key=os.path.basename(out))
            except Exception as e:  # report to the UI
                status.update(running=False, phase='failed', error=str(e), trace=traceback.format_exc()[-2000:])
        threading.Thread(target=run, daemon=True).start()
        return {'started': True}

    def suggest_paths(self) -> list[dict]:
        out = []
        dirs = os.environ.get('USX_BUNDLE_DIRS')
        bases = [os.path.expanduser(x) for x in dirs.split(os.pathsep)] if dirs else \
            [os.path.expanduser('~/Downloads'), os.path.expanduser('~/Desktop')]
        bases.append(self.upload_dir())
        for base in bases:
            for p in glob.glob(os.path.join(base, 'support-*')):
                if os.path.isdir(p) or re.search(r'\.(tgz|tar\.gz|zip|tar)$', p):
                    try:
                        st = os.stat(p)
                    except OSError:
                        continue
                    out.append({'path': p, 'name': os.path.basename(p), 'dir': os.path.isdir(p),
                                'mtime': int(st.st_mtime), 'size_mb': round(st.st_size / 1e6)
                                if not os.path.isdir(p) else None})
        out.sort(key=lambda x: -x['mtime'])
        return out[:40]


def make_handler(app: App):
    class Handler(BaseHTTPRequestHandler):
        server_version = 'usx/1.0'
        protocol_version = 'HTTP/1.1'

        def log_message(self, fmt, *args):  # quiet
            pass

        # ---------------------------------------------------------- helpers
        def _host_ok(self):
            """Reject other host names (DNS-rebinding protection); USX_ALLOWED_HOSTS adds more."""
            host = (self.headers.get('Host') or '').strip().lower()
            if host.startswith('['):                       # [::1]:8765
                host = host[:host.find(']') + 1]
            else:
                host = host.rsplit(':', 1)[0]
            return (host in ALLOWED_HOSTS or host == self.server.server_address[0]
                    or '*' in EXTRA_HOSTS or host in EXTRA_HOSTS)

        def _send(self, status, body: bytes, ctype='application/json; charset=utf-8', extra=None):
            gz = len(body) > 1024 and 'gzip' in (self.headers.get('Accept-Encoding') or '') \
                and (ctype.startswith('application/json') or ctype.startswith('text/'))
            if gz:
                body = gzip.compress(body, 5)
            self.send_response(status)
            self.send_header('Content-Type', ctype)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            if gz:
                self.send_header('Content-Encoding', 'gzip')
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != 'HEAD':
                self.wfile.write(body)

        def _json(self, obj, status=200):
            self._send(status, json.dumps(obj, default=str, separators=(',', ':')).encode())

        def _err(self, status, msg):
            self._json({'error': msg}, status)

        def _bundle(self) -> Bundle:
            b = app.bundle
            if b is None:
                raise BadRequest('no bundle loaded')
            return b

        # ---------------------------------------------------------- routing
        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            if not self._host_ok():
                return self._err(403, 'forbidden host')
            u = urlparse(self.path)
            q = {k: v[-1] for k, v in parse_qs(u.query).items()}
            path = u.path
            try:
                if path == '/' or path == '/index.html':
                    return self._static('index.html')
                if path.startswith('/static/'):
                    return self._static(path[len('/static/'):])
                if path.startswith('/api/'):
                    return self._api_get(path[5:], q)
                return self._err(404, 'not found')
            except BadRequest as e:
                return self._err(400, str(e))
            except (BrokenPipeError, ConnectionResetError):
                return
            except Exception as e:
                traceback.print_exc()
                return self._err(500, f'{type(e).__name__}: {e}')

        def do_POST(self):
            if not self._host_ok():
                return self._err(403, 'forbidden host')
            if urlparse(self.path).path == '/api/upload':
                try:
                    return self._upload()
                except BadRequest as e:
                    return self._err(400, str(e))
            if not (self.headers.get('Content-Type') or '').startswith('application/json'):
                return self._err(415, 'JSON body required')
            n = int(self.headers.get('Content-Length') or 0)
            try:
                body = json.loads(self.rfile.read(n) or b'{}')
            except ValueError:
                return self._err(400, 'bad JSON')
            path = urlparse(self.path).path
            try:
                if path == '/api/bundles/open':
                    return self._json(app.start_index(body.get('path', ''), bool(body.get('force'))))
                if path == '/api/restart':
                    if app.indexing.get('running'):
                        raise BadRequest('a bundle is being indexed; restart when it is done')
                    threading.Timer(0.6, restart_process).start()
                    return self._json({'restarting': True})
                if path == '/api/update/check':
                    return self._json(app.updater.check(force=True))
                if path == '/api/update/install':
                    try:
                        return self._json(app.updater.install_and_restart(restart_process))
                    except RuntimeError as e:
                        raise BadRequest(str(e))
                if path == '/api/settings':
                    if 'auto_update' in body:
                        app.updater.save_settings(auto_update=bool(body['auto_update']))
                    if 'check' in body:
                        app.updater.save_settings(check=bool(body['check']))
                    return self._json(app.updater.status())
                if path == '/api/bundles/remove':
                    app.remove(body.get('key', ''))
                    return self._json({'ok': True})
                if path == '/api/bundles/select':
                    app.select(body.get('key', ''))
                    return self._json({'ok': True})
                return self._err(404, 'not found')
            except BadRequest as e:
                return self._err(400, str(e))
            except Exception as e:
                traceback.print_exc()
                return self._err(500, f'{type(e).__name__}: {e}')

        def _upload(self):
            """Raw request body = the support file (sent as application/octet-stream, so other sites cannot post it)."""
            if not (self.headers.get('Content-Type') or '').startswith('application/octet-stream'):
                raise BadRequest('send the file as application/octet-stream')
            q = {k: v[-1] for k, v in parse_qs(urlparse(self.path).query).items()}
            name = re.sub(r'[^A-Za-z0-9._-]+', '_', os.path.basename(q.get('name') or 'support.tgz'))[:120]
            if not re.search(UPLOAD_EXT, name, re.I):
                raise BadRequest('expected a compressed support file: .tgz .tar.gz .tar .zip .tar.zst .tar.xz '
                                 '.tar.bz2 (or .gz / .zst / .xz / .bz2 holding a tar)')
            n = int(self.headers.get('Content-Length') or 0)
            if n <= 0 or n > MAX_UPLOAD:
                raise BadRequest('missing or oversized upload')
            if app.indexing.get('running'):        # say so before receiving gigabytes we cannot use yet
                self.close_connection = True
                raise BadRequest('another bundle is being indexed — upload again when it is done')
            dest = os.path.join(app.upload_dir(), name)
            tmp = dest + '.part'
            left = n
            with open(tmp, 'wb') as out:
                while left > 0:
                    chunk = self.rfile.read(min(4 * 1024 * 1024, left))
                    if not chunk:
                        break
                    out.write(chunk)
                    left -= len(chunk)
            if left:
                os.remove(tmp)
                raise BadRequest('upload interrupted')
            with open(tmp, 'rb') as fh:
                head = fh.read(1024)
            kind = catalog.sniff(head)
            if kind in catalog.COMPRESSORS:
                inner = catalog.decompress_head(kind, path=tmp)
                kind = 'tar' if len(inner) >= 262 and inner[257:262] == b'ustar' else \
                    ('zip' if inner[:4] == b'PK\x03\x04' else None)
            if kind not in ('tar', 'zip'):
                os.remove(tmp)
                raise BadRequest('that file is not an archive this app can open (expected tar or zip, '
                                 'optionally gzip / zstd / xz / bzip2 compressed)')
            os.replace(tmp, dest)
            return self._json(app.start_index(dest))

        def _static(self, rel):
            p = os.path.normpath(os.path.join(STATIC, rel))
            if not p.startswith(STATIC + os.sep) or not os.path.isfile(p):
                return self._err(404, 'not found')
            ctype = mimetypes.guess_type(p)[0] or 'application/octet-stream'
            if ctype.startswith('text/') or ctype in ('application/javascript',):
                ctype += '; charset=utf-8'
            with open(p, 'rb') as fh:
                self._send(200, fh.read(), ctype)

        def _api_get(self, route, q):
            if route == 'bundles':
                cur = app.bundle
                return self._json({'bundles': list_bundles(app.cache_root),
                                   'current': os.path.basename(cur.dir) if cur else None,
                                   'indexing': {k: v for k, v in app.indexing.items() if k != 'trace'},
                                   'suggest': app.suggest_paths(), 'cache_root': app.cache_root})
            if route == 'indexing':
                return self._json(app.indexing)
            if route == 'version':
                return self._json(app.updater.status())
            b = self._bundle()
            if route == 'overview':
                return self._json(b.overview())
            if route == 'devices':
                return self._json({'devices': b.device_list()})
            m = re.fullmatch(r'devices/(\d+)', route)
            if m:
                return self._json(b.device_detail(int(m.group(1))))
            if route == 'search':
                return self._json(b.search(q))
            if route == 'histogram':
                return self._json(b.histogram(q))
            if route == 'context':
                return self._json(b.context(int(q['rid']), int(q.get('before', 40)), int(q.get('after', 40))))
            if route == 'sources':
                return self._json(b.source_list())
            if route == 'names':
                n = b.names()
                return self._json({'masked': n['masked'], 'stats': n['stats']})
            if route == 'incident':
                from . import incident as INC
                if not q.get('at'):
                    raise BadRequest('give the time of the incident (at=…)')
                return self._json(INC.investigate(b, int(q['at']), int(q.get('win') or 900000), q.get('door') or None,
                                                  int(q['device']) if q.get('device') else None))
            if route == 'incidents':
                from . import incident as INC
                return self._json({'candidates': INC.candidates(b, int(q.get('limit') or 80))})
            if route == 'access/info':
                return self._json(b.access().info())
            if route == 'access/events':
                return self._json(b.access().events(q))
            if route == 'access/summary':
                return self._json(b.access().summary(q))
            m = re.fullmatch(r'access/event/(\d+)', route)
            if m:
                try:
                    return self._json(b.access().event(int(m.group(1))))
                except KeyError:
                    raise BadRequest('no such event')
            if route == 'signatures':
                return self._json(b.signatures(q))
            if route == 'crashes':
                return self._json({'files': b.crash_files()})
            if route == 'meta':
                return self._json({'meta': {k: v for k, v in b.meta.items() if k != 'catalog_errors' and v is not None},
                                   'console_tz': b.console_tz, 'ts_min': b.ts_min, 'ts_max': b.ts_max,
                                   'devices': [{'id': d['id'], 'name': d['name'], 'type': d['type'],
                                                'mac': d['mac']} for d in b.devices.values()]})
            if route == 'files/search':
                return self._json({'files': b.file_search(q.get('q', ''))})
            if route == 'files/children':
                return self._json({'children': b.file_children(int(q['parent']) if q.get('parent') else None)})
            m = re.fullmatch(r'files/(\d+)(?:/(lines|raw|find|hex|stats))?', route)
            if m:
                fid, sub = int(m.group(1)), m.group(2)
                if sub is None:
                    return self._json(b.file_info(fid))
                if sub == 'lines':
                    return self._json(b.file_lines(fid, int(q.get('start', 1)), int(q.get('count', 500))))
                if sub == 'find':
                    return self._json(b.file_find(fid, q.get('q', ''), int(q.get('start', 1))))
                if sub == 'hex':
                    return self._json(b.file_hex(fid, int(q.get('offset', 0)), int(q.get('length', 4096))))
                if sub == 'stats':
                    return self._json(b.subtree_stats(fid))
                if sub == 'raw':
                    return self._raw(b, fid)
            return self._err(404, f'unknown endpoint — this server runs version {__version__}; if the page is newer, '
                                  f'restart the app so it loads the new code')

        def _raw(self, b: Bundle, fid: int):
            f = b.files.get(fid)
            p = b.content_path(f) if f else None
            if not p or not os.path.exists(p):
                raise BadRequest('content not available')
            size = os.path.getsize(p)
            name = re.sub(r'[^A-Za-z0-9._-]+', '_', f['name'])
            if f.get('enc') and name.endswith(('.gz', '.zst', '.xz', '.bz2')):
                name = name.rsplit('.', 1)[0]
            self.send_response(200)
            self.send_header('Content-Type', 'application/octet-stream')
            self.send_header('Content-Length', str(size))
            self.send_header('Content-Disposition', f'attachment; filename="{name}"')
            self.end_headers()
            with open(p, 'rb') as fh:
                while True:
                    chunk = fh.read(1024 * 1024)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
    return Handler


def make_server(app: App, host='127.0.0.1', port=8765) -> ThreadingHTTPServer:
    handler = make_handler(app)
    for p in [port] + list(range(port + 1, port + 20)):
        try:
            httpd = ThreadingHTTPServer((host, p), handler)
            httpd.daemon_threads = True
            return httpd
        except OSError:
            continue
    httpd = ThreadingHTTPServer((host, 0), handler)
    httpd.daemon_threads = True
    return httpd
