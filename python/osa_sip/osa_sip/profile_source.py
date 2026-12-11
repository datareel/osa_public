# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The SIP run's profile fields (ticker.info: company, sector, industry, market cap, float, short float, short ratio,
the earnings time) from Finviz Elite in place of Yahoo (design rule 2026-11-03: "All the data should be coming from finiz
elite and Alpaca"; "Yahoo is just a fall back"). Behind a switch, OFF by default:

    settings profile_source = 'yahoo' (default, as before) | 'finviz'     (--profile-source)
    OSA_SIP_PROFILE=yahoo|finviz in the environment overrides the setting (emergency / tests)

With 'finviz', FinvizProfileProvider answers ticker(symbol).info from one Finviz Elite export, the 'profile' table
(v=152, c=1,2,3,4,6,25,30,31,68: Ticker, Company, Sector, Industry, Market Cap, Shares Float, Short Float, Short
Ratio, Earnings Date e.g. "11/5/2026 4:30:00 PM", US Eastern), downloaded wide (profile_avg_volume
Any: no average volume floor; profile_exchanges ALL: one export of every listing, Cboe too; every country: the SIP
picks are often under the universe's Over 2M floor, and DUOG, YDKG (under 50K) and COHX, EOSU, COHH (Cboe) were missing
on 11/04) and reused within finviz_max_age
hours like the universe tables (its own file name: the universe never reads it). A symbol not in it (an index, an
OTC name) gets Yahoo's info, the fallback. Yahoo info fields with no
Finviz twin: sharesShort (the run reads it only when the short % is missing, which Finviz gives).

The scores move a little when it is switched on: Finviz and Yahoo update float and short data on different days.
"""

from __future__ import annotations

import datetime
import logging
import math
import os

import pandas as pd

log = logging.getLogger('osa_sip.profile_source')

PROFILE_TABLES = ('profile',)
ET = 'America/New_York'


def mode(settings=None, env=None, paths=None) -> str:
    """OSA_SIP_PROFILE, else the file <data>/var/osa_sip_run_cpp/profile.<core> (one word: finviz or yahoo; the switch
    without a restart), else the setting profile_source, else 'yahoo'."""
    env = os.environ if env is None else env
    m = (env.get('OSA_SIP_PROFILE') or '').strip().lower()
    if not m and getattr(paths, 'root', None) is not None:
        from pathlib import Path
        try:
            m = (Path(paths.root) / 'var' / 'osa_sip_run_cpp' / f"profile.{env.get('OSA_CORE') or 'public'}") \
                .read_text().strip().lower()
        except OSError:
            m = ''
    m = m or (getattr(settings, 'profile_source', '') or 'yahoo').strip().lower()
    return m if m in ('yahoo', 'finviz') else 'yahoo'


def _num(v):
    from .universe import parse_number
    x = parse_number(v)
    return None if x is None or (isinstance(x, float) and math.isnan(x)) else float(x)


def earnings_epoch(text) -> int | None:
    """'11/5/2026 4:30:00 PM' (US Eastern) -> UTC seconds; None when blank or unreadable."""
    text = text.strip() if isinstance(text, str) else ''

    if not text or text in ('-', 'nan'):
        return None
    for fmt in ('%m/%d/%Y %I:%M:%S %p', '%m/%d/%Y'):
        try:
            t = datetime.datetime.strptime(text, fmt)
        except ValueError:
            continue
        return int(pd.Timestamp(t).tz_localize(ET).timestamp())
    return None


def info_row(row: dict) -> dict:
    """One ticker's Finviz table fields in Yahoo info's names (blank fields left out, as Yahoo leaves them out)."""
    def txt(v):
        return v.strip() if isinstance(v, str) else ''
    out = {}
    company = txt(row.get('Company'))
    if company:
        out['longName'] = out['shortName'] = company
    for key, col in (('sector', 'Sector'), ('industry', 'Industry')):
        v = txt(row.get(col))
        if v:
            out[key] = v
    for key, col in (('marketCap', 'Market Cap'), ('floatShares', 'Shares Float'), ('shortPercentOfFloat', 'Short Float'),
                     ('shortRatio', 'Short Ratio')):
        v = _num(row.get(col))
        if v is not None:
            out[key] = v
    e = earnings_epoch(row.get('Earnings Date'))
    if e is not None:
        out['earningsTimestamp'] = e
    if out:
        out['profileSource'] = 'finviz'
    return out


def wide_on(paths, env=None) -> bool:
    """The widened profile export (no average volume floor, every exchange in one request: Cboe listings and sub-50K
    volume names too; 11/04 DUOG, YDKG, COHX, EOSU, COHH). ON (design rule 11/07, "Widen the Finviz profile"):
    OSA_SIP_PROFILE_WIDE=on|off wins, else the file <data>/var/osa_sip_run_cpp/profile_wide.off turns it off
    (rollback: touch it; the old Over 50K, three-exchange export)."""
    import os
    from pathlib import Path
    env = os.environ if env is None else env
    v = env.get('OSA_SIP_PROFILE_WIDE', '').strip().lower()
    if v in ('on', '1', 'yes', 'off', '0', 'no'):
        return v in ('on', '1', 'yes')
    try:
        return not (Path(paths.root) / 'var' / 'osa_sip_run_cpp' / 'profile_wide.off').exists()
    except (AttributeError, TypeError):
        return True


PROFILE_MIN_ROWS = 5000      # a profile table under this many rows is a failed download (the wide export: ~11,800;
                             # the narrow Over 50K one ~6,800); OSA_SIP_PROFILE_MIN_ROWS overrides (tests)
STATE_FILE = ('var', 'osa_sip_run_cpp', 'profile_state.json')   # the last download (osa_ctl / proc_check read it)


def min_rows(settings=None, env=None) -> int:
    env = os.environ if env is None else env
    try:
        return int(env.get('OSA_SIP_PROFILE_MIN_ROWS') or getattr(settings, 'profile_min_rows', 0) or PROFILE_MIN_ROWS)
    except ValueError:
        return PROFILE_MIN_ROWS


def table_rows(path) -> int:
    """Data rows of a saved table (0 when unreadable)."""
    try:
        with open(path, 'rb') as h:
            return max(0, sum(1 for line in h if line.strip()) - 1)
    except OSError:
        return 0


def _write_state(paths, doc: dict) -> None:
    import json
    from pathlib import Path
    try:
        path = Path(paths.root).joinpath(*STATE_FILE)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(doc, indent=1, default=str))
        os.replace(tmp, path)
    except (OSError, AttributeError, TypeError) as error:
        log.warning("Finviz profile: state not written (%s)", error)


def download(settings, paths, downloader, missing, fresh) -> dict:
    """Downloads the missing profile tables: the widened export when it is on, and when that gives no table or fewer
    than min_rows rows (11/07: the script refused --avg-volume Any, the profile was '0 tickers' and the C++ run
    published with no profile fields), the narrow export in the same run. ERROR lines for each failure; the outcome
    is written to var/osa_sip_run_cpp/profile_state.json."""
    import dataclasses
    import time as _time
    floor = min_rows(settings)
    on = wide_on(paths)                     # the widened export (no volume floor, every exchange): the owner's switch
    tries = (['wide', 'narrow'] if on else ['narrow'])
    state = {'at': _time.time(), 'wide_on': on, 'min_rows': floor, 'tries': []}
    for kind in tries:
        if kind == 'wide':
            over = dict(finviz_avg_volume='Any', finviz_exchanges='ALL', finviz_countries='all')
        else:
            over = dict(finviz_avg_volume=getattr(settings, 'profile_avg_volume', 'Over 50K'),
                        finviz_exchanges=getattr(settings, 'profile_exchanges', ''), finviz_countries='all')
        s = dataclasses.replace(settings, **over) if dataclasses.is_dataclass(settings) else settings
        before = fresh(missing[0])
        rc, error = None, ''
        try:
            rc = downloader(missing, s, paths)
        except Exception as e:         # noqa: BLE001 - the narrow export, then Yahoo, are the fallbacks
            error = f"{type(e).__name__}: {e}"
        path = fresh(missing[0])
        new = path is not None and path != before
        rows = table_rows(path) if new else 0
        state['tries'].append({'kind': kind, 'rc': rc, 'error': error, 'file': str(path) if new else '', 'rows': rows})
        if new and rows >= floor:
            state.update(ok=True, kind=kind, file=str(path), rows=rows)
            if kind == 'narrow' and on:
                log.error("Finviz profile: the widened export failed; the narrow export gave %d rows (fallback)", rows)
            _write_state(paths, state)
            return state
        log.error("Finviz profile: the %s export gave %s (exit %s%s)%s", kind,
                  f"{rows} rows, under {floor}" if new else 'no table', rc, f", {error}" if error else '',
                  ': trying the narrow export' if kind == 'wide' else '')
    last = state['tries'][-1]
    state.update(ok=False, kind=last['kind'], file=last['file'], rows=last['rows'])
    log.error("Finviz profile: every export failed (%s): profile fields come from the fallback feeds only",
              ', '.join(f"{t['kind']} {t['rows']} rows" for t in state['tries']))
    _write_state(paths, state)
    return state


def download_blocked(settings, downloader=None, allow=True) -> str:
    """Why this process must not download the profile table ('' = it may). The profile table exists only in the
    Elite CSV export: without a token run_finviz_script picks the free finvizfinance script, which has no profile
    table ("Unknown table type: profile", exit 64; 11/09 00:22:57 the core engine feeder, started by osa_update.sh
    start without the keys, did that and wrote a failed profile_state.json). The token's value is never logged."""
    if not allow:
        return 'a reader only (the SIP runs download the profile table)'
    if downloader is None and not getattr(settings, 'finviz_auth', ''):
        return 'no Finviz Elite token in this process (FINVIZ_AUTH_TOKEN; cron loads automate/osa_keys.sh)'
    return ''


def load_tables(settings, paths, downloader=None, now=None, allow_download=True) -> dict:
    """{ticker: info} from the newest fresh profile table (a missing or too small one downloaded once, as the
    universe does; see download). No download, and profile_state.json left alone, when download_blocked says so
    (allow_download False: a long-lived reader such as the core engine feeder; or no Elite token)."""
    import time
    from .universe import latest_finviz_file, run_finviz_script
    now = now or time.time()
    blocked = download_blocked(settings, downloader, allow_download)
    downloader = downloader or run_finviz_script

    def fresh(t):
        return latest_finviz_file(paths.market_data, t, settings.finviz_max_age, max(now, time.time()))
    # a fresh table with no rows (a failed export saved as a header only) counts as missing
    missing = [t for t in PROFILE_TABLES if fresh(t) is None or table_rows(fresh(t)) == 0]
    if missing and blocked:
        log.warning("Finviz profile: no fresh %s table and no download here: %s", ', '.join(missing), blocked)
    elif missing:
        download(settings, paths, downloader, missing, fresh)
    rows: dict = {}
    for t in PROFILE_TABLES:
        path = fresh(t)
        if path is None:
            log.error("Finviz profile: no %s table in the last %g hours", t, settings.finviz_max_age)
            continue
        try:
            df = pd.read_csv(path, keep_default_na=False, na_values=[''], dtype=str)
        except Exception as error:         # noqa: BLE001
            log.error("Finviz profile: could not read %s: %s", path.name, error)
            continue
        if 'Ticker' not in df.columns:
            log.error("Finviz profile: %s has no Ticker column", path.name)
            continue
        for rec in df.to_dict('records'):
            sym = str(rec.get('Ticker') or '').strip().upper()
            if sym:
                rows.setdefault(sym, {}).update({k: v for k, v in rec.items() if k not in rows.get(sym, {})})
    return {s: info_row(r) for s, r in rows.items()}


class ProfileTicker:
    def __init__(self, ticker, symbol: str, owner: 'FinvizProfileProvider'):
        self._ticker, self._symbol, self._owner = ticker, symbol, owner

    def __getattr__(self, name):
        if name == 'info':
            return self._owner.info(self._symbol, self._ticker)
        return getattr(self._ticker, name)


class FinvizProfileProvider:
    """Wraps the market data provider: ticker(symbol).info from the Finviz tables, Yahoo's for the rest."""

    def __init__(self, provider, settings, paths, downloader=None, tables: dict | None = None,
                 allow_download: bool = True):
        self._provider, self._settings, self._paths, self._downloader = provider, settings, paths, downloader
        self._tables = tables
        self._allow_download = allow_download
        self.profile_hits = {'finviz': 0, 'yahoo': 0}

    def __getattr__(self, name):
        return getattr(self._provider, name)

    def tables(self) -> dict:
        if self._tables is None:
            self._tables = load_tables(self._settings, self._paths, self._downloader,
                                       allow_download=self._allow_download)
            self._table_file = self.newest_file()
            n = len(self._tables)
            (log.info if n >= min_rows(self._settings) else log.error)("Finviz profile: %d tickers", n)
        return self._tables

    def newest_file(self):
        """The newest fresh profile table on disk (None when there is none)."""
        from .universe import latest_finviz_file
        try:
            return latest_finviz_file(self._paths.market_data, PROFILE_TABLES[0], self._settings.finviz_max_age)
        except Exception:      # noqa: BLE001
            return None

    def refresh(self) -> bool:
        """For a long-lived provider (the core engine's feeder; a SIP run builds its own each run): reload the
        tables when a newer one is on disk (the SIP runs save one about every 30 minutes). True when reloaded."""
        if self._tables is None:
            self.tables()
            return True
        newest = self.newest_file()
        if newest is None or newest == getattr(self, '_table_file', None):
            return False
        self._tables = None
        self.tables()
        return True

    def ticker(self, symbol):
        return ProfileTicker(self._provider.ticker(symbol), symbol, self)

    def info(self, symbol: str, ticker):
        row = self.tables().get(str(symbol).upper())
        if row:
            self.profile_hits['finviz'] += 1
            return dict(row)
        self.profile_hits['yahoo'] += 1
        return ticker.info


def wrap(provider, settings, paths, allow_download=True):
    """The provider, wrapped for Finviz profile fields when the switch is on. allow_download False: read the newest
    saved table only (the core engine feeder)."""
    if mode(settings, paths=paths) != 'finviz':
        return provider
    log.info("profile fields: Finviz Elite (Yahoo for tickers not in the tables)%s",
             '' if allow_download else '; reads the saved tables only')
    return FinvizProfileProvider(provider, settings, paths, allow_download=allow_download)
