"""Doors & gates: who was let in or refused, and what the hubs did about it.

Built from the bundle after indexing, into <bundle>/access.db (rebuilt by itself when this module changes):

  access     UniFi Access decisions ([AccessLog] JSON): granted / denied, person, method, credential, door, reader
  output     hub relays switching (gate operators, door lock, AUX), from DeviceActionChange snapshots
  input      hub inputs changing (door / gate position sensors, exit buttons, emergency inputs)
  unlock     unlock commands Access sent to a door
  lock       door lock state changes pushed to hubs (schedules, lockdown, keep-unlocked)
  call       intercom calls (doorbell): who was rung, answered / missed / rejected / canceled
  automation UniFi OS Alarm Manager automations that ran (camera triggers -> notify / webhook / unlock / sound)

Each relay pulse is linked to the access decision, unlock command or automation that most likely caused it.
"""
from __future__ import annotations

import base64
import json
import os
import re
import sqlite3
import time
from collections import Counter, defaultdict

from . import formats as F

ACCESS_VERSION = '17'
KINDS = ['access', 'output', 'input', 'unlock', 'lock', 'call', 'automation', 'status']
KIND_LABELS = {'access': 'Access decisions', 'output': 'Relays (gate / lock / AUX)', 'input': 'Sensors & buttons',
               'unlock': 'Unlock commands', 'lock': 'Lock state', 'call': 'Intercom calls', 'automation': 'Automations'}
METHOD_LABELS = {
    'LICENSEPLATE': 'License plate', 'NFC': 'NFC card', 'PIN_CODE': 'PIN', 'FACE': 'Face', 'QR_CODE': 'QR code',
    'MOBILE_BUTTON': 'Mobile app (button)', 'MOBILE_TAP': 'Mobile app (tap)', 'MOBILE_SHAKE': 'Mobile app (shake)',
    'REX': 'Exit button (REX)', 'REMOTE_THROUGH_UAH': 'Remote unlock', 'REMOTE': 'Remote unlock',
    'TOUCH_PASS': 'Touch Pass', 'APPLE_PASS': 'Apple Wallet', 'GOOGLE_PASS': 'Google Wallet', 'FINGERPRINT': 'Fingerprint',
    'DOORBELL': 'Intercom', 'CALL': 'Intercom call', 'BUTTON': 'Button', 'EMERGENCY': 'Emergency',
}
ACTION_LABELS = {'protect:notify': 'notification', 'protect:webhook': 'webhook', 'protect:unlock.send': 'UNLOCK',
                 'protect:sound.audioFile': 'play sound', 'protect:siren': 'siren', 'protect:alarm': 'alarm',
                 'protect:light': 'light', 'protect:recording': 'record', 'protect:ptz': 'PTZ preset'}

_TS_LINE = re.compile(r'^\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d')
_ACCESSLOG = re.compile(r'\[AccessLog\] (\{.*\})\s*$')
_ACTION = re.compile(r'\[DeviceActionChange\] deviceId=(\w+), data=(\{.*\})\s*$')
_UNLOCK = re.compile(r'Unlock door ([0-9a-f-]{36}) successfully(?: controlCmd=(\S*))?(?: direction=(\S*))?')
_LOCKSYNC = re.compile(r'syncDeviceLockToDevice:(\{.*\})\s*$')
_BELL_PUSH = re.compile(r'push doorbell to priorityReceivers: \[(.*?)\], is hw: (\w+), is uid: (\w+) \((.*?)\)', re.S)
_BELL_REQ = re.compile(r'push doorbell: (\w+) to tier \((\d+)\)')
_BELL_RESP = re.compile(r'response doorbell, id: (\w+), reason: ([a-z ]+), source: ([^,\n]*)')
_AUTO_OK = re.compile(r'Automation executed successfully alarm_id="([0-9a-f-]+)" succeeded=\[(.*?)\]')
_AUTO_FAIL = re.compile(r'Automation execution failed alarm_id="([0-9a-f-]+)" failed=\[(.*?)\]')
_AUTO_ACTFAIL = re.compile(r'Failed to execute automation action alarm_id="([0-9a-f-]+)" action_id=(\S+)(?: status=(\d+))?(?: url=(\S+))?')
_AUTO_SEEN = re.compile(r'Processed automation events source=(\w+) event_ids=\[(.*?)\].*?matched=(\d+)')
_STATUS = re.compile(r'StatusChange (.+?): (\w+) ==> (\w+)')
ROUTINE_STATES = {'provisioning', 'managed_connected', 'checking_upgrade'}
BAD_STATES = {'managed_not_connected', 'managed_offline', 'offline', 'not_connected', 'disconnected'}
STATE_LABELS = {'managed_connected': 'connected', 'managed_not_connected': 'not connected', 'managed_offline': 'offline',
                'offline': 'offline', 'managed_by_others_online': 'managed by another console',
                'provisioning': 'provisioning', 'checking_upgrade': 'checking for update', 'upgrading': 'updating',
                'adopting': 'adopting', 'rebooting': 'rebooting', 'not_connected': 'not connected',
                'installing_upgrade': 'installing firmware update'}
_UUID = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')


def norm_id(v) -> str:
    return re.sub(r'[^0-9a-fA-F]', '', str(v or '')).lower()


class Context:
    """Names for doors, people, devices, hub ports and automations."""

    def __init__(self, bundle):
        self.b = bundle
        self.doors: dict[str, str] = {}
        self.people: dict[str, dict] = {}
        self.dev_by_key: dict[str, int] = {}
        self.hub_ports: dict[str, dict[int, dict]] = {}
        self.hub_door: dict[str, str] = {}
        self.autos: dict[str, dict] = {}
        self._doors()
        self._people()
        self._devices()
        self._hub_configs()
        self._automations()

    def _doors(self):
        def walk(x):
            if isinstance(x, dict):
                if x.get('location_type') and x.get('unique_id') and x.get('name'):
                    self.doors[x['unique_id']] = x['name']
                for v in x.values():
                    walk(v)
            elif isinstance(x, list):
                for v in x:
                    walk(v)
        walk(self.b.read_json('unifi-access/data/topology.json') or [])

    def _people(self):
        # names kept in clear text somewhere in the bundle win over the masked copies
        directory = self.b.names()
        for ident, name in directory['ids'].items():
            self.people[ident] = {'name': name, 'type': 'user', 'real': True}
        self.rooms = dict(directory['rooms'])
        for u in self.b.read_json('unifi-protect/nvr/ulpUsers.json') or []:
            name = (u.get('fullName') or ' '.join(x for x in (u.get('firstName'), u.get('lastName')) if x)).strip()
            if name:
                for k in (u.get('ulpId'), u.get('id')):
                    if k and k not in self.people:
                        self.people[k] = {'name': name, 'type': 'user'}
        for v in self.b.read_json('unifi-access/data/visitors.json') or []:
            name = ' '.join(x for x in (v.get('first_name'), v.get('last_name')) if x).strip()
            if v.get('id') and name:
                if v['id'] in self.people:
                    self.people[v['id']]['type'] = 'visitor'
                else:
                    self.people[v['id']] = {'name': name, 'type': 'visitor'}

    def _devices(self):
        self.dev_by_name: dict[str, list[int]] = defaultdict(list)
        for d in self.b.devices.values():
            an = (d['info'].get('facets', {}).get('access') or {}).get('name')
            for nm in {an, d['name']} - {None, ''}:
                if d['id'] not in self.dev_by_name[nm]:
                    self.dev_by_name[nm].append(d['id'])
            keys = [d['mac']] + list(d['info'].get('extra_macs', []))
            keys += [v for v in d['info'].get('ids', {}).values() if isinstance(v, str)]
            for k in keys:
                if norm_id(k):
                    self.dev_by_key[norm_id(k)] = d['id']

    def device(self, key):
        return self.dev_by_key.get(norm_id(key)) if key else None

    def _hub_configs(self):
        """device_<id>_configs.json inside hub support files: port -> door, port settings."""
        for f in self.b.files.values():
            if f['kind'] != 'file' or not re.match(r'device_\w+_configs\.json$', f['name']) or not f.get('device_id'):
                continue
            dev = self.b.devices.get(f['device_id'])
            data = self.b.read_json(f['vpath'])
            if not dev or not isinstance(data, dict):
                continue
            ports = {}
            for p in data.get('port_settings') or []:
                cfg = {}
                raw = p.get('configs')
                if isinstance(raw, str):
                    try:
                        cfg = json.loads(base64.b64decode(raw + '=' * (-len(raw) % 4)))
                    except (ValueError, TypeError):
                        cfg = {}
                elif isinstance(raw, dict):
                    cfg = raw
                if p.get('port_number') is not None:
                    keys = set(cfg)
                    role = 'gate' if any(k.startswith(('gate_', 'oper', 'driveway', 'aux_')) for k in keys) else \
                        'door' if any(k.startswith('door_') for k in keys) else None
                    ports[int(p['port_number'])] = {'location_id': p.get('location_id'), 'config': cfg, 'role': role,
                                                    'door': self.doors.get(p.get('location_id'))}
            if ports:
                self.hub_ports[norm_id(dev['mac'])] = ports
                if len(ports) == 1:
                    only = next(iter(ports.values()))
                    self.hub_door[norm_id(dev['mac'])] = (only['door'], only['location_id'])

    def _automations(self):
        for a in self.b.read_json('unifi-protect/nvr/externalAutomations.json') or []:
            if not isinstance(a, dict) or not a.get('id'):
                continue
            cams = []
            for vals in ((a.get('scope') or {}).get('data') or {}).values():
                for v in vals if isinstance(vals, list) else []:
                    did = self.device(str(v).split(':')[0])
                    if did and did not in cams:
                        cams.append(did)
            self.autos[a['id']] = {
                'title': a.get('title') or a['id'],
                'triggers': sorted({t.get('id') for g in a.get('triggers_data') or [] for t in g if t.get('id')}),
                'actions': sorted({x.get('id') for g in a.get('actions_data') or [] for x in g if x.get('id')}),
                'cameras': cams,
            }

    def person(self, pid, fallback=None):
        p = self.people.get(pid or '')
        if p:
            return p['name'], p['type']
        return (fallback or None), None

    def port_for_channel(self, hub_key, channel_port, role):
        ports = self.hub_ports.get(hub_key) or {}
        if channel_port is not None and channel_port in ports:
            return ports[channel_port]
        if role:
            for p in ports.values():
                if p.get('role') == role:
                    return p
        if len(ports) == 1:
            return next(iter(ports.values()))
        return None

    def door_for_channel(self, hub_key, channel_port, role=None):
        p = self.port_for_channel(hub_key, channel_port, role)
        return (p['door'], p['location_id']) if p else (None, None)


# ---------------------------------------------------------------------- hub channels
def channel_info(action: str):
    """'output_d3_lock_relay' -> (kind, port, label, family)."""
    a = action.lower()
    m = re.match(r'(input|output)_(?:d(\d+)_)?(.+)$', a)
    if not m:
        return None
    io, port, name = m.group(1), m.group(2), m.group(3)
    port = int(port) if port else None
    labels = {
        'oper1_relay': ('Gate operator 1', 'gate'), 'oper2_relay': ('Gate operator 2', 'gate'),
        'lock_relay': ('Lock relay', 'lock'), 'door_lock_relay': ('Door lock relay', 'lock'),
        'aux_relay': ('AUX relay', 'aux'), 'dps': ('Door position sensor', 'dps'),
        'door_dps': ('Door position sensor', 'dps'), 'gate_dps': ('Gate position sensor', 'dps'),
        'button': ('Exit button', 'button'), 'door_button': ('Door button', 'button'),
        'gate_button': ('Gate button', 'button'), 'rex': ('Exit button (REX)', 'button'),
        'emer': ('Emergency input', 'emergency'), 'hw_emer': ('Emergency input (hardware)', 'emergency'),
        'sw_emer': ('Emergency (software)', 'emergency'), 'bell': ('Doorbell button', 'button'),
        'siren': ('Siren output', 'alarm'), 'alarm': ('Alarm output', 'alarm'),
    }
    label, fam = labels.get(name, (name.replace('_', ' '), 'other'))
    if port is not None:
        label = f'{label} (port {port})'
    role = 'gate' if (name.startswith(('oper', 'gate_')) or name == 'aux_relay') else \
        'door' if name.startswith('door_') else None
    return ('output' if io == 'output' else 'input'), port, label, fam, role


def input_verb(fam: str, value: str) -> str:
    on = str(value).lower() in ('on', 'true', '1', 'open', 'active')
    if fam == 'dps':
        return 'open' if on else 'closed'
    if fam == 'button':
        return 'pressed' if on else 'released'
    if fam == 'emergency':
        return 'ACTIVE' if on else 'cleared'
    return 'on' if on else 'off'


# ---------------------------------------------------------------------- reading
class Builder:
    def __init__(self, bundle):
        self.b = bundle
        self.ctx = Context(bundle)
        self._status_occ: dict = {}
        self.events: list[dict] = []
        self.seen: set = set()
        self.snapshots: list[tuple] = []
        self.locks: list[tuple] = []
        self.calls: dict[str, dict] = {}
        self.auto_seen: list[tuple] = []
        self.coverage: dict[str, list] = defaultdict(lambda: [None, None, 0])

    def files(self):
        for f in self.b.files.values():
            if f['kind'] != 'file' or f.get('dup_of') or f.get('ctype') not in ('log', 'text'):
                continue
            vp = f['vpath']
            if vp.startswith('unifi-access/') and '/devices/' not in vp and vp.endswith('.log'):
                yield f
            elif re.match(r'unifi-core/uos-agent\.log', vp):
                yield f

    def records(self, f):
        """(line_no, ts_ms, text) for each timestamped record, continuation lines joined."""
        p = self.b.content_path(f)
        if not p or not os.path.exists(p):
            return
        ctx = F.Ctx(int(self.b.meta.get('capture_us') or time.time() * 1e6))
        conv = F.TzConverter(f.get('tz') or self.b.console_tz)
        order = F.fmt_order(f.get('fmt'))
        cur = None
        with open(p, 'rb') as fh:
            for n, raw in enumerate(fh, 1):
                text = F.clean_line(raw)
                if _TS_LINE.match(text) or (text[:1] == '{' and '"time' in text[:200]):
                    r = F.match_timestamp(text, order, ctx)
                    if r:
                        if cur:
                            yield cur
                        us = conv.to_utc(r[2]) if r[1] == 'naive' else r[2]
                        cur = [n, us // 1000, text]
                        continue
                if cur is not None and len(cur[2]) < 200_000:
                    cur[2] += '\n' + text
        if cur:
            yield cur

    def add(self, ev: dict, dedupe_key=None):
        if dedupe_key is not None:
            if dedupe_key in self.seen:
                return
            self.seen.add(dedupe_key)
        self.events.append(ev)
        c = self.coverage[ev['kind']]
        c[0] = ev['ts'] if c[0] is None else min(c[0], ev['ts'])
        c[1] = ev['ts'] if c[1] is None else max(c[1], ev['ts'])
        c[2] += 1

    def run(self):
        for f in self.files():
            for line, ts, text in self.records(f):
                if '[AccessLog] {' in text:
                    self.access(f, line, ts, text)
                elif 'DeviceActionChange' in text:
                    m = _ACTION.search(text)
                    if m:
                        self.snapshots.append((norm_id(m.group(1)), ts, m.group(2), f['id'], line))
                elif 'Unlock door' in text:
                    self.unlock(f, line, ts, text)
                elif 'syncDeviceLockToDevice' in text:
                    m = _LOCKSYNC.search(text)
                    if m:
                        self.locks.append((ts, m.group(1), f['id'], line))
                elif 'StatusChange' in text:
                    self.status(f, line, ts, text)
                elif 'doorbell' in text:
                    self.doorbell(f, line, ts, text)
                elif 'utomation' in text:
                    self.automation(f, line, ts, text)
        self.io_transitions()
        self.resolve_status()
        self.lock_changes()
        self.finish_calls()
        self.correlate()
        self.events.sort(key=lambda e: (e['ts'], KINDS.index(e['kind'])))
        return self.events

    # -- device status (Access controller's view of each device) -------------
    def status(self, f, line, ts, text):
        m = _STATUS.search(text.split('\n', 1)[0])
        if not m:
            return
        name, frm, to = m.group(1).strip(), m.group(2), m.group(3)
        if frm in ROUTINE_STATES and to in ROUTINE_STATES:
            return                       # config sync cycling, every few seconds on every device
        key = (f['id'], ts // 1000, m.group(0))
        occ = self._status_occ.get(key, 0)
        self._status_occ[key] = occ + 1
        cands = self.ctx.dev_by_name.get(name, [])
        self.add({'ts': ts, 'kind': 'status', 'result': STATE_LABELS.get(to, to), 'channel': None,
                  'method': 'bad' if to in BAD_STATES else ('recovered' if frm in BAD_STATES else
                                                             'upgrade' if 'upgrade' in to else 'other'),
                  'device_id': cands[0] if len(cands) == 1 else None, 'door': None, 'location_id': None,
                  'person': None, 'detail': f'{STATE_LABELS.get(frm, frm)} → {STATE_LABELS.get(to, to)}',
                  'extra': {'name': name, 'from': frm, 'to': to, 'candidates': cands},
                  'file_id': f['id'], 'line': line}, dedupe_key=('status', ts // 1000, m.group(0), occ))

    def resolve_status(self):
        """Hubs often share a name ("UA Hub Gate"). Work out which one a status line was about: when every hub of
        that name logged the same change it was all of them; otherwise the hub whose attached reader or intercom
        changed state within 10 s is the one."""
        evs = [e for e in self.events if e['kind'] == 'status']
        hub_of = {}
        for d in self.b.devices.values():
            hd = self.ctx.device(d['info'].get('hub_id'))
            if hd and hd != d['id']:
                hub_of[d['id']] = hd
        cls = lambda e: e['method'] if e['method'] in ('bad', 'recovered', 'upgrade') else 'other'
        groups = defaultdict(list)
        for e in evs:
            if e['device_id'] is None and len(e['extra']['candidates']) > 1:
                x = e['extra']
                groups[(e['ts'] // 1000, x['name'], x['from'], x['to'])].append(e)
        for items in groups.values():
            cands = items[0]['extra']['candidates']
            if len(items) >= len(cands):
                for e, c in zip(items, cands):
                    e['device_id'] = c
                    e['extra']['resolved'] = 'every device with this name logged the same change'
                continue
            votes = Counter()
            who = {}
            for o in evs:
                if o['device_id'] and abs(o['ts'] - items[0]['ts']) <= 10_000 and cls(o) == cls(items[0]):
                    h = hub_of.get(o['device_id'])
                    if h in cands:
                        votes[h] += 1
                        who[h] = o['device_id']
            if votes:
                best = votes.most_common(1)[0][0]
                taken = {best}
                items[0]['device_id'] = best
                dev = self.b.devices.get(who[best]) or {}
                items[0]['extra']['resolved'] = f"inferred: {dev.get('name', 'an attached device')} changed state at the same time"
                for e in items[1:]:
                    rest = [c for c in cands if c not in taken]
                    if rest:
                        e['device_id'] = rest[0]
                        taken.add(rest[0])
        # follow-up lines of the same outage: the hub whose last known state is this line's "from" state
        state: dict[int, str] = {}
        for e in sorted(evs, key=lambda x: x['ts']):
            x = e['extra']
            if e['device_id'] is not None:
                state[e['device_id']] = x['to']
                continue
            cands = x['candidates']
            if len(cands) < 2:
                continue
            match = [c for c in cands if state.get(c, 'managed_connected') == x['from']]
            if len(match) == 1:
                e['device_id'] = match[0]
                x['resolved'] = 'inferred: continues that hub\'s previous state change'
                state[match[0]] = x['to']

    # -- access decisions -------------------------------------------------
    def access(self, f, line, ts, text):
        m = _ACCESSLOG.search(text.split('\n', 1)[0])
        if not m:
            return
        raw = m.group(1)
        try:
            d = json.loads(raw)
        except ValueError:
            return
        t = F.parse_time_value(d.get('time') or '', F.Ctx(int(self.b.meta.get('capture_us') or 0) or 1))
        if t and t[0] == 'aware':
            ts = t[1] // 1000
        granted = 'grant' in (d.get('result') or '').lower()
        name, ptype = self.ctx.person(d.get('user_id'), d.get('user_name'))
        name_source = 'id' if (self.ctx.people.get(d.get('user_id') or '') or {}).get('real') else None
        mk = d.get('user_name') or ''
        if name_source is None and re.fullmatch(r'[^*]{4}\*{3}[^*]{4}|[^*]{2}\*{3}[^*]{2}', mk):
            # the access log keeps 8 letters of the name; use it when exactly one known person fits
            hit = self.b.names()['masked'].get(mk)
            if hit:
                name, name_source = hit, 'spelling'
        loc = d.get('location_id')
        hub = norm_id(d.get('hub_device_id'))
        self.add({
            'ts': ts, 'kind': 'access', 'result': 'granted' if granted else 'denied',
            'method': d.get('authentication_type'), 'credential': d.get('authentication_value'),
            'person': name, 'person_id': d.get('user_id'), 'user_type': ptype or d.get('user_type'),
            'door': self.ctx.doors.get(loc) or None, 'location_id': loc,
            'device_id': self.ctx.device(d.get('reader_device_id')) or self.ctx.device(hub),
            'device2_id': self.ctx.device(hub), 'hub': hub, 'channel': None,
            'detail': d.get('reason_msg') or d.get('policy_name'),
            'extra': {'policy': d.get('policy_name'), 'reason': d.get('reason_msg'), 'masked_name': d.get('user_name'),
                      'name_source': name_source,
                      'reader': d.get('reader_device_id'), 'hub': d.get('hub_device_id')},
            'file_id': f['id'], 'line': line,
        }, dedupe_key=('access', raw))

    # -- hub relays and inputs ---------------------------------------------
    def io_transitions(self):
        self.snapshots.sort(key=lambda s: (s[0], s[1], s[4]))
        uniq = []
        seen = set()
        for s in self.snapshots:
            k = (s[0], s[1], s[2])
            if k not in seen:
                seen.add(k)
                uniq.append(s)
        state: dict[tuple, str] = {}
        pending_on: dict[tuple, dict] = {}
        for hub, ts, payload, fid, line in uniq:
            try:
                data = json.loads(payload)
            except ValueError:
                continue
            for a in data.get('actions') or []:
                action, value = a.get('action'), str(a.get('value'))
                if not action:
                    continue
                key = (hub, action)
                prev = state.get(key)
                state[key] = value
                if prev is None or prev == value:
                    if prev is None and value.lower() in ('on', 'true') and action.startswith('output'):
                        pass          # first sight of a relay already on: we do not know when it started
                    continue
                info = channel_info(action)
                if not info:
                    continue
                kind, port, label, fam, role = info
                pinfo = self.ctx.port_for_channel(hub, port, role)
                door, loc = (pinfo['door'], pinfo['location_id']) if pinfo else (None, None)
                m_op = re.match(r'output_(oper\d)_relay', action)
                if m_op and pinfo and pinfo['config'].get(f'{m_op.group(1)}_action'):
                    label = f"{label} — {pinfo['config'][m_op.group(1) + '_action']}"
                on = value.lower() in ('on', 'true', '1')
                if kind == 'output':
                    if on:
                        ev = {'ts': ts, 'kind': 'output', 'result': 'on', 'channel': label, 'method': fam,
                              'door': door, 'location_id': loc, 'device_id': self.ctx.device(hub), 'hub': hub,
                              'detail': None, 'extra': {'action': action, 'port': port}, 'file_id': fid, 'line': line}
                        pending_on[key] = ev
                        self.add(ev)
                    else:
                        ev = pending_on.pop(key, None)
                        if ev is not None:
                            ev['extra']['duration_ms'] = ts - ev['ts']
                else:
                    verb = input_verb(fam, value)
                    if fam == 'button' and not on:
                        continue
                    self.add({'ts': ts, 'kind': 'input', 'result': verb, 'channel': label, 'method': fam,
                              'door': door, 'location_id': loc, 'device_id': self.ctx.device(hub), 'hub': hub,
                              'detail': None, 'extra': {'action': action, 'port': port, 'value': value},
                              'file_id': fid, 'line': line})

    # -- unlock commands and lock state ------------------------------------
    def unlock(self, f, line, ts, text):
        m = _UNLOCK.search(text)
        if not m:
            return
        loc = m.group(1)
        self.add({'ts': ts, 'kind': 'unlock', 'result': 'sent', 'door': self.ctx.doors.get(loc), 'location_id': loc,
                  'channel': None, 'method': m.group(2) or None,
                  'detail': ' · '.join(x for x in [f'direction {m.group(3)}' if m.group(3) else '',
                                                   f'command {m.group(2)}' if m.group(2) else ''] if x) or None,
                  'extra': {'direction': m.group(3), 'control': m.group(2)}, 'file_id': f['id'], 'line': line},
                 dedupe_key=('unlock', ts // 1000, loc))

    def lock_changes(self):
        last: dict[str, str] = {}
        seen = set()
        for ts, payload, fid, line in sorted(self.locks):
            if (ts, payload) in seen:
                continue
            seen.add((ts, payload))
            try:
                d = json.loads(payload)
            except ValueError:
                continue
            loc = d.get('location_id')
            status = (d.get('door_status') or '').lower()
            sig = f"{status}|{d.get('type')}|{d.get('temp_lock_type')}"
            if not loc or last.get(loc) == sig:
                continue
            first = loc not in last
            last[loc] = sig
            if first and status == 'locked':
                continue          # baseline, not a change
            detail = ' · '.join(x for x in [d.get('type') or '', d.get('temp_lock_type') or '',
                                             'until ' + str(d['schedule_end_time']) if d.get('schedule_end_time') else '']
                                if x) or None
            self.add({'ts': ts, 'kind': 'lock', 'result': status or 'changed', 'door': self.ctx.doors.get(loc),
                      'location_id': loc, 'device_id': self.ctx.device(d.get('device_id')), 'channel': None,
                      'method': d.get('type') or None, 'detail': detail, 'extra': d, 'file_id': fid, 'line': line})

    # -- intercom calls ----------------------------------------------------
    def doorbell(self, f, line, ts, text):
        m = _BELL_PUSH.search(text)
        if m:
            meta = dict(re.findall(r'(\w+): (\S*)', m.group(4)))
            receivers = _UUID.findall(m.group(1))
            self._pending_bell = {'ts': ts, 'caller': meta.get('caller_id'), 'room': meta.get('caller_room'),
                                  'receivers': receivers, 'file_id': f['id'], 'line': line}
            return
        m = _BELL_REQ.search(text)
        if m and getattr(self, '_pending_bell', None):
            rid = m.group(1)
            if rid not in self.calls:
                c = dict(self._pending_bell)
                c['id'] = rid
                c['responses'] = []
                self.calls[rid] = c
            self._pending_bell = None
            return
        m = _BELL_RESP.search(text)
        if m and m.group(1) in self.calls:
            r = (ts, m.group(2).strip(), m.group(3).strip())
            if r not in self.calls[m.group(1)]['responses']:
                self.calls[m.group(1)]['responses'].append(r)

    def finish_calls(self):
        for rid, c in self.calls.items():
            resp = sorted(c['responses'])
            answered = next((r for r in resp if r[1] == 'call answered'), None)
            final = answered or next((r for r in resp if r[1] in ('call rejected', 'call missed')), None) or \
                (resp[0] if resp else None)
            outcome = (final[1].replace('call ', '') if final else 'no answer logged')
            names = [self.ctx.person(u)[0] or u[:8] for u in c['receivers']]
            room = self.ctx.rooms.get(c.get('room') or '')
            by = None
            if answered and answered[2]:
                mm = re.search(r'\(([^;]+);', answered[2])
                by = (mm.group(1) if mm else answered[2])[:60]
            self.add({'ts': c['ts'], 'kind': 'call', 'result': outcome, 'channel': None, 'method': 'call',
                      'device_id': self.ctx.device(c['caller']), 'door': None, 'location_id': None,
                      'person': room or (', '.join(names[:6]) + (f' +{len(names) - 6}' if len(names) > 6 else '')),
                      'detail': (f'answered after {round((answered[0] - c["ts"]) / 1000)} s' if answered else None)
                      or (f'{outcome} after {round((final[0] - c["ts"]) / 1000)} s' if final else None),
                      'extra': {'request_id': rid, 'answered_on': by, 'receivers': c['receivers'], 'room': c['room'],
                                'room_name': room, 'receiver_names': names,
                                'responses': [[r[0], r[1], r[2]] for r in resp]},
                      'file_id': c['file_id'], 'line': c['line']}, dedupe_key=('call', rid))

    # -- automations -------------------------------------------------------
    def automation(self, f, line, ts, text):
        m = _AUTO_SEEN.search(text)
        if m:
            if int(m.group(3)) > 0:
                self.auto_seen.append((ts, m.group(1), re.findall(r'"([^"]+)"', m.group(2))))
            return
        actfail = _AUTO_ACTFAIL.search(text)
        if actfail:          # detail for the "execution failed" summary that follows
            self._actfail = getattr(self, '_actfail', {})
            self._actfail[actfail.group(1)] = {'action': actfail.group(2), 'status': actfail.group(3),
                                               'url': actfail.group(4)}
            return
        ok = _AUTO_OK.search(text)
        bad = _AUTO_FAIL.search(text)
        if not (ok or bad):
            return
        aid = (ok or bad).group(1)
        a = self.ctx.autos.get(aid, {'title': f'automation {aid[:8]}', 'actions': [], 'triggers': [], 'cameras': []})
        if a['triggers'] and all(t.startswith('protect:system.') for t in a['triggers']):
            return            # console notifications (device issue, admin login…), not door or camera triggers
        acts = re.findall(r'"([^"]+)"', (ok or bad).group(2))
        result = 'success' if ok else 'failed'
        detail = ', '.join(ACTION_LABELS.get(x, x) for x in acts)
        failinfo = (getattr(self, '_actfail', {}) or {}).pop(aid, None) if bad else None
        if bad:
            detail = (detail + ' failed') + (f" (HTTP {failinfo['status']})" if failinfo and failinfo.get('status') else '')
        trig = None
        for sts, src, ids in reversed(self.auto_seen[-50:]):
            if 0 <= ts - sts <= 15000:
                trig = {'source': src, 'events': sorted(set(ids))}
                break
        self.add({'ts': ts, 'kind': 'automation', 'result': result, 'channel': None,
                  'method': 'unlock' if any('unlock' in x for x in acts + a['actions']) else 'automation',
                  'device_id': a['cameras'][0] if a['cameras'] else None, 'door': None, 'location_id': None,
                  'person': a['title'], 'detail': detail,
                  'extra': {'automation_id': aid, 'title': a['title'], 'actions': acts, 'configured_actions': a['actions'],
                            'triggers': a['triggers'], 'cameras': a['cameras'], 'trigger_seen': trig,
                            'url': failinfo.get('url') if failinfo else None},
                  'file_id': f['id'], 'line': line}, dedupe_key=('auto', ts // 1000, aid, result, tuple(acts)))

    # -- cause -> effect ---------------------------------------------------
    def correlate(self):
        outputs = sorted((e for e in self.events if e['kind'] == 'output'), key=lambda e: e['ts'])
        by_hub = defaultdict(list)
        for e in outputs:
            by_hub[e.get('hub')].append(e)
        # decisions, unlock commands and automations claim relay pulses first; button presses only claim the rest
        causes = sorted((e for e in self.events if (e['kind'] == 'access' and e['result'] == 'granted')
                         or e['kind'] in ('unlock', 'automation')), key=lambda e: e['ts'])
        causes += sorted((e for e in self.events if e['kind'] == 'input' and e['result'] == 'pressed'),
                         key=lambda e: e['ts'])
        door_hub = {}
        for e in self.events:
            if e['kind'] == 'access' and e.get('location_id') and e.get('hub'):
                door_hub.setdefault(e['location_id'], e['hub'])
        # the exit-button press behind a REX decision is shown inside that decision
        presses = defaultdict(list)
        for e in self.events:
            if e['kind'] == 'input' and e['result'] == 'pressed':
                presses[e.get('hub')].append(e)
        for g in self.events:
            if g['kind'] != 'access' or g.get('method') != 'REX':
                continue
            for b in presses.get(g.get('hub'), []):
                if b.get('cause') is None and -2500 <= b['ts'] - g['ts'] <= 1000 and \
                        (not b.get('location_id') or not g.get('location_id') or b['location_id'] == g['location_id']):
                    b['cause'] = g
                    g.setdefault('effects', []).append(b)
                    break
        # an unlock command follows the decision that granted it
        grants = [e for e in self.events if e['kind'] == 'access' and e['result'] == 'granted']
        by_loc = defaultdict(list)
        for g in grants:
            by_loc[g.get('location_id')].append(g)
        for u in (e for e in self.events if e['kind'] == 'unlock'):
            best = None
            for g in by_loc.get(u.get('location_id'), []):
                if -1000 <= u['ts'] - g['ts'] <= 3000 and (best is None or abs(u['ts'] - g['ts']) < abs(u['ts'] - best['ts'])):
                    best = g
            if best is not None:
                u['cause'] = best
                best.setdefault('effects', []).append(u)
        # a remote / mobile unlock while an intercom call rings or is answered
        for c in (e for e in self.events if e['kind'] == 'call'):
            dev = self.b.devices.get(c.get('device_id')) if c.get('device_id') else None
            hub = norm_id((dev or {}).get('info', {}).get('hub_id'))
            if not hub:
                continue
            for g in grants:
                if g.get('hub') == hub and 0 <= g['ts'] - c['ts'] <= 180_000 and g.get('cause') is None \
                        and str(g.get('method') or '').startswith(('REMOTE', 'MOBILE')):
                    g['cause'] = c
                    c.setdefault('effects', []).append(g)
        # each relay pulse belongs to the NEAREST trigger before it (a pulse fires 0-1 s after its cause), so two
        # triggers a second apart each get their own pulses instead of the first one taking both
        eligible = []
        for c in causes:
            if c.get('cause') is not None and c['kind'] in ('unlock', 'input'):
                continue
            hub = c.get('hub') or door_hub.get(c.get('location_id'))
            if hub:
                eligible.append((hub, c))
        by_hub_causes = defaultdict(list)
        for hub, c in eligible:
            by_hub_causes[hub].append(c)
        for hub, outs in by_hub.items():
            cs = by_hub_causes.get(hub, [])
            if not cs:
                continue
            for o in outs:
                best, best_key = None, None
                for c in cs:
                    dt = o['ts'] - c['ts']
                    if dt < -1500 or dt > 2500:
                        continue
                    if c.get('location_id') and o.get('location_id') and o['location_id'] != c['location_id']:
                        continue
                    # prefer a cause at or before the pulse, then the closest one, then the later one
                    key = (0 if dt >= 0 else 1, abs(dt), -c['ts'])
                    if best_key is None or key < best_key:
                        best, best_key = c, key
                if best is not None:
                    o['cause'] = best
                    best.setdefault('effects', []).append(o)
                    if not o.get('door') and best.get('door'):
                        o['door'], o['location_id'] = best['door'], best.get('location_id')
        # a grant with no pulse of its own is normal when the door/gate pulsed just before (exit button after a badge,
        # plate re-read inside the LPR cool-down, two credentials at once): remember how close that pulse was
        pulses_by_door = defaultdict(list)
        for o in outputs:
            pulses_by_door[o.get('door') or o.get('hub')].append(o['ts'])
        for g in grants:
            if any(x['kind'] == 'output' for x in g.get('effects', [])):
                continue
            near = None
            for t in pulses_by_door.get(g.get('door') or g.get('hub'), []):
                dt = g['ts'] - t
                if -3000 <= dt <= 30_000 and (near is None or abs(dt) < abs(near)):
                    near = dt
            if near is not None:
                g.setdefault('extra', {})['near_pulse_ms'] = near


# ---------------------------------------------------------------------- storage
SCHEMA = """
CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE events(
  id INTEGER PRIMARY KEY, ts INTEGER, kind TEXT, result TEXT, method TEXT, credential TEXT,
  person TEXT, person_id TEXT, user_type TEXT, door TEXT, location_id TEXT,
  device_id INTEGER, device2_id INTEGER, channel TEXT, detail TEXT, extra TEXT,
  cause_id INTEGER, effects TEXT, file_id INTEGER, line INTEGER, search TEXT
);
CREATE INDEX ev_ts ON events(ts);
CREATE INDEX ev_kind ON events(kind, ts);
"""


def build(bundle, path: str, log=lambda *a: None) -> dict:
    t0 = time.time()
    b = Builder(bundle)
    events = b.run()
    for i, e in enumerate(events, 1):
        e['id'] = i
    tmp = path + '.tmp'
    if os.path.exists(tmp):
        os.remove(tmp)
    con = sqlite3.connect(tmp)
    con.executescript(SCHEMA)
    rows = []
    for e in events:
        dev = bundle.devices.get(e.get('device_id')) if e.get('device_id') else None
        search = ' '.join(str(x) for x in (e.get('person'), e.get('credential'), e.get('door'), e.get('detail'),
                                           e.get('channel'), METHOD_LABELS.get(e.get('method') or '', e.get('method')),
                                           dev['name'] if dev else None, e.get('result')) if x).lower()
        rows.append((e['id'], e['ts'], e['kind'], e.get('result'), e.get('method'), e.get('credential'),
                     e.get('person'), e.get('person_id'), e.get('user_type'), e.get('door'), e.get('location_id'),
                     e.get('device_id'), e.get('device2_id'), e.get('channel'), e.get('detail'),
                     json.dumps(e.get('extra') or {}, default=str), e['cause']['id'] if e.get('cause') else None,
                     json.dumps([x['id'] for x in e.get('effects', [])]) if e.get('effects') else None,
                     e.get('file_id'), e.get('line'), search))
    con.executemany(f'INSERT INTO events VALUES ({",".join("?" * 21)})', rows)
    cov = {k: {'from': v[0], 'to': v[1], 'count': v[2]} for k, v in b.coverage.items()}
    meta = {'version': ACCESS_VERSION, 'built_at': int(time.time()), 'seconds': round(time.time() - t0, 2),
            'coverage': json.dumps(cov), 'doors': json.dumps(sorted(set(b.ctx.doors.values()))),
            'hub_ports': json.dumps({k: {str(p): {'door': v['door'], 'config': v['config']} for p, v in ports.items()}
                                     for k, ports in b.ctx.hub_ports.items()}),
            'people': len(b.ctx.people), 'automations': json.dumps(b.ctx.autos)}
    con.executemany('INSERT INTO meta VALUES (?, ?)', [(k, str(v)) for k, v in meta.items()])
    con.commit()
    con.close()
    os.replace(tmp, path)
    log(f'access events: {len(events)} in {meta["seconds"]} s')
    return {'events': len(events), 'coverage': cov}


def ensure(bundle, log=lambda *a: None) -> str | None:
    """Path of an up-to-date access.db for this bundle (built when missing or outdated)."""
    path = os.path.join(bundle.dir, 'access.db')
    try:
        if os.path.exists(path):
            con = sqlite3.connect(f'file:{path}?mode=ro', uri=True)
            v = con.execute("SELECT v FROM meta WHERE k='version'").fetchone()
            con.close()
            if v and v[0] == ACCESS_VERSION:
                return path
        build(bundle, path, log)
        return path
    except (OSError, sqlite3.Error) as e:
        log(f'access events unavailable: {e}')
        return None


# ---------------------------------------------------------------------- queries
CHIPS = {
    'status': ("kind='status'", 'Device status'),
    'granted': ("kind='access' AND result='granted'", 'Granted'),
    'denied': ("kind='access' AND result='denied'", 'Denied'),
    'output': ("kind='output'", 'Relays'),
    'input': ("kind='input'", 'Sensors & buttons'),
    'unlock': ("kind='unlock'", 'Unlock commands'),
    'lock': ("kind='lock'", 'Lock state'),
    'call': ("kind='call'", 'Intercom calls'),
    'automation': ("kind='automation'", 'Automations'),
}
NICE_MS = [1_000, 5_000, 15_000, 60_000, 300_000, 900_000, 1_800_000, 3_600_000, 3 * 3_600_000, 6 * 3_600_000,
           12 * 3_600_000, 86_400_000, 2 * 86_400_000, 7 * 86_400_000]


class AccessDB:
    def __init__(self, bundle, path):
        self.b = bundle
        self.path = path
        self._local = __import__('threading').local()
        con = self.con()
        self.meta = {r[0]: r[1] for r in con.execute('SELECT k, v FROM meta')}

    def con(self):
        c = getattr(self._local, 'con', None)
        if c is None:
            c = sqlite3.connect(f'file:{self.path}?mode=ro', uri=True, check_same_thread=False)
            c.row_factory = sqlite3.Row
            self._local.con = c
            self._all_cons = getattr(self, '_all_cons', []) + [c]
        return c

    def _where(self, p, with_group=True):
        sql, args = [], []
        if p.get('from'):
            sql.append('ts >= ?')
            args.append(int(p['from']))
        if p.get('to'):
            sql.append('ts <= ?')
            args.append(int(p['to']))
        chips = [c for c in (p.get('kinds') or '').split(',') if c in CHIPS]
        if chips:
            sql.append('(' + ' OR '.join(f'({CHIPS[c][0]})' for c in chips) + ')')
        if p.get('door'):
            sql.append('door = ?')
            args.append(p['door'])
        if p.get('device'):
            sql.append('(device_id = ? OR device2_id = ?)')
            args += [int(p['device'])] * 2
        if p.get('method'):
            sql.append('method = ?')
            args.append(p['method'])
        q = (p.get('q') or '').strip().lower()
        for w in q.split()[:6]:
            sql.append('search LIKE ?')
            args.append(f'%{w}%')
        if with_group and p.get('group', '1') == '1' and not q:
            # effects are shown under their cause unless only effect kinds are asked for
            if not chips or any(c in ('granted', 'denied', 'call', 'automation', 'input') for c in chips):
                sql.append('cause_id IS NULL')
        return (' WHERE ' + ' AND '.join(sql)) if sql else '', args

    def brief(self, r) -> dict:
        d = dict(r)
        d['extra'] = json.loads(d.get('extra') or '{}')
        dev = self.b.devices.get(d['device_id']) if d.get('device_id') else None
        dev2 = self.b.devices.get(d['device2_id']) if d.get('device2_id') else None
        d['device'] = {'id': dev['id'], 'name': dev['name'], 'type': dev['type']} if dev else None
        d['device2'] = {'id': dev2['id'], 'name': dev2['name'], 'type': dev2['type']} if dev2 else None
        d['method_label'] = METHOD_LABELS.get(d.get('method') or '', d.get('method'))
        del d['search']
        return d

    def events(self, p) -> dict:
        limit = max(1, min(int(p.get('limit') or 200), 1000))
        where, args = self._where(p)
        asc = p.get('order') == 'asc'
        if p.get('cursor'):
            ts, eid = (int(x) for x in str(p['cursor']).split(':'))
            where += (' AND ' if where else ' WHERE ') + (f'(ts > ? OR (ts = ? AND id > ?))' if asc
                                                         else f'(ts < ? OR (ts = ? AND id < ?))')
            args += [ts, ts, eid]
        order = 'ASC' if asc else 'DESC'
        rows = [self.brief(r) for r in self.con().execute(
            f'SELECT * FROM events{where} ORDER BY ts {order}, id {order} LIMIT ?', args + [limit])]
        ids = {i for r in rows for i in json.loads(r['effects'] or '[]')}
        effects = {}
        if ids:
            for r in self.con().execute(f'SELECT * FROM events WHERE id IN ({",".join("?" * len(ids))})', sorted(ids)):
                effects[r['id']] = self.brief(r)
        causes = {r['cause_id'] for r in rows if r.get('cause_id')}
        cause_rows = {}
        if causes:
            for r in self.con().execute(f'SELECT * FROM events WHERE id IN ({",".join("?" * len(causes))})', sorted(causes)):
                cause_rows[r['id']] = self.brief(r)
        for r in rows:
            r['effects'] = [effects[i] for i in json.loads(r['effects'] or '[]') if i in effects]
            r['cause'] = cause_rows.get(r.get('cause_id'))
        nxt = f"{rows[-1]['ts']}:{rows[-1]['id']}" if len(rows) >= limit else None
        return {'rows': rows, 'next_cursor': nxt}

    def summary(self, p) -> dict:
        con = self.con()
        where, args = self._where(p, with_group=False)
        tot = {f'{k}:{r}': n for k, r, n in con.execute(
            f'SELECT kind, result, COUNT(*) FROM events{where} GROUP BY kind, result', args)}
        reasons = [{'reason': r or 'unknown', 'n': n} for r, n in con.execute(
            f"SELECT detail, COUNT(*) FROM events{where}{' AND' if where else ' WHERE'} kind='access' AND result='denied' "
            f"GROUP BY detail ORDER BY 2 DESC LIMIT 6", args)]
        methods = [{'method': m, 'label': METHOD_LABELS.get(m or '', m), 'granted': g, 'denied': dn} for m, g, dn in con.execute(
            f"SELECT method, SUM(result='granted'), SUM(result='denied') FROM events{where}"
            f"{' AND' if where else ' WHERE'} kind='access' GROUP BY method ORDER BY COUNT(*) DESC", args)]
        doors = [{'door': d, 'granted': g, 'denied': dn, 'pulses': pu} for d, g, dn, pu in con.execute(
            f"SELECT door, SUM(kind='access' AND result='granted'), SUM(kind='access' AND result='denied'), "
            f"SUM(kind='output') FROM events{where}{' AND' if where else ' WHERE'} door IS NOT NULL "
            f"GROUP BY door ORDER BY COUNT(*) DESC LIMIT 14", args)]
        # histogram: [other, granted, denied]
        t0, t1 = p.get('from'), p.get('to')
        if not t0 or not t1:
            lo, hi = con.execute(f'SELECT MIN(ts), MAX(ts) FROM events{where}', args).fetchone()
            t0, t1 = int(t0 or lo or 0), int(t1 or hi or 0)
        t0, t1 = int(t0), max(int(t1), int(t0) + 60_000)
        want = max(20, min(int(p.get('buckets') or 120), 300))
        bucket = next((b for b in NICE_MS if (t1 - t0) / b <= want), NICE_MS[-1])
        t0 = (t0 // bucket) * bucket
        nb = (t1 - t0) // bucket + 1
        counts = [[0, 0, 0] for _ in range(nb)]
        for bi, cls, n in con.execute(
                f"SELECT (ts - ?) / ?, CASE WHEN kind='access' AND result='denied' THEN 2 WHEN kind='access' THEN 1 "
                f"ELSE 0 END, COUNT(*) FROM events{where} GROUP BY 1, 2", [t0, bucket] + args):
            if 0 <= bi < nb:
                counts[bi][cls] += n
        hist = {'t0': t0, 'bucket_ms': bucket, 'counts': counts, 'total': sum(map(sum, counts)),
                'by_class': {'other': sum(c[0] for c in counts), 'granted': sum(c[1] for c in counts),
                             'denied': sum(c[2] for c in counts)}}
        return {'totals': tot, 'reasons': reasons, 'methods': methods, 'doors': doors, 'hist': hist}

    def info(self) -> dict:
        con = self.con()
        doors = [{'door': d, 'n': n} for d, n in con.execute(
            'SELECT door, COUNT(*) FROM events WHERE door IS NOT NULL GROUP BY door ORDER BY door')]
        devs = []
        for did, n in con.execute('SELECT device_id, COUNT(*) FROM events WHERE device_id IS NOT NULL GROUP BY device_id '
                                  'UNION ALL SELECT device2_id, COUNT(*) FROM events WHERE device2_id IS NOT NULL GROUP BY device2_id'):
            d = self.b.devices.get(did)
            if d and not any(x['id'] == did for x in devs):
                devs.append({'id': did, 'name': d['name'], 'type': d['type'], 'n': n})
        devs.sort(key=lambda x: x['name'].lower())
        kinds = {f'{k}:{r}': n for k, r, n in con.execute('SELECT kind, result, COUNT(*) FROM events GROUP BY 1, 2')}
        span = con.execute('SELECT MIN(ts), MAX(ts), COUNT(*) FROM events').fetchone()
        return {'coverage': json.loads(self.meta.get('coverage') or '{}'), 'doors': doors, 'devices': devs,
                'kinds': kinds, 'chips': {k: v[1] for k, v in CHIPS.items()}, 'ts_min': span[0], 'ts_max': span[1],
                'count': span[2], 'methods': METHOD_LABELS, 'masked_names': True}

    def event(self, eid: int) -> dict:
        con = self.con()
        r = con.execute('SELECT * FROM events WHERE id = ?', (eid,)).fetchone()
        if r is None:
            raise KeyError(eid)
        ev = self.brief(r)
        ids = json.loads(r['effects'] or '[]')
        ev['effects'] = [self.brief(x) for x in con.execute(
            f'SELECT * FROM events WHERE id IN ({",".join("?" * len(ids))}) ORDER BY ts', ids)] if ids else []
        ev['cause'] = self.brief(con.execute('SELECT * FROM events WHERE id = ?', (r['cause_id'],)).fetchone()) \
            if r['cause_id'] else None
        near = con.execute('SELECT * FROM events WHERE ts BETWEEN ? AND ? AND id != ? ORDER BY ts LIMIT 60',
                           (r['ts'] - 30_000, r['ts'] + 30_000, eid)).fetchall()
        ev['nearby'] = [self.brief(x) for x in near]
        f = self.b.files.get(r['file_id'])
        ev['source'] = {'file_id': r['file_id'], 'line': r['line'], 'vpath': f['vpath'] if f else None, 'lines': []}
        if f:
            try:
                start = max(1, r['line'] - 10)
                got = self.b.file_lines(r['file_id'], start, 40)
                ev['source'].update(first_line=start, lines=got['lines'], total=got['total'])
            except Exception:
                pass
        # the raw record behind this event and behind everything linked to it, in time order
        chain = ([ev['cause']] if ev['cause'] else []) + [ev] + ev['effects']
        raw = []
        for x in sorted(chain, key=lambda c: (c['ts'], c['id'])):
            raw.append({'event': {k: x.get(k) for k in ('id', 'ts', 'kind', 'result', 'channel', 'person', 'door', 'method',
                                                        'method_label', 'credential', 'cause_id', 'extra', 'device')},
                        'file_id': x.get('file_id'), 'line': x.get('line'),
                        'vpath': (self.b.files.get(x.get('file_id')) or {}).get('vpath'),
                        'lines': self.record_lines(x.get('file_id'), x.get('line')), 'self': x['id'] == eid})
        ev['raw_chain'] = raw
        return ev

    _TS = re.compile(r'^\s*(\d{4}-\d\d-\d\d[T ]\d\d:\d\d|\{"|[A-Z][a-z]{2} [A-Z][a-z]{2} +\d)')

    def record_lines(self, file_id, line, limit=40):
        """The record starting at this line: the line itself plus its continuation lines."""
        if not file_id or not line:
            return []
        try:
            lines = self.b.file_lines(file_id, line, limit)['lines']
        except Exception:
            return []
        out = lines[:1]
        for ln in lines[1:]:
            if self._TS.match(ln):
                break
            out.append(ln)
        return out
