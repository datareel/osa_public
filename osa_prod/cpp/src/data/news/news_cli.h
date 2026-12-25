// SPDX-License-Identifier: GPL-3.0-or-later
// news_cli.h: `osa_services news ...` (one command, then exit; no loop):
//   poll --source NAME --live [--watch FILE] [--once | --for SEC]
//                                              one run of one supplement (halts, SEC, wires); refused unless --live
//                                              is given AND the job news_source_NAME is enabled in the jobs file (all
//                                              are disabled now); a chain source is refused (polled by --chain only)
//   poll --chain --live [--watch FILE]         one cycle of the news provider chain (etc/providers.json, paid first;
//                                              docs/data_providers.md); refused unless the job news_chain is enabled
//   Both polls fetch nothing while the old OSA owns the feeds ($OSA_PROD_DATA/etc/feeds_owner.json, default the old OSA).
//   check [--staging DIR] [--watch FILE]       staleness per source and overall (alerts, news/status.json) and the
//                                              OOA / OTT files into the staging root (never ~/osa_data)
//   status                                     the service's status and each source's status file
//   watch                                      build the watch list now (news_watch.h; news check does it each run)
//   sec-tickers --live [--max-age-hours H] [--force]
//                                              refresh news/sec/company_tickers.json (news_sec_tickers.h); refused
//                                              unless --live and the job news_sec_tickers is enabled
//   replay --recorded DIR [--enable all|a,b] [--staging DIR] [--now-check SEC]
//                                              recorded answers through the pipeline with their own clock
//   view SYMBOL [--hours H]                    the NewsView answer for one stock (veto, reason, stale)
//   calendar [fetch|set|show] ...              the economic and earnings calendar (cpp/src/data/calendar/news_calendar.h)
//   facts [--live] ...                         the nightly facts cache (news_facts.h)
// Data: $OSA_PROD_DATA (required); the jobs file: $OSA_PROD_DATA/etc/jobs.json, else the repo's etc/jobs.json; the
// watch list: --watch, else $OSA_PROD_DATA/news/watch_input.json (news_watch.h: `news check` builds it each run, a poll
// builds it when it is missing or older than 10 minutes; `news watch` builds it now).
// A supplement with poll_sec under 60 s (nasdaq_halts 20, sec 30, wires 30) polls again when due within one run, for
// 40 s (--for SEC sets the budget, --once polls once); the printed report is the last poll that ran, "polls" the count.
#ifndef OSA_NEWS_CLI_H
#define OSA_NEWS_CLI_H

namespace osa::news {
int news_main(int argc, char **argv, const char *repo_dir);
}

#endif
