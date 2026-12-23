/* UniFi Support Explorer — single-page UI (no dependencies).
   All bundle content is inserted with textContent / text nodes, never as HTML. */
'use strict';
// must equal usx.__version__ (checked by the tests); lets the page notice a server still running older code
const UI_VERSION = '1.2.0';

// ====================================================================== utilities
const $ = (sel, root = document) => root.querySelector(sel);

const SVG_TAGS = new Set(['svg', 'path', 'rect', 'g', 'line', 'text', 'polyline', 'circle', 'ellipse', 'polygon', 'defs', 'pattern', 'title', 'tspan']);
function h(tag, props, ...kids) {
  const el = SVG_TAGS.has(tag) ? document.createElementNS('http://www.w3.org/2000/svg', tag) : document.createElement(tag);
  if (props) {
    for (const [k, v] of Object.entries(props)) {
      if (v == null || v === false) continue;
      if (k === 'class') el.setAttribute('class', v);
      else if (k === 'style' && typeof v === 'object') Object.assign(el.style, v);
      else if (k.startsWith('on') && typeof v === 'function') el.addEventListener(k.slice(2), v);
      else if (k === 'dataset') Object.assign(el.dataset, v);
      else if (k === 'value' && 'value' in el) el.value = v;
      else if (k === 'checked' || k === 'disabled' || k === 'selected' || k === 'open') el[k] = !!v;
      else if (k === 'text') el.textContent = v;
      else el.setAttribute(k, v === true ? '' : v);
    }
  }
  append(el, kids);
  return el;
}
function append(el, kids) {
  for (const k of kids) {
    if (k == null || k === false) continue;
    if (Array.isArray(k)) append(el, k);
    else if (k instanceof Node) el.appendChild(k);
    else el.appendChild(document.createTextNode(String(k)));
  }
  return el;
}
function clear(el) { while (el.firstChild) el.removeChild(el.firstChild); return el; }
function debounce(fn, ms) { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; }

const nf = new Intl.NumberFormat('en-US');
const fmtN = n => (n == null ? '—' : nf.format(n));
function fmtCompact(n) {
  if (n == null) return '—';
  const a = Math.abs(n);
  if (a >= 1e9) return (n / 1e9).toFixed(a >= 1e10 ? 0 : 1).replace(/\.0$/, '') + 'B';
  if (a >= 1e6) return (n / 1e6).toFixed(a >= 1e7 ? 0 : 1).replace(/\.0$/, '') + 'M';
  if (a >= 1e4) return (n / 1e3).toFixed(a >= 1e5 ? 0 : 1).replace(/\.0$/, '') + 'K';
  return nf.format(n);
}
function fmtBytes(b) {
  if (b == null) return '—';
  const u = ['B', 'KB', 'MB', 'GB', 'TB']; let i = 0; let v = b;
  while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; }
  return (i === 0 ? v : v.toFixed(v >= 100 ? 0 : 1)) + ' ' + u[i];
}
function fmtDur(sec) {
  if (sec == null) return '—';
  sec = Math.round(sec);
  const d = Math.floor(sec / 86400), hh = Math.floor((sec % 86400) / 3600), mm = Math.floor((sec % 3600) / 60);
  if (d) return `${d}d ${hh}h`;
  if (hh) return `${hh}h ${mm}m`;
  if (mm) return `${mm}m`;
  return `${sec}s`;
}
const LEVELS = { 0: 'none', 1: 'trace', 2: 'debug', 3: 'info', 4: 'notice', 5: 'warn', 6: 'error', 7: 'fatal' };
const FLAG_INFERRED = 1, FLAG_BADCLOCK = 2;

// ====================================================================== time zones
const TZ = {
  mode: localStorage.getItem('usx.tz') || 'console',
  name() {
    if (this.mode === 'UTC') return 'UTC';
    if (this.mode === 'local') return Intl.DateTimeFormat().resolvedOptions().timeZone;
    return (S.meta && S.meta.console_tz) || 'UTC';
  },
};
const _fmtCache = new Map();
function dtf(tz) {
  let f = _fmtCache.get(tz);
  if (!f) {
    f = new Intl.DateTimeFormat('en-CA', { timeZone: tz, year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit',
      minute: '2-digit', second: '2-digit', hourCycle: 'h23' });
    _fmtCache.set(tz, f);
  }
  return f;
}
function tzParts(ms, tz = TZ.name()) {
  const o = {};
  for (const p of dtf(tz).formatToParts(new Date(ms))) o[p.type] = p.value;
  return o;
}
function fmtTs(ms, opts = {}) {
  if (ms == null) return '—';
  const p = tzParts(ms);
  let s = `${p.year}-${p.month}-${p.day} ${p.hour}:${p.minute}`;
  if (opts.sec !== false) s += `:${p.second}`;
  if (opts.ms) s += '.' + String(((ms % 1000) + 1000) % 1000).padStart(3, '0');
  return s;
}
function fmtRel(ms, refMs) {
  if (ms == null || refMs == null) return '';
  const d = (refMs - ms) / 1000;
  if (d < 0) return 'after capture';
  if (d < 90) return `${Math.round(d)}s before capture`;
  return `${fmtDur(d)} before capture`;
}
function tzOffsetMs(tz, utcMs) {
  const p = tzParts(utcMs, tz);
  return Date.UTC(+p.year, +p.month - 1, +p.day, +p.hour, +p.minute, +p.second) - Math.floor(utcMs / 1000) * 1000;
}
function wallToUtc(str, tz = TZ.name()) {
  const m = String(str).trim().match(/^(\d{4})-(\d\d)-(\d\d)(?:[ T](\d\d):(\d\d)(?::(\d\d))?)?$/);
  if (!m) return null;
  const guess = Date.UTC(+m[1], +m[2] - 1, +m[3], +(m[4] || 0), +(m[5] || 0), +(m[6] || 0));
  let off = tzOffsetMs(tz, guess);
  let res = guess - off;
  const off2 = tzOffsetMs(tz, res);
  if (off2 !== off) res = guess - off2;
  return res;
}
function tzShort() {
  try {
    const p = new Intl.DateTimeFormat('en-US', { timeZone: TZ.name(), timeZoneName: 'short' }).formatToParts(new Date(S.meta?.ts_max || Date.now()));
    return (p.find(x => x.type === 'timeZoneName') || {}).value || TZ.name();
  } catch { return TZ.name(); }
}

// ====================================================================== icons (constant markup only)
const P = 'fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"';
const ICONS = {
  overview: `<svg viewBox="0 0 24 24" ${P}><rect x="3" y="3" width="7" height="9" rx="1.5"/><rect x="14" y="3" width="7" height="5" rx="1.5"/><rect x="14" y="12" width="7" height="9" rx="1.5"/><rect x="3" y="16" width="7" height="5" rx="1.5"/></svg>`,
  devices: `<svg viewBox="0 0 24 24" ${P}><rect x="3" y="4" width="18" height="12" rx="2"/><path d="M8 20h8M12 16v4"/></svg>`,
  logs: `<svg viewBox="0 0 24 24" ${P}><circle cx="10.5" cy="10.5" r="6.5"/><path d="M20 20l-4.8-4.8"/></svg>`,
  insights: `<svg viewBox="0 0 24 24" ${P}><path d="M4 19V9M10 19V5M16 19v-7M21 19H3"/></svg>`,
  files: `<svg viewBox="0 0 24 24" ${P}><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></svg>`,
  bundles: `<svg viewBox="0 0 24 24" ${P}><path d="M21 8l-9-5-9 5 9 5 9-5zM3 12l9 5 9-5M3 16l9 5 9-5"/></svg>`,
  console: `<svg viewBox="0 0 24 24" ${P}><rect x="3" y="5" width="18" height="6" rx="1.5"/><rect x="3" y="13" width="18" height="6" rx="1.5"/><path d="M7 8h.01M7 16h.01M11 8h6M11 16h6"/></svg>`,
  gateway: `<svg viewBox="0 0 24 24" ${P}><rect x="3" y="9" width="18" height="8" rx="2"/><path d="M7 13h.01M11 13h.01M8 6a6 6 0 0 1 8 0M10 4a9 9 0 0 1 4 0"/></svg>`,
  switch: `<svg viewBox="0 0 24 24" ${P}><rect x="2" y="8" width="20" height="8" rx="1.5"/><path d="M6 12h1M9 12h1M12 12h1M15 12h1M18 12h1"/></svg>`,
  'access-point': `<svg viewBox="0 0 24 24" ${P}><circle cx="12" cy="12" r="7"/><circle cx="12" cy="12" r="1.5"/></svg>`,
  camera: `<svg viewBox="0 0 24 24" ${P}><path d="M3 8h11l3 3-3 3H3z"/><path d="M8 14v4M5 18h6"/><circle cx="10" cy="11" r="1.2"/></svg>`,
  'third-party-camera': `<svg viewBox="0 0 24 24" ${P}><path d="M3 8h11l3 3-3 3H3z"/><path d="M8 14v4M5 18h6M18 5l3 3M21 5l-3 3"/></svg>`,
  doorbell: `<svg viewBox="0 0 24 24" ${P}><rect x="7" y="3" width="10" height="18" rx="3"/><circle cx="12" cy="8" r="1.5"/><circle cx="12" cy="15" r="2"/></svg>`,
  intercom: `<svg viewBox="0 0 24 24" ${P}><rect x="6" y="2" width="12" height="20" rx="2"/><rect x="8.5" y="5" width="7" height="6" rx="1"/><path d="M9 15h6M9 18h6"/></svg>`,
  'access-reader': `<svg viewBox="0 0 24 24" ${P}><rect x="7" y="3" width="10" height="18" rx="2"/><path d="M10 9a3 3 0 0 1 4 0M9 6.5a6 6 0 0 1 6 0"/><circle cx="12" cy="16" r="1.5"/></svg>`,
  'access-hub': `<svg viewBox="0 0 24 24" ${P}><rect x="3" y="6" width="18" height="12" rx="2"/><path d="M7 10v4M10 10v4M13 10v4M17 12h.01"/></svg>`,
  speaker: `<svg viewBox="0 0 24 24" ${P}><path d="M4 10v4h4l5 4V6L8 10z"/><path d="M16 9a4 4 0 0 1 0 6M18.5 6.5a8 8 0 0 1 0 11"/></svg>`,
  chime: `<svg viewBox="0 0 24 24" ${P}><path d="M6 16V11a6 6 0 0 1 12 0v5l2 2H4z"/><path d="M10 21h4"/></svg>`,
  light: `<svg viewBox="0 0 24 24" ${P}><path d="M9 18h6M10 21h4M12 3a6 6 0 0 0-4 10.5c.7.7 1 1.5 1 2.5h6c0-1 .3-1.8 1-2.5A6 6 0 0 0 12 3z"/></svg>`,
  sensor: `<svg viewBox="0 0 24 24" ${P}><rect x="6" y="3" width="12" height="18" rx="3"/><circle cx="12" cy="9" r="2"/></svg>`,
  viewer: `<svg viewBox="0 0 24 24" ${P}><rect x="3" y="4" width="18" height="12" rx="2"/><path d="M9 20h6"/></svg>`,
  bridge: `<svg viewBox="0 0 24 24" ${P}><circle cx="12" cy="12" r="2"/><path d="M8 8a6 6 0 0 0 0 8M16 8a6 6 0 0 1 0 8M5 5a10 10 0 0 0 0 14M19 5a10 10 0 0 1 0 14"/></svg>`,
  lock: `<svg viewBox="0 0 24 24" ${P}><rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/></svg>`,
  other: `<svg viewBox="0 0 24 24" ${P}><rect x="4" y="4" width="16" height="16" rx="3"/><path d="M9 12h6"/></svg>`,
  dir: `<svg viewBox="0 0 24 24" ${P}><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></svg>`,
  archive: `<svg viewBox="0 0 24 24" ${P}><rect x="3" y="4" width="18" height="5" rx="1"/><path d="M5 9v10a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1V9M10 13h4"/></svg>`,
  log: `<svg viewBox="0 0 24 24" ${P}><path d="M6 3h9l4 4v14H6z"/><path d="M9 11h7M9 14h7M9 17h5"/></svg>`,
  text: `<svg viewBox="0 0 24 24" ${P}><path d="M6 3h9l4 4v14H6z"/><path d="M9 12h6M9 16h4"/></svg>`,
  json: `<svg viewBox="0 0 24 24" ${P}><path d="M9 4c-2 0-2 1-2 3s-1 3-2 3c1 0 2 1 2 3s0 3 2 3M15 4c2 0 2 1 2 3s1 3 2 3c-1 0-2 1-2 3s0 3-2 3"/></svg>`,
  binary: `<svg viewBox="0 0 24 24" ${P}><path d="M6 3h9l4 4v14H6z"/><path d="M9 11v4M12 11h2v4h-2zM9 17h.01"/></svg>`,
  doors: `<svg viewBox="0 0 24 24" ${P}><path d="M5 21V4a1 1 0 0 1 1-1h9l4 2v16M3 21h18"/><path d="M12 12h.01"/></svg>`,
  upload: `<svg viewBox="0 0 24 24" ${P}><path d="M12 16V4M7 9l5-5 5 5M4 20h16"/></svg>`,
  granted: `<svg viewBox="0 0 24 24" ${P}><path d="M5 12.5l4.5 4.5L19 7.5"/></svg>`,
  denied: `<svg viewBox="0 0 24 24" ${P}><path d="M6 6l12 12M18 6L6 18"/></svg>`,
  relay: `<svg viewBox="0 0 24 24" ${P}><path d="M13 3L5 14h6l-1 7 8-11h-6z"/></svg>`,
  sensor: `<svg viewBox="0 0 24 24" ${P}><circle cx="12" cy="12" r="3"/><path d="M6.3 6.3a8 8 0 0 0 0 11.4M17.7 6.3a8 8 0 0 1 0 11.4"/></svg>`,
  key: `<svg viewBox="0 0 24 24" ${P}><circle cx="8" cy="15" r="4"/><path d="M11 12l9-9M17 6l3 3"/></svg>`,
  lockev: `<svg viewBox="0 0 24 24" ${P}><rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/></svg>`,
  phone: `<svg viewBox="0 0 24 24" ${P}><path d="M5 4h4l2 5-2.5 1.5a11 11 0 0 0 5 5L15 13l5 2v4a2 2 0 0 1-2 2A16 16 0 0 1 3 6a2 2 0 0 1 2-2"/></svg>`,
  auto: `<svg viewBox="0 0 24 24" ${P}><path d="M12 3v3M12 18v3M3 12h3M18 12h3M5.6 5.6l2.1 2.1M16.3 16.3l2.1 2.1M5.6 18.4l2.1-2.1M16.3 7.7l2.1-2.1"/><circle cx="12" cy="12" r="3"/></svg>`,
  incident: `<svg viewBox="0 0 24 24" ${P}><circle cx="11" cy="11" r="7"/><path d="M20 20l-4-4M11 8v3.5M11 14h.01"/></svg>`,
  ok: `<svg viewBox="0 0 24 24" fill="none" stroke="var(--good)" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><path d="M8 12.5l2.5 2.5L16 9.5"/></svg>`,
  bad: `<svg viewBox="0 0 24 24" fill="none" stroke="var(--critical)" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><path d="M12 7.5v5.5M12 16.5h.01"/></svg>`,
};
function icon(name, cls = 'ico') {
  const s = h('span', { class: cls });
  s.innerHTML = ICONS[name] || ICONS.other;   // constant markup
  return s;
}
function fileIconName(n) {
  if (n.kind === 'dir') return 'dir';
  if (n.kind === 'archive') return 'archive';
  if (n.ctype === 'log') return 'log';
  if (n.ctype === 'json') return 'json';
  if (n.ctype === 'binary' || n.ctype === 'data') return 'binary';
  return 'text';
}

// ====================================================================== API
const _aborts = new Map();
async function api(path, params, channel) {
  const qs = params ? '?' + new URLSearchParams(Object.entries(params).filter(([, v]) => v !== undefined && v !== null && v !== '')).toString() : '';
  let signal;
  if (channel) {
    if (_aborts.has(channel)) _aborts.get(channel).abort();
    const ac = new AbortController();
    _aborts.set(channel, ac);
    signal = ac.signal;
  }
  const r = await fetch('/api/' + path + qs, { signal });
  const j = await r.json().catch(() => ({ error: `HTTP ${r.status}` }));
  if (r.status === 404 && String(j.error || '').startsWith('unknown endpoint')) loadVersion();
  if (!r.ok || j.error) throw new Error(j.error || `HTTP ${r.status}`);
  return j;
}
async function apiPost(path, body) {
  const r = await fetch('/api/' + path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  const j = await r.json().catch(() => ({}));
  if (!r.ok || j.error) throw new Error(j.error || `HTTP ${r.status}`);
  return j;
}
const isAbort = e => e && e.name === 'AbortError';

// ====================================================================== tooltip & toast
const tipEl = () => $('#tooltip');
function showTip(evt, content) {
  const t = tipEl();
  clear(t);
  append(t, [content]);
  t.hidden = false;
  const pad = 14, r = t.getBoundingClientRect();
  let x = evt.clientX + pad, y = evt.clientY + pad;
  if (x + r.width > innerWidth - 8) x = evt.clientX - r.width - pad;
  if (y + r.height > innerHeight - 8) y = evt.clientY - r.height - pad;
  t.style.left = Math.max(4, x) + 'px';
  t.style.top = Math.max(4, y) + 'px';
}
function hideTip() { tipEl().hidden = true; }
let _toastT;
function toast(msg) {
  const t = $('#toast');
  t.textContent = msg;
  t.hidden = false;
  clearTimeout(_toastT);
  _toastT = setTimeout(() => { t.hidden = true; }, 2600);
}

// ====================================================================== highlighting
function buildHighlighter(terms) {
  const parts = [];
  for (const raw of (terms || []).slice(0, 40)) {
    if (!raw) continue;
    let prefix = raw.endsWith('*');
    const toks = raw.replace(/\*+$/, '').match(/[\p{L}\p{N}]+/gu);
    if (!toks) continue;
    const esc = toks.map(t => t.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'));
    parts.push(esc.join('[\\W_]{1,3}') + (prefix ? '[\\p{L}\\p{N}]*' : ''));
  }
  if (!parts.length) return null;
  parts.sort((a, b) => b.length - a.length);
  try { return new RegExp('(' + parts.join('|') + ')', 'giu'); } catch { return null; }
}
function highlighted(text, rx) {
  const frag = document.createDocumentFragment();
  if (!rx || !text) { frag.appendChild(document.createTextNode(text || '')); return frag; }
  let last = 0; let m; rx.lastIndex = 0; let guard = 0;
  while ((m = rx.exec(text)) && guard++ < 500) {
    if (m[0].length === 0) { rx.lastIndex++; continue; }
    if (m.index > last) frag.appendChild(document.createTextNode(text.slice(last, m.index)));
    frag.appendChild(h('mark', null, m[0]));
    last = m.index + m[0].length;
  }
  if (last < text.length) frag.appendChild(document.createTextNode(text.slice(last)));
  return frag;
}
const RX_ERR = /\b(ERROR|ERRO|FATAL|CRIT|CRITICAL|PANIC|Traceback|Exception)\b|\s-\s(error|fatal|crit):|"level":"(error|fatal|crit)|\s[EF]\/\d|\s[EF]\s[\w.]+[ :]|\buser\.err|<[0-3]>\[|\sP[0-3]\s/;
const RX_WARN = /\b(WARN|WARNING)\b|\s-\s(warn|warning):|"level":"warn|\sW\/\d|\sW\s[\w.]+[ :]|\.warn\b|<4>\[|\sP4\s/;
const RX_DBG = /\b(DEBUG|DEBU|TRACE|VERBOSE)\b|\s-\s(debug|verbose|silly):|"level":"debug|\s[DV]\/\d|<D>:/;
// leading timestamp of a raw line (shown in its own column in result lists)
const RX_LEAD_TS = /^[\[(\s]{0,3}(?:\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:[.,]\d+)?(?:\s?(?:Z|[+-]\d\d:?\d\d)(?![\d:]))?(?:\.\d+\+?)?(?:\s(?:UTC|GMT))?|(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun),?\s+\w{3}\s+\d{1,2}\s+\d\d:\d\d:\d\d(?:\.\d+)?(?:\s+[A-Z]{2,5})?\s+\d{4}|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+\d{1,2}\s+\d\d:\d\d:\d\d(?:\.\d+)?|\d\d-\d\d\s+\d\d:\d\d:\d\d\.\d+|\d{4}\/\d\d\/\d\d[ T]\d\d:\d\d:\d\d(?:\.\d+)?)[\])]?\s*/;
function lineClass(t) {
  if (RX_ERR.test(t)) return 'l-err';
  if (RX_WARN.test(t)) return 'l-warn';
  if (RX_DBG.test(t)) return 'l-dbg';
  return '';
}

// ====================================================================== real names
// UniFi masks names in support files; the server finds the real ones the bundle still holds.
const NAMES = { table: {}, on: (() => { try { return localStorage.getItem('usx.unmask') !== '0'; } catch { return true; } })() };
const RX_MASKED = /[A-Za-z0-9'._@-]{0,10}\*{2,}[A-Za-z0-9'._@-]{0,40}/g;
function renderText(text, rx) {
  if (!NAMES.on || !text || text.indexOf('**') < 0) return highlighted(text, rx);
  const frag = document.createDocumentFragment();
  let last = 0, m;
  RX_MASKED.lastIndex = 0;
  while ((m = RX_MASKED.exec(text))) {
    const real = NAMES.table[m[0]];
    if (!real) continue;
    if (m.index > last) frag.appendChild(highlighted(text.slice(last, m.index), rx));
    frag.appendChild(h('span', { class: 'unmasked', title: `Shown masked in the file as ${m[0]}` }, highlighted(real, rx)));
    last = m.index + m[0].length;
  }
  if (last < text.length) frag.appendChild(highlighted(text.slice(last), rx));
  return frag;
}
function personName(e) {
  if (!NAMES.on && e.extra && e.extra.masked_name) return e.extra.masked_name;
  return e.person;
}

// ====================================================================== state & routing
const S = { meta: null, sources: null, view: null, cleanup: [] };

function parseHash() {
  const raw = location.hash.replace(/^#\/?/, '');
  const [path, qs] = raw.split('?');
  const parts = (path || 'overview').split('/');
  return { name: parts[0] || 'overview', arg: parts[1], params: Object.fromEntries(new URLSearchParams(qs || '')) };
}
function hashFor(name, arg, params) {
  const p = new URLSearchParams(Object.entries(params || {}).filter(([, v]) => v !== '' && v != null && v !== false));
  const qs = p.toString();
  return '#/' + name + (arg != null ? '/' + arg : '') + (qs ? '?' + qs : '');
}
let _suppressRoute = false;
function setHashQuiet(hash) {
  if (location.hash === hash) return;
  _suppressRoute = true;
  history.replaceState(null, '', hash);
  setTimeout(() => { _suppressRoute = false; }, 0);
}
function go(name, arg, params) { location.hash = hashFor(name, arg, params); }

// ====================================================================== version & updates
S.update = null;
async function loadVersion(force) {
  try { S.update = force ? await apiPost('update/check', {}) : await api('version'); } catch { return; }
  const el = $('#version-line');
  clear(el);
  el.appendChild(document.createTextNode('v' + S.update.version));
  if (S.update.update_available) el.appendChild(h('span', { class: 'upd' }, 'Update v' + S.update.latest.version));
  staleBanner(S.update);
  return S.update;
}
function cmpVer(a, b) {
  const pa = String(a || '0').split(/[.-]/).map(n => parseInt(n, 10) || 0), pb = String(b || '0').split(/[.-]/).map(n => parseInt(n, 10) || 0);
  for (let i = 0; i < 3; i++) if ((pa[i] || 0) !== (pb[i] || 0)) return (pa[i] || 0) - (pb[i] || 0);
  return 0;
}
// the banner is fixed above the scrolling #main: pad #main by its height so it never hides the page head
function fitBanner() {
  const b = $('#stale-banner');
  document.documentElement.style.setProperty('--stale-h', b ? b.offsetHeight + 'px' : '0px');
}
window.addEventListener('resize', fitBanner);
// the page files are read from disk on every request but the server's code is loaded once: after a git pull, an
// iCloud sync or a manual copy the page can be newer than the server answering it — say so instead of failing oddly
function staleBanner(v) {
  let b = $('#stale-banner');
  const serverOld = cmpVer(v.version, UI_VERSION) < 0, diskNewer = v.disk_version && cmpVer(v.disk_version, v.version) > 0;
  if (!serverOld && !diskNewer && cmpVer(v.version, UI_VERSION) <= 0) { if (b) { b.remove(); fitBanner(); } return; }
  if (!b) { b = h('div', { id: 'stale-banner', role: 'status' }); document.body.appendChild(b); }
  clear(b);
  requestAnimationFrame(fitBanner);
  if (cmpVer(v.version, UI_VERSION) > 0) {
    append(b, [h('b', null, 'This page is older than the app (v' + v.version + ').'), ' Reload it to get the current version. ',
      h('button', { class: 'btn small', type: 'button', onclick: () => location.reload() }, 'Reload')]);
    return;
  }
  append(b, [h('b', null, `The app server is still running v${v.version}`), `, but this page is v${UI_VERSION}${v.disk_version && v.disk_version !== v.version ? ` and v${v.disk_version} is installed` : ''}. `,
    'New pages will not work until the server restarts. ',
    h('button', { class: 'btn small primary', type: 'button', onclick: async () => {
      try { await apiPost('restart', {}); } catch (e) {
        toast(e.message.includes('unknown endpoint') ? 'This older server cannot restart itself — stop it (Ctrl+C in its window) and start it again' : e.message);
        return;
      }
      overlay('Restarting', 'Loading the new code — the page reloads by itself.');
      const t0 = Date.now();
      while (Date.now() - t0 < 60000) {
        await new Promise(r => setTimeout(r, 1200));
        try { const nv = await (await fetch('/api/version', { cache: 'no-store' })).json(); if (cmpVer(nv.version, v.version) !== 0 || nv.version === UI_VERSION) { location.reload(); return; } } catch { /* restarting */ }
      }
      overlay('Still restarting?', 'Start the app again by hand.');
    } }, 'Restart now'),
    h('span', { class: 'faint', style: { marginLeft: '8px' } }, 'If you reach this app through an SSH tunnel, check the tunnel is not pointing at another copy.')]);
}
function overlay(title, text) {
  let o = $('#overlay');
  if (!o) { o = h('div', { id: 'overlay' }); document.body.appendChild(o); }
  clear(o);
  o.appendChild(h('div', { class: 'box' }, h('h2', null, title), h('div', { class: 'muted', style: { margin: '8px 0 14px' } }, text), loadingLine()));
  return o;
}
async function installUpdate() {
  const from = S.update && S.update.version;
  let res;
  try {
    res = await apiPost('update/install', {});
  } catch (e) { toast(e.message); loadVersion(); return; }
  if (res && res.state === 'installed') {    // Windows: no in-place restart
    overlay('Update installed', res.message + '.');
    const o = $('#overlay'); const ll = o.querySelector('.loading-line'); if (ll) ll.remove();
    return;
  }
  overlay('Updating', `Installing v${S.update.latest.version} and restarting — the page reloads by itself.`);
  const t0 = Date.now();
  while (Date.now() - t0 < 180000) {
    await new Promise(r => setTimeout(r, 1500));
    try {
      const v = await (await fetch('/api/version', { cache: 'no-store' })).json();
      if (v.version && v.version !== from) { location.reload(); return; }
      if (v.state === 'failed') { overlay('Update failed', v.error || 'unknown error'); return; }
    } catch { /* restarting */ }
  }
  overlay('Still restarting?', 'The new version did not answer within 3 minutes. Restart the app by hand.');
}

async function loadMeta() {
  ACCESS_INFO = null;
  try {
    S.meta = await api('meta');
  } catch (e) {
    S.meta = null;
  }
  S.sources = null;
  NAMES.table = {};
  if (S.meta) { try { NAMES.table = (await api('names')).masked || {}; } catch { /* older server */ } }
  const nameEl = $('#bundle-name'), whenEl = $('#bundle-when');
  if (S.meta) {
    const console_ = S.meta.devices.find(d => d.type === 'console');
    nameEl.textContent = (console_ ? console_.name + ' · ' : '') + (S.meta.meta.bundle_name || '');
    nameEl.title = S.meta.meta.source || '';
    whenEl.textContent = 'captured ' + fmtTs(+S.meta.meta.capture_us / 1000, { sec: false }) + ' ' + tzShort();
  } else {
    nameEl.textContent = 'No bundle loaded';
    whenEl.textContent = 'open one in Bundles';
  }
  renderTzSelect();
}
async function getSources() {
  if (!S.sources) S.sources = await api('sources');
  return S.sources;
}
function deviceById(id) { return S.meta && S.meta.devices.find(d => d.id === +id); }

const VIEWS = {};
async function route() {
  if (_suppressRoute) return;
  const r = parseHash();
  for (const fn of S.cleanup.splice(0)) { try { fn(); } catch { /* ignore */ } }
  hideTip();
  document.querySelectorAll('#nav a').forEach(a => a.classList.toggle('active', a.dataset.view === (r.name === 'device' ? 'devices' : r.name)));
  const main = $('#main');
  clear(main);
  if (!S.meta && r.name !== 'bundles' && r.name !== 'updates') {
    return go('bundles');
  }
  const fn = VIEWS[r.name] || VIEWS.overview;
  S.view = r.name;
  try {
    await fn(main, r);
  } catch (e) {
    if (isAbort(e)) return;
    console.error(e);
    main.appendChild(h('div', { class: 'view' }, h('div', { class: 'err-box' }, 'Something went wrong: ' + e.message)));
  }
}

function renderTzSelect() {
  const sel = $('#tz-select');
  clear(sel);
  const ctz = (S.meta && S.meta.console_tz) || 'UTC';
  const local = Intl.DateTimeFormat().resolvedOptions().timeZone;
  for (const [v, label] of [['console', `Console time (${ctz})`], ['UTC', 'UTC'], ['local', `This computer (${local})`]]) {
    sel.appendChild(h('option', { value: v, selected: TZ.mode === v }, label));
  }
}

// ====================================================================== small components
function statusBadge(state) {
  const st = (state || '').toUpperCase();
  const cls = st === 'CONNECTED' ? 'good' : !st ? 'unknown' : (st.includes('CONNECTING') || st.includes('UPDAT') ? 'warn' : 'bad');
  const label = st ? st.charAt(0) + st.slice(1).toLowerCase() : 'Unknown';
  return h('span', { class: 'status ' + cls }, h('span', { class: 'dot' }), label);
}
function levelBadge(level, flags) {
  const inferred = flags & FLAG_INFERRED;
  return h('span', { class: `lvl lvl-${level}` + (inferred ? ' inferred' : ''),
    title: inferred ? 'Level guessed from keywords (the program wrote no level)' : 'Level written by the program' },
  LEVELS[level] || '?');
}
function tile(label, value, sub, onclick) {
  return h('div', { class: 'tile' + (onclick ? ' link' : ''), onclick },
    h('div', { class: 'label' }, label), h('div', { class: 'value' }, value), sub ? h('div', { class: 'sub' }, sub) : null);
}
function emptyState(title, text) {
  return h('div', { class: 'empty' }, h('h3', null, title), text ? h('div', null, text) : null);
}
function loadingLine() { return h('div', { class: 'loading-line' }); }
// the search bar sticks to the top of the page; children use --bar-h to sit just below it
function pinBar(rootEl, barEl) {
  const ro = new ResizeObserver(() => rootEl.style.setProperty('--bar-h', barEl.offsetHeight + 'px'));
  ro.observe(barEl);
  return () => ro.disconnect();
}
function prefToggle(key, label, title, onChange, dflt = true) {
  let on = dflt;
  try { const v = localStorage.getItem(key); if (v !== null) on = v === '1'; } catch { /* ignore */ }
  const input = h('input', { type: 'checkbox', checked: on });
  input.addEventListener('change', () => { try { localStorage.setItem(key, input.checked ? '1' : '0'); } catch { /* ignore */ } onChange(input.checked); });
  return { el: h('label', { class: 'check', title }, input, label), on: () => input.checked };
}

function popover(anchorBtn, build, { right = false } = {}) {
  const wrap = anchorBtn.parentElement;
  let pop = null;
  function close() {
    if (pop) { pop.remove(); pop = null; document.removeEventListener('mousedown', outside, true); document.removeEventListener('keydown', esc, true); }
  }
  function outside(e) { if (pop && !pop.contains(e.target) && !anchorBtn.contains(e.target)) close(); }
  function esc(e) { if (e.key === 'Escape') { close(); e.stopPropagation(); } }
  anchorBtn.addEventListener('click', () => {
    if (pop) return close();
    pop = h('div', { class: 'pop' + (right ? ' right' : '') });
    build(pop, close);
    wrap.appendChild(pop);
    document.addEventListener('mousedown', outside, true);
    document.addEventListener('keydown', esc, true);
    const inp = pop.querySelector('input[type=text], input[type=search]');
    if (inp) inp.focus();
  });
  return { close };
}

// JSON tree -----------------------------------------------------------------
function jsonTree(value, depth = 0, key = null) {
  const keyNode = key != null ? [h('span', { class: 'jk' }, JSON.stringify(String(key))), ': '] : [];
  if (value === null) return h('div', { class: 'jrow' }, keyNode, h('span', { class: 'jnull' }, 'null'));
  if (Array.isArray(value) || typeof value === 'object') {
    const entries = Array.isArray(value) ? value.map((v, i) => [i, v]) : Object.entries(value);
    const isArr = Array.isArray(value);
    const det = h('details', { open: depth < 1 || (depth < 2 && entries.length <= 12) });
    let preview = null;
    if (!isArr) {
      const pk = ['name', 'displayName', 'alias', 'mac', 'host', 'ip', 'type', 'id', 'unique_id'].filter(k => typeof value[k] === 'string' && value[k]).slice(0, 3);
      if (pk.length) preview = h('span', { class: 'faint' }, '  ' + pk.map(k => `${k}: ${value[k]}`).join(' · '));
    }
    const sum = h('summary', null, keyNode, isArr ? '[' : '{', h('span', { class: 'jmeta' }, ` ${entries.length} ${isArr ? 'items' : 'keys'} `), isArr ? ']' : '}', preview);
    det.appendChild(sum);
    let rendered = false;
    const renderKids = () => {
      if (rendered) return; rendered = true;
      const LIM = 400;
      entries.slice(0, LIM).forEach(([k, v]) => det.appendChild(jsonTree(v, depth + 1, isArr ? null : k)));
      if (entries.length > LIM) {
        const more = h('div', { class: 'jrow jmeta' }, `… ${entries.length - LIM} more `);
        more.appendChild(h('a', { href: '#', onclick: e => { e.preventDefault(); more.remove(); entries.slice(LIM).forEach(([k, v]) => det.appendChild(jsonTree(v, depth + 1, isArr ? null : k))); } }, 'show all'));
        det.appendChild(more);
      }
    };
    if (det.open) renderKids(); else det.addEventListener('toggle', renderKids, { once: true });
    return det;
  }
  const cls = typeof value === 'string' ? 'js' : typeof value === 'number' ? 'jn' : 'jb';
  return h('div', { class: 'jrow' }, keyNode, h('span', { class: cls }, JSON.stringify(value)));
}

// sparkline -------------------------------------------------------------------
function sparkline(days, d0, d1, w = 120, hgt = 22) {
  const n = d1 - d0 + 1;
  const vals = [];
  let max = 0, peakDay = d0, total = 0;
  for (let d = d0; d <= d1; d++) {
    const v = +(days[d] || 0); vals.push(v); total += v;
    if (v > max) { max = v; peakDay = d; }
  }
  const svg = h('svg', { class: 'spark', width: w, height: hgt, viewBox: `0 0 ${w} ${hgt}` });
  if (!max) return svg;
  const pts = vals.map((v, i) => [n === 1 ? w / 2 : (i * (w - 2)) / (n - 1) + 1, hgt - 2 - (v / max) * (hgt - 4)]);
  const line = pts.map(p => p.map(x => x.toFixed(1)).join(',')).join(' ');
  svg.appendChild(h('path', { class: 'sa', d: `M${pts[0][0]},${hgt - 1} L${line.split(' ').join(' L')} L${pts[pts.length - 1][0]},${hgt - 1} Z` }));
  svg.appendChild(h('polyline', { class: 'sl', points: line }));
  const title = document.createElementNS('http://www.w3.org/2000/svg', 'title');
  title.textContent = `${fmtN(total)} in the last ${n} days · peak ${fmtN(max)} on ${fmtTs(peakDay * 86400000, { sec: false }).slice(0, 10)}`;
  svg.appendChild(title);
  return svg;
}

// ====================================================================== histogram
// series are listed bottom of the stack first; i = index in each bucket's counts
const SEV_SERIES = [{ i: 2, label: 'Errors', cls: 's-err', color: 'var(--critical)' }, { i: 1, label: 'Warnings', cls: 's-warn', color: 'var(--warning)' },
  { i: 0, label: 'Other', cls: 's-other', color: 'var(--sev-other)' }];
const ACCESS_SERIES = [{ i: 2, label: 'Denied', cls: 's-den', color: 'var(--critical)' }, { i: 1, label: 'Granted', cls: 's-gra', color: 'var(--granted)' },
  { i: 0, label: 'Other events', cls: 's-other', color: 'var(--sev-other)' }];
function Histogram({ height = 110, onZoom, series = SEV_SERIES, totalText = null }) {
  const root = h('div', { class: 'histo' });
  const bar = h('div', { class: 'histo-bar' });
  const totalEl = h('span', { class: 'histo-total num' });
  const legend = h('div', { class: 'legend' }, series.map(sr => h('span', { class: 'key' }, h('span', { class: 'sw', style: { background: sr.color } }), sr.label)));
  const tableBtn = h('button', { class: 'btn ghost small', type: 'button' }, 'Table');
  const resetBtn = h('button', { class: 'btn ghost small hidden', type: 'button' }, 'Reset zoom');
  const svgWrap = h('div');
  const tableWrap = h('div', { class: 'histo-table hidden' });
  append(bar, [totalEl, legend, h('span', { class: 'spacer' }), resetBtn, tableBtn]);
  append(root, [bar, svgWrap, tableWrap]);
  let data = null;
  let showTable = false;
  tableBtn.onclick = () => { showTable = !showTable; tableWrap.classList.toggle('hidden', !showTable); tableBtn.textContent = showTable ? 'Chart' : 'Table'; svgWrap.classList.toggle('hidden', showTable); renderTable(); };
  resetBtn.onclick = () => onZoom && onZoom(null, null);

  function niceStep(max, n = 3) {
    if (max <= 0) return 1;
    const raw = max / n, mag = Math.pow(10, Math.floor(Math.log10(raw)));
    const f = raw / mag;
    return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 5 ? 5 : 10) * mag;
  }
  function bucketLabel(t, bms) {
    if (bms >= 86400000) return fmtTs(t, { sec: false }).slice(0, 10);
    return fmtTs(t, { sec: bms < 60000 });
  }
  function axisLabel(t, bms, spanMs) {
    const s = fmtTs(t, { sec: false });
    if (bms >= 86400000) return s.slice(5, 10);
    if (spanMs > 2 * 86400000) return s.slice(5, 16);
    return s.slice(11, 16);
  }
  function roundTop(x, y, w, hh, r) {
    r = Math.min(r, w / 2, hh);
    return `M${x},${y + hh} L${x},${y + r} Q${x},${y} ${x + r},${y} L${x + w - r},${y} Q${x + w},${y} ${x + w},${y + r} L${x + w},${y + hh} Z`;
  }
  function render() {
    clear(svgWrap);
    if (!data) return;
    const W = Math.max(200, svgWrap.clientWidth || root.clientWidth || 600);
    const H = height;
    const m = { l: 46, r: 8, t: 6, b: 20 };
    const pw = W - m.l - m.r, ph = H - m.t - m.b;
    const counts = data.counts, nb = counts.length;
    const totals = counts.map(c => c[0] + c[1] + c[2]);
    const max = Math.max(1, ...totals);
    const step = niceStep(max);
    const ymax = Math.ceil(max / step) * step;
    const svg = h('svg', { width: W, height: H, viewBox: `0 0 ${W} ${H}`, role: 'img',
      'aria-label': `Records over time: ${fmtN(data.total)} total` });
    for (let v = 0; v <= ymax + 1e-9; v += step) {
      const y = m.t + ph - (v / ymax) * ph;
      svg.appendChild(h('line', { class: v === 0 ? 'base-line' : 'grid-line', x1: m.l, x2: W - m.r, y1: Math.round(y) + 0.5, y2: Math.round(y) + 0.5 }));
      const t = h('text', { class: 'tick', x: m.l - 6, y: y + 4, 'text-anchor': 'end' }); t.textContent = fmtCompact(v); svg.appendChild(t);
    }
    const bw = pw / nb;
    const gap = bw >= 6 ? 2 : bw >= 3 ? 1 : 0;
    const barW = Math.max(1, Math.min(24, bw - gap));
    const spanMs = nb * data.bucket_ms;
    const g = h('g');
    counts.forEach((c, i) => {
      const tot = totals[i];
      if (!tot) return;
      const x = m.l + i * bw + (bw - barW) / 2;
      let yb = m.t + ph;
      const bucket = h('g', { class: 'bucket' });
      const segs = series.map(sr => [c[sr.i], sr.cls]).filter(s => s[0] > 0);
      segs.forEach(([v, cls], si) => {
        let hh = (v / ymax) * ph;
        if (hh < 1) hh = 1;
        const isTop = si === segs.length - 1;
        const segGap = (!isTop && hh >= 5) ? 2 : 0;
        const y = yb - hh;
        if (isTop && barW >= 6 && hh >= 4) bucket.appendChild(h('path', { class: cls, d: roundTop(x, y, barW, hh, 4) }));
        else bucket.appendChild(h('rect', { class: cls, x, y: y + (segGap ? 0 : 0), width: barW, height: Math.max(1, hh - segGap) }));
        yb = y;
      });
      g.appendChild(bucket);
    });
    svg.appendChild(g);
    // x ticks
    const every = Math.max(1, Math.ceil(nb / Math.max(2, Math.floor(pw / 92))));
    for (let i = 0; i < nb; i += every) {
      const t = h('text', { class: 'tick', x: m.l + i * bw + bw / 2, y: H - 5, 'text-anchor': i === 0 ? 'start' : 'middle' });
      t.textContent = axisLabel(data.t0 + i * data.bucket_ms, data.bucket_ms, spanMs);
      svg.appendChild(t);
    }
    // hit layer + brush
    const brush = h('rect', { class: 'brush', y: m.t, height: ph, width: 0, x: 0, visibility: 'hidden' });
    const hit = h('rect', { class: 'hit', x: m.l, y: m.t, width: pw, height: ph + 4 });
    svg.appendChild(brush);
    svg.appendChild(hit);
    const idxAt = evt => {
      const r = svg.getBoundingClientRect();
      const x = (evt.clientX - r.left) * (W / r.width) - m.l;
      return Math.max(0, Math.min(nb - 1, Math.floor(x / bw)));
    };
    let dragFrom = null, hovered = null;
    hit.addEventListener('mousemove', evt => {
      const i = idxAt(evt);
      if (dragFrom != null) {
        const a = Math.min(dragFrom, i), b = Math.max(dragFrom, i);
        brush.setAttribute('x', m.l + a * bw); brush.setAttribute('width', (b - a + 1) * bw); brush.setAttribute('visibility', 'visible');
      }
      if (hovered) hovered.classList.remove('hover');
      const c = counts[i], t0 = data.t0 + i * data.bucket_ms;
      const tip = h('div', null, h('div', { class: 'tt-title' }, `${bucketLabel(t0, data.bucket_ms)} → ${bucketLabel(t0 + data.bucket_ms, data.bucket_ms)} ${tzShort()}`),
        ...[...series.map(sr => [sr.label, c[sr.i], sr.color]), ['Total', c[0] + c[1] + c[2], null]]
          .map(([n, v, col]) => h('div', { class: 'tt-row' }, h('span', { class: 'tt-key', style: { background: col || 'transparent' } }), h('b', null, fmtN(v)), h('span', { class: 'muted' }, n))),
        h('div', { class: 'tt-title', style: { marginTop: '4px' } }, 'Click to zoom · drag to select a range'));
      showTip(evt, tip);
      const bnode = g.children[[...counts.keys()].filter(k => totals[k]).indexOf(i)];
      if (bnode && totals[i]) { bnode.classList.add('hover'); hovered = bnode; }
    });
    hit.addEventListener('mouseleave', () => { hideTip(); if (hovered) hovered.classList.remove('hover'); });
    hit.addEventListener('mousedown', evt => { dragFrom = idxAt(evt); evt.preventDefault(); });
    const up = evt => {
      if (dragFrom == null) return;
      const i = idxAt(evt);
      const a = Math.min(dragFrom, i), b = Math.max(dragFrom, i);
      dragFrom = null;
      brush.setAttribute('visibility', 'hidden');
      hideTip();
      if (onZoom) onZoom(data.t0 + a * data.bucket_ms, data.t0 + (b + 1) * data.bucket_ms - 1);
    };
    hit.addEventListener('mouseup', up);
    svgWrap.appendChild(svg);
  }
  function renderTable() {
    clear(tableWrap);
    if (!showTable || !data) return;
    const tb = h('tbody');
    data.counts.forEach((c, i) => {
      const tot = c[0] + c[1] + c[2];
      if (!tot) return;
      tb.appendChild(h('tr', null, h('td', { class: 'num' }, bucketLabel(data.t0 + i * data.bucket_ms, data.bucket_ms)),
        series.map(sr => h('td', { class: 'r num' }, fmtN(c[sr.i]))), h('td', { class: 'r num' }, fmtN(tot))));
    });
    tableWrap.appendChild(h('table', { class: 'tbl' }, h('thead', null, h('tr', null, h('th', null, `Bucket start (${tzShort()})`), series.map(sr => h('th', { class: 'r' }, sr.label)), h('th', { class: 'r' }, 'Total'))), tb));
  }
  const ro = new ResizeObserver(debounce(render, 60));
  ro.observe(root);
  return {
    el: root,
    set(d, { zoomed = false } = {}) {
      data = d;
      root.classList.remove('loading');
      const b = d.by_class;
      totalEl.textContent = totalText ? totalText(d) : `${fmtN(d.total)} records` + (d.total ? ` · ${fmtN(b.error)} errors · ${fmtN(b.warn)} warnings` : '');
      resetBtn.classList.toggle('hidden', !zoomed);
      render(); renderTable();
    },
    loading() { root.classList.add('loading'); },
    destroy() { ro.disconnect(); },
  };
}

// ====================================================================== log explorer
const LEVEL_GROUPS = [
  { key: 'error', label: 'Errors', levels: [6, 7] },
  { key: 'warn', label: 'Warnings', levels: [5] },
  { key: 'info', label: 'Info', levels: [3, 4] },
  { key: 'debug', label: 'Debug', levels: [1, 2] },
  { key: 'none', label: 'No level', levels: [0] },
];
const PRESETS = [['all', 'All'], ['1h', '1h'], ['6h', '6h'], ['24h', '24h'], ['3d', '3d'], ['7d', '7d'], ['30d', '30d']];
const PRESET_MS = { '1h': 3600e3, '6h': 6 * 3600e3, '24h': 86400e3, '3d': 3 * 86400e3, '7d': 7 * 86400e3, '30d': 30 * 86400e3 };

function LogExplorer(host, { state, fixedDevice = null, onState }) {
  const st = Object.assign({ q: '', from: '', to: '', levels: '', srcs: '', apps: '', files: '', device: '', dterms: 'mac,id,ip',
    dself: '1', order: 'desc', undated: '' }, state || {});
  if (fixedDevice) st.device = String(fixedDevice);
  let cursor = null, loadingMore = false, done = false, rowsCount = 0, selRow = null, hlRx = null, ctxRid = null;
  const cleanup = [];

  // ---- query row
  const qInput = h('input', { type: 'text', value: st.q, placeholder: 'Search… e.g.  disconnected   F0:9F:C2:A1:B2:C3   "failed to"   fail*   -debug   a OR b', spellcheck: 'false', autocomplete: 'off' });
  const helpBtn = h('button', { class: 'btn ghost', type: 'button', title: 'Search syntax' }, '?');
  const helpWrap = h('span', { class: 'pop-wrap' }, helpBtn);
  popover(helpBtn, pop => {
    pop.classList.add('help');
    pop.style.width = '420px';
    append(pop, [
      h('div', null, h('code', null, 'word other'), ' — both words'),
      h('div', null, h('code', null, '"exact phrase"'), ' — words in this order'),
      h('div', null, h('code', null, 'disconn*'), ' — prefix'),
      h('div', null, h('code', null, 'a OR b'), ' — either'),
      h('div', null, h('code', null, '-word'), ' — exclude'),
      h('div', null, h('code', null, '192.0.2.17'), ' / ', h('code', null, 'F0:9F:C2:A1:B2:C3'), ' / ', h('code', null, 'ubnt_avclient'), ' — punctuation-joined terms match exactly (so .17 does not match .176)'),
      h('div', null, h('code', null, 'fts: …'), ' — raw SQLite FTS5 expression'),
      h('div', { class: 'muted', style: { marginTop: '6px' } }, 'Matching is by whole word, case-insensitive. Use * for partial words. Drag across the histogram to zoom into a time range.'),
    ]);
  }, { right: true });
  const searchBtn = h('button', { class: 'btn primary', type: 'button' }, 'Search');
  const qRow = h('div', { class: 'lx-q' }, qInput, helpWrap, searchBtn);

  // ---- filter row
  const presetSeg = h('div', { class: 'seg' });
  const rangeLabel = h('span', { class: 'muted num', style: { fontSize: '12px' } });
  const customBtn = h('button', { class: 'btn small', type: 'button' }, 'Custom…');
  const customWrap = h('span', { class: 'pop-wrap' }, customBtn);
  popover(customBtn, (pop, close) => {
    const fIn = h('input', { type: 'text', placeholder: 'YYYY-MM-DD HH:MM', value: st.from ? fmtTs(+st.from) : '' });
    const tIn = h('input', { type: 'text', placeholder: 'YYYY-MM-DD HH:MM', value: st.to ? fmtTs(+st.to) : '' });
    const err = h('div', { class: 'muted', style: { color: 'var(--critical-ink)' } });
    append(pop, [h('div', { class: 'field-label' }, `From (${tzShort()})`), fIn, h('div', { class: 'field-label' }, `To (${tzShort()})`), tIn, err,
      h('div', { class: 'row' }, h('button', { class: 'btn primary small', type: 'button', onclick: () => {
        const f = fIn.value.trim() ? wallToUtc(fIn.value) : null;
        const t = tIn.value.trim() ? wallToUtc(tIn.value) : null;
        if ((fIn.value.trim() && f == null) || (tIn.value.trim() && t == null)) { err.textContent = 'Use YYYY-MM-DD HH:MM'; return; }
        st.from = f == null ? '' : String(f); st.to = t == null ? '' : String(t + (tIn.value.trim().length <= 16 ? 59999 : 999));
        close(); refresh();
      } }, 'Apply'), h('button', { class: 'btn small', type: 'button', onclick: () => { st.from = ''; st.to = ''; close(); refresh(); } }, 'Clear'))]);
  });
  const levelChips = h('span', { class: 'row', style: { gap: '4px' } });
  const srcBtn = h('button', { class: 'btn small', type: 'button' }, 'Sources');
  const srcWrap = h('span', { class: 'pop-wrap' }, srcBtn);
  const devBtn = h('button', { class: 'btn small', type: 'button' }, 'Device');
  const devWrap = h('span', { class: 'pop-wrap' + (fixedDevice ? ' hidden' : '') }, devBtn);
  const activeChips = h('span', { class: 'row', style: { gap: '4px' } });
  const orderSeg = h('div', { class: 'seg' });
  const undatedChip = h('span', { class: 'chip', title: 'Records without a usable timestamp: config files, JSON, text dumps, lines from devices whose clock was not set' }, 'Undated');
  const filterRow = h('div', { class: 'lx-filters' }, presetSeg, customWrap, rangeLabel, h('span', { class: 'sep' }), levelChips,
    h('span', { class: 'sep' }), srcWrap, devWrap, undatedChip, activeChips, h('span', { class: 'spacer' }), orderSeg);

  // ---- device options
  const devOpts = h('div', { class: 'lx-filters' + (st.device ? '' : ' hidden') });

  const histo = Histogram({ onZoom: (a, b) => { st.from = a == null ? '' : String(a); st.to = b == null ? '' : String(b); refresh(); } });
  const statusEl = h('div', { class: 'lx-status' });
  const list = h('div');
  const sentinel = h('div', { class: 'lx-end' });
  const results = h('div', { class: 'lx-results' }, statusEl, list, sentinel);
  const ctx = h('div', { class: 'ctx hidden' });
  const body = h('div', { class: 'lx-body' }, results, ctx);
  const bar = h('div', { class: 'lx-bar' }, qRow, filterRow, devOpts);
  const root = h('div', { class: 'lx' }, bar, histo.el, body);
  host.appendChild(root);
  const chartT = prefToggle('usx.lx.chart', 'Chart', 'Show the activity chart above the results', on => histo.el.classList.toggle('hidden', !on || st.undated === '1'));
  filterRow.insertBefore(chartT.el, orderSeg);
  histo.el.classList.toggle('hidden', !chartT.on());
  cleanup.push(pinBar(root, bar));

  function emit() { if (onState) onState({ ...st }); }

  // ---- render controls
  function renderControls() {
    clear(presetSeg);
    const curPreset = st.from || st.to ? (st._preset || '') : 'all';
    for (const [k, label] of PRESETS) {
      presetSeg.appendChild(h('button', { type: 'button', class: curPreset === k ? 'on' : '', title: k === 'all' ? 'Whole bundle' : `Last ${label} before the newest record`,
        onclick: () => {
          if (k === 'all') { st.from = ''; st.to = ''; st._preset = ''; }
          else { const end = S.meta.ts_max; st.from = String(end - PRESET_MS[k]); st.to = String(end); st._preset = k; }
          refresh();
        } }, label));
    }
    rangeLabel.textContent = st.from || st.to ? `${st.from ? fmtTs(+st.from) : '…'} → ${st.to ? fmtTs(+st.to) : '…'}` : '';
    clear(levelChips);
    const sel = new Set(st.levels ? st.levels.split(',').map(Number) : []);
    for (const g of LEVEL_GROUPS) {
      const on = g.levels.every(l => sel.has(l));
      levelChips.appendChild(h('span', { class: 'chip' + (on ? ' on' : ''), onclick: () => {
        if (on) g.levels.forEach(l => sel.delete(l)); else g.levels.forEach(l => sel.add(l));
        st.levels = [...sel].sort().join(','); refresh();
      } }, g.label));
    }
    undatedChip.classList.toggle('on', st.undated === '1');
    undatedChip.onclick = () => { st.undated = st.undated === '1' ? '' : '1'; refresh(); };
    clear(orderSeg);
    for (const [k, label] of [['desc', 'Newest first'], ['asc', 'Oldest first']]) {
      orderSeg.appendChild(h('button', { type: 'button', class: st.order === k ? 'on' : '', disabled: st.undated === '1', onclick: () => { st.order = k; refresh(); } }, label));
    }
    // active filter chips
    clear(activeChips);
    const srcIds = st.srcs ? st.srcs.split(',').map(Number) : [];
    const apps = st.apps ? st.apps.split(',') : [];
    const files = st.files ? st.files.split(',') : [];
    const mk = (label, onx, title) => h('span', { class: 'chip on', title, onclick: onx }, label, h('span', { class: 'x' }, '✕'));
    apps.forEach(a => activeChips.appendChild(mk(appLabel(a), () => { st.apps = apps.filter(x => x !== a).join(','); refresh(); })));
    srcIds.forEach(id => activeChips.appendChild(mk(shortSrc(id), () => { st.srcs = srcIds.filter(x => x !== id).join(','); refresh(); }, srcLabel(id))));
    files.forEach(f => activeChips.appendChild(mk('file #' + f, () => { st.files = files.filter(x => x !== f).join(','); refresh(); })));
    if (st.device && !fixedDevice) {
      const d = deviceById(st.device);
      activeChips.appendChild(mk('device: ' + (d ? d.name : st.device), () => { st.device = ''; refresh(); }));
    }
    // device options
    devOpts.classList.toggle('hidden', !st.device);
    clear(devOpts);
    if (st.device) {
      const kinds = new Set(st.dterms.split(',').filter(Boolean));
      devOpts.appendChild(h('span', { class: 'muted', style: { fontSize: '12px' } }, 'Match the device by'));
      for (const [k, label, tip] of [['mac', 'MAC', 'MAC address in any notation'], ['id', 'IDs', 'Protect / Access identifiers'], ['ip', 'IP address', 'Its IP address (can be noisy if addresses changed)'], ['name', 'Names', 'Device names and aliases (noisy for short names)']]) {
        devOpts.appendChild(h('label', { class: 'check', title: tip }, h('input', { type: 'checkbox', checked: kinds.has(k), onchange: e => {
          if (e.target.checked) kinds.add(k); else kinds.delete(k);
          st.dterms = [...kinds].join(','); refresh();
        } }), label));
      }
      devOpts.appendChild(h('span', { class: 'sep' }));
      devOpts.appendChild(h('label', { class: 'check', title: 'Include every record from the support file the device shipped inside the bundle' },
        h('input', { type: 'checkbox', checked: st.dself !== '0', onchange: e => { st.dself = e.target.checked ? '1' : '0'; refresh(); } }), "Device's own support file"));
    }
  }

  // ---- source & device pickers
  popover(srcBtn, async (pop, close) => {
    pop.style.width = '440px';
    const search = h('input', { type: 'search', placeholder: 'Filter sources…' });
    const listEl = h('div');
    append(pop, [search, listEl]);
    const data = await getSources();
    const selApps = new Set(st.apps ? st.apps.split(',') : []);
    const selSrc = new Set(st.srcs ? st.srcs.split(',').map(Number) : []);
    const draw = () => {
      clear(listEl);
      const f = search.value.trim().toLowerCase();
      for (const a of data.apps) {
        const srcs = a.sources.filter(s => !f || s.label.toLowerCase().includes(f));
        if (f && !srcs.length) continue;
        listEl.appendChild(h('div', { class: 'opt', style: { fontWeight: 600 } },
          h('input', { type: 'checkbox', checked: selApps.has(a.app), onchange: e => {
            if (e.target.checked) selApps.add(a.app); else selApps.delete(a.app);
            st.apps = [...selApps].join(','); refresh();
          } }), a.label, h('span', { class: 'cnt' }, `${fmtCompact(a.records)} · ${fmtCompact(a.errors)} err`)));
        for (const s of srcs.slice(0, f ? 200 : 25)) {
          listEl.appendChild(h('label', { class: 'opt', style: { paddingLeft: '28px' }, title: s.label },
            h('input', { type: 'checkbox', checked: selSrc.has(s.id), onchange: e => {
              if (e.target.checked) selSrc.add(s.id); else selSrc.delete(s.id);
              st.srcs = [...selSrc].join(','); refresh();
            } }), h('span', { style: { overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } }, shortSrc(s.id)),
            h('span', { class: 'cnt' }, `${fmtCompact(s.nrecords)}` + (s.nerr ? ` · ${fmtCompact(s.nerr)} err` : ''))));
        }
        if (!f && srcs.length > 25) listEl.appendChild(h('div', { class: 'faint', style: { paddingLeft: '28px', fontSize: '11px' } }, `${srcs.length - 25} more — type to filter`));
      }
    };
    search.addEventListener('input', debounce(draw, 120));
    draw();
  });
  popover(devBtn, (pop, close) => {
    pop.style.width = '360px';
    const search = h('input', { type: 'search', placeholder: 'Filter devices…' });
    const listEl = h('div');
    append(pop, [search, listEl]);
    const draw = () => {
      clear(listEl);
      const f = search.value.trim().toLowerCase();
      for (const d of S.meta.devices) {
        if (f && !(d.name + ' ' + d.mac + ' ' + d.type).toLowerCase().includes(f)) continue;
        listEl.appendChild(h('div', { class: 'opt', onclick: () => { st.device = String(d.id); close(); refresh(); } },
          icon(d.type), d.name, h('span', { class: 'cnt mono' }, d.mac)));
      }
    };
    search.addEventListener('input', draw);
    draw();
  });

  // ---- data
  function params() {
    const p = { q: st.q, from: st.from, to: st.to, levels: st.levels, srcs: st.srcs, apps: st.apps, files: st.files,
      device: st.device, order: st.order };
    if (st.device) { p.dterms = st.dterms; p.dself = st.dself; }
    if (st.undated === '1') p.undated = '1';
    return p;
  }
  const channel = 'lx' + Math.random();
  async function refresh() {
    st.q = qInput.value.trim();
    renderControls();
    emit();
    cursor = null; done = false; rowsCount = 0; selRow = null;
    clear(list);
    closeCtx();
    statusEl.textContent = '';
    statusEl.appendChild(loadingLine());
    histo.el.classList.toggle('hidden', st.undated === '1' || !chartT.on());
    const p = params();
    if (st.undated !== '1') {
      histo.loading();
      api('histogram', p, channel + 'h').then(d => histo.set(d, { zoomed: !!(st.from || st.to) })).catch(e => { if (!isAbort(e)) console.warn(e); });
    }
    await loadPage(true);
  }
  async function loadPage(first) {
    if (loadingMore || done) return;
    loadingMore = true;
    try {
      const p = params();
      if (cursor != null) p.cursor = cursor;
      p.limit = 200;
      const res = await api('search', p, channel);
      hlRx = buildHighlighter(res.highlight);
      if (first) {
        clear(statusEl);
        append(statusEl, [st.undated === '1' ? 'Undated records' : (st.order === 'asc' ? 'Oldest first' : 'Newest first'),
          res.expr ? h('span', { class: 'faint mono', title: 'Full-text expression sent to the index' }, res.expr.length > 120 ? res.expr.slice(0, 120) + '…' : res.expr) : null,
          h('span', { class: 'spacer' }), h('span', { class: 'faint' }, `times in ${tzShort()} · click a line for context`)]);
      }
      for (const r of res.rows) list.appendChild(renderRow(r));
      rowsCount += res.rows.length;
      cursor = res.next_cursor;
      done = cursor == null;
      sentinel.textContent = done ? (rowsCount ? `End of results · ${fmtN(rowsCount)} shown` : '') : 'Loading more…';
      if (first && !res.rows.length) {
        list.appendChild(emptyState('No matching records', st.q ? 'Try fewer words, a prefix with *, or widen the time range.' : 'Nothing in this range with these filters.'));
      }
      if (rowsCount >= 20000) { done = true; sentinel.textContent = `${fmtN(rowsCount)} shown — refine the search or zoom the histogram to see more`; }
    } catch (e) {
      if (!isAbort(e)) { clear(statusEl); statusEl.appendChild(h('span', { style: { color: 'var(--critical-ink)' } }, e.message)); }
    } finally {
      loadingMore = false;
    }
  }
  const io = new IntersectionObserver(ents => { if (ents.some(e => e.isIntersecting) && !done && cursor != null) loadPage(false); }, { rootMargin: '600px' });
  io.observe(sentinel);
  cleanup.push(() => io.disconnect(), () => histo.destroy());

  function renderRow(r) {
    const lines = r.text.split('\n');
    let first = lines.slice(0, 3).join('\n');
    if (r.ts != null && first[0] !== '{') first = first.replace(RX_LEAD_TS, '');
    const more = r.nlines > 1 ? h('div', { class: 'more' }, `+${r.nlines - 1} more line${r.nlines > 2 ? 's' : ''}` + (r.truncated ? ' (truncated)' : '')) : null;
    const dev = r.device_id ? deviceById(r.device_id) : null;
    const t = r.ts != null ? fmtTs(r.ts, { ms: true }) : (r.flags & FLAG_BADCLOCK ? h('span', { class: 'badclock', title: 'The device clock was not set when this was written; the original time is in the text' }, 'clock not set') : h('span', { class: 'faint' }, 'undated'));
    const fname = (r.vpath || '').split('/').pop();
    const row = h('div', { class: 'lrow', tabindex: '-1' },
      h('div', { style: { minWidth: '0' } }, h('div', { class: 't' }, t),
        h('div', { class: 's', title: r.vpath + (r.line ? ':' + r.line : '') }, dev ? h('span', { class: 'dev' }, dev.name + ' · ') : h('span', null, appLabel(r.app) + ' · '), fname)),
      h('div', null, levelBadge(r.level, r.flags)),
      h('div', { style: { minWidth: '0' } }, h('div', { class: 'm' }, renderText(first, hlRx)), more));
    row.addEventListener('click', () => select(row, r));
    row._rec = r;
    return row;
  }
  function select(row, r) {
    if (selRow) selRow.classList.remove('sel', 'open');
    selRow = row;
    row.classList.add('sel', 'open');
    openCtx(r);
  }
  function move(delta) {
    const rows = [...list.querySelectorAll('.lrow')];
    if (!rows.length) return;
    let i = selRow ? rows.indexOf(selRow) : -1;
    i = Math.max(0, Math.min(rows.length - 1, i + delta));
    select(rows[i], rows[i]._rec);
    rows[i].scrollIntoView({ block: 'nearest' });
  }

  // ---- context drawer
  let ctxBefore = 60, ctxAfter = 60, wrap = true;
  async function openCtx(r) {
    ctxRid = r.rid;
    body.classList.add('with-ctx');
    ctx.classList.remove('hidden');
    clear(ctx);
    ctx.appendChild(loadingLine());
    try {
      const c = await api('context', { rid: r.rid, before: ctxBefore, after: ctxAfter }, channel + 'c');
      if (ctxRid !== r.rid) return;
      renderCtx(c, r);
    } catch (e) {
      if (!isAbort(e)) { clear(ctx); ctx.appendChild(h('div', { class: 'err-box', style: { margin: '10px' } }, e.message)); }
    }
  }
  function renderCtx(c, r) {
    clear(ctx);
    const rec = c.record, f = c.file;
    const dev = f.device_id ? deviceById(f.device_id) : null;
    const head = h('div', { class: 'ctx-head' },
      h('div', { class: 'row' }, levelBadge(rec.level, rec.flags), h('b', { class: 'num' }, rec.ts != null ? fmtTs(rec.ts, { ms: true }) + ' ' + tzShort() : 'undated'),
        rec.ts != null ? h('span', { class: 'faint num' }, `UTC ${new Date(rec.ts).toISOString().replace('T', ' ').slice(0, 23)}`) : null,
        h('span', { class: 'spacer' }), h('button', { class: 'btn ghost small', type: 'button', title: 'Close (Esc)', onclick: () => { closeCtx(); if (selRow) selRow.classList.remove('sel', 'open'); } }, '✕')),
      h('div', { class: 'ctx-path' }, f.vpath + ':' + rec.line),
      h('div', { class: 'row', style: { fontSize: '12px' } },
        dev ? h('a', { href: hashFor('device', dev.id) }, icon(dev.type), ' ', dev.name) : null,
        f.source ? h('span', { class: 'muted' }, f.source) : null,
        f.tz ? h('span', { class: 'faint', title: 'Timezone used for timestamps written without an offset in this file' }, 'file tz: ' + f.tz + (f.tz_confident ? '' : ' (guessed)')) : null),
      h('div', { class: 'row' },
        rec.ts != null ? h('a', { class: 'btn small primary', href: hashFor('incident', null, { at: rec.ts, win: 900000, device: f.device_id || (fixedDevice || '') }) }, 'Investigate this moment') : null,
        h('a', { class: 'btn small', href: hashFor('files', f.id, { line: rec.line }) }, 'Open in file'),
        f.indexed ? h('button', { class: 'btn small', type: 'button', onclick: () => { st.files = String(f.id); refresh(); } }, 'Only this file') : null,
        rec.src ? h('button', { class: 'btn small', type: 'button', onclick: () => { st.srcs = String(rec.src); st.files = ''; refresh(); } }, 'Only this source') : null,
        rec.ts != null ? h('button', { class: 'btn small', type: 'button', title: 'Everything from all logs within ±1 minute', onclick: () => { st.from = String(rec.ts - 60000); st.to = String(rec.ts + 60000); st.q = ''; qInput.value = ''; st.srcs = ''; st.files = ''; st.apps = ''; st.levels = ''; if (!fixedDevice) st.device = ''; refresh(); } }, '±1 min, all logs') : null,
        h('button', { class: 'btn small', type: 'button', onclick: () => { navigator.clipboard.writeText(r.text).then(() => toast('Copied')); } }, 'Copy'),
        h('label', { class: 'check', style: { marginLeft: 'auto' } }, h('input', { type: 'checkbox', checked: wrap, onchange: e => { wrap = e.target.checked; codeEl.classList.toggle('wrap', wrap); } }), 'Wrap')));
    const codeEl = h('div', { class: 'code' + (wrap ? ' wrap' : '') });
    const moreBefore = h('button', { class: 'btn ghost small', type: 'button', onclick: () => { ctxBefore += 200; openCtx(r); } }, 'More above');
    const moreAfter = h('button', { class: 'btn ghost small', type: 'button', onclick: () => { ctxAfter += 200; openCtx(r); } }, 'More below');
    let hlEl = null;
    c.lines.forEach((tx, i) => {
      const no = c.first_line + i;
      const isHl = no >= c.hl_from && no <= c.hl_to;
      const ln = h('div', { class: 'ln ' + (isHl ? 'hl ' : '') + lineClass(tx) }, h('span', { class: 'no' }, no), h('span', { class: 'tx' }, renderText(tx, isHl ? hlRx : null)));
      if (isHl && !hlEl) hlEl = ln;
      codeEl.appendChild(ln);
    });
    const lines = h('div', { class: 'ctx-lines' }, c.first_line > 1 ? h('div', { style: { padding: '4px 10px' } }, moreBefore) : null, codeEl, h('div', { style: { padding: '4px 10px' } }, moreAfter));
    append(ctx, [head, lines]);
    if (hlEl) requestAnimationFrame(() => {
      lines.scrollTop += hlEl.getBoundingClientRect().top - lines.getBoundingClientRect().top - lines.clientHeight / 4;
    });
  }
  function closeCtx() {
    ctxRid = null; ctxBefore = 60; ctxAfter = 60;
    body.classList.remove('with-ctx');
    ctx.classList.add('hidden');
    clear(ctx);
  }

  // ---- events
  searchBtn.onclick = () => refresh();
  qInput.addEventListener('keydown', e => { if (e.key === 'Enter') refresh(); });
  const keys = e => {
    if (!document.body.contains(root)) return;
    const inInput = /INPUT|TEXTAREA|SELECT/.test(document.activeElement && document.activeElement.tagName);
    if (e.key === '/' && !inInput) { e.preventDefault(); qInput.focus(); qInput.select(); }
    else if (e.key === 'Escape' && !inInput && ctxRid != null) { closeCtx(); if (selRow) selRow.classList.remove('sel', 'open'); }
    else if (!inInput && (e.key === 'j' || e.key === 'ArrowDown')) { e.preventDefault(); move(1); }
    else if (!inInput && (e.key === 'k' || e.key === 'ArrowUp')) { e.preventDefault(); move(-1); }
  };
  document.addEventListener('keydown', keys);
  cleanup.push(() => document.removeEventListener('keydown', keys));

  refresh();
  return { destroy: () => cleanup.forEach(f => f()), refresh, state: st, focus: () => qInput.focus() };
}

function appLabel(a) {
  return { system: 'System', core: 'UniFi OS', ulp: 'Identity (ulp-go)', uid: 'UID agent', access: 'Access', protect: 'Protect', device: 'Device support files', network: 'Network', other: 'Other' }[a] || a;
}
function srcObj(id) {
  if (!S.sources) return null;
  for (const a of S.sources.apps) for (const s of a.sources) if (s.id === id) return s;
  return null;
}
function srcLabel(id) { const s = srcObj(id); return s ? s.label : 'source #' + id; }
function shortSrc(id) {
  const s = srcObj(id);
  if (!s) return 'source #' + id;
  const l = s.label;
  if (s.device_id) return l;
  const parts = l.split('/');
  return parts.length > 2 ? parts[0].replace(/^unifi-/, '') + '/…/' + parts[parts.length - 1] : l;
}

// ====================================================================== file viewer
function FileViewer(host, fileId, { line = null, onNavigate } = {}) {
  const root = h('div', { class: 'viewer-pane' });
  host.appendChild(root);
  let destroyed = false;
  let vs = null;
  (async () => {
    root.appendChild(loadingLine());
    let f;
    try { f = await api(`files/${fileId}`); } catch (e) { clear(root); root.appendChild(h('div', { class: 'err-box', style: { margin: '12px' } }, e.message)); return; }
    if (destroyed) return;
    clear(root);
    const crumbs = h('div', { class: 'crumbs' });
    (f.crumbs || []).forEach((c, i) => {
      if (i) crumbs.appendChild(document.createTextNode(' / '));
      crumbs.appendChild(h('a', { href: hashFor('files', c.id) }, c.name));
    });
    const dev = f.device_id ? deviceById(f.device_id) : null;
    const meta = h('div', { class: 'viewer-meta' },
      h('span', null, h('b', null, fmtBytes(f.size)), f.enc ? ` (${f.enc} decompressed)` : ''),
      h('span', null, 'type ', h('b', null, f.ctype || f.kind)),
      f.fmt ? h('span', null, 'timestamps ', h('b', null, f.fmt), f.tz ? ` · ${f.tz}${f.tz_confident ? '' : ' (guessed)'}` : '') : null,
      f.nrecords != null ? h('span', null, h('b', null, fmtN(f.nrecords)), ' records') : null,
      f.nerr ? h('span', null, h('b', { style: { color: 'var(--critical-ink)' } }, fmtN(f.nerr)), ' errors') : null,
      f.nwarn ? h('span', null, h('b', null, fmtN(f.nwarn)), ' warnings') : null,
      f.ts_min ? h('span', { class: 'num' }, fmtTs(f.ts_min, { sec: false }), ' → ', fmtTs(f.ts_max, { sec: false })) : null,
      dev ? h('a', { href: hashFor('device', dev.id) }, icon(dev.type), ' ', dev.name) : null,
      !f.indexed && f.kind === 'file' ? h('span', { class: 'faint' }, 'not indexed: ' + (f.skip_reason || (f.dup_of ? 'duplicate of ' + (f.dup_vpath || '#' + f.dup_of) : f.ctype))) : null,
      f.error ? h('span', { style: { color: 'var(--critical-ink)' } }, f.error) : null);
    const findIn = h('input', { type: 'search', placeholder: 'Find in file…', style: { width: '220px' } });
    const findInfo = h('span', { class: 'find-hits' });
    const actions = h('div', { class: 'row' },
      f.indexed ? h('a', { class: 'btn small', href: hashFor('logs', null, { files: f.id }) }, 'Search in this file') : null,
      f.kind === 'file' ? h('a', { class: 'btn small', href: `/api/files/${f.id}/raw` }, 'Download') : null,
      h('span', { class: 'spacer' }), findIn, findInfo);
    const headEl = h('div', { class: 'viewer-head' }, crumbs, meta, f.kind === 'file' ? actions : null);
    root.appendChild(headEl);
    if (f.kind !== 'file') {
      const stats = await api(`files/${f.id}/stats`);
      root.appendChild(h('div', { style: { padding: '14px' } }, h('div', { class: 'tiles' },
        tile('Files', fmtN(stats.files)), tile('Records', fmtCompact(stats.records)), tile('Errors', fmtCompact(stats.errors)), tile('Warnings', fmtCompact(stats.warnings))),
      h('div', { class: 'muted' }, f.kind === 'archive' ? 'Archive — expand it in the tree to browse its files.' : 'Folder — pick a file in the tree.')));
      return;
    }
    if (f.ctype === 'empty' || f.size === 0) { root.appendChild(emptyState('Empty file')); return; }
    if (f.ctype === 'binary') return renderHex(f);
    const isJson = f.ctype === 'json' || /\.json$/i.test(f.name);
    if (isJson && f.size && f.size < 8e6) {
      const seg = h('div', { class: 'seg' });
      const holder = h('div', { style: { flex: '1', minHeight: '0', display: 'flex', flexDirection: 'column' } });
      let mode = line ? 'text' : 'tree';
      const draw = () => {
        clear(seg);
        for (const [k, l] of [['tree', 'Tree'], ['text', 'Text']]) seg.appendChild(h('button', { type: 'button', class: mode === k ? 'on' : '', onclick: () => { mode = k; draw(); } }, l));
        clear(holder);
        if (mode === 'tree') renderJsonTree(holder, f); else renderText(holder, f);
      };
      actions.insertBefore(seg, actions.firstChild);
      root.appendChild(holder);
      draw();
    } else {
      renderText(root, f);
    }
    findIn.addEventListener('keydown', async e => {
      if (e.key !== 'Enter' || !findIn.value.trim()) return;
      clear(findInfo); findInfo.textContent = 'searching…';
      const res = await api(`files/${f.id}/find`, { q: findIn.value.trim() });
      clear(findInfo);
      if (!res.matches.length) { findInfo.textContent = 'no match'; return; }
      let k = 0;
      const lbl = h('span', { class: 'num' });
      const show = () => { lbl.textContent = `${k + 1} / ${res.matches.length}${res.more ? '+' : ''} (line ${res.matches[k]})`; if (vs) vs.scrollTo(res.matches[k], findIn.value.trim()); };
      append(findInfo, [h('button', { class: 'btn ghost small', type: 'button', onclick: () => { k = (k - 1 + res.matches.length) % res.matches.length; show(); } }, '↑'),
        h('button', { class: 'btn ghost small', type: 'button', onclick: () => { k = (k + 1) % res.matches.length; show(); } }, '↓'), lbl]);
      show();
    });
  })();

  async function renderJsonTree(holder, f) {
    const box = h('div', { class: 'vscroll', style: { padding: '10px 14px', background: 'var(--surface-1)' } });
    holder.appendChild(box);
    box.appendChild(loadingLine());
    try {
      const txt = await (await fetch(`/api/files/${f.id}/raw`)).text();
      clear(box);
      box.appendChild(h('div', { class: 'json' }, jsonTree(JSON.parse(txt))));
    } catch (e) {
      clear(box);
      box.appendChild(h('div', { class: 'muted' }, 'Not valid JSON (' + e.message + ') — showing text.'));
      renderText(holder, f);
    }
  }
  function renderText(holder, f) {
    const box = h('div', { class: 'vscroll' });
    holder.appendChild(box);
    vs = VirtualLines(box, f.id, { line });
  }
  async function renderHex(f) {
    const box = h('div', { class: 'vscroll', style: { padding: '10px 14px' } });
    root.appendChild(box);
    let off = 0;
    const code = h('div', { class: 'code' });
    const moreBtn = h('button', { class: 'btn small', type: 'button' }, 'Load more');
    box.appendChild(h('div', { class: 'muted', style: { marginBottom: '8px' } }, 'Binary content — hex view.'));
    append(box, [code, h('div', { style: { padding: '8px 0' } }, moreBtn)]);
    const load = async () => {
      const r = await api(`files/${f.id}/hex`, { offset: off, length: 4096 });
      for (const [o, hex, asc] of r.rows) code.appendChild(h('div', { class: 'ln' }, h('span', { class: 'no' }, o.toString(16).padStart(8, '0')), h('span', { class: 'tx' }, hex.padEnd(48, ' ') + '  ' + asc)));
      off += 4096;
      if (off >= r.size) moreBtn.remove();
    };
    moreBtn.onclick = load;
    load();
  }
  return { el: root, destroy() { destroyed = true; if (vs) vs.destroy(); } };
}

function VirtualLines(box, fileId, { line = null } = {}) {
  const LH = 18, CHUNK = 400, MAXPX = 12e6;
  const spacer = h('div', { class: 'spacer-y' });
  const win = h('div', { class: 'win code' });
  append(box, [spacer, win]);
  const cache = new Map(), pending = new Set();
  let total = 0, scale = 1, hlLine = line, hlNeedle = null, destroyed = false;
  async function chunk(k) {
    if (cache.has(k) || pending.has(k)) return;
    pending.add(k);
    try {
      const r = await api(`files/${fileId}/lines`, { start: k * CHUNK + 1, count: CHUNK });
      cache.set(k, r.lines);
      if (r.total !== total) { total = r.total; layout(); }
      if (cache.size > 80) cache.delete(cache.keys().next().value);
    } finally { pending.delete(k); }
    if (!destroyed) draw();
  }
  function layout() {
    const virt = total * LH;
    const vh = box.clientHeight || 600;
    spacer.style.height = Math.min(virt, MAXPX) + 'px';
    scale = virt > MAXPX ? (virt - vh) / (MAXPX - vh) : 1;
  }
  let needleRx = null;
  function draw() {
    const vh = box.clientHeight || 600;
    const virtTop = box.scrollTop * scale;
    const first = Math.max(0, Math.floor(virtTop / LH));
    const count = Math.ceil(vh / LH) + 4;
    clear(win);
    win.style.transform = `translateY(${box.scrollTop - (virtTop - first * LH)}px)`;
    for (let i = first; i < Math.min(total || first + count, first + count); i++) {
      const k = Math.floor(i / CHUNK);
      const lines = cache.get(k);
      if (!lines) { chunk(k); win.appendChild(h('div', { class: 'ln' }, h('span', { class: 'no' }, i + 1), h('span', { class: 'tx faint' }, '…'))); continue; }
      const tx = lines[i - k * CHUNK];
      if (tx === undefined) continue;
      const no = i + 1;
      win.appendChild(h('div', { class: 'ln ' + (no === hlLine ? 'hl ' : '') + lineClass(tx) }, h('span', { class: 'no' }, no),
        h('span', { class: 'tx' }, renderText(tx, needleRx && no === hlLine ? needleRx : null))));
    }
  }
  function scrollTo(n, needle) {
    hlLine = n;
    needleRx = needle ? buildHighlighter([needle]) : null;
    const vh = box.clientHeight || 600;
    box.scrollTop = Math.max(0, ((n - 1) * LH - vh / 3) / scale);
    draw();
  }
  const onScroll = () => requestAnimationFrame(draw);
  box.addEventListener('scroll', onScroll);
  const ro = new ResizeObserver(() => { layout(); draw(); });
  ro.observe(box);
  (async () => {
    const r = await api(`files/${fileId}/lines`, { start: 1, count: CHUNK });
    cache.set(0, r.lines);
    total = r.total;
    layout();
    if (line) scrollTo(line); else draw();
  })();
  return { scrollTo, destroy() { destroyed = true; ro.disconnect(); } };
}

// ====================================================================== file tree
function FileTree(host, { rootId = null, onSelect, selected = null }) {
  const filter = h('input', { type: 'search', placeholder: 'Find files by name or path…' });
  const tree = h('div', { class: 'tree' });
  const pane = h('div', { class: 'tree-pane' }, h('div', { class: 'tree-tools' }, filter), tree);
  host.appendChild(pane);
  const nodes = new Map();
  let selEl = null, rootVpath = null;
  function nodeRow(n, depth) {
    const hasKids = n.kind !== 'file';
    const tw = h('span', { class: 'tw' }, hasKids ? '▸' : '');
    const dim = n.kind === 'file' && !n.indexed;
    const title = n.kind === 'file' ? [n.ctype, fmtBytes(n.size), n.nrecords != null ? fmtN(n.nrecords) + ' records' : null,
      dim ? 'not indexed: ' + (n.skip_reason || (n.dup_of ? 'duplicate' : n.ctype)) : null, n.error].filter(Boolean).join(' · ') : (n.children + ' items');
    const row = h('div', { class: 'tnode' + (dim ? ' dim' : ''), style: { paddingLeft: 8 + depth * 14 + 'px' }, title, dataset: { id: n.id } },
      tw, icon(fileIconName(n)), h('span', { class: 'nm' }, n.name), n.nerr ? h('span', { class: 'badge' }, fmtCompact(n.nerr)) : null);
    const kids = h('div', { class: 'hidden' });
    const wrap = h('div', null, row, kids);
    let loaded = false;
    async function toggle(open) {
      const willOpen = open ?? kids.classList.contains('hidden');
      if (willOpen && !loaded) {
        loaded = true;
        const r = await api('files/children', { parent: n.id });
        for (const c of r.children) kids.appendChild(nodeRow(c, depth + 1));
      }
      kids.classList.toggle('hidden', !willOpen);
      tw.textContent = willOpen ? '▾' : '▸';
    }
    nodes.set(n.id, { row, toggle });
    row.addEventListener('click', () => {
      if (hasKids) toggle();
      markSel(row);
      onSelect && onSelect(n.id, n);
    });
    return wrap;
  }
  function markSel(row) { if (selEl) selEl.classList.remove('sel'); selEl = row; row.classList.add('sel'); }
  async function load() {
    clear(tree);
    const r = await api('files/children', rootId ? { parent: rootId } : {});
    for (const c of r.children) tree.appendChild(nodeRow(c, 0));
    if (rootId) { try { rootVpath = (await api(`files/${rootId}`)).vpath; } catch { /* ignore */ } }
    if (selected) reveal(selected);
  }
  async function reveal(fid) {
    try {
      const info = await api(`files/${fid}`);
      for (const c of info.crumbs || []) {
        const nd = nodes.get(c.id);
        if (!nd) continue;
        if (c.id === fid) { markSel(nd.row); nd.row.scrollIntoView({ block: 'center' }); }
        else await nd.toggle(true);
      }
    } catch { /* ignore */ }
  }
  filter.addEventListener('input', debounce(async () => {
    const q = filter.value.trim();
    if (!q) return load();
    const r = await api('files/search', { q });
    clear(tree);
    const files = rootVpath ? r.files.filter(f => f.vpath.startsWith(rootVpath + '/')) : r.files;
    if (!files.length) { tree.appendChild(h('div', { class: 'empty' }, 'No file matches')); return; }
    for (const f of files) {
      const row = h('div', { class: 'tnode' + (f.indexed || f.kind !== 'file' ? '' : ' dim'), title: f.vpath }, icon(fileIconName(f)),
        h('span', { class: 'nm' }, rootVpath ? f.vpath.slice(rootVpath.length + 1) : f.vpath), f.nerr ? h('span', { class: 'badge' }, fmtCompact(f.nerr)) : null);
      row.addEventListener('click', () => { markSel(row); onSelect && onSelect(f.id, f); });
      tree.appendChild(row);
    }
  }, 220));
  load();
  return { reveal };
}

// ====================================================================== views
VIEWS.overview = async (main) => {
  const v = h('div', { class: 'view' });
  main.appendChild(v);
  v.appendChild(loadingLine());
  const o = await api('overview');
  clear(v);
  const c = o.console || {};
  const b = o.bundle;
  const offline = o.device_types.reduce((a, t) => a + t.offline, 0);
  const totalDev = o.device_types.reduce((a, t) => a + t.total, 0);
  const err = (o.levels.error || 0) + (o.levels.fatal || 0);
  append(v, [
    h('div', { class: 'view-head' },
      h('div', null, h('h1', null, c.name || b.name), h('div', { class: 'sub' }, [c.market || c.model, c.os_version ? 'UniFi OS ' + c.os_version : null, c.ip, c.mac].filter(Boolean).join(' · ')),
        h('div', { class: 'sub' }, 'Support file captured ', h('b', { style: { color: 'var(--text-primary)' } }, fmtTs(b.capture_ms) + ' ' + tzShort()),
          ` · logs span ${fmtTs(b.ts_min, { sec: false })} → ${fmtTs(b.ts_max, { sec: false })}` + (b.index_seconds ? ` · indexed in ${fmtDur(+b.index_seconds)}` : '')))),
    h('div', { class: 'tiles' },
      tile('Records indexed', fmtCompact(b.records), `${fmtN(b.files_indexed)} of ${fmtN(b.files_total)} files · ${b.archives} archives`, () => go('logs')),
      tile('Devices', fmtN(totalDev), offline ? `${offline} not connected` : 'all connected', () => go('devices')),
      tile('Errors', fmtCompact(err), `${fmtCompact(o.levels.warn || 0)} warnings`, () => go('logs', null, { levels: '6,7' })),
      o.access ? tile('Door & gate events', fmtCompact(o.access.granted + o.access.denied), `${fmtCompact(o.access.denied)} denied · ${fmtCompact(o.access.pulses)} relay pulses`, () => go('access')) : null,
      tile('Uptime', c.uptime_s ? fmtDur(c.uptime_s) : '—', c.cpu ? `CPU ${c.cpu.temperature} °C · load ${(+c.cpu.currentload || 0).toFixed(2)}` : '')),
  ]);
  // activity chart
  const actCard = h('div', { class: 'card', style: { marginBottom: '14px' } }, h('div', { class: 'card-head' }, h('h2', null, 'Activity across all logs'),
    h('span', { class: 'muted', style: { fontSize: '12px' } }, 'drag to open a time range in Log search')));
  const hg = Histogram({ height: 130, onZoom: (a, z) => { if (a != null) go('logs', null, { from: a, to: z }); } });
  actCard.appendChild(hg.el);
  v.appendChild(actCard);
  S.cleanup.push(() => hg.destroy());
  api('histogram', { buckets: 160 }).then(d => hg.set(d));

  const health = h('div', { class: 'card' }, h('h2', null, 'Health checks'));
  for (const x of o.health) {
    health.appendChild(h('div', { class: 'health-row' }, icon(x.ok ? 'ok' : 'bad', 'sicon'),
      h('div', null, h('div', null, h('b', null, x.area), ' ', h('span', { class: 'muted' }, x.item), ' ',
        h('span', { class: 'status ' + (x.ok ? 'good' : 'bad'), style: { fontSize: '12px' } }, x.ok ? 'OK' : 'Needs attention')),
      h('div', { class: 'muted', style: { fontSize: '12px', overflowWrap: 'anywhere' } }, x.detail))));
  }

  const apps = h('div', { class: 'card' }, h('h2', null, 'System'),
    h('dl', { class: 'kv' },
      h('dt', null, 'Model'), h('dd', null, [c.market, c.model].filter(Boolean).join(' — ') || '—'),
      h('dt', null, 'Firmware'), h('dd', { class: 'mono' }, c.firmware || '—'),
      h('dt', null, 'OS'), h('dd', null, [c.os_version && 'UniFi OS ' + c.os_version, c.release_channel, c.debian].filter(Boolean).join(' · ')),
      h('dt', null, 'Hardware'), h('dd', null, [c.cpu_model, c.ram ? fmtBytes(+c.ram) + ' RAM' : null, c.hwrev && 'rev ' + c.hwrev, c.mfg_week && 'made week ' + c.mfg_week].filter(Boolean).join(' · ')),
      h('dt', null, 'Timezone'), h('dd', null, c.timezone || '—'),
      h('dt', null, 'Applications'), h('dd', null, (c.apps || []).map(a => h('div', null, h('b', null, a.name), ' ', a.version || '', ' ', h('span', { class: 'muted' }, a.state + (a.releaseChannel ? ' · ' + a.releaseChannel : ''))))),
      h('dt', null, 'Bundle'), h('dd', { class: 'mono', style: { fontSize: '11.5px' } }, b.source)));

  const types = h('div', { class: 'card' }, h('h2', null, 'Devices by type'),
    h('table', { class: 'tbl' }, h('thead', null, h('tr', null, h('th', null, 'Type'), h('th', { class: 'r' }, 'Total'), h('th', { class: 'r' }, 'Connected'), h('th', { class: 'r' }, 'Not connected'))),
      h('tbody', null, o.device_types.map(t => h('tr', { class: 'click', onclick: () => go('devices', null, { type: t.type }) },
        h('td', null, h('span', { class: 'name-cell' }, icon(t.type), t.label)), h('td', { class: 'r num' }, t.total), h('td', { class: 'r num' }, t.online || '—'),
        h('td', { class: 'r num' }, t.offline ? h('span', { class: 'status bad' }, h('span', { class: 'dot' }), t.offline) : '—'))))));

  const maxErr = Math.max(1, ...o.top_sources.map(s => s.errors));
  const tops = h('div', { class: 'card' }, h('h2', null, 'Where the errors are'),
    h('table', { class: 'tbl' }, h('thead', null, h('tr', null, h('th', null, 'Source'), h('th', null, 'Errors'), h('th', { class: 'r' }, 'Warnings'))),
      h('tbody', null, o.top_sources.map(s => h('tr', { class: 'click', title: s.label, onclick: () => go('logs', null, { srcs: s.id, levels: '6,7' }) },
        h('td', { style: { maxWidth: '320px', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } }, h('span', { class: 'app-tag' }, appLabel(s.app)), ' ', s.label),
        h('td', { style: { width: '40%' } }, h('div', { class: 'bar-cell' }, h('div', { class: 'bar-track' }, h('div', { class: 'inline-bar', style: { width: (100 * s.errors / maxErr) + '%' } })), h('span', { class: 'num' }, fmtCompact(s.errors)))),
        h('td', { class: 'r num' }, fmtCompact(s.warnings)))))));

  const reb = h('div', { class: 'card' }, h('h2', null, 'Reboots & upgrades'),
    o.reboots.length ? h('table', { class: 'tbl' }, h('tbody', null, o.reboots.slice().reverse().map(r => h('tr', null,
      h('td', { class: 'num nowrap' }, r.ts ? fmtTs(r.ts, { sec: false }) : '—'), h('td', null, h('span', { class: 'app-tag' }, r.kind)), h('td', { class: 'muted', style: { fontSize: '12px' } }, r.text))))) : h('div', { class: 'muted' }, 'No reboot history in this bundle.'));
  append(v, [h('div', { class: 'grid g2' }, health, apps), h('div', { class: 'grid g2', style: { marginTop: '14px' } }, tops, types), h('div', { class: 'grid', style: { marginTop: '14px' } }, reb)]);
  if (b.catalog_errors && b.catalog_errors.length) {
    v.appendChild(h('div', { class: 'card', style: { marginTop: '14px' } }, h('h2', null, 'Files that could not be read'), h('div', { class: 'logtail' }, b.catalog_errors.join('\n'))));
  }
};

VIEWS.devices = async (main, r) => {
  const v = h('div', { class: 'view' });
  main.appendChild(v);
  const { devices } = await api('devices');
  const st = { q: r.params.q || '', type: r.params.type || '', sort: r.params.sort || 'type', dir: r.params.dir || 'asc' };
  const qIn = h('input', { type: 'search', placeholder: 'Filter by name, MAC, IP, model…', value: st.q, style: { width: '300px' } });
  const typeChips = h('div', { class: 'row', style: { gap: '4px' } });
  const tableHost = h('div', { class: 'card', style: { padding: 0, overflow: 'auto' } });
  append(v, [h('div', { class: 'view-head' }, h('div', null, h('h1', null, 'Devices'), h('div', { class: 'sub' }, `${devices.length} devices found in the bundle — from Protect, Access, UniFi OS discovery and per-device support files`))),
    h('div', { class: 'row', style: { marginBottom: '12px' } }, qIn, typeChips), tableHost]);
  const types = [...new Set(devices.map(d => d.type))];
  const typeOrder = ['console', 'gateway', 'switch', 'access-point', 'camera', 'doorbell', 'intercom', 'access-reader', 'access-hub', 'speaker', 'chime', 'light', 'sensor', 'viewer', 'bridge', 'lock', 'third-party-camera', 'other'];
  const cols = [
    ['name', 'Name'], ['model', 'Model'], ['mac', 'MAC / IP'], ['firmware', 'Firmware'], ['state', 'State'],
    ['mentions', 'Log records', 'r'], ['errors', 'Errors', 'r'], ['last_error_ts', 'Last error'],
  ];
  function draw() {
    setHashQuiet(hashFor('devices', null, { q: st.q, type: st.type, sort: st.sort !== 'type' ? st.sort : '', dir: st.dir !== 'asc' ? st.dir : '' }));
    clear(typeChips);
    typeChips.appendChild(h('span', { class: 'chip' + (!st.type ? ' on' : ''), onclick: () => { st.type = ''; draw(); } }, 'All'));
    for (const t of types.sort((a, b) => typeOrder.indexOf(a) - typeOrder.indexOf(b))) {
      const d0 = devices.find(d => d.type === t);
      typeChips.appendChild(h('span', { class: 'chip' + (st.type === t ? ' on' : ''), onclick: () => { st.type = st.type === t ? '' : t; draw(); } },
        icon(t), d0.type_label, h('span', { class: 'faint' }, devices.filter(d => d.type === t).length)));
    }
    const q = st.q.toLowerCase();
    let rows = devices.filter(d => (!st.type || d.type === st.type) &&
      (!q || [d.name, d.mac, d.ip, d.model, d.firmware, d.door, d.type_label].filter(Boolean).join(' ').toLowerCase().includes(q.replace(/[:-]/g, '')) ||
        [d.name, d.ip, d.model].filter(Boolean).join(' ').toLowerCase().includes(q)));
    const key = st.sort;
    rows.sort((a, b) => {
      let x = a[key], y = b[key];
      if (key === 'type') { x = typeOrder.indexOf(a.type) * 1000 + a.id; y = typeOrder.indexOf(b.type) * 1000 + b.id; }
      if (x == null) return 1; if (y == null) return -1;
      const c = typeof x === 'number' ? x - y : String(x).localeCompare(String(y), undefined, { numeric: true });
      return st.dir === 'asc' ? c : -c;
    });
    clear(tableHost);
    const maxM = Math.max(1, ...rows.map(d => d.mentions));
    tableHost.appendChild(h('table', { class: 'tbl' },
      h('thead', null, h('tr', null, cols.map(([k, l, a]) => h('th', { class: 'sortable ' + (a || ''), onclick: () => { if (st.sort === k) st.dir = st.dir === 'asc' ? 'desc' : 'asc'; else { st.sort = k; st.dir = (k === 'mentions' || k === 'errors' || k === 'last_error_ts') ? 'desc' : 'asc'; } draw(); } },
        l, st.sort === k ? (st.dir === 'asc' ? ' ▲' : ' ▼') : '')))),
      h('tbody', null, rows.map(d => h('tr', { class: 'click', onclick: () => go('device', d.id) },
        h('td', { class: 'nowrap' }, h('div', { class: 'name-cell' }, icon(d.type), h('div', null, h('div', { style: { fontWeight: 600 } }, d.name),
          h('div', { class: 'faint', style: { fontSize: '11px' } }, d.type_label + (d.door ? ' · ' + d.door : '') + (d.has_archive ? ' · support file included' : ''))))),
        h('td', { class: 'nowrap' }, d.model || '—'),
        h('td', { class: 'mono nowrap', style: { fontSize: '12px' } }, h('div', null, d.mac), h('div', { class: 'muted' }, d.ip || '—')),
        h('td', { class: 'mono nowrap', title: d.firmware || '', style: { fontSize: '11.5px', maxWidth: '150px', overflow: 'hidden', textOverflow: 'ellipsis' } }, d.firmware || '—'),
        h('td', null, d.state ? statusBadge(d.state) : h('span', { class: 'faint', title: 'Seen only in discovery logs' }, 'discovered')),
        h('td', { class: 'r num' }, fmtCompact(d.mentions)),
        h('td', { class: 'r num' }, d.errors ? h('span', { style: { color: 'var(--critical-ink)' } }, fmtCompact(d.errors)) : '—'),
        h('td', { class: 'num nowrap muted' }, d.last_error_ts ? fmtTs(d.last_error_ts, { sec: false }) : '—'))))));
    if (!rows.length) tableHost.appendChild(emptyState('No device matches'));
  }
  qIn.addEventListener('input', debounce(() => { st.q = qIn.value.trim(); draw(); }, 120));
  draw();
};

VIEWS.device = async (main, r) => {
  const v = h('div', { class: 'view flow' });
  main.appendChild(v);
  const d = await api(`devices/${r.arg}`);
  const tab = r.params.tab || 'timeline';
  const pf = d.facets.protect || {}, af = d.facets.access || {};
  const facts = [
    ['MAC', d.mac + (d.extra_macs.length ? ' (+' + d.extra_macs.join(', ') + ')' : '')], ['IP', d.ip], ['Model', d.model], ['Firmware', d.firmware],
    d.door ? ['Door', d.door] : null, d.uptime ? ['Uptime', fmtDur(d.uptime / 1000)] : null,
    d.last_seen ? ['Last seen', fmtTs(d.last_seen)] : null, d.last_disconnect ? ['Last disconnect', fmtTs(d.last_disconnect)] : null,
    ['In logs', `${fmtN(d.mentions)} records · ${fmtN(d.errors)} errors · ${fmtN(d.warnings)} warnings`],
    d.first_ts ? ['Seen in logs', `${fmtTs(d.first_ts, { sec: false })} → ${fmtTs(d.last_ts, { sec: false })}`] : null,
  ].filter(Boolean);
  const head = h('div', { class: 'dev-head' },
    h('div', { class: 'dev-icon' }, icon(d.type)),
    h('div', { style: { minWidth: '260px' } }, h('div', { class: 'row' }, h('h1', null, d.name), d.state ? statusBadge(d.state) : null,
      h('a', { class: 'btn small', href: hashFor('incident', null, { device: d.id }), title: 'Look at everything around a moment, focused on this device' }, icon('incident'), 'Investigate a moment')),
      h('div', { class: 'muted' }, [d.type_label, d.model, ...(d.sources || []).map(s => 'from ' + s)].filter(Boolean).join(' · '))),
    h('div', { class: 'facts' }, facts.map(([k, val]) => h('div', { class: 'fact' }, h('div', { class: 'fk' }, k), h('div', { class: 'fv' + (/^(MAC|IP|Firmware)$/.test(k) ? ' mono' : '') }, val || '—')))));
  const tabs = h('div', { class: 'tabs' });
  const body = h('div', { style: { flex: '1', minHeight: '0', display: 'flex', flexDirection: 'column' } });
  append(v, [head, tabs, body]);
  let hasAccess = false;
  try { hasAccess = (await accessInfo()).devices.some(x => x.id === d.id); } catch { /* no access data */ }
  const TABS = [['timeline', 'Timeline'], hasAccess ? ['access', 'Door & gate events'] : null, d.archive ? ['support', 'Support file'] : null, ['errors', 'Error patterns'], ['properties', 'Properties']].filter(Boolean);
  let current = null;
  function show(t) {
    if (current && current.destroy) current.destroy();
    clear(tabs);
    for (const [k, l] of TABS) tabs.appendChild(h('button', { type: 'button', class: t === k ? 'on' : '', onclick: () => show(k) }, l));
    clear(body);
    if (t !== 'timeline') setHashQuiet(hashFor('device', d.id, { tab: t }));
    if (t === 'timeline') {
      const p = { ...r.params }; delete p.tab;
      current = LogExplorer(body, { state: p, fixedDevice: d.id, onState: s => setHashQuiet(hashFor('device', d.id, cleanState(s, true))) });
    } else if (t === 'access') {
      current = AccessExplorer(body, { state: {}, fixedDevice: d.id });
    } else if (t === 'support') {
      const files = h('div', { class: 'files' });
      body.appendChild(files);
      let viewer = null;
      const viewerHost = h('div', { style: { display: 'flex', flexDirection: 'column', minHeight: '0' } });
      FileTree(files, { rootId: d.archive.id, onSelect: (id, n) => { if (viewer) viewer.destroy(); clear(viewerHost); viewer = FileViewer(viewerHost, id); } });
      files.appendChild(viewerHost);
      const s = d.archive_stats;
      viewerHost.appendChild(h('div', { class: 'card' }, h('h2', null, d.archive.name), h('div', { class: 'muted', style: { margin: '6px 0 12px' } }, 'The support file this device produced, shipped inside the console bundle. Pick a file on the left.'),
        h('div', { class: 'tiles' }, tile('Files', fmtN(s.files)), tile('Records', fmtCompact(s.records)), tile('Errors', fmtCompact(s.errors)), tile('Warnings', fmtCompact(s.warnings)))));
      current = { destroy() { if (viewer) viewer.destroy(); } };
    } else if (t === 'errors') {
      const host = h('div', { style: { overflow: 'auto' } });
      body.appendChild(host);
      current = SignatureTable(host, { device: d.id });
    } else {
      const wrap = h('div', { style: { overflow: 'auto', paddingBottom: '30px' } });
      body.appendChild(wrap);
      wrap.appendChild(h('div', { class: 'card', style: { marginBottom: '12px' } }, h('h2', null, 'How this device is recognised in logs'),
        h('div', { class: 'muted', style: { margin: '4px 0 10px' } }, 'Log lines containing any of these are attributed to the device (choose which kinds on the Timeline tab).'),
        h('div', { class: 'terms' }, d.terms.map(t => h('span', { class: 'term' }, h('span', { class: 'k' }, t.kind), t.label)))));
      if (d.related.length) {
        wrap.appendChild(h('div', { class: 'card', style: { marginBottom: '12px' } }, h('h2', null, 'Related devices'),
          h('div', { class: 'row' }, d.related.map(x => h('a', { class: 'chip', href: hashFor('device', x.id) }, icon(x.type), x.name, h('span', { class: 'faint' }, x.why))))));
      }
      const labels = { protect: 'Protect', access: 'Access', discovery: 'UniFi OS discovery', 'unifi-os': 'UniFi OS', system: 'System identity' };
      for (const [k, val] of Object.entries(d.facets)) {
        wrap.appendChild(h('div', { class: 'card', style: { marginBottom: '12px' } }, h('h2', null, labels[k] || k), h('div', { class: 'json', style: { marginTop: '8px' } }, jsonTree(val))));
      }
      current = null;
    }
  }
  show(TABS.some(x => x[0] === tab) ? tab : 'timeline');
  S.cleanup.push(() => current && current.destroy && current.destroy());
};

function cleanState(s, dropDevice) {
  const o = {};
  for (const [k, v] of Object.entries(s)) {
    if (k.startsWith('_')) continue;
    if (dropDevice && k === 'device') continue;
    if (k === 'dterms' && v === 'mac,id,ip') continue;
    if (k === 'dself' && v === '1') continue;
    if (k === 'order' && v === 'desc') continue;
    if (v !== '' && v != null) o[k] = v;
  }
  return o;
}

VIEWS.logs = async (main, r) => {
  const v = h('div', { class: 'view flow' });
  main.appendChild(v);
  await getSources();
  v.appendChild(h('div', { class: 'view-head', style: { marginBottom: '10px' } }, h('div', null, h('h1', null, 'Log search'),
    h('div', { class: 'sub' }, `${fmtCompact(+S.meta.meta.records)} records from every log in the bundle, device support files included, merged on one timeline`))));
  const lx = LogExplorer(v, { state: r.params, onState: s => setHashQuiet(hashFor('logs', null, cleanState(s))) });
  S.cleanup.push(() => lx.destroy());
  if (!r.params.q) lx.focus();
};

function SignatureTable(host, { device = null } = {}) {
  const st = { level: '6', apps: '', q: '', explicit: '', sort: 'n' };
  const controls = h('div', { class: 'row', style: { marginBottom: '10px' } });
  const tbl = h('div', { class: 'card', style: { padding: 0, overflow: 'auto' } });
  append(host, [controls, tbl]);
  const qIn = h('input', { type: 'search', placeholder: 'Filter messages…', style: { width: '260px' } });
  qIn.addEventListener('input', debounce(() => { st.q = qIn.value.trim(); load(); }, 250));
  const d1 = Math.floor((S.meta.ts_max || Date.now()) / 86400000), d0 = d1 - 29;
  function drawControls() {
    clear(controls);
    const lv = h('div', { class: 'seg' }, [['6', 'Errors'], ['5', 'Errors + warnings']].map(([k, l]) => h('button', { type: 'button', class: st.level === k ? 'on' : '', onclick: () => { st.level = k; load(); } }, l)));
    const appSeg = h('div', { class: 'seg' }, [['', 'All'], ['system,core,ulp,uid,access,protect', 'Console only'], ['device', 'Device files only']].map(([k, l]) => h('button', { type: 'button', class: st.apps === k ? 'on' : '', onclick: () => { st.apps = k; load(); } }, l)));
    const srt = h('div', { class: 'seg' }, [['n', 'Most frequent'], ['last', 'Most recent']].map(([k, l]) => h('button', { type: 'button', class: st.sort === k ? 'on' : '', onclick: () => { st.sort = k; load(); } }, l)));
    const ex = h('label', { class: 'check', title: 'Hide records whose level was guessed from keywords' }, h('input', { type: 'checkbox', checked: st.explicit === '1', onchange: e => { st.explicit = e.target.checked ? '1' : ''; load(); } }), 'Written levels only');
    append(controls, [lv, device ? null : appSeg, srt, ex, qIn]);
  }
  async function load() {
    drawControls();
    clear(tbl); tbl.appendChild(loadingLine());
    const res = await api('signatures', { level: st.level, apps: st.apps, q: st.q, explicit: st.explicit, sort: st.sort, device: device || '', limit: 400 }, 'sig' + (device || ''));
    clear(tbl);
    if (!res.rows.length) { tbl.appendChild(emptyState('No error patterns', 'Nothing matches these filters.')); return; }
    tbl.appendChild(h('table', { class: 'tbl' },
      h('thead', null, h('tr', null, h('th', { class: 'r' }, 'Count'), h('th', null, 'Level'), h('th', { style: { width: '100%' } }, 'Message pattern · source'), h('th', null, 'Last 30 days'), h('th', null, 'Seen'))),
      h('tbody', null, res.rows.map(s => {
        const words = s.template.replace(/<[a-z]+>/g, ' ').match(/[A-Za-z_][A-Za-z0-9_]{3,}/g) || [];
        const uniq = [...new Set(words)].sort((a, b) => b.length - a.length).slice(0, 4);
        const tr = h('tr', { class: 'click', title: 'Open matching records in Log search' },
          h('td', { class: 'r num' }, fmtN(s.n)), h('td', null, levelBadge(s.level, s.inferred ? FLAG_INFERRED : 0)),
          h('td', { style: { minWidth: '360px' } }, h('div', { class: 'mono sig-tmpl' }, s.template),
            h('div', { class: 'muted', style: { fontSize: '11.5px', marginTop: '3px' }, title: s.source }, h('span', { class: 'app-tag' }, appLabel(s.app)), ' ', s.source)),
          h('td', null, sparkline(s.days, d0, d1)),
          h('td', { class: 'num nowrap', style: { fontSize: '12px' }, title: `first ${fmtTs(s.first_ts)} · last ${fmtTs(s.last_ts)} ${tzShort()}` },
            h('div', null, fmtTs(s.last_ts, { sec: false }).slice(5)), h('div', { class: 'faint' }, 'since ' + fmtTs(s.first_ts, { sec: false }).slice(5, 10))));
        tr.addEventListener('click', () => {
          const params = { q: uniq.join(' '), srcs: s.src, levels: s.level >= 6 ? '6,7' : '5' };
          if (device) go('device', device, { ...params, tab: 'timeline' }); else go('logs', null, params);
        });
        return tr;
      }))));
  }
  load();
  return { destroy() {} };
}

VIEWS.insights = async (main) => {
  const v = h('div', { class: 'view' });
  main.appendChild(v);
  append(v, [h('div', { class: 'view-head' }, h('div', null, h('h1', null, 'Insights'),
    h('div', { class: 'sub' }, 'Recurring errors grouped by message pattern (numbers, MACs, IPs and IDs folded together), and every crash or panic dump found in the bundle.')))]);
  const sigHost = h('div', { class: 'card', style: { marginBottom: '14px' } }, h('h2', { style: { marginBottom: '10px' } }, 'Error patterns'));
  v.appendChild(sigHost);
  SignatureTable(sigHost);
  const crash = h('div', { class: 'card' }, h('h2', { style: { marginBottom: '10px' } }, 'Crash, panic & stack dumps'));
  v.appendChild(crash);
  const { files } = await api('crashes');
  const groups = new Map();
  for (const f of files) {
    const k = f.device_id ? (deviceById(f.device_id) || {}).name || 'device' : appLabel(f.app);
    if (!groups.has(k)) groups.set(k, []);
    groups.get(k).push(f);
  }
  if (!files.length) crash.appendChild(h('div', { class: 'muted' }, 'None found.'));
  for (const [k, fs] of groups) {
    const det = h('details', { style: { marginBottom: '6px' } }, h('summary', { style: { cursor: 'pointer' } }, h('b', null, k), h('span', { class: 'muted' }, ` — ${fs.length} file${fs.length > 1 ? 's' : ''}`)),
      h('table', { class: 'tbl', style: { marginTop: '6px' } }, h('tbody', null, fs.map(f => h('tr', { class: 'click', onclick: () => go('files', f.id) },
        h('td', { class: 'mono', style: { fontSize: '12px', overflowWrap: 'anywhere' } }, f.vpath), h('td', { class: 'r num muted' }, fmtBytes(f.size)))))));
    crash.appendChild(det);
  }
};

VIEWS.files = async (main, r) => {
  const v = h('div', { class: 'view full' });
  main.appendChild(v);
  v.appendChild(h('div', { class: 'view-head', style: { marginBottom: '10px' } }, h('div', null, h('h1', null, 'Files'),
    h('div', { class: 'sub' }, 'Everything in the bundle — archives are opened in place, compressed files are shown decompressed. Dimmed files are not indexed (binary, duplicates, snapshots).'))));
  const files = h('div', { class: 'files' });
  v.appendChild(files);
  const viewerHost = h('div', { style: { display: 'flex', flexDirection: 'column', minHeight: '0' } });
  let viewer = null;
  const open = (id, line) => {
    if (viewer) viewer.destroy();
    clear(viewerHost);
    viewer = FileViewer(viewerHost, id, { line });
  };
  const fid = r.arg ? +r.arg : null;
  FileTree(files, { onSelect: id => { setHashQuiet(hashFor('files', id)); open(id); }, selected: fid });
  files.appendChild(viewerHost);
  if (fid) open(fid, r.params.line ? +r.params.line : null);
  else viewerHost.appendChild(h('div', { class: 'card' }, emptyState('Pick a file', 'Browse the tree on the left or type part of a name to find a file.')));
  S.cleanup.push(() => viewer && viewer.destroy());
};

VIEWS.bundles = async (main) => {
  const v = h('div', { class: 'view' });
  main.appendChild(v);
  let poll = null;
  S.cleanup.push(() => clearInterval(poll));
  async function draw() {
    const data = await api('bundles');
    clear(v);
    append(v, [h('div', { class: 'view-head' }, h('div', null, h('h1', null, 'Bundles'), h('div', { class: 'sub' }, 'Indexed support files. Indexes are kept in ' + data.cache_root)))]);
    const ix = data.indexing || {};
    if (ix.running || ix.phase === 'failed') {
      const card = h('div', { class: 'card', style: { marginBottom: '14px' } }, h('h2', null, ix.running ? 'Indexing…' : 'Indexing failed'),
        h('div', { class: 'muted mono', style: { margin: '6px 0' } }, ix.path || ''),
        ix.running ? h('div', null, h('div', { class: 'row', style: { marginBottom: '6px' } }, h('b', null, ix.phase), h('span', { class: 'muted num' }, ix.percent != null ? ix.percent + '%' : ''), ix.records ? h('span', { class: 'muted num' }, fmtN(ix.records) + ' records') : null),
          h('div', { class: 'progress' }, h('div', { style: { width: (ix.phase === 'indexing' ? ix.percent || 0 : ix.phase === 'cataloguing files' || ix.phase === 'starting' ? 2 : 100) + '%' } }))) : h('div', { class: 'err-box' }, ix.error || 'unknown error'),
        h('div', { class: 'logtail', style: { marginTop: '10px' } }, (ix.log || []).slice(-14).join('\n')));
      v.appendChild(card);
    }
    const list = h('div', { class: 'card', style: { marginBottom: '14px', padding: 0 } });
    if (!data.bundles.length) list.appendChild(emptyState('No bundle indexed yet', 'Open one below.'));
    else {
      list.appendChild(h('table', { class: 'tbl' }, h('thead', null, h('tr', null, h('th', null, 'Bundle'), h('th', null, 'Captured'), h('th', { class: 'r' }, 'Records'), h('th', { class: 'r' }, 'Index size'), h('th', null, 'Indexed'), h('th', null, ''))),
        h('tbody', null, data.bundles.map(b => h('tr', null,
          h('td', null, h('div', null, h('b', null, b.name), b.key === data.current ? h('span', { class: 'chip on', style: { marginLeft: '8px' } }, 'open') : null, b.stale ? h('span', { class: 'chip', style: { marginLeft: '8px' }, title: 'Built by an older version — re-index' }, 'outdated') : null),
            h('div', { class: 'faint mono', style: { fontSize: '11px' } }, b.source + (b.source_exists ? '' : '  (source no longer on disk)'))),
          h('td', { class: 'num nowrap' }, b.capture_ms ? fmtTs(b.capture_ms, { sec: false }) : '—'),
          h('td', { class: 'r num' }, fmtCompact(b.records)), h('td', { class: 'r num' }, fmtBytes(b.size_mb * 1e6)),
          h('td', { class: 'num nowrap muted' }, b.indexed_at_str),
          h('td', { class: 'r nowrap' },
            b.key !== data.current && !b.stale ? h('button', { class: 'btn small', type: 'button', onclick: async () => { await apiPost('bundles/select', { key: b.key }); await loadMeta(); go('overview'); } }, 'Open') : null, ' ',
            b.source_exists ? h('button', { class: 'btn ghost small', type: 'button', title: 'Rebuild the index from the source', onclick: async () => { try { await apiPost('bundles/open', { path: b.source, force: true }); draw(); startPoll(); } catch (e) { toast(e.message); } } }, 'Re-index') : null, ' ',
            removeButton(b, data.current)))))));
    }
    v.appendChild(list);
    const pathIn = h('input', { type: 'text', placeholder: '/path/to/support-XXXX-…  (extracted folder or .tgz)', style: { flex: '1' }, list: 'usx-suggest' });
    const dl = h('datalist', { id: 'usx-suggest' }, data.suggest.map(s => h('option', { value: s.path })));
    const openCard = h('div', { class: 'card' }, h('h2', null, 'Open a support bundle'),
      h('div', { class: 'muted', style: { margin: '4px 0 10px' } }, 'An extracted support folder or the downloaded support-XXXX-….tgz. The first open builds a search index (a few minutes for a large bundle); afterwards it opens instantly.'),
      h('div', { class: 'row' }, pathIn, dl, h('button', { class: 'btn primary', type: 'button', disabled: !!ix.running, onclick: async () => {
        try { const res = await apiPost('bundles/open', { path: pathIn.value }); if (res.switched) { await loadMeta(); go('overview'); } else { draw(); startPoll(); } } catch (e) { toast(e.message); }
      } }, 'Open')),
      (() => {
        const input = h('input', { type: 'file', accept: '.tgz,.gz,.tar,.zip', style: { display: 'none' } });
        const zone = h('div', { class: 'dropzone' }, 'Drop a support file here, or ', h('a', { href: '#', onclick: e => { e.preventDefault(); input.click(); } }, 'choose one'),
          h('div', { class: 'faint', style: { fontSize: '11.5px', marginTop: '4px' } }, 'It is copied into the index cache (handy with Docker); removing the index removes the copy.'), input);
        const start = f => { if (!f) return; zone.appendChild(uploadBundle(f, res => { if (res.switched) { loadMeta().then(() => go('overview')); } else { draw(); startPoll(); } })); };
        input.onchange = () => start(input.files[0]);
        zone.addEventListener('dragover', e => { e.preventDefault(); zone.classList.add('over'); });
        zone.addEventListener('dragleave', () => zone.classList.remove('over'));
        zone.addEventListener('drop', e => { e.preventDefault(); zone.classList.remove('over'); start(e.dataTransfer.files[0]); });
        return zone;
      })(),
      data.suggest.length ? h('div', { style: { marginTop: '12px' } }, h('h3', { style: { marginBottom: '6px' } }, 'Found on this computer'),
        h('table', { class: 'tbl' }, h('tbody', null, data.suggest.map(s => h('tr', { class: 'click', onclick: () => { pathIn.value = s.path; pathIn.focus(); } },
          h('td', { class: 'mono', style: { fontSize: '12px' } }, s.name), h('td', { class: 'muted' }, s.dir ? 'folder' : fmtBytes(s.size_mb * 1e6)),
          h('td', { class: 'num muted nowrap' }, new Date(s.mtime * 1000).toLocaleString())))))) : null);
    v.appendChild(openCard);
    return ix;
  }
  function removeButton(b, current) {
    let armed = false;
    const btn = h('button', { class: 'btn ghost small', type: 'button', title: `Delete the ${fmtBytes(b.size_mb * 1e6)} cached index. The support file itself is not touched.` }, 'Remove index');
    btn.onclick = async () => {
      if (!armed) { armed = true; btn.textContent = 'Click again to remove'; btn.style.color = 'var(--critical-ink)'; setTimeout(() => { armed = false; btn.textContent = 'Remove index'; btn.style.color = ''; }, 4000); return; }
      try {
        await apiPost('bundles/remove', { key: b.key });
        toast('Index removed');
        if (b.key === current) await loadMeta();
        draw();
      } catch (e) { toast(e.message); }
    };
    return btn;
  }
  function startPoll() {
    clearInterval(poll);
    poll = setInterval(async () => {
      const ix = await api('indexing');
      if (!ix.running) {
        clearInterval(poll);
        if (ix.phase === 'done') { await loadMeta(); toast('Bundle indexed'); go('overview'); return; }
      }
      draw();
    }, 1500);
  }
  const ix = await draw();
  if (ix.running) startPoll();
};

// ====================================================================== doors & gates
const ACCESS_CHIPS = [['granted', 'Granted'], ['denied', 'Denied'], ['output', 'Relays'], ['input', 'Sensors & buttons'],
  ['unlock', 'Unlock commands'], ['lock', 'Lock state'], ['call', 'Intercom calls'], ['automation', 'Automations']];
const AT_WINDOWS = [[60000, '± 1 min'], [300000, '± 5 min'], [900000, '± 15 min'], [3600000, '± 1 hour'], [6 * 3600000, '± 6 hours'], [43200000, '± 12 hours']];
let ACCESS_INFO = null;
async function accessInfo() { if (!ACCESS_INFO) ACCESS_INFO = await api('access/info'); return ACCESS_INFO; }

function evBadge(e) {
  const map = {
    access: e.result === 'granted' ? ['granted', 'Granted', 'ev-granted'] : ['denied', 'Denied', 'ev-denied'],
    output: ['relay', e.cause_id ? 'Relay' : 'Relay · no cause', e.cause_id ? 'ev-io' : 'ev-warn'],
    input: ['sensor', e.method === 'emergency' ? 'Emergency' : e.method === 'button' ? 'Button' : 'Sensor', e.method === 'emergency' && e.result === 'ACTIVE' ? 'ev-denied' : 'ev-io'],
    unlock: ['key', 'Unlock cmd', 'ev-io'],
    lock: ['lockev', e.result === 'unlocked' ? 'Unlocked' : e.result === 'locked' ? 'Locked' : 'Lock', 'ev-io'],
    call: ['phone', 'Call · ' + e.result, e.result === 'answered' ? 'ev-granted' : e.result === 'missed' || e.result === 'rejected' ? 'ev-warn' : 'ev-io'],
    automation: ['auto', e.result === 'failed' ? 'Automation failed' : 'Automation', e.result === 'failed' ? 'ev-denied' : (e.method === 'unlock' ? 'ev-granted' : 'ev-io')],
  }[e.kind] || ['other', e.kind, 'ev-io'];
  return h('span', { class: 'ev-badge ' + map[2] }, icon(map[0], 'evi'), map[1]);
}
function devLink(d) { return d ? h('a', { href: hashFor('device', d.id), onclick: ev => ev.stopPropagation() }, d.name) : null; }
function evDuration(e) { const ms = e.extra && e.extra.duration_ms; return ms != null ? `${(ms / 1000).toFixed(ms < 10000 ? 1 : 0)} s` : null; }
function evMain(e) {
  switch (e.kind) {
    case 'access':
      if (e.person) return personName(e);
      if (e.credential) return `${e.method_label || e.method} ${e.credential}`;
      if (['REX', 'REMOTE_THROUGH_UAH', 'REMOTE', 'BUTTON', 'EMERGENCY'].includes(e.method)) return e.method_label || e.method;
      return e.method_label ? `${e.method_label} · no person` : 'Unknown person';
    case 'output': return [e.channel, evDuration(e) ? `pulsed ${evDuration(e)}` : 'on'].join(' · ');
    case 'input': return `${e.channel} ${e.result}`;
    case 'unlock': return 'Unlock command sent';
    case 'lock': return `Door ${e.result}` + (e.detail ? ` (${e.detail})` : '');
    case 'call': return [e.device ? e.device.name : 'Intercom', 'rang', e.person || 'residents'].join(' ');
    case 'automation': return e.person || 'Automation';
    default: return e.kind;
  }
}
function evSub(e) {
  const parts = [];
  if (e.kind === 'access') {
    if (e.person || e.credential) parts.push(`${e.method_label || e.method || ''}${e.credential && e.person ? ' ' + e.credential : ''}`);
    if (e.user_type === 'visitor') parts.push('visitor');
    if (e.door) parts.push(e.door);
    if (e.device) parts.push(['via ', devLink(e.device)]);
    if (e.result === 'denied' && e.detail) parts.push(h('b', { class: 'deny-reason' }, e.detail));
    else if (e.extra && e.extra.policy) parts.push('policy: ' + e.extra.policy);
  } else if (e.kind === 'call') {
    if (e.detail) parts.push(e.detail);
    if (e.extra && e.extra.answered_on) parts.push('on ' + e.extra.answered_on);
  } else if (e.kind === 'automation') {
    if (e.detail) parts.push('→ ' + e.detail);
    const tr = e.extra && e.extra.trigger_seen;
    if (tr && tr.events) parts.push('trigger: ' + tr.events.filter(x => !/^(smart_detection|recognition)$/.test(x)).slice(0, 4).join(', '));
    if (e.device) parts.push(['camera ', devLink(e.device)]);
  } else {
    if (e.door) parts.push(e.door);
    if (e.device && e.kind !== 'unlock') parts.push(devLink(e.device));
    if (e.kind === 'unlock' && e.detail) parts.push(e.detail);
  }
  const out = h('div', { class: 'ev-sub' });
  parts.forEach((p, i) => { if (i) out.appendChild(document.createTextNode(' · ')); append(out, [p]); });
  return out;
}
function effectLine(x, base) {
  const dt = (x.ts - base) / 1000;
  return h('div', { class: 'ev-eff' }, h('span', { class: 'faint num' }, (dt >= 0 ? '+' : '') + dt.toFixed(1) + ' s'), ' ', evBadge(x), ' ', evMain(x),
    x.door && x.kind !== 'access' ? h('span', { class: 'faint' }, ' · ' + x.door) : null,
    x.kind === 'access' && x.door ? h('span', { class: 'faint' }, ' · ' + x.door) : null);
}

// Raw log for an event: its own source lines (with more context on demand) or every raw record of its chain.
let RAW_PREFS = (() => { try { return JSON.parse(localStorage.getItem('usx.raw') || '{}'); } catch { return {}; } })();
function saveRawPrefs() { try { localStorage.setItem('usx.raw', JSON.stringify(RAW_PREFS)); } catch { /* ignore */ } }
function RawLogPanel(e) {
  const src = e.source || {};
  let mode = RAW_PREFS.mode === 'chain' && (e.raw_chain || []).length > 1 ? 'chain' : 'source';
  let wrap = RAW_PREFS.wrap !== false;
  let first = src.first_line || 1, lines = (src.lines || []).slice();
  const body = h('div', { class: 'raw-body' });
  const seg = h('div', { class: 'seg' });
  const wrapChk = h('label', { class: 'check' }, h('input', { type: 'checkbox', checked: wrap, onchange: ev => { wrap = ev.target.checked; RAW_PREFS.wrap = wrap; saveRawPrefs(); draw(); } }), 'Wrap');
  const copyBtn = h('button', { class: 'btn ghost small', type: 'button', title: 'Copy what this panel shows' }, 'Copy');
  const pathEl = h('span', { class: 'ctx-path', style: { flex: '1', minWidth: '0', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } });
  const panel = h('div', { class: 'raw-panel', style: RAW_PREFS.height ? { height: RAW_PREFS.height + 'px' } : null },
    h('div', { class: 'raw-tools' }, h('b', { style: { fontSize: '12px' } }, 'Raw log'), seg, pathEl, wrapChk, copyBtn), body);
  new ResizeObserver(() => { if (panel.offsetHeight > 60 && panel.isConnected) { RAW_PREFS.height = panel.offsetHeight; saveRawPrefs(); } }).observe(panel);
  async function more(dir) {
    if (dir < 0) {
      const start = Math.max(1, first - 40);
      if (start === first) return;
      const r = await api(`files/${src.file_id}/lines`, { start, count: first - start });
      lines = r.lines.concat(lines); first = start;
    } else {
      const r = await api(`files/${src.file_id}/lines`, { start: first + lines.length, count: 40 });
      lines = lines.concat(r.lines);
    }
    draw(dir < 0 ? 'keep-bottom' : null);
  }
  function lineEl(no, tx, hl) {
    return h('div', { class: 'ln' + (hl ? ' hl' : '') + ' ' + lineClass(tx) }, h('span', { class: 'no' }, no), h('span', { class: 'tx' }, renderText(tx)));
  }
  function draw(scroll) {
    clear(seg);
    for (const [k, l] of [['source', 'Source file'], ['chain', `Whole chain (${(e.raw_chain || []).length})`]]) {
      seg.appendChild(h('button', { type: 'button', class: mode === k ? 'on' : '', disabled: k === 'chain' && (e.raw_chain || []).length < 2,
        title: k === 'chain' ? 'The raw record behind this event and every event linked to it, in time order' : 'This event\'s line in its log file, with the lines around it',
        onclick: () => { mode = k; RAW_PREFS.mode = k; saveRawPrefs(); draw('hl'); } }, l));
    }
    const prevH = body.scrollHeight, prevTop = body.scrollTop;
    clear(body);
    const code = h('div', { class: 'code' + (wrap ? ' wrap' : '') });
    let hlEl = null;
    if (mode === 'source') {
      pathEl.textContent = `${src.vpath || ''}:${src.line || ''}`;
      pathEl.title = pathEl.textContent;
      if (first > 1) body.appendChild(h('div', { class: 'raw-more' }, h('button', { class: 'btn ghost small', type: 'button', onclick: () => more(-1) }, 'More above')));
      lines.forEach((tx, i) => { const el = lineEl(first + i, tx, first + i === src.line); if (first + i === src.line) hlEl = el; code.appendChild(el); });
      body.appendChild(code);
      if (!src.total || first + lines.length <= src.total) body.appendChild(h('div', { class: 'raw-more' }, h('button', { class: 'btn ghost small', type: 'button', onclick: () => more(1) }, 'More below')));
    } else {
      pathEl.textContent = 'raw records of the cause, this event and its effects';
      pathEl.title = '';
      for (const c of e.raw_chain) {
        const x = c.event;
        const head = h('div', { class: 'raw-rec-head' + (c.self ? ' self' : '') }, h('span', { class: 'num' }, fmtTs(x.ts, { ms: true }).slice(11)), ' ', evBadge(x), ' ',
          h('span', null, evMain(x)), h('span', { class: 'spacer' }),
          c.file_id ? h('a', { href: hashFor('files', c.file_id, { line: c.line }), class: 'faint', title: 'Open in the file viewer' }, `${(c.vpath || '').split('/').pop()}:${c.line}`) : null);
        const rec = h('div', { class: 'raw-rec' + (c.self ? ' self' : '') }, head);
        const cc = h('div', { class: 'code' + (wrap ? ' wrap' : '') });
        (c.lines || []).forEach((tx, i) => cc.appendChild(lineEl(c.line + i, tx, c.self && i === 0)));
        if (!(c.lines || []).length) cc.appendChild(h('div', { class: 'muted', style: { padding: '4px 10px' } }, 'line not available'));
        rec.appendChild(cc);
        if (c.self) hlEl = rec;
        body.appendChild(rec);
      }
    }
    copyBtn.onclick = () => {
      const text = mode === 'source' ? lines.join('\n') : e.raw_chain.map(c => `# ${c.vpath}:${c.line}\n${(c.lines || []).join('\n')}`).join('\n\n');
      navigator.clipboard.writeText(text).then(() => toast('Raw log copied'));
    };
    requestAnimationFrame(() => {
      if (scroll === 'keep-bottom') body.scrollTop = body.scrollHeight - prevH + prevTop;
      else if (hlEl && scroll !== 'none') body.scrollTop += hlEl.getBoundingClientRect().top - body.getBoundingClientRect().top - (mode === 'source' ? body.clientHeight / 3 : 6);
    });
  }
  return { el: panel, show: () => draw('hl') };
}

function AccessExplorer(host, { state, fixedDevice = null, onState }) {
  const st = Object.assign({ at: '', win: '300000', from: '', to: '', kinds: '', door: '', device: '', q: '', group: '1' }, state || {});
  if (fixedDevice) st.device = String(fixedDevice);
  let cursor = null, loading = false, done = false, selRow = null, info = null, count = 0;
  const cleanup = [];
  const atIn = h('input', { type: 'text', placeholder: 'YYYY-MM-DD HH:MM', value: st.at ? fmtTs(+st.at, { sec: false }) : '', style: { width: '150px' }, class: 'mono' });
  const winSel = h('select', null, AT_WINDOWS.map(([v, l]) => h('option', { value: v, selected: String(v) === st.win }, l)));
  const goBtn = h('button', { class: 'btn primary', type: 'button' }, 'Show');
  const clearAt = h('button', { class: 'btn ghost small', type: 'button', title: 'Back to the whole period' }, 'Clear');
  const presetSeg = h('div', { class: 'seg' });
  const qIn = h('input', { type: 'search', placeholder: 'Person, plate, PIN, door, reason…', value: st.q, style: { width: '240px' } });
  const chipsEl = h('span', { class: 'row', style: { gap: '4px' } });
  const doorSel = h('select', { style: { maxWidth: '210px' } });
  const devSel = h('select', { style: { maxWidth: '210px' }, class: fixedDevice ? 'hidden' : '' });
  const groupChk = h('label', { class: 'check', title: 'Show unlock commands and relay pulses under the decision, call or button press that caused them' },
    h('input', { type: 'checkbox', checked: st.group !== '0', onchange: e => { st.group = e.target.checked ? '1' : '0'; refresh(); } }), 'Nest effects under causes');
  const rangeLbl = h('span', { class: 'muted num', style: { fontSize: '12px' } });
  const tiles = h('div', { class: 'tiles compact', style: { marginBottom: '8px' } });
  const histo = Histogram({ height: 96, series: ACCESS_SERIES, onZoom: (a, b) => { st.at = ''; atIn.value = ''; st.from = a == null ? '' : String(a); st.to = b == null ? '' : String(b); refresh(); },
    totalText: d => `${fmtN(d.total)} events · ${fmtN(d.by_class.granted)} granted · ${fmtN(d.by_class.denied)} denied` });
  const status = h('div', { class: 'lx-status' });
  const list = h('div');
  const sentinel = h('div', { class: 'lx-end' });
  const results = h('div', { class: 'lx-results' }, status, list, sentinel);
  const drawer = h('div', { class: 'ctx hidden' });
  const body = h('div', { class: 'lx-body' }, results, drawer);
  const coverage = h('div', { class: 'faint', style: { fontSize: '12px', marginBottom: '8px' } });
  const summaryT = prefToggle('usx.acc.summary', 'Totals & chart', 'Show the totals and the chart above the events', on => {
    tiles.classList.toggle('hidden', !on); histo.el.classList.toggle('hidden', !on); coverage.classList.toggle('hidden', !on);
  });
  const bar = h('div', { class: 'lx-bar' },
    h('div', { class: 'lx-filters' }, h('span', { class: 'muted' }, 'What happened at'), atIn, winSel, goBtn, clearAt, h('span', { class: 'sep' }), presetSeg, rangeLbl, h('span', { class: 'spacer' }), qIn),
    h('div', { class: 'lx-filters' }, chipsEl, h('span', { class: 'sep' }), doorSel, devSel, groupChk, summaryT.el));
  const lxRoot = h('div', { class: 'lx' }, bar, coverage, tiles, histo.el, body);
  append(host, [lxRoot]);
  [tiles, histo.el, coverage].forEach(x => x.classList.toggle('hidden', !summaryT.on()));
  cleanup.push(pinBar(lxRoot, bar));

  function window_() {
    if (st.at) { const w = +st.win || 300000; return [String(+st.at - w), String(+st.at + w)]; }
    return [st.from, st.to];
  }
  function params() {
    const [f, t] = window_();
    return { from: f, to: t, kinds: st.kinds, door: st.door, device: st.device, q: st.q, group: st.group, order: st.at ? 'asc' : 'desc' };
  }
  function drawControls() {
    clear(presetSeg);
    for (const [k, label] of [['', 'All'], ['86400000', '24h'], ['259200000', '3d'], ['604800000', '7d']]) {
      const on = !st.at && (k === '' ? !st.from : st._p === k);
      presetSeg.appendChild(h('button', { type: 'button', class: on ? 'on' : '', onclick: () => {
        st.at = ''; atIn.value = ''; st._p = k;
        if (!k) { st.from = ''; st.to = ''; } else { st.to = String(info.ts_max); st.from = String(info.ts_max - +k); }
        refresh();
      } }, label));
    }
    const [f, t] = window_();
    rangeLbl.textContent = f || t ? `${f ? fmtTs(+f) : '…'} → ${t ? fmtTs(+t) : '…'} ${tzShort()}` : '';
    clear(chipsEl);
    const sel = new Set(st.kinds ? st.kinds.split(',') : []);
    for (const [k, label] of ACCESS_CHIPS) {
      const n = k === 'granted' ? info.kinds['access:granted'] : k === 'denied' ? info.kinds['access:denied']
        : Object.entries(info.kinds).filter(([kk]) => kk.startsWith(k + ':')).reduce((a, [, v]) => a + v, 0);
      if (!n) continue;
      chipsEl.appendChild(h('span', { class: 'chip' + (sel.has(k) ? ' on' : ''), onclick: () => {
        if (sel.has(k)) sel.delete(k); else sel.add(k); st.kinds = [...sel].join(','); refresh();
      } }, label, h('span', { class: 'faint' }, fmtCompact(n))));
    }
    clear(doorSel);
    doorSel.appendChild(h('option', { value: '' }, 'All doors & gates'));
    for (const d of info.doors) doorSel.appendChild(h('option', { value: d.door, selected: d.door === st.door }, d.door));
    clear(devSel);
    devSel.appendChild(h('option', { value: '' }, 'All devices'));
    for (const d of info.devices) devSel.appendChild(h('option', { value: d.id, selected: String(d.id) === st.device }, d.name));
    const cov = info.coverage, bits = [];
    const span = (k, label) => { const c = cov[k]; if (c && c.count) bits.push(`${label} ${fmtTs(c.from, { sec: false }).slice(5)} → ${fmtTs(c.to, { sec: false }).slice(5)}`); };
    span('access', 'access decisions'); span('output', 'hub relays & sensors'); span('call', 'intercom calls'); span('automation', 'automations'); span('unlock', 'unlock commands');
    coverage.textContent = 'Covered by this bundle: ' + bits.join(' · ') + '. Real names are shown when the bundle holds them (matched by user ID); otherwise UniFi\'s masked spelling.';
  }
  doorSel.onchange = () => { st.door = doorSel.value; refresh(); };
  devSel.onchange = () => { st.device = devSel.value; refresh(); };
  goBtn.onclick = () => {
    const v = atIn.value.trim();
    if (!v) { st.at = ''; refresh(); return; }
    const t = wallToUtc(v);
    if (t == null) { toast('Type the time as YYYY-MM-DD HH:MM'); return; }
    st.at = String(t); st.win = winSel.value; refresh();
  };
  atIn.addEventListener('keydown', e => { if (e.key === 'Enter') goBtn.click(); });
  winSel.onchange = () => { st.win = winSel.value; if (st.at) refresh(); };
  clearAt.onclick = () => { st.at = ''; atIn.value = ''; refresh(); };
  qIn.addEventListener('input', debounce(() => { st.q = qIn.value.trim(); refresh(); }, 300));

  async function drawSummary() {
    const p = params(); delete p.group; delete p.order;
    const sm = await api('access/summary', p, 'acc-sum' + (fixedDevice || ''));
    histo.set(sm.hist, { zoomed: !!(st.from || st.to || st.at) });
    const T = k => sm.totals[k] || 0;
    const outs = Object.entries(sm.totals).filter(([k]) => k.startsWith('output:')).reduce((a, [, v]) => a + v, 0);
    const autos = T('automation:success') + T('automation:failed');
    clear(tiles);
    append(tiles, [
      tile('Granted', fmtN(T('access:granted')), (sm.methods[0] ? 'mostly ' + sm.methods.filter(m => m.granted).slice(0, 2).map(m => m.label).join(', ') : ''), () => setChips('granted')),
      tile('Denied', fmtN(T('access:denied')), sm.reasons[0] ? `top reason: ${sm.reasons[0].reason} (${fmtN(sm.reasons[0].n)})` : '', () => setChips('denied')),
      tile('Relay pulses', fmtN(outs), 'gate operators, lock and AUX relays', () => setChips('output')),
      tile('Intercom calls', fmtN(T('call:answered') + T('call:missed') + T('call:rejected') + T('call:canceled')), `${fmtN(T('call:answered'))} answered · ${fmtN(T('call:missed'))} missed`, () => setChips('call')),
      tile('Automations', fmtN(autos), T('automation:failed') ? `${fmtN(T('automation:failed'))} failed` : 'camera & system triggers', () => setChips('automation')),
    ]);
  }
  function setChips(k) { st.kinds = k; refresh(); }

  async function refresh() {
    if (!info) info = await accessInfo();
    drawControls();
    if (onState) onState({ ...st });
    cursor = null; done = false; count = 0; selRow = null;
    clear(list); closeDrawer();
    clear(status); status.appendChild(loadingLine());
    histo.loading();
    drawSummary().catch(e => { if (!isAbort(e)) console.warn(e); });
    await loadPage(true);
  }
  async function loadPage(first) {
    if (loading || done) return;
    loading = true;
    try {
      const p = params();
      if (cursor) p.cursor = cursor;
      p.limit = 150;
      const res = await api('access/events', p, 'acc' + (fixedDevice || ''));
      if (first) {
        clear(status);
        append(status, [st.at ? `Chronological around ${fmtTs(+st.at, { sec: false })}` : 'Newest first', h('span', { class: 'spacer' }), h('span', { class: 'faint' }, `times in ${tzShort()} · click an event for details`)]);
      }
      let lastDay = list.dataset.lastDay || '';
      for (const e of res.rows) {
        const day = fmtTs(e.ts, { sec: false }).slice(0, 10);
        if (day !== lastDay) { list.appendChild(h('div', { class: 'ev-day' }, day)); lastDay = day; }
        list.appendChild(renderEvent(e));
      }
      list.dataset.lastDay = lastDay;
      count += res.rows.length;
      cursor = res.next_cursor; done = !cursor;
      sentinel.textContent = done ? (count ? `${fmtN(count)} events` : '') : 'Loading more…';
      if (first && !res.rows.length) list.appendChild(emptyState('Nothing in this window', 'Widen the window, clear filters, or check the coverage dates above.'));
    } catch (e) {
      if (!isAbort(e)) { clear(status); status.appendChild(h('span', { style: { color: 'var(--critical-ink)' } }, e.message)); }
    } finally { loading = false; }
  }
  const io = new IntersectionObserver(ents => { if (ents.some(x => x.isIntersecting) && !done && cursor) loadPage(false); }, { rootMargin: '600px' });
  io.observe(sentinel);
  cleanup.push(() => io.disconnect(), () => histo.destroy());

  function renderEvent(e) {
    const row = h('div', { class: 'ev-row' },
      h('div', { class: 'ev-time num' }, fmtTs(e.ts).slice(11)),
      h('div', null, evBadge(e)),
      h('div', { style: { minWidth: '0' } }, h('div', { class: 'ev-main' }, evMain(e)), evSub(e),
        e.effects && e.effects.length ? h('div', { class: 'ev-effs' }, e.effects.map(x => effectLine(x, e.ts))) : null,
        e.cause && st.group === '0' ? h('div', { class: 'ev-eff faint' }, '↳ caused by ', evBadge(e.cause), ' ', evMain(e.cause)) : null));
    row.addEventListener('click', () => { if (selRow) selRow.classList.remove('sel'); selRow = row; row.classList.add('sel'); openDrawer(e.id); });
    return row;
  }
  function closeDrawer() { body.classList.remove('with-ctx'); drawer.classList.add('hidden'); clear(drawer); }
  async function openDrawer(id) {
    body.classList.add('with-ctx'); drawer.classList.remove('hidden'); clear(drawer); drawer.appendChild(loadingLine());
    const e = await api(`access/event/${id}`, null, 'acc-ev');
    clear(drawer);
    const facts = [
      ['Time', `${fmtTs(e.ts)} ${tzShort()}  (UTC ${new Date(e.ts).toISOString().slice(0, 19).replace('T', ' ')})`],
      e.kind === 'access' ? ['Result', e.result === 'granted' ? 'Access granted' : 'Access denied'] : ['Event', `${e.kind} · ${e.result}`],
      e.person ? [e.kind === 'automation' ? 'Automation' : e.kind === 'call' ? 'Rang' : 'Person', personName(e) + (e.user_type ? ` (${e.user_type})` : '')] : null,
      e.kind === 'access' && e.extra.masked_name && e.extra.masked_name !== e.person ? ['Masked in log', e.extra.masked_name + (e.extra.name_source === 'spelling' ? ' — real name matched by this spelling' : e.extra.name_source === 'id' ? ' — real name matched by user ID' : '')] : null,
      e.kind === 'call' && e.extra.receiver_names && e.extra.receiver_names.length ? ['Phones rung', e.extra.receiver_names.join(', ')] : null,
      e.method_label && e.kind === 'access' ? ['Method', e.method_label] : null,
      e.credential ? ['Credential', e.credential] : null,
      e.door ? ['Door / gate', e.door] : null,
      e.device ? [e.kind === 'access' ? 'Reader / camera' : e.kind === 'call' ? 'Intercom' : e.kind === 'automation' ? 'Camera' : 'Device', devLink(e.device)] : null,
      e.device2 && e.device2.id !== (e.device || {}).id ? ['Hub', devLink(e.device2)] : null,
      e.channel ? ['Channel', e.channel] : null,
      evDuration(e) ? ['Pulse', evDuration(e)] : null,
      e.extra.policy ? ['Policy', e.extra.policy] : null,
      e.extra.reason ? ['Denied because', e.extra.reason] : null,
      e.kind === 'automation' && e.extra.configured_actions ? ['Configured actions', e.extra.configured_actions.join(', ')] : null,
      e.kind === 'automation' && e.extra.triggers ? ['Triggers', e.extra.triggers.join(', ')] : null,
      e.kind === 'automation' && e.extra.trigger_seen ? ['Matched event', e.extra.trigger_seen.source + ': ' + e.extra.trigger_seen.events.join(', ')] : null,
      e.kind === 'automation' && e.extra.url ? ['Webhook', e.extra.url] : null,
      e.kind === 'call' && e.extra.responses ? ['Responses', e.extra.responses.map(r => `${fmtTs(r[0]).slice(11)} ${r[1]}${r[2] ? ' (' + r[2].slice(0, 40) + ')' : ''}`).join('\n')] : null,
      e.detail && !['access', 'automation'].includes(e.kind) ? ['Detail', e.detail] : null,
    ].filter(Boolean);
    const [w0, w1] = [e.ts - 60000, e.ts + 60000];
    const chain = h('div', { class: 'ev-chain' });
    if (e.cause) chain.appendChild(h('div', { class: 'ev-eff click', onclick: () => openDrawer(e.cause.id) }, 'Caused by ', evBadge(e.cause), ' ', evMain(e.cause), h('span', { class: 'faint' }, ' · ' + fmtTs(e.cause.ts).slice(11))));
    for (const x of e.effects) chain.appendChild(h('div', { class: 'ev-eff click', onclick: () => openDrawer(x.id) }, '→ ', evBadge(x), ' ', evMain(x), h('span', { class: 'faint' }, ` · +${((x.ts - e.ts) / 1000).toFixed(1)} s`)));
    if (!e.cause && !e.effects.length && e.kind === 'output') chain.appendChild(h('div', { class: 'muted' }, 'No access decision, unlock command, call or button press within 2.5 s before this pulse.'));
    const near = h('div', { class: 'ev-near' }, e.nearby.map(x => h('div', { class: 'ev-eff click', onclick: () => openDrawer(x.id) },
      h('span', { class: 'faint num' }, `${((x.ts - e.ts) / 1000) >= 0 ? '+' : ''}${((x.ts - e.ts) / 1000).toFixed(0)} s `), evBadge(x), ' ', evMain(x), x.door ? h('span', { class: 'faint' }, ' · ' + x.door) : null)));
    const src = e.source || {};
    const raw = RawLogPanel(e);
    append(drawer, [
      h('div', { class: 'ctx-head' },
        h('div', { class: 'row' }, evBadge(e), h('b', null, evMain(e)), h('span', { class: 'spacer' }), h('button', { class: 'btn ghost small', type: 'button', onclick: () => { closeDrawer(); if (selRow) selRow.classList.remove('sel'); } }, '✕')),
        h('div', { class: 'row' },
          h('a', { class: 'btn small primary', href: hashFor('incident', null, { at: e.ts, win: 900000, door: e.door || '', device: e.door ? '' : (e.device ? e.device.id : '') }) }, 'Investigate this moment'),
          h('a', { class: 'btn small', href: hashFor('logs', null, { from: w0, to: w1 }) }, 'All logs ± 1 min'),
          e.device ? h('a', { class: 'btn small', href: hashFor('device', e.device.id, { from: w0, to: w1 }) }, 'Device logs ± 1 min') : null,
          src.file_id ? h('a', { class: 'btn small', href: hashFor('files', src.file_id, { line: src.line }) }, 'Open source file') : null)),
      raw.el,
      h('div', { class: 'ctx-lines', style: { background: 'var(--surface-1)', padding: '10px 12px' } },
        h('dl', { class: 'kv', style: { fontSize: '12.5px' } }, facts.map(([k, v]) => [h('dt', null, k), h('dd', { style: { whiteSpace: 'pre-wrap' } }, v)])),
        h('h3', { style: { margin: '14px 0 6px' } }, 'Cause & effect'), chain.childNodes.length ? chain : h('div', { class: 'muted' }, 'Nothing linked.'),
        h('h3', { style: { margin: '14px 0 6px' } }, 'Within 30 seconds'), e.nearby.length ? near : h('div', { class: 'muted' }, 'Nothing else.'))]);
    raw.show();
  }
  refresh();
  return { destroy: () => cleanup.forEach(f => f()) };
}

VIEWS.access = async (main, r) => {
  const v = h('div', { class: 'view flow' });
  main.appendChild(v);
  v.appendChild(h('div', { class: 'view-head', style: { marginBottom: '8px' } }, h('div', null, h('h1', null, 'Doors & gates'),
    h('div', { class: 'sub' }, 'Who was let in or refused, how, where — and what the hubs did: gate operators, lock and AUX relays, sensors, buttons, intercom calls and camera automations.'))));
  let info;
  try { info = await accessInfo(); } catch (e) { v.appendChild(h('div', { class: 'err-box' }, e.message)); return; }
  if (!info.count) { v.appendChild(emptyState('No access events in this bundle', 'This bundle has no UniFi Access logs.')); return; }
  const ax = AccessExplorer(v, { state: r.params, onState: s => setHashQuiet(hashFor('access', null, Object.fromEntries(Object.entries(s).filter(([k, val]) => !k.startsWith('_') && val !== '' && !(k === 'win' && val === '300000') && !(k === 'group' && val === '1'))))) });
  S.cleanup.push(() => ax.destroy());
};

// ====================================================================== upload (sidebar button + drop anywhere)
const UPLOAD_ACCEPT = '.tgz,.gz,.tar,.zip,.zst,.tzst,.xz,.txz,.bz2,.tbz2';
async function startUpload(file) {
  if (!file) return;
  try { const ix = await api('indexing'); if (ix.running) { toast('Another bundle is being indexed — try again when it finishes'); return; } } catch { /* ignore */ }
  let panel = $('#upload-panel');
  if (!panel) { panel = h('div', { id: 'upload-panel' }); document.body.appendChild(panel); }
  clear(panel);
  panel.appendChild(h('div', { class: 'row' }, icon('upload'), h('b', null, 'Uploading'), h('span', { class: 'spacer' })));
  panel.appendChild(uploadBundle(file, res => {
    ACCESS_INFO = null;
    setTimeout(() => panel.remove(), 1500);
    if (res.switched) { loadMeta().then(() => go('overview')); return; }
    if (location.hash.startsWith('#/bundles')) route(); else go('bundles');
  }));
}
function setupUpload() {
  const input = h('input', { type: 'file', accept: UPLOAD_ACCEPT, style: { display: 'none' } });
  document.body.appendChild(input);
  $('#upload-btn').onclick = () => input.click();
  input.onchange = () => { startUpload(input.files[0]); input.value = ''; };
  let depth = 0;
  const shade = h('div', { id: 'drop-shade', hidden: true }, h('div', { class: 'box' }, icon('upload'), h('div', null, 'Drop the support file to upload and index it'),
    h('div', { class: 'faint', style: { fontSize: '12px' } }, '.tgz · .tar.gz · .zip · .tar · .tar.zst · .tar.xz · .tar.bz2')));
  document.body.appendChild(shade);
  const hasFiles = e => e.dataTransfer && [...e.dataTransfer.types].includes('Files');
  window.addEventListener('dragenter', e => { if (!hasFiles(e)) return; depth++; shade.hidden = false; e.preventDefault(); });
  window.addEventListener('dragover', e => { if (hasFiles(e)) e.preventDefault(); });
  window.addEventListener('dragleave', () => { depth = Math.max(0, depth - 1); if (!depth) shade.hidden = true; });
  window.addEventListener('drop', e => { if (!hasFiles(e)) return; e.preventDefault(); depth = 0; shade.hidden = true; if (!e.target.closest('.dropzone')) startUpload(e.dataTransfer.files[0]); });
}

// ====================================================================== incidents
const INC_WINDOWS = [[300000, '± 5 min'], [900000, '± 15 min'], [1800000, '± 30 min'], [3600000, '± 1 hour'], [7200000, '± 2 hours'], [21600000, '± 6 hours']];
function fmtFinding(f, refDay) {
  return f.text.replace(/\{(t\d+)\}/g, (m, k) => {
    const ms = f.times && f.times[k];
    if (ms == null) return m;
    const full = fmtTs(ms);
    return full.slice(0, 10) === refDay ? full.slice(11) : full.slice(5);
  });
}
function sevIcon(sev) {
  const map = { bad: ['denied', 'ev-denied', 'Problem'], warn: ['incident', 'ev-warn', 'Worth checking'], info: ['sensor', 'ev-io', 'Note'], good: ['granted', 'ev-granted', 'OK'] };
  const [ic, cls, label] = map[sev] || map.info;
  return h('span', { class: 'ev-badge ' + cls, title: label }, icon(ic, 'evi'), label);
}

function IncidentTimeline(data, { onZoom, onPick }) {
  const root = h('div', { class: 'itl' });
  const lanes = [];
  const g = data.gate;
  if (g && g.decisions.length) lanes.push({ kind: 'decisions', label: 'Access decisions', h: 26, items: g.decisions });
  if (g && g.relays && g.relays.length) lanes.push({ kind: 'relays', label: 'Hub relays & inputs', h: 24, items: g.relays });
  const sts = (data.statuses || []).filter(x => x.focus);
  if (sts.length) lanes.push({ kind: 'status', label: 'Connection & firmware', h: 24, items: sts });
  for (const ln of data.lanes) lanes.push({ kind: 'activity', label: ln.device.name, sub: 'log lines mentioning it', h: 30, hist: ln.hist, device: ln.device,
    silences: (data.silences || []).filter(x => x.device.id === ln.device.id) });
  if (data.all_hist) lanes.push({ kind: 'activity', label: 'All logs', sub: 'whole bundle', h: 30, hist: data.all_hist, silences: [] });
  const legend = h('div', { class: 'legend', style: { marginBottom: '6px' } },
    h('span', { class: 'key' }, h('span', { class: 'sw', style: { background: 'var(--granted)', borderRadius: '50%' } }), 'Granted'),
    h('span', { class: 'key' }, h('span', { class: 'sw', style: { background: 'var(--critical)', borderRadius: '50%' } }), 'Denied'),
    h('span', { class: 'key' }, h('span', { class: 'sw', style: { background: 'transparent', border: '2px solid var(--critical)', borderRadius: '50%' } }), 'Granted, no relay pulse'),
    h('span', { class: 'key' }, h('span', { class: 'sw', style: { background: 'var(--text-secondary)', width: '3px' } }), 'Relay pulse'),
    h('span', { class: 'key' }, h('span', { class: 'sw', style: { background: 'color-mix(in srgb, var(--critical) 22%, transparent)' } }), 'Lost connection'),
    h('span', { class: 'key' }, h('span', { class: 'sw hatch' }), 'Silent'),
    h('span', { class: 'key' }, h('span', { class: 'sw', style: { background: 'var(--critical)' } }), 'Errors'),
    h('span', { class: 'key' }, h('span', { class: 'sw', style: { background: 'var(--warning)' } }), 'Warnings'),
    h('span', { class: 'key' }, h('span', { class: 'sw', style: { background: 'var(--sev-other)' } }), 'Other lines'));
  const svgWrap = h('div');
  append(root, [legend, svgWrap]);
  const NS = 'http://www.w3.org/2000/svg';
  function render() {
    clear(svgWrap);
    const W = Math.max(520, svgWrap.clientWidth || root.clientWidth || 900);
    const L = 190, R = 12, TOP = 18, AX = 22;
    const H = TOP + lanes.reduce((a, l) => a + l.h + 8, 0) + AX;
    const pw = W - L - R;
    const x = t => L + ((t - data.from) / (data.to - data.from)) * pw;
    const svg = h('svg', { width: W, height: H, viewBox: `0 0 ${W} ${H}`, role: 'img', 'aria-label': 'Incident timeline' });
    const defs = document.createElementNS(NS, 'defs');
    defs.innerHTML = '<pattern id="hatch" width="6" height="6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><line x1="0" y1="0" x2="0" y2="6" stroke="var(--text-muted)" stroke-width="1.5"/></pattern>';
    svg.appendChild(defs);
    // time axis
    const span = data.to - data.from;
    const step = [60000, 120000, 300000, 600000, 900000, 1800000, 3600000, 7200000].find(s0 => span / s0 <= 10) || 7200000;
    for (let t = Math.ceil(data.from / step) * step; t <= data.to; t += step) {
      const xx = Math.round(x(t)) + 0.5;
      svg.appendChild(h('line', { class: 'grid-line', x1: xx, x2: xx, y1: TOP, y2: H - AX }));
      const tx = h('text', { class: 'tick', x: xx, y: H - 6, 'text-anchor': 'middle' }); tx.textContent = fmtTs(t, { sec: false }).slice(11); svg.appendChild(tx);
    }
    let y = TOP;
    const tipFor = (node, content) => {
      node.addEventListener('mouseenter', ev => showTip(ev, content()));
      node.addEventListener('mousemove', ev => showTip(ev, content()));
      node.addEventListener('mouseleave', hideTip);
    };
    for (const ln of lanes) {
      const mid = y + ln.h / 2;
      const lab = h('text', { class: 'lane-label', x: 8, y: ln.sub ? mid - 2 : mid + 4 }); lab.textContent = ln.label.length > 26 ? ln.label.slice(0, 25) + '…' : ln.label; svg.appendChild(lab);
      if (ln.sub) { const sb = h('text', { class: 'lane-sub', x: 8, y: mid + 11 }); sb.textContent = ln.sub; svg.appendChild(sb); }
      svg.appendChild(h('line', { class: 'base-line', x1: L, x2: W - R, y1: y + ln.h + 0.5, y2: y + ln.h + 0.5 }));
      if (ln.kind === 'activity') {
        const hh = ln.hist, n = hh.counts.length, bw = pw * hh.bucket_ms / span;
        const max = Math.max(1, ...hh.counts.map(c => c[0] + c[1] + c[2]));
        for (const si of ln.silences) {
          const r0 = h('rect', { x: x(si.from), y: y + 1, width: Math.max(2, x(si.to) - x(si.from)), height: ln.h - 2, fill: 'url(#hatch)', opacity: 0.8 });
          tipFor(r0, () => h('div', null, h('div', { class: 'tt-title' }, `${fmtTs(si.from).slice(11)} → ${fmtTs(si.to).slice(11)}`), `${ln.label} silent for ${si.minutes} min (normally ${si.normal_per_min}/min)`));
          svg.appendChild(r0);
        }
        hh.counts.forEach((c, i) => {
          const tot = c[0] + c[1] + c[2];
          if (!tot) return;
          const x0 = x(hh.t0 + i * hh.bucket_ms), w = Math.max(1, bw - (bw > 4 ? 1 : 0));
          let yb = y + ln.h;
          const grp = h('g');
          for (const [v, cls] of [[c[2], 's-err'], [c[1], 's-warn'], [c[0], 's-other']]) {
            if (!v) continue;
            const hgt = Math.max(1, (v / max) * (ln.h - 3));
            grp.appendChild(h('rect', { class: cls, x: x0, y: yb - hgt, width: w, height: hgt }));
            yb -= hgt;
          }
          tipFor(grp, () => h('div', null, h('div', { class: 'tt-title' }, `${ln.label} · ${fmtTs(hh.t0 + i * hh.bucket_ms).slice(11)} (+${Math.round(hh.bucket_ms / 1000)} s)`),
            h('div', { class: 'tt-row' }, h('b', null, fmtN(tot)), h('span', { class: 'muted' }, 'lines')), c[2] ? h('div', { class: 'tt-row' }, h('b', null, fmtN(c[2])), h('span', { class: 'muted' }, 'errors')) : null,
            c[1] ? h('div', { class: 'tt-row' }, h('b', null, fmtN(c[1])), h('span', { class: 'muted' }, 'warnings')) : null));
          if (ln.device) grp.addEventListener('click', () => onPick && onPick({ type: 'activity', device: ln.device, ts: hh.t0 + i * hh.bucket_ms, span: hh.bucket_ms }));
          svg.appendChild(grp);
        });
      } else if (ln.kind === 'status') {
        // shade outages: from a "bad" change to the next recovery of the same device
        const open = {};
        for (const e of ln.items) {
          const key = (e.device || {}).name || e.extra.name;
          if (e.method === 'bad' && open[key] == null) open[key] = e.ts;
          else if (e.extra.to === 'managed_connected' && open[key] != null) {
            svg.appendChild(h('rect', { x: x(open[key]), y: y + 2, width: Math.max(2, x(e.ts) - x(open[key])), height: ln.h - 4, class: 'outage' }));
            delete open[key];
          }
        }
        for (const k of Object.keys(open)) svg.appendChild(h('rect', { x: x(open[k]), y: y + 2, width: Math.max(2, x(data.to) - x(open[k])), height: ln.h - 4, class: 'outage' }));
        for (const e of ln.items) {
          const cx = x(e.ts);
          const shape = e.method === 'bad' ? `M${cx - 5},${mid - 4} L${cx + 5},${mid - 4} L${cx},${mid + 5} Z` : e.method === 'recovered' ? `M${cx - 5},${mid + 4} L${cx + 5},${mid + 4} L${cx},${mid - 5} Z`
            : `M${cx},${mid - 5} L${cx + 5},${mid} L${cx},${mid + 5} L${cx - 5},${mid} Z`;
          const m0 = h('path', { d: shape, class: 'mk mk-' + (e.method === 'bad' ? 'bad' : e.method === 'recovered' ? 'ok' : e.method === 'upgrade' ? 'warn' : 'other') });
          tipFor(m0, () => h('div', null, h('div', { class: 'tt-title' }, fmtTs(e.ts).slice(11)), h('b', null, (e.device || {}).name || e.extra.name), h('div', null, e.detail), e.extra.resolved ? h('div', { class: 'muted' }, e.extra.resolved) : null));
          m0.addEventListener('click', () => onPick && onPick({ type: 'status', ev: e }));
          svg.appendChild(m0);
        }
      } else {
        for (const e of ln.items) {
          const cx = x(e.ts);
          let m0;
          if (ln.kind === 'decisions') {
            if (e.result === 'denied') m0 = h('path', { d: `M${cx - 4},${mid - 4} L${cx + 4},${mid + 4} M${cx + 4},${mid - 4} L${cx - 4},${mid + 4}`, class: 'mk-x' });
            else m0 = h('circle', { cx, cy: mid, r: 4.5, class: e.no_effect ? 'mk-ring' : 'mk-gra' });
          } else {
            m0 = e.kind === 'output' ? h('rect', { x: cx - 1, y: mid - 7, width: 2.5, height: 14, class: 'mk-tick' }) : h('rect', { x: cx - 3, y: mid - 3, width: 6, height: 6, class: 'mk-other', rx: 1 });
          }
          const hit = h('g', { class: 'mk-hit' }, m0, h('rect', { x: cx - 7, y: y, width: 14, height: ln.h, fill: 'transparent' }));
          tipFor(hit, () => h('div', null, h('div', { class: 'tt-title' }, fmtTs(e.ts).slice(11)), evBadge(e), ' ', h('b', null, evMain(e)),
            e.door ? h('div', { class: 'muted' }, e.door) : null,
            ln.kind === 'decisions' ? h('div', { class: 'muted' }, !e.relay_known ? 'relay history not in this bundle' : e.effect_count ? `${e.effect_count} relay pulse${e.effect_count > 1 ? 's' : ''} followed` : (e.result === 'granted' ? 'NO relay pulse followed' : '')) : null));
          hit.addEventListener('click', () => onPick && onPick({ type: 'event', ev: e }));
          svg.appendChild(hit);
        }
      }
      y += ln.h + 8;
    }
    // reported time
    const ax = Math.round(x(data.at)) + 0.5;
    svg.appendChild(h('line', { class: 'ref-line', x1: ax, x2: ax, y1: TOP - 4, y2: H - AX }));
    const rl = h('text', { class: 'ref-label', x: ax + 4, y: 11 }); rl.textContent = 'reported ' + fmtTs(data.at, { sec: false }).slice(11); svg.appendChild(rl);
    // crosshair + drag to zoom
    const cross = h('line', { class: 'cross', x1: 0, x2: 0, y1: TOP, y2: H - AX, visibility: 'hidden' });
    const brush = h('rect', { class: 'brush', y: TOP, height: H - AX - TOP, x: 0, width: 0, visibility: 'hidden' });
    svg.appendChild(cross); svg.appendChild(brush);
    const tAt = ev => { const r = svg.getBoundingClientRect(); const px = (ev.clientX - r.left) * (W / r.width); return [px, data.from + ((px - L) / pw) * span]; };
    let drag = null;
    svg.addEventListener('mousemove', ev => {
      const [px] = tAt(ev);
      if (px < L || px > W - R) { cross.setAttribute('visibility', 'hidden'); return; }
      cross.setAttribute('x1', px); cross.setAttribute('x2', px); cross.setAttribute('visibility', 'visible');
      if (drag != null) { brush.setAttribute('x', Math.min(drag, px)); brush.setAttribute('width', Math.abs(px - drag)); brush.setAttribute('visibility', 'visible'); }
    });
    svg.addEventListener('mouseleave', () => cross.setAttribute('visibility', 'hidden'));
    svg.addEventListener('mousedown', ev => { const [px] = tAt(ev); if (px >= L && !ev.target.closest('.mk-hit')) { drag = px; ev.preventDefault(); } });
    window.addEventListener('mouseup', ev => {
      if (drag == null) return;
      const [px] = tAt(ev); const a = Math.min(drag, px), b = Math.max(drag, px); drag = null; brush.setAttribute('visibility', 'hidden');
      if (b - a > 8 && onZoom) onZoom(data.from + ((a - L) / pw) * span, data.from + ((b - L) / pw) * span);
    });
    svgWrap.appendChild(svg);
  }
  const ro = new ResizeObserver(debounce(render, 80)); ro.observe(root);
  return { el: root, destroy: () => ro.disconnect() };
}

VIEWS.incident = async (main, r) => {
  const v = h('div', { class: 'view' });
  main.appendChild(v);
  const p = r.params;
  const info = await accessInfo().catch(() => null);
  const atIn = h('input', { type: 'text', class: 'mono', placeholder: 'YYYY-MM-DD HH:MM', style: { width: '160px' }, value: p.at ? fmtTs(+p.at, { sec: false }) : '' });
  const winSel = h('select', null, INC_WINDOWS.map(([val, l]) => h('option', { value: val, selected: String(val) === (p.win || '900000') }, l)));
  const focusSel = h('select', { style: { maxWidth: '280px' } }, h('option', { value: '' }, 'Whole system (no focus)'),
    info && info.doors.length ? h('optgroup', { label: 'Doors & gates' }, info.doors.map(d => h('option', { value: 'door:' + d.door, selected: p.door === d.door }, d.door))) : null,
    h('optgroup', { label: 'Devices' }, S.meta.devices.map(d => h('option', { value: 'device:' + d.id, selected: String(d.id) === p.device }, d.name))));
  const go_ = () => {
    const t = wallToUtc(atIn.value.trim());
    if (t == null) { toast('Type when it happened as YYYY-MM-DD HH:MM'); atIn.focus(); return; }
    const [k, ...rest] = focusSel.value.split(':'); const val = rest.join(':');
    go('incident', null, { at: t, win: winSel.value, door: k === 'door' ? val : '', device: k === 'device' ? val : '' });
  };
  atIn.addEventListener('keydown', e => { if (e.key === 'Enter') go_(); });
  const capture = +S.meta.meta.capture_us / 1000;
  append(v, [
    h('div', { class: 'view-head' }, h('div', null, h('h1', null, 'Incidents'),
      h('div', { class: 'sub' }, 'Say when something went wrong — and optionally which gate or device. Everything that happened around that moment is pulled from every log, and what stands out comes first.'))),
    h('div', { class: 'card', style: { marginBottom: '14px' } },
      h('div', { class: 'lx-filters' }, h('b', null, 'When did it happen?'), atIn, winSel, h('span', { class: 'muted' }, 'focus'), focusSel,
        h('button', { class: 'btn primary', type: 'button', onclick: go_ }, 'Investigate')),
      h('div', { class: 'faint', style: { fontSize: '12px', marginTop: '6px' } },
        `This bundle covers ${fmtTs(S.meta.ts_min, { sec: false })} → ${fmtTs(S.meta.ts_max, { sec: false })} ${tzShort()} (captured ${fmtTs(capture, { sec: false })}). `,
        info && info.coverage.output ? `Hub relay history: ${fmtTs(info.coverage.output.from, { sec: false })} → ${fmtTs(info.coverage.output.to, { sec: false })}. ` : '',
        'For an incident after the capture time, download a new support file and drop it on this page.')),
  ]);
  if (!p.at) {
    const card = h('div', { class: 'card' }, h('h2', null, 'Moments worth a look'), h('div', { class: 'muted', style: { margin: '4px 0 10px', fontSize: '12.5px' } },
      'Found automatically: gates that granted entry but did not move, devices that lost their connection, bursts of denials, error spikes, console restarts.'), loadingLine());
    v.appendChild(card);
    const res = await api('incidents');
    card.lastChild.remove();
    if (!res.candidates.length) { card.appendChild(emptyState('Nothing stands out', 'No gaps, drop-offs, denial bursts or spikes were found in this bundle.')); return; }
    card.appendChild(h('table', { class: 'tbl' }, h('tbody', null, res.candidates.map(c => {
      const win = Math.max(900000, Math.min(21600000, (c.to - c.from) / 2 + 600000));
      const near = INC_WINDOWS.find(([w]) => w >= win) || INC_WINDOWS[INC_WINDOWS.length - 1];
      const params = { at: Math.round((c.from + c.to) / 2), win: near[0], door: c.door || '', device: c.device || '' };
      return h('tr', { class: 'click', onclick: () => go('incident', null, params) },
        h('td', { class: 'num nowrap muted' }, fmtTs(c.from, { sec: false })), h('td', null, sevIcon(c.severity)),
        h('td', null, c.text), h('td', { class: 'r' }, h('button', { class: 'btn small', type: 'button' }, 'Investigate')));
    }))));
    return;
  }
  const body = h('div');
  v.appendChild(body);
  body.appendChild(loadingLine());
  let d;
  try { d = await api('incident', { at: p.at, win: p.win || 900000, door: p.door || '', device: p.device || '' }); }
  catch (e) { clear(body); body.appendChild(h('div', { class: 'err-box' }, e.message)); return; }
  clear(body);
  const refDay = fmtTs(d.at).slice(0, 10);
  const winLabel = (INC_WINDOWS.find(([w]) => w === d.win) || [0, `± ${Math.round(d.win / 60000)} min`])[1];
  const findingsCard = h('div', { class: 'card', style: { marginBottom: '14px' } },
    h('div', { class: 'card-head' }, h('h2', null, 'What stands out'), h('span', { class: 'spacer' }),
      h('a', { class: 'btn small', href: hashFor('logs', null, { from: d.from, to: d.to }) }, 'All logs in this window'),
      h('a', { class: 'btn small', href: hashFor('access', null, { from: d.from, to: d.to }) }, 'Doors & gates in this window'),
      h('button', { class: 'btn small', type: 'button', onclick: () => {
        const lines = [`Incident around ${fmtTs(d.at)} ${tzShort()} (${winLabel})${d.focus_name ? ' — ' + d.focus_name : ''}`, ...d.findings.map(f => `- ${fmtFinding(f, refDay)}`)];
        navigator.clipboard.writeText(lines.join('\n')).then(() => toast('Findings copied'));
      } }, 'Copy findings')),
    h('div', { class: 'muted', style: { fontSize: '12.5px', marginBottom: '8px' } },
      `Around ${fmtTs(d.at, { sec: false })} ${tzShort()} ${winLabel}`, d.focus_name ? ` · focus: ${d.focus_name}` : ' · whole system',
      d.devices.length ? ' · related devices: ' : '', d.devices.map((x, i) => [i ? ', ' : '', devLink(x)])),
    d.findings.length ? h('div', { class: 'findings' }, d.findings.map(f => h('div', { class: 'finding' }, sevIcon(f.severity), h('div', null, fmtFinding(f, refDay)))))
      : emptyState('Nothing unusual found', 'Widen the window or pick a focus.'));
  body.appendChild(findingsCard);
  const detail = h('div', { class: 'card hidden', style: { marginBottom: '14px' } });
  const tl = IncidentTimeline(d, {
    onZoom: (a, b) => go('incident', null, { at: Math.round((a + b) / 2), win: Math.max(60000, Math.round((b - a) / 2)), door: d.door || '', device: d.device || '' }),
    onPick: item => {
      detail.classList.remove('hidden'); clear(detail);
      const ts = item.ts || (item.ev && item.ev.ts);
      const w0 = ts - 60000, w1 = ts + (item.span || 0) + 60000;
      if (item.type === 'activity') {
        append(detail, [h('h3', null, `${item.device.name} at ${fmtTs(ts).slice(11)}`),
          h('div', { class: 'row', style: { marginTop: '8px' } }, h('a', { class: 'btn small', href: hashFor('device', item.device.id, { from: ts, to: ts + item.span }) }, 'Its log lines in this slice'),
            h('a', { class: 'btn small', href: hashFor('logs', null, { from: w0, to: w1 }) }, 'All logs ± 1 min'))]);
      } else {
        const e = item.ev;
        append(detail, [h('div', { class: 'row' }, item.type === 'status' ? h('b', null, (e.device || {}).name || e.extra.name) : evBadge(e), h('b', null, item.type === 'status' ? e.detail : evMain(e)), h('span', { class: 'muted' }, fmtTs(e.ts))),
          e.extra && e.extra.resolved ? h('div', { class: 'muted', style: { marginTop: '4px' } }, e.extra.resolved) : null,
          h('div', { class: 'row', style: { marginTop: '8px' } },
            h('a', { class: 'btn small', href: hashFor('access', null, { at: e.ts, win: 60000 }) }, 'Doors & gates ± 1 min'),
            h('a', { class: 'btn small', href: hashFor('logs', null, { from: w0, to: w1 }) }, 'All logs ± 1 min'),
            e.device ? h('a', { class: 'btn small', href: hashFor('device', e.device.id, { from: w0, to: w1 }) }, 'Device logs ± 1 min') : null)]);
      }
    } });
  S.cleanup.push(() => tl.destroy());
  body.appendChild(h('div', { class: 'card', style: { marginBottom: '14px' } }, h('div', { class: 'card-head' }, h('h2', null, 'Timeline'),
    h('span', { class: 'muted', style: { fontSize: '12px' } }, 'hover for details · click a mark to dig in · drag to zoom')), tl.el));
  body.appendChild(detail);
  const section = (title, sub, content) => h('div', { class: 'card', style: { marginBottom: '14px' } }, h('h2', null, title), sub ? h('div', { class: 'muted', style: { fontSize: '12.5px', margin: '2px 0 8px' } }, sub) : null, content);
  if (d.gate) {
    const g = d.gate;
    body.appendChild(section('Gate decisions and what the hub did', g.normal ? `Normally ${Math.round(100 * g.normal.ratio)} % of granted entries here make the hub pulse a relay.` : null,
      g.decisions.length ? h('table', { class: 'tbl' }, h('tbody', null, g.decisions.map(e => h('tr', { class: e.no_effect ? 'row-bad' : '' },
        h('td', { class: 'num nowrap muted' }, fmtTs(e.ts).slice(11)), h('td', null, evBadge(e)), h('td', null, h('b', null, evMain(e)), evSub(e)),
        h('td', { class: 'nowrap' }, !e.relay_known ? h('span', { class: 'faint' }, 'relay history not in bundle') : e.effect_count ? `✓ ${e.effect_count} relay pulse${e.effect_count > 1 ? 's' : ''}`
          : e.already_open != null ? h('span', { class: 'muted', title: 'No pulse of its own: the door/gate had just been opened by another trigger (exit button after a badge, plate re-read in the cool-down…)' },
            e.already_open >= 0 ? `already opened ${Math.round(e.already_open / 1000)} s before` : 'opened by a simultaneous trigger')
          : e.result === 'granted' ? h('b', { class: 'deny-reason' }, '✕ no relay pulse') : '—'))))) : h('div', { class: 'muted' }, 'No access decision in this window.')));
  }
  const st = d.statuses.filter(x => x.focus || !d.devices.length);
  if (st.length) body.appendChild(section('Connection & firmware status', 'What the Access controller reported about each device. Hubs that share a name are matched to the right one from their attached devices.',
    h('table', { class: 'tbl' }, h('tbody', null, st.map(e => h('tr', null, h('td', { class: 'num nowrap muted' }, fmtTs(e.ts).slice(11)),
      h('td', null, e.device ? devLink(e.device) : h('span', null, e.extra.name, h('span', { class: 'faint' }, ' (ambiguous)'))), h('td', { class: e.method === 'bad' ? 'deny-reason' : '' }, e.detail),
      h('td', { class: 'faint', style: { fontSize: '12px' } }, e.extra.resolved || '')))))));
  if (d.device_events.length) body.appendChild(section('Warnings, errors and state changes mentioning these devices', `${d.device_events.length} log lines — click one to open it in its file.`,
    h('div', { class: 'ev-list' }, d.device_events.slice(0, 200).map(r0 => h('a', { class: 'ev-line', href: hashFor('files', r0.file_id, { line: r0.line }) },
      h('span', { class: 'num muted' }, fmtTs(r0.ts).slice(11)), levelBadge(r0.level, r0.flags), h('span', { class: 'faint nowrap' }, (S.meta.devices.find(x => x.id === r0.for_device) || {}).name || ''),
      h('span', { class: 'mono ev-txt' }, r0.text))))));
  if (d.spikes.length) body.appendChild(section('Unusual activity elsewhere', 'Sources with far more warnings or errors in this window than in the hours before it.',
    h('table', { class: 'tbl' }, h('thead', null, h('tr', null, h('th', null, 'Source'), h('th', { class: 'r' }, 'In window'), h('th', { class: 'r' }, 'Usual'), h('th', { class: 'r' }, 'Ratio'))),
      h('tbody', null, d.spikes.map(sp => h('tr', { class: 'click', onclick: () => go('logs', null, { srcs: sp.src, from: d.from, to: d.to, levels: sp.level === 'errors' ? '6,7' : '5' }) },
        h('td', null, h('span', { class: 'app-tag' }, appLabel(sp.app)), ' ', sp.source), h('td', { class: 'r num' }, `${fmtN(sp.count)} ${sp.level}`),
        h('td', { class: 'r num muted' }, sp.expected), h('td', { class: 'r num' }, sp.ratio ? sp.ratio + '×' : 'new')))))));
  if (d.patterns.length) body.appendChild(section('Error patterns seen for the first time', 'Messages (numbers and IDs folded) whose first appearance in the bundle falls in this window.',
    h('table', { class: 'tbl' }, h('tbody', null, d.patterns.map(pt => h('tr', null, h('td', { class: 'num nowrap muted' }, fmtTs(pt.first_ts).slice(11)), h('td', null, levelBadge(pt.level, 0)),
      h('td', null, h('div', { class: 'mono sig-tmpl' }, pt.template), h('div', { class: 'faint', style: { fontSize: '11.5px' } }, pt.source)), h('td', { class: 'r num' }, fmtN(pt.n))))))));
  if (d.system.lines.length || d.system.reboots.length) body.appendChild(section('System events', 'Service restarts, link changes, memory pressure and reboots on the console.',
    h('div', { class: 'ev-list' }, d.system.reboots.map(rb => h('div', { class: 'ev-line' }, h('span', { class: 'num muted' }, fmtTs(rb.ts).slice(11)), h('b', null, rb.kind), h('span', null, rb.text))),
      d.system.lines.map(r0 => h('a', { class: 'ev-line', href: hashFor('files', r0.file_id, { line: r0.line }) }, h('span', { class: 'num muted' }, fmtTs(r0.ts).slice(11)), levelBadge(r0.level, r0.flags), h('span', { class: 'mono ev-txt' }, r0.text))))));
  if (d.other_doors.length) body.appendChild(section('All doors & gates in this window', null,
    h('table', { class: 'tbl' }, h('thead', null, h('tr', null, h('th', null, 'Door / gate'), h('th', { class: 'r' }, 'Granted'), h('th', { class: 'r' }, 'Denied'), h('th', { class: 'r' }, 'Relay pulses'), h('th', null, 'Last event'))),
      h('tbody', null, d.other_doors.map(o => h('tr', { class: 'click' + (o.door === d.door ? ' row-focus' : ''), onclick: () => go('access', null, { door: o.door, from: d.from, to: d.to }) },
        h('td', null, o.door), h('td', { class: 'r num' }, o.granted), h('td', { class: 'r num' }, o.denied), h('td', { class: 'r num' }, o.pulses), h('td', { class: 'num muted' }, fmtTs(o.last).slice(11))))))));
};

VIEWS.updates = async (main) => {
  const v = h('div', { class: 'view', style: { maxWidth: '900px' } });
  main.appendChild(v);
  async function draw(force) {
    clear(v);
    v.appendChild(loadingLine());
    const st = await loadVersion(force) || S.update;
    clear(v);
    const modeText = {
      managed: 'Installed with the one-line installer (or the Docker image): new versions install in place and the previous one is kept.',
      git: 'Running from a git clone: updates fast-forward to the release tag.',
      pip: 'Installed with pip / pipx: updates run pip install --upgrade.',
      manual: 'Running from a copy that cannot replace itself.',
    }[st.mode] || st.mode;
    append(v, [h('div', { class: 'view-head' }, h('div', null, h('h1', null, 'Version & updates'),
      h('div', { class: 'sub' }, 'Releases come from ', h('a', { href: `https://github.com/${st.repo}/releases`, target: '_blank', rel: 'noopener' }, 'github.com/' + st.repo))))]);
    const latest = st.latest;
    const card = h('div', { class: 'card', style: { marginBottom: '14px' } },
      h('div', { class: 'row', style: { marginBottom: '10px' } },
        h('div', null, h('div', { class: 'muted', style: { fontSize: '12px' } }, 'Installed'), h('div', { style: { fontSize: '22px', fontWeight: 600 } }, 'v' + st.version)),
        h('div', { style: { marginLeft: '28px' } }, h('div', { class: 'muted', style: { fontSize: '12px' } }, 'Latest release'),
          h('div', { style: { fontSize: '22px', fontWeight: 600 } }, latest ? 'v' + latest.version : '—')),
        h('span', { class: 'spacer' }),
        st.update_available ? h('span', { class: 'status warn' }, h('span', { class: 'dot' }), 'Update available')
          : latest ? h('span', { class: 'status good' }, h('span', { class: 'dot' }), 'Up to date') : null),
      h('div', { class: 'muted', style: { marginBottom: '12px' } }, modeText,
        st.last_check ? ` Last checked ${new Date(st.last_check * 1000).toLocaleString()}.` : ''),
      st.error ? h('div', { class: 'err-box', style: { marginBottom: '12px' } }, st.error) : null,
      st.instructions && st.update_available ? h('div', { class: 'err-box', style: { marginBottom: '12px' } }, st.instructions) : null,
      h('div', { class: 'row' },
        st.can_install ? h('button', { class: 'btn primary', type: 'button', onclick: installUpdate }, `Install v${latest.version} and restart`) : null,
        h('button', { class: 'btn', type: 'button', onclick: () => draw(true) }, 'Check now'),
        latest && latest.url ? h('a', { class: 'btn ghost', href: latest.url, target: '_blank', rel: 'noopener' }, 'Release page') : null));
    const settings = h('div', { class: 'card', style: { marginBottom: '14px' } }, h('h2', null, 'Automatic updates'),
      h('div', { style: { display: 'grid', gap: '10px', marginTop: '10px' } },
        h('label', { class: 'switch' }, h('input', { type: 'checkbox', checked: st.check_enabled, onchange: async e => { await apiPost('settings', { check: e.target.checked }); draw(); } }),
          'Check GitHub for new releases (every 6 hours; nothing about you or your bundles is sent)'),
        h('label', { class: 'switch' + (st.mode === 'manual' ? ' faint' : '') }, h('input', { type: 'checkbox', checked: st.auto_update, disabled: st.mode === 'manual' || !st.check_enabled,
          onchange: async e => { await apiPost('settings', { auto_update: e.target.checked }); toast(e.target.checked ? 'New releases will install by themselves' : 'Automatic install off'); draw(); } }),
        'Install new releases automatically and restart (waits until no bundle is being indexed)')));
    append(v, [card, settings]);
    if (latest && latest.notes) {
      v.appendChild(h('div', { class: 'card' }, h('h2', null, `What's new in ${latest.name || latest.tag}`),
        h('div', { class: 'muted', style: { fontSize: '12px', margin: '4px 0 8px' } }, latest.published_at ? 'Published ' + new Date(latest.published_at).toLocaleString() : ''),
        h('div', { class: 'notes' }, latest.notes)));
    }
  }
  await draw(false);
};

function uploadBundle(file, onDone) {
  const bar = h('div', { style: { width: '0%' } });
  const label = h('div', { class: 'muted num', style: { fontSize: '12px', marginTop: '6px' } }, `Uploading ${file.name}…`);
  const box = h('div', { style: { marginTop: '10px' } }, h('div', { class: 'progress' }, bar), label);
  const xhr = new XMLHttpRequest();
  xhr.open('POST', '/api/upload?name=' + encodeURIComponent(file.name));
  xhr.setRequestHeader('Content-Type', 'application/octet-stream');
  xhr.upload.onprogress = e => {
    if (!e.lengthComputable) return;
    const pct = 100 * e.loaded / e.total;
    bar.style.width = pct.toFixed(1) + '%';
    label.textContent = `Uploading ${file.name} — ${fmtBytes(e.loaded)} of ${fmtBytes(e.total)}`;
  };
  xhr.onload = () => {
    let j = {};
    try { j = JSON.parse(xhr.responseText); } catch { /* ignore */ }
    if (xhr.status >= 400 || j.error) { label.textContent = 'Upload failed: ' + (j.error || xhr.status); return; }
    label.textContent = 'Uploaded — indexing…';
    onDone(j);
  };
  xhr.onerror = () => { label.textContent = 'Upload failed (connection lost)'; };
  xhr.send(file);
  return box;
}

// ====================================================================== boot
function applyTheme(t) {
  document.documentElement.dataset.theme = t;
  localStorage.setItem('usx.theme', t);
  $('#theme-toggle').textContent = t === 'dark' ? 'Light theme' : 'Dark theme';
}
document.addEventListener('DOMContentLoaded', async () => {
  document.querySelectorAll('[data-ico]').forEach(el => { el.innerHTML = ICONS[el.dataset.ico] || ''; });
  applyTheme(localStorage.getItem('usx.theme') || 'dark');
  $('#theme-toggle').onclick = () => applyTheme(document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark');
  $('#tz-select').onchange = e => { TZ.mode = e.target.value; localStorage.setItem('usx.tz', TZ.mode); loadMeta().then(route); };
  window.addEventListener('hashchange', route);
  setupUpload();
  const unmaskChk = $('#unmask-toggle');
  unmaskChk.checked = NAMES.on;
  unmaskChk.onchange = () => { NAMES.on = unmaskChk.checked; try { localStorage.setItem('usx.unmask', NAMES.on ? '1' : '0'); } catch { /* ignore */ } route(); };
  loadVersion();
  setInterval(() => loadVersion(), 30 * 60 * 1000);
  await loadMeta();
  if (!location.hash) location.hash = S.meta ? '#/overview' : '#/bundles';
  else route();
});
