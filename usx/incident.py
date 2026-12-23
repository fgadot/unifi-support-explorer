"""Incidents: everything that happened around a moment, and what stands out.

investigate()  one moment (+/- a window), optionally focused on a door/gate or a device:
               findings first, then the evidence behind each one.
candidates()   scans the whole bundle for moments worth a look (gates that did not move, devices that dropped
               off, bursts of denials, error spikes, console restarts).
"""
from __future__ import annotations

import json
import re
import statistics
from collections import Counter, defaultdict

from . import query as Q

MIN = 60_000
SYSTEM_Q = ('"link is down" OR "link is up" OR "main process exited" OR "failed with result" OR "out of memory" '
            'OR oom OR segfault OR watchdog OR "starting up" OR "shutting down" OR restarting OR rebooting')
STATE_Q = ('offline OR disconnected OR "not connected" OR timeout OR unreachable OR reboot* OR restart* OR '
           'upgrade OR "lost connection" OR provisioning OR adopt*')


def _fmt_span(ms: int) -> str:
    s = round(ms / 1000)
    if s < 90:
        return f'{s} s'
    m = round(s / 60)
    return f'{m} min' if m < 120 else f'{m // 60} h {m % 60:02d} min'


class Investigation:
    def __init__(self, bundle, at: int, win: int, door: str | None = None, device: int | None = None):
        self.b = bundle
        self.at = int(at)
        self.win = max(MIN, min(int(win), 12 * 3_600_000))
        self.w0, self.w1 = self.at - self.win, self.at + self.win
        self.door = door or None
        self.device = int(device) if device else None
        try:
            self.acc = bundle.access()
        except Exception:
            self.acc = None
        self.findings: list[dict] = []

    # ------------------------------------------------------------------ focus
    def related_devices(self) -> list[int]:
        devs: list[int] = []

        def add(d):
            if d and d in self.b.devices and d not in devs:
                devs.append(d)
        hubs = set()
        if self.device:
            add(self.device)
            d = self.b.devices[self.device]
            if d['type'] == 'access-hub':
                hubs.add(self.device)
            hid = d['info'].get('hub_id')
            for o in self.b.devices.values():
                if hid and (o['info'].get('ids', {}).get('access_id') == hid or o['mac'].lower() == str(hid).lower()):
                    hubs.add(o['id'])
        if self.door and self.acc:
            for did, d2 in self.acc.con().execute(
                    "SELECT device_id, device2_id FROM events WHERE door = ? AND kind IN ('access', 'output', 'input') "
                    "GROUP BY device_id, device2_id", (self.door,)):
                for x in (did, d2):
                    if x and self.b.devices.get(x, {}).get('type') == 'access-hub':
                        hubs.add(x)
                    add(x)
        for h in sorted(hubs):
            add(h)
            hid = self.b.devices[h]['info'].get('ids', {}).get('access_id') or self.b.devices[h]['mac'].lower()
            for o in self.b.devices.values():
                if str(o['info'].get('hub_id') or '').lower() == str(hid).lower():
                    add(o['id'])
        return devs[:12]

    # ------------------------------------------------------------------ evidence
    def relay_coverage(self):
        if not self.acc:
            return None
        cov = json.loads(self.acc.meta.get('coverage') or '{}').get('output')
        return (cov['from'], cov['to']) if cov and cov.get('count') else None

    def gate(self, devs):
        """Access decisions at the focus door / hubs and whether a relay followed."""
        if not self.acc:
            return None
        hubs = [d for d in devs if self.b.devices[d]['type'] == 'access-hub']
        where, args = [], []
        if self.door:
            where.append('door = ?')
            args.append(self.door)
        if hubs:
            where.append(f'(device2_id IN ({",".join("?" * len(hubs))}) OR device_id IN ({",".join("?" * len(hubs))}))')
            args += hubs + hubs
        if not where:
            return None
        rows = self.acc.con().execute(
            f"SELECT * FROM events WHERE kind = 'access' AND ts BETWEEN ? AND ? AND ({' OR '.join(where)}) ORDER BY ts",
            [self.w0, self.w1] + args).fetchall()
        cov = self.relay_coverage()
        out = []
        for r in rows:
            e = self.acc.brief(r)
            effects = json.loads(r['effects'] or '[]')
            covered = bool(cov and cov[0] <= r['ts'] <= cov[1])
            own = [x for x in effects]
            e['effect_count'] = len(own)
            e['relay_known'] = covered
            near = e['extra'].get('near_pulse_ms')
            e['already_open'] = near if (r['result'] == 'granted' and not own and near is not None) else None
            e['no_effect'] = covered and r['result'] == 'granted' and not own and near is None
            out.append(e)
        # how often grants at this door normally make the hub move (inside the relay coverage)
        normal = None
        if cov:
            q = self.acc.con().execute(
                f"SELECT COUNT(*), SUM(effects IS NOT NULL OR json_extract(extra, '$.near_pulse_ms') IS NOT NULL) "
                f"FROM events WHERE kind='access' AND result='granted' "
                f"AND ts BETWEEN ? AND ? AND ({' OR '.join(where)})", [cov[0], cov[1]] + args).fetchone()
            if q and q[0]:
                normal = {'grants': q[0], 'with_effect': q[1] or 0, 'ratio': (q[1] or 0) / q[0]}
        relays = []
        if hubs or self.door:
            rw, ra = [], []
            if self.door:
                rw.append('door = ?')
                ra.append(self.door)
            if hubs:
                rw.append(f'device_id IN ({",".join("?" * len(hubs))})')
                ra += hubs
            relays = [self.acc.brief(r) for r in self.acc.con().execute(
                f"SELECT * FROM events WHERE kind IN ('output', 'input', 'unlock') AND ts BETWEEN ? AND ? "
                f"AND ({' OR '.join(rw)}) ORDER BY ts LIMIT 2000", [self.w0, self.w1] + ra)]
        return {'decisions': out, 'normal': normal, 'relay_coverage': cov, 'relays': relays}

    def lanes(self, devs, buckets=120):
        lanes = []
        for d in devs:
            h = self.b.histogram({'device': d, 'from': self.w0, 'to': self.w1, 'buckets': buckets, 'dterms': 'mac,id'})
            base = self.b.histogram({'device': d, 'from': self.w0 - 6 * 2 * self.win, 'to': self.w0, 'buckets': 60,
                                     'dterms': 'mac,id'})
            dev = self.b.devices[d]
            lanes.append({'device': {'id': d, 'name': dev['name'], 'type': dev['type']}, 'hist': h,
                          'baseline_per_min': base['total'] / max(1, (12 * self.win) / MIN)})
        return lanes

    def silences(self, lanes):
        out = []
        for ln in lanes:
            h = ln['hist']
            bms = h['bucket_ms']
            per_bucket = ln['baseline_per_min'] * bms / MIN
            if per_bucket < 2 and sum(map(sum, h['counts'])) < 20:
                continue          # too quiet normally to call a gap meaningful
            best = (0, None, None)
            run_start = None
            for i, c in enumerate(h['counts'] + [[1, 0, 0]]):
                if sum(c) == 0:
                    if run_start is None:
                        run_start = i
                else:
                    if run_start is not None and i - run_start > best[0]:
                        best = (i - run_start, run_start, i)
                    run_start = None
            n, a, b_ = best
            if n and n * bms >= max(5 * MIN, 3 * bms):
                t0, t1 = h['t0'] + a * bms, h['t0'] + b_ * bms
                out.append({'device': ln['device'], 'from': t0, 'to': t1, 'minutes': round((t1 - t0) / MIN),
                            'normal_per_min': round(ln['baseline_per_min'], 1)})
        return out

    def device_events(self, devs):
        rows, seen = [], set()
        for d in devs:
            for p in ({'levels': '5,6,7'}, {'q': STATE_Q}):
                res = self.b.search({'device': d, 'from': self.w0, 'to': self.w1, 'limit': 120, 'order': 'asc',
                                     'dterms': 'mac,id', **p})
                for r in res['rows']:
                    if r['rid'] in seen:
                        continue
                    seen.add(r['rid'])
                    r['for_device'] = d
                    r['text'] = r['text'].split('\n', 1)[0][:400]
                    rows.append(r)
        rows.sort(key=lambda r: (r['ts'] or 0))
        return rows[:400]

    def statuses(self, devs):
        if not self.acc:
            return []
        rows = self.acc.con().execute(
            "SELECT * FROM events WHERE kind = 'status' AND ts BETWEEN ? AND ? ORDER BY ts", (self.w0, self.w1)).fetchall()
        out = []
        for r in rows:
            e = self.acc.brief(r)
            cands = e['extra'].get('candidates') or []
            e['focus'] = bool((e['device_id'] and e['device_id'] in devs) or (not e['device_id'] and set(cands) & set(devs)))
            out.append(e)
        return out

    def other_doors(self):
        if not self.acc:
            return []
        return [{'door': d, 'granted': g or 0, 'denied': dn or 0, 'pulses': p or 0, 'last': last} for d, g, dn, p, last in
                self.acc.con().execute(
                    "SELECT door, SUM(kind='access' AND result='granted'), SUM(kind='access' AND result='denied'), "
                    "SUM(kind='output'), MAX(ts) FROM events WHERE ts BETWEEN ? AND ? AND door IS NOT NULL "
                    "GROUP BY door ORDER BY COUNT(*) DESC", (self.w0, self.w1))]

    def spikes(self):
        """Sources with far more warnings/errors in the window than in the hours before it."""
        con = self.b.con()
        span = self.w1 - self.w0
        base_span = min(12 * 3_600_000, 8 * span)
        lo, hi = Q.rid_for_ms(self.w0), Q.rid_for_ms(self.w1, high=True)
        blo = Q.rid_for_ms(self.w0 - base_span)
        now = Counter()
        before = Counter()
        for src, lvl, n in con.execute('SELECT src, level >= 6, COUNT(*) FROM records INDEXED BY rec_level '
                                       'WHERE level >= 5 AND rid BETWEEN ? AND ? GROUP BY src, level >= 6', (lo, hi)):
            now[(src, lvl)] += n
        for src, lvl, n in con.execute('SELECT src, level >= 6, COUNT(*) FROM records INDEXED BY rec_level '
                                       'WHERE level >= 5 AND rid BETWEEN ? AND ? GROUP BY src, level >= 6', (blo, lo - 1)):
            before[(src, lvl)] += n
        out = []
        for (src, is_err), n in now.items():
            if (self.b.sources.get(src) or {}).get('app') == 'device':
                continue
            exp = before[(src, is_err)] * span / base_span
            ratio = n / exp if exp else None
            if n >= 5 and (ratio is None or ratio >= 3):
                s = self.b.sources.get(src) or {}
                out.append({'src': src, 'source': s.get('label'), 'app': s.get('app'), 'level': 'errors' if is_err else 'warnings',
                            'count': n, 'expected': round(exp, 1), 'ratio': round(ratio, 1) if ratio else None})
        out.sort(key=lambda x: (-(x['ratio'] or 999), -x['count']))
        return out[:20]

    def new_patterns(self):
        rows = self.b.con().execute(
            'SELECT * FROM signatures WHERE first_ts BETWEEN ? AND ? ORDER BY level DESC, n DESC LIMIT 25',
            (self.w0, self.w1)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            s = self.b.sources.get(d['src']) or {}
            out.append({'template': d['template'], 'n': d['n'], 'level': d['level'], 'first_ts': d['first_ts'],
                        'last_ts': d['last_ts'], 'source': s.get('label'), 'app': s.get('app'),
                        'sample_rid': str(d['sample_rid']) if d['sample_rid'] is not None else None, 'src': d['src']})
        return out

    def system_events(self):
        res = self.b.search({'q': SYSTEM_Q, 'apps': 'system,core', 'from': self.w0, 'to': self.w1, 'limit': 80,
                             'order': 'asc'})
        for r in res['rows']:
            r['text'] = r['text'].split('\n', 1)[0][:300]
        reboots = [r for r in self.b._reboots() if r.get('ts') and self.w0 <= r['ts'] <= self.w1]
        return {'lines': res['rows'], 'reboots': reboots}

    # ------------------------------------------------------------------ findings
    def add(self, severity, text, ref=None, times=None):
        """text may hold {t0}, {t1}… tokens; the UI formats them (times = {'t0': ms, …}) in the chosen time zone."""
        self.findings.append({'severity': severity, 'text': text, 'ref': ref, 'times': times or {}})

    @staticmethod
    def outages(statuses):
        """Status lines -> per device: lost-connection intervals and firmware updates."""
        per = defaultdict(list)
        for s in statuses:
            if not s['focus']:
                continue
            key = (s['device'] or {}).get('name') or s['extra'].get('name')
            per[key].append(s)
        out = []
        for name, items in per.items():
            down = None
            for s in items:
                to = s['extra'].get('to')
                label = s['detail'].split(' → ')
                if s['method'] == 'bad' and down is None:
                    down = {'device': name, 'from': s['ts'], 'to': None, 'path': label[:2],
                            'resolved': s['extra'].get('resolved'), 'ambiguous': not s['device']}
                elif down is not None:
                    if label[-1] != down['path'][-1]:
                        down['path'].append(label[-1])
                    if to == 'managed_connected':
                        down['to'] = s['ts']
                        out.append(down)
                        down = None
                if s['method'] == 'upgrade':
                    out.append({'device': name, 'from': s['ts'], 'to': None, 'upgrade': True, 'path': label,
                                'resolved': s['extra'].get('resolved'), 'ambiguous': not s['device']})
            if down is not None:
                out.append(down)
        return sorted(out, key=lambda o: o['from'])

    def run(self) -> dict:
        devs = self.related_devices()
        gate = self.gate(devs)
        lanes = self.lanes(devs) if devs else []
        silences = self.silences(lanes)
        dev_events = self.device_events(devs) if devs else []
        statuses = self.statuses(devs)
        spikes = self.spikes()
        patterns = self.new_patterns()
        system = self.system_events()
        others = self.other_doors()
        focus_name = self.door or (self.b.devices[self.device]['name'] if self.device else None)

        # 1. the gate did not move
        if gate:
            cov = gate['relay_coverage']
            if not cov or cov[0] > self.w1 or cov[1] < self.w0:
                self.add('info', 'This bundle has no hub relay history for this time (the console keeps about a day of '
                                 'it), so it cannot show whether gates moved. Use a support file captured soon after the incident.',
                         {'section': 'gate'})
            missed = [d for d in gate['decisions'] if d['no_effect']]
            grants = [d for d in gate['decisions'] if d['result'] == 'granted' and d['relay_known']]
            if missed:
                normal = gate['normal']
                tail = f" (normally {round(100 * normal['ratio'])} % of grants here make the hub move)" if normal else ''
                when = 'at {t0}' if len(missed) == 1 else 'between {t0} and {t1}'
                self.add('bad', f"{len(missed)} of {len(grants)} granted entries{' at ' + focus_name if focus_name else ''} "
                                f"produced no relay pulse, {when}{tail}.",
                         {'section': 'gate', 'ts': missed[0]['ts']}, {'t0': missed[0]['ts'], 't1': missed[-1]['ts']})
            elif grants:
                self.add('good', f"All {len(grants)} granted entries in the window made the hub pulse its relays.",
                         {'section': 'gate'})
            denied = [d for d in gate['decisions'] if d['result'] == 'denied']
            if len(denied) >= 3:
                reasons = Counter(d['detail'] or 'unknown' for d in denied).most_common(2)
                self.add('warn', f"{len(denied)} denied attempts — " + ', '.join(f'{r} ({n})' for r, n in reasons) + '.',
                         {'section': 'gate'})
            if gate['decisions'] == [] and focus_name:
                self.add('warn', f'No access decision was logged for {focus_name} in this window.', {'section': 'gate'})
        # 2. devices that dropped off or went quiet
        by_dev = defaultdict(list)
        for o in self.outages(statuses):
            by_dev[o['device']].append(o)
        for name, items in by_dev.items():
            ups = [o for o in items if o.get('upgrade')]
            downs = [o for o in items if not o.get('upgrade')]
            note = ' (two hubs share this name; not sure which)' if any(o['ambiguous'] for o in items) else \
                (f" — {items[0]['resolved']}" if items[0].get('resolved') else '')
            if ups:
                self.add('warn', f"{name} started a firmware update at {{t0}}{note}.", {'section': 'status', 'ts': ups[0]['from']},
                         {'t0': ups[0]['from']})
            if downs:
                times, parts = {}, []
                for i, o in enumerate(downs[:4]):
                    times[f't{2 * i}'] = o['from']
                    if o['to']:
                        times[f't{2 * i + 1}'] = o['to']
                        parts.append(f"{{t{2 * i}}} → back {{t{2 * i + 1}}} ({_fmt_span(o['to'] - o['from'])}, "
                                     f"{' → '.join(o['path'])[:80]})")
                    else:
                        parts.append(f"{{t{2 * i}}} → not back within the window ({' → '.join(o['path'])[:80]})")
                self.add('bad', f"{name} lost its connection to the Access controller {len(downs)}×: " + '; '.join(parts) + f"{note}.",
                         {'section': 'status', 'ts': downs[0]['from']}, times)
        if not devs:
            down = [x for x in statuses if x['method'] == 'bad']
            if down:
                names = sorted({(x['device'] or {}).get('name') or x['extra'].get('name') for x in down})
                self.add('bad', f"{len(names)} Access device{'s' if len(names) > 1 else ''} lost their connection to the controller "
                                f"between {{t0}} and {{t1}}: {', '.join(names[:6])}{' …' if len(names) > 6 else ''}.",
                         {'section': 'status', 'ts': down[0]['ts']}, {'t0': down[0]['ts'], 't1': down[-1]['ts']})
        for g in silences:
            self.add('bad', f"{g['device']['name']} went silent from {{t0}} to {{t1}} ({g['minutes']} min) — no log line "
                            f"mentions it, though it normally appears about {g['normal_per_min']} times a minute.",
                     {'section': 'lanes', 'ts': g['from']}, {'t0': g['from'], 't1': g['to']})
        errs = [r for r in dev_events if r['level'] >= 6]
        if errs:
            by = Counter(self.b.devices[r['for_device']]['name'] for r in errs)
            self.add('warn', 'Errors mentioning the focus devices: ' + ', '.join(f'{n} for {k}' for k, n in by.most_common(4)) + '.',
                     {'section': 'device'})
        # 3. the rest of the system
        for sp in spikes[:5]:
            how = f"{sp['ratio']}× the usual rate" if sp['ratio'] else 'none in the hours before'
            self.add('warn', f"{sp['source']}: {sp['count']} {sp['level']} ({how}).", {'section': 'spikes', 'src': sp['src']})
        if patterns:
            self.add('warn', f"{len(patterns)} error pattern{'s' if len(patterns) > 1 else ''} appeared for the first time "
                             f"in this window — e.g. “{patterns[0]['template'][:120]}”.", {'section': 'patterns'})
        for r in system['reboots']:
            txt = re.sub(r'^Experience an? ', '', r['text']).strip()
            self.add('bad', f"Console {r['kind']} at {{t0}}: {txt[:220]}", {'section': 'system', 'ts': r['ts']}, {'t0': r['ts']})
        if system['lines']:
            self.add('info', f"{len(system['lines'])} system events (service restarts, link changes…) in the window.",
                     {'section': 'system'})
        if focus_name and others:
            fine = [o for o in others if o['door'] != self.door and o['pulses']]
            if fine and gate and any(d['no_effect'] for d in gate['decisions']):
                self.add('info', 'Other gates kept working meanwhile: ' + ', '.join(o['door'] for o in fine[:4]) + '.',
                         {'section': 'others'})
        order = {'bad': 0, 'warn': 1, 'info': 2, 'good': 3}
        self.findings.sort(key=lambda f: order.get(f['severity'], 9))
        everything = self.b.histogram({'from': self.w0, 'to': self.w1, 'buckets': 120})
        return {
            'at': self.at, 'win': self.win, 'from': self.w0, 'to': self.w1, 'door': self.door, 'device': self.device,
            'all_hist': everything,
            'focus_name': focus_name, 'devices': [{'id': d, 'name': self.b.devices[d]['name'], 'type': self.b.devices[d]['type']}
                                                  for d in devs],
            'findings': self.findings, 'gate': gate, 'lanes': lanes, 'silences': silences, 'device_events': dev_events,
            'statuses': statuses, 'spikes': spikes, 'patterns': patterns, 'system': system, 'other_doors': others,
        }


def investigate(bundle, at, win=15 * MIN, door=None, device=None) -> dict:
    return Investigation(bundle, at, win, door, device).run()


# ---------------------------------------------------------------------- automatic candidates
def candidates(bundle, limit=60) -> list[dict]:
    out = []
    try:
        acc = bundle.access()
    except Exception:
        acc = None
    if acc:
        con = acc.con()
        cov = json.loads(acc.meta.get('coverage') or '{}').get('output')
        # gates that granted entry but did not move (only where relay history exists)
        if cov and cov.get('count'):
            rows = con.execute(
                "SELECT door, ts, (effects IS NOT NULL OR json_extract(extra, '$.near_pulse_ms') IS NOT NULL) "
                "FROM events WHERE kind='access' AND result='granted' "
                "AND door IS NOT NULL AND ts BETWEEN ? AND ? ORDER BY door, ts", (cov['from'], cov['to'])).fetchall()
            by_door = defaultdict(list)
            for door, ts, eff in rows:
                by_door[door].append((ts, eff))
            for door, seq in by_door.items():
                ratio = sum(e for _, e in seq) / len(seq)
                if ratio < 0.6 or len(seq) < 10:
                    continue      # this door does not normally pulse a relay we can see
                run = []
                for ts, eff in seq + [(None, 1)]:
                    if not eff:
                        run.append(ts)
                        continue
                    if len(run) >= 2 or (run and ratio > 0.97):
                        out.append({'kind': 'gate_no_action', 'severity': 'bad', 'from': run[0], 'to': run[-1],
                                    'door': door, 'device': None, 'count': len(run),
                                    'text': f"{door}: {len(run)} granted entr{'ies' if len(run) > 1 else 'y'} without a relay pulse "
                                            f"(normally {round(100 * ratio)} % pulse)"})
                    run = []
        # devices dropping off (Access controller status)
        rows = con.execute("SELECT ts, device_id, detail, extra FROM events WHERE kind='status' AND method='bad' ORDER BY ts").fetchall()
        groups = []
        for ts, dev, detail, extra in rows:
            x = json.loads(extra)
            name = bundle.devices.get(dev, {}).get('name') if dev else x.get('name')
            if groups and ts - groups[-1]['to'] <= 5 * MIN:
                g = groups[-1]
                g['to'] = ts
                g['names'].add(name)
                g['devs'].add(dev)
            else:
                groups.append({'from': ts, 'to': ts, 'names': {name}, 'devs': {dev}})
        for g in groups:
            names = sorted(n for n in g['names'] if n)
            single = [d for d in g['devs'] if d]
            out.append({'kind': 'device_offline', 'severity': 'bad' if len(names) <= 3 else 'warn', 'from': g['from'],
                        'to': g['to'], 'door': None, 'device': single[0] if len(single) == 1 else None, 'count': len(names),
                        'text': (f"{', '.join(names[:3])} lost connection to the Access controller" if len(names) <= 3
                                 else f"{len(names)} Access devices lost connection together (controller or network event)")})
        # bursts of denials at one door
        rows = con.execute("SELECT door, ts, detail FROM events WHERE kind='access' AND result='denied' AND door IS NOT NULL "
                           "ORDER BY door, ts").fetchall()
        by_door = defaultdict(list)
        for door, ts, detail in rows:
            by_door[door].append((ts, detail))
        for door, seq in by_door.items():
            i = 0
            while i < len(seq):
                j = i
                while j + 1 < len(seq) and seq[j + 1][0] - seq[i][0] <= 5 * MIN:
                    j += 1
                if j - i + 1 >= 6:
                    reason = Counter(d for _, d in seq[i:j + 1]).most_common(1)[0][0]
                    last = out[-1] if out else None
                    if last and last['kind'] == 'denied_burst' and last['door'] == door and seq[i][0] - last['to'] <= 60 * MIN:
                        last['to'] = seq[j][0]
                        last['count'] += j - i + 1
                        last['text'] = f"{door}: {last['count']} denials in bursts ({reason or 'no reason given'})"
                    else:
                        out.append({'kind': 'denied_burst', 'severity': 'info', 'from': seq[i][0], 'to': seq[j][0], 'door': door,
                                    'device': None, 'count': j - i + 1,
                                    'text': f"{door}: {j - i + 1} denials within 5 min ({reason or 'no reason given'})"})
                    i = j + 1
                else:
                    i += 1
    # error spikes across the bundle (hourly)
    console_srcs = [s for s, v in bundle.sources.items() if v.get('app') != 'device']
    hours = defaultdict(int)
    if console_srcs:
        for hour, n in bundle.con().execute(
                f'SELECT hour, SUM(n) FROM hist WHERE level >= 6 AND src IN ({",".join("?" * len(console_srcs))}) '
                f'GROUP BY hour', console_srcs):
            hours[hour] = n
    ordered = sorted(hours.items())
    for k, (hour, n) in enumerate(ordered):
        prev = [v for h, v in ordered[max(0, k - 48):k] if hour - 24 <= h < hour]
        if len(prev) < 12:
            continue                     # not enough history before this hour to call it unusual
        # busy daytime hours are not spikes: compare with the same hour a day earlier as well
        med = max(1.0, statistics.median(prev), hours.get(hour - 24, 0), hours.get(hour - 1, 0) / 2)
        if True:
            if n >= max(100, 5 * med):
                top = bundle.con().execute(
                    f'SELECT src, SUM(n) FROM hist WHERE hour = ? AND level >= 6 AND src IN ({",".join("?" * len(console_srcs))}) '
                    f'GROUP BY src ORDER BY 2 DESC LIMIT 2', [hour] + console_srcs).fetchall()
                names = [(bundle.sources.get(s) or {}).get('label') or '?' for s, _ in top]
                out.append({'kind': 'error_spike', 'severity': 'warn', 'from': hour * 3_600_000, 'to': hour * 3_600_000 + 3_599_999,
                            'door': None, 'device': None, 'count': n,
                            'text': f"{n:,} errors in one hour ({round(n / med)}× the usual) — mostly {', '.join(names)}"})
    for r in bundle._reboots():
        if r.get('ts'):
            out.append({'kind': 'reboot', 'severity': 'warn', 'from': r['ts'], 'to': r['ts'], 'door': None, 'device': None,
                        'count': 1, 'text': f"Console {r['kind']}: {r['text'][:120]}"})
    # keep the noisy kinds to their most significant entries so drop-offs and missed gates stay visible
    keep = []
    for kind, cap in (('denied_burst', 12), ('error_spike', 10)):
        items = sorted((c for c in out if c['kind'] == kind), key=lambda c: -c['count'])
        keep += items[:cap]
    keep += [c for c in out if c['kind'] not in ('denied_burst', 'error_spike')]
    keep.sort(key=lambda c: -c['from'])
    return keep[:limit]
