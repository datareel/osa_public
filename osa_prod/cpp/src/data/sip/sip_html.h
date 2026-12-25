// SPDX-License-Identifier: GPL-3.0-or-later
// sip_html.h: the SIP run's HTML (docs/sip_pages.md), the port of the old OSA's cpp/osa_sip_run/sip_run_html.h
// (htmlkit.py, report.py, report_movers.py there): the report fragment and its stand-alone pages, the session list
// fragment, the gainers fragment and the day trade watch list, with the old OSA's exact text and number formats.
//
// One switch on top of the old OSA's code: `legacy` (etc/sip_plan.json legacy_columns, CHANGELOG R6). true renders
// the old OSA's cards byte for byte (the parity tests); false renders the one-entry form (D20): no "Entry: Full size /
// Scale in" line, no "Add (cost remediation)" price, no "Risk from blended cost", the list's intro without the entry
// styles, and the watch list without the add. The rows' entry state and exit rules are the caller's (single_entry
// rewrites them before the files are written), so "Buy window" shows where "Add zone" was.
#ifndef OSA_SIP_HTML_H
#define OSA_SIP_HTML_H

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <map>
#include <regex>
#include <string>
#include <vector>

#include "sip_csv.h"
#include "sip_daytrade.h"
#include "sip_derived.h"
#include "sip_html_text.h"
#include "sip_intraday.h"

namespace osa::sip::pages {

using namespace osa::sip;
using namespace osa::sip::html_text;

// -- htmlkit ------------------------------------------------------------------------------------------------------
inline std::string esc_s(const std::string &s) {         // html.escape(quote=True)
  std::string o;
  o.reserve(s.size());
  for(char c : s) {
    switch(c) {
      case '&': o += "&amp;"; break;
      case '<': o += "&lt;"; break;
      case '>': o += "&gt;"; break;
      case '"': o += "&quot;"; break;
      case '\'': o += "&#x27;"; break;
      default: o += c;
    }
  }
  return o;
}
inline std::string py_str_of(const json &v) {            // str(value) (None -> 'None', NaN -> 'nan')
  if(is_nan(v)) return "nan";
  return py_obj_str(v);
}
inline std::string esc(const json &v) { return v.is_null() ? "" : esc_s(py_str_of(v)); }

inline opt num(const json &v) { return f(v); }            // htmlkit.num == daytrade._f

inline std::string commas(const std::string &fixed) {      // f"{v:,...f}": thousands separators
  size_t start = fixed[0] == '-' ? 1 : 0, dot = fixed.find('.');
  if(dot == std::string::npos) dot = fixed.size();
  std::string ip = fixed.substr(start, dot - start), o;
  int k = 0;
  for(int i = (int)ip.size() - 1; i >= 0; i--) { o.insert(o.begin(), ip[(size_t)i]); if(++k % 3 == 0 && i > 0) o.insert(o.begin(), ','); }
  return fixed.substr(0, start) + o + fixed.substr(dot);
}
inline std::string money(const json &v) { opt x = num(v); return x ? commas(fmtf(*x, 2)) : "&ndash;"; }
inline std::string price_money(const json &v) {   // report._money: a card price at its tick (4 decimals under $1)
  opt x = num(v); return x ? commas(fmtf(*x, std::fabs(*x) < 1 ? 4 : 2)) : "&ndash;";
}
inline std::string whole(const json &v) { opt x = num(v); return x ? commas(fmtf(*x, 0)) : "&ndash;"; }
inline std::string big(const json &v) {
  opt x = num(v);
  if(!x) return "&ndash;";
  for(auto ls : {std::pair<double, const char *>{1e12, "T"}, {1e9, "B"}, {1e6, "M"}, {1e3, "K"}})
    if(std::fabs(*x) >= ls.first) return commas(fmtf(*x / ls.first, 2)) + ls.second;
  return commas(fmtf(*x, 0));
}
inline std::string hpct(const json &v, int digits = 1, bool sign = false) {
  opt x = num(v);
  if(!x) return "&ndash;";
  std::string text = pct(*x, digits, sign);
  if(sign && *x) return std::string("<span class=\"") + (*x > 0 ? "osa-up" : "osa-down") + "\">" + text + "</span>";
  return text;
}
inline std::string badge_class(const std::string &t) {
  static const std::map<std::string, std::string> m = {
    {"BUY", "osa-buy"}, {"SELL", "osa-sell"}, {"SHORT SELL", "osa-short"}, {"HOLD", ""}, {"Bullish", "osa-buy"},
    {"Bearish", "osa-sell"}, {"Mixed", ""}, {"Sideways", ""}, {"LONG WATCH", "osa-buy"}, {"SHORT WATCH", "osa-short"},
    {"WATCH", ""}, {"High", "osa-sell"}, {"Moderate", "osa-warn"}, {"Low", ""}, {"Strong", "osa-buy"}, {"Fair", "osa-warn"},
    {"Weak", "osa-sell"}, {"Poor", "osa-sell"}};
  auto it = m.find(t);
  return it == m.end() ? "" : it->second;
}
inline std::string badge(const json &text, const char *cls = nullptr) {
  if(text.is_null() || (text.is_string() && text.get<std::string>().empty()) || is_nan(text)) return "";
  std::string c = cls ? cls : badge_class(py_str_of(text));
  std::string classes = "osa-badge";
  if(!c.empty()) classes += " " + c;
  return "<span class=\"" + classes + "\">" + esc(text) + "</span>";
}
inline std::string crumbs(const std::string &title) {
  return std::string("<nav class=\"osa-crumbs\" aria-label=\"Breadcrumb\"><a href=\"") + SITE_URL + "\">" + SITE_NAME +
         "</a><span aria-hidden=\"true\">/</span><span>" + esc_s(title) + "</span></nav>";
}
inline std::string fragment(const std::string &kind, const std::string &body) {
  return std::string("<!-- ") + PRODUCT + " report (" + kind + "), " + VENDOR + ". Include file: style with " + CSS_FILE +
         "; see " + SITE_URL + " -->\n<div class=\"osa osa-" + kind + "\">\n" + body + "\n<p class=\"osa-footer\"><a href=\"" +
         SITE_URL + "\">" + PRODUCT + "</a> (" + PRODUCT_LONG + ") by " + VENDOR + ". " + esc_s(DISCLAIMER) + "</p>\n</div>\n";
}
inline std::string standalone_page(const std::string &title, const std::string &frag, const std::string &css,
                                   const std::string &description) {
  return std::string("<!doctype html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n"
                     "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
                     "<meta name=\"description\" content=\"") + esc_s(description) + "\">\n<meta name=\"robots\" content=\"noindex\">\n"
         "<meta name=\"author\" content=\"" + VENDOR + "\">\n<meta name=\"generator\" content=\"" + PRODUCT + "\">\n"
         "<link rel=\"icon\" href=\"" + ICON + "\">\n<link rel=\"stylesheet\" href=\"" + esc_s(css) + "\">\n<title>" +
         esc_s(title) + " | " + PRODUCT + "</title>\n</head>\n<body class=\"osa-standalone\" data-osa-theme=\"auto\">\n" + frag +
         "</body>\n</html>\n";
}

struct Col3 { std::string key, label, type; };
inline bool numeric_type(const std::string &t) {
  return t == "score" || t == "money" || t == "pct" || t == "spct" || t == "int" || t == "dec1" || t == "dec2" || t == "big";
}
inline std::string cell(const Col3 &c, const Row &r) {
  const json &value = get(r, c.key);
  opt v = num(value);
  std::string sv;
  if(numeric_type(c.type)) sv = v ? py_repr(*v) : "";
  else if(value.is_null() || is_nan(value)) sv = "";
  else sv = esc(value);
  std::string attr = " data-v=\"" + sv + "\"";
  if(c.type == "ticker") {
    std::string href = str(r, "href");
    std::string inner = !href.empty() ? "<a href=\"" + esc_s(href) + "\">" + esc(value) + "</a>" : esc(value);
    return "<td class=\"osa-tick\"" + attr + ">" + inner + "</td>";
  }
  if(c.type == "score") {
    double w = v ? std::max(0.0, std::min(100.0, *v)) : 0;
    std::string text = v ? fmtf(*v, 0) : "&ndash;";
    return "<td class=\"osa-scorecell\"" + attr + "><div class=\"osa-meter\"><div class=\"osa-meter-track\">"
           "<div class=\"osa-meter-fill\" style=\"width:" + fmtf(w, 0) + "%\"></div></div><span>" + text + "</span></div></td>";
  }
  if(c.type == "badge") return "<td" + attr + ">" + badge(value) + "</td>";
  std::string t;
  if(c.type == "money") t = money(value);
  else if(c.type == "int") t = whole(value);
  else if(c.type == "big") t = big(value);
  else if(c.type == "pct") t = hpct(value);
  else if(c.type == "spct") t = hpct(value, 1, true);
  else if(c.type == "dec1") t = v ? fmtf(*v, 1) : "&ndash;";
  else if(c.type == "dec2") t = v ? fmtf(*v, 2) : "&ndash;";
  if(!t.empty()) return "<td class=\"osa-num\"" + attr + ">" + t + "</td>";
  std::string text = (value.is_null() || is_nan(value)) ? "" : py_str_of(value);
  if(c.type == "date") text = text.substr(0, 16);
  if(c.type == "wrap") return "<td class=\"osa-wrap\"" + attr + "><div>" + esc_s(text) + "</div></td>";
  return "<td" + attr + ">" + esc_s(text) + "</td>";
}
// A226: a table's columns without the vendor's columns as received (the web host's derived copy, sip_derived.h)
inline std::vector<Col3> vendor_free_columns(const std::vector<Col3> &cols) {
  std::vector<Col3> o;
  for(auto &c : cols) if(!vendor_column(c.key)) o.push_back(c);
  return o;
}
inline std::string sortable_table(const std::string &id, const std::vector<Col3> &cols, const std::vector<Row> &rows,
                                  const std::string &sort_key, bool descending = true, bool search = true,
                                  const std::string &empty = "No tickers.", const char *dkey = nullptr, const char *dlabel = nullptr) {
  std::string order = descending ? "descending" : "ascending", head, body;
  for(auto &c : cols)
    head += "<th data-k=\"" + esc_s(c.key) + "\"" + (numeric_type(c.type) ? " class=\"osa-num\"" : "") + " aria-sort=\"" +
            (c.key == sort_key ? order : "none") + "\"><button type=\"button\">" + esc_s(c.label) + "</button></th>";
  for(auto &r : rows) {
    body += "<tr>";
    for(auto &c : cols) body += cell(c, r);
    body += "</tr>";
    if(dkey) {
      const json &t = get(r, dkey);
      if(t.is_string() && !t.get<std::string>().empty())
        body += "<tr class=\"osa-detail\"><td colspan=\"" + std::to_string(cols.size()) + "\"><div><span class=\"osa-muted\">" +
                esc_s(dlabel) + ":</span> " + esc(t) + "</div></td></tr>";
    }
  }
  if(rows.empty()) body = "<tr><td colspan=\"" + std::to_string(cols.size()) + "\" class=\"osa-muted\">" + esc_s(empty) + "</td></tr>";
  std::string tools;
  if(search && !rows.empty())
    tools = "<div class=\"osa-toolbar\"><input type=\"search\" data-osa-filter=\"" + esc_s(id) + "\" placeholder=\"Search...\" "
            "aria-label=\"Search the table\"><span class=\"osa-muted\" data-osa-count=\"" + esc_s(id) + "\">" +
            std::to_string(rows.size()) + " tickers</span></div>";
  return tools + "<div class=\"osa-table-wrap\"><table class=\"osa-sum osa-sortable\" id=\"" + esc_s(id) + "\"><thead><tr>" + head +
         "</tr></thead><tbody>" + body + "</tbody></table></div>";
}

// -- intraday.buy_sell_windows ----------------------------------------------------------------------------------------
struct BuySell { bool has_buy = false, has_sell = false, bounce = false; std::string buy, sell; };
inline bool rng(const Row &r, const std::string &k, double &a, double &b) {
  const json &v = get(r, k);
  if(!truthy(v) || !v.is_array() || v.size() < 2 || !v[0].is_number() || !v[1].is_number()) return false;
  a = v[0].get<double>(); b = v[1].get<double>();
  return a == a && b == b;
}
inline BuySell buy_sell_windows(const Row &r) {
  BuySell o;
  std::string p = ext_prefix(str(r, "Session_Phase"));
  double a, b;
  if(!p.empty()) {
    if(rng(r, p + "_Buy_Window_Min", a, b)) { o.has_buy = true; o.buy = fmt_clock(a) + "–" + fmt_clock(b); }
    if(rng(r, p + "_Sell_Window_Min", a, b)) { o.has_sell = true; o.sell = fmt_clock(a) + "–" + fmt_clock(b); }
    return o;
  }
  double e0, e1, p0, p1, b0, b1;
  bool entry = rng(r, "Entry_Window_Min", e0, e1), peak = rng(r, "Peak_Window_Min", p0, p1), bounce = rng(r, "Bounce_Window_Min", b0, b1);
  if(entry) { o.has_buy = true; o.buy = fmt_clock(e0) + "–" + fmt_clock(e1); }
  if(entry) {
    double bc = (e0 + e1) / 2;
    std::vector<std::pair<double, double>> after;
    if(peak && (p0 + p1) / 2 > bc) after.push_back({p0, p1});
    if(bounce && (b0 + b1) / 2 > bc) after.push_back({b0, b1});
    if(!after.empty()) {
      auto best = after[0];
      for(auto &w : after) if((w.first + w.second) / 2 < (best.first + best.second) / 2) best = w;
      o.has_sell = true;
      o.sell = fmt_clock(best.first) + "–" + fmt_clock(best.second);
      o.bounce = bounce && best.first == b0 && best.second == b1;
    }
  }
  return o;
}

// -- report._daytrade_card ------------------------------------------------------------------------------------------
inline std::string gain(const json &v, const json &base) {
  opt x = num(v), b = num(base);
  if(!x || !b || !*b) return "";
  return " <span class=\"osa-up\">" + pct(*x / *b - 1, 1, true) + "</span>";
}
inline std::vector<std::string> list_of(const Row &r, const char *k) {
  std::vector<std::string> o;
  const json &v = get(r, k);
  if(v.is_array()) for(auto &x : v) o.push_back(py_str_of(x));
  return o;
}

// legacy false: the one-entry card (D20; see the top of this file)
inline std::string daytrade_card(const Row &r, const std::string &base, bool legacy = true) {
  std::string tam = str(r, "TAM_Report"), name = esc(get(r, "Ticker"));
  std::string title = !tam.empty() ? "<a href=\"" + esc_s(base + tam) + "\">" + name + "</a>" : name;
  std::vector<std::string> facts{"Reference " + price_money(get(r, "Reference_Price"))};
  for(auto kl : {std::pair<const char *, const char *>{"PM_Change", "pre-market"}, {"AH_Change", "after hours"}}) {
    opt v = num(get(r, kl.first));
    if(v && std::fabs(*v) >= 0.001) facts.push_back(std::string(kl.second) + " " + hpct(get(r, kl.first), 1, true));
  }
  if(truthy(r, "Earnings_Timing")) facts.push_back("earnings " + esc(get(r, "Earnings_Timing")));
  facts.push_back("volume " + fmtf(num(get(r, "RVOL")).value_or(0) ? *num(get(r, "RVOL")) : 0.0, 1) + "x");
  const json &buy1 = get(r, "Buy_Start");
  std::string targets;
  for(int i = 1; i <= 4; i++) {
    std::string k = "Sell_Target_" + std::to_string(i);
    targets += "<li><b>" + (i == 4 ? std::string("Peak") : "Target " + std::to_string(i)) + "</b> " + price_money(get(r, k)) + gain(get(r, k), buy1) + "</li>";
  }
  std::vector<std::string> warnings;
  for(auto &w : list_of(r, "Warnings")) if(!public_banned(w)) warnings.push_back(w);
  std::string warn_html;
  if(!warnings.empty()) {
    warn_html = "<div class=\"osa-dt-warn\" role=\"alert\"><b>Warning</b><ul>";
    for(auto &w : warnings) warn_html += "<li>" + esc_s(w) + "</li>";
    warn_html += "</ul></div>";
  }
  std::string rules, sessions;
  for(auto &x : list_of(r, "Exit_Rules")) rules += "<li>" + esc_s(x) + "</li>";
  std::vector<std::string> ss = list_of(r, "Sessions");
  for(auto &s : ss) sessions += badge(json(s), "osa-buy");
  if(get(r, "Gainer_Slot") == json(true)) {
    bool pre = !ss.empty() && ss[0] == "Pre-market";
    opt mv = num(get(r, pre ? "PM_Change" : "AH_Change"));
    if(!mv) mv = num(get(r, "Gainer_Change"));
    std::string lbl = "Top " + (ss.empty() ? std::string("session") : lower(ss[0])) + " gainer" + (mv ? " " + pct(*mv, 1, true) : "");
    sessions = badge(json(lbl), "osa-buy") + sessions;
  }
  opt rr = num(get(r, "Reward_Risk"));
  auto win = [&](const char *label, const char *key) {
    const json &v = get(r, key);
    return truthy(v) ? "<div><span>" + esc_s(label) + "</span><b>" + esc(v) + "</b></div>" : std::string();
  };
  std::string timing = win("Low (buy)", "Entry_Window") + win("High (peak)", "Peak_Window") + win("Bounce (2nd high)", "Bounce_Window");
  BuySell bs = buy_sell_windows(r);
  std::string plan;
  if(bs.has_sell && !bs.sell.empty())
    plan = "Buy the dip around <b>" + esc_s(bs.buy) + "</b>, then sell into the first high after that &ndash; around <b>" +
           esc_s(bs.sell) + "</b> (" + (bs.bounce ? "the bounce" : "the peak") + ").";
  else if(bs.has_buy && !bs.buy.empty())
    plan = "Buy the dip around <b>" + esc_s(bs.buy) + "</b>. No high is modelled after the low today (it tends to fade into the "
           "close), so treat any bounce as the exit and don't hold for a peak.";
  std::string note = !plan.empty() ? plan + " These times are learned from recent sessions; the live state below says if you are on time."
                                   : "Times learned from recent sessions; the live state below says if you are on time.";
  std::string timing_html = !timing.empty() ? "<div class=\"osa-dt-timing\">" + timing + "</div><p class=\"osa-small osa-dt-timing-note\">" +
                                                note + "</p>" : "";
  std::string state = truthy(r, "Entry_State") ? py_str_of(get(r, "Entry_State")) : "";
  static const std::map<std::string, const char *> SC = {{"Buy window", "osa-buy"}, {"Add zone", "osa-buy"},
    {"Entry still ok", "osa-warn"}, {"Chasing", "osa-sell"}, {"Missed", "osa-sell"}, {"Below stop", "osa-sell"}};
  std::string state_html = !state.empty() ? "<p class=\"osa-dt-state\">" + badge(json(state), SC.count(state) ? SC.at(state) : "") +
                                              " <span class=\"osa-small\">" + (truthy(r, "Entry_Note") ? esc(get(r, "Entry_Note")) : "") +
                                              "</span></p>" : "";
  std::string style = legacy && truthy(r, "Entry_Style") ? py_str_of(get(r, "Entry_Style")) : "";
  static const std::map<std::string, const char *> STC = {{"Full size", "osa-buy"}, {"Scale in", "osa-warn"}, {"Hold off", "osa-sell"}};
  std::string style_html = !style.empty() ? "<p class=\"osa-dt-style\">" + badge(json("Entry: " + style), STC.count(style) ? STC.at(style) : "") +
                                              " <span class=\"osa-small\">" + (truthy(r, "Entry_Style_Note") ? esc(get(r, "Entry_Style_Note")) : "") +
                                              "</span></p>" : "";
  std::string sel = truthy(r, "Selloff_Type") ? py_str_of(get(r, "Selloff_Type")) : "";
  std::string broke = truthy(r, "Peak_Broken") ? " <b>Peak broken" + ((!sel.empty() && sel != "n/a") ? " &ndash; " + esc_s(sel) : "") + ".</b>" : "";
  std::string cycle = truthy(r, "Cycle_Note") ? py_str_of(get(r, "Cycle_Note")) : "";
  std::string cycle_html = !cycle.empty() ? "<p class=\"osa-small osa-dt-cycle\">" + esc_s(cycle) + broke + "</p>" : "";
  std::string chart_html = truthy(r, "Chart") ? "<figure class=\"osa-dt-chart\"><img class=\"osa-zoom\" src=\"charts/" + esc(get(r, "Chart")) +
                           "\" loading=\"lazy\" alt=\"" + name + " intraday chart\" title=\"Click to enlarge\"></figure>" : "";
  std::string extrap_html = truthy(r, "_extrapolated") ? "<p class=\"osa-dt-extrap\" role=\"note\">Some OHLC points are estimated from 5-minute "
                            "intraday snapshots (no live bars this run).</p>" : "";
  std::string tech_html = truthy(r, "Tech_Reasons") ? "<p class=\"osa-small osa-dt-tech\"><b>Technical check</b> " + esc(get(r, "Tech_Reasons")) +
                          (truthy(r, "Tech_Passed") ? " (" + esc(get(r, "Tech_Passed")) + ")" : "") + "</p>" : "";
  std::string facts_s;
  for(size_t i = 0; i < facts.size(); i++) facts_s += (i ? " &middot; " : "") + facts[i];
  std::string risk = r.contains("Collapse_Risk") ? py_str_of(get(r, "Collapse_Risk")) : "";
  static const std::map<std::string, const char *> RB = {{"High", "osa-sell"}, {"Moderate", "osa-warn"}, {"Low", "osa-buy"}};
  std::string risk_cls = r.contains("Collapse_Risk") && get(r, "Collapse_Risk").is_string() && RB.count(risk) ? RB.at(risk) : "";
  std::string rank = r.contains("DT_Rank") ? py_str_of(get(r, "DT_Rank")) : "";
  opt dts = num(get(r, "Day_Trade_Score"));
  // the plan block: the old OSA's start / add / stop / blended-cost risk, or one entry (start, stop)
  std::string buy_html = legacy
      ? "<div class=\"osa-dt-buy\"><span>Start position</span><b>" + price_money(buy1) + "</b>\n"
        "<span title=\"A deeper dip to add a chunk into, lowering your cost per share - not averaging down a full position\">"
        "Add (cost remediation)</span><b>" + price_money(get(r, "Add_Price")) + "</b></div>\n"
      : "<div class=\"osa-dt-buy\"><span>Start position</span><b>" + price_money(buy1) + "</b></div>\n";
  std::string stop_html = legacy
      ? "<div class=\"osa-dt-stop\"><span>Stop / exit</span><b>" + price_money(get(r, "Stop_Exit")) + "</b>\n"
        "<span>Risk from blended cost " + hpct(get(r, "Risk_From_Average_Pct"), 1) + "</span></div>\n"
      : "<div class=\"osa-dt-stop\"><span>Stop / exit</span><b>" + price_money(get(r, "Stop_Exit")) + "</b></div>\n";
  return "<div class=\"osa-card osa-dt\">\n<div class=\"osa-dt-head\"><span class=\"osa-dt-rank\">" + rank + "</span><h3>" + title +
         "</h3>\n<span class=\"osa-muted osa-dt-company\">" + (truthy(r, "Company") ? esc(get(r, "Company")) : "") +
         "</span>\n<span class=\"osa-dt-score\" title=\"Day trade score 0-100\">" + fmtf(dts && *dts ? *dts : 0.0, 0) + "</span></div>\n"
         "<div class=\"osa-badges\">" + sessions + badge(json("Collapse risk " + lower(risk)), risk_cls.c_str()) + "</div>\n"
         "<p class=\"osa-small\">" + facts_s + "</p>\n" + tech_html + "\n<div class=\"osa-dt-plan\">\n" + buy_html + stop_html +
         "<div class=\"osa-dt-sell\"><span>Sell " + esc_s(SELL_SHARE) + " at each</span><ol>" + targets + "</ol></div>\n</div>\n" +
         style_html + "\n" + timing_html + "\n" + state_html + "\n" + cycle_html + "\n" + extrap_html + "\n" + chart_html + "\n" + warn_html +
         "\n<ul class=\"osa-dt-rules\">" + rules + "</ul>\n<p class=\"osa-small\">Up to the peak " + hpct(get(r, "Gain_To_Peak_Pct"), 0) +
         " from the start position" + (rr ? " &middot; reward / risk " + fmtf(*rr, 1) : "") +
         (truthy(r, "Reasons") ? " &middot; " + esc(get(r, "Reasons")) : "") + "</p>\n</div>";
}

// the list's intro for the day list and the regular session: the old OSA's text, or (one entry) the same text without
// the entry styles and the add price
inline std::string day_intro(bool legacy) {
  std::string styles = legacy
      ? "Each card\nshows an <b>entry style</b>: <i>Full size</i> on a high-conviction "
        "bounce (take the whole position at the start price,\nstop out and re-enter lower if it fails), or <i>Scale in</i> when the "
        "bounce is uncertain (buy a small first piece and\nadd chunks down to the add price to remediate your cost per share &ndash; "
        "never averaging down a full position). Sell a\nquarter"
      : "Each card\nis <b>one entry</b>: take the whole position at the start price and\nstop out if it fails &ndash; never add "
        "to a position or average down. Sell a\nquarter";
  return "<p class=\"osa-sub\">The stocks most likely to be pre-market, market hours or after hours gainers, best first. " + styles +
         " at each target up to the peak. Prices come from each stock's own "
         "run-ups and dips on its recent busy days,\nmeasured from the reference price; if it opens far away from that price, shift "
         "the levels by the same percentage. Get\nout at the stop, no exceptions. The <b>low, peak and bounce windows</b> are the "
         "times of day those points usually\nform, learned from recent intraday bars &ndash; buy the dip in the low window and sell "
         "into the first high after it\n(the peak, or the bounce when the stock topped in the morning and faded), and don't chase an "
         "extended move.</p>\n";
}

inline std::string render_daytrade(const std::vector<Row> &keep, int day, const std::string &label, const std::string &base,
                                   const std::string &summary_chart = "sip_daytrade_summary.png", const std::string &phase = "",
                                   bool legacy = true) {
  int n = keep.empty() ? 10 : (int)keep.size();
  std::string heading = "Day trade top " + std::to_string(n) + " for " + day_text(day) + " (" + label + ")";
  if(phase == "pre" || phase == "regular" || phase == "post") {
    std::string nm = phase == "pre" ? "Pre-market top" : phase == "regular" ? "Day top" : "After-hours top";
    std::string hours = phase == "pre" ? "4:00-9:30 AM ET" : phase == "regular" ? "9:30 AM-4:00 PM ET" : "4:00-8:00 PM ET";
    heading = nm + " " + std::to_string(n) + " for " + day_text(day) + " (" + hours + ")";
  }
  if(keep.empty())
    return "<h2 style=\"margin-top:22px\">" + esc_s(heading) + "</h2><p class=\"osa-muted\">No day trade setups scored high enough.</p>";
  std::string cards, summary;
  bool any_chart = false;
  for(auto &r : keep) { cards += daytrade_card(r, base, legacy); if(truthy(r, "Chart")) any_chart = true; }
  if(any_chart)
    summary = "<figure class=\"osa-dt-summary\"><img class=\"osa-zoom\" src=\"charts/" + esc_s(summary_chart) + "\" loading=\"lazy\" "
              "alt=\"Day trade top 10 trend and predicted time windows\" title=\"Click to enlarge\"></figure>";
  if(phase == "pre" || phase == "post") {
    std::string when = phase == "pre" ? "pre-market" : "after-hours", cap = when;
    cap[0] = (char)std::toupper((unsigned char)cap[0]);
    return "<h2 style=\"margin-top:22px\">" + esc_s(heading) + "</h2>\n<p class=\"osa-sub\">The stocks to trade in this " + when +
           " session, best first: ranked by half the day trade score plus the\nstock's " + when + " move and any earnings date. Every "
           "level and time here comes from each stock's own " + when + " trading on recent days,\nnot from the regular session: buy at "
           "its usual " + when + " dip from the latest " + when + " price, sell a quarter at each target\n(0.5, 1, 1.5 and 2 times its "
           "usual " + when + " swing from the low to the high after it), and exit below the stop.\n<b>" + cap + " trading is thin</b>: "
           "spreads are wide, brokers take limit orders only and a stop order does not\ntrigger, so watch the stop yourself and sell "
           "with a limit order. Size smaller than in the regular session.</p>\n" + summary + "\n<div class=\"osa-dt-grid\">" + cards + "</div>";
  }
  return "<h2 style=\"margin-top:22px\">" + esc_s(heading) + "</h2>\n" + day_intro(legacy) + summary + "\n<div class=\"osa-dt-grid\">" +
         cards + "</div>";
}

inline const std::vector<Col3> &all_columns() {
  static const std::vector<Col3> v = {
    {"Ticker", "Ticker", "ticker"}, {"SIP_Score", "SIP score", "score"}, {"Direction", "Direction", "badge"},
    {"Action", "Action", "badge"}, {"Activity_Score", "Activity", "int"}, {"Setup_Score", "Setup", "int"},
    {"Direction_Score", "Votes", "int"}, {"Close", "Close", "money"}, {"Change", "Change", "spct"}, {"Gap", "Gap", "spct"},
    {"RVOL", "Rel. volume", "dec1"}, {"ATR_Pct", "ATR %", "pct"}, {"RSI_14", "RSI", "dec1"}, {"ADX_14", "ADX", "dec1"},
    {"SAR_Flip_Bars", "SAR flip (bars)", "int"}, {"MACD_Cross_Bars", "MACD cross (bars)", "int"},
    {"Short_Percent_Of_Float", "Short % float", "pct"}, {"Float_Shares", "Float", "big"}, {"Pre_Score", "Pre-screen", "dec1"},
    {"Company", "Company", "text"}, {"Industry", "Industry", "text"}};
  return v;
}

// report._regime_badge: the market regime the run recorded (market_regime.badge_text)
inline std::string regime_badge(const json &rg) {
  if(!rg.is_object() || !rg.contains("state") || !truthy(rg["state"]) || !rg["state"].is_string()) return "";
  double dd = rg.contains("drawdown_pct") && rg["drawdown_pct"].is_number() ? rg["drawdown_pct"].get<double>() : 0.0;
  char b[64]; std::snprintf(b, sizeof b, "%.1f", dd);
  std::string st = rg["state"].get<std::string>();
  return badge(json("Market: " + st + ", S&P 500 -" + std::string(b) + "% from its high"), st == "bear" ? "osa-short" : "");
}
inline std::string render_report(const std::vector<Row> &results, const std::string &generated, const std::string &note,
                                 const std::string &base, const std::vector<Row> &daytrades, int day, const std::string &label,
                                 const json &regime = json(), bool legacy = true, bool derived = false) {
  int nl = 0, ns = 0;
  for(auto &r : results) { if(get(r, "Action") == json("LONG WATCH")) nl++; if(get(r, "Action") == json("SHORT WATCH")) ns++; }
  std::vector<Row> ranked;
  ranked.reserve(results.size());
  for(auto r : results) {
    std::string tam = str(r, "TAM_Report");
    r["href"] = !tam.empty() ? base + tam : "";
    ranked.push_back(r);
  }
  std::string body = crumbs(REPORT_TITLE) + "\n<h1>" + esc_s(REPORT_TITLE) + "</h1>\n<p class=\"osa-sub\">Stocks traders are watching "
    "today: far more volume than usual, big moves or gaps, a wide range,\nand fresh Parabolic SAR and MACD signals. The day trade top "
    "10 below is the list to trade. Updated " + esc_s(generated) + " &middot; " + esc_s(note) + "</p>\n<div class=\"osa-stats\">" +
    badge(json(std::to_string(nl) + " long watch"), "osa-buy") + badge(json(std::to_string(ns) + " short watch"), "osa-short") + "\n" +
    badge(json(std::to_string(results.size()) + " analyzed"), "") + regime_badge(regime) + "</div>\n" +
    render_daytrade(daytrades, day, label, base, "sip_daytrade_summary.png", "", legacy) + "\n\n"
    "<h2 style=\"margin-top:22px\">Every analyzed stock</h2>\n" +
    sortable_table("osa-sip-all", derived ? vendor_free_columns(all_columns()) : all_columns(), ranked, "SIP_Score", true, true, "No tickers.", "Reasons", "Signals") + "\n\n"
    "<p class=\"osa-note\">SIP score (0-100): activity up to 60 (relative volume 25, the bigger of the change and the gap 15,\nATR as "
    "a % of price 10, earnings and events 10) plus the setup in the stock's direction up to 40 (Parabolic SAR 10 and MACD 10, full\n"
    "points for a flip or cross in the last few days; ADX trend strength 8; a break of the 20 day high or low 8; short\ninterest or "
    "a small float 4). Direction comes from seven votes: SAR, MACD, EMA 9 vs 20, close vs VWAP, RSI vs 50,\n+DI vs -DI and today's "
    "change. LONG WATCH and SHORT WATCH need a clear direction and a high enough score; the top lists show those first,\nthen other "
    "stocks moving the same way with a lower score. Entry is a\nbreak of today's high (long) or low (short); the stop is the SAR or "
    "1.5 ATR; targets are 1 and 2 times the risk.\nRelative volume compares the last day's volume with its 20 day average, so it is "
    "lower while the market is open.</p>\n" + TABLE_SCRIPT;
  return fragment("sip", body);
}

// report_movers.render_movers (rows: the movers frame's records, unrounded). The run stamp (the epoch of the write) is
// what the site's session status line reads (index.php osa_sip_run_time).
inline std::string run_stamp(const std::string &phase, int64_t epoch) {
  return "<!-- osa-sip-run phase=" + phase + " epoch=" + std::to_string(epoch) + " -->\n";
}
inline std::string render_movers(const std::vector<Row> &rows, bool has_ah_volume, const std::string &phase,
                                 const std::string &generated, int64_t epoch, bool derived = false) {
  std::string stamp = run_stamp(phase, epoch);
  std::string title = phase == "pre" ? MOVERS_TITLE_PRE : phase == "regular" ? MOVERS_TITLE_REGULAR : phase == "post" ? MOVERS_TITLE_POST : "Gainers";
  std::string intro = phase == "pre" ? MOVERS_INTRO_PRE : phase == "regular" ? MOVERS_INTRO_REGULAR : phase == "post" ? MOVERS_INTRO_POST
                                     : "up the most this session, biggest gainer first.";
  if(rows.empty())
    return stamp + fragment("movers", "<h2>" + esc_s(title) + "</h2>\n<p class=\"osa-muted\">No gainers on the last run (" + esc_s(generated) + ").</p>");
  bool post = phase == "post" && has_ah_volume;
  static const std::vector<Col3> MC = {{"Rank", "#", "int"}, {"Ticker", "Ticker", "ticker"}, {"Change", "Change", "spct"},
    {"Price", "Price", "money"}, {"Rel_Volume", "Rel. volume", "dec1"}, {"Gap", "Gap", "spct"}, {"Avg_Volume", "Avg volume", "big"},
    {"Market_Cap", "Market cap", "big"}, {"Company", "Company", "wrap"}};
  static const std::vector<Col3> PC = {{"Rank", "#", "int"}, {"Ticker", "Ticker", "ticker"}, {"Change", "After-hours change", "spct"},
    {"Price", "After-hours price", "money"}, {"AH_Volume", "After-hours volume", "big"}, {"Day_Change", "Day change", "spct"},
    {"Avg_Volume", "Avg volume", "big"}, {"Market_Cap", "Market cap", "big"}, {"Company", "Company", "wrap"}};
  std::string table = sortable_table("osa-sip-movers-" + phase, derived ? vendor_free_columns(post ? PC : MC) : (post ? PC : MC), rows, "Change", true, true, "No gainers.");
  std::string about = post ? "After-hours change and price are measured from the 4:00 PM close, on after-hours trades only; the day change is shown for context."
                           : "Change is the move for this session; relative volume is today's volume against the stock's 20-day average (a gain on heavy volume means more).";
  std::string body = "<h2>" + esc_s(title) + "</h2>\n<p class=\"osa-sub\">The " + std::to_string(rows.size()) + " stocks " + esc_s(intro) + " " +
                     esc_s(about) + " This is a screen, not a buy list - no levels, no plan. Updated " + esc_s(generated) + ".</p>\n" + table + "\n" + TABLE_SCRIPT;
  return stamp + fragment("movers", body);
}

// the session list fragment (sip_daytrade_<phase>.inc.html): the run stamp, then the list in the SIP fragment
inline std::string render_session(const std::vector<Row> &sess, int sday, const std::string &phase, const std::string &generated,
                                  int64_t epoch, bool legacy = true) {
  std::string body = render_daytrade(sess, sday, "today", "../../../", "sip_daytrade_summary_" + phase + ".png", phase, legacy) +
                     "\n<p class=\"osa-small osa-muted\">Updated " + generated + ".</p>";
  return run_stamp(phase, epoch) + fragment("sip", body);
}

// pipeline.write_daytrade_watchlist's body (one entry: no "/ add")
inline std::string daytrade_watchlist(const std::vector<Row> &keep, int session_day, const std::string &stamp, bool legacy = true) {
  std::string s = "# NAME:SIP Day Trade Top 10 " + ymd_iso(session_day) + "\n# PROC:YES\n# STAMP:" + stamp +
                  "\n# Written by osa_sip_analyzer.py. Not financial advice.\n";
  for(auto &r : keep) {
    auto v = [&](const char *k) { return fmtf(num_or_nan(get(r, k)), 2); };
    s += str(r, "Ticker") + "  # buy " + v("Buy_Start") + (legacy ? " / add " + v("Add_Price") : std::string()) + ", stop " +
         v("Stop_Exit") + ", targets " + v("Sell_Target_1") + " " + v("Sell_Target_2") + " " + v("Sell_Target_3") + " " +
         v("Sell_Target_4") + "\n";
  }
  return s;
}

// storage.public_text: <article> card markup as <div> (the banned words are only logged there)
inline std::string public_text(std::string t) {
  static const std::regex art("<(/?)article\\b");
  return std::regex_replace(t, art, "<$1div");
}

}  // namespace osa::sip::pages

#endif
