// SPDX-License-Identifier: GPL-3.0-or-later
#include "market_quotes.h"

#include <fcntl.h>
#include <unistd.h>

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <filesystem>
#include <set>

#include "calendar.h"
#include "json_io.h"
#include "market_bars.h"
#include "market_json.h"
#include "sources/sources.h"

namespace osa::market {

std::vector<std::vector<std::string>> csv_rows(const std::string &text);   // market_feed.cpp

namespace {
namespace fs = std::filesystem;

std::string trim(const std::string &s) {
  size_t a = 0, b = s.size();
  while(a < b && std::isspace(static_cast<unsigned char>(s[a]))) a++;
  while(b > a && std::isspace(static_cast<unsigned char>(s[b - 1]))) b--;
  return s.substr(a, b - a);
}
std::string upper(std::string s) {
  for(auto &c : s) c = static_cast<char>(std::toupper(static_cast<unsigned char>(c)));
  return s;
}
// pandas read_csv's default missing values
bool default_na(const std::string &s) {
  static const std::set<std::string> na = {"", "#N/A", "#N/A N/A", "#NA", "-1.#IND", "-1.#QNAN", "-NaN", "-nan", "1.#IND", "1.#QNAN",
                                           "<NA>", "N/A", "NA", "NULL", "NaN", "None", "n/a", "nan", "null"};
  return na.count(s) > 0;
}
bool keep_na(const std::string &s) { return s.empty(); }   // keep_default_na=False, na_values=['']

// Python float(text)
bool py_float(const std::string &text, double &out) {
  std::string s = trim(text);
  if(s.empty()) return false;
  std::string l = s;
  for(auto &c : l) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
  std::string b = (l[0] == '+' || l[0] == '-') ? l.substr(1) : l;
  double sign = l[0] == '-' ? -1.0 : 1.0;
  if(b == "nan") { out = std::nan(""); return true; }
  if(b == "inf" || b == "infinity") { out = sign * HUGE_VAL; return true; }
  for(char c : b)
    if(!(std::isdigit(static_cast<unsigned char>(c)) || c == '.' || c == 'e' || c == '+' || c == '-')) return false;
  char *end = nullptr;
  out = std::strtod(s.c_str(), &end);
  return end != s.c_str() && *end == 0;
}

struct Table {
  std::vector<std::string> cols;
  std::vector<std::vector<std::string>> rows;
  int col(const std::string &c) const {
    auto it = std::find(cols.begin(), cols.end(), c);
    return it == cols.end() ? -1 : static_cast<int>(it - cols.begin());
  }
  std::string cell(size_t r, int c) const { return c >= 0 && static_cast<size_t>(c) < rows[r].size() ? rows[r][static_cast<size_t>(c)] : ""; }
};

bool numeric_column(const Table &t, int c, bool (*is_na)(const std::string &)) {
  for(size_t r = 0; r < t.rows.size(); r++) {
    std::string v = t.cell(r, c);
    if(is_na(v)) continue;
    if(std::isnan(pandas_xstrtod(v))) return false;
  }
  return true;
}

// Python round(x, 4): the correctly rounded decimal
double round4(double x) {
  if(!std::isfinite(x)) return x;
  char b[64];
  std::snprintf(b, sizeof(b), "%.4f", x);
  return std::strtod(b, nullptr);
}
std::string fmt2(double x) {
  char b[64];
  std::snprintf(b, sizeof(b), "%.2f", x);
  return b;
}
std::string csv_field(const std::string &s) {   // the csv module's QUOTE_MINIMAL
  if(s.find_first_of(",\"\r\n") == std::string::npos) return s;
  std::string o = "\"";
  for(char c : s) {
    if(c == '"') o += '"';
    o += c;
  }
  return o + "\"";
}

struct Row {
  std::string ticker;
  double price, volume;
};

// one exchange's export: false = gave up (a body that is not a table is not asked again)
bool export_one(news::Fetcher &f, const std::string &exchange, const std::string &filters, int retries, Table &out, int &requests,
                std::string &why) {
  news::Request r = sources::table_request(111, filters, "", "");
  for(int attempt = 1; attempt <= retries + 1; attempt++) {
    news::Response resp = f.get(r);
    requests++;
    if(resp.status != 200) {
      why = exchange + ": " + (resp.status ? "HTTP " + std::to_string(resp.status) : resp.error);
      if(resp.status == 0 && resp.error == "no recorded answer") return false;
      continue;
    }
    out = Table();
    if(trim(resp.body).empty()) {   // an empty body is an empty table
      out.cols = {"Ticker"};
      return true;
    }
    auto rows = csv_rows(resp.body);
    if(rows.empty() || std::find(rows[0].begin(), rows[0].end(), "Ticker") == rows[0].end()) {
      why = exchange + ": no table in the export (check the token, subscription or filters)";
      return false;
    }
    out.cols = rows[0];
    out.rows.assign(rows.begin() + 1, rows.end());
    for(auto &x : out.rows)
      if(x.size() > out.cols.size()) {
        why = exchange + ": the export is not a CSV table (a row has more fields than the header)";
        return false;
      }
    return true;
  }
  return false;
}

// every exchange or none (an exchange that gave up fails the table)
bool export_table(news::Fetcher &f, const QuotesConfig &cfg, const std::string &price_filter, std::vector<Row> &rows, int &requests,
                  std::string &why, const std::function<void()> &pause) {
  rows.clear();
  bool first = true;
  for(const char *ex : {"NASDAQ", "NYSE", "AMEX"}) {
    if(!first && pause) pause();
    first = false;
    std::string filters = sources::exchange_filter(ex);
    if(!cfg.avg_volume_filter.empty()) filters += "," + cfg.avg_volume_filter;
    filters += ",geo_usa";
    if(!price_filter.empty()) filters += "," + price_filter;
    Table t;
    if(!export_one(f, ex, filters, cfg.retries, t, requests, why)) return false;
    int tc = t.col("Ticker"), pc = t.col("Price"), vc = t.col("Volume");
    bool pn = pc >= 0 && numeric_column(t, pc, keep_na), vn = vc >= 0 && numeric_column(t, vc, keep_na);
    auto number = [](const std::string &v, bool numeric) {
      if(trim(v).empty()) return std::nan("");
      return numeric ? pandas_xstrtod(v) : parse_number(v);
    };
    for(size_t r = 0; r < t.rows.size(); r++) {
      std::string tk = t.cell(r, tc);
      rows.push_back({upper(tk.empty() ? std::string("nan") : tk), pc >= 0 ? number(t.cell(r, pc), pn) : std::nan(""),
                      vc >= 0 ? number(t.cell(r, vc), vn) : std::nan("")});
    }
  }
  return true;
}

void prune(const std::string &dir, int keep) {
  std::vector<std::string> files;
  std::error_code ec;
  for(const auto &e : fs::directory_iterator(dir, ec)) {
    std::string n = e.path().filename().string();
    if(n.size() >= 4 && n.compare(n.size() - 4, 4, ".csv") == 0) files.push_back(e.path().string());
  }
  std::sort(files.begin(), files.end());
  if(keep <= 0) return;
  for(size_t i = 0; i + static_cast<size_t>(keep) < files.size(); i++) fs::remove(files[i], ec);
}
}  // namespace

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
  if(*p == '-') { neg = true; p++; }
  else if(*p == '+') p++;
  double number = 0;
  int exponent = 0, digits = 0, decimals = 0;
  const int max_digits = 17;
  while(*p >= '0' && *p <= '9') {
    if(digits < max_digits) { number = number * 10. + (*p - '0'); digits++; }
    else exponent++;
    p++;
  }
  if(*p == '.') {
    p++;
    while(digits < max_digits && *p >= '0' && *p <= '9') { number = number * 10. + (*p - '0'); p++; digits++; decimals++; }
    if(digits >= max_digits)
      while(*p >= '0' && *p <= '9') p++;
    exponent -= decimals;
  }
  if(digits == 0) return std::nan("");
  if(neg) number = -number;
  if(*p == 'e' || *p == 'E') {
    p++;
    bool en = false;
    if(*p == '-') { en = true; p++; }
    else if(*p == '+') p++;
    if(!(*p >= '0' && *p <= '9')) return std::nan("");
    int n = 0;
    while(*p >= '0' && *p <= '9') { n = n * 10 + (*p - '0'); p++; }
    exponent += en ? -n : n;
  }
  while(*p == ' ' || *p == '\t') p++;
  if(*p) return std::nan("");
  if(exponent > 308) return neg ? -HUGE_VAL : HUGE_VAL;
  if(exponent > 0) number *= e[exponent];
  else if(exponent < -308) {
    if(exponent < -616) number = 0.;
    else { number /= e[-308 - exponent]; number /= e[308]; }
  } else if(exponent < 0) number /= e[-exponent];
  return number;
}

double parse_number(const std::string &text) {
  std::string t = trim(text), o;
  for(char c : t)
    if(c != ',' && c != '$') o += c;
  if(o.empty() || o == "-" || o == "--" || o == "N/A" || o == "NA" || o == "nan" || o == "NaN" || o == "None") return std::nan("");
  double scale = 1.0;
  if(o.back() == '%') { o.pop_back(); scale = 0.01; }
  else if(o.back() == 'K' || o.back() == 'M' || o.back() == 'B' || o.back() == 'T') {
    scale = o.back() == 'K' ? 1e3 : o.back() == 'M' ? 1e6 : o.back() == 'B' ? 1e9 : 1e12;
    o.pop_back();
  }
  char *end = nullptr;
  double v = std::strtod(o.c_str(), &end);
  if(end == o.c_str() || *end) return std::nan("");
  return v * scale;
}

std::string market_iso(Ts now, long usec) {
  cal::EtTime et = cal::to_et(now);
  char b[64];
  std::snprintf(b, sizeof(b), "%sT%02d:%02d:%02d", cal::iso(et.date).c_str(), et.minute / 60, et.minute % 60, et.second);
  std::string s = b;
  if(usec) {
    std::snprintf(b, sizeof(b), ".%06ld", usec);
    s += b;
  }
  long off = cal::et_offset(now) / 60;
  std::snprintf(b, sizeof(b), "%c%02ld:%02ld", off < 0 ? '-' : '+', std::labs(off) / 60, std::labs(off) % 60);
  return s + b;
}

std::vector<Pick> read_picks(const std::string &reports, const std::string &day) {
  std::vector<Pick> out;
  std::set<std::string> seen;
  for(const char *name : {"sip_daytrade_top10.csv", "sip_daytrade_top10_pre.csv", "sip_daytrade_top10_regular.csv", "sip_daytrade_top10_post.csv"}) {
    std::string text;
    if(!read_text(reports + "/" + name, text)) continue;
    auto rows = csv_rows(text);
    if(rows.empty()) continue;   // pandas EmptyDataError: skipped
    Table t;
    t.cols = rows[0];
    t.rows.assign(rows.begin() + 1, rows.end());
    bool bad = false;            // pandas ParserError: the file is skipped
    for(auto &r : t.rows) bad = bad || r.size() > t.cols.size();
    if(bad) continue;
    int tc = t.col("Ticker");
    if(tc < 0) continue;
    if(std::string(name) != "sip_daytrade_top10.csv") {
      int sc = t.col("Session_Day");
      bool today = false;
      for(size_t r = 0; sc >= 0 && r < t.rows.size() && !today; r++) {
        std::string v = t.cell(r, sc);
        if(default_na(v)) v = "nan";
        today = v.substr(0, 10) == day;
      }
      if(!today) continue;       // a session list of an earlier day
    }
    int pc = -1;
    for(const char *c : {"Reference_Price", "Intraday_Last", "Close"})
      if((pc = t.col(c)) >= 0) break;
    bool pnum = pc >= 0 && numeric_column(t, pc, default_na);
    for(size_t r = 0; r < t.rows.size(); r++) {
      std::string tv = t.cell(r, tc);
      Pick p;
      p.ticker = upper(trim(default_na(tv) ? std::string("nan") : tv));
      if(pc >= 0) {
        std::string v = t.cell(r, pc);
        if(!default_na(v)) {
          double x;
          if(pnum) { p.price = pandas_xstrtod(v); p.has_price = true; }
          else if(py_float(v, x)) { p.price = x; p.has_price = true; }
        }
      }
      if(!p.ticker.empty() && seen.insert(p.ticker).second) out.push_back(p);
    }
  }
  return out;
}

QuotesReport quotes_poll(news::Fetcher &f, const QuotesConfig &cfg, const std::string &in_root, const std::string &out_root, Ts now,
                         long usec, const std::function<void()> &pause) {
  QuotesReport rep;
  std::string day = cal::iso(cal::to_et(now).date);
  auto top = read_picks(in_root + "/screeners/sip/reports", day);
  rep.picks = static_cast<int>(top.size());
  if(top.empty()) {
    rep.note = "no day trade top 10 on file yet, nothing to poll";
    return rep;
  }
  std::set<std::string> tickers;
  for(auto &p : top) tickers.insert(p.ticker);
  bool band = false;
  double lo = 0, hi = 0;
  for(auto &p : top) {
    if(!p.has_price || p.price == 0.0) continue;   // the truthy prices
    if(!band) { lo = hi = p.price; band = true; }
    else { lo = std::min(lo, p.price); hi = std::max(hi, p.price); }
  }
  std::vector<Row> df;
  bool have = false;
  std::string why;
  if(band) {
    std::string pf = "sh_price_" + fmt2(std::max(0.01, lo * (1 - cfg.band_pad))) + "to" + fmt2(hi * (1 + cfg.band_pad));
    if(export_table(f, cfg, pf, df, rep.requests, why, pause)) have = true;
    else rep.note = "narrowed download failed (" + why + "); the broad table next";
  }
  std::set<std::string> got;
  if(have)
    for(auto &r : df) got.insert(r.ticker);
  bool missing = false;
  for(auto &t : tickers)
    if(!got.count(t)) { missing = true; break; }
  if(missing) {
    std::vector<Row> broad;
    if(export_table(f, cfg, "", broad, rep.requests, why, pause)) {
      df.swap(broad);
      have = true;
    } else {
      rep.note = "broad download failed: " + why;
    }
  }
  if(!have || df.empty()) return rep;
  std::string stamp = market_iso(now, usec), body;
  std::set<std::string> wrote;
  for(auto &r : df) {
    if(!tickers.count(r.ticker)) continue;
    if(r.price == r.price && r.price > 0) {
      double vol = r.volume != r.volume ? 0.0 : r.volume;
      body += stamp + "," + csv_field(r.ticker) + "," + py_repr(round4(r.price)) + "," + py_repr(vol) + "\n";
      wrote.insert(r.ticker);
      rep.wrote++;
    }
  }
  if(!rep.wrote) {
    rep.note = "none of the top 10 were in the table";
    return rep;
  }
  std::string dir = out_root + "/screeners/sip/quotes", path = dir + "/" + day + ".csv";
  std::error_code ec;
  fs::create_directories(dir, ec);
  bool header = !fs::exists(path, ec);
  std::string all = (header ? std::string("Time,Ticker,Price,Volume\n") : std::string()) + body;
  int fd = ::open(path.c_str(), O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0644);
  bool ok = fd >= 0 && ::write(fd, all.data(), all.size()) == static_cast<ssize_t>(all.size());
  if(fd >= 0) ok = ::close(fd) == 0 && ok;
  if(!ok) {
    rep.rc = 3;
    rep.note = "the append to " + path + " failed";
    return rep;
  }
  prune(dir, cfg.keep_days);
  for(auto &t : tickers)
    if(!wrote.count(t)) rep.missing += (rep.missing.empty() ? "" : ", ") + t;
  char hm[32];
  cal::EtTime et = cal::to_et(now);
  std::snprintf(hm, sizeof(hm), "%02d:%02d", et.minute / 60, et.minute % 60);
  rep.note = "wrote " + std::to_string(rep.wrote) + " of " + std::to_string(tickers.size()) + " top-10 ticks at " + hm;
  return rep;
}

}  // namespace osa::market
