# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The inputs of the TAM / FAM hold cores, read from the engine's files (read-only, no API call):
  the plan book   <root>/screeners/<tam|fam>/reports/<m>_plans.json (written by the engine's hold runs). <root> is
                  <osa_data> for the main core and <osa_data>/cores/hold/<m>/<osa_core> for another engine core.
  daily bars      <osa_data>/var/osa_hold/<m>/bars_latest.json "1d" (about 400 days a symbol, today's bar after the
                  after-close run); a symbol it lacks from the newest <osa_data>/all_stocks/<SYM>/<SYM>_bars_<stamp>.csv
  5-minute bars   <osa_data>/market/feed/<day>/bars.jsonl "k": "m" lines (the engine's market feed, appended all day;
                  ts = the bar's start in UTC seconds; a later line for the same symbol and ts replaces an earlier
                  one). Only the day's regular session [09:30, the close) is used, and only bars closed by the time
                  asked. A plan's symbol may have none that day: the hold core then uses the daily rule for it.
The fields used are the ones parse_hold_plan, parse_daily_rows, parse_daily_csv and parse_feed_line read."""
import json
import math
import os
import re
from dataclasses import dataclass, field

from osa.calendar import market as cal
from osa.core.cnum import is_num
from osa.core.json_io import read_json, read_text
from osa.core.splits import load_dividends, load_splits, split_px, split_qty, splits_path
from osa.core.types import Bar, dollars, px


@dataclass
class HoldAdd:
    price: int = 0
    weight: float = 0.0   # a part of plan_dollars


@dataclass
class HoldTarget:
    price: int = 0
    part: float = 0.0     # a part of the shares held when it is placed (the last target: all that is left)


@dataclass
class HoldPlan:
    """One plan of the model's plan book, the fields the trader reads."""
    id: str = ""
    model: str = ""
    symbol: str = ""                  # "product"
    issued: int = 0
    score: float = 0.0
    rating: str = ""                  # the model's rating ("" not given): trade_memory's setup
    entry_low: int = 0
    entry_high: int = 0
    stop: int = 0
    entry_by: int = 0                 # no entry after this
    entry_weight: float = 0.5
    adds: list = field(default_factory=list)
    targets: list = field(default_factory=list)
    stop_rule: str = ""               # "low" (TAM) | "weekly_close" (FAM): informative, the core's model decides; an
                                      # AI plan's own choice
    time_stop: int = 0                # 0: none. Sell everything if no target has sold by then (TAM)
    max_hold: int = 0                 # sell everything at this time
    breakeven_after: bool = False     # the stop to the cost after Sell 1 (TAM)
    status: str = ""                  # OPEN WAITING (active) | STOPPED SOLD CANCELLED EXPIRED CLOSED (closed)
    closed: int = 0                   # when the model closed it (0: active)
    close_reason: str = ""
    # an AI hold core's own plan ("source": "ai"): its stop (0: none) and targets (none: held until the AI exits it or
    # max hold) are optional, and it may name its size; it is never "gone from the book"
    ai: bool = False
    # an AI plan that sells borrowed shares (A470): entry_high is the lowest price it sells at, the stop is over it
    is_short: bool = False
    # a short: "easy" | "hard" | "no" when it was planned; "" = not checked. Told, never a reason to refuse; no fee
    borrow: str = ""
    shares: int = 0                   # > 0: the size the AI (or a manual ticket) asked for
    dollars_size: float = 0.0         # > 0: the size in dollars (when no shares)
    setup: str = ""
    reason: str = ""
    # a manual buy ticket ("manual": true): its own shares, a DAY limit at entry_high until it fills or entry_by
    # passes; the stop (0: none) and the targets (none) are optional; never "gone from the book", never held back by
    # max_open_plans; the money gate still applies
    manual: bool = False
    # the ex dates of the stock splits its prices (and shares) already carry (A433; none: the key is not written)
    splits: list = field(default_factory=list)

    def ended_at(self, now):
        """Closed by the model by `now` with a status that ends the trade (CLOSED = every sell point reached: the
        trader's own sells handle that)."""
        return 0 < self.closed <= now and self.status in ("STOPPED", "SOLD", "CANCELLED", "EXPIRED")

    def closed_at(self, now):
        return 0 < self.closed <= now


def hold_no_end():
    """"No last day": a max_hold this far away never sells (a manual ticket, an AI plan that names none)."""
    return cal.from_et(cal.Date(2099, 12, 31), 960)


def hold_stop_check(v):
    """The AI's "stop_check" as the plan's stop_rule: "every_bar" -> "low", "week_end" -> "weekly_close", else ""."""
    if not isinstance(v, str):
        return ""
    return "low" if v == "every_bar" else "weekly_close" if v == "week_end" else ""


def _time_field(j, k, optional):
    """(ok, t)."""
    v = j.get(k)
    if k not in j or v is None or v == "":
        return optional, 0
    if not isinstance(v, str):
        return False, 0
    t = cal.parse_time(v)
    return (t is not None), (t or 0)


def _price_field(j, k):
    """The price (> 0, finite) or None."""
    v = j.get(k) if isinstance(j, dict) else None
    if not is_num(v):
        return None
    d = float(v)
    if not math.isfinite(d) or d <= 0:
        return None
    return px(d)


def _num_or(j, k, d):
    v = j.get(k) if isinstance(j, dict) else None
    return float(v) if is_num(v) else d


def _str_or(j, k):
    v = j.get(k) if isinstance(j, dict) else None
    return v if isinstance(v, str) else ""


def parse_hold_plan(j):
    """(plan, "") or (None, why) when a field the trader needs is missing or wrong."""
    def bad(w):
        pre = j["id"] + ": " if isinstance(j, dict) and isinstance(j.get("id"), str) else ""
        return None, pre + w
    if not isinstance(j, dict):
        return bad("a plan must be an object")
    x = HoldPlan()
    x.id = _str_or(j, "id")
    x.symbol = _str_or(j, "product")
    if not x.id or not x.symbol:
        return bad("no id or product")
    x.model = _str_or(j, "model")
    x.ai = _str_or(j, "source") == "ai"
    x.manual = j.get("manual") is True
    x.is_short = x.ai and _str_or(j, "side") == "short"
    if x.is_short:
        x.borrow = _str_or(j, "borrow")
    own_levels = x.ai or x.manual   # the stop and the targets are optional
    for k, opt in (("issued", False), ("entry_by", False), ("max_hold", False), ("time_stop", True), ("closed", True)):
        ok, t = _time_field(j, k, opt)
        if not ok:
            return bad(k + " is not a time")
        setattr(x, k, t)
    eh = _price_field(j, "entry_high")
    if eh is None:
        return bad("no entry_high")
    x.entry_high = eh
    st = _price_field(j, "stop")
    if st is None:
        sv = j.get("stop")
        if not (own_levels and ("stop" not in j or sv is None or (is_num(sv) and sv == 0))):
            return bad("no stop")
        st = 0
    x.stop = st
    x.entry_low = _price_field(j, "entry_low") or 0
    x.score = _num_or(j, "score", 0.0)
    x.rating = _str_or(j, "rating")
    x.entry_weight = _num_or(j, "entry_weight", 0.5)
    if not (0 < x.entry_weight <= 1):
        return bad("entry_weight must be over 0 and at most 1")
    if isinstance(j.get("adds"), list):
        for a in j["adds"]:
            p = _price_field(a, "price")
            if p is None:
                return bad("an add has no price")
            w = _num_or(a, "weight", 0.0)
            if not (0 < w <= 1):
                return bad("an add weight must be over 0 and at most 1")
            x.adds.append(HoldAdd(p, w))
    tg = j.get("targets")
    if not own_levels and (not isinstance(tg, list) or not tg):
        return bad("no targets")
    if isinstance(tg, list):
        for t in tg:
            p = _price_field(t, "price")
            if p is None and x.ai and isinstance(t, dict) and _num_or(t, "price", -1) == 0:
                p = 0   # a target the AI took away
            if p is None:
                return bad("a target has no price")
            part = _num_or(t, "part", 1.0)
            if not (0 < part <= 1):
                return bad("a target part must be over 0 and at most 1")
            x.targets.append(HoldTarget(p, part))
    x.stop_rule = _str_or(j, "stop_rule")
    b = j.get("breakeven_after")
    x.breakeven_after = "breakeven_after" in j and b is not None and not (is_num(b) and b == 0) and b is not False
    x.status = _str_or(j, "status")
    x.close_reason = _str_or(j, "close_reason")
    if (x.stop > 0 and x.stop <= x.entry_high) if x.is_short else x.stop >= x.entry_high:
        return bad("the stop of a short is not over its entry" if x.is_short else "the stop is not under entry_high")
    if x.ai:
        sh = _num_or(j, "shares", 0.0)
        x.shares = int(min(sh, 1e9)) if math.isfinite(sh) and sh > 0 else 0
        dl = _num_or(j, "dollars", 0.0)
        x.dollars_size = dl if math.isfinite(dl) and dl > 0 else 0.0
        x.setup = _str_or(j, "setup")
        x.reason = _str_or(j, "reason")
    if x.manual:
        sh = _num_or(j, "shares", 0.0)
        if not (math.isfinite(sh) and 1 <= sh <= 1e9 and sh == math.floor(sh)):
            return bad("a manual ticket needs whole shares >= 1")
        x.shares = int(sh)
        x.reason = _str_or(j, "reason")
    if isinstance(j.get("splits"), list):
        x.splits = [d for d in j["splits"] if isinstance(d, str)]
    return x, ""


def split_hold_plan(p, s):
    """A split of the plan's stock (A433): every price divided by the ratio, the shares it asks for multiplied by it,
    the ex date noted. False (nothing changed) when the plan is another stock's, was issued on or after the ex date, or
    already carries this split."""
    if not s.ok() or p.symbol != s.symbol or cal.iso(cal.to_et(p.issued).date) >= s.ex_date:
        return False
    if s.ex_date in p.splits:
        return False
    p.entry_low = split_px(p.entry_low, s)
    p.entry_high = split_px(p.entry_high, s)
    p.stop = split_px(p.stop, s)
    for a in p.adds:
        a.price = split_px(a.price, s)
    for t in p.targets:
        t.price = split_px(t.price, s)
    if p.shares > 0:
        p.shares = max(split_qty(p.shares, s)[0], 1)
    p.splits.append(s.ex_date)
    return True


def hold_plan_json(p):
    """The same shape back (for the step record; parse_hold_plan reads it again to the same plan)."""
    j = {"id": p.id, "model": p.model, "product": p.symbol, "issued": cal.et_iso(p.issued), "score": float(p.score),
         "entry_high": dollars(p.entry_high), "entry_by": cal.et_iso(p.entry_by), "entry_weight": float(p.entry_weight),
         "adds": [{"price": dollars(a.price), "weight": float(a.weight)} for a in p.adds],
         "stop": dollars(p.stop), "stop_rule": p.stop_rule,
         "targets": [{"price": dollars(t.price), "part": float(t.part)} for t in p.targets],
         "time_stop": cal.et_iso(p.time_stop) if p.time_stop else None, "max_hold": cal.et_iso(p.max_hold),
         "breakeven_after": 1 if p.breakeven_after else None, "status": p.status,
         "closed": cal.et_iso(p.closed) if p.closed else None, "close_reason": p.close_reason}
    if p.entry_low:
        j["entry_low"] = dollars(p.entry_low)
    if p.rating:
        j["rating"] = p.rating
    if p.ai:
        j["source"] = "ai"
        if p.is_short:
            j["side"] = "short"
        if p.borrow:
            j["borrow"] = p.borrow
        j["stop"] = dollars(p.stop) if p.stop else None
        if p.shares:
            j["shares"] = p.shares
        if p.dollars_size > 0:
            j["dollars"] = p.dollars_size
        j["setup"] = p.setup
        j["reason"] = p.reason
    if p.manual:
        j["manual"] = True
        j["shares"] = p.shares
        j["reason"] = p.reason
    if p.splits:
        j["splits"] = list(p.splits)
    return j


def parse_plan_book(book, errors=None):
    """Every plan of a plan book ({"active": {id: plan}, "closed": [plan]}); a bad plan is skipped, its reason kept."""
    out = []

    def one(j):
        p, why = parse_hold_plan(j)
        if p is not None:
            out.append(p)
        elif errors is not None:
            errors.append(why)
    if not isinstance(book, dict):
        return out
    if isinstance(book.get("active"), dict):
        for k in sorted(book["active"]):   # the engine's JSON objects iterate in key order
            one(book["active"][k])
    if isinstance(book.get("closed"), list):
        for p in book["closed"]:
            one(p)
    return out


def daily_bar(d, o, h, l, c, v):
    """One daily bar: t = 09:30 US Eastern of its day (so an order placed before the open works on it)."""
    return Bar(cal.from_et(d, 570), px(o), px(h), px(l), px(c), v)


def parse_daily_rows(rows):
    """bars_latest.json's "1d" rows of one symbol ([["YYYY-MM-DD", o, h, l, c, v], ...]) by day."""
    out = {}
    if not isinstance(rows, list):
        return out
    for r in rows:
        if not isinstance(r, list) or len(r) < 5 or not isinstance(r[0], str):
            continue
        d = cal.parse_date(r[0])
        if d is None:
            continue
        if not all(is_num(r[i]) and r[i] > 0 for i in range(1, 5)):
            continue
        v = int(r[5]) if len(r) > 5 and is_num(r[5]) else 0
        out[cal.iso(d)] = daily_bar(d, float(r[1]), float(r[2]), float(r[3]), float(r[4]), v)
    return out


_NUM = re.compile(r"\s*[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")


def _strtod(s):
    """C strtod: the number at the start of s (0.0 when there is none)."""
    m = _NUM.match(s)
    return float(m.group(0)) if m else 0.0


def parse_daily_csv(text):
    """An all_stocks bars CSV (Date,Time,Timezone,Open,High,Low,Close,Volume,...) by day."""
    out = {}
    lines = text.split("\n")
    if text.endswith("\n"):
        lines.pop()
    if not lines or (len(lines) == 1 and not text):
        return out

    def split(s):
        return s.replace("\r", "").split(",")
    head = split(lines[0])

    def col(n):
        return head.index(n) if n in head else -1
    cd, co, ch, cl, cc, cv = col("Date"), col("Open"), col("High"), col("Low"), col("Close"), col("Volume")
    if min(cd, co, ch, cl, cc) < 0:
        return out
    need = max(cd, co, ch, cl, cc)
    for line in lines[1:]:
        f = split(line)
        if len(f) <= need:
            continue
        d = cal.parse_date(f[cd])
        if d is None:
            continue
        o, h, l, c = _strtod(f[co]), _strtod(f[ch]), _strtod(f[cl]), _strtod(f[cc])
        if not (o > 0 and h > 0 and l > 0 and c > 0):
            continue
        v = int(_strtod(f[cv])) if 0 <= cv < len(f) else 0
        out[cal.iso(d)] = daily_bar(d, o, h, l, c, v)
    return out


class HoldSource:
    """Where a hold core's inputs come from (the engine's files live; a test's memory)."""

    def plans(self):
        """(plans, "") now, or (None, why) when the plan book cannot be read (the step then adopts nothing and ends
        nothing by the book)."""
        raise NotImplementedError

    def bar(self, symbol, day):
        """The daily bar of a symbol on a day, or None."""
        raise NotImplementedError

    def bars5(self, symbol, day, until):
        """The day's 5-minute bars of a symbol that closed by `until`, 04:00 to 20:00 (oldest first); [] when none. A
        core without hold.extended_hours leaves out those outside the regular session (HoldCore.day_bars)."""
        return []

    def bars5_final(self, symbol, day, until):
        """The same, without a bar the feed may still change (A467: a bar is given to the book once)."""
        return self.bars5(symbol, day, until)

    def facts(self, symbols):
        """What the files say about these stocks (A462, hold/facts.py hold_file_facts): the hold AI's context only."""
        return {}

    def splits(self):
        """The known stock splits (A433): (splits, "") or (None, why) when there is no file (nothing is adjusted)."""
        return None, "no splits source"

    def dividends(self):
        """The known cash dividends (A439); None when there is no file."""
        return None


def parse_feed_line(line, day):
    """One feed line ({"k": "m", "s", "ts", "o", "h", "l", "c", "v", "f"}) as (symbol, bar, final) of `day`, 04:00 to
    20:00; None for any other line (daily rows, another day, outside those hours, a bad price). final: the feed says
    the bar is done ("f" not 0; a line without it is a whole bar)."""
    if '"k": "m"' not in line and '"k":"m"' not in line:
        return None
    try:
        j = json.loads(line)
    except ValueError:
        return None   # a torn last line: read again when it is whole
    if not isinstance(j, dict) or j.get("k") != "m" or not isinstance(j.get("s"), str) or not is_num(j.get("ts")):
        return None
    t = int(j["ts"])
    et = cal.to_et(t)
    if et.date != day or et.minute < 240 or et.minute >= cal.session_end_minute(day, cal.Session.Post):
        return None
    v = []
    for k in ("o", "h", "l", "c"):
        x = j.get(k)
        if not is_num(x) or not math.isfinite(x) or x <= 0:
            return None
        v.append(float(x))
    vol = int(j["v"]) if is_num(j.get("v")) else 0
    final = not is_num(j.get("f")) or float(j["f"]) != 0
    return j["s"], Bar(t, px(v[0]), px(v[1]), px(v[2]), px(v[3]), vol), final


class FeedBars:
    """The engine's market feed file of a day, read as it grows (only the bytes appended since the last read)."""
    BAR_SETTLED = 600   # kBarSettled: a bar that ended this long ago is taken as done

    def __init__(self, osa_data):
        self._osa = osa_data
        self._day = ""
        self._offset = 0
        self._bars = {}      # symbol -> bar start -> bar (04:00 to 20:00)
        self._forming = {}   # symbol -> the starts of those last written before they ended

    def _refresh(self, day):
        d = cal.iso(day)
        if d != self._day:
            self._day, self._offset, self._bars, self._forming = d, 0, {}, {}
        path = os.path.join(self._osa, "market", "feed", d, "bars.jsonl")
        try:
            size = os.path.getsize(path)
        except OSError:
            return
        if size <= self._offset:
            return
        try:
            with open(path, "rb") as f:
                f.seek(self._offset)
                data = f.read()
        except OSError:
            return
        pos = 0
        while True:
            nl = data.find(b"\n", pos)
            if nl < 0:
                break   # no newline yet: a line still being written
            r = parse_feed_line(data[pos:nl].decode("utf-8", "replace"), day)
            pos = nl + 1
            if r is not None:
                self._bars.setdefault(r[0], {})[r[1].t] = r[1]   # a later line for the same bar replaces it
                if r[2]:
                    self._forming.get(r[0], set()).discard(r[1].t)
                else:
                    self._forming.setdefault(r[0], set()).add(r[1].t)
        self._offset += pos

    def bars5(self, symbol, day, until, final_only=False):
        """final_only: the bars the feed says are done (its "f": 1), and any that ended BAR_SETTLED seconds before
        `until`."""
        self._refresh(day)
        m = self._bars.get(symbol)
        if not m:
            return []
        forming = self._forming.get(symbol, set())
        return [m[t] for t in sorted(m) if t + 300 <= until
                and (not final_only or t + 300 + self.BAR_SETTLED <= until or t not in forming)]


_SHARED_FEEDS = {}   # osa_data -> FeedBars: one reader for every hold core of the process (A467)


def shared_feed(osa_data):
    f = _SHARED_FEEDS.get(osa_data)
    if f is None:
        f = _SHARED_FEEDS[osa_data] = FeedBars(osa_data)
    return f


class OsaHoldSource(HoldSource):
    """The engine's files. model "tam" | "fam"; osa_core "" = the main root."""

    def __init__(self, osa_data, model, osa_core=""):
        self._osa = osa_data
        self._model = model
        root = osa_data if not osa_core else os.path.join(osa_data, "cores", "hold", model, osa_core)
        self._plans = os.path.join(root, "screeners", model, "reports", model + "_plans.json")
        self._latest_mtime = -2
        self._latest = {}   # symbol -> day -> bar
        self._csv = {}      # symbol -> (file, bars)
        self._feed = shared_feed(osa_data)   # the day's file is parsed once (A467)

    def splits(self):
        return load_splits(splits_path(self._osa))

    def dividends(self):
        return load_dividends(splits_path(self._osa))

    def plan_path(self):
        return self._plans

    def plans(self):
        book, why = read_json(self._plans)
        if book is None:
            return None, why
        if not isinstance(book, dict) or "active" not in book:
            return None, self._plans + ': not a plan book (no "active")'
        return parse_plan_book(book), ""

    def _load_latest(self):
        p = os.path.join(self._osa, "var", "osa_hold", self._model, "bars_latest.json")
        try:
            mt = os.stat(p).st_mtime_ns
        except OSError:
            mt = -1
        if mt == self._latest_mtime:
            return
        self._latest_mtime = mt
        self._latest = {}
        if mt < 0:
            return
        j, _ = read_json(p)
        if not isinstance(j, dict) or not isinstance(j.get("1d"), dict):
            return
        for k, rows in j["1d"].items():
            self._latest[k] = parse_daily_rows(rows)

    def bar(self, symbol, day):
        self._load_latest()
        d = cal.iso(day)
        b = self._latest.get(symbol, {}).get(d)
        if b is not None:
            return b
        folder = os.path.join(self._osa, "all_stocks", symbol)
        prefix = symbol + "_bars_"
        try:
            names = [n for n in os.listdir(folder) if n.startswith(prefix) and len(n) > 4 and n.endswith(".csv")]
        except OSError:
            names = []
        if not names:
            return None
        best = max(names)   # the file names sort by their stamp
        have = self._csv.get(symbol)
        if have is None or have[0] != best:
            text = read_text(os.path.join(folder, best))
            if text is None:
                return None
            have = (best, parse_daily_csv(text))
            self._csv[symbol] = have
        return have[1].get(d)

    def bars5(self, symbol, day, until):
        return self._feed.bars5(symbol, day, until)

    def bars5_final(self, symbol, day, until):
        return self._feed.bars5(symbol, day, until, True)

    def facts(self, symbols):
        from .facts import hold_file_facts
        return hold_file_facts(self._osa, os.path.dirname(self._plans), self._model, symbols)
