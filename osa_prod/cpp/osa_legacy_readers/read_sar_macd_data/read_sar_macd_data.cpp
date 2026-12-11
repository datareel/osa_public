// ------------------------------- //
// -------- Start of File -------- //
// ------------------------------- //
// ----------------------------------------------------------- //
// C++ Source Code File
// C++ Compiler Used: GNU
// Produced By: DataReel Software Development Team
// File Creation Date: 07/17/2022
// Date Last Modified: 10/29/2026
// Copyright (c) 2001-2026 DataReel Software Development
// SPDX-License-Identifier: GPL-3.0-or-later
// ----------------------------------------------------------- //
// ------------- Program Description and Details ------------- //
// ----------------------------------------------------------- //
/*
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

Reads the SAR and MACD values from the per bar CSV files written by
the Python trend scripts in python/technical_analysis/examples/TREND
(multi_indicator_trend.py, trend_forecast.py, finviz_trend_forecast.py,
squeeze_forecast.py, options_catalyst_forecast.py and their copies):

  <TICKER>_<name>_<YYYYMMDD_HHMMSS>.csv
  name: trend, forecast_bars, finviz_forecast_bars, squeeze_forecast_bars, ...
  columns: Date,Time,Timezone,Open,High,Low,Close,Volume,...,PSAR,SAR_Trend,
           MACD,MACD_Signal,MACD_Hist,RSI_14,ADX_14,...,Score,Raw_Trend,Trend,
           Trend_Change[,Trend_Age,Action]

For every ticker the newest file is used. The last bar gives the
current values; the bar history gives the last SAR buy (SAR_Trend -1 to
1) and sell (1 to -1) flips and the last MACD signal line cross.

The older combined report format is still read:

  sar_csv1:Ticker,date,last buy signal date,last buy signal days,last short signal date,last short signal days
  macd_csv1:Ticker,date,MACD,Histogram,Signal,Volume,Open,Close,Low,High

Output:
  default         CSV with a header row
  --text          aligned text table
  --html          complete HTML page with a sortable, filterable table
  --html_fragment the same table without <html>/<body>, to add to another page
*/
// ----------------------------------------------------------- //
#include "gxdlcode.h"

#include <iostream>

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>
#include <time.h>

#include <dirent.h>
#include <sys/stat.h>
#include <fstream>
#include <list>
#include <sstream>
#include <string>
#include <filesystem>
#include <vector>

#include "m_thread.h"
#include "m_log.h"
#include "m_utils.h"

// Version number and program name
const char *VersionString = "3.00";
const char *ProgramDescription = "Read SAR and MACD Data file";
const char *ProducedBy = "DataReel Software Development";
std::string ServiceName = "sar_macd_read";
std::string ProgramName = ServiceName; // Default program name

enum SarMacdSort {
  sort_ticker = 0, sort_buy, sort_sell, sort_volume, sort_change, sort_close,
  sort_macd, sort_hist, sort_rsi, sort_adx, sort_score
};

enum SarMacdFormat { out_csv = 0, out_text, out_html, out_html_fragment };

// Set the global veriables here
int num_command_line_args = 0;
SarMacdSort sortby = sort_ticker;
int reverse_sort = 0;
int get_top_buy_signals = 0;
int get_top_sell_signals = 0;
int top_n = 0;
SarMacdFormat output_format = out_csv;
std::string html_table_title;
std::string html_table_date;
std::string quote_link = "https://finviz.com/quote.ashx?t=";
int use_quote_link = 0;

extern const char *HTML_CSS;
extern const char *HTML_JS;

// ----------------------------------------------------------- //
// Data classes
// ----------------------------------------------------------- //

// One CSV record or a CSV header
class StrArray
{
public:
  void Add(const std::string &s) { values.push_back(s); }
  void Clear() { values.clear(); }
  size_t size() const { return values.size(); }
  int Index(const char *name) const {
    for(size_t i = 0; i < values.size(); i++) if(values[i] == name) return (int)i;
    return -1;
  }
  std::string At(int i) const {
    if(i < 0 || (size_t)i >= values.size()) return std::string("");
    return values[i];
  }

public:
  std::vector<std::string> values;
};

// Latest SAR and MACD readings for one ticker
class SarMacdRow
{
public:
  SarMacdRow() { Clear(); }

  void Clear() {
    ticker.clear(); date.clear(); time.clear(); stamp.clear(); source_file.clear();
    trend.clear(); action.clear();
    buy_date.clear(); sell_date.clear(); cross_date.clear();
    open = high = low = close = volume = prev_close = 0;
    psar = macd = signal = hist = rsi = adx = score = trend_age = 0;
    has_ohlc = has_volume = has_prev_close = has_psar = has_macd = has_hist = 0;
    has_rsi = has_adx = has_score = has_trend_age = 0;
    sar_trend = 0; cross = 0;
    buy_days = sell_days = cross_days = -1;
    buy_bars = sell_bars = cross_bars = -1;
    intraday = 0; legacy = 0;
  }

  // 1 when SAR is below price (buy), -1 above (sell), 0 neutral or unknown
  int SarState() const { return sar_trend; }
  // 1 when MACD is above its signal line, -1 below, 0 equal or unknown
  int MacdState() const {
    if(!has_macd) return 0;
    return macd > signal ? 1 : (macd < signal ? -1 : 0);
  }
  // 1 when SAR and MACD agree bullish, -1 when both bearish, 0 mixed
  int Combined() const {
    int s = SarState(), m = MacdState();
    if(s > 0 && m > 0) return 1;
    if(s < 0 && m < 0) return -1;
    return 0;
  }

public:
  std::string ticker;
  std::string date;          // last bar date as written (YYYY-MM-DD or MM/DD/YYYY)
  std::string time;          // last bar time for intraday bars
  std::string stamp;         // file stamp YYYYMMDD_HHMMSS
  std::string source_file;
  std::string trend;         // Bullish, Bearish, Sideways
  std::string action;        // BUY, SELL, HOLD, ... (forecast scripts only)
  std::string buy_date, sell_date, cross_date;
  double open, high, low, close, volume, prev_close;
  double psar, macd, signal, hist, rsi, adx, score, trend_age;
  int has_ohlc, has_volume, has_prev_close, has_psar, has_macd, has_hist;
  int has_rsi, has_adx, has_score, has_trend_age;
  int sar_trend;
  int cross;              // 1 last MACD cross was up through the signal line, -1 down, 0 none found
  long buy_days, sell_days, cross_days;   // calendar days since the signal, -1 none found
  long buy_bars, sell_bars, cross_bars;   // bars since the signal, -1 none found
  int intraday;
  int legacy;             // read from a sar_csv1/macd_csv1 report
};

// Function declarations
void VersionMessage();
void HelpMessage(int short_help_menu = 0);
int ProcessArgs(int argc, char *argv[]);
int ProcessDashDashArg(std::string &arg);

// ----------------------------------------------------------- //
// File helpers
// ----------------------------------------------------------- //

// True for anything that exists and is not a folder
int IsFile(const std::string &fname)
{
  std::error_code ec;
  return std::filesystem::exists(fname, ec) && !std::filesystem::is_directory(fname, ec);
}

int IsFolder(const std::string &fname)
{
  std::error_code ec;
  return std::filesystem::is_directory(fname, ec);
}

int ReadWholeFile(const std::string &fname, std::string &contents)
{
  contents.clear();
  if(!IsFile(fname)) return 0;
  std::ifstream ifile(fname, std::ios::binary);
  if(!ifile) {
    std::cerr << "ERROR - Cannot open file " << fname << "\n";
    return 0;
  }
  std::ostringstream buf;
  buf << ifile.rdbuf();
  if(ifile.bad()) {
    std::cerr << "ERROR - Cannot read file " << fname << "\n";
    return 0;
  }
  contents = buf.str();
  return 1;
}

// First line of a file, used to tell trend CSV files from other files.
// Stops at the first line break and reads at most 8191 characters.
int ReadFirstLine(const std::string &fname, std::string &line)
{
  line.clear();
  std::ifstream ifile(fname, std::ios::binary);
  if(!ifile) return 0;
  std::getline(ifile, line);
  size_t cr = line.find('\r');
  if(cr != std::string::npos) line.erase(cr);
  if(line.length() > 8191) line.erase(8191);
  return 1;
}

std::string JoinPath(const std::string &dir, const std::string &name)
{
  std::string path = dir;
  if(path.empty()) return name;
  if(path[path.length()-1] != '/') str_append(path, "/");
  str_append(path, name);
  return path;
}

std::string BaseName(const std::string &path)
{
  int last = -1;
  for(unsigned i = 0; i < path.length(); i++) if(path[i] == '/') last = (int)i;
  if(last < 0) return path;
  return path.substr((size_t)last + 1);
}

// Matches <TICKER>_<name>_<YYYYMMDD_HHMMSS>.csv
int ParseBarFileName(const std::string &name, std::string &ticker, std::string &stamp)
{
  unsigned n = name.length();
  if(n < 1 + 1 + 1 + 1 + 15 + 4) return 0;
  const char *p = name.c_str();
  if(strcmp(p + n - 4, ".csv") != 0) return 0;
  const char *s = p + n - 4 - 15;
  for(int i = 0; i < 15; i++) {
    if(i == 8) { if(s[i] != '_') return 0; }
    else if(s[i] < '0' || s[i] > '9') return 0;
  }
  if(*(s - 1) != '_') return 0;
  const char *u = strchr(p, '_');
  if(!u || u == p || u >= s - 1) return 0;   // need a ticker and a name between the underscores
  ticker = to_upper(std::string(p, (size_t)(u - p)));
  stamp.assign(s, 15);
  return 1;
}

// ----------------------------------------------------------- //
// CSV reading (RFC 4180: quoted fields, doubled quotes, line breaks in quotes)
// ----------------------------------------------------------- //

int ParseCSV(const std::string &text, std::list<StrArray> &records)
{
  const char *p = text.c_str();
  unsigned n = text.length(), i = 0;
  if(n >= 3 && (unsigned char)p[0] == 0xEF && (unsigned char)p[1] == 0xBB && (unsigned char)p[2] == 0xBF) i = 3;

  StrArray record;
  std::string field;
  int in_quotes = 0, field_started = 0;
  while(i < n) {
    char c = p[i];
    if(in_quotes) {
      if(c == '"') {
        if(i + 1 < n && p[i+1] == '"') { str_append(field, '"'); i += 2; continue; }
        in_quotes = 0; i++; continue;
      }
      str_append(field, c); i++; continue;
    }
    if(c == '"') { in_quotes = 1; field_started = 1; i++; continue; }
    if(c == ',') { record.Add(field); field.clear(); field_started = 0; i++; continue; }
    if(c == '\r' || c == '\n') {
      if(c == '\r' && i + 1 < n && p[i+1] == '\n') i++;
      i++;
      if(record.size() > 0 || field_started || !field.empty()) {
        record.Add(field);
        records.push_back(record);
      }
      record.Clear(); field.clear(); field_started = 0;
      continue;
    }
    str_append(field, c); field_started = 1; i++;
  }
  if(record.size() > 0 || field_started || !field.empty()) {
    record.Add(field);
    records.push_back(record);
  }
  return 1;
}

// float(value) that returns 0 for blanks and NaN
int Number(const std::string &s, double &v)
{
  const char *p = s.c_str();
  while(*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n') p++;
  if(*p == 0) return 0;
  char *end;
  v = strtod(p, &end);
  if(end == p) return 0;
  while(*end == ' ' || *end == '\t' || *end == '\r' || *end == '\n') end++;
  if(*end != 0) return 0;
  if(isnan(v) || isinf(v)) return 0;
  return 1;
}

// Days since 1970-01-01 for YYYY-MM-DD or MM/DD/YYYY, -1 when the date cannot be read
long DayNumber(const std::string &date)
{
  int y = 0, m = 0, d = 0;
  const char *p = date.c_str();
  while(*p == ' ') p++;
  if(sscanf(p, "%d-%d-%d", &y, &m, &d) != 3 || y < 1000) {
    if(sscanf(p, "%d/%d/%d", &m, &d, &y) != 3) return -1;
  }
  if(m < 1 || m > 12 || d < 1 || d > 31) return -1;
  // Days from civil (proleptic Gregorian calendar)
  y -= m <= 2;
  long era = (y >= 0 ? y : y - 399) / 400;
  long yoe = (long)(y - era * 400);
  long doy = (153 * (m + (m > 2 ? -3 : 9)) + 2) / 5 + d - 1;
  long doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
  return era * 146097 + doe - 719468;
}

long DaysBetween(const std::string &from, const std::string &to)
{
  long a = DayNumber(from), b = DayNumber(to);
  if(a < 0 || b < 0 || b < a) return -1;
  return b - a;
}

// ----------------------------------------------------------- //
// Trend bar CSV files
// ----------------------------------------------------------- //

const char *REQUIRED_COLUMNS[] = { "Date", "Close", "PSAR", "SAR_Trend", "MACD", "MACD_Signal", "MACD_Hist", 0 };

int IsBarHeader(const StrArray &header)
{
  for(int i = 0; REQUIRED_COLUMNS[i]; i++) if(header.Index(REQUIRED_COLUMNS[i]) < 0) return 0;
  return header.Index("Ticker") < 0;   // run summaries have one row per ticker, not bars
}

int IsBarFile(const std::string &path)
{
  std::string line;
  if(!ReadFirstLine(path, line)) return 0;
  std::list<StrArray> records;
  ParseCSV(line, records);
  if(records.empty()) return 0;
  return IsBarHeader(records.front());
}

// HH:MM from HH:MM:SS
std::string HourMinute(const std::string &t)
{
  return t.substr(0, 5);
}

std::string BarWhen(const StrArray &rec, int c_date, int c_time, int intraday)
{
  std::string when = rec.At(c_date);
  std::string t = rec.At(c_time);
  if(intraday && t.length() >= 5) { str_append(when, " "); str_append(when, HourMinute(t)); }
  return when;
}

// Reads one trend bar CSV file into row. Returns 0 when the file has no usable bars.
int ReadBarFile(const std::string &path, const std::string &ticker, const std::string &stamp, SarMacdRow &row)
{
  std::string text;
  if(!ReadWholeFile(path, text)) return 0;
  std::list<StrArray> records;
  ParseCSV(text, records);
  if(records.empty() || !IsBarHeader(records.front())) {
    std::cerr << "WARNING - Not a trend bar CSV file (needs Date, Close, PSAR, SAR_Trend, MACD, MACD_Signal, MACD_Hist): "
              << path << "\n";
    return 0;
  }
  const StrArray &h = records.front();
  int c_date = h.Index("Date"), c_time = h.Index("Time");
  int c_open = h.Index("Open"), c_high = h.Index("High"), c_low = h.Index("Low"), c_close = h.Index("Close");
  int c_vol = h.Index("Volume"), c_psar = h.Index("PSAR"), c_sar = h.Index("SAR_Trend");
  int c_macd = h.Index("MACD"), c_sig = h.Index("MACD_Signal"), c_hist = h.Index("MACD_Hist");
  int c_rsi = h.Index("RSI_14"), c_adx = h.Index("ADX_14"), c_score = h.Index("Score");
  int c_trend = h.Index("Trend"), c_age = h.Index("Trend_Age"), c_action = h.Index("Action");

  // Bars with a date and a close, in file order (oldest first)
  std::vector<const StrArray *> bars;
  double v;
  int intraday = 0;
  for(auto r = std::next(records.begin()); r != records.end(); ++r) {
    if(r->At(c_date).empty() || !Number(r->At(c_close), v)) continue;
    std::string t = r->At(c_time);
    if(!t.empty() && t != "00:00:00") intraday = 1;
    bars.push_back(&*r);
  }
  unsigned nb = (unsigned)bars.size();
  if(nb == 0) return 0;

  // Last SAR flips and the last MACD signal line cross
  int buy_i = -1, sell_i = -1, cross_i = -1, cross_dir = 0;
  double prev_sar = 0, prev_diff = 0;
  int has_prev_sar = 0, has_prev_diff = 0;
  for(unsigned i = 0; i < nb; i++) {
    double s, m, g;
    if(Number(bars[i]->At(c_sar), s)) {
      if(has_prev_sar) {
        if(prev_sar < 0 && s > 0) buy_i = (int)i;
        if(prev_sar > 0 && s < 0) sell_i = (int)i;
      }
      prev_sar = s; has_prev_sar = 1;
    }
    if(Number(bars[i]->At(c_macd), m) && Number(bars[i]->At(c_sig), g)) {
      double diff = m - g;
      if(has_prev_diff) {
        if(prev_diff <= 0 && diff > 0) { cross_i = (int)i; cross_dir = 1; }
        if(prev_diff >= 0 && diff < 0) { cross_i = (int)i; cross_dir = -1; }
      }
      prev_diff = diff; has_prev_diff = 1;
    }
    else has_prev_diff = 0;
  }

  const StrArray &last = *bars[nb - 1];
  row.Clear();
  row.ticker = ticker;
  row.stamp = stamp;
  row.source_file = BaseName(path);
  row.intraday = intraday;
  row.date = last.At(c_date);
  if(intraday) row.time = last.At(c_time);

  double o, hi, lo, cl;
  Number(last.At(c_close), cl); row.close = cl;
  if(Number(last.At(c_open), o) && Number(last.At(c_high), hi) && Number(last.At(c_low), lo)) {
    row.open = o; row.high = hi; row.low = lo; row.has_ohlc = 1;
  }
  if(Number(last.At(c_vol), v)) { row.volume = v; row.has_volume = 1; }
  if(nb > 1 && Number(bars[nb - 2]->At(c_close), v)) { row.prev_close = v; row.has_prev_close = 1; }
  if(Number(last.At(c_psar), v)) { row.psar = v; row.has_psar = 1; }
  if(Number(last.At(c_sar), v)) row.sar_trend = v > 0 ? 1 : (v < 0 ? -1 : 0);
  double m, g;
  if(Number(last.At(c_macd), m) && Number(last.At(c_sig), g)) { row.macd = m; row.signal = g; row.has_macd = 1; }
  if(Number(last.At(c_hist), v)) { row.hist = v; row.has_hist = 1; }
  else if(row.has_macd) { row.hist = row.macd - row.signal; row.has_hist = 1; }
  if(Number(last.At(c_rsi), v)) { row.rsi = v; row.has_rsi = 1; }
  if(Number(last.At(c_adx), v)) { row.adx = v; row.has_adx = 1; }
  if(Number(last.At(c_score), v)) { row.score = v; row.has_score = 1; }
  if(Number(last.At(c_age), v)) { row.trend_age = v; row.has_trend_age = 1; }
  row.trend = last.At(c_trend);
  row.action = last.At(c_action);

  if(buy_i >= 0) {
    row.buy_date = BarWhen(*bars[buy_i], c_date, c_time, intraday);
    row.buy_days = DaysBetween(bars[buy_i]->At(c_date), row.date);
    row.buy_bars = (long)(nb - 1 - (unsigned)buy_i);
  }
  if(sell_i >= 0) {
    row.sell_date = BarWhen(*bars[sell_i], c_date, c_time, intraday);
    row.sell_days = DaysBetween(bars[sell_i]->At(c_date), row.date);
    row.sell_bars = (long)(nb - 1 - (unsigned)sell_i);
  }
  if(cross_i >= 0) {
    row.cross = cross_dir;
    row.cross_date = BarWhen(*bars[cross_i], c_date, c_time, intraday);
    row.cross_days = DaysBetween(bars[cross_i]->At(c_date), row.date);
    row.cross_bars = (long)(nb - 1 - (unsigned)cross_i);
  }
  return 1;
}

// ----------------------------------------------------------- //
// Older combined report format (sar_csv1: and macd_csv1: lines)
// ----------------------------------------------------------- //

SarMacdRow *FindTicker(std::list<SarMacdRow> &rows, const std::string &ticker)
{
  for(SarMacdRow &row : rows) if(row.ticker == ticker) return &row;
  return 0;
}

int ReadLegacyFile(const std::string &path, std::list<SarMacdRow> &rows)
{
  std::string text;
  if(!ReadWholeFile(path, text)) return 0;
  std::list<StrArray> lines;
  ParseCSV(text, lines);
  unsigned line_number = 0, found = 0;
  for(const StrArray &line : lines) {
    line_number++;
    StrArray rec = line;
    if(rec.size() == 0) continue;
    std::string first = rec.values[0];
    int is_sar = first.find("sar_csv1:") != std::string::npos, is_macd = first.find("macd_csv1:") != std::string::npos;
    if(!is_sar && !is_macd) continue;
    FilterString(first, is_sar ? "sar_csv1:" : "macd_csv1:");
    TrimLeadingChar(first, ' '); TrimTrailingChar(first, ' ');
    rec.values[0] = first;
    if((is_sar && rec.size() != 6) || (is_macd && rec.size() != 10)) {
      std::cerr << "ERROR - " << (is_sar ? "SAR" : "MACD") << " parse error on line " << line_number << "\n";
      continue;
    }
    std::string ticker = to_upper(rec.values[0]);
    SarMacdRow *row = FindTicker(rows, ticker);
    if(!row) {
      SarMacdRow fresh;
      fresh.ticker = ticker; fresh.legacy = 1; fresh.source_file = BaseName(path);
      rows.push_back(fresh);
      row = &rows.back();
    }
    double v;
    row->date = rec.values[1];
    if(is_sar) {
      //          Ticker,date,last buy signal date,last buy signal days,last short signal date,last short signal days
      row->buy_date = rec.values[2];
      row->buy_days = Number(rec.values[3], v) ? (long)v : -1;
      row->sell_date = rec.values[4];
      row->sell_days = Number(rec.values[5], v) ? (long)v : -1;
      row->buy_bars = row->buy_days; row->sell_bars = row->sell_days;
      if(row->buy_days >= 0 && row->sell_days >= 0) {
        row->sar_trend = row->buy_days < row->sell_days ? 1 : (row->sell_days < row->buy_days ? -1 : 0);
      }
    }
    else {
      //           Ticker,date,MACD,Histogram,Signal,Volume,Open,Close,Low,High
      double m, h, s, o, c, lo, hi;
      if(Number(rec.values[2], m) && Number(rec.values[4], s)) { row->macd = m; row->signal = s; row->has_macd = 1; }
      if(Number(rec.values[3], h)) { row->hist = h; row->has_hist = 1; }
      if(Number(rec.values[5], v)) { row->volume = v; row->has_volume = 1; }
      if(Number(rec.values[6], o) && Number(rec.values[7], c) && Number(rec.values[8], lo) && Number(rec.values[9], hi)) {
        row->open = o; row->close = c; row->low = lo; row->high = hi; row->has_ohlc = 1;
      }
    }
    found++;
  }
  return found > 0;
}

// ----------------------------------------------------------- //
// Input discovery
// ----------------------------------------------------------- //

class BarFile
{
public:
public:
  std::string path, ticker, stamp;
};

// Keeps the list newest first so the first readable file per ticker wins
void AddBarFile(std::list<BarFile> &files, const std::string &path, const std::string &ticker, const std::string &stamp)
{
  BarFile f;
  f.path = path; f.ticker = ticker; f.stamp = stamp;
  auto node = files.begin();
  while(node != files.end()) {
    if(node->path == path) return;   // already listed
    if(strcmp(node->stamp.c_str(), stamp.c_str()) < 0) break;
    ++node;
  }
  files.insert(node, f);
}

void ScanFolder(std::list<BarFile> &files, const std::string &dir)
{
  DIR *dirp = opendir(dir.c_str());
  if(!dirp) {
    std::cerr << "ERROR - Cannot open folder " << dir.c_str() << "\n";
    return;
  }
  dirent *entry;
  while((entry = readdir(dirp)) != 0) {
    std::string name(entry->d_name), ticker, stamp;
    if(ParseBarFileName(name, ticker, stamp)) AddBarFile(files, JoinPath(dir, name), ticker, stamp);
  }
  closedir(dirp);
}

// ----------------------------------------------------------- //
// Formatting helpers
// ----------------------------------------------------------- //

std::string Esc(const std::string &s)
{
  std::string out;
  for(unsigned i = 0; i < s.length(); i++) {
    char c = s[i];
    switch(c) {
      case '&': str_append(out, "&amp;"); break;
      case '<': str_append(out, "&lt;"); break;
      case '>': str_append(out, "&gt;"); break;
      case '"': str_append(out, "&quot;"); break;
      case '\'': str_append(out, "&#x27;"); break;
      default: str_append(out, c); break;
    }
  }
  return out;
}

std::string Fixed(double v, int decimals, int thousands = 0, int plus = 0)
{
  char fmt[16], buf[512];
  snprintf(fmt, sizeof(fmt), plus ? "%%+.%df" : "%%.%df", decimals);
  snprintf(buf, sizeof(buf), fmt, v);
  if(strcmp(buf, "-0.00") == 0 || strcmp(buf, "-0.0") == 0 || strcmp(buf, "-0") == 0) {
    snprintf(buf, sizeof(buf), fmt, 0.0);   // no negative zero
  }
  std::string s(buf);
  if(!thousands) return s;

  // Insert commas into the integer digits
  const char *b = buf;
  std::string sign, digits, rest;
  if(*b == '-' || *b == '+') { str_append(sign, *b); b++; }
  while(*b >= '0' && *b <= '9') { str_append(digits, *b); b++; }
  rest = b;
  std::string grouped;
  unsigned len = digits.length();
  for(unsigned i = 0; i < len; i++) {
    str_append(grouped, digits[i]);
    unsigned left = len - i - 1;
    if(left > 0 && left % 3 == 0) str_append(grouped, ",");
  }
  std::string out;
  str_append(out, sign, grouped, rest);
  return out;
}

std::string Suffix(const std::string &s, const char *suffix)
{
  std::string out = s;
  str_append(out, suffix);
  return out;
}

// Raw value for CSV output and HTML sort keys
std::string Raw(double v)
{
  char buf[64];
  snprintf(buf, sizeof(buf), "%.10g", v);
  return std::string(buf);
}

std::string Price(double v)
{
  return Fixed(v, fabs(v) < 1 ? 4 : 2, 1);
}

// MACD values run from fractions of a cent on penny stocks to dollars on large caps
std::string Indicator(double v)
{
  double a = fabs(v);
  return Fixed(v, a < 0.1 ? 4 : (a < 1 ? 3 : 2));
}

std::string CompactVolume(double v)
{
  if(v >= 1e9) return Suffix(Fixed(v / 1e9, 2), "B");
  if(v >= 1e6) return Suffix(Fixed(v / 1e6, 2), "M");
  if(v >= 1e3) return Suffix(Fixed(v / 1e3, 1), "K");
  return Fixed(v, 0);
}

int HasChange(const SarMacdRow &r) { return r.has_prev_close && r.prev_close != 0; }
double ChangePct(const SarMacdRow &r) { return (r.close / r.prev_close - 1) * 100; }
int HasOpenClose(const SarMacdRow &r) { return r.has_ohlc && r.open != 0; }
double OpenClosePct(const SarMacdRow &r) { return (r.close - r.open) / r.open * 100; }
int HasHighLow(const SarMacdRow &r) { return r.has_ohlc && r.high != 0; }
double HighLowPct(const SarMacdRow &r) { return (r.high - r.low) / r.high * 100; }
double OpenHighPct(const SarMacdRow &r) { return (r.high - r.open) / r.high * 100; }

const char *SarText(int s) { return s > 0 ? "Buy" : (s < 0 ? "Sell" : "Neutral"); }
const char *CombinedText(int c) { return c > 0 ? "Bullish" : (c < 0 ? "Bearish" : "Mixed"); }

std::string When(const SarMacdRow &r)
{
  std::string w = r.date;
  if(r.intraday && r.time.length() >= 5) { str_append(w, " "); str_append(w, HourMinute(r.time)); }
  return w;
}

// "3d ago" for daily bars, "12 bars ago" for intraday bars, "today" for the last bar
std::string Ago(const SarMacdRow &r, long days, long bars)
{
  std::string s;
  if(r.intraday) {
    if(bars < 0) return s;
    if(bars == 0) str_append(s, "this bar");
    else str_append(s, bars, (bars == 1 ? " bar ago" : " bars ago"));
    return s;
  }
  if(days < 0) return s;
  if(days == 0) str_append(s, "today");
  else str_append(s, days, "d ago");
  return s;
}

// ----------------------------------------------------------- //
// Sorting and filtering
// ----------------------------------------------------------- //

// Sort key for rows; has = 0 puts the row last whatever the direction
double SortKey(const SarMacdRow &r, int &has)
{
  has = 1;
  switch(sortby) {
    case sort_buy:    has = r.buy_bars >= 0; return (double)r.buy_bars;
    case sort_sell:   has = r.sell_bars >= 0; return (double)r.sell_bars;
    case sort_volume: has = r.has_volume; return r.volume;
    case sort_change: has = HasChange(r); return has ? ChangePct(r) : 0;
    case sort_close:  has = r.has_ohlc || r.close != 0; return r.close;
    case sort_macd:   has = r.has_macd; return r.macd;
    case sort_hist:   has = r.has_hist; return r.hist;
    case sort_rsi:    has = r.has_rsi; return r.rsi;
    case sort_adx:    has = r.has_adx; return r.adx;
    case sort_score:  has = r.has_score; return r.score;
    default: break;
  }
  return 0;
}

// Days since a signal sort most recent first; the other numbers sort largest first
int DefaultAscending()
{
  return sortby == sort_ticker || sortby == sort_buy || sortby == sort_sell;
}

int CompareRows(const SarMacdRow &a, const SarMacdRow &b)
{
  int result = 0;
  if(sortby != sort_ticker) {
    int ha, hb;
    double ka = SortKey(a, ha), kb = SortKey(b, hb);
    if(ha != hb) return ha ? -1 : 1;   // blanks last
    if(ha) {
      result = ka < kb ? -1 : (ka > kb ? 1 : 0);
      if(!DefaultAscending()) result = -result;
      if(reverse_sort) result = -result;
    }
  }
  if(result == 0) {
    result = strcmp(a.ticker.c_str(), b.ticker.c_str());
    result = result < 0 ? -1 : (result > 0 ? 1 : 0);
    if(sortby == sort_ticker && reverse_sort) result = -result;
  }
  return result;
}

void SortRows(SarMacdRow **rows, unsigned n)
{
  for(unsigned i = 1; i < n; i++) {
    SarMacdRow *x = rows[i]; int j = (int)i - 1;
    while(j >= 0 && CompareRows(*rows[j], *x) > 0) { rows[j+1] = rows[j]; j--; }
    rows[j+1] = x;
  }
}

// --buy_signals: SAR below price and MACD at or above signal. --sell_signals: the opposite.
int Selected(const SarMacdRow &r)
{
  if(get_top_buy_signals) return r.SarState() > 0 && r.has_macd && r.macd >= r.signal;
  if(get_top_sell_signals) return r.SarState() < 0 && r.has_macd && r.signal > r.macd;
  return 1;
}

// ----------------------------------------------------------- //
// CSV and text output
// ----------------------------------------------------------- //

std::string CSVField(const std::string &s)
{
  if(s.find_first_of(",\"\n\r") == std::string::npos) return s;
  std::string out = "\"";
  for(unsigned i = 0; i < s.length(); i++) { if(s[i] == '"') str_append(out, '"'); str_append(out, s[i]); }
  str_append(out, "\"");
  return out;
}

std::string Opt(int has, double v)
{
  if(!has) return std::string("");
  return Raw(v);
}

std::string OptLong(long v)
{
  std::string s;
  if(v >= 0) str_append(s, v);
  return s;
}

void PrintCSV(SarMacdRow **rows, unsigned n)
{
  std::cout << "Ticker,Date,Time,Close,Change_Pct,Volume,Open,High,Low,PSAR,SAR_Trend,SAR_Signal,"
            << "SAR_Buy_Date,SAR_Buy_Days,SAR_Buy_Bars,SAR_Sell_Date,SAR_Sell_Days,SAR_Sell_Bars,"
            << "MACD,MACD_Signal,MACD_Hist,MACD_Cross,MACD_Cross_Date,MACD_Cross_Days,MACD_Cross_Bars,"
            << "Combined_Signal,RSI_14,ADX_14,Score,Trend,Trend_Age,Action,"
            << "Open_Close_Pct,High_Low_Pct,Open_High_Pct,Source_File\n";
  for(unsigned i = 0; i < n; i++) {
    const SarMacdRow &r = *rows[i];
    std::string line, sar;
    if(r.sar_trend != 0) str_append(sar, r.sar_trend);
    str_append(line, CSVField(r.ticker), ",", CSVField(r.date), ",", CSVField(r.time), ",",
                     Opt(r.has_ohlc || r.close != 0, r.close), ",", Opt(HasChange(r), HasChange(r) ? ChangePct(r) : 0), ",",
                     Opt(r.has_volume, r.volume), ",",
                     Opt(r.has_ohlc, r.open), ",", Opt(r.has_ohlc, r.high), ",", Opt(r.has_ohlc, r.low), ",",
                     Opt(r.has_psar, r.psar), ",", sar, ",", SarText(r.sar_trend), ",",
                     CSVField(r.buy_date), ",", OptLong(r.buy_days), ",", OptLong(r.buy_bars), ",",
                     CSVField(r.sell_date), ",", OptLong(r.sell_days), ",", OptLong(r.sell_bars), ",",
                     Opt(r.has_macd, r.macd), ",", Opt(r.has_macd, r.signal), ",", Opt(r.has_hist, r.hist), ",",
                     (r.cross > 0 ? "Up" : (r.cross < 0 ? "Down" : "")), ",", CSVField(r.cross_date), ",",
                     OptLong(r.cross_days), ",", OptLong(r.cross_bars), ",",
                     CombinedText(r.Combined()), ",", Opt(r.has_rsi, r.rsi), ",", Opt(r.has_adx, r.adx), ",",
                     Opt(r.has_score, r.score), ",", CSVField(r.trend), ",", Opt(r.has_trend_age, r.trend_age), ",",
                     CSVField(r.action), ",",
                     Opt(HasOpenClose(r), HasOpenClose(r) ? OpenClosePct(r) : 0), ",",
                     Opt(HasHighLow(r), HasHighLow(r) ? HighLowPct(r) : 0), ",",
                     Opt(HasHighLow(r), HasHighLow(r) ? OpenHighPct(r) : 0), ",",
                     CSVField(r.source_file));
    std::cout << line.c_str() << "\n";
  }
}

std::string Pad(const std::string &s, unsigned width, int right = 0)
{
  std::string out;
  unsigned len = s.length();
  if(right) { for(unsigned i = len; i < width; i++) str_append(out, " "); str_append(out, s); }
  else { str_append(out, s); for(unsigned i = len; i < width; i++) str_append(out, " "); }
  return out;
}

std::string Dash(int has, const std::string &s) { return has ? s : std::string("-"); }

void PrintText(SarMacdRow **rows, unsigned n)
{
  std::string line;
  str_append(line, Pad("Ticker", 8), Pad("Date", 17), Pad("Close", 11, 1), Pad("Chg%", 8, 1), Pad("Volume", 9, 1),
                   "  ", Pad("SAR", 8), Pad("Buy ago", 12), Pad("Sell ago", 12),
                   Pad("MACD", 10, 1), Pad("Signal", 10, 1), Pad("Hist", 10, 1), "  ", Pad("Cross", 16),
                   Pad("RSI", 6, 1), Pad("ADX", 6, 1), Pad("Score", 6, 1), "  ", Pad("Trend", 9), "Signal");
  std::cout << line.c_str() << "\n";
  for(unsigned i = 0; i < n; i++) {
    const SarMacdRow &r = *rows[i];
    std::string cross;
    if(r.cross) str_append(cross, (r.cross > 0 ? "Up " : "Down "), Ago(r, r.cross_days, r.cross_bars));
    line.clear();
    str_append(line, Pad(r.ticker, 8), Pad(When(r), 17), Pad(Price(r.close), 11, 1),
                     Pad(Dash(HasChange(r), HasChange(r) ? Fixed(ChangePct(r), 2, 0, 1) : std::string("")), 8, 1),
                     Pad(Dash(r.has_volume, CompactVolume(r.volume)), 9, 1), "  ",
                     Pad(SarText(r.sar_trend), 8),
                     Pad(Dash(r.buy_bars >= 0, Ago(r, r.buy_days, r.buy_bars)), 12),
                     Pad(Dash(r.sell_bars >= 0, Ago(r, r.sell_days, r.sell_bars)), 12),
                     Pad(Dash(r.has_macd, Indicator(r.macd)), 10, 1), Pad(Dash(r.has_macd, Indicator(r.signal)), 10, 1),
                     Pad(Dash(r.has_hist, Indicator(r.hist)), 10, 1), "  ", Pad(Dash(r.cross != 0, cross), 16),
                     Pad(Dash(r.has_rsi, Fixed(r.rsi, 1)), 6, 1), Pad(Dash(r.has_adx, Fixed(r.adx, 1)), 6, 1),
                     Pad(Dash(r.has_score, Fixed(r.score, 0, 0, 1)), 6, 1), "  ",
                     Pad(Dash(!r.trend.empty(), r.trend), 9), CombinedText(r.Combined()));
    std::cout << line.c_str() << "\n";
  }
}

// ----------------------------------------------------------- //
// HTML output
// ----------------------------------------------------------- //

// Table columns; a column is left out when no row has data for it
enum HtmlCol {
  col_ticker = 0, col_signal, col_close, col_change, col_volume, col_sar, col_buy, col_sell,
  col_macd, col_macd_signal, col_hist, col_cross, col_rsi, col_adx, col_score, col_trend,
  col_range, col_open_close, col_count
};

struct HtmlColInfo {
  const char *label;
  const char *tip;
  int numeric;
  int first_ascending;   // first click sorts ascending (days since a signal: most recent first)
};

const HtmlColInfo HTML_COLS[col_count] = {
  { "Ticker", "Ticker symbol", 0, 1 },
  { "Signal", "Bullish when SAR is below price and MACD is above its signal line, bearish when both are the other way, mixed otherwise", 1, 0 },
  { "Close", "Last close", 1, 0 },
  { "Chg %", "Change from the previous bar's close", 1, 0 },
  { "Volume", "Volume of the last bar", 1, 0 },
  { "SAR", "Parabolic SAR: Buy when the SAR dot is below price, Sell when above. The number is the SAR level", 1, 0 },
  { "SAR buy", "Last SAR buy flip (dots moved below price)", 1, 1 },
  { "SAR sell", "Last SAR sell flip (dots moved above price)", 1, 1 },
  { "MACD", "MACD (12, 26); green above its signal line, red below", 1, 0 },
  { "Signal line", "MACD signal line (9)", 1, 0 },
  { "Histogram", "MACD minus its signal line", 1, 0 },
  { "MACD cross", "Last time MACD crossed its signal line", 1, 1 },
  { "RSI", "RSI (14)", 1, 0 },
  { "ADX", "ADX (14) trend strength; below 20 is a weak trend", 1, 0 },
  { "Score", "Trend score: sum of 7 indicator votes, -7 to +7", 1, 0 },
  { "Trend", "Confirmed trend from the trend script", 0, 0 },
  { "Day range %", "High to low range as a percent of the high", 1, 0 },
  { "Open/Close %", "Open to close move of the last bar", 1, 0 },
};

std::string Cell(const std::string &sort_value, const std::string &content, const char *cls = "")
{
  std::string out;
  str_append(out, "<td");
  if(cls && *cls) str_append(out, " class=\"", cls, "\"");
  str_append(out, " data-v=\"", Esc(sort_value), "\">", content, "</td>");
  return out;
}

std::string Blank() { return std::string("<td data-v=\"\"><span class=\"na\">&ndash;</span></td>"); }

std::string Badge(const char *text, const char *cls)
{
  std::string out;
  str_append(out, "<span class=\"badge ", cls, "\">", text, "</span>");
  return out;
}

std::string SignedSpan(double v, const std::string &text)
{
  std::string out;
  str_append(out, "<span class=\"", (v > 0 ? "up" : (v < 0 ? "down" : "flat")), "\">", text, "</span>");
  return out;
}

std::string SignalAgo(const SarMacdRow &r, const std::string &date, long days, long bars)
{
  if(bars < 0) return Blank();
  std::string content, key;
  str_append(content, "<span class=\"ago\">", Esc(Ago(r, days, bars)), "</span><span class=\"sub\">", Esc(date), "</span>");
  str_append(key, bars);
  return Cell(key, content, "num");
}

// Histogram value with a small bar scaled to the largest histogram in the table
std::string HistCell(const SarMacdRow &r, double max_abs_hist)
{
  if(!r.has_hist) return Blank();
  double width = max_abs_hist > 0 ? fabs(r.hist) / max_abs_hist * 100 : 0;
  if(width > 100) width = 100;
  std::string content;
  str_append(content, "<span class=\"hist\"><span class=\"hbar ", (r.hist >= 0 ? "pos" : "neg"), "\"><i style=\"width:",
                      Fixed(width, 0), "%\"></i></span>", SignedSpan(r.hist, Indicator(r.hist)), "</span>");
  return Cell(Raw(r.hist), content, "num");
}

std::string HtmlRow(const SarMacdRow &r, const int *show, double max_abs_hist)
{
  int combined = r.Combined();
  std::string row;
  str_append(row, "<tr data-sig=\"", (combined > 0 ? "bull" : (combined < 0 ? "bear" : "mixed")), "\" data-sar=\"",
                  (r.sar_trend > 0 ? "buy" : (r.sar_trend < 0 ? "sell" : "none")), "\" data-t=\"", Esc(r.ticker), "\"");
  if(r.MacdState() > 0) str_append(row, " data-macdup=\"1\"");
  str_append(row, ">");

  for(int c = 0; c < col_count; c++) {
    if(!show[c]) continue;
    std::string content;
    switch(c) {
      case col_ticker:
        if(use_quote_link) {
          str_append(content, "<a href=\"", Esc(quote_link), Esc(r.ticker), "\" target=\"_blank\" rel=\"noopener\">",
                              Esc(r.ticker), "</a>");
        }
        else str_append(content, Esc(r.ticker));
        str_append(content, "<span class=\"sub\">", Esc(When(r)), "</span>");
        str_append(row, Cell(r.ticker, content, "tk"));
        break;
      case col_signal: {
        std::string key; str_append(key, combined);
        str_append(row, Cell(key, Badge(CombinedText(combined), combined > 0 ? "bull" : (combined < 0 ? "bear" : "mixed"))));
        break;
      }
      case col_close:
        if(!(r.has_ohlc || r.close != 0)) { str_append(row, Blank()); break; }
        str_append(row, Cell(Raw(r.close), Price(r.close), "num"));
        break;
      case col_change:
        if(!HasChange(r)) { str_append(row, Blank()); break; }
        str_append(row, Cell(Raw(ChangePct(r)), SignedSpan(ChangePct(r), Suffix(Fixed(ChangePct(r), 2, 0, 1), "%")), "num"));
        break;
      case col_volume:
        if(!r.has_volume) { str_append(row, Blank()); break; }
        str_append(content, "<span title=\"", Fixed(r.volume, 0, 1), "\">", CompactVolume(r.volume), "</span>");
        str_append(row, Cell(Raw(r.volume), content, "num"));
        break;
      case col_sar: {
        std::string key; str_append(key, r.sar_trend);
        str_append(content, Badge(SarText(r.sar_trend), r.sar_trend > 0 ? "bull" : (r.sar_trend < 0 ? "bear" : "mixed")));
        if(r.has_psar) str_append(content, "<span class=\"sub\">", Price(r.psar), "</span>");
        str_append(row, Cell(key, content));
        break;
      }
      case col_buy:  str_append(row, SignalAgo(r, r.buy_date, r.buy_days, r.buy_bars)); break;
      case col_sell: str_append(row, SignalAgo(r, r.sell_date, r.sell_days, r.sell_bars)); break;
      case col_macd: {
        if(!r.has_macd) { str_append(row, Blank()); break; }
        int m = r.MacdState();
        str_append(row, Cell(Raw(r.macd), SignedSpan(m, Indicator(r.macd)), "num"));
        break;
      }
      case col_macd_signal:
        if(!r.has_macd) { str_append(row, Blank()); break; }
        str_append(row, Cell(Raw(r.signal), Indicator(r.signal), "num"));
        break;
      case col_hist: str_append(row, HistCell(r, max_abs_hist)); break;
      case col_cross: {
        if(!r.cross) { str_append(row, Blank()); break; }
        std::string key; str_append(key, r.cross_bars);
        str_append(content, Badge(r.cross > 0 ? "Up" : "Down", r.cross > 0 ? "bull" : "bear"),
                            " <span class=\"ago\">", Esc(Ago(r, r.cross_days, r.cross_bars)), "</span>",
                            "<span class=\"sub\">", Esc(r.cross_date), "</span>");
        str_append(row, Cell(key, content, "num"));
        break;
      }
      case col_rsi: {
        if(!r.has_rsi) { str_append(row, Blank()); break; }
        const char *cls = r.rsi >= 70 ? "num hot" : (r.rsi <= 30 ? "num cold" : "num");
        str_append(row, Cell(Raw(r.rsi), Fixed(r.rsi, 1), cls));
        break;
      }
      case col_adx:
        if(!r.has_adx) { str_append(row, Blank()); break; }
        str_append(row, Cell(Raw(r.adx), Fixed(r.adx, 1), r.adx < 20 ? "num weak" : "num"));
        break;
      case col_score:
        if(!r.has_score) { str_append(row, Blank()); break; }
        str_append(row, Cell(Raw(r.score), SignedSpan(r.score, Fixed(r.score, 0, 0, 1)), "num"));
        break;
      case col_trend: {
        if(r.trend.empty()) { str_append(row, Blank()); break; }
        const char *cls = r.trend == "Bullish" ? "bull" : (r.trend == "Bearish" ? "bear" : "mixed");
        str_append(content, Badge(Esc(r.trend).c_str(), cls));
        if(r.has_trend_age) str_append(content, "<span class=\"sub\">", Fixed(r.trend_age, 0), " bars</span>");
        if(!r.action.empty()) str_append(content, "<span class=\"sub\">", Esc(r.action), "</span>");
        str_append(row, Cell(r.trend, content));
        break;
      }
      case col_range:
        if(!HasHighLow(r)) { str_append(row, Blank()); break; }
        str_append(row, Cell(Raw(HighLowPct(r)), Suffix(Fixed(HighLowPct(r), 2), "%"), "num"));
        break;
      case col_open_close:
        if(!HasOpenClose(r)) { str_append(row, Blank()); break; }
        str_append(row, Cell(Raw(OpenClosePct(r)), SignedSpan(OpenClosePct(r), Suffix(Fixed(OpenClosePct(r), 2, 0, 1), "%")), "num"));
        break;
    }
  }
  str_append(row, "</tr>\n");
  return row;
}

// Column the rows were sorted by, so the page opens with that header marked
int SortedColumn()
{
  switch(sortby) {
    case sort_buy: return col_buy;
    case sort_sell: return col_sell;
    case sort_volume: return col_volume;
    case sort_change: return col_change;
    case sort_close: return col_close;
    case sort_macd: return col_macd;
    case sort_hist: return col_hist;
    case sort_rsi: return col_rsi;
    case sort_adx: return col_adx;
    case sort_score: return col_score;
    default: break;
  }
  return col_ticker;
}

std::string Stat(const char *label, unsigned count, unsigned total, const char *cls, const char *filter)
{
  std::string out;
  str_append(out, "<button type=\"button\" class=\"stat ", cls, "\" data-f=\"", filter, "\"><span class=\"label\">",
                  label, "</span><span class=\"value\">", (int)count, "</span>");
  if(total > 0) str_append(out, "<span class=\"of\">of ", (int)total, "</span>");
  str_append(out, "</button>");
  return out;
}

std::string HtmlTable(SarMacdRow **rows, unsigned n)
{
  // Columns with data in at least one row
  int show[col_count];
  for(int c = 0; c < col_count; c++) show[c] = 0;
  show[col_ticker] = show[col_signal] = show[col_sar] = 1;
  double max_abs_hist = 0;
  unsigned bull = 0, bear = 0, sar_buy = 0, sar_sell = 0, macd_up = 0;
  std::string newest;
  for(unsigned i = 0; i < n; i++) {
    const SarMacdRow &r = *rows[i];
    if(r.has_ohlc || r.close != 0) show[col_close] = 1;
    if(HasChange(r)) show[col_change] = 1;
    if(r.has_volume) show[col_volume] = 1;
    if(r.buy_bars >= 0) show[col_buy] = 1;
    if(r.sell_bars >= 0) show[col_sell] = 1;
    if(r.has_macd) show[col_macd] = show[col_macd_signal] = 1;
    if(r.has_hist) { show[col_hist] = 1; if(fabs(r.hist) > max_abs_hist) max_abs_hist = fabs(r.hist); }
    if(r.cross) show[col_cross] = 1;
    if(r.has_rsi) show[col_rsi] = 1;
    if(r.has_adx) show[col_adx] = 1;
    if(r.has_score) show[col_score] = 1;
    if(!r.trend.empty()) show[col_trend] = 1;
    if(HasHighLow(r)) show[col_range] = 1;
    if(HasOpenClose(r)) show[col_open_close] = 1;
    int c = r.Combined();
    if(c > 0) bull++;
    if(c < 0) bear++;
    if(r.sar_trend > 0) sar_buy++;
    if(r.sar_trend < 0) sar_sell++;
    if(r.MacdState() > 0) macd_up++;
    std::string w = When(r);
    if(DayNumber(w) > DayNumber(newest) || (DayNumber(w) == DayNumber(newest) && strcmp(w.c_str(), newest.c_str()) > 0)) {
      newest = w;
    }
  }

  std::string title = html_table_title.empty() ? std::string("SAR and MACD Signals") : html_table_title;
  char generated[64];
  time_t now = time(0);
  strftime(generated, sizeof(generated), "%Y-%m-%d %H:%M", localtime(&now));

  std::string out;
  str_append(out, "<div class=\"osa-sm\">\n<style>", HTML_CSS, "</style>\n",
                  "<header class=\"sm-head\">\n  <h1>", Esc(title));
  if(!html_table_date.empty()) str_append(out, " <span class=\"date\">", Esc(html_table_date), "</span>");
  str_append(out, "</h1>\n  <p>", (int)n, " ticker", (n == 1 ? "" : "s"));
  if(!newest.empty()) str_append(out, " &middot; data as of ", Esc(newest));
  str_append(out, " &middot; generated ", generated, "</p>\n</header>\n");

  str_append(out, "<div class=\"stats\">",
                  Stat("Bullish", bull, n, "bull", "bull"),
                  Stat("Bearish", bear, n, "bear", "bear"),
                  Stat("SAR buy", sar_buy, n, "bull", "sarbuy"),
                  Stat("SAR sell", sar_sell, n, "bear", "sarsell"),
                  Stat("MACD above signal", macd_up, n, "", "macdup"),
                  "</div>\n");

  str_append(out, "<div class=\"toolbar\">\n",
                  "  <input type=\"search\" class=\"find\" placeholder=\"Find ticker\" aria-label=\"Find ticker\">\n",
                  "  <div class=\"chips\" role=\"group\" aria-label=\"Show\">",
                  "<button type=\"button\" data-f=\"all\" aria-pressed=\"true\">All</button>",
                  "<button type=\"button\" data-f=\"bull\" aria-pressed=\"false\">Bullish</button>",
                  "<button type=\"button\" data-f=\"bear\" aria-pressed=\"false\">Bearish</button>",
                  "<button type=\"button\" data-f=\"mixed\" aria-pressed=\"false\">Mixed</button>",
                  "</div>\n  <span class=\"count\" aria-live=\"polite\"></span>\n</div>\n");

  int sorted = SortedColumn();
  int ascending = DefaultAscending();
  if(reverse_sort) ascending = !ascending;
  str_append(out, "<div class=\"tbl-wrap\">\n<table>\n<thead><tr>");
  for(int c = 0; c < col_count; c++) {
    if(!show[c]) continue;
    str_append(out, "<th scope=\"col\" data-type=\"", (HTML_COLS[c].numeric ? "num" : "text"), "\"");
    if(HTML_COLS[c].numeric && c != col_signal && c != col_sar) str_append(out, " class=\"num\"");
    str_append(out, " data-first=\"", (HTML_COLS[c].first_ascending ? "ascending" : "descending"), "\"");
    if(c == sorted) str_append(out, " aria-sort=\"", (ascending ? "ascending" : "descending"), "\"");
    str_append(out, "><button type=\"button\" title=\"", Esc(HTML_COLS[c].tip), "\">", HTML_COLS[c].label,
                    "<span class=\"arrow\" aria-hidden=\"true\"></span></button></th>");
  }
  str_append(out, "</tr></thead>\n<tbody>\n");
  for(unsigned i = 0; i < n; i++) str_append(out, HtmlRow(*rows[i], show, max_abs_hist));
  str_append(out, "</tbody>\n</table>\n");
  if(n == 0) str_append(out, "<p class=\"empty\">No tickers matched.</p>\n");
  str_append(out, "<p class=\"empty none-shown\" hidden>No tickers match the filter.</p>\n</div>\n");

  str_append(out, "<footer class=\"sm-foot\">\n",
                  "  <p><b>Signal</b>: <span class=\"badge bull\">Bullish</span> SAR below price and MACD above its signal line; ",
                  "<span class=\"badge bear\">Bearish</span> SAR above price and MACD below its signal line; ",
                  "<span class=\"badge mixed\">Mixed</span> the two disagree. ",
                  "SAR buy and sell show the last flip of the Parabolic SAR; MACD cross shows the last time MACD crossed its signal line. ",
                  "Click a column title to sort; click again to reverse.</p>\n",
                  "  <p>Rules based readings from public market data. Not financial advice.</p>\n",
                  "</footer>\n",
                  "<script>", HTML_JS, "</script>\n</div>\n");
  return out;
}

void PrintHTML(SarMacdRow **rows, unsigned n, int fragment)
{
  std::string table = HtmlTable(rows, n);
  if(fragment) {
    std::cout << table.c_str();
    return;
  }
  std::string title = html_table_title.empty() ? std::string("SAR and MACD Signals") : html_table_title;
  std::cout << "<!DOCTYPE html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n"
            << "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
            << "<title>" << Esc(title).c_str() << "</title>\n"
            << "<style>html,body{margin:0;background:#f6f5f1}"
            << "@media (prefers-color-scheme: dark){html:not([data-theme=\"light\"]),html:not([data-theme=\"light\"]) body{background:#121211}}"
            << "html[data-theme=\"dark\"],html[data-theme=\"dark\"] body{background:#121211}</style>\n"
            << "</head>\n<body>\n" << table.c_str() << "</body>\n</html>\n";
}

// ----------------------------------------------------------- //
// Main
// ----------------------------------------------------------- //

int main(int argc, char **argv)
{
  int narg;
  char *arg = argv[narg = 1];
  std::vector<std::string> inputs;

  // Load all the command line arguments
  while(narg < argc) {
    if(arg[0] != '\0') {
      if(arg[0] == '-') { // Look for command line arguments
        // Exit if argument is not valid or argument signals program to exit
        if(!ProcessArgs(argc, argv)) return 1;
      }
      else {
        // NOTE: Process all non -- or - arguments here
        inputs.push_back(arg);
      }
    }
    arg = argv[++narg];
  }

  if(inputs.empty()) {
    std::cerr << "ERROR - You must input a trend CSV file or folder" << "\n";
    VersionMessage(); // Display the program version information
    HelpMessage(1); // Display the short help menu
    return 1;
  }

  if(logcfg->verbose == 1) std::cerr << "Verbose mode is on" << "\n";
  if(logcfg->debug == 1) std::cerr << "Debug mode is on, debug_level = " << logcfg->debug_level << "\n";

  // Trend bar files from folders and file names; anything else is read as an older combined report
  std::list<BarFile> files;
  std::list<SarMacdRow> rows;
  int error_level = 0;
  for(const std::string &path : inputs) {
    if(IsFolder(path)) {
      ScanFolder(files, path);
      continue;
    }
    if(!IsFile(path)) {
      std::cerr << "ERROR - No such file or folder: " << path.c_str() << "\n";
      error_level = 1;
      continue;
    }
    std::string ticker, stamp;
    if(IsBarFile(path)) {
      if(!ParseBarFileName(BaseName(path), ticker, stamp)) {
        // Not named <TICKER>_<name>_<stamp>.csv: use the name up to the first _ or .
        ticker = BaseName(path);
        size_t cut = ticker.find('_');
        if(cut == std::string::npos) cut = ticker.find('.');
        if(cut != std::string::npos && cut > 0) ticker.erase(cut);
        ticker = to_upper(ticker);
      }
      AddBarFile(files, path, ticker, stamp);
      continue;
    }
    std::cerr << "INFO - Reading SAR/MACD report " << path.c_str() << "\n";
    if(!ReadLegacyFile(path, rows)) {
      std::cerr << "ERROR - No trend bars or sar_csv1/macd_csv1 lines in " << path.c_str() << "\n";
      error_level = 1;
    }
  }

  // Newest readable trend file for every ticker (the list is newest first)
  int num_files = 0;
  for(const BarFile &f : files) {
    SarMacdRow *have = FindTicker(rows, f.ticker);
    if(have && !have->legacy && strcmp(have->stamp.c_str(), f.stamp.c_str()) >= 0) continue;
    if(!IsBarFile(f.path)) continue;   // e.g. a run summary that matches the name pattern
    SarMacdRow row;
    if(!ReadBarFile(f.path, f.ticker, f.stamp, row)) continue;
    num_files++;
    if(logcfg->verbose) std::cerr << "Read " << f.path.c_str() << "\n";
    if(have) *have = row;
    else rows.push_back(row);
  }
  if(!files.empty()) {
    std::cerr << "INFO - Read " << num_files << " trend CSV file" << (num_files == 1 ? "" : "s") << "\n";
  }
  if(rows.empty()) {
    std::cerr << "ERROR - No SAR and MACD data found" << "\n";
    return 1;
  }

  std::vector<SarMacdRow *> ptrs;
  for(SarMacdRow &row : rows) if(Selected(row)) ptrs.push_back(&row);
  unsigned n = (unsigned)ptrs.size();
  SortRows(ptrs.data(), n);
  if(top_n > 0 && (unsigned)top_n < n) n = (unsigned)top_n;

  switch(output_format) {
    case out_text: PrintText(ptrs.data(), n); break;
    case out_html: PrintHTML(ptrs.data(), n, 0); break;
    case out_html_fragment: PrintHTML(ptrs.data(), n, 1); break;
    default: PrintCSV(ptrs.data(), n); break;
  }
  return error_level;
}

void VersionMessage()
{
  std::cout << "\n" << std::flush;
  std::cout << ProgramDescription << " version " << VersionString  << "\n" << std::flush;
  std::cout << "Produced by: " << ProducedBy << "\n" << std::flush;
  std::cout << "\n" << std::flush;
}

void HelpMessage(int short_help_menu)
{
  if(short_help_menu) {
    if(num_command_line_args > 0) {
      std::cout << "Starting program with command line arguments." << "\n" << std::flush;
    }
    else {
      std::cout << "Starting program using default arguments." << "\n" << std::flush;
    }
    std::cout << "Run with the --help argument for list of switches." << "\n" << std::flush;
    std::cout << "\n" << std::flush;
    return;
  }

  // We are displaying the long help menu
  std::cout << "Usage: " << ProgramName << " [args] folder|file [folder|file ...]" << "\n" << std::flush;
  std::cout << "Reads the <TICKER>_<name>_YYYYMMDD_HHMMSS.csv bar files written by the Python trend" << "\n" << std::flush;
  std::cout << "scripts (newest file per ticker) or an older sar_csv1/macd_csv1 combined report." << "\n" << std::flush;
  std::cout << "args: " << "\n" << std::flush;
  std::cout << "     --help                Print help message and exit" << "\n" << std::flush;
  std::cout << "     --version             Print version number and exit" << "\n" << std::flush;
  std::cout << "     --debug               Enable debug mode default level --debug=1" << "\n" << std::flush;
  std::cout << "     --verbose             Turn on verbose messaging to stderr" << "\n" << std::flush;
  std::cout << "     --buy_signals         Only SAR buy with MACD at or above its signal line" << "\n" << std::flush;
  std::cout << "     --sell_signals        Only SAR sell with MACD below its signal line" << "\n" << std::flush;
  std::cout << "     --sortby=KEY          ticker (default), buy, sell, volume, change, close," << "\n" << std::flush;
  std::cout << "                           macd, hist, rsi, adx, score" << "\n" << std::flush;
  std::cout << "                           (buy/sell: most recent signal first; numbers: largest first)" << "\n" << std::flush;
  std::cout << "     --reverse             Reverse the sort order" << "\n" << std::flush;
  std::cout << "     --top=N               Only list the first N rows" << "\n" << std::flush;
  std::cout << "     --text                Output a text table instead of CSV" << "\n" << std::flush;
  std::cout << "     --html                Output an HTML page with a sortable table instead of CSV" << "\n" << std::flush;
  std::cout << "     --html_fragment       Output only the HTML table block, to add to another page" << "\n" << std::flush;
  std::cout << "     --html_title          Title string for HTML table" << "\n" << std::flush;
  std::cout << "     --html_date           Date string for HTML table" << "\n" << std::flush;
  std::cout << "     --quote_link          Use default quote link or provide custom link" << "\n" << std::flush;
  std::cout << "\n" << std::flush;
  return;
}

int ProcessArgs(int argc, char *argv[])
{
  // process the program's argument list
  int i;
  std::string sbuf;
  num_command_line_args = 0;

  for(i = 1; i < argc; i++ ) {
    if(*argv[i] == '-') {
      char sw = *(argv[i] +1);
      switch(sw) {
	case '?':
	  HelpMessage();
	  return 0; // Signal program to exit

	case '-':
	  sbuf = &argv[i][2];
	  // Add all -- prepend filters here
	  TrimLeadingChar(sbuf, '-');
	  if(!ProcessDashDashArg(sbuf)) return 0;
	  break;

	default:
	  std::cout << "Error unknown command line switch " << argv[i] << "\n" << std::flush;
	  return 0;
      }
      num_command_line_args++;
    }
  }

  return 1; // All command line arguments were valid
}

int ProcessDashDashArg(std::string &arg)
{
  std::string sbuf, equal_arg;
  int has_valid_args = 0;

  // Look for equal arguments
  // --log-file="/var/log/my_service.log"
  SplitEqualArg(arg, equal_arg);

  arg = to_lower(arg);

  // Process all -- arguments here
  if(arg == "help" || arg == "?") {
    HelpMessage();
    return 0; // Signal program to exit
  }
  if((arg == "version") || (arg == "ver")) {
    VersionMessage();
    return 0; // Signal program to exit
  }
  if(arg == "debug") {
    logcfg->debug = 1;
    if(!equal_arg.empty()) logcfg->debug_level = to_int(equal_arg);
    has_valid_args = 1;
  }
  if(arg == "verbose") {
    logcfg->verbose = 1;
    has_valid_args = 1;
  }
  if(arg == "buy_signals") {
    get_top_buy_signals = 1;
    has_valid_args = 1;
  }
  if(arg == "sell_signals") {
    get_top_sell_signals = 1;
    has_valid_args = 1;
  }
  if(arg == "text") {
    has_valid_args = 1;
    output_format = out_text;
  }
  if(arg == "html") {
    has_valid_args = 1;
    output_format = out_html;
  }
  if(arg == "html_fragment") {
    has_valid_args = 1;
    output_format = out_html_fragment;
  }
  if(arg == "reverse") {
    reverse_sort = 1;
    has_valid_args = 1;
  }
  if(arg == "html_title" || arg == "html_date" || arg == "top") {
    if(equal_arg.empty()) {
      std::cout << "ERROR - The " << arg.c_str() << " switch requires an input argument" << "\n" << std::flush;
      return 0;
    }
    if(arg == "html_title") html_table_title = equal_arg;
    if(arg == "html_date") html_table_date = equal_arg;
    if(arg == "top") top_n = to_int(equal_arg);
    has_valid_args = 1;
  }
  if(arg == "quote_link") {
    if(!equal_arg.empty()) {
      quote_link = equal_arg;
    }
    use_quote_link = 1;
    has_valid_args = 1;
  }

  if(arg == "sortby") {
    if(equal_arg.empty()) {
      std::cout << "ERROR - The sortby switch requires an input argument" << "\n" << std::flush;
      return 0;
    }
    equal_arg = to_lower(equal_arg);
    const char *keys[] = { "ticker", "buy", "sell", "volume", "change", "close",
                           "macd", "hist", "rsi", "adx", "score", 0 };
    const SarMacdSort values[] = { sort_ticker, sort_buy, sort_sell, sort_volume, sort_change, sort_close,
                                   sort_macd, sort_hist, sort_rsi, sort_adx, sort_score };
    int has_valid_sort_type = 0;
    for(int k = 0; keys[k]; k++) {
      if(equal_arg == keys[k]) { sortby = values[k]; has_valid_sort_type = 1; }
    }
    if(!has_valid_sort_type) {
      std::cout << "ERROR - Unknown sortby input argument" << "\n" << std::flush;
      return 0;
    }
    has_valid_args = 1;
  }

  if(!has_valid_args) {
    std::cout << "Error unknown command line switch --" << arg << "\n" << std::flush;
  }
  arg.clear();
  return has_valid_args;
}

// ----------------------------------------------------------- //
// HTML style sheet, scoped to .osa-sm so the table can be added to another page
// ----------------------------------------------------------- //
const char *HTML_CSS = R"CSS(
.osa-sm {
  color-scheme: light;
  --bg: #f6f5f1; --surface: #fcfcfb; --surface-2: #f0efea; --border: #e2e0d8; --row-alt: #f8f7f3; --row-hover: #eef3fb;
  --text: #0b0b0b; --text-2: #52514e; --muted: #8a8880; --accent: #2a78d6;
  --up: #0b7a0b; --down: #c0392b;
  --bull-bg: #e3f4e3; --bull-fg: #0b6b0b; --bear-bg: #fbe5e3; --bear-fg: #b03228;
  --mixed-bg: #fdf0d5; --mixed-fg: #8a5a00; --bar-pos: #3fa34d; --bar-neg: #d0574a; --bar-track: #e6e4dd;
  background: var(--bg); color: var(--text);
  font: 14px/1.45 -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
  padding: 20px 16px 32px; max-width: 1500px; margin: 0 auto; box-sizing: border-box;
}
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) .osa-sm {
    color-scheme: dark;
    --bg: #121211; --surface: #1a1a19; --surface-2: #232321; --border: #33322f; --row-alt: #1e1e1d; --row-hover: #1f2836;
    --text: #f0efec; --text-2: #c3c2b7; --muted: #8f8e86; --accent: #5b9ef0;
    --up: #4cc04c; --down: #ef6b5e;
    --bull-bg: #163a16; --bull-fg: #7fdc7f; --bear-bg: #42201c; --bear-fg: #f19a90;
    --mixed-bg: #3f3115; --mixed-fg: #f0c060; --bar-pos: #4cc04c; --bar-neg: #ef6b5e; --bar-track: #33322f;
  }
}
:root[data-theme="dark"] .osa-sm {
  color-scheme: dark;
  --bg: #121211; --surface: #1a1a19; --surface-2: #232321; --border: #33322f; --row-alt: #1e1e1d; --row-hover: #1f2836;
  --text: #f0efec; --text-2: #c3c2b7; --muted: #8f8e86; --accent: #5b9ef0;
  --up: #4cc04c; --down: #ef6b5e;
  --bull-bg: #163a16; --bull-fg: #7fdc7f; --bear-bg: #42201c; --bear-fg: #f19a90;
  --mixed-bg: #3f3115; --mixed-fg: #f0c060; --bar-pos: #4cc04c; --bar-neg: #ef6b5e; --bar-track: #33322f;
}
.osa-sm *, .osa-sm *::before, .osa-sm *::after { box-sizing: border-box; }
.osa-sm a { color: var(--accent); text-decoration: none; font-weight: 600; }
.osa-sm a:hover { text-decoration: underline; }
.osa-sm .sm-head h1 { margin: 0 0 4px; font-size: 24px; line-height: 1.2; }
.osa-sm .sm-head h1 .date { color: var(--text-2); font-weight: 400; font-size: 18px; }
.osa-sm .sm-head p { margin: 0; color: var(--text-2); }
.osa-sm .stats { display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)); gap: 10px; margin: 16px 0 12px; }
.osa-sm .stat { display: flex; flex-direction: column; align-items: flex-start; gap: 2px; text-align: left; cursor: pointer;
  background: var(--surface); border: 1px solid var(--border); border-left: 4px solid var(--border);
  border-radius: 10px; padding: 10px 12px; color: inherit; font: inherit; }
.osa-sm .stat:hover { border-color: var(--accent); }
.osa-sm .stat.bull { border-left-color: var(--bar-pos); }
.osa-sm .stat.bear { border-left-color: var(--bar-neg); }
.osa-sm .stat .label { color: var(--muted); font-size: 12px; text-transform: uppercase; letter-spacing: .04em; }
.osa-sm .stat .value { font-size: 22px; font-weight: 650; font-variant-numeric: tabular-nums; line-height: 1.2; }
.osa-sm .stat .of { color: var(--muted); font-size: 12px; }
.osa-sm .toolbar { display: flex; flex-wrap: wrap; gap: 10px 14px; align-items: center; margin: 0 0 10px; }
.osa-sm .find { flex: 0 1 220px; min-width: 140px; padding: 7px 10px; border: 1px solid var(--border); border-radius: 8px;
  background: var(--surface); color: var(--text); font: inherit; }
.osa-sm .find:focus, .osa-sm button:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
.osa-sm .chips { display: inline-flex; border: 1px solid var(--border); border-radius: 8px; overflow: hidden; }
.osa-sm .chips button { border: 0; border-right: 1px solid var(--border); background: var(--surface); color: var(--text-2);
  padding: 6px 12px; font: inherit; cursor: pointer; }
.osa-sm .chips button:last-child { border-right: 0; }
.osa-sm .chips button[aria-pressed="true"] { background: var(--accent); color: #fff; }
.osa-sm .count { color: var(--muted); font-size: 13px; }
.osa-sm .tbl-wrap { overflow: auto; max-height: 78vh; background: var(--surface); border: 1px solid var(--border); border-radius: 12px; }
.osa-sm table { border-collapse: separate; border-spacing: 0; width: 100%; font-variant-numeric: tabular-nums; }
.osa-sm th, .osa-sm td { padding: 7px 10px; text-align: left; border-bottom: 1px solid var(--border); white-space: nowrap; vertical-align: middle; }
.osa-sm thead th { position: sticky; top: 0; z-index: 2; background: var(--surface-2); padding: 0; }
.osa-sm thead th button { display: flex; align-items: center; gap: 4px; width: 100%; padding: 9px 10px; border: 0; background: none;
  color: var(--text-2); font: inherit; font-size: 12px; font-weight: 650; text-transform: uppercase; letter-spacing: .03em; cursor: pointer; }
.osa-sm thead th.num button { justify-content: flex-end; }
.osa-sm thead th button:hover { color: var(--text); }
.osa-sm thead th[aria-sort] button { color: var(--accent); }
.osa-sm .arrow::after { content: "\2195"; opacity: .35; font-size: 11px; }
.osa-sm th[aria-sort="ascending"] .arrow::after { content: "\25B2"; opacity: 1; }
.osa-sm th[aria-sort="descending"] .arrow::after { content: "\25BC"; opacity: 1; }
.osa-sm th:first-child, .osa-sm td:first-child { position: sticky; left: 0; z-index: 1; background: inherit; }
.osa-sm thead th:first-child { z-index: 3; }
.osa-sm tbody tr { background: var(--surface); }
.osa-sm tbody tr:nth-child(even of :not([hidden])) { background: var(--row-alt); }
.osa-sm tbody tr:hover { background: var(--row-hover); }
.osa-sm tbody tr:last-child td { border-bottom: 0; }
.osa-sm td.num { text-align: right; }
.osa-sm td.tk a, .osa-sm td.tk { font-weight: 650; }
.osa-sm .sub { display: block; color: var(--muted); font-size: 12px; font-weight: 400; }
.osa-sm .ago { font-weight: 600; }
.osa-sm .na { color: var(--muted); }
.osa-sm .up { color: var(--up); } .osa-sm .down { color: var(--down); }
.osa-sm .hot { color: var(--down); font-weight: 600; } .osa-sm .cold { color: var(--up); font-weight: 600; }
.osa-sm .weak { color: var(--muted); }
.osa-sm .badge { display: inline-block; padding: 1px 9px; border-radius: 999px; font-size: 12px; font-weight: 650; }
.osa-sm .badge.bull { background: var(--bull-bg); color: var(--bull-fg); }
.osa-sm .badge.bear { background: var(--bear-bg); color: var(--bear-fg); }
.osa-sm .badge.mixed { background: var(--mixed-bg); color: var(--mixed-fg); }
.osa-sm .hist { display: inline-flex; align-items: center; gap: 8px; }
.osa-sm .hbar { display: inline-block; width: 54px; height: 6px; background: var(--bar-track); border-radius: 3px; overflow: hidden; }
.osa-sm .hbar i { display: block; height: 100%; border-radius: 3px; }
.osa-sm .hbar.pos i { background: var(--bar-pos); }
.osa-sm .hbar.neg i { background: var(--bar-neg); margin-left: auto; }
.osa-sm .empty { padding: 16px; margin: 0; color: var(--muted); }
.osa-sm .sm-foot { color: var(--muted); font-size: 12.5px; margin-top: 14px; }
.osa-sm .sm-foot p { margin: 6px 0; }
.osa-sm .sm-foot .badge { font-size: 11px; }
@media (max-width: 640px) {
  .osa-sm { padding: 14px 16px 24px; }
  .osa-sm .sm-head h1 { font-size: 20px; }
  .osa-sm .stat .value { font-size: 19px; }
  .osa-sm .find { flex: 1 1 100%; }
  .osa-sm th, .osa-sm td { padding: 6px 8px; }
}
)CSS";

// ----------------------------------------------------------- //
// Sorting and filtering script; works on each .osa-sm block on the page
// ----------------------------------------------------------- //
const char *HTML_JS = R"JS(
(function () {
  var root = document.currentScript && document.currentScript.closest('.osa-sm');
  if (!root) return;
  var table = root.querySelector('table'), tbody = table.tBodies[0];
  var heads = Array.prototype.slice.call(table.tHead.rows[0].cells);
  var rows = Array.prototype.slice.call(tbody.rows);
  var find = root.querySelector('.find'), count = root.querySelector('.count');
  var none = root.querySelector('.none-shown'), filter = 'all';

  function value(row, col, numeric) {
    var v = row.cells[col].getAttribute('data-v');
    if (v === null || v === '') return null;
    if (!numeric) return v.toLowerCase();
    var n = parseFloat(v);
    return isNaN(n) ? null : n;
  }

  function sortBy(col, dir) {
    var numeric = heads[col].getAttribute('data-type') === 'num';
    var keyed = rows.map(function (r, i) { return { r: r, i: i, v: value(r, col, numeric) }; });
    keyed.sort(function (a, b) {
      if (a.v === null || b.v === null) return a.v === b.v ? a.i - b.i : (a.v === null ? 1 : -1);
      var c = numeric ? a.v - b.v : (a.v < b.v ? -1 : (a.v > b.v ? 1 : 0));
      return c !== 0 ? (dir === 'ascending' ? c : -c) : a.i - b.i;
    });
    rows = keyed.map(function (k) { return k.r; });
    rows.forEach(function (r) { tbody.appendChild(r); });
    heads.forEach(function (h, i) {
      if (i === col) h.setAttribute('aria-sort', dir); else h.removeAttribute('aria-sort');
    });
  }

  heads.forEach(function (h, col) {
    h.querySelector('button').addEventListener('click', function () {
      var cur = h.getAttribute('aria-sort');
      var dir = cur ? (cur === 'ascending' ? 'descending' : 'ascending') : h.getAttribute('data-first');
      sortBy(col, dir);
    });
  });

  function matches(r) {
    var q = find.value.trim().toUpperCase();
    if (q && (r.getAttribute('data-t') || '').toUpperCase().indexOf(q) === -1) return false;
    var sig = r.getAttribute('data-sig'), sar = r.getAttribute('data-sar');
    switch (filter) {
      case 'bull': return sig === 'bull';
      case 'bear': return sig === 'bear';
      case 'mixed': return sig === 'mixed';
      case 'sarbuy': return sar === 'buy';
      case 'sarsell': return sar === 'sell';
      case 'macdup': return r.hasAttribute('data-macdup');
      default: return true;
    }
  }

  function apply() {
    var shown = 0;
    rows.forEach(function (r) { var ok = matches(r); r.hidden = !ok; if (ok) shown++; });
    count.textContent = 'Showing ' + shown + ' of ' + rows.length;
    if (none) none.hidden = shown !== 0 || rows.length === 0;
    root.querySelectorAll('.chips button').forEach(function (b) {
      b.setAttribute('aria-pressed', b.getAttribute('data-f') === filter ? 'true' : 'false');
    });
  }

  root.querySelectorAll('[data-f]').forEach(function (b) {
    b.addEventListener('click', function () {
      var f = b.getAttribute('data-f');
      filter = (filter === f && !b.closest('.chips')) ? 'all' : f;
      apply();
    });
  });
  find.addEventListener('input', apply);
  apply();
})();
)JS";
// ----------------------------------------------------------- //
// ------------------------------- //
// --------- End of File --------- //
// ------------------------------- //
