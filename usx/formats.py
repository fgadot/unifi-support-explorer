"""Log line parsing for UniFi support bundles.

Turns raw lines into (timestamp, level, message) and groups multi-line records
(stack traces, wrapped JSON) under the line that carries the timestamp.

Timestamps are normalised to UTC microseconds. Formats without a zone are
"naive"; they are converted with the timezone decided for the file (see
``decide_timezone``). Formats without a year get one inferred from the bundle
capture time.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from functools import lru_cache

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None

# ---------------------------------------------------------------------------
# Levels
# ---------------------------------------------------------------------------
TRACE, DEBUG, INFO, NOTICE, WARN, ERROR, FATAL = 1, 2, 3, 4, 5, 6, 7
LEVEL_NAMES = {0: '', 1: 'trace', 2: 'debug', 3: 'info', 4: 'notice', 5: 'warn', 6: 'error', 7: 'fatal'}
FLAG_INFERRED = 1      # level guessed from keywords, not written by the program
FLAG_BADCLOCK = 2      # timestamp far outside the bundle window (device clock not set): kept undated
FLAG_CONT = 4          # continuation of a record too long to keep in one piece

LEVEL_WORDS = {
    'trace': TRACE, 'trac': TRACE, 'silly': TRACE, 'finest': TRACE,
    'verbose': DEBUG, 'debug': DEBUG, 'debu': DEBUG, 'dbg': DEBUG, 'fine': DEBUG,
    'info': INFO, 'inf': INFO, 'information': INFO, 'log': INFO, 'http': INFO,
    'notice': NOTICE, 'note': NOTICE,
    'warn': WARN, 'warning': WARN, 'wrn': WARN,
    'error': ERROR, 'err': ERROR, 'erro': ERROR, 'eror': ERROR, 'severe': ERROR,
    'fatal': FATAL, 'fata': FATAL, 'crit': FATAL, 'critical': FATAL, 'alert': FATAL,
    'emerg': FATAL, 'emergency': FATAL, 'panic': FATAL, 'pani': FATAL,
}
LETTER_LEVELS = {'V': DEBUG, 'T': TRACE, 'D': DEBUG, 'I': INFO, 'N': NOTICE, 'W': WARN,
                 'E': ERROR, 'F': FATAL, 'A': FATAL, 'C': FATAL}
SYSLOG_PRI = {0: FATAL, 1: FATAL, 2: FATAL, 3: ERROR, 4: WARN, 5: NOTICE, 6: INFO, 7: DEBUG}

# ---------------------------------------------------------------------------
# Text cleaning
# ---------------------------------------------------------------------------
_ANSI = re.compile(r'\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b[()][0-9A-Za-z]|\x1b[=>]')
_CTRL = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1a\x1c-\x1f\x7f]')


def clean_line(raw: bytes) -> str:
    """bytes of one line -> display text (no NULs, no ANSI colours, no EOL)."""
    if b'\x00' in raw:
        raw = raw.replace(b'\x00', b'')
    s = raw.decode('utf-8', 'replace').rstrip('\r\n')
    if '\x1b' in s:
        s = _ANSI.sub('', s)
    if s and _CTRL.search(s):
        s = _CTRL.sub('', s)
    return s


# ---------------------------------------------------------------------------
# Date arithmetic (fast, no datetime objects on the hot path)
# ---------------------------------------------------------------------------
MONTHS = {m: i for i, m in enumerate(
    ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'], 1)}
_MON = 'Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec'
_DOW = 'Mon|Tue|Wed|Thu|Fri|Sat|Sun'
ZONE_ABBR_MIN = {
    'UTC': 0, 'GMT': 0, 'Z': 0, 'UT': 0,
    'EST': -300, 'EDT': -240, 'CST': -360, 'CDT': -300, 'MST': -420, 'MDT': -360,
    'PST': -480, 'PDT': -420, 'AKST': -540, 'AKDT': -480, 'HST': -600,
    'WET': 0, 'WEST': 60, 'CET': 60, 'CEST': 120, 'EET': 120, 'EEST': 180,
    'BST': 60, 'MSK': 180, 'JST': 540, 'KST': 540, 'AEST': 600, 'AEDT': 660,
    'ACST': 570, 'ACDT': 630, 'AWST': 480, 'NZST': 720, 'NZDT': 780, 'SGT': 480, 'HKT': 480,
}
MIN_YEAR, MAX_YEAR = 2000, 2050


def days_from_civil(y: int, m: int, d: int) -> int:
    y -= m <= 2
    era = (y if y >= 0 else y - 399) // 400
    yoe = y - era * 400
    doy = (153 * (m + (-3 if m > 2 else 9)) + 2) // 5 + d - 1
    doe = yoe * 365 + yoe // 4 - yoe // 100 + doy
    return era * 146097 + doe - 719468


def wall_us(y, mo, d, h, mi, s, us=0):
    """Fields -> microseconds as if the fields were UTC. None if invalid."""
    if not (MIN_YEAR <= y <= MAX_YEAR and 1 <= mo <= 12 and 1 <= d <= 31
            and h <= 23 and mi <= 59 and s <= 60):
        return None
    return ((days_from_civil(y, mo, d) * 86400 + h * 3600 + mi * 60 + s) * 1_000_000) + us


def frac_to_us(frac: str | None) -> int:
    if not frac:
        return 0
    return int((frac + '000000')[:6])


def parse_offset_min(tz: str | None):
    """'Z' / '+05:30' / '-0500' / 'EST' -> minutes east of UTC, or None."""
    if not tz:
        return None
    if tz in ZONE_ABBR_MIN:
        return ZONE_ABBR_MIN[tz]
    if tz[0] in '+-' and len(tz) >= 3:
        digits = tz[1:].replace(':', '')
        if not digits.isdigit():
            return None
        hh = int(digits[:2])
        mm = int(digits[2:4]) if len(digits) >= 4 else 0
        v = hh * 60 + mm
        return -v if tz[0] == '-' else v
    return None


class TzConverter:
    """Converts naive wall-clock microseconds to UTC for a named zone (DST aware)."""

    def __init__(self, name: str | None):
        self.name = name or 'UTC'
        self.zone = None
        if self.name not in ('UTC', 'Etc/UTC') and ZoneInfo is not None:
            try:
                self.zone = ZoneInfo(self.name)
            except Exception:
                self.zone = None
        self._cache: dict[int, int] = {}

    def to_utc(self, wall: int) -> int:
        if self.zone is None:
            return wall
        hour = wall // 3_600_000_000
        off = self._cache.get(hour)
        if off is None:
            dt = datetime.fromtimestamp(hour * 3600, tz=timezone.utc).replace(tzinfo=None)
            off = int(dt.replace(tzinfo=self.zone).utcoffset().total_seconds() * 1_000_000)
            self._cache[hour] = off
        return wall - off


def infer_year(mo: int, d: int, ref_year: int, ref_mo: int, ref_d: int) -> int:
    """Year for a month/day that has none, so that it is not after the bundle date
    (one day of slack covers local dates that are a day behind UTC)."""
    if (mo, d) > (ref_mo, ref_d + 1):
        return ref_year - 1
    return ref_year


# ---------------------------------------------------------------------------
# Timestamp formats.  Each returns (kind, value, start, end, level)
#   kind: 'aware' -> value is UTC us ; 'naive' -> value is wall us
# ---------------------------------------------------------------------------
_PRE = r'[\[(\s]{0,3}'

R_ISO = re.compile(
    _PRE + r'(\d{4})-(\d\d)-(\d\d)[T ](\d\d):(\d\d):(\d\d)'
    r'(?:[.,](\d{1,9}))?'
    r'(?:\s?(Z|[+-]\d\d:?\d\d)(?![\d:]))?'
    r'(?:\.(\d{1,6})\+?)?'          # nginx: 2026-11-26T11:20:48-05:00.258+
    r'(?:\s(UTC|GMT)\b)?'
    r'[\])]?', re.A)
R_SLASH = re.compile(
    r'\s*(?:\[[^\]]{1,16}\]\s*){0,2}(\d{4})/(\d\d)/(\d\d)[ T-](\d\d):(\d\d):(\d\d)'
    r'(?:[.,](\d{1,9}))?(?:\s?(Z|[+-]\d\d:?\d\d)(?![\d:]))?\]?', re.A)
R_CTIME = re.compile(
    _PRE + r'(?:' + _DOW + r'),?\s+(' + _MON + r')\s+(\d{1,2})\s+(\d\d):(\d\d):(\d\d)'
    r'(?:\.(\d{1,9}))?(?:\s+([A-Z]{2,5}|[+-]\d{4}))?\s+(\d{4})\]?', re.A)
R_SYSLOG = re.compile(
    _PRE + r'(' + _MON + r')\s+(\d{1,2})\s+(\d\d):(\d\d):(\d\d)(?:\.(\d{1,6}))?(?=\s|\]|$)', re.A)
R_LOGCAT = re.compile(r'(\d\d)-(\d\d)\s+(\d\d):(\d\d):(\d\d)\.(\d{3,6})(?=\s)', re.A)
R_LOGRUS = re.compile(
    r'(TRAC|DEBU|INFO|WARN|ERRO|FATA|PANI)\[(?:(\d{4})-)?(\d\d)-(\d\d)[ T](\d\d):(\d\d):(\d\d)'
    r'(?:\.(\d{1,9}))?\]', re.A)
R_GLOG = re.compile(r'([IWEF])(\d\d)(\d\d) (\d\d):(\d\d):(\d\d)\.(\d{6})\s', re.A)
R_EPOCH = re.compile(r'(1[4-9]\d{8}|20\d{8})(?:\.(\d{1,9}))?(?=[\s,;]|$)', re.A)
R_EPOCH_MS = re.compile(r'(1[4-9]\d{11})(?=[\s,;]|$)', re.A)
R_JTIME = re.compile(
    r'"(@timestamp|timestamp|date_time|datetime|time|ts|t)"\s*:\s*(?:"([^"]{8,48})"|(\d{10,13}(?:\.\d+)?))')
R_JLEVEL = re.compile(r'"(?:level|lvl|severity|loglevel)"\s*:\s*"([A-Za-z]{1,12})"')
_JKEY_PRIORITY = {'@timestamp': 0, 'timestamp': 1, 'date_time': 2, 'datetime': 2, 'time': 3, 'ts': 4, 't': 5}
R_MMDD = re.compile(r'(\d\d)-(\d\d)[ T](\d\d):(\d\d):(\d\d)(?:\.(\d{1,9}))?', re.A)


class Ctx:
    """Per-file parsing context."""
    __slots__ = ('ref_year', 'ref_mo', 'ref_d')

    def __init__(self, ref_us: int):
        dt = datetime.fromtimestamp(ref_us / 1e6, tz=timezone.utc)
        self.ref_year, self.ref_mo, self.ref_d = dt.year, dt.month, dt.day

    def year_for(self, mo, d):
        return infer_year(mo, d, self.ref_year, self.ref_mo, self.ref_d)


def _ts_from_iso_groups(g):
    y, mo, d, h, mi, s, frac, tz, frac2, tzname = g
    us = frac_to_us(frac or frac2)
    w = wall_us(int(y), int(mo), int(d), int(h), int(mi), int(s), us)
    if w is None:
        return None
    off = parse_offset_min(tz or tzname)
    if off is None:
        return 'naive', w
    return 'aware', w - off * 60_000_000


def f_iso(line, ctx):
    m = R_ISO.match(line)
    if not m:
        return None
    r = _ts_from_iso_groups(m.groups())
    return r and (r[0], r[1], m.start(1), m.end(), 0)


def f_slash(line, ctx):
    m = R_SLASH.match(line)
    if not m:
        return None
    y, mo, d, h, mi, s, frac, tz = m.groups()
    w = wall_us(int(y), int(mo), int(d), int(h), int(mi), int(s), frac_to_us(frac))
    if w is None:
        return None
    off = parse_offset_min(tz)
    lvl = 0
    pre = line[:m.start(1)]
    if '[' in pre:
        for tok in re.findall(r'\[([A-Za-z]{3,8})\]', pre):
            lvl = LEVEL_WORDS.get(tok.lower(), 0) or lvl
    if off is None:
        return 'naive', w, m.start(1), m.end(), lvl
    return 'aware', w - off * 60_000_000, m.start(1), m.end(), lvl


def f_ctime(line, ctx):
    m = R_CTIME.match(line)
    if not m:
        return None
    mon, d, h, mi, s, frac, tz, y = m.groups()
    w = wall_us(int(y), MONTHS[mon], int(d), int(h), int(mi), int(s), frac_to_us(frac))
    if w is None:
        return None
    off = parse_offset_min(tz)
    if off is None:
        return 'naive', w, m.start(1), m.end(), 0
    return 'aware', w - off * 60_000_000, m.start(1), m.end(), 0


def f_syslog(line, ctx):
    m = R_SYSLOG.match(line)
    if not m:
        return None
    mon, d, h, mi, s, frac = m.groups()
    mo, d = MONTHS[mon], int(d)
    w = wall_us(ctx.year_for(mo, d), mo, d, int(h), int(mi), int(s), frac_to_us(frac))
    return w is not None and ('naive', w, m.start(1), m.end(), 0) or None


def f_logcat(line, ctx):
    m = R_LOGCAT.match(line)
    if not m:
        return None
    mo, d, h, mi, s, frac = m.groups()
    mo, d = int(mo), int(d)
    w = wall_us(ctx.year_for(mo, d), mo, d, int(h), int(mi), int(s), frac_to_us(frac))
    return w is not None and ('naive', w, 0, m.end(), 0) or None


def f_logrus(line, ctx):
    m = R_LOGRUS.match(line)
    if not m:
        return None
    lv, y, mo, d, h, mi, s, frac = m.groups()
    mo, d = int(mo), int(d)
    y = int(y) if y else ctx.year_for(mo, d)
    w = wall_us(y, mo, d, int(h), int(mi), int(s), frac_to_us(frac))
    return w is not None and ('naive', w, 0, m.end(), LEVEL_WORDS.get(lv.lower(), 0)) or None


def f_glog(line, ctx):
    m = R_GLOG.match(line)
    if not m:
        return None
    lv, mo, d, h, mi, s, frac = m.groups()
    mo, d = int(mo), int(d)
    w = wall_us(ctx.year_for(mo, d), mo, d, int(h), int(mi), int(s), frac_to_us(frac))
    return w is not None and ('naive', w, 0, m.end(), LETTER_LEVELS.get(lv, 0)) or None


def f_epoch(line, ctx):
    m = R_EPOCH_MS.match(line)
    if m:
        return 'aware', int(m.group(1)) * 1000, 0, m.end(), 0
    m = R_EPOCH.match(line)
    if m:
        return 'aware', int(m.group(1)) * 1_000_000 + frac_to_us(m.group(2)), 0, m.end(), 0
    return None


def parse_time_value(v: str, ctx):
    """A timestamp string found inside JSON -> (kind, us) or None."""
    m = R_ISO.match(v)
    if m:
        return _ts_from_iso_groups(m.groups())
    m = R_MMDD.match(v)
    if m:
        mo, d, h, mi, s, frac = m.groups()
        mo, d = int(mo), int(d)
        w = wall_us(ctx.year_for(mo, d), mo, d, int(h), int(mi), int(s), frac_to_us(frac))
        return w is not None and ('naive', w) or None
    m = R_CTIME.match(v)
    if m:
        r = f_ctime(v, ctx)
        return r and (r[0], r[1])
    return None


def f_json(line, ctx):
    if not line.startswith('{'):
        return None
    cands = sorted(R_JTIME.finditer(line), key=lambda m: (_JKEY_PRIORITY[m.group(1)], m.start()))
    r = None
    for m in cands[:6]:
        if m.group(3):
            n = m.group(3)
            val = float(n)
            us = int(val * 1000) if len(n.split('.')[0]) == 13 else int(val * 1_000_000)
            if 1_400_000_000_000_000 <= us <= 2_500_000_000_000_000:
                r = ('aware', us)
        else:
            r = parse_time_value(m.group(2), ctx)
        if r is not None:
            break
    if r is None:
        return None
    lm = R_JLEVEL.search(line)
    lvl = LEVEL_WORDS.get(lm.group(1).lower(), 0) if lm else 0
    return r[0], r[1], 0, 0, lvl


FORMATS = {
    'iso': f_iso, 'json': f_json, 'ctime': f_ctime, 'syslog': f_syslog, 'logcat': f_logcat,
    'logrus': f_logrus, 'slash': f_slash, 'glog': f_glog, 'epoch': f_epoch,
}
DEFAULT_ORDER = ('iso', 'json', 'logrus', 'ctime', 'syslog', 'logcat', 'slash', 'glog', 'epoch')
_FIRST_CHARS = {
    'iso': set('0123456789[( '), 'json': {'{'}, 'logrus': set('TDIWEFP'), 'ctime': set('MTWFS[( '),
    'syslog': set('JFMASOND[( '), 'logcat': set('01'), 'slash': set('0123456789[ '),
    'glog': set('IWEF'), 'epoch': set('12'),
}


def match_timestamp(line: str, order, ctx):
    """Try formats in order. Returns (fmt, kind, us, start, end, level) or None."""
    if not line:
        return None
    c = line[0]
    for name in order:
        if c not in _FIRST_CHARS[name]:
            continue
        r = FORMATS[name](line, ctx)
        if r:
            return (name,) + r
    return None


# ---------------------------------------------------------------------------
# Level detection on the text that follows the timestamp
# ---------------------------------------------------------------------------
R_LV_WORD = re.compile(r'[\s\-|:\[(]*([A-Za-z]{3,11})(?=[\s:\]|),.]|$)')
R_LV_LETTER = re.compile(r'\s+([VDIWEFA])(?:/|\s)')
R_LV_LOGCAT = re.compile(r'\s+\d+\s+\d+\s+([VDIWEFA])\s')
R_LV_PRI = re.compile(r'\s+P([0-7])\s')
R_LV_ANGLE = re.compile(r'\s*<([VDIWEFT])>')
R_LV_KPRI = re.compile(r'<([0-7])>')
R_LV_FACILITY = re.compile(
    r'\b(?:kern|user|mail|daemon|auth|syslog|lpr|news|uucp|cron|authpriv|ftp|local[0-7])\.'
    r'(emerg|alert|crit|err|error|warn|warning|notice|info|debug)\b')
R_LV_TOKEN = re.compile(
    r'(?:^|[\[\s(|])(TRACE|DEBUG|INFO|NOTICE|WARN|WARNING|ERROR|ERRO|ERR|CRIT|CRITICAL|FATAL|PANIC|'
    r'ALERT|EMERG|VERBOSE|DEBU)(?=[\]\s:)|,]|$)')
R_LV_BRACKET = re.compile(r'\[(trace|debug|info|notice|warn|warning|error|fatal|crit)\]', re.I)
R_LV_LOGFMT = re.compile(r'\blevel=["\']?([A-Za-z]{3,8})')
R_LV_PG = re.compile(r'\b(LOG|WARNING|ERROR|FATAL|PANIC|NOTICE|DETAIL|HINT|STATEMENT|CONTEXT|DEBUG\d?):\s')
R_KW_FATAL = re.compile(
    r'\b(?:kernel panic|segfault|segmentation fault|core dumped|oom-killer|out of memory|'
    r'killed process|watchdog timeout|fatal)\b', re.I)
R_KW_ERROR = re.compile(
    r'\b(?:error|errors|failed|failure|fails|exception|traceback|unable to|cannot|could not|'
    r'refused|denied|corrupt(?:ed|ion)?|crash(?:ed)?|abort(?:ed)?)\b', re.I)
R_KW_WARN = re.compile(
    r'\b(?:warn|warning|timeout|timed out|retrying|retry|deprecated|unreachable|'
    r'disconnect(?:ed)?|offline|lost connection|not responding)\b', re.I)
_PG_MAP = {'LOG': INFO, 'WARNING': WARN, 'ERROR': ERROR, 'FATAL': FATAL, 'PANIC': FATAL,
           'NOTICE': NOTICE, 'DETAIL': INFO, 'HINT': INFO, 'STATEMENT': INFO, 'CONTEXT': INFO}


def detect_level(rest: str, pre: str = ''):
    """-> (level, consumed_prefix_len). 0 if no explicit level found."""
    head = rest[:200]
    m = R_LV_WORD.match(head)
    if m:
        lv = LEVEL_WORDS.get(m.group(1).lower())
        if lv:
            return lv, m.end()
    m = R_LV_LETTER.match(head)
    if m:
        return LETTER_LEVELS[m.group(1)], m.end()
    m = R_LV_LOGCAT.match(head)
    if m:
        return LETTER_LEVELS[m.group(1)], m.end()
    m = R_LV_PRI.match(head)
    if m:
        return SYSLOG_PRI[int(m.group(1))], m.end()
    m = R_LV_ANGLE.match(head)
    if m:
        return LETTER_LEVELS[m.group(1)], m.end()
    if pre:
        m = R_LV_KPRI.search(pre) or None
        if m:
            return SYSLOG_PRI[int(m.group(1))], 0
    m = R_LV_TOKEN.search(head, 0, 140)
    if m:
        return LEVEL_WORDS.get(m.group(1).lower(), 0), 0
    m = R_LV_BRACKET.search(head, 0, 140)
    if m:
        return LEVEL_WORDS.get(m.group(1).lower(), 0), 0
    m = R_LV_LOGFMT.search(head)
    if m:
        lv = LEVEL_WORDS.get(m.group(1).lower())
        if lv:
            return lv, 0
    m = R_LV_PG.search(head, 0, 120)
    if m:
        k = m.group(1)
        return _PG_MAP.get(k, DEBUG if k.startswith('DEBUG') else INFO), 0
    m = R_LV_FACILITY.search(head, 0, 120)
    if m:
        return LEVEL_WORDS.get(m.group(1), 0), 0
    return 0, 0


def infer_level(text: str) -> int:
    if R_KW_FATAL.search(text):
        return ERROR          # keyword hits are never promoted beyond error
    if R_KW_ERROR.search(text):
        return ERROR
    if R_KW_WARN.search(text):
        return WARN
    return INFO


def detect_untimed_level(line: str) -> int:
    """Kernel-style '<3>[  12.3] msg' lines in otherwise untimed files."""
    if line.startswith('<') and len(line) > 2 and line[2] == '>' and line[1].isdigit():
        return SYSLOG_PRI.get(int(line[1]), 0)
    return 0


# ---------------------------------------------------------------------------
# Signature (template) normalisation for error grouping
# ---------------------------------------------------------------------------
_SIG_SUBS = [
    (re.compile(r'\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b'), '<uuid>'),
    (re.compile(r'\b(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\b'), '<mac>'),
    (re.compile(r'\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b'), '<ip>'),
    (re.compile(r'\b\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:[.,]\d+)?(?:Z|[+-]\d\d:?\d\d)?'), '<time>'),
    (re.compile(r'\b(?=[0-9a-fA-F]*\d)(?=[0-9a-fA-F]*[a-fA-F])[0-9a-fA-F]{8,}\b'), '<hex>'),
    (re.compile(r'\b0x[0-9a-fA-F]+\b'), '<hex>'),
    (re.compile(r'"[^"]{48,}"'), '"<str>"'),
    (re.compile(r'(?<![A-Za-z\d])[-+]?\d+(?:\.\d+)?'), '<n>'),
    (re.compile(r'\s+'), ' '),
]
_SIG_TRIM = re.compile(r'^[\s\-|:\]\[]+')


def signature(msg: str) -> str:
    s = msg[:400]
    for rx, rep in _SIG_SUBS:
        s = rx.sub(rep, s)
    s = _SIG_TRIM.sub('', s).strip()
    return s[:220]


# ---------------------------------------------------------------------------
# Timezone decision for naive timestamps
# ---------------------------------------------------------------------------
def decide_timezone(max_wall_us: int, console_tz: str, ref_us: int, tolerance_us=20 * 60_000_000):
    """Pick UTC or the console zone for a file whose newest naive stamp is max_wall_us.

    Devices log either in UTC or in the console's local time. The newest entry of
    a recently written file must be close to, and not after, the capture time.
    Returns (zone, confident).
    """
    if console_tz in (None, '', 'UTC', 'Etc/UTC'):
        return 'UTC', True
    local = TzConverter(console_tz).to_utc(max_wall_us)
    utc = max_wall_us
    cand = []
    for zone, t in (('UTC', utc), (console_tz, local)):
        future = t > ref_us + tolerance_us
        cand.append((future, abs(ref_us - t), zone, t))
    non_future = [c for c in cand if not c[0]]
    if len(non_future) == 1:
        return non_future[0][2], True
    if len(non_future) == 2:
        best = min(non_future, key=lambda c: c[1])
        gap = abs(local - utc)
        # confident only when the file is fresher than the zone offset
        return best[2], best[1] < gap
    best = min(cand, key=lambda c: c[1])
    return best[2], False


# ---------------------------------------------------------------------------
# Sampling helpers used by the cataloguer
# ---------------------------------------------------------------------------
def sample_formats(lines, ctx):
    """Count timestamp matches per format. Returns (hits_by_fmt, n_lines, max_naive_wall, n_aware)."""
    hits: dict[str, int] = {}
    n = 0
    max_naive = None
    n_aware = 0
    for line in lines:
        if not line.strip():
            continue
        n += 1
        r = match_timestamp(line, DEFAULT_ORDER, ctx)
        if r:
            hits[r[0]] = hits.get(r[0], 0) + 1
            if r[1] == 'naive':
                if max_naive is None or r[2] > max_naive:
                    max_naive = r[2]
            else:
                n_aware += 1
    return hits, n, max_naive, n_aware


@lru_cache(maxsize=64)
def fmt_order(primary: str | None) -> tuple:
    if not primary:
        return DEFAULT_ORDER
    return (primary,) + tuple(f for f in DEFAULT_ORDER if f != primary)
