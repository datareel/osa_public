// SPDX-License-Identifier: GPL-3.0-or-later
// tam_fixture.h: a TAM report's inputs rebuilt from the old OSA's own output files (tests tam_report and tam_pages):
// the old OSA kept no raw answers, so each ticker's inputs come from its files of one run: the bars from the bars CSV,
// the option chains from the options CSV (Unusual, Gamma, GEX dropped and computed again), the short interest and
// float from the summary row, the catalysts from the catalysts CSV (its News rows are left out of the public file:
// they come back as rows with the summary's Latest_Catalyst).
#ifndef OSA_TESTS_TAM_FIXTURE_H
#define OSA_TESTS_TAM_FIXTURE_H

#include <cmath>
#include <filesystem>
#include <fstream>
#include <map>
#include <string>
#include <vector>

#include "calendar.h"
#include "hold_py.h"
#include "tam_analysis.h"

namespace tamfx {

using namespace osa::tamr;
namespace cal = osa::cal;
namespace hdata = osa::hdata;
namespace fs = std::filesystem;

inline std::string text_of(const std::string &p) {
  std::string t;
  hdata::read_file(p, t);
  return t;
}
inline void put(const std::string &p, const std::string &text) {
  fs::create_directories(fs::path(p).parent_path());
  std::ofstream(p, std::ios::binary) << text;
}
using Rows = std::vector<std::vector<std::string>>;
inline Rows rows_of(const std::string &p) { return hdata::csv_rows(text_of(p)); }
inline int col(const Rows &r, const std::string &c) {
  for(size_t i = 0; i < r[0].size(); i++)
    if(r[0][i] == c) return static_cast<int>(i);
  return -1;
}
inline bool as_num(const std::string &s, double &v) {
  if(s.empty()) return false;
  char *e = nullptr;
  v = std::strtod(s.c_str(), &e);
  return *e == 0;
}
inline bool is_int_text(const std::string &s) {
  if(s.empty()) return false;
  size_t i = s[0] == '-' ? 1 : 0;
  if(i >= s.size()) return false;
  for(; i < s.size(); i++)
    if(!std::isdigit(static_cast<unsigned char>(s[i]))) return false;
  return true;
}

// ---- the inputs, rebuilt from the old OSA's output
inline TickerData ticker_data(const std::string &FX, const std::string &STAMP, const std::string &TODAY, const std::string &sym) {
  TickerData d;
  d.symbol = sym;
  d.today = TODAY;
  std::string base = FX + "/" + sym + "/" + sym + "_";
  Rows b = rows_of(base + "bars_" + STAMP + ".csv");
  int cd = col(b, "Date"), ct = col(b, "Time"), co = col(b, "Open"), ch = col(b, "High"), cl = col(b, "Low"), cc = col(b, "Close"), cv = col(b, "Volume");
  d.bars.tz = b.size() > 1 ? b[1][static_cast<size_t>(col(b, "Timezone"))] : "";
  for(size_t i = 1; i < b.size(); i++) {
    auto &r = b[i];
    auto num = [&](int c) { return r[static_cast<size_t>(c)].empty() ? NAN : std::stod(r[static_cast<size_t>(c)]); };
    d.bars.index.push_back(r[static_cast<size_t>(cd)] + " " + r[static_cast<size_t>(ct)]);
    d.bars.o.push_back(num(co));
    d.bars.h.push_back(num(ch));
    d.bars.l.push_back(num(cl));
    d.bars.c.push_back(num(cc));
    d.bars.v.push_back(num(cv));
  }
  d.bars.v_int = true;

  Rows s = rows_of(base + "summary_" + STAMP + ".csv");
  auto sv = [&](const char *c) {
    int k = col(s, c);
    return k < 0 ? std::string() : s[1][static_cast<size_t>(k)];
  };
  J info = J::object();
  auto info_put = [&](const char *key, const char *column, const char *t) {
    double v;
    if(as_num(sv(column), v)) info[key] = J{{"v", v}, {"t", t}};
  };
  info_put("sharesShort", "Shares_Short", "int");
  info_put("sharesShortPriorMonth", "Shares_Short_Prior_Month", "int");
  info_put("floatShares", "Float_Shares", "int");
  info_put("shortPercentOfFloat", "Short_Percent_Of_Float", "float");
  info_put("shortRatio", "Days_To_Cover", "float");
  cal::Date sd;
  if(cal::parse_date(sv("Short_Interest_Date"), sd)) info["dateShortInterest"] = J{{"v", static_cast<long long>(cal::days_from_civil(sd)) * 86400}, {"t", "int"}};
  d.info = info;
  d.next_earnings = sv("Next_Earnings").empty() ? "" : sv("Next_Earnings") + " 00:00:00";

  // the catalysts: the public rows, the News rows (left out of the file) back in their numbers
  Rows c = rows_of(base + "catalysts_" + STAMP + ".csv");
  long long count = std::stoll(sv("Catalyst_Count"));
  std::map<long long, std::vector<std::string>> by_num;
  for(size_t i = 1; i < c.size(); i++) by_num[std::stoll(c[i][0])] = c[i];
  d.catalysts = empty_catalysts();
  for(long long n = 1; n <= count; n++) {
    J o = J::object();
    o["Number"] = n;
    auto it = by_num.find(n);
    if(it != by_num.end()) {
      const char *names[] = {"Timestamp", "Type", "Tags", "Detail", "Source", "URL"};
      for(size_t k = 0; k < 6; k++) o[names[k]] = it->second[k + 1];
    } else {
      o["Timestamp"] = TODAY + " 00:00:00";
      o["Type"] = "News";
      o["Tags"] = "General";
      o["Detail"] = n == count ? sv("Latest_Catalyst") : "news";
      o["Source"] = "";
      o["URL"] = "";
    }
    d.catalysts.rows.push_back(o);
  }

  // the option chains: per expiration (the summary's list) the calls and puts rows of the options CSV
  std::string exps = sv("Options_Expirations");
  for(size_t p = 0; !exps.empty();) {
    size_t q = exps.find(", ", p);
    d.expirations.push_back(exps.substr(p, q == std::string::npos ? std::string::npos : q - p));
    if(q == std::string::npos) break;
    p = q + 2;
  }
  std::string opath = base + "options_" + STAMP + ".csv";
  if(!fs::exists(opath)) return d;
  Rows o = rows_of(opath);
  std::vector<std::string> keep;
  for(auto &h : o[0])
    if(h != "Type" && h != "Expiration" && h != "Unusual" && h != "Gamma" && h != "GEX") keep.push_back(h);
  // a column's type over the whole file (pd.concat of the chains: int64 only when every frame was)
  std::map<std::string, std::string> dtype;
  for(auto &h : keep) {
    int k = col(o, h);
    bool all_int = true, all_num = true, all_bool = true;
    for(size_t i = 1; i < o.size(); i++) {
      const std::string &v = o[i][static_cast<size_t>(k)];
      if(v != "True" && v != "False") all_bool = false;
      double x;
      if(!as_num(v, x)) all_num = all_int = false;
      else if(!is_int_text(v)) all_int = false;
      if(v.empty()) all_int = false;
    }
    dtype[h] = h == "lastTradeDate" ? "datetime64[ns, UTC]" : all_bool ? "bool" : all_int ? "int64" : all_num ? "float64" : "object";
    if(dtype[h] == "object") {   // a numeric column with empty cells (NaN) is float64
      bool numeric_or_empty = true;
      for(size_t i = 1; i < o.size(); i++) {
        double x;
        const std::string &v = o[i][static_cast<size_t>(k)];
        if(!v.empty() && !as_num(v, x)) numeric_or_empty = false;
      }
      if(numeric_or_empty && h != "contractSymbol" && h != "contractSize" && h != "currency") dtype[h] = "float64";
    }
  }
  int cty = col(o, "Type"), cex = col(o, "Expiration");
  for(auto &e : d.expirations) {
    Raw calls, puts;
    for(Raw *r : {&calls, &puts}) {
      r->cols = keep;
      for(auto &h : keep) r->dtypes.push_back(dtype[h]);
    }
    for(size_t i = 1; i < o.size(); i++) {
      if(o[i][static_cast<size_t>(cex)] != e) continue;
      std::vector<J> row;
      for(auto &h : keep) {
        const std::string &v = o[i][static_cast<size_t>(col(o, h))], &t = dtype[h];
        double x;
        if(v.empty()) row.push_back(J());
        else if(t == "int64") row.push_back(std::stoll(v));
        else if(t == "float64") row.push_back(as_num(v, x) ? J(x) : J());
        else if(t == "bool") row.push_back(v == "True");
        else row.push_back(v);
      }
      (o[i][static_cast<size_t>(cty)] == "Call" ? calls : puts).rows.push_back(row);
    }
    d.chains.push_back({calls, puts});
  }
  return d;
}

}  // namespace tamfx

#endif
