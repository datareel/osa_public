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

// osa_news_hot: the news hot list in C++ (port of osa_public's python/osa_news/osa_news hot.py, check.py, bars.py,
// options.py, runners.py, watch.py, facts.py, calibrate.py, reader.py's news_for, the NewsManager hot methods and
// cpp_worker.py; those Python files stay the development versions and the reference).
//
//   osa_news_hot worker                       the news manager's hot list worker (JSON lines on stdin / stdout)
//   osa_news_hot hot [--hours N] [--json] [--refilter [--apply]]    the news hot list
//   osa_news_hot facts [--symbols A,B] [--max N] [--rate R] [--workers N] [--max-minutes M] [--request-timeout S]
//                      [--runway-max-cap C] [--fresh-hours H]       the nightly facts cache (cron 02:40)
//                      [--gainer-days N] [--float-fill 0|1] [--profile-max-age-hours H]
//                                                                   the recent SIP gainers first, the float fill
//   osa_news_hot calibrate [--days N] [--min-n N] [--max-minutes M] [--max-symbols N] [--json]   (cron 03:10)
//   osa_news_hot pm-scan [--kind minute|boats] [--data DIR] [--full]   one 1-minute trigger / overnight pass now
//   osa_news_hot pm-replay SYM:YYYY-MM-DD ...  the 1-minute trigger replayed over a day's 04:00-09:30 SIP bars
//   osa_news_hot rules                        the parity runner: one JSON request a line in, one answer a line out
//                                             (osa_public python/osa_news/tests/test_news_hot_cpp.py)
//   osa_news_hot fetch | show | status | apis | check | rate | keys | rebuild    the news operator commands
//                                             (news_ops.h; automate/osa_news.sh)
//
// Yahoo is read through the yfinance child (python/osa_yahoo/yahoo_child.py: news_bars, news_options,
// news_runner_bars, news_info, news_daily); Alpaca's market data with libcurl, keys from the environment.
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#include <iostream>

#include "calibrate.h"
#include "check.h"
#include "facts_cache.h"
#include "hot.h"
#include "news_ops.h"
#include "runners.h"
#include "worker.h"

namespace nh {

// ---------------------------------------------------------------------------------------------------- the CLI
struct Args {
    std::map<std::string, std::string> opt;
    std::set<std::string> flags;
    std::vector<std::string> pos;
    bool has(const std::string &f) const { return flags.count(f) > 0; }
    std::string get(const std::string &k, const std::string &d) const { auto it = opt.find(k); return it == opt.end() ? d : it->second; }
    double num(const std::string &k, double d) const { auto it = opt.find(k); return it == opt.end() ? d : std::stod(it->second); }
};
inline Args parse_args(int argc, char **argv, int from, const std::set<std::string> &flag_names) {
    Args a;
    for(int i = from; i < argc; i++) {
        std::string s = argv[i];
        if(s.rfind("--", 0) == 0) {
            size_t eq = s.find('=');
            if(eq != std::string::npos) a.opt[s.substr(0, eq)] = s.substr(eq + 1);
            else if(flag_names.count(s)) a.flags.insert(s);
            else if(i + 1 < argc) a.opt[s] = argv[++i];
            else throw std::runtime_error("argument " + s + ": expected one argument");
        } else a.pos.push_back(s);
    }
    return a;
}

inline std::string local_mmdd(const std::string &ts_text) {
    OptT t = parse_iso(ts_text);
    if(!t) return "?";
    Et e = et(*t);
    char b[16];
    std::snprintf(b, sizeof b, "%02d/%02d %02d:%02d", e.m, e.d, e.H, e.M);
    return b;
}

inline int cmd_hot(const Args &a) {
    std::string data = data_dir();
    if(a.has("--refilter")) {
        auto gone = refilter(data, a.has("--apply"));
        for(auto &e : gone)
            std::cout << (a.has("--apply") ? "removed" : "would remove") << ": " << calib::ljust(repr(e["symbol"]), 6) << " "
                      << calib::ljust(repr(e["rating"]), 10) << " " << head(sget(e, "title"), 90) << "\n";
        std::cout << gone.size() << " hot item(s) only mention their ticker" << ((a.has("--apply") || gone.empty()) ? "" : " (dry run: --apply)") << "\n";
        return 0;
    }
    double hours = a.num("--hours", 24);
    auto entries = read_hot(data, hours * 60);
    if(a.has("--json")) { std::cout << dump_indent1(J(entries)) << "\n"; return 0; }
    std::cout << "News hot list: " << entries.size() << " item(s) in " << fmt("%g", hours) << " hours\n";
    for(auto &e : entries) {
        std::string lag;
        OptT p = parse_iso(get(e, "published")), s = parse_iso(get(e, "seen"));
        if(p && s) lag = " seen +" + fmt("%.0f", secs(*s - *p) / 60) + " min";
        std::cout << local_mmdd(sget(e, "published")) << "  " << calib::ljust(repr(e["symbol"]), 6) << " " << calib::ljust(repr(e["rating"]), 11) << " "
                  << calib::ljust(sget(e, "rule", ""), 22) << " " << head(sor(e, "title"), 80) << "\n";
        std::string apis;
        for(auto &x : or_list(get(e, "apis"))) apis += (apis.empty() ? "" : "+") + repr(x);
        std::cout << std::string(13, ' ') << " " << (sor(e, "publisher").empty() ? "-" : sor(e, "publisher")) << " via " << apis
                  << ", liquidity " << repr(get(e, "liquidity")) << lag << "\n";
    }
    return 0;
}

inline J yahoo_info(const std::string &sym) {
    J doc;
    try { doc = otr::yahoo_child::run({"news_info", sym}, 60); }
    catch(const otr::yahoo_child::ChildError &e) { throw PyErr(e.type, e.what()); }
    return info_from_yahoo(get(doc, "info"));
}

inline int cmd_facts(const Args &a) {
    FactsOptions o;
    std::string syms = a.get("--symbols", "");
    for(size_t i = 0; i < syms.size();) {
        size_t j = syms.find(',', i);
        if(j == std::string::npos) j = syms.size();
        std::string s = otr::strip(syms.substr(i, j - i));
        if(!s.empty()) o.symbols.push_back(s);
        i = j + 1;
    }
    o.have_symbols = !o.symbols.empty();
    o.max_symbols = int(a.num("--max", 1500));
    o.rate_per_min = a.num("--rate", 300);
    o.fresh_hours = a.num("--fresh-hours", 20);
    o.workers = int(a.num("--workers", 6));
    o.runway_max_cap = a.num("--runway-max-cap", 2e9);
    o.max_minutes = a.num("--max-minutes", 30);
    o.request_timeout = a.num("--request-timeout", 30);
    o.gainer_days = int(a.num("--gainer-days", 10));
    o.profile_max_age_h = a.num("--profile-max-age-hours", 96);
    o.float_fill = a.get("--float-fill", "1") != "0";
    o.info = yahoo_info;
    o.progress = [](const std::string &t) { std::cout << t << "\n" << std::flush; };
    J st;
    try { st = build_cache(data_dir(), o); }
    catch(const FactsBusy &e) { std::cout << "facts: " << e.what() << "\n"; return 3; }
    std::cout << "Facts cache: " << repr(st["symbols"]) << " symbols (" << repr(st["large"]) << " large left out), " << repr(st["fresh"])
              << " still fresh, " << repr(st["fam"]) << " from the FAM cache, " << repr(st["yahoo"]) << " from Yahoo, " << repr(st["failed"])
              << " failed" << (st["timed_out"].get<bool>() ? ", stopped at --max-minutes" : "");
    if(st.contains("with_float")) std::cout << "; " << repr(st["with_float"]) << " of " << repr(st["cached"]) << " cached symbols have a float";
    if(st.contains("gainers")) std::cout << " (" << repr(st["gainers"]) << " recent SIP gainers read first)";
    std::cout << "\n" << std::flush;
    if(st["failed"].get<int>() || st["timed_out"].get<bool>()) { std::cerr << std::flush; _exit(0); }   // a hung child thread: never wait
    return 0;
}

// calibrate.yahoo_daily: 100 symbols a request through the child, no new request after the deadline
inline std::map<std::string, calib::Bars> yahoo_daily(const std::vector<std::string> &symbols, const std::string &start,
                                                      const std::string &end, double deadline) {
    std::map<std::string, calib::Bars> out;
    std::vector<std::string> syms(symbols.begin(), symbols.end());
    std::sort(syms.begin(), syms.end());
    syms.erase(std::unique(syms.begin(), syms.end()), syms.end());
    for(size_t k = 0; k < syms.size(); k += 100) {
        if(deadline && mono() >= deadline) {
            log_warn("daily bars: time limit reached, " + std::to_string(syms.size() - k) + " symbols left for the next run");
            std::cerr << "daily bars: time limit reached, " << syms.size() - k << " symbols left for the next run\n";
            break;
        }
        std::vector<std::string> args = {"news_daily", start, end, "20"};
        for(size_t i = k; i < syms.size() && i < k + 100; i++) args.push_back(syms[i]);
        J doc;
        try { doc = otr::yahoo_child::run(args, 600); }
        catch(const std::exception &e) {
            std::cerr << "daily bars failed for " << args.size() - 4 << " symbols: " << e.what() << "\n";
            continue;
        }
        const J &b = get(doc, "bars");
        if(b.is_object())
            for(auto it = b.begin(); it != b.end(); ++it) {
                calib::Bars v;
                for(auto &r : it.value()) v.push_back({repr(r[0]), fnum(r[1]), fnum(r[2]), fnum(r[3]), fnum(r[4])});
                out[it.key()] = v;
            }
    }
    return out;
}

inline int cmd_calibrate(const Args &a) {
    calib::Options o;
    o.days = int(a.num("--days", 90));
    o.min_n = int(a.num("--min-n", 20));
    o.max_minutes = a.num("--max-minutes", 20);
    o.max_symbols = int(a.num("--max-symbols", 3000));
    o.fetch = yahoo_daily;
    J doc;
    try { doc = calib::calibrate(data_dir(), o); }
    catch(const calib::CalibrateBusy &e) { std::cout << "calibrate: " << e.what() << "\n"; return 3; }
    std::cout << (a.has("--json") ? dump_indent1(doc) : calib::report(doc)) << "\n";
    return 0;
}

// ---------------------------------------------------------------------------------------------------- the parity runner
// a canned answer: {"value": X} or {"error": [type, message]} (type BarsError / OptionsError are the modules' own)
inline J canned(const J &c) {
    if(c.is_object() && c.contains("error")) {
        std::string type = repr(c["error"][0]), msg = repr(c["error"][1]);
        if(type == "BarsError") throw BarsErr(msg);
        if(type == "OptionsError") throw OptionsErr(msg);
        throw PyErr(type, msg);
    }
    return get(c, "value");
}
inline CheckIO canned_io(const J &io) {
    CheckIO o;
    o.alpaca_bars = [io](const std::string &, Tus, double) { return canned(get(io, "alpaca_bars")); };
    o.yahoo_bars = [io](const std::string &, double) { return canned(get(io, "yahoo_bars")); };
    o.alpaca_contracts = [io](const std::string &, const std::string &) { return canned(get(io, "alpaca_contracts")); };
    o.yahoo_contracts = [io](const std::string &, const std::string &) { return canned(get(io, "yahoo_contracts")); };
    return o;
}
inline void reset_state() {
    { std::lock_guard<std::mutex> g(alpaca_pause().mu); alpaca_pause().until = 0; alpaca_pause().why.clear(); }
    { std::lock_guard<std::mutex> g(opra_pause().mu); opra_pause().until = 0; opra_pause().why.clear(); }
    { std::lock_guard<std::mutex> g(yahoo_gate().mu); yahoo_gate().until = 0; }
}
inline std::vector<std::string> strs(const J &v) { std::vector<std::string> o; for(auto &x : or_list(v)) o.push_back(repr(x)); return o; }

inline J rule(const J &r) {
    std::string fn = sget(r, "fn");
    std::string data = sget(r, "data");
    if(truthy(get(r, "now_us"))) fake_clock() = r["now_us"].get<long long>(); else fake_clock() = 0;
    osan::set_fake_now(truthy(get(r, "now_us")) ? double(r["now_us"].get<long long>()) / 1e6 : 0);
    reset_state();
    if(fn == "same_story") return same_story(sget(r, "a"), sget(r, "b"), fnum(r["thr"]));
    if(fn == "hot_add") {
        Facts f(data);
        HotList h(data, f);
        if(truthy(get(r, "settings"))) for(auto it = r["settings"].begin(); it != r["settings"].end(); ++it) h.settings[it.key()] = it.value();
        J out = J::array();
        for(auto &e : h.add(r["items"])) out.push_back(e);
        return out;
    }
    if(fn == "qualify") {
        Facts f(data);
        HotList h(data, f);
        auto q = h.qualify(r["item"], sget(r, "symbol"), now_us());
        return J::array({q.first ? *q.first : J(), q.second});
    }
    if(fn == "read_hot") {
        std::vector<std::string> rt = strs(get(r, "ratings"));
        auto v = read_hot(data, get(r, "max_age_min").is_null() ? std::nullopt : std::optional<double>(fnum(r["max_age_min"])),
                          rt.empty() ? nullptr : &rt, truthy(get(r, "up_only")), now_us());
        return J(v);
    }
    if(fn == "refilter") return J(refilter(data, truthy(get(r, "apply"))));
    if(fn == "score_entry") { auto p = priors::score_entry(r["entry"], data); return p ? J(*p) : J(); }
    if(fn == "requeue") {
        J checks = get(r, "checks");
        StoreCheck sc = [checks](J &e) {
            const J &c = get(checks, repr(e.at("key")));
            if(c.is_null()) throw PyErr("RuntimeError", "no canned check");
            if(c.contains("error")) throw PyErr("RuntimeError", repr(c["error"]));
            store_check(e, c);
        };
        std::vector<std::string> rt = strs(get(r, "ratings"));
        bool has_rt = r.contains("ratings") && !r["ratings"].is_null();
        std::set<long long> open_ts;
        J mo = get(r, "market_open_ranges");      // [[from_us, to_us], ...]: market_open(ts) inside one of them
        auto market_open = [mo](Tus ts) { for(auto &x : or_list(mo)) if(ts >= x[0].get<long long>() && ts < x[1].get<long long>()) return true; return false; };
        bool complete = true;
        auto done = requeue(data, r["now_us"].get<long long>(), market_open, fnum(r["days"]), truthy(checks) ? &sc : nullptr,
                            truthy(get(r, "fresh_at_us")) ? std::optional<Tus>(r["fresh_at_us"].get<long long>()) : std::nullopt,
                            has_rt ? &rt : nullptr, sget(r, "stage", "open"), std::nullopt, nullptr, &complete);
        J o = J::object();
        o["done"] = J(done);
        o["complete"] = complete;
        return o;
    }
    if(fn == "check") {
        Facts f(data);
        Checker c(data, get(r, "settings"), f, canned_io(get(r, "io")), true);
        J out = c.check(r["entry"]);
        out.erase("seconds");
        return out;
    }
    if(fn == "store") { J e = r["entry"]; store_check(e, r["result"]); return e; }
    if(fn == "apply") { auto e = apply_check(data, r["key"], r["result"]); return e ? *e : J(); }
    if(fn == "detect") {
        Facts f(data);
        J bars = get(r, "bars");
        runners::BarsFn bf = [bars](const std::vector<std::string> &syms) {
            if(bars.is_object() && bars.contains("error")) throw PyErr(repr(bars["error"][0]), repr(bars["error"][1]));
            std::map<std::string, runners::Bars> out;
            for(auto &s : syms) {
                const J &rows = get(bars, s);
                if(!rows.is_array()) continue;
                runners::Bars v;
                for(auto &x : rows) {
                    auto n = [&](size_t i) { return x[i].is_null() ? std::nan("") : fnum(x[i]); };
                    v.push_back({x[0].get<long long>(), n(1), n(2), n(3), n(4), n(5)});
                }
                out[s] = v;
            }
            return out;
        };
        runners::halts_state().path.clear();
        J doc = runners::detect(data, f, get(r, "settings"), bf, now_us());
        doc.erase("seconds");
        return doc;
    }
    if(fn == "watch_build") return watch::build(data, sget(r, "day"), get(r, "named"), strs(get(r, "hot")));
    if(fn == "calibrate") {
        calib::Options o;
        o.days = int(fnum(r["days"]));
        o.min_n = int(fnum(r["min_n"]));
        o.max_symbols = int(fnum(r["max_symbols"]));
        o.max_minutes = 0;
        o.today = sget(r, "today");
        J daily = get(r, "daily");
        o.fetch = [daily](const std::vector<std::string> &syms, const std::string &, const std::string &, double) {
            std::map<std::string, calib::Bars> out;
            std::vector<std::string> s = syms;
            std::sort(s.begin(), s.end());
            for(auto &x : s) {
                const J &rows = get(daily, x);
                if(!rows.is_array() || rows.empty()) continue;
                calib::Bars v;
                for(auto &b : rows) v.push_back({repr(b[0]), fnum(b[1]), fnum(b[2]), fnum(b[3]), fnum(b[4])});
                out[x] = v;
            }
            return out;
        };
        J doc = calib::calibrate(data, o);
        doc.erase("updated");
        return doc;
    }
    if(fn == "calibrated_conf") { J o = J::object(); for(auto &kv : calib::calibrated_conf(data)) o[kv.first] = kv.second; return o; }
    if(fn == "facts_build") {
        FactsOptions o;
        o.have_symbols = r.contains("symbols") && !r["symbols"].is_null();
        o.symbols = strs(get(r, "symbols"));
        o.max_symbols = int(fnum(jget(r, "max_symbols", 1500)));
        o.rate_per_min = 0;
        o.fresh_hours = fnum(jget(r, "fresh_hours", 20));
        o.workers = 1;
        o.runway_max_cap = fnum(jget(r, "runway_max_cap", 2e9));
        o.max_minutes = 0;
        o.request_timeout = 0;
        o.save_every = int(fnum(jget(r, "save_every", 100)));
        o.gainer_days = int(fnum(jget(r, "gainer_days", 0)));          // the tests name it (0: the pre-12/08 universe)
        o.float_fill = truthy(jget(r, "float_fill", false));
        o.profile_max_age_h = fnum(jget(r, "profile_max_age_h", 0));
        J info = get(r, "info");
        o.info = [info](const std::string &s) {
            const J &v = get(info, s);
            if(v.is_null()) throw PyErr("RuntimeError", "no info");
            return info_from_yahoo(v);
        };
        double clk = fnum(jget(r, "clock", 0));
        if(clk) o.clock = [clk]() { return clk; };
        return build_cache(data, o);
    }
    if(fn == "facts_get") { Facts f(data); return f.get(sget(r, "symbol")); }
    if(fn == "fam_fundamentals") return fam_fundamentals(data, sget(r, "symbol"));
    if(fn == "volume_after") return volume_after(r["bars"], *parse_iso(r["at"]));
    if(fn == "news_for") return J(news_for(data, sget(r, "symbol"), fnum(r["days"])));
    throw PyErr("ValueError", "unknown fn " + fn);
}

inline int rules_main() {
    std::string line;
    while(std::getline(std::cin, line)) {
        if(otr::strip(line).empty()) continue;
        J ans = J::object();
        try {
            J r = loads(line);
            ans["ok"] = true;
            ans["out"] = rule(r);
        } catch(const PyErr &e) {
            ans = J::object();
            ans["ok"] = false;
            ans["error"] = e.text();
        } catch(const std::exception &e) {
            ans = J::object();
            ans["ok"] = false;
            ans["error"] = std::string("Exception: ") + e.what();
        }
        ans["log"] = logs().drain();
        std::cout << dumps(ans) << "\n" << std::flush;
    }
    return 0;
}

// ---- pm-scan / pm-replay (pm_trigger.h; 12/08 premarket runner study fixes 2 and 4)
// pm-scan [--kind minute|boats] [--data DIR] [--full]: one pass now against DIR (default $OSA_DATA), its answer on stdout
// (it writes DIR/news/hot/movers_1m.json, pm_triggers.jsonl, ah_watch/ and gap_plan/ as the worker does)
inline int cmd_pm_scan(const Args &a) {
    std::string data = a.get("--data", !env("OSA_DATA").empty() ? env("OSA_DATA") : home() + "/osa_data");
    pmt::Scanner sc(data);
    Facts facts(data);
    sc.catalyst = [data](const std::string &sym, const std::string &since) { return pm_catalyst(data, sym, since); };
    sc.float_of = [&facts](const std::string &sym) { J fl = get(facts.get(sym), "float_shares"); return fl.is_number() ? fnum(fl) : 0.0; };
    J cfg = pmt::defaults();
    if(a.opt.count("--windows")) cfg["pm_windows"] = a.get("--windows", "");
    double now = to_ts(now_us());
    J out = sc.pass(now, cfg, a.get("--kind", "minute"));
    if(!a.has("--full") && out.contains("gap_plan")) out["gap_plan"].erase("ranked");
    std::cout << dumps(out) << "\n";
    return out.contains("error") ? 1 : 0;
}
// pm-replay SYM:YYYY-MM-DD ... : the trigger stepped minute by minute over the day's 04:00-09:30 SIP bars (Alpaca,
// read-only): the first fire, the first "moving" minute and the minute the 5 minute fast-gainers scan's floors
// ($250K traded, +10 %) are met, for comparison
inline int cmd_pm_replay(const Args &a) {
    std::string k = osafetch::secret("APCA_API_KEY_ID"), s = osafetch::secret("APCA_API_SECRET_KEY");
    if(k.empty() || s.empty()) { std::cerr << "no Alpaca keys in the environment\n"; return 1; }
    J cfg = pmt::defaults();
    auto hdr = osafetch::alpaca_headers(k, s);
    for(auto &arg : a.pos) {
        size_t c = arg.find(':');
        if(c == std::string::npos) continue;
        std::string sym = arg.substr(0, c), day = arg.substr(c + 1);
        int y = std::stoi(day.substr(0, 4)), m = std::stoi(day.substr(5, 2)), d = std::stoi(day.substr(8, 2));
        long long dn = days_from_civil(y, unsigned(m), unsigned(d));
        int64_t start = et_to_utc(dn, 4, 0, 0) / 1000000LL, end = et_to_utc(dn, 9, 30, 0) / 1000000LL;
        // previous close: the last daily bar before the day (split adjusted, as the snapshot's prevDailyBar is)
        pmt::NJ db = pmt::NJ::parse(pmt::get_body(std::string(osafetch::BARS_URL) + "?" + osafetch::query({{"symbols", sym}, {"timeframe", "1Day"},
            {"start", osafetch::iso_utc(start - 10 * 86400)}, {"end", osafetch::iso_utc(et_to_utc(dn, 0, 0, 0) / 1000000LL - 1)}, {"feed", "sip"}, {"adjustment", "split"}}), hdr, 30));
        double ref = 0;
        if(db.contains("bars") && db["bars"].contains(sym) && !db["bars"][sym].empty()) ref = pmt::jn(db["bars"][sym].back(), "c");
        if(a.opt.count("--ref-" + sym)) ref = a.num("--ref-" + sym, ref);
        std::vector<pmt::Bar> bars;
        std::string token;
        for(int page = 0; page < 20; page++) {
            std::vector<std::pair<std::string, std::string>> q = {{"symbols", sym}, {"timeframe", "1Min"}, {"start", osafetch::iso_utc(start)},
                {"end", osafetch::iso_utc(end)}, {"limit", "10000"}, {"feed", "sip"}, {"adjustment", "split"}, {"sort", "asc"}};
            if(!token.empty()) q.push_back({"page_token", token});
            pmt::NJ doc = pmt::NJ::parse(pmt::get_body(std::string(osafetch::BARS_URL) + "?" + osafetch::query(q), hdr, 30));
            if(doc.contains("bars") && doc["bars"].contains(sym))
                for(auto &b : doc["bars"][sym]) bars.push_back({osafetch::parse_ts(pmt::js(b, "t")), pmt::jn(b, "c"), pmt::jn(b, "v"), pmt::jn(b, "vw")});
            token = pmt::js(doc, "next_page_token");
            if(token.empty()) break;
        }
        J r = J::object();
        r["symbol"] = sym;
        r["day"] = day;
        r["ref"] = ref;
        r["bars"] = (long)bars.size();
        double high = 0;
        for(auto &b : bars) high = std::max(high, b.c);
        r["pm_high_close"] = high;
        auto hm = [](int64_t t) { return et_hm(t * 1000000LL); };
        bool fired = false, moved = false, fg = false;
        pmt::Scanner sc("/nonexistent");
        J fires = J::array();
        for(int64_t now = start + 60; now <= end; now += 60) {
            std::vector<pmt::Bar> upto;
            for(auto &b : bars) if(b.t + 60 <= now) upto.push_back(b);
            if(upto.empty()) continue;
            double last = upto.back().c;
            pmt::Eval ev = pmt::evaluate(upto, last, ref, start, now, cfg);
            double gone = high > ref ? (last - ref) / (high - ref) : 0;
            if(ev.trigger && sc.may_fire(sym, last, now, cfg)) {
                sc.note_fired(sym, last, now);
                J f = J::object();
                f["time"] = hm(now);
                f["last"] = last;
                f["day"] = std::round(ev.day * 1000) / 1000;
                f["recent"] = std::round(ev.recent * 1000) / 1000;
                f["ratio"] = std::round(std::min(ev.ratio, 99.0) * 10) / 10;
                f["recent_dollars"] = std::round(ev.recent_dollars);
                f["pct_of_move_gone"] = std::round(gone * 100);
                fires.push_back(f);
                if(!fired) { fired = true; r["first_fire"] = f; }
            }
            if(ev.moving && !moved) { moved = true; r["first_moving"] = hm(now); }
            if(!fg && ev.day >= 0.10 && ev.dollars >= 250000) {
                fg = true;
                r["fast_gainers_floor"] = hm(now);
                r["fast_gainers_pct_gone"] = std::round(gone * 100);
            }
        }
        r["fires"] = fires;
        std::cout << dumps(r) << "\n" << std::flush;
    }
    return 0;
}

}  // namespace nh

int main(int argc, char **argv) {
    nh::set_eastern();
    std::string cmd = argc > 1 ? argv[1] : "";
    try {
        if(cmd == "worker") return nh::worker_main();
        if(cmd == "rules") return nh::rules_main();
        if(cmd == "hot") return nh::cmd_hot(nh::parse_args(argc, argv, 2, {"--json", "--refilter", "--apply"}));
        if(cmd == "facts") return nh::cmd_facts(nh::parse_args(argc, argv, 2, {}));
        if(cmd == "calibrate") return nh::cmd_calibrate(nh::parse_args(argc, argv, 2, {"--json"}));
        if(cmd == "pm-scan") return nh::cmd_pm_scan(nh::parse_args(argc, argv, 2, {"--full"}));
        if(cmd == "pm-replay") return nh::cmd_pm_replay(nh::parse_args(argc, argv, 2, {}));
        int rc = nh::ops::main(cmd, argc, argv);
        if(rc >= 0) return rc;
    } catch(const std::exception &e) {
        std::cerr << "osa_news_hot " << cmd << ": " << e.what() << "\n";
        return 1;
    }
    std::cerr << "usage: osa_news_hot worker | hot [--hours N] [--json] [--refilter [--apply]] | facts [...] | calibrate [...] | rules\n"
                 "       osa_news_hot fetch SYM .. [--api A,B] [--no-store] [--limit N] | show SYM [--days N] [--kinds K,K] [--limit N] [--json]\n"
                 "       osa_news_hot status [--json] | apis [--init] [--json] | check [--symbols S,S] [--api A,B] | rate \"headline\" [--summary T]\n"
                 "       osa_news_hot keys | rebuild [--keep-days N]\n";
    return 64;
}
