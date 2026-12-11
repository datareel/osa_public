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

// manual_view.h: the manual trade window's read-only commands in C++ (python/osa_sip/osa_sip/broker/cli.py
// manual_status / manual_bars / overnight_view, manual.status_view, quotes.finviz_bars; the Python ones stay the
// development versions and the reference):
//
//   manual-status   the window's numbers (cash, the reserve, positions and who holds them, working orders, averages,
//                   last prices, whether a manual short may go in)
//   manual-bars     one day of candles for the chart trading view (4:00-20:00 ET of the latest day, the prior close)
//   overnight       whether each stock trades in the overnight session and its quote (the SIP overnight list)
//
// All read only: no lock, no order, nothing stored.

#ifndef OSA_TRADER_MANUAL_VIEW_H
#define OSA_TRADER_MANUAL_VIEW_H

#include <cmath>
#include <optional>
#include <string>
#include <vector>

#include "fillcheck.h"
#include "ledger.h"
#include "manual.h"
#include "mtf.h"
#include "risk.h"
#include "short_trader.h"
#include "trader_py.h"

namespace otr {
namespace manual_view {

namespace fs = std::filesystem;

// manual._working_orders: every working order the window draws (the SIP trader's and the manual tickets')
inline J working_orders(const ledger::DayState &st, std::vector<manual::TicketState *> &active) {
    auto row = [](const J &o, const char *by, const std::string &ticket) {
        J q = py_truthy(get(o, "quantity")) ? o.at("quantity") : J(0LL), fq = py_truthy(get(o, "filled_qty")) ? o.at("filled_qty") : J(0LL);
        double qty = fnum(q, "q") - fnum(fq, "f");
        return J{{"ticker", get(o, "ticker")}, {"by", by}, {"ticket", ticket}, {"side", get(o, "side")}, {"order_type", get(o, "order_type")},
                 {"price", get(o, "limit_price")}, {"stop", get(o, "stop_price")}, {"quantity", (long long)std::trunc(qty)}, {"leg", get(o, "leg")}};
    };
    J out = J::array();
    for(const J *o : st.open_orders()) out.push_back(row(*o, "sip", ""));
    for(auto *s : active) for(J *o : s->open_orders()) out.push_back(row(*o, "manual", s->id()));
    return out;
}

// manual._averages: {ticker: [{'by', 'shares' (negative: short), 'average'}]}
inline J averages(const ledger::DayState &st, std::vector<manual::TicketState *> &active) {
    J out = J::object();
    for(auto &p : st.held()) {
        if(!out.contains(p.first)) out[p.first] = J::array();
        out[p.first].push_back(J{{"by", "sip"}, {"shares", p.second->shares()}, {"average", py_round(p.second->avg_cost(), 4)}});
    }
    for(auto *s : active) {
        if(s->held() <= 0) continue;
        const std::string &t = s->ticket.ticker;
        if(s->ticket.side == "SHORT" && py_truthy(s->avg_sell())) {
            if(!out.contains(t)) out[t] = J::array();
            out[t].push_back(J{{"by", "manual"}, {"ticket", s->id()}, {"shares", -s->held()}, {"average", s->avg_sell()}});
        } else if(s->ticket.side == "BUY" && py_truthy(s->avg_buy())) {
            if(!out.contains(t)) out[t] = J::array();
            out[t].push_back(J{{"by", "manual"}, {"ticket", s->id()}, {"shares", s->held()}, {"average", s->avg_buy()}});
        }
    }
    return out;
}

// manual.status_view + cli.manual_status's short line: what the window shows next to the order form
inline J status_view(const std::string &mode, const J &s, const std::string &mode_dir, broker::Broker &b, const std::string &now,
                     kill::KillSwitch *kill, const J &quotes, const osacal::Closes &closes = osacal::builtin()) {
    std::string day = now.substr(0, 10);
    ledger::DayState st = ledger::fold(ledger::Writer::read_records_py((fs::path(mode_dir) / (day + ".jsonl")).string()));
    J cash = b.cash_balances();
    J positions = b.positions();
    manual::Book book = manual::load_book(manual::ManualPaths(mode_dir), [now]() { return now; });
    std::vector<manual::TicketState *> active;
    for(auto &x : book.states) if(x.is("new") || x.is("active")) active.push_back(&x);
    J holding = J::object(), shorts = J::object();
    for(auto *x : active) {
        const std::string &t = x->ticket.ticker;
        if(x->ticket.side == "SHORT") {
            if(x->held()) shorts[t] = (shorts.contains(t) ? shorts[t].get<long long>() : 0LL) + x->held();
        } else if(x->held() && (x->ticket.side == "SELL" || !x->ticket.targets.empty() || py_truthy(x->ticket.stop))) {
            holding[t] = (holding.contains(t) ? holding[t].get<long long>() : 0LL) + x->held();
        }
    }
    J auto_held = J::object();
    for(auto &p : st.held()) auto_held[p.first] = p.second->shares();
    J awb = st.working_buy_cost_j();
    // sum(s.working_buy_cost() for s in active): each ticket's own sum stays the int 0 while all its terms are ints
    std::vector<double> mw;
    bool mw_int = true;
    for(auto *x : active) {
        mw.push_back(x->working_buy_cost());
        for(J *o : x->open_orders("manual_buy")) {
            const J &q = get(*o, "quantity"), &fq = get(*o, "filled_qty"), &lp = get(*o, "limit_price");
            bool q_int = q.is_number_integer() && (!py_truthy(fq) || fq.is_number_integer());
            if(!(q_int && (!py_truthy(lp) || lp.is_number_integer()))) mw_int = false;
        }
    }
    std::string phase = risk::session_of(now, osacal::close_minute(day, closes));
    J sk = J::object();
    for(const char *k : {"max_position_dollars", "goal_min_capital_pct", "goal_base_capital", "ext_stop_slippage_pct", "max_limit_drift_pct"})
        sk[k] = attr(s, k);
    J view = J::object();
    view["mode"] = mode;
    view["time"] = now.substr(0, 19);
    view["session"] = phase.empty() ? "closed" : phase;
    view["kill"] = (kill && kill->tripped()) ? kill->reason() : "";
    view["cash"] = cash;
    view["positions"] = positions;
    view["auto_held"] = auto_held;
    view["tickets_selling"] = holding;
    view["tickets_short"] = shorts;
    view["auto_working_buys"] = awb.is_number_integer() ? awb : J(py_round(awb.get<double>(), 2));
    view["manual_working_buys"] = (mw.empty() || mw_int) ? J((long long)std::llround(mw.empty() ? 0.0 : py_sum(mw))) : J(py_round(py_sum(mw), 2));
    view["reserve_floor"] = manual::reserve_floor(s);
    view["settings"] = sk;
    view["quotes"] = py_truthy(quotes) ? quotes : J::object();
    view["working_orders"] = working_orders(st, active);
    view["averages"] = averages(st, active);
    std::string why = short_trader::short_gate(s, b, mode, mode_dir, day, nullptr, true);
    view["short"] = J{{"allowed", why.empty()}, {"why", why}};
    return view;
}

// ---- quotes.finviz_bars: OHLC bars from the Finviz quote store's ticks (screeners/sip/quotes/<day>.csv) ----

struct FinvizBars { mtf::TB bars; bool extrapolated = false; };

inline FinvizBars finviz_bars(const std::string &data_dir, const std::string &ticker, const std::string &now, int days = 1, int interval_min = 5) {
    FinvizBars out;
    long long d0 = mtf::day_of(entry_discipline::naive_et(now.substr(0, 19)));
    std::map<double, std::pair<double, double>> ticks;              // ET time -> (price, cumulative volume); a duplicate keeps the last
    std::string want = pyjson::py_upper(ticker);
    for(int k = 0; k < days; k++) {
        fs::path f = fs::path(data_dir) / "screeners" / "sip" / "quotes" / (civil_date(d0 - k) + ".csv");
        siprun::Table2 t;
        try { t = fillcheck::read_csv(f.string()); } catch(const std::exception &) { continue; }
        const siprun::Column *ct = nullptr, *ctk = nullptr, *cp = nullptr, *cv = nullptr;
        for(auto &c : t.cols) {
            if(c.name == "Time") ct = &c;
            else if(c.name == "Ticker") ctk = &c;
            else if(c.name == "Price") cp = &c;
            else if(c.name == "Volume") cv = &c;
        }
        if(!ct || !ctk || !cp || !cv) continue;
        auto numv = [](const J &v) { if(v.is_number()) return v.get<double>(); if(v.is_string()) { double x; if(fillcheck::float_text(v.get<std::string>(), x)) return x; } return (double)NAN; };
        for(size_t r = 0; r < t.rows; r++) {
            const J &tk = ctk->cells[r];
            std::string ts = tk.is_string() ? tk.get<std::string>() : (tk.is_number() ? py_str(tk) : "nan");
            if(pyjson::py_upper(ts) != want) continue;
            const J &tv = ct->cells[r];
            if(!tv.is_string()) continue;
            double et = entry_discipline::utc_to_et(htf::utc_secs(tv.get<std::string>()));
            ticks[et] = {numv(cp->cells[r]), numv(cv->cells[r])};
        }
    }
    if(ticks.empty()) return out;
    double rule = interval_min * 60.0;
    struct B { double o = NAN, h = NAN, l = NAN, c = NAN, vol_last = NAN; bool any = false; };
    std::map<double, B> bins;
    for(auto &kv : ticks) {
        double bin = std::floor(kv.first / rule) * rule;
        B &b = bins[bin];
        double p = kv.second.first;
        if(!std::isnan(p)) {
            if(std::isnan(b.o)) b.o = p;
            b.h = std::isnan(b.h) ? p : std::max(b.h, p);
            b.l = std::isnan(b.l) ? p : std::min(b.l, p);
            b.c = p;
        }
        if(!std::isnan(kv.second.second)) b.vol_last = kv.second.second;
        b.any = true;
    }
    std::vector<std::pair<double, B>> kept;
    for(auto &kv : bins) if(!std::isnan(kv.second.c)) kept.push_back(kv);
    if(kept.empty()) return out;
    // Volume: the cumulative volume's last per bin, diffed, clipped at 0, the first 0
    std::vector<double> vol;
    for(size_t i = 0; i < kept.size(); i++) {
        double v = NAN;
        if(i > 0) {
            double a = kept[i].second.vol_last, b = kept[i - 1].second.vol_last;
            v = (std::isnan(a) || std::isnan(b)) ? NAN : a - b;
            if(!std::isnan(v) && v < 0) v = 0;
        }
        vol.push_back(std::isnan(v) ? 0.0 : v);
    }
    if(kept.size() >= 2) {
        double first = kept.front().first, last = kept.back().first;
        size_t full = (size_t)std::llround((last - first) / rule) + 1;
        if(full > kept.size()) {
            out.extrapolated = true;
            size_t j = 0;
            double po = NAN, ph = NAN, pl = NAN, pc = NAN;
            for(size_t i = 0; i < full; i++) {
                double t = first + double(i) * rule;
                if(j < kept.size() && std::fabs(kept[j].first - t) < 0.5) {
                    const B &b = kept[j].second;
                    po = b.o; ph = b.h; pl = b.l; pc = b.c;
                    out.bars.push(t, b.o, b.h, b.l, b.c, vol[j]);
                    j++;
                } else {
                    out.bars.push(t, po, ph, pl, pc, 0.0);
                }
            }
            return out;
        }
    }
    for(size_t i = 0; i < kept.size(); i++) { const B &b = kept[i].second; out.bars.push(kept[i].first, b.o, b.h, b.l, b.c, vol[i]); }
    return out;
}

// ---- cli.manual_bars ----

struct Got { std::optional<mtf::TB> bars; std::string source, error; };

inline J manual_bars(const std::string &ticker, const std::string &interval, const std::string &now, const Got &got) {
    J out = J::object();
    out["ticker"] = ticker;
    out["interval"] = interval;
    out["source"] = "";
    out["time"] = now.substr(0, 19);
    out["day"] = J();
    out["prior_close"] = J();
    out["last"] = J();
    out["bars"] = J::array();
    if(!got.error.empty()) { out["error"] = news_gate::cp_slice("no bars: " + got.error, 0, 300); return out; }
    out["source"] = got.source;
    if(!got.bars || got.bars->size() == 0) { out["error"] = "no bars"; return out; }
    // sorted, a duplicate time keeps the last
    std::map<double, size_t> at;
    for(size_t i = 0; i < got.bars->size(); i++) at[got.bars->t[i]] = i;
    std::vector<size_t> idx;
    for(auto &kv : at) idx.push_back(kv.second);
    const mtf::TB &b = *got.bars;
    long long day = mtf::day_of(b.t[idx.back()]);
    std::vector<size_t> today, before;
    for(size_t i : idx) {
        long long d = mtf::day_of(b.t[i]);
        int m = mtf::minute_of_day(b.t[i]);
        if(d == day && m >= 240 && m < 1200) today.push_back(i);
        if(d < day && m >= 570 && m < 960) before.push_back(i);
    }
    if(!before.empty()) {
        long long ld = mtf::day_of(b.t[before.back()]);
        double pc = NAN;
        for(size_t i : before) if(mtf::day_of(b.t[i]) == ld) pc = b.c[i];
        out["prior_close"] = py_round(pc, 4);
    }
    J rows = J::array();
    for(size_t i : today) {
        double v[5] = {b.o[i], b.h[i], b.l[i], b.c[i], b.v[i]};
        bool bad = false;
        for(int k = 0; k < 4; k++) if(std::isnan(v[k])) bad = true;
        if(bad) continue;
        double t = b.t[i];
        long long sod = (long long)std::llround(t - double(mtf::day_of(t)) * 86400.0);
        long long vol = std::isnan(v[4]) || v[4] == 0 ? 0 : (long long)std::trunc(v[4]);
        rows.push_back(J::array({(long long)std::floor(flatten_price::et_to_utc(t)), py_round(v[0], 4), py_round(v[1], 4), py_round(v[2], 4), py_round(v[3], 4),
                                 vol, sod}));
    }
    out["day"] = civil_date(day);
    out["bars"] = rows;
    out["last"] = rows.empty() ? J() : rows.back()[4];
    return out;
}

// ---- cli.overnight_view: {'supported': {ticker: bool}, 'quotes': {ticker: price}} from the broker ----

inline J overnight_view(broker::Broker &b, const std::string &tickers, const std::function<bool(const std::string &)> &has) {
    std::set<std::string> names;
    std::string cur;
    for(char c : tickers + ",") {
        if(c == ',') { std::string t = pyjson::py_upper(strip(cur)); if(!t.empty()) names.insert(t); cur.clear(); }
        else cur += c;
    }
    J list = J::array();
    for(auto &n : names) list.push_back(n);
    J out = J{{"supported", J::object()}, {"quotes", J::object()}};
    for(auto kv : {std::pair<const char *, const char *>{"supported", "overnight_supported"}, {"quotes", "quotes"}}) {
        if(names.empty() || !has(kv.second)) continue;
        try {
            J r = b.call(kv.second, J{{"symbols", list}});
            J o = J::object();
            if(r.is_object()) for(auto it = r.begin(); it != r.end(); ++it) o[pyjson::py_upper(it.key())] = it.value();
            out[kv.first] = o;
        } catch(const broker::BrokerError &) {
        }
    }
    return out;
}

}  // namespace manual_view
}  // namespace otr

#endif
