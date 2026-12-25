// SPDX-License-Identifier: GPL-3.0-or-later
// hold_cli.h: `osa_services hold tam|fam run|follow|watchlists ...` (one run, then exit; no loop): the TAM swing / FAM
// long hold plan runs of one core (docs/hold_plans.md).
//   run          the full run: the stock pool scored, the top 10 plans, every watch list, the pages and files
//   follow       the open plans moved on the hourly bars since their last check, every page written again
//   watchlists   the watch lists' plans and pages only
// Options: --core NAME (main), --now ISO (the run's clock, default now), --bars FILE, --hot FILE|none, --params FILE,
// --osa-data DIR (the old OSA's data root, read only; default $OSA_DATA), --core-in DIR, --out DIR, --user NAME,
// --no-watchlists, --log FILE, then extra tickers for the pool.
// Data: $OSA_PROD_DATA (required); the output root: $OSA_PROD_DATA/staging/osa_data (a dev core:
// .../cores/hold/<model>/<core>), never the old OSA's data root.
#ifndef OSA_HDATA_HOLD_CLI_H
#define OSA_HDATA_HOLD_CLI_H

namespace osa::hdata {
int hold_main(int argc, char **argv, const char *repo_dir);
}

#endif
