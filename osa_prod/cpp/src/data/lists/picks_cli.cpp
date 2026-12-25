// SPDX-License-Identifier: GPL-3.0-or-later
// osa_services lists picks: the hot picks from the command line (docs/lists.md "Hot picks"). Writes only
// <staging>/picks (requests.jsonl, active.json); no key, no fetch.
//
//   osa_services lists picks add TICKER [--reason TEXT] [--expires day|pre|regular|post|ISO] [--size-factor F]
//                         [--sessions pre,regular,post] [--priority N] [--side long|short] [--user NAME] [--json]
//   osa_services lists picks remove [TICKER] [--id ID] [--reason TEXT] [--expires ...] [--user NAME] [--json]
//   osa_services lists picks list [--all] [--json]
//   osa_services lists picks expire
// Common: --staging DIR (default $OSA_PROD_DATA/staging/osa_data), --now ISO (the clock, naive US Eastern; tests).
// Exit 0 done, 64 a bad request or usage, 1 a file error.
#include "picks_cli.h"

#include <cmath>
#include <cstdlib>
#include <iostream>
#include <map>
#include <set>

#include "calendar.h"
#include "picks.h"

namespace osa::lists {

namespace P = picks;

namespace {

int usage() {
  std::cerr << "usage: osa_services lists picks add TICKER [--reason TEXT] [--expires day|pre|regular|post|ISO] [--size-factor F]\n"
               "                               [--sessions pre,regular,post] [--priority N] [--side long|short] [--user NAME] [--json]\n"
               "       osa_services lists picks remove [TICKER] [--id ID] [--reason TEXT] [--expires ...] [--user NAME] [--json]\n"
               "       osa_services lists picks list [--all] [--json] | expire        (+ --staging DIR, --now ISO)\n";
  return 64;
}

std::string s_of(const OJ &p, const char *k) {
  auto it = p.find(k);
  if(it == p.end() || it->is_null()) return "";
  return it->is_string() ? it->get<std::string>() : it->dump();
}

}  // namespace

int picks_main(int argc, char **argv, const std::string &staging) {
  if(argc < 1) return usage();
  std::string cmd = argv[0];
  std::map<std::string, std::string> opt;
  std::set<std::string> flags;
  std::vector<std::string> pos;
  static const std::set<std::string> VALUED = {"--reason", "--expires", "--size-factor", "--sessions", "--priority", "--side",
                                               "--user",   "--id",      "--staging",     "--now"};
  for(int i = 1; i < argc; i++) {
    std::string a = argv[i];
    if(a == "--json" || a == "--all") { flags.insert(a); continue; }
    if(VALUED.count(a)) {
      if(i + 1 >= argc) { std::cerr << "error: argument " << a << ": expected one argument\n"; return 64; }
      opt[a] = argv[++i];
      continue;
    }
    if(!a.empty() && a[0] == '-') { std::cerr << "error: unknown option " << a << "\n"; return usage(); }
    pos.push_back(a);
  }
  auto o = [&](const char *k, const std::string &d) { auto it = opt.find(k); return it == opt.end() ? d : it->second; };
  std::string folder = (opt.count("--staging") ? opt["--staging"] : staging) + "/picks";
  P::Naive now = P::naive_of((Ts)std::time(nullptr));
  if(opt.count("--now")) {
    auto t = P::parse_naive(opt["--now"]);
    if(!t) { std::cerr << "error: --now: an ISO time (naive US Eastern)\n"; return 64; }
    now = *t;
  }
  try {
    if(cmd == "add") {
      if(pos.size() != 1) { std::cerr << "error: add: one ticker\n"; return 64; }
      P::RequestArgs a;
      a.ticker = pos[0];
      a.action = "add";
      a.side = o("--side", "long");
      a.reason = o("--reason", "");
      a.source = P::manual_source(o("--user", ""));
      a.expires = o("--expires", "day");
      a.sessions = o("--sessions", "");
      a.id_suffix = std::getenv("OSA_PICKS_TEST_ID") ? std::getenv("OSA_PICKS_TEST_ID") : "";
      if(opt.count("--size-factor")) {
        double v;
        if(!parse_float_text(opt["--size-factor"], v)) throw P::PickError("size factor " + opt["--size-factor"] + " is not a number");
        a.size_factor = v;
      }
      if(opt.count("--priority")) {
        std::string t = py_strip(opt["--priority"]);
        char *end = nullptr;
        long long v = std::strtoll(t.c_str(), &end, 10);
        if(t.empty() || !end || *end) throw P::PickError("priority " + opt["--priority"] + " is not a whole number");
        a.priority = v;
      }
      OJ req = P::make_request(a, now);
      P::append(folder, {req}, now);
      if(flags.count("--json")) std::cout << P::request_line(req);
      else {
        std::cout << "added " << s_of(req, "ticker") << " (" << s_of(req, "source") << ", until " << s_of(req, "expires_at") << ", id "
                  << s_of(req, "id") << ")\n";
        if(req["size_factor"].get<double>() > 1)
          std::cout << "note: a size factor above 1 is capped by the trade setting pick_size_factor_max (default 1)\n";
        if(s_of(req, "side") != "long") std::cout << "note: short picks are recorded but not traded yet\n";
      }
      return 0;
    }
    if(cmd == "remove") {
      if(pos.size() > 1) return usage();
      P::RequestArgs a;
      a.ticker = pos.empty() ? "" : pos[0];
      a.target_id = o("--id", "");
      if(a.ticker.empty() && a.target_id.empty()) throw P::PickError("remove: a ticker or --id");
      a.action = "remove";
      a.reason = o("--reason", "");
      a.source = P::manual_source(o("--user", ""));
      a.expires = o("--expires", "day");
      a.id_suffix = std::getenv("OSA_PICKS_TEST_ID") ? std::getenv("OSA_PICKS_TEST_ID") : "";
      OJ req = P::make_request(a, now);
      P::append(folder, {req}, now);
      if(flags.count("--json")) std::cout << P::request_line(req);
      else {
        std::string what = s_of(req, "ticker");
        if(what.empty()) what = s_of(req, "target_id");
        std::cout << "removed " << what << " (feeds kept out until " << s_of(req, "expires_at") << ")\n";
      }
      return 0;
    }
    if(!pos.empty()) return usage();
    if(cmd == "expire") {
      OJ before = P::read_active(folder);
      OJ doc = P::write_active(folder, now);
      std::set<std::string> was, is;
      if(before.contains("picks") && before["picks"].is_array())
        for(auto &p : before["picks"]) was.insert(s_of(p, "ticker"));
      for(auto &p : doc["picks"]) is.insert(s_of(p, "ticker"));
      std::string gone;
      for(auto &t : was)
        if(!is.count(t)) gone += (gone.empty() ? "" : ", ") + t;
      std::cout << doc["counts"]["active"].get<long long>() << " active, expired or removed since the last fold: "
                << (gone.empty() ? "none" : gone) << "\n";
      return 0;
    }
    if(cmd == "list") {
      std::vector<std::string> warns;
      auto reqs = P::read_requests(folder, &warns);
      for(auto &w : warns) std::cerr << w << "\n";
      P::Fold st = P::fold_state(reqs, now);
      if(flags.count("--json")) {
        OJ d = OJ::object();
        d["now"] = P::iso(now);
        d["picks"] = OJ::array();
        for(auto &p : st.picks) d["picks"].push_back(p);
        d["blocked"] = st.blocked;
        std::cout << py_dumps_ordered(d, 1) << "\n";
        return 0;
      }
      std::cout << st.picks.size() << " active hot pick(s) at " << P::iso(now) << " (" << folder << "):\n";
      for(auto &p : st.picks) std::cout << P::list_line(p) << "\n";
      if(!st.blocked.empty()) {
        std::string b;
        for(auto it = st.blocked.begin(); it != st.blocked.end(); ++it)
          b += (b.empty() ? "" : ", ") + it.key() + " until " + it.value().get<std::string>().substr(11, 5);
        std::cout << "kept out of the feeds (manual remove): " << b << "\n";
      }
      if(flags.count("--all")) {
        std::string day = P::iso(now).substr(0, 10);
        std::cout << "today's requests:\n";
        auto pad = [](std::string x, size_t w) {
          while(x.size() < w) x += ' ';
          return x;
        };
        for(auto &q : reqs) {
          std::string c = s_of(q, "created");
          if(c.rfind(day, 0) != 0) continue;
          std::string t = s_of(q, "ticker");
          if(t.empty()) t = s_of(q, "target_id");
          std::cout << "  " << c.substr(11) << " " << pad(s_of(q, "action"), 6) << " " << pad(t, 6) << " " << s_of(q, "source") << " "
                    << s_of(q, "reason") << "\n";
        }
      }
      return 0;
    }
    return usage();
  } catch(const P::PickError &e) {
    std::cerr << "error: " << e.what() << "\n";
    return 64;
  } catch(const std::exception &e) {
    std::cerr << "error: " << e.what() << "\n";
    return 1;
  }
}

}  // namespace osa::lists
