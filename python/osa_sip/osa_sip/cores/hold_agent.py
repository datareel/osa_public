# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The Claude_AI hold cores of TAM and FAM (docs/automation/osa_hold_trader.md): on a dev hold core whose hold settings
turn the agent on (trading/hold_settings_<model>.json "agent": {"enabled": true, ...}), an AI agent reviews the
model's work at fixed points and writes a decision file; the hold trader checks every decision against its schema and
the plan, applies it only when it TIGHTENS (drop a pick, hold back an entry, cut size, sell earlier, raise a stop,
lower a Sell target, shorten max hold), and falls back to the plans as they are (no change) when a decision is
missing, late, stale or invalid. It can never raise
size, widen a stop or add a stock. Every decision carries "side": "long" (shorts later without rework).

Per day, under the core's root (a dev hold core's root is DEV's, $OSA_DEV_DATA/cores/hold/<model>/<name>; 12/04/2026:
never production's cores/ folder, agent.agent_root): agent/hold_<model>/<YYYY-MM-DD>/
  context_<point>_<stamp>.json     what the agent decides from: the model's plans, the trader's book, the rules,
                                   the schema, the deadline and the decision file to write
  <point>_<key>.json               the decision (key: a stamp, or the day for the daily points)
  decisions.jsonl                  every decision the trader read: applied (as clamped) or fell back, and why

  point           when (the hold manager's agent_points)        what the agent may decide
  pick_review     after a full run (e.g. TAM 20:45, FAM 21:45)  keep or drop each new plan (a dropped plan is
                                                                never adopted by the trader)
  entry_review    09:15 each trading day                        hold back an entry or an average-down today, size
                                                                factor 0.1-1.0 for today's buys
  warning_review  after a follow run                            act on a TRIM (sell half) or SELL (sell all) now,
                                                                or leave it (the plan still sells on the model's SELL)
  plan_adjust     TAM 16:15                                     raise the stop, lower a Sell target, shorten max
                                                                hold (never the other way)
  nightly_tune    TAM 21:00                                     settings proposals for the owner, logged only

Backends: the SIP Claude_AI core's (cores/agent_runner.py): claude_code (default, headless, tools limited to the
day's folder and the one decision file) and api (built, off unless the agent config names it; the key only from
ANTHROPIC_API_KEY or the owner-only key file). The model name lives in the hold settings' agent config only. The
agent runs only on a dev hold core (never main), and the trader reads its decisions only there (dry_run / virtual).
osa_prod's cpp/osa_trader/hold_agent.h (cpp/bin/osa_hold_agent) is the C++ twin.

The blank slate (11/27/2026 "The new AI setup will apply to the TAM and FAM models"; osa_prod 8147350): with
etc/agent_blank_slate.on under the core's root, or the hold settings' agent "blank_slate": true (a hold core's etc/ is
often main's, a symlink), the trade_plan point uses prompts/hold_trade_plan_blank.md (the goal first, experiment,
[method] tags) and its context adds the class forecast cone (options, open interest, sale-day Level 2), the core's own
settings (your_settings) and playbook (your_playbook). An applied blank-slate trade plan writes its playbook
(agent/<model>_playbook.md, at most 6,000 characters), changes any top-level hold setting it names (same type; never
live_ or secret-like keys, nor objects; never in live; the file backed up as .bak_self_tune_<stamp>, logged to the
day's self_tune.jsonl) and appends its screener suggestions to DEV's $OSA_DEV_DATA/var/osa_agent_learning/
screener_suggestions.jsonl (production's <main>/var/osa_agent_learning is only read).

sip_free (11/30/2026 "the same will apply for the AI traders under TAM and FAM"; osa_prod 5bc1580): with the hold
settings' agent "sip_free": true (it implies the blank slate) the AI hold core is bound by none of the model's judgment:
the model's plans keep only the ticker and its last price (no score, rating, reasons, levels, warnings), the model's
cone is left out, and "universe" adds the class's whole stock list as raw daily facts in ticker order (hold_universe,
unranked). Its trade plan may name any stock (validation never limited trade_plan tickers).
"""

from __future__ import annotations

import csv
import dataclasses
import datetime
import json
import logging
import math
import os
import re
import shutil
from pathlib import Path

from . import agent as sip_agent

log = logging.getLogger('osa_sip.cores.hold_agent')

POINTS = ('pick_review', 'entry_review', 'warning_review', 'plan_adjust', 'nightly_tune', 'trade_plan')
STAMPED = ('pick_review', 'warning_review', 'trade_plan')
SIDES = ('long',)
DEFAULT_DEADLINES = {'pick_review': 900, 'entry_review': 900, 'warning_review': 600, 'plan_adjust': 1800,
                     'nightly_tune': 3600, 'trade_plan': 900}
TRADE_PLAN_MAX = 5                  # new plans in one trade plan (an ai_trader hold core's own plans, 11/24)
TRADE_PLAN_TARGETS = 4              # Sell targets per plan
TRADE_PLAN_DAYS = 1100              # how far back the trader reads trade plans (a FAM plan may run for years)
SIZE_RANGE = (0.1, 1.0)
TICKER_RE = re.compile(r'^[A-Z0-9][A-Z0-9.\-]{0,9}$')
WARNING_ACTS = ('sell', 'trim', 'none')
WARNING_MAX_AGE_MIN = 120           # a warning review acts in the cycles of the next two hours only
SCHEMAS = {
    'pick_review': {'required': {'schema': str, 'day': str, 'model': str, 'side': str, 'keep': list},
                    'optional': {'drop': list, 'reason': str, 'context': str}},
    'entry_review': {'required': {'schema': str, 'day': str, 'model': str, 'side': str, 'tickers': dict},
                     'optional': {'reason': str, 'context': str}},
    'warning_review': {'required': {'schema': str, 'day': str, 'model': str, 'side': str, 'tickers': dict},
                       'optional': {'reason': str, 'context': str}},
    'plan_adjust': {'required': {'schema': str, 'day': str, 'model': str, 'side': str, 'tickers': dict},
                    'optional': {'reason': str, 'context': str}},
    'nightly_tune': {'required': {'schema': str, 'day': str, 'model': str, 'side': str, 'proposals': list},
                     'optional': {'reason': str, 'context': str}},
    'trade_plan': {'required': {'schema': str, 'day': str, 'model': str, 'side': str, 'entries': list},
                   'optional': {'reason': str, 'context': str, 'settings': list, 'playbook': str,
                                'screener_suggestions': list}},
}
RULES = {
    'pick_review': "Keep or drop each new plan of the model's top 10 (plans[].ticker). You cannot add a stock. A drop "
                   "means the trader never takes that plan.",
    'entry_review': "Per ticker of plans waiting for an entry or able to average down: {\"hold\": true} holds back "
                    "today's buys, {\"size_factor\": 0.1-1.0} cuts today's buy size. Never above 1.0.",
    'warning_review': "Per held ticker with a WATCH / TRIM / SELL warning: {\"act\": \"sell\"} sells everything now, "
                      "{\"act\": \"trim\"} sells half now, {\"act\": \"none\"} leaves it to the plan (a SELL the model "
                      "closed is still sold).",
    'plan_adjust': "Per held ticker: {\"stop\": price} only above the current stop and under the last price, "
                   "{\"targets\": [prices]} each only at or under the plan's same target, {\"max_hold\": "
                   "\"YYYY-MM-DD\"} only earlier than the plan's. Never the other way.",
    'nightly_tune': "Proposals of hold-setting changes for the owner to review; never applied automatically.",
    'trade_plan': "An ai_trader hold core's own new plans: up to 5 {ticker, entry_low, entry_high, stop, targets "
                  "[1-4 prices, rising], entry_by YYYY-MM-DD, max_hold YYYY-MM-DD, reason} with stop < entry_low <= "
                  "entry_high < the first target and entry_by from today, before max_hold. The trader sizes and "
                  "places them with the hold settings' limits; a plan lives until its stop, last target or max hold.",
}


class DecisionError(ValueError):
    """A decision the trader can't trust: it falls back to the plans as they are."""


def agent_config(agent: dict | None) -> dict:
    """The hold settings' "agent" over the SIP agent's defaults (enabled False, backend claude_code, ...)."""
    cfg = dict(sip_agent.DEFAULT_AGENT)
    cfg.update(agent or {})
    cfg['deadlines'] = dict(DEFAULT_DEADLINES, **(cfg.get('deadlines') or {}))
    return cfg


def day_dir(root, model: str, day: datetime.date) -> Path:
    return sip_agent.agent_root(root) / 'agent' / f'hold_{model}' / day.isoformat()


def decision_path(root, model, day, point: str, key: str) -> Path:
    if point not in POINTS:
        raise ValueError(point)
    return day_dir(root, model, day) / f"{point}_{key}.json"


def _ticker(t) -> str:
    t = str(t).strip().upper()
    if not TICKER_RE.match(t):
        raise DecisionError(f"bad ticker {t!r}")
    return t


def _num(v, what) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)):
        raise DecisionError(f"{what} must be a number")
    return float(v)


def validate(point: str, doc, day: datetime.date, model: str, limits: dict) -> tuple[dict, list]:
    """(the decision as the trader applies it, notes on what was clamped or ignored). limits: {'tickers': set of
    the plans' tickers, 'plans': {ticker: {'stop', 'targets', 'max_hold', 'last'}}}. Raises DecisionError."""
    spec = SCHEMAS[point]
    if not isinstance(doc, dict):
        raise DecisionError('not a JSON object')
    for key, kind in spec['required'].items():
        if key not in doc:
            raise DecisionError(f"missing {key}")
        if not isinstance(doc[key], kind) or (kind is int and isinstance(doc[key], bool)):
            raise DecisionError(f"{key} must be {kind.__name__}")
    for key, kind in spec['optional'].items():
        if key in doc and not isinstance(doc[key], kind):
            raise DecisionError(f"{key} must be {kind.__name__}")
    unknown = sorted(set(doc) - set(spec['required']) - set(spec['optional']))
    if unknown:
        raise DecisionError(f"unknown keys {unknown}")
    if doc['schema'] != f"hold_{point}/1":
        raise DecisionError(f"schema must be hold_{point}/1")
    if doc['day'] != day.isoformat():
        raise DecisionError(f"day {doc['day']} is not {day}")
    if doc['model'] != model:
        raise DecisionError(f"model {doc['model']!r} is not {model}")
    if doc['side'] not in SIDES:
        raise DecisionError(f"side {doc['side']!r} is not one of {SIDES}")
    out, notes = {'side': doc['side'], 'reason': str(doc.get('reason') or '')[:500]}, []
    listed = {t.upper() for t in limits.get('tickers') or ()}
    plans = limits.get('plans') or {}

    def known(t):
        if listed and t not in listed:
            notes.append(f"{t}: not one of the plans, ignored")
            return False
        return True

    if point == 'pick_review':
        drop = {}
        for d in doc.get('drop') or []:
            if not isinstance(d, dict) or 'ticker' not in d:
                raise DecisionError('drop items are {"ticker", "reason"}')
            t = _ticker(d['ticker'])
            if known(t):
                drop[t] = str(d.get('reason') or 'agent: dropped')[:200]
        out.update(keep=[t for t in (_ticker(x) for x in doc['keep']) if known(t) and t not in drop], drop=drop)
    elif point == 'entry_review':
        out['tickers'] = {}
        for t, v in doc['tickers'].items():
            t = _ticker(t)
            if not isinstance(v, dict) or set(v) - {'hold', 'size_factor', 'reason'}:
                raise DecisionError(f"{t}: takes hold, size_factor, reason")
            if not known(t):
                continue
            hold = v.get('hold', False)
            if not isinstance(hold, bool):
                raise DecisionError(f"{t}: hold must be true or false")
            f = _num(v.get('size_factor', 1.0), f"{t} size_factor")
            g = min(max(f, SIZE_RANGE[0]), SIZE_RANGE[1])
            if g != f:
                notes.append(f"{t}: size_factor {f:g} clamped to {g:g}")
            out['tickers'][t] = {'hold': hold, 'size_factor': g, 'reason': str(v.get('reason') or '')[:200]}
    elif point == 'warning_review':
        out['tickers'] = {}
        for t, v in doc['tickers'].items():
            t = _ticker(t)
            if not isinstance(v, dict) or v.get('act') not in WARNING_ACTS or set(v) - {'act', 'reason'}:
                raise DecisionError(f"{t}: {{\"act\": sell|trim|none, \"reason\"}}")
            if known(t):
                out['tickers'][t] = {'act': v['act'], 'reason': str(v.get('reason') or '')[:200]}
    elif point == 'plan_adjust':
        out['tickers'] = {}
        for t, v in doc['tickers'].items():
            t = _ticker(t)
            if not isinstance(v, dict) or set(v) - {'stop', 'targets', 'max_hold', 'reason'}:
                raise DecisionError(f"{t}: takes stop, targets, max_hold, reason")
            if not known(t):
                continue
            p = plans.get(t) or {}
            adj = {'reason': str(v.get('reason') or '')[:200]}
            if 'stop' in v:
                s = _num(v['stop'], f"{t} stop")
                cur, last = p.get('stop'), p.get('last')
                if cur is not None and s <= cur:
                    notes.append(f"{t}: stop {s:g} not above the current {cur:g}, ignored (never widened)")
                elif last is not None and s >= last:
                    notes.append(f"{t}: stop {s:g} at or over the last price {last:g}, ignored")
                else:
                    adj['stop'] = s
            if 'targets' in v:
                if not isinstance(v['targets'], list):
                    raise DecisionError(f"{t}: targets must be a list of prices")
                want = [_num(x, f"{t} target") for x in v['targets']]
                have = p.get('targets') or []
                tg = []
                for i, x in enumerate(want):
                    if i < len(have) and x > have[i]:
                        notes.append(f"{t}: Sell {i + 1} {x:g} over the plan's {have[i]:g}, kept at the plan's")
                        x = have[i]
                    tg.append(x)
                adj['targets'] = tg[:len(have)] if have else tg
            if 'max_hold' in v:
                try:
                    mh = datetime.date.fromisoformat(str(v['max_hold']))
                except ValueError as error:
                    raise DecisionError(f"{t}: max_hold {error}") from error
                cur = p.get('max_hold')
                if cur is not None and mh >= cur:
                    notes.append(f"{t}: max_hold {mh} not before the plan's {cur}, ignored")
                else:
                    adj['max_hold'] = mh.isoformat()
            out['tickers'][t] = adj
    elif point == 'trade_plan':
        entries, seen = [], set()
        for e in doc['entries']:
            if not isinstance(e, dict) or 'ticker' not in e:
                raise DecisionError('entries are {"ticker", "entry_low", "entry_high", "stop", "targets", '
                                    '"entry_by", "max_hold", "reason"}')
            t = _ticker(e['ticker'])
            try:
                lo, hi, stop = (_num(e.get(k), f"{k}") for k in ('entry_low', 'entry_high', 'stop'))
                tg = e.get('targets')
                if not isinstance(tg, list) or not 1 <= len(tg) <= TRADE_PLAN_TARGETS:
                    raise DecisionError(f"targets must be 1-{TRADE_PLAN_TARGETS} prices")
                targets = [_num(x, 'a target') for x in tg]
                if not 0 < stop < lo <= hi < targets[0] or any(b <= a for a, b in zip(targets, targets[1:])):
                    raise DecisionError('needs 0 < stop < entry_low <= entry_high < targets, rising')
                by, mh = (datetime.date.fromisoformat(str(e.get(k))) for k in ('entry_by', 'max_hold'))
                if not day <= by < mh:
                    raise DecisionError('needs today <= entry_by < max_hold')
            except (DecisionError, TypeError, ValueError) as error:
                notes.append(f"{t} left out: {error}")          # the rest of the plan stands
                continue
            if t in seen:
                notes.append(f"{t} listed twice, the first kept")
                continue
            if len(entries) >= TRADE_PLAN_MAX:
                notes.append(f"more than {TRADE_PLAN_MAX} entries, {t} left out")
                continue
            seen.add(t)
            entries.append({'ticker': t, 'entry_low': lo, 'entry_high': hi, 'stop': stop, 'targets': targets,
                            'entry_by': by.isoformat(), 'max_hold': mh.isoformat(),
                            'reason': str(e.get('reason') or '')[:300]})
        out['entries'] = entries
        for k in ('settings', 'playbook', 'screener_suggestions'):     # the blank slate (11/27)
            if k in doc:
                out[k] = doc[k]
    else:
        props = []
        for pr in doc['proposals']:
            if not isinstance(pr, dict) or 'setting' not in pr:
                raise DecisionError('proposals are {"setting", "value", "reason"}')
            props.append({'setting': str(pr['setting'])[:80], 'value': pr.get('value'),
                          'reason': str(pr.get('reason') or '')[:300]})
        out['proposals'] = props
    return out, notes


def _context_time(root, model, day, doc):
    name = doc.get('context') if isinstance(doc, dict) else None
    if not name:
        return None
    try:
        return datetime.datetime.fromisoformat(json.loads(
            (day_dir(root, model, day) / Path(str(name)).name).read_text())['created'])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def read(root, model, point, key, now, cfg, limits) -> sip_agent.Decision:
    """The decision at a point, or the fallback (no change) with the reason."""
    day = now.date()
    path = decision_path(root, model, day, point, key)
    if not path.exists():
        return sip_agent.Decision(point, key, 'fallback', 'missing', path=str(path))
    try:
        doc = json.loads(path.read_text())
        value, notes = validate(point, doc, day, model, limits)
    except (OSError, ValueError) as error:
        return sip_agent.Decision(point, key, 'fallback', f"invalid: {error}", path=str(path))
    written = datetime.datetime.fromtimestamp(path.stat().st_mtime)
    created = _context_time(root, model, day, doc)
    deadline = cfg['deadlines'].get(point, DEFAULT_DEADLINES[point])
    if created is not None and (written - created).total_seconds() > deadline:
        return sip_agent.Decision(point, key, 'fallback', f"late: {int((written - created).total_seconds())}s after "
                                  f"its context, deadline {deadline}s", path=str(path))
    if point == 'warning_review' and (now - written).total_seconds() > WARNING_MAX_AGE_MIN * 60:
        return sip_agent.Decision(point, key, 'fallback', f"stale: older than {WARNING_MAX_AGE_MIN} min",
                                  path=str(path))
    return sip_agent.Decision(point, key, 'applied', 'valid', value, notes, str(path))


def keys(root, model, day, point) -> list[str]:
    folder = day_dir(root, model, day)
    return sorted(p.name[len(point) + 1:-5] for p in folder.glob(f"{point}_*.json")) if folder.is_dir() else []


def log_decision(root, model, now, d) -> None:
    path = day_dir(root, model, now.date()) / 'decisions.jsonl'
    rec = dict(d.record(), time=now.isoformat(timespec='seconds'), model=model)
    try:
        if path.exists():
            for line in path.read_text().splitlines()[-300:]:
                old = json.loads(line)
                if all(old.get(k) == rec[k] for k in ('point', 'key', 'status', 'why', 'path')):
                    return
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, 'a') as f:
            f.write(json.dumps(rec, default=str) + '\n')
    except (OSError, ValueError) as error:
        log.warning("decision log %s: %s", path, error)


@dataclasses.dataclass
class HoldControls:
    """What the hold trader applies today: only ever more careful than the plans."""
    drop: dict = dataclasses.field(default_factory=dict)          # ticker -> reason (never adopted)
    hold: dict = dataclasses.field(default_factory=dict)          # ticker -> reason (no buys today)
    sizes: dict = dataclasses.field(default_factory=dict)         # ticker -> factor <= 1 (today's buys)
    acts: dict = dataclasses.field(default_factory=dict)          # ticker -> ('sell' | 'trim', reason, key)
    stops: dict = dataclasses.field(default_factory=dict)         # ticker -> raised stop
    targets: dict = dataclasses.field(default_factory=dict)       # ticker -> [lowered targets]
    max_hold: dict = dataclasses.field(default_factory=dict)      # ticker -> earlier date (ISO)
    decisions: list = dataclasses.field(default_factory=list)


def controls(root, model, now, cfg, limits) -> HoldControls:
    """Every valid decision of the model's agent for the trader now (pick reviews and plan adjustments of the last
    days still hold; entry reviews are today's; warning reviews today's newest). Each one read is logged."""
    c = HoldControls()
    for back in range(7, -1, -1):           # pick reviews and plan adjustments carry over (a plan lives for weeks)
        day = now.date() - datetime.timedelta(days=back)
        for point in ('pick_review', 'plan_adjust'):
            for key in keys(root, model, day, point):
                d = read(root, model, point, key, datetime.datetime.combine(day, datetime.time(23, 59)), cfg, limits)
                if back == 0:
                    c.decisions.append(d)
                if d.status != 'applied':
                    continue
                if point == 'pick_review':
                    c.drop.update(d.value['drop'])
                else:
                    for t, a in d.value['tickers'].items():
                        if 'stop' in a:
                            c.stops[t] = max(a['stop'], c.stops.get(t, a['stop']))
                        if 'targets' in a:
                            old = c.targets.get(t)
                            c.targets[t] = [min(x, y) for x, y in zip(a['targets'], old)] if old else a['targets']
                        if 'max_hold' in a:
                            c.max_hold[t] = min(a['max_hold'], c.max_hold.get(t, a['max_hold']))
    for key in keys(root, model, now.date(), 'entry_review'):
        d = read(root, model, 'entry_review', key, now, cfg, limits)
        c.decisions.append(d)
        if d.status == 'applied':
            for t, v in d.value['tickers'].items():
                if v['hold']:
                    c.hold[t] = v['reason'] or 'agent: held back today'
                c.sizes[t] = min(v['size_factor'], c.sizes.get(t, 1.0))
    for key in keys(root, model, now.date(), 'warning_review'):
        d = read(root, model, 'warning_review', key, now, cfg, limits)
        c.decisions.append(d)
        if d.status == 'applied':
            for t, v in d.value['tickers'].items():
                if v['act'] in ('sell', 'trim'):
                    prev = c.acts.get(t)
                    if prev is None or prev[0] == 'trim':
                        c.acts[t] = (v['act'], v['reason'] or f"agent: {v['act']}", key)
    for d in c.decisions:
        log_decision(root, model, now, d)
    return c


def own_plans(root, model, now, cfg) -> list[dict]:
    """An ai_trader hold core's plans (agent.own_trades): every valid trade plan of the last TRADE_PLAN_DAYS days
    as plan book entries (broker/hold.py reads id, product, issued, entry_low / high, entry_by, max_hold, stop,
    stop_rule, targets, adds, entry_weight, breakeven_after, status). A plan stays until the trader closes it."""
    out = []
    folder = sip_agent.agent_root(root) / 'agent' / f'hold_{model}'
    if not folder.is_dir():
        return out
    # the agent off or killed (agent/KILL): no new buys from then on (each plan's buy-by ends there), held plans stay
    off = not cfg.get('enabled')
    stop_at = (sip_agent.kill_time(root) or now.replace(microsecond=0)) if not off and sip_agent.killed(root) else None
    first = (now.date() - datetime.timedelta(days=TRADE_PLAN_DAYS)).isoformat()
    for sub in sorted(p.name for p in folder.iterdir() if p.is_dir()):
        try:
            day = datetime.date.fromisoformat(sub)
        except ValueError:
            continue
        if sub < first or day > now.date():
            continue
        for key in keys(root, model, day, 'trade_plan'):
            d = read(root, model, 'trade_plan', key, datetime.datetime.combine(day, datetime.time(23, 59)), cfg, {})
            if d.status != 'applied':
                continue
            issued = datetime.datetime.fromtimestamp(Path(d.path).stat().st_mtime).isoformat(timespec='seconds')
            if issued > now.isoformat(timespec='seconds'):
                continue
            for e in d.value['entries']:
                n = len(e['targets'])
                entry_by = issued if off else f"{e['entry_by']}T16:00:00"
                if stop_at is not None:
                    entry_by = min(entry_by, stop_at.isoformat(timespec='seconds'))
                out.append({'id': f"ai-{model}-{e['ticker']}-{key}", 'model': model, 'product': e['ticker'],
                            'issued': issued, 'score': 100.0, 'rating': 'BUY', 'reasons': e['reason'],
                            'entry_low': e['entry_low'], 'entry_high': e['entry_high'],
                            'entry_by': entry_by, 'entry_weight': 1.0, 'adds': [],
                            'stop': e['stop'], 'stop_rule': 'low',
                            'targets': [{'label': f"Sell {i}", 'price': p, 'part': 1.0 / (n - i + 1)}
                                        for i, p in enumerate(e['targets'], start=1)],
                            'max_hold': f"{e['max_hold']}T16:00:00", 'breakeven_after': 1, 'status': 'OPEN',
                            'source': 'ai_trader'})
    return out


# ------------------------------------------------------------------------------------------------
# The context
# ------------------------------------------------------------------------------------------------

def build_context(root, model, point, now, plans: list, book: dict, key=None) -> dict:
    """The point's payload: the model's plans (fixed levels, status, warnings), the trader's book, small and
    secret-free."""
    def plan_row(p):
        return {'plan_id': p['id'], 'ticker': p['product'], 'issued': p['issued'], 'status': p.get('status'),
                'score': p.get('score'), 'rating': p.get('rating'), 'reasons': p.get('reasons'),
                'entry_low': p['entry_low'], 'entry_high': p['entry_high'], 'entry_by': p['entry_by'],
                'adds': [a['price'] for a in p.get('adds') or []], 'stop': p.get('current_stop', p['stop']),
                'targets': [t['price'] for t in p.get('targets') or []], 'max_hold': p.get('max_hold'),
                'warnings': {k: {'level': w.get('level'), 'text': w.get('text'), 'since': w.get('since')}
                             for k, w in (p.get('warnings') or {}).items()},
                'last_price': (p.get('meta') or {}).get('last_price')}
    active = [plan_row(p) for p in plans if p.get('status') in ('WAITING', 'OPEN')]
    positions = [{'ticker': v['ticker'], 'plan_id': v['plan_id'], 'status': v['status'], 'shares': v['shares'],
                  'cost': v['cost'], 'stop': v['stop'], 'targets_sold': v.get('targets_sold', [])}
                 for v in (book.get('positions') or {}).values()]
    if point == 'pick_review':
        held = {v['plan_id'] for v in (book.get('positions') or {}).values()}
        active = [r for r in active if r['plan_id'] not in held]
    return {'key': key or (now.strftime('%Y%m%d_%H%M%S') if point in STAMPED else now.date().isoformat()),
            'model': model, 'now': now.isoformat(timespec='seconds'), 'plans': active, 'positions': positions}


def write_context(root, model, point, now, payload, cfg) -> Path:
    stamp = now.strftime('%Y%m%d_%H%M%S')
    name = f"context_{point}_{stamp}.json"
    doc = {'side': 'long', 'model': model, 'point': point, 'created': now.isoformat(timespec='seconds'),
           'day': now.date().isoformat(), 'context_file': name,
           'deadline_sec': cfg['deadlines'].get(point, DEFAULT_DEADLINES[point]),
           'decision_file': str(decision_path(root, model, now.date(), point, payload['key'])),
           'decision_schema': {**{k: v.__name__ for k, v in SCHEMAS[point]['required'].items()},
                               'schema': f"hold_{point}/1",
                               'optional': {k: v.__name__ for k, v in SCHEMAS[point]['optional'].items()}},
           'rules': RULES[point], **payload}
    return sip_agent._atomic_json(day_dir(root, model, now.date()) / name, doc)


def limits_for(plans: list, book: dict, prices: dict | None = None) -> dict:
    """The validation limits: the plans' tickers and, per ticker, the current stop, targets, max hold and last price
    (the trader's book first: its stop may be higher than the plan's)."""
    out = {'tickers': {p['product'].upper() for p in plans}, 'plans': {}}
    for p in plans:
        t = p['product'].upper()
        out['plans'][t] = {'stop': float(p.get('current_stop', p['stop'])),
                           'targets': [float(x['price']) for x in p.get('targets') or []],
                           'max_hold': datetime.date.fromisoformat(str(p['max_hold'])[:10]) if p.get('max_hold') else None,
                           'last': (prices or {}).get(t) or (p.get('meta') or {}).get('last_price')}
    for v in (book.get('positions') or {}).values():
        t = v['ticker'].upper()
        if t in out['plans']:
            out['plans'][t]['stop'] = max(out['plans'][t]['stop'], float(v['stop']))
    return out


def prompt_text(point: str) -> str:
    from .agent_runner import prompts_dir
    return (prompts_dir() / f"hold_{point}.md").read_text()


PLAYBOOK_MAX = 6000                 # the characters of a playbook kept (the prompt asks for 4,000)
SECRET_RE = re.compile(r'(key|secret|token|password|account)', re.I)


def main_root(core, env=None) -> Path:
    """The main data root of a core: $OSA_CORE_MAIN_DATA when set, else the core's main."""
    m = (os.environ if env is None else env).get('OSA_CORE_MAIN_DATA')
    return Path(m) if m else Path(getattr(core, 'main', None) or core.root)


def blank_slate(core, point: str, agent: dict | None) -> bool:
    """The blank slate is on for a trade_plan: etc/agent_blank_slate.on, or the hold settings' agent "blank_slate" or
    "sip_free"."""
    a = agent or {}
    return point == 'trade_plan' and ((Path(core.root) / 'etc' / 'agent_blank_slate.on').exists() or
                                      bool(a.get('blank_slate')) or bool(a.get('sip_free')))


def _round_half_away(x: float, n: int) -> float:
    """std::round's rounding (half away from zero) to n decimals, as the C++ twin."""
    f = 10 ** n
    return math.copysign(math.floor(abs(x) * f + 0.5), x) / f


def facts_of(ticker: str, bars: list) -> dict | None:
    """One stock's raw daily facts from its daily bars [(date, high, low, close, volume), ...] (oldest first): the
    last close and its date, the change over 5, 20 and 60 trading days (%), the distance from the 1 year (252 bar)
    high and low (%), the 20 day average volume. None without a last close."""
    n = len(bars)
    if not n or not (bars[-1][3] or 0) > 0:
        return None
    last = float(bars[-1][3])
    row = {'ticker': ticker, 'date': bars[-1][0], 'close': last}
    for k in (5, 20, 60):
        if n > k and (bars[n - 1 - k][3] or 0) > 0:
            row[f"chg_{k}d_pct"] = _round_half_away((last / bars[n - 1 - k][3] - 1) * 100, 1)
    year = bars[-252:]
    hi = max((b[1] or 0) for b in year)
    lows = [b[2] for b in year if (b[2] or 0) > 0]
    if hi > 0:
        row['from_1y_high_pct'] = _round_half_away((last / hi - 1) * 100, 1)
    if lows:
        row['from_1y_low_pct'] = _round_half_away((last / min(lows) - 1) * 100, 1)
    vol = sum((b[4] or 0) for b in bars[-20:])
    row['avg_volume_20d'] = int(_round_half_away(vol / min(n, 20), 0))
    return row


# the screener table's market columns a sip_free universe keeps (never its score, rating or reasons)
CANDIDATE_KEEP = (('Price', 'close'), ('Change_30d', 'chg_30d'), ('Change_90d', 'chg_90d'), ('RSI_14', 'rsi_14'),
                  ('ADX_14', 'adx_14'), ('ATR_Pct', 'atr_pct'), ('SMA_50', 'sma_50'), ('SMA_200', 'sma_200'),
                  ('High_52W', 'high_52w'), ('Dollar_Volume', 'dollar_volume'), ('Sector', 'sector'),
                  ('Next_Earnings', 'next_earnings'))
CANDIDATE_TEXT = ('Sector', 'Next_Earnings')


def _dnum(v) -> float:
    """A CSV cell as a number (0 when it is not one), as the C++ twin's dnum."""
    try:
        return float(str(v).strip())
    except ValueError:
        return 0.0


def _stock_bars(folder: Path, ticker: str) -> list:
    """A watched stock's newest daily bars file (all_stocks/<T>/<T>_bars_<stamp>.csv) as [(date, h, l, c, v)]."""
    files = sorted(f.name for f in folder.iterdir() if f.name.startswith(f"{ticker}_bars_") and f.name.endswith('.csv'))
    if not files:
        return []
    with open(folder / files[-1], newline='') as fh:
        rd = csv.DictReader(fh)
        if not {'Date', 'High', 'Low', 'Close', 'Volume'} <= set(rd.fieldnames or ()):
            return []
        out = []
        for r in rd:
            if any(r.get(k) is None for k in ('Date', 'High', 'Low', 'Close', 'Volume')):
                continue
            b = (r['Date'], _dnum(r['High']), _dnum(r['Low']), _dnum(r['Close']), _dnum(r['Volume']))
            if b[3] > 0:
                out.append(b)
        return out


def hold_universe(main: Path, model: str) -> list:
    """The universe of a sip_free AI hold core (osa_prod 6ad9e50: about 220 stocks, was 26 / 51): each stock's raw
    facts, in ticker order (unranked). Sources, the first that has the stock: the model's own bars
    (<main>/var/osa_hold/<model>/bars_latest.json, facts_of), the watched stocks' daily bars
    (<main>/all_stocks/<T>/<T>_bars_<stamp>.csv, the newest, facts_of), the screener table's market columns
    (<main>/screeners/<model>/reports/<model>_candidates.csv: CANDIDATE_KEEP, never its score, rating or reasons).
    No score, rank, rating or level: the AI judges for itself. Never raises: a missing source adds nothing."""
    main = Path(main)
    rows = {}
    try:
        doc = json.loads((Path(main) / 'var' / 'osa_hold' / model / 'bars_latest.json').read_text())
        daily = doc.get('1d') if isinstance(doc, dict) else None
        for t, bl in (daily or {}).items():
            if not isinstance(bl, list):
                continue
            bars = [(str(b[0]), _f(b[2]), _f(b[3]), _f(b[4]), _f(b[5])) for b in bl
                    if isinstance(b, list) and len(b) >= 6]
            r = facts_of(t, bars)
            if r is not None:
                rows[t] = r
    except (OSError, ValueError, AttributeError):
        pass
    try:                                # 2. the watched stocks' daily bars
        for d in sorted((main / 'all_stocks').iterdir()):
            if d.name in rows or not d.is_dir():
                continue
            try:
                r = facts_of(d.name, _stock_bars(d, d.name))
            except (OSError, ValueError, csv.Error):
                continue
            if r is not None:
                rows[d.name] = r
    except OSError:
        pass
    try:                                # 3. the screener table's market columns (never its judgment)
        with open(main / 'screeners' / model / 'reports' / f"{model}_candidates.csv", newline='') as fh:
            rd = csv.reader(fh)
            head = next(rd, [])
            for c in rd:
                if not c or not c[0] or c[0] in rows:
                    continue
                r = {'ticker': c[0]}
                for col, key in CANDIDATE_KEEP:
                    if col in head:
                        i = head.index(col)
                        if i < len(c) and c[i] != '':
                            r[key] = c[i] if col in CANDIDATE_TEXT else _round_half_away(_dnum(c[i]), 3)
                rows[c[0]] = r
    except (OSError, csv.Error):
        pass
    return [rows[t] for t in sorted(rows)]


def _f(v) -> float:
    try:
        return float(v) if v is not None else 0.0
    except (TypeError, ValueError):
        return 0.0


SIP_FREE_NOTE = ("The model's judgment is left out: plans[] are only the tickers the model watches, universe[] is raw "
                 "market data in ticker order. No model rule applies to you: only the limits you set.")


def blank_context(payload: dict, core, model: str, settings_path, env=None, sip_free: bool = False) -> dict:
    """The blank slate's context additions: the class cone, the core's settings and its playbook. sip_free: the
    model's plans bare (ticker and last price), no cone, the class's universe as raw facts."""
    main = main_root(core, env)
    if sip_free:
        payload['plans'] = [{'ticker': p.get('ticker'), 'last_price': p.get('last_price')}
                            for p in payload.get('plans') or []]
        payload['universe'] = hold_universe(main, model)
        payload['sip_free'] = SIP_FREE_NOTE
    else:
        # the class cone: DEV's ($OSA_DEV_DATA/var/internal/..., automate/osa_class_cone.sh, 12/04/2026), else the
        # main root's (production's, read only)
        rel = Path('var') / 'internal' / 'screeners' / model / 'reports' / 'forecast' / f"{model}_forecast_latest.json"
        cone = sip_agent._devdb().dev_root(env) / rel
        if not cone.exists():
            cone = main / rel
        try:
            if cone.exists():
                payload['cone'] = json.loads(cone.read_text())
        except (OSError, ValueError):
            pass
    try:
        if settings_path:
            payload['your_settings'] = json.loads(Path(settings_path).read_text())
    except (OSError, ValueError):
        pass
    try:
        pb = (sip_agent.agent_root(core.root) / 'agent' / f"{model}_playbook.md").read_text()
    except OSError:
        pb = ''
    payload['your_playbook'] = pb or '(empty: you have not written one yet)'
    return payload


def apply_blank(core, model: str, value: dict, settings_path, mode: str, context: Path, now, env=None) -> list:
    """An applied blank-slate trade plan's own changes: its playbook, its settings (any top-level hold setting, same
    type; never live_ or secret-like keys, nor objects; never in live; backed up and logged) and its screener
    suggestions. Returns the settings applied. Never raises."""
    applied = []
    pb = value.get('playbook')
    if isinstance(pb, str) and pb:
        try:
            d = sip_agent._devdb().check_dev_write(sip_agent.agent_root(core.root) / 'agent')
            d.mkdir(parents=True, exist_ok=True)
            (d / f"{model}_playbook.md").write_text(pb[:PLAYBOOK_MAX] + '\n')
        except OSError as error:
            log.warning("%s playbook not written: %s", model, error)
    st = value.get('settings')
    if isinstance(st, list) and st and mode != 'live' and settings_path:
        try:
            sp = sip_agent._devdb().check_dev_write(Path(settings_path))
            sj = json.loads(sp.read_text())

            def same(a, b):
                if isinstance(a, bool) or isinstance(b, bool):
                    return isinstance(a, bool) and isinstance(b, bool)
                return (isinstance(a, (int, float)) and isinstance(b, (int, float))) or \
                    (isinstance(a, str) and isinstance(b, str)) or (isinstance(a, list) and isinstance(b, list))
            for item in st:
                k = str((item or {}).get('setting') or '') if isinstance(item, dict) else ''
                if not k or k not in sj or k.startswith('live_') or SECRET_RE.search(k) or isinstance(sj[k], dict):
                    continue
                v = item.get('value')
                if not same(sj[k], v):
                    continue
                applied.append({'setting': k, 'old': sj[k], 'new': v, 'reason': item.get('reason')})
                sj[k] = v
            if applied:
                shutil.copy2(sp, sp.with_name(f"{sp.name}.bak_self_tune_{now:%Y%m%d_%H%M%S}"))
                tmp = sp.with_name(sp.name + '.tmp')
                tmp.write_text(json.dumps(sj, indent=1) + '\n')
                os.replace(tmp, sp)
                with open(Path(context).parent / 'self_tune.jsonl', 'a') as f:
                    f.write(json.dumps({'applied': applied}) + '\n')
        except (OSError, ValueError) as error:
            log.warning("%s self tune not applied: %s", model, error)
            applied = []
    sg = value.get('screener_suggestions')
    if isinstance(sg, list) and sg:
        try:
            d = sip_agent._devdb().check_dev_write(sip_agent._devdb().dev_root(env) / 'var' / 'osa_agent_learning')
            d.mkdir(parents=True, exist_ok=True)
            with open(d / 'screener_suggestions.jsonl', 'a') as f:
                for x in sg:
                    x = x if isinstance(x, dict) else {}
                    f.write(json.dumps({'core': core.name, 'model': model, 'suggestion': str(x.get('suggestion') or ''),
                                        'reason': str(x.get('reason') or '')}) + '\n')
        except OSError as error:
            log.warning("%s screener suggestions not written: %s", model, error)
    return applied


def run(core, model, point, plans, book, agent=None, now=None, claude_runner=None, api_client=None, env=None,
        settings_path=None, mode='virtual') -> dict:
    """One decision point on a dev hold core (broker/hold.py HoldCore): the context, the backend (claude_code default,
    api built but off), and what the trader then reads. agent: the hold settings' "agent"; settings_path: the hold
    settings file (the blank slate shows it and may change it); mode: the hold trader's mode."""
    from . import agent_runner
    cfg = agent_config(agent)
    if not cfg['enabled']:
        raise agent_runner.AgentRunError(f"{model} core {core.name} has no agent (hold settings agent.enabled)")
    if core.production:
        raise agent_runner.AgentRunError(f"{model} core {core.name} is the production core: the agent runs only on a "
                                         f"dev hold core")
    if point not in POINTS:
        raise agent_runner.AgentRunError(f"unknown point {point}")
    now = now or datetime.datetime.now()
    why = sip_agent.killed(core.root) or sip_agent.outside_windows(cfg, now) or \
        agent_runner.cost_cap(cfg, day_dir(core.root, model, now.date()))
    if why:                             # no agent call outside its windows: nothing changes
        return {'backend': cfg['backend'], 'ok': True, 'skipped': why, 'status': 'skipped', 'why': why}
    payload = build_context(core.root, model, point, now, plans, book)
    blank = blank_slate(core, point, agent)
    if blank:
        payload = blank_context(payload, core, model, settings_path, env, sip_free=bool((agent or {}).get('sip_free')))
    context = write_context(core.root, model, point, now, payload, cfg)
    decision = Path(json.loads(context.read_text())['decision_file'])
    prompt = prompt_text('trade_plan_blank' if blank else point)
    if cfg['backend'] == 'api':
        out = agent_runner.run_api(cfg, prompt, context, decision, api_client, env)
    elif cfg['backend'] == 'command':
        out = agent_runner.run_command(cfg, prompt, context, decision, claude_runner, env)
    else:
        out = agent_runner.run_claude_code(cfg, prompt, context, decision, claude_runner)
    agent_runner.record_cost(context.parent, point, out)
    when = datetime.datetime.fromtimestamp(decision.stat().st_mtime) if decision.exists() else now
    d = read(core.root, model, point, payload['key'], max(now, when), cfg, limits_for(plans, book))
    log_decision(core.root, model, now, d)
    if d.status == 'applied' and blank:
        tuned = apply_blank(core, model, d.value or {}, settings_path, mode, context, now, env)
        if tuned:
            out['self_tune'] = tuned
    out.update(context=str(context), decision=str(decision), status=d.status, why=d.why, notes=d.notes)
    return out
