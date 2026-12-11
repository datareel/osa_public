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

// tam_run.h: the OSA TAM analyzer run (pipeline.py run / analyze_ticker / write_summary) with the data child
// (the data per ticker: tam_data.h).
//
// NOTICE: Rules based estimate from public market data. It is not financial advice.

#ifndef OSA_TAM_RUN_H
#define OSA_TAM_RUN_H

#include <signal.h>
#include <sys/wait.h>

#include <chrono>

#include "tam_chart.h"
#include "tam_page.h"

namespace tam {

using LogFn = std::function<void(const std::string &, const std::string &)>;     // (level, message)

// ---- a child process (python/osa_yahoo/ticker_serve.py, one JSON line each way)
struct Child {
  pid_t pid = -1;
  FILE *in = nullptr, *out = nullptr;            // our writing end, our reading end
  bool start(const std::vector<std::string> &argv) {
    int a[2], b[2];
    if(pipe(a) || pipe(b)) return false;
    pid = fork();
    if(pid < 0) return false;
    if(pid == 0) {
      dup2(a[0], 0); dup2(b[1], 1);
      close(a[0]); close(a[1]); close(b[0]); close(b[1]);
      std::vector<char *> v;
      for(auto &s : argv) v.push_back(const_cast<char *>(s.c_str()));
      v.push_back(nullptr);
      execvp(v[0], v.data());
      _exit(127);
    }
    close(a[0]); close(b[1]);
    in = fdopen(a[1], "w"); out = fdopen(b[0], "r");
    return in && out;
  }
  bool send(const J &j) {
    std::string line = j.dump() + "\n";
    if(fwrite(line.data(), 1, line.size(), in) != line.size()) return false;
    return fflush(in) == 0;
  }
  std::optional<J> recv() {
    std::string line;
    int c;
    while((c = fgetc(out)) != EOF) { if(c == '\n') break; line += (char)c; }
    if(line.empty() && c == EOF) return std::nullopt;
    return hold::loads(line);
  }
  void stop() {
    if(in) { J q = {{"quit", true}}; send(q); fclose(in); in = nullptr; }
    if(out) { fclose(out); out = nullptr; }
    if(pid > 0) { int st; waitpid(pid, &st, 0); pid = -1; }
  }
  ~Child() { stop(); }
};

inline Bars bars_of(const J &j) {
  Bars b;
  for(auto &x : j["index"]) b.index.push_back(x.get<std::string>());
  b.tz = j["tz"].is_string() ? j["tz"].get<std::string>() : "";
  auto col = [](const J &a) { Col c; for(auto &x : a) c.push_back(x.is_number() ? x.get<double>() : NAN); return c; };
  b.o = col(j["o"]); b.h = col(j["h"]); b.l = col(j["l"]); b.c = col(j["c"]); b.v = col(j["v"]);
  b.v_int = j["v_dtype"].is_string() && j["v_dtype"].get<std::string>().rfind("int", 0) == 0;
  return b;
}

// a frame from tam_data.h's {columns, dtypes, rows}
inline Frame frame_from_child(const J &j) {
  Frame f;
  if(!j.is_object()) return f;
  for(auto &c : j["columns"]) f.cols.push_back(c.get<std::string>());
  for(auto &d : j["dtypes"]) {
    std::string t = d.get<std::string>();
    if(t.rfind("int", 0) == 0 || t.rfind("uint", 0) == 0) f.kind.push_back(Kind::INT);
    else if(t.rfind("float", 0) == 0) f.kind.push_back(Kind::FLT);
    else if(t == "bool") f.kind.push_back(Kind::BOOL);
    else if(t.rfind("datetime64", 0) == 0) f.kind.push_back(DT);
    else f.kind.push_back(Kind::OBJ);
  }
  for(auto &r : j["rows"]) {
    J o = J::object();
    for(size_t i = 0; i < f.cols.size(); i++) {
      J v = r[i];
      if(v.is_null() && (f.kind[i] == Kind::FLT || f.kind[i] == Kind::OBJ)) v = J(NAN);
      if(f.kind[i] == Kind::FLT && v.is_number()) v = J(v.get<double>());
      o[f.cols[i]] = v;
    }
    f.rows.push_back(o);
  }
  return f;
}

// pipeline.bars_frame: every bar with its date, time, zone, prices, indicators, votes and trend; numbers rounded to 4
inline Frame bars_frame(const Bars &b, const Analysis &a) {
  Frame f;
  auto add = [&](const std::string &c, Kind k) { f.cols.push_back(c); f.kind.push_back(k); };
  add("Date", Kind::OBJ); add("Time", Kind::OBJ); add("Timezone", Kind::OBJ);
  for(const char *c : {"Open", "High", "Low", "Close"}) add(c, Kind::FLT);
  add("Volume", b.v_int ? Kind::INT : Kind::FLT);
  for(const char *c : {"SMA_50", "SMA_200", "EMA_9", "EMA_20", "VWAP", "PSAR"}) add(c, Kind::FLT);
  add("SAR_Trend", Kind::INT);
  for(const char *c : {"MACD", "MACD_Signal", "MACD_Hist", "RSI_14", "ADX_14", "Plus_DI", "Minus_DI", "ATR_14"}) add(c, Kind::FLT);
  for(const char *c : {"Vote_SAR", "Vote_MACD", "Vote_SMA", "Vote_EMA", "Vote_VWAP", "Vote_RSI", "Vote_DI", "Score"}) add(c, Kind::INT);
  add("Raw_Trend", Kind::OBJ); add("Trend", Kind::OBJ); add("Trend_Change", Kind::BOOL); add("Trend_Age", Kind::INT); add("Action", Kind::OBJ);
  auto R = [](double x) { return J(np_round(x, 4)); };
  for(size_t i = 0; i < b.size(); i++) {
    J o = J::object();
    o["Date"] = b.index[i].substr(0, 10); o["Time"] = b.index[i].substr(11, 8); o["Timezone"] = b.tz;
    o["Open"] = R(b.o[i]); o["High"] = R(b.h[i]); o["Low"] = R(b.l[i]); o["Close"] = R(b.c[i]);
    o["Volume"] = b.v_int ? J((long long)b.v[i]) : R(b.v[i]);
    o["SMA_50"] = R(a.sma50[i]); o["SMA_200"] = R(a.sma200[i]); o["EMA_9"] = R(a.ema9[i]); o["EMA_20"] = R(a.ema20[i]); o["VWAP"] = R(a.vwap[i]);
    o["PSAR"] = R(a.psar[i]); o["SAR_Trend"] = (long long)a.sar_trend[i]; o["MACD"] = R(a.macd[i]); o["MACD_Signal"] = R(a.macd_signal[i]);
    o["MACD_Hist"] = R(a.macd_hist[i]); o["RSI_14"] = R(a.rsi[i]); o["ADX_14"] = R(a.adx[i]); o["Plus_DI"] = R(a.plus_di[i]); o["Minus_DI"] = R(a.minus_di[i]);
    o["ATR_14"] = R(a.atr[i]);
    o["Vote_SAR"] = (long long)a.vote_sar[i]; o["Vote_MACD"] = (long long)a.vote_macd[i]; o["Vote_SMA"] = (long long)a.vote_sma[i];
    o["Vote_EMA"] = (long long)a.vote_ema[i]; o["Vote_VWAP"] = (long long)a.vote_vwap[i]; o["Vote_RSI"] = (long long)a.vote_rsi[i];
    o["Vote_DI"] = (long long)a.vote_di[i]; o["Score"] = (long long)a.score[i];
    o["Raw_Trend"] = a.raw_trend[i]; o["Trend"] = a.trend[i]; o["Trend_Change"] = (bool)a.trend_change[i]; o["Trend_Age"] = (long long)a.trend_age[i];
    o["Action"] = a.action[i];
    f.rows.push_back(o);
  }
  return f;
}

struct RunResult {
  std::string stamp, generated;
  std::vector<J> rows;
  std::vector<std::pair<std::string, std::string>> failed;
  fs::path summary_csv, summary_html;
};

// pipeline.analyze_ticker from the child's answer. Throws on a data error (the message is the Python's).
// who draws the report charts: the C++ (tam_chart.h, the look approved 11/19) (the Python charts rollback was removed 11/19; the
// child's matplotlib charts, the rollback); OSA_TAM_CPP_CHARTS_DIR=DIR also writes the C++ charts there (reviews)
inline std::string cpp_charts_dir() { const char *e = std::getenv("OSA_TAM_CPP_CHARTS_DIR"); return e && *e ? e : ""; }

inline J analyze_ticker(const J &ans, const Settings &s, const fs::path &root, const std::string &generated, const std::string &stamp, const LogFn &log) {
  std::string symbol = ans["symbol"].get<std::string>();
  Bars b = bars_of(ans["bars"]);
  Analysis a = calculate(b, s.adx_threshold, s.score_threshold, s.confirm_bars, s.fresh_bars, s.intraday());
  Forecast fc = forecast(b, a, s, ans["slope20"].get<double>());
  J &f = fc.f;
  log("INFO", symbol + ": trend " + f["Trend"].get<std::string>() + " for " + std::to_string(f["Trend_Age_Bars"].get<long long>()) + " bars, technical action " +
              f["Action"].get<std::string>());
  Contracts c = contracts_of(ans["contracts"]);
  std::vector<long long> atm;
  if(ans.contains("atm_rows")) for(auto &x : ans["atm_rows"]) atm.push_back(x.get<long long>());
  std::string today = py_str(ans["options_today"]);
  J options = ans["options_error"].is_null() ? analyze_options(c, f["Close"].get<double>(), py_str(ans["expirations"]), today, s, atm)
                                             : J{{"Options_Bias", "Unavailable"}};
  if(!ans["options_error"].is_null()) c = Contracts();
  Frame cat = frame_from_child(ans["catalysts"]);
  int news = 0;
  for(auto &r : cat.rows) if(py_str(jget(r, "Type")) == "News") news++;
  J info = ans["info"];
  J confirm = confirm_with_options(f, options);
  auto [gamma, by_strike] = analyze_gamma(c, b, f["Trend"].get<std::string>(), f["Close"].get<double>(), s, today);
  J shortj = analyze_short_interest(info, b, a, f["Trend"].get<std::string>(), news, s.news_days);
  J decision = squeeze_adjust(f, confirm["Options_Action"].get<std::string>(), gamma, shortj);

  std::string name = ticker_dir_name(symbol);
  J row = J::object();
  row["Ticker"] = symbol; row["Report"] = name + "/" + name + ".html"; row["Interval"] = s.interval; row["Generated"] = generated;
  merge_into(row, f); merge_into(row, confirm); merge_into(row, decision); merge_into(row, gamma); merge_into(row, shortj); merge_into(row, options);
  row["Short_Confirmation"] = short_confirmation(f["Trend"].get<std::string>(), shortj);
  std::string next = ans["next_earnings"].is_string() ? ans["next_earnings"].get<std::string>() : "";
  row["Next_Earnings"] = next.empty() ? "" : next.substr(0, 10);
  std::string end = py_str(f["Expected_End"]);
  row["Earnings_In_Window"] = !next.empty() && !end.empty() && next <= end + " 00:00:00";
  row["Catalyst_Count"] = (long long)cat.rows.size();
  row["Latest_Catalyst"] = cat.rows.empty() ? "" : py_str(jget(cat.rows.back(), "Detail"));
  merge_into(row, bullish_score(row));
  row = order_columns(row);
  {
    auto bs = num(row["Bullish_Score"]);
    log("INFO", symbol + ": final action " + py_str(row["Final_Action"]) + ", bullish score " + fixed(bs ? *bs : 0, 0) + ", options " +
                py_str(jget(options, "Options_Bias")) + " (" + py_str(confirm["Options_Confirmation"]) + "), gamma squeeze " +
                py_str(jget(gamma, "Gamma_Squeeze_Risk")) + ", short squeeze " + py_str(jget(shortj, "Short_Squeeze_Risk")));
  }

  // the CSV files
  fs::path dir = ticker_dir(root, symbol);
  std::error_code ec;
  fs::create_directories(dir, ec);
  atomic_write_csv(bars_frame(b, a), ticker_file(root, symbol, "bars", stamp, "csv"));
  atomic_write_csv(round_numbers(frame_of({row}), 4), ticker_file(root, symbol, "summary", stamp, "csv"));
  if(!c.empty()) {
    Frame cf = frame_from_child(ans["contracts"]);
    atomic_write_csv(round_numbers(cf, 6), ticker_file(root, symbol, "options", stamp, "csv"));
  }
  if(!by_strike.empty()) {
    Frame g;
    g.cols = by_strike.cols;
    for(auto &col : g.cols) {
      bool is_int = false;
      for(auto &r : by_strike.rows) { (void)r; }
      size_t i = &col - &g.cols[0];
      is_int = !by_strike.rows.empty() && is_int_v(by_strike.rows[0][i]);
      g.kind.push_back(is_int ? Kind::INT : Kind::FLT);
    }
    for(auto &r : by_strike.rows) { J o = J::object(); for(size_t i = 0; i < g.cols.size(); i++) o[g.cols[i]] = r[i]; g.rows.push_back(o); }
    atomic_write_csv(round_numbers(g, 4), ticker_file(root, symbol, "gamma_by_strike", stamp, "csv"));
  }
  atomic_write_csv(cat, ticker_file(root, symbol, "catalysts", stamp, "csv"));

  std::string trend_png, gamma_png;
  bool cpp_charts = s.charts;                       // C++ charts only (no Python charts)
  if(cpp_charts || !cpp_charts_dir().empty()) {
    try {
      chart::TrendInputs ti;
      ti.symbol = symbol; ti.generated = generated; ti.b = &b; ti.a = &a; ti.catalysts = &cat; ti.options = options;
      ti.interval = s.interval; ti.intraday = s.intraday();
      ti.plot_bars = s.plot_bars; ti.score_threshold = s.score_threshold; ti.adx_threshold = s.adx_threshold;
      ti.future_bars = std::max(fc.bars, 1);
      ti.next_earnings = next;
      J cf = f;
      std::string notes;
      for(const J *n : {&confirm["Options_Note"], &decision["Squeeze_Note"]}) if(!py_str(*n).empty()) notes += (notes.empty() ? "" : "; ") + py_str(*n);
      cf["Action"] = decision["Final_Action"];
      cf["Reason"] = py_str(f["Reason"]) + (notes.empty() ? "" : "; " + notes);
      ti.f = cf;
      double pc = jget(options, "Put_Call_Volume_Ratio").is_number() ? jget(options, "Put_Call_Volume_Ratio").get<double>() : NAN;
      std::string title = std::isfinite(pc) ? "Options P/C volume " + fixed(pc, 2) + " -> " + py_str(jget(options, "Options_Bias")) + " (" +
                                                  py_str(confirm["Options_Confirmation"]) + ")"
                                            : "Options " + py_str(jget(options, "Options_Bias"));
      title += "  |  Gamma squeeze " + py_str(jget(gamma, "Gamma_Squeeze_Risk")) + "  |  Short squeeze " + py_str(jget(shortj, "Short_Squeeze_Risk")) + " (" +
               py_str(jget(shortj, "Short_Interest_Pattern")) + ")";
      if(!next.empty()) title += "  |  Earnings " + next.substr(0, 10);
      ti.title_extra = title;
      double cw = dget(gamma, "Call_Wall");
      std::vector<std::tuple<std::string, double, std::string>> extra = {{"Call wall", cw, chart::CALL_WALL}, {"Put wall", dget(gamma, "Put_Wall"), chart::PUT_WALL},
          {"Squeeze T1", dget(decision, "Squeeze_Target_1"), chart::SQUEEZE}, {"Squeeze T2", dget(decision, "Squeeze_Target_2"), chart::SQUEEZE}};
      for(auto &e : extra) if(!(std::get<0>(e).rfind("Squeeze", 0) == 0 && std::get<1>(e) == cw)) ti.levels_extra.push_back(e);
      if(!cpp_charts_dir().empty()) {
        fs::path cd = cpp_charts_dir();
        fs::create_directories(cd, ec);
        chart::plot_trend_chart(ti, (cd / (name + "_trend.png")).string());
        chart::plot_gamma_chart(symbol, by_strike, f["Close"].get<double>(), gamma, shortj, generated, py_str(f["As_Of"]), (cd / (name + "_gamma.png")).string());
      }
      if(cpp_charts) {
        fs::path tp = ticker_file(root, symbol, "trend", stamp, "png"), gp = ticker_file(root, symbol, "gamma", stamp, "png");
        if(chart::plot_trend_chart(ti, tp.string())) {
          trend_png = tp.filename().string();
          if(chart::plot_gamma_chart(symbol, by_strike, f["Close"].get<double>(), gamma, shortj, generated, py_str(f["As_Of"]), gp.string()))
            gamma_png = gp.filename().string();
        } else log("ERROR", symbol + ": chart failed");
      }
    } catch(const std::exception &e) { log("ERROR", symbol + ": chart failed: " + e.what()); }
  }

  // the page; charts off (--no-charts): the child's chart names, if it sent any
  if(!cpp_charts && ans.contains("charts") && ans["charts"].is_object()) {
    trend_png = py_str(jget(ans["charts"], "trend_png")); if(!ans["charts"].contains("trend_png")) trend_png.clear();
    gamma_png = py_str(jget(ans["charts"], "gamma_png")); if(!ans["charts"].contains("gamma_png")) gamma_png.clear();
  }
  std::string frag = render_ticker_page(row, latest_readings(b, a), cat, trend_png, gamma_png);
  std::string page = standalone_page(ticker_title(row), frag, std::string("../") + CSS_DIR_NAME + "/" + CSS_FILE, ticker_description(row));
  hold::atomic_write(latest_fragment(root, symbol), frag);
  hold::atomic_write(ticker_file(root, symbol, "report", stamp, "html"), page);
  hold::atomic_write(latest_page(root, symbol), page);
  prune_runs(dir, s.keep_runs);
  return row;
}

// pipeline.write_summary: this run's CSV (most bullish first, pandas' own order: `order` from the child), the merged
// all-stocks summary and its page
inline std::pair<fs::path, fs::path> write_summary(const fs::path &root, const std::vector<J> &rows, const std::vector<long long> &order,
                                                   const std::string &stamp, const std::string &generated, int keep_runs, bool replace, const LogFn &log) {
  fs::path dir = root / "all_stocks" / SUMMARY_DIR_NAME;
  std::error_code ec;
  fs::create_directories(dir, ec);
  Frame run = frame_of(rows);
  Frame sorted = run;
  sorted.rows.clear();
  for(long long i : order) sorted.rows.push_back(run.rows[(size_t)i]);
  atomic_write_csv(round_numbers(sorted, 4), dir / ("all_stocks_summary_" + stamp + ".csv"));
  Frame merged = merge_summary(root, rows, replace, [&](const std::string &m) { log("WARNING", m); });
  fs::path csv = dir / SUMMARY_CSV;
  atomic_write_csv(round_numbers(merged, 4), csv);
  std::string frag = render_table_page(merged, generated, SUMMARY_TITLE, crumbs({{"All stocks", ""}}));
  hold::atomic_write(dir / "all_stocks_summary.inc.html", frag);
  fs::path html = dir / SUMMARY_HTML;
  hold::atomic_write(html, standalone_page(SUMMARY_TITLE, frag, std::string("../") + CSS_DIR_NAME + "/" + CSS_FILE, SUMMARY_DESCRIPTION));
  prune_runs(dir, keep_runs);
  return {csv, html};
}

}  // namespace tam

#endif
