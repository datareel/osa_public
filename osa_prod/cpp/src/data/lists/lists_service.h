// SPDX-License-Identifier: GPL-3.0-or-later
// lists_service.h: build one list file (docs/lists.md). Reads the old OSA's files read-only from the old OSA data
// root, writes only under $OSA_PROD_DATA: the list file into the staging root
// ($OSA_PROD_DATA/staging/osa_data/var/osa_sip_run_cpp/<file>, the same path relative to the data root as the old OSA),
// the fetched inputs into $OSA_PROD_DATA/lists/inputs/<day>/ and a status file per list into
// $OSA_PROD_DATA/lists/status/<list>.json.
#ifndef OSA_LISTS_SERVICE_H
#define OSA_LISTS_SERVICE_H

#include <string>
#include <vector>

#include "lists_config.h"
#include "news_source.h"

namespace osa::lists {

// The feeds-owner guard (one poller per provider: the old OSA owns every feed until the takeover). Reads
// $prod_data/etc/feeds_owner.json (feeds_owner/1), read through the shared guard data::read_feeds_owner
// (cpp/src/data/provider_chain.h); a missing or bad file means the old OSA.
bool osa_owns_feeds(const std::string &prod_data, std::string &why);

const std::vector<std::string> &list_names();   // etf, premium, asset_names
std::string list_file(const std::string &list); // etf_effective.json, premium_effective.json, asset_names.json
std::string job_name(const std::string &list);  // lists_<list>

struct RunOptions {
  std::string prod_data, osa_data, staging, repo;
  std::string bars_file;            // recorded daily bars (feed lines): no fetch
  osa::news::Fetcher *fetcher = nullptr;   // recorded answers or the live fetch; null: no fetch
  std::string no_fetch_why;         // why there is no fetcher (shown when one is needed)
  Ts now = 0;
  double now_epoch = 0;
};

struct RunResult {
  int rc = 0;                       // 0 written, 1 failed (nothing written), 2 refused (no inputs / market hours)
  std::string message, path;
  std::vector<std::string> selected;
};

RunResult build_list(const std::string &list, const RunOptions &o);

std::string staging_file(const std::string &staging, const std::string &list);
std::string status_path(const std::string &prod_data, const std::string &list);

}  // namespace osa::lists

#endif
