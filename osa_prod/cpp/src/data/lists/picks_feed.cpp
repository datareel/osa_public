// SPDX-License-Identifier: GPL-3.0-or-later
// picks_feed.cpp: the Finviz hot picks feed (picks_feed.h, A196)
#include "picks_feed.h"

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <filesystem>
#include <map>
#include <set>

#include "lists_common.h"

namespace osa::lists::picks {

namespace {
std::string s_of(const OJ &p, const char *k) {
  auto it = p.find(k);
  return it != p.end() && it->is_string() ? it->get<std::string>() : "";
}
}  // namespace

std::vector<Gainer> rank_gainers(std::vector<Gainer> rows) {
  std::vector<Gainer> out;
  std::set<std::string> seen;
  for(auto &r : rows) {
    r.ticker = ascii_upper(py_strip(r.ticker));
    if(r.ticker.empty() || !seen.insert(r.ticker).second) continue;   // drop_duplicates('Ticker'): the first
    if(std::isnan(r.change) || !(r.change > 0)) continue;
    out.push_back(r);
  }
  std::stable_sort(out.begin(), out.end(), [](const Gainer &a, const Gainer &b) {
    if(a.change != b.change) return a.change > b.change;
    return a.ticker < b.ticker;
  });
  for(size_t i = 0; i < out.size(); i++) out[i].rank = (long long)i + 1;
  return out;
}

std::string feed_screen(const std::string &phase) {
  if(phase == "pre") return "premarket_gainers";
  if(phase == "post") return "afterhours_gainers";
  return "gainers";
}

std::string feed_why_not(const Gainer &g, const FeedRules &rules) {
  if(std::isnan(g.change)) return "no change";
  if(g.change < rules.min_change) {
    char b[96];
    std::snprintf(b, sizeof b, "change %+.1f%% under %.0f%%", g.change * 100.0, rules.min_change * 100.0);
    return b;
  }
  return rules.why_not ? rules.why_not(g) : std::string();
}

OJ feed(const std::string &folder, const std::vector<Gainer> &gainers, const std::string &phase, const FeedRules &rules, Naive now,
        const std::string &id_suffix) {
  std::string screen = feed_screen(phase), source = "finviz:" + screen;
  Fold st = fold_state(read_requests(folder, nullptr), now);
  std::set<std::string> mine, other;
  std::map<std::string, std::string> other_source;
  for(auto &p : st.picks) {
    std::string t = s_of(p, "ticker"), src = s_of(p, "source");
    if(src == source) mine.insert(t);
    else {
      other.insert(t);
      if(!other_source.count(t)) other_source[t] = src;
    }
  }
  std::string words = screen;
  for(auto &c : words)
    if(c == '_') c = ' ';
  OJ written = OJ::array(), removed = OJ::array(), kept = OJ::array(), skipped = OJ::object();
  std::vector<std::string> want;
  std::vector<OJ> reqs;
  for(auto &r : gainers) {
    if((long long)want.size() >= rules.max) break;
    const std::string &t = r.ticker;
    std::string why = feed_why_not(r, rules);
    if(why.empty() && other.count(t)) why = "already a hot pick (" + other_source[t] + ")";
    if(why.empty() && st.blocked.is_object() && st.blocked.contains(t)) why = "removed by hand";
    if(!why.empty()) {
      skipped[t] = why;
      continue;
    }
    want.push_back(t);
    if(mine.count(t)) {
      kept.push_back(t);
      continue;
    }
    char chg[32];
    std::snprintf(chg, sizeof chg, "%+.1f%%", r.change * 100.0);
    RequestArgs a;
    a.ticker = t;
    a.action = "add";
    a.side = "long";
    a.reason = "Finviz " + words + " #" + std::to_string(r.rank) + ": " + chg + ", volume " + commas0(r.volume) + ", $" + fmt("%.2f", r.price);
    a.source = source;
    a.expires = phase;
    a.sessions = phase;
    a.id_suffix = id_suffix;
    try {
      reqs.push_back(make_request(a, now));
    } catch(const PickError &e) {
      want.pop_back();
      skipped[t] = e.what();
    }
  }
  std::set<std::string> wanted(want.begin(), want.end());
  for(auto &t : mine)   // sorted, as sorted(mine - set(want))
    if(!wanted.count(t)) {
      RequestArgs a;
      a.ticker = t;
      a.action = "remove";
      a.side = "long";
      a.reason = "left the Finviz top " + std::to_string(rules.max);
      a.source = source;
      a.expires = phase;
      a.id_suffix = id_suffix;
      reqs.push_back(make_request(a, now));
      removed.push_back(t);
    }
  if(!reqs.empty()) append(folder, reqs, now);
  for(auto &q : reqs)
    if(s_of(q, "action") == "add") written.push_back(s_of(q, "ticker"));
  OJ out = OJ::object();
  out["written"] = written;
  out["removed"] = removed;
  out["kept"] = kept;
  out["skipped"] = skipped;
  return out;
}

std::pair<bool, std::string> feed_switch(const std::string &run_dir) {
  std::error_code ec;
  if(std::filesystem::exists(run_dir + "/finviz_picks.off", ec)) return {false, "finviz_picks.off"};
  if(std::filesystem::exists(run_dir + "/finviz_picks.on", ec)) return {true, "finviz_picks.on"};
  return {false, "default"};
}

}  // namespace osa::lists::picks
