"""Masked-name matching: only spellings that fit exactly one known person are replaced."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from usx import names as N  # noqa: E402


class FakeBundle:
    def __init__(self, files):
        self.files = {i: {'kind': 'file', 'name': vp.split('/')[-1], 'vpath': vp, 'archive_root': None, 'size': 10}
                      for i, vp in enumerate(files, 1)}
        self._data = files

    def read_json(self, vp):
        return self._data[vp] if not vp.endswith('.log') else None

    def read_vpath(self, vp, limit=0):
        return self._data[vp] if vp.endswith('.log') else None


class NameTests(unittest.TestCase):
    def test_mask_styles(self):
        v = N.mask_variants('Jordan Hartwell')
        self.assertIn('Jord***well', v)
        self.assertIn('J*************l', v)
        self.assertIn('Rj***es', N.mask_variants('Rjones'))

    def test_directory_by_id_and_loose_names(self):
        b = FakeBundle({
            'ulp-go/info/check_ucore_sync.json': {'onlyInExpectUsers': [
                {'unique_id': '11111111-1111-4111-8111-111111111111', 'first_name': 'Jordan', 'last_name': 'Hartwell',
                 'full_name': 'Jordan Hartwell'},
                {'unique_id': '22222222-2222-4222-8222-222222222222', 'first_name': 'J***n', 'last_name': 'H***l',
                 'full_name': 'J***n H***l'}]},
            'unifi-access/data/caller_topology.json': [{'vertices': [
                {'extra': {'room_id': '33333333-3333-4333-8333-333333333333', 'name': 'Mercer, Daniel & Priya'}}]}],
            'unifi-core/http.log': '2026-12-20T10:39:13-05:00 - info: [webrtc][casey lowell] 41ms 200 GET /x\n',
        })
        d = N.build(b)
        self.assertEqual(d['ids']['11111111-1111-4111-8111-111111111111'], 'Jordan Hartwell')
        self.assertNotIn('22222222-2222-4222-8222-222222222222', d['ids'])        # masked records never become names
        self.assertEqual(d['rooms']['33333333-3333-4333-8333-333333333333'], 'Mercer, Daniel & Priya')
        self.assertEqual(d['masked']['Jord***well'], 'Jordan Hartwell')
        self.assertEqual(d['masked']['Dani***rcer'], 'Daniel Mercer')
        self.assertEqual(d['masked']['case***well'], 'casey lowell')
        self.assertEqual(N.unmask_text('"user_name":"Jord***well"', d['masked']), '"user_name":"Jordan Hartwell"')

    def test_ambiguous_spellings_are_left_alone(self):
        b = FakeBundle({'ulp-go/info/x.json': [
            {'unique_id': '44444444-4444-4444-8444-444444444444', 'full_name': 'Anna Clark', 'first_name': 'Anna'},
            {'unique_id': '55555555-5555-4555-8555-555555555555', 'full_name': 'Alex Clerk', 'first_name': 'Alex'}]})
        d = N.build(b)
        self.assertNotIn('A********k', d['masked'])        # fits both people
        self.assertEqual(N.unmask_text('A********k', d['masked']), 'A********k')


if __name__ == '__main__':
    unittest.main()
