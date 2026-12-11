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

// ----------------------------------------------------------- //
// driver_finviz_check.h: the standing Finviz check after each publish in
// C++ (finviz_picks.after_run's check part; finviz_picks.py stays the
// development version). The session's top gainers and losers from Finviz
// Elite (pre / regular: one overview export a side sorted by change;
// after 16:00 one after-hours export for both), each against the run:
// listed / analyzed-not-listed / screened-not-analyzed / missed, with
// whether it is tradable (the feed's rules without the change floor):
//   screeners/sip/validation/finviz_check/<day>.jsonl, learning.jsonl
//   var/osa_sip_run_cpp/finviz_check_state.json
// The hot picks feed (default off; on: OSA_FINVIZ_PICKS=on or the file
// var/osa_sip_run_cpp/finviz_picks.on): of the session's top gainers, the
// ones that pass the tradable rules (the change floor too), up to
// sip.finviz_picks_max, become hot picks (picks/requests.jsonl, source
// finviz:<screen>, this session, until its end); its own picks that left
// that top are removed; a manual pick or a manual remove always wins
// (finviz_picks.feed). The next run analyzes them.
// ----------------------------------------------------------- //
#ifndef OSA_SIP_DRIVER_FINVIZ_CHECK_H
#define OSA_SIP_DRIVER_FINVIZ_CHECK_H

#include "finviz.h"
#include "ledger.h"
#include "picks.h"
#include "sip_run_etf.h"

namespace sipdriver {

struct FvRow { long long rank = 0; std::string ticker, company, industry, country; double price = NAN, change = NAN, volume = NAN; };

// finviz_picks.switch: (on, why)
inline std::pair<bool, std::string> fv_switch(const std::string &var, const std::string &part) {
  const char *name = part == "picks" ? "OSA_FINVIZ_PICKS" : "OSA_FINVIZ_CHECK";
  const char *ev = getenv(name);
  std::string v = ev ? ev : "";
  v = pstrip(v);
  for(auto &c : v) c = (char)std::tolower((unsigned char)c);
  if(v == "off" || v == "0" || v == "no") return {false, name};
  if(v == "on" || v == "1" || v == "yes") return {true, name};
  if(file_exists(var + "/osa_sip_run_cpp/finviz_" + part + ".off")) return {false, "finviz_" + part + ".off"};
  if(file_exists(var + "/osa_sip_run_cpp/finviz_" + part + ".on")) return {true, "finviz_" + part + ".on"};
  return {part == "check", "default"};
}

// finviz_picks.normalize of an export (text rows, header first)
inline std::vector<FvRow> fv_normalize(const std::vector<std::vector<std::string>> &rows, const std::string &phase, const std::string &side) {
  std::vector<FvRow> out;
  if(rows.empty()) return out;
  const auto &h = rows[0];
  auto col = [&](const char *n) -> int { for(size_t i = 0; i < h.size(); i++) if(h[i] == n) return (int)i; return -1; };
  int ct = col("Ticker");
  if(ct < 0) return out;
  // a column pandas reads as numbers (every non-empty cell a number): its cells as pandas parses them, else parse_number
  auto numeric_col = [&](int c) {
    if(c < 0) return false;
    bool any = false;
    for(size_t r = 1; r < rows.size(); r++) {
      std::string s = c < (int)rows[r].size() ? osafetch::trim(rows[r][(size_t)c]) : "";
      if(s.empty()) continue;
      any = true;
      if(std::isnan(osafetch::to_numeric(s))) return false;
    }
    return any;
  };
  auto cellnum = [&](int c, size_t r, bool numeric) -> double {
    if(c < 0) return NAN;
    std::string s = c < (int)rows[r].size() ? rows[r][(size_t)c] : "";
    if(numeric) return osafetch::trim(s).empty() ? NAN : osafetch::pandas_xstrtod(osafetch::trim(s));
    return osafetch::parse_number(s);
  };
  bool ah = phase == "post" && col("After-Hours Change") >= 0;
  int cchg = ah ? col("After-Hours Change") : col("Change"), cpr = col("Price"), cvol = ah ? col("After-Hours Volume") : col("Volume");
  int cclose = ah ? col("After-Hours Close") : -1;
  bool nchg = numeric_col(cchg), npr = numeric_col(cpr), nvol = numeric_col(cvol), nclose = numeric_col(cclose);
  std::set<std::string> seen;
  for(size_t r = 1; r < rows.size(); r++) {
    FvRow x;
    std::string t = ct < (int)rows[r].size() ? rows[r][(size_t)ct] : "";
    x.ticker = upper(pstrip(t.empty() ? std::string("nan") : t));
    auto text = [&](const char *n) { int c = col(n); if(c < 0) return std::string(""); std::string s = c < (int)rows[r].size() ? rows[r][(size_t)c] : "";
                                     return s.empty() ? std::string("nan") : s; };
    x.company = text("Company"); x.industry = text("Industry"); x.country = text("Country");
    x.change = cellnum(cchg, r, nchg);
    if(ah) {
      double close = cclose >= 0 ? cellnum(cclose, r, nclose) : NAN;
      x.price = close > 0 ? close : (cpr >= 0 ? cellnum(cpr, r, npr) : 0.0);
    } else x.price = cellnum(cpr, r, npr);
    x.volume = cellnum(cvol, r, nvol);
    if(x.ticker.empty()) continue;
    if(!seen.insert(x.ticker).second) continue;          // drop_duplicates('Ticker'): the first
    if(std::isnan(x.change)) continue;
    if(side == "gainers" ? !(x.change > 0) : !(x.change < 0)) continue;
    out.push_back(x);
  }
  std::stable_sort(out.begin(), out.end(), [&](const FvRow &a, const FvRow &b) {
    if(a.change != b.change) return side == "gainers" ? a.change > b.change : a.change < b.change;
    return a.ticker < b.ticker;
  });
  for(size_t i = 0; i < out.size(); i++) out[i].rank = (long long)i + 1;
  return out;
}

struct FvTables { std::vector<FvRow> gainers, losers; int requests = 0; std::vector<std::string> errors; };

inline std::vector<std::vector<std::string>> fv_get(const std::string &url, const std::string &token, FvTables &t) {
  t.requests++;
  try {
    std::string body;
    const char *rp = getenv("OSA_FINVIZ_CHECK_REPLAY");       // tests: the exports from files (v<view>_<filter>.csv)
    if(rp && *rp) {
      auto param = [&](const std::string &k) {
        size_t a = url.find("?" + k + "=");
        if(a == std::string::npos) a = url.find("&" + k + "=");
        if(a == std::string::npos) return std::string();
        a += k.size() + 2;
        size_t b = url.find('&', a);
        return url.substr(a, b == std::string::npos ? std::string::npos : b - a);
      };
      bool ok;
      body = slurp_file(std::string(rp) + "/v" + param("v") + "_" + param("f") + ".csv", ok);
      if(!ok) throw osafetch::FetchError("no replay file");
    } else body = osafetch::http_get(url, {"User-Agent: OSA market data (Finviz Elite export)"}, 20.0, {token});
    if(osafetch::trim(body).empty()) return {{"Ticker"}};
    auto rows = osafetch::csv_rows(body);
    if(rows.empty() || std::find(rows[0].begin(), rows[0].end(), "Ticker") == rows[0].end())
      throw osafetch::FetchError("no table in the export (check the auth token, subscription or filters)");
    auto no = std::find(rows[0].begin(), rows[0].end(), "No.");
    if(no != rows[0].end()) {
      size_t k = (size_t)(no - rows[0].begin());
      for(auto &r : rows) if(k < r.size()) r.erase(r.begin() + (long)k);
    }
    return rows;
  } catch(const std::exception &e) {
    std::string m = e.what();
    for(size_t p; !token.empty() && (p = m.find(token)) != std::string::npos;) m.replace(p, token.size(), "***");
    t.errors.push_back(std::string("FetchError: ") + m);
    return {};
  }
}

inline FvTables fv_fetch(const std::string &phase, const std::string &token, bool losers) {
  FvTables t;
  auto url = [&](int view, const std::string &f, const std::string &sort, const std::string &cols) {
    std::vector<std::pair<std::string, std::string>> q = {{"v", std::to_string(view)}, {"f", f}, {"auth", token}};
    if(!cols.empty()) q.push_back({"c", cols});
    if(!sort.empty()) q.push_back({"o", sort});
    return std::string(osafetch::EXPORT_URL) + "?" + osafetch::query(q);
  };
  if(phase == "post") {
    auto rows = fv_get(url(152, "sh_avgvol_o50", "", "1,2,3,4,5,6,61,63,64,65,66,67,71,72,141"), token, t);
    t.gainers = fv_normalize(rows, phase, "gainers");
    t.losers = fv_normalize(rows, phase, "losers");
    return t;
  }
  t.gainers = fv_normalize(fv_get(url(111, "ta_change_u", "-change", ""), token, t), phase, "gainers");
  if(losers) t.losers = fv_normalize(fv_get(url(111, "ta_change_d", "change", ""), token, t), phase, "losers");
  return t;
}

struct FvRules {
  ojson p;
  siprun::EtfRule etf;
  std::map<std::string, std::string> down;
  std::set<std::string> held;
  double min_price = 1.0;
  // Rules.why_not(row, change_floor): the check passes false, the feed true
  std::string why_not(const FvRow &r, bool change_floor = false) const {
    auto ok = [](double v) { return !std::isnan(v); };
    if(change_floor) {
      double floor = p["finviz_picks_min_change"].get<double>();
      if(!ok(r.change)) return "no change";
      if(r.change < floor) {
        char b[96];
        snprintf(b, sizeof b, "change %+.1f%% under %.0f%%", r.change * 100.0, floor * 100.0);
        return b;
      }
    }
    if(!ok(r.price) || r.price < min_price) {
      std::string pr = ok(r.price) ? siprun::py_repr(r.price) : "nan";
      return "price " + pr + " under " + siprun::fmtf(min_price, 2);
    }
    double mdv = p["finviz_picks_min_dollar_volume"].get<double>();
    if(!ok(r.volume)) return "no volume";
    double dv = r.price * r.volume;
    if(std::isnan(dv)) return "no volume";
    if(dv < mdv) return "dollar volume " + siprun::commas(siprun::fmtf(dv, 0)) + " under " + siprun::commas(siprun::fmtf(mdv, 0));
    siprun::Row row = siprun::json::object();
    row["Ticker"] = r.ticker; row["Company"] = r.company; row["Industry"] = r.industry;
    std::string why = etf.exclusion(row);
    if(!why.empty()) return why;
    auto d = down.find(r.ticker);
    if(d != down.end()) return d->second + " news";
    if(held.count(r.ticker)) return "held in the account (trader ledger)";
    return "";
  }
};

inline std::set<std::string> held_tickers(const std::string &root, const std::string &day) {
  std::set<std::string> out;
  std::error_code ec;
  for(auto &api : std::filesystem::directory_iterator(root + "/trading", ec)) {
    if(!api.is_directory()) continue;
    for(const char *mode : {"paper", "live"}) {
      std::string f = api.path().string() + "/" + mode + "/" + day + ".jsonl";
      if(!file_exists(f)) continue;
      try {
        auto st = otr::ledger::fold(otr::ledger::read_records(f));
        for(auto &h : st.held()) out.insert(h.first);
      } catch(...) {}
    }
  }
  return out;
}

// finviz_picks.feed: the feed's picks = the session's top sip.finviz_picks_max tradable gainers now. Each one without an
// active pick is added (finviz:<screen>, this session, until its end); the feed's own picks of this screen that left
// that top are removed (a feed remove drops its own picks only; a manual pick is never touched). A ticker with an
// active pick of another source or kept out by a manual remove is skipped and does not count.
// {"written": [...], "removed": [...], "kept": [...], "skipped": {ticker: why}}
inline ojson fv_feed(const std::string &root, const std::vector<FvRow> &gainers, const std::string &phase, const FvRules &rules,
                     sj::picks::Naive now) {
  namespace pk = sj::picks;
  static const std::map<std::string, std::string> SCREENS = {{"pre", "premarket_gainers"}, {"regular", "gainers"}, {"post", "afterhours_gainers"}};
  std::string screen = SCREENS.count(phase) ? SCREENS.at(phase) : "gainers";
  std::string source = "finviz:" + screen;
  auto st = pk::fold_state(pk::read_requests(root), now);
  std::set<std::string> mine, other;
  std::map<std::string, std::string> other_source;
  for(auto &p : st.first) {
    std::string t = pk::s_of(p, "ticker"), src = pk::s_of(p, "source");
    if(src == source) mine.insert(t);
    else { other.insert(t); if(!other_source.count(t)) other_source[t] = src; }
  }
  ojson out = ojson::object();
  ojson written = ojson::array(), removed = ojson::array(), kept = ojson::array(), skipped = ojson::object();
  long long n = (long long)rules.p["finviz_picks_max"].get<double>();
  std::vector<std::string> want;
  std::vector<pk::J> reqs;
  std::string screen_words = screen;
  for(auto &c : screen_words) if(c == '_') c = ' ';
  for(auto &r : gainers) {
    if((long long)want.size() >= n) break;
    const std::string &t = r.ticker;
    std::string why = rules.why_not(r, true);
    if(why.empty() && other.count(t)) why = "already a hot pick (" + other_source[t] + ")";
    if(why.empty() && st.second.is_object() && st.second.contains(t)) why = "removed by hand";
    if(!why.empty()) { skipped[t] = why; continue; }
    want.push_back(t);
    if(mine.count(t)) { kept.push_back(t); continue; }
    char chg[32];
    snprintf(chg, sizeof chg, "%+.1f%%", r.change * 100.0);
    std::string reason = "Finviz " + screen_words + " #" + std::to_string(r.rank) + ": " + chg + ", volume " +
                         siprun::commas(siprun::fmtf(r.volume, 0)) + ", $" + siprun::fmtf(r.price, 2);
    try {
      reqs.push_back(pk::make_request(t, "add", "long", reason, source, phase, pk::J(1.0), pk::J::array({phase}), pk::J(nullptr), now));
    } catch(const pk::PickError &e) {
      want.pop_back();
      skipped[t] = e.what();
    }
  }
  std::set<std::string> wanted(want.begin(), want.end());
  for(auto &t : mine)                                       // std::set: sorted, as sorted(mine - set(want))
    if(!wanted.count(t)) {
      reqs.push_back(pk::make_request(t, "remove", "long", "left the Finviz top " + std::to_string(n), source, phase, pk::J(1.0),
                                      pk::J(nullptr), pk::J(nullptr), now));
      removed.push_back(t);
    }
  if(!reqs.empty()) pk::append(root, reqs, now);
  for(auto &q : reqs) if(pk::s_of(q, "action") == "add") written.push_back(pk::s_of(q, "ticker"));
  out["written"] = written; out["removed"] = removed; out["kept"] = kept; out["skipped"] = skipped;
  return out;
}

inline ojson fv_clean(double v) {                       // _clean: round(v, 6), None for NaN / inf
  if(!std::isfinite(v)) return nullptr;
  return py_round(v, 6);
}

}  // namespace sipdriver

#endif
