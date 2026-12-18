"""Device registry: every device known to the bundle, merged by MAC address.

Sources: the console identity files, Protect device JSON (cameras, speakers, ...),
the Access topology, UniFi OS device discovery logs, the ARP table and the
per-device support archives shipped inside the bundle.
"""
from __future__ import annotations

import json
import os
import re
from collections import Counter

MAC_RX = re.compile(r'^[0-9A-Fa-f]{12}$')
TYPE_ORDER = ['console', 'gateway', 'switch', 'access-point', 'camera', 'doorbell', 'intercom',
              'access-reader', 'access-hub', 'speaker', 'chime', 'light', 'sensor', 'viewer',
              'bridge', 'lock', 'third-party-camera', 'other']
TYPE_LABELS = {
    'console': 'Console', 'gateway': 'Gateway', 'switch': 'Switch', 'access-point': 'Access point',
    'camera': 'Camera', 'doorbell': 'Doorbell', 'intercom': 'Intercom', 'access-reader': 'Access reader',
    'access-hub': 'Access hub', 'speaker': 'Speaker', 'chime': 'Chime', 'light': 'Light', 'sensor': 'Sensor',
    'viewer': 'Viewer', 'bridge': 'Bridge', 'lock': 'Lock', 'third-party-camera': 'Third-party camera',
    'other': 'Other',
}


def norm_mac(v) -> str | None:
    if not v or not isinstance(v, str):
        return None
    m = re.sub(r'[^0-9A-Fa-f]', '', v)
    return m.upper() if len(m) == 12 else None


def mac_colon(mac: str) -> str:
    return ':'.join(mac[i:i + 2] for i in range(0, 12, 2))


class Registry:
    def __init__(self, nodes: list[dict], cache_dir: str):
        self.nodes = nodes
        self.cache_dir = cache_dir
        self.by_vpath = {n['vpath']: n for n in nodes if n['kind'] == 'file'}
        self.devs: dict[str, dict] = {}

    # -- reading -----------------------------------------------------------
    def _path(self, n):
        return os.path.join(self.cache_dir, n['blob']) if n.get('blob') else n.get('disk_path')

    def read_text(self, vpath, limit=64 * 1024 * 1024):
        n = self.by_vpath.get(vpath)
        if not n or not self._path(n):
            return None
        try:
            with open(self._path(n), 'rb') as fh:
                return fh.read(limit).decode('utf-8', 'replace')
        except OSError:
            return None

    def read_json(self, vpath):
        t = self.read_text(vpath)
        if t is None:
            return None
        try:
            return json.loads(t)
        except ValueError:
            return None

    # -- merging -----------------------------------------------------------
    def dev(self, mac: str) -> dict:
        d = self.devs.get(mac)
        if d is None:
            d = {'mac': mac, 'facets': {}, 'names': [], 'ids': {}, 'sources': set()}
            self.devs[mac] = d
        return d

    @staticmethod
    def _add_name(d, name):
        if name and isinstance(name, str) and name.strip() and name not in d['names']:
            d['names'].append(name.strip())

    # -- builders ----------------------------------------------------------
    def build(self):
        self._console()
        self._protect()
        self._access()
        self._discovery()
        self._arp()
        self._archives()
        return self.finalise()

    def _console(self):
        sysid = {}
        t = self.read_text('system/system-id.txt') or ''
        for line in t.splitlines():
            if '=' in line:
                k, v = line.split('=', 1)
                sysid[k.strip()] = v.strip()
        hal = {}
        for line in (self.read_text('system/kernel/ubnthal.system.info') or '').splitlines():
            if '=' in line:
                k, v = line.split('=', 1)
                hal[k.strip()] = v.strip()
        nvr = self.read_json('unifi-protect/nvr/nvr.json') or {}
        basic = self.read_json('unifi-core/basicInfo.json') or {}
        mac = norm_mac(sysid.get('board.serialno')) or norm_mac(hal.get('serialno')) or norm_mac(nvr.get('mac'))
        if not mac:
            return
        d = self.dev(mac)
        d['type'] = 'console'
        d['console'] = True
        d['model'] = hal.get('shortname') or nvr.get('type') or sysid.get('board.shortname')
        d['market'] = sysid.get('board.name') or nvr.get('marketName')
        d['ip'] = nvr.get('host')
        d['firmware'] = (self.read_text('system/system-version') or '').strip() or None
        d['state'] = 'CONNECTED'
        self._add_name(d, nvr.get('name'))
        self._add_name(d, sysid.get('board.name'))
        d['facets']['system'] = {'system-id': sysid, 'ubnthal': hal}
        if nvr:
            d['facets']['protect'] = nvr
        if basic:
            d['facets']['unifi-os'] = basic.get('summary', basic)
        d['sources'].add('console')

    def _protect(self):
        for vpath, n in self.by_vpath.items():
            if not vpath.startswith('unifi-protect/') or not vpath.endswith('.json') or n.get('archive_root'):
                continue
            if vpath.endswith('nvr/nvr.json'):
                continue
            data = self.read_json(vpath)
            if not isinstance(data, list) or not data or not isinstance(data[0], dict) or 'mac' not in data[0]:
                continue
            for obj in data:
                mac = norm_mac(obj.get('mac'))
                if not mac:
                    continue
                d = self.dev(mac)
                d['facets']['protect'] = obj
                d['sources'].add('protect')
                self._add_name(d, obj.get('name'))
                self._add_name(d, obj.get('displayName'))
                if obj.get('id'):
                    d['ids']['protect_id'] = obj['id']
                if obj.get('guid'):
                    d['ids']['protect_guid'] = obj['guid']
                d['protect_model'] = obj.get('marketName') or obj.get('type')
                d['ip'] = d.get('ip') or obj.get('host')
                d['firmware'] = d.get('firmware') or obj.get('firmwareVersion')
                d['state'] = obj.get('state') or d.get('state')
                d.setdefault('type', self._protect_type(obj))

    @staticmethod
    def _protect_type(obj):
        mk = (obj.get('modelKey') or '').lower()
        typ = (obj.get('type') or '') + ' ' + (obj.get('marketName') or '')
        if obj.get('isThirdPartyCamera') or (mk == 'camera' and not typ.strip().startswith(('UVC', 'UA', 'G'))
                                             and 'AI ' not in typ):
            return 'third-party-camera'
        if 'Intercom' in typ:
            return 'intercom'
        if obj.get('isAccessDevice') or typ.strip().startswith('UA'):
            return 'access-reader'
        if mk == 'camera':
            return 'doorbell' if obj.get('featureFlags', {}).get('isDoorbell') else 'camera'
        return {'speaker': 'speaker', 'chime': 'chime', 'light': 'light', 'sensor': 'sensor',
                'viewer': 'viewer', 'bridge': 'bridge', 'doorlock': 'lock'}.get(mk, 'other')

    def _access(self):
        topo = self.read_json('unifi-access/data/topology.json')
        if not topo:
            return

        def walk(x, ctx):
            if isinstance(x, dict):
                if x.get('device_type') and x.get('mac'):
                    self._access_device(x, ctx)
                    return
                lt = x.get('location_type')
                if lt in ('building', 'floor', 'door') and x.get('name'):
                    ctx = dict(ctx)
                    ctx[lt] = x.get('name')
                    ctx[lt + '_id'] = x.get('unique_id')
                for v in x.values():
                    walk(v, ctx)
            elif isinstance(x, list):
                for v in x:
                    walk(v, ctx)
        walk(topo, {})

    def _access_device(self, x, ctx):
        mac = norm_mac(x.get('mac'))
        if not mac:
            return
        d = self.dev(mac)
        facet = dict(x)
        if ctx:
            facet['_location'] = ctx
        d['facets']['access'] = facet
        d['sources'].add('access')
        self._add_name(d, x.get('alias'))
        self._add_name(d, x.get('name'))
        if x.get('unique_id'):
            d['ids']['access_id'] = x['unique_id']
        if x.get('guid'):
            d['ids']['access_guid'] = x['guid']
        d['ip'] = d.get('ip') or x.get('ip')
        d['firmware'] = d.get('firmware') or x.get('firmware')
        if 'state' not in d or d['state'] is None:
            d['state'] = 'CONNECTED' if x.get('is_online') else 'DISCONNECTED'
        if ctx.get('door'):
            d['door'] = ctx['door']
        if x.get('connected_uah_id'):
            d['hub_id'] = x['connected_uah_id']
        dt = (x.get('device_type') or '').upper()
        if 'INTERCOM' in dt:
            t = 'intercom'
        elif dt.startswith(('UAH', 'UGT')) or 'HUB' in (x.get('name') or '').upper():
            t = 'access-hub'
        else:
            t = 'access-reader'
        if d.get('type') != 'console':
            d['type'] = t          # the Access topology is authoritative for Access hardware
        d['access_model'] = x.get('device_type')

    _ADD_RX = re.compile(r'Adding (console )?(.+?) \((?:MAC: )?([0-9A-Fa-f]{12})\)(?: from\s+(.*))?$')

    def _discovery(self):
        seen: dict[str, Counter] = {}
        srcs: dict[str, set] = {}
        for vpath in self.by_vpath:
            base = vpath.rsplit('/', 1)[-1]
            if 'deviceList' not in base or self.by_vpath[vpath].get('archive_root'):
                continue
            t = self.read_text(vpath) or ''
            for line in t.splitlines():
                i = line.find('Adding ')
                if i < 0:
                    continue
                m = self._ADD_RX.search(line[i:])
                if not m:
                    continue
                mac = m.group(3).upper()
                seen.setdefault(mac, Counter())[m.group(2).strip()] += 1
                if m.group(4):
                    srcs.setdefault(mac, set()).add(m.group(4).strip())
        for mac, models in seen.items():
            d = self.dev(mac)
            d['sources'].add('discovery')
            model = models.most_common(1)[0][0]
            d['facets']['discovery'] = {'models_seen': dict(models), 'reported_by': sorted(srcs.get(mac, []))}
            d['discovery_model'] = model
            if not d.get('type'):
                d['type'] = self._model_type(model)

    @staticmethod
    def _model_type(model: str) -> str:
        m = model.upper()
        if any(k in m for k in ('UDM', 'UXG', 'UCG', 'USG', 'CLOUD GATEWAY', 'UDR', 'UDW', 'EFG')):
            return 'gateway'
        if m.startswith(('USW', 'US-', 'US ', 'SWITCH', 'USP', 'ECS')) or 'SWITCH' in m:
            return 'switch'
        if m.startswith(('U6', 'U7', 'UAP', 'AC ', 'NANOHD', 'E7', 'UK ', 'U5', 'BEACON', 'IW ', 'UWB')) \
                or 'MESH' in m or 'IN-WALL' in m:
            return 'access-point'
        if 'HORN' in m or 'SPEAKER' in m:
            return 'speaker'
        if m.startswith(('G3', 'G4', 'G5', 'G6', 'AI ', 'UVC')):
            return 'camera'
        if m.startswith('UA ') or m.startswith('UA-'):
            return 'access-reader'
        if 'EAH' in m or 'HUB' in m:
            return 'access-hub'
        if 'CAMERA' in m or 'DWC' in m or 'AXIS' in m:
            return 'third-party-camera'
        if m.startswith(('UNVR', 'UCK', 'UDM', 'ENVR')):
            return 'console'
        return 'other'

    def _arp(self):
        t = self.read_text('system/network/ip-neigh') or ''
        for line in t.splitlines():
            m = re.match(r'(\d+\.\d+\.\d+\.\d+) .*lladdr ([0-9a-fA-F:]{17})', line)
            if not m:
                continue
            mac = norm_mac(m.group(2))
            if mac in self.devs and not self.devs[mac].get('ip'):
                self.devs[mac]['ip'] = m.group(1)
                self.devs[mac]['ip_from'] = 'arp'

    def _archives(self):
        roots = [n for n in self.nodes if n.get('dev_hint')]
        for a in roots:
            kind, val = a['dev_hint']
            target = None
            if kind == 'mac':
                target = self.devs.get(val)
                if target is None:
                    target = self.dev(val)
                    target['sources'].add('archive')
                    target['archive_model'] = a['name'].split('-v')[0]
                    target.setdefault('type', self._model_type(target['archive_model']))
            elif kind == 'suffix':
                cands = [d for m, d in self.devs.items() if m.endswith(val)]
                pref = [d for d in cands if 'access' in d['facets']] or cands
                target = pref[0] if len(pref) == 1 else None
            if target is not None:
                target.setdefault('archives', []).append(a['id'])
                a['device_mac'] = target['mac']

    # -- finalise ----------------------------------------------------------
    def finalise(self) -> list[dict]:
        # merge the extra interface MACs of a discovered device (same model, MACs differ in the last byte)
        disc_only = [d for d in self.devs.values() if d['sources'] == {'discovery'}]
        for d in disc_only:
            for o in self.devs.values():
                if o is d or o['mac'][:10] != d['mac'][:10] or o.get('discovery_model') != d.get('discovery_model'):
                    continue
                if o.get('merged_into'):
                    continue
                if (len(o['sources']) > 1 or o['mac'] < d['mac']) and not d.get('merged_into'):
                    o.setdefault('extra_macs', []).append(d['mac'])
                    d['merged_into'] = o['mac']
                    break
        out = []
        for d in self.devs.values():
            if d.get('merged_into'):
                continue
            d['type'] = d.get('type') or 'other'
            if not d.get('console'):
                d['model'] = (d.get('protect_model') or d.get('discovery_model') or d.get('access_model')
                              or d.get('archive_model') or d.get('model'))
            name = d['names'][0] if d['names'] else (d.get('model') or d['mac'])
            d['name'] = name
            d['apps'] = sorted(k for k in d['facets'] if k in ('protect', 'access', 'discovery', 'unifi-os', 'system'))
            d['terms'] = self.terms(d)
            d['sources'] = sorted(d['sources'])
            out.append(d)
        out.sort(key=lambda d: (0 if d.get('console') else 1,
                                TYPE_ORDER.index(d['type']) if d['type'] in TYPE_ORDER else 99,
                                (d['name'] or '').lower()))
        for i, d in enumerate(out, 1):
            d['id'] = i
        return out

    @staticmethod
    def terms(d) -> list[dict]:
        """FTS5 phrases that identify the device in log text."""
        t = []

        def add(phrase, kind, label):
            phrase = phrase.strip().lower()
            if phrase and not any(x['q'] == phrase for x in t):
                t.append({'q': phrase, 'kind': kind, 'label': label})
        macs = [d['mac']] + d.get('extra_macs', [])
        for m in macs:
            add(m.lower(), 'mac', m)
            add(' '.join(m[i:i + 2] for i in range(0, 12, 2)).lower(), 'mac', mac_colon(m))
        for k, v in d['ids'].items():
            if isinstance(v, str) and len(v) >= 8:
                toks = re.findall(r'[A-Za-z0-9]+', v)
                if toks:
                    add(' '.join(toks), 'id', f'{k}: {v}')
        if d.get('ip'):
            add(' '.join(d['ip'].split('.')), 'ip', d['ip'])
        for n in d['names']:
            toks = re.findall(r'[A-Za-z0-9]+', n)
            if toks and len(''.join(toks)) >= 4:
                add(' '.join(toks), 'name', n)
        return t


def build_devices(nodes, cache_dir) -> list[dict]:
    return Registry(nodes, cache_dir).build()
