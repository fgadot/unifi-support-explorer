"""User search syntax -> SQLite FTS5 expressions.

Syntax (case-insensitive):
  word other        both words (AND)
  "exact phrase"    words in this order
  disconn*          prefix
  a OR b            either
  -word             exclude
  192.0.2.17     punctuation-joined terms become phrases (IPs, MACs, ids, file names)
  fts: <raw>        pass a raw FTS5 expression
"""
from __future__ import annotations

import re

_TOKEN = re.compile(r'[^\W_]+', re.UNICODE)
_SPLIT = re.compile(r'"([^"]*)"|(\S+)')
FILE_KEY_BITS = 15


def phrase(text: str, prefix=False) -> str | None:
    """Text -> FTS5 phrase; with prefix=True the last token matches as a prefix."""
    toks = _TOKEN.findall(text.lower())
    if not toks:
        return None
    return '"' + ' '.join(toks) + '"' + ('*' if prefix else '')


def parse_user_query(q: str) -> str | None:
    """Returns an FTS5 MATCH expression, or None when there is nothing to match."""
    q = (q or '').strip()
    if not q:
        return None
    if q.lower().startswith('fts:'):
        return q[4:].strip() or None
    pos: list[str] = []
    neg: list[str] = []
    pending_or = False
    groups: list[list[str]] = []
    for m in _SPLIT.finditer(q):
        quoted, bare = m.group(1), m.group(2)
        if bare is not None and bare.upper() == 'OR':
            pending_or = True
            continue
        negate = False
        text = quoted if quoted is not None else bare
        if bare is not None and bare.startswith('-') and len(bare) > 1:
            negate, text = True, bare[1:]
        prefix = bare is not None and text.endswith('*')
        if prefix:
            text = text.rstrip('*')
        p = phrase(text, prefix)
        if p is None:
            continue
        if negate:
            neg.append(p)
            continue
        if pending_or and groups:
            groups[-1].append(p)
        else:
            groups.append([p])
        pending_or = False
    for g in groups:
        pos.append(g[0] if len(g) == 1 else '(' + ' OR '.join(g) + ')')
    if not pos:
        return None
    expr = ' AND '.join(pos)
    for n in neg:
        expr = f'({expr}) NOT {n}'
    return expr


def device_expr(terms: list[dict], kinds=('mac', 'id', 'ip')) -> str | None:
    ps = ['"' + t['q'] + '"' for t in terms if t['kind'] in kinds and t['q']]
    if not ps:
        return None
    return '(' + ' OR '.join(ps) + ')'


def combine(*exprs) -> str | None:
    xs = [e for e in exprs if e]
    if not xs:
        return None
    if len(xs) == 1:
        return xs[0]
    return ' AND '.join(f'({e})' for e in xs)


def rid_for_ms(ms: int, high=False) -> int:
    k = ms * 100
    return (k << FILE_KEY_BITS) | ((1 << FILE_KEY_BITS) - 1 if high else 0)


def ms_for_rid(rid: int) -> int:
    return (rid >> FILE_KEY_BITS) // 100


def highlight_terms(q: str) -> list[str]:
    """Plain tokens the UI should highlight for a user query."""
    q = (q or '').strip()
    if q.lower().startswith('fts:'):
        q = q[4:]
    out = []
    for m in _SPLIT.finditer(q):
        text = m.group(1) if m.group(1) is not None else m.group(2)
        if not text or text.upper() in ('OR', 'AND', 'NOT') or text.startswith('-'):
            continue
        text = text.rstrip('*')
        if text:
            out.append(text)
    return out
