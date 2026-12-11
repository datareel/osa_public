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

// fam_fund.h: the OSA FAM company fundamentals in C++ (osa_public python/osa_fam: pipeline.company_fundamentals,
// fundamentals.extract, elite.load_elite_fundamentals / merge_fundamentals, scoring.fam_score, toxic.assess /
// load_split_calendar). One company's (row, checks, toxic signals) go to the fundamentals cache,
// var/osa_fam/fundamentals/<TICKER>.json, as the Python wrote it ({"epoch", "row", "checks", "signals"}).
//
// Sources: Finviz Elite's export (overview, valuation, financial, ownership tables, joined by ticker) is primary when
// FINVIZ_AUTH_TOKEN is set, and Yahoo's company profile fills the gaps (python/osa_yahoo/ticker_serve.py, yfinance:
// the profile, the split history and the statements for Altman Z''). The Nasdaq split calendar is read over HTTP.
// OSA_FAM_RECORD=DIR / OSA_FAM_REPLAY=DIR record and replay the Yahoo reads; OSA_FAM_SOURCES_RECORD=DIR /
// OSA_FAM_SOURCES_REPLAY=DIR the Finviz tables and the split calendar (sources.json).
//
// NOTICE: Rules based estimate from public market data. It is not financial advice.

#ifndef OSA_HOLD_FAM_FUND_H
#define OSA_HOLD_FAM_FUND_H

#include <time.h>

#include <cmath>
#include <regex>

#include "finviz.h"
#include "hold_fmt.h"
#include "yahoo_serve.h"

namespace hold {
namespace famfund {

inline bool okv(const J &v) { return v.is_number() && !v.is_boolean() && std::isfinite(v.get<double>()); }
inline double dv(const J &v) { return okv(v) ? v.get<double>() : NAN; }
// Python round(x, d): the correctly rounded decimal, as printf gives it
inline double py_round2(double x, int d) {
  if(!std::isfinite(x)) return x;
  char b[512];
  snprintf(b, sizeof b, "%.*f", d, x);
  double r = std::strtod(b, nullptr);
  if(r == 0 && std::signbit(x)) r = -0.0;
  return r;
}
inline std::string f2(double v) { return fixed(v, 2); }
inline std::string f1(double v) { return fixed(v, 1); }
inline std::string p1(double v) { return pctf(v, 1); }                       // f"{v:.1%}"
inline std::string c0(double v) { return commas(fixed(v, 0)); }              // f"{v:,.0f}"

// fundamentals.number: a finite float, or None (bools, text that is not a number, NaN)
inline std::optional<double> number(const J &v) {
  if(v.is_null() || v.is_boolean()) return std::nullopt;
  double x;
  if(v.is_number()) x = v.get<double>();
  else if(v.is_string()) {
    std::string s = v.get<std::string>();
    size_t a = s.find_first_not_of(" \t\r\n\f\v"), b = s.find_last_not_of(" \t\r\n\f\v");
    if(a == std::string::npos) return std::nullopt;
    s = s.substr(a, b - a + 1);
    std::string l = s;
    for(auto &c : l) c = (char)std::tolower((unsigned char)c);
    if(l.find('x') != std::string::npos && l.find("inf") == std::string::npos) return std::nullopt;   // no hex in Python
    s.erase(std::remove(s.begin(), s.end(), '_'), s.end());
    char *end = nullptr;
    x = std::strtod(s.c_str(), &end);
    if(end == s.c_str() || *end) return std::nullopt;
  } else return std::nullopt;
  if(!std::isfinite(x)) return std::nullopt;
  return x;
}

inline bool truthy_v(const J &v) {
  if(v.is_null()) return false;
  if(v.is_boolean()) return v.get<bool>();
  if(v.is_number()) return v.get<double>() != 0 || std::isnan(v.get<double>());
  if(v.is_string()) return !v.get<std::string>().empty();
  return !v.empty();
}

// fundamentals.extract: the company profile's numbers and texts (NaN for a missing number)
inline J extract(const J &info_in) {
  static const std::vector<std::pair<std::string, std::vector<std::string>>> NUMBERS = {
    {"Price", {"currentPrice", "regularMarketPrice", "previousClose"}}, {"Trailing_EPS", {"trailingEps", "epsTrailingTwelveMonths"}},
    {"Forward_EPS", {"forwardEps", "epsForward"}}, {"Trailing_PE", {"trailingPE"}}, {"Forward_PE", {"forwardPE"}},
    {"PEG", {"trailingPegRatio", "pegRatio"}}, {"Price_To_Book", {"priceToBook"}}, {"Book_Value", {"bookValue"}},
    {"Price_To_Sales", {"priceToSalesTrailing12Months"}}, {"EV_To_EBITDA", {"enterpriseToEbitda"}}, {"ROE", {"returnOnEquity"}},
    {"ROA", {"returnOnAssets"}}, {"Profit_Margin", {"profitMargins"}}, {"Operating_Margin", {"operatingMargins"}},
    {"Gross_Margin", {"grossMargins"}}, {"Revenue_Growth", {"revenueGrowth"}}, {"Earnings_Growth", {"earningsGrowth", "earningsQuarterlyGrowth"}},
    {"Free_Cash_Flow", {"freeCashflow"}}, {"Operating_Cash_Flow", {"operatingCashflow"}}, {"Current_Ratio", {"currentRatio"}},
    {"Quick_Ratio", {"quickRatio"}}, {"Total_Cash", {"totalCash"}}, {"Total_Debt", {"totalDebt"}}, {"Total_Revenue", {"totalRevenue"}},
    {"EBITDA", {"ebitda"}}, {"Enterprise_Value", {"enterpriseValue"}}, {"Market_Cap", {"marketCap"}},
    {"Dividend_Yield", {"trailingAnnualDividendYield"}}, {"Payout_Ratio", {"payoutRatio"}}, {"Target_Mean", {"targetMeanPrice"}},
    {"Target_High", {"targetHighPrice"}}, {"Target_Low", {"targetLowPrice"}}, {"Recommendation_Mean", {"recommendationMean"}},
    {"Analyst_Count", {"numberOfAnalystOpinions"}}, {"High_52W", {"fiftyTwoWeekHigh"}}, {"Low_52W", {"fiftyTwoWeekLow"}},
    {"Beta", {"beta"}}, {"Employees", {"fullTimeEmployees"}}, {"Float_Shares", {"floatShares"}}, {"Shares_Short", {"sharesShort"}},
    {"Short_Percent_Of_Float", {"shortPercentOfFloat"}}, {"Short_Ratio", {"shortRatio"}}, {"Avg_Volume", {"averageVolume"}},
    {"Avg_Volume_10D", {"averageVolume10days"}}, {"Insider_Own", {"heldPercentInsiders"}}, {"Institution_Own", {"heldPercentInstitutions"}}};
  static const std::vector<std::pair<std::string, std::vector<std::string>>> TEXTS = {
    {"Company", {"longName", "shortName"}}, {"Exchange", {"exchange"}}, {"Sector", {"sector"}}, {"Industry", {"industry"}},
    {"City", {"city"}}, {"State", {"state"}}, {"Country", {"country"}}, {"Website", {"website"}}, {"Quote_Type", {"quoteType"}},
    {"Recommendation", {"recommendationKey"}}, {"Currency", {"financialCurrency", "currency"}}};
  J info = info_in.is_object() ? info_in : J::object();
  std::map<std::string, std::optional<double>> nums;
  J out = J::object();
  for(auto &n : NUMBERS) {
    std::optional<double> v;
    for(auto &k : n.second) { auto x = number(jget(info, k.c_str())); if(x) { v = x; break; } }
    nums[n.first] = v;
    out[n.first] = nullptr;
  }
  for(auto &t : TEXTS) {
    std::string v;
    for(auto &k : t.second) if(info.contains(k) && truthy_v(info[k])) { v = py_str(info[k]); break; }
    out[t.first] = v;
  }
  auto raw = number(jget(info, "debtToEquity"));
  std::optional<double> de = raw ? std::optional<double>(*raw / 100) : std::nullopt;
  if(!nums["Short_Percent_Of_Float"] && nums["Shares_Short"] && *nums["Shares_Short"] != 0 && nums["Float_Shares"] && *nums["Float_Shares"] != 0)
    nums["Short_Percent_Of_Float"] = *nums["Shares_Short"] / *nums["Float_Shares"];
  auto price = nums["Price"], target = nums["Target_Mean"];
  std::optional<double> up = (price && *price != 0 && target && *target != 0) ? std::optional<double>(*target / *price - 1) : std::nullopt;
  for(auto &n : NUMBERS) out[n.first] = nums[n.first] ? J(*nums[n.first]) : J(NAN);
  out["Debt_To_Equity"] = de ? J(*de) : J(NAN);
  out["Target_Upside"] = up ? J(*up) : J(NAN);
  return out;
}

// fundamentals.is_fund: an ETF or other fund (Yahoo quoteType, or Finviz's "Exchange Traded Fund" industry)
inline std::string strip_s(const std::string &s) {
  size_t a = s.find_first_not_of(" \t\r\n\f\v"), b = s.find_last_not_of(" \t\r\n\f\v");
  return a == std::string::npos ? "" : s.substr(a, b - a + 1);
}
inline bool is_fund(const J &f) {
  if(!f.is_object() || f.empty()) return false;
  J q = truthy_v(jget(f, "Quote_Type")) ? f["Quote_Type"] : jget(f, "quoteType");
  std::string qt = truthy_v(q) ? strip_s(py_str(q)) : "", ind = truthy_v(jget(f, "Industry")) ? strip_s(py_str(f["Industry"])) : "";
  for(auto &c : qt) c = (char)std::toupper((unsigned char)c);
  for(auto &c : ind) c = (char)std::tolower((unsigned char)c);
  return qt == "ETF" || qt == "MUTUALFUND" || qt == "CLOSEDENDFUND" || ind == "exchange traded fund";
}

// ---- Finviz Elite (elite.py): {TICKER: fundamentals} from the four tables joined by ticker
// a cell as pandas holds it after read_csv(keep_default_na=False, na_values=['']) and _scale_units, one exchange's frame
struct Cell { bool text = false; std::string s; double x = NAN; };
using EliteRow = std::map<std::string, Cell>;

inline std::map<std::string, EliteRow> elite_frame(const osafetch::RawTable &t) {
  std::map<std::string, EliteRow> out;
  std::vector<bool> numeric(t.cols.size(), true);
  for(size_t i = 0; i < t.cols.size(); i++)
    for(auto &r : t.rows) { std::string c = i < r.size() ? r[i] : ""; if(!c.empty() && std::isnan(osafetch::pandas_xstrtod(c))) { numeric[i] = false; break; } }
  int ti = -1;
  for(size_t i = 0; i < t.cols.size(); i++) if(t.cols[i] == "Ticker") ti = (int)i;
  if(ti < 0) return out;
  for(auto &r : t.rows) {
    EliteRow row;
    for(size_t i = 0; i < t.cols.size(); i++) {
      std::string c = i < r.size() ? r[i] : "";
      Cell cell;
      auto sc = osafetch::unit_scale().find(t.cols[i]);
      if(sc != osafetch::unit_scale().end()) cell.x = (numeric[i] ? (c.empty() ? NAN : osafetch::pandas_xstrtod(c)) : osafetch::to_numeric(c)) * sc->second;
      else if(numeric[i]) cell.x = c.empty() ? NAN : osafetch::pandas_xstrtod(c);
      else if(c.empty()) cell.x = NAN;
      else { cell.text = true; cell.s = c; }
      row[t.cols[i]] = cell;
    }
    std::string tk = (size_t)ti < r.size() ? r[(size_t)ti] : "";
    if(!tk.empty()) out[tk] = row;
  }
  return out;
}

inline double cell_number(const EliteRow &r, const std::string &col) {      // client.parse_number(row.get(col))
  auto it = r.find(col);
  if(it == r.end()) return NAN;
  return it->second.text ? osafetch::parse_number(it->second.s) : it->second.x;
}
inline std::string cell_text(const EliteRow &r, const std::string &col) {    // elite._text
  auto it = r.find(col);
  if(it == r.end()) return "";
  if(it->second.text) return strip_s(it->second.s);
  if(std::isnan(it->second.x)) return "";
  return strip_s(py_repr(it->second.x));
}

inline J extract_elite(const EliteRow &row) {
  static const std::vector<std::pair<std::string, std::string>> NUMS = {
    {"Price", "Price"}, {"Trailing_PE", "P/E"}, {"Forward_PE", "Forward P/E"}, {"PEG", "PEG"}, {"Price_To_Book", "P/B"},
    {"Price_To_Sales", "P/S"}, {"ROE", "Return on Equity"}, {"ROA", "Return on Assets"}, {"Profit_Margin", "Profit Margin"},
    {"Operating_Margin", "Operating Margin"}, {"Gross_Margin", "Gross Margin"}, {"Current_Ratio", "Current Ratio"},
    {"Quick_Ratio", "Quick Ratio"}, {"Dividend_Yield", "Dividend Yield"}, {"Market_Cap", "Market Cap"},
    {"Short_Percent_Of_Float", "Short Float"}, {"Short_Ratio", "Short Ratio"}, {"Float_Shares", "Shares Float"},
    {"Avg_Volume", "Average Volume"}, {"Insider_Own", "Insider Ownership"}, {"Institution_Own", "Institutional Ownership"},
    {"Revenue_Growth", "Sales Growth Past 5 Years"}, {"Earnings_Growth", "EPS Growth This Year"}};
  J out = J::object();
  for(auto &n : NUMS) out[n.first] = J(cell_number(row, n.second));
  out["Debt_To_Equity"] = J(cell_number(row, "Total Debt/Equity"));
  for(const char *t : {"Company", "Sector", "Industry"}) out[t] = cell_text(row, t);
  return out;
}

// elite.merge_fundamentals: Elite wins wherever it has a value, Yahoo fills the rest; the target upside again
inline J merge_fundamentals(const J &base, const J &elite) {
  if(!elite.is_object() || elite.empty()) return base;
  J out = base;
  for(auto it = elite.begin(); it != elite.end(); ++it) {
    const J &v = it.value();
    if(v.is_string()) { if(!v.get<std::string>().empty()) out[it.key()] = v; }
    else if(!v.is_null() && !(v.is_number_float() && std::isnan(v.get<double>()))) out[it.key()] = v;
  }
  auto good = [](const J &v) { return !v.is_null() && !(v.is_number_float() && std::isnan(v.get<double>())) && truthy_v(v); };
  J price = jget(out, "Price"), target = jget(out, "Target_Mean");
  out["Target_Upside"] = good(price) && good(target) ? J(target.get<double>() / price.get<double>() - 1) : J(NAN);
  return out;
}

// ---- toxic.py
inline std::optional<double> split_ratio(const J &text_v) {
  static const std::regex re(R"(^\s*(\d+(?:\.\d+)?)\s*(?::|-?\s*for\s*-?|/)\s*(\d+(?:\.\d+)?)\s*$)", std::regex::icase);
  std::string text = truthy_v(text_v) ? py_str(text_v) : "";
  std::smatch m;
  if(!std::regex_match(text, m, re)) return std::nullopt;
  double nw = std::stod(m[1]), old = std::stod(m[2]);
  if(nw > 0 && old > 0) return nw / old;
  return std::nullopt;
}
inline std::string gnum(double v) { return gfmt(v, 6); }
inline std::string ratio_text(double r) { return r < 1 ? "1-for-" + gnum(1 / r) : gnum(r) + "-for-1"; }

using Day = int64_t;                                         // days since 1970-01-01
inline Day day_of_ymd(int y, int m, int d) { struct tm tm{}; tm.tm_year = y - 1900; tm.tm_mon = m - 1; tm.tm_mday = d; return (Day)(timegm(&tm) / 86400); }
inline std::string iso_day(Day d) { time_t t = (time_t)d * 86400; struct tm tm{}; gmtime_r(&t, &tm); char b[16]; strftime(b, sizeof b, "%Y-%m-%d", &tm); return b; }
// toxic._date: a date, a Unix time (UTC), or '%m/%d/%Y' / '%Y-%m-%d' text
inline std::optional<Day> to_day(const J &v) {
  if(v.is_null()) return std::nullopt;
  auto n = number(v);
  if(n && *n > 0) return (Day)std::floor(*n / 86400.0);
  if(v.is_boolean() || v.is_number()) return std::nullopt;
  std::string s = strip_s(py_str(v));
  int a, b, c; char x, y;
  std::istringstream in(s);
  if(std::regex_match(s, std::regex(R"(\d{1,2}/\d{1,2}/\d{4})")) && (in >> a >> x >> b >> y >> c)) {
    if(a >= 1 && a <= 12 && b >= 1 && b <= 31) return day_of_ymd(c, a, b);
    return std::nullopt;
  }
  std::istringstream in2(s);
  if(std::regex_match(s, std::regex(R"(\d{4}-\d{1,2}-\d{1,2})")) && (in2 >> a >> x >> b >> y >> c)) {
    // x and y take the '-' (the month and day read positive; they were negated here before 11/20, so every
    // 'YYYY-MM-DD' split history date was dropped and Reverse_Splits_3Y missed the older reverse splits)
    if(b >= 1 && b <= 12 && c >= 1 && c <= 31) return day_of_ymd(a, b, c);
  }
  return std::nullopt;
}

struct SplitEntry { Day date; double ratio; };

// toxic.load_split_calendar: {TICKER: {Date, Ratio}} of the reverse splits on the Nasdaq calendar (the last year's and
// the coming ones), the latest per ticker
inline std::map<std::string, SplitEntry> split_calendar(const J &rows, Day today) {
  std::map<std::string, SplitEntry> out;
  if(!rows.is_array()) return out;
  for(auto &row : rows) {
    if(!row.is_object()) continue;
    std::string symbol = truthy_v(jget(row, "symbol")) ? strip_s(py_str(row["symbol"])) : "";
    for(auto &c : symbol) c = (char)std::toupper((unsigned char)c);
    auto ratio = split_ratio(jget(row, "ratio"));
    J dv_ = truthy_v(jget(row, "executionDate")) ? row["executionDate"] : jget(row, "payableDate");
    auto d = to_day(dv_);
    if(symbol.empty() || !ratio || *ratio >= 1 || !d || today - *d > 365) continue;
    auto it = out.find(symbol);
    if(it == out.end() || *d > it->second.date) out[symbol] = {*d, *ratio};
  }
  return out;
}
inline J nasdaq_split_rows(const J &doc) {
  J table = doc.is_object() && truthy_v(jget(doc, "data")) ? doc["data"] : J::object();
  if(!table.is_object()) return J::array();
  if(truthy_v(jget(table, "rows"))) return table["rows"];
  J cal = truthy_v(jget(table, "calendar")) ? table["calendar"] : J::object();
  return cal.is_object() && truthy_v(jget(cal, "rows")) ? cal["rows"] : J::array();
}

struct Statement { std::vector<std::string> index; std::vector<std::vector<J>> rows; bool empty() const { return index.empty(); } };
inline Statement statement_of(const J &j) {
  Statement s;
  if(!j.is_object()) return s;
  for(auto &x : j["index"]) s.index.push_back(py_str(x));
  for(auto &r : j["rows"]) { std::vector<J> row; for(auto &v : r) row.push_back(v); s.rows.push_back(row); }
  return s;
}
struct Unreadable {};
// altman_z's latest(): the newest value of the first label found (a label twice in the index: unreadable)
inline std::optional<double> latest(const Statement &st, std::initializer_list<const char *> labels) {
  if(st.empty()) return std::nullopt;
  for(const char *label : labels) {
    int n = 0, at = -1;
    for(size_t i = 0; i < st.index.size(); i++) if(st.index[i] == label) { n++; at = (int)i; }
    if(!n) continue;
    if(n > 1) throw Unreadable();
    for(auto &v : st.rows[(size_t)at]) { auto x = number(v.is_string() ? J() : v); if(x) return x; }
  }
  return std::nullopt;
}
inline std::optional<double> altman_z(const Statement &balance, const Statement &income) {
  std::optional<double> assets, liabilities, equity, retained, working, ebit;
  try {
    assets = latest(balance, {"Total Assets"});
    liabilities = latest(balance, {"Total Liabilities Net Minority Interest", "Total Liabilities"});
    equity = latest(balance, {"Stockholders Equity", "Common Stock Equity", "Total Equity Gross Minority Interest"});
    retained = latest(balance, {"Retained Earnings"});
    working = latest(balance, {"Working Capital"});
    if(!working) {
      auto ca = latest(balance, {"Current Assets"}), cl = latest(balance, {"Current Liabilities"});
      if(ca && cl) working = *ca - *cl;
    }
    ebit = latest(income, {"EBIT", "Operating Income"});
  } catch(const Unreadable &) { return std::nullopt; }
  if(!assets || *assets == 0 || !liabilities || *liabilities == 0 || !equity || !retained || !working || !ebit) return std::nullopt;
  double z = 6.56 * *working / *assets + 3.26 * *retained / *assets + 6.72 * *ebit / *assets + 1.05 * *equity / *liabilities;
  return py_round2(z, 2);
}


// ---- scoring.py: every check and the FAM score
inline J check_rows(const J &f) {
  J out = J::array();
  struct Step { std::function<bool(double)> test; int points; const char *words; };
  auto add = [&](const char *cat, const char *name, std::optional<double> value, int maximum, std::function<std::string(double)> fmt,
                 std::vector<Step> steps, const char *else_words) {
    if(!value || std::isnan(*value)) {
      out.push_back(J{{"Category", cat}, {"Check", name}, {"Value", ""}, {"Points", nullptr}, {"Max", maximum}, {"Verdict", "no data"}});
      return;
    }
    int points = 0; std::string words;
    for(auto &st : steps) if(st.test(*value)) { points = st.points; words = st.words; break; }
    out.push_back(J{{"Category", cat}, {"Check", name}, {"Value", fmt(*value)}, {"Points", points}, {"Max", maximum},
                    {"Verdict", words.empty() ? std::string(else_words) : words}});
  };
  auto get = [&](const char *k) -> std::optional<double> {
    const J &v = jget(f, k);
    if(v.is_null() || (v.is_number_float() && std::isnan(v.get<double>()))) return std::nullopt;
    if(v.is_number() && !v.is_boolean()) return v.get<double>();
    return std::nullopt;
  };
  auto eps = get("Trailing_EPS"), fwd = get("Forward_EPS");
  add("Profitability", "EPS (ttm)", eps, 5, f2, {{[](double v) { return v > 0; }, 5, "profitable"}}, "losing money");
  std::optional<double> growth = eps && fwd ? std::optional<double>(*fwd - *eps) : std::nullopt;
  double F = fwd ? *fwd : NAN, E = eps ? *eps : NAN;
  add("Profitability", "Forward EPS vs trailing", growth, 5, [F, E](double) { return f2(F) + " vs " + f2(E); },
      {{[F](double v) { return v > 0 && F > 0; }, 5, "earnings expected to grow"}, {[F](double) { return F > 0; }, 2, "profitable, not growing"}},
      "losses expected");
  add("Profitability", "Return on equity", get("ROE"), 8, p1,
      {{[](double v) { return v >= .15; }, 8, "excellent (15%+)"}, {[](double v) { return v >= .08; }, 5, "good (8%+)"}, {[](double v) { return v > 0; }, 2, "low"}},
      "negative");
  add("Profitability", "Net profit margin", get("Profit_Margin"), 7, p1,
      {{[](double v) { return v >= .15; }, 7, "high (15%+)"}, {[](double v) { return v >= .05; }, 4, "healthy (5%+)"}, {[](double v) { return v > 0; }, 2, "thin"}},
      "negative");
  add("Valuation", "Forward P/E", get("Forward_PE"), 8, f2,
      {{[](double v) { return 0 < v && v <= 15; }, 8, "cheap (15 or less)"}, {[](double v) { return 0 < v && v <= 25; }, 5, "fair (25 or less)"},
       {[](double v) { return 0 < v && v <= 40; }, 2, "expensive (40 or less)"}}, "very expensive or no earnings");
  add("Valuation", "PEG ratio", get("PEG"), 7, f2,
      {{[](double v) { return 0 < v && v <= 1; }, 7, "growth at a fair price (1 or less)"}, {[](double v) { return 0 < v && v <= 2; }, 4, "fair (2 or less)"},
       {[](double v) { return 0 < v && v <= 3; }, 1, "rich"}}, "expensive for its growth");
  add("Valuation", "Price / book", get("Price_To_Book"), 5, f2,
      {{[](double v) { return 0 < v && v <= 3; }, 5, "reasonable (3 or less)"}, {[](double v) { return 0 < v && v <= 6; }, 2, "high"}},
      "very high or negative book value");
  add("Valuation", "EV / EBITDA", get("EV_To_EBITDA"), 5, f2,
      {{[](double v) { return 0 < v && v <= 10; }, 5, "cheap (10 or less)"}, {[](double v) { return 0 < v && v <= 20; }, 2, "fair (20 or less)"}},
      "expensive or negative EBITDA");
  add("Financial health", "Debt / equity", get("Debt_To_Equity"), 10, f2,
      {{[](double v) { return 0 <= v && v < .5; }, 10, "low debt"}, {[](double v) { return 0 <= v && v < 1; }, 7, "moderate debt"},
       {[](double v) { return 0 <= v && v < 2; }, 3, "high debt"}}, "very high debt or negative equity");
  add("Financial health", "Current ratio", get("Current_Ratio"), 7, f2,
      {{[](double v) { return v >= 1.5; }, 7, "strong (1.5+)"}, {[](double v) { return v >= 1; }, 4, "adequate (1+)"}},
      "short term bills exceed short term assets");
  add("Financial health", "Free cash flow", get("Free_Cash_Flow"), 8, c0, {{[](double v) { return v > 0; }, 8, "positive"}}, "burning cash");
  add("Growth", "Revenue growth", get("Revenue_Growth"), 8, p1,
      {{[](double v) { return v >= .15; }, 8, "fast (15%+)"}, {[](double v) { return v >= .05; }, 5, "steady (5%+)"}, {[](double v) { return v > 0; }, 2, "slow"}},
      "shrinking");
  add("Growth", "Earnings growth", get("Earnings_Growth"), 7, p1,
      {{[](double v) { return v >= .15; }, 7, "fast (15%+)"}, {[](double v) { return v > 0; }, 3, "growing"}}, "shrinking");
  add("Analyst view", "Upside to mean target", get("Target_Upside"), 6, p1,
      {{[](double v) { return v >= .20; }, 6, "large (20%+)"}, {[](double v) { return v >= .05; }, 3, "some (5%+)"}, {[](double v) { return v > 0; }, 1, "small"}},
      "price is above the target");
  add("Analyst view", "Recommendation (1 buy - 5 sell)", get("Recommendation_Mean"), 4, f1,
      {{[](double v) { return v <= 2; }, 4, "buy"}, {[](double v) { return v <= 3; }, 2, "hold"}}, "sell");
  return out;
}

inline std::string rating(double score, double coverage, double min_coverage) {
  if(coverage < min_coverage) return "Limited data";
  return score >= 70 ? "Strong" : score >= 50 ? "Fair" : score >= 30 ? "Weak" : "Poor";
}

inline std::pair<J, J> fam_score(const J &f, double min_coverage) {
  J rows = check_rows(f);
  long long available = 0, earned = 0, total = 0;
  for(auto &r : rows) { total += r["Max"].get<long long>(); if(!r["Points"].is_null()) { available += r["Max"].get<long long>(); earned += r["Points"].get<long long>(); } }
  double score = available ? py_round2((double)(100 * earned) / (double)available, 1) : NAN;
  double coverage = (double)available / (double)total;
  J out = J::object();
  out["FAM_Score"] = J(score);
  out["FAM_Rating"] = available ? rating(score, coverage, min_coverage) : "Limited data";
  out["FAM_Points"] = earned; out["FAM_Points_Available"] = available;
  out["Coverage"] = J(py_round2(coverage, 2));
  for(const char *cat : {"Profitability", "Valuation", "Financial health", "Growth", "Analyst view"}) {
    long long cmax = 0, pts = 0;
    for(auto &r : rows) if(!r["Points"].is_null() && r["Category"] == cat) { cmax += r["Max"].get<long long>(); pts += r["Points"].get<long long>(); }
    std::string key = std::string("Score_") + cat;
    std::replace(key.begin(), key.end(), ' ', '_');
    out[key] = cmax ? J(py_round2((double)(100 * pts) / (double)cmax, 0)) : J(NAN);
  }
  return {out, rows};
}

// ---- toxic.assess
inline std::optional<double> num_of(const J &f, const char *k) { return number(jget(f, k)); }

struct ToxicInputs {                          // what assess fetches when it needs it
  std::function<std::optional<std::vector<std::pair<std::string, J>>>()> splits;              // nullopt: unavailable
  std::function<std::optional<std::pair<Statement, Statement>>()> statements;
};

inline std::pair<J, J> assess(const J &f, const J &info_in, Day today, const std::optional<SplitEntry> &cal, const ToxicInputs &in) {
  J info = info_in.is_object() ? info_in : J::object();
  auto price = num_of(f, "Price");
  std::string exchange;
  {
    J e = truthy_v(jget(f, "Exchange")) ? f["Exchange"] : jget(info, "exchange");
    exchange = truthy_v(e) ? py_str(e) : "";
    for(auto &c : exchange) c = (char)std::toupper((unsigned char)c);
  }
  // cash_runway_months
  std::optional<double> runway;
  {
    auto cash = num_of(f, "Total_Cash"), flow = num_of(f, "Operating_Cash_Flow");
    if(!flow) flow = num_of(f, "Free_Cash_Flow");
    if(flow && *flow < 0 && cash) runway = py_round2(std::max(*cash, 0.0) / (-*flow / 12), 1);
  }
  std::optional<bool> neg_equity;
  for(const char *k : {"Book_Value", "Price_To_Book", "Debt_To_Equity"}) { auto v = num_of(f, k); if(v) { neg_equity = *v < 0; break; } }
  auto ebitda = num_of(f, "EBITDA"), fcf = num_of(f, "Free_Cash_Flow"), debt = num_of(f, "Total_Debt"), cap = num_of(f, "Market_Cap"),
       current = num_of(f, "Current_Ratio");
  struct W { std::string name; bool hit; std::string value; };
  std::vector<W> warnings = {
    {"Current ratio under 1", current && *current < 1, current ? f2(*current) : ""},
    {"Negative EBITDA and free cash flow", ebitda && fcf && *ebitda < 0 && *fcf < 0, !ebitda || !fcf ? "" : "EBITDA " + c0(*ebitda) + ", FCF " + c0(*fcf)},
    {"Debt above the market cap", debt && cap && *cap > 0 && *debt > *cap, !debt || !cap ? "" : c0(*debt) + " vs " + c0(*cap)},
    {"Market cap under $25M", cap && 0 < *cap && *cap < 25e6, cap ? c0(*cap) : ""}};
  static const std::set<std::string> OTC = {"PNK", "OTC", "OQB", "OQX", "OEM", "OTCMKTS", "OTCQB", "OTCQX", "PINK", "GREY"};
  auto last_ratio = split_ratio(jget(info, "lastSplitFactor"));
  int whits = 0;
  for(auto &w : warnings) whits += w.hit;
  bool first_look = cal.has_value() || (last_ratio && *last_ratio < 1) || (neg_equity && *neg_equity) || (runway && *runway < 12) ||
                    (price && *price < 1.0) || OTC.count(exchange) || whits >= 1;
  std::optional<std::vector<std::pair<std::string, J>>> history;
  if(in.splits && last_ratio && *last_ratio < 1) history = in.splits();
  std::optional<double> z;
  if(in.statements && first_look) { auto st = in.statements(); if(st) z = altman_z(st->first, st->second); }

  // reverse_splits
  std::vector<std::pair<Day, double>> found;
  if(history) for(auto &h : *history) {
    auto r = number(h.second); auto d = to_day(J(h.first));
    if(r && 0 < *r && *r < 1 && d) found.push_back({*d, *r});
  }
  {
    auto r = split_ratio(jget(info, "lastSplitFactor")); auto d = to_day(jget(info, "lastSplitDate"));
    if(r && *r < 1 && d) found.push_back({*d, *r});
  }
  if(cal) found.push_back({cal->date, cal->ratio});
  std::sort(found.begin(), found.end());
  std::vector<std::pair<Day, double>> splits;
  for(auto &x : found) if(splits.empty() || x.first - splits.back().first > 5) splits.push_back(x);
  std::vector<std::pair<Day, double>> past, recent, serial;
  for(auto &x : splits) if(x.first <= today) past.push_back(x);
  for(auto &x : past) { if(today - x.first <= 365) recent.push_back(x); if(today - x.first <= 3 * 365) serial.push_back(x); }
  std::optional<SplitEntry> upcoming;
  if(cal && cal->date > today) upcoming = cal;
  auto when = [](const std::vector<std::pair<Day, double>> &items) {
    std::string o;
    for(auto &x : items) o += (o.empty() ? "" : ", ") + ratio_text(x.second) + " on " + iso_day(x.first);
    return o;
  };
  auto lastof = [](const std::vector<std::pair<Day, double>> &v) { return v.empty() ? v : std::vector<std::pair<Day, double>>{v.back()}; };

  J signals = J::array();
  auto add = [&](const std::string &group, const std::string &name, bool hit, const std::string &value, bool known = true) {
    signals.push_back(J{{"Group", group}, {"Signal", name}, {"Value", value}, {"Hit", known ? J(hit) : J()}});
  };
  std::string rw = when(lastof(recent));
  add("Reverse split", "Reverse split in the last 12 months", !recent.empty(), rw.empty() ? "none found" : rw);
  add("Reverse split", "2+ reverse splits in 3 years", serial.size() >= 2, std::to_string(serial.size()) + (serial.empty() ? "" : ": " + when(serial)));
  std::string up_text = upcoming ? ratio_text(upcoming->ratio) + " on " + iso_day(upcoming->date) : "";
  add("Reverse split", "Upcoming reverse split", upcoming.has_value(), upcoming ? up_text : "none announced");
  add("Severe distress", "Negative shareholders' equity", neg_equity && *neg_equity,
      !neg_equity ? "" : (*neg_equity ? "liabilities exceed assets" : "positive"), neg_equity.has_value());
  bool ocf = num_of(f, "Operating_Cash_Flow").has_value();
  add("Severe distress", "Cash runway under 12 months", runway && *runway < 12,
      !runway && ocf ? "not burning cash" : !runway ? "" : gnum(*runway) + " months", runway.has_value() || ocf);
  add("Severe distress", "Altman Z'' under 1.1", z && *z < 1.1, z ? f2(*z) : "", z.has_value());
  add("Delisting", "Price under $1 (exchange minimum bid)", price && *price < 1.0, price ? f2(*price) : "", price.has_value());
  add("Delisting", "Trades over the counter", OTC.count(exchange) > 0, exchange, !exchange.empty());
  for(auto &w : warnings) add("Warning sign", w.name, w.hit, w.value, !w.value.empty());

  std::map<std::string, int> hits;
  for(auto &sg : signals) if(sg["Hit"].is_boolean() && sg["Hit"].get<bool>()) hits[sg["Group"].get<std::string>()]++;
  int severe = hits["Severe distress"] + hits["Delisting"];
  std::string status;
  if((hits["Reverse split"] && severe) || severe >= 2) status = "Toxic";
  else if(hits["Reverse split"] || severe || hits["Warning sign"] >= 2) status = "At risk";
  std::string reasons;
  for(auto &sg : signals) {
    if(!(sg["Hit"].is_boolean() && sg["Hit"].get<bool>()) || sg["Group"] == "Warning sign") continue;
    std::string v = sg["Value"].get<std::string>();
    reasons += (reasons.empty() ? "" : "; ") + sg["Signal"].get<std::string>() + (v.empty() ? "" : " (" + v + ")");
  }
  if(!status.empty() && hits["Warning sign"]) {
    std::string warns;
    for(auto &sg : signals) if(sg["Hit"].is_boolean() && sg["Hit"].get<bool>() && sg["Group"] == "Warning sign") warns += (warns.empty() ? "" : ", ") + sg["Signal"].get<std::string>();
    reasons = reasons.empty() ? "warning signs: " + warns : reasons + "; warning signs: " + warns;
  }
  J fields = J::object();
  fields["Toxic_Status"] = status;
  fields["Toxic_Reasons"] = status.empty() ? "" : reasons;
  fields["Reverse_Splits_3Y"] = (long long)serial.size();
  fields["Last_Reverse_Split"] = when(lastof(past));
  fields["Upcoming_Reverse_Split"] = up_text;
  fields["Cash_Runway_Months"] = runway ? J(*runway) : J(NAN);
  fields["Altman_Z"] = z ? J(*z) : J(NAN);
  return {fields, signals};
}

// clean_for_json: NaN / infinity -> null
inline J clean_json(const J &v) {
  if(v.is_object()) { J o = J::object(); for(auto it = v.begin(); it != v.end(); ++it) o[it.key()] = clean_json(it.value()); return o; }
  if(v.is_array()) { J a = J::array(); for(auto &x : v) a.push_back(clean_json(x)); return a; }
  if(v.is_number_float() && !std::isfinite(v.get<double>())) return J();
  return v;
}

struct Skipped {};                                           // an ETF or fund
struct NoProfile : std::runtime_error { using std::runtime_error::runtime_error; };   // DataError

// ---- the run's fundamentals reader: the sources once, then one company at a time
struct Reader {
  std::string py, root;
  double request_delay = 2.0, min_coverage = 0.5;
  int retries = 3; double retry_wait = 2.0;
  bool include_etfs = false, use_split_calendar = true;
  std::function<void(const std::string &, const std::string &, const std::string &)> log;   // (level, logger, message)
  YahooServe yahoo;
  bool started = false, sources = false;
  std::map<std::string, J> elite;                                    // TICKER -> extract_elite
  std::map<std::string, SplitEntry> calendar;

  static std::string env(const char *k) { const char *v = std::getenv(k); return v && *v ? v : ""; }

  void load_sources(Day today) {
    if(sources) return;
    sources = true;
    std::string rec = env("OSA_FAM_SOURCES_RECORD"), rep = env("OSA_FAM_SOURCES_REPLAY");
    J saved;
    if(!rep.empty()) { std::string t; if(read_file((fs::path(rep) / "sources.json").string(), t)) saved = loads(t); }
    J record = J::object();
    // Finviz Elite: overview, valuation, financial, ownership, every exchange
    std::string auth = env("FINVIZ_AUTH_TOKEN");
    if(!auth.empty() || saved.contains("finviz")) {
      try {
        std::map<std::string, EliteRow> merged;
        bool first_table = true;
        J rec_tables = J::object();
        std::set<std::string> merged_cols;
        for(const char *table : {"overview", "valuation", "financial", "ownership"}) {
          std::string tname = table;
          std::vector<std::string> table_cols;                                   // pd.concat's columns: first sight
          std::map<std::string, EliteRow> frame;                                 // this table, every exchange
          std::set<std::string> cols_seen;
          bool first_ex = true;
          for(const char *ex : {"NASDAQ", "NYSE", "AMEX"}) {
            osafetch::RawTable t;
            if(saved.contains("finviz")) {
              const J &x = saved["finviz"][tname][ex];
              for(auto &c : x["cols"]) t.cols.push_back(c.get<std::string>());
              for(auto &r : x["rows"]) { std::vector<std::string> row; for(auto &c : r) row.push_back(c.get<std::string>()); t.rows.push_back(row); }
            } else {
              if(!first_ex) usleep(2000000);                                     // export_table's sleep between exchanges
              t = osafetch::export_table_one(tname, ex, auth, "Over 50K", {}, "", "usa", 0.0, retries, retry_wait, 60);
            }
            first_ex = false;
            if(!rec.empty()) rec_tables[tname][ex] = J{{"cols", t.cols}, {"rows", t.rows}};
            if(std::find(t.cols.begin(), t.cols.end(), "Ticker") == t.cols.end())
              throw osafetch::FetchError(tname + " table missing a Ticker column");
            for(auto &kv : elite_frame(t)) frame[kv.first] = kv.second;
            for(auto &c : t.cols) if(cols_seen.insert(c).second) table_cols.push_back(c);
          }
          // merged.merge(df[['Ticker'] + the columns merged lacks], on='Ticker', how='outer')
          std::vector<std::string> newcols;
          for(auto &c : table_cols) if(first_table || !merged_cols.count(c)) newcols.push_back(c);
          for(auto &kv : frame) {
            EliteRow &m = merged[kv.first];
            for(auto &c : newcols) { auto it = kv.second.find(c); if(it != kv.second.end()) m[c] = it->second; }
          }
          for(auto &c : newcols) merged_cols.insert(c);
          first_table = false;
        }
        for(auto &kv : merged) {
          std::string tk = strip_s(kv.first);
          for(auto &c : tk) c = (char)std::toupper((unsigned char)c);
          if(!tk.empty()) elite[tk] = extract_elite(kv.second);
        }
        if(!rec.empty()) record["finviz"] = rec_tables;
        log("INFO", "osa_fam.elite", "Finviz Elite fundamentals: " + std::to_string(elite.size()) + " companies");
        log("INFO", "osa_fam.pipeline", "Finviz Elite is the primary fundamentals source (" + std::to_string(elite.size()) + " companies); Yahoo fills the gaps");
      } catch(const std::exception &e) {
        elite.clear();
        log("ERROR", "osa_fam.pipeline", std::string("Finviz Elite fundamentals unavailable (") + osafetch::redact(e.what(), {auth}) + "); using Yahoo only");
      }
    } else
      log("WARNING", "osa_fam.pipeline", "Finviz Elite token not set (FINVIZ_AUTH_TOKEN): using the Yahoo company profile only for fundamentals, "
                                          "which is less reliable. Load the token from the secrets database (`. automate/osa_keys.sh finviz`) for the Elite fundamentals source.");
    // the Nasdaq split calendar
    if(use_split_calendar) {
      try {
        J doc;
        if(saved.contains("nasdaq")) doc = saved["nasdaq"];
        else {
          std::string body = osafetch::http_get("https://api.nasdaq.com/api/calendar/splits",
            {"User-Agent: Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125 Safari/537.36",
             "Accept: application/json, text/plain, */*", "Accept-Language: en-US,en;q=0.9", "Origin: https://www.nasdaq.com",
             "Referer: https://www.nasdaq.com/"}, 60, {});
          doc = loads(body);
        }
        if(!rec.empty()) record["nasdaq"] = doc;
        calendar = split_calendar(nasdaq_split_rows(doc), today);
        log("INFO", "osa_fam.toxic", "Nasdaq split calendar: " + std::to_string(calendar.size()) + " reverse splits");
      } catch(const std::exception &e) {
        log("WARNING", "osa_fam.pipeline", std::string("Nasdaq split calendar unavailable (") + e.what() + "); upcoming reverse splits are not checked");
      }
    }
    if(!rec.empty()) { std::error_code ec; fs::create_directories(rec, ec); atomic_write(fs::path(rec) / "sources.json", dumps(record)); }
  }

  // pipeline.company_fundamentals: (row, checks, signals); throws Skipped, NoProfile or YahooServe::YahooError
  J company(const std::string &symbol, Day today, const std::string &generated) {
    J el = elite.count(symbol) ? elite[symbol] : J();
    if(!include_etfs && is_fund(el)) throw Skipped();
    if(!started) {
      started = true;
      if(!yahoo.start(py, retries, retry_wait, request_delay, "OSA_FAM")) throw YahooServe::YahooError("RuntimeError", "the Yahoo reader did not start");
    }
    J info;
    try { info = yahoo.ask(J{{"op", "profile"}, {"symbol", symbol}})["info"]; if(!info.is_object()) info = J::object(); }
    catch(const YahooServe::YahooError &e) {
      if(!truthy_v(el)) throw;
      log("WARNING", "osa_fam." + symbol, std::string("company profile unavailable (") + e.what() + "); using the export fundamentals only");
      info = J::object();
    }
    J funds = merge_fundamentals(extract(info), el);
    if(!include_etfs && is_fund(funds)) throw Skipped();
    if(funds["Price"].is_number() && std::isnan(funds["Price"].get<double>()) && !truthy_v(funds["Company"])) throw NoProfile("no company profile returned");
    auto [score, checks] = fam_score(funds, min_coverage);
    std::optional<SplitEntry> cal;
    if(calendar.count(symbol)) cal = calendar[symbol];
    ToxicInputs in;
    in.splits = [&]() -> std::optional<std::vector<std::pair<std::string, J>>> {
      try {
        J s = yahoo.ask(J{{"op", "splits"}, {"symbol", symbol}})["splits"];
        std::vector<std::pair<std::string, J>> out;
        for(auto &x : s) out.push_back({py_str(x[0]), x[1]});
        return out;
      } catch(const std::exception &) { return std::nullopt; }
    };
    in.statements = [&]() -> std::optional<std::pair<Statement, Statement>> {
      try {
        Statement b = statement_of(yahoo.ask(J{{"op", "balance"}, {"symbol", symbol}})["statement"]);
        Statement i = statement_of(yahoo.ask(J{{"op", "income"}, {"symbol", symbol}})["statement"]);
        return std::make_pair(b, i);
      } catch(const std::exception &) { return std::nullopt; }
    };
    auto [toxic, signals] = assess(funds, info, today, cal, in);
    for(auto it = toxic.begin(); it != toxic.end(); ++it) score[it.key()] = it.value();
    if(toxic["Toxic_Status"] == "Toxic") score["FAM_Rating"] = "Toxic";
    std::string name = symbol;
    for(size_t p; (p = name.find('^')) != std::string::npos;) name.replace(p, 1, "IDX_");
    J row = J::object();
    row["Ticker"] = symbol; row["Report"] = name + "/" + name + ".html"; row["Generated"] = generated;
    for(auto it = score.begin(); it != score.end(); ++it) row[it.key()] = it.value();
    for(auto it = funds.begin(); it != funds.end(); ++it) row[it.key()] = it.value();
    static const std::vector<std::string> LEAD = {"Ticker", "Report", "FAM_Score", "FAM_Rating", "Coverage", "Score_Profitability", "Score_Valuation",
      "Score_Financial_health", "Score_Growth", "Score_Analyst_view", "Toxic_Status", "Toxic_Reasons", "Price", "Generated"};
    J ordered = J::object();
    for(auto &k : LEAD) if(row.contains(k)) ordered[k] = row[k];
    for(auto it = row.begin(); it != row.end(); ++it) if(!ordered.contains(it.key())) ordered[it.key()] = it.value();
    return J{{"row", ordered}, {"checks", checks}, {"signals", signals}};
  }

  // FamModel.prepare's fetch: every ticker's cache entry written; {ticker: {"fund": true} | {"error": "..."}} of the rest
  J fetch(const std::vector<std::string> &tickers, const fs::path &cache_dir, Day today, const std::string &generated) {
    J failed = J::object();
    load_sources(today);
    for(auto &t : tickers) {
      try {
        J got = company(t, today, generated);
        struct timespec ts; clock_gettime(CLOCK_REALTIME, &ts);
        J entry = J::object();
        entry["epoch"] = (double)ts.tv_sec + (double)ts.tv_nsec / 1e9;
        entry["row"] = got["row"]; entry["checks"] = got["checks"]; entry["signals"] = got["signals"];
        entry = clean_json(entry);
        std::string name = t;
        for(size_t p; (p = name.find('^')) != std::string::npos;) name.replace(p, 1, "IDX_");
        try { std::error_code ec; fs::create_directories(cache_dir, ec); atomic_write(cache_dir / (name + ".json"), dumps(entry)); }
        catch(const std::exception &e) { log("WARNING", "osa_fam.longhold", t + ": fundamentals cache not written (" + e.what() + ")"); failed[t] = J{{"error", std::string("OSError: ") + e.what()}}; }
      } catch(const Skipped &) {
        failed[t] = J{{"fund", true}};
      } catch(const NoProfile &e) {
        failed[t] = J{{"error", std::string("DataError: ") + e.what()}};
        log("WARNING", "osa_fam.longhold", t + ": no company fundamentals (" + e.what() + ")");
      } catch(const YahooServe::YahooError &e) {
        failed[t] = J{{"error", e.type + ": " + e.what()}};
        log("WARNING", "osa_fam.longhold", t + ": no company fundamentals (" + e.what() + ")");
      } catch(const std::exception &e) {
        failed[t] = J{{"error", std::string("Exception: ") + e.what()}};
        log("WARNING", "osa_fam.longhold", t + ": no company fundamentals (" + e.what() + ")");
      }
    }
    return failed;
  }
  void stop() { if(started) yahoo.stop(); }
  ~Reader() { stop(); }
};

}  // namespace famfund
}  // namespace hold

#endif
