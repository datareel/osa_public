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

Read Finviz CSV file

Reads every Finviz screener table: Overview, Valuation, Financial,
Ownership, Performance and Technical, written by any of these:

  finvizfinance  python/get_market_data/finvizfinance/get_finvizfinance_stock_table.py
                 (pandas index column first, numbers in base units,
                 percentages as fractions: -0.0162 = -1.62%)
  elite          python/get_market_data/finvizelite/get_finvizelite_stock_table.py
                 (Ticker column first, numbers in base units, "5.88%")
  elite_export   a raw https://elite.finviz.com/export.ashx download
                 (No. column first, every field quoted, Market Cap and
                 share counts in millions, Average Volume in thousands)
  finviz         the old free Finviz CSV ("9.18B", "7,373,563")

The parser is driven by the header row: each column is looked up by
its Finviz screener name or its Elite export name, so a table with
columns in any order, or a custom view, still reads. The table type
and the source are detected from the header and the file name, or
set with --table and --source. Several files are joined by ticker.
*/
// ----------------------------------------------------------- //
#include "gxdlcode.h"

#include <iostream>

#include <fstream>
#include <string>
#include <vector>
#include <map>
#include <algorithm>
#include <stdlib.h>
#include <string.h>
#include <math.h>
#include <ctype.h>
#include <dirent.h>
#include <sys/stat.h>

// Application framework includes
#include "m_thread.h"
#include "m_log.h"
#include "m_data_structs.h"
#include "m_utils.h"

// Version number and program name
const char *VersionString = "3.00";
const char *ProgramDescription = "Read Finviz Data File";
const char *ProducedBy = "DataReel Software Development";
std::string ServiceName = "finviz_data_read";
std::string ProgramName = ServiceName; // Default program name

// --------------------------------------------------------------
// Finviz columns and tables
// --------------------------------------------------------------
enum FvColumnKind {
  fvcol_text = 0,  // Company, Sector, Earnings date
  fvcol_number,    // Ratios: P/E, Beta, RSI, Rel Volume
  fvcol_percent,   // Stored as percent numbers: 5.88 = 5.88%
  fvcol_price,     // Dollars per share: $49.36
  fvcol_dollars,   // Market Cap: 9.18B
  fvcol_shares,    // Share counts: Volume, Float: 7.37M
  fvcol_auto       // A column this program does not know: number if it parses
};

struct FvColumnDef {
  const char *key;     // Name used by --sortby, --columns, --min, --max
  const char *label;   // Output label
  FvColumnKind kind;
  double export_scale; // Raw Elite export unit (millions, thousands)
  const char *aliases; // Header names: Finviz screener | Elite export | others, '|' separated
};

// Header names cover the Finviz screener page (finvizfinance) and the
// Elite CSV export, which spells most columns out in full.
static const FvColumnDef ColumnDefs[] = {
  { "ticker", "Ticker", fvcol_text, 1, "Ticker|Symbol" },
  { "company", "Company", fvcol_text, 1, "Company|Company Name" },
  { "sector", "Sector", fvcol_text, 1, "Sector" },
  { "industry", "Industry", fvcol_text, 1, "Industry" },
  { "country", "Country", fvcol_text, 1, "Country" },
  { "market_cap", "Market Cap", fvcol_dollars, 1e6, "Market Cap|Market Cap.|Market Capitalization" },
  { "pe", "P/E", fvcol_number, 1, "P/E|PE|Price/Earnings" },
  { "fwd_pe", "Fwd P/E", fvcol_number, 1, "Fwd P/E|Forward P/E" },
  { "peg", "PEG", fvcol_number, 1, "PEG" },
  { "ps", "P/S", fvcol_number, 1, "P/S|Price/Sales" },
  { "pb", "P/B", fvcol_number, 1, "P/B|Price/Book" },
  { "pc", "P/C", fvcol_number, 1, "P/C|P/Cash|Price/Cash" },
  { "pfcf", "P/FCF", fvcol_number, 1, "P/FCF|P/Free Cash Flow|Price/Free Cash Flow" },
  { "eps", "EPS", fvcol_number, 1, "EPS|EPS (ttm)" },
  { "eps_this_y", "EPS this Y", fvcol_percent, 1, "EPS this Y|EPS growth this year" },
  { "eps_next_y", "EPS next Y", fvcol_percent, 1, "EPS next Y|EPS growth next year" },
  { "eps_past_5y", "EPS past 5Y", fvcol_percent, 1, "EPS past 5Y|EPS growth past 5 years" },
  { "eps_next_5y", "EPS next 5Y", fvcol_percent, 1, "EPS next 5Y|EPS growth next 5 years" },
  { "sales_past_5y", "Sales past 5Y", fvcol_percent, 1, "Sales past 5Y|Sales growth past 5 years" },
  { "eps_qq", "EPS Q/Q", fvcol_percent, 1, "EPS Q/Q|EPS growth quarter over quarter" },
  { "sales_qq", "Sales Q/Q", fvcol_percent, 1, "Sales Q/Q|Sales growth quarter over quarter" },
  { "dividend", "Dividend", fvcol_percent, 1, "Dividend|Dividend %|Dividend Yield" },
  { "payout_ratio", "Payout Ratio", fvcol_percent, 1, "Payout Ratio" },
  { "roa", "ROA", fvcol_percent, 1, "ROA|Return on Assets" },
  { "roe", "ROE", fvcol_percent, 1, "ROE|Return on Equity" },
  { "roi", "ROI", fvcol_percent, 1, "ROI|ROIC|Return on Investment|Return on Invested Capital" },
  { "curr_r", "Curr R", fvcol_number, 1, "Curr R|Current Ratio" },
  { "quick_r", "Quick R", fvcol_number, 1, "Quick R|Quick Ratio" },
  { "lt_debt_eq", "LTDebt/Eq", fvcol_number, 1, "LTDebt/Eq|LT Debt/Equity|Long Term Debt/Equity" },
  { "debt_eq", "Debt/Eq", fvcol_number, 1, "Debt/Eq|Total Debt/Equity" },
  { "gross_m", "Gross M", fvcol_percent, 1, "Gross M|Gross Margin" },
  { "oper_m", "Oper M", fvcol_percent, 1, "Oper M|Operating Margin" },
  { "profit_m", "Profit M", fvcol_percent, 1, "Profit M|Profit Margin|Net Profit Margin" },
  { "earnings", "Earnings", fvcol_text, 1, "Earnings|Earnings Date" },
  { "outstanding", "Outstanding", fvcol_shares, 1e6, "Outstanding|Shares Outstanding" },
  { "float", "Float", fvcol_shares, 1e6, "Float|Shares Float" },
  { "insider_own", "Insider Own", fvcol_percent, 1, "Insider Own|Insider Ownership" },
  { "insider_trans", "Insider Trans", fvcol_percent, 1, "Insider Trans|Insider Transactions" },
  { "inst_own", "Inst Own", fvcol_percent, 1, "Inst Own|Institutional Ownership" },
  { "inst_trans", "Inst Trans", fvcol_percent, 1, "Inst Trans|Institutional Transactions" },
  { "short_float", "Short Float", fvcol_percent, 1, "Short Float|Float Short|Short Float %" },
  { "short_ratio", "Short Ratio", fvcol_number, 1, "Short Ratio" },
  { "short_interest", "Short Interest", fvcol_shares, 1e6, "Short Interest" },
  { "avg_volume", "Avg Volume", fvcol_shares, 1e3, "Avg Volume|Average Volume" },
  { "perf_week", "Perf Week", fvcol_percent, 1, "Perf Week|Performance (Week)" },
  { "perf_month", "Perf Month", fvcol_percent, 1, "Perf Month|Performance (Month)" },
  { "perf_quart", "Perf Quart", fvcol_percent, 1, "Perf Quart|Performance (Quarter)" },
  { "perf_half", "Perf Half", fvcol_percent, 1, "Perf Half|Performance (Half Year)" },
  { "perf_year", "Perf Year", fvcol_percent, 1, "Perf Year|Performance (Year)" },
  { "perf_ytd", "Perf YTD", fvcol_percent, 1, "Perf YTD|Performance (YTD)|Performance (Year To Date)" },
  { "volatility_w", "Volatility W", fvcol_percent, 1, "Volatility W|Volatility (Week)" },
  { "volatility_m", "Volatility M", fvcol_percent, 1, "Volatility M|Volatility (Month)" },
  { "recom", "Recom", fvcol_number, 1, "Recom|Analyst Recom" },
  { "rel_volume", "Rel Volume", fvcol_number, 1, "Rel Volume|Relative Volume" },
  { "beta", "Beta", fvcol_number, 1, "Beta" },
  { "atr", "ATR", fvcol_number, 1, "ATR|ATR (14)|Average True Range" },
  { "sma20", "SMA20", fvcol_percent, 1, "SMA20|20-Day Simple Moving Average" },
  { "sma50", "SMA50", fvcol_percent, 1, "SMA50|50-Day Simple Moving Average" },
  { "sma200", "SMA200", fvcol_percent, 1, "SMA200|200-Day Simple Moving Average" },
  { "high_50d", "50D High", fvcol_percent, 1, "50D High|50-Day High" },
  { "low_50d", "50D Low", fvcol_percent, 1, "50D Low|50-Day Low" },
  { "high_52w", "52W High", fvcol_percent, 1, "52W High|52-Week High" },
  { "low_52w", "52W Low", fvcol_percent, 1, "52W Low|52-Week Low" },
  { "range_52w", "52W Range", fvcol_text, 1, "52W Range|52-Week Range" },
  { "rsi", "RSI", fvcol_number, 1, "RSI|RSI (14)|Relative Strength Index (14)" },
  { "target_price", "Target Price", fvcol_price, 1, "Target Price" },
  { "price", "Price", fvcol_price, 1, "Price|Last|Close" },
  { "change", "Change", fvcol_percent, 1, "Change|Change %|Chg" },
  { "change_open", "Change from Open", fvcol_percent, 1, "from Open|Change from Open|Change from Open %" },
  { "gap", "Gap", fvcol_percent, 1, "Gap" },
  { "volume", "Volume", fvcol_shares, 1, "Volume" },
  { 0, 0, fvcol_text, 1, 0 }
};

struct FvTableDef {
  const char *name;
  const char *columns;   // Finviz column order, used to check a table
  const char *signature; // Columns only this table has, used to detect it
  const char *output;    // Default output order after the ticker
};

static const FvTableDef TableDefs[] = {
  { "overview",
    "ticker,company,sector,industry,country,market_cap,pe,price,change,volume",
    "company,sector,industry,country",
    // Same order as versions 2.x so existing reports do not change
    "volume,change,price,market_cap,pe,country,company,sector,industry" },
  { "valuation",
    "ticker,market_cap,pe,fwd_pe,peg,ps,pb,pc,pfcf,eps_this_y,eps_next_y,eps_past_5y,eps_next_5y,sales_past_5y,price,change,volume",
    "fwd_pe,peg,ps,pb,pc,pfcf,eps_this_y,eps_next_y,eps_past_5y,eps_next_5y,sales_past_5y",
    "price,change,volume,market_cap,pe,fwd_pe,peg,ps,pb,pc,pfcf,eps,eps_this_y,eps_next_y,eps_past_5y,eps_next_5y,sales_past_5y,eps_qq,sales_qq" },
  { "financial",
    "ticker,market_cap,dividend,roa,roe,roi,curr_r,quick_r,lt_debt_eq,debt_eq,gross_m,oper_m,profit_m,earnings,price,change,volume",
    "dividend,roa,roe,roi,curr_r,quick_r,lt_debt_eq,debt_eq,gross_m,oper_m,profit_m,earnings",
    "price,change,volume,market_cap,dividend,payout_ratio,roa,roe,roi,curr_r,quick_r,lt_debt_eq,debt_eq,gross_m,oper_m,profit_m,earnings" },
  { "ownership",
    "ticker,market_cap,outstanding,float,insider_own,insider_trans,inst_own,inst_trans,short_float,short_ratio,avg_volume,price,change,volume",
    "outstanding,float,insider_own,insider_trans,inst_own,inst_trans,short_float,short_ratio",
    "price,change,volume,avg_volume,market_cap,outstanding,float,insider_own,insider_trans,inst_own,inst_trans,short_float,short_ratio,short_interest" },
  { "performance",
    "ticker,perf_week,perf_month,perf_quart,perf_half,perf_year,perf_ytd,volatility_w,volatility_m,recom,avg_volume,rel_volume,price,change,volume",
    "perf_week,perf_month,perf_quart,perf_half,perf_year,perf_ytd,volatility_w,volatility_m,recom",
    "price,change,volume,avg_volume,rel_volume,perf_week,perf_month,perf_quart,perf_half,perf_year,perf_ytd,volatility_w,volatility_m,recom" },
  { "technical",
    "ticker,beta,atr,sma20,sma50,sma200,high_52w,low_52w,rsi,price,change,change_open,gap,volume",
    "beta,atr,sma20,sma50,sma200,high_52w,low_52w,rsi,change_open,gap",
    "price,change,volume,change_open,gap,atr,beta,rsi,sma20,sma50,sma200,high_50d,low_50d,high_52w,low_52w,range_52w" },
  { 0, 0, 0, 0 }
};

enum FvSource {
  fvsrc_auto = 0,
  fvsrc_finvizfinance,
  fvsrc_elite,
  fvsrc_elite_export,
  fvsrc_finviz
};
static const char *SourceNames[] = { "auto", "finvizfinance", "elite", "elite_export", "finviz", 0 };

struct FvColumn {
  std::string key;
  std::string label;
  FvColumnKind kind;
  double export_scale;
};

struct FvCell {
  FvCell() : value(0), has_value(0) { }
  std::string text;
  double value;
  int has_value;
};

struct FvRow {
  std::string ticker;
  std::vector<FvCell> cells; // Indexed like g_columns
};

struct FvFilter {
  std::string key;
  double value;
  int is_max;
};

// --------------------------------------------------------------
// Globals
// --------------------------------------------------------------
int num_command_line_args = 0;
std::vector<FvColumn> g_columns;
std::vector<FvRow> g_rows;
std::map<std::string, size_t> g_row_index;
std::vector<std::string> g_loaded_tables; // Table type of each file, in load order
std::vector<std::string> g_input_files;
std::vector<std::string> g_tables_arg;    // --table
std::vector<std::string> g_output_columns; // --columns
std::vector<FvFilter> g_filters;           // --min, --max, and the legacy filters
FvSource g_source = fvsrc_auto;
std::string sortby_key = "ticker";
int sort_descending = 0;
int top_count = 0;
std::string top_key;
int find_latest = 0;
std::string data_dir;
int output_html = 0;
int output_csv = 0;
int list_columns = 0;
int match_change = 0;
double change = 0.0;
std::string html_table_title;
std::string html_table_date;
std::string quote_link="https://finviz.com/quote.ashx?t=";
int use_quote_link = 0;

// Function declarations
void VersionMessage();
void HelpMessage(int short_help_menu = 0);
int ProcessDashDashArg(std::string &arg);

int LoadFile(const std::string &fname, const std::string &expected_table);
int FindLatestFile(const std::string &table, std::string &fname);
int ColumnIndex(const std::string &key);
const FvColumnDef *FindColumnDef(const std::string &key_or_header);
const FvTableDef *FindTableDef(const std::string &name);
std::string DetectTable(const std::vector<int> &col_map);
int ParseNumber(const std::string &raw, double &value, int &has_percent, int &has_suffix);
int ParseLimit(const std::string &raw, double &value);
void SplitCSVLine(const std::string &line, std::vector<std::string> &fields);
void SplitList(const std::string &s, char sep, std::vector<std::string> &out);
std::string Trim(const std::string &s);
std::string ToLower(const std::string &s);
std::string FormatValue(const FvColumn &col, const FvCell &cell);
std::string FormatShort(double value);
std::string HTMLEscape(const std::string &s);
std::string CSVQuote(const std::string &s);
int RowPassesFilters(const FvRow &row);
void BuildOutputColumns(const std::string &first_key, std::vector<int> &out_cols);
void SortRows(std::vector<const FvRow *> &rows, int col, int descending);
void PrintRows(const std::vector<const FvRow *> &rows, const std::vector<int> &out_cols, size_t limit);
void PrintHTMLTableHeader(const std::vector<int> &out_cols);
void PrintHTMLTableFooter();
void PrintCSVHeader(const std::vector<int> &out_cols);
void PrintRow(const FvRow &row, const std::vector<int> &out_cols, const char *BGCOLOR);
int PrintTopList(const std::vector<const FvRow *> &rows);
void PrintColumnList();

// Start our program's main thread
int main(int argc, char **argv)
{
  int narg;
  size_t i;
  std::string sbuf;

  // Load all the command line arguments
  for(narg = 1; narg < argc; narg++) {
    char *arg = argv[narg];
    if(arg[0] == '\0') continue;
    if(arg[0] == '-' && arg[1] != '\0') { // Look for command line arguments
      if(arg[1] == '?') {
	HelpMessage();
	return 1;
      }
      if(arg[1] != '-') {
	std::cout << "Error unknown command line switch " << arg << "\n" << std::flush;
	return 1;
      }
      sbuf = &arg[2];
      TrimLeadingChar(sbuf, '-');
      // Exit if argument is not valid or argument signals program to exit
      if(!ProcessDashDashArg(sbuf)) return 1;
      num_command_line_args++;
    }
    else {
      // NOTE: Process all non -- or - arguments here
      g_input_files.push_back(arg);
    }
  }

  if(logcfg->verbose == 1) {
    std::cerr << "Verbose mode is on" << "\n";
  }
  if(logcfg->debug == 1) {
    std::cerr << "Debug mode is on" << "\n";
    std::cerr << "debug_level = " << logcfg->debug_level << "\n";
  }

  // --latest: the newest file of each --table in the data directory
  if(find_latest) {
    if(g_tables_arg.empty()) {
      std::cerr << "ERROR - The latest switch requires --table" << "\n";
      return 1;
    }
    for(i = 0; i < g_tables_arg.size(); i++) {
      std::string fname;
      if(!FindLatestFile(g_tables_arg[i], fname)) return 1;
      g_input_files.push_back(fname);
    }
  }

  if(g_input_files.empty()) {
    std::cerr << "ERROR - You must input a CSV file name or use --table with --latest" << "\n";
    VersionMessage(); // Display the program version information
    HelpMessage(1); // Display the short help menu
    return 1;
  }

  // Match each file to its --table, when the counts line up
  for(i = 0; i < g_input_files.size(); i++) {
    std::string expected;
    if(g_tables_arg.size() == g_input_files.size()) expected = g_tables_arg[i];
    else if(g_tables_arg.size() == 1 && g_input_files.size() == 1) expected = g_tables_arg[0];
    if(!LoadFile(g_input_files[i], expected)) return 1;
  }

  if(list_columns) {
    PrintColumnList();
    return 0;
  }

  // Check every column named on the command line
  if(ColumnIndex(sortby_key) < 0) {
    std::cerr << "ERROR - Cannot sort by " << sortby_key << ": no such column in the input table" << "\n";
    return 1;
  }
  for(i = 0; i < g_filters.size(); i++) {
    if(ColumnIndex(g_filters[i].key) < 0) {
      std::cerr << "ERROR - Cannot filter on " << g_filters[i].key << ": no such column in the input table" << "\n";
      return 1;
    }
  }
  for(i = 0; i < g_output_columns.size(); i++) {
    if(ColumnIndex(g_output_columns[i]) < 0) {
      std::cerr << "ERROR - Cannot output " << g_output_columns[i] << ": no such column in the input table" << "\n";
      return 1;
    }
  }

  std::vector<const FvRow *> rows;
  for(i = 0; i < g_rows.size(); i++) {
    if(RowPassesFilters(g_rows[i])) rows.push_back(&g_rows[i]);
  }
  if(logcfg->verbose) {
    std::cerr << "INFO - " << rows.size() << " of " << g_rows.size() << " stocks passed the filters" << "\n";
  }

  if(top_count > 0) return PrintTopList(rows);

  std::vector<int> out_cols;
  BuildOutputColumns(sortby_key, out_cols);
  SortRows(rows, ColumnIndex(sortby_key), sort_descending);

  if(output_html) PrintHTMLTableHeader(out_cols);
  if(output_csv) PrintCSVHeader(out_cols);
  PrintRows(rows, out_cols, rows.size());
  if(output_html) PrintHTMLTableFooter();

  return 0;
}

// --------------------------------------------------------------
// Input
// --------------------------------------------------------------
int LoadFile(const std::string &fname, const std::string &expected_table)
{
  std::cerr << "Opening file " << fname << "\n";
  std::ifstream ifile(fname.c_str());
  if(!ifile) {
    std::cerr << "ERROR - Cannot open file " << fname << "\n";
    return 0;
  }

  std::cerr << "INFO - Reading CSV file " << fname << "\n";
  std::vector<std::vector<std::string> > lines;
  std::vector<unsigned> line_numbers;
  std::string line;
  unsigned line_number = 0;
  while(std::getline(ifile, line)) {
    line_number++;
    if(!line.empty() && line[line.length()-1] == '\r') line.erase(line.length()-1);
    if(line_number == 1 && line.compare(0, 3, "\xEF\xBB\xBF") == 0) line.erase(0, 3); // UTF-8 BOM
    if(Trim(line).empty()) continue;
    std::vector<std::string> fields;
    SplitCSVLine(line, fields);
    lines.push_back(fields);
    line_numbers.push_back(line_number);
  }
  if(ifile.bad()) {
    std::cerr << "ERROR - Fatal I/O error reading file " << fname << "\n";
    return 0;
  }
  if(lines.empty()) {
    std::cerr << "ERROR - No header row in " << fname << "\n";
    return 0;
  }

  // Header: map each field to a column, -1 for a field that is skipped
  const std::vector<std::string> &header = lines[0];
  std::vector<int> col_map(header.size(), -1);
  int ticker_field = -1;
  int has_index_column = 0; // pandas index written by finvizfinance
  int has_number_column = 0; // Finviz "No." row number
  size_t f;
  for(f = 0; f < header.size(); f++) {
    std::string name = Trim(header[f]);
    if(f == 0 && name.empty()) { has_index_column = 1; continue; }
    if(name == "No." || name == "No") { has_number_column = 1; continue; }
    if(name.empty()) continue;
    const FvColumnDef *def = FindColumnDef(name);
    std::string key;
    if(def) {
      key = def->key;
    }
    else { // Keep a column this program does not know, as is
      for(size_t c = 0; c < name.length(); c++) {
	key += isalnum((unsigned char)name[c]) ? (char)tolower((unsigned char)name[c]) : '_';
      }
    }
    int idx = ColumnIndex(key);
    if(idx < 0) {
      FvColumn col;
      col.key = key;
      col.label = def ? def->label : name;
      col.kind = def ? def->kind : fvcol_auto;
      col.export_scale = def ? def->export_scale : 1;
      g_columns.push_back(col);
      idx = (int)g_columns.size() - 1;
      for(size_t r = 0; r < g_rows.size(); r++) g_rows[r].cells.resize(g_columns.size());
    }
    if(key == "ticker") ticker_field = (int)f;
    col_map[f] = idx;
  }
  if(ticker_field < 0) {
    std::cerr << "ERROR - No Ticker column in " << fname << ": not a Finviz table" << "\n";
    return 0;
  }

  // Table type
  std::string table = DetectTable(col_map);
  if(!expected_table.empty() && expected_table != table) {
    std::cerr << "WARNING - " << fname << " was given as a " << expected_table
	      << " table but its columns look like " << table << "; reading the columns it has" << "\n";
    const FvTableDef *tdef = FindTableDef(expected_table);
    std::vector<std::string> expect;
    SplitList(tdef->columns, ',', expect);
    for(size_t c = 0; c < expect.size(); c++) {
      int idx = ColumnIndex(expect[c]);
      int found = 0;
      for(f = 0; idx >= 0 && f < col_map.size(); f++) if(col_map[f] == idx) found = 1;
      if(!found) std::cerr << "WARNING - " << expected_table << " column " << expect[c] << " is missing" << "\n";
    }
  }
  g_loaded_tables.push_back(table);

  // Source: decides the units of numbers without a suffix
  FvSource source = g_source;
  if(source == fvsrc_auto) {
    std::string base = fname;
    size_t slash = base.rfind('/');
    if(slash != std::string::npos) base.erase(0, slash+1);
    if(has_index_column || base.find("finvizfinance_") != std::string::npos) {
      source = fvsrc_finvizfinance;
    }
    else if(has_number_column) {
      // A raw export: the old free Finviz files carried a K/M/B suffix,
      // the Elite export gives Market Cap and shares as bare millions
      int has_suffix_values = 0, has_magnitude_values = 0;
      for(size_t l = 1; l < lines.size(); l++) {
	for(f = 0; f < lines[l].size() && f < col_map.size(); f++) {
	  if(col_map[f] < 0) continue;
	  const FvColumn &col = g_columns[col_map[f]];
	  if(col.export_scale == 1) continue;
	  double v; int pct, sfx;
	  if(ParseNumber(lines[l][f], v, pct, sfx)) {
	    has_magnitude_values = 1;
	    if(sfx) has_suffix_values = 1;
	  }
	}
      }
      source = (has_magnitude_values && !has_suffix_values) ? fvsrc_elite_export : fvsrc_finviz;
    }
    else {
      source = fvsrc_elite;
    }
  }
  std::cerr << "INFO - " << fname << ": " << table << " table, " << SourceNames[source] << " format" << "\n";

  // Rows
  unsigned num_read = 0;
  for(size_t l = 1; l < lines.size(); l++) {
    const std::vector<std::string> &fields = lines[l];
    if(fields.size() != header.size()) {
      std::cerr << "ERROR - Parse error on line " << line_numbers[l] << " of " << fname
		<< ": " << fields.size() << " fields, header has " << header.size() << "\n";
      continue;
    }
    std::string ticker = Trim(fields[ticker_field]);
    if(ticker.empty() || ticker == "Ticker") continue; // Repeated header
    for(size_t c = 0; c < ticker.length(); c++) ticker[c] = (char)toupper((unsigned char)ticker[c]);

    size_t row_idx;
    std::map<std::string, size_t>::iterator it = g_row_index.find(ticker);
    if(it == g_row_index.end()) {
      FvRow row;
      row.ticker = ticker;
      row.cells.resize(g_columns.size());
      g_rows.push_back(row);
      row_idx = g_rows.size() - 1;
      g_row_index[ticker] = row_idx;
    }
    else {
      row_idx = it->second;
    }
    FvRow &row = g_rows[row_idx];

    for(f = 0; f < fields.size(); f++) {
      if(col_map[f] < 0) continue;
      const FvColumn &col = g_columns[col_map[f]];
      FvCell &cell = row.cells[col_map[f]];
      if(cell.has_value || !cell.text.empty()) continue; // An earlier file wins
      FvCell value;
      value.text = Trim(fields[f]);
      if(col.kind == fvcol_text) {
	if(value.text == "-") value.text.clear();
      }
      else {
	double v; int pct, sfx;
	if(ParseNumber(value.text, v, pct, sfx)) {
	  if(col.kind == fvcol_percent && !pct && source == fvsrc_finvizfinance) v *= 100; // Fraction
	  if((col.kind == fvcol_dollars || col.kind == fvcol_shares) && !sfx && source == fvsrc_elite_export) {
	    v *= col.export_scale;
	  }
	  value.value = v;
	  value.has_value = 1;
	}
      }
      cell = value;
    }
    row.cells[ColumnIndex("ticker")].text = ticker;
    num_read++;
  }

  std::cerr << "INFO - CSV file read complete, " << num_read << " stocks" << "\n";
  return 1;
}

int FindLatestFile(const std::string &table, std::string &fname)
{
  std::string dir = data_dir;
  if(dir.empty()) {
    const char *proc = getenv("OSAproc");
    const char *data = getenv("OSAdata");
    const char *home = getenv("HOME");
    // var/stock_market_data since 2026-11-02n; its proc/ place until the migration copied it
    const char *var = getenv("OSAvar");
    std::string root = (data && *data) ? std::string(data) : std::string(home ? home : ".") + "/osa_data";
    std::string vdir = ((var && *var) ? std::string(var) : root + "/var") + "/stock_market_data";
    std::string pdir = ((proc && *proc) ? std::string(proc) : root + "/proc") + "/stock_market_data";
    struct stat st;
    dir = (stat(vdir.c_str(), &st) == 0 || stat(pdir.c_str(), &st) != 0) ? vdir : pdir;
  }
  DIR *dp = opendir(dir.c_str());
  if(!dp) {
    std::cerr << "ERROR - Cannot open data directory " << dir << "\n";
    return 0;
  }
  // finvizelite_<table>_stock_table_*.csv or finvizfinance_<table>_stock_table_*.csv,
  // the newest of either. Hidden .tmp files are still being written.
  std::string elite = "finvizelite_" + table + "_stock_table_";
  std::string scrape = "finvizfinance_" + table + "_stock_table_";
  time_t newest = 0;
  std::string newest_name;
  struct dirent *entry;
  while((entry = readdir(dp)) != 0) {
    std::string name = entry->d_name;
    if(name.length() < 4 || name.compare(name.length()-4, 4, ".csv") != 0) continue;
    if(name.compare(0, elite.length(), elite) != 0 && name.compare(0, scrape.length(), scrape) != 0) continue;
    std::string path = dir + "/" + name;
    struct stat st;
    if(stat(path.c_str(), &st) != 0 || !S_ISREG(st.st_mode)) continue;
    if(newest_name.empty() || st.st_mtime > newest || (st.st_mtime == newest && name > newest_name)) {
      newest = st.st_mtime;
      newest_name = name;
    }
  }
  closedir(dp);
  if(newest_name.empty()) {
    std::cerr << "ERROR - No " << table << " table in " << dir << "\n";
    return 0;
  }
  fname = dir + "/" + newest_name;
  return 1;
}

std::string DetectTable(const std::vector<int> &col_map)
{
  std::string best = "custom";
  int best_score = 0;
  for(int t = 0; TableDefs[t].name; t++) {
    std::vector<std::string> sig;
    SplitList(TableDefs[t].signature, ',', sig);
    int score = 0;
    for(size_t s = 0; s < sig.size(); s++) {
      int idx = ColumnIndex(sig[s]);
      for(size_t f = 0; idx >= 0 && f < col_map.size(); f++) {
	if(col_map[f] == idx) { score++; break; }
      }
    }
    if(score > best_score) { best_score = score; best = TableDefs[t].name; }
  }
  return best;
}

int ColumnIndex(const std::string &key)
{
  for(size_t i = 0; i < g_columns.size(); i++) {
    if(g_columns[i].key == key) return (int)i;
  }
  return -1;
}

const FvColumnDef *FindColumnDef(const std::string &key_or_header)
{
  std::string want = ToLower(Trim(key_or_header));
  for(int i = 0; ColumnDefs[i].key; i++) {
    if(want == ColumnDefs[i].key) return &ColumnDefs[i];
    std::vector<std::string> aliases;
    SplitList(ColumnDefs[i].aliases, '|', aliases);
    for(size_t a = 0; a < aliases.size(); a++) {
      if(want == ToLower(aliases[a])) return &ColumnDefs[i];
    }
  }
  return 0;
}

const FvTableDef *FindTableDef(const std::string &name)
{
  for(int t = 0; TableDefs[t].name; t++) {
    if(name == TableDefs[t].name) return &TableDefs[t];
  }
  return 0;
}

// Finviz numbers: 1.5, "1,234", "-1.15%", "$3.40", "1.2M", "9.18B".
// Returns 0 for "-", "", "nan" and anything else that is not a number.
int ParseNumber(const std::string &raw, double &value, int &has_percent, int &has_suffix)
{
  has_percent = has_suffix = 0;
  std::string text;
  for(size_t i = 0; i < raw.length(); i++) {
    char c = raw[i];
    if(c == ',' || c == '$' || c == ' ' || c == '"') continue;
    text += c;
  }
  if(text.empty() || text == "-" || text == "--") return 0;
  double scale = 1;
  char last = text[text.length()-1];
  if(last == '%') {
    has_percent = 1;
    text.erase(text.length()-1);
  }
  else if(last == 'K' || last == 'M' || last == 'B' || last == 'T') {
    has_suffix = 1;
    scale = (last == 'K') ? 1e3 : (last == 'M') ? 1e6 : (last == 'B') ? 1e9 : 1e12;
    text.erase(text.length()-1);
  }
  if(text.empty()) return 0;
  char *end = 0;
  double v = strtod(text.c_str(), &end);
  if(end == text.c_str() || *end != '\0' || isnan(v) || isinf(v)) return 0;
  value = v * scale;
  return 1;
}

// A command line limit: 15, 10%, 5M, 2.5B
int ParseLimit(const std::string &raw, double &value)
{
  std::string text = raw;
  for(size_t i = 0; i < text.length(); i++) text[i] = (char)toupper((unsigned char)text[i]);
  if(!text.empty() && text[text.length()-1] == 'G') text[text.length()-1] = 'B';
  int pct, sfx;
  return ParseNumber(text, value, pct, sfx);
}

// RFC 4180 fields: quoted fields may hold commas and "" for a quote
void SplitCSVLine(const std::string &line, std::vector<std::string> &fields)
{
  fields.clear();
  std::string field;
  int in_quotes = 0;
  for(size_t i = 0; i < line.length(); i++) {
    char c = line[i];
    if(in_quotes) {
      if(c == '"') {
	if(i+1 < line.length() && line[i+1] == '"') { field += '"'; i++; }
	else in_quotes = 0;
      }
      else {
	field += c;
      }
    }
    else if(c == '"') {
      in_quotes = 1;
    }
    else if(c == ',') {
      fields.push_back(field);
      field.clear();
    }
    else {
      field += c;
    }
  }
  fields.push_back(field);
}

void SplitList(const std::string &s, char sep, std::vector<std::string> &out)
{
  out.clear();
  std::string item;
  for(size_t i = 0; i <= s.length(); i++) {
    if(i == s.length() || s[i] == sep) {
      item = Trim(item);
      if(!item.empty()) out.push_back(item);
      item.clear();
    }
    else {
      item += s[i];
    }
  }
}

std::string Trim(const std::string &s)
{
  size_t b = 0, e = s.length();
  while(b < e && isspace((unsigned char)s[b])) b++;
  while(e > b && isspace((unsigned char)s[e-1])) e--;
  return s.substr(b, e-b);
}

std::string ToLower(const std::string &s)
{
  std::string out = s;
  for(size_t i = 0; i < out.length(); i++) out[i] = (char)tolower((unsigned char)out[i]);
  return out;
}

// --------------------------------------------------------------
// Filters and sorting
// --------------------------------------------------------------
int RowPassesFilters(const FvRow &row)
{
  for(size_t i = 0; i < g_filters.size(); i++) {
    const FvCell &cell = row.cells[ColumnIndex(g_filters[i].key)];
    if(!cell.has_value) return 0;
    if(g_filters[i].is_max) {
      if(cell.value > g_filters[i].value) return 0;
    }
    else {
      if(cell.value < g_filters[i].value) return 0;
    }
  }
  if(match_change) {
    const FvCell &cell = row.cells[ColumnIndex("change")];
    if(!cell.has_value) return 0;
    if(change > 0 && cell.value < change) return 0;
    if(change < 0 && cell.value > change) return 0;
    if(change == 0 && cell.value != 0) return 0;
  }
  return 1;
}

struct RowLess {
  RowLess(int c) : col(c) { }
  int col;
  bool operator()(const FvRow *a, const FvRow *b) const {
    const FvCell &x = a->cells[col];
    const FvCell &y = b->cells[col];
    if(g_columns[col].kind == fvcol_text || (g_columns[col].kind == fvcol_auto && !x.has_value && !y.has_value)) {
      if(x.text != y.text) return x.text < y.text;
    }
    else if(x.has_value && y.has_value) {
      if(x.value != y.value) return x.value < y.value;
    }
    else if(x.has_value != y.has_value) {
      return x.has_value > y.has_value; // Missing values last
    }
    return a->ticker < b->ticker;
  }
};

void SortRows(std::vector<const FvRow *> &rows, int col, int descending)
{
  std::stable_sort(rows.begin(), rows.end(), RowLess(col));
  if(descending) {
    // Keep the rows without a value at the end
    std::vector<const FvRow *>::iterator mid = rows.begin();
    while(mid != rows.end() && ((*mid)->cells[col].has_value || g_columns[col].kind == fvcol_text)) ++mid;
    std::reverse(rows.begin(), mid);
  }
}

// --------------------------------------------------------------
// Output
// --------------------------------------------------------------
void BuildOutputColumns(const std::string &first_key, std::vector<int> &out_cols)
{
  out_cols.clear();
  std::vector<std::string> keys;
  if(!g_output_columns.empty()) {
    keys = g_output_columns;
  }
  else {
    keys.push_back(first_key);
    for(size_t t = 0; t < g_loaded_tables.size(); t++) {
      const FvTableDef *tdef = FindTableDef(g_loaded_tables[t]);
      if(!tdef) continue;
      std::vector<std::string> order;
      SplitList(tdef->output, ',', order);
      keys.insert(keys.end(), order.begin(), order.end());
    }
    for(size_t c = 0; c < g_columns.size(); c++) keys.push_back(g_columns[c].key); // The rest, file order
  }
  for(size_t k = 0; k < keys.size(); k++) {
    int idx = ColumnIndex(keys[k]);
    if(idx < 0 || keys[k] == "ticker") continue;
    if(std::find(out_cols.begin(), out_cols.end(), idx) != out_cols.end()) continue;
    out_cols.push_back(idx);
  }
}

// Short notation like 7.37M or 9.18B, up to 2 decimals
std::string FormatShort(double value)
{
  static const char *suffix[] = { "", "K", "M", "B", "T" };
  double a = fabs(value);
  int s = 0;
  while(a >= 1000 && s < 4) { a /= 1000; s++; }
  char buf[64];
  if(s == 0) {
    snprintf(buf, sizeof(buf), "%.0f", fabs(value));
  }
  else {
    snprintf(buf, sizeof(buf), "%.2f", a);
    std::string t = buf;
    while(t[t.length()-1] == '0') t.erase(t.length()-1);
    if(t[t.length()-1] == '.') t.erase(t.length()-1);
    snprintf(buf, sizeof(buf), "%s%s", t.c_str(), suffix[s]);
  }
  return std::string(value < 0 ? "-" : "") + buf;
}

std::string FormatValue(const FvColumn &col, const FvCell &cell)
{
  if(col.kind == fvcol_text || (col.kind == fvcol_auto && !cell.has_value)) {
    return cell.text.empty() ? "-" : cell.text;
  }
  if(!cell.has_value) return "-";
  char buf[64];
  std::string s;
  switch(col.kind) {
    case fvcol_price: {
      snprintf(buf, sizeof(buf), "%.2f", fabs(cell.value));
      std::string digits = buf;
      size_t dot = digits.find('.');
      std::string whole = digits.substr(0, dot);
      for(int i = (int)whole.length() - 3; i > 0; i -= 3) whole.insert(i, ",");
      s = std::string(cell.value < 0 ? "-$" : "$") + whole + digits.substr(dot);
      break;
    }
    case fvcol_dollars:
    case fvcol_shares:
      s = FormatShort(cell.value);
      break;
    case fvcol_percent:
      snprintf(buf, sizeof(buf), "%.2f", cell.value);
      s = buf;
      while(s[s.length()-1] == '0') s.erase(s.length()-1);
      if(s[s.length()-1] == '.') s.erase(s.length()-1);
      if(s == "-0") s = "0";
      s += "%";
      break;
    case fvcol_auto:
      s = cell.text;
      break;
    default:
      snprintf(buf, sizeof(buf), "%.2f", cell.value);
      s = buf;
      break;
  }
  return s;
}

std::string HTMLEscape(const std::string &s)
{
  std::string out;
  for(size_t i = 0; i < s.length(); i++) {
    switch(s[i]) {
      case '&': out += "&amp;"; break;
      case '<': out += "&lt;"; break;
      case '>': out += "&gt;"; break;
      case '"': out += "&quot;"; break;
      default: out += s[i]; break;
    }
  }
  return out;
}

std::string CSVQuote(const std::string &s)
{
  if(s.find_first_of(",\"\n") == std::string::npos) return s;
  std::string out = "\"";
  for(size_t i = 0; i < s.length(); i++) {
    if(s[i] == '"') out += '"';
    out += s[i];
  }
  return out + "\"";
}

void PrintRows(const std::vector<const FvRow *> &rows, const std::vector<int> &out_cols, size_t limit)
{
  for(size_t i = 0; i < rows.size() && i < limit; i++) {
    // Alternate row colors: FFFF33 = Yellow, FFFFFF = White
    PrintRow(*rows[i], out_cols, (i % 2 == 0) ? "#FFFF33" : "#FFFFFF");
  }
}

void PrintRow(const FvRow &row, const std::vector<int> &out_cols, const char *BGCOLOR)
{
  size_t i;
  if(output_html) {
    std::cout << "<tr>\n";
    std::cout << "<td bgcolor=\"" << BGCOLOR << "\" valign=\"middle\">\n";
    if(use_quote_link) {
      std::cout << "<p align=\"center\"> <a href=\"" << quote_link.c_str() << HTMLEscape(row.ticker) << "\">"
		<< HTMLEscape(row.ticker) << "</a></td>\n";
    }
    else {
      std::cout << "<p align=\"center\">" << HTMLEscape(row.ticker) << "</td>\n";
    }
    for(i = 0; i < out_cols.size(); i++) {
      std::cout << "<td bgcolor=\"" << BGCOLOR << "\" valign=\"middle\">\n";
      std::cout << "<p align=\"center\">" << HTMLEscape(FormatValue(g_columns[out_cols[i]], row.cells[out_cols[i]]))
		<< "</td>\n";
    }
    std::cout << "</tr>\n";
    return;
  }

  if(output_csv) {
    // Plain numbers in base units, percents as percent numbers, blank when missing
    std::cout << CSVQuote(row.ticker);
    for(i = 0; i < out_cols.size(); i++) {
      const FvColumn &col = g_columns[out_cols[i]];
      const FvCell &cell = row.cells[out_cols[i]];
      std::cout << ",";
      if(col.kind == fvcol_text || (col.kind == fvcol_auto && !cell.has_value)) {
	std::cout << CSVQuote(cell.text);
      }
      else if(!cell.has_value) {
	continue;
      }
      else {
	char buf[64];
	snprintf(buf, sizeof(buf), "%.4f", cell.value);
	std::string num = buf;
	while(num[num.length()-1] == '0') num.erase(num.length()-1);
	if(num[num.length()-1] == '.') num.erase(num.length()-1);
	std::cout << (num == "-0" ? "0" : num);
      }
    }
    std::cout << "\n";
    return;
  }

  // Listing: TICKER, Label = value, ...
  std::cout << row.ticker;
  for(i = 0; i < out_cols.size(); i++) {
    const FvColumn &col = g_columns[out_cols[i]];
    std::string item = col.label + " = " + FormatValue(col, row.cells[out_cols[i]]);
    if(col.kind == fvcol_price) item = "\"" + item + "\"";
    std::cout << ", " << item;
  }
  std::cout << "\n";
}

void PrintCSVHeader(const std::vector<int> &out_cols)
{
  std::cout << "Ticker";
  for(size_t i = 0; i < out_cols.size(); i++) std::cout << "," << CSVQuote(g_columns[out_cols[i]].label);
  std::cout << "\n";
}

void PrintHTMLTableHeader(const std::vector<int> &out_cols)
{
  std::string title = html_table_title;
  if(title.empty()) title = "Finviz Data";
  if(!html_table_date.empty()) str_append(title, "&nbsp;", html_table_date);

  std::cout << "<p><table border=\"1\" cellspacing=1 bordercolor=\"#000000\" cellpadding=\"1\" width=\"100%\">\n";
  std::cout << "<tr>\n";
  std::cout << "<td bgcolor=\"A0CFF\"><font face=\"Arial,Helvetica,Sans-serif\"><b>&nbsp;" << title.c_str() << "</b></font></td>\n";
  std::cout << "</tr>\n";
  std::cout << "<table border=\"1\" cellspacing=1 bordercolor=\"#000000\" cellpadding=\"1\" width=\"100%\">\n";
  std::cout << "<tr>\n";
  std::cout << "<th valign=\"middle\">\n";
  std::cout << "<p align=\"center\">Ticker</th>\n";
  for(size_t i = 0; i < out_cols.size(); i++) {
    std::cout << "<th valign=\"middle\">\n";
    std::cout << "<p align=\"center\">" << HTMLEscape(g_columns[out_cols[i]].label) << "</th>\n";
  }
  std::cout << "</tr>\n";
}

void PrintHTMLTableFooter()
{
  std::cout << "</table>\n";
  std::cout << "</table></p>\n";
}

// Highest N, then lowest N, of --top_by (default Change)
int PrintTopList(const std::vector<const FvRow *> &all_rows)
{
  std::string key = top_key.empty() ? "change" : top_key;
  int col = ColumnIndex(key);
  if(col < 0) {
    std::cerr << "ERROR - Cannot rank by " << key << ": no such column in the input table" << "\n";
    return 1;
  }
  std::vector<const FvRow *> rows;
  for(size_t i = 0; i < all_rows.size(); i++) {
    if(all_rows[i]->cells[col].has_value) rows.push_back(all_rows[i]);
  }

  std::vector<int> out_cols;
  BuildOutputColumns(key, out_cols);
  std::string user_input_title = html_table_title;
  std::string high_title, low_title;
  if(key == "change") {
    high_title = str_cat("Top ", top_count, " Gainers");
    low_title = str_cat("Top ", top_count, " losers");
  }
  else {
    high_title = str_cat("Top ", top_count, " Highest ", g_columns[col].label);
    low_title = str_cat("Top ", top_count, " Lowest ", g_columns[col].label);
  }

  for(int pass = 0; pass < 2; pass++) {
    SortRows(rows, col, pass == 0);
    std::string &part = (pass == 0) ? high_title : low_title;
    if(!user_input_title.empty()) {
      html_table_title = str_cat(user_input_title, "&nbsp;", part);
    }
    else {
      html_table_title = part;
    }
    if(output_html) PrintHTMLTableHeader(out_cols);
    if(output_csv) PrintCSVHeader(out_cols);
    PrintRows(rows, out_cols, (size_t)top_count);
    if(output_html) PrintHTMLTableFooter();
  }
  return 0;
}

void PrintColumnList()
{
  std::cout << "Tables: ";
  for(size_t t = 0; t < g_loaded_tables.size(); t++) std::cout << (t ? ", " : "") << g_loaded_tables[t];
  std::cout << "\n" << "Stocks: " << g_rows.size() << "\n";
  std::cout << "Columns (key, label, type, rows with a value):" << "\n";
  static const char *kinds[] = { "text", "number", "percent", "price", "dollars", "shares", "auto" };
  for(size_t c = 0; c < g_columns.size(); c++) {
    size_t n = 0;
    for(size_t r = 0; r < g_rows.size(); r++) {
      if(g_rows[r].cells[c].has_value || !g_rows[r].cells[c].text.empty()) n++;
    }
    std::cout << "  " << g_columns[c].key << ", " << g_columns[c].label << ", " << kinds[g_columns[c].kind]
	      << ", " << n << "\n";
  }
}

// --------------------------------------------------------------
// Command line
// --------------------------------------------------------------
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
  std::cout << "Usage: " << ProgramName << " [args] [file.csv ...]" << "\n" << std::flush;
  std::cout << "Reads Finviz Overview, Valuation, Financial, Ownership, Performance and Technical" << "\n" << std::flush;
  std::cout << "tables from finvizfinance or Finviz Elite. Several files are joined by ticker." << "\n" << std::flush;
  std::cout << "args: " << "\n" << std::flush;
  std::cout << "     --help                Print help message and exit" << "\n" << std::flush;
  std::cout << "     --version             Print version number and exit" << "\n" << std::flush;
  std::cout << "     --debug               Enable debug mode default level --debug=1" << "\n" << std::flush;
  std::cout << "     --verbose             Turn on verbose messaging to stderr" << "\n" << std::flush;
  std::cout << "     --table               Table type(s): overview, valuation, financial, ownership, performance," << "\n" << std::flush;
  std::cout << "                           technical, or all. Checks the input against it (default: detect)." << "\n" << std::flush;
  std::cout << "                           Comma list, one per input file, e.g. --table=overview,technical" << "\n" << std::flush;
  std::cout << "     --latest              Read the newest finvizelite_ or finvizfinance_ file of each --table" << "\n" << std::flush;
  std::cout << "     --data_dir            Directory for --latest (default: $OSAvar/stock_market_data)" << "\n" << std::flush;
  std::cout << "     --source              Input format: auto, finvizfinance, elite, elite_export, finviz (default: auto)" << "\n" << std::flush;
  std::cout << "     --list_columns        Print the tables and columns read, then exit" << "\n" << std::flush;
  std::cout << "     --sortby              Sort by any column key: ticker, volume, change, price, cap, pe, company," << "\n" << std::flush;
  std::cout << "                           sector, industry, country, rsi, perf_week, short_float, ... (see --list_columns)" << "\n" << std::flush;
  std::cout << "     --descending          Sort from highest to lowest" << "\n" << std::flush;
  std::cout << "     --columns             Output columns, comma list of keys (default: the table's columns)" << "\n" << std::flush;
  std::cout << "     --min                 Keep rows with column >= value: --min=rsi:70, --min=avg_volume:2M" << "\n" << std::flush;
  std::cout << "     --max                 Keep rows with column <= value: --max=pe:15, --max=price:20" << "\n" << std::flush;
  std::cout << "     --change              Filter by specified percent of change amount: 10 (over 10%), -10 (under 10%), etc" << "\n" << std::flush;
  std::cout << "     --upper_volume        Filter by specified upper volume amount: 10M, 100M, etc" << "\n" << std::flush;
  std::cout << "     --lower_price         Filter by specified lower price amount: 15 (under 15 dollars), etc" << "\n" << std::flush;
  std::cout << "     --html                Output HTML table instead of CSV listing" << "\n" << std::flush;
  std::cout << "     --csv                 Output a CSV table with a header row (numbers in base units)" << "\n" << std::flush;
  std::cout << "     --html_title          Title string for HTML table" << "\n" << std::flush;
  std::cout << "     --html_date           Date string for HTML table" << "\n" << std::flush;
  std::cout << "     --quote_link          Use default quote link or provide custom link" << "\n" << std::flush;
  std::cout << "     --top10               Output list of top 10 gainers and top 10 losers" << "\n" << std::flush;
  std::cout << "     --top                 Output the top N highest and lowest: --top=20" << "\n" << std::flush;
  std::cout << "     --top_by              Column the top lists rank by (default: change)" << "\n" << std::flush;
  std::cout << "\n" << std::flush;
  return;
}

// Legacy --sortby names
static std::string SortKey(const std::string &name)
{
  std::string n = ToLower(name);
  if(n == "cap") return "market_cap";
  const FvColumnDef *def = FindColumnDef(n);
  return def ? def->key : n;
}

static int ParseFilterArg(const std::string &arg, const std::string &equal_arg, int is_max)
{
  std::string spec = equal_arg;
  size_t colon = spec.find(':');
  if(colon == std::string::npos) colon = spec.find('=');
  FvFilter filter;
  if(colon == std::string::npos || !ParseLimit(spec.substr(colon+1), filter.value)) {
    std::cout << "ERROR - The " << arg.c_str() << " switch needs column:value, e.g. --" << arg.c_str()
		<< "=rsi:70" << "\n" << std::flush;
    return 0;
  }
  filter.key = SortKey(Trim(spec.substr(0, colon)));
  filter.is_max = is_max;
  g_filters.push_back(filter);
  return 1;
}

int ProcessDashDashArg(std::string &arg)
{
  std::string sbuf, equal_arg;
  int has_valid_args = 0;

  // Look for equal arguments
  // --log-file="/var/log/my_service.log"
  SplitEqualArg(arg, equal_arg);

  arg = to_lower(arg);
  replace_all(arg, "-", "_");

  // Process all -- arguments here
  if(arg == "help") {
    HelpMessage();
    return 0; // Signal program to exit
  }
  if(arg == "?") {
    HelpMessage();
    return 0; // Signal program to exit
  }

  if((arg == "version") || (arg == "ver")) {
    VersionMessage();
    return 0; // Signal program to exit
  }

  if(arg == "debug") {
    logcfg->debug = 1;
    if(!equal_arg.empty()) {
      logcfg->debug_level = to_int(equal_arg);
    }
    has_valid_args = 1;
  }
  if(arg == "verbose") {
    logcfg->verbose = 1;
    has_valid_args = 1;
  }
  if(arg == "html") {
    output_html = 1;
    output_csv = 0;
    has_valid_args = 1;
  }
  if(arg == "csv") {
    output_csv = 1;
    output_html = 0;
    has_valid_args = 1;
  }
  if(arg == "list_columns") {
    list_columns = 1;
    has_valid_args = 1;
  }
  if(arg == "html_title") {
    if(equal_arg.empty()) {
      std::cout << "ERROR - The html_title switch requires an input argument" << "\n" << std::flush;
      return 0;
    }
    html_table_title = equal_arg;
    has_valid_args = 1;
  }
  if(arg == "html_date") {
    if(equal_arg.empty()) {
      std::cout << "ERROR - The html_date switch requires an input argument" << "\n" << std::flush;
      return 0;
    }
    html_table_date = equal_arg;
    has_valid_args = 1;
  }

  if(arg == "quote_link") {
    if(!equal_arg.empty()) {
      quote_link = equal_arg;
    }
    use_quote_link = 1;
    has_valid_args = 1;
  }

  if(arg == "table" || arg == "tables") {
    if(equal_arg.empty()) {
      std::cout << "ERROR - The table switch requires an input argument" << "\n" << std::flush;
      return 0;
    }
    std::vector<std::string> names;
    SplitList(ToLower(equal_arg.c_str()), ',', names);
    for(size_t i = 0; i < names.size(); i++) {
      if(names[i] == "all") {
	for(int t = 0; TableDefs[t].name; t++) g_tables_arg.push_back(TableDefs[t].name);
	continue;
      }
      if(!FindTableDef(names[i])) {
	std::cout << "ERROR - Unknown table type " << names[i].c_str()
		    << ": use overview, valuation, financial, ownership, performance, technical or all" << "\n" << std::flush;
	return 0;
      }
      g_tables_arg.push_back(names[i]);
    }
    has_valid_args = 1;
  }

  if(arg == "latest") {
    find_latest = 1;
    has_valid_args = 1;
  }

  if(arg == "data_dir") {
    if(equal_arg.empty()) {
      std::cout << "ERROR - The data_dir switch requires an input argument" << "\n" << std::flush;
      return 0;
    }
    data_dir = equal_arg.c_str();
    has_valid_args = 1;
  }

  if(arg == "source") {
    std::string name = ToLower(equal_arg.c_str());
    int found = 0;
    for(int s = 0; SourceNames[s]; s++) {
      if(name == SourceNames[s]) { g_source = (FvSource)s; found = 1; }
    }
    if(!found) {
      std::cout << "ERROR - Unknown source " << name.c_str()
		  << ": use auto, finvizfinance, elite, elite_export or finviz" << "\n" << std::flush;
      return 0;
    }
    has_valid_args = 1;
  }

  if(arg == "top10") {
    top_count = 10;
    has_valid_args = 1;
  }

  if(arg == "top") {
    top_count = equal_arg.empty() ? 10 : to_int(equal_arg);
    if(top_count < 1) {
      std::cout << "ERROR - The top switch requires a count of 1 or more" << "\n" << std::flush;
      return 0;
    }
    has_valid_args = 1;
  }

  if(arg == "top_by") {
    if(equal_arg.empty()) {
      std::cout << "ERROR - The top_by switch requires an input argument" << "\n" << std::flush;
      return 0;
    }
    top_key = SortKey(equal_arg.c_str());
    has_valid_args = 1;
  }

  if(arg == "columns") {
    if(equal_arg.empty()) {
      std::cout << "ERROR - The columns switch requires an input argument" << "\n" << std::flush;
      return 0;
    }
    std::vector<std::string> names;
    SplitList(equal_arg.c_str(), ',', names);
    for(size_t i = 0; i < names.size(); i++) g_output_columns.push_back(SortKey(names[i]));
    has_valid_args = 1;
  }

  if(arg == "min") {
    if(!ParseFilterArg(arg, equal_arg, 0)) return 0;
    has_valid_args = 1;
  }
  if(arg == "max") {
    if(!ParseFilterArg(arg, equal_arg, 1)) return 0;
    has_valid_args = 1;
  }

  if(arg == "upper_volume") {
    FvFilter filter;
    if(equal_arg.empty() || !ParseLimit(equal_arg.c_str(), filter.value)) {
      std::cout << "ERROR - The upper_volume switch requires an input argument" << "\n" << std::flush;
      return 0;
    }
    filter.key = "volume";
    filter.is_max = 0;
    g_filters.push_back(filter);
    has_valid_args = 1;
  }

  if(arg == "change") {
    if(equal_arg.empty()) {
      std::cout << "ERROR - The change switch requires an input argument" << "\n" << std::flush;
      return 0;
    }
    match_change = 1;
    change = to_double(equal_arg);
    has_valid_args = 1;
  }

  if(arg == "lower_price") {
    FvFilter filter;
    if(equal_arg.empty() || !ParseLimit(equal_arg.c_str(), filter.value)) {
      std::cout << "ERROR - The lower_price switch requires an input argument" << "\n" << std::flush;
      return 0;
    }
    filter.key = "price";
    filter.is_max = 1;
    g_filters.push_back(filter);
    has_valid_args = 1;
  }

  if(arg == "descending") {
    sort_descending = 1;
    has_valid_args = 1;
  }

  if(arg == "sortby") {
    if(equal_arg.empty()) {
      std::cout << "ERROR - The sortby switch requires an input argument" << "\n" << std::flush;
      return 0;
    }
    sortby_key = SortKey(equal_arg.c_str()); // Checked against the input once it is read
    has_valid_args = 1;
  }

  if(!has_valid_args) {
    std::cout << "ERROR - Unknown command line switch --" << arg << "\n" << std::flush;
  }
  arg.clear();
  return has_valid_args;
}
// ----------------------------------------------------------- //
// ------------------------------- //
// --------- End of File --------- //
// ------------------------------- //
