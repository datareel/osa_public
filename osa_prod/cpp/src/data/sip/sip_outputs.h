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
// sip_run_outputs.h: the run's CSV files (pipeline.run): the candidates,
// the day trade list and the session list (daytrade.to_frame with
// toxicity.annotate), the session gainers (report_movers.movers_frame);
// each as the public file and its full internal twin
// (storage.atomic_write_csv), under <out>/data/ with the paths of the
// Python run's data folder.
// ----------------------------------------------------------- //
#ifndef OSA_SIP_OUTPUTS_H
#define OSA_SIP_OUTPUTS_H

#include <chrono>
#include <filesystem>

#include "sip_csv.h"
#include "sip_lists.h"
#include "json_io.h"
#include "sip_plan_settings.h"

namespace osa::sip {

// -- toxicity.py ------------------------------------------------------------------------------------------------
inline opt tox_num(const json &v) {                       // float(str(v).replace(',', '').replace('%', ''))
  if(v.is_null() || (v.is_string() && v.get<std::string>().empty())) return std::nullopt;
  if(v.is_number()) { double d = v.get<double>(); return std::isnan(d) ? std::nullopt : opt(d); }
  if(!v.is_string()) return std::nullopt;
  std::string s;
  for(char c : v.get<std::string>()) if(c != ',' && c != '%') s += c;
  size_t a = s.find_first_not_of(" \t\n\r"), b = s.find_last_not_of(" \t\n\r");
  if(a == std::string::npos) return std::nullopt;
  s = s.substr(a, b - a + 1);
  char *end = nullptr;
  double d = std::strtod(s.c_str(), &end);
  if(end == s.c_str() || *end) return std::nullopt;
  return std::isnan(d) ? std::nullopt : opt(d);
}
inline opt tox_or(std::initializer_list<opt> vs) {       // `a or b or c` over numbers (0 is falsy)
  opt last;
  for(auto &v : vs) { if(v && *v) return v; last = v; }
  return last;
}
inline opt tox_pct(const json &v) {
  opt x = tox_num(v);
  if(!x) return x;
  bool has_pct = v.is_string() && v.get<std::string>().find('%') != std::string::npos;
  return (std::fabs(*x) <= 5 && !has_pct) ? *x * 100 : *x;
}
inline std::string tox_str(const json &v) {               // str(v or '')
  return truthy(v) ? (is_nan(v) ? "nan" : py_obj_str(v)) : "";
}
inline bool is_china(const json &v, bool edgar) {
  std::string s = tox_str(v);
  size_t a = s.find_first_not_of(" \t\n\r"), b = s.find_last_not_of(" \t\n\r");
  s = a == std::string::npos ? "" : s.substr(a, b - a + 1);
  std::string l = lower(s);
  if(s.empty() || l == "nan" || l == "none" || l == "null" || l == "-") return false;
  std::string u = s;
  for(auto &c : u) c = (char)std::toupper((unsigned char)c);
  if(edgar ? (u == "F4" || u == "K3") : (u == "CN" || u == "HK" || u == "CHN" || u == "HKG")) return true;
  for(const char *n : {"china", "hong kong", "macau", "macao", "people's republic of china", "prc"}) if(l == n) return true;
  for(const char *n : {"china", "hong kong", "macau", "macao"}) if(l.find(n) != std::string::npos) return true;
  return false;
}
inline std::string china_small_cap(const Row &row) {
  std::vector<std::string> hits;
  for(const char *k : {"Country", "EDGAR_Business_Country", "EDGAR_Mail_Country"})
    if(is_china(get(row, k), std::string(k).rfind("EDGAR_", 0) == 0)) hits.push_back(std::string(k) + " " + py_obj_str(get(row, k)));
  if(hits.empty()) return "";
  std::string inc = lower(tox_str(get(row, "Country")) + " " + tox_str(get(row, "EDGAR_Inc_State")));
  std::string off;
  for(const char *n : {"cayman islands", "british virgin islands", "virgin islands, british", "bvi", "bermuda"})
    if(inc.find(n) != std::string::npos) { off = n; break; }
  std::string where;
  if(!off.empty()) {                                       // str.title()
    std::string t = off;
    bool up = true;
    for(auto &c : t) { c = up ? (char)std::toupper((unsigned char)c) : (char)std::tolower((unsigned char)c); up = !std::isalpha((unsigned char)c); }
    where = t + " holding, ";
  }
  for(size_t i = 0; i < hits.size(); i++) where += (i ? ", " : "") + hits[i];
  opt cap = tox_num(get(row, "Market_Cap"));
  if(cap && *cap <= 0) cap.reset();
  if(cap && *cap < 1e5) *cap *= 1e6;
  if(cap && *cap >= 300e6) return "";
  return "China small cap (" + where + "; market cap " + (cap ? "$" + fmtf(*cap / 1e6, 0) + "M" : std::string("unknown")) + ")";
}

inline std::pair<int, std::vector<std::string>> tox_score(const Row &row, const std::string &text) {
  std::vector<std::pair<double, std::string>> hits;
  auto add = [&](double p, const std::string &why) { if(p) hits.push_back({p, why}); };
  opt price = tox_or({tox_num(get(row, "Price")), tox_num(get(row, "Close")), tox_num(get(row, "Reference_Price"))});
  if(price && *price > 0)
    for(auto lp : {std::pair<int, int>{1, 25}, {2, 15}, {5, 5}})
      if(*price < lp.first) { add(lp.second, "price under $" + std::to_string(lp.first)); break; }
  opt cap = tox_num(get(row, "Market_Cap"));
  if(cap && *cap > 0) {
    double c = *cap < 1e5 ? *cap * 1e6 : *cap;
    if(c < 50e6) { add(20, "market cap under $50M"); if(c < 5e6) add(10, "market cap under $5M"); }
    else if(c < 300e6) add(10, "market cap under $300M");
  }
  opt fl = tox_or({tox_num(get(row, "Float_Shares")), tox_num(get(row, "Shares_Float"))});
  if(fl && 0 < *fl) { double x = *fl < 1e4 ? *fl * 1e6 : *fl; if(x < 2e6) add(5, "float under 2M"); }
  opt hi;
  if(price && *price) {
    opt h = tox_num(get(row, "High_52W"));
    if(h && *h > 0) hi = h;
    else {
      opt p = tox_num(get(row, "High52_Pct"));
      if(p) { double q = std::fabs(*p) > 1.5 ? *p / 100 : *p; if(-1 < q && q <= 0) hi = *price / (1 + q); }
    }
  }
  if(hi && *hi && price && *price && *price < 0.05 * *hi) add(10, "price " + fmtf(100 * *price / *hi, 1) + "% of the 52w high");
  opt eps = tox_num(get(row, "EPS_TTM"));
  if(eps && *eps < 0 && price && 0 < *price && *price < 1) add(10, "negative EPS under $1");
  if(eps && *eps < 0 && price && *price && std::fabs(*eps) > *price) add(30, "EPS " + fmtg(*eps) + " larger than the price");
  // reverse_split: the rows carry no split data ('?')
  std::string d = tox_str(get(row, "Last_Split_Date"));
  bool no_split = d.empty() || lower(d) == "nan" || lower(d) == "none";
  if(no_split && hi && *hi && price && *price && *price < 0.01 * *hi) add(10, "reverse split likely (52w high)");
  std::vector<double> gains;
  for(opt g : {tox_pct(get(row, "Gainer_Change")), tox_pct(get(row, "Change")), tox_num(get(row, "Runner_Gain_Pct"))}) if(g) gains.push_back(*g);
  if(!gains.empty()) {
    double mv = *std::max_element(gains.begin(), gains.end());
    if(mv >= 50) add(mv >= 100 ? 15 : 10, "up " + fmtf(mv, 0) + "%");
  }
  std::string country = tox_str(get(row, "Country"));
  { size_t a = country.find_first_not_of(" \t\n\r"), b = country.find_last_not_of(" \t\n\r");
    country = a == std::string::npos ? "" : country.substr(a, b - a + 1); }
  std::string lc = lower(country), uc = country;
  for(auto &c : uc) c = (char)std::toupper((unsigned char)c);
  if(lc == "nan" || lc == "none" || lc == "null" || lc == "-") country = "";
  if(!country.empty() && uc != "USA" && uc != "US" && uc != "UNITED STATES") add(10, "non-US (" + country + ")");
  std::string china = china_small_cap(row);
  if(!china.empty()) add(40, china);
  const json &sfv = get(row, "Short_Percent_Of_Float");
  opt sf = (sfv.is_null() || (sfv.is_string() && sfv.get<std::string>().empty())) ? std::nullopt : tox_pct(sfv);
  if(sf && *sf >= 30) add(5, "short float " + fmtf(*sf, 0) + "%");
  std::string words = text;
  for(const char *k : {"News_Hot_Title", "News_Title", "News_Headline", "Headline", "title", "Reasons", "News"})
    words += " " + tox_str(get(row, k));
  static const std::vector<std::tuple<int, std::string, std::regex>> NEWS_WORDS = {
    {50, "bankruptcy", std::regex("\\b(bankrupt\\w*|chapter\\s*11|chapter\\s*7)\\b", std::regex::icase)},
    {40, "dilution", std::regex("\\b(offering|registered direct|at[- ]the[- ]market|ATM program|private placement|"
                                "warrants?|dilut\\w*|shelf registration|S-1|F-1|S-3|F-3|424B\\d?)\\b", std::regex::icase)},
    {30, "listing risk", std::regex("\\b(reverse (stock )?split|delist\\w*|deficiency notice|minimum bid|"
                                    "nasdaq notice|non-?compliance|going concern)\\b", std::regex::icase)}};
  for(auto &nw : NEWS_WORDS) {
    std::smatch m;
    if(std::regex_search(words, m, std::get<2>(nw))) add(std::get<0>(nw), "news: " + std::get<1>(nw) + " (" + m.str(0) + ")");
  }
  double sum = 0;
  std::vector<std::string> why;
  for(auto &h : hits) { sum += h.first; why.push_back(h.second); }
  return {std::max(0, std::min(100, (int)sum)), why};
}

inline Row tox_annotate(const Row &row, const std::string &text) {
  auto [tox, why] = tox_score(row, text);
  Row out = row;
  std::string w;
  for(size_t i = 0; i < why.size(); i++) w += (i ? "; " : "") + why[i];
  out["Toxicity"] = tox;
  out["Toxicity_Reasons"] = w;
  if(tox) {
    std::string tag = "toxicity " + std::to_string(tox);
    if(!why.empty()) { tag += " ("; for(size_t i = 0; i < why.size(); i++) tag += (i ? ", " : "") + why[i]; tag += ")"; }
    std::string prev = tox_str(get(row, "Tech_Reasons"));
    size_t a = prev.find_first_not_of(" \t\n\r"), b = prev.find_last_not_of(" \t\n\r");
    prev = a == std::string::npos ? "" : prev.substr(a, b - a + 1);
    if(prev.find("toxicity ") == std::string::npos) out["Tech_Reasons"] = prev.empty() ? tag : prev + "; " + tag;
  }
  return out;
}

// -- daytrade.to_frame ------------------------------------------------------------------------------------------
static const std::vector<std::string> DT_CSV_COLUMNS = {
  "DT_Rank", "Session_Day", "Ticker", "Company", "Day_Trade_Score", "Sessions", "Collapse_Risk", "Reference_Price",
  "Reference_Source", "Entry_Style", "Entry_Style_Note", "Buy_Start", "Add_Price", "Stop_Exit", "Average_Entry",
  "Sell_Target_1", "Sell_Target_2", "Sell_Target_3", "Sell_Target_4", "Gain_To_Peak_Pct", "Gain_To_T2_From_Average_Pct",
  "Risk_From_Average_Pct", "Reward_Risk", "Resistance", "Warnings", "Exit_Rules", "Earnings_Timing", "AH_Change",
  "PM_Change", "Gainer_Change", "Gainer_Slot", "News_Rating", "News_Hot_Rating", "News_Hot_Title", "News_Hot_Time",
  "News_Slot", "Close", "Change", "RVOL", "ATR_Pct", "RSI_14", "Runup_P50", "Runup_P70", "Runup_P85", "Runup_P95",
  "Dip_P40", "Dip_P75", "Dip_P90", "Profile_Days", "Float_Shares", "Short_Percent_Of_Float", "News_Tags", "Latest_News",
  "Reasons", "DT_Move", "DT_Volume", "DT_Catalyst", "DT_Momentum", "DT_Setup", "DT_Squeeze", "DT_Price", "DT_Penalty", "DT_Tox_Penalty",
  "Entry_State", "Chase_Line", "Entry_Note", "Intraday_Trend", "Peak_Broken", "Peak_Time", "Break_Time", "Selloff_Type",
  "Cycle_Note", "Entry_Window", "Peak_Window", "Bounce_Window", "Intraday_Last", "Session_High", "Session_Low",
  "Timing_Days", "Bars_Source", "Chart", "Direction", "ATR_14", "Session_Phase", "Day_Score", "Session_Score",
  "Session_Move", "Session_Levels", "PM_Last", "AH_Last", "PM_Buy_Window", "PM_Sell_Window", "PM_Dip_Pct",
  "PM_Swing_Pct", "PM_Timing_Days", "AH_Buy_Window", "AH_Sell_Window", "AH_Dip_Pct", "AH_Swing_Pct", "AH_Timing_Days",
  "Regression_Adj", "Regression_Note", "Tech_Pass", "Tech_Passed", "Tech_Checks", "Tech_Reasons", "Tech_Refusal",
  "News_Points", "Tech_Points", "Market_Cap", "Country", "Toxicity", "Toxicity_Reasons",
  // the hot picks (picks.py; internal: public_table drops them)
  "Pick_Source", "Pick_Reason", "Pick_Size_Factor", "Pick_Priority", "Pick_Id", "Pick_Slot", "Etf_Slot",
  "Premium_Slot", "Premium_Regime",
  // the macro calendar (python/osa_macro): the day's release times and the released readings
  "Macro_Event", "Macro_Surprise"};

// legacy_columns false (sip_plan_settings.h, CHANGELOG D20): a list row as one entry per position. The "Add zone"
// entry state (at or under the old add level, above the stop) is a "Buy window": under the start price, above the
// stop. The exit rules name no add and no blended cost: past the stop the trade is wrong; after Target 2 the stop
// goes to the entry (Buy_Start). The levels, the scores and the other columns are not changed.
inline void single_entry(Row &r) {
  auto pt = [](double x) { return fmtf(x, std::fabs(x) < 1 ? 4 : 2); };   // intraday._pt
  auto p2 = [&](const char *k) { return fmtf(num_or_nan(get(r, k)), 2); };
  if(str(r, "Entry_State") == "Add zone") {
    opt last = f(r, "Intraday_Last"), buy = f(r, "Buy_Start"), stop = f(r, "Stop_Exit");
    r["Entry_State"] = "Buy window";
    r["Entry_Note"] = "Price " + (last ? pt(*last) : std::string("?")) + " is under the start price (" +
                      (buy ? pt(*buy) : std::string("?")) + ") and above the stop " + (stop ? pt(*stop) : std::string("?")) +
                      ": one entry, not a chase; keep the stop.";
  }
  auto it = r.find("Exit_Rules");
  if(it == r.end() || !it->is_array()) return;
  for(auto &rule : *it) {
    if(!rule.is_string()) continue;
    const std::string s = rule.get<std::string>();
    if(s.rfind("EXIT the whole position if it trades below ", 0) == 0 && s.find("never add below it") != std::string::npos)
      rule = "EXIT the whole position if it trades below " + p2("Stop_Exit") +
             " - one entry, never add: past the stop the trade is wrong, not cheaper.";
    else if(s.rfind("After Target 2 (", 0) == 0 && s.find("move the stop up to your blended") != std::string::npos)
      rule = "After Target 2 (" + p2("Sell_Target_2") + ") move the stop up to your entry (" + p2("Buy_Start") +
             "): never let a winner turn into a loss.";
    else if(s.rfind("After Target 2 (", 0) == 0 && s.find("raise your exit to your blended cost") != std::string::npos)
      rule = "After Target 2 (" + p2("Sell_Target_2") + ") raise your exit to your entry (" + p2("Buy_Start") + ").";
  }
}

// A plan list that the old OSA already published (its CSV text, the old OSA's columns) shown in the one-entry form
// (legacy_columns false, D20), for the website preview of today's published lists (`osa_services sip one-entry`): the
// same rows, in the same order, with the same cells as published, less Add_Price, Entry_Style and Entry_Style_Note,
// and with Entry_State / Entry_Note / Exit_Rules as single_entry rewrites them. No cell is recomputed or re-formatted
// and the plan is never re-run. Exit_Rules is published as the rules joined with "; " and split back the same way.
// The night list (no Exit_Rules column) only loses Add_Price. false with why when the text is not a plan list.
inline bool one_entry_list_csv(const std::string &text, std::string &out, std::string &why) {
  Table t;
  parse_csv(text, t);
  for(const char *c : {"Ticker", "Buy_Start", "Stop_Exit"})
    if(!t.has(c)) return (why = std::string("not a SIP plan list (no column ") + c + ")"), false;
  const std::vector<std::string> keep = without_scale_in(t.columns);
  auto line = [](const std::vector<std::string> &v) {
    std::string s;
    for(size_t i = 0; i < v.size(); i++) s += (i ? "," : "") + csv_field(v[i]);
    return s + "\n";
  };
  out = line(keep);
  for(size_t r = 0; r < t.rows.size(); r++) {
    Row row = json::object();
    for(const char *k : {"Intraday_Last", "Buy_Start", "Stop_Exit", "Sell_Target_2"})
      if(t.has(k) && !std::isnan(t.num(r, k))) row[k] = t.num(r, k);
    for(const char *k : {"Entry_State", "Entry_Note"})
      if(t.has(k)) row[k] = t.cell(r, k);
    if(t.has("Exit_Rules")) {
      json rules = json::array();
      const std::string &s = t.cell(r, "Exit_Rules");
      for(size_t a = 0; !s.empty() && a <= s.size();) {
        size_t b = s.find("; ", a);
        rules.push_back(s.substr(a, b == std::string::npos ? std::string::npos : b - a));
        if(b == std::string::npos) break;
        a = b + 2;
      }
      row["Exit_Rules"] = rules;
    }
    single_entry(row);
    std::vector<std::string> cells;
    for(const std::string &c : keep) {
      if((c == "Entry_State" || c == "Entry_Note") && row.contains(c)) cells.push_back(row[c].get<std::string>());
      else if(c == "Exit_Rules" && row.contains(c)) {
        std::string j;
        for(size_t i = 0; i < row[c].size(); i++) j += (i ? "; " : "") + row[c][i].get<std::string>();
        cells.push_back(j);
      } else cells.push_back(r < t.rows.size() && t.index.at(c) < t.rows[r].size() ? t.rows[r][t.index.at(c)] : "");
    }
    out += line(cells);
  }
  return true;
}

// legacy: the old OSA's columns (DT_CSV_COLUMNS); false: without the scale-in columns (sip_plan_settings.h)
inline Table2 dt_frame(const std::vector<Row> &keep, bool legacy = true) {
  std::vector<Row> rows;
  const std::vector<std::string> names = legacy ? DT_CSV_COLUMNS : without_scale_in(DT_CSV_COLUMNS);
  std::set<std::string> cols(names.begin(), names.end());
  for(auto &r : keep) {
    const json &ln = get(r, "Latest_News");
    std::string text;
    if(ln.is_array()) { for(size_t i = 0; i < ln.size(); i++) text += (i ? "; " : "") + py_obj_str(ln[i]); }
    else text = truthy(ln) ? (is_nan(ln) ? "nan" : py_obj_str(ln)) : "";
    Row a = tox_annotate(r, text), o = json::object();
    for(auto it = a.begin(); it != a.end(); ++it) {
      if(!cols.count(it.key())) continue;
      if(it->is_array()) {
        std::string j;
        for(size_t i = 0; i < it->size(); i++) j += (i ? "; " : "") + (*it)[i].get<std::string>();
        o[it.key()] = j;
      } else o[it.key()] = *it;
    }
    rows.push_back(o);
  }
  return make_table(rows, names);
}

// -- writing ------------------------------------------------------------------------------------------------------
// every file goes through osa_prod's one atomic write (json_io: temp file, fsync, rename; a reader never sees half a file)
inline bool write_file(const std::string &path, const std::string &body) { return osa::atomic_write(path, body); }

// storage.atomic_write_csv of a public reports file: the full table to var/internal/<path>, the scrubbed one to <path>
inline bool write_public_csv(const std::string &data, const std::string &rel, const Table2 &t) {
  return write_file(data + "/var/internal/" + rel, to_csv(t)) && write_file(data + "/" + rel, to_csv(public_table(t)));
}

static const std::vector<std::string> LEAD_COLUMNS = {
  "Ticker", "SIP_Score", "Action", "Direction", "Side", "Close", "Change", "Gap", "RVOL", "ATR_Pct", "RSI_14", "ADX_14",
  "Entry", "Stop", "Target_1", "Target_2", "Risk_Per_Share", "Reasons", "Activity_Score", "Setup_Score", "Direction_Score"};

// sip_candidates.csv: the results frame (order_columns), TAM_Report dropped, round(4)
inline Table2 candidates_table(const std::vector<Row> &pre_frame_rows, const std::vector<Row> &sorted) {
  std::vector<std::string> cols = columns_of(pre_frame_rows), out;
  std::set<std::string> have(cols.begin(), cols.end()), lead;
  for(auto &c : LEAD_COLUMNS) if(have.count(c)) { out.push_back(c); lead.insert(c); }
  for(auto &c : cols) if(!lead.count(c) && c != "TAM_Report") out.push_back(c);
  // the dtypes come from the rows before the round trip (pd.DataFrame(rows)), the order from the sorted frame
  Table2 dt = make_table(pre_frame_rows, out), t = make_table(sorted, out);
  for(size_t i = 0; i < t.cols.size(); i++) t.cols[i].dtype = dt.cols[i].dtype;
  for(auto &c : t.cols)
    if(c.dtype == DType::Float) for(auto &v : c.cells) { if(v.is_null()) v = NaN; }
  round4(t);
  return t;
}

// report_movers.movers_frame on a screen table (its dtypes from <name>_dtypes.json): Change >= min_change, biggest first
inline Table2 movers_table(const Table &screen, const json &dtypes, int top, double min_change, bool rounded = true) {
  Table2 t;
  if(screen.empty() || !screen.has("Change")) return t;
  std::vector<size_t> ix;
  for(size_t r = 0; r < screen.size(); r++) { double c = screen.num(r, "Change"); if(c == c && c >= min_change) ix.push_back(r); }
  if(ix.empty()) return t;
  std::stable_sort(ix.begin(), ix.end(), [&](size_t a, size_t b) { return screen.num(a, "Change") > screen.num(b, "Change"); });
  if((int)ix.size() > top) ix.resize((size_t)top);
  Column rank; rank.name = "Rank"; rank.dtype = DType::Int;
  for(size_t k = 0; k < ix.size(); k++) rank.cells.push_back((int64_t)(k + 1));
  t.cols.push_back(rank);
  for(auto &c : screen.columns) {
    Column col; col.name = c;
    std::string dt = dtypes.contains(c) && dtypes[c].is_string() ? dtypes[c].get<std::string>() : "object";
    col.dtype = dt.rfind("float", 0) == 0 ? DType::Float : DType::Object;     // the rest: kept as the CSV text
    for(size_t r : ix) {
      const std::string &s = screen.cell(r, c);
      if(col.dtype == DType::Float) col.cells.push_back(s.empty() ? json(NaN) : json(std::strtod(s.c_str(), nullptr)));
      else col.cells.push_back(s.empty() ? json(nullptr) : json(s));
    }
    t.cols.push_back(std::move(col));
  }
  t.rows = ix.size();
  if(rounded) round4(t);
  return t;
}

// a screen table (universe / gainers) as pandas holds it: float columns parsed (and rounded by round4), the rest
// kept as the CSV text it was written as
inline Table2 screen_table(const Table &screen, const json &dtypes, bool rounded = true) {
  Table2 t;
  t.rows = screen.size();
  for(auto &c : screen.columns) {
    Column col; col.name = c;
    std::string dt = dtypes.contains(c) && dtypes[c].is_string() ? dtypes[c].get<std::string>() : "object";
    col.dtype = dt.rfind("float", 0) == 0 ? DType::Float : DType::Object;
    for(size_t r = 0; r < screen.size(); r++) {
      const std::string &s = screen.cell(r, c);
      if(col.dtype == DType::Float) col.cells.push_back(s.empty() ? json(NaN) : json(std::strtod(s.c_str(), nullptr)));
      else col.cells.push_back(s.empty() ? json(nullptr) : json(s));
    }
    t.cols.push_back(std::move(col));
  }
  if(rounded) round4(t);
  return t;
}

inline std::vector<Row> table_rows(const Table2 &t) {          // DataFrame.to_dict('records')
  std::vector<Row> out(t.rows, json::object());
  for(auto &c : t.cols) for(size_t i = 0; i < t.rows; i++) out[i][c.name] = c.cells[i];
  return out;
}

// storage.prune_runs: keeps the files of the newest `keep` run stamps in dir; older runs' files move to dir/history
inline int prune_runs(const std::string &dir, int keep) {
  namespace fs = std::filesystem;
  std::error_code ec;
  if(keep <= 0 || !fs::is_directory(dir, ec)) return 0;
  static const std::regex stamp_re("_(\\d{8}_\\d{6})\\.(csv|png|html)$");
  std::map<std::string, std::vector<fs::path>> by;
  for(auto &e : fs::directory_iterator(dir, ec)) {
    std::smatch m;
    std::string name = e.path().filename().string();
    if(e.is_regular_file(ec) && std::regex_search(name, m, stamp_re)) by[m[1].str()].push_back(e.path());
  }
  if((int)by.size() <= keep) return 0;
  fs::path store = fs::path(dir) / "history";
  fs::create_directories(store, ec);
  int moved = 0, n = (int)by.size() - keep;
  for(auto it = by.begin(); it != by.end() && n > 0; ++it, --n)
    for(auto &p : it->second) { fs::rename(p, store / p.filename(), ec); if(!ec) moved++; }
  return moved;
}

}  // namespace osa::sip

#endif
