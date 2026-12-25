# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""One TAM or FAM plan run: the full run (the stock pool scored, the top 10 plans issued and followed, every watch
list, the pages, the CSV files, the summary, the rows) and the follow run (the open plans moved on the hourly bars
since their last check, every page written again; the scores and the top 10 stay those of the last full run).

Inputs are files only (no market-data calls): the daily and hourly bars of a bars file
({"1d": {SYM: [[day, o, h, l, c, v]]}, "60m": {SYM: [[UTC s, o, h, l, c, v]]}}), the saved screener tables, the
earnings summary, the fundamentals cache and the hot list under the stock project's data root (read only), the watch
lists of the core's root. Outputs go under the output root, which must be inside the twin's data folder
($OSA_PUBLIC_DATA) or the temporary folder: every write goes through osa.core.json_io.

The CSV files are written by the one CSV writer (osa.core.pandas_csv) after this module's public scrub."""
import fcntl
import os
import re
import sys
import time

from osa.core import json_io
from osa.core import pandas_csv as pc
from osa.core.splits import before_split_scale, load_splits, split_price
from osa.data.hold_data import famreport
from osa.data.hold_data import htime as ht
from osa.data.hold_data.html import standalone_page, stylesheet_text
from osa.data.hold_data.models import FAM_PARAMS, TAM_PARAMS, DailyBars, DataError, HoldParams, make_model
from osa.data.hold_data.pages import (WatchList, css_file_name, public_banned, public_text, render_top,
                                       render_top_public, render_watchlist)
from osa.data.hold_data.plan import (HBar, Warning_, action, active, apply_warnings, average_cost, bars_since,
                                      book_text, close, cooling, fmt_time, load_book, new_plan, result, retire,
                                      split_due, split_plan, time_checks, track, weekly_stop, when)
from osa.data.hold_data.pyfmt import (clean_for_json, fixed, jget, num, py_dumps, py_loads, py_str, read_file, sv,
                                       truthy)

NAN = float("nan")


class RunConfig:
    FULL, FOLLOW, WATCHLISTS = "full", "follow", "watchlists"

    def __init__(self, **kw):
        self.model = ""          # tam | fam
        self.core = "main"       # main, or a dev core's name
        self.osa_root = ""       # the stock project's data root (read only): tables, earnings, fundamentals, hot list
        self.core_in = ""        # the core's root there (read only): watch lists, the previous books, rows, summary
        self.out_root = ""       # where this core's files are written
        self.bars_file = ""
        self.hot_file = ""       # "" = none
        self.params_file = ""    # "" = the built-in values
        self.seed_file = ""
        self.log_file = ""       # "" = stderr only
        self.now = 0
        self.mode = RunConfig.FULL
        self.watchlists = True
        self.only_user = ""
        self.extra = []          # extra tickers for the pool
        # A240 / A245: the period's frozen news hot up names (hot_freeze_file()); a full run whose file is for its own
        # freeze period takes its hot candidates from it; "" = the live hot list (tests, replays)
        self.hot_freeze_file = ""
        self.splits_file = ""    # A433: market/splits.json ("" = none: no split is applied)
        # 12/24: the stocks a full run could not analyze for missing data (not a too-short history), with how many full
        # runs in a row each was missing ($OSA_PUBLIC_DATA/var/hold/missing_<model>_<core>.json; "" = no streak
        # kept: tests, replays)
        self.miss_file = ""
        for k, v in kw.items():
            if not hasattr(self, k):
                raise TypeError("unknown run setting " + k)
            setattr(self, k, v)


class RunResult:
    def __init__(self):
        # 0 ok (A244: also when every stock not analyzed has too short a history; 12/24: or a few missing data, a
        # WARN), 2 an outage (judge_missing), 1 failed, 3 another run holds the lock, 64 usage
        self.rc = 0
        self.error = ""
        self.analyzed = 0
        self.failed = 0
        self.picks = []
        self.written = []        # relative to out_root
        self.late_hot = []       # A240: hot up names that joined after the freeze (not analyzed; next night)
        self.short_history = 0   # A244: of `failed`, those with too short a history (recent listings)
        self.missing = []        # 12/24: of `failed`, those missing data (named in the WARN / FAIL)
        self.miss_text = ""      # judge_missing's line


# 12/24 (229 of 230 analyzed, one stock with no daily bars: exit 2 every night). A few stocks missing among many is a
# WARN naming them (exit 0); it is still a FAIL (exit 2) when it looks like an outage: more than
# hold_miss_warn_max(analyzed) stocks missing in one run (max(2, 2% of those analyzed)), or one stock missing
# HOLD_MISS_FAIL_RUNS full runs in a row (2 full runs a night: about a day and a half)
HOLD_MISS_FAIL_RUNS = 3


def hold_miss_warn_max(analyzed):
    return max(2, analyzed // 50)


class MissVerdict:
    def __init__(self):
        self.rc = 0          # 0 none or a WARN, 2 a FAIL
        self.text = ""       # the WARN / FAIL line ("" none missing)
        self.streaks = {}    # each missing stock: full runs in a row (the next state)


def judge_missing(missing, analyzed, before):
    """the verdict on the stocks a run could not analyze for missing data (before: the streaks of the last full run)"""
    v = MissVerdict()
    if not missing:
        return v
    names, stuck = "", ""
    for t in missing:
        n = before.get(t, 0) + 1
        v.streaks[t] = n
        names += " " + t
        if n >= HOLD_MISS_FAIL_RUNS:
            stuck += " %s (%d runs)" % (t, n)
    most = hold_miss_warn_max(analyzed)
    if len(missing) > most:
        v.rc = 2
        v.text = ("%d stocks not analyzed for missing data (over %d of %d analyzed: an outage):%s: exit 2"
                  % (len(missing), most, analyzed, names))
    elif stuck:
        v.rc = 2
        v.text = "missing data %d full runs in a row:%s: exit 2" % (HOLD_MISS_FAIL_RUNS, stuck)
    else:
        v.text = ("%d of %d stocks not analyzed for missing data (a WARN; a FAIL after %d full runs in a row or over %d "
                  "in one run):%s" % (len(missing), analyzed + len(missing), HOLD_MISS_FAIL_RUNS, most, names))
    return v


# ---- the bars file
class BarsFile:
    def __init__(self):
        self.daily = {}    # SYM -> [[day number, o, h, l, c, v]]
        self.hourly = {}   # SYM -> [[UTC s, o, h, l, c, v]]

    def load(self, path):
        """"" or why"""
        text = read_file(path)
        if text is None:
            return "cannot read the bars file " + path
        try:
            doc = py_loads(text)
        except ValueError as e:
            return "the bars file " + path + " is not JSON: " + str(e)

        def f(x):
            return float(x) if isinstance(x, (int, float)) else NAN
        for iv in ("1d", "60m"):
            m = jget(doc, iv)
            if not isinstance(m, dict):
                continue
            dst = self.daily if iv == "1d" else self.hourly
            for sym, rs in m.items():
                rows = []
                for r in rs if isinstance(rs, list) else []:
                    if not isinstance(r, list) or len(r) < 6:
                        continue
                    if iv == "1d":
                        d = ht.parse_day(r[0]) if isinstance(r[0], str) else None
                        if d is None:
                            continue
                        t = float(d)
                    else:
                        if not isinstance(r[0], (int, float)):
                            continue
                        t = float(r[0])
                    rows.append([t, f(r[1]), f(r[2]), f(r[3]), f(r[4]), f(r[5])])
                if rows:
                    dst[sym] = rows
        return ""

    def adjust(self, splits):
        """A433: a split whose ex date has bars: when the bars of before it are still at the old scale, they are put at
        the new one. The symbols changed"""
        changed = []
        for s in splits:
            ex = ht.parse_day(s.ex_date) if s.ok() else None
            if ex is None:
                continue
            any_ = False
            for m in (self.daily, self.hourly):
                rows = m.get(s.symbol)
                if rows is None:
                    continue

                def day(r, m=m):
                    return int(r[0]) if m is self.daily else ht.et_day(int(r[0]) * ht.US)
                rows.sort(key=lambda r: r[0])
                last = first = None
                for r in rows:
                    if not (r[4] > 0) or not (r[1] > 0):
                        continue
                    if day(r) < ex:
                        last = r
                    elif first is None:
                        first = r
                if last is None or first is None or before_split_scale(first[1], last[4], s):
                    continue
                for r in rows:
                    if day(r) < ex:
                        for k in range(1, 5):
                            r[k] = split_price(r[k], s)
                        r[5] *= s.ratio()
                        any_ = True
            if any_:
                changed.append(s.symbol)
        return changed

    def trades_since(self, symbol, frm):
        """a daily or hourly bar of the symbol on or after the day (YYYY-MM-DD)"""
        d = ht.parse_day(frm)
        if d is None:
            return False
        if any(int(r[0]) >= d for r in self.daily.get(symbol, ())):
            return True
        return any(ht.et_day(int(r[0]) * ht.US) >= d for r in self.hourly.get(symbol, ()))


# ---- the run log
class Log:
    def __init__(self, path=""):
        self.path = ""
        if path and json_io.write_allowed(path):
            try:
                os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
                self.path = path
            except OSError:
                self.path = ""

    def out(self, lv, who, m):
        line = time.strftime("%Y-%m-%d %H:%M:%S") + " " + ("%-7s" % lv) + " [" + who + "] " + m + "\n"
        if self.path:
            try:
                with open(self.path, "a", encoding="utf-8", errors="surrogateescape") as fh:
                    fh.write(line)
            except OSError:
                pass
        if lv not in ("DEBUG", "INFO"):
            sys.stderr.write(line)


# ---- the news hot list: its items fresh within `hours` of now (none when hours is 0 or there is no file)
def hot_items(path, hours, now):
    res = []
    if not hours or not path:
        return res
    text = read_file(path)
    if text is None:
        return res
    try:
        doc = py_loads(text)
    except ValueError:
        return res
    items = jget(doc, "items")
    if not truthy(items) or not isinstance(items, list):
        return res
    now_s = now / 1e6
    for e in items:
        pub, fa = sv(e, "published"), sv(e, "fresh_at")
        ft = max(pub, fa)
        ts = ht.parse(ft)
        if ts is None or not ft:
            continue
        age = now_s - ts / 1e6
        if age > hours * 60 * 60 or (age < 0 and fa == ft):
            continue
        res.append(e)
    return res


def hot_up_names(items):
    """the up names of hot items (explode / up_lot), as the full run adds them to its pool"""
    out = []
    for e in items:
        r = sv(e, "rating_after") if truthy(jget(e, "rating_after")) else sv(e, "rating")
        if r in ("explode", "up_lot"):
            out.append(sv(e, "symbol"))
    return out


# ---- the bars of a run
class HoldData:
    def __init__(self, bars, now, log):
        self.bars, self.now, self.log = bars, now, log
        self.daily_ = {}
        self.hourly_ = {}

    def prefetch_daily(self, symbols):
        want = []
        for s in symbols:
            if s not in self.daily_ and s not in want:
                want.append(s)
        if not want:
            return
        n = 0
        for s in want:
            d = DailyBars()
            by = {}
            for r in self.bars.daily.get(s, []):
                if r[4] == r[4]:
                    by[int(r[0])] = r[1:6]
            for day in sorted(by):
                o, h, l, c, v = by[day]
                d.day.append(day)
                d.o.append(o)
                d.h.append(h)
                d.l.append(l)
                d.c.append(c)
                d.v.append(v)
            if d.size():
                n += 1
            self.daily_[s] = d
        self.log.out("INFO", "hold.data", "daily bars: %d of %d symbols" % (n, len(want)))

    def daily(self, symbol, days):
        """(closed daily bars, the latest price): a bar of today before 16:00 ET is still forming"""
        if symbol not in self.daily_:
            self.prefetch_daily([symbol])
        a = self.daily_[symbol]
        if not a.size():
            raise DataError("no daily bars")
        first = ht.et_day(self.now - days * ht.DAY_US)
        b = DailyBars()
        for i in range(a.size()):
            if a.day[i] >= first:
                b.day.append(a.day[i])
                b.o.append(a.o[i])
                b.h.append(a.h[i])
                b.l.append(a.l[i])
                b.c.append(a.c[i])
                b.v.append(a.v[i])
        if not b.size():
            raise DataError("no daily bars")
        price = b.c[-1]
        if ht.close_at(b.day[-1]) > self.now:
            for col in (b.day, b.o, b.h, b.l, b.c, b.v):
                col.pop()
        if not b.size():
            raise DataError("no closed daily bars")
        return b, price

    def hourly_since(self, symbol, since):
        """hourly bars that end after since, up to now"""
        if symbol not in self.hourly_:
            by = {}
            for r in self.bars.hourly.get(symbol, []):
                if r[4] == r[4]:
                    t = int(r[0]) * ht.US
                    by[t] = HBar(t, r[1], r[2], r[3], r[4], r[5])
            self.hourly_[symbol] = [by[t] for t in sorted(by)]
        return [b for b in self.hourly_[symbol] if ht.bar_end(b.t) > since and b.t <= self.now]


# ---- profiles: users and their watch lists
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$", re.ASCII)
_TICKER = re.compile(r"^[A-Z0-9][A-Z0-9.\-=^]{0,19}$", re.ASCII)
_HDR = re.compile(r"^#\s*(NAME|PROC)\s*:\s*(.*)$", re.IGNORECASE | re.ASCII)
_WS = re.compile(r"[ \t\n\v\f\r]+")


def _name_ok(n):
    return _NAME.match(n) is not None and "\n" not in n


def _upper(s):
    return "".join(chr(ord(c) - 32) if "a" <= c <= "z" else c for c in s)


def _lower(s):
    return "".join(chr(ord(c) + 32) if "A" <= c <= "Z" else c for c in s)


def normalize_ticker(t):
    s = _upper(t.strip(" \t\r\n\f\v"))
    return s if (_TICKER.match(s) and "\n" not in s) else None


def users(root):
    d = os.environ.get("OSAdefault_profile", "")
    default = d if d else "openstock"
    names = [default if _name_ok(default) else "openstock"]
    text = read_file(os.path.join(root, "etc", "profiles.dat"))
    if text is not None:
        for line in text.split("\n"):
            w = line.split("#", 1)[0].strip(" \t\r")
            if w:
                names.append(w)
    pdir = os.path.join(root, "profiles")
    if os.path.isdir(pdir):
        names += sorted(x for x in os.listdir(pdir) if os.path.isdir(os.path.join(pdir, x)))
    out = []
    for n in names:
        if _name_ok(n) and n not in out:
            out.append(n)
    return out


def read_watchlist(path, user, stem):
    """the list, or None when its "# PROC: no" header turns it off"""
    name = os.path.splitext(os.path.basename(path))[0].replace("_", " ")
    wl = WatchList(user, stem, name)
    text = (read_file(path) or "").replace("\r", "")
    for line in text.split("\n"):
        tx = line.strip(" \t\f\v")
        if tx.startswith("#"):
            m = _HDR.match(tx)
            if m and "\n" not in tx:
                k = _upper(m.group(1))
                v = m.group(2).strip(" \t")
                if k == "NAME" and v:
                    wl.name = v
                elif k == "PROC" and v and _upper(v).startswith("NO"):
                    return None
            continue
        body = tx.split("#", 1)[0].replace(",", " ")
        for w in _WS.split(body):
            if not w:
                continue
            t = normalize_ticker(w)
            if t is None:
                wl.bad.append(w)
                continue
            if t not in wl.products:
                wl.products.append(t)
    return wl


def watchlists(root, only_user, log):
    out = []
    for user in users(root):
        if only_user and user != only_user:
            continue
        folder = os.path.join(root, "profiles", user, "watchlists")
        if not os.path.isdir(folder):
            continue
        files = []
        for dp, _dirs, fns in os.walk(folder):
            for fn in fns:
                p = os.path.join(dp, fn)
                if os.path.splitext(fn)[1] == ".txt" and os.path.isfile(p):
                    files.append(p)
        files.sort(key=lambda p: os.path.relpath(p, folder).split(os.sep))
        seen = set()
        for p in files:
            rel = os.path.relpath(p, folder)
            parts = rel.split(os.sep)
            if any(_lower(x) == "archive" for x in parts[:-1]):
                continue
            stem = os.path.splitext(os.path.basename(p))[0]
            if stem in seen and len(parts) > 1:
                stem = parts[-2] + "_" + stem
            if not _name_ok(stem) or stem in seen:
                log.out("WARNING", "hold.profiles",
                        "skipping watch list " + rel + ": use letters, digits, _ . - in a unique file name")
                continue
            seen.add(stem)
            wl = read_watchlist(p, user, stem)
            if wl is None:
                continue
            if wl.bad:
                log.out("WARNING", "hold.profiles", "watch list " + rel + ": ignored " + ", ".join(wl.bad))
            if wl.products:
                out.append(wl)
    return out


# ---- the CSV frames: the records, columns in first-seen order
class Frame:
    def __init__(self, cols, rows):
        self.cols, self.rows = cols, rows


def frame_of(records):
    cols = []
    for r in records:
        for k in r:
            if k not in cols:
                cols.append(k)
    return Frame(cols, records)


def to_csv(f):
    """the frame's CSV text by the one writer (a missing cell is empty)"""
    if not f.cols:
        return "\n"
    return pc.to_csv(pc.make_table(f.rows, f.cols))


def public_frame(f):
    """no column with a banned word, no banned "; " part of a text cell"""
    cols = [c for c in f.cols if not public_banned(c)]
    rows = []
    for r in f.rows:
        rows.append({c: (pc.public_cell(r[c]) if isinstance(r[c], str) else r[c]) for c in cols if c in r})
    return Frame(cols, rows)


def levels_frame(items):
    out = []
    for row, plan in items:
        if row is None and plan is None:
            continue
        r = row if row is not None else {}
        p = plan if plan is not None else {}
        rec = {"Ticker": r["Product"] if row is not None else p["product"],
               "Name": r["Name"] if truthy(jget(r, "Name")) else p["name"] if truthy(jget(p, "name")) else "",
               "Score": jget(r, "Score"), "Rating": jget(r, "Rating")}
        price = jget(r, "Price") if row is not None else jget(jget(p, "meta"), "last_price")
        rec["Price"] = price
        if plan is not None:
            st, todo = action(p, num(price))
            rec["Status"] = st
            rec["Action"] = todo
            for k, src in (("Issued", "issued"), ("Entry_Low", "entry_low"), ("Entry_High", "entry_high"),
                           ("Entry_By", "entry_by"), ("Entry_Weight", "entry_weight"), ("Entered", "entered")):
                rec[k] = p.get(src)
            rec["Average_Cost"] = average_cost(p)
            rec["Held"] = p.get("held")
            rec["Stop"] = p.get("current_stop")
            rec["Stop_Rule"] = p.get("stop_rule")
            rec["Time_Stop"] = p.get("time_stop")
            rec["Max_Hold"] = p.get("max_hold")
            rec["Result_Pct"] = result(p, num(price)) if active(p) else p.get("result_pct")
            for i, add in enumerate(p["adds"], 1):
                k = "Add_%d" % i
                rec[k] = add.get("price")
                rec[k + "_Weight"] = add.get("weight")
                rec[k + "_Filled"] = add.get("filled")
            for i, t in enumerate(p["targets"], 1):
                k = "Sell_%d" % i
                rec[k] = t.get("price")
                rec[k + "_Part"] = t.get("part")
                rec[k + "_ETA"] = t.get("eta")
                rec[k + "_Hit"] = t.get("hit")
            rec["Warnings"] = " | ".join(sv(x, "level") + " since " + sv(x, "since")[:16] + ": " + sv(x, "text")
                                         for x in p["warnings"].values())
        out.append(rec)
    return frame_of(out)


_STAMP = re.compile(r"_(\d{8}_\d{6})\.(csv|png|html)$", re.ASCII)


# ---- the run
class Runner:
    def __init__(self, cfg, model, bars, log):
        self.cfg, self.m, self.log = cfg, model, log
        self.now = cfg.now
        self.out = cfg.out_root
        self.in_ = cfg.core_in
        self.dir = os.path.join(self.out, "screeners", model.key)
        self.reports = os.path.join(self.dir, "reports")
        self.archive = os.path.join(self.reports, "archive")
        self.data = HoldData(bars, self.now, log)
        self.ctx = {}
        self.rows = {}           # ticker -> row, in the order first analyzed
        self.failed = []         # [(ticker, why)]
        self.picks = []
        self.daily_of = {}
        self.snaps = {}
        self.hot = None
        self.users_ = {}         # user -> [list records], in first-written order
        self.stamp = ht.strf(self.now, "%Y%m%d_%H%M%S")
        self.generated = ht.strf(self.now, "%Y-%m-%d %H:%M:%S")
        self.source = ""
        self.follow_mode = False
        self.written = []
        self.late_hot = []           # A240
        self.splits = []             # A433: those whose ex date has come
        self.short_history = set()   # A244: failed for too short a daily history (recent listings)

    # ---- writing: atomic, under the output root; a public file gets the public text check (logged)
    def _rel(self, path):
        return os.path.relpath(path, self.out)

    def _public(self, path):
        return not any(x in ("archive", "proc", "var") for x in self._rel(path).split(os.sep))

    def write(self, path, text):
        rel = self._rel(path)
        ext = os.path.splitext(path)[1]
        if self._public(path) and ext in (".html", ".json", ".csv"):
            text, warn = public_text(text, rel)
            if warn:
                self.log.out("WARNING", "hold.storage", warn)
        ok, why = json_io.atomic_write(path, text)
        if not ok:
            raise OSError("cannot write " + rel + ": " + why)
        self.written.append(rel)

    def twin(self, path):
        """<root>/var/internal/<path under root>"""
        return os.path.join(self.out, "var", "internal", self._rel(path))

    def write_csv(self, f, path):
        if self._public(path):
            self.write(self.twin(path), to_csv(f))
            self.write(path, to_csv(public_frame(f)))
            return
        self.write(path, to_csv(f))

    def state_file(self, rel):
        """a file of the core: the output root's when it has one, else the input core's"""
        p = os.path.join(self.out, rel)
        return p if os.path.exists(p) else os.path.join(self.in_, rel)

    @staticmethod
    def load_json(p):
        text = read_file(p)
        if text is None:
            return {}
        try:
            return py_loads(text)
        except ValueError:
            return {}

    def load_book_of(self, rel):
        """A436: a damaged book stops the run (the job fails and alerts, the hold cores keep their positions)"""
        b, why = load_book(self.state_file(rel))
        if why:
            self.log.out("ERROR", "hold.plans", why + ": nothing is written; restore it from a copy, or remove it to "
                         "start empty")
            raise RuntimeError(why)
        return b

    def failed_has(self, t):
        return any(f[0] == t for f in self.failed)

    def row_of(self, t):
        return self.rows.get(t)

    def analyze(self, t, with_snap):
        if t in self.rows:
            return self.rows[t]
        if self.failed_has(t):
            return None
        try:
            bars, price = self.data.daily(t, self.m.history_days)
            if bars.size() < self.m.min_bars:
                if bars.size() > 0:
                    self.short_history.add(t)   # A244: a recent listing, not missing data
                raise DataError("only %d daily bars, need at least %d" % (bars.size(), self.m.min_bars))
            snap = self.snaps[t] if (with_snap and t in self.snaps) else {}
            row = self.m.analyze(t, bars, price, snap, self.ctx)
            self.daily_of[t] = bars
            self.rows[t] = row
            self.log.out("INFO", "hold.run", "%s: %s score %.0f, %s" % (t, self.m.product, row["Score"], sv(row, "Rating")))
            return row
        except DataError as e:
            self.failed.append((t, str(e)))
            self.log.out("WARNING", "hold.run", t + ": skipped - " + str(e))
        except Exception as e:  # noqa: BLE001  (one stock must not stop the run)
            self.failed.append((t, "Exception: " + str(e)))
            self.log.out("ERROR", "hold.run", t + ": failed (" + str(e) + ")")
        return None

    def analyze_all(self, tickers_in, with_snap):
        tickers = []
        for t in tickers_in:
            if t not in tickers and t not in self.rows:
                tickers.append(t)
        if not tickers:
            return
        self.data.prefetch_daily(tickers)
        self.m.prepare(tickers)
        for t in tickers:
            self.analyze(t, with_snap)

    # ---- the hot list: down_lot / dumped events after a plan was issued (event risk warnings)
    def read_hot(self):
        return hot_items(self.cfg.hot_file, self.m.news_hot_hours, self.now)

    def event_warnings(self, plan, price):
        res = []
        if self.hot is None:
            self.hot = self.read_hot()
        for e in self.hot:
            rating = sv(e, "rating_after") if truthy(jget(e, "rating_after")) else sv(e, "rating")
            if sv(e, "symbol") != sv(plan, "product") or rating not in ("down_lot", "dumped"):
                continue
            published = ht.parse(sv(e, "published"))
            if published is None or published <= when(plan["issued"]):
                continue
            res.append(Warning_("event_" + sv(e, "id")[:8], "SELL" if rating == "dumped" else "TRIM",
                                "Event risk: sell now" if rating == "dumped" else "Event risk: take some off",
                                published, price))
        return res

    def follow(self, plan):
        """brings one active plan up to now"""
        t = sv(plan, "product")
        row = self.analyze(t, False)
        price = num(jget(row, "Price")) if row is not None else None
        bars = self.data.hourly_since(t, bars_since(plan))
        if bars:
            price = bars[-1].c
        if not isinstance(plan.get("meta"), dict):
            plan["meta"] = {}
        meta = plan["meta"]
        if price is None:
            if "no_data_since" not in meta:
                meta["no_data_since"] = ht.iso(self.now)
            if ht.trading_days_between(when(meta["no_data_since"]), self.now) >= 10:
                close(plan, "No price data since " + fmt_time(meta["no_data_since"]) +
                      " (delisted, halted or renamed?): closed at the last known price",
                      num(jget(meta, "last_price")), self.now, "CLOSED")
            else:
                self.log.out("WARNING", "hold.run",
                             t + ": no price this run, the " + _upper(self.m.key) + " plan is left as it is")
            return
        meta.pop("no_data_since", None)
        # A433: a split since the plan was issued puts its prices at the new scale, once the stock's prices are
        for sp in self.splits:
            if sp.symbol != t or not split_due(plan, sp):
                continue
            known = num(jget(meta, "last_price"))
            if known is None:
                known = num(jget(plan, "issued_price"))
            if not self.data.bars.trades_since(t, sp.ex_date) and (known is None or
                                                                   before_split_scale(price, known, sp)):
                continue
            split_plan(plan, sp, self.now)
            self.log.out("INFO", "hold.run", t + ": the plan's prices adjusted for the split of " + sp.ex_date)
        meta["last_price"] = price
        warnings = None
        if not (self.follow_mode or row is None or "_last" not in row):
            warnings = self.m.warnings(row, plan, self.ctx)
        weekly = None
        if row is not None and self.m.weekly_stop and t in self.daily_of:
            weekly = self.m.weekly(self.daily_of[t])
        track(plan, bars, self.now)
        if weekly is not None:
            weekly_stop(plan, weekly)
        events = self.event_warnings(plan, price)
        if warnings is None and events:
            warnings = [Warning_(k, sv(v, "level"), sv(v, "text"), ht.parse(sv(v, "since")), None)
                        for k, v in plan["warnings"].items()
                        if not (k.startswith("news_") or k.startswith("event_"))]
        if warnings is not None:
            apply_warnings(plan, warnings + events, self.now, price)
        time_checks(plan, self.now, price)
        if active(plan):
            plan["checked"] = ht.iso(self.now)

    def eligible(self, row):
        return row is not None and self.m.rates_plan(row)

    def issue(self, book, row):
        t = sv(row, "Product")
        if cooling(book, t, self.now):
            return None
        for sp in self.splits:   # A433: on the ex date before the first trade nothing says which scale the price is at
            if sp.symbol == t and sp.ex_date == ht.strf(self.now, "%Y-%m-%d") and not self.data.bars.trades_since(
                    t, sp.ex_date):
                self.log.out("INFO", "hold.run", t + ": no plan before the first trade after its split of " + sp.ex_date)
                return None
        lv = self.m.levels(row)
        if not lv.ok:
            return None
        price = float(row["Price"])
        plan = new_plan(self.m.key, t, self.now, price, row, lv)
        apply_warnings(plan, self.m.warnings(row, plan, self.ctx), self.now, price)
        if not active(plan):
            self.log.out("INFO", "hold.run", t + ": no plan, " + sv(plan, "close_reason"))
            return None
        book["active"][t] = plan
        self.log.out("INFO", "hold.run", t + ": new " + self.m.key + " plan, entry " + fixed(float(plan["entry_low"]), 2) +
                     "-" + fixed(float(plan["entry_high"]), 2) + " by " + sv(plan, "entry_by")[:16])
        return plan

    def run_book(self, book, tickers, keep_waiting, do_issue):
        """follows the book's plans and issues plans for tickers (in order); keep_waiting False cancels a waiting
        plan whose stock is not in tickers"""
        tset = set(tickers)
        for k in list(book["active"].keys()):
            plan = book["active"][k]
            self.follow(plan)
            if self.follow_mode:
                continue
            if sv(plan, "status") == "WAITING" and not keep_waiting and sv(plan, "product") not in tset:
                close(plan, "Cancelled: no longer in the top 10 before the entry", None, self.now, "CANCELLED")
            elif sv(plan, "status") == "WAITING" and not self.eligible(self.row_of(sv(plan, "product"))):
                close(plan, "Cancelled: the model no longer rates it a buy", None, self.now, "CANCELLED")
        retire(book, self.now)
        if not do_issue:
            return
        for t in tickers:
            row = self.row_of(t)
            if t not in book["active"] and self.eligible(row):
                self.issue(book, row)

    def links_from(self, folder):
        """links to a stock's detailed reports when their pages exist (the technical report, the company report)"""
        o, i = self.out, self.in_
        return lambda ticker: report_links(o, i, folder, ticker)

    def vendor_free_copy(self, render):
        """A224: the web host's copy of a page with vendor table columns (FAM: market cap, forward P/E): rendered again
        with those columns and the card's "cap" fact left out. "" when the model has no vendor column (TAM)"""
        m = self.m
        if not m.vendor_columns:
            return ""
        all_ = m.table_columns
        m.table_columns = [c for c in all_ if c.key not in m.vendor_columns]
        m.vendor_free = True
        try:
            return render()
        finally:
            m.table_columns = all_
            m.vendor_free = False

    def report_rel(self, user):
        return os.path.join("profiles", user, "reports", self.m.key)

    def report_dir(self, user):
        return os.path.join(self.out, self.report_rel(user))

    def write_watchlist(self, wl, book):
        m = self.m
        folder = self.report_dir(wl.user)
        fl = {}
        for t, why in self.failed:
            fl.setdefault(t, why)
        html = render_watchlist(m, wl, self.rows, book, fl, self.generated, self.ctx, self.links_from(folder))
        self.write(os.path.join(folder, wl.stem + ".inc.html"), html)
        # A224: <stem>_derived.inc.html, sent to the web host as <stem>.inc.html
        derived = self.vendor_free_copy(lambda: render_watchlist(m, wl, self.rows, book, fl, self.generated, self.ctx,
                                                                 self.links_from(folder)))
        if derived:
            self.write(os.path.join(folder, wl.stem + "_derived.inc.html"), derived)
        self.write(os.path.join(folder, wl.stem + ".html"),
                   standalone_page(wl.name + " " + m.title, html,
                                   "../../../../screeners/" + m.key + "/css/" + css_file_name(), m.description, m.product))
        items = [(self.row_of(t), book["active"].get(t)) for t in wl.products]
        self.write_csv(levels_frame(items), os.path.join(folder, wl.stem + ".csv"))
        buys = sum(1 for t in wl.products if self.row_of(t) is not None and m.rates_plan(self.row_of(t)))
        self.users_.setdefault(wl.user, []).append(
            {"stem": wl.stem, "name": wl.name, "tickers": list(wl.products), "generated": self.generated,
             "plans": len(book["active"]), "buys": buys})

    def write_users(self):
        for u, lists in self.users_.items():
            self.write(os.path.join(self.report_dir(u), "watchlists.json"),
                       py_dumps({"user": u, "model": self.m.key, "generated": self.generated, "lists": lists}, 1))

    def rows_rel(self):
        return os.path.join("var", "internal", "screeners", self.m.key, "reports", self.m.key + "_rows.json")

    def summary_rel(self):
        return os.path.join("screeners", self.m.key, "reports", self.m.key + "_summary.json")

    def book_rel(self):
        return os.path.join("screeners", self.m.key, "reports", self.m.key + "_plans.json")

    @staticmethod
    def _by_score(r):
        return (-float(r["Score"]), py_str(r["Product"]))

    def write_top(self, book, pool):
        m = self.m
        pool_keys = []
        for t in pool:
            if t in self.rows and t not in pool_keys:
                pool_keys.append(t)
        active_ = book["active"]
        pk = [(self.row_of(t), active_.get(t)) for t in self.picks]
        pickset = set(self.picks)
        still = [(self.row_of(k), v) for k, v in active_.items() if k not in pickset]
        poolset = set(pool)
        fl = [f for f in self.failed if f[0] in poolset]
        pool_rows = [self.rows[t] for t in pool_keys]
        sorted_rows = sorted(pool_rows, key=self._by_score)
        html = render_top(m, pk, still, book["closed"], sorted_rows, len(pool_rows), fl, self.generated, self.ctx,
                          self.links_from(self.reports))
        css = css_file_name()
        self.write(os.path.join(self.reports, m.key + "_top10.inc.html"), html)
        # A224: fam_top10_derived.inc.html, sent to the web host as fam_top10.inc.html
        derived = self.vendor_free_copy(lambda: render_top(m, pk, still, book["closed"], sorted_rows, len(pool_rows), fl,
                                                           self.generated, self.ctx, self.links_from(self.reports)))
        if derived:
            self.write(os.path.join(self.reports, m.key + "_top10_derived.inc.html"), derived)
        self.write(os.path.join(self.reports, m.key + "_top10_public.inc.html"),
                   render_top_public(m, pk, still, book["closed"], self.generated, pool_rows, len(pool_rows)))
        self.write(os.path.join(self.reports, m.key + "_top10.html"),
                   standalone_page(m.title, html, "../css/" + css, m.description, m.product))
        self.write(os.path.join(self.archive, m.key + "_top10_" + self.stamp + ".html"),
                   standalone_page(m.title + " " + self.generated[:16], html, "../../css/" + css, m.description, m.product))
        top = levels_frame(pk + still)
        self.write_csv(top, os.path.join(self.reports, m.key + "_top10.csv"))
        self.write_csv(top, os.path.join(self.archive, m.key + "_top10_" + self.stamp + ".csv"))
        if not self.follow_mode:
            recs = [{("Ticker" if k == "Product" else k): v for k, v in r.items() if not k.startswith("_")}
                    for r in sorted_rows]
            cand = frame_of(recs)
            self.write_csv(cand, os.path.join(self.reports, m.key + "_candidates.csv"))
            # A224: <m>_candidates_public.csv, sent as <m>_candidates.csv: without the vendor's values as received
            if m.vendor_columns:
                pubrecs = [{k: v for k, v in x.items() if k != "Target_Mean" and k not in m.vendor_columns}
                           for x in recs]
                self.write_csv(frame_of(pubrecs), os.path.join(self.reports, m.key + "_candidates_public.csv"))
            self.write_csv(cand, os.path.join(self.archive, m.key + "_candidates_" + self.stamp + ".csv"))
        summary = {"model": m.key, "generated": self.generated, "kind": "follow" if self.follow_mode else "full",
                   "analyzed": len(pool_rows), "failed": len(fl),
                   "universe": self.source if self.source else (self.ctx["pool_source"]
                                                                if truthy(jget(self.ctx, "pool_source")) else ""),
                   "top10": list(self.picks), "active_plans": len(active_),
                   "open_positions": sum(1 for v in active_.values() if sv(v, "status") == "OPEN"),
                   "closed_plans": len(book["closed"]), "pool": list(pool)}
        if self.follow_mode:
            old = self.load_json(self.state_file(self.summary_rel()))
            summary["full_run"] = old["full_run"] if truthy(jget(old, "full_run")) else jget(old, "generated")
        else:
            summary["full_run"] = self.generated
        self.write(os.path.join(self.out, self.summary_rel()), py_dumps(clean_for_json(summary), 1))

    def prepare(self):
        self.write(os.path.join(self.dir, "css", css_file_name()), stylesheet_text())
        self.ctx = self.m.context(self.data.daily)
        cands = self.m.universe(self.ctx)
        self.hot = self.read_hot()
        self.source = sv(self.ctx, "pool_source")
        for t, snap in cands:
            self.snaps.setdefault(t, {}).update(snap)
        return cands

    def fam_reports(self, tickers, book):
        """FAM: the company reports and the fundamentals summary, from the fundamentals cache at any age, before the
        pages so they link to them"""
        if self.m.key != "fam":
            return
        # A218: and the TAM cards' companies (the TAM top page links each card's company report)
        tickers = list(tickers)
        for t in card_symbols(self.out, self.in_, "tam"):
            if t not in tickers:
                tickers.append(t)
        funds = {}
        for t in tickers:
            if t in funds:
                continue
            text = read_file(self.cfg.osa_root + "/var/osa_fam/fundamentals/" + t.replace("^", "IDX_") + ".json")
            if text is None:
                continue
            try:
                funds[t] = py_loads(text)
            except ValueError:
                pass
        pub = set(self.picks) | set(book["active"].keys())
        try:
            n = famreport.after_run(self.out, tickers, funds, pub, self.stamp, self.generated, 10, self.write,
                                    lambda w: self.log.out("WARNING", "hold.famreport", w))
            self.log.out("INFO", "hold.famreport", "company reports: %d written" % n)
        except Exception as e:  # noqa: BLE001  (the reports must not stop the plans)
            self.log.out("WARNING", "hold.famreport", "company reports not written: " + str(e))

    def run_watchlists(self, before_write=None):
        books = []
        for wl in watchlists(self.in_, self.cfg.only_user, self.log):
            rel = os.path.join(self.report_rel(wl.user), wl.stem + "_plans.json")
            books.append((wl, rel, self.load_book_of(rel)))
        tickers = []
        for wl, _rel, b in books:
            tickers += wl.products
            tickers += list(b["active"].keys())
        self.analyze_all(tickers, True)
        if before_write is not None:
            before_write(tickers)
        for wl, rel, b in books:
            self.run_book(b, wl.products, True, True)
            self.write(os.path.join(self.out, rel), book_text(b))
            self.write_watchlist(wl, b)
            self.log.out("INFO", "hold.run", "watch list %s/%s: %d stocks, %d active plans" %
                         (wl.user, wl.stem, len(wl.products), len(b["active"])))
        self.write_users()

    def save_rows(self, merge):
        saved = self.load_json(self.state_file(self.rows_rel())) if merge else {}
        if not isinstance(saved, dict):
            saved = {}
        saved.pop("_ctx", None)
        for t, r in self.rows.items():
            saved[t] = {k: v for k, v in r.items() if k not in ("_daily", "_news")}
        saved["_ctx"] = {k: v for k, v in self.ctx.items() if not k.startswith("_")}
        self.write(os.path.join(self.out, self.rows_rel()), py_dumps(clean_for_json(saved)))

    def prune_runs(self, d, keep):
        """the files of the newest `keep` run stamps stay; older ones move to <d>/history"""
        if keep <= 0 or not os.path.isdir(d):
            return
        by = {}
        for n in os.listdir(d):
            p = os.path.join(d, n)
            mm = _STAMP.search(n)
            if mm and os.path.isfile(p):
                by.setdefault(mm.group(1), []).append(p)
        if len(by) <= keep:
            return
        hist = os.path.join(d, "history")
        if not json_io.write_allowed(hist):
            return
        os.makedirs(hist, exist_ok=True)
        for stamp in sorted(by)[:len(by) - keep]:
            for p in by[stamp]:
                try:
                    os.replace(p, os.path.join(hist, os.path.basename(p)))
                except OSError:
                    self.log.out("WARNING", "hold.storage", "could not archive " + os.path.basename(p))

    def full_run(self):
        m = self.m
        cands = self.prepare()
        book = self.load_book_of(self.book_rel())
        hot_up = hot_up_names(self.hot)
        # A240: the day's frozen hot up names, as the nightly data jobs fetched them; a name that joined the hot list
        # after the freeze is left for the next night, never failed. A245: TAM too, by its freeze period
        if self.cfg.hot_freeze_file:
            period = freeze_period(self.cfg.model, self.now)
            fz = read_hot_freeze(self.cfg.hot_freeze_file) if period else None
            if fz is not None and fz.period() == period:
                frozen = fz.names()
                fset = set(frozen)
                in_pool = set(c[0] for c in cands) | set(self.cfg.extra)
                for x in hot_up:
                    if x not in fset and x not in in_pool and x not in self.late_hot:
                        self.late_hot.append(x)
                self.log.out("INFO", "hold.run", "news hot list frozen at " + fz.frozen_at + ": %d name(s)" % len(frozen) +
                             ("" if not fz.carried else " (%d carried from the last night)" % len(fz.carried)) +
                             ("" if not self.late_hot else "; joined later, analyzed next night: " +
                              " ".join(self.late_hot)))
                hot_up = frozen
            else:
                self.log.out("INFO", "hold.run", "no news hot list freeze for " + (period if period else "this hour") +
                             ": the live hot list")
        if hot_up:
            u = []
            for x in hot_up:
                if x not in u:
                    u.append(x)
            self.log.out("INFO", "hold.run", "hot list: %d candidate(s): %s" % (len(hot_up), " ".join(u)))
        pool = []
        for x in [c[0] for c in cands] + list(self.cfg.extra) + hot_up:
            if x not in pool:
                pool.append(x)
        self.log.out("INFO", "hold.run", "%s run %s: %d candidates (%s), %d active plans" %
                     (m.product, self.stamp, len(cands), self.source if self.source else "no pool", len(book["active"])))
        self.analyze_all(pool + list(book["active"].keys()), True)
        ranked = [self.rows[t] for t in pool
                  if self.row_of(t) is not None and self.eligible(self.rows[t]) and not cooling(book, t, self.now)]
        ranked.sort(key=self._by_score)
        self.picks = [py_str(r["Product"]) for r in ranked[:m.top]]
        self.run_book(book, self.picks, False, True)
        self.picks = [t for t in self.picks if t in book["active"]]
        for r in ranked[m.top:]:
            if len(self.picks) >= m.top:
                break
            t = py_str(r["Product"])
            if t not in book["active"]:
                self.issue(book, r)
            if t in book["active"]:
                self.picks.append(t)
        self.write(os.path.join(self.out, self.book_rel()), book_text(book))
        shown = list(self.picks)
        for k in book["active"]:
            if k not in shown:
                shown.append(k)
        if self.cfg.watchlists:
            self.run_watchlists(lambda wl: self.fam_reports(shown + wl, book))
        else:
            self.fam_reports(shown, book)
        self.write_top(book, pool)
        self.save_rows(False)
        self.prune_runs(self.archive, m.keep_runs)

    def watchlists_only(self):
        self.prepare()
        self.run_watchlists()
        self.save_rows(True)

    def follow_run(self):
        self.follow_mode = True
        m = self.m
        self.write(os.path.join(self.dir, "css", css_file_name()), stylesheet_text())
        saved = self.load_json(self.state_file(self.rows_rel()))
        summary = self.load_json(self.state_file(self.summary_rel()))
        self.ctx = saved["_ctx"] if truthy(jget(saved, "_ctx")) else {}
        if isinstance(saved, dict):
            saved.pop("_ctx", None)
        book = self.load_book_of(self.book_rel())
        wl_books = []
        if self.cfg.watchlists:
            for wl in watchlists(self.in_, self.cfg.only_user, self.log):
                rel = os.path.join(self.report_rel(wl.user), wl.stem + "_plans.json")
                wl_books.append((wl, rel, self.load_book_of(rel)))
        act = []
        total = 0
        for b in [book] + [w[2] for w in wl_books]:
            for k in b["active"]:
                total += 1
                if k not in act:
                    act.append(k)
        self.log.out("INFO", "hold.run", "%s follow run %s: %d active plans" % (m.product, self.stamp, total))
        self.analyze_all(act, False)
        if isinstance(saved, dict):
            for k, v in saved.items():
                if k not in self.rows:
                    self.rows[k] = v
        self.run_book(book, [], True, False)
        self.write(os.path.join(self.out, self.book_rel()), book_text(book))
        top10 = summary["top10"] if isinstance(jget(summary, "top10"), list) else []
        for t in top10:
            if py_str(t) in book["active"]:
                self.picks.append(py_str(t))
        for wl, rel, b in wl_books:
            self.run_book(b, [], True, False)
            self.write(os.path.join(self.out, rel), book_text(b))
            self.write_watchlist(wl, b)
        self.write_users()
        pool = [py_str(t) for t in (summary["pool"] if isinstance(jget(summary, "pool"), list) else [])]
        self.write_top(book, pool)


def _run_lock(d, name):
    """the lock's fd, -1 when it cannot be made, -2 when another run holds it"""
    p = os.path.join(d, "." + name + ".lock")
    if not json_io.write_allowed(p):
        return -1
    try:
        os.makedirs(d, exist_ok=True)
        fd = os.open(p, os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o644)
    except OSError:
        return -1
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return -2
    return fd


def run_hold(cfg):
    """One run of cfg (a RunConfig); a RunResult."""
    res = RunResult()
    model = make_model(cfg.model)
    if model is None:
        res.rc = 64
        res.error = "unknown model " + cfg.model + " (tam or fam)"
        return res
    log = Log(cfg.log_file)
    prm, why = HoldParams.load(TAM_PARAMS if cfg.model == "tam" else FAM_PARAMS, cfg.params_file)
    if prm is None:
        res.rc = 1
        res.error = "params refused: " + why
        log.out("ERROR", "hold.run", res.error)
        return res
    model.use_params(prm)
    model.inp.osa_root = cfg.osa_root
    model.inp.seed_file = cfg.seed_file
    model.inp.now = cfg.now
    model.inp.log = lambda lv, text: log.out(lv, "hold.pool", text)
    kind = {RunConfig.FOLLOW: "follow", RunConfig.FULL: "full"}.get(cfg.mode, "watch lists")
    log.out("INFO", "hold.run", "%s %s (%s) at %s, %s" % (model.product, cfg.core, kind, ht.iso(cfg.now),
                                                         "params " + prm.file if prm.file else "built-in params"))
    bars = BarsFile()
    why = bars.load(cfg.bars_file)
    if why:
        res.rc = 1
        res.error = why
        log.out("ERROR", "hold.run", why)
        return res
    splits = []   # A433
    if cfg.splits_file:
        got, why = load_splits(cfg.splits_file)
        if got is None:
            log.out("WARNING", "hold.run", "no splits file, no plan is adjusted for a split: " + why)
            got = []
        today = ht.strf(cfg.now, "%Y-%m-%d")
        splits = [x for x in got if x.ex_date <= today]
        for t in bars.adjust(splits):
            log.out("INFO", "hold.run", t + ": the bars of before its split put at the new scale")
    lock = _run_lock(os.path.join(cfg.out_root, "screeners", cfg.model), "osa_" + cfg.model + "_plans")
    if lock == -2:
        res.rc = 3
        res.error = "another " + model.product + " plan run is in progress in " + cfg.out_root
        log.out("ERROR", "hold.run", res.error)
        return res
    r = Runner(cfg, model, bars, log)
    r.splits = splits
    try:
        if cfg.mode == RunConfig.FOLLOW:
            r.follow_run()
        elif cfg.mode == RunConfig.WATCHLISTS:
            r.watchlists_only()
        else:
            r.full_run()
    except Exception as e:  # noqa: BLE001  (reported in the result)
        res.rc = 1
        res.error = "run failed: " + str(e)
        log.out("ERROR", "hold.run", res.error)
        if lock >= 0:
            os.close(lock)
        res.written = r.written
        return res
    if lock >= 0:
        os.close(lock)
    res.analyzed = len(r.rows)
    res.failed = len(r.failed)
    res.picks = list(r.picks)
    res.written = r.written
    res.late_hot = list(r.late_hot)
    log.out("INFO", "hold.run", "%s run %s finished: %d analyzed, %d failed, top %d: %s" %
            (model.product, r.stamp, len(r.rows), len(r.failed), len(r.picks), " ".join(r.picks)))
    if not r.rows:
        res.rc = 1
        res.error = "no stock could be analyzed"
        return res
    # A244: a run whose only failures are stocks with too short a history (recent listings) succeeded (exit 0) with a
    # warning; any other failure (no bars, no fundamentals, an error) is exit 2
    res.short_history = len(r.short_history)
    only_short = bool(r.failed) and all(f[0] in r.short_history for f in r.failed)
    if only_short:
        log.out("WARNING", "hold.run", "only too-short-history stocks were skipped (recent listings, analyzed once "
                "they have %d daily bars):" % model.min_bars + "".join(" " + f[0] for f in r.failed) + ": exit 0")
    # 12/24: the stocks missing data (not a recent listing): a WARN naming them, a FAIL only for an outage
    # (judge_missing)
    res.missing = [f[0] for f in r.failed if f[0] not in r.short_history]
    before = {}
    keep_streak = bool(cfg.miss_file) and cfg.mode == RunConfig.FULL
    if keep_streak:
        m, _ = json_io.read_json(cfg.miss_file)
        st = m.get("streaks") if isinstance(m, dict) else None
        if isinstance(st, dict):
            before = {k: v for k, v in st.items() if isinstance(v, int) and not isinstance(v, bool)}
    mv = judge_missing(res.missing, len(r.rows), before)
    if keep_streak:
        json_io.atomic_write(cfg.miss_file, json_io.dumps({"schema": "hold_missing/1", "model": cfg.model,
                                                           "core": cfg.core, "streaks": dict(sorted(mv.streaks.items()))})
                             + "\n")
    res.miss_text = mv.text
    if mv.text:
        log.out("ERROR" if mv.rc else "WARNING", "hold.run", mv.text)
    res.rc = mv.rc
    # the FAM update time the website shows: the main core's full run, epoch seconds at its end
    if cfg.model == "fam" and cfg.core == "main" and cfg.mode == RunConfig.FULL:
        rel = "all_stocks/osa_fam_last_update.txt"
        ok, why = json_io.atomic_write(os.path.join(cfg.out_root, rel), "%d\n" % int(time.time()))
        if ok:
            res.written.append(rel)
        else:
            log.out("ERROR", "hold.run", "could not write " + rel + ": " + why)
    return res


# ---- the symbols a model's bars file must cover (A101)
class CorePaths:
    def __init__(self, core_in="", out_root="", params_file=""):
        self.core_in, self.out_root, self.params_file = core_in, out_root, params_file


def core_paths(prod_root, osa_root, output_root, model, core):
    """The paths of a core as `osa_services hold` takes them by default: main = the roots themselves, a dev core =
    cores/hold/<model>/<core> under each; the params: $OSA_PUBLIC_DATA/etc/hold/<model>/<core>/params.json, else
    the stock project's var/osa_hold/<model>/<core>/params.json"""
    sub = "" if core == "main" else os.path.join("cores", "hold", model, core)
    p = CorePaths()
    p.core_in = os.path.join(osa_root, sub) if sub else osa_root
    p.out_root = os.path.join(output_root, sub) if sub else output_root
    mine = os.path.join(prod_root, "etc", "hold", model, core, "params.json")
    p.params_file = mine if (prod_root and os.path.exists(mine)) else os.path.join(osa_root, "var", "osa_hold", model, core,
                                                                             "params.json")
    return p


def report_links(o, i, folder, ticker):
    """a card's links to its stock's detailed reports when their pages exist under the output root (o) or the stock
    project's root (i): ("Technical report", all_stocks/<T>/<T>.html), ("Fundamentals report", fam/<T>/<T>.html)"""
    res = []
    name = ticker.replace("^", "IDX_")
    for label, rel in (("Technical report", "all_stocks/" + name + "/" + name + ".html"),
                       ("Fundamentals report", "fam/" + name + "/" + name + ".html")):
        if os.path.isfile(os.path.join(o, rel)) or os.path.isfile(os.path.join(i, rel)):
            res.append((label, os.path.relpath(os.path.join(o, rel), folder)))
    return res


def card_symbols(output_root, osa_root, model):
    """A218: the active plans of the model's main plan book (the output root's, else the stock project's), in book
    order"""
    out = []
    if model not in ("tam", "fam"):
        return out
    rel = os.path.join("screeners", model, "reports", model + "_plans.json")
    f = os.path.join(output_root, rel)
    if not output_root or not os.path.exists(f):
        f = os.path.join(osa_root, rel)
    if not osa_root and not output_root:
        return out
    b, _ = load_book(f)
    a = jget(b, "active")
    if isinstance(a, dict):
        for k in a:
            n = normalize_ticker(k)
            if n and n not in out:
                out.append(n)
    return out


def hold_symbols_file(prod_root, model):
    return prod_root + "/market/hold_symbols_" + model + ".txt"


class SymbolsConfig:
    def __init__(self, **kw):
        self.model = ""
        self.prod_root = ""
        self.osa_root = ""
        self.output_root = ""
        self.seed_file = ""
        self.hot_file = ""
        self.cores = ["main", "private"]   # the main core and the owner's rule core (by its public code name)
        self.now = 0
        self.hot_freeze_file = ""
        for k, v in kw.items():
            if not hasattr(self, k):
                raise TypeError("unknown symbols setting " + k)
            setattr(self, k, v)


class SymbolsResult:
    def __init__(self):
        self.symbols = []
        self.pool = self.plans = self.watch = self.hot = self.held = 0
        self.pool_source = ""
        self.cores = []
        self.notes = []
        self.hot_names = []
        self.hot_frozen = False


class _QuietLog:
    def out(self, lv, who, m):
        return None


def hold_model_symbols(c):
    """SPY, then for each core: its stock pool, the active plans of its plan book, every watch list ticker and the
    active plans of every watch list book; the news hot list's up names (or the period's freeze, A240); every symbol a
    osa_prod hold core of this model still holds (A158). Files only."""
    r = SymbolsResult()
    all_, pool, plans, watch, hot, held = set(), set(), set(), set(), set(), set()

    def add(part, t):
        n = normalize_ticker(t)
        if not n:
            return
        part.add(n)
        all_.add(n)
    add(set(), "SPY")
    quiet = _QuietLog()
    hot_hours = 0
    for core in c.cores:
        if not _name_ok(core):
            r.notes.append("core " + core + ": not a core name")
            continue
        p = core_paths(c.prod_root, c.osa_root, c.output_root, c.model, core)
        if core != "main" and not os.path.exists(p.core_in) and not os.path.exists(p.out_root):
            r.notes.append("core " + core + ": no " + c.model + " core")
            continue
        model = make_model(c.model)
        if model is None:
            r.notes.append("unknown model " + c.model)
            return r
        fields = TAM_PARAMS if c.model == "tam" else FAM_PARAMS
        prm, why = HoldParams.load(fields, p.params_file)
        if prm is None:
            r.notes.append("core " + core + ": params refused (" + why + "): the built-in pool settings")
            prm = HoldParams.defaults(fields)
        model.use_params(prm)
        model.inp.osa_root = c.osa_root
        model.inp.seed_file = c.seed_file
        model.inp.now = c.now
        hot_hours = max(hot_hours, model.news_hot_hours)
        r.cores.append(core)
        ctx = {}
        try:
            for x in model.universe(ctx):
                add(pool, x[0])
        except Exception as e:  # noqa: BLE001  (a note, as the engine's)
            r.notes.append("core " + core + ": no pool (" + str(e) + ")")
        if core == c.cores[0]:
            r.pool_source = sv(ctx, "pool_source")

        def book_active(rel, p=p):
            f = os.path.join(p.out_root, rel)
            if not os.path.exists(f):
                f = os.path.join(p.core_in, rel)
            b, _ = load_book(f)
            a = jget(b, "active")
            if isinstance(a, dict):
                for k in a:
                    add(plans, k)
        book_active(os.path.join("screeners", c.model, "reports", c.model + "_plans.json"))
        for wl in watchlists(p.core_in, "", quiet):
            for t in wl.products:
                add(watch, t)
            book_active(os.path.join("profiles", wl.user, "reports", c.model, wl.stem + "_plans.json"))
    period = freeze_period(c.model, c.now) if c.hot_freeze_file else ""
    fz = read_hot_freeze(c.hot_freeze_file) if period else None
    if fz is not None and fz.period() == period:
        r.hot_frozen = True
        for t in fz.names():
            add(hot, t)
    else:
        for t in hot_up_names(hot_items(c.hot_file, hot_hours, c.now)):
            add(hot, t)
    r.hot_names = sorted(hot)
    if c.prod_root:   # A158: what a osa_prod hold core of this model still holds or works (var/hold/hold_symbols.json)
        hs, _ = json_io.read_json(c.prod_root + "/var/hold/hold_symbols.json")
        if isinstance(hs, dict) and isinstance(hs.get("cores"), dict):
            for k, v in hs["cores"].items():
                if k.startswith(c.model + "_") and isinstance(v, list):
                    for t in v:
                        if isinstance(t, str):
                            add(held, t)
    r.symbols = sorted(all_)
    r.pool, r.plans, r.watch, r.hot, r.held = len(pool), len(plans), len(watch), len(hot), len(held)
    return r


def hold_symbols_text(r, model, now):
    t = ("# the " + model + " bars file's symbols (osa_services hold, " + ht.iso(now) + "): cores " + ",".join(r.cores) +
         "; %d symbols: pool %d (%s), plans %d, watch lists %d, news hot %d, held %d\n" %
         (len(r.symbols), r.pool, r.pool_source if r.pool_source else "none", r.plans, r.watch, r.hot, r.held))
    for n in r.notes:
        t += "# " + n + "\n"
    for s in r.symbols:
        t += s + "\n"
    return t


# ---- A240 / A245: the hold hot list freeze (FAM, TAM)
class HotFreeze:
    def __init__(self):
        self.model = ""
        self.day = ""            # the US Eastern day (YYYY-MM-DD)
        self.frozen_at = ""
        self.slot = ""           # A245: "" (FAM: the whole day), "am" or "pm" (TAM)
        self.symbols = []        # the frozen hot up names
        self.carried = []        # the last freeze's late ones
        self.late = []           # today's late ones

    def names(self):
        out = []
        for t in self.symbols + self.carried:
            if t not in out:
                out.append(t)
        return out

    def period(self):
        return self.day if not self.slot else self.day + " " + self.slot


def hot_freeze_file(prod_root, model):
    return prod_root + "/market/hold_hot_" + model + ".json"


def freeze_day(now):
    return ht.day_iso(ht.et_day(now))


def freeze_period(model, now):
    """FAM: its US Eastern day; TAM "YYYY-MM-DD am" before 09:30, "YYYY-MM-DD pm" from 17:00, "" in between; "" for
    any other model"""
    if model == "fam":
        return freeze_day(now)
    if model != "tam":
        return ""
    w = ht.wall(now)
    m = w.H * 60 + w.M
    if m < 9 * 60 + 30:
        return freeze_day(now) + " am"
    if m >= 17 * 60:
        return freeze_day(now) + " pm"
    return ""


def _ticker_list(doc, key):
    out = []
    a = jget(doc, key)
    if isinstance(a, list):
        for x in a:
            if isinstance(x, str):
                n = normalize_ticker(x)
                if n and n not in out:
                    out.append(n)
    return out


def _hot_freeze_text(f):
    import json
    d = {"schema": "hold_hot_freeze/1", "model": f.model, "day": f.day}
    if f.slot:
        d["slot"] = f.slot
    d["frozen_at"] = f.frozen_at
    d["symbols"] = list(f.symbols)
    d["carried"] = list(f.carried)
    d["late"] = list(f.late)
    return json.dumps(d, indent=1, ensure_ascii=False) + "\n"


def read_hot_freeze(path):
    """the freeze, or None"""
    import json
    text = read_file(path) if path else None
    if text is None:
        return None
    try:
        d = json.loads(text)
    except ValueError:
        return None
    if not isinstance(d, dict) or sv(d, "schema") != "hold_hot_freeze/1" or len(sv(d, "day")) != 10:
        return None
    f = HotFreeze()
    f.model, f.day, f.slot, f.frozen_at = sv(d, "model"), sv(d, "day"), sv(d, "slot"), sv(d, "frozen_at")
    f.symbols, f.carried, f.late = _ticker_list(d, "symbols"), _ticker_list(d, "carried"), _ticker_list(d, "late")
    return f


def freeze_hot(c, path):
    """(freeze, wrote, why): the freeze of c.now's period: the file's when it is for that period, else a new one (the
    live hot up names, plus the late names of an earlier freeze at most 4 days older) written to path. No period (TAM
    in the trading day): nothing written, an empty freeze"""
    period, day = freeze_period(c.model, c.now), freeze_day(c.now)
    if not period:
        return HotFreeze(), False, ""
    old = read_hot_freeze(path)
    if old is not None and old.period() == period:
        return old, False, ""
    live = SymbolsConfig(**{k: getattr(c, k) for k in vars(c)})
    live.hot_freeze_file = ""
    r = hold_model_symbols(live)
    f = HotFreeze()
    f.model, f.day = c.model, day
    f.slot = period[len(day) + 1:] if len(period) > len(day) else ""
    f.frozen_at = ht.iso(c.now)
    f.symbols = list(r.hot_names)
    if old is not None:
        od, nd = ht.parse(old.day), ht.parse(day)
        if od is not None and nd is not None and old.period() < period and nd >= od and nd - od <= 4 * ht.DAY_US:
            for t in old.late:
                if t not in f.symbols:
                    f.carried.append(t)
    ok, why = json_io.atomic_write(path, _hot_freeze_text(f))
    return f, ok, why


def add_late_hot(path, period, late):
    """(ok, why): the plan run's late names added to the freeze of `period` (False when the file is for another
    period)"""
    if not late or not period:
        return False, ""
    f = read_hot_freeze(path)
    if f is None or f.period() != period:
        return False, ""
    changed = False
    for t in late:
        if t not in f.late:
            f.late.append(t)
            changed = True
    if not changed:
        return True, ""
    return json_io.atomic_write(path, _hot_freeze_text(f))
