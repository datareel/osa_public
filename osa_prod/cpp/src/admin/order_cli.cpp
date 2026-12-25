// SPDX-License-Identifier: GPL-3.0-or-later
// osa order: the owner's manual orders from a command line (over ssh, with no window), A443. It writes the same request
// files as the manual trade window through the same functions (gui_model.h build_manual_request / write_manual_request),
// so the manager runs them through the core's own risk gate and nothing here reaches a broker.
#include <algorithm>
#include <chrono>
#include <cmath>
#include <cctype>
#include <cstdlib>
#include <ctime>
#include <iostream>
#include <map>
#include <random>
#include <thread>

#include "calendar.h"
#include "core_admin.h"
#include "gui_model.h"
#include "manual_check.h"

namespace osa::admin {

namespace {
struct Sent {
  std::string core, id;
};

bool send(const OrderOptions &o, osagui::ManualOrder t, std::ostream &out, std::vector<Sent> &sent) {
  static std::mt19937 rng{std::random_device{}()};
  osagui::LivePrice live = osagui::live_price(o.data, o.osa_data, t.core, t.symbol, o.now);
  if(t.last <= 0) t.last = live.price;   // a buy with no limit is checked against it
  J req;
  std::vector<std::string> errors;
  if(!osagui::build_manual_request(o.data, t, o.now, rng() & 0xffff, req, errors)) {
    for(const auto &e : errors) out << t.core << ": refused: " << e << "\n";
    return false;
  }
  if(o.action != "flatten-all")   // A464: said, never refused
    for(const std::string &n : osagui::ticket_notes(o.data, t, live, o.now)) out << t.core << ": note: " << n << "\n";
  std::string path, why;
  if(!osagui::write_manual_request(o.data, req, path, &why)) {
    out << t.core << ": not written: " << why << "\n";
    return false;
  }
  out << t.core << ": " << t.action << (t.symbol.empty() ? "" : " " + t.symbol) << " asked for (" << req["id"].get<std::string>() << ")\n";
  sent.push_back({t.core, req["id"].get<std::string>()});
  return true;
}

// waits for the manager's answers; false when one was refused, failed or did not come
bool answers(const OrderOptions &o, std::vector<Sent> sent, std::ostream &out) {
  auto end = std::chrono::steady_clock::now() + std::chrono::seconds(o.wait_sec);
  bool ok = true;
  while(!sent.empty()) {
    for(size_t i = sent.size(); i-- > 0;)
      for(const auto &r : osagui::read_manual(o.data, sent[i].core))
        if(r.done && r.id == sent[i].id) {
          out << sent[i].core << ": " << r.status << ": " << r.reason << "\n";
          // a flat core refuses a flatten with "nothing held or working": for flatten-all that core is done
          bool flat = o.action == "flatten-all" && r.reason.find("nothing held") != std::string::npos;
          if(r.status != "placed" && r.status != "done" && !flat) ok = false;
          sent.erase(sent.begin() + static_cast<long>(i));
          break;
        }
    if(sent.empty() || std::chrono::steady_clock::now() >= end) break;
    std::this_thread::sleep_for(std::chrono::seconds(1));
  }
  for(const auto &s : sent) out << s.core << ": no answer yet to " << s.id << " (osa order list " << s.core << ")\n";
  return ok && sent.empty();
}
}  // namespace

int order(const OrderOptions &o, std::ostream &out) {
  std::vector<Sent> sent;
  bool ok = true;
  if(o.action == "list") {
    for(const std::string &core : osagui::list_cores(o.data)) {
      if(!o.ticket.core.empty() && core != o.ticket.core) continue;
      size_t n = 0;
      for(const auto &r : osagui::read_manual(o.data, core)) {
        if(++n > 20) break;
        if(n == 1)
          for(const std::string &c : osagui::read_controls(o.data, core, o.now)) out << core << "  in force: " << c << "\n";
        out << core << "  " << r.created << "  " << r.action << " " << r.symbol << (r.size.empty() ? "" : " " + r.size)
            << (r.limit.empty() ? "" : " @ " + r.limit) << "  " << r.status << (r.reason.empty() ? "" : ": " + r.reason) << "\n";
      }
    }
    return 0;
  }
  if(o.action == "flatten-all") {
    // HALT first, so nothing is bought while the sales go out; it stops entries only (docs/live_path.md)
    if(o.halt) {
      std::string err;
      if(!osagui::halt_all(o.data, "osa order flatten-all --halt", o.now, err)) {
        out << "HALT not set: " << err << "\n";
        ok = false;   // the sales still go: they are what was asked for
      } else out << "HALT is on: no core opens a new entry until osa broker resume --confirm RESUME\n";
    }
    size_t n = 0;
    for(const std::string &core : osagui::list_cores(o.data)) {
      osagui::ManualOrder t = o.ticket;
      t.core = core;
      t.action = "flatten";
      t.symbol.clear();
      n++;
      ok = send(o, t, out, sent) && ok;   // one refused core never stops the others
    }
    if(!n) {
      out << "no cores under " << o.data << "\n";
      return 1;
    }
  } else {
    ok = send(o, o.ticket, out, sent);
  }
  if(o.wait_sec > 0 && !sent.empty()) {
    ok = answers(o, sent, out) && ok;
  } else if(!sent.empty()) {
    out << "a day core acts on it at its next minute of 04:00-20:00 ET, a hold core sells at the next open\n";
  }
  return ok ? 0 : 1;
}

int main_order(int argc, char **argv) {
  auto usage = [] {
    std::cerr << "usage: osa order buy|short CORE SYMBOL (--shares N | --dollars N) --stop P [--limit P] [--target P] [--note TEXT] [--wait SEC]\n"
                 "       osa order sell CORE SYMBOL [--shares N] [--limit P] [--note TEXT] [--wait SEC]\n"
                 "       osa order cancel CORE SYMBOL | flatten CORE [SYMBOL] | list [CORE]\n"
                 "       osa order levels CORE SYMBOL [--stop P] [--target P]             a held position's new stop or target\n"
                 "       osa order pause|resume CORE [all|pre|regular|post]               no new entries (a TAM / FAM core: all)\n"
                 "       osa order block|unblock CORE SYMBOL | size CORE [SYMBOL] --percent N\n"
                 "       osa order flatten-all --confirm SELL [--halt] [--wait SEC]      every position of every core\n";
    return 64;
  };
  OrderOptions o;
  const char *d = std::getenv("OSA_PROD_DATA");
  o.data = d ? d : "";
  if(o.data.empty()) {
    std::cerr << "osa order: set OSA_PROD_DATA (the data root)\n";
    return 64;
  }
  o.osa_data = osagui::default_osa_data_dir();
  if(argc < 3) return usage();
  o.now = static_cast<Ts>(::time(nullptr));
  o.action = argv[2];
  std::vector<std::string> words;
  std::map<std::string, std::string> opt;
  for(int i = 3; i < argc; i++) {
    std::string a = argv[i];
    if(a == "--halt") o.halt = true;
    else if(a.rfind("--", 0) == 0) {
      static const std::vector<std::string> known = {"--shares", "--dollars", "--stop", "--limit", "--target", "--percent", "--note", "--wait", "--confirm"};
      if(std::find(known.begin(), known.end(), a) == known.end() || i + 1 >= argc) return usage();
      opt[a.substr(2)] = argv[++i];
    } else words.push_back(a);
  }
  osagui::ManualOrder &t = o.ticket;
  bool numbers = true;
  auto num = [&](const char *k) {
    if(!opt.count(k)) return 0.0;
    std::vector<double> v;
    if(!osagui::parse_prices(opt[k], v) || v.size() != 1 || !(v[0] > 0)) {
      std::cerr << "osa order: --" << k << " needs a number over 0\n";
      numbers = false;
      return 0.0;
    }
    return v[0];
  };
  double shares = num("shares"), wait = num("wait");
  t.dollars = num("dollars");
  t.limit = num("limit");
  t.stop = num("stop");
  t.target = num("target");
  t.percent = num("percent");
  t.note = opt.count("note") ? opt["note"] : "osa order";
  t.action = o.action;
  if(numbers && shares != std::floor(shares)) {
    std::cerr << "osa order: --shares needs a whole number\n";
    numbers = false;
  }
  if(!numbers) return 64;
  t.shares = static_cast<long long>(std::min(shares, 1e9));
  o.wait_sec = static_cast<int>(std::min(wait, 3600.0));
  if(!words.empty()) t.core = words[0];
  const bool pause = o.action == "pause" || o.action == "resume";
  if(pause && words.size() > 1) t.session = words[1];
  if(!pause && words.size() > 1)
    for(char ch : words[1]) t.symbol += static_cast<char>(std::toupper(static_cast<unsigned char>(ch)));
  size_t lo = 2, hi = 2;
  if(o.action == "flatten" || o.action == "size" || pause) lo = 1;
  else if(o.action == "list") lo = 0, hi = 1;
  else if(o.action == "flatten-all") lo = hi = 0;
  else if(o.action != "buy" && o.action != "short" && o.action != "sell" && o.action != "cancel" && o.action != "levels" &&
          o.action != "block" && o.action != "unblock") return usage();
  if(words.size() < lo || words.size() > hi || (o.halt && o.action != "flatten-all")) return usage();
  if(o.action == "flatten-all" && (!opt.count("confirm") || opt["confirm"] != "SELL")) {
    std::cerr << "osa order flatten-all sells every position of every core: add --confirm SELL\n";
    return 64;
  }
  return order(o, std::cout);
}

}  // namespace osa::admin
