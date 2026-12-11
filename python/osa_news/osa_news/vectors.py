# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The news object database's story vectors, frozen spec v1 (docs/design/osa_news_branches.md "Vectors and analog
matching", step 4): one vector per MarketStory root (market-news) and per WorldEvent root (world-news), so a new story
finds past stories like it and how the market reacted.

Rules (the anomaly database's, as its thread set them):
  - built at the story's first item from data known before it: never the reaction or the result, so a backfill
    builds exactly what live built
  - a frozen spec, no trained model: fixed features, fixed scaling, the same in Python (this module, the development
    version) and C++ (cpp/osa_news_db/news_vector_spec.h, production); tests/test_news_vectors.py checks the two
    give the same float32 bits on thousands of inputs
  - a value that needs bars or a profile the node does not have (the bar store holds only the SIP run's symbols) is
    0 with its own missing flag 1, never a guess
  - wording enters as hashed key phrases (ASCII-lowercased [a-z0-9] tokens, stop words dropped, unigrams and
    bigrams, FNV-1a 64 into 64 buckets, the block L2-normalised): deterministic, no model
  - the spec id ("news/market/v1/<hash>") hashes the feature names: any change is a new spec and a new index
Plain float lists here: the DataReel 7.4 vector index (gxVectorIndex) stores them once OSA vendors 7.4.

  market_vector(inp) -> list of MARKET_DIM floats (float32 values)
  world_vector(inp)  -> list of WORLD_DIM floats

market inputs: title, rating, kind, tags [..], sources (count), session, et_minutes (minutes after ET midnight of
the first item), prior_move_pct, gap_pct, rvol, float_shares, price (None / NaN / missing = not known)
world inputs: title, category, scheduled (bool), surprise (in typical moves), regions [..] (news_route regions_of
names), sources, session, et_minutes, spy_move_pct, qqq_move_pct, vixy_move_pct (the day's move so far, before it)
"""

from __future__ import annotations

import math
import struct

SPEC_VERSION = 'v1'

RATINGS = ('explode', 'up_lot', 'up_little', 'down_little', 'down_lot', 'dumped')          # + none
KINDS = ('halt', 'filing', 'press_release', 'analyst', 'news')                              # + other
TAGS = ('Earnings', 'Guidance', 'Analyst', 'M&A', 'Regulatory', 'Legal', 'Capital', 'Product', 'Management',
        'Short squeeze', 'Offering', '13D', 'Halt')                                          # items.TAGS
SESSIONS = ('closed', 'pre', 'regular', 'post', 'evening')
PRICE_BANDS = (1.0, 5.0, 20.0, 100.0)                     # < 1, 1-5, 5-20, 20-100, >= 100, + missing
CATEGORIES = ('policy', 'data', 'trade', 'conflict', 'disaster', 'energy', 'credit', 'politics', 'markets')  # + other
REGION_GROUPS = (
    ('united_states', ('United States',)),
    ('china', ('China',)),
    ('japan', ('Japan',)),
    ('europe', ('European Union', 'United Kingdom', 'Germany')),
    ('middle_east', ('Israel', 'Iran', 'Saudi Arabia')),
    ('russia_ukraine', ('Russia', 'Ukraine')),
    ('americas_other', ('Mexico', 'Canada')),
    ('asia_other', ('India', 'Taiwan')),
)                                                         # + other (a region not listed)
PHRASE_BUCKETS = 64
STOP_WORDS = frozenset(('the', 'an', 'of', 'to', 'in', 'on', 'for', 'and', 'or', 'with', 'at', 'by', 'from', 'as',
                        'is', 'its', 'it', 'after', 'says', 'be', 'are', 'was', 'will', 'has', 'have', 'that', 'this',
                        'than', 'into', 'over', 'new'))
FNV_OFFSET, FNV_PRIME, MASK64 = 0xcbf29ce484222325, 0x100000001b3, (1 << 64) - 1


def _names_market():
    n = ['rating:' + r for r in RATINGS] + ['rating:none']
    n += ['kind:' + k for k in KINDS] + ['kind:other']
    n += ['tag:' + t for t in TAGS]
    n += ['sources']
    n += ['session:' + s for s in SESSIONS]
    n += ['time_of_day']
    for f in ('prior_move', 'gap', 'rvol', 'float'):
        n += [f, f + ':missing']
    n += ['price:<1', 'price:1-5', 'price:5-20', 'price:20-100', 'price:>=100', 'price:missing']
    n += ['phrase:%d' % i for i in range(PHRASE_BUCKETS)]
    return n


def _names_world():
    n = ['category:' + c for c in CATEGORIES] + ['category:other']
    n += ['scheduled', 'surprise', 'surprise:missing']
    n += ['region:' + g for g, _ in REGION_GROUPS] + ['region:other']
    n += ['sources']
    n += ['session:' + s for s in SESSIONS]
    n += ['time_of_day']
    for f in ('spy_move', 'qqq_move', 'vixy_move'):
        n += [f, f + ':missing']
    n += ['phrase:%d' % i for i in range(PHRASE_BUCKETS)]
    return n


MARKET_FEATURES = tuple(_names_market())
WORLD_FEATURES = tuple(_names_world())
MARKET_DIM, WORLD_DIM = len(MARKET_FEATURES), len(WORLD_FEATURES)


def fnv1a64(data: bytes) -> int:
    h = FNV_OFFSET
    for b in data:
        h = ((h ^ b) * FNV_PRIME) & MASK64
    return h


def spec_id(branch: str) -> str:
    """news/market/v1/<16 hex> or news/world/v1/<16 hex> (the gxVectorIndex spec text, at most 63 characters): the
    feature names hashed (a changed list = a new spec)."""
    names = MARKET_FEATURES if branch == 'market' else WORLD_FEATURES
    return 'news/%s/%s/%016x' % (branch, SPEC_VERSION, fnv1a64('\n'.join(names).encode('utf-8')))


def tokens(title: str) -> list:
    """ASCII-lowercased runs of [a-z0-9] of the UTF-8 bytes (any other byte splits), 2+ characters, no stop words."""
    out, cur = [], bytearray()
    for b in (title or '').encode('utf-8'):
        if 65 <= b <= 90:
            b += 32
        if 97 <= b <= 122 or 48 <= b <= 57:
            cur.append(b)
            continue
        if cur:
            out.append(bytes(cur))
            cur = bytearray()
    if cur:
        out.append(bytes(cur))
    return [t for t in out if len(t) >= 2 and t.decode('ascii') not in STOP_WORDS]


def phrase_block(title: str) -> list:
    v = [0.0] * PHRASE_BUCKETS
    ts = tokens(title)
    grams = ts + [ts[i] + b' ' + ts[i + 1] for i in range(len(ts) - 1)]
    for g in grams:
        v[fnv1a64(g) % PHRASE_BUCKETS] += 1.0
    s = 0.0
    for x in v:
        s += x * x
    if s > 0:
        n = math.sqrt(s)
        v = [x / n for x in v]
    return v


def _num(x):
    """A finite number, else None (None, NaN, inf, a string: not known)."""
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        return None
    x = float(x)
    return x if math.isfinite(x) else None


def _clip(x, lo, hi):
    return lo if x < lo else hi if x > hi else x


def _onehot(value, choices):
    v = [0.0] * (len(choices) + 1)
    v[choices.index(value) if value in choices else len(choices)] = 1.0
    return v


def _sources(n):
    n = _num(n)
    return _clip(math.log10(1.0 + n) / 1.0, 0.0, 1.0) if n is not None and n > 0 else 0.0     # 9 sources = 1


def _session(s):
    v = [0.0] * len(SESSIONS)
    if s in SESSIONS:
        v[SESSIONS.index(s)] = 1.0
    return v


def _tod(m):
    m = _num(m)
    return _clip(m / 1440.0, 0.0, 1.0) if m is not None else 0.0


def _move(x):
    """A percent move: clip(x / 20, -1, 1) and its missing flag."""
    x = _num(x)
    return [0.0, 1.0] if x is None else [_clip(x / 20.0, -1.0, 1.0), 0.0]


def _f32(v):
    return [struct.unpack('<f', struct.pack('<f', x))[0] for x in v]


def market_vector(inp: dict) -> list:
    v = _onehot(inp.get('rating'), RATINGS)
    v += _onehot(inp.get('kind'), KINDS)
    tags = set(inp.get('tags') or [])
    v += [1.0 if t in tags else 0.0 for t in TAGS]
    v.append(_sources(inp.get('sources')))
    v += _session(inp.get('session'))
    v.append(_tod(inp.get('et_minutes')))
    v += _move(inp.get('prior_move_pct'))
    v += _move(inp.get('gap_pct'))
    r = _num(inp.get('rvol'))                                # relative volume 0.01-100: log10 / 2 into [-1, 1]
    v += [0.0, 1.0] if r is None or r <= 0 else [_clip(math.log10(r) / 2.0, -1.0, 1.0), 0.0]
    f = _num(inp.get('float_shares'))                        # 1 M - 10 B shares: (log10 - 6) / 4 into [0, 1]
    v += [0.0, 1.0] if f is None or f <= 0 else [_clip((math.log10(f) - 6.0) / 4.0, 0.0, 1.0), 0.0]
    p = _num(inp.get('price'))
    band = [0.0] * (len(PRICE_BANDS) + 2)
    if p is None or p <= 0:
        band[-1] = 1.0
    else:
        band[sum(1 for b in PRICE_BANDS if p >= b)] = 1.0
    v += band
    v += phrase_block(inp.get('title') or '')
    assert len(v) == MARKET_DIM
    return _f32(v)


def world_vector(inp: dict) -> list:
    v = _onehot(inp.get('category'), CATEGORIES)
    v.append(1.0 if inp.get('scheduled') is True else 0.0)
    s = _num(inp.get('surprise'))                            # in typical moves: / 3 into [-1, 1]
    v += [0.0, 1.0] if s is None else [_clip(s / 3.0, -1.0, 1.0), 0.0]
    regions = set(inp.get('regions') or [])
    known = set()
    for _, names in REGION_GROUPS:
        hit = any(n in regions for n in names)
        known.update(names)
        v.append(1.0 if hit else 0.0)
    v.append(1.0 if regions - known else 0.0)
    v.append(_sources(inp.get('sources')))
    v += _session(inp.get('session'))
    v.append(_tod(inp.get('et_minutes')))
    for k in ('spy_move_pct', 'qqq_move_pct', 'vixy_move_pct'):
        v += _move(inp.get(k))
    v += phrase_block(inp.get('title') or '')
    assert len(v) == WORLD_DIM
    return _f32(v)
