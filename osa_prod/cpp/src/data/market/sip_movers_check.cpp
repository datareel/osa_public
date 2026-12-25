// SPDX-License-Identifier: GPL-3.0-or-later
#include "sip_movers_check.h"

#include <algorithm>
#include <cmath>
#include <filesystem>
#include <map>
#include <set>

#include "calendar.h"
#include "json_io.h"
#include "lists_common.h"
#include "sip_picks_feed.h"

namespace osa::market::gather {
namespace fs = std::filesystem;
namespace P = lists::picks;

namespace {
constexpr long long kTop = 20;        // sip.finviz_check_top's default
constexpr Ts kWakeAge = 15 * 60;

OJ clean(double v) { return std::isfinite(v) ? OJ(std::round(v * 1e6) / 1e6) : OJ(nullptr); }
lists::Csv csv_of(const std::string &path) {
  std::string text;
  read_text(path, text);
  return lists::parse_csv(text);
}
std::string trimmed(const std::string &s) {
  size_t a = s.find_first_not_of(" \t\r\n"), b = s.find_last_not_of(" \t\r\n");
  return a == std::string::npos ? "" : s.substr(a, b - a + 1);
}
// at most n bytes, never half a character
std::string cut(std::string s, size_t n) {
  if(s.size() <= n) return s;
  while(n > 0 && (static_cast<unsigned char>(s[n]) & 0xC0) == 0x80) n--;
  return s.substr(0, n);
}
struct Mover {
  P::Gainer g;
  bool seen = true;   // in the run's own screen
};
}  // namespace

OJ movers_check(const MoversInput &in, const screens::DFrame &gainers, const OJ &settings) {
  OJ state = OJ::object();
  try {
    std::error_code ec;
    const std::string run_dir = in.out_root + "/var/osa_sip_run_cpp", state_path = run_dir + "/finviz_check_state.json";
    if(fs::exists(run_dir + "/finviz_check.off", ec)) {
      state["off"] = "finviz_check.off";
      return state;
    }
    long long top = kTop;
    if(settings.contains("model_params") && settings["model_params"].is_object() && settings["model_params"].contains("sip")) {
      const OJ &sip = settings["model_params"]["sip"];
      if(sip.is_object() && sip.contains("finviz_check_top") && sip["finviz_check_top"].is_number()) top = static_cast<long long>(sip["finviz_check_top"].get<double>());
    }
    const std::string internal = in.data_root + "/var/internal/screeners/sip/reports/";
    std::string cand, text;
    read_text(internal + "sip_candidates.csv", cand);
    OJ hot = OJ::array();
    if(read_text(in.inputs_dir + "/news_hot.json", text)) {
      OJ h = OJ::parse(text, nullptr, false);
      if(h.is_array()) hot = h;
    }
    const P::FeedRules rules = feed_rules(settings, hot, cand);

    // what the run did: the lists it published, the rows it scored, the names its screens held
    std::map<std::string, std::vector<std::string>> listed;
    for(const auto &nf : std::vector<std::pair<std::string, std::string>>{{"day", "sip_daytrade_top10.csv"}, {in.phase, "sip_daytrade_top10_" + in.phase + ".csv"}}) {
      const lists::Csv c = csv_of(internal + nf.second);
      for(size_t r = 0; r < c.rows.size(); r++) {
        const std::string t = c.cell(r, c.col("Ticker"));
        if(!t.empty() && (listed[t].empty() || listed[t].back() != nf.first)) listed[t].push_back(nf.first);
      }
    }
    const lists::Csv scored = lists::parse_csv(cand);
    std::map<std::string, size_t> row_of;
    for(size_t r = 0; r < scored.rows.size(); r++) row_of[scored.cell(r, scored.col("Ticker"))] = r;

    std::vector<Mover> movers;
    std::set<std::string> screened;
    for(const P::Gainer &g : feed_gainers(gainers, in.phase, false)) {
      screened.insert(g.ticker);
      if(g.rank <= top) movers.push_back({g, true});
    }
    // the other pair of eyes: names the five minute scan woke the run for that its screens do not hold
    OJ wake;
    if(!in.wake_file.empty() && read_text(in.wake_file, text)) wake = OJ::parse(text, nullptr, false);
    Ts at = 0;
    if(wake.is_object() && wake.value("phase", std::string()) == in.phase && wake.contains("rows") && wake["rows"].is_array() &&
       cal::parse_time(wake.value("at", std::string()).substr(0, 19) + "Z", at) && at <= in.now && in.now - at <= kWakeAge)
      for(const OJ &r : wake["rows"]) {
        P::Gainer g;
        g.ticker = screens::cstr(r, "Ticker");
        if(g.ticker.empty() || screened.count(g.ticker)) continue;
        g.price = screens::cnum(r, "Price");
        g.change = screens::cnum(r, "Change");
        g.volume = g.price > 0 ? std::round(screens::cnum(r, "Dollar_Volume") / g.price) : NAN;
        movers.push_back({g, false});
      }

    const P::Naive local = P::naive_of(in.now);
    OJ base = OJ::object();
    const std::string iso = P::iso(local);
    base["day"] = iso.substr(0, 10);
    base["at"] = iso;
    base["stamp"] = in.stamp;
    base["phase"] = in.phase;
    std::string lines;
    OJ counts = OJ{{"listed", 0}, {"analyzed-not-listed", 0}, {"screened-not-analyzed", 0}, {"missed", 0}}, missing = OJ::array();
    for(const Mover &m : movers) {
      std::string outcome, reason;
      const auto l = listed.find(m.g.ticker);
      const auto a = row_of.find(m.g.ticker);
      if(l != listed.end()) {
        outcome = "listed";
        for(const std::string &x : l->second) reason += (reason.empty() ? "on the " : " and ") + x;
        reason += " list";
      } else if(a != row_of.end()) {
        double s = 0;
        outcome = "analyzed-not-listed";
        reason = lists::parse_float_text(scored.cell(a->second, scored.col("SIP_Score")), s) ? "SIP score " + lists::fmt("%.0f", s) : "not scored";
        for(const char *k : {"Tech_Refusal", "Tech_Reasons"}) {
          const std::string v = trimmed(scored.cell(a->second, scored.col(k)));
          if(v.empty()) continue;
          reason += "; " + cut(v, 120);
          break;
        }
      } else if(m.seen) {
        outcome = "screened-not-analyzed";
        reason = "in our screens, below the analysis cut";
      } else {
        outcome = "missed";
        reason = "in the five minute scan, not in our screens";
      }
      const std::string why = rules.why_not(m.g);
      OJ r = base;
      r["side"] = "gainer";
      r["rank"] = m.seen ? OJ(m.g.rank) : OJ(nullptr);
      r["ticker"] = m.g.ticker;
      r["change"] = clean(m.g.change);
      r["price"] = clean(m.g.price);
      r["volume"] = clean(m.g.volume);
      r["outcome"] = outcome;
      r["reason"] = reason;
      r["tradable"] = why.empty();
      r["not_tradable"] = why;
      r["lists"] = OJ::array();
      if(l != listed.end())
        for(const std::string &x : l->second) r["lists"].push_back(x);
      lines += r.dump() + "\n";
      counts[outcome] = counts[outcome].get<int>() + 1;
      if((!m.seen || m.g.rank <= 10) && why.empty() && l == listed.end()) missing.push_back(m.g.ticker);
    }

    OJ prev;
    if(read_text(state_path, text)) prev = OJ::parse(text, nullptr, false);
    const bool same_day = prev.is_object() && prev.contains("day") && prev["day"] == base["day"] && prev.contains("miss_runs") && prev["miss_runs"].is_object();
    OJ runs = OJ::object(), warn = OJ::array();
    std::vector<std::string> twice;
    for(const OJ &t : missing) {
      const std::string k = t.get<std::string>();
      const int n = same_day && prev["miss_runs"].contains(k) && prev["miss_runs"][k].is_number_integer() ? prev["miss_runs"][k].get<int>() : 0;
      runs[k] = n + 1;
      if(n + 1 >= 2) twice.push_back(k);
    }
    std::sort(twice.begin(), twice.end());
    for(const std::string &t : twice) warn.push_back(t);
    state = base;
    state["counts"] = counts;
    state["missing_top10"] = missing;
    state["miss_runs"] = runs;
    state["warn"] = warn;

    const std::string folder = in.out_root + "/screeners/sip/validation/finviz_check";
    std::string why, day;
    for(char ch : base["day"].get<std::string>())
      if(ch != '-') day += ch;
    fs::create_directories(folder, ec);
    FileMark mark;
    if(!lines.empty() && !locked_read_append(folder + "/" + day + ".jsonl", mark, [&](const std::string &, bool) { return lines; }, &why)) state["error"] = "cannot write the day's file: " + why;
    if(!atomic_write(state_path, state.dump(1) + "\n", &why)) state["error"] = "cannot write the state: " + why;
  } catch(const std::exception &e) {
    state = OJ::object();
    state["error"] = e.what();
  }
  return state;
}

}  // namespace osa::market::gather
