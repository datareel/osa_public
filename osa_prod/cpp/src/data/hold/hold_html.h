// SPDX-License-Identifier: GPL-3.0-or-later
// hold_html.h: the HTML helpers of the TAM / FAM pages (the old OSA cpp/osa_hold/hold_html.h): number formats, badges,
// breadcrumbs, the include fragment, the stand-alone page, the sortable table. The website includes these pages, so
// their text is kept byte for byte.
#ifndef OSA_HDATA_HOLD_HTML_H
#define OSA_HDATA_HOLD_HTML_H

#include <optional>
#include <string>
#include <utility>
#include <vector>

#include "hold_py.h"

namespace osa::hdata {

std::string money(const J &v);
std::string price_text(const J &v);
std::string whole(const J &v);
std::string big(const J &v);
std::string hpct(const J &v, int digits = 1, bool sign = false);
std::string escj(const J &v);                         // esc(str(v)), '' for None
std::string badge(const J &text, const std::optional<std::string> &cls = std::nullopt);
std::string crumbs(const std::vector<std::pair<std::string, std::string>> &items);
std::string fragment(const std::string &kind, const std::string &body, const std::string &product, const std::string &product_long);
std::string standalone_page(const std::string &title, const std::string &frag, const std::string &css_href, const std::string &description,
                            const std::string &product);
std::string stylesheet_text();

struct Col3 {
  std::string key, label, type;
};
std::string sortable_table(const std::string &id, const std::vector<Col3> &cols, const std::vector<J> &rows, const std::string &sort_key,
                           bool descending = true, bool search = true, const std::string &empty = "No tickers.",
                           const std::pair<std::string, std::string> &detail = {"", ""});

}  // namespace osa::hdata

#endif
