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

// human.h: human bias and human error correction, what the owner tells the SIP trader while watching it trade.
//
// The C++ production version of python/osa_sip/osa_sip/broker/human.py and the trader's _load_human (the Python
// files stay the development versions and the reference; tests: python/osa_sip/tests/test_trader_human_cpp.py).
//
//   <mode dir>/human/controls.json      standing controls for one day: pause_entries (all / pre / regular / post +
//                                       reason), tickers {T: block, size_factor 0.1-1, buy_offset_pct -5..+1, reason}
//   <mode dir>/human/commands/<id>.json one-shot commands (cancel_buys, sell_now, cancel_order, reprice_buy,
//                                       raise_stop), done once by id; older than 15 minutes or another day: expired
// Nothing here can buy, raise a size or loosen a limit. A torn controls file keeps the day's last good controls.

#ifndef OSA_TRADER_HUMAN_H
#define OSA_TRADER_HUMAN_H

#include <algorithm>
#include <filesystem>
#include <map>
#include <optional>
#include <set>

#include "entry_discipline.h"
#include "ledger.h"
#include "pyjson.h"
#include "trader_py.h"

namespace otr {
namespace human {

namespace fs = std::filesystem;

inline const std::vector<std::string> &SESSIONS() { static const std::vector<std::string> v{"pre", "regular", "post"}; return v; }
inline const std::vector<std::string> &ACTIONS() {
    static const std::vector<std::string> v{"cancel_buys", "sell_now", "cancel_order", "reprice_buy", "raise_stop"};
    return v;
}
inline const int COMMAND_MAX_AGE_MIN = 15;

inline std::string human_dir(const std::string &mode_dir) { return (fs::path(mode_dir) / "human").string(); }

// Python's type name of a JSON value (for "'list' object has no attribute 'items'")
inline std::string type_name(const J &v) {
    switch(v.type()) {
    case J::value_t::null: return "NoneType";
    case J::value_t::boolean: return "bool";
    case J::value_t::number_integer: case J::value_t::number_unsigned: return "int";
    case J::value_t::number_float: return "float";
    case J::value_t::string: return "str";
    case J::value_t::array: return "list";
    default: return "dict";
    }
}

// float(value) clamped to [lo, hi]; default when it is no number (or NaN)
inline Opt num(const J &value, double lo, double hi, Opt dflt) {
    double v;
    if(value.is_number() || value.is_boolean()) v = reg::to_float(value, "value");
    else if(value.is_string()) { if(!reg::py_float_str(value.get<std::string>(), v)) return dflt; }
    else return dflt;
    if(std::isnan(v)) return dflt;
    double m = lo > v ? lo : v;                 // max(v, lo)
    return hi < m ? hi : m;                     // min(., hi)
}

// str(x).strip() (ASCII and the common Unicode spaces)
inline std::string py_strip(const std::string &s) { return strip(s); }

struct TickerControl {
    bool block = false;
    double size_factor = 1.0;
    double buy_offset_pct = 0.0;
    std::string reason;
    J record() const {
        return J{{"block", block}, {"size_factor", size_factor}, {"buy_offset_pct", buy_offset_pct}, {"reason", reason}};
    }
    static TickerControl from(const J &t) {
        TickerControl c;
        c.block = get(t, "block").is_boolean() && get(t, "block").get<bool>();
        c.size_factor = *num(t.contains("size_factor") ? t.at("size_factor") : J(1), 0.1, 1.0, 1.0);
        c.buy_offset_pct = *num(t.contains("buy_offset_pct") ? t.at("buy_offset_pct") : J(0), -5.0, 1.0, 0.0);
        const J &r = get(t, "reason");
        c.reason = py_truthy(r) ? py_str(r) : "";
        return c;
    }
};

struct HumanControls {
    std::string day;
    std::vector<std::string> pause;             // 'all' / sessions, in insertion order
    std::string pause_reason;
    std::vector<std::pair<std::string, TickerControl>> tickers;   // insertion order
    std::string source = "none";

    bool paused_has(const std::string &k) const { return std::find(pause.begin(), pause.end(), k) != pause.end(); }
    const TickerControl *ticker(const std::string &t) const {
        for(const auto &kv : tickers) if(kv.first == t) return &kv.second;
        return nullptr;
    }
    void set_ticker(const std::string &t, const TickerControl &c) {
        for(auto &kv : tickers) if(kv.first == t) { kv.second = c; return; }
        tickers.push_back({t, c});
    }

    // Controls from a ledger human_controls line (summary())
    static HumanControls from_summary(const J &summary, const std::string &day, const std::string &source) {
        HumanControls c;
        c.day = day;
        c.source = source;
        J s = py_truthy(summary) ? summary : J::object();
        if(!s.is_object()) throw pyjson::PyError("AttributeError", "'" + type_name(s) + "' object has no attribute 'get'");
        const J &pe = get(s, "pause_entries");
        if(py_truthy(pe)) {
            std::vector<std::string> keys;
            if(pe.is_array()) { for(const auto &k : pe) if(k.is_string()) keys.push_back(k.get<std::string>()); }
            else if(pe.is_object()) { for(auto it = pe.begin(); it != pe.end(); ++it) keys.push_back(it.key()); }
            else if(pe.is_string()) { for(char ch : pe.get<std::string>()) keys.push_back(std::string(1, ch)); }
            else throw pyjson::PyError("TypeError", "'" + type_name(pe) + "' object is not iterable");
            for(const auto &k : keys)
                if((k == "all" || k == "pre" || k == "regular" || k == "post") && !c.paused_has(k)) c.pause.push_back(k);
        }
        const J &pr = get(s, "pause_reason");
        c.pause_reason = py_truthy(pr) ? py_str(pr) : "";
        const J &tk = get(s, "tickers");
        if(py_truthy(tk)) {
            if(!tk.is_object()) throw pyjson::PyError("AttributeError", "'" + type_name(tk) + "' object has no attribute 'items'");
            for(auto it = tk.begin(); it != tk.end(); ++it)
                if(it.value().is_object()) c.set_ticker(it.key(), TickerControl::from(it.value()));
        }
        return c;
    }

    // controls.json for this day (missing: none; unreadable: source 'unreadable (...)'); throws what Python raises
    static HumanControls load(const std::string &mode_dir, const std::string &day) {
        std::string path = (fs::path(human_dir(mode_dir)) / "controls.json").string();
        std::error_code ec;
        if(!fs::exists(path, ec)) return HumanControls();
        J doc;
        try {
            doc = pyjson::read_json(path);
        } catch(const pyjson::PyError &e) {
            HumanControls c;
            c.source = "unreadable (" + std::string(e.what()) + ")";
            return c;
        }
        if(!doc.is_object()) { HumanControls c; c.source = "unreadable (not an object)"; return c; }
        J d = doc.contains("day") ? doc.at("day") : J("");
        std::string ds = py_str(d);
        if(ds.substr(0, 10) != day) {   // ASCII days: [:10] in bytes is [:10] in characters
            HumanControls c;
            c.source = "for " + py_str(get(doc, "day")) + ", not today";
            return c;
        }
        HumanControls c;
        c.day = day;
        c.source = path;
        const J &pause = get(doc, "pause_entries");
        if(pause.is_object()) {
            for(const char *k : {"all", "pre", "regular", "post"})
                if(get(pause, k).is_boolean() && get(pause, k).get<bool>()) c.pause.push_back(k);
            const J &r = get(pause, "reason");
            c.pause_reason = py_truthy(r) ? py_str(r) : "";
        }
        const J &tk = get(doc, "tickers");
        if(py_truthy(tk)) {
            if(!tk.is_object()) throw pyjson::PyError("AttributeError", "'" + type_name(tk) + "' object has no attribute 'items'");
            for(auto it = tk.begin(); it != tk.end(); ++it) {
                if(!it.value().is_object()) continue;
                TickerControl tc = TickerControl::from(it.value());
                if(tc.block || tc.size_factor < 1 || tc.buy_offset_pct != 0.0) c.set_ticker(pyjson::py_upper(py_strip(it.key())), tc);
            }
        }
        return c;
    }

    std::string paused(const std::string &phase) const {
        if(paused_has("all") || (!phase.empty() && paused_has(phase))) {
            std::string which = paused_has("all") ? "all sessions" : "the " + phase + " session";
            return "human: entries paused (" + which + ")" + (pause_reason.empty() ? "" : ": " + pause_reason);
        }
        return "";
    }
    std::string blocked(const std::string &t) const {
        const TickerControl *c = ticker(t);
        if(c && c->block) return "human: blocked" + (c->reason.empty() ? std::string() : " (" + c->reason + ")");
        return "";
    }
    double size(const std::string &t) const { const TickerControl *c = ticker(t); return c ? c->size_factor : 1.0; }
    Opt buy_price(const std::string &t, Opt price) const {
        const TickerControl *c = ticker(t);
        if(!price || !c || c->buy_offset_pct == 0.0) return price;
        double nw = *price * (1 + c->buy_offset_pct / 100);
        return nw < 1 ? py_round(nw, 4) : py_round(nw, 2);
    }
    J summary() const {
        std::vector<std::string> p = pause;
        std::sort(p.begin(), p.end());
        J pe = J::array();
        for(auto &x : p) pe.push_back(x);
        auto t = tickers;
        std::sort(t.begin(), t.end(), [](const auto &a, const auto &b) { return a.first < b.first; });
        J tk = J::object();
        for(auto &kv : t) tk[kv.first] = kv.second.record();
        return J{{"pause_entries", pe}, {"pause_reason", pause_reason}, {"tickers", tk}};
    }
    bool active() const { return !pause.empty() || !tickers.empty(); }
};

// datetime.fromisoformat (the forms the writers use: YYYY-MM-DD or YYYYMMDD, any one separator, HH[:MM[:SS[.f]]] or
// HHMM[SS], fraction '.' or ',', Z / +-HH[:MM[:SS]] / +-HHMM) -> naive microseconds (US Eastern when it had a zone;
// to_et false: the wall time as written, its zone ignored)
inline bool from_iso(const std::string &s, long long &us, bool to_et = true) {
    static const std::regex re(
        R"(^(\d{4})-?(\d{2})-?(\d{2})(?:.(\d{2})(?::?(\d{2})(?::?(\d{2})(?:[.,](\d+))?)?)?(Z|[+-]\d{2}(?::?\d{2}(?::?\d{2})?)?)?)?$)");
    std::smatch m;
    if(!std::regex_match(s, m, re)) return false;
    // the date's two forms must not mix (2026-1117)
    bool dash1 = s.size() > 4 && s[4] == '-';
    if(dash1 != (s.size() > 7 && s[7] == '-')) return false;
    int y = std::stoi(m[1]), mo = std::stoi(m[2]), d = std::stoi(m[3]);
    if(mo < 1 || mo > 12 || d < 1) return false;
    static const int dim[] = {31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31};
    int maxd = dim[mo - 1] + (mo == 2 && ((y % 4 == 0 && y % 100 != 0) || y % 400 == 0));
    if(d > maxd || y < 1) return false;
    int H = m[4].matched ? std::stoi(m[4]) : 0, M = m[5].matched ? std::stoi(m[5]) : 0, S = m[6].matched ? std::stoi(m[6]) : 0;
    if(H > 23 || M > 59 || S > 59) return false;
    long long frac = 0;
    if(m[7].matched) { std::string f = m[7].str().substr(0, 6); while(f.size() < 6) f += '0'; frac = std::stoll(f); }
    long long secs = days_from_civil(y, mo, d) * 86400LL + H * 3600 + M * 60 + S;
    if(m[8].matched && to_et) {
        std::string z = m[8].str();
        long long off = 0;
        if(z != "Z") {
            std::string dg;
            for(char c : z) if(std::isdigit((unsigned char)c)) dg += c;
            off = std::stoll(dg.substr(0, 2)) * 3600 + (dg.size() >= 4 ? std::stoll(dg.substr(2, 2)) * 60 : 0) +
                  (dg.size() >= 6 ? std::stoll(dg.substr(4, 2)) : 0);
            if(z[0] == '-') off = -off;
        }
        long long utc = secs - off;
        secs = utc + (long long)(entry_discipline::utc_to_et(double(utc)) - double(utc));
    }
    us = secs * 1000000LL + frac;
    return true;
}

struct Command {
    std::string id, ticker, action, reason, time, path, order;
    Opt price;

    // Why the command must not run now ('' when it may); a command already started is finished whatever its age
    std::string expired(const std::string &now, bool started = false) const {
        if(started) return "";
        long long t, n;
        if(!from_iso(time, t)) return "no time";
        if(!from_iso(now, n)) throw RuleError("bad now " + now);
        long long td = (long long)std::floor(double(t) / 86400e6), nd = (long long)std::floor(double(n) / 86400e6);
        if(td != nd) return "from " + civil_date(td) + ", not today";
        double age = double(n - t) / 1e6 / 60;
        if(age > COMMAND_MAX_AGE_MIN) return fmt("%.0f", age) + " min old (over " + std::to_string(COMMAND_MAX_AGE_MIN) + ")";
        return "";
    }
    J record() const {
        return J{{"id", id}, {"ticker", ticker}, {"action", action}, {"reason", reason}, {"time", time}, {"order", order},
                 {"price", opt_json(price)}};
    }
};

// The one-shot commands not yet in the ledger, oldest first (bad files skipped)
inline std::vector<Command> pending_commands(const std::string &mode_dir, const std::set<std::string> &done_ids) {
    std::vector<Command> out;
    fs::path folder = fs::path(human_dir(mode_dir)) / "commands";
    std::error_code ec;
    if(!fs::is_directory(folder, ec)) return out;
    std::vector<std::string> files;
    for(const auto &e : fs::directory_iterator(folder, ec)) {
        std::string name = e.path().filename().string();
        if(name.size() >= 5 && name.compare(name.size() - 5, 5, ".json") == 0) files.push_back(e.path().string());
    }
    std::sort(files.begin(), files.end());
    for(const auto &p : files) {
        J d;
        try { d = pyjson::read_json(p); } catch(const pyjson::PyError &) { continue; }
        // a command file that is JSON but not an object is skipped like unreadable JSON: it never aborts the cycle
        // before manage_exits (the Python raised AttributeError here; review 11/20)
        if(!d.is_object()) {               // moved to commands/rejected/ with a line, not read again every cycle (review round 3)
            std::error_code ec2;
            fs::create_directories(folder / "rejected", ec2);
            fs::rename(p, folder / "rejected" / fs::path(p).filename(), ec2);
            std::fprintf(stderr, "human command %s is not a JSON object: moved to commands/rejected/\n", fs::path(p).filename().c_str());
            continue;
        }
        std::string stem = fs::path(p).stem().string();
        auto txt = [&](const char *k) { const J &v = get(d, k); return py_truthy(v) ? py_str(v) : std::string(); };
        Command c;
        c.id = py_truthy(get(d, "id")) ? py_str(get(d, "id")) : stem;
        c.action = txt("action");
        c.ticker = pyjson::py_upper(py_strip(txt("ticker")));
        if(done_ids.count(c.id)) continue;
        if(std::find(ACTIONS().begin(), ACTIONS().end(), c.action) == ACTIONS().end() || c.ticker.empty()) continue;
        c.reason = txt("reason");
        c.time = txt("time");
        c.path = p;
        c.order = txt("order");
        c.price = num(get(d, "price"), 0.0, 1e9, Opt());
        out.push_back(c);
    }
    std::stable_sort(out.begin(), out.end(), [](const Command &a, const Command &b) {
        return a.time != b.time ? a.time < b.time : a.id < b.id;
    });
    return out;
}

// Move a done command file to commands/done/
inline void archive(const Command &c) {
    std::error_code ec;
    if(c.path.empty() || !fs::exists(c.path, ec)) return;
    fs::path done = fs::path(c.path).parent_path() / "done";
    fs::create_directory(done, ec);
    fs::rename(c.path, done / fs::path(c.path).filename(), ec);
}

// The trader's _load_human: today's controls, logged in the ledger when they change; a torn or bad file keeps the
// day's last good controls (the ledger's last human_controls line)
inline HumanControls load_into(ledger::Writer &led, const std::string &mode_dir, const std::string &day) {
    HumanControls h;
    try {
        h = HumanControls::load(mode_dir, day);
    } catch(const std::exception &e) {
        h = HumanControls();
        h.source = "unreadable (" + std::string(e.what()) + ")";
    }
    const J *seen = nullptr;
    for(auto it = led.records.rbegin(); it != led.records.rend(); ++it)
        if(it->at("event") == J("human_controls")) { seen = &*it; break; }
    if(h.source.rfind("unreadable", 0) == 0) {
        J ctl = seen ? get(*seen, "controls") : J();
        return HumanControls::from_summary(py_truthy(ctl) ? ctl : J::object(), day, "last good (" + h.source + ")");
    }
    J now = h.summary();
    if((!seen && h.active()) || (seen && !py_eq(get(*seen, "controls"), now)))
        led.append("human_controls", J{{"controls", now}, {"source", h.source}});
    return h;
}

}  // namespace human
}  // namespace otr

#endif
