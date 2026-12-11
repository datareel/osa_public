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

// macro_gate.h: the SIP trader's macro event rule (TradeSettings macro_*; docs/automation/osa_macro.md;
// cpp/osa_macro/macro.h for the calendar and the readings).
//
// The C++ production version of osa_public python/osa_sip/osa_sip/broker/macro_gate.py and of the trader's macro
// methods (_macro_log, _macro_entry, _macro_pass, _macro_exit in broker/trader.py); the Python stays the development
// version and the reference (parity: automate/tests/run_osa_macro_tests.sh, cpp/bin/osa_macro_parity).
//
// Around each scheduled release (CPI 08:30, FOMC 14:00 + press 14:30, optional PPI / jobs / PCE):
//   entry       block inside the blackout window (macro_no_entry_before_min before the group's first release to
//               macro_no_entry_after_min after its last; FOMC: macro_fomc_no_entry_after_min after the press
//               conference), +macro_step_extend_min on a +-2 reading, ended early (macro_lift_after_min after the
//               release) on a step in macro_step_lift; skip a long in a rate-sensitive name on a hot / hawkish
//               reading (macro_rate_sensitive); size x macro_size_factor after the window (macro_size_scope) and x the
//               reading's macro_step_size factor for the rest of the day; the smallest factor wins
//   cancel_due  working (unfilled) buys are cancelled inside the blackout (macro_cancel_working_buys)
//   exit        macro_stop_mode for a held long from macro_stop_lead_min before the release to the window's end:
//               tighten (the stop to cost + pad when the price is over it, else halfway up) or flatten_before
// It only blocks, cancels, shrinks or raises a stop. Any error (a missing or bad calendar) = no effect. macro_mode off
// (the default): nothing here runs. shadow: the records go to trading/<api>/<mode>/macro_shadow/<day>.jsonl and
// nothing changes; on: the same records are ledger lines and the trader acts.

#ifndef OSA_TRADER_MACRO_GATE_H
#define OSA_TRADER_MACRO_GATE_H

#include <filesystem>
#include <functional>
#include <set>

#include "../osa_macro/macro.h"
#include "ledger.h"
#include "planner.h"
#include "trader_py.h"

namespace otr {
namespace macro_gate {

namespace mc = osa_macro;
namespace fs = std::filesystem;

inline const char *BLOCK = "block", *SKIP = "skip", *SIZE = "size", *NONE = "none";

inline std::vector<std::string> names_of(const J &v) {        // _names: a set of lower-cased names (sorted here)
    std::set<std::string> out;
    std::string s = py_truthy(v) ? py_str(v) : "";
    for(auto &x : mc::split(s, ',')) if(!strip(x).empty()) out.insert(lower(strip(x)));
    return std::vector<std::string>(out.begin(), out.end());
}

// step_sizes('very_hot:0.5,very_hawkish:0.5') -> {(family, step): factor}; throws mc::ValueError with Python's text
inline std::map<std::pair<std::string, int>, double> step_sizes(const J &text) {
    std::map<std::pair<std::string, int>, double> out;
    std::string s = py_truthy(text) ? py_str(text) : "";
    for(auto &item : mc::split(s, ',')) {
        if(strip(item).empty()) continue;
        size_t c = item.find(':');
        std::string name = c == std::string::npos ? item : item.substr(0, c), f = c == std::string::npos ? "" : item.substr(c + 1);
        std::string n = lower(strip(name));
        std::string fam;
        int step = 0;
        for(auto &fm : mc::NAMES()) {
            for(auto &kv : fm.second) if(kv.second == n) { fam = fm.first; step = kv.first; break; }
            if(!fam.empty()) break;
        }
        if(fam.empty()) throw mc::ValueError(py_repr_str(strip(name)) + " is not a step name");
        double factor;
        if(!reg::py_float_str(f, factor)) throw mc::ValueError("could not convert string to float: " + py_repr_str(f));
        if(!(0 < factor && factor <= 1)) throw mc::ValueError(strip(item) + ": the factor must be over 0 and at most 1");
        out[{fam, step}] = factor;
    }
    return out;
}

// validate: '' when the macro settings are usable, else the problem (where = "<path>: ")
inline std::string validate(const J &s, const std::string &where = "") {
    auto in = [&](const char *k, std::initializer_list<const char *> v) {
        const J &x = attr(s, k);
        if(!x.is_string()) return false;
        for(auto c : v) if(x.get<std::string>() == c) return true;
        return false;
    };
    if(!in("macro_mode", {"off", "shadow", "on"})) return where + "macro_mode must be off, shadow or on";
    if(!in("macro_rate_sensitive", {"off", "shadow", "on"})) return where + "macro_rate_sensitive must be off, shadow or on";
    if(!in("macro_stop_mode", {"hold", "tighten", "flatten_before"})) return where + "macro_stop_mode must be hold, tighten or flatten_before";
    if(!in("macro_size_scope", {"session", "day"})) return where + "macro_size_scope must be session or day";
    for(const char *k : {"macro_no_entry_before_min", "macro_no_entry_after_min", "macro_fomc_no_entry_after_min", "macro_stop_lead_min",
                         "macro_step_extend_min", "macro_lift_after_min"}) {
        const J &v = attr(s, k);
        if(!v.is_number() || !(0 <= v.get<double>() && v.get<double>() <= 240)) return where + k + " must be minutes from 0 to 240";
    }
    const J &f = attr(s, "macro_size_factor");
    if(!f.is_number() || !(0 < f.get<double>() && f.get<double>() <= 1))
        return where + "macro_size_factor must be over 0 and at most 1 (it never sizes up)";
    const J &cap = attr(s, "macro_rate_sensitive_max_cap");
    if(!(cap.is_number() || cap.is_boolean()) || fnum(cap, "cap") < 0) return where + "macro_rate_sensitive_max_cap must be dollars, 0 or more";
    try { step_sizes(attr(s, "macro_step_size")); } catch(const mc::ValueError &e) { return where + "macro_step_size: " + e.what(); }
    std::vector<std::string> bad;
    for(auto &n : names_of(attr(s, "macro_step_lift"))) {
        std::string d = n;
        while(!d.empty() && (d[0] == '+' || d[0] == '-')) d.erase(0, 1);
        bool digits = !d.empty() && std::all_of(d.begin(), d.end(), [](char c) { return c >= '0' && c <= '9'; });
        if(!mc::step_from_name(n) || digits) bad.push_back(n);
    }
    // Python joins a set here (its order is hash-seeded); one bad name is the same text, several are sorted
    if(!bad.empty()) return where + "macro_step_lift takes step names (in_line, neutral, cool, ...), not " + mc::join(bad, ", ");
    return "";
}

struct Decision {
    std::string action = NONE, reason;
    double factor = 1.0;
    std::string group, window, reading;
    J record(const std::string &ticker = "", const std::string &mode = "on") const {
        J out = J{{"ticker", ticker}, {"action", action}, {"mode", mode}, {"reason", reason}, {"group", group}, {"window", window}};
        if(action == SIZE) out["size_factor"] = factor;
        if(!reading.empty()) out["reading"] = reading;
        if(mode != "on") out["effect"] = "none (shadow)";
        return out;
    }
};

inline std::string session_of(const mc::When &t) {
    int m = t.minute_of_day();
    return m < 570 ? "pre" : m < 960 ? "regular" : "post";
}

// rate_sensitive: a small cap (Market_Cap under macro_rate_sensitive_max_cap) or a listed ticker
inline bool rate_sensitive(const J &row, const std::string &ticker, const J &s) {
    std::string t = upper(!ticker.empty() ? ticker : (py_truthy(get(row, "Ticker")) ? py_str(get(row, "Ticker")) : ""));
    J names = attr_or(s, "macro_rate_sensitive_tickers", J::array());
    std::vector<std::string> list;
    if(!py_truthy(names)) {}
    else if(names.is_string()) list = mc::split(names.get<std::string>(), ',');
    else if(names.is_array()) for(auto &x : names) list.push_back(py_str(x));
    std::set<std::string> set;
    for(auto &x : list) if(!strip(x).empty()) set.insert(upper(strip(x)));
    if(!t.empty() && set.count(t)) return true;
    const J &c = get(row, "Market_Cap");
    double cap;
    if(c.is_null()) return false;
    if(c.is_string()) { if(!reg::py_float_str(c.get<std::string>(), cap)) return false; }
    else if(c.is_number() || c.is_boolean()) cap = fnum(c, "cap");
    else return false;
    return cap == cap && 0 < cap && cap < fnum(attr(s, "macro_rate_sensitive_max_cap"), "cap");
}

inline std::string shadow_path(const std::string &mode_dir, const std::string &day) {
    return (fs::path(mode_dir) / "macro_shadow" / (day + ".jsonl")).string();
}

inline std::string hm(const mc::When &w) { return w.hhmm(); }

// MacroDay: one day's events, windows and readings for a trader run (read once; any error = no events)
struct MacroDay {
    J s;
    long day = 0;
    std::string error;
    std::vector<mc::Window> windows;
    std::map<std::string, mc::Reading> readings;

    MacroDay(const J &settings, const std::string &day_iso, const J *cal_in = nullptr, const J *readings_in = nullptr) : s(settings) {
        try {
            day = mc::day_num(day_iso);
            J cal = cal_in ? *cal_in : mc::load_calendar();
            J rd = readings_in ? *readings_in : mc::load_readings();
            windows = mc::windows(day, attr(s, "macro_events_on"), fnum(attr(s, "macro_no_entry_before_min"), "b"),
                                  fnum(attr(s, "macro_no_entry_after_min"), "a"), {{"FOMC", fnum(attr(s, "macro_fomc_no_entry_after_min"), "f")}}, cal);
            for(auto &w : windows) readings[w.group] = mc::reading(day, w.group, rd, cal);
            adjust();
        } catch(const std::exception &e) {
            error = (std::string("Exception: ") + e.what()).substr(0, 200);
            windows.clear();
        }
    }
    void adjust() {
        auto lift = names_of(attr(s, "macro_step_lift"));
        double ext = fnum(attr(s, "macro_step_extend_min"), "e"), after = fnum(attr(s, "macro_lift_after_min"), "l");
        for(auto &w : windows) {
            auto it = readings.find(w.group);
            if(it == readings.end() || !it->second.step) continue;
            const mc::Reading &r = it->second;
            if(std::abs(*r.step) == 2 && ext > 0) w.end = w.end.plus_min(ext);
            else if(std::find(lift.begin(), lift.end(), r.name()) != lift.end()) {
                mc::When e = w.last.plus_min(after);
                if(e < w.end) w.end = e;
            }
        }
    }
    const mc::Window *active(const mc::When &now) const {
        for(auto &w : windows) if(w.contains(now)) return &w;
        return nullptr;
    }
    std::string reading_text(const std::string &g) const {
        auto it = readings.find(g);
        return it == readings.end() ? "" : it->second.text();
    }
    Decision entry(const mc::When &now, const J *row, const std::string &ticker = "") const {
        Decision d;
        if(const mc::Window *w = active(now)) {
            d.action = BLOCK;
            d.reason = "macro: " + w->tag() + " blackout " + hm(w->start) + "-" + hm(w->end) + " (macro_no_entry_before_min / after_min)";
            d.group = w->group;
            d.window = hm(w->start) + "-" + hm(w->end);
            d.reading = reading_text(w->group);
            return d;
        }
        std::vector<const mc::Window *> done;
        for(auto &w : windows) if(now >= w.end) done.push_back(&w);
        if(done.empty()) return d;
        if(py_str(attr(s, "macro_rate_sensitive")) != "off" && row) {
            for(auto *w : done) {
                auto it = readings.find(w->group);
                if(it != readings.end() && it->second.step && *it->second.step >= 1 && rate_sensitive(*row, ticker, s)) {
                    d.action = SKIP;
                    d.reason = "macro: " + it->second.text() + ": rate-sensitive " + (ticker.empty() ? std::string("name") : ticker) + " (macro_rate_sensitive)";
                    d.group = w->group;
                    d.reading = it->second.text();
                    return d;
                }
            }
        }
        double factor = 1.0, sizef = fnum(attr(s, "macro_size_factor"), "sf");
        std::vector<std::string> why;
        std::string grp;
        auto steps = step_sizes(attr(s, "macro_step_size"));
        bool day_scope = py_str(attr(s, "macro_size_scope")) == "day";
        for(auto *w : done) {
            bool same = day_scope || session_of(now) == session_of(w->first);
            if(same && sizef < factor) {
                factor = sizef;
                grp = w->group;
                why.push_back("after " + w->tag() + " x" + fmt_g(sizef) + " (macro_size_factor)");
            }
            auto it = readings.find(w->group);
            if(it != readings.end() && it->second.step) {
                auto f = steps.find({mc::kind_family(it->second.kind), *it->second.step});
                if(f != steps.end() && f->second < factor) {
                    factor = f->second;
                    grp = w->group;
                    why.push_back(it->second.text() + " x" + fmt_g(f->second) + " (macro_step_size)");
                }
            }
        }
        if(factor < 1) {
            d.action = SIZE;
            d.reason = "macro: " + mc::join(why, "; ");
            d.factor = factor;
            d.group = grp;
            d.reading = reading_text(grp);
        }
        return d;
    }
    const mc::Window *cancel_due(const mc::When &now) const { return py_truthy(attr(s, "macro_cancel_working_buys")) ? active(now) : nullptr; }

    // ('tighten', new stop, why) | ('flatten', none, why) | nothing, for a held long
    struct Exit { std::string kind; Opt level; std::string why; };
    std::optional<Exit> exit(const mc::When &now, double cost, Opt stop, Opt last) const {
        std::string mode = py_str(attr(s, "macro_stop_mode"));
        if(mode == "hold" || !cost || !last) return std::nullopt;
        double lead = fnum(attr(s, "macro_stop_lead_min"), "lead");
        for(auto &w : windows) {
            if(!(w.first.plus_min(-lead) <= now && now < w.end)) continue;
            if(mode == "flatten_before") {
                if(now < w.first) return Exit{"flatten", Opt(), "macro: " + w.tag() + ": sold before the release (macro_stop_mode)"};
                continue;
            }
            J padj = attr_or(s, "resting_breakeven_pad_pct", J(0));
            double pad = py_truthy(padj) ? fnum(padj, "pad") : 0.0;
            double be = py_round(cost * (1 + pad / 100), 4);
            Opt nw;
            if(*last > be) nw = be;
            else if(stop && *last > *stop) nw = py_round(*stop + (*last - *stop) / 2, 4);
            if(nw && (!stop || *nw > *stop + 0.005) && *nw < *last)
                return Exit{"tighten", nw, "macro: " + w.tag() + ": stop tightened to " + fmt("%.4g", *nw) + " (macro_stop_mode)"};
        }
        return std::nullopt;
    }
};

// ---------------------------------------------------------------- the trader's macro methods (trader.py _macro_*)

// What the trader lends the macro methods: its clock, files and the order actions (each a trader method)
struct Host {
    std::function<const J &()> settings;
    std::function<std::string()> now;                    // the cycle's naive US Eastern ISO time (self.now)
    std::string day, mode_dir;
    std::function<bool()> extended;
    ledger::Writer *ledger = nullptr;
    std::function<std::vector<J>()> open_entry_orders;   // ledger.state().open_orders(purpose='entry')
    std::function<void(const std::string &, const J &, const std::string &)> cancel;            // _guard(ticker, _cancel, o, why)
    std::function<bool(const std::string &, double, Opt, Opt)> raise_ok;                          // _raise_ok(t, level, _market_ref(t, last), stop, 'macro')
    std::function<void(const std::string &, const std::vector<J> &, double, const std::string &)> stop_out;
    std::function<void(const std::vector<J> &, double)> follow_stop;                              // the resting stop order follows (regular hours)
    std::function<void(const std::string &)> warn = [](const std::string &m) { std::fprintf(stderr, "WARNING %s\n", m.c_str()); };
};

class Rule {
public:
    Host h;
    explicit Rule(Host host) : h(std::move(host)) {}

    std::string mode() const {
        J m = attr_or(h.settings(), "macro_mode", J("off"));
        return py_truthy(m) ? py_str(m) : "off";
    }
    MacroDay &day() {
        if(!day_) {
            day_.emplace(h.settings(), h.day);
            if(!day_->error.empty()) h.warn("macro calendar not used: " + day_->error);
        }
        return *day_;
    }
    void set_day(MacroDay d) { day_.emplace(std::move(d)); }   // tests: a calendar in hand

    // _macro_log: one line per key; 'on' = the ledger, else the shadow file. False when the key was logged already
    bool log(const std::string &event, const std::string &key, const std::string &log_mode, const J &data) {
        std::string m = log_mode.empty() ? mode() : log_mode;
        try {
            if(m == "on") {
                for(auto it = h.ledger->records.rbegin(); it != h.ledger->records.rend(); ++it)
                    if(eq(*it, "event", event) && get(*it, "macro_key") == J(key)) return false;
                J rec = J{{"macro_key", key}};
                for(auto it = data.begin(); it != data.end(); ++it) rec[it.key()] = it.value();
                h.ledger->append(event, rec);
                return true;
            }
            std::string path = shadow_path(h.mode_dir, h.day);
            if(!seen_) {
                seen_.emplace();
                FILE *f = std::fopen(path.c_str(), "rb");
                if(f) {
                    std::string text;
                    char b[65536];
                    size_t n;
                    while((n = std::fread(b, 1, sizeof b, f)) > 0) text.append(b, n);
                    std::fclose(f);
                    for(auto &line : reg::splitlines(text)) {
                        J r;
                        try { r = pyjson::loads(line); } catch(const std::exception &) { continue; }
                        seen_->insert({dumps_compact(get(r, "event")), dumps_compact(get(r, "macro_key"))});
                    }
                }
            }
            std::pair<std::string, std::string> k{dumps_compact(J(event)), dumps_compact(J(key))};
            if(seen_->count(k)) return false;
            std::error_code ec;
            fs::create_directories(fs::path(path).parent_path(), ec);
            J rec = J{{"time", mc::parse_when(h.now()).iso_seconds()}, {"event", event}, {"macro_key", key}};
            for(auto it = data.begin(); it != data.end(); ++it) rec[it.key()] = it.value();
            std::string line = dumps_compact(rec) + "\n";
            FILE *f = std::fopen(path.c_str(), "ab");
            if(!f) throw std::runtime_error("cannot open " + path);
            bool ok = std::fwrite(line.data(), 1, line.size(), f) == line.size();
            ok = std::fclose(f) == 0 && ok;
            if(!ok) throw std::runtime_error("write failed: " + path);
            seen_->insert(k);
            return true;
        } catch(const LedgerWriteError &) {
            throw;                              // Python's LedgerWriteError is a BaseException: never swallowed
        } catch(const std::exception &e) {
            h.warn("macro " + event + " line not written: " + e.what());
            return false;
        }
    }

    // _macro_entry: (intents, refusal)
    std::pair<std::vector<planner::OrderIntent>, std::string> entry(const std::string &ticker, const J &row, const std::vector<planner::OrderIntent> &intents) {
        std::string m = mode();
        Decision d;
        try { d = day().entry(mc::parse_when(h.now()), &row, ticker); } catch(const std::exception &e) {
            h.warn(ticker + ": macro check failed: " + e.what());
            return {intents, ""};
        }
        if(d.action == NONE) return {intents, ""};
        std::string rs = py_str(attr_or(h.settings(), "macro_rate_sensitive", J("off")));
        std::string eff = d.action != SKIP ? m : (m == "on" && rs == "on" ? "on" : "shadow");
        long long shares = 0;
        for(auto &i : intents) shares += i.quantity;
        if(d.action == SIZE) {
            std::vector<planner::OrderIntent> nw;
            for(auto i : intents) {
                i.quantity = (long long)std::trunc(double(i.quantity) * d.factor);
                if(i.quantity > 0) nw.push_back(i);
            }
            long long after = 0;
            for(auto &i : nw) after += i.quantity;
            J data = d.record(ticker, eff);
            data["shares"] = shares;
            data["new_shares"] = after;
            log("macro_size", ticker + "|" + d.group + "|" + std::to_string(shares), eff, data);
            if(eff != "on" || after > shares) return {intents, ""};
            if(nw.empty()) return {{}, d.reason + ": 0 shares at x" + fmt_g(d.factor)};
            return {nw, ""};
        }
        std::string event = d.action == BLOCK ? "macro_pause" : "macro_skip";
        J data = d.record(ticker, eff);
        data["shares"] = shares;
        log(event, ticker + "|" + d.group + "|" + d.action, eff, data);
        if(eff != "on") return {intents, ""};
        return {intents, d.reason};
    }

    // _macro_pass: the reading line once it is known, and the blackout's cancel of working buys. BrokerError passes
    void pass() {
        std::string m = mode();
        if(m == "off") return;
        try {
            MacroDay &md = day();
            mc::When now = mc::parse_when(h.now());
            for(auto &w : md.windows) {
                auto it = md.readings.find(w.group);
                if(it != md.readings.end() && it->second.step && now >= w.first) {
                    const mc::Reading &r = it->second;
                    J data = J{{"group", w.group}, {"step", *r.step}, {"label", r.label()}, {"basis", r.basis}, {"confidence", r.confidence},
                               {"reading", r.text()}, {"data_step", r.data_step}, {"reaction_step", r.reaction_step}};
                    log("macro_surprise", w.group + "|" + std::to_string(*r.step) + "|" + r.basis, m, data);
                }
            }
            const mc::Window *w = md.cancel_due(now);
            if(!w) return;
            for(const J &o : h.open_entry_orders()) {
                std::string why = "macro: " + w->tag() + " blackout " + hm(w->start) + "-" + hm(w->end) + ": working buy cancelled";
                std::string cid = py_str(o.at("client_order_id"));
                J data = J{{"ticker", o.at("ticker")}, {"client_order_id", o.at("client_order_id")}, {"group", w->group}, {"reason", why}};
                if(m != "on") data["effect"] = "none (shadow)";
                if(log("macro_cancel", cid + "|" + w->group, m, data) && m == "on") h.cancel(py_str(o.at("ticker")), o, why);
            }
        } catch(const LedgerWriteError &) {
            throw;
        } catch(const std::exception &e) {
            if(rethrow_(e)) throw;
            h.warn(std::string("macro pass failed: ") + e.what());
        }
    }

    // _macro_exit: (stop, sold). tighten raises the watched stop (and the resting stop order in the regular session)
    std::pair<Opt, bool> exit(const std::string &ticker, double avg_cost, Opt stop, Opt last, const std::vector<J> &open_exits) {
        std::string m = mode();
        if(m == "off" || py_str(attr_or(h.settings(), "macro_stop_mode", J("hold"))) == "hold") return {stop, false};
        std::optional<MacroDay::Exit> got;
        try { got = day().exit(mc::parse_when(h.now()), avg_cost, stop, last); } catch(const std::exception &e) {
            h.warn(ticker + ": macro exit check failed: " + e.what());
            return {stop, false};
        }
        if(!got) return {stop, false};
        std::string key = ticker + "|" + got->kind + "|" + otr::opt_str(got->level);
        J lastj = otr::opt_json(last), stopj = otr::opt_json(stop);
        if(m != "on") {
            log("macro_stop", key, m, J{{"ticker", ticker}, {"action", got->kind}, {"stop", stopj}, {"new_stop", otr::opt_json(got->level)},
                                        {"last", lastj}, {"reason", got->why}, {"effect", "none (shadow)"}});
            return {stop, false};
        }
        if(got->kind == "flatten") {
            log("macro_stop", key, m, J{{"ticker", ticker}, {"action", got->kind}, {"stop", stopj}, {"last", lastj}, {"reason", got->why}});
            h.ledger->append("plan_exit", J{{"ticker", ticker}, {"last", lastj}, {"avg_cost", py_round(avg_cost, 4)}, {"reason", got->why}});
            h.stop_out(ticker, open_exits, *last, got->why);
            return {stop, true};
        }
        double level = *got->level;
        if(h.raise_ok(ticker, level, last, stop)) {
            log("macro_stop", key, m, J{{"ticker", ticker}, {"action", got->kind}, {"stop", stopj}, {"new_stop", level}, {"last", lastj}, {"reason", got->why}});
            h.ledger->append("stop_level", J{{"ticker", ticker}, {"stop_price", level}, {"note", got->why}});
            if(!h.extended()) h.follow_stop(open_exits, level);
            return {Opt(level), false};
        }
        return {stop, false};
    }

    // the trader sets this: which exceptions pass() lets through (Python: BrokerError; the ledger's write error is
    // an Exception there and is only logged)
    std::function<bool(const std::exception &)> rethrow_ = [](const std::exception &) { return false; };

private:
    std::optional<MacroDay> day_;
    std::optional<std::set<std::pair<std::string, std::string>>> seen_;
};

}  // namespace macro_gate
}  // namespace otr

#endif
