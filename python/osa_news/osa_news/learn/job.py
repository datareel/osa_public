# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
One trading day of the runner-learning job (see __init__.py for the record types). Learn(...).run_day(day) reads
the day's news / hot events / SIP lists / ledgers and bars, and appends the day's records to
<out>/runners/<day>.jsonl and its phrase items to <out>/phrases/items/<day>.jsonl.
"""

from __future__ import annotations

import datetime
import json
import logging
import os
import re
import time

from . import DEFAULT_SETTINGS
from . import calendar as cal
from . import measure as M
from . import sources as S
from ..items import iso, parse_iso
from ..rating import HOT, SCORE

log = logging.getLogger('osa_news.learn')

UP_HOT = ('explode', 'up_lot')
MISS_REASONS = ('no_news', 'not_subject', 'wrong_rating', 'low_conf', 'filtered_price', 'filtered_volume', 'late',
                'gate_block', 'no_slot', 'other')
NO_SLOT = re.compile(r'positions already open|exposure would pass|settled cash|position limit', re.I)
OPINION = re.compile(r'motley fool|\bfool\.com|takeaways|is it time to buy|should you buy|(?:buy|sell) (?:now|before)'
                     r'|stocks? to (?:buy|watch)|\bvs\.? |better buy|\?$|here\'s why|what to know|why .* (?:stock|shares)'
                     r'|zacks|seeking alpha|analyst (?:says|thinks)', re.I)
ALL_CASH = re.compile(r'all-cash|per share in cash|definitive (?:merger )?agreement|to be acquired|merger agreement'
                      r'|agrees? to (?:acquire|be acquired)|tender offer', re.I)
OFFERING = re.compile(r'offering|registered direct|private placement|at-the-market|\b424b|\bs-1\b|\bs-3\b|dilut', re.I)
QUOTE_PAGE = re.compile(r'\b[A-Z]{1,6}\d{6}[CP]\d{8}\b|stock price, news, quote|options chain', re.I)
RSPLIT = re.compile(r'reverse (?:stock )?split', re.I)


def out_dir(arg=None, data=None) -> str:
    return arg or os.environ.get('OSA_LEARN_OUT') or os.path.join(data or os.path.expanduser('~/osa_data'), 'learn')


def append_records(path: str, records: list) -> int:
    """Appends the records whose 'key' the file does not have yet; returns how many. A day file written before the
    requeue stage joined the key (its live_requeued records keyed without :night / :open) takes no stage-keyed
    record of the same entry, so re-learning an old day adds nothing."""
    have = set()
    try:
        with open(path, encoding='utf-8') as handle:
            for line in handle:
                try:
                    have.add(json.loads(line).get('key'))
                except ValueError:
                    continue
    except OSError:
        pass
    def old_key(k):                     # a stage key's form before e733530 (a file written then has that key)
        if k and k.startswith(('action:hot:live_requeued:', 'false_alarm:live_requeued:')) and \
                k.endswith((':night', ':open')):
            return k.rsplit(':', 1)[0]
        return None
    new = [r for r in records if r.get('key') not in have and old_key(r.get('key')) not in have]
    if new:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'a', encoding='utf-8') as handle:
            for r in new:
                handle.write(json.dumps(r, sort_keys=True, default=str) + '\n')
    return len(new)


def _epoch(text):
    """An ISO time as epoch seconds, None when it isn't one."""
    try:
        return datetime.datetime.fromisoformat(str(text).replace('Z', '+00:00')).timestamp()
    except (TypeError, ValueError):
        return None


def _t(epoch) -> str | None:
    return iso(datetime.datetime.fromtimestamp(epoch, datetime.timezone.utc)) if epoch else None


def _et_hm(epoch) -> str | None:
    return cal.et(datetime.datetime.fromtimestamp(epoch, datetime.timezone.utc)).strftime('%H:%M') if epoch else None


def subjects_of(item: dict) -> list:
    subs = item.get('subjects')
    return list(subs) if subs is not None else []


class Learn:
    def __init__(self, data: str, out: str, cache=None, settings=None, now=None, hot_settings=None):
        from ..facts import Facts
        from ..hot import HotList, load_settings
        self.data, self.out = data, out
        self.settings = dict(DEFAULT_SETTINGS, **(settings or {}))
        self.hol = cal.holidays(data)
        self.cache = cache
        self.now = now or time.time()
        self.facts_obj = Facts(data)
        self.facts = self.facts_obj.all()
        self.hot_settings = hot_settings or load_settings(data)
        self.hot = HotList(data, settings=self.hot_settings, facts=self.facts_obj)
        self.sip = S.SipLists(data)
        self.live_hot = [e for e in S.hot_events(data) if e.get('event') in ('hot', 'requeued')]
        self._items = None
        self._item_range = None

    # -- inputs -------------------------------------------------------------------------------------------------
    def items(self, first: str, last: str) -> list:
        if self._item_range is None or first < self._item_range[0] or last > self._item_range[1]:
            lo = (datetime.date.fromisoformat(first) - datetime.timedelta(days=5)).isoformat()
            hi = (datetime.date.fromisoformat(last) + datetime.timedelta(days=2)).isoformat()
            self._items = S.load_news(self.data, lo, hi)
            self._item_range = (lo, hi)
        return self._items

    def complete(self, day: str) -> bool:
        """A day's bars are final (cached for good) once its after-hours ended (20:00 ET + 30 min)."""
        return cal.epoch(day, cal.T_END) + 1800 <= self.now

    def ensure(self, tf, symbols, days) -> None:
        days = [d for d in days if self.complete(d)]
        if symbols and days:
            self.cache.ensure(tf, symbols, days)
        self.cache.flush()

    def fact(self, sym: str) -> dict:
        return self.facts.get(sym, {})

    def daily(self, sym: str, day: str):
        b = self.cache.get('1Day', sym, day)
        return b[-1] if b else None

    def factor(self, sym: str, day: str):
        """split-adjusted / raw close of day (1.0 when unknown)."""
        a, r = self.cache.get('1DayAdj', sym, day), self.cache.get('1Day', sym, day)
        if a and r and r[-1][4]:
            return a[-1][4] / r[-1][4]
        return 1.0

    def close_in(self, sym: str, day: str, terms: str):
        """day's raw close in the share terms of the day `terms` (a split between them is taken out)."""
        b = self.daily(sym, day)
        if not b:
            return None
        f = self.factor(sym, day) / self.factor(sym, terms)
        return b[4] * (f if abs(f - 1) > 0.02 else 1.0)

    # -- simulated + live hot flags -----------------------------------------------------------------------------
    def flags(self, items: list, t0: int, t1: int) -> tuple:
        """([flag], {(item id, symbol): why not}) for items published in [t0, t1): the simulated hot list (the item
        seen sim_lag_sec after it was published, hot.py's rules with today's facts / calibration) and the live hot
        list events."""
        out, why = [], {}
        lag = self.settings['sim_lag_sec']
        for it in items:
            pub = int(it['ts'].timestamp())
            if not t0 <= pub < t1:
                continue
            seen = it['ts'] + datetime.timedelta(seconds=lag)
            sim = dict(it, fetched=iso(seen))
            for sym in it.get('symbols') or []:
                entry, reason = self.hot.qualify(sim, sym, seen)
                if entry:
                    out.append({'symbol': sym, 't': int(seen.timestamp()), 'rating': it.get('rating'),
                                'rule': it.get('rating_rule'), 'conf': it.get('rating_conf'), 'source': 'sim',
                                'item': it['id'], 'published': pub, 'title': it.get('title', '')[:160]})
                else:
                    why[(it['id'], sym)] = reason
        for e in self.live_hot:
            ts = parse_iso(e.get('fresh_at') if e.get('event') == 'requeued' else e.get('seen'))
            if ts is None or not t0 <= ts.timestamp() < t1:
                continue
            out.append({'symbol': e.get('symbol'), 't': int(ts.timestamp()), 'rating': e.get('rating_after') or e.get('rating'),
                        'rule': e.get('rule'), 'conf': None, 'source': 'live_' + e['event'], 'stage': e.get('stage'),
                        'item': (e.get('key') or ':').split(':')[0], 'published': int(parse_iso(e.get('published')).timestamp())
                        if parse_iso(e.get('published')) else None, 'title': ''})
        for f in out:
            sd, ss = cal.session_of(datetime.datetime.fromtimestamp(f['t'], datetime.timezone.utc), self.hol)
            f['queued'] = ss == cal.CLOSED
        return out, why

    # -- one day ------------------------------------------------------------------------------------------------
    def run_day(self, day: str, write: bool = True) -> dict:
        st = self.settings
        if not cal.is_trading_day(day, self.hol):
            return {'day': day, 'skipped': 'not a trading day'}
        if not self.complete(day):
            return {'day': day, 'skipped': 'the day is not over yet'}
        prev = cal.prev_trading_days(day, 1, self.hol)[0]
        nxt = cal.next_trading_day(day, self.hol)
        b = cal.bounds(day)
        t_lo, t_hi = cal.epoch(prev, cal.T_END), b['end']
        items = [i for i in self.items(prev, day) if t_lo - 86400 <= i['ts'].timestamp() < t_hi]
        win = [i for i in items if t_lo <= i['ts'].timestamp() < t_hi]
        sess_items, closed_items = [], []
        for it in win:
            d, s = cal.session_of(it['ts'], self.hol)
            if s == cal.CLOSED:
                closed_items.append(it)
            elif d == day:
                it['_session'] = s
                sess_items.append(it)
        news_syms = {s for it in win for s in subjects_of(it)}
        sess_syms = {s for it in sess_items for s in subjects_of(it)}
        flags, why = self.flags(items, t_lo - 86400, t_hi)
        flags = [f for f in flags if f['t'] >= t_lo - 4 * 3600]
        flag_syms = {f['symbol'] for f in flags}
        ledger = S.ledgers(self.data, day)
        universe = sorted(news_syms | self.sip.tickers(day) | flag_syms | set(ledger))
        universe = [s for s in universe if re.fullmatch(r'[A-Z][A-Z.]{0,5}', s)]
        self.ensure('1Day', universe, [prev, day, nxt])
        self.ensure('1DayAdj', universe, [prev, day, nxt])
        self.ensure('30Min', universe, [prev, day])
        # runner candidates from the 30 minute bars
        cands = set()
        for s in universe:
            db = self.daily(s, day)
            pc = self.close_in(s, prev, day)
            bars = self.cache.get('30Min', s, day)
            if not bars or not pc:
                continue
            pre = M.window(bars, b['pre'], b['open'])
            reg = M.window(bars, b['open'], b['close'])
            post = M.window(bars, b['close'], b['end'])
            if pre and (max(x[2] for x in pre) >= pc * 1.15 or min(x[3] for x in pre) <= pc * 0.85):
                cands.add(s)
            if reg and (max(x[2] for x in reg) >= reg[0][1] * 1.15 or min(x[3] for x in reg) <= reg[0][1] * 0.85):
                cands.add(s)
            cl = db[4] if db else (reg[-1][4] if reg else None)
            if post and cl and (max(x[2] for x in post) >= cl * 1.10 or min(x[3] for x in post) <= cl * 0.90):
                cands.add(s)
        minute_syms = sorted((cands | sess_syms | flag_syms) & set(universe))
        base_days = cal.prev_trading_days(day, st['baseline_days'], self.hol)
        self.ensure('30Min', minute_syms, base_days)
        self.ensure('1Min', minute_syms, [day])
        profs = {}

        def prof(s):
            if s not in profs:
                profs[s] = M.profile([(d, self.cache.get('30Min', s, d)) for d in base_days])
            return profs[s]

        recs = []
        # runners and dumps
        moves = {}
        for s in minute_syms:
            pc, db = self.close_in(s, prev, day), self.daily(s, day)
            bars = self.cache.get('1Min', s, day)
            if not bars or not pc:
                continue
            for m in M.sessions(day, bars, pc, db[4] if db else None, st):
                m['symbol'] = s
                moves.setdefault(s, []).append(m)
        flags_by = {}
        for f in flags:
            flags_by.setdefault(f['symbol'], []).append(f)
        for s, ms in moves.items():
            for m in ms:
                recs.extend(self._runner(day, prev, b, s, m, items, flags_by.get(s, []), why, ledger.get(s, []), prof))
        # volume surges (news or not) per minute symbol and session
        for s in minute_syms:
            recs.extend(self._surges(day, b, s, moves.get(s, []), prof, s in news_syms))
        # news items in session
        for it in sess_items:
            for s in subjects_of(it):
                r = self._news(day, nxt, b, it, s, moves.get(s, []), prof)
                if r:
                    recs.append(r)
        # flags: actions and false alarms
        for f in flags:
            if f['t'] < t_lo or f['t'] >= t_hi:
                continue
            recs.extend(self._flag(day, b, f, moves.get(f['symbol'], [])))
        # the instant checks with a recorded bars source (news 24x7 / the Alpaca month): primary vs the Yahoo shadow
        recs.extend(self._checks(day, t_lo, t_hi, moves))
        # SIP list actions for the runner and flag symbols, ledger summaries
        for s in sorted(set(moves) | flag_syms):
            for kind in ('top10_pre', 'top10_regular', 'top10_post', 'top10', 'candidates'):
                fl = self.sip.first_listing(day, s, kinds=(kind,))
                if fl:
                    recs.append({'type': 'action', 'kind': 'sip_list', 'day': day, 'symbol': s, 'list': kind,
                                 'time': _t(fl[0]), 'time_et': _et_hm(fl[0]), 'rank': fl[2],
                                 'key': f"action:sip:{s}:{kind}"})
        for s, evs in sorted(ledger.items()):
            recs.append(self._ledger(day, s, evs))
        # closed-market items whose next session is this day
        for it in closed_items:
            for s in subjects_of(it):
                r = self._closed(day, prev, b, it, s, moves.get(s, []), closed_items)
                if r:
                    recs.append(r)
        for r in recs:
            r.setdefault('day', day)
        phrase_recs = self._phrase_items(day, recs, sess_items, closed_items)
        n = n2 = 0
        if write:
            n = append_records(os.path.join(self.out, 'runners', f"{day}.jsonl"), recs)
            n2 = append_records(os.path.join(self.out, 'phrases', 'items', f"{day}.jsonl"), phrase_recs)
        counts = {}
        for r in recs:
            counts[r['type']] = counts.get(r['type'], 0) + 1
        return {'day': day, 'records': len(recs), 'new': n, 'phrase_items': len(phrase_recs), 'new_phrase_items': n2,
                'counts': counts, 'universe': len(universe), 'minute_symbols': len(minute_syms), 'records_list': recs,
                'phrase_list': phrase_recs}

    # -- record builders ----------------------------------------------------------------------------------------
    def _checks(self, day, t_lo, t_hi, moves) -> list:
        """'check' records: each 'checked' events.jsonl line of the day that carries a bars source (check.py since
        news-options): the primary source's and the Yahoo shadow's 5 minute volume after the news, their lags, the
        options note, and whether the stock ran (up 5 %) within 2 hours after the check (lead time to its +5 %)."""
        out = []
        for e in S.hot_events(self.data):
            if e.get('event') != 'checked' or 'source' not in e:
                continue
            t = _epoch(e.get('checked'))
            if t is None or not (t_lo <= t < t_hi):
                continue
            s = e.get('symbol')
            ran = [m for m in moves.get(s, []) if m.get('dir') == 'up' and m.get('first5')
                   and t <= m['first5'] <= t + 7200]
            va = lambda d: ((d or {}).get('5') or {}).get('ratio')
            sh = e.get('shadow') or {}
            out.append({'type': 'check', 'key': f"check:{e.get('key')}:{e.get('checked')}", 'day': day, 'symbol': s,
                        'time': e.get('checked'), 'provisional': e.get('provisional'), 'source': e.get('source'),
                        'lag_sec': e.get('lag_sec'), 'va5': va(e.get('volume_after')),
                        'shadow_lag_sec': sh.get('lag_sec'), 'shadow_va5': va(sh.get('volume_after')),
                        'options': e.get('options'), 'ran': bool(ran),
                        'lead_min': round((ran[0]['first5'] - t) / 60, 1) if ran else None})
        return out

    def _runner(self, day, prev, b, s, m, items, flags, why, ledger, prof) -> list:
        sess, up = m['session'], m['dir'] == 'up'
        f5 = m['first5']
        start = {'pre': b['pre'], 'regular': b['open'], 'post': b['close']}[sess]
        f = self.fact(s)
        base = {'day': day, 'symbol': s, 'session': sess, 'ref': m['ref'], 'price_bucket': cal.price_bucket(m['ref']),
                'float_shares': f.get('float_shares'), 'short_float': f.get('short_float'),
                'market_cap': f.get('market_cap'), 'avg_volume': f.get('avg_volume')}
        rec = dict(base, type='runner' if up else 'dump', label=f"{sess}_{'runner' if up else 'dump'}",
                   first5=_t(f5), first5_et=_et_hm(f5), first10=_t(m['first10']), first10_et=_et_hm(m['first10']),
                   peak=_t(m['peak_t']), peak_et=_et_hm(m['peak_t']), peak_pct=m['peak_pct'],
                   extreme_pct=m['extreme_pct'], dollars=m['dollars'], volume=m['volume'],
                   key=f"{'runner' if up else 'dump'}:{s}:{sess}")
        if not up:
            return [rec]
        bars = self.cache.get('1Min', s, day)
        out = []
        lookback = cal.epoch(prev, cal.T_CLOSE)
        mine = [i for i in items if s in (i.get('symbols') or []) and lookback <= i['ts'].timestamp()]
        before = [i for i in mine if i['ts'].timestamp() <= f5]
        subj_before = [i for i in before if s in subjects_of(i)]
        # what we knew 60 / 30 / 15 minutes before the first +5 %
        for off in (60, 30, 15):
            t = f5 - off * 60
            news = [i for i in subj_before if i['ts'].timestamp() <= t]
            last = news[-1] if news else None
            bld = M.building(bars, prof(s), day, t, start) if t > start else {'cum_ratio': None, 'accel_15': None, 'vol_15': 0}
            listed = self.sip.first_listing(day, s, before=t)
            active = [g for g in flags if g['rating'] in UP_HOT and g['t'] <= t and self._fresh(g, t, b)]
            rec[f'm{off}_news'] = bool(last)
            rec[f'm{off}_news_rating'] = last.get('rating') if last else None
            rec[f'm{off}_hot'] = bool(active)
            rec[f'm{off}_listed'] = bool(listed)
            rec[f'm{off}_cum_ratio'] = bld['cum_ratio']
            rec[f'm{off}_accel'] = bld['accel_15']
        for i in subj_before:
            pub = int(i['ts'].timestamp())
            out.append(dict(base, type='signal', key=f"signal:{s}:{sess}:{i['id']}", runner_key=rec['key'],
                            item=i['id'], title=i.get('title', '')[:200], rating=i.get('rating'),
                            rule=i.get('rating_rule'), conf=i.get('rating_conf'),
                            conf_cal=self.hot._cal.get(i.get('rating_rule')) if self.hot._cal else None,
                            source=i.get('api'), sources=i.get('apis'), publisher=i.get('publisher'),
                            published=_t(pub), fetched=i.get('fetched'), minutes_before_first5=round((f5 - pub) / 60, 1),
                            hot_why_not=why.get((i['id'], s), '')))
        # caught?
        cand = []
        for g in flags:
            if g['rating'] in UP_HOT and g['t'] <= f5 and self._fresh(g, f5, b):
                cand.append((g['t'], 'hot_' + g['source'], g))
        listed = self.sip.first_listing(day, s, before=f5)
        if listed:
            cand.append((listed[0], 'sip_' + listed[1], None))
        cand.sort(key=lambda c: c[0])
        if cand:
            t, how, g = cand[0]
            rec.update(caught=True, caught_by=how, caught_at=_t(t), lead_min=round((f5 - max(t, b['pre'])) / 60, 1),
                       caught_by_all=sorted({c[1] for c in cand}))
        else:
            rec.update(caught=False, caught_by=None, lead_min=None)
        hot_lead = [c for c in cand if c[1].startswith('hot')]
        rec['hot_lead_min'] = round((f5 - max(hot_lead[0][0], b['pre'])) / 60, 1) if hot_lead else None
        rec['sip_lead_min'] = round((f5 - listed[0]) / 60, 1) if listed else None
        buys = [e for e in ledger if e['event'] == 'status' and (e.get('client_order_id') or '')[-2:-1] == 'b']
        refused = [e.get('reason', '') for e in ledger if e['event'] == 'refused']
        rec['ledger_status'] = ('filled' if buys else 'no_slot' if any(NO_SLOT.search(x) for x in refused)
                                else 'gate_block' if refused else 'placed_unfilled'
                                if any(e['event'] == 'placed' for e in ledger) else 'none')
        rec['ledger_first_fill_et'] = _et_hm(min(e['epoch'] for e in buys)) if buys else None
        rec['news_count'] = len(subj_before)
        rec['mention_count'] = len(before) - len(subj_before)
        rec['news_rules'] = sorted({i.get('rating_rule') for i in subj_before})
        rec['news_ratings'] = sorted({i.get('rating') for i in subj_before})
        out.insert(0, rec)
        if not rec['caught']:
            reason, detail = self._miss_reason(s, f5, mine, before, subj_before, flags, why)
            out.append(dict(base, type='miss', stage='detect', key=f"miss:{s}:{sess}", runner_key=rec['key'],
                            reason=reason, detail=detail, first5=rec['first5'], peak_pct=m['peak_pct']))
        else:
            fills = [e for e in ledger if e['event'] == 'status' and (e.get('client_order_id') or '')[-2:-1] == 'b'
                     and e['epoch'] >= f5 - 14400]
            refused = [e for e in ledger if e['event'] == 'refused']
            if not fills and refused:
                why_r = refused[0].get('reason', '')
                out.append(dict(base, type='miss', stage='trade', key=f"miss_trade:{s}:{sess}", runner_key=rec['key'],
                                reason='no_slot' if NO_SLOT.search(why_r) else 'gate_block', detail=why_r[:160],
                                first5=rec['first5'], peak_pct=m['peak_pct']))
        return out

    def _surges(self, day, b, s, moves, prof, has_news=False) -> list:
        bars = self.cache.get('1Min', s, day)
        pc, db = self.close_in(s, cal.prev_trading_days(day, 1, self.hol)[0], day), self.daily(s, day)
        if not bars or not pc:
            return []
        reg = M.window(bars, b['open'], b['close'])
        refs = {'pre': (pc, b['pre'], b['open']), 'regular': (reg[0][1] if reg else None, b['open'], b['close']),
                'post': (db[4] if db else (reg[-1][4] if reg else None), b['close'], b['end'])}
        out = []
        for sess, (ref, t0, t1) in refs.items():
            if not ref:
                continue
            sv = M.surges(bars, prof(s), day, t0, t1, ref, floor_usd_min=self.settings['baseline_floor_usd_min'])
            run = [m for m in moves if m['session'] == sess and m['dir'] == 'up']
            r = {'type': 'surge', 'key': f"surge:{s}:{sess}", 'symbol': s, 'session': sess, 'ref': ref,
                 'price_bucket': cal.price_bucket(ref), 'runner': int(bool(run)),
                 'first5': _t(run[0]['first5']) if run else None,
                 'float_shares': self.fact(s).get('float_shares'), 'short_float': self.fact(s).get('short_float'),
                 'has_news': int(bool(has_news))}
            for k, (t, up) in sv.items():
                r[f's{k}_et'] = _et_hm(t)
                r[f's{k}_up'] = up
                r[f's{k}_lead'] = round((run[0]['first5'] - t) / 60, 1) if run else None
            out.append(r)
        return out

    def _fresh(self, g: dict, t: int, b: dict) -> bool:
        """A flag still counts at t: within the hot list's max_age_min, or queued (seen while closed) and t before
        the regular session's close (requeued fresh at 4:00)."""
        if g['queued'] and t <= b['close']:
            return True
        return t - g['t'] <= self.hot_settings.get('max_age_min', 240) * 60

    def _miss_reason(self, s, f5, mine, before, subj_before, flags, why) -> tuple:
        later = [g for g in flags if g['rating'] in UP_HOT and f5 < g['t'] <= f5 + 3600]
        if not before:
            if later or [i for i in mine if i['ts'].timestamp() > f5 and s in subjects_of(i)]:
                return 'late', 'first news after the first +5 %'
            return 'no_news', ''
        if not subj_before:
            return 'not_subject', f"{len(before)} items only mention it"
        up = [i for i in subj_before if i.get('rating') in UP_HOT]
        if not up:
            if later:
                return 'late', 'flagged only after the first +5 %'
            return 'wrong_rating', ','.join(sorted({f"{i.get('rating')}/{i.get('rating_rule')}" for i in subj_before}))[:200]
        reasons = [why.get((i['id'], s), '') for i in up]
        for code, pat in (('low_conf', 'confidence'), ('filtered_price', 'price'), ('filtered_volume', 'average volume')):
            hit = [r for r in reasons if r.startswith(pat)]
            if hit:
                return code, hit[0]
        if later:
            return 'late', 'flagged only after the first +5 %'
        return 'other', '; '.join(sorted(set(r for r in reasons if r)))[:200] or 'flag expired (older than max_age_min)'

    def _news(self, day, nxt, b, it, s, moves, prof) -> dict | None:
        bars = self.cache.get('1Min', s, day)
        pc = self.close_in(s, cal.prev_trading_days(day, 1, self.hol)[0], day)
        if not bars:
            return None
        t = int(it['ts'].timestamp())
        price = M.last_close(bars, t - t % 60) or pc
        rec = {'type': 'news', 'key': f"news:{it['id']}:{s}", 'symbol': s, 'item': it['id'], 'session': it['_session'],
               'published': _t(t), 'published_et': _et_hm(t), 'fetched': it.get('fetched'), 'rating': it.get('rating'),
               'rule': it.get('rating_rule'), 'conf': it.get('rating_conf'),
               'conf_cal': (self.hot._cal or {}).get(it.get('rating_rule')), 'source': it.get('api'),
               'n_sources': len(it.get('apis') or []), 'publisher': it.get('publisher'), 'title': it.get('title', '')[:200],
               'price_bucket': cal.price_bucket(price), 'float_shares': self.fact(s).get('float_shares'),
               'short_float': self.fact(s).get('short_float'), 'kind': it.get('kind')}
        rec.update(M.news_volume(bars, prof(s), day, t, price, self.settings))
        ft = it.get('fetched_ts')
        if ft and ft.timestamp() - t <= 6 * 3600 and cal.session_of(ft, self.hol)[0] == day:
            fv = M.news_volume(bars, prof(s), day, int(ft.timestamp()), None, self.settings)
            rec.update({f'f_{k}': v for k, v in fv.items() if k.startswith(('rvol_', 'rpre_', 'ret_'))})
            rec['fetch_lag_min'] = round((ft.timestamp() - t) / 60, 1)
        else:
            rec['fetch_lag_min'] = round((ft.timestamp() - t) / 60, 1) if ft else None
            rec['fetched_note'] = 'backfilled (fetched after the session)'
        win = self.settings['label_window_min'] * 60
        lab, running, lead = 0, 0, None
        for m in moves:
            if m['dir'] != 'up':
                continue
            if t < m['first5'] <= t + win:
                lab, lead = 1, round((m['first5'] - t) / 60, 1)
                rec['runner_session'] = m['session']
            elif m['first5'] <= t <= m['peak_t']:
                running = 1
        rec['runner'] = lab
        later = [m for m in moves if m['dir'] == 'up' and m['first5'] > t]
        rec['runner_day'] = int(bool(later))         # any runner after it that day (any lead)
        rec['runner_day_lead_min'] = round((min(m['first5'] for m in later) - t) / 60, 1) if later else None
        rec['already_running'] = running
        rec['lead_to_first5_min'] = lead
        rec['dump'] = int(any(m['dir'] == 'down' and t < m['first5'] <= t + win for m in moves))
        end = b['end'] if it['_session'] == 'post' else b['close']
        rec.update({'path_' + k: v for k, v in M.path_after(bars, t, price, end).items()})
        return rec

    def _flag(self, day, b, f, moves) -> list:
        s, t = f['symbol'], f['t']
        teff = max(t, b['pre'])
        up = f['rating'] in UP_HOT
        win = self.settings['label_window_min'] * 60
        t_last = max(teff + win, b['open'] + win) if f['queued'] else teff + win     # a queued item has the pre-market
        ran = [m for m in moves if m['dir'] == ('up' if up else 'down') and teff - 60 <= m['first5'] <= t_last]
        # a requeued entry is requeued once per stage (the night refresh, then the 4:00 open): one key each, else the
        # two records of one entry share a key (98 such keys 11/02-11/05)
        stage = f":{f['stage']}" if f.get('stage') and f['source'] == 'live_requeued' else ''
        rec = {'type': 'action', 'kind': 'hot', 'symbol': s, 'time': _t(t), 'time_et': _et_hm(t), 'source': f['source'],
               'rating': f['rating'], 'rule': f['rule'], 'queued': f['queued'], 'item': f['item'],
               'title': f.get('title', ''), 'ran': bool(ran), 'key': f"action:hot:{f['source']}:{f['item']}:{s}{stage}"}
        if stage:
            rec['stage'] = f['stage']
        out = [rec]
        bars = self.cache.get('1Min', s, day)
        path = M.path_after(bars, teff, M.last_close(bars, teff), b['end']) if bars else {}
        rec['max_up_close'] = path.get('up_close')
        if up and not ran and day == cal.session_of(datetime.datetime.fromtimestamp(teff, datetime.timezone.utc), self.hol)[0]:
            out.append({'type': 'false_alarm', 'symbol': s, 'time': _t(t), 'source': f['source'], 'rating': f['rating'],
                        'rule': f['rule'], 'queued': f['queued'], 'title': f.get('title', ''),
                        'max_up_60': path.get('up_60'), 'max_up_close': path.get('up_close'),
                        'price_bucket': cal.price_bucket(M.last_close(bars, teff) if bars else None),
                        'key': f"false_alarm:{f['source']}:{f['item']}:{s}{stage}", **({'stage': f['stage']} if stage else {})})
        return out

    def _ledger(self, day, s, evs) -> dict:
        by = {}
        for e in evs:
            L = by.setdefault(e['ledger'], {'placed': 0, 'buy_qty': 0.0, 'buy_cost': 0.0, 'sell_qty': 0.0,
                                            'sell_value': 0.0, 'refused': [], 'first': e['epoch']})
            if e['event'] == 'placed':
                L['placed'] += 1
            elif e['event'] == 'refused':
                L['refused'].append(e.get('reason', '')[:100])
            elif e['event'] == 'status':
                q, p = float(e.get('filled_qty') or 0), float(e.get('filled_price') or 0)
                side = 'buy' if (e.get('client_order_id') or '')[-2:-1] == 'b' else 'sell'
                if side == 'buy':
                    L['buy_qty'] += q
                    L['buy_cost'] += q * p
                else:
                    L['sell_qty'] += q
                    L['sell_value'] += q * p
        for L in by.values():
            q = min(L['buy_qty'], L['sell_qty'])
            L['pnl_est'] = round(q * (L['sell_value'] / L['sell_qty'] - L['buy_cost'] / L['buy_qty']), 2) if q else None
            L['refused'] = sorted(set(L['refused']))[:5]
            L['first'] = _et_hm(L['first'])
        return {'type': 'action', 'kind': 'ledger', 'symbol': s, 'ledgers': by, 'key': f"action:ledger:{s}"}

    def _closed(self, day, prev, b, it, s, moves, closed_items) -> dict | None:
        db = self.daily(s, day)
        pc = self.close_in(s, prev, day)
        if not pc:
            return None
        bars = self.cache.get('30Min', s, day)
        pre = M.window(bars, b['pre'], b['open'])
        reg = M.window(bars, b['open'], b['close'])
        t = int(it['ts'].timestamp())
        pd_bars = self.cache.get('30Min', s, prev)
        last = M.last_close(pd_bars, min(t, cal.epoch(prev, cal.T_END)) + 59) if t >= cal.epoch(prev, cal.T_CLOSE) else None
        if last:
            last = last * pc / (self.daily(s, prev)[4] or pc)        # in the day's share terms
        f = self.fact(s)
        pre_hi = max(x[2] for x in pre) if pre else None
        pre_lo = min(x[3] for x in pre) if pre else None
        pre_usd = M.dollars(pre) if pre else 0
        run1 = any(m['session'] == 'pre' and m['dir'] == 'up' for m in moves)
        dump1 = any(m['session'] == 'pre' and m['dir'] == 'down' for m in moves)
        op = reg[0][1] if reg else (db[1] if db else None)
        tt = cal.et(it['ts'])
        stories = sum(1 for j in closed_items if s in subjects_of(j))
        text = f"{it.get('title', '')} . {it.get('summary', '')}"
        rec = {'type': 'closed_item', 'key': f"closed:{it['id']}:{s}", 'symbol': s, 'item': it['id'],
               'published': _t(t), 'pub_weekday': tt.strftime('%a'), 'pub_hour_et': tt.hour,
               'pub_slot': 'weekend/holiday' if not cal.is_trading_day(tt.date().isoformat(), self.hol)
               else ('evening' if tt.hour >= 20 else 'overnight'),
               'rating': it.get('rating'), 'rule': it.get('rating_rule'), 'conf': it.get('rating_conf'),
               'conf_cal': (self.hot._cal or {}).get(it.get('rating_rule')), 'source': it.get('api'),
               'publisher': it.get('publisher'), 'n_sources': len(it.get('apis') or []), 'n_stories': stories,
               'title': it.get('title', '')[:200], 'prev_close': pc, 'price_bucket': cal.price_bucket(pc),
               'float_shares': f.get('float_shares'), 'short_float': f.get('short_float'),
               'market_cap': f.get('market_cap'),
               'prior_move_pct': round((last / pc - 1) * 100, 2) if last else None,
               'opinion': bool(OPINION.search(it.get('title', ''))), 'all_cash': bool(ALL_CASH.search(text)),
               'offering': bool(OFFERING.search(text)), 'reverse_split': bool(RSPLIT.search(text)),
               'quote_page': bool(QUOTE_PAGE.search(it.get('title', ''))),
               'pre_high_pct': round((pre_hi / pc - 1) * 100, 2) if pre_hi else None,
               'pre_low_pct': round((pre_lo / pc - 1) * 100, 2) if pre_lo else None, 'pre_dollars': round(pre_usd),
               'gap_pct': round((op / pc - 1) * 100, 2) if op else None,
               'close_pct': round((db[4] / pc - 1) * 100, 2) if db else None,
               'day_high_pct': round((db[2] / pc - 1) * 100, 2) if db else None,
               'day_low_pct': round((db[3] / pc - 1) * 100, 2) if db else None}
        rec['ran'] = int(run1 or bool(pre_hi and pre_hi >= pc * 1.2 and pre_usd >= self.settings['pre_min_dollars']))
        rec['moved'] = int(bool((pre_hi and pre_hi >= pc * 1.1) or (pre_lo and pre_lo <= pc * 0.9)))
        rec['dumped'] = int(dump1 or bool((pre_lo and pre_lo <= pc * 0.85) or (op and op <= pc * 0.85)))
        rec['traded_pre'] = int(bool(pre))
        return rec

    def _phrase_items(self, day, recs, sess_items, closed_items) -> list:
        from .phrases import item_phrases
        by_key = {r['key']: r for r in recs}
        out = []
        for it in sess_items + closed_items:
            ph = None
            for s in subjects_of(it):
                n = by_key.get(f"news:{it['id']}:{s}")
                c = by_key.get(f"closed:{it['id']}:{s}")
                if not n and not c:
                    continue
                if ph is None:
                    ph = item_phrases(it, self.facts_obj.company, symbols=it.get('symbols') or [])
                if n:
                    o = {'session': n['session'], 'r5': n.get('path_r5'), 'r15': n.get('path_r15'),
                         'r30': n.get('path_r30'), 'r60': n.get('path_r60'), 'up_60': n.get('path_up_60'),
                         'dn_60': n.get('path_dn_60'), 'up_close': n.get('path_up_close'),
                         'dn_close': n.get('path_dn_close'), 'lead5_min': n.get('path_lead5_min'),
                         'rvol_5': n.get('rvol_5'), 'runner': n['runner'], 'dump': n['dump'],
                         'price_bucket': n['price_bucket'],
                         'f_r5': n.get('f_ret_5'), 'f_rvol_5': n.get('f_rvol_5')}
                    dcl = self.daily(s, day)
                    if n['session'] == 'post':
                        dn = self.close_in(s, cal.next_trading_day(day, self.hol), day)
                        o['r_next_close'] = round((dn / n['price'] - 1) * 100, 2) if dn and n['price'] else None
                    else:
                        o['r_next_close'] = round((dcl[4] / n['price'] - 1) * 100, 2) if dcl and n['price'] else None
                else:
                    o = {'session': 'closed', 'r5': None, 'r15': None, 'r30': None, 'r60': None, 'up_60': None,
                         'dn_60': None, 'up_close': c['day_high_pct'] if c['pre_high_pct'] is None else
                         max(x for x in (c['day_high_pct'], c['pre_high_pct']) if x is not None),
                         'dn_close': c['day_low_pct'] if c['pre_low_pct'] is None else
                         min(x for x in (c['day_low_pct'], c['pre_low_pct']) if x is not None),
                         'lead5_min': None, 'rvol_5': None, 'runner': c['ran'], 'dump': c['dumped'],
                         'price_bucket': c['price_bucket'], 'r_next_close': c['close_pct']}
                up = int(bool(o['runner']) or (o['up_close'] is not None and o['up_close'] >= 10))
                down = int(bool(o['dump']) or (o['dn_close'] is not None and o['dn_close'] <= -10))
                out.append({'type': 'phrase_item', 'key': f"ph:{it['id']}:{s}", 'day': day, 'symbol': s,
                            'item': it['id'], 'published': iso(it['ts']), 'rating': it.get('rating'),
                            'rule': it.get('rating_rule'), 'title': it.get('title', '')[:200], 'phrases': ph,
                            'up': up, 'down': down, **o})
        return out

    def queue(self, day: str) -> list:
        """The closed-market items waiting for day's 4:00 open (published after the trading day before it closed
        its after-hours), as closed_item records without outcomes ('pending': True), for the run-probability rank."""
        prev = cal.prev_trading_days(day, 1, self.hol)[0]
        t_lo = cal.epoch(prev, cal.T_END)
        b = cal.bounds(day)
        items = [i for i in self.items(prev, day) if t_lo <= i['ts'].timestamp() < b['pre']]
        syms = sorted({s for i in items for s in subjects_of(i) if re.fullmatch(r'[A-Z][A-Z.]{0,5}', s)})
        self.ensure('1Day', syms, [prev])
        self.ensure('1DayAdj', syms, [prev])
        self.ensure('30Min', syms, [prev])
        out = []
        for it in items:
            for s in subjects_of(it):
                r = self._closed(day, prev, b, it, s, [], items)
                if r:
                    for k in ('ran', 'moved', 'dumped', 'traded_pre', 'pre_high_pct', 'pre_low_pct', 'pre_dollars',
                              'gap_pct', 'close_pct', 'day_high_pct', 'day_low_pct'):
                        r.pop(k, None)
                    r.update(pending=True, day=day)
                    out.append(r)
        return out
