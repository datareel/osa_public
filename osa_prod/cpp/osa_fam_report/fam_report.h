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

// fam_report.h: the OSA FAM company reports in C++ (osa_public python/osa_fam: longhold.FamModel.after_run,
// pipeline.write_company / write_summary / merge_summary, report.py, htmlkit.py), from the fundamentals cache
// (var/osa_fam/fundamentals/<TICKER>.json: row, checks, toxic signals). Byte for byte the Python's pages and CSVs; the
// frames, rounding and CSV writing are tam_write.h's (pandas' column types, DataFrame.round, the public frame).
//
// NOTICE: Rules based estimate from public company data. It is not financial advice.

#ifndef OSA_FAM_REPORT_H
#define OSA_FAM_REPORT_H

#include "fam_text.h"
#include "tam_write.h"

namespace famr {

using hold::J;
namespace fs = std::filesystem;
using hold::commas;
using hold::esc;
using hold::fixed;
using hold::jget;
using hold::num;
using hold::py_repr;
using hold::py_str;
using tam::Frame;
using tam::Kind;

inline std::string stylesheet_text() { std::string s; for(const char **p = STYLESHEET_PARTS; *p; p++) s += *p; return s; }
inline const J &badge_class() { static J j = J::parse(BADGE_CLASS_JSON); return j; }
inline const J &rating_text() { static J j = J::parse(RATING_TEXT_JSON); return j; }

inline std::string escv(const J &v) { return v.is_null() ? "" : esc(py_str(v)); }
inline std::string money(const J &v) { auto x = num(v); return x ? commas(fixed(*x, 2)) : "&ndash;"; }
inline std::string whole(const J &v) { auto x = num(v); return x ? commas(fixed(*x, 0)) : "&ndash;"; }
inline std::string big(const J &v) {
  auto x = num(v);
  if(!x) return "&ndash;";
  static const std::pair<double, const char *> L[] = {{1e12, "T"}, {1e9, "B"}, {1e6, "M"}, {1e3, "K"}};
  for(auto &l : L) if(std::fabs(*x) >= l.first) return commas(fixed(*x / l.first, 2)) + l.second;
  return commas(fixed(*x, 0));
}
inline std::string pct(const J &v, int digits = 1, bool sign = false) {
  auto x = num(v);
  if(!x) return "&ndash;";
  std::string text = hold::pctf(*x, digits, sign);
  if(sign && *x) return std::string("<span class=\"") + (*x > 0 ? "osa-up" : "osa-down") + "\">" + text + "</span>";
  return text;
}
// badge(text, cls=None -> BADGE_CLASS[str(text)], big)
inline std::string badge(const J &text, const std::optional<std::string> &cls = std::nullopt, bool big_badge = false) {
  if(text.is_null() || (text.is_string() && text.get<std::string>().empty()) || (text.is_number_float() && std::isnan(text.get<double>()))) return "";
  std::string c;
  if(cls) c = *cls;
  else { const J &m = badge_class(); auto it = m.find(py_str(text)); c = it == m.end() ? "" : it->get<std::string>(); }
  std::string classes = "osa-badge";
  if(!c.empty()) classes += " " + c;
  if(big_badge) classes += " osa-big";
  return "<span class=\"" + classes + "\">" + escv(text) + "</span>";
}
inline std::string crumbs(const std::vector<std::pair<std::string, std::string>> &items) {
  std::string out = std::string("<nav class=\"osa-crumbs\" aria-label=\"Breadcrumb\"><a href=\"") + SITE_URL + "\">" + SITE_NAME + "</a>";
  for(auto &i : items) {
    out += "<span aria-hidden=\"true\">/</span>";
    out += i.second.empty() ? "<span>" + esc(i.first) + "</span>" : "<a href=\"" + esc(i.second) + "\">" + esc(i.first) + "</a>";
  }
  return out + "</nav>";
}
inline std::string fragment(const std::string &kind, const std::string &body) {
  return std::string("<!-- ") + PRODUCT + " report (" + kind + "), " + VENDOR + ". Include file: style with " + CSS_FILE + "; see " + SITE_URL +
         " -->\n<div class=\"osa osa-" + kind + "\">\n" + body + "\n<p class=\"osa-footer\"><a href=\"" + SITE_URL + "\">" + PRODUCT + "</a> (" +
         PRODUCT_LONG + ") by " + VENDOR + ". " + esc(DISCLAIMER) + "</p>\n</div>\n";
}
inline std::string standalone_page(const std::string &title, const std::string &frag, const std::string &css_href, const std::string &description) {
  return std::string("<!doctype html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n"
                     "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n<meta name=\"description\" content=\"") +
         esc(description) + "\">\n<meta name=\"robots\" content=\"noindex\">\n<meta name=\"author\" content=\"" + VENDOR + "\">\n"
         "<meta name=\"generator\" content=\"" + PRODUCT + "\">\n<link rel=\"icon\" href=\"" + ICON + "\">\n<link rel=\"stylesheet\" href=\"" +
         esc(css_href) + "\">\n<title>" + esc(title) + " | " + PRODUCT + "</title>\n</head>\n<body class=\"osa-standalone\" data-osa-theme=\"auto\">\n" +
         frag + "</body>\n</html>\n";
}

// ---- htmlkit.sortable_table (FAM's: a cell's sort value is '' unless num() reads it)
inline bool numeric_type(const std::string &t) {
  return t == "score" || t == "money" || t == "pct" || t == "spct" || t == "int" || t == "dec1" || t == "dec2" || t == "big";
}
inline bool isnanv(const J &v) { return v.is_number_float() && std::isnan(v.get<double>()); }
inline std::string cell(const std::string &kind, const std::string &key, const J &row) {
  const J &value = jget(row, key.c_str());
  auto v = num(value);
  // FAM's htmlkit: '' when the value is no number, repr for a number column, else the escaped text
  std::string sortv = !v ? "" : (numeric_type(kind) ? py_repr(*v) : escv(value));
  std::string attr = " data-v=\"" + sortv + "\"";
  if(kind == "ticker") {
    const J &href = jget(row, "href");
    bool h = href.is_string() && !href.get<std::string>().empty();
    std::string inner = h ? "<a href=\"" + escv(href) + "\">" + escv(value) + "</a>" : escv(value);
    return "<td class=\"osa-tick\"" + attr + ">" + inner + "</td>";
  }
  if(kind == "score") {
    double w = v ? std::max(0.0, std::min(100.0, *v)) : 0.0;
    std::string text = v ? fixed(*v, 0) : "&ndash;";
    return "<td class=\"osa-scorecell\"" + attr + "><div class=\"osa-meter\"><div class=\"osa-meter-track\"><div class=\"osa-meter-fill\" style=\"width:" +
           fixed(w, 0) + "%\"></div></div><span>" + text + "</span></div></td>";
  }
  if(kind == "badge") return "<td" + attr + ">" + badge(value) + "</td>";
  std::string t;
  bool fmt = true;
  if(kind == "money") t = money(value);
  else if(kind == "int") t = whole(value);
  else if(kind == "big") t = big(value);
  else if(kind == "pct") t = pct(value);
  else if(kind == "spct") t = pct(value, 1, true);
  else if(kind == "dec1") t = v ? fixed(*v, 1) : "&ndash;";
  else if(kind == "dec2") t = v ? fixed(*v, 2) : "&ndash;";
  else fmt = false;
  if(fmt) return "<td class=\"osa-num\"" + attr + ">" + t + "</td>";
  std::string text = (value.is_null() || isnanv(value)) ? "" : py_str(value);
  if(kind == "date") text = text.substr(0, 16);
  if(kind == "wrap") return "<td class=\"osa-wrap\"" + attr + "><div>" + esc(text) + "</div></td>";
  return "<td" + attr + ">" + esc(text) + "</td>";
}
inline std::string sortable_table(const std::string &id, const J &columns, const std::vector<J> &rows, const std::string &sort_key, bool descending = true,
                                  bool search = true, const std::string &empty = "No tickers.", const std::pair<std::string, std::string> &detail = {"", ""}) {
  std::string order = descending ? "descending" : "ascending", head, body;
  for(auto &c : columns) {
    std::string k = c[0], label = c[1], t = c[2];
    head += "<th data-k=\"" + esc(k) + "\"" + (numeric_type(t) ? " class=\"osa-num\"" : "") + " aria-sort=\"" + (k == sort_key ? order : "none") +
            "\"><button type=\"button\">" + esc(label) + "</button></th>";
  }
  for(auto &r : rows) {
    body += "<tr>";
    for(auto &c : columns) body += cell(c[2], c[0], r);
    body += "</tr>";
    if(!detail.first.empty()) {
      const J &t = jget(r, detail.first.c_str());
      if(t.is_string() && !t.get<std::string>().empty())
        body += "<tr class=\"osa-detail\"><td colspan=\"" + std::to_string(columns.size()) + "\"><div><span class=\"osa-muted\">" + esc(detail.second) +
                ":</span> " + escv(t) + "</div></td></tr>";
    }
  }
  if(rows.empty()) body = "<tr><td colspan=\"" + std::to_string(columns.size()) + "\" class=\"osa-muted\">" + esc(empty) + "</td></tr>";
  std::string tools;
  if(search && !rows.empty())
    tools = "<div class=\"osa-toolbar\"><input type=\"search\" data-osa-filter=\"" + esc(id) + "\" placeholder=\"Search...\" aria-label=\"Search the table\">"
            "<span class=\"osa-muted\" data-osa-count=\"" + esc(id) + "\">" + std::to_string(rows.size()) + " tickers</span></div>";
  return tools + "<div class=\"osa-table-wrap\"><table class=\"osa-sum osa-sortable\" id=\"" + esc(id) + "\"><thead><tr>" + head + "</tr></thead><tbody>" + body +
         "</tbody></table></div>";
}

// ---- report.py
inline bool truthy(const J &r, const char *k) {
  if(!r.contains(k)) return false;
  const J &v = r[k];
  if(v.is_null()) return false;
  if(v.is_boolean()) return v.get<bool>();
  if(v.is_number()) { double x = v.get<double>(); return x != 0 || std::isnan(x); }
  if(v.is_string()) return !v.get_ref<const std::string &>().empty();
  return true;
}
inline std::string getstr(const J &r, const char *k, const std::string &d = "") { if(!r.contains(k)) return d; return r[k].is_null() ? "None" : py_str(r[k]); }

inline std::string checks_table(const J &checks, const std::string &category) {
  std::string body;
  for(auto &c : checks) {
    if(py_str(jget(c, "Category")) != category) continue;
    std::string value = escv(jget(c, "Value"));
    const J &pts = jget(c, "Points");
    body += "<tr><td>" + escv(jget(c, "Check")) + "</td><td class='osa-num'>" + (value.empty() ? "&ndash;" : value) + "</td><td class='osa-num'>" +
            (pts.is_null() ? std::string("&ndash;") : py_str(pts)) + "/" + py_str(jget(c, "Max")) + "</td><td class='" + (pts.is_null() ? "osa-muted" : "") +
            "'>" + escv(jget(c, "Verdict")) + "</td></tr>";
  }
  return "<table><thead><tr><th>Check</th><th class='osa-num'>Value</th><th class='osa-num'>Points</th><th>Verdict</th></tr></thead><tbody>" + body +
         "</tbody></table>";
}
inline std::string signals_table(const J &signals) {
  std::string body;
  for(auto &s : signals) {
    const J &hit = jget(s, "Hit");
    std::string verdict;
    bool truth = hit.is_boolean() ? hit.get<bool>() : (hit.is_number() ? hit.get<double>() != 0 : !hit.is_null());
    if(hit.is_null()) verdict = "<td class='osa-muted'>no data</td>";
    else if(!truth) verdict = "<td>no</td>";
    else verdict = "<td>" + badge(J("Yes"), std::string(py_str(jget(s, "Group")) == "Warning sign" ? "osa-warn" : "osa-sell")) + "</td>";
    std::string value = escv(jget(s, "Value"));
    body += "<tr><td>" + escv(jget(s, "Group")) + "</td><td>" + escv(jget(s, "Signal")) + "</td><td>" + (value.empty() ? "&ndash;" : value) + "</td>" + verdict + "</tr>";
  }
  return "<table><thead><tr><th>Group</th><th>Signal</th><th>Value</th><th>Found</th></tr></thead><tbody>" + body + "</tbody></table>";
}
inline std::string value_table(const std::vector<std::pair<std::string, std::string>> &rows) {
  std::string o = "<dl class=\"osa-kv\">";
  for(auto &r : rows) o += "<dt>" + esc(r.first) + "</dt><dd>" + r.second + "</dd>";
  return o + "</dl>";
}

inline std::string render_ticker_page(const J &r, const J &checks, const J &signals) {
  std::string symbol = py_str(r["Ticker"]);
  auto score = num(jget(r, "FAM_Score"));
  std::string rating = getstr(r, "FAM_Rating");
  std::vector<std::string> wh;
  for(const char *k : {"Exchange", "Sector", "Industry"}) if(truthy(r, k)) wh.push_back(escv(r[k]));
  std::string where;
  for(size_t i = 0; i < wh.size(); i++) where += (i ? " &middot; " : "") + wh[i];
  std::vector<std::string> pl;
  for(const char *k : {"City", "State", "Country"}) if(truthy(r, k)) pl.push_back(py_str(r[k]));
  std::string place;
  for(size_t i = 0; i < pl.size(); i++) place += (i ? ", " : "") + pl[i];
  std::string website = truthy(r, "Website") ? py_str(r["Website"]) : "";
  std::string site = (website.rfind("http://", 0) == 0 || website.rfind("https://", 0) == 0)
                         ? " &middot; <a href=\"" + esc(website) + "\" rel=\"noopener nofollow\">" + esc(website) + "</a>" : "";
  const J &rt = rating_text();
  std::string rtext = rt.contains(rating) ? rt[rating].get<std::string>() : rating;
  auto cov = num(jget(r, "Coverage"));
  std::string status_badge = (truthy(r, "Toxic_Status") && rating != "Toxic") ? badge(r["Toxic_Status"], std::nullopt, true) : "";
  std::string hero = "<section class=\"osa-hero\">\n<div>\n<h1>" + esc(symbol) + " <small class=\"osa-muted\">" + (r.contains("Company") ? escv(r["Company"]) : "") +
      "</small></h1>\n<div class=\"osa-price\">" + money(jget(r, "Price")) + "<small>" + where + "</small></div>\n<div class=\"osa-badges\">" +
      badge(J(rtext), rating == "Toxic" ? std::optional<std::string>("osa-sell") : std::nullopt, true) + "\n" + status_badge + "\n" +
      badge(J("Data for " + pct(jget(r, "Coverage"), 0) + " of the checks"), std::string((cov ? *cov : 0) >= .5 ? "" : "osa-warn")) + "</div>\n"
      "<p class=\"osa-why\">" + esc(place) + site + "</p>\n</div>\n<div class=\"osa-hero-side\">\n<div class=\"osa-ring\" style=\"--p:" + fixed(score ? *score : 0, 0) +
      "\" title=\"FAM score: 0 = weakest, 100 = strongest fundamentals\">\n<div><b>" + (score ? fixed(*score, 0) : std::string("&ndash;")) +
      "</b><span>FAM<br>score</span></div></div>\n<span class=\"osa-muted\">Generated " + (r.contains("Generated") ? escv(r["Generated"]) : "") + "</span>\n</div></section>";
  std::string cards;
  for(auto &cj : J::parse(CATEGORIES_JSON)) {
    std::string category = cj.get<std::string>(), key = "Score_" + category;
    std::replace(key.begin(), key.end(), ' ', '_');
    auto part = num(jget(r, key.c_str()));
    std::string part_text = part ? fixed(*part, 0) + "/100" : "&ndash;";
    cards += "<section class='osa-card'><h2>" + esc(category) + " <span class='osa-muted'>" + part_text + "</span></h2>" + checks_table(checks, category) + "</section>";
  }
  auto g = [&](const char *k) -> const J & { return jget(r, k); };
  std::string rec = truthy(r, "Recommendation") ? py_str(r["Recommendation"]) : "-";
  std::string key = value_table({
      {"Trailing / forward EPS", money(g("Trailing_EPS")) + " / " + money(g("Forward_EPS"))},
      {"Trailing / forward P/E", money(g("Trailing_PE")) + " / " + money(g("Forward_PE"))},
      {"Debt / equity (mrq)", money(g("Debt_To_Equity"))},
      {"Return on equity / assets", pct(g("ROE")) + " / " + pct(g("ROA"))},
      {"Gross / operating / net margin", pct(g("Gross_Margin")) + " / " + pct(g("Operating_Margin")) + " / " + pct(g("Profit_Margin"))},
      {"Revenue / EBITDA", big(g("Total_Revenue")) + " / " + big(g("EBITDA"))},
      {"Free / operating cash flow", big(g("Free_Cash_Flow")) + " / " + big(g("Operating_Cash_Flow"))},
      {"Cash / debt", big(g("Total_Cash")) + " / " + big(g("Total_Debt"))},
      {"Market cap / enterprise value", big(g("Market_Cap")) + " / " + big(g("Enterprise_Value"))},
      {"Dividend yield / payout", pct(g("Dividend_Yield")) + " / " + pct(g("Payout_Ratio"))},
      {"Analyst targets low / mean / high", money(g("Target_Low")) + " / " + money(g("Target_Mean")) + " / " + money(g("Target_High"))},
      {"Analysts / recommendation", big(g("Analyst_Count")) + " / " + esc(rec)},
      {"52 week low / high", money(g("Low_52W")) + " / " + money(g("High_52W"))},
      {"Float / short % of float", big(g("Float_Shares")) + " / " + pct(g("Short_Percent_Of_Float"))},
      {"Employees", big(g("Employees"))},
      {"Book value per share", money(g("Book_Value"))}});
  std::string status = truthy(r, "Toxic_Status") ? py_str(r["Toxic_Status"]) : "";
  std::string toxic_card;
  if(signals.is_array() && !signals.empty()) {
    std::string found = !status.empty() ? "<p><b>" + esc(status) + ":</b> " + (r.contains("Toxic_Reasons") ? escv(r["Toxic_Reasons"]) : "") + "</p>"
                                        : "<p>No toxic asset signals found.</p>";
    toxic_card = "<section class='osa-card osa-wide'><h2>Toxic asset checks " + (!status.empty() ? badge(J(status)) : badge(J("Clear"), std::string("osa-buy"))) +
                 "</h2>" + found + signals_table(signals) + "<p class='osa-note'>" + esc(TOXIC_NOTE) + "</p></section>";
  }
  std::string body = crumbs({{"Fundamentals", SUMMARY_LINK}, {symbol, ""}}) + "\n" + hero + "\n<div class=\"osa-grid\">\n" + (!status.empty() ? toxic_card : "") +
      "\n" + cards + "\n<section class=\"osa-card\"><h2>Key numbers</h2>" + key + "</section>\n" + (status.empty() ? toxic_card : "") + "\n</div>\n"
      "<p class=\"osa-note\">FAM score (0-100): profitability 25 (EPS, EPS growth, ROE, net margin), valuation 25 (forward P/E, PEG,\n"
      "price / book, EV / EBITDA), financial health 25 (debt / equity, current ratio, free cash flow), growth 15 (revenue and\n"
      "earnings growth) and analyst view 10 (upside to the mean target, recommendation). Checks without data are left out and\n"
      "the score is scaled to the rest. 70+ strong, 50+ fair, 30+ weak, below 30 poor.</p>";
  return fragment("ticker", body);
}
inline std::string ticker_title(const J &r) { return py_str(r["Ticker"]) + " fundamental analysis - " + getstr(r, "FAM_Rating"); }
inline std::string ticker_description(const J &r) {
  return py_str(r["Ticker"]) + ": FAM score " + getstr(r, "FAM_Score", "None") + ", profitability, valuation, financial health and growth";
}

inline std::string render_summary_page(const Frame &summary, const std::string &generated) {
  std::vector<J> rows;
  std::map<std::string, int> counts;
  for(auto &r : summary.rows) {
    J rec = r;
    const J &rep = jget(r, "Report");
    bool has = !(rep.is_null() || (rep.is_string() && rep.get<std::string>().empty())) ;
    rec["href"] = has ? "../" + py_str(rep) : "";
    rows.push_back(rec);
    const J &fr = jget(r, "FAM_Rating");
    if(!tam::missing(fr)) counts[py_str(fr)]++;
  }
  std::string stats;
  for(const char *k : {"Strong", "Fair", "Weak", "Poor"}) {
    std::string lk = k;
    for(auto &c : lk) c = (char)std::tolower((unsigned char)c);
    stats += badge(J(std::to_string(counts[k]) + " " + lk));
  }
  stats += badge(J(std::to_string(counts["Toxic"]) + " toxic"), counts["Toxic"] ? std::optional<std::string>("osa-sell") : std::nullopt);
  std::vector<J> toxic_rows;
  for(auto &r : rows) if(py_str(jget(r, "FAM_Rating")) == "Toxic") toxic_rows.push_back(r);
  std::string toxic_html;
  if(!toxic_rows.empty())
    toxic_html = "<section class=\"osa-card osa-wide\" style=\"margin:16px 0\">\n<h2>Toxic assets " + badge(J(std::to_string(toxic_rows.size())), std::string("osa-sell")) +
        "</h2>\n<p class=\"osa-sub\">Companies with a recent, repeated or upcoming reverse split and severe financial distress or delisting\n"
        "risk. High risk of bankruptcy, heavy dilution or delisting to the OTC market.</p>\n" +
        sortable_table("osa-fam-toxic", J::parse(TOXIC_COLUMNS_JSON), toxic_rows, "FAM_Score", true, false, "No tickers.", {"Toxic_Reasons", "Why"}) + "\n</section>";
  std::string body = crumbs({{"Fundamentals", ""}}) + "\n<h1>" + esc(SUMMARY_TITLE) +
      "</h1>\n<p class=\"osa-sub\">Strongest fundamentals first; companies with limited data, then toxic assets, last. Click a column heading to sort. Updated " +
      esc(generated) + "</p>\n<div class=\"osa-stats\">" + stats + "</div>\n" + toxic_html + "\n" +
      sortable_table("osa-fam-sum", J::parse(SUMMARY_COLUMNS_JSON), rows, "Rank", false) +
      "\n<p class=\"osa-note\">FAM score (0-100) from fundamentals only; the category columns are each out of 100. Risk marks toxic assets and companies at risk. "
      "ETFs and funds are not analyzed.\nOpen a ticker for every check and number.</p>\n<p class=\"osa-note\">" + esc(TOXIC_NOTE) + "</p>\n" + TABLE_SCRIPT;
  return fragment("summary", body);
}

// ---- pipeline.py
struct Paths {
  fs::path root;
  fs::path fam() const { return root / "fam"; }
  fs::path summary() const { return fam() / "summary_reports"; }
  fs::path css() const { return fam() / "css"; }
  fs::path ticker(const std::string &s) const { return fam() / tam::ticker_dir_name(s); }
};

// write_company: <TICKER>_fundamentals / _checks / _toxic CSVs, the report page (fragment, stand-alone, per run)
inline J write_company(const J &row, const J &checks, const J &signals, const Paths &p, int keep_runs, const std::string &stamp) {
  std::string symbol = py_str(row["Ticker"]), name = tam::ticker_dir_name(symbol);
  fs::path folder = p.ticker(symbol);
  std::error_code ec;
  fs::create_directories(folder, ec);
  tam::atomic_write_csv(tam::round_numbers(tam::frame_of({row}), 6), folder / (name + "_fundamentals_" + stamp + ".csv"));
  std::vector<J> cv(checks.begin(), checks.end()), sv(signals.begin(), signals.end());
  tam::atomic_write_csv(tam::frame_of(cv), folder / (name + "_checks_" + stamp + ".csv"));
  tam::atomic_write_csv(tam::frame_of(sv), folder / (name + "_toxic_" + stamp + ".csv"));
  std::string frag = render_ticker_page(row, checks, signals);
  std::string page = standalone_page(ticker_title(row), frag, std::string("../css/") + CSS_FILE, ticker_description(row));
  hold::atomic_write(folder / (name + ".inc.html"), frag);
  hold::atomic_write(folder / (name + ".html"), page);
  hold::atomic_write(folder / (name + "_report_" + stamp + ".html"), page);
  tam::prune_runs(folder, keep_runs);
  return row;
}

// merge_summary (replace: this run's rows only): toxic last, then limited data, FAM_Score high to low, Ticker; Rank
inline Frame merge_summary(const std::vector<J> &rows) {
  Frame m = tam::frame_of(rows);
  int si = m.index("FAM_Score");
  if(si >= 0 && m.kind[(size_t)si] != Kind::FLT && m.kind[(size_t)si] != Kind::INT) {
    m.kind[(size_t)si] = Kind::FLT;
    for(auto &r : m.rows) { J &v = r["FAM_Score"]; double x; if(hold::num(v)) v = J(*hold::num(v)); else if(v.is_string() && tam::parse_float(v.get<std::string>(), x)) v = J(x); else v = J(NAN); }
  }
  auto score = [](const J &r) -> std::optional<double> { const J &v = jget(r, "FAM_Score"); if(v.is_number() && !v.is_boolean() && !std::isnan(v.get<double>())) return v.get<double>(); return std::nullopt; };
  std::stable_sort(m.rows.begin(), m.rows.end(), [&](const J &a, const J &b) {
    bool ta = py_str(jget(a, "FAM_Rating")) == "Toxic", tb = py_str(jget(b, "FAM_Rating")) == "Toxic";
    if(ta != tb) return !ta;
    bool la = py_str(jget(a, "FAM_Rating")) == "Limited data", lb = py_str(jget(b, "FAM_Rating")) == "Limited data";
    if(la != lb) return !la;
    auto sa = score(a), sb = score(b);
    if(sa && sb && *sa != *sb) return *sa > *sb;
    if(sa.has_value() != sb.has_value()) return sa.has_value();
    return py_str(jget(a, "Ticker")) < py_str(jget(b, "Ticker"));
  });
  int ri = m.index("Rank");
  if(ri >= 0) { m.cols.erase(m.cols.begin() + ri); m.kind.erase(m.kind.begin() + ri); for(auto &r : m.rows) r.erase("Rank"); }
  m.cols.insert(m.cols.begin(), "Rank");
  m.kind.insert(m.kind.begin(), Kind::INT);
  for(size_t i = 0; i < m.rows.size(); i++) {
    J o = J::object();
    o["Rank"] = (long long)(i + 1);
    for(auto it = m.rows[i].begin(); it != m.rows[i].end(); ++it) o[it.key()] = it.value();
    m.rows[i] = o;
  }
  return m;
}

// merge_rows: the rows merge_summary ranks (the analyzer: earlier runs' rows first, then this run's); default this run's
inline void write_summary(const Paths &p, const std::vector<J> &rows, const std::string &stamp, const std::string &generated, int keep_runs,
                          const std::vector<J> *merge_rows = nullptr) {
  std::error_code ec;
  fs::create_directories(p.summary(), ec);
  tam::atomic_write_csv(tam::round_numbers(tam::frame_of(rows), 6), p.summary() / ("fam_summary_" + stamp + ".csv"));
  Frame merged = merge_summary(merge_rows ? *merge_rows : rows);
  tam::atomic_write_csv(tam::round_numbers(merged, 6), p.summary() / "fam_summary.csv");
  // the page reads the frame's values: rounding is for the CSV only
  std::string frag = render_summary_page(merged, generated);
  hold::atomic_write(p.summary() / "fam_summary.inc.html", frag);
  hold::atomic_write(p.summary() / "fam_summary.html", standalone_page(SUMMARY_TITLE, frag, std::string("../css/") + CSS_FILE, SUMMARY_DESCRIPTION));
  tam::prune_runs(p.summary(), keep_runs);
}

// longhold.FamModel.after_run: every stock's company report, then the summary of the top 10 and open plan stocks
// funds: ticker -> the cache entry ({row, checks, signals}); returns the reports written
inline int after_run(const fs::path &root, const std::vector<std::string> &tickers, const std::map<std::string, J> &funds, const std::set<std::string> &pub,
                     const std::string &stamp, const std::string &generated, int keep_runs, const std::function<void(const std::string &)> &warn) {
  Paths p{root};
  std::error_code ec;
  for(auto d : {root / "logs", p.summary(), p.css()}) fs::create_directories(d, ec);
  hold::atomic_write(p.css() / CSS_FILE, stylesheet_text());
  std::vector<J> rows;
  std::set<std::string> seen;
  for(auto &t : tickers) {
    if(!seen.insert(t).second) continue;
    auto it = funds.find(t);
    if(it == funds.end() || !it->second.contains("row")) continue;
    try {
      rows.push_back(write_company(it->second["row"], jget(it->second, "checks"), jget(it->second, "signals"), p, keep_runs, stamp));
    } catch(const std::exception &e) { warn(t + ": company report not written (" + e.what() + ")"); }
  }
  std::vector<J> keep;
  for(auto &r : rows) if(pub.count(py_str(r["Ticker"]))) keep.push_back(r);
  if(!keep.empty()) write_summary(p, keep, stamp, generated, keep_runs);
  return (int)keep.size();
}

}  // namespace famr

#endif
