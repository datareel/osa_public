# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""feed: `news feed`, what the options and trading-tool projects run to read the news:

  feed [--since T | --hours H] [--symbols S,S] [--apis A,A] [--kinds K,K] [--cursor FILE] [--limit N]

Read only on the store ($OSA_PUBLIC_DATA/news/items/<day>.jsonl): the day files are read without the store lock,
up to their last whole line. Each item is written as one line, the store's own bytes, oldest first by its "time"
text. Without --cursor: every item of the days from the day before --since (default: --hours 24 back) whose time is
at or after it. With --cursor FILE (the reader's own file): only the lines appended since the last run; the first run
starts at the --since day and skips what older days hold. The cursor {"files": {day: {"ino", "off"}}, "version": 1,
"updated"} is written (indent 1) after the items are out. A usage error exits 2 (argparse style), a write error 1."""
import json
import math
import os
import sys
import time as _time

from osa.core import json_io
from osa.data.news.item import et_day, iso_utc, upper

VALUE_OPTIONS = ("--since", "--hours", "--symbols", "--apis", "--kinds", "--cursor", "--limit")


class FeedOptions:
    def __init__(self):
        self.since = self.hours = self.symbols = self.apis = self.kinds = self.cursor = self.limit = ""
        self.has_hours = self.has_limit = False


def _pstrip(s):
    return s.strip(" \t\n\r\x0b\x0c")


def _digits(s, a, n):
    return a + n <= len(s) and all("0" <= c <= "9" for c in s[a:a + n])


def _days_from_civil(y, m, d):
    y -= 1 if m <= 2 else 0
    era = (y if y >= 0 else y - 399) // 400
    yoe = y - era * 400
    doy = (153 * (m + (-3 if m > 2 else 9)) + 2) // 5 + d - 1
    doe = yoe * 365 + yoe // 4 - yoe // 100 + doy
    return era * 146097 + doe - 719468


def _strtod_whole(s):
    """C strtod over the whole text: leading white space allowed, nothing after the number (None otherwise)"""
    body = s.lstrip(" \t\n\r\x0b\x0c")
    if not body or body != body.rstrip(" \t\n\r\x0b\x0c") or "_" in body:
        return None
    try:
        return float(body)
    except ValueError:
        return None


def _py_float_text(t):
    s = _pstrip(t)
    if not s:
        return None
    return _strtod_whole(s)


def _py_int_text(t):
    s = _pstrip(t)
    if not s:
        return None
    body = s[1:] if s[0] in "+-" else s
    if not body or not body.isdigit() or not body.isascii():
        return None
    return int(s)


def _iso_floor(t):
    return iso_utc(int(math.floor(t)))


def parse_iso_utc(t):
    """Python's datetime.fromisoformat for the forms the news stack writes (no zone = UTC), as UTC seconds or None"""
    if not (len(t) >= 10 and _digits(t, 0, 4) and t[4] == "-" and _digits(t, 5, 2) and t[7] == "-" and _digits(t, 8, 2)):
        return None
    y, mo, d = int(t[0:4]), int(t[5:7]), int(t[8:10])
    mdays = [31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
    leap = (y % 4 == 0 and y % 100 != 0) or y % 400 == 0
    if y < 1 or mo < 1 or mo > 12 or d < 1 or d > mdays[mo - 1] + (1 if mo == 2 and leap else 0):
        return None
    h = mi = sec = 0
    frac = off = 0.0
    p = 10
    if p < len(t):
        if t[p] not in "T ":
            return None
        p += 1
        if p + 5 > len(t) or not _digits(t, p, 2) or t[p + 2] != ":" or not _digits(t, p + 3, 2):
            return None
        h, mi = int(t[p:p + 2]), int(t[p + 3:p + 5])
        p += 5
        if p < len(t) and t[p] == ":":
            if not _digits(t, p + 1, 2):
                return None
            sec = int(t[p + 1:p + 3])
            p += 3
            if p < len(t) and t[p] in ".,":
                q = p + 1
                while q < len(t) and "0" <= t[q] <= "9":
                    q += 1
                if q == p + 1:
                    return None
                frac = float("0." + t[p + 1:q])
                p = q
        if h > 23 or mi > 59 or sec > 59:
            return None
        if p < len(t):
            if t[p] == "Z" and p + 1 == len(t):
                p += 1
            elif t[p] in "+-":
                if not _digits(t, p + 1, 2) or p + 3 >= len(t) or t[p + 3] != ":" or not _digits(t, p + 4, 2) or p + 6 != len(t):
                    return None
                off = (-1 if t[p] == "-" else 1) * (int(t[p + 1:p + 3]) * 3600.0 + int(t[p + 4:p + 6]) * 60.0)
                p = len(t)
            else:
                return None
    if p != len(t):
        return None
    return float(_days_from_civil(y, mo, d)) * 86400.0 + h * 3600 + mi * 60 + sec + frac - off


def parse_feed_args(args):
    """(FeedOptions, "") or (None, the usage error), the way argparse reads them"""
    pos, opt = [], {}
    i = 0
    while i < len(args):
        s = args[i]
        if len(s) > 2 and s.startswith("--"):
            eq = s.find("=")
            k = s if eq < 0 else s[:eq]
            if k not in VALUE_OPTIONS:
                return None, "unrecognized arguments: " + s
            if eq >= 0:
                opt[k] = s[eq + 1:]
            elif i + 1 < len(args):
                i += 1
                opt[k] = args[i]
            else:
                return None, "argument " + k + ": expected one argument"
        else:
            pos.append(s)
        i += 1
    if pos:
        return None, "unrecognized arguments: " + pos[0]
    o = FeedOptions()
    o.since = opt.get("--since", "")
    o.hours = opt.get("--hours", "")
    o.symbols = opt.get("--symbols", "")
    o.apis = opt.get("--apis", "")
    o.kinds = opt.get("--kinds", "")
    o.cursor = opt.get("--cursor", "")
    o.limit = opt.get("--limit", "")
    o.has_hours = "--hours" in opt
    o.has_limit = "--limit" in opt
    return o, ""


def run_feed(items_dir, o, now, out):
    """write the items to out (a binary stream); (exit code, error): 0, 1 (a write failed), 2 (a usage error)"""
    hours = 24.0
    if o.has_hours:
        hours = _py_float_text(o.hours)
        if hours is None:
            return 2, "argument --hours: invalid float value: '" + o.hours + "'"
    since = now - hours * 3600.0
    if o.since:
        t = parse_iso_utc(o.since)
        if t is None:
            v = _strtod_whole(o.since)
            if v is not None and v > 0:
                t = v
        if t is None:
            return 2, "--since: an ISO time (2026-12-02T14:00:00Z) or Unix seconds, not " + o.since
        since = t
    limit = 0
    if o.has_limit:
        limit = _py_int_text(o.limit)
        if limit is None:
            return 2, "argument --limit: invalid int value: '" + o.limit + "'"
    symbols = {upper(_pstrip(s)) for s in o.symbols.split(",") if _pstrip(s)}
    apis = {_pstrip(s) for s in o.apis.split(",") if _pstrip(s)}
    kinds = {_pstrip(s) for s in o.kinds.split(",") if _pstrip(s)}
    first_day = et_day(int(math.floor(since - 86400.0)))
    cursor, have_cursor = {}, False
    if o.cursor:
        text = json_io.read_text(o.cursor)
        if text is not None:
            try:
                cursor = json.loads(text)
                have_cursor = isinstance(cursor, dict) and "files" in cursor
            except ValueError:
                have_cursor = False
        if not have_cursor:
            cursor = {}
        if not isinstance(cursor.get("files"), dict):
            cursor["files"] = {}
        cursor["version"] = 1
    try:
        names = os.listdir(items_dir)
    except OSError:
        names = []
    days = sorted(n[:10] for n in names if len(n) == 16 and n[4] == "-" and n[7] == "-" and n[10:] == ".jsonl" and
                  os.path.isfile(os.path.join(items_dir, n)))
    latest = {}
    seq = 0
    next_files = {}
    for day in days:
        path = os.path.join(items_dir, day + ".jsonl")
        try:
            st = os.stat(path)
        except OSError:
            continue
        off = 0
        if o.cursor:
            files = cursor["files"]
            f = files.get(day)
            fi = f.get("ino", -1) if isinstance(f, dict) else None
            fo = f.get("off", 0) if isinstance(f, dict) else 0
            if isinstance(f, dict) and fi == st.st_ino and fo <= st.st_size:
                off = fo
            elif day < first_day and day not in files:
                off = st.st_size
        elif day < first_day:
            continue
        end = off
        if off < st.st_size:
            with open(path, "rb") as fh:
                fh.seek(off)
                data = fh.read()
            p = off
            parts = data.split(b"\n")
            for raw in parts[:-1]:   # the last part has no newline: the writer is still writing it
                p += len(raw) + 1
                end = p
                if not raw:
                    continue
                try:
                    item = json.loads(raw.decode("utf-8"))
                except ValueError:
                    continue
                if not isinstance(item, dict) or not isinstance(item.get("id"), str):
                    continue
                latest[item["id"]] = (seq, raw, item.get("time") if isinstance(item.get("time"), str) else "", item)
                seq += 1
        if o.cursor:
            next_files[day] = {"ino": st.st_ino, "off": end}
    since_iso = _iso_floor(since)
    by_time = not o.cursor or not have_cursor or bool(o.since) or bool(o.hours)

    def any_in(i, key, want, up):
        if not want:
            return True
        v = i.get(key)
        if not isinstance(v, list):
            return False
        return any(isinstance(x, str) and (upper(x) if up else x) in want for x in v)

    picked = []
    for s in sorted(latest.values(), key=lambda s: s[0]):
        i = s[3]
        if by_time and s[2] < since_iso:
            continue
        if not any_in(i, "symbols", symbols, True) or not any_in(i, "apis", apis, False):
            continue
        if kinds and (i.get("kind") if isinstance(i.get("kind"), str) else "") not in kinds:
            continue
        picked.append(s)
    picked.sort(key=lambda s: s[2])
    if limit > 0 and len(picked) > limit:
        picked = picked[len(picked) - limit:]
    try:
        for s in picked:
            out.write(s[1] + b"\n")
        out.flush()
    except OSError:
        return 1, ""
    if o.cursor:
        cursor["files"] = next_files
        cursor["updated"] = _iso_floor(now)
        ok, why = json_io.atomic_write(o.cursor, json.dumps(cursor, indent=1, ensure_ascii=False) + "\n")
        if not ok:
            return 1, "cursor not written: " + why
    return 0, ""


def feed_main(args, out=None, err=None, now=None):
    """`news feed ARGS`: the exit code. out: a binary stream (stdout's buffer by default)."""
    out = out or sys.stdout.buffer
    err = err or sys.stderr
    o, e = parse_feed_args(args)
    if o is None:
        err.write("usage: osa_news.sh feed ...\nosa_news feed: error: " + e + "\n")
        return 2
    prod_root = json_io.data_root()
    if not prod_root:
        err.write("news feed: $OSA_PUBLIC_DATA is not set (the twin never guesses its data root)\n")
        return 1
    if now is None:
        now = _time.time()
    rc, e = run_feed(prod_root + "/news/items", o, now, out)
    if rc == 2:
        err.write("usage: osa_news.sh feed ...\nosa_news feed: error: " + e + "\n")
        return 2
    if rc != 0:
        err.write("osa_news feed: " + (e or "output failed") + "\n")
    return rc
