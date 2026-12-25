// SPDX-License-Identifier: GPL-3.0-or-later
// etf_list.h: the SIP day trade ETF list (var/osa_sip_run_cpp/etf_effective.json), the port of the old OSA's
// osa_sip_etf_list + sip_run_etf_list.h. the old OSA's SIP plan producer and trader read it ("only fast 3x ETFs are
// day traded"; 912 refusals in 10 days).
//
// Each 3x pool ETF gets speed numbers from its daily bars: ATR % and intraday range % over etf_lookback sessions, the
// ATR % over etf_norm_lookback for the norm, speed_ratio = ATR / norm, speed_score = (ATR + range) / 2 * ratio. One
// that passes the floors (sessions, average volume, dollar volume, ATR %, range %) and is a 3x fund by its name (or
// a reviewed override) is ranked by speed; the fastest are selected up to etf_max, a bull/bear pair together.
#ifndef OSA_LISTS_ETF_LIST_H
#define OSA_LISTS_ETF_LIST_H

#include <map>
#include <string>
#include <vector>

#include "lists_common.h"
#include "lists_config.h"

namespace osa::lists {

// ---- the fund class by name (etf_class.py) ----
struct EtfClass {
  bool etf = false, inverse = false;
  double leverage = 1.0;
  std::string source = "none", note = "not a fund";
};
struct Override { double leverage = 0; bool inverse = false; std::string note; };
using Overrides = std::map<std::string, Override>;
// the reviewed overrides file ({TICKER: {leverage, inverse, note}}; keys starting "_" skipped); {} when missing/bad
Overrides load_overrides(const std::string &path);
// the class of a fund by its override, else by its name (the industry is "Exchange Traded Fund": every pool name is a fund)
EtfClass classify_fund(const std::string &ticker, const std::string &company, const Overrides &ov);

// ---- the numbers ----
struct EtfMetrics {
  long sessions = 0;
  Opt atr_pct, range_pct, avg_volume, dollar_volume, norm_atr_pct, speed_ratio, speed_score, last_close;
  std::string last_day;
};
EtfMetrics etf_metrics(const std::vector<DailyBar> &bars, long lookback, long norm_lookback);
J etf_metrics_json(const EtfMetrics &m);
EtfMetrics etf_metrics_from_json(const J &row);   // a row of an etf_effective.json (the parity test)

struct EtfInputs {
  std::map<std::string, EtfMetrics> metrics;   // per pool ETF (a missing one = no bars)
  std::map<std::string, std::string> names;    // Ticker -> Company from the newest Finviz profile table
  Overrides overrides;
  std::string generated, source;
  double generated_epoch = 0;
};
// the whole etf_effective.json document
J build_etf_doc(const ListsConfig &cfg, const EtfInputs &in);
// the file text: json.dumps(indent=1, sort_keys=True) + "\n"
std::string etf_file_text(const J &doc);

}  // namespace osa::lists

#endif
