# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""compare_live.py CPP_OUT PY_OUT SYMBOL: one symbol's answers from cpp/bin/osa_ticker_reader and from
python/osa_yahoo/ticker_serve.py (the same request file), op by op: who answered, the coverage and the differences.
Test tool only (automate/tests/run_osa_ticker_reader_tests.sh --live); nothing in production reads it."""
import json
import sys

FAM_KEYS = ['currentPrice', 'trailingEps', 'forwardEps', 'trailingPE', 'forwardPE', 'trailingPegRatio', 'priceToBook', 'bookValue',
            'priceToSalesTrailing12Months', 'enterpriseToEbitda', 'returnOnEquity', 'returnOnAssets', 'profitMargins',
            'operatingMargins', 'grossMargins', 'revenueGrowth', 'earningsGrowth', 'freeCashflow', 'operatingCashflow',
            'currentRatio', 'quickRatio', 'totalCash', 'totalDebt', 'totalRevenue', 'ebitda', 'enterpriseValue', 'marketCap',
            'trailingAnnualDividendYield', 'payoutRatio', 'targetMeanPrice', 'targetHighPrice', 'targetLowPrice',
            'recommendationMean', 'numberOfAnalystOpinions', 'fiftyTwoWeekHigh', 'fiftyTwoWeekLow', 'beta', 'fullTimeEmployees',
            'floatShares', 'sharesShort', 'shortPercentOfFloat', 'shortRatio', 'averageVolume', 'averageVolume10days',
            'heldPercentInsiders', 'heldPercentInstitutions', 'longName', 'exchange', 'sector', 'industry', 'city', 'state',
            'country', 'website', 'quoteType', 'recommendationKey', 'currency', 'debtToEquity', 'lastSplitFactor', 'lastSplitDate']
ALTMAN = ['Total Assets', 'Current Assets', 'Current Liabilities', 'Retained Earnings', 'Stockholders Equity',
          'Total Liabilities Net Minority Interest', 'Working Capital', 'EBIT', 'Operating Income']


def answers(path):
    out = [json.loads(l) for l in open(path) if l.strip()]
    return out[1:]                              # line 1 is {"ready": true}


def rel(a, b):
    try:
        a, b = float(a), float(b)
    except (TypeError, ValueError):
        return None
    return 0.0 if a == b else abs(a - b) / max(abs(a), abs(b))


def latest(st, label):
    if not st or label not in st['index']:
        return None
    for v in st['rows'][st['index'].index(label)]:
        if isinstance(v, (int, float)):
            return v
    return None


cpp, py, sym = answers(sys.argv[1]), answers(sys.argv[2]), sys.argv[3]
ops = ['history', 'options', 'chain', 'news', 'upgrades', 'calendar', 'info', 'profile', 'splits', 'balance', 'income']
print(f'== {sym}')
for op, c, p in zip(ops, cpp, py):
    ce, pe = 'error' in c, 'error' in p
    head = f'  {op:9s} cpp={"ERROR " + c.get("type", "") if ce else "ok"} py={"ERROR " + p.get("type", "") if pe else "ok"}'
    note = ''
    if ce or pe:
        note = (c.get('error', '') if ce else '')[:80] + (' | py: ' + p.get('error', '')[:80] if pe else '')
    elif op == 'history':
        cb, pb = c['bars'], p['bars']
        note = f'bars {len(cb["index"])} vs {len(pb["index"])}, last close {cb["c"][-1]} vs {pb["c"][-1]} (rel {rel(cb["c"][-1], pb["c"][-1]):.4f})'
    elif op == 'options':
        a, b = set(c['expirations']), set(p['expirations'])
        note = f'expirations {len(a)} vs {len(b)}, common {len(a & b)}, only cpp {sorted(a - b)[:3]}, only py {sorted(b - a)[:3]}'
    elif op == 'chain':
        def oi(f):
            return sum(r[f['columns'].index('openInterest')] or 0 for r in f['rows']) if f else 0
        def ivs(f):
            return sum(1 for r in f['rows'] if (r[f['columns'].index('impliedVolatility')] or 0) > 0.001) if f else 0
        note = (f'calls {len(c["calls"]["rows"])} vs {len(p["calls"]["rows"])}, puts {len(c["puts"]["rows"])} vs {len(p["puts"]["rows"])}, '
                f'call OI {oi(c["calls"])} vs {oi(p["calls"])}, calls with IV {ivs(c["calls"])} vs {ivs(p["calls"])}, '
                f'columns same: {c["calls"]["columns"] == p["calls"]["columns"]}')
    elif op == 'news':
        note = f'items {len(c["news"])} vs {len(p["news"])}'
    elif op == 'upgrades':
        cu, pu = c['upgrades'], p['upgrades']
        note = f'rows {len(cu["rows"]) if cu else 0} vs {len(pu["rows"]) if pu else 0}; columns same: {bool(cu and pu and cu["columns"] == pu["columns"])}'
    elif op == 'calendar':
        note = f'earnings {(c["calendar"] or {}).get("Earnings Date")} vs {(p["calendar"] or {}).get("Earnings Date")}, ex-div {(c["calendar"] or {}).get("Ex-Dividend Date")} vs {(p["calendar"] or {}).get("Ex-Dividend Date")}'
    elif op == 'info':
        parts = []
        for k in sorted(p['info']):
            cv, pv = (c['info'].get(k) or {}).get('v'), p['info'][k]['v']
            r = rel(cv, pv)
            parts.append(f'{k} {cv} vs {pv}' + (f' ({r:.2f})' if r is not None else ''))
        note = '; '.join(parts)
    elif op == 'profile':
        ci, pi = c['info'], p['info']
        have = [k for k in FAM_KEYS if pi.get(k) is not None]
        both = [k for k in have if ci.get(k) is not None]
        far = [f'{k} {ci[k]} vs {pi[k]}' for k in both if rel(ci[k], pi[k]) is not None and rel(ci[k], pi[k]) > 0.10]
        note = (f'FAM keys {len(both)} of {len(have)} that yfinance has (cpp only: {[k for k in FAM_KEYS if ci.get(k) is not None and pi.get(k) is None]}); '
                f'missing {[k for k in have if ci.get(k) is None]}; over 10% apart: {far}')
    elif op == 'splits':
        note = f'{c["splits"][-3:]} vs {p["splits"][-3:]}'
    elif op in ('balance', 'income'):
        cs, ps = c['statement'], p['statement']
        parts = []
        for k in ALTMAN:
            a, b = latest(cs, k), latest(ps, k)
            if a is None and b is None:
                continue
            r = rel(a, b)
            parts.append(f'{k} {a} vs {b}' + (f' ({r:.3f})' if r is not None else ''))
        note = '; '.join(parts)
    print(head + ('\n      ' + note if note else ''))
