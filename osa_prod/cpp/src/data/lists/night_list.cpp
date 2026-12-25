// SPDX-License-Identifier: GPL-3.0-or-later
// night_list.cpp: the SIP overnight list (night_list.h).
#include "night_list.h"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <filesystem>
#include <memory>
#include <optional>
#include <regex>
#include <set>

#include "json_io.h"
#include "sip_plan_settings.h"
#include "pandas_csv.h"

namespace osa::lists::night {

namespace fs = std::filesystem;
using Opt = std::optional<double>;
using Table = pandas::Table<J>;   // the one pandas CSV writer (cpp/src/core/pandas_csv.h)
using pandas::make_table;
using pandas::public_table;
using pandas::round4;
using pandas::to_csv;

namespace {

std::string py_str(const J &v) { return pandas::py_obj_str(v); }   // str(value)
const char *const W3[] = {"Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"};
const char *const M3[] = {"Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"};
const double HOLD_NOISE = 0.005;

bool is_nan(const J &v) { return v.is_number_float() && std::isnan(v.get<double>()); }
bool truthy(const J &v) {
  if(v.is_null()) return false;
  if(v.is_boolean()) return v.get<bool>();
  if(v.is_number()) return v.get<double>() != 0;   // NaN is truthy in Python
  if(v.is_string()) return !v.get<std::string>().empty();
  return !v.empty();
}
const J &get(const J &o, const char *k) {
  static const J none;
  if(!o.is_object()) return none;
  auto it = o.find(k);
  return it == o.end() ? none : *it;
}
std::string str_of(const J &o, const char *k) {   // the text of a field, "" when missing / null / not text
  const J &v = get(o, k);
  return v.is_string() ? v.get<std::string>() : "";
}
Opt num(const J &o, const char *k) {   // a number field (NaN: none)
  const J &v = get(o, k);
  if(!v.is_number() || is_nan(v)) return std::nullopt;
  return v.get<double>();
}
// night_list._f: float(v), None for NaN / what float() refuses
J f_(const J &v) {
  if(v.is_null()) return J();
  if(v.is_boolean()) return v.get<bool>() ? 1.0 : 0.0;
  if(v.is_number()) return is_nan(v) ? J() : J(v.get<double>());
  if(v.is_string()) {
    double x;
    if(parse_float_text(py_strip(v.get<std::string>()), x)) return x;
  }
  return J();
}
std::string fmtf(double v, int dec) {
  char b[64];
  std::snprintf(b, sizeof b, "%.*f", dec, v);
  return b;
}
std::string fmtg(double v) { return fmt("%g", v); }
std::string utf8_head(const std::string &s, size_t n) {
  size_t i = 0, k = 0;
  while(i < s.size() && k < n) {
    unsigned char c = (unsigned char)s[i];
    i += c < 0x80 ? 1 : c < 0xE0 ? 2 : c < 0xF0 ? 3 : 4;
    k++;
  }
  return s.substr(0, std::min(i, s.size()));
}
std::string esc_s(const std::string &s) {   // html.escape(quote=True)
  std::string o;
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
std::string esc(const J &v) { return v.is_null() ? "" : esc_s(py_str(v)); }

// pd.Timestamp(str(v)) in UTC seconds: present = not refused ("" is NaT: present, no time)
struct TsVal {
  bool present = false;
  std::optional<double> t;
};
TsVal utc_of(const J &v) {
  TsVal r;
  if(v.is_null()) return r;
  std::string s = v.is_string() ? v.get<std::string>() : v.dump();
  if(s.empty()) {
    r.present = true;
    return r;
  }
  IsoTime it;
  if(!parse_iso_time(s, it)) return r;
  r.t = (double)(it.wall - it.offset);   // a naive text is UTC
  r.present = true;
  return r;
}

int rating_order(const std::string &r) { return r == "explode" ? 3 : r == "up_lot" ? 2 : r == "up_little" ? 1 : 0; }
double rating_pts(const std::string &r) { return r == "explode" ? 25.0 : r == "up_lot" ? 18.0 : r == "up_little" ? 8.0 : 0.0; }
bool up(const std::string &r) { return rating_order(r) > 0; }

Check hold_check(double ref, double high, double last, const Settings &s) {
  Check c;
  if(!ref) return c;
  if((high - ref) / ref < HOLD_NOISE) {
    if(last / ref - 1 < -HOLD_NOISE) {
      c.state = "fail";
      c.value = -1.0;
    }
    return c;
  }
  double held = (last - ref) / (high - ref);
  c.state = held >= s.min_hold ? "pass" : "fail";
  c.value = held;
  return c;
}

// techcheck._higher_lows: np.array_split(lows, 3); the last part's low >= the first part's x (1 - slack); -1: too few
int higher_lows(const std::vector<double> &lows, double slack, int min_bars) {
  if((int)lows.size() < std::max(min_bars, 3)) return -1;
  size_t n = lows.size(), base = n / 3, extra = n % 3;
  size_t n0 = base + (extra > 0 ? 1 : 0), start2 = n - base;
  auto npmin = [&](size_t a, size_t b) {
    double m = lows[a];
    for(size_t i = a; i < b; i++) {
      if(lows[i] != lows[i]) return std::nan("");
      m = std::min(m, lows[i]);
    }
    return m;
  };
  double first = npmin(0, n0), last = npmin(start2, n);
  return last >= first * (1 - slack) ? 1 : 0;
}

std::string pct0(double v) {   // f"{v:.0%}"
  char b[64];
  std::snprintf(b, sizeof b, "%.0f%%", v * 100);
  return b;
}

std::string fail_text(const std::string &c, const J &value, const Settings &s) {
  double v = value.is_number() ? value.get<double>() : std::nan("");
  if(c == "vwap") return truthy(value) ? "under VWAP " + fmtf(v, 2) : "under VWAP";
  if(c == "hold") return !value.is_null() ? "gave back the session's gains (holds " + pct0(std::max(v, -1.0)) + ")" : "gains not held";
  if(c == "rvol") return "RVOL " + fmtf(v, 1) + "x";
  if(c == "higher_lows") return "lower lows";
  if(c == "extension") return "extended " + fmtf(v, 1) + "x ADR > " + fmtg(s.max_adr) + "x";
  if(c == "rsi") return "RSI " + fmtf(v, 0) + " > " + fmtg(s.max_rsi);
  if(c == "trend") return "daily trend bearish";
  return c;
}

std::string reasons(const Checks &d, const Settings &s) {
  std::vector<std::string> out;
  for(auto &n : check_names()) {
    const Check &k = d.at(n);
    if(k.state != "pass") continue;
    double v = k.value.is_number() ? k.value.get<double>() : std::nan("");
    if(n == "vwap") out.push_back("Above VWAP");
    else if(n == "hold") out.push_back("holding gains");
    else if(n == "rvol") out.push_back(!k.value.is_null() ? "RVOL " + fmtf(v, 1) + "x" : "RVOL up");
    else if(n == "higher_lows") out.push_back("higher lows");
    else if(n == "extension") out.push_back("room to " + fmtg(s.max_adr) + "x ADR (" + fmtf(v, 1) + "x now)");
    else if(n == "rsi") out.push_back("RSI " + fmtf(v, 0));
    else if(n == "trend") out.push_back(k.value == J("Bullish") ? "daily trend up" : "daily trend not bearish");
  }
  std::string text;
  for(size_t i = 0; i < out.size(); i++) text += (i ? ", " : "") + out[i];
  if(text.empty()) return "No technical confirmation yet";
  text[0] = (char)std::toupper((unsigned char)text[0]);
  return text;
}

std::string pctv(const J &v) {
  if(!v.is_number() || is_nan(v)) return "";
  char b[64];
  std::snprintf(b, sizeof b, "%+.1f%%", 100 * v.get<double>());
  return b;
}
std::string pxv(const J &v) {
  J f = f_(v);
  if(f.is_null()) return "";
  double x = f.get<double>();
  return x >= 1 ? fmtf(x, 2) : fmtf(x, 4);
}
std::string day_title(long d) {   // f"{day:%a %b} {day.day}"
  cal::Date x = cal::civil_from_days(d);
  return std::string(W3[cal::weekday(x)]) + " " + M3[x.m - 1] + " " + std::to_string(x.d);
}

const char *DISCLAIMER = "Rules based estimate from public market data. It is not financial advice and it cannot foresee events that "
                         "move a stock. Do your own research.";
std::string fragment(const std::string &body) {
  return "<!-- OSA SIP report (sip), Datareel Software Development. Include file: style with osa_sip.css; see "
         "https://ocacore.com/stocks/ -->\n<div class=\"osa osa-sip\">\n" +   // public-endpoint: ocacore (the project site)
         body +
         "\n<p class=\"osa-footer\"><a href=\"https://ocacore.com/stocks/\">OSA SIP</a> (Open Stock Analysis Stocks In Play Model) by "   // public-endpoint: ocacore (the project site)
         "Datareel Software Development. " +
         esc_s(DISCLAIMER) + "</p>\n</div>\n";
}

std::string render(const std::vector<J> &rows, Ts now, bool chart) {
  std::string head = "<h2 style=\"margin-top:22px\">Overnight top " + std::to_string(rows.empty() ? 10 : rows.size()) +
                     " for the night before " + day_title(session_day(now)) + " (8:00 PM - 4:00 AM ET)</h2>";
  std::string note =
      "<p class=\"osa-small osa-muted\">Overnight trading (the 24-hour market from 8 PM to 4 AM ET) works only with limit orders, at "
      "brokers that offer it, and only for the stocks they list for it: this list keeps stocks with an overnight session. Volume "
      "is very thin and spreads wide; size small and never chase. Every pick passed the technical check (above its 8 PM close and "
      "holding it, not overextended against its average daily range, RSI not overheated, daily trend not bearish).</p>";
  if(rows.empty()) return head + note + "<p class=\"osa-muted\">No overnight setups yet tonight.</p>";
  // D50: the chart's <img> only when the chart exists (night_service draws it first): no broken image link
  std::string fig = chart ? "<figure class=\"osa-dt-summary\"><img class=\"osa-zoom\" src=\"charts/sip_daytrade_summary_night.png\" "
                            "alt=\"Overnight moves since 8 PM\"></figure>"
                          : "";
  std::string trs;
  for(auto &r : rows) {
    std::string why = esc(get(r, "Tech_Reasons").is_null() ? J("") : r["Tech_Reasons"]);
    if(truthy(get(r, "Tech_Passed"))) why += " (" + esc(r["Tech_Passed"]) + ")";
    std::vector<std::string> cells = {py_str(r["DT_Rank"]),
                                      "<strong>" + esc(r["Ticker"]) + "</strong>",
                                      why,
                                      pxv(get(r, "Reference_Price")),
                                      pctv(get(r, "Session_Move")),
                                      pxv(get(r, "Buy_Start")),
                                      pxv(get(r, "Stop_Exit")),
                                      pxv(get(r, "Sell_Target_1")),
                                      pxv(get(r, "Sell_Target_2"))};
    trs += "<tr>";
    for(auto &c : cells) trs += "<td>" + c + "</td>";
    trs += "</tr>";
  }
  std::string table =
      "<div class=\"osa-table-wrap\"><table class=\"osa-table\"><thead><tr><th>#</th><th>Ticker</th><th>Technical reasons</th>"
      "<th>Price</th><th>Move</th><th>Buy</th><th>Stop</th><th>Target 1</th><th>Target 2</th></tr></thead><tbody>" +
      trs + "</tbody></table></div>";
  std::string rules = "<p class=\"osa-small\">Exits: sell with a limit order at or just under the bid if it trades below the stop "
                      "(stop orders do not trigger overnight); after Target 2 raise your exit to your cost; be out by 4 AM or carry "
                      "it into the pre-market with a stop.</p>";
  return head + note + fig + table + rules + "\n<p class=\"osa-small osa-muted\">Updated " + esc_s(generated_text(now)) + ".</p>";
}

Table frame(const std::vector<J> &rows, const std::vector<std::string> &cols) {
  Table t = make_table(rows, cols);
  round4(t);
  return t;
}

// a cell of a pandas CSV back to its value: "" None, True / False, a whole number int, a number float, else text
J cell_value(const std::string &s) {
  if(s.empty()) return J();
  if(s == "True") return true;
  if(s == "False") return false;
  static const std::regex whole("-?[0-9]+");
  if(std::regex_match(s, whole)) return std::stoll(s);
  double x;
  if(parse_float_text(s, x)) return x;
  return s;
}

}  // namespace

Settings settings_of(const ListsConfig &c) {
  Settings s;
  s.news_min_price = c.night_news_min_price;
  s.min_price = c.night_min_price;
  s.top = (int)c.night_top;
  s.gate = c.night_tech_gate;
  s.max_adr = c.night_max_adr;
  s.max_rsi = c.night_max_rsi;
  s.min_hold = c.night_min_hold;
  s.low_slack = c.night_low_slack;
  s.min_bars = (int)c.night_min_bars;
  s.min_data = (int)c.night_min_data;
  return s;
}

long evening_of(Ts now) {
  cal::EtTime e = cal::to_et(now);
  long d = cal::days_from_civil(e.date);
  return e.minute < END_MIN ? d - 1 : d;
}

long session_day(Ts now) {
  long d = evening_of(now) + 1;
  for(int i = 0; i < 30 && !cal::is_trading_day(cal::civil_from_days(d)); i++) d++;
  return d;
}

bool in_night(Ts now) { return cal::overnight_open(now); }   // the one overnight session rule (calendar.h)

bool ticker_ok(const std::string &t) {
  static const std::regex re("^[A-Z0-9.^=-]{1,12}$");
  return std::regex_match(t, re);
}

J hot_candidates(const J &doc, Ts now) {
  J out = J::object();
  const J &items = doc.is_object() ? get(doc, "items") : doc;
  if(!items.is_array()) return out;
  for(auto &e : items) {
    if(!e.is_object() || !truthy(get(e, "symbol"))) continue;
    std::string rating = str_of(e, "rating_after");
    if(rating.empty()) rating = str_of(get(e, "check"), "rating_after");
    if(rating.empty()) rating = str_of(e, "rating");
    if(!up(rating)) continue;
    TsVal fresh = utc_of(get(e, "fresh_at")), pub = utc_of(get(e, "published"));
    // fresh_at passed: kept (the old OSA). A273: the hot list stamps closed-market news with the next session's 04:00; before
    // then (this evening's run) such an item is judged by its publication, so the night's news stays on the list
    bool fresh_passed = fresh.present && fresh.t && *fresh.t <= (double)now;
    if(!fresh_passed && (!pub.t || (double)now - *pub.t > FRESH_HOURS * 3600.0)) continue;
    const J &sym = e["symbol"];
    std::string t = ascii_upper(sym.is_string() ? sym.get<std::string>() : sym.dump());
    if(!ticker_ok(t)) continue;
    const J &pj = get(e, "published");
    std::string ep = pj.is_null() ? "" : pj.is_string() ? pj.get<std::string>() : pj.dump();
    if(out.contains(t)) {
      const J &pv = out[t]["News_Hot_Time"];
      std::string pt = truthy(pv) ? (pv.is_string() ? pv.get<std::string>() : pv.dump()) : "";
      if(pt >= ep) continue;
    }
    J r = J::object();
    r["News_Hot_Rating"] = rating;
    r["News_Hot_Rule"] = str_of(e, "rule");
    r["News_Hot_Title"] = utf8_head(str_of(e, "title"), 200);
    r["News_Hot_Time"] = pj;
    r["Run_Prob"] = f_(get(e, "run_prob"));
    r["Float_Shares"] = f_(get(e, "float_shares"));
    r["Avg_Volume"] = f_(get(e, "avg_volume"));
    r["News_Price"] = f_(get(e, "price"));
    out[t] = r;
  }
  return out;
}

std::map<std::string, std::vector<std::string>> mover_candidates(const std::string &reports, long evening) {
  std::map<std::string, std::vector<std::string>> out;
  const std::pair<const char *, const char *> files[] = {{"sip_daytrade_top10_post.csv", "after-hours list"},
                                                         {"sip_movers_post.csv", "after-hours gainer"}};
  for(auto &nm : files) {
    std::string path = reports + "/" + nm.first;
    std::error_code ec;
    auto mt = fs::last_write_time(path, ec);
    if(ec) continue;
    auto sys = std::chrono::time_point_cast<std::chrono::seconds>(mt - fs::file_time_type::clock::now() + std::chrono::system_clock::now());
    long day = cal::days_from_civil(cal::to_et((Ts)sys.time_since_epoch().count()).date);
    if(day != evening) continue;
    std::string text;
    if(!read_text(path, text)) continue;
    Csv csv = parse_csv(text);
    int ci = csv.col("Ticker");
    if(ci < 0) continue;
    for(size_t r = 0; r < csv.rows.size() && (int)r < MOVERS_TAKE; r++) {
      std::string tk = ascii_upper(csv.cell(r, ci));
      if(tk.empty() || tk == "NAN" || !ticker_ok(tk)) continue;
      out[tk].push_back(nm.second);
    }
  }
  return out;
}

J after_hours_from_bars(const std::vector<IntradayBar> &bars) {
  J out = J::object();
  std::vector<const IntradayBar *> ah;
  for(auto &b : bars)
    if(b.minute >= cal::close_minute(cal::civil_from_days(b.day)) && b.minute < 1200) ah.push_back(&b);   // A276: from the close
  if(ah.empty()) return out;
  long day = ah.back()->day;
  std::vector<const IntradayBar *> ahd, reg;
  for(auto *b : ah)
    if(b->day == day) ahd.push_back(b);
  for(auto &b : bars)
    if(b.day == day && b.minute >= 570 && b.minute < cal::close_minute(cal::civil_from_days(day))) reg.push_back(&b);
  J close = reg.empty() ? J() : J(reg.back()->c);
  double last = ahd.back()->c, vs = 0;
  for(auto *b : ahd) vs += b->v == b->v ? b->v : 0.0;   // whole shares: any order is exact
  out["AH_Last"] = last;
  out["AH_Day"] = cal::iso(cal::civil_from_days(day));
  out["AH_Volume"] = (long long)vs;
  out["AH_Change"] = truthy(close) ? J(last / close.get<double>() - 1) : J();
  out["Regular_Close"] = close;
  return out;
}

const std::vector<std::string> &check_names() {
  static const std::vector<std::string> v = {"vwap", "hold", "rvol", "higher_lows", "extension", "rsi", "trend"};
  return v;
}

Checks night_checks(const J &row, const Settings &s, const std::vector<double> &path, const J &base) {
  Checks d;
  for(auto &c : check_names()) d[c] = Check();
  Opt move;
  std::vector<double> quotes;
  for(double q : path)
    if(q == q && q != 0) quotes.push_back(q);
  if(!quotes.empty()) {
    double last = quotes.back();
    if(truthy(base)) {
      double b = base.get<double>();
      move = last / b - 1;
      d["hold"] = hold_check(b, *std::max_element(quotes.begin(), quotes.end()), last, s);
    }
    int hl = higher_lows(quotes, s.low_slack, s.min_bars);
    if(hl >= 0) d["higher_lows"].state = hl ? "pass" : "fail";
  }
  if(!move) move = num(row, "Session_Move");
  Opt adr = num(row, "ADR_Pct");
  if(!adr || *adr == 0) adr = num(row, "ATR_Pct");
  if(adr && *adr > 0 && move) {
    double mult = std::max(*move, 0.0) / *adr;
    d["extension"].state = mult <= s.max_adr ? "pass" : "fail";
    d["extension"].value = mult;
  }
  if(Opt rsi = num(row, "RSI_14")) {
    d["rsi"].state = *rsi <= s.max_rsi ? "pass" : "fail";
    d["rsi"].value = *rsi;
  }
  const J &dir = get(row, "Direction");
  if(dir.is_string() && !dir.get<std::string>().empty() && dir.get<std::string>() != "Warmup") {
    d["trend"].state = dir.get<std::string>() == "Bearish" ? "fail" : "pass";
    d["trend"].value = dir;
  }
  return d;
}

J verdict(const Checks &d, const Settings &s) {
  std::vector<std::string> failed, passed, known;
  for(auto &c : check_names()) {
    const Check &k = d.at(c);
    if(k.state == "fail") failed.push_back(c);   // every check is required (the old OSA's tech_required)
    if(k.state == "pass") passed.push_back(c);
    if(k.state != "na") known.push_back(c);
  }
  bool ok = failed.empty() && (int)known.size() >= s.min_data;
  std::string refusal;
  if(!failed.empty()) {
    refusal = "technical check failed: ";
    for(size_t i = 0; i < failed.size(); i++) refusal += (i ? ", " : "") + fail_text(failed[i], d.at(failed[i]).value, s);
  } else if(!ok) {
    refusal = "insufficient technical data (" + std::to_string(known.size()) + " of " + std::to_string(s.min_data) + " checks have data)";
  }
  std::string checks;
  for(size_t i = 0; i < check_names().size(); i++) checks += std::string(i ? ";" : "") + check_names()[i] + "=" + d.at(check_names()[i]).state;
  J out = J::object();
  out["Tech_Pass"] = ok;
  out["Tech_Passed"] = std::to_string(passed.size()) + "/" + std::to_string(known.size());
  out["Tech_Checks"] = checks;
  out["Tech_Reasons"] = reasons(d, s);
  out["Tech_Refusal"] = refusal;
  return out;
}

double move_points(const J &move) {
  if(!move.is_number()) return 0.0;
  double m = move.get<double>();
  if(m <= 0) return 0.0;
  for(auto fp : {std::pair<double, double>{0.20, 15.0}, {0.10, 11.0}, {0.05, 8.0}, {0.02, 5.0}})
    if(m >= fp.first) return fp.second;
  return 2.0;
}

Build build(const J &hot_doc, const std::string &reports_dir, const std::vector<J> &history, const Settings &s, const NightPlanner &p,
            Ts now, const std::map<std::string, std::vector<std::string>> &extra) {
  Build out;
  long evening = evening_of(now);
  J news = hot_candidates(hot_doc, now);
  auto movers = mover_candidates(reports_dir, evening);
  for(auto &kv : extra)
    for(auto &label : kv.second)
      if(std::find(movers[kv.first].begin(), movers[kv.first].end(), label) == movers[kv.first].end()) movers[kv.first].push_back(label);
  std::set<std::string> ts;
  for(auto it = news.begin(); it != news.end(); ++it) ts.insert(it.key());
  for(auto &kv : movers) ts.insert(kv.first);
  std::vector<std::string> tickers(ts.begin(), ts.end());
  if(tickers.empty()) {
    out.log.push_back("night list: no candidates");
    return out;
  }
  View view = p.view(tickers);
  std::vector<std::string> unknown, keep, dropped;
  for(auto &t : tickers) {
    auto it = view.supported.find(t);
    if(it == view.supported.end()) unknown.push_back(t);
    else (it->second ? keep : dropped).push_back(t);
  }
  auto joinv = [](const std::vector<std::string> &v) {
    std::string r;
    for(auto &x : v) r += (r.empty() ? "" : ", ") + x;
    return r;
  };
  if(!unknown.empty()) out.log.push_back("night list: overnight support unknown for " + joinv(unknown) + ": left out");
  if(!dropped.empty()) out.log.push_back("night list: not traded overnight: " + joinv(dropped));
  std::vector<J> rows;
  for(auto &t : keep) {
    J r = J::object();
    r["Ticker"] = t;
    r["Session_Phase"] = "night";
    r["Overnight"] = "yes";
    bool is_news = news.contains(t);
    if(is_news)
      for(auto it = news[t].begin(); it != news[t].end(); ++it) r[it.key()] = it.value();
    std::string src = is_news ? "news" : "";
    if(movers.count(t))
      for(auto &x : movers[t]) src += (src.empty() ? "" : ", ") + x;
    r["Sources"] = src;
    J ah = p.after_hours(t);
    r["Bars_Source"] = "";
    for(auto it = ah.begin(); it != ah.end(); ++it) r[it.key()] = it.value();
    auto qi = view.quotes.find(t);
    J night = qi == view.quotes.end() ? J() : J(qi->second);
    r["Night_Last"] = night;
    J base = get(r, "AH_Last");
    if(is_nan(base)) base = J();
    r["Night_Move"] = (truthy(night) && truthy(base)) ? J(night.get<double>() / base.get<double>() - 1) : J();
    J ref = truthy(night) ? night : truthy(base) ? base : get(r, "News_Price");
    if(!ref.is_number() || is_nan(ref) || !truthy(ref)) continue;
    if(ref.get<double>() < (is_news ? s.news_min_price : s.min_price)) continue;
    J lr = r;
    lr["AH_Last"] = ref;
    J lv = p.levels(lr);
    if(lv.contains("Plan_Problem")) {
      out.log.push_back(t + ": no plan (night): " + py_str(lv["Plan_Problem"]));
      continue;
    }
    if(lv.empty()) continue;
    for(auto it = lv.begin(); it != lv.end(); ++it) r[it.key()] = it.value();
    r["Reference_Source"] = truthy(night) ? "overnight quote" : "after-hours close";
    J move = !r["Night_Move"].is_null() ? r["Night_Move"] : (is_nan(get(r, "AH_Change")) ? J() : get(r, "AH_Change"));
    r["Session_Move"] = move;
    // Python: 60 * (Run_Prob or 0) + RATING_PTS.get(rating, 0) is the int 0 with neither (min() then keeps the int)
    J rp = get(r, "Run_Prob");
    bool has_rp = truthy(rp) && !is_nan(rp);
    std::string rating = str_of(r, "News_Hot_Rating");
    double rpt = rating_pts(rating);
    bool news_int = !has_rp && !up(rating);
    double news_pts = 60 * (has_rp ? rp.get<double>() : 0.0) + rpt;
    double score = py_round(std::min(100.0, news_pts + move_points(move)), 1);
    r["Night_Score"] = score;
    double np = news_pts < score ? news_pts : score;
    r["News_Points"] = (news_pts < score && news_int) ? J(0LL) : J(py_round(np, 1));
    r["Tech_Points"] = py_round(score - np, 1);
    J dr = p.daily(t);
    for(auto it = dr.begin(); it != dr.end(); ++it) r[it.key()] = it.value();
    std::vector<double> path;
    for(auto &h : history) {
      const J &q = get(get(get(h, "quotes"), t.c_str()), "q");
      if(q.is_number() && truthy(q)) path.push_back(q.get<double>());
    }
    if(truthy(night)) path.push_back(night.get<double>());
    J tv = verdict(night_checks(r, s, path, base), s);
    for(auto it = tv.begin(); it != tv.end(); ++it) r[it.key()] = it.value();
    r["Session_Score"] = r["Night_Score"];
    r["Day_Trade_Score"] = r["Night_Score"];
    rows.push_back(r);
  }
  std::vector<J> kept;
  for(auto &r : rows) {
    if(r["Tech_Pass"].get<bool>() || !s.gate) kept.push_back(r);
    else out.log.push_back("  night " + py_str(r["Ticker"]) + " refused: " + py_str(r["Tech_Refusal"]) + " (" + py_str(r["Tech_Checks"]) + ")");
  }
  auto key_rp = [](const J &r) { const J &v = get(r, "Run_Prob"); return (!v.is_number() || is_nan(v)) ? -1.0 : v.get<double>(); };
  auto key_mv = [](const J &r) { const J &v = get(r, "Session_Move"); return v.is_number() ? v.get<double>() : -9.0; };
  std::stable_sort(kept.begin(), kept.end(), [&](const J &a, const J &b) {
    double x = key_rp(a), y = key_rp(b);
    if(x != y) return x > y;
    int ra = rating_order(str_of(a, "News_Hot_Rating")), rb = rating_order(str_of(b, "News_Hot_Rating"));
    if(ra != rb) return ra > rb;
    double ma = key_mv(a), mb = key_mv(b);
    if(ma != mb) return ma > mb;
    return str_of(a, "Ticker") < str_of(b, "Ticker");
  });
  if((int)kept.size() > s.top) kept.resize((size_t)std::max(0, s.top));
  std::string day = cal::iso(cal::civil_from_days(session_day(now)));
  for(size_t i = 0; i < kept.size(); i++) {
    kept[i]["DT_Rank"] = (long long)(i + 1);
    kept[i]["Session_Day"] = day;
  }
  out.rows = kept;
  return out;
}

const std::vector<std::string> &columns() {
  static const std::vector<std::string> v = {
      "DT_Rank",       "Ticker",        "Overnight",     "Reference_Price", "Night_Last",    "Night_Move",     "AH_Last",
      "AH_Change",     "AH_Volume",     "AH_Day",        "Session_Move",    "Buy_Start",     "Add_Price",      "Stop_Exit",
      "Average_Entry", "Sell_Target_1", "Sell_Target_2", "Sell_Target_3",   "Sell_Target_4", "Reward_Risk",    "Session_Levels",
      "Session_Phase", "Session_Day",   "Tech_Pass",     "Tech_Passed",     "Tech_Checks",   "Tech_Reasons",   "Tech_Refusal",
      "Tech_Points",   "RSI_14",        "ADR_Pct",       "Direction"};
  return v;
}

const std::vector<std::string> &internal_columns() {
  static const std::vector<std::string> v = [] {
    std::vector<std::string> x = {"DT_Rank",    "Ticker",  "Night_Score",      "Run_Prob",     "News_Hot_Rating",
                                  "News_Hot_Rule", "News_Hot_Time", "News_Hot_Title", "Sources", "Reference_Source",
                                  "Bars_Source", "Session_Score", "Day_Trade_Score", "News_Points"};
    for(size_t i = 2; i < columns().size(); i++) x.push_back(columns()[i]);
    return x;
  }();
  return v;
}

std::string public_csv(const std::vector<J> &rows, bool legacy) {
  return to_csv(public_table(frame(rows, legacy ? columns() : without_scale_in(columns()))));
}
std::string internal_csv(const std::vector<J> &rows, bool legacy) {
  return to_csv(frame(rows, legacy ? columns() : without_scale_in(columns())));
}
std::string full_csv(const std::vector<J> &rows) { return to_csv(frame(rows, internal_columns())); }

std::string generated_text(Ts now) {   // '%a %b %d, %Y %I:%M %p ET'
  cal::EtTime e = cal::to_et(now);
  int h = e.minute / 60, h12 = h % 12 == 0 ? 12 : h % 12;
  char b[64];
  std::snprintf(b, sizeof b, "%s %s %02d, %04d %02d:%02d %s ET", W3[cal::weekday(e.date)], M3[e.date.m - 1], e.date.d, e.date.y, h12,
                e.minute % 60, h < 12 ? "AM" : "PM");
  return b;
}

std::string html(const std::vector<J> &rows, Ts now, bool chart) {
  return "<!-- osa-sip-run phase=night epoch=" + std::to_string((long long)now) + " -->\n" + fragment(render(rows, now, chart));
}

std::string html_from_csv(const std::string &text, Ts now, bool chart, std::string &why) {
  Csv csv = parse_csv(text);
  for(const char *c : {"DT_Rank", "Ticker", "Reference_Price", "Buy_Start", "Stop_Exit"})
    if(csv.col(c) < 0) {
      why = std::string("not the overnight list (no column ") + c + ")";
      return "";
    }
  std::vector<J> rows;
  for(size_t r = 0; r < csv.rows.size(); r++) {
    J row = J::object();
    for(size_t c = 0; c < csv.header.size(); c++) row[csv.header[c]] = cell_value(csv.cell(r, (int)c));
    rows.push_back(row);
  }
  return html(rows, now, chart);
}

std::string history_line(const std::vector<J> &rows, Ts now) {
  OJ pts = OJ::object();
  for(auto &r : rows)
    if(truthy(get(r, "Night_Last"))) {
      OJ q = OJ::object();
      q["q"] = r["Night_Last"].get<double>();
      const J &b = get(r, "AH_Last");
      if(b.is_number() && !is_nan(b)) q["base"] = b.get<double>();
      else q["base"] = nullptr;
      pts[str_of(r, "Ticker")] = q;
    }
  if(pts.empty()) return "";
  OJ line = OJ::object();
  line["time"] = generated_iso(now);
  line["quotes"] = pts;
  return py_dumps_ordered(line, -1) + "\n";
}

bool recorded_planner(const std::string &text, NightPlanner &out, std::string &why) {
  Csv csv = parse_csv(text);
  for(const char *c : {"Ticker", "Night_Last", "AH_Last", "Reference_Price", "Buy_Start", "Stop_Exit", "Bars_Source", "RSI_14"})
    if(csv.col(c) < 0) {
      why = std::string("not a night list full CSV (no column ") + c + ")";
      return false;
    }
  auto rows = std::make_shared<std::map<std::string, J>>();
  for(size_t r = 0; r < csv.rows.size(); r++) {
    J row = J::object();
    for(size_t c = 0; c < csv.header.size(); c++) row[csv.header[c]] = cell_value(csv.cell(r, (int)c));
    std::string t = csv.cell(r, csv.col("Ticker"));
    if(!t.empty()) (*rows)[t] = row;
  }
  auto pick = [rows](const std::string &t, std::initializer_list<const char *> keys, bool keep_null) {
    J o = J::object();
    auto it = rows->find(t);
    if(it == rows->end()) return o;
    for(const char *k : keys) {
      const J &v = get(it->second, k);
      if(keep_null || !v.is_null()) o[k] = v;
    }
    return o;
  };
  out.view = [rows](const std::vector<std::string> &tickers) {
    View v;
    for(auto &t : tickers) {
      auto it = rows->find(t);
      if(it == rows->end()) continue;
      v.supported[t] = true;
      const J &q = get(it->second, "Night_Last");
      if(q.is_number()) v.quotes[t] = q.get<double>();
    }
    return v;
  };
  out.after_hours = [pick](const std::string &t) {
    J o = pick(t, {"AH_Last", "AH_Change", "AH_Volume", "AH_Day", "Bars_Source"}, true);
    if(!o.empty() && o["Bars_Source"].is_null()) o["Bars_Source"] = "";
    return o;
  };
  out.levels = [pick](const J &row) {
    return pick(str_of(row, "Ticker"), {"Reference_Price", "Buy_Start", "Add_Price", "Stop_Exit", "Average_Entry", "Sell_Target_1",
                                        "Sell_Target_2", "Sell_Target_3", "Sell_Target_4", "Reward_Risk", "Session_Levels"},
                true);
  };
  out.daily = [pick](const std::string &t) { return pick(t, {"RSI_14", "ADR_Pct", "Direction"}, false); };
  return true;
}

}  // namespace osa::lists::night
