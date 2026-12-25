# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""sec_tickers: the refresh of the SEC's CIK -> ticker table, <data root>/news/sec/company_tickers.json, that the sec
news source and the e-mail source's listed tickers read (the engine's news_sec_tickers.h, CHANGELOG A112).

One GET of the company tickers file (the provider tag sec_files:, the sec source's User-Agent from the key record
news/sec) when the file is older than max_age_sec (default 20 h). The answer replaces the file only when it is JSON
with at least min_rows rows of {cik_str, ticker}; otherwise the old file stays and the run fails. In the twin the
fetcher is a recorded or scripted one: nothing leaves the machine."""
import json
import os

from osa.core import json_io
from osa.data.news.source import Request


class SecTickersRefresh:
    def __init__(self):
        self.fresh = False     # the file was new enough: nothing asked
        self.fetched = False   # a request was sent
        self.written = False   # the file was replaced
        self.status = 0
        self.rows = 0          # the rows of the answer (written) or of the file kept (fresh)
        self.error = ""


def sec_tickers_path(prod_data):
    return prod_data + "/news/sec/company_tickers.json"


def sec_tickers_request():
    r = Request(source="sec", label="sec_company_tickers", url="sec_files:/files/company_tickers.json",
                headers=[("User-Agent", "{key:user_agent}"), ("Accept", "application/json")], key_record="news/sec")
    r.timeout_sec = 60
    return r


def sec_tickers_rows(text):
    """the {cik_str, ticker} rows of a company_tickers.json text (object of rows or array); 0 when not JSON"""
    try:
        doc = json.loads(text)
    except (ValueError, TypeError):
        return 0

    def row(r):
        if not isinstance(r, dict) or "cik_str" not in r or not isinstance(r.get("ticker"), str):
            return False
        c = r["cik_str"]
        return isinstance(c, str) or (isinstance(c, (int, float)) and not isinstance(c, bool))
    if isinstance(doc, dict):
        return sum(1 for v in doc.values() if row(v))
    if isinstance(doc, list):
        return sum(1 for v in doc if row(v))
    return 0


def refresh_sec_tickers(f, prod_data, now, max_age_sec=20 * 3600, min_rows=5000, force=False):
    rep = SecTickersRefresh()
    path = sec_tickers_path(prod_data)
    if not force:
        try:
            mtime = int(os.stat(path).st_mtime)
        except OSError:
            mtime = None
        if mtime is not None and now - mtime < max_age_sec:
            text = json_io.read_text(path)
            if text is not None:
                rep.rows = sec_tickers_rows(text)
                if rep.rows >= min_rows:
                    rep.fresh = True
                    return rep
    rep.rows = 0
    rep.fetched = True
    r = f.get(sec_tickers_request())
    rep.status = r.status
    if r.status != 200:
        rep.error = "HTTP " + str(r.status) + (": " + r.error[:200] if r.error else "")
        return rep
    rep.rows = sec_tickers_rows(r.body)
    if rep.rows < min_rows:
        rep.error = ("the answer has %d ticker rows (fewer than %d): the old table is kept" % (rep.rows, min_rows))
        return rep
    ok, why = json_io.atomic_write(path, r.body)
    rep.written = ok
    if not ok:
        rep.error = "not written: " + str(why)
    return rep
