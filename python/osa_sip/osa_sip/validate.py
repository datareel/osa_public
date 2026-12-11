# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Validation backtest of a past day trade top 10.

For a chosen trading day, this re-opens the day trade list that was made for that day and checks what
a fixed-size trade in each pick would have done, following the plan exactly: buy on the dips, sell a
quarter at each target, move the stop to break-even after Target 2, and close anything left at the
session's end. It uses the day's own 5 minute bars (regular and extended hours).

The simulation walks the bars in order. Within a bar it is deliberately pessimistic: a bar that
touches both the stop and a target counts as the stop. Fills are at the plan price, or the bar's open
when the day gapped straight through it.

Each pick's result is written to a per-day validation CSV and report, and appended to the learning
database (validation/learning.jsonl) with the features the model used, so the confidence model can
see what worked and what did not.

This fixed-share replay checks the plan itself, pick by pick. The day's headline number is the trader
replay (replay_trader, broker/replay.py): the real trader run cycle by cycle over the day, with its own
dollar sizing, caps, refusal gates and sessions, which is what the paper account should have done.

Shares are fixed (1000 by default) and split in two: half at the start price, half at the average
down price. "Sell a quarter" means a quarter of the shares that actually filled.

Not financial advice: this is an estimate of what the plan would have done on past bars, with no
slippage or fees, and intraday bars can miss the exact high and low.
"""

from __future__ import annotations

import datetime
import json
import logging
import math
import re
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from .config import FILE_STAMP_FORMAT, Paths
from .daytrade import MARKET_TZ
from .storage import atomic_write_csv, atomic_write_text

log = logging.getLogger('osa_sip.validate')

LEARNING_DB = 'learning.jsonl'
# Features saved for the confidence model (predicted side) and the outcome (actual side)
FEATURE_COLUMNS = ['Day_Trade_Score', 'Collapse_Risk', 'Sessions', 'Warning_Count', 'RVOL', 'ATR_Pct',
                   'Runup_P70', 'Gain_To_Peak_Pct', 'Reward_Risk', 'AH_Change', 'PM_Change',
                   'Earnings_Timing', 'Regression_Adj']     # no news: the file is public
RESULT_COLUMNS = ['DT_Rank', 'Session_Day', 'Ticker', 'Day_Trade_Score', 'Collapse_Risk', 'Outcome', 'Net_Pct',
                  'Net_Dollars', 'Shares_Filled', 'Average_Entry', 'Exit_Reason', 'Targets_Hit', 'Max_Up_Pct',
                  'Max_Down_Pct', 'Reference_Price', 'Buy_Start', 'Add_Price', 'Stop_Exit', 'Sell_Target_1',
                  'Sell_Target_4', 'Session_Open', 'Session_High', 'Session_Low', 'Session_Close', 'Why',
                  'Predicted_Peak_Pct', 'Hit_Target_1', 'Stopped', 'Entered', 'Trader_Result', 'Trader_Net',
                  'Trader_Shares', 'Trader_Session']
# The trader replay's trade rows (sip_validation_<day>_trader.csv)
TRADER_COLUMNS = ['Day', 'Ticker', 'Session', 'Entry', 'Exit_Mode', 'Result', 'Net', 'Net_Pct', 'Shares', 'Cost',
                  'Avg_Buy', 'Avg_Sell', 'Exits']


def _f(value):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(v) or math.isinf(v) else v


def session_bars(bars: pd.DataFrame, day: datetime.date, start_minute: int, end_minute: int) -> pd.DataFrame:
    """The 5 minute bars of one day that start from start_minute up to end_minute (minutes after
    midnight, US Eastern), in order."""
    if bars is None or bars.empty:
        return pd.DataFrame()
    idx = bars.index
    idx = idx.tz_localize(MARKET_TZ) if idx.tz is None else idx.tz_convert(MARKET_TZ)
    bars = bars.set_axis(idx)
    minutes = bars.index.hour * 60 + bars.index.minute
    same_day = bars.index.normalize().date == day if hasattr(bars.index.normalize(), 'date') else \
        [d.date() == day for d in bars.index]
    session = bars[(minutes >= start_minute) & (minutes < end_minute) & pd.Series(same_day, index=bars.index)]
    return session.sort_index()


def regular_session(bars: pd.DataFrame, day: datetime.date) -> pd.DataFrame:
    """The regular-hours 5 minute bars (9:30-16:00 US Eastern) of one day, in order."""
    from . import market_calendar
    # to the early close on an early close day (780 on 11/27; PROD osa_sip_validate day_close_minute, review 11/20)
    return session_bars(bars, day, 570, market_calendar.close_minute(day))


def simulate(plan: dict, session: pd.DataFrame, shares: int = 1000) -> dict:
    """
    Runs the plan against one day's regular-session bars. Returns the fills, exits and P&L.
    plan needs Buy_Start, Add_Price, Stop_Exit and Sell_Target_1..4.
    """
    buy1, buy2 = _f(plan.get('Buy_Start')), _f(plan.get('Add_Price') or plan.get('Buy_Average_Down'))
    stop0 = _f(plan.get('Stop_Exit'))
    targets = [t for t in (_f(plan.get(f'Sell_Target_{i}')) for i in range(1, 5)) if t is not None]
    out = {'Entered': False, 'Stopped': False, 'Shares_Filled': 0, 'Average_Entry': None, 'Net_Dollars': 0.0,
           'Net_Pct': None, 'Exit_Reason': 'no session data', 'Targets_Hit': 0, 'Max_Up_Pct': None,
           'Max_Down_Pct': None, 'Session_Open': None, 'Session_High': None, 'Session_Low': None,
           'Session_Close': None}
    if session.empty or buy1 is None or stop0 is None:
        return out

    leg = shares // 2                       # half at the start price, half at the cost-remediation add
    quarter = max(1, shares // 4)
    legs = [(buy1, leg)] + ([(buy2, shares - leg)] if buy2 is not None else [])
    filled_shares, cost, proceeds = 0, 0.0, 0.0
    stop, hits, remaining_targets = stop0, 0, list(targets)
    position = 0
    avg_entry = None
    stopped = False
    exit_reason = None
    open_px = float(session.iloc[0]['Open'])
    out.update({'Session_Open': round(open_px, 4), 'Session_High': round(float(session['High'].max()), 4),
                'Session_Low': round(float(session['Low'].min()), 4),
                'Session_Close': round(float(session.iloc[-1]['Close']), 4)})

    for _, bar in session.iterrows():
        low, high, bopen = float(bar['Low']), float(bar['High']), float(bar['Open'])
        # fills (buy on a dip to the level, or at the open if it gapped below)
        for i, (level, qty) in enumerate(legs):
            if level is not None and low <= level:
                fill = min(level, bopen)
                filled_shares += qty
                cost += fill * qty
                position += qty
                legs[i] = (None, 0)
        avg_entry = cost / filled_shares if filled_shares else None
        # pessimistic: a bar that hits the stop counts as the stop even if it also tags a target
        if position > 0 and avg_entry is not None and low <= stop:
            fill = min(stop, bopen)
            proceeds += fill * position
            position = 0
            stopped = True
            exit_reason = f"stopped at {stop:.2f}"
            break
        # targets
        if position > 0:
            while remaining_targets and high >= remaining_targets[0]:
                target = remaining_targets.pop(0)
                sell = min(quarter, position)
                proceeds += target * sell
                position -= sell
                hits += 1
                if hits >= 2 and avg_entry is not None:
                    stop = max(stop, avg_entry)   # break-even stop after Target 2
                if position <= 0:
                    exit_reason = f"hit {hits} of {len(targets)} targets"
                    break

    if position > 0:                        # close anything left at the session's end
        close = float(session.iloc[-1]['Close'])
        proceeds += close * position
        if exit_reason is None:
            exit_reason = f"{hits} target(s), rest closed at {close:.2f}" if hits else \
                f"closed at the bell {close:.2f}"
        position = 0
    net = proceeds - cost
    out.update({'Entered': filled_shares > 0, 'Stopped': stopped, 'Shares_Filled': filled_shares,
                'Average_Entry': round(avg_entry, 4) if avg_entry else None, 'Net_Dollars': round(net, 2),
                'Net_Pct': round(net / cost, 4) if cost else None, 'Targets_Hit': hits,
                'Exit_Reason': exit_reason or ('never dipped to the start price' if not filled_shares else 'held'),
                'Max_Up_Pct': round(out['Session_High'] / avg_entry - 1, 4) if avg_entry else None,
                'Max_Down_Pct': round(out['Session_Low'] / avg_entry - 1, 4) if avg_entry else None})
    return out


def classify(sim: dict) -> tuple[str, str]:
    """(outcome, why) from a simulation result."""
    if not sim['Entered']:
        return 'No entry', 'Price never dipped to the start position, so no trade was taken'
    net = sim['Net_Pct']
    hits = sim['Targets_Hit']
    if sim['Stopped']:
        return 'Loss (stopped)', f"Stopped out for {net:+.1%} after {hits} target(s)"
    if net is None:
        return 'No result', sim['Exit_Reason']
    if net > 0.002:
        peak = 'hit every target' if hits >= 4 else f"hit {hits} of 4 targets" if hits else 'closed in profit'
        return 'Win', f"{peak}, {net:+.1%} on the shares filled"
    if net < -0.002:
        return 'Loss', f"closed down {net:+.1%} ({hits} target(s) hit)"
    return 'Breakeven', f"about flat ({net:+.1%})"


@dataclass
class ValidationResult:
    session_day: datetime.date
    rows: list = field(default_factory=list)
    report_html: object = None
    missing: list = field(default_factory=list)
    trader: object = None                 # the trader replay (broker/replay.ReplayResult), when it ran


STAMP_RE = re.compile(r'_(\d{8})_(\d{6})\.csv$')   # the run time in an archived file name
MARKET_OPEN = datetime.time(9, 30)                 # 9:30 AM ET, the day trade list must be actionable by then


def _run_stamp(path) -> datetime.datetime | None:
    """The run time from an archived file name (..._YYYYmmdd_HHMMSS.csv), or None."""
    m = STAMP_RE.search(path.name)
    if not m:
        return None
    try:
        return datetime.datetime.strptime(m.group(1) + m.group(2), '%Y%m%d%H%M%S')
    except ValueError:
        return None


def archived_lists(paths: Paths, day: datetime.date, pattern: str, days_before: int = 4) -> list:
    """
    Archived list files (reports/archive and its history subfolder) whose name matches the regular
    expression `pattern` (with the _YYYYmmdd_HHMMSS stamp) and whose run day is from `days_before`
    days before `day` up to `day`, oldest run first. Every SIP run moves all but the newest few runs into
    archive/history, so a list made in the morning is usually there by the evening.
    """
    first = (day - datetime.timedelta(days=days_before)).strftime('%Y%m%d')
    last = day.strftime('%Y%m%d')
    found = {}
    for folder in (paths.archive / 'history', paths.archive):
        if not folder.is_dir():
            continue
        for path in folder.glob('sip_daytrade_top10_*.csv'):
            m = STAMP_RE.search(path.name)
            if m and first <= m.group(1) <= last and re.fullmatch(pattern, path.name):
                found[path.name] = path           # a copy in archive wins over the one in history
    return sorted(found.values(), key=lambda p: STAMP_RE.search(p.name).group(1, 2))


def _for_day(df: 'pd.DataFrame', day: datetime.date):
    return df[df['Session_Day'].astype(str) == day.isoformat()].reset_index(drop=True)


def find_list_for_day(paths: Paths, day: datetime.date) -> pd.DataFrame | None:
    """
    The day trade list that was actionable going into `day`: the newest list made for `day`
    (Session_Day column) at or before that day's 9:30 AM ET open. With several intraday runs this
    is the pre-open list, so the validation replays the picks a trader actually had at the open, not
    a later intraday list that already "knows" how the day went.
    """
    cutoff = datetime.datetime.combine(day, MARKET_OPEN)
    # the blended list's runs only (sip_daytrade_top10_<stamp>.csv), not the session lists (_pre_ / _post_ ...)
    archive = archived_lists(paths, day, r'sip_daytrade_top10_\d{8}_\d{6}\.csv')
    best = None   # (run stamp, frame) - the latest run for `day` that finished before the open
    for path in archive:
        try:
            df = pd.read_csv(path, dtype={'Ticker': str})
        except Exception:
            continue
        if 'Session_Day' not in df.columns or not (df['Session_Day'].astype(str) == day.isoformat()).any():
            continue
        stamp = _run_stamp(path)
        if stamp is None or stamp > cutoff:        # made during or after the day: not actionable at the open
            continue
        if best is None or stamp > best[0]:
            best = (stamp, df)
    if best is not None:
        return _for_day(best[1], day)
    # Fall back to any list made for the day (an unstamped current file, or a day with only
    # intraday runs and no pre-open one), newest first.
    current = paths.reports / 'sip_daytrade_top10.csv'
    for path in reversed(archive + ([current] if current.exists() else [])):
        try:
            df = pd.read_csv(path, dtype={'Ticker': str})
        except Exception:
            continue
        if 'Session_Day' in df.columns and (df['Session_Day'].astype(str) == day.isoformat()).any():
            return _for_day(df, day)
    return None


def append_learning(paths: Paths, records: list[dict]) -> None:
    """Appends one JSON line per pick to validation/learning.jsonl (the learning database). A day that is
    validated again replaces its earlier records, so the confidence model never counts a pick twice."""
    path = paths.validation / LEARNING_DB
    path.parent.mkdir(parents=True, exist_ok=True)
    days = {r.get('session_day') for r in records}
    kept = []
    for line in (path.read_text(encoding='utf-8').splitlines() if path.exists() else []):
        try:
            rec = json.loads(line)
            if rec.get('session_day') in days:
                continue
            if 'News_Tags' in (rec.get('features') or {}):       # written before news left the public files
                rec['features'].pop('News_Tags')
                line = json.dumps(rec, default=str)
        except (ValueError, AttributeError):
            pass
        if line.strip():
            kept.append(line + '\n')
    lines = ''.join(json.dumps(r, default=str) + '\n' for r in records)
    atomic_write_text(path, ''.join(kept) + lines)


def validate_day(paths: Paths, provider, day: datetime.date, shares: int = 1000,
                 now: datetime.datetime | None = None) -> ValidationResult:
    """Validates the day trade list for one trading day and records every pick's result."""
    result = ValidationResult(session_day=day)
    picks = find_list_for_day(paths, day)
    if picks is None or picks.empty:
        log.error("no day trade list found for %s", day)
        return result

    records = []
    from . import cancel
    for pick in picks.to_dict(orient='records'):
        cancel.check('validation, between picks')
        symbol = str(pick['Ticker'])
        try:
            bars = provider.history_day(symbol, day, '5m')
            session = regular_session(bars, day)
        except Exception as error:
            log.warning("%s: no intraday bars for %s: %s", symbol, day, error)
            result.missing.append(symbol)
            continue
        if session.empty:
            result.missing.append(symbol)
            continue
        sim = simulate(pick, session, shares)
        outcome, why = classify(sim)
        row = {'DT_Rank': pick.get('DT_Rank'), 'Session_Day': day.isoformat(), 'Ticker': symbol,
               'Day_Trade_Score': _f(pick.get('Day_Trade_Score')), 'Collapse_Risk': pick.get('Collapse_Risk'),
               'Outcome': outcome, 'Why': why, 'Predicted_Peak_Pct': _f(pick.get('Gain_To_Peak_Pct')),
               'Hit_Target_1': bool(sim['Targets_Hit'] >= 1),
               'Reference_Price': _f(pick.get('Reference_Price')), 'Buy_Start': _f(pick.get('Buy_Start')),
               'Add_Price': _f(pick.get('Add_Price') or pick.get('Buy_Average_Down')), 'Stop_Exit': _f(pick.get('Stop_Exit')),
               'Sell_Target_1': _f(pick.get('Sell_Target_1')), 'Sell_Target_4': _f(pick.get('Sell_Target_4')),
               **sim}
        result.rows.append(row)
        feature = {k: pick.get(k) for k in FEATURE_COLUMNS}
        feature['Warning_Count'] = len(str(pick.get('Warnings') or '').split(';')) if pick.get('Warnings') else 0
        records.append({'session_day': day.isoformat(), 'ticker': symbol, 'rank': pick.get('DT_Rank'),
                        'features': feature, 'outcome': outcome, 'net_pct': sim['Net_Pct'],
                        'net_dollars': sim['Net_Dollars'], 'targets_hit': sim['Targets_Hit'],
                        'stopped': sim['Stopped'], 'entered': sim['Entered'], 'why': why,
                        'predicted_score': _f(pick.get('Day_Trade_Score')), 'shares': shares})
        log.info("  %-7s rank %s  %-14s %+6.2f%%  %s", symbol, pick.get('DT_Rank'), outcome,
                 100 * (sim['Net_Pct'] or 0), why)

    if records:
        append_learning(paths, records)
    return result


def replay_trader(paths: Paths, provider, day: datetime.date, mode: str = 'paper',
                  active_from: datetime.time | None = None, now: datetime.datetime | None = None,
                  work_dir: Path | None = None, settings_file: Path | None = None):
    """
    The trader replay of `day` (broker/replay.py): the real trader with the mode's settings over the
    archived lists and the day's 5 minute bars. Returns a replay.ReplayResult. work_dir keeps the replay
    ledger (default: a temporary folder); settings_file replaces the mode's settings (osa_trader replay
    --work-dir / --settings-file).
    """
    from .broker import replay
    settings = None
    if settings_file:
        from .broker.settings import TradePaths, TradeSettings
        settings = TradeSettings.load_for_mode(TradePaths(paths.root), mode, Path(settings_file))
    age = ((now or datetime.datetime.now()).date() - day).days
    period = '1mo' if age <= 25 else '60d'          # 5 minute bars go back 60 days at most
    return replay.replay_day(paths.root, day, lambda symbol: provider.history(symbol, period, '5m', prepost=True),
                             mode=mode, settings=settings, work_dir=Path(work_dir) if work_dir else None,
                             active_from=active_from)


def add_trader_columns(rows: list[dict], replay_result) -> None:
    """Each pick's trader replay result next to its fixed-share one: Trader_Result, Trader_Net and
    Trader_Shares (the refusal reason when the trader did not take it)."""
    trades = {t['Ticker']: t for t in replay_result.trades}
    for r in rows:
        t = trades.get(r['Ticker'])
        if t:
            r.update(Trader_Result=t['Result'], Trader_Net=t['Net'], Trader_Shares=t['Shares'],
                     Trader_Session=t['Session'])
        else:
            reason = ('entry orders never filled' if r['Ticker'] in replay_result.unfilled
                      else replay_result.refused.get(r['Ticker']))
            r.update(Trader_Result=f"not traded: {reason}" if reason else 'not traded', Trader_Net=0.0,
                     Trader_Shares=0, Trader_Session='')


def summary(rows: list[dict], shares: int) -> dict:
    """Totals for the day: trades taken, win rate, total P&L for the fixed share size."""
    taken = [r for r in rows if r['Entered']]
    wins = [r for r in taken if (r['Net_Pct'] or 0) > 0.002]
    net = sum(r['Net_Dollars'] or 0 for r in taken)
    cost = sum((r['Average_Entry'] or 0) * (r['Shares_Filled'] or 0) for r in taken)
    return {'picks': len(rows), 'taken': len(taken), 'wins': len(wins),
            'win_rate': len(wins) / len(taken) if taken else None,
            'net_dollars': round(net, 2), 'net_pct': round(net / cost, 4) if cost else None,
            'shares': shares,
            'avg_win': round(sum(r['Net_Pct'] for r in wins) / len(wins), 4) if wins else None,
            'avg_loss': round(sum(r['Net_Pct'] for r in taken if (r['Net_Pct'] or 0) <= 0.002)
                              / max(1, len(taken) - len(wins)), 4) if len(taken) > len(wins) else None}
