# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""trade_report: `osa report trades`, the trade and P/L report, read from the cores' journals: every core's day
journals (<data>/cores/<name>/<day>/journal.jsonl) and the hold cores' journal (<data>/cores/<name>/hold/journal.jsonl):
fills labelled with the core's run_mode. A close is a fill that leaves the symbol flat: its round trip's realized P/L.

The schedule (US Eastern): trading day 04:00-08:00 hourly, every 15 minutes 08:30-10:30, then hourly 11:00 to the
close. A slot is sent once, by the first run in the 10 minutes after it. Outside that: a report only when there is a
fill no report has carried yet. The cursor ($OSA_PUBLIC_DATA/var/trade_report/state.json) keeps the last slot sent and
every fill already carried; it is written only after a sender answered 0.

In this twin the senders are the file outbox of osa.manager.notify: nothing leaves the machine.
Exit: 0 sent or nothing due, 1 every sender failed, 2 no sender configured, 3 another run is active."""
import fcntl
import os

from osa.calendar import market as cal
from osa.core import json_io
from osa.core.cnum import jvalue
from osa.core.types import Dir, dollars, px
from osa.manager.alerts import AlertLog
from osa.settings.cash_flows import CashFlows, read_cash_flows, starting_cash_on
from osa.report.last_prices import LastPrice, last_bar_prices
from osa.trading.session import carried_out

LATE_MIN = 10


def commas(v, nd):
    s = "%.*f" % (nd, abs(v))
    frac = ""
    if "." in s:
        s, frac = s.split(".", 1)
        frac = "." + frac
    o = ""
    for i, ch in enumerate(s):
        if i and (len(s) - i) % 3 == 0:
            o += ","
        o += ch
    return o + frac


def money(v):
    if abs(v) < 0.005:
        return "$0.00"
    return ("-" if v < 0 else "+") + "$" + commas(v, 2)


def dollars_s(v):
    return ("-" if v < 0 else "") + "$" + commas(v, 2)


def price_s(v):
    return ("%.4f" if v < 1 else "%.2f") % v


def pad(s, n):
    return s + " " if len(s) >= n else s + " " * (n - len(s))


def slots_for(close):
    s = list(range(4 * 60, 8 * 60 + 1, 60))
    s += [m for m in range(8 * 60 + 30, 10 * 60 + 31, 15) if m <= close]
    s += list(range(11 * 60, close + 1, 60))
    return s


def window_of(m, close):
    if m < 8 * 60 + 30:
        return "pre-market hourly"
    if m <= 10 * 60 + 30:
        return "opening 15 minutes"
    return "the close" if m == close else "midday hourly"


class TradeDecision:
    def __init__(self):
        self.trading = False
        self.scheduled_period = False
        self.close = 960
        self.slot = -1
        self.slot_key = ""
        self.window = ""


def decide_trade_report(now):
    d = TradeDecision()
    e = cal.to_et(now)
    d.trading = cal.is_trading_day(e.date)
    d.close = cal.close_minute(e.date)
    if not d.trading:
        return d
    d.scheduled_period = 4 * 60 <= e.minute <= d.close
    last = -1
    for s in slots_for(d.close):
        if s <= e.minute:
            last = s
    if last >= 0 and e.minute - last < LATE_MIN:
        d.slot = last
        d.slot_key = cal.iso(e.date) + " " + cal.hhmm(last)
        d.window = window_of(last, d.close)
    return d


class _Fill:
    pass


class _Open:
    def __init__(self):
        self.qty = 0
        self.cost = 0.0      # dollars (long: paid; short: taken in)
        self.realized = 0.0
        self.last = 0.0      # the last price known (0: none)
        self.last_at = ""


class _DaySum:
    def __init__(self, closed=0, wins=0, net=0.0):
        self.closed, self.wins, self.net = closed, wins, net


class _Book:
    def __init__(self, core, mode):
        self.core, self.mode = core, mode
        self.hold = False
        self.any_today = False
        self.fills_today = []
        self.closes_today = []
        self.longs = {}
        self.shorts = {}
        self.realized_today = 0.0
        self.wins = self.losses = 0
        self.start = 0.0          # the core's starting capital (its settings; with cash_flows.json: the record's, to today)
        self.cash = CashFlows()   # the deposits record (cores/<core>/etc/cash_flows.json), when there is one
        self.open_pnl = 0.0       # of the open positions that have a price
        self.no_price = 0         # the ones that have none
        self.by_day = {}          # every trading day so far, today included (A424)

    def copy_flat(self):
        b = _Book(self.core, self.mode)
        b.hold = self.hold
        b.any_today = self.any_today
        b.fills_today = list(self.fills_today)
        b.closes_today = list(self.closes_today)
        b.realized_today, b.wins, b.losses = self.realized_today, self.wins, self.losses
        b.start, b.cash, b.open_pnl, b.no_price = self.start, self.cash, self.open_pnl, self.no_price
        b.by_day = dict(self.by_day)
        return b


def _run_mode_of(core_dir):
    j, _ = json_io.read_json(core_dir + "/core.json")
    if not isinstance(j, dict):
        return "virtual"
    return jvalue(j, "run_mode", "virtual") or "virtual"


def _read_journal(path, where, today, b, all_fills, since, until):
    for r in json_io.read_jsonl(path)[0]:
        if not isinstance(r, dict):
            continue
        # A132: the day starts with the positions carried in from the last session (D47, as Session.carry_in: the
        # shares, their cost and the round trip's realized P&L so far), so a sell of them is scored against that cost
        if r.get("type", "") == "carry_in":
            sym = r.get("symbol", "")
            q = r.get("qty") if _int(r.get("qty")) else 0
            cost = r.get("cost") if _int(r.get("cost")) else 0
            if not isinstance(sym, str) or not sym or q <= 0 or cost <= 0:
                continue
            o = (b.shorts if r.get("side") == "short" else b.longs).setdefault(sym, _Open())
            if o.qty == 0:
                o.realized = dollars(r["realized"]) if _int(r.get("realized")) else 0.0
            o.qty += q
            o.cost += dollars(cost)
            continue
        if r.get("type", "") != "fill":
            continue
        f = _Fill()
        f.core, f.mode, f.where = b.core, b.mode, where
        f.symbol = jvalue(r, "symbol", "")
        f.side = jvalue(r, "side", "")
        f.purpose = jvalue(r, "purpose", "")
        if isinstance(r.get("exit_via"), str):
            f.purpose = r["exit_via"]   # A214: quote_stop / quote_target
        f.time = jvalue(r, "time", "")
        f.id = jvalue(r, "id", 0)
        f.qty = jvalue(r, "qty", 0)
        # A160: the hold journal (HoldBook) writes "price" in dollars (a float) and no "t", only "time" (ET); the day
        # journal writes Px units and "t". Read either, so TAM / FAM fills are reported at their real price and day.
        pj = r.get("price")
        f.price = px(pj) if isinstance(pj, float) else pj if _int(pj) else 0
        if _int(r.get("t")):
            f.t = r["t"]
        else:
            t = cal.parse_time(f.time) if isinstance(f.time, str) else None
            if t is None:
                continue   # neither: not a fill this report can place in time
            f.t = t
        if f.t > until or f.qty <= 0:
            continue
        f.key = "%s|%s|%d|%d|%s|%s|%d|%d" % (f.core, where, f.id, f.t, f.side, f.symbol, f.qty, f.price)
        p, q = dollars(f.price), float(f.qty)
        is_today = cal.iso(cal.to_et(f.t).date) == today
        realized = 0.0
        closed = False
        pos = None
        if f.side == "BUY":
            o = b.longs.setdefault(f.symbol, _Open())
            o.qty += f.qty
            o.cost += q * p
        elif f.side == "SHORT":
            o = b.shorts.setdefault(f.symbol, _Open())
            o.qty += f.qty
            o.cost += q * p
        elif f.side in ("SELL", "COVER"):
            sell = f.side == "SELL"
            o = (b.longs if sell else b.shorts).setdefault(f.symbol, _Open())
            take = min(o.qty, f.qty)
            avg = o.cost / float(o.qty) if o.qty > 0 else p
            realized = float(take) * (p - avg) if sell else float(take) * (avg - p)
            o.cost -= float(take) * avg
            o.qty -= take
            o.realized += realized
            pos = o
            closed = take > 0 and o.qty == 0   # A132: a sell of shares the book does not hold closes nothing
        if b.hold and f.t <= until:   # the one journal of every day: each day's closes from it
            ds = b.by_day.setdefault(cal.iso(cal.to_et(f.t).date), _DaySum())
            ds.net += realized
            if closed and pos is not None:
                ds.closed += 1
                ds.wins += round(pos.realized * 10000.0) > 0
        if is_today:
            b.any_today = True
            b.fills_today.append(f)
            b.realized_today += realized
            if closed and pos is not None:
                c = {"symbol": f.symbol, "time": f.time, "side": "long" if f.side == "SELL" else "short",
                     "pnl": pos.realized}
                b.closes_today.append(c)
                # A133: the scorecard's rule: a win above $0, a loss below, a $0.00 trade neither (in the journal's
                # unit, 1/10000 dollar, so float dust is not a result)
                units = round(c["pnl"] * 10000.0)
                if units > 0:
                    b.wins += 1
                elif units < 0:
                    b.losses += 1
        if closed and pos is not None:
            pos.realized = 0.0
            pos.cost = 0.0
        if f.t >= since:
            all_fills.append(f)


def _int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _mark_book(b, px_of):
    """the last price of each open position and the profit or loss at it (short: the sale's money less the cost to
    buy back)"""
    for book in (b.longs, b.shorts):
        for sym in sorted(book):
            o = book[sym]
            if o.qty <= 0:
                continue
            lp = px_of.get(sym)
            if lp is None or lp.price <= 0:
                b.no_price += 1
                continue
            o.last, o.last_at = lp.price, lp.at
            value = o.last * float(o.qty)
            b.open_pnl += value - o.cost if book is b.longs else o.cost - value


def _day_result(folder, day, until):
    """a finished day's result: its summary.json, or its journal replayed when the day never finished"""
    s, _ = json_io.read_json(folder + "/summary.json")
    if isinstance(s, dict) and isinstance(s.get("realized"), (int, float)) and not isinstance(s.get("realized"), bool):
        return _DaySum(s["round_trips"] if _int(s.get("round_trips")) else 0, s["wins"] if _int(s.get("wins")) else 0,
                       float(s["realized"]))
    b = _Book("", "")
    _read_journal(folder + "/journal.jsonl", day, day, b, [], until, until)
    return _DaySum(len(b.closes_today), b.wins, b.realized_today)


def _load_books(prod_data, now, lookback, all_fills):
    out = []
    today = cal.iso(cal.to_et(now).date)
    t0 = cal.to_et(now).date
    first = cal.iso(cal.civil_from_days(cal.days_from_civil(t0) - lookback))
    since = now - (lookback + 1) * 86400
    try:
        cores = sorted(e.name for e in os.scandir(prod_data + "/cores") if e.is_dir())
    except OSError:
        cores = []
    for name in cores:
        d = prod_data + "/cores/" + name
        b = _Book(name, _run_mode_of(d))
        found = False
        cj, _ = json_io.read_json(d + "/core.json")
        if isinstance(cj, dict):
            for k in ("settings", "hold"):
                x = cj.get(k)
                if isinstance(x, dict) and isinstance(x.get("virtual_cash"), (int, float)) and \
                        not isinstance(x.get("virtual_cash"), bool):
                    b.start = float(x["virtual_cash"])
        # the deposits record: the account is its starting cash plus the flows to today (a deposit is no profit)
        cf, _ = read_cash_flows(prod_data, name)
        if cf.present:
            b.cash = cf
            b.start = starting_cash_on(cf, today, b.start)
        days, before = [], []
        for n in os.listdir(d):
            if (len(n) == 10 and cal.parse_date(n) is not None and n <= today and
                    os.path.exists(os.path.join(d, n, "journal.jsonl"))):
                if n >= first:
                    days.append(n)
                if n < today:
                    before.append(n)
        days.sort()
        before.sort()
        for day in days:
            day_book = b.copy_flat()   # each day's journal is its own book: flat, or its carry_in records (A132)
            _read_journal(d + "/" + day + "/journal.jsonl", day, today, day_book, all_fills, since, now)
            if day == today:
                b = day_book
            found = True
        # before today's session starts there is no journal of today: the open positions are the ones the last day
        # carried out (its records are the next day's carry_in)
        if days and days[-1] != today:
            for c in carried_out(d + "/" + days[-1]):
                o = (b.shorts if c.side == Dir.Short else b.longs).setdefault(c.symbol, _Open())
                o.qty += c.qty
                o.cost += dollars(c.cost)
                o.realized = dollars(c.realized)
        for day in before:
            b.by_day[day] = _day_result(d + "/" + day, day, now)
        if days:
            if b.any_today or days[-1] == today:
                b.by_day[today] = _DaySum(len(b.closes_today), b.wins, b.realized_today)
            held = [s for book in (b.longs, b.shorts) for s in sorted(book) if book[s].qty > 0]
            px_of = last_bar_prices(d + "/" + days[-1], held)
            if days[-1] == today and len(days) > 1 and len(px_of) < len(held):   # carried in, no bar yet today
                prev = days[-2]
                for sym, lp in last_bar_prices(d + "/" + prev, held).items():
                    px_of.setdefault(sym, LastPrice(lp.price, lp.t, prev[5:] + " " + lp.at[:5]))
            _mark_book(b, px_of)
        if os.path.exists(d + "/hold/journal.jsonl"):
            b.hold = True
            _read_journal(d + "/hold/journal.jsonl", "hold", today, b, all_fills, since, now)
            hb, _ = json_io.read_json(d + "/hold/book.json")   # the hold book's own marks: the last close it stepped
            px_of = {}
            if isinstance(hb, dict) and isinstance(hb.get("marks"), dict):
                at = hb.get("last_close") if isinstance(hb.get("last_close"), str) else ""
                for k, v in hb["marks"].items():
                    if _int(v):
                        px_of[k] = LastPrice(dollars(v), 0, at[5:] + " close" if len(at) == 10 else "")
            b.open_pnl, b.no_price = 0.0, 0
            _mark_book(b, px_of)
            found = True
        if found:
            out.append(b)
    return out


def _load_state(p):
    s = {"last_slot": "", "last_kind": "", "last_sent": 0, "carried": {}}
    d, _ = json_io.read_json(p)
    if not isinstance(d, dict):
        return s
    s["last_slot"] = jvalue(d, "last_slot", "")
    s["last_kind"] = jvalue(d, "last_kind", "")
    s["last_sent"] = jvalue(d, "last_sent", 0)
    if isinstance(d.get("carried"), dict):
        for k, v in d["carried"].items():
            if isinstance(v, int) and not isinstance(v, bool):
                s["carried"][k] = v
    return s


def _save_state(p, s):
    d = {"schema": "trade_report_state/1", "last_slot": s["last_slot"], "last_kind": s["last_kind"],
         "last_sent": s["last_sent"], "carried": dict(sorted(s["carried"].items()))}
    return json_io.atomic_write(p, json_io.dump1(d) + "\n")[0]


class TradeReportOptions:
    def __init__(self, prod_data="", now=0, send=False, force=False, why_only=False, lookback_days=3, state_path=""):
        self.prod_data, self.now, self.send, self.force, self.why_only = prod_data, now, send, force, why_only
        self.lookback_days, self.state_path = lookback_days, state_path


def run_trade_report(o, sender, out):
    """One run; sender has mail(subject, body) -> rc and push(text) -> rc; out is a text stream. Returns the exit code."""
    state_path = o.state_path or o.prod_data + "/var/trade_report/state.json"
    os.makedirs(os.path.dirname(state_path), exist_ok=True)
    try:
        lock = os.open(os.path.join(os.path.dirname(state_path), "run.lock"), os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o644)
    except OSError:
        out.write("trade report: another run is active\n")
        return 3
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            out.write("trade report: another run is active\n")
            return 3
        return _run(o, sender, out, state_path)
    finally:
        os.close(lock)


def _run(o, sender, out, state_path):
    et = cal.to_et(o.now)
    day, hm = cal.iso(et.date), cal.hhmm(et.minute)
    d = decide_trade_report(o.now)
    have_state = os.path.exists(state_path)
    st = _load_state(state_path)
    all_fills = []
    books = _load_books(o.prod_data, o.now, o.lookback_days, all_fills)
    new_fills = sum(1 for f in all_fills if f.key not in st["carried"])
    kind = reason = ""
    if d.slot >= 0 and st["last_slot"] != d.slot_key:
        kind = "scheduled"
        reason = "scheduled " + cal.hhmm(d.slot) + " (" + d.window + ")"
    elif not d.scheduled_period and new_fills > 0:
        kind = "trade"
        wd = cal.weekday(et.date)
        if not d.trading:
            part = "weekend" if wd in (0, 6) else "market holiday"
        else:
            part = "overnight" if et.minute < 4 * 60 else ("after hours" if et.minute < d.close + 4 * 60 else "overnight")
        reason = "%d new fill%s (%s: reported only on a trade)" % (new_fills, "" if new_fills == 1 else "s", part)
    elif o.force:
        kind, reason = "forced", "--force"
    why = "%s %s ET: %s; " % (day, hm, "trading day, close " + cal.hhmm(d.close) if d.trading else "no market (weekend or holiday)")
    if kind:
        why += "due: " + reason
    elif d.slot >= 0:
        why += "not due: " + cal.hhmm(d.slot) + " already sent"
    elif d.scheduled_period:
        why += "not due: between the scheduled reports"
    else:
        why += "not due: no new fill since the last report"

    def record_all(s):
        for f in all_fills:
            s["carried"][f.key] = f.t
        keep = o.now - (o.lookback_days + 2) * 86400
        s["carried"] = {k: v for k, v in s["carried"].items() if v >= keep}
    if not have_state and kind == "trade" and not o.force:
        why += " (first run: the fills so far are recorded as reported, nothing sent)"
        if o.send and not o.why_only:
            record_all(st)
            st["last_kind"] = "seed"
            if not _save_state(state_path, st):
                out.write("trade report: could not write %s\n" % state_path)
                return 1
        out.write(why + "\n")
        return 0
    if o.why_only or not kind:
        out.write(why + "\n")
        return 0

    parts = []
    live_named = False
    total = 0.0
    for b in books:
        if b.mode == "live":
            live_named = True
        open_n = sum(1 for x in b.longs.values() if x.qty > 0) + sum(1 for x in b.shorts.values() if x.qty > 0)
        if not b.any_today and open_n == 0:
            if b.mode == "live":
                parts.append(b.core + " LIVE no trades")
            continue
        total += b.realized_today
        p = "%s %s %d fill%s, %d closed" % (b.core, b.mode.upper(), len(b.fills_today),
                                            "" if len(b.fills_today) == 1 else "s", len(b.closes_today))
        if b.wins + b.losses:
            p += " %dW/%dL" % (b.wins, b.losses)
        p += ", P/L real %s, %d open" % (money(b.realized_today), open_n)
        if open_n > b.no_price:
            p += " (%s%s)" % (money(b.open_pnl), (", %d without a price" % b.no_price) if b.no_price else "")
        parts.append(p)
    if not live_named:
        parts.append("LIVE no trades")
    push = "OSA " + day[5:] + " " + hm + (" trade" if kind == "trade" else "") + ": " + " | ".join(parts)

    m = [push + "\n\n", "OSA trade report, %s %s ET (%s)\n" % (day, hm, reason)]
    if d.trading:
        m.append("Trading day, regular close " + cal.hhmm(d.close) + (" (early close)" if cal.is_early_close(et.date) else "") +
                 ", after hours to " + cal.hhmm(d.close + 4 * 60) + "\n")
    else:
        m.append("No regular session today (weekend or market holiday)\n")
    m.append("Open positions are priced at the last bar their core used (a hold core: its last close).\n")
    for b in books:
        m.append("\n== %s (%s%s) ==\n" % (b.core, b.mode.upper(), ", hold" if b.hold else ""))
        m.append("P/L realized today %s; fills today %d, closed %d (%d win, %d loss)\n" % (
            money(b.realized_today), len(b.fills_today), len(b.closes_today), b.wins, b.losses))
        open_n = sum(1 for book in (b.longs, b.shorts) for x in book.values() if x.qty > 0)
        if open_n:
            m.append("P/L of the open positions %s%s; today's closed plus open %s\n" % (
                money(b.open_pnl) if open_n > b.no_price else "unknown",
                (" (%d without a price)" % b.no_price) if b.no_price else "", money(b.realized_today + b.open_pnl)))
        m.append("Open positions:\n")
        any_open = False
        for book, side in ((b.longs, "long"), (b.shorts, "short")):
            for sym in sorted(book):
                x = book[sym]
                if x.qty <= 0:
                    continue
                if not any_open:
                    m.append("  " + pad("Ticker", 8) + pad("Side", 6) + pad("Shares", 9) + pad("Avg cost", 10) +
                             pad("Cost", 12) + pad("Last", 10) + pad("P/L", 12) + "Priced at\n")
                any_open = True
                avg = x.cost / float(x.qty)
                line = "  " + pad(sym, 8) + pad(side, 6) + pad(str(x.qty), 9) + pad(price_s(avg), 10) + pad(dollars_s(x.cost), 12)
                if x.last > 0:
                    value = x.last * float(x.qty)
                    line += pad(price_s(x.last), 10) + pad(money(value - x.cost if side == "long" else x.cost - value), 12) + \
                        x.last_at
                else:
                    line += "-"
                m.append(line + "\n")
        if not any_open:
            m.append("  none\n")
        m.append("Closed today:\n")
        if not b.closes_today:
            m.append("  none\n")
        for c in b.closes_today:
            t = c["time"][11:19] if len(c["time"]) >= 19 else c["time"]
            m.append("  " + pad(t, 9) + pad(c["symbol"], 8) + pad(c["side"], 6) + money(c["pnl"]) + "\n")
        m.append("Fills today:\n")
        if not b.fills_today:
            m.append("  none\n")
        else:
            m.append("  " + pad("Time", 9) + pad("Ticker", 8) + pad("Side", 6) + pad("Shares", 9) + pad("Price", 10) +
                     pad("Value", 12) + pad("Purpose", 8) + "New\n")
            for f in b.fills_today:
                t = f.time[11:19] if len(f.time) >= 19 else f.time
                m.append("  " + pad(t, 9) + pad(f.symbol, 8) + pad(f.side, 6) + pad(str(f.qty), 9) +
                         pad(price_s(dollars(f.price)), 10) + pad(dollars_s(dollars(f.price) * float(f.qty)), 12) +
                         pad(f.purpose, 8) + ("" if f.key in st["carried"] else "*") + "\n")
    for b in books:
        if not b.by_day:
            continue
        tot = _DaySum()
        run = []   # day -> the result up to and with it
        for k in sorted(b.by_day):
            x = b.by_day[k]
            tot.closed += x.closed
            tot.wins += x.wins
            tot.net += x.net
            run.append((k, tot.net))
        m.append("\n== %s: the last days ==\n  %s%s%s%sSince start\n" % (b.core, pad("Day", 12), pad("Closed", 8),
                                                                         pad("Wins", 6), pad("Net", 12)))
        for k, upto in run[-5:]:
            x = b.by_day[k]
            m.append("  " + pad(k, 12) + pad(str(x.closed), 8) + pad(str(x.wins), 6) + pad(money(x.net), 12) + money(upto) + "\n")
        m.append("  Since %s: %d closed, %d wins, net %s\n" % (run[0][0], tot.closed, tot.wins, money(tot.net)))
        if b.start > 0:
            a = "  Account: start "
            if b.cash.present and b.cash.flows:   # the cash put in, then each deposit or withdrawal with its day
                a += dollars_s(b.cash.starting_cash)
                for f in b.cash.flows:
                    if f.day <= day:
                        a += "%s%s on %s" % (", withdrawn " if f.amount < 0 else ", deposited ", dollars_s(abs(f.amount)), f.day)
                a += " (put in %s)" % dollars_s(b.start)
            else:
                a += dollars_s(b.start)
            a += ", closed trades %s, open positions %s, now %s\n" % (money(tot.net), money(b.open_pnl),
                                                                     dollars_s(b.start + tot.net + b.open_pnl))
            m.append(a)
    if not books:
        m.append("\nNo core journal in the last %d days.\n" % o.lookback_days)
    if not live_named:
        m.append("\n== LIVE ==\nNo live core: no live trades (live trading is off unless the owner turns it on)\n")
    m.append("\nSchedule (ET, trading days): hourly 04:00-08:00, every 15 minutes 08:30-10:30, hourly 11:00 to the close;"
             " after hours, overnight, weekends and holidays only when there is a new fill (marked * above).\n")
    mail = "".join(m)
    subject = "OSA trades %s %s ET%s: P/L %s" % (day, hm, " (new trade)" if kind == "trade" else "", money(total))
    if not o.send:
        out.write("decision: " + why + "\npush: " + push + "\n\nSubject: " + subject + "\n\n" + mail)
        return 0
    rm = sender.mail(subject, mail)
    rp = sender.push(push + "\n")
    out.write("%s\nsent: %s (mail rc %d, push rc %d)\n" % (why, subject, rm, rp))
    if rm != 0 and rp != 0:
        rc = 2 if (rm == 2 and rp == 2) else 1
        AlertLog(o.prod_data + "/var/alerts.jsonl").raise_(
            "trade_report:not_sent", "warn", "trade report not sent: " +
            ("no sender configured (etc/notify.json)" if rc == 2 else "every sender failed"), o.now)
        return rc
    if kind == "scheduled":
        st["last_slot"] = d.slot_key
    record_all(st)
    st["last_sent"] = o.now
    st["last_kind"] = kind
    if not _save_state(state_path, st):
        out.write("trade report: could not write %s\n" % state_path)
    return 0
