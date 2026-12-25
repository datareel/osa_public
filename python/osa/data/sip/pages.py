# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""pages: the SIP site pages (docs/sip_pages.md), the files the site's /stocks/sip/ page includes:

  screeners/sip/reports/sip_report.inc.html             the Blended tab (the day list + every analyzed stock)
  screeners/sip/reports/sip_daytrade_<phase>.inc.html   the Pre-market / Day / After-hours top 10 tabs
  screeners/sip/reports/sip_daytrade_night.inc.html     the Overnight top 10 tab (published-lists form only here)
  screeners/sip/reports/sip_movers_<phase>.inc.html     the gainers tabs
  screeners/sip/reports/sip_report.html, archive/sip_report_<stamp>.html, screeners/sip/css/osa_sip.css,
  screeners/sip/watchlists/sip_daytrade_top10.txt       the run's other pages

Two ways in, one renderer (html.py), the twin of the reference engine's sip_pages:

 * write_run_pages: from a run's own rows (`sip run`), after its CSV files.
 * render_published: from the lists a run already published (its CSV files and archive copies), for a preview of
   the lists of a day. No replay: the plan is never run again.

render_published draws the summary timelines (charts/sip_daytrade_summary[_<phase>].svg, python/osa/charts) from the
published lists at their run's time unless PublishedOptions.charts is off (`--no-charts`): no dated copy, no click map.
A card names its chart only when its row carries one (the list's Chart column), and the overnight page links its
chart only when the image exists next to the pages."""
import json
import os
import re

from osa.calendar import market as cal
from osa.charts import sip_charts, sip_timelines
from osa.data.lists import night as night_list
from osa.data.sip import html as H
from osa.data.sip import html_text as T
from osa.data.sip.base import local, parse_csv, read_file, read_json, rstr, write_file
from osa.data.sip.daytrade import Clock, next_session
from osa.data.sip.derived import derived_name, derived_rows
from osa.data.sip.outputs import prune_runs, single_entry

REPORTS = "screeners/sip/reports/"


def _put(files, root, rel, body):
    if not write_file(root + "/" + rel, body):
        return False
    files.append(rel)
    return True


_STAMP_LINE = re.compile(r"^# STAMP:(\S+)", re.M)


def replace_watchlist(d, name, body, files, rel_dir):
    """the previous list moves to watchlists/archive (# PROC:NO) under its own stamp, then the new one is written"""
    cur = d + "/" + name
    old = read_file(cur)
    if old is not None:
        m = _STAMP_LINE.search(old)
        if m:
            stamp = m.group(1)
        else:
            lt = local(int(os.path.getmtime(cur)))
            stamp = "%04d%02d%02d_%02d%02d%02d" % (lt.y, lt.m, lt.d, lt.hour, lt.minute, lt.second)
        old = old.replace("# PROC:YES", "# PROC:NO")
        stem = name[:name.rfind(".")]
        if not write_file(d + "/archive/" + stem + "_" + stamp + ".txt", old):
            return False
        files.append(rel_dir + "/archive/" + stem + "_" + stamp + ".txt")
    if not write_file(cur, body):
        return False
    files.append(rel_dir + "/" + name)
    return True


_WINDOW = re.compile(r"[ \t\n\v\f\r]*(\d{1,2}):(\d{2}) (AM|PM)–(\d{1,2}):(\d{2}) (AM|PM)[ \t\n\v\f\r]*\Z", re.A)


def window_minutes(s):
    """"12:18 PM–3:48 PM" -> (738.0, 948.0); None when it is not that text"""
    m = _WINDOW.match(s)
    if not m:
        return None

    def mins(h, mm, ap):
        return float((int(h) % 12 + (12 if ap == "PM" else 0)) * 60 + int(mm))
    return mins(m.group(1), m.group(2), m.group(3)), mins(m.group(4), m.group(5), m.group(6))


_WHOLE = re.compile(r"-?[0-9]+\Z", re.A)
_INT64 = (-(1 << 63), (1 << 63) - 1)


def cell_value(s):
    """a pandas CSV field back to its value: "" None, True / False, a whole number int, a number float, else text"""
    if s == "":
        return None
    if s == "True":
        return True
    if s == "False":
        return False
    if _WHOLE.match(s):
        v = int(s)
        return v if _INT64[0] <= v <= _INT64[1] else s
    if any(c.isdigit() for c in s) and all(c in "0123456789.eE+-" for c in s):
        try:
            return float(s)
        except ValueError:
            return s
    return s


def split_list(s, items=True):
    """a "; "-joined list back to its items; a piece that starts in lower case continues the item before it"""
    a = []
    p = 0
    while s and p <= len(s):
        q = s.find("; ", p)
        piece = s[p:] if q < 0 else s[p:q]
        if items and a and piece and "a" <= piece[0] <= "z":
            a[-1] = a[-1] + "; " + piece
        else:
            a.append(piece)
        if q < 0:
            break
        p = q + 2
    return a


def _read_or_empty(path):
    t = read_file(path)
    return t if t is not None else ""


def session_day_of(rows, fallback):
    """the session day of a list: its rows' Session_Day, else the run's day"""
    if not rows:
        return fallback
    d = rstr(rows[0], "Session_Day")
    if len(d) < 10:
        return fallback
    return _atoi(d[0:4] + d[5:7] + d[8:10])


def _atoi(s):
    i = 1 if s[:1] in "+-" else 0
    while i < len(s) and s[i].isdigit():
        i += 1
    try:
        return int(s[:i])
    except ValueError:
        return 0


def clock_of(epoch):
    return Clock.from_ns(epoch * 1000000000)


def report_note(universe_rows, first_source, analyzed):
    """the report note from the run's universe (its size and its first row's Source) and the analyzed count"""
    src = first_source.split(" ", 1)[0]
    feed = ("a paid market-data provider" if src == "Finviz" else
            "a public screener" if src in ("Nasdaq", "Yahoo") else "a market-data provider")
    if universe_rows:
        return "%d stocks pre-screened from %s, %d analyzed" % (universe_rows, feed, analyzed)
    return "%d requested stocks analyzed" % analyzed


class RunPages:
    def __init__(self):
        self.stamp = ""          # the run stamp, YYYYMMDD_HHMMSS (US Eastern)
        self.generated = ""      # "YYYY-MM-DD HH:MM:SS" (US Eastern)
        self.epoch = 0           # the run's time, UTC seconds
        self.phase = ""
        self.has_session = False
        self.keep = []           # the day list (single_entry applied when not legacy)
        self.sess = []           # the session list
        self.results = []        # every analyzed stock, in the run's order
        self.movers = []         # the gainers frame's records (unrounded)
        self.movers_ah_volume = False
        self.session_day = 0
        self.label = ""
        self.note = ""
        self.regime = None
        self.legacy = True
        self.archive = True
        self.keep_runs = 10


def write_run_pages(data, p, files):
    """Writes the pages under data; the files written (relative to data) are appended to files. False when a write
    failed."""
    ok = True
    rep = REPORTS
    ok = _put(files, data, "screeners/sip/css/" + T.CSS_FILE, T.STYLESHEET) and ok
    ok = _put(files, data, rep + "sip_movers_" + p.phase + ".inc.html",
              H.public_text(H.render_movers(p.movers, p.movers_ah_volume, p.phase, p.generated, p.epoch))) and ok
    # A226: each fragment's derived-only copy beside it (derived.py), what the upload sends to the web host
    ok = _put(files, data, derived_name(rep + "sip_movers_" + p.phase + ".inc.html"),
              H.public_text(H.render_movers(derived_rows(p.movers), p.movers_ah_volume, p.phase, p.generated,
                                            p.epoch, True))) and ok
    if p.has_session:
        sday = session_day_of(p.sess, 0)
        ok = _put(files, data, rep + "sip_daytrade_" + p.phase + ".inc.html",
                  H.public_text(H.render_session(p.sess, sday, p.phase, p.generated, p.epoch, p.legacy))) and ok
        ok = _put(files, data, derived_name(rep + "sip_daytrade_" + p.phase + ".inc.html"),
                  H.public_text(H.render_session(derived_rows(p.sess), sday, p.phase, p.generated, p.epoch,
                                                 p.legacy))) and ok
    frag = H.render_report(p.results, p.generated, p.note, "../../../", p.keep, p.session_day, p.label, p.regime,
                           p.legacy)
    ok = _put(files, data, rep + "sip_report.inc.html", H.public_text(frag)) and ok
    ok = _put(files, data, derived_name(rep + "sip_report.inc.html"),
              H.public_text(H.render_report(derived_rows(p.results), p.generated, p.note, "../../../",
                                            derived_rows(p.keep), p.session_day, p.label, p.regime, p.legacy,
                                            True))) and ok
    ok = _put(files, data, rep + "sip_report.html",
              H.public_text(H.standalone_page(T.REPORT_TITLE, frag, "../css/" + T.CSS_FILE,
                                              T.REPORT_DESCRIPTION))) and ok
    if p.archive:
        ok = _put(files, data, rep + "archive/sip_report_" + p.stamp + ".html",
                  H.standalone_page(T.REPORT_TITLE + " " + p.generated[:16],
                                    H.render_report(p.results, p.generated, p.note, "../../../../", p.keep,
                                                    p.session_day, p.label, p.regime, p.legacy),
                                    "../../css/" + T.CSS_FILE, T.REPORT_DESCRIPTION)) and ok
    ok = replace_watchlist(data + "/screeners/sip/watchlists", "sip_daytrade_top10.txt",
                           H.public_text(H.daytrade_watchlist(p.keep, p.session_day, p.stamp, p.legacy)), files,
                           "screeners/sip/watchlists") and ok
    if p.archive:
        prune_runs(data + "/screeners/sip/watchlists/archive", p.keep_runs)
    return ok


_LISTS = ("Warnings", "Exit_Rules", "Sessions")
_WINDOWS = (("Entry_Window", "Entry_Window_Min"), ("Peak_Window", "Peak_Window_Min"),
            ("Bounce_Window", "Bounce_Window_Min"), ("PM_Buy_Window", "PM_Buy_Window_Min"),
            ("PM_Sell_Window", "PM_Sell_Window_Min"), ("AH_Buy_Window", "AH_Buy_Window_Min"),
            ("AH_Sell_Window", "AH_Sell_Window_Min"))


def rows_from_list_csv(text):
    """One row per line of a published list CSV as the run held it: True / False as booleans, whole numbers as int,
    numbers as float, an empty field as None; the "; "-joined lists as lists; and the timing windows' minutes read back
    from their "h:mm AM–h:mm PM" text."""
    t = parse_csv(text)
    out = []
    for r in range(t.size()):
        row = {}
        for c in t.columns:
            s = t.cell(r, c)
            row[c] = split_list(s) if c in _LISTS else cell_value(s)
        # the published Tech_Reasons carries the toxicity tag the list writer adds ("<reasons>; toxicity N (why, ...)");
        # the run's rows, which the cards show, do not
        if t.has("Tech_Reasons") and t.has("Toxicity"):
            tox = t.num(r, "Toxicity")
            prev = t.cell(r, "Tech_Reasons")
            if tox == tox and tox > 0:
                tag = "toxicity " + str(int(tox))
                why = t.cell(r, "Toxicity_Reasons")
                if why:
                    tag += " (" + ", ".join(split_list(why, False)) + ")"
                if prev == tag:
                    row["Tech_Reasons"] = None
                elif len(prev) > len(tag) + 2 and prev.endswith("; " + tag):
                    row["Tech_Reasons"] = prev[:len(prev) - len(tag) - 2]
        for name, key in _WINDOWS:
            if t.has(name):
                w = window_minutes(t.cell(r, name))
                if w:
                    row[key] = [w[0], w[1]]
        out.append(row)
    return out


def set_tam_reports(rows, data_root):
    """TAM_Report: all_stocks/<T>/<T>.html when that page exists under data_root"""
    for r in rows:
        name = rstr(r, "Ticker").replace("^", "IDX_")
        rel = "all_stocks/" + name + "/" + name + ".html"
        r["TAM_Report"] = rel if (data_root and name and os.path.exists(data_root + "/" + rel)) else ""


_STAMP = re.compile(r"(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})(\d{2})\Z", re.A)


def stamp_epoch(stamp):
    """"YYYYMMDD_HHMMSS" (US Eastern) -> UTC seconds; None when it is not a stamp"""
    m = _STAMP.match(stamp)
    if not m:
        return None
    d = cal.Date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    return cal.from_et(d, int(m.group(4)) * 60 + int(m.group(5)), int(m.group(6)))


def stamp_generated(s):
    """"YYYYMMDD_HHMMSS" -> "YYYY-MM-DD HH:MM:SS" """
    if len(s) != 15:
        return s
    return s[0:4] + "-" + s[4:6] + "-" + s[6:8] + " " + s[9:11] + ":" + s[11:13] + ":" + s[13:15]


_ARCHIVED = re.compile(r"_(\d{8}_\d{6})\.csv$", re.A)


def published_stamp(reports, path, prefix):
    """The run stamp of a published file: the newest run (its archive copies under reports/archive and
    archive/history, named <prefix>_<stamp>.csv) that started at or before the file was written. "" when none."""
    try:
        written = int(os.path.getmtime(path))
    except OSError:
        return ""
    best = ""
    for d in (reports + "/archive", reports + "/archive/history"):
        try:
            names = os.listdir(d)
        except OSError:
            continue
        for name in names:
            m = _ARCHIVED.search(name)
            if not name.startswith(prefix + "_") or not m:
                continue
            if len(name) != len(prefix) + 1 + 15 + 4:
                continue
            s = m.group(1)
            at = stamp_epoch(s)
            if at is not None and at <= written and s > best:
                best = s
    return best


def session_page(csv, phase, stamp, legacy, tam_root=""):
    rows = rows_from_list_csv(csv)
    set_tam_reports(rows, tam_root)
    if not legacy:
        for r in rows:
            single_entry(r)
    epoch = stamp_epoch(stamp) or 0
    sday = session_day_of(rows, clock_of(epoch).day)
    return H.public_text(H.render_session(rows, sday, phase, stamp_generated(stamp), epoch, legacy))


def movers_page(csv, phase, stamp):
    t = parse_csv(csv)
    rows = [{c: cell_value(t.cell(r, c)) for c in t.columns} for r in range(t.size())]
    epoch = stamp_epoch(stamp) or 0
    return H.public_text(H.render_movers(rows, t.has("AH_Volume"), phase, stamp_generated(stamp), epoch))


def report_page(day_csv, cand_csv, universe_csv, regime, stamp, legacy, tam_root=""):
    keep, results = rows_from_list_csv(day_csv), rows_from_list_csv(cand_csv)
    set_tam_reports(keep, tam_root)
    set_tam_reports(results, tam_root)
    if not legacy:
        for r in keep:
            single_entry(r)
    u = parse_csv(universe_csv)
    epoch = stamp_epoch(stamp) or 0
    day, label = next_session(clock_of(epoch))
    note = report_note(u.size(), u.cell(0, "Source") if u.size() else "", len(results))
    return H.public_text(H.render_report(results, stamp_generated(stamp), note, "../../../", keep, day, label, regime,
                                         legacy))


def night_page(csv, stamp, _legacy, chart):
    """the overnight list's fragment from its published CSV (the overnight list's own renderer)"""
    epoch = stamp_epoch(stamp)
    if epoch is None:
        return ""
    text, _why = night_list.html_from_csv(csv, epoch, chart)
    return text


class PublishedOptions:
    def __init__(self):
        self.frm = ""         # the data root the lists were published under (read only)
        self.out = ""         # the data root the pages go to
        self.legacy = True
        self.regime = ""      # the market regime file for the report's badge ("" = <frm>/var/market_regime/regime.json)
        self.charts = True    # the summary timelines (SVG); off: --no-charts
        self.dpi = 110.0
        # tests: the run stamps (else published_stamp); "" = find it
        self.stamp_report = self.stamp_pre = self.stamp_regular = self.stamp_post = self.stamp_night = ""


class PublishedResult:
    def __init__(self):
        self.files = []       # written, relative to out
        self.missing = []     # the lists not published (no page written for them)
        self.errors = []
        self.charts = 0       # summary timelines drawn


def night_history(root, epoch):
    """tonight's quote history under a data root (var/osa_sip/night, else proc/osa_sip/night), read only: the passes
    up to the run"""
    out = []
    et = cal.to_et(int(epoch))
    days = cal.days_from_civil(et.date)
    if et.minute < 4 * 60:            # before 04:00 the night belongs to the evening before
        days -= 1
    name = cal.iso(cal.civil_from_days(days)) + ".jsonl"
    for d in ("/var/osa_sip/night/", "/proc/osa_sip/night/"):
        text = read_file(root + d + name)
        if text is None:
            continue
        for line in text.split("\n"):
            if not line:
                continue
            try:
                j = json.loads(line)
            except ValueError:
                continue
            if not isinstance(j, dict):
                continue
            t = cal.parse_time(j["time"]) if isinstance(j.get("time"), str) else None
            if t is None or t <= int(epoch):
                out.append(j)
        break
    return out


def render_published(o):
    """Renders every page whose list is published under o.frm: the session lists (pre, regular, post) and their
    gainers, the overnight list and the report, each with the run stamp of the run that published it."""
    res = PublishedResult()
    reports = o.frm + "/" + REPORTS
    out = o.out + "/" + REPORTS

    def file(name):
        return reports + name

    def emit(name, body):
        if not body:
            res.errors.append(name + ": nothing rendered")
            return
        if _put(res.files, o.out, REPORTS + name, body):
            return
        res.errors.append("cannot write " + out + name)

    def stamp_of(given, name, prefix):
        return given if given else published_stamp(reports, file(name), prefix)

    def summary(csv, phase, stamp):
        """a summary timeline from a published list, at its run's time (phase "" = the day list, night = overnight)"""
        if not o.charts:
            return
        epoch = stamp_epoch(stamp)
        if epoch is None:
            return
        rows = rows_from_list_csv(csv)
        if phase == "night":
            rows = sip_timelines.night_chart_rows(rows, night_history(o.frm, epoch))
        dopt = sip_charts.DrawOptions(o.dpi, False, False, False)
        dr = sip_charts.DrawResult()
        if sip_timelines.write_summary_chart(o.out, rows, None, clock_of(epoch), "", phase, dopt, dr):
            res.charts += 1
            res.files += dr.files
        elif rows:
            res.errors.append(sip_timelines.summary_chart_name(phase) + ": not drawn")

    for ph in ("pre", "regular", "post"):
        given = {"pre": o.stamp_pre, "regular": o.stamp_regular, "post": o.stamp_post}[ph]
        lst = "sip_daytrade_top10_" + ph + ".csv"
        text = read_file(file(lst))
        if text is not None:
            st = stamp_of(given, lst, "sip_daytrade_top10_" + ph)
            if not st:
                res.errors.append(lst + ": no archived run for it")
            else:
                summary(text, ph, st)
                emit("sip_daytrade_" + ph + ".inc.html", session_page(text, ph, st, o.legacy, o.frm))
        else:
            res.missing.append(lst)
        mv = "sip_movers_" + ph + ".csv"
        text = read_file(file(mv))
        if text is not None:
            st = stamp_of(given, mv, "sip_candidates")
            if not st:
                res.errors.append(mv + ": no archived run for it")
            else:
                emit("sip_movers_" + ph + ".inc.html", movers_page(text, ph, st))
        else:
            res.missing.append(mv)
    lst = "sip_daytrade_top10_night.csv"
    text = read_file(file(lst))
    if text is not None:
        st = stamp_of(o.stamp_night, lst, "sip_daytrade_top10_night")
        if st:
            summary(text, "night", st)
        chart = os.path.exists(o.out + "/" + REPORTS + "charts/" + sip_timelines.summary_chart_name("night"))
        if not st:
            res.errors.append(lst + ": no archived run for it")
        else:
            emit("sip_daytrade_night.inc.html", night_page(text, st, o.legacy, chart))
    else:
        res.missing.append(lst)
    day, cand = read_file(file("sip_daytrade_top10.csv")), read_file(file("sip_candidates.csv"))
    if day is not None and cand is not None:
        st = stamp_of(o.stamp_report, "sip_candidates.csv", "sip_candidates")
        if not st:
            res.errors.append("sip_candidates.csv: no archived run for it")
        else:
            uni = _read_or_empty(reports + "archive/sip_universe_" + st + ".csv")
            if not uni:
                uni = _read_or_empty(reports + "archive/history/sip_universe_" + st + ".csv")
            regime, _why = read_json(o.regime if o.regime else o.frm + "/var/market_regime/regime.json")
            summary(day, "", st)
            emit("sip_report.inc.html", report_page(day, cand, uni, regime, st, o.legacy, o.frm))
    else:
        res.missing.append("sip_daytrade_top10.csv / sip_candidates.csv")
    return res

