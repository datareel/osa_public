#!/usr/bin/env python3
# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Writes ./prod_root: an invented engine data folder for the site export and trade report goldens (make_goldens.sh). It
takes the place of the reference engine's real-data fixtures carry_*, site_hold_* and cash_flows_* (not shipped).

  cores/registry.json        production core "public"
  etc/ocacore_site.json      the code names (public = phobos, private_rules = kestrel, ai_trader = deimos)
  cores/public/2026-12-12/   a replayed day (every record origin "replay"): never published
  cores/public/2026-12-14/   a long through T1 then the stop, a flatten loss, a refused entry, a short covered at T1
  cores/public/2026-12-15/   one round trip, and two longs carried out at 20:00 (carry_out)
  cores/public/2026-12-16/   the two carried longs come back (carry_in): one sells at T1, one is still open;
                             a fresh entry still open; minute bars for the marks (inputs.jsonl)
  cores/ai_trader/2026-12-15, 2026-12-16   AI Trader days with recorded decisions and AI cost lines
  cores/private_rules/2026-12-16           a core with a code name that is not the production core
  cores/tam_public/hold, cores/fam_public/hold   hold books (book.json) and journals: open plans, a plan waiting
                             for its entry, a closed winner, a closed loser, a plan retired before its entry
  cores/public/etc/cash_flows.json   a deposit after the start
  var/manager_status.json    the manager's last status (public running)
The core.json files are copied from the repository's cores/ at golden time (make_goldens.sh), not written here.
Tickers are invented QZ.. names; prices are in the engine's units (1/10000 dollar) where the engine writes them so.
Run: python3 make_inputs.py (writes next to this script)."""
import json
import os
import shutil

U = 10000   # engine price and money units per dollar


def px(d):
    return int(round(d * U))


def put(root, rel, text):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w") as f:
        f.write(text)


def jl(rows):
    return "".join(json.dumps(r, sort_keys=True, separators=(",", ":")) + "\n" for r in rows)


def order(i, sym, side, otype, qty, purpose, tag, t, limit=0.0, stop=0.0, risk_stop=0.0):
    return {"type": "order", "id": i, "symbol": sym, "side": side, "otype": otype, "qty": qty, "limit": px(limit),
            "stop": px(stop), "purpose": purpose, "tag": tag, "risk_stop": px(risk_stop), "placed": 0, "time": t}


def fill(i, sym, side, qty, price, purpose, tag, t):
    return {"type": "fill", "id": i, "symbol": sym, "side": side, "qty": qty, "price": px(price), "t": 0,
            "purpose": purpose, "tag": tag, "time": t}


def carry_plan(core, sym, buy, stop, t1, t2, high, qty, entered):
    return {"breakeven": False, "buy": px(buy), "high": px(high), "own_risk": False, "risk": px(buy - stop),
            "source": "plan", "stop": px(stop), "t1": px(t1), "t2": px(t2), "trail": False,
            "memory": {"bought": qty, "risk": round(buy - stop, 4), "record": {
                "closed": 0, "core": core, "day": "", "entered": entered, "entry_bucket": "open", "gap_bucket": "0_10",
                "hold_min": 0, "id": "%s||%s|0" % (core, sym), "model": "sip_rules", "news": "unknown",
                "options_lean": "absent", "pnl": 0.0, "price_band": "5_10", "r_mult": 0.0, "regime": "unknown",
                "rvol_bucket": "u2", "setup": "untagged", "source": "osa", "symbol": sym}}}


def carry(kind, core, sym, qty, cost, last, from_day, t, plan):
    return {"type": kind, "symbol": sym, "qty": qty, "cost": px(cost), "last": px(last), "from_day": from_day,
            "realized": 0, "plan": plan, "time": t}


def public_days(prod_root):
    d12 = [dict(r, origin="replay") for r in (
        fill(1, "QZRP", "BUY", 100, 4.00, "entry", "b1", "2026-12-12T09:45:00"),
        fill(2, "QZRP", "SELL", 100, 4.40, "target", "t1", "2026-12-12T10:30:00"))]
    put(prod_root, "cores/public/2026-12-12/journal.jsonl", jl(d12))
    put(prod_root, "cores/public/2026-12-12/summary.json", '{"core":"public","day":"2026-12-12","realized":40.0,"origin":"replay"}\n')

    d14 = [
        order(1, "QZAA", "BUY", "LIMIT", 200, "entry", "b1", "2026-12-14T09:39:00", limit=6.00, risk_stop=5.70),
        fill(1, "QZAA", "BUY", 200, 6.00, "entry", "b1", "2026-12-14T09:40:00"),
        order(2, "QZAA", "SELL", "STOP", 200, "stop", "sl", "2026-12-14T09:40:00", stop=5.70),
        order(3, "QZAA", "SELL", "LIMIT", 100, "target", "t1", "2026-12-14T09:40:00", limit=6.60),
        fill(3, "QZAA", "SELL", 100, 6.60, "target", "t1", "2026-12-14T10:05:00"),
        fill(2, "QZAA", "SELL", 100, 5.70, "stop", "sl", "2026-12-14T11:20:00"),
        {"type": "refused", "symbol": "QZZZ", "side": "BUY", "purpose": "entry", "qty": 10,
         "reason": "max_open_positions reached", "time": "2026-12-14T10:40:00"},
        fill(4, "QZAB", "BUY", 300, 3.50, "entry", "b1", "2026-12-14T11:00:00"),
        fill(5, "QZAB", "SELL", 300, 3.38, "flatten", "flat", "2026-12-14T15:56:00"),
        order(6, "QZSA", "SHORT", "LIMIT", 100, "entry", "s1", "2026-12-14T09:50:00", limit=25.00, risk_stop=25.60),
        fill(6, "QZSA", "SHORT", 100, 25.00, "entry", "s1", "2026-12-14T09:52:00"),
        fill(7, "QZSA", "COVER", 100, 23.90, "target", "t1", "2026-12-14T12:15:00"),
        {"type": "snapshot", "cash": px(25000 - 60 - 36 + 110), "realized": px(-60 + 60 - 36 + 110), "closed": 4,
         "entries": 3, "losses": 1, "positions": {}, "time": "2026-12-14T20:00:00"}]
    put(prod_root, "cores/public/2026-12-14/journal.jsonl", jl(d14))
    put(prod_root, "cores/public/2026-12-14/summary.json",
        '{"core":"public","day":"2026-12-14","realized":74.0,"round_trips":3,"wins":2,"losses":1}\n')

    e15 = 1797345000   # 2026-12-15T09:30:00 ET
    pc = carry_plan("public", "QZAC", 8.00, 7.60, 8.80, 9.20, 8.30, 250, e15 + 600)
    pd = carry_plan("public", "QZAD", 12.50, 11.90, 13.40, 14.00, 12.75, 160, e15 + 3000)
    d15 = [
        fill(1, "QZAE", "BUY", 100, 15.00, "entry", "b1", "2026-12-15T09:45:00"),
        fill(2, "QZAE", "SELL", 100, 15.75, "target", "t1", "2026-12-15T10:45:00"),
        fill(3, "QZAC", "BUY", 250, 8.00, "entry", "b1", "2026-12-15T09:40:00"),
        fill(4, "QZAD", "BUY", 160, 12.50, "entry", "b1", "2026-12-15T10:20:00"),
        carry("carry_out", "public", "QZAC", 250, 2000.00, 8.25, "2026-12-15", "2026-12-15T20:00:00", pc),
        carry("carry_out", "public", "QZAD", 160, 2000.00, 12.40, "2026-12-15", "2026-12-15T20:00:00", pd),
        {"type": "snapshot", "cash": px(25074 + 75 - 4000), "realized": px(75), "closed": 1, "entries": 3, "losses": 0,
         "positions": {"QZAC": {"cost": px(2000), "qty": 250}, "QZAD": {"cost": px(2000), "qty": 160}},
         "time": "2026-12-15T20:00:00"}]
    put(prod_root, "cores/public/2026-12-15/journal.jsonl", jl(d15))
    put(prod_root, "cores/public/2026-12-15/summary.json", json.dumps({
        "core": "public", "day": "2026-12-15", "realized": 75.0, "round_trips": 1, "wins": 1, "losses": 0,
        "carried": [{"symbol": "QZAC", "qty": 250, "cost": 2000.0, "last": 8.25},
                    {"symbol": "QZAD", "qty": 160, "cost": 2000.0, "last": 12.4}]}, sort_keys=True) + "\n")

    d16 = [
        carry("carry_in", "public", "QZAC", 250, 2000.00, 8.25, "2026-12-15", "2026-12-16T04:00:00", pc),
        carry("carry_in", "public", "QZAD", 160, 2000.00, 12.40, "2026-12-15", "2026-12-16T04:00:00", pd),
        order(1, "QZAC", "SELL", "LIMIT", 250, "target", "t1", "2026-12-16T09:30:00", limit=8.80),
        order(2, "QZAC", "SELL", "STOP", 250, "stop", "sl", "2026-12-16T09:30:00", stop=7.60),
        fill(1, "QZAC", "SELL", 250, 8.80, "target", "t1", "2026-12-16T10:12:00"),
        {"type": "cancel", "id": 2, "why": "filled", "time": "2026-12-16T10:12:00"},
        order(3, "QZAD", "SELL", "STOP", 160, "stop", "sl", "2026-12-16T09:30:00", stop=11.90),
        order(4, "QZAF", "BUY", "LIMIT", 120, "entry", "b1", "2026-12-16T10:29:00", limit=9.50, risk_stop=9.10),
        fill(4, "QZAF", "BUY", 120, 9.50, "entry", "b1", "2026-12-16T10:30:00"),
        order(5, "QZAF", "SELL", "STOP", 120, "stop", "sl", "2026-12-16T10:30:00", stop=9.10),
        order(6, "QZAF", "SELL", "LIMIT", 60, "target", "t1", "2026-12-16T10:30:00", limit=10.40)]
    put(prod_root, "cores/public/2026-12-16/journal.jsonl", jl(d16))
    put(prod_root, "cores/public/2026-12-16/inputs.jsonl",
        '{"type":"minute","m":960,"bars":[["QZAD",0,%d,%d,%d,%d,500],["QZAF",0,%d,%d,%d,%d,400]],"rows":[]}\n'
        % (px(12.6), px(12.7), px(12.55), px(12.65), px(9.6), px(9.7), px(9.55), px(9.68)))
    put(prod_root, "cores/public/etc/cash_flows.json",
        '{"schema": "cash_flows/1", "starting_cash": 25000, "flows": [{"day": "2026-12-15", "amount": 5000}]}\n')


def ai_days(prod_root):
    for day, rows, dec, cost in (
        ("2026-12-15",
         [fill(1, "QZAG", "BUY", 50, 20.00, "entry", "b1", "2026-12-15T09:48:00"),
          fill(2, "QZAG", "SELL", 50, 21.10, "target", "t1", "2026-12-15T11:02:00")],
         [{"symbol": "QZAG", "model": "ai_trader", "result": "placed", "why": "placed",
           "reason": "over the premarket high on rising volume", "time": "2026-12-15T09:47:00"},
          {"symbol": "QZAH", "model": "ai_trader", "result": "refused", "why": "over max_risk_per_trade",
           "reason": "too big", "time": "2026-12-15T10:20:00"}], 1.40),
        ("2026-12-16",
         [fill(1, "QZAH", "BUY", 200, 4.10, "entry", "b1", "2026-12-16T09:41:00"),
          fill(2, "QZAH", "SELL", 200, 3.95, "stop", "sl", "2026-12-16T10:05:00")],
         [{"symbol": "QZAH", "model": "ai_trader", "result": "placed", "why": "placed",
           "reason": "holds the open's range", "time": "2026-12-16T09:40:00"}], 0.85)):
        put(prod_root, "cores/ai_trader/%s/journal.jsonl" % day, jl(rows))
        put(prod_root, "cores/ai_trader/%s/decisions.jsonl" % day, jl(dec))
        put(prod_root, "cores/ai_trader/%s/inputs.jsonl" % day, jl([{"type": "ai", "t": 1, "ok": True, "cost_usd": cost}]))
    put(prod_root, "cores/private_rules/2026-12-16/journal.jsonl", jl([
        fill(1, "QZAA", "BUY", 100, 6.10, "entry", "b1", "2026-12-16T09:36:00"),
        fill(2, "QZAA", "SELL", 100, 6.35, "target", "t1", "2026-12-16T10:01:00")]))


def hold_plan(pid, sym, issued, low, high, stop, targets, score, rating="BUY", status="OPEN"):
    return {"adds": [{"price": round(low * 0.96, 4), "weight": 0.25}, {"price": round(low * 0.93, 4), "weight": 0.25}],
            "breakeven_after": 1, "close_reason": "", "closed": None, "entry_by": "2026-12-18T16:00:00",
            "entry_high": high, "entry_low": low, "entry_weight": 0.5, "id": pid, "issued": issued,
            "max_hold": "2027-03-15T16:00:00", "model": "tam", "product": sym, "rating": rating, "score": score,
            "status": status, "stop": stop, "stop_rule": "low",
            "targets": [{"part": p, "price": t} for p, t in targets], "time_stop": "2027-01-20T16:00:00"}


def hold_position(plan, shares, cost, stop, adopted, entered):
    return {"adopted": adopted, "bought": shares, "cost": px(cost), "entered": entered, "exiting": "",
            "filled": ["e"] if shares else [], "invested": px(cost), "open": shares > 0, "plan": plan, "proceeds": 0,
            "realized": 0, "shares": shares, "sold_by": "", "stop": px(stop)}


def hold_book(prod_root, core, cash0, plan_dollars, disaster, prefix):
    a, b, c = prefix + "1", prefix + "2", prefix + "3"   # tickers
    pa = hold_plan("tam-%s-202612112030" % a, a, "2026-12-11T20:30:00", 24.20, 24.80, 21.90,
                   [(1 / 3.0, 26.40), (0.5, 27.90), (1.0, 29.60)], 78.5)
    pb = hold_plan("tam-%s-202612142030" % b, b, "2026-12-14T20:30:00", 9.70, 9.95, 8.80,
                   [(1 / 3.0, 10.70), (0.5, 11.30), (1.0, 12.10)], 74.0, rating="PULLBACK")
    pw = hold_plan("tam-%s-202612152030" % c, c, "2026-12-15T20:30:00", 51.00, 52.20, 46.40,
                   [(1 / 3.0, 56.00), (0.5, 59.00), (1.0, 63.00)], 81.0)
    sa, sb = int(plan_dollars * 0.5 // 24.80), int(plan_dollars * 0.5 // 9.95)
    ca, cb = round(sa * 24.80, 2), round(sb * 9.95, 2)
    win_pid, loss_pid, retire_pid = ("tam-%s-202612102030" % (prefix + s) for s in ("4", "5", "6"))
    invested_w, realized_w, invested_l, realized_l = 2400.00, 180.00, 2500.00, -210.00
    cash = cash0 - ca - cb + realized_w + realized_l
    marks = {a: px(25.30), b: px(9.60), c: px(53.10)}
    held_value = sa * 25.30 + sb * 9.60
    book = {
        "ai_cost": 0.0, "ai_day": "", "cash": px(cash), "last_close": "2026-12-15", "last_open": "2026-12-16",
        "marks": marks, "steps": 12, "tickets": {}, "units": "1/10000 dollar", "version": 1,
        "closed": [
            {"adopted": "2026-12-11", "closed": "2026-12-14", "invested": px(invested_w),
             "memory": {"bought": 100, "entered": "2026-12-11", "rating": "BUY", "risk": px(240), "score": 77.0},
             "plan_id": win_pid, "realized": px(realized_w), "reason": "target 3 reached", "symbol": prefix + "4"},
            {"adopted": "2026-12-11", "closed": "2026-12-15", "invested": px(invested_l),
             "memory": {"bought": 125, "entered": "2026-12-11", "rating": "BUY", "risk": px(250), "score": 72.0},
             "plan_id": loss_pid, "realized": px(realized_l),
             "reason": "the model ended the plan: Sell signal: Daily close under the 50 day average: the swing trend is broken",
             "symbol": prefix + "5"},
            {"adopted": "2026-12-11", "closed": "2026-12-14", "invested": 0,
             "memory": {"bought": 0, "entered": "", "rating": "BUY", "risk": 0, "score": 70.5},
             "plan_id": retire_pid, "realized": 0, "reason": "buy-by passed", "symbol": prefix + "6"}],
        "orders": [{"id": 9, "limit": px(52.20), "placed": 1797435600, "plan_id": pw["id"], "purpose": "entry",
                    "qty": int(plan_dollars * 0.5 // 52.20), "side": "BUY", "stop": 0, "symbol": c, "tag": "e",
                    "type": "LIMIT"}],
        "positions": {
            pa["id"]: hold_position(pa, sa, ca, 21.90, "2026-12-14", "2026-12-14"),
            pb["id"]: hold_position(pb, sb, cb, 8.80, "2026-12-15", "2026-12-15"),
            pw["id"]: hold_position(pw, 0, 0.0, 0.0, "2026-12-16", "")},
        "settings": {"average_down": True, "book": "", "buy_pad_pct": 1.0, "close_delay_min": 40,
                     "disaster_stop_pct": disaster, "manual_buys": False, "max_exposure": cash0, "max_open_plans": 10,
                     "min_price": 1.0, "open_at": "09:40", "plan_dollars": plan_dollars, "sell_on_drop": True,
                     "sell_pad_pct": 1.0, "start_day": "", "stop_rule": "disaster", "stop_wider_mult": 2.0,
                     "virtual_cash": cash0},
        "skipped": {"tam-%s-202612152030" % (prefix + "7"): "score under the floor"},
        "summary": {"cash": round(cash, 2), "closed": 3, "equity": round(cash + held_value, 4),
                    "held_cost": round(ca + cb, 2), "holdings_value": round(held_value, 4), "positions_open": 2,
                    "positions_waiting": 1, "realized": realized_w + realized_l,
                    "unrealized": round(held_value - ca - cb, 4)}}
    put(prod_root, "cores/%s/hold/book.json" % core, json.dumps(book, indent=1, sort_keys=True) + "\n")
    rows = [
        {"type": "adopt", "plan_id": win_pid, "symbol": prefix + "4", "entry_by": "2026-12-12T16:00:00",
         "entry_high": 24.30, "score": 77.0, "stop": 21.60, "time": "2026-12-11T09:40:20"},
        {"type": "fill", "id": 1, "leg": "e", "plan_id": win_pid, "symbol": prefix + "4", "side": "BUY", "qty": 100,
         "price": 24.00, "cash_after": cash0 - 2400.0, "shares_after": 100, "time": "2026-12-11T09:45:00"},
        {"type": "fill", "id": 2, "leg": "t3", "plan_id": win_pid, "symbol": prefix + "4", "side": "SELL", "qty": 100,
         "price": 25.80, "cash_after": cash0 + 180.0, "shares_after": 0, "time": "2026-12-14T11:10:00"},
        {"type": "fill", "id": 3, "leg": "e", "plan_id": loss_pid, "symbol": prefix + "5", "side": "BUY", "qty": 125,
         "price": 20.00, "cash_after": cash0 - 2320.0, "shares_after": 125, "time": "2026-12-11T09:50:00"},
        {"type": "equity", "day": "2026-12-11", "cash": cash0 - 4900.0, "equity": cash0 - 35.0, "held_cost": 4900.0,
         "holdings_value": 4865.0, "positions_open": 2, "positions_waiting": 0, "realized": 0.0, "unrealized": -35.0,
         "closed": 0, "time": "2026-12-11T16:40:00"},
        {"type": "retire", "plan_id": retire_pid, "symbol": prefix + "6", "invested": 0.0, "realized": 0.0,
         "why": "buy-by passed", "time": "2026-12-14T16:40:00"},
        {"type": "equity", "day": "2026-12-14", "cash": cash0 - 2320.0 + 180.0, "equity": cash0 + 95.0,
         "held_cost": 2500.0, "holdings_value": 2415.0, "positions_open": 1, "positions_waiting": 0,
         "realized": 180.0, "unrealized": -85.0, "closed": 2, "time": "2026-12-14T16:40:00"},
        {"type": "fill", "id": 4, "leg": "e", "plan_id": pa["id"], "symbol": a, "side": "BUY", "qty": sa,
         "price": 24.80, "cash_after": 0.0, "shares_after": sa, "time": "2026-12-14T09:42:00"},
        {"type": "exit", "plan_id": loss_pid, "symbol": prefix + "5", "shares": 125, "at": "the next open",
         "why": "the model ended the plan: Sell signal", "time": "2026-12-14T16:40:00"},
        {"type": "fill", "id": 5, "leg": "x", "plan_id": loss_pid, "symbol": prefix + "5", "side": "SELL", "qty": 125,
         "price": 18.32, "cash_after": 0.0, "shares_after": 0, "time": "2026-12-15T09:41:00"},
        {"type": "fill", "id": 6, "leg": "e", "plan_id": pb["id"], "symbol": b, "side": "BUY", "qty": sb,
         "price": 9.95, "cash_after": 0.0, "shares_after": sb, "time": "2026-12-15T09:44:00"},
        {"type": "equity", "day": "2026-12-15", "cash": round(cash, 2), "equity": round(cash + sa * 25.0 + sb * 9.80, 2),
         "held_cost": round(ca + cb, 2), "holdings_value": round(sa * 25.0 + sb * 9.80, 2), "positions_open": 2,
         "positions_waiting": 0, "realized": -30.0, "unrealized": round(sa * 25.0 + sb * 9.80 - ca - cb, 2),
         "closed": 3, "time": "2026-12-15T16:40:00"},
        {"type": "adopt", "plan_id": pw["id"], "symbol": c, "entry_by": "2026-12-18T16:00:00", "entry_high": 52.20,
         "score": 81.0, "stop": 46.40, "time": "2026-12-16T09:40:20"},
        {"type": "order", "id": 9, "kind": "LIMIT", "leg": "e", "plan_id": pw["id"], "symbol": c, "side": "BUY",
         "qty": int(plan_dollars * 0.5 // 52.20), "limit": 52.20, "time": "2026-12-16T09:40:20"}]
    put(prod_root, "cores/%s/hold/journal.jsonl" % core, jl(rows))


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    prod_root = os.path.join(here, "prod_root")
    shutil.rmtree(prod_root, ignore_errors=True)
    put(prod_root, "cores/registry.json", '{"production": "public"}\n')
    put(prod_root, "etc/ocacore_site.json", json.dumps({
        "show_ai": True, "ai_core": "ai_trader", "private_words": ["owner"],
        "code_names": {"public": "phobos", "private_rules": "kestrel", "ai_trader": "deimos"}}, sort_keys=True) + "\n")
    public_days(prod_root)
    ai_days(prod_root)
    hold_book(prod_root, "tam_public", 50000.0, 5000.0, 10.0, "QZT")
    hold_book(prod_root, "fam_public", 100000.0, 10000.0, 30.0, "QZF")
    put(prod_root, "var/manager_status.json",
        '{"time":"2026-12-16T16:25:00","cores":{"public":{"day":"2026-12-16"},"tam_public":{"day":"2026-12-16"}}}\n')
    print("site inputs written in %s" % prod_root)


if __name__ == "__main__":
    main()
