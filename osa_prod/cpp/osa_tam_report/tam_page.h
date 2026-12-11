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

// tam_page.h: the per-ticker OSA TAM report (report_ticker.py render_ticker_page) and indicators.latest_readings.
//
// NOTICE: Rules based estimate from public market data. It is not financial advice.

#ifndef OSA_TAM_PAGE_H
#define OSA_TAM_PAGE_H

#include "tam_watchlist.h"
#include "tam_write.h"

namespace tam {

// Python truthiness of r.get(k) (NaN is true)
inline bool truthy_s(const J &r, const char *k) {
  if(!r.contains(k)) return false;
  const J &v = r[k];
  if(v.is_null()) return false;
  if(v.is_boolean()) return v.get<bool>();
  if(v.is_number()) { double x = v.get<double>(); return x != 0 || std::isnan(x); }
  if(v.is_string()) return !v.get_ref<const std::string &>().empty();
  return true;
}

inline std::string one(double v) { return v != v ? "-" : fixed(v, 2); }
inline std::string pair2(double a, double b) { return one(a) + " / " + one(b); }

struct Reading { std::string indicator, value, meaning, vote; };

inline std::vector<Reading> latest_readings(const Bars &b, const Analysis &a) {
  size_t L = b.size() - 1;
  auto label = [](int v) { return v == 1 ? "Bullish" : v == -1 ? "Bearish" : "Neutral"; };
  std::vector<Reading> out = {
      {"Parabolic SAR", one(a.psar[L]), a.sar_trend[L] == 1 ? "below price" : "above price", label(a.vote_sar[L])},
      {"MACD (12, 26, 9)", pair2(a.macd[L], a.macd_signal[L]), "MACD / signal", label(a.vote_macd[L])},
      {"SMA 50 / SMA 200", pair2(a.sma50[L], a.sma200[L]), "golden / death cross state", label(a.vote_sma[L])},
      {"EMA 9 / EMA 20", pair2(a.ema9[L], a.ema20[L]), "short term momentum", label(a.vote_ema[L])},
      {"VWAP", one(a.vwap[L]), "close vs VWAP", label(a.vote_vwap[L])},
      {"RSI 14", one(a.rsi[L]), "above / below 50", label(a.vote_rsi[L])},
      {"+DI / -DI", pair2(a.plus_di[L], a.minus_di[L]), "directional movement", label(a.vote_di[L])}};
  double adx = a.adx[L];
  out.push_back({"ADX 14", one(adx), "trend strength", (adx == adx && adx >= 20) ? "Trending" : "Weak"});
  return out;
}

inline std::string risk_class(const std::string &r) { return r == "High" ? "osa-sell" : r == "Moderate" ? "osa-warn" : ""; }
inline std::string bias_class(const std::string &b) { return b == "Bullish" ? "osa-buy" : b == "Bearish" ? "osa-sell" : ""; }
inline std::string sget(const J &r, const char *k, const std::string &dflt = "") {
  if(!r.contains(k)) return dflt;
  const J &v = r[k];
  return v.is_null() ? "None" : py_str(v);
}
// r.get(k, '') through esc: None -> ''
inline std::string eget(const J &r, const char *k, const std::string &dflt = "") {
  if(!r.contains(k)) return esc(dflt);
  return escv(r[k]);
}

inline std::string targets_table(const J &r) {
  const J &close = jget(r, "Close");
  std::string trend = sget(r, "Trend", "None");
  std::string buy_note = trend == "Bullish" ? "buy the dip" : trend == "Bearish" ? "buy on the down trend / cover shorts" : "range low";
  std::string sell_note = trend == "Bullish" ? "sell into the up trend" : trend == "Bearish" ? "sell the rally" : "range high";
  struct Row { std::string cls, name; J v; std::string note; };
  std::vector<Row> rows;
  for(int i = 1; i <= 3; i++) { std::string k = "Sell_Target_" + std::to_string(i); const J &v = jget(r, k.c_str()); if(num(v)) rows.push_back({"osa-sell", "Sell target " + std::to_string(i), v, i == 1 ? sell_note : ""}); }
  for(int i = 1; i <= 3; i++) { std::string k = "Buy_Target_" + std::to_string(i); const J &v = jget(r, k.c_str()); if(num(v)) rows.push_back({"osa-buy", "Buy target " + std::to_string(i), v, i == 1 ? buy_note : ""}); }
  if(num(jget(r, "Stop"))) rows.push_back({"", "Stop", jget(r, "Stop"), "exit if crossed"});
  for(int i = 1; i <= 2; i++) { std::string k = "Squeeze_Target_" + std::to_string(i); const J &v = jget(r, k.c_str()); if(num(v)) rows.push_back({"osa-warn", "Squeeze target " + std::to_string(i), v, "if a squeeze develops"}); }
  if(num(jget(r, "Projected_Price_At_End"))) rows.push_back({"", "Projected at trend end", jget(r, "Projected_Price_At_End"), eget(r, "Expected_End")});
  std::stable_sort(rows.begin(), rows.end(), [](const Row &a, const Row &b) { return -*num(a.v) < -*num(b.v); });
  std::string body;
  for(auto &x : rows)
    body += "<tr><td>" + badge(x.name, x.cls) + (x.note.empty() ? "" : "<div class=osa-small>" + x.note + "</div>") + "</td><td class=\"osa-num\">" +
            money(x.v) + "</td><td class=\"osa-num\">" + pct_from(x.v, close) + "</td></tr>";
  return "<table class=\"osa-targets\"><thead><tr><th>Level</th><th class=\"osa-num\">Price</th><th class=\"osa-num\">vs close</th></tr></thead><tbody>" +
         body + "</tbody></table>";
}

inline std::string projection(const J &r) {
  auto remaining = num(jget(r, "Expected_Remaining_Bars"));
  auto adx_change = num(jget(r, "ADX_Change_5_Bars"));
  std::string strength = !adx_change ? "&ndash;" : (*adx_change > 0 ? "strengthening" : "weakening");
  std::string duration;
  if(!remaining)
    duration = "Not enough comparable past " + esc(lower(sget(r, "Trend"))) + " runs to project (" + whole(jget(r, "Comparable_Runs")) + " of " +
               whole(jget(r, "Past_Runs")) + " lasted this long)";
  else duration = "About " + fixed(*remaining, 0) + " more bars, to around " + eget(r, "Expected_End");
  std::string trend = sget(r, "Trend");
  std::string end = jget(r, "Expected_End").is_string() && !jget(r, "Expected_End").get<std::string>().empty() ? escv(jget(r, "Expected_End")) : esc("-");
  return "<dl class=\"osa-kv\">\n<dt>Trend</dt><dd>" + badge(trend, trend_class(trend)) + "</dd>\n<dt>Running for</dt><dd>" + whole(jget(r, "Trend_Age_Bars")) +
         " bars</dd>\n<dt>Expected to continue</dt><dd>" + (!remaining ? std::string("&ndash;") : fixed(*remaining, 0) + " more bars") +
         "</dd>\n<dt>Expected end</dt><dd>" + end + "</dd>\n<dt>Chance of lasting " + whole(jget(r, "Horizon_Bars")) + "+ more bars</dt><dd>" +
         pct(jget(r, "Prob_Continue"), 0) + "</dd>\n<dt>Past / comparable runs</dt><dd>" + whole(jget(r, "Past_Runs")) + " / " + whole(jget(r, "Comparable_Runs")) +
         "</dd>\n<dt>Median run length</dt><dd>" + whole(jget(r, "Median_Run_Bars")) + " bars</dd>\n<dt>Confidence</dt><dd>" + eget(r, "Confidence") +
         "</dd>\n<dt>ADX 14</dt><dd>" + money(jget(r, "ADX_14")) + " (" + strength + ")</dd>\n</dl><p class=\"osa-note\">" + duration +
         ". Projected from this stock's own past trends of the same kind.</p>";
}

inline std::string indicators_card(const std::vector<Reading> &readings, const J &r) {
  std::string rows;
  for(auto &x : readings) {
    std::string cls = x.vote == "Bullish" || x.vote == "Trending" ? "osa-buy" : x.vote == "Bearish" ? "osa-sell" : "";
    rows += "<tr><td>" + esc(x.indicator) + "</td><td class='osa-num'>" + esc(x.value) + "</td><td>" + badge(x.vote, cls) + "</td></tr>";
  }
  auto score = num(jget(r, "Score"));
  char b[32] = "";
  if(score) snprintf(b, sizeof b, "%+.0f", *score);
  return "<table><thead><tr><th>Indicator</th><th class='osa-num'>Value</th><th>Vote</th></tr></thead><tbody>" + rows +
         "</tbody></table><p class='osa-note'>Trend score " + std::string(b) + " of 7 (sum of the indicator votes). ADX below the threshold means sideways.</p>";
}

inline std::string options_card(const J &r) {
  std::string bias = r.contains("Options_Bias") && !r["Options_Bias"].is_null() ? py_str(r["Options_Bias"]) : "Unavailable";
  if(bias == "Unavailable") return "<p class=\"osa-muted\">No options data available for this ticker.</p>";
  auto close = num(jget(r, "Close")), move = num(jget(r, "Implied_Move"));
  std::string move_text = (!move || !close) ? "&ndash;"
      : "&plusmn;" + commas(fixed(*move, 2)) + " (" + commas(fixed(*close - *move, 2)) + " to " + commas(fixed(*close + *move, 2)) + ") by " + escv(jget(r, "Implied_Move_Expiration"));
  std::string note = truthy_s(r, "Options_Note") ? "<p class=\"osa-note\">" + escv(r["Options_Note"]) + "</p>" : "";
  return "<dl class=\"osa-kv\">\n<dt>Options bias</dt><dd>" + badge(bias, bias_class(bias)) + "</dd>\n<dt>Confirmation</dt><dd>" + eget(r, "Options_Confirmation") +
         "</dd>\n<dt>Put / call volume ratio</dt><dd>" + money(jget(r, "Put_Call_Volume_Ratio")) + "</dd>\n<dt>Put / call open interest</dt><dd>" +
         money(jget(r, "Put_Call_OI_Ratio")) + "</dd>\n<dt>Call volume / open interest</dt><dd>" + whole(jget(r, "Call_Volume")) + " / " +
         whole(jget(r, "Call_Open_Interest")) + "</dd>\n<dt>Put volume / open interest</dt><dd>" + whole(jget(r, "Put_Volume")) + " / " +
         whole(jget(r, "Put_Open_Interest")) + "</dd>\n<dt>Unusual call / put volume</dt><dd>" + whole(jget(r, "Unusual_Call_Volume")) + " / " +
         whole(jget(r, "Unusual_Put_Volume")) + "</dd>\n<dt>ATM implied volatility</dt><dd>" + pct(jget(r, "ATM_Implied_Volatility"), 0) +
         "</dd>\n<dt>Implied move</dt><dd>" + move_text + "</dd>\n</dl>" + note;
}

inline std::string checks_list(const J &text) {
  std::string t = text.is_null() ? "" : py_str(text);                // str(text or ''): NaN is 'nan'
  if(text.is_string() && text.get<std::string>().empty()) t = "";
  std::vector<std::string> items;
  size_t s = 0;
  while(true) { size_t p = t.find("; ", s); std::string part = t.substr(s, p == std::string::npos ? std::string::npos : p - s); if(!part.empty()) items.push_back(part); if(p == std::string::npos) break; s = p + 2; }
  if(items.empty()) return "<p class=\"osa-muted\">No checks passed.</p>";
  std::string out = "<ul class=\"osa-checks\">";
  for(auto &c : items) if(!std::regex_search(c, hold::public_banned())) out += "<li>" + esc(c) + "</li>";
  return out + "</ul>";
}

inline std::string gamma_card(const J &r) {
  std::string risk = r.contains("Gamma_Squeeze_Risk") && !r["Gamma_Squeeze_Risk"].is_null() ? py_str(r["Gamma_Squeeze_Risk"]) : "Unavailable";
  if(risk == "Unavailable") return "<p class=\"osa-muted\">No option chain available, so gamma squeeze risk cannot be measured.</p>";
  return "<dl class=\"osa-kv\">\n<dt>Gamma squeeze risk</dt><dd>" + badge(risk, risk_class(risk)) + "</dd>\n<dt>Score</dt><dd>" +
         meter(jget(r, "Gamma_Squeeze_Score"), 5, "Gamma squeeze score") + "</dd>\n<dt>Call wall</dt><dd>" + money(jget(r, "Call_Wall")) + " " +
         pct_from(jget(r, "Call_Wall"), jget(r, "Close")) + "</dd>\n<dt>Put wall</dt><dd>" + money(jget(r, "Put_Wall")) + " " +
         pct_from(jget(r, "Put_Wall"), jget(r, "Close")) + "</dd>\n<dt>Gamma concentration</dt><dd>" + eget(r, "Gamma_Concentration") + " (" +
         pct(jget(r, "Call_Gamma_Share"), 0) + " calls)</dd>\n<dt>Net gamma exposure</dt><dd>$" + whole(jget(r, "Net_GEX")) + " per 1% move</dd>\n</dl>" +
         checks_list(jget(r, "Gamma_Checks_Passed"));
}

inline std::string short_card(const J &r) {
  std::string risk = r.contains("Short_Squeeze_Risk") && !r["Short_Squeeze_Risk"].is_null() ? py_str(r["Short_Squeeze_Risk"]) : "Unavailable";
  if(risk == "Unavailable") return "<p class=\"osa-muted\">No short interest data available for this ticker.</p>";
  auto change = num(jget(r, "Short_Interest_Change"));
  std::string change_text = !change ? "&ndash;" : "<span class=\"" + std::string(*change > 0 ? "osa-up" : "osa-down") + "\">" + hold::pctf(*change, 1, true) + "</span>";
  std::string conf = r.contains("Short_Confirmation") ? py_str(r["Short_Confirmation"]) : "Neutral";
  std::string conf_cls = conf == "Confirms" ? (sget(r, "Trend") == "Bullish" ? "osa-buy" : "osa-sell") : conf == "Conflicts" ? "osa-warn" : "";
  std::string date = jget(r, "Short_Interest_Date").is_string() && !jget(r, "Short_Interest_Date").get<std::string>().empty() ? escv(jget(r, "Short_Interest_Date")) : esc("-");
  return "<dl class=\"osa-kv\">\n<dt>Short squeeze risk</dt><dd>" + badge(risk, risk_class(risk)) + "</dd>\n<dt>Score</dt><dd>" +
         meter(jget(r, "Short_Squeeze_Score"), 6, "Short squeeze score") + "</dd>\n<dt>Short % of float</dt><dd>" + pct(jget(r, "Short_Percent_Of_Float")) +
         "</dd>\n<dt>Days to cover</dt><dd>" + money(jget(r, "Days_To_Cover")) + "</dd>\n<dt>Change vs prior month</dt><dd>" + change_text +
         "</dd>\n<dt>Pattern</dt><dd>" + eget(r, "Short_Interest_Pattern") + "</dd>\n<dt>Trend confirmation</dt><dd>" + badge(conf, conf_cls) +
         "</dd>\n<dt>Volume vs 20 bar average</dt><dd>" + money(jget(r, "Volume_Ratio_20")) + "x</dd>\n<dt>Reported</dt><dd>" + date + "</dd>\n</dl>" +
         checks_list(jget(r, "Short_Checks_Passed"));
}

// the catalysts frame (tam_data.h: Number, Timestamp 'YYYY-MM-DD HH:MM:SS', Type, Tags, Detail, Source, URL)
inline std::string catalysts_card(const Frame &cat, const J &r) {
  std::vector<const J *> rows;
  for(auto &c : cat.rows) { std::string t = lower(py_str(jget(c, "Type"))); if(t.rfind("news", 0) != 0) rows.push_back(&c); }
  if(cat.rows.empty() || rows.empty()) return "<p class=\"osa-muted\">No recent catalysts found.</p>";
  std::string items;
  int k = 0;
  for(auto it = rows.rbegin(); it != rows.rend() && k < 25; ++it, ++k) {
    const J &c = **it;
    std::string stamp = py_str(jget(c, "Timestamp")).substr(0, 16);
    std::string type = py_str(jget(c, "Type"));
    std::string type_cls = type == "Analyst" ? "osa-warn" : type == "Earnings (upcoming)" ? "osa-sell" : "";
    std::string detail = esc(py_str(jget(c, "Detail")));
    const J &u = jget(c, "URL");
    std::string url = missing(u) ? "" : py_str(u);
    if(url.rfind("https://", 0) == 0 || url.rfind("http://", 0) == 0) detail = "<a href=\"" + esc(url) + "\" rel=\"noopener noreferrer\" target=\"_blank\">" + detail + "</a>";
    const J &tags = jget(c, "Tags");
    items += "<li><span class='osa-n'>#" + std::to_string(jget(c, "Number").get<long long>()) + "</span><time>" + stamp + "</time><div>" + badge(type, type_cls) +
             " " + detail + "<div class='osa-src'>" + (missing(tags) ? std::string("nan") : esc(py_str(tags))) + "</div></div></li>";
  }
  std::string warn;
  if(truthy_s(r, "Earnings_In_Window"))
    warn = "<p class='osa-note'>Earnings on " + eget(r, "Next_Earnings") + " fall inside the projected trend window, so the projection is less reliable across the report.</p>";
  return "<ul class='osa-catalysts'>" + items + "</ul>" + warn;
}

inline std::string render_ticker_page(const J &r, const std::vector<Reading> &readings, const Frame &cat, const std::string &trend_png, const std::string &gamma_png) {
  std::string symbol = py_str(r["Ticker"]);
  std::string action = sget(r, "Final_Action");
  std::string notes;
  for(const char *k : {"Options_Note", "Squeeze_Note"}) if(truthy_s(r, k)) notes += (notes.empty() ? "" : "; ") + py_str(r[k]);
  auto sc = num(jget(r, "Bullish_Score"));
  double score = sc && *sc ? *sc : 0;
  std::string trend = sget(r, "Trend"), bias = sget(r, "Options_Bias"), gr = sget(r, "Gamma_Squeeze_Risk"), sr = sget(r, "Short_Squeeze_Risk");
  std::string tech = r.contains("Technical_Action") ? (r["Technical_Action"].is_null() ? "None" : py_str(r["Technical_Action"])) : "None";
  std::string hero = "<section class=\"osa-hero\">\n<div>\n<h1>" + esc(symbol) + "</h1>\n<div class=\"osa-price\">" + money(jget(r, "Close")) +
      "<small>close as of " + eget(r, "As_Of") + "</small></div>\n<div class=\"osa-badges\">" + badge(action, action_class(action), true) + "\n" +
      badge(trend + " trend", trend_class(trend)) + "\n" + badge("Options " + lower(bias), bias_class(bias)) + "\n" +
      badge("Gamma squeeze " + lower(gr), risk_class(gr)) + "\n" + badge("Short squeeze " + lower(sr), risk_class(sr)) + "</div>\n"
      "<p class=\"osa-why\"><b>Why:</b> " + eget(r, "Reason") + (notes.empty() ? "" : ". " + esc(notes)) + ".\n" +
      (tech != action ? "Technical action was " + esc(tech) + "." : "") + "</p>\n</div>\n<div class=\"osa-hero-side\">\n"
      "<div class=\"osa-ring\" style=\"--p:" + fixed(score, 0) + "\" title=\"Bullish score: 0 = most bearish, 100 = most bullish\">\n<div><b>" + fixed(score, 0) +
      "</b><span>bullish<br>score</span></div></div>\n<span class=\"osa-muted\">Generated " + eget(r, "Generated") + "</span>\n</div></section>";
  std::string charts;
  if(!trend_png.empty())
    charts += "<figure class='osa-card osa-wide'><h2>Trend, indicators and forecast</h2><a href='" + esc(trend_png) + "'><img src='" + esc(trend_png) +
              "' loading='lazy' alt='" + esc(symbol) + " price chart with SAR, VWAP, SMA 50, SMA 200, EMA 9, EMA 20, MACD, RSI, ADX and the forecast'></a>"
              "<figcaption>SAR green below price and red above, VWAP yellow, SMA 200 black, SMA 50 blue, EMA 9 gray, EMA 20 light purple. Shaded zone on "
              "the right is the forecast. Tap the chart for full size.</figcaption></figure>";
  if(!gamma_png.empty())
    charts += "<figure class='osa-card osa-wide'><h2>Options positioning</h2><a href='" + esc(gamma_png) + "'><img src='" + esc(gamma_png) +
              "' loading='lazy' alt='" + esc(symbol) + " open interest and gamma exposure by strike'></a><figcaption>Call and put open interest and net gamma "
              "exposure by strike, with the call wall and put wall.</figcaption></figure>";
  std::string body = crumbs({{"All stocks", std::string("../") + SUMMARY_DIR_NAME + "/" + SUMMARY_HTML}, {symbol, ""}}) + "\n" + hero +
      "\n<div class=\"osa-grid\">\n<section class=\"osa-card\"><h2>Price targets</h2>" + targets_table(r) + "</section>\n"
      "<section class=\"osa-card\"><h2>How long the trend may last</h2>" + projection(r) + "</section>\n"
      "<section class=\"osa-card\"><h2>Technical indicators</h2>" + indicators_card(readings, r) + "</section>\n"
      "<section class=\"osa-card\"><h2>Options call / put volume</h2>" + options_card(r) + "</section>\n"
      "<section class=\"osa-card\"><h2>Gamma squeeze</h2>" + gamma_card(r) + "</section>\n"
      "<section class=\"osa-card\"><h2>Short interest and short squeeze</h2>" + short_card(r) + "</section>\n"
      "<section class=\"osa-card osa-wide\"><h2>Recent catalysts</h2>" + catalysts_card(cat, r) + "</section>\n" + charts + "\n</div>";
  return fragment("ticker", body);
}

inline std::string ticker_title(const J &r) { return py_str(r["Ticker"]) + " technical analysis - " + sget(r, "Final_Action"); }
inline std::string ticker_description(const J &r) {
  return py_str(r["Ticker"]) + ": " + sget(r, "Final_Action") + ", " + sget(r, "Trend", "None") + " trend, price targets and squeeze checks";
}

}  // namespace tam

#endif
