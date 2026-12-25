// SPDX-License-Identifier: GPL-3.0-or-later
// news_watch.h: the news watch list builder (the old OSA cpp/osa_news_hot/runners.h watch::build and the news manager's
// named / movers / hot additions, CHANGELOG A111). The per-symbol and batch news sources (the paid chain, the free
// company news supplements and the chain's free backup) ask about these symbols, best tier first.
//
// Written to $OSA_PROD_DATA/news/watch_input.json ({"schema": "news_watch_input/1", "updated", "symbols": {SYM: {"tier",
// "sources"}}, "counts"}) by `osa_services news check` each run (every minute) and `osa_services news watch`; a poll whose
// file is missing or older than kWatchMaxAgeSec builds it first. The contract export copies it to the output root's
// news/watch.json for OTT (news_contract.h). Before A111 nothing wrote watch_input.json, so after the takeover the
// polls read the output root's news/watch.json, which the export rebuilt from itself: the list froze at the
// takeover's symbols.
//
// The groups (the old OSA's tiers; a symbol keeps its best tier and every group that named it), read from the output
// root (output_root.h: the old OSA's data root after the takeover, the staging root before):
//   0 trader          today's trade ledgers: trading/<api>/<mode>/<day>[_short].jsonl and
//                     cores/<core>/trading/<api>/<mode>/<day>[_short].jsonl (osa_prod's other cores; ledger_export.h)
//   0 1-min movers    today's fires of the 1-minute trigger (news/hot/pm_triggers.jsonl) and news/hot/runners.json
//                     (the old OSA's worker put both on tier 0: "news hot list", "1-min movers")
//   1 SIP lists       screeners/sip/reports/sip_daytrade_top10_{pre,regular,post}.csv, sip_daytrade_top10.csv (the full
//                     files, not A226's *_derived copies), and the own day list cores/<osa_core>/screeners/sip/reports/
//                     sip_daytrade_top10.csv of each enabled osa_prod SIP core ($OSA_PROD_DATA/cores/*/core.json: enabled, not a
//                     hold model, osa_core set; with no core.json there, every core folder of the root). A236: the old OSA's
//                     sip_top10.csv (not written since 2026-10-16) and the lists of cores osa_prod does not run are not read.
//   2 SIP movers      sip_movers_{pre,regular,post}.csv, the first 25 of each
//   3 TAM/FAM         screeners/<tam|fam>/reports/<m>_summary.json top10, <m>_plans.json active, and
//                     profiles/<user>/watchlists/*.txt
//   4 SIP candidates  sip_candidates.csv
//   5 named by feeds  symbols the market wide sources (halts, SEC, wires) named in the last named_keep_hours (24),
//                     newest first, at most max_named (400) not already in a group above (osa_prod's store day files)
// A file that is missing or unreadable adds nothing (fail-safe, AGENTS.md rule 11): the others still make the list.
//
// A236 staleness guard: each list file above (the SIP lists and movers, the candidates, the TAM/FAM summary and plans,
// the enabled cores' day lists, news/hot/runners.json) whose last write is more than max_trading_days (2) trading days
// before now (osa calendar: the trading days after the file's US Eastern day up to now's) is skipped; so is a required
// one that is missing (all but runners.json, and the core folders when osa_prod has no core.json). Each skip is listed in the
// document's "skipped" ({"source": <path under the root>, "why": "stale"|"missing", "modified", "trading_days"}) and
// write_watch_input raises it once a day as a warn alert watch_source_stale:<source>:<day> or
// watch_source_missing:<source>:<day> ($OSA_PROD_DATA/var/alerts.jsonl). Not guarded (their content is dated): today's
// ledgers, today's lines of pm_triggers.jsonl, the feeds' named symbols; nor the owner's profile watch lists.
// "sources_used" lists the guarded files read.
#ifndef OSA_NEWS_WATCH_H
#define OSA_NEWS_WATCH_H

#include <string>
#include <vector>

#include "calendar.h"
#include "news_item.h"

namespace osa::news {

constexpr int kWatchMaxAgeSec = 600;   // a poll rebuilds a watch_input.json older than this (news check runs each minute)

struct WatchSettings {
  int named_keep_hours = 24;   // the old OSA named_keep_hours
  int max_named = 400;         // the old OSA max_named
  int movers_per_file = 25;    // the old OSA: the first 25 of each sip_movers_<phase>.csv
  int max_trading_days = 2;    // A236: a list file written more trading days ago than this is skipped (and alerted)
};

// A236: the trading days after `from` up to and including `to` (0 when to <= from), osa's calendar
int watch_trading_days(const cal::Date &from, const cal::Date &to);

// The watch list at now: {"schema", "updated", "symbols": {SYM: {"tier", "sources"}}, "counts": {group: n}}
OJ build_watch(const std::string &out_root, const std::string &prod_data, Ts now, const WatchSettings &s = {});
std::string watch_input_path(const std::string &prod_data);   // $OSA_PROD_DATA/news/watch_input.json
// A236: one warn alert per skipped source of a built list (doc "skipped"), once per key and day; the count written
int raise_watch_alerts(const std::string &prod_data, const OJ &doc, Ts now);
// Build and write watch_input.json (its skipped sources alerted); false (why set) when it could not be written
bool write_watch_input(const std::string &out_root, const std::string &prod_data, Ts now, std::string *why = nullptr,
                       size_t *symbols = nullptr);
// The watch file a poll reads: watch_input.json, built first when it is missing or older than max_age_sec
std::string ensure_watch_input(const std::string &out_root, const std::string &prod_data, Ts now, int max_age_sec = kWatchMaxAgeSec);

}  // namespace osa::news

#endif
