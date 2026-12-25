// SPDX-License-Identifier: GPL-3.0-or-later
// screeners.cpp - the one active screener (see screeners.h)
#include "screeners.h"

#include <cctype>
#include <chrono>
#include <cmath>
#include <filesystem>
#include <set>

#include "calendar.h"

namespace osa {

namespace fs = std::filesystem;

const ScreenerEntry *ScreenerRegistry::find(const std::string &name) const {
  for(const ScreenerEntry &e : entries)
    if(e.name == name) return &e;
  return nullptr;
}

static bool name_ok(const std::string &n) {
  if(n.empty() || n.size() > 40) return false;
  for(char c : n)
    if(!(std::islower(static_cast<unsigned char>(c)) || std::isdigit(static_cast<unsigned char>(c)) || c == '_' || c == '-')) return false;
  return true;
}

static bool symbol_ok(const std::string &s) {
  if(s.empty() || s.size() > 10 || !(s[0] >= 'A' && s[0] <= 'Z')) return false;
  for(char c : s)
    if(!((c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '.' || c == '-')) return false;
  return true;
}

static ScreenerRegistry built_in() {
  ScreenerRegistry r;
  ScreenerEntry e;
  e.name = "rules";
  r.entries.push_back(e);
  return r;
}

std::vector<std::string> check_screeners(const J &doc, ScreenerRegistry &out) {
  std::vector<std::string> errs;
  out = ScreenerRegistry();
  if(!doc.is_object() || doc.value("schema", "") != "screeners/1") return {"schema is not screeners/1"};
  if(!doc.contains("screeners") || !doc["screeners"].is_array()) return {"screeners is not a list"};
  std::set<std::string> seen;
  for(const J &j : doc["screeners"]) {
    if(!j.is_object()) {
      errs.push_back("a screener is not an object");
      continue;
    }
    ScreenerEntry e;
    auto text = [&](const char *k, std::string &v) {
      if(!j.contains(k)) return;
      if(!j[k].is_string()) errs.push_back(std::string(k) + " is not text");
      else v = j[k].get<std::string>();
    };
    text("name", e.name);
    text("kind", e.kind);
    text("agent", e.agent);
    text("model", e.model);
    text("call", e.call);
    text("key", e.key);
    text("core", e.core);
    if(!name_ok(e.name)) {
      errs.push_back("a screener name must be lower case letters, digits, _ or - (" + e.name + ")");
      continue;
    }
    if(!seen.insert(e.name).second) errs.push_back(e.name + ": named twice");
    if(e.kind != "rules" && e.kind != "agent") errs.push_back(e.name + ": kind is not rules / agent");
    if(e.kind == "agent" && !name_ok(e.agent)) errs.push_back(e.name + ": an agent screener names its agent (ai, api, ...)");
    if(!e.call.empty() && e.call != "core" && e.call != "cli" && e.call != "api") errs.push_back(e.name + ": call is not core / cli / api");
    if(e.call == "core" && e.core.empty()) errs.push_back(e.name + ": call core names the AI core");
    if(e.key.find('/') == std::string::npos && !e.key.empty()) errs.push_back(e.name + ": key is a key record name (group/name)");
    auto num = [&](const char *k, double lo, double hi, double &v) {
      if(!j.contains(k)) return;
      if(!j[k].is_number() || j[k].get<double>() < lo || j[k].get<double>() > hi)
        errs.push_back(e.name + ": " + k + " must be " + std::to_string(static_cast<long>(lo)) + "-" + std::to_string(static_cast<long>(hi)));
      else v = j[k].get<double>();
    };
    double rpm = 0, rpd = 0, to = e.timeout_sec;
    num("rpm", 0, 100000, rpm);
    num("rpd", 0, 10000000, rpd);
    num("timeout_sec", 10, 3600, to);
    num("stale_min", 1, 1440, e.stale_min);
    e.rpm = static_cast<int>(rpm);
    e.rpd = static_cast<int>(rpd);
    e.timeout_sec = static_cast<int>(to);
    out.entries.push_back(e);
  }
  if(!out.find("rules")) errs.push_back("the rules screener is missing (it is the fallback)");
  else if(out.find("rules")->kind != "rules") errs.push_back("the screener named rules must be of kind rules");
  out.active = doc.contains("active") && doc["active"].is_string() ? doc["active"].get<std::string>() : "";
  if(!out.find(out.active)) errs.push_back("active names no screener of the list (" + out.active + ")");
  return errs;
}

ScreenerRegistry load_screeners(const std::string &repo, const std::string &prod_data) {
  std::vector<std::string> why;
  for(const std::string &p : {prod_data.empty() ? std::string() : prod_data + "/etc/screeners.json",
                              repo.empty() ? std::string() : repo + "/etc/screeners.json"}) {
    if(p.empty() || !fs::exists(p)) continue;
    J doc;
    std::string err;
    ScreenerRegistry r;
    if(!read_json(p, doc, &err)) {
      why.push_back(p + ": " + err);
      continue;
    }
    std::vector<std::string> e = check_screeners(doc, r);
    if(e.empty()) {
      r.path = p;
      r.errors = why;
      return r;
    }
    for(const std::string &x : e) why.push_back(p + ": " + x);
  }
  ScreenerRegistry r = built_in();
  r.errors = why;
  return r;
}

J ScreenResult::json() const {
  J p = J::array();
  for(const ScreenPick &k : picks) {
    J j{{"symbol", k.symbol}, {"side", k.side}, {"score", k.has_score ? J(k.score) : J(nullptr)}, {"reason", k.reason}};
    p.push_back(j);
  }
  J out{{"schema", "screen/1"}, {"screener", screener}, {"day", day}, {"time", time},
        {"table_time", table_time.empty() ? J(nullptr) : J(table_time)}, {"picks", p}, {"why", why}};
  if(!notes.empty()) out["notes"] = notes;
  return out;
}

bool parse_screen(const J &doc, ScreenResult &out, std::string *why) {
  out = ScreenResult();
  auto fail = [&](const std::string &w) {
    if(why) *why = w;
    return false;
  };
  if(!doc.is_object() || doc.value("schema", "") != "screen/1") return fail("schema is not screen/1");
  auto text = [&](const char *k) { return doc.contains(k) && doc[k].is_string() ? doc[k].get<std::string>() : std::string(); };
  out.screener = text("screener");
  out.day = text("day");
  out.time = text("time");
  out.table_time = text("table_time");
  out.why = text("why");
  if(out.why.size() > 2000) out.why.resize(2000);
  if(!name_ok(out.screener)) return fail("screener is not a screener name");
  if(out.day.size() != 10 || out.day[4] != '-' || out.day[7] != '-') return fail("day is not YYYY-MM-DD");
  if(!doc.contains("picks") || !doc["picks"].is_array()) return fail("picks is not a list");
  std::set<std::string> seen;
  for(const J &p : doc["picks"]) {
    ScreenPick k;
    if(p.is_string()) k.symbol = p.get<std::string>();
    else if(p.is_object() && p.contains("symbol") && p["symbol"].is_string()) k.symbol = p["symbol"].get<std::string>();
    for(char &c : k.symbol) c = static_cast<char>(std::toupper(static_cast<unsigned char>(c)));
    if(!symbol_ok(k.symbol)) {
      out.notes.push_back("dropped a pick that is not a ticker" + (p.is_object() || p.is_string() ? " (" + p.dump().substr(0, 60) + ")" : std::string()));
      continue;
    }
    if(p.is_object()) {
      if(p.contains("side") && p["side"].is_string()) k.side = p["side"].get<std::string>();
      if(k.side != "long" && k.side != "short") {
        out.notes.push_back(k.symbol + ": side is not long / short (dropped)");
        continue;
      }
      if(p.contains("score") && p["score"].is_number() && std::isfinite(p["score"].get<double>())) {
        k.has_score = true;
        k.score = p["score"].get<double>();
      }
      if(p.contains("reason") && p["reason"].is_string()) k.reason = p["reason"].get<std::string>().substr(0, 500);
    }
    if(!seen.insert(k.symbol + "/" + k.side).second) {
      out.notes.push_back(k.symbol + ": named twice (the first kept)");
      continue;
    }
    out.picks.push_back(k);
  }
  return true;
}

std::string screen_path(const std::string &prod_data, const std::string &name) {
  return (fs::path(prod_data) / "screeners" / name / "screen.json").string();
}

bool read_screen(const std::string &prod_data, const std::string &name, ScreenResult &out, std::string *why) {
  J doc;
  if(!read_json(screen_path(prod_data, name), doc, why)) return false;
  return parse_screen(doc, out, why);
}

ActiveScreener active_screener(const ScreenerRegistry &reg, const std::string &prod_data, Ts now) {
  ActiveScreener a;
  a.configured = reg.active;
  const ScreenerEntry *e = reg.find(reg.active);
  if(!e || e->kind == "rules") {
    a.name = e ? e->name : "rules";
    return a;
  }
  auto fallback = [&](const std::string &w) {
    a.name = "rules";
    a.fallback = true;
    a.why = e->name + " " + w + ": the rules screener is used";
    return a;
  };
  ScreenResult s;
  std::string why;
  if(!read_screen(prod_data, e->name, s, &why)) return fallback("has no usable screen (" + why + ")");
  cal::EtTime et = cal::to_et(now);
  if(s.day != cal::iso(et.date)) return fallback("has no screen for today (its newest is of " + s.day + ")");
  // the screen's age: the file's time (the screen's "time" is the agent's word; the file is when osa_prod saved it)
  std::error_code ec;
  auto ft = fs::last_write_time(screen_path(prod_data, e->name), ec);
  if(!ec && et.minute >= 240 && et.minute < 1200) {
    auto age = std::chrono::duration_cast<std::chrono::seconds>(fs::file_time_type::clock::now() - ft).count();
    if(age > static_cast<long long>(e->stale_min * 60)) return fallback("screen is " + std::to_string(age / 60) + " minutes old");
  }
  a.name = e->name;
  return a;
}

bool screener_lease(const std::string &repo, const std::string &prod_data, const std::string &name, Ts now, std::string *why, int ttl_sec) {
  ScreenerRegistry reg = load_screeners(repo, prod_data);
  ActiveScreener a = active_screener(reg, prod_data, now);
  std::string path = (fs::path(prod_data) / "var" / "screeners" / "lease.json").string();
  bool granted = false;
  std::string reason;
  with_lock(path, [&]() {
    J l;
    if(!read_json(path, l) || !l.is_object()) l = J::object();
    std::string holder = l.value("holder", "");
    Ts until = l.contains("until") && l["until"].is_number() ? l["until"].get<Ts>() : 0;
    if(a.name != name) {
      reason = "the active screener is " + a.name + (a.fallback ? " (" + a.why + ")" : "") + ", not " + name;
      if(holder == name) {   // a holder no longer active gives the lease up at once
        l["holder"] = "";
        l["until"] = 0;
        l["released"] = cal::et_iso(now);
        atomic_write(path, l.dump(1));
      }
      return;
    }
    if(!holder.empty() && holder != name && until > now && reg.find(holder) && holder == a.name) {
      reason = holder + " holds the lease";   // never two
      return;
    }
    J out{{"schema", "screener_lease/1"}, {"holder", name}, {"until", now + ttl_sec}, {"until_et", cal::et_iso(now + ttl_sec)},
          {"since", holder == name && l.contains("since") ? l["since"] : J(cal::et_iso(now))}, {"renewed", cal::et_iso(now)}};
    if(a.fallback) out["fallback"] = a.why;
    granted = atomic_write(path, out.dump(1));
    if(!granted) reason = "the lease file cannot be written";
  });
  if(!granted && why) *why = reason;
  return granted;
}

}  // namespace osa
