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
// osa_fetch: the SIP run's data fetching in C++ (docs/automation/osa_sip_run_cpp.md, item 3).
//
//   osa_fetch gainers --phase pre|regular|post --settings FILE --asset-cache FILE [--now EPOCH]
//       the Alpaca SIP gainers scan (alpaca_gainers.scan): one JSON {rows, seen, losers, scanned, error}
//   osa_fetch screens --phase P --settings FILE --market-dir DIR --asset-cache FILE --out DIR [--now EPOCH] [--universe-only | --gainers-only]
//                     [--watchlists DIR]
//       the run's screens: universe.csv (+ _dtypes.json), gainers.csv (+ _dtypes.json), screens.json (log); the
//       universe from the settings' source (universe.build_universe): auto = Finviz, then Nasdaq, then Yahoo; finviz,
//       nasdaq, yahoo or seed alone; none = no universe (free_screens.h). The seed list's default folder is
//       --watchlists (screeners/sip/watchlists).
//   osa_fetch profile --market-dir DIR [--now EPOCH]
//       the Finviz Elite profile table (profile_source.py: v=152, the profile columns, no exchange / average volume /
//       country filter: one request, Cboe listings too), saved as the download script saves it
//   osa_fetch table --table T --market-dir DIR [--avg-volume L] [--sleep S] [--retries N] [--retry-wait S] [--now EPOCH]
//       one Finviz Elite table (overview, valuation, ...) for NASDAQ, NYSE and AMEX, US companies, saved as the download
//       script saves it (finvizelite_<T>_stock_table_<stamp>_<epoch>.csv): get_finvizelite_stock_table.py --table T in
//       C++ (automate/download_finvizfinance_table.sh); OSA_FETCH_HTTP_REPLAY=DIR answers from recorded bodies (tests)
//   osa_fetch bars --period 1y --interval 1d [--prepost] (--symbols A,B | --symbols-file F) [--now EPOCH]
//       Alpaca SIP bars as the run inputs' feed lines (run_inputs.bar_lines: k d|m, s, d|ts, o h l c v, f 1, p, i),
//       then one line {"missing": [...], "error": "..."} (the symbols the Yahoo backup must answer).
// Keys: APCA_API_KEY_ID / APCA_API_SECRET_KEY and FINVIZ_AUTH_TOKEN from the environment only (osa_keys.sh: the EPDB);
// never in the argv, the output or a log.
// ----------------------------------------------------------- //
#include <cstdio>
#include <iostream>

#include "alpaca_bars.h"
#include "alpaca_gainers.h"
#include "free_screens.h"
#include "news_db.h"
#include "screens.h"
#include "sip_run_csv.h"

namespace osafetch {
inline std::string py_float(double v) { return siprun::py_repr(v); }
}

// a screen frame as pandas writes it: (csv text, dtypes json)
static std::pair<std::string, osafetch::ojson> frame_csv(const osafetch::DFrame &f) {
  std::vector<siprun::Row> rows;
  for(auto &r : f.rows) rows.push_back(r);
  siprun::Table2 t = siprun::make_table(rows, f.cols);
  osafetch::ojson dt = osafetch::ojson::object();
  for(auto &c : t.cols) dt[c.name] = c.dtype == siprun::DType::Float ? "float64" : c.dtype == siprun::DType::Int ? "int64" : c.dtype == siprun::DType::Bool ? "bool" : "object";
  if(f.rows.empty() && f.cols.size() <= 1 && (f.cols.empty() || f.cols[0] == "Ticker")) return {f.cols.empty() ? "\n" : siprun::to_csv(t), dt};
  return {siprun::to_csv(t), dt};
}

using namespace osafetch;

// get_finvizelite_stock_table.py's file: pd.read_csv(keep_default_na=False, na_values=['']) of the export, the
// No. column dropped, _scale_units, df.to_csv(index=False). The column types are pandas' C parser's: every cell an
// integer and none empty -> int64; every non-empty cell a float -> float64 (written as repr, an empty cell as
// nothing); else text as sent. (write_table_file keeps the SIP's raw text; this is the download script's file.)
static std::string pandas_table_csv(const RawTable &t) {
  static const std::regex int_re("^[+-]?[0-9]+$");
  auto q = [](const std::string &s) {
    if(s.find_first_of(",\"\r\n") == std::string::npos) return s;
    std::string o = "\""; for(char c : s) { if(c == '"') o += "\"\""; else o += c; } return o + "\"";
  };
  size_t nc = t.cols.size();
  std::vector<char> kind(nc, 's');                       // i int64, f float64, s text
  for(size_t i = 0; i < nc; i++) {
    bool all_int = true, all_num = true, any = false;
    for(auto &r : t.rows) {
      std::string c = i < r.size() ? r[i] : "";
      if(c.empty()) { all_int = false; continue; }
      any = true;
      if(!std::regex_match(c, int_re)) all_int = false;
      if(std::isnan(pandas_xstrtod(c)) && c.find_first_not_of("+-0123456789.eE") != std::string::npos) all_num = false;
      else if(std::isnan(pandas_xstrtod(c))) all_num = false;
    }
    kind[i] = !any ? 'f' : all_int ? 'i' : all_num ? 'f' : 's';
  }
  std::string out;
  for(size_t i = 0; i < nc; i++) out += (i ? "," : "") + q(t.cols[i]);
  out += "\n";
  for(auto &r : t.rows) {
    for(size_t i = 0; i < nc; i++) {
      std::string cell = i < r.size() ? r[i] : "";
      auto sc = unit_scale().find(t.cols[i]);
      if(sc != unit_scale().end()) {                     // _scale_units: pd.to_numeric(errors='coerce') * factor
        double v = cell.empty() ? NaNv() : kind[i] == 's' ? to_numeric(cell) : kind[i] == 'i' ? (double)std::stoll(cell)
                                                                                            : pandas_xstrtod(cell);
        cell = std::isnan(v) ? "" : py_float(v * sc->second);
      } else if(kind[i] == 'i') cell = std::to_string(std::stoll(cell));
      else if(kind[i] == 'f') cell = cell.empty() ? "" : py_float(pandas_xstrtod(cell));
      out += (i ? "," : "") + q(cell);
    }
    out += "\n";
  }
  return out;
}

static int usage() {
  std::cerr << "osa_fetch news --data DIR (--symbols A,B | --symbols-file F) [--news-days N] [--hot-max-age MIN] [--now-ns NS] [--naive] [--items]\n";
  std::cerr << "osa_fetch profile --market-dir DIR [--now EPOCH]\n";
  std::cerr << "osa_fetch table --table T --market-dir DIR [--avg-volume L] [--sleep S] [--retries N] [--retry-wait S] [--now EPOCH]\n";
  std::cerr << "osa_fetch bars --period P --interval I [--prepost] (--symbols A,B | --symbols-file F) [--now EPOCH]\n";
  return 64;
}

int main(int argc, char **argv) {
  setenv("TZ", "America/New_York", 1);
  tzset();
  if(argc < 2) return usage();
  std::string cmd = argv[1], period, interval, syms, file, phase, settings_file, asset_cache, market_dir, out_dir, data, watchlists;
  bool prepost = false, naive = false, universe_only = false, gainers_only = false, items = false;
  int news_days = 3;
  std::string table_name, avg_volume = "Over 2M";
  double sleep_sec = 2, retry_wait = 60;
  int retries = 3;
  double hot_age = -1;
  int64_t now_ns = -1;
  int64_t now = (int64_t)time(nullptr);
  for(int i = 2; i < argc; i++) {
    std::string a = argv[i];
    auto val = [&]() -> std::string { return i + 1 < argc ? argv[++i] : ""; };
    if(a == "--period") period = val();
    else if(a == "--interval") interval = val();
    else if(a == "--prepost") prepost = true;
    else if(a == "--symbols") syms = val();
    else if(a == "--symbols-file") file = val();
    else if(a == "--now") now = std::atoll(val().c_str());
    else if(a == "--phase") phase = val();
    else if(a == "--settings") settings_file = val();
    else if(a == "--asset-cache") asset_cache = val();
    else if(a == "--market-dir") market_dir = val();
    else if(a == "--out") out_dir = val();
    else if(a == "--data") data = val();
    else if(a == "--news-days") news_days = std::atoi(val().c_str());
    else if(a == "--hot-max-age") hot_age = std::atof(val().c_str());
    else if(a == "--now-ns") now_ns = std::atoll(val().c_str());
    else if(a == "--naive") naive = true;
    else if(a == "--items") items = true;
    else if(a == "--universe-only") universe_only = true;
    else if(a == "--gainers-only") gainers_only = true;
    else if(a == "--gainers-archive") gainers_archive_dir() = val();
    else if(a == "--watchlists") watchlists = val();
    else if(a == "--table") table_name = val();
    else if(a == "--avg-volume") avg_volume = val();
    else if(a == "--sleep") sleep_sec = std::atof(val().c_str());
    else if(a == "--retries") retries = std::atoi(val().c_str());
    else if(a == "--retry-wait") retry_wait = std::atof(val().c_str());
    else return usage();
  }
  if(cmd == "gainers") {
    json st = json::object();
    if(!settings_file.empty()) { std::ifstream f(settings_file); try { st = json::parse(f); } catch(...) { std::cerr << "osa_fetch: bad settings\n"; return 1; } }
    if(asset_cache.empty()) { std::cerr << "osa_fetch: --asset-cache FILE\n"; return 64; }
    GainersResult g = gainers_scan(st, asset_cache, now, phase.empty() ? "regular" : phase);
    std::cout << json{{"rows", g.rows}, {"seen", g.seen}, {"losers", g.losers}, {"scanned", g.scanned}, {"error", g.error}}.dump() << "\n";
    return 0;
  }
  if(cmd == "screens") {
    install_http_fixtures();
    ojson st = ojson::object();
    if(!settings_file.empty()) { std::ifstream f(settings_file); try { st = ojson::parse(f); } catch(...) { std::cerr << "osa_fetch: bad settings\n"; return 1; } }
    if(market_dir.empty() || out_dir.empty()) return usage();
    ScreenSettings S{st};
    std::string auth = secret("FINVIZ_AUTH_TOKEN");
    std::vector<std::string> log;
    bool free_feeds = osafeeds::free_mode();             // the free data feeds: no Finviz Elite request
    if(free_feeds) {
      auth.clear();
      log.push_back("data feeds free: no Finviz Elite requests (the universe: Nasdaq, then Yahoo for --source auto)");
    }
    DFrame uni;
    uni.cols = {"Ticker", "Pre_Score"};
    std::string ph = phase.empty() ? "regular" : phase;
    // both screens in one call (not after hours: its gainers are the after-hours export): one shared export
    DFrame shared_mv, shared_g;
    bool shared = !universe_only && !gainers_only && ph != "post" && !S.flag("separate_finviz_exports", false) &&
                  movers_and_gainers(S, auth, log, shared_mv, shared_g);
    // universe.build_universe: the source's chain, the first step that answers, then the pre-screen
    std::string source = S.text("source", "auto");
    if(!gainers_only && source != "none") {
      std::vector<std::string> chain = source_chain(source, free_feeds);
      if(std::find(chain.begin(), chain.end(), "finviz") != chain.end() && auth.empty() && !free_feeds)
        log.push_back("Finviz Elite token not set (FINVIZ_AUTH_TOKEN): the Finviz step reads only the table files of the last "
                      "finviz_max_age hours (no download); --source nasdaq | yahoo | seed for the free screens");
      bool got = false;
      for(size_t i = 0; i < chain.size() && !got; i++) {
        const std::string &step = chain[i];
        try {
          DFrame fr;
          if(step == "finviz") {
            fr = finviz_universe(S, market_dir, now, auth, log);
            DFrame mv = shared ? shared_mv : finviz_movers(S, auth, log);
            if(!mv.rows.empty()) {
              std::set<std::string> have;
              for(auto &r : fr.rows) have.insert(cstr(r, "Ticker"));
              for(auto &c : mv.cols) fr.add_col(c);
              size_t before = have.size();
              for(auto &r : mv.rows) if(have.insert(cstr(r, "Ticker")).second) fr.rows.push_back(r);
              log.push_back("movers screen added " + std::to_string(have.size() - before) + " new ticker(s) to the Finviz universe");
            }
          } else if(step == "nasdaq") fr = nasdaq_universe(log);
          else if(step == "yahoo") fr = yahoo_universe(S, log);
          else fr = seed_universe(S, watchlists, log);
          std::string cap = step; cap[0] = (char)std::toupper((unsigned char)cap[0]);
          log.push_back(cap + " list: " + std::to_string(fr.rows.size()) + " stocks");
          uni = prescreen(fr, S);
          got = true;
        } catch(const std::exception &e) {
          std::string nxt = i + 1 < chain.size() ? chain[i + 1] : "";
          if(!nxt.empty()) nxt[0] = (char)std::toupper((unsigned char)nxt[0]);
          log.push_back(std::string(nxt.empty() ? "ERROR " : "WARNING ") + redact(e.what(), {auth}) + (nxt.empty() ? "" : ", trying " + nxt));
        }
      }
      if(!got) { uni = DFrame(); uni.cols = {"Ticker", "Pre_Score"}; }
    }
    DFrame g;
    if(!universe_only) g = shared ? shared_g : ph == "post" ? afterhours_gainers(S, auth, log) : finviz_gainers(S, auth, log);
    if(!universe_only && S.flag("alpaca_gainers", false) && !asset_cache.empty()) {
      json js = json::parse(st.dump());
      GainersResult a = gainers_scan(js, asset_cache, now, ph);
      if(!a.error.empty()) log.push_back("alpaca gainers: " + a.error);
      DFrame al;
      al.cols = {"Ticker", "Company", "Price", "Change", "Volume", "Dollar_Volume", "Spread_Pct", "Reference_Close", "Exchange", "Source"};
      for(auto &r : a.rows) al.rows.push_back(ojson::parse(r.dump()));
      g = merge_alpaca(g, al);
      // the scan's side files' content (the cockpit's gainers / losers snapshots, the shared 1 minute bar cache):
      // written by the caller (cpp_fetch.py), as alpaca_gainers.scan does
      std::filesystem::create_directories(out_dir);
      if(!atomic_write_file(out_dir + "/alpaca_scan.json", json{{"scanned", a.scanned}, {"seen", a.seen}, {"losers", a.losers},
                                                                 {"bars", a.bars}, {"error", a.error}}.dump() + "\n")) {
        std::cerr << "osa_fetch: cannot write " << out_dir << "/alpaca_scan.json\n";
        return 1;
      }
    }
    std::filesystem::create_directories(out_dir);
    auto [ucsv, udt] = frame_csv(uni);
    auto [gcsv, gdt] = frame_csv(g);
    // checked atomic writes (review fix N3): a failed write exits 1 and the caller reports the screens failed
    bool okw = atomic_write_file(out_dir + "/universe.csv", ucsv) &&
               atomic_write_file(out_dir + "/universe_dtypes.json", udt.dump() + "\n") &&
               atomic_write_file(out_dir + "/gainers.csv", g.rows.empty() && g.cols.empty() ? std::string("\n") : gcsv) &&
               atomic_write_file(out_dir + "/gainers_dtypes.json", gdt.dump() + "\n") &&
               atomic_write_file(out_dir + "/screens.json",
                                 ojson{{"universe", uni.rows.size()}, {"gainers", g.rows.size()}, {"source", source}, {"log", log}}.dump(1) + "\n");
    if(!okw) { std::cerr << "osa_fetch: cannot write the screens to " << out_dir << "\n"; return 1; }
    return 0;
  }
  if(cmd == "news") {                      // news fields + the hot list from the news database (news_db.h)
    if(data.empty()) return usage();
    struct timespec ts; clock_gettime(CLOCK_REALTIME, &ts);
    double real = ts.tv_sec + ts.tv_nsec / 1e9;
    if(now_ns < 0) now_ns = (int64_t)ts.tv_sec * 1000000000LL + ts.tv_nsec;
    std::vector<std::string> symbols;
    auto add = [&](const std::string &s) { std::string t = trim(s); if(!t.empty()) symbols.push_back(t); };
    { std::stringstream ss(syms); std::string t; while(std::getline(ss, t, ',')) add(t); }
    if(!file.empty()) { std::ifstream f(file); std::string t; while(f >> t) add(t); }
    NewsCoverage cov(data, real);
    ojson out = ojson::object(), per = ojson::object();
    for(auto &s : symbols) {
      std::vector<ojson> its = news_for(data, s, real);
      // the fields read only the symbol's own items (split_subjects); --items hands every item with its subjects
      // (NewsStackProvider.news marks the mention-only ones itself)
      SubjectCounts sc;
      ojson f = items ? ojson::object() : news_fields(split_subjects(its, s, sc), now_ns, news_days, naive);
      if(!items) f["news_context_count"] = sc.context;
      f["covered"] = cov.covered(s);
      if(items) f["items"] = as_yahoo(its);        // NewsStackProvider.news for a covered symbol
      per[s] = f;
    }
    out["manager_fresh"] = cov.fresh;
    out["symbols"] = per;
    out["hot"] = hot_age >= 0 ? ojson(read_hot(data, hot_age, real)) : ojson::array();
    std::cout << out.dump() << "\n";
    return 0;
  }
  if(cmd == "export-url") {                 // tests: the export URL of a table (no token: the placeholder TOKEN)
    std::string table = period.empty() ? "profile" : period, ex = interval.empty() ? "ALL" : interval;
    std::cout << export_url(table, ex, "TOKEN", syms.empty() ? "Any" : syms, {}, "", phase.empty() ? "all" : phase) << "\n";
    return 0;
  }
  if(cmd == "profile") {                    // the SIP run's Finviz profile table (profile_source.py): one export of
    if(market_dir.empty()) return usage();  // every listing, Cboe too (no exchange, average volume or country filter)
    std::string auth = secret("FINVIZ_AUTH_TOKEN");
    try {
      RawTable t = export_table_one("profile", "ALL", auth, "Any", {}, "", "all", 0, 2, 30, 120);
      if(t.rows.empty()) { std::cerr << "osa_fetch profile: an empty table\n"; return 1; }
      std::string why = write_table_file(market_dir, "profile", t, now);
      if(!why.empty()) { std::cerr << "osa_fetch profile: " << why << "\n"; return 1; }
      std::cout << json{{"rows", t.rows.size()}}.dump() << "\n";
    } catch(const std::exception &e) { std::cerr << "osa_fetch profile: " << redact(e.what(), {auth}) << "\n"; return 1; }
    return 0;
  }
  if(cmd == "table") {                      // get_finvizelite_stock_table.py --table T (exit 0 written, 1 failed, 64 usage)
    install_http_fixtures();
    for(auto &ch : table_name) ch = (char)std::tolower((unsigned char)ch);
    if(market_dir.empty() || table_name.empty()) return usage();
    if(view_code(table_name) < 0) { std::cout << "ERROR - Unknown table: " << table_name << "\n"; return 64; }
    if(retries < 0 || sleep_sec < 0) { std::cout << "ERROR - Give at least one table and exchange, and no negative retries or times\n"; return 64; }
    std::string auth = secret("FINVIZ_AUTH_TOKEN");
    if(auth.empty()) { std::cout << "ERROR - No Finviz Elite auth token. Set FINVIZ_AUTH_TOKEN (osa_keys.sh finviz).\n"; return 64; }
    try { (void)avg_volume_code(avg_volume); }
    catch(const std::exception &e) { std::cout << "ERROR - Unknown --avg-volume '" << avg_volume << "'\n"; return 64; }
    std::cout << "Requesting finviz " << table_name << " table from the Elite export" << std::endl;
    try {
      RawTable t = export_table(table_name, auth, avg_volume, {}, "", "usa", sleep_sec, retries, retry_wait, 60);
      if(t.rows.empty()) { std::cout << "ERROR - finviz " << table_name << " table not written: no rows\n"; return 1; }
      time_t x = (time_t)now; struct tm l; localtime_r(&x, &l);
      char stamp[32]; strftime(stamp, sizeof(stamp), "%Y%m%d_%H%M%S", &l);
      std::string path = market_dir + "/finvizelite_" + table_name + "_stock_table_" + stamp + "_" + std::to_string(now) + ".csv";
      std::filesystem::create_directories(market_dir);
      if(!atomic_write_file(path, pandas_table_csv(t))) { std::cout << "ERROR - finviz " << table_name << " table not written: write failed in " << market_dir << "\n"; return 1; }
      std::cout << "Wrote " << path << " (" << t.rows.size() << " stocks)\n";
    } catch(const std::exception &e) {
      std::cout << "ERROR - finviz " << table_name << " table not written: " << redact(e.what(), {auth}) << "\n";
      return 1;
    }
    return 0;
  }
  if(cmd == "period") {                     // the first day of a period at --now (tests: provider.period_start)
    int64_t d = period_first_day(period, now);
    if(d < 0) { std::cout << "none\n"; return 0; }
    int y, m, dd; ymd_of(d, y, m, dd);
    printf("%04d-%02d-%02d\n", y, m, dd);
    return 0;
  }
  if(cmd != "bars" || period.empty() || interval.empty()) return usage();
  std::vector<std::string> symbols;
  auto add = [&](const std::string &s) { std::string t = trim(s); if(!t.empty()) symbols.push_back(t); };
  { std::stringstream ss(syms); std::string t; while(std::getline(ss, t, ',')) add(t); }
  if(!file.empty()) { std::ifstream f(file); std::string t; while(f >> t) add(t); }
  BarsAnswer a = history_many(symbols, period, interval, prepost, now);
  bool daily = interval == "1d";
  for(auto &kv : a.bars)
    for(auto &b : kv.second) {
      json line = {{"k", daily ? "d" : "m"}, {"s", kv.first}};
      if(daily) { int y, m, d; ymd_of(b.day, y, m, d); char buf[16]; snprintf(buf, sizeof(buf), "%04d-%02d-%02d", y, m, d); line["d"] = buf; }
      else line["ts"] = b.t;
      line["o"] = b.o; line["h"] = b.h; line["l"] = b.l; line["c"] = b.c; line["v"] = (double)b.v; line["f"] = 1;
      line["p"] = period; line["i"] = interval;
      std::cout << line.dump() << "\n";
    }
  std::cout << json{{"missing", a.missing}, {"error", a.error}}.dump() << "\n";
  return 0;
}
