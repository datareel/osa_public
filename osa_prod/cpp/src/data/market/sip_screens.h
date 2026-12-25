// SPDX-License-Identifier: GPL-3.0-or-later
// sip_screens.h: the SIP run's screens (the old OSA cpp/osa_fetch/screens.h + finviz.h, the `osa_fetch screens` step of
// osa_sip_driver): the run inputs folder's universe.csv and gainers.csv (+ _dtypes.json), as pandas writes them.
//
//   universe  the Finviz universe: the four screener tables the market_screener job saved
//             (var/stock_market_data/finvizelite_{overview,technical,performance,ownership}_stock_table_*.csv, at most
//             finviz_max_age hours old), joined by ticker (an outer merge, tickers sorted), Source "Finviz", plus the
//             movers screen's new tickers. The gather never downloads the four tables itself (one poller: the
//             market_screener job does). No fresh table: the screener chain's universe file
//             (var/osa_screener/universe.csv, the Nasdaq or Yahoo backup rows), as the old OSA fell back to its free
//             screens. Then the pre-screen (price band, average volume, no ETF, Pre_Score, best first).
//   gainers   regular and pre-market: one shared Finviz export for the movers and the gainers screens (each table
//             once per exchange at the looser filters, each screen's own filters applied per exchange); after
//             hours: the after-hours export. The Alpaca gainers scan's rows (the market_gainers job's scan file)
//             are merged in (a bigger Alpaca move wins on a shared ticker, then the Alpaca-only rows).
// The Finviz exports go through the screener provider chain (service sip_screens): finviz_elite (paid) first; when
// it does not answer, yfinance_screens' day_gainers screen gives the gainers rows (a FAIL with an alert, as every
// fallback from a paid primary); nasdaq_screener has no gainers screen. Numbers are read as pandas reads them
// (pandas_xstrtod) and written as repr, so the files are byte for byte the old OSA's on the same answers.
#ifndef OSA_SIP_SCREENS_H
#define OSA_SIP_SCREENS_H

#include <functional>
#include <map>
#include <string>
#include <vector>

#include "market_json.h"
#include "types.h"

namespace osa::market::screens {

// a frame: the column order and the rows (col -> value: text, a number, or null for NaN / missing)
struct DFrame {
  std::vector<std::string> cols;
  std::vector<OJ> rows;
  bool has(const std::string &c) const;
  void add_col(const std::string &c);
};
double cnum(const OJ &r, const std::string &c);        // NaN when missing or not a number
std::string cstr(const OJ &r, const std::string &c);   // "" when missing or not text

// a CSV as text fields (quotes, doubled quotes, \r dropped, empty lines skipped)
std::vector<std::vector<std::string>> csv_rows(const std::string &text);
// pandas' C parser's float (precise_xstrtod); NaN when not a number
double pandas_xstrtod(const std::string &text);
// universe.parse_number: "12.5%", "1.2M", "$3", "-" -> NaN
double parse_number(std::string t);

// an export or a saved table as text rows, "No." left out
struct RawTable {
  std::vector<std::string> cols;
  std::vector<std::vector<std::string>> rows;
};
bool raw_from_text(const std::string &text, RawTable &t, std::string &why);   // the header must hold Ticker
// normalize_finviz: Finviz's column names -> the old OSA's, text columns as text (Ticker upper case), numbers as pandas
// reads them (scale_raw: Market Cap / Shares x 1e6, Average Volume x 1e3, as an export comes), bad / repeated tickers out
DFrame normalize(const RawTable &t, bool scale_raw);
// the outer merge on Ticker: a's columns then b's new ones, the union of tickers sorted
DFrame merge_outer(const DFrame &a, const DFrame &b);

// the Finviz filter codes the old OSA's export URL builds
std::string avg_volume_code(const std::string &label);    // "Over 2M" -> sh_avgvol_o2000 ("Any" -> "")
std::string rel_volume_filter(double x);
std::string price_over_filter(double x);
std::string change_up_filter(double x);
// f= of one export: the exchange code, the average volume code, geo_usa unless countries "all", then the extras
std::string export_filters(const std::string &exchange, const std::string &avg_volume, const std::string &countries,
                           const std::vector<std::string> &extra);

// One Finviz export (table, exchange NASDAQ / NYSE / AMEX, f= filters, sort ""), true with the table or false with why
using Exporter = std::function<bool(const std::string &table, const std::string &exchange, const std::string &filters,
                                    const std::string &sort, RawTable &out, std::string &why)>;

struct Settings {
  OJ st;   // the run's settings record
  double num(const char *k, double d) const;
  bool flag(const char *k, bool d) const;
  std::string text(const char *k, const std::string &d) const;
  std::vector<std::string> tables() const;
};

// the four saved tables joined (throws std::runtime_error when none is fresh); log gets the old OSA's lines
DFrame finviz_universe(const Settings &S, const std::string &table_dir, Ts now, std::vector<std::string> &log);
// the screener chain's universe file (Nasdaq / Yahoo rows), when written at most max_age_h ago; throws when none
DFrame chain_universe(const std::string &out_root, double max_age_h, Ts now, std::vector<std::string> &log);
// the shared movers + gainers export (false: a screen is off, nothing asked)
bool movers_and_gainers(const Settings &S, const Exporter &ex, std::vector<std::string> &log, DFrame &movers, DFrame &gainers,
                        int &failed, int &asked);
DFrame finviz_movers(const Settings &S, const Exporter &ex, std::vector<std::string> &log, int &failed, int &asked);
DFrame finviz_gainers(const Settings &S, const Exporter &ex, std::vector<std::string> &log, int &failed, int &asked);
DFrame afterhours_gainers(const Settings &S, const Exporter &ex, std::vector<std::string> &log, int &failed, int &asked);
// the Alpaca gainers rows from a scan document ({"seen": [...]}: the market_gainers job's file): the run's own price,
// spread, top and dollar volume floors (alpaca_gainers_*), Source as the scan gave it
DFrame alpaca_rows(const OJ &scan, const Settings &S);
// Yahoo's day_gainers quotes as gainers rows (the backup when Finviz does not answer)
DFrame yahoo_gainers(const std::vector<OJ> &quotes, const Settings &S);
DFrame merge_alpaca(DFrame fv, const DFrame &al);
DFrame prescreen(DFrame df, const Settings &S);
// the frame as pandas writes it: the CSV text and the dtypes JSON text (osa_fetch screens)
std::pair<std::string, std::string> frame_csv(const DFrame &f);

}  // namespace osa::market::screens

#endif
