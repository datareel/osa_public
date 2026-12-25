// SPDX-License-Identifier: GPL-3.0-or-later
#include "news_service.h"
#include "news_stream.h"

#include <chrono>

#include <algorithm>
#include <memory>

#include "calendar.h"
#include "feeds_registry.h"
#include "news_alert.h"

namespace osa::news {

std::vector<std::string> load_watch(const std::string &path) {
  J j;
  std::vector<std::pair<int, std::string>> v;
  if(read_json(path, j) && j.is_object() && j.contains("symbols") && j["symbols"].is_object())
    for(auto it = j["symbols"].begin(); it != j["symbols"].end(); ++it) {
      int tier = it.value().is_object() && it.value().contains("tier") && it.value()["tier"].is_number() ? it.value()["tier"].get<int>() : 9;
      v.push_back({tier, it.key()});
    }
  std::sort(v.begin(), v.end());
  std::vector<std::string> out;
  for(auto &p : v) out.push_back(p.second);
  return out;
}

static void roll_day(SourceStatus &st, Ts now) {
  std::string d = et_day(now);
  if(st.day == d) return;
  st.day = d;
  st.polls_today = st.errors_today = st.items_today = st.new_today = st.requests_today = 0;
}

// the start of the source's polling window (settings.day_from_min, US Eastern) on the day after now's
static Ts next_day_start(const SourceSettings &s, Ts now) {
  cal::Date d = cal::to_et(now).date;
  return cal::from_et(cal::civil_from_days(cal::days_from_civil(d) + 1), s.day_from_min);
}

// a 401 / 403: the rest. Flat auth_rest_sec, or (auth_rest_cap_sec > 0) doubled per refusal in a row up to the cap
static int auth_rest(const SourceSettings &s, int failures) {
  if(s.auth_rest_cap_sec <= 0) return s.auth_rest_sec;
  long r = static_cast<long>(s.auth_rest_sec) << std::min(std::max(failures, 1) - 1, 16);
  return static_cast<int>(std::min<long>(r, std::max(s.auth_rest_cap_sec, s.auth_rest_sec)));
}

// one answer: its items into items, the label's block set or cleared
static void one_response(const NewsSource &src, SourceStatus &st, const Request &req, const Response &resp, Ts now,
                         std::vector<Item> &items, PollReport &rep) {
  rep.requests++;
  if(src.settings.max_requests_per_day > 0) st.requests_today++;
  st.last_http = resp.status;
  auto label_failed = [&](const std::string &why) {   // A274
    st.label_fails[req.label]++;
    st.label_error[req.label] = why;
  };
  if(resp.status == 200) {
    ParseResult p = src.parse(req, resp.body, now);
    if(!p.ok) {
      rep.failed++;
      rep.error = p.error;
      label_failed(p.error);
      return;
    }
    rep.ok++;
    st.blocked.erase(req.label);
    st.label_fails.erase(req.label);
    st.label_error.erase(req.label);
    for(auto &i : p.items) items.push_back(std::move(i));
    return;
  }
  rep.failed++;
  if(src.settings.quota_status > 0 && resp.status == src.settings.quota_status) {   // the plan's day is used up
    rep.quota = true;
    if(src.settings.max_requests_per_day > 0) st.requests_today = std::max<long>(st.requests_today, src.settings.max_requests_per_day);
    st.quota_day = et_day(now);
    rep.error = "HTTP " + std::to_string(resp.status) + " from " + req.label + ": the plan's daily quota is used up, no request until " +
                cal::et_iso(next_day_start(src.settings, now));
    return;
  }
  if(blocking_status(resp.status)) {
    LabelBlock &b = st.blocked[req.label];
    b.failures++;
    b.http = resp.status;
    int wait = backoff_sec(b.failures, src.settings.backoff_base_sec, src.settings.backoff_cap_sec);
    bool auth = auth_status(resp.status) && src.settings.auth_rest_sec > 0;
    if(auth) wait = std::max(wait, auth_rest(src.settings, b.failures));   // the key refused: one try a rest, not every cycle (A247)
    b.until = now + wait;
    rep.error = "HTTP " + std::to_string(resp.status) + " from " + req.label + ": " + (auth ? "key refused, resting " : "blocked ") +
                std::to_string(wait) + " s";
    if(resp.rate_limited) rep.error += " (" + resp.error + ")";   // the shared rate limiter's block (data/rate_limit.h)
    label_failed(rep.error);
    return;
  }
  rep.error = resp.status ? "HTTP " + std::to_string(resp.status) + " from " + req.label : (resp.error.empty() ? "no answer" : resp.error);
  label_failed(rep.error);
}

// the poll's end: the items stored, the status written
static void finish(const NewsSource &src, SourceStatus &st, const std::vector<Item> &items, Store &store, const std::string &prod_data,
                   Ts now, bool all_blocked, Ts unblock, PollReport &rep) {
  rep.items = static_cast<int>(items.size());
  rep.added = store.add(items, now);
  if(!rep.added.ok) {   // a store that cannot be written is a failed poll, never a success
    rep.ok = 0;
    rep.error = "store: " + rep.added.error;
  }
  st.last_try = now;
  st.polls_today++;
  if(rep.ok > 0) {
    st.last_success = now;
    st.failures_in_row = 0;
    st.last_items = rep.items;
    st.items_today += rep.items;
    if(rep.items > 0) st.last_items_at = now;
    st.last_new = rep.added.new_items;
    st.new_today += rep.added.new_items;
    if(rep.added.new_items > 0) st.last_new_at = now;
    if(rep.failed > 0) {
      st.last_error = rep.error;
      st.last_error_at = now;
    }
  } else if(rep.quota) {   // the plan's quota: an answer (the key works), not a failure; told once (one WARN)
    st.errors_today++;
    st.last_error = rep.error;
    st.last_error_at = now;
    raise_alert(prod_data, now, "news_quota_" + src.name(), "warning",
                "news source " + src.name() + ": " + rep.error + " (" + std::to_string(st.requests_today) + " asked today)", 1);
  } else {
    st.failures_in_row++;
    st.errors_today++;
    st.last_error = rep.error.empty() ? "every request failed" : rep.error;
    st.last_error_at = now;
  }
  st.next_try = now + (src.settings.slow_poll_sec > 0 && cal::session_at(now) == cal::Session::Closed ? src.settings.slow_poll_sec : src.settings.poll_sec);
  if(all_blocked && unblock > st.next_try) st.next_try = unblock;
  if(rep.quota) st.next_try = std::max(st.next_try, next_day_start(src.settings, now));
  std::string why;
  if(!save_status(prod_data, st, &why) && rep.error.empty()) rep.error = why;
}

PollReport poll_source(NewsSource &src, Fetcher &f, Store &store, const std::string &prod_data, const std::vector<std::string> &watch,
                       Ts now) {
  PollReport rep;
  rep.source = src.name();
  SourceStatus st = load_status(prod_data, src.name());
  roll_day(st, now);
  if(st.next_try > now) {
    rep.skipped = "not due until " + cal::et_iso(st.next_try);
    return rep;
  }
  const int from = src.settings.day_from_min, to = src.settings.day_to_min;
  if(from > 0 || to < 1440) {   // outside the source's hours: the next try at the window's next start ("not due")
    cal::EtTime et = cal::to_et(now);
    if(et.minute < from || et.minute >= to) {
      st.next_try = et.minute < from ? cal::from_et(et.date, from) : next_day_start(src.settings, now);
      save_status(prod_data, st);
      rep.skipped = "not due until " + cal::et_iso(st.next_try) + " (polled " + cal::hhmm(from) + "-" + cal::hhmm(to) + " only)";
      return rep;
    }
  }
  const int budget = src.settings.max_requests_per_day;   // A477: spent, nothing is asked until the next day
  if(budget > 0 && st.requests_today >= budget) {
    rep.skipped = "the day's " + std::to_string(budget) + " requests are used";
    return rep;
  }
  std::vector<std::string> symbols;
  size_t rot_start = 0;
  if(src.kind() != SourceKind::MarketWide) {
    if(watch.empty()) {
      rep.skipped = "no symbols to ask about (empty watch list)";
      return rep;
    }
    size_t n = src.settings.max_symbols > 0 ? std::min(watch.size(), static_cast<size_t>(src.settings.max_symbols)) : watch.size();
    size_t start = src.settings.rotate_symbols ? static_cast<size_t>(st.symbol_offset) % watch.size() : 0;
    for(size_t k = 0; k < n; k++) symbols.push_back(watch[(start + k) % watch.size()]);
    st.symbol_offset = static_cast<int>((start + n) % watch.size());
    rot_start = start;
  }
  std::vector<Request> reqs = src.requests(symbols, now - static_cast<Ts>(src.settings.lookback_hours) * 3600, now);
  std::vector<Item> items;
  rep.ran = true;
  Ts unblock = 0;
  const double started = f.clock_sec();
  size_t done = 0, asked_symbols = 0;
  for(auto req : reqs) {
    if(src.settings.request_timeout_sec > 0 && (req.timeout_sec == 0 || req.timeout_sec > src.settings.request_timeout_sec))
      req.timeout_sec = src.settings.request_timeout_sec;
    if(budget > 0 && st.requests_today >= budget) {
      rep.cut = "the day's " + std::to_string(budget) + " requests are used";
      break;
    }
    double spent = f.clock_sec() - started;
    if(src.settings.poll_budget_sec > 0 && spent >= src.settings.poll_budget_sec) {   // the planned stop (A247)
      rep.cut = "budget " + std::to_string(src.settings.poll_budget_sec) + " s: asked " + std::to_string(done) + " of " +
                std::to_string(reqs.size()) + " requests";
      break;
    }
    if(src.settings.poll_deadline_sec > 0 && spent >= src.settings.poll_deadline_sec) {   // a hang never holds a cycle
      std::string cut = "poll deadline " + std::to_string(src.settings.poll_deadline_sec) + " s reached after " +
                        std::to_string(done) + " of " + std::to_string(reqs.size()) + " requests";
      if(rep.error.empty() || rep.ok == 0) rep.error = rep.error.empty() ? cut : cut + "; " + rep.error;
      break;
    }
    // the Finviz budget fix: a request never runs past the budget. Under 3 s left it is not sent (the planned stop);
    // otherwise its timeout is cut to the time left, so a slow answer cannot hold the run into the next minute
    if(src.settings.poll_budget_sec > 0) {
      double left = src.settings.poll_budget_sec - spent;
      if(left < 3) {
        rep.cut = "budget " + std::to_string(src.settings.poll_budget_sec) + " s: asked " + std::to_string(done) + " of " +
                  std::to_string(reqs.size()) + " requests";
        break;
      }
      int cap = static_cast<int>(left);
      if(req.timeout_sec == 0 || req.timeout_sec > cap) req.timeout_sec = cap;
    }
    done++;
    asked_symbols += req.symbols.size();
    auto b = st.blocked.find(req.label);
    if(b != st.blocked.end() && b->second.until > now) {   // resting after a 401 / 403 / 429 / 5xx: no request
      rep.blocked++;
      unblock = unblock == 0 ? b->second.until : std::min(unblock, b->second.until);
      continue;
    }
    if(src.settings.rate_per_min > 0) f.pace(req, src.settings.rate_per_min);
    Response resp = f.get(req);
    one_response(src, st, req, resp, now, items, rep);
    if(rep.quota) break;   // the day is used up: nothing more is asked
    // A254: the next pages of a full answer (the old OSA's Alpaca read 2), inside the same budget
    Request page = req, next;
    for(int pg = 1; pg < src.settings.pages && resp.status == 200 && src.next_page(page, resp.body, next); pg++) {
      if(src.settings.poll_budget_sec > 0) {   // the same cut and cap for a next page
        double left = src.settings.poll_budget_sec - (f.clock_sec() - started);
        if(left < 3) break;
        int cap = static_cast<int>(left);
        if(next.timeout_sec == 0 || next.timeout_sec > cap) next.timeout_sec = cap;
      }
      if(src.settings.rate_per_min > 0) f.pace(next, src.settings.rate_per_min);
      resp = f.get(next);
      one_response(src, st, next, resp, now, items, rep);
      page = next;
    }
  }
  rep.secs = f.clock_sec() - started;
  // a poll cut short (budget or deadline): the next poll starts at the first symbol not asked, so the whole watch list
  // is still walked, only over more polls (A247)
  if(done < reqs.size() && src.kind() != SourceKind::MarketWide && src.settings.rotate_symbols && !watch.empty())
    st.symbol_offset = static_cast<int>((rot_start + asked_symbols) % watch.size());
  bool all_blocked = rep.ok == 0;
  for(const auto &kv : st.blocked)
    if(kv.second.until > now) unblock = unblock == 0 ? kv.second.until : std::min(unblock, kv.second.until);
  if(rep.requests == 0 && rep.blocked > 0) {   // nothing asked: every label rests; the next try at the first unblock
    rep.ran = false;
    rep.skipped = "every request label is blocked until " + cal::et_iso(unblock);
    st.next_try = unblock;
    save_status(prod_data, st);
    return rep;
  }
  finish(src, st, items, store, prod_data, now, all_blocked, unblock, rep);
  return rep;
}

PollReport apply_response(NewsSource &src, const Request &req, const Response &resp, Store &store, const std::string &prod_data, Ts now) {
  PollReport rep;
  rep.source = src.name();
  rep.ran = true;
  SourceStatus st = load_status(prod_data, src.name());
  roll_day(st, now);
  std::vector<Item> items;
  one_response(src, st, req, resp, now, items, rep);
  Ts unblock = 0;
  for(const auto &kv : st.blocked)
    if(kv.second.until > now) unblock = unblock == 0 ? kv.second.until : std::min(unblock, kv.second.until);
  finish(src, st, items, store, prod_data, now, rep.ok == 0, unblock, rep);
  return rep;
}

static std::string news_session_name(cal::Session s) {
  return s == cal::Session::Pre ? "pre-market" : s == cal::Session::Regular ? "market hours" : s == cal::Session::Post ? "after hours" : "closed";
}

StaleReport check_staleness(const std::string &prod_data, const std::vector<std::string> &enabled, Ts now, const StaleSettings &s) {
  StaleReport r;
  cal::Session sess = cal::session_at(now);
  r.market_hours = sess == cal::Session::Regular;
  // A275 (H16): the checks run 04:00-20:00 on a trading day (pre, regular and post), not in the regular session only:
  // news that stopped at 04:00 without an error was not told before 09:30, nor after 16:00
  const bool active = sess != cal::Session::Closed;
  J sources = J::object();
  for(const auto &name : enabled) {
    auto src = make_source(name);
    SourceSettings email_set;   // the e-mail reader is no NewsSource (its own IMAP session): the default limits (A248)
    if(!src && name != "email") continue;
    const SourceSettings &set = src ? src->settings : email_set;
    SourceStatus st = load_status(prod_data, name);
    r.last_success_any = std::max(r.last_success_any, st.last_success);
    r.last_new_any = std::max(r.last_new_any, st.last_new_at);
    bool stale = active && now - st.last_success > static_cast<Ts>(set.stale_min) * 60;
    bool failing = st.failures_in_row >= set.alert_after_failures;
    std::string why;
    // A key refused (a 401 / 403 block on a feed, kept until a good answer) and the plan's quota used up today are each
    // told once a day by their own alert (news_key_refused_<source>, news_quota_<source>); the stale / failing alerts
    // that say the same thing again every check are not raised for them (the rows below still list them)
    // only the source as a whole failing (alert_after_failures polls in a row): a refused feed while another feed
    // answers is told as a failing feed below (A274), not quieted
    int refused_http = 0;
    if(st.failures_in_row >= set.alert_after_failures)
      for(const auto &kv : st.blocked)
        if(auth_status(kv.second.http)) refused_http = kv.second.http;
    const bool quota_today = !st.quota_day.empty() && st.quota_day == et_day(now);
    const bool quiet = refused_http != 0 || quota_today;
    if(refused_http && active) {
      std::string f = "the key is refused (HTTP " + std::to_string(refused_http) + ") since " +
                      (st.last_success ? "the last answer " + cal::et_iso(st.last_success) : std::string("its first poll")) + ": " +
                      std::to_string(st.failures_in_row) + " failed polls in a row; tried again after a longer rest each time";
      why = f;
      if(raise_alert(prod_data, now, "news_key_refused_" + name, "warning", "news source " + name + ": " + f, 1)) r.alerts_written++;
    }
    if(quota_today) why += (why.empty() ? "" : "; ") + std::string("the plan's daily quota is used up: ") + st.last_error;
    if(quiet) {
      if(!why.empty()) r.problems[name] = why;
      sources[name] = J{{"stale", stale},     {"failing", failing},         {"key_refused", refused_http != 0}, {"quota_today", quota_today},
                        {"last_success", st.last_success}, {"last_new_at", st.last_new_at}, {"failures_in_row", st.failures_in_row},
                        {"last_error", st.last_error}, {"next_try", st.next_try}, {"feeds_failing", J::object()}};
      continue;
    }
    if(stale) {
      why = st.last_success ? "no answer since " + cal::et_iso(st.last_success) : "no answer yet";
      if(raise_alert(prod_data, now, "news_stale_" + name, "warning", "news source " + name + ": " + why + " (" + news_session_name(sess) + ")", s.daily_cap))
        r.alerts_written++;
    }
    if(failing && sess != cal::Session::Closed) {
      std::string f = std::to_string(st.failures_in_row) + " failed polls in a row: " + st.last_error;
      why += (why.empty() ? "" : "; ") + f;
      if(raise_alert(prod_data, now, "news_failing_" + name, "warning", "news source " + name + ": " + f, s.daily_cap)) r.alerts_written++;
    }
    // A274 (H15): a feed of the source failing while another answers (the source's own count stays 0)
    J feeds = J::object();
    for(const auto &kv : st.label_fails) {
      if(kv.second < set.alert_after_failures) continue;
      std::string e = st.label_error.count(kv.first) ? st.label_error.at(kv.first) : std::string();
      std::string f = kv.first + ": " + std::to_string(kv.second) + " failed in a row: " + e;
      feeds[kv.first] = J{{"in_row", kv.second}, {"error", e}};
      if(!active) continue;   // told 04:00-20:00 on a trading day, as the source's own failures
      why += (why.empty() ? "" : "; ") + f;
      if(raise_alert(prod_data, now, "news_feed_failing_" + name + ":" + kv.first, "warning", "news source " + name + ", feed " + f, s.daily_cap))
        r.alerts_written++;
    }
    if(!why.empty()) r.problems[name] = why;
    sources[name] = J{{"stale", stale},
                      {"failing", failing},
                      {"last_success", st.last_success},
                      {"last_new_at", st.last_new_at},
                      {"failures_in_row", st.failures_in_row},
                      {"last_error", st.last_error},
                      {"next_try", st.next_try},
                      {"feeds_failing", feeds}};
  }
  Ts lim = static_cast<Ts>(s.overall_stale_min) * 60;
  if(enabled.empty()) {
    r.stale = true;
    r.reason = "no news source is enabled";
  } else if(r.last_success_any == 0 || now - r.last_success_any > lim) {
    r.stale = true;
    r.reason = "no news source answered in " + std::to_string(s.overall_stale_min) + " min";
  } else if(active && now - r.last_new_any > (r.market_hours ? lim : 3 * lim)) {   // A275: news is sparser outside the session
    r.stale = true;
    int m = r.market_hours ? s.overall_stale_min : 3 * s.overall_stale_min;
    r.reason = "no new item from any source in " + std::to_string(m) + " min (" + news_session_name(sess) + ")";
  }
  if(r.stale && active && raise_alert(prod_data, now, "news_stale_all", "error", "news is stale: " + r.reason, s.daily_cap))
    r.alerts_written++;
  J out = {{"time", now},           {"time_et", cal::et_iso(now)},          {"market_hours", r.market_hours},
           {"stale", r.stale},      {"reason", r.reason},                    {"last_new_any", r.last_new_any},
           {"last_success_any", r.last_success_any}, {"sources", sources}};
  atomic_write(prod_data + "/news/status.json", out.dump(1) + "\n");
  return r;
}

bool load_recorded(const std::string &dir, std::vector<Recorded> &out, std::string *why) {
  out.clear();
  int bad = 0;
  auto lines = read_jsonl(dir + "/index.jsonl", &bad);
  if(lines.empty()) {
    if(why) *why = "no records in " + dir + "/index.jsonl";
    return false;
  }
  for(const auto &j : lines) {
    Recorded r;
    r.t = j.value("t", Ts(0));
    r.source = j.value("source", "");
    r.label = j.value("label", "");
    if(j.contains("symbols") && j["symbols"].is_array())
      for(const auto &s : j["symbols"])
        if(s.is_string()) r.symbols.push_back(s.get<std::string>());
    r.status = j.value("status", 200);
    r.error = j.value("error", "");
    std::string body = j.value("body", "");
    if(!body.empty() && !read_text(dir + "/" + body, r.body)) {
      if(why) *why = "cannot read " + dir + "/" + body;
      return false;
    }
    out.push_back(std::move(r));
  }
  std::stable_sort(out.begin(), out.end(), [](const Recorded &a, const Recorded &b) { return a.t < b.t; });
  if(bad && why) *why = std::to_string(bad) + " bad index lines skipped";
  return true;
}

ReplaySummary replay(const std::vector<Recorded> &rec, const std::string &prod_data, const std::vector<std::string> &enabled,
                     int check_every_sec) {
  ReplaySummary sum;
  Store store(prod_data, 3650);   // a replay keeps every recorded day, however old the simulated clock makes it
  std::map<std::string, std::unique_ptr<NewsSource>> srcs;
  Ts next_check = 0;
  for(const auto &r : rec) {
    if(check_every_sec > 0) {
      if(next_check == 0) next_check = (r.t / check_every_sec + 1) * check_every_sec;
      while(next_check <= r.t) {
        sum.alerts += check_staleness(prod_data, enabled, next_check).alerts_written;
        next_check += check_every_sec;
      }
    }
    auto &src = srcs[r.source];
    if(!src) {
      src = make_source(r.source);
      if(!src) {
        sum.failures++;
        continue;
      }
      src->set_data_root(prod_data);
    }
    Ts since = r.t - static_cast<Ts>(src->settings.lookback_hours) * 3600;
    std::vector<Request> reqs = src->requests(r.symbols.empty() ? std::vector<std::string>{"SPY"} : r.symbols, since, r.t);
    Request req = reqs.empty() ? Request() : reqs[0];
    for(const auto &q : reqs)
      if(!r.label.empty() && q.label == r.label) req = q;
    if(!r.label.empty()) req.label = r.label;
    req.symbols = r.symbols;
    req.since = since;
    PollReport p = apply_response(*src, req, Response{r.status, r.body, r.error}, store, prod_data, r.t);
    sum.responses++;
    sum.new_items += p.added.new_items;
    sum.merged += p.added.merged;
    sum.duplicates += p.added.duplicates + p.added.sid_duplicates;
    if(p.ok == 0) sum.failures++;
    sum.new_by_source[r.source] += p.added.new_items;
  }
  if(check_every_sec > 0 && !rec.empty()) sum.alerts += check_staleness(prod_data, enabled, rec.back().t).alerts_written;
  return sum;
}

std::vector<std::string> enabled_sources(const std::string &jobs_json) {
  J j;
  std::vector<std::string> out;
  if(!read_json(jobs_json, j) || !j.contains("jobs") || !j["jobs"].is_array()) return out;
  for(const auto &job : j["jobs"]) {
    std::string n = job.value("name", "");
    if(n.rfind("news_source_", 0) == 0 && job.value("enabled", false)) out.push_back(n.substr(12));
  }
  return out;
}

bool job_enabled(const std::string &jobs_json, const std::string &name) {
  J j;
  if(!read_json(jobs_json, j) || !j.contains("jobs") || !j["jobs"].is_array()) return false;
  for(const auto &job : j["jobs"])
    if(job.value("name", "") == name) return job.value("enabled", false);
  return false;
}

// one chain attempt: a poll of src (an answer, or not due with a good last poll, is an answer)
static data::Attempt attempt_source(NewsSource &src, Fetcher &f, Store &store, const std::string &prod_data,
                                    const std::vector<std::string> &watch, Ts now, std::vector<PollReport> &polls) {
  data::Attempt a;
  PollReport r = poll_source(src, f, store, prod_data, watch, now);
  polls.push_back(r);
  if(r.ran) {
    a.ok = r.ok > 0 || r.quota;   // the quota answer is an answer (the key works); news_quota_<source> told it
    if(!a.ok) a.error = r.error.empty() ? "every request failed" : r.error;
    return a;
  }
  SourceStatus st = load_status(prod_data, src.name());
  a.ok = st.last_success > 0 && st.failures_in_row == 0 && r.skipped.rfind("not due", 0) == 0;
  if(!a.ok) a.error = r.skipped.empty() ? st.last_error : r.skipped + (st.last_error.empty() ? "" : " (" + st.last_error + ")");
  return a;
}

// A484: the live stream carries every story of this source (news_stream.h): nothing is asked, and the source's status
// says it answered (the staleness check reads it). The first poll without the stream is due at once.
static bool rest_on_stream(const std::string &prod_data, Ts now, std::vector<PollReport> &polls) {
  Ts last_item = 0;
  if(!stream_covers(prod_data, now, &last_item)) return false;
  SourceStatus st = load_status(prod_data, "alpaca");
  roll_day(st, now);
  st.last_success = now;
  st.last_items_at = std::max(st.last_items_at, last_item);
  st.last_new_at = std::max(st.last_new_at, last_item);
  st.failures_in_row = 0;
  st.label_fails.clear();
  st.label_error.clear();
  st.next_try = now;
  PollReport r;
  r.source = "alpaca";
  r.skipped = "the live stream carries it";
  save_status(prod_data, st, &r.error);
  polls.push_back(r);
  return true;
}

ChainPoll poll_chain(data::ProviderChain &chain, Fetcher &f, Store &store, const std::string &prod_data,
                     const std::vector<std::string> &watch, Ts now) {
  ChainPoll out;
  int cap = chain.config().probe_cap_sec;
  out.cycle = chain.run(now, [&](const data::ProviderSpec &p) {
    auto src = make_source(p.name);
    if(!src) return data::Attempt{false, "no news source named " + p.name};
    src->set_data_root(prod_data);
    src->settings.backoff_cap_sec = std::min(src->settings.backoff_cap_sec, cap);
    if(p.name == "alpaca" && rest_on_stream(prod_data, now, out.polls)) return data::Attempt{true, ""};
    return attempt_source(*src, f, store, prod_data, watch, now, out.polls);
  });
  return out;
}

ChainPoll poll_supplement(NewsSource &src, Fetcher &f, Store &store, const std::string &prod_data,
                          const std::vector<std::string> &watch, Ts now) {
  data::ChainConfig c;
  c.service = "news_" + src.name();
  c.description = "news supplement " + src.name();
  c.chain.push_back(data::ProviderSpec{src.name(), src.title(), false, ""});
  c.probe_sec = std::max(10, src.settings.backoff_base_sec);
  c.probe_cap_sec = std::max(c.probe_sec, src.settings.backoff_cap_sec);
  // a free supplement not answering (a free company news site's HTTP 429, a wire's 403) is a WARN, not a phone FAIL, as in
  // the old OSA (it alerted a news feed only when it failed every poll of a day); the halts feed stays a FAIL (A114)
  c.down_level = src.name() == "nasdaq_halts" ? "error" : "warn";
  data::ProviderChain chain(c, prod_data);
  ChainPoll out;
  out.cycle = chain.run(now, [&](const data::ProviderSpec &) { return attempt_source(src, f, store, prod_data, watch, now, out.polls); });
  return out;
}

ChainPoll poll_supplement_repeat(NewsSource &src, Fetcher &f, Store &store, const std::string &prod_data,
                                 const std::vector<std::string> &watch, int budget_sec, const std::function<Ts()> &clock,
                                 const std::function<void(int)> &sleep_for) {
  Ts start = clock();
  ChainPoll out = poll_supplement(src, f, store, prod_data, watch, start);
  while(budget_sec > 0) {
    Ts next = load_status(prod_data, src.name()).next_try;
    Ts now = clock();
    if(next <= now) next = now + 1;   // never a tight loop
    if(next - start > budget_sec) break;
    sleep_for(static_cast<int>(next - now));
    ChainPoll more = poll_supplement(src, f, store, prod_data, watch, clock());
    out.cycle = more.cycle;
    out.polls.insert(out.polls.end(), more.polls.begin(), more.polls.end());
  }
  return out;
}

int repeat_budget_sec(const NewsSource &src) { return src.settings.poll_sec < 60 ? 40 : 0; }

std::vector<std::string> watched_sources(const std::string &jobs_json, const data::ChainConfig &news, const std::string &prod_data) {
  std::vector<std::string> on = enabled_sources(jobs_json), out;
  data::FeedsRegistry reg = data::feeds_now(prod_data);   // a source disabled in etc/feeds.json is not watched (not stale)
  // the e-mail reader (job news_source_email): watched like a supplement, from its status file (A248)
  if(std::find(on.begin(), on.end(), "email") != on.end() && reg.enabled("news", "email")) out.push_back("email");
  for(const auto &s : news.supplements)
    if(std::find(on.begin(), on.end(), s) != on.end() && reg.enabled("news", s)) out.push_back(s);
  if(job_enabled(jobs_json, "news_chain") && news.poll_all()) {   // every enabled paid chain source is polled each cycle
    for(const auto &p : news.chain)
      if(p.paid && reg.enabled("news", p.name)) out.push_back(p.name);
    J st;   // a free backup only while the chain is on it (a backup not asked while a paid source answers is not stale)
    if(read_json(data::service_status_path(prod_data, "news"), st) && st.is_object()) {
      std::string cur = st.value("provider", "");
      const data::ProviderSpec *c = news.find(cur);
      if(c && !c->paid && reg.enabled("news", cur)) out.push_back(cur);
    }
  } else if(job_enabled(jobs_json, "news_chain")) {
    J st;
    std::string cur;
    if(read_json(data::service_status_path(prod_data, "news"), st) && st.is_object()) cur = st.value("provider", "");
    if(cur.empty())
      for(const auto &p : news.chain)
        if(reg.enabled("news", p.name)) {
          cur = p.name;   // the first enabled one
          break;
        }
    if(!cur.empty()) out.push_back(cur);
  }
  return out;
}


// The e-mail reader's status file news/status/email.json (A248): written by each `poll --source email` run like the
// HTTP sources' own, so `news status`, the staleness check (news_stale_email / news_failing_email) and the GUI's
// Sources page show the reader. ok: the mailbox was read (logged in, searched) and the items stored.
void record_email_status(const std::string &prod_data, bool ok, const std::string &error, int items, int new_items, Ts now,
                         int poll_sec) {
  SourceStatus st = load_status(prod_data, "email");
  roll_day(st, now);
  st.last_try = now;
  st.polls_today++;
  st.last_http = 0;
  if(ok) {
    st.last_success = now;
    st.failures_in_row = 0;
    st.last_items = items;
    st.items_today += items;
    if(items > 0) st.last_items_at = now;
    st.last_new = new_items;
    st.new_today += new_items;
    if(new_items > 0) st.last_new_at = now;
    if(!error.empty()) {   // a partial failure (one mailbox), the rest read
      st.last_error = error;
      st.last_error_at = now;
    }
  } else {
    st.failures_in_row++;
    st.errors_today++;
    st.last_error = error.empty() ? "the mailbox was not read" : error;
    st.last_error_at = now;
  }
  st.next_try = now + poll_sec;
  save_status(prod_data, st);
}
}  // namespace osa::news
