// SPDX-License-Identifier: GPL-3.0-or-later
// sip_validation.h: the SIP day validation pages (docs/sip_confidence.md "The day validation pages"), the port of
// the old OSA's osa_sip_validate render_validation and its files. The day trade top 10 made before the open (the same
// list the outcome store replays for the regular session, sip_outcomes.h find_session_list) is checked to its plan
// on the regular session's bars with a fixed share count, and written as the old OSA wrote it:
//   screeners/sip/validation/sip_validation_<day>.csv                the plan check table (the old OSA's columns; the
//                                                                    public frame, the whole one in var/internal/...)
//   screeners/sip/validation/sip_validation_latest.inc.html         the fragment, and sip_validation_<day>.inc.html
//   screeners/sip/validation/sip_validation_latest_public.inc.html  the public fragment (no dollar or share columns,
//                                                                    no net total), and sip_validation_<day>_public.inc.html
//   screeners/sip/validation/sip_validation_latest.html             the stand-alone page
// the old OSA's "Trader replay" section (the paper trader run again over the day) and its _trader.csv are not made: a
// re-run of the trader is replay data, never published (CHANGELOG D60). The "Fill check" section needs a broker
// ledger osa_prod does not keep (as on the trader page). the old OSA rendered the same page without both sections on the
// days it had neither, so the page is the old OSA's page of such a day byte for byte.
#ifndef OSA_SIP_VALIDATION_H
#define OSA_SIP_VALIDATION_H

#include <string>
#include <vector>

#include "sip_io.h"
#include "sip_outcomes.h"

namespace osa::sipconf {

inline constexpr const char *VALIDATION_TITLE = "Day trade validation";

struct ValidationDay {
  std::string day;                     // YYYY-MM-DD
  int shares = 1000;
  bool have_list = false;
  std::vector<osa::sip::json> rows;   // the old OSA's validation rows (DT_Rank, Ticker, ..., the replay's columns)
  std::vector<std::string> missing;    // picks with no regular-session bars
};

// The list's picks replayed on the regular session (09:30 to the close) of `bars`
ValidationDay validation_day(const std::string &data_root, MarketSource &bars, const cal::Date &day, int shares = 1000, bool one_entry = false);
// A list row and its replay as the old OSA's validation row
osa::sip::json validation_row(const CsvRow &pick, const SimResult &sim, const std::string &day);
// the old OSA's summary: picks, taken, wins, win_rate, net_dollars, net_pct, shares
osa::sip::json validation_total(const std::vector<osa::sip::json> &rows, int shares);
// The fragment (pub: the public copy); generated: "YYYY-MM-DD HH:MM:SS" ET
std::string render_validation(const ValidationDay &v, const std::string &generated, bool pub);
// The CSV (the old OSA's column order, 4 decimals); pub: storage.public_frame (the file next to the pages; the whole
// table goes to its var/internal twin)
std::string validation_csv(const std::vector<osa::sip::json> &rows, bool pub = true);
// $OSA_PUBLIC_FRAGMENTS (default on; off / 0 / no / false skip the public copies), as the old OSA
bool public_fragments_on();
// Writes the files above under <root>/screeners/sip/validation (nothing when the day has no row and no missing
// pick); returns the paths written, relative to root
std::vector<std::string> write_validation_files(const std::string &root, const ValidationDay &v, const std::string &generated,
                                                bool public_copies);

}  // namespace osa::sipconf

#endif
