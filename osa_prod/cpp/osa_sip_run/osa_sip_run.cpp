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

// ----------------------------------------------------------- //
// osa_sip_run: the SIP run in C++ (docs/automation/osa_sip_run_cpp.md).
//
// Reads one run inputs folder (python osa_sip/run_inputs.py: meta.json,
// universe.csv, gainers.csv, news_hot.json, bars.jsonl) and writes the
// run's outputs to --out. Built stage by stage against the Python run
// (pipeline.run), which stays the reference: python -m osa_sip.run_parity
// runs both on the same inputs and compares every output.
//
//   osa_sip_run --inputs DIR --out DIR [--stage select|score|pool|lists|csv|html] [--no-charts] [--data DIR]
//
// Stages so far:
//   select   which stocks the run analyzes -> selection.json
//   score    one row per analyzed stock (analyze_ticker) -> rows.jsonl, failed.json
//   pool     score + the day trade bar pool (daytrade.build's bar_pool, before any intraday bar is read) -> pool.json:
//            the tickers whose intraday bars the run needs, in request order (the C++ bar pool, sip-pool-cpp)
//   lists    the day trade lists (daytrade.build, session_list) -> daytrade.jsonl, session.jsonl, lists.json
//   csv      lists + the run's CSV files under <out>/data/ (the Python data folder's paths): sip_candidates.csv,
//            sip_daytrade_top10.csv, sip_daytrade_top10_<phase>.csv, sip_movers_<phase>.csv (public + var/internal twin)
//   html     csv + the HTML: sip_report.inc.html / .html / archive copy, sip_daytrade_<phase>.inc.html,
//            sip_movers_<phase>.inc.html, and watchlists/sip_daytrade_top10.txt
// ----------------------------------------------------------- //
#include <cstdio>
#include <filesystem>
#include <iostream>

#include "sip_run_io.h"
#include "sip_run_select.h"
#include "sip_run_score.h"
#include "sip_run_lists.h"
#include "sip_run_html.h"
#include "sip_run_charts.h"
#include "sip_run_outputs.h"
#include "sip_run_quick_charts.h"
#include "sip_run_etf_list.h"
#include "sip_run_cone.h"
#include "sip_run_shorts.h"

namespace fs = std::filesystem;
using namespace siprun;

static bool write_text(const std::string &path, const std::string &body) {
  std::string tmp = path + ".tmp";
  FILE *f = std::fopen(tmp.c_str(), "wb");
  if(!f) return false;
  bool ok = std::fwrite(body.data(), 1, body.size(), f) == body.size();
  ok = std::fclose(f) == 0 && ok;
  std::error_code ec;
  if(ok) fs::rename(tmp, path, ec);
  return ok && !ec;
}

// the bar pool stage: build() with a bars_for that only records the tickers it is asked for (no bars: the
// rest of the build's output is thrown away)
struct PoolRecorder {
  std::vector<std::string> *got;
  json reanalyze(const std::string &, const ProvBar &) const { return json(); }
  bool operator()(const std::string &sym, Frame &, std::string &, bool &) const { got->push_back(sym); return false; }
};

static json pool_json(const json &settings, const std::vector<std::string> &pool) {
  DTSettings S{settings};
  std::string mode = S.text("bars_source", "auto");
  bool intraday = S.flag("intraday", true);
  json j = {{"pool", pool}, {"intraday", intraday}, {"bars_source", mode},
            {"period", S.text("intraday_period", "5d")}, {"interval", S.text("intraday_interval", "5m")},
            {"prepost", true}};
  // provider requests (resolve_bars): only with intraday on and bars from the provider (yahoo / auto)
  j["requests"] = (intraday && (mode == "yahoo" || mode == "auto")) ? json(pool) : json::array();
  return j;
}

static int usage() {
  std::cerr << "osa_sip_run --inputs DIR --out DIR [--stage select|score|pool|lists|csv|html] [--no-charts] [--data DIR]\n"
               "osa_sip_run --quick-charts --data DIR [--market DIR] [--now EPOCH]\n";
  return 64;
}

int main(int argc, char **argv) {
  if(argc == 3 && std::string(argv[1]) == "--etf-list") return etf_list_main(argv[2]);   // sip_run_etf_list.h
  if(argc == 3 && std::string(argv[1]) == "--etf-classify") {   // the classifier twin check (tests/test_etf_class.py)
    json cases, e;
    std::string er;
    if(!read_json(argv[2], cases, er) || !cases.is_object()) { std::cerr << "osa_sip_run: " << er << "\n"; return 1; }
    json ov = cases.contains("overrides") ? cases["overrides"] : json::object();
    for(auto &c : cases["cases"])
      std::cout << etf_classify(c.value("ticker", ""), c.value("company", ""), c.value("industry", ""), ov).to_json().dump() << "\n";
    return 0;
  }
  if(argc == 3 && std::string(argv[1]) == "--plan-check") {   // the plan guard twin check (tests/test_plan_sanity.py)
    json cases;
    std::string er;
    if(!read_json(argv[2], cases, er) || !cases.is_object()) { std::cerr << "osa_sip_run: " << er << "\n"; return 1; }
    for(auto &c : cases["plans"]) std::cout << dt_plan(c).dump() << "\n";
    for(auto &c : cases["sessions"]) std::cout << session_levels(c["row"], c.value("phase", "pre")).dump() << "\n";
    for(auto &c : cases["problems"])
      std::cout << json(plan_problem(c["levels"], c["stop_raw"].is_number() ? c["stop_raw"].get<double>() : NaN)).dump() << "\n";
    if(cases.contains("live"))                                  // intraday.live_state on [high, low, close] bars
      for(auto &c : cases["live"]) {
        Frame s;
        for(auto &b : c["bars"]) { IBar x; x.h = b[0].get<double>(); x.l = b[1].get<double>(); x.c = b[2].get<double>(); s.push_back(x); }
        opt atr = c.contains("atr") && c["atr"].is_number() ? opt(c["atr"].get<double>()) : std::nullopt;
        std::cout << live_state(s, c["plan"], c.value("mode", "halfway"), atr).dump() << "\n";
      }
    if(cases.contains("money"))                                 // report._money: the card prices
      for(auto &v : cases["money"]) std::cout << json(price_money(v)).dump() << "\n";
    return 0;
  }
  std::string inputs, out, stage = "select", data_opt, market_opt;
  bool charts = true, quick = false;
  double now_opt = 0;
  for(int i = 1; i < argc; i++) {
    std::string a = argv[i];
    auto val = [&]() -> std::string { return i + 1 < argc ? argv[++i] : ""; };
    if(a == "--inputs") inputs = val();
    else if(a == "--out") out = val();
    else if(a == "--stage") stage = val();
    else if(a == "--no-charts") charts = false;
    else if(a == "--data") data_opt = val();
    else if(a == "--quick-charts") quick = true;
    else if(a == "--market") market_opt = val();
    else if(a == "--now") now_opt = std::atof(val().c_str());
    else if(a == "-h" || a == "--help") return usage(), 0;
    else return usage();
  }
  if(quick) {                                     // the 5 minute chart refresh (sip_run_quick_charts.h)
    if(data_opt.empty()) return usage();
    use_market_tz();
    double now = now_opt > 0 ? now_opt : (double)std::time(nullptr);
    return quick_charts(data_opt, market_opt.empty() ? data_opt + "/var/osa_market" : market_opt, now);
  }
  if(inputs.empty() || out.empty()) return usage();
  RunInputs in;
  std::string err;
  if(!in.load(inputs, err)) { std::cerr << "osa_sip_run: " << err << "\n"; return 1; }
  std::error_code ec;
  fs::create_directories(out, ec);
  Selection sel = select(in);
  if(!write_text(out + "/selection.json", selection_json(in, sel).dump(1) + "\n")) {
    std::cerr << "osa_sip_run: cannot write " << out << "/selection.json\n";
    return 1;
  }
  if(stage == "select") return 0;
  use_market_tz();
  if(stage == "score" || stage == "pool" || stage == "lists" || stage == "csv" || stage == "html") {
    RunBars bars;
    if(!bars.load(inputs, err)) { std::cerr << "osa_sip_run: " << err << "\n"; return 1; }
    json tin;
    std::string e2;
    if(!read_json(inputs + "/inputs.json", tin, e2) || !tin.is_object()) tin = json::object();
    osacore::Params p;
    try { p = params_from_settings(in.settings); }
    catch(const std::exception &e) { std::cerr << "osa_sip_run: settings: " << e.what() << "\n"; return 1; }
    if(in.settings.contains("model_params") && in.settings["model_params"].is_object() &&
       in.settings["model_params"].contains("sip"))
      DT().load(in.settings["model_params"]["sip"]);      // the day trade lists' live rules (model_params "sip")
    int64_t now_ns = in.meta.contains("now_ns") && in.meta["now_ns"].is_number() ? in.meta["now_ns"].get<int64_t>() : 0;
    int64_t now_wall_ns = in.meta.contains("now_wall_ns") && in.meta["now_wall_ns"].is_number()
                          ? in.meta["now_wall_ns"].get<int64_t>() : now_ns;
    std::string rows;
    std::vector<Row> scored;
    json failed = json::object();
    for(auto &sym : sel.symbols) {
      std::string why;
      json row = score_row(sym, in, bars, tin, sel, p, now_ns, now_wall_ns, why);
      if(row.is_null()) { failed[sym] = why; continue; }
      rows += row.dump() + "\n";
      scored.push_back(row);
    }
    if(!write_text(out + "/rows.jsonl", rows) || !write_text(out + "/failed.json", failed.dump(1) + "\n")) {
      std::cerr << "osa_sip_run: cannot write " << out << "\n";
      return 1;
    }
    if(stage == "score") return 0;
    // the day trade lists
    if(scored.empty()) {                                   // the Python run stops here too (no stock analyzed)
      if(stage == "pool" && !write_text(out + "/pool.json", pool_json(in.settings, {}).dump(1) + "\n")) return 1;
      if(stage == "html") {                                // nothing published: the caller must not record a publish
        std::cerr << "osa_sip_run: no stock was scored (" << failed.size() << " failed): nothing published\n";
        return 4;
      }
      return 0;
    }
    json hot = jbool(in.settings, "news_hot", true) ? in.news_hot : json::array();
    std::vector<json> picks = run_picks(in.picks, in.phase.empty() ? session_phase(in.now) : in.phase);
    for(auto &r : scored) { mark_news_hot(r, hot); mark_pick(r, picks); }
    std::vector<Row> results = results_rows(scored);
    json corr, srcs;
    if(!read_json(inputs + "/corrections.json", corr, e2) || !corr.is_object()) corr = json::object();
    if(!read_json(inputs + "/bar_sources.json", srcs, e2) || !srcs.is_object()) srcs = json::object();
    DTSettings S{in.settings};
    TechSettings ts = TechSettings::from(in.settings);
    Clock c = Clock::from(now_ns);
    if(stage == "pool") {
      std::vector<std::string> got;
      build(results, S, ts, c, corr, PoolRecorder{&got});
      if(!write_text(out + "/pool.json", pool_json(in.settings, got).dump(1) + "\n")) {
        std::cerr << "osa_sip_run: cannot write " << out << "/pool.json\n";
        return 1;
      }
      return 0;
    }
    BarsReader br{bars, srcs, S.text("bars_source", "auto"), S.text("intraday_period", "5d"), S.text("intraday_interval", "5m"),
                  &tin, &p, jstr(in.settings, "history", "1y")};
    Lists L = build(results, S, ts, c, corr, br);
    std::string dl, sl;
    for(size_t i : L.keep) { Row r = L.day.rows[i]; strip_private(r); dl += r.dump() + "\n"; }
    for(size_t i : L.session_order) { Row r = L.session.rows[i]; strip_private(r); sl += r.dump() + "\n"; }
    json meta = {{"session_day", ymd_iso(L.session_day)}, {"label", L.label}, {"phase", L.phase},
                 {"has_session", L.has_session}, {"day_picks", L.keep.size()}, {"session_picks", L.session_order.size()},
                 {"pool", L.day.rows.size()}, {"premium_regime", L.premium_regime}};
    if(!write_text(out + "/daytrade.jsonl", dl) || !write_text(out + "/session.jsonl", sl) ||
       !write_text(out + "/lists.json", meta.dump(1) + "\n")) {
      std::cerr << "osa_sip_run: cannot write " << out << "\n";
      return 1;
    }
    if(stage == "lists") return 0;
    // the data folder the files go to: --data (a run that publishes: the OSA data folder), else <out>/data
    std::string data_root = data_opt.empty() ? out + "/data" : data_opt;
    // the charts (settings.charts): drawn before the files, which carry each pick's Chart
    if(charts && jbool(in.settings, "charts", true)) {
      double dpi = S.num("chart_dpi", 110);
      std::vector<Row *> kp;
      for(size_t i : L.keep) kp.push_back(&L.day.rows[i]);
      write_daytrade_charts(data_root, kp, L.day, c, in.stamp, "", dpi);
      if(L.has_session) {
        std::vector<Row *> sp;
        for(size_t i : L.session_order) sp.push_back(&L.session.rows[i]);
        if(L.phase == "regular")                            // the day list itself: its charts are drawn above
          for(Row *r : sp) for(Row *k : kp) if(str(*k, "Ticker") == str(*r, "Ticker") && k->contains("Chart")) (*r)["Chart"] = (*k)["Chart"];
        write_daytrade_charts(data_root, sp, L.session, c, in.stamp, L.phase, dpi);
      }
    }
    // the CSV files
    std::string data = data_root, rep = "screeners/sip/reports/";
    std::vector<Row> keep, sess;
    for(size_t i : L.keep) keep.push_back(L.day.rows[i]);
    for(size_t i : L.session_order) sess.push_back(L.session.rows[i]);
    bool okw = true;
    Table2 dt = dt_frame(keep);
    round4(dt);
    okw &= write_public_csv(data, rep + "sip_daytrade_top10.csv", dt);
    if(L.has_session) {
      Table2 st = dt_frame(sess);
      round4(st);
      okw &= write_public_csv(data, rep + "sip_daytrade_top10_" + L.phase + ".csv", st);
    }
    json udt, gdt;
    if(!read_json(inputs + "/universe_dtypes.json", udt, e2)) udt = json::object();
    if(!read_json(inputs + "/gainers_dtypes.json", gdt, e2)) gdt = json::object();
    bool use_gainers = !in.gainers.empty() || L.phase == "post";
    Table2 mv = movers_table(use_gainers ? in.gainers : in.universe, use_gainers ? gdt : udt,
                             (int)S.num("movers_top", 25), S.num("movers_min_change", 0.02));
    if(mv.rows) okw &= write_public_csv(data, rep + "sip_movers_" + L.phase + ".csv", mv);
    okw &= write_public_csv(data, rep + "sip_candidates.csv", candidates_table(scored, results));
    // the archive copies (internal: whole tables) and the universe of the run
    std::string arc = rep + "archive/";
    okw &= write_file(data + "/" + arc + "sip_daytrade_top10_" + in.stamp + ".csv", to_csv(dt));
    if(L.has_session) {
      Table2 st = dt_frame(sess);
      round4(st);
      okw &= write_file(data + "/" + arc + "sip_daytrade_top10_" + L.phase + "_" + in.stamp + ".csv", to_csv(st));
    }
    okw &= write_file(data + "/" + arc + "sip_candidates_" + in.stamp + ".csv", to_csv(candidates_table(scored, results)));
    if(!in.universe.empty())
      okw &= write_file(data + "/" + arc + "sip_universe_" + in.stamp + ".csv", to_csv(screen_table(in.universe, udt)));
    // the short day trade list (shorts.py), only for a core that trades shorts (settings short_top > 0): its own
    // files, so the long lists above are written exactly as before; a failure leaves the long lists standing
    if(S.num("short_top", 0) > 0) {
      try {
        std::vector<Row> sr = shorts::build(results, S, c, L.phase);
        if(!shorts::write(data, sr, L.phase, in.stamp)) std::cerr << "osa_sip_run: short list: a write failed\n";
        else std::cerr << "osa_sip_run: short list: " << sr.size() << " picks\n";
      } catch(const std::exception &e) { std::cerr << "osa_sip_run: short list failed: " << e.what() << "\n"; }
    }
    okw &= write_file(data + "/screeners/sip/css/" + CSS_FILE, STYLESHEET);
    if(!okw) { std::cerr << "osa_sip_run: cannot write " << data << "\n"; return 1; }
    if(stage == "csv") return 0;
    // the HTML and the watch list
    std::string generated = in.now.substr(0, 19);
    if(generated.size() > 10) generated[10] = ' ';
    int64_t epoch = (int64_t)std::floor((double)now_ns / 1e9);
    std::string src = !in.universe.empty() ? in.universe.cell(0, "Source") : "";
    src = src.substr(0, src.find(' '));
    std::string feed = src == "Finviz" ? "a paid market-data provider" : (src == "Nasdaq" || src == "Yahoo") ? "a public screener"
                     : "a market-data provider";
    std::string note = !in.universe.empty() ? std::to_string(in.universe.size()) + " stocks pre-screened from " + feed + ", " +
                                               std::to_string(results.size()) + " analyzed"
                                             : std::to_string(results.size()) + " requested stocks analyzed";
    Table2 mvh = movers_table(use_gainers ? in.gainers : in.universe, use_gainers ? gdt : udt,
                              (int)S.num("movers_top", 25), S.num("movers_min_change", 0.02), false);
    bool ahv = false;
    for(auto &c : mvh.cols) if(c.name == "AH_Volume") ahv = true;
    okw &= write_file(data + "/" + rep + "sip_movers_" + L.phase + ".inc.html",
                      public_text(render_movers(table_rows(mvh), ahv, L.phase, generated, epoch)));
    if(L.has_session) {
      int sday = sess.empty() ? c.day : 0;
      if(!sess.empty()) { std::string d = str(sess[0], "Session_Day"); sday = std::atoi((d.substr(0, 4) + d.substr(5, 2) + d.substr(8, 2)).c_str()); }
      std::string body = render_daytrade(sess, sday, "today", "../../../", "sip_daytrade_summary_" + L.phase + ".png", L.phase) +
                         "\n<p class=\"osa-small osa-muted\">Updated " + generated + ".</p>";
      okw &= write_file(data + "/" + rep + "sip_daytrade_" + L.phase + ".inc.html", public_text(run_stamp(L.phase, epoch) + fragment("sip", body)));
    }
    // the shared market regime the run recorded (market_regime.py): meta, else the settings record
    json regime = in.meta.contains("market_regime") ? in.meta["market_regime"]
                : in.settings.contains("market_regime") ? in.settings["market_regime"] : json();
    std::string frag = render_report(results, generated, note, "../../../", keep, L.session_day, L.label, regime);
    okw &= write_file(data + "/" + rep + "sip_report.inc.html", public_text(frag));
    okw &= write_file(data + "/" + rep + "sip_report.html",
                      public_text(standalone_page(REPORT_TITLE, frag, std::string("../css/") + CSS_FILE, REPORT_DESCRIPTION)));
    okw &= write_file(data + "/" + rep + "archive/sip_report_" + in.stamp + ".html",
                      standalone_page(std::string(REPORT_TITLE) + " " + generated.substr(0, 16),
                                      render_report(results, generated, note, "../../../../", keep, L.session_day, L.label, regime),
                                      std::string("../../css/") + CSS_FILE, REPORT_DESCRIPTION));
    okw &= replace_watchlist(data + "/screeners/sip/watchlists", "sip_daytrade_top10.txt",
                             public_text(daytrade_watchlist(keep, L.session_day, in.stamp)));
    int keep_runs = (int)S.num("keep_runs", 10);
    prune_runs(data + "/" + rep + "archive", keep_runs);
    prune_runs(data + "/" + rep + "archive/charts", keep_runs);
    prune_runs(data + "/screeners/sip/watchlists/archive", keep_runs);
    if(!okw) { std::cerr << "osa_sip_run: cannot write " << data << "\n"; return 1; }
    { // the forecast cone (off by default): its inputs, then the cone detached; never changes the run's outcome
      std::vector<ConePick> cp;
      for(auto &r : keep) cp.push_back({"day", &r});
      for(auto &r : sess) cp.push_back({L.phase, &r});
      forecast_cone(data, in.stamp, L.phase, cp, bars, S.text("intraday_interval", "5m"), (double)now_ns / 1e9);
    }
    return 0;
  }
  std::cerr << "osa_sip_run: unknown stage " << stage << "\n";
  return 64;
}
