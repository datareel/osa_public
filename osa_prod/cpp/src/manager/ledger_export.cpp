// SPDX-License-Identifier: GPL-3.0-or-later
// ledger_export.cpp: the old OSA's trade ledgers from osa_prod's journals (ledger_export.h)
#include "ledger_export.h"

#include <charconv>
#include <cmath>
#include <filesystem>
#include <set>

#include "types.h"

namespace osa {

namespace fs = std::filesystem;

namespace {

const char *const PAPER = "trading/webull/paper";       // no-feeds-ok: the old OSA's ledger folder (a file path)
const char *const VIRTUAL = "/trading/webull/virtual";   // no-feeds-ok: the old OSA's ledger folder (a file path)

// a double the way Python's repr writes it (shortest round trip, ".0" on whole numbers)
std::string pyf(double v) {
  if(!std::isfinite(v)) return "null";
  if(v == 0) return std::signbit(v) ? "-0.0" : "0.0";
  char buf[64];
  auto r = std::to_chars(buf, buf + sizeof buf, v, std::chars_format::scientific);
  std::string sci(buf, r.ptr);
  bool neg = sci[0] == '-';
  if(neg) sci.erase(0, 1);
  size_t e = sci.find('e');
  std::string mant = sci.substr(0, e), dig;
  int exp = std::atoi(sci.c_str() + e + 1);
  for(char c : mant)
    if(c != '.') dig.push_back(c);
  std::string out;
  if(exp >= -4 && exp < 16) {
    if(exp >= 0) {
      if(static_cast<int>(dig.size()) <= exp + 1) out = dig + std::string(static_cast<size_t>(exp + 1) - dig.size(), '0') + ".0";
      else out = dig.substr(0, static_cast<size_t>(exp + 1)) + "." + dig.substr(static_cast<size_t>(exp + 1));
    } else out = "0." + std::string(static_cast<size_t>(-exp - 1), '0') + dig;
  } else {
    out = dig.substr(0, 1) + (dig.size() > 1 ? "." + dig.substr(1) : "") + "e" + (exp < 0 ? "-" : "+") +
          (std::abs(exp) < 10 ? "0" : "") + std::to_string(std::abs(exp));
  }
  return neg ? "-" + out : out;
}
std::string str(const std::string &s) { return J(s).dump(-1, ' ', true, J::error_handler_t::replace); }
std::string px_or_null(Px p) { return p > 0 ? pyf(dollars(p)) : "null"; }
double round4(double x) { return std::round(x * 10000) / 10000; }

struct Ord {
  std::string coid, symbol, side;   // side as written ("BUY" for a cover on the short ledger)
  bool shorts = false;
  Qty qty = 0, cum = 0;
  double cost = 0;                  // filled shares x price, dollars
  bool done = false;
};

std::string leg_of(const std::string &purpose, bool shorts) {
  std::string p = purpose == "entry" ? "b" : purpose == "target" ? "xt" : purpose == "stop" ? "xs" : purpose == "flatten" ? "f" : "x";
  return (shorts ? "s" : "") + p;
}

}  // namespace

LedgerText ledger_from_journal(const std::vector<J> &journal, const std::string &day) {
  LedgerText out;
  std::string ymd = day.size() == 10 ? day.substr(2, 2) + day.substr(5, 2) + day.substr(8, 2) : day;
  std::map<std::uint64_t, Ord> orders;
  int synthetic = 0;
  auto emit = [&](const Ord &o, const std::string &line) { (o.shorts ? out.shorts : out.main) += line + "\n"; };
  auto placed = [&](const Ord &o, const std::string &time, const std::string &otype, Qty qty, Px limit, Px stop,
                    const std::string &purpose) {
    std::string l = "{\"time\": " + str(time) + ", \"event\": \"placed\", \"intent\": {\"ticker\": " + str(o.symbol) +
                    ", \"leg\": " + str(leg_of(purpose, o.shorts)) + ", \"side\": " + str(o.side) + ", \"order_type\": " +
                    str(otype) + ", \"quantity\": " + std::to_string(qty) + ", \"client_order_id\": " + str(o.coid) +
                    ", \"limit_price\": " + px_or_null(limit) + ", \"stop_price\": " + px_or_null(stop) +
                    ", \"combo_type\": \"NORMAL\", \"combo_id\": \"\", \"purpose\": " + str(purpose == "entry" ? "entry" : "exit") +
                    ", \"session\": \"CORE\"}, \"order_id\": " + str("VIRT-" + o.coid) + (o.shorts ? ", \"side\": \"short\"" : "") + "}";
    emit(o, l);
    out.placed++;
  };
  auto status = [&](const Ord &o, const std::string &time, const std::string &st) {
    std::string l = "{\"time\": " + str(time) + ", \"event\": \"status\", \"client_order_id\": " + str(o.coid) + ", \"ticker\": " +
                    str(o.symbol) + (o.shorts ? ", \"side\": \"short\"" : "") + ", \"status\": " + str(st) +
                    ", \"filled_qty\": " + pyf(static_cast<double>(o.cum)) + ", \"filled_price\": " +
                    (o.cum > 0 ? pyf(round4(o.cost / static_cast<double>(o.cum))) : "null") + ", \"order_id\": " +
                    str("VIRT-" + o.coid) + "}";
    emit(o, l);
    out.status++;
  };
  auto make = [&](const std::string &symbol, const std::string &side, std::uint64_t id, const std::string &tag) {
    Ord o;
    o.symbol = symbol;
    o.shorts = side == "SHORT" || side == "COVER";
    o.side = side == "COVER" ? "BUY" : side;
    o.coid = "osa" + ymd + symbol + tag + std::to_string(id);
    return o;
  };
  for(const J &r : journal) {
    std::string type = r.value("type", ""), time = r.value("time", "");
    if(type == "order") {
      std::uint64_t id = r.value("id", static_cast<std::uint64_t>(0));
      std::string purpose = r.value("purpose", "entry");
      Ord o = make(r.value("symbol", ""), r.value("side", ""), id, leg_of(purpose, false));
      o.qty = r.value("qty", static_cast<Qty>(0));
      std::string ot = r.value("otype", "LIMIT");
      placed(o, time, ot == "STOP" ? "STOP_LOSS" : ot, o.qty, r.value("limit", static_cast<Px>(0)), r.value("stop", static_cast<Px>(0)),
             purpose);
      orders[id] = o;
    } else if(type == "fill") {
      std::uint64_t id = r.value("id", static_cast<std::uint64_t>(0));
      Qty q = r.value("qty", static_cast<Qty>(0));
      Px p = r.value("price", static_cast<Px>(0));
      auto it = orders.find(id);
      if(id == 0 || it == orders.end()) {   // a day-end fill with no order: its own MARKET order, filled at once
        Ord o = make(r.value("symbol", ""), r.value("side", ""), static_cast<std::uint64_t>(++synthetic), "e");
        o.qty = q;
        placed(o, time, "MARKET", q, 0, 0, "flatten");
        o.cum = q;
        o.cost = dollars(p) * static_cast<double>(q);
        o.done = true;
        status(o, time, "FILLED");
        continue;
      }
      Ord &o = it->second;
      o.cum += q;
      o.cost += dollars(p) * static_cast<double>(q);
      o.done = o.cum >= o.qty;
      status(o, time, o.done ? "FILLED" : "PARTIAL_FILLED");
    } else if(type == "cancel") {
      auto it = orders.find(r.value("id", static_cast<std::uint64_t>(0)));
      if(it == orders.end() || it->second.done) continue;
      it->second.done = true;
      status(it->second, time, "CANCELLED");
    }
  }
  return out;
}

std::map<std::string, std::string> ledger_folders(const std::map<std::string, CoreConfig> &cores, const std::string &production,
                                                  std::vector<std::string> &notes) {
  std::map<std::string, std::string> out;
  std::map<std::string, std::vector<std::string>> by_folder;
  for(const auto &kv : cores) {
    const CoreConfig &c = kv.second;
    if(is_hold_model(c.model)) continue;
    if(kv.first == production) {
      by_folder[PAPER].push_back(kv.first);
      continue;
    }
    if(c.osa_core.empty()) {
      notes.push_back(kv.first + ": osa_core \"\" is the production root's; no ledger (only the production core writes it)");
      continue;
    }
    by_folder["cores/" + c.osa_core + VIRTUAL].push_back(kv.first);
  }
  for(const auto &kv : by_folder) {
    std::string pick;
    if(kv.first == PAPER) pick = production;
    else if(kv.second.size() == 1) pick = kv.second[0];
    else
      for(const std::string &n : kv.second)
        if(kv.first == "cores/" + n + VIRTUAL) pick = n;
    for(const std::string &n : kv.second)
      if(n != pick) notes.push_back(n + ": " + kv.first + " is written by " + (pick.empty() ? std::string("no core (several name it)") : pick));
    if(!pick.empty()) out[pick] = kv.first;
  }
  return out;
}

bool write_ledger(const std::string &journal_path, const std::string &root, const std::string &folder, const std::string &day,
                  std::string *why) {
  LedgerText t = ledger_from_journal(read_jsonl(journal_path), day);
  bool ok = true;
  for(const auto &f : {std::make_pair(day + ".jsonl", &t.main), std::make_pair(day + "_short.jsonl", &t.shorts)}) {
    std::string path = (fs::path(root) / folder / f.first).string(), old;
    bool have = read_text(path, old);
    if(f.second->empty() && !have) continue;
    if(have && old == *f.second) continue;
    ok = atomic_write(path, *f.second, why) && ok;
  }
  return ok;
}

}  // namespace osa
