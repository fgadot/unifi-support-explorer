"""Record-building tests: multi-line grouping, time zones, ordering, odd file shapes."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from usx import formats as F  # noqa: E402
from usx import query as Q  # noqa: E402
from usx.parser import parse_file  # noqa: E402

REF_US = 1797557845000 * 1000   # 2026-12-18T01:37:25Z


def run(content: bytes, ctype='log', fmt='iso', tz='America/New_York', file_id=7):
    with tempfile.NamedTemporaryFile(delete=False) as fh:
        fh.write(content)
        path = fh.name
    try:
        return parse_file({'file_id': file_id, 'fkey': file_id, 'path': path, 'ctype': ctype, 'fmt': fmt, 'tz': tz,
                           'ref_us': REF_US, 'src': 1, 'dev': None})
    finally:
        os.unlink(path)


def text_of(content: bytes, row):
    return content[row[4]:row[4] + row[5]].decode()


class GroupingTests(unittest.TestCase):
    def test_stack_trace_is_one_record(self):
        c = (b'2026-12-17T10:00:00.000Z - error: boom\n'
             b'Error: boom\n    at a (x.js:1:1)\n    at b (x.js:2:2)\n'
             b'2026-12-17T10:00:01.000Z - info: next\n')
        r = run(c)
        self.assertEqual(len(r['rows']), 2)
        first = r['rows'][0]
        self.assertEqual(first[3], 4)                       # nlines
        self.assertEqual(first[7], F.ERROR)
        self.assertIn('at b (x.js:2:2)', r['bodies'][0])
        self.assertEqual(text_of(c, first).count('\n'), 4)  # offsets cover the whole record

    def test_rows_are_in_rowid_order_and_time_order(self):
        c = (b'2026-12-17T10:00:05Z - info: later\n'
             b'2026-12-17T10:00:01Z - info: earlier (out of order)\n'
             b'2026-12-17T10:00:05Z - info: same second\n')
        r = run(c)
        rids = [x[0] for x in r['rows']]
        self.assertEqual(rids, sorted(rids))
        self.assertEqual(len(set(rids)), 3)
        self.assertEqual(Q.ms_for_rid(rids[0]) // 1000, 1797501601)

    def test_naive_local_time_is_converted(self):
        r = run(b'2026-12-17 20:41:47.925 <I>: hello\n', tz='America/New_York')
        self.assertEqual(r['rows'][0][6], 1797558107925)    # 2026-12-18T01:41:47.925Z

    def test_naive_utc(self):
        r = run(b'{"level":"INFO","time":"2026-12-18 01:41:13.107 ","msg":"x"}\n', fmt='json', tz='UTC')
        self.assertEqual(r['rows'][0][6], 1797558073107)
        self.assertEqual(r['rows'][0][7], F.INFO)

    def test_nul_padded_ring_buffer(self):
        c = b'\x00' * 5000 + b'2026-12-17 20:13:16.951 <D>: sstar extractor\n2026-12-17 20:13:21.733 <D>: next\n'
        r = run(c)
        self.assertEqual(len(r['rows']), 2)
        self.assertTrue(r['bodies'][0].startswith('2026-12-17 20:13:16.951'))
        self.assertEqual(r['rows'][0][7], F.DEBUG)

    def test_bad_clock_is_undated_but_kept(self):
        r = run(b'2000-01-01T00:00:12Z - info: booting with clock unset\n2026-12-17T10:00:00Z - info: ok\n')
        self.assertLess(r['rows'][0][0], 0)
        self.assertTrue(r['rows'][0][8] & F.FLAG_BADCLOCK)
        self.assertGreater(r['rows'][1][0], 0)

    def test_text_mode_lines_are_separate_undated_records(self):
        c = b'{\n  "mac": "F09FC2A1B2C3",\n\n  "name": "Lobby"\n}\n'
        r = run(c, ctype='json', fmt=None)
        self.assertEqual(len(r['rows']), 4)                 # blank line skipped
        self.assertTrue(all(x[0] < 0 for x in r['rows']))
        rids = [x[0] for x in r['rows']]
        self.assertEqual(rids, sorted(rids))
        self.assertIn('F09FC2A1B2C3', r['bodies'][1])

    def test_very_long_record_continues_with_same_time(self):
        c = b'2026-12-17T10:00:00Z - error: dump\n' + b'  payload line\n' * 2500
        r = run(c)
        self.assertGreater(len(r['rows']), 1)
        self.assertTrue(all(x[0] > 0 for x in r['rows']))
        self.assertTrue(r['rows'][1][8] & F.FLAG_CONT)
        self.assertEqual(r['stats']['nerr'], 1)             # continuation not double counted

    def test_inferred_level(self):
        r = run(b'2026-12-09T12:00:01-05:00 host systemd[1]: Failed to start foo.service\n')
        self.assertEqual(r['rows'][0][7], F.ERROR)
        self.assertTrue(r['rows'][0][8] & F.FLAG_INFERRED)

    def test_signatures_group_variants(self):
        c = (b'2026-12-17T10:00:00Z - error: Camera F09FC2A1B2C3 @ 192.0.2.176 lost after 123ms\n'
             b'2026-12-17T10:00:05Z - error: Camera F09FC2D4E5F6 @ 192.0.2.148 lost after 9ms\n')
        r = run(c)
        self.assertEqual(len(r['sigs']), 1)
        self.assertEqual(next(iter(r['sigs'].values()))[2], 2)


class QueryTests(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(Q.parse_user_query('192.0.2.17'), '"192 0 2 17"')
        self.assertEqual(Q.parse_user_query('a OR b -c'), '(("a" OR "b")) NOT "c"')
        self.assertEqual(Q.parse_user_query('fail*'), '"fail"*')
        self.assertIsNone(Q.parse_user_query('  '))

    def test_rid_roundtrip(self):
        ms = 1797557845000
        self.assertEqual(Q.ms_for_rid(Q.rid_for_ms(ms)), ms)
        self.assertLess(Q.rid_for_ms(ms, high=True), (1 << 63) - 1)


if __name__ == '__main__':
    unittest.main()
