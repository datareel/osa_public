// ------------------------------- //
// -------- Start of File -------- //
// ------------------------------- //
// ----------------------------------------------------------- //
// C++ Source Code File
// C++ Compiler Used: GNU
// Produced By: DataReel Software Development Team
// File Creation Date: 10/14/2026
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

Reads every trend forecast summary CSV file written by the Python
scripts in python/technical_analysis/examples/TREND
(squeeze_forecast.py and alpaca_squeeze_forecast.py):

  <prefix>squeeze_trend_forecast_summary_<YYYYMMDD_HHMMSS>.csv

and, for the HTML reports, the files written next to them by the
same run:

  <TICKER>_<prefix>catalysts_<stamp>.csv
  <TICKER>_<prefix>squeeze_forecast_<stamp>.png
  <TICKER>_<prefix>gamma_<stamp>.png

Output:
  default         text ranking of the newest forecast for every ticker
  --csv           the same rows as CSV
  --html          rebuild each run's HTML report, <prefix>trend_report_<stamp>.html,
                  with the same content and markup as trend_report.py
  --html_latest   one HTML report of the newest forecast for every ticker

The HTML markup and number formats here mirror trend_report.py; keep
the two in step when either changes.
*/
// ----------------------------------------------------------- //
#include "gxdlcode.h"

#include <iostream>

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>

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
const char *VersionString = "1.00";
const char *ProgramDescription = "Read trend forecast CSV files";
const char *ProducedBy = "DataReel Software Development";
std::string ServiceName = "read_trend_forecast";
std::string ProgramName = ServiceName; // Default program name

// Set the global veriables here
int num_command_line_args = 0;
int output_csv = 0;
int output_html = 0;
int output_html_latest = 0;
int all_rows = 0;
int sort_ascending = 0;
int top_n = 0;
std::string sort_column = "Bullish_Score";
std::string outdir;
std::string latest_name = "trend_report_latest.html";
std::string table_url = "trend_table.html";

const char *SUMMARY_MARKER = "squeeze_trend_forecast_summary_";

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

public:
  std::vector<std::string> values;
};

// One CSV row with its own header, so files with different columns can be mixed
class CSVRow
{
public:
  // Value of a column, empty when the column does not exist (like dict.get() in Python)
  std::string Get(const char *name) const {
    int i = names.Index(name);
    if(i < 0 || (size_t)i >= values.size()) return std::string("");
    return values.values[i];
  }
  int Has(const char *name) const { return names.Index(name) >= 0; }

public:
  StrArray names;
  StrArray values;
  std::string folder;        // folder of the summary file
  std::string prefix;        // "" or "alpaca_"
  std::string stamp;         // YYYYMMDD_HHMMSS
  std::string summary_file;  // summary file name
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

int Exists(const std::string &name)
{
  std::error_code ec;
  return std::filesystem::exists(name, ec);
}

// Makes a folder and any missing parent folders, mode 0755 (like futils_mkdir)
int MakeFolders(const std::string &dir)
{
  for(size_t i = 1; i <= dir.length(); i++) {
    if(i < dir.length() && dir[i] != '/') continue;
    std::string part = dir.substr(0, i);
    if(Exists(part)) continue;
    if(mkdir(part.c_str(), S_IRUSR|S_IWUSR|S_IXUSR|S_IRGRP|S_IXGRP|S_IROTH|S_IXOTH) != 0) return 0;
  }
  return 1;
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

int WriteWholeFile(const std::string &fname, const std::string &contents)
{
  std::ofstream ofile(fname, std::ios::binary | std::ios::trunc);
  if(!ofile) {
    std::cerr << "ERROR - Cannot create file " << fname << "\n";
    return 0;
  }
  ofile.write(contents.data(), (std::streamsize)contents.length());
  ofile.close();
  if(!ofile) {
    std::cerr << "ERROR - Cannot write file " << fname << "\n";
    return 0;
  }
  return 1;
}

int CopyFile(const std::string &from, const std::string &to)
{
  std::string contents;
  if(!ReadWholeFile(from, contents)) return 0;
  return WriteWholeFile(to, contents);
}

std::string JoinPath(const std::string &dir, const std::string &name)
{
  std::string path = dir;
  if(path.empty()) return name;
  if(path[path.length()-1] != '/') str_append(path, "/");
  str_append(path, name);
  return path;
}

// Splits "dir/name" into its folder ("." when there is none) and file name
void SplitPath(const std::string &path, std::string &dir, std::string &name)
{
  size_t last = path.rfind('/');
  if(last == std::string::npos) { dir = "."; name = path; return; }
  dir = path.substr(0, last);
  if(dir.empty()) dir = "/";
  name = path.substr(last + 1);
}

// Matches <prefix>squeeze_trend_forecast_summary_<YYYYMMDD_HHMMSS>.csv
int ParseSummaryName(const std::string &name, std::string &prefix, std::string &stamp)
{
  size_t pos = name.find(SUMMARY_MARKER);
  if(pos == std::string::npos) return 0;
  size_t start = pos + strlen(SUMMARY_MARKER);
  if(name.length() != start + 15 + 4) return 0;   // stamp + ".csv"
  const char *s = name.c_str() + start;
  for(int i = 0; i < 15; i++) {
    if(i == 8) { if(s[i] != '_') return 0; }
    else if(s[i] < '0' || s[i] > '9') return 0;
  }
  if(strcmp(s + 15, ".csv") != 0) return 0;
  prefix = name.substr(0, pos);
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

// Reads a CSV file into rows that carry their own header
int ReadCSVRows(const std::string &fname, std::list<CSVRow> &rows)
{
  std::string text;
  if(!ReadWholeFile(fname, text)) return 0;
  std::list<StrArray> records;
  ParseCSV(text, records);
  if(records.empty()) return 1;
  const StrArray &header = records.front();
  for(auto rec = std::next(records.begin()); rec != records.end(); ++rec) {
    CSVRow row;
    row.names = header;
    row.values = *rec;
    while(row.values.size() < header.size()) row.values.Add(std::string(""));   // short rows
    rows.push_back(row);
  }
  return 1;
}

// ----------------------------------------------------------- //
// Formatting helpers (same output as trend_report.py)
// ----------------------------------------------------------- //

std::string Esc(const std::string &s)   // html.escape(s, quote=True)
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

// float(value) that also returns 0 for blanks and NaN, like number() in Python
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
  if(isnan(v)) return 0;
  return 1;
}

// printf style fixed point, with optional thousands separators and sign
std::string Fixed(double v, int decimals, int thousands = 0, int plus = 0)
{
  char fmt[16], buf[512];
  snprintf(fmt, sizeof(fmt), plus ? "%%+.%df" : "%%.%df", decimals);
  snprintf(buf, sizeof(buf), fmt, v);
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

std::string Money(const std::string &value)
{
  double v;
  if(!Number(value, v)) return std::string("&ndash;");
  return Fixed(v, 2, 1);
}

std::string Whole(const std::string &value)
{
  double v;
  if(!Number(value, v)) return std::string("&ndash;");
  return Fixed(v, 0);
}

std::string OneDecimal(const std::string &value)
{
  double v;
  if(!Number(value, v)) return std::string("&ndash;");
  return Fixed(v, 1);
}

std::string PctFromValues(int has_v, double v, int has_c, double c)
{
  if(!has_v || !has_c || c == 0) return std::string("");
  double change = v / c - 1;
  const char *cls = change > 0 ? "up" : (change < 0 ? "down" : "");
  std::string out;
  str_append(out, "<span class=\"", cls, "\">", Fixed(change * 100, 1, 0, 1), "%</span>");
  return out;
}

std::string PctFrom(const std::string &value, const std::string &close)
{
  double v = 0, c = 0;
  int has_v = Number(value, v), has_c = Number(close, c);
  return PctFromValues(has_v, v, has_c, c);
}

const char *ActionClass(const std::string &a)
{
  if(a == "BUY") return "buy";
  if(a == "SELL") return "sell";
  if(a == "SHORT SELL") return "short";
  return "hold";
}

const char *TrendClass(const std::string &t)
{
  if(t == "Bullish") return "buy";
  if(t == "Bearish") return "sell";
  return "hold";
}

const char *RiskClass(const std::string &r)
{
  if(r == "High") return "sell";
  if(r == "Moderate") return "warn";
  return "hold";
}

std::string Badge(const std::string &text, const char *cls)
{
  std::string out;
  str_append(out, "<span class=\"badge ", cls, "\">", Esc(text), "</span>");
  return out;
}

std::string ScoreBar(const std::string &value)
{
  double v;
  if(!Number(value, v)) v = 0;
  double width = v < 0 ? 0 : (v > 100 ? 100 : v);
  std::string out;
  str_append(out, "<div class=\"score\" title=\"Bullish score ", Fixed(v, 0), " of 100\"><div class=\"track\">",
             "<div class=\"fill\" style=\"width:", Fixed(width, 0), "%\"></div></div><b>", Fixed(v, 0), "</b></div>");
  return out;
}

std::string Stat(const char *label, const std::string &value, const std::string &sub)
{
  std::string out;
  str_append(out, "<div class=\"stat\"><div class=\"label\">", Esc(std::string(label)), "</div><div class=\"value\">",
             value, "</div>");
  if(!sub.empty()) str_append(out, "<div class=\"sub\">", sub, "</div>");
  str_append(out, "</div>");
  return out;
}

// ----------------------------------------------------------- //
// Report items: a summary row plus its catalysts and charts
// ----------------------------------------------------------- //

class ReportItem
{
public:
  CSVRow row;
  std::vector<CSVRow> catalysts;        // newest first, at most 8
  std::vector<std::string> chart_files; // file names next to the summary CSV
  std::vector<std::string> chart_captions;
};

void BuildItem(const CSVRow &row, ReportItem &item)
{
  item.row = row;
  std::string ticker = row.Get("Ticker");

  // Catalysts CSV of the same run, newest first, at most 8 (like build_report_items)
  std::string name;
  str_append(name, ticker, "_", row.prefix, "catalysts_", row.stamp, ".csv");
  std::list<CSVRow> all;
  if(IsFile(JoinPath(row.folder, name))) ReadCSVRows(JoinPath(row.folder, name), all);
  int count = 0;
  for(auto node = all.rbegin(); node != all.rend() && count < 8; ++node, count++) {
    item.catalysts.push_back(*node);
  }

  const char *suffixes[2] = { "squeeze_forecast_", "gamma_" };
  const char *captions[2] = { " trend forecast with price targets", " options open interest and gamma by strike" };
  for(int i = 0; i < 2; i++) {
    std::string chart, caption;
    str_append(chart, ticker, "_", row.prefix, suffixes[i], row.stamp, ".png");
    if(!IsFile(JoinPath(row.folder, chart))) continue;
    str_append(caption, ticker, captions[i]);
    item.chart_files.push_back(chart);
    item.chart_captions.push_back(caption);
  }
}

// ----------------------------------------------------------- //
// HTML report (same markup as trend_report.py)
// ----------------------------------------------------------- //

extern const char *REPORT_CSS;

std::string RankingTable(const std::vector<ReportItem> &items)
{
  std::string rows;
  for(size_t i = 0; i < items.size(); i++) {
    const CSVRow &r = items[i].row;
    std::string action = r.Get("Squeeze_Final_Action"), trend = r.Get("Trend"), close = r.Get("Close");
    str_append(rows, "<tr><td class=\"num\">", (int)(i + 1), "</td><td><a href=\"#", Esc(r.Get("Ticker")), "\"><b>",
               Esc(r.Get("Ticker")), "</b></a></td>",
               "<td>", ScoreBar(r.Get("Bullish_Score")), "</td>",
               "<td>", Badge(action, ActionClass(action)), "</td>",
               "<td>", Badge(trend, TrendClass(trend)), "</td>",
               "<td class=\"num\">", Money(close), "</td>",
               "<td class=\"num\">", Money(r.Get("Sell_Target_1")), " ", PctFrom(r.Get("Sell_Target_1"), close), "</td>",
               "<td class=\"num\">", Money(r.Get("Buy_Target_1")), " ", PctFrom(r.Get("Buy_Target_1"), close), "</td>",
               "<td>", Esc(r.Get("Options_Bias")), "</td>",
               "<td>", Esc(r.Get("Gamma_Squeeze_Risk")), "</td><td>", Esc(r.Get("Short_Squeeze_Risk")), "</td></tr>");
  }
  std::string out;
  str_append(out, "<div class=\"tbl-wrap\"><table><thead><tr><th class=\"num\">#</th><th>Ticker</th><th>Bullish score</th>",
             "<th>Action</th><th>Trend</th><th class=\"num\">Close</th><th class=\"num\">Sell T1</th>",
             "<th class=\"num\">Buy T1</th><th>Options</th><th>Gamma squeeze</th><th>Short squeeze</th></tr></thead>",
             "<tbody>", rows, "</tbody></table></div>");
  return out;
}

std::string TargetsTable(const CSVRow &r)
{
  const char *names[12] = { "Sell target 1", "Sell target 2", "Sell target 3", "Squeeze target 1", "Squeeze target 2",
                            "Call wall", "Projected price at trend end", "Stop", "Put wall",
                            "Buy target 1", "Buy target 2", "Buy target 3" };
  const char *keys[12] = { "Sell_Target_1", "Sell_Target_2", "Sell_Target_3", "Squeeze_Target_1", "Squeeze_Target_2",
                           "Call_Wall", "Projected_Price_At_End", "Stop", "Put_Wall",
                           "Buy_Target_1", "Buy_Target_2", "Buy_Target_3" };
  int order[12]; double values[12]; int n = 0;
  for(int i = 0; i < 12; i++) {
    double v;
    if(Number(r.Get(keys[i]), v)) { order[n] = i; values[n] = v; n++; }
  }
  // Stable sort, highest price first
  for(int i = 1; i < n; i++) {
    int o = order[i]; double v = values[i]; int j = i - 1;
    while(j >= 0 && values[j] < v) { order[j+1] = order[j]; values[j+1] = values[j]; j--; }
    order[j+1] = o; values[j+1] = v;
  }
  double c = 0;
  int has_c = Number(r.Get("Close"), c);
  std::string body;
  for(int i = 0; i < n; i++) {
    str_append(body, "<tr><td>", Esc(std::string(names[order[i]])), "</td><td class=\"num\">", Fixed(values[i], 2, 1),
               "</td><td class=\"num\">", PctFromValues(1, values[i], has_c, c), "</td></tr>");
  }
  std::string out;
  str_append(out, "<table><thead><tr><th>Level</th><th class=\"num\">Price</th><th class=\"num\">From close</th></tr></thead>",
             "<tbody>", body, "</tbody></table>");
  return out;
}

std::string TickerCard(const ReportItem &item)
{
  const CSVRow &r = item.row;
  std::string action = r.Get("Squeeze_Final_Action");
  if(action.empty()) action = r.Get("Action");
  double remaining = 0, pc = 0, short_pct = 0, dtc = 0, move = 0, adx = 0, rsi = 0;
  int has_remaining = Number(r.Get("Expected_Remaining_Bars"), remaining);
  int has_pc = Number(r.Get("Put_Call_Volume_Ratio"), pc);
  int has_short = Number(r.Get("Short_Percent_Of_Float"), short_pct);
  int has_dtc = Number(r.Get("Days_To_Cover"), dtc);
  int has_move = Number(r.Get("Implied_Move"), move);
  if(!Number(r.Get("ADX_14"), adx)) adx = 0;
  if(!Number(r.Get("RSI_14"), rsi)) rsi = 0;

  std::string duration, duration_sub;
  if(has_remaining) {
    str_append(duration, "~", Fixed(remaining, 0), " more bars");
    std::string confidence = to_lower(Esc(r.Get("Confidence")));
    str_append(duration_sub, "to ", Esc(r.Get("Expected_End")), ", ", confidence, " confidence");
  }
  else {
    duration = "not enough history";
    str_append(duration_sub, Whole(r.Get("Comparable_Runs")), " comparable past runs");
  }

  const char *part_labels[5] = { "Indicator votes", "Confirmed trend", "Options flow", "Gamma squeeze", "Short squeeze" };
  const char *part_keys[5] = { "Score_Votes", "Score_Trend", "Score_Options", "Score_Gamma", "Score_Short" };
  const char *part_max[5] = { "50", "15", "15", "10", "10" };
  std::string parts;
  for(int i = 0; i < 5; i++) {
    str_append(parts, "<tr><td>", Esc(std::string(part_labels[i])), "</td><td class=\"num\">", OneDecimal(r.Get(part_keys[i])),
               "</td><td class=\"num\">", part_max[i], "</td></tr>");
  }

  std::string catalysts;
  for(const CSVRow &c : item.catalysts) {
    std::string url = c.Get("URL");
    str_append(catalysts, "<li><span class=\"when\">", Esc(c.Get("Timestamp")), " &middot; ", Esc(c.Get("Type")),
               " &middot; ", Esc(c.Get("Tags")), "</span><br>");
    if(url.find("http://") == 0 || url.find("https://") == 0) {
      str_append(catalysts, "<a href=\"", Esc(url), "\" rel=\"noopener noreferrer\" target=\"_blank\">", Esc(c.Get("Detail")), "</a>");
    }
    else {
      str_append(catalysts, Esc(c.Get("Detail")));
    }
    str_append(catalysts, "</li>");
  }
  if(catalysts.empty()) catalysts = "<li>None found</li>";

  std::string charts;
  for(size_t i = 0; i < item.chart_files.size(); i++) {
    std::string src = Esc(item.chart_files[i]), alt = Esc(item.chart_captions[i]);
    str_append(charts, "<figure><a href=\"", src, "\" target=\"_blank\"><img src=\"", src, "\" alt=\"", alt,
               "\" loading=\"lazy\"></a><figcaption>", alt, "</figcaption></figure>");
  }

  std::string trend = r.Get("Trend"), gamma_risk = r.Get("Gamma_Squeeze_Risk"), short_risk = r.Get("Short_Squeeze_Risk");
  std::string sub, value, big;
  str_append(big, "big ", ActionClass(action));

  std::string out;
  str_append(out, "\n<section class=\"card\" id=\"", Esc(r.Get("Ticker")), "\">\n",
             "  <div class=\"card-head\">\n",
             "    <div class=\"left\"><h2>", Esc(r.Get("Ticker")), "</h2><span class=\"price\">", Money(r.Get("Close")), "</span>\n",
             "      <span class=\"asof\">as of ", Esc(r.Get("As_Of")), " &middot; ", Esc(r.Get("Interval")),
             " bars &middot; ", Esc(r.Get("Source")), "</span></div>\n",
             "    <div class=\"left\">", Badge(action, big.c_str()), ScoreBar(r.Get("Bullish_Score")), "</div>\n",
             "  </div>\n",
             "  <p class=\"reason\">", Esc(r.Get("Reason")));
  if(!r.Get("Options_Note").empty()) str_append(out, "; ", Esc(r.Get("Options_Note")));
  if(!r.Get("Squeeze_Note").empty()) str_append(out, "; ", Esc(r.Get("Squeeze_Note")));
  str_append(out, "</p>\n\n",
             "  <h3>Trend</h3>\n",
             "  <div class=\"stats\">\n");
  sub.clear(); str_append(sub, "for ", Whole(r.Get("Trend_Age_Bars")), " bars");
  str_append(out, "    ", Stat("Trend", Badge(trend, TrendClass(trend)), sub), "\n");
  str_append(out, "    ", Stat("Expected to last", duration, duration_sub), "\n");
  value.clear(); str_append(value, Whole(r.Get("Score")), " of 7");
  sub.clear(); str_append(sub, "ADX ", Fixed(adx, 1), ", RSI ", Fixed(rsi, 1));
  str_append(out, "    ", Stat("Indicator score", value, sub), "\n");
  sub.clear(); str_append(sub, "options: ", Esc(r.Get("Options_Confirmation")));
  str_append(out, "    ", Stat("Technical action", Esc(r.Get("Technical_Action")), sub), "\n");
  str_append(out, "  </div>\n\n",
             "  <div class=\"grid\">\n",
             "    <div><h3>Price targets</h3>", TargetsTable(r), "</div>\n",
             "    <div>\n",
             "      <h3>Options, gamma and short interest</h3>\n",
             "      <div class=\"stats\">\n");
  sub.clear(); if(has_pc) str_append(sub, "put/call volume ", Fixed(pc, 2));
  str_append(out, "        ", Stat("Options bias", Esc(r.Get("Options_Bias")), sub), "\n");
  value.clear(); sub.clear();
  if(has_move) { str_append(value, "&plusmn;", Fixed(move, 2, 1)); str_append(sub, "by ", Esc(r.Get("Implied_Move_Expiration"))); }
  else value = "&ndash;";
  str_append(out, "        ", Stat("Implied move", value, sub), "\n");
  sub.clear(); str_append(sub, "score ", Whole(r.Get("Gamma_Squeeze_Score")), " of 5");
  str_append(out, "        ", Stat("Gamma squeeze", Badge(gamma_risk, RiskClass(gamma_risk)), sub), "\n");
  sub.clear(); str_append(sub, "score ", Whole(r.Get("Short_Squeeze_Score")), " of 6");
  str_append(out, "        ", Stat("Short squeeze", Badge(short_risk, RiskClass(short_risk)), sub), "\n");
  value.clear(); sub.clear();
  if(has_short) str_append(value, Fixed(short_pct * 100, 1), "%"); else value = "&ndash;";
  if(has_dtc) str_append(sub, Fixed(dtc, 1), " days to cover");
  str_append(out, "        ", Stat("Short % of float", value, sub), "\n");
  value = Esc(r.Get("Next_Earnings"));
  if(value.empty()) value = "&ndash;";
  str_append(out, "        ", Stat("Next earnings", value, std::string("")), "\n");
  str_append(out, "      </div>\n",
             "      <h3>Bullish score parts</h3>\n",
             "      <table><thead><tr><th>Part</th><th class=\"num\">Points</th><th class=\"num\">Max</th></tr></thead><tbody>",
             parts, "</tbody></table>\n",
             "    </div>\n",
             "  </div>\n\n",
             "  <h3>Recent catalysts</h3>\n",
             "  <ul class=\"catalysts\">", catalysts, "</ul>\n\n",
             "  <h3>Charts</h3>\n",
             "  <div class=\"charts\">", charts, "</div>\n",
             "</section>");
  return out;
}

std::string ReportPage(const std::vector<ReportItem> &items, const std::string &generated)
{
  std::string cards;
  for(const ReportItem &item : items) str_append(cards, TickerCard(item));

  unsigned n = (unsigned)items.size();
  std::string page;
  str_append(page, "<!DOCTYPE html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n",
             "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n",
             "<title>Trend Forecast Report</title>\n",
             "<style>", REPORT_CSS, "</style>\n",
             "</head>\n<body>\n<header class=\"page\">\n",
             "  <h1>Trend forecast report</h1>\n",
             "  <p>Generated ", Esc(generated), " &middot; ", (int)n, " ticker", (n != 1 ? "s" : ""),
             ", ranked from most to least bullish</p>\n",
             "  <div class=\"toplinks\"><a href=\"", Esc(table_url), "\">Open the sortable table of all runs</a></div>\n",
             "</header>\n<main>\n",
             "  <section class=\"card\"><h2>Ranking</h2>", RankingTable(items), "</section>\n",
             "  ", cards, "\n",
             "</main>\n<footer>\n",
             "  <p><b>Bullish score</b> (0&ndash;100): indicator votes up to 50, confirmed trend up to 15, options flow up to 15,\n",
             "  gamma squeeze up to 10, short squeeze up to 10. Trend durations are estimated from this ticker's own past trends.\n",
             "  Options, catalysts and short interest are snapshots taken when the report was generated; short interest is reported\n",
             "  twice a month and can be weeks old.</p>\n",
             "  <p>This report is a rules based estimate from public market data. It is not financial advice.</p>\n",
             "</footer>\n</body>\n</html>\n");
  return page;
}

// ----------------------------------------------------------- //
// Sorting
// ----------------------------------------------------------- //

double ScoreOf(const CSVRow &r)
{
  double v;
  return Number(r.Get("Bullish_Score"), v) ? v : -1;
}

// Stable insertion sort of row pointers, most bullish first
void SortByScore(std::vector<CSVRow *> &rows)
{
  for(size_t i = 1; i < rows.size(); i++) {
    CSVRow *x = rows[i]; double v = ScoreOf(*x); int j = (int)i - 1;
    while(j >= 0 && ScoreOf(*rows[j]) < v) { rows[j+1] = rows[j]; j--; }
    rows[j+1] = x;
  }
}

// -1, 0 or 1 comparing two rows on sort_column; blanks always last
int CompareRows(const CSVRow &a, const CSVRow &b)
{
  std::string va = a.Get(sort_column.c_str()), vb = b.Get(sort_column.c_str());
  int blank_a = va.empty(), blank_b = vb.empty();
  if(blank_a || blank_b) return blank_a == blank_b ? 0 : (blank_a ? 1 : -1);
  double na, nb;
  int result;
  if(Number(va, na) && Number(vb, nb)) result = na < nb ? -1 : (na > nb ? 1 : 0);
  else {
    va = to_lower(va); vb = to_lower(vb);
    result = strcmp(va.c_str(), vb.c_str());
    result = result < 0 ? -1 : (result > 0 ? 1 : 0);
  }
  return sort_ascending ? result : -result;
}

void SortByColumn(std::vector<CSVRow *> &rows)
{
  for(size_t i = 1; i < rows.size(); i++) {
    CSVRow *x = rows[i]; int j = (int)i - 1;
    while(j >= 0 && CompareRows(*rows[j], *x) > 0) { rows[j+1] = rows[j]; j--; }
    rows[j+1] = x;
  }
}

// ----------------------------------------------------------- //
// Output
// ----------------------------------------------------------- //

std::string CSVField(const std::string &s)
{
  if(s.find_first_of(",\"\n\r") == std::string::npos) return s;
  std::string out = "\"";
  for(unsigned i = 0; i < s.length(); i++) { if(s[i] == '"') str_append(out, '"'); str_append(out, s[i]); }
  str_append(out, "\"");
  return out;
}

void PrintCSV(const std::vector<CSVRow *> &rows, size_t n)
{
  StrArray columns;   // every column in order of first appearance
  for(size_t i = 0; i < n; i++) {
    for(const std::string &name : rows[i]->names.values) {
      if(columns.Index(name.c_str()) < 0) columns.Add(name);
    }
  }
  std::string line = "Rank";
  for(const std::string &column : columns.values) str_append(line, ",", CSVField(column));
  str_append(line, ",Summary_File");
  std::cout << line.c_str() << "\n";
  for(size_t i = 0; i < n; i++) {
    line.clear();
    str_append(line, (int)(i + 1));
    for(const std::string &column : columns.values) str_append(line, ",", CSVField(rows[i]->Get(column.c_str())));
    str_append(line, ",", CSVField(rows[i]->summary_file));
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

std::string Plain(const std::string &value, int decimals)
{
  double v;
  if(!Number(value, v)) return std::string("-");
  return Fixed(v, decimals);
}

void PrintText(const std::vector<CSVRow *> &rows, size_t n)
{
  std::string line;
  str_append(line, Pad("#", 4, 1), " ", Pad("Ticker", 8), Pad("Score", 6, 1), "  ", Pad("Action", 11), Pad("Trend", 9),
             Pad("Age", 5, 1), Pad("Close", 11, 1), Pad("Sell T1", 11, 1), Pad("Buy T1", 11, 1), Pad("Stop", 11, 1),
             "  ", Pad("Options", 12), Pad("Gamma", 12), Pad("Short", 12), "As of");
  std::cout << line.c_str() << "\n";
  for(size_t i = 0; i < n; i++) {
    const CSVRow &r = *rows[i];
    line.clear();
    std::string rank; str_append(rank, (int)(i + 1));
    str_append(line, Pad(rank, 4, 1), " ", Pad(r.Get("Ticker"), 8), Pad(Plain(r.Get("Bullish_Score"), 1), 6, 1), "  ",
               Pad(r.Get("Squeeze_Final_Action"), 11), Pad(r.Get("Trend"), 9), Pad(Plain(r.Get("Trend_Age_Bars"), 0), 5, 1),
               Pad(Plain(r.Get("Close"), 2), 11, 1), Pad(Plain(r.Get("Sell_Target_1"), 2), 11, 1),
               Pad(Plain(r.Get("Buy_Target_1"), 2), 11, 1), Pad(Plain(r.Get("Stop"), 2), 11, 1), "  ",
               Pad(r.Get("Options_Bias"), 12), Pad(r.Get("Gamma_Squeeze_Risk"), 12), Pad(r.Get("Short_Squeeze_Risk"), 12),
               r.Get("As_Of"));
    std::cout << line.c_str() << "\n";
  }
}

// Copies the charts of the report items into the output folder when it is not the data folder
void CopyCharts(const std::vector<ReportItem> &items, const std::string &dest)
{
  for(const ReportItem &item : items) {
    for(const std::string &chart : item.chart_files) {
      std::string from = JoinPath(item.row.folder, chart);
      std::string to = JoinPath(dest, chart);
      if(from == to) continue;
      if(!CopyFile(from, to)) std::cerr << "WARNING - Could not copy chart " << from << "\n";
    }
  }
}

int WriteReport(std::list<CSVRow> &rows, const std::string &dest_dir, const std::string &file_name,
                const std::string &generated)
{
  std::vector<CSVRow *> ptrs;
  for(CSVRow &row : rows) ptrs.push_back(&row);
  SortByScore(ptrs);

  std::vector<ReportItem> items(ptrs.size());
  for(size_t i = 0; i < ptrs.size(); i++) BuildItem(*ptrs[i], items[i]);

  if(!dest_dir.empty() && !Exists(dest_dir)) MakeFolders(dest_dir);
  CopyCharts(items, dest_dir);
  std::string path = JoinPath(dest_dir, file_name);
  int ok = WriteWholeFile(path, ReportPage(items, generated));
  if(ok) std::cerr << "HTML report written: " << path << "\n";
  return ok;
}

// ----------------------------------------------------------- //
// Input discovery
// ----------------------------------------------------------- //

// Adds one summary CSV file to the list, keeping the list in run order (by stamp)
void AddSummaryFile(std::list<CSVRow> &files, const std::string &path)
{
  std::string dir, name, prefix, stamp;
  SplitPath(path, dir, name);
  if(!ParseSummaryName(name, prefix, stamp)) {
    std::cerr << "WARNING - Not a trend forecast summary file name: " << path << "\n";
    return;
  }
  CSVRow f;
  f.folder = dir; f.prefix = prefix; f.stamp = stamp; f.summary_file = name;
  auto node = files.begin();
  while(node != files.end()) {
    if(node->folder == dir && node->summary_file == name) return;   // already listed
    if(strcmp(node->stamp.c_str(), stamp.c_str()) > 0) break;
    ++node;
  }
  files.insert(node, f);
}

void ScanFolder(std::list<CSVRow> &files, const std::string &dir)
{
  DIR *dirp = opendir(dir.c_str());
  if(!dirp) {
    std::cerr << "ERROR - Cannot open folder " << dir << "\n";
    return;
  }
  dirent *entry;
  while((entry = readdir(dirp)) != 0) {
    std::string name(entry->d_name), prefix, stamp;
    if(ParseSummaryName(name, prefix, stamp)) AddSummaryFile(files, JoinPath(dir, name));
  }
  closedir(dirp);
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
        inputs.push_back(arg);
      }
    }
    arg = argv[++narg];
  }
  if(inputs.empty()) inputs.push_back(".");

  // Every summary CSV in the given folders, plus any summary files named directly
  std::list<CSVRow> files;
  for(const std::string &in : inputs) {
    if(IsFolder(in)) ScanFolder(files, in);
    else if(IsFile(in)) AddSummaryFile(files, in);
    else std::cerr << "ERROR - No such file or folder: " << in << "\n";
  }
  if(files.empty()) {
    std::cerr << "ERROR - No squeeze_trend_forecast_summary CSV files found" << "\n";
    return 1;
  }

  // Read every file; keep all rows and the newest row per ticker
  std::list<CSVRow> all_list, latest;
  std::string newest_generated;
  int num_files = 0;
  for(const CSVRow &f : files) {
    std::string path = JoinPath(f.folder, f.summary_file);
    std::list<CSVRow> rows;
    if(!ReadCSVRows(path, rows)) continue;
    num_files++;
    if(logcfg->verbose) std::cerr << "Read " << path << "\n";

    for(CSVRow &r : rows) {
      r.folder = f.folder; r.prefix = f.prefix;
      r.stamp = f.stamp; r.summary_file = f.summary_file;
      all_list.push_back(r);

      std::string ticker = to_upper(r.Get("Ticker")), generated = r.Get("Generated");
      if(ticker.empty()) continue;
      if(strcmp(generated.c_str(), newest_generated.c_str()) > 0) newest_generated = generated;
      auto l = latest.begin();
      while(l != latest.end()) {
        if(to_upper(l->Get("Ticker")) == ticker) break;
        ++l;
      }
      if(l == latest.end()) latest.push_back(r);
      else if(strcmp(generated.c_str(), l->Get("Generated").c_str()) >= 0) *l = r;
    }

    // --html: rebuild this run's report next to its CSV files (or in --outdir)
    if(output_html) {
      std::string name, generated;
      str_append(name, f.prefix, "trend_report_", f.stamp, ".html");
      if(!rows.empty()) generated = rows.front().Get("Generated");
      std::string dest = outdir.empty() ? f.folder : outdir;
      WriteReport(rows, dest, name, generated);
    }
  }
  std::cerr << "Read " << num_files << " summary file" << (num_files == 1 ? "" : "s") << "\n";

  if(output_html_latest) {
    std::string dest = outdir.empty() ? files.front().folder : outdir;
    WriteReport(latest, dest, latest_name, newest_generated);
  }

  // Text or CSV listing of the newest row per ticker (or every row with --all)
  std::list<CSVRow> &source = all_rows ? all_list : latest;
  std::vector<CSVRow *> ptrs;
  for(CSVRow &row : source) ptrs.push_back(&row);
  SortByScore(ptrs);                                   // rank: most bullish first
  if(!(sort_column == "Bullish_Score" && !sort_ascending)) SortByColumn(ptrs);
  size_t n = ptrs.size();
  if(top_n > 0 && (size_t)top_n < n) n = (size_t)top_n;

  if(output_csv) PrintCSV(ptrs, n);
  else if(!output_html && !output_html_latest) PrintText(ptrs, n);
  return 0;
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
    std::cout << "Run with the --help argument for list of switches." << "\n" << std::flush;
    std::cout << "\n" << std::flush;
    return;
  }

  // We are displaying the long help menu
  std::cout << "Usage: " << ProgramName << " [args] [folder or summary CSV ...]" << "\n" << std::flush;
  std::cout << "Reads every *squeeze_trend_forecast_summary_YYYYMMDD_HHMMSS.csv file in the given" << "\n" << std::flush;
  std::cout << "folders (default: current folder) and lists the newest forecast for every ticker," << "\n" << std::flush;
  std::cout << "most bullish first." << "\n" << std::flush;
  std::cout << "args: " << "\n" << std::flush;
  std::cout << "     --help                Print help message and exit" << "\n" << std::flush;
  std::cout << "     --version             Print version number and exit" << "\n" << std::flush;
  std::cout << "     --debug               Enable debug mode default level --debug=1" << "\n" << std::flush;
  std::cout << "     --verbose             Turn on verbose messaging to stderr" << "\n" << std::flush;
  std::cout << "     --csv                 Output CSV instead of a text table" << "\n" << std::flush;
  std::cout << "     --all                 List every row of every file, not only the newest per ticker" << "\n" << std::flush;
  std::cout << "     --sortby=COLUMN       Sort by any CSV column (default Bullish_Score, descending)" << "\n" << std::flush;
  std::cout << "     --ascending           Sort ascending instead of descending" << "\n" << std::flush;
  std::cout << "     --top=N               Only list the first N rows" << "\n" << std::flush;
  std::cout << "     --html                Rebuild each run's HTML report (same as trend_report.py)" << "\n" << std::flush;
  std::cout << "     --html_latest[=NAME]  Write one HTML report of the newest forecast per ticker" << "\n" << std::flush;
  std::cout << "                           (default name trend_report_latest.html)" << "\n" << std::flush;
  std::cout << "     --outdir=DIR          Folder for the HTML reports (default: the CSV folder);" << "\n" << std::flush;
  std::cout << "                           charts are copied there" << "\n" << std::flush;
  std::cout << "     --table_url=URL       Link to the sortable table page (default trend_table.html)" << "\n" << std::flush;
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
  int has_equal = SplitEqualArg(arg, equal_arg);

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
  if(arg == "csv") { output_csv = 1; has_valid_args = 1; }
  if(arg == "all") { all_rows = 1; has_valid_args = 1; }
  if(arg == "ascending") { sort_ascending = 1; has_valid_args = 1; }
  if(arg == "html") { output_html = 1; has_valid_args = 1; }
  if(arg == "html_latest") {
    output_html_latest = 1;
    if(!equal_arg.empty()) latest_name = equal_arg;
    has_valid_args = 1;
  }
  if(arg == "sortby" || arg == "top" || arg == "outdir" || arg == "table_url") {
    if(!has_equal || equal_arg.empty()) {
      std::cout << "ERROR - The " << arg << " switch requires an input argument" << "\n" << std::flush;
      return 0;
    }
    if(arg == "sortby") sort_column = equal_arg;
    if(arg == "top") top_n = to_int(equal_arg);
    if(arg == "outdir") outdir = equal_arg;
    if(arg == "table_url") table_url = equal_arg;
    has_valid_args = 1;
  }

  if(!has_valid_args) {
    std::cout << "Error unknown command line switch --" << arg << "\n" << std::flush;
  }
  arg.clear();
  return has_valid_args;
}

// ----------------------------------------------------------- //
// Report style sheet: a copy of CSS in trend_report.py
// ----------------------------------------------------------- //
const char *REPORT_CSS = R"CSS(
:root {
  color-scheme: light;
  --bg: #f6f5f1; --surface: #fcfcfb; --surface-2: #f0efea; --border: #e2e0d8;
  --text: #0b0b0b; --text-2: #52514e; --muted: #8a8880;
  --accent: #2a78d6; --up: #0b7a0b; --down: #c0392b;
  --buy-bg: #e3f4e3; --buy-fg: #0b6b0b; --sell-bg: #fbe5e3; --sell-fg: #b03228;
  --short-bg: #f6d7d3; --short-fg: #8e1f16; --hold-bg: #ecebe6; --hold-fg: #4a4945;
  --warn-bg: #fdf0d5; --warn-fg: #8a5a00; --bar: #2a78d6; --bar-track: #e6e4dd;
}
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) {
    color-scheme: dark;
    --bg: #121211; --surface: #1a1a19; --surface-2: #232321; --border: #33322f;
    --text: #f0efec; --text-2: #c3c2b7; --muted: #8f8e86;
    --accent: #3987e5; --up: #4cc04c; --down: #ef6b5e;
    --buy-bg: #163a16; --buy-fg: #7fdc7f; --sell-bg: #42201c; --sell-fg: #f19a90;
    --short-bg: #52221c; --short-fg: #ffb3a8; --hold-bg: #2b2b29; --hold-fg: #c3c2b7;
    --warn-bg: #3f3115; --warn-fg: #f0c060; --bar: #3987e5; --bar-track: #33322f;
  }
}
* { box-sizing: border-box; }
body { margin: 0; background: var(--bg); color: var(--text);
       font: 15px/1.5 -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif; }
a { color: var(--accent); }
header.page { padding: 28px 16px 8px; max-width: 1200px; margin: 0 auto; }
header.page h1 { margin: 0 0 4px; font-size: 26px; }
header.page p { margin: 0; color: var(--text-2); }
main { max-width: 1200px; margin: 0 auto; padding: 8px 16px 40px; }
section.card { background: var(--surface); border: 1px solid var(--border); border-radius: 12px;
               padding: 20px; margin: 18px 0; }
h2 { margin: 0; font-size: 22px; }
h3 { margin: 18px 0 8px; font-size: 15px; color: var(--text-2); text-transform: uppercase; letter-spacing: .04em; }
.card-head { display: flex; flex-wrap: wrap; gap: 12px 20px; align-items: center; justify-content: space-between; }
.card-head .left { display: flex; flex-wrap: wrap; gap: 10px; align-items: baseline; }
.price { font-size: 22px; font-weight: 600; font-variant-numeric: tabular-nums; }
.asof { color: var(--muted); font-size: 13px; }
.badge { display: inline-block; padding: 2px 10px; border-radius: 999px; font-size: 13px; font-weight: 600; white-space: nowrap; }
.badge.buy { background: var(--buy-bg); color: var(--buy-fg); }
.badge.sell { background: var(--sell-bg); color: var(--sell-fg); }
.badge.short { background: var(--short-bg); color: var(--short-fg); }
.badge.hold { background: var(--hold-bg); color: var(--hold-fg); }
.badge.warn { background: var(--warn-bg); color: var(--warn-fg); }
.badge.big { font-size: 16px; padding: 4px 14px; }
.score { display: flex; align-items: center; gap: 8px; min-width: 180px; }
.score .track { flex: 1; height: 8px; background: var(--bar-track); border-radius: 4px; overflow: hidden; }
.score .fill { height: 100%; background: var(--bar); border-radius: 4px; }
.score b { font-variant-numeric: tabular-nums; min-width: 36px; text-align: right; }
.reason { margin: 12px 0 0; color: var(--text-2); }
.grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 16px; }
.stats { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 10px; }
.stat { background: var(--surface-2); border-radius: 8px; padding: 10px 12px; }
.stat .label { color: var(--muted); font-size: 12px; text-transform: uppercase; letter-spacing: .04em; }
.stat .value { font-size: 17px; font-weight: 600; font-variant-numeric: tabular-nums; }
.stat .sub { color: var(--text-2); font-size: 13px; }
table { border-collapse: collapse; width: 100%; font-variant-numeric: tabular-nums; }
th, td { padding: 6px 10px; text-align: left; border-bottom: 1px solid var(--border); }
th { color: var(--text-2); font-weight: 600; font-size: 13px; }
td.num, th.num { text-align: right; white-space: nowrap; }
.up { color: var(--up); } .down { color: var(--down); }
.tbl-wrap { overflow-x: auto; }
ul.catalysts { margin: 0; padding-left: 18px; }
ul.catalysts li { margin: 3px 0; }
ul.catalysts .when { color: var(--muted); font-size: 13px; }
figure { margin: 0; }
figure img { width: 100%; height: auto; border: 1px solid var(--border); border-radius: 8px; background: #fff; }
figcaption { color: var(--muted); font-size: 13px; margin-top: 4px; }
.charts { display: grid; grid-template-columns: 1fr; gap: 16px; margin-top: 8px; }
.toplinks { margin-top: 10px; display: flex; flex-wrap: wrap; gap: 16px; }
footer { max-width: 1200px; margin: 0 auto; padding: 0 16px 40px; color: var(--muted); font-size: 13px; }
@media (max-width: 640px) { section.card { padding: 14px; } .price { font-size: 19px; } }
)CSS";
// ----------------------------------------------------------- //
// ------------------------------- //
// --------- End of File --------- //
// ------------------------------- //
