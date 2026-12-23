"""Self-update from GitHub Releases.

How the new version gets installed depends on how this copy was installed:

  managed  one-line installer or Docker: releases unpack into <root>/versions/<tag>, <root>/current points at
           the active one (USX_INSTALL_ROOT names <root>). Switching is atomic and the previous version is kept.
  git      a git clone: fast-forward to the release tag.
  pip      pip / pipx: pip install --upgrade from the release.
  manual   anything else: the UI shows where to download.

After installing, the server re-executes itself (through USX_LAUNCHER when a launcher script started it), so
the new code is running a second later. Only GitHub is contacted, with no data about the user or the bundles.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.request

from . import GITHUB_REPO, __version__

CHECK_EVERY = 6 * 3600
APP_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def repo() -> str:
    return os.environ.get('USX_UPDATE_REPO') or GITHUB_REPO


def api_base() -> str:
    return (os.environ.get('USX_UPDATE_API') or 'https://api.github.com').rstrip('/')


def parse_version(v: str) -> tuple:
    m = re.match(r'^v?(\d+)\.(\d+)\.(\d+)(?:[-.]?([0-9A-Za-z.]+))?$', (v or '').strip())
    if not m:
        return (0, 0, 0, '')
    pre = m.group(4) or ''
    # a release sorts after its own pre-releases: 1.2.0 > 1.2.0-rc1
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)), '~' if not pre else pre)


def is_newer(candidate: str, current: str = __version__) -> bool:
    return parse_version(candidate) > parse_version(current)


def install_mode() -> str:
    if os.environ.get('USX_INSTALL_ROOT'):
        return 'managed'
    if os.path.isdir(os.path.join(APP_ROOT, '.git')):
        return 'git'
    if 'site-packages' in os.path.abspath(__file__) or 'dist-packages' in os.path.abspath(__file__):
        return 'pip'
    return 'manual'


CA_BUNDLES = ['/etc/ssl/cert.pem', '/etc/ssl/certs/ca-certificates.crt', '/etc/pki/tls/certs/ca-bundle.crt',
              '/opt/homebrew/etc/ca-certificates/cert.pem', '/usr/local/etc/ca-certificates/cert.pem',
              '/opt/homebrew/etc/openssl@3/cert.pem', '/usr/local/etc/openssl@3/cert.pem']


def _ssl_contexts():
    """Default trust store first; then the OS bundle, for Pythons that ship without one (python.org builds on
    macOS until 'Install Certificates' is run). Certificates are always verified."""
    yield None
    try:
        import certifi  # type: ignore
        yield ssl.create_default_context(cafile=certifi.where())
    except Exception:
        pass
    for path in CA_BUNDLES:
        if os.path.exists(path):
            try:
                yield ssl.create_default_context(cafile=path)
            except (OSError, ssl.SSLError):
                continue


def _get(url: str, accept='application/vnd.github+json', timeout=20) -> bytes:
    req = urllib.request.Request(url, headers={'User-Agent': f'unifi-support-explorer/{__version__}', 'Accept': accept})
    last = None
    for ctx in _ssl_contexts():
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
                return r.read()
        except urllib.error.URLError as e:
            if not isinstance(getattr(e, 'reason', None), ssl.SSLCertVerificationError):
                raise
            last = e
    raise last


def fetch_latest() -> dict:
    data = json.loads(_get(f'{api_base()}/repos/{repo()}/releases/latest'))
    tag = data['tag_name']
    asset = sha = None
    for a in data.get('assets', []):
        if a['name'] == f'unifi-support-explorer-{tag}.tar.gz':
            asset = a['browser_download_url']
        elif a['name'] == f'unifi-support-explorer-{tag}.tar.gz.sha256':
            sha = a['browser_download_url']
    return {'tag': tag, 'version': tag.lstrip('v'), 'name': data.get('name') or tag,
            'notes': (data.get('body') or '')[:20000], 'url': data.get('html_url'),
            'published_at': data.get('published_at'), 'asset': asset or data.get('tarball_url'),
            'sha256_url': sha}


class Updater:
    def __init__(self, settings_path: str, busy=lambda: False):
        self.settings_path = settings_path
        self.busy = busy                       # returns True while something must not be interrupted
        self.lock = threading.Lock()
        self.latest: dict | None = None
        self.last_check = 0.0
        self.error: str | None = None
        self.state = 'idle'                    # idle | checking | installing | restarting | failed
        self.message = ''
        self.settings = self._load()
        # the last answer from GitHub survives restarts, so the UI knows right away whether it is up to date
        cached = self.settings.get('last_result') or {}
        if cached.get('latest') and cached.get('checked'):
            self.latest = cached['latest']
            self.last_check = float(cached['checked'])

    # ------------------------------------------------------------------ settings
    def _load(self) -> dict:
        try:
            with open(self.settings_path, encoding='utf-8') as fh:
                return json.load(fh)
        except (OSError, ValueError):
            return {}

    def save_settings(self, **kw):
        self.settings.update(kw)
        os.makedirs(os.path.dirname(self.settings_path), exist_ok=True)
        tmp = self.settings_path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as fh:
            json.dump(self.settings, fh, indent=2)
        os.replace(tmp, self.settings_path)

    @property
    def enabled(self) -> bool:
        return os.environ.get('USX_UPDATE_CHECK', '1') != '0' and self.settings.get('check', True)

    # ------------------------------------------------------------------ status
    def status(self) -> dict:
        mode = install_mode()
        latest = self.latest
        avail = bool(latest and is_newer(latest['version']))
        return {
            'version': __version__, 'mode': mode, 'repo': repo(), 'check_enabled': self.enabled,
            'auto_update': bool(self.settings.get('auto_update')), 'state': self.state, 'message': self.message,
            'error': self.error, 'last_check': int(self.last_check) or None, 'latest': latest,
            'update_available': avail, 'can_install': avail and mode in ('managed', 'git', 'pip'),
            'instructions': self.instructions(mode, latest),
            'disk_version': disk_version(),
        }

    @staticmethod
    def instructions(mode, latest):
        tag = latest['tag'] if latest else 'the latest release'
        if mode == 'manual':
            return (f'This copy was not installed by the installer, git or pip, so it cannot replace itself. '
                    f'Download {tag} from https://github.com/{repo()}/releases or reinstall with the one-line installer.')
        return None

    # ------------------------------------------------------------------ check
    def check(self, force=False) -> dict:
        if not force and (not self.enabled or time.time() - self.last_check < CHECK_EVERY):
            return self.status()
        with self.lock:
            self.state, self.error = 'checking', None
            try:
                self.latest = fetch_latest()
                self.last_check = time.time()
                try:
                    self.save_settings(last_result={'latest': self.latest, 'checked': self.last_check})
                except OSError:
                    pass
            except Exception as e:  # offline, rate-limited, no release yet
                self.error = f'update check failed: {e}'
                self.last_check = time.time()
            finally:
                self.state = 'idle'
        return self.status()

    def background(self, restart_cb):
        """Check now and every few hours; install by itself when the user turned auto-update on."""
        def loop():
            time.sleep(5)
            while True:
                try:
                    st = self.check()
                    if st['can_install'] and self.settings.get('auto_update') and not self.busy():
                        self.install_and_restart(restart_cb)
                except Exception as e:  # never let the updater take the app down
                    self.error = str(e)
                time.sleep(600)
        threading.Thread(target=loop, daemon=True, name='usx-updater').start()

    # ------------------------------------------------------------------ install
    def install_and_restart(self, restart_cb) -> dict:
        if self.busy():
            raise RuntimeError('a bundle is being indexed; try again when it is done')
        if not self.latest:
            self.check(force=True)
        latest = self.latest
        if not latest or not is_newer(latest['version']):
            raise RuntimeError('already up to date')
        mode = install_mode()
        with self.lock:
            self.state, self.error, self.message = 'installing', None, f'installing {latest["tag"]}…'
            try:
                if mode == 'managed':
                    self._install_managed(latest)
                elif mode == 'git':
                    self._install_git(latest)
                elif mode == 'pip':
                    self._install_pip(latest)
                else:
                    raise RuntimeError(self.instructions(mode, latest))
            except Exception as e:
                self.state, self.error = 'failed', f'install failed: {e}'
                raise
            if os.name == 'nt':
                # Windows cannot replace a running process in place: the user starts the app again
                self.state, self.message = 'installed', f'{latest["tag"]} installed — close UniFi Support Explorer and start it again'
                return self.status()
            self.state, self.message = 'restarting', f'{latest["tag"]} installed, restarting…'
        threading.Timer(0.8, restart_cb).start()
        return self.status()

    def _install_managed(self, latest):
        root = os.path.abspath(os.environ['USX_INSTALL_ROOT'])
        install_release(latest, root)

    def _install_git(self, latest):
        def git(*a):
            return subprocess.run(['git', '-C', APP_ROOT, *a], capture_output=True, text=True, timeout=300)
        if git('status', '--porcelain', '--untracked-files=no').stdout.strip():
            raise RuntimeError('the git checkout has local changes; commit or stash them first')
        r = git('fetch', '--tags', '--quiet', 'origin')
        if r.returncode:
            raise RuntimeError(r.stderr.strip() or 'git fetch failed')
        r = git('merge', '--ff-only', '--quiet', latest['tag'])
        if r.returncode:
            r = git('checkout', '--quiet', latest['tag'])
            if r.returncode:
                raise RuntimeError(r.stderr.strip() or 'git checkout failed')

    def _install_pip(self, latest):
        url = f'https://github.com/{repo()}/archive/refs/tags/{latest["tag"]}.tar.gz'
        r = subprocess.run([sys.executable, '-m', 'pip', 'install', '--upgrade', '--quiet', url],
                           capture_output=True, text=True, timeout=900)
        if r.returncode:
            raise RuntimeError((r.stderr or r.stdout).strip()[-600:] or 'pip failed')


# ---------------------------------------------------------------------- managed installs
def _safe_members(tf: tarfile.TarFile):
    for m in tf.getmembers():
        name = m.name
        if name.startswith('/') or '..' in name.split('/') or m.issym() or m.islnk() or m.isdev():
            continue
        yield m


def install_release(latest: dict, root: str) -> str:
    """Download, verify and unpack a release into <root>/versions/<tag>, then point <root>/current at it."""
    data = _get(latest['asset'], accept='application/octet-stream', timeout=300)
    if latest.get('sha256_url'):
        want = _get(latest['sha256_url'], accept='application/octet-stream').decode().split()[0].lower()
        got = hashlib.sha256(data).hexdigest()
        if want != got:
            raise RuntimeError(f'checksum mismatch for {latest["tag"]} (expected {want[:12]}…, got {got[:12]}…)')
    versions = os.path.join(root, 'versions')
    os.makedirs(versions, exist_ok=True)
    target = os.path.join(versions, latest['tag'])
    staging = tempfile.mkdtemp(prefix='.staging-', dir=versions)
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode='r:gz') as tf:
            members = list(_safe_members(tf))
            kw = {'filter': 'data'} if hasattr(tarfile, 'data_filter') else {}
            tf.extractall(staging, members=members, **kw)
        pkg = None
        for dirpath, dirnames, filenames in os.walk(staging):
            if os.path.basename(dirpath) == 'usx' and '__init__.py' in filenames and '__main__.py' in filenames:
                pkg = os.path.dirname(dirpath)
                break
        if pkg is None:
            raise RuntimeError('the release archive does not contain the usx package')
        with open(os.path.join(pkg, 'usx', '__init__.py'), encoding='utf-8') as fh:
            init = fh.read()
        m = re.search(r"__version__\s*=\s*'([^']+)'", init)
        if not m or parse_version(m.group(1)) != parse_version(latest['version']):
            raise RuntimeError('the release archive holds a different version than its tag')
        open(os.path.join(pkg, '.usx-managed'), 'w').close()
        if os.path.exists(target):
            shutil.rmtree(target)
        os.replace(pkg, target)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    switch_current(root, latest['tag'])
    prune(root, keep=3)
    return target


def switch_current(root: str, tag: str):
    link = os.path.join(root, 'current')
    tmp = link + '.new'
    if os.path.lexists(tmp):
        os.remove(tmp)
    os.symlink(os.path.join('versions', tag), tmp)
    os.replace(tmp, link)                      # atomic swap


def prune(root: str, keep=3):
    versions = os.path.join(root, 'versions')
    cur = os.path.basename(os.path.realpath(os.path.join(root, 'current')))
    tags = [t for t in os.listdir(versions) if not t.startswith('.')]
    tags.sort(key=parse_version, reverse=True)
    for t in tags[keep:]:
        if t != cur:
            shutil.rmtree(os.path.join(versions, t), ignore_errors=True)


def disk_version() -> str | None:
    """The version of the code now on disk; differs from __version__ when files changed under a running server
    (git pull, iCloud sync, a manual copy) and a restart is needed to load them."""
    try:
        with open(os.path.join(APP_ROOT, 'usx', '__init__.py'), encoding='utf-8') as fh:
            m = re.search(r"__version__\s*=\s*'([^']+)'", fh.read())
        return m.group(1) if m else None
    except OSError:
        return None


def restart_process():
    """Replace this process with a fresh one running the newly installed code."""
    os.environ['USX_NO_BROWSER'] = '1'
    args = sys.argv[1:]
    launcher = os.environ.get('USX_LAUNCHER')
    sys.stdout.flush()
    sys.stderr.flush()
    if launcher and os.path.exists(launcher):
        os.execv(launcher, [launcher] + args)
    os.execv(sys.executable, [sys.executable, '-c',
                              'import sys; sys.path.insert(0, sys.argv.pop(1)); from usx.__main__ import main; sys.exit(main())',
                              APP_ROOT] + args)
