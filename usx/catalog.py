"""Catalogue a support bundle: walk folders and archives (nested too), materialise
compressed content into the cache, classify every file and decide how to read it."""
from __future__ import annotations

import bz2
import gzip
import hashlib
import io
import json
import lzma
import os
import re
import shutil
import subprocess
import tarfile
import time
import zipfile

from . import formats as F

try:
    from compression import zstd as _zstd          # Python 3.14+
except ImportError:                                  # pragma: no cover
    _zstd = None

MAX_DEPTH = 6
MAX_MEMBER = 4 * 1024 ** 3          # decompression-bomb guard per member
SAMPLE_HEAD = 256 * 1024
SAMPLE_TAIL = 64 * 1024
NUL_SCAN_LIMIT = 64 * 1024 * 1024
INDEX_SIZE_LIMIT = 512 * 1024 * 1024
COMPRESSORS = ('gzip', 'zstd', 'xz', 'bz2')

APP_DIRS = {'system': 'system', 'unifi-core': 'core', 'ulp-go': 'ulp', 'uid-agent': 'uid',
            'unifi-access': 'access', 'unifi-protect': 'protect', 'unifi-network': 'network',
            'unifi': 'network', 'unifi-talk': 'talk', 'unifi-connect': 'connect', 'innerspace': 'innerspace'}
APP_LABELS = {'system': 'System (OS)', 'core': 'UniFi OS (core)', 'ulp': 'Identity / ULP (ulp-go)',
              'uid': 'UID agent', 'access': 'Access', 'protect': 'Protect', 'network': 'Network',
              'talk': 'Talk', 'connect': 'Connect', 'innerspace': 'InnerSpace',
              'device': 'Device support files', 'other': 'Other'}

# never indexed (still browsable)
SKIP_PATTERNS = [
    (re.compile(r'(^|/)mem_snapshot/'), 'memory snapshot data'),
    (re.compile(r'\.prof$'), 'profiler dump'),
    (re.compile(r'\.(pcap|pcapng|cap)$', re.I), 'packet capture'),
    (re.compile(r'\.(svg|png|jpe?g|gif|ico|webp|bmp)$', re.I), 'image'),
    (re.compile(r'(^|/)sysstat/sa\d+$'), 'sysstat binary data'),
    (re.compile(r'/proc/device-tree/'), 'device tree'),
]
LAZY_PATTERNS = [re.compile(r'(^|/)mem_snapshot/')]   # compressed files decompressed only when viewed

_BIN_CTRL = re.compile(r'[\x00-\x08\x0e-\x1a\x1c-\x1f\x7f]')
_MAC12 = re.compile(r'-([0-9A-Fa-f]{12})-\d{12}\.')
_MAC4 = re.compile(r'-([0-9A-Fa-f]{4})-\d{12}\.')


# ---------------------------------------------------------------------------
# Compression helpers
# ---------------------------------------------------------------------------
def sniff(head: bytes):
    if head[:2] == b'\x1f\x8b':
        return 'gzip'
    if head[:4] in (b'PK\x03\x04', b'PK\x05\x06'):
        return 'zip'
    if head[:4] == b'\x28\xb5\x2f\xfd':
        return 'zstd'
    if head[:6] == b'\xfd7zXZ\x00':
        return 'xz'
    if head[:3] == b'BZh' and head[3:4].isdigit():
        return 'bz2'
    if len(head) >= 262 and head[257:262] == b'ustar':
        return 'tar'
    return None


def open_decompressed(enc: str, fileobj):
    if enc == 'gzip':
        return gzip.GzipFile(fileobj=fileobj)
    if enc == 'bz2':
        return bz2.BZ2File(fileobj)
    if enc == 'xz':
        return lzma.LZMAFile(fileobj)
    if enc == 'zstd':
        if _zstd is not None:
            return _zstd.ZstdFile(fileobj)
        data = subprocess.run(['zstd', '-dc'], input=fileobj.read(), capture_output=True, check=True).stdout
        return io.BytesIO(data)
    raise ValueError(enc)


def decompress_bytes(enc: str, data: bytes) -> bytes:
    with open_decompressed(enc, io.BytesIO(data)) as fh:
        out = fh.read(MAX_MEMBER + 1)
    if len(out) > MAX_MEMBER:
        raise ValueError('decompressed size over limit')
    return out


def decompress_head(enc: str, path=None, data=None, n=1024) -> bytes:
    try:
        src = open(path, 'rb') if path else io.BytesIO(data)
        with src, open_decompressed(enc, src) as fh:
            return fh.read(n)
    except Exception:
        return b''


def decompress_file_to(enc: str, src_path: str, dst_path: str):
    """Stream-decompress a file on disk into dst. Returns (size, sha1)."""
    h = hashlib.sha1()
    size = 0
    with open(src_path, 'rb') as raw, open_decompressed(enc, raw) as fh, open(dst_path, 'wb') as out:
        while True:
            chunk = fh.read(4 * 1024 * 1024)
            if not chunk:
                break
            size += len(chunk)
            if size > MAX_MEMBER:
                raise ValueError('decompressed size over limit')
            h.update(chunk)
            out.write(chunk)
    return size, h.hexdigest()


def norm_member(name: str) -> list[str]:
    parts = []
    for p in name.replace('\\', '/').split('/'):
        if p in ('', '.'):
            continue
        if p == '..':
            if parts:
                parts.pop()
            continue
        parts.append(p)
    return parts


# ---------------------------------------------------------------------------
# Naming: application, rotation-free family
# ---------------------------------------------------------------------------
_FAM_RULES = [
    (re.compile(r'\.(gz|zst|xz|bz2)$'), ''),
    (re.compile(r'\.\d+-\d+\.backup$'), ''),
    (re.compile(r'\.(backup|old|bak)$'), ''),
    (re.compile(r'[_-]\d{4}-\d\d-\d\d[-T_]\d\d[-:]\d\d[-:]\d\d(?:[-.]\d+)?(?=(\.\w+)?$)'), ''),
    (re.compile(r'-\d{4}-\d\d-\d\dT\d\d-\d\d-\d\d(?:\.\d+)?(?=\.log$)'), ''),
    (re.compile(r'\.\d\d\.\d{8}(?=\.log$)'), ''),
    (re.compile(r'\.\d\d(?=\.log$)'), ''),
    (re.compile(r'[_-]\d{8}[_T-]?\d{6}'), ''),
    (re.compile(r'[_-]\d{8,14}(?:-[a-z]{4})?$'), ''),
    (re.compile(r'[-_]\d{10,13}(?=\.\w+$)'), ''),
    (re.compile(r'\.\d{1,3}(?=\.txt$)'), ''),
    (re.compile(r'[_-]\d{1,4}(?=(\.txt)?$)'), ''),
]
_ROT_TAIL = re.compile(r'^(.*\S)\.(\d{1,3}|bk\d+)$')


def base_family(name: str) -> str:
    n = name
    for _ in range(3):
        before = n
        n = _FAM_RULES[0][0].sub('', n)
        m = _ROT_TAIL.match(n)
        while m:
            n = m.group(1)
            m = _ROT_TAIL.match(n)
        for rx, rep in _FAM_RULES[1:]:
            n = rx.sub(rep, n)
        if n == before:
            break
    return n or name


def fold_numbered(families: dict[str, str]) -> dict[str, str]:
    """errors1.log -> errors.log when errors.log exists in the same folder."""
    present = set(families.values())
    out = {}
    for name, fam in families.items():
        m = re.match(r'^(.*\D)\d(\.log)$', fam)
        if m and (m.group(1) + m.group(2)) in present:
            fam = m.group(1) + m.group(2)
        out[name] = fam
    return out


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------
def is_binary(sample: bytes) -> bool:
    if not sample:
        return False
    text = sample.decode('utf-8', 'replace')
    bad = text.count('\ufffd') + len(_BIN_CTRL.findall(text))
    return bad > 0.05 * len(text)


def sample_lines(head: bytes, tail: bytes, truncated_head: bool):
    hl = head.split(b'\n')
    if truncated_head and len(hl) > 1:
        hl = hl[:-1]
    out = [F.clean_line(x) for x in hl[:500]]
    if tail:
        tl = tail.split(b'\n')[1:]
        out += [F.clean_line(x) for x in tl[-250:]]
    return out


def classify(name: str, head: bytes, tail: bytes, size: int, ctx: F.Ctx, full_nul_stripped=None):
    """-> dict(ctype, fmt, max_naive, n_aware, max_aware)"""
    res = {'ctype': 'text', 'fmt': None, 'max_naive': None, 'n_aware': 0}
    if size == 0:
        res['ctype'] = 'empty'
        return res
    if full_nul_stripped is not None:
        head, tail, truncated = full_nul_stripped[:SAMPLE_HEAD], full_nul_stripped[-SAMPLE_TAIL:], True
        if len(full_nul_stripped) <= SAMPLE_HEAD:
            tail, truncated = b'', False
        if not full_nul_stripped.strip():
            res['ctype'] = 'empty'
            return res
    else:
        truncated = size > len(head)
        head = head.replace(b'\x00', b'')
        tail = tail.replace(b'\x00', b'')
    if is_binary(head[:65536] + tail[-16384:]):
        res['ctype'] = 'binary'
        return res
    lines = sample_lines(head, tail, truncated)
    hits, n, max_naive, n_aware = F.sample_formats(lines, ctx)
    total = sum(hits.values())
    res['max_naive'], res['n_aware'] = max_naive, n_aware
    if hits:
        res['fmt'] = max(hits.items(), key=lambda kv: kv[1])[0]
    first = next((ln for ln in lines if ln.strip()), '')
    first_ts = bool(first and F.match_timestamp(first, F.DEFAULT_ORDER, ctx))
    if n and ((total >= 2 and total >= 0.05 * n) or (total >= 1 and first_ts)):
        res['ctype'] = 'log'
    elif name.lower().endswith(('.json', '.jsonc')) and first.lstrip()[:1] in ('{', '['):
        res['ctype'] = 'json'
    return res


# ---------------------------------------------------------------------------
# The cataloguer
# ---------------------------------------------------------------------------
class Cataloger:
    def __init__(self, cache_dir: str, ref_us: int, log=print):
        self.cache_dir = cache_dir
        self.blob_dir = os.path.join(cache_dir, 'blobs')
        if os.path.isdir(self.blob_dir):
            shutil.rmtree(self.blob_dir)
        os.makedirs(self.blob_dir, exist_ok=True)
        self.ctx = F.Ctx(ref_us)
        self.ref_us = ref_us
        self.nodes: list[dict] = []
        self.vpaths: set[str] = set()
        self.log = log
        self.errors: list[str] = []
        self.bytes_materialised = 0

    # -- nodes -------------------------------------------------------------
    def _unique_vpath(self, vpath):
        if vpath not in self.vpaths:
            self.vpaths.add(vpath)
            return vpath
        i = 2
        while f'{vpath} ({i})' in self.vpaths:
            i += 1
        v = f'{vpath} ({i})'
        self.vpaths.add(v)
        return v

    def add_node(self, parent_id, name, vpath, kind, **kw) -> dict:
        node = {'id': len(self.nodes) + 1, 'parent_id': parent_id, 'name': name,
                'vpath': self._unique_vpath(vpath), 'kind': kind}
        node.update(kw)
        self.nodes.append(node)
        return node

    def node(self, nid) -> dict:
        return self.nodes[nid - 1]

    # -- entry points ------------------------------------------------------
    def run(self, source: str) -> list[dict]:
        source = os.path.abspath(source)
        root = self.add_node(None, os.path.basename(source.rstrip('/')) or source, '', 'dir', disk_path=source)
        if os.path.isdir(source):
            self.walk_dir(source, root['id'], '')
        else:
            with open(source, 'rb') as fh:
                head = fh.read(1024)
            t = sniff(head)
            if t in ('zip', 'tar') or (t in COMPRESSORS and self._is_tar_head(decompress_head(t, path=source))):
                root['kind'] = 'archive'
                self.expand_archive_path(source, t, root['id'], '', 1)
            else:
                raise ValueError(f'{source} is neither a folder nor a supported archive')
        self._strip_bundle_folder()
        return self.nodes

    def _strip_bundle_folder(self):
        """A .tgz bundle holds one top folder (support-XXXX-123/): hide it from paths."""
        kids = [n for n in self.nodes if n['parent_id'] == 1]
        if len(kids) == 1 and kids[0]['kind'] == 'dir' and kids[0]['name'].startswith('support'):
            prefix = kids[0]['vpath'] + '/'
            for n in self.nodes:
                if n['vpath'].startswith(prefix):
                    n['vpath'] = n['vpath'][len(prefix):]
                if n['parent_id'] == kids[0]['id']:
                    n['parent_id'] = 1
            kids[0]['hidden'] = True

    @staticmethod
    def _is_tar_head(head: bytes) -> bool:
        return len(head) >= 262 and head[257:262] == b'ustar'

    # -- folders -----------------------------------------------------------
    def walk_dir(self, path, parent_id, vprefix):
        try:
            entries = sorted(os.scandir(path), key=lambda e: e.name)
        except OSError as e:
            self.errors.append(f'{path}: {e}')
            return
        for e in entries:
            vp = f'{vprefix}/{e.name}' if vprefix else e.name
            try:
                if e.is_symlink():
                    continue
                if e.is_dir():
                    n = self.add_node(parent_id, e.name, vp, 'dir')
                    self.walk_dir(e.path, n['id'], n['vpath'])
                elif e.is_file():
                    self.add_disk_file(e.path, parent_id, e.name, vp, e.stat())
            except Exception as ex:  # keep going: one bad file must not stop the catalogue
                self.errors.append(f'{vp}: {ex}')
                self.add_node(parent_id, e.name, vp, 'file', disk_path=e.path, ctype='binary',
                              error=str(ex)[:300], size=0)

    def add_disk_file(self, path, parent_id, name, vpath, st):
        with open(path, 'rb') as fh:
            head = fh.read(1024)
        t = sniff(head)
        if t in ('zip', 'tar') or (t in COMPRESSORS and self._is_tar_head(decompress_head(t, path=path))):
            a = self.add_node(parent_id, name, vpath, 'archive', disk_path=path, csize=st.st_size,
                              size=st.st_size, enc=t if t in COMPRESSORS else None)
            self.expand_archive_path(path, t, a['id'], a['vpath'], 1)
            return
        if t in COMPRESSORS:
            n = self.add_node(parent_id, name, vpath, 'file', enc=t, disk_path=path, csize=st.st_size)
            if any(rx.search(vpath) for rx in LAZY_PATTERNS):
                n.update(lazy_src=1, ctype='data', size=None)
                return
            blob = f'blobs/{n["id"]}'
            try:
                size, sha = decompress_file_to(t, path, os.path.join(self.cache_dir, blob))
            except Exception as ex:
                n.update(ctype='binary', error=f'decompression failed: {ex}'[:300], size=st.st_size)
                return
            self.bytes_materialised += size
            n.update(blob=blob, size=size, sha1=sha)
            inner = sniff(open(os.path.join(self.cache_dir, blob), 'rb').read(1024))
            if inner in ('zip', 'tar'):
                n['kind'] = 'archive'
                self.expand_archive_path(os.path.join(self.cache_dir, blob), inner, n['id'], n['vpath'], 2)
                return
            self.classify_node(n)
            return
        n = self.add_node(parent_id, name, vpath, 'file', disk_path=path, size=st.st_size, csize=st.st_size)
        self.classify_node(n)

    # -- archives ----------------------------------------------------------
    def expand_archive_path(self, path, t, aid, vprefix, depth):
        try:
            if t == 'zip':
                with zipfile.ZipFile(path) as zf:
                    self._expand_zip(zf, aid, vprefix, depth)
            else:
                with tarfile.open(path, mode='r:*') as tf:
                    self._expand_tar(tf, aid, vprefix, depth)
        except Exception as ex:
            self.node(aid)['error'] = f'archive read failed: {ex}'[:300]
            self.errors.append(f'{vprefix}: {ex}')

    def expand_archive_bytes(self, data, t, aid, vprefix, depth):
        try:
            if t == 'zip':
                with zipfile.ZipFile(io.BytesIO(data)) as zf:
                    self._expand_zip(zf, aid, vprefix, depth)
            else:
                with tarfile.open(fileobj=io.BytesIO(data), mode='r:*') as tf:
                    self._expand_tar(tf, aid, vprefix, depth)
        except Exception as ex:
            self.node(aid)['error'] = f'archive read failed: {ex}'[:300]
            self.errors.append(f'{vprefix}: {ex}')

    def _ensure_dirs(self, dirs, parts, aid, vprefix):
        parent = aid
        acc = ''
        for p in parts[:-1]:
            acc = f'{acc}/{p}' if acc else p
            if acc not in dirs:
                n = self.add_node(parent, p, f'{vprefix}/{acc}' if vprefix else acc, 'dir')
                dirs[acc] = n['id']
            parent = dirs[acc]
        return parent

    def _expand_tar(self, tf, aid, vprefix, depth):
        dirs = {}
        for m in tf:
            if not m.isfile():
                continue
            parts = norm_member(m.name)
            if not parts:
                continue
            parent = self._ensure_dirs(dirs, parts, aid, vprefix)
            if m.size > MAX_MEMBER:
                self.add_node(parent, parts[-1], f'{vprefix}/{"/".join(parts)}', 'file', ctype='binary',
                              size=m.size, error='member too large')
                continue
            data = tf.extractfile(m).read()
            self.add_member(parent, parts[-1], f'{vprefix}/{"/".join(parts)}' if vprefix else '/'.join(parts),
                            data, depth)

    def _expand_zip(self, zf, aid, vprefix, depth):
        dirs = {}
        for info in zf.infolist():
            if info.is_dir():
                continue
            parts = norm_member(info.filename)
            if not parts:
                continue
            parent = self._ensure_dirs(dirs, parts, aid, vprefix)
            vp = f'{vprefix}/{"/".join(parts)}' if vprefix else '/'.join(parts)
            try:
                if info.file_size > MAX_MEMBER:
                    raise ValueError('member too large')
                data = zf.read(info)
            except Exception as ex:
                self.add_node(parent, parts[-1], vp, 'file', ctype='binary', size=info.file_size,
                              error=f'unreadable zip member: {ex}'[:300])
                continue
            self.add_member(parent, parts[-1], vp, data, depth)

    def add_member(self, parent, name, vpath, data: bytes, depth):
        t = sniff(data[:1024])
        if depth < MAX_DEPTH:
            if t in ('zip', 'tar'):
                a = self.add_node(parent, name, vpath, 'archive', csize=len(data), size=len(data))
                self.expand_archive_bytes(data, t, a['id'], a['vpath'], depth + 1)
                return
            if t in COMPRESSORS and self._is_tar_head(decompress_head(t, data=data)):
                a = self.add_node(parent, name, vpath, 'archive', csize=len(data), size=len(data), enc=t)
                self.expand_archive_bytes(data, 'tar', a['id'], a['vpath'], depth + 1)
                return
        enc = None
        csize = len(data)
        if t in COMPRESSORS:
            try:
                data = decompress_bytes(t, data)
                enc = t
            except Exception as ex:
                self.add_node(parent, name, vpath, 'file', ctype='binary', size=len(data), csize=csize,
                              error=f'decompression failed: {ex}'[:300])
                return
            inner = sniff(data[:1024])
            if inner in ('zip', 'tar') and depth < MAX_DEPTH:
                a = self.add_node(parent, name, vpath, 'archive', csize=csize, size=len(data), enc=enc)
                self.expand_archive_bytes(data, inner, a['id'], a['vpath'], depth + 1)
                return
        n = self.add_node(parent, name, vpath, 'file', enc=enc, csize=csize, size=len(data))
        blob = f'blobs/{n["id"]}'
        with open(os.path.join(self.cache_dir, blob), 'wb') as out:
            out.write(data)
        self.bytes_materialised += len(data)
        n['blob'] = blob
        n['sha1'] = hashlib.sha1(data).hexdigest()
        self.classify_node(n, data=data)

    # -- classification ----------------------------------------------------
    def content_path(self, n):
        if n.get('blob'):
            return os.path.join(self.cache_dir, n['blob'])
        return n.get('disk_path')

    def classify_node(self, n, data: bytes | None = None):
        vpath = n['vpath']
        size = n.get('size') or 0
        try:
            if data is not None:
                head, tail = data[:SAMPLE_HEAD], (data[-SAMPLE_TAIL:] if len(data) > SAMPLE_HEAD else b'')
                full = None
                if head[:4096].count(b'\x00') > 2048 and len(data) <= NUL_SCAN_LIMIT:
                    full = data.replace(b'\x00', b'')
            else:
                with open(self.content_path(n), 'rb') as fh:
                    head = fh.read(SAMPLE_HEAD)
                    tail = b''
                    if size > SAMPLE_HEAD:
                        fh.seek(max(SAMPLE_HEAD, size - SAMPLE_TAIL))
                        tail = fh.read()
                    full = None
                    if head[:4096].count(b'\x00') > 2048 and size <= NUL_SCAN_LIMIT:
                        fh.seek(0)
                        full = fh.read().replace(b'\x00', b'')
            res = classify(n['name'], head, tail, size, self.ctx, full)
        except Exception as ex:
            res = {'ctype': 'binary', 'fmt': None, 'max_naive': None, 'n_aware': 0}
            n['error'] = f'classification failed: {ex}'[:300]
        n.update(ctype=res['ctype'], fmt=res['fmt'], max_naive=res['max_naive'], n_aware=res['n_aware'])
        for rx, why in SKIP_PATTERNS:
            if rx.search(vpath):
                n['ctype'] = 'data' if n['ctype'] in ('text', 'log', 'json') else n['ctype']
                n['skip_reason'] = why
                break
        if size > INDEX_SIZE_LIMIT and not n.get('skip_reason'):
            n['skip_reason'] = 'file too large to index'


# ---------------------------------------------------------------------------
# Post-processing over the node list
# ---------------------------------------------------------------------------
def assign_apps_and_families(nodes: list[dict]):
    by_id = {n['id']: n for n in nodes}

    def chain(n):
        out = []
        while n is not None:
            out.append(n)
            n = by_id.get(n['parent_id'])
        return list(reversed(out))

    # top-level device archives
    for n in nodes:
        if n['kind'] != 'archive':
            continue
        anc = chain(n)[1:-1]
        if any(a['kind'] == 'archive' for a in anc):
            continue
        m12, m4 = _MAC12.search(n['name']), _MAC4.search(n['name'])
        under_dev_dir = any(a['name'] in ('cameras', 'devices', 'speakers', 'sensors', 'lights', 'chimes',
                                          'viewers', 'bridges', 'doorlocks') for a in anc)
        if m12:
            n['dev_hint'] = ('mac', m12.group(1).upper())
        elif m4 and under_dev_dir:
            n['dev_hint'] = ('suffix', m4.group(1).upper())
        elif under_dev_dir:
            n['dev_hint'] = ('name', n['name'])

    for n in nodes:
        if n['kind'] != 'file':
            continue
        ch = chain(n)
        app = 'other'
        for a in ch[1:]:
            if a['name'] in APP_DIRS and a['kind'] == 'dir':
                app = APP_DIRS[a['name']]
                break
        root_arch = next((a for a in ch if a.get('dev_hint')), None)
        n['archive_root'] = root_arch['id'] if root_arch else None
        if root_arch:
            app = 'device'
        n['app'] = app

    # families, folder by folder so numbered rotations fold onto their base
    by_parent: dict[int, list[dict]] = {}
    for n in nodes:
        if n['kind'] == 'file':
            by_parent.setdefault(n['parent_id'], []).append(n)
    for pid, kids in by_parent.items():
        fams = fold_numbered({k['name']: base_family(k['name']) for k in kids})
        parent = by_id.get(pid)
        pdir = parent['vpath'] if parent else ''
        for k in kids:
            fam = fams[k['name']]
            k['family'] = f'{pdir}/{fam}' if pdir else fam


def mark_duplicates(nodes: list[dict], cache_dir: str):
    # identical copies inside the console bundle (or inside one device archive) are indexed once;
    # copies held by different devices are kept so each device keeps its own evidence
    groups: dict[tuple, list[dict]] = {}
    for n in nodes:
        if n['kind'] == 'file' and (n.get('size') or 0) >= 1024 and n.get('ctype') in ('log', 'text', 'json'):
            groups.setdefault((n.get('archive_root') or 0, n['size']), []).append(n)
    for size, grp in groups.items():
        if len(grp) < 2:
            continue
        seen: dict[str, dict] = {}
        for n in grp:
            if not n.get('sha1'):
                p = os.path.join(cache_dir, n['blob']) if n.get('blob') else n['disk_path']
                h = hashlib.sha1()
                with open(p, 'rb') as fh:
                    for chunk in iter(lambda: fh.read(4 * 1024 * 1024), b''):
                        h.update(chunk)
                n['sha1'] = h.hexdigest()
            if n['sha1'] in seen:
                n['dup_of'] = seen[n['sha1']]['id']
            else:
                seen[n['sha1']] = n
    # a camera ships the same syslog twice (local time and UTC): index the UTC copy only
    by_parent: dict[int, dict[str, dict]] = {}
    for n in nodes:
        if n['kind'] == 'file':
            by_parent.setdefault(n['parent_id'], {})[n['name']] = n
    for kids in by_parent.values():
        if 'syslog.txt' in kids and 'syslog_utc.txt' in kids and not kids['syslog.txt'].get('dup_of'):
            kids['syslog.txt']['dup_of'] = kids['syslog_utc.txt']['id']
            kids['syslog.txt']['skip_reason'] = 'same events as syslog_utc.txt'


def decide_timezones(nodes: list[dict], console_tz: str, ref_us: int):
    groups: dict[tuple, list[dict]] = {}
    for n in nodes:
        if n['kind'] == 'file' and n.get('ctype') in ('log', 'text', 'json'):
            groups.setdefault((n.get('archive_root') or 0, n.get('fmt')), []).append(n)
    root_decision: dict[int, tuple] = {}
    group_decision: dict[tuple, tuple] = {}
    for key, files in groups.items():
        ev = [f for f in files if f.get('max_naive') is not None]
        if not ev:
            continue
        freshest = max(ev, key=lambda f: f['max_naive'])
        zone, conf = F.decide_timezone(freshest['max_naive'], console_tz, ref_us)
        group_decision[key] = (zone, conf)
        prev = root_decision.get(key[0])
        if prev is None or (conf and not prev[1]):
            root_decision[key[0]] = (zone, conf)
    for key, files in groups.items():
        zone, conf = group_decision.get(key) or root_decision.get(key[0]) or (console_tz, False)
        for f in files:
            f['tz'] = zone
            f['tz_confident'] = 1 if conf else 0


def detect_console_tz(nodes: list[dict], cache_dir: str) -> str:
    def read(vp):
        for n in nodes:
            if n['kind'] == 'file' and n['vpath'] == vp:
                p = os.path.join(cache_dir, n['blob']) if n.get('blob') else n.get('disk_path')
                try:
                    with open(p, 'rb') as fh:
                        return fh.read(2 * 1024 * 1024).decode('utf-8', 'replace')
                except OSError:
                    return None
        return None
    t = read('system/systemd/timedatectl')
    if t:
        m = re.search(r'Time zone:\s*([A-Za-z_]+(?:/[A-Za-z_+\-0-9]+)*)', t)
        if m:
            return m.group(1)
    t = read('unifi-protect/nvr/nvr.json')
    if t:
        try:
            tz = json.loads(t).get('timezone')
            if tz:
                return tz
        except ValueError:
            pass
    return 'UTC'


def detect_capture_time(source: str, nodes: list[dict], cache_dir: str) -> int | None:
    """Bundle creation time in UTC microseconds."""
    m = re.search(r'support-[0-9A-Fa-f]{2,8}-(\d{13})', os.path.basename(source.rstrip('/')))
    if m:
        return int(m.group(1)) * 1000
    for n in nodes:
        if n['kind'] == 'file' and n['vpath'].startswith('system/ubnt-report/trace-'):
            p = os.path.join(cache_dir, n['blob']) if n.get('blob') else n.get('disk_path')
            try:
                ts = json.load(open(p, encoding='utf-8'))['meta']['timestamp']
                return int(ts) * 1_000_000
            except Exception:
                pass
    return None


def bundle_signature(source: str) -> str:
    st = os.stat(source)
    return f'{os.path.abspath(source)}|{st.st_mtime_ns}|{st.st_size}'


def cache_key(source: str) -> str:
    base = re.sub(r'[^A-Za-z0-9_.-]+', '_', os.path.basename(os.path.abspath(source).rstrip('/')))[:60]
    h = hashlib.sha1(os.path.abspath(source).encode()).hexdigest()[:8]
    return f'{base}-{h}'


def now_us():
    return int(time.time() * 1_000_000)
