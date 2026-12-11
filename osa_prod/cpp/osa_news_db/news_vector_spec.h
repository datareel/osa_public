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
// news_vector_spec.h: the news object database's story vectors,
// frozen spec v1, the C++ twin of python/osa_news/osa_news/vectors.py
// (the development version; the rules and the feature list are
// there). Plain float arrays: no DataReel header. Every step is the
// Python one in the same order, in double, rounded to float32 at the
// end, so the two give the same bits (python/osa_news/tests/
// test_news_vectors.py drives cpp/bin/osa_news_vector on thousands of
// inputs). Build with -ffp-contract=off (no fused multiply-add).
//
//   MarketInput / WorldInput (NaN = not known)
//   market_vector(in) -> std::vector<float> (MARKET_DIM)
//   world_vector(in)  -> std::vector<float> (WORLD_DIM)
//   spec_id("market" | "world")
// Header only.
// ----------------------------------------------------------- //
#ifndef OSA_NEWS_VECTOR_SPEC_H
#define OSA_NEWS_VECTOR_SPEC_H

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <limits>
#include <set>
#include <string>
#include <vector>

namespace newsvec {

const char *const SPEC_VERSION = "v1";
const size_t PHRASE_BUCKETS = 64;
const double NaN = std::numeric_limits<double>::quiet_NaN();

inline const std::vector<std::string> &RATINGS() { static const std::vector<std::string> v = {"explode", "up_lot", "up_little", "down_little", "down_lot", "dumped"}; return v; }
inline const std::vector<std::string> &KINDS() { static const std::vector<std::string> v = {"halt", "filing", "press_release", "analyst", "news"}; return v; }
inline const std::vector<std::string> &TAGS() {
  static const std::vector<std::string> v = {"Earnings", "Guidance", "Analyst", "M&A", "Regulatory", "Legal", "Capital",
                                             "Product", "Management", "Short squeeze", "Offering", "13D", "Halt"};
  return v;
}
inline const std::vector<std::string> &SESSIONS() { static const std::vector<std::string> v = {"closed", "pre", "regular", "post", "evening"}; return v; }
inline const std::vector<double> &PRICE_BANDS() { static const std::vector<double> v = {1.0, 5.0, 20.0, 100.0}; return v; }
inline const std::vector<std::string> &CATEGORIES() {
  static const std::vector<std::string> v = {"policy", "data", "trade", "conflict", "disaster", "energy", "credit", "politics", "markets"};
  return v;
}
struct RegionGroup { std::string name; std::vector<std::string> members; };
inline const std::vector<RegionGroup> &REGION_GROUPS() {
  static const std::vector<RegionGroup> v = {
    {"united_states", {"United States"}}, {"china", {"China"}}, {"japan", {"Japan"}},
    {"europe", {"European Union", "United Kingdom", "Germany"}}, {"middle_east", {"Israel", "Iran", "Saudi Arabia"}},
    {"russia_ukraine", {"Russia", "Ukraine"}}, {"americas_other", {"Mexico", "Canada"}}, {"asia_other", {"India", "Taiwan"}}};
  return v;
}
inline const std::set<std::string> &STOP_WORDS() {
  static const std::set<std::string> v = {"the", "an", "of", "to", "in", "on", "for", "and", "or", "with", "at", "by",
                                          "from", "as", "is", "its", "it", "after", "says", "be", "are", "was", "will",
                                          "has", "have", "that", "this", "than", "into", "over", "new"};
  return v;
}

inline std::vector<std::string> market_features() {
  std::vector<std::string> n;
  for(auto &r : RATINGS()) n.push_back("rating:" + r);
  n.push_back("rating:none");
  for(auto &k : KINDS()) n.push_back("kind:" + k);
  n.push_back("kind:other");
  for(auto &t : TAGS()) n.push_back("tag:" + t);
  n.push_back("sources");
  for(auto &s : SESSIONS()) n.push_back("session:" + s);
  n.push_back("time_of_day");
  for(const char *f : {"prior_move", "gap", "rvol", "float"}) { n.push_back(f); n.push_back(std::string(f) + ":missing"); }
  for(const char *p : {"price:<1", "price:1-5", "price:5-20", "price:20-100", "price:>=100", "price:missing"}) n.push_back(p);
  for(size_t i = 0; i < PHRASE_BUCKETS; i++) n.push_back("phrase:" + std::to_string(i));
  return n;
}

inline std::vector<std::string> world_features() {
  std::vector<std::string> n;
  for(auto &c : CATEGORIES()) n.push_back("category:" + c);
  n.push_back("category:other");
  for(const char *x : {"scheduled", "surprise", "surprise:missing"}) n.push_back(x);
  for(auto &g : REGION_GROUPS()) n.push_back("region:" + g.name);
  n.push_back("region:other");
  n.push_back("sources");
  for(auto &s : SESSIONS()) n.push_back("session:" + s);
  n.push_back("time_of_day");
  for(const char *f : {"spy_move", "qqq_move", "vixy_move"}) { n.push_back(f); n.push_back(std::string(f) + ":missing"); }
  for(size_t i = 0; i < PHRASE_BUCKETS; i++) n.push_back("phrase:" + std::to_string(i));
  return n;
}

inline size_t MARKET_DIM() { static const size_t n = market_features().size(); return n; }
inline size_t WORLD_DIM() { static const size_t n = world_features().size(); return n; }

inline uint64_t fnv1a64(const std::string &s) {
  uint64_t h = 0xcbf29ce484222325ULL;
  for(unsigned char b : s) { h ^= b; h *= 0x100000001b3ULL; }
  return h;
}

// news/market/v1/<16 hex> | news/world/v1/<16 hex>: the gxVectorIndex spec text
inline std::string spec_id(const std::string &branch) {
  std::vector<std::string> names = branch == "market" ? market_features() : world_features();
  std::string j;
  for(size_t i = 0; i < names.size(); i++) j += (i ? "\n" : "") + names[i];
  char b[24];
  snprintf(b, sizeof(b), "%016llx", (unsigned long long)fnv1a64(j));
  return "news/" + branch + "/" + SPEC_VERSION + "/" + b;
}

inline std::vector<std::string> tokens(const std::string &title) {
  std::vector<std::string> out;
  std::string cur;
  for(unsigned char b : title) {
    if(b >= 65 && b <= 90) b = (unsigned char)(b + 32);
    if((b >= 97 && b <= 122) || (b >= 48 && b <= 57)) { cur.push_back((char)b); continue; }
    if(!cur.empty()) { out.push_back(cur); cur.clear(); }
  }
  if(!cur.empty()) out.push_back(cur);
  std::vector<std::string> kept;
  for(auto &t : out) if(t.size() >= 2 && !STOP_WORDS().count(t)) kept.push_back(t);
  return kept;
}

inline void phrase_block(const std::string &title, std::vector<double> &v) {
  std::vector<double> p(PHRASE_BUCKETS, 0.0);
  std::vector<std::string> ts = tokens(title), grams = ts;
  for(size_t i = 0; i + 1 < ts.size(); i++) grams.push_back(ts[i] + " " + ts[i + 1]);
  for(auto &g : grams) p[fnv1a64(g) % PHRASE_BUCKETS] += 1.0;
  double s = 0.0;
  for(double x : p) s += x * x;
  if(s > 0) { double n = std::sqrt(s); for(double &x : p) x = x / n; }
  v.insert(v.end(), p.begin(), p.end());
}

inline bool known(double x) { return std::isfinite(x); }
inline double clip(double x, double lo, double hi) { return x < lo ? lo : x > hi ? hi : x; }

inline void onehot(const std::string &value, const std::vector<std::string> &choices, std::vector<double> &v) {
  size_t at = choices.size();
  for(size_t i = 0; i < choices.size(); i++) if(choices[i] == value) { at = i; break; }
  for(size_t i = 0; i <= choices.size(); i++) v.push_back(i == at ? 1.0 : 0.0);
}

inline double sources_value(double n) { return known(n) && n > 0 ? clip(std::log10(1.0 + n) / 1.0, 0.0, 1.0) : 0.0; }
inline void session_value(const std::string &s, std::vector<double> &v) {
  for(auto &x : SESSIONS()) v.push_back(x == s ? 1.0 : 0.0);
}
inline double tod_value(double m) { return known(m) ? clip(m / 1440.0, 0.0, 1.0) : 0.0; }
inline void move_value(double x, std::vector<double> &v) {
  if(!known(x)) { v.push_back(0.0); v.push_back(1.0); }
  else { v.push_back(clip(x / 20.0, -1.0, 1.0)); v.push_back(0.0); }
}

inline std::vector<float> to_f32(const std::vector<double> &v) {
  std::vector<float> out(v.size());
  for(size_t i = 0; i < v.size(); i++) out[i] = (float)v[i];
  return out;
}

struct MarketInput {
  std::string title, rating, kind, session;
  std::vector<std::string> tags;
  double sources = NaN, et_minutes = NaN, prior_move_pct = NaN, gap_pct = NaN, rvol = NaN, float_shares = NaN, price = NaN;
};

struct WorldInput {
  std::string title, category, session;
  bool scheduled = false;
  std::vector<std::string> regions;
  double surprise = NaN, sources = NaN, et_minutes = NaN, spy_move_pct = NaN, qqq_move_pct = NaN, vixy_move_pct = NaN;
};

inline std::vector<float> market_vector(const MarketInput &in) {
  std::vector<double> v;
  onehot(in.rating, RATINGS(), v);
  onehot(in.kind, KINDS(), v);
  for(auto &t : TAGS()) v.push_back(std::find(in.tags.begin(), in.tags.end(), t) != in.tags.end() ? 1.0 : 0.0);
  v.push_back(sources_value(in.sources));
  session_value(in.session, v);
  v.push_back(tod_value(in.et_minutes));
  move_value(in.prior_move_pct, v);
  move_value(in.gap_pct, v);
  if(!known(in.rvol) || in.rvol <= 0) { v.push_back(0.0); v.push_back(1.0); }
  else { v.push_back(clip(std::log10(in.rvol) / 2.0, -1.0, 1.0)); v.push_back(0.0); }
  if(!known(in.float_shares) || in.float_shares <= 0) { v.push_back(0.0); v.push_back(1.0); }
  else { v.push_back(clip((std::log10(in.float_shares) - 6.0) / 4.0, 0.0, 1.0)); v.push_back(0.0); }
  std::vector<double> band(PRICE_BANDS().size() + 2, 0.0);
  if(!known(in.price) || in.price <= 0) band.back() = 1.0;
  else { size_t k = 0; for(double b : PRICE_BANDS()) if(in.price >= b) k++; band[k] = 1.0; }
  v.insert(v.end(), band.begin(), band.end());
  phrase_block(in.title, v);
  return to_f32(v);
}

inline std::vector<float> world_vector(const WorldInput &in) {
  std::vector<double> v;
  onehot(in.category, CATEGORIES(), v);
  v.push_back(in.scheduled ? 1.0 : 0.0);
  if(!known(in.surprise)) { v.push_back(0.0); v.push_back(1.0); }
  else { v.push_back(clip(in.surprise / 3.0, -1.0, 1.0)); v.push_back(0.0); }
  std::set<std::string> known_names;
  for(auto &g : REGION_GROUPS()) {
    bool hit = false;
    for(auto &m : g.members) { known_names.insert(m); if(std::find(in.regions.begin(), in.regions.end(), m) != in.regions.end()) hit = true; }
    v.push_back(hit ? 1.0 : 0.0);
  }
  bool other = false;
  for(auto &r : in.regions) if(!known_names.count(r)) other = true;
  v.push_back(other ? 1.0 : 0.0);
  v.push_back(sources_value(in.sources));
  session_value(in.session, v);
  v.push_back(tod_value(in.et_minutes));
  move_value(in.spy_move_pct, v);
  move_value(in.qqq_move_pct, v);
  move_value(in.vixy_move_pct, v);
  phrase_block(in.title, v);
  return to_f32(v);
}

} // namespace newsvec

#endif
