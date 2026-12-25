# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""gainers: the session gainers files from a recorded scan, and the fast gainers pass (new big movers since the
last full run wake a run). No feed call is made here: osa_prod makes none of its own until it owns the feeds
(etc/feeds_owner.json); the recorded source replays a scan the producer recorded (its alpaca_scan.json)."""
import os
import time

from osa.data.provider_chain import FEEDS_HELD, read_feeds_owner
from osa.data.sip.base import (ascii_upper, et_local, get, is_num, jdump, py_dumps, py_round, read_json, session_phase,
                                truthy, write_file)


# ---------------- sources ----------------

def osa_owns_feeds(prod_data):
    """(True, why) only when osa_prod owns the feeds (etc/feeds_owner.json)"""
    if not prod_data:
        return False, "no $OSA_PUBLIC_DATA"
    o = read_feeds_owner(prod_data)
    if not o.osa():
        return False, FEEDS_HELD + ("" if not o.error else "; " + o.error)
    return True, "feeds_owner.json: osa_prod"


class ScanAnswer:
    def __init__(self):
        self.rows = []
        self.error = ""
        self.none = False


class DisabledScan:
    """The default: no request is made"""

    def __init__(self, why):
        self.why = why

    def scan(self):
        a = ScanAnswer()
        a.error = "no live scan in osa_prod (" + self.why + ")"
        return a


class RecordedScan:
    """A recorded scan: {"seen": [rows], "error": ""}"""

    def __init__(self, path):
        self.path = path

    def scan(self):
        a = ScanAnswer()
        d, e = read_json(self.path)
        if not isinstance(d, dict):
            a.none = True
            a.error = e
            return a
        if isinstance(d.get("error"), str) and d["error"]:
            a.error = d["error"]
            return a
        if isinstance(d.get("seen"), list):
            a.rows = [r for r in d["seen"] if isinstance(r, dict)]
        return a


# ---------------- the gainers files ----------------

def scan_failed(scan):
    if not isinstance(scan, dict):
        return True
    if "error" not in scan or scan["error"] is None:
        return False
    e = scan["error"]
    if isinstance(e, bool):
        return e
    if isinstance(e, str):
        return bool(e.strip(" \t\r\n"))
    return True


def utc_iso(t):
    g = time.gmtime(int(t))
    return time.strftime("%Y-%m-%dT%H:%M:%S+00:00", g)


# 12/24: the first pass of the day (04:00) ran beside the day's first gainers scan; the first 10 minutes of the
# pre-market wait for it (before_first_input), a stale scan after them is a failure
FIRST_SCAN_GRACE_MIN = 10

_KEYS = ("Ticker", "Company", "Price", "Change", "Dollar_Volume", "Spread_Pct", "Exchange", "Passed")


def write_gainers(data_root, scan, phase, run_now_iso, min_dollar_volume, now_utc):
    """The gainers files from a recorded scan, under data_root: the files written (relative), [] when the scan
    failed or saw nothing (the old file is left)."""
    out = []
    if scan_failed(scan):
        return out
    seen = "seen" in scan and truthy(scan["seen"])
    losers = "losers" in scan and truthy(scan["losers"])
    if not seen and not losers:
        return out
    rows = []
    if seen and isinstance(scan["seen"], list):
        for r in scan["seen"]:
            if not isinstance(r, dict):
                continue
            o = {k: r[k] for k in _KEYS if k in r}
            for k, v in r.items():
                if k not in _KEYS:
                    o[k] = v
            rows.append(o)
    sc = scan.get("scanned")
    scanned = int(float(sc)) if is_num(sc) else 0
    session = "overnight" if phase in ("closed", "") else phase
    local = run_now_iso[:19]
    if len(local) > 10:
        local = local[:10] + " " + local[11:]
    doc = {"at": utc_iso(now_utc), "local": local, "phase": phase, "scanned": scanned,
           "min_dollar_volume": min_dollar_volume, "rows": rows}
    rel = "screeners/sip/gainers/alpaca_gainers.json"
    if write_file(data_root + "/" + rel, py_dumps(doc)):
        out.append(rel)
    day = dict(doc)
    day["session"] = session
    day["side"] = "gainers"
    hist = "screeners/sip/gainers/history/" + run_now_iso[:10] + "/alpaca_gainers_" + session + ".json"
    if write_file(data_root + "/" + hist, py_dumps(day)):
        out.append(hist)
    return out


_LOSER_KEYS = ("Rank", "Ticker", "Company", "Price", "Change", "Reference_Close", "Volume", "Dollar_Volume",
               "Spread_Pct", "Exchange", "Passed")


def write_losers(data_root, scan, phase, run_now_iso, min_dollar_volume, now_utc):
    """A445: screeners/sip/losers/alpaca_losers_<session>.json and its day history copy, the day's biggest
    decliners of the same scan, each with its toxicity score. The files written (relative)."""
    from osa.data.sip.outputs import tox_score
    out = []
    if scan_failed(scan) or not isinstance(scan.get("losers"), list) or not scan["losers"]:
        return out
    session = "overnight" if phase in ("closed", "") else phase
    rows = []
    for r in scan["losers"]:
        if not isinstance(r, dict):
            continue
        o = {k: r[k] for k in _LOSER_KEYS if k in r}
        for k, v in r.items():
            if k not in o:
                o[k] = v
        o["Toxicity"] = tox_score(dict(r), "")[0]
        o["Session"] = session
        rows.append(o)
    local = run_now_iso[:19]
    if len(local) > 10:
        local = local[:10] + " " + local[11:]
    sc = scan.get("scanned")
    doc = {"at": utc_iso(now_utc), "local": local, "phase": phase, "session": session, "side": "losers",
           "scanned": int(float(sc)) if is_num(sc) else 0, "min_dollar_volume": min_dollar_volume, "rows": rows}
    name = "alpaca_losers_" + session + ".json"
    text = py_dumps(doc)
    for rel in ("screeners/sip/losers/" + name, "screeners/sip/losers/history/" + run_now_iso[:10] + "/" + name):
        if write_file(data_root + "/" + rel, text):
            out.append(rel)
    return out


# ---------------- the fast gainers pass ----------------

def ticker_text(v):
    return v if isinstance(v, str) else jdump(v)


def last_driver_run(driver_dir):
    """(stamp, analyzed symbols) of the newest of the 20 newest run folders that got to its lists: a osa_prod folder with
    gather.json and no error in it (the symbols are inputs/inputs.json's keys), or an old_osa one (out/ and
    symbols_1d.txt, plus those keys). A446: on osa_prod's own folders the last run was always "" before"""
    try:
        stamps = sorted((e for e in os.listdir(driver_dir) if os.path.isdir(os.path.join(driver_dir, e))),
                        reverse=True)[:20]
    except OSError:
        return "", set()
    for s in stamps:
        d = os.path.join(driver_dir, s)
        done, _ = read_json(os.path.join(d, "gather.json"))
        osa_run = isinstance(done, dict) and "error" not in done
        if not osa_run and (not os.path.exists(os.path.join(d, "out")) or
                           not os.path.exists(os.path.join(d, "symbols_1d.txt"))):
            continue
        out = set()
        try:
            with open(os.path.join(d, "symbols_1d.txt"), encoding="utf-8", errors="surrogateescape") as fh:
                for line in fh:
                    t = line.strip(" \t\r\n")
                    if t:
                        out.add(ascii_upper(t))
        except OSError:
            pass
        inp, _ = read_json(os.path.join(d, "inputs", "inputs.json"))
        if isinstance(inp, dict):
            out.update(ascii_upper(k) for k in inp)
        return s, out
    return "", set()


def new_gainers(rows, analyzed, woken, top, min_move):
    """biggest move first (ties by ticker), the top N, then the ones up >= min_move that are new"""
    ranked = [r for r in rows if truthy(get(r, "Ticker")) and is_num(get(r, "Change"))]
    ranked.sort(key=lambda r: (-float(r["Change"]), ticker_text(r["Ticker"])))
    ranked = ranked[:max(0, top)]
    out = []
    for r in ranked:
        t = ascii_upper(ticker_text(r["Ticker"]))
        if float(r["Change"]) >= min_move and t not in analyzed and t not in woken:
            out.append(r)
    return out


class FastGainersPass:
    def __init__(self, driver_dir="", out="", now_utc=0, top=40, min_move=0.10, log=None):
        self.driver_dir, self.out, self.now_utc = driver_dir, out, now_utc
        self.top, self.min_move = top, min_move
        self.log = log or (lambda level, line: None)


def fast_gainers_pass(p, scan):
    """One pass: (state written, ok); ok False (state.json says why) when the scan failed."""
    t0 = time.monotonic()

    def took():
        return py_round(time.monotonic() - t0, 2)
    local = et_local(p.now_utc)
    phase = session_phase(local[:10] + "T" + local[11:])
    key = local[:10] + " " + phase
    at = utc_iso(p.now_utc)
    state, _ = read_json(p.out + "/state.json")
    if not isinstance(state, dict):
        state = {}
    woken_all = {}
    if isinstance(state.get("woken"), dict):
        for k, v in state["woken"].items():
            if k[:10] == key[:10]:
                woken_all[k] = v
    woken = set()
    if isinstance(woken_all.get(key), list):
        woken = set(ticker_text(x) for x in woken_all[key])
    lr_stamp, lr_set = last_driver_run(p.driver_dir)
    sa = scan.scan()
    error = "no scan answer" if sa.none else sa.error
    if error:
        p.log("ERROR", "fast gainers (" + phase + "): the gainers scan failed: " + error)
        failed = {k: v for k, v in state.items() if k != "woken"}
        failed["at"] = at
        failed["local"] = local
        failed["phase"] = phase
        failed["ok"] = False
        failed["error"] = error[:300]
        failed["seconds"] = took()
        failed["woken"] = woken_all
        write_file(p.out + "/state.json", py_dumps(failed, 1))
        return failed, False
    fresh = new_gainers(sa.rows, lr_set, woken, p.top, p.min_move)
    names = [ascii_upper(ticker_text(r["Ticker"])) for r in fresh]
    doc = {"at": at, "local": local, "phase": phase, "last_run": lr_stamp, "scanned_rows": len(sa.rows),
           "top": p.top, "min_move": p.min_move, "new": names, "seconds": took(), "ok": True, "error": "",
           "last_ok": at}
    if names:
        woken_all[key] = sorted(woken | set(names))
        wake = dict(doc)
        wake["rows"] = [{"Ticker": r["Ticker"], "Change": r["Change"], "Price": get(r, "Price"),
                         "Dollar_Volume": get(r, "Dollar_Volume")} for r in fresh]
        write_file(p.out + "/wake.json", py_dumps(wake, 1))
        p.log("INFO", "fast gainers (%s): %d new gainer(s) since run %s, waking a full run" %
              (phase, len(names), lr_stamp or "-"))
    else:
        p.log("INFO", "fast gainers (" + phase + "): no new gainer since run " + (lr_stamp or "-"))
    st = dict(doc)
    st["woken"] = woken_all
    write_file(p.out + "/state.json", py_dumps(st, 1))
    return st, True
