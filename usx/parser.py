"""Worker: parse one file into records (runs in a process pool)."""
from __future__ import annotations

import re

from . import formats as F

MAX_REC_LINES = 2000
MAX_REC_BYTES = 512 * 1024
BODY_MAX = 4 * 1024 * 1024        # text indexed per record (minified JSON files are one long line)
FILE_KEY_BITS = 15
FILE_KEY_MASK = (1 << FILE_KEY_BITS) - 1
_R_JMSG = re.compile(r'"(?:message|msg)"\s*:\s*"((?:[^"\\]|\\.){0,600})')
_R_JLOGGER = re.compile(r'"(?:logger|channel|name)"\s*:\s*"([^"]{1,60})"')


def make_rid(ts_us: int, fkey: int, used: set, nxt: dict) -> int:
    base = ts_us // 10
    k = nxt.get(base, base)
    while k in used:
        k += 1
    used.add(k)
    nxt[base] = k + 1
    return (k << FILE_KEY_BITS) | fkey


def parse_file(task: dict) -> dict:
    """task: file_id, fkey, path, ctype, fmt, tz, ref_us, src, dev"""
    file_id = task['file_id']
    fkey = task['fkey']
    src = task['src']
    dev = task['dev']
    log_mode = task['ctype'] == 'log'
    ctx = F.Ctx(task['ref_us'])
    conv = F.TzConverter(task['tz'])
    order = F.fmt_order(task['fmt'])
    match_ts = F.match_timestamp
    detect_level = F.detect_level
    clean = F.clean_line

    rows: list[tuple] = []
    bodies: list[str] = []
    sigs: dict = {}
    hist: dict = {}
    used: set = set()
    nxt: dict = {}
    stats = {'nrecords': 0, 'ts_min': None, 'ts_max': None, 'nerr': 0, 'nwarn': 0, 'nlines': 0}
    untimed = [0]
    sticky = [None]
    ts_lo = task['ref_us'] - 3 * 366 * 86_400_000_000      # older than 3 years: clock was not set
    ts_hi = task['ref_us'] + 2 * 86_400_000_000

    # current record: [line, nlines, off, length, ts_us, level, flags, parts, msg, fmt]
    cur = None

    def flush(rec):
        if rec is None:
            return
        line, nlines, off, length, ts_us, level, flags, parts, msg, fmt = rec
        body = '\n'.join(parts) if len(parts) > 1 else parts[0]
        if len(body) > BODY_MAX:
            body = body[:BODY_MAX]
        if ts_us is not None:
            if level == 0:
                level = F.infer_level(body[:800])
                flags |= F.FLAG_INFERRED
            rid = make_rid(ts_us, fkey, used, nxt)
            ts_ms = ts_us // 1000
            if stats['ts_min'] is None or ts_ms < stats['ts_min']:
                stats['ts_min'] = ts_ms
            if stats['ts_max'] is None or ts_ms > stats['ts_max']:
                stats['ts_max'] = ts_ms
            cont = flags & F.FLAG_CONT
            if not cont:
                hk = (level, ts_ms // 60_000)
                hist[hk] = hist.get(hk, 0) + 1
            if level >= F.WARN:
                tmpl = F.signature(msg if msg is not None else body.split('\n', 1)[0])
                if tmpl:
                    s = sigs.get(tmpl)
                    day = ts_ms // 86_400_000
                    if s is None:
                        sigs[tmpl] = [level, flags & F.FLAG_INFERRED, 1, ts_ms, ts_ms, rid, {day: 1}]
                    else:
                        if level > s[0]:
                            s[0] = level
                        s[2] += 1
                        if ts_ms < s[3]:
                            s[3] = ts_ms
                        if ts_ms >= s[4]:
                            s[4] = ts_ms
                            s[5] = rid
                        s[6][day] = s[6].get(day, 0) + 1
        else:
            # ascending within the file (FTS5 inserts are fastest in rowid order), unique per file
            rid = -((file_id + 1) << 32) + untimed[0]
            untimed[0] += 1
            ts_ms = None
        if flags & F.FLAG_CONT:
            pass
        elif level >= F.ERROR:
            stats['nerr'] += 1
        elif level == F.WARN:
            stats['nwarn'] += 1
        stats['nrecords'] += 1
        rows.append((rid, file_id, line, nlines, off, length, ts_ms, level, flags, src, dev))
        bodies.append(body)

    line_no = 0
    off = 0
    with open(task['path'], 'rb') as fh:
        for raw in fh:
            line_no += 1
            n = len(raw)
            text = clean(raw)
            r = None
            if text:
                if sticky[0] is not None:
                    r = match_ts(text, sticky[0], ctx)
                if r is None:
                    r = match_ts(text, order, ctx)
                    if r is not None:
                        sticky[0] = (r[0],)
            if r is not None:
                fmt, kind, us, start, end, lvl = r
                if kind == 'naive':
                    us = conv.to_utc(us)
                flags = 0
                if us < ts_lo or us > ts_hi:
                    us = None
                    flags = F.FLAG_BADCLOCK
                msg = None
                if fmt == 'json':
                    m = _R_JMSG.search(text)
                    if m:
                        msg = m.group(1)
                else:
                    rest = text[end:]
                    consumed = 0
                    if not lvl:
                        lvl, consumed = detect_level(rest, text[:start])
                    msg = rest[consumed:] if consumed else rest
                flush(cur)
                cur = [line_no, 1, off, n, us, lvl, flags, [text], msg, fmt]
            elif log_mode and cur is not None and cur[1] < MAX_REC_LINES and cur[3] < MAX_REC_BYTES:
                cur[1] += 1
                cur[3] += n
                cur[7].append(text)
            elif log_mode and cur is not None:
                # very long record: continue in a new record that keeps the same time and level
                ts_us, lvl, fl = cur[4], cur[5], cur[6]
                flush(cur)
                cur = [line_no, 1, off, n, ts_us, lvl, fl | F.FLAG_CONT, [text], '', None]
            else:
                flush(cur)
                cur = None
                if text.strip():
                    lvl = F.detect_untimed_level(text) if text[:1] == '<' else 0
                    cur = [line_no, 1, off, n, None, lvl, 0, [text], None, None]
                    if not log_mode:
                        flush(cur)
                        cur = None
            off += n
    flush(cur)
    stats['nlines'] = line_no
    # hand records over in rowid order: FTS5 flushes its write buffer on every rowid that goes backwards
    order_ok = all(rows[i][0] < rows[i + 1][0] for i in range(len(rows) - 1))
    if not order_ok:
        idx = sorted(range(len(rows)), key=lambda i: rows[i][0])
        rows = [rows[i] for i in idx]
        bodies = [bodies[i] for i in idx]
    return {'file_id': file_id, 'rows': rows, 'bodies': bodies, 'sigs': sigs, 'hist': hist,
            'stats': stats, 'src': src, 'dev': dev}
