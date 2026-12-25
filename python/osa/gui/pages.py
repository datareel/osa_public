# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The models of the cockpit's Hold, Confidence, Report, System and Memory pages and of the news window, with no GUI
code. model.py has the rules every reader keeps (read only, fail safe: a missing file is a note, never an error).

Most pages are an InfoTable: the columns, the rows, a detail text per row and a note line. Each reader goes through the
module that owns the file:
  Hold        cores/<c>/hold/book.json and status.json, the plan book through OsaHoldSource
  Picks       <output root>/picks (requests.jsonl, active.json) through osa.data.lists.picks
  Confidence  <output root>/screeners/sip/validation/sip_confidence.json (sip_confidence/2) and sip_session_scores.json
  Report      reports/report_<day>.json and .txt (`osa report daily`)
  System      var/ready/latest.json, services/<s>/status.json, var/alerts.jsonl, audit/<day>.jsonl and verify_all
  Memory      cores/<c>/memory through FilesAiMemory opened read only
  News        news/items/<day>.jsonl (the twin's store) or the engine's db/news/store/<day>/news.jsonl, read only, as it
              grows (the news item reader: the last line of an id is the item); the engine's news/hot/hot_list.json;
              news/status.json and news/status/<source>.json
Nothing here writes but the Picks page's add and remove, which append one request line exactly as
`lists picks add|remove` does. The AI memory is read only: a rollback is the owner's command
`osa ai memory rollback CORE VERSION`, shown, not run."""
import json
import os
from dataclasses import dataclass, field

from osa.audit.chain import audit_days, verify_all
from osa.calendar import market as cal
from osa.core import json_io
from osa.core.output_root import read_output_root
from osa.core.types import dollars
from osa.cores.ai_memory import FilesAiMemory, MemoryCaps, ai_memory_folder
from osa.data.lists import picks as P
from osa.data.provider_chain import NONE as LEVEL_NONE, PASS as LEVEL_PASS, level_name, read_service_rows, row_text
from osa.hold.plans import OsaHoldSource, hold_plan_json
from osa.report.ready_guard import read_ready_latest
from osa.settings.settings import hold_book_of

from .model import (core_file, data_service_flags, jd, jdump, jll, js, jsonl, list_cores, load_core, money, num,
                    read_alerts, read_ready, shown_plan_value)


@dataclass
class InfoTable:
    """A list page: columns (a name starting with "<" is a left-aligned text column), rows, one detail text per row."""
    cols: list = field(default_factory=list)
    rows: list = field(default_factory=list)
    details: list = field(default_factory=list)
    note: str = ""
    warn: bool = False   # the note needs the owner's eye

    def add(self, row, detail=""):
        self.rows.append(list(row))
        self.details.append(detail)


def dump1(v):
    return json_io.dump1(v)


def px4(p):
    """A Px (1/10000 dollar) as dollars, "" for 0."""
    return num(dollars(p), 2) if p else ""


def ts_et(t):
    return cal.et_iso(t) if t > 0 else ""


def strings_of(a):
    return [x if isinstance(x, str) else jdump(x) for x in a] if isinstance(a, list) else []


def dated(d, prefix, suffix, dirs):
    """Day folders / day files named <prefix>YYYY-MM-DD<suffix> in d, newest first."""
    try:
        names = os.listdir(d)
    except OSError:
        return []
    out = []
    for n in names:
        if os.path.isdir(os.path.join(d, n)) != dirs:
            continue
        if len(n) != len(prefix) + 10 + len(suffix) or not n.startswith(prefix) or not n.endswith(suffix):
            continue
        day = n[len(prefix):len(prefix) + 10]
        if cal.parse_date(day) is not None:
            out.append(day)
    return sorted(out, reverse=True)


def _obj(j, k):
    v = j.get(k) if isinstance(j, dict) else None
    return v if isinstance(v, dict) else {}


def _arr(j, k):
    v = j.get(k) if isinstance(j, dict) else None
    return v if isinstance(v, list) else []


# ---------------- Hold ----------------

def hold_cores(data):
    """Cores whose model is tam_rules, fam_rules or hold_ai."""
    out = []
    for c in list_cores(data):
        raw, _ = json_io.read_json(core_file(data, c))
        if isinstance(raw, dict) and raw.get("model") in ("tam_rules", "fam_rules", "hold_ai"):
            out.append(c)
    return out


def plan_levels(plan):
    return " ".join(num(jd(x, "price"), 2) for x in _arr(plan, "targets"))


def average_down_levels(plan):
    """The plan's average-down levels, "" with none."""
    return " ".join(num(jd(x, "price"), 2) for x in _arr(plan, "adds"))


@dataclass
class HoldView:
    have: bool = False
    head: str = ""
    fallback: str = ""
    plan_path: str = ""
    positions: InfoTable = field(default_factory=InfoTable)
    orders: InfoTable = field(default_factory=InfoTable)
    plans: InfoTable = field(default_factory=InfoTable)
    closed: InfoTable = field(default_factory=InfoTable)


def read_hold(data, osa_data, core):
    v = HoldView()
    v.positions.cols = [("<Plan", 150), ("<Symbol", 70), ("<State", 80), ("Shares", 70), ("Avg", 80), ("Stop", 80),
                        ("<Targets", 150), ("<Legs filled", 110), ("<Adopted", 95), ("<Exiting", 160),
                        ("<Average down", 130)]
    v.orders.cols = [("<Plan", 150), ("<Symbol", 70), ("<Side", 60), ("<Type", 70), ("Qty", 70), ("Limit", 80),
                     ("Stop", 80), ("<Purpose", 90)]
    v.plans.cols = [("<Plan", 150), ("<Symbol", 70), ("<Status", 80), ("Score", 60), ("Entry", 120), ("Stop", 80),
                    ("<Targets", 150), ("<Entry by", 150), ("<Book", 80), ("<Average down", 130)]
    v.closed.cols = [("<Plan", 150), ("<Symbol", 70), ("<Adopted", 95), ("<Closed", 95), ("<Reason", 160),
                     ("Invested", 100), ("Realized", 100)]
    folder = os.path.join(data, "cores", core, "hold")
    st, _ = json_io.read_json(os.path.join(folder, "status.json"))
    book, _ = json_io.read_json(os.path.join(folder, "book.json"))
    have_st, have_book = isinstance(st, dict), isinstance(book, dict)
    in_book = set()
    if not have_st and not have_book:
        v.head = "%s: no hold book yet (%s)" % (core, folder)
    else:
        v.have = True
        sm = st if have_st else _obj(book, "summary")
        src = st if have_st else book
        v.head = ("%s: cash %s, equity %s, realized %s, unrealized %s; last morning step %s, last evening step %s"
                  % (core, money(jd(sm, "cash")), money(jd(sm, "equity")), money(jd(sm, "realized")),
                     money(jd(sm, "unrealized")), js(src, "last_open") or "-", js(src, "last_close") or "-"))
        if have_st and jll(st, "daily_fallback_count") > 0:
            v.fallback = ("daily fallback %s: %s (no 5-minute bars: the daily rule)"
                          % (js(st, "daily_fallback_day"), ", ".join(strings_of(st.get("daily_fallback")))))
    if have_book:
        for k, p in _obj(book, "positions").items():
            plan = _obj(p, "plan")
            sh, cost = jll(p, "shares"), jll(p, "cost")
            in_book.add(k)
            v.positions.add([k, js(plan, "product"), "held" if p.get("open", False) else "waiting", str(sh),
                             num(dollars(cost) / sh, 4) if sh > 0 else "", px4(jll(p, "stop")), plan_levels(plan),
                             " ".join(strings_of(p.get("filled"))), js(p, "adopted"), js(p, "exiting"),
                             average_down_levels(plan)], dump1(p))
        for o in _arr(book, "orders"):
            v.orders.add([js(o, "plan_id"), js(o, "symbol"), js(o, "side"), js(o, "type"), js(o, "qty"),
                          px4(jll(o, "limit")), px4(jll(o, "stop")), js(o, "purpose")], dump1(o))
        for x in reversed(_arr(book, "closed")):
            v.closed.add([js(x, "plan_id"), js(x, "symbol"), js(x, "adopted"), js(x, "closed"), js(x, "reason"),
                          money(dollars(jll(x, "invested"))), money(dollars(jll(x, "realized")))], dump1(x))
    if not v.positions.rows:
        v.positions.add(["", "", "no held or waiting plans"])
    if not v.orders.rows:
        v.orders.add(["", "", "no working orders"])
    if not v.closed.rows:
        v.closed.add(["", "", "no closed plans"])
    # the plan book the core reads (the engine's, read only), through the hold trader's own reader
    cfg, why = load_core(data, core)
    if cfg is not None:
        src = OsaHoldSource(osa_data, hold_book_of(cfg), cfg.osa_core)
        v.plan_path = src.plan_path()
        plans, pwhy = src.plans()
        if plans is not None:
            for p in plans:
                pj = hold_plan_json(p)
                entry = (num(dollars(p.entry_low), 2) + "-" + num(dollars(p.entry_high), 2) if p.entry_low
                         else num(dollars(p.entry_high), 2))
                v.plans.add([p.id, p.symbol, p.status, num(p.score, 1), entry, px4(p.stop), plan_levels(pj),
                             ts_et(p.entry_by), "in book" if p.id in in_book else "", average_down_levels(pj)], dump1(pj))
            v.plans.note = "%s: %d plans" % (v.plan_path, len(plans))
        else:
            v.plans.note, v.plans.warn = "no plan book: " + pwhy, True
    else:
        v.plans.note, v.plans.warn = "core.json refused: " + why, True
    if not v.plans.rows:
        v.plans.add(["", "", "no plans"])
    return v


# ---------------- SIP confidence ----------------

# ---------------- Picks (<output root>/picks; docs/lists.md "Hot picks") ----------------

def picks_folder(data):
    return os.path.join(read_output_root(data).root, "picks")


def read_picks(data, now):
    """The active hot picks at now (UTC seconds), folded from requests.jsonl."""
    t = InfoTable(cols=[("<Ticker", 80), ("<Side", 60), ("<Source", 150), ("Priority", 70), ("Size", 60),
                        ("<Created", 150), ("<Until", 150), ("<Reason", 360)])
    folder = picks_folder(data)
    warns = []
    try:
        reqs = P.read_requests(folder, warns)
    except (OSError, ValueError) as e:
        reqs = []
        warns.append(str(e))
    f = P.fold_state(reqs, P.naive_of(now))
    for p in f.picks:
        def s(k):
            v = p.get(k)
            if isinstance(v, str):
                return v
            return json.dumps(v, separators=(",", ":"), ensure_ascii=False) if k in p else ""
        t.add([s("ticker"), s("side"), s("source"), s("priority"), s("size_factor"), s("created"), s("expires_at"),
               s("reason")], P.list_line(p) + "\n\n" + json.dumps(p, indent=1, ensure_ascii=False))
    blocked = ", ".join("%s until %s" % (k, v if isinstance(v, str) else "") for k, v in f.blocked.items())
    t.note = ("%d active hot pick(s), %d requests (%s)" % (len(f.picks), len(reqs), folder)
              + ("; kept out of the feeds: " + blocked if blocked else "") + ("; " + "; ".join(warns) if warns else ""))
    t.warn = bool(warns)
    if not t.rows:
        t.add(["", "", "no active picks"])
    return t


@dataclass
class PickAsk:
    ticker: str = ""
    reason: str = ""
    expires: str = "day"
    side: str = "long"
    user: str = ""
    size_factor: float = 1.0


def _picks_write(data, a, action, now):
    """One request line appended through the picks module (the command's calls): (True, msg) or (False, why); nothing
    is written on a refusal."""
    try:
        r = P.RequestArgs(ticker=a.ticker, action=action, side=a.side or "long", reason=a.reason,
                          source=P.manual_source(a.user), expires=a.expires or "day", size_factor=a.size_factor)
        n = P.naive_of(now)
        req = P.make_request(r, n)
        P.append(picks_folder(data), [req], n)
        return True, "%s %s (%s, until %s, id %s)" % ("added" if action == "add" else "removed", req.get("ticker", ""),
                                                       req.get("source", ""), req.get("expires_at", ""), req.get("id", ""))
    except (P.PickError, OSError, RuntimeError, ValueError) as e:
        return False, "not written: %s" % e


def picks_add(data, a, now):
    return _picks_write(data, a, "add", now)


def picks_remove(data, a, now):
    return _picks_write(data, a, "remove", now)


def confidence_path(data):
    return os.path.join(read_output_root(data).root, "screeners", "sip", "validation", "sip_confidence.json")


def session_scores_path(data):
    return os.path.join(os.path.dirname(confidence_path(data)), "sip_session_scores.json")


def _num(j, k):
    return isinstance(j, dict) and isinstance(j.get(k), (int, float)) and not isinstance(j.get(k), bool)


def pct(j, k):
    return num(100 * float(j[k]), 1) + "%" if _num(j, k) else ""


def dec(j, k, d):
    return num(float(j[k]), d) if _num(j, k) else ""


@dataclass
class ConfidenceView:
    have: bool = False
    head: str = ""
    picks: InfoTable = field(default_factory=InfoTable)
    calibration: InfoTable = field(default_factory=InfoTable)
    buckets: InfoTable = field(default_factory=InfoTable)
    groups: InfoTable = field(default_factory=InfoTable)
    sessions: InfoTable = field(default_factory=InfoTable)
    plans: str = ""


def _read_session_scores(data, t):
    t.cols = [("<Day", 95), ("<Session", 90), ("<Status", 85), ("Score", 60), ("Picks", 55), ("Taken", 55),
              ("Wins", 55), ("Win rate", 75), ("Avg result", 85), ("Net $", 85), ("<List time", 130), ("<Updated", 130)]
    p = session_scores_path(data)
    m, _ = json_io.read_json(p)
    if not isinstance(m, dict) or not isinstance(m.get("days"), dict):
        t.note = "no session scores file yet (%s; written by osa_services sip session_scores)" % p
        t.add(["", "", "no data"])
        return

    def row(day, s, name):
        t.add([day, name, js(s, "status"), dec(s, "score", 1), js(s, "picks"), js(s, "taken"), js(s, "wins"),
               pct(s, "win_rate"), pct(s, "avg_result"), dec(s, "net_dollars", 2), js(s, "list_time"),
               js(s, "updated")], dump1(s))
    days = m["days"]
    keys = sorted(days, reverse=True)
    for d in keys:
        rec = days[d] if isinstance(days[d], dict) else {}
        ss = _obj(rec, "sessions")
        for ph in ("night", "pre", "regular", "post"):
            if isinstance(ss.get(ph), dict):
                row(d, ss[ph], js(ss[ph], "label") or ph)
        if isinstance(rec.get("combined"), dict):
            row(d, rec["combined"], "Combined")
    avg = []
    a = _obj(m, "averages")
    for ph in ("night", "pre", "regular", "post", "day"):
        if isinstance(a.get(ph), dict):
            avg.append("%s %s over %sd" % (ph, dec(a[ph], "avg_score", 1) or "-", js(a[ph], "days")))
    t.note = "%d days, final-session average score: %s   (%s)" % (len(keys), ", ".join(avg) if avg else "none yet", p)
    if not t.rows:
        t.add(["", "", "no sessions yet"])


def read_confidence(data):
    v = ConfidenceView()
    v.picks.cols = [("<Session", 80), ("Rank", 50), ("<Symbol", 70), ("<Setup", 110), ("Score", 60),
                    ("Confidence", 85), ("<Label", 170), ("<Bucket", 150), ("Sample", 65), ("<Min sample", 90),
                    ("Win rate", 75), ("Avg R", 65), ("Target %", 75), ("Stop %", 70)]
    v.calibration.cols = [("<Score band", 100), ("Trades", 65), ("Win rate", 75), ("Avg R", 65), ("Avg win", 75),
                          ("Avg loss", 75), ("Target %", 75), ("Stop %", 70), ("<Firm", 60)]
    v.buckets.cols = [("<Kind", 90), ("<Bucket", 200), ("Confidence", 85), ("Trades", 65), ("Win rate", 75),
                      ("Avg R", 65), ("<Firm", 60)]
    v.groups.cols = [("<By", 110), ("<Group", 200), ("Trades", 65), ("Win rate", 75), ("Avg R", 65), ("Target %", 75),
                     ("Stop %", 70), ("<Firm", 60)]
    _read_session_scores(data, v.sessions)
    p = confidence_path(data)
    m, _ = json_io.read_json(p)

    def empty(head):
        v.head = head
        v.picks.add(["", "", "no data"])
        v.calibration.add(["", "no data"])
        v.buckets.add(["", "no data"])
        v.groups.add(["", "no data"])
        return v
    if not isinstance(m, dict):
        return empty("no confidence file yet (%s; written by osa_services sip confidence)" % p)
    if js(m, "schema") != "sip_confidence/2":
        return empty('not a sip_confidence/2 file: %s (schema "%s")' % (p, js(m, "schema")))
    v.have = True
    lv, ov = _obj(m, "confidence"), _obj(m, "overall")
    v.head = ("Confidence %s / 100: %s%s   %s\n%s regular-session records over %s days (%s to %s), win rate %s, avg R %s, "
              "source %s, generated %s" % (dec(lv, "score", 1), js(lv, "label"),
                                           " (provisional)" if lv.get("provisional", False) else "", js(lv, "basis"),
                                           js(m, "records"), js(m, "days"), js(m, "first_day"), js(m, "last_day"),
                                           pct(ov, "win_rate"), dec(ov, "avg_r", 2), js(m, "source"), js(m, "generated")))
    for r in _arr(m, "picks"):
        v.picks.add([js(r, "session"), js(r, "rank"), js(r, "symbol"), shown_plan_value("setup", js(r, "setup")),
                     dec(r, "score", 1), dec(r, "confidence", 1), js(r, "label"),
                     shown_plan_value("bucket", js(r, "bucket")), js(r, "sample"),
                     "under (provisional)" if r.get("min_sample", False) else "met", pct(r, "win_rate"),
                     dec(r, "avg_r", 2), pct(r, "target_rate"), pct(r, "stop_rate")], dump1(r))
    for r in _arr(m, "calibration"):
        v.calibration.add([js(r, "band"), js(r, "taken"), pct(r, "win_rate"), dec(r, "avg_r", 2), pct(r, "avg_win"),
                           pct(r, "avg_loss"), pct(r, "target_rate"), pct(r, "stop_rate"),
                           "no" if r.get("min_sample", True) else "yes"], dump1(r))
    for r in _arr(m, "buckets"):
        v.buckets.add([js(r, "kind"), shown_plan_value("bucket", js(r, "bucket")), dec(r, "confidence", 1),
                       js(r, "taken"), pct(r, "win_rate"), dec(r, "avg_r", 2),
                       "no" if r.get("min_sample", True) else "yes"], dump1(r))
    pats = _obj(m, "patterns")
    for key, name in (("collapse_risk", "collapse risk"), ("warning", "warning"), ("session", "session"),
                      ("earnings", "earnings"), ("setup", "setup")):
        for r in _arr(pats, key):
            v.groups.add([name, shown_plan_value("group", js(r, "group")), js(r, "taken"), pct(r, "win_rate"),
                          dec(r, "avg_r", 2), pct(r, "target_rate"), pct(r, "stop_rate"),
                          "no" if r.get("min_sample", True) else "yes"], dump1(r))
    for r in _arr(m, "trader_check"):
        v.groups.add(["trader check", shown_plan_value("setup", js(r, "setup")), js(r, "trades"), pct(r, "win_rate"),
                      dec(r, "avg_r", 2), "", "", "no" if r.get("min_sample", True) else "yes"], dump1(r))
    for x in _arr(m, "plans"):
        if isinstance(x, str) and shown_plan_value("plan", x):
            v.plans += "- " + x + "\n"
    v.picks.note = "%d picks of the current plan (%s)" % (len(_arr(m, "picks")), p)
    v.calibration.note = ("by day trade score band (regular session); firm = at least %s trades" % js(m, "min_samples"))
    v.buckets.note = "the buckets a pick's confidence comes from: setup x band, band, setup"
    if not v.picks.rows:
        v.picks.add(["", "", "no picks"])
    if not v.calibration.rows:
        v.calibration.add(["", "no calibration yet"])
    if not v.buckets.rows:
        v.buckets.add(["", "no buckets yet"])
    v.groups.note = "regular-session results by group; trader check = the trader's own trades by setup"
    if not v.groups.rows:
        v.groups.add(["", "no groups yet"])
    return v


def add_confidence_column(t, data):
    """Today's picks list gets a Confidence column (after Day_Trade_Score) from the file's picks, by ticker: "70.0" or
    "70.0 (min sample)"; "" when the file has no such pick."""
    if t.col("Confidence") >= 0:
        return
    m, _ = json_io.read_json(confidence_path(data))
    by = {}
    if isinstance(m, dict) and js(m, "schema") == "sip_confidence/2":
        for r in _arr(m, "picks"):
            sym, c = js(r, "symbol"), dec(r, "confidence", 1)
            if not sym or not c or sym in by:
                continue
            by[sym] = c + (" (min sample)" if r.get("min_sample", False) else "")
    at = t.col("Day_Trade_Score")
    pos = len(t.header) if at < 0 else at + 1
    t.header.insert(pos, "Confidence")
    tc = t.col("Ticker")
    for row in t.rows:
        sym = row[tc] if 0 <= tc < len(row) else ""
        if len(row) < pos:
            row.extend([""] * (pos - len(row)))
        row.insert(pos, by.get(sym, ""))


# ---------------- Report ----------------

def report_days(data):
    return dated(os.path.join(data, "reports"), "report_", ".json", False)


@dataclass
class ReportView:
    have: bool = False
    head: str = ""
    text: str = ""
    cores: InfoTable = field(default_factory=InfoTable)


def read_report(data, day):
    v = ReportView()
    v.cores.cols = [("<Core", 140), ("<Scorecard", 560), ("<Gate", 90), ("<Regime", 160), ("Alerts", 60)]
    base = os.path.join(data, "reports", "report_" + day)
    r = None
    if day:
        r, _ = json_io.read_json(base + ".json")
    if not isinstance(r, dict):
        v.head = "no daily report yet (osa report daily)" if not day else "no report for " + day
        v.cores.add(["", "no data"])
        return v
    v.have = True
    v.text = json_io.read_text(base + ".txt") or ""
    al, reg = _obj(r, "all"), _obj(r, "regime")
    v.head = ("day %s   production %s   regime %s" % (js(r, "day"), js(r, "production"), js(reg, "current")) +
              ("\nall cores: " + js(al, "line") if js(al, "line") else ""))
    v.cores.add(["(all cores)", js(al, "line"), "", "", str(len(_arr(r, "alerts")))], v.text or dump1(r))
    cores = _obj(r, "cores")
    for k in sorted(cores):
        c = cores[k] if isinstance(cores[k], dict) else {}
        g, rg = _obj(c, "gate"), _obj(c, "regime")
        regime = js(rg, "declared") + ("" if rg.get("match", True) else " (not " + js(rg, "current") + ")")
        v.cores.add([k, js(c, "line"), js(g, "status"), regime, str(len(_arr(c, "alerts")))], dump1(c))
    return v


# ---------------- System ----------------

def read_readiness(data, now):
    t = InfoTable(cols=[("Check", 55), ("<Status", 60), ("<Name", 200), ("<Scope", 120), ("<Blocks", 60),
                        ("<Reason", 640)])
    rv = read_ready(data, now)
    t.note = rv.line
    t.warn = rv.verdict == "FAIL" or rv.blocks_prod
    r = read_ready_latest(data)
    if isinstance(r, dict):
        for x in _arr(r, "checks"):
            t.add([js(x, "check"), js(x, "status"), js(x, "name"), js(x, "scope"),
                   "yes" if x.get("blocks", False) else "", js(x, "reason")], dump1(x))
    if not t.rows:
        t.add(["", "", "no readiness run yet (osa ready)"])
    return t


def read_services(data):
    t = InfoTable(cols=[("<Service", 120), ("<Level", 60), ("<Provider", 110), ("<Primary", 110), ("<Updated", 160),
                        ("<Last error", 520)])
    for r in read_service_rows(data):
        t.add([r.service, level_name(r.level), r.provider, r.primary, r.updated, r.last_error], row_text(r))
    flags = data_service_flags(data)
    t.note = "every data service on its primary or with no status yet" if not flags else "   |   ".join(flags)
    t.warn = bool(flags)
    owner, _ = json_io.read_json(os.path.join(data, "etc", "feeds_owner.json"))
    who = (json_io.renamed_source(owner.get("owner")) if isinstance(owner.get("owner"), str) else "old_osa") if isinstance(owner, dict) \
        else "old_osa (default)"
    t.note += "   feeds owner: " + who
    if not t.rows:
        t.add(["", "", "no service status yet (services/<service>/status.json)"])
    return t


def read_alert_table(data, max_=500):
    t = InfoTable(cols=[("<Time (ET)", 160), ("<Level", 60), ("<Key", 200), ("<Alert", 700)])
    for a in read_alerts(data, max_):
        t.add([a.time, a.level, a.key, a.text], a.text)
    t.note = "%d newest alerts (var/alerts.jsonl), newest first" % len(t.rows)
    if not t.rows:
        t.add(["", "", "", "no alerts"])
    return t


def audit_day_list(data):
    return list(reversed(audit_days(os.path.join(data, "audit"))))


def read_audit(data, day, max_=2000):
    t = InfoTable(cols=[("Seq", 55), ("<Time (ET)", 160), ("<Type", 140), ("<Actor", 110), ("<Core", 120),
                        ("<Payload", 560)])
    p = os.path.join(data, "audit", day + ".jsonl")
    recs = jsonl(p) if day else []
    for r in reversed(recs):
        if len(t.rows) >= max_:
            break
        pay = jdump(r["payload"]) if "payload" in r else ""
        if len(pay) > 300:
            pay = pay[:300] + "..."
        t.add([js(r, "seq"), js(r, "time"), js(r, "type"), js(r, "actor"), js(r, "core"), pay], dump1(r))
    t.note = "no audit day files yet" if not day else "%d records in %s" % (len(recs), p)
    if not t.rows:
        t.add(["", "", "no audit records"])
    return t


def audit_verify(data):
    d = os.path.join(data, "audit")
    if not os.path.isdir(d):
        return "no audit files yet (%s)" % d
    return verify_all(d).text()


# ---------------- Memory (AI cores, read only) ----------------

def memory_cores(data):
    return [c for c in list_cores(data) if os.path.isdir(ai_memory_folder(data, c))]


def read_memory_versions(data, core):
    t = InfoTable(cols=[("<Version", 130), ("<Current", 60), ("<Saved (ET)", 160), ("<Source", 110), ("Notes B", 70),
                        ("Setups B", 70), ("<Note", 360)])
    folder = ai_memory_folder(data, core)
    if not core or not os.path.isdir(folder):
        t.note = "no AI memory for " + core
        t.add(["", "", "no versions"])
        return t
    mem = FilesAiMemory(folder, core, MemoryCaps(), True)   # read only: nothing made, nothing written
    cur = mem.current_version()
    vs = mem.versions()
    for x in reversed(vs):
        notes = json_io.read_text(os.path.join(folder, "notes", x.id + ".md")) or ""
        t.add([x.id, "*" if x.id == cur else "", x.saved, x.source, str(x.notes_bytes), str(x.setups_bytes), x.note],
              notes or "(no notes file)")
    t.note = ("%d versions, current %s. Read only: a rollback is the owner's command  osa ai memory rollback %s VERSION"
              "  (it adds a version)" % (len(vs), cur or "-", core))
    if not t.rows:
        t.add(["", "", "no versions"])
    return t


# ---------------- News ----------------

@dataclass
class NewsRow:
    id: str = ""
    time: str = ""
    title: str = ""
    summary: str = ""
    url: str = ""
    publisher: str = ""
    api: str = ""
    rating: str = ""
    rule: str = ""
    kind: str = ""
    symbols: list = field(default_factory=list)
    apis: list = field(default_factory=list)
    tags: list = field(default_factory=list)
    t: int = 0
    hot: bool = False
    hot_verdict: str = ""
    hot_rating_after: str = ""
    hot_detail: str = ""


RATING_RANK = {"explode": 6, "up_lot": 5, "up_little": 4, "down_little": 3, "down_lot": 2, "dumped": 1}


class NewsTail:
    """A day's items as the file grows (only the bytes appended since the last read are parsed; a torn last line
    waits)."""

    def __init__(self):
        self._path = self._source = self._day = ""
        self._offset = 0
        self._hot_mtime = -1
        self._bad = 0
        self._rows = []
        self._at = {}
        self._hot = {}

    def open(self, data, osa_data, day):
        """The twin's store first (news/items/<day>.jsonl), else the engine's (db/news/store/<day>/news.jsonl, then
        news/store/)."""
        own = os.path.join(data, "news", "items", day + ".jsonl")
        osa = os.path.join(osa_data, "db", "news", "store", day, "news.jsonl")
        old = os.path.join(osa_data, "news", "store", day, "news.jsonl")
        p = src = ""
        if os.path.exists(own):
            p, src = own, "osa_prod news store"
        elif os.path.exists(osa):
            p, src = osa, "old_osa news store (read only)"
        elif os.path.exists(old):
            p, src = old, "old_osa news store (read only)"
        if p == self._path and day == self._day:
            return
        self._path, self._source, self._day = p, src, day
        self._offset = self._bad = 0
        self._rows, self._at = [], {}

    def items(self):
        return self._rows

    def path(self):
        return self._path

    def source(self):
        return self._source

    def bad_lines(self):
        return self._bad

    def refresh(self):
        """True when something changed."""
        if not self._path:
            return False
        try:
            with open(self._path, "rb") as f:
                f.seek(0, os.SEEK_END)
                size = f.tell()
                if size < self._offset:   # rewritten: read again from the start
                    self._offset = self._bad = 0
                    self._rows, self._at = [], {}
                if size == self._offset:
                    return False
                f.seek(self._offset)
                buf = f.read(size - self._offset)
        except OSError:
            return False
        end = buf.rfind(b"\n")
        if end < 0:
            return False   # only a torn (in progress) line: wait for its end
        from osa.data.news import item as news_item
        changed = False
        for raw in buf[:end].split(b"\n"):
            if not raw:
                continue
            it = news_item.from_line(raw.decode("utf-8", "surrogateescape"))
            if it is None:
                self._bad += 1
                continue
            r = NewsRow(id=it.id, t=it.time, time=ts_et(it.time), title=it.title, summary=it.summary, url=it.url,
                        publisher=it.publisher, api=it.api, apis=list(it.apis), rating=it.rating, rule=it.rating_rule,
                        kind=it.kind, symbols=list(it.symbols), tags=list(it.tags))
            if r.id in self._at:
                self._rows[self._at[r.id]] = r
            else:
                self._at[r.id] = len(self._rows)
                self._rows.append(r)
            changed = True
        self._offset += end + 1
        if changed:
            self._apply_hot()
        return changed

    def refresh_hot(self, osa_data):
        """The engine's hot list (news/hot/hot_list.json, read only): marks items hot; true when it changed."""
        p = os.path.join(osa_data, "news", "hot", "hot_list.json")
        try:
            m = os.stat(p).st_mtime_ns
        except OSError:
            m = -1
        if m == self._hot_mtime:
            return False
        self._hot_mtime = m
        self._hot = {}
        doc, _ = json_io.read_json(p) if m >= 0 else (None, "")
        for e in _arr(doc, "items"):
            i = js(e, "id")
            if not i:
                continue
            if i not in self._hot or RATING_RANK.get(js(e, "rating"), 0) > RATING_RANK.get(js(self._hot[i], "rating"), 0):
                self._hot[i] = e
        self._apply_hot()
        return True

    def _apply_hot(self):
        for r in self._rows:
            e = self._hot.get(r.id)
            r.hot = e is not None
            if e is None:
                r.hot_verdict = r.hot_rating_after = r.hot_detail = ""
                continue
            chk = _obj(e, "check")
            r.hot_verdict, r.hot_rating_after, r.hot_detail = js(chk, "verdict"), js(chk, "rating_after"), dump1(e)


@dataclass
class NewsFilter:
    rating: str = ""
    api: str = ""
    session: str = ""   # pre | day | after | overnight
    ticker: str = ""
    hot_only: bool = False


def news_session(t):
    """pre (04:00-09:30), day, after (16:00-20:00), overnight (US Eastern)."""
    m = cal.to_et(t).minute
    if 240 <= m < 570:
        return "pre"
    if 570 <= m < 960:
        return "day"
    if 960 <= m < 1200:
        return "after"
    return "overnight"


def filter_news(items, f):
    """Newest first."""
    out = []
    for r in items:
        if f.rating and r.rating != f.rating:
            continue
        if f.api and r.api != f.api and f.api not in r.apis:
            continue
        if f.session and news_session(r.t) != f.session:
            continue
        if f.ticker and f.ticker not in r.symbols:
            continue
        if f.hot_only and not r.hot:
            continue
        out.append(r)
    out.sort(key=lambda r: r.t, reverse=True)   # stable
    return out


def news_detail(r):
    s = (r.title + "\n\n" + r.time + " ET   " + ", ".join(r.symbols) + "\npublisher " + r.publisher + "   sources " +
         ", ".join(r.apis or [r.api]) + "   kind " + r.kind + ("   tags " + ", ".join(r.tags) if r.tags else "") +
         "\nrating " + (r.rating or "-") + (" (" + r.rule + ")" if r.rule else "") + "\n")
    if r.summary:
        s += "\n" + r.summary + "\n"
    if r.url:
        s += "\n" + r.url + "\n"
    if r.hot:
        s += ("\nHOT: check " + r.hot_verdict + (", rating after the check " + r.hot_rating_after
                                                 if r.hot_rating_after else "") + "\n" + r.hot_detail + "\n")
    return s


def news_days(data, osa_data):
    """Newest first."""
    days = set(dated(os.path.join(data, "news", "items"), "", ".jsonl", False))
    days.update(dated(os.path.join(osa_data, "db", "news", "store"), "", "", True))
    days.update(dated(os.path.join(osa_data, "news", "store"), "", "", True))
    return sorted(days, reverse=True)


def read_news_sources(data, now):
    """The news service: news/status.json (overall) and every source's news/status/<source>.json, with the news
    chain's service status in the note."""
    t = InfoTable(cols=[("<Source", 110), ("<State", 90), ("<Last success", 160), ("<Last new item", 160),
                        ("Fails", 50), ("<Next try", 160), ("Today", 80), ("<Last error", 420)])
    overall, _ = json_io.read_json(os.path.join(data, "news", "status.json"))
    have = isinstance(overall, dict)
    srcs = _obj(overall, "sources") if have else {}
    d = os.path.join(data, "news", "status")
    try:
        names = sorted(n[:-5] for n in os.listdir(d) if n.endswith(".json"))
    except OSError:
        names = []
    for n in names:
        s, _ = json_io.read_json(os.path.join(d, n + ".json"))
        s = s if isinstance(s, dict) else {}
        o = _obj(srcs, n)
        state = ("STALE" if o.get("stale", False) else "FAILING" if o.get("failing", False)
                 else "ok" if n in srcs else "not checked")
        t.add([n, state, ts_et(jll(s, "last_success")), ts_et(jll(s, "last_new_at")), js(s, "failures_in_row"),
               ts_et(jll(s, "next_try")), js(s, "items_today") + " / " + js(s, "new_today"), js(s, "last_error")],
              dump1(s))
    if not have:
        t.note = "news: no check yet (news/status.json)"
    else:
        age = now - jll(overall, "time")
        t.note = ("news " + ("STALE: " + js(overall, "reason") if overall.get("stale", False) else "ok") + ", checked " +
                  js(overall, "time_et") + " (%d min ago)" % int(age / 60))
        t.warn = overall.get("stale", False) or age > 15 * 60
    for r in read_service_rows(data):
        if r.service == "news":
            t.note += "   chain: " + row_text(r)
            if r.level not in (LEVEL_PASS, LEVEL_NONE):
                t.warn = True
    if not t.rows:
        t.add(["", "no source status yet (news/status/<source>.json)"])
    return t
