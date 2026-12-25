// SPDX-License-Identifier: GPL-3.0-or-later
// news_contract.h: the news files OOA and OTT read from the old OSA today, written by osa_prod in the same paths (relative
// to the data root), fields and line format, into a staging root (default $OSA_PROD_DATA/staging/osa_data), never
// into ~/osa_data. The takeover points the readers at it (or copies it) only with the owner's go.
//
//   db/news/store/<day>/news.jsonl      OOA (automate/ooa_osa_news.sh -> osa_news.sh feed), OTT (ott news):
//                                       the store lines, byte for byte the osa_prod day files (news_item.h line format)
//   news/watch.json                     OTT (screen_elite.h osa_news_watch): {"updated", "host", "symbols": {SYM:
//                                       {"tier", "sources", "polled"}}}, compact JSON
//   news/bus/events.jsonl, news/bus/wake  OTT (runners_scan.h, ott watch halts): {"id", "time", "ts", "kind",
//                                       "symbols", "rating", "title", "source", "by"}, Python json.dumps lines
//   var/osa_news_manager/cpp_alert_feed_nasdaq_halts.json  OTT (osa_halts_failing): {"at", "local", "reason"}
//
// news/hot/runners.json, gap_plan/, ah_watch/, pm_triggers.jsonl and the bus's spike / gap_plan events are written
// by news_hot.h (`osa_services news hot`). The bus's macro events are not ported.
#ifndef OSA_NEWS_CONTRACT_H
#define OSA_NEWS_CONTRACT_H

#include <string>
#include <vector>

#include "news_item.h"

namespace osa::news {

std::string staging_root(const std::string &prod_data);   // $OSA_PROD_DATA/staging/osa_data

// one bus line (no newline), as the old OSA's bus.h publish writes it (Python json.dumps defaults)
std::string bus_line(const std::string &id, const std::string &time_text, double ts, const std::string &kind,
                     const std::vector<std::string> &symbols, const std::string &rating, const std::string &title,
                     const std::string &source, const std::string &by);
// the wake file's text
std::string wake_text(double ts, const std::string &id, const std::string &kind, const std::vector<std::string> &symbols);
// the halts alert file's text (json.dumps(indent=1), no newline at the end)
std::string halts_alert_text(double at, const std::string &local, const std::string &reason);

bool strong_rating(const std::string &rating);   // explode, up_lot, down_lot, dumped: it goes on the bus

struct ExportReport {
  int days = 0, lines = 0, bus_events = 0;
  bool watch = false, halts_alert = false;
  std::string error;
};
// Bring the staging root up to date at now: the day files' new lines, the bus events of the new strong items
// (explode / up_lot / down_lot / dumped, at most 3 symbols, published in the last 6 h, once per symbol, rule and
// rating a day), watch.json from watch_file (the old OSA's watch.json shape), the halts alert when the halts source
// failed its alert_after_failures polls in a row in a market session.
ExportReport export_contract(const std::string &prod_data, const std::string &staging, const std::string &watch_file, Ts now,
                             const std::string &host = "");

}  // namespace osa::news

#endif
