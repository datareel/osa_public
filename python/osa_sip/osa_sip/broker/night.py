# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Overnight news trading (personal, 2026-10-31: the news plays "can happen anytime"): Webull's overnight session,
20:00-04:00 US Eastern on the nights from Sunday to Thursday (support_trading_session NIGHT: LIMIT orders, whole
shares, time in force DAY). Paper only: live refuses it (live_settings / live_rules turn news_overnight off), and
the virtual broker cannot simulate it (Yahoo has no overnight bars). Off unless news_overnight is set.

The trader manager runs `osa_trader.sh night --mode paper` (NightTrader.night_cycle) every 5 minutes through
the night, every minute while something is held or working, and on in the morning (session ALL, then CORE) until
the night's positions are sold. One night pass:

  sync       the night ledger (trading/<api>/<mode>/night/<evening YYYY-MM-DD>.jsonl, apart from the day
             ledgers, so the day's counts, limits and kill switch never see a night trade)
  prices     Webull quote snapshots, fresh only: a price whose trade is older than night_quote_max_age_min is stale
             (Webull's snapshot keeps the after-hours price all night) and Alpaca's overnight feed
             (night_quote_feed, 'boats') prices it instead; still no fresh price: no entry, no stop decision, no
             P&L mark (the flatten sells at the stale price). night_quote lines carry the source and age.
  exits      a resting take-profit limit (session NIGHT) at the overnight list's Target 1 for the ticker, else
             night_take_profit_pct over the cost ('night_target' line); the stop is WATCHED on the quotes:
             news_night_stop_pct under the cost, trailing the highest quote by news_night_trail_pct once it
             is news_night_trail_from_pct over the cost (it only goes up), and it fires only when
             news_night_stop_confirm passes in a row (a minute or more apart) see a quote at or under it
             (one bad overnight print never sells); then a limit ext_stop_slippage_pct under the quote
  flatten    from news_night_flatten (03:40) the buys are cancelled and everything is sold at a limit
             ext_flatten_slippage_pct under the quote, re-priced each pass; still held at 4:00, it is sold in
             the pre-market (session ALL) and from 9:30 at the market
  entries    until news_night_last_entry (03:00): the news hot list's explode / up_lot items (the rating after
             the instant check) published in the last news_night_max_age_min, whose stock is the item's
             subject (osa_news subject.py), at news_min_price or more, not refused by the news gate, at most
             news_night_max_positions, one buy a ticker a night. Size: the news book's position limit x
             news_night_size_factor, within its exposure room and the settled cash; a limit
             news_night_entry_pad_pct over the quote, cancelled after news_night_entry_ttl_min.
  eligible   not every stock trades overnight: before an entry the trader asks the broker
             (overnight_supported: Webull's instrument overnight_trading_supported, once an evening per ticker,
             kept in night/overnight_<evening>.json); a stock it can't trade overnight is skipped with a
             'refused' line and no order, so its news stays on the hot list for the 4:00 pre-market. A
             refusal OPENAPI_OVERNIGHT_CANT_SUPPORT_TICKER all the same is recorded the same way (not as a
             reject, so it never counts toward news_night_reject_trip). Any entry the broker refuses puts the
             ticker on the learned list (trading/<api>/<mode>/night/ineligible.json, 14 days), the fallback
             when the broker can't answer; night/eligible.txt, when it exists, is the only tickers tried
  risk       the news book's kill switch (KILL_NEWS_<mode>; a news kill from the day still holds at night),
             news_night_max_loss on the night's P&L trips it and sells the night's positions, and
             news_night_reject_trip refusals in a night trip it too. The regular kill switch stops the night
             only when the broker itself is in trouble (infra, auth, a position mismatch).

Every read of the news database fails open: bad or missing news data means no news, never a crash, so no entry
is made from it and nothing held is stuck.
"""

from __future__ import annotations

import datetime
import json
import logging
import math
import os
from pathlib import Path

from .. import toxicity
from ..news_paths import news_tree
from ..var_paths import sip_night
from . import news_book, planner, risk, strategy
from .base import AUTH, RATE, REJECT, BrokerError
from .ledger import Ledger
from .night_hours import NIGHT_END, NIGHT_START, evening_of, holidays_from, in_night, something_open  # noqa: F401
from .strategy import px
from .trader import Trader, _step_of

log = logging.getLogger('osa_sip.broker')

MODES = ('paper', 'dry_run', 'live')     # live only with live_night_refusal() == '' (off by default)
UP = ('explode', 'up_lot')
INELIGIBLE_DAYS = 14
OVERNIGHT_CODES = ('OPENAPI_OVERNIGHT_CANT_SUPPORT_TICKER',)   # the broker: this stock has no overnight session
NOT_OVERNIGHT = 'not tradable overnight (the broker): left for the 4:00 pre-market'
NIGHT_FUEL_STALE_MIN = 15                # fuel shadow: a last 1m bar older than this -> no fields


def _iso_epoch(value):
    """Epoch seconds of an ISO time (Alpaca's, nanoseconds and Z allowed), else None."""
    if not value:
        return None
    try:
        text = str(value).replace('Z', '+00:00')
        if '.' in text:                     # Python takes 6 fraction digits at most (Alpaca sends 9)
            head, rest = text.split('.', 1)
            n = len(rest) - len(rest.lstrip('0123456789'))
            text = f"{head}.{rest[:min(n, 6)]}{rest[n:]}"
        return datetime.datetime.fromisoformat(text).timestamp()
    except ValueError:
        return None


def _hhmm(text: str) -> datetime.time:
    h, m = str(text).split(':')
    return datetime.time(int(h), int(m))


def _iso_utc(text) -> datetime.datetime | None:
    try:
        t = datetime.datetime.fromisoformat(str(text).replace('Z', '+00:00'))
        return t if t.tzinfo else t.replace(tzinfo=datetime.timezone.utc)
    except (TypeError, ValueError):
        return None


class NightTrader(Trader):
    """The overnight news trader: the Trader's broker calls and ledger handling on the night's own ledger."""

    def __init__(self, mode, settings, paths, broker, plan_file, holidays=(), **kw):
        super().__init__(mode, settings, paths, broker, plan_file, **kw)
        self.holidays = list(holidays or ())
        self.evening = evening_of(self.now)
        self.day = self.evening                 # client order ids carry the evening's date
        self.ledger = Ledger(paths.night_ledger_file(mode, self.evening), clock=self.clock)
        self._quote_source, self._stale = {}, {}       # _quotes: each fresh price's source / the stale ones
        self.night_dir = paths.night_dir(mode)

    # ---- the pass ----
    def night_cycle(self) -> str:
        if self.mode not in MODES:
            return f"night: overnight trading is not for {self.mode}"
        if self.mode == 'live':
            from .settings import live_night_refusal
            from . import live_switch
            why = live_night_refusal(self.settings, live_switch.level(self.paths.root, getattr(self.settings, 'api', None) or 'webull', 'live'))
            if why:
                return f"night: refused in live ({why})"
        if not getattr(self.settings, 'news_overnight', False):
            return 'night: off (news_overnight)'
        reset = self.news_kill.auto_reset(self.now)
        if reset:
            self.ledger.append('news_kill_reset', reason=reset, book='news')
        night = in_night(self.now, self.holidays)
        state = self.ledger.state()
        if not night and not (state.held() or state.open_orders()):
            return 'night: outside the overnight session, nothing held or working'
        self._infra_seen = False
        try:
            return self._night_pass(night)
        except BrokerError as error:
            if error.error_class == RATE:
                self._rate_limited(error, source='night')
                return f"night: broker busy (rate limited): {error}"
            self.ledger.append('error', message=str(error), status=error.status, code=error.code,
                               error_class=error.error_class, source='night')
            log.error("Broker error (night): %s", error)
            if error.error_class == AUTH and not self.news_kill.tripped():
                self._trip_news(f"authentication failed: {error}", risk.AUTH)
            return f"night: broker error: {error}"

    def session(self) -> str:
        """The order session now: NIGHT overnight, ALL in the pre-market (a carried position), else CORE."""
        if in_night(self.now, self.holidays):
            return 'NIGHT'
        return 'CORE' if self.phase == 'regular' else 'ALL'

    def _night_pass(self, night: bool) -> str:
        s = self.settings
        state = self.ledger.state()
        if night and state.start_cash is None:
            self.ledger.append('start_of_day', settled_cash=self._cash(), night=True)
        self._sync()
        state = self.ledger.state()
        t = self.now.time()
        flattening = not night or _hhmm(s.news_night_flatten) <= t < NIGHT_END
        entries_open = night and not flattening and (t >= NIGHT_START or t < _hhmm(s.news_night_last_entry))
        hot = self.hot_items() if entries_open else []
        tickers = sorted(set(state.held()) | {o['ticker'] for o in state.open_orders()} | {e['symbol'] for e in hot})
        prices = self._quotes(tickers, night)
        for tk, h in state.held().items():
            if prices.get(tk):
                src, age = self._quote_source.get(tk, ('', None))
                self.ledger.append('night_quote', ticker=tk, price=prices[tk], round=h.rounds, source=src,
                                   age_s=None if age is None else round(age))
            elif tk in self._stale:
                self.ledger.append('night_quote_stale', ticker=tk, price=self._stale[tk][0], source=self._stale[tk][1],
                                   age_s=None if self._stale[tk][2] is None else round(self._stale[tk][2]))
        self._prices = prices
        book = news_book.tickers(self.ledger.records)
        loss = news_book.pnl(state, prices, book, inside=True)
        if loss <= -abs(s.news_night_max_loss) and not self.news_kill.tripped():
            self._trip_news(f"night loss {loss:.2f} reached the {s.news_night_max_loss:.2f} limit", risk.DAILY_LOSS)
            self.ledger.append('night_flatten', reason='night loss limit')
            flattening = True
        if flattening:                          # the flatten sells even on a stale price (it must be out)
            note = self._flatten_night({**{t: v[0] for t, v in self._stale.items()}, **prices})
        else:
            self._expire_entries()
            self._manage(prices)
            note = '; '.join(self._enter_night(hot, prices)) or ('no new entries' if entries_open
                                                                  else 'after the last night entry time')
        state = self.ledger.state()
        if not self._infra_seen:
            self.ledger.append('cycle_ok', night=True)
        return (f"night ({self.session()}): {note}; holding {len(state.held())}, open orders "
                f"{len(state.open_orders())}, night P&L {state.day_pnl(prices):.2f}")

    # ---- prices ----
    def _quotes(self, tickers: list, night: bool = True) -> dict:
        """
        {ticker: a FRESH price}. The broker's quotes (Webull's snapshot, with the time of the trade behind each
        price); overnight a price whose trade is older than night_quote_max_age_min is stale - Webull's snapshot
        keeps the after-hours last price all night (11/1-11/2 paper: AMZN 240.80 on every pass while it traded) -
        and the price comes from Alpaca's overnight feed instead (night_quote_feed). Each fresh price's source and
        age are in self._quote_source; a ticker left with only a stale price is in self._stale (ticker -> (price,
        source, age)): no entry, no stop decision and no P&L mark on it, the flatten still sells at it.
        """
        self._quote_source, self._stale = {}, {}
        if not tickers:
            return {}
        max_age = float(getattr(self.settings, 'night_quote_max_age_min', 15.0)) * 60
        now = self.now.timestamp()
        details = self._broker_quotes(tickers)
        out = {}
        for t, d in details.items():
            age = None if d.get('time') is None else max(0.0, now - float(d['time']))
            if not night or not d.get('timed') or (age is not None and age <= max_age):   # no times: can't judge
                out[t] = d['price']
                self._quote_source[t] = (self.settings.api, age)
            else:
                self._stale[t] = (d['price'], self.settings.api, age)
        missing = [t for t in tickers if t not in out]
        feed = str(getattr(self.settings, 'night_quote_feed', '') or '')
        if night and missing and feed:
            for t, (price, age) in self._alpaca_night(missing, feed).items():
                if age is not None and age <= max_age:
                    out[t] = price
                    self._quote_source[t] = (f"alpaca_{feed}", age)
                    self._stale.pop(t, None)
                elif t not in self._stale or (age is not None and (self._stale[t][2] is None or age < self._stale[t][2])):
                    self._stale[t] = (price, f"alpaca_{feed}", age)
        if self._stale:
            log.info("night: no fresh price for %s", ', '.join(
                f"{t} ({src}, {'no time' if a is None else f'{a / 60:.0f} min old'})" for t, (_, src, a) in
                sorted(self._stale.items())))
        return out

    def _broker_quotes(self, tickers: list) -> dict:
        """{ticker: {'price', 'time'}} from the broker (time None when it gives prices only)."""
        details = getattr(self.broker, 'quote_details', None)
        quotes = getattr(self.broker, 'quotes', None)
        try:
            if details is not None:
                return {t: {'price': float(d['price']), 'time': d.get('time'), 'timed': True}
                        for t, d in (details(tickers) or {}).items() if d.get('price') and float(d['price']) > 0}
            if quotes is not None:
                return {t: {'price': float(p), 'time': None, 'timed': False}
                        for t, p in (quotes(tickers) or {}).items() if p and float(p) > 0}
        except BrokerError as error:
            log.warning("night quotes failed: %s", error)
        return {}

    def _alpaca_night(self, tickers: list, feed: str) -> dict:
        """{ticker: (price, age seconds)} from Alpaca's overnight feed: the latest trade, else the bid / ask
        midpoint when the quote is newer than the trade and its spread is under 2 %; {} when Alpaca can't answer."""
        try:
            provider = getattr(self, '_night_provider', None)
            if provider is None:
                from ..marketdata import make_provider
                provider = self._night_provider = make_provider(retries=1, wait=0.5, timeout=10, request_delay=0.05)
            snaps = provider.snapshots(tickers, feed=feed)
        except Exception as error:          # noqa: BLE001 - no fallback price: the ticker stays stale
            log.warning("night: Alpaca %s prices failed (%s)", feed, error)
            return {}
        now = self.now.timestamp()
        out = {}
        for t, q in (snaps or {}).items():
            trade_t, quote_t = _iso_epoch(q.get('time')), _iso_epoch(q.get('quote_time'))
            price, when = q.get('last'), trade_t
            bid, ask = q.get('bid'), q.get('ask')
            if bid and ask and 0 < bid <= ask and quote_t and (trade_t is None or quote_t > trade_t) \
                    and (ask - bid) / ask < 0.02:
                price, when = (bid + ask) / 2, quote_t
            if price:
                out[t] = (float(price), None if when is None else max(0.0, now - when))
        return out

    # ---- the news database (fail open: bad data = no news) ----
    def hot_items(self) -> list:
        """The fresh up hot items of the news database, newest first; [] on any problem reading it."""
        s = self.settings
        try:
            doc = json.loads((self._news_root() / 'hot' / 'hot_list.json').read_text(encoding='utf-8'))
            since = self.now.astimezone() - datetime.timedelta(
                minutes=float(s.news_night_max_age_min))
            out, seen = [], set()
            for e in doc.get('items') or []:
                if not isinstance(e, dict):
                    continue
                sym = str(e.get('symbol') or '').upper()
                rating = str(e.get('rating_after') or e.get('rating') or '')
                pub = _iso_utc(e.get('published'))
                fresh = _iso_utc(e.get('fresh_at'))     # the queue's 20:00 refresh (news 24x7): fresh from then
                if fresh is not None and pub is not None and pub < fresh <= self.now.astimezone():
                    pub = fresh
                if not sym or sym in seen or rating not in UP or pub is None or pub < since:
                    continue
                if not self._subject(sym, e.get('id')):
                    continue
                seen.add(sym)
                out.append({**e, 'symbol': sym, 'night_rating': rating})
            return out
        except Exception as error:          # noqa: BLE001 - fail open
            log.warning("night: hot list unreadable (%s): no news entries", error)
            return []

    def _subject(self, symbol: str, item_id) -> bool:
        """The item is ABOUT the stock (its by_symbol entry lists it as a subject); unknown = not traded."""
        try:
            import re
            name = re.sub(r'[^A-Z0-9.\-^]', '_', symbol)
            doc = json.loads((news_tree(self._news_root(), 'by_symbol') / f"{name}.json").read_text(encoding='utf-8'))
            for i in doc.get('items') or []:
                if isinstance(i, dict) and i.get('id') == item_id:
                    subs = i.get('subjects')
                    return isinstance(subs, list) and symbol in subs
        except Exception:                   # noqa: BLE001 - fail open: no proof, no trade
            pass
        return False

    def _tox_rows(self) -> dict:
        """{ticker: list row} for the toxicity score: the night list, the session lists, the SIP candidates."""
        from ..storage import full_path
        reports = Path(self.paths.data_dir) / 'screeners' / 'sip' / 'reports'
        files = [sip_night(self.paths.data_dir) / 'sip_daytrade_top10_night_full.csv']
        files += [full_path(reports / f'sip_daytrade_top10_{p}.csv') for p in ('post', 'regular', 'pre')]
        files += [full_path(reports / 'sip_candidates.csv')]
        return toxicity.lookup(files)

    def _tox_reason(self, ticker: str, item: dict, last, listed: dict) -> str:
        """toxicity_day_only: why a toxic stock is not bought overnight ('' when it may be)."""
        if not getattr(self.settings, 'toxicity_day_only', False):
            return ''
        row = {**listed.get(ticker, {}), 'Price': last}
        tox, why = toxicity.score(row, str(item.get('title') or ''))
        if toxicity.day_only(self.settings, tox):
            out = f"toxicity {tox} (day trade only: {', '.join(why)})"
            if self._tox_info():            # toxicity_mode 'info': an overnight buy with a flag is a warning only
                self._tox_shadow(ticker, out, {'toxicity': tox, 'toxicity_reasons': '; '.join(why),
                                               'hard_flags': [f"toxicity {tox}"]}, step='night')
                log.warning("%s: bought overnight with toxicity %s (toxicity_mode info: warning only)", ticker, tox)
                return ''
            return out
        return ''

    def gate_reason(self, ticker: str) -> str:
        try:
            return self.news_gate().reason(ticker, 'long', None)
        except Exception as error:          # noqa: BLE001 - fail open
            log.warning("%s: news gate failed (%s): treated as no news", ticker, error)
            return ''

    # ---- eligibility ----
    def _ineligible_file(self) -> Path:
        return self.night_dir / 'ineligible.json'

    def ineligible(self) -> dict:
        try:
            doc = json.loads(self._ineligible_file().read_text(encoding='utf-8'))
            cutoff = (self.now - datetime.timedelta(days=INELIGIBLE_DAYS)).isoformat(timespec='seconds')
            return {k: v for k, v in doc.items() if isinstance(v, dict) and str(v.get('time', '')) >= cutoff}
        except Exception:                   # noqa: BLE001
            return {}

    def learn_ineligible(self, ticker: str, why: str) -> None:
        doc = self.ineligible()
        doc[ticker] = {'time': self.now.isoformat(timespec='seconds'), 'why': str(why)[:200]}
        try:
            self.night_dir.mkdir(parents=True, exist_ok=True)
            tmp = self._ineligible_file().with_suffix(f'.{os.getpid()}.tmp')
            tmp.write_text(json.dumps(doc, indent=1), encoding='utf-8')
            os.replace(tmp, self._ineligible_file())
        except OSError as error:
            log.warning("night: ineligible list not written: %s", error)

    def _overnight_file(self) -> Path:
        return self.night_dir / f"overnight_{self.evening:%Y-%m-%d}.json"

    def overnight(self, tickers) -> dict:
        """{ticker: True | False} for the tickers the broker answered about this evening (asked once an evening
        per ticker, kept in night/overnight_<evening>.json); a ticker it can't answer for is left out."""
        try:
            known = json.loads(self._overnight_file().read_text(encoding='utf-8'))
            known = {k: v for k, v in known.items() if isinstance(v, bool)}
        except Exception:                   # noqa: BLE001
            known = {}
        ask = sorted({t for t in tickers if t not in known})
        ask_fn = getattr(self.broker, 'overnight_supported', None)
        if ask and callable(ask_fn):
            try:
                got = {str(k).upper(): v for k, v in (ask_fn(ask) or {}).items() if isinstance(v, bool)}
            except Exception as error:      # noqa: BLE001 - unknown: the refused-order fallback decides
                log.warning("night: overnight support unknown (%s)", error)
                got = {}
            if got:
                known.update(got)
                self._save_overnight(known)
        return {t: known[t] for t in tickers if t in known}

    def _save_overnight(self, doc: dict) -> None:
        try:
            self.night_dir.mkdir(parents=True, exist_ok=True)
            tmp = self._overnight_file().with_suffix(f'.{os.getpid()}.tmp')
            tmp.write_text(json.dumps(doc, indent=1, sort_keys=True), encoding='utf-8')
            os.replace(tmp, self._overnight_file())
        except OSError as error:
            log.warning("night: overnight support not written: %s", error)
        self._prune_overnight()

    def _prune_overnight(self) -> None:
        """Drops the evenings' overnight_<evening>.json older than INELIGIBLE_DAYS."""
        oldest = f"overnight_{self.evening - datetime.timedelta(days=INELIGIBLE_DAYS):%Y-%m-%d}.json"
        try:
            for path in self.night_dir.glob('overnight_????-??-??.json'):
                if path.name < oldest:
                    path.unlink()
        except OSError as error:
            log.warning("night: old overnight files not pruned: %s", error)

    def forget_ineligible(self, tickers) -> None:
        """The broker now says these trade overnight: off the learned list."""
        doc = self.ineligible()
        gone = [t for t in tickers if t in doc]
        if not gone:
            return
        for t in gone:
            doc.pop(t)
        try:
            tmp = self._ineligible_file().with_suffix(f'.{os.getpid()}.tmp')
            tmp.write_text(json.dumps(doc, indent=1), encoding='utf-8')
            os.replace(tmp, self._ineligible_file())
            log.info("night: %s trade overnight again (the broker): off the ineligible list", ', '.join(gone))
        except OSError as error:
            log.warning("night: ineligible list not written: %s", error)

    def allowed(self) -> set | None:
        """night/eligible.txt's tickers, or None (no file: every ticker may be tried)."""
        try:
            text = (self.night_dir / 'eligible.txt').read_text(encoding='utf-8')
        except OSError:
            return None
        return {w.strip().upper() for w in text.split() if w.strip() and not w.startswith('#')}

    # ---- entries ----
    def _night_confirmed(self) -> dict:
        """Tonight's overnight list (night_list.py, its internal copy): the picks that passed the technical gate
        (techcheck.py), by ticker. Overnight there are no bars to check live, so a buy needs the list's verdict."""
        from .. import night_list
        path = sip_night(self.paths.data_dir) / 'sip_daytrade_top10_night_full.csv'
        try:
            import pandas as pd
            rows = pd.read_csv(path, dtype=str, keep_default_na=False).to_dict('records')
        except Exception:               # noqa: BLE001 - no list: nothing is confirmed
            return {}
        day = night_list.session_day(self.now).isoformat()
        return {r['Ticker']: r for r in rows if r.get('Session_Day') == day}

    @staticmethod
    def _night_tech_reason(ticker: str, confirmed) -> str:
        if confirmed is None:
            return ''
        row = confirmed.get(ticker)
        if row is None:
            return "technical check: not confirmed on tonight's overnight list"
        if str(row.get('Tech_Pass')) == 'False':
            return row.get('Tech_Refusal') or 'technical check failed'
        return ''

    def _enter_night(self, hot: list, prices: dict) -> list:
        s = self.settings
        if not hot:
            return []
        if not self._news_open():
            return [f"news kill switch: {self.news_kill.reason() or self.kill.reason()}"]
        state = self.ledger.state()
        traded = {r['ticker'] for r in self.ledger.records if r['event'] == 'news_entry'}
        open_now = set(state.held()) | {o['ticker'] for o in state.open_orders()}
        bad, allow = self.ineligible(), self.allowed()
        night_ok = self.overnight([e['symbol'] for e in hot if e['symbol'] not in traded])
        cleared = [t for t, ok in night_ok.items() if ok is True and t in bad]
        if cleared:                         # a later yes from the broker beats a learned refusal
            self.forget_ineligible(cleared)
            bad = {k: v for k, v in bad.items() if k not in cleared}
        limits = news_book.limits(s)
        confirmed = self._night_confirmed() if getattr(s, 'tech_gate', True) else None
        listed = self._tox_rows() if (getattr(s, 'toxicity_day_only', False) or
                                      getattr(s, 'toxicity_hard_flags', False)) else {}
        out = []
        for e in hot:
            t = e['symbol']
            if len(open_now) >= s.news_night_max_positions:
                break
            last = prices.get(t)
            why = ('traded tonight' if t in traded else NOT_OVERNIGHT if night_ok.get(t) is False else
                   'ineligible overnight' if t in bad else
                   'not on night/eligible.txt' if allow is not None and t not in allow else
                   'no overnight quote' if not last else
                   self._pre_buy(t, {'Ticker': t, 'Close': last}, last, 'night_news') or     # steps 1, 2 (pre_buy.py)
                   f"price {last} under news_min_price {s.news_min_price}" if last < s.news_min_price else
                   'held outside the night trader' if t in self.account_held_outside() else
                   self._tox_reason(t, e, last, listed) or self._night_tech_reason(t, confirmed) or
                   self.gate_reason(t) or self._hard_flags({**listed.get(t, {}), 'Price': last}, t, night=True)[1])
            if why:
                self._refused(t, why)
                continue
            limit = px(last * (1 + s.news_night_entry_pad_pct / 100))
            room = self._news_room(self.ledger.state(), prices, limits, set(traded) | open_now)
            dollars = min(limits.max_position_dollars * s.news_night_size_factor, room)
            shares = int(math.floor(dollars / limit)) if limit > 0 else 0
            if shares < 1:
                self._refused(t, f"no room (${dollars:.2f} at {limit})")
                continue
            placed = sum(1 for r in self.ledger.records if r['event'] == 'placed')
            if placed >= s.max_orders_per_day:
                self._refused(t, f"max orders ({placed} of {s.max_orders_per_day} tonight)")
                continue
            why = self._settled_cash_short(shares * limit)
            if why:
                self._refused(t, why)
                continue
            intent = planner.OrderIntent(t, 'nb1', 'BUY', 'LIMIT', shares,
                                         planner.client_order_id(self.evening, t, 'nb1'), limit_price=limit,
                                         session=self.session())
            self.ledger.append('news_entry', ticker=t, entry_type='night_news', published=e.get('published'),
                               rating=e['night_rating'],
                               title=str(e.get('title', ''))[:200], book='news', night=True, quote=last,
                               shadow={**self._fuel_shadow(t, True, NIGHT_FUEL_STALE_MIN),   # shadow only (one full buy)
                                       **self._depth_shadow(t)},
                               **self._book_narrative(t, last, shares, 'BUY', 'entry'))
            try:
                self._place([intent], preview=False)
            except BrokerError as error:
                if error.error_class in (AUTH,):
                    raise
                self._night_reject(t, error)
                continue
            traded.add(t)
            open_now.add(t)
            self._news_ordered({'Ticker': t, 'News_Hot_Time': e.get('published'),
                                'News_Hot_Rating': e['night_rating']}, shares)
            out.append(f"entered {t} x{shares} @ {limit}")
        return out

    def _settled_cash_short(self, cost: float) -> str:
        """Why settled cash can't pay a night buy ('' when it can, or when night_min_settled_cash is not set):
        settled cash only (unsettled sale proceeds never count) must be at least night_min_settled_cash + cost."""
        floor = float(getattr(self.settings, 'night_min_settled_cash', 0) or 0)
        if floor <= 0 and self.mode != 'live':       # live: settled cash always pays the buy
            return ''
        settled = self._cash()
        if settled is None:
            return 'not enough settled cash for overnight (settled cash unknown): left for the 4:00 pre-market'
        if settled < floor + cost:
            return (f"not enough settled cash for overnight (settled {settled:.2f}, needs {floor:.2f} + the order "
                    f"{cost:.2f}): left for the 4:00 pre-market")
        return ''

    def _refused(self, ticker: str, why: str) -> None:
        if not any(r.get('event') == 'refused' and r.get('ticker') == ticker and r.get('reason') == why
                   for r in self.ledger.records):
            self.ledger.append('refused', ticker=ticker, reason=why, night=True, step=_step_of(why),
                               **self._mtf_refusal(ticker, why))

    def _night_reject(self, ticker: str, error: BrokerError) -> None:
        """A refused night order: recorded; a refused buy marks the ticker ineligible overnight; refusals past
        news_night_reject_trip in a night trip the news kill switch (never the regular one)."""
        o = error.order or {}
        if str(error.code or '').upper() in OVERNIGHT_CODES and o.get('purpose', 'entry') == 'entry':
            # no overnight session for this stock: no order was made and it is not a reject (the news stays
            # queued for the pre-market); learned so it is not tried again
            self.learn_ineligible(ticker, str(error))
            try:
                doc = json.loads(self._overnight_file().read_text(encoding='utf-8'))
            except Exception:               # noqa: BLE001
                doc = {}
            doc[ticker] = False
            self._save_overnight(doc)
            self._refused(ticker, NOT_OVERNIGHT)
            log.info("%s: no overnight session at the broker: left for the pre-market", ticker)
            return
        self.ledger.append('reject', ticker=ticker, side=o.get('side'), purpose=o.get('purpose'), leg=o.get('leg'),
                           price=o.get('price'), session='night', code=error.code, status=error.status,
                           message=str(error), night=True)
        log.warning("%s: the broker refused the night order: %s", ticker, error)
        if error.error_class == REJECT and o.get('purpose', 'entry') == 'entry':
            self.learn_ineligible(ticker, str(error))
        count = sum(1 for r in self.ledger.records if r['event'] == 'reject')
        if count >= self.settings.news_night_reject_trip and not self.news_kill.tripped():
            self._trip_news(f"{count} refused night orders", risk.REJECT_STORM)

    def _expire_entries(self) -> None:
        ttl = datetime.timedelta(minutes=float(self.settings.news_night_entry_ttl_min))
        for o in self.ledger.state().open_orders(purpose='entry'):
            placed = next((r['time'] for r in self.ledger.records if r['event'] == 'placed'
                           and r.get('intent', {}).get('client_order_id') == o['client_order_id']), None)
            if placed and self.now - datetime.datetime.fromisoformat(placed) >= ttl:
                self._guard(o['ticker'], self._cancel, o, 'night entry expired')

    # ---- exits ----
    def _stop_level(self, ticker: str, h, last: float | None) -> float:
        s = self.settings
        mine = [r for r in self.ledger.records if r['event'] == 'stop_level' and r.get('ticker') == ticker
                and r.get('round') == h.rounds]
        stop = mine[-1]['stop_price'] if mine else None
        if stop is None:
            stop = px(h.avg_cost * (1 - s.news_night_stop_pct / 100))
            self.ledger.append('stop_level', ticker=ticker, stop_price=stop, book='news', round=h.rounds, night=True,
                               note=f"night stop {s.news_night_stop_pct:g}% under the cost")
        high = max([r.get('price') or 0 for r in self.ledger.records if r['event'] == 'night_quote'
                    and r.get('ticker') == ticker and r.get('round') == h.rounds] + [last or 0])
        if high >= h.avg_cost * (1 + s.news_night_trail_from_pct / 100):
            trail = px(high * (1 - s.news_night_trail_pct / 100))
            if trail > stop + strategy.tick(stop) / 2 and last and trail >= last:
                # a raise never lands at or over the market (it would sell on the confirmations): the stop stays
                if not any(r['event'] == 'stop_raise_skipped' and r.get('ticker') == ticker
                           and r.get('stop_price') == trail for r in self.ledger.records):
                    self.ledger.append('stop_raise_skipped', ticker=ticker, stop_price=trail, market=last, kept=stop,
                                       source='night', night=True)
                return stop
            if trail > stop + strategy.tick(stop) / 2:
                self.ledger.append('stop_level', ticker=ticker, stop_price=trail, book='news', round=h.rounds,
                                   night=True, note=f"night stop raised: high {high}")
                return trail
        return stop

    def _confirmations(self, ticker: str, stop: float) -> int:
        """Passes in a row (newest back) whose quote was at or under the stop, a minute or more apart."""
        n, last_t = 0, None
        for r in reversed(self.ledger.records):
            if r['event'] != 'night_quote' or r.get('ticker') != ticker:
                continue
            if not (r.get('price') or 0) <= stop:
                break
            t = r['time']
            if last_t is None or (datetime.datetime.fromisoformat(last_t) -
                                  datetime.datetime.fromisoformat(t)).total_seconds() >= 50:
                n += 1
                last_t = t
        return n

    def _manage(self, prices: dict) -> None:
        s = self.settings
        state = self.ledger.state()
        for ticker, h in state.held().items():
            last = prices.get(ticker)
            exits = state.open_orders(ticker, 'exit')
            stop = self._stop_level(ticker, h, last)
            stopping = [o for o in exits if o['leg'].startswith('nxs')]
            if stopping:
                if last:
                    price = px(last * (1 - s.ext_stop_slippage_pct / 100))
                    for o in stopping:
                        if (o.get('limit_price') or 0) > price + strategy.tick(price) / 2:
                            self._guard(ticker, self._replace, o, limit_price=max(price, 0.0001))
                continue
            if last and last <= stop and self._confirmations(ticker, stop) >= s.news_night_stop_confirm:
                self._sell(ticker, h, exits, last, s.ext_stop_slippage_pct, 'nxs',
                           f"night stop {stop}: quote {last} on {s.news_night_stop_confirm} passes")
                continue
            covered = sum(o['quantity'] - (o.get('filled_qty') or 0) for o in exits)
            if exits and covered != h.shares:
                for o in exits:
                    self._guard(ticker, self._cancel, o, 'night exit re-sized')
                continue
            if not exits:
                version = state.exit_versions.get(ticker, 0) + 1
                cap, why = self._take_profit(ticker, h.avg_cost)
                if version == 1 or not any(r['event'] == 'night_target' and r.get('ticker') == ticker
                                           for r in self.ledger.records):
                    self.ledger.append('night_target', ticker=ticker, limit=cap, cost=h.avg_cost, basis=why)
                intent = planner.OrderIntent(ticker, f'nxt{version}', 'SELL', 'LIMIT', int(h.shares),
                                             planner.client_order_id(self.evening, ticker, f'nxtv{version}'),
                                             limit_price=cap, purpose='exit', session=self.session())
                self._guard_place(ticker, [intent], version)

    def _take_profit(self, ticker: str, cost: float) -> tuple:
        """The night take-profit limit and its basis: the overnight list's Sell_Target_1 for the ticker (its internal
        copy, night_list.internal_file) when night_take_profit_from_list and it is over the cost, else
        night_take_profit_pct over the cost. (Before 11/2 it was news_target_cap_pct, 100 %: a placeholder never hit.)"""
        s = self.settings
        if getattr(s, 'night_take_profit_from_list', True):
            path = sip_night(self.paths.data_dir) / 'sip_daytrade_top10_night_full.csv'
            try:
                import csv
                from .. import night_list
                day = night_list.session_day(self.now).isoformat()     # tonight's list only, never an old one
                with open(path, newline='', encoding='utf-8') as handle:
                    for row in csv.DictReader(handle):
                        if str(row.get('Ticker', '')).upper() == ticker and row.get('Session_Day') == day:
                            t1 = float(row.get('Sell_Target_1') or 0)
                            if t1 > cost * 1.001:
                                return px(t1), f"overnight list Target 1 {t1:g}"
                            break
            except (OSError, ValueError):
                pass
        pct = float(getattr(s, 'night_take_profit_pct', 3.0))
        return px(cost * (1 + pct / 100)), f"{pct:g}% over the cost"

    def _sell(self, ticker: str, h, exits: list, last: float, slip_pct: float, leg: str, why: str) -> None:
        for o in exits:
            if not self._guard(ticker, self._cancel, o, why):
                return
        if any(o['ticker'] == ticker for o in self.ledger.state().open_orders(ticker, 'exit')):
            return                              # a cancel not confirmed yet: the next pass sells
        version = self.ledger.state().exit_versions.get(ticker, 0) + 1
        self.ledger.append('night_sell', ticker=ticker, reason=why, last=last)
        if self.session() == 'CORE':
            intent = planner.OrderIntent(ticker, f'{leg}{version}', 'SELL', 'MARKET', int(h.shares),
                                         planner.client_order_id(self.evening, ticker, f'{leg}v{version}'),
                                         purpose='exit', session='CORE')
        else:
            intent = planner.OrderIntent(ticker, f'{leg}{version}', 'SELL', 'LIMIT', int(h.shares),
                                         planner.client_order_id(self.evening, ticker, f'{leg}v{version}'),
                                         limit_price=max(px(last * (1 - slip_pct / 100)), 0.0001), purpose='exit',
                                         session=self.session())
        self._guard_place(ticker, [intent], version)

    def _guard_place(self, ticker: str, intents: list, version: int) -> None:
        try:
            self._place(intents, preview=False, version=version)
        except BrokerError as error:
            if error.error_class == AUTH:
                raise
            if error.error_class == REJECT:
                self._night_reject(ticker, error)
            elif error.error_class == RATE:
                self._rate_limited(error, ticker=ticker, source='night')
            else:
                self.ledger.append('error', ticker=ticker, message=str(error), status=error.status, code=error.code,
                                   error_class=error.error_class, night=True)
                self._infra_seen = True

    def _flatten_night(self, prices: dict) -> str:
        """The end of the night (or a loss trip, or a carried position in the morning): no buys, sell it all."""
        s = self.settings
        state = self.ledger.state()
        for o in state.open_orders(purpose='entry'):
            self._guard(o['ticker'], self._cancel, o, 'night flatten')
        sold = []
        for ticker, h in self.ledger.state().held().items():
            last = prices.get(ticker)
            exits = self.ledger.state().open_orders(ticker, 'exit')
            selling = [o for o in exits if o['leg'].startswith('nfl')]
            if selling:
                if last and self.session() != 'CORE':
                    price = px(last * (1 - s.ext_flatten_slippage_pct / 100))
                    for o in selling:
                        if (o.get('limit_price') or 0) > price + strategy.tick(price) / 2:
                            self._guard(ticker, self._replace, o, limit_price=max(price, 0.0001))
                elif self.session() == 'CORE' and any(o['order_type'] == 'LIMIT' for o in selling):
                    for o in selling:           # 9:30: the market sells what the night could not
                        self._guard(ticker, self._cancel, o, 'night flatten at the open')
                continue
            if not last and self.session() != 'CORE':
                sold.append(f"{ticker} (no quote)")
                continue
            self._sell(ticker, h, exits, last or h.avg_cost, s.ext_flatten_slippage_pct, 'nfl', 'night flatten')
            sold.append(ticker)
        return f"flattening {', '.join(sold)}" if sold else 'flattening: nothing held'

