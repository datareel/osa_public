# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The trading journal's scorer (the cockpit window, cpp/osa_cockpit, shows what it writes): how every stock a trader
refused did afterwards, a scorecard of the trader's rules from that, and the session list picks the traders missed
with why.

Reads (never writes) the trader ledgers of every account - production trading/<api>/<mode>/<day>.jsonl, the night
ledger trading/<api>/paper/night/<day>.jsonl and each dev core's cores/<name>/trading/<api>/<mode>/<day>.jsonl (DEV's
cores/, $OSA_DEV_DATA/cores, 12/04/2026: never production's <main>/cores) -
and screeners/sip/validation/sip_session_scores.json; prices are Alpaca SIP minute bars (osa_news.bars, the
market data key), fetched once a finished day and kept in the bar cache.

Writes $OSAvar/osa_monitor/journal/ (the working copy, node only) and PUBLISHES each changed result file to
$OSA_DATA/db/journal/ (install 2026-11-02n: var is processing space, db/ is backed up and DRCM mirrored; one file at
a time, tmp + fsync + rename: osa_news.datapaths.publish_file): refusals/, missed/ and scorecard.json. The bar cache
stays in var.
DEV (osa_public, 12/04/2026): the working copy and the bar cache are DEV's, $OSA_DEV_DATA/var/osa_monitor/journal,
never the main root's var (production's); results are published only to DEV's standalone copy of db/journal
(python/osa_devdb.py, flags/dev_databases 'standalone journal'), else not at all (production's db/journal is read
only). Every write (the results, the bar cache, a publish) is checked with osa_devdb.check_dev_write first: a path
outside $OSA_DEV_DATA raises DevWriteRefused. The loss review (loss_review.py, run here) writes DEV's
$OSA_DEV_DATA/journal/losses (losses_dir), never the main root's journal/losses (production's osa_ingest follows it).
Readers (the cockpit, osamon journal_model.cpp) read db/journal, else the var copy (read_dir()); a
finished day missing from var (a new node, a failover) is read back from db/journal instead of scored again.
    refusals/<day>.json   each refusal (the first of an account, ticker and rule in a day) with its follow-up:
                          the price at the refusal, the best / worst / last move after it, and whether a trade
                          taken there would have hit its target before its stop. The levels (levels_from): the
                          trader's own (entry lines), else the list row's (the newest archived list with the ticker
                          written before the refusal: Stop_Exit, the first of Sell_Target_1 / 2 over the price),
                          else a volatility range (the 5 minute ATR 14 before the refusal: target ATR_TARGET_MULT x,
                          stop ATR_STOP_MULT x, never inside +5 % / -3 %), else +5 % / -3 % (11/05 P5: the fixed
                          bracket scored LABT +72 % as "saved"). 'default_bracket': the old +5 % / -3 % result for
                          comparison; 'trail': a buy at the price sold on 2 5 minute closes under the EMA9, the
                          stop or the last bar (exit_pct)
    missed/<day>.json     the session list picks no account entered, with the list's own outcome and the reasons
                          the traders gave for each
    scorecard.json        per rule over the days: refusals, how many it saved (would have lost), cost (would have
                          won), average moves; and per day. 'shadow': the fuel-left shadow fields of the entry lines
                          (vwap_ext_gt8, full_size_after_peak; shadow only, they never refuse) per day and to date:
                          n flagged, % of the flagged that lost, P&L of the flagged vs the unflagged; the Alpaca SIP
                          tape shadow fields (broker/depth.py SCORED) the same way. Nothing from the Webull order
                          book (non-display: old depth_sample / depth_wall lines and book fields are ignored);
                          'graduation': the china_timing core's report (broker/china_timing.graduation): n trades of
                          its entry filter (entry_type china_timing), win rate, expectancy after slippage, the bar
                          (n >= 100, win >= 90 %, expectancy > 0) and graduated yes / no; also in its group.
                          'quota': the personal core's per-session quota (broker/personal_quota.scorecard): its round
                          trips split by session (pre / regular / post) and forced vs organic: n, win rate, P&L,
                          expectancy; also in its group
    bars/<day>.json       the bar cache of finished days
Internal only: nothing here is uploaded to the website.
"""

from __future__ import annotations

import datetime
import json
import os
import re
import sys
import time
from pathlib import Path

FIRST_DAY = '2026-10-26'           # the journal's backfill start (the first paper trading week)
DEFAULT_TARGET_PCT = 5.0
DEFAULT_STOP_PCT = 3.0
ATR_TARGET_MULT = 2.5              # no list levels: the target this many 5 minute ATRs over the price ...
ATR_STOP_MULT = 1.5                # ... and the stop this many under it (never inside the default bracket)
TRAIL_CLOSES = 2                   # the trailing alternative: out on this many 5m closes in a row under the EMA9
OPEN_MOVE_PCT = 2.0                # a refusal whose trade hit neither: cost / saved past this move, else flat
MODES = ('paper', 'live', 'dry_run', 'virtual')

# The trader's refusal reasons as rules: (id, label, pattern), the first that matches. Capacity rules (cash,
# positions, exposure) refuse good and bad picks alike; the others judge the stock.
RULES = [
    ('china_timing', 'China timing entry filter', r'^china_timing'),
    ('personal_quota', 'personal quota (news basis / session caps)', r'^personal_quota'),
    ('runner', 'Runner rule', r'runner'),
    ('news_gate', 'News gate (bad news)', r'^news gate'),
    ('news_only', 'News-only sessions', r'^news_only'),
    ('direction', 'Daily direction bearish', r'daily direction is bearish'),
    ('day_score', 'Day trade score too low', r'day trade score'),
    ('session_score', 'Session score too low', r'session score'),
    ('ext_stop_rr', 'Extended-hours stop / reward-risk', r'extended.hours stop'),
    ('price_tier', 'Price tier (over $10, not premium)', r'^price tier'),
    ('missed', 'Entry state Missed', r'entry state missed'),
    ('below_stop', 'Entry state Below stop', r'entry state below stop'),
    ('downtrend', 'Strong downtrend', r'strong downtrend'),
    ('price_range', 'Price outside the range', r'^price .* outside'),
    ('positions', 'Too many positions (capacity)', r'positions already open or working'),
    ('cash', 'Not enough settled cash (capacity)', r'over the settled cash'),
    ('position_limit', 'Position size limit (capacity)', r'position limit'),
    ('exposure', 'Exposure limit (capacity)', r'exposure would pass'),
]
CAPACITY = {'positions', 'cash', 'position_limit', 'exposure'}
_RULES = [(rid, label, re.compile(p, re.I)) for rid, label, p in RULES]
RULE_LABELS = dict((rid, label) for rid, label, _ in RULES)
RULE_LABELS['other'] = 'Other'


def core_group(account: str) -> str:
    """The core an account belongs to: 'production' (paper, live, paper-night) or a dev core's name."""
    return account.split(':')[1] if account.startswith('core:') else 'production'


def rule_of(reason: str) -> str:
    for rid, _label, pat in _RULES:
        if pat.search(reason or ''):
            return rid
    return 'other'


def data_root(env=None) -> Path:
    env = os.environ if env is None else env
    return Path(env.get('OSA_DATA') or env.get('OSAdata') or Path.home() / 'osa_data').expanduser()


def journal_dir(env=None) -> Path:
    """The working copy and the bar cache: DEV's $OSA_DEV_DATA/var/osa_monitor/journal (12/04/2026), never the main
    root's $OSAvar (production's journal)."""
    env = os.environ if env is None else env
    return _devdb().dev_root(env) / 'var' / 'osa_monitor' / 'journal'


def losses_dir(data=None, env=None) -> Path:
    """The loss review's folder (loss_review.py: <day>.jsonl / <day>.md, annotations.jsonl): DEV's
    $OSA_DEV_DATA/journal/losses (12/04/2026), whatever the data root, never the main root's journal/losses
    (production's: osa_ingest follows it as KIND_LOSS_REVIEW). `data` is kept for the callers' signature only; the
    writer and every DEV reader (journal_view, journal_export, the Journal window) use it."""
    env = os.environ if env is None else env
    return _devdb().dev_root(env) / 'journal' / 'losses'


def notes_dir(env=None) -> Path:
    """The Journal window's trade notes (journal_view.save_note: <day>.json): DEV's $OSA_DEV_DATA/journal/notes
    (12/04/2026), never the main root's journal/notes (production's; read only, journal_view.load_notes)."""
    env = os.environ if env is None else env
    return _devdb().dev_root(env) / 'journal' / 'notes'


def exports_dir(env=None) -> Path:
    """The Word exports' default folder (journal_export.py export): DEV's $OSA_DEV_DATA/journal/exports (12/04/2026)."""
    env = os.environ if env is None else env
    return _devdb().dev_root(env) / 'journal' / 'exports'


def packets_dir(env=None) -> Path:
    """The trade packets' default folder (journal_export.py packet, the Journal's Export for Claude): DEV's
    $OSA_DEV_DATA/journal/packets (12/04/2026)."""
    env = os.environ if env is None else env
    return _devdb().dev_root(env) / 'journal' / 'packets'


def dev_publish_dir(env=None) -> Path | None:
    """Where DEV publishes its results: db_journal_dir() when that is DEV's own (the standalone copy under
    $OSA_DEV_DATA), else None (production's db/journal is only read)."""
    env = os.environ if env is None else env
    dest = db_journal_dir(env)
    dev = _devdb()
    return dest if dev._inside(dest, dev.dev_root(env)) else None


def _devdb():
    """python/osa_devdb.py: development reads production's databases read only (design rule 11/18)."""
    import sys as _sys
    _py = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    if _py not in _sys.path:
        _sys.path.insert(0, _py)
    import osa_devdb
    return osa_devdb


def db_journal_dir(env=None) -> Path:
    """The published copy: $OSAdb/journal, else $OSA_DATA/db/journal."""
    env = os.environ if env is None else env
    db = env.get('OSAdb')
    path = (Path(db).expanduser() if db else data_root(env) / 'db') / 'journal'
    dev = _devdb()
    if dev.is_standalone('journal') and dev._inside(path, dev.main_root() / 'db'):
        return dev.db_dir('journal', path)                  # osa_public's standalone copy (flags/dev_databases)
    return path


def read_dir(env=None) -> Path:
    """Where readers find refusals/, missed/ and scorecard.json: db/journal, else the var copy (before the
    first publish / the migration)."""
    from osa_news.datapaths import pick
    return pick(db_journal_dir(env), journal_dir(env))


RESULT_FILES = ('scorecard.json', 'refusals/*.json', 'missed/*.json')


def publish(out: Path, dest: Path, log=print) -> int:
    """Publish each result file of out that dest lacks or has older / of another size (publish_file keeps the
    mtime, so an unchanged file is skipped). The number published."""
    from osa_news.datapaths import publish_file
    _devdb().check_dev_write(dest)                  # DEV's copy only (DevWriteRefused is a PermissionError)
    n = 0
    for pattern in RESULT_FILES:
        for src in sorted(out.glob(pattern)):
            if not src.is_file():
                continue
            target = dest / src.relative_to(out)
            try:
                a, b = src.stat(), target.stat() if target.exists() else None
                if b is not None and b.st_size == a.st_size and int(b.st_mtime) == int(a.st_mtime):
                    continue
                publish_file(src, target)
                n += 1
            except OSError as error:
                log(f"publish {src.name}: {error}")
    return n


# ---- the ledgers ----

def account_name(api: str, mode: str, core: str = '', night: bool = False) -> str:
    """The same account names as osa_ingest's by_source keys: paper, live, paper-night, core:<name>[:<mode>]
    (a dev core's virtual mode is left out), another broker <api>:<mode>."""
    if core:
        return f"core:{core}" + ('' if mode == 'virtual' else f":{mode}")
    base = mode if api == 'webull' else f"{api}:{mode}"
    return base + ('-night' if night else '')


def ledgers(data: Path, day: str) -> list:
    """[(account, path)] of a day's ledgers that exist."""
    out = []

    def modes(trading: Path, core: str = ''):
        if not trading.is_dir():
            return
        for api in sorted(p for p in trading.iterdir() if p.is_dir()):
            for m in MODES:
                f = api / m / f"{day}.jsonl"
                if f.is_file():
                    out.append((account_name(api.name, m, core), f))
            f = api / 'paper' / 'night' / f"{day}.jsonl"
            if f.is_file() and not core:
                out.append((account_name(api.name, 'paper', night=True), f))

    modes(data / 'trading')
    from .cores import registry
    cores = Path(registry.cores_dir(str(data)))         # DEV's dev cores, never production's <main>/cores
    if cores.is_dir():
        for c in sorted(p for p in cores.iterdir() if p.is_dir()):
            modes(c / 'trading', c.name)
    return out


def read_ledger(path: Path) -> list:
    out = []
    try:
        with open(path, encoding='utf-8') as fh:
            for line in fh:
                try:
                    j = json.loads(line)
                except ValueError:
                    continue
                if isinstance(j, dict):
                    out.append(j)
    except OSError:
        pass
    return out


def ledger_time(text: str, day: str):
    """A ledger stamp (US Eastern local, or with an offset) as an aware UTC datetime."""
    from osa_news.items import _et
    try:
        t = datetime.datetime.fromisoformat(str(text))
    except ValueError:
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=_et())
    return t.astimezone(datetime.timezone.utc)


_LIST_RE = re.compile(r'^sip_daytrade_top10(?:_(pre|regular|post))?_(\d{8})_(\d{6})\.csv$')
LIST_KEYS = ('Stop_Exit', 'Sell_Target_1', 'Sell_Target_2', 'ATR_14', 'Close')


class ListLevels:
    """The day's archived SIP lists (blended and per session; screeners/sip/reports/archive and archive/history):
    the levels of a ticker's row on the newest list written at or before a time. Read lazily; never raises."""

    def __init__(self, data: Path, day: str):
        self.files = []
        stamp = day.replace('-', '')
        rep = Path(data) / 'screeners' / 'sip' / 'reports'
        seen = {}
        for folder in (rep / 'archive' / 'history', rep / 'archive'):
            try:
                for p in folder.glob(f'sip_daytrade_top10*_{stamp}_*.csv'):
                    m = _LIST_RE.match(p.name)
                    if m:
                        seen[p.name] = (f"{day}T{m.group(3)[:2]}:{m.group(3)[2:4]}:{m.group(3)[4:]}", p)
            except OSError:
                continue
        self.files = sorted(seen.values())
        self._rows = {}

    def _read(self, path: Path) -> dict:
        if path not in self._rows:
            import csv
            rows = {}
            try:
                with open(path, newline='', encoding='utf-8') as f:
                    for r in csv.DictReader(f):
                        tk = (r.get('Ticker') or '').strip().upper()
                        if tk and tk not in rows:
                            rows[tk] = {k: _num(r.get(k)) for k in LIST_KEYS}
            except (OSError, ValueError):
                pass
            self._rows[path] = rows
        return self._rows[path]

    def at(self, ticker: str, when: str) -> dict:
        for stamp, path in reversed(self.files):
            if when and stamp > str(when)[:19]:
                continue
            row = self._read(path).get(str(ticker).upper())
            if row:
                return {**{k: v for k, v in row.items() if v is not None}, 'list': path.name}
        return {}


def _num(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None


def refusals(data: Path, day: str) -> list:
    """The day's refusals, the first of each account, ticker and rule, with the levels the trader had for the
    ticker then (entry_levels / entry_mode before it), the list row's levels then (list_levels) and how many times it
    refused."""
    out, index = [], {}
    lists = ListLevels(data, day)
    for acct, path in ledgers(data, day):
        levels = {}
        for j in read_ledger(path):
            ev, tk = j.get('event'), j.get('ticker') or ''
            if ev in ('entry_levels', 'entry_mode') and tk and isinstance(j.get('levels'), dict):
                levels[tk] = j['levels']
            if ev != 'refused' or not tk:
                continue
            reason = str(j.get('reason') or '')
            rid = rule_of(reason)
            key = (acct, tk, rid)
            if key in index:
                index[key]['times'] += 1
                index[key]['last_time'] = j.get('time')
                continue
            rec = {'day': day, 'account': acct, 'ticker': tk, 'time': j.get('time'), 'last_time': j.get('time'),
                   'rule': rid, 'rule_label': RULE_LABELS[rid], 'capacity': rid in CAPACITY, 'reason': reason,
                   'times': 1, 'levels': dict(levels.get(tk) or {})}
            lv = lists.at(tk, j.get('time'))
            if lv:
                rec['list_levels'] = lv
            index[key] = rec
            out.append(rec)
    return out


def entered(data: Path, day: str) -> dict:
    """{ticker: [accounts]} that had an entry buy filled (any part) that day."""
    out = {}
    for acct, path in ledgers(data, day):
        coids = {}
        for j in read_ledger(path):
            if j.get('event') == 'placed':
                it = j.get('intent') or {}
                if it.get('side') == 'BUY':
                    coids[it.get('client_order_id')] = it.get('ticker')
            elif j.get('event') == 'status' and j.get('client_order_id') in coids and (j.get('filled_qty') or 0) > 0:
                tk = coids[j['client_order_id']]
                if acct not in out.setdefault(tk, []):
                    out[tk].append(acct)
    return out


# ---- prices ----

def day_window(day: str):
    from osa_news.items import _et
    d = datetime.date.fromisoformat(day)
    et = _et()
    return (datetime.datetime(d.year, d.month, d.day, 4, 0, tzinfo=et),
            datetime.datetime(d.year, d.month, d.day, 20, 0, tzinfo=et))


def fetch_bars(symbols, day: str, cache_dir: Path, today: str, fetch=None) -> dict:
    """{symbol: [bar]} of a day's 4:00-20:00 ET minute bars; a finished day's are cached and fetched only for
    symbols not in the cache yet."""
    symbols = sorted(set(symbols))
    if not symbols:
        return {}
    cache = cache_dir / f"{day}.json"
    have = {}
    if day < today and cache.is_file():
        try:
            have = json.loads(cache.read_text())
        except (OSError, ValueError):
            have = {}
    need = [s for s in symbols if s not in have]
    if need:
        if fetch is None:
            from osa_news.bars import alpaca_bars_many
            fetch = alpaca_bars_many
        start, end = day_window(day)
        now = datetime.datetime.now(datetime.timezone.utc)
        got = {}
        for i in range(0, len(need), 100):
            got.update(fetch(need[i:i + 100], start, min(end, now), timeout=20))
        for s in need:
            have[s] = got.get(s) or []
        if day < today:
            _devdb().check_dev_write(cache)         # DEV's bar cache only
            cache.parent.mkdir(parents=True, exist_ok=True)
            tmp = cache.with_suffix('.tmp')
            tmp.write_text(json.dumps(have, separators=(',', ':')))
            os.replace(tmp, cache)
    return {s: have.get(s) or [] for s in symbols}


def follow_up(rec: dict, bars: list) -> dict:
    """What the stock did after the refusal: the price then, the best / worst / last move after, and the trade a
    buy there would have made (target first = win, stop first or both in one bar = loss, neither = open)."""
    from osa_news.items import parse_iso
    at = ledger_time(rec.get('time'), rec['day'])
    rows = [(parse_iso(b['t']), b) for b in bars or []]
    rows = [(t, b) for t, b in rows if t is not None]
    if at is None or not rows:
        return {'scored': False, 'why': 'no bars'}
    before = [b for t, b in rows if t <= at]
    after = [b for t, b in rows if t > at]
    if not after:
        return {'scored': False, 'why': 'no bars after the refusal yet'}
    ref = float(before[-1]['c']) if before else float(after[0]['o'])
    if ref <= 0:
        return {'scored': False, 'why': 'no price'}
    tgt_pct, stop_pct, src = bracket(rec, ref, [b for t, b in rows if t <= at])
    pct = lambda p: round((p / ref - 1) * 100, 2)
    close = pct(float(after[-1]['c']))
    result, result_time, verdict = _bracket_result(after, ref, tgt_pct, stop_pct, close)
    old = _bracket_result(after, ref, DEFAULT_TARGET_PCT, DEFAULT_STOP_PCT, close)
    return {'scored': True, 'ref_price': round(ref, 4), 'max_up_pct': pct(max(float(b['h']) for b in after)),
            'max_down_pct': pct(min(float(b['l']) for b in after)), 'last_pct': close,
            'last_time': after[-1]['t'], 'target_pct': round(tgt_pct, 2), 'stop_pct': round(stop_pct, 2),
            'levels_from': src, 'result': result, 'result_time': result_time, 'verdict': verdict,
            'default_bracket': {'target_pct': DEFAULT_TARGET_PCT, 'stop_pct': DEFAULT_STOP_PCT, 'result': old[0],
                                'result_time': old[1], 'verdict': old[2]},
            'trail': trail_exit([b for t, b in rows], at, ref, ref * (1 - stop_pct / 100))}


def _bracket_result(after: list, ref: float, tgt_pct: float, stop_pct: float, close: float) -> tuple:
    """(result, result_time, verdict) of a buy at ref with that bracket: target first = win, stop first or both in
    one bar = loss, neither = open (judged by the last move, OPEN_MOVE_PCT either way)."""
    tgt_px, stop_px = ref * (1 + tgt_pct / 100), ref * (1 - stop_pct / 100)
    result, result_time = 'open', None
    for b in after:
        hit_t, hit_s = float(b['h']) >= tgt_px, float(b['l']) <= stop_px
        if hit_s:
            result, result_time = 'loss', b['t']
            break
        if hit_t:
            result, result_time = 'win', b['t']
            break
    if result == 'open':                    # neither hit yet: judged by where it is now (2 % either way)
        verdict = 'flat' if abs(close) < OPEN_MOVE_PCT else ('cost' if close > 0 else 'saved')
    else:
        verdict = 'cost' if result == 'win' else 'saved'
    return result, result_time, verdict


def _five(bars: list) -> list:
    """1 minute bars (dicts with an aware 't') -> 5 minute dicts {t, o, h, l, c} on the 5 minute grid."""
    from osa_news.items import parse_iso
    out = {}
    for b in bars:
        t = b['t'] if isinstance(b['t'], datetime.datetime) else parse_iso(b['t'])
        if t is None:
            continue
        k = t.replace(minute=t.minute - t.minute % 5, second=0, microsecond=0)
        y = out.get(k)
        if y is None:
            out[k] = {'t': k, 'o': float(b['o']), 'h': float(b['h']), 'l': float(b['l']), 'c': float(b['c'])}
        else:
            y['h'], y['l'], y['c'] = max(y['h'], float(b['h'])), min(y['l'], float(b['l'])), float(b['c'])
    return [out[k] for k in sorted(out)]


def atr5_pct(before: list, ref: float, n: int = 14) -> float | None:
    """The 5 minute ATR (n bars, simple average of true ranges) of the bars before the refusal, as % of ref."""
    f = _five(before)
    if len(f) < 4 or ref <= 0:
        return None
    trs = [f[0]['h'] - f[0]['l']] + [max(y['h'] - y['l'], abs(y['h'] - x['c']), abs(y['l'] - x['c']))
                                     for x, y in zip(f, f[1:])]
    trs = trs[-n:]
    return 100.0 * (sum(trs) / len(trs)) / ref


def bracket(rec: dict, ref: float, before: list) -> tuple:
    """(target %, stop %, levels_from) of a refusal: the trader's levels (entry lines), else the list row's, else the
    5 minute ATR range, else the default; a level on the wrong side of the price falls to the next source."""
    tgt = stop = None
    src = ''
    for name, lv in (('trader', rec.get('levels') or {}), ('list', rec.get('list_levels') or {})):
        t = next((float(lv[k]) for k in ('Sell_Target_1', 'Sell_Target_2') if _num(lv.get(k)) and float(lv[k]) > ref),
                 None)
        s = float(lv['Stop_Exit']) if _num(lv.get('Stop_Exit')) and 0 < float(lv['Stop_Exit']) < ref else None
        if not src and ((t or s) or (name == 'trader' and (lv.get('Sell_Target_1') or lv.get('Stop_Exit')))):
            src = name                      # the first source with levels (the trader's, as before, on any side)
        tgt = tgt if tgt is not None else ((t / ref - 1) * 100 if t else None)
        stop = stop if stop is not None else ((1 - s / ref) * 100 if s else None)
    if tgt is None or stop is None:
        a = atr5_pct(before, ref)
        if a:
            src = src or 'atr'
            tgt = tgt if tgt is not None else max(DEFAULT_TARGET_PCT, ATR_TARGET_MULT * a)
            stop = stop if stop is not None else min(95.0, max(DEFAULT_STOP_PCT, ATR_STOP_MULT * a))
    return (tgt if tgt is not None else DEFAULT_TARGET_PCT, stop if stop is not None else DEFAULT_STOP_PCT,
            src or 'default')


def trail_exit(bars: list, at, ref: float, stop_px: float, n: int = TRAIL_CLOSES) -> dict:
    """The trailing alternative: a buy at ref when refused, sold at the close of the n-th 5 minute close in a row
    under the EMA9 (the day's bars from 04:00) after the refusal, at the stop when a bar trades through it, else at the
    last bar. {'exit_pct', 'exit_time', 'why'}; {} without bars after the refusal."""
    f = _five(bars)
    ema = None
    for y in f:
        ema = y['c'] if ema is None else 0.2 * y['c'] + 0.8 * ema
        y['ema9'] = ema
    start = at.replace(minute=at.minute - at.minute % 5, second=0, microsecond=0) + datetime.timedelta(minutes=5)
    held = [y for y in f if y['t'] >= start]
    if not held or ref <= 0:
        return {}
    cnt = 0
    for y in held:
        if y['l'] <= stop_px:
            px = min(stop_px, y['o'])
            return {'exit_pct': round((px / ref - 1) * 100, 2), 'exit_time': y['t'].isoformat(), 'why': 'stop'}
        cnt = cnt + 1 if y['c'] < y['ema9'] else 0
        if cnt >= n:
            return {'exit_pct': round((y['c'] / ref - 1) * 100, 2),
                    'exit_time': (y['t'] + datetime.timedelta(minutes=5)).isoformat(), 'why': f'{n} closes under EMA9'}
    y = held[-1]
    return {'exit_pct': round((y['c'] / ref - 1) * 100, 2), 'exit_time': (y['t'] + datetime.timedelta(minutes=5)).isoformat(),
            'why': 'last bar'}


# ---- missed picks ----

def missed_picks(data: Path, day: str, refs: list, scores: dict) -> list:
    """The day's session list picks that no account entered: the list's outcome for the pick and every reason a
    trader gave for not taking it."""
    sessions = ((scores.get('days') or {}).get(day) or {}).get('sessions') or {}
    took = entered(data, day)
    prev = (datetime.date.fromisoformat(day) - datetime.timedelta(days=1)).isoformat()
    for tk, accts in entered(data, prev).items():        # the night list's trades are in the evening before's
        night = [a for a in accts if a.endswith('-night')]   # night ledger
        if night:
            took.setdefault(tk, []).extend(night)
    by_ticker = {}
    for r in refs:
        by_ticker.setdefault(r['ticker'], []).append(r)
    out = []
    for phase in ('night', 'pre', 'regular', 'post'):
        s = sessions.get(phase) or {}
        for t in s.get('trades') or []:
            tk = t.get('Ticker')
            if not tk or tk in took:
                continue
            why = by_ticker.get(tk) or []
            out.append({'day': day, 'phase': phase, 'session': s.get('label', phase), 'rank': t.get('Rank'),
                        'ticker': tk, 'list_outcome': t.get('Outcome'), 'list_why': t.get('Why'),
                        'list_entered': bool(t.get('Entered')), 'list_net_pct': t.get('Net_Pct'),
                        'list_net_dollars': t.get('Net_Dollars'),
                        'reasons': [{'account': r['account'], 'rule': r['rule'], 'rule_label': r['rule_label'],
                                     'reason': r['reason'], 'time': r['time'], 'times': r['times'],
                                     'verdict': (r.get('follow') or {}).get('verdict', '')} for r in why],
                        'refused_by': sorted({r['account'] for r in why})})
    return out


# ---- the scorecard ----

def scorecard(days: dict) -> dict:
    """Per rule over every day (and per rule and day): refusals, scored, saved, cost, flat, average best / last
    move, and the biggest misses (the cost refusals with the best moves)."""
    rules, per_day = {}, {}
    for day, refs in sorted(days.items()):
        for r in refs:
            f = r.get('follow') or {}
            for bucket in (rules.setdefault(r['rule'], {}), per_day.setdefault(day, {}).setdefault(r['rule'], {})):
                bucket['refusals'] = bucket.get('refusals', 0) + 1
                if not f.get('scored'):
                    continue
                bucket['scored'] = bucket.get('scored', 0) + 1
                bucket[f['verdict']] = bucket.get(f['verdict'], 0) + 1
                bucket['sum_up'] = bucket.get('sum_up', 0.0) + f['max_up_pct']
                bucket['sum_last'] = bucket.get('sum_last', 0.0) + f['last_pct']
                tr = (f.get('trail') or {}).get('exit_pct')
                if tr is not None:
                    bucket['n_trail'] = bucket.get('n_trail', 0) + 1
                    bucket['sum_trail'] = bucket.get('sum_trail', 0.0) + tr
                old = (f.get('default_bracket') or {}).get('verdict')
                if old:
                    bucket[f'default_{old}'] = bucket.get(f'default_{old}', 0) + 1
            if f.get('verdict') == 'cost' and (day, r['ticker']) not in rules[r['rule']].setdefault('missed_keys', set()):
                rules[r['rule']]['missed_keys'].add((day, r['ticker']))     # one per ticker and day (accounts alike)
                rules[r['rule']].setdefault('misses', []).append(
                    {'day': day, 'ticker': r['ticker'], 'account': r['account'], 'max_up_pct': f['max_up_pct'],
                     'last_pct': f['last_pct']})

    def finish(b: dict, rid: str) -> dict:
        n = b.get('scored', 0)
        out = {'rule': rid, 'label': RULE_LABELS.get(rid, rid), 'capacity': rid in CAPACITY,
               'refusals': b.get('refusals', 0), 'scored': n, 'saved': b.get('saved', 0), 'cost': b.get('cost', 0),
               'flat': b.get('flat', 0),
               'avg_max_up_pct': round(b['sum_up'] / n, 2) if n else None,
               'avg_last_pct': round(b['sum_last'] / n, 2) if n else None,
               'right_pct': round(100.0 * (b.get('saved', 0) + b.get('flat', 0)) / n, 1) if n else None,
               'avg_trail_pct': round(b['sum_trail'] / b['n_trail'], 2) if b.get('n_trail') else None,
               'default_bracket': {'saved': b.get('default_saved', 0), 'cost': b.get('default_cost', 0),
                                   'flat': b.get('default_flat', 0)}}
        if 'misses' in b:
            out['biggest_misses'] = sorted(b['misses'], key=lambda m: -m['max_up_pct'])[:8]
        return out

    order = [rid for rid, _l, _p in RULES] + ['other']
    return {'rules': [finish(rules[r], r) for r in order if r in rules],
            'days': {d: [finish(v[r], r) for r in order if r in v] for d, v in per_day.items()}}


# ---- the fuel-left shadow fields (shadow only: broker/pre_buy.fuel_shadow, on the entry lines) ----

SHADOW_FIELDS = (('vwap_ext_gt8', 'VWAP extension > 8 % (shadow)'),
                 ('full_size_after_peak', 'Full-size entry after the burst peak (shadow)'))
try:                                    # the Alpaca SIP tape shadow fields (broker/depth.py), scored the same way
    from .broker.depth import SCORED as _DEPTH_SCORED, scrub_shadow as _scrub_shadow
    SHADOW_FIELDS = SHADOW_FIELDS + tuple(_DEPTH_SCORED)
except Exception:                       # noqa: BLE001 - the fuel fields alone
    def _scrub_shadow(sh):
        return sh
# toxicity_mode 'info' (broker/trader.py, design rule 11/05): a trip whose ticker has a toxicity_shadow line ("would have
# refused for toxicity"); known only on a ledger with toxicity_shadow lines (None before the mode / no flag that day)
SHADOW_FIELDS = SHADOW_FIELDS + (('toxicity_flag', 'Toxicity flag (would have refused, shadow)'),)


def shadow_trips(data: Path, day: str) -> list:
    """The day's round trips whose entry line carries the fuel shadow fields (the first entry_levels / night
    news_entry of the ticker with a 'shadow' holding them), every account: account, ticker, result (Win / Loss /
    Open), net $ and each field's verdict (True / False / None). Trips from before the fields are left out."""
    from .broker import report
    from .broker.ledger import Ledger
    out = []
    d = datetime.date.fromisoformat(day)
    for acct, path in ledgers(data, day):
        try:
            led = Ledger(path)
            rows, _ = report.day_trades(d, led)
        except Exception:               # noqa: BLE001 - one bad ledger never stops the scorer
            continue
        first = {}
        tox = {j.get('ticker') for j in led.records if j.get('event') == 'toxicity_shadow' and j.get('ticker')}
        for j in led.records:
            sh = _scrub_shadow(j.get('shadow'))     # old lines: never the Webull book / tick fields
            if j.get('event') in ('entry_levels', 'news_entry') and j.get('ticker') and isinstance(sh, dict) \
                    and any(k in sh for k, _l in SHADOW_FIELDS):
                first.setdefault(j['ticker'], sh)
        for r in rows:
            sh = first.get(r.get('Ticker'))
            if tox:
                sh = {**(sh or {}), 'toxicity_flag': r.get('Ticker') in tox}
            if sh is None:
                continue
            out.append({'day': day, 'account': acct, 'ticker': r['Ticker'], 'result': r.get('Result'),
                        'net': r.get('Net') or 0.0, 'shadow': {k: sh.get(k) for k, _l in SHADOW_FIELDS}})
    return out


def shadow_card(days: dict) -> dict:
    """Per shadow field, each day and to date: closed trips with the field known, n flagged, % of the flagged that
    lost, P&L of the flagged vs the unflagged (and the unflagged loss rate, the base to compare with); open trips
    and unknown (None: no bars) counted apart."""
    def stats(trips: list, key: str) -> dict:
        known = [t for t in trips if t['result'] in ('Win', 'Loss') and t['shadow'].get(key) is not None]
        flag = [t for t in known if t['shadow'][key]]
        rest = [t for t in known if not t['shadow'][key]]
        lost = lambda ts: sum(1 for t in ts if t['result'] == 'Loss')     # noqa: E731
        return {'trips': len(known), 'flagged': len(flag), 'flagged_lost': lost(flag),
                'flagged_lost_pct': round(100.0 * lost(flag) / len(flag), 1) if flag else None,
                'pnl_flagged': round(sum(t['net'] for t in flag), 2),
                'unflagged': len(rest), 'unflagged_lost_pct': round(100.0 * lost(rest) / len(rest), 1) if rest else None,
                'pnl_unflagged': round(sum(t['net'] for t in rest), 2),
                'open': sum(1 for t in trips if t['result'] not in ('Win', 'Loss')),
                'unknown': sum(1 for t in trips if t['result'] in ('Win', 'Loss') and t['shadow'].get(key) is None)}
    every = [t for ts in days.values() for t in ts]
    return {'fields': [{'field': k, 'label': label, 'to_date': stats(every, k),
                        'days': {d: stats(ts, k) for d, ts in sorted(days.items()) if ts}}
                       for k, label in SHADOW_FIELDS]}


# ---- the graduation report (china_timing: broker/china_timing.py) ----

def core_trips(data: Path, day: str, core: str, etype: str) -> list:
    """The day's round trips of a dev core's ledgers whose entry_type is etype: [{day, ticker, result, net, cost}]."""
    from .broker import report
    from .broker.ledger import Ledger
    from .broker.trader import entry_types
    out = []
    d = datetime.date.fromisoformat(day)
    for acct, path in ledgers(data, day):
        if core_group(acct) != core:
            continue
        try:
            led = Ledger(path)
            rows, _ = report.day_trades(d, led)
            types = entry_types(led.records)
        except Exception:               # noqa: BLE001 - one bad ledger never stops the scorer
            continue
        for r in rows:
            if types.get(r.get('Ticker')) == etype:
                out.append({'day': day, 'ticker': r['Ticker'], 'result': r.get('Result'), 'net': r.get('Net') or 0.0,
                            'cost': r.get('Cost') or 0.0})
    return out


def graduation_card(data: Path, first: str, last: str, extra_slippage_pct: float = 0.0) -> dict:
    """{core: its graduation report} for the cores with one (china_timing), over first..last."""
    from .broker import china_timing
    trips = []
    for day in all_days(first, last):
        trips += core_trips(data, day, china_timing.CHINA, china_timing.CHINA)
    g = china_timing.graduation(trips, extra_slippage_pct=extra_slippage_pct)
    g['first'], g['last'] = first, last
    g['days'] = sorted({t['day'] for t in trips})
    return {china_timing.CHINA: g}

# ---- the personal quota scorecard (broker/personal_quota.py) ----

def quota_trips(data: Path, day: str, core: str = '') -> list:
    """The day's round trips of the quota core's ledgers with a 'quota' tag on their entry line: [{day, ticker,
    session, forced, basis, result, net}] (the first tagged entry of a ticker decides)."""
    from .broker import personal_quota, report
    from .broker.ledger import Ledger
    core = core or personal_quota.quota_core()
    out = []
    d = datetime.date.fromisoformat(day)
    for acct, path in ledgers(data, day):
        if core_group(acct) != core:
            continue
        try:
            led = Ledger(path)
            rows, _ = report.day_trades(d, led)
        except Exception:               # noqa: BLE001 - one bad ledger never stops the scorer
            continue
        tags = {}
        for r in led.records:
            if r.get('event') == 'entry_levels' and r.get('quota'):
                tags.setdefault(r.get('ticker'), r['quota'])
        for r in rows:
            q = tags.get(r.get('Ticker'))
            if q:
                out.append({'day': day, 'ticker': r['Ticker'], 'session': q.get('session'),
                            'forced': bool(q.get('forced')), 'basis': q.get('basis'), 'result': r.get('Result'),
                            'net': r.get('Net') or 0.0})
    return out


def quota_card(data: Path, first: str, last: str) -> dict:
    """{core: the quota scorecard} of the personal core over first..last ({} without tagged trades)."""
    from .broker import personal_quota
    trips = []
    for day in all_days(first, last):
        trips += quota_trips(data, day)
    if not trips:
        return {}
    card = personal_quota.scorecard(trips)
    card.update({'first': first, 'last': last, 'days': sorted({t['day'] for t in trips}), 'trades': len(trips)})
    return {personal_quota.quota_core(): card}


# ---- the run ----

def all_days(first: str, last: str) -> list:
    """Every day first..last: the night ledger is named by its evening, a Sunday too."""
    d, end, out = datetime.date.fromisoformat(first), datetime.date.fromisoformat(last), []
    while d <= end:
        out.append(d.isoformat())
        d += datetime.timedelta(days=1)
    return out


def write_json(path: Path, doc) -> None:
    _devdb().check_write(path)
    _devdb().check_dev_write(path)                  # DEV's root only (12/04/2026)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.tmp')
    tmp.write_text(json.dumps(doc, indent=1, default=str))
    os.replace(tmp, path)


def run(first: str = FIRST_DAY, last: str = '', data: Path | None = None, out: Path | None = None,
        fetch=None, log=print, today: str = '', publish_to: Path | None = None) -> dict:
    """Scores every day first..last (default today) and writes refusals/, missed/ and scorecard.json; days
    already written and finished are read back instead of scored again (their bars are cached anyway).
    publish_to: where the results are published (default DEV's standalone db/journal, dev_publish_dir, when out is
    the default: none when db/journal is production's; none when out is given and publish_to isn't)."""
    from osa_news.items import _et
    if out is None and publish_to is None:
        publish_to = dev_publish_dir() if data is None else Path(data) / 'db' / 'journal'
        if publish_to is not None and not _devdb()._inside(publish_to, _devdb().dev_root()):
            publish_to = None
        if publish_to is None:
            log("not published: db/journal is production's, read only (flags/dev_databases 'standalone journal' "
                "gives DEV its own copy)")
    data = data or data_root()
    out = out or journal_dir()
    today = today or datetime.datetime.now(_et()).date().isoformat()
    last = last or today
    try:
        scores = json.loads((data / 'screeners/sip/validation/sip_session_scores.json').read_text())
    except (OSError, ValueError):
        scores = {}
    days = {}
    for day in all_days(first, last):
        refs = refusals(data, day)
        has_list = day in (scores.get('days') or {})
        if not refs and not has_list:
            continue
        done = out / 'refusals' / f"{day}.json"
        kept = done
        if not done.is_file() and publish_to is not None:           # a new node / failover: the published copy
            kept = publish_to / 'refusals' / f"{day}.json"
        if day < today and kept.is_file() and kept.stat().st_mtime > _ledgers_mtime(data, day):
            try:
                days[day] = json.loads(kept.read_text())['refusals']
                continue
            except (OSError, ValueError, KeyError):
                pass
        t0 = time.time()
        try:
            bars = fetch_bars([r['ticker'] for r in refs], day, out / 'bars', today, fetch)
            err = ''
        except Exception as error:                 # noqa: BLE001 - no bars: the refusals stay unscored
            bars, err = {}, f"{type(error).__name__}: {error}"[:200]
        for r in refs:
            r['follow'] = follow_up(r, bars.get(r['ticker']))
        days[day] = refs
        write_json(done, {'day': day, 'updated': datetime.datetime.now(_et()).isoformat(timespec='seconds'),
                          'bars_error': err, 'refusals': refs})
        write_json(out / 'missed' / f"{day}.json",
                   {'day': day, 'picks': missed_picks(data, day, refs, scores)})
        log(f"{day}: {len(refs)} refusals, {sum(1 for r in refs if r['follow'].get('scored'))} scored"
            f"{' (' + err + ')' if err else ''} in {time.time() - t0:.1f} s")
    card = scorecard(days)
    sdays = {}
    for day in all_days(first, last):
        try:
            sdays[day] = shadow_trips(data, day)
        except Exception as error:          # noqa: BLE001 - shadow only: never stops the scorecard
            log(f"{day}: shadow fields not scored ({type(error).__name__}: {error})")
    groups = sorted({core_group(r['account']) for refs in days.values() for r in refs} |
                    {core_group(t['account']) for ts in sdays.values() for t in ts})
    card['groups'] = {g: scorecard({d: [r for r in refs if core_group(r['account']) == g] for d, refs in days.items()})
                      for g in groups}                      # each core's own scorecard (the cockpit shows one core)
    card['shadow'] = shadow_card(sdays)                     # the fuel-left shadow fields: never a rule, no refusals
    for g in groups:
        card['groups'][g]['shadow'] = shadow_card({d: [t for t in ts if core_group(t['account']) == g]
                                                   for d, ts in sdays.items()})
    card.update({'updated': datetime.datetime.now(_et()).isoformat(timespec='seconds'), 'first': first,
                 'last': last, 'target_pct_default': DEFAULT_TARGET_PCT, 'stop_pct_default': DEFAULT_STOP_PCT})
    try:
        card['graduation'] = graduation_card(data, first, last)
        for core, g in card['graduation'].items():
            if core in card['groups'] or g['trades'] or g['open']:     # a core with no trades adds no group
                card['groups'].setdefault(core, scorecard({}))['graduation'] = g
            from .broker.china_timing import graduation_text
            log(graduation_text(g))
    except Exception as error:          # noqa: BLE001 - a report only: never stops the scorecard
        log(f"graduation not scored ({type(error).__name__}: {error})")
    try:
        card['quota'] = quota_card(data, first, last)
        for core, q in card['quota'].items():
            card['groups'].setdefault(core, scorecard({}))['quota'] = q
            from .broker.personal_quota import scorecard_text
            log(f"{core} quota: {scorecard_text(q)}")
    except Exception as error:          # noqa: BLE001 - a report only: never stops the scorecard
        log(f"quota not scored ({type(error).__name__}: {error})")
    card['losses'] = loss_summary(data, last, fetch, log, out / 'bars')     # the journal's own bar cache
    write_json(out / 'scorecard.json', card)
    if publish_to is not None:
        try:
            n = publish(out, publish_to, log)
        except PermissionError as error:            # DevWriteRefused: outside $OSA_DEV_DATA
            log(f"not published: {error}")
            n = 0
        if n:
            log(f"published {n} file(s) to {publish_to}")
    return card


def loss_summary(data: Path, day: str, fetch=None, log=print, cache: Path | None = None) -> dict:
    """The day's loss review (loss_review.py: DEV's $OSA_DEV_DATA/journal/losses/<day>.md / .jsonl, written here) and its
    summary for the scorecard; best effort (a failure is logged, the scorecard is still written)."""
    try:
        from . import loss_review
        skipped = []                            # losers without bars: not reviewed, one line each
        recs = loss_review.review(data, day, fetch=fetch, log=log, cache=cache, skipped=skipped)
        return {'day': day, **loss_review.summary(recs), **({'not_reviewed': skipped} if skipped else {})}
    except Exception as error:                 # noqa: BLE001 - the review never stops the journal
        log(f"loss review {day}: failed ({type(error).__name__}: {error})")
        return {'day': day, 'error': str(error)[:200]}


def _ledgers_mtime(data: Path, day: str) -> float:
    m = 0.0
    for _a, p in ledgers(data, day):
        try:
            m = max(m, p.stat().st_mtime)
        except OSError:
            pass
    try:
        m = max(m, (data / 'screeners/sip/validation/sip_session_scores.json').stat().st_mtime
                if day >= _days_ago(3) else 0.0)
    except OSError:
        pass
    return m


def _days_ago(n: int) -> str:
    return (datetime.date.today() - datetime.timedelta(days=n)).isoformat()


def main(argv=None) -> int:
    import argparse
    args = sys.argv[1:] if argv is None else list(argv)
    if args and args[0] in ('export', 'packet'):    # the Word export and the trade packets (journal_export.py)
        from . import journal_export
        return journal_export.main(args)
    ap = argparse.ArgumentParser(description='Score the trader refusals and missed picks for the cockpit')
    ap.add_argument('--from', dest='first', default=FIRST_DAY, help=f"first day (default {FIRST_DAY})")
    ap.add_argument('--to', dest='last', default='', help='last day (default today)')
    ap.add_argument('--data', default='', help='the OSA data root (default $OSA_DATA)')
    ap.add_argument('--out', default='', help="where to write (default DEV's $OSA_DEV_DATA/var/osa_monitor/journal; "
                    'outside $OSA_DEV_DATA: refused)')
    ap.add_argument('--publish-to', default='', help="publish the results there (default DEV's standalone "
                    "db/journal when --out is not given, else none; outside $OSA_DEV_DATA: refused)")
    ap.add_argument('--no-publish', action='store_true', help='do not publish to db/journal')
    ap.add_argument('--loop', type=int, default=0, help='score again every N seconds (0 = once)')
    a = ap.parse_args(argv)
    data = Path(a.data).expanduser() if a.data else None
    out = Path(a.out).expanduser() if a.out else None
    publish_to = Path(a.publish_to).expanduser() if a.publish_to else None
    if a.no_publish:
        publish_to, out = None, out or journal_dir()
    try:                                # DEV's root only (12/04/2026): refused before any work
        for path in (out or journal_dir(), publish_to):
            if path is not None:
                _devdb().check_dev_write(path)
    except PermissionError as error:
        print(f"ERROR - {error}", file=sys.stderr)
        return 1
    while True:
        card = run(a.first, a.last, data, out, publish_to=publish_to)
        print(f"scorecard: {len(card['rules'])} rules, updated {card['updated']}", flush=True)
        if a.loop <= 0:
            return 0
        time.sleep(a.loop)


if __name__ == '__main__':
    sys.exit(main())
