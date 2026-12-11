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

// macro_parity: the C++ macro events code on recorded cases, for automate/tests/run_osa_macro_tests.sh (the same
// cases go through osa_public's Python in automate/tests/macro/dev_macro.py; the two outputs must be byte-equal).
//
//   osa_macro_parity CASES.json WORK_DIR > out.jsonl
//
// One JSON line per case: {"case": name, "out": ...}. Ops: scale, reading, windows, for_run, run_record, validate,
// build, reaction, gate_validate, gate_entry, gate_exit, trader (a sequence of the trader's macro calls on a scratch
// ledger with stand-in order actions: ledger and shadow file bytes), hold (the TAM / FAM advice). The trader op uses
// cpp/osa_trader/macro_gate.h's Rule, the code the trader runs.

#include <fstream>
#include <iostream>
#include <sstream>

#include "../osa_hold/hold_macro.h"
#include "../osa_trader/macro_gate.h"
#include "../osa_trader/settings_defaults.h"

namespace mc = osa_macro;
namespace mg = otr::macro_gate;
namespace hm = osa_hold_macro;
using mc::J;
namespace fs = std::filesystem;

static J opt_j(mc::OptI v) { return v ? J(*v) : J(); }
static J reading_j(const mc::Reading &r) {
    return J{{"event", r.event}, {"kind", r.kind}, {"step", opt_j(r.step)}, {"basis", r.basis}, {"confidence", r.confidence}, {"data_step", r.data_step},
             {"reaction_step", r.reaction_step}, {"reaction_score", r.reaction_score}, {"label", r.label()}, {"name", r.name()}, {"text", r.text()}};
}
static J window_j(const mc::Window &w) {
    J evs = J::array();
    for(auto &e : w.evs) evs.push_back(e.id());
    return J{{"group", w.group}, {"start", w.start.iso_seconds()}, {"end", w.end.iso_seconds()}, {"first", w.first.iso_seconds()},
             {"last", w.last.iso_seconds()}, {"tag", w.tag()}, {"events", evs}};
}
static J settings_of(const J &over) {
    J s;
    reg::loads(otr::settings::DEFAULTS_JSON, s);
    if(over.is_object()) for(auto it = over.begin(); it != over.end(); ++it) s[it.key()] = it.value();
    return s;
}
static std::string slurp(const std::string &p) {
    std::ifstream f(p, std::ios::binary);
    std::stringstream ss;
    ss << f.rdbuf();
    return ss.str();
}
static mc::Opt optd(const J &v) { return v.is_null() ? mc::Opt() : mc::Opt(reg::to_float(v, "n")); }

static J run_case(const J &c, const std::string &work) {
    std::string op = c.at("op");
    J cal = mc::get_or(c, "cal", J::object()), rd = mc::get_or(c, "readings", J::object());
    if(op == "scale") {
        J out = J::object();
        out["cpi"] = J::array();
        for(auto &x : c.at("cpi")) out["cpi"].push_back(opt_j(mc::cpi_step(x[0], x[1])));
        out["fomc"] = J::array();
        for(auto &x : c.at("fomc")) out["fomc"].push_back(opt_j(mc::fomc_step(x[0], x[1], 5.0, 15.0, x.size() > 2 ? x[2] : J())));
        out["reaction"] = J::array();
        for(auto &m : c.at("reaction")) { auto r = mc::reaction_step(m); out["reaction"].push_back(J::array({r.step, r.score, r.confidence})); }
        out["names"] = J::array();
        for(auto &n : c.at("names")) out["names"].push_back(opt_j(mc::step_from_name(mc::py_str(n))));
        return out;
    }
    if(op == "reading") return reading_j(mc::reading(mc::day_num(c.at("day")), c.at("event"), rd, cal));
    if(op == "windows") {
        J out = J::array();
        for(auto &w : mc::windows(mc::day_num(c.at("day")), c.at("types"), c.at("before").get<double>(), c.at("after").get<double>(),
                                  {{"FOMC", c.at("fomc_after").get<double>()}}, cal))
            out.push_back(window_j(w));
        return out;
    }
    if(op == "for_run") return mc::for_run(mc::parse_when(c.at("now")), c.at("types"), cal, &rd);
    if(op == "run_record") return mc::run_record(mc::parse_when(c.at("now")), c.at("list_events"), c.at("pre_score_factor"));
    if(op == "validate") {
        auto v = mc::validate(c.at("doc"));
        J a = J::array(), b = J::array();
        for(auto &x : v.first) a.push_back(x);
        for(auto &x : v.second) b.push_back(x);
        J evs = c.at("doc").is_object() ? J::array() : J();
        if(c.at("doc").is_object()) for(auto &e : mc::all_events(c.at("doc"))) evs.push_back(J{{"id", e.id()}, {"time", e.time}, {"group", e.group}, {"kind", e.kind}, {"enabled", e.enabled}});
        return J{{"errors", a}, {"warnings", b}, {"events", evs}};
    }
    if(op == "build") return mc::build(mc::parse_when(c.at("now")), cal, rd, 400);
    if(op == "reaction") return mc::reaction_of(c.at("rows"), mc::parse_when(c.at("at")));
    if(op == "gate_validate") {
        J out = J::array();
        for(auto &o : c.at("cases")) {
            std::string why;
            try { why = mg::validate(settings_of(o), "f: "); } catch(const std::exception &e) { why = std::string("ERROR ") + e.what(); }
            out.push_back(why);
        }
        return out;
    }
    if(op == "gate_entry" || op == "gate_exit") {
        J s = settings_of(c.at("settings"));
        mg::MacroDay md(s, c.at("day"), &cal, &rd);
        J out = J{{"error", md.error}, {"windows", J::array()}, {"results", J::array()}};
        for(auto &w : md.windows) out["windows"].push_back(window_j(w));
        for(auto &q : c.at("queries")) {
            mc::When now = mc::parse_when(q.at("now"));
            if(op == "gate_entry") {
                J row = mc::get_or(q, "row", J());
                mg::Decision d = md.entry(now, row.is_null() ? nullptr : &row, mc::py_str(mc::get_or(q, "ticker", J(""))));
                const mc::Window *cw = md.cancel_due(now);
                out["results"].push_back(J{{"now", q.at("now")}, {"record", d.record(mc::py_str(mc::get_or(q, "ticker", J(""))), mc::py_str(mc::get_or(q, "mode", J("on"))))},
                                           {"cancel", cw ? J(cw->group) : J()}});
            } else {
                auto x = md.exit(now, reg::to_float(q.at("cost"), "c"), optd(mc::get_or(q, "stop", J())), optd(mc::get_or(q, "last", J())));
                out["results"].push_back(x ? J::array({x->kind, otr::opt_json(x->level), x->why}) : J());
            }
        }
        return out;
    }
    if(op == "trader") {
        std::string dir = work + "/" + mc::py_str(c.at("name"));
        std::string mode_dir = dir + "/trading/alpaca/" + mc::py_str(c.at("mode"));
        std::string ledger_path = mode_dir + "/" + mc::py_str(c.at("day")) + ".jsonl";
        std::string now = c.at("steps")[0].at("now");
        otr::ledger::Writer led(ledger_path, [&]() { return now; });
        J settings = settings_of(c.at("settings"));
        bool extended = false;
        J entries = J::array();
        mg::Host hs;
        hs.settings = [&]() -> const J & { return settings; };
        hs.now = [&]() { return now; };
        hs.day = c.at("day");
        hs.mode_dir = mode_dir;
        hs.extended = [&]() { return extended; };
        hs.ledger = &led;
        hs.open_entry_orders = [&]() { std::vector<J> v; for(auto &o : entries) v.push_back(o); return v; };
        hs.cancel = [&](const std::string &t, const J &o, const std::string &why) {
            led.append("stub_cancel", J{{"ticker", t}, {"client_order_id", o.at("client_order_id")}, {"reason", why}});
        };
        hs.raise_ok = [&](const std::string &t, double level, mc::Opt last, mc::Opt stop) {
            bool ok = last && level < *last;
            led.append("stub_raise_ok", J{{"ticker", t}, {"level", level}, {"last", otr::opt_json(last)}, {"stop", otr::opt_json(stop)}, {"ok", ok}});
            return ok;
        };
        hs.stop_out = [&](const std::string &t, const std::vector<J> &, double last, const std::string &why) {
            led.append("stub_stop_out", J{{"ticker", t}, {"last", last}, {"why", why}});
        };
        hs.follow_stop = [&](const std::vector<J> &ex, double level) {
            for(auto &o : ex)
                if(mc::get(o, "order_type") == J("STOP_LOSS") && (mc::truthy(mc::get(o, "stop_price")) ? reg::to_float(o.at("stop_price"), "s") : 0) < level - 0.005)
                    led.append("stub_replace", J{{"client_order_id", o.at("client_order_id")}, {"stop_price", level}});
        };
        hs.warn = [](const std::string &) {};
        mg::Rule rule(hs);
        J results = J::array();
        for(auto &st : c.at("steps")) {
            now = st.at("now");
            extended = mc::truthy(mc::get(st, "extended"));
            if(st.contains("entries")) entries = st.at("entries");
            std::string kind = st.at("call");
            if(kind == "entry") {
                std::vector<otr::planner::OrderIntent> in;
                for(auto &q : st.at("quantities")) { otr::planner::OrderIntent i; i.ticker = st.at("ticker"); i.quantity = q.get<long long>(); in.push_back(i); }
                auto r = std::make_pair(in, std::string());
                if(rule.mode() != "off") r = rule.entry(st.at("ticker"), st.at("row"), in);     // the trader calls it only then
                J qs = J::array();
                for(auto &i : r.first) qs.push_back(i.quantity);
                results.push_back(J::array({qs, r.second}));
            } else if(kind == "pass") {
                rule.pass();
                results.push_back(nullptr);
            } else {
                std::vector<J> ex;
                for(auto &o : mc::get_or(st, "open_exits", J::array())) ex.push_back(o);
                auto r = rule.exit(st.at("ticker"), reg::to_float(st.at("cost"), "c"), optd(mc::get_or(st, "stop", J())), optd(mc::get_or(st, "last", J())), ex);
                results.push_back(J::array({otr::opt_json(r.first), r.second}));
            }
        }
        return J{{"results", results}, {"ledger", slurp(ledger_path)}, {"shadow", slurp(mg::shadow_path(mode_dir, c.at("day")))}};
    }
    if(op == "hold") {
        J doc = c.at("doc");
        J out = J::object();
        J cfgs = J::array();
        for(auto &m : c.at("configs")) {
            try { cfgs.push_back(hm::config(m)); } catch(const hm::MacroConfigError &e) { cfgs.push_back(std::string("ERROR ") + e.what()); }
        }
        out["configs"] = cfgs;
        J res = J::array();
        for(auto &q : c.at("queries")) {
            J cfg = hm::config(q.at("manifest"));
            mc::When now = mc::parse_when(q.at("now"));
            J row = mc::get_or(q, "row", J::object());
            J g = J::array();
            for(auto &x : hm::groups_of(row)) g.push_back(x);
            res.push_back(J{{"active", hm::active(cfg)}, {"entry", hm::entry_advice(cfg, mc::day_num(q.at("buy_by")), now, row, &doc)},
                            {"hold", hm::hold_advice(cfg, now, row, &doc)}, {"tilt", hm::score_tilt(cfg, now, row, &doc)},
                            {"line", hm::macro_line(now, &doc)}, {"groups", g}});
        }
        out["queries"] = res;
        return out;
    }
    throw std::runtime_error("unknown op " + op);
}

int main(int argc, char **argv) {
    if(argc != 3) { std::fprintf(stderr, "usage: osa_macro_parity CASES.json WORK_DIR\n"); return 64; }
    J doc = otr::pyjson::read_json(argv[1]);
    for(J c : doc.at("cases")) {
        for(const char *k : {"cal", "doc"})                // '@name': the shared calendars[name]
            if(c.contains(k) && c[k].is_string() && c[k].get<std::string>().rfind("@", 0) == 0) c[k] = doc.at("calendars").at(c[k].get<std::string>().substr(1));
        // the case's calendar and readings as the default files (dev_macro.py does the same)
        std::string d = std::string(argv[2]) + "/files/" + mc::py_str(c.at("name"));
        std::error_code ec;
        fs::create_directories(d, ec);
        std::ofstream(d + "/cal.json") << mc::dumps_compact(mc::get_or(c, "cal", J::object()));
        std::ofstream(d + "/readings.json") << mc::dumps_compact(J{{"schema_version", 1}, {"readings", mc::get_or(c, "readings", J::object())}});
        setenv("OSA_MACRO_CALENDAR", (d + "/cal.json").c_str(), 1);
        setenv("OSA_MACRO_READINGS", (d + "/readings.json").c_str(), 1);
        J out;
        try { out = run_case(c, argv[2]); } catch(const std::exception &e) { out = std::string("EXCEPTION ") + e.what(); }
        std::cout << mc::dumps_compact(J{{"case", c.at("name")}, {"out", out}}) << "\n";
    }
    return 0;
}
