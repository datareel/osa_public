# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
What a set of SIP manager or SIP trader settings does, in numbers: the impact panels of the settings
GUI. Pure functions over the settings plus read-only looks at the ledgers and the manager's run history.

  trader_metrics(settings, ...)   sizing per session, an example trade, AGBRF today, positions by conditions
  trader_timeline(settings)       the trading day's windows, for the timeline drawing
  manager_plan(config, day, ...)  the simulated day of SIP runs and its statistics
  compare(old, new)               the metrics that differ between the saved and the edited settings
"""

from __future__ import annotations

import datetime
import json
import math
from pathlib import Path

from . import manager as mgr
from .broker import agbrf, conditions


def _m(hhmm: str) -> int:
    h, m = hhmm.split(':')
    return int(h) * 60 + int(m)


def example_trade(settings, price: float, stop: float, factor: float = 1.0, risk: float | None = None) -> dict:
    """Shares, cost and risk of one full position bought at `price` with its stop at `stop`."""
    risk_limit = (settings.max_risk_per_trade if risk is None else min(risk, settings.max_risk_per_trade)) * factor
    cost_limit = settings.max_position_dollars * factor
    if price <= 0 or stop >= price:
        return {'shares': 0, 'cost': 0.0, 'risk': 0.0, 'limited_by': 'stop must be under the price'}
    by_risk = risk_limit / (price - stop)
    by_cost = cost_limit / price
    shares = max(0, math.floor(min(by_risk, by_cost)))
    return {'shares': shares, 'cost': round(shares * price, 2), 'risk': round(shares * (price - stop), 2),
            'risk_limit': round(risk_limit, 2), 'cost_limit': round(cost_limit, 2),
            'limited_by': 'position cost' if by_cost < by_risk else 'risk per trade'}


def goal_today(settings, mode_dir: Path | None, today: datetime.date):
    """AGBRF at today's open from the mode's past ledgers (read-only); (plan, projection) or an error text."""
    if not settings.goal_enabled:
        return None, None, 'the goal is off: every trade risks max_risk_per_trade'
    try:
        pnls = agbrf.ledger_day_pnls(mode_dir, today) if mode_dir and Path(mode_dir).is_dir() else {}
        hist = agbrf.fold(pnls, today, settings)
        return agbrf.plan(settings, today, hist), agbrf.projection(settings, today, hist), ''
    except Exception as error:                         # a goal setting the trader would refuse too
        return None, None, str(error)


def latest_cash(mode_dir: Path | None, today: datetime.date) -> dict | None:
    """The last 'cash' line of today's ledger (settled / unsettled / spendable), read-only; None without one."""
    if not mode_dir:
        return None
    path = Path(mode_dir) / f"{today:%Y-%m-%d}.jsonl"
    last = None
    try:
        with open(path, encoding='utf-8') as handle:
            for line in handle:
                if '"cash"' not in line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if rec.get('event') == 'cash':
                    last = rec
    except OSError:
        return None
    return last


def shared_changes(settings) -> list:
    """Settings that differ from the defaults and that live mode takes from paper as they are."""
    import dataclasses
    from . import settings_catalog
    live, base = settings.live_settings(), type(settings)()
    # what live_settings() sets itself: the live_* limits and goal, and these
    replaced = {s.live for s in settings_catalog.TRADER.values() if s.live} | \
        {k for k in settings_catalog.TRADER if k.startswith('live_')} | \
        {'ext_size_factor', 'dynamic_positions', 'max_total_exposure', 'position_slots_max'}
    return [k for k in settings_catalog.TRADER
            if k not in replaced and not settings_catalog.TRADER[k].live and k != 'dry_run_cash' and not k.startswith('virtual_')
            and getattr(live, k) == getattr(settings, k) and getattr(live, k) != getattr(base, k)]


def slots_table(settings) -> list:
    """[(trend, score bucket, positions)] for every market trend x recent score bucket."""
    buckets = [('good', settings.score_good), ('fair', settings.score_fair),
               ('poor', max(0.0, settings.score_fair - 1)), ('unknown', None)]
    out = []
    for trend in ('Bullish', 'Neutral', 'Bearish'):
        for name, score in buckets:
            s = conditions.position_slots(settings, trend, score, '', 0, None)
            out.append((trend, name, s.slots))
    return out


def trader_metrics(settings, mode_dir: Path | None = None, today: datetime.date | None = None,
                   example_price: float = 5.0, example_stop: float = 4.75, shared: bool = True) -> dict:
    """The numbers the impact panel shows for these settings (flat dict: easy to compare). shared: the
    settings come from the shared trade_settings.json, so what live would take from them is shown too."""
    today = today or datetime.date.today()
    live = settings.live_settings()
    gp, proj, goal_error = goal_today(settings, mode_dir, today)
    risk_today = gp.risk_per_trade if gp and not gp.stop else None
    m = {}
    positions = settings.position_slots_max if settings.dynamic_positions else settings.max_open_positions
    m['Regular: most positions at once'] = positions
    m['Regular: position cost up to'] = settings.max_position_dollars
    m['Regular: risk per trade up to'] = settings.max_risk_per_trade
    m['Regular: worst case if every position stops out'] = round(positions * settings.max_risk_per_trade, 2)
    m['Regular: exposure cap'] = settings.max_total_exposure
    if settings.extended_hours:
        f = settings.ext_size_factor
        m['Extended: position cost up to'] = round(settings.max_position_dollars * f, 2)
        m['Extended: risk per trade up to'] = round(settings.max_risk_per_trade * f, 2)
    else:
        m['Extended hours'] = 'off'
    if shared:
        m['Live: position cost'] = live.max_position_dollars
        m['Live: positions up to'] = live.position_slots_max
        m['Live: exposure cap'] = live.max_total_exposure
        m['Live: risk per trade up to'] = live.max_risk_per_trade
        m['Live: daily loss kill switch'] = live.max_daily_loss
        if hasattr(settings, 'live_goal_amount'):
            m['Live: goal'] = f"{live.goal_amount:g} {live.goal_period}"
        m['Live: shared settings changed from the defaults'] = ', '.join(shared_changes(settings)) or 'none'
    ex = example_trade(settings, example_price, example_stop, risk=risk_today)
    m[f'Example ${example_price:g} stop ${example_stop:g}: shares'] = ex['shares']
    m[f'Example ${example_price:g} stop ${example_stop:g}: cost'] = ex['cost']
    m[f'Example ${example_price:g} stop ${example_stop:g}: risk'] = ex['risk']
    m[f'Example ${example_price:g} stop ${example_stop:g}: limited by'] = ex['limited_by']
    if settings.extended_hours:
        ext = example_trade(settings, example_price, example_stop, settings.ext_size_factor, risk_today)
        m[f'Example ${example_price:g} extended hours: shares'] = ext['shares']
    if shared:
        lv = example_trade(live, example_price, example_stop)
        m[f'Example ${example_price:g} live: shares'] = lv['shares']
    if goal_error:
        m['AGBRF'] = goal_error
    if gp:
        name = agbrf.PERIOD_NAMES[gp.period]
        m[f'AGBRF {name} goal (after capital)'] = gp.goal
        m[f'AGBRF {name} target (after carryover)'] = gp.target
        m['AGBRF capital at the open'] = gp.capital
        m['AGBRF today\'s target'] = gp.day_target
        m['AGBRF risk per trade at the open'] = gp.risk_per_trade if not gp.stop else 'no new trades'
        if gp.stop:
            m['AGBRF stop'] = gp.stop
        m['AGBRF risk sized over (entries a day)'] = settings.goal_trades_per_day
    if proj:
        m['AGBRF edge per $ risked'] = proj['edge']
        m['AGBRF risk cap per trade'] = proj['risk_cap']
        m[f'AGBRF expected per {agbrf.PERIOD_NAMES[proj["period"]]} at the cap'] = proj['expected_at_cap']
        m['AGBRF goal reachable at the cap'] = 'yes' if proj['reachable'] else 'NO'
        m['AGBRF losing trades in a row to the capital floor'] = proj['losing_trades_to_floor']
    if settings.goal_enabled:                          # the overtrading guard is part of AGBRF
        caps = getattr(settings, 'goal_trades_regular', None)
        if caps is not None:
            m['Entry cap: regular session'] = settings.goal_trades_regular
            m['Entry cap: pre-market'] = settings.goal_trades_pre if settings.extended_hours else 'off (no extended hours)'
            m['Entry cap: after hours'] = settings.goal_trades_post if settings.extended_hours else 'off (no extended hours)'
    else:
        m['Entry caps'] = 'none: the goal is off'
    cash = latest_cash(mode_dir, today)
    if cash:
        def money(v):
            return 'n/a' if v is None else round(v, 2)
        m['Cash now: settled (broker)'] = money(cash.get('settled'))
        m['Cash now: unsettled (sold today, T+1)'] = money(cash.get('unsettled') if cash.get('unsettled') is not None
                                                            else cash.get('sold_today'))
        m['Cash now: spendable on new buys'] = money(cash.get('spendable'))
        spend = cash.get('spendable') or 0.0
        if settings.max_position_dollars > 0:
            m['Cash now: full positions it pays for'] = int(spend // settings.max_position_dollars)
        if settings.extended_hours and settings.max_position_dollars * settings.ext_size_factor > 0:
            m['Cash now: extended-hours positions it pays for'] = int(
                spend // (settings.max_position_dollars * settings.ext_size_factor))
        m['Cash now: as of'] = str(cash.get('time', '')).replace('T', ' ')
    if settings.dynamic_positions:
        for trend, bucket, n in slots_table(settings):
            m[f'Positions: {trend.lower()} market, {bucket} scores'] = n
    m['Entries'] = (f"{settings.entry_start}-{settings.entry_end}" +
                    (f", pre {settings.pre_entry_start}-{settings.pre_entry_end}, after hours "
                     f"{settings.post_entry_start}-{settings.post_entry_end}" if settings.extended_hours else ''))
    m['Flatten'] = settings.ext_flatten_at if settings.extended_hours else settings.flatten_at
    return m


def trader_timeline(settings) -> list:
    """[(row label, from minute, to minute, kind)] of the trading day; kind picks the drawing color."""
    rows = []
    if settings.extended_hours:
        rows.append(('Pre-market entries', _m(settings.pre_entry_start), _m(settings.pre_entry_end), 'entry'))
    else:
        rows.append(('Trader idle', 4 * 60, _m(settings.regular_start), 'idle'))
    rows.append(('Regular entries', _m(settings.entry_start), _m(settings.entry_end), 'entry'))
    if settings.extended_hours:
        rows.append(('After-hours entries', _m(settings.post_entry_start), _m(settings.post_entry_end), 'entry'))
        rows.append(('Manage orders', 4 * 60, _m(settings.ext_manage_end), 'manage'))
        rows.append(('Flatten', _m(settings.ext_flatten_at), _m(settings.ext_flatten_at) + 5, 'flatten'))
    else:
        rows.append(('Manage orders', _m(settings.regular_start), _m(settings.manage_end), 'manage'))
        rows.append(('Flatten', _m(settings.flatten_at), _m(settings.flatten_at) + 5, 'flatten'))
    return rows


# ------------------------------------------------------------------------------------------------
# The SIP manager
# ------------------------------------------------------------------------------------------------
def manager_plan(config, day: datetime.date, history=()) -> list:
    """The simulated day of runs (manager.simulate) with the history's run-time estimates."""
    est = mgr.Estimator(config, history)
    return mgr.simulate(config, day, lambda start, profile: est.seconds(profile, start), history)


def run_minutes(run) -> int:
    return datetime.datetime.fromtimestamp(run['start']).hour * 60 + datetime.datetime.fromtimestamp(run['start']).minute


def manager_metrics(config, day: datetime.date | None, history=()) -> dict:
    m = {}
    if day is None:
        m['Plan'] = 'no active day in the next two weeks'
        return m
    runs = manager_plan(config, day, history)
    m['Plan day'] = day.isoformat()
    m['Runs in the day'] = len(runs)
    for p in config['profile_order']:
        m[f'Runs using {p}'] = sum(1 for r in runs if r['profile'] == p)
    est = mgr.Estimator(config, history)
    for p in config['profile_order']:
        m[f'Expected {p} run time (min)'] = round(est.seconds(p, mgr.at_time(day, '10:00')) / 60, 1)
    m['Runs stopped early'] = sum(1 for r in runs if r.get('outcome') == 'stopped')
    for a in config['anchors']:
        at = mgr.at_time(day, a['at'])
        hit = next((r for r in runs if at <= r['start'] < at + config['late_minutes'] * 60 + 1), None)
        m[f"Anchor {a['name']} ({a['at']})"] = (f"starts {mgr.hms(hit['start'])}, {hit['profile']}, list ready "
                                                f"~{mgr.hms(hit.get('end'))}" if hit else 'MISSED')
    # Freshness: longest wait between two list updates (run ends) in the regular session
    ends = sorted(r['end'] for r in runs if r.get('end') and r.get('outcome') == 'ok')
    regular = [e for e in ends if mgr.at_time(day, '09:30') <= e <= mgr.at_time(day, '16:00')]
    if len(regular) > 1:
        gaps = [b - a for a, b in zip(regular, regular[1:])]
        m['Regular session: list updates'] = len(regular)
        m['Regular session: longest wait between lists (min)'] = round(max(gaps) / 60, 1)
        m['Regular session: average wait between lists (min)'] = round(sum(gaps) / len(gaps) / 60, 1)
    busy = sum((r['end'] - r['start']) for r in runs if r.get('end'))
    m['Hours of SIP runs'] = round(busy / 3600, 1)
    return m


def compare(old: dict, new: dict) -> list:
    """[(metric, old, new)] for the metrics that differ."""
    keys = list(old) + [k for k in new if k not in old]
    return [(k, old.get(k, '-'), new.get(k, '-')) for k in keys if old.get(k, '-') != new.get(k, '-')]


