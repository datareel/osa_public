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
// driver_news.h: the SIP run's direct news fetch in C++
// (news_source.NewsStackProvider.prefetch_news + osa_news.fetch
// fetch_symbols, direct=True): every symbol of the run the news manager
// does not cover and the run's cache lacks is asked of the news APIs
// marked sip_direct, all at once, within a 30 s budget (per-symbol APIs:
// the first 30 symbols, fewer when their rate limit allows fewer in the
// budget). The items go into the news database (osan::Store, as the
// manager writes it) and each symbol's answer into the SIP disk cache as
// news_stack/<SYM>.json ({"fetched", "symbol", "value"}; the Python dev
// version writes the same record as a .pkl), which osa_sip_inputs joins
// with the stored news (cached_news reads both).
// ----------------------------------------------------------- //
#ifndef OSA_SIP_DRIVER_NEWS_H
#define OSA_SIP_DRIVER_NEWS_H

#include <unistd.h>

#include <atomic>
#include <chrono>
#include <condition_variable>
#include <memory>
#include <mutex>
#include <thread>

#include "news_apis.h"
#include "news_store.h"

namespace sipdriver {

inline const double DIRECT_BUDGET_SEC = 30;
inline const int DIRECT_PER_SYMBOL = 30;

struct NewsFetchResult {
  int asked = 0, items = 0, stored_new = 0, stored_merged = 0;
  std::vector<std::string> lines;               // "<api> <items>" per API that answered
  std::map<std::string, std::string> failed;    // api -> error
  double seconds = 0;
};

// datacache._safe
inline std::string cache_safe_name(const std::string &s) {
  std::string o;
  for(char c : s) o += (std::isalnum((unsigned char)c) || c == '.' || c == '_' || c == '^' || c == '=' || c == '-') ? c : '_';
  return o;
}

// NewsStackProvider.cached: the entry's fetched time when it is fresh (0 <= now - fetched < 15 min), the .json (C++)
// or the .pkl (Python dev) record, whichever is newer
inline bool news_cache_fresh(const std::string &cache_dir, const std::string &sym, double now) {
  double best = -1;
  bool ok;
  std::string base = cache_dir + "/news_stack/" + cache_safe_name(sym);
  std::string text = slurp_file(base + ".json", ok);
  if(ok) {
    try {
      ojson r = ojson::parse(text);
      if(r.is_object() && r.contains("fetched") && r["fetched"].is_number()) best = r["fetched"].get<double>();
    } catch(...) {}
  }
  std::string bytes = slurp_file(base + ".pkl", ok);
  if(ok) {
    ojson r;
    std::string err;
    if(sipinputs::read_pickle(bytes, r, err) && r.is_object() && r.contains("fetched") && r["fetched"].is_number())
      best = std::max(best, r["fetched"].get<double>());
  }
  return best >= 0 && now - best >= 0 && now - best < 15 * 60;
}

inline void news_cache_put(const std::string &cache_dir, const std::string &sym, const std::vector<ojson> &items, double fetched) {
  std::string dir = cache_dir + "/news_stack";
  std::error_code ec;
  std::filesystem::create_directories(dir, ec);
  ojson rec = ojson::object();
  rec["fetched"] = fetched;
  rec["symbol"] = sym;
  ojson v = ojson::array();
  for(auto &i : items) v.push_back(i);
  rec["value"] = v;
  std::string path = dir + "/" + cache_safe_name(sym) + ".json";
  std::string tmp = dir + "/." + cache_safe_name(sym) + ".json." + std::to_string(getpid()) + ".tmp";
  std::ofstream f(tmp, std::ios::binary);
  if(!f) return;
  f << rec.dump();
  f.close();
  if(!f || rename(tmp.c_str(), path.c_str()) != 0) unlink(tmp.c_str());
}

// fetch_symbols(symbols, store=..., direct=True, budget_sec=30, per_symbol_limit=30): {symbol: [items]}
inline std::map<std::string, std::vector<ojson>> fetch_direct(const std::vector<std::string> &symbols_in, const std::string &data,
                                                             NewsFetchResult &res, double budget = DIRECT_BUDGET_SEC) {
  auto t0 = std::chrono::steady_clock::now();
  std::vector<std::string> symbols;
  std::set<std::string> seen;
  for(auto &s : symbols_in) { std::string u = upper(s); if(!u.empty() && seen.insert(u).second) symbols.push_back(u); }
  std::map<std::string, std::vector<ojson>> out;
  for(auto &s : symbols) out[s] = {};
  res.asked = (int)symbols.size();
  // usable_apis(direct=True): available, not market wide, sip_direct, google only when named
  struct Job {
    std::shared_ptr<osan::NewsApi> api;
    std::vector<std::string> asked;
    osan::ApiResult result;
    std::string error;
    std::atomic<bool> done{false};
  };
  std::vector<std::shared_ptr<Job>> jobs;
  for(auto &name : osan::news_api_names()) {
    if(name == "google") continue;
    std::shared_ptr<osan::NewsApi> api;
    try { api = std::shared_ptr<osan::NewsApi>(osan::make_api(name, data).release()); } catch(...) { continue; }
    if(!api || !api->available().empty() || api->kind == "market_wide") continue;
    if(!api->setting_bool("sip_direct", false)) continue;
    auto job = std::make_shared<Job>();
    job->api = api;
    job->asked = symbols;
    if(api->kind == "per_symbol") {
      size_t limit = (size_t)DIRECT_PER_SYMBOL;
      double rate = api->setting_num("rate_per_min", 0);
      if(budget > 0 && rate > 0) limit = std::min(limit, (size_t)std::max(1, (int)(budget * rate / 60.0 * 0.8)));
      if(job->asked.size() > limit) job->asked.resize(limit);
    }
    jobs.push_back(job);
  }
  struct Sync { std::mutex mu; std::condition_variable cv; int finished = 0; };
  auto sync = std::make_shared<Sync>();          // shared with the threads: a thread left behind outlives this call
  for(auto &job : jobs) {
    std::thread([job, sync]() {
      try { job->result = job->api->fetch(job->asked, 0); }
      catch(const std::exception &e) { job->error = osan::py_error_type(e) + ": " + job->api->redact_text(osan::py_error_text(e)); }
      catch(...) { job->error = "unknown error"; }
      std::lock_guard<std::mutex> g(sync->mu);
      job->done = true;
      sync->finished++;
      sync->cv.notify_all();
    }).detach();
  }
  std::set<Job *> done_jobs;
  {
    std::unique_lock<std::mutex> lk(sync->mu);
    sync->cv.wait_until(lk, t0 + std::chrono::milliseconds((long)(budget * 1000)), [&]() { return sync->finished == (int)jobs.size(); });
    for(auto &job : jobs) if(job->done) done_jobs.insert(job.get());   // read under the lock: a late finisher is left behind
  }
  // the threads still running are left behind (their items are not used; the process exits after the run)
  std::vector<ojson> all;
  for(auto &job : jobs) {
    if(!done_jobs.count(job.get())) {
      job->api->cancel = true;
      res.failed[job->api->name] = "still running after " + std::to_string((int)budget) + "s: left behind";
      continue;
    }
    if(!job->error.empty()) { res.failed[job->api->name] = job->error; continue; }
    res.lines.push_back(job->api->name + " " + std::to_string(job->result.items.size()));
    for(auto &i : job->result.items) all.push_back(i);
  }
  for(auto &item : all)
    if(item.contains("symbols") && item["symbols"].is_array())
      for(auto &s : item["symbols"])
        if(s.is_string() && out.count(s.get<std::string>())) out[s.get<std::string>()].push_back(item);
  res.items = (int)all.size();
  if(!all.empty()) {
    try {
      osan::Store store(osan::news_root(data));
      osan::AddStats st = store.add(all);
      res.stored_new = st.new_items;
      res.stored_merged = st.merged;
    } catch(const std::exception &e) {
      res.failed["store"] = e.what();
    }
  }
  res.seconds = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
  return out;
}

}  // namespace sipdriver

#endif
