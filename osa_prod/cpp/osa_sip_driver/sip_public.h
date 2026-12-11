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
// sip_public.h: the open website's SIP pages in C++ (the production twin
// of python/osa_sip/osa_sip/public.py + public_charts.py, which stay the
// development versions): from the published CSVs, after each publish,
//
//   sip_daytrade_<phase>_public.inc.html   each session list (pre /
//        regular / post / night) whose CSV is newer than its public copy
//   sip_report_public.inc.html             the Blended tab
//   sip_movers_<phase>_public.inc.html     the gainers tabs
//   charts/*_public.png                    the scrubbed summary and plan
//        charts (no price, no vendor move: the plan as % from the start)
//
// Never a price: a page that would show one of its rows' prices is not
// written (WARNING + var/osa_sip_public_status.json for proc_check).
// OSA_PUBLIC_FRAGMENTS=off skips them.
// ----------------------------------------------------------- //
#ifndef OSA_SIP_DRIVER_PUBLIC_H
#define OSA_SIP_DRIVER_PUBLIC_H

#include <sys/stat.h>

#include <functional>
#include <regex>

#include "sip_run_charts.h"
#include "fillcheck.h"

namespace sippublic {

using siprun::json;
using siprun::Row;
using siprun::opt;
namespace fs = std::filesystem;

inline std::function<void(const std::string &, const std::string &)> log_fn = [](const std::string &, const std::string &) {};

inline bool enabled() {
  const char *v = getenv("OSA_PUBLIC_FRAGMENTS");
  std::string s = v ? v : "on";
  for(auto &c : s) c = (char)std::tolower((unsigned char)c);
  s.erase(0, s.find_first_not_of(" \t\r\n"));
  while(!s.empty() && std::isspace((unsigned char)s.back())) s.pop_back();
  return !(s == "off" || s == "0" || s == "no" || s == "false");
}

inline const std::map<std::string, std::string> &RISK_BADGE() {
  static const std::map<std::string, std::string> m = {{"High", "osa-sell"}, {"Moderate", "osa-warn"}, {"Low", "osa-buy"}};
  return m;
}
struct Heading { std::string name, hours; };
inline Heading heading_of(const std::string &phase) {
  if(phase == "pre") return {"Pre-market top", "4:00-9:30 AM ET"};
  if(phase == "post") return {"After-hours top", "4:00-8:00 PM ET"};
  if(phase == "night") return {"Overnight top", "8:00 PM-4:00 AM ET"};
  return {"Day top", "9:30 AM-4:00 PM ET"};
}
inline std::string session_by(const std::string &phase) {
  if(phase == "pre") return "9:25 AM";
  if(phase == "post") return "7:55 PM";
  if(phase == "night") return "4:00 AM";
  return "3:55 PM";
}

inline opt rel(const json &value, const json &base) {           // _rel
  opt v = siprun::num(value), b = siprun::num(base);
  if(!v || !b || !*b) return std::nullopt;
  return *v / *b - 1;
}
inline std::string P(opt x, bool sign = true) { return x ? siprun::pct(*x, 1, sign) : "&ndash;"; }   // _p

struct Plan { opt add, stop, blend; opt targets[4]; };
inline Plan plan_pct(const Row &r) {
  Plan p;
  const json &buy = siprun::get(r, "Buy_Start");
  p.add = rel(siprun::get(r, "Add_Price"), buy);
  p.stop = rel(siprun::get(r, "Stop_Exit"), buy);
  for(int i = 0; i < 4; i++) p.targets[i] = rel(siprun::get(r, "Sell_Target_" + std::to_string(i + 1)), buy);
  p.blend = rel(siprun::get(r, "Average_Entry"), buy);
  return p;
}

inline std::vector<std::string> public_rules(const std::string &phase, const Plan &p) {
  std::vector<std::string> out;
  out.push_back("EXIT the whole position if it trades " + P(p.stop ? opt(-*p.stop) : std::nullopt, false) +
                " below the start price; never add below the stop.");
  if(p.targets[1]) out.push_back("After Target 2 (" + P(p.targets[1]) + ") move the stop up to your blended cost: never let a winner turn "
                                 "into a loss.");
  if(phase == "pre" || phase == "post")
    out.push_back("Extended-hours trading is thin: limit orders only, a stop order does not trigger, so watch "
                  "the stop yourself. Size smaller than in the regular session.");
  out.push_back("It is a day trade: be out by " + session_by(phase.empty() ? "regular" : phase) + ", win or lose.");
  return out;
}

inline std::vector<std::string> list_of(const Row &r, const char *k) {
  std::vector<std::string> o;
  const json &v = siprun::get(r, k);
  if(v.is_array()) for(auto &x : v) o.push_back(siprun::py_str_of(x));
  return o;
}
inline bool truthy(const json &v) {
  return !(v.is_null() || (v.is_boolean() && !v.get<bool>()) || (v.is_number() && v.get<double>() == 0) ||
           (v.is_string() && v.get<std::string>().empty()) || ((v.is_array() || v.is_object()) && v.empty()));
}
inline std::string lower(std::string s) { for(auto &c : s) c = (char)std::tolower((unsigned char)c); return s; }
inline std::string fmt1(double v) { return siprun::fmtf(v, 1); }

inline std::string card(const Row &r, const std::string &phase, const std::string &chart) {
  using siprun::badge;
  using siprun::esc;
  using siprun::esc_s;
  std::string name = esc(siprun::get(r, "Ticker"));
  Plan p = plan_pct(r);
  std::string sessions;
  std::vector<std::string> ss = list_of(r, "Sessions");
  for(auto &s : ss) sessions += badge(json(s), "osa-buy");
  const json &gs = siprun::get(r, "Gainer_Slot");
  if(gs.is_boolean() && gs.get<bool>())
    sessions = badge(json("Top " + (!ss.empty() ? lower(ss[0]) : std::string("session")) + " gainer"), "osa-buy") + sessions;
  std::string targets;
  for(int i = 0; i < 4; i++)
    targets += "<li><b>" + (i == 3 ? std::string("Peak") : "Target " + std::to_string(i + 1)) + "</b> " + P(p.targets[i]) + "</li>";
  opt risk = siprun::num(siprun::get(r, "Risk_From_Average_Pct")), rr = siprun::num(siprun::get(r, "Reward_Risk"));
  std::string windows;
  for(auto lk : std::vector<std::pair<std::string, std::string>>{{"Low (buy)", "Entry_Window"}, {"High (peak)", "Peak_Window"},
                                                                 {"Bounce (2nd high)", "Bounce_Window"}}) {
    const json &v = siprun::get(r, lk.second);
    if(truthy(v)) windows += "<div><span>" + esc_s(lk.first) + "</span><b>" + esc(v) + "</b></div>";
  }
  siprun::BuySell bs = siprun::buy_sell_windows(r);
  std::string timing_note = bs.has_sell ? "Buy the dip around <b>" + esc_s(bs.buy) + "</b>, sell into the first high after it, around <b>" +
                                          esc_s(bs.sell) + "</b>." : "";
  std::string timing = !windows.empty() ? "<div class=\"osa-dt-timing\">" + windows + "</div><p class=\"osa-small osa-dt-timing-note\">" +
                                          timing_note + " Times learned from recent sessions.</p>" : "";
  const json &sv = siprun::get(r, "Entry_Style");
  std::string style = truthy(sv) ? siprun::py_str_of(sv) : "";
  std::string style_cls = style == "Full size" ? "osa-buy" : style == "Scale in" ? "osa-warn" : style == "Hold off" ? "osa-sell" : "";
  std::string style_html = !style.empty() ? "<p class=\"osa-dt-style\">" + badge(json("Entry: " + style), style_cls.c_str()) + "</p>" : "";
  std::vector<std::string> warns;
  static const std::regex digit("\\d");
  for(auto &w : list_of(r, "Warnings")) if(!std::regex_search(w, digit)) warns.push_back(w);
  std::string warn_html;
  if(!warns.empty()) {
    warn_html = "<div class=\"osa-dt-warn\" role=\"alert\"><b>Warning</b><ul>";
    for(auto &w : warns) warn_html += "<li>" + esc_s(w) + "</li>";
    warn_html += "</ul></div>";
  }
  std::string rules;
  for(auto &x : public_rules(phase, p)) rules += "<li>" + x + "</li>";
  json collapse = r.contains("Collapse_Risk") ? r["Collapse_Risk"] : json("");
  std::string cstr = siprun::py_str_of(collapse);
  auto rb = RISK_BADGE().find(collapse.is_string() ? collapse.get<std::string>() : std::string("\x01"));
  std::string rcls = rb == RISK_BADGE().end() ? "" : rb->second;
  opt score = siprun::num(siprun::get(r, "Day_Trade_Score"));
  std::string fig = !chart.empty() ? "<figure class=\"osa-dt-chart\"><img class=\"osa-zoom\" src=\"charts/" + esc_s(chart) + "\" alt=\"" + name +
                                     " plan in % from the start price\" loading=\"lazy\"></figure>" : "";
  return "<div class=\"osa-card osa-dt\">\n"
         "<div class=\"osa-dt-head\"><span class=\"osa-dt-rank\">" + esc(r.contains("DT_Rank") ? r["DT_Rank"] : json("")) + "</span><h3>" + name + "</h3>\n"
         "<span class=\"osa-muted osa-dt-company\">" + esc(truthy(siprun::get(r, "Company")) ? siprun::get(r, "Company") : json("")) + "</span>\n"
         "<span class=\"osa-dt-score\" title=\"Day trade score 0-100\">" + siprun::fmtf(score && *score ? *score : 0.0, 0) + "</span></div>\n"
         "<div class=\"osa-badges\">" + sessions + badge(json("Collapse risk " + lower(cstr)), rcls.c_str()) + "</div>\n"
         "<div class=\"osa-dt-plan\">\n"
         "<div class=\"osa-dt-buy\"><span>Start position</span><b>the start price</b>\n"
         "<span>Add (cost remediation)</span><b>" + P(p.add) + "</b></div>\n"
         "<div class=\"osa-dt-stop\"><span>Stop / exit</span><b>" + P(p.stop) + "</b>\n"
         "<span>Risk from blended cost " + (risk ? P(risk, false) : std::string("&ndash;")) + "</span></div>\n"
         "<div class=\"osa-dt-sell\"><span>Sell a quarter at each</span><ol>" + targets + "</ol></div>\n"
         "</div>\n" + style_html + "\n" + timing + "\n" + warn_html + "\n" + fig + "\n"
         "<ul class=\"osa-dt-rules\">" + rules + "</ul>\n"
         "<p class=\"osa-small\">" + (rr ? "Reward / risk " + fmt1(*rr) : std::string("")) + "</p>\n"
         "</div>";
}

// f"{day:%a %b} {day.day}"
inline std::string day_text(int y, int m, int d) {
  struct tm t = {};
  t.tm_year = y - 1900; t.tm_mon = m - 1; t.tm_mday = d; t.tm_hour = 12; t.tm_isdst = -1;
  mktime(&t);
  char b[32];
  strftime(b, sizeof(b), "%a %b", &t);
  return std::string(b) + " " + std::to_string(d);
}
struct Day { int y = 0, m = 0, d = 0; std::string text() const { return day_text(y, m, d); } };

inline std::string render(const std::vector<Row> &keep, const Day &day, const std::string &phase, const std::string &generated,
                          const std::map<std::string, std::string> &charts) {
  Heading h = heading_of(phase.empty() ? "regular" : phase);
  std::string summary;
  auto sit = charts.find("summary");
  if(sit != charts.end())
    summary = "<figure class=\"osa-dt-summary\"><img class=\"osa-zoom\" src=\"charts/" + siprun::esc_s(sit->second) + "\" alt=\"" +
              siprun::esc_s(h.name) + " plan windows\"></figure>\n";
  std::string heading = h.name + " " + std::to_string(keep.empty() ? 10 : keep.size()) + " for " + day.text() + " (" + h.hours + ")";
  std::string body;
  if(keep.empty()) body = "<h2>" + siprun::esc_s(heading) + "</h2><p class=\"osa-muted\">No day trade setups scored high enough.</p>";
  else {
    std::string cards;
    for(auto &r : keep) {
      auto c = charts.find(siprun::py_str_of(siprun::get(r, "Ticker")));
      cards += card(r, phase, c == charts.end() ? "" : c->second);
    }
    body = "<h2>" + siprun::esc_s(heading) + "</h2>\n"
           "<p class=\"osa-sub\">OSA's day trade picks for this session, best first, with the plan as percentages from your own\n"
           "start price: add, stop and the four sell targets (sell a quarter at each). No prices are shown here: the\n"
           "charts show the plan in %. Education and research only, not financial advice.</p>\n" +
           summary + "<div class=\"osa-dt-grid\">" + cards + "</div>";
  }
  body += "\n<p class=\"osa-small osa-muted\">Updated " + siprun::esc_s(generated) + ".</p>";
  return siprun::fragment("sip", body);
}

inline std::string render_night(const std::vector<Row> &rows, const Day &day, const std::string &generated) {
  Heading h = heading_of("night");
  std::string head = "<h2 style=\"margin-top:22px\">" + h.name + " " + std::to_string(rows.empty() ? 10 : rows.size()) +
                     " for the night before " + day.text() + " (" + h.hours + ")</h2>";
  std::string note = "<p class=\"osa-small osa-muted\">Overnight trading (the 24-hour market from 8 PM to 4 AM ET) works only with "
                     "limit orders, at brokers that offer it, and only for the stocks they list for it. Volume is very thin and "
                     "spreads wide; size small and never chase. Levels are percentages from your own start price. Prices and "
                     "charts are not shown here. Education and research only, not financial advice.</p>";
  if(rows.empty()) return head + note + "<p class=\"osa-muted\">No overnight setups yet tonight.</p>";
  std::string trs;
  for(auto &r : rows) {
    Plan p = plan_pct(r);
    opt rr = siprun::num(siprun::get(r, "Reward_Risk"));
    auto txt = [&](const char *k) { const json &v = siprun::get(r, k); return truthy(v) ? siprun::esc(v) : std::string(""); };
    std::vector<std::string> cells = {siprun::esc(r.contains("DT_Rank") ? r["DT_Rank"] : json("")),
                                      "<strong>" + siprun::esc(r.contains("Ticker") ? r["Ticker"] : json("")) + "</strong>",
                                      txt("Tech_Passed"), txt("Direction"), P(p.add), P(p.stop), P(p.targets[0]), P(p.targets[1]),
                                      rr ? fmt1(*rr) : "&ndash;"};
    trs += "<tr>";
    for(auto &c : cells) trs += "<td>" + c + "</td>";
    trs += "</tr>";
  }
  std::string table = "<div class=\"osa-table-wrap\"><table class=\"osa-table\"><thead><tr><th>#</th><th>Ticker</th>"
                      "<th>Technical check</th><th>Daily trend</th><th>Add</th><th>Stop</th><th>Target 1</th><th>Target 2</th>"
                      "<th>Reward / risk</th></tr></thead><tbody>" + trs + "</tbody></table></div>";
  std::string rules = "<p class=\"osa-small\">Exits: sell with a limit order at or just under the bid if it trades below the stop "
                      "(stop orders do not trigger overnight); after Target 2 raise your exit to your cost; be out by 4 AM or "
                      "carry it into the pre-market with a stop.</p>";
  return siprun::fragment("sip", head + note + table + rules + "\n<p class=\"osa-small osa-muted\">Updated " + siprun::esc_s(generated) + ".</p>");
}

// ---- the published CSVs ----
inline std::vector<Row> rows_from_csv(const std::string &path) {
  std::vector<Row> rows;
  siprun::Table2 t = otr::fillcheck::read_csv(path);
  for(size_t i = 0; i < t.rows; i++) {
    Row r = json::object();
    for(auto &c : t.cols) {
      json v = c.cells[i];
      if(v.is_number_float() && std::isnan(v.get<double>())) v = nullptr;
      r[c.name] = v;
    }
    for(const char *k : {"Sessions", "Warnings"}) {
      json l = json::array();
      if(truthy(siprun::get(r, k))) {
        std::string s = siprun::py_str_of(r[k]);
        size_t a = 0;
        while(a <= s.size()) {
          size_t b = s.find(';', a);
          if(b == std::string::npos) b = s.size();
          std::string x = s.substr(a, b - a);
          x.erase(0, x.find_first_not_of(" \t\r\n\f\v"));
          while(!x.empty() && std::isspace((unsigned char)x.back())) x.pop_back();
          if(!x.empty()) l.push_back(x);
          a = b + 1;
        }
      }
      r[k] = l;
    }
    if(r.contains("Gainer_Slot") && r["Gainer_Slot"].is_string()) {
      std::string g = lower(r["Gainer_Slot"].get<std::string>());
      g.erase(0, g.find_first_not_of(" \t\r\n"));
      while(!g.empty() && std::isspace((unsigned char)g.back())) g.pop_back();
      r["Gainer_Slot"] = g == "true";
    }
    rows.push_back(r);
  }
  return rows;
}

inline const std::vector<std::string> &PRICE_KEYS() {
  static const std::vector<std::string> k = {"Reference_Price", "Buy_Start", "Add_Price", "Stop_Exit", "Average_Entry", "Resistance", "Close",
                                             "Night_Last", "AH_Last", "Price", "Entry", "Stop", "Target_1", "Target_2", "Prev_Close", "Day_High",
                                             "Day_Low", "EMA_9", "EMA_20", "VWAP_20", "High_20", "Low_20", "High_52W", "Low_52W", "PSAR",
                                             "Sell_Target_1", "Sell_Target_2", "Sell_Target_3", "Sell_Target_4"};
  return k;
}
inline std::vector<std::string> price_leaks(const std::vector<Row> &rows, const std::string &html) {
  std::vector<std::string> out;
  for(auto &r : rows)
    for(auto &k : PRICE_KEYS()) {
      const json &v = siprun::get(r, k);
      if(!v.is_number() || v.is_boolean()) continue;
      double x = v.get<double>();
      if(std::isnan(x) || x < 1) continue;
      if(html.find(siprun::fmtf(x, 2)) != std::string::npos)
        out.push_back(siprun::py_str_of(siprun::get(r, "Ticker")) + " " + k);
    }
  return out;
}

inline double mtime_of(const std::string &p) {
  struct stat st;
  if(stat(p.c_str(), &st) != 0) return -1;
  return (double)st.st_mtim.tv_sec + st.st_mtim.tv_nsec / 1e9;
}
inline bool file_exists(const std::string &p) { return mtime_of(p) >= 0; }
inline std::string read_text(const std::string &p) {
  std::ifstream f(p, std::ios::binary);
  std::stringstream ss;
  ss << f.rdbuf();
  return ss.str();
}
inline std::string local_text(double t, const char *f) {
  time_t w = (time_t)std::floor(t);
  struct tm l;
  localtime_r(&w, &l);
  char b[40];
  strftime(b, sizeof(b), f, &l);
  return b;
}
inline Day day_of(const std::vector<Row> &rows, double when) {
  Day d;
  std::string s;
  if(!rows.empty() && truthy(siprun::get(rows[0], "Session_Day"))) s = siprun::py_str_of(rows[0]["Session_Day"]).substr(0, 10);
  else s = local_text(when, "%Y-%m-%d");
  sscanf(s.c_str(), "%d-%d-%d", &d.y, &d.m, &d.d);
  return d;
}

// note_status: the skipped (leaks) or written state of a public list, for proc_check
inline void note_status(const std::string &status_file, const std::string &what, const std::vector<std::string> *leaks) {
  if(status_file.empty()) return;
  json state = json::object();
  if(file_exists(status_file)) {
    try { state = json::parse(read_text(status_file)); } catch(...) { state = json::object(); }
    if(!state.is_object()) state = json::object();
  }
  std::string now = local_text((double)time(nullptr), "%Y-%m-%dT%H:%M:%S");
  json entry = state.contains(what) && state[what].is_object() ? state[what] : json::object();
  if(leaks && !leaks->empty()) {
    entry["skipped"] = now;
    json l = json::array();
    for(size_t i = 0; i < leaks->size() && i < 10; i++) l.push_back((*leaks)[i]);
    entry["leaks"] = l;
  } else {
    entry["written"] = now;
    entry.erase("leaks");
    entry.erase("skipped");
  }
  state[what] = entry;
  std::error_code ec;
  fs::create_directories(fs::path(status_file).parent_path(), ec);
  std::string tmp = status_file.substr(0, status_file.rfind('.')) + ".tmp";
  std::ofstream f(tmp);
  f << sipinputs::py_dumps(state, 1);
  f.close();
  if(rename(tmp.c_str(), status_file.c_str()) != 0) log_fn("WARNING", "public status not written");
}

inline bool write_public(const std::string &path, const std::string &html) {
  return siprun::atomic_write_file(path, siprun::public_text(html));
}

inline bool write_checked(const std::string &path, const std::string &html, const std::vector<Row> &rows, const std::string &what,
                          const std::string &status_file) {
  std::vector<std::string> leaks = price_leaks(rows, html);
  if(!leaks.empty()) {
    std::string l;
    for(size_t i = 0; i < leaks.size() && i < 5; i++) l += (i ? ", " : "") + leaks[i];
    log_fn("WARNING", "public " + what + " skipped: price found (" + l + "); the open site keeps the older copy");
    note_status(status_file, what, &leaks);
    return false;
  }
  if(!write_public(path, html)) return false;
  note_status(status_file, what, nullptr);
  return true;
}

// ---- public_charts ----
inline bool window_min(const json &text, double &a, double &b) {      // '2:15 PM-3:55 PM' -> minutes
  if(!text.is_string()) return false;
  static const std::regex T(R"((\d{1,2}):(\d{2})\s*([AaPp])\.?[Mm]?)");
  std::string s = text.get<std::string>();
  std::vector<double> out;
  for(auto it = std::sregex_iterator(s.begin(), s.end(), T); it != std::sregex_iterator(); ++it) {
    int h = std::stoi((*it)[1].str()) % 12 + (std::tolower((unsigned char)(*it)[3].str()[0]) == 'p' ? 12 : 0);
    out.push_back((double)(h * 60 + std::stoi((*it)[2].str())));
  }
  if(out.size() != 2) return false;
  a = out[0]; b = out[1];
  return true;
}

inline Row scrub(const Row &row) {
  Row r = row;
  for(const char *k : {"Entry_Window", "Peak_Window", "Bounce_Window", "PM_Buy_Window", "PM_Sell_Window", "AH_Buy_Window", "AH_Sell_Window"}) {
    double a, b;
    if(window_min(siprun::get(r, k), a, b)) r[std::string(k) + "_Min"] = json::array({a, b});
  }
  for(const char *k : {"Reference_Price", "Buy_Start", "Add_Price", "Stop_Exit", "Average_Entry", "Resistance", "Close", "Sell_Target_1",
                       "Sell_Target_2", "Sell_Target_3", "Sell_Target_4", "Chase_Line", "Night_Last", "AH_Last", "PM_Change", "AH_Change",
                       "Change", "Gainer_Change", "Session_Move", "DT_Move", "Gap"})
    r[k] = nullptr;
  r.erase("_bars");
  return r;
}

// public_charts.plan_chart: one pick's plan on its session's axis, in % from the start price
inline bool plan_chart(const Row &row, const std::string &path, const std::string &phase, double now_s, bool have_now, double dpi = 110) {
  using namespace siplot;
  using namespace siprun;
  double lo, hi;
  if(phase == "pre") { lo = 4 * 60; hi = 9 * 60 + 30; }
  else if(phase == "regular") { lo = 9 * 60 + 30; hi = 16 * 60; }
  else if(phase == "post") { lo = 16 * 60; hi = 20 * 60; }
  else return false;
  opt buy = num(get(row, "Buy_Start"));
  if(!buy || !*buy) return false;
  Row s = scrub(row);
  auto pctof = [&](const char *k) -> opt { opt v = num(get(row, k)); if(!v) return std::nullopt; return 100 * (*v / *buy - 1); };
  Fig F(9, 5.2, dpi);
  Axes ax(F, 0.125, 0.11, 0.86, 0.88);
  struct Lv { const char *key, *col, *ls, *label; };
  std::vector<Lv> levels = {{"Buy_Start", "#0ca30c", "-", "Start"}, {"Add_Price", "#0ca30c", ":", "Add"}, {"Stop_Exit", "#000000", "-", "Stop"},
                            {"Sell_Target_1", "#eb6834", "--", "Sell T1"}, {"Sell_Target_2", "#eb6834", "--", "Sell T2"},
                            {"Sell_Target_3", "#eb6834", "--", "Sell T3"}, {"Sell_Target_4", "#eb6834", ":", "Peak T4"}};
  std::vector<std::tuple<double, const Lv *>> lines;
  std::vector<double> ys;
  for(auto &l : levels) {
    opt v = std::string(l.key) == "Buy_Start" ? opt(0.0) : pctof(l.key);
    if(!v) continue;
    ys.push_back(*v);
    lines.push_back({*v, &l});
  }
  if(ys.empty()) return false;
  std::string prefix = phase == "pre" ? "PM_" : phase == "post" ? "AH_" : "";
  struct Sp { std::string key; const char *col, *label; };
  std::vector<Sp> spans = !prefix.empty() ? std::vector<Sp>{{prefix + "Buy_Window_Min", "#2a78d6", "buy (low)"}, {prefix + "Sell_Window_Min", "#eb6834", "sell (high)"}}
                                          : std::vector<Sp>{{"Entry_Window_Min", "#2a78d6", "buy (low)"}, {"Peak_Window_Min", "#eb6834", "peak (high)"},
                                                            {"Bounce_Window_Min", "#6250d6", "bounce"}};
  std::map<std::string, std::pair<double, double>> wins;
  std::vector<std::tuple<double, double, const char *>> shades;
  for(auto &sp : spans) {
    const json &w = get(s, sp.key);
    if(!w.is_array() || w.size() != 2 || w[1].get<double>() < w[0].get<double>()) continue;
    double a = std::max(w[0].get<double>(), lo), b = std::min(w[1].get<double>(), hi);
    if(b > a) { wins[sp.label] = {a, b}; shades.push_back({a, b, sp.col}); }
  }
  // OSA's typical path (cosine ease between the knots) and its usual range
  bool learned = !wins.empty();
  std::vector<double> grid, mid, lowv, highv;
  opt add = pctof("Add_Price"), t1 = pctof("Sell_Target_1"), t2 = pctof("Sell_Target_2"), t4 = pctof("Sell_Target_4"), ref = pctof("Reference_Price");
  if(add && t1 && t2) {
    auto bwi = wins.find("buy (low)");
    double span = hi - lo;
    double bx = bwi != wins.end() ? (bwi->second.first + bwi->second.second) / 2 : lo + 0.3 * span;
    opt sxw;
    for(auto &kv : wins) {
      if(kv.first == "buy (low)") continue;
      double c = (kv.second.first + kv.second.second) / 2;
      if(bwi == wins.end() || c > (bwi->second.first + bwi->second.second) / 2) { sxw = c; break; }
    }
    double sx = sxw ? *sxw : std::max(bx + 0.3 * span, lo + 0.65 * span);
    sx = std::min(std::max(sx, bx + 0.1 * span), hi - 0.03 * span);
    double open_v = ref ? *ref : 0.0, dip = *add / 2, top = (*t1 + *t2) / 2, end = (*t1 + dip) / 2, peak = t4 ? *t4 : *t2;
    double knots[4][4] = {{lo, open_v, open_v, open_v}, {bx, dip, *add, 0.0}, {sx, top, *t1, peak},
                          {hi, end, end - std::fabs(top - dip) / 4, end + std::fabs(top - dip) / 4}};
    for(int i = 0; i < 200; i++) {
      double g = lo + (hi - lo) * i / 199.0;
      grid.push_back(g);
      double v[3] = {0, 0, 0};
      for(int k = 0; k < 3; k++) {
        double x0 = knots[k][0], x1 = knots[k + 1][0];
        if(g >= x0 && g <= x1) {
          double t = x1 > x0 ? (g - x0) / (x1 - x0) : 0;
          for(int c = 0; c < 3; c++) v[c] = knots[k][1 + c] + (knots[k + 1][1 + c] - knots[k][1 + c]) * (1 - std::cos(M_PI * t)) / 2;
        }
      }
      mid.push_back(v[0]);
      lowv.push_back(std::min(v[1], v[2]));
      highv.push_back(std::max(v[1], v[2]));
    }
    ys.push_back(*std::min_element(lowv.begin(), lowv.end()));
    ys.push_back(*std::max_element(highv.begin(), highv.end()));
  }
  double ymin = *std::min_element(ys.begin(), ys.end()), ymax = *std::max_element(ys.begin(), ys.end());
  ax.xmin = lo; ax.xmax = hi; ax.ymin = ymin - 1.5; ax.ymax = ymax + 1.5;
  Box clip = ax.box();
  // grid, spines
  int step = hi - lo <= 400 ? 30 : 60, ilo = (int)lo, ihi = (int)hi;
  std::vector<std::pair<double, std::string>> ticks;
  for(int t = ilo - ilo % step + (ilo % step ? step : 0); t <= ihi; t += step) {
    char b[16];
    snprintf(b, sizeof(b), "%d:%02d%s", ((t % 1440) / 60 - 1 + 12) % 12 + 1, t % 60, t % 1440 < 720 ? "a" : "p");
    ticks.push_back({(double)t, b});
  }
  for(auto &t : ticks) F.line({{ax.X(t.first), ax.ax_y(0)}, {ax.X(t.first), ax.ax_y(1)}}, 0.6, color("#e5e4df"), 0.5, {}, "butt", true, &clip);
  std::vector<double> yt = max_n_ticks(ax.ymin, ax.ymax, 9);
  std::vector<std::string> yl = scalar_labels(yt);
  for(size_t i = 0; i < yt.size(); i++) {
    if(yt[i] < ax.ymin || yt[i] > ax.ymax) continue;
    F.line({{ax.ax_x(0), ax.Y(yt[i])}, {ax.ax_x(1), ax.Y(yt[i])}}, 0.6, color("#e5e4df"), 0.5, {}, "butt", true, &clip);
    F.line({{ax.ax_x(0), ax.Y(yt[i])}, {ax.ax_x(0) - F.pt(3.5), ax.Y(yt[i])}}, 0.8, color("#000000"), 2.6, {}, "butt", false);
    F.text(ax.ax_x(0) - F.pt(5.5), ax.Y(yt[i]), yl[i], Font{10}, color("#000000"), "right", "center");
  }
  for(auto &t : ticks) {
    F.line({{ax.X(t.first), ax.ax_y(0)}, {ax.X(t.first), ax.ax_y(0) - F.pt(3.5)}}, 0.8, color("#000000"), 2.6, {}, "butt", false);
    F.text(ax.X(t.first), ax.ax_y(0) - F.pt(5.5), t.second, Font{7}, color("#000000"), "center", "top");
  }
  F.line({{ax.ax_x(0), ax.ax_y(0)}, {ax.ax_x(1), ax.ax_y(0)}}, 0.8, color("#000000"), 2.5, {}, "projecting", false);
  F.line({{ax.ax_x(0), ax.ax_y(0)}, {ax.ax_x(0), ax.ax_y(1)}}, 0.8, color("#000000"), 2.5, {}, "projecting", false);
  for(auto &sh : shades) {
    Box b;
    b.add(ax.X(std::get<0>(sh)), ax.ax_y(0));
    b.add(ax.X(std::get<1>(sh)), ax.ax_y(1));
    F.rect(b, color(std::get<2>(sh), 0.10), 1, &clip);
  }
  for(auto &l : lines) {
    double v = std::get<0>(l);
    const Lv *lv = std::get<1>(l);
    F.line({{ax.ax_x(0), ax.Y(v)}, {ax.ax_x(1), ax.Y(v)}}, 1.0, color(lv->col, 0.8), 2, dashes(lv->ls, 1.0), "butt", true, &clip);
    char b[64];
    snprintf(b, sizeof(b), " %s %s%%", lv->label, (v >= 0 ? "+" + fmtf(v, 1) : fmtf(v, 1)).c_str());
    F.text(ax.X(hi), ax.Y(v), b, Font{7}, color(lv->col), "left", "center", 3);
  }
  if(!grid.empty()) {
    std::vector<std::pair<double, double>> poly;
    for(size_t i = 0; i < grid.size(); i++) poly.push_back({ax.X(grid[i]), ax.Y(lowv[i])});
    for(size_t i = grid.size(); i-- > 0;) poly.push_back({ax.X(grid[i]), ax.Y(highv[i])});
    RGBA c = color("#1f5fd6", 0.10);
    F.add(1, [=, &F](cairo_t *cr) {
      double Hh = F.H();
      cairo_save(cr);
      cairo_rectangle(cr, clip.x0, Hh - clip.y1, clip.w(), clip.h());
      cairo_clip(cr);
      cairo_new_path(cr);
      for(size_t i = 0; i < poly.size(); i++) {
        if(i == 0) cairo_move_to(cr, poly[i].first, Hh - poly[i].second); else cairo_line_to(cr, poly[i].first, Hh - poly[i].second);
      }
      cairo_close_path(cr);
      cairo_set_source_rgba(cr, c.r, c.g, c.b, c.a);
      cairo_fill(cr);
      cairo_restore(cr);
    }, Box());
    std::vector<std::pair<double, double>> pts;
    for(size_t i = 0; i < grid.size(); i++) pts.push_back({ax.X(grid[i]), ax.Y(mid[i])});
    F.line(pts, 1.6, color("#1f5fd6", 0.85), 3, {}, "projecting", true, &clip);
  }
  // the window labels (staggered when close)
  double top_y = ymax + 1.2, step_y = (ymax - ymin) * 0.05 + 0.3;
  std::vector<std::pair<std::string, std::pair<double, double>>> ws(wins.begin(), wins.end());
  std::sort(ws.begin(), ws.end(), [](auto &a, auto &b) { return a.second.first < b.second.first; });
  opt last_a;
  int row_n = 0;
  for(auto &kv : ws) {
    double a = kv.second.first;
    const char *col = kv.first == "buy (low)" ? "#2a78d6" : kv.first == "bounce" ? "#6250d6" : "#eb6834";
    row_n = last_a && a - *last_a < 0.12 * (hi - lo) ? row_n + 1 : 0;
    last_a = a;
    F.text(ax.X(a), ax.Y(top_y - row_n * step_y), " " + kv.first, Font{7}, color(col), "left", "top", 3);
  }
  if(!learned)
    F.text(ax.X((lo + hi) / 2), ax.Y(ymax + 1.2), "no learned window: the path is the usual shape, trade the levels", Font{7, false, true},
           color("#52514e"), "center", "top", 3);
  if(have_now) {
    time_t w = (time_t)std::floor(now_s);
    struct tm l;
    localtime_r(&w, &l);
    double m = l.tm_hour * 60 + l.tm_min;
    if(lo <= m && m <= hi) {
      F.line({{ax.X(m), ax.ax_y(0)}, {ax.X(m), ax.ax_y(1)}}, 0.8, color("#0b0b0b"), 4, {}, "butt", true, &clip);
      F.text(ax.X(m), ax.Y(ymin - 1.0), " now", Font{7}, color("#0b0b0b"), "left", "bottom", 4);
    }
  }
  std::string state = truthy(get(row, "Entry_State")) ? py_str_of(get(row, "Entry_State")) : "";
  std::string trend = truthy(get(row, "Intraday_Trend")) ? py_str_of(get(row, "Intraday_Trend")) : "";
  std::string pname = phase == "pre" ? "pre-market" : phase == "regular" ? "day" : "after hours";
  std::string title = py_str_of(get(row, "Ticker")) + " plan (" + pname + ") - " + state + "; " + trend;
  while(!title.empty() && (title.back() == ';' || title.back() == ' ' || title.back() == '-')) title.pop_back();
  F.text(ax.ax_x(0), ax.ax_y(1) + F.pt(6), title, Font{11}, color("#0b0b0b"), "left", "bottom", 3);
  F.text(ax.ax_x(0) - F.pt(40), (ax.ax_y(0) + ax.ax_y(1)) / 2, "% from the start price", Font{10}, color("#000000"), "center", "center", 3, 1.2, 90);
  if(!grid.empty()) {                     // ax.legend(loc='lower left', fontsize=7, framealpha=0.85)
    double em = F.pt(7), pad = 0.4 * em, gap = 0.5 * em, hl = 2.0 * em, tp = 0.8 * em;
    TextLayout a = F.measure("usual range", Font{7}), b = F.measure("OSA's typical path (learned)", Font{7});
    double rowh = std::max(a.h, b.h), w = hl + tp + std::max(a.w, b.w) + 2 * pad, h = 2 * rowh + 0.5 * em + 2 * pad;
    double x0 = ax.ax_x(0) + gap, y0 = ax.ax_y(0) + gap;
    Box fb; fb.add(x0, y0); fb.add(x0 + w, y0 + h);
    F.rect(fb, color("#ffffff", 0.85), 5);
    F.line({{fb.x0, fb.y0}, {fb.x1, fb.y0}, {fb.x1, fb.y1}, {fb.x0, fb.y1}, {fb.x0, fb.y0}}, 0.8, color("#cccccc", 0.85), 5.05, {}, "butt", false);
    double ytop = fb.y1 - pad - rowh / 2, ybot = ytop - rowh - 0.5 * em;
    Box sw; sw.add(x0 + pad, ytop - 0.35 * em); sw.add(x0 + pad + hl, ytop + 0.35 * em);
    F.rect(sw, color("#1f5fd6", 0.10), 5.1);
    F.line({{sw.x0, sw.y0}, {sw.x1, sw.y0}, {sw.x1, sw.y1}, {sw.x0, sw.y1}, {sw.x0, sw.y0}}, 0.5, color("#1f5fd6", 0.10), 5.1, {}, "butt", false);
    F.text(x0 + pad + hl + tp, ytop, "usual range", Font{7}, color("#0b0b0b"), "left", "center", 5.1);
    F.line({{x0 + pad, ybot}, {x0 + pad + hl, ybot}}, 1.6, color("#1f5fd6", 0.85), 5.1, {}, "butt", false);
    F.text(x0 + pad + hl + tp, ybot, "OSA's typical path (learned)", Font{7}, color("#0b0b0b"), "left", "center", 5.1);
  }
  F.text(F.W() * 0.99, F.H() * 0.01, CHART_DISCLAIMER, Font{7}, color("#52514e"), "right", "bottom", 3);
  return F.save(path);
}

inline bool ticker_ok(const std::string &t) {
  static const std::regex re(R"([A-Za-z0-9.\-]{1,12})");
  return std::regex_match(t, re);
}

// public_charts.write: the phase's summary chart and one plan chart a pick; {ticker: png, 'summary': png}
inline std::map<std::string, std::string> write_charts(const std::string &reports, const std::string &phase, const std::vector<Row> &rows,
                                                       double when) {
  std::map<std::string, std::string> out;
  if(phase != "pre" && phase != "regular" && phase != "post" && phase != "blended") return out;
  std::string dir = reports + "/charts";
  std::error_code ec;
  fs::create_directories(dir, ec);
  siprun::Clock c = siprun::Clock::from((int64_t)(when * 1e9));
  std::vector<Row> scrubbed;
  for(auto &r : rows) scrubbed.push_back(scrub(r));
  siprun::Pool pool;
  try {
    std::string name = phase == "blended" ? "sip_daytrade_summary_public.png" : "sip_daytrade_summary_" + phase + "_public.png";
    bool drawn = phase == "blended" ? siprun::summary_timeline(scrubbed, pool, dir + "/" + name, c)
                                    : siprun::session_timeline(scrubbed, pool, dir + "/" + name, dir + "/." + name + ".json", c, phase);
    if(phase != "blended") fs::remove(dir + "/." + name + ".json", ec);
    if(drawn) out["summary"] = name;
  } catch(const std::exception &e) {
    log_fn("WARNING", "public summary chart " + phase + " failed: " + e.what());
  }
  for(auto &r : rows) {
    std::string t = siprun::py_str_of(siprun::get(r, "Ticker"));
    if(!truthy(siprun::get(r, "Ticker")) || !ticker_ok(t)) continue;
    try {
      std::string name = t + "_plan_" + phase + "_public.png";
      if(plan_chart(r, dir + "/" + name, phase == "blended" ? "regular" : phase, when, true)) out[t] = name;
    } catch(const std::exception &e) {
      log_fn("WARNING", t + ": public plan chart failed: " + e.what());
    }
  }
  return out;
}

inline std::string stamp_of(const std::string &path) {           // the full fragment's run stamp line
  if(!file_exists(path)) return "";
  std::string head = read_text(path).substr(0, 200);
  static const std::regex re(R"(^<!-- osa-sip-run phase=\w+ epoch=\d+ -->\n)");
  std::smatch m;
  return std::regex_search(head, m, re, std::regex_constants::match_continuous) ? m.str(0) : "";
}

// write_from_csv: each session list newer than its public copy
inline std::vector<std::string> write_from_csv(const std::string &reports, const std::string &status_file) {
  std::vector<std::string> done;
  for(const std::string phase : {"pre", "regular", "post", "night"}) {
    std::string csv = reports + "/sip_daytrade_top10_" + phase + ".csv", out = reports + "/sip_daytrade_" + phase + "_public.inc.html";
    double cm = mtime_of(csv), om = mtime_of(out);
    if(cm < 0 || (om >= 0 && om >= cm)) continue;
    std::vector<Row> rows;
    try { rows = rows_from_csv(csv); } catch(const std::exception &e) { log_fn("WARNING", "public " + phase + ": " + e.what()); continue; }
    Day day = day_of(rows, cm);
    std::string generated = local_text(cm, "%Y-%m-%d %H:%M:%S");
    std::string stamp = stamp_of(reports + "/sip_daytrade_" + phase + ".inc.html");
    std::map<std::string, std::string> charts;
    if(phase != "night") charts = write_charts(reports, phase, rows, cm);
    std::string html = stamp + (phase == "night" ? render_night(rows, day, generated) : render(rows, day, phase, generated, charts));
    if(write_checked(out, html, rows, phase, status_file)) done.push_back(phase);
  }
  return done;
}

// ---- the Blended tab and the gainers tabs ----
inline std::vector<Row> analyzed_rows(const std::vector<Row> &cand) {
  std::vector<const Row *> rs;
  for(auto &r : cand) rs.push_back(&r);
  std::stable_sort(rs.begin(), rs.end(), [](const Row *a, const Row *b) {
    opt x = siprun::num(siprun::get(*a, "SIP_Score")), y = siprun::num(siprun::get(*b, "SIP_Score"));
    return -(x && *x ? *x : 0.0) < -(y && *y ? *y : 0.0);
  });
  std::vector<Row> out;
  int i = 1;
  auto nj = [](const json &v) { opt x = siprun::num(v); return x ? json(*x) : json(nullptr); };
  for(auto *r : rs) {
    Row o = json::object();
    o["Rank"] = i++;
    o["Ticker"] = siprun::get(*r, "Ticker");
    o["Company"] = truthy(siprun::get(*r, "Company")) ? siprun::get(*r, "Company") : json("");
    o["SIP_Score"] = nj(siprun::get(*r, "SIP_Score"));
    o["Action"] = truthy(siprun::get(*r, "Action")) ? siprun::get(*r, "Action") : json("");
    o["Direction"] = truthy(siprun::get(*r, "Direction")) ? siprun::get(*r, "Direction") : json("");
    o["Activity_Score"] = nj(siprun::get(*r, "Activity_Score"));
    o["Setup_Score"] = nj(siprun::get(*r, "Setup_Score"));
    o["Direction_Score"] = nj(siprun::get(*r, "Direction_Score"));
    out.push_back(o);
  }
  return out;
}

inline std::string render_blended(const std::vector<Row> &dt, const std::vector<Row> &cand, const Day &day, const std::string &generated,
                                  const std::string &screened, const std::map<std::string, std::string> &charts) {
  using siprun::badge;
  std::vector<Row> analyzed = analyzed_rows(cand);
  int longs = 0, shorts = 0;
  for(auto &r : cand) {
    std::string a = lower(truthy(siprun::get(r, "Action")) ? siprun::py_str_of(r["Action"]) : "");
    if(a.rfind("long", 0) == 0) longs++;
    if(a.rfind("short", 0) == 0) shorts++;
  }
  std::string pre = !screened.empty() ? siprun::esc_s(screened) + " stocks pre-screened, " : "";
  std::string cards;
  for(auto &r : dt) {
    auto c = charts.find(siprun::py_str_of(siprun::get(r, "Ticker")));
    cards += card(r, "", c == charts.end() ? "" : c->second);
  }
  std::string summary;
  auto s = charts.find("summary");
  if(s != charts.end())
    summary = "<figure class=\"osa-dt-summary\"><img class=\"osa-zoom\" src=\"charts/" + siprun::esc_s(s->second) +
              "\" alt=\"Day trade top 10 plan windows across the day\"></figure>\n";
  std::vector<siprun::Col3> cols = {{"Rank", "#", "int"}, {"Ticker", "Ticker", "ticker"}, {"Company", "Company", "text"},
                                    {"SIP_Score", "SIP score", "score"}, {"Action", "Action", "badge"}, {"Direction", "Direction", "text"},
                                    {"Activity_Score", "Activity", "score"}, {"Setup_Score", "Setup", "score"},
                                    {"Direction_Score", "Direction score", "score"}};
  std::string n = std::to_string(cand.size());
  std::string body = "<h1>Stocks in play</h1>\n"
      "<p class=\"osa-sub\">Stocks traders are watching today, scored by OSA: activity, setup and direction. The day trade top 10\n"
      "below is the list to trade; levels are percentages from your own start price. No prices are shown here.\n"
      "Education and research only, not financial advice.</p>\n"
      "<p class=\"osa-runinfo\">Updated " + siprun::esc_s(generated) + " &middot; " + pre + n + " analyzed</p>\n"
      "<div class=\"osa-badges\">" + badge(json(std::to_string(longs) + " long watch"), "osa-buy") + badge(json(std::to_string(shorts) + " short watch"), "osa-sell") +
      badge(json(n + " analyzed")) + "</div>\n"
      "<h2 style=\"margin-top:22px\">Day trade top " + std::to_string(dt.empty() ? 10 : dt.size()) + " for " + day.text() + "</h2>\n" +
      summary + "<div class=\"osa-dt-grid\">" + (cards.empty() ? std::string("<p class=\"osa-muted\">No day trade setups scored high enough.</p>") : cards) + "</div>\n"
      "<h2 style=\"margin-top:22px\">Every analyzed stock</h2>\n" +
      siprun::sortable_table("osa-sip-analyzed", cols, analyzed, "SIP_Score", true, true, "No stocks analyzed.") + "\n" + siprun::TABLE_SCRIPT;
  return siprun::fragment("sip", body);
}

inline std::vector<Row> gainer_rows(const std::vector<Row> &movers, const std::vector<Row> &session, const std::vector<Row> &cand) {
  std::map<std::string, const Row *> top, cm;
  auto key = [](const Row &r) { return r.contains("Ticker") ? r["Ticker"].dump() : std::string("null"); };
  for(auto &r : session) top[key(r)] = &r;          // the last row of a ticker wins (dict)
  for(auto &r : cand) cm[key(r)] = &r;
  std::vector<Row> rows;
  for(auto &m : movers) {
    std::string t = key(m);
    json score, risk = "", in_top;
    auto nj = [](const json &v) { opt x = siprun::num(v); return x ? json(*x) : json(nullptr); };
    if(top.count(t)) { score = nj(siprun::get(*top[t], "Day_Trade_Score")); risk = truthy(siprun::get(*top[t], "Collapse_Risk")) ? (*top[t])["Collapse_Risk"] : json(""); in_top = "yes"; }
    else if(cm.count(t)) { score = nj(siprun::get(*cm[t], "SIP_Score")); in_top = "no"; }
    else continue;
    Row o = json::object();
    o["Ticker"] = siprun::get(m, "Ticker");
    json company = truthy(siprun::get(m, "Company")) ? m["Company"] : (cm.count(t) && truthy(siprun::get(*cm[t], "Company")) ? (*cm[t])["Company"] : json(""));
    o["Company"] = company;
    o["OSA_Score"] = score; o["Collapse_Risk"] = risk; o["Top10"] = in_top;
    rows.push_back(o);
  }
  std::stable_sort(rows.begin(), rows.end(), [](const Row &a, const Row &b) {
    double x = a["OSA_Score"].is_number() ? a["OSA_Score"].get<double>() : 0, y = b["OSA_Score"].is_number() ? b["OSA_Score"].get<double>() : 0;
    return -x < -y;
  });
  for(size_t i = 0; i < rows.size(); i++) rows[i]["Rank"] = (long long)(i + 1);
  return rows;
}

inline std::string render_gainers(const std::string &phase, const std::vector<Row> &rows, const std::string &generated) {
  std::string title = phase == "pre" ? "Pre-market gainers" : phase == "regular" ? "Intraday gainers" : phase == "post" ? "After-hours gainers" : "Gainers";
  std::vector<siprun::Col3> cols = {{"Rank", "#", "int"}, {"Ticker", "Ticker", "ticker"}, {"Company", "Company", "text"},
                                    {"OSA_Score", "OSA score", "score"}, {"Collapse_Risk", "Collapse risk", "text"}, {"Top10", "In the top 10", "text"}};
  std::string body = "<h2 style=\"margin-top:22px\">" + siprun::esc_s(title) + "</h2>\n"
      "<p class=\"osa-sub\">This session's gainers that OSA analyzed, ranked by OSA's own score (a screen, not a buy list).\n"
      "Prices, changes and volume are not shown here.</p>\n" +
      siprun::sortable_table("osa-sip-gainers-" + phase, cols, rows, "OSA_Score", true, false, "No analyzed gainers yet.") + "\n" +
      siprun::TABLE_SCRIPT + "\n<p class=\"osa-small osa-muted\">Updated " + siprun::esc_s(generated) + ".</p>";
  return siprun::fragment("sip", body);
}

inline std::vector<Row> csv_rows_or_empty(const std::string &p) {
  if(!file_exists(p)) return {};
  try { return rows_from_csv(p); } catch(...) { return {}; }
}

inline std::vector<std::string> write_report_pages(const std::string &reports, const std::string &status_file) {
  std::vector<std::string> done;
  std::string cand_csv = reports + "/sip_candidates.csv";
  std::vector<Row> cand = csv_rows_or_empty(cand_csv);
  std::string out = reports + "/sip_report_public.inc.html", src = reports + "/sip_daytrade_top10.csv";
  double sm = mtime_of(src), om = mtime_of(out), cm = mtime_of(cand_csv);
  if(sm >= 0 && (om < 0 || om < std::max(sm, cm >= 0 ? cm : 0.0))) {
    std::vector<Row> dt = rows_from_csv(src);
    Day day = day_of(dt, sm);
    std::string screened;
    std::string full = reports + "/sip_report.inc.html";
    if(file_exists(full)) {
      static const std::regex re(R"((\d[\d,]*) stocks pre-screened)");
      std::smatch m;
      std::string t = read_text(full);
      if(std::regex_search(t, m, re)) screened = m[1].str();
    }
    std::map<std::string, std::string> charts = write_charts(reports, "blended", dt, sm);
    std::string html = render_blended(dt, cand, day, local_text(sm, "%Y-%m-%d %H:%M:%S"), screened, charts);
    std::vector<Row> all = dt;
    all.insert(all.end(), cand.begin(), cand.end());
    if(write_checked(out, html, all, "blended", status_file)) done.push_back("blended");
  }
  for(const std::string phase : {"pre", "regular", "post"}) {
    std::string s2 = reports + "/sip_movers_" + phase + ".csv", o2 = reports + "/sip_movers_" + phase + "_public.inc.html";
    double m2 = mtime_of(s2), om2 = mtime_of(o2);
    if(m2 < 0 || (om2 >= 0 && om2 >= m2)) continue;
    std::vector<Row> movers = rows_from_csv(s2);
    std::vector<Row> rows = gainer_rows(movers, csv_rows_or_empty(reports + "/sip_daytrade_top10_" + phase + ".csv"), cand);
    std::string html = stamp_of(reports + "/sip_movers_" + phase + ".inc.html") + render_gainers(phase, rows, local_text(m2, "%Y-%m-%d %H:%M:%S"));
    if(write_checked(o2, html, movers, "gainers " + phase, status_file)) done.push_back("gainers-" + phase);
  }
  return done;
}

}  // namespace sippublic

#endif
