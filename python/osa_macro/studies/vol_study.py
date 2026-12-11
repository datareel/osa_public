# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Macro event volatility + reaction + multi-day drift study (11/10). Alpaca keys from the environment only.
Writes JSON results to the scratchpad; prints summaries only (never keys)."""
import os
import csv
import datetime as dt
import json
import statistics as st
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / 'osa_macro'))
sys.path.insert(0, str(REPO / 'osa_news'))
from osa_macro import reaction, scale  # noqa: E402
from osa_news import bars  # noqa: E402

OUT = Path(os.environ.get('MACRO_STUDY_DIR', '.')).resolve()
ET = reaction.ET
D = dt.date.fromisoformat

# FOMC decisions: the Fed page (fetched 11/10). CPI: 2026-11-10 from the BLS page; the rest from memory, NOT on the
# BLS page fetched (it lists Oct 2026 on): used for the study only, each checked for an 08:30 volume spike.
FOMC = ['2025-01-29', '2025-03-19', '2025-05-07', '2025-06-18', '2025-07-30', '2025-09-17', '2025-10-29',
        '2025-12-10', '2026-01-28', '2026-03-18', '2026-04-29', '2026-06-17', '2026-07-29', '2026-09-16',
        '2026-10-28']
CPI_CONFIRMED = ['2026-11-10']
CPI_MEMORY = ['2025-01-15', '2025-02-12', '2025-03-12', '2025-04-10', '2025-05-13', '2025-06-11', '2025-07-15',
              '2025-08-12', '2025-09-11', '2025-10-24', '2026-01-13', '2026-02-11', '2026-03-11', '2026-04-10',
              '2026-05-12', '2026-06-10', '2026-07-14', '2026-08-12', '2026-09-11', '2026-10-14']
NFP = ['2026-11-06']
INTRA = ['SPY', 'QQQ', 'IWM', 'TLT', 'UUP']
SECTORS = {'small_caps': 'IWM', 'tech_growth': 'QQQ', 'growth_spec': 'ARKK', 'financials': 'XLF', 'regional_banks': 'KRE',
           'homebuilders': 'ITB', 'reits': 'XLRE', 'utilities': 'XLU', 'tech': 'XLK', 'long_bonds': 'TLT'}


def fetch_day(syms, day, start=(7, 30), end=(16, 5)):
    s = dt.datetime.combine(day, dt.time(*start), tzinfo=ET)
    e = dt.datetime.combine(day, dt.time(*end), tzinfo=ET)
    for i in range(3):
        try:
            return bars.alpaca_bars_many(list(syms), s, e, timeframe='1Min', adjustment='raw', timeout=20)
        except bars.BarsError as err:
            print('retry', day, err)
            time.sleep(3)
    return {}


def weekdays(a, b):
    d = a
    while d <= b:
        if d.weekday() < 5:
            yield d
        d += dt.timedelta(days=1)


def main():
    cache = OUT / 'minute_cache'
    cache.mkdir(exist_ok=True)
    event_days = set(FOMC + CPI_CONFIRMED + CPI_MEMORY + NFP)
    normal = [d for i, d in enumerate(weekdays(D('2025-01-06'), D('2026-11-09')))
              if d.isoformat() not in event_days and i % 6 == 0]
    holidays = {'2025-01-01', '2025-01-09', '2025-01-20', '2025-02-17', '2025-04-18', '2025-05-26', '2025-06-19',
                '2025-07-04', '2025-09-01', '2025-11-27', '2025-12-25', '2026-01-01', '2026-01-19', '2026-02-16',
                '2026-04-03', '2026-05-25', '2026-06-19', '2026-07-03', '2026-09-07'}
    normal = [d for d in normal if d.isoformat() not in holidays]
    days = sorted({D(x) for x in event_days} | set(normal))
    data = {}
    for d in days:
        f = cache / f"{d}.json"
        if f.exists():
            data[d] = json.loads(f.read_text())
            continue
        got = fetch_day(INTRA, d)
        f.write_text(json.dumps(got))
        data[d] = got
        time.sleep(0.4)
    print('days', len(days), 'normal', len(normal))
    res = {'events': [], 'normal': []}
    def stats_at(d, hh, mm):
        at = dt.datetime.combine(d, dt.time(hh, mm))
        row = {}
        for s in INTRA:
            rows = data[d].get(s) or []
            w15 = reaction.window_stats(rows, at, 15, (0.25, 0.5, 1.0))
            w30 = reaction.window_stats(rows, at, 30, (0.25, 0.5, 1.0))
            mv = reaction.moves(rows, at)
            row[s] = {'r15': w15 and w15['range_pct'], 'r30': w30 and w30['range_pct'],
                      'stop15': w15 and w15['stopped'], 'stop30': w30 and w30['stopped'], 'moves': mv}
        # volume spike check: the 08:30 / 14:00 minute volume vs the median of the 10 minutes before (SPY)
        sp = reaction._series(data[d].get('SPY') or [])
        vol = {reaction.et_naive(r['t']): r.get('v', 0) for r in (data[d].get('SPY') or [])}
        before = [vol.get(at - dt.timedelta(minutes=k)) for k in range(1, 11)]
        before = [b for b in before if b]
        row['spike'] = round(vol.get(at, 0) / st.median(before), 1) if before and vol.get(at) else None
        return row
    for d in days:
        kind = ('FOMC' if d.isoformat() in FOMC else 'CPI' if d.isoformat() in CPI_CONFIRMED + CPI_MEMORY
                else 'NFP' if d.isoformat() in NFP else None)
        for hh, mm, tag in ((8, 30, '0830'), (14, 0, '1400')):
            r = stats_at(d, hh, mm)
            rec = {'day': d.isoformat(), 'kind': kind, 'at': tag, 'stats': r,
                   'confirmed': d.isoformat() in FOMC + CPI_CONFIRMED + NFP}
            if kind and ((kind == 'FOMC' and tag == '1400') or (kind != 'FOMC' and tag == '0830')):
                rx = reaction.reaction_of({s: data[d].get(s) or [] for s in ('SPY', 'QQQ', 'TLT', 'UUP')},
                                          dt.datetime.combine(d, dt.time(hh, mm)))
                rec['reaction'] = rx
                res['events'].append(rec)
            elif kind is None:
                res['normal'].append(rec)
    (OUT / 'vol_study.json').write_text(json.dumps(res, default=str))
    # daily bars for drift
    tam = sorted({r['Ticker'] for r in csv.DictReader(open(Path.home() / 'osa_data/screeners/tam/reports/tam_candidates.csv'))})
    sect = {r['Ticker']: r.get('Sector', '') for r in csv.DictReader(open(Path.home() / 'osa_data/screeners/tam/reports/tam_candidates.csv'))}
    syms = sorted(set(SECTORS.values()) | {'SPY', 'QQQ', 'IWM'} | {t.replace('-', '.') for t in tam})
    f = OUT / 'daily_cache.json'
    if f.exists():
        daily = json.loads(f.read_text())
    else:
        s = dt.datetime(2024, 12, 1, tzinfo=dt.timezone.utc)
        daily = {}
        for i in range(0, len(syms), 50):
            got = bars.alpaca_bars_many(syms[i:i + 50], s, None, timeframe='1Day', adjustment='all', timeout=30)
            daily.update(got)
            time.sleep(0.5)
        f.write_text(json.dumps(daily))
    (OUT / 'tam_sectors.json').write_text(json.dumps(sect))
    print('daily symbols', len(daily))
    # the SIP list tickers on the two event days in our data, and the day before / after at the same time
    lists = {'2026-11-10': ['SMX', 'SECZ', 'PDYN', 'TTEC', 'QMCO', 'PIII', 'CSQR', 'PXLW', 'MI', 'PEPG'],
             '2026-10-28': ['FTFT', 'BOOM', 'PRME', 'LUNG', 'KIDS', 'PACB', 'DNA', 'GCTK', 'NAUT', 'SKHU']}
    near = {'2026-11-10': ['2026-11-09', '2026-11-10'], '2026-10-28': ['2026-10-27', '2026-10-28', '2026-10-29']}
    lm = {}
    for ev, tks in lists.items():
        for d in near[ev]:
            f = OUT / 'minute_cache' / f"list_{ev}_{d}.json"
            if not f.exists():
                f.write_text(json.dumps(fetch_day(tks, D(d), (4, 0), (16, 5))))
            lm[f"{ev}|{d}"] = json.loads(f.read_text())
    print('list days', len(lm))


if __name__ == '__main__':
    main()
