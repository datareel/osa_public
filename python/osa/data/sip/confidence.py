# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""confidence: the SIP confidence model and the session scores from the plan outcome records (outcomes.py). The
confidence level keeps the producer's formula (55 win rate + 30 expectancy + 15 / 5 calibration, scaled down under
20 trades, the labels); each pick of the current plan gets its own confidence from its setup / score band bucket.
  screeners/sip/validation/sip_confidence.json, .inc.html, .html
  screeners/sip/validation/sip_session_scores.json, .inc.html, _public.inc.html, .html"""
import json
import math

from osa.core import json_io
from osa.data.sip.outcomes import NAN, PHASES, WIN, num, round_n, rstr, score_band

MIN_SAMPLE = 20       # the firm-read count
OWN_MIN = 100         # osa_prod's own taken regular-session records before the seed is dropped
HISTORY_DAYS, SHOWN_DAYS = 30, 10


def _fin(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _mean(v):
    s = 0.0
    for x in v:
        s += x
    return s / len(v) if v else 0.0


def _fmtf(v, n):
    return "%.*f" % (n, v)


def _dump2(j):
    return json.dumps(j, indent=2, sort_keys=True, ensure_ascii=False)


# ---------------- stats ----------------

class Stats:
    def __init__(self):
        self.picks = self.taken = self.wins = self.r_trades = 0
        self.win_rate = self.avg_win = self.avg_loss = self.expectancy = self.avg_dollars = None
        self.avg_r = self.target_rate = self.stop_rate = self.flat_rate = None
        self.min_sample = True

    def to_json(self):
        return {"picks": self.picks, "taken": self.taken, "wins": self.wins, "win_rate": self.win_rate,
                "avg_win": self.avg_win, "avg_loss": self.avg_loss, "expectancy": self.expectancy,
                "avg_dollars": self.avg_dollars, "avg_r": self.avg_r, "r_trades": self.r_trades,
                "target_rate": self.target_rate, "stop_rate": self.stop_rate, "flat_rate": self.flat_rate,
                "min_sample": self.min_sample}


def stats_of(rows, min_samples=MIN_SAMPLE):
    s = Stats()
    s.picks = len(rows)
    nets, wins, losses, dol, rs = [], [], [], [], []
    tg = st = fl = 0
    for r in rows:
        if not r.entered:
            continue
        s.taken += 1
        dol.append(r.net_dollars)
        if _fin(r.net_pct):
            nets.append(r.net_pct)
            (wins if r.net_pct > WIN else losses).append(r.net_pct)
        if _fin(r.r_mult):
            rs.append(r.r_mult)
        if r.result == "target":
            tg += 1
        elif r.result == "stop":
            st += 1
        elif r.result == "flat":
            fl += 1
    s.wins = len(wins)
    if nets:
        s.win_rate = round_n(len(wins) / float(len(nets)), 4)
        s.expectancy = round_n(_mean(nets), 4)
    if wins:
        s.avg_win = round_n(_mean(wins), 4)
    if losses:
        s.avg_loss = round_n(_mean(losses), 4)
    if s.taken:
        s.avg_dollars = round_n(_mean(dol), 2)
        s.target_rate = round_n(tg / float(s.taken), 4)
        s.stop_rate = round_n(st / float(s.taken), 4)
        s.flat_rate = round_n(fl / float(s.taken), 4)
    s.r_trades = len(rs)
    if rs:
        s.avg_r = round_n(_mean(rs), 4)
    s.min_sample = s.taken < min_samples
    return s


class Level:
    def __init__(self):
        self.score = 0.0
        self.label, self.basis = "No data", "No validated trades yet"
        self.sample = 0
        self.provisional = True

    def to_json(self):
        return {"score": self.score, "label": self.label, "sample": self.sample, "provisional": self.provisional,
                "basis": self.basis}


def label_of_score(s):
    return "High" if s >= 70 else "Moderate" if s >= 45 else "Low" if s >= 20 else "Very low"


def confidence_level(o, calib, min_samples=MIN_SAMPLE):
    """calib: [(band, Stats)]"""
    lv = Level()
    if not o.taken:
        return lv
    win = o.win_rate if o.win_rate is not None else 0.0
    exp = o.expectancy if o.expectancy is not None else 0.0
    win_part = 55 * min(win / 0.60, 1.0)
    exp_part = 30 * max(0.0, min(exp / 0.015, 1.0))
    calib_part = 0.0
    if len(calib) >= 2 and calib[-1][1].win_rate is not None and calib[0][1].win_rate is not None:
        calib_part = 15.0 if calib[-1][1].win_rate > calib[0][1].win_rate else 5.0
    raw = win_part + exp_part + calib_part
    lv.provisional = o.taken < min_samples
    score = raw * (float(o.taken) / float(min_samples)) if lv.provisional else raw
    lv.score = round_n(max(0.0, min(100.0, score)), 1)
    lv.label = label_of_score(lv.score) + (" (provisional)" if lv.provisional else "")
    lv.sample = o.taken
    lv.basis = "%d wins in %d trades" % (o.wins, o.taken) + (
        ", only %d of %d results needed for a firm read" % (o.taken, min_samples) if lv.provisional else "")
    return lv


def trade_score(rows):
    """55 win rate + 30 average result + 15 Target-1 rate; None with no taken trade"""
    k = wins = t1 = 0
    s = 0.0
    for r in rows:
        if not r.entered or not _fin(r.net_pct):
            continue
        k += 1
        s += r.net_pct
        if r.net_pct > WIN:
            wins += 1
        if r.targets_hit >= 1:
            t1 += 1
    if not k:
        return None
    wr, avg, t1r = wins / float(k), s / k, t1 / float(k)
    score = 55 * min(wr / 0.60, 1.0) + 30 * max(0.0, min(avg / 0.015, 1.0)) + 15 * min(t1r / 0.60, 1.0)
    return round_n(max(0.0, min(100.0, score)), 1)


# ---------------- the pool ----------------

class Pool:
    def __init__(self):
        self.records = []
        self.source = "seed"     # seed | seed+osa | osa
        self.own_taken = 0
        self.own_min = OWN_MIN


def build_pool(own, seed, own_min=OWN_MIN):
    """the seed and osa_prod's own records (own replaces seed on the same day, session and symbol); from own_min taken own
    regular-session records on, own only"""
    p = Pool()
    p.own_min = own_min
    by, order, own_recs = {}, [], []
    for d in own:
        for ph in sorted(d.sessions):
            s = d.sessions[ph]
            if s.status == "final":
                for r in s.records:
                    own_recs.append(r)
                    if r.session == "regular" and r.entered:
                        p.own_taken += 1
    own_only = p.own_taken >= own_min
    if not own_only:
        for d in seed:
            for ph in sorted(d.sessions):
                for r in d.sessions[ph].records:
                    if r.key() not in by:
                        order.append(r.key())
                    by[r.key()] = r
    for r in own_recs:
        if r.key() not in by:
            order.append(r.key())
        by[r.key()] = r
    p.records = [by[k] for k in order]
    p.records.sort(key=lambda r: (r.day, r.session, r.rank))
    p.source = "osa" if own_only else "seed" if not own_recs else "seed+osa"
    return p


class PickIn:
    def __init__(self, session="regular", symbol="", setup="unknown", rank=0, score=NAN):
        self.session, self.symbol, self.setup, self.rank, self.score = session, symbol, setup, rank, score


def picks_from_csv(rows):
    out = []
    for r in rows:
        sym = rstr(r, "Ticker")
        if not sym:
            continue
        ph = rstr(r, "Session_Phase")
        rk = num(r, "DT_Rank")
        out.append(PickIn(ph if ph in ("pre", "post", "night") else "regular", sym, rstr(r, "Entry_Style") or "unknown",
                          int(rk) if math.isfinite(rk) else 0, num(r, "Day_Trade_Score")))
    return out


class TraderTrade:
    def __init__(self, setup="", r_mult=0.0, pnl=0.0):
        self.setup, self.r_mult, self.pnl = setup, r_mult, pnl


class ConfOptions:
    def __init__(self, lookback=0, min_samples=MIN_SAMPLE, generated=""):
        self.lookback, self.min_samples, self.generated = lookback, min_samples, generated


def _by_group(recs, key, min_samples):
    order, g = [], {}
    for r in recs:
        k = key(r)
        if k not in g:
            order.append(k)
            g[k] = []
        g[k].append(r)
    rows = []
    for k in order:
        if not k:
            continue
        row = {"group": k}
        row.update(stats_of(g[k], min_samples).to_json())
        rows.append(row)
    rows.sort(key=lambda x: -x["taken"])
    return rows


def _session_group(r):
    if "Pre-market" in r.sessions:
        return "pre-market"
    if "After hours" in r.sessions:
        return "after hours"
    return "market hours"


def _cap(s):
    return (chr(ord(s[0]) - 32) + s[1:]) if (s and "a" <= s[0] <= "z") else s


def _jdv(v):
    return float(v) if _fin(v) else 0.0


def build_confidence(pool, picks, trader, o):
    all_days = sorted(set(r.day for r in pool.records), reverse=True)
    keep = set(all_days[:o.lookback] if o.lookback else all_days)
    regular = [r for r in pool.records if r.day in keep and r.session == "regular"]
    scored = [r for r in pool.records if r.day in keep and r.band]
    ms = o.min_samples
    overall = stats_of(regular, ms)
    calib, calib_j = [], []
    for b in ("0-40", "40-55", "55-70", "70+"):
        band = [r for r in regular if r.band == b]
        if not band:
            continue
        st = stats_of(band, ms)
        calib.append((b, st))
        row = {"band": b}
        row.update(st.to_json())
        calib_j.append(row)
    level = confidence_level(overall, calib, ms)
    pats = {"collapse_risk": _by_group(regular, lambda r: r.collapse_risk, ms),
            "warning": _by_group(regular, lambda r: "had a warning" if r.warnings else "no warning", ms),
            "session": _by_group(regular, _session_group, ms),
            "earnings": _by_group(regular, lambda r: "earnings in play" if r.earnings else "no earnings", ms),
            "setup": _by_group(regular, lambda r: r.setup, ms)}
    bk = {}
    for r in scored:
        bk.setdefault("setup_band:" + r.setup + "|" + r.band, []).append(r)
        bk.setdefault("band:" + r.band, []).append(r)
        bk.setdefault("setup:" + r.setup, []).append(r)
    bvec = []
    for k in sorted(bk):
        kind, name = k.split(":", 1)
        row = {"bucket": name, "kind": kind, "confidence": trade_score(bk[k])}
        row.update(stats_of(bk[k], ms).to_json())
        bvec.append(row)
    bvec.sort(key=lambda x: -x["taken"])
    picks_j = []
    for p in picks:
        band = score_band(p.score)
        tries = []
        if band:
            tries.append(("setup_band:" + p.setup + "|" + band, p.setup + "|" + band))
            tries.append(("band:" + band, band))
        tries.append(("setup:" + p.setup, p.setup))
        use, bucket = scored, "all"
        for key, name in tries:
            if key in bk and stats_of(bk[key], ms).taken >= ms:
                use, bucket = bk[key], name
                break
        s = stats_of(use, ms)
        ts = trade_score(use)
        conf = ts if ts is not None else 0.0
        provisional = s.taken < ms
        if provisional:
            conf = round_n(conf * float(s.taken) / float(ms), 1)
        picks_j.append({"session": p.session, "rank": p.rank, "symbol": p.symbol, "setup": p.setup,
                        "score": float(p.score) if _fin(p.score) else None, "band": band, "confidence": conf,
                        "label": label_of_score(conf) + (" (provisional)" if provisional else ""), "bucket": bucket,
                        "sample": s.taken, "min_sample": provisional, "win_rate": s.win_rate, "avg_r": s.avg_r,
                        "target_rate": s.target_rate, "stop_rate": s.stop_rate})
    tset = {}
    for t in trader:
        tset.setdefault(t.setup or "unknown", []).append(t)
    trader_j = []
    for setup in sorted(tset):
        ts_ = tset[setup]
        w = sum(1 for t in ts_ if t.pnl > 0)
        rs = 0.0
        for t in ts_:
            rs += t.r_mult
        k = len(ts_)
        trader_j.append({"setup": setup, "trades": k, "wins": w, "win_rate": round_n(w / float(k), 4),
                         "avg_r": round_n(rs / k, 4), "min_sample": k < ms})
    plans = []

    def p0(v):
        return _fmtf(100 * _jdv(v), 0) + "%"
    for row in pats["collapse_risk"]:
        if row["group"] == "High" and row["taken"] >= 5 and _jdv(row["win_rate"]) < 0.4:
            plans.append("High collapse-risk picks won only " + p0(row["win_rate"]) + " of the time (%d trades): raise "
                         "their day trade penalty or drop them from the list." % row["taken"])
    for row in pats["warning"]:
        if row["group"] == "had a warning" and row["taken"] >= 5 and _jdv(row["win_rate"]) < 0.4:
            plans.append("Picks with a warning won " + p0(row["win_rate"]) +
                         ": treat a warning as a reason to skip, not just to size down.")
    best = None
    for r in pats["session"]:
        if r["taken"] >= 5 and (best is None or _jdv(r["win_rate"]) > _jdv(best["win_rate"])):
            best = r
    if best is not None:
        plans.append(_cap(best["group"]) + " trades are the strongest at " + p0(best["win_rate"]) +
                     " (%d trades): weight the list toward them." % best["taken"])
    for row in pats["setup"]:
        if row["taken"] >= ms and _fin(row["avg_r"]) and row["avg_r"] < 0:
            plans.append("\"" + row["group"] + "\" entries averaged " + _fmtf(row["avg_r"], 2) +
                         " R over %d trades: review that entry style's rules." % row["taken"])
    if (len(calib) >= 1 and calib[-1][1].win_rate is not None and calib[0][1].win_rate is not None and
            calib[-1][1].win_rate <= calib[0][1].win_rate):
        plans.append("A higher day trade score did not win more often yet: the score needs re-weighting once there "
                     "are more results.")
    if overall.avg_loss is not None and overall.avg_loss < -0.02:
        plans.append("The average loss is " + _fmtf(100 * overall.avg_loss, 1) +
                     "%: tighten the stop on the lower-conviction picks.")
    if not plans:
        plans.append("Keep collecting results: no pattern is strong enough yet to change the rules.")
    days = sorted(set(r.day for r in regular))
    return {"schema": "sip_confidence/2", "overall": overall.to_json(), "confidence": level.to_json(),
            "calibration": calib_j, "patterns": pats, "plans": plans, "days": len(days),
            "first_day": days[0] if days else None, "last_day": days[-1] if days else None,
            "records": len(regular), "source": pool.source, "own_taken": pool.own_taken, "own_min": pool.own_min,
            "min_samples": ms, "lookback": o.lookback, "buckets": bvec, "picks": picks_j, "trader_check": trader_j,
            "generated": o.generated}


# ---------------- the pages ----------------

def esc(s):
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
            .replace("'", "&#x27;"))


def commas(v):
    s = str(abs(v))
    o = ""
    for i, ch in enumerate(s):
        if i and (len(s) - i) % 3 == 0:
            o += ","
        o += ch
    return ("-" if v < 0 else "") + o


def hpct(v, d, sign=False):
    if not _fin(v):
        return "&ndash;"
    x = float(v)
    t = ("+" if (sign and x > 0) else "") + _fmtf(100 * x, d) + "%"
    if sign and x != 0:
        return '<span class="' + ("osa-up" if x > 0 else "osa-down") + '">' + t + "</span>"
    return t


def _llround(x):
    return int(math.floor(x + 0.5))


def money(v):
    if not _fin(v):
        return "&ndash;"
    x = float(v)
    cents = _llround(abs(x) * 100)
    return ("-$" if x < 0 else "$") + commas(cents // 100) + "." + "%02d" % (cents % 100)


def badge(text, cls, big=False):
    if not text:
        return ""
    c = "osa-badge"
    if cls:
        c += " " + cls
    if big:
        c += " osa-big"
    return '<span class="' + c + '">' + esc(text) + "</span>"


def jtext(v):
    if isinstance(v, str):
        return v
    if v is None:
        return ""
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return _fmtf(v, 1)
    return json.dumps(v, separators=(",", ":"), sort_keys=True, ensure_ascii=False)


def _cell(c, row):
    key, label, typ = c
    v = row.get(key)
    numeric = typ not in ("text", "date")
    sortv = (_fmtf(float(v), 6) if _fin(v) else "") if numeric else esc(jtext(v))
    if typ == "pct":
        shown = hpct(v, 0)
    elif typ == "spct":
        shown = hpct(v, 1, True)
    elif typ == "dec2":
        shown = _fmtf(float(v), 2) if _fin(v) else "&ndash;"
    elif typ == "score":
        shown = _fmtf(float(v), 0) if _fin(v) else "&ndash;"
    elif typ == "int":
        shown = str(int(float(v))) if _fin(v) else "&ndash;"
    else:
        shown = "" if v is None else esc(jtext(v))
    return "<td" + (' class="osa-num"' if numeric else "") + ' data-v="' + sortv + '">' + shown + "</td>"


def _table(tid, cols, rows, sort_key, desc, empty):
    head = ""
    for key, label, typ in cols:
        head += ('<th data-k="' + esc(key) + '"' + (' class="osa-num"' if typ not in ("text", "date") else "") +
                 ' aria-sort="' + (("descending" if desc else "ascending") if key == sort_key else "none") +
                 '"><button type="button">' + esc(label) + "</button></th>")
    body = "".join("<tr>" + "".join(_cell(c, r) for c in cols) + "</tr>" for r in rows)
    if not rows:
        body = '<tr><td colspan="%d" class="osa-muted">' % len(cols) + esc(empty) + "</td></tr>"
    return ('<div class="osa-table-wrap"><table class="osa-sum osa-sortable" id="' + esc(tid) + '"><thead><tr>' + head +
            "</tr></thead><tbody>" + body + "</tbody></table></div>")


SITE_URL = "https://ocacore.com/stocks/"
SITE_NAME = "OSA"
PRODUCT = "OSA SIP"
PRODUCT_LONG = "Open Stock Analysis Stocks In Play Model"
VENDOR = "Datareel Software Development"
CSS_FILE = "osa_sip.css"
DISCLAIMER = ("Rules based estimate from public market data. It is not financial advice and it cannot foresee events "
              "that move a stock. Do your own research.")
CONFIDENCE_TITLE = "Day trade confidence"
CONFIDENCE_DESCRIPTION = "Confidence in the SIP day trade model from its replayed results, by setup and score band"
SESSIONS_TITLE = "Session scores"
SESSIONS_DESCRIPTION = ("How the day trade lists did in the pre-market, the day session and after hours, "
                        "and combined, updated through the day")


def _crumbs(title):
    return ('<nav class="osa-crumbs" aria-label="Breadcrumb"><a href="' + SITE_URL + '">' + SITE_NAME +
            '</a><span aria-hidden="true">/</span><a href="../reports/sip_report.inc.html">Day trade</a>'
            '<span aria-hidden="true">/</span><span>' + esc(title) + "</span></nav>")


def _fragment(kind, body):
    return ("<!-- " + PRODUCT + " report (" + kind + "), " + VENDOR + ". Include file: style with " + CSS_FILE +
            "; see " + SITE_URL + ' -->\n<div class="osa osa-' + kind + '">\n' + body + '\n<p class="osa-footer"><a href="' +
            SITE_URL + '">' + PRODUCT + "</a> (" + PRODUCT_LONG + ") by " + VENDOR + ". " + esc(DISCLAIMER) +
            "</p>\n</div>\n")


def _standalone(title, frag, description):
    return ('<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
            '<meta name="viewport" content="width=device-width, initial-scale=1">\n<meta name="description" content="' +
            esc(description) + '">\n<meta name="robots" content="noindex">\n<meta name="author" content="' + VENDOR +
            '">\n<meta name="generator" content="' + PRODUCT + '">\n<link rel="stylesheet" href="../css/' + CSS_FILE +
            '">\n<title>' + esc(title) + " | " + PRODUCT + '</title>\n</head>\n<body class="osa-standalone" '
            'data-osa-theme="auto">\n' + frag + "</body>\n</html>\n")


def _rate_table(tid, label, rows):
    cols = [(label, label, "text"), ("Trades", "Trades", "int"), ("Win rate", "Win rate", "pct"),
            ("Avg R", "Avg R", "dec2"), ("Avg win", "Avg win", "spct"), ("Avg loss", "Avg loss", "spct")]
    recs = [{label: r.get("group"), "Trades": r.get("taken"), "Win rate": r.get("win_rate"), "Avg R": r.get("avg_r"),
             "Avg win": r.get("avg_win"), "Avg loss": r.get("avg_loss")} for r in rows]
    return _table(tid, cols, recs, "Trades", True, "No data yet.")


def render_confidence(m, generated):
    c, o = m["confidence"], m["overall"]
    score = float(c["score"]) if _fin(c.get("score")) else 0.0
    calib = [{"Score band": r.get("band"), "Trades": r.get("taken"), "Win rate": r.get("win_rate"),
              "Avg R": r.get("avg_r"), "Avg result": r.get("expectancy")} for r in m["calibration"]]
    calib_cols = [("Score band", "Score band", "text"), ("Trades", "Trades", "int"), ("Win rate", "Win rate", "pct"),
                  ("Avg R", "Avg R", "dec2"), ("Avg result", "Avg result", "spct")]
    plans = "".join("<li>" + esc(jtext(p)) + "</li>" for p in m["plans"])
    first = "" if m.get("first_day") is None else "(" + esc(jtext(m["first_day"])) + " to " + esc(jtext(m["last_day"])) + ")"
    hero = ('<section class="osa-hero">\n<div>\n<h1>' + esc(CONFIDENCE_TITLE) + "</h1>\n"
            '<div class="osa-badges">' + badge(jtext(c.get("label")), "osa-buy" if score >= 45 else "osa-warn" if score >= 20
                                               else "osa-sell", True) + "</div>\n"
            '<p class="osa-why">' + esc(jtext(c.get("basis"))) + ". Over " + jtext(m.get("days")) + " session(s)\n" + first +
            ",\n" + jtext(o.get("taken")) + " trades taken, win rate " + hpct(o.get("win_rate"), 0) + ",\naverage result " +
            hpct(o.get("expectancy"), 1, True) + " per trade.</p>\n</div>\n<div class=\"osa-hero-side\">\n"
            '<div class="osa-ring" style="--p:' + _fmtf(score, 0) + '" title="Confidence 0-100">\n'
            "<div><b>" + _fmtf(score, 0) + "</b><span>confidence</span></div></div>\n"
            '<span class="osa-muted">Updated ' + esc(generated) + "</span>\n</div></section>")
    picks = [{"#": p.get("rank"), "Ticker": p.get("symbol"), "Session": p.get("session"), "Setup": p.get("setup"),
              "Score": p.get("score"), "Confidence": p.get("confidence"), "Bucket": p.get("bucket"),
              "Trades": p.get("sample"), "Win rate": p.get("win_rate"), "Avg R": p.get("avg_r"),
              "Sample": "under minimum" if p.get("min_sample") else "ok"} for p in m["picks"]]
    pick_cols = [("#", "#", "int"), ("Ticker", "Ticker", "text"), ("Session", "Session", "text"),
                 ("Setup", "Setup", "text"), ("Score", "Score", "score"), ("Confidence", "Confidence", "score"),
                 ("Bucket", "Bucket", "text"), ("Trades", "Trades", "int"), ("Win rate", "Win rate", "pct"),
                 ("Avg R", "Avg R", "dec2"), ("Sample", "Sample", "text")]
    bks = [{"Bucket": b.get("bucket"), "Trades": b.get("taken"), "Win rate": b.get("win_rate"), "Avg R": b.get("avg_r"),
            "Target": b.get("target_rate"), "Stop": b.get("stop_rate"), "Flat": b.get("flat_rate"),
            "Confidence": b.get("confidence"), "Sample": "under minimum" if b.get("min_sample") else "ok"}
           for b in m["buckets"] if b.get("kind") == "setup_band"]
    bk_cols = [("Bucket", "Setup | score band", "text"), ("Trades", "Trades", "int"), ("Win rate", "Win rate", "pct"),
               ("Avg R", "Avg R", "dec2"), ("Target", "Hit target", "pct"), ("Stop", "Hit stop", "pct"),
               ("Flat", "Flat", "pct"), ("Confidence", "Confidence", "score"), ("Sample", "Sample", "text")]
    pat = m["patterns"]
    ms = jtext(m.get("min_samples"))
    body = (_crumbs(CONFIDENCE_TITLE) + "\n" + hero + '\n<div class="osa-grid">\n<section class="osa-card"><h2>Overall</h2>'
            '<dl class="osa-kv">\n'
            "<dt>Trades taken</dt><dd>" + jtext(o.get("taken")) + " of " + jtext(o.get("picks")) + "</dd>\n"
            "<dt>Win rate</dt><dd>" + hpct(o.get("win_rate"), 0) + "</dd>\n"
            "<dt>Average win</dt><dd>" + hpct(o.get("avg_win"), 1, True) + "</dd>\n"
            "<dt>Average loss</dt><dd>" + hpct(o.get("avg_loss"), 1, True) + "</dd>\n"
            "<dt>Expectancy / trade</dt><dd>" + hpct(o.get("expectancy"), 2, True) + "</dd>\n"
            "<dt>Average R / trade</dt><dd>" + (_fmtf(float(o["avg_r"]), 2) if _fin(o.get("avg_r")) else "&ndash;") +
            "</dd>\n"
            "<dt>Hit target / stop / flat</dt><dd>" + hpct(o.get("target_rate"), 0) + " / " + hpct(o.get("stop_rate"), 0) +
            " / " + hpct(o.get("flat_rate"), 0) + "</dd>\n"
            '</dl></section>\n<section class="osa-card"><h2>Score calibration</h2>\n'
            '<p class="osa-small">Does a higher day trade score really win more often?</p>\n' +
            _table("osa-calib", calib_cols, calib, "Score band", False, "No data yet.") + "\n</section>\n</div>\n"
            '<section class="osa-card osa-wide" style="margin-top:16px"><h2>Today\'s picks</h2>\n'
            '<p class="osa-small">Each pick\'s confidence (0-100) comes from the past results of its setup and score '
            "band; when that\nbucket has fewer than " + ms + " trades the wider band, then the setup, then all results "
            "are used, and a pick with\nfewer than " + ms + " results behind it is marked under the minimum and scaled "
            "down.</p>\n" +
            _table("osa-conf-picks", pick_cols, picks, "#", False, "No list yet today.") + "\n</section>\n"
            '<section class="osa-card osa-wide" style="margin-top:16px"><h2>By setup and score band</h2>\n' +
            _table("osa-conf-buckets", bk_cols, bks, "Trades", True, "No data yet.") + "\n</section>\n"
            '<h2 style="margin-top:22px">Results by group</h2>\n<div class="osa-grid">\n'
            '<section class="osa-card"><h2>By setup</h2>' + _rate_table("osa-pat-setup", "Setup", pat["setup"]) +
            "</section>\n"
            '<section class="osa-card"><h2>By collapse risk</h2>' +
            _rate_table("osa-pat-risk", "Collapse risk", pat["collapse_risk"]) + "</section>\n"
            '<section class="osa-card"><h2>Warning vs none</h2>' + _rate_table("osa-pat-warn", "Group", pat["warning"]) +
            "</section>\n"
            '<section class="osa-card"><h2>By session</h2>' + _rate_table("osa-pat-sess", "Session", pat["session"]) +
            "</section>\n"
            '<section class="osa-card"><h2>Earnings in play</h2>' + _rate_table("osa-pat-earn", "Group", pat["earnings"]) +
            "</section>\n"
            '</div>\n<section class="osa-card osa-wide" style="margin-top:16px"><h2>Plan to maximize gains and minimize '
            'losses</h2>\n<ul class="osa-dt-rules">' + plans + "</ul></section>\n"
            '<p class="osa-note">Rules based and explainable: every number comes from the recorded results of past day '
            "trade lists,\neach pick replayed to its plan on that session's bars at a fixed share size. A higher day "
            "trade score should win more\noften and the stop should cap the losses; the plans above say what the "
            "results suggest changing for people to review.\nThe model does not retrain itself. Not financial "
            "advice.</p>\n")
    return _fragment("confidence", body)


# ---------------- the session scores ----------------

def _label_of(p):
    return {"night": "Overnight", "pre": "Pre-market", "regular": "Day"}.get(p, "After-hours")


def _trade_json(r):
    return {"Rank": r.rank, "Ticker": r.symbol, "Outcome": r.outcome, "Why": r.why, "Entered": r.entered,
            "Net_Pct": r.net_pct if _fin(r.net_pct) else None, "Net_Dollars": r.net_dollars,
            "Targets_Hit": r.targets_hit, "Stopped": r.stopped, "Result": r.result,
            "R": round_n(r.r_mult, 2) if _fin(r.r_mult) else None}


def _summarize(o, trades, picks):
    nets = []
    dol = 0.0
    any_d = False
    wins = 0
    for t in trades:
        if not t.entered or not _fin(t.net_pct):
            continue
        nets.append(t.net_pct)
        if t.net_pct > WIN:
            wins += 1
        if t.net_dollars != 0:
            dol += t.net_dollars
            any_d = True
    o["picks"] = picks
    o["taken"] = len(nets)
    o["wins"] = wins
    o["win_rate"] = round_n(wins / float(len(nets)), 4) if nets else None
    o["avg_result"] = round_n(_mean(nets), 4) if nets else None
    o["net_dollars"] = round_n(dol, 2) if any_d else 0
    o["score"] = trade_score(trades)


def build_session_scores(own, seed, updated, shares=1000):
    days = {}
    for d in seed:
        for ph, s in d.sessions.items():
            days.setdefault(d.day, {})[ph] = s
    for d in own:
        for ph, s in d.sessions.items():
            m = days.setdefault(d.day, {})
            if s.status != "waiting" or ph not in m:
                m[ph] = s
    out_days = {}
    for day in sorted(days, reverse=True):
        if len(out_days) >= HISTORY_DAYS:
            break
        sessions = {}
        pooled = []
        picks = scored = 0
        all_final, any_live, holiday = True, False, True
        upd = ""
        for ph in PHASES:
            s = days[day].get(ph)
            if s is None:
                continue
            trades = list(s.records)
            e = {"phase": ph, "label": _label_of(ph), "status": s.status, "list_time": s.list_time or None,
                 "updated": s.updated, "source": s.source, "trades": [_trade_json(r) for r in trades],
                 "missing": list(s.missing)}
            _summarize(e, trades, s.picks)
            if s.status in ("final", "no list"):
                e["final"] = True
            if s.status != "no list":
                holiday = False
            if s.updated:
                upd = max(upd, s.updated)
            sessions[ph] = e
            if ph != "night":
                pooled += trades
                picks += s.picks
                if s.status not in ("final", "no list"):
                    all_final = False
                if s.status in ("live", "final"):
                    any_live = True
                if e["score"] is not None:
                    scored += 1
        if holiday:
            continue
        comb = {"phase": "day", "label": "Combined"}
        _summarize(comb, pooled, picks)
        comb["status"] = "final" if all_final else "live" if any_live else "waiting"
        comb["sessions_scored"] = scored
        out_days[day] = {"day": day, "sessions": sessions, "combined": comb, "updated": upd or updated}
    shown = sorted(out_days, reverse=True)[:SHOWN_DAYS]
    avg = {}
    for ph in ("night", "pre", "regular", "post", "day"):
        sc = []
        taken = 0
        for d in shown:
            rec = out_days[d]
            s = rec["combined"] if ph == "day" else rec["sessions"].get(ph)
            if isinstance(s, dict) and s.get("status") == "final" and _fin(s.get("score")):
                sc.append(float(s["score"]))
                taken += s["taken"]
        avg[ph] = {"avg_score": round_n(_mean(sc), 1) if sc else None, "days": len(sc), "taken": taken}
    return {"days": out_days, "updated": updated, "shares": shares, "averages": avg}


def _plural(n, w):
    return "%d %s%s" % (n, w, "" if n == 1 else "s")


def _score_card(s, shares, pub):
    status = s.get("status") if isinstance(s.get("status"), str) else ""
    cls = ""
    if status == "final":
        label, cls = "Final", "osa-buy"
    elif status == "live":
        label, cls = "Live", "osa-warn"
    elif status == "waiting":
        label = "Not started"
    elif status == "no list":
        label = "No list"
    else:
        label = status
    score = s.get("score")
    ring = ('<div class="osa-ring" style="--p:0" title="Score 0-100"><div><b>&ndash;</b><span>score</span></div></div>'
            if not _fin(score) else
            '<div class="osa-ring" style="--p:' + _fmtf(float(score), 0) + '" title="Score 0-100"><div><b>' +
            _fmtf(float(score), 0) + "</b><span>score</span></div></div>")
    picks, taken, wins = s.get("picks", 0), s.get("taken", 0), s.get("wins", 0)
    if status == "waiting":
        basis = "The session has not started yet."
    elif not picks:
        basis = "No list was made for this session." if status == "no list" else "No list for this session yet."
    elif not taken:
        basis = "%d picks, none traded yet: no price dipped to its start position." % picks
    else:
        basis = (_plural(wins, "win") + " in " + _plural(taken, "trade") + " from " + _plural(picks, "pick") +
                 (" (so far)" if status == "live" else "") + ".")
    since = ("<dt>List from</dt><dd style='white-space:nowrap'>" + esc(s["list_time"]) + " ET</dd>"
             if isinstance(s.get("list_time"), str) else "")
    net = "" if pub else ("<dt>Net, " + commas(shares) + " sh</dt><dd>" +
                          (money(s.get("net_dollars")) if taken else "&ndash;") + "</dd>")
    return ('<section class="osa-card"><h2>' + esc(jtext(s.get("label", ""))) + " " + badge(label, cls) + "</h2>\n"
            '<div style="display:flex;gap:16px;align-items:center;flex-wrap:wrap">' + ring + "\n"
            '<p class="osa-small" style="flex:1;min-width:140px">' + esc(basis) + '</p></div>\n<dl class="osa-kv">\n'
            "<dt>Picks / traded</dt><dd>%d / %d</dd>\n" % (picks, taken) +
            "<dt>Win rate</dt><dd>" + hpct(s.get("win_rate"), 0) + "</dd>\n"
            "<dt>Average result</dt><dd>" + hpct(s.get("avg_result"), 1, True) + "</dd>\n" + net + "\n" + since +
            "</dl></section>")


_LABELS = (("night", "Overnight"), ("pre", "Pre-market"), ("regular", "Day"), ("post", "After-hours"), ("day", "Combined"))


def render_session_scores(store, generated, pub):
    shares = store.get("shares", 1000)
    days = sorted(store["days"], reverse=True)
    if not days:
        return _fragment("sessions", '<h2 id="session-scores">' + esc(SESSIONS_TITLE) + "</h2>\n"
                         '<p class="osa-muted">No session has been scored yet. The scores start with the first '
                         "pre-market list of a trading day.</p>")
    latest = store["days"][days[0]]
    cards = "".join(_score_card(latest["sessions"][p], shares, pub) for p in PHASES if p in latest["sessions"])
    cards += _score_card(latest["combined"], shares, pub)
    rows = []
    for d in days[:SHOWN_DAYS]:
        rec = store["days"][d]
        row = {"Day": d}
        for key, _ in _LABELS:
            s = rec["combined"] if key == "day" else rec["sessions"].get(key)
            sc, tr = None, ""
            if isinstance(s, dict):
                if s.get("status") == "waiting":
                    tr = "not started"
                else:
                    tr = ("%d of %d" % (s.get("taken", 0), s.get("picks", 0))) if s.get("picks", 0) else "no list"
                    if s.get("status") == "live":
                        tr += " (live)"
                    sc = s.get("score")
            row[key + "_score"] = sc
            row[key + "_trades"] = tr
        rows.append(row)
    cols = [("Day", "Day", "date")]
    for key, label in _LABELS:
        cols.append((key + "_score", label, "score"))
        cols.append((key + "_trades", "Traded", "text"))
    avg = ""
    for key, label in _LABELS:
        a = store["averages"].get(key)
        if isinstance(a, dict) and _fin(a.get("avg_score")):
            avg += ("<dt>" + esc(label) + "</dt><dd>" + _fmtf(float(a["avg_score"]), 0) + " over " + jtext(a.get("days")) +
                    " day(s), " + jtext(a.get("taken")) + " trades</dd>")
        else:
            avg += "<dt>" + esc(label) + "</dt><dd>&ndash;</dd>"
    body = ('<h2 id="session-scores">' + esc(SESSIONS_TITLE) + " &mdash; " + esc(days[0]) + "</h2>\n"
            "<p class=\"osa-sub\">How each session's day trade list is doing, replayed to the plan on that session's "
            "own\nbars at a fixed " + commas(shares) + " shares a pick. Updated every hour; a session's score is final "
            "once the session has ended\nand does not change after that. Updated " + esc(generated) + "</p>\n"
            '<div class="osa-grid" style="grid-template-columns:repeat(auto-fit,minmax(230px,1fr))">' + cards + "</div>\n"
            '<section class="osa-card osa-wide" style="margin-top:16px"><h2>Last %d' % min(len(days), SHOWN_DAYS) +
            " trading day(s)</h2>\n" + _table("osa-sess-hist", cols, rows, "Day", True, "No days scored yet.") + "\n"
            '<h2 style="margin-top:16px">Average final score</h2>\n'
            '<p class="osa-small">Over the days shown, final sessions only, so one bad session is seen next to the '
            "others.</p>\n"
            '<dl class="osa-kv" style="max-width:520px">' + avg + "</dl></section>\n"
            '<p class="osa-note">Each score is 0-100: up to 55 for the win rate (60% or better scores full), up to 30 '
            "for the average\nresult per trade (+1.5% or better), up to 15 for how often a trade reached Target 1 (60% "
            "or better). The combined\nscore pools every trade of the day, so a session with more trades counts for "
            "more. The pre-market and after-hours\nlists are replayed from the time their first list of the session "
            "was made, the day list from the 9:30 open; a live\nsession marks any open position at the last price. Few "
            "trades make a score shaky: read it with the trade count next\nto it. An estimate from past bars with no "
            "fees or slippage, not financial advice.</p>\n")
    return _fragment("sessions", body)


def _w(path, text):
    return json_io.atomic_write(path, text)[0]


def write_confidence_files(root, model, generated):
    out = []
    v = root + "/screeners/sip/validation/"
    frag = render_confidence(model, generated)
    if _w(v + "sip_confidence.json", _dump2(model) + "\n"):
        out.append("screeners/sip/validation/sip_confidence.json")
    if _w(v + "sip_confidence.inc.html", frag):
        out.append("screeners/sip/validation/sip_confidence.inc.html")
    if _w(v + "sip_confidence.html", _standalone(CONFIDENCE_TITLE, frag, CONFIDENCE_DESCRIPTION)):
        out.append("screeners/sip/validation/sip_confidence.html")
    return out


def write_session_score_files(root, store, generated):
    out = []
    v = root + "/screeners/sip/validation/"
    frag = render_session_scores(store, generated, False)
    if _w(v + "sip_session_scores.json", _dump2(store) + "\n"):
        out.append("screeners/sip/validation/sip_session_scores.json")
    if _w(v + "sip_session_scores.inc.html", frag):
        out.append("screeners/sip/validation/sip_session_scores.inc.html")
    if _w(v + "sip_session_scores_public.inc.html", render_session_scores(store, generated, True)):
        out.append("screeners/sip/validation/sip_session_scores_public.inc.html")
    if _w(v + "sip_session_scores.html", _standalone(SESSIONS_TITLE, frag, SESSIONS_DESCRIPTION)):
        out.append("screeners/sip/validation/sip_session_scores.html")
    return out
