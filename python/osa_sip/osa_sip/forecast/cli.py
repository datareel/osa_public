# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
osa_forecast.py (automate/osa_forecast.sh): the forecast cone's Python side.

  fit       samples from the archived lists + bars, forecast_model.json (calibration.json only when missing or
            --reset-calibration); --dry-run writes nothing
  backtest  the walk-forward backtest against the baseline, CSV + JSON in --out (a scratch folder)
  score     score the day's forecasts, move the band factors, rewrite forecast_scores.json, ingest the database
  cone      a run's cones: the JSON, the JSONL, the charts and the database pass (forecast/cone.py; the port of
            osa_prod's cpp/bin/osa_sip_cone)
  eval      the reference forecasts of a run as JSON (what the cone computes; the parity test)
  bars      fetch a day's 5 minute bars (the day's list tickers + SPY) into a bars folder, for fits and backtests
  show      the model and the latest scores
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import datetime
import io
import json
import os
import sys

from . import spec


def _data(args) -> str:
    return args.data or os.environ.get('OSA_DATA') or os.path.expanduser('~/osa_data')


def _archive_dirs(args, data):
    if args.archive:
        return args.archive
    rep = os.path.join(data, 'screeners', 'sip', 'reports')
    return [os.path.join(rep, 'archive')] + [os.path.join(data, r, 'internal', 'screeners', 'sip', 'reports', 'archive')
                                             for r in ('var', 'proc')]


def _bars_dirs(args, data):
    if args.bars:
        return args.bars
    return [os.path.join(data, 'proc', 'osa_forecast', 'bars'), os.path.join(data, 'proc', 'osa_forecast', 'inputs')]


def _days_filter(args):
    if not getattr(args, 'days_back', None):
        return None
    today = datetime.date.today()
    return {(today - datetime.timedelta(days=i)).isoformat() for i in range(args.days_back + 1)}


def log(msg):
    print(msg, file=sys.stderr, flush=True)


def cmd_fit(args):
    from . import fit
    data = _data(args)
    samples = fit.collect(_archive_dirs(args, data), _bars_dirs(args, data), args.follow_min, _days_filter(args), log)
    if not samples:
        log("no samples: nothing fit (check --archive and --bars)")
        return 1
    fit_date = args.fit_date or datetime.date.today().isoformat()
    model, cal = fit.fit_selected(samples, fit_date, args.holdout_days, log=log)
    model['samples'] = len(samples)
    model['days'] = sorted({s.day for s in samples})
    out = args.out or spec.model_dir(data)
    print(json.dumps({'samples': len(samples), 'days': len(model['days']), 'n': model['n'], 'calibration': cal,
                      'selection': model.get('selection')},
                     indent=1, sort_keys=True))
    if args.dry_run:
        log("dry run: nothing written")
        return 0
    fit.write_model(model, os.path.join(out, 'forecast_model.json'))
    cpath = os.path.join(out, 'calibration.json')
    if args.reset_calibration or not os.path.exists(cpath):
        cal['updated'] = datetime.datetime.now().isoformat(timespec='seconds')
        fit.write_model(cal, cpath)
    log(f"wrote {out}/forecast_model.json ({len(samples)} samples, {len(model['days'])} days)")
    return 0


def cmd_backtest(args):
    from . import fit
    data = _data(args)
    if not args.out:
        log("--out DIR is required (a scratch folder)")
        return 2
    samples = fit.collect(_archive_dirs(args, data), _bars_dirs(args, data), args.follow_min, _days_filter(args), log)
    res = fit.backtest(samples, args.min_train_days, log)
    os.makedirs(args.out, exist_ok=True)
    rows = res['rows']
    if rows:
        keys = sorted({k for r in rows for k in r})
        with open(os.path.join(args.out, 'backtest_rows.csv'), 'w', newline='') as fh:
            w = csv.DictWriter(fh, fieldnames=keys)
            w.writeheader()
            w.writerows(rows)
    with open(os.path.join(args.out, 'backtest_summary.json'), 'w') as fh:
        json.dump(res['summary'], fh, indent=1)
    for s in res['summary']:
        if s['horizon'] == 't1_first':
            print(f"{s['session']:8s} T1 first  n={s['n']:5d}  hit {s['hit_rate']:.0%}  Brier {s['brier']:.3f} "
                  f"(base {s['base_brier']:.3f}, skill {s['brier_skill']:+.1%})")
        else:
            print(f"{s['session']:8s} {s['horizon']:>3}m  n={s['n']:5d}  25-75% {s['cover50']:.0%} (base "
                  f"{s['base_cover50']:.0%})  10-90% {s['cover80']:.0%} (base {s['base_cover80']:.0%})  interval skill "
                  f"{s['interval_skill']:+.1%}")
    return 0 if rows else 1


def cmd_score(args):
    from . import score
    data = _data(args)
    res = score.score(data, args.day, args.bars or (), ingest=not args.no_db, log=log)
    sess = res['report']['sessions']
    for s in spec.SESSIONS:
        t = sess[s]['today']
        if t.get('n'):
            print(f"{s:8s} today n={t['n']} score {t['score']} 25-75% {t['cover50']:.0%} 10-90% {t['cover80']:.0%}")
    return 0


def cmd_eval(args):
    data = _data(args)
    model = spec.load_json(args.model) if args.model else None
    cal = spec.load_json(args.calibration, {}) if args.calibration else None
    out = spec.run_forecasts(data, args.stamp, args.phase, model, cal, args.list or None, args.bars_file)
    print(json.dumps(out))
    return 0 if out else 1


def cmd_cone(args):
    from . import cone
    return cone.run_args(args)


def cmd_bars(args):
    """A day's 5 minute bars (4:00-20:00) for every ticker on that day's archived lists + SPY."""
    from . import fit
    sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..')))
    from osa_sip.marketdata import make_provider
    data = _data(args)
    day = args.day
    tickers = {'SPY'}
    for stamp, kind, path in fit.archived_lists(_archive_dirs(args, data)):
        if spec.parse_stamp(stamp)[0] == day:
            tickers.update(r['Ticker'] for r in spec.read_list(path))
    out = args.out or os.path.join(data, 'proc', 'osa_forecast', 'bars')
    os.makedirs(out, exist_ok=True)
    provider = make_provider()
    lines = 0
    path = os.path.join(out, f'{day}.csv')
    buf = io.StringIO(newline='')
    with contextlib.nullcontext(buf) as fh:          # built in memory, written whole below
        w = csv.writer(fh)
        w.writerow(['symbol', 'time_et', 'open', 'high', 'low', 'close', 'volume', 'final'])
        for t in sorted(tickers):
            try:
                df = provider.history(t, args.period, '5m', prepost=True)
            except Exception as e:          # one symbol never stops the rest
                log(f"{t}: {e}")
                continue
            if df is None or len(df) == 0:
                continue
            idx = df.index
            try:
                idx = idx.tz_convert('America/New_York')
            except (TypeError, AttributeError):
                pass
            for ts, row in zip(idx, df.itertuples()):
                if ts.strftime('%Y-%m-%d') != day:
                    continue
                w.writerow([t, ts.strftime('%Y-%m-%d %H:%M'), row.Open, row.High, row.Low, row.Close,
                            int(row.Volume) if row.Volume == row.Volume else 0, 1])
                lines += 1
    from .fit import write_whole
    write_whole(path, buf.getvalue(), tmp=path + '.tmp', newline='')
    log(f"{path}: {len(tickers)} symbols, {lines} bars")
    return 0


def cmd_show(args):
    data = _data(args)
    m = spec.load_json(os.path.join(spec.model_dir(data), 'forecast_model.json'))
    if m:
        print(f"model {m.get('version')} fit {m.get('fit_date')}: {m.get('samples')} samples, days "
              f"{(m.get('days') or ['?'])[0]}..{(m.get('days') or ['?'])[-1]}")
        print(json.dumps(m.get('n'), indent=1))
    else:
        print("no forecast_model.json (the cone draws the baseline)")
    s = spec.load_json(os.path.join(data, 'proc', 'osa_forecast', 'forecast_scores.json'))
    if s:
        print(json.dumps({k: {w: v[w].get('score') for w in v} for k, v in s['sessions'].items()}, indent=1))
    return 0


def build_parser():
    p = argparse.ArgumentParser(prog='osa_forecast', description='The SIP forecast cone (Python side)')
    p.add_argument('--data', default=None, help='OSA data root (default $OSA_DATA)')
    sub = p.add_subparsers(dest='command', required=True)

    def src(s):
        s.add_argument('--archive', action='append', help='archived list folder (repeatable)')
        s.add_argument('--bars', action='append', help='bars folder: <day>.csv files or run inputs (repeatable)')
        s.add_argument('--follow-min', type=int, default=60)
        s.add_argument('--days-back', type=int, default=None)

    s = sub.add_parser('fit')
    src(s)
    s.add_argument('--out', default=None, help='default <data>/var/osa_forecast')
    s.add_argument('--fit-date', default=None)
    s.add_argument('--holdout-days', type=int, default=2)
    s.add_argument('--reset-calibration', action='store_true')
    s.add_argument('--dry-run', action='store_true')
    s.set_defaults(fn=cmd_fit)
    s = sub.add_parser('backtest')
    src(s)
    s.add_argument('--out', required=False)
    s.add_argument('--min-train-days', type=int, default=3)
    s.set_defaults(fn=cmd_backtest)
    s = sub.add_parser('score')
    s.add_argument('--day', default=None)
    s.add_argument('--bars', action='append')
    s.add_argument('--no-db', action='store_true')
    s.set_defaults(fn=cmd_score)
    s = sub.add_parser('eval')
    s.add_argument('--stamp', required=True)
    s.add_argument('--phase', required=True, choices=spec.SESSIONS)
    s.add_argument('--model', default=None)
    s.add_argument('--calibration', default=None)
    s.add_argument('--list', action='append')
    s.add_argument('--bars-file', default=None)
    s.set_defaults(fn=cmd_eval)
    s = sub.add_parser('cone')
    from .cone import add_arguments
    add_arguments(s, data_option=False)             # --data is the top-level option (before the command)
    s.set_defaults(fn=cmd_cone)
    s = sub.add_parser('bars')
    s.add_argument('--day', required=True)
    s.add_argument('--archive', action='append')
    s.add_argument('--out', default=None)
    s.add_argument('--period', default='60d')
    s.set_defaults(fn=cmd_bars)
    s = sub.add_parser('show')
    s.set_defaults(fn=cmd_show)
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        return args.fn(args)
    except OSError as e:
        if not str(e).startswith('cannot write'):
            raise
        log(f"ERROR {e}")              # a failed write (disk full): nothing renamed, exit 1 (as PROD)
        return 1
