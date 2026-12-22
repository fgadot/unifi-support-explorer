"""Read side: queries over one indexed bundle."""
from __future__ import annotations

import heapq
import json
import os
import re
import sqlite3
import threading
from collections import OrderedDict

from . import catalog as C
from . import db as D
from . import formats as F
from . import query as Q
from .devices import TYPE_LABELS, TYPE_ORDER

MAX_RID = (1 << 63) - 1
ROW_COLS = 'r.rid, r.file_id, r.line, r.nlines, r.off, r.len, r.ts, r.level, r.flags, r.src'
DISPLAY_MAX = 16 * 1024
NICE_BUCKETS_MS = [1_000, 5_000, 15_000, 60_000, 300_000, 900_000, 1_800_000, 3_600_000, 3 * 3_600_000,
                   6 * 3_600_000, 12 * 3_600_000, 86_400_000, 2 * 86_400_000, 7 * 86_400_000, 14 * 86_400_000,
                   30 * 86_400_000]
CRASH_RX = re.compile(r'(crash|panic|tombstone|(^|/)anr_|core\.\d+|minidump|oops|stackdump|-stack\.txt$)', re.I)


class BadRequest(Exception):
    pass


def _ints(v):
    if v is None or v == '':
        return []
    if isinstance(v, (list, tuple)):
        return [int(x) for x in v]
    return [int(x) for x in str(v).split(',') if x.strip() != '']


def _int(v, default=None):
    try:
        return int(v) if v not in (None, '') else default
    except (TypeError, ValueError):
        raise BadRequest(f'not a number: {v!r}')


class Bundle:
    def __init__(self, bdir: str):
        self.dir = bdir
        self.db_path = os.path.join(bdir, 'index.db')
        self._local = threading.local()
        self._lock = threading.Lock()
        self._line_index: OrderedDict[int, list] = OrderedDict()
        con = self.con()
        self.meta = {r['k']: r['v'] for r in con.execute('SELECT k, v FROM meta')}
        self.console_tz = self.meta.get('console_tz') or 'UTC'
        self.files = {}
        for r in con.execute('SELECT * FROM files'):
            self.files[r['id']] = dict(r)
        self.children: dict[int, list[int]] = {}
        for f in self.files.values():
            self.children.setdefault(f['parent_id'], []).append(f['id'])
        self.sources = {r['id']: dict(r) for r in con.execute('SELECT * FROM sources')}
        self.src_by_app: dict[str, list[int]] = {}
        for s in self.sources.values():
            self.src_by_app.setdefault(s['app'], []).append(s['id'])
        self.devices = {}
        for r in con.execute('SELECT * FROM devices ORDER BY id'):
            d = dict(r)
            d['info'] = json.loads(d['info'] or '{}')
            d['terms'] = json.loads(d['terms'] or '[]')
            d['apps'] = json.loads(d['apps'] or '[]')
            d['srcs'] = [s['id'] for s in self.sources.values() if s['device_id'] == d['id']]
            self.devices[d['id']] = d
        self.ts_min = int(self.meta['ts_min']) if self.meta.get('ts_min') not in (None, 'None') else None
        self.ts_max = int(self.meta['ts_max']) if self.meta.get('ts_max') not in (None, 'None') else None

    # ------------------------------------------------------------------ people
    def names(self) -> dict:
        """Real names the bundle holds in clear text, by user id, plus masked-spelling -> name."""
        n = getattr(self, '_names', None)
        if n is None:
            from . import names as N
            n = N.build(self)
            self._names = n
        return n

    # ------------------------------------------------------------------ doors & gates
    def access(self):
        """AccessDB for this bundle, built on first use (a couple of seconds)."""
        acc = getattr(self, '_access', None)
        if acc is not None:
            return acc
        with self._lock:
            acc = getattr(self, '_access', None)
            if acc is None:
                from . import access as A
                path = A.ensure(self)
                if not path:
                    raise BadRequest('access events could not be built for this bundle')
                acc = A.AccessDB(self, path)
                self._access = acc
        return acc

    # ------------------------------------------------------------------ plumbing
    def con(self) -> sqlite3.Connection:
        c = getattr(self._local, 'con', None)
        if c is None:
            c = D.connect(self.db_path, readonly=True)
            self._local.con = c
            self._all_cons = getattr(self, '_all_cons', []) + [c]
        return c

    def close(self):
        """Close every database handle (Windows will not delete or replace files that are still open)."""
        for c in getattr(self, '_all_cons', []) + getattr(getattr(self, '_access', None), '_all_cons', []):
            try:
                c.close()
            except Exception:
                pass
        self._all_cons = []

    def content_path(self, f: dict) -> str | None:
        if f.get('blob'):
            return os.path.join(self.dir, f['blob'])
        if f.get('lazy_src') and f.get('enc') and f.get('disk_path'):
            p = os.path.join(self.dir, 'lazy', str(f['id']))
            if not os.path.exists(p):
                with self._lock:
                    if not os.path.exists(p):
                        os.makedirs(os.path.dirname(p), exist_ok=True)
                        C.decompress_file_to(f['enc'], f['disk_path'], p + '.tmp')
                        os.replace(p + '.tmp', p)
            return p
        if f.get('kind') == 'file' and not f.get('enc'):
            return f.get('disk_path')
        return None

    def content_size(self, f):
        p = self.content_path(f)
        try:
            return os.path.getsize(p) if p else 0
        except OSError:
            return 0

    def read_vpath(self, vpath: str, limit=8 * 1024 * 1024) -> str | None:
        for f in self.files.values():
            if f['vpath'] == vpath and f['kind'] == 'file':
                p = self.content_path(f)
                if not p:
                    return None
                try:
                    with open(p, 'rb') as fh:
                        return fh.read(limit).decode('utf-8', 'replace')
                except OSError:
                    return None
        return None

    def read_json(self, vpath):
        t = self.read_vpath(vpath, 64 * 1024 * 1024)
        try:
            return json.loads(t) if t else None
        except ValueError:
            return None

    def file_brief(self, fid):
        f = self.files.get(fid) or {}
        return {'id': fid, 'vpath': f.get('vpath'), 'name': f.get('name'), 'src': f.get('src'),
                'device_id': f.get('device_id'), 'tz': f.get('tz')}

    # ------------------------------------------------------------------ text
    def read_rows_text(self, rows, max_bytes=DISPLAY_MAX):
        by_file: dict[int, list] = {}
        for row in rows:
            by_file.setdefault(row['file_id'], []).append(row)
        for fid, items in by_file.items():
            f = self.files.get(fid)
            p = self.content_path(f) if f else None
            if not p:
                for it in items:
                    it['text'] = ''
                continue
            try:
                with open(p, 'rb') as fh:
                    for it in sorted(items, key=lambda x: x['off']):
                        fh.seek(it['off'])
                        n = it['len']
                        raw = fh.read(min(n, max_bytes))
                        it['truncated'] = n > max_bytes
                        it['text'] = '\n'.join(F.clean_line(x) for x in raw.split(b'\n')).rstrip('\n')
            except OSError as e:
                for it in items:
                    it['text'] = f'<unreadable: {e}>'

    def _row_dict(self, r):
        # rids exceed 2**53: they travel as strings so JavaScript does not round them
        return {'rid': str(r[0]), 'file_id': r[1], 'line': r[2], 'nlines': r[3], 'off': r[4], 'len': r[5],
                'ts': r[6], 'level': r[7], 'flags': r[8], 'src': r[9]}

    # ------------------------------------------------------------------ filters
    def _parse_filters(self, p: dict):
        user_expr = Q.parse_user_query(p.get('q'))
        levels = _ints(p.get('levels'))
        srcs = set(_ints(p.get('srcs')))
        for app in [a for a in (p.get('apps') or '').split(',') if a]:
            srcs.update(self.src_by_app.get(app, []))
        if p.get('apps') and not srcs:
            srcs = {-1}
        file_ids = _ints(p.get('files'))
        dev = self.devices.get(_int(p.get('device'))) if p.get('device') else None
        kinds = tuple(k for k in (p.get('dterms') or 'mac,id,ip').split(',') if k)
        dself = p.get('dself', '1') != '0'
        return user_expr, levels, sorted(srcs), file_ids, dev, kinds, dself

    @staticmethod
    def _row_filter_sql(levels, srcs, file_ids, alias='r'):
        sql, args = [], []
        if levels:
            sql.append(f'{alias}.level IN ({",".join("?" * len(levels))})')
            args += levels
        if srcs:
            sql.append(f'{alias}.src IN ({",".join("?" * len(srcs))})')
            args += srcs
        if file_ids:
            sql.append(f'{alias}.file_id IN ({",".join("?" * len(file_ids))})')
            args += file_ids
        return (' AND ' + ' AND '.join(sql)) if sql else '', args

    # ------------------------------------------------------------------ search
    def search(self, p: dict) -> dict:
        user_expr, levels, srcs, file_ids, dev, kinds, dself = self._parse_filters(p)
        limit = max(1, min(_int(p.get('limit'), 200), 2000))
        if p.get('undated') == '1':
            return self._search_undated(p, user_expr, levels, srcs, file_ids, dev, kinds, limit)
        asc = p.get('order') == 'asc'
        lo = Q.rid_for_ms(_int(p['from'])) if p.get('from') else 1
        hi = Q.rid_for_ms(_int(p['to']), high=True) if p.get('to') else MAX_RID
        cur = _int(p.get('cursor'))
        if cur is not None:
            if asc:
                lo = max(lo, cur + 1)
            else:
                hi = min(hi, cur - 1)
        fsql, fargs = self._row_filter_sql(levels, srcs, file_ids)
        order = 'ASC' if asc else 'DESC'
        streams = []
        con = self.con()

        def fts_stream(expr):
            sql = (f'SELECT {ROW_COLS} FROM fts CROSS JOIN records r ON r.rid = fts.rowid '
                   f'WHERE fts MATCH ? AND fts.rowid BETWEEN ? AND ?{fsql} ORDER BY fts.rowid {order} LIMIT ?')
            return con.execute(sql, [expr, lo, hi] + fargs + [limit])

        def src_stream(src, extra_expr=None):
            if extra_expr:
                sql = (f'SELECT {ROW_COLS} FROM fts CROSS JOIN records r ON r.rid = fts.rowid '
                       f'WHERE fts MATCH ? AND fts.rowid BETWEEN ? AND ? AND r.src = ?{fsql} '
                       f'ORDER BY fts.rowid {order} LIMIT ?')
                return con.execute(sql, [extra_expr, lo, hi, src] + fargs + [limit])
            sql = (f'SELECT {ROW_COLS} FROM records r INDEXED BY rec_src WHERE r.src = ? AND r.rid BETWEEN ? AND ?'
                   f'{fsql} ORDER BY r.rid {order} LIMIT ?')
            return con.execute(sql, [src, lo, hi] + fargs + [limit])

        try:
            if dev is not None:
                dexpr = Q.device_expr(dev['terms'], kinds)
                if dexpr:
                    streams.append(fts_stream(Q.combine(user_expr, dexpr)))
                if dself:
                    for s in dev['srcs']:
                        if srcs and s not in srcs:
                            continue
                        streams.append(src_stream(s, user_expr))
            elif user_expr:
                streams.append(fts_stream(user_expr))
            elif srcs and len(srcs) <= 400:
                for s in srcs:
                    streams.append(src_stream(s))
            elif levels and min(levels) >= 5 and not file_ids:
                for lv in levels:
                    sql = (f'SELECT {ROW_COLS} FROM records r INDEXED BY rec_level WHERE r.level = ? AND r.level >= 5 '
                           f'AND r.rid BETWEEN ? AND ?{fsql} ORDER BY r.rid {order} LIMIT ?')
                    streams.append(con.execute(sql, [lv, lo, hi] + fargs + [limit]))
            else:
                sql = (f'SELECT {ROW_COLS} FROM records r WHERE r.rid BETWEEN ? AND ?{fsql} '
                       f'ORDER BY r.rid {order} LIMIT ?')
                streams.append(con.execute(sql, [lo, hi] + fargs + [limit]))
        except sqlite3.OperationalError as e:
            raise BadRequest(f'query error: {e}')

        key = (lambda r: r[0]) if asc else (lambda r: -r[0])
        merged = heapq.merge(*streams, key=key)
        rows, seen = [], set()
        for r in merged:
            if r[0] in seen:
                continue
            seen.add(r[0])
            rows.append(self._row_dict(r))
            if len(rows) >= limit:
                break
        self.read_rows_text(rows)
        self._decorate(rows)
        nxt = rows[-1]['rid'] if len(rows) >= limit else None
        return {'rows': rows, 'next_cursor': nxt, 'expr': user_expr,
                'highlight': Q.highlight_terms(p.get('q')) + ([t['label'] for t in dev['terms'] if t['kind'] in kinds]
                                                             if dev else [])}

    def _search_undated(self, p, user_expr, levels, srcs, file_ids, dev, kinds, limit):
        con = self.con()
        cur = _int(p.get('cursor'))
        lo = (cur + 1) if cur is not None else -MAX_RID
        fsql, fargs = self._row_filter_sql(levels, srcs, file_ids)
        expr = user_expr
        if dev is not None:
            expr = Q.combine(user_expr, Q.device_expr(dev['terms'], kinds))
        if expr:
            sql = (f'SELECT {ROW_COLS} FROM fts CROSS JOIN records r ON r.rid = fts.rowid WHERE fts MATCH ? '
                   f'AND fts.rowid BETWEEN ? AND -1{fsql} ORDER BY fts.rowid ASC LIMIT ?')
            args = [expr, lo] + fargs + [limit]
        else:
            sql = (f'SELECT {ROW_COLS} FROM records r WHERE r.rid BETWEEN ? AND -1{fsql} '
                   f'ORDER BY r.rid ASC LIMIT ?')
            args = [lo] + fargs + [limit]
        try:
            rows = [self._row_dict(r) for r in con.execute(sql, args)]
        except sqlite3.OperationalError as e:
            raise BadRequest(f'query error: {e}')
        self.read_rows_text(rows)
        self._decorate(rows)
        nxt = rows[-1]['rid'] if len(rows) >= limit else None
        return {'rows': rows, 'next_cursor': nxt, 'expr': expr, 'highlight': Q.highlight_terms(p.get('q'))}

    def _decorate(self, rows):
        for r in rows:
            f = self.files.get(r['file_id']) or {}
            r['vpath'] = f.get('vpath')
            r['device_id'] = f.get('device_id')
            s = self.sources.get(r['src']) or {}
            r['app'] = s.get('app')
            r['source'] = s.get('label')
            del r['off']

    # ------------------------------------------------------------------ histogram
    def histogram(self, p: dict) -> dict:
        user_expr, levels, srcs, file_ids, dev, kinds, dself = self._parse_filters(p)
        t0 = _int(p.get('from'))
        t1 = _int(p.get('to'))
        if t0 is None or t1 is None:
            if dev is not None and dev.get('first_ts'):
                a, b = dev['first_ts'], dev['last_ts']
            else:
                a, b = self.ts_min or 0, self.ts_max or 0
            t0 = a if t0 is None else t0
            t1 = b if t1 is None else t1
        if t1 <= t0:
            t1 = t0 + 60_000
        want = max(20, min(_int(p.get('buckets'), 120), 400))
        span = t1 - t0
        bucket = next((b for b in NICE_BUCKETS_MS if span / b <= want), NICE_BUCKETS_MS[-1])
        t0 = (t0 // bucket) * bucket
        nb = int((t1 - t0) // bucket) + 1
        lo, hi = Q.rid_for_ms(t0), Q.rid_for_ms(t1, high=True)
        div = bucket * 100
        fsql, fargs = self._row_filter_sql(levels, srcs, file_ids)
        con = self.con()
        counts = [[0, 0, 0] for _ in range(nb)]

        def add(b, lvl, n):
            i = int(b - t0 // bucket)
            if 0 <= i < nb:
                counts[i][2 if lvl >= 6 else 1 if lvl == 5 else 0] += n

        try:
            if dev is None and not user_expr and not file_ids and not srcs and bucket >= 60_000:
                lsql = f' AND level IN ({",".join("?" * len(levels))})' if levels else ''
                for minute, lvl, n in con.execute(
                        f'SELECT minute, level, SUM(n) FROM hist_min WHERE minute BETWEEN ? AND ?{lsql} '
                        f'GROUP BY minute, level', [t0 // 60_000, t1 // 60_000] + levels):
                    add(minute * 60_000 // bucket, lvl, n)
            elif dev is None and not user_expr and not file_ids and bucket >= 3_600_000:
                hsql, hargs = [], []
                if levels:
                    hsql.append(f'level IN ({",".join("?" * len(levels))})')
                    hargs += levels
                if srcs:
                    hsql.append(f'src IN ({",".join("?" * len(srcs))})')
                    hargs += srcs
                w = (' AND ' + ' AND '.join(hsql)) if hsql else ''
                for hour, lvl, n in con.execute(
                        f'SELECT hour, level, SUM(n) FROM hist WHERE hour BETWEEN ? AND ?{w} GROUP BY hour, level',
                        [t0 // 3_600_000, t1 // 3_600_000] + hargs):
                    add(hour * 3_600_000 // bucket, lvl, n)
            else:
                parts, args = [], []
                if dev is not None:
                    dexpr = Q.device_expr(dev['terms'], kinds)
                    if dexpr:
                        parts.append('SELECT rowid AS rid FROM fts WHERE fts MATCH ? AND rowid BETWEEN ? AND ?')
                        args += [Q.combine(user_expr, dexpr), lo, hi]
                    if dself and dev['srcs']:
                        ss = [s for s in dev['srcs'] if not srcs or s in srcs]
                        if ss:
                            if user_expr:
                                parts.append('SELECT fts.rowid AS rid FROM fts CROSS JOIN records x ON x.rid=fts.rowid '
                                             f'WHERE fts MATCH ? AND fts.rowid BETWEEN ? AND ? '
                                             f'AND x.src IN ({",".join("?" * len(ss))})')
                                args += [user_expr, lo, hi] + ss
                            else:
                                parts.append(f'SELECT rid FROM records WHERE src IN ({",".join("?" * len(ss))}) '
                                             'AND rid BETWEEN ? AND ?')
                                args += ss + [lo, hi]
                    if not parts:
                        return self._hist_result(t0, bucket, counts)
                    inner = ' UNION '.join(parts)
                    sql = (f'SELECT (r.rid >> 15) / ? AS b, r.level, COUNT(*) FROM ({inner}) u '
                           f'JOIN records r ON r.rid = u.rid WHERE 1=1{fsql} GROUP BY b, r.level')
                    rows = con.execute(sql, [div] + args + fargs)
                elif user_expr:
                    sql = (f'SELECT (fts.rowid >> 15) / ? AS b, r.level, COUNT(*) FROM fts CROSS JOIN records r '
                           f'ON r.rid = fts.rowid WHERE fts MATCH ? AND fts.rowid BETWEEN ? AND ?{fsql} '
                           f'GROUP BY b, r.level')
                    rows = con.execute(sql, [div, user_expr, lo, hi] + fargs)
                else:
                    sql = (f'SELECT (r.rid >> 15) / ? AS b, r.level, COUNT(*) FROM records r '
                           f'WHERE r.rid BETWEEN ? AND ?{fsql} GROUP BY b, r.level')
                    rows = con.execute(sql, [div, lo, hi] + fargs)
                for b, lvl, n in rows:
                    add(b, lvl, n)
        except sqlite3.OperationalError as e:
            raise BadRequest(f'query error: {e}')
        return self._hist_result(t0, bucket, counts)

    @staticmethod
    def _hist_result(t0, bucket, counts):
        total = [sum(c[i] for c in counts) for i in range(3)]
        return {'t0': t0, 'bucket_ms': bucket, 'counts': counts, 'total': sum(total),
                'by_class': {'other': total[0], 'warn': total[1], 'error': total[2]}}

    # ------------------------------------------------------------------ context
    def record(self, rid: int):
        r = self.con().execute(f'SELECT {ROW_COLS} FROM records r WHERE r.rid = ?', (rid,)).fetchone()
        return self._row_dict(r) if r else None

    def context(self, rid: int, before=40, after=40) -> dict:
        rec = self.record(rid)
        if rec is None:
            raise BadRequest('no such record')
        f = self.files[rec['file_id']]
        p = self.content_path(f)
        before, after = max(0, min(before, 2000)), max(0, min(after, 2000))
        with open(p, 'rb') as fh:
            start = max(0, rec['off'] - 256 * 1024)
            fh.seek(start)
            pre = fh.read(rec['off'] - start)
            body = fh.read(rec['len'])
            post = fh.read(256 * 1024)
        pre_lines = pre.split(b'\n')
        if start > 0:
            pre_lines = pre_lines[1:]
        if pre_lines and pre_lines[-1] == b'':
            pre_lines = pre_lines[:-1]
        pre_lines = pre_lines[-before:] if before else []
        body_lines = body.split(b'\n')
        if body_lines and body_lines[-1] == b'':
            body_lines = body_lines[:-1]
        post_lines = post.split(b'\n')[:after]
        first = rec['line'] - len(pre_lines)
        lines = [F.clean_line(x) for x in pre_lines + body_lines + post_lines]
        return {'record': {**rec, 'vpath': f['vpath'], 'source': (self.sources.get(rec['src']) or {}).get('label')},
                'file': self.file_info(f['id'], brief=True), 'first_line': first, 'lines': lines,
                'hl_from': rec['line'], 'hl_to': rec['line'] + len(body_lines) - 1}

    # ------------------------------------------------------------------ files
    def file_info(self, fid: int, brief=False) -> dict:
        f = self.files.get(fid)
        if f is None:
            raise BadRequest('no such file')
        out = {k: f[k] for k in ('id', 'parent_id', 'name', 'vpath', 'kind', 'enc', 'size', 'csize', 'ctype', 'fmt',
                                 'tz', 'tz_confident', 'dup_of', 'indexed', 'skip_reason', 'app', 'family', 'src',
                                 'device_id', 'nlines', 'nrecords', 'ts_min', 'ts_max', 'nerr', 'nwarn', 'error')}
        out['lazy'] = bool(f.get('lazy_src'))
        out['source'] = (self.sources.get(f['src']) or {}).get('label') if f.get('src') else None
        if brief:
            return out
        crumbs = []
        p = f
        while p is not None and p['parent_id'] is not None:
            crumbs.append({'id': p['id'], 'name': p['name'], 'kind': p['kind']})
            p = self.files.get(p['parent_id'])
        out['crumbs'] = list(reversed(crumbs))
        if f.get('dup_of'):
            out['dup_vpath'] = (self.files.get(f['dup_of']) or {}).get('vpath')
        if f['kind'] == 'file' and out['size'] is None:
            out['size'] = self.content_size(f) if not f.get('lazy_src') else None
        return out

    def file_children(self, pid: int | None) -> list[dict]:
        if pid is None:
            pid = next((f['id'] for f in self.files.values() if f['parent_id'] is None), 1)
        out = []
        for cid in self.children.get(pid, []):
            f = self.files[cid]
            if f['kind'] == 'dir' and f['name'].startswith('support') and f['parent_id'] == 1 \
                    and not self.children.get(cid):
                continue
            nkids = len(self.children.get(cid, []))
            out.append({'id': cid, 'name': f['name'], 'kind': f['kind'], 'ctype': f['ctype'], 'size': f['size'],
                        'nrecords': f['nrecords'], 'nerr': f['nerr'], 'nwarn': f['nwarn'], 'ts_max': f['ts_max'],
                        'indexed': f['indexed'], 'skip_reason': f['skip_reason'], 'dup_of': f['dup_of'],
                        'device_id': f['device_id'], 'children': nkids, 'error': f['error']})
        # if the bundle was a tgz, its single wrapper folder is transparent
        if len(out) == 1 and out[0]['kind'] == 'dir' and pid == 1 and out[0]['name'].startswith('support'):
            return self.file_children(out[0]['id'])
        kind_order = {'dir': 0, 'archive': 1, 'file': 2}
        out.sort(key=lambda x: (kind_order.get(x['kind'], 3), x['name'].lower()))
        return out

    def subtree_stats(self, pid):
        """Aggregate record/error counts under a folder or archive."""
        stack, nrec, nerr, nwarn, nfiles = [pid], 0, 0, 0, 0
        while stack:
            cid = stack.pop()
            for k in self.children.get(cid, []):
                f = self.files[k]
                if f['kind'] == 'file':
                    nfiles += 1
                    nrec += f['nrecords'] or 0
                    nerr += f['nerr'] or 0
                    nwarn += f['nwarn'] or 0
                else:
                    stack.append(k)
        return {'files': nfiles, 'records': nrec, 'errors': nerr, 'warnings': nwarn}

    def _line_offsets(self, fid: int, path: str, step=512):
        with self._lock:
            hit = self._line_index.get(fid)
            if hit is not None:
                self._line_index.move_to_end(fid)
                return hit
        offs = [0]
        total = 0
        count = 0
        pos = 0
        with open(path, 'rb') as fh:
            while True:
                chunk = fh.read(8 * 1024 * 1024)
                if not chunk:
                    break
                i = -1
                while True:
                    i = chunk.find(b'\n', i + 1)
                    if i < 0:
                        break
                    count += 1
                    if count % step == 0:
                        offs.append(pos + i + 1)
                pos += len(chunk)
                total = pos
        res = {'step': step, 'offs': offs, 'lines': count + (1 if total and not self._ends_nl(path) else 0),
               'size': total}
        with self._lock:
            self._line_index[fid] = res
            while len(self._line_index) > 48:
                self._line_index.popitem(last=False)
        return res

    @staticmethod
    def _ends_nl(path):
        try:
            with open(path, 'rb') as fh:
                fh.seek(-1, os.SEEK_END)
                return fh.read(1) == b'\n'
        except OSError:
            return True

    def file_lines(self, fid: int, start: int, count: int) -> dict:
        f = self.files.get(fid)
        if f is None or f['kind'] != 'file':
            raise BadRequest('no such file')
        p = self.content_path(f)
        if not p or not os.path.exists(p):
            raise BadRequest('content not available')
        idx = self._line_offsets(fid, p)
        start = max(1, start)
        count = max(1, min(count, 5000))
        k = (start - 1) // idx['step']
        k = min(k, len(idx['offs']) - 1)
        line_no = k * idx['step'] + 1
        lines = []
        with open(p, 'rb') as fh:
            fh.seek(idx['offs'][k])
            for raw in fh:
                if line_no >= start:
                    if len(raw) > 64 * 1024:
                        raw = raw[:64 * 1024] + b' \xe2\x80\xa6[line truncated]'
                    lines.append(F.clean_line(raw))
                    if len(lines) >= count:
                        break
                line_no += 1
        return {'start': start, 'lines': lines, 'total': idx['lines'], 'size': idx['size']}

    def file_search(self, q: str, limit=300) -> list[dict]:
        """Files whose path contains every word of q (case-insensitive)."""
        words = [w for w in (q or '').lower().split() if w]
        if not words:
            return []
        out = []
        for f in self.files.values():
            if f['kind'] == 'dir':
                continue
            vp = f['vpath'].lower()
            if all(w in vp for w in words):
                out.append({'id': f['id'], 'vpath': f['vpath'], 'name': f['name'], 'kind': f['kind'],
                            'ctype': f['ctype'], 'size': f['size'], 'nrecords': f['nrecords'], 'nerr': f['nerr'],
                            'indexed': f['indexed'], 'device_id': f['device_id']})
        out.sort(key=lambda x: (len(x['vpath']), x['vpath']))
        return out[:limit]

    def file_find(self, fid: int, needle: str, start: int = 1, limit: int = 200) -> dict:
        """Case-insensitive substring search inside one file (works for every file, indexed or not)."""
        f = self.files.get(fid)
        p = self.content_path(f) if f else None
        if not p or not needle:
            return {'matches': []}
        nb = needle.lower().encode('utf-8')
        out = []
        with open(p, 'rb') as fh:
            for i, raw in enumerate(fh, 1):
                if i < start:
                    continue
                if nb in raw.lower():
                    out.append(i)
                    if len(out) >= limit:
                        break
        return {'matches': out, 'more': len(out) >= limit}

    def file_hex(self, fid: int, offset=0, length=4096) -> dict:
        f = self.files.get(fid)
        p = self.content_path(f) if f else None
        if not p:
            raise BadRequest('content not available')
        length = max(16, min(length, 65536))
        with open(p, 'rb') as fh:
            fh.seek(offset)
            data = fh.read(length)
        rows = []
        for i in range(0, len(data), 16):
            chunk = data[i:i + 16]
            rows.append([offset + i, chunk.hex(' '), ''.join(chr(b) if 32 <= b < 127 else '.' for b in chunk)])
        return {'offset': offset, 'rows': rows, 'size': self.content_size(f)}

    # ------------------------------------------------------------------ devices
    def device_list(self) -> list[dict]:
        out = []
        for d in self.devices.values():
            pf = d['info'].get('facets', {}).get('protect', {}) if not d['info'].get('console') else {}
            af = d['info'].get('facets', {}).get('access', {})
            out.append({
                'id': d['id'], 'mac': d['mac'], 'name': d['name'], 'model': d['model'], 'type': d['type'],
                'type_label': TYPE_LABELS.get(d['type'], d['type']), 'apps': d['apps'], 'ip': d['ip'],
                'state': d['state'], 'firmware': d['firmware'], 'mentions': d['mentions'], 'errors': d['errors'],
                'warnings': d['warnings'], 'first_ts': d['first_ts'], 'last_ts': d['last_ts'],
                'last_error_ts': d['last_error_ts'], 'has_archive': bool(d['archive_file_id']),
                'archive_file_id': d['archive_file_id'], 'door': d['info'].get('door'),
                'uptime': pf.get('uptime'), 'last_seen': pf.get('lastSeen') or (af.get('last_seen') or 0) * 1000 or None,
                'connected_since': pf.get('connectedSince'), 'last_disconnect': pf.get('lastDisconnect'),
                'sources': d['info'].get('sources', []),
            })
        return out

    def device_detail(self, did: int) -> dict:
        d = self.devices.get(did)
        if d is None:
            raise BadRequest('no such device')
        info = d['info']
        out = next(x for x in self.device_list() if x['id'] == did)
        out['facets'] = info.get('facets', {})
        out['ids'] = info.get('ids', {})
        out['names'] = info.get('names', [])
        out['terms'] = d['terms']
        out['extra_macs'] = info.get('extra_macs', [])
        out['hub_id'] = info.get('hub_id')
        out['srcs'] = d['srcs']
        related = []
        hub = info.get('hub_id')
        for o in self.devices.values():
            if o['id'] == did:
                continue
            oi = o['info']
            if hub and (oi.get('ids', {}).get('access_id') == hub) and o['type'] == 'access-hub':
                related.append({'id': o['id'], 'name': o['name'], 'type': o['type'], 'why': 'connected hub'})
            elif d['type'] == 'access-hub' and oi.get('hub_id') and oi.get('hub_id') == info.get('ids', {}).get('access_id'):
                related.append({'id': o['id'], 'name': o['name'], 'type': o['type'],
                                'why': f'reader on {oi.get("door") or "door"}'})
            elif info.get('door') and oi.get('door') == info.get('door'):
                related.append({'id': o['id'], 'name': o['name'], 'type': o['type'], 'why': 'same door'})
        out['related'] = related
        if d['archive_file_id']:
            out['archive'] = self.file_info(d['archive_file_id'], brief=True)
            out['archive_stats'] = self.subtree_stats(d['archive_file_id'])
        return out

    # ------------------------------------------------------------------ sources & signatures
    def source_list(self) -> dict:
        apps = {}
        for s in self.sources.values():
            if not s['nrecords']:
                continue
            a = apps.setdefault(s['app'], {'app': s['app'], 'label': C.APP_LABELS.get(s['app'], s['app']),
                                           'records': 0, 'errors': 0, 'warnings': 0, 'sources': []})
            a['records'] += s['nrecords']
            a['errors'] += s['nerr']
            a['warnings'] += s['nwarn']
            a['sources'].append({k: s[k] for k in ('id', 'label', 'nfiles', 'nrecords', 'nerr', 'nwarn', 'ts_min',
                                                   'ts_max', 'device_id')})
        order = ['system', 'core', 'protect', 'access', 'ulp', 'uid', 'network', 'device', 'other']
        out = sorted(apps.values(), key=lambda a: order.index(a['app']) if a['app'] in order else 50)
        for a in out:
            a['sources'].sort(key=lambda s: -s['nrecords'])
        return {'apps': out}

    def signatures(self, p: dict) -> dict:
        minlvl = _int(p.get('level'), 6)
        srcs = set(_ints(p.get('srcs')))
        for app in [a for a in (p.get('apps') or '').split(',') if a]:
            srcs.update(self.src_by_app.get(app, []))
        dev = _int(p.get('device'))
        q = (p.get('q') or '').strip().lower()
        sql = 'SELECT * FROM signatures WHERE level >= ?'
        args: list = [minlvl]
        if p.get('explicit') == '1':
            sql += ' AND inferred = 0'
        if srcs:
            sql += f' AND src IN ({",".join("?" * len(srcs))})'
            args += sorted(srcs)
        t0, t1 = _int(p.get('from')), _int(p.get('to'))
        if t0:
            sql += ' AND last_ts >= ?'
            args.append(t0)
        if t1:
            sql += ' AND first_ts <= ?'
            args.append(t1)
        if q:
            sql += ' AND lower(template) LIKE ?'
            args.append(f'%{q}%')
        if dev:
            dsrcs = self.devices.get(dev, {}).get('srcs', [])
            sql += f' AND (devices LIKE ?' + (f' OR src IN ({",".join("?" * len(dsrcs))})' if dsrcs else '') + ')'
            args.append(f'%{dev}%')
            args += dsrcs
        sort = 'last_ts DESC' if p.get('sort') == 'last' else 'n DESC'
        limit = max(1, min(_int(p.get('limit'), 300), 2000))
        sql += f' ORDER BY {sort} LIMIT ?'
        args.append(limit)
        rows = []
        for r in self.con().execute(sql, args):
            d = dict(r)
            d['sample_rid'] = str(d['sample_rid']) if d['sample_rid'] is not None else None
            d['days'] = json.loads(d['days'] or '{}')
            d['devices'] = json.loads(d['devices'] or '[]')
            s = self.sources.get(d['src']) or {}
            d['source'] = s.get('label')
            d['app'] = s.get('app')
            rows.append(d)
        return {'rows': rows}

    def crash_files(self) -> list[dict]:
        out = []
        for f in self.files.values():
            if f['kind'] == 'file' and CRASH_RX.search(f['vpath']) and (f['size'] or 0) > 0 \
                    and f['ctype'] not in ('binary', 'empty'):
                out.append({'id': f['id'], 'vpath': f['vpath'], 'name': f['name'], 'size': f['size'],
                            'device_id': f['device_id'], 'app': f['app'], 'ts_max': f['ts_max']})
        out.sort(key=lambda x: x['vpath'])
        return out

    # ------------------------------------------------------------------ overview
    def overview(self) -> dict:
        con = self.con()
        m = self.meta
        console = next((d for d in self.devices.values() if d['type'] == 'console'), None)
        basic = self.read_json('unifi-core/basicInfo.json') or {}
        summary = basic.get('summary', {})
        levels = {r[0]: r[1] for r in con.execute(
            'SELECT level, SUM(n) FROM hist GROUP BY level')}
        types = {}
        for d in self.devices.values():
            t = types.setdefault(d['type'], {'type': d['type'], 'label': TYPE_LABELS.get(d['type'], d['type']),
                                             'total': 0, 'online': 0, 'offline': 0})
            t['total'] += 1
            st = (d['state'] or '').upper()
            if st == 'CONNECTED':
                t['online'] += 1
            elif st:
                t['offline'] += 1
        types = sorted(types.values(), key=lambda t: TYPE_ORDER.index(t['type']) if t['type'] in TYPE_ORDER else 99)
        top_src = []
        for s in sorted(self.sources.values(), key=lambda s: -(s['nerr'] or 0))[:12]:
            if s['nerr']:
                top_src.append({'id': s['id'], 'label': s['label'], 'app': s['app'], 'errors': s['nerr'],
                                'warnings': s['nwarn'], 'records': s['nrecords']})
        return {
            'bundle': {'name': m.get('bundle_name'), 'source': m.get('source'), 'capture_ms': int(m['capture_us']) // 1000
                       if m.get('capture_us') else None, 'console_tz': self.console_tz, 'ts_min': self.ts_min,
                       'ts_max': self.ts_max, 'records': int(m.get('records') or 0),
                       'files_indexed': int(m.get('files_indexed') or 0), 'files_total': sum(
                           1 for f in self.files.values() if f['kind'] == 'file'),
                       'archives': sum(1 for f in self.files.values() if f['kind'] == 'archive'),
                       'index_seconds': m.get('index_seconds'), 'indexed_at': int(m.get('indexed_at') or 0),
                       'catalog_errors': json.loads(m.get('catalog_errors') or '[]')},
            'console': self._console_overview(console, summary),
            'levels': {F.LEVEL_NAMES.get(k, str(k)) or 'none': v for k, v in levels.items()},
            'device_types': types,
            'top_sources': top_src,
            'health': self._health(summary),
            'reboots': self._reboots(),
            'access': self._access_overview(),
        }

    def _access_overview(self):
        try:
            row = self.access().con().execute(
                "SELECT SUM(kind='access' AND result='granted'), SUM(kind='access' AND result='denied'), "
                "SUM(kind='output'), COUNT(*) FROM events").fetchone()
        except Exception:
            return None
        if not row or not row[3]:
            return None
        return {'granted': row[0] or 0, 'denied': row[1] or 0, 'pulses': row[2] or 0, 'events': row[3]}

    def _console_overview(self, console, summary):
        if not console:
            return None
        fac = console['info'].get('facets', {})
        sysid = fac.get('system', {}).get('system-id', {})
        hal = fac.get('system', {}).get('ubnthal', {})
        nvr = fac.get('protect', {})
        os_rel = self.read_vpath('system/os-release') or ''
        pretty = re.search(r'PRETTY_NAME="([^"]+)"', os_rel)
        return {
            'id': console['id'], 'name': console['name'], 'model': console['model'],
            'market': console['info'].get('market'), 'mac': console['mac'], 'ip': console['ip'],
            'firmware': console['firmware'], 'os_version': summary.get('UniFi OS Version'),
            'release_channel': summary.get('UniFi OS Release channel'), 'debian': pretty.group(1) if pretty else None,
            'apps': summary.get('Applications', []), 'cpu': summary.get('CPU'), 'memory': summary.get('Memory'),
            'storage': summary.get('Storage', []), 'hwrev': sysid.get('board.hwrev'), 'bom': sysid.get('board.bom'),
            'cpu_model': hal.get('cpu'), 'ram': hal.get('ramsize'), 'mfg_week': hal.get('mfgweek'),
            'timezone': self.console_tz, 'protect_version': nvr.get('version'), 'uptime_s': self._uptime(),
        }

    def _uptime(self):
        t = self.read_vpath('system/process/top', 4096) or ''
        m = re.search(r'up\s+((\d+)\s+days?,\s*)?(\d+):(\d+)', t)
        if m:
            return int(m.group(2) or 0) * 86400 + int(m.group(3)) * 3600 + int(m.group(4)) * 60
        m = re.search(r'up\s+((\d+)\s+days?,\s*)?(\d+)\s+min', t)
        if m:
            return int(m.group(2) or 0) * 86400 + int(m.group(3)) * 60
        return None

    def _health(self, summary):
        h = []
        if self.meta.get('tz_warning') and self.meta['tz_warning'] != 'None':
            h.append({'area': 'Times', 'item': 'time zone database', 'ok': False, 'detail': self.meta['tz_warning']})
        mdstat = self.read_vpath('system/storage/mdstat') or ''
        for m in re.finditer(r'^(md\d+)\s*:\s*(\w+)\s+(\w+)\s+([^\n]+)\n\s+(\d+) blocks.*?\[(\d+)/(\d+)\]\s*\[([U_]+)\]',
                             mdstat, re.M):
            ok = '_' not in m.group(8)
            h.append({'area': 'RAID', 'item': f'{m.group(1)} ({m.group(3)})', 'ok': ok,
                      'detail': f'{m.group(6)}/{m.group(7)} disks active [{m.group(8)}]'})
        if 'resync' in mdstat or 'recovery' in mdstat:
            pm = re.search(r'(resync|recovery)\s*=\s*([\d.]+%)', mdstat)
            h.append({'area': 'RAID', 'item': 'rebuild', 'ok': False, 'detail': pm.group(0) if pm else 'in progress'})
        for f in sorted(self.files.values(), key=lambda x: x['vpath']):
            if f['kind'] == 'file' and re.match(r'system/storage/smartctl-sd\w+$', f['vpath']):
                t = self.read_vpath(f['vpath'], 256 * 1024) or ''
                res = re.search(r'overall-health self-assessment test result:\s*(\w+)', t)
                model = re.search(r'(?:Device Model|Model Number):\s*(.+)', t)
                temp = re.search(r'Temperature_Celsius.*?\s(\d+)(?:\s|\()', t)
                realloc = re.search(r'Reallocated_Sector_Ct.*?\s(\d+)\s*$', t, re.M)
                pending = re.search(r'Current_Pending_Sector.*?\s(\d+)\s*$', t, re.M)
                poh = re.search(r'Power_On_Hours.*?\s(\d+)(?:\s|$)', t, re.M)
                bad = (realloc and int(realloc.group(1)) > 0) or (pending and int(pending.group(1)) > 0)
                detail = []
                if model:
                    detail.append(model.group(1).strip())
                if temp:
                    detail.append(f'{temp.group(1)} °C')
                if poh:
                    detail.append(f'{int(poh.group(1)):,} h powered on')
                if realloc:
                    detail.append(f'reallocated {realloc.group(1)}')
                if pending:
                    detail.append(f'pending {pending.group(1)}')
                h.append({'area': 'Disk', 'item': f['name'].replace('smartctl-', ''),
                          'ok': (res is None or res.group(1) == 'PASSED') and not bad,
                          'detail': (res.group(1) if res else 'no SMART verdict') + ' · ' + ' · '.join(detail)})
        for st in summary.get('Storage', []) or []:
            if st.get('size'):
                pct = 100 * st['used'] / st['size']
                item = 'recording volume (RAID)' if st.get('type') == 'raid' else (
                    'system flash' if st.get('mountPoint') == '/' else f"{st.get('type')} {st.get('mountPoint')}")
                h.append({'area': 'Storage', 'item': item, 'ok': pct < 95,
                          'detail': f"{pct:.1f}% used of {st['size'] / 1e12:.2f} TB"
                          if st['size'] > 1e11 else f"{pct:.1f}% used of {st['size'] / 1e9:.1f} GB"})
        mem = summary.get('Memory') or {}
        if mem.get('total'):
            avail = mem.get('available', 0) / mem['total'] * 100
            h.append({'area': 'Memory', 'item': 'available', 'ok': avail > 10,
                      'detail': f"{avail:.0f}% available ({mem.get('available', 0) / 1024:.0f} MB of "
                                f"{mem['total'] / 1024:.0f} MB)"})
        cpu = summary.get('CPU') or {}
        if cpu.get('temperature') is not None:
            h.append({'area': 'CPU', 'item': 'temperature', 'ok': cpu['temperature'] < 85,
                      'detail': f"{cpu['temperature']} °C, load {cpu.get('currentload', 0):.2f}"})
        failed = (self.read_vpath('system/systemd/systemd-failed') or '').strip()
        units = [ln.split()[1] if ln.split()[0] in ('●', '*') else ln.split()[0]
                 for ln in failed.splitlines() if '.service' in ln or '.mount' in ln or '.timer' in ln]
        h.append({'area': 'Services', 'item': 'systemd failed units', 'ok': not units,
                  'detail': ', '.join(units) if units else 'none'})
        rr = (self.read_vpath('system/persistent/system/reset-reason') or '').strip()
        if rr:
            h.append({'area': 'Boot', 'item': 'last reset reason', 'ok': True, 'detail': rr[:200]})
        return h

    def _reboots(self):
        t = self.read_vpath('system/var/log/reboot-time.log') or ''
        out = []
        for line in t.splitlines():
            m = re.match(r'(\S+)\s+(.*)', line)
            if not m:
                continue
            ts = None
            r = F.match_timestamp(m.group(1), F.DEFAULT_ORDER, F.Ctx((self.ts_max or 0) * 1000))
            if r and r[1] == 'aware':
                ts = r[2] // 1000
            txt = m.group(2)
            kind = 'upgrade' if 'upgrade' in txt else 'power loss' if 'poweroff' in txt else \
                'reset' if 'reset' in txt else 'reboot'
            out.append({'ts': ts, 'kind': kind, 'text': txt})
        return out
