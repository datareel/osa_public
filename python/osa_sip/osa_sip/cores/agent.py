# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The Claude_AI core's decision interface: an AI agent makes the core's decisions at fixed points, through files,
and the core checks every decision against the hard trade-settings limits and falls back to Public's decision
when a file is missing, late or invalid (design rule 2026-10-30).

Per day, under DEV's root of the core (agent_root: the core's root under $OSA_DEV_DATA/cores/<name>, DEV's own main
root $OSA_DEV_DATA for the production core; 12/04/2026: never under production's main root): agent/<YYYY-MM-DD>/
  context_<point>_<stamp>.json    what the agent decides from (build_context): the core's lists and picks, the
                                  trader's day so far, the settings and their limits, the decision schema
  <point>_<key>.json              the agent's decision (one file; key = phase or stamp, see POINTS)
  decisions.jsonl                 every decision the core read: applied (as clamped) or fell back, and why

Decision points (every decision carries "side": "long" - the short side is added later without rework):
  session_plan   key = pre | regular | post. {"trade": bool, "max_entries": int, "reason": str}
                 trade false pauses the session's entries; max_entries lowers (never raises) its entry cap
  pick_review    key = stamp. {"phase": .., "keep": [tickers], "drop": [{"ticker", "reason"}], "reason": str}
                 a dropped pick gets no new entry; keep only re-ranks; tickers not on the list are ignored
  sizing         key = stamp. {"tickers": {T: {"size_factor": 0.1-1.0, "reason": str}}}  never above 1.0
  exits          key = stamp. {"tickers": {T: {"exit": "target1", "reason": str}}}  target1 only: everything
                 at Target 1 (the conservative exit); the agent can never widen an exit
  nightly_tune   key = date. {"proposals": [{"setting", "value", "reason"}]}  proposals for the owner, NEVER
                 applied automatically
A decision applies when it is valid, written within its point's deadline after its context (core.json
"agent": {"deadlines": {point: seconds}}) and, for the stamped points, not older than max_age_min. Anything
else falls back to Public's decision (no change), logged with the reason.

The agent's decisions reach the SIP trader as AgentControls, merged with the owner's own controls (the most
careful wins: a pause or block from either stands, the smaller size factor wins) - they can only make the
trader more careful, never less.
"""

from __future__ import annotations

import dataclasses
import datetime
import json
import logging
import os
import re
import tempfile
from pathlib import Path

log = logging.getLogger('osa_sip.cores.agent')

SIDES = ('long',)                       # 'short' joins when the short lists are built
PHASES = ('pre', 'regular', 'post')
POINTS = ('session_plan', 'pick_review', 'sizing', 'exits', 'nightly_tune', 'trade_plan')
STAMPED = ('pick_review', 'sizing', 'exits', 'trade_plan')
DEFAULT_DEADLINES = {'session_plan': 900, 'pick_review': 300, 'sizing': 300, 'exits': 300, 'nightly_tune': 3600,
                     'trade_plan': 300}
TRADE_PLAN_MAX = 5                       # entries in one trade plan (an ai_trader core's own trades)
DEFAULT_AGENT = {'enabled': False, 'backend': 'claude_code', 'auth': 'api_key', 'windows': [], 'model': '', 'deadlines': {}, 'max_age_min': 30,
                 'timeout_sec': 300, 'max_turns': 8, 'own_trades': False, 'live_ok': False}
SIZE_RANGE = (0.1, 1.0)
TICKER_RE = re.compile(r'^[A-Z0-9][A-Z0-9.\-]{0,9}$')
SCHEMAS = {          # the shape of each decision (also given to the agent in its context)
    'session_plan': {'required': {'schema': str, 'day': str, 'phase': str, 'side': str, 'trade': bool},
                     'optional': {'max_entries': int, 'reason': str, 'context': str}},
    'pick_review': {'required': {'schema': str, 'day': str, 'phase': str, 'side': str, 'keep': list},
                    'optional': {'drop': list, 'reason': str, 'context': str, 'list_stamp': str}},
    'sizing': {'required': {'schema': str, 'day': str, 'side': str, 'tickers': dict},
               'optional': {'reason': str, 'context': str}},
    'exits': {'required': {'schema': str, 'day': str, 'side': str, 'tickers': dict},
              'optional': {'reason': str, 'context': str}},
    'nightly_tune': {'required': {'schema': str, 'day': str, 'side': str, 'proposals': list},
                     'optional': {'reason': str, 'context': str}},
    'trade_plan': {'required': {'schema': str, 'day': str, 'phase': str, 'side': str, 'entries': list},
                   'optional': {'reason': str, 'context': str}},
}


class DecisionError(ValueError):
    """A decision file the core can't trust: it falls back to Public."""


def outside_windows(cfg: dict, now: datetime.datetime) -> str:
    """'' when the agent may run now, else why not (11/24, personal: "only want the AI assistance from 7:30 to 8:30 and
    9:30 to 10:30"): cfg['windows'] is a list of ["HH:MM", "HH:MM"] (start included, end excluded); [] = any time. A
    malformed window is left out."""
    wins = cfg.get('windows') or []
    good = [w for w in wins if isinstance(w, (list, tuple)) and len(w) == 2 and all(
        isinstance(x, str) and len(x) == 5 and x[2] == ':' and x[:2].isdigit() and x[3:].isdigit() for x in w)]
    if not good:
        return ''
    t = now.strftime('%H:%M')
    if any(a <= t < b for a, b in good):
        return ''
    return f"outside the agent windows ({', '.join(f'{a}-{b}' for a, b in good)}) at {t}"


def agent_config(manifest: dict) -> dict:
    cfg = dict(DEFAULT_AGENT)
    cfg.update(manifest.get('agent') or {})
    cfg['deadlines'] = dict(DEFAULT_DEADLINES, **(cfg.get('deadlines') or {}))
    return cfg


def agent_root(root) -> Path:
    """Where a core's agent files are (12/04/2026): DEV's root of the core (dev_root_of): a dev core's own root (under
    $OSA_DEV_DATA), $OSA_DEV_DATA for the production core's main root. The writer and the trader that reads the
    decisions both go through here, so they meet in the same folder."""
    return dev_root_of(root)


def day_dir(root, day: datetime.date) -> Path:
    return agent_root(root) / 'agent' / day.isoformat()


def decision_path(root, day, point: str, key: str) -> Path:
    if point not in POINTS:
        raise ValueError(point)
    return day_dir(root, day) / f"{point}_{key}.json"


def _atomic_json(path: Path, doc) -> Path:
    _devdb().check_dev_write(path)          # DEV's AI cores write only under $OSA_DEV_DATA
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix='.' + path.name + '.')
    with os.fdopen(fd, 'w') as f:
        json.dump(doc, f, indent=1, default=str)
    os.replace(tmp, path)
    return path


# ------------------------------------------------------------------------------------------------
# Validation: the schema, then the hard limits (clamping)
# ------------------------------------------------------------------------------------------------

def validate(point: str, doc, day: datetime.date, limits: dict) -> tuple[dict, list]:
    """(the decision as the core will apply it, notes on what was clamped). Raises DecisionError for a decision
    that does not fit its schema. limits: {'entries': {phase: cap}, 'tickers': set (the list; empty = any)}."""
    spec = SCHEMAS[point]
    if not isinstance(doc, dict):
        raise DecisionError('not a JSON object')
    for key, kind in spec['required'].items():
        if key not in doc:
            raise DecisionError(f"missing {key}")
        if not isinstance(doc[key], kind) or (kind is int and isinstance(doc[key], bool)):
            raise DecisionError(f"{key} must be {kind.__name__}")
    for key, kind in spec['optional'].items():
        if key in doc and (not isinstance(doc[key], kind) or (kind is int and isinstance(doc[key], bool))):
            raise DecisionError(f"{key} must be {kind.__name__}")
    unknown = sorted(set(doc) - set(spec['required']) - set(spec['optional']))
    if unknown:
        raise DecisionError(f"unknown keys {unknown}")
    if doc['schema'] != f"{point}/1":
        raise DecisionError(f"schema must be {point}/1")
    if doc['day'] != day.isoformat():
        raise DecisionError(f"day {doc['day']} is not {day}")
    if doc['side'] not in SIDES:
        raise DecisionError(f"side {doc['side']!r} is not one of {SIDES}")
    out, notes = {'side': doc['side'], 'reason': str(doc.get('reason') or '')[:500]}, []
    listed = {t.upper() for t in limits.get('tickers') or ()}

    def ticker(t):
        t = str(t).strip().upper()
        if not TICKER_RE.match(t):
            raise DecisionError(f"bad ticker {t!r}")
        return t
    if point == 'session_plan':
        if doc['phase'] not in PHASES:
            raise DecisionError(f"phase {doc['phase']!r}")
        out.update(phase=doc['phase'], trade=doc['trade'])
        cap = (limits.get('entries') or {}).get(doc['phase'])
        if 'max_entries' in doc:
            n = doc['max_entries']
            if n < 0:
                raise DecisionError('max_entries is negative')
            if cap is not None and n > cap:
                notes.append(f"max_entries {n} -> {cap} (the trade settings' cap)")
                n = cap
            out['max_entries'] = n
    elif point == 'pick_review':
        if doc['phase'] not in PHASES:
            raise DecisionError(f"phase {doc['phase']!r}")
        keep = [ticker(t) for t in doc['keep']]
        drops = []
        for d in doc.get('drop') or []:
            if not isinstance(d, dict) or 'ticker' not in d:
                raise DecisionError('drop entries are {"ticker", "reason"}')
            drops.append((ticker(d['ticker']), str(d.get('reason') or '')[:200]))
        if listed:
            extra = [t for t in keep if t not in listed]
            if extra:
                notes.append(f"not on the list, ignored: {', '.join(extra)}")
            keep = [t for t in keep if t in listed]
            drops = [(t, r) for t, r in drops if t in listed]
        out.update(phase=doc['phase'], keep=keep, drop=dict(drops))
    elif point == 'sizing':
        sizes = {}
        for t, v in doc['tickers'].items():
            if not isinstance(v, dict) or not isinstance(v.get('size_factor'), (int, float)) \
                    or isinstance(v.get('size_factor'), bool):
                raise DecisionError('tickers are {T: {"size_factor": x}}')
            f = float(v['size_factor'])
            clamped = min(max(f, SIZE_RANGE[0]), SIZE_RANGE[1])
            if clamped != f:
                notes.append(f"{t} size_factor {f:g} -> {clamped:g}")
            sizes[ticker(t)] = (clamped, str(v.get('reason') or '')[:200])
        out['tickers'] = sizes
    elif point == 'exits':
        exits = {}
        for t, v in doc['tickers'].items():
            if not isinstance(v, dict) or v.get('exit') != 'target1':
                raise DecisionError('exits are {T: {"exit": "target1"}}: the agent can only make an exit earlier')
            exits[ticker(t)] = str(v.get('reason') or '')[:200]
        out['tickers'] = exits
    elif point == 'nightly_tune':
        props = []
        for p in doc['proposals']:
            if not isinstance(p, dict) or not isinstance(p.get('setting'), str) or 'value' not in p:
                raise DecisionError('proposals are {"setting", "value", "reason"}')
            props.append({'setting': p['setting'], 'value': p['value'], 'reason': str(p.get('reason') or '')[:500]})
        out['proposals'] = props           # for the owner to review: never applied
    elif point == 'trade_plan':
        if doc['phase'] not in PHASES:
            raise DecisionError(f"phase {doc['phase']!r}")
        entries, seen = [], set()
        for e in doc['entries']:
            if not isinstance(e, dict) or 'ticker' not in e:
                raise DecisionError('entries are {"ticker", "buy", "stop", "target", "reason"}')
            t = ticker(e['ticker'])
            nums, bad = {}, ''
            for k in ('buy', 'stop', 'target'):
                v = e.get(k)
                if not isinstance(v, (int, float)) or isinstance(v, bool) or v <= 0:
                    bad = bad or f"{k} must be a price above 0"
                else:
                    nums[k] = float(v)
            if not bad and not nums['stop'] < nums['buy'] < nums['target']:
                bad = 'needs stop < buy < target'
            if bad:                     # one bad entry is left out, the rest of the plan stands
                notes.append(f"{t} left out: {bad}")
                continue
            if t in seen:
                notes.append(f"{t} listed twice, the first kept")
                continue
            if len(entries) >= TRADE_PLAN_MAX:
                notes.append(f"more than {TRADE_PLAN_MAX} entries, {t} left out")
                continue
            seen.add(t)
            entries.append(dict(ticker=t, **nums, reason=str(e.get('reason') or '')[:200]))
        out.update(phase=doc['phase'], entries=entries)
    return out, notes


# ------------------------------------------------------------------------------------------------
# Reading decisions, with the fallback to Public
# ------------------------------------------------------------------------------------------------

@dataclasses.dataclass
class Decision:
    point: str
    key: str
    status: str                 # 'applied' | 'fallback'
    why: str
    value: dict | None = None
    notes: list = dataclasses.field(default_factory=list)
    path: str = ''

    def record(self) -> dict:
        return {'point': self.point, 'key': self.key, 'status': self.status, 'why': self.why, 'notes': self.notes,
                'path': self.path, 'side': (self.value or {}).get('side', 'long')}


def _context_time(root, day, doc) -> datetime.datetime | None:
    name = doc.get('context') if isinstance(doc, dict) else None
    if not name:
        return None
    path = day_dir(root, day) / Path(str(name)).name
    try:
        return datetime.datetime.fromisoformat(json.loads(path.read_text())['created'])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def read(root, point: str, key: str, now: datetime.datetime, cfg: dict, limits: dict) -> Decision:
    """The decision at a point (key: phase / stamp / date), or Public's (no change) with the reason."""
    day = now.date()
    path = decision_path(root, day, point, key)
    if not path.exists():
        return Decision(point, key, 'fallback', 'missing', path=str(path))
    try:
        doc = json.loads(path.read_text())
        value, notes = validate(point, doc, day, limits)
    except (OSError, ValueError) as error:
        return Decision(point, key, 'fallback', f"invalid: {error}", path=str(path))
    written = datetime.datetime.fromtimestamp(path.stat().st_mtime)
    created = _context_time(root, day, doc)
    deadline = cfg['deadlines'].get(point, DEFAULT_DEADLINES[point])
    if created is not None and (written - created).total_seconds() > deadline:
        return Decision(point, key, 'fallback', f"late: {int((written - created).total_seconds())}s after its "
                        f"context, deadline {deadline}s", path=str(path))
    # a trade plan stays for the day (the agent may only run in its windows); the other stamped points age out
    if point in STAMPED and point != 'trade_plan' and (now - written).total_seconds() > cfg['max_age_min'] * 60:
        return Decision(point, key, 'fallback', f"stale: older than {cfg['max_age_min']} min", path=str(path))
    return Decision(point, key, 'applied', 'valid', value, notes, str(path))


def latest_key(root, day: datetime.date, point: str) -> str | None:
    """The newest decision file's key of a stamped point today."""
    folder = day_dir(root, day)
    if not folder.is_dir():
        return None
    keys = sorted(p.name[len(point) + 1:-5] for p in folder.glob(f"{point}_*.json"))
    return keys[-1] if keys else None


def kill_path(root) -> Path:
    """The ai_trader kill switch (11/24): <core root>/agent/KILL stops the agent's runs and its new entries; what
    the trader already holds keeps its stops and targets."""
    return agent_root(root) / 'agent' / 'KILL'


def killed(root) -> str:
    """'' when the core's agent may run, else why not (the kill file's first line, or 'agent/KILL')."""
    path = kill_path(root)
    if not path.exists():
        return ''
    try:
        text = path.read_text().strip().splitlines()
    except OSError:
        text = []
    return f"killed: {text[0][:200] if text and text[0].strip() else 'agent/KILL'}"


def kill_time(root) -> datetime.datetime | None:
    """When the kill file was written (its modification time, naive local), None without one."""
    try:
        return datetime.datetime.fromtimestamp(kill_path(root).stat().st_mtime).replace(microsecond=0)
    except OSError:
        return None


def plan_applies(plan_phase: str, phase: str | None) -> bool:
    """A trade plan applies in its own session and the later ones of the day (a pre-market plan carries into the
    regular session until a newer plan replaces it)."""
    return phase is None or (phase in PHASES and PHASES.index(plan_phase) <= PHASES.index(phase))


def own_trade_rows(root, now: datetime.datetime, cfg: dict, phase: str | None, rows: list) -> list:
    """An ai_trader core's plan rows: the latest valid trade plan's entries as day trade rows (the list's row of the
    ticker as the base when it has one). [] when there is no valid plan for this session."""
    if not cfg.get('enabled') or killed(root):      # an ai_trader with its agent off or killed trades nothing new
        return []
    key = latest_key(root, now.date(), 'trade_plan')
    if key is None:
        return []
    d = read(root, 'trade_plan', key, now, cfg, {})
    if d.status != 'applied' or not plan_applies(d.value['phase'], phase):
        return []
    base = {str(r.get('Ticker') or '').upper(): r for r in rows or ()}
    out = []
    for rank, e in enumerate(d.value['entries'], 1):
        buy, stop, target = e['buy'], e['stop'], e['target']
        row = dict(base.get(e['ticker']) or {})
        row.update({'Ticker': e['ticker'], 'Model': 'ai_trader', 'DT_Rank': rank, 'Session_Day': now.date().isoformat(),
                    'Session_Phase': phase or d.value['phase'], 'Direction': 'Bullish', 'Entry_Style': 'Full size',
                    'Entry_State': 'AI trade plan', 'Entry_Note': e['reason'], 'Buy_Start': buy, 'Add_Price': buy,
                    'Stop_Exit': stop, 'Sell_Target_1': target, 'Sell_Target_2': target,
                    'Reward_Risk': round((target - buy) / (buy - stop), 2), 'AI_Plan': key})
        row.setdefault('Reference_Price', buy)
        row.setdefault('Close', buy)
        out.append(row)
    return out


def log_decision(root, now: datetime.datetime, d: Decision) -> None:
    """Append a decision's outcome to decisions.jsonl once (the same point, key, status and reason once)."""
    path = day_dir(root, now.date()) / 'decisions.jsonl'
    rec = dict(d.record(), time=now.isoformat(timespec='seconds'))
    try:
        if path.exists():
            for line in path.read_text().splitlines()[-200:]:
                old = json.loads(line)
                if all(old.get(k) == rec[k] for k in ('point', 'key', 'status', 'why', 'path')):
                    return
        _devdb().check_dev_write(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, 'a') as f:
            f.write(json.dumps(rec, default=str) + '\n')
    except (OSError, ValueError) as error:
        log.warning("decision log %s: %s", path, error)


# ------------------------------------------------------------------------------------------------
# What the trader applies
# ------------------------------------------------------------------------------------------------

@dataclasses.dataclass
class AgentControls:
    pause: dict = dataclasses.field(default_factory=dict)        # phase -> reason
    entries: dict = dataclasses.field(default_factory=dict)      # phase -> max entries
    blocked: dict = dataclasses.field(default_factory=dict)      # ticker -> reason
    sizes: dict = dataclasses.field(default_factory=dict)        # ticker -> factor (<= 1)
    target1: dict = dataclasses.field(default_factory=dict)      # ticker -> reason
    trades: list = dataclasses.field(default_factory=list)       # an ai_trader core's own entries (trade_plan)
    decisions: list = dataclasses.field(default_factory=list)

    def summary(self) -> dict:
        return {'pause': self.pause, 'entries': self.entries, 'blocked': self.blocked, 'sizes': self.sizes,
                'target1': sorted(self.target1),
                'trades': [e['ticker'] for e in self.trades], 'side': 'long'}


def controls(root, now: datetime.datetime, cfg: dict, limits: dict, phase: str | None) -> AgentControls:
    """The agent's valid decisions for the trader right now; each one read is logged (applied or fallback)."""
    c = AgentControls()
    day = now.date()
    for p in PHASES:
        d = read(root, 'session_plan', p, now, cfg, limits)
        c.decisions.append(d)
        if d.status == 'applied':
            if not d.value['trade']:
                c.pause[p] = d.value['reason'] or 'agent: no trading this session'
            if 'max_entries' in d.value:
                c.entries[p] = d.value['max_entries']
    for point in STAMPED:
        key = latest_key(root, day, point)
        if key is None:
            c.decisions.append(Decision(point, '-', 'fallback', 'missing'))
            continue
        d = read(root, point, key, now, cfg, limits)
        c.decisions.append(d)
        if d.status != 'applied':
            continue
        if point == 'pick_review' and (phase is None or d.value['phase'] == phase):
            c.blocked.update({t: r or 'agent: dropped in review' for t, r in d.value['drop'].items()})
        elif point == 'sizing':
            c.sizes.update({t: f for t, (f, _) in d.value['tickers'].items()})
        elif point == 'exits':
            c.target1.update(d.value['tickers'])
        elif point == 'trade_plan' and plan_applies(d.value['phase'], phase):
            c.trades = d.value['entries']
    for d in c.decisions:
        if d.key != '-':
            log_decision(root, now, d)
    return c


def merge_human(human_controls, agent: AgentControls):
    """The owner's controls with the agent's added, the most careful winning (human.HumanControls)."""
    from ..broker import human
    for phase, why in agent.pause.items():
        if not human_controls.pause.get(phase):
            human_controls.pause[phase] = True
            human_controls.pause_reason = (human_controls.pause_reason + '; ' if human_controls.pause_reason
                                           else '') + f"agent ({phase}): {why}"
    for t, why in agent.blocked.items():
        tc = human_controls.tickers.setdefault(t, human.TickerControl())
        if not tc.block:
            tc.block, tc.reason = True, f"agent: {why}"
    for t, f in agent.sizes.items():
        tc = human_controls.tickers.setdefault(t, human.TickerControl())
        tc.size_factor = min(tc.size_factor, f)
    return human_controls


def clamp_entries(settings, agent: AgentControls):
    """Trade settings with the agent's per-session entry caps (never raised)."""
    change = {}
    for phase, n in agent.entries.items():
        key = f"goal_trades_{phase}"
        if hasattr(settings, key) and n < getattr(settings, key):
            change[key] = n
    return dataclasses.replace(settings, **change) if change else settings


def entry_limits(settings) -> dict:
    return {p: getattr(settings, f"goal_trades_{p}", None) for p in PHASES}


# ------------------------------------------------------------------------------------------------
# The context bundle
# ------------------------------------------------------------------------------------------------

def write_context(root, point: str, now: datetime.datetime, payload: dict, cfg: dict) -> Path:
    """agent/<day>/context_<point>_<stamp>.json: what the agent decides from, with the schema it answers in,
    the deadline and the decision file it must write."""
    stamp = now.strftime('%Y%m%d_%H%M%S')
    key = payload.get('key') or stamp
    name = f"context_{point}_{stamp}.json"
    doc = {'side': 'long', 'point': point, 'created': now.isoformat(timespec='seconds'),
           'day': now.date().isoformat(), 'context_file': name,
           'deadline_sec': cfg['deadlines'].get(point, DEFAULT_DEADLINES[point]),
           'decision_file': str(decision_path(root, now.date(), point, key)),
           'decision_schema': {'schema': f"{point}/1", **{k: v.__name__ for k, v in SCHEMAS[point]['required'].items()},
                               'optional': {k: v.__name__ for k, v in SCHEMAS[point]['optional'].items()}},
           'rules': RULES[point], **payload}
    return _atomic_json(day_dir(root, now.date()) / name, doc)


RULES = {
    'session_plan': "Decide whether the core trades this session and at most how many entries (never more than "
                    "limits.entries). Only side 'long' exists for now.",
    'pick_review': "Keep (in your order) or drop the picks of the current list. You cannot add tickers. A drop "
                   "means no new entry today.",
    'sizing': "A size factor 0.1-1.0 per ticker; never above 1.0 (the trade limits stay).",
    'exits': "Only {\"exit\": \"target1\"} per ticker: sell everything at Target 1. You cannot widen an exit.",
    'nightly_tune': "Proposals of trade-setting changes for the owner to review; never applied automatically.",
    'trade_plan': "An ai_trader core's own entries: up to 5 {ticker, buy, stop, target, reason} with stop < buy < "
                  "target. The trader sizes each by the core's risk per trade and the trade limits.",
}


SIP_FREE_FLAG = 'agent_sip_free.on'      # etc/<flag>: an AI core free of the SIP's judgment (11/30/2026)
SIP_JUDGMENT = ('DT_Rank', 'Day_Trade_Score', 'Session_Score', 'Collapse_Risk', 'Buy_Start', 'Add_Price', 'Stop_Exit',
                'Sell_Target_1', 'Sell_Target_2', 'Reward_Risk', 'Entry_Style', 'Entry_State', 'Reasons', 'Warnings',
                'Regression_Adj')
MOVER_KEYS = ('Ticker', 'Price', 'Change', 'Volume', 'Market_Cap', 'Sector', 'Industry', 'Country', 'ATR',
              'High52_Dist', 'Low52_Dist')
MOVERS_MAX = 40


def _lead_float(text) -> float:
    """The number a C++ std::stod reads at the start of the text (0 when none): '0.05' and '5%' both read."""
    m = re.match(r'\s*[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?', str(text or ''))
    return float(m.group(0)) if m else 0.0


def movers_pool(main) -> list:
    """Up to MOVERS_MAX of the market's top movers (by Change) from the main root's newest gainers scan
    (var/osa_sip_run_cpp/driver/<stamp>/inputs/gainers.csv), raw market data only (MOVER_KEYS), in ticker order.
    Read only; [] when there is no scan."""
    import csv
    drv = Path(main) / 'var' / 'osa_sip_run_cpp' / 'driver'
    try:
        stamps = sorted(d.name for d in drv.iterdir() if (d / 'inputs' / 'gainers.csv').exists())
    except OSError:
        return []
    if not stamps:
        return []
    with open(drv / stamps[-1] / 'inputs' / 'gainers.csv', newline='') as f:
        rows = [{k: r.get(k) for k in MOVER_KEYS if k in r} for r in csv.DictReader(f)]
    rows.sort(key=lambda r: -_lead_float(r.get('Change')))      # stable: ties keep the scan's order
    return sorted(rows[:MOVERS_MAX], key=lambda r: str(r.get('Ticker') or ''))


def _devdb():
    """python/osa_devdb.py: DEV's data root ($OSA_DEV_DATA, ~/osa_public_data)."""
    import sys as _sys
    _py = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    if _py not in _sys.path:
        _sys.path.insert(0, _py)
    import osa_devdb
    return osa_devdb


def dev_root_of(root) -> Path:
    """DEV's root of the core (osa_devdb.dev_core_root): where the DEV twins of osa_prod's options_flow.py,
    today_list.py and agent_inputs.py keep their switches and write (12/04/2026; never the core's production root)."""
    return _devdb().dev_core_root(root)


def main_of(root) -> Path:
    """The main data root a core reads (production's, read only): $OSA_CORE_MAIN_DATA once a dev core is activated,
    else <main>/cores/<name>'s main, else the root itself (the production core)."""
    env = os.environ.get('OSA_CORE_MAIN_DATA')
    if env:
        return Path(env).expanduser()
    root = Path(root)
    return root.parent.parent if root.parent.name == 'cores' else root


def dev_inputs_dir(root, day) -> Path:
    """DEV's agent inputs of the day (python/osa_agents/agent_inputs.py): <DEV root>/agent/<day>/inputs."""
    return dev_root_of(root) / 'agent' / str(day) / 'inputs'


OPTIONS_KEYS = ('source', 'time', 'tag', 'call_volume', 'put_volume', 'call_put_ratio', 'put_share', 'ntm_calls',
                'ntm_puts', 'top_call', 'top_put', 'near_expiry', 'call_jump', 'put_jump', 'oi', 'ooa_activity')


def dev_options(root, day: str) -> dict:
    """Today's option-chain reads of the core's picks (osa_prod 6c63a70 twin, python/osa_options/options_flow.py:
    OOA's shared feed with OOA's unusual options activity), from DEV's root, only with its etc/options_flow.on.
    {TICKER: read}; {} when off or nothing read today."""
    dev = dev_root_of(root)
    if not (dev / 'etc' / 'options_flow.on').exists():
        return {}
    try:
        latest = json.loads((dev / 'var' / 'osa_options' / 'latest.json').read_text())
    except (OSError, ValueError):
        return {}
    return {t: {k: r[k] for k in OPTIONS_KEYS if k in r} for t, r in sorted(latest.items())
            if isinstance(r, dict) and r.get('day') == day}


def dev_today_list(root) -> list:
    """DEV's today list of the core (osa_prod 79eef56 twin, python/osa_agents/today_list.py: the configured source and
    the liquid movers), only with DEV's etc/today_list.json. Candidates to look at only: as in production, where they
    become the core's hot picks, what the agent may trade is still the core's own lists (and the movers pool)."""
    dev = dev_root_of(root)
    if not (dev / 'etc' / 'today_list.json').exists():
        return []
    try:
        lines = (dev / 'etc' / 'today_list.txt').read_text().splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        t = line.split('#', 1)[0].strip().upper()
        if t and t not in out:
            out.append(t)
    return out


def build_context(root, point: str, now: datetime.datetime, settings=None, key: str | None = None) -> dict:
    """The payload for a point from the core's files: its lists of the session, the trader's day, the settings
    and the limits. Small and secret-free (no credentials are ever in these files)."""
    import csv
    root = Path(root)
    reports = root / 'screeners' / 'sip' / 'reports'
    lists = {}
    for name in ('sip_daytrade_top10.csv',) + tuple(f'sip_daytrade_top10_{p}.csv' for p in PHASES):
        path = reports / name
        if path.exists():
            with open(path) as f:
                rows = list(csv.DictReader(f))
            keep = ('Ticker', 'DT_Rank', 'Day_Trade_Score', 'Session_Score', 'Collapse_Risk', 'Sessions',
                    'Buy_Start', 'Add_Price', 'Stop_Exit', 'Sell_Target_1', 'Sell_Target_2', 'Reward_Risk',
                    'Entry_Style', 'Entry_State', 'Intraday_Trend', 'Change', 'RVOL', 'ATR_Pct', 'Reasons',
                    'Warnings', 'Regression_Adj')
            lists[name[:-4]] = [{k: r.get(k) for k in keep if k in r} for r in rows[:20]]
    movers = []
    if (root / 'etc' / SIP_FREE_FLAG).exists():
        # 11/30/2026 (osa_prod ab396e5): the AI traders are bound by no SIP rule. etc/agent_sip_free.on: the SIP lists
        # lose the SIP's own judgment (ranks, scores, levels, entry reads, reasons) and a "movers" pool is added (raw
        # market data, unranked). The agent picks from both; its trade plan may name any of them.
        for rows in lists.values():
            for r in rows:
                for k in SIP_JUDGMENT:
                    r.pop(k, None)
        movers = movers_pool(main_of(root))             # production's main root (read only)
    ledger = root / 'trading' / 'webull' / 'virtual' / f"{now.date():%Y-%m-%d}.jsonl"
    day = {'entries': 0, 'fills': 0, 'events': 0}
    if ledger.exists():
        for line in ledger.read_text().splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            day['events'] += 1
            if r.get('event') == 'placed' and (r.get('intent') or {}).get('purpose') == 'entry':
                day['entries'] += 1
            if r.get('event') == 'status' and r.get('status') == 'FILLED':
                day['fills'] += 1
    payload = {'key': key or (now.strftime('%Y%m%d_%H%M%S') if point in STAMPED else None),
               'phase': key if point == 'session_plan' else None,
               'now': now.isoformat(timespec='seconds'), 'lists': lists, 'trader_day': day}
    if movers:
        payload['movers'] = movers
    # 12/04/2026 (DEV twins of osa_prod 79eef56 and 6c63a70): DEV's today list (with the liquid movers) and the option
    # reads of the core's picks from OOA's feed, from DEV's root of the core; only when switched on there
    today_list = dev_today_list(root)
    if today_list:
        payload['today_list'] = today_list
    options = dev_options(root, now.date().isoformat())
    if options:
        payload['options'] = options
    if settings is not None:
        payload['limits'] = {'entries': entry_limits(settings), 'size_factor': list(SIZE_RANGE),
                             'max_position_dollars': settings.max_position_dollars,
                             'max_open_positions': settings.max_open_positions,
                             'max_daily_loss': settings.max_daily_loss,
                             'max_risk_per_trade': getattr(settings, 'max_risk_per_trade', None),
                             'trade_plan_max': TRADE_PLAN_MAX}
    return payload
