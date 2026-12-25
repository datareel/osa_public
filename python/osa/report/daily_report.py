# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""daily_report: `osa report daily`. Built read only from a data root and the stock project's ledgers: every day
core's scorecard (sip_rules, simple_rules, ai_trader; the hold cores are listed as not scored), the scorecard of all
cores together, and the stock project's baseline for the same days. build_daily_report writes nothing;
apply_daily_report / run_daily_scoring write where they are told to."""
import math
import os
import time

from osa.calendar import market as cal
from osa.core import json_io
from osa.core.cnum import jvalue
from osa.report import gate as G
from osa.report import scorecard as S
from osa.report.prod_review import VirtualSnapshotReader, filter_line, filter_values, reconcile_day, refused_by_reason
from osa.report.ready_guard import read_ready_runs, ready_line
from osa.report.regime_guard import entry_guards_for, read_regime, regime_matches
from osa.settings.settings import CoreConfig, is_hold_model, is_sip_rules_model, load_core_file, model_name

CANDIDATE_MIN_DAYS = 5


class ReportOptions:
    def __init__(self, prod_data="", osa_data="", day="", now=0):
        self.prod_data, self.osa_data, self.day, self.now = prod_data, osa_data, day, now


class ReportCore:
    def __init__(self, name):
        self.name = name
        self.cfg = CoreConfig()
        self.config_ok = False
        self.config_error = ""
        self.production = False
        self.days = []
        self.card = S.Scorecard()


def registry_production(prod_data):
    j, _ = json_io.read_json(os.path.join(prod_data, "cores", "registry.json"))
    if not isinstance(j, dict):
        return ""
    return j["production"] if isinstance(j.get("production"), str) else ""


def _dirs(p):
    try:
        return [e for e in os.scandir(p) if e.is_dir()]
    except OSError:
        return []


def newest_report_day(prod_data):
    best = ""
    for c in _dirs(os.path.join(prod_data, "cores")):
        for d in _dirs(c.path):
            x = cal.parse_date(d.name)
            if x is not None and cal.iso(x) == d.name and d.name > best:
                best = d.name
    return best


def _num(r, k):
    v = r.get(k) if isinstance(r, dict) else None
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0.0


def hold_core_row(prod_data, name, cfg, day):
    """A407: a hold core's part of the report, from its own journal (the "equity" record of each evening step) and
    book. It is not a day core: its days are changes of a running account, so it is never in the day scorecards, the
    sum of all cores, the go-live gate or the PROD candidates."""
    folder = os.path.join(prod_data, "cores", name, "hold")
    by = {}   # the last record of a day wins (a repeated evening step)
    for r in json_io.read_jsonl(folder + "/journal.jsonl")[0]:
        if not isinstance(r, dict) or r.get("type", "") != "equity":
            continue
        d = r.get("day", "")
        if not isinstance(d, str) or len(d) != 10 or d > day:
            continue
        by[d] = (d, _num(r, "equity"), _num(r, "realized"), _num(r, "unrealized"), int(_num(r, "positions_open")))
    x = {"model": model_name(cfg.model), "enabled": cfg.enabled, "days": len(by), "have_day": day in by}
    if not by:
        x["line"] = "no evening step up to " + day
        return x
    start = cfg.hold.virtual_cash
    wins = losses = 0
    book, _ = json_io.read_json(folder + "/book.json")
    if isinstance(book, dict):
        if isinstance(book.get("settings"), dict) and _num(book["settings"], "virtual_cash") > 0:
            start = _num(book["settings"], "virtual_cash")   # the cash the book started with
        if isinstance(book.get("closed"), list):
            for c in book["closed"]:
                cl = c.get("closed", "") if isinstance(c, dict) else ""
                if not isinstance(c, dict) or not isinstance(cl, str) or cl[:10] > day or _num(c, "invested") <= 0:
                    continue
                wins += _num(c, "realized") > 0
                losses += _num(c, "realized") < 0
    days = sorted(by)
    nd, eq, realized, unrealized, open_n = by[days[-1]]
    before = week_start = start   # the equity before the newest day, and before its week
    for k in days:
        if k < nd:
            before = by[k][1]
        if S.week_of(k) < S.week_of(nd):
            week_start = by[k][1]
    fd = S.fmt_dollars
    x.update({"asof": nd, "equity": eq, "day_change": eq - before, "week_change": eq - week_start, "total": eq - start,
              "realized": realized, "unrealized": unrealized, "open": open_n, "wins": wins, "losses": losses})
    x["line"] = (("" if nd == day else "last step " + nd + ": ") + "day " + fd(eq - before) + ", week " +
                 fd(eq - week_start) + ", since the start " + fd(eq - start) + " (equity " + fd(eq)[1:] + "); " +
                 str(open_n) + " open " + fd(unrealized) + ", closed " + str(wins) + " won / " + str(losses) +
                 " lost, realized " + fd(realized) + ("" if cfg.enabled else "; DISABLED"))
    return x


def load_report_cores(prod_data, day, notes=None, holds=None):
    out = []
    prod = registry_production(prod_data)
    names = sorted(c.name for c in _dirs(os.path.join(prod_data, "cores")) if os.path.exists(os.path.join(c.path, "core.json")))
    for n in names:
        rc = ReportCore(n)
        rc.production = n == prod
        cfg, errs = load_core_file(os.path.join(prod_data, "cores", n, "core.json"))
        rc.config_ok = cfg is not None
        if cfg is None:
            rc.cfg = CoreConfig()
            rc.cfg.name = n
            rc.config_error = "; ".join(errs)
            if notes is not None:
                notes.append(n + ": core.json refused (" + rc.config_error + "); scored with the default limits")
        else:
            rc.cfg = cfg
        if is_hold_model(rc.cfg.model):
            if holds is not None:
                holds[n] = hold_core_row(prod_data, n, rc.cfg, day)
            continue
        rc.days = S.read_core_days(prod_data, n, day)
        rc.card = S.score_days(n, rc.days, day, rc.cfg.trade.max_daily_loss)
        rc.card.model = rc.cfg.model
        rc.card.production = rc.production
        out.append(rc)
    out.sort(key=lambda c: not c.production)   # stable: the production core first, then by name
    return out


def sum_days(cores):
    by = {}
    for c in cores:
        for d in c.days:
            x = by.get(d.day)
            if x is None:
                x = S.DayResult(d.day)
                x.realized, x.ai_cost, x.net = d.realized, d.ai_cost, d.net
                x.round_trips, x.wins, x.losses, x.finished = d.round_trips, d.wins, d.losses, d.finished
                by[d.day] = x
                continue
            x.realized += d.realized
            x.ai_cost += d.ai_cost
            x.net += d.net
            x.round_trips += d.round_trips
            x.wins += d.wins
            x.losses += d.losses
            x.finished = x.finished and d.finished
    return [by[k] for k in sorted(by)]


def build_daily_report(o):
    notes = []
    day = o.day or newest_report_day(o.prod_data)
    rep = {"schema": "osa_report/1", "day": day}
    holds = {}
    cores = load_report_cores(o.prod_data, day, notes, holds)
    rep["hold_cores"] = holds
    prod = ""
    jc = {}
    all_days = set()
    for c in cores:
        if c.production:
            prod = c.name
        x = c.card.to_json()
        ds = [d.day for d in c.days]
        all_days.update(ds)
        x["days_detail"] = [d.to_json() for d in c.days]
        x["line"] = c.card.line()
        x["osa_core"] = c.cfg.osa_core
        b = S.old_osa_baseline(o.osa_data, c.cfg.osa_core, ds, "old_osa " + (c.cfg.osa_core or "PROD"))
        x["baseline"] = b.to_json()
        x["baseline"]["line"] = b.line()
        jc[c.name] = x
    rep["production"] = prod
    now = o.now or int(time.time())
    alerts = []
    for c in cores:
        x = jc[c.name]
        al = [a.to_json() for a in G.score_alerts(c.card, c.production)]
        alerts += [dict(a) for a in al]
        x["alerts"] = al
        x["gate"] = G.gate_from_scorecard(c.card, c.cfg, c.production, now).to_json()
    rep["alerts"] = alerts
    cur = read_regime(o.osa_data, o.prod_data, day)
    rep["regime"] = {"day": day, "current": cur.label, "why": cur.why}
    for c in cores:
        m, why = regime_matches(c.cfg, cur)
        g = {"declared": c.cfg.regime, "current": cur.label, "match": m, "why": why}
        gs, _ = G.read_gate(o.prod_data, c.name)
        guards = entry_guards_for(c.cfg, c.production, cur, gs)
        gl = "; ".join(x.kind + (" enforced (no new entries)" if x.enforce else " shadow (logged, trades)") for x in guards)
        g["guard"] = gl or "none"
        jc[c.name]["regime"] = g
    rep["cores"] = jc
    # what the filters saved or cost on the day, when the learning tables have it (read only)
    rep["filters"] = filter_values(o.prod_data, day)
    pr = None
    for c in cores:
        if not c.production:
            continue
        folder = os.path.join(o.prod_data, "cores", c.name, day)
        pr = {"core": c.name, "day": day, "model": c.cfg.model, "has_day": c.card.have_today,
              "today": c.card.today.to_json() if c.card.have_today else None,
              "trades": c.card.today.trades if c.card.have_today else [], "scorecard": c.card.line(),
              "refused": refused_by_reason(folder),
              "reconcile": reconcile_day(folder, c.name, day, VirtualSnapshotReader()) if c.card.have_today else None,
              "gate": jc[c.name]["gate"], "regime": jc[c.name]["regime"], "alerts": jc[c.name]["alerts"],
              "weeks": [w.to_json() for w in c.card.weeks]}
    if pr is None and prod:
        notes.append("production core " + prod + " is not a scored day core")
    nxt = S.next_trading_day(day)
    nr = read_regime(o.osa_data, o.prod_data, nxt)
    gates = {c.name: jc[c.name]["gate"] for c in cores}
    cand = prod_candidates(cores, day, nr if nr.label != "unknown" else cur, gates)
    cand["regime_day"] = nxt if nr.label != "unknown" else day
    rep["candidates"] = cand
    rep["ai_vs_rules"] = ai_vs_rules(cores, day)
    rep["prod_review"] = pr
    mdl = 0.0
    for c in cores:
        mdl += c.cfg.trade.max_daily_loss
    allc = S.score_days("all", sum_days(cores), day, math.nan if not cores else mdl)
    allc.model = "all"
    rep["all"] = allc.to_json()
    rep["all"]["line"] = allc.line()
    pb = S.old_osa_baseline(o.osa_data, "", sorted(all_days), "PROD")
    rep["baseline_prod"] = pb.to_json()
    rep["baseline_prod"]["line"] = pb.line()
    rd = []
    for run in read_ready_runs(o.prod_data, day):
        fails = []
        for x in run.get("checks") or []:
            if jvalue(x, "status", "") != "FAIL":
                continue
            # one short line: the run's own file has it all
            why = (jvalue(x, "name", "") + ": " + jvalue(x, "reason", "")).replace("\n", " ").replace("\r", " ") \
                .replace("\t", " ")
            b = why.encode("utf-8")
            if len(b) > 240:
                cut = 237
                while cut > 0 and (b[cut] & 0xC0) == 0x80:
                    cut -= 1
                why = b[:cut].decode("utf-8", "replace") + "..."
            fails.append(why)
        rd.append({"run": jvalue(run, "run", ""), "verdict": jvalue(run, "verdict", ""),
                   "blocks_prod": jvalue(run, "blocks_prod", False), "line": ready_line(run), "fails": fails})
    rep["readiness"] = rd
    rep["notes"] = notes
    return rep


def _order(r):
    prod = r.get("production", "")
    v = [prod] if prod and prod in r["cores"] else []
    return v + [k for k in sorted(r["cores"]) if k != prod]


def _pct(v):
    return S.fmt_pct(float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else math.nan)


def _f(j, k):
    return jvalue(j, k, 0.0)


def render_report_text(r):
    o = ["OSA daily report %s (virtual)\n" % r.get("day", "")]
    if "readiness" in r:
        o.append("\nReadiness (osa ready):%s\n" % (" no run this day" if not r["readiness"] else ""))
        for x in r["readiness"]:
            o.append("  %s\n" % x.get("line", ""))
            for f in x["fails"]:
                o.append("    FAIL %s\n" % f)
    pr = r.get("prod_review")
    if isinstance(pr, dict):
        o.append("\nPROD review: %s (%s)\n" % (pr.get("core", ""), pr.get("model", "")))
        g = pr.get("regime")
        if isinstance(g, dict):
            o.append("  regime: declared %s, current %s -> %s\n" % (g.get("declared", ""), g.get("current", ""), g.get("why", "")))
            if "guard" in g:
                o.append("  guard: %s\n" % g.get("guard", ""))
        t = pr.get("today")
        if isinstance(t, dict):
            o.append("  day: realized %s, AI cost %s, net %s %s, %d round trips%s\n" % (
                S.fmt_dollars(_f(t, "realized")), S.fmt_dollars(-_f(t, "ai_cost")), S.fmt_dollars(_f(t, "net")),
                t.get("color", ""), jvalue(t, "round_trips", 0), "" if jvalue(t, "finished", False) else " (in progress)"))
        else:
            o.append("  no day folder for %s\n" % r.get("day", ""))
        for t in pr["trades"]:
            o.append("    %s%s %s\n" % (t.get("symbol", ""), " (short)" if t.get("side", "") == "short" else "",
                                        S.fmt_dollars(_f(t, "pnl"))))
        o.append("  scorecard: %s\n" % pr.get("scorecard", ""))
        if pr.get("weeks"):
            o.append("  weeks:" + "".join(" %s %s %s%s;" % (w.get("week", ""), S.fmt_dollars(_f(w, "net")), w.get("color", ""),
                                                          "" if jvalue(w, "complete", False) else " (open)")
                                          for w in pr["weeks"]) + "\n")
        o.append("  refused entries by reason:%s\n" % (" none" if not pr["refused"] else ""))
        for k in sorted(pr["refused"]):
            o.append("    %d x %s\n" % (pr["refused"][k], k))
        rc = pr.get("reconcile")
        if isinstance(rc, dict):
            if rc.get("broker") is None:
                o.append("  journal vs broker: %s\n" % rc.get("note", ""))
            elif rc.get("ok", False):
                o.append("  journal vs broker (%s): no difference\n" % rc.get("source", ""))
            else:
                o.append("  journal vs broker (%s): DIFFERENCES\n" % rc.get("source", ""))
                for d in rc["differences"]:
                    o.append("    %s\n" % d)
        o.append("  go-live gate: %s\n" % pr["gate"].get("status", ""))
    fv = r.get("filters")
    if isinstance(fv, dict):
        o.append("\nFilters on %s (learning tables: refused entries and day-long waits, as if taken at the plan)\n"
                 % r.get("day", ""))
        if not fv:
            o.append("  none for this day in the learning tables yet\n")
        for k in sorted(fv):
            o.append("  %s: %s\n" % (k, filter_line(fv[k])))
    o.append("\nScorecards (net after costs; AI cost counted for AI cores)\n")
    for name in _order(r):
        c = r["cores"][name]
        o.append("  %s%s (%s): %s\n" % (name, " [PROD]" if c.get("production", False) else "", c.get("model", ""), c.get("line", "")))
        if "baseline" in c:
            o.append("      baseline: %s\n" % c["baseline"].get("line", ""))
        g = c.get("regime")
        if isinstance(g, dict) and (g.get("declared", "any") != "any" or g.get("guard", "none") != "none"):
            o.append("      regime: declared %s, %s; guard %s\n" % (g.get("declared", ""), g.get("why", ""), g.get("guard", "")))
    if "all" in r:
        o.append("  all cores: %s\n" % r["all"].get("line", ""))
    if "baseline_prod" in r:
        o.append("  %s\n" % r["baseline_prod"].get("line", ""))
    if r.get("hold_cores"):
        o.append("\nHold cores (TAM / FAM: changes of a running account at each evening's prices, before AI cost)\n")
        for k, v in r["hold_cores"].items():
            o.append("  %s (%s): %s\n" % (k, v.get("model", ""), v.get("line", "")))
    c = r.get("candidates")
    if isinstance(c, dict):
        o.append("\nPROD candidates (regime %s for %s; last %d trading days; promotion is an owner command, never automatic)\n"
                 % (c.get("regime", ""), c.get("regime_day", ""), jvalue(c, "window_days", 10)))
        p = c.get("production")
        if isinstance(p, dict):
            o.append("  PROD %s (declares %s): win days %s, net %s%s\n" % (
                p.get("core", ""), p.get("declared", ""), _pct(p["window"].get("win_pct")),
                S.fmt_dollars(_f(p["window"], "net")), "" if not p.get("note", "") else "; " + p.get("note", "")))
        for x in c["ranked"]:
            w = x["window"]
            rank = x.get("rank")
            o.append("  %s %s (%s, declares %s): win days %s of %d traded, net %s, worst %s, red weeks %d%s\n" % (
                "%d." % rank if isinstance(rank, int) else "-", x.get("core", ""), x.get("model", ""), x.get("declared", ""),
                _pct(w.get("win_pct")), jvalue(w, "traded", 0), S.fmt_dollars(_f(w, "net")), S.fmt_dollars(_f(w, "worst")),
                jvalue(w, "red_weeks", 0), "" if not x.get("why", "") else " [" + x.get("why", "") + "]"))
        o.append("  -> %s\n" % c.get("text", ""))
    a = r.get("ai_vs_rules")
    if isinstance(a, dict):
        o.append("\nAI vs rules (core days pooled; net after AI costs)\n")
        o.append("  window   group  traded  win days  net          worst                  red weeks\n")
        for n in ("5", "10", "20"):
            if n not in a["windows"]:
                continue
            for g in ("ai", "rules"):
                w = a["windows"][n][g]
                worst = S.fmt_dollars(_f(w, "worst")) + ("" if not w.get("worst_day", "") else " " + w.get("worst_day", ""))
                o.append("  %-8s %-6s %6d  %8s  %-11s  %-21s  %d\n" % (n + " d", g, jvalue(w, "traded", 0), _pct(w.get("win_pct")),
                                                                      S.fmt_dollars(_f(w, "net")), worst, jvalue(w, "red_weeks", 0)))
    o.append("\nWeeks (net after costs; open = not complete yet)\n")
    for name in _order(r):
        c = r["cores"][name]
        w = c["weeks"]
        s = "".join(" %s %s %s%s;" % (x.get("week", ""), S.fmt_dollars(_f(x, "net")), x.get("color", ""),
                                      "" if jvalue(x, "complete", False) else " (open)") for x in w[-4:])
        o.append("  %s:%s red weeks in a row %d; gate %s\n" % (name, s or " none", jvalue(c, "red_weeks_in_row", 0),
                                                             c["gate"].get("status", "")))
    o.append("\nAlerts (PROD: to the alert path; dev cores: report lines only)\n")
    if not r.get("alerts"):
        o.append("  none\n")
    else:
        for x in r["alerts"]:
            o.append("  [%s] %s\n" % ("PROD alert" if x.get("push", False) else "report only", x.get("text", "")))
    if r.get("notes"):
        o.append("\nNotes\n")
        for n in r["notes"]:
            o.append("  %s\n" % n)
    return "".join(o)


def _gate_status(gates, name):
    return jvalue(gates[name], "status", "no_data") if name in gates else "no_data"


def prod_candidates(cores, day, current, gates):
    win = set(S.trading_days_back(day, 10))
    rows = []
    prod = None
    for c in cores:
        if c.production:
            prod = c
            continue
        w = S.window_score(c.days, win)
        enough = w.traded >= CANDIDATE_MIN_DAYS
        match, why = regime_matches(c.cfg, current)
        gate = _gate_status(gates, c.name)
        eligible = match and gate != "fail"
        reason = ("regime: " + why if not match else "fails the go-live gate" if gate == "fail" else
                  "" if enough else "fewer than %d traded days in the window" % CANDIDATE_MIN_DAYS)
        rows.append({"core": c.name, "model": c.cfg.model, "declared": c.cfg.regime, "why": reason,
                     "eligible": eligible, "enough": enough, "w": w})

    import functools

    def cmp(a, b):
        def lt(x, y):
            return -1 if x else 1
        if a["eligible"] != b["eligible"]:
            return -1 if a["eligible"] else 1
        if a["enough"] != b["enough"]:
            return -1 if a["enough"] else 1
        wa = a["w"].win_pct if math.isfinite(a["w"].win_pct) else -1
        wb = b["w"].win_pct if math.isfinite(b["w"].win_pct) else -1
        if math.fabs(wa - wb) > 1e-9:
            return -1 if wa > wb else 1
        if math.fabs(a["w"].net - b["w"].net) > 1e-9:
            return -1 if a["w"].net > b["w"].net else 1
        if math.fabs(a["w"].worst - b["w"].worst) > 1e-9:
            return -1 if a["w"].worst > b["w"].worst else 1
        if a["w"].red_weeks != b["w"].red_weeks:
            return -1 if a["w"].red_weeks < b["w"].red_weeks else 1
        return -1 if a["core"] < b["core"] else (1 if a["core"] > b["core"] else 0)
    rows.sort(key=functools.cmp_to_key(cmp))
    out = {"regime": current.label, "window_days": 10, "min_traded_days": CANDIDATE_MIN_DAYS}
    pw = S.WindowScore()
    prod_ok = True
    prod_note = ""
    if prod is not None:
        pw = S.window_score(prod.days, win)
        m, why = regime_matches(prod.cfg, current)
        gate = _gate_status(gates, prod.name)
        prod_ok = m and gate != "fail"
        prod_note = ("its regime does not match (" + why + ")" if not m else
                     "it fails the go-live gate" if gate == "fail" else "")
        out["production"] = {"core": prod.name, "declared": prod.cfg.regime, "window": pw.to_json(), "ok": prod_ok,
                             "note": prod_note}
    else:
        out["production"] = None
    ranked = []
    rank = 0
    rec = ""
    for r in rows:
        x = {"core": r["core"], "model": r["model"], "declared": r["declared"], "eligible": r["eligible"],
             "enough_days": r["enough"], "window": r["w"].to_json(), "why": r["why"]}
        if r["eligible"]:
            rank += 1
            x["rank"] = rank
        else:
            x["rank"] = None
        ranked.append(x)
        if rec or not r["eligible"] or not r["enough"] or r["w"].net <= 0:
            continue
        pwp = pw.win_pct if math.isfinite(pw.win_pct) else -1
        if prod is None or not prod_ok or r["w"].win_pct > pwp + 1e-9 or r["w"].net > pw.net + 1e-9:
            rec = r["core"]
    out["ranked"] = ranked
    out["recommend"] = rec
    pn = prod.name if prod is not None else "(none)"
    if rec:
        out["text"] = ("consider promoting %s (the owner's command: osa core promote %s); PROD %s%s"
                       % (rec, rec, pn, "" if not prod_note else ": " + prod_note))
    else:
        out["text"] = ("keep %s: no dev core with enough days, a positive net and a better record%s"
                       % (pn, "" if not prod_note else " (note: " + prod_note + ")"))
    return out


def ai_vs_rules(cores, day):
    out = {"windows": {}, "groups": {"ai": [], "rules": []}}
    for c in cores:
        if c.cfg.model == "ai_trader":
            out["groups"]["ai"].append(c.name)
        elif is_sip_rules_model(c.cfg.model):
            out["groups"]["rules"].append(c.name)
    for n in (5, 10, 20):
        wd = S.trading_days_back(day, n)
        win = set(wd)
        wj = {"from": wd[0] if wd else "", "to": day}
        for g in ("ai", "rules"):
            pool = S.WindowScore()
            per = {}
            for c in cores:
                ai = c.cfg.model == "ai_trader"
                if (g == "ai") != ai or (not ai and not is_sip_rules_model(c.cfg.model)):
                    continue
                w = S.window_score(c.days, win)
                per[c.name] = w.to_json()
                pool.days += w.days
                pool.traded += w.traded
                pool.green += w.green
                pool.red += w.red
                pool.net += w.net
                pool.red_weeks += w.red_weeks
                if w.worst < pool.worst:
                    pool.worst = w.worst
                    pool.worst_day = c.name + " " + w.worst_day
            if pool.traded:
                pool.win_pct = 100.0 * pool.green / pool.traded
            wj[g] = pool.to_json()
            wj[g]["cores"] = dict(sorted(per.items()))
        out["windows"][str(n)] = wj
    return out


class ApplyResult:
    def __init__(self):
        self.gates = self.pushed = self.report_only = 0
        self.notes = []


def apply_daily_report(r, gate_root, alerts, now):
    """Each core's gate status to <gate_root>/cores/<core>/var/gate.json, and the production core's alerts to alerts
    (each key once). gate_root "" or alerts None: that part skipped. Dev cores' alerts are never pushed."""
    a = ApplyResult()
    if gate_root:
        for k in sorted(r["cores"]):
            g = G.GateStatus.from_json(r["cores"][k].get("gate"))
            if g is None:
                continue
            ok, why = G.write_gate(gate_root, g)
            if ok:
                a.gates += 1
            else:
                a.notes.append(k + ": gate not written: " + why)
    for x in r.get("alerts", []):
        if not jvalue(x, "push", False):
            a.report_only += 1
            continue
        if alerts is not None and G.raise_once(alerts, jvalue(x, "key", ""), jvalue(x, "level", "warn"), jvalue(x, "text", ""), now):
            a.pushed += 1
            a.notes.append("alert: " + jvalue(x, "text", ""))
    return a


def run_daily_scoring(o, alerts):
    """The manager's day end: build the report, write <prod_data>/reports/report_<day>.{json,txt}, apply it"""
    r = build_daily_report(o)
    now = o.now or int(time.time())
    d = os.path.join(o.prod_data, "reports")
    day = r.get("day") or "none"
    notes = []
    if not json_io.atomic_write(d + "/report_" + day + ".json", json_io.dump1(r) + "\n")[0] or \
            not json_io.atomic_write(d + "/report_" + day + ".txt", render_report_text(r))[0]:
        notes.append("report: cannot write " + d)
    b = apply_daily_report(r, o.prod_data, alerts, now)
    b.notes = notes + b.notes
    b.notes.append("report %s: %d gate files, %d PROD alerts, %d dev report lines" % (day, b.gates, b.pushed, b.report_only))
    return b
