# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""scorecard: how well a core is doing, judged by not losing every day. Read only: every function here reads a data
root or the stock project's ledgers and writes nothing.

A core day's result comes from its day folder <prod_data>/cores/<core>/<day>/:
  realized   summary.json "realized"; a day still in progress: the journal rebuilt by the Session's own recovery
  ai cost    summary.json "ai_cost_usd", else the "ai" records of inputs.jsonl (cost_usd), else ai/reply_*.json
             (total_cost_usd). Only AI cores have any.
  net        realized - ai cost
A day is green when net > 0, red when net < 0, flat otherwise; a day counts as traded when it closed a round trip or
had a cost. Streaks run over the core's days in date order; weeks are Monday-Friday (key: the Monday); a week is
complete once its last trading day is before the report day, or is the report day and that day is finished."""
import math
import os

from osa.calendar import market as cal
from osa.core import json_io
from osa.core.cnum import cround, is_num, jvalue
from osa.core.types import Dir, dollars

NAN = math.nan


def cents(v):
    return cround(v * 100) / 100


def num_or_null(v, dp=2):
    if not math.isfinite(v):
        return None
    f = 10 if dp == 1 else 100
    return cround(v * f) / f


def fmt_dollars(v):
    """"+12.50" / "-3.00" / "0.00" """
    c = cents(v)
    if c == 0:
        return "0.00"
    return "%+.2f" % c


def fmt_pct(v):
    """"62%" / "-" for NaN"""
    if not math.isfinite(v):
        return "-"
    return "%.0f%%" % v


def color_of(net):
    c = cents(net)
    return "green" if c > 0 else "red" if c < 0 else "flat"


class DayResult:
    def __init__(self, day=""):
        self.day = day
        self.realized = 0.0
        self.ai_cost = 0.0
        self.net = 0.0
        self.round_trips = self.wins = self.losses = 0
        self.finished = False
        self.trades = []

    def color(self):
        return color_of(self.net)

    def traded(self):
        return self.round_trips > 0 or self.color() != "flat"

    def to_json(self):
        return {"day": self.day, "realized": cents(self.realized), "ai_cost": cents(self.ai_cost),
                "net": cents(self.net), "color": self.color(), "traded": self.traded(),
                "round_trips": self.round_trips, "wins": self.wins, "losses": self.losses, "finished": self.finished}


def read_day_result(folder, day):
    """One day folder (missing folder or files: a flat day with finished = False)"""
    from osa.settings.settings import CoreConfig
    from osa.trading.session import Session
    r = DayResult(day)
    s, _ = json_io.read_json(folder + "/summary.json")
    have_summary = isinstance(s, dict)
    if have_summary:
        r.finished = True
        r.realized = jvalue(s, "realized", 0.0)
        r.round_trips = jvalue(s, "round_trips", 0)
        r.wins = jvalue(s, "wins", 0)
        r.losses = jvalue(s, "losses", 0)
        if isinstance(s.get("trades"), list):
            r.trades = s["trades"]
    elif os.path.exists(folder + "/journal.jsonl"):
        ses = Session(CoreConfig(), folder, cal.parse_date(day))
        if ses.recover():
            st = ses.day_state()
            r.realized = dollars(st.realized)
            for c in st.closed:
                r.round_trips += 1
                if c.pnl > 0:
                    r.wins += 1
                if c.pnl < 0:
                    r.losses += 1
                t = {"symbol": c.symbol, "pnl": dollars(c.pnl)}
                if c.side == Dir.Short:
                    t["side"] = "short"
                r.trades.append(t)
    if have_summary and is_num(s.get("ai_cost_usd")):
        r.ai_cost = float(s["ai_cost_usd"])
    else:
        found = False
        for x in json_io.read_jsonl(folder + "/inputs.jsonl")[0]:
            if isinstance(x, dict) and x.get("type", "") == "ai":
                found = True
                if is_num(x.get("cost_usd")):
                    r.ai_cost += float(x["cost_usd"])
        if not found:
            try:
                names = sorted(os.listdir(folder + "/ai"))
            except OSError:
                names = []
            for n in names:
                if not n.startswith("reply_") or not n.endswith(".json"):
                    continue
                j, _ = json_io.read_json(folder + "/ai/" + n)
                if isinstance(j, dict) and is_num(j.get("total_cost_usd")):
                    r.ai_cost += float(j["total_cost_usd"])
    r.net = r.realized - r.ai_cost
    return r


def read_core_days(prod_data, core, upto=""):
    """The core's day folders up to and including upto (YYYY-MM-DD; "" = all), oldest first"""
    root = os.path.join(prod_data, "cores", core)
    names = []
    try:
        entries = list(os.scandir(root))
    except OSError:
        entries = []
    for e in entries:
        n = e.name
        d = cal.parse_date(n)
        if not e.is_dir() or d is None or cal.iso(d) != n:
            continue
        if upto and n > upto:
            continue
        names.append(n)
    return [read_day_result(os.path.join(root, n), n) for n in sorted(names)]


# ---------------- calendar helpers ----------------

def _date(s):
    return cal.parse_date(s) or cal.Date(0, 0, 0)


def add_days(s, n):
    return cal.iso(cal.civil_from_days(cal.days_from_civil(_date(s)) + n))


def week_of(day):
    """the Monday of the day's week"""
    wd = cal.weekday(_date(day))
    return add_days(day, -(6 if wd == 0 else wd - 1))


def week_last_trading_day(monday):
    last = ""
    for i in range(5):
        d = add_days(monday, i)
        if cal.is_trading_day(_date(d)):
            last = d
    return last


def trading_days_back(asof, n):
    """the last n trading days <= asof, oldest first"""
    v, d, guard = [], asof, 0
    while len(v) < n and guard < n * 3 + 20:
        if cal.is_trading_day(_date(d)):
            v.append(d)
        d = add_days(d, -1)
        guard += 1
    return v[::-1]


def next_trading_day(day):
    d = day
    for _ in range(15):
        d = add_days(d, 1)
        if cal.is_trading_day(_date(d)):
            return d
    return d


# ---------------- weeks and windows ----------------

class WeekResult:
    def __init__(self, week=""):
        self.week = week
        self.net = 0.0
        self.days = self.traded = self.green = self.red = 0
        self.complete = False

    def color(self):
        return color_of(self.net)

    def to_json(self):
        return {"week": self.week, "net": cents(self.net), "color": self.color(), "days": self.days,
                "traded": self.traded, "green": self.green, "red": self.red, "complete": self.complete}


def week_results(days, asof):
    w, last_finished = {}, {}
    for d in days:
        if asof and d.day > asof:
            continue
        k = week_of(d.day)
        x = w.setdefault(k, WeekResult(k))
        x.days += 1
        x.net += d.net
        if d.traded():
            x.traded += 1
        if d.color() == "green":
            x.green += 1
        if d.color() == "red":
            x.red += 1
        last_finished[d.day] = d.finished
    out = []
    for k in sorted(w):
        last = week_last_trading_day(k)
        x = w[k]
        if not asof or last < asof:
            x.complete = True
        elif last == asof:
            x.complete = bool(last_finished.get(last, False))
        out.append(x)
    return out


class WindowScore:
    def __init__(self):
        self.days = self.traded = self.green = self.red = 0
        self.win_pct = NAN
        self.net = 0.0
        self.worst = 0.0
        self.worst_day = ""
        self.red_weeks = 0

    def to_json(self):
        return {"days": self.days, "traded": self.traded, "green": self.green, "red": self.red,
                "win_pct": num_or_null(self.win_pct, 1), "net": cents(self.net), "worst": cents(self.worst),
                "worst_day": self.worst_day, "red_weeks": self.red_weeks}


def window_score(days, window):
    s = WindowScore()
    weeks = {}
    for d in days:
        if d.day not in window:
            continue
        s.days += 1
        s.net += d.net
        k = week_of(d.day)
        weeks[k] = weeks.get(k, 0.0) + d.net
        if d.traded():
            s.traded += 1
        if d.color() == "green":
            s.green += 1
        if d.color() == "red":
            s.red += 1
            if d.net < s.worst:
                s.worst = d.net
                s.worst_day = d.day
    if s.traded:
        s.win_pct = 100.0 * s.green / s.traded
    s.red_weeks = sum(1 for k in sorted(weeks) if color_of(weeks[k]) == "red")
    return s


# ---------------- the scorecard ----------------

class Scorecard:
    def __init__(self):
        self.core = self.model = self.asof = ""
        self.production = False
        self.max_daily_loss = NAN
        self.days = self.traded = self.green = self.red = self.flat = 0
        self.win_pct = NAN
        self.r10 = WindowScore()
        self.longest_red_streak = self.red_streak = 0
        self.avg_green = self.avg_red = NAN
        self.net = 0.0
        self.worst = 0.0
        self.worst_day = ""
        self.worst_vs_limit_pct = NAN
        self.have_today = False
        self.today = DayResult()
        self.weeks = []
        self.red_weeks = self.red_weeks_in_row = 0

    def to_json(self):
        return {"core": self.core, "model": self.model, "asof": self.asof, "production": self.production,
                "days": self.days, "traded": self.traded, "green": self.green, "red": self.red, "flat": self.flat,
                "win_pct": num_or_null(self.win_pct, 1), "rolling10": self.r10.to_json(),
                "longest_red_streak": self.longest_red_streak, "red_streak": self.red_streak,
                "avg_green": num_or_null(self.avg_green), "avg_red": num_or_null(self.avg_red),
                "net": cents(self.net), "worst": cents(self.worst), "worst_day": self.worst_day,
                "max_daily_loss": num_or_null(self.max_daily_loss),
                "worst_vs_limit_pct": num_or_null(self.worst_vs_limit_pct, 1),
                "weeks": [w.to_json() for w in self.weeks], "red_weeks": self.red_weeks,
                "red_weeks_in_row": self.red_weeks_in_row,
                "today": self.today.to_json() if self.have_today else None}

    def line(self):
        s = ""
        if self.have_today:
            s += ("day " + fmt_dollars(self.today.net) + " " + self.today.color() +
                  ("" if self.today.finished else " (in progress)") + "; ")
        s += ("win days %s (%d of %d traded), rolling 10 %s; longest red streak %d (now %d); avg green %s vs avg red "
              "%s; worst %s%s" % (fmt_pct(self.win_pct), self.green, self.traded, fmt_pct(self.r10.win_pct),
                                  self.longest_red_streak, self.red_streak,
                                  fmt_dollars(self.avg_green) if math.isfinite(self.avg_green) else "-",
                                  fmt_dollars(self.avg_red) if math.isfinite(self.avg_red) else "-",
                                  fmt_dollars(self.worst), "" if not self.worst_day else " (" + self.worst_day + ")"))
        if math.isfinite(self.max_daily_loss):
            s += " vs max_daily_loss %s (%s)" % (fmt_dollars(-self.max_daily_loss), fmt_pct(self.worst_vs_limit_pct))
        s += "; net " + fmt_dollars(self.net)
        return s


def score_days(core, all_days, asof, max_daily_loss=NAN):
    c = Scorecard()
    c.core, c.asof, c.max_daily_loss = core, asof, max_daily_loss
    days = [d for d in all_days if not asof or d.day <= asof]
    gsum = rsum = 0.0
    run = 0
    for d in days:
        c.days += 1
        c.net += d.net
        col = d.color()
        if d.traded():
            c.traded += 1
        if col == "green":
            c.green += 1
            gsum += d.net
        elif col == "red":
            c.red += 1
            rsum += d.net
            if d.net < c.worst:
                c.worst = d.net
                c.worst_day = d.day
        else:
            c.flat += 1
        run = run + 1 if col == "red" else 0
        c.longest_red_streak = max(c.longest_red_streak, run)
        if d.day == asof:
            c.have_today = True
            c.today = d
    c.red_streak = run
    if c.traded:
        c.win_pct = 100.0 * c.green / c.traded
    if c.green:
        c.avg_green = gsum / c.green
    if c.red:
        c.avg_red = rsum / c.red
    if math.isfinite(max_daily_loss) and max_daily_loss > 0:
        c.worst_vs_limit_pct = -c.worst / max_daily_loss * 100.0 if c.worst < 0 else 0
    w10 = trading_days_back(asof, 10)
    c.r10 = window_score(days, set(w10))
    c.weeks = week_results(days, asof)
    wrun = 0
    for w in c.weeks:
        if not w.complete:
            continue
        if w.color() == "red":
            c.red_weeks += 1
            wrun += 1
        else:
            wrun = 0
    c.red_weeks_in_row = wrun
    return c


# ---------------- the stock project's baseline ----------------

class Baseline:
    def __init__(self, label=""):
        self.label = label
        self.ledger = ""
        self.days = self.traded = self.up = self.down = 0
        self.net = 0.0
        self.by_day = {}

    def to_json(self):
        return {"label": self.label, "ledger": self.ledger, "days": self.days, "traded": self.traded, "up": self.up,
                "down": self.down, "net": cents(self.net), "by_day": dict(sorted(self.by_day.items()))}

    def line(self):
        return "%s up %d of %d traded days, net %s (old_osa, %d days)" % (self.label, self.up, self.traded,
                                                                         fmt_dollars(self.net), self.days)


def old_osa_baseline(osa_data, osa_core, days, label):
    """The stock project's results for the same days, read only from its ledgers: osa_core "" = the production
    root's paper ledger, else that core's virtual ledger; <day>.jsonl and <day>_short.jsonl."""
    from osa.cores.old_osa_ledger import old_osa_round_trips
    b = Baseline(label)
    if not osa_core:
        d = os.path.join(osa_data, "trading", "webull", "paper")   # no-feeds-ok: the stock project's ledger folder (a file read)
    else:
        d = os.path.join(osa_data, "cores", osa_core, "trading", "webull", "virtual")   # no-feeds-ok: ledger folder
    b.ledger = "production" if not osa_core else osa_core
    for day in days:
        pnl, trips, found = 0.0, 0, False
        for f in (day + ".jsonl", day + "_short.jsonl"):
            p = os.path.join(d, f)
            if not os.path.exists(p):
                continue
            found = True
            for r in old_osa_round_trips(p, b.ledger, "", day):
                pnl += r.pnl
                trips += 1
        if not found:
            continue
        b.days += 1
        b.net += pnl
        if trips > 0:
            b.traded += 1
            if color_of(pnl) == "green":
                b.up += 1
            if color_of(pnl) == "red":
                b.down += 1
        b.by_day[day] = {"pnl": cents(pnl), "trips": trips}
    return b
