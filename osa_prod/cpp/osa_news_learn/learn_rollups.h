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
// learn_rollups.h: the news learning job's rollups in C++ (11/19/2026; the port of osa_public
// python/osa_news/osa_news/learn/{priors,trends,phrases (statistics)}.py, the reference):
//   <out>/priors/priors.json + closed_market.jsonl   the closed-market run priors and their walk-forward backtest
//   <out>/trends.json                                the rolling 5 / 20 / 60 day rates
//   <out>/phrases/{phrase_stats,ranked}.json, suggested_rater_changes.md, phrase_delta_<day>.json
// The C++ hot list reads priors.json (osa_news_hot hot.h run_probability); osa_news_learn_db reads the rest.
// Header only.
// ----------------------------------------------------------- //
#ifndef OSA_NEWS_LEARN_ROLLUPS_H
#define OSA_NEWS_LEARN_ROLLUPS_H

#include <algorithm>
#include <cmath>
#include <ctime>
#include <fstream>
#include <map>
#include <set>
#include <string>
#include <unordered_map>
#include <vector>

#include "learn_base.h"

namespace osl {

inline std::string utc_now_iso() {
  std::time_t t = std::time(nullptr);
  std::tm g{};
  gmtime_r(&t, &g);
  char b[32];
  std::strftime(b, sizeof b, "%Y-%m-%dT%H:%M:%SZ", &g);
  return b;
}

inline std::vector<std::string> glob_sorted(const std::string &dir, const std::string &suffix) {
  std::vector<std::string> out;
  DIR *d = opendir(dir.c_str());
  if(!d) return out;
  while(dirent *e = readdir(d)) {
    std::string n = e->d_name;
    if(n.size() > suffix.size() && n.compare(n.size() - suffix.size(), suffix.size(), suffix) == 0) out.push_back(dir + "/" + n);
  }
  closedir(d);
  std::sort(out.begin(), out.end());
  return out;
}

inline std::vector<J> load_lines(const std::vector<std::string> &files, const std::set<std::string> *types = nullptr) {
  std::vector<J> rows;
  for(auto &p : files) {
    std::ifstream in(p);
    std::string line;
    while(std::getline(in, line)) {
      J r;
      try { r = nh::loads(line); } catch(...) { continue; }
      if(types) { const J &t = get(r, "type"); if(!t.is_string() || !types->count(t.get<std::string>())) continue; }
      rows.push_back(std::move(r));
    }
  }
  return rows;
}
// trends.load
inline std::vector<J> load_runners(const std::string &out, const std::set<std::string> *types = nullptr) {
  return load_lines(glob_sorted(out + "/runners", ".jsonl"), types);
}

inline void write_json_file(const std::string &path, const J &doc) {
  nh::makedirs(path.substr(0, path.rfind('/')));
  std::string tmp = path + "." + std::to_string(getpid()) + ".tmp";
  { std::ofstream o(tmp, std::ios::binary); o << nh::dump_indent1(doc, true); }
  std::rename(tmp.c_str(), path.c_str());
}

// ---- statistics in Python's forms ----
inline double fsum(const std::vector<double> &v) { PySum s; for(double x : v) s.add_float(x); return v.empty() ? 0.0 : s.value(); }
inline J median(std::vector<J> v) {               // statistics.median
  std::stable_sort(v.begin(), v.end(), [](const J &a, const J &b) { return fv(a) < fv(b); });
  size_t n = v.size();
  if(n % 2 == 1) return v[n / 2];
  const J &a = v[n / 2 - 1], &b = v[n / 2];
  if(is_int(a) && is_int(b)) { long long s = a.get<long long>() + b.get<long long>(); return J((double)s / 2.0); }
  return J((fv(a) + fv(b)) / 2.0);
}
// statistics.mean: the exact mean of the floats (as a fraction), then the nearest float. Exact here through a fixed
// point sum at 2^-80 (every |value| from 2^-28 up to 2^40 is exact in it); long double for the last division
inline double mean(const std::vector<double> &v) {
  __int128 S = 0;
  bool exact = true;
  for(double x : v) {
    if(x == 0) continue;
    double a = std::fabs(x);
    if(a < 0x1p-28 || a > 0x1p40) { exact = false; break; }
    S += (__int128)std::ldexp(x, 80);          // exact: x has at most 53 bits, all above 2^-80
  }
  if(!exact) return fsum(v) / (double)v.size();
  __int128 n = (__int128)v.size();
  __int128 q = S / n, r = S % n;
  long double m = ((long double)q + (long double)r / (long double)n);
  return (double)std::ldexp(m, -80);
}

inline J wilson(long long k, long long n, double z = 1.96) {
  if(n == 0) return J::array({0.0, 1.0});
  double p = (double)k / (double)n, d = 1 + z * z / (double)n, c = p + z * z / (2.0 * (double)n);
  double r = z * std::pow(p * (1 - p) / (double)n + z * z / (4.0 * (double)n * (double)n), 0.5);
  return J::array({rnd((c - r) / d, 3), rnd((c + r) / d, 3)});
}

// ---- priors (learn/priors.py) ----
const double PRIOR_WEIGHT = 20.0, SHRINK = 0.5;
inline const std::vector<std::string> &score_dims() {
  static std::vector<std::string> v = {"rule", "price_bucket", "float", "short", "mcap", "pub_slot", "prior_move", "n_stories", "flags"};
  return v;
}
inline std::string bucket(const J &v, const std::vector<double> &edges, const std::vector<std::string> &labels) {
  if(v.is_null()) return "unknown";
  double x = fv(v);
  for(size_t i = 0; i < edges.size(); i++) if(x < edges[i]) return labels[i];
  return labels.back();
}
inline std::string or_q(const J &v, const char *dflt) { return pytrue(v) ? (v.is_string() ? v.get<std::string>() : nh::repr(v)) : dflt; }

inline std::map<std::string, std::string> dims(const J &r) {
  J fl = get(r, "float_shares");
  std::string flags;
  for(auto k : {"all_cash", "offering", "reverse_split", "opinion", "quote_page"}) if(pytrue(get(r, k))) flags += (flags.empty() ? "" : "+") + std::string(k);
  std::map<std::string, std::string> d;
  d["rule"] = or_q(get(r, "rule"), "?");
  d["rating"] = or_q(get(r, "rating"), "?");
  d["conf_cal"] = bucket(get(r, "conf_cal"), {0.4, 0.5, 0.6, 0.7}, {"<0.4", "0.4-0.5", "0.5-0.6", "0.6-0.7", ">=0.7"});
  d["price_bucket"] = or_q(get(r, "price_bucket"), "unknown");
  d["float"] = bucket(pytrue(fl) ? J(fv(fl) / 1e6) : J(), {5, 20, 100}, {"<5M", "5-20M", "20-100M", ">=100M"});
  d["short"] = bucket(get(r, "short_float"), {0.05, 0.15}, {"<5%", "5-15%", ">=15%"});
  J mc = get(r, "market_cap");
  d["mcap"] = bucket(pytrue(mc) ? J(fv(mc) / 1e6) : J(), {50, 300, 2000}, {"<50M", "50-300M", "300M-2B", ">=2B"});
  d["source"] = or_q(get(r, "source"), "?");
  d["n_sources"] = bucket(get(r, "n_sources"), {2, 3}, {"1", "2", "3+"});
  d["n_stories"] = bucket(get(r, "n_stories"), {2, 4}, {"1", "2-3", "4+"});
  d["pub_slot"] = or_q(get(r, "pub_slot"), "?");
  d["prior_move"] = bucket(get(r, "prior_move_pct"), {-5, 5}, {"<=-5%", "-5..5%", ">=5%"});
  d["flags"] = flags.empty() ? "none" : flags;
  return d;
}
inline const std::vector<std::string> &dim_order() {
  static std::vector<std::string> v = {"rule", "rating", "conf_cal", "price_bucket", "float", "short", "mcap", "source", "n_sources",
                                       "n_stories", "pub_slot", "prior_move", "flags"};
  return v;
}
inline double beta(double k, double n, double base, double w = PRIOR_WEIGHT) { return (k + base * w) / (n + w); }
inline long long ival(const J &v) { return is_int(v) ? v.get<long long>() : (long long)fv(v); }

// {dim: {value: {n, k, p, raw, ci, lift}}}
inline J table(const std::vector<const J *> &rows, const std::string &target, double base) {
  std::map<std::string, std::map<std::string, std::pair<long long, long long>>> cells;
  for(auto *r : rows) {
    long long t = ival(get(*r, target.c_str()));
    for(auto &kv : dims(*r)) { auto &c = cells[kv.first][kv.second]; c.first++; c.second += t; }
  }
  J out = J::object();
  for(auto &d : cells) {
    J o = J::object();
    for(auto &v : d.second) {
      double n = (double)v.second.first, k = (double)v.second.second;
      J c = J::object();
      c["n"] = v.second.first; c["k"] = v.second.second; c["p"] = rnd(beta(k, n, base), 4); c["raw"] = rnd(k / n, 4);
      c["ci"] = wilson(v.second.second, v.second.first);
      c["lift"] = base != 0 ? J(rnd(beta(k, n, base) / base, 2)) : J();
      o[v.first] = c;
    }
    out[d.first] = o;
  }
  return out;
}
inline double logit(double p) { p = std::min(std::max(p, 1e-4), 1 - 1e-4); return std::log(p / (1 - p)); }
inline double score(const J &r, const J &tab, double base, const std::vector<std::string> &used) {
  double z = logit(base);
  auto dv = dims(r);
  for(auto &d : used) {
    const J &cell = get(get(tab, d), dv[d]);
    if(truthy(cell)) z += SHRINK * (logit(fv(cell["p"])) - logit(base));
  }
  return 1 / (1 + std::exp(-z));
}

inline J backtest(std::vector<J> &rows, size_t min_train = 300) {
  static const std::map<std::string, int> RATING_RANK = {{"explode", 3}, {"up_lot", 2}, {"up_little", 1}, {"down_little", 0}, {"down_lot", -1}, {"dumped", -2}};
  std::set<std::string> nset;
  for(auto &r : rows) nset.insert(nh::repr(get(r, "day")));
  const int TOPS[3] = {3, 5, 10};
  struct Acc { PySum hits; long long picks = 0; };
  std::map<int, std::map<std::string, Acc>> res;
  J used = J::array();
  for(auto &d : nset) {
    std::vector<const J *> train;
    std::vector<J *> test;
    for(auto &r : rows) {
      std::string rd = nh::repr(get(r, "day"));
      if(!pytrue(get(r, "traded_pre"))) continue;
      if(rd < d) train.push_back(&r); else if(rd == d) test.push_back(&r);
    }
    if(train.size() < min_train || test.empty()) continue;
    double ran = 0;
    for(auto *r : train) ran += (double)ival(get(*r, "ran"));
    double base = std::max(ran / (double)train.size(), 1e-3);
    J tab = table(train, "ran", base);
    for(auto *r : test) (*r)["_score"] = score(*r, tab, base, score_dims());
    // per_symbol: one row per (night, symbol), the highest score kept, ran = any
    std::vector<std::string> korder;
    std::map<std::string, J> by;
    for(auto *r : test) {
      std::string k = nh::repr(get(*r, "day")) + "\x1f" + nh::repr(get(*r, "symbol"));
      auto it = by.find(k);
      if(it == by.end() || fv((*r)["_score"]) > fv(it->second["_score"])) {
        J keep = *r;
        if(it != by.end()) keep["ran"] = std::max(ival(keep["ran"]), ival(it->second["ran"]));
        else korder.push_back(k);
        by[k] = keep;
      } else it->second["ran"] = std::max(ival(it->second["ran"]), ival((*r)["ran"]));
    }
    std::vector<J> sym;
    for(auto &k : korder) sym.push_back(by[k]);
    long long sran = 0;
    for(auto &r : sym) sran += ival(r["ran"]);
    used.push_back(J{{"night", d}, {"symbols", (long long)sym.size()}, {"ran", sran}});
    for(int n : TOPS) {
      std::vector<J> ts = sym, tr = sym;
      std::stable_sort(ts.begin(), ts.end(), [](const J &a, const J &b) { return -fv(a["_score"]) < -fv(b["_score"]); });
      auto rr = [&](const J &r) { auto it = RATING_RANK.find(r.contains("rating") && r["rating"].is_string() ? r["rating"].get<std::string>() : ""); return it == RATING_RANK.end() ? 0 : it->second; };
      auto cf = [](const J &r) { J c = get(r, "conf_cal"); if(!pytrue(c)) c = get(r, "conf"); return pytrue(c) ? fv(c) : 0.0; };
      std::stable_sort(tr.begin(), tr.end(), [&](const J &a, const J &b) {
        int ra = -rr(a), rb = -rr(b);
        if(ra != rb) return ra < rb;
        return -cf(a) < -cf(b);
      });
      if((int)ts.size() > n) ts.resize((size_t)n);
      if((int)tr.size() > n) tr.resize((size_t)n);
      long long hs = 0, hr = 0;
      for(auto &r : ts) hs += ival(r["ran"]);
      for(auto &r : tr) hr += ival(r["ran"]);
      res[n]["score"].hits.add_int(hs); res[n]["score"].picks += (long long)ts.size();
      res[n]["rating"].hits.add_int(hr); res[n]["rating"].picks += (long long)tr.size();
      res[n]["random_rate"].hits.add_float((double)sran * (double)ts.size() / (double)sym.size());
      res[n]["random_rate"].picks += (long long)ts.size();
    }
  }
  J results = J::object();
  for(int n : TOPS) {
    J v = J::object();
    for(auto k : {"score", "rating", "random_rate"}) {
      Acc &a = res[n][k];
      J hits = a.hits.is_float() ? J(rnd(a.hits.value(), 1)) : a.hits.json();
      v[k] = J{{"hits", hits}, {"picks", a.picks}, {"precision", a.picks ? J(rnd(a.hits.value() / (double)a.picks, 3)) : J()}};
    }
    results["top" + std::to_string(n)] = v;
  }
  long long allsym = 0, allran = 0;
  for(auto &u : used) { allsym += u["symbols"].get<long long>(); allran += u["ran"].get<long long>(); }
  return J{{"nights", used}, {"results", results}, {"symbols", allsym}, {"ran", allran},
           {"recall_note", "precision of the top-N symbols per night; random_rate = the night base rate x N"}};
}

inline J priors_build(const std::string &out, bool write = true) {
  std::set<std::string> types = {"closed_item"};
  std::vector<J> rows = load_runners(out, &types);
  if(rows.empty()) return J::object();
  std::vector<const J *> known;
  for(auto &r : rows) if(pytrue(get(r, "traded_pre"))) known.push_back(&r);
  auto rate = [&](const char *f) { double s = 0; for(auto *r : known) s += (double)ival(get(*r, f)); return s / (double)std::max<size_t>(known.size(), 1); };
  double br = rate("ran"), bd = rate("dumped"), bm = rate("moved");
  std::set<std::string> nights;
  for(auto *r : known) nights.insert(nh::repr(get(*r, "day")));
  J doc = J::object();
  doc["updated"] = utc_now_iso(); doc["items"] = (long long)rows.size(); doc["with_premarket_trading"] = (long long)known.size();
  doc["nights"] = (long long)nights.size();
  doc["base"] = J{{"ran", rnd(br, 4)}, {"dumped", rnd(bd, 4)}, {"moved", rnd(bm, 4)}};
  doc["prior_weight"] = PRIOR_WEIGHT; doc["shrink"] = SHRINK;
  doc["ran"] = table(known, "ran", br != 0 ? br : 1e-3);
  doc["dumped"] = table(known, "dumped", bd != 0 ? bd : 1e-3);
  doc["moved"] = table(known, "moved", bm != 0 ? bm : 1e-3);
  std::vector<J> kn;
  for(auto *r : known) { J x = *r; x["_score"] = 0; kn.push_back(x); }
  doc["backtest"] = backtest(kn);
  if(write) {
    write_json_file(out + "/priors/priors.json", doc);
    std::ofstream o(out + "/priors/closed_market.jsonl", std::ios::binary);
    for(auto &r : rows) {
      J c = J::object();
      for(auto it = r.begin(); it != r.end(); ++it) if(it.key().empty() || it.key()[0] != '_') c[it.key()] = it.value();
      o << nh::dumps_sorted(c) << "\n";
    }
  }
  return doc;
}

inline bool is_up(const J &r) { return r.is_string() && (r == "explode" || r == "up_lot"); }

// ---- trends (learn/trends.py) ----
inline J auc(const std::vector<double> &pos, const std::vector<double> &neg) {
  if(pos.empty() || neg.empty()) return J();
  std::vector<std::pair<double, int>> all;
  for(double v : pos) all.push_back({v, 1});
  for(double v : neg) all.push_back({v, 0});
  std::sort(all.begin(), all.end());
  double rank = 1, rsum = 0;
  size_t i = 0;
  while(i < all.size()) {
    size_t j = i;
    while(j < all.size() && all[j].first == all[i].first) j++;
    double r = (rank + rank + (double)(j - i) - 1) / 2;
    long long np = 0;
    for(size_t k = i; k < j; k++) np += all[k].second;
    rsum += r * (double)np;
    rank += (double)(j - i);
    i = j;
  }
  double n1 = (double)pos.size(), n0 = (double)neg.size();
  return rnd((rsum - n1 * (n1 + 1) / 2) / (n1 * n0), 3);
}
inline double num0(const J &v) { return pytrue(v) ? fv(v) : 0.0; }    // (r.get(f) or 0)

inline J threshold_table(const std::vector<const J *> &rows, const std::string &field) {
  static const double TH[7] = {1.5, 2, 3, 5, 10, 20, 50};
  long long pos = 0;
  for(auto *r : rows) if(pytrue(get(*r, "runner"))) pos++;
  J out = J::array();
  for(double th : TH) {
    long long fl = 0, tp = 0;
    std::vector<J> leads;
    for(auto *r : rows) {
      if(num0(get(*r, field)) < th) continue;
      fl++;
      if(pytrue(get(*r, "runner"))) { tp++; const J &l = get(*r, "lead_to_first5_min"); if(!l.is_null()) leads.push_back(l); }
    }
    J th_j = th == std::floor(th) ? J((long long)th) : J(th);
    out.push_back(J{{"threshold", th_j}, {"flagged", fl}, {"tp", tp}, {"precision", fl ? J(rnd((double)tp / (double)fl, 3)) : J()},
                    {"recall", pos ? J(rnd((double)tp / (double)pos, 3)) : J()}, {"median_lead_min", leads.empty() ? J() : median(leads)}});
  }
  return out;
}

inline J volume_tables(const std::vector<const J *> &news) {
  std::vector<const J *> rows;
  for(auto *r : news) if(!pytrue(get(*r, "already_running"))) rows.push_back(r);
  J out = J::object();
  for(auto sess : {"all", "pre", "regular", "post"}) {
    std::vector<const J *> sub;
    for(auto *r : rows) if(std::string(sess) == "all" || get(*r, "session") == J(sess)) sub.push_back(r);
    long long runners = 0;
    for(auto *r : sub) if(pytrue(get(*r, "runner"))) runners++;
    J d = J{{"n", (long long)sub.size()}, {"runners", runners}};
    for(int h : {1, 5, 15, 30}) {
      for(auto kind : {"rvol", "rpre", "usd"}) {
        std::string f = std::string(kind) + "_" + std::to_string(h);
        std::vector<double> pos, neg;
        for(auto *r : sub) (pytrue(get(*r, "runner")) ? pos : neg).push_back(num0(get(*r, f)));
        d["auc_" + f] = auc(pos, neg);
      }
      d["table_rvol_" + std::to_string(h)] = threshold_table(sub, "rvol_" + std::to_string(h));
    }
    out[sess] = d;
  }
  return out;
}

inline J lead_stats(const std::vector<const J *> &rs) {
  std::vector<J> leads;
  std::vector<double> lf;
  for(auto *r : rs) { const J &l = get(*r, "lead_min"); if(!l.is_null()) { leads.push_back(l); lf.push_back(fv(l)); } }
  return J{{"median_lead_min", leads.empty() ? J() : median(leads)}, {"mean_lead_min", lf.empty() ? J() : J(rnd(mean(lf), 1))}};
}

inline J source_tables(const std::vector<const J *> &checks, double threshold = 5.0) {
  struct Side { std::string name; J va, lag; const J *c; };
  std::vector<Side> sides;
  for(auto *c : checks) sides.push_back({"primary:" + nh::repr(get(*c, "source")), get(*c, "va5"), get(*c, "lag_sec"), c});
  for(auto *c : checks)
    if(!get(*c, "shadow_lag_sec").is_null() || !get(*c, "shadow_va5").is_null())
      sides.push_back({"shadow:yahoo", get(*c, "shadow_va5"), get(*c, "shadow_lag_sec"), c});
  std::set<std::string> names;
  for(auto &s : sides) names.insert(s.name);
  J out = J::object();
  for(auto &name : names) {
    long long rows = 0, ran = 0, flagged = 0, caught = 0;
    std::vector<J> lags, leads;
    for(auto &s : sides) {
      if(s.name != name) continue;
      rows++;
      bool r = pytrue(get(*s.c, "ran"));
      if(r) ran++;
      if(!s.lag.is_null()) lags.push_back(s.lag);
      if(!s.va.is_null() && fv(s.va) >= threshold) {
        flagged++;
        if(r) {
          caught++;
          const J &lm = get(*s.c, "lead_min");
          if(!lm.is_null()) leads.push_back(J(fv(lm) - (pytrue(s.lag) ? fv(s.lag) : 0.0) / 60));
        }
      }
    }
    out[name] = J{{"checks", rows}, {"ran", ran}, {"flagged", flagged}, {"caught", caught},
                  {"catch_rate", ran ? J(rnd((double)caught / (double)ran, 3)) : J()}, {"false_alarms", flagged - caught},
                  {"median_lag_sec", lags.empty() ? J() : median(lags)},
                  {"median_lead_min_after_lag", leads.empty() ? J() : J(rnd(fv(median(leads)), 1))}};
  }
  return out;
}

inline J summarize(const std::vector<const J *> &rows) {
  std::vector<const J *> runners, misses, flags, news, checks;
  for(auto *r : rows) {
    const J &t = get(*r, "type");
    if(t == "runner") runners.push_back(r);
    else if(t == "miss") misses.push_back(r);
    else if(t == "news") news.push_back(r);
    else if(t == "check") checks.push_back(r);
    if(t == "action" && get(*r, "kind") == J("hot") && is_up(get(*r, "rating"))) flags.push_back(r);
  }
  J out = J{{"runners", (long long)runners.size()}, {"recall", J::object()}, {"misses", J::object()}, {"catalysts", J::object()}, {"price", J::object()}};
  for(auto sess : {"pre", "regular", "post", "all"}) {
    std::vector<const J *> rs, c;
    long long hot = 0, subj = 0;
    for(auto *r : runners) if(std::string(sess) == "all" || get(*r, "session") == J(sess)) rs.push_back(r);
    for(auto *r : rs) {
      if(pytrue(get(*r, "caught"))) c.push_back(r);
      if(!get(*r, "hot_lead_min").is_null()) hot++;
      if(pytrue(get(*r, "news_count"))) subj++;
    }
    J d = J{{"runners", (long long)rs.size()}, {"caught", (long long)c.size()},
            {"recall", rs.empty() ? J() : J(rnd((double)c.size() / (double)rs.size(), 3))}, {"caught_by_hot", hot},
            {"hot_recall", rs.empty() ? J() : J(rnd((double)hot / (double)rs.size(), 3))}, {"with_subject_news", subj}};
    J ls = lead_stats(c);
    for(auto it = ls.begin(); it != ls.end(); ++it) d[it.key()] = it.value();
    out["recall"][sess] = d;
  }
  for(auto stage : {"detect", "trade"}) {
    std::vector<std::string> order;
    std::map<std::string, long long> cnt;
    for(auto *m : misses)
      if(get(*m, "stage") == J(stage)) { std::string k = nh::repr(get(*m, "reason")); if(!cnt.count(k)) order.push_back(k); cnt[k]++; }
    J o = J::object();
    for(auto &k : order) o[k] = cnt[k];
    out["misses"][stage] = o;
  }
  std::vector<std::string> corder;
  std::map<std::string, std::array<long long, 3>> cat;
  auto cget = [&](const std::string &k) -> std::array<long long, 3> & { if(!cat.count(k)) { corder.push_back(k); cat[k] = {0, 0, 0}; } return cat[k]; };
  for(auto *f : flags) { auto &c = cget(or_q(get(*f, "rule"), "?")); c[0]++; c[1] += pytrue(get(*f, "ran")) ? 1 : 0; }
  for(auto *r : runners) {
    const J &nr = get(*r, "news_rules");
    if(nr.is_array()) for(auto &rule : nr) cget(or_q(rule, "?"))[2]++;
  }
  J cj = J::object();
  for(auto &k : corder) {
    auto &c = cat[k];
    cj[k] = J{{"flags", c[0]}, {"ran", c[1]}, {"runners_with_rule", c[2]}, {"precision", c[0] ? J(rnd((double)c[1] / (double)c[0], 3)) : J()}};
  }
  out["catalysts"] = cj;
  long long fr = 0;
  for(auto *f : flags) if(pytrue(get(*f, "ran"))) fr++;
  out["hot_flags"] = J{{"up_flags", (long long)flags.size()}, {"ran", fr}, {"precision", flags.empty() ? J() : J(rnd((double)fr / (double)flags.size(), 3))}};
  for(auto b : {"<1", "1-5", "5-20", ">20", "unknown"}) {
    long long n = 0, c = 0;
    for(auto *r : runners) if(get(*r, "price_bucket") == J(b)) { n++; if(pytrue(get(*r, "caught"))) c++; }
    if(n) out["price"][b] = J{{"runners", n}, {"recall", rnd((double)c / (double)n, 3)}};
  }
  out["volume"] = volume_tables(news);
  out["sources"] = source_tables(checks);
  return out;
}

inline J trends_build(const std::string &out, bool write = true) {
  std::vector<J> rows = load_runners(out);
  std::set<std::string> dset;
  for(auto &r : rows) if(pytrue(get(r, "day"))) dset.insert(nh::repr(r["day"]));
  std::vector<std::string> days(dset.begin(), dset.end());
  J doc = J{{"updated", utc_now_iso()}, {"days", (long long)days.size()}, {"first", days.empty() ? J() : J(days.front())},
            {"last", days.empty() ? J() : J(days.back())}, {"windows", J::object()}, {"weeks", J::object()}};
  for(auto &w : std::vector<std::pair<std::string, int>>{{"5d", 5}, {"20d", 20}, {"60d", 60}, {"all", 0}}) {
    std::set<std::string> keep;
    size_t from = w.second && (size_t)w.second < days.size() ? days.size() - (size_t)w.second : 0;
    for(size_t i = from; i < days.size(); i++) keep.insert(days[i]);
    std::vector<const J *> sub;
    for(auto &r : rows) if(r.contains("day") && keep.count(nh::repr(r["day"]))) sub.push_back(&r);
    doc["windows"][w.first] = summarize(sub);
  }
  std::map<std::string, std::set<std::string>> weeks;
  for(auto &d : days) {
    long long n = dnum(d);
    // ISO week of the day
    int wd = nh::weekday_of_day(n);                      // Monday 0
    long long thu = n - wd + 3;
    std::string ty = dstr(thu).substr(0, 4);
    long long jan1 = dnum(ty + "-01-01");
    int week = (int)((thu - jan1) / 7 + 1);
    char b[16];
    snprintf(b, sizeof b, "%s-W%02d", ty.c_str(), week);
    weeks[b].insert(d);
  }
  for(auto &wk : weeks) {
    std::vector<const J *> sub;
    for(auto &r : rows) if(r.contains("day") && wk.second.count(nh::repr(r["day"]))) sub.push_back(&r);
    J s = summarize(sub);
    doc["weeks"][wk.first] = J{{"days", (long long)wk.second.size()}, {"runners", s["runners"]}, {"recall", s["recall"]["all"]},
                               {"hot_flags", s["hot_flags"]}, {"misses", s["misses"]}};
  }
  if(write) write_json_file(out + "/trends.json", doc);
  return doc;
}

// ---- phrase statistics (learn/phrases.py) ----
inline bool rating_up(const J &r) { return r.is_string() && (r == "explode" || r == "up_lot" || r == "up_little"); }   // rating.UP

inline double beta_p(double k, double n, double base, double w = 10.0) { return n + w > 0 ? (k + base * w) / (n + w) : base; }

inline J top3(const std::vector<J> &values) {
  std::vector<std::string> order;
  std::map<std::string, std::pair<J, long long>> c;
  for(auto &v : values) { std::string k = nh::dumps(v); if(!c.count(k)) { order.push_back(k); c[k] = {v, 0}; } c[k].second++; }
  std::vector<std::string> o = order;
  std::stable_sort(o.begin(), o.end(), [&](const std::string &a, const std::string &b) { return c[a].second > c[b].second; });
  J out = J::array();
  for(size_t i = 0; i < o.size() && i < 3; i++) out.push_back(J::array({c[o[i]].first, c[o[i]].second}));
  return out;
}

inline J phrase_summary(const std::vector<const J *> &rows, double bu, double bd) {
  double n = (double)rows.size();
  long long ku = 0, kd = 0;
  std::vector<double> moves, leads;
  std::vector<int> ag;
  std::set<std::string> syms;
  std::vector<J> rules;
  for(auto *r : rows) {
    ku += ival(get(*r, "up")); kd += ival(get(*r, "down"));
    const J &m = get(*r, "r_next_close");
    if(!m.is_null()) moves.push_back(fv(m));
    const J &l = get(*r, "lead5_min");
    if(!l.is_null()) leads.push_back(fv(l));
    const J &rt = get(*r, "rating");
    if(!m.is_null() && !rt.is_null()) ag.push_back(rating_up(rt) == (fv(m) > 0) ? 1 : 0);
    syms.insert(nh::dumps(get(*r, "symbol")));
    rules.push_back(get(*r, "rule"));
  }
  double pu = beta_p((double)ku, n, bu), pd = beta_p((double)kd, n, bd);
  std::vector<J> mj;
  for(double x : moves) mj.push_back(J(x));
  long long agsum = 0;
  for(int a : ag) agsum += a;
  return J{{"n", (long long)rows.size()}, {"symbols", (long long)syms.size()}, {"up", ku}, {"down", kd}, {"p_up", rnd(pu, 4)}, {"p_down", rnd(pd, 4)},
           {"lift_up", bu != 0 ? J(rnd(pu / bu, 3)) : J()}, {"lift_down", bd != 0 ? J(rnd(pd / bd, 3)) : J()},
           {"ci_up", wilson(ku, (long long)n)}, {"ci_down", wilson(kd, (long long)n)},
           {"mean_move", moves.empty() ? J() : J(rnd(mean(moves), 2))},
           {"median_move", moves.empty() ? J() : J(rnd(fv(median(mj)), 2))},
           {"mean_lead5_min", leads.empty() ? J() : J(rnd(mean(leads), 1))},
           {"rating_agrees", ag.empty() ? J() : J(rnd((double)agsum / (double)ag.size(), 3))}, {"rules", top3(rules)}};
}

// {phrase: rows} in the order the phrases are first seen (Python dict order: ties in the ranked lists keep it)
struct PIndex {
  std::vector<std::pair<std::string, std::vector<const J *>>> v;
  std::unordered_map<std::string, size_t> ix;
  std::vector<const J *> &operator[](const std::string &k) {
    auto it = ix.find(k);
    if(it != ix.end()) return v[it->second].second;
    ix[k] = v.size();
    v.push_back({k, {}});
    return v.back().second;
  }
  auto begin() { return v.begin(); }
  auto end() { return v.end(); }
};
inline PIndex pindex(const std::vector<const J *> &rows) {
  PIndex by;
  for(auto *r : rows) { const J &p = get(*r, "phrases"); if(p.is_array()) for(auto &x : p) if(x.is_string()) by[x.get<std::string>()].push_back(r); }
  return by;
}

inline J phrase_row(const std::string &p, const J &s) {
  return J{{"phrase", p}, {"n", s["n"]}, {"symbols", get(s, "symbols")}, {"up", s["up"]}, {"down", s["down"]}, {"p_up", s["p_up"]},
           {"p_down", s["p_down"]}, {"lift_up", s["lift_up"]}, {"lift_down", s["lift_down"]}, {"ci_up", s["ci_up"]}, {"ci_down", s["ci_down"]},
           {"mean_move", s["mean_move"]}, {"median_move", s["median_move"]}, {"mean_lead5_min", s["mean_lead5_min"]},
           {"rating_agrees", s["rating_agrees"]}, {"rules", s["rules"]}};
}

inline J phrase_rank(const J &doc, const std::vector<const J *> &rows, long long min_n = 5, long long min_symbols = 3) {
  const J &allp = doc["windows"]["all"]["phrases"];
  PIndex by = pindex(rows);
  // _dedupe: one phrase per identical set of items
  std::map<std::string, std::pair<std::tuple<bool, size_t, size_t>, std::string>> best;
  std::vector<std::string> ok_order;
  for(auto it = allp.begin(); it != allp.end(); ++it) {
    const J &s = it.value();
    if(ival(s["n"]) < min_n || (s.contains("symbols") ? ival(s["symbols"]) : 0) < min_symbols) continue;
    const std::string &p = it.key();
    std::vector<std::string> keys;
    for(auto *r : by[p]) keys.push_back(nh::dumps(get(*r, "key")));
    std::sort(keys.begin(), keys.end());
    keys.erase(std::unique(keys.begin(), keys.end()), keys.end());
    std::string ks;
    for(auto &k : keys) ks += k + "\x1f";
    size_t words = 1;
    for(char c : p) if(c == ' ') words++;
    bool special = p.rfind("key:", 0) == 0 || p.rfind("rule:", 0) == 0 || p.rfind("cat:", 0) == 0;
    auto rk = std::make_tuple(special, words, osan::py_len(p));
    auto b = best.find(ks);
    if(b == best.end() || rk > b->second.first) best[ks] = {rk, p};
  }
  std::set<std::string> keep;
  for(auto &b : best) keep.insert(b.second.second);
  std::vector<std::pair<std::string, const J *>> ok;
  for(auto it = allp.begin(); it != allp.end(); ++it) if(keep.count(it.key())) ok.push_back({it.key(), &it.value()});
  auto top_up = ok, top_dn = ok;
  std::stable_sort(top_up.begin(), top_up.end(), [](const auto &a, const auto &b) {
    double x = -fv((*a.second)["p_up"]), y = -fv((*b.second)["p_up"]);
    if(x != y) return x < y;
    return -ival((*a.second)["n"]) < -ival((*b.second)["n"]); });
  std::stable_sort(top_dn.begin(), top_dn.end(), [](const auto &a, const auto &b) {
    double x = -fv((*a.second)["p_down"]), y = -fv((*b.second)["p_down"]);
    if(x != y) return x < y;
    return -ival((*a.second)["n"]) < -ival((*b.second)["n"]); });
  std::vector<J> misses, misrates, flips;
  for(auto &kv : ok) {
    const std::string &p = kv.first;
    const J &s = *kv.second;
    auto &rs = by[p];
    double up_rated = 0, dn_rated = 0;
    for(auto *r : rs) { if(is_up(get(*r, "rating"))) up_rated++; const J &rt = get(*r, "rating"); if(rt == "down_lot" || rt == "dumped") dn_rated++; }
    up_rated /= (double)rs.size(); dn_rated /= (double)rs.size();
    double lu = num0(s["lift_up"]), ld = num0(s["lift_down"]), mm = num0(s["mean_move"]);
    if(pytrue(s["lift_up"]) && lu >= 2 && lu >= 1.5 * ld && up_rated < 0.25) {
      J r = phrase_row(p, s); r["issue"] = "up trigger the rater does not rate explode / up_lot"; r["up_rated"] = rnd(up_rated, 2); misses.push_back(r);
    }
    if(pytrue(s["lift_down"]) && ld >= 2 && ld >= 1.5 * lu && dn_rated < 0.25) {
      J r = phrase_row(p, s); r["issue"] = "down trigger the rater does not rate down_lot / dumped"; r["down_rated"] = rnd(dn_rated, 2); misses.push_back(r);
    }
    if(up_rated >= 0.5 && !s["lift_up"].is_null() && fv(s["lift_up"]) < 1 && mm < 0) {
      J r = phrase_row(p, s); r["issue"] = "rated up a lot but moved down on average"; r["up_rated"] = rnd(up_rated, 2); misrates.push_back(r);
    }
    if(dn_rated >= 0.5 && !s["lift_down"].is_null() && fv(s["lift_down"]) < 1 && mm > 0) {
      J r = phrase_row(p, s); r["issue"] = "rated down a lot but moved up on average"; r["down_rated"] = rnd(dn_rated, 2); misrates.push_back(r);
    }
    if(pytrue(s["lift_up"]) && pytrue(s["lift_down"]) && lu >= 1.5 && ld >= 1.5) {
      J r = phrase_row(p, s); r["issue"] = "context flip: both up and down well above base"; flips.push_back(r);
    }
  }
  J acq = J::object();
  for(auto p : {"key:to be acquired", "key:to acquire", "key:all-cash", "key:definitive agreement", "key:merger agreement"})
    if(allp.contains(p)) acq[p] = phrase_row(p, allp[p]);
  auto take = [](std::vector<J> v, size_t n) { J a = J::array(); for(size_t i = 0; i < v.size() && i < n; i++) a.push_back(v[i]); return a; };
  std::vector<J> tu, td;
  for(auto &kv : top_up) tu.push_back(phrase_row(kv.first, *kv.second));
  for(auto &kv : top_dn) td.push_back(phrase_row(kv.first, *kv.second));
  std::stable_sort(misses.begin(), misses.end(), [](const J &a, const J &b) {
    return -std::max(num0(a["lift_up"]), num0(a["lift_down"])) < -std::max(num0(b["lift_up"]), num0(b["lift_down"])); });
  std::stable_sort(flips.begin(), flips.end(), [](const J &a, const J &b) { return -ival(a["n"]) < -ival(b["n"]); });
  return J{{"min_n", min_n}, {"min_symbols", min_symbols}, {"base_up", doc["base_up"]}, {"base_down", doc["base_down"]},
           {"top_up", take(tu, 40)}, {"top_down", take(td, 40)}, {"rater_misses", take(misses, 40)}, {"rater_misrates", take(misrates, 40)},
           {"context_flips", take(flips, 40)}, {"acquisition_target_vs_acquirer", acq}};
}

inline std::string pyf(const char *spec, double x) { char b[64]; snprintf(b, sizeof b, spec, x); return b; }
inline std::string rules_repr(const J &rules) {          // str() of [[rule, n], ...]
  std::string s = "[";
  bool first = true;
  for(auto &x : rules) {
    s += first ? "" : ", ";
    first = false;
    s += "[" + (x[0].is_null() ? std::string("None") : otr::py_repr(x[0])) + ", " + std::to_string(ival(x[1])) + "]";
  }
  return s + "]";
}
inline std::string suggestions_md(const J &ranked) {
  std::string o = "# Suggested rater changes (review only; nothing here edits rating.py)\n\n";
  o += "Base rates: up " + pyf("%.1f", fv(ranked["base_up"]) * 100) + "%, down " + pyf("%.1f", fv(ranked["base_down"]) * 100) +
       "%; phrases with n >= " + std::to_string(ival(ranked["min_n"])) + ".\n\n";
  o += "## Up triggers the rater does not rate explode / up_lot\n";
  int c = 0;
  for(auto &r : ranked["rater_misses"]) {
    if(r["issue"].get<std::string>().find("up trigger") == std::string::npos || c >= 20) continue;
    c++;
    o += "- `" + r["phrase"].get<std::string>() + "` n=" + std::to_string(ival(r["n"])) + " P(up)=" + pyf("%.2f", fv(r["p_up"])) + " lift " +
         pyf("%.1f", fv(r["lift_up"])) + "x, rules now " + rules_repr(r["rules"]) + ": consider an up_lot rule (or raise its confidence)\n";
  }
  o += "\n## Down triggers the rater does not rate down_lot / dumped\n";
  c = 0;
  for(auto &r : ranked["rater_misses"]) {
    if(r["issue"].get<std::string>().find("down trigger") == std::string::npos || c >= 20) continue;
    c++;
    o += "- `" + r["phrase"].get<std::string>() + "` n=" + std::to_string(ival(r["n"])) + " P(down)=" + pyf("%.2f", fv(r["p_down"])) + " lift " +
         pyf("%.1f", fv(r["lift_down"])) + "x, rules now " + rules_repr(r["rules"]) + ": consider a down_lot rule\n";
  }
  o += "\n## Misrated (the rating points the wrong way on average)\n";
  c = 0;
  for(auto &r : ranked["rater_misrates"]) {
    if(c++ >= 20) break;
    o += "- `" + r["phrase"].get<std::string>() + "` n=" + std::to_string(ival(r["n"])) + " mean move " + nh::repr(r["mean_move"]) + "%, " +
         r["issue"].get<std::string>() + ", rules " + rules_repr(r["rules"]) + "\n";
  }
  o += "\n## Context flips (both directions above base: needs context, e.g. target vs acquirer)\n";
  c = 0;
  for(auto &r : ranked["context_flips"]) {
    if(c++ >= 20) break;
    o += "- `" + r["phrase"].get<std::string>() + "` n=" + std::to_string(ival(r["n"])) + " P(up)=" + pyf("%.2f", fv(r["p_up"])) +
         " P(down)=" + pyf("%.2f", fv(r["p_down"])) + "\n";
  }
  return o + "\n";
}

inline J phrases_build(const std::string &out, long long min_n = 5, const std::string &day = "", bool write = true) {
  std::vector<J> all = load_lines(glob_sorted(out + "/phrases/items", ".jsonl"));
  if(all.empty()) return J::object();
  std::vector<const J *> rows;
  for(auto &r : all) rows.push_back(&r);
  std::set<std::string> dset;
  for(auto *r : rows) dset.insert(nh::repr((*r)["day"]));
  std::vector<std::string> days(dset.begin(), dset.end());
  auto rate = [](const std::vector<const J *> &v, const char *f) { double s = 0; for(auto *r : v) s += (double)ival(get(*r, f)); return s / (double)v.size(); };
  double bu = rate(rows, "up"), bd = rate(rows, "down");
  J doc = J{{"updated", utc_now_iso()}, {"items", (long long)rows.size()}, {"days", J::array({days.front(), days.back()})},
            {"base_up", rnd(bu, 4)}, {"base_down", rnd(bd, 4)},
            {"definition", "up = runner label or max up to the session close >= +10 %; down = dump label or max down <= -10 %;"
                           " P smoothed with a Beta prior of 10 items at the base rate"},
            {"windows", J::object()}, {"by_price", J::object()}, {"by_session", J::object()}};
  for(auto &w : std::vector<std::pair<std::string, int>>{{"all", 0}, {"60d", 60}, {"20d", 20}, {"5d", 5}}) {
    std::vector<const J *> sub;
    if(!w.second) sub = rows;
    else {
      std::set<std::string> keep;
      size_t from = (size_t)w.second < days.size() ? days.size() - (size_t)w.second : 0;
      for(size_t i = from; i < days.size(); i++) keep.insert(days[i]);
      for(auto *r : rows) if(keep.count(nh::repr((*r)["day"]))) sub.push_back(r);
    }
    if(sub.empty()) continue;
    double sbu = rate(sub, "up"), sbd = rate(sub, "down");
    J ph = J::object();
    long long need = w.first == "all" ? 2 : min_n;
    for(auto &kv : pindex(sub)) if((long long)kv.second.size() >= need) ph[kv.first] = phrase_summary(kv.second, sbu, sbd);
    doc["windows"][w.first] = J{{"n", (long long)sub.size()}, {"base_up", rnd(sbu, 4)}, {"base_down", rnd(sbd, 4)}, {"phrases", ph}};
  }
  for(auto &fk : std::vector<std::pair<std::string, std::string>>{{"price_bucket", "by_price"}, {"session", "by_session"}}) {
    std::map<std::string, std::vector<const J *>> groups;
    for(auto *r : rows) groups[or_q(get(*r, fk.first.c_str()), "unknown")].push_back(r);
    for(auto &g : groups) {
      double gbu = rate(g.second, "up"), gbd = rate(g.second, "down");
      J ph = J::object();
      for(auto &kv : pindex(g.second)) if((long long)kv.second.size() >= min_n) ph[kv.first] = phrase_summary(kv.second, gbu, gbd);
      doc[fk.second][g.first] = J{{"n", (long long)g.second.size()}, {"base_up", rnd(gbu, 4)}, {"base_down", rnd(gbd, 4)}, {"phrases", ph}};
    }
  }
  J ranked = phrase_rank(doc, rows, min_n);
  if(write) {
    std::string d = out + "/phrases";
    write_json_file(d + "/phrase_stats.json", doc);
    write_json_file(d + "/ranked.json", ranked);
    { std::ofstream o(d + "/suggested_rater_changes.md", std::ios::binary); o << suggestions_md(ranked); }
    std::vector<std::string> which = day.empty() ? days : std::vector<std::string>{day};
    for(auto &dd : which) {
      std::vector<const J *> sub;
      for(auto *r : rows) if(nh::repr((*r)["day"]) == dd) sub.push_back(r);
      if(sub.empty()) continue;
      J ph = J::object();
      for(auto &kv : pindex(sub)) {
        long long u = 0, dn = 0;
        PySum s;
        for(auto *x : kv.second) {
          u += ival(get(*x, "up")); dn += ival(get(*x, "down"));
          const J &m = get(*x, "r_next_close");
          if(pytrue(m)) s.add(m); else s.add_int(0);
        }
        ph[kv.first] = J{{"n", (long long)kv.second.size()}, {"up", u}, {"down", dn}, {"sum_move", s.is_float() ? J(rnd(s.value(), 2)) : s.json()}};
      }
      write_json_file(d + "/phrase_delta_" + dd + ".json", J{{"day", dd}, {"items", (long long)sub.size()}, {"phrases", ph}});
    }
  }
  return doc;
}

// ---- the queue rank (priors.rank_queue) ----
// Scores queued closed-market items (closed_item records without outcomes) with the current priors, highest first
inline std::vector<J> rank_queue(const std::string &out, std::vector<J> items) {
  std::set<std::string> types = {"closed_item"};
  std::vector<J> all = load_runners(out, &types);
  std::vector<const J *> rows;
  for(auto &r : all) if(pytrue(get(r, "traded_pre"))) rows.push_back(&r);
  if(rows.empty()) return {};
  double ran = 0;
  for(auto *r : rows) ran += (double)ival(get(*r, "ran"));
  double base = std::max(ran / (double)rows.size(), 1e-3);
  J tab = table(rows, "ran", base);
  for(auto &it : items) it["p_run"] = rnd(score(it, tab, base, score_dims()), 4);
  std::stable_sort(items.begin(), items.end(), [](const J &a, const J &b) { return -fv(a["p_run"]) < -fv(b["p_run"]); });
  return items;
}

// ---- the CSV exports (learn/export.py) ----
inline std::string csv_cell(const J &v) {
  std::string s;
  if(v.is_null()) s = "";
  else if(v.is_string()) s = v.get<std::string>();
  else if(v.is_array()) {
    bool first = true;
    for(auto &x : v) { if(!first) s += ";"; first = false; s += x.is_string() ? x.get<std::string>() : otr::py_repr(x); }   // str(x)
  } else s = otr::py_repr(v);                                      // str(): a dict as Python prints it
  if(s.find_first_of(",\"\r\n") == std::string::npos) return s;      // csv.QUOTE_MINIMAL
  std::string q = "\"";
  for(char c : s) { if(c == '"') q += '"'; q += c; }
  return q + "\"";
}
inline long write_csv(const std::string &path, const std::vector<J> &rows) {
  std::vector<std::string> cols;
  for(auto &r : rows)
    for(auto it = r.begin(); it != r.end(); ++it)
      if(std::find(cols.begin(), cols.end(), it.key()) == cols.end() && (it.key().empty() || it.key()[0] != '_')) cols.push_back(it.key());
  std::ofstream o(path, std::ios::binary);
  for(size_t i = 0; i < cols.size(); i++) o << (i ? "," : "") << csv_cell(J(cols[i]));
  o << "\r\n";
  for(auto &r : rows) {
    for(size_t i = 0; i < cols.size(); i++) o << (i ? "," : "") << (r.contains(cols[i]) ? csv_cell(r[cols[i]]) : std::string());
    o << "\r\n";
  }
  return (long)rows.size();
}
// runners.csv (with each runner's detect / trade miss), news_volume.csv, closed_market_items.csv
inline std::string export_csv(const std::string &out, const std::string &dest) {
  nh::makedirs(dest);
  std::vector<J> rows = load_runners(out);
  std::vector<J> runners, news, closed;
  std::map<std::string, const J *> miss, tmiss;
  for(auto &r : rows) {
    std::string t = get(r, "type").is_string() ? get(r, "type").get<std::string>() : std::string();
    if(t == "miss" && get(r, "stage") == J("detect")) miss[nh::repr(get(r, "runner_key"))] = &r;
    if(t == "miss" && get(r, "stage") == J("trade")) tmiss[nh::repr(get(r, "runner_key"))] = &r;
  }
  for(auto &r : rows) {
    std::string t = get(r, "type").is_string() ? get(r, "type").get<std::string>() : std::string();
    if(t == "runner") {
      J x = r;
      std::string k = nh::repr(get(r, "key"));
      auto m = miss.find(k), tm = tmiss.find(k);
      x["miss_reason"] = m != miss.end() ? get(*m->second, "reason") : J("");
      x["miss_detail"] = m != miss.end() ? (m->second->contains("detail") ? (*m->second)["detail"] : J("")) : J("");
      x["trade_miss"] = tm != tmiss.end() ? get(*tm->second, "reason") : J("");
      runners.push_back(x);
    } else if(t == "news") news.push_back(r);
    else if(t == "closed_item") closed.push_back(r);
  }
  long n1 = write_csv(dest + "/runners.csv", runners);
  long n2 = write_csv(dest + "/news_volume.csv", news);
  long n3 = write_csv(dest + "/closed_market_items.csv", closed);
  return "runners.csv " + std::to_string(n1) + ", news_volume.csv " + std::to_string(n2) + ", closed_market_items.csv " + std::to_string(n3) +
         " rows in " + dest;
}

}  // namespace osl

#endif
