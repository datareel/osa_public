# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The data feeds switch (paid / free) and the market reader routing, the Python twins of osa_prod's
cpp/osa_fetch/data_feeds.h and cpp/osa_trader/yahoo_child.h. The market reader is Python (alpaca_reader.py, the twin of
osa_prod's cpp/osa_market_reader: the same modes and answers, checked against osa_prod's recorded answers and its
binary in python/osa_sip/tests/test_market_reader_py.py), run in this process with yfinance as the backup.

The data feeds switch (one for every reader):

    paid  Alpaca SIP bars + Finviz Elite first (the market reader), yfinance as the backup
    free  yfinance first, Alpaca's free IEX feed as the backup (no Finviz Elite, no OPRA)

The mode is the first word of $OSA_DATA/flags/data_feeds that is not a comment ('#' to the end of a line): "paid" or
"free". A missing file, an empty one or any other word means paid (another word logs a WARNING). OSA_DATA_FEEDS=
paid|free in the environment overrides the file (tests). The file is read again when its modification time changes.

The router, run(args, limit, yfinance):

    reader    alpaca_reader.dispatch(ARGS...) in this process, within the time limit (a ChildError "<Type>: <message>"
              on a failure; an empty answer is a DataError). Asked only with OSA_MARKET_READER=on (default off in
              osa_public) and a reader key in the environment; else FileNotFoundError, no pause
    yfinance  a callable(args, limit) -> the same JSON shape, run in this process (DEV has no yfinance child)

paid = the reader first, yfinance the backup; free = yfinance first, the reader (Alpaca IEX) the backup. The first
child gets 40 % of the time when it is the reader and yfinance follows (yfinance first: 60 %), the backup the rest. A
reader time-out or request failure writes <var>/osa_market_reader/reader_failing: for 5 minutes yfinance goes first,
and the reader's first good answer removes the file. OSA_YAHOO_CHILD_SOURCE=reader|yfinance forces one child (tests).
The multi-symbol modes (news_runner_bars, news_daily, hold_history) ask the backup for the symbols the first answer
lacks; the info modes (yahoo_info, news_info, engine_info) fill, once, the required keys the first answer lacks from the
backup (yahoo_child.h). Keys come from the environment only (never on a command line or in a log).
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import threading
import time

log = logging.getLogger('get_market_data.market_reader')

MODES = ('paid', 'free')
READER_PAUSE = 300.0
READER_SHARE, YFINANCE_SHARE = 0.4, 0.6
_TICKER = re.compile(r'^[A-Za-z0-9.\-^=]+$')


# ------------------------------------------------------------------------------------------------- data feeds
def data_dir(env=None) -> str:
    """$OSA_CORE_MAIN_DATA, $OSA_DATA, $OSAdata, else ~/osa_data (data_feeds.h data_dir)."""
    env = os.environ if env is None else env
    for n in ('OSA_CORE_MAIN_DATA', 'OSA_DATA', 'OSAdata'):
        if env.get(n):
            return env[n]
    return os.path.join(env.get('HOME') or os.path.expanduser('~'), 'osa_data')


def read_mode_full(data: str | None = None, env=None) -> tuple[str, str, str]:
    """(mode, where it came from, an unrecognised word or '') read fresh."""
    env = os.environ if env is None else env
    e = env.get('OSA_DATA_FEEDS')
    if e is not None:
        m = e.strip().lower()
        if m in MODES:
            return m, 'OSA_DATA_FEEDS', ''
        if e:
            return 'paid', 'OSA_DATA_FEEDS', e
    path = os.path.join(data or data_dir(env), 'flags', 'data_feeds')
    try:
        with open(path, encoding='utf-8', errors='replace') as fh:
            for line in fh:
                words = line.split('#', 1)[0].split()
                if words:
                    m = words[0].lower()
                    return (m, path, '') if m in MODES else ('paid', path, words[0])
    except OSError:
        return 'paid', f"no {path}", ''
    return 'paid', f"{path} (empty)", ''


_mode_lock = threading.Lock()
_mode_state: dict = {'got': '', 'file': '', 'mtime': -2}


def mode(data: str | None = None) -> str:
    """The mode of this process: read at the first call and again whenever the flag file changes; an INFO line the
    first time and at every change, a WARNING for a word that is not a mode (OSA_DATA_FEEDS_LOG=0: no lines)."""
    data = data or data_dir()
    path = os.path.join(data, 'flags', 'data_feeds')
    try:
        mt = os.stat(path).st_mtime
    except OSError:
        mt = -1
    with _mode_lock:
        st = _mode_state
        env_word = os.environ.get('OSA_DATA_FEEDS')
        if not st['got'] or mt != st['mtime'] or path != st['file'] or env_word != st.get('env'):
            m, src, bad = read_mode_full(data)
            quiet = os.environ.get('OSA_DATA_FEEDS_LOG') == '0'
            if not quiet and bad:
                log.warning("data_feeds: '%s' in %s is not paid or free: paid", bad, src)
            if not quiet and m != st['got']:
                log.info("data_feeds: %s (%s)", m, src)
            st.update(got=m, file=path, mtime=mt, env=env_word)
        return st['got']


def free_mode() -> bool:
    return mode() == 'free'


def stock_feed(paid_feed: str = 'sip') -> str:
    """The Alpaca stock bars feed of the mode: the caller's feed in paid mode, iex in free mode."""
    return 'iex' if free_mode() else paid_feed


# ------------------------------------------------------------------------------------------------- the children
class ChildError(Exception):
    """A failure with Python's exception class name (the reader's '<Type>: <message>')."""

    def __init__(self, type_: str, message: str):
        super().__init__(message)
        self.type = type_

    def __str__(self):
        return f"{self.type}: {self.args[0] if self.args else ''}"


def is_ticker(symbol: str) -> bool:
    """A symbol safe to pass to a child (letters, digits, . - ^ =); anything else is refused before the call."""
    return bool(symbol) and bool(_TICKER.match(str(symbol)))


def reader_off(env=None) -> bool:
    """The reader is asked only with OSA_MARKET_READER=on (opt-in, a dev / parity run). Off by default in osa_public:
    before 11/23/2026 public never had the reader built, so every read went to yfinance; the reader downloads from
    Alpaca / Finviz Elite (osa_prod is the primary download, ~/osa_data/flags) and writes <var>/osa_market_reader
    (finviz_info.csv, reader_failing), which osa_prod's reader reads too."""
    env = os.environ if env is None else env
    return (env.get('OSA_MARKET_READER') or '').strip().lower() not in ('on', '1', 'yes')


def has_keys(env=None) -> bool:
    """Any reader key in the environment (or a replay folder): without one the reader is not asked, as when it was
    not built - no reader_failing pause (that file is the node's, osa_prod's reader reads it too)."""
    env = os.environ if env is None else env
    alpaca = (env.get('APCA_API_KEY_ID') or '').strip() and (env.get('APCA_API_SECRET_KEY') or '').strip()
    return bool(alpaca or (env.get('FINVIZ_AUTH_TOKEN') or '').strip() or env.get('OSA_MARKET_READER_REPLAY'))


def reader_available() -> bool:
    return not reader_off() and has_keys()


def parse_answer(text: str, who: str) -> dict:
    line = (text or '').strip().splitlines()
    try:
        doc = json.loads(line[0]) if line else None     # json.loads takes NaN / Infinity as Python does
    except ValueError:
        doc = None
    if not isinstance(doc, dict):
        raise ChildError('RuntimeError', f"the {who} child answered no JSON")
    if 'error' in doc:
        e = str(doc['error'])
        t, sep, m = e.partition(': ')
        raise ChildError(t, m) if sep else ChildError('RuntimeError', e)
    return doc


def run_reader(args: list, limit: float, dispatch=None) -> dict:
    """The market reader (alpaca_reader.py, Alpaca + Finviz Elite) in this process, told its deadline: no retry it has
    no time for, and no answer past the limit (TimeoutError)."""
    for a in args[1:2]:
        if not is_ticker(a):
            raise ChildError('ValueError', f"not a ticker: {a!r}")
    if reader_off():
        raise ChildError('FileNotFoundError', 'the market reader is off (OSA_MARKET_READER is not on)')
    if not has_keys():
        raise ChildError('FileNotFoundError', 'the market reader has no keys in the environment (APCA_API_KEY_ID / '
                                              'APCA_API_SECRET_KEY, FINVIZ_AUTH_TOKEN): yfinance answers')
    if dispatch is None:
        from . import alpaca_reader
        dispatch = alpaca_reader.dispatch
    deadline = time.time() + limit
    args = [str(a) for a in args]

    def go():
        from . import alpaca_reader
        try:
            return dispatch(args, deadline)
        except alpaca_reader.ReaderError as e:
            raise ChildError(e.type, str(e)[:200]) from None

    return bounded(go, max(limit, 0.5), 'market reader')


def bounded(fn, limit: float, what: str = 'yfinance'):
    """fn() with a time limit on a daemon thread (yfinance has none of its own); TimeoutError past it."""
    box: dict = {}

    def go():
        try:
            box['v'] = fn()
        except BaseException as e:      # noqa: BLE001 - handed back to the caller
            box['e'] = e

    t = threading.Thread(target=go, daemon=True, name=f'bounded-{what}')
    t.start()
    t.join(max(limit, 0.1))
    if t.is_alive():
        raise ChildError('TimeoutError', f"the {what} child did not answer within {int(limit)}s")
    if 'e' in box:
        e = box['e']
        if isinstance(e, ChildError):
            raise e
        raise ChildError(type(e).__name__, str(e)[:300])
    return box.get('v')


# ------------------------------------------------------------------------------------------------- reader failing
def state_dir() -> str:
    v = os.environ.get('OSAvar')
    return os.path.join(v if v else os.path.join(data_dir(), 'var'), 'osa_market_reader')


def pause_file() -> str:
    return os.path.join(state_dir(), 'reader_failing')


def reader_paused() -> bool:
    try:
        return time.time() - os.stat(pause_file()).st_mtime < READER_PAUSE
    except OSError:
        return False


def pausing_error(e: ChildError) -> bool:
    return e.type in ('TimeoutError', 'FetchError', 'JSONDecodeError', 'RuntimeError')


def set_reader_paused(on: bool) -> None:
    p = pause_file()
    try:
        if not on:
            os.unlink(p)
            return
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = f"{p}.{os.getpid()}.tmp"
        with open(tmp, 'w') as fh:
            fh.write(f"{int(time.time())}\n")
        os.replace(tmp, p)
    except OSError:
        pass


def source_order() -> list:
    forced = os.environ.get('OSA_YAHOO_CHILD_SOURCE', '')
    if forced in ('reader', 'yfinance'):
        return [forced]
    if mode() == 'free' or reader_paused():
        return ['yfinance', 'reader']
    return ['reader', 'yfinance']


def symbols_from(m: str) -> int:
    """The multi-symbol modes: the index of the first symbol argument (0: not one)."""
    return 1 if m == 'news_runner_bars' else 4 if m in ('news_daily', 'hold_history') else 0


def missing_symbols(args: list, doc: dict) -> list:
    k = symbols_from(args[0] if args else '')
    if not k:
        return []
    b = doc.get('bars') if isinstance(doc, dict) else None
    out = []
    for s in args[k:]:
        if (not isinstance(b, dict) or s not in b) and s not in out:
            out.append(s)
    return out


# ------------------------------------------------------------------------------------------------- info modes
# the keys an info answer should have (yahoo_child.h required_keys): the backup fills the missing ones once. The split
# keys of yahoo_info are optional (filled when the backup is asked anyway). news_info's slow key (operatingCashflow,
# PROD's 7 day fill record) is the news stack's, not read here.
INFO_REQUIRED = {
    'yahoo_info': ('Market_Cap', 'Float_Shares', 'Shares_Outstanding', 'High_52W', 'EPS_TTM', 'Country', 'Volume',
                   'Avg_Volume_3M', 'Price_To_Book', 'Price_Now'),
    'news_info': ('totalCash', 'floatShares', 'shortPercentOfFloat', 'marketCap', 'averageVolume', 'sharesOutstanding',
                  'sector', 'industry', 'fullTimeEmployees'),
    'engine_info': ('floatShares', 'sharesShort', 'shortPercentOfFloat', 'shortRatio', 'marketCap', 'longName',
                    'shortName', 'sector', 'industry'),
}
# the fields of each mode's answer (osa_prod python/osa_yahoo/yahoo_child.py: news_info INFO_KEYS, ENGINE_INFO_FIELDS)
INFO_FIELDS = {
    'news_info': ('totalCash', 'operatingCashflow', 'floatShares', 'shortPercentOfFloat', 'marketCap', 'averageVolume',
                  'sharesOutstanding', 'sector', 'industry', 'fullTimeEmployees'),
    'engine_info': INFO_REQUIRED['engine_info'],
}


def info_field(m: str) -> str:
    return 'fund' if m == 'yahoo_info' else 'info'


def missing_keys(keys, m: str, doc: dict) -> list:
    d = doc.get(info_field(m)) if isinstance(doc, dict) else None
    return [k for k in keys if not isinstance(d, dict) or d.get(k) is None]


def pick_info(info: dict, m: str) -> dict:
    """A yfinance Ticker.info as the mode's answer: {'info': {field: value}} of the fields that are set."""
    info = info or {}
    return {'info': {k: info[k] for k in INFO_FIELDS[m] if info.get(k) is not None}}


def fill_info(m: str, args: list, doc: dict, other: str, ask) -> str:
    """The required keys the first answer lacks from one backup answer (ask() -> its doc, None: no time); the log
    words. yahoo_info: ok / note follow the filled answer."""
    fld = info_field(m)
    if not isinstance(doc.get(fld), dict):
        doc[fld] = {}
    how = ''
    need = missing_keys(INFO_REQUIRED[m], m, doc)
    if need and other:
        try:
            more = ask()
            if more is not None:
                mm = more.get(fld) if isinstance(more, dict) else None
                mm = mm if isinstance(mm, dict) else {}
                filled = []
                for k in need:
                    if mm.get(k) is not None:
                        doc[fld][k] = mm[k]
                        filled.append(k)
                if m == 'yahoo_info':
                    for k in ('Last_Split_Factor', 'Last_Split_Date'):
                        if k not in doc[fld] and mm.get(k) is not None:
                            doc[fld][k] = mm[k]
                            filled.append(k)
                how = f", {other} filled " + (' '.join(filled) if filled else 'nothing')
        except ChildError as e:
            how = f" ({other} for the missing keys failed: {e.type})"
    if m == 'yahoo_info':
        doc['ok'] = bool(doc[fld])
        if doc[fld]:
            doc.pop('note', None)
    return how


_notes_quiet: set = set()


def note(line: str) -> None:
    if os.environ.get('OSA_YAHOO_CHILD_LOG') == '0':
        return
    log.info("yahoo_child: %s", line)


def run(args: list, limit: float = 60, yfinance=None, reader=None) -> dict:
    """MODE ARGS... -> the first good answer (the backup in the time left). yfinance(args, limit) answers the reader's
    JSON shape (None: no yfinance side). ChildError when every child failed (yfinance's error when it ran)."""
    args = [str(a) for a in args]
    m = args[0] if args else ''
    what = m + (f" {args[1]}" if len(args) > 1 else '')
    order = [s for s in source_order() if s == 'reader' or yfinance is not None]
    reader = reader or run_reader

    def child(src, a, lim):
        if src == 'reader':
            return reader(a, lim)
        return bounded(lambda: yfinance(a, lim), lim)

    t0 = time.monotonic()
    left = lambda: limit - (time.monotonic() - t0)     # noqa: E731
    errs: dict = {}
    for i, src in enumerate(order):
        backup_left = i + 1 < len(order)
        if left() <= 0.5:
            break
        budget = max((READER_SHARE if src == 'reader' else YFINANCE_SHARE) * limit, 1.0) if backup_left else left()
        budget = min(budget, left())
        try:
            doc = child(src, args, budget)
            if not isinstance(doc, dict):
                raise ChildError('DataError', f"the {src} child gave no answer")
        except ChildError as e:
            quiet = e.type == 'FileNotFoundError' and src in _notes_quiet
            if not quiet:
                note(f"{what}: {src} failed ({e.type}: {str(e.args[0] if e.args else '')[:120]})"
                     + (", trying the backup" if backup_left else ''))
            if e.type == 'FileNotFoundError':
                _notes_quiet.add(src)       # the reader off: said once a process
            errs[src] = e
            if src == 'reader' and pausing_error(e) and not os.environ.get('OSA_YAHOO_CHILD_SOURCE'):
                set_reader_paused(True)
            continue
        if src == 'reader' and reader_paused():
            set_reader_paused(False)
        if src == 'yfinance':
            doc.setdefault('source', 'yfinance')
        other = order[i + 1] if backup_left else ''
        how = f"{src} answered"
        miss = missing_symbols(args, doc)
        if miss and other and left() > 0.5:
            a2 = args[:symbols_from(m)] + miss
            try:
                more = child(other, a2, left())
                got = []
                for k, v in ((more or {}).get('bars') or {}).items():
                    doc.setdefault('bars', {})[k] = v
                    got.append(k)
                for f in (more or {}).get('failed') or []:
                    doc.setdefault('failed', []).append(f)
                how += f", {other} for " + (' '.join(got) if got else 'none of the missing')
            except ChildError as e:
                how += f" ({other} for the missing symbols failed: {e.type})"
            still = missing_symbols(args, doc)
            if still:
                doc['missing'] = still
            else:
                doc.pop('missing', None)
        elif symbols_from(m) and 'missing' in doc and not miss:
            doc.pop('missing', None)
        if m in INFO_REQUIRED:          # info modes: the required keys the first answer lacks, once from the backup
            how += fill_info(m, args, doc, other, lambda: child(other, args, left()) if left() > 0.5 else None)
        note(f"{what}: {how}")
        return doc
    if 'yfinance' in errs:
        raise errs['yfinance']
    if 'reader' in errs:
        raise errs['reader']
    raise ChildError('TimeoutError', f"no market data child answered within {int(limit)}s")


# ------------------------------------------------------------------------------------------------- bars helpers
def clean_rows(rows) -> list:
    """[[t, o, h, l, c, v]] with a null / NaN price skipped and a null / NaN volume 0 (PROD's day bars check)."""
    out = []
    for r in rows or []:
        if not isinstance(r, (list, tuple)) or len(r) < 6:
            continue
        try:
            vals = [float(x) for x in r[:5]]
        except (TypeError, ValueError):
            continue
        if any(math.isnan(x) or math.isinf(x) for x in vals):
            continue
        try:
            v = float(r[5])
        except (TypeError, ValueError):
            v = 0.0
        out.append([*vals, 0 if v != v else int(v)])
    return out


__all__ = ['ChildError', 'MODES', 'bounded', 'clean_rows', 'data_dir', 'free_mode', 'is_ticker', 'mode',
           'read_mode_full', 'reader_available', 'reader_off', 'reader_paused', 'run', 'run_reader', 'source_order', 'stock_feed']
