"""Updater tests against a local stand-in for the GitHub releases API."""
import hashlib
import io
import json
import os
import shutil
import sys
import tarfile
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from usx import updater as U  # noqa: E402


def make_release(version: str, extra_members=()) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode='w:gz') as tf:
        def add(name, text):
            data = text.encode()
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))
        top = f'unifi-support-explorer-v{version}'
        add(f'{top}/usx/__init__.py', f"__version__ = '{version}'\nGITHUB_REPO = 'x/y'\n")
        add(f'{top}/usx/__main__.py', 'print("hi")\n')
        add(f'{top}/README.md', 'readme\n')
        for name, text in extra_members:
            add(name, text)
    return buf.getvalue()


class FakeGitHub:
    def __init__(self, version, tarball, sha=None):
        self.files = {}
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                body = outer.files.get(self.path)
                if body is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
        self.httpd = HTTPServer(('127.0.0.1', 0), H)
        base = f'http://127.0.0.1:{self.httpd.server_address[1]}'
        self.base = base
        tag = f'v{version}'
        name = f'unifi-support-explorer-{tag}.tar.gz'
        self.files[f'/dl/{name}'] = tarball
        self.files[f'/dl/{name}.sha256'] = f'{sha or hashlib.sha256(tarball).hexdigest()}  {name}\n'.encode()
        self.files['/repos/x/y/releases/latest'] = json.dumps({
            'tag_name': tag, 'name': tag, 'body': '- new things', 'html_url': f'{base}/r', 'published_at': '2027-01-01',
            'tarball_url': f'{base}/dl/{name}',
            'assets': [{'name': name, 'browser_download_url': f'{base}/dl/{name}'},
                       {'name': name + '.sha256', 'browser_download_url': f'{base}/dl/{name}.sha256'}],
        }).encode()
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class VersionTests(unittest.TestCase):
    def test_ui_version_matches_package(self):
        import re
        from usx import __version__
        js = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'usx', 'static', 'app.js'),
                  encoding='utf-8').read()
        m = re.search(r"const UI_VERSION = '([^']+)'", js)
        self.assertIsNotNone(m)
        self.assertEqual(m.group(1), __version__, 'bump UI_VERSION in usx/static/app.js together with usx/__init__.py')

    def test_disk_version(self):
        from usx import __version__
        self.assertEqual(U.disk_version(), __version__)

    def test_ordering(self):
        self.assertTrue(U.is_newer('1.0.1', '1.0.0'))
        self.assertTrue(U.is_newer('v1.10.0', '1.9.9'))
        self.assertTrue(U.is_newer('1.2.0', '1.2.0-rc1'))
        self.assertFalse(U.is_newer('1.0.0', '1.0.0'))
        self.assertFalse(U.is_newer('0.9.0', '1.0.0'))
        self.assertFalse(U.is_newer('garbage', '1.0.0'))


class ManagedInstallTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.env = dict(os.environ)
        os.environ['USX_UPDATE_REPO'] = 'x/y'

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)
        os.environ.clear()
        os.environ.update(self.env)

    def test_check_and_install(self):
        gh = FakeGitHub('9.9.9', make_release('9.9.9'))
        try:
            os.environ['USX_UPDATE_API'] = gh.base
            os.environ['USX_INSTALL_ROOT'] = os.path.join(self.tmp, 'app')
            up = U.Updater(os.path.join(self.tmp, 'settings.json'))
            st = up.check(force=True)
            self.assertIsNone(st['error'])
            self.assertTrue(st['update_available'])
            self.assertEqual(st['mode'], 'managed')
            self.assertTrue(st['can_install'])
            restarted = threading.Event()
            after = up.install_and_restart(restarted.set)
            if os.name == 'nt':
                # Windows cannot replace a running process: the update installs, then asks for a restart
                self.assertEqual(after['state'], 'installed')
                self.assertIn('start it again', after['message'])
                self.assertFalse(restarted.wait(1.5))
            else:
                self.assertTrue(restarted.wait(5))
            cur = os.path.realpath(os.path.join(self.tmp, 'app', 'current'))
            self.assertEqual(os.path.basename(cur), 'v9.9.9')
            self.assertTrue(os.path.exists(os.path.join(cur, 'usx', '__main__.py')))
            self.assertTrue(os.path.exists(os.path.join(cur, '.usx-managed')))
        finally:
            gh.close()

    def test_checksum_mismatch_is_refused(self):
        gh = FakeGitHub('9.9.9', make_release('9.9.9'), sha='0' * 64)
        try:
            os.environ['USX_UPDATE_API'] = gh.base
            latest = U.fetch_latest()
            with self.assertRaisesRegex(RuntimeError, 'checksum'):
                U.install_release(latest, os.path.join(self.tmp, 'app'))
            self.assertFalse(os.path.exists(os.path.join(self.tmp, 'app', 'current')))
        finally:
            gh.close()

    def test_path_traversal_members_are_skipped(self):
        tb = make_release('9.9.9', extra_members=[('../../evil.txt', 'x'), ('/abs.txt', 'x')])
        gh = FakeGitHub('9.9.9', tb)
        try:
            os.environ['USX_UPDATE_API'] = gh.base
            U.install_release(U.fetch_latest(), os.path.join(self.tmp, 'app'))
            self.assertFalse(os.path.exists(os.path.join(self.tmp, 'evil.txt')))
            self.assertFalse(os.path.exists(os.path.join(os.path.dirname(self.tmp), 'evil.txt')))
        finally:
            gh.close()

    def test_auto_update_setting_persists(self):
        p = os.path.join(self.tmp, 'settings.json')
        U.Updater(p).save_settings(auto_update=True)
        self.assertTrue(U.Updater(p).status()['auto_update'])

    def test_offline_check_reports_error(self):
        os.environ['USX_UPDATE_API'] = 'http://127.0.0.1:9'
        st = U.Updater(os.path.join(self.tmp, 's.json')).check(force=True)
        self.assertIn('update check failed', st['error'])
        self.assertFalse(st['update_available'])


if __name__ == '__main__':
    unittest.main()
