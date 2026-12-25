// SPDX-License-Identifier: GPL-3.0-or-later
// news_hot_list.cpp: the news hot list from osa_prod's own store (news_hot_list.h, A155).
#include "news_hot_list.h"

#include <algorithm>
#include <cmath>
#include <cstdlib>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <map>
#include <set>
#include <sstream>

#include "calendar.h"
#include "json_io.h"
#include "news_email_source.h"
#include "output_root.h"
#include "lists_common.h"
#include "news_facts.h"
#include "picks.h"

namespace osa::news::hot {

namespace {

std::string utc_iso(Ts t) {
  std::time_t tt = (std::time_t)t;
  std::tm g{};
  gmtime_r(&tt, &g);
  char b[32];
  std::strftime(b, sizeof b, "%Y-%m-%dT%H:%M:%SZ", &g);
  return b;
}

std::string s_of(const OJ &o, const char *k) {
  auto it = o.find(k);
  return it != o.end() && it->is_string() ? it->get<std::string>() : "";
}

bool in(const std::vector<std::string> &v, const std::string &x) { return std::find(v.begin(), v.end(), x) != v.end(); }

OJ val(const OJ &o, const char *k) {
  auto it = o.find(k);
  return it == o.end() ? OJ() : *it;
}

double number(const OJ &o, const char *k) {
  auto it = o.find(k);
  return it != o.end() && it->is_number() ? it->get<double>() : 0;
}

std::vector<std::string> words(const std::string &t) {
  std::istringstream in(normalize_title(t));
  std::vector<std::string> v;
  for(std::string w; in >> w;) v.push_back(w);
  return v;
}

std::string et_day(const std::string &utc) {
  Ts t = 0;
  return cal::parse_time(utc, t) ? cal::iso(cal::to_et(t).date) : "";
}

// Newest first in, newest first out: each later copy of a story goes into the story's first entry
void group_stories(std::vector<std::pair<std::string, OJ>> &entries, const HotListSettings &s) {
  if(s.story_hours <= 0) return;
  std::vector<size_t> kept;
  std::vector<bool> copy(entries.size(), false);
  for(size_t i = entries.size(); i-- > 0;) {   // oldest first
    OJ &e = entries[i].second;
    const double score = number(e, "score");
    Ts at = 0;
    cal::parse_time(s_of(e, "published"), at);
    OJ *first = nullptr;
    for(size_t k : kept) {
      OJ &o = entries[k].second;
      const double had = number(o, "score");
      if(s_of(o, "symbol") != s_of(e, "symbol") || (had > 0) != (score > 0) || std::abs(score) > std::abs(had)) continue;
      Ts t = 0;
      if(!cal::parse_time(s_of(o, "published"), t) || std::abs(static_cast<double>(at - t)) > s.story_hours * 3600) continue;
      const std::string rule = s_of(e, "rule");
      if(same_story(s_of(o, "title"), s_of(e, "title"), s.story_min_like) ||
         (!rule.empty() && rule == s_of(o, "rule") && et_day(s_of(o, "published")) == et_day(s_of(e, "published")))) {
        first = &o;
        break;
      }
    }
    if(!first) {
      kept.push_back(i);
      continue;
    }
    copy[i] = true;
    if(!first->contains("copy_keys")) (*first)["copy_keys"] = OJ::array();
    (*first)["copy_keys"].push_back(e["key"]);
    (*first)["copies"] = (*first)["copy_keys"].size();
    std::set<std::string> apis;
    for(const OJ *o : {static_cast<const OJ *>(first), static_cast<const OJ *>(&e)})
      for(auto &a : (*o)["apis"])
        if(a.is_string()) apis.insert(a.get<std::string>());
    (*first)["apis"] = std::vector<std::string>(apis.begin(), apis.end());
    if(e.contains("rating_after") && !first->contains("rating_after")) {   // the stock moved on the copy's news too
      (*first)["rating_after"] = e["rating_after"];
      (*first)["check"] = e["check"];
    }
  }
  std::vector<std::pair<std::string, OJ>> out;
  for(size_t i = 0; i < entries.size(); i++)
    if(!copy[i]) out.push_back(std::move(entries[i]));
  entries = std::move(out);
}

}  // namespace

bool same_story(const std::string &a, const std::string &b, double min_like) {
  const std::vector<std::string> wa = words(a), wb = words(b);
  for(const auto *w : {&wa, &wb})
    for(const std::string &x : *w)
      if(x == "correction" || x == "corrected" || x == "correcting") return false;
  std::set<std::pair<std::string, std::string>> pa, pb;
  for(size_t i = 0; i + 1 < wa.size(); i++) pa.insert({wa[i], wa[i + 1]});
  for(size_t i = 0; i + 1 < wb.size(); i++) pb.insert({wb[i], wb[i + 1]});
  if(pa.empty() || pb.empty()) return false;
  size_t common = 0;
  for(const auto &p : pa) common += pb.count(p);
  if(static_cast<double>(common) / static_cast<double>(pa.size() + pb.size() - common) >= min_like) return true;
  const size_t least = std::min(pa.size(), pb.size());
  return least >= 3 && static_cast<double>(common) / static_cast<double>(least) >= 0.8;
}

OJ load_movers(const std::string &root, Ts now, int max_age_sec) {
  std::string text;
  if(!read_text(root + "/news/hot/movers_1m.json", text)) return OJ::object();
  const OJ doc = OJ::parse(text, nullptr, false);
  if(!doc.is_object() || !doc.contains("movers") || !doc["movers"].is_object()) return OJ::object();
  const double at = number(doc, "updated");
  return at > 0 && static_cast<double>(now) >= at && static_cast<double>(now) - at <= max_age_sec ? doc["movers"] : OJ::object();
}

OJ build_hot_list(const std::string &items_dir, const OJ &facts, Ts now, const HotListSettings &s, const OJ &movers) {
  std::map<std::string, OJ> by_id;   // one item per id: its last line
  std::vector<std::string> order;
  long today = cal::days_from_civil(cal::to_et(now).date);
  // A273: back to 5 days, so the news of a long closed period (a holiday weekend) is still read at the next session
  for(long d = today - (s.closed_max_hours > 0 ? 5 : 1); d <= today; d++) {
    std::ifstream in_f(items_dir + "/" + cal::iso(cal::civil_from_days(d)) + ".jsonl");
    std::string line;
    while(std::getline(in_f, line)) {
      OJ j = OJ::parse(line, nullptr, false);
      if(!j.is_object() || s_of(j, "id").empty()) continue;
      std::string id = s_of(j, "id");
      if(!by_id.count(id)) order.push_back(id);
      by_id[id] = j;
    }
  }
  const OJ &fs = facts.is_object() && facts.contains("symbols") && facts["symbols"].is_object() ? facts["symbols"] : OJ::object();
  std::vector<std::pair<std::string, OJ>> entries;   // (published, entry)
  for(auto &id : order) {
    const OJ &it = by_id[id];
    std::string rating = s_of(it, "rating"), rule = s_of(it, "rating_rule");
    Ts pub = 0, seen = 0;
    if(!cal::parse_time(s_of(it, "time"), pub)) continue;
    if(!cal::parse_time(s_of(it, "fetched"), seen)) seen = pub;
    if(seen > now || pub > now) continue;                              // a replay: the store as it was at now
    // A273: closed-market news ages from the next session's 04:00 (fresh); seen in the same closed period it is
    // not "old when seen"
    Ts fresh = cal::news_fresh_from(pub);
    if(s.closed_max_hours <= 0 || fresh - pub > (Ts)s.closed_max_hours * 3600) fresh = pub;
    if(now - fresh > (Ts)s.keep_hours * 3600) continue;
    if(seen - pub > (Ts)s.max_age_min * 60 && !(fresh > pub && cal::news_fresh_from(seen) == fresh)) continue;   // old news when it was seen
    double conf = it.contains("rating_conf") && it["rating_conf"].is_number() ? it["rating_conf"].get<double>() : 0.0;
    // what the item is without the stock's move, and with it (moving_*)
    const bool hot = in(s.ratings, rating), little = rating == "up_little";
    const bool plain = hot ? conf >= s.min_conf : little && in(s.react_rules, rule) && seen - pub <= (Ts)s.react_window_min * 60;
    const bool moved = hot ? conf >= std::min(s.min_conf, s.moving_min_conf) : little && in(s.moving_react_rules, rule);
    const bool react = !hot;
    if(!plain && !(moved && !movers.empty())) continue;
    if(!it.contains("symbols") || !it["symbols"].is_array()) continue;
    size_t n = it["symbols"].size();
    if(n < 1 || n > (size_t)s.max_symbols) continue;
    for(auto &sj : it["symbols"]) {
      if(!sj.is_string() || sj.get<std::string>().empty()) continue;
      std::string sym = sj.get<std::string>();
      const OJ mv = moved && movers.contains(sym) && movers[sym].is_object() && number(movers[sym], "day") >= s.moving_min_day &&
                            number(movers[sym], "dollars") >= s.moving_min_dollars ? movers[sym] : OJ();
      if(!plain && mv.is_null()) continue;
      // A280: the item's rating for this symbol (symbol_ratings, the old OSA's rate_for): a roundup's strong rating that
      // its sentence gives another company is no hot row for this one (12/21: a fraud story's "dumped" ended FAM/TAM
      // plans of the companies it only listed)
      std::string srating = rating, srule = rule;
      OJ sconf = val(it, "rating_conf");
      if(it.contains("symbol_ratings") && it["symbol_ratings"].is_object() && it["symbol_ratings"].contains(sym) &&
         it["symbol_ratings"][sym].is_string()) {
        srating = it["symbol_ratings"][sym].get<std::string>();
        srule = rule + " (about another company)";
        sconf = std::min(0.3, conf);
        if(!react && !in(s.ratings, srating)) continue;
      }
      OJ f = fs.contains(sym) && fs[sym].is_object() ? fs[sym] : OJ::object();
      OJ price = val(f, "price"), avg = val(f, "avg_volume");
      if(price.is_number() && (price.get<double>() <= 0 || price.get<double>() < s.min_price)) continue;   // <= 0: bad data
      if(mv.is_null() && avg.is_number() && avg.get<double>() < s.min_avg_volume) continue;
      OJ e = OJ::object();
      e["key"] = id + ":" + sym;
      e["id"] = id;
      e["symbol"] = sym;
      e["rating"] = srating;
      e["rule"] = srule;
      e["conf"] = sconf;
      e["score"] = srating == "explode" ? 3 : srating == "up_lot" ? 2 : srating == "up_little" ? 1 : srating == "down_lot" ? -2 : srating == "dumped" ? -3 : 0;
      e["title"] = s_of(it, "title");
      e["url"] = s_of(it, "url");
      e["publisher"] = s_of(it, "publisher");
      e["apis"] = it.contains("apis") && it["apis"].is_array() ? it["apis"] : OJ::array();
      e["kind"] = s_of(it, "kind");
      e["tags"] = it.contains("tags") && it["tags"].is_array() ? it["tags"] : OJ::array();
      e["published"] = utc_iso(pub);
      if(fresh > pub) e["fresh_at"] = utc_iso(fresh);   // A273: what the readers age it from (sip_gather read_hot)
      e["seen"] = utc_iso(seen);
      e["rated"] = utc_iso(seen);
      e["liquidity"] = !mv.is_null() ? "moving" : price.is_null() && avg.is_null() ? "unknown" : "ok";
      e["price"] = price;
      e["avg_volume"] = avg;
      e["float_shares"] = val(f, "float_shares");
      e["market_cap"] = val(f, "market_cap");
      e["check"] = OJ();
      if(react) e["react"] = true;
      if(!mv.is_null()) {
        e["moving"] = mv;
        if(react && srating == "up_little") {
          e["rating_after"] = "up_lot";
          e["check"] = OJ{{"verdict", "upgrade"}, {"rating_after", "up_lot"}, {"reasons", OJ::array({"the stock is already moving"})}, {"moving", mv}};
        }
      }
      entries.push_back({utc_iso(pub), e});
    }
  }
  std::stable_sort(entries.begin(), entries.end(), [](const auto &a, const auto &b) { return a.first > b.first; });   // newest first
  group_stories(entries, s);
  OJ items = OJ::array();
  for(auto &e : entries) items.push_back(e.second);
  OJ doc = OJ::object();
  doc["updated"] = utc_iso(now);
  doc["source"] = "osa_prod news store";
  doc["items"] = items;
  return doc;
}

namespace {
// a watch the re-check looks at (recheck_watches)
bool is_watch(const OJ &e) {
  return e.is_object() && e.contains("react") && e["react"].is_boolean() && e["react"].get<bool>() && s_of(e, "rating") == "up_little" &&
         !e.contains("rating_after");
}
// t0 (seen, or fresh_at when later) and the window end (fresh_at, else published, + react_window_min); false: no times
bool watch_times(const OJ &e, const HotListSettings &s, Ts &t0, Ts &until) {
  Ts pub = 0, seen = 0, fresh = 0;
  if(!cal::parse_time(s_of(e, "published"), pub)) return false;
  if(!cal::parse_time(s_of(e, "seen"), seen)) seen = pub;
  if(!cal::parse_time(s_of(e, "fresh_at"), fresh)) fresh = pub;
  t0 = std::max(seen, fresh);
  until = fresh + static_cast<Ts>(s.react_window_min) * 60;
  return true;
}
double round_to(double x, double unit) { return std::round(x / unit) * unit; }
std::string pct1(double x) {
  char b[32];
  std::snprintf(b, sizeof b, "%.1f%%", x * 100);
  return b;
}
}  // namespace

std::vector<std::string> recheck_symbols(const OJ &doc, Ts now, const HotListSettings &s, Ts &from) {
  (void)now;
  std::vector<std::string> out;
  from = 0;
  if(!s.recheck || !doc.is_object() || !doc.contains("items") || !doc["items"].is_array()) return out;
  int n = 0;
  for(const OJ &e : doc["items"]) {
    if(!is_watch(e)) continue;
    if(n >= s.recheck_max) break;
    Ts t0 = 0, until = 0;
    if(!watch_times(e, s, t0, until)) continue;
    n++;
    if(!from || t0 - 1800 < from) from = t0 - 1800;
    if(!in(out, s_of(e, "symbol"))) out.push_back(s_of(e, "symbol"));
  }
  return out;
}

OJ recheck_watches(OJ &doc, const std::map<std::string, Bars> &bars, Ts now, const HotListSettings &s) {
  if(!s.recheck || !doc.is_object() || !doc.contains("items") || !doc["items"].is_array()) return OJ();
  OJ rec{{"at", utc_iso(now)}, {"checked", 0}, {"promoted", OJ::array()}, {"waiting", OJ::array()}, {"confirmed", OJ::array()},
         {"no_bars", OJ::array()}, {"over_cap", OJ::array()}};
  OJ kept = OJ::array();
  int n = 0;
  for(OJ &e : doc["items"]) {
    if(!is_watch(e)) {
      kept.push_back(std::move(e));
      continue;
    }
    const std::string key = s_of(e, "key");
    Ts t0 = 0, until = 0;
    if(n >= s.recheck_max || !watch_times(e, s, t0, until)) {   // past the cap (or no times): as before
      if(n >= s.recheck_max) rec["over_cap"].push_back(key);
      kept.push_back(std::move(e));
      continue;
    }
    n++;
    auto bi = bars.find(s_of(e, "symbol"));
    static const Bars none;
    const Bars &b = bi == bars.end() ? none : bi->second;
    // the base: the last close before t0, else the first open from t0; the volume pace of the 30 minutes before t0
    double base = 0, pre_v = 0;
    for(const Bar &x : b) {
      if(x.t >= t0) {
        if(base <= 0) base = x.o;
        break;
      }
      base = x.c;
      if(x.t >= t0 - 1800) pre_v += x.v;
    }
    const double per_min = pre_v / 30.0;
    double post_v = 0, dollars = 0, move = 0, ratio = 0, mins = 0, price = 0;
    bool read = false, hit = false;
    Ts hit_at = 0;
    if(base > 0)
      for(const Bar &x : b) {
        if(x.t < t0) continue;
        if(x.t >= until || x.t + 60 > now) break;   // the window's bars, closed at now
        read = true;
        post_v += x.v;
        dollars += x.v * (x.vw > 0 ? x.vw : x.c);
        mins = std::max(1.0, static_cast<double>(x.t - t0) / 60.0 + 1);
        move = x.c / base - 1;
        ratio = post_v / std::max(per_min * mins, 2000.0);   // the old OSA react_read: a floor of 2000 shares
        price = x.c;
        if(move >= s.recheck_min_move && dollars >= s.recheck_min_dollars && (s.recheck_volume_ratio <= 0 || ratio >= s.recheck_volume_ratio)) {
          hit = true;
          hit_at = x.t + 60;
          break;
        }
      }
    rec["checked"] = n;
    OJ r{{"move", round_to(move, 1e-4)}, {"dollars", round_to(dollars, 1)}, {"volume_ratio", round_to(ratio, 1e-2)}, {"minutes", round_to(mins, 1)}};
    if(hit) {
      OJ rc{{"verdict", "upgrade"}, {"at", utc_iso(hit_at)}, {"move", r["move"]}, {"dollars", r["dollars"]}, {"volume_ratio", r["volume_ratio"]},
            {"minutes", r["minutes"]}, {"base", base}, {"price", price}};
      char why[160];
      std::snprintf(why, sizeof why, "reaction: up %s on %.1fx volume in the %.0f min after the news", pct1(move).c_str(), ratio, mins);
      e["rating_after"] = "up_lot";
      e["check"] = OJ{{"verdict", "upgrade"}, {"rating_after", "up_lot"}, {"reasons", OJ::array({why})}};
      e["recheck"] = rc;
      rec["promoted"].push_back(key);
      kept.push_back(std::move(e));
    } else if(now < until) {
      rec["waiting"].push_back(key);
      kept.push_back(std::move(e));
    } else if(read) {   // the old OSA: the window over with no reaction = confirmed as it was (up_little, kept)
      e["recheck"] = OJ{{"verdict", "confirmed"}, {"at", utc_iso(until)}, {"move", r["move"]}, {"dollars", r["dollars"]},
                        {"volume_ratio", r["volume_ratio"]}, {"minutes", r["minutes"]}, {"base", base}, {"price", price}};
      r["key"] = key;
      rec["confirmed"].push_back(r);
      kept.push_back(std::move(e));
    } else {   // no bar of the window: nothing to judge it by, as before
      rec["no_bars"].push_back(key);
      kept.push_back(std::move(e));
    }
  }
  doc["items"] = kept;
  doc["recheck"] = rec;
  return rec;
}

bool in_fast_window(Ts now, const WakePickSettings &w) {
  cal::EtTime e = cal::to_et(now);
  if(!cal::is_trading_day(e.date)) return false;
  int from = cal::parse_hhmm(w.fast_from), to = cal::parse_hhmm(w.fast_to);
  int close = cal::close_minute(e.date);
  if(close < 16 * 60) to -= 16 * 60 - close;   // the old OSA: fast_to shifted back by the early close
  return from <= e.minute && e.minute < to;
}

namespace {
// the first n code points
std::string head_cp(const std::string &t, size_t n) {
  size_t i = 0, k = 0;
  while(i < t.size() && k < n) {
    unsigned char c = static_cast<unsigned char>(t[i]);
    i += c < 0x80 ? 1 : (c >> 5) == 6 ? 2 : (c >> 4) == 14 ? 3 : 4;
    k++;
  }
  return t.substr(0, std::min(i, t.size()));
}
}  // namespace

std::vector<std::string> news_feed_symbols(const OJ &hot_list, Ts now, int max_age_min, size_t max_symbols) {
  std::vector<std::string> out;
  if(!hot_list.is_object() || !hot_list.contains("items") || !hot_list["items"].is_array()) return out;
  static const std::vector<std::string> strong = {"explode", "up_lot", "down_lot", "dumped"};
  for(const OJ &e : hot_list["items"]) {   // newest first
    if(out.size() >= max_symbols) break;
    if(!e.is_object()) continue;
    std::string sym = s_of(e, "symbol"), rating = s_of(e, "rating_after").empty() ? s_of(e, "rating") : s_of(e, "rating_after");
    Ts at = 0;
    if(sym.empty() || !in(strong, rating) || !cal::parse_time(s_of(e, e.contains("fresh_at") ? "fresh_at" : "published"), at)) continue;
    if(now - at > static_cast<Ts>(max_age_min) * 60 || in(out, sym)) continue;
    out.push_back(sym);
  }
  return out;
}

bool write_news_symbols(const std::string &prod_data, const std::vector<std::string> &symbols) {
  std::string path = prod_data + "/var/news/news_symbols.json", have;
  std::string text = J{{"schema", "news_symbols/1"}, {"symbols", symbols}}.dump(1) + "\n";
  if(read_text(path, have) && have == text) return true;
  return atomic_write(path, text);
}

std::vector<std::string> wake_picks(const std::string &root, const OJ &hot_list, Ts now, const WakePickSettings &w,
                                    const std::string &id_suffix) {
  std::vector<std::string> out;
  if(!w.wake_pick || !in_fast_window(now, w)) return out;
  if(!hot_list.is_object() || !hot_list.contains("items") || !hot_list["items"].is_array()) return out;
  cal::EtTime et = cal::to_et(now);
  std::string day = cal::iso(et.date), state_path = root + "/news/hot/wake_dedupe.json";
  J st;
  if(!read_json(state_path, st) || !st.is_object() || !st.contains("woken") || !st["woken"].is_object() || st.value("day", "") != day)
    st = J{{"day", day}, {"woken", J::object()}};
  Ts open = cal::from_et(et.date, cal::parse_hhmm(w.fast_from));
  lists::picks::Naive pnow = lists::picks::naive_of(now);
  std::vector<OJ> reqs;
  std::string log_lines;   // news/hot/wake_picks.jsonl: each pick with its news time and its price check
  bool changed = false;
  const OJ &items = hot_list["items"];
  for(size_t k = items.size(); k-- > 0;) {   // the list is newest first: the oldest item wakes first
    const OJ &e = items[k];
    if(!e.is_object()) continue;
    std::string rating = s_of(e, "rating_after").empty() ? s_of(e, "rating") : s_of(e, "rating_after"), sym = s_of(e, "symbol"), rule = s_of(e, "rule");
    if(sym.empty() || (rating != "explode" && rating != "up_lot")) continue;
    const OJ &apis = e.contains("apis") ? e["apis"] : OJ();
    if(apis.is_array() && !apis.empty()) {
      bool only = !w.enrich_apis.empty();
      for(auto &a : apis)
        if(!a.is_string() || !in(w.enrich_apis, a.get<std::string>())) only = false;
      if(only) continue;
    }
    Ts pub = 0;
    if(!cal::parse_time(s_of(e, "published"), pub)) continue;
    Ts age_from = pub;
    if(age_from < open && now >= open && open - age_from < 20 * 3600) age_from = open;
    Ts fresh = cal::news_fresh_from(pub);   // A273: a weekend's or a holiday's news too
    if(w.closed_max_hours > 0 && fresh > pub && fresh - pub <= (Ts)w.closed_max_hours * 3600) age_from = std::max(age_from, fresh);
    if(w.wake_max_age_min > 0 && now - age_from > (Ts)w.wake_max_age_min * 60) continue;
    int score = rating == "explode" ? 3 : 2;
    std::string key = sym + "|" + rule;
    J &had = st["woken"][key];
    if(had.is_number() && score <= had.get<double>()) continue;
    had = score;
    changed = true;
    try {
      reqs.push_back(lists::picks::hot_pick(sym, "news hot " + rating + ": " + head_cp(s_of(e, "title"), 100), "news_hot", pnow, id_suffix));
      out.push_back(sym);
      // the pick's request line stays the old OSA's byte for byte; what it does not carry is logged beside it: the
      // news item's own time (a run that writes a backlog stamps every pick with the same second) and whether the
      // price and liquidity limits could check it. "unchecked": the facts had no price or volume for the symbol, so
      // the hot list's min_price / min_avg_volume did not apply (it is still picked: virtual trades and is logged)
      OJ l = OJ::object();
      l["created"] = utc_iso(now);
      l["symbol"] = sym;
      l["id"] = reqs.back().contains("id") ? reqs.back()["id"] : OJ();
      l["rating"] = rating;
      l["event_time"] = s_of(e, "published");
      if(e.contains("fresh_at")) l["fresh_at"] = e["fresh_at"];
      l["seen"] = s_of(e, "seen");
      l["check"] = s_of(e, "liquidity") == "ok" || s_of(e, "liquidity") == "moving" ? s_of(e, "liquidity") : "unchecked";
      l["price"] = val(e, "price");
      l["avg_volume"] = val(e, "avg_volume");
      l["title"] = head_cp(s_of(e, "title"), 100);
      log_lines += l.dump() + "\n";
    } catch(const std::exception &) {
      // not a ticker the picks take (osa_sip_picks exit 2 in the old OSA): no pick, the wake is still marked
    }
  }
  if(changed) atomic_write(state_path, lists::py_dumps(st, -1));
  if(!reqs.empty()) lists::picks::append(root + "/picks", reqs, pnow);
  if(!log_lines.empty()) {
    std::filesystem::create_directories(root + "/news/hot");
    std::ofstream(root + "/news/hot/wake_picks.jsonl", std::ios::app) << log_lines;
  }
  return out;
}

bool load_wake_settings(const std::string &prod_root, const std::string &repo_dir, WakePickSettings &w, std::string &why, HotListSettings *list) {
  HotListSettings unused;
  HotListSettings &hl = list ? *list : unused;
  std::string path = prod_root + "/etc/news_hot.json";
  std::error_code ec;
  if(!std::filesystem::exists(path, ec)) path = repo_dir.empty() ? std::string() : repo_dir + "/etc/news_hot.json";
  if(path.empty() || !std::filesystem::exists(path, ec)) return true;
  J j;
  if(!read_json(path, j, &why) || !j.is_object()) {
    why = path + ": not a JSON object " + why;
    return false;
  }
  for(auto it = j.begin(); it != j.end(); ++it) {
    const std::string &k = it.key();
    const J &v = it.value();
    if(k == "_comment") continue;
    if(k == "wake_pick" && v.is_boolean()) w.wake_pick = v.get<bool>();
    else if(k == "wake_max_age_min" && v.is_number_integer() && v.get<long long>() >= 0 && v.get<long long>() <= 1440)
      w.wake_max_age_min = static_cast<int>(v.get<long long>());
    else if((k == "fast_from" || k == "fast_to") && v.is_string() && cal::parse_hhmm(v.get<std::string>()) >= 0)
      (k == "fast_from" ? w.fast_from : w.fast_to) = v.get<std::string>();
    else if(k == "closed_max_hours" && v.is_number_integer() && v.get<long long>() >= 0 && v.get<long long>() <= 336)
      w.closed_max_hours = static_cast<int>(v.get<long long>());   // A273
    else if(k == "recheck" && v.is_boolean()) hl.recheck = v.get<bool>();   // the re-check of the reaction watches
    else if(k == "recheck_min_move" && v.is_number() && v.get<double>() >= 0 && v.get<double>() <= 1) hl.recheck_min_move = v.get<double>();
    else if(k == "recheck_volume_ratio" && v.is_number() && v.get<double>() >= 0 && v.get<double>() <= 100)
      hl.recheck_volume_ratio = v.get<double>();
    else if(k == "recheck_min_dollars" && v.is_number() && v.get<double>() >= 0) hl.recheck_min_dollars = v.get<double>();
    else if(k == "recheck_max" && v.is_number_integer() && v.get<long long>() >= 0 && v.get<long long>() <= 500)
      hl.recheck_max = static_cast<int>(v.get<long long>());
    else if(k == "wake_enrich_apis" && v.is_array()) {
      w.enrich_apis.clear();
      for(auto &a : v) {
        if(!a.is_string()) {
          why = path + ": wake_enrich_apis: provider names";
          return false;
        }
        w.enrich_apis.push_back(a.get<std::string>());
      }
    } else {
      why = path + ": " + k + ": unknown key or wrong kind";
      return false;
    }
  }
  return true;
}

int hot_list_main(const std::string &prod_root, const std::string &jobs, bool live, const std::string &items, const std::string &facts,
                  const std::string &out, Ts now, const WakePickSettings &w, const HotListSettings &hs_in, const std::string &bars_dir) {
  std::string root = read_output_root(prod_root).root;
  std::string items_dir = items, facts_file = facts, out_file = out;
  if(live) {
    std::string why;
    if(!osa_owns_feeds(prod_root, why)) {   // one producer per file: the old OSA's hot worker writes it until the takeover
      std::cerr << "news hot list refused: " << why << "\n";
      return 2;
    }
    J j;
    bool on = false;
    if(read_json(jobs, j) && j.contains("jobs"))
      for(auto &x : j["jobs"])
        if(x.value("name", "") == "news_hot_list") on = x.value("enabled", false);
    if(!on) {
      std::cerr << "news hot list is disabled: the job news_hot_list is not enabled in " << jobs << "\n";
      return 2;
    }
    if(items_dir.empty()) items_dir = prod_root + "/news/items";
    if(facts_file.empty()) facts_file = root + "/news/facts/facts.json";
  } else if(items_dir.empty()) {
    std::cerr << "usage: osa_services news hot list --live | --items DIR [--facts FILE] [--bars DIR] [--at EPOCH] [--out FILE]\n";
    return 64;
  }
  if(out_file.empty()) out_file = root + "/news/hot/hot_list.json";
  OJ f = OJ::object();
  std::string text;
  if(!facts_file.empty() && read_text(facts_file, text)) {
    OJ p = OJ::parse(text, nullptr, false);
    if(p.is_object()) f = p;
  }
  HotListSettings hs = hs_in;
  hs.closed_max_hours = w.closed_max_hours;   // A273 (etc/news_hot.json closed_max_hours)
  const OJ movers = load_movers(root, now, hs.movers_max_age_sec);   // A474
  OJ doc = build_hot_list(items_dir, f, now, hs, movers);
  // the candidates the nightly facts cache does not price (most news names: it holds the recent gainers and the
  // watch list), so min_price / min_avg_volume never applied to them: their price and volume from the Finviz Elite
  // table the market reader keeps (minutes old; no request), then the list is built again. facts.json is not written
  size_t from_table = 0;
  std::string table_why;
  {
    std::vector<std::string> need;
    for(auto &e : doc["items"])
      if(e.is_object() && (val(e, "price").is_null() || val(e, "avg_volume").is_null())) need.push_back(s_of(e, "symbol"));
    if(!need.empty()) {
      const char *osa_in = std::getenv("OSA_DATA");
      OJ tf = table_facts(root, osa_in ? osa_in : "", need, now, 72, &table_why);
      if(!tf.empty()) {
        if(!f.contains("symbols") || !f["symbols"].is_object()) f["symbols"] = OJ::object();
        for(auto it = tf.begin(); it != tf.end(); ++it) {
          OJ &rec = f["symbols"][it.key()];
          if(!rec.is_object()) rec = OJ::object();
          for(auto k = it.value().begin(); k != it.value().end(); ++k)
            if(!rec.contains(k.key()) || rec[k.key()].is_null()) rec[k.key()] = k.value();
        }
        from_table = tf.size();
        doc = build_hot_list(items_dir, f, now, hs, movers);
      }
    }
  }
  // the re-check of the reaction watches (off as shipped): the closed 1 minute bars the market feed keeps, no request
  OJ rechecked;
  if(hs.recheck) {
    std::string bdir = bars_dir;
    if(live && bdir.empty()) {
      bdir = root + "/var/osa_sip/cache/bars1m";
      std::error_code bec;
      const char *osa_in = std::getenv("OSA_DATA");
      if(!std::filesystem::is_directory(bdir, bec) && osa_in && *osa_in) bdir = std::string(osa_in) + "/var/osa_sip/cache/bars1m";
    }
    Ts from = 0;
    std::vector<std::string> syms = recheck_symbols(doc, now, hs, from);
    FileMarket m(bdir, "", "");
    rechecked = recheck_watches(doc, syms.empty() ? std::map<std::string, Bars>() : m.bars(syms, from, now), now, hs);
  }
  std::string why;
  if(!atomic_write(out_file, doc.dump(1) + "\n", &why)) {
    std::cerr << "news hot list: cannot write " << out_file << ": " << why << "\n";
    return 1;
  }
  size_t up = 0, down = 0;
  for(auto &e : doc["items"]) (e["score"].get<int>() > 0 ? up : down)++;
  OJ ans{{"kind", "list"}, {"file", out_file}, {"entries", doc["items"].size()}, {"up", up}, {"down", down}};
  if(from_table) ans["facts_from_table"] = from_table;
  if(rechecked.is_object())
    ans["recheck"] = OJ{{"checked", rechecked["checked"]}, {"promoted", rechecked["promoted"].size()}, {"waiting", rechecked["waiting"].size()},
                        {"confirmed", rechecked["confirmed"].size()}, {"no_bars", rechecked["no_bars"].size()}, {"over_cap", rechecked["over_cap"].size()}};
  if(!table_why.empty()) ans["facts_table"] = table_why;   // no price check for the unpriced candidates: why
  // the news hot picks (A197), live only and into the output root (where the SIP run reads picks/active.json)
  if(live) {
    if(!write_news_symbols(prod_root, news_feed_symbols(doc, now))) std::cerr << "news hot list: WARN the feed's news symbols were not written\n";   // A479
    try {
      std::vector<std::string> picked = wake_picks(root, doc, now, w);
      if(!picked.empty()) ans["picks"] = picked;
    } catch(const std::exception &e) {
      ans["picks_error"] = e.what();
      std::cerr << "news hot list: WARN the hot picks were not written: " << e.what() << "\n";
    }
  }
  std::cout << ans.dump() << "\n";
  return 0;
}

}  // namespace osa::news::hot
