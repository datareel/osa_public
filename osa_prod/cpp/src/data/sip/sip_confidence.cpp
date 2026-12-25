// SPDX-License-Identifier: GPL-3.0-or-later
#include "sip_confidence.h"

#include <algorithm>
#include <cstdio>
#include <map>
#include <set>

namespace osa::sipconf {

namespace {

J opt_j(const std::optional<double> &v) { return v ? J(*v) : J(); }
double mean(const std::vector<double> &v) {
  double s = 0;
  for(double x : v) s += x;
  return v.empty() ? 0 : s / (double)v.size();
}
std::string fmtf(double v, int n) {
  char b[64];
  snprintf(b, sizeof(b), "%.*f", n, v);
  return b;
}
std::string esc(const std::string &s) {
  std::string o;
  for(char c : s) {
    if(c == '&') o += "&amp;";
    else if(c == '<') o += "&lt;";
    else if(c == '>') o += "&gt;";
    else if(c == '"') o += "&quot;";
    else if(c == '\'') o += "&#x27;";
    else o += c;
  }
  return o;
}
std::string commas(long long v) {
  std::string s = std::to_string(v < 0 ? -v : v), o;
  for(size_t i = 0; i < s.size(); i++) {
    if(i && (s.size() - i) % 3 == 0) o += ",";
    o += s[i];
  }
  return (v < 0 ? "-" : "") + o;
}
bool isnum(const J &v) { return v.is_number() && std::isfinite(v.get<double>()); }
std::string hpct(const J &v, int d, bool sign = false) {
  if(!isnum(v)) return "&ndash;";
  double x = v.get<double>();
  std::string t = (sign && x > 0 ? "+" : "") + fmtf(100 * x, d) + "%";
  if(sign && x != 0) return std::string("<span class=\"") + (x > 0 ? "osa-up" : "osa-down") + "\">" + t + "</span>";
  return t;
}
std::string money(const J &v) {
  if(!isnum(v)) return "&ndash;";
  double x = v.get<double>();
  long long cents = std::llround(std::fabs(x) * 100);
  char b[8];
  snprintf(b, sizeof(b), "%02lld", cents % 100);
  return std::string(x < 0 ? "-$" : "$") + commas(cents / 100) + "." + b;
}
std::string badge(const std::string &text, const std::string &cls, bool big = false) {
  if(text.empty()) return "";
  std::string c = "osa-badge";
  if(!cls.empty()) c += " " + cls;
  if(big) c += " osa-big";
  return "<span class=\"" + c + "\">" + esc(text) + "</span>";
}
std::string jtext(const J &v) {
  if(v.is_string()) return v.get<std::string>();
  if(v.is_null()) return "";
  if(v.is_number_integer()) return std::to_string(v.get<long long>());
  if(v.is_number()) return fmtf(v.get<double>(), 1);
  if(v.is_boolean()) return v.get<bool>() ? "yes" : "no";
  return v.dump();
}
struct Col {
  std::string key, label, type;   // text | int | pct | spct | score | date | dec2
};
std::string cell(const Col &c, const J &row) {
  J v = row.contains(c.key) ? row[c.key] : J();
  bool numeric = c.type != "text" && c.type != "date";
  std::string sortv = numeric ? (isnum(v) ? fmtf(v.get<double>(), 6) : "") : esc(jtext(v)), shown;
  if(c.type == "pct") shown = hpct(v, 0);
  else if(c.type == "spct") shown = hpct(v, 1, true);
  else if(c.type == "dec2") shown = isnum(v) ? fmtf(v.get<double>(), 2) : "&ndash;";
  else if(c.type == "score") shown = isnum(v) ? fmtf(v.get<double>(), 0) : "&ndash;";
  else if(c.type == "int") shown = isnum(v) ? std::to_string((long long)v.get<double>()) : "&ndash;";
  else shown = v.is_null() ? "" : esc(jtext(v));
  return std::string("<td") + (numeric ? " class=\"osa-num\"" : "") + " data-v=\"" + sortv + "\">" + shown + "</td>";
}
std::string table(const std::string &id, const std::vector<Col> &cols, const std::vector<J> &rows, const std::string &sort_key,
                  bool desc, const std::string &empty) {
  std::string head, body;
  for(const Col &c : cols)
    head += "<th data-k=\"" + esc(c.key) + "\"" + (c.type != "text" && c.type != "date" ? " class=\"osa-num\"" : "") + " aria-sort=\"" +
            (c.key == sort_key ? (desc ? "descending" : "ascending") : "none") + "\"><button type=\"button\">" + esc(c.label) + "</button></th>";
  for(const J &r : rows) {
    body += "<tr>";
    for(const Col &c : cols) body += cell(c, r);
    body += "</tr>";
  }
  if(rows.empty()) body = "<tr><td colspan=\"" + std::to_string(cols.size()) + "\" class=\"osa-muted\">" + esc(empty) + "</td></tr>";
  return "<div class=\"osa-table-wrap\"><table class=\"osa-sum osa-sortable\" id=\"" + esc(id) + "\"><thead><tr>" + head +
         "</tr></thead><tbody>" + body + "</tbody></table></div>";
}

const char *SITE_URL = "https://ocacore.com/stocks/";   // public-endpoint: ocacore (the project site)
const char *SITE_NAME = "OSA";
const char *PRODUCT = "OSA SIP";
const char *PRODUCT_LONG = "Open Stock Analysis Stocks In Play Model";
const char *VENDOR = "Datareel Software Development";
const char *CSS_FILE = "osa_sip.css";
const char *DISCLAIMER = "Rules based estimate from public market data. It is not financial advice and it cannot foresee events "
                         "that move a stock. Do your own research.";
const char *CONFIDENCE_TITLE = "Day trade confidence";
const char *CONFIDENCE_DESCRIPTION = "Confidence in the SIP day trade model from its replayed results, by setup and score band";
const char *SESSIONS_TITLE = "Session scores";
const char *SESSIONS_DESCRIPTION = "How the day trade lists did in the pre-market, the day session and after hours, "
                                   "and combined, updated through the day";

std::string crumbs(const std::string &title) {
  return std::string("<nav class=\"osa-crumbs\" aria-label=\"Breadcrumb\"><a href=\"") + SITE_URL + "\">" + SITE_NAME +
         "</a><span aria-hidden=\"true\">/</span><a href=\"../reports/sip_report.inc.html\">Day trade</a>"
         "<span aria-hidden=\"true\">/</span><span>" + esc(title) + "</span></nav>";
}
std::string fragment(const std::string &kind, const std::string &body) {
  return std::string("<!-- ") + PRODUCT + " report (" + kind + "), " + VENDOR + ". Include file: style with " + CSS_FILE + "; see " +
         SITE_URL + " -->\n<div class=\"osa osa-" + kind + "\">\n" + body + "\n<p class=\"osa-footer\"><a href=\"" + SITE_URL + "\">" +
         PRODUCT + "</a> (" + PRODUCT_LONG + ") by " + VENDOR + ". " + esc(DISCLAIMER) + "</p>\n</div>\n";
}
std::string standalone(const std::string &title, const std::string &frag, const std::string &description) {
  return std::string("<!doctype html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n"
                     "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n<meta name=\"description\" content=\"") +
         esc(description) + "\">\n<meta name=\"robots\" content=\"noindex\">\n<meta name=\"author\" content=\"" + VENDOR +
         "\">\n<meta name=\"generator\" content=\"" + PRODUCT + "\">\n<link rel=\"stylesheet\" href=\"../css/" + CSS_FILE + "\">\n<title>" +
         esc(title) + " | " + PRODUCT + "</title>\n</head>\n<body class=\"osa-standalone\" data-osa-theme=\"auto\">\n" + frag +
         "</body>\n</html>\n";
}

std::string label_of_score(double s) { return s >= 70 ? "High" : s >= 45 ? "Moderate" : s >= 20 ? "Low" : "Very low"; }

// group-bys of the records (the old OSA confidence_build by_group): first-seen order, then by taken (stable), empty skipped
template <class F>
J by_group(const std::vector<const OutcomeRecord *> &recs, F key, int min_samples) {
  std::vector<std::string> order;
  std::map<std::string, std::vector<const OutcomeRecord *>> g;
  for(const OutcomeRecord *r : recs) {
    std::string k = key(*r);
    if(!g.count(k)) order.push_back(k);
    g[k].push_back(r);
  }
  std::vector<J> rows;
  for(const std::string &k : order) {
    if(k.empty()) continue;
    J row = J{{"group", k}};
    J s = stats_of(g[k], min_samples).to_json();
    for(auto it = s.begin(); it != s.end(); ++it) row[it.key()] = it.value();
    rows.push_back(row);
  }
  std::stable_sort(rows.begin(), rows.end(), [](const J &a, const J &b) { return a["taken"].get<long long>() > b["taken"].get<long long>(); });
  return J(rows);
}

std::string session_group(const OutcomeRecord &r) {
  if(r.sessions.find("Pre-market") != std::string::npos) return "pre-market";
  if(r.sessions.find("After hours") != std::string::npos) return "after hours";
  return "market hours";
}

std::string cap(std::string s) {
  if(!s.empty()) s[0] = (char)std::toupper((unsigned char)s[0]);
  return s;
}
double jdv(const J &v) { return isnum(v) ? v.get<double>() : 0.0; }

}  // namespace

// ------------------------------------------------------------------------------------------------ stats
J Stats::to_json() const {
  return J{{"picks", picks}, {"taken", taken}, {"wins", wins}, {"win_rate", opt_j(win_rate)}, {"avg_win", opt_j(avg_win)},
           {"avg_loss", opt_j(avg_loss)}, {"expectancy", opt_j(expectancy)}, {"avg_dollars", opt_j(avg_dollars)},
           {"avg_r", opt_j(avg_r)}, {"r_trades", r_trades}, {"target_rate", opt_j(target_rate)}, {"stop_rate", opt_j(stop_rate)},
           {"flat_rate", opt_j(flat_rate)}, {"min_sample", min_sample}};
}

Stats stats_of(const std::vector<const OutcomeRecord *> &rows, int min_samples) {
  Stats s;
  s.picks = (long long)rows.size();
  std::vector<double> nets, wins, losses, dollars, rs;
  long long tg = 0, st = 0, fl = 0;
  for(const OutcomeRecord *r : rows) {
    if(!r->entered) continue;
    s.taken++;
    dollars.push_back(r->net_dollars);
    if(std::isfinite(r->net_pct)) {
      nets.push_back(r->net_pct);
      (r->net_pct > WIN ? wins : losses).push_back(r->net_pct);
    }
    if(std::isfinite(r->r_mult)) rs.push_back(r->r_mult);
    if(r->result == "target") tg++;
    else if(r->result == "stop") st++;
    else if(r->result == "flat") fl++;
  }
  s.wins = (long long)wins.size();
  if(!nets.empty()) {
    s.win_rate = round_n((double)wins.size() / (double)nets.size(), 4);
    s.expectancy = round_n(mean(nets), 4);
  }
  if(!wins.empty()) s.avg_win = round_n(mean(wins), 4);
  if(!losses.empty()) s.avg_loss = round_n(mean(losses), 4);
  if(s.taken) {
    s.avg_dollars = round_n(mean(dollars), 2);
    s.target_rate = round_n((double)tg / (double)s.taken, 4);
    s.stop_rate = round_n((double)st / (double)s.taken, 4);
    s.flat_rate = round_n((double)fl / (double)s.taken, 4);
  }
  s.r_trades = (long long)rs.size();
  if(!rs.empty()) s.avg_r = round_n(mean(rs), 4);
  s.min_sample = s.taken < min_samples;
  return s;
}

J Level::to_json() const {
  return J{{"score", score}, {"label", label}, {"sample", sample}, {"provisional", provisional}, {"basis", basis}};
}

Level confidence_level(const Stats &o, const std::vector<Band> &calib, int min_samples) {
  Level l;
  if(!o.taken) return l;
  double win = o.win_rate.value_or(0), exp = o.expectancy.value_or(0);
  double win_part = 55 * std::min(win / 0.60, 1.0);
  double exp_part = 30 * std::max(0.0, std::min(exp / 0.015, 1.0));
  double calib_part = 0;
  if(calib.size() >= 2 && calib.back().stats.win_rate && calib.front().stats.win_rate)
    calib_part = *calib.back().stats.win_rate > *calib.front().stats.win_rate ? 15.0 : 5.0;
  double raw = win_part + exp_part + calib_part;
  l.provisional = o.taken < min_samples;
  double score = l.provisional ? raw * ((double)o.taken / (double)min_samples) : raw;
  l.score = round_n(std::max(0.0, std::min(100.0, score)), 1);
  l.label = label_of_score(l.score) + (l.provisional ? " (provisional)" : "");
  l.sample = o.taken;
  l.basis = std::to_string(o.wins) + " wins in " + std::to_string(o.taken) + " trades" +
            (l.provisional ? ", only " + std::to_string(o.taken) + " of " + std::to_string(min_samples) + " results needed for a firm read" : "");
  return l;
}

std::optional<double> trade_score(const std::vector<const OutcomeRecord *> &rows) {
  long long k = 0, wins = 0, t1 = 0;
  double sum = 0;
  for(const OutcomeRecord *r : rows) {
    if(!r->entered || !std::isfinite(r->net_pct)) continue;
    k++;
    sum += r->net_pct;
    if(r->net_pct > WIN) wins++;
    if(r->targets_hit >= 1) t1++;
  }
  if(!k) return std::nullopt;
  double wr = (double)wins / k, avg = sum / k, t1r = (double)t1 / k;
  double score = 55 * std::min(wr / 0.60, 1.0) + 30 * std::max(0.0, std::min(avg / 0.015, 1.0)) + 15 * std::min(t1r / 0.60, 1.0);
  return round_n(std::max(0.0, std::min(100.0, score)), 1);
}

// ------------------------------------------------------------------------------------------------ the pool
Pool build_pool(const std::vector<DayOutcomes> &own, const std::vector<DayOutcomes> &seed, int own_min) {
  Pool p;
  p.own_min = own_min;
  std::map<std::string, OutcomeRecord> by;
  std::vector<std::string> order;
  std::vector<OutcomeRecord> own_recs;
  for(const DayOutcomes &d : own)
    for(auto &kv : d.sessions)
      if(kv.second.status == "final")   // a live session is not a result yet
        for(const OutcomeRecord &r : kv.second.records) {
          own_recs.push_back(r);
          if(r.session == "regular" && r.entered) p.own_taken++;
        }
  bool own_only = p.own_taken >= own_min;
  if(!own_only)
    for(const DayOutcomes &d : seed)
      for(auto &kv : d.sessions)
        for(const OutcomeRecord &r : kv.second.records) {
          if(!by.count(r.key())) order.push_back(r.key());
          by[r.key()] = r;
        }
  for(const OutcomeRecord &r : own_recs) {
    if(!by.count(r.key())) order.push_back(r.key());
    by[r.key()] = r;
  }
  for(const std::string &k : order) p.records.push_back(by[k]);
  std::stable_sort(p.records.begin(), p.records.end(), [](const OutcomeRecord &a, const OutcomeRecord &b) {
    return a.day != b.day ? a.day < b.day : a.session != b.session ? a.session < b.session : a.rank < b.rank;
  });
  p.source = own_only ? "osa" : own_recs.empty() ? "seed" : "seed+osa";
  return p;
}

std::vector<PickIn> picks_from_csv(const std::vector<CsvRow> &rows) {
  std::vector<PickIn> out;
  for(const CsvRow &r : rows) {
    PickIn p;
    p.symbol = str(r, "Ticker");
    if(p.symbol.empty()) continue;
    std::string ph = str(r, "Session_Phase");
    p.session = ph == "pre" || ph == "post" || ph == "night" ? ph : "regular";
    p.setup = str(r, "Entry_Style").empty() ? "unknown" : str(r, "Entry_Style");
    double rk = num(r, "DT_Rank");
    p.rank = std::isfinite(rk) ? (int)rk : 0;
    p.score = num(r, "Day_Trade_Score");
    out.push_back(p);
  }
  return out;
}

// ------------------------------------------------------------------------------------------------ the model
J build_confidence(const Pool &pool, const std::vector<PickIn> &picks, const std::vector<TraderTrade> &trader, const ConfOptions &o) {
  // the lookback: the newest N session days of the pool
  std::set<std::string, std::greater<std::string>> all_days;
  for(const OutcomeRecord &r : pool.records) all_days.insert(r.day);
  std::set<std::string> keep;
  int n = 0;
  for(const std::string &d : all_days) {
    if(o.lookback && n++ >= o.lookback) break;
    keep.insert(d);
  }
  std::vector<const OutcomeRecord *> regular, scored;
  for(const OutcomeRecord &r : pool.records) {
    if(!keep.count(r.day)) continue;
    if(r.session == "regular") regular.push_back(&r);
    if(!r.band.empty()) scored.push_back(&r);
  }
  int ms = o.min_samples;
  Stats overall = stats_of(regular, ms);
  static const char *BANDS[] = {"0-40", "40-55", "55-70", "70+"};
  std::vector<Band> calib;
  J calib_j = J::array();
  for(const char *b : BANDS) {
    std::vector<const OutcomeRecord *> band;
    for(const OutcomeRecord *r : regular) if(r->band == b) band.push_back(r);
    if(band.empty()) continue;
    calib.push_back({b, stats_of(band, ms)});
    J row = J{{"band", b}};
    J s = calib.back().stats.to_json();
    for(auto it = s.begin(); it != s.end(); ++it) row[it.key()] = it.value();
    calib_j.push_back(row);
  }
  Level level = confidence_level(overall, calib, ms);
  J pats = J::object();
  pats["collapse_risk"] = by_group(regular, [](const OutcomeRecord &r) { return r.collapse_risk; }, ms);
  pats["warning"] = by_group(regular, [](const OutcomeRecord &r) { return std::string(r.warnings ? "had a warning" : "no warning"); }, ms);
  pats["session"] = by_group(regular, session_group, ms);
  pats["earnings"] = by_group(regular, [](const OutcomeRecord &r) { return std::string(r.earnings ? "earnings in play" : "no earnings"); }, ms);
  pats["setup"] = by_group(regular, [](const OutcomeRecord &r) { return r.setup; }, ms);
  // the buckets: setup x band, band, setup (every session's records that have a score)
  std::map<std::string, std::vector<const OutcomeRecord *>> bk;
  for(const OutcomeRecord *r : scored) {
    bk["setup_band:" + r->setup + "|" + r->band].push_back(r);
    bk["band:" + r->band].push_back(r);
    bk["setup:" + r->setup].push_back(r);
  }
  J buckets = J::array();
  for(auto &kv : bk) {
    Stats s = stats_of(kv.second, ms);
    auto ts = trade_score(kv.second);
    std::string kind = kv.first.substr(0, kv.first.find(':')), name = kv.first.substr(kv.first.find(':') + 1);
    J row = J{{"bucket", name}, {"kind", kind}, {"confidence", opt_j(ts)}};
    J sj = s.to_json();
    for(auto it = sj.begin(); it != sj.end(); ++it) row[it.key()] = it.value();
    buckets.push_back(row);
  }
  std::vector<J> bvec(buckets.begin(), buckets.end());
  std::stable_sort(bvec.begin(), bvec.end(), [](const J &a, const J &b) { return a["taken"].get<long long>() > b["taken"].get<long long>(); });
  // the per-pick confidence: the narrowest bucket with a firm sample, else "all" scaled down
  std::vector<const OutcomeRecord *> all_scored = scored;
  J picks_j = J::array();
  for(const PickIn &p : picks) {
    std::string band = score_band(p.score);
    std::vector<std::pair<std::string, std::string>> tries;
    if(!band.empty()) tries.push_back({"setup_band:" + p.setup + "|" + band, p.setup + "|" + band});
    if(!band.empty()) tries.push_back({"band:" + band, band});
    tries.push_back({"setup:" + p.setup, p.setup});
    const std::vector<const OutcomeRecord *> *use = &all_scored;
    std::string bucket = "all";
    for(auto &t : tries) {
      auto it = bk.find(t.first);
      if(it != bk.end() && stats_of(it->second, ms).taken >= ms) { use = &it->second; bucket = t.second; break; }
    }
    Stats s = stats_of(*use, ms);
    auto ts = trade_score(*use);
    double conf = ts.value_or(0);
    bool provisional = s.taken < ms;
    if(provisional) conf = round_n(conf * (double)s.taken / (double)ms, 1);
    J row = J{{"session", p.session}, {"rank", p.rank}, {"symbol", p.symbol}, {"setup", p.setup}, {"score", std::isfinite(p.score) ? J(p.score) : J()},
              {"band", band}, {"confidence", conf}, {"label", label_of_score(conf) + (provisional ? " (provisional)" : "")},
              {"bucket", bucket}, {"sample", s.taken}, {"min_sample", provisional}, {"win_rate", opt_j(s.win_rate)},
              {"avg_r", opt_j(s.avg_r)}, {"target_rate", opt_j(s.target_rate)}, {"stop_rate", opt_j(s.stop_rate)}};
    picks_j.push_back(row);
  }
  // the trader check: osa_prod's own SIP trades by setup (trade memory)
  std::map<std::string, std::vector<const TraderTrade *>> tset;
  for(const TraderTrade &t : trader) tset[t.setup.empty() ? "unknown" : t.setup].push_back(&t);
  J trader_j = J::array();
  for(auto &kv : tset) {
    long long w = 0;
    double rs = 0;
    for(const TraderTrade *t : kv.second) {
      if(t->pnl > 0) w++;
      rs += t->r_mult;
    }
    long long k = (long long)kv.second.size();
    trader_j.push_back(J{{"setup", kv.first}, {"trades", k}, {"wins", w}, {"win_rate", round_n((double)w / k, 4)},
                         {"avg_r", round_n(rs / k, 4)}, {"min_sample", k < ms}});
  }
  // the plans (the old OSA's rule texts; the setup line is new)
  J plans = J::array();
  auto p0 = [](const J &v) { return fmtf(100 * jdv(v), 0) + "%"; };
  for(const J &row : pats["collapse_risk"])
    if(row["group"] == "High" && row["taken"].get<long long>() >= 5 && jdv(row["win_rate"]) < 0.4)
      plans.push_back("High collapse-risk picks won only " + p0(row["win_rate"]) + " of the time (" + std::to_string(row["taken"].get<long long>()) +
                      " trades): raise their day trade penalty or drop them from the list.");
  for(const J &row : pats["warning"])
    if(row["group"] == "had a warning" && row["taken"].get<long long>() >= 5 && jdv(row["win_rate"]) < 0.4)
      plans.push_back("Picks with a warning won " + p0(row["win_rate"]) + ": treat a warning as a reason to skip, not just to size down.");
  const J *best = nullptr;
  for(const J &r : pats["session"])
    if(r["taken"].get<long long>() >= 5 && (!best || jdv(r["win_rate"]) > jdv((*best)["win_rate"]))) best = &r;
  if(best)
    plans.push_back(cap((*best)["group"].get<std::string>()) + " trades are the strongest at " + p0((*best)["win_rate"]) + " (" +
                    std::to_string((*best)["taken"].get<long long>()) + " trades): weight the list toward them.");
  for(const J &row : pats["setup"])
    if(row["taken"].get<long long>() >= ms && isnum(row["avg_r"]) && row["avg_r"].get<double>() < 0)
      plans.push_back("\"" + row["group"].get<std::string>() + "\" entries averaged " + fmtf(row["avg_r"].get<double>(), 2) + " R over " +
                      std::to_string(row["taken"].get<long long>()) + " trades: review that entry style's rules.");
  if(calib.size() >= 1 && calib.back().stats.win_rate && calib.front().stats.win_rate &&
     *calib.back().stats.win_rate <= *calib.front().stats.win_rate)
    plans.push_back("A higher day trade score did not win more often yet: the score needs re-weighting once there are more results.");
  if(overall.avg_loss && *overall.avg_loss < -0.02)
    plans.push_back("The average loss is " + fmtf(100 * *overall.avg_loss, 1) +
                    "%: tighten the stop on the lower-conviction picks.");
  if(plans.empty()) plans.push_back("Keep collecting results: no pattern is strong enough yet to change the rules.");
  std::set<std::string> days;
  for(const OutcomeRecord *r : regular) days.insert(r->day);
  J m = J::object();
  m["schema"] = "sip_confidence/2";
  m["overall"] = overall.to_json();
  m["confidence"] = level.to_json();
  m["calibration"] = calib_j;
  m["patterns"] = pats;
  m["plans"] = plans;
  m["days"] = days.size();
  m["first_day"] = days.empty() ? J() : J(*days.begin());
  m["last_day"] = days.empty() ? J() : J(*days.rbegin());
  m["records"] = regular.size();
  m["source"] = pool.source;
  m["own_taken"] = pool.own_taken;
  m["own_min"] = pool.own_min;
  m["min_samples"] = ms;
  m["lookback"] = o.lookback;
  m["buckets"] = J(bvec);
  m["picks"] = picks_j;
  m["trader_check"] = trader_j;
  m["generated"] = o.generated;
  return m;
}

// ------------------------------------------------------------------------------------------------ the confidence page
static std::string rate_table(const std::string &id, const std::string &label, const J &rows) {
  std::vector<Col> cols = {{label, label, "text"}, {"Trades", "Trades", "int"}, {"Win rate", "Win rate", "pct"},
                           {"Avg R", "Avg R", "dec2"}, {"Avg win", "Avg win", "spct"}, {"Avg loss", "Avg loss", "spct"}};
  std::vector<J> recs;
  for(const J &r : rows)
    recs.push_back(J{{label, r["group"]}, {"Trades", r["taken"]}, {"Win rate", r["win_rate"]}, {"Avg R", r["avg_r"]},
                     {"Avg win", r["avg_win"]}, {"Avg loss", r["avg_loss"]}});
  return table(id, cols, recs, "Trades", true, "No data yet.");
}

std::string render_confidence(const J &m, const std::string &generated) {
  const J &c = m["confidence"], &o = m["overall"];
  double score = isnum(c["score"]) ? c["score"].get<double>() : 0;
  std::vector<J> calib;
  for(const J &r : m["calibration"])
    calib.push_back(J{{"Score band", r["band"]}, {"Trades", r["taken"]}, {"Win rate", r["win_rate"]}, {"Avg R", r["avg_r"]},
                      {"Avg result", r["expectancy"]}});
  std::vector<Col> calib_cols = {{"Score band", "Score band", "text"}, {"Trades", "Trades", "int"}, {"Win rate", "Win rate", "pct"},
                                 {"Avg R", "Avg R", "dec2"}, {"Avg result", "Avg result", "spct"}};
  std::string plans;
  for(const J &p : m["plans"]) plans += "<li>" + esc(jtext(p)) + "</li>";
  std::string first = m["first_day"].is_null() ? "" : "(" + esc(jtext(m["first_day"])) + " to " + esc(jtext(m["last_day"])) + ")";
  std::string hero = std::string("<section class=\"osa-hero\">\n<div>\n<h1>") + esc(CONFIDENCE_TITLE) + "</h1>\n"
    "<div class=\"osa-badges\">" + badge(jtext(c["label"]), score >= 45 ? "osa-buy" : score >= 20 ? "osa-warn" : "osa-sell", true) + "</div>\n"
    "<p class=\"osa-why\">" + esc(jtext(c["basis"])) + ". Over " + jtext(m["days"]) + " session(s)\n" + first + ",\n" +
    jtext(o["taken"]) + " trades taken, win rate " + hpct(o["win_rate"], 0) + ",\naverage result " + hpct(o["expectancy"], 1, true) +
    " per trade.</p>\n</div>\n<div class=\"osa-hero-side\">\n"
    "<div class=\"osa-ring\" style=\"--p:" + fmtf(score, 0) + "\" title=\"Confidence 0-100\">\n"
    "<div><b>" + fmtf(score, 0) + "</b><span>confidence</span></div></div>\n"
    "<span class=\"osa-muted\">Updated " + esc(generated) + "</span>\n</div></section>";
  // today's picks
  std::vector<J> picks;
  for(const J &p : m["picks"])
    picks.push_back(J{{"#", p["rank"]}, {"Ticker", p["symbol"]}, {"Session", p["session"]}, {"Setup", p["setup"]}, {"Score", p["score"]},
                      {"Confidence", p["confidence"]}, {"Bucket", p["bucket"]}, {"Trades", p["sample"]}, {"Win rate", p["win_rate"]},
                      {"Avg R", p["avg_r"]}, {"Sample", p["min_sample"].get<bool>() ? "under minimum" : "ok"}});
  std::vector<Col> pick_cols = {{"#", "#", "int"}, {"Ticker", "Ticker", "text"}, {"Session", "Session", "text"}, {"Setup", "Setup", "text"},
                                {"Score", "Score", "score"}, {"Confidence", "Confidence", "score"}, {"Bucket", "Bucket", "text"},
                                {"Trades", "Trades", "int"}, {"Win rate", "Win rate", "pct"}, {"Avg R", "Avg R", "dec2"},
                                {"Sample", "Sample", "text"}};
  // the setup x score band buckets
  std::vector<J> bks;
  for(const J &b : m["buckets"])
    if(b["kind"] == "setup_band")
      bks.push_back(J{{"Bucket", b["bucket"]}, {"Trades", b["taken"]}, {"Win rate", b["win_rate"]}, {"Avg R", b["avg_r"]},
                      {"Target", b["target_rate"]}, {"Stop", b["stop_rate"]}, {"Flat", b["flat_rate"]}, {"Confidence", b["confidence"]},
                      {"Sample", b["min_sample"].get<bool>() ? "under minimum" : "ok"}});
  std::vector<Col> bk_cols = {{"Bucket", "Setup | score band", "text"}, {"Trades", "Trades", "int"}, {"Win rate", "Win rate", "pct"},
                              {"Avg R", "Avg R", "dec2"}, {"Target", "Hit target", "pct"}, {"Stop", "Hit stop", "pct"},
                              {"Flat", "Flat", "pct"}, {"Confidence", "Confidence", "score"}, {"Sample", "Sample", "text"}};
  const J &pat = m["patterns"];
  std::string ms = jtext(m["min_samples"]);
  std::string body = crumbs(CONFIDENCE_TITLE) + "\n" + hero + "\n<div class=\"osa-grid\">\n<section class=\"osa-card\"><h2>Overall</h2><dl class=\"osa-kv\">\n"
    "<dt>Trades taken</dt><dd>" + jtext(o["taken"]) + " of " + jtext(o["picks"]) + "</dd>\n"
    "<dt>Win rate</dt><dd>" + hpct(o["win_rate"], 0) + "</dd>\n"
    "<dt>Average win</dt><dd>" + hpct(o["avg_win"], 1, true) + "</dd>\n"
    "<dt>Average loss</dt><dd>" + hpct(o["avg_loss"], 1, true) + "</dd>\n"
    "<dt>Expectancy / trade</dt><dd>" + hpct(o["expectancy"], 2, true) + "</dd>\n"
    "<dt>Average R / trade</dt><dd>" + (isnum(o["avg_r"]) ? fmtf(o["avg_r"].get<double>(), 2) : std::string("&ndash;")) + "</dd>\n"
    "<dt>Hit target / stop / flat</dt><dd>" + hpct(o["target_rate"], 0) + " / " + hpct(o["stop_rate"], 0) + " / " + hpct(o["flat_rate"], 0) + "</dd>\n"
    "</dl></section>\n<section class=\"osa-card\"><h2>Score calibration</h2>\n"
    "<p class=\"osa-small\">Does a higher day trade score really win more often?</p>\n" +
    table("osa-calib", calib_cols, calib, "Score band", false, "No data yet.") + "\n</section>\n</div>\n"
    "<section class=\"osa-card osa-wide\" style=\"margin-top:16px\"><h2>Today's picks</h2>\n"
    "<p class=\"osa-small\">Each pick's confidence (0-100) comes from the past results of its setup and score band; when that\n"
    "bucket has fewer than " + ms + " trades the wider band, then the setup, then all results are used, and a pick with\n"
    "fewer than " + ms + " results behind it is marked under the minimum and scaled down.</p>\n" +
    table("osa-conf-picks", pick_cols, picks, "#", false, "No list yet today.") + "\n</section>\n"
    "<section class=\"osa-card osa-wide\" style=\"margin-top:16px\"><h2>By setup and score band</h2>\n" +
    table("osa-conf-buckets", bk_cols, bks, "Trades", true, "No data yet.") + "\n</section>\n"
    "<h2 style=\"margin-top:22px\">Results by group</h2>\n<div class=\"osa-grid\">\n"
    "<section class=\"osa-card\"><h2>By setup</h2>" + rate_table("osa-pat-setup", "Setup", pat["setup"]) + "</section>\n"
    "<section class=\"osa-card\"><h2>By collapse risk</h2>" + rate_table("osa-pat-risk", "Collapse risk", pat["collapse_risk"]) + "</section>\n"
    "<section class=\"osa-card\"><h2>Warning vs none</h2>" + rate_table("osa-pat-warn", "Group", pat["warning"]) + "</section>\n"
    "<section class=\"osa-card\"><h2>By session</h2>" + rate_table("osa-pat-sess", "Session", pat["session"]) + "</section>\n"
    "<section class=\"osa-card\"><h2>Earnings in play</h2>" + rate_table("osa-pat-earn", "Group", pat["earnings"]) + "</section>\n"
    "</div>\n<section class=\"osa-card osa-wide\" style=\"margin-top:16px\"><h2>Plan to maximize gains and minimize losses</h2>\n"
    "<ul class=\"osa-dt-rules\">" + plans + "</ul></section>\n"
    "<p class=\"osa-note\">Rules based and explainable: every number comes from the recorded results of past day trade lists,\n"
    "each pick replayed to its plan on that session's bars at a fixed share size. A higher day trade score should win more\n"
    "often and the stop should cap the losses; the plans above say what the results suggest changing for people to review.\n"
    "The model does not retrain itself. Not financial advice.</p>\n";
  return fragment("confidence", body);
}

// ------------------------------------------------------------------------------------------------ session scores
namespace {
std::string label_of(const std::string &p) {
  if(p == "night") return "Overnight";
  if(p == "pre") return "Pre-market";
  if(p == "regular") return "Day";
  return "After-hours";
}
J trade_json(const OutcomeRecord &r) {
  return J{{"Rank", r.rank}, {"Ticker", r.symbol}, {"Outcome", r.outcome}, {"Why", r.why}, {"Entered", r.entered},
           {"Net_Pct", std::isfinite(r.net_pct) ? J(r.net_pct) : J()}, {"Net_Dollars", r.net_dollars}, {"Targets_Hit", r.targets_hit},
           {"Stopped", r.stopped}, {"Result", r.result}, {"R", std::isfinite(r.r_mult) ? J(round_n(r.r_mult, 2)) : J()}};
}
void summarize(J &o, const std::vector<const OutcomeRecord *> &trades, long long picks) {
  std::vector<double> nets;
  double dollars = 0;
  bool any_d = false;
  long long wins = 0;
  for(const OutcomeRecord *t : trades) {
    if(!t->entered || !std::isfinite(t->net_pct)) continue;
    nets.push_back(t->net_pct);
    if(t->net_pct > WIN) wins++;
    if(t->net_dollars != 0) { dollars += t->net_dollars; any_d = true; }
  }
  o["picks"] = picks;
  o["taken"] = (long long)nets.size();
  o["wins"] = wins;
  o["win_rate"] = nets.empty() ? J() : J(round_n((double)wins / (double)nets.size(), 4));
  o["avg_result"] = nets.empty() ? J() : J(round_n(mean(nets), 4));
  o["net_dollars"] = any_d ? J(round_n(dollars, 2)) : J(0);
  auto s = trade_score(trades);
  o["score"] = s ? J(*s) : J();
}
}  // namespace

J build_session_scores(const std::vector<DayOutcomes> &own, const std::vector<DayOutcomes> &seed, const std::string &updated, int shares) {
  std::map<std::string, std::map<std::string, const SessionReplay *>> days;
  for(const DayOutcomes &d : seed)
    for(auto &kv : d.sessions) days[d.day][kv.first] = &kv.second;
  for(const DayOutcomes &d : own)
    for(auto &kv : d.sessions)
      if(kv.second.status != "waiting" || !days[d.day].count(kv.first)) days[d.day][kv.first] = &kv.second;
  J out_days = J::object();
  std::vector<std::string> keys;
  for(auto &kv : days) keys.push_back(kv.first);
  std::sort(keys.rbegin(), keys.rend());
  for(const std::string &day : keys) {
    if((int)out_days.size() >= HISTORY_DAYS) break;
    J sessions = J::object();
    std::vector<const OutcomeRecord *> pooled;
    long long picks = 0, scored = 0;
    bool all_final = true, any_live = false, holiday = true;
    std::string upd;
    for(const char *ph : PHASES) {
      auto it = days[day].find(ph);
      if(it == days[day].end()) continue;
      const SessionReplay &s = *it->second;
      std::vector<const OutcomeRecord *> trades;
      for(const OutcomeRecord &r : s.records) trades.push_back(&r);
      J e = J{{"phase", ph}, {"label", label_of(ph)}, {"status", s.status}, {"list_time", s.list_time.empty() ? J() : J(s.list_time)},
              {"updated", s.updated}, {"source", s.source}};
      J tj = J::array();
      for(const OutcomeRecord *r : trades) tj.push_back(trade_json(*r));
      e["trades"] = tj;
      e["missing"] = s.missing;
      summarize(e, trades, s.picks);
      if(s.status == "final" || s.status == "no list") e["final"] = true;
      if(s.status != "no list") holiday = false;
      if(!s.updated.empty()) upd = std::max(upd, s.updated);
      sessions[ph] = e;
      if(std::string(ph) != "night") {
        pooled.insert(pooled.end(), trades.begin(), trades.end());
        picks += s.picks;
        if(!(s.status == "final" || s.status == "no list")) all_final = false;
        if(s.status == "live" || s.status == "final") any_live = true;
        if(!e["score"].is_null()) scored++;
      }
    }
    if(holiday) continue;
    J comb = J{{"phase", "day"}, {"label", "Combined"}};
    summarize(comb, pooled, picks);
    comb["status"] = all_final ? "final" : any_live ? "live" : "waiting";
    comb["sessions_scored"] = scored;
    out_days[day] = J{{"day", day}, {"sessions", sessions}, {"combined", comb}, {"updated", upd.empty() ? updated : upd}};
  }
  // the averages over the newest SHOWN_DAYS days, final sessions only
  std::vector<std::string> shown;
  for(auto it = out_days.begin(); it != out_days.end(); ++it) shown.push_back(it.key());
  std::sort(shown.rbegin(), shown.rend());
  if(shown.size() > (size_t)SHOWN_DAYS) shown.resize(SHOWN_DAYS);
  J avg = J::object();
  for(std::string ph : {"night", "pre", "regular", "post", "day"}) {
    std::vector<double> sc;
    long long taken = 0;
    for(const std::string &d : shown) {
      const J &rec = out_days[d];
      J s = ph == "day" ? rec["combined"] : (rec["sessions"].contains(ph) ? rec["sessions"][ph] : J());
      if(s.is_object() && s["status"] == "final" && isnum(s["score"])) {
        sc.push_back(s["score"].get<double>());
        taken += s["taken"].get<long long>();
      }
    }
    avg[ph] = J{{"avg_score", sc.empty() ? J() : J(round_n(mean(sc), 1))}, {"days", (long long)sc.size()}, {"taken", taken}};
  }
  return J{{"days", out_days}, {"updated", updated}, {"shares", shares}, {"averages", avg}};
}

static std::string plural(long long n, const char *w) { return std::to_string(n) + " " + w + (n == 1 ? "" : "s"); }

static std::string score_card(const J &s, long long shares, bool pub) {
  std::string status = s.contains("status") && s["status"].is_string() ? s["status"].get<std::string>() : "", label, cls;
  if(status == "final") { label = "Final"; cls = "osa-buy"; }
  else if(status == "live") { label = "Live"; cls = "osa-warn"; }
  else if(status == "waiting") label = "Not started";
  else if(status == "no list") label = "No list";
  else label = status;
  J score = s.contains("score") ? s["score"] : J();
  std::string ring = !isnum(score) ? "<div class=\"osa-ring\" style=\"--p:0\" title=\"Score 0-100\"><div><b>&ndash;</b><span>score</span></div></div>"
                                   : "<div class=\"osa-ring\" style=\"--p:" + fmtf(score.get<double>(), 0) + "\" title=\"Score 0-100\"><div><b>" +
                                         fmtf(score.get<double>(), 0) + "</b><span>score</span></div></div>";
  long long picks = s.value("picks", 0LL), taken = s.value("taken", 0LL), wins = s.value("wins", 0LL);
  std::string basis;
  if(status == "waiting") basis = "The session has not started yet.";
  else if(!picks) basis = status == "no list" ? "No list was made for this session." : "No list for this session yet.";
  else if(!taken) basis = std::to_string(picks) + " picks, none traded yet: no price dipped to its start position.";
  else basis = plural(wins, "win") + " in " + plural(taken, "trade") + " from " + plural(picks, "pick") + (status == "live" ? " (so far)" : "") + ".";
  std::string since = s.contains("list_time") && s["list_time"].is_string()
                          ? "<dt>List from</dt><dd style='white-space:nowrap'>" + esc(s["list_time"].get<std::string>()) + " ET</dd>" : "";
  std::string net = pub ? "" : "<dt>Net, " + commas(shares) + " sh</dt><dd>" + (taken ? money(s["net_dollars"]) : std::string("&ndash;")) + "</dd>";
  return "<section class=\"osa-card\"><h2>" + esc(jtext(s.value("label", J("")))) + " " + badge(label, cls) + "</h2>\n"
         "<div style=\"display:flex;gap:16px;align-items:center;flex-wrap:wrap\">" + ring + "\n"
         "<p class=\"osa-small\" style=\"flex:1;min-width:140px\">" + esc(basis) + "</p></div>\n<dl class=\"osa-kv\">\n"
         "<dt>Picks / traded</dt><dd>" + std::to_string(picks) + " / " + std::to_string(taken) + "</dd>\n"
         "<dt>Win rate</dt><dd>" + hpct(s.value("win_rate", J()), 0) + "</dd>\n"
         "<dt>Average result</dt><dd>" + hpct(s.value("avg_result", J()), 1, true) + "</dd>\n" + net + "\n" + since + "</dl></section>";
}

std::string render_session_scores(const J &store, const std::string &generated, bool pub) {
  long long shares = store.value("shares", 1000LL);
  std::vector<std::string> days;
  for(auto it = store["days"].begin(); it != store["days"].end(); ++it) days.push_back(it.key());
  std::sort(days.rbegin(), days.rend());
  if(days.empty())
    return fragment("sessions", std::string("<h2 id=\"session-scores\">") + esc(SESSIONS_TITLE) + "</h2>\n"
                    "<p class=\"osa-muted\">No session has been scored yet. The scores start with the first pre-market list of a trading day.</p>");
  const J &latest = store["days"][days[0]];
  std::string cards;
  for(const char *p : PHASES) if(latest["sessions"].contains(p)) cards += score_card(latest["sessions"][p], shares, pub);
  cards += score_card(latest["combined"], shares, pub);
  static const std::vector<std::pair<std::string, std::string>> LABELS = {
      {"night", "Overnight"}, {"pre", "Pre-market"}, {"regular", "Day"}, {"post", "After-hours"}, {"day", "Combined"}};
  std::vector<J> rows;
  for(size_t i = 0; i < days.size() && i < (size_t)SHOWN_DAYS; i++) {
    const J &rec = store["days"][days[i]];
    J row = J{{"Day", days[i]}};
    for(auto &kl : LABELS) {
      J s = kl.first == "day" ? rec["combined"] : (rec["sessions"].contains(kl.first) ? rec["sessions"][kl.first] : J());
      J sc;
      std::string tr;
      if(s.is_object()) {
        if(s["status"] == "waiting") tr = "not started";
        else {
          tr = s.value("picks", 0LL) ? std::to_string(s.value("taken", 0LL)) + " of " + std::to_string(s.value("picks", 0LL)) : "no list";
          if(s["status"] == "live") tr += " (live)";
          sc = s["score"];
        }
      }
      row[kl.first + "_score"] = sc;
      row[kl.first + "_trades"] = tr;
    }
    rows.push_back(row);
  }
  std::vector<Col> cols = {{"Day", "Day", "date"}};
  for(auto &kl : LABELS) { cols.push_back({kl.first + "_score", kl.second, "score"}); cols.push_back({kl.first + "_trades", "Traded", "text"}); }
  std::string avg;
  for(auto &kl : LABELS) {
    J a = store["averages"].contains(kl.first) ? store["averages"][kl.first] : J();
    if(a.is_object() && isnum(a["avg_score"]))
      avg += "<dt>" + esc(kl.second) + "</dt><dd>" + fmtf(a["avg_score"].get<double>(), 0) + " over " + jtext(a["days"]) + " day(s), " +
             jtext(a["taken"]) + " trades</dd>";
    else avg += "<dt>" + esc(kl.second) + "</dt><dd>&ndash;</dd>";
  }
  std::string body = std::string("<h2 id=\"session-scores\">") + esc(SESSIONS_TITLE) + " &mdash; " + esc(days[0]) + "</h2>\n"
    "<p class=\"osa-sub\">How each session's day trade list is doing, replayed to the plan on that session's own\n"
    "bars at a fixed " + commas(shares) + " shares a pick. Updated every hour; a session's score is final once the session has ended\n"
    "and does not change after that. Updated " + esc(generated) + "</p>\n"
    "<div class=\"osa-grid\" style=\"grid-template-columns:repeat(auto-fit,minmax(230px,1fr))\">" + cards + "</div>\n"
    "<section class=\"osa-card osa-wide\" style=\"margin-top:16px\"><h2>Last " + std::to_string(std::min<size_t>(days.size(), SHOWN_DAYS)) +
    " trading day(s)</h2>\n" + table("osa-sess-hist", cols, rows, "Day", true, "No days scored yet.") + "\n"
    "<h2 style=\"margin-top:16px\">Average final score</h2>\n"
    "<p class=\"osa-small\">Over the days shown, final sessions only, so one bad session is seen next to the others.</p>\n"
    "<dl class=\"osa-kv\" style=\"max-width:520px\">" + avg + "</dl></section>\n"
    "<p class=\"osa-note\">Each score is 0-100: up to 55 for the win rate (60% or better scores full), up to 30 for the average\n"
    "result per trade (+1.5% or better), up to 15 for how often a trade reached Target 1 (60% or better). The combined\n"
    "score pools every trade of the day, so a session with more trades counts for more. The pre-market and after-hours\n"
    "lists are replayed from the time their first list of the session was made, the day list from the 9:30 open; a live\n"
    "session marks any open position at the last price. Few trades make a score shaky: read it with the trade count next\n"
    "to it. An estimate from past bars with no fees or slippage, not financial advice.</p>\n";
  return fragment("sessions", body);
}

std::vector<std::string> write_confidence_files(const std::string &root, const J &model, const std::string &generated) {
  std::vector<std::string> out;
  std::string v = root + "/screeners/sip/validation/";
  std::string frag = render_confidence(model, generated);
  if(atomic_write(v + "sip_confidence.json", model.dump(2) + "\n")) out.push_back("screeners/sip/validation/sip_confidence.json");
  if(atomic_write(v + "sip_confidence.inc.html", frag)) out.push_back("screeners/sip/validation/sip_confidence.inc.html");
  if(atomic_write(v + "sip_confidence.html", standalone(CONFIDENCE_TITLE, frag, CONFIDENCE_DESCRIPTION)))
    out.push_back("screeners/sip/validation/sip_confidence.html");
  return out;
}

std::vector<std::string> write_session_score_files(const std::string &root, const J &store, const std::string &generated) {
  std::vector<std::string> out;
  std::string v = root + "/screeners/sip/validation/";
  std::string frag = render_session_scores(store, generated, false);
  if(atomic_write(v + "sip_session_scores.json", store.dump(2) + "\n")) out.push_back("screeners/sip/validation/sip_session_scores.json");
  if(atomic_write(v + "sip_session_scores.inc.html", frag)) out.push_back("screeners/sip/validation/sip_session_scores.inc.html");
  if(atomic_write(v + "sip_session_scores_public.inc.html", render_session_scores(store, generated, true)))
    out.push_back("screeners/sip/validation/sip_session_scores_public.inc.html");
  if(atomic_write(v + "sip_session_scores.html", standalone(SESSIONS_TITLE, frag, SESSIONS_DESCRIPTION)))
    out.push_back("screeners/sip/validation/sip_session_scores.html");
  return out;
}

}  // namespace osa::sipconf
