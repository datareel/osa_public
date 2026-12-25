// SPDX-License-Identifier: GPL-3.0-or-later
#include "prod_review.h"

#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <set>
#include <vector>

#include "calendar.h"
#include "session.h"

namespace osa {

// A408: one line per kind of reason. The text after the first "; " says how the row was adjusted, not why it was
// refused, and the row's own numbers and ticker made every refusal its own reason (489 of them on 12/22: 90 KB of the
// day's report); both are in the journal and the decisions
std::string refusal_kind(const std::string &symbol, const std::string &reason) {
  std::string s = reason.substr(0, reason.find("; ")), o;
  for(size_t i = 0; i < s.size();) {
    bool word = i == 0 || !std::isalnum(static_cast<unsigned char>(s[i - 1]));
    if(word && !symbol.empty() && s.compare(i, symbol.size(), symbol) == 0 &&
       (i + symbol.size() == s.size() || !std::isalnum(static_cast<unsigned char>(s[i + symbol.size()])))) {
      o += "(ticker)";
      i += symbol.size();
    } else if(word && std::isdigit(static_cast<unsigned char>(s[i]))) {
      size_t e = i;
      while(e < s.size() && (std::isdigit(static_cast<unsigned char>(s[e])) ||
                             ((s[e] == '.' || s[e] == ',') && e + 1 < s.size() && std::isdigit(static_cast<unsigned char>(s[e + 1])))))
        e++;
      o += "N";
      i = e;
    } else {
      o += s[i++];
    }
  }
  return o.empty() ? "(no reason given)" : o;
}

J refused_by_reason(const std::string &folder) {
  std::set<std::pair<std::string, std::string>> seen;   // (symbol, reason)
  for(const J &r : read_jsonl(folder + "/journal.jsonl"))
    if(r.value("type", "") == "refused" && r.value("purpose", "") == "entry")
      seen.insert({r.value("symbol", ""), refusal_kind(r.value("symbol", ""), r.value("reason", ""))});
  for(const J &r : read_jsonl(folder + "/decisions.jsonl"))
    if(r.value("result", "") == "refused") seen.insert({r.value("symbol", ""), refusal_kind(r.value("symbol", ""), r.value("why", ""))});
  J out = J::object();
  for(const auto &x : seen) {
    out[x.second] = out.value(x.second, 0) + 1;   // tickers refused for it, each counted once
  }
  return out;
}

J filter_values(const std::string &prod_data, const std::string &day) {
  std::ifstream f((std::filesystem::path(prod_data) / "learning" / "refused_value_by_day.csv").string());
  if(!f) return J(nullptr);
  J out = J::object();
  std::string line;
  std::getline(f, line);   // day,core,reason,refused,scored,sum_r,avg_r,sum_dollars,verdict
  while(std::getline(f, line)) {
    if(line.rfind(day + ",", 0) != 0) continue;
    // the day and the core hold no comma; the reason may be quoted, so the last six cells are read from the end
    const size_t c = line.find(',', day.size() + 1);
    std::vector<std::string> tail;
    size_t end = line.size();
    while(tail.size() < 6 && end != std::string::npos && end > c) {
      const size_t b = line.rfind(',', end - 1);
      if(b == std::string::npos || b < c) break;
      tail.push_back(line.substr(b + 1, end - b - 1));
      end = b;
    }
    if(c == std::string::npos || tail.size() < 6) continue;
    const std::string core = line.substr(day.size() + 1, c - day.size() - 1), verdict = tail[0];
    const double sum = std::atof(tail[3].c_str());
    const int scored = std::atoi(tail[4].c_str());
    J &x = out[core];
    if(!x.is_object()) x = J{{"saved_r", 0.0}, {"saved_n", 0}, {"cost_r", 0.0}, {"cost_n", 0}};
    if(verdict == "saved") x["saved_r"] = x["saved_r"].get<double>() - sum, x["saved_n"] = x["saved_n"].get<int>() + scored;
    else if(verdict == "cost") x["cost_r"] = x["cost_r"].get<double>() + sum, x["cost_n"] = x["cost_n"].get<int>() + scored;
  }
  return out;
}

std::string filter_line(const J &v) {
  char b[160];
  std::snprintf(b, sizeof(b), "filters: saved %.2f R (%d), cost %.2f R (%d)", v.value("saved_r", 0.0), v.value("saved_n", 0), v.value("cost_r", 0.0),
                v.value("cost_n", 0));
  return b;
}

BrokerBooks VirtualSnapshotReader::read(const std::string &folder, const std::string &, const std::string &) {
  BrokerBooks b;
  b.source = "virtual snapshot";
  J snap;
  for(const J &r : read_jsonl(folder + "/journal.jsonl"))
    if(r.value("type", "") == "snapshot") snap = r;
  if(!snap.is_object()) {
    b.note = "no end-of-day snapshot yet (day in progress)";
    return b;
  }
  b.have = true;
  b.realized = dollars(snap.value("realized", Money(0)));
  b.closed = snap.value("closed", -1);
  if(snap.contains("positions") && snap["positions"].is_object())
    for(auto it = snap["positions"].begin(); it != snap["positions"].end(); ++it)
      if(it.value().is_object()) b.positions[it.key()] = it.value().value("qty", 0LL);
  if(snap.contains("shorts") && snap["shorts"].is_object())
    for(auto it = snap["shorts"].begin(); it != snap["shorts"].end(); ++it)
      if(it.value().is_object()) b.positions[it.key()] -= it.value().value("qty", 0LL);
  return b;
}

static J books_json(double realized, int closed, int open_orders, const std::map<std::string, long long> &pos) {
  J p = J::object();
  for(const auto &kv : pos) p[kv.first] = kv.second;
  return J{{"realized", std::round(realized * 100) / 100}, {"closed", closed}, {"open_orders", open_orders}, {"positions", p}};
}

J reconcile_day(const std::string &folder, const std::string &core, const std::string &day, BrokerStateReader &broker) {
  CoreConfig cfg;
  cfg.name = core;
  cal::Date d;
  cal::parse_date(day, d);
  Session s(cfg, folder, d);
  J out{{"ok", true}, {"differences", J::array()}};
  std::string why;
  if(!s.recover(&why)) {
    out["ok"] = false;
    out["differences"].push_back("the journal cannot be rebuilt: " + why);
    return out;
  }
  const DayState &st = s.day_state();
  std::map<std::string, long long> jp;
  for(const auto &kv : st.positions)
    if(kv.second.qty > 0) jp[kv.first] += kv.second.qty;
  for(const auto &kv : st.shorts)
    if(kv.second.qty > 0) jp[kv.first] -= kv.second.qty;
  double jr = dollars(st.realized);
  int jc = static_cast<int>(st.closed.size());
  int jo = static_cast<int>(s.open_orders().size());
  out["journal"] = books_json(jr, jc, jo, jp);
  BrokerBooks b = broker.read(folder, core, day);
  out["source"] = b.source;
  if(!b.have) {
    out["broker"] = nullptr;
    out["note"] = b.note.empty() ? "no broker state" : b.note;
    return out;
  }
  out["broker"] = books_json(b.realized, b.closed, b.open_orders, b.positions);
  auto diff = [&](const std::string &t) {
    out["ok"] = false;
    out["differences"].push_back(t);
  };
  if(std::fabs(jr - b.realized) > 0.005) diff("realized: journal " + J(jr).dump() + " vs broker " + J(b.realized).dump());
  if(b.closed >= 0 && b.closed != jc) diff("round trips: journal " + std::to_string(jc) + " vs broker " + std::to_string(b.closed));
  if(jo != b.open_orders) diff("open orders: journal " + std::to_string(jo) + " vs broker " + std::to_string(b.open_orders));
  std::set<std::string> syms;
  for(const auto &kv : jp) syms.insert(kv.first);
  for(const auto &kv : b.positions) syms.insert(kv.first);
  for(const std::string &x : syms) {
    long long a = jp.count(x) ? jp[x] : 0, c = b.positions.count(x) ? b.positions[x] : 0;
    if(a != c) diff(x + ": journal " + std::to_string(a) + " shares vs broker " + std::to_string(c));
  }
  // the day's summary (written by the runner) against the journal
  J sum;
  if(read_json(folder + "/summary.json", sum) && sum.is_object()) {
    double sr = sum.value("realized", 0.0);
    if(std::fabs(sr - jr) > 0.005) diff("summary.json realized " + J(sr).dump() + " vs journal " + J(jr).dump());
    if(sum.value("round_trips", jc) != jc)
      diff("summary.json round trips " + std::to_string(sum.value("round_trips", 0)) + " vs journal " + std::to_string(jc));
  }
  return out;
}

}  // namespace osa
