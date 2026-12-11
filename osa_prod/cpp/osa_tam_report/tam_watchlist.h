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

// tam_watchlist.h: the OSA TAM sortable summary table (report_summary.render_table_page) and the watch list reports
// with their index pages (watchlist.py: --manifest), as osa_public's python/osa_tam writes them.
//
// NOTICE: Rules based estimate from public market data. It is not financial advice.

#ifndef OSA_TAM_WATCHLIST_H
#define OSA_TAM_WATCHLIST_H

#include <iostream>

#include "tam_core.h"

namespace tam {

static const char *SUMMARY_DIR_NAME = "summary_reports";
static const char *SUMMARY_CSV = "all_stocks_summary.csv";
static const char *SUMMARY_HTML = "all_stocks_summary.html";
static const char *CSS_DIR_NAME = "css";

static const std::vector<std::string> PAGE_COLUMNS = {
    "Rank", "Ticker", "Report", "Bullish_Score", "Final_Action", "Trend", "Close", "Buy_Target_1", "Sell_Target_1", "Stop",
    "Squeeze_Target_1", "Trend_Age_Bars", "Expected_Remaining_Bars", "Expected_End", "Prob_Continue", "Score", "RSI_14", "ADX_14",
    "Options_Bias", "Put_Call_Volume_Ratio", "Gamma_Squeeze_Risk", "Short_Squeeze_Risk", "Short_Percent_Of_Float",
    "Short_Interest_Pattern", "Next_Earnings", "Latest_Catalyst", "As_Of", "Generated"};

inline std::string action_class(const std::string &a) {
  if(a == "BUY") return "osa-buy";
  if(a == "SELL") return "osa-sell";
  if(a == "SHORT SELL") return "osa-short";
  return "";
}
inline std::string trend_class(const std::string &t) { return t == "Bullish" ? "osa-buy" : t == "Bearish" ? "osa-sell" : ""; }

struct Paths {
  fs::path root;
  fs::path all_stocks() const { return root / "all_stocks"; }
  fs::path summary() const { return all_stocks() / SUMMARY_DIR_NAME; }
  fs::path css() const { return all_stocks() / CSS_DIR_NAME; }
};

// report_summary.summary_rows
inline J summary_rows(const Frame &f) {
  J out = J::array();
  for(auto &r : f.rows) {
    J o = J::object();
    for(auto &c : PAGE_COLUMNS) if(f.has(c)) o[c] = jget(r, c.c_str());
    out.push_back(hold::clean_for_json(o));
  }
  return out;
}

// report_summary.render_table_page
inline std::string render_table_page(const Frame &summary, const std::string &generated, const std::string &heading, const std::string &crumbs_html,
                                     const std::string &ticker_base = "../", const std::vector<std::string> *tickers = nullptr,
                                     const std::string &kind = "summary", const std::string &extra_html = "") {
  J data = J::object();
  data["generated"] = generated;
  data["rows"] = summary_rows(summary);
  if(tickers) { J t = J::array(); for(auto &x : *tickers) t.push_back(x); data["tickers"] = t; }
  std::string body = crumbs_html + "\n<div id=\"osa-summary\">\n<h1>" + esc(heading) + "</h1>\n"
      "<p class=\"osa-sub\">Most bullish first. Click any column heading to sort by it, click again to reverse.\n"
      "Updated <span id=\"osa-generated\">" + esc(generated) + "</span> &middot; <span class=\"osa-live\" id=\"osa-live\"></span></p>\n"
      "<div class=\"osa-stats\" id=\"osa-stats\"></div>\n<div class=\"osa-toolbar\">\n"
      "<input id=\"osa-q\" type=\"search\" placeholder=\"Search ticker, action, catalyst...\" aria-label=\"Search\">\n"
      "<select id=\"osa-trend\" aria-label=\"Trend\"><option value=\"\">All trends</option><option>Bullish</option>\n"
      "<option>Sideways</option><option>Bearish</option></select>\n"
      "<select id=\"osa-action\" aria-label=\"Action\"><option value=\"\">All actions</option><option>BUY</option><option>HOLD</option>\n"
      "<option>SELL</option><option>SHORT SELL</option></select>\n<span class=\"osa-muted\" id=\"osa-count\"></span>\n</div>\n"
      "<div class=\"osa-table-wrap\"><table class=\"osa-sum\" id=\"osa-sum\" data-osa-base=\"" + esc(ticker_base) +
      "\"><thead><tr></tr></thead><tbody></tbody></table></div>\n" + extra_html +
      "<p class=\"osa-note\">Bullish score (0-100) combines the seven indicator votes, the confirmed trend, options call / put\n"
      "volume, gamma and short squeeze scores and the short interest pattern. Action is after options and squeeze\n"
      "confirmation. Buy targets are where to buy on a pull back or down trend, sell targets where to take profit on an\n"
      "up trend. Open a ticker for its full report and charts.</p>\n</div>\n"
      "<script type=\"application/json\" id=\"osa-summary-data\">" + json_for_script(data) + "</script>\n"
      "<script>" + SUMMARY_SCRIPT + "</script>";
  return fragment(kind, body);
}

// the rows of these tickers, Bullish_Score (to_numeric) high to low with blanks last, then Ticker A to Z (a stable sort)
inline Frame pick_sorted(const Frame &summary, const std::vector<std::string> &tickers) {
  std::set<std::string> want(tickers.begin(), tickers.end());
  Frame f = summary;
  f.rows.clear();
  for(auto &r : summary.rows) { const J &t = jget(r, "Ticker"); if(t.is_string() && want.count(t.get<std::string>())) f.rows.push_back(r); }
  auto score = [](const J &r) -> std::optional<double> {
    const J &v = jget(r, "Bullish_Score");
    if(v.is_number() && !v.is_boolean()) { double x = v.get<double>(); if(std::isnan(x)) return std::nullopt; return x; }
    if(v.is_boolean()) return v.get<bool>() ? 1.0 : 0.0;
    if(v.is_string()) { double x; if(parse_float(v.get<std::string>(), x) && !std::isnan(x)) return x; }
    return std::nullopt;
  };
  std::stable_sort(f.rows.begin(), f.rows.end(), [&](const J &a, const J &b) {
    auto sa = score(a), sb = score(b);
    if(sa && sb && *sa != *sb) return *sa > *sb;
    if(sa.has_value() != sb.has_value()) return sa.has_value();
    return py_str(jget(a, "Ticker")) < py_str(jget(b, "Ticker"));
  });
  return f;
}
inline std::vector<std::string> missing_tickers(const Frame &rows, const std::vector<std::string> &tickers) {
  std::set<std::string> have;
  for(auto &r : rows.rows) have.insert(py_str(jget(r, "Ticker")));
  std::vector<std::string> out;
  for(auto &t : tickers) if(!have.count(t)) out.push_back(t);
  return out;
}
inline std::string join(const std::vector<std::string> &v, const std::string &sep) {
  std::string o;
  for(size_t i = 0; i < v.size(); i++) o += (i ? sep : "") + v[i];
  return o;
}

// watchlist.render_watchlist
inline std::string render_watchlist(const Frame &summary, const std::string &name, const std::vector<std::string> &tickers, const Paths &paths,
                                    const fs::path &out_dir, const std::string &generated, bool index_link) {
  Frame rows = pick_sorted(summary, tickers);
  for(size_t i = 0; i < rows.rows.size(); i++) rows.rows[i]["Rank"] = (long long)(i + 1);
  if(!rows.has("Rank")) { rows.cols.push_back("Rank"); rows.kind.push_back(Kind::INT); }
  auto missing = missing_tickers(rows, tickers);
  std::string extra;
  if(!missing.empty())
    extra = "<p class=\"osa-note\">No report yet for " + std::to_string(missing.size()) + " of " + std::to_string(tickers.size()) + " tickers: " +
            esc(join(missing, ", ")) + ". Check the ticker symbols and the analyzer log.</p>\n";
  std::string summary_link = relpath(paths.summary() / SUMMARY_HTML, out_dir);
  std::vector<std::pair<std::string, std::string>> trail = {{"All stocks", summary_link}};
  if(index_link) trail.push_back({out_dir.parent_path().filename().string() + " watch lists", "index.html"});
  trail.push_back({name, ""});
  return render_table_page(rows, generated, name, crumbs(trail), relpath(paths.all_stocks(), out_dir) + "/", &tickers, "watchlist", extra);
}

inline fs::path fragment_path(const fs::path &output) {
  std::string n = output.filename().string();
  if(n.size() >= 5 && n.compare(n.size() - 5, 5, ".html") == 0) n = n.substr(0, n.size() - 5);
  return output.parent_path() / (n + ".inc.html");
}

inline int write_watchlist_report(const Paths &paths, const std::string &name, const std::vector<std::string> &tickers, const fs::path &output,
                                  const std::string &generated, const Frame &summary, bool index_link) {
  fs::path out_dir = output.parent_path();
  std::string frag = render_watchlist(summary, name, tickers, paths, out_dir, generated, index_link);
  std::string css_href = relpath(paths.css() / CSS_FILE, out_dir);
  std::string description = "OSA TAM trend summary of the " + name + " watch list (" + std::to_string(tickers.size()) + " tickers)";
  hold::atomic_write(fragment_path(output), frag);
  hold::atomic_write(output, standalone_page(name, frag, css_href, description));
  std::set<std::string> want(tickers.begin(), tickers.end());
  int found = 0;
  for(auto &r : summary.rows) if(want.count(py_str(jget(r, "Ticker")))) found++;
  return found;
}

inline std::string lower(std::string s) { for(auto &c : s) c = (char)std::tolower((unsigned char)c); return s; }

// ---- the index page of a reports folder
inline int action_order(const std::string &a) { return a == "BUY" ? 0 : a == "HOLD" ? 1 : a == "SELL" ? 2 : a == "SHORT SELL" ? 3 : 9; }
inline int trend_order(const std::string &t) { return t == "Bullish" ? 0 : (t == "Neutral" || t == "Sideways") ? 1 : t == "Bearish" ? 2 : 9; }

struct IndexCol { std::string key, label, kind; };
static const std::vector<IndexCol> INDEX_COLUMNS = {
    {"Close", "Close", "money"}, {"Buy_Target_1", "Buy 1", "money"}, {"Buy_Target_2", "Buy 2", "money"}, {"Sell_Target_1", "Sell 1", "money"},
    {"Sell_Target_2", "Sell 2", "money"}, {"Stop", "Stop", "money"}, {"Expected_End", "Trend end", "date"},
    {"Projected_Price_At_End", "Price at end", "money"}, {"Next_Earnings", "Earnings", "date"}, {"As_Of", "As of", "date"}};

// watchlist._text: '' for a blank cell
inline std::string text_of(const J &v) {
  if(missing(v)) return "";
  std::string s = py_str(v);
  if(s == "nan" || s == "NaT") return "";
  return s;
}
inline std::string date_cell(const J &v) {
  std::string t = text_of(v);
  // [:16] by code points: these are ASCII dates
  t = t.substr(0, 16);
  if(t.empty()) return "&ndash;";
  bool midnight = t.size() >= 5 && t.compare(t.size() - 5, 5, "00:00") == 0;
  return esc(midnight ? t.substr(0, 10) : t);
}
inline std::string sort_th(const std::string &label, const std::string &kind) {
  bool numk = kind == "money";
  return std::string("<th") + (numk ? " class=\"osa-num\"" : "") + " data-sort=\"" + (numk ? "num" : "text") +
         "\" aria-sort=\"none\"><button type=\"button\">" + esc(label) + "</button></th>";
}
inline std::string sort_value(const J &v) { auto x = num(v); return x ? py_repr(*x) : ""; }

inline std::string watchlist_section(const Frame &summary, const std::string &name, const std::vector<std::string> &tickers,
                                     const std::string &report_href, const std::string &ticker_base) {
  Frame rows = pick_sorted(summary, tickers);
  auto missing = missing_tickers(rows, tickers);
  std::map<std::string, int> actions;
  if(rows.has("Final_Action"))
    for(auto &r : rows.rows) { const J &a = jget(r, "Final_Action"); if(!tam::missing(a)) actions[py_str(a)]++; }
  std::string badges;
  for(const char *a : {"BUY", "HOLD", "SELL", "SHORT SELL"})
    if(actions.count(a)) badges += badge(std::to_string(actions[a]) + " " + a, action_class(a));
  std::string head;
  for(auto &c : INDEX_COLUMNS) head += sort_th(c.label, c.kind);
  std::vector<std::string> body;
  for(auto &r : rows.rows) {
    std::string tick = py_str(jget(r, "Ticker"));
    std::string report = text_of(jget(r, "Report"));
    if(report.empty()) report = tick + "/" + tick + ".html";
    std::string action = text_of(jget(r, "Final_Action")), trend = text_of(jget(r, "Trend"));
    std::string cells = "<td class=\"osa-tick\"><a href=\"" + esc(ticker_base + quote(report)) + "\">" + esc(tick) + "</a></td>";
    cells += "<td data-v=\"" + (action.empty() ? std::string("") : std::to_string(action_order(action))) + "\">" +
             (action.empty() ? std::string("&ndash;") : badge(action, action_class(action))) + "</td>";
    cells += "<td data-v=\"" + (trend.empty() ? std::string("") : std::to_string(trend_order(trend))) + "\">" +
             (trend.empty() ? std::string("&ndash;") : badge(trend, trend_class(trend))) + "</td>";
    for(auto &c : INDEX_COLUMNS) {
      const J &v = jget(r, c.key.c_str());
      if(c.kind == "money") cells += "<td class=\"osa-num\" data-v=\"" + sort_value(v) + "\">" + money(v) + "</td>";
      else { std::string d = date_cell(v); cells += "<td data-v=\"" + (d == "&ndash;" ? std::string("") : d) + "\">" + d + "</td>"; }
    }
    body.push_back("<tr>" + cells + "</tr>");
  }
  std::string note;
  if(!missing.empty())
    note = "<p class=\"osa-note\">No report yet for " + std::to_string(missing.size()) + " of " + std::to_string(tickers.size()) + " tickers: " +
           esc(join(missing, ", ")) + ".</p>";
  std::string table;
  if(!body.empty())
    table = "<table class=\"osa-wl-table\"><thead><tr>" + sort_th("Ticker", "text") + sort_th("Action", "text") + sort_th("Trend", "text") + head +
            "</tr></thead><tbody>" + join(body, "") + "</tbody></table>";
  return "<details class=\"osa-wl\"><summary><span class=\"osa-wl-name\">" + esc(name) + "</span><span class=\"osa-wl-count\">" +
         std::to_string(tickers.size()) + " tickers</span><span class=\"osa-wl-badges\">" + badges + "</span><a class=\"osa-wl-link\" href=\"" +
         esc(report_href) + "\">Full report</a></summary>\n<div class=\"osa-wl-body\">" + table + note + "</div></details>";
}

struct WatchList { std::string name; std::vector<std::string> tickers; fs::path report; };

inline std::string render_index(const Frame &summary, const std::string &profile, std::vector<WatchList> lists, const Paths &paths,
                                const fs::path &out_dir, const std::string &generated, const std::string &run_info) {
  std::string ticker_base = relpath(paths.all_stocks(), out_dir) + "/";
  std::stable_sort(lists.begin(), lists.end(), [](const WatchList &a, const WatchList &b) { return lower(a.name) < lower(b.name); });
  std::vector<std::string> sections;
  std::set<std::string> unique;
  for(auto &l : lists) {
    sections.push_back(watchlist_section(summary, l.name, l.tickers, relpath(l.report, out_dir), ticker_base));
    unique.insert(l.tickers.begin(), l.tickers.end());
  }
  std::string info = run_info.empty() ? "" : "<p class=\"osa-runinfo\">" + esc(run_info) + "</p>";
  std::string body = crumbs({{"All stocks", relpath(paths.summary() / SUMMARY_HTML, out_dir)}, {profile + " watch lists", ""}}) +
      "\n<div id=\"osa-wl-index\">\n<h1>" + esc(profile) + " watch lists</h1>\n<p class=\"osa-sub\">" + std::to_string(lists.size()) +
      " watch lists, " + std::to_string(unique.size()) + " tickers. Open a watch list for its buy and sell targets,\nmost bullish first;\n"
      "click a column heading to sort by it. Updated " + esc(generated) + ".</p>\n" + info +
      "<div class=\"osa-wl-tools\" hidden><button type=\"button\" data-osa-wl=\"open\">Expand all</button>\n"
      "<button type=\"button\" data-osa-wl=\"close\">Collapse all</button></div>\n" + join(sections, "\n") +
      "\n<p class=\"osa-note\">Buy targets are where to buy on a pull back or down trend, sell targets where to take profit on an\n"
      "up trend. Trend end is the projected end of the current trend and Price at end the projected price then.</p>\n</div>\n"
      "<script>" + INDEX_SCRIPT + "</script>";
  return fragment("index", body);
}

inline fs::path write_index(const Paths &paths, const fs::path &out_dir, const std::vector<WatchList> &lists, const Frame &summary,
                            const std::string &generated, const std::string &run_info) {
  std::string profile = out_dir.parent_path().filename().string();
  std::string frag = render_index(summary, profile, lists, paths, out_dir, generated, run_info);
  std::string css_href = relpath(paths.css() / CSS_FILE, out_dir);
  hold::atomic_write(out_dir / "index.inc.html", frag);
  fs::path page = out_dir / "index.html";
  hold::atomic_write(page, standalone_page(profile + " watch lists", frag, css_href, "OSA TAM watch lists of the " + profile + " profile"));
  return page;
}

// config.normalize_ticker
inline std::optional<std::string> normalize_ticker(std::string t) {
  size_t a = t.find_first_not_of(" \t\r\n"), b = t.find_last_not_of(" \t\r\n");
  if(a == std::string::npos) return std::nullopt;
  t = t.substr(a, b - a + 1);
  for(auto &c : t) c = (char)std::toupper((unsigned char)c);
  static const std::regex re("^[A-Z0-9][A-Z0-9.\\-=^]{0,19}$");
  if(!std::regex_match(t, re)) return std::nullopt;
  return t;
}

// watchlist.read_manifest: <report .html> TAB <name> TAB <tickers>
inline std::vector<WatchList> read_manifest(const fs::path &path) {
  std::string text;
  if(!hold::read_file(path.string(), text)) throw std::runtime_error("cannot read " + path.string());
  std::vector<WatchList> lists;
  std::istringstream in(text);
  std::string line;
  int number = 0;
  while(std::getline(in, line)) {
    number++;
    if(!line.empty() && line.back() == '\r') line.pop_back();
    if(line.find_first_not_of(" \t") == std::string::npos) continue;
    std::vector<std::string> parts;
    size_t s = 0, p;
    while((p = line.find('\t', s)) != std::string::npos) { parts.push_back(line.substr(s, p - s)); s = p + 1; }
    parts.push_back(line.substr(s));
    if(parts.size() != 3 || parts[0].size() < 5 || parts[0].compare(parts[0].size() - 5, 5, ".html") != 0)
      throw std::runtime_error(path.string() + ":" + std::to_string(number) + ": expected <report .html> TAB <name> TAB <tickers>");
    std::string words = parts[2];
    std::replace(words.begin(), words.end(), ',', ' ');
    std::istringstream ws(words);
    std::vector<std::string> tickers;
    std::string w;
    while(ws >> w) {
      auto t = normalize_ticker(w);
      if(!t) throw std::runtime_error("invalid ticker symbol: '" + w + "'");
      if(std::find(tickers.begin(), tickers.end(), *t) == tickers.end()) tickers.push_back(*t);
    }
    if(tickers.empty()) continue;
    std::string name = parts[1];
    size_t a = name.find_first_not_of(" \t"), b = name.find_last_not_of(" \t");
    name = a == std::string::npos ? "" : name.substr(a, b - a + 1);
    fs::path report = fs::weakly_canonical(fs::absolute(parts[0]));
    if(name.empty()) name = report.stem().string();
    lists.push_back({name, tickers, report});
  }
  return lists;
}

inline Frame read_summary(const Paths &paths) {
  std::string text;
  if(!hold::read_file((paths.summary() / SUMMARY_CSV).string(), text)) throw std::runtime_error("cannot read " + (paths.summary() / SUMMARY_CSV).string());
  return read_csv(text, {"Ticker"});
}

// watchlist.run_manifest: every watch list report and one index per reports folder. Returns the exit code (0, 2).
inline int run_manifest(const Paths &paths, const std::vector<WatchList> &lists, const std::string &run_info, const std::string &generated) {
  Frame summary = read_summary(paths);
  int failed = 0;
  std::vector<std::pair<fs::path, std::vector<WatchList>>> by_dir;
  for(auto &l : lists) {
    try {
      int found = write_watchlist_report(paths, l.name, l.tickers, l.report, generated, summary, true);
      std::cout << "report " << l.report.string() << "  (" << found << " of " << l.tickers.size() << " tickers)\n";
      fs::path dir = l.report.parent_path();
      auto it = std::find_if(by_dir.begin(), by_dir.end(), [&](auto &x) { return x.first == dir; });
      if(it == by_dir.end()) by_dir.push_back({dir, {l}}); else it->second.push_back(l);
    } catch(const std::exception &e) {
      failed++;
      std::cerr << "error: report " << l.report.string() << " failed: " << e.what() << "\n";
    }
  }
  for(auto &d : by_dir) {
    try {
      fs::path page = write_index(paths, d.first, d.second, summary, generated, run_info);
      std::cout << "index  " << page.string() << "  (" << d.second.size() << " watch list" << (d.second.size() == 1 ? "" : "s") << ")\n";
    } catch(const std::exception &e) {
      failed++;
      std::cerr << "error: index of " << d.first.string() << " failed: " << e.what() << "\n";
    }
  }
  std::cout.flush();
  return failed ? 2 : 0;
}

}  // namespace tam

#endif
