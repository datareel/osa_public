// SPDX-License-Identifier: GPL-3.0-or-later
// osa journal export (A422): the port of the old OSA's journal export. Read only on the cores' files.
#include <algorithm>
#include <cmath>
#include <filesystem>
#include <map>
#include <ostream>

#include "core_admin.h"
#include "docx.h"
#include "gui_model.h"
#include "json_io.h"

namespace osa::admin {
namespace fs = std::filesystem;
using namespace osagui;

namespace {
const char *kGreen = "00803C", *kRed = "C00000", *kGrey = "808080";
std::string clock_of(const std::string &t, const std::string &day) {   // the day itself: only the time
  return t.compare(0, 10, day) == 0 && t.size() >= 19 ? t.substr(11, 8) : t;
}
bool of_day(const std::string &t, const std::string &day) { return t.compare(0, 10, day) == 0; }
std::string field(const J &r, const char *k) { return r.contains(k) && r[k].is_string() ? r[k].get<std::string>() : ""; }
}  // namespace

int journal_export(const ExportOptions &o, std::ostream &out) {
  std::vector<std::string> cores = list_cores(o.data);
  if(!o.core.empty()) {
    if(std::find(cores.begin(), cores.end(), o.core) == cores.end()) {
      out << "no core " << o.core << "\n";
      return 1;
    }
    cores = {o.core};
  }
  const std::string root = o.out_dir.empty() ? o.data + "/journal_exports" : o.out_dir;
  Docx doc;
  doc.heading("Trade journal " + o.day, 1);
  std::vector<std::vector<DocxCell>> summary;
  struct Section {
    std::string core;
    DayTrades t;
    std::vector<TripRow> trips;
    std::vector<FillRow> fills;
    std::map<std::string, int> refused;
    std::vector<J> raw;
  };
  std::vector<Section> all;
  for(const std::string &c : cores) {
    CoreConfig cfg;
    load_core(o.data, c, cfg);
    const std::string hold_dir = o.data + "/cores/" + c + "/hold", day_dir = day_folder(o.data, c, o.day);
    const bool hold = fs::exists(hold_dir + "/journal.jsonl");
    const std::string dir = hold ? hold_dir : day_dir;
    Section s;
    s.core = c;
    s.t = read_day_trades(dir, hold);
    for(const FillRow &f : s.t.fills)
      if(of_day(f.time, o.day)) s.fills.push_back(f);
    for(const TripRow &t : s.t.trips)   // a hold core's journal is every day's: the trips that traded on this one
      if(!hold || of_day(t.opened, o.day) || of_day(t.closed, o.day)) s.trips.push_back(t);
    for(const J &r : read_jsonl(dir + "/journal.jsonl")) {
      if(!of_day(field(r, "time"), o.day) && field(r, "type") != "carry_in") continue;
      if(field(r, "type") == "refused") s.refused[field(r, "reason")]++;
      s.raw.push_back(r);
    }
    if(!s.fills.empty() || !s.trips.empty()) all.push_back(std::move(s));
  }
  if(all.empty()) {
    out << "nothing traded on " << o.day << "\n";
    return 2;
  }
  std::error_code ec;
  if(o.packets) {
    int n = 0;
    const std::string dir = root + "/packets/" + o.day;
    fs::create_directories(dir, ec);
    for(const Section &s : all) {
      std::map<std::string, int> used;
      const std::vector<J> decisions = read_jsonl(day_folder(o.data, s.core, o.day) + "/decisions.jsonl");
      for(const TripRow &t : s.trips) {
        J p{{"schema", "trade_packet/1"}, {"day", o.day}, {"core", s.core}, {"symbol", t.symbol}, {"side", t.side}, {"opened", t.opened},
            {"closed", t.closed}, {"exit", t.exit}, {"shares", t.shares}, {"avg_buy", t.avg_buy}, {"avg_sell", t.avg_sell}, {"pnl", t.pnl},
            {"open", t.open}, {"journal", J::array()}, {"decisions", J::array()}};
        for(const J &r : s.raw)
          if(field(r, "symbol") == t.symbol) p["journal"].push_back(r);
        for(const J &r : decisions)
          if(field(r, "symbol") == t.symbol) p["decisions"].push_back(r);
        std::string hm = t.opened.size() >= 16 && t.opened[10] == 'T' ? t.opened.substr(11, 2) + t.opened.substr(14, 2) : "carried";
        std::string name = s.core + "_" + t.symbol + "_" + hm;
        if(used[name]++) name += "_" + std::to_string(used[name]);
        std::string why;
        if(!atomic_write(dir + "/" + name + ".json", p.dump(1) + "\n", &why)) {
          out << "cannot write " << dir << "/" << name << ".json: " << why << "\n";
          return 1;
        }
        n++;
      }
    }
    out << n << " trade packets\nOUTPUT " << fs::absolute(dir).string() << "\n";
    return 0;
  }

  for(const Section &s : all) {
    double net = 0;
    int w = 0, l = 0, open = 0;
    for(const TripRow &t : s.trips) {
      if(t.open) open++;
      else (t.pnl > 0 ? w : l)++;
      if(!t.open) net += t.pnl;
    }
    summary.push_back({{s.core, ""}, {std::to_string(w + l), ""}, {std::to_string(w), ""}, {std::to_string(l), ""},
                       {w + l ? num(100.0 * w / (w + l), 0) + "%" : "-", ""}, {money(net), net < 0 ? kRed : kGreen}, {std::to_string(open), ""},
                       {std::to_string(s.fills.size()), ""}});
  }
  doc.table({"Core", "Closed trips", "Winners", "Losers", "Win rate", "P&L of closed trips", "Still open", "Fills"}, summary, {3, 2, 2, 2, 2, 3, 2, 2});
  for(const Section &s : all) {
    doc.heading(s.core, 1);
    if(!s.trips.empty()) {
      doc.heading("Round trips", 2);
      std::vector<std::vector<DocxCell>> rows;
      for(const TripRow &t : s.trips) {
        const char *color = t.open ? kGrey : t.pnl < 0 ? kRed : kGreen;
        rows.push_back({{t.symbol, ""}, {t.side, ""}, {clock_of(t.opened, o.day), ""}, {t.open ? "open" : clock_of(t.closed, o.day), ""},
                        {std::to_string(t.shares), ""}, {t.avg_buy > 0 ? num(t.avg_buy, 4) : "-", ""}, {t.avg_sell > 0 ? num(t.avg_sell, 4) : "-", ""},
                        {t.exit, ""}, {t.open && t.pnl == 0 ? "-" : money(t.pnl), color}});
      }
      doc.table({"Symbol", "Side", "Opened", "Closed", "Shares", "Bought at", "Sold at", "Exit", "P&L"}, rows, {2, 1, 3, 3, 2, 2, 2, 2, 2});
    }
    if(!s.fills.empty()) {
      doc.heading("Fills", 2);
      std::vector<std::vector<DocxCell>> rows;
      for(const FillRow &f : s.fills)
        rows.push_back({{clock_of(f.time, o.day), ""}, {f.symbol, ""}, {f.side, ""}, {std::to_string(f.qty), ""}, {num(f.price, 4), ""}, {f.purpose, ""}, {f.tag, ""}});
      doc.table({"Time", "Symbol", "Side", "Shares", "Price", "Purpose", "Tag"}, rows, {2, 2, 1, 2, 2, 2, 2});
    }
    if(!s.refused.empty()) {
      doc.heading("Entries refused by the risk rules", 2);
      std::vector<std::pair<int, std::string>> v;
      for(const auto &kv : s.refused) v.push_back({kv.second, kv.first});
      std::sort(v.rbegin(), v.rend());
      std::vector<std::vector<DocxCell>> rows;
      for(size_t i = 0; i < v.size() && i < 20; i++) rows.push_back({{std::to_string(v[i].first), ""}, {v[i].second, ""}});
      doc.table({"Times", "Reason"}, rows, {1, 9});
    }
  }
  fs::create_directories(root, ec);
  const std::string path = root + "/journal_" + o.day + "_" + (o.core.empty() ? "all" : o.core) + ".docx";
  std::string why;
  if(!atomic_write(path, doc.bytes(), &why)) {
    out << "cannot write " << path << ": " << why << "\n";
    return 1;
  }
  out << "OUTPUT " << fs::absolute(path).string() << "\n";
  return 0;
}

}  // namespace osa::admin
