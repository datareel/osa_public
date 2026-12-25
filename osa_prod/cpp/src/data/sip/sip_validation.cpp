// SPDX-License-Identifier: GPL-3.0-or-later
// sip_validation.cpp: the SIP day validation pages (sip_validation.h; the old OSA osa_sip_validate render_validation)
#include "sip_validation.h"

#include <algorithm>
#include <cctype>
#include <cstdlib>
#include <map>

#include "json_io.h"
#include "sip_csv.h"
#include "sip_html.h"

namespace osa::sipconf {

namespace pg = osa::sip::pages;
using osa::sip::json;

namespace {

const char *const VALIDATION_DESCRIPTION =
    "A fixed-share check of each day trade top 10 pick against the bars of the day: what the plan levels would have "
    "returned";

// osa_prod replays on the 1 minute bar cache (the old OSA: 5 minute bars from its own request); the page says which
const char *const BAR_TEXT = "1 minute";

// the list's text as pandas reads it: a whole number int64, else a float, an empty cell NaN
json cell_value(const CsvRow &r, const std::string &k) {
  auto it = r.find(k);
  if(it == r.end()) return json();   // no column: None
  const std::string &s = it->second;
  if(s.empty()) return json(NAN);
  char *e = nullptr;
  double d = std::strtod(s.c_str(), &e);
  if(!e || *e) return json(s);
  if(s.find_first_of(".eEn") == std::string::npos) return json((long long)std::strtoll(s.c_str(), nullptr, 10));
  return json(d);
}
// jopt(f(v)): a finite number, else None
json jnum(const json &v) {
  auto x = osa::sip::f(v);
  return x ? json(*x) : json();
}
json jfin(double v) { return std::isfinite(v) ? json(v) : json(); }
double jd(const json &v) { return v.is_number() ? v.get<double>() : 0.0; }
std::string commas_int(long long v) { return pg::commas(std::to_string(v)); }
std::string badge_cls(const std::string &text, const std::string &cls) {
  if(text.empty()) return "";
  std::string classes = "osa-badge";
  if(!cls.empty()) classes += " " + cls;
  return "<span class=\"" + classes + "\">" + pg::esc_s(text) + "</span>";
}
std::string crumbs2(const std::string &title) {
  return std::string("<nav class=\"osa-crumbs\" aria-label=\"Breadcrumb\"><a href=\"") + pg::SITE_URL + "\">" + pg::SITE_NAME +
         "</a><span aria-hidden=\"true\">/</span><a href=\"../reports/sip_report.inc.html\">Day trade</a>"
         "<span aria-hidden=\"true\">/</span><span>" + pg::esc_s(title) + "</span></nav>";
}

const std::vector<pg::Col3> &result_table() {
  static const std::vector<pg::Col3> t = {
    {"DT_Rank", "#", "int"}, {"Ticker", "Ticker", "text"}, {"Day_Trade_Score", "Score", "int"}, {"Collapse_Risk", "Risk", "badge"},
    {"Outcome", "Outcome", "badge"}, {"Net_Pct", "Net %", "spct"}, {"Net_Dollars", "Net $ (1000 sh)", "money"},
    {"Shares_Filled", "Shares", "int"}, {"Average_Entry", "Avg entry", "money"}, {"Targets_Hit", "Targets", "int"},
    {"Max_Up_Pct", "Max up", "spct"}, {"Max_Down_Pct", "Max down", "spct"}, {"Exit_Reason", "Exit", "text"}};
  return t;
}
// the old OSA's PUBLIC_DROP (the columns of this page it holds)
bool public_drop(const std::string &k) { return k == "Net_Dollars" || k == "Shares_Filled" || k == "Average_Entry"; }

const std::vector<std::string> &result_columns() {   // the old OSA RESULT_COLUMNS less the trader replay's
  static const std::vector<std::string> c = {
    "DT_Rank", "Session_Day", "Ticker", "Day_Trade_Score", "Collapse_Risk", "Outcome", "Net_Pct", "Net_Dollars", "Shares_Filled",
    "Average_Entry", "Exit_Reason", "Targets_Hit", "Max_Up_Pct", "Max_Down_Pct", "Reference_Price", "Buy_Start", "Add_Price",
    "Stop_Exit", "Sell_Target_1", "Sell_Target_4", "Session_Open", "Session_High", "Session_Low", "Session_Close", "Why",
    "Predicted_Peak_Pct", "Hit_Target_1", "Stopped", "Entered"};
  return c;
}

}  // namespace

json validation_row(const CsvRow &pick, const SimResult &sim, const std::string &day) {
  auto oc = classify(sim);
  json add = cell_value(pick, "Add_Price");
  if(!osa::sip::truthy(add)) add = cell_value(pick, "Buy_Average_Down");   // `plan.get(a) or plan.get(b)`
  json row = json::object();
  row["DT_Rank"] = cell_value(pick, "DT_Rank");
  row["Session_Day"] = day;
  row["Ticker"] = str(pick, "Ticker");
  row["Day_Trade_Score"] = jnum(cell_value(pick, "Day_Trade_Score"));
  row["Collapse_Risk"] = cell_value(pick, "Collapse_Risk");
  row["Outcome"] = oc.first;
  row["Why"] = oc.second;
  row["Predicted_Peak_Pct"] = jnum(cell_value(pick, "Gain_To_Peak_Pct"));
  row["Hit_Target_1"] = sim.targets_hit >= 1;
  row["Reference_Price"] = jnum(cell_value(pick, "Reference_Price"));
  row["Buy_Start"] = jnum(cell_value(pick, "Buy_Start"));
  row["Add_Price"] = jnum(add);
  row["Stop_Exit"] = jnum(cell_value(pick, "Stop_Exit"));
  row["Sell_Target_1"] = jnum(cell_value(pick, "Sell_Target_1"));
  row["Sell_Target_4"] = jnum(cell_value(pick, "Sell_Target_4"));
  row["Entered"] = sim.entered;
  row["Stopped"] = sim.stopped;
  row["Shares_Filled"] = sim.filled;
  row["Average_Entry"] = jfin(sim.avg_entry);
  row["Net_Dollars"] = sim.net_dollars;
  row["Net_Pct"] = jfin(sim.net_pct);
  row["Exit_Reason"] = sim.exit_reason;
  row["Targets_Hit"] = sim.targets_hit;
  row["Max_Up_Pct"] = jfin(sim.max_up);
  row["Max_Down_Pct"] = jfin(sim.max_down);
  row["Session_Open"] = jfin(sim.session_open);
  row["Session_High"] = jfin(sim.session_high);
  row["Session_Low"] = jfin(sim.session_low);
  row["Session_Close"] = jfin(sim.session_close);
  return row;
}

ValidationDay validation_day(const std::string &root, MarketSource &src, const cal::Date &day, int shares, bool one_entry) {
  ValidationDay v;
  v.day = cal::iso(day);
  v.shares = shares;
  SessionList list = find_session_list(root, day, "regular");
  if(!list.have) return v;
  v.have_list = true;
  auto w = session_window(day, "regular");
  Ts from = cal::from_et(day, w.first), to = cal::from_et(day, w.second);
  for(const CsvRow &pick : list.rows) {
    std::string sym = str(pick, "Ticker");
    std::vector<SimBar> sb;
    for(const Bar &b : src.bars(sym, day))
      if(b.t >= from && b.t < to) sb.push_back({b.t, dollars(b.o), dollars(b.h), dollars(b.l), dollars(b.c)});
    if(sb.empty()) {
      v.missing.push_back(sym);
      continue;
    }
    std::sort(sb.begin(), sb.end(), [](const SimBar &a, const SimBar &b) { return a.t < b.t; });
    PlanLevels levels = levels_of(pick);
    levels.one_entry = one_entry;
    v.rows.push_back(validation_row(pick, simulate(levels, sb, shares), v.day));
  }
  return v;
}

json validation_total(const std::vector<json> &rows, int shares) {
  long long taken = 0, wins = 0;
  double net = 0, cost = 0;
  for(const json &r : rows) {
    if(!r.value("Entered", false)) continue;
    taken++;
    if(jd(r["Net_Pct"]) > WIN) wins++;
    net += jd(r["Net_Dollars"]);
    cost += jd(r["Average_Entry"]) * jd(r["Shares_Filled"]);
  }
  json t = json::object();
  t["picks"] = rows.size();
  t["taken"] = taken;
  t["wins"] = wins;
  t["win_rate"] = taken ? json((double)wins / (double)taken) : json();
  t["net_dollars"] = round_n(net, 2);
  t["net_pct"] = cost != 0 ? json(round_n(net / cost, 4)) : json();
  t["shares"] = shares;
  return t;
}

std::string render_validation(const ValidationDay &v, const std::string &generated, bool pub) {
  json total = validation_total(v.rows, v.shares);
  std::string wr = !total["win_rate"].is_null() ? pg::hpct(total["win_rate"], 0) : "&ndash;";
  double nd = jd(total["net_dollars"]);
  std::string cls = nd > 0 ? "osa-up" : nd < 0 ? "osa-down" : "";
  auto num_text = [](const json &x) { return std::to_string(x.get<long long>()); };
  std::string stat = badge_cls(num_text(total["taken"]) + " of " + num_text(total["picks"]) + " traded", "") +
                     badge_cls(num_text(total["wins"]) + " wins", "osa-buy") + badge_cls("win rate " + wr, "");
  std::vector<pg::Col3> cols;
  for(const pg::Col3 &c : result_table())
    if(!(pub && public_drop(c.key))) cols.push_back(c);
  std::string miss;
  if(!v.missing.empty()) {
    std::string j;
    for(size_t i = 0; i < v.missing.size(); i++) j += (i ? ", " : "") + v.missing[i];
    miss = "<p class=\"osa-note\">No intraday data for: " + pg::esc_s(j) + ".</p>";
  }
  std::string sh = commas_int(v.shares);
  // the old OSA's body with no trader replay, no fill check and so no plan heading (the three empty lines kept)
  std::string body = crumbs2(VALIDATION_TITLE) + "\n<h1>" + pg::esc_s(VALIDATION_TITLE) + " &mdash; " + pg::esc_s(v.day) + "</h1>\n" +
    "\n\n\n" +
    "<p class=\"osa-sub\">What the day trade top 10 for " + pg::esc_s(v.day) + " (the list made before the open) would have returned,\n"
    "trading a fixed " + sh + " shares per pick to the plan from the 9:30 bar: buy on the dips, sell a quarter at each target,\n"
    "break-even stop after Target 2, close the rest at the bell. A check of the plan levels, not of the trader: a fixed share\n"
    "count weighs a high-priced stock far more than a cheap one. No fees or slippage. Updated " + pg::esc_s(generated) + "</p>\n"
    "<div class=\"osa-stats\">" + stat + "\n" +
    (pub ? std::string() : "<span class=\"osa-dt-total " + cls + "\">Net on " + sh + " shares each: " + pg::money(total["net_dollars"]) + "</span>") +
    "</div>\n" +
    pg::sortable_table("osa-val", cols, v.rows, "DT_Rank", false, false, "No validated trades for this day.", "Why", "Why") + "\n" +
    miss + "\n" +
    "<p class=\"osa-note\">Net % is on the shares that actually filled; a pick only trades if the price dipped to the start\n"
    "position. \"No entry\" means it never dipped. A bar that touches both the stop and a target counts as the stop\n"
    "(pessimistic). This is an estimate from past " + std::string(BAR_TEXT) + " bars, not financial advice.</p>\n" + pg::TABLE_SCRIPT;
  return pg::public_text(pg::fragment("validation", body));
}

std::string validation_csv(const std::vector<json> &rows, bool pub) {
  std::vector<std::string> present = osa::sip::columns_of(rows), cols;
  for(const std::string &c : result_columns())
    if(std::find(present.begin(), present.end(), c) != present.end()) cols.push_back(c);
  for(const std::string &c : present)
    if(std::find(cols.begin(), cols.end(), c) == cols.end()) cols.push_back(c);
  osa::sip::Table2 t = osa::sip::make_table(rows, cols);
  osa::sip::round4(t);
  return osa::sip::to_csv(pub ? osa::sip::public_table(t) : t);
}

bool public_fragments_on() {
  const char *e = std::getenv("OSA_PUBLIC_FRAGMENTS");
  std::string s = e ? e : "on";
  size_t b = s.find_first_not_of(" \t\r\n"), z = s.find_last_not_of(" \t\r\n");
  s = b == std::string::npos ? "" : s.substr(b, z - b + 1);
  for(char &c : s) c = (char)std::tolower((unsigned char)c);
  return !(s == "off" || s == "0" || s == "no" || s == "false");
}

std::vector<std::string> write_validation_files(const std::string &root, const ValidationDay &v, const std::string &generated,
                                                bool public_copies) {
  std::vector<std::string> out;
  if(v.rows.empty() && v.missing.empty()) return out;   // the old OSA: no list, no bars: nothing written
  const std::string rel = "screeners/sip/validation/", dir = root + "/" + rel;
  auto put = [&](const std::string &name, const std::string &text) {
    if(atomic_write(dir + name, text)) out.push_back(rel + name);
  };
  // the old OSA's storage.atomic_write_csv: the whole table to the var/internal twin, the public frame to the file
  if(atomic_write(root + "/var/internal/" + rel + "sip_validation_" + v.day + ".csv", validation_csv(v.rows, false)))
    out.push_back("var/internal/" + rel + "sip_validation_" + v.day + ".csv");
  put("sip_validation_" + v.day + ".csv", validation_csv(v.rows, true));
  std::string frag = render_validation(v, generated, false);
  put("sip_validation_latest.inc.html", frag);
  put("sip_validation_" + v.day + ".inc.html", frag);
  if(public_copies) {
    std::string pub = render_validation(v, generated, true);
    put("sip_validation_latest_public.inc.html", pub);
    put("sip_validation_" + v.day + "_public.inc.html", pub);
  }
  put("sip_validation_latest.html", pg::public_text(pg::standalone_page(std::string(VALIDATION_TITLE) + " " + v.day, frag,
                                                                         std::string("../css/") + pg::CSS_FILE, VALIDATION_DESCRIPTION)));
  return out;
}

}  // namespace osa::sipconf
