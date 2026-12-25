# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The TAM / FAM pages: the top 10 page (the cards with each plan's levels, dates and warnings, the plans still
open, the closed plans, every analyzed stock), the watch list pages, and the open website's copy with the model's own
values only (no prices: <m>_top10_public.inc.html).

An item is a (row, plan) pair, either of them None."""
import re

from osa.core import pandas_csv as pc

from osa.data.hold_data import text as T
from osa.data.hold_data.html import Col3, badge, crumbs, esc, escj, fragment, price_text, sortable_table
from osa.data.hold_data.plan import action, fmt_time
from osa.data.hold_data.pyfmt import fixed, gfmt, jget, num, pctf, py_str, sv, truthy
from osa.data.hold_data.htime import iso


def css_file_name():
    return T.CSS_FILE


class WatchList:
    def __init__(self, user="", stem="", name="", products=None, bad=None):
        self.user, self.stem, self.name = user, stem, name
        self.products = list(products or [])
        self.bad = list(bad or [])


def _level_rank(lv):
    return 1 if lv == "WATCH" else 2 if lv == "TRIM" else 3 if lv == "SELL" else 0


_STATUS_BADGE = {"BUY NOW": "osa-buy", "WAIT FOR ENTRY": "", "HOLD": "osa-hold", "TRIM": "osa-warn", "SELL": "osa-sell",
                 "STOPPED": "osa-sell", "SOLD": "", "CLOSED": "osa-buy", "EXPIRED": "", "CANCELLED": ""}


def _status_badge(s):
    return _STATUS_BADGE.get(s, "")


def _level_badge(lv):
    return "osa-warn" if lv == "TRIM" else "osa-sell" if lv == "SELL" else ""


def _rating_badge(r):
    if r in ("BUY", "PULLBACK", "ACCUMULATE"):
        return "osa-buy"
    if r == "WATCH":
        return "osa-warn"
    if r == "AVOID":
        return "osa-sell"
    return ""


_CLOSED_COLUMNS = [Col3("product", "Ticker", "ticker"), Col3("issued_text", "Issued", "text"),
                   Col3("closed_text", "Closed", "text"), Col3("status", "Result", "badge"),
                   Col3("result_pct", "Gain", "spct"), Col3("close_reason", "Why", "wrap")]
_SUMMARY_COLUMNS = [Col3("Rank", "#", "int"), Col3("Product", "Ticker", "ticker"), Col3("Score", "Score", "score"),
                    Col3("Status", "Now", "badge"), Col3("Price", "Price", "price"),
                    Col3("Entry_Zone", "Entry zone", "text"), Col3("Entry_By", "Buy by (ET)", "text"),
                    Col3("Stop", "Stop", "price"), Col3("Sell_1", "Sell 1", "price"),
                    Col3("Sell_1_ETA", "Sell 1 around", "text"), Col3("Warning", "Warning", "wrap")]


def _num_j(v):
    return num(v)


def _rel_gain(target, base):
    t = num(target)
    if t is None or not base:
        return ""
    c = "osa-up" if t >= base else "osa-down"
    return ' <span class="' + c + '">' + pctf(t / base - 1, 1, True) + "</span>"


def _by_level(items):
    return sorted(items, key=lambda w: -_level_rank(sv(w, "level")))


def _values(o):
    return list(o.values()) if isinstance(o, dict) else []


def _warn_html(items_in, heading):
    if not items_in:
        return ""
    lis = ""
    calm = True
    for w in _by_level(items_in):
        since = (' <span class="osa-muted">since ' + esc(fmt_time(w["since"])) + "</span>"
                 if truthy(jget(w, "since")) else "")
        lis += "<li>" + badge(sv(w, "level"), _level_badge(sv(w, "level"))) + " " + esc(sv(w, "text")) + since + "</li>"
        if sv(w, "level") != "WATCH":
            calm = False
    c = "osa-hp-warn osa-hp-calm" if calm else "osa-dt-warn osa-hp-warn"
    role = "" if calm else ' role="alert"'
    return '<div class="' + c + '"' + role + "><b>" + esc(heading) + "</b><ul>" + lis + "</ul></div>"


def _plan_grid(plan):
    entry = float(plan["entry_high"])
    filled = None
    for e in plan["events"]:
        if sv(e, "kind") == "buy" and sv(e, "text").startswith("Entry"):
            filled = e
            break
    entry_note = ("<span>Bought " + esc(fmt_time(filled["time"])) + "</span>" if filled is not None else
                  "<span>Buy by</span><em>" + esc(fmt_time(plan["entry_by"])) + "</em>")
    adds = ""
    for a in plan["adds"]:
        hit = ('<span class="osa-hp-hit">bought ' + esc(fmt_time(a["filled"])) + "</span>") if truthy(a["filled"]) else ""
        adds += ("<li><b>" + escj(a["label"]) + ": buy " + pctf(float(a["weight"]), 0) + "</b> " + price_text(a["price"]) +
                 _rel_gain(a["price"], entry) + hit + "</li>")
    sells = ""
    for t in plan["targets"]:
        wt = ("reached " + fmt_time(t["hit"])) if truthy(t["hit"]) else ("around " + fmt_time(t["eta"]))
        sells += ("<li><b>" + escj(t["label"]) + ": sell " + pctf(float(t["part"]), 0) + " of the holding</b> " +
                  price_text(t["price"]) + _rel_gain(t["price"], entry) + '<span class="osa-hp-eta">' + esc(wt) +
                  "</span></li>")
    runner = ('<p class="osa-small osa-hp-runner">' + escj(plan["runner"]) + "</p>") if truthy(jget(plan, "runner")) else ""
    stop_note = "weekly close" if sv(plan, "stop_rule") == "weekly_close" else "any trade"
    raised = " (raised to break-even)" if float(plan["current_stop"]) > float(plan["stop"]) + 1e-12 else ""
    stop_text = py_str(plan["stop_text"]) if truthy(jget(plan, "stop_text")) else ""
    return ('<div class="osa-dt-plan osa-hp-plan">\n<div class="osa-dt-buy"><span>Entry: buy ' +
            pctf(float(plan["entry_weight"]), 0) + "</span><b>" + price_text(plan["entry_low"]) + " &ndash; " +
            price_text(plan["entry_high"]) + "</b>\n" + entry_note + "</div>\n"
            '<div class="osa-dt-stop"><span>Stop (' + stop_note + ")" + raised + "</span><b>" +
            price_text(plan["current_stop"]) + "</b>\n<span>" + esc(stop_text) +
            '</span></div>\n<div class="osa-hp-adds"><span>Average down (only before ' +
            escj(plan["targets"][0]["label"]) + ")</span><ol>" + adds +
            '</ol></div>\n<div class="osa-dt-sell"><span>Sell points</span><ol>' + sells + "</ol>" + runner +
            "</div>\n</div>")


def _reviews(plan):
    return ", ".join(esc(fmt_time(t, True)) for t in plan["reviews"])


def _times_html(plan):
    items = "<li><span>Issued</span> " + esc(fmt_time(plan["issued"])) + " at " + price_text(plan["issued_price"]) + "</li>"
    if truthy(jget(plan, "time_stop")):
        items += ("<li><span>Time stop</span> " + esc(fmt_time(plan["time_stop"])) + ": " +
                  esc(py_str(plan["time_stop_text"]) if truthy(jget(plan, "time_stop_text")) else "") + "</li>")
    items += "<li><span>Max hold</span> sell what is left by " + esc(fmt_time(plan["max_hold"])) + "</li>"
    if truthy(jget(plan, "reviews")):
        items += "<li><span>Reviews</span> " + _reviews(plan) + "</li>"
    notes = plan["notes"] if isinstance(jget(plan, "notes"), list) else []
    for n in notes:
        items += "<li>" + escj(n) + "</li>"
    return '<ul class="osa-hp-times">' + items + "</ul>"


def _history_html(plan):
    ev = plan["events"]
    lis = "".join("<li><span>" + esc(fmt_time(e["time"])) + "</span> " + escj(e["text"]) + "</li>" for e in reversed(ev))
    return ('<details class="osa-hp-log"><summary>Plan history (' + str(len(ev)) + ")</summary><ol>" + lis +
            "</ol></details>")


def _head(rank, product, name, score_html, badges):
    head_rank = "" if rank == "" else '<span class="osa-dt-rank">' + escj(rank) + "</span>"
    return ('<div class="osa-card osa-dt osa-hp" id="osa-hp-' + esc(product) + '">\n<div class="osa-dt-head">' +
            head_rank + "<h3>" + esc(product) + '</h3><span class="osa-muted osa-dt-company">' + esc(name) + "</span>\n" +
            score_html + '</div>\n<div class="osa-badges">' + badges + "</div>\n")


def _ident(row, plan):
    r = row if row is not None else {}
    p = plan if plan is not None else {}
    product = py_str(r["Product"]) if truthy(jget(r, "Product")) else py_str(jget(p, "product"))
    name = py_str(r["Name"]) if truthy(jget(r, "Name")) else py_str(p["name"]) if truthy(jget(p, "name")) else ""
    return r, p, product, name


def _card(rank, row, plan, model, warnings_now, label, links):
    r, p, product, name = _ident(row, plan)
    price_now = jget(r, "Price")
    score = num(jget(r, "Score"))
    rating = jget(r, "Rating")
    status = todo = ""
    if plan is not None:
        status, todo = action(plan, num(price_now))
    facts = ["Price " + price_text(price_now)]
    if row is not None:
        facts += model.facts(row)
    else:
        facts.append("not analyzed this run")
    score_html = ('<span class="osa-dt-score" title="' + esc(model.score_help) + '"><small>' + esc(label) + "</small> " +
                  fixed(score, 0) + "</span>") if score is not None else ""
    badges = ((badge(status, _status_badge(status)) if plan is not None else "") +
              (badge(rating, _rating_badge(py_str(rating))) if truthy(rating) else ""))
    if row is not None and truthy(jget(row, "EPS_Flag")):   # A219
        badges += badge("EPS: " + py_str(row["EPS_Flag"]), "osa-warn")
    if plan is not None:
        body = ('<p class="osa-hp-now"><b>Now:</b> ' + esc(todo) + "</p>" + _plan_grid(plan) + _times_html(plan) +
                _warn_html(_values(plan["warnings"]), "Sell warnings") + _history_html(plan))
    else:
        why = py_str(r["No_Plan"]) if truthy(jget(r, "No_Plan")) else "rated " + py_str(rating) + ": no entry plan"
        ws = []
        for w in warnings_now:
            t = iso(w.time) if w.time is not None else None
            ws.append({"code": w.code, "level": w.level, "text": w.text, "time": t, "price": w.price, "since": t})
        body = '<p class="osa-hp-now"><b>No entry plan:</b> ' + esc(why) + "</p>" + _warn_html(ws, "If you hold it")
    reasons = py_str(r["Reasons"]) if truthy(jget(r, "Reasons")) else py_str(p["reasons"]) if truthy(jget(p, "reasons")) else ""
    more = ""
    if links:
        for label_, href in links(product):
            more += '<a href="' + esc(href) + '">' + esc(label_) + "</a> "
    if more:
        more = '<p class="osa-small osa-hp-links">' + more + "</p>"
    return (_head(rank, product, name, score_html, badges) + '<p class="osa-small">' + " &middot; ".join(facts) + "</p>\n" +
            body + "\n" + ('<p class="osa-small osa-why">' + esc(reasons) + "</p>" if reasons else "") + "\n" + more +
            "</div>")


def _worst_warning(plan):
    best, br = None, -1
    for w in _values(plan["warnings"]):
        if _level_rank(sv(w, "level")) > br:
            br = _level_rank(sv(w, "level"))
            best = w
    return best


def _summary_rows(items):
    out = []
    for i, (row, plan) in enumerate(items, 1):
        r = row if row is not None else {}
        product = py_str(r["Product"]) if truthy(jget(r, "Product")) else py_str(plan["product"])
        rec = {"Rank": i, "Product": product, "href": "#osa-hp-" + product, "Score": jget(r, "Score"),
               "Price": jget(r, "Price")}
        if plan is not None:
            rec["Status"] = action(plan, num(rec["Price"]))[0]
            first = plan["targets"][0]
            worst = _worst_warning(plan)
            rec["Entry_Zone"] = gfmt(float(plan["entry_low"])) + " - " + gfmt(float(plan["entry_high"]))
            rec["Entry_By"] = fmt_time(plan["entry_by"])[4:] if sv(plan, "status") == "WAITING" else "bought"
            rec["Stop"] = plan["current_stop"]
            rec["Sell_1"] = first["price"]
            rec["Sell_1_ETA"] = "reached" if truthy(first["hit"]) else fmt_time(first["eta"], True)[4:]
            rec["Warning"] = "" if worst is None else sv(worst, "level") + ": " + sv(worst, "text")
        else:
            rec["Status"] = jget(r, "Rating")
            rec["Warning"] = r["No_Plan"] if truthy(jget(r, "No_Plan")) else ""
        out.append(rec)
    return out


def _closed_table(closed, id_, limit=60):
    rows = []
    for p in closed[:limit]:
        r = dict(p)
        r["issued_text"] = fmt_time(p["issued"])[4:]
        r["closed_text"] = fmt_time(p["closed"])[4:]
        rows.append(r)
    return sortable_table(id_, _CLOSED_COLUMNS, rows, "closed_text", True, True, "No closed plans yet.")


def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _scoreboard(closed):
    res = [float(p["result_pct"]) for p in closed if _is_number(jget(p, "result_pct"))]
    if not res:
        return ""
    wins = sum(1 for x in res if x > 0)
    avg = sum(res) / len(res)
    return ('<div class="osa-stats">' + badge(str(len(res)) + " bought and closed", "") +
            badge(str(wins) + " wins", "osa-buy") + badge(str(len(res) - wins) + " losses", "osa-sell") +
            badge("average " + pctf(avg, 1, True), "osa-buy" if avg > 0 else "osa-sell") + "</div>")


# ---- the open website's copy
_NUMBER = re.compile(r"[0-9]+\.[0-9]|\$\s*[0-9]|[0-9]{3,}", re.ASCII)


def _pub_clean(t):
    s = py_str(t) if truthy(t) else ""
    return "" if _NUMBER.search(s) else s


def _pub_rel(v, base):
    x = num(v)
    return "&ndash;" if (x is None or not base) else pctf(x / base - 1, 1, True)


def _pub_plan_grid(plan):
    top = float(plan["entry_high"])
    adds = sells = ""
    for a in plan["adds"]:
        adds += ("<li><b>" + escj(a["label"]) + ": buy " + pctf(float(a["weight"]), 0) + "</b> " + _pub_rel(a["price"], top) +
                 (' <span class="osa-hp-hit">bought</span>' if truthy(a["filled"]) else "") + "</li>")
    for t in plan["targets"]:
        w = ("reached " + fmt_time(t["hit"])) if truthy(t["hit"]) else ("around " + fmt_time(t["eta"]))
        sells += ("<li><b>" + escj(t["label"]) + ": sell " + pctf(float(t["part"]), 0) + " of the holding</b> " +
                  _pub_rel(t["price"], top) + '<span class="osa-hp-eta">' + esc(w) + "</span></li>")
    bought = any(sv(e, "kind") == "buy" for e in plan["events"])
    entry = "<span>Bought</span>" if bought else "<span>Buy by</span><em>" + esc(fmt_time(plan["entry_by"])) + "</em>"
    stop_note = "weekly close" if sv(plan, "stop_rule") == "weekly_close" else "any trade"
    raised = " (raised to break-even)" if float(plan["current_stop"]) > float(plan["stop"]) + 1e-12 else ""
    return ('<div class="osa-dt-plan osa-hp-plan">\n<div class="osa-dt-buy"><span>Entry: buy ' +
            pctf(float(plan["entry_weight"]), 0) + "</span><b>zone " + _pub_rel(plan["entry_low"], top) +
            " to the top</b>\n" + entry + '</div>\n<div class="osa-dt-stop"><span>Stop (' + stop_note + ")" + raised +
            "</span><b>" + _pub_rel(plan["current_stop"], top) +
            '</b></div>\n<div class="osa-hp-adds"><span>Average down (only before ' + escj(plan["targets"][0]["label"]) +
            ")</span><ol>" + adds + '</ol></div>\n<div class="osa-dt-sell"><span>Sell points</span><ol>' + sells +
            "</ol></div>\n</div>")


def _pub_times_html(plan):
    items = "<li><span>Issued</span> " + esc(fmt_time(plan["issued"])) + "</li>"
    if truthy(jget(plan, "time_stop")):
        items += "<li><span>Time stop</span> " + esc(fmt_time(plan["time_stop"])) + "</li>"
    items += "<li><span>Max hold</span> sell what is left by " + esc(fmt_time(plan["max_hold"])) + "</li>"
    if truthy(jget(plan, "reviews")):
        items += "<li><span>Reviews</span> " + _reviews(plan) + "</li>"
    return '<ul class="osa-hp-times">' + items + "</ul>"


def _pub_warn_html(items):
    lis = ""
    for w in _by_level(items):
        text = _pub_clean(jget(w, "text"))
        lv = sv(w, "level")
        if not text:
            text = "Time to sell." if lv == "SELL" else "Time to trim." if lv == "TRIM" else "Watch it."
        since = (' <span class="osa-muted">since ' + esc(fmt_time(w["since"])) + "</span>"
                 if truthy(jget(w, "since")) else "")
        lis += "<li>" + badge(lv, _level_badge(lv)) + " " + esc(text) + since + "</li>"
    return "" if not lis else '<div class="osa-dt-warn osa-hp-warn"><b>Sell warnings</b><ul>' + lis + "</ul></div>"


def _pub_card(rank, row, plan, m):
    r, p, product, name = _ident(row, plan)
    score = num(jget(r, "Score"))
    rating = jget(r, "Rating")
    status = todo = ""
    if plan is not None:
        status, todo = action(plan, num(jget(r, "Price")))
    badges = ((badge(status, _status_badge(status)) if plan is not None else "") +
              (badge(rating, _rating_badge(py_str(rating))) if truthy(rating) else ""))
    score_html = ('<span class="osa-dt-score" title="' + esc(m.score_help) + '"><small>' + esc(m.card_label) +
                  "</small> " + fixed(score, 0) + "</span>") if score is not None else ""
    if plan is not None:
        now = _pub_clean(todo)
        body = (('<p class="osa-hp-now"><b>Now:</b> ' + esc(now) + "</p>" if now else "") + _pub_plan_grid(plan) +
                _pub_times_html(plan) + _pub_warn_html(_values(plan["warnings"])))
    else:
        body = ('<p class="osa-hp-now"><b>No entry plan</b> (rated ' + esc(py_str(rating) if truthy(rating) else "n/a") +
                ")</p>")
    return _head(rank, product, name, score_html, badges) + body + "</div>"


def _pub_summary_rows(items):
    out = []
    for i, (row, plan) in enumerate(items, 1):
        r = row if row is not None else {}
        product = py_str(r["Product"]) if truthy(jget(r, "Product")) else py_str(plan["product"])
        rec = {"Rank": i, "Product": product, "href": "#osa-hp-" + product, "Score": _num_j(jget(r, "Score"))}
        if plan is not None:
            top = float(plan["entry_high"])
            first = plan["targets"][0]
            ws = _by_level(_values(plan["warnings"]))
            rec["Status"] = action(plan, num(jget(r, "Price")))[0]
            rec["Zone"] = _pub_rel(plan["entry_low"], top) + " to the top"
            rec["Entry_By"] = fmt_time(plan["entry_by"])[4:] if sv(plan, "status") == "WAITING" else "bought"
            rec["Stop"] = _pub_rel(plan["current_stop"], top)
            rec["Sell_1"] = _pub_rel(first["price"], top)
            rec["Sell_1_ETA"] = "reached" if truthy(first["hit"]) else fmt_time(first["eta"], True)[4:]
            if not ws:
                rec["Warning"] = ""
            else:
                c = _pub_clean(jget(ws[0], "text"))
                rec["Warning"] = sv(ws[0], "level") + ": " + (c if c else "see the card")
        else:
            rec["Status"] = jget(r, "Rating")
            rec["Warning"] = _pub_clean(jget(r, "No_Plan"))
        out.append(rec)
    return out


def _product_of(row, plan):
    return py_str(row["Product"]) if row is not None else py_str(jget(plan, "product"))


_STILL_HEAD = ('<h2 style="margin-top:22px">Still open from earlier lists</h2><p class="osa-sub">Plans that were bought '
               "while the stock was in the top 10. They stay here, with their sell points and warnings, until they "
               'close.</p><div class="osa-dt-grid osa-hp-grid">')


def render_top(m, picks, still, closed, rows_sorted, rows_count, failed, generated, ctx, links):
    """The top 10 page. failed: [(ticker, why)]; links(product) -> [(label, href)] or None."""
    cards = "".join(_card(i, r, p, m, [], m.card_label, links) for i, (r, p) in enumerate(picks, 1))
    still_cards = "".join(_card("", r, p, m, [], m.card_label, links) for r, p in still)
    top = {_product_of(r, p) for r, p in picks}
    all_rows = []
    for r in rows_sorted:
        x = {k: v for k, v in r.items() if not k.startswith("_")}
        pr = py_str(r["Product"])
        x["href"] = ("#osa-hp-" + pr) if pr in top else None
        all_rows.append(x)
    failed_note = ""
    if failed:
        listed = ", ".join(t + " (" + why + ")" for t, why in failed[:30])
        failed_note = '<p class="osa-small">Not analyzed: ' + esc(listed) + (" ..." if len(failed) > 30 else "") + "</p>"
    still_html = (_STILL_HEAD + still_cards + "</div>") if still else ""
    body = (crumbs([(m.title, "")]) + "\n<h1>" + esc(m.title) + "</h1>\n" + m.intro_html() +
            '\n<p class="osa-runinfo">Updated ' + esc(generated) + " ET &middot; " + str(rows_count) +
            " stocks analyzed &middot; times are US Eastern</p>\n" + m.market_html(ctx) +
            '\n<h2 style="margin-top:22px">Top ' + str(len(picks) if picks else 10) + " " + esc(m.noun) + "</h2>\n" +
            sortable_table("osa-" + m.key + "-top", _SUMMARY_COLUMNS, _summary_rows(picks), "Rank", False, False,
                           "No stock scored high enough for a plan this run.") +
            '\n<div class="osa-dt-grid osa-hp-grid">' + cards + "</div>\n" + still_html +
            '\n<h2 style="margin-top:22px">Closed plans</h2>\n' + _scoreboard(closed) + "\n" +
            _closed_table(closed, "osa-" + m.key + "-closed") +
            '\n<h2 style="margin-top:22px">Every analyzed stock</h2>\n' +
            sortable_table("osa-" + m.key + "-all", m.table_columns, all_rows, "Score", True, True, "No tickers.",
                           ("Reasons", "Why")) + "\n" + failed_note + "\n" + m.notes_html() + "\n" + T.TABLE_SCRIPT)
    return fragment(m.key, body, m.product, m.product_long)


def render_watchlist(m, wl, rows, book, failed, generated, ctx, links):
    """A watch list page. rows: {ticker: row}; failed: {ticker: why}."""
    active = book["active"]
    items = [(rows.get(p), active.get(p)) for p in wl.products]

    def key(x):
        s = num(jget(x[0], "Score")) if x[0] is not None else None
        sc = s if s else -1
        if x[0] is not None and truthy(jget(x[0], "Product")):
            pr = py_str(x[0]["Product"])
        elif x[1] is not None and truthy(jget(x[1], "product")):
            pr = py_str(x[1]["product"])
        else:
            pr = ""
        return (-sc, pr)
    items.sort(key=key)
    cards = ""
    for i, (row, plan) in enumerate(items, 1):
        if row is None and plan is None:
            continue
        nw = [] if (plan is not None or row is None) else m.warnings(row, None, ctx)
        cards += _card(i, row, plan, m, nw, m.card_label, links)
    missing = [p for p in wl.products if p not in rows and p not in active]
    missing_note = ""
    if missing:
        listed = ", ".join(p + " (" + failed.get(p, "no data") + ")" for p in missing)
        missing_note = ('<p class="osa-note">No analysis for ' + esc(listed) +
                        ". Check the ticker symbols and that the stock has enough price history.</p>")
    present = [x for x in items if x[0] is not None or x[1] is not None]
    top_page = "../../../../screeners/" + m.key + "/reports/" + m.key + "_top10.html"
    body = (crumbs([(m.title, top_page), (wl.user + " watch lists", ""), (wl.name, "")]) + "\n<h1>" + esc(wl.name) +
            ": " + esc(m.title) + '</h1>\n<p class="osa-sub">' + esc(m.watchlist_text) + " Watch list <b>" +
            esc(wl.stem) + "</b> of <b>" + esc(wl.user) + "</b>, " + str(len(wl.products)) +
            ' stocks.</p>\n<p class="osa-runinfo">Updated ' + esc(generated) +
            " ET &middot; times are US Eastern</p>\n" + m.market_html(ctx) + "\n" +
            sortable_table("osa-" + m.key + "-wl", _SUMMARY_COLUMNS, _summary_rows(present), "Rank", False, False) +
            "\n" + missing_note + '\n<div class="osa-dt-grid osa-hp-grid">' + cards +
            '</div>\n<h2 style="margin-top:22px">Closed plans</h2>\n' + _scoreboard(book["closed"]) + "\n" +
            _closed_table(book["closed"], "osa-" + m.key + "-wl-closed") + "\n" + m.notes_html() + "\n" + T.TABLE_SCRIPT)
    return fragment(m.key + "-watchlist", body, m.product, m.product_long)


_PUB_SUMMARY = [Col3("Rank", "#", "int"), Col3("Product", "Ticker", "ticker"), Col3("Score", "Score", "score"),
                Col3("Status", "Now", "badge"), Col3("Zone", "Entry zone", "text"),
                Col3("Entry_By", "Buy by (ET)", "text"), Col3("Stop", "Stop", "text"), Col3("Sell_1", "Sell 1", "text"),
                Col3("Sell_1_ETA", "Sell 1 around", "text"), Col3("Warning", "Warning", "wrap")]
_PUB_ANALYZED = [Col3("Product", "Ticker", "ticker"), Col3("Score", "Score", "score"), Col3("Rating", "Rating", "badge"),
                 Col3("Top10", "In the top 10", "text")]


def render_top_public(m, picks, still, closed, generated, rows_in, rows_count):
    """The open website's copy: the model's own values only, no prices."""
    cards = "".join(_pub_card(i, r, p, m) for i, (r, p) in enumerate(picks, 1))
    still_cards = "".join(_pub_card("", r, p, m) for r, p in still)
    closed_rows = [{"product": p["product"], "issued_text": fmt_time(p["issued"])[4:],
                    "closed_text": fmt_time(p["closed"])[4:], "status": jget(p, "status"),
                    "result_pct": jget(p, "result_pct"), "close_reason": _pub_clean(jget(p, "close_reason"))}
                   for p in closed[:60]]
    top = set()
    for r, p in picks:
        top.add(py_str(r["Product"]) if (r is not None and truthy(jget(r, "Product"))) else py_str(jget(p, "product")))

    def key(r):
        s = num(jget(r, "Score"))
        return (-(s if s else 0), py_str(jget(r, "Product")))
    analyzed = sorted(rows_in, key=key)
    all_rows = [{"Product": jget(r, "Product"), "Score": _num_j(jget(r, "Score")), "Rating": jget(r, "Rating"),
                 "Top10": "yes" if py_str(jget(r, "Product")) in top else ""} for r in analyzed]
    still_html = (_STILL_HEAD + still_cards + "</div>") if still else ""
    body = (crumbs([(m.title, "")]) + "\n<h1>" + esc(m.title) + "</h1>\n" + m.intro_html() +
            '\n<p class="osa-sub">Each plan\'s levels are shown as percentages from the top of its entry zone, with its '
            "dates. Prices\nand charts are not shown here. Education and research only, not financial advice.</p>\n"
            '<p class="osa-runinfo">Updated ' + esc(generated) + " ET &middot; " + str(rows_count) +
            ' stocks analyzed &middot; times are US Eastern</p>\n<h2 style="margin-top:22px">Top ' +
            str(len(picks) if picks else 10) + " " + esc(m.noun) + "</h2>\n" +
            sortable_table("osa-" + m.key + "-top", _PUB_SUMMARY, _pub_summary_rows(picks), "Rank", False, False,
                           "No stock scored high enough for a plan this run.") +
            '\n<div class="osa-dt-grid osa-hp-grid">' + cards + "</div>\n" + still_html +
            '\n<h2 style="margin-top:22px">Closed plans</h2>\n' + _scoreboard(closed) + "\n" +
            sortable_table("osa-" + m.key + "-closed", _CLOSED_COLUMNS, closed_rows, "closed_text", True, True,
                           "No closed plans yet.") +
            '\n<h2 style="margin-top:22px">Every analyzed stock</h2>\n' +
            sortable_table("osa-" + m.key + "-all", _PUB_ANALYZED, all_rows, "Score") + "\n" + m.notes_html() + "\n" +
            T.TABLE_SCRIPT)
    return fragment(m.key, body, m.product, m.product_long)


# ---- the public text check (the rule: pandas_csv.PUBLIC_BANNED_RE, A243 whole words)
_ARTICLE = re.compile(r"<(/?)article\b", re.ASCII)


def public_banned(s):
    return pc.public_banned(s)


def public_text(text, path):
    """(text, warning): <article> as <div>; a banned word left in a public file gives a warning ("" none)."""
    text = _ARTICLE.sub(r"<\1div", text)
    word = pc.public_banned_word(text)
    warning = "public file " + path + ": '" + word + "' in a public page" if word else ""
    return text, warning
