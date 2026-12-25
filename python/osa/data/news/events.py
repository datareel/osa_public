# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""events: the two kinds of bus event that are not made from a news item (the engine's news_events.h, CHANGELOG
A475; the same files and line format):

  macro_due    the macro calendar's releases (CPI, PPI, jobs, Fed) at their time, each once: kind "macro"
  send_event   what the owner types: kind manual (or any word), with or without symbols, to every core

The bus only delivers. An event is information for the cores that wake on it, never a rule or a refusal."""
import json
import os
import sys
import time as _time

from osa.calendar import market as cal
from osa.core import json_io
from osa.data.lists import picks as lpicks
from osa.data.news.contract import bus_line, staging_root, wake_text
from osa.data.news.item import iso_utc


class BusEvent:
    def __init__(self, kind="manual", symbols=None, rating="", title="", source="owner", by="owner"):
        self.kind = kind
        self.symbols = list(symbols or [])
        self.rating, self.title, self.source, self.by = rating, title, source, by


_seq = [0]


def send_event(root, e, now):
    """one line on <root>/news/bus/events.jsonl, then the wake file: (the event's id, "") or ("", why)"""
    id_ = "%d-%d-e%d" % (int(now) * 1000, os.getpid(), _seq[0])
    _seq[0] += 1
    line = bus_line(id_, iso_utc(int(now)), float(int(now)), e.kind, e.symbols, e.rating, e.title, e.source, e.by)
    ok, why = json_io.locked_read_append(root + "/news/bus/events.jsonl", json_io.FileMark(),
                                         lambda tail, reset: line + "\n")
    if not ok:
        return "", why
    json_io.atomic_write(root + "/news/bus/wake", wake_text(float(int(now)), id_, e.kind, e.symbols))
    return id_, ""


def macro_due(root, all_events, now, window_min=10):
    """Sends every event whose time passed less than window_min ago and that was not sent yet (state
    <root>/news/bus/macro_sent.json, 60 days kept, saved after each event). Returns the titles sent."""
    out = []
    path = root + "/news/bus/macro_sent.json"
    sent, loaded = {}, False
    for e in all_events:
        if now < e.at or now >= e.at + window_min * 60:
            continue
        if not loaded:
            sent, _ = json_io.read_json(path)
            if not isinstance(sent, dict):
                sent = {}
            loaded = True
        key = e.date + " " + e.name
        if key in sent:
            continue
        b = BusEvent(kind="macro", title=e.name + " released " + e.time + " ET", source="macro_calendar",
                     by="osa_news")
        id_, _ = send_event(root, b, now)
        if not id_:
            continue   # the next minute tries again
        sent[key] = id_
        oldest = cal.iso(cal.to_et(int(now) - 60 * 86400).date)
        sent = {k: v for k, v in sent.items() if not k[:10] < oldest}
        json_io.atomic_write(path, json_io.dump1(sent) + "\n")
        out.append(b.title)
    return out


def _usage(err):
    err.write('usage: osa_services news event --text "what happened" [--symbols A,B] [--kind manual|misc|macro|news|halt|...]\n'
              "                            [--rating up_lot|down_lot|...] [--no-pick]\n"
              "       osa_services news event list [--day YYYY-MM-DD]\n")
    return 64


def _list_events(root, day, out):
    t = json_io.read_text(root + "/news/bus/events.jsonl") or ""
    for line in t.split("\n"):
        try:
            j = json.loads(line)
        except ValueError:
            continue
        ts = j.get("ts") if isinstance(j, dict) else None
        if not isinstance(ts, (int, float)) or isinstance(ts, bool):
            continue
        e = cal.to_et(int(ts))
        if cal.iso(e.date) != day:
            continue

        def s(k):
            v = j.get(k)
            return v if isinstance(v, str) else ""
        syms = " ".join(x for x in j.get("symbols") or [] if isinstance(x, str)) if isinstance(j.get("symbols"), list) else ""
        out.write(cal.hhmm(e.minute) + "  " + s("kind") + "  " + (syms or "-") + "  " + s("rating") + "  " +
                  s("title")[:100] + "\n")
    return 0


def event_main(argv, out=None, err=None, now=None):
    """`osa_services news event --text "..." [--symbols A,B] [--kind K] [--rating R] [--no-pick] | event list [--day D]`"""
    out, err = out or sys.stdout, err or sys.stderr
    prod_root = json_io.data_root()
    if not prod_root:
        err.write("osa_services news event: $OSA_PUBLIC_DATA is not set (the twin never guesses its data root)\n")
        return 2
    root = staging_root(prod_root)
    now = int(_time.time()) if now is None else int(now)
    e = BusEvent()
    pick, lst = True, False
    day, symbols = cal.iso(cal.to_et(now).date), ""
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "list" and i == 0:
            lst = True
        elif a == "--no-pick":
            pick = False
        elif i + 1 >= len(argv):
            return _usage(err)
        elif a == "--text":
            i += 1
            e.title = argv[i]
        elif a in ("--symbols", "--symbol"):
            i += 1
            symbols += argv[i] + ","
        elif a == "--kind":
            i += 1
            e.kind = argv[i]
        elif a == "--rating":
            i += 1
            e.rating = argv[i]
        elif a == "--day":
            i += 1
            day = argv[i]
        else:
            return _usage(err)
        i += 1
    if lst:
        return _list_events(root, day, out)
    if not e.title.strip(" \t\r\n") or not e.kind.strip(" \t\r\n"):
        return _usage(err)
    e.kind = "".join(c.lower() if "A" <= c <= "Z" else c for c in e.kind)
    for w in symbols.split(","):
        if not w.strip(" \t\r\n"):
            continue
        try:
            w = lpicks.normalize_ticker(w)
        except lpicks.PickError as x:
            err.write("osa_services news event: " + str(x) + "\n")
            return 64
        if w not in e.symbols:
            e.symbols.append(w)
    id_, why = send_event(root, e, now)
    if not id_:
        err.write("osa_services news event: not sent: " + why + "\n")
        return 1
    out.write("event " + id_ + " sent to every core: " + e.kind + ": " + e.title + "\n")
    if not e.symbols or not pick:
        return 0
    try:   # the next SIP run analyzes them, as the old OSA's did
        t = lpicks.naive_of(now)
        lpicks.append(root + "/picks", [lpicks.hot_pick(s, "event: " + e.title, "event", t) for s in e.symbols], t)
        out.write("picked for the day:" + "".join(" " + s for s in e.symbols) + "\n")
    except Exception as x:
        err.write("osa_services news event: sent, but no pick was added: " + str(x) + "\n")
        return 1
    return 0
