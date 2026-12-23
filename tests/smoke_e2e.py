"""End-to-end smoke test: build a small synthetic support bundle, index it, start the server and query it.

Runs the real command line in child processes, so it exercises the parser pool, the HTTP server and the
time-zone handling exactly as a user's machine would. Used by CI on Linux, macOS and Windows.

    python tests/smoke_e2e.py
"""
from __future__ import annotations

import gzip
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BOOT = 'import sys; sys.path.insert(0, sys.argv.pop(1)); from usx.__main__ import main; sys.exit(main())'
CAM = 'F09FC2A1B2C3'
HUB = 'f09fc2d4e5f6'
INTERCOM = 'f09fc2112233'


def write(path, text, mode='w'):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if mode == 'wb':
        with open(path, 'wb') as fh:
            fh.write(text)
    else:
        with open(path, 'w', encoding='utf-8', newline='\n') as fh:
            fh.write(text)


def make_bundle(base: str) -> str:
    b = os.path.join(base, 'support-TEST-1797557845000')
    write(f'{b}/system/system-id.txt', 'board.name=UniFi Network Video Recorder\nboard.shortname=UNVR\n'
                                        'board.serialno=f09fc2000001\n')
    write(f'{b}/system/systemd/timedatectl', '                Time zone: America/New_York (EST, -0500)\n')
    write(f'{b}/system/var/log/messages',
          ''.join(f'2026-12-17T20:{m:02d}:00-05:00 testhost kernel: tick {m}\n' for m in range(30)))
    write(f'{b}/unifi-core/app.log', '2026-12-17T20:30:00.000-05:00 - info: Application starting up\n'
                                      '2026-12-17T20:30:01.000-05:00 - error: [system] Failed to reload LED\n')
    write(f'{b}/unifi-core/errors.log.1.gz', gzip.compress(
        b'2026-12-16T10:00:00.000-05:00 - error: [system] rotated error line\n'), 'wb')
    write(f'{b}/unifi-protect/cameras/cameras.json', json.dumps([{
        'mac': CAM, 'host': '192.0.2.76', 'type': 'UVC G6 Bullet', 'name': 'Lobby', 'modelKey': 'camera',
        'marketName': 'G6 Bullet', 'state': 'CONNECTED', 'id': '0123456789abcdef01234567', 'firmwareVersion': '5.6.25'}]))
    write(f'{b}/unifi-protect/nvr/cameras.log',
          f'2026-12-18T01:20:00.000Z - warn: Lobby [{CAM} @ 192.0.2.76] disconnected. CODE: 1000\n'
          f'2026-12-18T01:21:00.000Z - info: Lobby [{CAM} @ 192.0.2.76] connected\n')
    # a camera support file nested inside the bundle, logging naive local time
    cam = io.BytesIO()
    with tarfile.open(fileobj=cam, mode='w:gz') as tf:
        for name, text in [(f'support-{CAM}/varlog/sys_log_rotate.log',
                            '2026-12-17 20:13:16.951 <D>: sstar extractor.extract time: 41.608 ms\n'
                            '2026-12-17 20:19:21.670 <E>: smoke camera failure line\n'),
                           (f'support-{CAM}/syslog_utc.txt', '2026-12-18T01:30:00Z P6 1,0 streamer[1]: ok\n')]:
            data = text.encode()
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))
    write(f'{b}/unifi-protect/cameras/G6 Bullet-v5.6.25-{CAM}-202612180138.tar.gz', cam.getvalue(), 'wb')
    # UniFi Access: two hubs that share a name, an intercom on the first one, decisions, relays and a drop-off
    door, side = 'd0000000-0000-4000-8000-000000000000', 'd1000000-0000-4000-8000-000000000000'
    hub_dev = lambda mac, alias, loc: {'unique_id': mac.replace(':', ''), 'name': 'UA Hub Gate', 'alias': alias, 'device_type': 'UGT',
                                       'mac': mac, 'ip': '192.0.2.20', 'is_online': True, 'location_id': loc}
    write(f'{b}/unifi-access/data/topology.json', json.dumps([{
        'unique_id': 'b0000000-0000-4000-8000-000000000000', 'name': 'Building', 'location_type': 'building',
        'floors': [{'unique_id': 'f0000000-0000-4000-8000-000000000000', 'name': '1F', 'location_type': 'floor',
                    'doors': [{'unique_id': door, 'name': 'Front Gate', 'location_type': 'door', 'device_groups': [[
                                   hub_dev('f0:9f:c2:d4:e5:f6', 'Gate Hub', door),
                                   {'unique_id': INTERCOM, 'name': 'UA G3 Intercom T1', 'alias': 'Gate Intercom',
                                    'device_type': 'UA-G3-Intercom', 'mac': 'f0:9f:c2:11:22:33', 'ip': '192.0.2.21',
                                    'is_online': True, 'connected_uah_id': HUB, 'location_id': door}]]},
                              {'unique_id': side, 'name': 'Side Gate', 'location_type': 'door', 'device_groups': [[
                                   hub_dev('f0:9f:c2:d4:e5:f7', 'Side Hub', side)]]}]}]}]))

    def decision(t, how, value=None):
        d = {'time': f'2026-12-17 {t} -0500 EST', 'result': 'Access Granted', 'authentication_type': how,
             'authentication_value': value, 'hub_device_id': HUB, 'reader_device_id': '', 'user_type': 'user',
             'user_name': 'Jord***well', 'location_id': door}
        return f'2026-12-17T{t}-05:00 INFO    mqtt_events:2097 [AccessLog] {json.dumps(d)}\n'
    write(f'{b}/unifi-access/access-log.log',
          decision('20:40:06', 'REMOTE_THROUGH_UAH') +      # remote unlock ...
          decision('20:40:07', 'LICENSEPLATE', 'TEST123') +  # ... and a plate read one second later: each owns a pulse
          decision('20:40:11', 'REX') +                      # exit button while the gate is still open: no pulse needed
          decision('20:45:00', 'LICENSEPLATE', 'MISS1'))     # granted while the hub is offline: nothing moves
    snap = lambda t, v: (f'2026-12-17T{t}-05:00 INFO    mqtt_events:702 [MqttEventHandler] [DeviceActionChange] '
                         f'deviceId={HUB}, data=' + json.dumps({'actions': [{'action': 'output_oper1_relay', 'value': v}]}) + '\n')
    write(f'{b}/unifi-access/device-event.log', ''.join(snap(t, v) for t, v in [
        ('20:40:00', 'off'), ('20:40:06', 'on'), ('20:40:07', 'off'), ('20:40:07', 'on'), ('20:40:08', 'off'),
        ('20:50:00', 'on'), ('20:50:01', 'off')]))
    status = lambda t, name, a, z: (f'2026-12-17T{t}-05:00 INFO    status:216 [DeviceController] StatusChange {name}: {a} ==> {z}\n')
    write(f'{b}/unifi-access/device-status.log',
          status('20:41:00', 'UA G3 Intercom T1', 'provisioning', 'managed_connected') +   # routine: ignored
          status('20:44:30', 'UA G3 Intercom T1', 'managed_connected', 'managed_not_connected') +
          status('20:44:30', 'UA Hub Gate', 'managed_connected', 'managed_not_connected') +
          status('20:44:40', 'UA Hub Gate', 'managed_not_connected', 'managed_offline') +
          status('20:46:00', 'UA G3 Intercom T1', 'managed_not_connected', 'managed_connected') +
          status('20:46:05', 'UA Hub Gate', 'managed_offline', 'managed_connected'))
    return b


def usx(*args, **kw):
    return [sys.executable, '-c', BOOT, ROOT, *args]


def free_port():
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    p = s.getsockname()[1]
    s.close()
    return p


def get(port, path, params=None):
    url = f'http://127.0.0.1:{port}/api/{path}' + ('?' + urllib.parse.urlencode(params) if params else '')
    with urllib.request.urlopen(url, timeout=30) as r:
        return json.load(r)


def check(cond, msg):
    print(('PASS ' if cond else 'FAIL ') + msg, flush=True)
    if not cond:
        raise SystemExit(1)


def main():
    work = tempfile.mkdtemp(prefix='usx-smoke-')
    cache = os.path.join(work, 'cache')
    env = dict(os.environ, USX_UPDATE_CHECK='0', USX_NO_BROWSER='1')
    server = None
    try:
        bundle = make_bundle(work)
        t = time.time()
        r = subprocess.run(usx('index', bundle, '--cache', cache, '--workers', '2'), capture_output=True, text=True,
                           env=env, timeout=600)
        print(r.stdout[-1500:], r.stderr[-1500:])
        check(r.returncode == 0, f'index finished ({time.time() - t:.1f} s)')

        port = free_port()
        server = subprocess.Popen(usx('serve', '--port', str(port), '--cache', cache, '--no-browser'), env=env,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        for _ in range(60):
            try:
                v = get(port, 'version')
                break
            except OSError:
                time.sleep(0.5)
        else:
            raise SystemExit('FAIL server did not answer')
        check(bool(v.get('version')), f"server answers (v{v['version']}, {sys.platform})")

        meta = get(port, 'meta')
        check(int(meta['meta']['records']) >= 40, f"records indexed: {meta['meta']['records']}")
        check(meta['console_tz'] == 'America/New_York', f"console timezone detected: {meta['console_tz']}")
        check(not meta['meta'].get('tz_warning'), 'time zone database available')

        devs = get(port, 'devices')['devices']
        lobby = next((d for d in devs if d['mac'] == CAM), None)
        check(lobby is not None and lobby['name'] == 'Lobby', 'camera found in the device registry')
        check(lobby['has_archive'], "camera's nested support file linked to it")

        res = get(port, 'search', {'q': 'disconnected'})
        check(any(CAM in r['text'] for r in res['rows']), 'full-text search finds the disconnect line')

        res = get(port, 'search', {'q': 'sstar extractor'})
        row = next((r for r in res['rows'] if 'sstar' in r['text']), None)
        # 20:13:16.951 America/New_York (naive, inside the camera archive) == 01:13:16.951 UTC
        check(row is not None and row['ts'] == 1797556396951,
              f"naive local time converted to UTC ({row and row['ts']} == 1797556396951)")

        res = get(port, 'search', {'q': 'rotated'})
        check(any('rotated error line' in r['text'] for r in res['rows']), 'gzip-rotated log is read')

        tl = get(port, 'search', {'device': str(lobby['id'])})
        check(any('smoke camera failure' in r['text'] for r in tl['rows']), "device timeline includes its own support file")

        acc = get(port, 'access/events', {'kinds': 'granted', 'order': 'asc'})['rows']
        check([a['method'] for a in acc] == ['REMOTE_THROUGH_UAH', 'LICENSEPLATE', 'REX', 'LICENSEPLATE'], 'access decisions extracted')
        own = lambda a: [e for e in a['effects'] if e['kind'] == 'output']
        check(len(own(acc[0])) == 1 and len(own(acc[1])) == 1,
              'two triggers one second apart each own their relay pulse (nearest cause)')
        check(not own(acc[2]) and acc[2]['extra'].get('near_pulse_ms') == 4000, 'exit button after an opening is not a miss')

        st = get(port, 'access/events', {'kinds': 'status', 'order': 'asc'})['rows']
        hub = next(d for d in devs if d['mac'].lower() == HUB)
        check(len(st) == 5, f'routine status cycling ignored, real changes kept ({len(st)})')
        check(all(e['device_id'] for e in st), 'hubs sharing a name resolved from their attached intercom')
        check([e['device_id'] for e in st if 'Hub' in (e['extra'].get('name') or '')] == [hub['id']] * 3,
              'whole outage chain attributed to the right hub')

        inc = get(port, 'incident', {'at': 1797558300000, 'win': 900000, 'door': 'Front Gate'})
        texts = ' | '.join(f['text'] for f in inc['findings'])
        check('lost its connection' in texts, 'incident: hub drop-off reported')
        check('1 of 4 granted entries' in texts and 'no relay pulse' in texts, 'incident: the one real miss reported')
        cands = get(port, 'incidents')['candidates']
        check(any(c['kind'] == 'device_offline' for c in cands), 'incident finder lists the drop-off')

        # upload the bundle as a .tgz through the browser endpoint
        tgz = io.BytesIO()
        with tarfile.open(fileobj=tgz, mode='w:gz') as tf:
            tf.add(bundle, arcname='support-UPLD-1797557845000')
        req = urllib.request.Request(f'http://127.0.0.1:{port}/api/upload?name=support-UPLD-1797557845000.tgz',
                                     data=tgz.getvalue(), method='POST',
                                     headers={'Content-Type': 'application/octet-stream'})
        with urllib.request.urlopen(req, timeout=60) as r:
            check(json.load(r).get('started'), 'upload accepted')
        for _ in range(240):
            ix = get(port, 'indexing')
            if not ix.get('running'):
                break
            time.sleep(0.5)
        check(ix.get('phase') == 'done', f"uploaded bundle indexed ({ix.get('phase')} {ix.get('error') or ''})")
        check(len(get(port, 'bundles')['bundles']) == 2, 'both bundles listed')
        print('ALL PASS', flush=True)
    finally:
        if server:
            server.terminate()
            try:
                out = server.communicate(timeout=10)[0]
            except subprocess.TimeoutExpired:
                server.kill()
                out = server.communicate()[0]
            if out and 'Traceback' in out:
                print('server output:\n' + out[-3000:])
        shutil.rmtree(work, ignore_errors=True)


if __name__ == '__main__':
    main()
