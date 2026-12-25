# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""hot: the news/hot files the trading-tool project reads, written in the same paths, fields and line format under
the output root (output_root: the staging root until the takeover):

  news/hot/pm_triggers.jsonl                the 1-minute price / volume trigger's fires (04:00-09:30, 16:00-20:00 ET)
  news/hot/ah_watch/<day>.json              the after-hours watch (the post passes' movers), closes_<day>.json
  news/hot/ah_watch/overnight_<day>.json    the overnight scan (20:00-04:00, the overnight venue's snapshots)
  news/hot/gap_plan/<day>.json              the 04:01 gap plan (after hours + overnight + the first premarket prints)
  news/hot/runners.json                     the runner detector (news items, today's halts, 1 minute bars)
  news/bus/events.jsonl, news/bus/wake      the fires' "spike" events and the plan's "gap_plan" event

Quotes come through a Market: files only (recorded bars and snapshots). The twin makes no market data call: a live
pass needs the snapshots another service writes, and none does here."""
import json
import math
import os
import re
import sys
import time as _time

from osa.calendar import market as cal
from osa.core import json_io
from osa.core.output_root import read_output_root
from osa.data.news.contract import bus_line, wake_text
from osa.data.lists import picks as lpicks
from osa.data.news.item import about_by_text, et_day, from_line, iso_utc, py_dumps
from osa.data.news.service import osa_owns_feeds


def _cround(x):
    """C round(): half away from zero, a float"""
    if not math.isfinite(x):
        return x
    return math.copysign(math.floor(abs(x) + 0.5), x)


def _num(c, k, d):
    v = c.get(k) if isinstance(c, dict) else None
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else float(d)


def _fnum(v):
    if isinstance(v, bool):
        return 1.0 if v else 0.0
    return float(v) if isinstance(v, (int, float)) else 0.0


def _sor(o, k):
    v = o.get(k) if isinstance(o, dict) else None
    return v if isinstance(v, str) else ""


def _truthy(v):
    if v is None:
        return False
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    if isinstance(v, (str, list, dict)):
        return len(v) > 0
    return True


def _get(o, k):
    return o.get(k) if isinstance(o, dict) else None


def _round4(x):
    return _cround(x * 10000) / 10000


def _py_round(x, nd):
    if not math.isfinite(x):
        return x
    return round(x, nd)


def _fmt_k(d):
    return "$%.1fM" % (d / 1e6) if d >= 1e6 else "$%.0fK" % (d / 1e3)


def _fmt_pct(x):
    return "%+.0f%%" % (x * 100)


def _parse_utc(s):
    if not isinstance(s, str) or len(s) < 19:
        return 0
    t = cal.parse_time(s[:19] + "Z")
    return t if t is not None else 0


def _add_days(d, n):
    return cal.civil_from_days(cal.days_from_civil(d) + n)


def _load(path):
    t = json_io.read_text(path) if path else None
    if t is None:
        return None
    try:
        return json.loads(t)
    except ValueError:
        return None


def _write(path, text):
    return json_io.atomic_write(path, text)[0]


def _append_line(path, line):
    return json_io.locked_read_append(path, json_io.FileMark(), lambda tail, reset: line + "\n")[0]


def _hot_dir(root):
    return root + "/news/hot"


def _watch_dir(root):
    return _hot_dir(root) + "/ah_watch"


def _newest(root, prefix, day, or_equal):
    d = _watch_dir(root)
    try:
        names = os.listdir(d)
    except OSError:
        return ""
    best = ""
    for n in names:
        if len(n) != len(prefix) + 15 or not n.startswith(prefix) or not n.endswith(".json"):
            continue
        dd = n[len(prefix):len(prefix) + 10]
        if dd[4] != "-" or not dd[0].isdigit():
            continue
        if (dd <= day if or_equal else dd < day) and dd > best:
            best = dd
    return d + "/" + prefix + best + ".json" if best else ""


_seq = [0]


def _new_id(now):
    i = "%d-%d-%d" % (int(now * 1000), os.getpid(), _seq[0])
    _seq[0] += 1
    return i


def _publish(root, now, kind, syms, rating, title, source):
    id_ = _new_id(now)
    d = root + "/news/bus"
    ok = _append_line(d + "/events.jsonl", bus_line(id_, iso_utc(int(now)), now, kind, syms, rating, title, source,
                                                    "osa_news_hot"))
    return _write(d + "/wake", wake_text(now, id_, kind, syms)) and ok


def py_dumps_indent1(v):
    """JSON the way Python's json.dumps(v, indent=1) writes it"""
    return json.dumps(v, indent=1)


# ---------------------------------------------------------------- market files
class Bar:
    __slots__ = ("t", "o", "h", "l", "c", "v", "vw")

    def __init__(self, t=0, o=0.0, h=0.0, l=0.0, c=0.0, v=0.0, vw=0.0):
        self.t, self.o, self.h, self.l, self.c, self.v, self.vw = t, float(o), float(h), float(l), float(c), float(v), float(vw)


class Snap:
    def __init__(self):
        self.last = 0.0
        self.last_t = 0
        self.daily_day = ""
        self.daily_t = 0
        self.daily_c = self.daily_v = self.daily_vw = self.prev_c = 0.0


def parse_snapshots(text):
    """{symbol: Snap} or None"""
    try:
        doc = json.loads(text)
    except ValueError:
        return None
    if not isinstance(doc, dict):
        return None
    out = {}
    for k, v in doc.items():
        if not isinstance(v, dict):
            continue
        tr, daily, prev = _get(v, "latestTrade"), _get(v, "dailyBar"), _get(v, "prevDailyBar")
        s = Snap()
        s.last = _num(tr, "p", 0)
        s.last_t = _parse_utc(_sor(tr, "t"))
        dt = _sor(daily, "t")
        s.daily_day = dt[:10]
        s.daily_t = _parse_utc(dt)
        s.daily_c = _num(daily, "c", 0)
        s.daily_v = _num(daily, "v", 0)
        s.daily_vw = _num(daily, "vw", 0)
        s.prev_c = _num(prev, "c", 0)
        out[k] = s
    return out


def parse_bars_json(text):
    try:
        a = json.loads(text)
    except ValueError:
        return []
    if not isinstance(a, list):
        return []
    out = []
    for b in a:
        t = _parse_utc(_sor(b, "t"))
        if not t:
            continue
        out.append(Bar(t, _num(b, "o", 0), _num(b, "h", 0), _num(b, "l", 0), _num(b, "c", 0), _num(b, "v", 0),
                       _num(b, "vw", 0)))
    out.sort(key=lambda x: x.t)
    return out


class Market:
    def snapshots(self, feed, now):
        """({symbol: Snap}, "") or (None, why)"""
        raise NotImplementedError

    def newest_snapshot(self, feed, now):
        """the time of the newest snapshots of a feed at or before now: 0 = none, -1 = not known (the boats pass then
        reads snapshots() as before)"""
        return -1

    def bars(self, symbols, frm, now):
        raise NotImplementedError

    def names(self):
        return {}


class FileMarket(Market):
    """bars_dir/<ET day>/<SYMBOL>.json ([{"t","o","h","l","c","v","vw"}]); snaps_dir/<feed>/<epoch>.json (the snapshots
    document, a "_source" string skipped; the newest at or before now); assets_file {"SYM": "name"} (optional)"""

    def __init__(self, bars_dir, snaps_dir, assets_file):
        self._bars, self._snaps, self._assets = bars_dir, snaps_dir, assets_file
        self.max_age_sec = 0

    def _newest_file(self, feed, now):
        d = self._snaps + "/" + feed
        best, best_t = "", 0
        try:
            names = os.listdir(d)
        except OSError:
            names = []
        for n in names:
            if len(n) < 6 or not n.endswith(".json"):
                continue
            m = re.match(r"\s*[+-]?\d+", n)
            t = int(m.group(0)) if m else 0
            if 0 < t <= now and t > best_t:
                best_t, best = t, d + "/" + n
        return best_t, best

    def newest_snapshot(self, feed, now):
        if not self._snaps:
            return -1
        return self._newest_file(feed, now)[0]

    def snapshots(self, feed, now):
        if not self._snaps:
            return None, "no live snapshots: the market data port supplies them (osa_prod makes no market data call of its own)"
        d = self._snaps + "/" + feed
        best_t, best = self._newest_file(feed, now)
        text = json_io.read_text(best) if best else None
        if text is None:
            return None, "no " + feed + " snapshots at or before " + iso_utc(now) + " in " + d
        if self.max_age_sec > 0 and now - best_t > self.max_age_sec:
            return None, ("the newest " + feed + " snapshots (" + iso_utc(best_t) + ") are older than %d s" %
                          self.max_age_sec)
        out = parse_snapshots(text)
        if out is None:
            return None, "unreadable snapshots " + best
        return out, ""

    def bars(self, symbols, frm, now):
        out = {}
        if not self._bars:
            return out
        d0, d1 = cal.to_et(frm).date, cal.to_et(now).date
        for sym in symbols:
            v = []
            d = d0
            while not d1 < d:
                text = json_io.read_text(self._bars + "/" + cal.iso(d) + "/" + sym + ".json")
                if text is not None:
                    v += [b for b in parse_bars_json(text) if b.t >= frm and b.t + 60 <= now]
                d = _add_days(d, 1)
            if v:
                out[sym] = v
        return out

    def names(self):
        a = _load(self._assets)
        return {k: v for k, v in a.items() if isinstance(v, str)} if isinstance(a, dict) else {}


# ---------------------------------------------------------------- the 1-minute trigger
def defaults():
    return {"pm_trigger_sec": 60, "pm_windows": "04:00-09:30,16:00-20:00", "pm_min_move": 0.05, "pm_min_day_move": 0.05,
            "pm_lookback_min": 10, "pm_volume_x": 3.0, "pm_min_dollars": 25000, "pm_min_price": 0,
            "pm_max_quote_age_min": 15, "pm_candidates_max": 400, "pm_refire_pct": 0.15, "pm_refire_min": 10,
            "pm_max_per_symbol": 3, "pm_skip_funds": True, "pm_moving_min_day": 0.10, "pm_moving_min_dollars": 50000,
            "pm_boats_sec": 300, "pm_boats_min_dollars": 25000, "pm_gap_plan": True, "pm_gap_plan_at": "04:01",
            "pm_gap_plan_top": 8, "pm_gap_min_move": 0.10, "pm_gap_min_dollars": 25000, "pm_pick": True,
            "pm_max_picks_per_hour": 30, "pm_max_fires_per_pass": 5}


class Eval:
    def __init__(self):
        self.trigger = self.moving = False
        self.day = self.recent = self.ratio = self.recent_dollars = self.dollars = self.high = 0.0


def evaluate(bars, last, ref, session_start, now, cfg):
    e = Eval()
    if ref <= 0 or last <= 0:
        return e
    lookback = _num(cfg, "pm_lookback_min", 10) * 60
    wstart = now - int(lookback)
    ref_recent = prior_v = recent_v = 0.0
    for b in bars:
        if b.t < session_start:
            continue
        px = b.vw if b.vw > 0 else b.c
        e.dollars += b.v * px
        e.high = max(e.high, b.c)
        if b.t < wstart:
            ref_recent = b.c
            prior_v += b.v
        else:
            recent_v += b.v
            e.recent_dollars += b.v * px
    e.high = max(e.high, last)
    if ref_recent <= 0:
        ref_recent = ref
    e.day = last / ref - 1
    e.recent = last / ref_recent - 1
    prior_min = (wstart - session_start) / 60.0
    if prior_min < 5:
        e.ratio = 99.0
    else:
        e.ratio = recent_v / max(prior_v / prior_min * (lookback / 60.0), 1.0)
    e.trigger = (last > 0 and last >= _num(cfg, "pm_min_price", 0) and e.day >= _num(cfg, "pm_min_day_move", 0.05) and
                 e.recent >= _num(cfg, "pm_min_move", 0.05) and e.ratio >= _num(cfg, "pm_volume_x", 3.0) and
                 e.recent_dollars >= _num(cfg, "pm_min_dollars", 25000))
    e.moving = e.day >= _num(cfg, "pm_moving_min_day", 0.10) and e.dollars >= _num(cfg, "pm_moving_min_dollars", 50000)
    return e


def window_of(windows, minute, day=None):
    """"pre" / "post" / "regular" / ""; with the day, an early close moves the post window to it (A446)"""
    close = cal.close_minute(day) if day else 16 * 60
    end = cal.session_end_minute(day, cal.Session.Post) if day else 20 * 60
    for w in windows.split(","):
        d = w.find("-")
        if d < 0:
            continue
        a, b = cal.parse_hhmm(w[:d].strip()), cal.parse_hhmm(w[d + 1:].strip())
        if a < 0 or b <= a:
            continue
        phase = "pre" if a < 9 * 60 + 30 else "post" if a >= 16 * 60 else "regular"
        # A446: an early close day (13:00, the after-hours session to 17:00): the post window starts at that close, a
        # regular one ends there; 13:00 to 16:00 was taken as the regular session
        if phase == "post":
            a -= 16 * 60 - close
            b = min(b, end)
        if phase == "regular":
            b = min(b, close)
        if a <= minute < b:
            return phase
    return ""


class Fired:
    def __init__(self):
        self.n = 0
        self.price = 0.0
        self.t = 0


def fired_from(pm_triggers, day):
    out = {}
    t = json_io.read_text(pm_triggers) or ""
    for line in t.split("\n"):
        try:
            f = json.loads(line)
        except ValueError:
            continue
        ts = _parse_utc(_sor(f, "time"))
        sym = _sor(f, "symbol")
        if not ts or not sym or et_day(ts) != day:
            continue
        x = out.setdefault(sym, Fired())
        x.n = max(x.n + 1, int(_num(f, "n", 0)))
        x.price = _num(f, "last", 0)
        x.t = ts
    return out


def may_fire(fired, sym, last, now, cfg):
    f = fired.get(sym)
    if f is None:
        return True
    return (f.n < int(_num(cfg, "pm_max_per_symbol", 3)) and last >= f.price * (1 + _num(cfg, "pm_refire_pct", 0.15)) and
            now - f.t >= int(_num(cfg, "pm_refire_min", 10) * 60))


def load_facts(path):
    d = _load(path)
    s = _get(d, "symbols")
    return s if isinstance(s, dict) else {}


def store_catalyst(items_dir, sym, since, now):
    """the best item about the stock (its subjects) since `since`: {"score", "title", "rating", "rule", "time"}"""
    best = {"score": 0.0}
    top = -10.0
    by_id, order = {}, []
    start = now - 4 * 86400
    d, d1 = cal.to_et(start).date, cal.to_et(now).date
    needle = '"' + sym + '"'
    while not d1 < d:
        t = json_io.read_text(items_dir + "/" + cal.iso(d) + ".jsonl") or ""
        for line in t.split("\n"):
            if needle not in line:
                continue
            i = from_line(line)
            if i is None or i.time < start or i.time > now or i.fetched > now:
                continue
            if i.id not in by_id:
                order.append(i.id)
            by_id[i.id] = i
        d = _add_days(d, 1)
    items = sorted((by_id[x] for x in order), key=lambda i: -i.time)
    for i in items:
        t = i.time_text or iso_utc(i.time)
        if t < since:
            continue
        if (i.apis and all(a == "nasdaq" for a in i.apis)) or i.kind == "halt":
            continue
        about = any(isinstance(x, str) and x == sym for x in i.subjects)
        # A257: no subjects (osa_prod's store writes []): about_by_text on the item's symbols and title; before this the gap
        # plan's catalyst was 0.0 on every entry (12/21, 12/22) with real news in the store
        if not i.subjects:
            about = about_by_text(i.symbols, i.title, sym)
        if not about:
            continue
        sc = 0.5
        if i.rating in ("explode", "up_lot"):
            sc = 3.0
        elif i.rating == "up_little" and "no rule" not in i.rating_rule:
            sc = 2.0
        elif i.kind == "press_release":
            sc = 1.5
        if i.rating_rule == "offering" or i.rating == "dumped":
            sc = -2.0
        if sc > top:
            top = sc
            best["score"] = sc
            best["title"] = i.title[:120]
            best["rating"] = i.rating
            best["rule"] = i.rating_rule
            best["time"] = t
    return best


def _gap_plan(root, today, now, cfg, snaps, bars, catalyst, float_of):
    g = {}
    min_move, min_dollars = _num(cfg, "pm_gap_min_move", 0.10), _num(cfg, "pm_gap_min_dollars", 25000)
    ah_path, on_path = _newest(root, "", today, False), _newest(root, "overnight_", today, False)
    since_day = os.path.splitext(os.path.basename(ah_path))[0] if ah_path else today

    def new(sym):
        return {"sym": sym, "ah": 0.0, "on": 0.0, "pre": 0.0, "dollars": 0.0, "last": 0.0, "from": []}

    def take(path, what):
        doc = _load(path) if path else None
        if not isinstance(_get(doc, "symbols"), dict):
            return
        for k, v in doc["symbols"].items():
            mv, dl = _fnum(_get(v, "max_day")), _fnum(_get(v, "dollars"))
            if mv < min_move or dl < min_dollars:
                continue
            x = g.setdefault(k, new(k))
            x["ah" if what == "after hours" else "on"] = mv
            x["dollars"] = max(x["dollars"], dl)
            x["from"].append(what)

    take(ah_path, "after hours")
    take(on_path, "overnight")
    for k in sorted(snaps):
        sn = snaps[k]
        ref = sn.prev_c if sn.daily_day == today else sn.daily_c
        last = sn.last
        if ref <= 0 or last <= 0 or now - sn.last_t > 900:
            continue
        chg = last / ref - 1
        dollars = sum(b.v * (b.vw if b.vw > 0 else b.c) for b in bars.get(k, []))
        if k in g:
            x = g[k]
            x["pre"], x["last"] = chg, last
            x["dollars"] = max(x["dollars"], dollars)
            continue
        if chg < min_move or dollars < min_dollars:
            continue
        x = g.setdefault(k, new(k))
        x["pre"], x["last"], x["dollars"] = chg, last, dollars
        x["from"].append("04:00 prints")
    v = []
    since = since_day + "T20:00:00Z"
    for k in sorted(g):
        x = g[k]
        r = {"symbol": x["sym"], "after_hours": _cround(x["ah"] * 1000) / 1000, "overnight": _cround(x["on"] * 1000) / 1000,
             "premarket": _cround(x["pre"] * 1000) / 1000, "dollars": _cround(x["dollars"]), "from": list(x["from"])}
        cat = flt_pts = 0.0
        if catalyst:
            c = catalyst(x["sym"], since)
            cat = _fnum(_get(c, "score"))
            r["catalyst"] = c
        flt = float(float_of(x["sym"])) if float_of else 0.0
        r["float"] = flt if flt > 0 else None
        if flt > 0:
            flt_pts = 2.0 if flt < 10e6 else 1.5 if flt < 20e6 else 1.0 if flt < 50e6 else 0.0
        liq = min(max(math.log10(max(x["dollars"], 1.0) / 25000.0), 0.0), 3.0)
        mv = x["pre"] if x["pre"] > 0 else max(x["ah"], x["on"])
        move_pts = min(max(mv, 0.0), 1.0) * 2
        score = cat + flt_pts + liq + move_pts
        r["score"] = _cround(score * 100) / 100
        r["points"] = {"catalyst": cat, "float": flt_pts, "dollars": _cround(liq * 100) / 100,
                       "move": _cround(move_pts * 100) / 100}
        v.append(r)
    v.sort(key=lambda r: -_fnum(r["score"]))
    plan = {"day": today, "made": iso_utc(now), "after_hours_file": ah_path, "overnight_file": on_path, "ranked": v,
            "top": v[:int(_num(cfg, "pm_gap_plan_top", 8))]}
    _write(_hot_dir(root) + "/gap_plan/" + today + ".json", py_dumps(plan))
    return plan


def _ah_watch(root, day, movers, closes, now):
    p = _watch_dir(root) + "/" + day + ".json"
    doc = _load(p)
    if not isinstance(doc, dict):
        doc = {"day": day, "symbols": {}}
    for k, m in movers.items():
        r = doc["symbols"].get(k)
        if not isinstance(r, dict):
            r = {"first": iso_utc(now), "first_day": m["day"]}
            doc["symbols"][k] = r
        r["close"] = m["ref"]
        r["last"] = m["last"]
        r["day"] = m["day"]
        r["max_day"] = max(_fnum(r.get("max_day")), _fnum(m["day"]))
        r["dollars"] = m["dollars"]
        r["seen"] = iso_utc(now)
    doc["updated"] = float(now)
    _write(p, py_dumps(doc))
    minute = cal.to_et(now).minute
    cp = _watch_dir(root) + "/closes_" + day + ".json"
    if closes and (not os.path.exists(cp) or minute % 10 == 0 or minute >= 19 * 60 + 55):
        _write(cp, py_dumps({k: closes[k] for k in sorted(closes)}))


_FUND = re.compile(r"\b(ETF|ETN|ETFs|Fund|ProShares|Direxion|2X|3X|Daily|Leveraged|Inverse)\b", re.I)


# The boats pass, as the old OSA's worker (20:00 to 04:00 ET only): outside the overnight session, and in its first
# BOATS_WAIT_SEC while no boats snapshot of this session exists yet, it is ok with a "waiting" note and writes nothing;
# on a night with no overnight session (calendar overnight_open: Friday 20:00 to Sunday 20:00, the night before a
# holiday) it is ok with a "skipped: no overnight session" note and writes nothing; a snapshot missing or stale in an
# open session after the wait is still an error
BOATS_WAIT_SEC = 600
# 12/24: the minute pass of 04:00 ran before the day's first sip snapshot; the first 5 minutes of the pre-market wait
# for it (exit 0, "waiting"), a stale snapshot after them is a failure (before_first_input)
FIRST_SNAPSHOT_GRACE_MIN = 5


before_first_input = cal.before_first_input   # the calendar's (osa/calendar/market.py)


class PassResult:
    def __init__(self, kind=""):
        self.kind = kind
        self.phase = self.error = ""
        self.note = ""   # a pass that had nothing to do yet (the boats pass before the overnight snapshots)
        self.scanned = self.candidates = 0
        self.movers = {}
        self.triggers = []
        self.gap_plan = None
        self.bus_events = 0
        self.picks = []   # the tickers of the hot picks the pass wrote (A197), in order
        self.picks_error = ""


def _minute_pass(out, root, now, cfg, m, cat, flt, bus, picks=False):
    e = cal.to_et(now)
    minute = e.minute
    phase = window_of(_sor(cfg, "pm_windows"), minute, e.date)
    out.phase = phase
    if not phase:
        return
    today = cal.iso(e.date)
    sh = 4 * 60 if phase == "pre" else 9 * 60 + 30 if phase == "regular" else cal.close_minute(e.date)
    session_start = cal.from_et(e.date, sh)
    pm_path = _hot_dir(root) + "/pm_triggers.jsonl"
    fired = fired_from(pm_path, today)
    snaps, why = m.snapshots("sip", now)
    if snaps is None:
        out.error = why
        return
    out.scanned = len(snaps)
    min_price, min_day = _num(cfg, "pm_min_price", 0), _num(cfg, "pm_min_day_move", 0.05)
    max_age = _num(cfg, "pm_max_quote_age_min", 15) * 60
    cands, closes = [], {}
    for k in sorted(snaps):
        sn = snaps[k]
        daily_today = sn.daily_day == today
        if phase == "post" and daily_today and sn.daily_c > 0:
            closes[k] = sn.daily_c
        if not sn.last > 0 or sn.last < min_price or not sn.last_t or now - sn.last_t > max_age:
            continue
        ref = (sn.daily_c if daily_today else 0.0) if phase == "post" else (sn.prev_c if daily_today else sn.daily_c)
        if ref <= 0:
            continue
        day = sn.last / ref - 1
        if day < min_day:
            continue
        cands.append((k, sn.last, ref, day))
    if _truthy(_get(cfg, "pm_skip_funds")):
        names = m.names()
        cands = [c for c in cands if not (c[0] in names and _FUND.search(names[c[0]]))]
    cands.sort(key=lambda c: -c[3])   # std::sort: equal moves keep no promised order
    cands = cands[:int(_num(cfg, "pm_candidates_max", 400))]
    out.candidates = len(cands)
    syms = [c[0] for c in cands]
    bars = m.bars(syms, session_start, now) if syms else {}
    movers, fires = {}, []
    for sym, last, ref, _ in cands:
        ev = evaluate(bars.get(sym, []), last, ref, session_start, now, cfg)
        fire = ev.trigger and may_fire(fired, sym, last, now, cfg)
        if not (ev.moving or ev.trigger):
            continue
        r = {"day": _round4(ev.day), "last": last, "ref": ref, "dollars": _cround(ev.dollars),
             "recent": _round4(ev.recent), "ratio": _cround(ev.ratio * 100) / 100,
             "recent_dollars": _cround(ev.recent_dollars), "high": ev.high, "trigger": fire}
        movers[sym] = r
        if fire:
            f = fired.setdefault(sym, Fired())
            f.n += 1
            f.price = last
            f.t = now
            x = dict(r)
            x["symbol"] = sym
            x["phase"] = phase
            x["time"] = iso_utc(now)
            x["n"] = f.n
            fires.append(x)
    out.movers = movers
    out.triggers = fires
    # A474: the stocks moving now, for the news hot list (hot_list.load_movers)
    if not _write(_hot_dir(root) + "/movers_1m.json", py_dumps({"updated": float(now), "phase": phase, "movers": movers})):
        out.note = "movers_1m.json was not written"
    for f in fires:
        _append_line(pm_path, py_dumps(f))
    # the fires, the most dollars in the lookback first (worker.h pm_apply)
    v = sorted(fires, key=lambda f: -_fnum(f["recent_dollars"]))
    if bus:
        for f in v:
            sym = _sor(f, "symbol")
            why = (sym + " " + _fmt_pct(_fnum(f["recent"])) + " in " + "%.0f" % _num(cfg, "pm_lookback_min", 10) +
                   " min (" + _fmt_pct(_fnum(f["day"])) + " on the day) on " + "%.1f" % min(99.0, _fnum(f["ratio"])) +
                   "x volume, " + _fmt_k(_fnum(f["recent_dollars"])) + " traded")
            if _publish(root, float(now), "spike", [sym], "after_hours" if phase == "post" else "pm_trigger", why,
                        "pm_trigger_1m"):
                out.bus_events += 1
    # A197: the hot picks of the fires (fire_picks), at most pm_max_picks_per_hour in any hour, read back from the
    # picks folder (a restart keeps the budget; the old OSA kept it in memory)
    pick_reqs = []
    pick_on = bool(picks) and _truthy(_get(cfg, "pm_pick"))
    pnow = lpicks.naive_of(now)
    if pick_on and v:
        used = lpicks.adds_since(lpicks.read_requests(root + "/picks"), "manual:pm_trigger", pnow, 3600)
        for sym, why in fire_picks(fires, cfg, used):
            try:
                pick_reqs.append(lpicks.hot_pick(sym, why, "pm_trigger", pnow))
            except Exception as x:
                out.picks_error = str(x)[:200]
    if phase == "post":
        _ah_watch(root, today, movers, closes, now)
    if (phase == "pre" and _truthy(_get(cfg, "pm_gap_plan")) and minute >= cal.parse_hhmm(_sor(cfg, "pm_gap_plan_at"))
            and not os.path.exists(_hot_dir(root) + "/gap_plan/" + today + ".json")):
        out.gap_plan = _gap_plan(root, today, now, cfg, snaps, bars, cat, flt)
        syms2, parts = [], []
        rank = 0
        for r in out.gap_plan["top"]:
            syms2.append(_sor(r, "symbol"))
            parts.append(_sor(r, "symbol") + " %.1f" % _fnum(r["score"]))
            rank += 1
            if not pick_on:
                continue
            # A197: every stock of the plan is a hot pick for the day (worker.h pm_apply, pm_pick), source
            # manual:gap_plan
            try:
                pick_reqs.append(lpicks.hot_pick(_sor(r, "symbol"), gap_plan_reason(rank, r), "gap_plan", pnow))
            except Exception as x:
                out.picks_error = str(x)[:200]
        l = "; ".join(parts)
        if bus and syms2 and _publish(root, float(now), "gap_plan", syms2, "gap_plan", "04:00 gap plan: " + l[:280],
                                      "pm_gap_plan"):
            out.bus_events += 1
    if pick_reqs:
        try:
            lpicks.append(root + "/picks", pick_reqs, pnow)
            out.picks += [q["ticker"] for q in pick_reqs]
        except Exception as x:
            out.picks_error = str(x)[:200]


def _boats_pass(out, root, now, cfg, m):
    e = cal.to_et(now)
    evening = e.date if e.minute >= 16 * 60 else _add_days(e.date, -1)
    eday = cal.iso(evening)
    out.phase = "overnight"
    # the old OSA's worker runs the overnight scan only from 20:00 to 04:00 ET: outside it, wait
    if 4 * 60 <= e.minute < 20 * 60:
        out.note = ("waiting: the overnight session is 20:00-04:00 ET (no boats scan before " +
                    cal.et_iso(cal.from_et(e.date, 20 * 60)) + ")")
        return
    # no session tonight (Friday 20:00 to Sunday 20:00, the night before a holiday): the overnight venue does not
    # trade, the snapshots job asks nothing, so old snapshots are expected; ok with a "skipped" note
    if not cal.overnight_open(now):
        out.note = ("skipped: no overnight session (" + cal.iso(cal.overnight_day(now)) +
                    " is not a trading day; the overnight venue trades 20:00-04:00 ET only before a trading day)")
        return
    # the session's first snapshots come a few minutes after 20:00: until then (at most BOATS_WAIT_SEC) the newest
    # is the last session's, or there is none
    start = cal.from_et(evening, 20 * 60)
    last_snap = m.newest_snapshot("boats", now)
    if 0 <= last_snap < start and now - start <= BOATS_WAIT_SEC:
        out.note = "waiting: no boats snapshots since the overnight session began (" + cal.et_iso(start) + ")"
        return
    cp = _newest(root, "closes_", eday, True)
    if not cp:
        out.error = "no regular closes saved yet (the after-hours passes write them)"
        return
    closes = _load(cp)
    if not isinstance(closes, dict):
        out.error = "closes file unreadable: " + cp
        return
    snaps, why = m.snapshots("boats", now)
    if snaps is None:
        out.error = why
        return
    out.scanned = len(snaps)
    min_move, min_dollars = _num(cfg, "pm_gap_min_move", 0.10), _num(cfg, "pm_boats_min_dollars", 25000)
    movers = {}
    for k in sorted(snaps):
        if k not in closes:
            continue
        sn = snaps[k]
        if sn.last <= 0 or now - sn.last_t > 12 * 3600:
            continue
        ref = _fnum(closes[k])
        chg = sn.last / ref - 1 if ref > 0 else 0.0
        dollars = sn.daily_v * (sn.daily_vw if sn.daily_vw > 0 else sn.last)
        if sn.daily_t < now - 12 * 3600:
            dollars = 0.0
        if chg < min_move or dollars < min_dollars:
            continue
        movers[k] = {"close": ref, "last": sn.last, "day": _round4(chg), "dollars": _cround(dollars)}
    out.movers = movers
    p = _watch_dir(root) + "/overnight_" + eday + ".json"
    doc = _load(p)
    if not isinstance(doc, dict):
        doc = {"evening": eday, "symbols": {}}
    for k, v in movers.items():
        r = doc["symbols"].get(k)
        if not isinstance(r, dict):
            r = {"first": iso_utc(now)}
            doc["symbols"][k] = r
        r["close"] = v["close"]
        r["last"] = v["last"]
        r["day"] = v["day"]
        r["max_day"] = max(_fnum(r.get("max_day")), _fnum(v["day"]))
        r["dollars"] = v["dollars"]
        r["seen"] = iso_utc(now)
    doc["updated"] = float(now)
    _write(p, py_dumps(doc))


def fire_reason(f, cfg):
    """the pick's reason: "1-min trigger: SYM +5% in 10 min (+5% on the day) on 11.8x volume, $25K traded"."""
    return ("1-min trigger: " + _sor(f, "symbol") + " " + _fmt_pct(_fnum(_get(f, "recent"))) + " in " +
            "%.0f" % _num(cfg, "pm_lookback_min", 10) + " min (" + _fmt_pct(_fnum(_get(f, "day"))) + " on the day) on " +
            "%.1f" % min(99.0, _fnum(_get(f, "ratio"))) + "x volume, " + _fmt_k(_fnum(_get(f, "recent_dollars"))) +
            " traded")


def fire_picks(fires, cfg, used_last_hour):
    """the fires of one pass that become picks, the most dollars in the lookback first: the first
    pm_max_fires_per_pass of that order (an after-hours fire is a watch only), while fewer than pm_max_picks_per_hour
    picks were made in the hour before (used_last_hour + the ones made here); [(symbol, reason)]"""
    out = []
    if not _truthy(_get(cfg, "pm_pick")) or not isinstance(fires, list):
        return out
    v = sorted(fires, key=lambda f: -_fnum(_get(f, "recent_dollars")))
    per_pass, per_hour = _num(cfg, "pm_max_fires_per_pass", 5), _num(cfg, "pm_max_picks_per_hour", 30)
    used = used_last_hour
    for i, f in enumerate(v):
        if _sor(f, "phase") == "post":
            continue   # the after-hours watch: no pick (it still counts in i, as the old OSA's loop)
        if not float(i) < per_pass or not float(used) < per_hour:
            continue
        used += 1
        out.append((_sor(f, "symbol"), fire_reason(f, cfg)))
    return out


def gap_plan_reason(rank, r):
    """the pick's reason: "gap plan #1 (score 6.2): AH +162%, overnight +152%, 04:00 +52%, $12.6M, float 3.7M, news:
    <80 of the title>"."""
    d = ("gap plan #" + str(rank) + " (score " + "%.1f" % _fnum(_get(r, "score")) + "): AH " +
         _fmt_pct(_fnum(_get(r, "after_hours"))) + ", overnight " + _fmt_pct(_fnum(_get(r, "overnight"))) + ", 04:00 " +
         _fmt_pct(_fnum(_get(r, "premarket"))) + ", " + _fmt_k(_fnum(_get(r, "dollars"))))
    if _truthy(_get(r, "float")):
        d += ", float " + "%.1f" % (_fnum(_get(r, "float")) / 1e6) + "M"
    t = _sor(_get(r, "catalyst"), "title")
    if t:
        d += ", news: " + t[:80]
    return d


def run_pass(root, now, cfg, kind, m, cat, flt, bus=True, picks=False):
    """One pass at now into root: kind "minute" (pre / post windows, the after-hours watch, the gap plan at
    pm_gap_plan_at) or "boats" (20:00-04:00). bus: also publish the fires and the plan on news/bus. picks (A197, cfg
    pm_pick): the best pm_max_fires_per_pass fires of a premarket pass (pm_max_picks_per_hour) and every stock of the
    gap plan become hot picks for the day in root/picks (manual:pm_trigger, manual:gap_plan, priority 3)."""
    out = PassResult(kind)
    try:
        if kind == "boats":
            _boats_pass(out, root, now, cfg, m)
        else:
            _minute_pass(out, root, now, cfg, m, cat, flt, bus, picks)
    except Exception as e:   # a pass reports, never raises
        out.error = str(e)[:300]
    return out


# ---------------------------------------------------------------- the runner detector
def runner_defaults():
    return {"min_gain_pct": 10.0, "min_score": 3, "low_float": 20e6, "max_candidates": 60, "hot_hours": 2.0}


def session_phase(now):
    """pre (< 09:30 ET) / regular / post (from the close)"""
    e = cal.to_et(now)
    return "pre" if e.minute < 9 * 60 + 30 else "post" if e.minute >= cal.close_minute(e.date) else "regular"


def _regular_minute(m, d):
    return 9 * 60 + 30 <= m < cal.close_minute(d)


def _upside(last, facts):
    h = _get(facts, "high52_pct")
    if h is None or last <= 0 or not (-1 < _fnum(h) <= 0):
        return None
    p = _get(facts, "price")
    if not _truthy(p):
        return None
    high_then = _fnum(p) / (1 + _fnum(h))
    if not high_then != 0:
        return None
    return _py_round((high_then / last - 1) * 100, 1)


def runner_score(bars, now, facts, news, halted, s):
    if not bars:
        return None
    today_d = cal.to_et(now).date
    today, tmin, before, bmin = [], [], [], []
    for b in bars:
        e = cal.to_et(b.t)
        if e.date == today_d:
            today.append(b)
            tmin.append(e.minute)
        elif e.date < today_d:
            before.append(b)
            bmin.append(e.minute)
    if not today:
        return None
    last_reg = None
    for b, m in zip(before, bmin):
        if _regular_minute(m, cal.to_et(b.t).date):
            last_reg = b
    prev_close = last_reg.c if last_reg else (before[-1].c if before else today[0].o)
    phase = session_phase(now)
    if phase == "post":
        lr = None
        for b, m in zip(today, tmin):
            if _regular_minute(m, today_d):
                lr = b
        if lr:
            prev_close = lr.c
    last = today[-1].c
    gain = (last / prev_close - 1) * 100 if prev_close > 0 else 0.0
    vol = [0.0 if math.isnan(b.v) else b.v for b in today]
    session_volume = 0.0
    for x in vol:
        session_volume += x
    pts = 0
    why = []
    rating = _sor(news, "rating")
    if rating == "explode":
        pts += 2
        why.append("explode news")
    elif rating == "up_lot":
        pts += 1
        why.append("up_lot news")
    l15 = 0.0
    for x in vol[len(vol) - min(15, len(vol)):]:
        l15 += x
    per15 = session_volume / max(1.0, len(vol) / 15.0)
    avg = _get(facts, "avg_volume")
    if (len(vol) >= 30 and l15 >= 2 * per15 and 2 * per15 > 0) or (_truthy(avg) and session_volume >= _fnum(avg)):
        pts += 1
        why.append("volume surge")
    if len(today) >= 31:
        n = len(today)
        recent = today[n - 1].c / today[n - 16].c - 1
        earlier = today[n - 16].c / today[n - 31].c - 1
        if recent > 0 and recent > earlier:
            pts += 1
            why.append("accelerating (%+.1f%% in 15 min)" % (recent * 100))
    flt = _get(facts, "float_shares")
    if _truthy(flt) and _fnum(flt) < _num(s, "low_float", 20e6):
        pts += 1
        why.append("low float %.1fM" % (_fnum(flt) / 1e6))
    if halted and last > prev_close:
        pts += 1
        why.append("up-halt")
    return {"Ticker": None, "Runner_Score": pts, "Runner_Reasons": "; ".join(why), "Gain_Pct": _py_round(gain, 2),
            "Last": _py_round(last, 4), "Prev_Close": _py_round(prev_close, 4), "Session_Volume": session_volume,
            "Volume": session_volume, "Gainer_Change": _py_round(gain / 100, 4), "Phase": phase,
            "Upside_Pct": _upside(last, facts),
            "runner": gain >= _num(s, "min_gain_pct", 10) and pts >= _num(s, "min_score", 3)}


class RunnerInputs:
    def __init__(self):
        self.hot = []     # (symbol, its newest explode / up_lot item)
        self.halts = []   # today's halted symbols


def runner_inputs(items_dir, now, s):
    rin = RunnerInputs()
    start = now - int(_num(s, "hot_hours", 2.0) * 3600)
    today = cal.to_et(now).date
    strong, halts = [], set()
    d = cal.to_et(start).date
    while not today < d:
        t = json_io.read_text(items_dir + "/" + cal.iso(d) + ".jsonl") or ""
        for line in t.split("\n"):
            i = from_line(line) if line else None
            if i is None or i.fetched > now:
                continue
            if i.kind == "halt" and d == today and i.time <= now:
                halts.update(i.symbols)
            if i.rating in ("explode", "up_lot") and start <= i.time <= now:
                strong.append(i)
        d = _add_days(d, 1)
    strong.sort(key=lambda i: i.time)
    hot, order = {}, []
    for i in reversed(strong):
        syms = [x for x in i.subjects if isinstance(x, str)] or list(i.symbols)
        for sym in reversed(syms):
            if sym not in hot:
                order.append(sym)
            hot[sym] = {"rating": i.rating, "title": i.title, "published": i.time_text or iso_utc(i.time)}
    rin.hot = [(s_, hot[s_]) for s_ in order]
    rin.halts = sorted(halts)
    return rin


def runner_spikes_sent(root, now):
    """the symbols whose runner spike is on the bus already for the ET day of `now` (A206)"""
    out = set()
    day = cal.to_et(int(now)).date
    t = json_io.read_text(root + "/news/bus/events.jsonl") or ""
    for line in t.split("\n"):
        if "runner_detector" not in line:
            continue   # most lines: no parse
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if not isinstance(e, dict) or _sor(e, "kind") != "spike" or _sor(e, "source") != "runner_detector":
            continue
        ts = e.get("ts")
        if not isinstance(ts, (int, float)) or isinstance(ts, bool) or cal.to_et(int(ts)).date != day:
            continue
        if isinstance(e.get("symbols"), list):
            out.update(x for x in e["symbols"] if isinstance(x, str))
    return out


def detect_runners(root, rin, facts, settings, m, now, bus=True):
    """one pass: writes root/news/hot/runners.json and returns it. bus: each runner also goes on the event bus once a
    day (A206, old_osa worker.h runners_to_bus): kind "spike", rating "runner", source "runner_detector"; the day's
    sent symbols are read back from news/bus/events.jsonl, since each pass is its own process"""
    s = runner_defaults()
    if isinstance(settings, dict):
        s.update(settings)
    tnow = int(now)
    t0 = _time.monotonic()
    hot = dict(rin.hot)
    allc = [h for h, _ in rin.hot] + list(rin.halts)
    cands, seen = [], set()
    for c in allc:
        if c not in seen:
            seen.add(c)
            cands.append(c)
    cands = cands[:int(_num(s, "max_candidates", 60))]
    halted = set(rin.halts)
    d = cal.to_et(tnow).date
    prev = _add_days(d, -1)
    while not cal.is_trading_day(prev):
        prev = _add_days(prev, -1)
    error = ""
    try:
        bars = m.bars(cands, cal.from_et(prev, 4 * 60), tnow)
    except Exception as e:
        bars = {}
        error = ("Exception: " + str(e))[:200]
    runners = []
    looked = 0
    for sym in cands:
        read = runner_score(bars.get(sym, []), tnow, _get(facts, sym), hot.get(sym), sym in halted, s)
        if read is None:
            continue
        looked += 1
        read["Ticker"] = sym
        if sym in hot:
            read["News_Hot_Rating"] = _sor(hot[sym], "rating")
            read["News_Hot_Title"] = _sor(hot[sym], "title")
            read["News_Hot_Time"] = _sor(hot[sym], "published")
        if read.pop("runner"):
            runners.append(read)
    runners.sort(key=lambda r: (-r["Runner_Score"], -_fnum(r["Gain_Pct"])))
    doc = {"time": float(now), "at": iso_utc(tnow), "phase": session_phase(tnow), "candidates": len(cands),
           "with_bars": looked, "runners": runners, "seconds": round(_time.monotonic() - t0, 2), "error": error}
    _write(_hot_dir(root) + "/runners.json", py_dumps_indent1(doc))
    if bus:   # A206: each runner on the bus once a day, highest score first (the order of the list)
        sent = runner_spikes_sent(root, tnow)
        for r in runners:
            sym = _sor(r, "Ticker")
            if not sym or sym in sent:
                continue
            sent.add(sym)
            _publish(root, now, "spike", [sym], "runner", sym + ": a runner (volume and price spike)", "runner_detector")
    return doc


# ---------------------------------------------------------------- the CLI
def hot_main(prod_root, opt, pos, out=None, err=None, jobs="", repo_dir=""):
    """`news hot minute|boats|runners --recorded DIR [--at EPOCH] [--out DIR]` (--live is refused: no job, no feed);
    `news hot list --live | --items DIR [--facts FILE] [--bars DIR] [--at EPOCH] [--out FILE]` (A155, hot_list.py). repo_dir: the
    repo's etc/news_hot.json when $OSA_PROD_DATA/etc/news_hot.json is missing (the news hot picks' settings)"""
    out = out or sys.stdout
    err = err or sys.stderr
    kind = pos[0] if pos else ""
    if kind == "list":   # A155: the hot list from osa_prod's store
        from osa.data.news import hot_list as HL
        try:
            at = int(float(opt["--at"])) if opt.get("--at") else int(_time.time())
        except ValueError:
            at = 0
        hs = HL.HotListSettings()   # the re-check of the reaction watches: etc/news_hot.json "recheck" (off as shipped)
        w, why = HL.load_wake_settings(prod_root, repo_dir, hs)
        if w is None:
            err.write("news hot list: " + why + "\n")
            return 2
        return HL.hot_list_main(prod_root, jobs, "--live" in opt, opt.get("--items", ""), opt.get("--facts", ""),
                                opt.get("--out", ""), at, w, out, err, hs, opt.get("--bars", ""))
    if kind not in ("minute", "boats", "runners"):
        err.write("usage: news hot minute|boats|runners [--recorded DIR | --live] [--at EPOCH] [--out DIR]\n"
                  "       news hot list --live | --items DIR [--facts FILE] [--bars DIR] [--at EPOCH] [--out FILE]\n")
        return 64
    live = "--live" in opt
    rec = opt.get("--recorded", "")
    if live == bool(rec):
        err.write("news hot: give --recorded DIR (recorded quotes) or --live\n")
        return 64
    if live:
        ok, why = osa_owns_feeds(prod_root)
        if not ok:
            err.write("news hot refused: " + why + "\n")
            return 2
        err.write("news hot is disabled: the job news_hot_" + kind + " is not enabled (this twin enables no job)\n")
        return 2
    m = FileMarket(rec + "/bars", rec + "/snapshots", rec + "/assets.json")
    items = rec + "/items"
    facts = load_facts(rec + "/facts.json")
    ov = _load(prod_root + "/news/hot_settings.json")
    settings = ov if isinstance(ov, dict) else {}
    root = opt.get("--out") or read_output_root(prod_root).root
    try:
        now = float(opt["--at"]) if opt.get("--at") else _time.time()
    except ValueError:
        now = 0.0
    tnow = int(now)
    if kind == "runners":
        doc = detect_runners(root, runner_inputs(items, tnow, settings), facts, settings, m, now)
        out.write(json_io.dumps({"at": _sor(doc, "at"), "candidates": doc["candidates"], "with_bars": doc["with_bars"],
                                 "runners": len(doc["runners"]), "error": _sor(doc, "error")}) + "\n")
        return 0
    cfg = defaults()
    cfg.update(settings)

    def flt(sym):
        f = _get(_get(facts, sym), "float_shares")
        return float(f) if isinstance(f, (int, float)) and not isinstance(f, bool) else 0.0

    # the hot picks (A197) only from a live pass: a replay writes none (the old OSA's shadow worker added none)
    r = run_pass(root, tnow, cfg, kind, m, lambda sym, since: store_catalyst(items, sym, since, tnow), flt, True, live)
    ans = {"kind": r.kind, "phase": r.phase, "scanned": r.scanned, "candidates": r.candidates, "movers": len(r.movers),
           "triggers": len(r.triggers), "gap_plan": r.gap_plan is not None, "bus_events": r.bus_events,
           "error": r.error, "note": r.note}
    if r.picks:
        ans["picks"] = r.picks
    if r.picks_error:
        ans["picks_error"] = r.picks_error
    # 12/24 04:00:15: the minute pass ran before the day's first snapshot (the newest was the evening's): in the first
    # FIRST_SNAPSHOT_GRACE_MIN minutes of the pre-market that is a wait, not a failure (a live pass only: this twin
    # refuses --live above, so a replay never takes this path)
    if r.error and live and kind == "minute" and before_first_input(tnow, max(0, m.newest_snapshot("sip", tnow)),
                                                                     FIRST_SNAPSHOT_GRACE_MIN):
        ans["waiting"] = "the day's first sip snapshot is not in yet (" + r.error + ")"
        ans["error"] = ""
        out.write(json_io.dumps(ans) + "\n")
        return 0
    out.write(json_io.dumps(ans) + "\n")
    return 0 if not r.error else 1
