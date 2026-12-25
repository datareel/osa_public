# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The market bar feed (old_osa's format, OTT's contract):
  market/feed/<day>/bars.jsonl   append-only; daily lines {"k": "d", "s", "d", o h l c v, "f"} and 5 minute lines
                                 {"k": "m", "s", "ts", o h l c v, "f"} (f 1: final); a bar is written again only when it changed
  market/feed/state.json         {"backfilled": {SYM: day}} (the daily history asked once a day per symbol)
  market/feed/writer.json        the writer's beat: heartbeat_us, last_bar_us, writer_pid
  var/osa_sip/cache/bars1m/<day>/<SYM>.json   today's 1 minute records ({t o h l c v vw}), merged; unchanged bytes not rewritten
  var/osa_market/minute/<day>/   a day folder for each day with 5 minute bars
The symbols: the SIP report lists of the input root, market/inputs/extra_symbols.txt, --symbols, the hold books'
symbols, then the index funds."""
import json
import math
import os
import shutil

from osa.calendar import market as cal
from osa.core import json_io

from . import sip_cache
from .bars import DAILY, MINUTE, aggregate, day_iso, et_day, keep_valid, list_words, period_first_day, to_bars, today_et, valid_symbol
from .fetch import BarsQuery, SourceTally, fetch_bars
from .pyjson import py_dumps


def csv_rows(text):
    """A CSV as pandas reads what the feed needs (quoted fields, "" inside quotes, \\r ignored, blank lines skipped)."""
    out, rec, f, q, anyc = [], [], [], False, False
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if q:
            if ch == '"':
                if i + 1 < n and text[i + 1] == '"':
                    f.append('"')
                    i += 1
                else:
                    q = False
            else:
                f.append(ch)
        elif ch == '"':
            q = anyc = True
        elif ch == ",":
            rec.append("".join(f))
            f = []
            anyc = True
        elif ch == "\r":
            pass
        elif ch == "\n":
            rec.append("".join(f))
            f = []
            if not (len(rec) == 1 and rec[0] == ""):
                out.append(rec)
            rec, anyc = [], False
        else:
            f.append(ch)
            anyc = True
        i += 1
    if anyc or f or rec:
        rec.append("".join(f))
        out.append(rec)
    return out


def _strip(s):
    return s.strip(" \t\n\r\f\v")


def csv_tickers(path):
    """(tickers, ok): the Ticker column (str(t).strip().upper(); a blank cell is "NAN" as pandas reads it)."""
    text = json_io.read_text(path)
    if text is None:
        return [], False
    if text.startswith("﻿"):
        text = text[1:]
    rows = csv_rows(text)
    if not rows:
        return [], False
    col = -1
    for i, c in enumerate(rows[0]):
        if c == "Ticker":
            col = i
    if col < 0:
        return [], False
    out = []
    for r in rows[1:]:
        v = r[col] if col < len(r) else ""
        v = _strip(v or "nan").upper()
        if v:
            out.append(v)
    return out, True


class FeedSymbols:
    def __init__(self):
        self.symbols, self.index_only, self.candidates, self.dropped = [], set(), set(), []


def feed_symbols(in_root, extra, index, hold=()):
    fs_ = FeedSymbols()
    allv = []
    reports = os.path.join(in_root, "screeners/sip/reports")
    for name in ("sip_candidates.csv", "sip_movers_pre.csv", "sip_movers_regular.csv", "sip_movers_post.csv"):
        t, _ = csv_tickers(os.path.join(reports, name))
        if name == "sip_candidates.csv":
            fs_.candidates.update(c for c in t if valid_symbol(c))
        allv += t
    text = json_io.read_text(os.path.join(in_root, "market/inputs/extra_symbols.txt"))
    if text is not None:
        allv += list_words(text)
    allv += [_strip(s).upper() for s in extra]
    allv += [_strip(s).upper() for s in hold]
    allv = keep_valid(allv, fs_.dropped)
    ix = keep_valid(list(index), fs_.dropped)
    seen = set()
    for s in allv:
        if s not in seen:
            seen.add(s)
            fs_.symbols.append(s)
    for s in ix:
        if s not in seen and s not in fs_.index_only:
            fs_.index_only.add(s)
            fs_.symbols.append(s)
    return fs_


def read_hold_symbols(path):
    if not path:
        return []
    j, _ = json_io.read_json(path)
    # D45 the hold books' file; A123 the day cores' day_symbols/1 and A479 the news hot list's news_symbols/1: one shape
    if not isinstance(j, dict) or j.get("schema") not in ("hold_symbols/1", "day_symbols/1", "news_symbols/1") or \
            not isinstance(j.get("symbols"), list):
        return []
    return [x for x in j["symbols"] if isinstance(x, str)]


def _v(b):
    return 0.0 if math.isnan(b.v) else b.v


def daily_line(sym, b, final):
    return py_dumps({"k": "d", "s": sym, "d": day_iso(b.day), "o": b.o, "h": b.h, "l": b.l, "c": b.c, "v": _v(b),
                     "f": 1 if final else 0})


def minute_line(sym, b, final):
    return py_dumps({"k": "m", "s": sym, "ts": int(b.t), "o": b.o, "h": b.h, "l": b.l, "c": b.c, "v": _v(b),
                     "f": 1 if final else 0})


def state_text(backfilled):
    return py_dumps({"backfilled": {k: backfilled[k] for k in sorted(backfilled)}}, 1) + "\n"


# ---- the 1 minute cache
def _cache_path(out_root, day, sym):
    return os.path.join(out_root, "var/osa_sip/cache/bars1m", day[:10], sym.upper() + ".json")


def cache_rows(out_root, day, sym):
    j, _ = json_io.read_json(_cache_path(out_root, day, sym))
    return list(j) if isinstance(j, list) else []


def _t_of(r):
    return r.get("t") if isinstance(r, dict) and isinstance(r.get("t"), str) and r.get("t") else None


def cache_put(out_root, day, sym, records):
    if not records:
        return 0
    merged = {}
    for r in cache_rows(out_root, day, sym):
        t = _t_of(r)
        if t:
            merged[t] = r
    for b in records:
        t = _t_of(b)
        if t:
            merged[t] = {k: b.get(k) for k in ("t", "o", "h", "l", "c", "v", "vw")}
    rows = [merged[k] for k in sorted(merged)]
    path, text = _cache_path(out_root, day, sym), py_dumps(rows)
    if json_io.read_text(path) == text:
        return len(rows)
    return len(rows) if json_io.atomic_write(path, text)[0] else 0


def cache_prune(out_root, keep_days, rel="var/osa_sip/cache/bars1m"):
    root = os.path.join(out_root, rel)
    try:
        days = sorted(e.name for e in os.scandir(root) if e.is_dir())
    except OSError:
        return []
    gone = []
    if keep_days > 0 and len(days) > keep_days:
        for d in days[:len(days) - keep_days]:
            if json_io.write_allowed(os.path.join(root, d)):
                shutil.rmtree(os.path.join(root, d), ignore_errors=True)
                gone.append(d)
    return gone


class FeedReport:
    def __init__(self):
        self.symbols = self.hold = self.backfill = self.recent = self.minutes = self.cached = 0
        self.mtf = self.htf = self.dropped = self.requests = self.failed = 0
        self.error = ""
        self.tally = SourceTally()

    def json(self):
        o = {"symbols": self.symbols}
        if self.hold:
            o["hold"] = self.hold
        o.update(backfill=self.backfill, recent=self.recent, minutes=self.minutes, cached=self.cached)
        if self.mtf or self.htf:
            o.update(mtf=self.mtf, htf=self.htf)
        if self.dropped:
            o["dropped"] = self.dropped
        o.update(requests=self.requests, failed=self.failed)
        if self.error:
            o["error"] = self.error
        return o


def _vals(b, final):
    return [b.o, b.h, b.l, b.c, _v(b), 1.0 if final else 0.0]


class MinuteGroup:
    def __init__(self):
        self.start = 0
        self.symbols = []


def minute_groups(lasts, now):
    """A478: the 1 minute bars of a poll are asked in up to three groups, by how old each stock's last bar is (15
    minutes, 2 hours, older or none), each from its own oldest bar. lasts: [(symbol, last bar time)]"""
    groups = [MinuteGroup(), MinuteGroup(), MinuteGroup()]
    for sym, last in lasts:
        age = now - last
        g = groups[0 if age <= 15 * 60 else 1 if age <= 2 * 3600 else 2]
        g.start = last if not g.symbols else min(g.start, last)
        g.symbols.append(sym)
    return [g for g in groups if g.symbols]


def _nan(b):
    return any(math.isnan(x) for x in (b.o, b.h, b.l, b.c))


class Feed:
    def __init__(self, out_root, in_root, cfg, pid=None):
        self.out, self.inp, self.cfg = out_root, in_root, cfg
        self.pid = os.getpid() if pid is None else pid
        self.chain = list(cfg.bars_chain)
        self.hold_file = ""
        self.day_file = ""      # A123: the day cores' held and working symbols (day_symbols/1)
        self.more_files = []    # A210 / A479: more symbols files of the same shape
        self.write_error = ""
        self.backfilled = {}
        self.written_d, self.written_m = {}, {}
        self.loaded_day, self.minutes_day = -1, -1
        self.minute_days = set()
        self.appended = False
        self.last_bar_us = 0
        s, _ = json_io.read_json(os.path.join(self.out, "market/feed/state.json"))
        if isinstance(s, dict) and isinstance(s.get("backfilled"), dict):
            self.backfilled = {k: v for k, v in s["backfilled"].items() if isinstance(v, str)}
        w, _ = json_io.read_json(os.path.join(self.out, "market/feed/writer.json"))
        if isinstance(w, dict) and isinstance(w.get("last_bar_us"), int) and not isinstance(w.get("last_bar_us"), bool):
            self.last_bar_us = w["last_bar_us"]

    def set_chain(self, chain):
        self.chain = list(chain)

    def set_hold_symbols_file(self, path):
        self.hold_file = path

    def set_day_symbols_file(self, path):
        self.day_file = path

    def add_symbols_file(self, path):
        self.more_files.append(path)

    def _beat(self, now):
        for d in self.minute_days:
            p = os.path.join(self.out, "var/osa_market/minute", day_iso(d))
            if json_io.write_allowed(p):
                os.makedirs(p, exist_ok=True)
        self.minute_days = set()
        us = int(now) * 1000000
        if self.appended:
            self.last_bar_us = us
        self.appended = False
        w = {"heartbeat_us": us, "last_bar_us": self.last_bar_us, "writer_pid": self.pid}
        json_io.atomic_write(os.path.join(self.out, "market/feed/writer.json"), json.dumps(w, separators=(",", ":")) + "\n")

    def _load_day(self, day):
        if self.loaded_day == day:
            return
        self.loaded_day = day
        # A131: each day file is whole on its own: on a new day the bars written into the earlier day's file are
        # forgotten, so the new file gets the daily history and the earlier days' 5 minute bars again
        self.written_d, self.written_m = {}, {}
        text = json_io.read_text(os.path.join(self.out, "market/feed", day_iso(day), "bars.jsonl")) or ""
        for line in text.split("\n"):
            try:
                x = json.loads(line)
            except ValueError:
                continue
            if not isinstance(x, dict) or "k" not in x or "s" not in x:
                continue

            def num(k):
                v = x.get(k)
                return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else math.nan
            vals = [num(k) for k in ("o", "h", "l", "c", "v", "f")]
            if x["k"] == "d" and isinstance(x.get("d"), str):
                self.written_d[(x["s"], x["d"])] = vals
            elif x["k"] == "m" and isinstance(x.get("ts"), (int, float)):
                self.written_m[(x["s"], int(x["ts"]))] = vals

    def _append(self, day, lines):
        """False: not written (A436: the file is read back at the next poll, so what it lacks is fetched and written
        then, the day's history too)"""
        if not lines:
            return True
        path = os.path.join(self.out, "market/feed", day_iso(day), "bars.jsonl")
        if not json_io.write_allowed(path):
            return True
        data = "".join(l + "\n" for l in lines).encode("utf-8", "surrogateescape")
        total, err = len(data), ""
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_CLOEXEC, 0o644)
        except OSError as e:
            fd, err = -1, e.strerror or str(e)
        if fd >= 0:
            try:
                while data:
                    try:
                        w = os.write(fd, data)
                    except InterruptedError:
                        continue
                    except OSError as e:
                        err = e.strerror or str(e)
                        break
                    if w <= 0:
                        err = "No space left on device"
                        break
                    data = data[w:]
                if data and len(data) < total:   # end the half line: the next one is whole
                    try:
                        os.write(fd, b"\n")
                    except OSError as e:
                        err = e.strerror or str(e)
            finally:
                try:
                    os.close(fd)
                except OSError as e:
                    if not data:
                        err, data = e.strerror or str(e), b"x"
        if not data and fd >= 0:
            self.appended = True
            return True
        self.write_error = "bars not written to " + path + ": " + err
        self.loaded_day = self.minutes_day = -1
        self.backfilled = {}
        return False

    def _write_daily(self, bars, today):
        lines = []
        for sym in sorted(bars):
            for b in bars[sym]:
                if _nan(b):
                    continue
                final = b.day < today
                vals, key = _vals(b, final), (sym, day_iso(b.day))
                if self.written_d.get(key) == vals:
                    continue
                self.written_d[key] = vals
                lines.append(daily_line(sym, b, final))
        return len(lines) if self._append(today, lines) else 0

    def _write_minutes(self, sym, five, now, lines):
        n = 0
        for b in five:
            if _nan(b):
                continue
            final = b.t + 300 <= now
            vals, key = _vals(b, final), (sym, b.t)
            if self.written_m.get(key) == vals:
                continue
            self.written_m[key] = vals
            self.minute_days.add(et_day(b.t))
            lines.append(minute_line(sym, b, final))
            n += 1
        return n

    def _save_state(self):
        json_io.atomic_write(os.path.join(self.out, "market/feed/state.json"), state_text(self.backfilled))

    def poll(self, f, now, extra=()):
        rep = FeedReport()
        cfg = self.cfg
        today = today_et(now)
        tday = day_iso(today)
        self._load_day(today)
        self.write_error = ""
        hold = read_hold_symbols(self.hold_file)
        hold += read_hold_symbols(self.day_file)   # A123: the day cores' held / working symbols
        for path in self.more_files:   # A210: the ai group manager's files; A479: the news hot list's
            hold += read_hold_symbols(path)
        fsy = feed_symbols(self.inp, extra, cfg.index_symbols, hold)
        rep.symbols, rep.hold, rep.dropped = len(fsy.symbols), len(hold), len(fsy.dropped)

        def note(r):
            rep.tally.add(r)
            rep.requests += r.requests
            rep.failed += r.failed
            if r.error:
                rep.error = r.error

        def day0(d, minute=0):
            return cal.from_et(cal.civil_from_days(d), minute)

        # today's 1 minute bars first: after a restart (or a failed write, A436) the same poll also fetches the daily
        # history and the earlier days' 5 minute bars of every symbol; the order in the day file does not matter
        open4 = day0(today, 240)
        if now > open4:
            lasts = []
            for s in fsy.symbols:
                rows = cache_rows(self.out, tday, s)
                last = open4
                if rows and isinstance(rows[-1], dict) and isinstance(rows[-1].get("t"), str):
                    lb = to_bars([rows[-1]], MINUTE, 0, 1440)
                    if lb:
                        last = max(open4, lb[-1].t)   # the last cached minute again (it may have been partial)
                lasts.append((s, last))
            for g in minute_groups(lasts, now):   # A478
                r = fetch_bars(f, self.chain, BarsQuery(symbols=g.symbols, timeframe="1Min", start=g.start, now=now))
                note(r)
                for sym in sorted(r.bars):
                    if cache_put(self.out, tday, sym, [b.rec for b in r.bars[sym] if b.day == today]) > 0:
                        rep.cached += 1
            lines = []
            for s in fsy.symbols:
                m1 = to_bars(cache_rows(self.out, tday, s), MINUTE, 240, 1200)
                if m1:
                    rep.minutes += self._write_minutes(s, aggregate(m1, 300), now, lines)
            self._append(today, lines)
        todo = [s for s in fsy.symbols if self.backfilled.get(s) != tday]
        first_hist = period_first_day(cfg.history_period, now)
        if first_hist >= 0:
            for i in range(0, len(todo), 200):
                r = fetch_bars(f, self.chain, BarsQuery(symbols=todo[i:i + 200], timeframe="1Day", frame=DAILY,
                                                        start=day0(first_hist), now=now))
                note(r)
                rep.backfill += self._write_daily(r.bars, today)
                if self.write_error:
                    break
                for s in r.bars:
                    self.backfilled[s] = tday
                self._save_state()
        for i in range(0, len(fsy.symbols), 200):
            r = fetch_bars(f, self.chain, BarsQuery(symbols=fsy.symbols[i:i + 200], timeframe="1Day", frame=DAILY,
                                                    start=day0(today - cfg.recent_days), now=now))
            note(r)
            rep.recent += self._write_daily(r.bars, today)

        first_of_day = self.minutes_day != today
        if first_of_day:
            cut = now - 10 * 86400
            self.written_m = {k: v for k, v in self.written_m.items() if k[1] >= cut}
            d0 = period_first_day(cfg.prior_period, now)
            if 0 <= d0 < today:
                r = fetch_bars(f, self.chain, BarsQuery(symbols=fsy.symbols, timeframe="5Min", start=day0(d0, 240),
                                                        end=day0(today, 240) - 1, now=now))
                note(r)
                lines = []
                for sym in sorted(r.bars):
                    rep.minutes += self._write_minutes(sym, r.bars[sym], now, lines)
                self._append(today, lines)
        if cfg.sip_cache:
            listed = [s for s in fsy.symbols if s not in fsy.index_only and
                      (cfg.sip_cache_symbols == "listed" or s in fsy.candidates)]
            sc = sip_cache.sip_cache_poll(f, self.chain, self.out, listed, now, cfg.htf_refresh_sec)
            rep.mtf, rep.htf = sc.mtf, sc.htf
            rep.requests += sc.requests
            rep.failed += sc.failed
            if sc.error:
                rep.error = sc.error
        if first_of_day:
            if not self.write_error:
                self.minutes_day = today
            for sub in ("var/osa_sip/cache/bars1m", "var/osa_sip/cache/mtf", "var/osa_sip/cache/htf", "var/osa_market/minute"):
                cache_prune(self.out, cfg.bars1m_keep_days, sub)
        if self.write_error:
            rep.failed += 1
            rep.error = self.write_error
        self._beat(now)
        return rep
