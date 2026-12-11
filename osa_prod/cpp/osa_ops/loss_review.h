/*
Copyright (c) 2022-2026 DataReel Software Development

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation, either version 3 of the License, or
(at your option) any later version, with the additional terms in the
NOTICE file.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU
General Public License for more details.

You should have received a copy of the GNU General Public License
along with this program. If not, see <https://www.gnu.org/licenses/>.

NOT FINANCIAL ADVICE: for data analysis only; see NOTICE.
*/
// SPDX-License-Identifier: GPL-3.0-or-later

// loss_review.h: the daily loss review in C++ (the production twin of osa_public's python/osa_sip/osa_sip/
// loss_review.py; the owner 11/02: "every loss documented with all exact entry/exit points, times, technicals, news
// headlines with times, and candle patterns"). Included by osa_journal.cpp (the journal's 5 minute job calls it) and
// osa_loss_review.cpp (by hand). For every losing round trip of a day on every account: the fills, the plan, the exit
// reason, technicals at the entry and the exit, the higher timeframe context, the 9 x 4 indicator checklist, candle
// patterns, toxicity, the news from the prior close to the exit, what the stock did after the exit, a likely cause.
// Writes $OSA_DATA/journal/losses/<day>.jsonl (append: the last line of an id is current) and <day>.md. INTERNAL ONLY.
#ifndef OSA_OPS_LOSS_REVIEW_H
#define OSA_OPS_LOSS_REVIEW_H

#include "htf.h"
#include "mtf.h"
#include "mtf_feed.h"
#include "pandas_lite.h"
#include "patterns.h"
#include "toxicity.h"

namespace lr {
using otr::J;
namespace fs = std::filesystem;
const double RECHECK_MIN = 30;
const size_t MAX_NEWS = 30;
const double NaN = std::numeric_limits<double>::quiet_NaN();

// ---- small helpers
J r_(std::optional<double> x, int n = 4) { return !x || *x != *x ? J() : J(otr::py_round(*x, n)); }
J r_(double x, int n = 4) { return x != x ? J() : J(otr::py_round(x, n)); }
std::string jstr(const J &o, const char *k) { return o.is_object() && o.contains(k) && o[k].is_string() ? o[k].get<std::string>() : ""; }
J jget(const J &o, const char *k) { return o.is_object() && o.contains(k) ? o[k] : J(); }
std::optional<double> num(const J &v) {
    double d;
    if(v.is_number()) return v.get<double>();
    if(v.is_string() && reg::py_float_str(v.get<std::string>(), d)) return d;
    return std::nullopt;
}
struct Et { int y, mo, d, h, mi, s; int dmin() const { return h * 60 + mi; } std::string date() const { char b[16]; snprintf(b, sizeof b, "%04d-%02d-%02d", y, mo, d); return b; } };
Et et_of(double utc) { time_t x = (time_t)std::floor(utc); struct tm l; localtime_r(&x, &l); return {l.tm_year + 1900, l.tm_mon + 1, l.tm_mday, l.tm_hour, l.tm_min, l.tm_sec}; }
double et_at(const std::string &day, int h, int m) { struct tm t = {}; strptime(day.c_str(), "%Y-%m-%d", &t); t.tm_hour = h; t.tm_min = m; t.tm_isdst = -1; return (double)mktime(&t); }
std::string et_text(double utc, const char *fmt) { time_t x = (time_t)std::floor(utc); struct tm l; localtime_r(&x, &l); char b[40]; strftime(b, sizeof b, fmt, &l); return b; }
// naive ET seconds (the trader headers' clock) of a UTC time
double naive_of(double utc) { Et e = et_of(utc); return (double)timegm(&*[&] { static struct tm t; t = {}; t.tm_year = e.y - 1900; t.tm_mon = e.mo - 1; t.tm_mday = e.d; t.tm_hour = e.h; t.tm_min = e.mi; t.tm_sec = e.s; return &t; }()) + (utc - std::floor(utc)); }
std::string utf8_prefix(const std::string &s, size_t n) {       // the first n code points
    size_t i = 0, k = 0;
    while(i < s.size() && k < n) { unsigned char c = s[i]; i += c < 0x80 ? 1 : (c >> 5) == 6 ? 2 : (c >> 4) == 14 ? 3 : 4; k++; }
    return s.substr(0, std::min(i, s.size()));
}
std::string fmt_money(double v) {      // f"{v:,.2f}"
    char b[64];
    snprintf(b, sizeof b, "%.2f", std::fabs(v));
    std::string s = b, ip = s.substr(0, s.find('.')), fp = s.substr(s.find('.'));
    std::string g;
    for(size_t i = 0; i < ip.size(); i++) { if(i && (ip.size() - i) % 3 == 0) g += ','; g += ip[i]; }
    return (v < 0 && (g != "0" || fp != ".00") ? "-" : "") + g + fp;
}
std::string fmt_money0(double v) {     // f"{v:,.0f}"
    char b[64];
    snprintf(b, sizeof b, "%.0f", std::fabs(v));
    std::string ip = b, g;
    for(size_t i = 0; i < ip.size(); i++) { if(i && (ip.size() - i) % 3 == 0) g += ','; g += ip[i]; }
    return (v < 0 && g != "0" ? "-" : "") + g;
}
std::string pyv(const J &v) { return v.is_null() ? "None" : v.is_boolean() ? (v.get<bool>() ? "True" : "False") : otr::py_str(v); }

// ---- minute bars as frames (ET aware index in Python; UTC seconds here)
struct Row { double t; double o, h, l, c, v; };
using Frame = std::vector<Row>;
Frame frame_of(const J &bars) {         // _frame: duplicates dropped (the first kept), sorted
    Frame f;
    std::set<double> seen;
    if(bars.is_array())
        for(auto &b : bars) {
            auto t = jr::parse_time(jstr(b, "t"), false);
            if(!t || seen.count(*t)) continue;
            seen.insert(*t);
            f.push_back({*t, num(jget(b, "o")).value_or(NaN), num(jget(b, "h")).value_or(NaN), num(jget(b, "l")).value_or(NaN), num(jget(b, "c")).value_or(NaN),
                         otr::py_truthy(jget(b, "v")) ? num(jget(b, "v")).value_or(0) : 0.0});
        }
    std::stable_sort(f.begin(), f.end(), [](const Row &a, const Row &b) { return a.t < b.t; });
    return f;
}
Frame five_of(const Frame &m1) {        // resample('5min', left, left).agg(...).dropna()
    std::map<double, Row> out;
    for(auto &r : m1) {
        double k = std::floor(r.t / 300.0) * 300.0;
        auto it = out.find(k);
        if(it == out.end()) out[k] = {k, r.o, r.h, r.l, r.c, r.v};
        else { Row &y = it->second; y.h = std::max(y.h, r.h); y.l = std::min(y.l, r.l); y.c = r.c; y.v += r.v; }
    }
    Frame f;
    for(auto &kv : out) f.push_back(kv.second);
    return f;
}
std::optional<double> rsi14(const otr::Col &c, size_t n = 14) {
    if(c.size() <= n) return std::nullopt;
    otr::Col up(c.size(), NaN), dn(c.size(), NaN);
    for(size_t i = 1; i < c.size(); i++) { double d = c[i] - c[i - 1]; up[i] = d > 0 ? d : 0.0; dn[i] = d < 0 ? -d : 0.0; }
    otr::Col eu = otr::ewm(up, 1.0 / n), ed = otr::ewm(dn, 1.0 / n);
    double u = eu.back(), d = ed.back();
    if(d == 0) return 100.0;                           // rs = inf
    double rs = u / d;
    return otr::py_round(100 - 100 / (1 + rs), 1);
}
std::pair<J, J> psar(const Frame &b, double af0 = 0.02, double step = 0.02, double amax = 0.2) {
    if(b.size() < 3) return {J(), J()};
    bool up = true;
    double af = af0, ep = b[0].h, sar = b[0].l;
    for(size_t i = 1; i < b.size(); i++) {
        sar = sar + af * (ep - sar);
        if(up) {
            sar = std::min({sar, b[i - 1].l, i > 1 ? b[i - 2].l : b[i - 1].l});
            if(b[i].l < sar) { up = false; sar = ep; ep = b[i].l; af = af0; }
            else if(b[i].h > ep) { ep = b[i].h; af = std::min(amax, af + step); }
        } else {
            sar = std::max({sar, b[i - 1].h, i > 1 ? b[i - 2].h : b[i - 1].h});
            if(b[i].h > sar) { up = true; sar = ep; ep = b[i].h; af = af0; }
            else if(b[i].l < ep) { ep = b[i].l; af = std::min(amax, af + step); }
        }
    }
    return {J(otr::py_round(sar, 4)), J(up ? "up" : "down")};
}
J technicals(const Frame &m1_all, double at, double price, const std::string &day) {
    if(m1_all.empty()) return J::object();
    Frame closed, today;
    for(auto &r : m1_all) if(r.t + 60 <= at) closed.push_back(r);
    if(closed.empty()) return J::object();
    for(auto &r : closed) if(et_of(r.t).date() == day) today.push_back(r);
    J out = J::object();
    out["price"] = r_(price);
    int tm = et_of(at).dmin();
    int ss = (570 <= tm && tm < 960) ? 570 : tm >= 960 ? 960 : 240;
    otr::Col tpv, vol;
    for(auto &r : today) if(et_of(r.t).dmin() >= ss) { tpv.push_back((r.h + r.l + r.c) / 3 * r.v); vol.push_back(r.v); }
    if(!vol.empty()) { double vs = otr::np_sum(vol); out["vwap"] = vs > 0 ? r_(otr::np_sum(tpv) / vs) : J(); }
    Frame b5all = five_of(closed), b5;
    for(auto &r : b5all) if(r.t + 300 <= at) b5.push_back(r);
    otr::Col c5;
    for(auto &r : b5) c5.push_back(r.c);
    auto last = [](const otr::Col &x) { return x.back(); };
    if(c5.size() >= 9) out["ema9_5m"] = r_(last(otr::ewm_span(c5, 9)));
    if(c5.size() >= 20) out["ema20_5m"] = r_(last(otr::ewm_span(c5, 20)));
    if(c5.size() >= 50) out["sma50_5m"] = r_(otr::np_sum(otr::Col(c5.end() - 50, c5.end())) / 50.0);
    if(c5.size() >= 200) out["ma200_5m"] = r_(otr::np_sum(otr::Col(c5.end() - 200, c5.end())) / 200.0);
    if(c5.size() >= 30) {
        otr::Col e12 = otr::ewm_span(c5, 12), e26 = otr::ewm_span(c5, 26), macd(c5.size()), hist(c5.size());
        for(size_t i = 0; i < c5.size(); i++) macd[i] = e12[i] - e26[i];
        otr::Col sig = otr::ewm_span(macd, 9);
        for(size_t i = 0; i < c5.size(); i++) hist[i] = macd[i] - sig[i];
        size_t n = hist.size();
        out["macd_5m"] = r_(macd.back(), 5); out["macd_signal_5m"] = r_(sig.back(), 5); out["macd_hist_5m"] = r_(hist.back(), 5);
        out["macd_hist_slope3_5m"] = n >= 4 ? r_((hist[n - 1] - hist[n - 4]) / 3, 6) : J();
    }
    auto rs = rsi14(c5);
    out["rsi14_5m"] = rs ? J(*rs) : J();
    Frame tail(b5.size() > 120 ? b5.end() - 120 : b5.begin(), b5.end());
    auto ps = psar(tail);
    out["psar_5m"] = ps.first; out["psar_trend_5m"] = ps.second;
    if(closed.size() >= 21) {
        otr::Col v20;
        for(size_t i = closed.size() - 21; i < closed.size() - 1; i++) v20.push_back(closed[i].v);
        double avg = otr::np_sum(v20) / 20.0;
        out["rel_volume_1m"] = avg ? r_(closed.back().v / avg, 2) : J();
    }
    if(!today.empty()) {
        double hod = -1e300, lod = 1e300;
        for(auto &r : today) { hod = std::max(hod, r.h); lod = std::min(lod, r.l); }
        out["pct_from_hod"] = hod ? r_((price / hod - 1) * 100, 2) : J();
        out["pct_from_lod"] = lod ? r_((price / lod - 1) * 100, 2) : J();
    }
    const Row *prior = nullptr;
    for(auto &r : m1_all) { Et e = et_of(r.t); if(e.date() < day && e.dmin() < 960) prior = &r; }
    if(prior) { double pc = prior->c; out["prior_close"] = r_(pc); out["pct_from_prior_close"] = pc ? r_((price / pc - 1) * 100, 2) : J(); }
    out["spread_pct"] = nullptr;
    return out;
}
J after_exit(const Frame &m1_day, double at, double price, const std::string &day, double now) {
    if(m1_day.empty() || !price) return {{"complete", false}};
    double close_at = et_at(day, 20, 0), from = std::floor(at / 60) * 60 + 60;
    J out = J::object();
    for(auto &we : std::vector<std::pair<std::string, double>>{{"30m", at + 1800}, {"60m", at + 3600}, {"close", close_at}}) {
        double hi = -1e300, lo = 1e300;
        bool any = false;
        for(auto &r : m1_day) if(r.t >= from && r.t < we.second) { any = true; hi = std::max(hi, r.h); lo = std::min(lo, r.l); }
        out["max_up_" + we.first + "_pct"] = any ? r_((hi / price - 1) * 100, 2) : J();
        out["max_down_" + we.first + "_pct"] = any ? r_((lo / price - 1) * 100, 2) : J();
    }
    out["complete"] = now >= close_at;
    return out;
}

// ---- the trades
J max_position(const std::string &data, const std::string &account) {
    std::string f = account.rfind("core:", 0) == 0 ? data + "/cores/" + account.substr(5, account.find(':', 5) == std::string::npos ? std::string::npos : account.find(':', 5) - 5) + "/trading/trade_settings_paper.json"
                                                   : data + "/trading/" + (account.rfind("live", 0) == 0 ? "trade_settings_live.json" : "trade_settings_paper.json");
    bool ok;
    J d = jr::read_json(f, ok);
    if(!ok || !d.is_object()) return J();
    auto v = num(jget(d, "max_position_dollars"));
    return v && *v ? J(*v) : J();
}
J trips(const std::string &data, const std::string &day) {
    J out = J::array();
    for(auto &al : jr::ledgers(data, day)) {
        J recs;
        std::vector<J> rows;
        try { recs = otr::ledger::read_records(al.second); rows = jr::day_rows(day, recs); } catch(...) { continue; }
        auto types = jr::entry_types(recs);
        otr::ledger::DayState state = otr::ledger::fold(recs);
        for(auto &row : rows) {
            if(jstr(row, "Result") != "Loss") continue;
            std::string tk = jstr(row, "Ticker");
            std::map<std::string, J> first_fill;
            for(auto &r : recs) {
                auto q = num(jget(r, "filled_qty"));
                if(jstr(r, "event") == "status" && q && *q > 0 && otr::py_truthy(jget(r, "client_order_id"))) {
                    std::string c = otr::py_str(r["client_order_id"]);
                    if(!first_fill.count(c)) first_fill[c] = jget(r, "time");
                }
            }
            std::vector<J> fills;
            for(auto &coid : state.orders.keys) {
                const J &o = *state.orders.find(coid);
                auto q = num(jget(o, "filled_qty"));
                if(jstr(o, "ticker") != tk || !(q && *q > 0)) continue;
                J ff = first_fill.count(coid) && otr::py_truthy(first_fill[coid]) ? first_fill[coid] : jget(o, "placed_at");
                fills.push_back({{"side", jget(o, "side")}, {"leg", jget(o, "leg")}, {"purpose", jget(o, "purpose")}, {"type", jget(o, "order_type")},
                                 {"qty", jget(o, "filled_qty")}, {"price", jget(o, "filled_price")}, {"time", ff}, {"order_id", coid}});
            }
            std::stable_sort(fills.begin(), fills.end(), [](const J &a, const J &b) { return pyv(a["time"]) < pyv(b["time"]); });
            J entries = J::array(), exits = J::array();
            for(auto &f : fills) { if(jstr(f, "side") == "BUY") entries.push_back(f); else if(jstr(f, "side") == "SELL") exits.push_back(f); }
            if(entries.empty() || exits.empty()) continue;
            J levels = J::object(), tox, tox_why = "";
            J events = J::array();
            static const std::set<std::string> EV = {"plan_exit", "ext_stop", "exit_fallback", "exit_protect", "target_refused", "reject", "stop_level", "human",
                                                     "entry_broken", "lockout", "toxicity_shadow", "toxic_loss_exit"};
            for(auto &r : recs) {
                J intent = jget(r, "intent");
                if(jstr(r, "ticker") != tk && !(intent.is_object() && jstr(intent, "ticker") == tk)) continue;
                std::string ev = jstr(r, "event");
                if(ev == "entry_levels") {
                    levels = r.contains("levels") && r["levels"].is_object() ? r["levels"] : J::object();
                    if(r.contains("toxicity")) tox = r["toxicity"];
                    if(r.contains("toxicity_reasons")) tox_why = r["toxicity_reasons"];
                }
                if(EV.count(ev)) {
                    std::string detail;
                    for(const char *k : {"reason", "note", "message", "stop", "stop_price", "action"}) if(otr::py_truthy(jget(r, k))) { detail = pyv(r[k]); break; }
                    events.push_back({{"time", jget(r, "time")}, {"event", ev}, {"detail", utf8_prefix(detail, 160)}});
                }
            }
            std::string reason = otr::py_truthy(jget(row, "Exits")) ? pyv(row["Exits"]) : "";
            std::vector<std::string> plan;
            bool ext = false;
            for(auto &e : events) { if(jstr(e, "event") == "plan_exit") plan.push_back(jstr(e, "detail")); if(jstr(e, "event") == "ext_stop") ext = true; }
            if(!plan.empty()) reason = reason.empty() ? plan.back() : reason + "; " + plan.back();
            if(ext) reason = reason.empty() ? "watched stop" : reason + "; watched stop";
            J ev20 = J::array();
            for(size_t i = events.size() > 20 ? events.size() - 20 : 0; i < events.size(); i++) ev20.push_back(events[i]);
            auto np = num(jget(row, "Net_Pct"));
            J rec = J::object();
            rec["id"] = day + "|" + al.first + "|" + tk; rec["day"] = day; rec["account"] = al.first; rec["ticker"] = tk;
            rec["entry_type"] = types.count(tk) ? types[tk] : "plan_limit"; rec["session"] = jget(row, "Session"); rec["shares"] = jget(row, "Shares");
            rec["cost"] = jget(row, "Cost"); rec["avg_buy"] = jget(row, "Avg_Buy"); rec["avg_sell"] = jget(row, "Avg_Sell"); rec["pnl"] = jget(row, "Net");
            rec["pnl_pct"] = r_((np ? *np : 0.0) * 100, 2); rec["entries"] = entries; rec["exits"] = exits;
            rec["plan"] = {{"buy", jget(levels, "Buy_Start")}, {"stop", jget(levels, "Stop_Exit")}, {"t1", jget(levels, "Sell_Target_1")}, {"t2", jget(levels, "Sell_Target_2")}};
            rec["exit_reason"] = reason.empty() ? "sold" : reason; rec["events"] = ev20; rec["toxicity"] = tox; rec["toxicity_reasons"] = tox_why;
            rec["max_position_dollars"] = max_position(data, al.first);
            out.push_back(rec);
        }
    }
    return out;
}

// ---- news
J news_for(const std::string &data, const std::string &ticker, const std::string &day, double since, double until) {
    std::string store = fs::exists(data + "/db/news/store") || !fs::exists(data + "/news/store") ? data + "/db/news/store" : data + "/news/store";
    std::vector<J> out;
    for(int k : {3, 2, 1, 0}) {
        std::ifstream f(store + "/" + jr::add_days(day, -k) + "/news.jsonl");
        if(!f) continue;
        std::string line;
        while(std::getline(f, line)) {
            if(line.find(ticker) == std::string::npos) continue;
            J j;
            if(!reg::loads(line, j) || !j.is_object()) continue;
            bool has = false;
            for(const char *k2 : {"symbols", "subjects"}) if(j.contains(k2) && j[k2].is_array()) for(auto &s : j[k2]) if(s.is_string() && s.get<std::string>() == ticker) has = true;
            if(!has || !otr::py_truthy(jget(j, "time"))) continue;
            auto t = jr::parse_time(jstr(j, "time"), false);
            if(!t || *t < since || *t > until) continue;
            out.push_back({{"time", et_text(*t, "%Y-%m-%d %H:%M")}, {"source", otr::py_truthy(jget(j, "publisher")) ? j["publisher"] : jget(j, "api")}, {"api", jget(j, "api")},
                           {"headline", utf8_prefix(otr::py_truthy(jget(j, "title")) ? pyv(j["title"]) : "", 240)}, {"rating", jget(j, "rating")}, {"id", jget(j, "id")}});
        }
    }
    std::stable_sort(out.begin(), out.end(), [](const J &a, const J &b) { return a["time"].get<std::string>() < b["time"].get<std::string>(); });
    std::set<std::string> seen;
    std::vector<J> uniq;
    for(auto &n : out) { std::string id = n["id"].dump(); if(seen.count(id)) continue; seen.insert(id); uniq.push_back(n); }
    J r = J::array();
    for(size_t i = uniq.size() > MAX_NEWS ? uniq.size() - MAX_NEWS : 0; i < uniq.size(); i++) r.push_back(uniq[i]);
    return r;
}

// ---- patterns
otr::Frame trader_frame(const Frame &m1) {
    otr::Frame f;
    for(auto &r : m1) f.push(et_text(r.t, "%Y-%m-%dT%H:%M:%S"), r.o, r.h, r.l, r.c, r.v);
    return f;
}
J patterns_at(const std::string &ticker, const std::string &day, const Frame &m1_day, double at) {
    if(m1_day.size() < 3) return J::array();
    double at_naive = naive_of(std::floor(at / 60) * 60);          // at.strftime('%H:%M') on the day
    J items = otr::patterns::pattern_checks(ticker, day, trader_frame(m1_day), J::array({"1m", "2m", "5m"}), 3, otr::Opt(), otr::Opt(), otr::Opt(), "", at_naive);
    J out = J::array();
    for(auto &i : items) out.push_back({{"name", jget(i, "name")}, {"tf", jget(i, "tf")}, {"direction", jget(i, "direction")}, {"verdict", jget(i, "verdict")},
                                        {"book_ref", otr::py_truthy(jget(i, "book_ref")) ? i["book_ref"] : J("")}});
    return out;
}

// ---- the likely cause
std::vector<std::string> causes(const J &rec) {
    std::vector<std::string> out;
    std::set<std::string> ev;
    for(auto &e : rec["events"]) ev.insert(jstr(e, "event"));
    for(const char *k : {"reject", "exit_fallback", "exit_protect", "target_refused"}) if(ev.count(k)) { out.push_back("failed / duplicate exit order"); break; }
    auto mp = num(jget(rec, "max_position_dollars")), cost = num(jget(rec, "cost"));
    if(mp && *mp && (cost ? *cost : 0) > *mp * 1.02) out.push_back("oversize ($" + fmt_money0(*cost) + " over the $" + fmt_money0(*mp) + " limit)");
    J te = rec.contains("tech_entry") && rec["tech_entry"].is_object() ? rec["tech_entry"] : J::object();
    auto price = otr::py_truthy(jget(te, "price")) ? num(te["price"]) : num(jget(rec, "avg_buy"));
    auto sma = num(jget(te, "sma50_5m")), vwap = num(jget(te, "vwap")), slope = num(jget(te, "macd_hist_slope3_5m"));
    if(price && *price && ((sma && *sma && *price > *sma * 1.12) || (vwap && *vwap && *price > *vwap * 1.02 && slope && *slope < 0))) out.push_back("chased extended");
    long long shorts = 0, longs = 0;
    for(auto &p : rec.value("patterns_entry", J::array())) { if(jstr(p, "direction") == "short") shorts++; if(jstr(p, "direction") == "long") longs++; }
    if(shorts && shorts > longs) out.push_back("bearish pattern at entry");
    double t_in = *jr::parse_time(jstr(rec["entries"][0], "time"), true);
    bool news_near = false;
    for(auto &n : rec.value("news", J::array())) { auto t = jr::parse_time(jstr(n, "time") + ":00", true); if(t && *t >= t_in - 3600 && *t <= t_in) news_near = true; }
    auto p30 = num(jget(rec, "price_entry_30m"));
    if(news_near && p30 && price && *price && *p30 < *price) out.push_back("news fade");
    J plan = rec.contains("plan") && rec["plan"].is_object() ? rec["plan"] : J::object();
    auto stop = num(jget(plan, "stop"));
    double minstop = 1e300;
    bool any_stop = false;
    for(auto &x : rec["exits"]) {
        std::string leg = jstr(x, "leg");
        if((!leg.empty() && leg.back() == 's') || leg.rfind("xs", 0) == 0) { any_stop = true; minstop = std::min(minstop, num(jget(x, "price")).value_or(0)); }
    }
    if(stop && *stop && any_stop && minstop < *stop * 0.99) out.push_back("gap through the stop");
    auto buy = otr::py_truthy(jget(plan, "buy")) ? num(plan["buy"]) : num(jget(rec, "avg_buy"));
    J after = rec.contains("after") && rec["after"].is_object() ? rec["after"] : J::object();
    auto up60 = num(jget(after, "max_up_60m_pct")), sell = num(jget(rec, "avg_sell")), ab = num(jget(rec, "avg_buy"));
    if(stop && *stop && buy && *buy && (*buy - *stop) / *buy < 0.015 && up60 && sell && *sell && *sell * (1 + *up60 / 100) > (ab ? *ab : 0))
        out.push_back("stop too tight (back over the entry within 60 min)");
    if((ab ? *ab : 0) < 1) out.push_back("sub-$1 slippage");
    std::string reason = pyv(jget(rec, "exit_reason"));
    if(reason.find("time stop") != std::string::npos) out.push_back("time stop");
    if(reason.find("flatten") != std::string::npos) out.push_back("flatten");
    if(out.empty()) out.push_back("stop hit (no rule matched)");
    return out;
}

// ---- files
std::map<std::string, J> load_records(const std::string &path, std::vector<std::string> *order = nullptr) {
    std::map<std::string, J> out;
    std::ifstream f(path);
    std::string l;
    while(std::getline(f, l)) {
        J r;
        if(!reg::loads(l, r) || !r.is_object() || !otr::py_truthy(jget(r, "id"))) continue;
        std::string id = otr::py_str(r["id"]);
        if(order && !out.count(id)) order->push_back(id);
        out[id] = r;
    }
    return out;
}
std::vector<std::string> prior_days(const std::string &day, size_t n = 3) {
    std::vector<std::string> out;
    std::string d = day;
    while(out.size() < n) {
        d = jr::add_days(d, -1);
        struct tm t = {};
        strptime(d.c_str(), "%Y-%m-%d", &t);
        t.tm_hour = 12; t.tm_isdst = -1;
        mktime(&t);
        if(t.tm_wday != 0 && t.tm_wday != 6) out.push_back(d);
    }
    return out;
}
J summary(const std::vector<J> &recs) {
    std::vector<std::pair<std::string, long long>> by_cause;
    auto bump = [&](const std::string &k) { for(auto &p : by_cause) if(p.first == k) { p.second++; return; } by_cause.push_back({k, 1}); };
    J by_acct = J::object();
    std::vector<double> pnls;
    for(auto &r : recs) {
        for(auto &c : r.value("likely_cause", J::array())) { std::string s = c.get<std::string>(); bump(s.substr(0, s.find(" ("))); }
        std::string k = jstr(r, "account") + " / " + pyv(jget(r, "entry_type"));
        if(!by_acct.contains(k)) by_acct[k] = {{"losses", 0}, {"pnl", 0.0}};
        by_acct[k]["losses"] = by_acct[k]["losses"].get<long long>() + 1;
        by_acct[k]["pnl"] = otr::py_round(by_acct[k]["pnl"].get<double>() + num(jget(r, "pnl")).value_or(0), 2);
        pnls.push_back(num(jget(r, "pnl")).value_or(0));
    }
    std::stable_sort(by_cause.begin(), by_cause.end(), [](auto &a, auto &b) { return a.second > b.second; });
    J bc = J::object();
    for(auto &p : by_cause) bc[p.first] = p.second;
    return {{"losses", recs.size()}, {"pnl", recs.empty() ? J(0LL) : J(otr::py_round(otr::py_sum(pnls), 2))}, {"by_cause", bc}, {"by_account_entry_type", by_acct}};
}
std::string fmt_tech(const J &t) {
    std::string s;
    for(const char *k : {"price", "vwap", "ema9_5m", "ema20_5m", "sma50_5m", "ma200_5m", "macd_5m", "macd_signal_5m", "macd_hist_5m", "macd_hist_slope3_5m", "rsi14_5m", "psar_5m",
                         "psar_trend_5m", "rel_volume_1m", "pct_from_hod", "pct_from_lod", "pct_from_prior_close"})
        if(t.is_object() && t.contains(k) && !t[k].is_null()) s += (s.empty() ? "" : ", ") + std::string(k) + " " + pyv(t[k]);
    return s.empty() ? "(no bars)" : s;
}
void write_md(const std::string &path, const std::string &day, const std::vector<J> &recs) {
    J s = summary(recs);
    std::vector<std::string> L = {"# Loss review " + day + " (internal: trades and news headlines, never published)", "",
                                  "**" + pyv(s["losses"]) + " losing round trip(s), $" + fmt_money(num(s["pnl"]).value_or(0)) + "**", ""};
    if(!s["by_cause"].empty()) {
        L.push_back("| Likely cause | Losses |"); L.push_back("|---|---|");
        for(auto it = s["by_cause"].begin(); it != s["by_cause"].end(); ++it) L.push_back("| " + it.key() + " | " + pyv(*it) + " |");
        L.push_back("");
    }
    if(!s["by_account_entry_type"].empty()) {
        L.push_back("| Account / entry type | Losses | P&L |"); L.push_back("|---|---|---|");
        for(auto it = s["by_account_entry_type"].begin(); it != s["by_account_entry_type"].end(); ++it)
            L.push_back("| " + it.key() + " | " + pyv((*it)["losses"]) + " | $" + fmt_money((*it)["pnl"].get<double>()) + " |");
        L.push_back("");
    }
    L.push_back("| Account | Ticker | Type | Shares | Avg buy | Avg sell | P&L | Exit | Likely cause |");
    L.push_back("|---|---|---|---|---|---|---|---|---|");
    std::vector<const J *> sorted;
    for(auto &r : recs) sorted.push_back(&r);
    std::stable_sort(sorted.begin(), sorted.end(), [](const J *a, const J *b) { return num(jget(*a, "pnl")).value_or(0) < num(jget(*b, "pnl")).value_or(0); });
    auto causes_text = [](const J &r) { std::string c; for(auto &x : r.value("likely_cause", J::array())) c += (c.empty() ? "" : "; ") + x.get<std::string>(); return c; };
    for(auto *rp : sorted) {
        const J &r = *rp;
        L.push_back("| " + jstr(r, "account") + " | " + jstr(r, "ticker") + " | " + pyv(jget(r, "entry_type")) + " | " + pyv(jget(r, "shares")) + " | " + pyv(jget(r, "avg_buy")) + " | " +
                    pyv(jget(r, "avg_sell")) + " | $" + fmt_money(num(jget(r, "pnl")).value_or(0)) + " (" + pyv(jget(r, "pnl_pct")) + "%) | " + utf8_prefix(pyv(jget(r, "exit_reason")), 60) +
                    " | " + causes_text(r) + " |");
    }
    for(auto *rp : sorted) {
        const J &r = *rp;
        J p = r.contains("plan") && r["plan"].is_object() ? r["plan"] : J::object();
        L.push_back("");
        L.push_back("## " + jstr(r, "ticker") + " - " + jstr(r, "account") + " - " + pyv(jget(r, "entry_type")) + " - $" + fmt_money(num(jget(r, "pnl")).value_or(0)));
        L.push_back("");
        L.push_back("- Likely cause: **" + causes_text(r) + "**");
        if(otr::py_truthy(jget(r, "annotation")))
            L.push_back("- Annotation: " + pyv(r["annotation"]) + " (learn: " + (otr::py_truthy(r.value("learn", J(true))) ? "yes" : "no") + ")");
        L.push_back("- Plan: buy " + pyv(jget(p, "buy")) + ", stop " + pyv(jget(p, "stop")) + ", T1 " + pyv(jget(p, "t1")) + ", T2 " + pyv(jget(p, "t2")) + "; exit: " + pyv(jget(r, "exit_reason")));
        L.push_back("- Toxicity: " + pyv(jget(r, "toxicity")) + " (" + (otr::py_truthy(jget(r, "toxicity_reasons")) ? pyv(r["toxicity_reasons"]) : "-") + ")");
        for(auto &f : r["entries"]) L.push_back("- Entry " + pyv(jget(f, "leg")) + ": " + pyv(jget(f, "qty")) + " @ " + pyv(jget(f, "price")) + " at " + pyv(jget(f, "time")) + " (" + pyv(jget(f, "order_id")) + ")");
        for(auto &f : r["exits"])
            L.push_back("- Exit " + pyv(jget(f, "leg")) + " (" + pyv(jget(f, "purpose")) + ", " + pyv(jget(f, "type")) + "): " + pyv(jget(f, "qty")) + " @ " + pyv(jget(f, "price")) + " at " +
                        pyv(jget(f, "time")) + " (" + pyv(jget(f, "order_id")) + ")");
        L.push_back("- Technicals at entry: " + fmt_tech(r.value("tech_entry", J::object())));
        J h = r.contains("htf_entry") && r["htf_entry"].is_object() ? r["htf_entry"] : J::object();
        if(!h.empty()) {
            J b = h.contains("4h") && h["4h"].is_object() ? h["4h"] : J::object();
            std::string comps;
            for(const char *k : {"sar_below", "above_mas", "vol_up", "sar_above", "below_mas", "vol_down"}) if(otr::py_truthy(jget(b, k))) comps += (comps.empty() ? "" : ", ") + std::string(k);
            J d = h.contains("daily") && h["daily"].is_object() ? h["daily"] : J::object();
            L.push_back("- Higher timeframe at entry: 4h " + pyv(jget(b, "bias")) + " (" + (comps.empty() ? "none" : comps) + "); daily trend " + pyv(jget(d, "trend")) + "; resistance " +
                        pyv(jget(h, "resistance")) + " (" + pyv(jget(h, "resistance_pct")) + "%, " + pyv(jget(h, "resistance_kind")) + "); support " + pyv(jget(h, "support")) + " (" +
                        pyv(jget(h, "support_pct")) + "%)");
        }
        if(otr::py_truthy(jget(r, "mtf_entry"))) L.push_back("- Indicator checklist at entry: " + otr::mtf::text(r["mtf_entry"]));
        L.push_back("- Technicals at exit: " + fmt_tech(r.value("tech_exit", J::object())));
        for(const char *side : {"entry", "exit"}) {
            std::string ps;
            for(auto &x : r.value(std::string("patterns_") + side, J::array()))
                ps += (ps.empty() ? "" : ", ") + pyv(jget(x, "name")) + "@" + pyv(jget(x, "tf")) + " (" + pyv(jget(x, "direction")) + ", " + pyv(jget(x, "verdict")) +
                      (otr::py_truthy(jget(x, "book_ref")) ? ", " + pyv(x["book_ref"]) : "") + ")";
            L.push_back(std::string("- Patterns at ") + side + ": " + (ps.empty() ? "-" : ps));
        }
        J a = r.contains("after") && r["after"].is_object() ? r["after"] : J::object();
        L.push_back("- After the exit: 30 min +" + pyv(jget(a, "max_up_30m_pct")) + "% / " + pyv(jget(a, "max_down_30m_pct")) + "%, 60 min +" + pyv(jget(a, "max_up_60m_pct")) + "% / " +
                    pyv(jget(a, "max_down_60m_pct")) + "%, to the close +" + pyv(jget(a, "max_up_close_pct")) + "% / " + pyv(jget(a, "max_down_close_pct")) + "%" +
                    (otr::py_truthy(jget(a, "complete")) ? "" : " (so far)"));
        J news = r.value("news", J::array());
        L.push_back("- News (" + std::to_string(news.size()) + "):" + (news.empty() ? " none" : ""));
        for(auto &n : news) L.push_back("  - " + jstr(n, "time") + " ET [" + pyv(jget(n, "source")) + ", " + pyv(jget(n, "rating")) + "] " + pyv(jget(n, "headline")));
        for(auto &e : r.value("events", J::array())) L.push_back("- " + pyv(jget(e, "time")) + " " + pyv(jget(e, "event")) + ": " + pyv(jget(e, "detail")));
    }
    std::string text;
    for(auto &l : L) text += l + "\n";
    jr::write_file_atomic(path, text);
}

// ---- one day
std::vector<J> review(const std::string &data, const std::string &day, const std::string &cache_dir, bool force = false) {
    double now = jr::now_utc();
    std::string out_dir = data + "/journal/losses", jl = out_dir + "/" + day + ".jsonl";
    std::vector<std::string> order;
    auto have = load_records(jl, &order);
    J found = trips(data, day);
    auto notes = load_records(out_dir + "/annotations.jsonl");
    std::vector<size_t> todo;
    for(size_t i = 0; i < found.size(); i++) {
        std::string id = jstr(found[i], "id");
        auto oi = have.find(id);
        auto ni = notes.find(id);
        bool renote = ni != notes.end() && oi != have.end() && jget(oi->second, "exit_cause") != jget(ni->second, "exit_cause");
        if(oi != have.end() && !force && !renote) {
            const J &old = oi->second;
            if(otr::py_truthy(jget(old, "final")) && jget(old, "pnl") == jget(found[i], "pnl")) continue;
            auto last = jr::parse_time(otr::py_truthy(jget(old, "computed_at")) ? otr::py_str(old["computed_at"]) : "1970-01-01T00:00:00", true);
            if(jget(old, "pnl") == jget(found[i], "pnl") && last && now - *last < RECHECK_MIN * 60) continue;
        }
        todo.push_back(i);
    }
    if(!todo.empty()) {
        std::string today = jr::today_et();
        std::set<std::string> sset;
        for(auto i : todo) sset.insert(jstr(found[i], "ticker"));
        std::vector<std::string> syms(sset.begin(), sset.end());
        J day_bars = J::object();
        std::map<std::string, J> prior;
        std::string err;
        try {
            day_bars = jr::fetch_bars(syms, day, cache_dir, today);
            for(auto &p : prior_days(day)) {
                J pb = jr::fetch_bars(syms, p, cache_dir, today);
                for(auto it = pb.begin(); it != pb.end(); ++it) { if(!prior.count(it.key())) prior[it.key()] = J::array(); for(auto &b : *it) prior[it.key()].push_back(b); }
            }
        } catch(const std::exception &e) {
            day_bars = J::object();
            prior.clear();
            err = (std::string("BarsError: ") + e.what()).substr(0, 200);
        }
        std::map<std::string, std::pair<J, J>> htf;
        try {
            otr::mtf_feed::BarsMany bm = [](const otr::mtf_feed::BarsQuery &q) { return otr::alpaca_data::bars_many(q); };
            htf = otr::mtf_feed::htf_fetch(syms, day, data, bm);
        } catch(const std::exception &e) { std::printf("loss review %s: higher timeframe bars unavailable (%s)\n", day.c_str(), e.what()); }
        long long today_num = otr::mtf::day_of(otr::mtf_feed::wall_et()());
        for(auto i : todo) {
            J &t = found[i];
            std::string tk = jstr(t, "ticker");
            Frame m1_day = frame_of(day_bars.contains(tk) ? day_bars[tk] : J::array());
            Frame m1_all = frame_of(prior.count(tk) ? prior[tk] : J::array());
            { std::set<double> seen; for(auto &r : m1_all) seen.insert(r.t); for(auto &r : m1_day) if(!seen.count(r.t)) m1_all.push_back(r); }
            std::stable_sort(m1_all.begin(), m1_all.end(), [](const Row &a, const Row &b) { return a.t < b.t; });
            double t_in = *jr::parse_time(pyv(t["entries"][0]["time"]), true), t_out = *jr::parse_time(pyv(t["exits"].back()["time"]), true);
            double px_in = num(jget(t["entries"][0], "price")).value_or(0), px_out = num(jget(t["exits"].back(), "price")).value_or(0);
            t["tech_entry"] = technicals(m1_all, t_in, px_in, day);
            t["tech_exit"] = technicals(m1_all, t_out, px_out, day);
            auto hit = htf.find(tk);
            if(hit != htf.end())
                t["htf_entry"] = otr::htf::context_at(tk, et_text(t_in, "%Y-%m-%d %H:%M:%S"), px_in, otr::htf::from_bars(hit->second.first), otr::htf::from_bars(hit->second.second));
            else t["htf_entry"] = J::object();
            try {
                if(m1_all.empty()) t["mtf_entry"] = otr::mtf::na("no bars");
                else {
                    J rows = J::array();
                    for(auto &r : m1_all) rows.push_back(J::array({et_text(r.t, "%Y-%m-%dT%H:%M:%S"), r.o, r.h, r.l, r.c, r.v}));
                    otr::mtf::TB m60 = hit != htf.end() ? otr::mtf::from_rows(otr::mtf_feed::alpaca_rows(hit->second.second, true)) : otr::mtf::TB();
                    t["mtf_entry"] = otr::mtf::matrix(otr::mtf::from_rows(rows), m60, naive_of(t_in));
                }
            } catch(const std::exception &e) { t["mtf_entry"] = {{"na", std::string(e.what()).substr(0, 120)}}; }
            t["patterns_entry"] = patterns_at(tk, day, m1_day, t_in);
            t["patterns_exit"] = patterns_at(tk, day, m1_day, t_out);
            t["news"] = news_for(data, tk, day, et_at(prior_days(day, 1)[0], 16, 0), t_out);
            const Row *w = nullptr;
            for(auto &r : m1_day) if(r.t >= t_in + 29 * 60 && r.t <= t_in + 31 * 60) w = &r;
            t["price_entry_30m"] = w ? r_(w->c) : J();
            t["after"] = after_exit(m1_day, t_out, px_out, day, now);
            if(t["toxicity"].is_null()) {
                J row = {{"Close", px_in}};
                for(auto it = t["plan"].begin(); it != t["plan"].end(); ++it) row[it.key()] = *it;
                std::string text;
                for(auto &n : t["news"]) text += (text.empty() ? "" : " ") + jstr(n, "headline");
                auto sc = otr::toxicity::score(row, text, today_num);
                std::string why;
                for(auto &x : sc.second) why += (why.empty() ? "" : "; ") + x;
                t["toxicity"] = sc.first; t["toxicity_reasons"] = why;
            }
            J lc = J::array();
            for(auto &c : causes(t)) lc.push_back(c);
            t["likely_cause"] = lc;
            auto ann = load_records(out_dir + "/annotations.jsonl");
            auto nit = ann.find(jstr(t, "id"));
            if(nit != ann.end()) {
                const J &note = nit->second;
                t["exit_cause"] = jget(note, "exit_cause"); t["learn"] = otr::py_truthy(note.value("learn", J(true)));
                t["annotation"] = otr::py_truthy(jget(note, "note")) ? note["note"] : J("");
                if(otr::py_truthy(jget(note, "exit_cause"))) { J l2 = J::array({"exit: " + pyv(note["exit_cause"]) + " (annotated)"}); for(auto &x : lc) l2.push_back(x); t["likely_cause"] = l2; }
            }
            t["final"] = otr::py_truthy(jget(t["after"], "complete"));
            t["computed_at"] = et_text(now, "%Y-%m-%dT%H:%M:%S");
            t["bars_error"] = err;
            if(!have.count(jstr(t, "id"))) order.push_back(jstr(t, "id"));
            have[jstr(t, "id")] = t;
        }
        std::error_code ec;
        fs::create_directories(out_dir, ec);
        std::ofstream o(jl, std::ios::app);
        for(auto i : todo) { std::string s; jr::dump_compact(s, found[i]); o << s << "\n"; }
        std::printf("loss review %s: %zu loss(es) written (%zu today)%s\n", day.c_str(), todo.size(), found.size(), err.empty() ? "" : (" - " + err).c_str());
    }
    std::vector<J> recs;
    for(auto &t : found) { auto it = have.find(jstr(t, "id")); if(it != have.end()) recs.push_back(it->second); }
    if(!todo.empty() || force || !fs::exists(out_dir + "/" + day + ".md")) write_md(out_dir + "/" + day + ".md", day, recs);
    return recs;
}

}  // namespace lr

#endif
