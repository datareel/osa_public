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

// agent.h: the AI agent core's decisions (a core whose core.json turns "agent" on, e.g. claude_ai), as the SIP trader
// reads and applies them.
//
// The C++ production version of python/osa_sip/osa_sip/cores/agent.py (agent_config, validate, read, latest_key,
// log_decision, controls, merge_human, clamp_entries, entry_limits) and the trader's _load_agent. The Python files
// stay the development versions and the reference (tests: automate/tests/run_osa_agent_core_tests.sh).
//
// Per day, under the core's root: agent/<YYYY-MM-DD>/
//   context_<point>_<stamp>.json    what the agent decided from (its "created" time starts the point's deadline)
//   <point>_<key>.json              the agent's decision (key = phase for session_plan, else a stamp or the date)
//   decisions.jsonl                 every decision the core read: applied (as clamped) or fell back, and why
// Points: session_plan (trade / max_entries per phase), pick_review (drop = no new entry), sizing (size_factor
// 0.1-1.0), exits (target1 only), nightly_tune (proposals for the owner, never applied). A decision applies when it
// is valid, written within its deadline after its context and (stamped points) not older than max_age_min; else the
// trader keeps Public's decision (no change), logged with the reason. The agent can only make the trader more careful:
// its controls are merged into the owner's (a pause or block from either stands, the smaller size factor wins) and
// its entry caps only lower goal_trades_<phase>. Only a dev core in virtual or dry_run mode reads them.

#ifndef OSA_TRADER_AGENT_H
#define OSA_TRADER_AGENT_H

#include <sys/stat.h>

#include <cmath>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <optional>
#include <regex>

#include "cores.h"
#include "human.h"
#include "ledger.h"
#include "pyjson.h"
#include "trader_py.h"

namespace otr {
namespace agent {

namespace fs = std::filesystem;

inline const std::vector<std::string> &SIDES() { static const std::vector<std::string> v{"long"}; return v; }
inline const std::vector<std::string> &PHASES() { static const std::vector<std::string> v{"pre", "regular", "post"}; return v; }
inline const std::vector<std::string> &POINTS() {
    static const std::vector<std::string> v{"session_plan", "pick_review", "sizing", "exits", "nightly_tune", "trade_plan"};
    return v;
}
inline const std::vector<std::string> &STAMPED() { static const std::vector<std::string> v{"pick_review", "sizing", "exits", "trade_plan"}; return v; }
inline J DEFAULT_DEADLINES() {
    return J{{"session_plan", 900}, {"pick_review", 300}, {"sizing", 300}, {"exits", 300}, {"nightly_tune", 3600}, {"trade_plan", 300}};
}
// entries in one trade plan (an ai_trader core's own trades): personal 12/07 "no rules or limits on anything" for the AI
// traders, so only a sanity bound against a runaway answer (was 5)
inline const int TRADE_PLAN_MAX = 100;
inline J DEFAULT_AGENT() {
    return J{{"enabled", false}, {"backend", "claude_code"}, {"auth", "api_key"}, {"windows", J::array()}, {"model", ""}, {"deadlines", J::object()}, {"max_age_min", 30},
             {"timeout_sec", 300}, {"max_turns", 8}, {"own_trades", false}, {"live_ok", false}};
}
inline const double SIZE_LO = 0.1, SIZE_HI = 1.0;

inline bool has(const std::vector<std::string> &v, const std::string &x) { return std::find(v.begin(), v.end(), x) != v.end(); }

// A decision file the core can't trust: it falls back to Public
struct DecisionError : std::runtime_error {
    explicit DecisionError(const std::string &m) : std::runtime_error(m) {}
};

// str[:n] in code points (UTF-8)
inline std::string cp_slice(const std::string &s, size_t n) {
    size_t cps = 0, i = 0;
    for(; i < s.size(); i++) {
        if(((unsigned char)s[i] & 0xC0) == 0x80) continue;
        if(cps == n) break;
        cps++;
    }
    return s.substr(0, i);
}

// repr() of a tuple / list of strings: ('long',) / ['a', 'b']
inline std::string repr_list(const std::vector<std::string> &v, bool tuple) {
    std::string o(1, tuple ? '(' : '[');
    for(size_t i = 0; i < v.size(); i++) { if(i) o += ", "; o += pyjson::py_repr(v[i]); }
    if(tuple && v.size() == 1) o += ",";
    return o + (tuple ? ')' : ']');
}

// repr() of a JSON value (a str gets quotes; the rest as str())
inline std::string repr_j(const J &v) { return v.is_string() ? pyjson::py_repr(v.get<std::string>()) : py_str(v); }

// agent.outside_windows: '' when the agent may run now (HH:MM), else why not; cfg windows = [["HH:MM", "HH:MM"], ...]
// (start included, end excluded), [] = any time; a malformed window is left out (11/24)
inline std::string outside_windows(const J &cfg, const std::string &hhmm) {
    const J &wins = get(cfg, "windows");
    std::vector<std::pair<std::string, std::string>> good;
    auto ok = [](const J &x) {
        if(!x.is_string()) return false;
        const std::string &s = x.get_ref<const std::string &>();
        return s.size() == 5 && s[2] == ':' && std::isdigit((unsigned char)s[0]) && std::isdigit((unsigned char)s[1]) &&
               std::isdigit((unsigned char)s[3]) && std::isdigit((unsigned char)s[4]);
    };
    if(wins.is_array())
        for(const auto &w : wins) if(w.is_array() && w.size() == 2 && ok(w[0]) && ok(w[1])) good.push_back({w[0].get<std::string>(), w[1].get<std::string>()});
    if(good.empty()) return "";
    for(auto &g : good) if(g.first <= hhmm && hhmm < g.second) return "";
    std::string list;
    for(size_t i = 0; i < good.size(); i++) list += (i ? ", " : "") + good[i].first + "-" + good[i].second;
    return "outside the agent windows (" + list + ") at " + hhmm;
}

// agent_config(manifest): the defaults, the manifest's "agent", the deadlines merged over the defaults
inline J agent_config(const J &manifest) {
    J cfg = DEFAULT_AGENT();
    const J &a = get(manifest, "agent");
    if(py_truthy(a) && a.is_object()) for(auto it = a.begin(); it != a.end(); ++it) cfg[it.key()] = it.value();
    J dl = DEFAULT_DEADLINES();
    const J &own = get(cfg, "deadlines");
    if(py_truthy(own) && own.is_object()) for(auto it = own.begin(); it != own.end(); ++it) dl[it.key()] = it.value();
    cfg["deadlines"] = dl;
    return cfg;
}

inline std::string day_dir(const std::string &root, const std::string &day) { return (fs::path(root) / "agent" / day).string(); }

inline std::string decision_path(const std::string &root, const std::string &day, const std::string &point, const std::string &key) {
    if(!has(POINTS(), point)) throw std::invalid_argument(point);
    return (fs::path(day_dir(root, day)) / (point + "_" + key + ".json")).string();
}

// ---- validation: the schema, then the hard limits (clamping)

enum Kind { STR, BOOL, INT, LIST, DICT };
inline const char *kind_name(Kind k) {
    switch(k) { case STR: return "str"; case BOOL: return "bool"; case INT: return "int"; case LIST: return "list"; default: return "dict"; }
}
inline bool is_kind(const J &v, Kind k) {
    switch(k) {
    case STR: return v.is_string();
    case BOOL: return v.is_boolean();
    case INT: return v.is_number_integer();      // nlohmann keeps true / false apart from the integers
    case LIST: return v.is_array();
    default: return v.is_object();
    }
}
struct Spec { std::vector<std::pair<std::string, Kind>> required, optional; };
inline const Spec &schema(const std::string &point) {
    static const std::map<std::string, Spec> S = {
        {"session_plan", {{{"schema", STR}, {"day", STR}, {"phase", STR}, {"side", STR}, {"trade", BOOL}},
                          {{"max_entries", INT}, {"reason", STR}, {"context", STR}}}},
        {"pick_review", {{{"schema", STR}, {"day", STR}, {"phase", STR}, {"side", STR}, {"keep", LIST}},
                         {{"drop", LIST}, {"reason", STR}, {"context", STR}, {"list_stamp", STR}}}},
        {"sizing", {{{"schema", STR}, {"day", STR}, {"side", STR}, {"tickers", DICT}}, {{"reason", STR}, {"context", STR}}}},
        {"exits", {{{"schema", STR}, {"day", STR}, {"side", STR}, {"tickers", DICT}}, {{"reason", STR}, {"context", STR}}}},
        {"nightly_tune", {{{"schema", STR}, {"day", STR}, {"side", STR}, {"proposals", LIST}}, {{"reason", STR}, {"context", STR}, {"lessons", LIST}}}},
        {"trade_plan", {{{"schema", STR}, {"day", STR}, {"phase", STR}, {"side", STR}, {"entries", LIST}}, {{"reason", STR}, {"context", STR}, {"lessons", LIST}, {"settings", LIST}, {"playbook", STR}, {"today_picks", LIST}, {"screener_suggestions", LIST}}}},
    };
    return S.at(point);
}

// Python a > b / a < b of two JSON numbers
inline long double numv(const J &v) {
    if(v.is_boolean()) return v.get<bool>() ? 1 : 0;
    if(v.is_number_unsigned()) return (long double)v.get<uint64_t>();
    if(v.is_number_integer()) return (long double)v.get<int64_t>();
    if(v.is_number_float()) return (long double)v.get<double>();
    throw std::runtime_error("TypeError: '<' not supported for " + human::type_name(v));
}

inline std::string fmt_g(double x) {
    if(std::isnan(x)) return "nan";
    if(std::isinf(x)) return x > 0 ? "inf" : "-inf";
    char b[64];
    std::snprintf(b, sizeof b, "%g", x);
    return b;
}

// limits: {"entries": {phase: cap or null}, "tickers": [the list; empty = any]}
// out: {"side", "reason", ...the point's values}; sizing "tickers" {T: [factor, reason]}, pick_review "drop" {T: reason}
inline std::pair<J, std::vector<std::string>> validate(const std::string &point, const J &doc, const std::string &day, const J &limits) {
    const Spec &spec = schema(point);
    if(!doc.is_object()) throw DecisionError("not a JSON object");
    for(const auto &kv : spec.required) {
        if(!doc.contains(kv.first)) throw DecisionError("missing " + kv.first);
        if(!is_kind(doc.at(kv.first), kv.second)) throw DecisionError(kv.first + " must be " + kind_name(kv.second));
    }
    for(const auto &kv : spec.optional)
        if(doc.contains(kv.first) && !is_kind(doc.at(kv.first), kv.second)) throw DecisionError(kv.first + " must be " + kind_name(kv.second));
    std::vector<std::string> unknown;
    for(auto it = doc.begin(); it != doc.end(); ++it) {
        bool known = false;
        for(const auto &kv : spec.required) known = known || kv.first == it.key();
        for(const auto &kv : spec.optional) known = known || kv.first == it.key();
        if(!known) unknown.push_back(it.key());
    }
    std::sort(unknown.begin(), unknown.end());
    if(!unknown.empty()) throw DecisionError("unknown keys " + repr_list(unknown, false));
    if(doc.at("schema").get<std::string>() != point + "/1") throw DecisionError("schema must be " + point + "/1");
    if(doc.at("day").get<std::string>() != day) throw DecisionError("day " + doc.at("day").get<std::string>() + " is not " + day);
    std::string side = doc.at("side").get<std::string>();
    if(!has(SIDES(), side)) throw DecisionError("side " + pyjson::py_repr(side) + " is not one of " + repr_list(SIDES(), true));
    const J &rs = get(doc, "reason");
    J out = J{{"side", side}, {"reason", cp_slice(py_truthy(rs) ? py_str(rs) : "", 500)}};
    std::vector<std::string> notes;
    std::set<std::string> listed;
    const J &lt = get(limits, "tickers");
    if(lt.is_array()) for(const auto &t : lt) listed.insert(pyjson::py_upper(py_str(t)));
    static const std::regex TICKER_RE(R"(^[A-Z0-9][A-Z0-9.\-]{0,9}$)");
    auto ticker = [](const J &tj) {
        std::string t = pyjson::py_upper(human::py_strip(py_str(tj)));
        if(!std::regex_match(t, TICKER_RE)) throw DecisionError("bad ticker " + pyjson::py_repr(t));
        return t;
    };
    auto check_phase = [&]() {
        const std::string &ph = doc.at("phase").get_ref<const std::string &>();
        if(!has(PHASES(), ph)) throw DecisionError("phase " + pyjson::py_repr(ph));
        return ph;
    };
    if(point == "session_plan") {
        std::string ph = check_phase();
        out["phase"] = ph;
        out["trade"] = doc.at("trade");
        const J &ents = get(limits, "entries");
        J cap = ents.is_object() && ents.contains(ph) ? ents.at(ph) : J();
        if(doc.contains("max_entries")) {
            J n = doc.at("max_entries");
            if(numv(n) < 0) throw DecisionError("max_entries is negative");
            if(!cap.is_null() && numv(n) > numv(cap)) {
                notes.push_back("max_entries " + py_str(n) + " -> " + py_str(cap) + " (the trade settings' cap)");
                n = cap;
            }
            out["max_entries"] = n;
        }
    } else if(point == "pick_review") {
        std::string ph = check_phase();
        std::vector<std::string> keep;
        for(const auto &t : doc.at("keep")) keep.push_back(ticker(t));
        std::vector<std::pair<std::string, std::string>> drops;
        if(doc.contains("drop") && py_truthy(doc.at("drop"))) {
            for(const auto &d : doc.at("drop")) {
                if(!d.is_object() || !d.contains("ticker")) throw DecisionError("drop entries are {\"ticker\", \"reason\"}");
                const J &r = get(d, "reason");
                drops.push_back({ticker(d.at("ticker")), cp_slice(py_truthy(r) ? py_str(r) : "", 200)});
            }
        }
        if(!listed.empty()) {
            std::vector<std::string> extra, kept;
            for(auto &t : keep) (listed.count(t) ? kept : extra).push_back(t);
            if(!extra.empty()) {
                std::string j;
                for(size_t i = 0; i < extra.size(); i++) j += (i ? ", " : "") + extra[i];
                notes.push_back("not on the list, ignored: " + j);
            }
            keep = kept;
            std::vector<std::pair<std::string, std::string>> d2;
            for(auto &d : drops) if(listed.count(d.first)) d2.push_back(d);
            drops = d2;
        }
        J kj = J::array(), dj = J::object();
        for(auto &t : keep) kj.push_back(t);
        for(auto &d : drops) dj[d.first] = d.second;         // dict(drops): the last reason, in the first one's place
        out["phase"] = ph;
        out["keep"] = kj;
        out["drop"] = dj;
    } else if(point == "sizing") {
        J sizes = J::object();
        const J &tk = doc.at("tickers");
        for(auto it = tk.begin(); it != tk.end(); ++it) {
            const J &v = it.value();
            if(!v.is_object() || !v.contains("size_factor") || !v.at("size_factor").is_number())
                throw DecisionError("tickers are {T: {\"size_factor\": x}}");
            double f = v.at("size_factor").get<double>();
            double m = SIZE_LO > f ? SIZE_LO : f;           // max(f, lo)
            double clamped = SIZE_HI < m ? SIZE_HI : m;      // min(., hi)
            if(clamped != f || std::isnan(f)) notes.push_back(it.key() + " size_factor " + fmt_g(f) + " -> " + fmt_g(clamped));
            const J &r = get(v, "reason");
            sizes[ticker(J(it.key()))] = J::array({clamped, cp_slice(py_truthy(r) ? py_str(r) : "", 200)});
        }
        out["tickers"] = sizes;
    } else if(point == "exits") {
        J exits = J::object();
        const J &tk = doc.at("tickers");
        for(auto it = tk.begin(); it != tk.end(); ++it) {
            const J &v = it.value();
            if(!v.is_object() || get(v, "exit") != J("target1"))
                throw DecisionError("exits are {T: {\"exit\": \"target1\"}}: the agent can only make an exit earlier");
            const J &r = get(v, "reason");
            exits[ticker(J(it.key()))] = cp_slice(py_truthy(r) ? py_str(r) : "", 200);
        }
        out["tickers"] = exits;
    } else if(point == "nightly_tune") {
        J props = J::array();
        for(const auto &p : doc.at("proposals")) {
            if(!p.is_object() || !get(p, "setting").is_string() || !p.contains("value"))
                throw DecisionError("proposals are {\"setting\", \"value\", \"reason\"}");
            const J &r = get(p, "reason");
            props.push_back(J{{"setting", p.at("setting")}, {"value", p.at("value")}, {"reason", cp_slice(py_truthy(r) ? py_str(r) : "", 500)}});
        }
        out["proposals"] = props;           // for the owner to review: never applied
    } else if(point == "trade_plan") {
        std::string ph = check_phase();
        J entries = J::array();
        std::set<std::string> seen;
        for(const auto &e : doc.at("entries")) {
            if(!e.is_object() || !e.contains("ticker")) throw DecisionError("entries are {\"ticker\", \"buy\", \"stop\", \"target\", \"reason\"}");
            std::string t = ticker(e.at("ticker"));
            J nums = J::object();
            std::string bad;
            for(const char *k : {"buy", "stop", "target"}) {
                const J &v = get(e, k);
                if(!v.is_number() || numv(v) <= 0) { if(bad.empty()) bad = std::string(k) + " must be a price above 0"; }
                else nums[k] = v.get<double>();
            }
            double b = 0, st = 0, tg = 0;
            if(bad.empty()) {
                b = nums["buy"].get<double>(); st = nums["stop"].get<double>(); tg = nums["target"].get<double>();
                if(!(st < b && b < tg)) bad = "needs stop < buy < target";
            }
            if(!bad.empty()) { notes.push_back(t + " left out: " + bad); continue; }   // the rest of the plan stands
            if(seen.count(t)) { notes.push_back(t + " listed twice, the first kept"); continue; }
            if((int)entries.size() >= TRADE_PLAN_MAX) {
                notes.push_back("more than " + std::to_string(TRADE_PLAN_MAX) + " entries, " + t + " left out");
                continue;
            }
            seen.insert(t);
            const J &r = get(e, "reason");
            J ent = J{{"ticker", t}, {"buy", b}, {"stop", st}, {"target", tg}, {"reason", cp_slice(py_truthy(r) ? py_str(r) : "", 200)}};
            // personal 12/07: the AI sizes its own trades: shares, or dollars (shares win); without either the core's sizing
            const J &sh = get(e, "shares"), &dl = get(e, "dollars");
            // review 12/10 L3: bounded before the integer conversion (a huge number is undefined behaviour)
            if(sh.is_number() && numv(sh) >= 1 && numv(sh) <= 1e9) ent["shares"] = (long long)numv(sh);
            else if(sh.is_number() && numv(sh) > 1e9) notes.push_back(t + ": shares over 1e9, ignored");
            else if(dl.is_number() && numv(dl) > 0 && numv(dl) <= 1e12) ent["dollars"] = numv(dl);
            entries.push_back(ent);
        }
        out["phase"] = ph;
        out["entries"] = entries;
        // the agent's own settings changes, playbook, today picks and screener suggestions (personal 11/27): passed on
        // to the runner (agent_runner.h run), which checks and applies them
        for(const char *k : {"settings", "playbook", "today_picks", "screener_suggestions"})
            if(doc.contains(k)) out[k] = doc.at(k);
    }
    // the agent's lessons and news notes for every agent (personal 11/25): up to 5 {kind lesson|news, ticker, text}
    if(doc.contains("lessons")) {
        J ls = J::array();
        for(const auto &l : doc.at("lessons")) {
            if(ls.size() >= 5) { notes.push_back("more than 5 lessons, the rest left out"); break; }
            if(!l.is_object() || !get(l, "text").is_string() || human::py_strip(l.at("text").get<std::string>()).empty()) {
                notes.push_back("a lesson without text left out");
                continue;
            }
            std::string kind = get(l, "kind").is_string() ? l.at("kind").get<std::string>() : "lesson";
            if(kind != "lesson" && kind != "news") kind = "lesson";
            J t = J();
            if(get(l, "ticker").is_string() && !l.at("ticker").get<std::string>().empty()) {
                try { t = ticker(l.at("ticker")); } catch(const DecisionError &) { notes.push_back("a lesson's bad ticker left out"); }
            }
            ls.push_back(J{{"kind", kind}, {"ticker", t}, {"text", cp_slice(l.at("text").get<std::string>(), 300)}});
        }
        out["lessons"] = ls;
    }
    return {out, notes};
}

// ---- reading decisions, with the fallback to Public

struct Decision {
    std::string point, key, status, why;    // status 'applied' | 'fallback'
    J value;                                // null when it fell back
    std::vector<std::string> notes;
    std::string path;
    J record() const {
        J n = J::array();
        for(auto &x : notes) n.push_back(x);
        J side = value.is_object() && value.contains("side") ? value.at("side") : J("long");
        return J{{"point", point}, {"key", key}, {"status", status}, {"why", why}, {"notes", n}, {"path", path}, {"side", side}};
    }
};

// a naive datetime text -> microseconds; throws the subtraction's TypeError for one with a zone (naive - aware)
inline long long naive_us(const std::string &s) {
    long long us = 0;
    if(!human::from_iso(s, us, false)) throw std::runtime_error("ValueError: Invalid isoformat string: " + pyjson::py_repr(s));
    static const std::regex zone(R"((Z|[+-]\d{2}(:?\d{2}(:?\d{2})?)?)$)");
    if(s.size() > 10 && std::regex_search(s.substr(10), zone))
        throw std::runtime_error("TypeError: can't subtract offset-naive and offset-aware datetimes");
    return us;
}

// datetime.fromtimestamp(path.stat().st_mtime): the local (TZ) wall time in microseconds
inline std::optional<long long> mtime_us(const std::string &path) {
    struct stat st;
    if(::stat(path.c_str(), &st) != 0) return std::nullopt;
    double t = double(st.st_mtim.tv_sec) + double(st.st_mtim.tv_nsec) / 1e9;
    double fl = std::floor(t);
    long long us = (long long)std::nearbyint((t - fl) * 1e6);
    time_t sec = (time_t)fl;
    if(us >= 1000000) { sec += 1; us -= 1000000; }
    struct tm lt;
    localtime_r(&sec, &lt);
    long long secs = days_from_civil(lt.tm_year + 1900, lt.tm_mon + 1, lt.tm_mday) * 86400LL + lt.tm_hour * 3600 + lt.tm_min * 60 + lt.tm_sec;
    return secs * 1000000LL + us;
}

// _context_time: the "created" time of the context file the decision names (any trouble: None)
inline std::optional<std::string> context_created(const std::string &root, const std::string &day, const J &doc) {
    const J &name = doc.is_object() ? get(doc, "context") : J();
    if(!py_truthy(name)) return std::nullopt;
    std::string path = (fs::path(day_dir(root, day)) / fs::path(py_str(name)).filename()).string();
    try {
        J c = pyjson::read_json(path);
        if(!c.is_object() || !c.contains("created") || !c.at("created").is_string()) return std::nullopt;
        std::string s = c.at("created").get<std::string>();
        long long us;
        if(!human::from_iso(s, us, false)) return std::nullopt;
        return s;
    } catch(const pyjson::PyError &) {
        return std::nullopt;
    }
}

// The decision at a point (key: phase / stamp / date), or Public's (no change) with the reason
inline Decision read(const std::string &root, const std::string &point, const std::string &key, const std::string &now, const J &cfg, const J &limits) {
    std::string day = now.substr(0, 10);
    std::string path = decision_path(root, day, point, key);
    std::error_code ec;
    if(!fs::exists(path, ec)) return Decision{point, key, "fallback", "missing", J(), {}, path};
    J doc, value;
    std::vector<std::string> notes;
    try {
        doc = pyjson::read_json(path);
        auto v = validate(point, doc, day, limits);
        value = v.first;
        notes = v.second;
    } catch(const pyjson::PyError &e) {
        return Decision{point, key, "fallback", std::string("invalid: ") + e.what(), J(), {}, path};
    } catch(const DecisionError &e) {
        return Decision{point, key, "fallback", std::string("invalid: ") + e.what(), J(), {}, path};
    }
    auto wt = mtime_us(path);
    if(!wt) throw std::runtime_error("[Errno 2] No such file or directory: " + pyjson::py_repr(path));
    long long written = *wt;
    auto created = context_created(root, day, doc);
    const J &dls = get(cfg, "deadlines");
    J deadline = dls.is_object() && dls.contains(point) ? dls.at(point) : DEFAULT_DEADLINES().at(point);
    if(created) {
        double secs = double(written - naive_us(*created)) / 1e6;
        if(secs > double(numv(deadline)))
            return Decision{point, key, "fallback", "late: " + std::to_string((long long)secs) + "s after its context, deadline " + py_str(deadline) + "s", J(), {}, path};
    }
    if(has(STAMPED(), point) && point != "trade_plan") {     // a trade plan stays for the day
        J age = get(cfg, "max_age_min");
        double secs = double(naive_us(now) - written) / 1e6;
        if(secs > double(numv(age)) * 60)
            return Decision{point, key, "fallback", "stale: older than " + py_str(age) + " min", J(), {}, path};
    }
    return Decision{point, key, "applied", "valid", value, notes, path};
}

// The newest decision file's key of a stamped point today (none: '')
inline std::optional<std::string> latest_key(const std::string &root, const std::string &day, const std::string &point) {
    std::string folder = day_dir(root, day);
    std::error_code ec;
    if(!fs::is_directory(folder, ec)) return std::nullopt;
    std::vector<std::string> keys;
    std::string pre = point + "_";
    for(auto it = fs::directory_iterator(folder, ec); !ec && it != fs::directory_iterator(); it.increment(ec)) {
        std::string n = it->path().filename().string();
        if(n.size() >= pre.size() + 5 && n.compare(0, pre.size(), pre) == 0 && n.compare(n.size() - 5, 5, ".json") == 0)
            keys.push_back(n.substr(pre.size(), n.size() - pre.size() - 5));
    }
    if(keys.empty()) return std::nullopt;
    std::sort(keys.begin(), keys.end());
    return keys.back();
}

// str.splitlines() for the line breaks a JSON lines file has
inline std::vector<std::string> split_lines(const std::string &s) {
    std::vector<std::string> out;
    std::string cur;
    for(size_t i = 0; i < s.size(); i++) {
        char c = s[i];
        if(c == '\n' || c == '\r' || c == '\x0b' || c == '\x0c' || c == '\x1c' || c == '\x1d' || c == '\x1e') {
            out.push_back(cur);
            cur.clear();
            if(c == '\r' && i + 1 < s.size() && s[i + 1] == '\n') i++;
        } else cur += c;
    }
    if(!cur.empty()) out.push_back(cur);
    return out;
}

inline void warn(const std::string &m) { std::fprintf(stderr, "WARNING %s\n", m.c_str()); }

// Append a decision's outcome to decisions.jsonl once (the same point, key, status, reason and path once)
// The ai_trader kill switch (11/24): <core root>/agent/KILL stops the agent's runs and its new entries; what the
// trader already holds keeps its stops and targets (Python killed / kill_time)
inline std::string kill_path(const std::string &root) { return (fs::path(root) / "agent" / "KILL").string(); }
inline std::string killed(const std::string &root) {
    std::string p = kill_path(root);
    std::error_code ec;
    if(!fs::exists(p, ec)) return "";
    std::ifstream f(p, std::ios::binary);
    std::string text((std::istreambuf_iterator<char>(f)), std::istreambuf_iterator<char>());
    text = human::py_strip(text);
    std::string first = human::py_strip(text.substr(0, text.find('\n')));
    return "killed: " + (first.empty() ? std::string("agent/KILL") : cp_slice(first, 200));
}

// A trade plan applies in its own session and the later ones of the day (empty phase: any)
inline bool plan_applies(const std::string &plan_phase, const std::string &phase) {
    if(phase.empty()) return true;
    const auto &P = PHASES();
    auto a = std::find(P.begin(), P.end(), plan_phase), b = std::find(P.begin(), P.end(), phase);
    return b != P.end() && a <= b;
}

// An ai_trader core's plan rows: the latest valid trade plan's entries as day trade rows (the list's row of the ticker
// as the base when it has one); [] when there is no valid plan for this session (Python own_trade_rows)
inline J own_trade_rows(const std::string &root, const std::string &now, const J &cfg, const std::string &phase, const J &rows) {
    if(!py_truthy(get(cfg, "enabled")) || !killed(root).empty()) return J::array();   // agent off or killed: nothing new
    std::string day = now.substr(0, 10);
    auto key = latest_key(root, day, "trade_plan");
    if(!key) return J::array();
    Decision d = read(root, "trade_plan", *key, now, cfg, J::object());
    if(d.status != "applied" || !plan_applies(d.value.at("phase").get<std::string>(), phase)) return J::array();
    std::map<std::string, J> base;
    if(rows.is_array()) for(const auto &r : rows) base[pyjson::py_upper(py_str(get(r, "Ticker")))] = r;
    J out = J::array();
    int rank = 0;
    for(const auto &e : d.value.at("entries")) {
        rank++;
        std::string t = e.at("ticker").get<std::string>();
        double buy = e.at("buy").get<double>(), stop = e.at("stop").get<double>(), target = e.at("target").get<double>();
        J row = base.count(t) && base[t].is_object() ? base[t] : J::object();
        J add = {{"Ticker", t}, {"Model", "ai_trader"}, {"DT_Rank", rank}, {"Session_Day", day},
                 {"Session_Phase", phase.empty() ? d.value.at("phase") : J(phase)}, {"Direction", "Bullish"}, {"Entry_Style", "Full size"},
                 {"Entry_State", "AI trade plan"}, {"Entry_Note", e.at("reason")}, {"Buy_Start", buy}, {"Add_Price", buy},
                 {"Stop_Exit", stop}, {"Sell_Target_1", target}, {"Sell_Target_2", target},
                 {"Reward_Risk", py_round((target - buy) / (buy - stop), 2)}, {"AI_Plan", *key},
                 {"AI_Shares", get(e, "shares")}, {"AI_Dollars", get(e, "dollars")}};
        for(auto it = add.begin(); it != add.end(); ++it) row[it.key()] = *it;
        if(!row.contains("Reference_Price")) row["Reference_Price"] = buy;
        if(!row.contains("Close")) row["Close"] = buy;
        out.push_back(row);
    }
    return out;
}

inline void log_decision(const std::string &root, const std::string &now, const Decision &d) {
    std::string path = (fs::path(day_dir(root, now.substr(0, 10))) / "decisions.jsonl").string();
    J rec = d.record();
    rec["time"] = now.substr(0, 19);
    try {
        std::error_code ec;
        if(fs::exists(path, ec)) {
            std::string bytes = pyjson::read_bytes(path);
            pyjson::decode_utf8(bytes);             // read_text(): a bad byte anywhere is a UnicodeDecodeError
            auto lines = split_lines(bytes);
            size_t from = lines.size() > 200 ? lines.size() - 200 : 0;
            for(size_t i = from; i < lines.size(); i++) {
                J old = pyjson::loads(lines[i]);
                if(!old.is_object()) throw std::runtime_error("AttributeError: '" + human::type_name(old) + "' object has no attribute 'get'");
                bool same = true;
                for(const char *k : {"point", "key", "status", "why", "path"}) same = same && py_eq(get(old, k), rec.at(k));
                if(same) return;
            }
        }
        fs::create_directories(fs::path(path).parent_path(), ec);
        std::ofstream f(path, std::ios::app | std::ios::binary);
        if(!f) throw pyjson::PyError("OSError", "[Errno " + std::to_string(errno) + "] " + std::strerror(errno) + ": " + pyjson::py_repr(path));
        f << dumps_compact(rec) << "\n";
    } catch(const pyjson::PyError &e) {
        warn("decision log " + path + ": " + e.what());
    }
}

// ---- what the trader applies

struct Controls {
    J pause = J::object();          // phase -> reason
    J entries = J::object();        // phase -> max entries
    J blocked = J::object();        // ticker -> reason
    J sizes = J::object();          // ticker -> factor (<= 1)
    J target1 = J::object();        // ticker -> reason
    J trades = J::array();          // an ai_trader core's own entries (trade_plan)
    std::vector<Decision> decisions;
    J summary() const {
        std::vector<std::string> t;
        for(auto it = target1.begin(); it != target1.end(); ++it) t.push_back(it.key());
        std::sort(t.begin(), t.end());
        J tj = J::array();
        for(auto &x : t) tj.push_back(x);
        J tr = J::array();
        for(const auto &e : trades) tr.push_back(e.at("ticker"));
        return J{{"pause", pause}, {"entries", entries}, {"blocked", blocked}, {"sizes", sizes}, {"target1", tj}, {"trades", tr}, {"side", "long"}};
    }
    J records() const {
        J r = J::array();
        for(auto &d : decisions) if(d.key != "-") r.push_back(d.record());
        return r;
    }
};

// The agent's valid decisions for the trader right now; each one read is logged (applied or fallback).
// phase '' = outside the sessions (None)
inline Controls controls(const std::string &root, const std::string &now, const J &cfg, const J &limits, const std::string &phase) {
    Controls c;
    std::string day = now.substr(0, 10);
    for(const auto &p : PHASES()) {
        Decision d = read(root, "session_plan", p, now, cfg, limits);
        c.decisions.push_back(d);
        if(d.status == "applied") {
            if(!d.value.at("trade").get<bool>()) {
                std::string r = d.value.at("reason").get<std::string>();
                c.pause[p] = r.empty() ? "agent: no trading this session" : r;
            }
            if(d.value.contains("max_entries")) c.entries[p] = d.value.at("max_entries");
        }
    }
    for(const auto &point : STAMPED()) {
        auto key = latest_key(root, day, point);
        if(!key) {
            c.decisions.push_back(Decision{point, "-", "fallback", "missing", J(), {}, ""});
            continue;
        }
        Decision d = read(root, point, *key, now, cfg, limits);
        c.decisions.push_back(d);
        if(d.status != "applied") continue;
        if(point == "pick_review" && (phase.empty() || d.value.at("phase") == J(phase))) {
            const J &dr = d.value.at("drop");
            for(auto it = dr.begin(); it != dr.end(); ++it) {
                std::string r = it.value().get<std::string>();
                c.blocked[it.key()] = r.empty() ? "agent: dropped in review" : r;
            }
        } else if(point == "sizing") {
            const J &tk = d.value.at("tickers");
            for(auto it = tk.begin(); it != tk.end(); ++it) c.sizes[it.key()] = it.value().at(0);
        } else if(point == "exits") {
            const J &tk = d.value.at("tickers");
            for(auto it = tk.begin(); it != tk.end(); ++it) c.target1[it.key()] = it.value();
        } else if(point == "trade_plan" && plan_applies(d.value.at("phase").get<std::string>(), phase)) {
            c.trades = d.value.at("entries");
        }
    }
    for(const auto &d : c.decisions) if(d.key != "-") log_decision(root, now, d);
    return c;
}

// The owner's controls with the agent's added, the most careful winning
inline void merge_human(human::HumanControls &h, const Controls &a) {
    for(auto it = a.pause.begin(); it != a.pause.end(); ++it) {
        if(h.paused_has(it.key())) continue;
        h.pause.push_back(it.key());
        h.pause_reason = (h.pause_reason.empty() ? "" : h.pause_reason + "; ") + "agent (" + it.key() + "): " + it.value().get<std::string>();
    }
    for(auto it = a.blocked.begin(); it != a.blocked.end(); ++it) {
        const human::TickerControl *have = h.ticker(it.key());
        human::TickerControl tc = have ? *have : human::TickerControl();
        if(!tc.block) { tc.block = true; tc.reason = "agent: " + it.value().get<std::string>(); }
        h.set_ticker(it.key(), tc);
    }
    for(auto it = a.sizes.begin(); it != a.sizes.end(); ++it) {
        const human::TickerControl *have = h.ticker(it.key());
        human::TickerControl tc = have ? *have : human::TickerControl();
        double f = it.value().get<double>();
        tc.size_factor = f < tc.size_factor ? f : tc.size_factor;      // min(size_factor, f)
        h.set_ticker(it.key(), tc);
    }
}

// Trade settings with the agent's per-session entry caps (never raised)
inline J clamp_entries(const J &settings, const Controls &a) {
    J s = settings;
    for(auto it = a.entries.begin(); it != a.entries.end(); ++it) {
        std::string key = "goal_trades_" + it.key();
        if(s.is_object() && s.contains(key) && numv(it.value()) < numv(s.at(key))) s[key] = it.value();
    }
    return s;
}

inline J entry_limits(const J &settings) {
    J e = J::object();
    for(const auto &p : PHASES()) {
        std::string key = "goal_trades_" + p;
        e[p] = settings.is_object() && settings.contains(key) ? settings.at(key) : J();
    }
    return e;
}

// The trader's agent: the config and the core's root when the resolved core turns the agent on, is not production and
// the mode is virtual or dry_run (no agent otherwise; the trader's own rules stand)
struct Config {
    bool on = false;
    bool own = false;               // an ai_trader core (agent.own_trades): it trades only its agent's plans
    J cfg;
    std::string root;
};
inline Config trader_config(const std::string &mode) {
    Config c;
    try {
        osacore::Core core = osacore::resolve();
        J cfg = agent_config(core.manifest);
        // an ai_trader core (agent.own_trades) runs its agent in paper too, and as the production core
        bool vdr = mode == "virtual" || mode == "dry_run";
        if(py_truthy(get(cfg, "own_trades")) && (vdr || mode == "paper" || mode == "live")) {
            c.own = true;
            c.cfg = cfg;
            c.root = core.root;
        }
        if(py_truthy(get(cfg, "enabled")) && ((!core.production && vdr) ||
                                              (py_truthy(get(cfg, "own_trades")) && (vdr || mode == "paper" || mode == "live")))) {
            c.on = true;
            c.cfg = cfg;
            c.root = core.root;
        }
    } catch(const std::exception &e) {
        warn(std::string("agent config: ") + e.what());
    }
    return c;
}

}  // namespace agent
}  // namespace otr

#endif
