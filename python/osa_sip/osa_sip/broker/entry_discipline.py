# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Entry discipline (design rule 11/12, after NSPR: an after-hours news buy at the VWAP on the first touch down, a sub-$1,
$36M cap, toxicity 55 name that faded into an offering, -$207). Two simple rules, read from the entry's row and this
session's CLOSED 1 minute bars (bar_cache, no network):

  R1 ext_toxic        pre-market (04:00-09:30) and after hours (16:00-20:00) only: refuse a buy when the price is
                      under entry_ext_max_price, the market cap under entry_ext_min_cap, the toxicity at or over
                      entry_ext_max_toxicity, or the session's $ volume BEFORE the latest news (the row's
                      News_Hot_Time, else the start of the latest volume spike) is under entry_ext_prenews_dollars
                      (the old floor counted the spike's own volume: NSPR was refused at 16:05 at $204K and passed at
                      16:08 on the spike). Unknown inputs never refuse.
  R2 vwap rules      a buy at or over the session VWAP (the last closed bar's close within entry_vwap_band_pct of it,
                      or over it) needs a pattern first: a hold at the VWAP (entry_vwap_hold_bars closes at / over it
                      with lows near it) then a break above it, a flush under the VWAP then a reclaim (a close back
                      over it), or a confirmed ABCD C (a higher low over A with a reversal bar). Without one it is
                      'vwap_first_touch'; more than entry_vwap_max_ext_pct over the VWAP is 'vwap_chase' (0 = no such
                      check). A buy under the VWAP needs the reclaim's higher low ('vwap_no_reclaim'): never into a
                      falling flush. Fewer than entry_vwap_min_bars session bars: no VWAP yet, never refuses.

Four separate verdicts (rules): ext_toxic (R1), vwap_core (R2: first touch), vwap_chase and vwap_no_reclaim (the
last two each with its own off | shadow | on setting, entry_vwap_chase / entry_vwap_no_reclaim, default shadow).
entry_discipline 'off' (default): nothing. 'shadow': one 'discipline_shadow' ledger line per rule per evaluated entry
{rule, would, reasons, numbers}, the decision never changes. 'on': ext_toxic and vwap_core refuse the buy, chase and
no_reclaim only when their own setting is 'on' (tested, not enabled). Everything here is pure (no I/O) and never raises: an error is an 'allow' with the error noted.
"""
from __future__ import annotations

import pandas as pd

MODES = ('off', 'shadow', 'on')
EXT = ('pre', 'post')
SPIKE_X = 5.0               # a spike bar: volume >= 5x the mean of up to 20 prior session bars ...
SPIKE_DOLLARS = 25_000.0    # ... and at least $25k traded (the fuel shadow's burst rule, pre_buy.fuel_shadow)
SPIKE_AVG = 20
WARMUP = 2            # R2 reads holds / flushes from the 3rd session bar on (the VWAP is still forming before)


def mode(settings) -> str:
    v = str(getattr(settings, 'entry_discipline', 'off') or 'off').strip().lower()
    return v if v in MODES else 'off'


def _num(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None


def _cap(row):
    cap = _num((row or {}).get('Market_Cap'))
    if cap is None or cap <= 0:
        return None
    return cap * 1e6 if cap < 1e5 else cap        # Finviz exports carry millions (toxicity.market_cap)


def _naive(t):
    t = pd.Timestamp(t)
    if t.tzinfo is not None:
        t = t.tz_convert('America/New_York').tz_localize(None)
    return t


def session_bars(m1, now, phase) -> pd.DataFrame:
    """The session's closed 1 minute bars (start + 1 min <= now), naive Eastern, oldest first."""
    if m1 is None or len(m1) == 0:
        return pd.DataFrame(columns=['Open', 'High', 'Low', 'Close', 'Volume'])
    t = _naive(now)
    b = m1.sort_index()
    b = b[(b.index.normalize() == t.normalize()) & (b.index + pd.Timedelta(minutes=1) <= t)]
    tm = b.index.hour * 60 + b.index.minute
    if phase == 'pre':
        b = b[(tm >= 240) & (tm < 570)]
    elif phase == 'post':
        b = b[(tm >= 960) & (tm < 1200)]
    else:
        b = b[(tm >= 570) & (tm < 960)]
    return b


def _vwaps(b: pd.DataFrame) -> pd.Series:
    """The running session VWAP after each bar (typical price x volume)."""
    v = b['Volume'].astype(float).fillna(0)
    tp = (b['High'].astype(float) + b['Low'].astype(float) + b['Close'].astype(float)) / 3
    cv = v.cumsum()
    return ((tp * v).cumsum() / cv.where(cv > 0)).ffill()


def spike_start(b: pd.DataFrame):
    """The first bar of the session's latest volume spike (None when there is none). The session's first bar is never
    an onset (there is nothing before it to compare with)."""
    v = b['Volume'].astype(float).fillna(0)
    c = b['Close'].astype(float)
    avg = v.shift(1).rolling(SPIKE_AVG, min_periods=1).mean()
    hit = (avg.notna() & (v >= SPIKE_X * avg) & (v * c >= SPIKE_DOLLARS)).astype(bool)
    onset = hit & ~hit.shift(1, fill_value=False).astype(bool)
    idx = onset[onset].index
    return idx[-1] if len(idx) else None


def ext_toxic(row: dict, phase, price, sess: pd.DataFrame, settings) -> dict | None:
    """R1 (None outside the pre-market / after hours)."""
    if phase not in EXT:
        return None
    s = settings
    reasons, nums = [], {}
    p = _num(price)
    cap = _cap(row)
    tox = _num(row.get('Toxicity'))
    nums.update(price=p, market_cap=cap, toxicity=tox)
    if p is not None and p < float(s.entry_ext_max_price):
        reasons.append(f"price {p:.4g} under ${s.entry_ext_max_price:g}")
    if cap is not None and cap < float(s.entry_ext_min_cap):
        reasons.append(f"market cap ${cap / 1e6:.1f}M under ${float(s.entry_ext_min_cap) / 1e6:g}M")
    if tox is not None and tox >= float(s.entry_ext_max_toxicity):
        reasons.append(f"toxicity {tox:g} >= {s.entry_ext_max_toxicity:g}")
    floor = float(s.entry_ext_prenews_dollars or 0)
    if floor > 0:
        if sess is None or len(sess) == 0 or float(sess['Volume'].fillna(0).sum()) <= 0:
            nums['prenews_basis'] = 'no bars'
        else:
            cut, basis = None, ''
            pub = str(row.get('News_Hot_Time') or '').strip()
            if pub and pub.lower() not in ('nan', 'none'):
                try:
                    t = _naive(pub)
                    # a news time outside this session (before its first bar, yesterday, or later) is ignored
                    if sess.index[0] < t <= sess.index[-1] + pd.Timedelta(minutes=1):
                        cut, basis = t, 'news_time'
                except (ValueError, TypeError):
                    cut = None
            if cut is None:
                cut = spike_start(sess)
                basis = 'spike_start' if cut is not None else 'no_spike'
            pre = sess if cut is None else sess[sess.index < cut]
            if basis == 'no_spike':
                nums.update(prenews_basis='no_spike')     # no news cut and no spike: nothing to measure before
            elif len(pre) == 0:
                nums.update(prenews_basis=f"{basis}: no bars before")      # unknown: allowed
            else:
                dollars = float((pre['Volume'].astype(float).fillna(0) * pre['Close'].astype(float)).sum())
                nums.update(prenews_dollars=round(dollars), prenews_basis=basis, prenews_cut=cut.strftime('%H:%M'),
                            prenews_bars=int(len(pre)))
                if dollars < floor:
                    reasons.append(f"pre-news session $ volume {dollars:,.0f} under {floor:,.0f} ({basis})")
    return {'rule': 'ext_toxic', 'would': 'refuse' if reasons else 'allow', 'reasons': reasons, 'numbers': nums}


def _hold_break(b, vw, band, hold):
    """The index of the latest break: >= hold consecutive closes at / over the VWAP with lows within the band of it,
    then a close over VWAP + band (None when there is none)."""
    c, lo = b['Close'].astype(float).values, b['Low'].astype(float).values
    w = vw.values
    run, last = 0, None
    for i in range(WARMUP, len(b)):
        if run >= hold and c[i] > w[i] * (1 + band):
            last, run = i, 0
            continue
        if c[i] >= w[i] * (1 - band) and lo[i] <= w[i] * (1 + band):
            run += 1
        elif c[i] < w[i] * (1 - band):
            run = 0
    return last


def _flush_reclaim(b, vw, band):
    """(reclaim index or None, higher_low) after the session's latest flush (a run of lows under VWAP - band, from bar
    WARMUP on): the reclaim = the first later close back at / over the VWAP; higher_low = the last bar green with its
    low over the low of the flush before it (within the last 5 bars)."""
    c, lo, o = (b[k].astype(float).values for k in ('Close', 'Low', 'Open'))
    w = vw.values
    under = [i >= WARMUP and lo[i] < w[i] * (1 - band) for i in range(len(b))]

    def run_low(end):
        f = max((i for i in range(end + 1) if under[i]), default=None)
        if f is None:
            return None, None
        k = f
        while k - 1 >= 0 and under[k - 1]:
            k -= 1
        return f, lo[k:f + 1].min()

    j = len(b) - 1
    f, _ = run_low(j)
    if f is None:
        return None, False
    reclaim = next((x for x in range(f + 1, len(b)) if c[x] >= w[x]), None)
    pf, plow = run_low(j - 1) if j >= 1 else (None, None)
    higher = bool(pf is not None and j - pf <= 5 and lo[j] > plow and c[j] > o[j])
    return reclaim, higher


def _abcd_c(b, vw, band):
    """A confirmed ABCD C: B the session's highest high, A the lowest low before it, C the lowest low after B, over A
    and holding at / over the VWAP (within the band), then a reversal bar after C (a green close over the prior
    bar's high) and the last bar's low still over C. The reversal bar's index, else None."""
    if len(b) < 5:
        return None
    h, lo, c, o = (b[k].astype(float).values for k in ('High', 'Low', 'Close', 'Open'))
    w = vw.values
    bi = int(h.argmax())
    if bi < 1 or bi >= len(b) - 2:
        return None
    a = lo[:bi].min()
    ci = bi + 1 + int(lo[bi + 1:].argmin())
    if lo[ci] <= a or ci >= len(b) - 1 or lo[ci] < w[ci] * (1 - band):
        return None
    rev = next((j for j in range(ci + 1, len(b)) if c[j] > o[j] and c[j] > h[j - 1]), None)
    return rev if rev is not None and lo[-1] > lo[ci] else None


VWAP_RULES = ('vwap_core', 'vwap_chase', 'vwap_no_reclaim')
SUB_MODES = ('off', 'shadow', 'on')


def _sub(settings, name) -> str:
    v = str(getattr(settings, name, 'shadow') or 'shadow').strip().lower()
    return v if v in SUB_MODES else 'shadow'


def vwap_rules(sess: pd.DataFrame, settings, price=None) -> list[dict]:
    """R2 from the session's closed 1 minute bars (any session) and the buy (limit) price, as three verdicts:
      vwap_core        the owner's rule: a buy at the VWAP (the range from the buy price to the last close reaches VWAP -
                       band) or over it needs a hold-and-break, a flush-and-reclaim or a confirmed ABCD C completed in
                       the last entry_vwap_pattern_bars bars, with the buy price not over entry_vwap_max_ext_pct over
                       the VWAP ('vwap_first_touch'); enforced in 'on'
      vwap_chase       the buy price more than entry_vwap_max_ext_pct over the VWAP (0 = off); entry_vwap_chase
      vwap_no_reclaim  the buy price and the last close under VWAP - band without a higher low; entry_vwap_no_reclaim
    A rule whose own setting is 'off' gives no verdict; 'enforce' says whether 'on' mode refuses on it."""
    s = settings
    band = float(s.entry_vwap_band_pct) / 100
    max_ext = float(s.entry_vwap_max_ext_pct or 0)
    recent = int(getattr(s, 'entry_vwap_pattern_bars', 15) or 15)
    chase_mode = _sub(s, 'entry_vwap_chase') if max_ext > 0 else 'off'
    nr_mode = _sub(s, 'entry_vwap_no_reclaim')
    rules = [('vwap_core', True), ('vwap_chase', chase_mode == 'on'), ('vwap_no_reclaim', nr_mode == 'on')]
    rules = [(r, e) for r, e in rules if not (r == 'vwap_chase' and chase_mode == 'off')
             and not (r == 'vwap_no_reclaim' and nr_mode == 'off')]
    nums = {'bars': int(len(sess))}
    if len(sess) < int(s.entry_vwap_min_bars) or float(sess['Volume'].fillna(0).sum()) <= 0:
        return [{'rule': r, 'would': 'allow', 'reasons': [], 'enforce': e, 'numbers': {**nums, 'note': 'no vwap yet'}}
                for r, e in rules]
    vw = _vwaps(sess)
    last, vwap = float(sess['Close'].iloc[-1]), float(vw.iloc[-1])
    buy = _num(price)
    buy = buy if buy and buy > 0 else last
    ext = 100 * (buy / vwap - 1)
    n = len(sess) - 1
    fresh = lambda i: i is not None and n - i < recent
    hb = _hold_break(sess, vw, band, int(s.entry_vwap_hold_bars))
    rc, higher_low = _flush_reclaim(sess, vw, band)
    ab = _abcd_c(sess, vw, band)
    near = max_ext <= 0 or ext <= max_ext
    pattern = near and (fresh(hb) or fresh(rc) or fresh(ab))
    nums.update(last=round(last, 4), buy=round(buy, 4), vwap=round(vwap, 4), vwap_ext_pct=round(ext, 2),
                last_ext_pct=round(100 * (last / vwap - 1), 2),
                hold_break_ago=None if hb is None else n - hb, reclaim_ago=None if rc is None else n - rc,
                abcd_c_ago=None if ab is None else n - ab, higher_low=higher_low, pattern=pattern)
    under = max(buy, last) < vwap * (1 - band)
    why = {
        'vwap_core': [] if under or pattern else
        [f"vwap_first_touch: buy {buy:.4g} {ext:+.1f}% vs the VWAP {vwap:.4g} (last {last:.4g}), no hold-and-break, "
         f"flush-and-reclaim or ABCD C in the last {recent} bars"],
        'vwap_chase': [f"vwap_chase: buy {buy:.4g} {ext:.1f}% over the VWAP {vwap:.4g} (> {max_ext:g}%)"]
        if max_ext > 0 and ext > max_ext else [],
        'vwap_no_reclaim': [f"vwap_no_reclaim: buy {buy:.4g} {ext:.1f}% under the VWAP {vwap:.4g}, no higher low"]
        if under and not higher_low else [],
    }
    return [{'rule': r, 'would': 'refuse' if why[r] else 'allow', 'reasons': why[r], 'enforce': e, 'numbers': nums}
            for r, e in rules]


def evaluate(row: dict, phase, price, m1, now, settings) -> list[dict]:
    """The verdicts for one entry (R1 ext_toxic in an extended session, then the VWAP rules); never raises."""
    out = []
    try:
        sess = session_bars(m1, now, phase)
    except Exception as error:      # noqa: BLE001
        sess = session_bars(None, now, phase)
        out.append({'rule': 'bars', 'would': 'allow', 'reasons': [], 'enforce': False,
                    'numbers': {'error': str(error)[:120]}})
    try:
        r = ext_toxic(row, phase, price, sess, settings)
        if r:
            out.append({**r, 'enforce': True})
    except Exception as error:      # noqa: BLE001 - a check never blocks on an error
        out.append({'rule': 'ext_toxic', 'would': 'allow', 'reasons': [], 'enforce': False,
                    'numbers': {'error': str(error)[:120]}})
    try:
        out += vwap_rules(sess, settings, price)
    except Exception as error:      # noqa: BLE001
        out.append({'rule': 'vwap_core', 'would': 'allow', 'reasons': [], 'enforce': False,
                    'numbers': {'error': str(error)[:120]}})
    return out


def tags(verdict: dict) -> list[str]:
    """The reasons' kinds without their numbers (price, market, toxicity, pre-news, vwap_first_touch: ...)."""
    return [str(r).split(' ')[0].rstrip(':') for r in verdict.get('reasons') or []]


def refusal(verdicts: list[dict]) -> str:
    """The 'on' mode refusal reason from the enforced rules ('' when they all allow)."""
    why = [f"{v['rule']}: {'; '.join(v['reasons'])}" for v in verdicts
           if v.get('would') == 'refuse' and v.get('enforce')]
    return ('entry discipline ' + ' | '.join(why)) if why else ''
