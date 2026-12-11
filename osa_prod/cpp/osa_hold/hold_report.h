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

// hold_report.h: the TAM / FAM pages (osa_public python/osa_hold/osa_hold/report.py and public.py): the top 10 cards
// with each plan's levels, dates and warnings, the plans still open, the closed plans, every analyzed stock; the watch
// list pages; the open website's copy with OSA's own values only (no prices).
//
// NOTICE: Rules based estimate from public market data. It is not financial advice.

#ifndef OSA_HOLD_REPORT_H
#define OSA_HOLD_REPORT_H

#include <regex>

#include "hold_model.h"

namespace hold {

using Links = std::function<std::vector<std::pair<std::string, std::string>>(const std::string &)>;
using Item = std::pair<const J *, const J *>;          // (row or null, plan or null)

// CPython 3.12 sum() of floats (Neumaier)
inline double py_sum(const std::vector<double> &v) {
  if(v.empty()) return 0.0;
  double f = 0.0 + v[0], c = 0.0;
  for(size_t i = 1; i < v.size(); ++i) {
    double x = v[i], t = f + x;
    if(std::fabs(f) >= std::fabs(x)) c += (f - t) + x; else c += (x - t) + f;
    f = t;
  }
  if(c != 0.0 && std::isfinite(c)) f += c;
  return f;
}

inline std::string level_badge(const std::string &lv) { return lv == "TRIM" ? "osa-warn" : lv == "SELL" ? "osa-sell" : ""; }
inline std::string rating_badge(const std::string &r) {
  if(r == "BUY" || r == "PULLBACK" || r == "ACCUMULATE") return "osa-buy";
  if(r == "WATCH") return "osa-warn";
  if(r == "AVOID") return "osa-sell";
  return "";
}

inline const std::vector<Col3> &closed_columns() {
  static const std::vector<Col3> c = {{"product", "Ticker", "ticker"}, {"issued_text", "Issued", "text"}, {"closed_text", "Closed", "text"},
                                      {"status", "Result", "badge"}, {"result_pct", "Gain", "spct"}, {"close_reason", "Why", "wrap"}};
  return c;
}
inline const std::vector<Col3> &summary_columns() {
  static const std::vector<Col3> c = {{"Rank", "#", "int"}, {"Product", "Ticker", "ticker"}, {"Score", "Score", "score"}, {"Status", "Now", "badge"},
                                      {"Price", "Price", "price"}, {"Entry_Zone", "Entry zone", "text"}, {"Entry_By", "Buy by (ET)", "text"},
                                      {"Stop", "Stop", "price"}, {"Sell_1", "Sell 1", "price"}, {"Sell_1_ETA", "Sell 1 around", "text"},
                                      {"Warning", "Warning", "wrap"}};
  return c;
}

inline std::string rel_gain(const J &target, double base) {
  auto t = num(target);
  if(!t || !base) return "";
  std::string cls = *t >= base ? "osa-up" : "osa-down";
  return " <span class=\"" + cls + "\">" + pctf(*t / base - 1, 1, true) + "</span>";
}

// the warnings, highest level first (stable)
inline std::vector<J> by_level(std::vector<J> items) {
  std::stable_sort(items.begin(), items.end(), [](const J &a, const J &b) { return level_rank(sv(a, "level")) > level_rank(sv(b, "level")); });
  return items;
}
inline std::vector<J> values(const J &o) { std::vector<J> v; if(o.is_object()) for(auto it = o.begin(); it != o.end(); ++it) v.push_back(it.value()); return v; }

inline std::string warn_html(const std::vector<J> &items_in, const std::string &heading) {
  if(items_in.empty()) return "";
  auto items = by_level(items_in);
  std::string lis;
  bool calm = true;
  for(auto &w : items) {
    std::string since = truthy(jget(w, "since")) ? " <span class=\"osa-muted\">since " + esc(fmt_time(w["since"])) + "</span>" : "";
    lis += "<li>" + badge(J(sv(w, "level")), std::optional<std::string>(level_badge(sv(w, "level")))) + " " + esc(sv(w, "text")) + since + "</li>";
    if(sv(w, "level") != "WATCH") calm = false;
  }
  std::string cls = calm ? "osa-hp-warn osa-hp-calm" : "osa-dt-warn osa-hp-warn", role = calm ? "" : " role=\"alert\"";
  return "<div class=\"" + cls + "\"" + role + "><b>" + esc(heading) + "</b><ul>" + lis + "</ul></div>";
}

inline std::string plan_grid(const J &plan) {
  double entry = plan["entry_high"].get<double>();
  const J *filled = nullptr;
  for(auto &e : plan["events"]) if(sv(e, "kind") == "buy" && sv(e, "text").rfind("Entry", 0) == 0) { filled = &e; break; }
  std::string entry_note = filled ? "<span>Bought " + esc(fmt_time((*filled)["time"])) + "</span>"
                                  : "<span>Buy by</span><em>" + esc(fmt_time(plan["entry_by"])) + "</em>";
  std::string adds;
  for(auto &a : plan["adds"]) {
    std::string hit = truthy(a["filled"]) ? "<span class=\"osa-hp-hit\">bought " + esc(fmt_time(a["filled"])) + "</span>" : "";
    adds += "<li><b>" + escj(a["label"]) + ": buy " + pctf(a["weight"].get<double>(), 0) + "</b> " + price(a["price"]) + rel_gain(a["price"], entry) + hit + "</li>";
  }
  std::string sells;
  for(auto &t : plan["targets"]) {
    std::string wt = truthy(t["hit"]) ? "reached " + fmt_time(t["hit"]) : "around " + fmt_time(t["eta"]);
    sells += "<li><b>" + escj(t["label"]) + ": sell " + pctf(t["part"].get<double>(), 0) + " of the holding</b> " + price(t["price"]) +
             rel_gain(t["price"], entry) + "<span class=\"osa-hp-eta\">" + esc(wt) + "</span></li>";
  }
  std::string runner = truthy(jget(plan, "runner")) ? "<p class=\"osa-small osa-hp-runner\">" + escj(plan["runner"]) + "</p>" : "";
  std::string stop_note = sv(plan, "stop_rule") == "weekly_close" ? "weekly close" : "any trade";
  std::string raised = plan["current_stop"].get<double>() > plan["stop"].get<double>() + 1e-12 ? " (raised to break-even)" : "";
  std::string stop_text = truthy(jget(plan, "stop_text")) ? py_str(plan["stop_text"]) : "";
  return "<div class=\"osa-dt-plan osa-hp-plan\">\n<div class=\"osa-dt-buy\"><span>Entry: buy " + pctf(plan["entry_weight"].get<double>(), 0) + "</span><b>" +
         price(plan["entry_low"]) + " &ndash; " + price(plan["entry_high"]) + "</b>\n" + entry_note + "</div>\n"
         "<div class=\"osa-dt-stop\"><span>Stop (" + stop_note + ")" + raised + "</span><b>" + price(plan["current_stop"]) + "</b>\n<span>" +
         esc(stop_text) + "</span></div>\n<div class=\"osa-hp-adds\"><span>Average down (only before " + escj(plan["targets"][0]["label"]) + ")</span><ol>" +
         adds + "</ol></div>\n<div class=\"osa-dt-sell\"><span>Sell points</span><ol>" + sells + "</ol>" + runner + "</div>\n</div>";
}

inline std::string times_html(const J &plan) {
  std::string items = "<li><span>Issued</span> " + esc(fmt_time(plan["issued"])) + " at " + price(plan["issued_price"]) + "</li>";
  if(truthy(jget(plan, "time_stop")))
    items += "<li><span>Time stop</span> " + esc(fmt_time(plan["time_stop"])) + ": " + esc(truthy(jget(plan, "time_stop_text")) ? py_str(plan["time_stop_text"]) : "") + "</li>";
  items += "<li><span>Max hold</span> sell what is left by " + esc(fmt_time(plan["max_hold"])) + "</li>";
  if(truthy(jget(plan, "reviews"))) {
    std::string r;
    bool first = true;
    for(auto &t : plan["reviews"]) { r += (first ? "" : ", ") + esc(fmt_time(t, true)); first = false; }
    items += "<li><span>Reviews</span> " + r + "</li>";
  }
  for(auto &n : jget(plan, "notes").is_array() ? plan["notes"] : J::array()) items += "<li>" + escj(n) + "</li>";
  return "<ul class=\"osa-hp-times\">" + items + "</ul>";
}

inline std::string history_html(const J &plan) {
  std::string lis;
  const J &ev = plan["events"];
  for(size_t i = ev.size(); i-- > 0;) lis += "<li><span>" + esc(fmt_time(ev[i]["time"])) + "</span> " + escj(ev[i]["text"]) + "</li>";
  return "<details class=\"osa-hp-log\"><summary>Plan history (" + std::to_string(ev.size()) + ")</summary><ol>" + lis + "</ol></details>";
}

inline std::optional<double> row_price(const J *row) { if(!row) return std::nullopt; return num(jget(*row, "Price")); }

// report.macro_html: the card's macro line (docs/automation/osa_macro.md, TAM / FAM hold side), or nothing
inline std::string macro_html(const std::string &macro) { return macro.empty() ? "" : "<p class=\"osa-small osa-hp-macro\">" + esc(macro) + "</p>\n"; }

// report.card; `macro` is the run's macro line (hold_run.h MacroHooks::line), under the facts when there is one
inline std::string card(const J &rank, const J *row, const J *plan, Model &model, const std::vector<Warning> &warnings_now, const std::string &label,
                        const Links &links, const std::string &macro = "") {
  J none = J::object();
  const J &r = row ? *row : none;
  const J &p = plan ? *plan : none;
  std::string product = truthy(jget(r, "Product")) ? py_str(r["Product"]) : py_str(jget(p, "product"));
  std::string name = truthy(jget(r, "Name")) ? py_str(r["Name"]) : truthy(jget(p, "name")) ? py_str(p["name"]) : "";
  const J &price_now = jget(r, "Price");
  auto score = num(jget(r, "Score"));
  const J &rating = jget(r, "Rating");
  std::string status, todo;
  if(plan) { auto a = action(*plan, num(price_now)); status = a.first; todo = a.second; }
  std::vector<std::string> facts = {"Price " + price(price_now)};
  if(row) for(auto &f : model.facts(*row)) facts.push_back(f);
  else facts.push_back("not analyzed this run");
  std::string head_rank = rank.is_string() && rank.get<std::string>().empty() ? "" : "<span class=\"osa-dt-rank\">" + escj(rank) + "</span>";
  std::string score_html = score ? "<span class=\"osa-dt-score\" title=\"" + esc(model.score_help) + "\"><small>" + esc(label) + "</small> " + fixed(*score, 0) + "</span>" : "";
  std::string badges = (plan ? badge(J(status), std::optional<std::string>(status_badge(status))) : "") +
                       (truthy(rating) ? badge(rating, std::optional<std::string>(rating_badge(py_str(rating)))) : "");
  std::string body;
  if(plan) {
    body = "<p class=\"osa-hp-now\"><b>Now:</b> " + esc(todo) + "</p>" + plan_grid(*plan) + times_html(*plan) + warn_html(values((*plan)["warnings"]), "Sell warnings") +
           history_html(*plan);
  } else {
    std::string why = truthy(jget(r, "No_Plan")) ? py_str(r["No_Plan"]) : "rated " + py_str(rating) + ": no entry plan";
    std::vector<J> ws;
    for(auto &w : warnings_now) ws.push_back(J{{"code", w.code}, {"level", w.level}, {"text", w.text}, {"time", w.time ? J(iso(*w.time)) : J()},
                                               {"price", w.price ? J(*w.price) : J()}, {"since", w.time ? J(iso(*w.time)) : J()}});
    body = "<p class=\"osa-hp-now\"><b>No entry plan:</b> " + esc(why) + "</p>" + warn_html(ws, "If you hold it");
  }
  std::string reasons = truthy(jget(r, "Reasons")) ? py_str(r["Reasons"]) : truthy(jget(p, "reasons")) ? py_str(p["reasons"]) : "";
  std::string more;
  if(links) for(auto &l : links(product)) more += "<a href=\"" + esc(l.second) + "\">" + esc(l.first) + "</a> ";
  if(!more.empty()) more = "<p class=\"osa-small osa-hp-links\">" + more + "</p>";
  std::string fj;
  for(size_t i = 0; i < facts.size(); i++) fj += (i ? " &middot; " : "") + facts[i];
  return "<div class=\"osa-card osa-dt osa-hp\" id=\"osa-hp-" + esc(product) + "\">\n<div class=\"osa-dt-head\">" + head_rank + "<h3>" + esc(product) +
         "</h3><span class=\"osa-muted osa-dt-company\">" + esc(name) + "</span>\n" + score_html + "</div>\n<div class=\"osa-badges\">" + badges +
         "</div>\n<p class=\"osa-small\">" + fj + "</p>\n" + macro_html(macro) + body + "\n" + (reasons.empty() ? "" : "<p class=\"osa-small osa-why\">" + esc(reasons) + "</p>") +
         "\n" + more + "</div>";
}

inline J worst_warning(const J &plan) {
  J best;
  int br = -1;
  for(auto &w : values(plan["warnings"])) if(level_rank(sv(w, "level")) > br) { br = level_rank(sv(w, "level")); best = w; }
  return best;
}

inline std::vector<J> summary_rows(const std::vector<Item> &items, int start = 1) {
  std::vector<J> out;
  int i = start;
  for(auto &it : items) {
    J none = J::object();
    const J &r = it.first ? *it.first : none;
    std::string product = truthy(jget(r, "Product")) ? py_str(r["Product"]) : py_str((*it.second)["product"]);
    J rec = J::object();
    rec["Rank"] = i++; rec["Product"] = product; rec["href"] = "#osa-hp-" + product; rec["Score"] = jget(r, "Score"); rec["Price"] = jget(r, "Price");
    if(it.second) {
      const J &plan = *it.second;
      rec["Status"] = action(plan, num(rec["Price"])).first;
      const J &first = plan["targets"][0];
      J worst = worst_warning(plan);
      rec["Entry_Zone"] = gfmt(plan["entry_low"].get<double>()) + " - " + gfmt(plan["entry_high"].get<double>());
      rec["Entry_By"] = sv(plan, "status") == "WAITING" ? fmt_time(plan["entry_by"]).substr(4) : std::string("bought");
      rec["Stop"] = plan["current_stop"]; rec["Sell_1"] = first["price"];
      rec["Sell_1_ETA"] = truthy(first["hit"]) ? std::string("reached") : fmt_time(first["eta"], true).substr(4);
      rec["Warning"] = worst.is_null() ? std::string("") : sv(worst, "level") + ": " + sv(worst, "text");
    } else {
      rec["Status"] = jget(r, "Rating");
      rec["Warning"] = truthy(jget(r, "No_Plan")) ? r["No_Plan"] : J("");
    }
    out.push_back(rec);
  }
  return out;
}

inline std::string closed_table(const J &closed, const std::string &id, size_t limit = 60) {
  std::vector<J> rows;
  for(size_t i = 0; i < closed.size() && i < limit; i++) {
    J r = closed[i];
    r["issued_text"] = fmt_time(closed[i]["issued"]).substr(4);
    r["closed_text"] = fmt_time(closed[i]["closed"]).substr(4);
    rows.push_back(r);
  }
  return sortable_table(id, closed_columns(), rows, "closed_text", true, true, "No closed plans yet.");
}

inline std::string scoreboard(const J &closed) {
  std::vector<double> res;
  for(auto &p : closed) if(jget(p, "result_pct").is_number()) res.push_back(p["result_pct"].get<double>());
  if(res.empty()) return "";
  long wins = 0;
  for(double x : res) if(x > 0) wins++;
  double avg = py_sum(res) / (double)res.size();
  return "<div class=\"osa-stats\">" + badge(std::to_string(res.size()) + " bought and closed", "") + badge(std::to_string(wins) + " wins", "osa-buy") +
         badge(std::to_string((long)res.size() - wins) + " losses", "osa-sell") + badge("average " + pctf(avg, 1, true), avg > 0 ? "osa-buy" : "osa-sell") + "</div>";
}

inline std::string render_top(Model &m, const std::vector<Item> &picks, const std::vector<Item> &still, const J &closed, const std::vector<const J *> &rows_sorted_in,
                              size_t rows_count, const std::vector<std::pair<std::string, std::string>> &failed, const std::string &generated, const J &ctx,
                              const Links &links, const std::string &macro = "") {
  std::string cards, still_cards;
  int i = 1;
  for(auto &it : picks) cards += card(J(i++), it.first, it.second, m, {}, m.card_label, links, macro);
  for(auto &it : still) still_cards += card(J(""), it.first, it.second, m, {}, m.card_label, links, macro);
  std::set<std::string> top;
  for(auto &it : picks) top.insert(it.first ? py_str((*it.first)["Product"]) : py_str(jget(*it.second, "product")));
  std::vector<J> all_rows;
  for(auto *r : rows_sorted_in) {
    J x = J::object();
    for(auto it = r->begin(); it != r->end(); ++it) if(it.key().empty() || it.key()[0] != '_') x[it.key()] = it.value();
    std::string pr = py_str((*r)["Product"]);
    x["href"] = top.count(pr) ? J("#osa-hp-" + pr) : J();
    all_rows.push_back(x);
  }
  std::string failed_note;
  if(!failed.empty()) {
    std::string listed;
    for(size_t k = 0; k < failed.size() && k < 30; k++) listed += (k ? ", " : "") + failed[k].first + " (" + failed[k].second + ")";
    failed_note = "<p class=\"osa-small\">Not analyzed: " + esc(listed) + (failed.size() > 30 ? " ..." : "") + "</p>";
  }
  std::string still_html;
  if(!still.empty())
    still_html = "<h2 style=\"margin-top:22px\">Still open from earlier lists</h2><p class=\"osa-sub\">Plans that were bought while the stock was in the top 10. "
                 "They stay here, with their sell points and warnings, until they close.</p><div class=\"osa-dt-grid osa-hp-grid\">" + still_cards + "</div>";
  std::string body = crumbs({{m.title, ""}}) + "\n<h1>" + esc(m.title) + "</h1>\n" + m.intro_html() + "\n<p class=\"osa-runinfo\">Updated " + esc(generated) +
    " ET &middot; " + std::to_string(rows_count) + " stocks analyzed &middot; times are US Eastern</p>\n" + m.market_html(ctx) + "\n<h2 style=\"margin-top:22px\">Top " +
    std::to_string(picks.empty() ? 10 : picks.size()) + " " + esc(m.noun) + "</h2>\n" +
    sortable_table("osa-" + m.key + "-top", summary_columns(), summary_rows(picks), "Rank", false, false, "No stock scored high enough for a plan this run.") +
    "\n<div class=\"osa-dt-grid osa-hp-grid\">" + cards + "</div>\n" + still_html + "\n<h2 style=\"margin-top:22px\">Closed plans</h2>\n" + scoreboard(closed) + "\n" +
    closed_table(closed, "osa-" + m.key + "-closed") + "\n<h2 style=\"margin-top:22px\">Every analyzed stock</h2>\n" +
    sortable_table("osa-" + m.key + "-all", m.table_columns, all_rows, "Score", true, true, "No tickers.", {"Reasons", "Why"}) + "\n" + failed_note + "\n" +
    m.notes_html() + "\n" + TABLE_SCRIPT;
  return fragment(m.key, body, m.product, m.product_long);
}

struct WatchList { std::string user, stem, name; std::vector<std::string> products, bad; };

inline std::string render_watchlist(Model &m, const WatchList &wl, const std::map<std::string, J> &rows, const J &book,
                                    const std::map<std::string, std::string> &failed, const std::string &generated, const J &ctx, Ts now, const Links &links,
                                    const std::string &macro = "") {
  std::vector<Item> items;
  for(auto &p : wl.products) {
    auto it = rows.find(p);
    const J *row = it == rows.end() ? nullptr : &it->second;
    const J *plan = book["active"].contains(p) ? &book["active"][p] : nullptr;
    items.push_back({row, plan});
  }
  auto key = [](const Item &x) {
    auto s = x.first ? num(jget(*x.first, "Score")) : std::nullopt;
    double sc = (s && *s) ? *s : -1;
    std::string pr = x.first && truthy(jget(*x.first, "Product")) ? py_str((*x.first)["Product"]) : x.second && truthy(jget(*x.second, "product")) ? py_str((*x.second)["product"]) : "";
    return std::make_pair(-sc, pr);
  };
  std::stable_sort(items.begin(), items.end(), [&](const Item &a, const Item &b) { return key(a) < key(b); });
  std::string cards;
  int i = 0;
  for(auto &x : items) {
    i++;
    if(!x.first && !x.second) continue;
    std::vector<Warning> nw = (x.second || !x.first) ? std::vector<Warning>() : m.warnings(*x.first, nullptr, ctx, now);
    cards += card(J(i), x.first, x.second, m, nw, m.card_label, links, macro);
  }
  std::vector<std::string> missing;
  for(auto &p : wl.products) if(!rows.count(p) && !book["active"].contains(p)) missing.push_back(p);
  std::string missing_note;
  if(!missing.empty()) {
    std::string listed;
    for(size_t k = 0; k < missing.size(); k++) { auto f = failed.find(missing[k]); listed += (k ? ", " : "") + missing[k] + " (" + (f == failed.end() ? "no data" : f->second) + ")"; }
    missing_note = "<p class=\"osa-note\">No analysis for " + esc(listed) + ". Check the ticker symbols and that the stock has enough price history.</p>";
  }
  std::vector<Item> present;
  for(auto &x : items) if(x.first || x.second) present.push_back(x);
  std::string top_page = "../../../../screeners/" + m.key + "/reports/" + m.key + "_top10.html";
  std::string body = crumbs({{m.title, top_page}, {wl.user + " watch lists", ""}, {wl.name, ""}}) + "\n<h1>" + esc(wl.name) + ": " + esc(m.title) + "</h1>\n"
    "<p class=\"osa-sub\">" + esc(m.watchlist_text) + " Watch list <b>" + esc(wl.stem) + "</b> of <b>" + esc(wl.user) + "</b>, " + std::to_string(wl.products.size()) +
    " stocks.</p>\n<p class=\"osa-runinfo\">Updated " + esc(generated) + " ET &middot; times are US Eastern</p>\n" + m.market_html(ctx) + "\n" +
    sortable_table("osa-" + m.key + "-wl", summary_columns(), summary_rows(present), "Rank", false, false) + "\n" + missing_note + "\n"
    "<div class=\"osa-dt-grid osa-hp-grid\">" + cards + "</div>\n<h2 style=\"margin-top:22px\">Closed plans</h2>\n" + scoreboard(book["closed"]) + "\n" +
    closed_table(book["closed"], "osa-" + m.key + "-wl-closed") + "\n" + m.notes_html() + "\n" + TABLE_SCRIPT;
  return fragment(m.key + "-watchlist", body, m.product, m.product_long);
}

// ---- public.py: the open website's top 10 (OSA's own values only)
namespace pub {

inline bool enabled() {
  const char *v = std::getenv("OSA_PUBLIC_FRAGMENTS");
  std::string s = v ? v : "on";
  size_t a = s.find_first_not_of(" \t\r\n"), b = s.find_last_not_of(" \t\r\n");
  s = a == std::string::npos ? "" : s.substr(a, b - a + 1);
  for(auto &c : s) c = (char)std::tolower((unsigned char)c);
  return !(s == "off" || s == "0" || s == "no" || s == "false");
}
inline std::string clean(const J &t) {
  static const std::regex NUMBER(R"(\d+\.\d|\$\s*\d|\d{3,})");
  std::string s = truthy(t) ? py_str(t) : "";
  return std::regex_search(s, NUMBER) ? "" : s;
}
inline std::string rel(const J &v, double base) { auto x = num(v); return (!x || !base) ? "&ndash;" : pctf(*x / base - 1, 1, true); }

inline std::string plan_grid(const J &plan) {
  double top = plan["entry_high"].get<double>();
  std::string adds, sells;
  for(auto &a : plan["adds"])
    adds += "<li><b>" + escj(a["label"]) + ": buy " + pctf(a["weight"].get<double>(), 0) + "</b> " + rel(a["price"], top) + (truthy(a["filled"]) ? " <span class=\"osa-hp-hit\">bought</span>" : "") + "</li>";
  for(auto &t : plan["targets"]) {
    std::string w = truthy(t["hit"]) ? "reached " + fmt_time(t["hit"]) : "around " + fmt_time(t["eta"]);
    sells += "<li><b>" + escj(t["label"]) + ": sell " + pctf(t["part"].get<double>(), 0) + " of the holding</b> " + rel(t["price"], top) + "<span class=\"osa-hp-eta\">" + esc(w) + "</span></li>";
  }
  bool bought = false;
  for(auto &e : plan["events"]) if(sv(e, "kind") == "buy") bought = true;
  std::string entry = bought ? "<span>Bought</span>" : "<span>Buy by</span><em>" + esc(fmt_time(plan["entry_by"])) + "</em>";
  std::string stop_note = sv(plan, "stop_rule") == "weekly_close" ? "weekly close" : "any trade";
  std::string raised = plan["current_stop"].get<double>() > plan["stop"].get<double>() + 1e-12 ? " (raised to break-even)" : "";
  return "<div class=\"osa-dt-plan osa-hp-plan\">\n<div class=\"osa-dt-buy\"><span>Entry: buy " + pctf(plan["entry_weight"].get<double>(), 0) + "</span><b>zone " +
         rel(plan["entry_low"], top) + " to the top</b>\n" + entry + "</div>\n<div class=\"osa-dt-stop\"><span>Stop (" + stop_note + ")" + raised + "</span><b>" +
         rel(plan["current_stop"], top) + "</b></div>\n<div class=\"osa-hp-adds\"><span>Average down (only before " + escj(plan["targets"][0]["label"]) + ")</span><ol>" +
         adds + "</ol></div>\n<div class=\"osa-dt-sell\"><span>Sell points</span><ol>" + sells + "</ol></div>\n</div>";
}
inline std::string times_html(const J &plan) {
  std::string items = "<li><span>Issued</span> " + esc(fmt_time(plan["issued"])) + "</li>";
  if(truthy(jget(plan, "time_stop"))) items += "<li><span>Time stop</span> " + esc(fmt_time(plan["time_stop"])) + "</li>";
  items += "<li><span>Max hold</span> sell what is left by " + esc(fmt_time(plan["max_hold"])) + "</li>";
  if(truthy(jget(plan, "reviews"))) {
    std::string r; bool first = true;
    for(auto &t : plan["reviews"]) { r += (first ? "" : ", ") + esc(fmt_time(t, true)); first = false; }
    items += "<li><span>Reviews</span> " + r + "</li>";
  }
  return "<ul class=\"osa-hp-times\">" + items + "</ul>";
}
inline std::string warn_html(const std::vector<J> &items) {
  std::string lis;
  for(auto &w : by_level(items)) {
    std::string text = clean(jget(w, "text"));
    std::string lv = sv(w, "level");
    if(text.empty()) text = lv == "SELL" ? "Time to sell." : lv == "TRIM" ? "Time to trim." : "Watch it.";
    std::string since = truthy(jget(w, "since")) ? " <span class=\"osa-muted\">since " + esc(fmt_time(w["since"])) + "</span>" : "";
    lis += "<li>" + badge(J(lv), std::optional<std::string>(level_badge(lv))) + " " + esc(text) + since + "</li>";
  }
  return lis.empty() ? "" : "<div class=\"osa-dt-warn osa-hp-warn\"><b>Sell warnings</b><ul>" + lis + "</ul></div>";
}
inline std::string card(const J &rank, const J *row, const J *plan, Model &m) {
  J none = J::object();
  const J &r = row ? *row : none;
  const J &p = plan ? *plan : none;
  std::string product = truthy(jget(r, "Product")) ? py_str(r["Product"]) : py_str(jget(p, "product"));
  std::string name = truthy(jget(r, "Name")) ? py_str(r["Name"]) : truthy(jget(p, "name")) ? py_str(p["name"]) : "";
  auto score = num(jget(r, "Score"));
  const J &rating = jget(r, "Rating");
  std::string status, todo;
  if(plan) { auto a = action(*plan, num(jget(r, "Price"))); status = a.first; todo = a.second; }
  std::string badges = (plan ? badge(J(status), std::optional<std::string>(status_badge(status))) : "") +
                       (truthy(rating) ? badge(rating, std::optional<std::string>(rating_badge(py_str(rating)))) : "");
  std::string score_html = score ? "<span class=\"osa-dt-score\" title=\"" + esc(m.score_help) + "\"><small>" + esc(m.card_label) + "</small> " + fixed(*score, 0) + "</span>" : "";
  std::string head_rank = rank.is_string() && rank.get<std::string>().empty() ? "" : "<span class=\"osa-dt-rank\">" + escj(rank) + "</span>";
  std::string body;
  if(plan) {
    std::string now = clean(J(todo));
    body = (now.empty() ? "" : "<p class=\"osa-hp-now\"><b>Now:</b> " + esc(now) + "</p>") + plan_grid(*plan) + times_html(*plan) + warn_html(values((*plan)["warnings"]));
  } else body = "<p class=\"osa-hp-now\"><b>No entry plan</b> (rated " + esc(truthy(rating) ? py_str(rating) : "n/a") + ")</p>";
  return "<div class=\"osa-card osa-dt osa-hp\" id=\"osa-hp-" + esc(product) + "\">\n<div class=\"osa-dt-head\">" + head_rank + "<h3>" + esc(product) +
         "</h3><span class=\"osa-muted osa-dt-company\">" + esc(name) + "</span>\n" + score_html + "</div>\n<div class=\"osa-badges\">" + badges + "</div>\n" + body + "</div>";
}
inline std::vector<J> summary_rows(const std::vector<Item> &items) {
  std::vector<J> out;
  int i = 1;
  for(auto &it : items) {
    J none = J::object();
    const J &r = it.first ? *it.first : none;
    std::string product = truthy(jget(r, "Product")) ? py_str(r["Product"]) : py_str((*it.second)["product"]);
    J rec = J::object();
    rec["Rank"] = i++; rec["Product"] = product; rec["href"] = "#osa-hp-" + product; rec["Score"] = fnum_j(jget(r, "Score"));
    if(it.second) {
      const J &plan = *it.second;
      double top = plan["entry_high"].get<double>();
      const J &first = plan["targets"][0];
      auto ws = by_level(values(plan["warnings"]));
      rec["Status"] = action(plan, num(jget(r, "Price"))).first;
      rec["Zone"] = rel(plan["entry_low"], top) + " to the top";
      rec["Entry_By"] = sv(plan, "status") == "WAITING" ? fmt_time(plan["entry_by"]).substr(4) : std::string("bought");
      rec["Stop"] = rel(plan["current_stop"], top); rec["Sell_1"] = rel(first["price"], top);
      rec["Sell_1_ETA"] = truthy(first["hit"]) ? std::string("reached") : fmt_time(first["eta"], true).substr(4);
      if(ws.empty()) rec["Warning"] = "";
      else { std::string c = clean(jget(ws[0], "text")); rec["Warning"] = sv(ws[0], "level") + ": " + (c.empty() ? "see the card" : c); }
    } else {
      rec["Status"] = jget(r, "Rating");
      rec["Warning"] = clean(jget(r, "No_Plan"));
    }
    out.push_back(rec);
  }
  return out;
}
inline std::string render_top(Model &m, const std::vector<Item> &picks, const std::vector<Item> &still, const J &closed, const std::string &generated,
                              const std::vector<const J *> &rows_in, size_t rows_count) {
  static const std::vector<Col3> SUMMARY = {{"Rank", "#", "int"}, {"Product", "Ticker", "ticker"}, {"Score", "Score", "score"}, {"Status", "Now", "badge"},
    {"Zone", "Entry zone", "text"}, {"Entry_By", "Buy by (ET)", "text"}, {"Stop", "Stop", "text"}, {"Sell_1", "Sell 1", "text"},
    {"Sell_1_ETA", "Sell 1 around", "text"}, {"Warning", "Warning", "wrap"}};
  static const std::vector<Col3> ANALYZED = {{"Product", "Ticker", "ticker"}, {"Score", "Score", "score"}, {"Rating", "Rating", "badge"}, {"Top10", "In the top 10", "text"}};
  std::string cards, still_cards;
  int i = 1;
  for(auto &it : picks) cards += card(J(i++), it.first, it.second, m);
  for(auto &it : still) still_cards += card(J(""), it.first, it.second, m);
  std::vector<J> closed_rows;
  for(size_t k = 0; k < closed.size() && k < 60; k++) {
    const J &p = closed[k];
    closed_rows.push_back(J{{"product", p["product"]}, {"issued_text", fmt_time(p["issued"]).substr(4)}, {"closed_text", fmt_time(p["closed"]).substr(4)},
                            {"status", jget(p, "status")}, {"result_pct", jget(p, "result_pct")}, {"close_reason", clean(jget(p, "close_reason"))}});
  }
  std::set<std::string> top;
  for(auto &it : picks) top.insert(it.first && truthy(jget(*it.first, "Product")) ? py_str((*it.first)["Product"]) : py_str(jget(*it.second, "product")));
  // sorted by (-(num(Score) or 0), str(Product))
  std::vector<const J *> analyzed = rows_in;
  std::stable_sort(analyzed.begin(), analyzed.end(), [](const J *a, const J *b) {
    auto sa = num(jget(*a, "Score")), sb = num(jget(*b, "Score"));
    double x = -(sa && *sa ? *sa : 0), y = -(sb && *sb ? *sb : 0);
    if(x != y) return x < y;
    return py_str(jget(*a, "Product")) < py_str(jget(*b, "Product"));
  });
  std::vector<J> all_rows;
  for(auto *r : analyzed)
    all_rows.push_back(J{{"Product", jget(*r, "Product")}, {"Score", fnum_j(jget(*r, "Score"))}, {"Rating", jget(*r, "Rating")},
                         {"Top10", top.count(py_str(jget(*r, "Product"))) ? "yes" : ""}});
  std::string still_html = still.empty() ? "" : "<h2 style=\"margin-top:22px\">Still open from earlier lists</h2><p class=\"osa-sub\">Plans that were bought while the stock was in the top 10. "
    "They stay here, with their sell points and warnings, until they close.</p><div class=\"osa-dt-grid osa-hp-grid\">" + still_cards + "</div>";
  std::string body = crumbs({{m.title, ""}}) + "\n<h1>" + esc(m.title) + "</h1>\n" + m.intro_html() + "\n"
    "<p class=\"osa-sub\">Each plan's levels are shown as percentages from the top of its entry zone, with its dates. Prices\n"
    "and charts are not shown here. Education and research only, not financial advice.</p>\n<p class=\"osa-runinfo\">Updated " + esc(generated) + " ET &middot; " +
    std::to_string(rows_count) + " stocks analyzed &middot; times are US Eastern</p>\n<h2 style=\"margin-top:22px\">Top " + std::to_string(picks.empty() ? 10 : picks.size()) +
    " " + esc(m.noun) + "</h2>\n" + sortable_table("osa-" + m.key + "-top", SUMMARY, summary_rows(picks), "Rank", false, false, "No stock scored high enough for a plan this run.") +
    "\n<div class=\"osa-dt-grid osa-hp-grid\">" + cards + "</div>\n" + still_html + "\n<h2 style=\"margin-top:22px\">Closed plans</h2>\n" + scoreboard(closed) + "\n" +
    sortable_table("osa-" + m.key + "-closed", closed_columns(), closed_rows, "closed_text", true, true, "No closed plans yet.") +
    "\n<h2 style=\"margin-top:22px\">Every analyzed stock</h2>\n" + sortable_table("osa-" + m.key + "-all", ANALYZED, all_rows, "Score") + "\n" + m.notes_html() + "\n" + TABLE_SCRIPT;
  return fragment(m.key, body, m.product, m.product_long);
}

}  // namespace pub

}  // namespace hold

#endif
