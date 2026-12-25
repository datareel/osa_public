# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The SIP trader's bar caches (OTT reads them; old_osa's format):
  var/osa_sip/cache/mtf/<day>/<SYM>.json  the 3 weekdays before day: 1 minute records (04:00 ET of the first to 00:00 today, raw)
  var/osa_sip/cache/htf/<day>/<SYM>.json  {"daily": 1Day records from today-430, "m60": 1Hour records from today-95} (split)
Records are the provider's, as given. A file is written once a day (mtf) or again when older than htf_refresh_sec (htf)."""
import os

from osa.calendar import market as cal
from osa.core import json_io

from .bars import MINUTE, day_iso, today_et
from .fetch import BarsQuery, fetch_bars
from .pyjson import py_dumps


def prior_weekdays(day, n=3):
    """The n weekdays before day (holidays included), oldest first."""
    out, d = [], day - 1
    while len(out) < n:
        if cal.weekday(cal.civil_from_days(d)) not in (0, 6):
            out.append(d)
        d -= 1
    return sorted(out)


def mtf_path(out_root, day, sym):
    return os.path.join(out_root, "var/osa_sip/cache/mtf", day_iso(day), sym + ".json")


def htf_path(out_root, day, sym):
    return os.path.join(out_root, "var/osa_sip/cache/htf", day_iso(day), sym + ".json")


def mtf_text(records):
    return py_dumps(list(records))


def htf_text(daily, m60):
    return py_dumps({"daily": list(daily), "m60": list(m60)})


class SipCacheReport:
    def __init__(self):
        self.mtf = self.htf = self.requests = self.failed = 0
        self.error = ""


def _records_of(bars, sym):
    return [b.rec for b in bars.get(sym, [])]


def _file_fresh(path, now, refresh_sec):
    try:
        st = os.stat(path)
    except OSError:
        return False
    return refresh_sec <= 0 or now - int(st.st_mtime) <= refresh_sec


def _raw_query(symbols, tf, start, end, adj):
    return BarsQuery(symbols=symbols, timeframe=tf, start=start, end=end, adjustment=adj, frame=MINUTE, lo=0, hi=1440,
                     volume_int=False)


def _answered(asked, r):
    if r.failed:
        return []
    return [s for s in asked if s not in r.invalid]


def sip_cache_poll(f, chain, out_root, symbols, now, htf_refresh_sec):
    rep = SipCacheReport()
    today = today_et(now)

    def note(r):
        rep.requests += r.requests
        rep.failed += r.failed
        if r.error:
            rep.error = r.error

    need_m = [s for s in symbols if not _file_fresh(mtf_path(out_root, today, s), now, 0)]
    need_h = sorted(s for s in symbols if not _file_fresh(htf_path(out_root, today, s), now, htf_refresh_sec))
    pd = prior_weekdays(today)
    m_start = cal.from_et(cal.civil_from_days(pd[0]), 240)
    m_end = cal.from_et(cal.civil_from_days(today), 0)
    for i in range(0, len(need_m), 100):
        part = need_m[i:i + 100]
        r = fetch_bars(f, chain, _raw_query(part, "1Min", m_start, m_end, "raw"))
        note(r)
        for s in _answered(part, r):
            if json_io.atomic_write(mtf_path(out_root, today, s), mtf_text(_records_of(r.bars, s)))[0]:
                rep.mtf += 1
    h_end = cal.from_et(cal.civil_from_days(today + 1), 0)
    for i in range(0, len(need_h), 100):
        part = need_h[i:i + 100]
        rd = fetch_bars(f, chain, _raw_query(part, "1Day", cal.from_et(cal.civil_from_days(today - 430), 0), h_end, "split"))
        note(rd)
        if rd.failed:
            continue
        rh = fetch_bars(f, chain, _raw_query(part, "1Hour", cal.from_et(cal.civil_from_days(today - 95), 0), h_end, "split"))
        note(rh)
        for s in _answered(_answered(part, rd), rh):
            if json_io.atomic_write(htf_path(out_root, today, s), htf_text(_records_of(rd.bars, s), _records_of(rh.bars, s)))[0]:
                rep.htf += 1
    return rep
