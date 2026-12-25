// SPDX-License-Identifier: GPL-3.0-or-later
// sip_screens.cpp: the SIP run's screens (the old OSA cpp/osa_fetch/screens.h, finviz.h; see sip_screens.h)
#include "sip_screens.h"

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdio>
#include <filesystem>
#include <fstream>
#include <limits>
#include <regex>
#include <set>
#include <sstream>
#include <stdexcept>

#include "pandas_csv.h"

namespace fs = std::filesystem;

namespace osa::market::screens {

namespace {
double NaNv() { return std::numeric_limits<double>::quiet_NaN(); }
std::string trim(const std::string &s) {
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
bool read_text_file(const std::string &path, std::string &out) {
  std::ifstream f(path, std::ios::binary);
  if(!f) return false;
  std::ostringstream ss;
  ss << f.rdbuf();
  out = ss.str();
  return true;
}
// pd.to_numeric(errors='coerce') of a CSV field
double to_numeric(const std::string &t) {
  std::string s = trim(t);
  if(s.empty()) return NaNv();
  char *end = nullptr;
  double v = std::strtod(s.c_str(), &end);
  return (end == s.c_str() || *end) ? NaNv() : v;
}
const std::map<std::string, double> &unit_scale() {
  static const std::map<std::string, double> m = {{"Market Cap", 1e6}, {"Shares Outstanding", 1e6}, {"Shares Float", 1e6}, {"Average Volume", 1e3}};
  return m;
}
const std::map<std::string, std::string> &finviz_columns() {
  static const std::map<std::string, std::string> m = {
      {"Ticker", "Ticker"}, {"Company", "Company"}, {"Sector", "Sector"}, {"Industry", "Industry"}, {"Country", "Country"},
      {"Market Cap", "Market_Cap"}, {"P/E", "PE"}, {"Price", "Price"}, {"Change", "Change"}, {"Change %", "Change"},
      {"Volume", "Volume"}, {"Avg Volume", "Avg_Volume"}, {"Rel Volume", "Rel_Volume"}, {"Gap", "Gap"}, {"ATR", "ATR"},
      {"RSI", "RSI"}, {"SMA20", "SMA20_Dist"}, {"SMA50", "SMA50_Dist"}, {"SMA200", "SMA200_Dist"}, {"52W High", "High52_Dist"},
      {"52W Low", "Low52_Dist"}, {"Change from Open", "Change_From_Open"}, {"Change from Open %", "Change_From_Open"},
      {"Beta", "Beta"}, {"Float", "Float"}, {"Outstanding", "Outstanding"}, {"Short Float", "Short_Float"},
      {"Short Ratio", "Short_Ratio"}, {"Insider Own", "Insider_Own"}, {"Inst Own", "Inst_Own"}, {"Perf Week", "Perf_Week"},
      {"Perf Month", "Perf_Month"}, {"Volatility W", "Volatility_W"}, {"Volatility M", "Volatility_M"}, {"Recom", "Recom"},
      {"Average Volume", "Avg_Volume"}, {"Relative Volume", "Rel_Volume"}, {"Average True Range", "ATR"},
      {"52-Week High", "High52_Dist"}, {"52-Week Low", "Low52_Dist"}, {"Shares Outstanding", "Outstanding"},
      {"Shares Float", "Float"}, {"Insider Ownership", "Insider_Own"}, {"Institutional Ownership", "Inst_Own"},
      {"Performance (Week)", "Perf_Week"}, {"Performance (Month)", "Perf_Month"}, {"Volatility (Week)", "Volatility_W"},
      {"Volatility (Month)", "Volatility_M"}};
  return m;
}
bool text_col(const std::string &c) { return c == "Ticker" || c == "Company" || c == "Sector" || c == "Industry" || c == "Country"; }
const std::vector<std::string> &exchanges() {
  static const std::vector<std::string> e = {"NASDAQ", "NYSE", "AMEX"};
  return e;
}
// the rows of one table's exports of every exchange, the columns united (client.export_table)
void append_raw(RawTable &all, const RawTable &t) {
  if(all.cols.empty()) all.cols = t.cols;
  for(auto &c : t.cols)
    if(std::find(all.cols.begin(), all.cols.end(), c) == all.cols.end()) all.cols.push_back(c);
  for(auto &r : t.rows) {
    std::vector<std::string> row(all.cols.size());
    for(size_t i = 0; i < t.cols.size() && i < r.size(); i++)
      row[static_cast<size_t>(std::find(all.cols.begin(), all.cols.end(), t.cols[i]) - all.cols.begin())] = r[i];
    all.rows.push_back(row);
  }
}
// client.export_table: every exchange of a table concatenated; false when an exchange failed (the old OSA: the table fails)
bool export_table(const Settings &S, const Exporter &ex, const std::string &table, const std::string &avg, const std::vector<std::string> &extra,
                  const std::string &sort, RawTable &all, std::string &why, int &asked) {
  all = RawTable();
  bool first = true;
  for(auto &e : exchanges()) {
    RawTable t;
    asked++;
    if(!ex(table, e, export_filters(e, avg, S.text("finviz_countries", "auto"), extra), sort, t, why)) {
      why = table + " table: " + e + " could not be downloaded (" + why + ")";
      return false;
    }
    if(t.rows.empty()) {
      if(all.cols.empty()) all.cols = t.cols;
      continue;
    }
    if(all.rows.empty() && first) all.cols = t.cols;
    first = false;
    append_raw(all, t);
  }
  return true;
}
DFrame export_merged(const Settings &S, const Exporter &ex, const std::string &avg, const std::vector<std::string> &filters,
                     const std::string &sort, std::vector<std::string> &log, const std::string &label, int &failed, int &asked) {
  DFrame merged;
  bool any = false;
  for(auto &table : S.tables()) {
    RawTable t;
    std::string why;
    if(!export_table(S, ex, table, avg, filters, sort, t, why, asked)) {
      failed++;
      log.push_back(label + ": " + table + " table failed (" + why + ")");
      continue;
    }
    if(t.rows.empty()) continue;
    DFrame d = normalize(t, true);
    if(!any) {
      merged = d;
      any = true;
    } else merged = merge_outer(merged, d);
  }
  return merged;
}
double avg_volume_floor(const std::string &label) {
  std::string c = avg_volume_code(label);   // sh_avgvol_o300 -> 300000
  return std::atof(c.substr(c.find("_o") + 2).c_str()) * 1000.0;
}
double filter_step(const std::string &code, const std::string &prefix) {
  return code.rfind(prefix, 0) == 0 && code.size() > prefix.size() ? std::atof(code.substr(prefix.size()).c_str()) : 0;
}
void movers_post_filter(DFrame &movers, const Settings &S) {
  if(movers.rows.empty() || !movers.has("Rel_Volume")) return;
  std::vector<OJ> keep;
  double floor = S.num("movers_min_rel_volume", 1.5);
  for(auto &r : movers.rows) {
    double rv = cnum(r, "Rel_Volume");
    if(std::isnan(rv) && movers.has("Volume") && movers.has("Avg_Volume")) {
      double av = cnum(r, "Avg_Volume");
      rv = av == 0 ? NaNv() : cnum(r, "Volume") / av;
    }
    if((std::isnan(rv) ? 0 : rv) >= floor) keep.push_back(r);
  }
  movers.rows = keep;
}
void gainers_post_filter(DFrame &g, const Settings &S) {
  if(g.rows.empty() || !g.has("Change")) return;
  std::vector<OJ> keep;
  for(auto &r : g.rows) {
    double c = cnum(r, "Change");
    if((std::isnan(c) ? -1 : c) >= S.num("movers_min_change", 0.02)) keep.push_back(r);
  }
  g.rows = keep;
}
}  // namespace

bool DFrame::has(const std::string &c) const { return std::find(cols.begin(), cols.end(), c) != cols.end(); }
void DFrame::add_col(const std::string &c) {
  if(!has(c)) cols.push_back(c);
}
double cnum(const OJ &r, const std::string &c) {
  auto it = r.find(c);
  if(it == r.end() || !it->is_number()) return NaNv();
  return it->get<double>();
}
std::string cstr(const OJ &r, const std::string &c) {
  auto it = r.find(c);
  return (it != r.end() && it->is_string()) ? it->get<std::string>() : "";
}

double Settings::num(const char *k, double d) const { return st.contains(k) && st[k].is_number() ? st[k].get<double>() : d; }
bool Settings::flag(const char *k, bool d) const { return st.contains(k) && st[k].is_boolean() ? st[k].get<bool>() : d; }
std::string Settings::text(const char *k, const std::string &d) const { return st.contains(k) && st[k].is_string() ? st[k].get<std::string>() : d; }
std::vector<std::string> Settings::tables() const {
  std::vector<std::string> t;
  if(st.contains("finviz_tables") && st["finviz_tables"].is_array())
    for(auto &x : st["finviz_tables"])
      if(x.is_string()) t.push_back(x.get<std::string>());
  if(t.empty()) t = {"overview", "technical", "performance", "ownership"};
  return t;
}

std::vector<std::vector<std::string>> csv_rows(const std::string &text) {
  std::vector<std::vector<std::string>> out;
  std::vector<std::string> rec;
  std::string f;
  bool q = false, any = false;
  for(size_t i = 0; i < text.size(); i++) {
    char ch = text[i];
    if(q) {
      if(ch == '"') {
        if(i + 1 < text.size() && text[i + 1] == '"') {
          f += '"';
          i++;
        } else q = false;
      } else f += ch;
      continue;
    }
    if(ch == '"') {
      q = true;
      any = true;
    } else if(ch == ',') {
      rec.push_back(f);
      f.clear();
      any = true;
    } else if(ch == '\r') {
    } else if(ch == '\n') {
      rec.push_back(f);
      f.clear();
      if(!(rec.size() == 1 && rec[0].empty())) out.push_back(rec);
      rec.clear();
      any = false;
    } else {
      f += ch;
      any = true;
    }
  }
  if(any || !f.empty() || !rec.empty()) {
    rec.push_back(f);
    out.push_back(rec);
  }
  return out;
}

double parse_number(std::string t) {
  t = trim(t);
  std::string o;
  for(char c : t)
    if(c != ',' && c != '$') o += c;
  if(o.empty() || o == "-" || o == "--" || o == "N/A" || o == "NA" || o == "nan" || o == "NaN" || o == "None") return NaNv();
  double scale = 1.0;
  if(o.back() == '%') {
    o.pop_back();
    scale = 0.01;
  } else if(o.back() == 'K' || o.back() == 'M' || o.back() == 'B' || o.back() == 'T') {
    scale = o.back() == 'K' ? 1e3 : o.back() == 'M' ? 1e6 : o.back() == 'B' ? 1e9 : 1e12;
    o.pop_back();
  }
  char *end = nullptr;
  double v = std::strtod(o.c_str(), &end);
  if(end == o.c_str() || *end) return NaNv();
  return v * scale;
}

double pandas_xstrtod(const std::string &text) {
  static double e[309];
  static bool init = false;
  if(!init) {
    e[0] = 1.0;
    for(int i = 1; i < 309; i++) e[i] = std::strtod(("1e" + std::to_string(i)).c_str(), nullptr);
    init = true;
  }
  const char *p = text.c_str();
  while(*p == ' ' || *p == '\t') p++;
  bool neg = false;
  if(*p == '-') {
    neg = true;
    p++;
  } else if(*p == '+') p++;
  double number = 0;
  int exponent = 0, digits = 0, decimals = 0;
  const int max_digits = 17;
  while(*p >= '0' && *p <= '9') {
    if(digits < max_digits) {
      number = number * 10. + (*p - '0');
      digits++;
    } else exponent++;
    p++;
  }
  if(*p == '.') {
    p++;
    while(digits < max_digits && *p >= '0' && *p <= '9') {
      number = number * 10. + (*p - '0');
      p++;
      digits++;
      decimals++;
    }
    if(digits >= max_digits)
      while(*p >= '0' && *p <= '9') p++;
    exponent -= decimals;
  }
  if(digits == 0) return NaNv();
  if(neg) number = -number;
  if(*p == 'e' || *p == 'E') {
    p++;
    bool en = false;
    if(*p == '-') {
      en = true;
      p++;
    } else if(*p == '+') p++;
    if(!(*p >= '0' && *p <= '9')) return NaNv();
    int n = 0;
    while(*p >= '0' && *p <= '9') {
      n = n * 10 + (*p - '0');
      p++;
    }
    exponent += en ? -n : n;
  }
  while(*p == ' ' || *p == '\t') p++;
  if(*p) return NaNv();
  if(exponent > 308) return neg ? -HUGE_VAL : HUGE_VAL;
  if(exponent > 0) number *= e[exponent];
  else if(exponent < -308) {
    if(exponent < -616) number = 0.;
    else {
      number /= e[-308 - exponent];
      number /= e[308];
    }
  } else number /= e[-exponent];
  return number;
}

bool raw_from_text(const std::string &text, RawTable &t, std::string &why) {
  t = RawTable();
  size_t o = text.size() >= 3 && static_cast<unsigned char>(text[0]) == 0xef && static_cast<unsigned char>(text[1]) == 0xbb &&
                     static_cast<unsigned char>(text[2]) == 0xbf ? 3 : 0;
  if(trim(text.substr(o)).empty()) {
    why = "empty Finviz export (no header row)";
    return false;
  }
  auto rows = csv_rows(text.substr(o));
  if(rows.empty() || std::find(rows[0].begin(), rows[0].end(), "Ticker") == rows[0].end()) {
    why = "no table in the export (check the auth token, subscription or filters)";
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

DFrame normalize(const RawTable &t, bool scale_raw) {
  DFrame f;
  std::vector<std::pair<size_t, std::string>> keep;   // raw index -> new name (the first of a duplicate wins)
  std::set<std::string> seen;
  for(size_t i = 0; i < t.cols.size(); i++) {
    auto it = finviz_columns().find(t.cols[i]);
    if(it == finviz_columns().end() || seen.count(it->second)) continue;
    seen.insert(it->second);
    keep.push_back({i, it->second});
    f.cols.push_back(it->second);
  }
  if(!seen.count("Ticker")) {
    f.cols = {"Ticker"};
    return f;
  }
  static const std::regex tick("^[A-Z0-9][A-Z0-9.\\-=^]{0,19}$");
  // read_csv's column types: a column whose every non-empty field is a number is numeric, else text
  std::vector<bool> numeric(t.cols.size(), true);
  for(size_t i = 0; i < t.cols.size(); i++)
    for(auto &r : t.rows) {
      const std::string c = i < r.size() ? r[i] : "";
      if(!c.empty() && std::isnan(pandas_xstrtod(c))) {
        numeric[i] = false;
        break;
      }
    }
  std::set<std::string> tickers;
  for(auto &r : t.rows) {
    OJ row = OJ::object();
    for(auto &k : keep) {
      std::string cell = k.first < r.size() ? r[k.first] : "";
      if(text_col(k.second)) {
        if(k.second == "Ticker") row["Ticker"] = upper(trim(cell));
        else row[k.second] = cell.empty() ? OJ(nullptr) : OJ(cell);
      } else {
        double v;
        auto sc = unit_scale().find(t.cols[k.first]);
        double raw = numeric[k.first] ? pandas_xstrtod(cell) : NaNv();
        if(scale_raw && sc != unit_scale().end()) v = (numeric[k.first] ? raw : to_numeric(cell)) * sc->second;
        else v = numeric[k.first] ? raw : parse_number(cell);
        row[k.second] = std::isnan(v) ? OJ(nullptr) : OJ(v);
      }
    }
    std::string tk = row["Ticker"].get<std::string>();
    if(!std::regex_match(tk, tick) || tickers.count(tk)) continue;
    tickers.insert(tk);
    f.rows.push_back(row);
  }
  return f;
}

DFrame merge_outer(const DFrame &a, const DFrame &b) {
  DFrame m;
  m.cols = a.cols;
  std::vector<std::string> extra;
  for(auto &c : b.cols)
    if(!a.has(c)) {
      extra.push_back(c);
      m.cols.push_back(c);
    }
  std::map<std::string, OJ> by;
  for(auto &r : a.rows) by[r["Ticker"].get<std::string>()] = r;
  for(auto &r : b.rows) {
    std::string t = r["Ticker"].get<std::string>();
    OJ &x = by[t];
    if(x.is_null()) x = OJ{{"Ticker", t}};
    for(auto &c : extra)
      if(r.contains(c)) x[c] = r[c];
  }
  for(auto &kv : by) m.rows.push_back(kv.second);
  return m;
}

std::string avg_volume_code(const std::string &label) {
  static const std::map<std::string, std::string> m = {
      {"Over 50K", "sh_avgvol_o50"},   {"Over 100K", "sh_avgvol_o100"}, {"Over 200K", "sh_avgvol_o200"},
      {"Over 300K", "sh_avgvol_o300"}, {"Over 400K", "sh_avgvol_o400"}, {"Over 500K", "sh_avgvol_o500"},
      {"Over 750K", "sh_avgvol_o750"}, {"Over 1M", "sh_avgvol_o1000"}, {"Over 2M", "sh_avgvol_o2000"}};
  if(trim(label) == "Any") return "";
  auto it = m.find(trim(label));
  if(it != m.end()) return it->second;
  if(label.rfind("sh_avgvol_", 0) == 0) return label;
  throw std::invalid_argument("unknown average-volume filter " + label);
}
std::string rel_volume_filter(double x) {
  if(!(x > 0)) return "";
  double st = 0.25;
  for(double c : {0.25, 0.5, 0.75, 1.0, 1.5, 2.0, 3.0, 5.0, 10.0, 20.0})
    if(c <= x) st = c;
  char b[32];
  std::snprintf(b, sizeof(b), "sh_relvol_o%g", st);
  return b;
}
std::string price_over_filter(double x) {
  if(!(x > 0)) return "";
  int st = 0;
  for(int c : {1, 2, 3, 4, 5, 7, 10, 15, 20, 30, 40, 50})
    if(c <= x) st = c;
  return st ? "sh_price_o" + std::to_string(st) : "";
}
std::string change_up_filter(double x) {
  double pct = x * 100;
  if(!(pct > 0)) return "ta_change_u";
  int st = 0;
  for(int c : {1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 15, 20})
    if(c <= pct) st = c;
  return st ? "ta_change_u" + std::to_string(st) : "ta_change_u";
}
std::string export_filters(const std::string &exchange, const std::string &avg_volume, const std::string &countries,
                           const std::vector<std::string> &extra) {
  static const std::map<std::string, std::string> ex = {{"NASDAQ", "exch_nasd"}, {"NYSE", "exch_nyse"}, {"AMEX", "exch_amex"}};
  std::vector<std::string> parts = {exchange == "ALL" ? std::string() : ex.at(exchange), avg_volume_code(avg_volume),
                                    lower(countries) == "usa" ? std::string("geo_usa") : std::string()};
  for(auto &c : extra) parts.push_back(c);
  std::string codes;
  for(auto &c : parts)
    if(!c.empty()) codes += (codes.empty() ? "" : ",") + c;
  return codes;
}

DFrame finviz_universe(const Settings &S, const std::string &table_dir, Ts now, std::vector<std::string> &log) {
  static const std::regex re("^finviz(?:finance|elite)_([a-z]+)_stock_table_\\d{8}_\\d{6}_(\\d+)\\.csv$");
  double max_age = S.num("finviz_max_age", 4);
  // A259 (H9): a table older than finviz_max_age but at most finviz_stale_ok hours old (default 1.5) is used when it
  // is the newest, with a WARN in the log (the market_screener job downloads every 30 minutes)
  double stale_ok = std::max(max_age, S.num("finviz_stale_ok", 1.5));
  std::map<std::string, std::pair<long long, std::string>> newest;   // table -> (epoch, path)
  std::error_code ec;
  for(auto &e : fs::directory_iterator(table_dir, ec)) {
    std::string n = e.path().filename().string();
    std::smatch m;
    if(!std::regex_match(n, m, re)) continue;
    long long ep = std::atoll(m[2].str().c_str());
    if(static_cast<double>(now - ep) > stale_ok * 3600) continue;
    auto &b = newest[m[1].str()];
    if(ep > b.first || b.second.empty()) b = {ep, e.path().string()};
  }
  for(auto &kv : newest)
    if(static_cast<double>(now - kv.second.first) > max_age * 3600)
      log.push_back("WARN finviz " + kv.first + ": the newest table is " + std::to_string((now - kv.second.first) / 60) +
                    " minutes old (over finviz_max_age, within finviz_stale_ok): used");
  DFrame merged;
  bool any = false;
  for(auto &table : S.tables()) {
    auto it = newest.find(table);
    if(it == newest.end()) {
      char h[32];
      std::snprintf(h, sizeof h, "%g", stale_ok);
      log.push_back("finviz " + table + ": no table file in the last " + std::string(h) + " hours (the market_screener job saves them): left out");
      continue;
    }
    std::string text, why;
    RawTable t;
    if(!read_text_file(it->second.second, text) || !raw_from_text(text, t, why)) {
      log.push_back("finviz " + table + ": " + fs::path(it->second.second).filename().string() + " unreadable");
      continue;
    }
    log.push_back("finviz " + table + ": " + fs::path(it->second.second).filename().string());
    DFrame d = normalize(t, false);
    if(d.rows.empty()) continue;
    if(!any) {
      merged = d;
      any = true;
    } else merged = merge_outer(merged, d);
  }
  if(!any) throw std::runtime_error("no Finviz table could be read");
  merged.add_col("Source");
  for(auto &r : merged.rows) r["Source"] = "Finviz";
  return merged;
}

DFrame chain_universe(const std::string &out_root, double max_age_h, Ts now, std::vector<std::string> &log) {
  std::string path = out_root + "/var/osa_screener/universe.csv", text;
  std::error_code ec;
  auto mt = fs::last_write_time(path, ec);
  if(ec) throw std::runtime_error("no screener universe file " + path);
  double age = std::chrono::duration<double>(fs::file_time_type::clock::now() - mt).count();
  // the file's age against the clock; a replay (now in the past) takes it as written at its stamp
  (void)now;
  if(age > max_age_h * 3600 && now >= static_cast<Ts>(std::time(nullptr)) - 3600)
    throw std::runtime_error("the screener universe file is older than " + std::to_string(max_age_h) + " hours");
  if(!read_text_file(path, text)) throw std::runtime_error("cannot read " + path);
  auto rows = csv_rows(text);
  if(rows.empty()) throw std::runtime_error("an empty screener universe file");
  DFrame f;
  f.cols = rows[0];
  for(size_t i = 1; i < rows.size(); i++) {
    OJ r = OJ::object();
    for(size_t c = 0; c < f.cols.size(); c++) {
      std::string cell = c < rows[i].size() ? rows[i][c] : "";
      const std::string &name = f.cols[c];
      if(name == "Ticker" || name == "Company" || name == "Sector" || name == "Industry" || name == "Source" || name == "Country")
        r[name] = cell.empty() ? OJ(nullptr) : OJ(cell);
      else {
        double v = cell.empty() ? NaNv() : pandas_xstrtod(cell);
        r[name] = std::isnan(v) ? OJ(nullptr) : OJ(v);
      }
    }
    if(cstr(r, "Ticker").empty()) continue;
    f.rows.push_back(r);
  }
  std::string src = f.rows.empty() ? "?" : cstr(f.rows[0], "Source");
  log.push_back("screener chain universe: " + std::to_string(f.rows.size()) + " stocks (" + src + ")");
  return f;
}

bool movers_and_gainers(const Settings &S, const Exporter &ex, std::vector<std::string> &log, DFrame &movers, DFrame &gainers,
                        int &failed, int &asked) {
  if(!S.flag("movers_screen", true) || !S.flag("gainers_screen", true)) return false;
  std::string mav = S.text("movers_avg_volume", "Over 300K"), gav = S.text("gainers_avg_volume", "Over 100K");
  double mfloor = avg_volume_floor(mav), gfloor = avg_volume_floor(gav);
  std::string mprice = price_over_filter(S.num("movers_min_price", 0)), gprice = price_over_filter(S.num("gainers_min_price", 0));
  double mp = filter_step(mprice, "sh_price_o"), gp = filter_step(gprice, "sh_price_o");
  std::string rvf = rel_volume_filter(S.num("movers_min_rel_volume", 1.5)), chf = change_up_filter(S.num("movers_min_change", 0.02));
  double rv_step = filter_step(rvf, "sh_relvol_o"), ch_step = filter_step(chf, "ta_change_u") / 100.0;
  std::vector<std::string> f;
  double base_p = std::min(mp, gp);
  std::string bp = base_p > 0 ? (mp <= gp ? mprice : gprice) : "";
  if(!bp.empty()) f.push_back(bp);
  std::map<std::string, DFrame> per;
  for(auto &table : S.tables())
    for(auto &e : exchanges()) {
      RawTable t;
      std::string why;
      asked++;
      if(!ex(table, e, export_filters(e, mfloor <= gfloor ? mav : gav, S.text("finviz_countries", "auto"), f), "-change", t, why)) {
        failed++;
        log.push_back("movers + gainers: " + table + " " + e + " failed (" + why + ")");
        continue;
      }
      if(t.rows.empty()) continue;
      DFrame d = normalize(t, true);
      DFrame &m = per[e];
      if(m.cols.empty()) m = d;
      else m = merge_outer(m, d);
    }
  movers = DFrame();
  gainers = DFrame();
  for(auto &e : exchanges()) {
    auto it = per.find(e);
    if(it == per.end()) continue;
    const DFrame &m = it->second;
    std::vector<OJ> mv, gn;
    for(auto &r : m.rows) {
      double av = cnum(r, "Avg_Volume"), px = cnum(r, "Price"), rv = cnum(r, "Rel_Volume"), ch = cnum(r, "Change");
      if(av > mfloor && (mp <= 0 || px > mp) && (rv_step <= 0 || rv > rv_step)) mv.push_back(r);
      if(av > gfloor && (gp <= 0 || px > gp) && (ch_step <= 0 || ch > ch_step)) gn.push_back(r);
    }
    std::stable_sort(mv.begin(), mv.end(), [](const OJ &a, const OJ &b) { return cstr(a, "Ticker") < cstr(b, "Ticker"); });
    for(auto *pair : {&mv, &gn}) {
      DFrame &dst = pair == &mv ? movers : gainers;
      if(dst.cols.empty()) dst.cols = m.cols;
      else
        for(auto &c : m.cols) dst.add_col(c);
      for(auto &r : *pair) dst.rows.push_back(r);
    }
  }
  log.push_back("movers + gainers: one export (" + std::to_string(S.tables().size() * exchanges().size()) + " requests): " +
                std::to_string(movers.rows.size()) + " movers, " + std::to_string(gainers.rows.size()) + " gainers");
  movers_post_filter(movers, S);
  if(!movers.rows.empty()) {
    movers.add_col("Source");
    for(auto &r : movers.rows) r["Source"] = "Finviz movers";
  } else movers = DFrame();
  gainers_post_filter(gainers, S);
  if(!gainers.rows.empty()) {
    gainers.add_col("Source");
    for(auto &r : gainers.rows) r["Source"] = "Finviz gainers";
  } else gainers = DFrame();
  return true;
}

DFrame finviz_movers(const Settings &S, const Exporter &ex, std::vector<std::string> &log, int &failed, int &asked) {
  if(!S.flag("movers_screen", true)) return DFrame();
  std::vector<std::string> f;
  for(auto &x : {rel_volume_filter(S.num("movers_min_rel_volume", 1.5)), price_over_filter(S.num("movers_min_price", 0))})
    if(!x.empty()) f.push_back(x);
  DFrame m = export_merged(S, ex, S.text("movers_avg_volume", "Over 300K"), f, "", log, "movers screen", failed, asked);
  if(m.rows.empty()) return DFrame();
  movers_post_filter(m, S);
  m.add_col("Source");
  for(auto &r : m.rows) r["Source"] = "Finviz movers";
  return m;
}

DFrame finviz_gainers(const Settings &S, const Exporter &ex, std::vector<std::string> &log, int &failed, int &asked) {
  if(!S.flag("gainers_screen", true)) return DFrame();
  std::vector<std::string> f;
  for(auto &x : {change_up_filter(S.num("movers_min_change", 0.02)), price_over_filter(S.num("gainers_min_price", 0))})
    if(!x.empty()) f.push_back(x);
  DFrame m = export_merged(S, ex, S.text("gainers_avg_volume", "Over 100K"), f, "-change", log, "gainers screen", failed, asked);
  if(m.rows.empty()) return DFrame();
  gainers_post_filter(m, S);
  m.add_col("Source");
  for(auto &r : m.rows) r["Source"] = "Finviz gainers";
  return m;
}

DFrame afterhours_gainers(const Settings &S, const Exporter &ex, std::vector<std::string> &log, int &failed, int &asked) {
  if(!S.flag("gainers_screen", true)) return DFrame();
  std::vector<std::string> f;
  std::string po = price_over_filter(S.num("gainers_min_price", 0));
  if(!po.empty()) f.push_back(po);
  RawTable raw;
  std::string why;
  if(!export_table(S, ex, "afterhours", S.text("gainers_avg_volume", "Over 100K"), f, "", raw, why, asked)) {
    failed++;
    log.push_back("after-hours gainers: export failed (" + why + ")");
    return DFrame();
  }
  auto col = [&](const std::string &c) {
    auto it = std::find(raw.cols.begin(), raw.cols.end(), c);
    return it == raw.cols.end() ? -1 : static_cast<int>(it - raw.cols.begin());
  };
  int cT = col("Ticker"), cC = col("After-Hours Change"), cP = col("After-Hours Close"), cV = col("After-Hours Volume");
  if(raw.rows.empty() || cC < 0) {
    log.push_back("after-hours gainers: no after-hours data in the export");
    return DFrame();
  }
  std::map<std::string, std::array<double, 3>> ah;
  for(auto &r : raw.rows) {
    std::string t = upper(trim(r[static_cast<size_t>(cT)]));
    if(ah.count(t)) continue;
    auto pv = [&](int c) {   // read_csv's value: a numeric column via pandas_xstrtod, text via float()
      if(c < 0) return NaNv();
      bool num = true;
      for(auto &x : raw.rows) {
        const std::string &y = static_cast<size_t>(c) < x.size() ? x[static_cast<size_t>(c)] : std::string();
        if(!y.empty() && std::isnan(pandas_xstrtod(y))) {
          num = false;
          break;
        }
      }
      const std::string &cell = r[static_cast<size_t>(c)];
      return num ? (cell.empty() ? NaNv() : pandas_xstrtod(cell)) : parse_number(cell);
    };
    ah[t] = {pv(cC), pv(cP), pv(cV)};
  }
  DFrame d = normalize(raw, true);
  for(auto c : {"AH_Change", "AH_Close", "AH_Volume", "Day_Change", "Day_Close"}) d.add_col(c);
  std::vector<OJ> keep;
  double floor = S.num("movers_min_change", 0.02), minvol = S.num("afterhours_min_volume", 0);
  for(auto &r : d.rows) {
    auto it = ah.find(r["Ticker"].get<std::string>());
    double ac = it != ah.end() ? it->second[0] : NaNv(), cl = it != ah.end() ? it->second[1] : NaNv(), av = it != ah.end() ? it->second[2] : NaNv();
    auto nj = [](double v) { return std::isnan(v) ? OJ(nullptr) : OJ(v); };
    r["AH_Change"] = nj(ac);
    r["AH_Close"] = nj(cl);
    r["AH_Volume"] = nj(av);
    r["Day_Change"] = r.contains("Change") ? r["Change"] : OJ(nullptr);
    r["Day_Close"] = r.contains("Price") ? r["Price"] : OJ(nullptr);
    r["Change"] = nj(ac);
    r["Price"] = (cl > 0) ? OJ(cl) : r["Day_Close"];
    if((std::isnan(ac) ? -1 : ac) >= floor && (std::isnan(av) ? 0 : av) >= minvol) keep.push_back(r);
  }
  std::stable_sort(keep.begin(), keep.end(), [](const OJ &a, const OJ &b) { return cnum(a, "Change") > cnum(b, "Change"); });
  d.rows = keep;
  d.add_col("Source");
  for(auto &r : d.rows) r["Source"] = "Finviz after-hours gainers";
  return d;
}

DFrame alpaca_rows(const OJ &scan, const Settings &S) {
  DFrame al;
  al.cols = {"Ticker", "Company", "Price", "Change", "Volume", "Dollar_Volume", "Spread_Pct", "Reference_Close", "Exchange", "Source"};
  if(!scan.is_object() || !scan.contains("seen") || !scan["seen"].is_array()) return al;
  double min_price = S.num("alpaca_gainers_min_price", 0), max_spread = S.num("alpaca_gainers_max_spread_pct", 5);
  double min_dollars = S.num("alpaca_gainers_min_dollar_volume", 0);
  int top = static_cast<int>(S.num("alpaca_gainers_top", 40)), n = 0;
  for(auto &r : scan["seen"]) {
    if(!r.is_object()) continue;
    double px = cnum(r, "Price"), sp = cnum(r, "Spread_Pct");
    if(!(px > 0) || px < min_price || (!std::isnan(sp) && sp > max_spread)) continue;   // the run's own floors (alpaca_gainers.movers)
    if(n++ >= top) break;
    double dollars = cnum(r, "Dollar_Volume");
    if(!(dollars >= min_dollars)) continue;
    OJ o = OJ::object();
    for(auto &c : al.cols) {
      auto it = r.find(c);
      o[c] = it == r.end() ? OJ(nullptr) : *it;
    }
    if(!o["Source"].is_string()) o["Source"] = "Alpaca SIP gainers";
    al.rows.push_back(o);
  }
  return al;
}

DFrame yahoo_gainers(const std::vector<OJ> &quotes, const Settings &S) {
  DFrame g;
  g.cols = {"Ticker", "Company", "Price", "Change", "Volume", "Market_Cap", "Source"};
  double floor = S.num("movers_min_change", 0.02), min_price = S.num("gainers_min_price", 0);
  for(auto &q : quotes) {
    std::string t = q.contains("symbol") && q["symbol"].is_string() ? q["symbol"].get<std::string>() : "";
    double px = cnum(q, "regularMarketPrice"), ch = cnum(q, "regularMarketChangePercent") / 100;
    if(t.empty() || !(px > 0) || (min_price > 0 && !(px > min_price)) || !(ch >= floor)) continue;
    OJ r = OJ::object();
    r["Ticker"] = upper(t);
    std::string co = cstr(q, "longName");
    r["Company"] = co.empty() ? (cstr(q, "shortName").empty() ? OJ(nullptr) : OJ(cstr(q, "shortName"))) : OJ(co);
    r["Price"] = px;
    r["Change"] = ch;
    double v = cnum(q, "regularMarketVolume"), mc = cnum(q, "marketCap");
    r["Volume"] = std::isnan(v) ? OJ(nullptr) : OJ(v);
    r["Market_Cap"] = std::isnan(mc) ? OJ(nullptr) : OJ(mc);
    r["Source"] = "Yahoo day_gainers";
    g.rows.push_back(r);
  }
  std::stable_sort(g.rows.begin(), g.rows.end(), [](const OJ &a, const OJ &b) { return cnum(a, "Change") > cnum(b, "Change"); });
  return g;
}

DFrame merge_alpaca(DFrame fv, const DFrame &al) {
  if(al.rows.empty()) return fv;
  if(fv.rows.empty()) return al;
  std::map<std::string, double> ach;
  for(auto &r : al.rows) ach[cstr(r, "Ticker")] = cnum(r, "Change");
  std::set<std::string> have;
  for(auto &r : fv.rows) {
    std::string t = cstr(r, "Ticker");
    have.insert(t);
    if(ach.count(t) && fv.has("Change")) {
      double c = cnum(r, "Change");
      r["Change"] = std::max(std::isnan(c) ? -1.0 : c, ach[t]);
    }
  }
  for(auto &c : al.cols) fv.add_col(c);
  for(auto &r : al.rows)
    if(!have.count(cstr(r, "Ticker"))) fv.rows.push_back(r);
  return fv;
}

DFrame prescreen(DFrame df, const Settings &S) {
  df.add_col("Pre_Score");
  if(df.rows.empty()) return df;
  bool has_avg = false, has_vol = false;
  for(auto &r : df.rows) {
    if(!std::isnan(cnum(r, "Avg_Volume"))) has_avg = true;
    if(!std::isnan(cnum(r, "Volume"))) has_vol = true;
  }
  std::string vol_col = (df.has("Avg_Volume") && has_avg) ? "Avg_Volume" : (df.has("Volume") && has_vol) ? "Volume" : "";
  std::vector<OJ> keep;
  double min_price = S.num("min_price", 0), mover_price = S.num("movers_min_price", 0), max_price = S.num("max_price", 0);
  for(auto &r : df.rows) {
    bool mover = df.has("Source") && lower(cstr(r, "Source")).find("movers") != std::string::npos;
    if(df.has("Price")) {
      double p = cnum(r, "Price");
      if(!(p > 0) || p < (mover ? mover_price : min_price)) continue;   // no price (or <= 0): bad data
      if(max_price > 0 && (std::isnan(p) ? INFINITY : p) > max_price) continue;
    }
    if(!vol_col.empty()) {
      double v = cnum(r, vol_col);
      if(!((std::isnan(v) ? 0 : v) >= S.num("min_avg_volume", 1e6) || mover)) continue;
    }
    if(!S.flag("include_etfs", false) && df.has("Industry") && lower(cstr(r, "Industry")).find("exchange traded fund") != std::string::npos) continue;
    keep.push_back(r);
  }
  auto clip = [](double x, double lo, double hi) { return std::isnan(x) ? x : std::max(lo, std::min(hi, x)); };
  auto z = [](double x) { return std::isnan(x) ? 0.0 : x; };
  for(auto &r : keep) {
    double rv = cnum(r, "Rel_Volume");
    if(std::isnan(rv)) rv = cnum(r, "Volume") / cnum(r, "Avg_Volume");
    double atr = cnum(r, "ATR") / cnum(r, "Price");
    double parts = 40 * z(clip(rv, 0, 5) / 5) + 30 * z(clip(std::fabs(cnum(r, "Change")), 0, .15) / .15);
    parts = parts + 15 * z(clip(std::fabs(cnum(r, "Gap")), 0, .10) / .10);
    parts = parts + 15 * z(clip(atr, 0, .10) / .10);
    r["Pre_Score"] = std::nearbyint(parts * 10.0) / 10.0;   // numpy round(x, 1)
  }
  std::stable_sort(keep.begin(), keep.end(), [](const OJ &a, const OJ &b) {
    double x = cnum(a, "Pre_Score"), y = cnum(b, "Pre_Score");
    if(x != y) return x > y;
    return cstr(a, "Ticker") < cstr(b, "Ticker");
  });
  df.rows = keep;
  return df;
}

std::pair<std::string, std::string> frame_csv(const DFrame &f) {
  auto t = pandas::make_table<OJ>(f.rows, f.cols);
  OJ dt = OJ::object();
  for(auto &c : t.cols)
    dt[c.name] = c.dtype == pandas::DType::Float ? "float64" : c.dtype == pandas::DType::Int ? "int64" : c.dtype == pandas::DType::Bool ? "bool" : "object";
  std::string csv = f.rows.empty() && f.cols.empty() ? std::string("\n") : pandas::to_csv(t);
  return {csv, dt.dump() + "\n"};
}

}  // namespace osa::market::screens
