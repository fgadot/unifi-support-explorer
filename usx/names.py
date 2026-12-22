"""Real names for the people a bundle mentions.

UniFi masks names when it writes a support file (`Jord***well`, `J*************l`), but a few files keep them in
clear text, keyed by the same user ids the logs use (for example ulp-go/info/check_ucore_sync.json), and the
intercom directory names every room. This module collects those, matches them by id, and derives a
masked-spelling -> real-name table (only spellings that point at exactly one person are kept).
"""
from __future__ import annotations

import json
import os
import re
from collections import defaultdict

UUID = re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')
ID_KEYS = ('unique_id', 'user_id', 'ulpId', 'ulp_id', 'id', 'uid')
MASK_TOKEN = re.compile(r"[A-Za-z0-9'._@-]{0,10}\*{2,}[A-Za-z0-9'._@-]{0,40}")
MAX_JSON = 64 * 1024 * 1024


def masked(v: str) -> bool:
    return '**' in v


def mask_variants(name: str) -> set[str]:
    """The masking styles seen in UniFi support files, applied to a real name."""
    out = set()
    n = name.strip()
    if len(n) >= 3:
        out.add(n[0] + '*' * (len(n) - 2) + n[-1])               # J*************l
    if len(n) > 8:
        out.add(n[:4] + '***' + n[-4:])                         # Jord***well
    if len(n) > 4:
        out.add(n[:2] + '***' + n[-2:])                         # Jo***ll
        out.add(n[0] + '***' + n[-1])                           # J***l
        out.add(n[:4] + '***')                                  # jord***
        out.add(n[:2] + '*' * (len(n) - 2))                     # Jo*************
    return out


def _person_name(d: dict) -> str | None:
    for k in ('full_name', 'fullName', 'display_name', 'displayName'):
        v = d.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    fn = d.get('first_name') or d.get('firstName')
    ln = d.get('last_name') or d.get('lastName')
    if isinstance(fn, str) or isinstance(ln, str):
        v = ' '.join(x.strip() for x in (fn, ln) if isinstance(x, str) and x.strip())
        return v or None
    return None


def build(bundle) -> dict:
    real: dict[str, str] = {}                 # user id -> real name
    seen_masked: dict[str, set] = defaultdict(set)
    rooms: dict[str, str] = {}                # intercom room id -> resident name
    emails: dict[str, str] = {}               # user id -> email in clear

    def walk(x):
        if isinstance(x, dict):
            ident = next((x[k] for k in ID_KEYS if isinstance(x.get(k), str) and UUID.match(x[k])), None)
            name = _person_name(x)
            if ident and name:
                looks_person = any(k in x for k in ('first_name', 'last_name', 'firstName', 'lastName', 'full_name',
                                                    'fullName', 'email', 'user_email', 'username', 'ulpId'))
                if looks_person:
                    if masked(name):
                        seen_masked[ident].add(name)
                    elif ident not in real or len(name) > len(real[ident]):
                        real[ident] = name
                    for ek in ('email', 'user_email'):
                        ev = x.get(ek)
                        if isinstance(ev, str) and '@' in ev and not masked(ev):
                            emails[ident] = ev
            extra = x.get('extra') if isinstance(x.get('extra'), dict) else None
            if extra and isinstance(extra.get('room_id'), str) and isinstance(extra.get('name'), str) \
                    and not masked(extra['name']):
                rooms[extra['room_id']] = extra['name']
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)

    for f in bundle.files.values():
        if f['kind'] != 'file' or f.get('archive_root') or not f['name'].endswith('.json') \
                or (f.get('size') or 0) > MAX_JSON:
            continue
        data = bundle.read_json(f['vpath'])
        if data is not None:
            walk(data)

    # names that appear in clear text without an id: intercom households ("Mercer, Daniel & Priya") and the
    # users UniFi OS logs as logged in ("[webrtc][Jordan Hartwell]"). Used only through unique masked spellings.
    loose: set[str] = set()
    for room in rooms.values():
        last, sep, firsts = room.partition(',')
        if sep and last.strip() and firsts.strip():
            for first in re.split(r'\s*(?:&|\band\b|/|\+)\s*', firsts.strip()):
                if first:
                    loose.add(f'{first.strip()} {last.strip()}')
        else:
            loose.add(room.strip())
    for f in bundle.files.values():
        if f['kind'] == 'file' and not f.get('archive_root') and re.match(r'unifi-core/http\d*\.log', f['vpath']):
            text = bundle.read_vpath(f['vpath'], 64 * 1024 * 1024) or ''
            for m in re.finditer(r"\]\[([A-Za-z][A-Za-z'.-]+(?: [A-Za-z][A-Za-z'.-]+){0,3})\] \d+ms", text):
                v = m.group(1)
                if len(v) >= 4 and not v.isupper():
                    loose.add(v)

    table: dict[str, set] = defaultdict(set)
    for ident, spellings in seen_masked.items():
        if ident in real:
            for m in spellings:
                table[m].add(real[ident])
    for name in set(real.values()) | loose:
        for m in mask_variants(name):
            table[m].add(name)
    unique = {m: next(iter(v)) for m, v in table.items() if len(v) == 1}
    return {'ids': real, 'rooms': rooms, 'masked': unique, 'emails': emails,
            'stats': {'people': len(real), 'rooms': len(rooms), 'other_names': len(loose), 'masked_spellings': len(unique),
                      'ambiguous': sum(1 for v in table.values() if len(v) > 1)}}


def unmask_text(text: str, table: dict) -> str:
    return MASK_TOKEN.sub(lambda m: table.get(m.group(0), m.group(0)), text)
