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
// news_db.h: the SIP run's news from the OSA news database (no request):
// what osa_sip/news_source.py (NewsStackProvider.news for a symbol the
// news manager covers), catalysts.get_catalysts (news only), engine.
// news_inputs and run_inputs.news_fields give a symbol's inputs.json news
// fields, and osa_news/hot.read_hot the run's news hot list.
//
// A symbol the manager does not cover (stopped manager, not polled in the
// last 20 minutes) is reported "covered": false with the database's items
// only: the Python gatherer's direct fetch (Finviz / Alpaca / Benzinga, then
// Yahoo as the last fallback) adds the rest.
//
// Equal timestamps: both sides sort stably (catalysts.get_catalysts
// sort_values(kind='stable'), std::stable_sort here), so ties keep the
// news stack's order. (pandas' default quicksort ordered them by CPU:
// numpy 1.26's AVX-512 argsort differs from the scalar one.)
// ----------------------------------------------------------- //
#ifndef OSA_FETCH_NEWS_DB_H
#define OSA_FETCH_NEWS_DB_H

#include <sys/file.h>
#include <sys/stat.h>
#include <fcntl.h>
#include <unistd.h>

#include <algorithm>
#include <cmath>
#include <filesystem>
#include <fstream>
#include <map>
#include <regex>
#include <set>
#include <string>
#include <vector>

#include "fetch_common.h"
#include "finviz.h"

namespace osafetch {

// ---- paths (osa_news/paths.py, with the data folder given) ----
inline bool _isdir(const std::string &p) { struct stat st; return stat(p.c_str(), &st) == 0 && S_ISDIR(st.st_mode); }
inline std::string news_db_tree(const std::string &data, const std::string &name) {
  std::string db = data + "/db/news/" + name, old = data + "/news/" + name;
  if(_isdir(db)) return db;
  if(_isdir(old)) return old;
  return db;
}
inline std::string news_manager_root(const std::string &data) {
  const char *e = getenv("OSA_NEWS_MANAGER_DIR");
  return e && *e ? std::string(e) : data + "/var/osa_news_manager";
}
inline std::string safe_symbol(const std::string &s) {         // store._safe
  std::string o;
  for(char c : s) {
    char u = (char)std::toupper((unsigned char)c);
    o += (std::isalnum((unsigned char)u) && !(u >= 'a' && u <= 'z')) || u == '.' || u == '-' || u == '^' ? u : '_';
  }
  return o;
}
inline bool read_ojson(const std::string &path, ojson &out) {
  std::ifstream f(path);
  if(!f) return false;
  try { out = ojson::parse(f); } catch(...) { return false; }
  return true;
}
inline bool truthy(const ojson &j) {
  if(j.is_null()) return false;
  if(j.is_boolean()) return j.get<bool>();
  if(j.is_number()) return j.get<double>() != 0;
  if(j.is_string() || j.is_array() || j.is_object()) return !j.empty();
  return true;
}

// 'YYYY-MM-DDTHH:MM:SS[.f](Z|+HH:MM|-HH:MM)' -> UTC seconds; false when unreadable (items.parse_iso; naive = UTC)
inline bool parse_iso_utc(const std::string &t, double &out) {
  int y, mo, d, h = 0, mi = 0, s = 0, n = 0;
  if(t.size() < 10 || sscanf(t.c_str(), "%4d-%2d-%2d%n", &y, &mo, &d, &n) != 3 || n != 10) return false;
  size_t i = 10;
  double frac = 0;
  if(i < t.size() && (t[i] == 'T' || t[i] == ' ')) {
    int m = 0;
    if(sscanf(t.c_str() + i + 1, "%2d:%2d%n", &h, &mi, &m) != 2 || m != 5) return false;
    i += 1 + m;
    if(i < t.size() && t[i] == ':') {
      if(sscanf(t.c_str() + i + 1, "%2d%n", &s, &m) != 1 || m != 2) return false;
      i += 3;
      if(i < t.size() && t[i] == '.') {
        size_t j = i + 1; double scale = 0.1;
        while(j < t.size() && std::isdigit((unsigned char)t[j])) { frac += (t[j] - '0') * scale; scale /= 10; j++; }
        if(j == i + 1) return false;
        i = j;
      }
    }
  }
  int off = 0;
  if(i < t.size()) {
    if(t[i] == 'Z' && i + 1 == t.size()) {}
    else if((t[i] == '+' || t[i] == '-') && i + 6 == t.size() && t[i + 3] == ':') {
      int oh = std::atoi(t.substr(i + 1, 2).c_str()), om = std::atoi(t.substr(i + 4, 2).c_str());
      off = (t[i] == '-' ? -1 : 1) * (oh * 3600 + om * 60);
    } else return false;
  }
  if(mo < 1 || mo > 12 || d < 1 || d > 31 || h > 23 || mi > 59 || s > 59) return false;
  out = (double)(dnum(y, mo, d) * 86400 + h * 3600 + mi * 60 + s - off) + frac;
  return true;
}
inline std::string iso_z(int64_t t) { time_t x = (time_t)t; struct tm g; gmtime_r(&x, &g); char b[32]; strftime(b, sizeof(b), "%Y-%m-%dT%H:%M:%SZ", &g); return b; }
inline int64_t et_offset(int64_t t) { time_t x = (time_t)t; struct tm l; localtime_r(&x, &l); return (int64_t)l.tm_gmtoff; }   // TZ=America/New_York

// ---- coverage (osa_news/reader.Coverage) ----
inline bool news_manager_fresh(const std::string &data, double now) {
  std::string root = news_manager_root(data);
  bool running = false;
  std::string lock = root + "/manager.lock";
  if(access(lock.c_str(), F_OK) == 0) {
    int fd = open(lock.c_str(), O_RDWR | O_CREAT | O_APPEND, 0644);
    if(fd >= 0) {
      if(flock(fd, LOCK_EX | LOCK_NB) != 0) running = true;
      else flock(fd, LOCK_UN);
      close(fd);
    }
  }
  if(!running) return false;
  struct stat st;
  if(stat((root + "/heartbeat").c_str(), &st) != 0) return false;
  double mt = st.st_mtim.tv_sec + st.st_mtim.tv_nsec / 1e9;
  if(!(now - mt < 180)) return false;
  ojson s = ojson::object();
  if(!read_ojson(root + "/state.json", s) || !s.is_object()) s = ojson::object();
  if(s.contains("active") && !truthy(s["active"])) return false;
  if(s.contains("stopped") && truthy(s["stopped"])) return false;
  if(s.contains("paused") && truthy(s["paused"])) return false;
  return true;
}
struct NewsCoverage {
  bool fresh = false;
  double now = 0;
  ojson symbols = ojson::object();
  NewsCoverage(const std::string &data, double now_) : now(now_) {
    fresh = news_manager_fresh(data, now_);
    if(fresh) {
      ojson w;
      if(read_ojson(data + "/news/watch.json", w) && w.is_object() && w.contains("symbols") && w["symbols"].is_object())
        symbols = w["symbols"];
    }
  }
  bool covered(const std::string &sym) const {
    if(!fresh) return false;
    std::string u = sym; for(auto &c : u) c = (char)std::toupper((unsigned char)c);
    if(!symbols.contains(u) || !symbols[u].is_object()) return now < 1200;
    const ojson &r = symbols[u];
    double last = r.contains("polled") && r["polled"].is_number() ? r["polled"].get<double>() : 0;
    return now - last < 1200;
  }
};

// ---- a symbol's news fields (news_source.as_yahoo -> catalysts.get_catalysts news -> engine.news_inputs +
//      run_inputs.news_fields) ----
inline const std::map<std::string, int> &news_scores() {
  static const std::map<std::string, int> m = {{"explode", 3}, {"up_lot", 2}, {"up_little", 1}, {"down_little", -1},
                                               {"down_lot", -2}, {"dumped", -3}};
  return m;
}
inline std::string tag_headline(const std::string &title) {
  static const std::vector<std::pair<std::string, std::regex>> tags = [] {
    auto r = [](const char *p) { return std::regex(p, std::regex::ECMAScript | std::regex::icase); };
    return std::vector<std::pair<std::string, std::regex>>{
      {"Earnings", r("earnings|quarter|q[1-4]\\b|revenue|eps|results|profit")},
      {"Guidance", r("guidance|outlook|forecast|raises|lowers|cuts")},
      {"Analyst", r("upgrade|downgrade|price target|initiat|overweight|underweight|outperform|neutral rating")},
      {"M&A", r("acqui|merger|buyout|takeover|deal to buy|to be bought")},
      {"Regulatory", r("fda|sec\\b|approval|antitrust|regulator|probe|investigation|ftc|doj")},
      {"Legal", r("lawsuit|sues|settle|court|verdict")},
      {"Capital", r("offering|buyback|repurchase|dividend|split|debt|notes due")},
      {"Product", r("launch|unveil|release|partnership|contract|order")},
      {"Management", r("\\bceo\\b|\\bcfo\\b|resign|appoint|steps down|executive")},
      {"Short squeeze", r("short squeeze|short sellers?|short interest|squeez")}};
  }();
  std::string out;
  for(auto &t : tags) if(std::regex_search(title, t.second)) out += (out.empty() ? "" : ", ") + t.first;
  return out.empty() ? "General" : out;
}
inline bool is_halt_notice(const std::string &title, const std::string &apis) {
  static const std::regex re(
    "trading (?:halt|pause)|\\b(?:trading|shares|stock) (?:was |were |is |are )?halted\\b|circuit[- ]breaker|"
    "volatility (?:pause|halt)|\\bLULD\\b|\\bLUDP\\b|"
    "\\bresum(?:e|es|ed|ing)\\b[^.;]{0,20}\\btrad(?:e|es|ed|ing)\\b|resumption of trading",
    std::regex::ECMAScript | std::regex::icase);
  std::stringstream ss(apis); std::string a;
  while(std::getline(ss, a, ',')) if(trim(a) == "nasdaq_halts") return true;
  return std::regex_search(title, re);
}
inline std::string pystrip(const std::string &s) {
  size_t a = 0, b = s.size();
  while(a < b && std::isspace((unsigned char)s[a])) a++;
  while(b > a && std::isspace((unsigned char)s[b - 1])) b--;
  return s.substr(a, b - a);
}

struct NewsRow { int64_t t, k; std::string tags, detail, apis, rating; };   // t: UTC s; k: the sort key (wall s when naive)

// news_for(symbol, days=7): the database's items of the last 7 days, newest first (stable)
inline std::vector<ojson> news_for(const std::string &data, const std::string &sym, double now, double days = 7) {
  ojson doc;
  std::vector<ojson> out;
  if(!read_ojson(news_db_tree(data, "by_symbol") + "/" + safe_symbol(sym) + ".json", doc) || !doc.is_object()) return out;
  if(!doc.contains("items") || !doc["items"].is_array()) return out;
  // iso(utc_now() - days): whole seconds of the shifted time, as strftime prints them
  std::string start = iso_z((int64_t)std::floor(now - days * 86400.0));
  for(auto &i : doc["items"]) {
    std::string t = i.is_object() && i.contains("time") && i["time"].is_string() ? i["time"].get<std::string>() : "";
    if(t >= start) out.push_back(i);
  }
  std::stable_sort(out.begin(), out.end(), [](const ojson &a, const ojson &b) {
    std::string ta = a.contains("time") && a["time"].is_string() ? a["time"].get<std::string>() : "";
    std::string tb = b.contains("time") && b["time"].is_string() ? b["time"].get<std::string>() : "";
    return ta > tb;
  });
  return out;
}

inline std::string jstr_of(const ojson &o, const char *k) {
  return o.is_object() && o.contains(k) && o[k].is_string() ? o[k].get<std::string>() : "";
}

// ---- subjects (news_source.about / mark + get_catalysts, 11/10) ----
// The database files an item under every symbol it names; its "subjects" are the symbols it is ABOUT. An item whose
// subjects leave the symbol out is context only (a mention: another company's story naming the ticker) and never a
// catalyst: split_subjects keeps the symbol's own items and the ones with no "subjects" (stored before subjects:
// counted as before) and counts the context ones (news_context_count; only items with a readable time, as as_yahoo).
struct SubjectCounts { int about = 0, context = 0, no_subjects = 0; };
inline int about_symbol(const ojson &item, const std::string &sym) {     // 1 about, 0 mention only, -1 unknown
  if(!item.is_object() || !item.contains("subjects") || !item["subjects"].is_array()) return -1;
  std::string u = sym;
  for(auto &c : u) c = (char)std::toupper((unsigned char)c);
  for(auto &x : item["subjects"]) {
    std::string v = x.is_string() ? x.get<std::string>() : x.dump();
    for(auto &c : v) c = (char)std::toupper((unsigned char)c);
    if(v == u) return 1;
  }
  return 0;
}
inline std::vector<ojson> split_subjects(const std::vector<ojson> &items, const std::string &sym, SubjectCounts &c) {
  std::vector<ojson> keep;
  for(auto &i : items) {
    double ts;
    bool timed = parse_iso_utc(jstr_of(i, "time"), ts);
    int a = about_symbol(i, sym);
    if(a == 0) { if(timed) c.context++; continue; }
    if(timed) { if(a == 1) c.about++; else c.no_subjects++; }
    keep.push_back(i);
  }
  return keep;
}

// the inputs.json news fields of one symbol. now_ns: the run's time (pd.Timestamp.now, UTC ns); naive: the daily
// bars' index has no tz (get_catalysts then works in US Eastern wall time)
inline ojson news_fields(const std::vector<ojson> &items, int64_t now_ns, int news_days, bool naive) {
  std::vector<NewsRow> rows;
  int64_t now_s_floor = (int64_t)std::floor(now_ns / 1e9);
  for(auto &i : items) {
    double ts;
    if(!parse_iso_utc(jstr_of(i, "time"), ts)) continue;
    int64_t t = (int64_t)ts;                                    // int(ts.timestamp())
    std::string title = pystrip(jstr_of(i, "title"));
    if(title.empty()) continue;
    // (now - when).days: whole days, floored (wall time when naive)
    int64_t now_w_ns = now_ns, t_w_ns = t * 1000000000LL;
    if(naive) { now_w_ns += et_offset(now_s_floor) * 1000000000LL; t_w_ns += et_offset(t) * 1000000000LL; }
    int64_t diff = now_w_ns - t_w_ns;
    int64_t dd = diff >= 0 ? diff / 86400000000000LL : -((-diff + 86400000000000LL - 1) / 86400000000000LL);
    if(dd > news_days) continue;
    NewsRow r;
    r.t = t;
    r.k = naive ? t + et_offset(t) : t;    // naive: get_catalysts sorts wall times (1 a.m. twice on the fall-back night)
    std::vector<std::string> tg;
    if(i.contains("tags") && i["tags"].is_array()) for(auto &x : i["tags"]) tg.push_back(x.is_string() ? x.get<std::string>() : x.dump());
    if(!tg.empty()) { for(size_t k = 0; k < tg.size(); k++) r.tags += (k ? ", " : "") + tg[k]; }
    else r.tags = tag_headline(title);
    r.detail = title;
    if(i.contains("apis") && i["apis"].is_array()) {
      size_t k = 0;
      for(auto &x : i["apis"]) r.apis += (k++ ? ", " : "") + (x.is_string() ? x.get<std::string>() : x.dump());
    }
    r.rating = jstr_of(i, "rating");
    rows.push_back(r);
  }
  // sort_values('Timestamp', kind='stable')
  std::stable_sort(rows.begin(), rows.end(), [](const NewsRow &a, const NewsRow &b) { return a.k < b.k; });
  ojson out = ojson::object();
  bool tie = false;
  if(rows.empty()) {
    out["news_count"] = 0; out["tagged_news_count"] = 0; out["latest_news"] = ""; out["news_tags"] = "";
    out["news_newest_ns"] = nullptr; out["news_naive"] = false; out["news_sources"] = ""; out["news_rating"] = "";
    out["tie"] = false;
    return out;
  }
  int tagged = 0;
  std::set<std::string> tagset, apiset;
  for(auto &r : rows) {
    if(r.tags != "General") tagged++;
    std::stringstream ss(r.tags); std::string t;
    while(std::getline(ss, t, ',')) tagset.insert(pystrip(t));
    if(!r.tags.empty() && r.tags.back() == ',') tagset.insert("");
    std::stringstream sa(r.apis); std::string a;
    while(std::getline(sa, a, ',')) { a = pystrip(a); if(!a.empty()) apiset.insert(a); }
  }
  out["news_count"] = (int)rows.size();
  out["tagged_news_count"] = tagged;
  out["latest_news"] = rows.back().detail;
  { // the last headline: other rows at the same newest time with another headline
    int64_t kmax = rows.back().k;
    for(auto &r : rows) if(r.k == kmax && r.detail != rows.back().detail) tie = true;
  }
  std::string tags;
  for(auto &t : tagset) tags += (tags.empty() ? "" : ", ") + t;
  out["news_tags"] = tags;
  // news_fields: the newest row's ns (UTC; wall ns when naive), the APIs, the rating
  int64_t tmax = rows.back().t;
  out["news_newest_ns"] = naive ? (tmax + et_offset(tmax)) * 1000000000LL : tmax * 1000000000LL;
  out["news_naive"] = naive;
  std::string src;
  for(auto &a : apiset) src += (src.empty() ? "" : ", ") + a;
  out["news_sources"] = src;
  const auto &S = news_scores();
  std::string best; int besta = -1; int64_t bestt = 0;
  for(auto &r : rows) {
    auto it = S.find(r.rating);
    if(it == S.end()) continue;
    if(it->second > 0 && is_halt_notice(r.detail, r.apis)) continue;
    int a = std::abs(it->second);
    if(a > besta) { besta = a; best = r.rating; bestt = r.k; }
    else if(a == besta && r.k == bestt && r.rating != best) tie = true;
  }
  out["news_rating"] = best;
  out["tie"] = tie;
  return out;
}

// news_source.as_yahoo: the items in the flat layout get_catalysts reads (an item without a readable time dropped)
inline ojson as_yahoo(const std::vector<ojson> &items) {
  ojson out = ojson::array();
  for(auto &i : items) {
    double ts;
    if(!parse_iso_utc(jstr_of(i, "time"), ts)) continue;
    auto get = [&](const char *k, const ojson &d) { return i.is_object() && i.contains(k) ? i[k] : d; };
    auto list_or_empty = [&](const char *k) { ojson v = get(k, ojson::array()); return truthy(v) && v.is_array() ? v : ojson::array(); };
    ojson o = ojson::object();
    o["title"] = get("title", "");
    o["providerPublishTime"] = (int64_t)std::floor(ts);
    o["publisher"] = get("publisher", "");
    o["link"] = get("url", "");
    o["apis"] = list_or_empty("apis");
    o["kind"] = get("kind", "news");
    o["tags"] = list_or_empty("tags");
    o["rating"] = get("rating", "");
    if(i.is_object() && i.contains("subjects") && i["subjects"].is_array()) o["subjects"] = i["subjects"];
    out.push_back(o);
  }
  return out;
}

// ---- the news hot list (osa_news/hot.read_hot, max_age_min given) ----
inline std::vector<ojson> read_hot(const std::string &data, double max_age_min, double now) {
  ojson doc;
  std::vector<ojson> out;
  if(!read_ojson(data + "/news/hot/hot_list.json", doc) || !doc.is_object() || !doc.contains("items") || !doc["items"].is_array())
    return out;
  for(auto &e : doc["items"]) {
    std::string pub = jstr_of(e, "published"), fa = jstr_of(e, "fresh_at");
    std::string fresh = std::max(pub, fa);
    double ts;
    if(max_age_min >= 0) {
      if(!parse_iso_utc(fresh, ts)) continue;
      double age = now - ts;
      if(age > max_age_min * 60 || (age < 0 && fa == fresh)) continue;
    }
    out.push_back(e);
  }
  return out;
}

}  // namespace osafetch

#endif  // OSA_FETCH_NEWS_DB_H
