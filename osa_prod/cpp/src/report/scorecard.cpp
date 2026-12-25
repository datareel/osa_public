// SPDX-License-Identifier: GPL-3.0-or-later
#include "scorecard.h"

#include <algorithm>
#include <cstdio>
#include <filesystem>
#include <map>

#include "calendar.h"
#include "session.h"
#include "trade_memory.h"

namespace fs = std::filesystem;

namespace osa {

static double cents(double v) { return std::round(v * 100) / 100; }
static J num_or_null(double v, int dp = 2) {
  if(!std::isfinite(v)) return J(nullptr);
  double f = dp == 1 ? 10 : 100;
  return J(std::round(v * f) / f);
}

std::string fmt_dollars(double v) {
  char b[48];
  double c = cents(v);
  if(c == 0) return "0.00";
  std::snprintf(b, sizeof b, "%+.2f", c);
  return b;
}

std::string fmt_pct(double v) {
  if(!std::isfinite(v)) return "-";
  char b[16];
  std::snprintf(b, sizeof b, "%.0f%%", v);
  return b;
}

static std::string color_of(double net) {
  double c = cents(net);
  return c > 0 ? "green" : c < 0 ? "red" : "flat";
}

std::string DayResult::color() const { return color_of(net); }

J DayResult::to_json() const {
  return J{{"day", day},       {"realized", cents(realized)}, {"ai_cost", cents(ai_cost)}, {"net", cents(net)},
           {"color", color()}, {"traded", traded()},          {"round_trips", round_trips}, {"wins", wins},
           {"losses", losses}, {"finished", finished}};
}

DayResult read_day_result(const std::string &folder, const std::string &day) {
  DayResult r;
  r.day = day;
  J s;
  bool have_summary = read_json(folder + "/summary.json", s) && s.is_object();
  if(have_summary) {
    r.finished = true;
    r.realized = s.value("realized", 0.0);
    r.round_trips = s.value("round_trips", 0);
    r.wins = s.value("wins", 0);
    r.losses = s.value("losses", 0);
    if(s.contains("trades") && s["trades"].is_array()) r.trades = s["trades"];
  } else if(fs::exists(folder + "/journal.jsonl")) {
    // in progress: the journal rebuilt by the Session's own recovery
    CoreConfig cfg;
    cal::Date d;
    cal::parse_date(day, d);
    Session ses(cfg, folder, d);
    if(ses.recover()) {
      const DayState &st = ses.day_state();
      r.realized = dollars(st.realized);
      for(const ClosedTrade &c : st.closed) {
        r.round_trips++;
        if(c.pnl > 0) r.wins++;
        if(c.pnl < 0) r.losses++;
        J t{{"symbol", c.symbol}, {"pnl", dollars(c.pnl)}};
        if(c.side == Dir::Short) t["side"] = "short";
        r.trades.push_back(t);
      }
    }
  }
  // the AI cost
  if(have_summary && s.contains("ai_cost_usd") && s["ai_cost_usd"].is_number()) {
    r.ai_cost = s["ai_cost_usd"].get<double>();
  } else {
    bool any = false;
    for(const J &x : read_jsonl(folder + "/inputs.jsonl"))
      if(x.value("type", "") == "ai") {
        any = true;
        if(x.contains("cost_usd") && x["cost_usd"].is_number()) r.ai_cost += x["cost_usd"].get<double>();
      }
    if(!any) {
      std::error_code ec;
      for(auto it = fs::directory_iterator(folder + "/ai", ec); !ec && it != fs::directory_iterator(); it.increment(ec)) {
        std::string n = it->path().filename().string();
        if(n.rfind("reply_", 0) != 0 || it->path().extension() != ".json") continue;
        J j;
        if(read_json(it->path().string(), j) && j.is_object() && j.contains("total_cost_usd") && j["total_cost_usd"].is_number())
          r.ai_cost += j["total_cost_usd"].get<double>();
      }
    }
  }
  r.net = r.realized - r.ai_cost;
  return r;
}

std::vector<DayResult> read_core_days(const std::string &prod_data, const std::string &core, const std::string &upto) {
  std::vector<std::string> names;
  std::error_code ec;
  fs::path root = fs::path(prod_data) / "cores" / core;
  for(auto it = fs::directory_iterator(root, ec); !ec && it != fs::directory_iterator(); it.increment(ec)) {
    std::string n = it->path().filename().string();
    cal::Date d;
    if(!it->is_directory() || !cal::parse_date(n, d) || cal::iso(d) != n) continue;
    if(!upto.empty() && n > upto) continue;
    names.push_back(n);
  }
  std::sort(names.begin(), names.end());
  std::vector<DayResult> out;
  for(const std::string &n : names) out.push_back(read_day_result((root / n).string(), n));
  return out;
}

// ---------------- calendar helpers ----------------

static cal::Date date_of(const std::string &s) {
  cal::Date d;
  cal::parse_date(s, d);
  return d;
}
static std::string add_days(const std::string &s, long n) { return cal::iso(cal::civil_from_days(cal::days_from_civil(date_of(s)) + n)); }

std::string week_of(const std::string &day) {
  int wd = cal::weekday(date_of(day));   // 0 Sunday
  int back = wd == 0 ? 6 : wd - 1;
  return add_days(day, -back);
}

std::string week_last_trading_day(const std::string &monday) {
  std::string last;
  for(int i = 0; i < 5; i++) {
    std::string d = add_days(monday, i);
    if(cal::is_trading_day(date_of(d))) last = d;
  }
  return last;
}

std::vector<std::string> trading_days_back(const std::string &asof, int n) {
  std::vector<std::string> v;
  std::string d = asof;
  for(int guard = 0; static_cast<int>(v.size()) < n && guard < n * 3 + 20; guard++) {
    if(cal::is_trading_day(date_of(d))) v.push_back(d);
    d = add_days(d, -1);
  }
  std::reverse(v.begin(), v.end());
  return v;
}

std::string next_trading_day(const std::string &day) {
  std::string d = day;
  for(int i = 0; i < 15; i++) {
    d = add_days(d, 1);
    if(cal::is_trading_day(date_of(d))) return d;
  }
  return d;
}

// ---------------- weeks and windows ----------------

std::string WeekResult::color() const { return color_of(net); }

J WeekResult::to_json() const {
  return J{{"week", week}, {"net", cents(net)}, {"color", color()}, {"days", days}, {"traded", traded},
           {"green", green}, {"red", red}, {"complete", complete}};
}

std::vector<WeekResult> week_results(const std::vector<DayResult> &days, const std::string &asof) {
  std::map<std::string, WeekResult> w;
  std::map<std::string, bool> last_finished;
  for(const DayResult &d : days) {
    if(!asof.empty() && d.day > asof) continue;
    WeekResult &x = w[week_of(d.day)];
    x.week = week_of(d.day);
    x.days++;
    x.net += d.net;
    if(d.traded()) x.traded++;
    if(d.color() == "green") x.green++;
    if(d.color() == "red") x.red++;
    last_finished[d.day] = d.finished;
  }
  std::vector<WeekResult> out;
  for(auto &kv : w) {
    std::string last = week_last_trading_day(kv.first);
    WeekResult x = kv.second;
    if(asof.empty() || last < asof) x.complete = true;
    else if(last == asof) x.complete = last_finished.count(last) && last_finished[last];
    out.push_back(x);
  }
  return out;
}

J WindowScore::to_json() const {
  return J{{"days", days}, {"traded", traded}, {"green", green}, {"red", red}, {"win_pct", num_or_null(win_pct, 1)},
           {"net", cents(net)}, {"worst", cents(worst)}, {"worst_day", worst_day}, {"red_weeks", red_weeks}};
}

WindowScore window_score(const std::vector<DayResult> &days, const std::set<std::string> &window) {
  WindowScore s;
  std::map<std::string, double> weeks;
  for(const DayResult &d : days) {
    if(!window.count(d.day)) continue;
    s.days++;
    s.net += d.net;
    weeks[week_of(d.day)] += d.net;
    if(d.traded()) s.traded++;
    if(d.color() == "green") s.green++;
    if(d.color() == "red") {
      s.red++;
      if(d.net < s.worst) {
        s.worst = d.net;
        s.worst_day = d.day;
      }
    }
  }
  if(s.traded) s.win_pct = 100.0 * s.green / s.traded;
  for(const auto &kv : weeks)
    if(color_of(kv.second) == "red") s.red_weeks++;
  return s;
}

// ---------------- the scorecard ----------------

J Scorecard::to_json() const {
  J w = J::array();
  for(const WeekResult &x : weeks) w.push_back(x.to_json());
  J j{{"core", core},
      {"model", model},
      {"asof", asof},
      {"production", production},
      {"days", days},
      {"traded", traded},
      {"green", green},
      {"red", red},
      {"flat", flat},
      {"win_pct", num_or_null(win_pct, 1)},
      {"rolling10", r10.to_json()},
      {"longest_red_streak", longest_red_streak},
      {"red_streak", red_streak},
      {"avg_green", num_or_null(avg_green)},
      {"avg_red", num_or_null(avg_red)},
      {"net", cents(net)},
      {"worst", cents(worst)},
      {"worst_day", worst_day},
      {"max_daily_loss", num_or_null(max_daily_loss)},
      {"worst_vs_limit_pct", num_or_null(worst_vs_limit_pct, 1)},
      {"weeks", w},
      {"red_weeks", red_weeks},
      {"red_weeks_in_row", red_weeks_in_row}};
  j["today"] = have_today ? today.to_json() : J(nullptr);
  return j;
}

std::string Scorecard::line() const {
  std::string s;
  if(have_today)
    s += "day " + fmt_dollars(today.net) + " " + today.color() + (today.finished ? "" : " (in progress)") + "; ";
  s += "win days " + fmt_pct(win_pct) + " (" + std::to_string(green) + " of " + std::to_string(traded) + " traded), rolling 10 " +
       fmt_pct(r10.win_pct) + "; longest red streak " + std::to_string(longest_red_streak) + " (now " + std::to_string(red_streak) +
       "); avg green " + (std::isfinite(avg_green) ? fmt_dollars(avg_green) : "-") + " vs avg red " +
       (std::isfinite(avg_red) ? fmt_dollars(avg_red) : "-") + "; worst " + fmt_dollars(worst) +
       (worst_day.empty() ? "" : " (" + worst_day + ")");
  if(std::isfinite(max_daily_loss))
    s += " vs max_daily_loss " + fmt_dollars(-max_daily_loss) + " (" + fmt_pct(worst_vs_limit_pct) + ")";
  s += "; net " + fmt_dollars(net);
  return s;
}

Scorecard score_days(const std::string &core, const std::vector<DayResult> &all, const std::string &asof, double max_daily_loss) {
  Scorecard c;
  c.core = core;
  c.asof = asof;
  c.max_daily_loss = max_daily_loss;
  std::vector<DayResult> days;
  for(const DayResult &d : all)
    if(asof.empty() || d.day <= asof) days.push_back(d);
  double gsum = 0, rsum = 0;
  int run = 0;
  for(const DayResult &d : days) {
    c.days++;
    c.net += d.net;
    std::string col = d.color();
    if(d.traded()) c.traded++;
    if(col == "green") {
      c.green++;
      gsum += d.net;
    } else if(col == "red") {
      c.red++;
      rsum += d.net;
      if(d.net < c.worst) {
        c.worst = d.net;
        c.worst_day = d.day;
      }
    } else {
      c.flat++;
    }
    run = col == "red" ? run + 1 : 0;
    c.longest_red_streak = std::max(c.longest_red_streak, run);
    if(d.day == asof) {
      c.have_today = true;
      c.today = d;
    }
  }
  c.red_streak = run;
  if(c.traded) c.win_pct = 100.0 * c.green / c.traded;
  if(c.green) c.avg_green = gsum / c.green;
  if(c.red) c.avg_red = rsum / c.red;
  if(std::isfinite(max_daily_loss) && max_daily_loss > 0) c.worst_vs_limit_pct = c.worst < 0 ? -c.worst / max_daily_loss * 100.0 : 0;
  std::vector<std::string> w10 = trading_days_back(asof, 10);
  c.r10 = window_score(days, std::set<std::string>(w10.begin(), w10.end()));
  c.weeks = week_results(days, asof);
  int wrun = 0;
  for(const WeekResult &w : c.weeks) {
    if(!w.complete) continue;
    if(w.color() == "red") {
      c.red_weeks++;
      wrun++;
    } else {
      wrun = 0;
    }
  }
  c.red_weeks_in_row = wrun;
  return c;
}

// ---------------- the old OSA baseline ----------------

J Baseline::to_json() const {
  return J{{"label", label}, {"ledger", ledger}, {"days", days}, {"traded", traded}, {"up", up}, {"down", down},
           {"net", cents(net)}, {"by_day", by_day}};
}

std::string Baseline::line() const {
  return label + " up " + std::to_string(up) + " of " + std::to_string(traded) + " traded days, net " + fmt_dollars(net) +
         " (the old OSA, " + std::to_string(days) + " days)";
}

Baseline old_osa_baseline(const std::string &osa_data, const std::string &osa_core, const std::vector<std::string> &days,
                           const std::string &label) {
  Baseline b;
  b.label = label;
  fs::path dir = osa_core.empty() ? fs::path(osa_data) / "trading/webull/paper"   // no-feeds-ok: the old OSA's ledger folder (a file read)
                                  : fs::path(osa_data) / "cores" / osa_core / "trading/webull/virtual";   // no-feeds-ok: ledger folder
  b.ledger = osa_core.empty() ? "production" : osa_core;
  for(const std::string &d : days) {
    double pnl = 0;
    int trips = 0;
    bool any = false;
    for(const std::string &f : {d + ".jsonl", d + "_short.jsonl"}) {
      fs::path p = dir / f;
      if(!fs::exists(p)) continue;
      any = true;
      for(const TradeRecord &r : old_osa_round_trips(p.string(), b.ledger, "", d)) {
        pnl += r.pnl;
        trips++;
      }
    }
    if(!any) continue;
    b.days++;
    b.net += pnl;
    if(trips > 0) {
      b.traded++;
      if(color_of(pnl) == "green") b.up++;
      if(color_of(pnl) == "red") b.down++;
    }
    b.by_day[d] = J{{"pnl", cents(pnl)}, {"trips", trips}};
  }
  return b;
}

}  // namespace osa
