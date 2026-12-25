// SPDX-License-Identifier: GPL-3.0-or-later
// market_bars.h: bars from a provider's answer, and the pieces every market file is built from:
//   - the ticker guard (the old OSA feed_guard.h, 12/14): a symbol is A-Z 0-9 . -, 1-10 characters, a letter or digit
//     first; a watch list file's words ('#' to the end of a line is a comment);
//   - the provider's bar records (Alpaca's {"t", "o", "h", "l", "c", "v", "n", "vw"}) kept as given (OJ) next to
//     the numbers osa_prod computes with;
//   - the session window (04:00-20:00 US Eastern with extended hours, else 09:30-16:00) and the daily key (the US
//     Eastern session day of the bar's time);
//   - the aggregations: N-minute bars on the UTC grid (5 minute feed bars from 1 minute bars) and the hours as Yahoo
//     cuts them (60 minutes from 30 minute bars: 9:30, 10:30, ...; the TAM / FAM bars_latest.json 60m rows).
// Duplicates of one time keep the last record (the old OSA history_many); every list is oldest first.
#ifndef OSA_MARKET_BARS_H
#define OSA_MARKET_BARS_H

#include <map>
#include <string>
#include <vector>

#include "calendar.h"
#include "market_json.h"
#include "types.h"

namespace osa::market {

bool valid_symbol(const std::string &s);
std::vector<std::string> list_words(const std::string &text);
// the valid symbols in order (duplicates kept); each word that is not a ticker once in dropped
std::vector<std::string> keep_valid(const std::vector<std::string> &in, std::vector<std::string> &dropped);
// a symbol as the bars API takes it ("" = not there: an index ^X, a pair X=F, a foreign .XX suffix); '-' -> '.'
std::string api_symbol(const std::string &s);

struct RawBar {
  Ts t = 0;                         // the bar's start, UTC seconds (a daily bar: as the provider dated it)
  long day = 0;                     // the US Eastern day number (cal::days_from_civil) of t
  double o = 0, h = 0, l = 0, c = 0, v = 0;
  OJ rec;                           // the provider's record, as it came
};
using BarSet = std::map<std::string, std::vector<RawBar>>;   // symbol (as the caller asked) -> bars, oldest first

// One page of the bars API: {"bars": {SYM: [records]}, "next_page_token": ...}. Records are appended to raw (per
// API symbol); next is the next page's token ("" = last page). false with why when the body is not such an answer.
bool parse_bars_page(const std::string &body, std::map<std::string, std::vector<OJ>> &raw, std::string &next, std::string &why);

enum class Frame { Minute, Daily };
// records -> bars: minute bars inside the window [lo, hi) (minutes of the US Eastern day), daily bars keyed by their
// US Eastern day. volume_int: the volume is read as a whole number first (the old OSA's feed: int64 then float).
std::vector<RawBar> to_bars(const std::vector<OJ> &records, Frame f, int lo = 240, int hi = 1200, bool volume_int = true);

// N-second bars on the UTC grid (t - t % step): open of the first, high max, low min, close of the last, volume summed
std::vector<RawBar> aggregate(const std::vector<RawBar> &in, int step_sec);
// the hours of 30 minute bars as Yahoo cuts them: pre-market on clock hours (a bucket never crosses 9:30), the
// regular session from 9:30 in agg-minute steps, post-market from 16:00
std::vector<RawBar> yahoo_hours(const std::vector<RawBar> &m30, int agg = 60);

long et_day(Ts t);                       // the US Eastern day number of a UTC time
std::string day_iso(long day);           // YYYY-MM-DD
long today_et(Ts now);
// the first day of a yfinance period at now ("5d": the fifth trading day back counting today when it trades, "1y":
// one year back less one day, "Nwk", "Nmo", "ytd"); -1 when not a period
long period_first_day(const std::string &period, Ts now);
std::string iso_utc(Ts t);               // 2026-12-14T09:00:00Z

}  // namespace osa::market

#endif
