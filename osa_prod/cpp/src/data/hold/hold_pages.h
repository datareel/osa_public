// SPDX-License-Identifier: GPL-3.0-or-later
// hold_pages.h: the TAM / FAM pages (the old OSA cpp/osa_hold/hold_report.h): the top 10 page (the cards with each
// plan's levels, dates and warnings, the plans still open, the closed plans, every analyzed stock), the watch list
// pages, and the open website's copy with OSA's own values only (no prices: <m>_top10_public.inc.html). The website
// includes <m>_top10.inc.html (ocacore.com /stocks/tam/ and /stocks/fam/) and the watch list fragments.
#ifndef OSA_HDATA_HOLD_PAGES_H
#define OSA_HDATA_HOLD_PAGES_H

#include <functional>
#include <map>
#include <string>
#include <utility>
#include <vector>

#include "hold_models.h"

namespace osa::hdata {

using Links = std::function<std::vector<std::pair<std::string, std::string>>(const std::string &)>;
using Item = std::pair<const J *, const J *>;   // (row or null, plan or null)

struct WatchList {
  std::string user, stem, name;
  std::vector<std::string> products, bad;
};

std::string render_top(Model &m, const std::vector<Item> &picks, const std::vector<Item> &still, const J &closed,
                       const std::vector<const J *> &rows_sorted, size_t rows_count, const std::vector<std::pair<std::string, std::string>> &failed,
                       const std::string &generated, const J &ctx, const Links &links);
std::string render_watchlist(Model &m, const WatchList &wl, const std::map<std::string, J> &rows, const J &book,
                             const std::map<std::string, std::string> &failed, const std::string &generated, const J &ctx, const Links &links);
std::string render_top_public(Model &m, const std::vector<Item> &picks, const std::vector<Item> &still, const J &closed, const std::string &generated,
                              const std::vector<const J *> &rows, size_t rows_count);

// storage.public_text: <article> as <div>; a banned word left in a public file is returned in `warning` (logged)
std::string public_text(std::string text, const std::string &path, std::string &warning);
bool public_banned(const std::string &s);
const char *css_file_name();

}  // namespace osa::hdata

#endif
