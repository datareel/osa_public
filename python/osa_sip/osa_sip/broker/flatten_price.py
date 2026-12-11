# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The limit flatten's price (trader._flatten, the overnight carry flatten): a sane reference, a bid only inside a band,
and the re-price ladder. Pure functions: the trader gathers the inputs (the broker's quote_details, the bars, the
dry run's price) and places / replaces the orders.

Why (11/12, paper): the 19:55 after-hours flatten priced NTHI / MTRI from the last cached bar close, 2-4 hours old,
and never re-priced; both stayed overnight. On 11/13 a manual sell priced from a junk pre-market bid (7.51 against
an 18.35 close) sold MTRI about $380 too low. So:
  reference   the quote's last trade when it is at most ext_flatten_quote_max_age_sec old, else bars that fresh,
              else the dry run's own price; when none is fresh, the stale bar close (or the quote, or the cost) with
              stale=True: the trader logs an ERROR and alerts
  bid         used only when it is no more than ext_flatten_bid_band_pct under max(last trade, prior close)
  floor       no limit goes under it: max(last trade, prior close) less the band (the same anchor as the bid band).
              A fresh trade under it is a real drop (real_drop: an alert, the anchor is the trade, the ladder sells
              from there) only when a bid AND an ask exist and both are under it too; a crossed quote, a missing bid
              or ask, or either at / over the floor is a junk print (suspect: an alert, held at the floor). A thin
              name with bid and ask under the floor but no trade in ext_flatten_quote_max_age_sec is held at the
              floor with a STALE alert: the alert says to sell by hand if the drop is real
  ladder      step k: the sane bid less ext_flatten_ladder_pct[k] % (no sane bid: the reference less
              ext_flatten_slippage_pct, then that %); final: the same base less max(ext_flatten_final_pct %,
              ext_flatten_final_cents), never above the last step. Each clamped to the floor.
"""

from __future__ import annotations

import dataclasses
import datetime

import pandas as pd

from .strategy import px


@dataclasses.dataclass
class FlattenPrice:
    ticker: str
    reference: float | None         # the price the ladder starts from
    source: str                     # quote / bars / dry_run / stale bars / stale quote / cost / none
    stale: bool                     # nothing fresh: the reference is old (an ERROR and an alert)
    last_time: str = ''             # when the reference traded (ISO, ET), '' when unknown
    bid: float | None = None        # the sane bid (inside the band), else None
    raw_bid: float | None = None    # the broker's bid as given
    prior_close: float | None = None
    floor: float | None = None      # no limit under this
    note: str = ''                  # why a bid was refused, what is stale
    suspect: bool = False           # a fresh trade more than the band under the anchor while the bid or the ask is
    #                                 still at / over the floor (a junk print): an alert, the floor stands
    real_drop: bool = False         # a fresh trade AND ask under the floor: the drop is real, the anchor is the trade
    unconfirmed: bool = False       # an extreme drop with no SIP / bars confirmation (suspect, held at the floor)
    anchor: float | None = None     # max(last trade, prior close): the band and the floor are measured from it

    def target(self, slippage_pct: float) -> float | None:
        if self.bid:
            return self.bid
        if self.reference:
            return self.reference * (1 - slippage_pct / 100)
        return None

    def clamp(self, price: float) -> float:
        if self.floor:
            price = max(price, self.floor)
        return max(px(price), 0.0001)

    def step_price(self, pct: float, slippage_pct: float) -> float | None:
        t = self.target(slippage_pct)
        return None if t is None else self.clamp(t * (1 - float(pct) / 100))

    def final_price(self, final_pct: float, final_cents: float, slippage_pct: float = 0.0,
                    last_step_pct: float = 0.0) -> float | None:
        """The sane bid (no sane bid: the reference less the slippage) less max(final_pct %, final_cents), and never
        above the ladder's last step."""
        base = self.target(slippage_pct)
        if not base:
            return None
        final = base - max(base * final_pct / 100, final_cents)
        return self.clamp(min(final, base * (1 - float(last_step_pct) / 100)))

    def record(self) -> dict:
        return {k: v for k, v in dataclasses.asdict(self).items() if v not in (None, '') and k != 'ticker'}


def bars_last(bars) -> tuple[float | None, pd.Timestamp | None]:
    """(last close, its bar's time in ET naive or None when the index has no times) of a bars frame."""
    if bars is None or getattr(bars, 'empty', True) or 'Close' not in bars:
        return None, None
    close = float(bars['Close'].iloc[-1])
    idx = bars.index
    if not isinstance(idx, pd.DatetimeIndex):
        return close, None
    if idx.tz is not None:
        idx = idx.tz_convert('America/New_York').tz_localize(None)
    return close, idx[-1]


def regular_close(bars, now: datetime.datetime) -> float | None:
    """The latest regular-session close in the bars before now: today's 16:00 close after 16:00, else the previous
    day's (the last bar stamped before 16:00 of that day). Webull's snapshot pre_close is the PREVIOUS trading day's
    close (its after-hours snapshot keeps today's close in the regular fields), so at 19:50 the bars give today's
    close; None without timed bars."""
    if bars is None or getattr(bars, 'empty', True) or 'Close' not in bars or \
            not isinstance(bars.index, pd.DatetimeIndex):
        return None
    idx = bars.index
    if idx.tz is not None:
        idx = idx.tz_convert('America/New_York').tz_localize(None)
    day = now.date() if now.time() >= datetime.time(16, 0) else now.date() - datetime.timedelta(days=1)
    cut = pd.Timestamp(datetime.datetime.combine(day, datetime.time(16, 0)))
    mask = (idx < cut) & (idx.time < datetime.time(16, 0)) & (idx.time >= datetime.time(9, 30))
    if not mask.any():
        return None
    v = float(bars['Close'][mask].iloc[-1])
    return v if v > 0 else None


def assess(ticker: str, now: datetime.datetime, settings, quote: dict | None = None, bars=None,
           dry_price: float | None = None, avg_cost: float | None = None, epoch_now: float | None = None,
           prior_close: float | None = None, sip: dict | None = None, bars1m=None) -> FlattenPrice:
    """The sane flatten price inputs of one ticker. quote: quote_details' {'price', 'time' (epoch s), 'bid', 'ask',
    'prev_close'}; bars: the ticker's bars (DatetimeIndex in ET, or none); dry_price: the dry run / virtual broker's
    own last price (always fresh: it is the simulation's market); prior_close: the latest regular close when the
    caller knows it (regular_close), else the quote's prev_close.

    ONE anchor, max(last trade, prior close), sets both the bid band and the floor: a junk trade far under the close
    (11/13: a 7.60 print against 18.35) never lowers the floor; it is marked suspect (an alert). A bid is used only
    at or over the floor, and never above the last trade or the ask (a junk high bid is capped, so the limit is
    marketable).

    An EXTREME real drop (more than flatten_confirm_drop_pct under the anchor) needs independent confirmation, as a
    thin pre-market Webull book alone proves nothing (11/13 NTHI: Webull 1.96 / 2.00 and a junk print while the
    real market was about 4.85): the Alpaca SIP last trade (sip: {'price', 'time'}) fresh and within
    flatten_confirm_tol_pct of Webull's trade, or flatten_confirm_bars consecutive recent bars with volume trading
    near that level (bars1m: 1 MINUTE bars with volume - the trader's 5 minute / Yahoo bars cannot confirm). Without
    it the drop is suspect: held at the floor, an alert."""
    max_age = float(settings.ext_flatten_quote_max_age_sec)
    band = float(settings.ext_flatten_bid_band_pct) / 100
    if epoch_now is None:
        epoch_now = pd.Timestamp(now).tz_localize('America/New_York').timestamp()
    quote = quote or {}
    q_price, q_time = _f(quote.get('price')), _f(quote.get('time'))
    # the latest regular close: the caller's (bars), else the snapshot's own 'close' after 16:00 and before 9:30
    # (today's / the last session's close; pre_close is the session before that), else its pre_close
    late = now.time() >= datetime.time(16, 0) or now.time() < datetime.time(9, 30)
    prior = _f(prior_close) or (_f(quote.get('close')) if late else None) or _f(quote.get('prev_close'))
    raw_bid = _f(quote.get('bid'))
    ask = _f(quote.get('ask'))
    b_close, b_time = bars_last(bars)
    ref, source, stale, when, notes = None, 'none', False, '', []
    if q_price and q_time is not None and epoch_now - q_time <= max_age:
        ref, source = q_price, 'quote'
        when = _et(q_time)
    elif b_close and (b_time is None or (pd.Timestamp(now) - b_time).total_seconds() <= max_age + 60):
        ref, source = b_close, 'bars'          # a bar is stamped at its start: one minute of slack
        when = '' if b_time is None else b_time.isoformat()
    elif dry_price:
        ref, source = float(dry_price), 'dry_run'
    else:
        stale = True
        if b_close:
            ref, source, when = b_close, 'stale bars', '' if b_time is None else b_time.isoformat()
        elif q_price:
            ref, source, when = q_price, 'stale quote', _et(q_time) if q_time else ''
        elif avg_cost:
            ref, source = float(avg_cost), 'cost'
        notes.append(f"no fresh price: the flatten limit is from the {source} {ref}"
                     + (f" of {when}" if when else ''))
    anchor = max([x for x in (ref, prior) if x] or [0.0])
    floor = anchor * (1 - band) if anchor else None
    suspect = real_drop = unconfirmed = False
    if ref and floor and not stale and ref < floor:
        drop = 1 - ref / anchor
        confirmed, how = True, ''
        if drop * 100 > float(getattr(settings, 'flatten_confirm_drop_pct', 25.0)):
            confirmed, how = _confirmed(ref, now, epoch_now, settings, sip, bars1m)
        book_low = bool(ask and raw_bid and ask < floor and raw_bid < floor and raw_bid <= ask)   # not crossed
        if book_low and not confirmed:
            suspect = unconfirmed = True
            notes.append(f"unconfirmed extreme drop: the {source} trade {ref} is {100 * drop:.0f} % under {anchor} "
                         f"(no SIP trade or bars near it): held at the floor {px(floor)}, sell by hand if real")
        elif book_low:                          # bid AND ask (not crossed) agree: a real drop
            real_drop = True
            if how:
                notes.append(f"extreme drop confirmed by {how}")
            notes.append(f"real drop over {settings.ext_flatten_bid_band_pct:g} %: the {source} trade {ref}, the bid "
                         f"{raw_bid} and the ask {ask} are under {px(floor)} ({anchor}): the anchor is the trade")
            anchor = ref
            floor = anchor * (1 - band)
        else:                                   # a bid or ask at the floor, or one missing: a junk print (hold)
            suspect = True
            notes.append(f"the {source} trade {ref} is {100 * (1 - ref / anchor):.0f} % under {anchor}: suspect, "
                         f"the floor {px(floor)} stands")
    bid = None
    if raw_bid and raw_bid > 0:
        if anchor and raw_bid >= floor:
            caps = [x for x in (ref if not (stale or suspect) else None, ask) if x and x > 0]   # never a junk print
            bid = min([raw_bid] + caps)
            if bid < raw_bid:
                notes.append(f"bid {raw_bid} is over the last / ask: capped at {bid}")
        elif anchor:
            notes.append(f"bid {raw_bid} is {100 * (1 - raw_bid / anchor):.0f} % under {anchor} "
                         f"(band {settings.ext_flatten_bid_band_pct} %): not used")
        else:
            notes.append(f"bid {raw_bid} with no last trade or prior close to check it against: not used")
    return FlattenPrice(ticker, ref, source, stale, when, bid, raw_bid, prior, px(floor) if floor else None,
                        '; '.join(notes), suspect, real_drop, unconfirmed, anchor or None)


def _confirmed(ref: float, now, epoch_now: float, settings, sip: dict | None, bars) -> tuple[bool, str]:
    """(True, how) when the Alpaca SIP last trade or the recent bars confirm a trade price `ref`."""
    tol = float(getattr(settings, 'flatten_confirm_tol_pct', 5.0)) / 100
    max_age = float(settings.ext_flatten_quote_max_age_sec)
    sp, st = _f((sip or {}).get('price')), _f((sip or {}).get('time'))
    if sp and st is not None and epoch_now - st <= max_age and abs(sp - ref) <= tol * ref:
        return True, f"the Alpaca SIP trade {sp}"
    need = int(getattr(settings, 'flatten_confirm_bars', 3))
    if need > 0 and bars is not None and not getattr(bars, 'empty', True) and 'Close' in bars \
            and isinstance(bars.index, pd.DatetimeIndex):
        idx = bars.index
        if idx.tz is not None:
            idx = idx.tz_convert('America/New_York').tz_localize(None)
        recent = bars[(idx <= pd.Timestamp(now)) & (idx >= pd.Timestamp(now) - pd.Timedelta(seconds=max_age + 60))]
        tail = recent.tail(need)
        vol = tail['Volume'] if 'Volume' in tail else None
        if len(tail) == need and vol is not None and (vol > 0).all() and \
                ((tail['Close'] - ref).abs() <= tol * ref).all():
            return True, f"{need} recent bars near {ref}"
    return False, ''


def ladder_price(fp: FlattenPrice, step: int, settings) -> tuple[float | None, bool]:
    """(limit, final) for ladder step `step` (0 = the first sell): the steps of ext_flatten_ladder_pct, then the
    final marketable limit."""
    steps = list(settings.ext_flatten_ladder_pct or [0])
    if step < len(steps):
        return fp.step_price(steps[step], settings.ext_flatten_slippage_pct), False
    return fp.final_price(settings.ext_flatten_final_pct, settings.ext_flatten_final_cents,
                          settings.ext_flatten_slippage_pct, steps[-1] if steps else 0.0), True


def _f(v):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return v if v == v else None


def _et(epoch) -> str:
    try:
        return pd.Timestamp(float(epoch), unit='s', tz='UTC').tz_convert('America/New_York').tz_localize(None) \
            .isoformat(timespec='seconds')
    except Exception:                       # noqa: BLE001
        return ''
