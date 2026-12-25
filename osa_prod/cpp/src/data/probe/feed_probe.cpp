// SPDX-License-Identifier: GPL-3.0-or-later
// feed_probe.cpp: the daily live feed probe (feed_probe.h). Requests come from the services' own request builders
// (market/sources, news/sources, calendar/sources): this file names no host and holds no key.
#include "feed_probe.h"

#include <algorithm>
#include <chrono>
#include <cstdlib>
#include <filesystem>
#include <iostream>
#include <cstring>
#include <map>
#include <regex>
#include <set>
#include <sstream>
#include <thread>

#include <sys/stat.h>

#include "alerts.h"
#include "calendar.h"
#include "feeds_registry.h"
#include "market_fetch.h"
#include "market_screener.h"
#include "market_yahoo.h"
#include "news_email.h"
#include "news_keys.h"
#include "../market/sources/sources.h"   // the market request builders

namespace fs = std::filesystem;

namespace osa::probe {

namespace msrc = osa::market::sources;

const char *status_name(Status s) {
  switch(s) {
    case Status::Pass: return "PASS";
    case Status::Warn: return "WARN";
    case Status::Fail: return "FAIL";
    default: return "SKIP";
  }
}

static const char *kind_name(Kind k) {
  switch(k) {
    case Kind::Bars: return "bars";
    case Kind::Table: return "table_export";
    case Kind::YahooChart: return "chart";
    case Kind::YahooScreen: return "screen";
    case Kind::YahooOptions: return "option_chain";
    case Kind::NasdaqScreen: return "screener";
    case Kind::SecTickers: return "ticker_table";
    case Kind::Splits: return "split_calendar";
    case Kind::OptionsFiles: return "shared_files";
    case Kind::OptionContracts: return "option_contracts";
    case Kind::News: return "news";
    case Kind::Email: return "imap";
    case Kind::Calendar: return "calendar";
    case Kind::Depth: return "depth";
    default: return "none";
  }
}

J ProbeRow::to_json() const {
  return J{{"feed", feed},       {"title", title},   {"status", status_name(status)}, {"latency_ms", latency_ms},
           {"http", http},       {"reason", reason}, {"paid", paid},                  {"role", role},
           {"probe", kind_name(kind)}, {"requests", requests}, {"covers", covers}};
}

bool depth_switch_on(const std::string &level) { return level == "view" || level == "paper" || level == "live"; }

std::vector<std::string> depth_read_argv(const std::string &osa, const std::string &symbol, const std::string &keys_script,
                                         bool key_in_env) {
  if(key_in_env || keys_script.empty()) return {osa, "broker", "depth-shadow", "--symbols", symbol};
  return {"/bin/bash", "-c", "source \"$1\" webull >/dev/null 2>&1 || exit 78; exec \"$2\" broker depth-shadow --symbols \"$3\"",   // no-feeds-ok: the key group name, no host or key
          "osa-probe-depth", keys_script, osa, symbol};
}

// $HOME / ${HOME} in a job's path, expanded the way the job's bash would
static std::string expand_home(std::string p) {
  const char *h = std::getenv("HOME");
  std::string home = h ? h : "";
  for(const char *tok : {"${HOME}", "$HOME"}) {
    size_t at;
    while((at = p.find(tok)) != std::string::npos) p.replace(at, std::strlen(tok), home);
  }
  if(p.rfind("~/", 0) == 0) p = home + p.substr(1);
  return p;
}

std::string depth_job_keys_script(const std::string &jobs_json) {
  J doc;
  if(!read_json(jobs_json, doc) || !doc.is_object() || !doc.contains("jobs") || !doc["jobs"].is_array()) return "";
  for(const J &j : doc["jobs"]) {
    if(!j.is_object() || !j.contains("command") || !j["command"].is_array()) continue;
    std::string line;
    for(const J &a : j["command"]) line += (a.is_string() ? a.get<std::string>() : std::string()) + " ";
    if(line.find("broker depth-shadow") == std::string::npos) continue;   // the depth shadow job, found by what it runs
    // its bash line: `source "<script>" <group> ...` (or `. <script>`); the first sourced file is the key script
    static const std::regex src(R"re((?:^|[\s;&|])(?:source|\.)\s+"?([^"\s;&|]+)"?)re");
    std::smatch m;
    if(!std::regex_search(line, m, src)) return "";   // the job runs osa directly: no key script to borrow
    return expand_home(m[1].str());
  }
  return "";
}

std::string depth_keys_script(const std::vector<std::string> &jobs_files) {
  std::error_code ec;
  const char *e = std::getenv("OSA_KEYS_SCRIPT");
  if(e && *e) return std::filesystem::is_regular_file(e, ec) ? std::string(e) : std::string();
  for(const std::string &f : jobs_files) {
    std::string p = depth_job_keys_script(f);
    if(p.empty()) continue;
    return std::filesystem::is_regular_file(p, ec) ? p : std::string();
  }
  return "";
}

// ---------------------------------------------------------------- the plan

static const char *const kDepthFeed = "level2_depth";
static const char *const kEmailFeed = "email";

// a market-service provider's probe kind by its name ("" service = any)
static Kind market_kind(const std::string &service, const data::ProviderSpec &p) {
  if(p.name == "yfinance") return Kind::YahooChart;   // in the bar sources too, but asked through its chart endpoint
  const auto &bars = msrc::bar_source_names();
  if(std::find(bars.begin(), bars.end(), p.name) != bars.end()) return Kind::Bars;
  if(p.name == "finviz_elite") return Kind::Table;
  if(p.name == "yfinance_screens") return Kind::YahooScreen;
  if(p.name == "yfinance_options") return Kind::YahooOptions;
  if(p.name == "nasdaq_screener") return Kind::NasdaqScreen;
  if(p.name == "sec_edgar") return Kind::SecTickers;
  if(p.name == "nasdaq_splits") return Kind::Splits;
  if(p.name == "alpaca_contracts") return Kind::OptionContracts;   // A231: the TAM report's open interest
  if(service == "options" && p.paid) return Kind::OptionsFiles;   // the options project's files: osa_prod never polls options
  return Kind::None;
}

std::vector<ProbeRow> plan_probes(const data::ProvidersConfig &cfg, const std::vector<std::string> &news_sources, bool email, bool depth) {
  std::vector<ProbeRow> rows;
  std::map<std::string, size_t> at;   // feed -> row
  auto add = [&](const std::string &feed, const std::string &title, const std::string &cover, const std::string &role, bool paid, bool sole,
                 Kind kind) {
    auto it = at.find(feed);
    if(it != at.end()) {
      ProbeRow &r = rows[it->second];
      if(!cover.empty()) r.covers.push_back(cover);
      r.paid = r.paid || paid;
      r.sole = r.sole || sole;
      return;
    }
    ProbeRow r;
    r.feed = feed;
    r.title = title;
    if(!cover.empty()) r.covers.push_back(cover);
    r.role = role;
    r.paid = paid;
    r.sole = sole;
    r.kind = kind;
    at[feed] = rows.size();
    rows.push_back(r);
  };
  std::set<std::string> news_set(news_sources.begin(), news_sources.end());
  for(const std::string &svc : data::service_names()) {
    auto sit = cfg.services.find(svc);
    if(sit == cfg.services.end()) continue;
    const data::ChainConfig &c = sit->second;
    for(size_t i = 0; i < c.chain.size(); i++) {
      const data::ProviderSpec &p = c.chain[i];
      std::string role = std::string(p.paid ? "paid " : "free ") + (i == 0 ? "primary" : "backup");
      bool sole = c.chain.size() == 1;
      if(svc == "news") add(p.name, p.title, svc + ":" + p.name, role, p.paid, sole, news_set.count(p.name) ? Kind::News : Kind::None);
      else if(svc == "calendar") add("calendar_" + p.name, p.title, svc + ":" + p.name, role, p.paid, sole, Kind::Calendar);
      else add(p.name, p.title, svc + ":" + p.name, role, p.paid, sole, market_kind(svc, p));
    }
    for(const std::string &s : c.supplements) {
      if(svc == "news") add(s, s, svc + ":" + s, "supplement", false, false, news_set.count(s) ? Kind::News : Kind::None);
      else if(svc == "calendar") add("calendar_" + s, s, svc + ":" + s, "supplement", false, false, Kind::Calendar);
      else add(s, s, svc + ":" + s, "supplement", false, false, market_kind(svc, data::ProviderSpec{s, s, false, ""}));
    }
  }
  // every other registered news source (one that is in no chain yet)
  for(const std::string &s : news_sources) add(s, s, "", "source", false, false, Kind::News);
  if(email) add(kEmailFeed, "E-mail alerts (IMAP)", "", "source", false, false, Kind::Email);
  if(depth) add(kDepthFeed, "Level 2 depth read (the broker's read-only market-data key)", "", "paid (broker)", true, false, Kind::Depth);
  return rows;
}

// ---------------------------------------------------------------- the run

namespace {

void set_param(news::Request &r, const std::string &k, const std::string &v) {
  for(auto &p : r.params)
    if(p.first == k) {
      p.second = v;
      return;
    }
  r.params.push_back({k, v});
}
void drop_param(news::Request &r, const std::string &k) {
  r.params.erase(std::remove_if(r.params.begin(), r.params.end(), [&](const auto &p) { return p.first == k; }), r.params.end());
}

bool json_object(const std::string &body, OJ &out) {
  try {
    out = OJ::parse(body);
  } catch(...) {
    return false;
  }
  return out.is_object();
}

std::string cut(const std::string &s, size_t n = 160) {
  std::string t = s;
  for(char &c : t)
    if(c == '\n' || c == '\r' || c == '\t') c = ' ';
  return t.size() > n ? t.substr(0, n) + "..." : t;
}

struct Outcome {
  bool answered = false;   // a real answer of the feed
  std::string reason;
  int http = 0;
  int requests = 0;
  bool skip = false;       // not run (with reason)
};

// One HTTP probe: the request, the answer's status, then check(body) for the feed's own answer
Outcome http_probe(news::Fetcher &f, const news::Request &q, const std::function<bool(const std::string &, std::string &)> &check) {
  Outcome o;
  o.requests = 1;
  news::Response r = f.get(q);
  o.http = r.status;
  if(r.status == 0) {
    o.reason = "no answer: " + cut(r.error.empty() ? std::string("transport error") : r.error);
    return o;
  }
  if(r.status < 200 || r.status >= 300) {
    o.reason = "HTTP " + std::to_string(r.status);
    return o;
  }
  std::string what;
  if(!check(r.body, what)) {
    o.reason = "HTTP " + std::to_string(r.status) + " but not the feed's answer" + (what.empty() ? "" : ": " + cut(what));
    return o;
  }
  o.answered = true;
  o.reason = what.empty() ? "answered" : what;
  return o;
}

std::string since_criteria(Ts t) {
  time_t tt = static_cast<time_t>(t);
  struct tm tm;
  gmtime_r(&tt, &tm);
  static const char *mon[12] = {"Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"};
  char b[40];
  std::snprintf(b, sizeof b, "SINCE %d-%s-%d", tm.tm_mday, mon[tm.tm_mon], tm.tm_year + 1900);
  return b;
}

std::string prev_trading_day(const cal::Date &d) {
  long z = cal::days_from_civil(d);
  for(int i = 1; i < 15; i++) {
    cal::Date p = cal::civil_from_days(z - i);
    if(cal::is_trading_day(p)) return cal::iso(p);
  }
  return "";
}

Outcome run_one(const ProbeRow &row, const ProbeOptions &o, ProbeEnv &env, news::Fetcher &f) {
  const std::string &S = o.symbol;
  Ts now = o.now;
  cal::EtTime et = cal::to_et(now);
  std::string day = cal::iso(et.date);
  auto any_body = [](const std::string &b, std::string &w) {
    if(b.size() < 64) return w = "a short body (" + std::to_string(b.size()) + " bytes)", false;
    w = std::to_string(b.size()) + " bytes";
    return true;
  };
  auto json_obj = [](const std::string &b, std::string &w) {
    OJ j;
    if(!json_object(b, j)) return w = "not a JSON object", false;
    if(j.empty()) return w = "an empty JSON object", false;
    w = "JSON answer";
    return true;
  };
  switch(row.kind) {
    case Kind::Bars: {
      news::Request q = msrc::bars_request(row.feed, {S}, "1Day", now - 10 * 86400, 0, "raw", "");
      set_param(q, "limit", "1");
      return http_probe(f, q, [&](const std::string &b, std::string &w) {
        OJ j;
        if(!json_object(b, j) || !j.contains("bars")) return w = "no bars object", false;
        const OJ &bars = j["bars"];
        size_t n = bars.is_object() && bars.contains(S) && bars[S].is_array() ? bars[S].size() : 0;
        if(n == 0) return w = "no bar for " + S, false;
        w = std::to_string(n) + " bar of " + S;
        return true;
      });
    }
    case Kind::Table: {   // the screener job's own export and parser (one exchange of its first table)
      const market::ScreenerConfig sc;
      const std::string table = sc.tables.empty() ? std::string("overview") : sc.tables.front();
      return http_probe(f, market::screener_export_request(table, "NASDAQ", sc.avg_volume_filter), [&](const std::string &b, std::string &w) {
        market::TextTable t;
        std::string why;
        if(!market::parse_export(b, t, why)) return w = why, false;
        w = "the " + table + " table of NASDAQ (" + std::to_string(t.rows.size()) + " rows)";
        return true;
      });
    }
    case Kind::YahooChart:
      return http_probe(f, msrc::yahoo_chart_request(S, "1d", now - 10 * 86400, 0, false), [&](const std::string &b, std::string &w) {
        std::vector<OJ> rec;
        std::string why;
        if(!market::parse_chart(b, "raw", true, rec, why) || rec.empty()) return w = why.empty() ? "no bar" : why, false;
        w = std::to_string(rec.size()) + " daily bars of " + S;
        return true;
      });
    case Kind::YahooScreen:
      return http_probe(f, msrc::yahoo_screen_request("day_gainers", 1), [&](const std::string &b, std::string &w) {
        std::vector<OJ> rows;
        std::string why;
        if(!market::parse_screen(b, rows, why)) return w = why, false;
        w = std::to_string(rows.size()) + " screen row";
        return true;
      });
    case Kind::YahooOptions:
      return http_probe(f, msrc::yahoo_options_request(S, 0), [&](const std::string &b, std::string &w) {
        OJ chain;
        std::string why;
        if(!market::parse_options(b, chain, why)) return w = why, false;
        w = "the nearest chain of " + S + " (" + std::to_string(chain.value("calls", OJ::array()).size()) + " calls)";
        return true;
      });
    case Kind::NasdaqScreen: {
      news::Request q = msrc::nasdaq_screener_request();
      drop_param(q, "download");
      set_param(q, "limit", "1");
      return http_probe(f, q, json_obj);
    }
    case Kind::SecTickers: return http_probe(f, msrc::sec_company_tickers_request(), json_obj);
    case Kind::Splits: return http_probe(f, msrc::nasdaq_split_calendar_request(), json_obj);
    case Kind::Calendar: {
      std::string name = row.feed.substr(std::string("calendar_").size());
      news::Request q;
      if(!calendar_probe_request(name, day, q)) {
        Outcome x;
        x.skip = true;
        x.reason = "no live read (a schedule file saved by hand)";
        return x;
      }
      return http_probe(f, q, q.key_record.empty() ? std::function<bool(const std::string &, std::string &)>(any_body) : json_obj);
    }
    case Kind::News: {
      std::unique_ptr<news::NewsSource> src = news::make_source(row.feed);
      Outcome x;
      if(!src) return x.reason = "no such news source on this build", x;
      src->set_data_root(o.prod_data);
      std::vector<news::Request> reqs = src->requests({S}, now - 72 * 3600, now);
      if(reqs.empty()) return x.reason = "the source made no request", x;
      const news::Request q = reqs.front();
      return http_probe(f, q, [&](const std::string &b, std::string &w) {
        news::ParseResult p = src->parse(q, b, now);
        if(!p.ok) return w = p.error, false;
        w = std::to_string(p.items.size()) + " items";
        return true;
      });
    }
    case Kind::Email: {
      Outcome x;
      if(!env.open_mail) return x.reason = "no mailbox on this build", x;
      x.requests = 1;
      std::string why;
      std::unique_ptr<news::MailBox> box = env.open_mail(why);
      if(!box) return x.reason = "IMAP login: " + cut(why.empty() ? std::string("refused") : why), x;
      std::string mbox = env.email_settings.is_object() && env.email_settings.contains("mailbox") && env.email_settings["mailbox"].is_string()
                             ? env.email_settings["mailbox"].get<std::string>()
                             : std::string("INBOX");
      for(const news::MailRule &r : news::mail_rules(env.email_settings))
        if(r.enabled && !r.mailbox.empty()) {
          mbox = r.mailbox;
          break;
        }
      std::string err;
      if(!box->open(mbox, false, err)) {   // EXAMINE: read only (never SELECT here)
        box->close();
        return x.reason = "EXAMINE " + mbox + ": " + cut(err), x;
      }
      std::vector<unsigned> nums;
      if(!box->search(since_criteria(now - 86400), nums, err)) {
        box->close();
        return x.reason = "SEARCH in " + mbox + ": " + cut(err), x;
      }
      box->close();
      x.answered = true;
      x.reason = "login ok; " + std::to_string(nums.size()) + " messages since yesterday in " + mbox + " (read only: nothing marked or moved)";
      return x;
    }
    case Kind::OptionContracts: {   // one contract of the symbol, the next 45 days (the live trading host's list)
      std::string to = cal::iso(cal::civil_from_days(cal::days_from_civil(et.date) + 45));
      return http_probe(f, msrc::option_contracts_request(0, msrc::alpaca_underlying(S), day, to, 1, ""), [&](const std::string &b, std::string &w) {
        OJ j;
        if(!json_object(b, j) || !j.contains("option_contracts")) return w = "no option_contracts list", false;
        size_t n = j["option_contracts"].is_array() ? j["option_contracts"].size() : 0;
        if(n == 0) return w = "no option contract of " + S, false;
        w = "an option contract of " + S + (j["option_contracts"][0].contains("open_interest") ? " with its open interest" : "");
        return true;
      });
    }
    case Kind::OptionsFiles: {
      Outcome x;
      std::string file = (fs::path(o.ooa_data) / "feed/options/latest.json").string();
      struct stat st;
      J j;
      if(stat(file.c_str(), &st) != 0 || !read_json(file, j) || !j.is_object()) return x.reason = "no readable options feed file (" + file + ")", x;
      long long m = static_cast<long long>(st.st_mtime);
      long long age = static_cast<long long>(now) - m;
      std::string fday = j.value("day", "");
      bool trading = cal::is_trading_day(et.date);
      bool hours = trading && et.minute >= o.ooa_from && et.minute < o.ooa_to;
      std::string last = (trading && et.minute >= o.ooa_from) ? day : prev_trading_day(et.date);
      if(hours && age > o.ooa_max_age_min * 60LL)
        return x.reason = "the options feed is " + std::to_string(age / 60) + " min old in its hours (day " + fday + ")", x;
      if(!hours && !fday.empty() && fday < last)
        return x.reason = "the options feed's day is " + fday + ", the last session was " + last, x;
      x.answered = true;
      x.reason = "the options project's shared file, day " + fday + ", written " + std::to_string(age / 60) + " min ago (no osa_prod call)";
      return x;
    }
    case Kind::Depth: {
      Outcome x;
      if(!env.depth.switch_level || !env.depth.read) {
        x.skip = true;
        x.reason = "no Level 2 depth reader on this build (switch off)";
        return x;
      }
      std::string lv = env.depth.switch_level();
      if(!depth_switch_on(lv)) {
        x.skip = true;
        x.reason = "the Level 2 switch is " + (lv.empty() ? std::string("off") : lv) + " (the read runs at view or above)";
        return x;
      }
      x.requests = 1;
      data::Attempt a = env.depth.read(S);
      x.answered = a.ok;
      x.reason = a.ok ? "one depth read of " + S + " (switch " + lv + "; nothing kept)" : "depth read: " + cut(a.error);
      return x;
    }
    default: {
      Outcome x;
      x.reason = "no probe for this feed on this build";
      return x;
    }
  }
}

long steady_ms() {
  return std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::steady_clock::now().time_since_epoch()).count();
}

}  // namespace

// The feeds registry (etc/feeds.json, feeds_registry.h probe_skip): true when the row's feed is disabled, so it is not
// asked (SKIP "disabled: <reason>"). A chain row is skipped when every chain entry it stands for is disabled; a news
// source in no chain is news/<name>; the mailbox news/email; the Level 2 read its market entry (or its broker account).
static bool registry_skip(const ProbeRow &r, const std::string &prod_data, std::string &why) {
  std::vector<std::pair<std::string, std::string>> ids;   // (service or stack, provider)
  for(const std::string &c : r.covers) {
    size_t k = c.find(':');
    if(k != std::string::npos) ids.push_back({c.substr(0, k), c.substr(k + 1)});
  }
  if(ids.empty()) {
    if(r.kind == Kind::News) ids.push_back({"news", r.feed});
    else if(r.kind == Kind::Email) ids.push_back({"news", "email"});
    else if(r.kind == Kind::Depth) {
      std::string w;
      if(!data::feed_enabled(prod_data, "broker", "webull", &w)) {   // no-feeds-ok: registry id (etc/feeds.json), no host
        why = "disabled: the broker account (" + w + ")";
        return true;
      }
      ids.push_back({"market", "webull_l2"});   // no-feeds-ok: registry id (etc/feeds.json), no host
    }
  }
  if(ids.empty()) return false;
  std::string all;
  for(const auto &id : ids) {
    std::string w;
    if(!data::probe_skip(prod_data, id.first, id.second, w)) return false;   // one entry in use: probe it
    if(all.empty()) all = w;
  }
  why = all;
  return true;
}

J run_probes(const data::ProvidersConfig &cfg, std::vector<ProbeRow> plan, const ProbeOptions &o, ProbeEnv &env) {
  cal::EtTime et = cal::to_et(o.now);
  std::string day = cal::iso(et.date);
  char hm[24];
  std::snprintf(hm, sizeof hm, "%02d%02d", et.minute / 60, et.minute % 60);
  std::string run = o.run_label.empty() ? std::string(hm) : o.run_label;
  auto clock = env.clock_ms ? env.clock_ms : steady_ms;
  news::DisabledFetcher off;
  news::Fetcher &inner = env.fetch ? *env.fetch : off;
  // every Yahoo request (the free backup) is paced and capped, as in the market service (market_yahoo.h)
  market::YahooGate yahoo(inner, market::YahooLimits{}, env.sleep);
  for(ProbeRow &r : plan) {
    if(!o.held.empty()) {
      r.status = Status::Skip;
      r.reason = "held (no provider called; the reason is in held_reason)";
      continue;
    }
    std::string off;
    if(registry_skip(r, o.prod_data, off)) {   // not used (etc/feeds.json): not asked, never a FAIL
      r.status = Status::Skip;
      r.reason = off;
      continue;
    }
    long t0 = clock();
    Outcome x;
    try {
      x = run_one(r, o, env, yahoo);
    } catch(const std::exception &e) {   // a request builder that refuses: the feed's probe failed, the run goes on
      x = Outcome{};
      x.reason = std::string("probe error: ") + cut(e.what());
    }
    r.latency_ms = (x.skip || x.requests == 0) && !x.answered ? -1 : clock() - t0;
    r.http = x.http;
    r.answered = x.answered;
    r.requests = x.requests;
    r.reason = x.reason;
    if(x.skip) r.status = Status::Skip;
    else if(r.kind == Kind::None) r.status = Status::Warn;   // a feed with no probe: listed, never silently left out
    else if(x.answered) r.status = r.latency_ms > o.slow_ms ? Status::Warn : Status::Pass;
    else r.status = (r.paid || r.sole) ? Status::Fail : Status::Warn;
    if(x.answered && r.status == Status::Warn) r.reason += "; slow (" + std::to_string(r.latency_ms) + " ms, over " + std::to_string(o.slow_ms) + ")";
    if(!x.answered && !x.skip && r.kind != Kind::None)
      r.reason = std::string(r.paid ? "paid feed failed: " : r.sole ? "the chain's only provider failed: " : "backup failed: ") + r.reason;
  }
  // the chains: a paid primary that failed is a FAIL even when a backup answered
  std::map<std::string, const ProbeRow *> by_cover;
  for(const ProbeRow &r : plan)
    for(const std::string &c : r.covers) by_cover[c] = &r;
  J services = J::object();
  int svc_fail = 0;
  for(const std::string &svc : data::service_names()) {
    auto sit = cfg.services.find(svc);
    if(sit == cfg.services.end() || sit->second.chain.empty()) continue;
    const data::ChainConfig &c = sit->second;
    auto ok = [&](const std::string &name) {
      auto it = by_cover.find(svc + ":" + name);
      return it != by_cover.end() && it->second->answered;
    };
    // the chain as it runs: the providers disabled in etc/feeds.json are left out, the first enabled one is the primary
    std::vector<const data::ProviderSpec *> on;
    std::vector<std::string> off_names;
    bool any_paid = false, paid_on = false;
    for(const auto &p : c.chain) {
      std::string w;
      any_paid = any_paid || p.paid;
      if(data::probe_skip(o.prod_data, svc, p.name, w)) off_names.push_back(p.name);
      else {
        on.push_back(&p);
        paid_on = paid_on || p.paid;
      }
    }
    std::string level, reason, by;
    if(on.empty()) {   // every provider disabled: the service is not used (not a FAIL)
      services[svc] = J{{"primary", ""}, {"paid", false}, {"level", o.held.empty() ? "DISABLED" : "HELD"}, {"answered_by", ""},
                        {"reason", o.held.empty() ? "every provider is disabled in etc/feeds.json" : o.held}, {"disabled", off_names}};
      continue;
    }
    const data::ProviderSpec &pri = *on.front();
    if(!o.held.empty()) level = "HELD", reason = o.held;
    else if(any_paid && !paid_on) {   // owner rule: the paid providers are the primary (the chain's feeds_paid_disabled FAIL)
      level = "FAIL";
      reason = "every paid provider is disabled in etc/feeds.json; " +
               std::string(ok(pri.name) ? "answered only through the free " + pri.name : "the free " + pri.name + " failed");
      if(ok(pri.name)) by = pri.name;
    } else if(ok(pri.name)) level = "PASS", reason = "the primary " + pri.name + " answered", by = pri.name;
    else {
      for(size_t i = 1; i < on.size() && by.empty(); i++)
        if(ok(on[i]->name)) by = on[i]->name;
      if(pri.paid) {
        level = "FAIL";
        reason = "the paid primary " + pri.name + " failed; " + (by.empty() ? "nothing answered" : "answered only through its backup " + by);
      } else {
        level = by.empty() ? "FAIL" : "WARN";
        reason = "the primary " + pri.name + " failed; " + (by.empty() ? "nothing answered" : "answered through " + by);
      }
    }
    if(level == "FAIL") svc_fail++;
    services[svc] = J{{"primary", pri.name}, {"paid", pri.paid}, {"level", level}, {"answered_by", by}, {"reason", reason}};
    if(!off_names.empty()) services[svc]["disabled"] = off_names;
  }
  int n[4] = {0, 0, 0, 0};
  J rows = J::array();
  for(const ProbeRow &r : plan) {
    n[static_cast<int>(r.status)]++;
    rows.push_back(r.to_json());
  }
  std::string verdict = !o.held.empty() ? "HELD" : (n[2] || svc_fail) ? "FAIL" : n[1] ? "WARN" : "PASS";
  return J{{"schema", "feed_probe/1"},
           {"day", day},
           {"run", run},
           {"time", cal::et_iso(o.now)},
           {"ts", o.now},
           {"held", !o.held.empty()},
           {"held_reason", o.held},
           {"symbol", o.symbol},
           {"verdict", verdict},
           {"counts", J{{"pass", n[0]}, {"warn", n[1]}, {"fail", n[2]}, {"skip", n[3]}, {"service_fail", svc_fail}}},
           {"services", services},
           {"rows", rows}};
}

std::string render_probe_text(const J &run) {
  std::ostringstream os;
  os << "feed probe " << run.value("time", "") << (run.value("held", false) ? " (held: " + run.value("held_reason", "") + ")" : "") << "\n";
  for(const J &r : run.value("rows", J::array())) {
    char b[64];
    long ms = r.value("latency_ms", -1L);
    std::snprintf(b, sizeof b, "  %-4s %-22s %7s  ", r.value("status", "").c_str(), r.value("feed", "").c_str(),
                  ms < 0 ? "-" : (std::to_string(ms) + "ms").c_str());
    os << b << r.value("reason", "") << "\n";
  }
  const J sv = run.value("services", J::object());
  for(auto it = sv.begin(); it != sv.end(); ++it)
    os << "  chain " << it.key() << ": " << it.value().value("level", "") << " (" << it.value().value("reason", "") << ")\n";
  const J c = run.value("counts", J::object());
  os << "probe: " << c.value("pass", 0) << " PASS, " << c.value("warn", 0) << " WARN, " << c.value("fail", 0) << " FAIL, " << c.value("skip", 0)
     << " SKIP; verdict " << run.value("verdict", "") << "\n";
  return os.str();
}

std::string probe_path(const std::string &prod_data, const std::string &day) {
  return (fs::path(prod_data) / "var" / "ready" / ("feed_probe_" + day + ".json")).string();
}

bool write_probe(const std::string &prod_data, const J &run, std::string *why) {
  std::error_code ec;
  fs::create_directories(fs::path(prod_data) / "var" / "ready", ec);
  std::string day = run.value("day", "");
  if(!atomic_write(probe_path(prod_data, day), run.dump(1) + "\n", why)) return false;
  if(run.value("verdict", "") == "FAIL") {
    std::string fails;
    for(const J &r : run.value("rows", J::array()))
      if(r.value("status", "") == "FAIL") fails += (fails.empty() ? "" : ", ") + r.value("feed", "") + " (" + r.value("reason", "").substr(0, 80) + ")";
    const J sv = run.value("services", J::object());
    for(auto it = sv.begin(); it != sv.end(); ++it)
      if(it.value().value("level", "") == "FAIL" && fails.find(it.value().value("primary", "")) == std::string::npos)
        fails += (fails.empty() ? "" : ", ") + std::string("chain ") + it.key() + " (" + it.value().value("reason", "") + ")";
    std::string hm = run.value("run", "0000");
    AlertLog alerts((fs::path(prod_data) / "var" / "alerts.jsonl").string());
    alerts.raise("feed_probe:" + day, "error", "feed probe " + hm.substr(0, 2) + ":" + hm.substr(2) + " FAIL: " + fails,
                 run.value("ts", static_cast<Ts>(0)));
  }
  return true;
}

}  // namespace osa::probe
