// SPDX-License-Identifier: GPL-3.0-or-later
// sip_run.cpp: see sip_run.h. The stages of the old OSA's osa_sip_run (select, score, lists, CSV, short list, and its
// html stage: the site pages and the watch list, sip_pages.h), and with RunOptions.charts the per-ticker charts
// (cpp/src/charts); the summary charts and the forecast cone are not ported (docs/sip_plan.md).
#include "sip_run.h"

#include "sip_hv_universe.h"

#include <algorithm>
#include <cmath>
#include <ctime>
#include <filesystem>
#include <iostream>
#include <set>

#include "json_io.h"
#include "sip_charts.h"
#include "sip_timelines.h"
#include "sip_corrections.h"
#include "sip_derived.h"
#include "sip_gainers.h"
#include "sip_outputs.h"
#include "sip_pages.h"
#include "sip_select.h"
#include "sip_score.h"
#include "sip_shorts.h"

namespace osa::sip {

namespace {

bool put(RunResult &r, const std::string &root, const std::string &rel, const std::string &body) {
  if(!write_file(root + "/" + rel, body)) return false;
  r.files.push_back(rel);
  return true;
}
bool put_public(RunResult &r, const std::string &root, const std::string &rel, const Table2 &t) {
  if(!write_public_csv(root, rel, t)) return false;
  r.files.push_back(rel);
  r.files.push_back("var/internal/" + rel);
  // A226: the derived-only copy beside it (sip_derived.h), what the upload sends to the web host
  const std::string d = derived_name(rel);
  if(!write_file(root + "/" + d, to_csv(derived_table(public_table(t))))) return false;
  r.files.push_back(d);
  return true;
}

// the old OSA's internal columns osa_prod does not make (employees.py, crowdfunding.py: evidence only, never public)
const std::set<std::string> &dropped_columns() {
  static const std::set<std::string> d = {"Employees", "Employees_Source", "Employees_As_Of", "Tiny_Staff", "Tiny_Lab",
                                          "Crowdfunded_Origin", "Crowdfunding_Forms", "Crowdfunding_First",
                                          "Crowdfunding_Last", "Crowdfunding_As_Of"};
  return d;
}

// the old OSA's CSV as osa_prod makes it: the dropped columns taken out and every Chart field empty, written with to_csv's
// quoting (pandas quotes a field only when it must)
std::string as_osa_makes_it(const std::string &text) {
  Table t;
  parse_csv(text, t);
  std::vector<size_t> cols;
  for(size_t i = 0; i < t.columns.size(); i++) if(!dropped_columns().count(t.columns[i])) cols.push_back(i);
  std::string out;
  for(size_t k = 0; k < cols.size(); k++) out += (k ? "," : "") + csv_field(t.columns[cols[k]]);
  out += "\n";
  for(auto &row : t.rows) {
    for(size_t k = 0; k < cols.size(); k++) {
      size_t i = cols[k];
      std::string v = i < row.size() && t.columns[i] != "Chart" ? row[i] : "";
      out += (k ? "," : "") + csv_field(v);
    }
    out += "\n";
  }
  return out;
}

}  // namespace

RunResult run_plan(const RunOptions &o) {
  RunResult res;
  RunInputs in;
  std::string err;
  if(!in.load(o.inputs, err)) { res.rc = 1; res.error = err; return res; }
  if(o.settings_overlay.is_object())                    // a core's own list settings (sip_core_lists.h)
    for(auto it = o.settings_overlay.begin(); it != o.settings_overlay.end(); ++it) in.settings[it.key()] = it.value();
  res.stamp = in.stamp;
  apply_hv_universe(in);                                // sel_universe hourly_volume: the hourly volume picks (sip_hv_universe.h)
  Selection sel = select(in);
  int64_t wall = o.now_utc > 0 ? (int64_t)o.now_utc : (int64_t)std::time(nullptr);
  // the gainers file from the run's recorded scan (the old OSA writes it right after the scan, before the lists); not in
  // the pool stage, which writes nothing
  if(!o.pool_requests && o.gainers) {
    std::string sp = o.scan;
    if(sp.empty())
      for(const char *rel : {"/../screens_gainers/out/alpaca_scan.json", "/../screens/out/alpaca_scan.json"}) {
        std::error_code ec;
        if(std::filesystem::exists(o.inputs + rel, ec)) { sp = o.inputs + rel; break; }
      }
    json scan;
    std::string e;
    if(!sp.empty() && read_json(sp, scan, e)) {
      const std::string phase = in.phase.empty() ? session_phase(in.now) : in.phase;
      const json mdv = in.settings.contains("alpaca_gainers_min_dollar_volume") ? in.settings["alpaca_gainers_min_dollar_volume"] : json(nullptr);
      for(auto &f : write_gainers(o.data_root, scan, phase, in.now, mdv, wall)) res.files.push_back(f);
      for(auto &f : write_losers(o.data_root, scan, phase, in.now, mdv, wall)) res.files.push_back(f);
    }
  }
  if(!o.work.empty() && !write_file(o.work + "/selection.json", selection_json(in, sel).dump(1) + "\n")) {
    res.rc = 1; res.error = "cannot write " + o.work; return res;
  }
  RunBars bars;
  if(!bars.load(o.inputs, err)) { res.rc = 1; res.error = err; return res; }
  json tin;
  std::string e2;
  if(!read_json(o.inputs + "/inputs.json", tin, e2) || !tin.is_object()) tin = json::object();
  model::Params p;
  try { p = params_from_settings(in.settings); }
  catch(const std::exception &e) { res.rc = 1; res.error = std::string("settings: ") + e.what(); return res; }
  DT() = DTParams();                                     // no state from an earlier run in this process
  if(in.settings.contains("model_params") && in.settings["model_params"].is_object() &&
     in.settings["model_params"].contains("sip"))
    DT().load(in.settings["model_params"]["sip"]);        // the day trade lists' live rules (model_params "sip")
  int64_t now_ns = in.meta.contains("now_ns") && in.meta["now_ns"].is_number() ? in.meta["now_ns"].get<int64_t>() : 0;
  int64_t now_wall_ns = in.meta.contains("now_wall_ns") && in.meta["now_wall_ns"].is_number()
                        ? in.meta["now_wall_ns"].get<int64_t>() : now_ns;
  std::string rows_text;
  std::vector<Row> scored;
  json failed = json::object();
  for(auto &sym : sel.symbols) {
    std::string why;
    json row = score_row(sym, in, bars, tin, sel, p, now_ns, now_wall_ns, why);
    if(row.is_null()) { failed[sym] = why; continue; }
    rows_text += row.dump() + "\n";
    scored.push_back(row);
  }
  res.scored = scored.size();
  res.failed = failed.size();
  if(!o.work.empty() &&
     (!write_file(o.work + "/rows.jsonl", rows_text) || !write_file(o.work + "/failed.json", failed.dump(1) + "\n"))) {
    res.rc = 1; res.error = "cannot write " + o.work; return res;
  }
  if(scored.empty()) {                                   // nothing published: the old files stay
    res.rc = 4;
    res.error = "no stock was scored (" + std::to_string(failed.size()) + " failed): nothing published";
    return res;
  }
  json hot = jbool(in.settings, "news_hot", true) ? in.news_hot : json::array();
  std::vector<json> picks = run_picks(in.picks, in.phase.empty() ? session_phase(in.now) : in.phase, &in.settings);
  std::map<std::string, int> screen_rank;   // the active AI screener's order (1 = its best), when it wrote one
  if(in.screen.is_object() && in.screen.contains("picks") && in.screen["picks"].is_array()) {
    int k = 0;
    for(auto &p : in.screen["picks"]) {
      std::string t = p.is_string() ? p.get<std::string>() : jstr(p, "symbol");
      if(!t.empty() && !screen_rank.count(t)) screen_rank[t] = ++k;
    }
  }
  for(auto &r : scored) {
    mark_news_hot(r, hot);
    mark_pick(r, picks);
    auto sr = screen_rank.find(str(r, "Ticker"));
    if(sr != screen_rank.end()) r["Screen_Rank"] = sr->second;
  }
  std::vector<Row> results = results_rows(scored);
  // no regression corrections in osa_prod's own runs (CHANGELOG D34): the plan is the rules alone. A corrections file is
  // applied only when given (--corrections FILE), to replay a recorded the old OSA run for the byte-parity tests
  // (sip_corrections.h); the folder's corrections.json is never picked up by itself.
  json corr = json::object();
  if(!o.corrections.empty()) {
    std::string cwhy;
    corr = load_corrections(o.corrections, cwhy);
    if(!cwhy.empty()) std::cerr << "osa_services sip: corrections not used: " << cwhy << "\n";
    else res.corrections = o.corrections;
  }
  json srcs;
  if(!read_json(o.inputs + "/bar_sources.json", srcs, e2) || !srcs.is_object()) srcs = json::object();
  DTSettings S{in.settings};
  TechSettings ts = TechSettings::from(in.settings);
  Clock c = Clock::from(now_ns);
  BarsReader br{bars, srcs, S.text("bars_source", "auto"), S.text("intraday_period", "5d"),
                S.text("intraday_interval", "5m"), &tin, &p, jstr(in.settings, "history", "1y")};
  if(o.pool_requests) {                                  // the pool stage: which intraday bars the lists ask for
    struct Asked {
      std::vector<std::string> *out;
      bool operator()(const std::string &sym, Frame &, std::string &, bool &) const {
        if(std::find(out->begin(), out->end(), sym) == out->end()) out->push_back(sym);
        return false;
      }
      json reanalyze(const std::string &, const ProvBar &) const { return json(); }
    };
    o.pool_requests->clear();
    build(results, S, ts, c, corr, Asked{o.pool_requests});
    res.phase = session_phase_of(c);
    return res;
  }
  Lists L = build(results, S, ts, c, corr, br);
  res.phase = L.phase;
  res.session_day = ymd_iso(L.session_day);
  res.day_picks = L.keep.size();
  res.session_picks = L.session_order.size();
  if(!o.work.empty()) {
    std::string dl, sl;
    for(size_t i : L.keep) { Row r = L.day.rows[i]; strip_private(r); dl += r.dump() + "\n"; }
    for(size_t i : L.session_order) { Row r = L.session.rows[i]; strip_private(r); sl += r.dump() + "\n"; }
    json meta = {{"session_day", ymd_iso(L.session_day)}, {"label", L.label}, {"phase", L.phase},
                 {"has_session", L.has_session}, {"day_picks", L.keep.size()}, {"session_picks", L.session_order.size()},
                 {"pool", L.day.rows.size()}, {"premium_regime", L.premium_regime}};
    if(!write_file(o.work + "/daytrade.jsonl", dl) || !write_file(o.work + "/session.jsonl", sl) ||
       !write_file(o.work + "/lists.json", meta.dump(1) + "\n")) {
      res.rc = 1; res.error = "cannot write " + o.work; return res;
    }
  }
  // the per-ticker charts (the old OSA: settings.charts), drawn before the files, which carry each pick's Chart name
  if(o.charts) {
    charts::DrawOptions dopt;
    dopt.dpi = o.chart_dpi; dopt.archive = o.chart_archive; dopt.plan = o.plan_charts;
    charts::DrawResult dr;
    std::vector<Row *> kp;
    for(size_t i : L.keep) kp.push_back(&L.day.rows[i]);
    charts::write_intraday_charts(o.data_root, kp, L.day, c, in.stamp, "", dopt, dr);
    if(L.has_session) {
      std::vector<Row *> sp;
      for(size_t i : L.session_order) sp.push_back(&L.session.rows[i]);
      if(L.phase == "regular") {                          // the day list itself: its charts are drawn above
        for(Row *r : sp)
          for(Row *k : kp)
            if(str(*k, "Ticker") == str(*r, "Ticker") && k->contains("Chart")) (*r)["Chart"] = (*k)["Chart"];
      } else {
        charts::write_intraday_charts(o.data_root, sp, L.session, c, in.stamp, L.phase, dopt, dr);
      }
    }
    std::vector<Row> dl, sl;
    for(size_t i : L.keep) dl.push_back(L.day.rows[i]);
    for(size_t i : L.session_order) sl.push_back(L.session.rows[i]);
    charts::write_plan_charts(o.data_root, dl, "blended", c, dopt, dr);
    if(L.has_session) charts::write_plan_charts(o.data_root, sl, L.phase, c, dopt, dr);
    // the summary timelines (the old OSA write_daytrade_charts' last step): the day list across 4a-8p and the session
    // list on its own hours (sip_daytrade_summary[_<phase>].png, + the dated copy and the session's click map)
    if(charts::write_summary_chart(o.data_root, dl, &L.day, c, in.stamp, "", dopt, dr)) res.charts_summary++;
    if(L.has_session && charts::write_summary_chart(o.data_root, sl, &L.session, c, in.stamp, L.phase, dopt, dr))
      res.charts_summary++;
    res.charts_intraday = dr.intraday; res.charts_plan = dr.plan; res.charts_failed = dr.failed;
    for(auto &f : dr.files) res.files.push_back(f);
  }
  // the CSV files
  const std::string &data = o.data_root, rep = "screeners/sip/reports/";
  std::vector<Row> keep, sess;
  for(size_t i : L.keep) keep.push_back(L.day.rows[i]);
  for(size_t i : L.session_order) sess.push_back(L.session.rows[i]);
  // the archive copies keep the old OSA's columns in both modes: they are the validation replay's input (half at the
  // start, half at the add, and the setup from Entry_Style: the old OSA's rules, docs/sip_confidence.md) and are never
  // published. legacy_columns false changes only the published list and its internal twin (one entry, D20).
  Table2 adt, ast;
  if(o.archive && !o.legacy_columns) {
    adt = dt_frame(keep, true);
    round4(adt);
    if(L.has_session) { ast = dt_frame(sess, true); round4(ast); }
  }
  if(!o.legacy_columns) {                                // one entry per position (etc/sip_plan.json, D20)
    for(auto &r : keep) single_entry(r);
    for(auto &r : sess) single_entry(r);
  }
  bool ok = true;
  Table2 dt = dt_frame(keep, o.legacy_columns);
  round4(dt);
  Table2 st;
  if(L.has_session) { st = dt_frame(sess, o.legacy_columns); round4(st); }
  if(o.legacy_columns) { adt = dt; ast = st; }
  ok &= put_public(res, data, rep + "sip_daytrade_top10.csv", dt);
  if(L.has_session) ok &= put_public(res, data, rep + "sip_daytrade_top10_" + L.phase + ".csv", st);
  json udt, gdt;
  if(!read_json(o.inputs + "/universe_dtypes.json", udt, e2)) udt = json::object();
  if(!read_json(o.inputs + "/gainers_dtypes.json", gdt, e2)) gdt = json::object();
  bool use_gainers = !in.gainers.empty() || L.phase == "post";
  Table2 mv = movers_table(use_gainers ? in.gainers : in.universe, use_gainers ? gdt : udt,
                           (int)S.num("movers_top", 25), S.num("movers_min_change", 0.02));
  if(mv.rows) ok &= put_public(res, data, rep + "sip_movers_" + L.phase + ".csv", mv);
  Table2 cand = candidates_table(scored, results);
  ok &= put_public(res, data, rep + "sip_candidates.csv", cand);
  if(o.archive) {
    std::string arc = rep + "archive/";
    ok &= put(res, data, arc + "sip_daytrade_top10_" + in.stamp + ".csv", to_csv(adt));
    if(L.has_session) ok &= put(res, data, arc + "sip_daytrade_top10_" + L.phase + "_" + in.stamp + ".csv", to_csv(ast));
    ok &= put(res, data, arc + "sip_candidates_" + in.stamp + ".csv", to_csv(cand));
    if(!in.universe.empty())
      ok &= put(res, data, arc + "sip_universe_" + in.stamp + ".csv", to_csv(screen_table(in.universe, udt)));
  }
  // the short day trade list, only for a core that trades shorts (settings short_top > 0): its own files, so the
  // long lists above are written exactly as before; a failure leaves the long lists standing
  if(S.num("short_top", 0) > 0) {
    try {
      std::vector<Row> sr = shorts::build(results, S, c, L.phase);
      res.short_picks = sr.size();
      if(!shorts::write(data, sr, L.phase, in.stamp, o.archive)) std::cerr << "osa_services sip: short list: a write failed\n";
      else {
        res.shorts_written = true;
        res.files.push_back(rep + "sip_daytrade_short_top10.csv");
        res.files.push_back(rep + "sip_daytrade_short_top10_" + L.phase + ".csv");
      }
    } catch(const std::exception &e) { std::cerr << "osa_services sip: short list failed: " << e.what() << "\n"; }
  }
  if(!ok) { res.rc = 1; res.error = "cannot write " + data; return res; }
  // the site pages and the watch list (the old OSA's html stage, sip_pages.h): after the CSV files, from the same rows
  if(o.pages) {
    pages::RunPages pg;
    pg.stamp = in.stamp;
    pg.generated = in.now.substr(0, 19);
    if(pg.generated.size() > 10) pg.generated[10] = ' ';
    pg.epoch = (int64_t)std::floor((double)now_ns / 1e9);
    pg.phase = L.phase;
    pg.has_session = L.has_session;
    pg.keep = keep;
    pg.sess = sess;
    pg.results = results;
    Table2 mvh = movers_table(use_gainers ? in.gainers : in.universe, use_gainers ? gdt : udt,
                              (int)S.num("movers_top", 25), S.num("movers_min_change", 0.02), false);
    pg.movers = table_rows(mvh);
    for(auto &col : mvh.cols) if(col.name == "AH_Volume") pg.movers_ah_volume = true;
    pg.session_day = L.session_day;
    pg.label = L.label;
    pg.note = pages::report_note(in.universe.size(), !in.universe.empty() ? in.universe.cell(0, "Source") : "", results.size());
    pg.regime = in.meta.contains("market_regime") ? in.meta["market_regime"]
              : in.settings.contains("market_regime") ? in.settings["market_regime"] : json();
    pg.legacy = o.legacy_columns;
    pg.archive = o.archive;
    pg.keep_runs = (int)S.num("keep_runs", 10);
    if(!pages::write_run_pages(data, pg, res.files)) { res.rc = 1; res.error = "cannot write the site pages under " + data; return res; }
  }
  if(o.archive) {
    int keep_runs = (int)S.num("keep_runs", 10);
    prune_runs(data + "/" + rep + "archive", keep_runs);
  }
  // osa_sip_screener.sh: the update time, only after the data (it never claims data that is not there)
  if(put(res, data, "all_stocks/osa_sip_last_update.txt", std::to_string((long long)wall) + "\n")) {}
  else { res.rc = 1; res.error = "cannot write the update stamp"; }
  return res;
}

bool apply_plan_settings(RunOptions &o, const std::string &prod_data, const std::string &repo, std::string &why) {
  SipPlanSettings ps;
  if(!load_sip_plan_settings(prod_data, repo, ps, why)) return false;
  o.legacy_columns = ps.legacy_columns;
  return true;
}

std::string compare_plan_csv(const std::string &expected_text, const std::string &got_text) {
  if(expected_text == got_text) return "";
  std::string want = as_osa_makes_it(expected_text);
  if(want == got_text) return "";
  Table a, b;
  parse_csv(want, a);
  parse_csv(got_text, b);
  if(a.columns != b.columns) return "the header differs";
  if(a.rows.size() != b.rows.size())
    return "rows: expected " + std::to_string(a.rows.size()) + ", got " + std::to_string(b.rows.size());
  for(size_t r = 0; r < a.rows.size(); r++)
    for(size_t k = 0; k < a.columns.size(); k++) {
      const std::string &x = k < a.rows[r].size() ? a.rows[r][k] : "", &y = k < b.rows[r].size() ? b.rows[r][k] : "";
      if(x != y) return "row " + std::to_string(r + 1) + " " + a.columns[k] + ": expected '" + x + "', got '" + y + "'";
    }
  return "the bytes differ outside the fields (quoting or line ends)";
}

}  // namespace osa::sip
