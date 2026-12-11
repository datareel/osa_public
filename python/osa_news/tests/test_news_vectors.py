# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The news story vectors, frozen spec v1 (osa_news/vectors.py, the development version) and its C++ twin
(cpp/osa_news_db/news_vector_spec.h through cpp/bin/osa_news_vector): the layout, the missing flags, the phrase block,
the spec id, and the same float32 bits from both on thousands of seeded inputs with every edge (NaN, None, a bool or a
string for a number, zero, negatives, huge values, band boundaries, unknown labels, non-ASCII titles).
The C++ twin is built in osa_prod (cmake --build B --target osa_news_vector): the parity test runs it from
$OSA_NEWS_VECTOR_BIN, else ~/git/osa_prod/cpp/bin/osa_news_vector, and is skipped when neither is built."""

import json
import math
import os
import random
import struct
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

from osa_news import vectors as V

BIN = os.environ.get('OSA_NEWS_VECTOR_BIN') or os.path.join(os.path.expanduser('~'), 'git', 'osa_prod', 'cpp', 'bin',
                                                             'osa_news_vector')


def bits(v):
    return ['%08x' % struct.unpack('<I', struct.pack('<f', x))[0] for x in v]


class Spec(unittest.TestCase):
    def test_layout_and_spec_ids(self):
        self.assertEqual((V.MARKET_DIM, V.WORLD_DIM), (111, 99))
        self.assertEqual(len(set(V.MARKET_FEATURES)), V.MARKET_DIM)
        self.assertRegex(V.spec_id('market'), r'^news/market/v1/[0-9a-f]{16}$')
        self.assertLessEqual(len(V.spec_id('market')), 63)         # gxVectorIndex keeps 63 characters
        self.assertNotEqual(V.spec_id('market'), V.spec_id('world'))

    def test_missing_market_data_has_flags_not_guesses(self):
        v = V.market_vector({'title': 'Acme wins contract', 'rating': 'up_lot'})
        f = dict(zip(V.MARKET_FEATURES, v))
        for k in ('prior_move', 'gap', 'rvol', 'float'):
            self.assertEqual((f[k], f[k + ':missing']), (0.0, 1.0), k)
        self.assertEqual(f['price:missing'], 1.0)
        v = V.market_vector({'title': 'x', 'prior_move_pct': 10.0, 'gap_pct': -40.0, 'rvol': 100.0,
                             'float_shares': 1e7, 'price': 5.0})
        f = dict(zip(V.MARKET_FEATURES, v))
        self.assertEqual((f['prior_move'], f['prior_move:missing'], f['gap']), (0.5, 0.0, -1.0))   # clipped
        self.assertEqual((f['rvol'], f['price:5-20']), (1.0, 1.0))
        self.assertAlmostEqual(f['float'], 0.25)
        self.assertEqual(V.market_vector({'rvol': 0.0, 'float_shares': -5})[V.MARKET_FEATURES.index('rvol:missing')], 1.0)

    def test_unknown_labels_and_world_flags(self):
        f = dict(zip(V.MARKET_FEATURES, V.market_vector({'rating': 'meh', 'kind': 'blog', 'tags': ['Nope', 'Earnings']})))
        self.assertEqual((f['rating:none'], f['kind:other'], f['tag:Earnings']), (1.0, 1.0, 1.0))
        f = dict(zip(V.WORLD_FEATURES, V.world_vector({'category': 'policy', 'scheduled': True,
                                                        'regions': ['Germany', 'Brazil'], 'spy_move_pct': 1.0})))
        self.assertEqual((f['category:policy'], f['scheduled'], f['region:europe'], f['region:other']), (1.0, 1.0, 1.0, 1.0))
        self.assertEqual((f['surprise:missing'], f['spy_move'], f['qqq_move:missing']), (1.0, 0.05000000074505806, 1.0))

    def test_phrase_block(self):
        a = V.market_vector({'title': 'Fed cuts rates by 25 basis points'})
        b = V.market_vector({'title': 'FED CUTS RATES, by 25 basis-points!'})
        self.assertEqual(a[-64:], b[-64:])                         # case and punctuation do not matter
        self.assertAlmostEqual(sum(x * x for x in a[-64:]), 1.0, 5)
        self.assertEqual(V.tokens('The Fed: rate cut is on'), [b'fed', b'rate', b'cut'])
        self.assertEqual(V.market_vector({'title': ''})[-64:], [0.0] * 64)

    def test_deterministic(self):
        inp = {'title': 'Zetapharm wins FDA approval', 'rating': 'explode', 'kind': 'press_release', 'tags': ['Regulatory'],
               'sources': 3, 'session': 'pre', 'et_minutes': 450, 'rvol': 7.5, 'price': 2.4}
        self.assertEqual(V.market_vector(inp), V.market_vector(dict(inp)))


def random_inputs(n, seed=20261114):
    rnd = random.Random(seed)
    words = ['Fed', 'cuts', 'rates', 'Acme', 'FDA', 'approval', 'trial', 'Phase', '3', 'tariffs', 'China', 'offering',
             'the', 'of', 'Q3', 'earnings', 'beat', 'guidance', 'raises', 'Zürich', 'café', '—', 'S-3', '424B5',
             'résumé', 'CEO', 'resigns', 'a', 'x', '2026', 'merger', 'oil', 'OPEC', 'jobs', 'CPI', 'ÄÖÜ', '日本']
    specials = [None, float('nan'), float('inf'), -float('inf'), True, False, 'abc', 0, 0.0, -0.0, -1.0, 1.0, 5.0,
                20.0, 100.0, 1e-300, 1e300, -1e300, 0.999999, 4.99999999, 19.99999999, 99.9999999, 1e6, 1e10, 1e12]

    def number(scale):
        r = rnd.random()
        if r < 0.25:
            return rnd.choice(specials)
        return rnd.uniform(-scale, scale) if r < 0.7 else rnd.lognormvariate(0, 3)

    out = []
    for i in range(n):
        title = ' '.join(rnd.choice(words) for _ in range(rnd.randint(0, 14)))
        if rnd.random() < 0.5:
            inp = {'title': title, 'rating': rnd.choice(list(V.RATINGS) + ['', 'meh', None, 7]),
                   'kind': rnd.choice(list(V.KINDS) + ['other', None]), 'session': rnd.choice(list(V.SESSIONS) + ['', 'x']),
                   'tags': rnd.sample(list(V.TAGS) + ['Nope'], rnd.randint(0, 4)), 'sources': number(10),
                   'et_minutes': number(1500), 'prior_move_pct': number(60), 'gap_pct': number(60), 'rvol': number(200),
                   'float_shares': number(1e10), 'price': number(150)}
            for k in list(inp):
                if rnd.random() < 0.08:
                    del inp[k]
            out.append(('market', inp))
        else:
            inp = {'title': title, 'category': rnd.choice(list(V.CATEGORIES) + ['other', None]),
                   'scheduled': rnd.choice([True, False, None, 1, 'yes']), 'surprise': number(10),
                   'regions': rnd.sample(['United States', 'China', 'Germany', 'Iran', 'Brazil', 'Ukraine', 'India',
                                          'Canada', 'Mars'], rnd.randint(0, 3)),
                   'sources': number(10), 'session': rnd.choice(list(V.SESSIONS) + ['']),
                   'et_minutes': number(1500), 'spy_move_pct': number(10), 'qqq_move_pct': number(10),
                   'vixy_move_pct': number(40)}
            for k in list(inp):
                if rnd.random() < 0.08:
                    del inp[k]
            out.append(('world', inp))
    return out


def to_json(x):
    """JSON the way both sides read it: NaN / inf as null would hide them, so they are written as JSON numbers
    nlohmann rejects... instead: non-finite floats become the string 'nan' (a string = not known on both sides)."""
    if isinstance(x, float) and not math.isfinite(x):
        return 'nan'
    if isinstance(x, dict):
        return {k: to_json(v) for k, v in x.items()}
    if isinstance(x, list):
        return [to_json(v) for v in x]
    return x


@unittest.skipUnless(os.access(BIN, os.X_OK), 'osa_prod cpp/bin/osa_news_vector is not built (OSA_NEWS_VECTOR_BIN)')
class Parity(unittest.TestCase):
    def test_python_and_cpp_give_the_same_float32_bits(self):
        spec = json.loads(subprocess.run([BIN, '--spec'], capture_output=True, text=True, timeout=30).stdout)
        self.assertEqual((spec['market']['spec'], spec['world']['spec']), (V.spec_id('market'), V.spec_id('world')))
        self.assertEqual(spec['market']['features'], list(V.MARKET_FEATURES))
        self.assertEqual(spec['world']['features'], list(V.WORLD_FEATURES))
        cases = random_inputs(4000)
        lines = ''.join(json.dumps({'branch': b, 'in': to_json(i)}, ensure_ascii=False) + '\n' for b, i in cases)
        r = subprocess.run([BIN], input=lines, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        got = r.stdout.splitlines()
        self.assertEqual(len(got), len(cases))
        bad = 0
        for (b, inp), line in zip(cases, got):
            js = json.loads(json.dumps(to_json(inp), ensure_ascii=False))     # what the C++ side read
            py = V.market_vector(js) if b == 'market' else V.world_vector(js)
            want = '%d %s' % (len(py), ' '.join(bits(py)))
            if line != want:
                bad += 1
                if bad <= 3:
                    print('MISMATCH', b, json.dumps(js)[:300], '\n  py ', want[:200], '\n  cpp', line[:200])
        self.assertEqual(bad, 0, f'{bad} of {len(cases)} vectors differ')


if __name__ == '__main__':
    unittest.main()
