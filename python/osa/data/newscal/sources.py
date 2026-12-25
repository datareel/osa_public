# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The calendar's sources: the official US schedules and the company events of the calendar API. Each parser takes
the page / answer and returns entries (dicts, see entries.py).

In this twin a source never fetches: `fetch` asks an `http` object for a request (a path and its parameters, never a
host) and the only such object here reads recorded answers from a folder (cli.ReplayHttp). The sources:

  fomc              the Federal Reserve's FOMC calendar page     decisions (2:00 PM ET on the last day of the meeting;
                                                                 * = with projections) and minutes
  bea               BEA's release schedule page                  BEA releases (GDP, Personal Income and Outlays, ...)
  census            Census's economic indicator calendar page    Census indicators (date, time, period)
  finnhub           the calendar API's earnings calendar         earnings (date, bmo / amc, EPS and revenue estimate
                                                                 and actual); key record news/finnhub
  finnhub_economic  the calendar API's economic calendar         indicators with time, impact, estimate, prev, actual:
                                                                 a premium plan; a 403 is "not on plan"
  bls_file          <calendar>/inputs/bls*.ics | <release>.htm   BLS's schedule as saved by a person: read from disk
  fred              FRED release dates and ALFRED vintages       release dates and actuals; key record news/fred
"""
import datetime
import html
import json
import os
import re

from osa.calendar import market as cal

# the requests: a path and parameters only (the recorded answer's name is made of them, cli.answer_key)
FOMC_PATH = "monetarypolicy/fomccalendars.htm"
BEA_PATH = "news/schedule"
CENSUS_PATH = "economic-indicators/calendar-listview.html"
EARNINGS_PATH = "api/v1/calendar/earnings"
ECONOMIC_PATH = "api/v1/calendar/economic"
FRED_PATH = "fred"
EARNINGS_KEY_RECORD, EARNINGS_KEY_FIELD = "news/finnhub", "token"
FRED_KEY_RECORD, FRED_KEY_FIELD = "news/fred", "api_key"
ALL = ("fomc", "bea", "census", "bls_file", "finnhub", "finnhub_economic", "fred")


def calendar_sources():
    return list(ALL)


def chain_source(name):
    """the calendar API sources: run through the provider chain `calendar`"""
    return name in ("finnhub", "finnhub_economic")


def chain_provider_readable(provider):
    return provider == "finnhub"


class HttpError(Exception):
    def __init__(self, msg, status=0):
        Exception.__init__(self, msg)
        self.status = status


class NotOnPlan(Exception):
    """The API answered 403: the key's plan does not include this endpoint."""


MONTHS = {m: i for i, m in enumerate(["january", "february", "march", "april", "may", "june", "july", "august",
                                      "september", "october", "november", "december"], 1)}


def _et(t):
    """UTC datetime -> naive US Eastern datetime (osa.calendar.market)"""
    e = cal.to_et(int(t.timestamp()))
    return datetime.datetime(e.date.y, e.date.m, e.date.d, e.minute // 60, e.minute % 60, e.second)


def _text(fragment):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", fragment))).strip()


def _time(s):
    """'8:30 AM' -> (8, 30); '' -> None"""
    m = re.search(r"(\d{1,2}):(\d{2})\s*([AP])\.?M", s or "", re.I)
    if not m:
        return None
    h, mi = int(m.group(1)) % 12, int(m.group(2))
    if m.group(3).upper() == "P":
        h += 12
    return h, mi


def _date(year, month_name, day):
    m = MONTHS.get(month_name.strip().lower())
    return datetime.date(year, m, day) if m else None


# ---------------------------------------------------------------- the Federal Reserve: FOMC
def parse_fomc(page):
    """Every meeting of every year on the page: the decision at 2:00 PM ET on its last day (high), and the minutes on
    their release date (medium). A meeting of two months ("Apr/May 30-1") ends in the second month."""
    out = []
    for year_m in re.finditer(r"(\d{4}) FOMC Meetings</a></h4>(.*?)(?=\d{4} FOMC Meetings</a></h4>|$)", page, re.S):
        year, body = int(year_m.group(1)), year_m.group(2)
        for row in re.finditer(r'fomc-meeting__month[^>]*>(.*?)</div>\s*<div class="fomc-meeting__date[^>]*>(.*?)</div>'
                               r"(.*?)(?=fomc-meeting__month|$)", body, re.S):
            month, dates, rest = _text(row.group(1)), _text(row.group(2)), row.group(3)
            sep = "*" in dates
            m = re.match(r"(\d{1,2})(?:-(\d{1,2}))?", dates.replace("*", "").strip())
            if not m:
                continue
            last_day = int(m.group(2) or m.group(1))
            last_month = month.split("/")[-1]
            d = _date(year, last_month, last_day)
            if not d:
                continue
            notation = "notation" in _text(rest).lower() or "unscheduled" in month.lower()
            out.append({"kind": "central_bank", "name": "FOMC rate decision" + (" (with projections)" if sep else ""),
                        "agency": "Federal Reserve", "day": d.isoformat(), "time_et": "14:00",
                        "time_firm": "confirmed", "importance": "high", "country": "US", "source": "fomc",
                        "notation_vote": notation})
            rel = re.search(r"Released ([A-Za-z]+) (\d{1,2}), (\d{4})", _text(rest))
            if rel:
                md = _date(int(rel.group(3)), rel.group(1), int(rel.group(2)))
                if md:
                    out.append({"kind": "central_bank",
                                "name": "FOMC minutes (%s %s meeting)" % (month, dates.replace("*", "")),
                                "agency": "Federal Reserve", "day": md.isoformat(), "time_et": "14:00",
                                "time_firm": "confirmed", "importance": "medium", "country": "US", "source": "fomc"})
    return out


# ---------------------------------------------------------------- BEA
def parse_bea(page, today):
    """The release schedule table: date (no year: the table's year, from its header), time, kind (News / Data /
    Visual / Article: articles and visuals left out), title."""
    out = []
    ym = re.search(r"Year (\d{4})", page)
    year = int(ym.group(1)) if ym else today.year
    prev_month = 0
    for row in re.finditer(r'<tr class="scheduled-releases-type-([a-z]+)">(.*?)</tr>', page, re.S):
        kind, body = row.group(1), row.group(2)
        if kind in ("article", "visual"):
            continue
        dm = re.search(r'release-date">([A-Za-z]+) (\d{1,2})<', body)
        tm = re.search(r'text-muted">([^<]*)<', body)
        title = re.search(r"release-title[^>]*>(.*?)</td>", body, re.S)
        if not dm or not title:
            continue
        month = MONTHS.get(dm.group(1).lower(), 0)
        if month < prev_month:                     # the table runs into January of the next year
            year += 1
        prev_month = month
        t = _time(tm.group(1) if tm else "")
        name = _text(title.group(1))
        out.append({"kind": "macro_release", "name": name, "agency": "BEA",
                    "day": datetime.date(year, month, int(dm.group(2))).isoformat(),
                    "time_et": "%02d:%02d" % t if t else "", "time_firm": "confirmed" if t else "date_only",
                    "importance": importance(name), "country": "US", "source": "bea"})
    return out


# ---------------------------------------------------------------- Census
def parse_census(page):
    out = []
    for row in re.finditer(r'<tr height="20">\s*<td height="20">(.*?)</td>\s*<td sorttable_customkey="(\d{12})">'
                           r".*?</td>\s*<td>([^<]*)</td>\s*<td>([^<]*)</td>", page, re.S):
        name, key, t, period = _text(row.group(1)), row.group(2), row.group(3), _text(row.group(4))
        d = datetime.date(int(key[:4]), int(key[4:6]), int(key[6:8]))
        tt = _time(t)
        out.append({"kind": "macro_release", "name": name, "agency": "Census", "day": d.isoformat(),
                    "time_et": "%02d:%02d" % tt if tt else "", "time_firm": "confirmed" if tt else "date_only",
                    "period": period, "importance": importance(name), "country": "US", "source": "census"})
    return out


# ---------------------------------------------------------------- BLS (a saved schedule file, no request)
BLS_PAGES = {"cpi": "Consumer Price Index", "ppi": "Producer Price Index", "empsit": "Employment Situation",
             "jolts": "Job Openings and Labor Turnover Survey", "eci": "Employment Cost Index",
             "prod": "Productivity and Costs", "realer": "Real Earnings", "ximpim": "U.S. Import and Export Price Indexes"}


def _ics_lines(text):
    out = []
    for line in text.replace("\r\n", "\n").split("\n"):
        if line[:1] in (" ", "\t") and out:
            out[-1] += line[1:]                        # a folded line (RFC 5545)
        else:
            out.append(line)
    return out


def parse_bls_ics(text):
    """BLS's calendar file (VEVENTs: SUMMARY = the release, DTSTART in ET (TZID), UTC (Z) or a date only)."""
    out, ev = [], None
    for line in _ics_lines(text):
        if line.startswith("BEGIN:VEVENT"):
            ev = {}
        elif line.startswith("END:VEVENT") and ev is not None:
            name = (ev.get("SUMMARY") or "").replace("\\,", ",").replace("\\;", ";").strip()
            start = ev.get("DTSTART", ("", ""))
            day, hm = _ics_time(*start)
            if name and day:
                period = ""
                m = re.search(r"\s+for\s+(([A-Z][a-z]+\s+)?\d{4}|[A-Z][a-z]+(\s+\d{4})?|(First|Second|Third|Fourth)\s+Quarter\s+\d{4})$", name)
                if m:
                    period, name = m.group(1), name[:m.start()].strip()
                out.append({"kind": "macro_release", "name": name, "agency": "BLS", "day": day,
                            "time_et": hm, "time_firm": "confirmed" if hm else "date_only", "period": period,
                            "importance": importance(name), "country": "US", "source": "bls_file"})
            ev = None
        elif ev is not None and ":" in line:
            head, value = line.split(":", 1)
            key, _, params = head.partition(";")
            ev[key.upper()] = (params, value.strip()) if key.upper() == "DTSTART" else value
    return out


def _ics_time(params, value):
    m = re.match(r"(\d{4})(\d\d)(\d\d)(T(\d\d)(\d\d)\d\d(Z?))?$", value or "")
    if not m:
        return "", ""
    d = datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    if not m.group(4) or "VALUE=DATE" in params.upper() and "DATE-TIME" not in params.upper():
        return d.isoformat(), ""
    t = datetime.datetime(d.year, d.month, d.day, int(m.group(5)), int(m.group(6)))
    if m.group(7):                                     # UTC
        t = _et(t.replace(tzinfo=datetime.timezone.utc))
    return t.date().isoformat(), "%02d:%02d" % (t.hour, t.minute)   # TZID: BLS's times are Eastern


def parse_bls_page(page, release):
    """A release's schedule page: rows of reference month, release date ('Nov. 13, 2026'), release time."""
    out = []
    for row in re.finditer(r"<tr[^>]*>(.*?)</tr>", page, re.S | re.I):
        cells = [_text(c) for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row.group(1), re.S | re.I)]
        if len(cells) < 2:
            continue
        dm = None
        for i, c in enumerate(cells):
            dm = re.match(r"([A-Z][a-z]+)\.?\s+(\d{1,2}),\s+(\d{4})$", c)
            if dm:
                break
        if not dm:
            continue
        mon = dm.group(1).lower()
        mon = next((k for k in MONTHS if k.startswith(mon[:3])), "")
        d = _date(int(dm.group(3)), mon, int(dm.group(2))) if mon else None
        if not d:
            continue
        tt = next((_time(c) for c in cells[i + 1:] if _time(c)), None)
        period = cells[0] if i > 0 else ""
        out.append({"kind": "macro_release", "name": release, "agency": "BLS", "day": d.isoformat(),
                    "time_et": "%02d:%02d" % tt if tt else "", "time_firm": "confirmed" if tt else "date_only",
                    "period": period, "importance": importance(release), "country": "US", "source": "bls_file"})
    return out


def read_bls_files(folder):
    """Every saved BLS schedule in folder: bls*.ics (the calendar file) and <release>.htm(l) pages."""
    out = []
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return out
    for n in names:
        path = os.path.join(folder, n)
        low = n.lower()
        try:
            with open(path, encoding="utf-8", errors="ignore") as h:
                text = h.read()
        except OSError:
            continue
        if low.startswith("bls") and low.endswith(".ics"):
            out += parse_bls_ics(text)
        elif low.endswith((".htm", ".html")) and low.rsplit(".", 1)[0] in BLS_PAGES:
            out += parse_bls_page(text, BLS_PAGES[low.rsplit(".", 1)[0]])
    return out


# ---------------------------------------------------------------- the calendar API: earnings
def _num(v):
    try:
        f = float(v)
        return f if f == f else None
    except (TypeError, ValueError):
        return None


def parse_finnhub_earnings(data):
    """{'earningsCalendar': [{date, hour: bmo|amc|dmh|'', symbol, quarter, year, epsEstimate, epsActual,
    revenueEstimate, revenueActual}]}: one entry each; the estimate is that source's consensus."""
    out = []
    for r in (data or {}).get("earningsCalendar") or []:
        sym, day = (r.get("symbol") or "").strip(), r.get("date") or ""
        if not sym or not re.match(r"\d{4}-\d\d-\d\d$", day):
            continue
        hour = (r.get("hour") or "").lower()
        q = "Q%s %s" % (r.get("quarter"), r.get("year")) if r.get("quarter") else ""
        est, act = _num(r.get("epsEstimate")), _num(r.get("epsActual"))
        out.append({"kind": "earnings", "name": "%s earnings%s" % (sym, (" " + q) if q else ""), "symbol": sym,
                    "day": day, "time_et": {"bmo": "08:00", "amc": "16:05"}.get(hour, ""),
                    "session": {"bmo": "pre", "amc": "post", "dmh": "regular"}.get(hour, ""),
                    "time_firm": "estimated" if hour in ("bmo", "amc") else "date_only",
                    "importance": "medium", "country": "US", "source": "finnhub", "period": q,
                    "consensus": est, "consensus_source": "finnhub" if est is not None else "none",
                    "actual": act, "actual_source": "finnhub" if act is not None else "",
                    "unit": "EPS", "revenue_estimate": _num(r.get("revenueEstimate")),
                    "revenue_actual": _num(r.get("revenueActual"))})
    return out


# ---------------------------------------------------------------- the calendar API: economic calendar (premium)
# A release's primary indicator: its numbers become the release entry's consensus / prior / actual (cross-checked
# against FRED's); scale = FRED's unit / the API's (JOLTS and housing starts: thousands vs millions)
ECONOMIC_PRIMARY = {
    "Consumer Price Index": (("cpi mom", "inflation rate mom"), 1.0),
    "Employment Situation": (("non farm payrolls", "nonfarm payrolls"), 1.0),
    "Producer Price Index": (("ppi mom",), 1.0),
    "Gross Domestic Product": (("gdp growth rate qoq", "gdp growth annualized"), 1.0),
    "Personal Income and Outlays": (("pce price index mom",), 1.0),
    "Advance Monthly Sales for Retail and Food Services": (("retail sales mom",), 1.0),
    "New Residential Construction": (("housing starts",), 1000.0),
    "Job Openings and Labor Turnover Survey": (("jolts job openings",), 1000.0),
}


def finnhub_release_of(event):
    e = re.sub(r"\s+", " ", (event or "").lower()).strip()
    for rel, (names, scale) in ECONOMIC_PRIMARY.items():
        for n in names:
            if e == n or e.startswith(n + " ") or e.startswith(n + "("):
                return rel, scale
    return None, 1.0


def parse_finnhub_economic(data, country="US"):
    """{'economicCalendar': [{actual, country, estimate, event, impact, prev, time (UTC 'YYYY-MM-DD HH:MM:SS'),
    unit}]}: the country's rows. A release's primary indicator becomes the release (scaled to FRED's units); every
    other indicator is an entry of its own (indicator: true)."""
    out = []
    for r in (data or {}).get("economicCalendar") or []:
        if (r.get("country") or "").upper() != country:
            continue
        ev, t = (r.get("event") or "").strip(), (r.get("time") or "").strip()
        m = re.match(r"(\d{4}-\d\d-\d\d)[ T](\d\d):(\d\d)", t)
        if not ev or not m:
            continue
        utc = datetime.datetime(*map(int, m.group(1).split("-")), int(m.group(2)), int(m.group(3)),
                                tzinfo=datetime.timezone.utc)
        local = _et(utc)
        rel, scale = finnhub_release_of(ev)
        imp = (r.get("impact") or "").lower()

        def sc(v):
            return (_num(v) * scale) if _num(v) is not None else None
        row = {"kind": "macro_release", "name": rel or ev, "indicator": rel is None, "agency": "", "country": "US",
               "day": local.date().isoformat(), "time_et": local.strftime("%H:%M"), "time_firm": "confirmed",
               "importance": imp if imp in ("high", "medium", "low") else "low", "source": "finnhub_economic",
               "unit": r.get("unit") or "", "event": ev,
               "consensus": sc(r.get("estimate")), "prior": sc(r.get("prev")), "actual": sc(r.get("actual"))}
        if row["consensus"] is not None:
            row["consensus_source"] = "finnhub"
        if row["actual"] is not None:
            row["actual_source"] = "finnhub"
        out.append(row)
    return out


# ---------------------------------------------------------------- FRED / ALFRED
# release -> (FRED release id for its dates, the series its actual comes from, how the actual is read)
FRED_RELEASES = {
    "Consumer Price Index": (10, "CPIAUCSL", "pct_change"),
    "Employment Situation": (50, "PAYEMS", "change"),
    "Producer Price Index": (46, "PPIFIS", "pct_change"),
    "Job Openings and Labor Turnover Survey": (192, "JTSJOL", "level"),
    "Gross Domestic Product": (53, "A191RL1Q225SBEA", "level"),
    "Personal Income and Outlays": (54, "PCEPI", "pct_change"),
    "Advance Monthly Sales for Retail and Food Services": (9, "RSAFS", "pct_change"),
    "New Residential Construction": (97, "HOUST", "level"),
}
RELEASE_TIMES = {"Consumer Price Index": "08:30", "Employment Situation": "08:30", "Producer Price Index": "08:30",
                 "Job Openings and Labor Turnover Survey": "10:00", "Gross Domestic Product": "08:30",
                 "Personal Income and Outlays": "08:30", "Advance Monthly Sales for Retail and Food Services": "08:30",
                 "New Residential Construction": "08:30"}
RELEASE_AGENCY = {"Consumer Price Index": "BLS", "Employment Situation": "BLS", "Producer Price Index": "BLS",
                  "Job Openings and Labor Turnover Survey": "BLS", "Gross Domestic Product": "BEA",
                  "Personal Income and Outlays": "BEA", "Advance Monthly Sales for Retail and Food Services": "Census",
                  "New Residential Construction": "Census"}


def parse_fred_release_dates(data, release_name):
    """release dates (with no data too) -> one entry per date (no time: the release's usual time, RELEASE_TIMES)"""
    out = []
    for r in (data or {}).get("release_dates") or []:
        day = r.get("date") or ""
        if not re.match(r"\d{4}-\d\d-\d\d$", day):
            continue
        t = RELEASE_TIMES.get(release_name, "")
        out.append({"kind": "macro_release", "name": release_name, "agency": RELEASE_AGENCY.get(release_name, ""),
                    "day": day, "time_et": t, "time_firm": "usual_time" if t else "date_only",
                    "importance": importance(release_name), "country": "US", "source": "fred"})
    return out


def fred_actual(observations, how):
    """(actual, prior, typical move) from a release's vintage observations, oldest first: the last value is the
    actual, the one before it the prior; the typical move is the median absolute change of the last 24 changes."""
    vals = [_num(o.get("value")) for o in observations or []]
    vals = [v for v in vals if v is not None]
    if len(vals) < 3:
        return None, None, None
    if how == "pct_change":
        series = [(b / a - 1) * 100 for a, b in zip(vals, vals[1:]) if a]
    elif how == "change":
        series = [b - a for a, b in zip(vals, vals[1:])]
    else:
        series = vals
    if len(series) < 2:
        return None, None, None
    moves = sorted([abs(b - a) for a, b in zip(series, series[1:])][-24:])
    typical = moves[len(moves) // 2] if moves else None
    return round(series[-1], 4), round(series[-2], 4), typical


# ---------------------------------------------------------------- importance (a fixed table)
HIGH = ("fomc rate decision", "consumer price index", "employment situation", "gdp", "gross domestic product",
        "personal income and outlays", "retail", "advance monthly sales")
MEDIUM = ("producer price index", "job openings", "jolts", "residential construction", "housing starts",
          "durable goods", "advance report on durable", "manufacturers' shipments", "international trade",
          "construction spending", "new residential sales", "fomc minutes", "business inventories", "wholesale trade")


def importance(name):
    n = (name or "").lower()
    if any(h in n for h in HIGH):
        return "high"
    if any(m in n for m in MEDIUM):
        return "medium"
    return "low"


# ---------------------------------------------------------------- one request each
def _iso(d):
    return d.isoformat()


def fetch(http, name, secret, today, days=30, inputs="", warn=None):
    """The entries of one source (HttpError on a failed request, NotOnPlan, ValueError); [] when its key is missing.
    http.get(path, headers, params, key_record) -> body text; secret(record, field) -> "" when there is no key."""
    if name == "bls_file":
        return read_bls_files(inputs)                  # saved by a person; never a request
    if name == "fomc":
        return parse_fomc(http.get(FOMC_PATH, [], [], ""))
    if name == "bea":
        return parse_bea(http.get(BEA_PATH, [], [], ""), today)
    if name == "census":
        return parse_census(http.get(CENSUS_PATH, [], [], ""))
    if name == "finnhub":
        key = secret(EARNINGS_KEY_RECORD, EARNINGS_KEY_FIELD)
        if not key:
            return []
        return parse_finnhub_earnings(json.loads(http.get(
            EARNINGS_PATH, [],
            [("from", _iso(today)), ("to", _iso(today + datetime.timedelta(days=days)))], EARNINGS_KEY_RECORD)))
    if name == "finnhub_economic":
        key = secret(EARNINGS_KEY_RECORD, EARNINGS_KEY_FIELD)
        if not key:
            return []
        try:
            body = http.get(ECONOMIC_PATH, [],
                            [("from", _iso(today - datetime.timedelta(days=7))),
                             ("to", _iso(today + datetime.timedelta(days=days)))], EARNINGS_KEY_RECORD)
        except HttpError as error:
            if error.status == 403 or " 403 " in str(error):
                raise NotOnPlan("finnhub economic calendar: not on plan (403)") from None
            raise
        return parse_finnhub_economic(json.loads(body))
    if name == "fred":
        key = secret(FRED_KEY_RECORD, FRED_KEY_FIELD)
        if not key:
            return []
        out, failed = [], 0
        for rel, (rid, _, _) in FRED_RELEASES.items():
            try:                                       # one release's failure skips only it
                body = http.get(FRED_PATH + "/release/dates", [], [
                    ("release_id", str(rid)), ("api_key", key), ("file_type", "json"),
                    ("include_release_dates_with_no_data", "true"),
                    ("realtime_start", _iso(today - datetime.timedelta(days=days))),
                    ("realtime_end", _iso(today + datetime.timedelta(days=days)))], FRED_KEY_RECORD)
                out += parse_fred_release_dates(json.loads(body), rel)
            except Exception as error:
                failed += 1
                if warn:
                    warn("FRED release dates for %s: %s" % (rel, str(error)[:200]))
        if failed and not out:
            raise ValueError("FRED: every release failed (%d)" % failed)
        return out
    raise ValueError("unknown calendar source " + name)


FOMC_SERIES = "DFEDTARU"          # the federal funds target range, upper limit (daily; a decision takes effect next day)


def is_fomc_decision(name):
    return (name or "").startswith("FOMC rate decision")


def fomc_actual(observations, decision_day):
    """(actual, prior, typical move) of an FOMC decision from the target observations around it: the prior is the
    target on the decision day (or the last day before it), the actual the first one after it."""
    before = after = None
    for o in observations or []:
        v, d = _num(o.get("value")), o.get("date") or ""
        if v is None:
            continue
        if d <= decision_day:
            before = v
        elif after is None:
            after = v
    if before is None or after is None:
        return None, None, None
    return after, before, 0.25


def fetch_fred_actual(http, secret, release, release_day):
    """(actual, prior, typical move, series) of a release as first published (the ALFRED vintage of that day);
    (None, ...) without a key or data."""
    key = secret(FRED_KEY_RECORD, FRED_KEY_FIELD)
    if key and is_fomc_decision(release):
        d = datetime.date.fromisoformat(release_day)
        body = http.get(FRED_PATH + "/series/observations", [], [
            ("series_id", FOMC_SERIES), ("api_key", key), ("file_type", "json"), ("sort_order", "asc"),
            ("observation_start", _iso(d - datetime.timedelta(days=7))),
            ("observation_end", _iso(d + datetime.timedelta(days=4)))], FRED_KEY_RECORD)
        a, p, t = fomc_actual((json.loads(body) or {}).get("observations") or [], release_day)
        return a, p, t, FOMC_SERIES
    if not key or release not in FRED_RELEASES:
        return None, None, None, ""
    _, series, how = FRED_RELEASES[release]
    body = http.get(FRED_PATH + "/series/observations", [], [
        ("series_id", series), ("api_key", key), ("file_type", "json"), ("realtime_start", release_day),
        ("realtime_end", release_day), ("sort_order", "asc")], FRED_KEY_RECORD)
    a, p, t = fred_actual((json.loads(body) or {}).get("observations") or [], how)
    return a, p, t, series
