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

// hold_agent.h: the Claude_AI hold cores of TAM and FAM in C++ (the reader the hold trader applies, hold_trader.h, and
// the context cpp/bin/osa_hold_agent writes before it runs the agent). The C++ production version of osa_public's
// python/osa_sip/osa_sip/cores/hold_agent.py (the reference; automate/tests/run_osa_hold_trader_tests.sh compares them
// on canned decisions: never a model call).
//
// A Claude_AI hold core is a dev hold core (osa_hold_core.sh init) whose hold settings turn the agent on
// (trading/hold_settings_<model>.json "agent": {"enabled": true, "backend", "model", "deadlines", ...}); never main.
// Per day, under the core's root agent/hold_<model>/<YYYY-MM-DD>/: context_<point>_<stamp>.json, <point>_<key>.json
// (the decision) and decisions.jsonl (every decision the trader read: applied, as clamped, or fell back, and why).
//
//   pick_review     keep or drop each new plan (a dropped plan is never adopted)
//   entry_review    hold back today's entry / average-down, size factor 0.1-1.0
//   warning_review  sell now, trim half now, or none (stale after 120 min)
//   plan_adjust     raise the stop, lower a Sell target, shorten max hold (never the other way)
//   nightly_tune    settings proposals for the owner, logged only
// A missing, late (past the point's deadline after its context), stale or invalid decision falls back to no change.

#ifndef OSA_TRADER_HOLD_AGENT_H
#define OSA_TRADER_HOLD_AGENT_H

#include "agent.h"
#include "agent_context.h"
#include "hold_trader.h"

namespace otr {
namespace hold_agent {

namespace fs = std::filesystem;
using agent::Decision;
using agent::DecisionError;
using agent::Kind;

inline const std::vector<std::string> &POINTS() {
    static const std::vector<std::string> v{"pick_review", "entry_review", "warning_review", "plan_adjust", "nightly_tune", "trade_plan"};
    return v;
}
inline const std::vector<std::string> &STAMPED() { static const std::vector<std::string> v{"pick_review", "warning_review", "trade_plan"}; return v; }
inline J DEFAULT_DEADLINES() {
    return J{{"pick_review", 900}, {"entry_review", 900}, {"warning_review", 600}, {"plan_adjust", 1800}, {"nightly_tune", 3600}, {"trade_plan", 900}};
}
inline const double WARNING_MAX_AGE_MIN = 120;
inline const size_t TRADE_PLAN_MAX = 100;       // new plans in one trade plan (an ai_trader hold core's own plans, 11/24; personal 12/07: no limits, 5 -> 100)
inline const size_t TRADE_PLAN_TARGETS = 4;     // Sell targets per plan
inline const int TRADE_PLAN_DAYS = 1100;        // how far back the trader reads trade plans (a FAM plan may run for years)
inline bool has(const std::vector<std::string> &v, const std::string &x) { return std::find(v.begin(), v.end(), x) != v.end(); }

inline const agent::Spec &schema(const std::string &point) {
    using agent::STR; using agent::LIST; using agent::DICT;
    static const std::map<std::string, agent::Spec> S = {
        {"pick_review", {{{"schema", STR}, {"day", STR}, {"model", STR}, {"side", STR}, {"keep", LIST}}, {{"drop", LIST}, {"reason", STR}, {"context", STR}}}},
        {"entry_review", {{{"schema", STR}, {"day", STR}, {"model", STR}, {"side", STR}, {"tickers", DICT}}, {{"reason", STR}, {"context", STR}}}},
        {"warning_review", {{{"schema", STR}, {"day", STR}, {"model", STR}, {"side", STR}, {"tickers", DICT}}, {{"reason", STR}, {"context", STR}}}},
        {"plan_adjust", {{{"schema", STR}, {"day", STR}, {"model", STR}, {"side", STR}, {"tickers", DICT}}, {{"reason", STR}, {"context", STR}}}},
        {"nightly_tune", {{{"schema", STR}, {"day", STR}, {"model", STR}, {"side", STR}, {"proposals", LIST}}, {{"reason", STR}, {"context", STR}}}},
        {"trade_plan", {{{"schema", STR}, {"day", STR}, {"model", STR}, {"side", STR}, {"entries", LIST}}, {{"reason", STR}, {"context", STR}, {"settings", LIST}, {"playbook", STR}, {"screener_suggestions", LIST}}}},
    };
    return S.at(point);
}
inline const J &RULES() {
    static const J r = {
        {"pick_review", "Keep or drop each new plan of the model's top 10 (plans[].ticker). You cannot add a stock. A drop means the trader never takes that plan."},
        {"entry_review", "Per ticker of plans waiting for an entry or able to average down: {\"hold\": true} holds back today's buys, {\"size_factor\": 0.1-1.0} cuts today's buy size. Never above 1.0."},
        {"warning_review", "Per held ticker with a WATCH / TRIM / SELL warning: {\"act\": \"sell\"} sells everything now, {\"act\": \"trim\"} sells half now, {\"act\": \"none\"} leaves it to the plan (a SELL the model closed is still sold)."},
        {"plan_adjust", "Per held ticker: {\"stop\": price} only above the current stop and under the last price, {\"targets\": [prices]} each only at or under the plan's same target, {\"max_hold\": \"YYYY-MM-DD\"} only earlier than the plan's. Never the other way."},
        {"nightly_tune", "Proposals of hold-setting changes for the owner to review; never applied automatically."},
        {"trade_plan", "An ai_trader hold core's own new plans: up to 5 {ticker, entry_low, entry_high, stop, targets [1-4 prices, rising], entry_by YYYY-MM-DD, max_hold YYYY-MM-DD, reason} with stop < entry_low <= entry_high < the first target and entry_by from today, before max_hold. The trader sizes and places them with the hold settings' limits; a plan lives until its stop, last target or max hold."},
    };
    return r;
}

// agent_config(the hold settings' "agent"): the SIP agent's defaults, the deadlines merged over the hold defaults
inline J agent_config(const J &a) {
    J cfg = agent::DEFAULT_AGENT();
    if(a.is_object()) for(auto it = a.begin(); it != a.end(); ++it) cfg[it.key()] = it.value();
    J dl = DEFAULT_DEADLINES();
    const J &own = get(cfg, "deadlines");
    if(py_truthy(own) && own.is_object()) for(auto it = own.begin(); it != own.end(); ++it) dl[it.key()] = it.value();
    cfg["deadlines"] = dl;
    return cfg;
}

inline std::string day_dir(const std::string &root, const std::string &model, const std::string &day) {
    return agent::py_path(root + "/agent/hold_" + model + "/" + day);
}
inline std::string decision_path(const std::string &root, const std::string &model, const std::string &day, const std::string &point, const std::string &key) {
    if(!has(POINTS(), point)) throw std::invalid_argument(point);
    return day_dir(root, model, day) + "/" + point + "_" + key + ".json";
}

inline std::string fmt_g(double x) { return agent::fmt_g(x); }
inline std::string str_of(const J &v) {
    if(v.is_boolean()) return v.get<bool>() ? "True" : "False";
    if(v.is_null()) return "None";
    return py_str(v);
}
// Python's str of a JSON value cut to n code points; '' for a falsy one (str(x or '')[:n])
inline std::string reason_of(const J &v, size_t n) { return py_truthy(v) ? agent::cp_slice(str_of(v), n) : std::string(); }

inline std::string ticker_of(const J &t) {
    std::string s = upper(agent::py_strip_text(str_of(t)));
    static const std::regex re(R"(^[A-Z0-9][A-Z0-9.\-]{0,9}$)");
    if(!std::regex_match(s, re)) throw DecisionError("bad ticker " + pyjson::py_repr(s));
    return s;
}
inline double num_of(const J &v, const std::string &what) {
    if(v.is_boolean() || !v.is_number() || !std::isfinite(v.get<double>())) throw DecisionError(what + " must be a number");
    return v.get<double>();
}
// date.fromisoformat(text): YYYY-MM-DD or YYYYMMDD -> the ISO day, else Python's ValueError text
inline std::string iso_date(const std::string &s) {
    static const std::regex a(R"(^(\d{4})-(\d{2})-(\d{2})$)"), b(R"(^(\d{4})(\d{2})(\d{2})$)");
    std::smatch m;
    if(!std::regex_match(s, m, a) && !std::regex_match(s, m, b)) throw DecisionError("Invalid isoformat string: " + pyjson::py_repr(s));
    int y = std::stoi(m[1]), mo = std::stoi(m[2]), d = std::stoi(m[3]);
    if(y < 1) throw DecisionError("year 0 is out of range");
    if(mo < 1 || mo > 12) throw DecisionError("month must be in 1..12");
    static const int md[] = {31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31};
    int lim = md[mo - 1] + (mo == 2 && ((y % 4 == 0 && y % 100 != 0) || y % 400 == 0) ? 1 : 0);
    if(d < 1 || d > lim) throw DecisionError("day is out of range for month");
    char out[16];
    std::snprintf(out, sizeof out, "%04d-%02d-%02d", y, mo, d);
    return out;
}

// limits: {"tickers": [the plans' tickers], "plans": {T: {"stop", "targets", "max_hold" (ISO day or null), "last"}}}
inline J limits_for(const std::vector<J> &plans, const J &book, const J &prices = J::object()) {
    J tickers = J::array(), per = J::object();
    std::set<std::string> seen;
    for(const auto &p : plans) {
        std::string t = upper(py_str(p["product"]));
        if(seen.insert(t).second) tickers.push_back(t);
        J row = J::object();
        row["stop"] = fnum(p.contains("current_stop") ? p["current_stop"] : p["stop"], "stop");
        J tg = J::array();
        if(p.contains("targets") && p["targets"].is_array()) for(auto &x : p["targets"]) tg.push_back(fnum(x["price"], "price"));
        row["targets"] = tg;
        row["max_hold"] = p.contains("max_hold") && py_truthy(p["max_hold"]) ? J(py_str(p["max_hold"]).substr(0, 10)) : J();
        J last = prices.is_object() && prices.contains(t) && py_truthy(prices[t]) ? prices[t] : J();
        if(!py_truthy(last)) {
            const J &meta = get(p, "meta");
            last = meta.is_object() ? get(meta, "last_price") : J();
        }
        row["last"] = last;
        per[t] = row;
    }
    if(book.contains("positions"))
        for(auto &v : book["positions"]) {
            std::string t = upper(py_str(v["ticker"]));
            if(per.contains(t)) per[t]["stop"] = std::max(fnum(per[t]["stop"], "stop"), fnum(v["stop"], "stop"));
        }
    return J{{"tickers", tickers}, {"plans", per}};
}

// validate: (the decision as the trader applies it, notes on what was clamped or ignored); DecisionError when refused
inline std::pair<J, std::vector<std::string>> validate(const std::string &point, const J &doc, const std::string &day, const std::string &model, const J &limits) {
    const agent::Spec &spec = schema(point);
    if(!doc.is_object()) throw DecisionError("not a JSON object");
    for(const auto &kv : spec.required) {
        if(!doc.contains(kv.first)) throw DecisionError("missing " + kv.first);
        if(!agent::is_kind(doc.at(kv.first), kv.second)) throw DecisionError(kv.first + " must be " + agent::kind_name(kv.second));
    }
    for(const auto &kv : spec.optional)
        if(doc.contains(kv.first) && !agent::is_kind(doc.at(kv.first), kv.second)) throw DecisionError(kv.first + " must be " + agent::kind_name(kv.second));
    std::vector<std::string> unknown;
    for(auto it = doc.begin(); it != doc.end(); ++it) {
        bool known = false;
        for(auto &kv : spec.required) known = known || kv.first == it.key();
        for(auto &kv : spec.optional) known = known || kv.first == it.key();
        if(!known) unknown.push_back(it.key());
    }
    std::sort(unknown.begin(), unknown.end());
    if(!unknown.empty()) throw DecisionError("unknown keys " + agent::repr_list(unknown, false));
    if(py_str(doc["schema"]) != "hold_" + point + "/1") throw DecisionError("schema must be hold_" + point + "/1");
    if(py_str(doc["day"]) != day) throw DecisionError("day " + py_str(doc["day"]) + " is not " + day);
    if(py_str(doc["model"]) != model) throw DecisionError("model " + pyjson::py_repr(py_str(doc["model"])) + " is not " + model);
    if(py_str(doc["side"]) != "long") throw DecisionError("side " + pyjson::py_repr(py_str(doc["side"])) + " is not one of ('long',)");
    J out = J::object();
    out["side"] = doc["side"];
    out["reason"] = reason_of(get(doc, "reason"), 500);
    std::vector<std::string> notes;
    std::set<std::string> listed;
    if(limits.contains("tickers")) for(auto &t : limits["tickers"]) listed.insert(upper(py_str(t)));
    const J &plans = get(limits, "plans");
    auto known = [&](const std::string &t) {
        if(!listed.empty() && !listed.count(t)) { notes.push_back(t + ": not one of the plans, ignored"); return false; }
        return true;
    };
    if(point == "pick_review") {
        J drop = J::object();
        if(doc.contains("drop") && py_truthy(doc["drop"]))
            for(auto &d : doc["drop"]) {
                if(!d.is_object() || !d.contains("ticker")) throw DecisionError("drop items are {\"ticker\", \"reason\"}");
                std::string t = ticker_of(d["ticker"]);
                if(known(t)) drop[t] = py_truthy(get(d, "reason")) ? agent::cp_slice(str_of(d["reason"]), 200) : std::string("agent: dropped");
            }
        J keep = J::array();
        for(auto &x : doc["keep"]) {
            std::string t = ticker_of(x);
            if(known(t) && !drop.contains(t)) keep.push_back(t);
        }
        out["keep"] = keep;
        out["drop"] = drop;
    } else if(point == "entry_review") {
        J tk = J::object();
        for(auto it = doc["tickers"].begin(); it != doc["tickers"].end(); ++it) {
            std::string t = ticker_of(J(it.key()));
            const J &v = *it;
            bool ok = v.is_object();
            if(ok) for(auto k = v.begin(); k != v.end(); ++k) if(k.key() != "hold" && k.key() != "size_factor" && k.key() != "reason") ok = false;
            if(!ok) throw DecisionError(t + ": takes hold, size_factor, reason");
            if(!known(t)) continue;
            J hold = v.contains("hold") ? v["hold"] : J(false);
            if(!hold.is_boolean()) throw DecisionError(t + ": hold must be true or false");
            double f = num_of(v.contains("size_factor") ? v["size_factor"] : J(1.0), t + " size_factor");
            double g = std::min(std::max(f, agent::SIZE_LO), agent::SIZE_HI);
            if(g != f) notes.push_back(t + ": size_factor " + fmt_g(f) + " clamped to " + fmt_g(g));
            tk[t] = J{{"hold", hold}, {"size_factor", g}, {"reason", reason_of(get(v, "reason"), 200)}};
        }
        out["tickers"] = tk;
    } else if(point == "warning_review") {
        J tk = J::object();
        for(auto it = doc["tickers"].begin(); it != doc["tickers"].end(); ++it) {
            std::string t = ticker_of(J(it.key()));
            const J &v = *it;
            bool ok = v.is_object() && v.contains("act") && v["act"].is_string();
            std::string act = ok ? v["act"].get<std::string>() : "";
            ok = ok && (act == "sell" || act == "trim" || act == "none");
            if(ok) for(auto k = v.begin(); k != v.end(); ++k) if(k.key() != "act" && k.key() != "reason") ok = false;
            if(!ok) throw DecisionError(t + ": {\"act\": sell|trim|none, \"reason\"}");
            if(known(t)) tk[t] = J{{"act", act}, {"reason", reason_of(get(v, "reason"), 200)}};
        }
        out["tickers"] = tk;
    } else if(point == "plan_adjust") {
        J tk = J::object();
        for(auto it = doc["tickers"].begin(); it != doc["tickers"].end(); ++it) {
            std::string t = ticker_of(J(it.key()));
            const J &v = *it;
            bool ok = v.is_object();
            if(ok) for(auto k = v.begin(); k != v.end(); ++k)
                if(k.key() != "stop" && k.key() != "targets" && k.key() != "max_hold" && k.key() != "reason") ok = false;
            if(!ok) throw DecisionError(t + ": takes stop, targets, max_hold, reason");
            if(!known(t)) continue;
            J p = plans.is_object() && plans.contains(t) && py_truthy(plans[t]) ? plans[t] : J::object();
            J adj = J::object();
            adj["reason"] = reason_of(get(v, "reason"), 200);
            if(v.contains("stop")) {
                double s = num_of(v["stop"], t + " stop");
                const J &cur = get(p, "stop"), &last = get(p, "last");
                if(!cur.is_null() && s <= fnum(cur, "stop")) notes.push_back(t + ": stop " + fmt_g(s) + " not above the current " + fmt_g(fnum(cur, "stop")) + ", ignored (never widened)");
                else if(!last.is_null() && s >= fnum(last, "last")) notes.push_back(t + ": stop " + fmt_g(s) + " at or over the last price " + fmt_g(fnum(last, "last")) + ", ignored");
                else adj["stop"] = s;
            }
            if(v.contains("targets")) {
                if(!v["targets"].is_array()) throw DecisionError(t + ": targets must be a list of prices");
                std::vector<double> want;
                for(auto &x : v["targets"]) want.push_back(num_of(x, t + " target"));
                std::vector<double> have;
                if(p.contains("targets") && py_truthy(p["targets"])) for(auto &x : p["targets"]) have.push_back(fnum(x, "target"));
                J tg = J::array();
                for(size_t i = 0; i < want.size(); i++) {
                    double x = want[i];
                    if(i < have.size() && x > have[i]) {
                        notes.push_back(t + ": Sell " + std::to_string(i + 1) + " " + fmt_g(x) + " over the plan's " + fmt_g(have[i]) + ", kept at the plan's");
                        x = have[i];
                    }
                    if(have.empty() || i < have.size()) tg.push_back(x);
                }
                adj["targets"] = tg;
            }
            if(v.contains("max_hold")) {
                std::string mh;
                try { mh = iso_date(str_of(v["max_hold"])); }
                catch(const DecisionError &e) { throw DecisionError(t + ": max_hold " + e.what()); }
                const J &cur = get(p, "max_hold");
                if(!cur.is_null() && mh >= py_str(cur)) notes.push_back(t + ": max_hold " + mh + " not before the plan's " + py_str(cur) + ", ignored");
                else adj["max_hold"] = mh;
            }
            tk[t] = adj;
        }
        out["tickers"] = tk;
    } else if(point == "trade_plan") {
        J entries = J::array();
        std::set<std::string> seen;
        for(auto &e : doc["entries"]) {
            if(!e.is_object() || !e.contains("ticker"))
                throw DecisionError("entries are {\"ticker\", \"entry_low\", \"entry_high\", \"stop\", \"targets\", \"entry_by\", \"max_hold\", \"reason\"}");
            std::string t = ticker_of(e["ticker"]);
            double lo = 0, hi = 0, stop = 0;
            std::vector<double> targets;
            std::string by, mh;
            try {
                lo = num_of(get(e, "entry_low"), "entry_low");
                hi = num_of(get(e, "entry_high"), "entry_high");
                stop = num_of(get(e, "stop"), "stop");
                const J &tg = get(e, "targets");
                if(!tg.is_array() || tg.size() < 1 || tg.size() > TRADE_PLAN_TARGETS)
                    throw DecisionError("targets must be 1-" + std::to_string(TRADE_PLAN_TARGETS) + " prices");
                for(auto &x : tg) targets.push_back(num_of(x, "a target"));
                bool rising = true;
                for(size_t i = 1; i < targets.size(); i++) if(targets[i] <= targets[i - 1]) rising = false;
                if(!(0 < stop && stop < lo && lo <= hi && hi < targets[0]) || !rising)
                    throw DecisionError("needs 0 < stop < entry_low <= entry_high < targets, rising");
                by = iso_date(str_of(get(e, "entry_by")));
                mh = iso_date(str_of(get(e, "max_hold")));
                if(!(day <= by && by < mh)) throw DecisionError("needs today <= entry_by < max_hold");
            } catch(const DecisionError &err) {
                notes.push_back(t + " left out: " + err.what());        // the rest of the plan stands
                continue;
            }
            if(seen.count(t)) { notes.push_back(t + " listed twice, the first kept"); continue; }
            if(entries.size() >= TRADE_PLAN_MAX) { notes.push_back("more than " + std::to_string(TRADE_PLAN_MAX) + " entries, " + t + " left out"); continue; }
            seen.insert(t);
            J tj = J::array();
            for(double x : targets) tj.push_back(x);
            J ent{{"ticker", t}, {"entry_low", lo}, {"entry_high", hi}, {"stop", stop}, {"targets", tj},
                  {"entry_by", by}, {"max_hold", mh}, {"reason", reason_of(get(e, "reason"), 300)}};
            // personal 12/07 (no limits for the AI traders in virtual): the agent may size an entry itself, "shares" or
            // "dollars" (a positive number); without either the trader's plan_dollars sizes it as before
            for(const char *k : {"shares", "dollars"}) {
                const J &v = get(e, k);
                double cap = std::string(k) == "shares" ? 1e9 : 1e12;      // review 12/10 L3: bounded
                if(v.is_number() && v.get<double>() > 0 && v.get<double>() <= cap) ent[k] = v.get<double>();
                else if(!v.is_null()) notes.push_back(t + ": " + k + " is not a positive number, ignored");
            }
            entries.push_back(ent);
        }
        out["entries"] = entries;
        for(const char *k : {"settings", "playbook", "screener_suggestions"}) if(doc.contains(k)) out[k] = doc[k];   // personal 11/27: the blank slate
    } else {
        J props = J::array();
        for(auto &pr : doc["proposals"]) {
            if(!pr.is_object() || !pr.contains("setting")) throw DecisionError("proposals are {\"setting\", \"value\", \"reason\"}");
            props.push_back(J{{"setting", agent::cp_slice(str_of(pr["setting"]), 80)}, {"value", get(pr, "value")}, {"reason", reason_of(get(pr, "reason"), 300)}});
        }
        out["proposals"] = props;
    }
    return {out, notes};
}

inline long long us_of(double secs) { return (long long)std::llround(secs * 1e6); }

// the "created" time of the context file the decision names (any trouble: none)
inline std::optional<long long> context_time(const std::string &root, const std::string &model, const std::string &day, const J &doc) {
    const J &name = doc.is_object() ? get(doc, "context") : J();
    if(!py_truthy(name)) return std::nullopt;
    try {
        J c = pyjson::read_json(day_dir(root, model, day) + "/" + fs::path(py_str(name)).filename().string());
        if(!c.is_object() || !c.contains("created") || !c["created"].is_string()) return std::nullopt;
        return agent::naive_us(c["created"].get<std::string>());
    } catch(const std::exception &) { return std::nullopt; }
}

// the decision at a point, or the fallback (no change) with the reason; now: naive US Eastern microseconds
inline Decision read(const std::string &root, const std::string &model, const std::string &point, const std::string &key, long long now,
                     const J &cfg, const J &limits) {
    std::string day = agent::day_of_us(now);
    std::string path = decision_path(root, model, day, point, key);
    std::error_code ec;
    if(!fs::exists(path, ec)) return Decision{point, key, "fallback", "missing", J(), {}, path};
    J value;
    std::vector<std::string> notes;
    J doc;
    try {
        doc = pyjson::read_json(path);
        auto v = validate(point, doc, day, model, limits);
        value = v.first;
        notes = v.second;
    } catch(const pyjson::PyError &e) {
        return Decision{point, key, "fallback", std::string("invalid: ") + e.what(), J(), {}, path};
    } catch(const DecisionError &e) {
        return Decision{point, key, "fallback", std::string("invalid: ") + e.what(), J(), {}, path};
    }
    long long written = agent::mtime_us(path).value_or(now);
    auto created = context_time(root, model, day, doc);
    const J &dls = get(cfg, "deadlines");
    J deadline = dls.is_object() && dls.contains(point) ? dls.at(point) : DEFAULT_DEADLINES().at(point);
    if(created) {
        double secs = double(written - *created) / 1e6;
        if(secs > double(agent::numv(deadline)))
            return Decision{point, key, "fallback", "late: " + std::to_string((long long)secs) + "s after its context, deadline " + py_str(deadline) + "s", J(), {}, path};
    }
    if(point == "warning_review" && double(now - written) / 1e6 > WARNING_MAX_AGE_MIN * 60)
        return Decision{point, key, "fallback", "stale: older than 120 min", J(), {}, path};
    return Decision{point, key, "applied", "valid", value, notes, path};
}

inline std::vector<std::string> keys(const std::string &root, const std::string &model, const std::string &day, const std::string &point) {
    std::vector<std::string> out;
    std::string folder = day_dir(root, model, day), pre = point + "_";
    std::error_code ec;
    if(!fs::is_directory(folder, ec)) return out;
    for(auto it = fs::directory_iterator(folder, ec); !ec && it != fs::directory_iterator(); it.increment(ec)) {
        std::string n = it->path().filename().string();
        if(n.size() >= pre.size() + 5 && n.compare(0, pre.size(), pre) == 0 && n.compare(n.size() - 5, 5, ".json") == 0)
            out.push_back(n.substr(pre.size(), n.size() - pre.size() - 5));
    }
    std::sort(out.begin(), out.end());
    return out;
}

// decisions.jsonl: a decision's outcome once (the same point, key, status, reason and path once in the last 300 lines)
inline void log_decision(const std::string &root, const std::string &model, long long now, const Decision &d) {
    std::string path = day_dir(root, model, agent::day_of_us(now)) + "/decisions.jsonl";
    J rec = d.record();
    rec["time"] = agent::iso_us(now, true);
    rec["model"] = model;
    try {
        std::error_code ec;
        if(fs::exists(path, ec)) {
            auto lines = agent::split_lines(pyjson::read_bytes(path));
            size_t from = lines.size() > 300 ? lines.size() - 300 : 0;
            for(size_t i = from; i < lines.size(); i++) {
                J old = pyjson::loads(lines[i]);
                bool same = old.is_object();
                for(const char *k : {"point", "key", "status", "why", "path"}) same = same && py_eq(get(old, k), rec.at(k));
                if(same) return;
            }
        }
        fs::create_directories(fs::path(path).parent_path(), ec);
        std::ofstream f(path, std::ios::app | std::ios::binary);
        f << dumps_compact(rec) << "\n";
    } catch(const std::exception &e) {
        agent::warn("decision log " + path + ": " + e.what());
    }
}

// every valid decision for the trader now: pick reviews and plan adjustments of the last 7 days still hold, entry
// reviews are today's, warning reviews today's; each one read today is logged
// An ai_trader hold core's plans (agent.own_trades, hold_agent.py own_plans): every valid trade plan of the last
// TRADE_PLAN_DAYS days as plan book entries; a plan stays until the trader closes it
inline std::vector<J> own_plans(const std::string &root, const std::string &model, double now_s, const J &cfg) {
    std::vector<J> out;
    std::string folder = agent::py_path(root + "/agent/hold_" + model);
    std::error_code ec;
    if(!fs::is_directory(folder, ec)) return out;
    long long today = virt::day_of(now_s);
    std::string first = virt::date_s(today - TRADE_PLAN_DAYS), todays = virt::date_s(today);
    std::string now_iso = agent::iso_us(us_of(now_s), true);
    // the agent off or killed (agent/KILL): no new buys from then on (each plan's buy-by ends there), held plans stay
    bool off = !py_truthy(get(cfg, "enabled"));
    std::string stop_at;
    if(!off && !agent::killed(root).empty()) {
        auto kt = agent::mtime_us(agent::kill_path(root));
        stop_at = kt ? agent::iso_us(*kt, true) : now_iso;
    }
    std::vector<std::string> subs;
    for(auto it = fs::directory_iterator(folder, ec); !ec && it != fs::directory_iterator(); it.increment(ec))
        if(it->is_directory(ec)) subs.push_back(it->path().filename().string());
    std::sort(subs.begin(), subs.end());
    static const std::regex dayre(R"(^\d{4}-\d{2}-\d{2}$)");
    for(const auto &sub : subs) {
        if(!std::regex_match(sub, dayre)) continue;
        try { if(iso_date(sub) != sub) continue; } catch(const DecisionError &) { continue; }
        if(sub < first || sub > todays) continue;
        long long d = today;
        for(long long k = today; k >= today - TRADE_PLAN_DAYS - 1; k--) if(virt::date_s(k) == sub) { d = k; break; }
        for(const auto &key : keys(root, model, sub, "trade_plan")) {
            Decision dec = read(root, model, "trade_plan", key, us_of(virt::at(d, 23 * 3600 + 59 * 60)), cfg, J::object());
            if(dec.status != "applied") continue;
            auto mt = agent::mtime_us(dec.path);
            if(!mt) continue;
            std::string issued = agent::iso_us(*mt, true);
            if(issued > now_iso) continue;
            for(auto &e : dec.value["entries"]) {
                size_t n = e["targets"].size();
                J tg = J::array();
                for(size_t i = 1; i <= n; i++)
                    tg.push_back(J{{"label", "Sell " + std::to_string(i)}, {"price", e["targets"][i - 1]}, {"part", 1.0 / double(n - i + 1)}});
                std::string t = e["ticker"].get<std::string>();
                std::string entry_by = off ? issued : e["entry_by"].get<std::string>() + "T16:00:00";
                if(!stop_at.empty() && stop_at < entry_by) entry_by = stop_at;
                out.push_back(J{{"id", "ai-" + model + "-" + t + "-" + key}, {"model", model}, {"product", t}, {"issued", issued},
                                {"score", 100.0}, {"rating", "BUY"}, {"reasons", e["reason"]}, {"entry_low", e["entry_low"]},
                                {"entry_high", e["entry_high"]}, {"entry_by", entry_by},
                                {"entry_weight", 1.0}, {"adds", J::array()}, {"stop", e["stop"]}, {"stop_rule", "low"}, {"targets", tg},
                                {"max_hold", e["max_hold"].get<std::string>() + "T16:00:00"}, {"breakeven_after", 1}, {"status", "OPEN"},
                                {"source", "ai_trader"}});
                for(const char *k : {"shares", "dollars"}) if(e.contains(k)) out.back()["ai_" + std::string(k)] = e[k];
            }
        }
    }
    return out;
}

inline holdtr::Controls controls(const std::string &root, const std::string &model, double now_s, const J &cfg, const J &limits) {
    holdtr::Controls c;
    long long now = us_of(now_s);
    long long today = virt::day_of(now_s);
    std::vector<Decision> decisions;
    for(int back = 7; back >= 0; back--) {
        long long d = today - back;
        std::string ds = virt::date_s(d);
        for(const char *point : {"pick_review", "plan_adjust"}) {
            for(const auto &key : keys(root, model, ds, point)) {
                Decision dec = read(root, model, point, key, us_of(virt::at(d, 23 * 3600 + 59 * 60)), cfg, limits);
                if(back == 0) decisions.push_back(dec);
                if(dec.status != "applied") continue;
                if(std::string(point) == "pick_review") {
                    for(auto it = dec.value["drop"].begin(); it != dec.value["drop"].end(); ++it) c.drop[it.key()] = py_str(*it);
                } else {
                    for(auto it = dec.value["tickers"].begin(); it != dec.value["tickers"].end(); ++it) {
                        const std::string &t = it.key();
                        const J &a = *it;
                        if(a.contains("stop")) {
                            double s = a["stop"].get<double>();
                            c.stops[t] = c.stops.count(t) ? std::max(s, c.stops[t]) : s;
                        }
                        if(a.contains("targets")) {
                            std::vector<double> nt;
                            for(auto &x : a["targets"]) nt.push_back(x.get<double>());
                            if(c.targets.count(t) && !c.targets[t].empty()) {
                                std::vector<double> m;
                                for(size_t i = 0; i < std::min(nt.size(), c.targets[t].size()); i++) m.push_back(std::min(nt[i], c.targets[t][i]));
                                c.targets[t] = m;
                            } else c.targets[t] = nt;
                        }
                        if(a.contains("max_hold")) {
                            std::string mh = py_str(a["max_hold"]);
                            c.max_hold[t] = c.max_hold.count(t) ? std::min(mh, c.max_hold[t]) : mh;
                        }
                    }
                }
            }
        }
    }
    std::string ds = virt::date_s(today);
    for(const auto &key : keys(root, model, ds, "entry_review")) {
        Decision dec = read(root, model, "entry_review", key, now, cfg, limits);
        decisions.push_back(dec);
        if(dec.status != "applied") continue;
        for(auto it = dec.value["tickers"].begin(); it != dec.value["tickers"].end(); ++it) {
            const J &v = *it;
            if(v["hold"].get<bool>()) c.hold[it.key()] = py_truthy(v["reason"]) ? py_str(v["reason"]) : "agent: held back today";
            double f = v["size_factor"].get<double>();
            c.sizes[it.key()] = std::min(f, c.sizes.count(it.key()) ? c.sizes[it.key()] : 1.0);
        }
    }
    for(const auto &key : keys(root, model, ds, "warning_review")) {
        Decision dec = read(root, model, "warning_review", key, now, cfg, limits);
        decisions.push_back(dec);
        if(dec.status != "applied") continue;
        for(auto it = dec.value["tickers"].begin(); it != dec.value["tickers"].end(); ++it) {
            std::string act = py_str((*it)["act"]);
            if(act != "sell" && act != "trim") continue;
            auto prev = c.acts.find(it.key());
            if(prev == c.acts.end() || prev->second[0] == "trim")
                c.acts[it.key()] = {act, py_truthy((*it)["reason"]) ? py_str((*it)["reason"]) : "agent: " + act, key};
        }
    }
    for(const auto &d : decisions) {
        log_decision(root, model, now, d);
        c.decisions.push_back(d.record());
    }
    return c;
}

// ---- the context the agent decides from (small, secret-free)
inline J build_context(const std::string &model, const std::string &point, double now_s, const std::vector<J> &plans, const J &book) {
    auto pr = [](const J &p) {
        J r = J::object();
        r["plan_id"] = p["id"]; r["ticker"] = p["product"]; r["issued"] = p["issued"]; r["status"] = get(p, "status");
        r["score"] = get(p, "score"); r["rating"] = get(p, "rating"); r["reasons"] = get(p, "reasons");
        r["entry_low"] = p["entry_low"]; r["entry_high"] = p["entry_high"]; r["entry_by"] = p["entry_by"];
        J adds = J::array();
        if(py_truthy(get(p, "adds"))) for(auto &a : p["adds"]) adds.push_back(a["price"]);
        r["adds"] = adds;
        r["stop"] = p.contains("current_stop") ? p["current_stop"] : p["stop"];
        J tg = J::array();
        if(py_truthy(get(p, "targets"))) for(auto &t : p["targets"]) tg.push_back(t["price"]);
        r["targets"] = tg;
        r["max_hold"] = get(p, "max_hold");
        J w = J::object();
        if(py_truthy(get(p, "warnings"))) for(auto it = p["warnings"].begin(); it != p["warnings"].end(); ++it)
            w[it.key()] = J{{"level", get(*it, "level")}, {"text", get(*it, "text")}, {"since", get(*it, "since")}};
        r["warnings"] = w;
        const J &meta = get(p, "meta");
        r["last_price"] = py_truthy(meta) && meta.is_object() ? get(meta, "last_price") : J();
        return r;
    };
    std::set<std::string> held;
    J positions = J::array();
    if(py_truthy(get(book, "positions")))
        for(auto &v : book["positions"]) {
            held.insert(py_str(v["plan_id"]));
            positions.push_back(J{{"ticker", v["ticker"]}, {"plan_id", v["plan_id"]}, {"status", v["status"]}, {"shares", v["shares"]},
                                  {"cost", v["cost"]}, {"stop", v["stop"]}, {"targets_sold", v.contains("targets_sold") ? v["targets_sold"] : J::array()}});
        }
    J active = J::array();
    for(const auto &p : plans) {
        std::string st = py_str(get(p, "status"));
        if(st != "WAITING" && st != "OPEN") continue;
        if(point == "pick_review" && held.count(py_str(p["id"]))) continue;
        active.push_back(pr(p));
    }
    long long now = us_of(now_s);
    std::string key = has(STAMPED(), point) ? agent::stamp_of_us(now) : agent::day_of_us(now);
    return J{{"key", key}, {"model", model}, {"now", agent::iso_us(now, true)}, {"plans", active}, {"positions", positions}};
}

inline std::string write_context(const std::string &root, const std::string &model, const std::string &point, double now_s, const J &payload, const J &cfg) {
    long long now = us_of(now_s);
    std::string day = agent::day_of_us(now), name = "context_" + point + "_" + agent::stamp_of_us(now) + ".json";
    const J &dls = get(cfg, "deadlines");
    J ds = J::object();
    const agent::Spec &spec = schema(point);
    for(const auto &kv : spec.required) ds[kv.first] = agent::kind_name(kv.second);
    ds["schema"] = "hold_" + point + "/1";
    J opt = J::object();
    for(const auto &kv : spec.optional) opt[kv.first] = agent::kind_name(kv.second);
    ds["optional"] = opt;
    J doc = J::object();
    doc["side"] = "long"; doc["model"] = model; doc["point"] = point; doc["created"] = agent::iso_us(now, true); doc["day"] = day;
    doc["context_file"] = name;
    doc["deadline_sec"] = dls.is_object() && dls.contains(point) ? dls.at(point) : DEFAULT_DEADLINES().at(point);
    doc["decision_file"] = decision_path(root, model, day, point, py_str(payload["key"]));
    doc["decision_schema"] = ds;
    doc["rules"] = RULES().at(point);
    for(auto it = payload.begin(); it != payload.end(); ++it) doc[it.key()] = it.value();
    return agent::atomic_json(day_dir(root, model, day) + "/" + name, doc);
}

}  // namespace hold_agent
}  // namespace otr

#endif
