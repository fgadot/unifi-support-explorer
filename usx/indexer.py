"""Build the search index for one support bundle."""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
import time
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait

from . import catalog as C
from . import db as D
from . import devices as DV
from . import formats as F
from . import query as Q
from .parser import FILE_KEY_MASK, parse_file

INDEXABLE = ('log', 'text', 'json')


def default_cache_root() -> str:
    env = os.environ.get('USX_CACHE')
    if env:
        return env
    if sys.platform == 'darwin':
        return os.path.expanduser('~/Library/Caches/unifi-support-explorer')
    if sys.platform == 'win32':
        base = os.environ.get('LOCALAPPDATA') or os.path.expanduser('~\\AppData\\Local')
        return os.path.join(base, 'unifi-support-explorer')
    return os.path.join(os.environ.get('XDG_CACHE_HOME', os.path.expanduser('~/.cache')), 'unifi-support-explorer')


def bundle_dir(source: str, cache_root: str | None = None) -> str:
    return os.path.join(cache_root or default_cache_root(), C.cache_key(source))


def is_indexed(source: str, cache_root: str | None = None) -> str | None:
    d = bundle_dir(source, cache_root)
    p = os.path.join(d, 'index.db')
    if not os.path.exists(p):
        return None
    try:
        con = sqlite3.connect(f'file:{p}?mode=ro', uri=True)
        ok = (D.get_meta(con, 'complete') == '1' and D.get_meta(con, 'schema') == D.SCHEMA_VERSION
              and D.get_meta(con, 'signature') == C.bundle_signature(source))
        con.close()
        return d if ok else None
    except sqlite3.Error:
        return None


class Progress:
    def __init__(self, log=print, status: dict | None = None):
        self.log = log
        self.status = status if status is not None else {}
        self.t0 = time.time()

    def phase(self, name, **kw):
        self.status.update(phase=name, **kw)
        self.log(f'[{time.time() - self.t0:6.1f}s] {name}' + (f' {kw}' if kw else ''))

    def update(self, **kw):
        self.status.update(kw)


def index_bundle(source: str, cache_root: str | None = None, workers: int | None = None,
                 log=print, status: dict | None = None, force=False) -> str:
    source = os.path.abspath(os.path.expanduser(source))
    if not os.path.exists(source):
        raise FileNotFoundError(source)
    if not force:
        done = is_indexed(source, cache_root)
        if done:
            log(f'Index is up to date: {done}')
            return done
    out_dir = bundle_dir(source, cache_root)
    build_dir = out_dir + '.building'
    if os.path.exists(build_dir):
        shutil.rmtree(build_dir)
    os.makedirs(build_dir)
    pr = Progress(log, status)
    t_start = time.time()

    # ---------------------------------------------------------------- catalogue
    pr.phase('cataloguing files')
    ref_us = C.detect_capture_time(source, [], build_dir)
    if ref_us is None and os.path.isdir(source):
        trace_dir = os.path.join(source, 'system', 'ubnt-report')
        for name in sorted(os.listdir(trace_dir)) if os.path.isdir(trace_dir) else []:
            try:
                ref_us = int(json.load(open(os.path.join(trace_dir, name), encoding='utf-8'))['meta']['timestamp']) * 1_000_000
                break
            except Exception:
                pass
    if ref_us is None:
        ref_us = int(os.stat(source).st_mtime * 1_000_000)
    cat = C.Cataloger(build_dir, ref_us, log=log)
    nodes = cat.run(source)
    C.assign_apps_and_families(nodes)
    C.mark_duplicates(nodes, build_dir)
    console_tz = C.detect_console_tz(nodes, build_dir)
    tz_warning = None
    if console_tz not in ('UTC', 'Etc/UTC'):
        try:
            from zoneinfo import ZoneInfo
            ZoneInfo(console_tz)
        except Exception:
            tz_warning = (f'The time zone database is missing on this computer, so "{console_tz}" cannot be used: '
                          f'lines written without a UTC offset are read as UTC. Install it with: '
                          f'python -m pip install tzdata — then re-index.')
            log('WARNING: ' + tz_warning)
    C.decide_timezones(nodes, console_tz, ref_us)
    pr.phase('catalogued', nodes=len(nodes), materialised_mb=round(cat.bytes_materialised / 1e6))

    # ---------------------------------------------------------------- devices
    devices = DV.build_devices(nodes, build_dir)
    dev_by_mac = {d['mac']: d for d in devices}
    for d in devices:
        for em in d.get('extra_macs', []):
            dev_by_mac[em] = d
    by_id = {n['id']: n for n in nodes}
    root_dev = {}
    for n in nodes:
        if n.get('device_mac') and n['device_mac'] in dev_by_mac:
            root_dev[n['id']] = dev_by_mac[n['device_mac']]['id']
            dev_by_mac[n['device_mac']]['archive_file_id'] = n['id']
    for n in nodes:
        ar = n.get('archive_root')
        if ar and ar in root_dev:
            n['device_id'] = root_dev[ar]
        elif n['kind'] != 'file':
            p = n
            while p is not None and p['id'] not in root_dev:
                p = by_id.get(p['parent_id'])
            if p is not None:
                n['device_id'] = root_dev[p['id']]
    dev_name = {d['id']: d['name'] for d in devices}

    # ---------------------------------------------------------------- sources
    sources: dict[str, dict] = {}
    for n in nodes:
        if n['kind'] != 'file':
            continue
        if n.get('archive_root'):
            root = by_id[n['archive_root']]
            key = f'archive:{root["vpath"]}'
            did = n.get('device_id')
            label = f'{dev_name.get(did, root["name"])} — support file' if did else root['name']
        else:
            key = n['family']
            label = n['family']
            did = None
        s = sources.get(key)
        if s is None:
            s = {'id': len(sources) + 1, 'app': n['app'], 'family': key, 'label': label, 'device_id': did,
                 'nfiles': 0}
            sources[key] = s
        s['nfiles'] += 1
        n['src'] = s['id']

    # ---------------------------------------------------------------- database
    db_path = os.path.join(build_dir, 'index.db')
    con = D.build_connection(db_path)
    meta = {
        'schema': D.SCHEMA_VERSION, 'source': source, 'signature': C.bundle_signature(source),
        'bundle_name': os.path.basename(source.rstrip('/')), 'capture_us': ref_us,
        'console_tz': console_tz, 'catalog_errors': json.dumps(cat.errors[:200]),
        'indexed_at': int(time.time()), 'complete': '0', 'tz_warning': tz_warning,
    }
    for k, v in meta.items():
        D.set_meta(con, k, v)

    tasks = []
    fkeys = 0
    for n in nodes:
        if n['kind'] != 'file':
            continue
        index = (n.get('ctype') in INDEXABLE and not n.get('dup_of') and not n.get('skip_reason')
                 and (n.get('size') or 0) > 0 and not n.get('lazy_src'))
        n['indexed'] = 1 if index else 0
        if not index:
            continue
        fkeys += 1
        path = os.path.join(build_dir, n['blob']) if n.get('blob') else n['disk_path']
        tasks.append({'file_id': n['id'], 'fkey': ((fkeys - 1) % FILE_KEY_MASK) + 1, 'path': path,
                      'ctype': n['ctype'], 'fmt': n.get('fmt'), 'tz': n.get('tz') or console_tz,
                      'ref_us': ref_us, 'src': n['src'], 'dev': n.get('device_id'), 'size': n.get('size') or 0})
    key_overflow = fkeys > FILE_KEY_MASK
    tasks.sort(key=lambda t: -t['size'])
    total_bytes = sum(t['size'] for t in tasks)
    pr.phase('indexing', files=len(tasks), mb=round(total_bytes / 1e6), devices=len(devices))

    # ---------------------------------------------------------------- parse + insert
    sig_agg: dict[tuple, list] = {}
    hist_agg: dict[tuple, int] = {}
    hist_min: dict[tuple, int] = {}
    file_stats: dict[int, dict] = {}
    nrec = 0
    done_bytes = 0
    nworkers = workers or max(2, (os.cpu_count() or 4) - 1)
    ins_rec = 'INSERT INTO records VALUES (?,?,?,?,?,?,?,?,?,?,?)'
    ins_fts = 'INSERT INTO fts(rowid, body) VALUES (?,?)'
    last_log = 0.0
    timing = {'records': 0.0, 'fts': 0.0, 'main': 0.0}
    with ProcessPoolExecutor(max_workers=nworkers) as ex:
        pending = set()
        it = iter(tasks)
        sizes = {}

        def submit_more():
            while len(pending) < nworkers * 2:
                t = next(it, None)
                if t is None:
                    return
                fut = ex.submit(parse_file, t)
                sizes[fut] = t['size']
                pending.add(fut)
        submit_more()
        while pending:
            finished, _ = wait(pending, return_when=FIRST_COMPLETED)
            for fut in finished:
                pending.discard(fut)
                done_bytes += sizes.pop(fut, 0)
                t_a = time.perf_counter()
                try:
                    res = fut.result()
                except Exception as exc:  # one unreadable file must not abort the index
                    log(f'  parse error: {exc}')
                    continue
                rows, bodies = res['rows'], res['bodies']
                if rows:
                    if key_overflow:
                        con.execute('SAVEPOINT batch')
                        try:
                            con.executemany(ins_rec, rows)
                        except sqlite3.IntegrityError:
                            con.execute('ROLLBACK TO batch')
                            rows = _insert_with_bumps(con, rows)
                        con.execute('RELEASE batch')
                    else:
                        t_b = time.perf_counter()
                        con.executemany(ins_rec, rows)
                        timing['records'] += time.perf_counter() - t_b
                    t_b = time.perf_counter()
                    con.executemany(ins_fts, zip((r[0] for r in rows), bodies))
                    timing['fts'] += time.perf_counter() - t_b
                timing['main'] += time.perf_counter() - t_a
                nrec += len(rows)
                file_stats[res['file_id']] = res['stats']
                for (lvl, minute), c in res['hist'].items():
                    k = (res['src'], lvl, minute // 60)
                    hist_agg[k] = hist_agg.get(k, 0) + c
                    k2 = (lvl, minute)
                    hist_min[k2] = hist_min.get(k2, 0) + c
                for tmpl, s in res['sigs'].items():
                    k = (res['src'], tmpl)
                    a = sig_agg.get(k)
                    if a is None:
                        sig_agg[k] = [s[0], s[1], s[2], s[3], s[4], s[5], dict(s[6]),
                                      {res['dev']} if res['dev'] else set()]
                    else:
                        a[0] = max(a[0], s[0])
                        a[1] = a[1] and s[1]
                        a[2] += s[2]
                        a[3] = min(a[3], s[3])
                        if s[4] >= a[4]:
                            a[4], a[5] = s[4], s[5]
                        for dday, c in s[6].items():
                            a[6][dday] = a[6].get(dday, 0) + c
                        if res['dev']:
                            a[7].add(res['dev'])
            submit_more()
            now = time.time()
            if now - last_log > 2:
                last_log = now
                pct = 100 * done_bytes / total_bytes if total_bytes else 100
                pr.update(percent=round(pct, 1), records=nrec)
                log(f'  {pct:5.1f}%  {nrec:,} records')
    con.commit()
    pr.phase('parsed', records=nrec, **{f't_{k}': round(v, 1) for k, v in timing.items()})

    # ---------------------------------------------------------------- write catalogue tables
    file_rows = []
    for n in nodes:
        st = file_stats.get(n['id'], {})
        file_rows.append((
            n['id'], n['parent_id'], n['name'], n['vpath'], n['kind'], n.get('enc'), n.get('disk_path'),
            n.get('blob'), n.get('lazy_src'), n.get('size'), n.get('csize'), n.get('sha1'), n.get('ctype'),
            n.get('fmt'), n.get('tz'), n.get('tz_confident'), n.get('dup_of'), n.get('indexed', 0),
            n.get('skip_reason'), n.get('app'), n.get('family'), n.get('src'), n.get('archive_root'),
            n.get('device_id'), st.get('nlines'), st.get('nrecords'), st.get('ts_min'), st.get('ts_max'),
            st.get('nerr', 0), st.get('nwarn', 0), n.get('error')))
    con.executemany(f'INSERT INTO files VALUES ({",".join("?" * 31)})', file_rows)
    for s in sources.values():
        con.execute('INSERT INTO sources(id, app, family, label, device_id, nfiles) VALUES (?,?,?,?,?,?)',
                    (s['id'], s['app'], s['family'], s['label'], s['device_id'], s['nfiles']))
    con.execute("""UPDATE sources SET
        nrecords = (SELECT COALESCE(SUM(nrecords),0) FROM files WHERE files.src = sources.id),
        nerr = (SELECT COALESCE(SUM(nerr),0) FROM files WHERE files.src = sources.id),
        nwarn = (SELECT COALESCE(SUM(nwarn),0) FROM files WHERE files.src = sources.id),
        ts_min = (SELECT MIN(ts_min) FROM files WHERE files.src = sources.id),
        ts_max = (SELECT MAX(ts_max) FROM files WHERE files.src = sources.id)""")
    con.executemany('INSERT INTO hist VALUES (?,?,?,?)', ((k[0], k[1], k[2], v) for k, v in hist_agg.items()))
    con.executemany('INSERT INTO hist_min VALUES (?,?,?)', ((k[0], k[1], v) for k, v in hist_min.items()))
    con.executemany(
        'INSERT INTO signatures(src, level, inferred, template, n, first_ts, last_ts, sample_rid, days, devices) '
        'VALUES (?,?,?,?,?,?,?,?,?,?)',
        ((k[0], a[0], a[1], k[1], a[2], a[3], a[4], a[5], json.dumps(a[6]), json.dumps(sorted(a[7])))
         for k, a in sig_agg.items()))
    con.commit()

    pr.phase('building indexes')
    con.executescript(D.POST_INDEXES)
    con.commit()

    # ---------------------------------------------------------------- devices + stats
    pr.phase('device statistics')
    for d in devices:
        expr = Q.device_expr(d['terms'])
        mentions = errors = warnings = 0
        first = last = last_err = None
        if expr:
            row = con.execute(
                'SELECT COUNT(*), SUM(r.level>=6), SUM(r.level=5), MIN(r.ts), MAX(r.ts), '
                'MAX(CASE WHEN r.level>=6 THEN r.ts END) FROM fts JOIN records r ON r.rid=fts.rowid '
                'WHERE fts MATCH ? AND fts.rowid > 0', (expr,)).fetchone()
            mentions, errors, warnings = row[0] or 0, row[1] or 0, row[2] or 0
            first, last, last_err = row[3], row[4], row[5]
        row = con.execute('SELECT COUNT(*), SUM(level>=6), SUM(level=5), MIN(ts), MAX(ts), '
                          'MAX(CASE WHEN level>=6 THEN ts END) FROM records '
                          'WHERE src IN (SELECT id FROM sources WHERE device_id=?) AND rid > 0',
                          (d['id'],)).fetchone()
        if row and row[0]:
            mentions += row[0]
            errors += row[1] or 0
            warnings += row[2] or 0
            first = min(x for x in (first, row[3]) if x is not None)
            last = max(x for x in (last, row[4]) if x is not None)
            le = [x for x in (last_err, row[5]) if x is not None]
            last_err = max(le) if le else None
        info = {k: v for k, v in d.items() if k not in ('terms',)}
        con.execute(
            'INSERT INTO devices(id, mac, name, model, type, apps, ip, state, firmware, info, terms, mentions, '
            'errors, warnings, first_ts, last_ts, last_error_ts, archive_file_id) '
            'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
            (d['id'], d['mac'], d['name'], d.get('model'), d['type'], json.dumps(d['apps']), d.get('ip'),
             d.get('state'), d.get('firmware'), json.dumps(info, default=str), json.dumps(d['terms']),
             mentions, errors, warnings, first, last, last_err, d.get('archive_file_id')))
    con.commit()

    pr.phase('optimising full-text index')
    con.execute("INSERT INTO fts(fts) VALUES('optimize')")
    con.commit()
    con.execute('ANALYZE')
    ts = con.execute('SELECT MIN(ts), MAX(ts) FROM records WHERE rid > 0').fetchone()
    D.set_meta(con, 'ts_min', ts[0])
    D.set_meta(con, 'ts_max', ts[1])
    D.set_meta(con, 'records', nrec)
    D.set_meta(con, 'files_indexed', len(tasks))
    D.set_meta(con, 'index_seconds', round(time.time() - t_start, 1))
    D.set_meta(con, 'complete', '1')
    con.commit()
    con.execute('PRAGMA journal_mode=DELETE')
    con.close()

    # ---------------------------------------------------------------- swap in atomically
    if os.path.exists(out_dir):
        shutil.rmtree(out_dir)
    os.rename(build_dir, out_dir)
    # blob paths are relative, so the moved cache keeps working
    pr.phase('doors & gates events')
    try:
        from . import access as A
        from .store import Bundle
        A.ensure(Bundle(out_dir), log)
    except Exception as e:  # the log index is usable even if this step fails
        log(f'access events skipped: {e}')
    pr.phase('done', seconds=round(time.time() - t_start, 1), records=nrec)
    return out_dir


def _insert_with_bumps(con, rows):
    """Fallback when more than 32767 files share the file-key space: move clashing rids forward."""
    out = []
    for r in rows:
        rid = r[0]
        while True:
            try:
                con.execute('INSERT INTO records VALUES (?,?,?,?,?,?,?,?,?,?,?)', (rid,) + tuple(r[1:]))
                break
            except sqlite3.IntegrityError:
                rid += 1 << 15 if rid > 0 else -1
        out.append((rid,) + tuple(r[1:]))
    return out
