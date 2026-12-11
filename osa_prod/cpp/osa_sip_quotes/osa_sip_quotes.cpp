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
// osa_sip_quotes: the SIP quote poller in C++, the production twin of
// quotes.poll (python/osa_sip/osa_sip/quotes.py, which stays the
// development version and the reference; osa_sip_quote_poller.py is its
// command line).
//
//   osa_sip_quotes [--data-dir DIR] [--log-level L] [--now ISO]
//                  [--tables DIR] [--save-tables DIR]
//
// Every 5 minutes (automate/osa_sip_quote_poller.sh, switch quotes.<core>
// = cpp): the day trade top 10 and today's session list picks
// (screeners/sip/reports/sip_daytrade_top10[_pre|_regular|_post].csv), a
// Finviz Elite overview export narrowed to their price band (a broad
// export when the band misses one), one tick per pick appended to
// screeners/sip/quotes/<day>.csv (Time, Ticker, Price, Volume) exactly as
// pandas to_csv appends it, then the store pruned to 15 days.
//
//   --now ISO          the poll's time (naive, US Eastern), default now
//   --tables DIR       recorded exports instead of Finviz: <band|broad>_
//                      <NASDAQ|NYSE|AMEX>.csv (a missing file = that
//                      exchange failed); no token needed
//   --save-tables DIR  also write each export body that answered there
//                      (the live check replays them through Python)
//
// The token: FINVIZ_AUTH_TOKEN from the environment only (osa_keys.sh),
// in the export URL's auth parameter as Finviz requires; never printed,
// redacted from every error. Log lines on stderr (the wrapper appends them
// to the run log). Exit 0 = done (ticks written, or nothing to write as
// quotes.poll returns 0: no picks, no token, no answer); 1 = a C++ error
// before anything was written (the wrapper then runs the Python poller);
// 3 = the append itself failed (no fallback: nothing more to fetch for);
// 64 = usage.
// ----------------------------------------------------------- //
#include <dirent.h>
#include <sys/stat.h>
#include <sys/time.h>
#include <unistd.h>

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <ctime>
#include <fstream>
#include <iostream>
#include <set>
#include <sstream>
#include <string>
#include <vector>

#include "finviz.h"
#include "sip_run_csv.h"

// Python round(x, 4): the correctly rounded decimal (glibc printf rounds exactly)
double osacore_round4(double x) {
  if(!std::isfinite(x)) return x;
  char b[64];
  snprintf(b, sizeof(b), "%.4f", x);
  return strtod(b, nullptr);
}

namespace {

using osafetch::trim;

int g_level = 20;                                   // logging: DEBUG 10, INFO 20, WARNING 30, ERROR 40

void logline(int level, const std::string &msg) {
  if(level < g_level) return;
  time_t t = time(nullptr);
  struct tm lt;
  localtime_r(&t, &lt);
  char ts[32];
  strftime(ts, sizeof(ts), "%Y-%m-%d %H:%M:%S", &lt);
  const char *name = level >= 40 ? "ERROR" : level >= 30 ? "WARNING" : level >= 20 ? "INFO" : "DEBUG";
  fprintf(stderr, "%s %-7s [osa_sip.quotes] %s\n", ts, name, msg.c_str());
}

bool read_text(const std::string &path, std::string &out) {
  std::ifstream f(path, std::ios::binary);
  if(!f) return false;
  std::stringstream ss;
  ss << f.rdbuf();
  out = ss.str();
  return true;
}

bool exists(const std::string &p) { struct stat st; return stat(p.c_str(), &st) == 0; }

void mkdirs(const std::string &p) {
  std::error_code ec;
  std::filesystem::create_directories(p, ec);
}

// pandas read_csv's default missing values (keep_default_na=True)
bool default_na(const std::string &s) {
  static const std::set<std::string> na = {"", "#N/A", "#N/A N/A", "#NA", "-1.#IND", "-1.#QNAN", "-NaN", "-nan",
                                           "1.#IND", "1.#QNAN", "<NA>", "N/A", "NA", "NULL", "NaN", "None", "n/a",
                                           "nan", "null"};
  return na.count(s) > 0;
}

// Python float(text): surrounding whitespace allowed, nan / inf words; false when it raises ValueError
bool py_float(const std::string &text, double &out) {
  std::string s = trim(text);
  if(s.empty()) return false;
  std::string l = s;
  for(auto &c : l) c = (char)std::tolower((unsigned char)c);
  std::string b = (l[0] == '+' || l[0] == '-') ? l.substr(1) : l;
  double sign = l[0] == '-' ? -1.0 : 1.0;
  if(b == "nan") { out = std::nan(""); return true; }
  if(b == "inf" || b == "infinity") { out = sign * HUGE_VAL; return true; }
  for(char c : b) if(!(std::isdigit((unsigned char)c) || c == '.' || c == 'e' || c == '+' || c == '-')) return false;
  char *end = nullptr;
  out = std::strtod(s.c_str(), &end);
  return end != s.c_str() && *end == 0;
}

// A CSV as pandas.read_csv holds it, enough for what the poller reads: the header, the rows as text, and per column
// whether pandas parsed it as numbers (every non-missing cell a number: pandas' float parser) or kept text
struct Frame {
  std::vector<std::string> cols;
  std::vector<std::vector<std::string>> rows;
  int col(const std::string &c) const {
    auto it = std::find(cols.begin(), cols.end(), c);
    return it == cols.end() ? -1 : (int)(it - cols.begin());
  }
  std::string cell(size_t r, int c) const { return c >= 0 && (size_t)c < rows[r].size() ? rows[r][(size_t)c] : ""; }
};

bool numeric_column(const Frame &f, int c, bool (*is_na)(const std::string &)) {
  for(size_t r = 0; r < f.rows.size(); r++) {
    std::string v = f.cell(r, c);
    if(is_na(v)) continue;
    if(std::isnan(osafetch::pandas_xstrtod(v))) return false;
  }
  return true;
}

// ------------------------------------------------------------------ quotes.read_top10
struct Pick { std::string ticker; bool has_price; double price; };

std::string iso_day(const struct tm &t) {
  char b[16];
  snprintf(b, sizeof(b), "%04d-%02d-%02d", t.tm_year + 1900, t.tm_mon + 1, t.tm_mday);
  return b;
}

std::string upper(std::string s) { for(auto &c : s) c = (char)std::toupper((unsigned char)c); return s; }

std::vector<Pick> read_top10(const std::string &reports, const std::string &day) {
  std::vector<Pick> out;
  std::set<std::string> seen;
  for(const char *name : {"sip_daytrade_top10.csv", "sip_daytrade_top10_pre.csv", "sip_daytrade_top10_regular.csv",
                          "sip_daytrade_top10_post.csv"}) {
    std::string path = reports + "/" + name, text;
    if(!exists(path) || !read_text(path, text)) continue;
    auto rows = osafetch::csv_rows(text);
    if(rows.empty()) continue;                       // pandas EmptyDataError: skipped
    Frame f;
    f.cols = rows[0];
    f.rows.assign(rows.begin() + 1, rows.end());
    bool bad = false;                                // pandas ParserError: read_top10 skips the file
    for(auto &r : f.rows) bad = bad || r.size() > f.cols.size();
    if(bad) continue;
    int tc = f.col("Ticker");
    if(tc < 0) continue;
    if(std::string(name) != "sip_daytrade_top10.csv") {
      int sc = f.col("Session_Day");
      bool today = false;
      for(size_t r = 0; sc >= 0 && r < f.rows.size() && !today; r++) {
        std::string v = f.cell(r, sc);
        if(default_na(v)) v = "nan";
        today = v.substr(0, 10) == day;
      }
      if(!today) continue;                           // a session list from an earlier day
    }
    int pc = -1;
    for(const char *c : {"Reference_Price", "Intraday_Last", "Close"}) if((pc = f.col(c)) >= 0) break;
    bool pnum = pc >= 0 && numeric_column(f, pc, default_na);
    for(size_t r = 0; r < f.rows.size(); r++) {
      std::string tv = f.cell(r, tc);
      std::string ticker = upper(trim(default_na(tv) ? std::string("nan") : tv));
      Pick p{ticker, false, 0.0};
      if(pc >= 0) {
        std::string v = f.cell(r, pc);
        if(!default_na(v)) {
          double x;
          if(pnum) { p.price = osafetch::pandas_xstrtod(v); p.has_price = true; }
          else if(py_float(v, x)) { p.price = x; p.has_price = true; }
        }
      }
      if(!ticker.empty() && !seen.count(ticker)) {
        seen.insert(ticker);
        out.push_back(p);
      }
    }
  }
  return out;
}

// ------------------------------------------------------------------ the Finviz export (client.export_table)
struct Source {
  std::string auth, tables_dir, save_dir;
  bool replay() const { return !tables_dir.empty(); }
};

struct NoTable : osafetch::FetchError { using osafetch::FetchError::FetchError; };

// client._fetch_csv: an empty body is an empty table; a body without a Ticker header is not a table (not retried)
Frame parse_export(const std::string &body) {
  Frame f;
  if(trim(body).empty()) { f.cols = {"Ticker"}; return f; }
  auto rows = osafetch::csv_rows(body);
  if(rows.empty() || std::find(rows[0].begin(), rows[0].end(), "Ticker") == rows[0].end())
    throw NoTable("no table in the export (check the auth token, subscription or filters)");
  f.cols = rows[0];
  f.rows.assign(rows.begin() + 1, rows.end());
  for(auto &r : f.rows)                              // pandas ParserError ("Expected N fields ... saw M")
    if(r.size() > f.cols.size()) throw NoTable("export is not a CSV table (a row has more fields than the header)");
  return f;
}

// One exchange (client.export_one): nullptr-like `ok=false` when it gives up
bool export_one(const Source &src, const std::string &kind, const std::string &ex, const std::vector<std::string> &extra,
                Frame &out) {
  if(src.replay()) {
    std::string text;
    if(!read_text(src.tables_dir + "/" + kind + "_" + ex + ".csv", text)) {
      logline(30, "Finviz Elite overview " + ex + " failed (not retried): no recorded table");
      return false;
    }
    try { out = parse_export(text); } catch(const NoTable &e) {
      logline(30, "Finviz Elite overview " + ex + " failed (not retried): " + e.what());
      return false;
    }
    logline(10, "Finviz Elite overview " + ex + ": " + std::to_string(out.rows.size()) + " rows (recorded)");
    return true;
  }
  std::string url = osafetch::export_url("overview", ex, src.auth, "Over 2M", extra, "", "usa");
  double wait = 60.0;
  const int retries = 3;
  for(int attempt = 1; attempt <= retries + 1; attempt++) {
    try {
      logline(10, "Finviz Elite overview " + ex + " (attempt " + std::to_string(attempt) + ")");
      std::string body = osafetch::http_get(url, {"User-Agent: OSA market data (Finviz Elite export)"}, 60.0, {src.auth});
      if(!src.save_dir.empty()) {
        mkdirs(src.save_dir);
        osafetch::atomic_write_file(src.save_dir + "/" + kind + "_" + ex + ".csv", body);
      }
      out = parse_export(body);
      logline(10, "Finviz Elite overview " + ex + ": " + std::to_string(out.rows.size()) + " rows");
      return true;
    } catch(const NoTable &e) {
      logline(30, "Finviz Elite overview " + ex + " failed (not retried): " + e.what());
      return false;
    } catch(const std::exception &e) {
      logline(30, "Finviz Elite overview " + ex + " failed: " + osafetch::redact(e.what(), {src.auth}));
      if(attempt > retries) return false;
      std::this_thread::sleep_for(std::chrono::milliseconds((long)(wait * 1000)));
      wait *= 2;
    }
  }
  return false;
}

// A tick candidate of the concatenated table: the Ticker as pandas holds it (astype(str).str.upper()) and the Price /
// Volume as parse_number reads the cell pandas parsed
struct Row { std::string ticker; double price, volume; };

double cell_number(const std::string &v, bool numeric) {
  if(trim(v).empty()) return osafetch::NaNv();              // na_values=['']
  return numeric ? osafetch::pandas_xstrtod(v) : osafetch::parse_number(v);
}

bool keep_na(const std::string &s) { return s.empty(); }   // read_csv(keep_default_na=False, na_values=[''])

// client.export_table: every exchange or none (an exchange that gave up fails the table)
bool export_table(const Source &src, const std::string &kind, const std::vector<std::string> &extra,
                  std::vector<Row> &rows, std::string &why) {
  if(src.auth.empty() && !src.replay()) { why = "no Finviz Elite auth token (set FINVIZ_AUTH_TOKEN)"; return false; }
  rows.clear();
  bool first = true;
  for(const char *ex : {"NASDAQ", "NYSE", "AMEX"}) {
    if(!first && !src.replay()) std::this_thread::sleep_for(std::chrono::milliseconds(2000));   // settings.finviz_sleep
    first = false;
    Frame f;
    if(!export_one(src, kind, ex, extra, f)) { why = std::string("overview table: ") + ex + " could not be downloaded"; return false; }
    int tc = f.col("Ticker"), pc = f.col("Price"), vc = f.col("Volume");
    bool pn = pc >= 0 && numeric_column(f, pc, keep_na), vn = vc >= 0 && numeric_column(f, vc, keep_na);
    for(size_t r = 0; r < f.rows.size(); r++) {
      std::string t = f.cell(r, tc);
      rows.push_back({upper(t.empty() ? std::string("nan") : t), pc >= 0 ? cell_number(f.cell(r, pc), pn) : osafetch::NaNv(),
                      vc >= 0 ? cell_number(f.cell(r, vc), vn) : osafetch::NaNv()});
    }
  }
  return true;
}

// ------------------------------------------------------------------ the store
std::string csv_field(const std::string &s) {                 // the csv module's QUOTE_MINIMAL
  if(s.find_first_of(",\"\r\n") == std::string::npos) return s;
  std::string o = "\"";
  for(char c : s) { if(c == '"') o += '"'; o += c; }
  return o + "\"";
}

void prune(const std::string &dir, int keep) {
  std::vector<std::string> files;
  if(DIR *d = opendir(dir.c_str())) {
    while(struct dirent *e = readdir(d)) {
      std::string n = e->d_name;
      if(n == "." || n == "..") continue;
      if(n.size() >= 4 && n.compare(n.size() - 4, 4, ".csv") == 0) files.push_back(dir + "/" + n);
    }
    closedir(d);
  }
  std::sort(files.begin(), files.end());
  if(keep <= 0) return;
  for(size_t i = 0; i + (size_t)keep < files.size(); i++) ::unlink(files[i].c_str());
}

// pd.Timestamp(now).tz_localize('America/New_York').isoformat()
std::string market_iso(const struct tm &lt, long usec) {
  char b[64];
  strftime(b, sizeof(b), "%Y-%m-%dT%H:%M:%S", &lt);
  std::string s = b;
  if(usec) { snprintf(b, sizeof(b), ".%06ld", usec); s += b; }
  long off = lt.tm_gmtoff / 60;
  snprintf(b, sizeof(b), "%c%02ld:%02ld", off < 0 ? '-' : '+', std::labs(off) / 60, std::labs(off) % 60);
  return s + b;
}

bool parse_now(const std::string &s, struct tm &lt, long &usec) {
  int Y, M, D, h, m, sec;
  char frac[16] = {0};
  int n = sscanf(s.c_str(), "%d-%d-%dT%d:%d:%d.%9[0-9]", &Y, &M, &D, &h, &m, &sec, frac);
  if(n < 6) { n = sscanf(s.c_str(), "%d-%d-%d %d:%d:%d.%9[0-9]", &Y, &M, &D, &h, &m, &sec, frac); if(n < 6) return false; }
  struct tm t{};
  t.tm_year = Y - 1900; t.tm_mon = M - 1; t.tm_mday = D; t.tm_hour = h; t.tm_min = m; t.tm_sec = sec; t.tm_isdst = -1;
  time_t x = mktime(&t);
  if(x == (time_t)-1) return false;
  localtime_r(&x, &lt);
  std::string f = frac;
  while(f.size() < 6) f += '0';
  usec = n == 7 ? std::stol(f.substr(0, 6)) : 0;
  return true;
}

std::string fmt2(double x) { char b[64]; snprintf(b, sizeof(b), "%.2f", x); return b; }

int poll(const std::string &root, const struct tm &lt, long usec, const Source &src) {
  const std::string reports = root + "/screeners/sip/reports", quotes = root + "/screeners/sip/quotes";
  auto top = read_top10(reports, iso_day(lt));
  if(top.empty()) { logline(20, "quote poll: no day trade top 10 on file yet, nothing to poll"); return 0; }
  std::set<std::string> tickers;
  for(auto &p : top) tickers.insert(p.ticker);
  if(src.auth.empty() && !src.replay()) { logline(30, "quote poll: no Finviz Elite token (FINVIZ_AUTH_TOKEN); cannot poll"); return 0; }

  // price_band: the prices that are truthy (not None, not 0.0)
  bool band = false;
  double lo = 0, hi = 0;
  for(auto &p : top) {
    if(!p.has_price || p.price == 0.0) continue;
    if(!band) { lo = hi = p.price; band = true; }
    else { lo = std::min(lo, p.price); hi = std::max(hi, p.price); }
  }
  const double pad = 0.25;                               // settings.quote_band_pad
  std::vector<Row> df;
  bool have_df = false;
  std::string why;
  if(band) {
    std::vector<std::string> f = {"sh_price_" + fmt2(std::max(0.01, lo * (1 - pad))) + "to" + fmt2(hi * (1 + pad))};
    if(export_table(src, "band", f, df, why)) have_df = true;
    else logline(30, "quote poll: narrowed download failed (" + why + "); falling back to the broad filter");
  }
  std::set<std::string> have;
  if(have_df) for(auto &r : df) have.insert(r.ticker);
  bool missing = false;
  for(auto &t : tickers) if(!have.count(t)) { missing = true; break; }
  if(missing) {
    std::vector<Row> broad;
    if(export_table(src, "broad", {}, broad, why)) { df.swap(broad); have_df = true; }
    else logline(30, "quote poll: broad download failed: " + why);
  }
  if(!have_df || df.empty()) return 0;

  std::string stamp = market_iso(lt, usec), body;
  std::set<std::string> wrote;
  int n = 0;
  for(auto &r : df) {
    if(!tickers.count(r.ticker)) continue;
    if(r.price == r.price && r.price > 0) {
      double vol = r.volume != r.volume ? 0.0 : r.volume;
      body += stamp + "," + csv_field(r.ticker) + "," + siprun::py_repr(osacore_round4(r.price)) + "," + siprun::py_repr(vol) + "\n";
      wrote.insert(r.ticker);
      n++;
    }
  }
  if(!n) { logline(30, "quote poll: none of the top 10 were in the snapshot"); return 0; }
  mkdirs(quotes);
  std::string path = quotes + "/" + iso_day(lt) + ".csv";
  bool header = !exists(path);
  {
    std::string all = (header ? std::string("Time,Ticker,Price,Volume\n") : std::string()) + body;
    FILE *fh = fopen(path.c_str(), "ab");
    if(!fh) { logline(40, "quote poll: cannot append to " + path + ": " + strerror(errno)); return 3; }
    bool ok = fwrite(all.data(), 1, all.size(), fh) == all.size();
    ok = (fclose(fh) == 0) && ok;
    if(!ok) { logline(40, "quote poll: the append to " + path + " failed"); return 3; }
  }
  prune(quotes, 15);                                    // settings.quote_keep_days
  std::string miss;
  for(auto &t : tickers) if(!wrote.count(t)) miss += (miss.empty() ? "" : ", ") + t;
  char hm[8];
  strftime(hm, sizeof(hm), "%H:%M", &lt);
  logline(20, "quote poll: wrote " + std::to_string(n) + " of " + std::to_string(tickers.size()) + " top-10 ticks at " + hm +
              (miss.empty() ? std::string() : " (missing " + miss + ")"));
  return 0;
}

}  // namespace

int main(int argc, char **argv) {
  if(!getenv("TZ")) setenv("TZ", "America/New_York", 1);     // the wrapper's clock
  tzset();
  std::string data, now_s;
  Source src;
  for(int i = 1; i < argc; i++) {
    std::string a = argv[i];
    auto val = [&](std::string &dst) { if(i + 1 >= argc) { fprintf(stderr, "%s needs a value\n", a.c_str()); exit(64); } dst = argv[++i]; };
    if(a == "--data-dir" || a == "--data") val(data);
    else if(a == "--now") val(now_s);
    else if(a == "--tables") val(src.tables_dir);
    else if(a == "--save-tables") val(src.save_dir);
    else if(a == "--log-level") {
      std::string l; val(l);
      g_level = l == "DEBUG" ? 10 : l == "INFO" ? 20 : l == "WARNING" ? 30 : l == "ERROR" ? 40 : -1;
      if(g_level < 0) { fprintf(stderr, "--log-level: DEBUG, INFO, WARNING or ERROR\n"); return 64; }
    } else if(a == "-h" || a == "--help") {
      fprintf(stdout, "usage: osa_sip_quotes [--data-dir DIR] [--log-level L] [--now ISO] [--tables DIR] [--save-tables DIR]\n");
      return 0;
    } else { fprintf(stderr, "unknown argument %s\n", a.c_str()); return 64; }
  }
  if(data.empty()) {                                           // config.default_data_dir
    const char *d = getenv("OSA_DATA");
    if(!d || !*d) d = getenv("OSAdata");
    data = (d && *d) ? std::string(d) : std::string(getenv("HOME") ? getenv("HOME") : "") + "/osa_data";
  } else if(data[0] == '~') data = std::string(getenv("HOME") ? getenv("HOME") : "") + data.substr(1);
  struct tm lt;
  long usec = 0;
  if(!now_s.empty()) {
    if(!parse_now(now_s, lt, usec)) { fprintf(stderr, "--now: YYYY-MM-DDTHH:MM:SS[.ffffff]\n"); return 64; }
  } else {
    struct timeval tv;
    gettimeofday(&tv, nullptr);
    time_t t = tv.tv_sec;
    localtime_r(&t, &lt);
    usec = (long)tv.tv_usec;
  }
  src.auth = osafetch::secret("FINVIZ_AUTH_TOKEN");
  try {
    return poll(data, lt, usec, src);
  } catch(const std::exception &e) {
    logline(40, std::string("quote poll (C++) failed: ") + osafetch::redact(e.what(), {src.auth}));
    return 1;
  }
}
