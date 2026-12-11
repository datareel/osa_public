# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Calendar entries: the state of each scheduled event, kept one JSONL file per scheduled ET day,
<out>/<YYYY-MM-DD>/calendar.jsonl, written days ahead. A line is the entry's whole state; a later line of the same
id is its newer state (osa_news_db reads the last one and rewrites the CalendarEntry in place).

  id                 cal:<day>:<kind>:<slug of the name (and symbol)>
  kind               macro_release, central_bank, earnings
  name, agency, symbol, country, period, importance (high / medium / low)
  day, time_et, time (UTC ISO), time_firm (confirmed / estimated / usual_time / date_only), session
  consensus, consensus_source   none until a licensed feed exists (CONSENSUS_SOURCES); earnings: finnhub's estimate
  prior, actual, actual_source, unit
  surprise, surprise_basis      actual - consensus, else actual - prior, divided by the typical move when known
  status             scheduled -> released (an actual), postponed (no actual POSTPONED_AFTER after its time
                     although an actual source covers it: a shutdown, a delay), unconfirmed (past its time with no
                     actual source for it: nothing can say whether it came out), cancelled
  sources            every source that listed it
  revisions          [{at, field, old, old_source, new, new_source}]: a source that changed the time or a number,
                     or two sources that disagree (both kept; FRED's first vintage holds the actual)
  cross_checked      the FRED series a past release's actual was checked against (asked once)
  manual             what a person set (`osa_news.sh calendar set`): {field: value}; a manual value always wins
                     over every source (a source's other value is kept once as a revision), and a manual status
                     (postponed / cancelled) is not changed by finish()

Manual requests: <out>/inputs/manual.jsonl, append-only, one line per `set` (folded in order on every update):
  {at, name, day, kind, symbol, action: moved | postponed | cancelled | actual | clear, to_day, to_time, actual, note}
  moved      the entry on `day` becomes postponed (moved_to), and an entry on to_day at to_time is made (or the
             one there updated) with a 'day' revision; both keep it as manual
  clear      forgets that entry's manual values (the sources' values come back on the next update)
"""

from __future__ import annotations

import datetime
import json
import logging
import os
import re

from .sources import ET, FRED_RELEASES, is_fomc_decision

log = logging.getLogger('osa_news.calendar')

POSTPONED_AFTER = datetime.timedelta(hours=3)
# FRED is asked for a past release's actual from FRED_LAG after its time (FRED has it within about an hour), again at
# most every FRED_RETRY while it has no data yet, and not after FRED_GIVE_UP (the entry then stays as it is); a
# failed request (429, 5xx, a bad answer) is logged and asked again on the next run, the other entries go on
FRED_LAG = datetime.timedelta(hours=1)
FRED_RETRY = datetime.timedelta(hours=6)
FRED_GIVE_UP = datetime.timedelta(days=14)


def _utc(s: str) -> datetime.datetime:
    return datetime.datetime.strptime(s, '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=datetime.timezone.utc)
EARNINGS_POSTPONED_AFTER = datetime.timedelta(hours=36)   # Finnhub posts actuals hours (or a day) late: before
                                                          # this, a missing actual is only 'unconfirmed'
CONSENSUS_SOURCES = ('none', 'finnhub')      # a licensed macro consensus feed adds its name here


def slug(s: str) -> str:
    return re.sub(r'[^a-z0-9]+', '-', (s or '').lower()).strip('-')[:60]


def entry_id(e: dict) -> str:
    base = e.get('symbol') or e.get('name') or ''
    if e.get('kind') == 'macro_release' and not e.get('indicator'):
        base = canonical_release(e.get('name', ''))
    return f"cal:{e['day']}:{e.get('kind')}:{slug(base)}"


# The same release under the names different sources give it (BEA / Census pages vs FRED's release names)
ALIASES = [
    (r'gdp|gross domestic product', 'Gross Domestic Product'),
    (r'personal income and outlays', 'Personal Income and Outlays'),
    (r'advance monthly sales|retail (and food services|trade)', 'Advance Monthly Sales for Retail and Food Services'),
    (r'new residential construction', 'New Residential Construction'),
    (r'consumer price index', 'Consumer Price Index'),
    (r'producer price index', 'Producer Price Index'),
    (r'employment situation', 'Employment Situation'),
    (r'job openings|\bjolts\b', 'Job Openings and Labor Turnover Survey'),
    (r'^cpi$|^consumer prices?$', 'Consumer Price Index'),
    (r'^ppi$', 'Producer Price Index'),
    (r'^(jobs( report)?|nonfarm payrolls|payrolls|nfp)$', 'Employment Situation'),
    (r'^pce$', 'Personal Income and Outlays'),
    (r'^retail sales$', 'Advance Monthly Sales for Retail and Food Services'),
    (r'^housing starts$', 'New Residential Construction'),
]


def canonical_release(name: str) -> str:
    n = (name or '').lower()
    for pat, canon in ALIASES:
        if re.search(pat, n):
            return canon
    return name


def utc_time(day: str, time_et: str) -> str:
    if not time_et:
        return ''
    h, m = (int(x) for x in time_et.split(':'))
    d = datetime.date.fromisoformat(day)
    t = datetime.datetime(d.year, d.month, d.day, h, m, tzinfo=ET).astimezone(datetime.timezone.utc)
    return t.strftime('%Y-%m-%dT%H:%M:%SZ')


def new_entry(raw: dict, now: datetime.datetime) -> dict:
    e = {'kind': raw.get('kind'), 'name': raw.get('name', ''), 'agency': raw.get('agency', ''),
         'symbol': raw.get('symbol', ''), 'country': raw.get('country', 'US'), 'period': raw.get('period', ''),
         'importance': raw.get('importance', 'low'), 'day': raw['day'], 'time_et': raw.get('time_et', ''),
         'time_firm': raw.get('time_firm', 'date_only'), 'session': raw.get('session', ''),
         'consensus': raw.get('consensus'), 'consensus_source': raw.get('consensus_source', 'none'),
         'prior': raw.get('prior'), 'actual': raw.get('actual'), 'actual_source': raw.get('actual_source', ''),
         'unit': raw.get('unit', ''), 'revenue_estimate': raw.get('revenue_estimate'),
         'revenue_actual': raw.get('revenue_actual'), 'typical_move': raw.get('typical_move'),
         'surprise': None, 'surprise_basis': '', 'status': 'scheduled', 'sources': [raw.get('source', '')],
         'revisions': [], 'notation_vote': bool(raw.get('notation_vote')), 'updated': now.strftime('%Y-%m-%dT%H:%M:%SZ')}
    e['indicator'] = bool(raw.get('indicator'))
    if raw.get('event'):
        e['event'] = raw['event']
    if e['kind'] == 'macro_release' and not e['indicator']:
        e['name'] = canonical_release(e['name'])
    e['time'] = utc_time(e['day'], e['time_et'])
    e['id'] = entry_id(e)
    return e


def same_number(field: str, a, b) -> bool:
    """Two sources' numbers that agree within rounding (a percent to 0.05, a level to 0.5 %)."""
    if not isinstance(a, (int, float)) or not isinstance(b, (int, float)) or field in ('time_et',):
        return False
    if abs(a - b) <= 0.051:
        return True
    return abs(a - b) <= 0.005 * max(abs(a), abs(b))


def add_revision(e: dict, rev: dict) -> None:
    """rev appended unless the same change (its time aside) is already there: a source repeating a value that a
    manual one overrides is kept once."""
    same = {k: v for k, v in rev.items() if k != 'at'}
    if not any({k: v for k, v in r.items() if k != 'at'} == same for r in e['revisions']):
        e['revisions'] = e['revisions'] + [rev]


def merge(old: dict, raw: dict, now: datetime.datetime) -> dict:
    """old updated by one source's view of it: new fields filled, changed fields kept as revisions (both sources)."""
    e = dict(old)
    manual = e.get('manual') or {}
    src = raw.get('source', '')
    if src and src not in e['sources']:
        e['sources'] = e['sources'] + [src]
    stamp = now.strftime('%Y-%m-%dT%H:%M:%SZ')
    for f in ('time_et', 'period', 'consensus', 'prior', 'actual', 'revenue_estimate', 'revenue_actual', 'typical_move',
              'importance', 'session', 'time_firm'):
        v = raw.get(f)
        if v in (None, ''):
            continue
        if f in manual:                                # a person set it: the source's value only as a revision
            if e.get(f) != v and not same_number(f, e.get(f), v):
                add_revision(e, {'at': stamp, 'field': f, 'old': v, 'old_source': raw.get(f'{f}_source') or src,
                                 'new': e.get(f), 'new_source': 'manual'})
            continue
        if f == 'time_firm' and e.get('time_firm') == 'confirmed':
            continue                                   # a confirmed time is not made weaker by a usual-time source
        if f == 'time_et' and e.get('time_firm') == 'confirmed' and raw.get('time_firm') != 'confirmed':
            continue
        if e.get(f) in (None, ''):
            e[f] = v
            if f == 'consensus':
                e['consensus_source'] = raw.get('consensus_source', src)
            if f == 'actual':
                e['actual_source'] = raw.get('actual_source', src)
        elif e[f] != v and not same_number(f, e[f], v):
            was = e.get(f'{f}_source') or (e['sources'][0] if e['sources'] else '')
            add_revision(e, {'at': stamp, 'field': f, 'old': e[f], 'old_source': was, 'new': v,
                             'new_source': raw.get(f'{f}_source') or src})
            if f == 'actual' and src == 'fred':
                e['actual'] = v                        # the official actual (FRED's first vintage) wins; the other stays
                e['actual_source'] = raw.get('actual_source', src)       # in the revision with its source
            elif f == 'time_et' and raw.get('time_firm') == 'confirmed':
                e['time_et'] = v
    e['time'] = utc_time(e['day'], e['time_et'])
    e['updated'] = stamp
    return e


def finish(e: dict, now: datetime.datetime, fred_on: bool) -> dict:
    """status and surprise from the entry's state at `now`."""
    e = dict(e)
    manual_status = (e.get('manual') or {}).get('status')
    if manual_status in ('postponed', 'cancelled'):
        e['status'] = manual_status
        return e
    if e.get('actual') is not None:
        e['status'] = 'released'
        basis, base = ('consensus', e['consensus']) if e.get('consensus') is not None else ('prior', e.get('prior'))
        if base is not None:
            raw = e['actual'] - base
            if e['kind'] == 'earnings' and base:
                e['surprise'], e['surprise_basis'] = round(raw / abs(base), 4), f"(actual - {basis}) / |{basis}|"
            elif e.get('typical_move'):
                e['surprise'], e['surprise_basis'] = round(raw / e['typical_move'], 3), f"(actual - {basis}) / typical move"
            else:
                e['surprise'], e['surprise_basis'] = round(raw, 4), f"actual - {basis}"
        return e
    t = e.get('time') or ''
    when = (datetime.datetime.strptime(t, '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=datetime.timezone.utc) if t else
            datetime.datetime.combine(datetime.date.fromisoformat(e['day']) + datetime.timedelta(days=1),
                                      datetime.time(0), tzinfo=ET))
    if now >= when + POSTPONED_AFTER:
        covered = (fred_on and (e['name'] in FRED_RELEASES or is_fomc_decision(e['name']))) or \
            (e['kind'] == 'earnings' and now >= when + EARNINGS_POSTPONED_AFTER)
        e['status'] = 'postponed' if covered else 'unconfirmed'
    else:
        e['status'] = 'scheduled'
    return e


class CalendarStore:
    """<out>/<day>/calendar.jsonl: the newest state of each entry; a changed state appends a line."""

    def __init__(self, out: str):
        self.out = out

    def path(self, day: str) -> str:
        return os.path.join(self.out, day, 'calendar.jsonl')

    def load(self, day: str) -> dict:
        got = {}
        try:
            with open(self.path(day), encoding='utf-8') as h:
                for line in h:
                    try:
                        e = json.loads(line)
                    except ValueError:
                        continue
                    if e.get('id'):
                        got[e['id']] = e
        except OSError:
            pass
        return got

    def write(self, day: str, entries: list) -> int:
        """Appends the entries whose state changed (the 'updated' time aside); returns how many."""
        have = self.load(day)
        new = []
        for e in entries:
            old = have.get(e['id'])
            if old is not None and {k: v for k, v in old.items() if k != 'updated'} == \
                    {k: v for k, v in e.items() if k != 'updated'}:
                continue
            new.append(e)
        if new:
            os.makedirs(os.path.dirname(self.path(day)), exist_ok=True)
            with open(self.path(day), 'a', encoding='utf-8') as h:
                for e in new:
                    h.write(json.dumps(e, sort_keys=True, separators=(',', ':')) + '\n')
        return len(new)


# ---------------------------------------------------------------- manual overrides
MANUAL_ACTIONS = ('moved', 'postponed', 'cancelled', 'actual', 'clear')


def manual_path(out: str) -> str:
    return os.path.join(out, 'inputs', 'manual.jsonl')


def manual_request(name: str, day: str, action: str, now: datetime.datetime, to_day: str = '', to_time: str = '',
                   actual=None, kind: str = '', symbol: str = '', note: str = '') -> dict:
    """One checked request (ValueError on a bad one)."""
    if action not in MANUAL_ACTIONS:
        raise ValueError(f"unknown action {action}")
    datetime.date.fromisoformat(day)
    if action == 'moved':
        datetime.date.fromisoformat(to_day)
        if to_time and not re.match(r'([01]\d|2[0-3]):[0-5]\d$', to_time):
            raise ValueError(f"time {to_time}: HH:MM (ET)")
    if action == 'actual' and not isinstance(actual, (int, float)):
        raise ValueError("--actual needs a number")
    if not kind:
        kind = 'earnings' if symbol else 'central_bank' if re.search(r'fomc|fed\b|federal reserve', name.lower()) \
            else 'macro_release'
    return {'at': now.strftime('%Y-%m-%dT%H:%M:%SZ'), 'name': name, 'day': day, 'kind': kind,
            'symbol': symbol.upper(), 'action': action, 'to_day': to_day, 'to_time': to_time, 'actual': actual,
            'note': note}


def load_manual(out: str) -> list:
    got = []
    try:
        with open(manual_path(out), encoding='utf-8') as h:
            for line in h:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if isinstance(r, dict) and r.get('action') in MANUAL_ACTIONS and r.get('day'):
                    got.append(r)
    except OSError:
        pass
    return got


def append_manual(out: str, req: dict) -> None:
    os.makedirs(os.path.dirname(manual_path(out)), exist_ok=True)
    with open(manual_path(out), 'a', encoding='utf-8') as h:
        h.write(json.dumps(req, sort_keys=True, separators=(',', ':')) + '\n')


def _manual_target(state: dict, req: dict, day: str) -> str:
    """The id of the entry a request names on day: an entry of that day whose name / symbol / event matches
    (case aside), else the id the name gives."""
    want = req['symbol'] or req['name']
    canon = canonical_release(want).lower()
    for eid, e in state.items():
        if e.get('day') != day or e.get('kind') != req['kind']:
            continue
        if req['symbol'] and e.get('symbol') == req['symbol']:
            return eid
        if not req['symbol'] and canon in (e.get('name', '').lower(), (e.get('event') or '').lower()):
            return eid
    return entry_id({'day': day, 'kind': req['kind'], 'name': req['name'], 'symbol': req['symbol']})


def _set_manual(e: dict, field: str, value, stamp: str) -> None:
    src = e.get(f'{field}_source') or (e['sources'][0] if e.get('sources') else '')
    if field != 'status' and e.get(field) not in (None, '') and e.get(field) != value:
        add_revision(e, {'at': stamp, 'field': field, 'old': e.get(field), 'old_source': src, 'new': value,
                         'new_source': 'manual'})
    elif field == 'status' and e.get('status') != value:
        add_revision(e, {'at': stamp, 'field': 'status', 'old': e.get('status'), 'old_source': 'calendar',
                         'new': value, 'new_source': 'manual'})
    e[field] = value
    if field == 'actual':
        e['actual_source'] = 'manual'
    e['manual'] = dict(e.get('manual') or {}, **{field: value})
    if 'manual' not in e['sources']:
        e['sources'] = e['sources'] + ['manual']


def apply_manual(states: dict, reqs: list, now: datetime.datetime) -> set:
    """Folds the requests (in order) into states {day: {id: entry}}; returns the days touched."""
    touched = set()
    for req in reqs:
        stamp = req.get('at') or now.strftime('%Y-%m-%dT%H:%M:%SZ')
        state = states.setdefault(req['day'], {})
        eid = _manual_target(state, req, req['day'])
        e = state.get(eid)
        if e is None:
            if req['action'] == 'clear':
                continue
            e = new_entry({'kind': req['kind'], 'name': req['name'], 'symbol': req['symbol'], 'day': req['day'],
                           'source': 'manual', 'importance': importance_of(req['name'])}, now)
            e['id'] = eid
        e = dict(e)
        if req['action'] == 'clear':
            e.pop('manual', None)
            e.pop('moved_to', None)
            e['status'] = 'scheduled'
        elif req['action'] in ('postponed', 'cancelled'):
            _set_manual(e, 'status', req['action'], stamp)
        elif req['action'] == 'actual':
            _set_manual(e, 'actual', float(req['actual']), stamp)
        elif req['action'] == 'moved':
            to = f"{req['to_day']} {req['to_time']}".strip()
            _set_manual(e, 'status', 'postponed', stamp)
            e['moved_to'] = to
            e['manual']['moved_to'] = to
            nstate = states.setdefault(req['to_day'], {})
            nid = _manual_target(nstate, dict(req, day=req['to_day']), req['to_day'])
            n = dict(nstate.get(nid) or dict(e, day=req['to_day'], id=nid, revisions=list(e['revisions']),
                                             status='scheduled', manual={}, actual=None, surprise=None,
                                             surprise_basis='', cross_checked=''))
            n.pop('moved_to', None)
            if 'manual' not in n['sources']:
                n['sources'] = n['sources'] + ['manual']
            add_revision(n, {'at': stamp, 'field': 'day', 'old': req['day'], 'old_source': e['sources'][0],
                             'new': req['to_day'], 'new_source': 'manual'})
            n['manual'] = dict(n.get('manual') or {}, day=req['to_day'])
            if req['to_time']:
                if n.get('time_et') and n['time_et'] != req['to_time']:
                    add_revision(n, {'at': stamp, 'field': 'time_et', 'old': n['time_et'],
                                     'old_source': n['sources'][0], 'new': req['to_time'], 'new_source': 'manual'})
                n['time_et'], n['time_firm'] = req['to_time'], 'confirmed'
                n['manual']['time_et'] = req['to_time']
            n['time'] = utc_time(n['day'], n['time_et'])
            n['updated'] = stamp
            nstate[nid] = n
            touched.add(req['to_day'])
        e['updated'] = stamp
        state[eid] = e
        touched.add(req['day'])
    return touched


def importance_of(name: str) -> str:
    from .sources import importance
    return importance(canonical_release(name))


def update(store: CalendarStore, raws: list, now: datetime.datetime, fred_on: bool, actuals=None,
           manual=None) -> dict:
    """Folds every source's raw entries into the store (one file per scheduled day); actuals(e) -> (actual, prior,
    typical move, series) for a past macro entry. Returns {day: lines written}."""
    by_day = {}
    for r in raws:
        by_day.setdefault(r['day'], []).append(r)
    manual = manual or []
    for q in manual:                                   # the days a manual request names (and moves to)
        by_day.setdefault(q['day'], [])
        if q.get('to_day'):
            by_day.setdefault(q['to_day'], [])
    states = {}
    for day, rs in sorted(by_day.items()):
        state = dict(store.load(day))
        for r in rs:
            e = new_entry(r, now)
            state[e['id']] = merge(state[e['id']], r, now) if e['id'] in state else e
        states[day] = state
    apply_manual(states, manual, now)                  # a manual value always wins: after every source
    written = {}
    stamp = now.strftime('%Y-%m-%dT%H:%M:%SZ')
    for day, state in sorted(states.items()):
        for eid, e in list(state.items()):
            # FRED's actual (its first vintage) for a past release: fills it, or cross-checks another source's actual
            # (a mismatch is a revision with both sources); asked until it has one (actual_source fred:... after)
            fed = e['kind'] == 'central_bank' and is_fomc_decision(e['name'])
            due = actuals and (e['kind'] == 'macro_release' or fed) and not e.get('indicator') and \
                not e.get('cross_checked') and e.get('time') and \
                _utc(e['time']) + FRED_LAG <= now < _utc(e['time']) + FRED_GIVE_UP and \
                not (e.get('fred_asked') and now - _utc(e['fred_asked']) < FRED_RETRY)
            if due:
                try:
                    a, p, t, series = actuals(e)
                except Exception as error:          # HttpError (429, 5xx, no answer), ValueError (bad JSON), ...
                    # the message names the host only and has every key redacted (httpget.HttpError)
                    log.warning("FRED for %s on %s: %s (asked again on the next run)", e['name'], e['day'],
                                str(error)[:200])
                    a = None
                    series = ''
                else:
                    if a is None:
                        state[eid] = dict(e, fred_asked=stamp)       # no data yet: again after FRED_RETRY
                if a is not None:
                    state[eid] = merge(e, {'actual': a, 'prior': p, 'typical_move': t, 'source': 'fred',
                                           'actual_source': 'fred:' + series, 'prior_source': 'fred:' + series}, now)
                    if state[eid].get('actual') == a:
                        state[eid]['actual_source'] = 'fred:' + series
                    state[eid]['cross_checked'] = 'fred:' + series     # asked once: agreed, or a revision
            state[eid] = finish(state[eid], now, fred_on)
        n = store.write(day, list(state.values()))
        if n:
            written[day] = n
    return written
