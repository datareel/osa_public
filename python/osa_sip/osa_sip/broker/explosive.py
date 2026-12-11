# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Explosive runner mode and the big gainer exit (design rule 11/05, LABT +306 %: "we need to get this to make money off the
runners"). Pure functions on 5 minute bars, no I/O; the trader (broker/trader.py) wires them in.

Explosive runner (setting explosive_runner 'off' | 'shadow' | 'on'): a list row qualifies at a closed 5 minute bar
when all of these hold (thresholds are settings, explosive_*):
  - the session is one of explosive_sessions (default regular and post; see settings.py for why not pre-market)
  - up explosive_min_gain_pct (50) % or more from the previous regular close
  - the day's volume (from 04:00) explosive_min_rvol (5) x or more the 20 day average daily volume, and the day's
    dollar volume explosive_min_dollar_volume ($5M) or more
  - the last close above the day's VWAP (from 04:00) and at or above the 5 minute EMA9
  - higher lows: the lowest low of the last 3 bars over the lowest low of the 3 before them
  - no fade: the last close at least explosive_min_hod_frac (0.8) of the day's high
  - a fresh news item of its own only with explosive_require_news (default off: news is a bonus, recorded)
  A fast 3x ETF (etf_policy's effective list) qualifies at explosive_etf_min_gain_pct / explosive_etf_min_rvol.
Then ('on'): the step 2 score / grid and the step 3 VWAP extension gate are skipped (explosive_skip), the buy is one
limit explosive_entry_pad_pct over the last price at explosive_size_factor x the position limit, the stop the highest
of the 3 bar low, explosive_stop_vwap_frac x VWAP and explosive_stop_max_pct under the buy, no Target 1 sale: a
resting cap explosive_cap_pct over the buy, and out on explosive_trail_closes 5 minute closes in a row under the EMA9
(or the stop, or the normal flatten). 'shadow': no order changes; a runner_shadow ledger line with the would-be entry,
stop and exit plan, and a runner_shadow_exit line when that exit would have fired.

Big gainer exit (big_gainer_exit 'off' | 'on'): an entry up big_gainer_min_gain_pct (20) % or more on the day, or a
qualified explosive runner, sells big_gainer_t1_frac (1/3) at Target 1 and trails the rest on the same EMA9 rule
(the list's stop kept); other entries keep their exits.
Not financial advice: rules based estimates from past behavior.
"""

from __future__ import annotations

import datetime

import pandas as pd

from .strategy import px

OPEN, CLOSE = datetime.time(9, 30), datetime.time(16, 0)
DAY_START = datetime.time(4, 0)
RUNNER, PARTIAL = 'runner', 'partial'           # the Exit_Plan of an entry (entry_levels levels)
SKIPPABLE = ('step2', 'vwap_ext')


def _naive(bars: pd.DataFrame | None) -> pd.DataFrame:
    if bars is None or getattr(bars, 'empty', True):
        return pd.DataFrame()
    df = bars
    if df.index.tz is not None:
        df = df.tz_convert('America/New_York').tz_localize(None)
    return df[~df.index.duplicated(keep='last')].sort_index()


def closed_bars(bars: pd.DataFrame | None, now: datetime.datetime, minutes: int = 5) -> pd.DataFrame:
    """The bars (any day) closed by `now` (naive Eastern)."""
    df = _naive(bars)
    if df.empty:
        return df
    return df[df.index + pd.Timedelta(minutes=minutes) <= pd.Timestamp(now)]


def prev_close(bars: pd.DataFrame | None, now: datetime.datetime) -> float | None:
    """The last regular-session close before today, from the bars."""
    df = closed_bars(bars, now)
    if df.empty:
        return None
    t = df.index
    ref = df[(t.date < now.date()) & (t.time >= OPEN) & (t.time < CLOSE)]
    if ref.empty:
        return None
    c = float(ref['Close'].iloc[-1])
    return c if c > 0 else None


def today(bars: pd.DataFrame | None, now: datetime.datetime) -> pd.DataFrame:
    """Today's closed 5 minute bars from 04:00 with the running EMA9 (seeded on the first bar), the VWAP (typical
    price x volume from 04:00), the high of day, the cumulative volume and dollar volume."""
    df = closed_bars(bars, now)
    if df.empty:
        return df
    df = df[(df.index.date == now.date()) & (df.index.time >= DAY_START)].copy()
    if df.empty:
        return df
    vol = df['Volume'].fillna(0).astype(float) if 'Volume' in df else pd.Series(0.0, index=df.index)
    tp = (df['High'] + df['Low'] + df['Close']) / 3
    df['EMA9'] = df['Close'].ewm(span=9, adjust=False).mean()
    cv = vol.cumsum()
    pv = (tp * vol).cumsum()
    df['VWAP'] = (pv / cv.where(cv > 0)).fillna(df['Close'])
    df['HOD'] = df['High'].cummax()
    df['CumVol'] = cv
    df['CumDollar'] = pv
    return df


def daily_close(daily: pd.DataFrame | None, day: datetime.date) -> float | None:
    """The last daily close before `day`."""
    d = _naive(daily)
    if d.empty or 'Close' not in d:
        return None
    d = d[d.index.date < day]
    return float(d['Close'].iloc[-1]) if len(d) and float(d['Close'].iloc[-1]) > 0 else None


def avg_daily_volume(daily: pd.DataFrame | None, day: datetime.date, n: int = 20) -> float | None:
    """The average volume of the last n daily bars before `day`."""
    d = _naive(daily)
    if d.empty or 'Volume' not in d:
        return None
    d = d[d.index.date < day]
    if len(d) < 5:
        return None
    v = float(d['Volume'].iloc[-n:].mean())
    return v if v > 0 else None


def features(bars: pd.DataFrame | None, now: datetime.datetime, adv: float | None,
             ref_close: float | None = None) -> dict:
    """The qualifying reads at the last closed 5 minute bar ({} without today's bars or a previous close)."""
    day = today(bars, now)
    pc = prev_close(bars, now) or ref_close     # the bars' previous close, else the daily bars' (ref_close)
    if day.empty or not pc:
        return {}
    last = day.iloc[-1]
    lows = day['Low'].to_numpy()
    hl = bool(len(lows) >= 6 and min(lows[-3:]) > min(lows[-6:-3]))
    close = float(last['Close'])
    above = (day['Close'] > day['VWAP']).to_numpy()
    streak = 0
    for a in above[::-1]:                   # the last closes above the VWAP in a row
        if not a:
            break
        streak += 1
    vols = day['Volume'].fillna(0).to_numpy() if 'Volume' in day else None
    # the reclaim bar: the first close back over the VWAP after a close at / under it (None: no reclaim in the day)
    rv = None
    if 0 < streak < len(day) and vols is not None:
        i = len(day) - streak
        rv = bool(vols[i] > vols[i - 1])
    return {'bar': day.index[-1].strftime('%H:%M'), 'close': close, 'prev_close': round(pc, 4),
            'gain_pct': round((close / pc - 1) * 100, 2), 'volume': float(last['CumVol']),
            'adv': round(adv) if adv else None, 'rvol': round(float(last['CumVol']) / adv, 2) if adv else None,
            'dollar_volume': round(float(last['CumDollar'])), 'vwap': round(float(last['VWAP']), 4),
            'ema9': round(float(last['EMA9']), 4), 'hod': float(last['HOD']),
            'hod_frac': round(close / float(last['HOD']), 3) if float(last['HOD']) > 0 else None,
            'higher_lows': hl, 'low3': float(min(lows[-3:])) if len(lows) >= 3 else float(lows.min()),
            'vwap_closes': streak, 'reclaim_volume_up': rv, 'bars': int(len(day))}


def thresholds(settings, etf: bool = False) -> tuple[float, float]:
    """(min gain %, min rvol) for a stock, or for a fast 3x ETF (its own, when set > 0)."""
    gain, rvol = float(settings.explosive_min_gain_pct), float(settings.explosive_min_rvol)
    if etf:
        gain = float(settings.explosive_etf_min_gain_pct or 0) or gain
        rvol = float(settings.explosive_etf_min_rvol or 0) or rvol
    return gain, rvol


def misses(f: dict, settings, phase: str | None, etf: bool = False, news: bool = False) -> list[str]:
    """The checks a row fails ([] = qualified)."""
    if phase not in (settings.explosive_sessions or []):
        return [f"session {phase or 'closed'} not in explosive_sessions"]
    if not f:
        return ['no bars today or no previous close']
    gain, rvol = thresholds(settings, etf)
    out = []
    if f['gain_pct'] < gain:
        out.append(f"gain {f['gain_pct']:.0f}% < {gain:g}%")
    if f.get('rvol') is None:
        out.append('no 20 day average volume')
    elif f['rvol'] < rvol:
        out.append(f"volume {f['rvol']:.1f}x < {rvol:g}x")
    if f['dollar_volume'] < settings.explosive_min_dollar_volume:
        out.append(f"$ volume {f['dollar_volume']:,.0f} < {settings.explosive_min_dollar_volume:,.0f}")
    need = max(1, int(getattr(settings, 'runner_vwap_closes', 1) or 1))
    if f.get('vwap_closes', 1 if f['close'] > f['vwap'] else 0) < need:
        out.append(f"{f.get('vwap_closes', 0)} of the last {need} closes above VWAP")
    elif getattr(settings, 'runner_reclaim_volume_rising', False) and f.get('reclaim_volume_up') is False \
            and f.get('vwap_closes', 0) <= need + 1:
        out.append('VWAP reclaim bar on falling volume')
    if f['close'] < f['ema9']:
        out.append('close under EMA9')
    if not f['higher_lows']:
        out.append('no higher lows')
    if f['hod_frac'] is None or f['hod_frac'] < settings.explosive_min_hod_frac:
        out.append(f"close {f['hod_frac']} of the high < {settings.explosive_min_hod_frac:g}")
    if settings.explosive_require_news and not news:
        out.append('no fresh news of its own')
    return out


def gain_pct(bars: pd.DataFrame | None, now: datetime.datetime, row: dict | None = None,
             ref_close: float | None = None) -> float | None:
    """The day's % gain at the last closed bar from the previous regular close (the row's Gainer_Change, a fraction,
    when the bars cannot tell)."""
    day = today(bars, now)
    pc = prev_close(bars, now) or ref_close
    if not day.empty and pc:
        return round((float(day['Close'].iloc[-1]) / pc - 1) * 100, 2)
    try:
        g = float((row or {}).get('Gainer_Change'))       # a fraction (0.65 = +65 %)
        return round(g * 100, 2) if g == g else None
    except (TypeError, ValueError):
        return None


def entry_price(last: float, settings) -> float:
    return px(last * (1 + settings.explosive_entry_pad_pct / 100))


def stop_level(f: dict, entry: float, settings) -> float:
    """explosive_stop_mode 'highest': the highest of the last 3 bars' low, explosive_stop_vwap_frac x VWAP and
    explosive_stop_max_pct under the entry; 'lowest': the lower of the first two, never past that max. Always under
    the entry."""
    floor = entry * (1 - settings.explosive_stop_max_pct / 100)
    if getattr(settings, 'explosive_stop_mode', 'highest') == 'lowest':     # the wider of the two, never past -15 %
        s = max(min(f['low3'], f['vwap'] * settings.explosive_stop_vwap_frac), floor)
    else:
        s = max(f['low3'], f['vwap'] * settings.explosive_stop_vwap_frac, floor)
    if s >= entry:
        s = entry * (1 - settings.explosive_stop_max_pct / 100)
    return px(s)


def cap_level(entry: float, settings) -> float:
    """The resting target of a trailed position (a cap: the trail sells first)."""
    return px(entry * (1 + settings.explosive_cap_pct / 100))


# a runner cap CAP_OFF_PCT or more over the cost is no cap at all (personal core 11/27 "get rid of any hard cap" set
# explosive_cap_pct to 100000: a $2.74 entry got a $2,742.74 sell limit that never fills and a live broker could
# refuse). Such a runner gets no cap order: only its targets and the (trailing) stop work. A missing cap is not "off"
CAP_OFF_PCT = 1000.0


def cap_off(cap, cost) -> bool:
    return bool(cap) and cap > 0 and bool(cost) and cost > 0 and cap >= cost * (1 + CAP_OFF_PCT / 100)


def trail_due(bars: pd.DataFrame | None, now: datetime.datetime, since, n: int = 2) -> dict | None:
    """{'bar', 'close', 'ema9'} when the last n closed 5 minute bars that opened at or after `since` all closed under
    the day's EMA9, else None."""
    day = today(bars, now)
    if day.empty or since is None:
        return None
    since = pd.Timestamp(since)
    if since.tzinfo is not None:
        since = since.tz_convert('America/New_York').tz_localize(None)
    held = day[day.index >= since.floor('5min')]
    if len(held) < n or n <= 0:
        return None
    last = held.iloc[-n:]
    if bool((last['Close'] < last['EMA9']).all()):
        return {'bar': last.index[-1].strftime('%H:%M'), 'close': float(last['Close'].iloc[-1]),
                'ema9': round(float(last['EMA9'].iloc[-1]), 4)}
    return None


def first_qty(shares: int, frac: float) -> int:
    """The shares sold at Target 1 by the big gainer exit: frac of the position, at least 1, leaving at least 1."""
    if shares < 2:
        return shares
    return max(1, min(shares - 1, int(round(shares * frac))))


_ETF_CACHE: dict = {}


def fast_etfs(now: datetime.datetime | None = None, data_root=None, ttl: float = 60.0) -> set:
    """The fast 3x ETFs the trader may trade (etf_policy: the nightly effective list while fresh + the allowlist -
    the denylist), re-read at most every `ttl` seconds. Never raises: empty on a problem."""
    import os
    import time
    from pathlib import Path
    root = Path(data_root or os.environ.get('OSA_CORE_MAIN_DATA') or os.environ.get('OSA_DATA')
                or os.environ.get('OSAdata') or '~/osa_data').expanduser()
    key, t = str(root), time.time()
    hit = _ETF_CACHE.get(key)
    if hit is not None and t - hit[0] <= ttl:
        return hit[1]
    try:
        from .. import etf_policy, model_params
        try:
            p = model_params.read()['params']['sip']
        except Exception:                               # noqa: BLE001
            p = model_params.SIP_DEFAULTS
        out = set(etf_policy.allowed(p, etf_policy.read_record(root, now or datetime.datetime.now().astimezone())))
    except Exception:                                   # noqa: BLE001
        out = set()
    _ETF_CACHE[key] = (t, out)
    return out


_PREMIUM_CACHE: dict = {}
# The premium seed (the names the lists-side premium tier starts from): the trader's fallback while
# var/osa_sip_run_cpp/premium_effective.json does not exist yet, so a missing file never refuses them.
PREMIUM_SEED = ('PLTR', 'ALAB', 'NVDA', 'AMD', 'AVGO', 'TSLA', 'META', 'MU', 'SMCI', 'ARM', 'COIN', 'MSTR')
SLOT_COLUMNS = {'gainer': 'Gainer_Slot', 'news': 'News_Slot', 'etf': 'Etf_Slot', 'pick': 'Pick_Slot'}


def premium_names(data_root=None, ttl: float = 60.0) -> set:
    """The premium-tier names of the nightly var/osa_sip_run_cpp/premium_effective.json ('selected', else the keys of
    'names' / a plain list), re-read at most every `ttl` seconds. Never raises: empty without the file."""
    import json
    import os
    import time
    from pathlib import Path
    root = Path(data_root or os.environ.get('OSA_CORE_MAIN_DATA') or os.environ.get('OSA_DATA')
                or '~/osa_data').expanduser()
    key, t = str(root), time.time()
    hit = _PREMIUM_CACHE.get(key)
    if hit is not None and t - hit[0] <= ttl:
        return hit[1]
    path = root / 'var' / 'osa_sip_run_cpp' / 'premium_effective.json'
    try:
        doc = json.loads(path.read_text())
        names = doc.get('selected') or doc.get('names') or [] if isinstance(doc, dict) else doc
        out = {str(x).strip().upper() for x in names if str(x).strip()}
    except Exception as error:                          # noqa: BLE001 - no file yet: the seed list
        import logging
        logging.getLogger('osa_sip.broker').info("price tier: %s unreadable (%s): the premium seed list",
                                                 path, type(error).__name__)
        out = set(PREMIUM_SEED)
    _PREMIUM_CACHE[key] = (t, out)
    return out


def slot_mark(row: dict, column: str) -> bool:
    """A truthy list mark (True / 1 / 'True' / 'news'; not '', 0, False, NaN)."""
    v = (row or {}).get(column)
    if v is None or v == '':
        return False
    if isinstance(v, str):
        return v.strip().lower() not in ('', '0', 'false', 'nan', 'no', 'none')
    try:
        return bool(v) and v == v
    except Exception:                                   # noqa: BLE001
        return False


def screen_origin(row: dict) -> bool:
    """The row came from the gainers screen or the news / hot path: its Source names them (internal rows), or it
    carries the gainers screen's Gainer_Change or the news path's News_Hot_Rating (the list CSV has no Source)."""
    src = str((row or {}).get('Source') or '').lower()
    if 'gainer' in src or 'news' in src or 'hot' in src:
        return True
    for col in ('Gainer_Change', 'News_Hot_Rating'):
        v = (row or {}).get(col)
        if v is not None and str(v).strip().lower() not in ('', 'nan', 'none'):
            return True
    return False


def exempt_slot(row: dict, exempt) -> str:
    """The first exemption of price_tier_exempt the row holds ('' when none): a list spot (gainer, news, etf, pick)
    or gainer_screen (the row's origin is the gainers screen or the news / hot path, in every session)."""
    if 'gainer_screen' in [str(x).strip().lower() for x in exempt or ()] and screen_origin(row):
        return 'gainer_screen'
    for name in exempt or ():
        col = SLOT_COLUMNS.get(str(name).strip().lower())
        if col and slot_mark(row, col):
            return str(name).strip().lower()
    return ''


def premium_row(row: dict) -> bool:
    v = (row or {}).get('Premium_Slot')
    if v is None or v == '':
        return False
    if isinstance(v, str):
        return v.strip().lower() not in ('', '0', 'false', 'nan', 'no')
    try:
        return bool(v) and v == v
    except Exception:                                   # noqa: BLE001
        return False


def vwap_guard(bars: pd.DataFrame | None, now: datetime.datetime, settings) -> tuple[bool, str]:
    """The align bypass guard (the explosive runner's VWAP rule): the last runner_vwap_closes finished 5 minute closes
    above the day's VWAP (from 04:00), and a fresh reclaim within them on rising volume with
    runner_reclaim_volume_rising. (ok, why not / what held)."""
    day = today(bars, now)
    if day.empty:
        return False, 'no bars today'
    need = max(1, int(getattr(settings, 'runner_vwap_closes', 2) or 1))
    above = (day['Close'] > day['VWAP']).to_numpy()
    streak = 0
    for a in above[::-1]:
        if not a:
            break
        streak += 1
    if streak < need:
        return False, f"{streak} of the last {need} closes above VWAP"
    if getattr(settings, 'runner_reclaim_volume_rising', False) and streak < len(day) and streak <= need + 1:
        vols = day['Volume'].fillna(0).to_numpy() if 'Volume' in day else None
        i = len(day) - streak
        if vols is not None and not vols[i] > vols[i - 1]:
            return False, 'VWAP reclaim bar on falling volume'
    return True, f"{streak} closes above VWAP {float(day['VWAP'].iloc[-1]):.4g}"
