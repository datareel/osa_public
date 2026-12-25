// SPDX-License-Identifier: GPL-3.0-or-later
// gui_model_pages.cpp: see gui_model_pages.h
#include "gui_model_pages.h"

#include <sys/stat.h>

#include <algorithm>
#include <cstdio>
#include <filesystem>
#include <fstream>
#include <map>
#include <set>

#include "ai_memory.h"
#include "audit_chain.h"
#include "calendar.h"
#include "hold_plans.h"
#include "news_item.h"
#include "output_root.h"
#include "picks.h"
#include "provider_chain.h"
#include "ready_guard.h"

namespace fs = std::filesystem;

namespace osagui {

using namespace osa;

namespace {

std::string js(const J &j, const char *k) {
  if(!j.is_object() || !j.contains(k)) return "";
  const J &v = j[k];
  if(v.is_string()) return v.get<std::string>();
  if(v.is_null()) return "";
  return v.dump();
}
double jd(const J &j, const char *k, double d = 0) {
  return j.is_object() && j.contains(k) && j[k].is_number() ? j[k].get<double>() : d;
}
long long jll(const J &j, const char *k, long long d = 0) {
  return j.is_object() && j.contains(k) && j[k].is_number() ? j[k].get<long long>() : d;
}
std::string px4(long long px) { return px ? num(dollars(px), 2) : ""; }   // a Px (1/10000 dollar) as dollars
long long mtime_of(const std::string &p) {
  struct stat st;
  return ::stat(p.c_str(), &st) == 0 ? static_cast<long long>(st.st_mtime) : -1;
}
std::string ts_et(Ts t) { return t > 0 ? cal::et_iso(t) : ""; }
std::vector<std::string> strings_of(const J &a) {
  std::vector<std::string> out;
  if(a.is_array())
    for(const J &x : a) out.push_back(x.is_string() ? x.get<std::string>() : x.dump());
  return out;
}
// day folders / day files named YYYY-MM-DD[suffix] in dir, newest first
std::vector<std::string> dated(const std::string &dir, const std::string &prefix, const std::string &suffix, bool dirs) {
  std::vector<std::string> out;
  std::error_code ec;
  for(const auto &e : fs::directory_iterator(dir, ec)) {
    std::string n = e.path().filename().string();
    if(dirs != e.is_directory()) continue;
    if(n.size() != prefix.size() + 10 + suffix.size() || n.rfind(prefix, 0) != 0) continue;
    if(n.compare(n.size() - suffix.size(), suffix.size(), suffix) != 0) continue;
    std::string d = n.substr(prefix.size(), 10);
    cal::Date x;
    if(cal::parse_date(d, x)) out.push_back(d);
  }
  std::sort(out.rbegin(), out.rend());
  return out;
}

}  // namespace

// ---------------- Hold ----------------

std::vector<std::string> hold_cores(const std::string &data) {
  std::vector<std::string> out;
  for(const std::string &c : list_cores(data)) {
    J raw;
    read_json(core_file(data, c), raw);
    std::string m = raw.is_object() ? raw.value("model", "") : "";
    if(m == "tam_rules" || m == "fam_rules" || m == "hold_ai") out.push_back(c);
  }
  return out;
}

static std::string plan_levels(const J &plan) {
  std::string t;
  for(const J &x : plan.value("targets", J::array()))
    t += (t.empty() ? "" : " ") + num(jd(x, "price"), 2);
  return t;
}

// the plan's average-down levels (TAM / FAM average down, the owner 2026-12-15), "" with none
static std::string average_down_levels(const J &plan) {
  std::string t;
  for(const J &x : plan.value("adds", J::array()))
    t += (t.empty() ? "" : " ") + num(jd(x, "price"), 2);
  return t;
}

HoldView read_hold(const std::string &data, const std::string &osa_data, const std::string &core) {
  HoldView v;
  v.positions.cols = {{"<Plan", 150}, {"<Symbol", 70}, {"<State", 80}, {"Shares", 70}, {"Avg", 80}, {"Stop", 80},
                      {"<Targets", 150}, {"<Legs filled", 110}, {"<Adopted", 95}, {"<Exiting", 160}, {"<Average down", 130}};
  v.orders.cols = {{"<Plan", 150}, {"<Symbol", 70}, {"<Side", 60}, {"<Type", 70}, {"Qty", 70}, {"Limit", 80}, {"Stop", 80},
                   {"<Purpose", 90}};
  v.plans.cols = {{"<Plan", 150}, {"<Symbol", 70}, {"<Status", 80}, {"Score", 60}, {"Entry", 120}, {"Stop", 80},
                  {"<Targets", 150}, {"<Entry by", 150}, {"<Book", 80}, {"<Average down", 130}};
  v.closed.cols = {{"<Plan", 150}, {"<Symbol", 70}, {"<Adopted", 95}, {"<Closed", 95}, {"<Reason", 160}, {"Invested", 100},
                   {"Realized", 100}};
  std::string folder = (fs::path(data) / "cores" / core / "hold").string();
  J st, book;
  bool have_st = read_json(folder + "/status.json", st) && st.is_object();
  bool have_book = read_json(folder + "/book.json", book) && book.is_object();
  std::set<std::string> in_book;
  if(!have_st && !have_book) {
    v.head = core + ": no hold book yet (" + folder + ")";
  } else {
    v.have = true;
    J sum = have_st ? st : book.value("summary", J::object());
    v.head = core + ": cash " + money(jd(sum, "cash")) + ", equity " + money(jd(sum, "equity")) + ", realized " +
             money(jd(sum, "realized")) + ", unrealized " + money(jd(sum, "unrealized")) + "; last morning step " +
             (js(have_st ? st : book, "last_open").empty() ? "-" : js(have_st ? st : book, "last_open")) + ", last evening step " +
             (js(have_st ? st : book, "last_close").empty() ? "-" : js(have_st ? st : book, "last_close"));
    if(have_st && jll(st, "daily_fallback_count") > 0)
      v.fallback = "daily fallback " + js(st, "daily_fallback_day") + ": " + join(strings_of(st.value("daily_fallback", J::array())), ", ") +
                   " (no 5-minute bars: the daily rule)";
  }
  if(have_book) {
    J pos = book.value("positions", J::object());
    for(auto it = pos.begin(); it != pos.end(); ++it) {
      const J &p = it.value();
      J plan = p.value("plan", J::object());
      long long sh = jll(p, "shares"), cost = jll(p, "cost");
      in_book.insert(it.key());
      v.positions.add({it.key(), js(plan, "product"), !p.value("open", false) ? "waiting" : js(plan, "side") == "short" ? "short" : "held", std::to_string(sh),
                       sh > 0 ? num(dollars(cost) / sh, 4) : "", px4(jll(p, "stop")), plan_levels(plan),
                       join(strings_of(p.value("filled", J::array())), " "), js(p, "adopted"), js(p, "exiting"),
                       average_down_levels(plan)},
                      p.dump(1));
    }
    for(const J &o : book.value("orders", J::array()))
      v.orders.add({js(o, "plan_id"), js(o, "symbol"), js(o, "side"), js(o, "type"), js(o, "qty"), px4(jll(o, "limit")),
                    px4(jll(o, "stop")), js(o, "purpose")},
                   o.dump(1));
    J closed = book.value("closed", J::array());
    for(auto it = closed.rbegin(); it != closed.rend(); ++it)
      v.closed.add({js(*it, "plan_id"), js(*it, "symbol"), js(*it, "adopted"), js(*it, "closed"), js(*it, "reason"),
                    money(dollars(jll(*it, "invested"))), money(dollars(jll(*it, "realized")))},
                   it->dump(1));
  }
  if(v.positions.rows.empty()) v.positions.add({"", "", "no held or waiting plans"});
  if(v.orders.rows.empty()) v.orders.add({"", "", "no working orders"});
  if(v.closed.rows.empty()) v.closed.add({"", "", "no closed plans"});
  // the plan book the core reads (the old OSA's, read only), through the hold trader's own reader
  CoreConfig cfg;
  std::string why;
  if(load_core(data, core, cfg, &why)) {
    OsaHoldSource src(osa_data, hold_book_of(cfg), cfg.osa_core);
    v.plan_path = src.plan_path();
    std::vector<HoldPlan> plans;
    std::string pwhy;
    if(src.plans(plans, &pwhy)) {
      for(const HoldPlan &p : plans) {
        J pj = hold_plan_json(p);
        std::string entry = p.entry_low ? num(dollars(p.entry_low), 2) + "-" + num(dollars(p.entry_high), 2) : num(dollars(p.entry_high), 2);
        v.plans.add({p.id, p.symbol, p.status, num(p.score, 1), entry, px4(p.stop), plan_levels(pj), ts_et(p.entry_by),
                     in_book.count(p.id) ? "in book" : "", average_down_levels(pj)},
                    pj.dump(1));
      }
      v.plans.note = v.plan_path + ": " + std::to_string(plans.size()) + " plans";
    } else {
      v.plans.note = "no plan book: " + pwhy;
      v.plans.warn = true;
    }
  } else {
    v.plans.note = "core.json refused: " + why;
    v.plans.warn = true;
  }
  if(v.plans.rows.empty()) v.plans.add({"", "", "no plans"});
  return v;
}

// ---------------- Picks ----------------

std::string picks_folder(const std::string &data) { return (fs::path(read_output_root(data).root) / "picks").string(); }

namespace P = osa::lists::picks;

InfoTable read_picks(const std::string &data, Ts now) {
  InfoTable t;
  t.cols = {{"<Ticker", 80}, {"<Side", 60}, {"<Source", 150}, {"Priority", 70}, {"Size", 60}, {"<Created", 150}, {"<Until", 150},
            {"<Reason", 360}};
  std::string folder = picks_folder(data);
  std::vector<std::string> warns;
  std::vector<osa::lists::OJ> reqs;
  try {
    reqs = P::read_requests(folder, &warns);
  } catch(const std::exception &e) {
    warns.push_back(e.what());
  }
  P::Fold f = P::fold_state(reqs, P::naive_of(now));
  for(const osa::lists::OJ &p : f.picks) {
    auto s = [&](const char *k) { return p.contains(k) && p[k].is_string() ? p[k].get<std::string>() : p.contains(k) ? p[k].dump() : ""; };
    t.add({s("ticker"), s("side"), s("source"), s("priority"), s("size_factor"), s("created"), s("expires_at"), s("reason")},
          P::list_line(p) + "\n\n" + p.dump(1));
  }
  std::string blocked;
  for(auto it = f.blocked.begin(); it != f.blocked.end(); ++it)
    blocked += (blocked.empty() ? "" : ", ") + it.key() + " until " + (it.value().is_string() ? it.value().get<std::string>() : "");
  t.note = std::to_string(f.picks.size()) + " active hot pick(s), " + std::to_string(reqs.size()) + " requests (" + folder + ")" +
           (blocked.empty() ? "" : "; kept out of the feeds: " + blocked) + (warns.empty() ? "" : "; " + join(warns, "; "));
  t.warn = !warns.empty();
  if(t.rows.empty()) t.add({"", "", "no active picks"});
  return t;
}

static bool picks_write(const std::string &data, const PickAsk &a, const std::string &action, Ts now, std::string &msg) {
  try {
    P::RequestArgs r;
    r.ticker = a.ticker;
    r.action = action;
    r.side = a.side.empty() ? "long" : a.side;
    r.reason = a.reason;
    r.source = P::manual_source(a.user);
    r.expires = a.expires.empty() ? "day" : a.expires;
    r.size_factor = a.size_factor;
    P::Naive n = P::naive_of(now);
    osa::lists::OJ req = P::make_request(r, n);
    P::append(picks_folder(data), {req}, n);
    msg = (action == "add" ? "added " : "removed ") + req.value("ticker", std::string()) + " (" + req.value("source", std::string()) +
          ", until " + req.value("expires_at", std::string()) + ", id " + req.value("id", std::string()) + ")";
    return true;
  } catch(const std::exception &e) {
    msg = std::string("not written: ") + e.what();
    return false;
  }
}
bool picks_add(const std::string &data, const PickAsk &a, Ts now, std::string &msg) { return picks_write(data, a, "add", now, msg); }
bool picks_remove(const std::string &data, const PickAsk &a, Ts now, std::string &msg) {
  return picks_write(data, a, "remove", now, msg);
}

// ---------------- SIP confidence ----------------

std::string confidence_path(const std::string &data) {
  return (fs::path(read_output_root(data).root) / "screeners" / "sip" / "validation" / "sip_confidence.json").string();
}

static std::string pct(const J &j, const char *k) {
  return j.is_object() && j.contains(k) && j[k].is_number() ? num(100 * j[k].get<double>(), 1) + "%" : "";
}
static std::string dec(const J &j, const char *k, int d) {
  return j.is_object() && j.contains(k) && j[k].is_number() ? num(j[k].get<double>(), d) : "";
}

std::string session_scores_path(const std::string &data) {
  return (fs::path(confidence_path(data)).parent_path() / "sip_session_scores.json").string();
}

static void read_session_scores(const std::string &data, InfoTable &t) {
  t.cols = {{"<Day", 95}, {"<Session", 90}, {"<Status", 85}, {"Score", 60}, {"Picks", 55}, {"Taken", 55}, {"Wins", 55}, {"Win rate", 75},
            {"Avg result", 85}, {"Net $", 85}, {"<List time", 130}, {"<Updated", 130}};
  std::string p = session_scores_path(data);
  J m;
  if(!read_json(p, m) || !m.is_object() || !m.value("days", J()).is_object()) {
    t.note = "no session scores file yet (" + p + "; written by osa_services sip session_scores)";
    t.add({"", "", "no data"});
    return;
  }
  static const char *PHASES[] = {"night", "pre", "regular", "post"};
  auto row = [&](const std::string &day, const J &s, const std::string &name) {
    t.add({day, name, js(s, "status"), dec(s, "score", 1), js(s, "picks"), js(s, "taken"), js(s, "wins"), pct(s, "win_rate"),
           pct(s, "avg_result"), dec(s, "net_dollars", 2), js(s, "list_time"), js(s, "updated")},
          s.dump(1));
  };
  J days = m["days"];
  std::vector<std::string> keys;
  for(auto it = days.begin(); it != days.end(); ++it) keys.push_back(it.key());
  std::sort(keys.rbegin(), keys.rend());
  for(const std::string &d : keys) {
    const J &rec = days[d];
    J ss = rec.value("sessions", J::object());
    for(const char *ph : PHASES)
      if(ss.is_object() && ss.contains(ph) && ss[ph].is_object()) row(d, ss[ph], js(ss[ph], "label").empty() ? ph : js(ss[ph], "label"));
    if(rec.contains("combined") && rec["combined"].is_object()) row(d, rec["combined"], "Combined");
  }
  std::string avg;
  J a = m.value("averages", J::object());
  for(const char *ph : {"night", "pre", "regular", "post", "day"})
    if(a.is_object() && a.contains(ph) && a[ph].is_object())
      avg += std::string(avg.empty() ? "" : ", ") + ph + " " + (dec(a[ph], "avg_score", 1).empty() ? "-" : dec(a[ph], "avg_score", 1)) +
             " over " + js(a[ph], "days") + "d";
  t.note = std::to_string(keys.size()) + " days, final-session average score: " + (avg.empty() ? "none yet" : avg) + "   (" + p + ")";
  if(t.rows.empty()) t.add({"", "", "no sessions yet"});
}

ConfidenceView read_confidence(const std::string &data) {
  ConfidenceView v;
  v.picks.cols = {{"<Session", 80}, {"Rank", 50}, {"<Symbol", 70}, {"<Setup", 110}, {"Score", 60}, {"Confidence", 85},
                  {"<Label", 170}, {"<Bucket", 150}, {"Sample", 65}, {"<Min sample", 90}, {"Win rate", 75}, {"Avg R", 65}, {"Target %", 75}, {"Stop %", 70}};
  v.calibration.cols = {{"<Score band", 100}, {"Trades", 65}, {"Win rate", 75}, {"Avg R", 65}, {"Avg win", 75}, {"Avg loss", 75},
                        {"Target %", 75}, {"Stop %", 70}, {"<Firm", 60}};
  v.buckets.cols = {{"<Kind", 90}, {"<Bucket", 200}, {"Confidence", 85}, {"Trades", 65}, {"Win rate", 75}, {"Avg R", 65}, {"<Firm", 60}};
  v.groups.cols = {{"<By", 110}, {"<Group", 200}, {"Trades", 65}, {"Win rate", 75}, {"Avg R", 65}, {"Target %", 75}, {"Stop %", 70},
                   {"<Firm", 60}};
  read_session_scores(data, v.sessions);
  std::string p = confidence_path(data);
  J m;
  std::string why;
  if(!read_json(p, m, &why) || !m.is_object()) {
    v.head = "no confidence file yet (" + p + "; written by osa_services sip confidence)";
    v.picks.add({"", "", "no data"});
    v.calibration.add({"", "no data"});
    v.buckets.add({"", "no data"});
    v.groups.add({"", "no data"});
    return v;
  }
  if(js(m, "schema") != "sip_confidence/2") {
    v.head = "not a sip_confidence/2 file: " + p + " (schema \"" + js(m, "schema") + "\")";
    v.picks.add({"", "", "no data"});
    v.calibration.add({"", "no data"});
    v.buckets.add({"", "no data"});
    v.groups.add({"", "no data"});
    return v;
  }
  v.have = true;
  J lv = m.value("confidence", J::object()), ov = m.value("overall", J::object());
  v.head = "Confidence " + dec(lv, "score", 1) + " / 100: " + js(lv, "label") + (lv.value("provisional", false) ? " (provisional)" : "") +
           "   " + js(lv, "basis") + "\n" + js(m, "records") + " regular-session records over " + js(m, "days") + " days (" +
           js(m, "first_day") + " to " + js(m, "last_day") + "), win rate " + pct(ov, "win_rate") + ", avg R " + dec(ov, "avg_r", 2) +
           ", source " + js(m, "source") + ", generated " + js(m, "generated");
  for(const J &r : m.value("picks", J::array()))
    v.picks.add({js(r, "session"), js(r, "rank"), js(r, "symbol"), shown_plan_value("setup", js(r, "setup")), dec(r, "score", 1),
                 dec(r, "confidence", 1), js(r, "label"), shown_plan_value("bucket", js(r, "bucket")), js(r, "sample"),
                 r.value("min_sample", false) ? "under (provisional)" : "met", pct(r, "win_rate"),
                 dec(r, "avg_r", 2), pct(r, "target_rate"), pct(r, "stop_rate")},
                r.dump(1));
  for(const J &r : m.value("calibration", J::array()))
    v.calibration.add({js(r, "band"), js(r, "taken"), pct(r, "win_rate"), dec(r, "avg_r", 2), pct(r, "avg_win"), pct(r, "avg_loss"),
                       pct(r, "target_rate"), pct(r, "stop_rate"), r.value("min_sample", true) ? "no" : "yes"},
                      r.dump(1));
  for(const J &r : m.value("buckets", J::array()))
    v.buckets.add({js(r, "kind"), shown_plan_value("bucket", js(r, "bucket")), dec(r, "confidence", 1), js(r, "taken"), pct(r, "win_rate"),
                   dec(r, "avg_r", 2), r.value("min_sample", true) ? "no" : "yes"},
                  r.dump(1));
  static const char *GROUPS[][2] = {{"collapse_risk", "collapse risk"}, {"warning", "warning"}, {"session", "session"},
                                    {"earnings", "earnings"}, {"setup", "setup"}};
  J pats = m.value("patterns", J::object());
  for(const auto &g : GROUPS)
    for(const J &r : pats.is_object() ? pats.value(g[0], J::array()) : J::array())
      v.groups.add({g[1], shown_plan_value("group", js(r, "group")), js(r, "taken"), pct(r, "win_rate"), dec(r, "avg_r", 2),
                    pct(r, "target_rate"), pct(r, "stop_rate"), r.value("min_sample", true) ? "no" : "yes"},
                   r.dump(1));
  for(const J &r : m.value("trader_check", J::array()))
    v.groups.add({"trader check", shown_plan_value("setup", js(r, "setup")), js(r, "trades"), pct(r, "win_rate"), dec(r, "avg_r", 2), "",
                  "", r.value("min_sample", true) ? "no" : "yes"},
                 r.dump(1));
  for(const J &x : m.value("plans", J::array()))
    if(x.is_string() && !shown_plan_value("plan", x.get<std::string>()).empty()) v.plans += "- " + x.get<std::string>() + "\n";
  v.picks.note = std::to_string(m.value("picks", J::array()).size()) + " picks of the current plan (" + p + ")";
  v.calibration.note = "by day trade score band (regular session); firm = at least " + js(m, "min_samples") + " trades";
  v.buckets.note = "the buckets a pick's confidence comes from: setup x band, band, setup";
  if(v.picks.rows.empty()) v.picks.add({"", "", "no picks"});
  if(v.calibration.rows.empty()) v.calibration.add({"", "no calibration yet"});
  if(v.buckets.rows.empty()) v.buckets.add({"", "no buckets yet"});
  v.groups.note = "regular-session results by group; trader check = the trader's own trades by setup";
  if(v.groups.rows.empty()) v.groups.add({"", "no groups yet"});
  return v;
}

void add_confidence_column(CsvTable &t, const std::string &data) {
  if(t.col("Confidence") >= 0) return;
  J m;
  std::map<std::string, std::string> by;
  if(read_json(confidence_path(data), m) && m.is_object() && js(m, "schema") == "sip_confidence/2")
    for(const J &r : m.value("picks", J::array())) {
      std::string sym = js(r, "symbol"), c = dec(r, "confidence", 1);
      if(sym.empty() || c.empty() || by.count(sym)) continue;
      by[sym] = c + (r.value("min_sample", false) ? " (min sample)" : "");
    }
  int at = t.col("Day_Trade_Score");
  std::size_t pos = at < 0 ? t.header.size() : (std::size_t)at + 1;
  t.header.insert(t.header.begin() + pos, "Confidence");
  for(auto &row : t.rows) {
    std::string sym = t.col("Ticker") >= 0 && (std::size_t)t.col("Ticker") < row.size() ? row[t.col("Ticker")] : "";
    auto it = by.find(sym);
    if(row.size() < pos) row.resize(pos);
    row.insert(row.begin() + pos, it == by.end() ? "" : it->second);
  }
}

// ---------------- Report ----------------

std::vector<std::string> report_days(const std::string &data) {
  return dated((fs::path(data) / "reports").string(), "report_", ".json", false);
}

ReportView read_report(const std::string &data, const std::string &day) {
  ReportView v;
  v.cores.cols = {{"<Core", 140}, {"<Scorecard", 560}, {"<Gate", 90}, {"<Regime", 160}, {"Alerts", 60}};
  std::string base = (fs::path(data) / "reports" / ("report_" + day)).string();
  J r;
  if(day.empty() || !read_json(base + ".json", r) || !r.is_object()) {
    v.head = day.empty() ? "no daily report yet (osa report daily)" : "no report for " + day;
    v.cores.add({"", "no data"});
    return v;
  }
  v.have = true;
  read_text(base + ".txt", v.text);
  J all = r.value("all", J::object()), reg = r.value("regime", J::object());
  v.head = "day " + js(r, "day") + "   production " + js(r, "production") + "   regime " + js(reg, "current") +
           (js(all, "line").empty() ? "" : "\nall cores: " + js(all, "line"));
  v.cores.add({"(all cores)", js(all, "line"), "", "", std::to_string(r.value("alerts", J::array()).size())},
              v.text.empty() ? r.dump(1) : v.text);   // the first row's detail: the report as written
  J cores = r.value("cores", J::object());
  for(auto it = cores.begin(); it != cores.end(); ++it) {
    const J &c = it.value();
    J g = c.value("gate", J::object()), rg = c.value("regime", J::object());
    std::string regime = js(rg, "declared") + (rg.value("match", true) ? "" : " (not " + js(rg, "current") + ")");
    v.cores.add({it.key(), js(c, "line"), js(g, "status"), regime, std::to_string(c.value("alerts", J::array()).size())}, c.dump(1));
  }
  return v;
}

// ---------------- System ----------------

InfoTable read_readiness(const std::string &data, Ts now) {
  InfoTable t;
  t.cols = {{"Check", 55}, {"<Status", 60}, {"<Name", 200}, {"<Scope", 120}, {"<Blocks", 60}, {"<Reason", 640}};
  ReadyView rv = read_ready(data, now);
  t.note = rv.line;
  t.warn = rv.verdict == "FAIL" || rv.blocks_prod;
  J r = read_ready_latest(data);
  if(r.is_object())
    for(const J &x : r.value("checks", J::array()))
      t.add({js(x, "check"), js(x, "status"), js(x, "name"), js(x, "scope"), x.value("blocks", false) ? "yes" : "", js(x, "reason")},
            x.dump(1));
  if(t.rows.empty()) t.add({"", "", "no readiness run yet (osa ready)"});
  return t;
}

InfoTable read_services(const std::string &data) {
  InfoTable t;
  t.cols = {{"<Service", 120}, {"<Level", 60}, {"<Provider", 110}, {"<Primary", 110}, {"<Updated", 160}, {"<Last error", 520}};
  for(const auto &r : data::read_service_rows(data))
    t.add({r.service, data::level_name(r.level), r.provider, r.primary, r.updated, r.last_error}, data::row_text(r));
  std::vector<std::string> flags = data_service_flags(data);
  t.note = flags.empty() ? "every data service on its primary or with no status yet" : join(flags, "   |   ");
  t.warn = !flags.empty();
  J owner;
  std::string who = read_json((fs::path(data) / "etc" / "feeds_owner.json").string(), owner) && owner.is_object()
                        ? owner.value("owner", std::string("old_osa"))
                        : "old_osa (default)";
  t.note += "   feeds owner: " + who;
  if(t.rows.empty()) t.add({"", "", "no service status yet (services/<service>/status.json)"});
  return t;
}

InfoTable read_alert_table(const std::string &data, size_t max) {
  InfoTable t;
  t.cols = {{"<Time (ET)", 160}, {"<Level", 60}, {"<Key", 200}, {"<Alert", 700}};
  for(const AlertRow &a : read_alerts(data, max)) t.add({a.time, a.level, a.key, a.text}, a.text);
  t.note = std::to_string(t.rows.size()) + " newest alerts (var/alerts.jsonl), newest first";
  if(t.rows.empty()) t.add({"", "", "", "no alerts"});
  return t;
}

std::vector<std::string> audit_day_list(const std::string &data) {
  std::vector<std::string> d = audit::audit_days((fs::path(data) / "audit").string());
  std::reverse(d.begin(), d.end());
  return d;
}

InfoTable read_audit(const std::string &data, const std::string &day, size_t max) {
  InfoTable t;
  t.cols = {{"Seq", 55}, {"<Time (ET)", 160}, {"<Type", 140}, {"<Actor", 110}, {"<Core", 120}, {"<Payload", 560}};
  std::string p = (fs::path(data) / "audit" / (day + ".jsonl")).string();
  const std::vector<J> &recs = grown_jsonl(p);
  for(auto it = recs.rbegin(); it != recs.rend() && t.rows.size() < max; ++it) {
    std::string pay = it->contains("payload") ? (*it)["payload"].dump() : "";
    if(pay.size() > 300) pay = pay.substr(0, 300) + "...";
    t.add({js(*it, "seq"), js(*it, "time"), js(*it, "type"), js(*it, "actor"), js(*it, "core"), pay}, it->dump(1));
  }
  t.note = day.empty() ? "no audit day files yet" : std::to_string(recs.size()) + " records in " + p;
  if(t.rows.empty()) t.add({"", "", "no audit records"});
  return t;
}

std::string audit_verify(const std::string &data) {
  std::string dir = (fs::path(data) / "audit").string();
  if(!fs::is_directory(dir)) return "no audit files yet (" + dir + ")";
  return audit::verify_all(dir).text();
}

// ---------------- Memory ----------------

std::vector<std::string> memory_cores(const std::string &data) {
  std::vector<std::string> out;
  for(const std::string &c : list_cores(data))
    if(fs::is_directory(ai_memory_folder(data, c))) out.push_back(c);
  return out;
}

InfoTable read_memory_versions(const std::string &data, const std::string &core) {
  InfoTable t;
  t.cols = {{"<Version", 130}, {"<Current", 60}, {"<Saved (ET)", 160}, {"<Source", 110}, {"Notes B", 70}, {"Setups B", 70}, {"<Note", 360}};
  std::string folder = ai_memory_folder(data, core);
  if(core.empty() || !fs::is_directory(folder)) {
    t.note = "no AI memory for " + core;
    t.add({"", "", "no versions"});
    return t;
  }
  std::vector<std::string> said;   // read only: nothing made, nothing written; the backend store.json names (files or oodb)
  std::unique_ptr<AiMemory> mem = open_ai_memory(data, core, MemoryCaps{}, true, &said);
  std::string cur = mem->current_version();
  std::vector<MemoryVersion> vs = mem->versions();
  for(auto it = vs.rbegin(); it != vs.rend(); ++it) {
    std::string notes, setups;
    mem->read_version(it->id, notes, setups);
    t.add({it->id, it->id == cur ? "*" : "", it->saved, it->source, std::to_string(it->notes_bytes), std::to_string(it->setups_bytes), it->note},
          notes.empty() ? "(no notes in this version)" : notes);
  }
  t.note = std::to_string(vs.size()) + " versions, current " + (cur.empty() ? "-" : cur) +
           (said.empty() ? "" : ". " + join(said, "; ")) + ". Read only: a rollback is the owner's command  osa ai memory rollback " + core + " VERSION  (it adds a version)";
  if(t.rows.empty()) t.add({"", "", "no versions"});
  return t;
}

// ---------------- News ----------------

void NewsTail::open(const std::string &data, const std::string &osa_data, const std::string &day) {
  std::string prod_root = (fs::path(data) / "news" / "items" / (day + ".jsonl")).string();
  std::string osa = (fs::path(osa_data) / "db" / "news" / "store" / day / "news.jsonl").string();
  std::string old = (fs::path(osa_data) / "news" / "store" / day / "news.jsonl").string();
  std::string p, src;
  if(fs::exists(prod_root)) p = prod_root, src = "osa_prod news store";
  else if(fs::exists(osa)) p = osa, src = "old_osa news store (read only)";
  else if(fs::exists(old)) p = old, src = "old_osa news store (read only)";
  if(p == path_ && day == day_) return;
  path_ = p;
  source_ = src;
  day_ = day;
  offset_ = 0;
  bad_ = 0;
  rows_.clear();
  at_.clear();
}

bool NewsTail::refresh() {
  if(path_.empty()) return false;
  std::ifstream in(path_, std::ios::binary);
  if(!in) return false;
  in.seekg(0, std::ios::end);
  long long size = static_cast<long long>(in.tellg());
  if(size < offset_) {   // rewritten: read again from the start
    offset_ = 0;
    rows_.clear();
    at_.clear();
    bad_ = 0;
  }
  if(size == offset_) return false;
  in.seekg(offset_);
  std::string buf(static_cast<size_t>(size - offset_), '\0');
  in.read(&buf[0], static_cast<std::streamsize>(buf.size()));
  size_t end = buf.rfind('\n');
  if(end == std::string::npos) return false;   // only a torn (in progress) line: wait for its end
  bool changed = false;
  size_t pos = 0;
  while(pos <= end) {
    size_t nl = buf.find('\n', pos);
    std::string line = buf.substr(pos, nl - pos);
    pos = nl + 1;
    if(line.empty()) continue;
    news::Item it;
    if(!news::from_line(line, it)) {
      bad_++;
      continue;
    }
    NewsRow r;
    r.id = it.id;
    r.t = it.time;
    r.time = ts_et(it.time);
    r.title = it.title;
    r.summary = it.summary;
    r.url = it.url;
    r.publisher = it.publisher;
    r.api = it.api;
    r.apis = it.apis;
    r.rating = it.rating;
    r.rule = it.rating_rule;
    r.kind = it.kind;
    r.symbols = it.symbols;
    r.tags = it.tags;
    auto f = at_.find(r.id);
    if(f == at_.end()) {
      at_[r.id] = rows_.size();
      rows_.push_back(std::move(r));
    } else {
      rows_[f->second] = std::move(r);
    }
    changed = true;
  }
  offset_ += static_cast<long long>(end + 1);
  if(changed) apply_hot();
  return changed;
}

static int rating_rank(const std::string &r) {
  static const std::map<std::string, int> k = {{"explode", 6}, {"up_lot", 5}, {"up_little", 4},
                                               {"down_little", 3}, {"down_lot", 2}, {"dumped", 1}};
  auto it = k.find(r);
  return it == k.end() ? 0 : it->second;
}

bool NewsTail::refresh_hot(const std::string &osa_data) {
  std::string p = (fs::path(osa_data) / "news" / "hot" / "hot_list.json").string();
  long long m = mtime_of(p);
  if(m == hot_mtime_) return false;
  hot_mtime_ = m;
  hot_.clear();
  J doc;
  if(m >= 0 && read_json(p, doc) && doc.is_object())
    for(const J &e : doc.value("items", J::array())) {
      std::string id = js(e, "id");
      if(id.empty()) continue;
      auto it = hot_.find(id);
      if(it == hot_.end() || rating_rank(js(e, "rating")) > rating_rank(js(it->second, "rating"))) hot_[id] = e;
    }
  apply_hot();
  return true;
}

void NewsTail::apply_hot() {
  for(NewsRow &r : rows_) {
    auto it = hot_.find(r.id);
    r.hot = it != hot_.end();
    if(!r.hot) {
      r.hot_verdict = r.hot_rating_after = r.hot_detail = "";
      continue;
    }
    J chk = it->second.value("check", J::object());
    r.hot_verdict = js(chk, "verdict");
    r.hot_rating_after = js(chk, "rating_after");
    r.hot_detail = it->second.dump(1);
  }
}

std::string news_session(Ts t) {
  int m = cal::to_et(t).minute;
  if(m >= 4 * 60 && m < 9 * 60 + 30) return "pre";
  if(m >= 9 * 60 + 30 && m < 16 * 60) return "day";
  if(m >= 16 * 60 && m < 20 * 60) return "after";
  return "overnight";
}

std::vector<const NewsRow *> filter_news(const std::vector<NewsRow> &items, const NewsFilter &f) {
  std::vector<const NewsRow *> out;
  for(const NewsRow &r : items) {
    if(!f.rating.empty() && r.rating != f.rating) continue;
    if(!f.api.empty() && r.api != f.api && std::find(r.apis.begin(), r.apis.end(), f.api) == r.apis.end()) continue;
    if(!f.session.empty() && news_session(r.t) != f.session) continue;
    if(!f.ticker.empty() && std::find(r.symbols.begin(), r.symbols.end(), f.ticker) == r.symbols.end()) continue;
    if(f.hot_only && !r.hot) continue;
    out.push_back(&r);
  }
  std::stable_sort(out.begin(), out.end(), [](const NewsRow *a, const NewsRow *b) { return a->t > b->t; });
  return out;
}

std::string news_detail(const NewsRow &r) {
  std::string s = r.title + "\n\n" + r.time + " ET   " + join(r.symbols, ", ") + "\npublisher " + r.publisher + "   sources " +
                  join(r.apis.empty() ? std::vector<std::string>{r.api} : r.apis, ", ") + "   kind " + r.kind +
                  (r.tags.empty() ? "" : "   tags " + join(r.tags, ", ")) + "\nrating " + (r.rating.empty() ? "-" : r.rating) +
                  (r.rule.empty() ? "" : " (" + r.rule + ")") + "\n";
  if(!r.summary.empty()) s += "\n" + r.summary + "\n";
  if(!r.url.empty()) s += "\n" + r.url + "\n";
  if(r.hot) s += "\nHOT: check " + r.hot_verdict + (r.hot_rating_after.empty() ? "" : ", rating after the check " + r.hot_rating_after) +
                 "\n" + r.hot_detail + "\n";
  return s;
}

std::vector<std::string> news_days(const std::string &data, const std::string &osa_data) {
  std::set<std::string> all;
  for(const std::string &d : dated((fs::path(data) / "news" / "items").string(), "", ".jsonl", false)) all.insert(d);
  for(const std::string &d : dated((fs::path(osa_data) / "db" / "news" / "store").string(), "", "", true)) all.insert(d);
  for(const std::string &d : dated((fs::path(osa_data) / "news" / "store").string(), "", "", true)) all.insert(d);
  return std::vector<std::string>(all.rbegin(), all.rend());
}

InfoTable read_news_sources(const std::string &data, Ts now) {
  InfoTable t;
  t.cols = {{"<Source", 110}, {"<State", 90}, {"<Last success", 160}, {"<Last new item", 160}, {"Fails", 50}, {"<Next try", 160},
            {"Today", 80}, {"<Last error", 420}};
  J overall;
  bool have = read_json((fs::path(data) / "news" / "status.json").string(), overall) && overall.is_object();
  J srcs = have ? overall.value("sources", J::object()) : J::object();
  std::error_code ec;
  std::vector<std::string> names;
  for(const auto &e : fs::directory_iterator(fs::path(data) / "news" / "status", ec))
    if(e.path().extension() == ".json") names.push_back(e.path().stem().string());
  std::sort(names.begin(), names.end());
  for(const std::string &n : names) {
    J s;
    read_json((fs::path(data) / "news" / "status" / (n + ".json")).string(), s);
    J o = srcs.value(n, J::object());
    std::string state = o.value("stale", false) ? "STALE" : o.value("failing", false) ? "FAILING" : srcs.contains(n) ? "ok" : "not checked";
    t.add({n, state, ts_et(jll(s, "last_success")), ts_et(jll(s, "last_new_at")), js(s, "failures_in_row"), ts_et(jll(s, "next_try")),
           js(s, "items_today") + " / " + js(s, "new_today"), js(s, "last_error")},
          s.dump(1));
  }
  if(!have) t.note = "news: no check yet (news/status.json)";
  else {
    long age = static_cast<long>(now - jll(overall, "time"));
    t.note = std::string("news ") + (overall.value("stale", false) ? "STALE: " + js(overall, "reason") : "ok") + ", checked " +
             js(overall, "time_et") + " (" + std::to_string(age / 60) + " min ago)";
    t.warn = overall.value("stale", false) || age > 15 * 60;
  }
  for(const auto &r : data::read_service_rows(data))
    if(r.service == "news") {
      t.note += "   chain: " + data::row_text(r);
      if(r.level != data::Level::Pass && r.level != data::Level::None && r.level != data::Level::Disabled) t.warn = true;   // disabled: not used, no warning
    }
  if(t.rows.empty()) t.add({"", "no source status yet (news/status/<source>.json)"});
  return t;
}

}  // namespace osagui
