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

// planner.h: day trade rows + strategy -> order intents (Webull stock order requests). Pure functions, no I/O.
//
// The C++ production version of python/osa_sip/osa_sip/broker/planner.py (the Python file stays the development
// version and the reference; tests: python/osa_sip/tests/test_trader_rules_cpp.py).
//
// One difference by design: eligible() takes the ETF guard's answer (etf_policy.trader_exclusion: '' or why the row
// is refused) as an argument, because that check reads the profile table and the name cache from disk. The caller
// (the trader cycle) asks the ETF guard first.

#ifndef OSA_TRADER_PLANNER_H
#define OSA_TRADER_PLANNER_H

#include <openssl/evp.h>

#include <sys/stat.h>

#include <cctype>
#include <cmath>
#include <fstream>
#include <functional>
#include <set>
#include <string>
#include <vector>

#include "strategy.h"

namespace otr {
namespace planner {

using strategy::px;
const size_t MAX_CLIENT_ID = 32;   // Webull client_order_id limit

// One Webull order the trader wants to place, with the bookkeeping the ledger needs
struct OrderIntent {
    std::string ticker;
    std::string leg;          // b1 b2 b3 (buy chunks), x1t x1s x2t x2s (exit target / stop), xrs (capless runner stop), xs, fl (flatten)
    std::string side;         // BUY / SELL
    std::string order_type;   // LIMIT / STOP_LOSS / MARKET
    long long quantity = 0;
    std::string client_order_id;
    Opt limit_price;
    Opt stop_price;
    std::string combo_type = "NORMAL";   // NORMAL, or OCO for an exit target + stop pair
    std::string combo_id;                // client_combo_order_id of an OCO pair
    std::string purpose = "entry";       // entry / exit / flatten
    std::string session = "CORE";        // support_trading_session: CORE or ALL

    // dataclasses.asdict: the fields in declaration order
    J record() const {
        J r = J::object();
        r["ticker"] = ticker;
        r["leg"] = leg;
        r["side"] = side;
        r["order_type"] = order_type;
        r["quantity"] = quantity;
        r["client_order_id"] = client_order_id;
        r["limit_price"] = opt_json(limit_price);
        r["stop_price"] = opt_json(stop_price);
        r["combo_type"] = combo_type;
        r["combo_id"] = combo_id;
        r["purpose"] = purpose;
        r["session"] = session;
        return r;
    }
    static OrderIntent from_record(const J &r) {
        OrderIntent o;
        o.ticker = get(r, "ticker").is_string() ? get(r, "ticker").get<std::string>() : "";
        o.leg = get(r, "leg").is_string() ? get(r, "leg").get<std::string>() : "";
        o.side = get(r, "side").is_string() ? get(r, "side").get<std::string>() : "";
        o.order_type = get(r, "order_type").is_string() ? get(r, "order_type").get<std::string>() : "";
        Opt q = num(get(r, "quantity"));
        o.quantity = q ? (long long)*q : 0;
        o.client_order_id = get(r, "client_order_id").is_string() ? get(r, "client_order_id").get<std::string>() : "";
        o.limit_price = num(get(r, "limit_price"));
        o.stop_price = num(get(r, "stop_price"));
        if(get(r, "combo_type").is_string()) o.combo_type = get(r, "combo_type").get<std::string>();
        if(get(r, "combo_id").is_string()) o.combo_id = get(r, "combo_id").get<std::string>();
        if(get(r, "purpose").is_string()) o.purpose = get(r, "purpose").get<std::string>();
        if(get(r, "session").is_string()) o.session = get(r, "session").get<std::string>();
        return o;
    }
};

// An order price as the broker takes it: 2 decimals, 4 under $1
inline std::string price_text(double price) { return fmt(price < 1 ? "%.4f" : "%.2f", price); }

// The new_orders[] item of a Webull place / preview request
inline J to_webull(const OrderIntent &o) {
    J order = J::object();
    order["client_order_id"] = o.client_order_id;
    order["combo_type"] = o.combo_type;
    order["symbol"] = o.ticker;
    order["instrument_type"] = "EQUITY";
    order["market"] = "US";
    order["order_type"] = o.order_type;
    order["side"] = o.side;
    order["quantity"] = std::to_string(o.quantity);
    order["entrust_type"] = "QTY";
    order["time_in_force"] = "DAY";
    order["support_trading_session"] = o.session;
    if(o.limit_price) order["limit_price"] = price_text(*o.limit_price);
    if(o.stop_price) order["stop_price"] = price_text(*o.stop_price);
    return order;
}

inline std::string sha1_hex(const std::string &s) {
    unsigned char md[EVP_MAX_MD_SIZE];
    unsigned int n = 0;
    EVP_Digest(s.data(), s.size(), md, &n, EVP_sha1(), nullptr);
    static const char *hex = "0123456789abcdef";
    std::string out;
    for(unsigned i = 0; i < n; ++i) { out += hex[md[i] >> 4]; out += hex[md[i] & 15]; }
    return out;
}

// day: 'YYYY-MM-DD' -> 'yymmdd'
inline std::string yymmdd(const std::string &day) {
    if(day.size() < 10) throw RuleError("day is not YYYY-MM-DD: " + day);
    return day.substr(2, 2) + day.substr(5, 2) + day.substr(8, 2);
}

// 'osa' + yymmdd + ticker + leg: the same order always gets the same id, so a re-run can't duplicate it
inline std::string client_order_id(const std::string &day, const std::string &ticker, const std::string &leg) {
    std::string clean;
    for(char c : upper(ticker))
        if((c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9')) clean += c;
    std::string cid = "osa" + yymmdd(day) + clean + leg;
    if(cid.size() > MAX_CLIENT_ID) cid = ("osa" + yymmdd(day) + sha1_hex(cid)).substr(0, MAX_CLIENT_ID);
    return cid;
}

using strategy::text_or_empty;
inline const J &null_obj() {
    static const J o = J::object();
    return o;
}

// A news hot pick (python/osa_news): explode / up_lot news after the instant check
inline bool news_pick(const J &row) {
    std::string r = strip(text_or_empty(get(row, "News_Hot_Rating")));
    return r == "explode" || r == "up_lot";
}

// A hot pick of the list (osa_sip/picks.py): the row's Pick_Source
inline bool hot_pick(const J &row) {
    const J &v = get(row, "Pick_Source");
    if(!v.is_string()) return false;
    std::string s = strip(v.get<std::string>());
    return !(s.empty() || s == "nan");
}

// A hot pick's size factor: its Pick_Size_Factor, at least 0.1, never above pick_size_factor_max; 1 otherwise
inline double pick_size_factor(const J &row, const J &settings) {
    if(!hot_pick(row)) return 1.0;
    Opt f = num(get(row, "Pick_Size_Factor"));
    if(!f || *f <= 0) return 1.0;
    J capv = attr_or(settings, "pick_size_factor_max", J(1.0));
    double cap = py_truthy(capv) ? fnum(capv, "pick_size_factor_max") : 1.0;
    cap = py_max(0.1, cap);
    return py_max(0.1, py_min(*f, cap));
}

// The core's max price exemptions (personal 11/25: "no day trades over 15 dollars except for what is in my Today watch
// list"): the tickers of <core data root>/etc/max_price_exempt.txt, one a line (# comments), re-read when the file
// changes. No file (production, every other core): no exemption, the max_price cap as before.
inline const std::set<std::string> &max_price_exempt() {
    static std::set<std::string> names;
    static std::string sig;
    const char *d = std::getenv("OSAdata");
    std::string path = std::string(d ? d : "") + "/etc/max_price_exempt.txt";
    struct stat st;
    std::string now = ::stat(path.c_str(), &st) == 0 ? std::to_string((long long)st.st_mtime) + ":" + std::to_string((long long)st.st_size) : "";
    if(now != sig) {
        sig = now;
        names.clear();
        std::ifstream f(path);
        std::string line;
        while(std::getline(f, line)) {
            std::string t = upper(strip(line.substr(0, line.find('#'))));
            if(!t.empty()) names.insert(t);
        }
    }
    return names;
}

// '' when the pick may be traded, else the reason it is skipped. etf_why: the ETF guard's answer for this row.
inline std::string eligible(const J &row, const J &settings, const std::string &etf_why) {
    std::string ticker = row.is_object() && row.contains("Ticker") ? upper(py_str(row["Ticker"])) : std::string();
    Opt sc = num(get(row, "Day_Trade_Score"));
    double score = sc && *sc != 0.0 ? *sc : 0.0;
    Opt price = num(get(row, "Reference_Price"));
    if(!price || *price == 0.0) price = num(get(row, "Close"));
    const J &deny = attr(settings, "symbol_denylist");
    if(deny.is_array())
        for(const auto &d : deny)
            if(d.is_string() && d.get<std::string>() == ticker) return "on the deny list";
    if(!etf_why.empty()) return etf_why;
    bool news = news_pick(row);
    if(py_truthy(attr_or(settings, "news_only", J(false))) && !news) return "news_only: no explode / up_lot news";
    bool session = eq(row, "Session_Phase", "pre") || eq(row, "Session_Phase", "post");
    J floor = session ? attr(settings, "ext_min_session_score") : attr(settings, "min_day_trade_score");
    J nms = attr_or(settings, "news_min_score", J(0));
    if(news && fnum(nms, "news_min_score") > 0) floor = jmin(floor, nms);
    if(hot_pick(row)) floor = jmin(floor, attr_or(settings, "pick_min_score", J(0.0)));
    if(score < fnum(floor, "floor"))
        return std::string(session ? "session" : "day trade") + " score " + fmt_0f(score) + " under " +
               fmt_0f(fnum(floor, "floor"));
    J low = attr(settings, "min_price");
    const J &rg = get(row, "Runner_Gain_Pct");
    bool runner = row.is_object() && row.contains("Runner_Gain_Pct") && !rg.is_null() &&
                  !(rg.is_string() && rg.get<std::string>().empty());
    if(news || runner) low = jmin(low, attr_or(settings, "news_min_price", low));
    const J &maxp = attr(settings, "max_price");
    if(!price || !(fnum(low, "min_price") <= *price && (*price <= fnum(maxp, "max_price") || max_price_exempt().count(ticker))))
        return "price " + opt_str(price) + " outside " + py_str(low) + "-" + py_str(maxp);
    J fu = attr_or(settings, "sub1_min_dollar_volume", J(0.0));
    double floor_usd = py_truthy(fu) ? fnum(fu, "sub1_min_dollar_volume") : 0.0;
    if(floor_usd > 0 && *price < 1) {
        Opt vol = num(get(row, "Session_Volume"));
        if(!vol) vol = num(get(row, "Volume"));
        if(vol && *vol * *price < floor_usd)
            return "under $1: session $ volume " + fmt_commas_0f(*vol * *price) + " under " + fmt_commas_0f(floor_usd);
    }
    if(eq(row, "Direction", "Bearish")) return "daily direction is bearish";
    if(strategy::buy_levels(row, strategy::FULL).empty()) return "no buy / stop levels";
    J missed = attr_or(settings, "missed_entry", J("refuse"));
    if(eq(row, "Entry_State", "Below stop") ||
       (eq(row, "Entry_State", "Missed") && !(missed.is_string() && missed.get<std::string>() == "half")))
        return "entry state " + py_str(get(row, "Entry_State"));
    return "";
}

// The most shares one entry may take at an average buy price `avg`: max_shares and price_qty_tiers; -1 = no share limit
inline long long share_limit(double avg, const J &settings) {
    J capv = attr_or(settings, "max_shares", J(0));
    long long cap = py_truthy(capv) ? (long long)fnum(capv, "max_shares") : 0;
    long long shares = cap > 0 ? cap : -1;
    // price_qty_tiers (personal 11/27: "10, 50, 100, 500 quantity limits based on the stock price"): "PRICE:QTY,..." the
    // most shares at a buy price at or over PRICE (the highest PRICE that applies wins); empty: off
    J tv = attr_or(settings, "price_qty_tiers", J(""));
    if(tv.is_string() && !tv.get<std::string>().empty()) {
        std::string spec = tv.get<std::string>();
        double best_p = -1;
        long long best_q = -1;
        for(size_t a = 0, b; a <= spec.size(); a = b + 1) {
            b = spec.find(',', a);
            if(b == std::string::npos) b = spec.size();
            std::string part = spec.substr(a, b - a);
            size_t c = part.find(':');
            if(c == std::string::npos) continue;
            try {
                double p = std::stod(part.substr(0, c));
                long long q = std::stoll(part.substr(c + 1));
                if(avg >= p && p > best_p) { best_p = p; best_q = q; }
            } catch(const std::exception &) {}
        }
        if(best_q >= 0) shares = shares < 0 ? best_q : std::min(shares, best_q);
    }
    return shares;
}

// Whole shares for the full planned position: risk to the stop and position cost both capped
// gap_pct (an extended-hours buy: ext_gap_risk_pct, SIP review 12/07): the risk per share is the stop distance plus
// that % of the price (no broker stop outside 9:30-16:00; the watched stop sells into a thin book)
inline long long position_size(const std::vector<double> &levels, const Opt &stop, const J &settings, double gap_pct = 0.0) {
    if(levels.empty() || !stop) return 0;
    double avg = py_sum(levels) / double(levels.size());
    if(avg <= *stop || avg <= 0) return 0;
    double risk = fnum(attr(settings, "max_risk_per_trade"), "max_risk_per_trade");
    double cost = fnum(attr(settings, "max_position_dollars"), "max_position_dollars");
    double gap = avg * std::max(0.0, gap_pct) / 100;
    double m = py_min(risk / (avg - *stop + gap), cost / avg);
    long long shares = std::max(0LL, (long long)std::floor(m));
    long long lim = share_limit(avg, settings);
    if(lim >= 0) shares = std::min(shares, lim);
    return shares;
}

// The similar-setups gate's boost (similar_setups 'gate', a win rate at or over similar_boost_win_rate; personal 12/10
// release gate decision 3): every leg times up to `factor` (whole shares, rounded down), capped by the same per-entry
// limits the unboosted size had: the entry's own `settings` (the trader's ss2, after the extended hours, goal,
// toxicity, human, pick, news and runner cuts) max_position_dollars, max_risk_per_trade to the `stop` (plus gap_pct of
// the price, as position_size) and max_shares / price_qty_tiers. `fits` re-runs the entry's cash and position checks
// (the trader's risk::check_entry_scoped / AI limits / liquidity: true = it may be placed) on the boosted size. A
// boost that does not fit shrinks to the biggest factor that does; none (no share over the unboosted size): the
// unboosted intents, which already passed every check. Pure but for `fits`.
inline std::vector<OrderIntent> boost_intents(const std::vector<OrderIntent> &intents, double factor, const J &settings,
                                              const Opt &stop, double gap_pct,
                                              const std::function<bool(const std::vector<OrderIntent> &)> &fits) {
    long long base_q = 0;
    double cost = 0, lsum = 0;
    for(const auto &i : intents) {
        base_q += i.quantity;
        double p = i.limit_price ? *i.limit_price : 0.0;
        cost += double(i.quantity) * p;
        lsum += p;
    }
    double cap = fnum(attr_or(settings, "max_position_dollars", J(0)), "max_position_dollars");
    if(intents.empty() || base_q <= 0 || cost <= 0 || cap <= 0 || !(factor > 1.0)) return intents;
    double top = std::min(factor, cap / cost);
    if(!(top > 1.0)) return intents;
    double risk_cap = fnum(attr_or(settings, "max_risk_per_trade", J(0)), "max_risk_per_trade");
    long long lim = share_limit(lsum / double(intents.size()), settings);
    auto scaled = [&](double f) {
        std::vector<OrderIntent> out;
        for(auto i : intents) { i.quantity = (long long)std::floor(double(i.quantity) * f); out.push_back(i); }
        return out;
    };
    auto total = [](const std::vector<OrderIntent> &v) { long long q = 0; for(const auto &i : v) q += i.quantity; return q; };
    auto fit = [&](const std::vector<OrderIntent> &v) {
        double c = 0, r = 0;
        for(const auto &i : v) {
            double p = i.limit_price ? *i.limit_price : 0.0;
            c += double(i.quantity) * p;
            if(stop) r += double(i.quantity) * std::max(0.0, p - *stop + p * std::max(0.0, gap_pct) / 100);
        }
        if(c > cap + 0.01) return false;
        if(!stop || r > risk_cap + 0.01) return false;
        if(lim >= 0 && total(v) > lim) return false;
        return !fits || fits(v);
    };
    auto best = scaled(top);
    if(total(best) <= base_q) return intents;
    if(fit(best)) return best;
    // shrink to fit: every check only gets easier with fewer shares, so the biggest factor that fits is a bisection
    double lo = 1.0, hi = top;
    std::vector<OrderIntent> found;
    for(int k = 0; k < 40 && hi - lo > 1e-9; k++) {
        double mid = (lo + hi) / 2;
        auto v = scaled(mid);
        if(total(v) <= base_q) { lo = mid; continue; }      // no share added yet: not a boost, look bigger
        if(fit(v)) { lo = mid; found = v; } else hi = mid;
    }
    return found.empty() ? intents : found;
}

// total shares in `parts` chunks, the remainder on the first chunks
inline std::vector<long long> split(long long total, long long parts) {
    if(parts == 0) throw RuleError("ZeroDivisionError: integer division or modulo by zero");
    // Python divmod: floor division
    long long base = total / parts, extra = total % parts;
    if(extra != 0 && ((extra < 0) != (parts < 0))) { base -= 1; extra += parts; }
    std::vector<long long> out;
    for(long long i = 0; i < parts; ++i) out.push_back(base + (i < extra ? 1 : 0));
    return out;
}

// The trader's last plan check before a long entry: '' when 0 < stop < buy < Target 1 and every entry BUY limit is
// over the stop and under Target 1, else the reason
inline std::string invalid_plan(const J &levels, const std::vector<OrderIntent> &intents = {}) {
    const J &lv = levels.is_object() ? levels : null_obj();
    Opt stop = num(get(lv, "Stop_Exit")), buy = num(get(lv, "Buy_Start")), t1 = num(get(lv, "Sell_Target_1"));
    std::vector<std::string> missing;
    if(!stop) missing.push_back("Stop_Exit");
    if(!buy) missing.push_back("Buy_Start");
    if(!t1) missing.push_back("Sell_Target_1");
    if(!missing.empty()) {
        std::string s = "no ";
        for(size_t i = 0; i < missing.size(); ++i) s += (i ? ", " : "") + missing[i];
        return s;
    }
    if(*stop <= 0) return "stop " + fmt_g(*stop) + " at or under 0";
    if(!(*stop < *buy)) return "stop " + fmt_g(*stop) + " at or above the buy " + fmt_g(*buy);
    if(!(*buy < *t1)) return "Target 1 " + fmt_g(*t1) + " at or under the buy " + fmt_g(*buy);
    for(const auto &i : intents) {
        Opt lim = (i.side == "BUY" && i.purpose == "entry") ? i.limit_price : Opt();
        if(lim && !(*stop < *lim && *lim < *t1))
            return i.leg + " buy " + fmt_g(*lim) + " not between the stop " + fmt_g(*stop) + " and Target 1 " + fmt_g(*t1);
    }
    return "";
}
// The buy chunks of an entry mode, sized for the whole position. Empty when nothing fits.
inline std::vector<OrderIntent> entry_intents(const J &row, const std::string &mode, const J &settings,
                                              const std::string &day, const std::string &session = "CORE") {
    if(!row.is_object() || !row.contains("Ticker")) throw RuleError("KeyError 'Ticker'");
    std::string ticker = upper(py_str(row["Ticker"]));
    std::vector<double> levels = strategy::buy_levels(row, mode);
    Opt stop = num(get(row, "Stop_Exit"));
    double gap_pct = 0.0;
    if(session == "ALL") {
        J g = attr_or(settings, "ext_gap_risk_pct", J(0));
        if(py_truthy(g)) gap_pct = fnum(g, "ext_gap_risk_pct");
    }
    long long total = position_size(levels, stop, settings, gap_pct);
    std::vector<OrderIntent> out;
    // no levels: Python's split(total, 0) raises ZeroDivisionError, and so does this (eligible() refuses such a row
    // first: 'no buy / stop levels')
    std::vector<long long> qty = split(total, (long long)levels.size());
    for(size_t i = 0; i < levels.size(); ++i) {
        if(qty[i] <= 0) continue;
        OrderIntent o;
        o.ticker = ticker;
        o.leg = "b" + std::to_string(i + 1);
        o.side = "BUY";
        o.order_type = "LIMIT";
        o.quantity = qty[i];
        o.client_order_id = client_order_id(day, ticker, o.leg);
        o.limit_price = levels[i];
        o.session = session;
        out.push_back(o);
    }
    return out;
}

struct ExitPair { std::string name; long long qty; double target; };

// (leg, shares, target) of the exits: split = half at Target 1, half at Target 2; partial = first_frac at Target 1
inline std::vector<ExitPair> pairs(long long shares, double t1, const Opt &t2, const std::string &mode, double first_frac) {
    if(mode == strategy::SPLIT && shares >= 2 && t2)
        return {{"x1", shares - shares / 2, t1}, {"x2", shares / 2, *t2}};
    if(mode == "partial" && shares >= 2 && t2) {
        long long q = std::max(1LL, std::min(shares - 1, py_round_int(double(shares) * first_frac)));
        return {{"x1", q, t1}, {"x2", shares - q, *t2}};
    }
    return {{"x1", shares, t1}};
}

// `t2 = target_override or t2`
inline Opt override_or(const Opt &target_override, const Opt &t2) {
    return target_override && *target_override != 0.0 ? target_override : t2;
}

// OCO exit pairs for `shares` held: a LIMIT sell at the target and a STOP_LOSS sell at the stop for the same shares
inline std::vector<OrderIntent> exit_intents(const std::string &ticker, long long shares, const J &row, std::string mode,
                                             const std::string &day, long long version = 1, Opt stop_price = Opt(),
                                             Opt target_override = Opt(), double first_frac = 1.0 / 3.0) {
    Opt t1 = num(get(row, "Sell_Target_1")), t2 = num(get(row, "Sell_Target_2"));
    Opt stop = stop_price ? stop_price : num(get(row, "Stop_Exit"));
    std::vector<OrderIntent> out;
    if(shares <= 0 || !t1 || !stop) return out;
    t2 = override_or(target_override, t2);
    if(t2 && px(*t2) == px(*t1)) mode = strategy::TARGET1;
    std::string v = std::to_string(version);
    for(const auto &p : pairs(shares, *t1, t2, mode, first_frac)) {
        std::string combo = client_order_id(day, ticker, p.name + "v" + v);
        OrderIntent t;
        t.ticker = ticker; t.leg = p.name + "t"; t.side = "SELL"; t.order_type = "LIMIT"; t.quantity = p.qty;
        t.client_order_id = client_order_id(day, ticker, p.name + "v" + v + "t");
        t.limit_price = px(p.target); t.combo_type = "OCO"; t.combo_id = combo; t.purpose = "exit";
        out.push_back(t);
        OrderIntent s;
        s.ticker = ticker; s.leg = p.name + "s"; s.side = "SELL"; s.order_type = "STOP_LOSS"; s.quantity = p.qty;
        s.client_order_id = client_order_id(day, ticker, p.name + "v" + v + "s");
        s.stop_price = px(*stop); s.combo_type = "OCO"; s.combo_id = combo; s.purpose = "exit";
        out.push_back(s);
    }
    return out;
}

// The runner leg with its cap off (explosive::cap_off): its LIMIT target ("<leg>t") is dropped. In the regular session
// its stop ("<leg>s") stays as a plain stop order (leg xrs, not OCO) that the trailing stop moves; outside 9:30-16:00
// it has no order at all (the trader watches the stop there)
inline std::vector<OrderIntent> drop_runner_cap(const std::vector<OrderIntent> &in, const std::string &leg, const std::string &day,
                                                long long version) {
    std::vector<OrderIntent> out;
    for(OrderIntent i : in) {
        if(i.leg == leg + "t") continue;
        if(i.leg == leg + "s") {
            i.leg = "xrs"; i.combo_type = "NORMAL"; i.combo_id.clear();
            i.client_order_id = client_order_id(day, i.ticker, "xrv" + std::to_string(version) + "s");
        }
        out.push_back(i);
    }
    return out;
}

// Pre-market / after-hours exits: LIMIT sells only, session ALL (the trader watches the stop)
inline std::vector<OrderIntent> ext_exit_intents(const std::string &ticker, long long shares, const J &row,
                                                 std::string mode, const std::string &day, long long version = 1,
                                                 Opt target_override = Opt(), double first_frac = 1.0 / 3.0) {
    Opt t1 = num(get(row, "Sell_Target_1")), t2 = num(get(row, "Sell_Target_2"));
    std::vector<OrderIntent> out;
    if(shares <= 0 || !t1) return out;
    t2 = override_or(target_override, t2);
    if(t2 && px(*t2) == px(*t1)) mode = strategy::TARGET1;
    std::string v = std::to_string(version);
    for(const auto &p : pairs(shares, *t1, t2, mode, first_frac)) {
        OrderIntent t;
        t.ticker = ticker; t.leg = p.name + "t"; t.side = "SELL"; t.order_type = "LIMIT"; t.quantity = p.qty;
        t.client_order_id = client_order_id(day, ticker, p.name + "v" + v + "t");
        t.limit_price = px(p.target); t.purpose = "exit"; t.session = "ALL";
        out.push_back(t);
    }
    return out;
}

// The watched stop in extended hours: a LIMIT sell slippage_pct under the last price (marketable)
inline OrderIntent stop_out_intent(const std::string &ticker, long long shares, double last, double slippage_pct,
                                   const std::string &day, long long version = 1) {
    double price = px(last * (1 - slippage_pct / 100));
    OrderIntent o;
    o.ticker = ticker; o.leg = "xs"; o.side = "SELL"; o.order_type = "LIMIT"; o.quantity = shares;
    o.client_order_id = client_order_id(day, ticker, "xsv" + std::to_string(version));
    o.limit_price = py_max(price, 0.0001); o.purpose = "exit"; o.session = "ALL";   // a sub-penny last: not 0.01 (over the market)
    return o;
}

// Sell everything the trader holds in a ticker: MARKET in the regular session; outside it a LIMIT slippage_pct under
// the last price (session ALL), or at `limit` (the price ladder of broker/flatten_price.py)
inline OrderIntent flatten_intent(const std::string &ticker, long long shares, const std::string &day,
                                  long long version = 1, Opt last = Opt(), Opt slippage_pct = Opt(),
                                  Opt limit = Opt()) {
    OrderIntent o;
    o.ticker = ticker; o.leg = "fl"; o.side = "SELL"; o.quantity = shares; o.purpose = "flatten";
    o.client_order_id = client_order_id(day, ticker, "flv" + std::to_string(version));
    if(limit && *limit != 0.0) {
        o.order_type = "LIMIT"; o.limit_price = py_max(px(*limit), 0.0001); o.session = "ALL";
        return o;
    }
    if(last && *last != 0.0 && slippage_pct) {
        o.order_type = "LIMIT"; o.limit_price = py_max(px(*last * (1 - *slippage_pct / 100)), 0.0001); o.session = "ALL";
        return o;
    }
    o.order_type = "MARKET";
    return o;
}

}  // namespace planner
}  // namespace otr

#endif
