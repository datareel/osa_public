/*
Copyright (c) 2022-2026 DataReel Software Development

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation, either version 3 of the License, or
(at your option) any later version, with the additional terms in the
NOTICE file.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU
General Public License for more details.

You should have received a copy of the GNU General Public License
along with this program. If not, see <https://www.gnu.org/licenses/>.

NOT FINANCIAL ADVICE: for data analysis only; see NOTICE.
*/
// SPDX-License-Identifier: GPL-3.0-or-later

// hold_html.h: the TAM / FAM pages' HTML helpers (osa_public python/osa_hold/osa_hold/htmlkit.py): number formats,
// badges, breadcrumbs, the include fragment, the stand-alone page and the sortable table.
//
// NOTICE: Rules based estimate from public market data. It is not financial advice.

#ifndef OSA_HOLD_HTML_H
#define OSA_HOLD_HTML_H

#include <map>
#include <vector>

#include "hold_fmt.h"
#include "hold_text.h"

namespace hold {

inline std::string stylesheet_text() { std::string s; for(const char **p = STYLESHEET_PARTS; *p; p++) s += *p; return s; }

inline std::string money(const J &v) { auto x = num(v); return x ? commas(fixed(*x, 2)) : "&ndash;"; }
inline std::string price(const J &v) {
  auto x = num(v);
  if(!x) return "&ndash;";
  return std::fabs(*x) >= 1 ? commas(fixed(*x, 2)) : fixed(*x, 4);
}
inline std::string whole(const J &v) { auto x = num(v); return x ? commas(fixed(*x, 0)) : "&ndash;"; }
inline std::string big(const J &v) {
  auto x = num(v);
  if(!x) return "&ndash;";
  static const std::pair<double, const char *> L[] = {{1e12, "T"}, {1e9, "B"}, {1e6, "M"}, {1e3, "K"}};
  for(auto &l : L) if(std::fabs(*x) >= l.first) return commas(fixed(*x / l.first, 2)) + l.second;
  return commas(fixed(*x, 0));
}
// htmlkit.pct: '&ndash;' for none; signed and non-zero: the osa-up / osa-down span
inline std::string hpct(const J &v, int digits = 1, bool sign = false) {
  auto x = num(v);
  if(!x) return "&ndash;";
  std::string text = pctf(*x, digits, sign);
  if(sign && *x) return std::string("<span class=\"") + (*x > 0 ? "osa-up" : "osa-down") + "\">" + text + "</span>";
  return text;
}
inline std::string badge_class(const std::string &t) {
  static const std::map<std::string, std::string> M = {{"BUY", "osa-buy"}, {"SELL", "osa-sell"}, {"SHORT SELL", "osa-short"}, {"HOLD", ""},
    {"Bullish", "osa-buy"}, {"Bearish", "osa-sell"}, {"Mixed", ""}, {"Sideways", ""}, {"LONG WATCH", "osa-buy"}, {"SHORT WATCH", "osa-short"},
    {"WATCH", ""}, {"High", "osa-sell"}, {"Moderate", "osa-warn"}, {"Low", ""}, {"Strong", "osa-buy"}, {"Fair", "osa-warn"},
    {"Weak", "osa-sell"}, {"Poor", "osa-sell"}};
  auto it = M.find(t); return it == M.end() ? "" : it->second;
}
// badge(text, cls): cls none -> the class of the word
inline std::string badge(const J &text, const std::optional<std::string> &cls = std::nullopt) {
  if(text.is_null() || (text.is_string() && text.get<std::string>().empty()) || (text.is_number_float() && std::isnan(text.get<double>()))) return "";
  std::string c = cls ? *cls : badge_class(py_str(text));
  std::string classes = "osa-badge";
  if(!c.empty()) classes += " " + c;
  return "<span class=\"" + classes + "\">" + escj(text) + "</span>";
}
inline std::string badge(const std::string &text, const std::string &cls) { return badge(J(text), std::optional<std::string>(cls)); }

inline std::string crumbs(const std::vector<std::pair<std::string, std::string>> &items) {   // (text, href or '')
  std::string out = std::string("<nav class=\"osa-crumbs\" aria-label=\"Breadcrumb\"><a href=\"") + SITE_URL + "\">" + SITE_NAME + "</a>";
  for(auto &i : items) {
    out += "<span aria-hidden=\"true\">/</span>";
    out += i.second.empty() ? "<span>" + esc(i.first) + "</span>" : "<a href=\"" + esc(i.second) + "\">" + esc(i.first) + "</a>";
  }
  return out + "</nav>";
}

inline std::string fragment(const std::string &kind, const std::string &body, const std::string &product, const std::string &product_long) {
  return "<!-- " + product + " report (" + kind + "), " + VENDOR + ". Include file: style with " + CSS_FILE + "; see " + SITE_URL + " -->\n"
         "<div class=\"osa osa-" + kind + "\">\n" + body + "\n<p class=\"osa-footer\"><a href=\"" + SITE_URL + "\">" + product + "</a> (" +
         product_long + ") by " + VENDOR + ". " + esc(DISCLAIMER) + "</p>\n</div>\n";
}

inline std::string standalone_page(const std::string &title, const std::string &frag, const std::string &css_href, const std::string &description,
                                   const std::string &product) {
  return std::string("<!doctype html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n"
                     "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n<meta name=\"description\" content=\"") +
         esc(description) + "\">\n<meta name=\"robots\" content=\"noindex\">\n<meta name=\"author\" content=\"" + VENDOR + "\">\n"
         "<meta name=\"generator\" content=\"" + product + "\">\n<link rel=\"icon\" href=\"" + ICON + "\">\n<link rel=\"stylesheet\" href=\"" +
         esc(css_href) + "\">\n<title>" + esc(title) + " | " + product + "</title>\n</head>\n<body class=\"osa-standalone\" data-osa-theme=\"auto\">\n" +
         frag + "</body>\n</html>\n";
}

struct Col3 { std::string key, label, type; };
inline bool numeric_type(const std::string &t) {
  return t == "score" || t == "money" || t == "price" || t == "pct" || t == "spct" || t == "int" || t == "dec1" || t == "dec2" || t == "big";
}

inline std::string cell(const Col3 &c, const J &row) {
  const J &value = jget(row, c.key.c_str());
  auto v = num(value);
  std::string sortv;
  bool nanv = value.is_null() || (value.is_number_float() && std::isnan(value.get<double>()));
  if(numeric_type(c.type)) sortv = v ? py_repr(*v) : "";
  else if(nanv) sortv = "";
  else sortv = escj(value);
  std::string attr = " data-v=\"" + sortv + "\"";
  if(c.type == "ticker") {
    const J &href = jget(row, "href");
    std::string inner = truthy(href) ? "<a href=\"" + escj(href) + "\">" + escj(value) + "</a>" : escj(value);
    return "<td class=\"osa-tick\"" + attr + ">" + inner + "</td>";
  }
  if(c.type == "score") {
    double w = v ? std::max(0.0, std::min(100.0, *v)) : 0.0;
    std::string text = v ? fixed(*v, 0) : "&ndash;";
    return "<td class=\"osa-scorecell\"" + attr + "><div class=\"osa-meter\"><div class=\"osa-meter-track\"><div class=\"osa-meter-fill\" style=\"width:" +
           fixed(w, 0) + "%\"></div></div><span>" + text + "</span></div></td>";
  }
  if(c.type == "badge") return "<td" + attr + ">" + badge(value) + "</td>";
  std::string t;
  bool fmt = true;
  if(c.type == "money") t = money(value);
  else if(c.type == "price") t = price(value);
  else if(c.type == "int") t = whole(value);
  else if(c.type == "big") t = big(value);
  else if(c.type == "pct") t = hpct(value);
  else if(c.type == "spct") t = hpct(value, 1, true);
  else if(c.type == "dec1") t = v ? fixed(*v, 1) : "&ndash;";
  else if(c.type == "dec2") t = v ? fixed(*v, 2) : "&ndash;";
  else fmt = false;
  if(fmt) return "<td class=\"osa-num\"" + attr + ">" + t + "</td>";
  std::string text = nanv ? "" : py_str(value);
  if(c.type == "date") text = text.substr(0, 16);
  if(c.type == "wrap") return "<td class=\"osa-wrap\"" + attr + "><div>" + esc(text) + "</div></td>";
  return "<td" + attr + ">" + esc(text) + "</td>";
}

inline std::string sortable_table(const std::string &id, const std::vector<Col3> &cols, const std::vector<J> &rows, const std::string &sort_key,
                                  bool descending = true, bool search = true, const std::string &empty = "No tickers.",
                                  const std::pair<std::string, std::string> &detail = {"", ""}) {
  std::string order = descending ? "descending" : "ascending", head, body;
  for(auto &c : cols)
    head += "<th data-k=\"" + esc(c.key) + "\"" + (numeric_type(c.type) ? " class=\"osa-num\"" : "") + " aria-sort=\"" +
            (c.key == sort_key ? order : "none") + "\"><button type=\"button\">" + esc(c.label) + "</button></th>";
  for(auto &r : rows) {
    body += "<tr>";
    for(auto &c : cols) body += cell(c, r);
    body += "</tr>";
    if(!detail.first.empty()) {
      const J &t = jget(r, detail.first.c_str());
      if(t.is_string() && !t.get<std::string>().empty())
        body += "<tr class=\"osa-detail\"><td colspan=\"" + std::to_string(cols.size()) + "\"><div><span class=\"osa-muted\">" + esc(detail.second) +
                ":</span> " + escj(t) + "</div></td></tr>";
    }
  }
  if(rows.empty()) body = "<tr><td colspan=\"" + std::to_string(cols.size()) + "\" class=\"osa-muted\">" + esc(empty) + "</td></tr>";
  std::string tools;
  if(search && !rows.empty())
    tools = "<div class=\"osa-toolbar\"><input type=\"search\" data-osa-filter=\"" + esc(id) + "\" placeholder=\"Search...\" aria-label=\"Search the table\">"
            "<span class=\"osa-muted\" data-osa-count=\"" + esc(id) + "\">" + std::to_string(rows.size()) + " tickers</span></div>";
  return tools + "<div class=\"osa-table-wrap\"><table class=\"osa-sum osa-sortable\" id=\"" + esc(id) + "\"><thead><tr>" + head + "</tr></thead><tbody>" +
         body + "</tbody></table></div>";
}

}  // namespace hold

#endif
