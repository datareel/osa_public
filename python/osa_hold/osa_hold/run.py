# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
One TAM or FAM run.

  1. the model's market context (SPY) and its stock pool (universe.py)
  2. every pool stock analyzed on daily bars: score 0-100, rating, reasons
  3. the top 10: the best scores the model allows as a plan (not cooling down after a stop or sell signal)
  4. the plan book: every active plan is followed on the hourly bars since the last run, gets the model's
     warnings and its time limits; a top 10 stock with no active plan gets a new one; a plan still waiting for
     its entry is cancelled when its stock leaves the top 10 (one that is bought stays until it closes)
  5. the same for every watch list of every profile, each with its own plan book; a watch list stock gets a
     plan when the model rates it a buy, and its sell warnings either way. Watch list tickers stay under their
     profile: they are never part of the top 10.
  6. the files

A follow run (--follow, every hour of the session) re-reads only the stocks with an active plan: their hourly
bars move the plans (fills, sell points, stops) and the pages are written again; the scores, the top 10 and
the warnings are those of the last full run, since they come from daily closes.

Files (<key> is tam or fam), under ~/osa_data/screeners/<key>:
  reports/<key>_top10.html / .inc.html     the page: the top 10 cards, plans still open, closed plans, all stocks
  reports/<key>_top10.csv                  the top 10 with every level, date and warning (and the macro line)
  reports/<key>_candidates.csv             every analyzed pool stock, best first
  reports/<key>_plans.json                 the plan book
  var/internal/screeners/<key>/reports/<key>_rows.json    every analyzed stock of the last full run (follow runs; internal)
  reports/<key>_summary.json               run time, counts and the top 10 tickers (the site's status cards)
  reports/archive/<key>_<kind>_<stamp>.*   each run's page and CSV files
  css/osa_hold.css                         the stylesheet
and under ~/osa_data/profiles/<user>/reports/<key>:
  <list>.html / .inc.html / .csv / _plans.json   each watch list's page, levels and plan book
  watchlists.json                                the user's lists (name, tickers, run time) for the site
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from . import plans as P
from . import profiles
from .data import DataError, HoldData, weekly_bars
from .htmlkit import CSS_FILE, clean_for_json, standalone_page, stylesheet_text
from .market_days import close_time, et, trading_days_between
from .storage import atomic_write_csv, atomic_write_text, full_path, internal_twin, prune_runs

log = logging.getLogger('osa_hold.run')

TIMESTAMP_FORMAT = '%Y-%m-%d %H:%M:%S'
FILE_STAMP_FORMAT = '%Y%m%d_%H%M%S'
NEWS_COLUMNS = ('News_Count', 'News_Tags', 'Latest_News', 'Latest_News_Time', 'News_Sources')
NO_DATA_DAYS = 10        # a plan whose stock has had no price data this many trading days is closed


class HoldModel:
    """What a model (TAM, FAM) provides. See python/osa_tam/osa_tam/swing.py and python/osa_fam/osa_fam/longhold.py."""
    key = ''                     # tam | fam
    product = ''                 # OSA TAM
    product_long = ''
    title = ''                   # page title
    noun = ''                    # 'swing trades'
    card_label = ''
    description = ''
    score_help = ''
    watchlist_text = ''
    table_columns: list = []
    history_days = 800           # calendar days of daily bars per stock
    min_bars = 200
    top = 10
    keep_runs = 60
    plan_ratings = ('BUY',)      # ratings that get a plan
    weekly_stop = False          # FAM: the stop is a weekly close
    news_days = 7                # days of news on the cards and in the CSV files (the OSA news database)
    news_hot_hours = 24          # the news hot list: up-rated stocks of this many hours join the pool (candidates)
                                 # and down_lot / dumped news after an entry warns a held plan (0 = neither)

    def context(self, data: HoldData) -> dict:
        return {}

    def universe(self, data: HoldData, ctx: dict) -> list[tuple[str, dict]]:
        raise NotImplementedError

    def prepare(self, data: HoldData, symbols: list[str], ctx: dict) -> None:
        """Anything the model reads per stock in bulk before the analysis (FAM: the fundamentals)."""

    def analyze(self, ticker: str, daily: pd.DataFrame, price: float, snap: dict, ctx: dict, now) -> dict:
        raise NotImplementedError

    def levels(self, row: dict, now) -> dict:
        raise NotImplementedError

    def warnings(self, row: dict, plan: dict | None, ctx: dict, now) -> list[dict]:
        return []

    def facts(self, row: dict) -> list[str]:
        return []

    def market_html(self, ctx: dict) -> str:
        return ''

    def intro_html(self) -> str:
        return ''

    def notes_html(self) -> str:
        return ''

    def after_run(self, runner: 'Runner', tickers: list[str]) -> None:
        """Called in a full run once every stock is analyzed, before any page is written, with the tickers the
        pages show (FAM writes their company reports, which the cards link to)."""


@dataclass
class HoldResult:
    stamp: str
    generated: str
    rows: dict = field(default_factory=dict)          # ticker -> analyzed row
    failed: dict = field(default_factory=dict)
    picks: list = field(default_factory=list)          # top 10 tickers
    book: dict = field(default_factory=dict)
    watchlists: list = field(default_factory=list)     # (WatchList, page path)
    page: Path | None = None
    source: str = ''                                   # where the stock pool came from


class Runner:
    def __init__(self, model: HoldModel, root: Path, provider, now):
        self.model, self.root = model, root
        model.root = root               # the model reads the pool and the detailed reports under it
        self.now = et(now)
        self.dir = root / 'screeners' / model.key
        self.reports = self.dir / 'reports'
        self.archive = self.reports / 'archive'
        for path in (self.archive, self.dir / 'css'):
            path.mkdir(parents=True, exist_ok=True)
        self.data = HoldData(provider, self.now)
        self.result = HoldResult(stamp=self.now.strftime(FILE_STAMP_FORMAT),
                                 generated=self.now.strftime(TIMESTAMP_FORMAT))
        self.ctx: dict = {}
        self.snaps: dict = {}
        self.follow_mode = False
        self.pool: list = []
        self._users: dict = {}
        self.macro = macro_hooks(root, model.key)

    # ---------------------------------------------------------- analysis
    def analyze(self, ticker: str) -> dict | None:
        rows, failed = self.result.rows, self.result.failed
        if ticker in rows:
            return rows[ticker]
        if ticker in failed:
            return None
        try:
            daily, price = self.data.daily(ticker, self.model.history_days)
            if len(daily) < self.model.min_bars:
                raise DataError(f"only {len(daily)} daily bars, need at least {self.model.min_bars}")
            row = self.model.analyze(ticker, daily, price, self.snaps.get(ticker, {}), self.ctx, self.now)
            if self.macro is not None:
                self.macro.score(ticker, row, self.now)
            row['_daily'] = daily
            rows[ticker] = row
            log.info("%s: %s score %.0f, %s", ticker, self.model.product, row['Score'], row['Rating'])
            return row
        except DataError as error:
            failed[ticker] = str(error)
            log.warning("%s: skipped - %s", ticker, error)
        except Exception as error:   # one bad stock never stops the run
            failed[ticker] = f"{type(error).__name__}: {error}"
            log.exception("%s: failed", ticker)
        return None

    def analyze_all(self, tickers) -> None:
        tickers = [t for t in dict.fromkeys(tickers) if t not in self.result.rows]
        if not tickers:
            return
        self.data.prefetch_daily(tickers, self.model.history_days)
        self.model.prepare(self.data, tickers, self.ctx)
        for ticker in tickers:
            self.analyze(ticker)

    def prefetch_hourly(self, books: list[dict]) -> None:
        """One batch of hourly bars for every active plan of these books, since the oldest last check."""
        active = [p for b in books for p in b['active'].values()]
        if active:
            since = min(P.when(p['checked']) for p in active)
            try:
                self.data.prefetch_hourly([p['product'] for p in active], since)
            except Exception as error:   # the plans wait for the next run
                log.warning("no hourly bars this run (%s): plans are not moved", error)

    # ---------------------------------------------------------- plans
    def follow(self, plan: dict) -> None:
        """Brings one active plan up to now."""
        ticker = plan['product']
        row = self.analyze(ticker)
        price = row['Price'] if row else None
        try:
            bars = self.data.hourly_since(ticker, plan['checked'])
        except Exception as error:
            log.warning("%s: no hourly bars to follow the plan (%s)", ticker, error)
            bars = None
        if bars is not None and len(bars):
            price = float(bars['Close'].iloc[-1])
        meta = plan.setdefault('meta', {})
        if price is None:          # no data at all this run: the plan waits for the next one
            since = meta.setdefault('no_data_since', P.iso(self.now))
            if trading_days_between(since, self.now) >= NO_DATA_DAYS:
                P.close(plan, f"No price data since {P.fmt_time(since)} (delisted, halted or renamed?): closed at "
                              'the last known price', meta.get('last_price'), self.now, 'CLOSED')
            else:
                log.warning("%s: no price this run, the %s plan is left as it is", ticker, self.model.key.upper())
            return
        meta.pop('no_data_since', None)
        meta['last_price'] = price
        if self.follow_mode or row is None or '_last' not in row:
            warnings = None              # a follow run keeps the warnings of the last daily close
        else:
            warnings = self.model.warnings(row, plan, self.ctx, self.now)
        weekly = weekly_bars(row['_daily'], self.now) if row is not None and '_daily' in row and self.model.weekly_stop \
            else None
        if bars is not None:
            P.track(plan, bars, self.now)
        if weekly is not None:
            P.weekly_stop(plan, weekly, close_time)
        news = self.news_warnings(plan, price)
        if warnings is None and news:          # a follow run: the daily close warnings as they are, plus the news
            warnings = [{'code': k, 'level': v['level'], 'text': v['text'], 'time': v['since'], 'price': None}
                        for k, v in (plan.get('warnings') or {}).items() if not k.startswith(('news_', 'event_'))]
        if warnings is not None:
            P.apply_warnings(plan, warnings + news, self.now, price)
        P.time_checks(plan, self.now, price)
        if plan['status'] in P.ACTIVE:
            plan['checked'] = P.iso(self.now)

    def issue(self, book: dict, row: dict) -> dict | None:
        ticker = row['Product']
        if P.cooling(book, ticker, self.now):
            return None
        levels = self.model.levels(row, self.now)
        if not levels:
            return None
        plan = P.new_plan(self.model.key, ticker, self.now, row['Price'], row, levels)
        P.apply_warnings(plan, self.model.warnings(row, plan, self.ctx, self.now), self.now, row['Price'])
        if plan['status'] not in P.ACTIVE:      # a SELL signal already: no plan (it shows in the log)
            log.info("%s: no plan, %s", ticker, plan['close_reason'])
            return None
        book['active'][ticker] = plan
        log.info("%s: new %s plan, entry %.2f-%.2f by %s", ticker, self.model.key.upper(), plan['entry_low'],
                 plan['entry_high'], plan['entry_by'][:16])
        return plan

    def eligible(self, row: dict | None) -> bool:
        return row is not None and row.get('Rating') in self.model.plan_ratings

    def run_book(self, book: dict, tickers: list[str], keep_waiting: bool, issue: bool = True) -> None:
        """Follows the book's plans and issues plans for `tickers` (in order). keep_waiting=False cancels a
        waiting plan whose stock is not in `tickers`."""
        for plan in list(book['active'].values()):
            self.follow(plan)
            if self.follow_mode:
                continue
            if plan['status'] == 'WAITING' and not keep_waiting and plan['product'] not in tickers:
                P.close(plan, 'Cancelled: no longer in the top 10 before the entry', None, self.now, 'CANCELLED')
            elif plan['status'] == 'WAITING' and not self.eligible(self.result.rows.get(plan['product'])):
                P.close(plan, 'Cancelled: the model no longer rates it a buy', None, self.now, 'CANCELLED')
        P.retire(book, self.now)
        if not issue:
            return
        for ticker in tickers:
            row = self.result.rows.get(ticker)
            if ticker not in book['active'] and self.eligible(row):
                self.issue(book, row)

    # ---------------------------------------------------------- the run
    def prepare(self) -> list[tuple[str, dict]]:
        """The model's market context and its candidate stocks."""
        atomic_write_text(self.dir / 'css' / CSS_FILE, stylesheet_text())
        self.ctx = self.model.context(self.data)
        candidates = self.model.universe(self.data, self.ctx)
        self.hot = self.read_hot()
        self.result.source = self.ctx.get('pool_source', '')   # set by the model's universe()
        for ticker, snap in candidates:
            self.snaps[ticker] = {**self.snaps.get(ticker, {}), **snap}
        return candidates

    def watchlists_only(self, only_user: str | None = None) -> HoldResult:
        self.prepare()
        self.run_watchlists(only_user)
        self.save_rows(merge=True)
        return self.result

    def run(self, extra: list[str] = (), with_watchlists: bool = True, only_user: str | None = None) -> HoldResult:
        m, res = self.model, self.result
        candidates = self.prepare()
        book_path = self.reports / f"{m.key}_plans.json"
        book = P.load_book(book_path)
        hot_up = [e['symbol'] for e in self.hot if (e.get('rating_after') or e.get('rating')) in ('explode', 'up_lot')]
        if hot_up:
            log.info("news hot list: %d candidate(s): %s", len(hot_up), ' '.join(dict.fromkeys(hot_up)))
        pool = list(dict.fromkeys([t for t, _ in candidates] + list(extra) + hot_up))
        log.info("%s run %s: %d candidates (%s), %d active plans", m.product, res.stamp, len(candidates),
                 res.source or 'no pool', len(book['active']))
        self.analyze_all(pool + list(book['active']))
        ranked = sorted((res.rows[t] for t in pool if t in res.rows and self.eligible(res.rows[t])
                         and not P.cooling(book, t, self.now)), key=lambda r: (-r['Score'], r['Product']))
        res.picks = [r['Product'] for r in ranked[:m.top]]
        self.prefetch_hourly([book])
        self.run_book(book, res.picks, keep_waiting=False)
        # a pick that got no plan (a sell signal already) gives its place to the next best
        res.picks = [t for t in res.picks if t in book['active']]
        for r in ranked[m.top:]:
            if len(res.picks) >= m.top:
                break
            if r['Product'] not in book['active']:
                self.issue(book, r)
            if r['Product'] in book['active']:
                res.picks.append(r['Product'])
        res.book = book
        P.save_book(book_path, book)
        self.pool = pool
        shown = list(dict.fromkeys(res.picks + list(book['active'])))
        if with_watchlists:
            self.run_watchlists(only_user, before_write=lambda wl_tickers: m.after_run(self, shown + wl_tickers))
        else:
            m.after_run(self, shown)
        self.write_top(book, pool)
        self.save_rows()
        prune_runs(self.archive, m.keep_runs)
        log.info("%s run %s finished: %d analyzed, %d failed, top %d: %s", m.product, res.stamp, len(res.rows),
                 len(res.failed), len(res.picks), ' '.join(res.picks))
        return res

    def follow_run(self, with_watchlists: bool = True, only_user: str | None = None) -> HoldResult:
        """Moves every active plan on the hourly bars since the last run and writes the pages again."""
        m, res = self.model, self.result
        self.follow_mode = True
        atomic_write_text(self.dir / 'css' / CSS_FILE, stylesheet_text())
        saved = self.load_rows()
        summary = self.load_summary()
        self.ctx = saved.pop('_ctx', {}) or {}
        book_path = self.reports / f"{m.key}_plans.json"
        book = P.load_book(book_path)
        books = [book]
        lists = profiles.watchlists(self.root, only_user) if with_watchlists else []
        wl_books = []
        for wl in lists:
            path = profiles.report_dir(self.root, wl.user, m.key) / f"{wl.stem}_plans.json"
            wl_books.append((wl, path, P.load_book(path)))
        books += [b for _, _, b in wl_books]
        active = list(dict.fromkeys(t for b in books for t in b['active']))
        log.info("%s follow run %s: %d active plans", m.product, res.stamp, sum(len(b['active']) for b in books))
        self.analyze_all(active)                       # today's price; the daily close signals stay as they were
        for t, row in saved.items():
            res.rows.setdefault(t, row)
        self.prefetch_hourly(books)
        self.run_book(book, [], keep_waiting=True, issue=False)
        P.save_book(book_path, book)
        res.picks = [t for t in summary.get('top10', []) if t in book['active']]
        res.book = book
        for wl, path, wl_book in wl_books:
            self.run_book(wl_book, [], keep_waiting=True, issue=False)
            P.save_book(path, wl_book)
            self.write_watchlist(wl, wl_book)
        self.write_users()
        self.write_top(book, summary.get('pool') or [])
        return res

    # ---------------------------------------------------------- watch lists
    def run_watchlists(self, only_user: str | None, before_write=None) -> None:
        lists = profiles.watchlists(self.root, only_user)
        books = []
        for wl in lists:
            path = profiles.report_dir(self.root, wl.user, self.model.key) / f"{wl.stem}_plans.json"
            books.append((wl, path, P.load_book(path)))
        tickers = list(dict.fromkeys(t for wl, _, b in books for t in wl.products + list(b['active'])))
        self.analyze_all(tickers)
        if before_write is not None:
            before_write(tickers)
        self.prefetch_hourly([b for _, _, b in books])
        for wl, path, book in books:
            self.run_book(book, wl.products, keep_waiting=True)
            P.save_book(path, book)
            self.write_watchlist(wl, book)
            log.info("watch list %s/%s: %d stocks, %d active plans", wl.user, wl.stem, len(wl.products),
                     len(book['active']))
        self.write_users()

    def write_watchlist(self, wl, book: dict) -> None:
        from .report import render_watchlist
        m, res = self.model, self.result
        folder = profiles.report_dir(self.root, wl.user, m.key)
        self.attach_news(wl.products)
        macro = self.macro_line()
        html = render_watchlist(m, wl, res.rows, book, res.failed, res.generated, self.ctx, self.now,
                                self.links_from(folder), macro)
        atomic_write_text(folder / f"{wl.stem}.inc.html", html)
        page = atomic_write_text(folder / f"{wl.stem}.html",
                                 standalone_page(f"{wl.name} {m.title}", html, watchlist_rel_css(m.key),
                                                 m.description, m.product))
        atomic_write_csv(levels_frame([(res.rows.get(t), book['active'].get(t)) for t in wl.products], self.now,
                                      macro), folder / f"{wl.stem}.csv")
        res.watchlists.append((wl, page))
        self._users.setdefault(wl.user, []).append({
            'stem': wl.stem, 'name': wl.name, 'tickers': wl.products, 'generated': res.generated,
            'plans': len(book['active']),
            'buys': sum(1 for t in wl.products if self.eligible(res.rows.get(t)))})

    def write_users(self) -> None:
        m, res = self.model, self.result
        for user, lists in self._users.items():
            atomic_write_text(profiles.report_dir(self.root, user, m.key) / 'watchlists.json',
                              json.dumps({'user': user, 'model': m.key, 'generated': res.generated, 'lists': lists},
                                         indent=1))

    # ---------------------------------------------------------- news
    def read_hot(self) -> list:
        """The news hot list (python/osa_news hot.py) of the last news_hot_hours, or [] without it."""
        if not getattr(self.model, 'news_hot_hours', 0):
            return []
        try:
            _news_reader()
            from osa_news.hot import read_hot
            return read_hot(str(self.root), max_age_min=self.model.news_hot_hours * 60)
        except Exception as error:     # noqa: BLE001 - the run goes on without it
            log.warning("news hot list not read: %s", error)
            return []

    def news_warnings(self, plan: dict, price) -> list:
        """A held plan's warnings from fresh bad news after it was issued: down_lot -> TRIM, dumped -> SELL, by the
        rating after the instant check (a recheck can turn good news bad, or bad news good)."""
        out = []
        hot = getattr(self, 'hot', None)
        if hot is None:
            self.hot = hot = self.read_hot()
        for e in hot:
            rating = e.get('rating_after') or e.get('rating') or ''     # the rating after the instant check
            if e.get('symbol') != plan['product'] or rating not in ('down_lot', 'dumped'):
                continue
            published = pd.Timestamp(e['published'])
            if published <= pd.Timestamp(plan['issued']):
                continue
            # public plan files: an event alert only, no news wording, rating or headline (those stay in the GUIs)
            out.append({'code': f"event_{e.get('id', '')[:8]}", 'level': 'SELL' if rating == 'dumped' else 'TRIM',
                        'text': 'Event risk: sell now' if rating == 'dumped' else 'Event risk: take some off',
                        'time': published, 'price': price})
        return out

    def attach_news(self, tickers) -> None:
        """The stocks' news from the OSA news database (python/osa_news; kept current by the news manager):
        News_Count, News_Tags, Latest_News, Latest_News_Time (ET), News_Sources on each row, and its newest
        headlines in row['_news'] for the card. No database: no news columns filled, nothing fails."""
        try:
            reader = _news_reader()
        except ImportError:
            return
        for t in dict.fromkeys(tickers):
            row = self.result.rows.get(t)
            if row is None:
                continue
            try:
                items = reader.news_for(t, days=self.model.news_days, data=str(self.root))
            except Exception as error:     # noqa: BLE001 - the page without news
                log.warning("%s: news not read (%s)", t, error)
                continue
            s = reader.summarize(items)
            latest = s['latest'] or {}
            when = pd.Timestamp(latest['time']).tz_convert('America/New_York').strftime('%Y-%m-%d %H:%M') \
                if latest.get('time') else ''
            row.update({'News_Count': s['count'], 'News_Tags': ', '.join(s['tags']),
                        'Latest_News': latest.get('title', ''), 'Latest_News_Time': when,
                        'News_Sources': ', '.join(s['apis'])})
            row['_news'] = items[:5]

    # ---------------------------------------------------------- files
    def macro_line(self) -> str:
        """The run's macro line for the cards and the levels CSV files ('' without an enabled macro block, or with
        nothing ahead or recent: the pages and the CSV files as before)."""
        return self.macro.line(self.now) if self.macro is not None else ''

    def links_from(self, folder: Path):
        """links(ticker) for the cards of a page in `folder`: the detailed TAM technical report and FAM
        fundamentals report of the stock, when they exist, as paths relative to the page."""
        import os

        def links(ticker):
            out = []
            name = ticker.replace('^', 'IDX_')
            for label, rel in (('Technical report', f'all_stocks/{name}/{name}.html'),
                               ('Fundamentals report', f'fam/{name}/{name}.html')):
                if (self.root / rel).is_file():
                    out.append((label, os.path.relpath(self.root / rel, folder).replace(os.sep, '/')))
            return out
        return links

    def write_top(self, book: dict, pool: list[str]) -> None:
        from .report import render_top
        m, res = self.model, self.result
        rows = res.rows
        pool_rows = {t: rows[t] for t in pool if t in rows}
        picks = [(rows.get(t), book['active'].get(t)) for t in res.picks]
        still = [(rows.get(t), plan) for t, plan in book['active'].items() if t not in res.picks]
        failed = {t: why for t, why in res.failed.items() if t in set(pool)}
        self.attach_news(list(res.picks) + list(book['active']) + list(pool_rows))
        macro = self.macro_line()
        html = render_top(m, picks, still, book['closed'], pool_rows, failed, res.generated, self.ctx, self.now,
                          self.links_from(self.reports), macro)
        atomic_write_text(self.reports / f"{m.key}_top10.inc.html", html)
        from . import public
        if public.enabled():   # the open website's copy: OSA's own analysis only, no vendor data (public.py)
            atomic_write_text(self.reports / f"{m.key}_top10_public.inc.html",
                              public.render_top(m, picks, still, book['closed'], res.generated, pool_rows))
        res.page = atomic_write_text(self.reports / f"{m.key}_top10.html",
                                     standalone_page(m.title, html, f"../css/{CSS_FILE}", m.description, m.product))
        atomic_write_text(self.archive / f"{m.key}_top10_{res.stamp}.html",
                          standalone_page(f"{m.title} {res.generated[:16]}", html, f"../../css/{CSS_FILE}",
                                          m.description, m.product))
        top = levels_frame(picks + still, self.now, macro)
        atomic_write_csv(top, self.reports / f"{m.key}_top10.csv")
        atomic_write_csv(top, self.archive / f"{m.key}_top10_{res.stamp}.csv")
        if not self.follow_mode:
            cand = candidates_frame(pool_rows)
            atomic_write_csv(cand, self.reports / f"{m.key}_candidates.csv")
            atomic_write_csv(cand, self.archive / f"{m.key}_candidates_{res.stamp}.csv")
        summary = {'model': m.key, 'generated': res.generated, 'kind': 'follow' if self.follow_mode else 'full',
                   'analyzed': len(pool_rows), 'failed': len(failed), 'universe': res.source or self.ctx.get('pool_source', ''),
                   'top10': res.picks, 'active_plans': len(book['active']),
                   'open_positions': sum(1 for p in book['active'].values() if p['status'] == 'OPEN'),
                   'closed_plans': len(book['closed']), 'pool': list(pool)}
        if self.macro is not None:
            summary['macro'] = self.macro.summary(self.now)
        if self.follow_mode:
            old = self.load_summary()
            summary['full_run'] = old.get('full_run') or old.get('generated')
        else:
            summary['full_run'] = res.generated
        atomic_write_text(self.reports / f"{m.key}_summary.json", json.dumps(clean_for_json(summary), indent=1))

    def save_rows(self, merge: bool = False) -> None:
        """Every analyzed row of this run (no bars), for the follow runs' pages."""
        rows = self.load_rows() if merge else {}
        rows.pop('_ctx', None)
        for t, r in self.result.rows.items():
            rows[t] = {k: v for k, v in r.items() if k not in ('_daily', '_news')}
        rows['_ctx'] = {k: v for k, v in self.ctx.items() if not k.startswith('_')}
        # internal (news fields, headlines): var/internal/..., never under the uploaded reports/ (an old public copy
        # from before is removed)
        public = self.reports / f"{self.model.key}_rows.json"
        atomic_write_text(internal_twin(public), json.dumps(clean_for_json(rows), default=str, allow_nan=False))
        if public.exists():
            public.unlink()

    def load_rows(self) -> dict:
        path = full_path(self.reports / f"{self.model.key}_rows.json")
        try:
            return json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return {}

    def load_summary(self) -> dict:
        try:
            return json.loads((self.reports / f"{self.model.key}_summary.json").read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return {}


class MacroHooks:
    """The macro events at the run's stages (osa_macro/hold.py; docs/automation/osa_macro.md): scoring (score_tilt:
    points <= 0 by sector group after a reading; shadow records them, on adds them to the Score) and the report (the
    macro line on every card and in a Macro column of the levels CSV files, and in the summary with the tilts; shadow
    and on alike). Built only for a core whose hold settings' macro block is enabled."""

    def __init__(self, mh, cfg):
        self.mh, self.cfg, self.mode = mh, cfg, mh.active(cfg)
        self.doc = mh.default_doc()
        self.tilts: dict = {}

    @staticmethod
    def naive(now):
        return et(now).tz_localize(None).to_pydatetime()

    def score(self, ticker: str, row: dict, now) -> None:
        tilt = self.mh.score_tilt(self.cfg, self.naive(now), row, self.doc)
        if tilt:
            self.tilts[ticker] = tilt
            if self.mode == 'on':
                row['Score'] = max(0.0, float(row['Score']) + tilt)

    def line(self, now) -> str:
        return self.mh.macro_line(self.naive(now), self.doc, kinds=tuple(self.cfg['kinds']))

    def summary(self, now) -> dict:
        return {'mode': self.mode, 'line': self.line(now), 'tilts': dict(sorted(self.tilts.items()))}


def macro_hooks(root: Path, key: str):
    """The run's macro hooks, or None (no macro block, disabled, or a bad block: logged): the default changes nothing."""
    path = Path(root) / 'trading' / f'hold_settings_{key}.json'
    try:
        block = (json.loads(path.read_text()) or {}).get('macro') if path.exists() else None
    except (OSError, ValueError, AttributeError) as error:
        log.warning("macro: %s not read (%s): no macro advice", path, error)
        return None
    if not block:
        return None
    import sys
    macro_py = str(Path(__file__).resolve().parents[2] / 'osa_macro')
    if macro_py not in sys.path:
        sys.path.insert(0, macro_py)
    from osa_macro import hold as mh
    try:
        cfg = mh.config({'macro': block})
    except mh.MacroConfigError as error:
        log.warning("macro: %s: no macro advice", error)
        return None
    return MacroHooks(mh, cfg) if mh.active(cfg) != 'off' else None


def levels_frame(items: list[tuple[dict | None, dict | None]], now, macro: str = '') -> pd.DataFrame:
    """One line per stock with its plan's levels, dates and warnings (the CSV files); with a macro line (MacroHooks.line)
    a last Macro column holds it on every line."""
    out = []
    for row, plan in items:
        if row is None and plan is None:
            continue
        ticker = row['Product'] if row else plan['product']
        price = row.get('Price') if row else (plan.get('meta') or {}).get('last_price')
        rec = {'Ticker': ticker, 'Name': (row or {}).get('Name') or (plan or {}).get('name', ''),
               'Score': (row or {}).get('Score'), 'Rating': (row or {}).get('Rating'), 'Price': price}
        if plan:
            status, todo = P.action(plan, price)
            rec.update({'Status': status, 'Action': todo, 'Issued': plan['issued'], 'Entry_Low': plan['entry_low'],
                        'Entry_High': plan['entry_high'], 'Entry_By': plan['entry_by'],
                        'Entry_Weight': plan['entry_weight'], 'Entered': plan['entered'],
                        'Average_Cost': P.average_cost(plan), 'Held': plan['held'], 'Stop': plan['current_stop'],
                        'Stop_Rule': plan['stop_rule'], 'Time_Stop': plan['time_stop'], 'Max_Hold': plan['max_hold'],
                        'Result_Pct': P.result(plan, price) if plan['status'] in P.ACTIVE else plan['result_pct']})
            for i, add in enumerate(plan['adds'], start=1):
                rec[f'Add_{i}'] = add['price']
                rec[f'Add_{i}_Weight'] = add['weight']
                rec[f'Add_{i}_Filled'] = add['filled']
            for i, t in enumerate(plan['targets'], start=1):
                rec[f'Sell_{i}'] = t['price']
                rec[f'Sell_{i}_Part'] = t['part']
                rec[f'Sell_{i}_ETA'] = t['eta']
                rec[f'Sell_{i}_Hit'] = t['hit']
            rec['Warnings'] = ' | '.join(f"{w['level']} since {w['since'][:16]}: {w['text']}"
                                         for w in plan['warnings'].values())
        for key in NEWS_COLUMNS:
            if row and key in row:
                rec[key] = row[key]
        out.append(rec)
    frame = pd.DataFrame(out)
    if macro and out:
        frame['Macro'] = macro
    return frame


def candidates_frame(rows: dict) -> pd.DataFrame:
    frame = pd.DataFrame([{k: v for k, v in r.items() if not k.startswith('_')} for r in rows.values()])
    if frame.empty:
        return frame
    frame = frame.sort_values(['Score', 'Product'], ascending=[False, True]).reset_index(drop=True)
    return frame.rename(columns={'Product': 'Ticker'})


def run(model: HoldModel, root: Path, provider, now=None, extra: list[str] = (), with_watchlists: bool = True,
        only_user: str | None = None) -> HoldResult:
    now = pd.Timestamp.now(tz='America/New_York') if now is None else now
    return Runner(model, root, provider, now).run(extra, with_watchlists, only_user)


def watchlist_rel_css(model_key: str) -> str:
    """From profiles/<user>/reports/<key>/ to screeners/<key>/css (the stand-alone watch list pages)."""
    return f"../../../../screeners/{model_key}/css/{CSS_FILE}"


def _news_reader():
    """osa_news.reader from python/osa_news (ImportError when it is not there)."""
    import sys
    news = Path(__file__).resolve().parents[2] / 'osa_news'
    if not news.is_dir():
        raise ImportError('python/osa_news not found')
    if str(news) not in sys.path:
        sys.path.insert(0, str(news))
    from osa_news import reader
    return reader
