# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""compare.py MODE C_ANSWER_FILE PY_ANSWER_FILE: one mode's osa_market_reader answer against the yfinance child's
(run_osa_market_reader_tests.sh --live). Prints one line: the keys / bars both have, the ones only one side has, and the
largest price difference in percent (different sources are expected to differ a little). Exit 0 always (a report)."""

import json
import sys
import time

PRICE_TOL = 2.0          # percent: a price further apart is named


def load(path):
    try:
        with open(path) as f:
            return json.loads(f.readline() or 'null')
    except (OSError, ValueError):
        return None


def pct(a, b):
    try:
        a, b = float(a), float(b)
    except (TypeError, ValueError):
        return None
    if a != a or b != b:
        return None
    return 0.0 if a == b else abs(a - b) / max(abs(a), abs(b), 1e-9) * 100


def compare_map(c, p, name):
    c, p = c or {}, p or {}
    both = sorted(set(c) & set(p))
    only_c, only_p = sorted(set(c) - set(p)), sorted(set(p) - set(c))
    diffs = []
    for k in both:
        if isinstance(c[k], (int, float)) and isinstance(p[k], (int, float)):
            d = pct(c[k], p[k])
            if d is not None and d > 0.5:
                diffs.append(f"{k} {d:.1f}%")
        elif c[k] != p[k]:
            diffs.append(f"{k} {c[k]!r}/{p[k]!r}")
    return (f"{name}: both {len(both)}, reader only {only_c or '-'}, yfinance only {only_p or '-'}, "
            f"differ {diffs or '-'}")


def rows_of(doc, mode):
    """{symbol: {time key: close}} of a bars answer."""
    b = (doc or {}).get('bars') if mode != 'slot' else (doc or {}).get('rows')
    if b is None:
        return {}
    if isinstance(b, dict):
        out = {}
        for s, rows in b.items():
            out[s] = {str(r[0])[:19] if isinstance(r[0], str) else int(float(r[0])): r[4] for r in rows}
        return out
    if mode == 'news_bars':
        return {'_': {r['t']: r['c'] for r in b}}
    if mode == 'slot':
        return {'_': {r[0][:19]: r[1] for r in b}}
    ts = [float(r[0]) for r in b]
    if len(ts) > 1 and min(y - x for x, y in zip(ts, ts[1:])) >= 72000:
        # daily bars: the reader dates them at midnight US Eastern, yfinance at midnight UTC: both are that UTC date
        return {'_': {time.strftime('%Y-%m-%d', time.gmtime(t)): r[4] for t, r in zip(ts, b)}}
    return {'_': {int(t): r[4] for t, r in zip(ts, b)}}


def compare_bars(c, p, mode):
    rc, rp = rows_of(c, mode), rows_of(p, mode)
    parts = []
    for s in sorted(set(rc) | set(rp)):
        a, b = rc.get(s, {}), rp.get(s, {})
        both = set(a) & set(b)
        worst, far = 0.0, 0
        for k in both:
            d = pct(a[k], b[k])
            if d is not None:
                worst = max(worst, d)
                far += d > PRICE_TOL
        what = 'volume' if mode == 'slot' else 'close'
        parts.append(f"{s}: reader {len(a)} yfinance {len(b)} same times {len(both)}, max {what} diff {worst:.2f}%"
                     + (f" ({far} over {PRICE_TOL}%)" if far else ''))
    return '; '.join(parts) or 'no bars on either side'


def compare_options(c, p):
    def key(r):
        return (r['type'], r['expiry'], float(r['strike']))
    a = {key(r): r for r in (c or {}).get('contracts', [])}
    b = {key(r): r for r in (p or {}).get('contracts', [])}
    both = set(a) & set(b)
    oi = sum(1 for k in both if pct(a[k]['oi'], b[k]['oi']) not in (None, 0.0))
    exps_a, exps_b = sorted({k[1] for k in a}), sorted({k[1] for k in b})
    return (f"contracts reader {len(a)} yfinance {len(b)} same {len(both)}; expiries {exps_a} / {exps_b}; "
            f"open interest differs on {oi}")


def main():
    mode, cf, pf = sys.argv[1:4]
    c, p = load(cf), load(pf)
    err = [f"{n} error {d['error']}" for n, d in (('reader', c), ('yfinance', p)) if isinstance(d, dict) and 'error' in d]
    if c is None or p is None or err:
        print(f"{mode}: " + ('; '.join(err) or 'an answer is missing'))
        return 0
    if mode == 'yahoo_info':
        print(f"{mode}: ok {c.get('ok')}/{p.get('ok')}; " + compare_map(c.get('fund'), p.get('fund'), 'fund'))
    elif mode in ('news_info', 'engine_info'):
        print(f"{mode}: " + compare_map(c.get('info'), p.get('info'), 'info'))
    elif mode == 'news_options':
        print(f"{mode}: " + compare_options(c, p))
    else:
        extra = ''
        if mode == 'hold_history':
            extra = f"; failed {len(c.get('failed', []))}/{len(p.get('failed', []))}"
        print(f"{mode}: " + compare_bars(c, p, mode) + extra)
    return 0


if __name__ == '__main__':
    sys.exit(main())
