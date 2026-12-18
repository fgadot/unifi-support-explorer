"""Parser tests built from real line shapes found in UniFi support bundles.

Run:  python3 -m unittest discover -s tests
"""
import os
import sys
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from usx import formats as F  # noqa: E402

REF_US = 1797557845000 * 1000          # 2026-12-18T01:37:25Z (bundle capture time)
CTX = F.Ctx(REF_US)


def utc(s):
    return int(datetime.fromisoformat(s).replace(tzinfo=timezone.utc).timestamp() * 1_000_000)


def parse(line):
    r = F.match_timestamp(F.clean_line(line.encode()), F.DEFAULT_ORDER, CTX)
    assert r, f'no timestamp in: {line!r}'
    fmt, kind, us, start, end, lvl = r
    if kind == 'naive':
        us_utc = None
    else:
        us_utc = us
    rest = F.clean_line(line.encode())[end:] if end else ''
    if not lvl and end:
        lvl, _ = F.detect_level(rest)
    return fmt, kind, us, us_utc, lvl


class TimestampTests(unittest.TestCase):
    def check(self, line, fmt, kind, iso, level=None):
        f, k, us, us_utc, lvl = parse(line)
        self.assertEqual(f, fmt, line)
        self.assertEqual(k, kind, line)
        self.assertEqual(us, utc(iso), line)
        if level is not None:
            self.assertEqual(F.LEVEL_NAMES[lvl], level, line)

    def test_protect_winston(self):
        self.check('2026-12-18T00:10:38.190Z - info: tid=request_tpz451_48354 in 268ms', 'iso', 'aware',
                   '2026-12-18T00:10:38.190', 'info')
        self.check('2026-11-17T19:47:33.475Z - verbose: Front Gate - Entry [F09FC2112233 @ 192.0.2.111]',
                   'iso', 'aware', '2026-11-17T19:47:33.475', 'debug')

    def test_core_offset(self):
        self.check('2026-11-29T02:11:36.802-05:00 - error: [system] Unexpected speed', 'iso', 'aware',
                   '2026-11-29T07:11:36.802', 'error')

    def test_nanoseconds(self):
        self.check('2026-12-17T13:30:18.664652912-05:00  INFO Processed automation events', 'iso', 'aware',
                   '2026-12-17T18:30:18.664652', 'info')

    def test_nginx_weird_fraction(self):
        self.check('2026-11-26T11:20:48-05:00.258+ local  200 "GET / HTTP/1.1" rt=0.000', 'iso', 'aware',
                   '2026-11-26T16:20:48.258')

    def test_postgres(self):
        self.check('2026-12-13 05:00:40.291 UTC [2464088] ulp-go@ulp-go WARNING:  collation "en-x-icu"',
                   'iso', 'aware', '2026-12-13T05:00:40.291', 'warn')

    def test_media_server(self):
        self.check('2026-12-18T01:03:24.991Z I ms  - rss = 105308160, max = 112979968 [1] ', 'iso', 'aware',
                   '2026-12-18T01:03:24.991', 'info')
        self.check('2026-12-18T01:31:48.147Z INF mst_wrk_3 #-> Session::ProcessRequestCreateEncoder', 'iso',
                   'aware', '2026-12-18T01:31:48.147', 'info')
        self.check('2026-09-09T10:41:17.567Z ERROR  T_2 errors: x', 'iso', 'aware', '2026-09-09T10:41:17.567',
                   'error')

    def test_camera_syslog_priority(self):
        self.check('2026-12-16T14:24:02-0500 P6 990653,477 streamer[1608]: Video frame', 'iso', 'aware',
                   '2026-12-16T19:24:02', 'info')
        self.check('2026-12-17T01:43:00-0500 P3 1031391,396 crond[1637]:  line', 'iso', 'aware',
                   '2026-12-17T06:43:00', 'error')

    def test_camera_angle_level_naive(self):
        self.check('2026-12-17 16:54:03.919 <D>: sstar extractor.extract time: 17.018 ms', 'iso', 'naive',
                   '2026-12-17T16:54:03.919', 'debug')

    def test_android_app_log(self):
        self.check('2026-12-17 20:38:55.440 -0500 D/1856-2500 DeviceAnalyzer: detectMotion', 'iso', 'aware',
                   '2026-12-18T01:38:55.440', 'debug')
        self.check('2026-11-24 19:27:40.201 -0500 E/1860-2614 LocalMqttService@1: /rpc/request', 'iso',
                   'aware', '2026-11-25T00:27:40.201', 'error')

    def test_logcat_no_year(self):
        self.check('12-17 20:41:47.925   874   874 I ReadTemp: Temperature is 30.562000 degrees.', 'logcat',
                   'naive', '2026-12-17T20:41:47.925', 'info')
        self.check('08-13 11:19:34.479     0     0 I         : Booting Linux', 'logcat', 'naive',
                   '2026-08-13T11:19:34.479', 'info')

    def test_ctime_hub(self):
        self.check('Fri Dec 18 01:29:57 2026 user.notice golang[2147]: \x1b[34mINFO\x1b[0m [2026-12-18 01:29]',
                   'ctime', 'naive', '2026-12-18T01:29:57', 'info')
        self.check('Fri Dec 18 01:30:56 2026 user.info : [1438]ioc-cmd-handler: configs not changed', 'ctime',
                   'naive', '2026-12-18T01:30:56', 'info')
        self.check('Thu Dec 17 20:37:32 EST 2026', 'ctime', 'aware', '2026-12-18T01:37:32')

    def test_dmesg_T(self):
        self.check('[Sun Dec 13 02:36:17 2026] Booting Linux on physical CPU 0x0000000000', 'ctime', 'naive',
                   '2026-12-13T02:36:17')

    def test_bsd_syslog_no_year(self):
        self.check('Dec 17 13:48:03 UA-G3-B-b2c3 user.info : eot-mqttd[2221]: .event_receive_update_token()',
                   'syslog', 'naive', '2026-12-17T13:48:03', 'info')
        self.check('Dec 18 01:41:41 UA-G3-B-b2c3 kern.warn kernel: please', 'syslog', 'naive',
                   '2026-12-18T01:41:41', 'warn')

    def test_year_rollover(self):
        # a December bundle reading a line dated Dec 25 must be last year
        self.check('Dec 25 10:00:00 host prog: x', 'syslog', 'naive', '2025-12-25T10:00:00')

    def test_logrus(self):
        self.check('\x1b[2;36mDEBU\x1b[0m[12-08 05:45:22.001] Cached Interceptor metrics', 'logrus', 'naive',
                   '2026-12-08T05:45:22.001', 'debug')
        self.check('\x1b[33mWARN\x1b[0m[12-15 15:09:28.435] rotate success', 'logrus', 'naive',
                   '2026-12-15T15:09:28.435', 'warn')

    def test_go_slash_and_xorm(self):
        self.check('2026/02/19 18:38:55.195741 The updater version is 1.0.33', 'slash', 'naive',
                   '2026-02-19T18:38:55.195741')
        self.check('[xorm] [info]  2026/12/15 15:09:59.632222 PING DATABASE postgres', 'slash', 'naive',
                   '2026-12-15T15:09:59.632222', 'info')

    def test_json_lines(self):
        self.check('{"@timestamp":"2026-12-17T20:31:40-05:00","@version":"1","level":"info","message":"x"}',
                   'json', 'aware', '2026-12-18T01:31:40', 'info')
        self.check('{"level":"warning","msg":"[ monitor ] failed","time":"2026-12-05T02:12:44-05:00"}', 'json',
                   'aware', '2026-12-05T07:12:44', 'warn')
        self.check('{"level":"INFO","time":"2026-12-17 19:55:22.438 ","msg":"UpdateRevisionData"}', 'json',
                   'naive', '2026-12-17T19:55:22.438', 'info')
        self.check('{"timestamp":"2026-12-18T01:32:35.110128273Z","offset_ms":524456,"mac_address":"8CE"}',
                   'json', 'aware', '2026-12-18T01:32:35.110128')
        self.check('{"date_time":"2026-12-17T00:00:00-05:00","cpu_usage":96.1}', 'json', 'aware',
                   '2026-12-17T05:00:00')

    def test_json_duration_key_falls_back(self):
        self.check('{"time":"17.018 ms","ts":"2026-12-17T10:00:00Z"}', 'json', 'aware', '2026-12-17T10:00:00')

    def test_epoch(self):
        self.check('1797249603 205176 7792670 32.74 225964', 'epoch', 'aware', '2026-12-14T12:00:03')

    def test_naive_iso_space(self):
        self.check('2026-12-05 03:47:47 startup packages configure', 'iso', 'naive', '2026-12-05T03:47:47')

    def test_journal_compact_offset(self):
        self.check('2026-01-20T17:56:04-0500 systemd-journald[1314]: Time spent', 'iso', 'aware',
                   '2026-01-20T22:56:04')


class NonTimestampTests(unittest.TestCase):
    def test_rejects(self):
        for line in ['    at Object.<anonymous> (/x.js:1:2)', '324403200', '1797557680081018424',
                     '-rw-r--r--    1 ui  admin  3971 Dec 31  1999 audio.json', '{"mac": "F09FC2A1B2C3"}',
                     'Thu Jan  1 00:00:12 GMT 1970', '']:
            self.assertIsNone(F.match_timestamp(F.clean_line(line.encode()), F.DEFAULT_ORDER, CTX), line)


class CleanTests(unittest.TestCase):
    def test_nul_ring_buffer(self):
        self.assertEqual(F.clean_line(b'\x00' * 50 + b'2026-12-17 20:13:16.951 <D>: x\n'),
                         '2026-12-17 20:13:16.951 <D>: x')

    def test_bad_utf8(self):
        self.assertIn('\ufffd', F.clean_line(b'abc\xff\xfedef'))


class TzDecisionTests(unittest.TestCase):
    TZ = 'America/New_York'

    def test_device_logging_utc(self):
        zone, _ = F.decide_timezone(utc('2026-12-18T01:41:13'), self.TZ, REF_US + 4 * 60_000_000)
        self.assertEqual(zone, 'UTC')

    def test_device_logging_local(self):
        zone, confident = F.decide_timezone(utc('2026-12-17T20:41:47'), self.TZ, REF_US + 4 * 60_000_000)
        self.assertEqual(zone, self.TZ)
        self.assertTrue(confident)

    def test_dst_conversion(self):
        conv = F.TzConverter(self.TZ)
        self.assertEqual(conv.to_utc(utc('2026-07-01T12:00:00')), utc('2026-07-01T16:00:00'))
        self.assertEqual(conv.to_utc(utc('2026-12-01T12:00:00')), utc('2026-12-01T17:00:00'))


class LevelTests(unittest.TestCase):
    def test_inferred(self):
        self.assertEqual(F.infer_level('Failed to reload LED'), F.ERROR)
        self.assertEqual(F.infer_level('device disconnected'), F.WARN)
        self.assertEqual(F.infer_level('Reloading syslog-ng.service'), F.INFO)

    def test_untimed_kernel(self):
        self.assertEqual(F.detect_untimed_level('<3>[971765.970620] err:i2c-0 xfer error: -8'), F.ERROR)


class SignatureTests(unittest.TestCase):
    def test_normalises_ids(self):
        a = F.signature('Camera F09FC2A1B2C3 @ 192.0.2.176 disconnected after 1234ms')
        b = F.signature('Camera F09FC2D4E5F6 @ 192.0.2.148 disconnected after 99ms')
        self.assertEqual(a, b)


if __name__ == '__main__':
    unittest.main()
