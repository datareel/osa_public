// SPDX-License-Identifier: GPL-3.0-or-later
// The TAM report pages: the old OSA cpp/osa_tam_report tam_page.h, tam_watchlist.h (render_table_page) and tam_core.h
// (htmlkit), ported line for line (CHANGELOG A218). NOTICE: Rules based estimate from public market data. It is not
// financial advice.
#include "tam_render.h"

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <map>
#include <set>

#include "../../core/pandas_csv.h"
#include "hold_pages.h"
#include "hold_py.h"
#include "tam_text.h"

namespace osa::tamr {

namespace {

using hdata::commas;
using hdata::esc;

const char *SUMMARY_DIR_NAME = "summary_reports";
const char *SUMMARY_HTML = "all_stocks_summary.html";

const std::vector<std::string> PAGE_COLUMNS = {
    "Rank", "Ticker", "Report", "Bullish_Score", "Final_Action", "Trend", "Close", "Buy_Target_1", "Sell_Target_1", "Stop",
    "Squeeze_Target_1", "Trend_Age_Bars", "Expected_Remaining_Bars", "Expected_End", "Prob_Continue", "Score", "RSI_14", "ADX_14",
    "Options_Bias", "Put_Call_Volume_Ratio", "Gamma_Squeeze_Risk", "Short_Squeeze_Risk", "Short_Percent_Of_Float",
    "Short_Interest_Pattern", "Next_Earnings", "Latest_Catalyst", "As_Of", "Generated"};

// ---- htmlkit.py
std::string escv(const J &v) { return v.is_null() ? "" : esc(py_str(v)); }   // esc(None) -> ''
std::string money(const J &v) {
  auto x = num(v);
  return x ? commas(fixed(*x, 2)) : "&ndash;";
}
std::string whole(const J &v) {
  auto x = num(v);
  return x ? commas(fixed(*x, 0)) : "&ndash;";
}
std::string pct(const J &v, int digits = 1) {
  auto x = num(v);
  return x ? hdata::pctf(*x, digits) : "&ndash;";
}
std::string pct_from(const J &value, const J &close) {
  auto v = num(value), c = num(close);
  if(!v || !c || *c == 0) return "";
  double change = *v / *c - 1;
  std::string cls = change > 0 ? "osa-up" : change < 0 ? "osa-down" : "";
  return "<span class=\"" + cls + "\">" + hdata::pctf(change, 1, true) + "</span>";
}
std::string badge(const std::string &text, const std::string &cls = "", bool big = false) {
  std::string classes = "osa-badge";
  if(!cls.empty()) classes += " " + cls;
  if(big) classes += " osa-big";
  return "<span class=\"" + classes + "\">" + esc(text) + "</span>";
}
std::string gnum(double v) { return hdata::gfmt(v, 6); }   // f"{v:g}"
std::string meter(const J &value, double maximum, const std::string &label) {
  auto v = num(value);
  double width = !v ? 0 : std::max(0.0, std::min(100.0, 100 * *v / maximum));
  std::string text = !v ? "&ndash;" : gnum(*v) + "/" + gnum(maximum);
  return "<div class=\"osa-meter\" role=\"img\" aria-label=\"" + esc(label) + " " + text +
         "\"><div class=\"osa-meter-track\">"
         "<div class=\"osa-meter-fill\" style=\"width:" +
         fixed(width, 0) + "%\"></div></div><span>" + text + "</span></div>";
}
std::string fragment(const std::string &kind, const std::string &body) {
  using namespace text;
  return std::string("<!-- ") + PRODUCT + " report (" + kind + "), " + VENDOR + ". Include file: style with " + CSS_FILE + "; see " + SITE_URL +
         " -->\n<div class=\"osa osa-" + kind + "\">\n" + body + "\n<p class=\"osa-footer\"><a href=\"" + SITE_URL + "\">" + PRODUCT + "</a> (" +
         PRODUCT_LONG + ") by " + VENDOR + ". " + esc(DISCLAIMER) + "</p>\n</div>\n";
}

// json.dumps(ensure_ascii=False, allow_nan=False)
void dump_str(std::string &out, const std::string &s) {
  static const char *hex = "0123456789abcdef";
  out += '"';
  for(unsigned char c : s) {
    switch(c) {
      case '"': out += "\\\""; break;
      case '\\': out += "\\\\"; break;
      case '\n': out += "\\n"; break;
      case '\r': out += "\\r"; break;
      case '\t': out += "\\t"; break;
      case '\b': out += "\\b"; break;
      case '\f': out += "\\f"; break;
      default:
        if(c < 0x20) {
          out += "\\u00";
          out += hex[c >> 4];
          out += hex[c & 15];
        } else out += static_cast<char>(c);
    }
  }
  out += '"';
}
void dump_into(std::string &out, const J &j) {
  switch(j.type()) {
    case J::value_t::null: out += "null"; return;
    case J::value_t::boolean: out += j.get<bool>() ? "true" : "false"; return;
    case J::value_t::number_integer: out += std::to_string(j.get<int64_t>()); return;
    case J::value_t::number_unsigned: out += std::to_string(j.get<uint64_t>()); return;
    case J::value_t::number_float: {
      double x = j.get<double>();
      if(!std::isfinite(x)) throw std::runtime_error("Out of range float values are not JSON compliant");
      out += hdata::py_repr(x);
      return;
    }
    case J::value_t::string: dump_str(out, j.get_ref<const std::string &>()); return;
    case J::value_t::array: {
      out += '[';
      bool first = true;
      for(auto &v : j) {
        if(!first) out += ", ";
        first = false;
        dump_into(out, v);
      }
      out += ']';
      return;
    }
    case J::value_t::object: {
      out += '{';
      bool first = true;
      for(auto it = j.begin(); it != j.end(); ++it) {
        if(!first) out += ", ";
        first = false;
        dump_str(out, it.key());
        out += ": ";
        dump_into(out, it.value());
      }
      out += '}';
      return;
    }
    default: out += "null";
  }
}

// ---- tam_page.h
bool truthy_s(const J &r, const char *k) {   // Python truthiness of r.get(k) (NaN is true)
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
std::string one(double v) { return v != v ? "-" : fixed(v, 2); }
std::string pair2(double a, double b) { return one(a) + " / " + one(b); }

std::string action_class(const std::string &a) {
  if(a == "BUY") return "osa-buy";
  if(a == "SELL") return "osa-sell";
  if(a == "SHORT SELL") return "osa-short";
  return "";
}
std::string trend_class(const std::string &t) { return t == "Bullish" ? "osa-buy" : t == "Bearish" ? "osa-sell" : ""; }
std::string risk_class(const std::string &r) { return r == "High" ? "osa-sell" : r == "Moderate" ? "osa-warn" : ""; }
std::string bias_class(const std::string &b) { return b == "Bullish" ? "osa-buy" : b == "Bearish" ? "osa-sell" : ""; }
std::string sget(const J &r, const char *k, const std::string &dflt = "") {
  if(!r.contains(k)) return dflt;
  const J &v = r[k];
  return v.is_null() ? "None" : py_str(v);
}
// r.get(k, '') through esc: None -> ''
std::string eget(const J &r, const char *k, const std::string &dflt = "") {
  if(!r.contains(k)) return esc(dflt);
  return escv(r[k]);
}

std::string targets_table(const J &r) {
  const J &close = jget(r, "Close");
  std::string trend = sget(r, "Trend", "None");
  std::string buy_note = trend == "Bullish" ? "buy the dip" : trend == "Bearish" ? "buy on the down trend / cover shorts" : "range low";
  std::string sell_note = trend == "Bullish" ? "sell into the up trend" : trend == "Bearish" ? "sell the rally" : "range high";
  struct Row {
    std::string cls, name;
    J v;
    std::string note;
  };
  std::vector<Row> rows;
  for(int i = 1; i <= 3; i++) {
    std::string k = "Sell_Target_" + std::to_string(i);
    const J &v = jget(r, k.c_str());
    if(num(v)) rows.push_back({"osa-sell", "Sell target " + std::to_string(i), v, i == 1 ? sell_note : ""});
  }
  for(int i = 1; i <= 3; i++) {
    std::string k = "Buy_Target_" + std::to_string(i);
    const J &v = jget(r, k.c_str());
    if(num(v)) rows.push_back({"osa-buy", "Buy target " + std::to_string(i), v, i == 1 ? buy_note : ""});
  }
  if(num(jget(r, "Stop"))) rows.push_back({"", "Stop", jget(r, "Stop"), "exit if crossed"});
  for(int i = 1; i <= 2; i++) {
    std::string k = "Squeeze_Target_" + std::to_string(i);
    const J &v = jget(r, k.c_str());
    if(num(v)) rows.push_back({"osa-warn", "Squeeze target " + std::to_string(i), v, "if a squeeze develops"});
  }
  if(num(jget(r, "Projected_Price_At_End"))) rows.push_back({"", "Projected at trend end", jget(r, "Projected_Price_At_End"), eget(r, "Expected_End")});
  std::stable_sort(rows.begin(), rows.end(), [](const Row &a, const Row &b) { return -*num(a.v) < -*num(b.v); });
  std::string body;
  for(auto &x : rows)
    body += "<tr><td>" + badge(x.name, x.cls) + (x.note.empty() ? "" : "<div class=osa-small>" + x.note + "</div>") + "</td><td class=\"osa-num\">" +
            money(x.v) + "</td><td class=\"osa-num\">" + pct_from(x.v, close) + "</td></tr>";
  return "<table class=\"osa-targets\"><thead><tr><th>Level</th><th class=\"osa-num\">Price</th><th class=\"osa-num\">vs close</th></tr></thead><tbody>" +
         body + "</tbody></table>";
}

std::string projection(const J &r) {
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
         pct(jget(r, "Prob_Continue"), 0) + "</dd>\n<dt>Past / comparable runs</dt><dd>" + whole(jget(r, "Past_Runs")) + " / " +
         whole(jget(r, "Comparable_Runs")) + "</dd>\n<dt>Median run length</dt><dd>" + whole(jget(r, "Median_Run_Bars")) +
         " bars</dd>\n<dt>Confidence</dt><dd>" + eget(r, "Confidence") + "</dd>\n<dt>ADX 14</dt><dd>" + money(jget(r, "ADX_14")) + " (" + strength +
         ")</dd>\n</dl><p class=\"osa-note\">" + duration + ". Projected from this stock's own past trends of the same kind.</p>";
}

std::string indicators_card(const std::vector<Reading> &readings, const J &r) {
  std::string rows;
  for(auto &x : readings) {
    std::string cls = x.vote == "Bullish" || x.vote == "Trending" ? "osa-buy" : x.vote == "Bearish" ? "osa-sell" : "";
    rows += "<tr><td>" + esc(x.indicator) + "</td><td class='osa-num'>" + esc(x.value) + "</td><td>" + badge(x.vote, cls) + "</td></tr>";
  }
  auto score = num(jget(r, "Score"));
  char b[32] = "";
  if(score) snprintf(b, sizeof b, "%+.0f", *score);
  return "<table><thead><tr><th>Indicator</th><th class='osa-num'>Value</th><th>Vote</th></tr></thead><tbody>" + rows +
         "</tbody></table><p class='osa-note'>Trend score " + std::string(b) +
         " of 7 (sum of the indicator votes). ADX below the threshold means sideways.</p>";
}

std::string options_card(const J &r, bool pub = false) {
  std::string bias = r.contains("Options_Bias") && !r["Options_Bias"].is_null() ? py_str(r["Options_Bias"]) : "Unavailable";
  if(bias == "Unavailable") return "<p class=\"osa-muted\">No options data available for this ticker.</p>";
  auto close = num(jget(r, "Close")), move = num(jget(r, "Implied_Move"));
  std::string move_text = (!move || !close) ? "&ndash;"
                                            : "&plusmn;" + commas(fixed(*move, 2)) + " (" + commas(fixed(*close - *move, 2)) + " to " +
                                                  commas(fixed(*close + *move, 2)) + ") by " + escv(jget(r, "Implied_Move_Expiration"));
  std::string note = truthy_s(r, "Options_Note") ? "<p class=\"osa-note\">" + escv(r["Options_Note"]) + "</p>" : "";
  if(pub)   // A221: no vendor open interest (raw or as a ratio) on the public page
    return "<dl class=\"osa-kv\">\n<dt>Options bias</dt><dd>" + badge(bias, bias_class(bias)) + "</dd>\n<dt>Confirmation</dt><dd>" +
           eget(r, "Options_Confirmation") + "</dd>\n<dt>Put / call volume ratio</dt><dd>" + money(jget(r, "Put_Call_Volume_Ratio")) +
           "</dd>\n<dt>Call / put volume</dt><dd>" + whole(jget(r, "Call_Volume")) + " / " + whole(jget(r, "Put_Volume")) +
           "</dd>\n<dt>Unusual call / put volume</dt><dd>" + whole(jget(r, "Unusual_Call_Volume")) + " / " + whole(jget(r, "Unusual_Put_Volume")) +
           "</dd>\n<dt>ATM implied volatility</dt><dd>" + pct(jget(r, "ATM_Implied_Volatility"), 0) + "</dd>\n<dt>Implied move</dt><dd>" + move_text +
           "</dd>\n</dl>" + note;
  return "<dl class=\"osa-kv\">\n<dt>Options bias</dt><dd>" + badge(bias, bias_class(bias)) + "</dd>\n<dt>Confirmation</dt><dd>" +
         eget(r, "Options_Confirmation") + "</dd>\n<dt>Put / call volume ratio</dt><dd>" + money(jget(r, "Put_Call_Volume_Ratio")) +
         "</dd>\n<dt>Put / call open interest</dt><dd>" + money(jget(r, "Put_Call_OI_Ratio")) + "</dd>\n<dt>Call volume / open interest</dt><dd>" +
         whole(jget(r, "Call_Volume")) + " / " + whole(jget(r, "Call_Open_Interest")) + "</dd>\n<dt>Put volume / open interest</dt><dd>" +
         whole(jget(r, "Put_Volume")) + " / " + whole(jget(r, "Put_Open_Interest")) + "</dd>\n<dt>Unusual call / put volume</dt><dd>" +
         whole(jget(r, "Unusual_Call_Volume")) + " / " + whole(jget(r, "Unusual_Put_Volume")) + "</dd>\n<dt>ATM implied volatility</dt><dd>" +
         pct(jget(r, "ATM_Implied_Volatility"), 0) + "</dd>\n<dt>Implied move</dt><dd>" + move_text + "</dd>\n</dl>" + note;
}

// A221 public: a check that names short % of float or days to cover is left out
bool vendor_check(const std::string &c) {
  std::string l = lower(c);
  return l.find("float") != std::string::npos || l.find("days to cover") != std::string::npos || l.find("open interest") != std::string::npos;
}
std::string checks_list(const J &txt, bool pub = false) {
  std::string t = txt.is_null() ? "" : py_str(txt);   // str(text or ''): NaN is 'nan'
  if(txt.is_string() && txt.get<std::string>().empty()) t = "";
  std::vector<std::string> items;
  size_t s = 0;
  while(true) {
    size_t p = t.find("; ", s);
    std::string part = t.substr(s, p == std::string::npos ? std::string::npos : p - s);
    if(!part.empty()) items.push_back(part);
    if(p == std::string::npos) break;
    s = p + 2;
  }
  if(items.empty()) return "<p class=\"osa-muted\">No checks passed.</p>";
  std::string out = "<ul class=\"osa-checks\">";
  for(auto &c : items)
    if(!pandas::public_banned(c) && !(pub && vendor_check(c))) out += "<li>" + esc(c) + "</li>";
  return out + "</ul>";
}

std::string gamma_card(const J &r, bool pub = false) {
  std::string risk = r.contains("Gamma_Squeeze_Risk") && !r["Gamma_Squeeze_Risk"].is_null() ? py_str(r["Gamma_Squeeze_Risk"]) : "Unavailable";
  if(risk == "Unavailable") return "<p class=\"osa-muted\">No option chain available, so gamma squeeze risk cannot be measured.</p>";
  return "<dl class=\"osa-kv\">\n<dt>Gamma squeeze risk</dt><dd>" + badge(risk, risk_class(risk)) + "</dd>\n<dt>Score</dt><dd>" +
         meter(jget(r, "Gamma_Squeeze_Score"), 5, "Gamma squeeze score") + "</dd>\n<dt>Call wall</dt><dd>" + money(jget(r, "Call_Wall")) + " " +
         pct_from(jget(r, "Call_Wall"), jget(r, "Close")) + "</dd>\n<dt>Put wall</dt><dd>" + money(jget(r, "Put_Wall")) + " " +
         pct_from(jget(r, "Put_Wall"), jget(r, "Close")) + "</dd>\n<dt>Gamma concentration</dt><dd>" + eget(r, "Gamma_Concentration") + " (" +
         pct(jget(r, "Call_Gamma_Share"), 0) + " calls)</dd>\n<dt>Net gamma exposure</dt><dd>$" + whole(jget(r, "Net_GEX")) + " per 1% move</dd>\n</dl>" +
         checks_list(jget(r, "Gamma_Checks_Passed"), pub);
}

std::string short_card(const J &r, bool pub = false) {
  std::string risk = r.contains("Short_Squeeze_Risk") && !r["Short_Squeeze_Risk"].is_null() ? py_str(r["Short_Squeeze_Risk"]) : "Unavailable";
  if(risk == "Unavailable") return "<p class=\"osa-muted\">No short interest data available for this ticker.</p>";
  auto change = num(jget(r, "Short_Interest_Change"));
  std::string change_text =
      !change ? "&ndash;" : "<span class=\"" + std::string(*change > 0 ? "osa-up" : "osa-down") + "\">" + hdata::pctf(*change, 1, true) + "</span>";
  std::string conf = r.contains("Short_Confirmation") ? py_str(r["Short_Confirmation"]) : "Neutral";
  std::string conf_cls = conf == "Confirms" ? (sget(r, "Trend") == "Bullish" ? "osa-buy" : "osa-sell") : conf == "Conflicts" ? "osa-warn" : "";
  std::string date = jget(r, "Short_Interest_Date").is_string() && !jget(r, "Short_Interest_Date").get<std::string>().empty()
                         ? escv(jget(r, "Short_Interest_Date"))
                         : esc("-");
  if(pub)   // A221: no short % of float, no days to cover on the public page
    return "<dl class=\"osa-kv\">\n<dt>Short squeeze risk</dt><dd>" + badge(risk, risk_class(risk)) + "</dd>\n<dt>Score</dt><dd>" +
           meter(jget(r, "Short_Squeeze_Score"), 6, "Short squeeze score") + "</dd>\n<dt>Change vs prior month</dt><dd>" + change_text +
           "</dd>\n<dt>Pattern</dt><dd>" + eget(r, "Short_Interest_Pattern") + "</dd>\n<dt>Trend confirmation</dt><dd>" + badge(conf, conf_cls) +
           "</dd>\n<dt>Volume vs 20 bar average</dt><dd>" + money(jget(r, "Volume_Ratio_20")) + "x</dd>\n<dt>Reported</dt><dd>" + date + "</dd>\n</dl>" +
           checks_list(jget(r, "Short_Checks_Passed"), true);
  return "<dl class=\"osa-kv\">\n<dt>Short squeeze risk</dt><dd>" + badge(risk, risk_class(risk)) + "</dd>\n<dt>Score</dt><dd>" +
         meter(jget(r, "Short_Squeeze_Score"), 6, "Short squeeze score") + "</dd>\n<dt>Short % of float</dt><dd>" + pct(jget(r, "Short_Percent_Of_Float")) +
         "</dd>\n<dt>Days to cover</dt><dd>" + money(jget(r, "Days_To_Cover")) + "</dd>\n<dt>Change vs prior month</dt><dd>" + change_text +
         "</dd>\n<dt>Pattern</dt><dd>" + eget(r, "Short_Interest_Pattern") + "</dd>\n<dt>Trend confirmation</dt><dd>" + badge(conf, conf_cls) +
         "</dd>\n<dt>Volume vs 20 bar average</dt><dd>" + money(jget(r, "Volume_Ratio_20")) + "x</dd>\n<dt>Reported</dt><dd>" + date + "</dd>\n</dl>" +
         checks_list(jget(r, "Short_Checks_Passed"));
}

// the catalysts frame (Number, Timestamp 'YYYY-MM-DD HH:MM:SS', Type, Tags, Detail, Source, URL)
std::string catalysts_card(const Frame &cat, const J &r) {
  std::vector<const J *> rows;
  for(auto &c : cat.rows) {
    std::string t = lower(py_str(jget(c, "Type")));
    if(t.rfind("news", 0) != 0) rows.push_back(&c);
  }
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
    if(url.rfind("https://", 0) == 0 || url.rfind("http://", 0) == 0)
      detail = "<a href=\"" + esc(url) + "\" rel=\"noopener noreferrer\" target=\"_blank\">" + detail + "</a>";
    const J &tags = jget(c, "Tags");
    const J &number = jget(c, "Number");
    std::string nt = number.is_number() ? std::to_string(static_cast<long long>(number.get<double>())) : py_str(number);
    items += "<li><span class='osa-n'>#" + nt + "</span><time>" + stamp + "</time><div>" + badge(type, type_cls) + " " + detail +
             "<div class='osa-src'>" + (missing(tags) ? std::string("nan") : esc(py_str(tags))) + "</div></div></li>";
  }
  std::string warn;
  if(truthy_s(r, "Earnings_In_Window"))
    warn = "<p class='osa-note'>Earnings on " + eget(r, "Next_Earnings") +
           " fall inside the projected trend window, so the projection is less reliable across the report.</p>";
  return "<ul class='osa-catalysts'>" + items + "</ul>" + warn;
}

// report_summary.summary_rows
J summary_rows(const Frame &f) {
  J out = J::array();
  for(auto &r : f.rows) {
    J o = J::object();
    for(auto &c : PAGE_COLUMNS)
      if(f.has(c)) o[c] = jget(r, c.c_str());
    out.push_back(hdata::clean_for_json(o));
  }
  return out;
}

}  // namespace

bool public_vendor_check(const std::string &check) { return vendor_check(check); }

std::vector<Reading> latest_readings(const Bars &b, const Analysis &a) {
  size_t L = b.size() - 1;
  auto label = [](int v) { return v == 1 ? "Bullish" : v == -1 ? "Bearish" : "Neutral"; };
  std::vector<Reading> out = {{"Parabolic SAR", one(a.psar[L]), a.sar_trend[L] == 1 ? "below price" : "above price", label(a.vote_sar[L])},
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

std::string crumbs(const std::vector<std::pair<std::string, std::string>> &items) {
  std::string out = std::string("<nav class=\"osa-crumbs\" aria-label=\"Breadcrumb\"><a href=\"") + text::SITE_URL + "\">" + text::SITE_NAME + "</a>";
  for(auto &i : items) {
    out += "<span aria-hidden=\"true\">/</span>";
    out += i.second.empty() ? "<span>" + esc(i.first) + "</span>" : "<a href=\"" + esc(i.second) + "\">" + esc(i.first) + "</a>";
  }
  return out + "</nav>";
}

std::string standalone_page(const std::string &title, const std::string &frag, const std::string &css_href, const std::string &description) {
  using namespace text;
  return std::string(
             "<!doctype html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n"
             "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n<meta name=\"description\" content=\"") +
         esc(description) + "\">\n<meta name=\"robots\" content=\"noindex\">\n<meta name=\"author\" content=\"" + VENDOR +
         "\">\n"
         "<meta name=\"generator\" content=\"" +
         PRODUCT + "\">\n<link rel=\"icon\" href=\"" + ICON + "\">\n<link rel=\"stylesheet\" href=\"" + esc(css_href) + "\">\n<title>" + esc(title) + " | " +
         PRODUCT + "</title>\n</head>\n<body class=\"osa-standalone\" data-osa-theme=\"auto\">\n" + frag + "</body>\n</html>\n";
}

std::string json_for_script(const J &data) {
  std::string t;
  dump_into(t, data);
  std::string o;
  for(char c : t) {
    if(c == '<') o += "\\u003c";
    else if(c == '>') o += "\\u003e";
    else if(c == '&') o += "\\u0026";
    else o += c;
  }
  return o;
}

std::string stylesheet_text() {
  std::string s;
  for(const char **p = text::STYLESHEET_PARTS; *p; p++) s += *p;
  return s;
}
const char *css_file_name() { return text::CSS_FILE; }
std::string summary_title() { return text::SUMMARY_TITLE; }
std::string summary_description() { return text::SUMMARY_DESCRIPTION; }

std::string render_ticker_page(const J &r, const std::vector<Reading> &readings, const Frame &cat, const std::string &trend_png, const std::string &gamma_png,
                               bool public_copy) {
  std::string symbol = py_str(r["Ticker"]);
  std::string action = sget(r, "Final_Action");
  std::string notes;
  for(const char *k : {"Options_Note", "Squeeze_Note"})
    if(truthy_s(r, k)) notes += (notes.empty() ? "" : "; ") + py_str(r[k]);
  auto sc = num(jget(r, "Bullish_Score"));
  double score = sc && *sc ? *sc : 0;
  std::string trend = sget(r, "Trend"), bias = sget(r, "Options_Bias"), gr = sget(r, "Gamma_Squeeze_Risk"), sr = sget(r, "Short_Squeeze_Risk");
  std::string tech = r.contains("Technical_Action") ? (r["Technical_Action"].is_null() ? "None" : py_str(r["Technical_Action"])) : "None";
  std::string hero = "<section class=\"osa-hero\">\n<div>\n<h1>" + esc(symbol) + "</h1>\n<div class=\"osa-price\">" + money(jget(r, "Close")) +
                     "<small>close as of " + eget(r, "As_Of") + "</small></div>\n<div class=\"osa-badges\">" + badge(action, action_class(action), true) +
                     "\n" + badge(trend + " trend", trend_class(trend)) + "\n" + badge("Options " + lower(bias), bias_class(bias)) + "\n" +
                     badge("Gamma squeeze " + lower(gr), risk_class(gr)) + "\n" + badge("Short squeeze " + lower(sr), risk_class(sr)) +
                     "</div>\n"
                     "<p class=\"osa-why\"><b>Why:</b> " +
                     eget(r, "Reason") + (notes.empty() ? "" : ". " + esc(notes)) + ".\n" + (tech != action ? "Technical action was " + esc(tech) + "." : "") +
                     "</p>\n</div>\n<div class=\"osa-hero-side\">\n"
                     "<div class=\"osa-ring\" style=\"--p:" +
                     fixed(score, 0) + "\" title=\"Bullish score: 0 = most bearish, 100 = most bullish\">\n<div><b>" + fixed(score, 0) +
                     "</b><span>bullish<br>score</span></div></div>\n<span class=\"osa-muted\">Generated " + eget(r, "Generated") + "</span>\n</div></section>";
  std::string charts;
  if(!trend_png.empty())
    charts += "<figure class='osa-card osa-wide'><h2>Trend, indicators and forecast</h2><a href='" + esc(trend_png) + "'><img src='" + esc(trend_png) +
              "' loading='lazy' alt='" + esc(symbol) +
              " price chart with SAR, VWAP, SMA 50, SMA 200, EMA 9, EMA 20, MACD, RSI, ADX and the forecast'></a>"
              "<figcaption>SAR green below price and red above, VWAP yellow, SMA 200 black, SMA 50 blue, EMA 9 gray, EMA 20 light purple. Shaded zone on "
              "the right is the forecast. Tap the chart for full size.</figcaption></figure>";
  if(!gamma_png.empty() && public_copy)   // A221: the derived-only chart
    charts += "<figure class='osa-card osa-wide'><h2>Options positioning</h2><a href='" + esc(gamma_png) + "'><img src='" + esc(gamma_png) +
              "' loading='lazy' alt='" + esc(symbol) +
              " net gamma exposure by strike'></a><figcaption>Net gamma exposure by strike, with the call wall and put wall.</figcaption></figure>";
  else if(!gamma_png.empty())
    charts += "<figure class='osa-card osa-wide'><h2>Options positioning</h2><a href='" + esc(gamma_png) + "'><img src='" + esc(gamma_png) +
              "' loading='lazy' alt='" + esc(symbol) +
              " open interest and gamma exposure by strike'></a><figcaption>Call and put open interest and net gamma "
              "exposure by strike, with the call wall and put wall.</figcaption></figure>";
  std::string body = crumbs({{"All stocks", std::string("../") + SUMMARY_DIR_NAME + "/" + SUMMARY_HTML}, {symbol, ""}}) + "\n" + hero +
                     "\n<div class=\"osa-grid\">\n<section class=\"osa-card\"><h2>Price targets</h2>" + targets_table(r) +
                     "</section>\n"
                     "<section class=\"osa-card\"><h2>How long the trend may last</h2>" +
                     projection(r) +
                     "</section>\n"
                     "<section class=\"osa-card\"><h2>Technical indicators</h2>" +
                     indicators_card(readings, r) +
                     "</section>\n"
                     "<section class=\"osa-card\"><h2>Options call / put volume</h2>" +
                     options_card(r, public_copy) +
                     "</section>\n"
                     "<section class=\"osa-card\"><h2>Gamma squeeze</h2>" +
                     gamma_card(r, public_copy) +
                     "</section>\n"
                     "<section class=\"osa-card\"><h2>Short interest and short squeeze</h2>" +
                     short_card(r, public_copy) +
                     "</section>\n"
                     "<section class=\"osa-card osa-wide\"><h2>Recent catalysts</h2>" +
                     catalysts_card(cat, r) + "</section>\n" + charts + "\n</div>";
  return fragment("ticker", body);
}

std::string ticker_title(const J &r) { return py_str(r["Ticker"]) + " technical analysis - " + sget(r, "Final_Action"); }
std::string ticker_description(const J &r) {
  return py_str(r["Ticker"]) + ": " + sget(r, "Final_Action") + ", " + sget(r, "Trend", "None") + " trend, price targets and squeeze checks";
}

std::string render_table_page(const Frame &summary, const std::string &generated, const std::string &heading, const std::string &crumbs_html,
                              const TablePage &page) {
  J data = J::object();
  data["generated"] = generated;
  data["rows"] = summary_rows(summary);
  if(page.tickers) data["tickers"] = *page.tickers;
  std::string body = crumbs_html + "\n<div id=\"osa-summary\">\n<h1>" + esc(heading) +
                     "</h1>\n"
                     "<p class=\"osa-sub\">Most bullish first. Click any column heading to sort by it, click again to reverse.\n"
                     "Updated <span id=\"osa-generated\">" +
                     esc(generated) +
                     "</span> &middot; <span class=\"osa-live\" id=\"osa-live\"></span></p>\n"
                     "<div class=\"osa-stats\" id=\"osa-stats\"></div>\n<div class=\"osa-toolbar\">\n"
                     "<input id=\"osa-q\" type=\"search\" placeholder=\"Search ticker, action, catalyst...\" aria-label=\"Search\">\n"
                     "<select id=\"osa-trend\" aria-label=\"Trend\"><option value=\"\">All trends</option><option>Bullish</option>\n"
                     "<option>Sideways</option><option>Bearish</option></select>\n"
                     "<select id=\"osa-action\" aria-label=\"Action\"><option value=\"\">All actions</option><option>BUY</option><option>HOLD</option>\n"
                     "<option>SELL</option><option>SHORT SELL</option></select>\n<span class=\"osa-muted\" id=\"osa-count\"></span>\n</div>\n"
                     "<div class=\"osa-table-wrap\"><table class=\"osa-sum\" id=\"osa-sum\" data-osa-base=\"" +
                     esc(page.ticker_base) +
                     "\"><thead><tr></tr></thead><tbody></tbody></table></div>\n" +
                     page.extra_html +
                     "<p class=\"osa-note\">Bullish score (0-100) combines the seven indicator votes, the confirmed trend, options call / put\n"
                     "volume, gamma and short squeeze scores and the short interest pattern. Action is after options and squeeze\n"
                     "confirmation. Buy targets are where to buy on a pull back or down trend, sell targets where to take profit on an\n"
                     "up trend. Open a ticker for its full report and charts.</p>\n</div>\n"
                     "<script type=\"application/json\" id=\"osa-summary-data\">" +
                     json_for_script(data) +
                     "</script>\n"
                     "<script>" +
                     text::SUMMARY_SCRIPT + "</script>";
  return fragment(page.kind, body);
}

// ---- A431: tam_watchlist.h
namespace {
std::string relative_to(const fs::path &target, const fs::path &start) { return target.lexically_relative(start).generic_string(); }
std::string url_quote(const std::string &s) {   // urllib.parse.quote
  static const char *hex = "0123456789ABCDEF";
  std::string o;
  for(unsigned char c : s) {
    if(std::isalnum(c) || c == '_' || c == '.' || c == '-' || c == '~' || c == '/') o += static_cast<char>(c);
    else {
      o += '%';
      o += hex[c >> 4];
      o += hex[c & 15];
    }
  }
  return o;
}
std::string joined(const std::vector<std::string> &v, const std::string &sep) {
  std::string o;
  for(size_t i = 0; i < v.size(); i++) o += (i ? sep : "") + v[i];
  return o;
}
std::string action_class_of(const std::string &a) { return a == "BUY" ? "osa-buy" : a == "SELL" ? "osa-sell" : a == "SHORT SELL" ? "osa-short" : ""; }
std::string trend_class_of(const std::string &t) { return t == "Bullish" ? "osa-buy" : t == "Bearish" ? "osa-sell" : ""; }
std::string cell_text(const J &v) {
  if(missing(v)) return "";
  std::string s = py_str(v);
  return s == "nan" || s == "NaT" ? "" : s;
}
// the rows of these tickers, the most bullish first (no score last), then by ticker
Frame rows_of(const Frame &summary, const std::vector<std::string> &tickers) {
  const std::set<std::string> want(tickers.begin(), tickers.end());
  Frame f = summary;
  f.rows.clear();
  for(const auto &r : summary.rows)
    if(want.count(cell_text(jget(r, "Ticker")))) f.rows.push_back(r);
  std::stable_sort(f.rows.begin(), f.rows.end(), [](const J &a, const J &b) {
    const auto x = num(jget(a, "Bullish_Score")), y = num(jget(b, "Bullish_Score"));
    if(x && y && *x != *y) return *x > *y;
    if(x.has_value() != y.has_value()) return x.has_value();
    return cell_text(jget(a, "Ticker")) < cell_text(jget(b, "Ticker"));
  });
  return f;
}
std::vector<std::string> without_report(const Frame &rows, const std::vector<std::string> &tickers) {
  std::set<std::string> have;
  for(const auto &r : rows.rows) have.insert(cell_text(jget(r, "Ticker")));
  std::vector<std::string> out;
  for(const auto &t : tickers)
    if(!have.count(t)) out.push_back(t);
  return out;
}
std::string no_report_note(const std::vector<std::string> &none, size_t of) {
  return "<p class=\"osa-note\">No report yet for " + std::to_string(none.size()) + " of " + std::to_string(of) + " tickers: " + esc(joined(none, ", "));
}

struct IndexColumn {
  const char *key, *label;
  bool money;   // else a date
};
const IndexColumn INDEX_COLUMNS[] = {{"Close", "Close", true},
                                     {"Buy_Target_1", "Buy 1", true},
                                     {"Buy_Target_2", "Buy 2", true},
                                     {"Sell_Target_1", "Sell 1", true},
                                     {"Sell_Target_2", "Sell 2", true},
                                     {"Stop", "Stop", true},
                                     {"Expected_End", "Trend end", false},
                                     {"Projected_Price_At_End", "Price at end", true},
                                     {"Next_Earnings", "Earnings", false},
                                     {"As_Of", "As of", false}};
std::string heading_cell(const std::string &label, bool number) {
  return std::string("<th") + (number ? " class=\"osa-num\"" : "") + " data-sort=\"" + (number ? "num" : "text") +
         "\" aria-sort=\"none\"><button type=\"button\">" + esc(label) + "</button></th>";
}
std::string date_text(const J &v) {   // the day, with the time when it is not midnight; "" none
  std::string t = cell_text(v).substr(0, 16);
  return t.size() == 16 && t.compare(11, 5, "00:00") == 0 ? t.substr(0, 10) : t;
}
std::string badge_cell(const std::string &text, const std::string &cls, int order) {
  return "<td data-v=\"" + (text.empty() ? std::string() : std::to_string(order)) + "\">" + (text.empty() ? std::string("&ndash;") : badge(text, cls)) + "</td>";
}
std::string list_section(const Frame &summary, const ListPage &list, const std::string &report_href, const std::string &ticker_base) {
  const Frame rows = rows_of(summary, list.tickers);
  const std::vector<std::string> none = without_report(rows, list.tickers), actions = {"BUY", "HOLD", "SELL", "SHORT SELL"};
  std::map<std::string, int> count;
  std::string body;
  for(const auto &r : rows.rows) {
    const std::string tick = cell_text(jget(r, "Ticker")), action = cell_text(jget(r, "Final_Action")), trend = cell_text(jget(r, "Trend"));
    std::string report = cell_text(jget(r, "Report"));
    if(report.empty()) report = tick + "/" + tick + ".html";
    count[action]++;
    const auto a = std::find(actions.begin(), actions.end(), action);
    body += "<tr><td class=\"osa-tick\"><a href=\"" + esc(ticker_base + url_quote(report)) + "\">" + esc(tick) + "</a></td>";
    body += badge_cell(action, action_class_of(action), a == actions.end() ? 9 : static_cast<int>(a - actions.begin()));
    body += badge_cell(trend, trend_class_of(trend), trend == "Bullish" ? 0 : trend == "Neutral" || trend == "Sideways" ? 1 : trend == "Bearish" ? 2 : 9);
    for(const IndexColumn &c : INDEX_COLUMNS) {
      const J &v = jget(r, c.key);
      if(c.money) {
        const auto x = num(v);
        body += "<td class=\"osa-num\" data-v=\"" + (x ? hdata::py_repr(*x) : std::string()) + "\">" + money(v) + "</td>";
      } else {
        const std::string d = esc(date_text(v));
        body += "<td data-v=\"" + d + "\">" + (d.empty() ? "&ndash;" : d) + "</td>";
      }
    }
    body += "</tr>";
  }
  std::string badges, head, table;
  for(const std::string &a : actions)
    if(count.count(a)) badges += badge(std::to_string(count[a]) + " " + a, action_class_of(a));
  for(const IndexColumn &c : INDEX_COLUMNS) head += heading_cell(c.label, c.money);
  if(!body.empty())
    table = "<table class=\"osa-wl-table\"><thead><tr>" + heading_cell("Ticker", false) + heading_cell("Action", false) + heading_cell("Trend", false) + head +
            "</tr></thead><tbody>" + body + "</tbody></table>";
  return "<details class=\"osa-wl\"><summary><span class=\"osa-wl-name\">" + esc(list.name) + "</span><span class=\"osa-wl-count\">" +
         std::to_string(list.tickers.size()) + " tickers</span><span class=\"osa-wl-badges\">" + badges + "</span><a class=\"osa-wl-link\" href=\"" +
         esc(report_href) + "\">Full report</a></summary>\n<div class=\"osa-wl-body\">" + table +
         (none.empty() ? std::string() : no_report_note(none, list.tickers.size()) + ".</p>") + "</div></details>";
}
}  // namespace

std::string render_watchlist(const Frame &summary, const ListPage &list, const fs::path &all_stocks, const std::string &profile, const std::string &generated) {
  const fs::path dir = list.report.parent_path();
  Frame rows = rows_of(summary, list.tickers);
  for(size_t i = 0; i < rows.rows.size(); i++) rows.rows[i]["Rank"] = static_cast<long long>(i + 1);
  if(!rows.has("Rank")) {
    rows.cols.push_back("Rank");
    rows.kind.push_back(Kind::INT);
  }
  const std::vector<std::string> none = without_report(rows, list.tickers);
  TablePage p;
  p.ticker_base = relative_to(all_stocks, dir) + "/";
  p.kind = "watchlist";
  p.tickers = &list.tickers;
  if(!none.empty()) p.extra_html = no_report_note(none, list.tickers.size()) + ". Check the ticker symbols and the analyzer log.</p>\n";
  return render_table_page(rows, generated, list.name,
                           crumbs({{"All stocks", relative_to(all_stocks / "summary_reports" / "all_stocks_summary.html", dir)},
                                   {profile + " watch lists", "index.html"},
                                   {list.name, ""}}),
                           p);
}

std::string render_index(const Frame &summary, const std::string &profile, std::vector<ListPage> lists, const fs::path &all_stocks,
                         const fs::path &out_dir, const std::string &generated, const std::string &run_info) {
  std::stable_sort(lists.begin(), lists.end(), [](const ListPage &a, const ListPage &b) { return lower(a.name) < lower(b.name); });
  std::vector<std::string> sections;
  std::set<std::string> unique;
  for(const ListPage &l : lists) {
    sections.push_back(list_section(summary, l, relative_to(l.report, out_dir), relative_to(all_stocks, out_dir) + "/"));
    unique.insert(l.tickers.begin(), l.tickers.end());
  }
  const std::string body =
      crumbs({{"All stocks", relative_to(all_stocks / "summary_reports" / "all_stocks_summary.html", out_dir)}, {profile + " watch lists", ""}}) +
      "\n<div id=\"osa-wl-index\">\n<h1>" + esc(profile) + " watch lists</h1>\n<p class=\"osa-sub\">" + std::to_string(lists.size()) + " watch lists, " +
      std::to_string(unique.size()) + " tickers. Open a watch list for its buy and sell targets,\nmost bullish first;\n"
      "click a column heading to sort by it. Updated " + esc(generated) + ".</p>\n" +
      (run_info.empty() ? std::string() : "<p class=\"osa-runinfo\">" + esc(run_info) + "</p>") +
      "<div class=\"osa-wl-tools\" hidden><button type=\"button\" data-osa-wl=\"open\">Expand all</button>\n"
      "<button type=\"button\" data-osa-wl=\"close\">Collapse all</button></div>\n" + joined(sections, "\n") +
      "\n<p class=\"osa-note\">Buy targets are where to buy on a pull back or down trend, sell targets where to take profit on an\n"
      "up trend. Trend end is the projected end of the current trend and Price at end the projected price then.</p>\n</div>\n"
      "<script>" + text::INDEX_SCRIPT + "</script>";
  return fragment("index", body);
}

bool write_page(const fs::path &path, const std::string &text_in, const LogFn &log) {
  std::string warning;
  std::string t = text_in;
  std::string ext = lower(path.extension().string());
  if(is_public_path(path) && (ext == ".html" || ext == ".htm")) {
    t = hdata::public_text(t, path.string(), warning);
    if(!warning.empty() && log) log("WARNING", warning);
  }
  return write_file(path, t);
}

}  // namespace osa::tamr
