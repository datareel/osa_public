// SPDX-License-Identifier: GPL-3.0-or-later
// fam_fund.cpp: the FAM company fundamentals cache (fam_fund.h). The scoring core is the old OSA's
// cpp/osa_hold/fam_fund.h line for line (its quirks kept: they are in the cache entries readers already hold).
//
// NOTICE: Rules based estimate from public market data. It is not financial advice.
#include "fam_fund.h"
#include "fam_calc.h"

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <ctime>
#include <filesystem>
#include <regex>
#include <set>

#include "calendar.h"
#include "feeds_registry.h"
#include "json_io.h"
#include "market_quotes.h"
#include "market_yahoo.h"
#include "sources/sources.h"

namespace osa::market {
std::vector<std::vector<std::string>> csv_rows(const std::string &text);   // market_feed.cpp
}

namespace osa::market::famfund {

namespace fs = std::filesystem;

namespace {
const J &jget(const J &o, const char *k) {
  static const J none;
  if(!o.is_object()) return none;
  auto it = o.find(k);
  return it == o.end() ? none : *it;
}
std::string fixed(double v, int dec) {
  char b[512];
  std::snprintf(b, sizeof b, "%.*f", dec, v);
  return b;
}
std::string commas(const std::string &f) {
  size_t start = f[0] == '-' || f[0] == '+' ? 1 : 0, dot = f.find('.');
  if(dot == std::string::npos) dot = f.size();
  std::string ip = f.substr(start, dot - start), o;
  int k = 0;
  for(int i = static_cast<int>(ip.size()) - 1; i >= 0; i--) {
    o.insert(o.begin(), ip[static_cast<size_t>(i)]);
    if(++k % 3 == 0 && i > 0) o.insert(o.begin(), ',');
  }
  return f.substr(0, start) + o + f.substr(dot);
}
std::string pctf(double v, int dec) {
  char b[512];
  std::snprintf(b, sizeof b, "%.*f%%", dec, v * 100.0);
  return b;
}
std::string gfmt(double v, int prec = 6) {
  char b[64];
  std::snprintf(b, sizeof b, "%.*g", prec, v);
  return b;
}
// Python round(x, d): the correctly rounded decimal, as printf gives it
double py_round2(double x, int d) {
  if(!std::isfinite(x)) return x;
  char b[512];
  std::snprintf(b, sizeof b, "%.*f", d, x);
  double r = std::strtod(b, nullptr);
  if(r == 0 && std::signbit(x)) r = -0.0;
  return r;
}
std::string f2(double v) { return fixed(v, 2); }
std::string f1(double v) { return fixed(v, 1); }
std::string p1(double v) { return pctf(v, 1); }
std::string c0(double v) { return commas(fixed(v, 0)); }
std::string strip_s(const std::string &s) {
  size_t a = s.find_first_not_of(" \t\r\n\f\v"), b = s.find_last_not_of(" \t\r\n\f\v");
  return a == std::string::npos ? "" : s.substr(a, b - a + 1);
}
std::string upper(std::string s) {
  for(auto &c : s) c = static_cast<char>(std::toupper(static_cast<unsigned char>(c)));
  return s;
}
std::string lower(std::string s) {
  for(auto &c : s) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
  return s;
}
double nan() { return std::nan(""); }
// pd.to_numeric(errors='coerce') of a CSV field
double to_numeric(const std::string &t) {
  std::string s = strip_s(t);
  if(s.empty()) return nan();
  char *end = nullptr;
  double v = std::strtod(s.c_str(), &end);
  return (end == s.c_str() || *end) ? nan() : v;
}
const std::map<std::string, double> &unit_scale() {
  static const std::map<std::string, double> m = {{"Market Cap", 1e6}, {"Shares Outstanding", 1e6}, {"Shares Float", 1e6}, {"Average Volume", 1e3}};
  return m;
}
// days from 1970-01-01 of a civil date
long long days_from_civil(int y, int m, int d) {
  y -= m <= 2;
  long long era = (y >= 0 ? y : y - 399) / 400;
  unsigned yoe = static_cast<unsigned>(y - era * 400);
  unsigned doy = (153 * (m + (m > 2 ? -3 : 9)) + 2) / 5 + static_cast<unsigned>(d) - 1;
  unsigned doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
  return era * 146097 + static_cast<long long>(doe) - 719468;
}
std::string jstr(const J &o, const char *k) { return o.is_object() && o.contains(k) && o[k].is_string() ? o[k].get<std::string>() : ""; }
double jnum(const J &o, const char *k) {
  if(!o.is_object() || !o.contains(k)) return nan();
  const J &v = o[k];
  if(v.is_number()) return v.get<double>();
  if(v.is_string()) {
    char *e = nullptr;
    std::string s = v.get<std::string>();
    double x = std::strtod(s.c_str(), &e);
    return e != s.c_str() && !*e ? x : nan();
  }
  return nan();
}
}  // namespace

// ---- fundamentals.py
std::optional<double> number(const J &v) {
  if(v.is_null() || v.is_boolean()) return std::nullopt;
  double x;
  if(v.is_number()) x = v.get<double>();
  else if(v.is_string()) {
    std::string s = strip_s(v.get<std::string>());
    if(s.empty()) return std::nullopt;
    std::string l = lower(s);
    if(l.find('x') != std::string::npos && l.find("inf") == std::string::npos) return std::nullopt;   // no hex in Python
    s.erase(std::remove(s.begin(), s.end(), '_'), s.end());
    char *end = nullptr;
    x = std::strtod(s.c_str(), &end);
    if(end == s.c_str() || *end) return std::nullopt;
  } else return std::nullopt;
  if(!std::isfinite(x)) return std::nullopt;
  return x;
}

bool truthy_v(const J &v) {
  if(v.is_null()) return false;
  if(v.is_boolean()) return v.get<bool>();
  if(v.is_number()) return v.get<double>() != 0 || std::isnan(v.get<double>());
  if(v.is_string()) return !v.get<std::string>().empty();
  return !v.empty();
}

std::string pystr(const J &v) {
  if(v.is_null()) return "None";
  if(v.is_boolean()) return v.get<bool>() ? "True" : "False";
  if(v.is_number_integer()) return std::to_string(v.get<long long>());
  if(v.is_number_unsigned()) return std::to_string(v.get<unsigned long long>());
  if(v.is_number_float()) return py_repr(v.get<double>());
  if(v.is_string()) return v.get<std::string>();
  return py_dumps(v);
}

J extract(const J &info_in) {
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
      {"Beta", {"beta"}}, {"Employees", {"fullTimeEmployees"}}, {"Float_Shares", {"floatShares"}},
      {"Shares_Short", {"sharesShort"}}, {"Short_Percent_Of_Float", {"shortPercentOfFloat"}}, {"Short_Ratio", {"shortRatio"}},
      {"Avg_Volume", {"averageVolume"}}, {"Avg_Volume_10D", {"averageVolume10days"}}, {"Insider_Own", {"heldPercentInsiders"}},
      {"Institution_Own", {"heldPercentInstitutions"}}};
  static const std::vector<std::pair<std::string, std::vector<std::string>>> TEXTS = {
      {"Company", {"longName", "shortName"}}, {"Exchange", {"exchange"}}, {"Sector", {"sector"}}, {"Industry", {"industry"}},
      {"City", {"city"}}, {"State", {"state"}}, {"Country", {"country"}}, {"Website", {"website"}}, {"Quote_Type", {"quoteType"}},
      {"Recommendation", {"recommendationKey"}}, {"Currency", {"financialCurrency", "currency"}}};
  J info = info_in.is_object() ? info_in : J::object();
  std::map<std::string, std::optional<double>> nums;
  J out = J::object();
  for(auto &n : NUMBERS) {
    std::optional<double> v;
    for(auto &k : n.second) {
      auto x = number(jget(info, k.c_str()));
      if(x) {
        v = x;
        break;
      }
    }
    nums[n.first] = v;
    out[n.first] = nullptr;
  }
  for(auto &t : TEXTS) {
    std::string v;
    for(auto &k : t.second)
      if(info.contains(k) && truthy_v(info[k])) {
        v = pystr(info[k]);
        break;
      }
    out[t.first] = v;
  }
  auto raw = number(jget(info, "debtToEquity"));
  std::optional<double> de = raw ? std::optional<double>(*raw / 100) : std::nullopt;
  if(!nums["Short_Percent_Of_Float"] && nums["Shares_Short"] && *nums["Shares_Short"] != 0 && nums["Float_Shares"] && *nums["Float_Shares"] != 0)
    nums["Short_Percent_Of_Float"] = *nums["Shares_Short"] / *nums["Float_Shares"];
  auto price = nums["Price"], target = nums["Target_Mean"];
  std::optional<double> up = (price && *price != 0 && target && *target != 0) ? std::optional<double>(*target / *price - 1) : std::nullopt;
  for(auto &n : NUMBERS) out[n.first] = nums[n.first] ? J(*nums[n.first]) : J(nan());
  out["Debt_To_Equity"] = de ? J(*de) : J(nan());
  out["Target_Upside"] = up ? J(*up) : J(nan());
  return out;
}

bool is_fund(const J &f) {
  if(!f.is_object() || f.empty()) return false;
  J q = truthy_v(jget(f, "Quote_Type")) ? f["Quote_Type"] : jget(f, "quoteType");
  std::string qt = truthy_v(q) ? upper(strip_s(pystr(q))) : "", ind = truthy_v(jget(f, "Industry")) ? lower(strip_s(pystr(f["Industry"]))) : "";
  return qt == "ETF" || qt == "MUTUALFUND" || qt == "CLOSEDENDFUND" || ind == "exchange traded fund";
}

// ---- elite.py
std::map<std::string, EliteRow> elite_frame(const RawTable &t) {
  std::map<std::string, EliteRow> out;
  std::vector<bool> numeric(t.cols.size(), true);
  for(size_t i = 0; i < t.cols.size(); i++)
    for(auto &r : t.rows) {
      std::string c = i < r.size() ? r[i] : "";
      if(!c.empty() && std::isnan(pandas_xstrtod(c))) {
        numeric[i] = false;
        break;
      }
    }
  int ti = -1;
  for(size_t i = 0; i < t.cols.size(); i++)
    if(t.cols[i] == "Ticker") ti = static_cast<int>(i);
  if(ti < 0) return out;
  for(auto &r : t.rows) {
    EliteRow row;
    for(size_t i = 0; i < t.cols.size(); i++) {
      std::string c = i < r.size() ? r[i] : "";
      Cell cell;
      cell.x = nan();
      auto sc = unit_scale().find(t.cols[i]);
      if(sc != unit_scale().end()) cell.x = (numeric[i] ? (c.empty() ? nan() : pandas_xstrtod(c)) : to_numeric(c)) * sc->second;
      else if(numeric[i]) cell.x = c.empty() ? nan() : pandas_xstrtod(c);
      else if(c.empty()) cell.x = nan();
      else {
        cell.text = true;
        cell.s = c;
      }
      row[t.cols[i]] = cell;
    }
    std::string tk = static_cast<size_t>(ti) < r.size() ? r[static_cast<size_t>(ti)] : "";
    if(!tk.empty()) out[tk] = row;
  }
  return out;
}

namespace {
double cell_number(const EliteRow &r, const std::string &col) {
  auto it = r.find(col);
  if(it == r.end()) return nan();
  return it->second.text ? parse_number(it->second.s) : it->second.x;
}
std::string cell_text(const EliteRow &r, const std::string &col) {
  auto it = r.find(col);
  if(it == r.end()) return "";
  if(it->second.text) return strip_s(it->second.s);
  if(std::isnan(it->second.x)) return "";
  return strip_s(py_repr(it->second.x));
}
}  // namespace

J extract_elite(const EliteRow &row) {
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

std::map<std::string, J> elite_fundamentals(const std::vector<std::vector<RawTable>> &tables) {
  std::map<std::string, EliteRow> merged;
  std::set<std::string> merged_cols;
  bool first_table = true;
  for(auto &per_ex : tables) {
    std::vector<std::string> table_cols;   // pd.concat's columns: first sight
    std::map<std::string, EliteRow> frame;
    std::set<std::string> seen;
    for(auto &t : per_ex) {
      for(auto &kv : elite_frame(t)) frame[kv.first] = kv.second;
      for(auto &c : t.cols)
        if(seen.insert(c).second) table_cols.push_back(c);
    }
    // merged.merge(df[['Ticker'] + the columns merged lacks], on='Ticker', how='outer')
    std::vector<std::string> newcols;
    for(auto &c : table_cols)
      if(first_table || !merged_cols.count(c)) newcols.push_back(c);
    for(auto &kv : frame) {
      EliteRow &m = merged[kv.first];
      for(auto &c : newcols) {
        auto it = kv.second.find(c);
        if(it != kv.second.end()) m[c] = it->second;
      }
    }
    for(auto &c : newcols) merged_cols.insert(c);
    first_table = false;
  }
  std::map<std::string, J> out;
  for(auto &kv : merged) {
    std::string tk = upper(strip_s(kv.first));
    if(!tk.empty()) out[tk] = extract_elite(kv.second);
  }
  return out;
}

J merge_fundamentals(const J &base, const J &elite) {
  if(!elite.is_object() || elite.empty()) return base;
  J out = base;
  for(auto it = elite.begin(); it != elite.end(); ++it) {
    const J &v = it.value();
    if(v.is_string()) {
      if(!v.get<std::string>().empty()) out[it.key()] = v;
    } else if(!v.is_null() && !(v.is_number_float() && std::isnan(v.get<double>()))) out[it.key()] = v;
  }
  auto good = [](const J &v) { return !v.is_null() && !(v.is_number_float() && std::isnan(v.get<double>())) && truthy_v(v); };
  J price = jget(out, "Price"), target = jget(out, "Target_Mean");
  out["Target_Upside"] = good(price) && good(target) ? J(target.get<double>() / price.get<double>() - 1) : J(nan());
  return out;
}

// ---- toxic.py
std::optional<double> split_ratio(const J &text_v) {
  static const std::regex re(R"(^\s*(\d+(?:\.\d+)?)\s*(?::|-?\s*for\s*-?|/)\s*(\d+(?:\.\d+)?)\s*$)", std::regex::icase);
  std::string text = truthy_v(text_v) ? pystr(text_v) : "";
  std::smatch m;
  if(!std::regex_match(text, m, re)) return std::nullopt;
  double nw = std::stod(m[1]), old = std::stod(m[2]);
  if(nw > 0 && old > 0) return nw / old;
  return std::nullopt;
}
namespace {
std::string gnum(double v) { return gfmt(v, 6); }
std::string ratio_text(double r) { return r < 1 ? "1-for-" + gnum(1 / r) : gnum(r) + "-for-1"; }
}  // namespace

Day day_of_ymd(int y, int m, int d) { return days_from_civil(y, m, d); }
std::string iso_day(Day d) {
  time_t t = static_cast<time_t>(d) * 86400;
  struct tm tm {};
  gmtime_r(&t, &tm);
  char b[16];
  strftime(b, sizeof b, "%Y-%m-%d", &tm);
  return b;
}

std::optional<Day> to_day(const J &v) {
  if(v.is_null()) return std::nullopt;
  auto n = number(v);
  if(n && *n > 0) return static_cast<Day>(std::floor(*n / 86400.0));
  if(v.is_boolean() || v.is_number()) return std::nullopt;
  std::string s = strip_s(pystr(v));
  int a, b, c;
  static const std::regex us(R"(\d{1,2}/\d{1,2}/\d{4})"), isod(R"(\d{4}-\d{1,2}-\d{1,2})");
  if(std::regex_match(s, us) && std::sscanf(s.c_str(), "%d/%d/%d", &a, &b, &c) == 3) {
    if(a >= 1 && a <= 12 && b >= 1 && b <= 31) return day_of_ymd(c, a, b);
    return std::nullopt;
  }
  if(std::regex_match(s, isod) && std::sscanf(s.c_str(), "%d-%d-%d", &a, &b, &c) == 3) {
    if(b >= 1 && b <= 12 && c >= 1 && c <= 31) return day_of_ymd(a, b, c);
  }
  return std::nullopt;
}

std::map<std::string, SplitEntry> split_calendar(const J &rows, Day today) {
  std::map<std::string, SplitEntry> out;
  if(!rows.is_array()) return out;
  for(auto &row : rows) {
    if(!row.is_object()) continue;
    std::string symbol = truthy_v(jget(row, "symbol")) ? upper(strip_s(pystr(row["symbol"]))) : "";
    auto ratio = split_ratio(jget(row, "ratio"));
    J dv_ = truthy_v(jget(row, "executionDate")) ? row["executionDate"] : jget(row, "payableDate");
    auto d = to_day(dv_);
    if(symbol.empty() || !ratio || *ratio >= 1 || !d || today - *d > 365) continue;
    auto it = out.find(symbol);
    if(it == out.end() || *d > it->second.date) out[symbol] = {*d, *ratio};
  }
  return out;
}
J nasdaq_split_rows(const J &doc) {
  J table = doc.is_object() && truthy_v(jget(doc, "data")) ? doc["data"] : J::object();
  if(!table.is_object()) return J::array();
  if(truthy_v(jget(table, "rows"))) return table["rows"];
  J cal = truthy_v(jget(table, "calendar")) ? table["calendar"] : J::object();
  return cal.is_object() && truthy_v(jget(cal, "rows")) ? cal["rows"] : J::array();
}

Statement statement_of(const J &j) {
  Statement s;
  if(!j.is_object()) return s;
  for(auto &x : jget(j, "index")) s.index.push_back(pystr(x));
  for(auto &r : jget(j, "rows")) {
    std::vector<J> row;
    for(auto &v : r) row.push_back(v);
    s.rows.push_back(row);
  }
  return s;
}
namespace {
struct Unreadable {};
std::optional<double> latest(const Statement &st, std::initializer_list<const char *> labels) {
  if(st.empty()) return std::nullopt;
  for(const char *label : labels) {
    int n = 0, at = -1;
    for(size_t i = 0; i < st.index.size(); i++)
      if(st.index[i] == label) {
        n++;
        at = static_cast<int>(i);
      }
    if(!n) continue;
    if(n > 1) throw Unreadable();
    if(static_cast<size_t>(at) >= st.rows.size()) continue;
    for(auto &v : st.rows[static_cast<size_t>(at)]) {
      auto x = number(v.is_string() ? J() : v);
      if(x) return x;
    }
  }
  return std::nullopt;
}
}  // namespace
std::optional<double> altman_z(const Statement &balance, const Statement &income) {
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
  } catch(const Unreadable &) {
    return std::nullopt;
  }
  if(!assets || *assets == 0 || !liabilities || *liabilities == 0 || !equity || !retained || !working || !ebit) return std::nullopt;
  double z = 6.56 * *working / *assets + 3.26 * *retained / *assets + 6.72 * *ebit / *assets + 1.05 * *equity / *liabilities;
  return py_round2(z, 2);
}

// ---- scoring.py
J check_rows(const J &f) {
  J out = J::array();
  struct Step {
    std::function<bool(double)> test;
    int points;
    const char *words;
  };
  auto add = [&](const char *cat, const char *name, std::optional<double> value, int maximum, std::function<std::string(double)> fmt,
                 std::vector<Step> steps, const char *else_words) {
    const double x = value.value_or(nan());   // (value_or: GCC's maybe-uninitialized false positive on *value)
    if(std::isnan(x)) {
      J r = J::object();
      r["Category"] = cat;
      r["Check"] = name;
      r["Value"] = "";
      r["Points"] = nullptr;
      r["Max"] = maximum;
      r["Verdict"] = "no data";
      out.push_back(r);
      return;
    }
    int points = 0;
    std::string words;
    for(auto &st : steps)
      if(st.test(x)) {
        points = st.points;
        words = st.words;
        break;
      }
    J r = J::object();
    r["Category"] = cat;
    r["Check"] = name;
    r["Value"] = fmt(x);
    r["Points"] = points;
    r["Max"] = maximum;
    r["Verdict"] = words.empty() ? std::string(else_words) : words;
    out.push_back(r);
  };
  auto get = [&](const char *k) -> std::optional<double> {
    const J &v = jget(f, k);
    if(v.is_null() || (v.is_number_float() && std::isnan(v.get<double>()))) return std::nullopt;
    if(v.is_number() && !v.is_boolean()) return v.get<double>();
    return std::nullopt;
  };
  auto eps = get("Trailing_EPS"), fwd = get("Forward_EPS");
  add("Profitability", "EPS (ttm)", eps, 5, f2, {{[](double v) { return v > 0; }, 5, "profitable"}}, "losing money");
  double F = fwd.value_or(nan()), E = eps.value_or(nan());
  std::optional<double> growth(F - E);   // NaN (no data) unless both are there
  add("Profitability", "Forward EPS vs trailing", growth, 5, [F, E](double) { return f2(F) + " vs " + f2(E); },
      {{[F](double v) { return v > 0 && F > 0; }, 5, "earnings expected to grow"}, {[F](double) { return F > 0; }, 2, "profitable, not growing"}},
      "losses expected");
  add("Profitability", "Return on equity", get("ROE"), 8, p1,
      {{[](double v) { return v >= .15; }, 8, "excellent (15%+)"}, {[](double v) { return v >= .08; }, 5, "good (8%+)"},
       {[](double v) { return v > 0; }, 2, "low"}},
      "negative");
  add("Profitability", "Net profit margin", get("Profit_Margin"), 7, p1,
      {{[](double v) { return v >= .15; }, 7, "high (15%+)"}, {[](double v) { return v >= .05; }, 4, "healthy (5%+)"},
       {[](double v) { return v > 0; }, 2, "thin"}},
      "negative");
  add("Valuation", "Forward P/E", get("Forward_PE"), 8, f2,
      {{[](double v) { return 0 < v && v <= 15; }, 8, "cheap (15 or less)"}, {[](double v) { return 0 < v && v <= 25; }, 5, "fair (25 or less)"},
       {[](double v) { return 0 < v && v <= 40; }, 2, "expensive (40 or less)"}},
      "very expensive or no earnings");
  add("Valuation", "PEG ratio", get("PEG"), 7, f2,
      {{[](double v) { return 0 < v && v <= 1; }, 7, "growth at a fair price (1 or less)"}, {[](double v) { return 0 < v && v <= 2; }, 4, "fair (2 or less)"},
       {[](double v) { return 0 < v && v <= 3; }, 1, "rich"}},
      "expensive for its growth");
  add("Valuation", "Price / book", get("Price_To_Book"), 5, f2,
      {{[](double v) { return 0 < v && v <= 3; }, 5, "reasonable (3 or less)"}, {[](double v) { return 0 < v && v <= 6; }, 2, "high"}},
      "very high or negative book value");
  add("Valuation", "EV / EBITDA", get("EV_To_EBITDA"), 5, f2,
      {{[](double v) { return 0 < v && v <= 10; }, 5, "cheap (10 or less)"}, {[](double v) { return 0 < v && v <= 20; }, 2, "fair (20 or less)"}},
      "expensive or negative EBITDA");
  add("Financial health", "Debt / equity", get("Debt_To_Equity"), 10, f2,
      {{[](double v) { return 0 <= v && v < .5; }, 10, "low debt"}, {[](double v) { return 0 <= v && v < 1; }, 7, "moderate debt"},
       {[](double v) { return 0 <= v && v < 2; }, 3, "high debt"}},
      "very high debt or negative equity");
  add("Financial health", "Current ratio", get("Current_Ratio"), 7, f2,
      {{[](double v) { return v >= 1.5; }, 7, "strong (1.5+)"}, {[](double v) { return v >= 1; }, 4, "adequate (1+)"}},
      "short term bills exceed short term assets");
  add("Financial health", "Free cash flow", get("Free_Cash_Flow"), 8, c0, {{[](double v) { return v > 0; }, 8, "positive"}}, "burning cash");
  add("Growth", "Revenue growth", get("Revenue_Growth"), 8, p1,
      {{[](double v) { return v >= .15; }, 8, "fast (15%+)"}, {[](double v) { return v >= .05; }, 5, "steady (5%+)"},
       {[](double v) { return v > 0; }, 2, "slow"}},
      "shrinking");
  add("Growth", "Earnings growth", get("Earnings_Growth"), 7, p1,
      {{[](double v) { return v >= .15; }, 7, "fast (15%+)"}, {[](double v) { return v > 0; }, 3, "growing"}}, "shrinking");
  add("Analyst view", "Upside to mean target", get("Target_Upside"), 6, p1,
      {{[](double v) { return v >= .20; }, 6, "large (20%+)"}, {[](double v) { return v >= .05; }, 3, "some (5%+)"},
       {[](double v) { return v > 0; }, 1, "small"}},
      "price is above the target");
  add("Analyst view", "Recommendation (1 buy - 5 sell)", get("Recommendation_Mean"), 4, f1,
      {{[](double v) { return v <= 2; }, 4, "buy"}, {[](double v) { return v <= 3; }, 2, "hold"}}, "sell");
  return out;
}

namespace {
std::string rating(double score, double coverage, double min_coverage) {
  if(coverage < min_coverage) return "Limited data";
  return score >= 70 ? "Strong" : score >= 50 ? "Fair" : score >= 30 ? "Weak" : "Poor";
}
}  // namespace

std::pair<J, J> fam_score(const J &f, double min_coverage) {
  J rows = check_rows(f);
  long long available = 0, earned = 0, total = 0;
  for(auto &r : rows) {
    total += r["Max"].get<long long>();
    if(!r["Points"].is_null()) {
      available += r["Max"].get<long long>();
      earned += r["Points"].get<long long>();
    }
  }
  double score = available ? py_round2(static_cast<double>(100 * earned) / static_cast<double>(available), 1) : nan();
  double coverage = static_cast<double>(available) / static_cast<double>(total);
  J out = J::object();
  out["FAM_Score"] = J(score);
  out["FAM_Rating"] = available ? rating(score, coverage, min_coverage) : "Limited data";
  out["FAM_Points"] = earned;
  out["FAM_Points_Available"] = available;
  out["Coverage"] = J(py_round2(coverage, 2));
  for(const char *cat : {"Profitability", "Valuation", "Financial health", "Growth", "Analyst view"}) {
    long long cmax = 0, pts = 0;
    for(auto &r : rows)
      if(!r["Points"].is_null() && r["Category"] == cat) {
        cmax += r["Max"].get<long long>();
        pts += r["Points"].get<long long>();
      }
    std::string key = std::string("Score_") + cat;
    std::replace(key.begin(), key.end(), ' ', '_');
    out[key] = cmax ? J(py_round2(static_cast<double>(100 * pts) / static_cast<double>(cmax), 0)) : J(nan());
  }
  return {out, rows};
}

namespace {
std::optional<double> num_of(const J &f, const char *k) { return number(jget(f, k)); }
}  // namespace

std::pair<J, J> assess(const J &f, const J &info_in, Day today, const std::optional<SplitEntry> &cal, const ToxicInputs &in) {
  J info = info_in.is_object() ? info_in : J::object();
  auto price = num_of(f, "Price");
  std::string exchange;
  {
    J e = truthy_v(jget(f, "Exchange")) ? f["Exchange"] : jget(info, "exchange");
    exchange = truthy_v(e) ? upper(pystr(e)) : "";
  }
  std::optional<double> runway;
  {
    auto cash = num_of(f, "Total_Cash"), flow = num_of(f, "Operating_Cash_Flow");
    if(!flow) flow = num_of(f, "Free_Cash_Flow");
    if(flow && *flow < 0 && cash) runway = py_round2(std::max(*cash, 0.0) / (-*flow / 12), 1);
  }
  std::optional<bool> neg_equity;
  for(const char *k : {"Book_Value", "Price_To_Book", "Debt_To_Equity"}) {
    auto v = num_of(f, k);
    if(v) {
      neg_equity = *v < 0;
      break;
    }
  }
  auto ebitda = num_of(f, "EBITDA"), fcf = num_of(f, "Free_Cash_Flow"), debt = num_of(f, "Total_Debt"), cap = num_of(f, "Market_Cap"),
       current = num_of(f, "Current_Ratio");
  struct W {
    std::string name;
    bool hit;
    std::string value;
  };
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
  if(in.statements && first_look) {
    auto st = in.statements();
    if(st) z = altman_z(st->first, st->second);
  }

  std::vector<std::pair<Day, double>> found;
  if(history)
    for(auto &h : *history) {
      auto r = number(h.second);
      auto d = to_day(J(h.first));
      if(r && 0 < *r && *r < 1 && d) found.push_back({*d, *r});
    }
  {
    auto r = split_ratio(jget(info, "lastSplitFactor"));
    auto d = to_day(jget(info, "lastSplitDate"));
    if(r && *r < 1 && d) found.push_back({*d, *r});
  }
  if(cal) found.push_back({cal->date, cal->ratio});
  std::sort(found.begin(), found.end());
  std::vector<std::pair<Day, double>> splits;
  for(auto &x : found)
    if(splits.empty() || x.first - splits.back().first > 5) splits.push_back(x);
  std::vector<std::pair<Day, double>> past, recent, serial;
  for(auto &x : splits)
    if(x.first <= today) past.push_back(x);
  for(auto &x : past) {
    if(today - x.first <= 365) recent.push_back(x);
    if(today - x.first <= 3 * 365) serial.push_back(x);
  }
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
    J s = J::object();
    s["Group"] = group;
    s["Signal"] = name;
    s["Value"] = value;
    s["Hit"] = known ? J(hit) : J();
    signals.push_back(s);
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
  for(auto &sg : signals)
    if(sg["Hit"].is_boolean() && sg["Hit"].get<bool>()) hits[sg["Group"].get<std::string>()]++;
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
    for(auto &sg : signals)
      if(sg["Hit"].is_boolean() && sg["Hit"].get<bool>() && sg["Group"] == "Warning sign")
        warns += (warns.empty() ? "" : ", ") + sg["Signal"].get<std::string>();
    reasons = reasons.empty() ? "warning signs: " + warns : reasons + "; warning signs: " + warns;
  }
  J fields = J::object();
  fields["Toxic_Status"] = status;
  fields["Toxic_Reasons"] = status.empty() ? "" : reasons;
  fields["Reverse_Splits_3Y"] = static_cast<long long>(serial.size());
  fields["Last_Reverse_Split"] = when(lastof(past));
  fields["Upcoming_Reverse_Split"] = up_text;
  fields["Cash_Runway_Months"] = runway ? J(*runway) : J(nan());
  fields["Altman_Z"] = z ? J(*z) : J(nan());
  return {fields, signals};
}

J clean_json(const J &v) {
  if(v.is_object()) {
    J o = J::object();
    for(auto it = v.begin(); it != v.end(); ++it) o[it.key()] = clean_json(it.value());
    return o;
  }
  if(v.is_array()) {
    J a = J::array();
    for(auto &x : v) a.push_back(clean_json(x));
    return a;
  }
  if(v.is_number_float() && !std::isfinite(v.get<double>())) return J();
  return v;
}

std::string cache_name(const std::string &ticker) {
  std::string name = ticker;
  for(size_t p; (p = name.find('^')) != std::string::npos;) name.replace(p, 1, "IDX_");
  return name;
}

J company(const std::string &symbol, const J &el, const J &info_in, Day today, const std::string &generated,
          const std::optional<SplitEntry> &cal, const ToxicInputs &in, const CompanyOptions &o) {
  if(!o.include_etfs && is_fund(el)) throw Skipped();
  J info = info_in;
  if(!info.is_object()) {
    if(!truthy_v(el)) throw NoProfile("no company profile returned");
    info = J::object();
  }
  J funds = merge_fundamentals(extract(info), el);
  if(!o.include_etfs && is_fund(funds)) throw Skipped();
  if(funds["Price"].is_number() && std::isnan(funds["Price"].get<double>()) && !truthy_v(funds["Company"])) throw NoProfile("no company profile returned");
  auto sc = fam_score(funds, o.min_coverage);
  J score = sc.first, checks = sc.second;
  auto tx = assess(funds, info, today, cal, in);
  J toxic = tx.first, signals = tx.second;
  for(auto it = toxic.begin(); it != toxic.end(); ++it) score[it.key()] = it.value();
  if(toxic["Toxic_Status"] == "Toxic") score["FAM_Rating"] = "Toxic";
  std::string name = cache_name(symbol);
  J row = J::object();
  row["Ticker"] = symbol;
  row["Report"] = name + "/" + name + ".html";
  row["Generated"] = generated;
  for(auto it = score.begin(); it != score.end(); ++it) row[it.key()] = it.value();
  for(auto it = funds.begin(); it != funds.end(); ++it) row[it.key()] = it.value();
  static const std::vector<std::string> LEAD = {"Ticker", "Report", "FAM_Score", "FAM_Rating", "Coverage", "Score_Profitability",
                                                "Score_Valuation", "Score_Financial_health", "Score_Growth", "Score_Analyst_view",
                                                "Toxic_Status", "Toxic_Reasons", "Price", "Generated"};
  J ordered = J::object();
  for(auto &k : LEAD)
    if(row.contains(k)) ordered[k] = row[k];
  for(auto it = row.begin(); it != row.end(); ++it)
    if(!ordered.contains(it.key())) ordered[it.key()] = it.value();
  J out = J::object();
  out["row"] = ordered;
  out["checks"] = checks;
  out["signals"] = signals;
  return out;
}

std::string entry_text(double epoch, const J &got) {
  J entry = J::object();
  entry["epoch"] = epoch;
  entry["row"] = got["row"];
  entry["checks"] = got["checks"];
  entry["signals"] = got["signals"];
  if(got.contains("osa_calc")) entry["osa_calc"] = got["osa_calc"];   // A219 (fam_calc.h): the OSA-calculated values
  return py_dumps(clean_json(entry));
}

// ---- osa_ticker_reader's reads
namespace {
double fz(const std::map<std::string, std::string> &r, const char *c, double scale = 1) {
  auto it = r.find(c);
  if(it == r.end()) return nan();
  double v = parse_number(it->second);
  return std::isfinite(v) ? v * scale : nan();
}
std::string fzs(const std::map<std::string, std::string> &r, const char *c) {
  auto it = r.find(c);
  return it == r.end() ? "" : strip_s(it->second);
}
double money(const std::string &s) {
  std::string t;
  for(char c : s)
    if(c != ',') t += c;
  try {
    return std::stod(t);
  } catch(...) {
    return nan();
  }
}
}  // namespace

J finviz_profile_info(const std::map<std::string, std::string> &r, const std::string &symbol) {
  J i = J::object();
  auto put = [&](const char *k, double v) {
    if(std::isfinite(v)) i[k] = v;
  };
  auto puti = [&](const char *k, double v) {
    if(std::isfinite(v)) i[k] = static_cast<long long>(std::llround(v));
  };
  auto puts = [&](const char *k, const std::string &v) {
    if(!v.empty()) i[k] = v;
  };
  double price = fz(r, "Price"), shares = fz(r, "Shares Outstanding", 1e6), cap = fz(r, "Market Cap", 1e6), ev = fz(r, "Enterprise Value", 1e6);
  std::string company = fzs(r, "Company");
  puts("longName", company);
  puts("shortName", company);
  puts("symbol", symbol);
  puts("sector", fzs(r, "Sector"));
  puts("industry", fzs(r, "Industry"));
  std::string country = fzs(r, "Country");
  puts("country", country == "USA" ? "United States" : country);
  std::string ex = fzs(r, "Exchange");
  static const std::map<std::string, std::string> exm = {{"NASD", "NMS"}, {"NYSE", "NYQ"}, {"AMEX", "ASE"}, {"ARCA", "PCX"}, {"CBOE", "BTS"}};
  puts("exchange", exm.count(ex) ? exm.at(ex) : ex);
  std::string st = fzs(r, "Security Type"), ind = fzs(r, "Industry");
  puts("quoteType", st == "ETF" || ind == "Exchange Traded Fund" ? "ETF" : st == "Stock" ? "EQUITY" : st);
  puts("currency", "USD");
  put("currentPrice", price);
  put("regularMarketPrice", price);
  put("previousClose", fz(r, "Prev Close"));
  put("trailingEps", fz(r, "EPS (ttm)"));
  double fpe = fz(r, "Forward P/E");
  put("forwardPE", fpe);
  if(std::isfinite(price) && std::isfinite(fpe) && fpe != 0) put("forwardEps", price / fpe);
  put("trailingPE", fz(r, "P/E"));
  put("trailingPegRatio", fz(r, "PEG"));
  put("priceToBook", fz(r, "P/B"));
  double book = fz(r, "Book/sh");
  put("bookValue", book);
  put("priceToSalesTrailing12Months", fz(r, "P/S"));
  double eve = fz(r, "EV/EBITDA");
  put("enterpriseToEbitda", eve);
  put("enterpriseToRevenue", fz(r, "EV/Sales"));
  put("returnOnEquity", fz(r, "Return on Equity"));
  put("returnOnAssets", fz(r, "Return on Assets"));
  put("profitMargins", fz(r, "Profit Margin"));
  put("operatingMargins", fz(r, "Operating Margin"));
  put("grossMargins", fz(r, "Gross Margin"));
  put("revenueGrowth", fz(r, "Sales Growth Quarter Over Quarter"));
  put("earningsGrowth", fz(r, "EPS Growth Quarter Over Quarter"));
  double pfcf = fz(r, "P/Free Cash Flow");
  if(std::isfinite(cap) && std::isfinite(pfcf) && pfcf != 0) put("freeCashflow", cap / pfcf);
  put("currentRatio", fz(r, "Current Ratio"));
  put("quickRatio", fz(r, "Quick Ratio"));
  double cash_sh = fz(r, "Cash/sh");
  if(std::isfinite(cash_sh) && std::isfinite(shares)) put("totalCash", cash_sh * shares);
  double de = fz(r, "Total Debt/Equity");
  if(std::isfinite(de)) put("debtToEquity", de * 100);
  if(std::isfinite(de) && std::isfinite(book) && std::isfinite(shares) && book > 0) put("totalDebt", de * book * shares);
  put("totalRevenue", fz(r, "Sales", 1e6));
  if(std::isfinite(ev) && std::isfinite(eve) && eve != 0) put("ebitda", ev / eve);
  put("netIncomeToCommon", fz(r, "Income", 1e6));
  put("enterpriseValue", ev);
  put("marketCap", cap);
  puti("sharesOutstanding", shares);
  double div = fz(r, "Dividend TTM");
  if(std::isfinite(div) && std::isfinite(price) && price > 0) put("trailingAnnualDividendYield", div / price);
  put("trailingAnnualDividendRate", div);
  put("payoutRatio", fz(r, "Payout Ratio"));
  put("targetMeanPrice", fz(r, "Target Price"));
  put("recommendationMean", fz(r, "Analyst Recom"));
  {
    std::smatch m;
    std::string rg = fzs(r, "52-Week Range");
    static const std::regex re(R"(\s*([\d.,]+)\s*-\s*([\d.,]+)\s*)");
    if(std::regex_match(rg, m, re)) {
      put("fiftyTwoWeekLow", money(m[1].str()));
      put("fiftyTwoWeekHigh", money(m[2].str()));
    }
  }
  put("beta", fz(r, "Beta"));
  puti("fullTimeEmployees", fz(r, "Employees"));
  puti("floatShares", fz(r, "Shares Float", 1e6));
  puti("sharesShort", fz(r, "Short Interest", 1e6));
  put("shortPercentOfFloat", fz(r, "Short Float"));
  put("shortRatio", fz(r, "Short Ratio"));
  puti("averageVolume", fz(r, "Average Volume", 1e3));
  put("heldPercentInsiders", fz(r, "Insider Ownership"));
  put("heldPercentInstitutions", fz(r, "Institutional Ownership"));
  return i;
}

bool parse_alpaca_splits(const std::string &body, std::vector<std::pair<std::string, double>> &out, std::string &next_token, std::string &why) {
  J d = J::parse(body, nullptr, false);
  if(d.is_discarded() || !d.is_object()) {
    why = "corporate actions: not JSON";
    return false;
  }
  if(d.contains("corporate_actions") && d["corporate_actions"].is_object())
    for(const char *k : {"forward_splits", "reverse_splits"})
      if(d["corporate_actions"].contains(k) && d["corporate_actions"][k].is_array())
        for(auto &s : d["corporate_actions"][k]) {
          double nw = jnum(s, "new_rate"), old = jnum(s, "old_rate");
          std::string day = jstr(s, "ex_date");
          if(day.empty() || !(nw > 0) || !(old > 0)) continue;
          out.push_back({day, nw / old});
        }
  next_token = d.contains("next_page_token") && d["next_page_token"].is_string() ? d["next_page_token"].get<std::string>() : "";
  return true;
}

std::string split_factor_text(double r) {
  auto g = [](double x) {
    char b[32];
    std::snprintf(b, sizeof b, "%g", x);
    return std::string(b);
  };
  return r >= 1 ? g(r) + ":1" : "1:" + g(1 / r);
}

// ---- SEC EDGAR
std::map<std::string, long long> parse_company_tickers(const J &doc) {
  std::map<std::string, long long> m;
  if(!doc.is_object()) return m;
  for(auto it = doc.begin(); it != doc.end(); ++it) {
    const J &r = it.value();
    if(!r.is_object() || !r.contains("ticker") || !r.contains("cik_str") || !r["ticker"].is_string()) continue;
    std::string t = upper(r["ticker"].get<std::string>());
    long long cik = 0;
    if(r["cik_str"].is_number()) cik = r["cik_str"].get<long long>();
    else if(r["cik_str"].is_string()) cik = std::atoll(r["cik_str"].get<std::string>().c_str());
    if(!m.count(t)) m[t] = cik;
  }
  return m;
}

// the XBRL company facts readers (fam_calc.h declares them for the A219 ratios: one reader of the facts)
namespace xbrl {
bool report_form(const std::string &f) {
  for(const char *p : {"10-Q", "10-K", "20-F", "40-F"})
    if(f.rfind(p, 0) == 0) return true;
  return false;
}
long long day_num(const std::string &t) {
  int y, m, d;
  if(std::sscanf(t.c_str(), "%d-%d-%d", &y, &m, &d) != 3) return 0;
  return days_from_civil(y, m, d);
}
const J *unit_rows(const J &facts, const char *tax, const std::string &tag, bool usd_only) {
  if(!facts.is_object() || !facts.contains("facts") || !facts["facts"].contains(tax) || !facts["facts"][tax].contains(tag)) return nullptr;
  const J &units = facts["facts"][tax][tag]["units"];
  if(!units.is_object() || units.empty()) return nullptr;
  if(units.contains("USD")) return &units["USD"];
  return usd_only ? nullptr : &units.begin().value();
}
std::map<std::string, double> tag_values(const J &facts, const std::string &tag, bool annual, bool usd_only) {
  std::map<std::string, double> out;
  std::map<std::string, std::string> filed;
  for(const char *tax : {"us-gaap", "ifrs-full"}) {
    const J *rp = unit_rows(facts, tax, tag, usd_only);
    if(!rp) continue;
    for(auto &r : *rp) {
      std::string form = jstr(r, "form"), start = jstr(r, "start"), end = jstr(r, "end"), fd = jstr(r, "filed");
      if(!report_form(form) || end.empty() || !r.contains("val") || !r["val"].is_number()) continue;
      if(annual) {
        if(start.empty() || form.rfind("10-Q", 0) == 0) continue;
        long long len = day_num(end) - day_num(start);
        if(len < 350 || len > 380) continue;
      } else if(!start.empty())
        continue;
      if(!out.count(end) || fd >= filed[end]) {
        out[end] = r["val"].get<double>();
        filed[end] = fd;
      }
    }
    if(!out.empty()) break;
  }
  return out;
}
J num_or_null(double x) { return std::isfinite(x) ? J(x) : J(); }
std::vector<Fact> duration_facts(const J &facts, const std::string &tag, const std::string &unit) {
  std::vector<Fact> out;
  for(const char *tax : {"us-gaap", "ifrs-full"}) {
    const J *rp = unit == "USD" ? unit_rows(facts, tax, tag, true) : nullptr;
    if(unit != "USD" && facts.is_object() && facts.contains("facts") && facts["facts"].contains(tax) && facts["facts"][tax].contains(tag)) {
      const J &units = facts["facts"][tax][tag]["units"];
      if(units.is_object() && units.contains(unit)) rp = &units[unit];
    }
    if(!rp) continue;
    for(auto &r : *rp) {
      if(!report_form(jstr(r, "form")) || jstr(r, "start").empty() || !r.contains("val") || !r["val"].is_number()) continue;
      out.push_back({jstr(r, "start"), jstr(r, "end"), jstr(r, "filed"), r["val"].get<double>()});
    }
    if(!out.empty()) break;
  }
  return out;
}
Ttm ttm_of_tag(const J &facts, const std::string &tag) {
  auto fs_ = duration_facts(facts, tag);
  auto find = [&](std::function<bool(const Fact &)> ok) {
    const Fact *best = nullptr;
    for(auto &f : fs_)
      if(ok(f) && (!best || f.end > best->end || (f.end == best->end && f.filed > best->filed))) best = &f;
    return best;
  };
  const Fact *annual = find([](const Fact &f) {
    long long n = day_num(f.end) - day_num(f.start);
    return n >= 350 && n <= 380;
  });
  if(!annual) return {};
  long long fy_end = day_num(annual->end);
  const Fact *ytd = find([&](const Fact &f) {
    long long n = day_num(f.end) - day_num(f.start);
    return std::llabs(day_num(f.start) - (fy_end + 1)) <= 10 && n >= 80 && n < 350;
  });
  if(!ytd) return {annual->val, annual->end};
  long long len = day_num(ytd->end) - day_num(ytd->start), yend = day_num(ytd->end);
  const Fact *prior = find([&](const Fact &f) {
    long long n = day_num(f.end) - day_num(f.start);
    return std::llabs(day_num(f.end) - (yend - 364)) <= 10 && std::llabs(n - len) <= 10 && f.end <= annual->end;
  });
  if(!prior) return {annual->val, annual->end};
  return {annual->val + ytd->val - prior->val, ytd->end};
}
Ttm ttm(const J &facts, const std::vector<std::string> &tags, const std::string &stale) {
  Ttm best;
  for(auto &tag : tags) {
    Ttm t = ttm_of_tag(facts, tag);
    if(std::isfinite(t.value) && t.end > best.end) best = t;
  }
  if(best.end.empty() || best.end < stale) return {};
  return best;
}
Ttm latest_instant(const J &facts, const std::vector<std::string> &tags, const std::string &stale) {
  Ttm best;
  for(auto &t : tags) {
    auto v = tag_values(facts, t, false, true);
    if(!v.empty() && v.rbegin()->first > best.end) best = {v.rbegin()->second, v.rbegin()->first};
  }
  if(best.end.empty() || best.end < stale) return {};
  return best;
}
double instant_at(const J &facts, const std::vector<std::string> &tags, const std::string &end) {
  for(auto &t : tags) {
    auto v = tag_values(facts, t, false, true);
    auto it = v.find(end);
    if(it != v.end()) return it->second;
  }
  return std::nan("");
}
}  // namespace xbrl
using namespace xbrl;

J edgar_statement(const J &f, bool annual, Day today) {
  struct Row {
    std::string label;
    std::vector<std::string> tags;
  };
  std::vector<Row> rows = annual
      ? std::vector<Row>{{"Total Revenue", {"Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet",
                                            "RevenueFromContractWithCustomerIncludingAssessedTax", "Revenue"}},
                         {"Gross Profit", {"GrossProfit"}},
                         {"Operating Income", {"OperatingIncomeLoss", "ProfitLossFromOperatingActivities"}},
                         {"Pretax Income", {"IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
                                            "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments",
                                            "ProfitLossBeforeTax"}},
                         {"Interest Expense", {"InterestExpense", "InterestExpenseNonoperating", "FinanceCosts"}},
                         {"Net Income", {"NetIncomeLoss", "ProfitLossAttributableToOwnersOfParent", "ProfitLoss"}}}
      : std::vector<Row>{{"Total Assets", {"Assets"}},
                         {"Current Assets", {"AssetsCurrent", "CurrentAssets"}},
                         {"Current Liabilities", {"LiabilitiesCurrent", "CurrentLiabilities"}},
                         {"Total Liabilities Net Minority Interest", {"Liabilities"}},
                         {"Stockholders Equity", {"StockholdersEquity", "EquityAttributableToOwnersOfParent"}},
                         {"Total Equity Gross Minority Interest", {"StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest", "Equity"}},
                         {"Retained Earnings", {"RetainedEarningsAccumulatedDeficit", "RetainedEarnings"}},
                         {"Cash And Cash Equivalents", {"CashAndCashEquivalentsAtCarryingValue", "CashAndCashEquivalents"}}};
  std::vector<std::map<std::string, double>> vals;
  std::set<std::string> ends;
  for(auto &r : rows) {
    std::map<std::string, double> m;
    for(auto &t : r.tags)
      for(auto &kv : tag_values(f, t, annual))
        if(!m.count(kv.first)) m[kv.first] = kv.second;
    vals.push_back(m);
  }
  for(size_t k = 0; k < rows.size(); k++)
    if((!annual && k == 0) || (annual && (k == 0 || k == 2 || k == 5)))
      for(auto &kv : vals[k]) ends.insert(kv.first);
  std::vector<std::string> cols(ends.rbegin(), ends.rend());
  if(cols.size() > (annual ? 4u : 5u)) cols.resize(annual ? 4 : 5);
  J out = J::object();
  if(cols.empty() || cols[0] < iso_day(today - 457)) {
    out["statement"] = nullptr;
    return out;
  }
  J index = J::array(), data = J::array();
  auto add = [&](const std::string &label, const std::function<double(const std::string &)> &at) {
    J r = J::array();
    bool any = false;
    for(auto &c : cols) {
      double v = at(c);
      r.push_back(num_or_null(v));
      any |= std::isfinite(v);
    }
    if(any) {
      index.push_back(label);
      data.push_back(r);
    }
  };
  auto at = [&](size_t k) {
    return [&, k](const std::string &c) {
      auto it = vals[k].find(c);
      return it == vals[k].end() ? std::nan("") : it->second;
    };
  };
  for(size_t k = 0; k < rows.size(); k++) {
    if(!annual && k == 3) {
      auto le = tag_values(f, "LiabilitiesAndStockholdersEquity", false);
      add(rows[k].label, [&](const std::string &c) {
        auto it = vals[3].find(c);
        if(it != vals[3].end()) return it->second;
        auto l = le.find(c);
        if(l == le.end()) return std::nan("");
        auto eq = vals[5].find(c);
        if(eq != vals[5].end()) return l->second - eq->second;
        eq = vals[4].find(c);
        return eq == vals[4].end() ? std::nan("") : l->second - eq->second;
      });
      continue;
    }
    add(rows[k].label, at(k));
  }
  if(!annual)
    add("Working Capital", [&](const std::string &c) { return at(1)(c) - at(2)(c); });
  else
    add("EBIT", [&](const std::string &c) {
      double p = at(3)(c), i = at(4)(c);
      return std::isfinite(p) && std::isfinite(i) ? p + i : at(2)(c);
    });
  J st = J::object();
  st["index"] = index;
  st["rows"] = data;
  out["statement"] = st;
  return out;
}

J edgar_profile(const J &f, Day today) {
  std::string stale = iso_day(today - 457);
  J out = J::object();
  Ttm ocf = ttm(f, {"NetCashProvidedByUsedInOperatingActivities", "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations",
                    "CashFlowsFromUsedInOperatingActivities"}, stale);
  Ttm capex = ttm(f, {"PaymentsToAcquirePropertyPlantAndEquipment", "PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities"}, stale);
  Ttm opinc = ttm(f, {"OperatingIncomeLoss", "ProfitLossFromOperatingActivities"}, stale);
  Ttm da = ttm(f, {"DepreciationDepletionAndAmortization", "DepreciationAndAmortization", "DepreciationAmortizationAndAccretionNet",
                   "DepreciationAndAmortisationExpense"}, stale);
  if(std::isfinite(ocf.value)) out["operatingCashflow"] = ocf.value;
  if(std::isfinite(ocf.value) && std::isfinite(capex.value) && ocf.end == capex.end) out["freeCashflow"] = ocf.value - capex.value;
  if(std::isfinite(opinc.value) && std::isfinite(da.value) && opinc.end == da.end) out["ebitda"] = opinc.value + da.value;
  Ttm lt = latest_instant(f, {"LongTermDebt"}, stale), nc = latest_instant(f, {"LongTermDebtNoncurrent"}, stale);
  std::string end = nc.end > lt.end ? nc.end : lt.end;
  if(!end.empty()) {
    double debt = lt.end == end ? lt.value : nc.value + [&] {
      double c = instant_at(f, {"LongTermDebtCurrent", "DebtCurrent"}, end);
      return std::isfinite(c) ? c : 0.0;
    }();
    double st = instant_at(f, {"ShortTermBorrowings"}, end);
    out["totalDebt"] = debt + (std::isfinite(st) ? st : 0.0);
  }
  return out;
}

// ---- yahoo_serve.h's key fill (profile): the groups fam_fund scores with
namespace {
const std::vector<std::vector<std::string>> &profile_groups() {
  static const std::vector<std::vector<std::string>> g = {
      {"currentPrice", "regularMarketPrice", "previousClose"}, {"longName", "shortName"}, {"trailingEps", "epsTrailingTwelveMonths"},
      {"forwardEps", "epsForward"}, {"forwardPE"}, {"trailingPegRatio", "pegRatio"}, {"priceToBook"}, {"bookValue"}, {"enterpriseToEbitda"},
      {"returnOnEquity"}, {"profitMargins"}, {"revenueGrowth"}, {"earningsGrowth", "earningsQuarterlyGrowth"}, {"freeCashflow"},
      {"operatingCashflow"}, {"currentRatio"}, {"totalCash"}, {"totalDebt"}, {"ebitda"}, {"marketCap"}, {"targetMeanPrice"},
      {"recommendationMean"}, {"debtToEquity"}, {"exchange"}, {"industry"}, {"quoteType"}};
  return g;
}
bool key_missing(const J &m, const std::string &k) {
  if(!m.is_object() || !m.contains(k) || m[k].is_null()) return true;
  return m[k].is_string() && m[k].get<std::string>().empty();
}
}  // namespace
std::vector<size_t> missing_profile_groups(const J &info) {
  std::vector<size_t> out;
  auto &g = profile_groups();
  for(size_t i = 0; i < g.size(); i++) {
    bool all = true;
    for(auto &k : g[i]) all &= key_missing(info, k);
    if(all) out.push_back(i);
  }
  return out;
}
std::vector<std::string> fill_profile_keys(J &info, const J &fi) {
  std::vector<std::string> filled;
  for(size_t gi : missing_profile_groups(info))
    for(auto &k : profile_groups()[gi])
      if(!key_missing(fi, k)) {
        info[k] = fi[k];
        filled.push_back(k);
      }
  return filled;
}

// ---- the service
namespace {
const char *const kFamFilters[] = {"exch_nasd", "exch_nyse", "exch_amex"};
const char *const kFamTables[] = {"overview", "valuation", "financial", "ownership"};
const char *const kYahooModules = "financialData,defaultKeyStatistics,summaryDetail,price,assetProfile,quoteType";

std::string http_why(const news::Response &r) { return r.status ? "HTTP " + std::to_string(r.status) : r.error; }

bool parse_raw(const std::string &body, RawTable &t, std::string &why) {
  if(strip_s(body).empty()) {
    why = "empty export (no header row)";
    return false;
  }
  auto rows = csv_rows(body);
  if(rows.empty() || std::find(rows[0].begin(), rows[0].end(), "Ticker") == rows[0].end()) {
    why = "no table in the export";
    return false;
  }
  t.cols = rows[0];
  t.rows.assign(rows.begin() + 1, rows.end());
  auto no = std::find(t.cols.begin(), t.cols.end(), "No.");
  if(no != t.cols.end()) {
    size_t k = static_cast<size_t>(no - t.cols.begin());
    t.cols.erase(no);
    for(auto &r : t.rows)
      if(k < r.size()) r.erase(r.begin() + static_cast<long>(k));
  }
  return true;
}

struct Entry {   // one cache entry on disk
  bool ok = false;
  double epoch = 0;
  bool osa = false, osa_drives = false;   // A411: the entry has OSA's ratios; its score is theirs
};
Entry read_entry(const std::string &path) {
  Entry e;
  std::string text;
  if(!read_text(path, text)) return e;
  J j = J::parse(text, nullptr, false);
  if(j.is_discarded() || !j.is_object() || !j.contains("epoch") || !j["epoch"].is_number()) return e;
  e.ok = true;
  e.epoch = j["epoch"].get<double>();
  if(j.contains("osa_calc") && j["osa_calc"].is_object()) {
    e.osa = true;
    e.osa_drives = j["osa_calc"].value("drives", true);   // an A219 entry has no "drives": its score was OSA's
  }
  return e;
}
}  // namespace

FamFundReport fam_fundamentals_cycle(data::ProviderChain &chain, news::Fetcher &f, const FamFundConfig &cfg, const std::string &out_root,
                                     const std::string &prod_data, const std::vector<std::string> &symbols, Ts now, double epoch) {
  FamFundReport rep;
  std::string dir = out_root + "/var/osa_fam/fundamentals";
  cal::EtTime et = cal::to_et(now);
  Day today = day_of_ymd(et.date.y, et.date.m, et.date.d);
  char gen[32];
  std::snprintf(gen, sizeof gen, "%s %02d:%02d:%02d", cal::iso(et.date).c_str(), et.minute / 60, et.minute % 60, et.second);
  std::string generated = gen;
  auto pause = [&](double s) {
    if(cfg.pause) cfg.pause(s);
  };

  // the companies to read: missing or older than max_age_h (no SPY: the benchmark)
  std::vector<std::string> want;
  std::set<std::string> seen;
  for(auto &s0 : symbols) {
    std::string s = upper(strip_s(s0));
    if(s.empty() || s == "SPY" || !seen.insert(s).second) continue;
    rep.symbols++;
    Entry e = read_entry(dir + "/" + cache_name(s) + ".json");
    // A411: an entry scored the other way is read again whatever its age, so the plans never mix two scales
    bool same_score = !e.osa || e.osa_drives == cfg.osa_drives;
    if(e.ok && same_score && epoch - e.epoch <= cfg.max_age_h * 3600) {
      rep.fresh++;
      continue;
    }
    if(static_cast<int>(want.size()) < cfg.max_symbols) want.push_back(s);
  }
  rep.log.push_back(std::to_string(rep.symbols) + " companies, " + std::to_string(rep.fresh) + " fresh, " + std::to_string(want.size()) + " to read");
  if(want.empty()) {
    rep.cycle.ok = true;
    return rep;
  }

  std::map<std::string, J> elite;     // TICKER -> extract_elite (paid only)
  std::map<std::string, J> infos;     // TICKER -> .info (null: unavailable)
  std::map<std::string, std::string> info_source;
  std::map<std::string, std::string> info_error;
  std::string provider;
  rep.cycle = chain.run(now, [&](const data::ProviderSpec &p) -> data::Attempt {
    elite.clear();
    infos.clear();
    info_source.clear();
    info_error.clear();
    provider = p.name;
    if(p.name == "finviz_elite") {
      std::vector<std::vector<RawTable>> tables;
      bool first = true;
      for(const char *table : kFamTables) {
        std::vector<RawTable> per;
        for(const char *ex : kFamFilters) {
          if(!first) pause(2.0);
          first = false;
          news::Response r = f.get(sources::export_request(sources::view_code(table), std::string(ex) + ",sh_avgvol_o50,geo_usa", "", ""));
          RawTable t;
          std::string why;
          if(r.status != 200) return {false, std::string(table) + " " + ex + ": " + http_why(r)};
          if(!parse_raw(r.body, t, why)) return {false, std::string(table) + " " + ex + ": " + why};
          per.push_back(t);
        }
        tables.push_back(per);
      }
      elite = elite_fundamentals(tables);
      rep.log.push_back("finviz_elite: " + std::to_string(elite.size()) + " companies in the export tables");
      int answered = 0;
      std::string last;
      for(auto &s : want) {
        pause(2.0);
        news::Response r = f.get(sources::ticker_export_request(s));
        std::string why;
        auto rows = r.status == 200 ? csv_rows(r.body) : std::vector<std::vector<std::string>>{};
        if(r.status != 200 || rows.empty() || std::find(rows[0].begin(), rows[0].end(), "Ticker") == rows[0].end()) {
          last = s + ": " + (r.status != 200 ? http_why(r) : "no table in the export");
          info_error[s] = last;
          continue;
        }
        std::map<std::string, std::string> row;
        for(size_t k = 1; k < rows.size(); k++) {
          std::map<std::string, std::string> m;
          for(size_t i = 0; i < rows[0].size() && i < rows[k].size(); i++) m[rows[0][i]] = rows[k][i];
          if(m["Ticker"] == s) {
            row = m;
            break;
          }
        }
        if(row.empty()) {
          info_error[s] = s + " is not in the Finviz Elite export";
          continue;
        }
        infos[s] = finviz_profile_info(row, s);
        info_source[s] = "finviz_elite";
        answered++;
      }
      rep.log.push_back("finviz_elite: " + std::to_string(answered) + " of " + std::to_string(want.size()) + " company rows");
      if(answered == 0) return {false, "no company row answered (" + last + ")"};
      return {true, ""};
    }
    if(p.name == "yfinance") {
      int answered = 0;
      std::string err;
      for(auto &s : want) {
        std::string ys = s;
        for(auto &c : ys)
          if(c == '.') c = '-';
        news::Response r = f.get(sources::yahoo_summary_request(ys, kYahooModules));
        OJ info;
        std::string why;
        if(r.status != 200 || !parse_summary(r.body, info, why)) {
          err = s + ": " + (r.status != 200 ? http_why(r) : why);
          info_error[s] = "yfinance " + err;
          if(r.status == 0 || r.status == 429) break;
          continue;
        }
        infos[s] = info;
        info_source[s] = "yfinance";
        answered++;
      }
      rep.log.push_back("yfinance: " + std::to_string(answered) + " of " + std::to_string(want.size()) + " companies");
      if(answered == 0) return {false, "no company answered (" + err + ")"};
      return {true, ""};
    }
    return {false, "no FAM fundamentals fetcher for this provider"};
  });
  if(!rep.cycle.ok) {
    if(!rep.cycle.held)
      rep.log.push_back(rep.cycle.level == data::Level::Disabled ? "not used: every provider is disabled in etc/feeds.json"
                                                                 : "no company read: every provider failed");
    return rep;
  }
  bool paid = provider == "finviz_elite";

  // A241: the companies the paid answer left out (XPON is not in the Finviz Elite export) go to the next usable
  // provider of the chain, at most fallback_max a cycle; the paid source's partial answer is a FAIL with an alert
  // (ProviderChain::note_partial), as a whole fallback is
  if(paid) {
    std::vector<std::string> missing, answered, not_asked;
    for(auto &s : want)
      if(!infos.count(s)) missing.push_back(s);
    std::string backup;
    if(!missing.empty()) {
      bool past = false;
      for(const auto &p : chain.config().chain) {
        if(p.name == provider) {
          past = true;
          continue;
        }
        if(!past) continue;
        for(const auto &u : chain.usable(now))
          if(u.name == p.name) backup = p.name;
        if(!backup.empty()) break;
      }
      int asked = 0;
      bool stop = backup != "yfinance";   // yfinance is the only per-company backup the chain has
      for(auto &s : missing) {
        if(stop || asked >= cfg.fallback_max) {
          not_asked.push_back(s);
          continue;
        }
        asked++;
        std::string ys = s;
        for(auto &c : ys)
          if(c == '.') c = '-';
        news::Response r = f.get(sources::yahoo_summary_request(ys, kYahooModules));
        OJ yi;
        std::string why;
        if(r.status == 200 && parse_summary(r.body, yi, why)) {
          infos[s] = yi;
          info_source[s] = backup;
          answered.push_back(s);
        } else {
          std::string e = r.status != 200 ? http_why(r) : why;
          info_error[s] = (info_error.count(s) ? info_error[s] + "; " : "") + backup + ": " + e;
          if(r.status == 0 || r.status == 429) stop = true;   // the backup is down or capped: the rest are not asked
        }
      }
      for(auto &s : not_asked)
        info_error[s] = (info_error.count(s) ? info_error[s] + "; " : "") +
                        (backup.empty() ? std::string("no backup provider usable") : backup + " not asked (cap " + std::to_string(cfg.fallback_max) + " or stopped)");
      rep.partial = J{{"provider", provider}, {"backup", backup}, {"missing", missing}, {"answered", answered}, {"not_asked", not_asked}};
      rep.log.push_back(provider + ": " + std::to_string(missing.size()) + " companies missing, " +
                        (backup.empty() ? std::string("no backup usable") : backup + " answered " + std::to_string(answered.size()) + " of " + std::to_string(asked)) +
                        " (paid partial: WARN for a few, FAIL for many or one unanswered two cycles in a row)");
      chain.note_partial(now, provider, backup, missing, answered, want.size());
    } else chain.note_partial(now, provider, backup, missing, answered, want.size());   // a whole answer: the streaks end
  }

  // the Nasdaq split calendar (supplement: no paid source)
  std::map<std::string, SplitEntry> calendar;
  std::string split_off, sec_off;   // a supplement disabled in etc/feeds.json is not asked (docs/data_providers.md)
  bool split_on = data::feed_enabled(prod_data, "market", "nasdaq_splits", &split_off),
       sec_on = data::feed_enabled(prod_data, "market", "sec_edgar", &sec_off);
  if(cfg.split_calendar && !split_on) rep.log.push_back("nasdaq_splits disabled in etc/feeds.json (" + split_off + "): upcoming reverse splits not checked");
  if(cfg.split_calendar && split_on) {
    news::Response r = f.get(sources::nasdaq_split_calendar_request());
    J doc = r.status == 200 ? J::parse(r.body, nullptr, false) : J();
    if(r.status == 200 && !doc.is_discarded()) {
      calendar = split_calendar(nasdaq_split_rows(doc), today);
      rep.log.push_back("nasdaq split calendar: " + std::to_string(calendar.size()) + " reverse splits");
    } else
      rep.log.push_back("nasdaq split calendar unavailable (" + (r.status == 200 ? std::string("not JSON") : http_why(r)) + "): upcoming reverse splits not checked");
  }

  // SEC EDGAR (supplement): the ticker table, kept a day under the osa_prod data root
  std::map<std::string, long long> ciks;
  bool sec_tried = false;
  auto load_ciks = [&]() {
    if(sec_tried) return;
    sec_tried = true;
    if(!sec_on) {
      rep.log.push_back("sec_edgar disabled in etc/feeds.json (" + sec_off + "): no SEC statements");
      return;
    }
    std::string path = prod_data.empty() ? "" : prod_data + "/var/sec_edgar/company_tickers.json", text;
    std::error_code ec;
    bool fresh = !path.empty() && fs::exists(path, ec) &&
                 std::chrono::duration_cast<std::chrono::seconds>(fs::file_time_type::clock::now() - fs::last_write_time(path, ec)).count() < 86400;
    if(fresh && read_text(path, text)) ciks = parse_company_tickers(J::parse(text, nullptr, false));
    if(!ciks.empty()) return;
    news::Response r = f.get(sources::sec_company_tickers_request());
    if(r.status == 200) {
      ciks = parse_company_tickers(J::parse(r.body, nullptr, false));
      if(!ciks.empty() && !path.empty()) {
        fs::create_directories(fs::path(path).parent_path(), ec);
        atomic_write(path, r.body);
      }
    }
    if(ciks.empty() && !path.empty() && read_text(path, text)) ciks = parse_company_tickers(J::parse(text, nullptr, false));
    if(ciks.empty()) rep.log.push_back("sec_edgar: no ticker table (" + http_why(r) + ")");
  };
  std::map<std::string, J> facts_of;
  int sec_asked = 0, sec_ok = 0;
  auto facts = [&](const std::string &s) -> const J * {
    auto it = facts_of.find(s);
    if(it != facts_of.end()) return it->second.is_object() ? &it->second : nullptr;
    load_ciks();
    J &slot = facts_of[s];
    auto c = ciks.find(s);
    if(c == ciks.end()) {
      std::string d = s;
      std::replace(d.begin(), d.end(), '.', '-');
      c = ciks.find(d);
    }
    if(c == ciks.end()) return nullptr;
    if(sec_asked) pause(0.25);
    sec_asked++;
    news::Response r = f.get(sources::sec_companyfacts_request(c->second));
    if(r.status != 200) return nullptr;
    slot = J::parse(r.body, nullptr, false);
    if(slot.is_discarded() || !slot.is_object()) {
      slot = J();
      return nullptr;
    }
    sec_ok++;
    return &slot;
  };

  // the Alpaca splits (paid: the profile's last split and the split history)
  std::map<std::string, std::optional<std::vector<std::pair<std::string, double>>>> splits_of;
  auto alpaca_splits = [&](const std::string &s) -> std::optional<std::vector<std::pair<std::string, double>>> {
    auto it = splits_of.find(s);
    if(it != splits_of.end()) return it->second;
    std::vector<std::pair<std::string, double>> out;
    std::string token, why, end = iso_day(today + 90), tday = iso_day(today);
    bool ok = true;
    for(int page = 0; page < 10; page++) {
      news::Request q = sources::corporate_actions_request(s, "1990-01-01", end, token);
      if(q.url.empty()) {   // not an Alpaca symbol (an index, a class share as BRK.B): no split history
        ok = false;
        break;
      }
      news::Response r = f.get(q);
      if(r.status != 200 || !parse_alpaca_splits(r.body, out, token, why)) {
        ok = false;
        break;
      }
      if(token.empty()) break;
    }
    if(!ok) return splits_of[s] = std::nullopt;
    std::sort(out.begin(), out.end());
    out.erase(std::remove_if(out.begin(), out.end(), [&](auto &x) { return x.first > tday; }), out.end());
    return splits_of[s] = out;
  };

  // A219: OSA's daily bars (the FAM history file `market history --model fam` writes) for OSA's own price and range
  J bars_1d = J::object();
  if(cfg.osa_calc) {
    std::string text;
    if(read_text(out_root + "/var/osa_hold/fam/bars_latest.json", text)) {
      J b = J::parse(text, nullptr, false);
      if(b.is_object() && b.contains("1d") && b["1d"].is_object())
        for(auto &s : want)
          if(b["1d"].contains(s)) bars_1d[s] = b["1d"][s];
    }
    rep.log.push_back("osa calc: OSA daily bars for " + std::to_string(bars_1d.size()) + " of " + std::to_string(want.size()) + " companies");
  }
  int filled_keys = 0, written = 0;
  size_t yahoo_profiles = rep.partial.is_object() ? rep.partial["answered"].size() : 0;
  CompanyOptions co;
  co.min_coverage = cfg.min_coverage;
  co.include_etfs = cfg.include_etfs;
  for(auto &s : want) {
    J el = elite.count(s) ? elite[s] : J();
    if(!co.include_etfs && is_fund(el)) {
      rep.failed[s] = J{{"fund", true}};
      continue;
    }
    J info = infos.count(s) ? infos[s] : J();
    bool backup_profile = info_source.count(s) && info_source[s] != "finviz_elite";   // A241: the backup's whole profile
    if(paid && info.is_object() && !backup_profile) {
      // the profile's last split (Alpaca) and the EDGAR trailing 12 months keys the Finviz row lacks
      auto sp = alpaca_splits(s);
      if(sp && !sp->empty()) {
        info["lastSplitFactor"] = split_factor_text(sp->back().second);
        int y, m, d;
        if(std::sscanf(sp->back().first.c_str(), "%d-%d-%d", &y, &m, &d) == 3) info["lastSplitDate"] = days_from_civil(y, m, d) * 86400;
      }
      if(const J *fx = facts(s)) {
        J e = edgar_profile(*fx, today);
        for(auto it = e.begin(); it != e.end(); ++it)
          if(!info.contains(it.key())) info[it.key()] = it.value();
      }
    }
    if(paid && info.is_object() && !backup_profile && cfg.key_fill && !missing_profile_groups(info).empty()) {
      news::Response r = f.get(sources::yahoo_summary_request(s, kYahooModules));
      OJ yi;
      std::string why;
      if(r.status == 200 && parse_summary(r.body, yi, why)) filled_keys += static_cast<int>(fill_profile_keys(info, yi).size());
    }
    ToxicInputs in;
    in.splits = [&]() -> std::optional<std::vector<std::pair<std::string, J>>> {
      auto sp = alpaca_splits(s);
      if(!sp) return std::nullopt;
      std::vector<std::pair<std::string, J>> out;
      for(auto &x : *sp) out.push_back({x.first, J(x.second)});
      return out;
    };
    in.statements = [&]() -> std::optional<std::pair<Statement, Statement>> {
      const J *fx = facts(s);
      if(!fx) return std::nullopt;
      return std::make_pair(statement_of(edgar_statement(*fx, false, today)["statement"]), statement_of(edgar_statement(*fx, true, today)["statement"]));
    };
    std::optional<SplitEntry> cal;
    if(calendar.count(s)) cal = calendar[s];
    try {
      J got = company(s, el, info, today, generated, cal, in, co);
      if(cfg.osa_calc) {
        const J *fx = sec_on ? facts(s) : nullptr;
        static const J no_bars;
        CalcInputs ci = calc_inputs(fx, today, bars_1d.contains(s) ? bars_1d[s] : no_bars, info, got["row"]);
        if(fx)
          if(auto sp = alpaca_splits(s)) ci.splits = *sp;
        apply_osa(got, ci, co.min_coverage, cfg.osa_drives);
      }
      std::string path = dir + "/" + cache_name(s) + ".json", why;
      std::error_code ec;
      fs::create_directories(dir, ec);
      if(atomic_write(path, entry_text(epoch, got), &why)) {
        written++;
        rep.files.push_back("var/osa_fam/fundamentals/" + cache_name(s) + ".json");
      } else
        rep.failed[s] = J{{"error", "OSError: " + why}};
    } catch(const Skipped &) {
      rep.failed[s] = J{{"fund", true}};
    } catch(const NoProfile &e) {
      std::string why = info_error.count(s) ? " (" + info_error[s] + ")" : "";
      rep.failed[s] = J{{"error", std::string("DataError: ") + e.what() + why}};
    } catch(const std::exception &e) {
      rep.failed[s] = J{{"error", std::string("Exception: ") + e.what()}};
    }
  }
  rep.written = written;
  rep.log.push_back("written " + std::to_string(written) + ", failed " + std::to_string(rep.failed.size()) + "; sec_edgar " + std::to_string(sec_ok) +
                    " of " + std::to_string(sec_asked) + " companies; yfinance: " + std::to_string(filled_keys) + " score keys filled, " +
                    std::to_string(yahoo_profiles) + " whole profiles (no Finviz row)");
  return rep;
}

}  // namespace osa::market::famfund
