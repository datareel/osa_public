// SPDX-License-Identifier: GPL-3.0-or-later
#include "owner_controls.h"

#include <algorithm>
#include <cmath>
#include <filesystem>

namespace osa {

static std::string percent(double part) { return std::to_string(std::llround(part * 100)) + "%"; }

std::string OwnerControls::holds(const std::string &symbol, Ts now, bool day_core) const {
  if(paused.count("all")) return "paused by the owner";
  if(day_core && !paused.empty()) {
    const cal::Session s = cal::session_at(now);
    const char *name = s == cal::Session::Pre ? "pre" : s == cal::Session::Regular ? "regular" : s == cal::Session::Post ? "post" : "";
    if(paused.count(name)) return std::string("paused by the owner (") + name + " session)";
  }
  if(blocked.count(symbol)) return "blocked by the owner: " + symbol;
  return "";
}

double OwnerControls::part(const std::string &symbol) const {
  double p = 1;
  for(const std::string &k : {std::string(), symbol}) {
    auto it = size.find(k);
    if(it != size.end()) p = std::min(p, it->second);
  }
  return p;
}

Qty OwnerControls::sized(const std::string &symbol, Qty qty) const {
  const double p = part(symbol);
  if(qty <= 0 || p >= 1) return qty;
  return std::max<Qty>(1, static_cast<Qty>(std::floor(static_cast<double>(qty) * p + 1e-9)));
}

bool is_owner_control(const std::string &a) { return a == "pause" || a == "resume" || a == "block" || a == "unblock" || a == "size"; }

std::string OwnerControls::apply(const std::string &action, const std::string &symbol, const std::string &session, double part, bool &ok) {
  ok = false;
  if(action == "pause" || action == "resume") {
    const std::string s = session.empty() ? "all" : session;
    if(s != "all" && s != "pre" && s != "regular" && s != "post") return "session: must be all, pre, regular or post";
    const std::string which = s == "all" ? "all sessions" : "the " + s + " session";
    if(action == "pause") {
      ok = paused.insert(s).second;
      return ok ? "no new entries in " + which + "; held positions and working entries stay" : which + " is paused already";
    }
    if(s == "all") {   // resume all lifts every pause
      ok = !paused.empty();
      paused.clear();
      return ok ? "new entries are allowed again" : "nothing is paused";
    }
    if(paused.count("all")) return "all sessions are paused: resume all";
    ok = paused.erase(s) > 0;
    return ok ? "new entries are allowed again in " + which : which + " is not paused";
  }
  if(action == "block" || action == "unblock") {
    if(symbol.empty()) return "a symbol is needed";
    ok = action == "block" ? blocked.insert(symbol).second : blocked.erase(symbol) > 0;
    if(action == "block") return ok ? "no new entry in " + symbol + "; a held position keeps its exits" : symbol + " is blocked already";
    return ok ? "new entries in " + symbol + " are allowed again" : symbol + " is not blocked";
  }
  if(!(part > 0 && part <= 1)) return "the size must be over 0% and at most 100%";
  const std::string what = symbol.empty() ? "every stock" : symbol;
  if(part == 1) {
    ok = size.erase(symbol) > 0;
    return ok ? "new entries in " + what + " have their full size again" : what + " has its full size already";
  }
  size[symbol] = part;
  ok = true;
  return "new entries in " + what + " at " + percent(part) + " of their size";
}

J OwnerControls::to_json() const { return J{{"paused", paused}, {"blocked", blocked}, {"size", size}}; }

OwnerControls OwnerControls::from_json(const J &j) {
  OwnerControls c;
  if(!j.is_object()) return c;
  for(auto *p : {&c.paused, &c.blocked}) {
    const char *k = p == &c.paused ? "paused" : "blocked";
    if(j.contains(k) && j[k].is_array())
      for(const J &x : j[k])
        if(x.is_string()) p->insert(x.get<std::string>());
  }
  if(j.contains("size") && j["size"].is_object())
    for(auto it = j["size"].begin(); it != j["size"].end(); ++it)
      if(it.value().is_number() && it.value().get<double>() > 0 && it.value().get<double>() < 1) c.size[it.key()] = it.value().get<double>();
  return c;
}

std::string owner_controls_path(const std::string &core_dir) { return (std::filesystem::path(core_dir) / "manual" / "controls.json").string(); }

bool write_owner_controls(const std::string &core_dir, const std::string &day, const OwnerControls &c) {
  return atomic_write(owner_controls_path(core_dir), J{{"schema", "owner_controls/1"}, {"day", day}, {"controls", c.to_json()}}.dump(1) + "\n");
}

OwnerControls read_owner_controls(const std::string &core_dir, const std::string &day) {
  J j;
  if(!read_json(owner_controls_path(core_dir), j) || !j.is_object() || !j.contains("day") || !j["day"].is_string() || !j.contains("controls")) return {};
  const std::string d = j["day"].get<std::string>();
  return d.empty() || d == day ? OwnerControls::from_json(j["controls"]) : OwnerControls();
}

}  // namespace osa
