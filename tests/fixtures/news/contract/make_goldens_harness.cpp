// SPDX-License-Identifier: GPL-3.0-or-later
// make_goldens_harness.cpp: compiled by make_goldens.sh against the reference engine's own news library (read only,
// in a temporary folder), never part of the twin. It writes this folder's files again with the engine's own
// functions, into OUT_DIR:
//   store_lines.jsonl  each line read (from_line), its id (item_id), rating (rate) and, for a news item from one
//                      source, its tags (tag_text) made by the engine, then written (to_line)
//   bus_lines.jsonl    each line's fields through bus_line
//   wake.json          wake_text of its fields
//   halts_alert.json   halts_alert_text of its fields
//   watch.json         the file read and written by the engine's JSON writer (compact)
#include <fstream>
#include <iostream>
#include <sstream>

#include "json_io.h"
#include "news_contract.h"
#include "news_item.h"
#include "news_rating.h"

using namespace osa;
using namespace osa::news;

static std::string slurp(const std::string &p) {
  std::ifstream f(p, std::ios::binary);
  std::stringstream s;
  s << f.rdbuf();
  return s.str();
}
static std::vector<std::string> lines_of(const std::string &p) {
  std::vector<std::string> out;
  std::stringstream ss(slurp(p));
  std::string l;
  while(std::getline(ss, l))
    if(!l.empty()) out.push_back(l);
  return out;
}
static std::vector<std::string> strs(const OJ &a) {
  std::vector<std::string> v;
  for(const auto &s : a) v.push_back(s.get<std::string>());
  return v;
}
static void put(const std::string &p, const std::string &t) {
  std::ofstream f(p, std::ios::binary);
  f << t;
}

int main(int argc, char **argv) {
  if(argc != 3) {
    std::cerr << "usage: harness FIXTURE_DIR OUT_DIR\n";
    return 64;
  }
  std::string fx = std::string(argv[1]) + "/", out = std::string(argv[2]) + "/";
  std::string t;
  for(const auto &l : lines_of(fx + "store_lines.jsonl")) {
    Item i;
    if(!from_line(l, i)) {
      std::cerr << "not an item: " << l.substr(0, 80) << "\n";
      return 1;
    }
    i.id = item_id(i.title, i.time);
    rate(i);
    if(i.kind == "news" && i.apis.size() <= 1) i.tags = tag_text(i.title + " " + i.summary);
    t += to_line(i) + "\n";
  }
  put(out + "store_lines.jsonl", t);
  t.clear();
  for(const auto &l : lines_of(fx + "bus_lines.jsonl")) {
    OJ j = OJ::parse(l);
    t += bus_line(j["id"], j["time"], j["ts"].get<double>(), j["kind"], strs(j["symbols"]), j["rating"], j["title"],
                  j["source"], j["by"]) + "\n";
  }
  put(out + "bus_lines.jsonl", t);
  OJ w = OJ::parse(slurp(fx + "wake.json"));
  put(out + "wake.json", wake_text(w["time"].get<double>(), w["id"], w["kind"], strs(w["symbols"])));
  OJ h = OJ::parse(slurp(fx + "halts_alert.json"));
  put(out + "halts_alert.json", halts_alert_text(h["at"].get<double>(), h["local"], h["reason"]));
  put(out + "watch.json", OJ::parse(slurp(fx + "watch.json")).dump());
  return 0;
}
