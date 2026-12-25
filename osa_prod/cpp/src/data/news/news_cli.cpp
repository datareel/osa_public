// SPDX-License-Identifier: GPL-3.0-or-later
#include <cmath>
#include "news_cli.h"

#include <signal.h>

#include <algorithm>
#include <chrono>
#include <thread>
#include <ctime>
#include <iostream>
#include <map>
#include <sstream>

#include "calendar.h"
#include "feeds_registry.h"
#include "json_io.h"
#include "news_backcheck.h"
#include "news_contract.h"
#include "news_calendar.h"
#include "news_facts.h"
#include "news_email_source.h"
#include "news_events.h"
#include "news_feed.h"
#include "news_fetch_live.h"
#include "news_hot.h"
#include "news_keys.h"
#include "news_service.h"
#include "news_stream.h"
#include "news_view.h"
#include "news_sec_tickers.h"
#include "news_watch.h"
#include "rate_limit.h"

namespace osa::news {

namespace {
int usage() {
  std::cerr << "usage: osa_services news poll --source NAME --live [--watch FILE] [--once | --for SEC] | poll --chain --live [--watch FILE] |\n"
               "       stream --live | check [--staging DIR] [--watch FILE] | status | watch | sec-tickers --live [--max-age-hours H] [--force] |\n"
               "       replay --recorded DIR [--enable all|a,b] [--staging DIR] | view SYMBOL [--hours H] |\n"
               "       feed [--since T | --hours H] [--symbols S,S] [--apis A,A] [--kinds K,K] [--cursor FILE] [--limit N] |\n"
               "       hot minute|boats|runners [--recorded DIR | --live] [--at EPOCH] [--out DIR] |\n"
               "       hot list --live | --items DIR [--facts FILE] [--bars DIR] [--at EPOCH] [--out FILE] |\n"
               "       backcheck --from T --to T [--live | --recorded DIR] [--sources a,b] [--volume-vs DAY] [--json]\n"
               "                 [--request-timeout S] [--source-timeout S] [--deadline S] |\n"
               "       calendar [fetch|set|show] ... (--help) | facts [--live] ... |\n"
               "       event --text T [--symbols A,B] [--kind K] [--rating R] [--no-pick] | event list [--day D]\n";
  return 64;
}
std::string env(const char *k) {
  const char *v = std::getenv(k);
  return v ? v : "";
}
std::vector<std::string> split(const std::string &s) {
  std::vector<std::string> out;
  std::stringstream ss(s);
  std::string w;
  while(std::getline(ss, w, ','))
    if(!w.empty()) out.push_back(w);
  return out;
}
// `poll --source email --live`: the e-mail source (news_email_source.h), its own mailbox session (not HTTP)
int poll_email_cli(const std::string &prod_root, const char *repo_dir, const std::string &jobs, bool live, Ts now) {
  std::vector<std::string> on = enabled_sources(jobs);
  if(!live || std::find(on.begin(), on.end(), "email") == on.end()) {
    std::cerr << "news fetch is disabled: poll needs --live and the job news_source_email enabled in " << jobs
              << " (all news jobs stay disabled until the owner's takeover)\n";
    return 2;
  }
  std::string off;
  if(!data::feed_enabled(prod_root, "news", "email", &off, repo_dir)) {   // etc/feeds.json: no mailbox login, no poll
    std::cout << J{{"source", "email"}, {"ok", false}, {"disabled", true}, {"error", "disabled in etc/feeds.json: " + off}}.dump() << "\n";
    return 0;
  }
  J file;
  std::string why;
  read_json(prod_root + "/news/email/api_settings.json", file, &why);
  OJ settings = email_settings(OJ::parse(file.is_object() ? file.dump() : "{}"));
  LiveKeys keys(prod_root, repo_dir);   // the mailbox login from the key store (news_keys.h)
  if(!keys.ready()) std::cerr << keys.why() << "\n";
  auto box = open_imap(settings, keys, why);
  if(!box) {
    std::cerr << why << "\n";
    record_email_status(prod_root, false, "mailbox: " + why, 0, 0, now);   // the reader's status file (A248)
    return 1;
  }
  EmailPoll r = poll_email(settings, *box, prod_root + "/news/email", now, false);
  Store store(prod_root);
  AddStats a = store_email_items(store, prod_root + "/news/email", r.items, now);   // kept in pending.jsonl when the store fails
  {
    std::string err = !a.ok ? "store: " + a.error : r.error;
    if(err.empty() && !r.errors.empty()) err = r.errors.front().first + ": " + r.errors.front().second;
    record_email_status(prod_root, r.ok && a.ok, err, static_cast<int>(r.items.size()), a.new_items, now);
  }
  std::cout << J{{"source", "email"}, {"ok", r.ok && a.ok}, {"error", a.ok ? r.error : r.error + (r.error.empty() ? "" : "; ") + "store: " + a.error}, {"requests", r.requests}, {"new_messages", r.new_messages},
                 {"no_symbol", r.no_symbol}, {"items", r.items.size()}, {"new", a.new_items}, {"merged", a.merged},
                 {"errors", r.errors.size()}}
                   .dump()
            << "\n";
  return r.ok && a.ok ? 0 : 1;
}

volatile sig_atomic_t g_stream_stop = 0;
void stop_stream(int) { g_stream_stop = 1; }

// `stream --live`: the live news stream (news_stream.h, A484), a service of the manager; it runs until TERM
int stream_cli(const std::string &prod_root, const char *repo_dir, const std::string &jobs, bool live) {
  if(!live || !job_enabled(jobs, "news_stream")) {
    std::cerr << "the news stream is disabled: it needs --live and the job news_stream enabled in " << jobs << "\n";
    return 2;
  }
  std::string why;
  if(!osa_owns_feeds(prod_root, why)) {
    std::cerr << "news stream refused: " << why << "\n";
    return 2;
  }
  if(!data::feed_enabled(prod_root, "news", "alpaca", &why, repo_dir)) {
    std::cerr << "news stream: disabled in etc/feeds.json: " << why << "\n";
    return 2;
  }
  signal(SIGTERM, stop_stream);
  signal(SIGINT, stop_stream);
  Store store(prod_root);
  const std::string staging = staging_root(prod_root);
  auto clock = [] { return static_cast<Ts>(std::time(nullptr)); };
  StreamHooks h;
  h.connect = [](const std::string &url) { return curl_ws_connect(url); };
  h.login = [&] {
    LiveKeys keys(prod_root, repo_dir);
    StreamLogin l;
    if(!keys.field("news/alpaca", "id", l.id) || !keys.field("news/alpaca", "secret", l.secret)) l.error = keys.why();
    return l;
  };
  h.clock = clock;
  h.wait = [](int sec) {
    for(int i = 0; i < sec * 4 && !g_stream_stop; i++) std::this_thread::sleep_for(std::chrono::milliseconds(250));
  };
  // the feeds may be given back or the source switched off while it runs: it stops within a minute
  Ts checked = clock();
  h.stop = [&, checked]() mutable {
    if(g_stream_stop) return true;
    Ts now = clock();
    if(now - checked < 60) return false;
    checked = now;
    if(osa_owns_feeds(prod_root, why) && data::feed_enabled(prod_root, "news", "alpaca", &why, repo_dir)) return false;
    std::cerr << "news stream stopped: " << why << "\n";
    g_stream_stop = 1;
    return true;
  };
  // strong news goes on the bus now, not at the next minute's check
  h.stored = [&](const std::vector<Item> &items) {
    for(const auto &i : items)
      if(strong_rating(i.rating)) {
        ExportReport e = export_contract(prod_root, staging, "", clock());
        if(!e.error.empty()) std::cerr << "news stream: export: " << e.error << "\n";
        return;
      }
  };
  h.log = [&](const std::string &t) { std::cout << cal::et_iso(clock()) << " news stream " << t << "\n" << std::flush; };
  run_stream(prod_root, store, h);
  return 0;
}

// `feed`: the old OSA's `osa_news.sh feed` (news_feed.h), what OTT and OOA run through automate/osa_news.sh
int feed_main(int argc, char **argv) {
  std::vector<std::string> args(argv + 1, argv + argc);
  FeedOptions o;
  std::string err;
  auto usage_error = [&]() {
    std::cerr << "usage: osa_news.sh feed ...\nosa_news feed: error: " << err << "\n";
    return 2;
  };
  if(!parse_feed_args(args, o, err)) return usage_error();
  std::string prod_root = data_root();
  if(prod_root.empty()) {
    std::cerr << "osa_services news feed: $OSA_PROD_DATA is not set (osa_prod never guesses its data root)\n";
    return 1;
  }
  double now = 0;
  std::string fake = env("OSA_NEWS_FAKE_NOW");   // tests only: a fixed clock (the old OSA's variable, for the parity runs)
  if(!fake.empty()) now = std::atof(fake.c_str());
  if(now <= 0) {
    struct timespec ts;
    clock_gettime(CLOCK_REALTIME, &ts);
    now = static_cast<double>(ts.tv_sec) + ts.tv_nsec / 1e9;
  }
  int rc = run_feed(prod_root + "/news/items", o, now, std::cout, err);
  if(rc == 2) return usage_error();
  if(rc != 0) std::cerr << "osa_news feed: " << (err.empty() ? std::string("output failed") : err) << "\n";
  return rc;
}
}  // namespace

int news_main(int argc, char **argv, const char *repo_dir) {
  if(argc < 1) return usage();
  std::string cmd = argv[0];
  if(cmd == "calendar") return newscal::calendar_main(argc - 1, argv + 1, repo_dir);   // its own options (the old OSA's)
  if(cmd == "facts") return facts_main(argc - 1, argv + 1, repo_dir);
  if(cmd == "feed") return feed_main(argc, argv);
  if(cmd == "event") return event_main(argc - 1, argv + 1);   // A475
  std::map<std::string, std::string> opt;
  std::vector<std::string> pos;
  for(int i = 1; i < argc; i++) {
    std::string a = argv[i];
    if(a == "--live" || a == "--chain" || a == "--json" || a == "--once" || a == "--force") opt[a] = "1";
    else if(a.rfind("--", 0) == 0 && i + 1 < argc) opt[a] = argv[++i];
    else pos.push_back(a);
  }
  std::string prod_root = data_root();
  if(prod_root.empty()) {
    std::cerr << "osa_services news: $OSA_PROD_DATA is not set (osa_prod never guesses its data root)\n";
    return 2;
  }
  std::string jobs = prod_root + "/etc/jobs.json";
  J probe;
  if(!read_json(jobs, probe)) jobs = std::string(repo_dir) + "/etc/jobs.json";
  Ts now = static_cast<Ts>(std::time(nullptr));
  // the watch list (news_watch.h, A111): osa_prod's own, built from the output root's lists, ledgers and feeds. Before
  // A111 it fell back to the output root's news/watch.json, which the export below rebuilds from the watch file
  // itself: after the takeover the list never changed again
  std::string watch_file = opt.count("--watch") ? opt["--watch"] : "";
  auto watch_now = [&]() { return watch_file.empty() ? ensure_watch_input(staging_root(prod_root), prod_root, now) : watch_file; };

  // the news chain (etc/providers.json services.news; docs/data_providers.md)
  data::ProvidersConfig pcfg;
  std::vector<std::string> perrs;
  bool have_chain = data::load_providers_file(data::providers_path(prod_root, repo_dir), pcfg, perrs);
  const data::ChainConfig *chain_cfg = have_chain ? &pcfg.services["news"] : nullptr;

  if(cmd == "poll" && opt.count("--chain")) {
    if(!opt.count("--live") || !job_enabled(jobs, "news_chain")) {
      std::cerr << "news fetch is disabled: poll --chain needs --live and the job news_chain enabled in " << jobs
                << " (all news jobs stay disabled until the owner's takeover)\n";
      return 2;
    }
    if(!chain_cfg) {
      std::cerr << "etc/providers.json refused:\n";
      for(auto &e : perrs) std::cerr << "  " << e << "\n";
      return 2;
    }
    data::ProviderChain chain(*chain_cfg, prod_root);
    LiveKeys keys(prod_root, repo_dir);   // drsecrets / EPDB through etc/key_map.json (news_keys.h)
    if(!keys.ready()) std::cerr << keys.why() << "\n";
    CurlFetcher curl(keys);
    auto f = data::live_rate_gate(curl, prod_root, repo_dir);   // the shared provider rate limits (data/rate_limit.h)
    Store store(prod_root);
    ChainPoll r = poll_chain(chain, *f, store, prod_root, load_watch(watch_now()), now);
    J polls = J::array();
    for(auto &p : r.polls)
      polls.push_back(J{{"source", p.source}, {"ran", p.ran}, {"skipped", p.skipped}, {"ok", p.ok}, {"failed", p.failed},
                        {"items", p.items}, {"new", p.added.new_items}, {"error", p.error},
                        {"secs", std::round(p.secs * 10) / 10}, {"cut", p.cut}});
    std::cout << J{{"chain", "news"}, {"level", data::level_name(r.cycle.level)}, {"provider", r.cycle.provider},
                   {"event", r.cycle.event}, {"tried", r.cycle.tried}, {"polls", polls}}
                     .dump()
              << "\n";
    if(r.cycle.held) std::cerr << data::kFeedsHeld << "\n";
    return r.cycle.held ? 2 : r.cycle.ok ? 0 : 1;
  }
  if(cmd == "poll") {
    std::string name = opt["--source"];
    std::string owner_why;
    if(opt.count("--live") && !osa_owns_feeds(prod_root, owner_why)) {   // one poller per provider: the old OSA's until the takeover
      std::cerr << "news fetch refused: " << owner_why << "\n";
      return 2;
    }
    if(name == "email") return poll_email_cli(prod_root, repo_dir, jobs, opt.count("--live") > 0, now);
    auto src = make_source(name);
    if(!src) {
      std::cerr << "unknown source " << name << "\n";
      return 64;
    }
    std::vector<std::string> on = enabled_sources(jobs);
    if(!opt.count("--live") || std::find(on.begin(), on.end(), name) == on.end()) {
      std::cerr << "news fetch is disabled: poll needs --live and the job news_source_" << name << " enabled in " << jobs
                << " (all news jobs stay disabled until the owner's takeover)\n";
      return 2;
    }
    if(chain_cfg && chain_cfg->find(name)) {
      std::cerr << name << " is in the news provider chain (etc/providers.json): it is polled by `news poll --chain` only\n";
      return 2;
    }
    data::FeedsOwner owner = data::read_feeds_owner(prod_root);
    if(!owner.osa()) {   // one poller per provider: the guard before any fetch (the chain writes the HELD status too)
      Store store(prod_root);
      DisabledFetcher none;
      poll_supplement(*src, none, store, prod_root, {}, now);
      std::cerr << "news poll refused: " << data::kFeedsHeld << (owner.error.empty() ? "" : "; " + owner.error) << "\n";
      return 2;
    }
    src->set_data_root(prod_root);
    LiveKeys keys(prod_root, repo_dir);   // drsecrets / EPDB through etc/key_map.json (news_keys.h)
    if(!keys.ready()) std::cerr << keys.why() << "\n";
    CurlFetcher curl(keys);
    auto f = data::live_rate_gate(curl, prod_root, repo_dir);   // the shared provider rate limits (data/rate_limit.h)
    Store store(prod_root);
    // a source polled more often than once a minute (halts 20 s, sec / wires 30 s) polls again within this run
    int budget = opt.count("--once") ? 0 : opt.count("--for") ? std::max(0, std::atoi(opt["--for"].c_str())) : repeat_budget_sec(*src);
    ChainPoll cp = poll_supplement_repeat(
        *src, *f, store, prod_root, load_watch(watch_now()), budget, []() { return static_cast<Ts>(std::time(nullptr)); },
        [](int sec) { std::this_thread::sleep_for(std::chrono::seconds(sec)); });
    int polls_ran = 0;
    const PollReport *last_ran = nullptr;
    for(const auto &p : cp.polls)
      if(p.ran) {
        polls_ran++;
        last_ran = &p;
      }
    PollReport r = last_ran ? *last_ran : cp.polls.empty() ? PollReport() : cp.polls.back();
    r.source = name;
    if(cp.polls.empty()) r.skipped = cp.cycle.tried.empty() ? "" : cp.cycle.tried.front();
    std::cout << J{{"source", r.source}, {"ran", r.ran}, {"skipped", r.skipped}, {"requests", r.requests}, {"ok", r.ok},
                   {"failed", r.failed}, {"blocked", r.blocked}, {"items", r.items}, {"new", r.added.new_items},
                   {"merged", r.added.merged}, {"error", r.error}, {"polls", polls_ran}}
                     .dump()
              << "\n";
    return r.ran && r.ok == 0 && !r.quota ? 1 : 0;   // the plan's quota used up: a WARN (news_quota_<source>), exit 0
  }
  if(cmd == "stream") return stream_cli(prod_root, repo_dir, jobs, opt.count("--live") > 0);
  if(cmd == "check") {
    std::string staging = opt.count("--staging") ? opt["--staging"] : staging_root(prod_root);
    std::vector<std::string> watched = chain_cfg ? watched_sources(jobs, *chain_cfg, prod_root) : enabled_sources(jobs);
    StaleReport s = check_staleness(prod_root, watched, now);
    std::string wfile = watch_file, werr;
    size_t wsyms = 0;
    if(wfile.empty()) {   // each check (every minute) builds the watch list again (the old OSA: watch_refresh_sec 300 + movers at once)
      wfile = watch_input_path(prod_root);
      if(!write_watch_input(staging_root(prod_root), prod_root, now, &werr, &wsyms)) werr = "watch_input.json not written: " + werr;
    }
    ExportReport e = export_contract(prod_root, staging, wfile, now);
    // A475: the macro calendar's releases reach the cores as bus events at their time. A bad calendar sends nothing
    // here; the manager reports it (macro_calendar.h)
    std::vector<MacroEvent> macro;
    std::vector<std::string> macro_errs, macro_sent;
    if(load_macro_calendar_file(macro_calendar_path(prod_root, repo_dir), macro, macro_errs)) macro_sent = macro_due(staging, macro, now);
    int pruned = Store::prune(prod_root, now);   // news/items keeps 90 days (the old OSA's store; A115)
    J p = J::object();
    for(auto &kv : s.problems) p[kv.first] = kv.second;
    std::cout << J{{"stale", s.stale}, {"reason", s.reason}, {"market_hours", s.market_hours}, {"alerts", s.alerts_written},
                   {"problems", p}, {"exported_lines", e.lines}, {"bus_events", e.bus_events}, {"macro_events", macro_sent}, {"watch", e.watch},
                   {"halts_alert", e.halts_alert}, {"error", e.error}, {"watch_symbols", wsyms}, {"watch_error", werr}, {"pruned_days", pruned},
                   {"providers_error", chain_cfg ? "" : perrs.empty() ? "?" : perrs.front()}}
                     .dump()
              << "\n";
    return 0;
  }
  if(cmd == "sec-tickers") {   // the SEC's CIK -> ticker table (news_sec_tickers.h), job news_sec_tickers
    if(!opt.count("--live") || !job_enabled(jobs, "news_sec_tickers")) {
      std::cerr << "news fetch is disabled: sec-tickers needs --live and the job news_sec_tickers enabled in " << jobs << "\n";
      return 2;
    }
    std::string why;
    if(!osa_owns_feeds(prod_root, why)) {
      std::cerr << "news fetch refused: " << why << "\n";
      return 2;
    }
    if(!data::feed_enabled(prod_root, "news", "sec", &why, repo_dir)) {
      std::cout << J{{"source", "sec"}, {"ok", false}, {"disabled", true}, {"error", "disabled in etc/feeds.json: " + why}}.dump() << "\n";
      return 0;
    }
    LiveKeys keys(prod_root, repo_dir);   // the User-Agent from the key store record news/sec (news_keys.h)
    if(!keys.ready()) std::cerr << keys.why() << "\n";
    CurlFetcher curl(keys);
    auto f = data::live_rate_gate(curl, prod_root, repo_dir);
    int hours = opt.count("--max-age-hours") ? std::max(1, std::atoi(opt["--max-age-hours"].c_str())) : 20;
    SecTickersRefresh r = refresh_sec_tickers(*f, prod_root, now, hours * 3600, 5000, opt.count("--force") > 0);
    std::cout << J{{"source", "sec"}, {"fresh", r.fresh}, {"fetched", r.fetched}, {"written", r.written}, {"status", r.status},
                   {"rows", r.rows}, {"error", r.error}, {"path", sec_tickers_path(prod_root)}}
                     .dump()
              << "\n";
    return r.fresh || r.written ? 0 : 1;
  }
  if(cmd == "watch") {   // build watch_input.json now (news check does it each run) and print its counts
    std::string why;
    size_t n = 0;
    bool ok = write_watch_input(staging_root(prod_root), prod_root, now, &why, &n);
    J doc;
    read_json(watch_input_path(prod_root), doc);
    std::cout << J{{"ok", ok}, {"error", why}, {"path", watch_input_path(prod_root)}, {"symbols", n},
                   {"counts", doc.is_object() && doc.contains("counts") ? doc["counts"] : J::object()},
                   {"skipped", doc.is_object() && doc.contains("skipped") ? doc["skipped"] : J::array()}}
                     .dump()
              << "\n";
    return ok ? 0 : 1;
  }
  if(cmd == "hot") return hot::hot_main(prod_root, jobs, opt, pos, repo_dir);   // news/hot/* (news_hot.h)
  if(cmd == "backcheck") {   // the news_reliable gate (news_backcheck.h): live only for a source whose job is enabled
    std::vector<std::string> live_ok = enabled_sources(jobs);
    if(chain_cfg && job_enabled(jobs, "news_chain"))
      for(const auto &n : source_names())
        if(chain_cfg->find(n)) live_ok.push_back(n);
    LiveKeys keys(prod_root, repo_dir);   // drsecrets / EPDB through etc/key_map.json (news_keys.h)
    if(!keys.ready()) std::cerr << keys.why() << "\n";
    std::vector<std::string> backup_only;   // the chain's free backups: asked only if the chain landed on them
    if(chain_cfg)
      for(const auto &p : chain_cfg->chain)
        if(!p.paid && chain_cfg->poll_all()) backup_only.push_back(p.name);
    return backcheck_main(prod_root, live_ok, watch_now(), opt, keys, repo_dir, backup_only);
  }   // the news_reliable gate (news_backcheck.h)
  if(cmd == "status") {
    std::string t;
    std::cout << (read_text(prod_root + "/news/status.json", t) ? t : "no news/status.json yet\n");
    for(const auto &row : data::read_service_rows(prod_root))
      if(row.service == "news") std::cout << "chain: " << data::row_text(row) << "\n";
    std::vector<std::string> names = source_names();
    names.push_back("email");   // the e-mail reader's own status file (A248)
    for(const auto &n : names) {
      SourceStatus st = load_status(prod_root, n);
      std::cout << n << ": last success " << (st.last_success ? cal::et_iso(st.last_success) : "never") << ", failures in a row "
                << st.failures_in_row << ", new today " << st.new_today << (st.last_error.empty() ? "" : ", last error: " + st.last_error)
                << "\n";
    }
    return 0;
  }
  if(cmd == "replay") {
    std::vector<Recorded> rec;
    std::string why;
    if(!load_recorded(opt["--recorded"], rec, &why)) {
      std::cerr << why << "\n";
      return 1;
    }
    std::vector<std::string> en = opt["--enable"] == "all" ? source_names() : split(opt["--enable"]);
    ReplaySummary s = replay(rec, prod_root, en, opt.count("--now-check") ? std::atoi(opt["--now-check"].c_str()) : 300);
    J by = J::object();
    for(auto &kv : s.new_by_source) by[kv.first] = kv.second;
    if(opt.count("--staging")) export_contract(prod_root, opt["--staging"], "", rec.empty() ? now : rec.back().t);
    std::cout << J{{"responses", s.responses}, {"new", s.new_items}, {"merged", s.merged}, {"duplicates", s.duplicates},
                   {"failures", s.failures}, {"alerts", s.alerts}, {"new_by_source", by}}
                     .dump()
              << "\n";
    return 0;
  }
  if(cmd == "view") {
    if(pos.empty()) return usage();
    NewsView v(prod_root);
    v.refresh(now);
    NewsVerdict r = v.check(pos[0], now, opt.count("--hours") ? std::atoi(opt["--hours"].c_str()) : 24);
    std::cout << J{{"symbol", pos[0]}, {"veto", r.veto}, {"reason", r.reason}, {"stale", r.stale}}.dump() << "\n";
    return 0;
  }
  return usage();
}

}  // namespace osa::news
