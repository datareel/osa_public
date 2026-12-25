// SPDX-License-Identifier: GPL-3.0-or-later
// market_cli.h: `osa_services market ...` (docs/market_data.md). Every fetching command needs --live, its job enabled in
// the jobs file and osa_prod the feeds owner (market_fetch.h); all market jobs ship disabled and the old OSA owns the feeds.
//   feed --live [--once] [--symbols A,B]      the bar feed (a service: polls every feed.every_sec until TERM)
//   quotes --live                             one quote poll
//   history --live --model tam|fam --start-1d DAY [--start-60m DAY] (--symbols A,B | --symbols-file F) [--out-file FILE]
//   info-table --live                         the whole-market table (var/osa_market_reader/finviz_info.csv)
//   tam-report --live [--symbols A,B]         the TAM report's CSV files under all_stocks/ (tamreport/tam_inputs.h)
//   replay feed|quotes|history|info-table --recorded DIR --now EPOCH [--usec N] [the command's options]
//                                             the same code on recorded answers (no network, no guard)
//   status                                    the feeds owner, the jobs, the last run of each command
//   keys                                      the key store records and fields the sources use (never a value)
// Common: --out DIR (default $OSA_PROD_DATA/staging/osa_data; never the old OSA's data root), --in DIR (the old OSA's data
// root, read only: default $OSA_DATA).
#ifndef OSA_MARKET_CLI_H
#define OSA_MARKET_CLI_H

namespace osa::market {
int market_main(int argc, char **argv, const char *repo_dir);
}

#endif
