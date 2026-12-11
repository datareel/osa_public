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
// screens.h: the SIP run's screens in C++ (osa_sip/universe.py,
// pipeline.session_gainers): the Finviz universe (the day's table files,
// shared with the Python download script, else a fresh export), the movers
// pass, the gainers / after-hours gainers pass, the Alpaca SIP gainers
// merged in, the pre-screen (filters, score, order).
// ----------------------------------------------------------- //
#ifndef OSA_FETCH_SCREENS_H
#define OSA_FETCH_SCREENS_H

#include <dirent.h>

#include <filesystem>

#include "finviz.h"

namespace osafetch {

struct ScreenSettings {
  ojson st;
  double num(const char *k, double d) const { return st.contains(k) && st[k].is_number() ? st[k].get<double>() : d; }
  bool flag(const char *k, bool d) const { return st.contains(k) && st[k].is_boolean() ? st[k].get<bool>() : d; }
  std::string text(const char *k, const std::string &d) const { return st.contains(k) && st[k].is_string() ? st[k].get<std::string>() : d; }
  std::vector<std::string> tables() const {
    std::vector<std::string> t;
    if(st.contains("finviz_tables") && st["finviz_tables"].is_array()) for(auto &x : st["finviz_tables"]) t.push_back(x.get<std::string>());
    if(t.empty()) t = {"overview", "technical", "performance", "ownership"};
    return t;
  }
};

// universe.latest_finviz_file: the newest table file of this kind at most max_age hours old
inline std::string latest_table_file(const std::string &dir, const std::string &table, double max_age_h, int64_t now) {
  static const std::regex re("^finviz(?:finance|elite)_([a-z]+)_stock_table_\\d{8}_\\d{6}_(\\d+)\\.csv$");
  std::string best;
  int64_t be = -1;
  std::error_code ec;
  for(auto &e : std::filesystem::directory_iterator(dir, ec)) {
    std::string n = e.path().filename().string();
    std::smatch m;
    if(!std::regex_match(n, m, re) || m[1] != table) continue;
    int64_t ep = std::atoll(m[2].str().c_str());
    if((double)(now - ep) <= max_age_h * 3600 && ep > be) { be = ep; best = e.path().string(); }
  }
  return best;
}

inline RawTable read_raw(const std::string &path) {
  std::ifstream f(path);
  std::stringstream ss; ss << f.rdbuf();
  auto rows = csv_rows(ss.str());
  RawTable t;
  if(rows.empty()) return t;
  t.cols = rows[0];
  t.rows.assign(rows.begin() + 1, rows.end());
  return t;
}

inline std::string py_float(double v);     // repr (sip_run_csv.h py_repr)

// the cache file the download script writes (df.to_csv of the scaled export)
inline std::string write_table_file(const std::string &dir, const std::string &table, const RawTable &t, int64_t now) {
  std::filesystem::create_directories(dir);
  time_t x = (time_t)now; struct tm l; localtime_r(&x, &l);
  char stamp[32]; strftime(stamp, sizeof(stamp), "%Y%m%d_%H%M%S", &l);
  std::string name = "finvizelite_" + table + "_stock_table_" + stamp + "_" + std::to_string(now) + ".csv";
  auto q = [](const std::string &s) {
    if(s.find_first_of(",\"\r\n") == std::string::npos) return s;
    std::string o = "\""; for(char c : s) { if(c == '"') o += "\"\""; else o += c; } return o + "\"";
  };
  std::string out;
  for(size_t i = 0; i < t.cols.size(); i++) out += (i ? "," : "") + q(t.cols[i]);
  out += "\n";
  for(auto &r : t.rows) {
    for(size_t i = 0; i < t.cols.size(); i++) {
      std::string cell = i < r.size() ? r[i] : "";
      auto sc = unit_scale().find(t.cols[i]);
      if(sc != unit_scale().end()) { double v = to_numeric(cell) * sc->second; cell = std::isnan(v) ? "" : py_float(v); }
      out += (i ? "," : "") + q(cell);
    }
    out += "\n";
  }
  // atomic, checked (review fix N3): a table that can't be written whole never replaces the saved one, so neither
  // run reuses a truncated table; a table without rows is not saved
  // returns '' when saved, else why not (the download itself is still used)
  if(t.rows.empty()) return "no rows: not saved for reuse";
  if(!atomic_write_file(dir + "/" + name, out)) return "write failed in " + dir + ": not saved for reuse";
  return "";
}

// universe._archive_gainers: the raw Finviz gainers exports kept as they came (<dir>/<day>/<table>_<HHMMSS>.csv,
// GAINERS_KEEP_DAYS day folders), so an odd row can be looked at later. Off when the folder is empty (osa_fetch
// --gainers-archive DIR). Best effort.
inline std::string &gainers_archive_dir() { static std::string d; return d; }
inline void archive_gainers(const std::string &table, const RawTable &t) {
  const std::string &root = gainers_archive_dir();
  if(root.empty()) return;
  try {
    time_t x = time(nullptr); struct tm l; localtime_r(&x, &l);
    char day[16], hms[16]; strftime(day, sizeof(day), "%Y-%m-%d", &l); strftime(hms, sizeof(hms), "%H%M%S", &l);
    std::string dir = root + "/" + day;
    std::filesystem::create_directories(dir);
    auto q = [](const std::string &s) {
      if(s.find_first_of(",\"\r\n") == std::string::npos) return s;
      std::string o = "\""; for(char c : s) { if(c == '"') o += "\"\""; else o += c; } return o + "\"";
    };
    std::string out;
    for(size_t i = 0; i < t.cols.size(); i++) out += (i ? "," : "") + q(t.cols[i]);
    out += "\n";
    for(auto &r : t.rows) { for(size_t i = 0; i < t.cols.size(); i++) out += (i ? "," : "") + q(i < r.size() ? r[i] : ""); out += "\n"; }
    std::ofstream(dir + "/" + table + "_" + hms + ".csv") << out;
    std::vector<std::string> days;
    for(auto &e : std::filesystem::directory_iterator(root)) if(e.is_directory()) days.push_back(e.path().string());
    std::sort(days.begin(), days.end());
    for(size_t i = 0; i + 10 < days.size(); i++) std::filesystem::remove_all(days[i]);
  } catch(...) {}
}

// universe.finviz_universe: the tables joined by ticker, Source 'Finviz' (download the missing / stale ones)
inline DFrame finviz_universe(const ScreenSettings &S, const std::string &market_dir, int64_t now, const std::string &auth,
                              std::vector<std::string> &log) {
  double max_age = S.num("finviz_max_age", 4);
  DFrame merged;
  bool any = false;
  for(auto &table : S.tables()) {
    std::string path = latest_table_file(market_dir, table, max_age, now);
    RawTable t;
    bool scaled = true;
    if(path.empty() && auth.empty()) {               // no Elite token: no download (the free scrape is not in production)
      { char h[32]; snprintf(h, sizeof h, "%g", max_age); log.push_back("finviz " + table + ": no table file in the last " + std::string(h) + " hours and no Elite token: left out"); }
      continue;
    }
    if(path.empty()) {
      try {
        t = export_table(table, auth, S.text("finviz_avg_volume", "Over 2M"), {}, "", geo_of(S.text("finviz_countries", "auto")),
                         S.num("finviz_sleep", 2), (int)S.num("finviz_retries", 3), S.num("finviz_retry_wait", 60));
        std::string saved = write_table_file(market_dir, table, t, now);
        scaled = false;                                            // raw: scale while normalizing
        log.push_back("finviz " + table + ": downloaded (" + std::to_string(t.rows.size()) + " rows)" +
                      (saved.empty() ? "" : "; " + saved));
      } catch(const std::exception &e) { log.push_back("finviz " + table + ": " + redact(e.what(), {auth})); continue; }
    } else {
      t = read_raw(path);
      log.push_back("finviz " + table + ": " + std::filesystem::path(path).filename().string());
    }
    DFrame d = normalize(t, !scaled);
    if(d.rows.empty()) continue;
    if(!any) { merged = d; any = true; }
    else merged = merge_outer(merged, d);
  }
  if(!any) throw FetchError("no Finviz table could be read");
  merged.add_col("Source");
  for(auto &r : merged.rows) r["Source"] = "Finviz";
  return merged;
}

inline DFrame export_merged(const ScreenSettings &S, const std::string &auth, const std::string &avg, const std::vector<std::string> &filters,
                            const std::string &sort, std::vector<std::string> &log, const std::string &label) {
  DFrame merged;
  bool any = false;
  for(auto &table : S.tables()) {
    RawTable t;
    try {
      t = export_table(table, auth, avg, filters, sort, geo_of(S.text("finviz_countries", "auto")), S.num("finviz_sleep", 2),
                       (int)S.num("finviz_retries", 3), S.num("finviz_retry_wait", 60));
    } catch(const std::exception &e) { log.push_back(label + ": " + table + " table failed (" + redact(e.what(), {auth}) + ")"); continue; }
    if(label == "gainers screen") archive_gainers(table, t);
    if(t.rows.empty()) continue;
    DFrame d = normalize(t, true);
    if(!any) { merged = d; any = true; } else merged = merge_outer(merged, d);
  }
  return merged;
}

// universe.finviz_movers
inline DFrame finviz_movers(const ScreenSettings &S, const std::string &auth, std::vector<std::string> &log) {
  if(!S.flag("movers_screen", true) || auth.empty()) return DFrame();
  std::vector<std::string> f;
  for(auto &x : {rel_volume_filter(S.num("movers_min_rel_volume", 1.5)), price_over_filter(S.num("movers_min_price", 1))}) if(!x.empty()) f.push_back(x);
  DFrame m = export_merged(S, auth, S.text("movers_avg_volume", "Over 300K"), f, "", log, "movers screen");
  if(m.rows.empty()) return DFrame();
  if(m.has("Rel_Volume")) {
    std::vector<ojson> keep;
    double floor = S.num("movers_min_rel_volume", 1.5);
    for(auto &r : m.rows) {
      double rv = cnum(r, "Rel_Volume");
      if(std::isnan(rv) && m.has("Volume") && m.has("Avg_Volume")) { double av = cnum(r, "Avg_Volume"); rv = av == 0 ? NaNv() : cnum(r, "Volume") / av; }
      if((std::isnan(rv) ? 0 : rv) >= floor) keep.push_back(r);
    }
    m.rows = keep;
  }
  m.add_col("Source");
  for(auto &r : m.rows) r["Source"] = "Finviz movers";
  return m;
}

// universe.finviz_gainers
inline DFrame finviz_gainers(const ScreenSettings &S, const std::string &auth, std::vector<std::string> &log) {
  if(!S.flag("gainers_screen", true) || auth.empty()) return DFrame();
  std::vector<std::string> f;
  for(auto &x : {change_up_filter(S.num("movers_min_change", 0.02)), price_over_filter(S.num("gainers_min_price", 1))}) if(!x.empty()) f.push_back(x);
  DFrame m = export_merged(S, auth, S.text("gainers_avg_volume", "Over 100K"), f, "-change", log, "gainers screen");
  if(m.rows.empty()) return DFrame();
  if(m.has("Change")) {
    std::vector<ojson> keep;
    for(auto &r : m.rows) { double c = cnum(r, "Change"); if((std::isnan(c) ? -1 : c) >= S.num("movers_min_change", 0.02)) keep.push_back(r); }
    m.rows = keep;
  }
  m.add_col("Source");
  for(auto &r : m.rows) r["Source"] = "Finviz gainers";
  return m;
}

// One export for both the movers pass and the gainers screen (the owner 11/04: fewer Finviz requests, no 429s): each table
// once per exchange at the looser of the two screens' filters (the lower average volume floor and price step, no
// change / relative volume filter, sorted by change), then each screen's own Finviz filters applied here to the same
// rows, per exchange as the separate exports came: movers in Finviz's default order (by ticker), gainers by change.
// 12 requests a run instead of 24. Returns false (nothing done) when either screen is off: the separate passes then.
inline double avg_volume_floor(const std::string &label) {
  std::string c = avg_volume_code(label);                   // sh_avgvol_o300 -> 300000
  return std::atof(c.substr(c.find("_o") + 2).c_str()) * 1000.0;
}
inline double filter_step(const std::string &code, const std::string &prefix) {
  return code.rfind(prefix, 0) == 0 && code.size() > prefix.size() ? std::atof(code.substr(prefix.size()).c_str()) : 0;
}
inline bool movers_and_gainers(const ScreenSettings &S, const std::string &auth, std::vector<std::string> &log,
                               DFrame &movers, DFrame &gainers) {
  if(!S.flag("movers_screen", true) || !S.flag("gainers_screen", true) || auth.empty()) return false;
  std::string mav = S.text("movers_avg_volume", "Over 300K"), gav = S.text("gainers_avg_volume", "Over 100K");
  double mfloor = avg_volume_floor(mav), gfloor = avg_volume_floor(gav);
  std::string mprice = price_over_filter(S.num("movers_min_price", 1)), gprice = price_over_filter(S.num("gainers_min_price", 1));
  double mp = filter_step(mprice, "sh_price_o"), gp = filter_step(gprice, "sh_price_o");
  std::string rvf = rel_volume_filter(S.num("movers_min_rel_volume", 1.5)), chf = change_up_filter(S.num("movers_min_change", 0.02));
  double rv_step = filter_step(rvf, "sh_relvol_o"), ch_step = filter_step(chf, "ta_change_u") / 100.0;
  std::vector<std::string> f;
  double base_p = std::min(mp, gp);
  std::string bp = base_p > 0 ? (mp <= gp ? mprice : gprice) : "";
  if(!bp.empty()) f.push_back(bp);
  // per exchange: each table's rows, merged by ticker (the first table's order)
  std::map<std::string, DFrame> per;
  std::vector<std::string> exch = {"NASDAQ", "NYSE", "AMEX"};
  for(auto &table : S.tables()) {
    RawTable raw_all;                            // the table's exports of every exchange, kept like the gainers'
    for(auto &ex : exch) {
      RawTable t;
      try {
        t = export_table_one(table, ex, auth, mfloor <= gfloor ? mav : gav, f, "-change",
                             geo_of(S.text("finviz_countries", "auto")), S.num("finviz_sleep", 2),
                             (int)S.num("finviz_retries", 3), S.num("finviz_retry_wait", 60));
      } catch(const std::exception &e) { log.push_back("movers + gainers: " + table + " " + ex + " failed (" + redact(e.what(), {auth}) + ")"); continue; }
      if(raw_all.cols.empty()) raw_all.cols = t.cols;
      for(auto &c : t.cols) if(std::find(raw_all.cols.begin(), raw_all.cols.end(), c) == raw_all.cols.end()) raw_all.cols.push_back(c);
      for(auto &r : t.rows) {
        std::vector<std::string> row(raw_all.cols.size());
        for(size_t i = 0; i < t.cols.size() && i < r.size(); i++)
          row[(size_t)(std::find(raw_all.cols.begin(), raw_all.cols.end(), t.cols[i]) - raw_all.cols.begin())] = r[i];
        raw_all.rows.push_back(row);
      }
      if(t.rows.empty()) continue;
      DFrame d = normalize(t, true);
      DFrame &m = per[ex];
      if(m.cols.empty()) m = d; else m = merge_outer(m, d);
    }
    archive_gainers(table, raw_all);             // the shared export (the movers' and the gainers' rows)
  }
  movers = DFrame(); gainers = DFrame();
  auto num = [](const ojson &r, const char *k) { return cnum(r, k); };
  for(auto &ex : exch) {
    auto it = per.find(ex);
    if(it == per.end()) continue;
    const DFrame &m = it->second;
    std::vector<ojson> mv, gn;
    for(auto &r : m.rows) {
      double av = num(r, "Avg_Volume"), px = num(r, "Price"), rv = num(r, "Rel_Volume"), ch = num(r, "Change");
      if(av > mfloor && (mp <= 0 || px > mp) && (rv_step <= 0 || rv > rv_step)) mv.push_back(r);
      if(av > gfloor && (gp <= 0 || px > gp) && (ch_step <= 0 || ch > ch_step)) gn.push_back(r);
    }
    std::stable_sort(mv.begin(), mv.end(), [](const ojson &a, const ojson &b) { return cstr(a, "Ticker") < cstr(b, "Ticker"); });
    for(auto *pair : {&mv, &gn}) {
      DFrame &dst = pair == &mv ? movers : gainers;
      if(dst.cols.empty()) dst.cols = m.cols; else for(auto &c : m.cols) dst.add_col(c);
      for(auto &r : *pair) dst.rows.push_back(r);
    }
  }
  log.push_back("movers + gainers: one export (" + std::to_string(S.tables().size() * exch.size()) + " requests): " +
                std::to_string(movers.rows.size()) + " movers, " + std::to_string(gainers.rows.size()) + " gainers");
  // each screen's own post-filter and Source, as finviz_movers / finviz_gainers
  if(!movers.rows.empty() && movers.has("Rel_Volume")) {
    std::vector<ojson> keep;
    double floor = S.num("movers_min_rel_volume", 1.5);
    for(auto &r : movers.rows) {
      double rv = cnum(r, "Rel_Volume");
      if(std::isnan(rv) && movers.has("Volume") && movers.has("Avg_Volume")) { double av = cnum(r, "Avg_Volume"); rv = av == 0 ? NaNv() : cnum(r, "Volume") / av; }
      if((std::isnan(rv) ? 0 : rv) >= floor) keep.push_back(r);
    }
    movers.rows = keep;
  }
  if(!movers.rows.empty()) { movers.add_col("Source"); for(auto &r : movers.rows) r["Source"] = "Finviz movers"; } else movers = DFrame();
  if(!gainers.rows.empty() && gainers.has("Change")) {
    std::vector<ojson> keep;
    for(auto &r : gainers.rows) { double c = cnum(r, "Change"); if((std::isnan(c) ? -1 : c) >= S.num("movers_min_change", 0.02)) keep.push_back(r); }
    gainers.rows = keep;
  }
  if(!gainers.rows.empty()) { gainers.add_col("Source"); for(auto &r : gainers.rows) r["Source"] = "Finviz gainers"; } else gainers = DFrame();
  return true;
}

// universe.afterhours_gainers
inline DFrame afterhours_gainers(const ScreenSettings &S, const std::string &auth, std::vector<std::string> &log) {
  if(!S.flag("gainers_screen", true) || auth.empty()) return DFrame();
  std::vector<std::string> f;
  std::string po = price_over_filter(S.num("gainers_min_price", 1));
  if(!po.empty()) f.push_back(po);
  RawTable raw;
  try {
    raw = export_table("afterhours", auth, S.text("gainers_avg_volume", "Over 100K"), f, "", geo_of(S.text("finviz_countries", "auto")),
                       S.num("finviz_sleep", 2), (int)S.num("finviz_retries", 3), S.num("finviz_retry_wait", 60));
  } catch(const std::exception &e) { log.push_back("after-hours gainers: export failed (" + redact(e.what(), {auth}) + ")"); return DFrame(); }
  auto col = [&](const std::string &c) { auto it = std::find(raw.cols.begin(), raw.cols.end(), c); return it == raw.cols.end() ? -1 : (int)(it - raw.cols.begin()); };
  int cT = col("Ticker"), cC = col("After-Hours Change"), cP = col("After-Hours Close"), cV = col("After-Hours Volume");
  if(raw.rows.empty() || cC < 0) { log.push_back("after-hours gainers: no after-hours data in the export"); return DFrame(); }
  std::map<std::string, std::array<double, 3>> ah;
  for(auto &r : raw.rows) {
    std::string t = trim(r[(size_t)cT]); for(auto &c : t) c = (char)std::toupper((unsigned char)c);
    if(ah.count(t)) continue;
    auto pv = [&](int c) {                        // read_csv's value: a numeric column via pandas_xstrtod, text via float()
      if(c < 0) return NaNv();
      bool num = true;
      for(auto &x : raw.rows) { const std::string &y = (size_t)c < x.size() ? x[(size_t)c] : std::string(); if(!y.empty() && std::isnan(pandas_xstrtod(y))) { num = false; break; } }
      const std::string &cell = r[(size_t)c];
      return num ? (cell.empty() ? NaNv() : pandas_xstrtod(cell)) : parse_number(cell);
    };
    ah[t] = {pv(cC), pv(cP), pv(cV)};
  }
  DFrame d = normalize(raw, true);
  for(auto c : {"AH_Change", "AH_Close", "AH_Volume", "Day_Change", "Day_Close"}) d.add_col(c);
  std::vector<ojson> keep;
  double floor = S.num("movers_min_change", 0.02), minvol = S.num("afterhours_min_volume", 0);
  for(auto &r : d.rows) {
    auto it = ah.find(r["Ticker"].get<std::string>());
    double ac = it != ah.end() ? it->second[0] : NaNv(), cl = it != ah.end() ? it->second[1] : NaNv(), av = it != ah.end() ? it->second[2] : NaNv();
    auto nj = [](double v) { return std::isnan(v) ? ojson(nullptr) : ojson(v); };
    r["AH_Change"] = nj(ac); r["AH_Close"] = nj(cl); r["AH_Volume"] = nj(av);
    r["Day_Change"] = r.contains("Change") ? r["Change"] : ojson(nullptr);
    r["Day_Close"] = r.contains("Price") ? r["Price"] : ojson(nullptr);
    r["Change"] = nj(ac);
    r["Price"] = (cl > 0) ? ojson(cl) : r["Day_Close"];
    if((std::isnan(ac) ? -1 : ac) >= floor && (std::isnan(av) ? 0 : av) >= minvol) keep.push_back(r);
  }
  std::stable_sort(keep.begin(), keep.end(), [](const ojson &a, const ojson &b) { return cnum(a, "Change") > cnum(b, "Change"); });
  d.rows = keep;
  d.add_col("Source");
  for(auto &r : d.rows) r["Source"] = "Finviz after-hours gainers";
  return d;
}

// alpaca_gainers.merge: the Finviz gainers, the Alpaca move when bigger on a shared ticker, then the Alpaca-only rows
inline DFrame merge_alpaca(DFrame fv, const DFrame &al) {
  if(al.rows.empty()) return fv;
  if(fv.rows.empty()) return al;
  std::map<std::string, double> ach;
  for(auto &r : al.rows) ach[cstr(r, "Ticker")] = cnum(r, "Change");
  std::set<std::string> have;
  for(auto &r : fv.rows) {
    std::string t = cstr(r, "Ticker");
    have.insert(t);
    if(ach.count(t) && fv.has("Change")) { double c = cnum(r, "Change"); r["Change"] = std::max(std::isnan(c) ? -1.0 : c, ach[t]); }
  }
  for(auto &c : al.cols) fv.add_col(c);
  for(auto &r : al.rows) if(!have.count(cstr(r, "Ticker"))) fv.rows.push_back(r);
  return fv;
}

// numpy round(x, 1): rint(x * 10) / 10
inline double np_round1(double x) { return std::nearbyint(x * 10.0) / 10.0; }

// universe.prescreen (+ prescreen_score)
inline DFrame prescreen(DFrame df, const ScreenSettings &S) {
  df.add_col("Pre_Score");
  if(df.rows.empty()) return df;
  bool has_avg = false, has_vol = false;
  for(auto &r : df.rows) { if(!std::isnan(cnum(r, "Avg_Volume"))) has_avg = true; if(!std::isnan(cnum(r, "Volume"))) has_vol = true; }
  std::string vol_col = (df.has("Avg_Volume") && has_avg) ? "Avg_Volume" : (df.has("Volume") && has_vol) ? "Volume" : "";
  std::vector<ojson> keep;
  double min_price = S.num("min_price", 1), mover_price = S.num("movers_min_price", 1), max_price = S.num("max_price", 0);
  for(auto &r : df.rows) {
    std::string src = cstr(r, "Source"), ls = src;
    for(auto &c : ls) c = (char)std::tolower((unsigned char)c);
    bool mover = df.has("Source") && ls.find("movers") != std::string::npos;
    if(df.has("Price")) {
      double p = cnum(r, "Price");
      if((std::isnan(p) ? 0 : p) < (mover ? mover_price : min_price)) continue;
      if(max_price > 0 && (std::isnan(p) ? INFINITY : p) > max_price) continue;
    }
    if(!vol_col.empty()) { double v = cnum(r, vol_col); if(!((std::isnan(v) ? 0 : v) >= S.num("min_avg_volume", 1e6) || mover)) continue; }
    if(!S.flag("include_etfs", false) && df.has("Industry")) {
      std::string ind = cstr(r, "Industry");
      for(auto &c : ind) c = (char)std::tolower((unsigned char)c);
      if(ind.find("exchange traded fund") != std::string::npos) continue;
    }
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
    r["Pre_Score"] = np_round1(parts);
  }
  std::stable_sort(keep.begin(), keep.end(), [](const ojson &a, const ojson &b) {
    double x = cnum(a, "Pre_Score"), y = cnum(b, "Pre_Score");
    if(x != y) return x > y;
    return cstr(a, "Ticker") < cstr(b, "Ticker");
  });
  df.rows = keep;
  return df;
}

}  // namespace osafetch

#endif
