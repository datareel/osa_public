# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""contract: the news files the options and trading-tool projects read today, written in the same paths (relative to
the data root), fields and line format, into the staging root (the output root module), never into the stock
project's own data folder.

  db/news/store/<day>/news.jsonl      the store lines, byte for byte the day files
  news/watch.json                     {"updated", "host", "symbols": {SYM: {"tier", "sources", "polled"}}}, compact
  news/bus/events.jsonl, news/bus/wake  {"id", "time", "ts", "kind", "symbols", "rating", "title", "source", "by"},
                                      Python json.dumps lines
  var/osa_news_manager/cpp_alert_feed_nasdaq_halts.json  {"at", "local", "reason"}"""
import json
import os

from osa.calendar import market as cal
from osa.core import json_io
from osa.core.output_root import read_output_root
from osa.data.news.item import et_day, from_line, iso_utc, py_dumps, py_float
from osa.data.news.source import MARKET_WIDE, load_status
from osa.data.news.sources import make_source, source_names


def staging_root(prod_data):
    """the output root (the staging root until the takeover hands the root over)"""
    return read_output_root(prod_data).root


def bus_line(id_, time_text, ts, kind, symbols, rating, title, source, by):
    """one bus line (no newline): Python json.dumps defaults"""
    return py_dumps({"id": id_, "time": time_text, "ts": float(ts), "kind": kind, "symbols": list(symbols),
                     "rating": rating, "title": title, "source": source, "by": by})


def wake_text(ts, id_, kind, symbols):
    return py_dumps({"time": float(ts), "id": id_, "kind": kind, "symbols": list(symbols)})


def halts_alert_text(at, local, reason):
    """json.dumps(indent=1), no newline at the end"""
    return '{\n "at": ' + py_float(at) + ',\n "local": ' + json.dumps(local) + ',\n "reason": ' + json.dumps(reason) + "\n}"


class ExportReport:
    def __init__(self):
        self.days = self.lines = self.bus_events = 0
        self.watch = self.halts_alert = False
        self.error = ""


_STRONG = {"explode", "up_lot", "down_lot", "dumped"}


def strong_rating(r):
    """explode, up_lot, down_lot, dumped: it goes on the bus"""
    return r in _STRONG
_seq = [0]


def export_contract(prod_data, staging, watch_file, now, host=""):
    """One export at a time (the minute's check and the live stream both export, A484; each reads and moves the
    cursor): _export_locked under the staging root's .osa_export/export lock."""
    box = []
    ok, why = json_io.with_lock(staging + "/.osa_export/export", lambda: box.append(_export_locked(prod_data, staging,
                                                                                              watch_file, now, host)))
    if not ok:
        rep = ExportReport()
        rep.error = why
        return rep
    return box[0]


def _export_locked(prod_data, staging, watch_file, now, host=""):
    """Bring the staging root up to date at now: the day files' new lines, the bus events of the new strong items
    (explode / up_lot / down_lot / dumped, at most 3 symbols, published in the last 6 h, once per symbol, rule and
    rating a day), watch.json from watch_file, the halts alert when the halts source failed its
    alert_after_failures polls in a row in a market session."""
    rep = ExportReport()
    state_dir = staging + "/.osa_export"
    cursor, _ = json_io.read_json(state_dir + "/cursor.json")
    if not isinstance(cursor, dict):
        cursor = {}
    today = et_day(now)
    sent, _ = json_io.read_json(state_dir + "/bus_sent.json")
    if not isinstance(sent, dict) or sent.get("day", "") != today or not isinstance(sent.get("keys"), list):
        sent = {"day": today, "keys": []}
    sent_keys = {k for k in sent["keys"] if isinstance(k, str)}

    # 1. the day files: the complete lines appended since the last export, byte for byte
    days = []
    try:
        for n in os.listdir(prod_data + "/news/items"):
            if len(n) == 16 and n[10:] == ".jsonl":
                days.append(n[:10])
    except OSError:
        pass
    fresh = []
    for day in sorted(days):
        off = cursor.get(day, 0) if isinstance(cursor.get(day), int) else 0
        try:
            if off > 0 and os.path.getsize(prod_data + "/news/items/" + day + ".jsonl") == off:
                continue   # nothing new in this day
        except OSError:
            pass
        try:
            with open(prod_data + "/news/items/" + day + ".jsonl", "rb") as fh:
                data = fh.read()
        except OSError:
            continue
        if off > len(data):
            off = 0   # the file was replaced: copy it again from its start
        end = data.rfind(b"\n")
        if end < 0 or end + 1 <= off:
            continue
        chunk = data[off:end + 1].decode("utf-8", "surrogateescape")
        ok, why = json_io.locked_read_append(staging + "/db/news/store/" + day + "/news.jsonl", json_io.FileMark(),
                                             lambda tail, reset: chunk)
        if not ok:
            rep.error = why
            continue
        cursor[day] = end + 1
        rep.days += 1
        for line in chunk.split("\n")[:-1]:
            it = from_line(line)
            if it is not None:
                rep.lines += 1
                fresh.append(it)

    # 2. the bus: strong new items, once per symbol, rule and rating a day
    last_id, last_kind, last_syms = "", "", []
    lines = []
    for it in fresh:
        if not strong_rating(it.rating) or len(it.symbols) > 3 or now - it.time > 6 * 3600:
            continue
        for sym in it.symbols:
            key = sym + "|" + it.rating_rule + "|" + it.rating
            if key in sent_keys:
                continue
            sent_keys.add(key)
            sent["keys"].append(key)
            id_ = "%d-%d-%d" % (now * 1000, os.getpid(), _seq[0])
            _seq[0] += 1
            kind = "halt" if it.kind == "halt" else "news"
            lines.append(bus_line(id_, iso_utc(now), float(now), kind, [sym], it.rating, it.title[:300],
                                  py_dumps(it.apis), "osa_news") + "\n")
            rep.bus_events += 1
            last_id, last_kind, last_syms = id_, kind, [sym]
    if lines:
        text = "".join(lines)
        json_io.locked_read_append(staging + "/news/bus/events.jsonl", json_io.FileMark(), lambda tail, reset: text)
        json_io.atomic_write(staging + "/news/bus/wake", wake_text(float(now), last_id, last_kind, last_syms))

    # 3. watch.json: the symbols the per-symbol and batch sources ask about, and when they last asked
    w, _ = json_io.read_json(watch_file) if watch_file else (None, "")
    if isinstance(w, dict) and isinstance(w.get("symbols"), dict):
        polled = 0
        for name in source_names():
            src = make_source(name)
            if src is not None and src.kind() != MARKET_WIDE:
                polled = max(polled, load_status(prod_data, name).last_try)
        if not host:
            host = os.uname().nodename
        syms = {}
        for k in sorted(w["symbols"]):
            v = w["symbols"][k]
            v = v if isinstance(v, dict) else {}
            tier = v.get("tier", 9)
            src = json.loads(json.dumps(v["sources"], sort_keys=True)) if "sources" in v else []
            syms[k] = {"tier": tier, "sources": src, "polled": float(polled)}
        out = {"updated": float(now), "host": host, "symbols": syms}
        rep.watch = json_io.atomic_write(staging + "/news/watch.json", json.dumps(out, separators=(",", ":")))[0]

    # 4. the halts alert: the halts source failed its polls in a row in a market session
    hs = load_status(prod_data, "nasdaq_halts")
    halts = make_source("nasdaq_halts")
    if (halts is not None and hs.failures_in_row >= halts.settings.alert_after_failures and
            cal.session_at(now) != cal.Session.Closed and hs.last_error_at >= now - 600):
        reason = "the news feed nasdaq_halts failed %d polls in a row in market hours: %s" % (hs.failures_in_row,
                                                                                            hs.last_error)
        rep.halts_alert = json_io.atomic_write(staging + "/var/osa_news_manager/cpp_alert_feed_nasdaq_halts.json",
                                               halts_alert_text(float(now), cal.et_iso(now), reason))[0]

    json_io.atomic_write(state_dir + "/cursor.json", json_io.dump1(cursor) + "\n")
    json_io.atomic_write(state_dir + "/bus_sent.json", json_io.dump1(sent) + "\n")
    return rep
