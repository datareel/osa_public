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
// learn_job.h: one trading day of the news runner-learning job in C++ (11/19/2026; the port of osa_public
// python/osa_news/osa_news/learn/{sources,job,phrases (item phrases)}.py, the reference): reads the day's news,
// the hot list events, the SIP list archives, the trading ledgers and the bars, and appends the day's records to
// <out>/runners/<day>.jsonl and its phrase items to <out>/phrases/items/<day>.jsonl (json.dumps(sort_keys=True)
// lines, a record only when its 'key' is not in the file yet). The simulated hot list is osa_prod's C++ hot list
// (cpp/osa_news_hot/hot.h HotList::qualify), the ratings and company names the news stack's (news_items.h).
// Read-only on production data: it writes only under its output folder. Header only.
// ----------------------------------------------------------- //
#ifndef OSA_NEWS_LEARN_JOB_H
#define OSA_NEWS_LEARN_JOB_H

#include <dirent.h>

#include <fstream>
#include <functional>
#include <map>
#include <memory>
#include <set>
#include <string>
#include <unordered_map>
#include <vector>

#include "csv_frame.h"
#include "hot.h"
#include "learn_base.h"
#include "news_items.h"

namespace osl {

using osan::Regex;

// ---- sources (learn/sources.py) ----
inline std::vector<std::string> list_dir(const std::string &dir) {
  std::vector<std::string> out;
  DIR *d = opendir(dir.c_str());
  if(!d) return out;
  while(dirent *e = readdir(d)) { std::string n = e->d_name; if(n != "." && n != "..") out.push_back(n); }
  closedir(d);
  return out;
}
inline bool is_dir(const std::string &p) { struct stat st; return ::stat(p.c_str(), &st) == 0 && S_ISDIR(st.st_mode); }
inline bool is_day_name(const std::string &n, size_t len = 10) {
  if(n.size() < len || n.size() < 10) return false;
  for(size_t i = 0; i < 10; i++) { bool dash = i == 4 || i == 7; if(dash ? n[i] != '-' : (n[i] < '0' || n[i] > '9')) return false; }
  return true;
}
inline std::string archive_root(const std::string &data) { return nh::news_tree(nh::news_root(data), "archive"); }

inline std::vector<std::string> news_days(const std::string &data) {
  std::set<std::string> days;
  std::string root = nh::store_root(data);
  for(auto &n : list_dir(root)) if(n.size() == 10 && is_day_name(n) && is_dir(root + "/" + n)) days.insert(n);
  for(auto &n : list_dir(archive_root(data))) if(is_day_name(n)) days.insert(n.substr(0, 10));
  return std::vector<std::string>(days.begin(), days.end());
}

struct Item {
  J doc;                      // the item as stored
  Tus ts = 0;                 // published (aware UTC)
  nh::OptT fetched_ts;
  std::string session;        // '_session' (set for the day's session items)
  double tss() const { return (double)ts / 1e6; }          // ts.timestamp()
  long long ti() const { return (long long)(tss()); }       // int(ts.timestamp())
};

inline void day_lines(const std::string &data, const std::string &day, const std::function<void(const std::string &)> &fn) {
  std::string path = nh::store_root(data) + "/" + day + "/news.jsonl";
  std::ifstream in(path);
  if(in) { std::string line; while(std::getline(in, line)) fn(line); return; }
  std::vector<std::string> gz;
  for(auto &n : list_dir(archive_root(data)))
    if(n.compare(0, day.size(), day) == 0 && n.size() > 3 && n.compare(n.size() - 3, 3, ".gz") == 0) gz.push_back(n);
  for(auto &n : gz) {
    bool ok;
    std::string text = gunzip_file(archive_root(data) + "/" + n, ok);
    size_t a = 0;
    while(a < text.size()) {
      size_t b = text.find('\n', a);
      if(b == std::string::npos) b = text.size();
      fn(text.substr(a, b - a));
      a = b + 1;
    }
  }
}

inline std::vector<Item> load_news(const std::string &data, const std::string &first, const std::string &last) {
  std::vector<Item> out;
  std::set<std::string> seen;
  for(auto &day : news_days(data)) {
    if(!(first <= day && day <= last)) continue;
    day_lines(data, day, [&](const std::string &line) {
      J item;
      try { item = nh::loads(line); } catch(...) { return; }
      if(!item.is_object()) return;
      std::string id = nh::dumps(get(item, "id"));
      if(seen.count(id)) return;
      nh::OptT ts = nh::parse_iso(get(item, "time"));
      if(!ts) return;
      seen.insert(id);
      Item it;
      it.doc = std::move(item);
      it.ts = *ts;
      it.fetched_ts = nh::parse_iso(get(it.doc, "fetched"));
      out.push_back(std::move(it));
    });
  }
  std::stable_sort(out.begin(), out.end(), [](const Item &a, const Item &b) { return a.ts < b.ts; });
  return out;
}

inline std::vector<J> hot_events(const std::string &data) {
  std::vector<J> out;
  std::ifstream in(nh::hot_dir(data) + "/events.jsonl");
  std::string line;
  while(std::getline(in, line)) { try { out.push_back(nh::loads(line)); } catch(...) {} }
  return out;
}

// a naive ISO time is US Eastern (sources.py ledgers: datetime.fromisoformat, tz ET when naive)
inline std::optional<long long> local_epoch(const std::string &s) {
  bool zoned = false;
  if(s.size() > 19) {
    std::string tail = s.substr(19);
    zoned = tail.find('Z') != std::string::npos || tail.find('+') != std::string::npos || tail.find('-') != std::string::npos;
  }
  if(zoned) { nh::OptT t = nh::parse_iso(s); if(!t) return std::nullopt; return (long long)((double)*t / 1e6); }
  nh::OptT t = nh::parse_iso(s);                       // read as UTC wall time, then taken as ET
  if(!t) return std::nullopt;
  nh::Et u{};
  { long long sec = *t / 1000000; time_t tt = (time_t)sec; std::tm g{}; gmtime_r(&tt, &g);
    u.y = g.tm_year + 1900; u.m = g.tm_mon + 1; u.d = g.tm_mday; u.H = g.tm_hour; u.M = g.tm_min; u.S = g.tm_sec; u.us = int(*t % 1000000); }
  Tus e = nh::et_to_utc(nh::days_from_civil(u.y, unsigned(u.m), unsigned(u.d)), u.H, u.M, u.S, u.us);
  return (long long)((double)e / 1e6);
}

struct Listing { long long t; std::string kind; long long rank; };

class SipLists {
 public:
  explicit SipLists(const std::string &data) {
    static const Regex STAMP(R"(^(sip_daytrade_top10(?:_pre|_regular|_post)?|sip_candidates|sip_universe|sip_top10)_(\d{8})_(\d{6})\.csv$)");
    std::string arch = data + "/screeners/sip/reports/archive";
    for(auto &root : {arch + "/history", arch}) {
      if(!is_dir(root)) continue;
      for(auto &name : list_dir(root)) {
        auto m = STAMP.match_groups(name);
        if(!m) continue;
        std::string kind = (*m)[1];
        auto rep = [&](const std::string &a) { size_t p = kind.find(a); if(p != std::string::npos) kind.erase(p, a.size()); };
        rep("sip_daytrade_");
        rep("sip_");
        std::string d = (*m)[2], hms = (*m)[3];
        std::string day = d.substr(0, 4) + "-" + d.substr(4, 2) + "-" + d.substr(6, 2);
        Tus t = nh::et_to_utc(dnum(day), std::stoi(hms.substr(0, 2)), std::stoi(hms.substr(2, 2)), std::stoi(hms.substr(4, 2)));
        index_[day].insert({t / 1000000, kind, root + "/" + name});
      }
    }
  }
  struct Entry { long long t; std::string kind; std::map<std::string, long long> ranks; };
  const std::vector<Entry> &day(const std::string &day) {
    auto c = cache_.find(day);
    if(c != cache_.end()) return c->second;
    std::vector<Entry> out;
    auto it = index_.find(day);
    if(it != index_.end())
      for(auto &x : it->second) {
        std::ifstream in(std::get<2>(x), std::ios::binary);
        if(!in) continue;
        std::string text((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
        auto rows = otr::csv::rows(text);
        if(rows.empty()) { out.push_back({std::get<0>(x), std::get<1>(x), {}}); continue; }
        const auto &hdr = rows[0];
        int ti = -1, ri = -1;
        for(size_t i = 0; i < hdr.size(); i++) { if(hdr[i] == "Ticker") ti = (int)i; if(hdr[i] == "DT_Rank") ri = (int)i; }
        std::map<std::string, long long> ranks;
        bool bad = false;
        for(size_t i = 1; i < rows.size() && !bad; i++) {
          auto &r = rows[i];
          std::string s = ti >= 0 && ti < (int)r.size() ? nh::py_upper(otr::strip(r[ti])) : "";
          if(s.empty() || ranks.count(s)) continue;
          std::string rk = ri >= 0 && ri < (int)r.size() ? r[ri] : "";
          if(!otr::strip(rk).empty()) {
            char *e = nullptr;
            double v = std::strtod(otr::strip(rk).c_str(), &e);
            if(!e || *e) { bad = true; break; }          // ValueError: the file is skipped
            ranks[s] = (long long)v;
          } else ranks[s] = (long long)i;
        }
        if(bad) continue;
        out.push_back({std::get<0>(x), std::get<1>(x), ranks});
      }
    return cache_[day] = out;
  }
  std::set<std::string> tickers(const std::string &d) {
    std::set<std::string> out;
    for(auto &e : day(d)) for(auto &kv : e.ranks) out.insert(kv.first);
    return out;
  }
  std::optional<Listing> first_listing(const std::string &d, const std::string &sym, const std::vector<std::string> &kinds,
                                       std::optional<long long> before = std::nullopt) {
    for(auto &e : day(d)) {
      if(before && e.t > *before) break;
      if(std::find(kinds.begin(), kinds.end(), e.kind) != kinds.end()) {
        auto r = e.ranks.find(sym);
        if(r != e.ranks.end()) return Listing{e.t, e.kind, r->second};
      }
    }
    return std::nullopt;
  }

 private:
  std::map<std::string, std::set<std::tuple<long long, std::string, std::string>>> index_;
  std::map<std::string, std::vector<Entry>> cache_;
};
inline const std::vector<std::string> &top_kinds() { static std::vector<std::string> k = {"top10", "top10_pre", "top10_regular", "top10_post"}; return k; }

// {ticker: [event]} of the day's trading ledgers, each event with 'ledger' and 'epoch'
inline std::map<std::string, std::vector<J>> ledgers(const std::string &data, const std::string &day) {
  std::map<std::string, std::vector<J>> out;
  std::vector<std::pair<std::string, std::string>> files;     // (path, ledger name)
  std::string tr = data + "/trading";
  for(auto &api : list_dir(tr))
    for(auto &mode : list_dir(tr + "/" + api)) {
      std::string p = tr + "/" + api + "/" + mode + "/" + day + ".jsonl";
      if(nh::exists(p)) files.push_back({p, "main/" + api + "/" + mode});
    }
  std::string cores = data + "/cores";
  for(auto &core : list_dir(cores)) {
    std::string t = cores + "/" + core + "/trading";
    for(auto &api : list_dir(t))
      for(auto &mode : list_dir(t + "/" + api)) {
        std::string p = t + "/" + api + "/" + mode + "/" + day + ".jsonl";
        if(nh::exists(p)) files.push_back({p, core + "/" + api + "/" + mode});
      }
  }
  static const std::set<std::string> EV = {"placed", "status", "refused", "virtual_miss", "flattened"};
  for(auto &f : files) {
    std::ifstream in(f.first);
    std::string line;
    while(std::getline(in, line)) {
      J e;
      try { e = nh::loads(line); } catch(...) { continue; }
      if(!e.is_object()) continue;
      const J &ev = get(e, "event");
      if(!ev.is_string() || !EV.count(ev.get<std::string>())) continue;
      if(ev == "status" && get(e, "status") != J("FILLED")) continue;
      J tk = get(e, "ticker");
      if(!pytrue(tk)) tk = get(get(e, "intent"), "ticker");
      if(!pytrue(tk) || !tk.is_string()) continue;
      if(!e.contains("time") || !e["time"].is_string()) continue;
      auto ep = local_epoch(e["time"].get<std::string>());
      if(!ep) continue;
      e["epoch"] = *ep;
      e["ledger"] = f.second;
      out[nh::py_upper(tk.get<std::string>())].push_back(e);
    }
  }
  return out;
}

// ---- the item phrases (learn/phrases.py: normalize, ngrams, item_phrases) ----
inline const std::set<std::string> &stop_words() {
  static std::set<std::string> s = [] {
    std::set<std::string> o;
    std::string w = "a an the and or of to in on for with by at from as is are was were be been it its this that these those "
                    "than then into over after before about up down out new says said will has have had not no but if so "
                    "inc corp co ltd plc llc company s vs per amid via more less what why how who when where which nasdaq nyse";
    std::string cur;
    for(char c : w + " ") { if(c == ' ') { if(!cur.empty()) o.insert(cur); cur.clear(); } else cur += c; }
    return o;
  }();
  return s;
}

inline const std::vector<std::pair<std::string, std::unique_ptr<Regex>>> &key_phrases() {
  static std::vector<std::pair<std::string, std::unique_ptr<Regex>>> v = [] {
    std::vector<std::pair<std::string, std::string>> k = {
        {"fda approval", R"(fda (?:grants? )?approv|approved by the fda|receives? fda approval)"},
        {"definitive agreement", R"(definitive (?:merger )?agreement)"},
        {"all-cash", R"(all-cash|all cash|per share in cash)"},
        {"to be acquired", R"(to be acquired|agrees? to be (?:acquired|bought)|acquired by)"},
        {"to acquire", R"((?<!be )\bto acquire\b|\bacquires\b|\bacquisition of\b)"},
        {"merger agreement", R"(merger agreement|to merge|agree(?:s|d)? to merge)"},
        {"priced offering", R"((?:prices?|priced|pricing of) (?:an? |its )?(?:[a-z<>-]+ ){0,5}offering)"},
        {"registered direct", R"(registered direct)"},
        {"private placement", R"(private placement)"},
        {"at-the-market", R"(at-the-market|\batm\b (?:program|offering))"},
        {"going concern", R"(going concern)"},
        {"reverse split", R"(reverse (?:stock )?split)"},
        {"short report", R"(short (?:seller|selling)? ?report|short seller)"},
        {"raises guidance", R"((?:raises?|lifts?|boosts?) (?:its )?(?:full[- ]year |fy|annual )?(?:guidance|outlook|forecast))"},
        {"cuts guidance", R"((?:cuts?|lowers?|slashes) (?:its )?(?:full[- ]year |annual )?(?:guidance|outlook|forecast))"},
        {"beats", R"(\bbeats?\b|tops? (?:estimates|expectations))"},
        {"misses", R"(\bmiss(?:es|ed)?\b (?:estimates|expectations))"},
        {"partnership with big name", R"((?:partnership|collaboration|agreement|deal|contract) with (?:nvidia|apple|microsoft|amazon|)"
                                      R"(google|alphabet|meta|tesla|openai|anthropic|pfizer|novartis|merck|lilly|oracle|ibm|)"
                                      R"(the u\.s\.|the department of|nasa|spacex))"},
        {"phase 3 topline", R"(phase (?:3|iii)\b.{0,40}(?:topline|top-line|results|data)|(?:topline|top-line).{0,40}phase (?:3|iii)\b)"},
        {"phase 2 data", R"(phase (?:2|ii)\b.{0,40}(?:data|results))"},
        {"breakthrough designation", R"(breakthrough (?:therapy|device) designation)"},
        {"fast track", R"(fast track)"},
        {"orphan drug", R"(orphan drug)"},
        {"crl", R"(complete response letter|\bcrl\b)"},
        {"nasdaq notice", R"(nasdaq (?:deficiency|notice|notification)|minimum bid price)"},
        {"delisting", R"(delist)"},
        {"bankruptcy", R"(chapter 11|bankruptcy)"},
        {"upgrade", R"(\bupgrade[sd]?\b)"},
        {"downgrade", R"(\bdowngrade[sd]?\b)"},
        {"price target raised", R"((?:raises?|lifts?|boosts?) (?:its )?price target|price target (?:raised|increased))"},
        {"price target cut", R"((?:cuts?|lowers?) (?:its )?price target|price target (?:cut|lowered))"},
        {"buyback", R"(buyback|repurchase)"},
        {"dividend", R"(dividend)"},
        {"earnings call transcript", R"(earnings call transcript)"},
        {"opinion piece", R"(motley fool|takeaways|is it time to buy|should you buy|stocks? to (?:buy|watch)|better buy|here's why)"},
        {"short squeeze", R"(short squeeze)"},
        {"contract award", R"((?:awarded|wins?|secures?) (?:an? )?(?:<usd> (?:million |billion )?)?contract)"},
        {"crypto treasury", R"((?:bitcoin|ethereum|crypto|digital asset|solana|xrp) treasury)"},
        {"ai", R"(\bai\b|artificial intelligence)"},
        {"unusual options", R"(unusual options|options activity|call options)"},
        {"halt", R"(\bhalt(?:ed|s)?\b)"},
        {"record revenue", R"(record (?:revenue|sales|quarter))"},
        {"stock surges", R"(\b(?:soars?|surges?|skyrockets?|jumps?|rallies|spikes?)\b)"},
        {"stock plunges", R"(\b(?:plunges?|plummets?|tumbles?|sinks?|craters?|tanks?)\b)"},
    };
    std::vector<std::pair<std::string, std::unique_ptr<Regex>>> o;
    for(auto &x : k) o.emplace_back(x.first, std::make_unique<Regex>(x.second));
    return o;
  }();
  return v;
}

inline std::string normalize(const std::string &text, const std::vector<std::string> &symbols,
                             const std::function<std::string(const std::string &)> &company_of) {
  static const std::string MONTHS = R"((?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?))";
  std::string t = " " + text + " ";
  std::vector<std::string> syms = symbols;
  std::stable_sort(syms.begin(), syms.end(), [](const std::string &a, const std::string &b) { return osan::py_len(a) > osan::py_len(b); });
  for(auto &s : syms) {
    if(osan::py_len(s) == 1) t = Regex(R"(\((?:[A-Za-z ]+:\s*)?)" + osan::re_escape(s) + R"(\))").sub(" <TICKER> ", t);
    else t = Regex(R"((?<![A-Za-z0-9$]))" + osan::re_escape(s) + R"((?![A-Za-z0-9]))").sub(" <TICKER> ", t);
  }
  t = osan::py_lower(t);
  std::set<std::string> names;
  if(company_of)
    for(auto &s : symbols) { std::string nm = osan::company_name_words(company_of(s)); if(!nm.empty()) names.insert(nm); }
  std::vector<std::string> nv(names.begin(), names.end());
  std::stable_sort(nv.begin(), nv.end(), [](const std::string &a, const std::string &b) { return osan::py_len(a) > osan::py_len(b); });
  for(auto &nm : nv)
    t = Regex(R"((?<![a-z0-9]))" + osan::re_escape(nm) + R"((?:'s)?(?:,? (?:inc|corp|corporation|ltd|plc|co|holdings?|group)\.?)*(?![a-z0-9]))").sub(" <ticker> ", t);
  static const Regex EXCH(R"(\(\s*(?:nasdaq|nyse|nyse american|otc\w*|amex|nysearca|tsx|cboe)\s*:\s*<ticker>\s*\))");
  static const Regex RUN(R"(<ticker>(?:\s*<ticker>)+)");
  static const Regex DATE1(R"(\b)" + MONTHS + R"(\.? \d{1,2}(?:st|nd|rd|th)?(?:,? \d{4})?\b)");
  static const Regex DATE2(R"(\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}/\d{1,2}/\d{2,4}\b)");
  static const Regex PCT(R"([-+]?\d[\d,]*(?:\.\d+)?\s?(?:%|percent\b))");
  static const Regex USD(R"((?:us)?\$\s?\d[\d,]*(?:\.\d+)?(?:\s?(?:million|billion|thousand|mln|bln|[mbk])\b)?)");
  static const Regex NUM(R"(\b\d[\d,]*(?:\.\d+)?(?:\s?(?:million|billion|thousand))?\b)");
  static const Regex WS(R"(\s+)");
  t = EXCH.sub(" <ticker> ", t);
  t = RUN.sub("<ticker>", t);
  t = DATE1.sub(" <date> ", t);
  t = DATE2.sub(" <date> ", t);
  t = PCT.sub(" <pct> ", t);
  t = USD.sub(" <usd> ", t);
  t = NUM.sub(" <num> ", t);
  t = WS.sub(" ", t);
  return osan::py_strip(t);
}

inline std::vector<std::string> ngrams(const std::string &text, int n_max = 4) {
  static const Regex WORD(R"(<ticker>|<pct>|<usd>|<num>|<date>|[a-z][a-z0-9&'.-]*[a-z0-9]|[a-z])");
  std::vector<std::string> words;
  for(auto &m : WORD.finditer(text)) words.push_back(m[0]);
  const auto &STOP = stop_words();
  std::set<std::string> out;
  for(int n = 1; n <= n_max; n++)
    for(int i = 0; i + n <= (int)words.size(); i++) {
      bool all = true;
      for(int k = 0; k < n; k++) { const std::string &w = words[i + k]; if(!(STOP.count(w) || (!w.empty() && w[0] == '<'))) { all = false; break; } }
      if(all) continue;
      const std::string &g0 = words[i], &gl = words[i + n - 1];
      if(n == 1 && (osan::py_len(g0) < 3 || STOP.count(g0))) continue;
      if(STOP.count(gl) || (STOP.count(g0) && g0 != "to")) continue;
      std::string g;
      for(int k = 0; k < n; k++) g += (k ? " " : "") + words[i + k];
      out.insert(g);
    }
  return std::vector<std::string>(out.begin(), out.end());
}

inline J item_phrases(const J &item, const std::function<std::string(const std::string &)> &company_of, const std::vector<std::string> &syms) {
  std::string title = item.contains("title") && item["title"].is_string() ? item["title"].get<std::string>() : "";
  std::string summary = item.contains("summary") && item["summary"].is_string() ? item["summary"].get<std::string>() : "";
  std::string raw = title + " . " + summary;
  std::string norm_title = normalize(title, syms, company_of);
  std::string norm_all = normalize(raw, syms, company_of);
  std::set<std::string> out;
  for(auto &r : osan::rating_rule_hits(raw)) out.insert("rule:" + r);
  for(auto &k : key_phrases()) if(k.second->search(norm_all)) out.insert("key:" + k.first);
  const J &rr = get(item, "rating_rule");
  if(pytrue(rr)) out.insert("cat:" + nh::repr(rr));
  for(auto &g : ngrams(norm_title)) out.insert(g);
  J a = J::array();
  for(auto &s : out) a.push_back(s);
  return a;
}

// ---- the job (learn/job.py) ----
inline const std::vector<std::string> &up_hot() { static std::vector<std::string> v = {"explode", "up_lot"}; return v; }
inline bool is_up_hot(const J &r) { return r.is_string() && (r == "explode" || r == "up_lot"); }

inline std::string out_dir(const std::string &arg, const std::string &data) {
  if(!arg.empty()) return arg;
  std::string e = nh::env("OSA_LEARN_OUT");
  if(!e.empty()) return e;
  return (data.empty() ? nh::home() + "/osa_data" : data) + "/learn";
}

// the records whose 'key' the file does not have yet are appended; how many
inline int append_records(const std::string &path, const std::vector<J> &records) {
  std::set<std::string> have;
  bool have_null = false;
  {
    std::ifstream in(path);
    std::string line;
    while(std::getline(in, line)) {
      try {
        J r = nh::loads(line);
        const J &k = r.is_object() ? get(r, "key") : J();
        if(k.is_string()) have.insert(k.get<std::string>()); else have_null = true;
      } catch(...) {}
    }
  }
  auto old_key = [](const std::string &k) -> std::optional<std::string> {
    if((k.rfind("action:hot:live_requeued:", 0) == 0 || k.rfind("false_alarm:live_requeued:", 0) == 0) &&
       ((k.size() >= 6 && k.compare(k.size() - 6, 6, ":night") == 0) || (k.size() >= 5 && k.compare(k.size() - 5, 5, ":open") == 0)))
      return k.substr(0, k.rfind(':'));
    return std::nullopt;
  };
  std::string body;
  int n = 0;
  for(auto &r : records) {
    const J &k = get(r, "key");
    if(k.is_string()) {
      std::string ks = k.get<std::string>();
      if(have.count(ks)) continue;
      auto ok = old_key(ks);
      if(ok && have.count(*ok)) continue;
      // NOTE: as in Python, two new records with the same key are both written (have is the file's keys only)
    } else if(have_null) continue;
    body += nh::dumps_sorted(r) + "\n";
    n++;
  }
  if(n) {
    nh::makedirs(path.substr(0, path.rfind('/')));
    std::ofstream o(path, std::ios::app | std::ios::binary);
    o << body;
  }
  return n;
}

inline std::vector<std::string> subjects_of(const J &item) {
  std::vector<std::string> out;
  const J &s = get(item, "subjects");
  if(s.is_array()) for(auto &x : s) out.push_back(x.is_string() ? x.get<std::string>() : nh::repr(x));
  return out;
}
inline std::vector<std::string> symbols_of(const J &item) {
  std::vector<std::string> out;
  const J &s = get(item, "symbols");
  if(s.is_array()) for(auto &x : s) out.push_back(x.is_string() ? x.get<std::string>() : nh::repr(x));
  return out;
}
inline bool contains(const std::vector<std::string> &v, const std::string &s) { return std::find(v.begin(), v.end(), s) != v.end(); }
inline std::string sv(const J &d, const char *k) { const J &v = get(d, k); return v.is_string() ? v.get<std::string>() : std::string(); }
inline J head_j(const J &d, const char *k, size_t n) { return nh::head(sv(d, k), n); }      // item.get(k, '')[:n]

// sorted() of a set of values that may hold None: TypeError (the day fails, as in Python) when mixed
inline J sorted_set(const std::vector<J> &vals) {
  std::set<std::string> s;
  bool none = false;
  for(auto &v : vals) { if(v.is_null()) none = true; else s.insert(v.is_string() ? v.get<std::string>() : nh::repr(v)); }
  if(none && !s.empty()) throw std::runtime_error("TypeError: '<' not supported between instances of 'NoneType' and 'str'");
  J a = J::array();
  if(none) a.push_back(J());
  for(auto &x : s) a.push_back(x);
  return a;
}

struct Flag {
  std::string symbol;
  long long t = 0;
  J rating, rule, conf;
  std::string source;
  J stage;
  J item;
  J published;
  std::string title;
  bool queued = false;
};

class Learn {
 public:
  Learn(std::string data, std::string out, BarCache *cache, double now = 0)
      : data_(std::move(data)), out_(std::move(out)), cache_(cache), facts_(data_), hot_(data_, facts_), sip_(data_) {
    hol_ = holidays(data_);
    now_ = now ? now : nh::time_time();
    hot_settings_ = hot_.settings;
    facts_all_ = facts_.all();
    for(auto &e : hot_events(data_)) { const J &ev = get(e, "event"); if(ev == "hot" || ev == "requeued") live_hot_.push_back(e); }
  }
  Settings st;
  BarCache &cache() { return *cache_; }

  const std::vector<Item> &items(const std::string &first, const std::string &last) {
    if(!have_range_ || first < lo_ || last > hi_) {
      lo_ = dstr(dnum(first) - 5);
      hi_ = dstr(dnum(last) + 2);
      items_ = load_news(data_, lo_, hi_);
      have_range_ = true;
    }
    return items_;
  }
  bool complete(const std::string &day) const { return (double)(epoch(day, T_END) + 1800) <= now_; }
  void ensure(const std::string &tf, const std::vector<std::string> &symbols, const std::vector<std::string> &days) {
    std::vector<std::string> d;
    for(auto &x : days) if(complete(x)) d.push_back(x);
    if(!symbols.empty() && !d.empty()) cache_->ensure(tf, symbols, d);
    cache_->flush();
  }
  J fact(const std::string &sym) { const J &f = get(facts_all_, sym); return f.is_object() ? f : J::object(); }
  const Bar *daily(const std::string &sym, const std::string &day) {
    const Bars &b = cache_->get("1Day", sym, day);
    return b.empty() ? nullptr : &b.back();
  }
  double factor(const std::string &sym, const std::string &day) {
    const Bars &a = cache_->get("1DayAdj", sym, day), &r = cache_->get("1Day", sym, day);
    if(!a.empty() && !r.empty() && pytrue(r.back().c)) return a.back().fc / r.back().fc;
    return 1.0;
  }
  // day's raw close in the share terms of the day `terms` (a float, as Python's b[4] * 1.0)
  J close_in(const std::string &sym, const std::string &day, const std::string &terms) {
    const Bar *b = daily(sym, day);
    if(!b) return J();
    double f = factor(sym, day) / factor(sym, terms);
    return J(b->fc * (std::fabs(f - 1) > 0.02 ? f : 1.0));
  }
  J cal_get(const J &rule) {             // self.hot._cal.get(rule) if self.hot._cal else None
    if(!hot_.cal || hot_.cal->empty() || !rule.is_string()) return J();
    auto it = hot_.cal->find(rule.get<std::string>());
    return it == hot_.cal->end() ? J() : J(it->second);
  }

  // ([flag], {(item id, symbol): why not}) for items published in [t0, t1)
  std::vector<Flag> flags(const std::vector<const Item *> &items, long long t0, long long t1, std::map<std::string, std::string> &why) {
    std::vector<Flag> out;
    long long lag = st.sim_lag_sec;
    for(auto *it : items) {
      long long pub = it->ti();
      if(!(t0 <= pub && pub < t1)) continue;
      Tus seen = it->ts + lag * 1000000LL;
      J sim = it->doc;
      sim["fetched"] = nh::iso(seen);
      for(auto &sym : symbols_of(it->doc)) {
        auto q = hot_.qualify(sim, sym, seen);
        if(q.first) {
          Flag f;
          f.symbol = sym; f.t = (long long)((double)seen / 1e6); f.rating = get(it->doc, "rating"); f.rule = get(it->doc, "rating_rule");
          f.conf = get(it->doc, "rating_conf"); f.source = "sim"; f.item = it->doc["id"]; f.published = pub;
          f.title = nh::head(sv(it->doc, "title"), 160);
          out.push_back(f);
        } else why[key(it->doc["id"], sym)] = q.second;
      }
    }
    for(auto &e : live_hot_) {
      std::string ev = sv(e, "event");
      nh::OptT ts = nh::parse_iso(get(e, ev == "requeued" ? "fresh_at" : "seen"));
      if(!ts) continue;
      double tsf = (double)*ts / 1e6;
      if(!((double)t0 <= tsf && tsf < (double)t1)) continue;
      Flag f;
      f.symbol = sv(e, "symbol");
      f.t = (long long)tsf;
      f.rating = pytrue(get(e, "rating_after")) ? get(e, "rating_after") : get(e, "rating");
      f.rule = get(e, "rule");
      f.source = "live_" + ev;
      f.stage = get(e, "stage");
      std::string k = pytrue(get(e, "key")) ? nh::repr(get(e, "key")) : ":";
      f.item = k.substr(0, k.find(':'));
      nh::OptT p = nh::parse_iso(get(e, "published"));
      f.published = p ? J((long long)((double)*p / 1e6)) : J();
      if(!e.contains("symbol") || !e["symbol"].is_string()) f.symbol = nh::repr(get(e, "symbol"));
      out.push_back(f);
    }
    for(auto &f : out) f.queued = session_of(us_of(f.t), hol_).second == CLOSED;
    return out;
  }
  static std::string key(const J &id, const std::string &sym) { return nh::dumps(id) + "\x1f" + sym; }

  // one day
  J run_day(const std::string &day, bool write = true) {
    J res = J::object();
    if(!is_trading_day(day, hol_)) return J{{"day", day}, {"skipped", "not a trading day"}};
    if(!complete(day)) return J{{"day", day}, {"skipped", "the day is not over yet"}};
    std::string prev = prev_trading_days(day, 1, hol_)[0], nxt = next_trading_day(day, hol_);
    Bounds b = bounds(day);
    long long t_lo = epoch(prev, T_END), t_hi = b.end;
    const auto &all = items(prev, day);
    std::vector<const Item *> its, win;
    for(auto &i : all) { double t = i.tss(); if((double)(t_lo - 86400) <= t && t < (double)t_hi) its.push_back(&i); }
    for(auto *i : its) { double t = i->tss(); if((double)t_lo <= t && t < (double)t_hi) win.push_back(i); }
    std::vector<Item *> sess_items, closed_items;
    for(auto *i : win) {
      auto ds = session_of(i->ts, hol_);
      Item *m = const_cast<Item *>(i);
      if(ds.second == CLOSED) closed_items.push_back(m);
      else if(ds.first == day) { m->session = ds.second; sess_items.push_back(m); }
    }
    std::set<std::string> news_syms, sess_syms;
    for(auto *i : win) for(auto &s : subjects_of(i->doc)) news_syms.insert(s);
    for(auto *i : sess_items) for(auto &s : subjects_of(i->doc)) sess_syms.insert(s);
    std::map<std::string, std::string> why;
    std::vector<Flag> fl0 = flags(its, t_lo - 86400, t_hi, why), fls;
    for(auto &f : fl0) if(f.t >= t_lo - 4 * 3600) fls.push_back(f);
    std::set<std::string> flag_syms;
    for(auto &f : fls) flag_syms.insert(f.symbol);
    auto ledger = ledgers(data_, day);
    std::set<std::string> uni = news_syms;
    for(auto &s : sip_.tickers(day)) uni.insert(s);
    for(auto &s : flag_syms) uni.insert(s);
    for(auto &kv : ledger) uni.insert(kv.first);
    static const Regex SYM(R"([A-Z][A-Z.]{0,5})");
    std::vector<std::string> universe;
    for(auto &s : uni) { auto m = SYM.match_groups(s); if(m && (*m)[0].size() == s.size()) universe.push_back(s); }
    ensure("1Day", universe, {prev, day, nxt});
    ensure("1DayAdj", universe, {prev, day, nxt});
    ensure("30Min", universe, {prev, day});
    std::set<std::string> cands;
    for(auto &s : universe) {
      const Bar *db = daily(s, day);
      J pc = close_in(s, prev, day);
      const Bars &bars = cache_->get("30Min", s, day);
      if(bars.empty() || !pytrue(pc)) continue;
      double p = fv(pc);
      Bars pre = window(bars, b.pre, b.open), reg = window(bars, b.open, b.close), post = window(bars, b.close, b.end);
      if(!pre.empty() && (fv(max_high(pre)) >= p * 1.15 || fv(min_low(pre)) <= p * 0.85)) cands.insert(s);
      if(!reg.empty() && (fv(max_high(reg)) >= reg[0].fo * 1.15 || fv(min_low(reg)) <= reg[0].fo * 0.85)) cands.insert(s);
      J cl = db ? db->c : (reg.empty() ? J() : reg.back().c);
      if(!post.empty() && pytrue(cl) && (fv(max_high(post)) >= fv(cl) * 1.10 || fv(min_low(post)) <= fv(cl) * 0.90)) cands.insert(s);
    }
    std::set<std::string> uset(universe.begin(), universe.end());
    std::set<std::string> ms;
    for(auto &s : cands) if(uset.count(s)) ms.insert(s);
    for(auto &s : sess_syms) if(uset.count(s)) ms.insert(s);
    for(auto &s : flag_syms) if(uset.count(s)) ms.insert(s);
    std::vector<std::string> minute_syms(ms.begin(), ms.end());
    std::vector<std::string> base_days = prev_trading_days(day, st.baseline_days, hol_);
    ensure("30Min", minute_syms, base_days);
    ensure("1Min", minute_syms, {day});
    std::map<std::string, Profile> profs;
    auto prof = [&](const std::string &s) -> const Profile & {
      auto it = profs.find(s);
      if(it != profs.end()) return it->second;
      std::vector<std::pair<std::string, const Bars *>> v;
      for(auto &d : base_days) v.push_back({d, &cache_->get("30Min", s, d)});
      return profs[s] = profile(v);
    };
    std::vector<J> recs;
    std::map<std::string, std::vector<Move>> moves;
    std::vector<std::string> move_order;
    for(auto &s : minute_syms) {
      J pc = close_in(s, prev, day);
      const Bar *db = daily(s, day);
      const Bars &bars = cache_->get("1Min", s, day);
      if(bars.empty() || !pytrue(pc)) continue;
      for(auto &m : sessions(day, bars, pc, db ? db->c : J(), st)) {
        Move x = m;
        x.symbol = s;
        if(!moves.count(s)) move_order.push_back(s);
        moves[s].push_back(x);
      }
    }
    std::map<std::string, std::vector<Flag>> flags_by;
    for(auto &f : fls) flags_by[f.symbol].push_back(f);
    static const std::vector<Move> NOMOVES;
    static const std::vector<Flag> NOFLAGS;
    static const std::vector<J> NOLEDGER;
    auto moves_of = [&](const std::string &s) -> const std::vector<Move> & { auto it = moves.find(s); return it == moves.end() ? NOMOVES : it->second; };
    for(auto &s : move_order)
      for(auto &m : moves[s]) {
        auto fb = flags_by.find(s);
        auto lg = ledger.find(s);
        for(auto &r : runner(day, prev, b, s, m, all_since(its), fb == flags_by.end() ? NOFLAGS : fb->second, why,
                             lg == ledger.end() ? NOLEDGER : lg->second, prof))
          recs.push_back(r);
      }
    for(auto &s : minute_syms) for(auto &r : surges_of(day, b, s, moves_of(s), prof, news_syms.count(s) > 0)) recs.push_back(r);
    for(auto *it : sess_items)
      for(auto &s : subjects_of(it->doc)) {
        J r = news(day, nxt, b, *it, s, moves_of(s), prof);
        if(!r.is_null()) recs.push_back(r);
      }
    for(auto &f : fls) {
      if(f.t < t_lo || f.t >= t_hi) continue;
      for(auto &r : flag(day, b, f, moves_of(f.symbol))) recs.push_back(r);
    }
    for(auto &r : checks(day, t_lo, t_hi, moves)) recs.push_back(r);
    std::set<std::string> lsyms(move_order.begin(), move_order.end());
    for(auto &s : flag_syms) lsyms.insert(s);
    for(auto &s : lsyms)
      for(auto kind : {"top10_pre", "top10_regular", "top10_post", "top10", "candidates"}) {
        auto fl = sip_.first_listing(day, s, {kind});
        if(fl)
          recs.push_back(J{{"type", "action"}, {"kind", "sip_list"}, {"day", day}, {"symbol", s}, {"list", kind},
                           {"time", t_iso(fl->t)}, {"time_et", et_hm(fl->t)}, {"rank", fl->rank},
                           {"key", "action:sip:" + s + ":" + kind}});
      }
    for(auto &kv : ledger) recs.push_back(ledger_rec(day, kv.first, kv.second));
    for(auto *it : closed_items)
      for(auto &s : subjects_of(it->doc)) {
        J r = closed(day, prev, b, *it, s, moves_of(s), closed_items);
        if(!r.is_null()) recs.push_back(r);
      }
    for(auto &r : recs) if(!r.contains("day")) r["day"] = day;
    std::vector<J> phrase_recs = phrase_items(day, recs, sess_items, closed_items);
    int n = 0, n2 = 0;
    if(write) {
      n = append_records(out_ + "/runners/" + day + ".jsonl", recs);
      n2 = append_records(out_ + "/phrases/items/" + day + ".jsonl", phrase_recs);
    }
    std::map<std::string, long long> counts;
    for(auto &r : recs) counts[sv(r, "type")]++;
    J c = J::object();
    for(auto &kv : counts) c[kv.first] = kv.second;
    res = J{{"day", day}, {"records", (long long)recs.size()}, {"new", n}, {"phrase_items", (long long)phrase_recs.size()},
            {"new_phrase_items", n2}, {"counts", c}, {"universe", (long long)universe.size()},
            {"minute_symbols", (long long)minute_syms.size()}};
    return res;
  }

  // job.queue: the closed-market items waiting for day's 4:00 open (published after the trading day before it closed
  // its after-hours), as closed_item records without outcomes ('pending': true), for the run-probability rank
  std::vector<J> queue(const std::string &day) {
    std::string prev = prev_trading_days(day, 1, hol_)[0];
    long long t_lo = epoch(prev, T_END);
    Bounds b = bounds(day);
    const auto &all = items(prev, day);
    std::vector<Item *> its;
    for(auto &i : all) { double t = i.tss(); if((double)t_lo <= t && t < (double)b.pre) its.push_back(const_cast<Item *>(&i)); }
    static const Regex SYM(R"([A-Z][A-Z.]{0,5})");
    std::set<std::string> sset;
    for(auto *i : its)
      for(auto &s : subjects_of(i->doc)) { auto m = SYM.match_groups(s); if(m && (*m)[0].size() == s.size()) sset.insert(s); }
    std::vector<std::string> syms(sset.begin(), sset.end());
    ensure("1Day", syms, {prev});
    ensure("1DayAdj", syms, {prev});
    ensure("30Min", syms, {prev});
    std::vector<J> out;
    for(auto *it : its)
      for(auto &s : subjects_of(it->doc)) {
        J r = closed(day, prev, b, *it, s, {}, its);
        if(r.is_null()) continue;
        for(auto k : {"ran", "moved", "dumped", "traded_pre", "pre_high_pct", "pre_low_pct", "pre_dollars", "gap_pct", "close_pct",
                      "day_high_pct", "day_low_pct"})
          r.erase(k);
        r["pending"] = true;
        r["day"] = day;
        out.push_back(r);
      }
    return out;
  }

 private:
  static const std::vector<const Item *> &all_since(const std::vector<const Item *> &v) { return v; }

  std::vector<J> checks(const std::string &day, long long t_lo, long long t_hi, std::map<std::string, std::vector<Move>> &moves) {
    std::vector<J> out;
    for(auto &e : hot_events(data_)) {
      if(get(e, "event") != J("checked") || !e.contains("source")) continue;
      nh::OptT tt = nh::parse_iso(get(e, "checked"));
      if(!tt) continue;
      double t = (double)*tt / 1e6;
      if(!((double)t_lo <= t && t < (double)t_hi)) continue;
      J s = get(e, "symbol");
      std::vector<const Move *> ran;
      auto mi = moves.find(s.is_string() ? s.get<std::string>() : std::string());
      if(mi != moves.end())
        for(auto &m : mi->second) if(m.dir == "up" && m.first5 && t <= (double)*m.first5 && (double)*m.first5 <= t + 7200) ran.push_back(&m);
      auto va = [](const J &d) -> J { return get(get(truthy(d) ? d : J::object(), "5"), "ratio"); };
      J sh = truthy(get(e, "shadow")) ? get(e, "shadow") : J::object();
      J r = J::object();
      r["type"] = "check";
      r["key"] = "check:" + nh::repr(get(e, "key")) + ":" + nh::repr(get(e, "checked"));
      r["day"] = day; r["symbol"] = s; r["time"] = get(e, "checked"); r["provisional"] = get(e, "provisional");
      r["source"] = get(e, "source"); r["lag_sec"] = get(e, "lag_sec"); r["va5"] = va(get(e, "volume_after"));
      r["shadow_lag_sec"] = get(sh, "lag_sec"); r["shadow_va5"] = va(get(sh, "volume_after"));
      r["options"] = get(e, "options"); r["ran"] = !ran.empty();
      r["lead_min"] = !ran.empty() ? J(rnd(((double)*ran[0]->first5 - t) / 60, 1)) : J();
      out.push_back(r);
    }
    return out;
  }

  bool fresh(const Flag &g, long long t, const Bounds &b) const {
    if(g.queued && t <= b.close) return true;
    J ma = get(hot_settings_, "max_age_min");
    double m = hot_settings_.contains("max_age_min") ? fv(ma) : 240;
    return (double)(t - g.t) <= m * 60;
  }

  std::pair<std::string, std::string> miss_reason(const std::string &s, long long f5, const std::vector<const Item *> &mine,
                                                  const std::vector<const Item *> &before, const std::vector<const Item *> &subj_before,
                                                  const std::vector<Flag> &flags, std::map<std::string, std::string> &why) {
    bool later = false;
    for(auto &g : flags) if(is_up_hot(g.rating) && f5 < g.t && g.t <= f5 + 3600) later = true;
    if(before.empty()) {
      bool after_news = false;
      for(auto *i : mine) if(i->tss() > (double)f5 && contains(subjects_of(i->doc), s)) after_news = true;
      if(later || after_news) return {"late", "first news after the first +5 %"};
      return {"no_news", ""};
    }
    if(subj_before.empty()) return {"not_subject", std::to_string(before.size()) + " items only mention it"};
    std::vector<const Item *> up;
    for(auto *i : subj_before) if(is_up_hot(get(i->doc, "rating"))) up.push_back(i);
    if(up.empty()) {
      if(later) return {"late", "flagged only after the first +5 %"};
      std::set<std::string> rr;
      for(auto *i : subj_before) rr.insert(nh::repr(get(i->doc, "rating")) + "/" + nh::repr(get(i->doc, "rating_rule")));
      std::string j;
      for(auto &x : rr) j += (j.empty() ? "" : ",") + x;
      return {"wrong_rating", nh::head(j, 200)};
    }
    std::vector<std::string> reasons;
    for(auto *i : up) { auto w = why.find(key(i->doc["id"], s)); reasons.push_back(w == why.end() ? "" : w->second); }
    for(auto &cp : std::vector<std::pair<std::string, std::string>>{{"low_conf", "confidence"}, {"filtered_price", "price"}, {"filtered_volume", "average volume"}})
      for(auto &r : reasons) if(r.rfind(cp.second, 0) == 0) return {cp.first, r};
    if(later) return {"late", "flagged only after the first +5 %"};
    std::set<std::string> rs;
    for(auto &r : reasons) if(!r.empty()) rs.insert(r);
    std::string j;
    for(auto &x : rs) j += (j.empty() ? "" : "; ") + x;
    j = nh::head(j, 200);
    return {"other", j.empty() ? "flag expired (older than max_age_min)" : j};
  }

  static bool buy_coid(const J &e) {
    std::string c = pytrue(get(e, "client_order_id")) ? nh::repr(get(e, "client_order_id")) : "";
    return c.size() >= 2 && c[c.size() - 2] == 'b';      // [-2:-1] == 'b'
  }

  std::vector<J> runner(const std::string &day, const std::string &prev, const Bounds &b, const std::string &s, const Move &m,
                        const std::vector<const Item *> &items, const std::vector<Flag> &flags, std::map<std::string, std::string> &why,
                        const std::vector<J> &ledger, const std::function<const Profile &(const std::string &)> &prof) {
    const std::string &sess = m.session;
    bool up = m.dir == "up";
    long long f5 = m.first5 ? *m.first5 : 0;
    long long start = sess == PRE ? b.pre : sess == REGULAR ? b.open : b.close;
    J f = fact(s);
    J base = J::object();
    base["day"] = day; base["symbol"] = s; base["session"] = sess; base["ref"] = m.ref; base["price_bucket"] = price_bucket(m.ref);
    base["float_shares"] = get(f, "float_shares"); base["short_float"] = get(f, "short_float");
    base["market_cap"] = get(f, "market_cap"); base["avg_volume"] = get(f, "avg_volume");
    J rec = base;
    std::string kind = up ? "runner" : "dump";
    rec["type"] = kind; rec["label"] = sess + "_" + kind;
    rec["first5"] = t_iso(m.first5); rec["first5_et"] = et_hm(m.first5);
    rec["first10"] = t_iso(m.first10); rec["first10_et"] = et_hm(m.first10);
    rec["peak"] = t_iso(m.peak_t); rec["peak_et"] = et_hm(m.peak_t); rec["peak_pct"] = m.peak_pct;
    rec["extreme_pct"] = m.extreme_pct; rec["dollars"] = m.dollars; rec["volume"] = m.volume;
    rec["key"] = kind + ":" + s + ":" + sess;
    if(!up) return {rec};
    const Bars &bars = cache_->get("1Min", s, day);
    std::vector<J> out;
    long long lookback = epoch(prev, T_CLOSE);
    std::vector<const Item *> mine, before, subj_before;
    for(auto *i : items) if(contains(symbols_of(i->doc), s) && (double)lookback <= i->tss()) mine.push_back(i);
    for(auto *i : mine) if(i->tss() <= (double)f5) before.push_back(i);
    for(auto *i : before) if(contains(subjects_of(i->doc), s)) subj_before.push_back(i);
    for(int off : {60, 30, 15}) {
      long long t = f5 - off * 60;
      const Item *last = nullptr;
      for(auto *i : subj_before) if(i->tss() <= (double)t) last = i;
      Building bld;
      if(t > start) bld = building(bars, prof(s), day, t, start);
      auto listed = sip_.first_listing(day, s, top_kinds(), t);
      bool active = false;
      for(auto &g : flags) if(is_up_hot(g.rating) && g.t <= t && fresh(g, t, b)) active = true;
      std::string o = "m" + std::to_string(off);
      rec[o + "_news"] = last != nullptr;
      rec[o + "_news_rating"] = last ? get(last->doc, "rating") : J();
      rec[o + "_hot"] = active;
      rec[o + "_listed"] = (bool)listed;
      rec[o + "_cum_ratio"] = bld.cum_ratio;
      rec[o + "_accel"] = bld.accel_15;
    }
    for(auto *i : subj_before) {
      long long pub = i->ti();
      J r = base;
      r["type"] = "signal"; r["key"] = "signal:" + s + ":" + sess + ":" + nh::repr(i->doc["id"]); r["runner_key"] = rec["key"];
      r["item"] = i->doc["id"]; r["title"] = head_j(i->doc, "title", 200); r["rating"] = get(i->doc, "rating");
      r["rule"] = get(i->doc, "rating_rule"); r["conf"] = get(i->doc, "rating_conf");
      r["conf_cal"] = cal_get(get(i->doc, "rating_rule"));
      r["source"] = get(i->doc, "api"); r["sources"] = get(i->doc, "apis"); r["publisher"] = get(i->doc, "publisher");
      r["published"] = t_iso(pub); r["fetched"] = get(i->doc, "fetched");
      r["minutes_before_first5"] = rnd((double)(f5 - pub) / 60, 1);
      auto w = why.find(key(i->doc["id"], s));
      r["hot_why_not"] = w == why.end() ? "" : w->second;
      out.push_back(r);
    }
    struct Cand { long long t; std::string how; };
    std::vector<Cand> cand;
    for(auto &g : flags) if(is_up_hot(g.rating) && g.t <= f5 && fresh(g, f5, b)) cand.push_back({g.t, "hot_" + g.source});
    auto listed = sip_.first_listing(day, s, top_kinds(), f5);
    if(listed) cand.push_back({listed->t, "sip_" + listed->kind});
    std::stable_sort(cand.begin(), cand.end(), [](const Cand &a, const Cand &c) { return a.t < c.t; });
    if(!cand.empty()) {
      std::set<std::string> by;
      for(auto &c : cand) by.insert(c.how);
      J ba = J::array();
      for(auto &x : by) ba.push_back(x);
      rec["caught"] = true; rec["caught_by"] = cand[0].how; rec["caught_at"] = t_iso(cand[0].t);
      rec["lead_min"] = rnd((double)(f5 - std::max(cand[0].t, b.pre)) / 60, 1); rec["caught_by_all"] = ba;
    } else { rec["caught"] = false; rec["caught_by"] = J(); rec["lead_min"] = J(); }
    const Cand *hot_lead = nullptr;
    for(auto &c : cand) if(c.how.rfind("hot", 0) == 0) { hot_lead = &c; break; }
    rec["hot_lead_min"] = hot_lead ? J(rnd((double)(f5 - std::max(hot_lead->t, b.pre)) / 60, 1)) : J();
    rec["sip_lead_min"] = listed ? J(rnd((double)(f5 - listed->t) / 60, 1)) : J();
    std::vector<const J *> buys;
    std::vector<std::string> refused;
    bool placed = false;
    for(auto &e : ledger) {
      std::string ev = sv(e, "event");
      if(ev == "status" && buy_coid(e)) buys.push_back(&e);
      if(ev == "refused") refused.push_back(e.contains("reason") ? nh::repr(e["reason"]) : "");
      if(ev == "placed") placed = true;
    }
    static const Regex NO_SLOT(R"(positions already open|exposure would pass|settled cash|position limit)", true);
    bool no_slot = false;
    for(auto &x : refused) if(NO_SLOT.search(x)) no_slot = true;
    rec["ledger_status"] = !buys.empty() ? "filled" : no_slot ? "no_slot" : !refused.empty() ? "gate_block" : placed ? "placed_unfilled" : "none";
    if(!buys.empty()) { long long mn = (*buys[0])["epoch"].get<long long>(); for(auto *e : buys) mn = std::min(mn, (*e)["epoch"].get<long long>()); rec["ledger_first_fill_et"] = et_hm(mn); }
    else rec["ledger_first_fill_et"] = J();
    rec["news_count"] = (long long)subj_before.size();
    rec["mention_count"] = (long long)(before.size() - subj_before.size());
    std::vector<J> rules, ratings;
    for(auto *i : subj_before) { rules.push_back(get(i->doc, "rating_rule")); ratings.push_back(get(i->doc, "rating")); }
    rec["news_rules"] = sorted_set(rules);
    rec["news_ratings"] = sorted_set(ratings);
    out.insert(out.begin(), rec);
    if(!rec["caught"].get<bool>()) {
      auto rd = miss_reason(s, f5, mine, before, subj_before, flags, why);
      J r = base;
      r["type"] = "miss"; r["stage"] = "detect"; r["key"] = "miss:" + s + ":" + sess; r["runner_key"] = rec["key"];
      r["reason"] = rd.first; r["detail"] = rd.second; r["first5"] = rec["first5"]; r["peak_pct"] = m.peak_pct;
      out.push_back(r);
    } else {
      bool fills = false;
      const J *ref0 = nullptr;
      for(auto &e : ledger) {
        std::string ev = sv(e, "event");
        if(ev == "status" && buy_coid(e) && e["epoch"].get<long long>() >= f5 - 14400) fills = true;
        if(ev == "refused" && !ref0) ref0 = &e;
      }
      if(!fills && ref0) {
        std::string why_r = ref0->contains("reason") ? nh::repr((*ref0)["reason"]) : "";
        J r = base;
        r["type"] = "miss"; r["stage"] = "trade"; r["key"] = "miss_trade:" + s + ":" + sess; r["runner_key"] = rec["key"];
        r["reason"] = NO_SLOT.search(why_r) ? "no_slot" : "gate_block"; r["detail"] = nh::head(why_r, 160);
        r["first5"] = rec["first5"]; r["peak_pct"] = m.peak_pct;
        out.push_back(r);
      }
    }
    return out;
  }

  std::vector<J> surges_of(const std::string &day, const Bounds &b, const std::string &s, const std::vector<Move> &moves,
                           const std::function<const Profile &(const std::string &)> &prof, bool has_news) {
    const Bars &bars = cache_->get("1Min", s, day);
    J pc = close_in(s, prev_trading_days(day, 1, hol_)[0], day);
    const Bar *db = daily(s, day);
    if(bars.empty() || !pytrue(pc)) return {};
    Bars reg = window(bars, b.open, b.close);
    struct R { const char *sess; J ref; long long t0, t1; };
    R refs[3] = {{PRE, pc, b.pre, b.open}, {REGULAR, reg.empty() ? J() : reg[0].o, b.open, b.close},
                 {POST, db ? db->c : (reg.empty() ? J() : reg.back().c), b.close, b.end}};
    std::vector<J> out;
    for(auto &x : refs) {
      if(!pytrue(x.ref)) continue;
      auto sv_ = surges(bars, prof(s), day, x.t0, x.t1, x.ref, st.baseline_floor_usd_min);
      const Move *run = nullptr;
      for(auto &m : moves) if(m.session == x.sess && m.dir == "up") { run = &m; break; }
      J f = fact(s);
      J r = J::object();
      r["type"] = "surge"; r["key"] = "surge:" + s + ":" + x.sess; r["symbol"] = s; r["session"] = x.sess; r["ref"] = x.ref;
      r["price_bucket"] = price_bucket(x.ref); r["runner"] = run ? 1 : 0;
      r["first5"] = run ? t_iso(run->first5) : J();
      r["float_shares"] = get(f, "float_shares"); r["short_float"] = get(f, "short_float"); r["has_news"] = has_news ? 1 : 0;
      for(auto &kv : sv_) {
        std::string k = std::to_string(kv.first);
        r["s" + k + "_et"] = et_hm(kv.second.first);
        r["s" + k + "_up"] = kv.second.second;
        r["s" + k + "_lead"] = run ? J(rnd((double)(*run->first5 - kv.second.first) / 60, 1)) : J();
      }
      out.push_back(r);
    }
    return out;
  }

  J news(const std::string &day, const std::string &nxt, const Bounds &b, const Item &it, const std::string &s,
         const std::vector<Move> &moves, const std::function<const Profile &(const std::string &)> &prof) {
    (void)nxt;
    const Bars &bars = cache_->get("1Min", s, day);
    J pc = close_in(s, prev_trading_days(day, 1, hol_)[0], day);
    if(bars.empty()) return J();
    long long t = it.ti();
    J price = last_close(bars, t - t % 60);
    if(!pytrue(price)) price = pc;
    J rec = J::object();
    rec["type"] = "news"; rec["key"] = "news:" + nh::repr(it.doc["id"]) + ":" + s; rec["symbol"] = s; rec["item"] = it.doc["id"];
    rec["session"] = it.session; rec["published"] = t_iso(t); rec["published_et"] = et_hm(t); rec["fetched"] = get(it.doc, "fetched");
    rec["rating"] = get(it.doc, "rating"); rec["rule"] = get(it.doc, "rating_rule"); rec["conf"] = get(it.doc, "rating_conf");
    rec["conf_cal"] = cal_get(get(it.doc, "rating_rule")); rec["source"] = get(it.doc, "api");
    rec["n_sources"] = get(it.doc, "apis").is_array() ? (long long)get(it.doc, "apis").size() : 0LL;
    rec["publisher"] = get(it.doc, "publisher"); rec["title"] = head_j(it.doc, "title", 200);
    rec["price_bucket"] = price_bucket(price);
    J f = fact(s);
    rec["float_shares"] = get(f, "float_shares"); rec["short_float"] = get(f, "short_float"); rec["kind"] = get(it.doc, "kind");
    J nv = news_volume(bars, prof(s), day, t, price, st);
    for(auto i = nv.begin(); i != nv.end(); ++i) rec[i.key()] = i.value();
    if(it.fetched_ts && (double)*it.fetched_ts / 1e6 - (double)t <= 6 * 3600 && session_of(*it.fetched_ts, hol_).first == day) {
      J fvv = news_volume(bars, prof(s), day, (long long)((double)*it.fetched_ts / 1e6), J(), st);
      for(auto i = fvv.begin(); i != fvv.end(); ++i)
        if(i.key().rfind("rvol_", 0) == 0 || i.key().rfind("rpre_", 0) == 0 || i.key().rfind("ret_", 0) == 0) rec["f_" + i.key()] = i.value();
      rec["fetch_lag_min"] = rnd(((double)*it.fetched_ts / 1e6 - (double)t) / 60, 1);
    } else {
      rec["fetch_lag_min"] = it.fetched_ts ? J(rnd(((double)*it.fetched_ts / 1e6 - (double)t) / 60, 1)) : J();
      rec["fetched_note"] = "backfilled (fetched after the session)";
    }
    long long win = st.label_window_min * 60;
    int lab = 0, running = 0;
    J lead;
    for(auto &m : moves) {
      if(m.dir != "up") continue;
      long long f5 = *m.first5;
      if(t < f5 && f5 <= t + win) { lab = 1; lead = rnd((double)(f5 - t) / 60, 1); rec["runner_session"] = m.session; }
      else if(f5 <= t && t <= m.peak_t) running = 1;
    }
    rec["runner"] = lab;
    std::vector<long long> later;
    for(auto &m : moves) if(m.dir == "up" && *m.first5 > t) later.push_back(*m.first5);
    rec["runner_day"] = later.empty() ? 0 : 1;
    rec["runner_day_lead_min"] = later.empty() ? J() : J(rnd((double)(*std::min_element(later.begin(), later.end()) - t) / 60, 1));
    rec["already_running"] = running;
    rec["lead_to_first5_min"] = lead;
    int dump = 0;
    for(auto &m : moves) if(m.dir == "down" && t < *m.first5 && *m.first5 <= t + win) dump = 1;
    rec["dump"] = dump;
    long long end = it.session == POST ? b.end : b.close;
    J pa = path_after(bars, t, price, end);
    for(auto i = pa.begin(); i != pa.end(); ++i) rec["path_" + i.key()] = i.value();
    return rec;
  }

  std::vector<J> flag(const std::string &day, const Bounds &b, const Flag &f, const std::vector<Move> &moves) {
    const std::string &s = f.symbol;
    long long t = f.t, teff = std::max(t, b.pre);
    bool up = is_up_hot(f.rating);
    long long win = st.label_window_min * 60;
    long long t_last = f.queued ? std::max(teff + win, b.open + win) : teff + win;
    bool ran = false;
    for(auto &m : moves) if(m.dir == (up ? "up" : "down") && teff - 60 <= *m.first5 && *m.first5 <= t_last) ran = true;
    bool staged = pytrue(f.stage) && f.source == "live_requeued";
    std::string stage = staged ? ":" + nh::repr(f.stage) : "";
    J rec = J::object();
    rec["type"] = "action"; rec["kind"] = "hot"; rec["symbol"] = s; rec["time"] = t_iso(t); rec["time_et"] = et_hm(t);
    rec["source"] = f.source; rec["rating"] = f.rating; rec["rule"] = f.rule; rec["queued"] = f.queued; rec["item"] = f.item;
    rec["title"] = f.title; rec["ran"] = ran;
    rec["key"] = "action:hot:" + f.source + ":" + nh::repr(f.item) + ":" + s + stage;
    if(staged) rec["stage"] = f.stage;
    const Bars &bars = cache_->get("1Min", s, day);
    J path = !bars.empty() ? path_after(bars, teff, last_close(bars, teff), b.end) : J::object();
    rec["max_up_close"] = get(path, "up_close");
    std::vector<J> out = {rec};
    if(up && !ran && day == session_of(us_of(teff), hol_).first) {
      J fa = J::object();
      fa["type"] = "false_alarm"; fa["symbol"] = s; fa["time"] = t_iso(t); fa["source"] = f.source; fa["rating"] = f.rating;
      fa["rule"] = f.rule; fa["queued"] = f.queued; fa["title"] = f.title; fa["max_up_60"] = get(path, "up_60");
      fa["max_up_close"] = get(path, "up_close"); fa["price_bucket"] = price_bucket(!bars.empty() ? last_close(bars, teff) : J());
      fa["key"] = "false_alarm:" + f.source + ":" + nh::repr(f.item) + ":" + s + stage;
      if(staged) fa["stage"] = f.stage;
      out.push_back(fa);
    }
    return out;
  }

  J ledger_rec(const std::string &day, const std::string &s, const std::vector<J> &evs) {
    (void)day;
    struct L { long long placed = 0; double bq = 0, bc = 0, sq = 0, svv = 0; std::vector<std::string> refused; long long first = 0; };
    std::map<std::string, L> by;
    std::vector<std::string> order;
    for(auto &e : evs) {
      std::string lg = sv(e, "ledger");
      if(!by.count(lg)) { order.push_back(lg); by[lg].first = e["epoch"].get<long long>(); }
      L &x = by[lg];
      std::string ev = sv(e, "event");
      auto flt = [](const J &v) -> double {
        if(!pytrue(v)) return 0.0;
        if(v.is_string()) return std::stod(v.get<std::string>());
        return fv(v);
      };
      if(ev == "placed") x.placed++;
      else if(ev == "refused") x.refused.push_back(nh::head(e.contains("reason") ? nh::repr(e["reason"]) : "", 100));
      else if(ev == "status") {
        double q = flt(get(e, "filled_qty")), p = flt(get(e, "filled_price"));
        if(buy_coid(e)) { x.bq += q; x.bc += q * p; } else { x.sq += q; x.svv += q * p; }
      }
    }
    J lj = J::object();
    for(auto &name : order) {
      L &x = by[name];
      double q = std::min(x.bq, x.sq);
      std::set<std::string> rs(x.refused.begin(), x.refused.end());
      J ra = J::array();
      for(auto &r : rs) { if(ra.size() >= 5) break; ra.push_back(r); }
      J o = J::object();
      o["placed"] = x.placed; o["buy_qty"] = x.bq; o["buy_cost"] = x.bc; o["sell_qty"] = x.sq; o["sell_value"] = x.svv;
      o["refused"] = ra; o["first"] = et_hm(x.first);
      o["pnl_est"] = q != 0 ? J(rnd(q * (x.svv / x.sq - x.bc / x.bq), 2)) : J();
      lj[name] = o;
    }
    return J{{"type", "action"}, {"kind", "ledger"}, {"symbol", s}, {"ledgers", lj}, {"key", "action:ledger:" + s}};
  }

  J closed(const std::string &day, const std::string &prev, const Bounds &b, const Item &it, const std::string &s,
           const std::vector<Move> &moves, const std::vector<Item *> &closed_items) {
    const Bar *db = daily(s, day);
    J pc = close_in(s, prev, day);
    if(!pytrue(pc)) return J();
    double p = fv(pc);
    const Bars &bars = cache_->get("30Min", s, day);
    Bars pre = window(bars, b.pre, b.open), reg = window(bars, b.open, b.close);
    long long t = it.ti();
    const Bars &pd_bars = cache_->get("30Min", s, prev);
    J last;
    if(t >= epoch(prev, T_CLOSE)) last = last_close(pd_bars, std::min(t, epoch(prev, T_END)) + 59);
    std::optional<double> lastv;
    if(pytrue(last)) {
      const Bar *dp = daily(s, prev);
      double den = dp && pytrue(dp->c) ? dp->fc : p;
      lastv = fv(last) * p / den;
    }
    J f = fact(s);
    J pre_hi = pre.empty() ? J() : max_high(pre), pre_lo = pre.empty() ? J() : min_low(pre);
    double pre_usd = pre.empty() ? 0 : dollars(pre);
    bool run1 = false, dump1 = false;
    for(auto &m : moves) { if(m.session == PRE && m.dir == "up") run1 = true; if(m.session == PRE && m.dir == "down") dump1 = true; }
    J op = !reg.empty() ? reg[0].o : (db ? db->o : J());
    nh::Et tt = nh::et(it.ts);
    long long stories = 0;
    for(auto *j : closed_items) if(contains(subjects_of(j->doc), s)) stories++;
    std::string title = sv(it.doc, "title"), text = title + " . " + sv(it.doc, "summary");
    static const Regex OPINION(R"(motley fool|\bfool\.com|takeaways|is it time to buy|should you buy|(?:buy|sell) (?:now|before))"
                               R"(|stocks? to (?:buy|watch)|\bvs\.? |better buy|\?$|here\'s why|what to know|why .* (?:stock|shares))"
                               R"(|zacks|seeking alpha|analyst (?:says|thinks))", true);
    static const Regex ALL_CASH(R"(all-cash|per share in cash|definitive (?:merger )?agreement|to be acquired|merger agreement)"
                                R"(|agrees? to (?:acquire|be acquired)|tender offer)", true);
    static const Regex OFFERING(R"(offering|registered direct|private placement|at-the-market|\b424b|\bs-1\b|\bs-3\b|dilut)", true);
    static const Regex QUOTE_PAGE(R"(\b[A-Z]{1,6}\d{6}[CP]\d{8}\b|stock price, news, quote|options chain)", true);
    static const Regex RSPLIT(R"(reverse (?:stock )?split)", true);
    static const char *WD[7] = {"Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"};
    J rec = J::object();
    rec["type"] = "closed_item"; rec["key"] = "closed:" + nh::repr(it.doc["id"]) + ":" + s; rec["symbol"] = s; rec["item"] = it.doc["id"];
    rec["published"] = t_iso(t); rec["pub_weekday"] = WD[tt.wday]; rec["pub_hour_et"] = tt.H;
    rec["pub_slot"] = !is_trading_day(nh::ymd(tt.y, tt.m, tt.d), hol_) ? "weekend/holiday" : (tt.H >= 20 ? "evening" : "overnight");
    rec["rating"] = get(it.doc, "rating"); rec["rule"] = get(it.doc, "rating_rule"); rec["conf"] = get(it.doc, "rating_conf");
    rec["conf_cal"] = cal_get(get(it.doc, "rating_rule")); rec["source"] = get(it.doc, "api"); rec["publisher"] = get(it.doc, "publisher");
    rec["n_sources"] = get(it.doc, "apis").is_array() ? (long long)get(it.doc, "apis").size() : 0LL;
    rec["n_stories"] = stories; rec["title"] = nh::head(title, 200); rec["prev_close"] = pc; rec["price_bucket"] = price_bucket(pc);
    rec["float_shares"] = get(f, "float_shares"); rec["short_float"] = get(f, "short_float"); rec["market_cap"] = get(f, "market_cap");
    rec["prior_move_pct"] = lastv && *lastv != 0 ? J(rnd((*lastv / p - 1) * 100, 2)) : J();
    rec["opinion"] = OPINION.search(title); rec["all_cash"] = ALL_CASH.search(text); rec["offering"] = OFFERING.search(text);
    rec["reverse_split"] = RSPLIT.search(text); rec["quote_page"] = QUOTE_PAGE.search(title);
    rec["pre_high_pct"] = pytrue(pre_hi) ? J(rnd((fv(pre_hi) / p - 1) * 100, 2)) : J();
    rec["pre_low_pct"] = pytrue(pre_lo) ? J(rnd((fv(pre_lo) / p - 1) * 100, 2)) : J();
    rec["pre_dollars"] = rndj(pre_usd);
    rec["gap_pct"] = pytrue(op) ? J(rnd((fv(op) / p - 1) * 100, 2)) : J();
    rec["close_pct"] = db ? J(rnd((db->fc / p - 1) * 100, 2)) : J();
    rec["day_high_pct"] = db ? J(rnd((db->fh / p - 1) * 100, 2)) : J();
    rec["day_low_pct"] = db ? J(rnd((db->fl / p - 1) * 100, 2)) : J();
    bool pre_hi_ok = pytrue(pre_hi), pre_lo_ok = pytrue(pre_lo);
    rec["ran"] = (run1 || (pre_hi_ok && fv(pre_hi) >= p * 1.2 && pre_usd >= st.pre_min_dollars)) ? 1 : 0;
    rec["moved"] = ((pre_hi_ok && fv(pre_hi) >= p * 1.1) || (pre_lo_ok && fv(pre_lo) <= p * 0.9)) ? 1 : 0;
    rec["dumped"] = (dump1 || (pre_lo_ok && fv(pre_lo) <= p * 0.85) || (pytrue(op) && fv(op) <= p * 0.85)) ? 1 : 0;
    rec["traded_pre"] = pre.empty() ? 0 : 1;
    return rec;
  }

  std::vector<J> phrase_items(const std::string &day, const std::vector<J> &recs, const std::vector<Item *> &sess_items,
                              const std::vector<Item *> &closed_items) {
    std::unordered_map<std::string, const J *> by_key;
    for(auto &r : recs) { const J &k = get(r, "key"); if(k.is_string()) by_key[k.get<std::string>()] = &r; }
    std::vector<J> out;
    std::vector<Item *> all = sess_items;
    all.insert(all.end(), closed_items.begin(), closed_items.end());
    auto company_of = [this](const std::string &s) { return facts_.company(s); };
    for(auto *it : all) {
      J ph;
      bool have_ph = false;
      for(auto &s : subjects_of(it->doc)) {
        std::string id = nh::repr(it->doc["id"]);
        auto ni = by_key.find("news:" + id + ":" + s), ci = by_key.find("closed:" + id + ":" + s);
        const J *n = ni == by_key.end() ? nullptr : ni->second, *c = ci == by_key.end() ? nullptr : ci->second;
        if(!n && !c) continue;
        if(!have_ph) { ph = item_phrases(it->doc, company_of, symbols_of(it->doc)); have_ph = true; }
        J o = J::object();
        if(n) {
          const J &N = *n;
          o["session"] = N["session"]; o["r5"] = get(N, "path_r5"); o["r15"] = get(N, "path_r15"); o["r30"] = get(N, "path_r30");
          o["r60"] = get(N, "path_r60"); o["up_60"] = get(N, "path_up_60"); o["dn_60"] = get(N, "path_dn_60");
          o["up_close"] = get(N, "path_up_close"); o["dn_close"] = get(N, "path_dn_close"); o["lead5_min"] = get(N, "path_lead5_min");
          o["rvol_5"] = get(N, "rvol_5"); o["runner"] = N["runner"]; o["dump"] = N["dump"]; o["price_bucket"] = N["price_bucket"];
          o["f_r5"] = get(N, "f_ret_5"); o["f_rvol_5"] = get(N, "f_rvol_5");
          const Bar *dcl = daily(s, day);
          const J &np = N["price"];
          if(N["session"] == "post") {
            J dn = close_in(s, next_trading_day(day, hol_), day);
            o["r_next_close"] = pytrue(dn) && pytrue(np) ? J(rnd((fv(dn) / fv(np) - 1) * 100, 2)) : J();
          } else o["r_next_close"] = dcl && pytrue(np) ? J(rnd((dcl->fc / fv(np) - 1) * 100, 2)) : J();
        } else {
          const J &C = *c;
          auto pymax = [](const J &a, const J &b) { return fv(b) > fv(a) ? b : a; };
          auto pymin = [](const J &a, const J &b) { return fv(b) < fv(a) ? b : a; };
          o["session"] = "closed"; o["r5"] = J(); o["r15"] = J(); o["r30"] = J(); o["r60"] = J(); o["up_60"] = J(); o["dn_60"] = J();
          const J &dh = C["day_high_pct"], &ph_ = C["pre_high_pct"], &dl = C["day_low_pct"], &pl = C["pre_low_pct"];
          o["up_close"] = ph_.is_null() ? dh : (dh.is_null() ? ph_ : pymax(dh, ph_));
          o["dn_close"] = pl.is_null() ? dl : (dl.is_null() ? pl : pymin(dl, pl));
          o["lead5_min"] = J(); o["rvol_5"] = J(); o["runner"] = C["ran"]; o["dump"] = C["dumped"];
          o["price_bucket"] = C["price_bucket"]; o["r_next_close"] = C["close_pct"];
        }
        int upv = (pytrue(o["runner"]) || (!o["up_close"].is_null() && fv(o["up_close"]) >= 10)) ? 1 : 0;
        int dnv = (pytrue(o["dump"]) || (!o["dn_close"].is_null() && fv(o["dn_close"]) <= -10)) ? 1 : 0;
        J r = J::object();
        r["type"] = "phrase_item"; r["key"] = "ph:" + id + ":" + s; r["day"] = day; r["symbol"] = s; r["item"] = it->doc["id"];
        r["published"] = nh::iso(it->ts); r["rating"] = get(it->doc, "rating"); r["rule"] = get(it->doc, "rating_rule");
        r["title"] = head_j(it->doc, "title", 200); r["phrases"] = ph; r["up"] = upv; r["down"] = dnv;
        for(auto i = o.begin(); i != o.end(); ++i) r[i.key()] = i.value();
        out.push_back(r);
      }
    }
    return out;
  }

  std::string data_, out_;
  BarCache *cache_;
  nh::Facts facts_;
  nh::HotList hot_;
  SipLists sip_;
  std::set<std::string> hol_;
  double now_ = 0;
  J hot_settings_, facts_all_;
  std::vector<J> live_hot_;
  std::vector<Item> items_;
  std::string lo_, hi_;
  bool have_range_ = false;
};

}  // namespace osl

#endif
