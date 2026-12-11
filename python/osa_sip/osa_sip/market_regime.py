# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The shared market regime of every model (design rule 2026-11-04: "For all models we need to be aware of the bear market
meaning a 20% correction or more on the S&P 500"): how far the S&P 500 closes under its high.

    drawdown = 1 - last close / the highest close of the last high_sessions sessions
    bull        drawdown under correction_drawdown_pct (10)
    correction  correction_drawdown_pct to bear_drawdown_pct (10-20)
    bear        bear_drawdown_pct (20) or more

Source: SPY's split and dividend adjusted daily closes (Alpaca, adjustment=all; the S&P 500 index itself has no bars in
our feeds). The high: a rolling 2 year high (high_sessions 504) - in practice the high since the last bear market low
(bull legs since 2009 set new highs inside 2 years; after a long bear the reference rolls down instead of anchoring
to a top years back), and it is reproducible from the 2 years of bars one fetch gives. SMA 50 / 200 are information.

Live config (read on every use; a key it leaves out keeps its default; a bad value refuses the file):
    $OSAvar/market_regime/config.json   {"correction_drawdown_pct": 10, "bear_drawdown_pct": 20, "high_sessions": 504,
                                         "override": "auto" | "bull" | "correction" | "bear", "symbol": "SPY",
                                         "sip_mode": "record", "trader_mode": "record"}
The regime:
    $OSAvar/market_regime/regime.json   state, drawdown_pct, high_close, high_date, last_close, last_date, sma50, sma200,
                                        since (the first session of the current state), override, computed_state, ...
Written nightly (python -m osa_sip.market_regime refresh: one daily bars call) and intraday by the SIP run (the live
SPY price from the shared 1 minute bar cache when it has a fresh one; no call of its own). Readers: the SIP run
(settings.market_regime, the run inputs meta: the C++ run shows it in the report header), the SIP trader (logged),
TAM and FAM (the inverse ETF gate: inverse funds only in a bear market), the cockpit status line.
SIP and the trader only record it: sip_mode / trader_mode "record" are the hooks for later rules.
Stdlib only.
"""

from __future__ import annotations

import datetime
import json
import logging
import os
import subprocess
import sys
import time
from pathlib import Path

log = logging.getLogger('osa_sip.market_regime')

STATES = ('bull', 'correction', 'bear')
OVERRIDES = ('auto',) + STATES
MODES = ('record', 'off')
DEFAULTS = {'correction_drawdown_pct': 10.0, 'bear_drawdown_pct': 20.0, 'high_sessions': 504, 'override': 'auto',
            'symbol': 'SPY', 'sip_mode': 'record', 'trader_mode': 'record'}
from . import prod_bin  # noqa: E402


def var_root(data_root=None) -> Path:
    if os.environ.get('OSAvar') and data_root is None:
        return Path(os.environ['OSAvar'])
    root = Path(data_root or os.environ.get('OSA_DATA') or os.environ.get('OSAdata') or '~/osa_data').expanduser()
    return root / 'var'


def folder(data_root=None) -> Path:
    return var_root(data_root) / 'market_regime'


def load_config(doc) -> dict:
    """The config (defaults for the keys it leaves out); raises ValueError on a bad value."""
    out = dict(DEFAULTS)
    if doc is None:
        return out
    if not isinstance(doc, dict):
        raise ValueError('the regime config is not a JSON object')
    for k in ('correction_drawdown_pct', 'bear_drawdown_pct'):
        if k in doc:
            v = doc[k]
            if not isinstance(v, (int, float)) or isinstance(v, bool) or not 0 < v < 100:
                raise ValueError(f'{k} must be a number between 0 and 100')
            out[k] = float(v)
    if out['correction_drawdown_pct'] > out['bear_drawdown_pct']:
        raise ValueError('correction_drawdown_pct must not be over bear_drawdown_pct')
    if 'high_sessions' in doc:
        v = doc['high_sessions']
        if not isinstance(v, int) or isinstance(v, bool) or not 20 <= v <= 10000:
            raise ValueError('high_sessions must be a whole number 20-10000')
        out['high_sessions'] = v
    if 'override' in doc:
        if doc['override'] not in OVERRIDES:
            raise ValueError(f"override must be one of {', '.join(OVERRIDES)}")
        out['override'] = doc['override']
    for k in ('sip_mode', 'trader_mode'):
        if k in doc:
            if doc[k] not in MODES:
                raise ValueError(f"{k} must be one of {', '.join(MODES)}")
            out[k] = doc[k]
    if 'symbol' in doc:
        if not isinstance(doc['symbol'], str) or not doc['symbol'].strip():
            raise ValueError('symbol must be a ticker')
        out['symbol'] = doc['symbol'].strip().upper()
    return out


def read_config(data_root=None) -> dict:
    path = folder(data_root) / 'config.json'
    try:
        doc = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return dict(DEFAULTS)
    except (OSError, ValueError) as error:
        log.warning("market regime config %s unreadable (%s): the defaults", path, error)
        return dict(DEFAULTS)
    try:
        return load_config(doc)
    except ValueError as error:
        log.warning("market regime config %s refused (%s): the defaults", path, error)
        return dict(DEFAULTS)


def state_of(drawdown_pct: float, cfg: dict) -> str:
    if drawdown_pct >= cfg['bear_drawdown_pct']:
        return 'bear'
    if drawdown_pct >= cfg['correction_drawdown_pct']:
        return 'correction'
    return 'bull'


def _sma(closes: list[float], n: int):
    return sum(closes[-n:]) / n if len(closes) >= n else None


def compute(bars: list[dict], cfg: dict | None = None, now: datetime.datetime | None = None) -> dict:
    """The regime from daily bars ({'d': 'YYYY-MM-DD', 'c': close}, any order). `since`: the first session of the
    current computed state (each session's state from its own rolling high)."""
    cfg = cfg or dict(DEFAULTS)
    bars = sorted((b for b in bars if b.get('d') and isinstance(b.get('c'), (int, float)) and b['c'] > 0),
                  key=lambda b: b['d'])
    if not bars:
        raise ValueError('no bars')
    n = int(cfg['high_sessions'])
    closes = [float(b['c']) for b in bars]
    states = []
    for i in range(len(bars)):
        lo = max(0, i - n + 1)
        hi = max(closes[lo:i + 1])
        states.append(state_of((1 - closes[i] / hi) * 100, cfg))
    window = closes[-n:]
    hi_close = max(window)
    hi_i = len(closes) - len(window) + window.index(hi_close)
    dd = (1 - closes[-1] / hi_close) * 100
    computed = states[-1]
    k = len(states) - 1
    while k > 0 and states[k - 1] == computed:
        k -= 1
    rec = {'version': 1, 'symbol': cfg['symbol'], 'computed_state': computed, 'drawdown_pct': round(dd, 4),
           'high_close': hi_close, 'high_date': bars[hi_i]['d'], 'last_close': closes[-1], 'last_date': bars[-1]['d'],
           'last_source': 'daily close', 'sma50': _sma(closes, 50), 'sma200': _sma(closes, 200),
           'since': bars[k]['d'], 'since_exact': k > 0, 'sessions': len(bars), 'high_sessions': n,
           'correction_drawdown_pct': cfg['correction_drawdown_pct'], 'bear_drawdown_pct': cfg['bear_drawdown_pct'],
           'generated': (now or datetime.datetime.now().astimezone()).isoformat(timespec='seconds')}
    return apply_override(rec, cfg)


def apply_override(rec: dict, cfg: dict) -> dict:
    rec = dict(rec)
    rec['override'] = cfg.get('override', 'auto')
    rec['state'] = rec['computed_state'] if rec['override'] == 'auto' else rec['override']
    return rec


def intraday(rec: dict, price: float, when: str, cfg: dict | None = None) -> dict:
    """The regime with a live price: against the stored high (a new high replaces it); `since` moves to today when
    the state changes."""
    cfg = cfg or dict(DEFAULTS)
    out = dict(rec)
    day = when[:10]
    if price > out['high_close']:
        out['high_close'], out['high_date'] = float(price), day
    out['drawdown_pct'] = round((1 - price / out['high_close']) * 100, 4)
    state = state_of(out['drawdown_pct'], cfg)
    if state != rec.get('computed_state'):
        out['since'], out['since_exact'] = day, True
    out.update(computed_state=state, last_close=float(price), last_date=day, last_source=f'live {when}',
               correction_drawdown_pct=cfg['correction_drawdown_pct'], bear_drawdown_pct=cfg['bear_drawdown_pct'])
    return apply_override(out, cfg)


def write(rec: dict, data_root=None) -> Path:
    path = folder(data_root) / 'regime.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.json.tmp')
    tmp.write_text(json.dumps(rec, indent=1, sort_keys=True) + '\n', encoding='utf-8')
    os.replace(tmp, path)
    return path


def read(data_root=None) -> dict | None:
    """The regime file with today's config applied (the override and the thresholds take effect at once), or None."""
    try:
        rec = json.loads((folder(data_root) / 'regime.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if not isinstance(rec, dict) or 'drawdown_pct' not in rec:
        return None
    cfg = read_config(data_root)
    rec = dict(rec)
    rec['computed_state'] = state_of(float(rec['drawdown_pct']), cfg)
    return apply_override(rec, cfg)


TREND_STATES = ('bull', 'pullback', 'correction', 'bear')


def trend_state(rec: dict | None) -> str:
    """The market state the trade settings' regime_overlays key on (11/23, the books' bear market rules), from the
    regime record's drawdown, close and 50 / 200 day averages: bear (a 20%+ drawdown, or 10%+ under a 200 day
    average the 50 day is also under), correction (10%+, or the close under the 200 day average), pullback (5%+, or
    the close under the 50 day average), else bull. An override in the config (not auto) is the state itself
    ('unknown' without a record)."""
    if not isinstance(rec, dict) or rec.get('drawdown_pct') is None:
        return 'unknown'
    if rec.get('override') not in (None, 'auto') and rec.get('override') in STATES:
        return rec['override']
    def f(k):
        try:
            v = float(rec.get(k))
            return v if v == v else None
        except (TypeError, ValueError):
            return None
    dd, close, s50, s200 = f('drawdown_pct'), f('last_close'), f('sma50'), f('sma200')
    if dd is None:
        return 'unknown'
    under200 = close is not None and s200 is not None and close < s200
    under50 = close is not None and s50 is not None and close < s50
    cross = s50 is not None and s200 is not None and s50 < s200
    if dd >= 20 or (under200 and cross and dd >= 10):
        return 'bear'
    if dd >= 10 or under200:
        return 'correction'
    if dd >= 5 or under50:
        return 'pullback'
    return 'bull'


def describe(rec: dict | None) -> str:
    """'bull: S&P 500 1.6% under its high (779.09 on 2026-10-06), since 2025-06-27'"""
    if not rec:
        return 'unknown (no regime file)'
    txt = (f"{rec['state']}: S&P 500 {float(rec['drawdown_pct']):.1f}% under its high ({float(rec['high_close']):.2f} on "
           f"{rec['high_date']})")
    if rec.get('override', 'auto') != 'auto':
        txt += f", override (computed {rec.get('computed_state')})"
    if rec.get('since'):
        txt += f", since {rec['since']}" + ('' if rec.get('since_exact', True) else ' or earlier')
    return txt


def badge_text(rec: dict | None) -> str:
    """The report header's short form: 'Market: bull, S&P 500 -1.6% from its high'."""
    if not rec:
        return ''
    return f"Market: {rec['state']}, S&P 500 -{float(rec['drawdown_pct']):.1f}% from its high"


def inverse_allowed(mode: str, rec: dict | None) -> bool:
    """TAM / FAM: may an inverse ETF be picked? mode 'bear_only' (only in a bear market; no regime = no),
    'any', 'never'."""
    if mode == 'any':
        return True
    if mode == 'never':
        return False
    return bool(rec) and rec.get('state') == 'bear'


# ------------------------------------------------------------------ C++ in production (cpp/osa_market_regime)
# The switch (read at each use): OSA_REGIME_ENGINE=python|cpp, else <data>/var/osa_sip_run_cpp/regime.<core>, else
# python. With cpp the C++ record is computed beside this module's on the same inputs and written when every field
# matches; a C++ error, a timeout or any difference = this module's record (the fallback). One line per use in
# <var>/market_regime/parity.jsonl. Rollback: echo python > $OSAvar/osa_sip_run_cpp/regime.public.
# The regime check off (shadow_checks 'regime', design rule 11/09 "all python shadows are off"): with the engine at cpp and
# the file $OSAvar/osa_sip_run_cpp/regime_check.off (or OSA_REGIME_CHECK=off) the C++ record is published without the
# Python one beside it; a C++ error, a timeout or a missing binary = the Python record (the fallback, as before). The
# parity.jsonl line then says check off. Rollback: rm the file.
ENGINES = ('python', 'cpp')
CPP_TIMEOUT = 20
LAST_CHECK: dict = {}               # what = 'cpp only' | 'checked' | 'python' | 'fallback': the last use's mode (logs)


def check_off(data_root=None, env=None) -> tuple[bool, str]:
    from . import shadow_checks
    state, why = shadow_checks.check('regime', data_root, env)
    return state == 'off', why


def _cpp_only(data_root, what: str, cpp_args: list, python):
    """The C++ record alone (check off); `python()` computes this module's record on a C++ error."""
    line = {'time': datetime.datetime.now().isoformat(timespec='seconds'), 'what': what, 'check': 'off'}
    try:
        rec = _run_cpp(cpp_args)
        line['published'] = 'cpp'
        LAST_CHECK[what] = 'cpp only (check off)'
    except Exception as error:      # noqa: BLE001 - the Python record then
        line['error'] = f"{type(error).__name__}: {error}"
        log.warning("market regime: C++ %s failed (%s): the Python record (fallback)", what, error)
        rec = python()
        line['published'] = 'python'
        LAST_CHECK[what] = 'python (fallback, check off)'
    _record(data_root, line)
    return rec


def engine(data_root=None, env=None) -> tuple[str, str]:
    env = os.environ if env is None else env
    v = env.get('OSA_REGIME_ENGINE', '').strip().lower()
    if v in ENGINES:
        return v, 'OSA_REGIME_ENGINE'
    return 'python', 'default'


def cpp_binary() -> Path:
    return prod_bin.prod_bin('osa_market_regime')


def _data_arg(data_root) -> str:
    return str(var_root(data_root).parent)


def _run_cpp(args: list) -> dict | None:
    import subprocess
    b = cpp_binary()
    if not os.access(b, os.X_OK):
        raise RuntimeError(f"{b} is not built")
    r = subprocess.run([str(b), *args], capture_output=True, text=True, timeout=CPP_TIMEOUT)
    if r.returncode != 0:
        raise RuntimeError(f"osa_market_regime exit {r.returncode}: {(r.stderr or '').strip()[:300]}")
    return json.loads(r.stdout)


def diff(py: dict | None, cpp: dict | None, skip=()) -> list:
    """The fields that differ (exact: the C++ twin computes the same floats)."""
    if py is None or cpp is None:
        return [] if py is None and cpp is None else ['<record>']
    return sorted(k for k in set(py) | set(cpp) if k not in skip and py.get(k, KeyError) != cpp.get(k, KeyError))


def _record(data_root, rec: dict) -> None:
    try:
        f = folder(data_root) / 'parity.jsonl'
        f.parent.mkdir(parents=True, exist_ok=True)
        with open(f, 'a', encoding='utf-8') as fh:
            fh.write(json.dumps(rec, default=str) + '\n')
    except OSError as error:
        log.warning("market regime parity not recorded: %s", error)


def _gated(data_root, what: str, py: dict | None, cpp_args: list, skip=()) -> dict | None:
    """The C++ record when the engine is cpp and it equals `py` field by field, else `py`."""
    name, why = engine(data_root)
    if name != 'cpp':
        LAST_CHECK[what] = 'python'
        return py
    LAST_CHECK[what] = 'checked'
    line = {'time': datetime.datetime.now().isoformat(timespec='seconds'), 'what': what}
    try:
        cpp = _run_cpp(cpp_args)
        d = diff(py, cpp, skip)
        line.update(match=not d, differ=d[:20])
        if not d:
            line['published'] = 'cpp'
            _record(data_root, line)
            return cpp
        log.warning("market regime: C++ %s differs from Python's (%s): the Python record (fallback)", what, d[:5])
    except Exception as error:      # noqa: BLE001 - the Python record then
        line.update(match=False, error=f"{type(error).__name__}: {error}")
        log.warning("market regime: C++ %s failed (%s): the Python record (fallback)", what, error)
    line['published'] = 'python'
    LAST_CHECK[what] = 'checked: python (fallback)'
    _record(data_root, line)
    return py


# ------------------------------------------------------------------ the SIP run (intraday)
def _for_run_python(data_root, now: datetime.datetime) -> tuple[dict | None, bool]:
    cfg = read_config(data_root)
    rec = read(data_root)
    if rec is None:
        return None, False
    try:
        price, when = _cached_price(Path(data_root), cfg['symbol'], now)
    except Exception:                                   # noqa: BLE001 - the cache is optional
        price = None
    if price:
        return intraday(rec, price, when, cfg), True
    return rec, False


def for_run(data_root, now: datetime.datetime, write_back: bool = True) -> dict | None:
    """The SIP run's regime: the file, moved to SPY's live price from the shared 1 minute bar cache when it has a bar
    under 15 minutes old (written back, so every reader sees it; write_back False: never, the --print-settings
    record); None without a regime file. With the engine at cpp the C++ record (osa_market_regime for-run) when it
    equals this one."""
    nn = now if now.tzinfo else now.astimezone()
    args = ['for-run', '--data', _data_arg(data_root), '--now', nn.isoformat(timespec='seconds')]
    if engine(data_root)[0] == 'cpp' and check_off(data_root)[0]:
        # C++ only: the Python record only on a C++ error. Written back on the same rule as the Python path (a
        # live price in the 1 minute bar cache under 15 minutes old moved the record)
        rec = _cpp_only(data_root, 'for-run', args, lambda: _for_run_python(data_root, now)[0])
        moved = _moved(data_root, now)
    else:
        rec, moved = _for_run_python(data_root, now)
        rec = _gated(data_root, 'for-run', rec, args)
    if moved and rec is not None and write_back:
        try:
            write(rec, data_root)
        except OSError as error:
            log.warning("market regime not written: %s", error)
    return rec


def _moved(data_root, now: datetime.datetime) -> bool:
    """_for_run_python's write-back rule without its record: a regime file and a cached live price."""
    cfg = read_config(data_root)
    if read(data_root) is None:
        return False
    try:
        price, _ = _cached_price(Path(data_root), cfg['symbol'], now)
    except Exception:                                   # noqa: BLE001 - the cache is optional
        price = None
    return bool(price)


def _cached_price(data_root: Path, symbol: str, now: datetime.datetime):
    day = now.strftime('%Y-%m-%d')
    for base in (data_root / 'var' / 'osa_sip' / 'cache' / 'bars1m', data_root / 'proc' / 'osa_sip' / 'cache' / 'bars1m'):
        path = base / day / f'{symbol}.json'
        if path.exists():
            rows = json.loads(path.read_text())
            if not rows:
                return None, ''
            last = rows[-1]
            t = last.get('t')
            ts = datetime.datetime.fromisoformat(str(t).replace('Z', '+00:00')) if isinstance(t, str) else \
                datetime.datetime.fromtimestamp(float(t) / (1000 if float(t) > 1e11 else 1), datetime.timezone.utc)
            nn = now if now.tzinfo else now.astimezone()
            if abs((nn - ts).total_seconds()) > 900:
                return None, ''
            return float(last['c']), ts.astimezone(nn.tzinfo).isoformat(timespec='minutes')
    return None, ''


# ------------------------------------------------------------------ the nightly job
MIN_SESSIONS = 200          # the 200 day average needs them
MAX_BAR_AGE_DAYS = 5        # a last bar older than this is a cached or stale answer: refused


def sanity_problem(rec, today: datetime.date) -> str:
    """'' when a refreshed record is sane and fresh (osa_prod osa_market_regime.sh: a state, a symbol, at least 200
    sessions, a last close > 0 and a last bar from the last 5 days), else why it is refused."""
    if not isinstance(rec, dict):
        return 'no record'
    if not isinstance(rec.get('state'), str):
        return 'no state'
    if not isinstance(rec.get('symbol'), str):
        return 'no symbol'
    if not isinstance(rec.get('sessions'), int) or rec['sessions'] < MIN_SESSIONS:
        return f"{rec.get('sessions')} sessions (< {MIN_SESSIONS})"
    if not isinstance(rec.get('last_close'), (int, float)) or not rec['last_close'] > 0:
        return f"last close {rec.get('last_close')}"
    oldest = (today - datetime.timedelta(days=MAX_BAR_AGE_DAYS)).isoformat()
    if not isinstance(rec.get('last_date'), str) or rec['last_date'] < oldest:
        return f"stale last bar {rec.get('last_date')} (before {oldest})"
    return ''


def refresh(data_root=None, bars_file: Path | None = None, out_root=None, dry_run: bool = False,
            now: datetime.datetime | None = None, generated: str | None = None) -> dict:
    """The nightly refresh. A record that fails sanity_problem() raises ValueError and leaves regime.json as it was;
    dry_run computes and checks but writes nothing. now / generated are test hooks (the day of the staleness check,
    the record's generated time)."""
    cfg = read_config(data_root)
    if bars_file:
        lines = Path(bars_file).read_text(encoding='utf-8').splitlines()
    else:
        from . import alpaca_bars                   # Alpaca daily bars in Python (osa_fetch is osa_prod's)
        lines = alpaca_bars.daily_lines([cfg['symbol']], '2y')
    bars = []
    for line in lines:
        try:
            j = json.loads(line)
        except ValueError:
            continue
        if j.get('k') == 'd' and j.get('s') == cfg['symbol']:
            bars.append(j)
    if not generated:
        generated = (now or datetime.datetime.now().astimezone()).isoformat(timespec='seconds')   # = compute()'s default
    if engine(data_root)[0] == 'cpp':               # the C++ compute of the same bars, the same config and time
        import tempfile
        with tempfile.TemporaryDirectory(prefix='regime_') as tmp:
            bf, cf = Path(tmp) / 'bars.jsonl', Path(tmp) / 'config.json'
            bf.write_text('\n'.join(lines) + '\n', encoding='utf-8')
            cf.write_text(json.dumps({k: v for k, v in cfg.items()}), encoding='utf-8')
            args = ['compute', '--bars', str(bf), '--config', str(cf), '--generated', generated]
            if check_off(data_root)[0]:
                rec = _cpp_only(data_root, 'refresh', args,
                                lambda: compute(bars, cfg, datetime.datetime.fromisoformat(generated)))
            else:
                rec = _gated(data_root, 'refresh', compute(bars, cfg, datetime.datetime.fromisoformat(generated)), args)
    else:
        rec = compute(bars, cfg, datetime.datetime.fromisoformat(generated))
    why = sanity_problem(rec, (now or datetime.datetime.now().astimezone()).date())
    if why:
        raise ValueError(f'the refresh looks wrong ({why}): regime.json kept')
    if dry_run:
        return rec
    write(rec, out_root or data_root)
    log.info("market regime: %s", describe(rec))
    return rec


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog='python -m osa_sip.market_regime', description='The shared market regime')
    ap.add_argument('command', choices=['refresh', 'show'])
    ap.add_argument('--data', type=Path, default=None, help='the OSA data folder (default $OSA_DATA)')
    ap.add_argument('--out', type=Path, help='write under this data root instead of --data')
    ap.add_argument('--bars', type=Path, help='daily bars as feed lines instead of a fetch')
    ap.add_argument('--dry-run', action='store_true', help='refresh: print the new record, write nothing')
    ap.add_argument('--now', help='refresh: the time of the staleness check (ISO, test hook)')
    ap.add_argument('--generated', help='refresh: the record\'s generated time (ISO, test hook)')
    a = ap.parse_args(argv)
    os.environ['TZ'] = 'America/New_York'     # the bar dates and the staleness day are ET whatever the caller set
    if hasattr(time, 'tzset'):
        time.tzset()
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    if a.command == 'show':
        rec = read(a.data)
        print(describe(rec))
        if rec:
            print(json.dumps(rec, indent=1, sort_keys=True))
        return 0 if rec else 1
    try:
        now = datetime.datetime.fromisoformat(a.now) if a.now else None
    except ValueError:
        print(f'--now is not an ISO time: {a.now}', file=sys.stderr)
        return 64
    try:
        rec = refresh(a.data, a.bars, a.out, dry_run=a.dry_run, now=now, generated=a.generated)
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as error:
        print(f'ERROR {error}', file=sys.stderr)
        return 1
    if a.dry_run:
        print(json.dumps(rec, indent=1, sort_keys=True))
        return 0
    print(describe(rec))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
