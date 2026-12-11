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

// check.h: the instant check of a hot item (python/osa_news/osa_news/check.py, bars.py, options.py, reader.py's
// news_for): does the stock's chart and its company confirm the news rating? Today's 1 minute bars (Alpaca SIP
// first, Yahoo through the yfinance child when Alpaca fails), the volume after the news, the options activity note
// (Alpaca OPRA, else Yahoo's chain), the facts and the FAM fundamentals, a recent offering in the news database.
// store / kept_rating / apply / tradeable put a check on its hot list entry.
//
// The network reads are an IO object (the parity tests hand in canned answers).
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#ifndef OSA_NEWS_HOT_CHECK_H
#define OSA_NEWS_HOT_CHECK_H

#include <condition_variable>
#include <functional>
#include <regex>
#include <thread>

#include "../osa_fetch/fetch_common.h"
#include "facts_cache.h"
#include "nh_py.h"
#include "hot.h"
#include "movers.h"
#include "yahoo_child.h"

namespace nh {

// ------------------------------------------------------------------ Python's sum() of JSON numbers (ints stay ints)
// CPython 3.12 builtin sum: an int total while the items are ints; at the first float, int + float, then Neumaier's
// compensated sum of the floats (an int item after that is added as a double)
inline J py_sum_json(const std::vector<J> &xs) {
    long long i = 0;
    size_t k = 0;
    for(; k < xs.size(); k++) {
        const J &x = xs[k];
        if(x.is_number_integer() || x.is_boolean()) { i += x.is_boolean() ? (x.get<bool>() ? 1 : 0) : x.get<long long>(); continue; }
        break;
    }
    if(k == xs.size()) return J(i);
    double f = double(i) + fnum(xs[k]), c = 0.0;
    for(k++; k < xs.size(); k++) {
        const J &x = xs[k];
        if(x.is_number_float()) {
            double v = x.get<double>();
            double t = f + v;
            if(std::fabs(f) >= std::fabs(v)) c += (f - t) + v;
            else c += (v - t) + f;
            f = t;
        } else {
            f += fnum(x);
        }
    }
    if(c != 0.0 && std::isfinite(c)) f += c;
    return J(f);
}
inline J or0(const J &v) { return truthy(v) ? v : J(0); }          // `b.get('v') or 0`
inline J jdiv(const J &a, double b) { return fnum(a) / b; }

// ------------------------------------------------------------------ bars.py
struct BarsResult { J bars = J::array(); std::string source = "none", fallback; };

struct Pause { double until = 0; std::string why; std::mutex mu; };
inline Pause &alpaca_pause() { static Pause p; return p; }
inline Pause &opra_pause() { static Pause p; return p; }

// The reads the check makes; each throws on a failure (the class name in PyErr.type when it has one)
struct CheckIO {
    // Alpaca SIP 1 minute bars of one symbol from start: bars.alpaca_bars (throws BarsErr)
    std::function<J(const std::string &, Tus, double)> alpaca_bars;
    // Yahoo's 1 minute bars of today (bars.yahoo_bars)
    std::function<J(const std::string &, double)> yahoo_bars;
    // the option contracts expiring within 30 days: Alpaca OPRA (throws OptionsErr) / Yahoo
    std::function<J(const std::string &, const std::string &)> alpaca_contracts, yahoo_contracts;
};
struct BarsErr : PyErr { explicit BarsErr(const std::string &m) : PyErr("BarsError", m) {} };
struct OptionsErr : PyErr { explicit OptionsErr(const std::string &m) : PyErr("OptionsError", m) {} };

// session_start: today's 4:00 US Eastern of an aware now
inline Tus session_start(Tus now) { Et t = et(now); return et_to_utc(t.dn, 4, 0, 0); }

inline std::string head160(const std::string &s) { return head(s, 160); }

// 12/07/2026 (SIP review): an answer about one symbol (HTTP 400 "invalid symbol", 404, 422) is that symbol's
// problem, not Alpaca's: it never pauses the Alpaca reads of every other hot check for 5 minutes (one bad
// symbol, ILM1, put 43 of 307 hot items on the Yahoo fallback on 12/07). Only an outage pauses.
inline bool symbol_only_error(const std::string &m) {
    return m.find("HTTP 400") != std::string::npos || m.find("HTTP 404") != std::string::npos ||
           m.find("HTTP 422") != std::string::npos || m.find("invalid symbol") != std::string::npos;
}

// bars.minute_bars
inline BarsResult minute_bars(const CheckIO &io, const std::string &symbol, Tus now, double timeout) {
    BarsResult r;
    double t = mono();
    std::string why;
    bool paused;
    std::string pwhy;
    { std::lock_guard<std::mutex> g(alpaca_pause().mu); paused = t < alpaca_pause().until; pwhy = alpaca_pause().why; }
    if(paused) why = head160("alpaca paused: " + pwhy);
    else {
        try {
            J bars = io.alpaca_bars(symbol, session_start(now), timeout);
            if(truthy(bars)) { r.bars = bars; r.source = "alpaca_sip"; return r; }
            why = "alpaca: no bars";
        } catch(const BarsErr &e) {
            why = head160(std::string("alpaca: ") + e.what());
            if(!symbol_only_error(e.what())) {
                std::lock_guard<std::mutex> g(alpaca_pause().mu);
                alpaca_pause().until = t + 300;
                alpaca_pause().why = head(e.what(), 120);
            }
        } catch(const PyErr &e) {
            why = head160("alpaca: " + e.type);
            std::lock_guard<std::mutex> g(alpaca_pause().mu);
            alpaca_pause().until = t + 300;
            alpaca_pause().why = e.type;
        } catch(const std::exception &e) {
            why = head160("alpaca: Exception");
            std::lock_guard<std::mutex> g(alpaca_pause().mu);
            alpaca_pause().until = t + 300;
            alpaca_pause().why = "Exception";
        }
    }
    J bars;
    try { bars = io.yahoo_bars(symbol, timeout); }
    catch(const PyErr &e) { r.fallback = head(why + "; yahoo: " + e.type + ": " + e.what(), 240); return r; }
    catch(const std::exception &e) { r.fallback = head(why + "; yahoo: Exception: " + e.what(), 240); return r; }
    r.bars = truthy(bars) ? bars : J::array();
    r.source = truthy(bars) ? "yahoo" : "none";
    r.fallback = why;
    return r;
}

// bars.quote_from_bars
inline J quote_from_bars(const BarsResult &res) {
    J out = J::object();
    out["source"] = res.source;
    if(!res.fallback.empty()) out["fallback"] = res.fallback;
    const J &bars = res.bars;
    if(!truthy(bars)) return out;
    std::vector<J> vs, ns;
    std::vector<J> pvs;
    for(auto &b : bars) {
        vs.push_back(or0(get(b, "v")));
        pvs.push_back(((fnum(b.at("h")) + fnum(b.at("l")) + fnum(b.at("c"))) / 3.0) * fnum(or0(get(b, "v"))));
        ns.push_back(or0(get(b, "n")));
    }
    J vol = py_sum_json(vs), pv = py_sum_json(pvs);
    double hi = fnum(bars[0].at("h")), lo = fnum(bars[0].at("l"));
    J hij = bars[0].at("h"), loj = bars[0].at("l");
    for(auto &b : bars) {
        if(fnum(b.at("h")) > hi) { hi = fnum(b.at("h")); hij = b.at("h"); }
        if(fnum(b.at("l")) < lo) { lo = fnum(b.at("l")); loj = b.at("l"); }
    }
    out["last"] = fnum(bars.back().at("c"));
    out["vwap"] = fnum(vol) > 0 ? J(fnum(pv) / fnum(vol)) : J();
    out["volume"] = fnum(vol);
    out["open"] = fnum(bars[0].at("o"));
    out["high"] = hij;
    out["low"] = loj;
    out["time"] = bars.back().at("t");
    J tr = py_sum_json(ns);
    out["trades"] = truthy(tr) ? tr : J();
    return out;
}

// bars.volume_after
inline J volume_after(const J &bars, Tus at) {
    std::vector<std::pair<Tus, const J *>> rows;
    for(auto &b : bars) { OptT t = parse_iso(get(b, "t")); if(t) rows.push_back({*t, &b}); }
    const Tus MIN = 60LL * 1000000;
    std::vector<const J *> pre;
    for(auto &r : rows) if(at - 30 * MIN <= r.first && r.first < at) pre.push_back(r.second);
    std::vector<J> pv;
    for(auto *b : pre) pv.push_back(or0(get(*b, "v")));
    double per_min = fnum(py_sum_json(pv)) / 30.0;
    std::optional<double> base_px;
    J base_j;
    if(!pre.empty()) { base_j = pre.back()->at("c"); }
    OptT last_t;
    if(!rows.empty()) last_t = rows.back().first;
    J out = J::object();
    for(int m : {1, 5, 15, 30}) {
        if(!last_t || *last_t < at + (m - 1) * MIN) continue;
        std::vector<const J *> win;
        for(auto &r : rows) if(at <= r.first && r.first < at + m * MIN) win.push_back(r.second);
        std::vector<J> wv;
        for(auto *b : win) wv.push_back(or0(get(*b, "v")));
        J v = py_sum_json(wv);
        J rec = J::object();
        rec["volume"] = v;
        rec["ratio"] = reg::py_round(fnum(v) / std::max(per_min * m, 2000.0), 2);
        rec["move"] = (!win.empty() && truthy(base_j)) ? J(reg::py_round(fnum(win.back()->at("c")) / fnum(base_j) - 1, 4)) : J();
        out[std::to_string(m)] = rec;
    }
    return out;
}

// the reaction watch's read: the move from the last close before the news to the newest bar, and the volume since
// the news against the 30 minutes before it (the same pace volume_after uses); {} without bars on both sides
inline J react_read(const J &bars, Tus at) {
    const Tus MIN = 60LL * 1000000;
    J base, last;
    std::vector<J> pre, post;
    Tus last_t = 0;
    for(auto &b : bars) {
        OptT t = parse_iso(get(b, "t"));
        if(!t) continue;
        if(at - 30 * MIN <= *t && *t < at) { pre.push_back(or0(get(b, "v"))); base = b.at("c"); }
        else if(*t < at) base = b.at("c");
        if(*t >= at) { post.push_back(or0(get(b, "v"))); last = b.at("c"); last_t = *t; }
    }
    J out = J::object();
    if(!truthy(base) || !truthy(last)) return out;
    double mins = std::max(1.0, double(last_t - at) / MIN + 1);
    double per_min = fnum(py_sum_json(pre)) / 30.0;
    out["move"] = reg::py_round(fnum(last) / fnum(base) - 1, 4);
    out["ratio"] = reg::py_round(fnum(py_sum_json(post)) / std::max(per_min * mins, 2000.0), 2);
    out["minutes"] = reg::py_round(mins, 0);
    return out;
}

// ------------------------------------------------------------------ options.py
inline J summarize_options(const J &contracts, const J &price, long long today_dn) {
    std::vector<J> cvs, pvs, ois, ntms;
    for(auto &c : contracts) {
        bool call = c.at("type") == J("C");
        (call ? cvs : pvs).push_back(c.at("volume"));
        if(!get(c, "oi").is_null()) ois.push_back(c.at("oi"));
    }
    J cv = py_sum_json(cvs), pv = py_sum_json(pvs);
    J ntm = 0.0;
    if(truthy(price)) {
        double p = fnum(price);
        for(auto &c : contracts)
            if(c.at("type") == J("C") && day_num(repr(c.at("expiry"))) - today_dn <= 14 && std::fabs(fnum(c.at("strike")) / p - 1) <= 0.10)
                ntms.push_back(c.at("volume"));
        ntm = py_sum_json(ntms);
    }
    J o = J::object();
    o["call_volume"] = cv;
    o["put_volume"] = pv;
    o["call_put_ratio"] = truthy(pv) ? J(reg::py_round(fnum(cv) / fnum(pv), 2)) : J();
    J soi = py_sum_json(ois);
    o["volume_oi"] = (!ois.empty() && fnum(soi) > 0) ? J(reg::py_round((fnum(cv) + fnum(pv)) / fnum(soi), 3)) : J();
    o["ntm_short_calls"] = ntm;
    o["contracts"] = (long)contracts.size();
    return o;
}

struct YahooGate { std::mutex mu; double until = 0; int running = 0; };
inline YahooGate &yahoo_gate() { static YahooGate g; return g; }

// options._bounded: fn() with a time limit on a thread of its own (TimeoutError after `timeout` s, then Yahoo is
// skipped 300 s); at most 2 such calls at once (a timed-out one keeps its place until it ends: the yfinance child
// it runs is killed by its own limit)
inline J bounded(std::function<J()> fn, double timeout) {
    {
        std::lock_guard<std::mutex> g(yahoo_gate().mu);
        if(mono() < yahoo_gate().until) throw PyErr("TimeoutError", "yahoo paused after a timeout");
        if(yahoo_gate().running >= 2) throw PyErr("TimeoutError", "yahoo busy");
        yahoo_gate().running += 1;
    }
    struct Box { std::mutex mu; std::condition_variable cv; bool done = false, ok = false; J value; std::string type, msg; };
    auto box = std::make_shared<Box>();
    std::thread([box, fn]() {
        J v;
        bool ok = true;
        std::string type, msg;
        try { v = fn(); }
        catch(const PyErr &e) { ok = false; type = e.type; msg = e.what(); }
        catch(const std::exception &e) { ok = false; type = "Exception"; msg = e.what(); }
        { std::lock_guard<std::mutex> g(yahoo_gate().mu); yahoo_gate().running -= 1; }
        { std::lock_guard<std::mutex> g(box->mu); box->value = std::move(v); box->ok = ok; box->type = type; box->msg = msg; box->done = true; }
        box->cv.notify_all();
    }).detach();
    std::unique_lock<std::mutex> g(box->mu);
    if(!box->cv.wait_for(g, std::chrono::duration<double>(timeout), [&] { return box->done; })) {
        std::lock_guard<std::mutex> gg(yahoo_gate().mu);
        yahoo_gate().until = mono() + 300;
        throw PyErr("TimeoutError", "yahoo took over " + fmt("%g", timeout) + " s");
    }
    if(!box->ok) throw PyErr(box->type, box->msg);
    return box->value;
}

// options.activity
inline J options_activity(const CheckIO &io, const std::string &symbol, const J &price, Tus now, const J &previous) {
    long long secs_ = now >= 0 ? now / 1000000 : -((-now + 999999) / 1000000);
    long long today = secs_ >= 0 ? secs_ / 86400 : -((-secs_ + 86399) / 86400);    // now.date() of an aware UTC now
    std::string today_s = day_str(today);
    double t = mono();
    std::string why, source = "none";
    J contracts = J::array();
    bool paused;
    std::string pwhy;
    { std::lock_guard<std::mutex> g(opra_pause().mu); paused = t < opra_pause().until; pwhy = opra_pause().why; }
    if(paused) why = "alpaca paused: " + pwhy;
    else {
        try {
            contracts = io.alpaca_contracts(symbol, today_s);
            if(truthy(contracts)) source = "alpaca_opra";
            else why = "alpaca: no contracts";
        } catch(const OptionsErr &e) {
            why = std::string("alpaca: ") + e.what();
            if(!symbol_only_error(e.what())) {
                std::lock_guard<std::mutex> g(opra_pause().mu);
                opra_pause().until = t + 300;
                opra_pause().why = head(e.what(), 80);
            }
        } catch(const PyErr &e) {
            why = "alpaca: " + e.type;
            std::lock_guard<std::mutex> g(opra_pause().mu);
            opra_pause().until = t + 300;
            opra_pause().why = e.type;
        } catch(const std::exception &e) {
            why = "alpaca: Exception";
            std::lock_guard<std::mutex> g(opra_pause().mu);
            opra_pause().until = t + 300;
            opra_pause().why = "Exception";
        }
    }
    if(!truthy(contracts)) {
        try {
            auto yc = io.yahoo_contracts;
            contracts = bounded([yc, symbol, today_s]() { return yc(symbol, today_s); }, 10);
            source = truthy(contracts) ? "yahoo" : "none";
        } catch(const PyErr &e) { why += "; yahoo: " + e.type; contracts = J::array(); }
        catch(const std::exception &e) { why += "; yahoo: Exception"; contracts = J::array(); }
    }
    J out = truthy(contracts) ? summarize_options(contracts, price, today) : J::object();
    out["source"] = source;
    out["fallback"] = why;
    J prev = get(previous, "call_volume");
    out["jump"] = (!prev.is_null() && !get(out, "call_volume").is_null())
                      ? (out["call_volume"].is_number_integer() && prev.is_number_integer()
                             ? J(out["call_volume"].get<long long>() - prev.get<long long>())
                             : J(fnum(out["call_volume"]) - fnum(prev)))
                      : J();
    return out;
}

// ------------------------------------------------------------------ reader.news_for (the offering lookup)
inline std::string safe_symbol(const std::string &s) {
    std::string u = py_upper(s), o;
    for(unsigned char c : u) o += (std::isupper(c) || std::isdigit(c) || c == '.' || c == '-' || c == '^') && c < 0x80 ? char(c) : '_';
    return o;
}
inline std::vector<J> news_for(const std::string &data, const std::string &symbol, double days) {
    J doc;
    if(!try_load(join(by_symbol_root(data), safe_symbol(symbol) + ".json"), doc)) return {};
    if(!doc.is_object()) throw PyErr("AttributeError", "'list' object has no attribute 'get'");
    J items = get(doc, "items");
    std::string start = iso(now_us() - (Tus)std::llround(days * 86400.0 * 1e6));
    std::vector<J> out;
    for(auto &i : or_list(items)) if(sor(i, "time") >= start) out.push_back(i);
    std::stable_sort(out.begin(), out.end(), [](const J &a, const J &b) { return sor(a, "time") > sor(b, "time"); });
    return out;
}
inline std::string recent_offering(const std::string &data, const std::string &symbol, double days, const std::string &before) {
    for(auto &i : news_for(data, symbol, days)) {
        if(!before.empty() && sor(i, "time") >= before) continue;
        bool off = false;
        for(auto &t : or_list(get(i, "tags"))) if(t == J("Offering")) off = true;
        if(off || get(i, "rating_rule") == J("offering"))
            return head(sget(i, "time", ""), 10) + " " + head(sget(i, "title", ""), 80);
    }
    return "";
}

// ------------------------------------------------------------------ the check
inline J check_defaults() {
    J d = J::object();
    d["quote"] = true; d["quote_timeout_sec"] = 8; d["rsi_hot"] = 85; d["gap_atr_max"] = 3.0; d["low_float"] = 20e6;
    d["high_short"] = 0.15; d["runway_months_min"] = 6; d["micro_cap"] = 50e6; d["volume_surge"] = 2.0;
    d["offering_days"] = 90; d["stale_bars_min"] = 15; d["options"] = true; d["shadow_yahoo"] = true;
    // a reaction watch (hot.h react): promoted to up_lot when, in a window after the news, the stock is up react_move
    // with react_volume times its own volume pace before the news (personal 12/07, BTQ)
    // 12/08 premarket runner study (fix 6): 3 % on 2x (was 5 % on 3x: 0 promotions on 12/08), and a watch on a stock
    // already up react_day_move on the day with react_day_dollars traded this session (movers.h, the 1-minute trigger)
    // is promoted too: news that lands after the move (IMCC 12/08) has no pre-news baseline to measure against
    d["react_move"] = 0.03; d["react_volume"] = 2.0; d["react_day_move"] = 0.10; d["react_day_dollars"] = 50000;
    return d;
}

inline std::string step_down(const std::string &r) {
    if(r == "explode") return "up_lot";
    if(r == "up_lot" || r == "up_little") return "up_little";
    if(r == "down_little" || r == "down_lot") return "down_little";
    if(r == "dumped") return "down_lot";
    throw PyErr("KeyError", "'" + r + "'");
}
inline std::string step_up(const std::string &r) {
    if(r == "up_lot" || r == "explode") return "explode";
    if(r == "up_little") return "up_lot";
    if(r == "down_little") return "down_lot";
    if(r == "down_lot" || r == "dumped") return "dumped";
    throw PyErr("KeyError", "'" + r + "'");
}

inline J lag_sec(const J &bars, Tus now) {
    if(!truthy(bars)) return J();
    OptT t = parse_iso(bars.back().at("t"));
    return t ? J(reg::py_round(secs(now - *t), 1)) : J();
}

class Checker {
 public:
    Checker(std::string data, J settings, Facts &facts, CheckIO io, bool with_options = true)
        : data_(std::move(data)), facts_(facts), io_(std::move(io)), options_(with_options) {
        s = check_defaults();
        if(settings.is_object()) for(auto it = settings.begin(); it != settings.end(); ++it) s[it.key()] = it.value();
    }
    J s;
    std::function<Tus()> clock = now_us;

    J check(const J &entry) {
        double t0 = time_time();
        std::string sym = repr(entry.at("symbol")), rating = repr(entry.at("rating"));
        bool up = is_up(rating);
        J f = fam_fundamentals(data_, sym);
        J fa = facts_.get(sym);
        for(auto it = fa.begin(); it != fa.end(); ++it) if(!it.value().is_null()) f[it.key()] = it.value();
        J q = J::object();
        J bars_ = J::array(), shadow_bars;
        bool has_shadow_bars = false, has_shadow_err = false;
        std::string shadow_err;
        if(truthy(s["quote"])) {
            try {
                BarsResult res = minute_bars(io_, sym, now_us(), fnum(s["quote_timeout_sec"]));
                q = quote_from_bars(res);
                bars_ = res.bars;
                if(truthy(s["shadow_yahoo"]) && res.source == "alpaca_sip") {
                    try {
                        auto yb = io_.yahoo_bars;
                        double qt = fnum(s["quote_timeout_sec"]);
                        shadow_bars = bounded([yb, sym, qt]() { return yb(sym, qt); }, 3.0);
                        has_shadow_bars = true;
                    } catch(const PyErr &e) { has_shadow_err = true; shadow_err = e.type; }
                    catch(const std::exception &) { has_shadow_err = true; shadow_err = "Exception"; }
                }
            } catch(const PyErr &e) {
                q = J::object();
                q["error"] = head(e.type + ": " + e.what(), 120);
            } catch(const std::exception &e) {
                q = J::object();
                q["error"] = head(std::string("Exception: ") + e.what(), 120);
            }
        }
        int points = 0;
        std::vector<std::string> reasons;
        OptT last_bar = truthy(get(q, "time")) ? parse_iso(q["time"]) : std::nullopt;
        Tus now_dt = clock();
        bool stale = last_bar && secs(now_dt - *last_bar) > fnum(s["stale_bars_min"]) * 60;
        std::string provisional_why = !truthy(get(q, "last")) ? "no quote"
                                      : stale ? "no bars of this session (last bar " + repr(get(q, "time")) + ")" : "";
        auto note = [&](int pts, const std::string &text) {
            points += pts;
            reasons.push_back(pts ? (pts > 0 ? "+" : "") + std::to_string(pts) + " " + text : text);
        };
        J price = truthy(get(q, "last")) ? q["last"] : get(f, "price");
        J sma20 = get(f, "sma20_pct"), sma50 = get(f, "sma50_pct");
        if(!sma20.is_null() && !sma50.is_null()) {
            bool tu = fnum(sma20) > 0 && fnum(sma50) > 0, td = fnum(sma20) < 0 && fnum(sma50) < 0;
            if(up && td) note(0, "trend: under the 20 and 50 day averages");
            else if(!up && tu) note(0, "trend: over the 20 and 50 day averages");
            else note(0, std::string("trend ") + (tu ? "up" : td ? "down" : "mixed"));
        }
        J rsi = get(f, "rsi");
        if(up && !rsi.is_null() && fnum(rsi) > fnum(s["rsi_hot"])) note(-1, "RSI " + fmt("%.0f", fnum(rsi)) + ": already run");
        if(truthy(get(q, "vwap")) && truthy(get(q, "last")) && !stale) {
            bool over = fnum(q["last"]) >= fnum(q["vwap"]);
            std::string vw = fmt("%.2f", fnum(q["vwap"]));
            if(over == up) note(1, std::string("price ") + (over ? "over" : "under") + " VWAP " + vw);
            else note(-1, std::string("price ") + (over ? "over" : "under") + " VWAP " + vw + " against the news");
        }
        std::optional<double> prev;
        J change = get(f, "change");
        if(truthy(price) && !change.is_null() && fnum(change) > -1) prev = fnum(price) / (1 + fnum(change));
        J atr = get(f, "atr");
        if(up && truthy(atr) && prev && *prev != 0 && truthy(price)) {
            double moved = (fnum(price) - *prev) / fnum(atr);
            if(moved > fnum(s["gap_atr_max"])) note(-1, "already up " + fmt("%.1f", moved) + " ATRs today: the move may be done");
        }
        J high52 = get(f, "high52_pct");
        if(up && !high52.is_null() && -0.03 <= fnum(high52) && fnum(high52) <= 0) note(0, pct(-fnum(high52), 1) + " under the 52 week high: resistance");
        J avg = get(f, "avg_volume");
        if(truthy(get(q, "volume")) && truthy(avg) && !stale) {
            double ratio = fnum(q["volume"]) / fnum(avg);
            if(ratio >= fnum(s["volume_surge"])) note(1, "volume " + fmt("%.1f", ratio) + "x the daily average already");
        }
        J vol_after = J::object();
        OptT pub = parse_iso(get(entry, "published"));
        if(truthy(bars_) && pub && !stale) {
            vol_after = volume_after(bars_, *pub);
            if(!vol_after.empty()) {
                std::string bk;
                long best = -1;
                for(auto it = vol_after.begin(); it != vol_after.end(); ++it) { long k = std::stol(it.key()); if(k > best) { best = k; bk = it.key(); } }
                note(0, "volume after the news (" + bk + " min): " + fmt("%.1f", fnum(vol_after[bk]["ratio"])) + "x its own pace before it");
            }
        }
        J shadow;
        if(has_shadow_bars || has_shadow_err) {
            J sb = truthy(shadow_bars) ? shadow_bars : J::array();
            shadow = J::object();
            shadow["source"] = "yahoo";
            shadow["error"] = has_shadow_err ? J(shadow_err) : J();
            shadow["bars"] = (long)sb.size();
            shadow["lag_sec"] = lag_sec(sb, now_dt);
            shadow["volume_after"] = (truthy(sb) && pub) ? volume_after(sb, *pub) : J::object();
        }
        J opts;
        if(truthy(s["options"]) && truthy(s["quote"]) && options_) {
            try {
                J prevc = get(get(entry, "check"), "options");
                opts = options_activity(io_, sym, price, now_dt, prevc);
                if(!get(opts, "call_volume").is_null()) {
                    std::string t = "options (" + repr(opts["source"]) + "): calls " + fmt("%.0f", fnum(opts["call_volume"])) +
                                    " / puts " + fmt("%.0f", fnum(opts["put_volume"])) + ", near calls " + fmt("%.0f", fnum(opts["ntm_short_calls"]));
                    if(!get(opts, "jump").is_null()) t += ", jump " + fmt("%+.0f", fnum(opts["jump"]));
                    note(0, t);
                }
            } catch(const std::exception &e) {
                opts = J::object();
                opts["source"] = "none";
                opts["fallback"] = dynamic_cast<const PyErr *>(&e) ? static_cast<const PyErr &>(e).type : std::string("Exception");
            }
        }
        J flt = get(f, "float_shares");
        if(truthy(flt) && fnum(flt) < fnum(s["low_float"]) && (rating == "explode" || rating == "up_lot"))
            note(1, "low float " + fmt("%.1f", fnum(flt) / 1e6) + "M");
        J shortf = get(f, "short_float");
        if(up && !shortf.is_null() && fnum(shortf) >= fnum(s["high_short"])) note(1, "short float " + pct(fnum(shortf), 0) + ": squeeze fuel");
        J rw = get(f, "runway_months");
        if(up && !rw.is_null() && fnum(rw) < fnum(s["runway_months_min"])) note(-1, "cash runway " + fmt("%.1f", fnum(rw)) + " months: an offering is likely");
        if(up) {
            std::string off = recent_offering(data_, sym, fnum(s["offering_days"]), sor(entry, "published"));
            if(!off.empty()) note(-1, "recent offering / shelf: " + off);
        }
        J cap = get(f, "market_cap");
        if(truthy(cap) && fnum(cap) < fnum(s["micro_cap"])) note(0, "micro cap $" + fmt("%.0f", fnum(cap) / 1e6) + "M: can reverse");
        // the reaction watch: a "little" item the stock reacts to is a catalyst; no reaction yet = provisional (checked
        // again until react_until), the window over with no reaction = confirmed as it was
        bool react = truthy(get(entry, "react")) && rating == "up_little";
        std::string react_why;
        bool react_hit = false;
        J rr = J();
        if(react) {
            rr = (truthy(bars_) && pub && !stale) ? react_read(bars_, *pub) : J::object();
            if(truthy(rr)) {
                double mv = fnum(rr["move"]), ra = fnum(rr["ratio"]);
                std::string txt = "up " + pct(mv, 1) + " on " + fmt("%.1f", ra) + "x volume in the " + fmt("%.0f", fnum(rr["minutes"])) + " min after the news";
                if(mv >= fnum(s["react_move"]) && ra >= fnum(s["react_volume"])) { react_hit = true; note(0, "reaction: " + txt); }
                else note(0, "no reaction yet: " + txt);
            }
            if(!react_hit && fnum(s["react_day_move"]) > 0) {
                auto mv = movers::moving(data_, sym, fnum(s["react_day_move"]), fnum(s["react_day_dollars"]));
                if(mv) {
                    react_hit = true;
                    note(0, "reaction: already moving " + pct(fnum((*mv)["day"]), 0) + " on the day, $" + fmt("%.0f", fnum((*mv)["dollars"]) / 1e3) +
                            "K traded this session (1-min movers)");
                    if(!truthy(rr)) rr = J::object();
                    rr["moving"] = *mv;
                }
            }
            OptT until = parse_iso(get(entry, "react_until"));
            if(!react_hit && provisional_why.empty() && until && now_dt < *until)
                react_why = "waiting for a reaction until " + sor(entry, "react_until");
        }
        std::string after = rating, verdict;
        if(react_hit && points > -2) { after = "up_lot"; verdict = "upgrade"; }
        else if(react_hit) note(0, "reaction not promoted: the check's other reads are against it");
        else if(points <= -2 || (points == -1 && (rating == "explode" || rating == "dumped"))) { after = step_down(rating); verdict = "downgrade"; }
        else if(points >= 3 && (rating == "up_lot" || rating == "down_lot")) { after = step_up(rating); verdict = "upgrade"; }
        else verdict = "confirm";
        if(!up && points <= -2) after = step_down(rating);
        if(!provisional_why.empty()) reasons.push_back("provisional: " + provisional_why + "; checked again when the session has bars");
        if(react && !react_hit && !provisional_why.empty()) {
            // no bars yet: keep waiting only inside the reaction window
            OptT until = parse_iso(get(entry, "react_until"));
            if(!(until && now_dt < *until)) provisional_why.clear();
        }
        if(!react_why.empty()) { provisional_why = react_why; reasons.push_back("provisional: " + react_why); }
        J out = J::object();
        out["verdict"] = verdict;
        out["rating_after"] = after;
        out["points"] = points;
        J rj = J::array();
        for(auto &r : reasons) rj.push_back(r);
        out["reasons"] = rj;
        out["provisional"] = !provisional_why.empty();
        out["provisional_why"] = provisional_why;
        J qq = J::object();
        for(auto it = q.begin(); it != q.end(); ++it)
            if(in(it.key(), {"last", "vwap", "volume", "time", "error", "source", "fallback", "trades"})) qq[it.key()] = it.value();
        out["quote"] = qq;
        out["volume_after"] = vol_after;
        if(react) out["react"] = rr;
        out["lag_sec"] = lag_sec(bars_, now_dt);
        out["shadow"] = shadow;
        out["options"] = opts;
        J fx = J::object();
        for(auto k : {"price", "avg_volume", "float_shares", "short_float", "market_cap", "runway_months", "rsi", "atr"})
            if(!get(f, k).is_null()) fx[k] = f[k];
        out["facts"] = fx;
        out["checked"] = iso(clock());
        out["seconds"] = reg::py_round(time_time() - t0, 2);
        return out;
    }

 private:
    std::string data_;
    Facts &facts_;
    CheckIO io_;
    bool options_;
};

// check.last_real / kept_rating / store / apply / tradeable
inline std::string last_real(const J &entry) {
    J prev = get(entry, "check");
    if(truthy(prev) && !truthy(get(prev, "provisional"))) return sor(prev, "rating_after");
    return sor(entry, "real_rating");
}
inline std::string kept_rating(const J &entry, const J &result) {
    std::string nw = repr(result.at("rating_after"));
    std::string real = last_real(entry);
    if(truthy(get(result, "provisional")) && has_score(real)) {
        if(!has_score(nw)) throw PyErr("KeyError", "'" + nw + "'");
        return std::abs(SCORE(real)) < std::abs(SCORE(nw)) ? real : nw;
    }
    return nw;
}
inline J &store_check(J &entry, const J &result) {
    std::string real = last_real(entry);
    J r = result;
    r["rating_after"] = kept_rating(entry, result);
    if(truthy(get(r, "provisional"))) { if(!real.empty()) entry["real_rating"] = real; }
    else if(entry.contains("real_rating")) entry.erase("real_rating");
    entry["check"] = r;
    entry["rating_after"] = r["rating_after"];
    return entry;
}
inline std::optional<J> apply_check(const std::string &data, const J &key, const J &result) {
    std::string path = join(hot_dir(data), "hot_list.json");
    J doc;
    if(!try_load(path, doc)) return std::nullopt;
    if(!doc.is_object()) throw PyErr("AttributeError", "'list' object has no attribute 'get'");
    if(!truthy(get(doc, "items"))) return std::nullopt;
    J *entry = nullptr;
    for(auto &e : doc["items"]) if(otr::py_eq(get(e, "key"), key)) { entry = &e; break; }
    if(!entry) return std::nullopt;
    std::string newer = sor(get(*entry, "check"), "checked");
    if(!newer.empty() && truthy(get(result, "checked")) && newer > repr(result["checked"])) return *entry;
    store_check(*entry, result);
    write_hot_file(path, doc);
    OptT pub = parse_iso(get(*entry, "published"));
    OptT checked = parse_iso(result.at("checked"));
    J ev = J::object();
    ev["event"] = "checked";
    ev["key"] = key;
    ev["symbol"] = entry->at("symbol");
    ev["rating"] = entry->at("rating");
    ev["verdict"] = result.at("verdict");
    ev["rating_after"] = result.at("rating_after");
    ev["checked"] = result.at("checked");
    ev["check_sec"] = result.at("seconds");
    ev["provisional"] = get(result, "provisional");
    ev["source"] = get(get(result, "quote"), "source");
    ev["lag_sec"] = get(result, "lag_sec");
    ev["volume_after"] = get(result, "volume_after");
    if(truthy(get(result, "shadow"))) {
        J sh = J::object();
        sh["lag_sec"] = get(result["shadow"], "lag_sec");
        sh["volume_after"] = get(result["shadow"], "volume_after");
        ev["shadow"] = sh;
    } else ev["shadow"] = J();
    if(truthy(get(result, "options"))) {
        J op = J::object();
        for(auto k : {"source", "call_volume", "put_volume", "call_put_ratio", "volume_oi", "ntm_short_calls", "jump"}) op[k] = get(result["options"], k);
        ev["options"] = op;
    } else ev["options"] = J();
    ev["checked_sec"] = (pub && checked) ? J(reg::py_round(secs(*checked - *pub), 1)) : J();
    append_line(join(hot_dir(data), "events.jsonl"), dumps(ev));
    return *entry;
}
inline bool tradeable(const J &entry) {
    J c = get(entry, "check");
    return truthy(c) && in(sor(c, "rating_after"), {"explode", "up_lot"});
}

// ------------------------------------------------------------------ the real reads
inline J alpaca_get(const std::string &url, const std::vector<std::pair<std::string, std::string>> &q, double timeout) {
    std::string k = osafetch::secret("APCA_API_KEY_ID"), sc = osafetch::secret("APCA_API_SECRET_KEY");
    if(k.empty() || sc.empty()) throw BarsErr("no Alpaca keys");
    std::string body;
    try {
        body = osafetch::http_get(url + "?" + osafetch::query(q), {"APCA-API-KEY-ID: " + k, "APCA-API-SECRET-KEY: " + sc, "Accept: application/json"},
                                  timeout, {k, sc});
    } catch(const std::exception &e) { throw BarsErr(osafetch::redact(e.what(), {k, sc})); }
    try { return loads(body); } catch(const std::exception &e) { throw BarsErr("JSONDecodeError: " + osafetch::redact(e.what(), {k, sc})); }
}
inline CheckIO real_io() {
    CheckIO io;
    io.alpaca_bars = [](const std::string &sym, Tus start, double timeout) {
        std::vector<std::pair<std::string, std::string>> q = {{"symbols", sym}, {"timeframe", "1Min"}, {"start", iso(start)}, {"limit", "10000"},
                                                              {"feed", "sip"}, {"adjustment", "raw"}, {"sort", "asc"}};
        J out = J::array();
        std::string token;
        for(int page = 0; page < 20; page++) {
            auto qq = q;
            if(!token.empty()) qq.push_back({"page_token", token});
            J doc = alpaca_get("https://data.alpaca.markets/v2/stocks/bars", qq, timeout);
            const J &b = get(get(doc, "bars"), sym);
            if(b.is_array()) for(auto &r : b) out.push_back(r);
            token = sor(doc, "next_page_token");
            if(token.empty()) return out;
        }
        throw BarsErr("more than 20 pages of bars");
    };
    io.yahoo_bars = [](const std::string &sym, double timeout) {
        try { return get(otr::yahoo_child::run({"news_bars", sym, fmt("%g", timeout)}, timeout + 20), "bars"); }
        catch(const otr::yahoo_child::ChildError &e) { throw PyErr(e.type, e.what()); }
    };
    io.alpaca_contracts = [](const std::string &sym, const std::string &today) {
        std::string k = osafetch::secret("APCA_API_KEY_ID"), sc = osafetch::secret("APCA_API_SECRET_KEY");
        if(k.empty() || sc.empty()) throw OptionsErr("no Alpaca keys");
        std::vector<std::pair<std::string, std::string>> q = {{"feed", "opra"}, {"limit", "1000"}, {"expiration_date_lte", day_str(day_num(today) + 30)}};
        J out = J::array();
        std::string token;
        static const std::regex OCC(R"(^([A-Z.]{1,6})(\d\d)(\d\d)(\d\d)([CP])(\d{8})$)");
        for(int i = 0; i < 10; i++) {
            auto qq = q;
            if(!token.empty()) qq.push_back({"page_token", token});
            std::string body;
            try {
                body = osafetch::http_get("https://data.alpaca.markets/v1beta1/options/snapshots/" + osafetch::query({{"", sym}}).substr(1) + "?" + osafetch::query(qq),
                                          {"APCA-API-KEY-ID: " + k, "APCA-API-SECRET-KEY: " + sc}, 8, {k, sc});
            } catch(const std::exception &e) {
                std::string m = e.what();
                std::smatch hm;
                static const std::regex HTTP(R"(HTTP (\d+))");
                if(std::regex_search(m, hm, HTTP)) throw OptionsErr("HTTP " + hm[1].str());
                throw OptionsErr("OSError");
            }
            J doc;
            try { doc = loads(body); } catch(...) { throw OptionsErr("JSONDecodeError"); }
            const J &snaps = get(doc, "snapshots");
            if(snaps.is_object())
                for(auto it = snaps.begin(); it != snaps.end(); ++it) {
                    std::smatch m;
                    std::string occ = it.key();
                    if(!std::regex_match(occ, m, OCC)) continue;
                    std::string exp = ymd(2000 + std::stoi(m[2]), std::stoi(m[3]), std::stoi(m[4]));
                    J bar = get(it.value(), "dailyBar");
                    J c = J::object();
                    c["type"] = m[5].str();
                    c["expiry"] = exp;
                    c["strike"] = double(std::stoll(m[6])) / 1000.0;
                    c["volume"] = truthy(get(bar, "v")) ? fnum(bar["v"]) : 0.0;
                    c["oi"] = J();
                    out.push_back(c);
                }
            token = sor(doc, "next_page_token");
            if(token.empty()) break;
        }
        return out;
    };
    io.yahoo_contracts = [](const std::string &sym, const std::string &today) {
        try { return get(otr::yahoo_child::run({"news_options", sym, today}, 10), "contracts"); }
        catch(const otr::yahoo_child::ChildError &e) { throw PyErr(e.type, e.what()); }
    };
    return io;
}

}  // namespace nh

#endif
