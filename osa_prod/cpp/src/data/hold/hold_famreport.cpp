// SPDX-License-Identifier: GPL-3.0-or-later
#include "hold_famreport.h"

#include <algorithm>
#include <cmath>
#include <optional>
#include <regex>
#include <set>
#include <map>

#include "hold_famtext.h"
#include "hold_pages.h"

namespace osa::hdata::famr {

namespace fs = std::filesystem;

namespace {

bool missing(const J &v) { return v.is_null() || (v.is_number_float() && std::isnan(v.get<double>())); }
bool isnum(const J &v) { return v.is_number() && !v.is_boolean(); }
bool is_int_v(const J &v) { return v.is_number_integer() || v.is_number_unsigned(); }
double np_round(double x, int d) {   // numpy around / DataFrame.round
  if(!std::isfinite(x)) return x;
  double f = std::pow(10.0, d);
  return std::nearbyint(x * f) / f;
}
std::string ticker_dir_name(const std::string &symbol) {
  std::string o;
  for(char c : symbol) {
    if(c == '^') o += "IDX_";
    else o += c;
  }
  return o;
}
std::string lower(std::string s) {
  for(auto &c : s) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
  return s;
}

std::string stylesheet_text() {
  std::string s;
  for(const char *const *p = STYLESHEET_PARTS; *p; p++) s += *p;
  return s;
}
const J &badge_class() {
  static const J j = J::parse(BADGE_CLASS_JSON);
  return j;
}
const J &rating_text() {
  static const J j = J::parse(RATING_TEXT_JSON);
  return j;
}

std::string escv(const J &v) { return v.is_null() ? "" : esc(py_str(v)); }
std::string money(const J &v) {
  auto x = num(v);
  return x ? commas(fixed(*x, 2)) : "&ndash;";
}
std::string whole(const J &v) {
  auto x = num(v);
  return x ? commas(fixed(*x, 0)) : "&ndash;";
}
std::string big(const J &v) {
  auto x = num(v);
  if(!x) return "&ndash;";
  static const std::pair<double, const char *> L[] = {{1e12, "T"}, {1e9, "B"}, {1e6, "M"}, {1e3, "K"}};
  for(const auto &l : L)
    if(std::fabs(*x) >= l.first) return commas(fixed(*x / l.first, 2)) + l.second;
  return commas(fixed(*x, 0));
}
std::string pct(const J &v, int digits = 1, bool sign = false) {
  auto x = num(v);
  if(!x) return "&ndash;";
  std::string text = pctf(*x, digits, sign);
  if(sign && *x) return std::string("<span class=\"") + (*x > 0 ? "osa-up" : "osa-down") + "\">" + text + "</span>";
  return text;
}
// badge(text, cls=None -> BADGE_CLASS[str(text)], big)
std::string badge(const J &text, const std::optional<std::string> &cls = std::nullopt, bool big_badge = false) {
  if(text.is_null() || (text.is_string() && text.get<std::string>().empty()) || (text.is_number_float() && std::isnan(text.get<double>()))) return "";
  std::string c;
  if(cls) c = *cls;
  else {
    const J &m = badge_class();
    auto it = m.find(py_str(text));
    c = it == m.end() ? "" : it->get<std::string>();
  }
  std::string classes = "osa-badge";
  if(!c.empty()) classes += " " + c;
  if(big_badge) classes += " osa-big";
  return "<span class=\"" + classes + "\">" + escv(text) + "</span>";
}
std::string crumbs(const std::vector<std::pair<std::string, std::string>> &items) {
  std::string out = std::string("<nav class=\"osa-crumbs\" aria-label=\"Breadcrumb\"><a href=\"") + SITE_URL + "\">" + SITE_NAME + "</a>";
  for(const auto &i : items) {
    out += "<span aria-hidden=\"true\">/</span>";
    out += i.second.empty() ? "<span>" + esc(i.first) + "</span>" : "<a href=\"" + esc(i.second) + "\">" + esc(i.first) + "</a>";
  }
  return out + "</nav>";
}
std::string fragment(const std::string &kind, const std::string &body) {
  return std::string("<!-- ") + PRODUCT + " report (" + kind + "), " + VENDOR + ". Include file: style with " + CSS_FILE + "; see " + SITE_URL +
         " -->\n<div class=\"osa osa-" + kind + "\">\n" + body + "\n<p class=\"osa-footer\"><a href=\"" + SITE_URL + "\">" + PRODUCT + "</a> (" +
         PRODUCT_LONG + ") by " + VENDOR + ". " + esc(DISCLAIMER) + "</p>\n</div>\n";
}
std::string standalone_page(const std::string &title, const std::string &frag, const std::string &css_href, const std::string &description) {
  return std::string("<!doctype html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n"
                     "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n<meta name=\"description\" content=\"") +
         esc(description) + "\">\n<meta name=\"robots\" content=\"noindex\">\n<meta name=\"author\" content=\"" + VENDOR +
         "\">\n"
         "<meta name=\"generator\" content=\"" +
         PRODUCT + "\">\n<link rel=\"icon\" href=\"" + ICON + "\">\n<link rel=\"stylesheet\" href=\"" + esc(css_href) + "\">\n<title>" + esc(title) + " | " +
         PRODUCT + "</title>\n</head>\n<body class=\"osa-standalone\" data-osa-theme=\"auto\">\n" + frag + "</body>\n</html>\n";
}

// htmlkit.sortable_table (FAM's: a cell's sort value is '' unless num() reads it)
bool numeric_type(const std::string &t) {
  return t == "score" || t == "money" || t == "pct" || t == "spct" || t == "int" || t == "dec1" || t == "dec2" || t == "big";
}
std::string cell(const std::string &kind, const std::string &key, const J &row) {
  const J &value = jget(row, key.c_str());
  auto v = num(value);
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
    return "<td class=\"osa-scorecell\"" + attr +
           "><div class=\"osa-meter\"><div class=\"osa-meter-track\"><div class=\"osa-meter-fill\" style=\"width:" + fixed(w, 0) +
           "%\"></div></div><span>" + text + "</span></div></td>";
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
  std::string text = missing(value) ? "" : py_str(value);
  if(kind == "date") text = text.substr(0, 16);
  if(kind == "wrap") return "<td class=\"osa-wrap\"" + attr + "><div>" + esc(text) + "</div></td>";
  return "<td" + attr + ">" + esc(text) + "</td>";
}
std::string sortable_table(const std::string &id, const J &columns, const std::vector<J> &rows, const std::string &sort_key, bool descending = true,
                           bool search = true, const std::string &empty = "No tickers.",
                           const std::pair<std::string, std::string> &detail = {"", ""}) {
  std::string order = descending ? "descending" : "ascending", head, body;
  for(const auto &c : columns) {
    std::string k = c[0], label = c[1], t = c[2];
    head += "<th data-k=\"" + esc(k) + "\"" + (numeric_type(t) ? " class=\"osa-num\"" : "") + " aria-sort=\"" + (k == sort_key ? order : "none") +
            "\"><button type=\"button\">" + esc(label) + "</button></th>";
  }
  for(const auto &r : rows) {
    body += "<tr>";
    for(const auto &c : columns) body += cell(c[2], c[0], r);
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
    tools = "<div class=\"osa-toolbar\"><input type=\"search\" data-osa-filter=\"" + esc(id) +
            "\" placeholder=\"Search...\" aria-label=\"Search the table\">"
            "<span class=\"osa-muted\" data-osa-count=\"" +
            esc(id) + "\">" + std::to_string(rows.size()) + " tickers</span></div>";
  return tools + "<div class=\"osa-table-wrap\"><table class=\"osa-sum osa-sortable\" id=\"" + esc(id) + "\"><thead><tr>" + head + "</tr></thead><tbody>" +
         body + "</tbody></table></div>";
}

// report.py
bool rtruthy(const J &r, const char *k) {
  if(!r.contains(k)) return false;
  const J &v = r[k];
  if(v.is_null()) return false;
  if(v.is_boolean()) return v.get<bool>();
  if(v.is_number()) {
    double x = v.get<double>();
    return x != 0 || std::isnan(x);
  }
  if(v.is_string()) return !v.get_ref<const std::string &>().empty();
  return true;
}
std::string getstr(const J &r, const char *k, const std::string &d = "") {
  if(!r.contains(k)) return d;
  return r[k].is_null() ? "None" : py_str(r[k]);
}
// osa: A219's OSA calc column (the value OSA computed; the open site shows it, never the Value column) after Value
// pub (A224): the web host's copy: no Value column (the company data as received), only OSA's own values (with osa)
std::string checks_table(const J &checks, const std::string &category, bool osa = false, bool pub = false) {
  std::string body;
  for(const auto &c : checks) {
    if(py_str(jget(c, "Category")) != category) continue;
    std::string value = escv(jget(c, "Value")), calc = escv(jget(c, "OSA_Calc"));
    const J &pts = jget(c, "Points");
    body += "<tr><td>" + escv(jget(c, "Check")) + "</td>" + (pub ? std::string() : "<td class='osa-num'>" + (value.empty() ? std::string("&ndash;") : value) + "</td>") +
            (osa ? "<td class='osa-num'>" + (calc.empty() ? std::string("&ndash;") : calc) + "</td>" : std::string()) + "<td class='osa-num'>" +
            (pts.is_null() ? std::string("&ndash;") : py_str(pts)) + "/" + py_str(jget(c, "Max")) + "</td><td class='" +
            (pts.is_null() ? "osa-muted" : "") + "'>" + escv(jget(c, "Verdict")) + "</td></tr>";
  }
  return std::string("<table><thead><tr><th>Check</th>") + (pub ? "" : "<th class='osa-num'>Value</th>") + (osa ? "<th class='osa-num'>OSA calc</th>" : "") +
         "<th class='osa-num'>Points</th><th>Verdict</th></tr></thead><tbody>" + body + "</tbody></table>";
}
std::string signals_table(const J &signals, bool pub = false) {
  std::string body;
  for(const auto &s : signals) {
    const J &hit = jget(s, "Hit");
    std::string verdict;
    bool truth = hit.is_boolean() ? hit.get<bool>() : (hit.is_number() ? hit.get<double>() != 0 : !hit.is_null());
    if(hit.is_null()) verdict = "<td class='osa-muted'>no data</td>";
    else if(!truth && jget(s, "Watch").is_boolean() && jget(s, "Watch").get<bool>()) verdict = "<td>" + badge(J("Watch"), std::string("osa-warn")) + "</td>";
    else if(!truth) verdict = "<td>no</td>";
    else verdict = "<td>" + badge(J("Yes"), std::string(py_str(jget(s, "Group")) == "Warning sign" ? "osa-warn" : "osa-sell")) + "</td>";
    std::string value = escv(jget(s, "Value"));
    body += "<tr><td>" + escv(jget(s, "Group")) + "</td><td>" + escv(jget(s, "Signal")) + "</td>" +
            (pub ? std::string() : "<td>" + (value.empty() ? std::string("&ndash;") : value) + "</td>") + verdict + "</tr>";
  }
  return std::string("<table><thead><tr><th>Group</th><th>Signal</th>") + (pub ? "" : "<th>Value</th>") + "<th>Found</th></tr></thead><tbody>" + body +
         "</tbody></table>";
}
std::string value_table(const std::vector<std::pair<std::string, std::string>> &rows) {
  std::string o = "<dl class=\"osa-kv\">";
  for(const auto &r : rows) o += "<dt>" + esc(r.first) + "</dt><dd>" + r.second + "</dd>";
  return o + "</dl>";
}
std::string ticker_title(const J &r) { return py_str(r["Ticker"]) + " fundamental analysis - " + getstr(r, "FAM_Rating"); }
std::string ticker_description(const J &r) {
  return py_str(r["Ticker"]) + ": FAM score " + getstr(r, "FAM_Score", "None") + ", profitability, valuation, financial health and growth";
}

// A219: the EPS context flag, its notes and the low confidence mark as badges (entries with EPS_Flag only)
std::string eps_badges(const J &r) {
  if(!r.contains("EPS_Flag")) return "";
  std::string out, flag = rtruthy(r, "EPS_Flag") ? py_str(r["EPS_Flag"]) : "";
  if(!flag.empty()) out += "\n" + badge(J("EPS: " + flag), std::string("osa-warn"));
  std::string notes = rtruthy(r, "EPS_Flag_Notes") ? py_str(r["EPS_Flag_Notes"]) : "";
  for(size_t a = 0; !notes.empty() && a < notes.size();) {
    size_t e = notes.find("; ", a);
    out += "\n" + badge(J(notes.substr(a, e == std::string::npos ? std::string::npos : e - a)), std::string(""));
    if(e == std::string::npos) break;
    a = e + 2;
  }
  if(rtruthy(r, "FAM_Confidence") && py_str(r["FAM_Confidence"]) == "low") out += "\n" + badge(J("low confidence (under 70% of the checks)"), std::string("osa-warn"));
  return out;
}
// A219: OSA's own key numbers (fam_calc.h: from SEC filings' raw items and OSA's daily bars), the card the open site
// shows in place of Key numbers
std::string osa_key_numbers(const J &r) {
  auto g = [&](const char *k) -> const J & { return jget(r, k); };
  auto ratio = [&](const char *k) {
    auto x = num(g(k));
    return x ? fixed(*x, 2) : std::string("&ndash;");
  };
  std::string pos = "&ndash;";
  if(auto x = num(g("OSA_52W_Position"))) pos = fixed(*x * 100, 0) + "% of the range";
  std::string body = value_table({{"EPS (ttm)", money(g("OSA_EPS_TTM"))},
                                  {"P/E / PEG", ratio("OSA_PE") + " / " + ratio("OSA_PEG")},
                                  {"Price / book / price / sales", ratio("OSA_PB") + " / " + ratio("OSA_PS")},
                                  {"Return on equity / assets", pct(g("OSA_ROE")) + " / " + pct(g("OSA_ROA"))},
                                  {"Gross / operating / net margin", pct(g("OSA_Gross_Margin")) + " / " + pct(g("OSA_Operating_Margin")) + " / " + pct(g("OSA_Net_Margin"))},
                                  {"Revenue (ttm) / growth", big(g("OSA_Revenue_TTM")) + " / " + pct(g("OSA_Revenue_Growth"), 1, true)},
                                  {"Operating / free cash flow (ttm)", big(g("OSA_Operating_Cash_Flow_TTM")) + " / " + big(g("OSA_Free_Cash_Flow_TTM"))},
                                  {"FCF margin / FCF yield", pct(g("OSA_FCF_Margin")) + " / " + pct(g("OSA_FCF_Yield"))},
                                  {"EBITDA (ttm) / EV / EBITDA", big(g("OSA_EBITDA_TTM")) + " / " + ratio("OSA_EV_EBITDA")},
                                  {"Cash / debt", big(g("OSA_Cash")) + " / " + big(g("OSA_Debt"))},
                                  {"Debt / equity / current ratio", ratio("OSA_Debt_To_Equity") + " / " + ratio("OSA_Current_Ratio")},
                                  {"Market cap / enterprise value", big(g("OSA_Market_Cap")) + " / " + big(g("OSA_Enterprise_Value"))},
                                  {"Cash runway", num(g("OSA_Runway_Months")) ? fixed(*num(g("OSA_Runway_Months")), 0) + " months" : std::string("&ndash;")},
                                  {"52 week position", pos}});
  return "<section class=\"osa-card\"><h2>OSA-calculated key numbers</h2>" + body +
         "<p class=\"osa-note\">OSA-calculated from the company's SEC filings (raw statement items) and OSA's own daily prices. "
         "Analyst targets and recommendations are not shown.</p></section>";
}
const char *const A219_NOTE =
    "<p class=\"osa-note\">FAM score (0-100), OSA-calculated: profitability 25 (EPS with its context flag, the EPS trend, return on "
    "equity, net margin), valuation 25 (P/E, PEG, price / book, EV / EBITDA), financial health 25 (debt / equity, current ratio, "
    "free cash flow with the cash runway), growth 15 (revenue growth, earnings growth: never a percentage from a loss) and the "
    "analyst view 10 (scored, not shown). With a loss, P/E and PEG are n/a and cost nothing; with negative equity so are return on "
    "equity, price / book and debt / equity. Checks without data are left out and the score is scaled to the rest; under 70% of "
    "the checks the score is marked low confidence. 70+ strong, 50+ fair, 30+ weak, below 30 poor.</p>";

// storage.atomic_write_csv for the fam/ tree: the public frame (fam/ files have no internal twin)
void write_csv(const Writer &write, const fs::path &out_root, const Frame &f, const fs::path &path) {
  bool pub = true;
  for(const auto &x : path.lexically_relative(out_root))
    if(x == "archive" || x == "proc" || x == "var") pub = false;
  write(path, to_csv(pub ? public_frame(f) : f));
}
// the files of the newest `keep` run stamps stay; older runs' files move to <dir>/archive
void prune_runs(const fs::path &dir, int keep) {
  std::error_code ec;
  if(keep <= 0 || !fs::is_directory(dir, ec)) return;
  static const std::regex re("_(\\d{8}_\\d{6})\\.(csv|png|html)$");
  std::map<std::string, std::vector<fs::path>> by;
  for(const auto &e : fs::directory_iterator(dir, ec)) {
    std::smatch m;
    std::string n = e.path().filename().string();
    if(std::regex_search(n, m, re) && e.is_regular_file(ec)) by[m[1]].push_back(e.path());
  }
  if(static_cast<int>(by.size()) <= keep) return;
  fs::path store = dir / "archive";
  fs::create_directories(store, ec);
  int i = 0, old = static_cast<int>(by.size()) - keep;
  for(const auto &kv : by) {
    if(i++ >= old) break;
    for(const auto &p : kv.second) fs::rename(p, store / p.filename(), ec);
  }
}

J write_company(const J &row, const J &checks, const J &signals, const fs::path &out_root, int keep_runs, const std::string &stamp, const Writer &write) {
  std::string symbol = py_str(row["Ticker"]), name = ticker_dir_name(symbol);
  fs::path folder = out_root / "fam" / name;
  write_csv(write, out_root, round_numbers(frame_of({row}), 6), folder / (name + "_fundamentals_" + stamp + ".csv"));
  std::vector<J> cv(checks.begin(), checks.end()), sv(signals.begin(), signals.end());
  write_csv(write, out_root, frame_of(cv), folder / (name + "_checks_" + stamp + ".csv"));
  write_csv(write, out_root, frame_of(sv), folder / (name + "_toxic_" + stamp + ".csv"));
  std::string frag = render_ticker_page(row, checks, signals);
  std::string page = standalone_page(ticker_title(row), frag, std::string("../css/") + CSS_FILE, ticker_description(row));
  write(folder / (name + ".inc.html"), frag);
  // A219: the page with OSA's own values (the OSA calc column and key numbers), <T>.osa.inc.html: the open site's
  // ticker page reads it when there; its own upload set (fam_osa) is held until the owner approves it
  bool osa = false;
  for(const auto &c : checks)
    if(c.is_object() && c.contains("OSA_Calc")) osa = true;
  if(osa) write(folder / (name + ".osa.inc.html"), render_ticker_page(row, checks, signals, true));
  // A224: the web host's copies (automate/osa_upload.sh sends <T>_public.inc.html as <T>.inc.html, set fam, and
  // <T>_osa_public.inc.html as <T>.osa.inc.html, set fam_osa): no company number as received (no Value column, no
  // Key numbers card); the full pages above stay on this machine
  write(folder / (name + "_public.inc.html"), render_ticker_page(row, checks, signals, false, true));
  if(osa) write(folder / (name + "_osa_public.inc.html"), render_ticker_page(row, checks, signals, true, true));
  write(folder / (name + ".html"), page);
  write(folder / (name + "_report_" + stamp + ".html"), page);
  prune_runs(folder, keep_runs);
  return row;
}

void write_summary(const fs::path &out_root, const std::vector<J> &rows, const std::string &stamp, const std::string &generated, int keep_runs,
                   const Writer &write) {
  fs::path dir = out_root / "fam" / "summary_reports";
  write_csv(write, out_root, round_numbers(frame_of(rows), 6), dir / ("fam_summary_" + stamp + ".csv"));
  Frame merged = merge_summary(rows);
  write_csv(write, out_root, round_numbers(merged, 6), dir / "fam_summary.csv");
  std::string frag = render_summary_page(merged, generated);   // the page reads the frame's values: rounding is for the CSV only
  write(dir / "fam_summary.inc.html", frag);
  write(dir / "fam_summary.html", standalone_page(SUMMARY_TITLE, frag, std::string("../css/") + CSS_FILE, SUMMARY_DESCRIPTION));
  // A224: the web host's copies (sent as fam_summary.csv / .inc.html): OSA's scores and OSA-calculated values only
  write_csv(write, out_root, summary_public_frame(round_numbers(merged, 6)), dir / "fam_summary_public.csv");
  write(dir / "fam_summary_public.inc.html", render_summary_page(merged, generated, true));
  prune_runs(dir, keep_runs);
}

}  // namespace

int Frame::index(const std::string &c) const {
  auto it = std::find(cols.begin(), cols.end(), c);
  return it == cols.end() ? -1 : static_cast<int>(it - cols.begin());
}

// pd.DataFrame(records): columns in order of first appearance, pandas' type per column
Frame frame_of(const std::vector<J> &records) {
  Frame f;
  std::set<std::string> seen;
  for(const auto &r : records)
    for(auto it = r.begin(); it != r.end(); ++it)
      if(seen.insert(it.key()).second) f.cols.push_back(it.key());
  for(const auto &c : f.cols) {
    bool any = false, all_int = true, all_num = true, all_bool = true, any_missing = false;
    for(const auto &r : records) {
      const J &v = jget(r, c.c_str());
      if(!r.contains(c) || missing(v)) {
        any_missing = true;
        if(isnum(v)) {
          all_int = false;
          any = true;
        }
        continue;
      }
      any = true;
      if(!is_int_v(v)) all_int = false;
      if(!isnum(v)) all_num = false;
      if(!v.is_boolean()) all_bool = false;
    }
    Kind k;
    if(!any) k = Kind::OBJ;
    else if(all_num && all_int && !any_missing) k = Kind::INT;
    else if(all_num) k = Kind::FLT;
    else if(all_bool && !any_missing) k = Kind::BOOL;
    else k = Kind::OBJ;
    bool only_nan = true;   // a column of NaN floats only: float64
    for(const auto &r : records) {
      const J &v = jget(r, c.c_str());
      if(!(v.is_number_float() && std::isnan(v.get<double>()))) only_nan = false;
    }
    if(only_nan && !records.empty()) k = Kind::FLT;
    f.kind.push_back(k);
  }
  for(const auto &r : records) {
    J o = J::object();
    for(size_t i = 0; i < f.cols.size(); i++) {
      const J &v = jget(r, f.cols[i].c_str());
      if(f.kind[i] == Kind::FLT) o[f.cols[i]] = missing(v) ? J(NAN) : J(v.get<double>());
      else o[f.cols[i]] = r.contains(f.cols[i]) ? v : J(NAN);
    }
    f.rows.push_back(o);
  }
  return f;
}

Frame round_numbers(Frame f, int d) {
  for(size_t i = 0; i < f.cols.size(); i++)
    if(f.kind[i] == Kind::FLT)
      for(auto &r : f.rows) {
        J &v = r[f.cols[i]];
        if(v.is_number_float()) v = np_round(v.get<double>(), d);
      }
  return f;
}

std::string to_csv(const Frame &f) {
  if(f.cols.empty()) return "\n";
  bool only = f.cols.size() == 1;
  auto text = [](const J &v, Kind k) -> std::string {
    if(missing(v)) return "";
    if(k == Kind::FLT) return v.is_number() ? py_repr(v.get<double>()) : py_str(v);
    if(k == Kind::BOOL) return v.get<bool>() ? "True" : "False";
    return py_str(v);
  };
  std::string out;
  for(size_t i = 0; i < f.cols.size(); i++) out += (i ? "," : "") + csv_field(f.cols[i], only);
  out += "\n";
  for(const auto &r : f.rows) {
    for(size_t i = 0; i < f.cols.size(); i++) out += (i ? "," : "") + csv_field(text(jget(r, f.cols[i].c_str()), f.kind[i]), only);
    out += "\n";
  }
  return out;
}

// storage.public_cell / public_frame: no banned column, no news row, no banned "; " part of a text cell
Frame public_frame(const Frame &in) {
  auto cellv = [](const std::string &v) {
    if(!public_banned(v)) return v;
    std::string out;
    size_t s = 0;
    bool first = true;
    while(true) {
      size_t p = v.find("; ", s);
      std::string part = v.substr(s, p == std::string::npos ? std::string::npos : p - s);
      if(!public_banned(part)) {
        out += (first ? "" : "; ") + part;
        first = false;
      }
      if(p == std::string::npos) break;
      s = p + 2;
    }
    return out;
  };
  Frame f;
  for(size_t i = 0; i < in.cols.size(); i++)
    if(!public_banned(in.cols[i])) {
      f.cols.push_back(in.cols[i]);
      f.kind.push_back(in.kind[i]);
    }
  bool has_type = f.index("Type") >= 0;
  for(const auto &r : in.rows) {
    if(has_type) {
      const J &t = jget(r, "Type");
      if(lower(missing(t) ? "nan" : py_str(t)).rfind("news", 0) == 0) continue;
    }
    J o = J::object();
    for(size_t i = 0; i < f.cols.size(); i++) {
      J v = jget(r, f.cols[i].c_str());
      if(f.kind[i] == Kind::OBJ && v.is_string()) v = cellv(v.get<std::string>());
      o[f.cols[i]] = v;
    }
    f.rows.push_back(o);
  }
  return f;
}

std::string render_ticker_page(const J &r, const J &checks, const J &signals, bool osa, bool pub) {
  bool a219 = false;   // scored on OSA's own ratios (CHANGELOG A219): its checks have the EPS trend row (A411)
  for(const auto &c : checks) a219 = a219 || (c.is_object() && py_str(jget(c, "Check")) == "EPS trend");
  std::string symbol = py_str(r["Ticker"]);
  auto score = num(jget(r, "FAM_Score"));
  std::string rating = getstr(r, "FAM_Rating");
  std::vector<std::string> wh;
  for(const char *k : {"Exchange", "Sector", "Industry"})
    if(rtruthy(r, k)) wh.push_back(escv(r[k]));
  std::string where;
  for(size_t i = 0; i < wh.size(); i++) where += (i ? " &middot; " : "") + wh[i];
  std::vector<std::string> pl;
  for(const char *k : {"City", "State", "Country"})
    if(rtruthy(r, k)) pl.push_back(py_str(r[k]));
  std::string place;
  for(size_t i = 0; i < pl.size(); i++) place += (i ? ", " : "") + pl[i];
  std::string website = rtruthy(r, "Website") ? py_str(r["Website"]) : "";
  std::string site = (website.rfind("http://", 0) == 0 || website.rfind("https://", 0) == 0)
                         ? " &middot; <a href=\"" + esc(website) + "\" rel=\"noopener nofollow\">" + esc(website) + "</a>"
                         : "";
  const J &rt = rating_text();
  std::string rtext = rt.contains(rating) ? rt[rating].get<std::string>() : rating;
  auto cov = num(jget(r, "Coverage"));
  std::string status_badge = (rtruthy(r, "Toxic_Status") && rating != "Toxic") ? badge(r["Toxic_Status"], std::nullopt, true) : "";
  std::string hero = "<section class=\"osa-hero\">\n<div>\n<h1>" + esc(symbol) + " <small class=\"osa-muted\">" +
                     (r.contains("Company") ? escv(r["Company"]) : "") + "</small></h1>\n<div class=\"osa-price\">" + money(jget(r, "Price")) +
                     "<small>" + where + "</small></div>\n<div class=\"osa-badges\">" +
                     badge(J(rtext), rating == "Toxic" ? std::optional<std::string>("osa-sell") : std::nullopt, true) + "\n" + status_badge + "\n" +
                     badge(J("Data for " + pct(jget(r, "Coverage"), 0) + " of the checks"), std::string((cov ? *cov : 0) >= .5 ? "" : "osa-warn")) +
                     eps_badges(r) + "</div>\n"
                     "<p class=\"osa-why\">" +
                     esc(place) + site + "</p>\n</div>\n<div class=\"osa-hero-side\">\n<div class=\"osa-ring\" style=\"--p:" + fixed(score ? *score : 0, 0) +
                     "\" title=\"FAM score: 0 = weakest, 100 = strongest fundamentals\">\n<div><b>" + (score ? fixed(*score, 0) : std::string("&ndash;")) +
                     "</b><span>FAM<br>score</span></div></div>\n<span class=\"osa-muted\">Generated " +
                     (r.contains("Generated") ? escv(r["Generated"]) : "") + "</span>\n</div></section>";
  std::string cards;
  for(const auto &cj : J::parse(CATEGORIES_JSON)) {
    std::string category = cj.get<std::string>(), key = "Score_" + category;
    std::replace(key.begin(), key.end(), ' ', '_');
    auto part = num(jget(r, key.c_str()));
    std::string part_text = part ? fixed(*part, 0) + "/100" : "&ndash;";
    cards += "<section class='osa-card'><h2>" + esc(category) + " <span class='osa-muted'>" + part_text + "</span></h2>" + checks_table(checks, category, osa, pub) +
             "</section>";
  }
  auto g = [&](const char *k) -> const J & { return jget(r, k); };
  std::string rec = rtruthy(r, "Recommendation") ? py_str(r["Recommendation"]) : "-";
  std::string key = value_table({{"Trailing / forward EPS", money(g("Trailing_EPS")) + " / " + money(g("Forward_EPS"))},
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
  std::string status = rtruthy(r, "Toxic_Status") ? py_str(r["Toxic_Status"]) : "";
  std::string toxic_card;
  if(signals.is_array() && !signals.empty()) {
    std::string found = !status.empty() ? "<p><b>" + esc(status) + ":</b> " + (r.contains("Toxic_Reasons") ? escv(r["Toxic_Reasons"]) : "") + "</p>"
                                        : "<p>No toxic asset signals found.</p>";
    toxic_card = "<section class='osa-card osa-wide'><h2>Toxic asset checks " +
                 (!status.empty() ? badge(J(status)) : badge(J("Clear"), std::string("osa-buy"))) + "</h2>" + found + signals_table(signals, pub) +
                 "<p class='osa-note'>" + esc(TOXIC_NOTE) + "</p></section>";
  }
  std::string body = crumbs({{"Fundamentals", SUMMARY_LINK}, {symbol, ""}}) + "\n" + hero + "\n<div class=\"osa-grid\">\n" +
                     (!status.empty() ? toxic_card : "") + "\n" + cards + "\n" + (pub ? std::string() : "<section class=\"osa-card\"><h2>Key numbers</h2>" + key + "</section>\n") +
                     (osa ? osa_key_numbers(r) + "\n" : std::string()) +
                     (status.empty() ? toxic_card : "") +
                     "\n</div>\n" + (a219 ? std::string(A219_NOTE) :
                     "<p class=\"osa-note\">FAM score (0-100): profitability 25 (EPS, EPS growth, ROE, net margin), valuation 25 (forward P/E, PEG,\n"
                     "price / book, EV / EBITDA), financial health 25 (debt / equity, current ratio, free cash flow), growth 15 (revenue and\n"
                     "earnings growth) and analyst view 10 (upside to the mean target, recommendation). Checks without data are left out and\n"
                     "the score is scaled to the rest. 70+ strong, 50+ fair, 30+ weak, below 30 poor.</p>");
  return fragment("ticker", body);
}

namespace {
// the summary's columns; A219 entries add the EPS flag after the rating (the screen column)
J summary_columns(const std::vector<J> &rows) {
  J cols = J::parse(SUMMARY_COLUMNS_JSON);
  bool flag = false;
  for(const auto &r : rows)
    if(r.contains("EPS_Flag") && r["EPS_Flag"].is_string()) flag = true;
  if(!flag) return cols;
  J out = J::array();
  for(const auto &c : cols) {
    out.push_back(c);
    if(c[0] == "FAM_Rating") out.push_back(J::array({"EPS_Flag", "EPS flag", "text"}));
  }
  return out;
}
// A224: the public copy's columns: a vendor column (the company data as received) becomes OSA's own calculation when
// the rows carry it (A219, fam_calc.h), else it goes; the analyst target upside always goes
J public_columns(const J &cols, const std::vector<J> &rows, bool *osa_used) {
  static const std::map<std::string, std::string> twin = {
      {"Trailing_EPS", "OSA_EPS_TTM"},        {"Forward_PE", "OSA_PE"}, {"PEG", "OSA_PEG"},       {"Debt_To_Equity", "OSA_Debt_To_Equity"},
      {"ROE", "OSA_ROE"},                     {"Profit_Margin", "OSA_Net_Margin"},                {"Revenue_Growth", "OSA_Revenue_Growth"},
      {"Market_Cap", "OSA_Market_Cap"},       {"Target_Upside", ""}};
  J out = J::array();
  for(const auto &c : cols) {
    std::string k = c[0];
    auto it = twin.find(k);
    if(it == twin.end()) {
      if(public_summary_column(k)) out.push_back(c);
      continue;
    }
    bool has = false;
    for(const auto &r : rows)
      if(!it->second.empty() && r.contains(it->second)) has = true;
    if(!has) continue;
    std::string label = c[1];
    if(k == "Forward_PE") label = "P/E";
    out.push_back(J::array({it->second, label, c[2]}));
    if(osa_used) *osa_used = true;
  }
  return out;
}
}  // namespace

bool public_summary_column(const std::string &c) {
  static const std::set<std::string> keep = {"Rank", "Ticker", "Report", "FAM_Score", "FAM_Rating", "FAM_Confidence", "FAM_Points", "FAM_Points_Available",
                                             "Coverage", "Toxic_Status", "Toxic_Reasons", "Price", "Generated", "Reverse_Splits_3Y", "Last_Reverse_Split",
                                             "Upcoming_Reverse_Split", "Cash_Runway_Months", "Altman_Z", "EPS_Flag", "EPS_Flag_Notes", "Company",
                                             "Exchange", "Sector", "Industry", "Quote_Type", "Currency"};
  if(keep.count(c)) return true;
  if(c.rfind("Score_", 0) == 0) return true;
  return c.rfind("OSA_", 0) == 0 && c != "OSA_Calc" && c.find("Hidden") == std::string::npos;
}

Frame summary_public_frame(const Frame &in) {
  Frame f;
  for(size_t i = 0; i < in.cols.size(); i++)
    if(public_summary_column(in.cols[i])) {
      f.cols.push_back(in.cols[i]);
      f.kind.push_back(in.kind[i]);
    }
  for(const auto &r : in.rows) {
    J o = J::object();
    for(const auto &c : f.cols) o[c] = jget(r, c.c_str());
    f.rows.push_back(o);
  }
  return f;
}

std::string render_summary_page(const Frame &summary, const std::string &generated, bool pub) {
  std::vector<J> rows;
  std::map<std::string, int> counts;
  for(const auto &r : summary.rows) {
    J rec = r;
    const J &rep = jget(r, "Report");
    bool has = !(rep.is_null() || (rep.is_string() && rep.get<std::string>().empty()));
    rec["href"] = has ? "../" + py_str(rep) : "";
    rows.push_back(rec);
    const J &fr = jget(r, "FAM_Rating");
    if(!missing(fr)) counts[py_str(fr)]++;
  }
  std::string stats;
  for(const char *k : {"Strong", "Fair", "Weak", "Poor"}) stats += badge(J(std::to_string(counts[k]) + " " + lower(k)));
  stats += badge(J(std::to_string(counts["Toxic"]) + " toxic"), counts["Toxic"] ? std::optional<std::string>("osa-sell") : std::nullopt);
  std::vector<J> toxic_rows;
  for(const auto &r : rows)
    if(py_str(jget(r, "FAM_Rating")) == "Toxic") toxic_rows.push_back(r);
  std::string toxic_html;
  if(!toxic_rows.empty())
    toxic_html = "<section class=\"osa-card osa-wide\" style=\"margin:16px 0\">\n<h2>Toxic assets " +
                 badge(J(std::to_string(toxic_rows.size())), std::string("osa-sell")) +
                 "</h2>\n<p class=\"osa-sub\">Companies with a recent, repeated or upcoming reverse split and severe financial distress or delisting\n"
                 "risk. High risk of bankruptcy, heavy dilution or delisting to the OTC market.</p>\n" +
                 sortable_table("osa-fam-toxic", pub ? public_columns(J::parse(TOXIC_COLUMNS_JSON), toxic_rows, nullptr) : J::parse(TOXIC_COLUMNS_JSON), toxic_rows, "FAM_Score", true, false, "No tickers.", {"Toxic_Reasons", "Why"}) +
                 "\n</section>";
  bool osa_used = false;
  J columns = pub ? public_columns(summary_columns(rows), rows, &osa_used) : summary_columns(rows);
  std::string osa_note = osa_used ? "<p class=\"osa-note\">EPS, P/E, PEG, debt / equity, ROE, margin, revenue growth and market cap: OSA-calculated from the "
                                    "company's SEC filings and OSA's own daily prices.</p>\n"
                                  : "";
  std::string body = crumbs({{"Fundamentals", ""}}) + "\n<h1>" + esc(SUMMARY_TITLE) +
                     "</h1>\n<p class=\"osa-sub\">Strongest fundamentals first; companies with limited data, then toxic assets, last. Click a column "
                     "heading to sort. Updated " +
                     esc(generated) + "</p>\n<div class=\"osa-stats\">" + stats + "</div>\n" + toxic_html + "\n" +
                     sortable_table("osa-fam-sum", columns, rows, "Rank", false) +
                     "\n<p class=\"osa-note\">FAM score (0-100) from fundamentals only; the category columns are each out of 100. Risk marks toxic "
                     "assets and companies at risk. "
                     "ETFs and funds are not analyzed.\nOpen a ticker for every check and number.</p>\n" + osa_note + "<p class=\"osa-note\">" +
                     esc(TOXIC_NOTE) + "</p>\n" + TABLE_SCRIPT;
  return fragment("summary", body);
}

// merge_summary (this run's rows only): toxic last, then limited data, FAM_Score high to low, Ticker; Rank first
Frame merge_summary(const std::vector<J> &rows) {
  Frame m = frame_of(rows);
  int si = m.index("FAM_Score");
  if(si >= 0 && m.kind[static_cast<size_t>(si)] != Kind::FLT && m.kind[static_cast<size_t>(si)] != Kind::INT) {
    m.kind[static_cast<size_t>(si)] = Kind::FLT;
    for(auto &r : m.rows) {
      J &v = r["FAM_Score"];
      double x;
      if(num(v)) v = J(*num(v));
      else if(v.is_string() && pandas_xstrtod(v.get<std::string>(), x)) v = J(x);
      else v = J(NAN);
    }
  }
  auto score = [](const J &r) -> std::optional<double> {
    const J &v = jget(r, "FAM_Score");
    if(isnum(v) && !std::isnan(v.get<double>())) return v.get<double>();
    return std::nullopt;
  };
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
  if(ri >= 0) {
    m.cols.erase(m.cols.begin() + ri);
    m.kind.erase(m.kind.begin() + ri);
    for(auto &r : m.rows) r.erase("Rank");
  }
  m.cols.insert(m.cols.begin(), "Rank");
  m.kind.insert(m.kind.begin(), Kind::INT);
  for(size_t i = 0; i < m.rows.size(); i++) {
    J o = J::object();
    o["Rank"] = static_cast<long long>(i + 1);
    for(auto it = m.rows[i].begin(); it != m.rows[i].end(); ++it) o[it.key()] = it.value();
    m.rows[i] = o;
  }
  return m;
}

int after_run(const fs::path &out_root, const std::vector<std::string> &tickers, const std::map<std::string, J> &funds, const std::set<std::string> &pub,
              const std::string &stamp, const std::string &generated, int keep_runs, const Writer &write,
              const std::function<void(const std::string &)> &warn) {
  write(out_root / "fam" / "css" / CSS_FILE, stylesheet_text());
  std::vector<J> rows;
  std::set<std::string> seen;
  for(const auto &t : tickers) {
    if(!seen.insert(t).second) continue;
    auto it = funds.find(t);
    if(it == funds.end() || !it->second.is_object() || !it->second.contains("row")) continue;
    try {
      rows.push_back(write_company(it->second["row"], jget(it->second, "checks"), jget(it->second, "signals"), out_root, keep_runs, stamp, write));
    } catch(const std::exception &e) {
      warn(t + ": company report not written (" + e.what() + ")");
    }
  }
  std::vector<J> keep;
  for(const auto &r : rows)
    if(pub.count(py_str(r["Ticker"]))) keep.push_back(r);
  if(!keep.empty()) write_summary(out_root, keep, stamp, generated, keep_runs, write);
  return static_cast<int>(keep.size());
}

}  // namespace osa::hdata::famr
