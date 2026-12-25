// SPDX-License-Identifier: GPL-3.0-or-later
#include "daily_report.h"
#include "ready_guard.h"

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <filesystem>
#include <map>
#include <set>
#include <sstream>

#include <ctime>

#include "calendar.h"
#include "prod_review.h"
#include "regime_guard.h"

namespace fs = std::filesystem;

namespace osa {

// A407: a hold core's part of the report, from its own journal (the "equity" record of each evening step) and book. It is
// not a day core: its days are changes of a running account, so it is never in the day scorecards, the sum of all
// cores, the go-live gate or the PROD candidates
struct HoldDay {
  std::string day;
  double equity = 0, realized = 0, unrealized = 0;
  int open = 0;
};
static J hold_core_row(const std::string &prod_data, const std::string &name, const CoreConfig &cfg, const std::string &day) {
  std::string folder = (fs::path(prod_data) / "cores" / name / "hold").string();
  std::map<std::string, HoldDay> by;   // the last record of a day wins (a repeated evening step)
  auto num = [](const J &r, const char *k) { return r.contains(k) && r[k].is_number() ? r[k].get<double>() : 0.0; };
  for(const J &r : read_jsonl(folder + "/journal.jsonl")) {
    if(!r.is_object() || r.value("type", "") != "equity") continue;
    std::string d = r.value("day", "");
    if(d.size() != 10 || d > day) continue;
    by[d] = HoldDay{d, num(r, "equity"), num(r, "realized"), num(r, "unrealized"), static_cast<int>(num(r, "positions_open"))};
  }
  J x{{"model", model_name(cfg.model)}, {"enabled", cfg.enabled}, {"days", by.size()}, {"have_day", by.count(day) > 0}};
  if(by.empty()) {
    x["line"] = "no evening step up to " + day;
    return x;
  }
  J book;
  double start = cfg.hold.virtual_cash;
  int wins = 0, losses = 0;
  if(read_json(folder + "/book.json", book) && book.is_object()) {
    if(book.contains("settings") && book["settings"].is_object() && num(book["settings"], "virtual_cash") > 0)
      start = num(book["settings"], "virtual_cash");   // the cash the book started with
    if(book.contains("closed") && book["closed"].is_array())
      for(const J &c : book["closed"]) {
        if(!c.is_object() || c.value("closed", "").substr(0, 10) > day || num(c, "invested") <= 0) continue;
        wins += num(c, "realized") > 0;
        losses += num(c, "realized") < 0;
      }
  }
  const HoldDay &now = by.rbegin()->second;
  double before = start, week_start = start;   // the equity before the newest day, and before its week
  for(const auto &kv : by) {
    if(kv.first < now.day) before = kv.second.equity;
    if(week_of(kv.first) < week_of(now.day)) week_start = kv.second.equity;
  }
  x["asof"] = now.day;
  x["equity"] = now.equity;
  x["day_change"] = now.equity - before;
  x["week_change"] = now.equity - week_start;
  x["total"] = now.equity - start;
  x["realized"] = now.realized;
  x["unrealized"] = now.unrealized;
  x["open"] = now.open;
  x["wins"] = wins;
  x["losses"] = losses;
  x["line"] = (now.day == day ? std::string() : "last step " + now.day + ": ") + "day " + fmt_dollars(now.equity - before) + ", week " +
              fmt_dollars(now.equity - week_start) + ", since the start " + fmt_dollars(now.equity - start) + " (equity " +
              fmt_dollars(now.equity).substr(1) + "); " + std::to_string(now.open) + " open " + fmt_dollars(now.unrealized) + ", closed " +
              std::to_string(wins) + " won / " + std::to_string(losses) + " lost, realized " + fmt_dollars(now.realized) +
              (cfg.enabled ? "" : "; DISABLED");
  return x;
}

static std::string registry_production(const std::string &prod_data) {
  J j;
  if(!read_json((fs::path(prod_data) / "cores" / "registry.json").string(), j) || !j.is_object()) return "";
  return j.contains("production") && j["production"].is_string() ? j["production"].get<std::string>() : "";
}

std::string newest_report_day(const std::string &prod_data) {
  std::string best;
  std::error_code ec;
  for(auto c = fs::directory_iterator(fs::path(prod_data) / "cores", ec); !ec && c != fs::directory_iterator(); c.increment(ec)) {
    if(!c->is_directory()) continue;
    std::error_code e2;
    for(auto d = fs::directory_iterator(c->path(), e2); !e2 && d != fs::directory_iterator(); d.increment(e2)) {
      std::string n = d->path().filename().string();
      cal::Date x;
      if(d->is_directory() && cal::parse_date(n, x) && cal::iso(x) == n && n > best) best = n;
    }
  }
  return best;
}

std::vector<ReportCore> load_report_cores(const std::string &prod_data, const std::string &day, std::vector<std::string> *notes, J *holds) {
  std::vector<ReportCore> out;
  std::string prod = registry_production(prod_data);
  std::vector<std::string> names;
  std::error_code ec;
  for(auto c = fs::directory_iterator(fs::path(prod_data) / "cores", ec); !ec && c != fs::directory_iterator(); c.increment(ec))
    if(c->is_directory() && fs::exists(c->path() / "core.json")) names.push_back(c->path().filename().string());
  std::sort(names.begin(), names.end());
  for(const std::string &n : names) {
    ReportCore rc;
    rc.name = n;
    rc.production = n == prod;
    std::vector<std::string> errs;
    rc.config_ok = load_core_file((fs::path(prod_data) / "cores" / n / "core.json").string(), rc.cfg, errs);
    if(!rc.config_ok) {
      rc.cfg = CoreConfig();
      rc.cfg.name = n;
      for(const std::string &e : errs) rc.config_error += (rc.config_error.empty() ? "" : "; ") + e;
      if(notes) notes->push_back(n + ": core.json refused (" + rc.config_error + "); scored with the default limits");
    }
    if(is_hold_model(rc.cfg.model)) {
      if(holds) (*holds)[n] = hold_core_row(prod_data, n, rc.cfg, day);
      continue;
    }
    rc.days = read_core_days(prod_data, n, day);
    rc.card = score_days(n, rc.days, day, rc.cfg.trade.max_daily_loss);
    rc.card.model = model_name(rc.cfg.model);
    rc.card.production = rc.production;
    out.push_back(std::move(rc));
  }
  // the production core first, then by name
  std::stable_sort(out.begin(), out.end(), [](const ReportCore &a, const ReportCore &b) { return a.production && !b.production; });
  return out;
}

std::vector<DayResult> sum_days(const std::vector<ReportCore> &cores) {
  std::map<std::string, DayResult> by;
  for(const ReportCore &c : cores)
    for(const DayResult &d : c.days) {
      auto it = by.find(d.day);
      if(it == by.end()) {
        DayResult x = d;
        x.trades = J::array();
        by[d.day] = x;
        continue;
      }
      DayResult &x = it->second;
      x.realized += d.realized;
      x.ai_cost += d.ai_cost;
      x.net += d.net;
      x.round_trips += d.round_trips;
      x.wins += d.wins;
      x.losses += d.losses;
      x.finished = x.finished && d.finished;
    }
  std::vector<DayResult> v;
  for(auto &kv : by) v.push_back(kv.second);
  return v;
}

J build_daily_report(const ReportOptions &o) {
  std::vector<std::string> notes;
  std::string day = o.day.empty() ? newest_report_day(o.prod_data) : o.day;
  J rep{{"schema", "osa_report/1"}, {"day", day}}, holds = J::object();
  std::vector<ReportCore> cores = load_report_cores(o.prod_data, day, &notes, &holds);
  rep["hold_cores"] = holds;
  std::string prod;
  J jc = J::object();
  std::set<std::string> all_days;
  for(const ReportCore &c : cores) {
    if(c.production) prod = c.name;
    J x = c.card.to_json();
    std::vector<std::string> ds;
    for(const DayResult &d : c.days) {
      ds.push_back(d.day);
      all_days.insert(d.day);
    }
    x["days_detail"] = J::array();
    for(const DayResult &d : c.days) x["days_detail"].push_back(d.to_json());
    x["line"] = c.card.line();
    x["osa_core"] = c.cfg.osa_core;
    Baseline b = old_osa_baseline(o.osa_data, c.cfg.osa_core, ds, "old_osa " + (c.cfg.osa_core.empty() ? std::string("PROD") : c.cfg.osa_core));
    x["baseline"] = b.to_json();
    x["baseline"]["line"] = b.line();
    jc[c.name] = x;
  }
  rep["production"] = prod;
  // weekly scoring, alerts and the gate
  Ts now = o.now ? o.now : static_cast<Ts>(::time(nullptr));
  J alerts = J::array();
  for(const ReportCore &c : cores) {
    J &x = jc[c.name];
    J al = J::array();
    for(const ScoreAlert &a : score_alerts(c.card, c.production)) {
      al.push_back(a.to_json());
      alerts.push_back(a.to_json());
    }
    x["alerts"] = al;
    x["gate"] = gate_from_scorecard(c.card, c.cfg, c.production, now).to_json();
  }
  rep["alerts"] = alerts;
  // the day's regime (read only) and each core's guard
  Regime cur = read_regime(o.osa_data, o.prod_data, day);
  rep["regime"] = J{{"day", day}, {"current", regime_name(cur.label)}, {"why", cur.why}};
  for(const ReportCore &c : cores) {
    std::string why;
    bool m = regime_matches(c.cfg, cur, why);
    J g{{"declared", c.cfg.regime}, {"current", regime_name(cur.label)}, {"match", m}, {"why", why}};
    GateStatus gs;
    bool have = read_gate(o.prod_data, c.name, gs);
    std::vector<EntryGuard> guards = entry_guards_for(c.cfg, c.production, cur, have ? &gs : nullptr);
    std::string gl;
    for(const EntryGuard &x : guards) gl += (gl.empty() ? "" : "; ") + x.kind + (x.enforce ? " enforced (no new entries)" : " shadow (logged, trades)");
    g["guard"] = gl.empty() ? std::string("none") : gl;
    jc[c.name]["regime"] = g;
  }
  rep["cores"] = jc;
  // what the filters saved or cost on the day, when the learning tables have it (read only)
  rep["filters"] = filter_values(o.prod_data, day);
  // the PROD review
  J pr = J(nullptr);
  for(const ReportCore &c : cores) {
    if(!c.production) continue;
    std::string folder = (fs::path(o.prod_data) / "cores" / c.name / day).string();
    pr = J{{"core", c.name}, {"day", day}, {"model", model_name(c.cfg.model)}};
    pr["has_day"] = c.card.have_today;
    pr["today"] = c.card.have_today ? c.card.today.to_json() : J(nullptr);
    pr["trades"] = c.card.have_today ? c.card.today.trades : J::array();
    pr["scorecard"] = c.card.line();
    pr["refused"] = refused_by_reason(folder);
    VirtualSnapshotReader vb;
    pr["reconcile"] = c.card.have_today ? reconcile_day(folder, c.name, day, vb) : J(nullptr);
    pr["gate"] = jc[c.name]["gate"];
    pr["regime"] = jc[c.name]["regime"];
    pr["alerts"] = jc[c.name]["alerts"];
    J wk = J::array();
    for(const WeekResult &w : c.card.weeks) wk.push_back(w.to_json());
    pr["weeks"] = wk;
  }
  if(pr.is_null() && !prod.empty()) notes.push_back("production core " + prod + " is not a scored day core");
  // PROD candidates on the next trading day's regime when it is known (else the report day's), and AI vs rules
  std::string next = next_trading_day(day);
  Regime nr = read_regime(o.osa_data, o.prod_data, next);
  J gates = J::object();
  for(const ReportCore &c : cores) gates[c.name] = jc[c.name]["gate"];
  J cand = prod_candidates(cores, day, nr.label != RegimeLabel::Unknown ? nr : cur, gates);
  cand["regime_day"] = nr.label != RegimeLabel::Unknown ? next : day;
  rep["candidates"] = cand;
  rep["ai_vs_rules"] = ai_vs_rules(cores, day);
  rep["prod_review"] = pr;
  double mdl = 0;
  for(const ReportCore &c : cores) mdl += c.cfg.trade.max_daily_loss;
  Scorecard all = score_days("all", sum_days(cores), day, cores.empty() ? NAN : mdl);
  all.model = "all";
  rep["all"] = all.to_json();
  rep["all"]["line"] = all.line();
  Baseline pb = old_osa_baseline(o.osa_data, "", std::vector<std::string>(all_days.begin(), all_days.end()), "PROD");
  rep["baseline_prod"] = pb.to_json();
  rep["baseline_prod"]["line"] = pb.line();
  // the day's readiness runs (osa ready, docs/readiness.md): verdict, the FAILs, whether PROD's entries were held
  J rd = J::array();
  for(const J &run : read_ready_runs(o.prod_data, day)) {
    J fails = J::array();
    for(const J &x : run.value("checks", J::array())) {
      if(x.value("status", "") != "FAIL") continue;
      std::string why = x.value("name", "") + ": " + x.value("reason", "");   // one short line: the run's own file has it all
      for(char &ch : why)
        if(ch == '\n' || ch == '\r' || ch == '\t') ch = ' ';
      if(why.size() > 240) {
        size_t cut = 237;
        while(cut > 0 && (static_cast<unsigned char>(why[cut]) & 0xC0) == 0x80) cut--;
        why = why.substr(0, cut) + "...";
      }
      fails.push_back(why);
    }
    rd.push_back(J{{"run", run.value("run", "")}, {"verdict", run.value("verdict", "")}, {"blocks_prod", run.value("blocks_prod", false)},
                   {"line", ready_line(run)}, {"fails", fails}});
  }
  rep["readiness"] = rd;
  rep["notes"] = notes;
  return rep;
}

// The production core first, then by name (the JSON object keeps its keys sorted)
static std::vector<std::string> report_core_order(const J &r) {
  std::vector<std::string> v;
  std::string prod = r.value("production", "");
  if(!prod.empty() && r["cores"].contains(prod)) v.push_back(prod);
  for(auto it = r["cores"].begin(); it != r["cores"].end(); ++it)
    if(it.key() != prod) v.push_back(it.key());
  return v;
}

std::string render_report_text(const J &r) {
  std::ostringstream os;
  os << "OSA daily report " << r.value("day", "") << " (virtual)\n";
  if(r.contains("readiness")) {
    os << "\nReadiness (osa ready):" << (r["readiness"].empty() ? " no run this day" : "") << "\n";
    for(const J &x : r["readiness"]) {
      os << "  " << x.value("line", "") << "\n";
      for(const J &f : x["fails"]) os << "    FAIL " << f.get<std::string>() << "\n";
    }
  }
  const J &pr = r.contains("prod_review") ? r["prod_review"] : J();
  if(pr.is_object()) {
    os << "\nPROD review: " << pr.value("core", "") << " (" << pr.value("model", "") << ")\n";
    if(pr.contains("regime") && pr["regime"].is_object()) {
      const J &g = pr["regime"];
      os << "  regime: declared " << g.value("declared", "") << ", current " << g.value("current", "") << " -> "
         << g.value("why", "") << "\n";
      if(g.contains("guard")) os << "  guard: " << g.value("guard", "") << "\n";
    }
    if(pr["today"].is_object()) {
      const J &t = pr["today"];
      os << "  day: realized " << fmt_dollars(t.value("realized", 0.0)) << ", AI cost " << fmt_dollars(-t.value("ai_cost", 0.0))
         << ", net " << fmt_dollars(t.value("net", 0.0)) << " " << t.value("color", "") << ", " << t.value("round_trips", 0)
         << " round trips" << (t.value("finished", false) ? "" : " (in progress)") << "\n";
    } else {
      os << "  no day folder for " << r.value("day", "") << "\n";
    }
    for(const J &t : pr["trades"])
      os << "    " << t.value("symbol", "") << (t.value("side", "") == "short" ? " (short)" : "") << " "
         << fmt_dollars(t.value("pnl", 0.0)) << "\n";
    os << "  scorecard: " << pr.value("scorecard", "") << "\n";
    if(pr.contains("weeks") && !pr["weeks"].empty()) {
      os << "  weeks:";
      for(const J &w : pr["weeks"])
        os << " " << w.value("week", "") << " " << fmt_dollars(w.value("net", 0.0)) << " " << w.value("color", "")
           << (w.value("complete", false) ? "" : " (open)") << ";";
      os << "\n";
    }
    os << "  refused entries by reason:" << (pr["refused"].empty() ? " none" : "") << "\n";
    for(auto it = pr["refused"].begin(); it != pr["refused"].end(); ++it) os << "    " << it.value().get<int>() << " x " << it.key() << "\n";
    if(pr["reconcile"].is_object()) {
      const J &rc = pr["reconcile"];
      if(rc["broker"].is_null()) os << "  journal vs broker: " << rc.value("note", "") << "\n";
      else if(rc.value("ok", false)) os << "  journal vs broker (" << rc.value("source", "") << "): no difference\n";
      else {
        os << "  journal vs broker (" << rc.value("source", "") << "): DIFFERENCES\n";
        for(const J &d : rc["differences"]) os << "    " << d.get<std::string>() << "\n";
      }
    }
    os << "  go-live gate: " << pr["gate"].value("status", "") << "\n";
  }
  if(r.contains("filters") && r["filters"].is_object()) {
    os << "\nFilters on " << r.value("day", "") << " (learning tables: refused entries and day-long waits, as if taken at the plan)\n";
    if(r["filters"].empty()) os << "  none for this day in the learning tables yet\n";
    for(auto it = r["filters"].begin(); it != r["filters"].end(); ++it) os << "  " << it.key() << ": " << filter_line(it.value()) << "\n";
  }
  os << "\nScorecards (net after costs; AI cost counted for AI cores)\n";
  for(const std::string &name : report_core_order(r)) {
    const J &c = r["cores"][name];
    os << "  " << name << (c.value("production", false) ? " [PROD]" : "") << " (" << c.value("model", "") << "): "
       << c.value("line", "") << "\n";
    if(c.contains("baseline")) os << "      baseline: " << c["baseline"].value("line", "") << "\n";
    if(c.contains("regime") && (c["regime"].value("declared", "any") != "any" || c["regime"].value("guard", "none") != "none"))
      os << "      regime: declared " << c["regime"].value("declared", "") << ", " << c["regime"].value("why", "") << "; guard "
         << c["regime"].value("guard", "") << "\n";
  }
  if(r.contains("all")) os << "  all cores: " << r["all"].value("line", "") << "\n";
  if(r.contains("baseline_prod")) os << "  " << r["baseline_prod"].value("line", "") << "\n";
  if(r.contains("hold_cores") && !r["hold_cores"].empty()) {
    os << "\nHold cores (TAM / FAM: changes of a running account at each evening's prices, before AI cost)\n";
    for(auto it = r["hold_cores"].begin(); it != r["hold_cores"].end(); ++it)
      os << "  " << it.key() << " (" << it.value().value("model", "") << "): " << it.value().value("line", "") << "\n";
  }
  if(r.contains("candidates") && r["candidates"].is_object()) {
    const J &c = r["candidates"];
    os << "\nPROD candidates (regime " << c.value("regime", "") << " for " << c.value("regime_day", "") << "; last "
       << c.value("window_days", 10) << " trading days; promotion is an owner command, never automatic)\n";
    if(c["production"].is_object()) {
      const J &p = c["production"];
      os << "  PROD " << p.value("core", "") << " (declares " << p.value("declared", "") << "): win days "
         << fmt_pct(p["window"]["win_pct"].is_number() ? p["window"]["win_pct"].get<double>() : NAN) << ", net "
         << fmt_dollars(p["window"].value("net", 0.0)) << (p.value("note", "").empty() ? "" : "; " + p.value("note", "")) << "\n";
    }
    for(const J &x : c["ranked"]) {
      const J &w = x["window"];
      os << "  " << (x["rank"].is_number() ? std::to_string(x["rank"].get<int>()) + "." : std::string("-")) << " " << x.value("core", "")
         << " (" << x.value("model", "") << ", declares " << x.value("declared", "") << "): win days "
         << fmt_pct(w["win_pct"].is_number() ? w["win_pct"].get<double>() : NAN) << " of " << w.value("traded", 0) << " traded, net "
         << fmt_dollars(w.value("net", 0.0)) << ", worst " << fmt_dollars(w.value("worst", 0.0)) << ", red weeks "
         << w.value("red_weeks", 0) << (x.value("why", "").empty() ? "" : " [" + x.value("why", "") + "]") << "\n";
    }
    os << "  -> " << c.value("text", "") << "\n";
  }
  if(r.contains("ai_vs_rules") && r["ai_vs_rules"].is_object()) {
    const J &a = r["ai_vs_rules"];
    os << "\nAI vs rules (core days pooled; net after AI costs)\n";
    os << "  window   group  traded  win days  net          worst                  red weeks\n";
    for(const char *n : {"5", "10", "20"}) {
      if(!a["windows"].contains(n)) continue;
      for(const char *g : {"ai", "rules"}) {
        const J &w = a["windows"][n][g];
        char line[256];
        std::snprintf(line, sizeof line, "  %-8s %-6s %6d  %8s  %-11s  %-21s  %d\n", (std::string(n) + " d").c_str(), g, w.value("traded", 0),
                      fmt_pct(w["win_pct"].is_number() ? w["win_pct"].get<double>() : NAN).c_str(), fmt_dollars(w.value("net", 0.0)).c_str(),
                      (fmt_dollars(w.value("worst", 0.0)) + (w.value("worst_day", "").empty() ? "" : " " + w.value("worst_day", ""))).c_str(),
                      w.value("red_weeks", 0));
        os << line;
      }
    }
  }
  os << "\nWeeks (net after costs; open = not complete yet)\n";
  for(const std::string &name : report_core_order(r)) {
    const J &c = r["cores"][name];
    os << "  " << name << ":";
    int n = 0;
    const J &w = c["weeks"];
    for(size_t i = w.size() > 4 ? w.size() - 4 : 0; i < w.size(); i++, n++)
      os << " " << w[i].value("week", "") << " " << fmt_dollars(w[i].value("net", 0.0)) << " " << w[i].value("color", "")
         << (w[i].value("complete", false) ? "" : " (open)") << ";";
    if(!n) os << " none";
    os << " red weeks in a row " << c.value("red_weeks_in_row", 0) << "; gate " << c["gate"].value("status", "") << "\n";
  }
  os << "\nAlerts (PROD: to the alert path; dev cores: report lines only)\n";
  if(!r.contains("alerts") || r["alerts"].empty()) os << "  none\n";
  else
    for(const J &a : r["alerts"])
      os << "  [" << (a.value("push", false) ? "PROD alert" : "report only") << "] " << a.value("text", "") << "\n";
  if(r.contains("notes") && !r["notes"].empty()) {
    os << "\nNotes\n";
    for(const J &n : r["notes"]) os << "  " << n.get<std::string>() << "\n";
  }
  return os.str();
}

static J window_json(const WindowScore &w) { return w.to_json(); }

J prod_candidates(const std::vector<ReportCore> &cores, const std::string &day, const Regime &current, const J &gates) {
  std::vector<std::string> w10 = trading_days_back(day, 10);
  std::set<std::string> win(w10.begin(), w10.end());
  struct Row {
    std::string core, model, declared, why;
    bool eligible = false, enough = false;
    WindowScore w;
  };
  std::vector<Row> rows;
  const ReportCore *prod = nullptr;
  for(const ReportCore &c : cores) {
    if(c.production) {
      prod = &c;
      continue;
    }
    Row r;
    r.core = c.name;
    r.model = model_name(c.cfg.model);
    r.declared = c.cfg.regime;
    r.w = window_score(c.days, win);
    r.enough = r.w.traded >= kCandidateMinDays;
    std::string why;
    bool match = regime_matches(c.cfg, current, why);
    std::string gate = gates.contains(c.name) ? gates[c.name].value("status", "no_data") : "no_data";
    r.eligible = match && gate != "fail";
    r.why = !match ? "regime: " + why : gate == "fail" ? "fails the go-live gate" : r.enough ? "" : "fewer than " + std::to_string(kCandidateMinDays) + " traded days in the window";
    rows.push_back(r);
  }
  auto better = [](const Row &a, const Row &b) {
    if(a.eligible != b.eligible) return a.eligible;
    if(a.enough != b.enough) return a.enough;
    double wa = std::isfinite(a.w.win_pct) ? a.w.win_pct : -1, wb = std::isfinite(b.w.win_pct) ? b.w.win_pct : -1;
    if(std::fabs(wa - wb) > 1e-9) return wa > wb;
    if(std::fabs(a.w.net - b.w.net) > 1e-9) return a.w.net > b.w.net;
    if(std::fabs(a.w.worst - b.w.worst) > 1e-9) return a.w.worst > b.w.worst;
    if(a.w.red_weeks != b.w.red_weeks) return a.w.red_weeks < b.w.red_weeks;
    return a.core < b.core;
  };
  std::stable_sort(rows.begin(), rows.end(), better);
  J out{{"regime", regime_name(current.label)}, {"window_days", 10}, {"min_traded_days", kCandidateMinDays}};
  WindowScore pw;
  bool prod_ok = true;
  std::string prod_note;
  if(prod) {
    pw = window_score(prod->days, win);
    std::string why;
    bool m = regime_matches(prod->cfg, current, why);
    std::string gate = gates.contains(prod->name) ? gates[prod->name].value("status", "no_data") : "no_data";
    prod_ok = m && gate != "fail";
    prod_note = !m ? "its regime does not match (" + why + ")" : gate == "fail" ? "it fails the go-live gate" : "";
    out["production"] = J{{"core", prod->name}, {"declared", prod->cfg.regime}, {"window", window_json(pw)}, {"ok", prod_ok},
                          {"note", prod_note}};
  } else {
    out["production"] = nullptr;
  }
  J ranked = J::array();
  int rank = 0;
  std::string rec;
  for(const Row &r : rows) {
    J x{{"core", r.core}, {"model", r.model}, {"declared", r.declared}, {"eligible", r.eligible}, {"enough_days", r.enough},
        {"window", window_json(r.w)}, {"why", r.why}};
    x["rank"] = r.eligible ? J(++rank) : J(nullptr);
    ranked.push_back(x);
    if(!rec.empty() || !r.eligible || !r.enough || r.w.net <= 0) continue;
    double pwp = std::isfinite(pw.win_pct) ? pw.win_pct : -1;
    if(!prod || !prod_ok || r.w.win_pct > pwp + 1e-9 || r.w.net > pw.net + 1e-9) rec = r.core;
  }
  out["ranked"] = ranked;
  out["recommend"] = rec;
  std::string pn = prod ? prod->name : std::string("(none)");
  out["text"] = !rec.empty() ? "consider promoting " + rec + " (the owner's command: osa core promote " + rec + "); PROD " + pn +
                                   (prod_note.empty() ? "" : ": " + prod_note)
                : "keep " + pn + ": no dev core with enough days, a positive net and a better record" +
                      (prod_note.empty() ? "" : " (note: " + prod_note + ")");
  return out;
}

J ai_vs_rules(const std::vector<ReportCore> &cores, const std::string &day) {
  J out{{"windows", J::object()}, {"groups", J{{"ai", J::array()}, {"rules", J::array()}}}};
  for(const ReportCore &c : cores) {
    if(c.cfg.model == ModelType::AiTrader) out["groups"]["ai"].push_back(c.name);
    else if(is_sip_rules_model(c.cfg.model)) out["groups"]["rules"].push_back(c.name);
  }
  for(int n : {5, 10, 20}) {
    std::vector<std::string> wd = trading_days_back(day, n);
    std::set<std::string> win(wd.begin(), wd.end());
    J wj{{"from", wd.empty() ? "" : wd.front()}, {"to", day}};
    for(const char *g : {"ai", "rules"}) {
      WindowScore pool;
      J per = J::object();
      for(const ReportCore &c : cores) {
        bool ai = c.cfg.model == ModelType::AiTrader;
        if((std::string(g) == "ai") != ai || (!ai && !is_sip_rules_model(c.cfg.model))) continue;
        WindowScore w = window_score(c.days, win);
        per[c.name] = w.to_json();
        pool.days += w.days;
        pool.traded += w.traded;
        pool.green += w.green;
        pool.red += w.red;
        pool.net += w.net;
        pool.red_weeks += w.red_weeks;
        if(w.worst < pool.worst) {
          pool.worst = w.worst;
          pool.worst_day = c.name + " " + w.worst_day;
        }
      }
      if(pool.traded) pool.win_pct = 100.0 * pool.green / pool.traded;
      wj[g] = pool.to_json();
      wj[g]["cores"] = per;
    }
    out["windows"][std::to_string(n)] = wj;
  }
  return out;
}

ApplyResult apply_daily_report(const J &r, const std::string &gate_root, AlertLog *alerts, Ts now) {
  ApplyResult a;
  for(auto it = r["cores"].begin(); it != r["cores"].end(); ++it) {
    if(gate_root.empty()) break;
    GateStatus g;
    if(!GateStatus::from_json(it.value()["gate"], g)) continue;
    std::string why;
    if(write_gate(gate_root, g, &why)) a.gates++;
    else a.notes.push_back(it.key() + ": gate not written: " + why);
  }
  for(const J &x : r.value("alerts", J::array())) {
    if(!x.value("push", false)) {   // a dev core: a report line, never pushed
      a.report_only++;
      continue;
    }
    if(alerts && raise_once(*alerts, x.value("key", ""), x.value("level", "warn"), x.value("text", ""), now)) {
      a.pushed++;
      a.notes.push_back("alert: " + x.value("text", ""));
    }
  }
  return a;
}

ApplyResult run_daily_scoring(const ReportOptions &o, AlertLog *alerts) {
  J r = build_daily_report(o);
  Ts now = o.now ? o.now : static_cast<Ts>(::time(nullptr));
  std::string dir = (fs::path(o.prod_data) / "reports").string();
  std::error_code ec;
  fs::create_directories(dir, ec);
  std::string day = r.value("day", "none");
  ApplyResult a;
  if(!atomic_write(dir + "/report_" + day + ".json", r.dump(1) + "\n") || !atomic_write(dir + "/report_" + day + ".txt", render_report_text(r)))
    a.notes.push_back("report: cannot write " + dir);
  ApplyResult b = apply_daily_report(r, o.prod_data, alerts, now);
  b.notes.insert(b.notes.begin(), a.notes.begin(), a.notes.end());
  b.notes.push_back("report " + day + ": " + std::to_string(b.gates) + " gate files, " + std::to_string(b.pushed) + " PROD alerts, " +
                    std::to_string(b.report_only) + " dev report lines");
  return b;
}

}  // namespace osa
