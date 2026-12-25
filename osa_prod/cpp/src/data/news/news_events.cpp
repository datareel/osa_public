// SPDX-License-Identifier: GPL-3.0-or-later
#include "news_events.h"

#include <unistd.h>

#include <algorithm>
#include <atomic>
#include <ctime>
#include <iostream>
#include <sstream>

#include "calendar.h"
#include "json_io.h"
#include "news_contract.h"
#include "picks.h"

namespace osa::news {

std::string send_event(const std::string &root, const BusEvent &e, Ts now, std::string *why) {
  static std::atomic<unsigned> seq{0};
  std::string id = std::to_string(static_cast<long long>(now) * 1000) + "-" + std::to_string(::getpid()) + "-e" + std::to_string(seq++);
  std::string line = bus_line(id, iso_utc(now), static_cast<double>(now), e.kind, e.symbols, e.rating, e.title, e.source, e.by);
  FileMark m;
  if(!locked_read_append(root + "/news/bus/events.jsonl", m, [&](const std::string &, bool) { return line + "\n"; }, why)) return "";
  atomic_write(root + "/news/bus/wake", wake_text(static_cast<double>(now), id, e.kind, e.symbols));
  return id;
}

std::vector<std::string> macro_due(const std::string &root, const std::vector<MacroEvent> &all, Ts now, int window_min) {
  std::vector<std::string> out;
  std::string path = root + "/news/bus/macro_sent.json";
  J sent = J::object();
  bool loaded = false;
  for(const MacroEvent &e : all) {
    if(now < e.at || now >= e.at + window_min * 60) continue;
    if(!loaded) {
      if(!read_json(path, sent) || !sent.is_object()) sent = J::object();
      loaded = true;
    }
    std::string key = e.date + " " + e.name;
    if(sent.contains(key)) continue;
    BusEvent b;
    b.kind = "macro";
    b.title = e.name + " released " + e.time + " ET";
    b.source = "macro_calendar";
    b.by = "osa_news";
    std::string id = send_event(root, b, now);
    if(id.empty()) continue;   // the next minute tries again
    sent[key] = id;
    std::string oldest = cal::iso(cal::to_et(now - 60 * 86400).date);
    for(auto it = sent.begin(); it != sent.end();) it = it.key().substr(0, 10) < oldest ? sent.erase(it) : std::next(it);
    atomic_write(path, sent.dump(1) + "\n");
    out.push_back(b.title);
  }
  return out;
}

namespace {
int event_usage() {
  std::cerr << "usage: osa_services news event --text \"what happened\" [--symbols A,B] [--kind manual|misc|macro|news|halt|...]\n"
               "                            [--rating up_lot|down_lot|...] [--no-pick]\n"
               "       osa_services news event list [--day YYYY-MM-DD]\n";
  return 64;
}
int list_events(const std::string &root, const std::string &day) {
  std::string text;
  read_text(root + "/news/bus/events.jsonl", text);
  std::stringstream ss(text);
  std::string line;
  while(std::getline(ss, line)) {
    J j = J::parse(line, nullptr, false);
    if(!j.is_object() || !j.contains("ts") || !j["ts"].is_number()) continue;
    cal::EtTime t = cal::to_et(static_cast<Ts>(j["ts"].get<double>()));
    if(cal::iso(t.date) != day) continue;
    auto s = [&](const char *k) { return j.contains(k) && j[k].is_string() ? j[k].get<std::string>() : std::string(); };
    std::string syms;
    if(j.contains("symbols") && j["symbols"].is_array())
      for(const J &x : j["symbols"])
        if(x.is_string()) syms += (syms.empty() ? "" : " ") + x.get<std::string>();
    std::cout << cal::hhmm(t.minute) << "  " << s("kind") << "  " << (syms.empty() ? "-" : syms) << "  " << s("rating") << "  "
              << s("title").substr(0, 100) << "\n";
  }
  return 0;
}
}  // namespace

int event_main(int argc, char **argv) {
  std::string prod_root = data_root();
  if(prod_root.empty()) {
    std::cerr << "osa_services news event: $OSA_PROD_DATA is not set (osa_prod never guesses its data root)\n";
    return 2;
  }
  std::string root = staging_root(prod_root);
  Ts now = static_cast<Ts>(std::time(nullptr));
  BusEvent e;
  bool pick = true, list = false;
  std::string day = cal::iso(cal::to_et(now).date), symbols;
  for(int i = 0; i < argc; i++) {
    std::string a = argv[i];
    if(a == "list" && i == 0) list = true;
    else if(a == "--no-pick") pick = false;
    else if(i + 1 >= argc) return event_usage();
    else if(a == "--text") e.title = argv[++i];
    else if(a == "--symbols" || a == "--symbol") symbols += std::string(argv[++i]) + ",";
    else if(a == "--kind") e.kind = argv[++i];
    else if(a == "--rating") e.rating = argv[++i];
    else if(a == "--day") day = argv[++i];
    else return event_usage();
  }
  if(list) return list_events(root, day);
  auto blank = [](const std::string &s) { return s.find_first_not_of(" \t\r\n") == std::string::npos; };
  if(blank(e.title) || blank(e.kind)) return event_usage();
  std::transform(e.kind.begin(), e.kind.end(), e.kind.begin(), [](unsigned char c) { return std::tolower(c); });
  std::stringstream ss(symbols);
  std::string w;
  while(std::getline(ss, w, ',')) {
    if(blank(w)) continue;
    try {
      w = lists::picks::normalize_ticker(w);
    } catch(const std::exception &x) {
      std::cerr << "osa_services news event: " << x.what() << "\n";
      return 64;
    }
    if(std::find(e.symbols.begin(), e.symbols.end(), w) == e.symbols.end()) e.symbols.push_back(w);
  }
  std::string why, id = send_event(root, e, now, &why);
  if(id.empty()) {
    std::cerr << "osa_services news event: not sent: " << why << "\n";
    return 1;
  }
  std::cout << "event " << id << " sent to every core: " << e.kind << ": " << e.title << "\n";
  if(e.symbols.empty() || !pick) return 0;
  try {   // the next SIP run analyzes them, as the old OSA's did
    std::vector<OJ> reqs;
    lists::picks::Naive t = lists::picks::naive_of(now);
    for(const auto &s : e.symbols) reqs.push_back(lists::picks::hot_pick(s, "event: " + e.title, "event", t));
    lists::picks::append(root + "/picks", reqs, t);
    std::cout << "picked for the day:" << [&] { std::string o; for(auto &s : e.symbols) o += " " + s; return o; }() << "\n";
  } catch(const std::exception &x) {
    std::cerr << "osa_services news event: sent, but no pick was added: " << x.what() << "\n";
    return 1;
  }
  return 0;
}

}  // namespace osa::news
