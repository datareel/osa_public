// SPDX-License-Identifier: GPL-3.0-or-later
#include "provider_chain.h"

#include <algorithm>
#include <filesystem>
#include <iostream>
#include <regex>
#include <set>

#include "alerts.h"
#include "calendar.h"
#include "feeds_registry.h"

namespace fs = std::filesystem;

namespace osa::data {

const char *const kFeedsHeld = "old_osa owns the feeds (one poller per provider)";

const std::vector<std::string> &service_names() {
  static const std::vector<std::string> n = {"quotes", "screener", "fundamentals", "news", "options", "calendar"};
  return n;
}

const ProviderSpec *ChainConfig::find(const std::string &name) const {
  for(const auto &p : chain)
    if(p.name == name) return &p;
  return nullptr;
}

// ---------------- config ----------------

namespace {
bool credential_key(const std::string &k) {
  std::string l = k;
  std::transform(l.begin(), l.end(), l.begin(), ::tolower);
  for(const char *w : {"key", "secret", "token", "password", "passwd", "auth"})
    if(l.find(w) != std::string::npos) return true;
  return false;
}
bool looks_like_host(const std::string &v) {
  static const std::regex host(R"((://)|(\b[a-z0-9-]+\.(com|net|io|org|markets|app|co|us)\b))", std::regex::icase);
  return std::regex_search(v, host);
}
bool good_name(const std::string &n) {
  static const std::regex re("^[a-z][a-z0-9_]{0,31}$");
  return std::regex_match(n, re);
}
// a text field: a string, no host in it
bool text_field(const J &o, const char *k, std::string &out, const std::string &where, std::vector<std::string> &errs) {
  if(!o.contains(k)) return true;
  if(!o[k].is_string()) {
    errs.push_back(where + "." + k + ": must be text");
    return false;
  }
  out = o[k].get<std::string>();
  if(looks_like_host(out)) {
    errs.push_back(where + "." + k + ": names a host (provider names only, no host names in config)");
    return false;
  }
  return true;
}
bool int_field(const J &o, const char *k, int &out, int lo, int hi, const std::string &where, std::vector<std::string> &errs) {
  if(!o.contains(k)) return true;
  if(!o[k].is_number_integer()) {
    errs.push_back(where + "." + k + ": must be a whole number");
    return false;
  }
  long v = o[k].get<long>();
  if(v < lo || v > hi) {
    errs.push_back(where + "." + k + ": " + std::to_string(v) + " is out of range " + std::to_string(lo) + ".." + std::to_string(hi));
    return false;
  }
  out = static_cast<int>(v);
  return true;
}
bool known_keys(const J &o, const std::set<std::string> &allowed, const std::string &where, std::vector<std::string> &errs) {
  bool ok = true;
  for(auto it = o.begin(); it != o.end(); ++it) {
    if(credential_key(it.key())) {
      errs.push_back(where + "." + it.key() + ": credential keys are refused (keys live in the key store, never in config)");
      ok = false;
    } else if(!allowed.count(it.key())) {
      errs.push_back(where + "." + it.key() + ": unknown key");
      ok = false;
    }
  }
  return ok;
}
}  // namespace

bool load_providers(const J &file, ProvidersConfig &out, std::vector<std::string> &errs) {
  size_t errs0 = errs.size();
  ProvidersConfig cfg;
  if(!file.is_object()) {
    errs.push_back("providers: not a JSON object");
    return false;
  }
  known_keys(file, {"schema", "description", "services"}, "providers", errs);
  if(file.value("schema", "") != "providers/1") errs.push_back("providers.schema: must be \"providers/1\"");
  if(!file.contains("services") || !file["services"].is_object()) {
    errs.push_back("providers.services: missing (an object with one chain per data type)");
    return false;
  }
  const J &svcs = file["services"];
  for(auto it = svcs.begin(); it != svcs.end(); ++it)
    if(std::find(service_names().begin(), service_names().end(), it.key()) == service_names().end())
      errs.push_back("services." + it.key() + ": unknown data type (quotes, screener, fundamentals, news, options, calendar)");
  for(const auto &name : service_names()) {
    std::string w = "services." + name;
    if(!svcs.contains(name)) {
      errs.push_back(w + ": missing (every data type has a chain)");
      continue;
    }
    const J &s = svcs[name];
    if(!s.is_object()) {
      errs.push_back(w + ": must be an object");
      continue;
    }
    ChainConfig c;
    c.service = name;
    c.data_type = name;
    known_keys(s, {"description", "chain", "supplements", "probe_sec", "probe_cap_sec", "poll"}, w, errs);
    text_field(s, "description", c.description, w, errs);
    if(s.contains("poll")) {
      if(!s["poll"].is_string() || (s["poll"] != "first" && s["poll"] != "all")) errs.push_back(w + ".poll: \"first\" or \"all\"");
      else c.poll = s["poll"].get<std::string>();
    }
    int_field(s, "probe_sec", c.probe_sec, 10, 900, w, errs);
    int_field(s, "probe_cap_sec", c.probe_cap_sec, 10, 3600, w, errs);
    if(c.probe_cap_sec < c.probe_sec) errs.push_back(w + ".probe_cap_sec: must not be under probe_sec");
    std::set<std::string> seen;
    if(!s.contains("chain") || !s["chain"].is_array() || s["chain"].empty() || s["chain"].size() > 12) {
      errs.push_back(w + ".chain: a list of 1 to 12 providers");
    } else {
      int i = 0;
      std::string first_free;
      for(const J &p : s["chain"]) {
        std::string pw = w + ".chain[" + std::to_string(i++) + "]";
        if(!p.is_object()) {
          errs.push_back(pw + ": must be an object");
          continue;
        }
        ProviderSpec ps;
        known_keys(p, {"name", "title", "paid", "note"}, pw, errs);
        if(!p.contains("name") || !p["name"].is_string() || !good_name(p["name"].get<std::string>())) {
          errs.push_back(pw + ".name: required, [a-z][a-z0-9_]* (a provider name, never a host)");
          continue;
        }
        ps.name = p["name"].get<std::string>();
        if(!p.contains("paid") || !p["paid"].is_boolean()) {
          errs.push_back(pw + ".paid: required, true or false");
          continue;
        }
        ps.paid = p["paid"].get<bool>();
        text_field(p, "title", ps.title, pw, errs);
        text_field(p, "note", ps.note, pw, errs);
        if(!seen.insert(ps.name).second) errs.push_back(pw + ".name: " + ps.name + " is listed twice");
        if(!ps.paid && first_free.empty()) first_free = ps.name;
        if(ps.paid && !first_free.empty())
          errs.push_back(pw + ": paid provider " + ps.name + " after free provider " + first_free +
                         " (owner rule: the paid providers are the primary, free ones the backup)");
        c.chain.push_back(ps);
      }
    }
    if(s.contains("supplements")) {
      if(!s["supplements"].is_array()) errs.push_back(w + ".supplements: must be a list of provider names");
      else
        for(const J &n : s["supplements"]) {
          if(!n.is_string() || !good_name(n.get<std::string>())) {
            errs.push_back(w + ".supplements: each a provider name [a-z][a-z0-9_]*");
            continue;
          }
          if(!seen.insert(n.get<std::string>()).second)
            errs.push_back(w + ".supplements: " + n.get<std::string>() + " is also in the chain or listed twice");
          c.supplements.push_back(n.get<std::string>());
        }
    }
    cfg.services[name] = c;
  }
  if(errs.size() != errs0) return false;
  out = cfg;
  return true;
}

bool load_providers_file(const std::string &path, ProvidersConfig &out, std::vector<std::string> &errs) {
  J j;
  std::string why;
  if(!read_json(path, j, &why)) {
    errs.push_back(path + ": " + why);
    return false;
  }
  return load_providers(j, out, errs);
}

std::string providers_path(const std::string &prod_data, const std::string &repo_dir) {
  std::string p = prod_data + "/etc/providers.json";
  if(!prod_data.empty() && fs::exists(p)) return p;
  return repo_dir + "/etc/providers.json";
}

// ---------------- the feeds owner ----------------

FeedsOwner read_feeds_owner(const std::string &prod_data) {
  FeedsOwner f;
  std::string p = prod_data + "/etc/feeds_owner.json";
  if(prod_data.empty() || !fs::exists(p)) return f;   // missing: the old OSA owns the feeds
  J j;
  std::string why;
  if(!read_json(p, j, &why) || !j.is_object()) {
    f.error = "etc/feeds_owner.json: " + (why.empty() ? "not a JSON object" : why) + " (taken as the old OSA)";
    return f;
  }
  for(auto it = j.begin(); it != j.end(); ++it)
    if(it.key() != "schema" && it.key() != "owner" && it.key() != "note") {
      f.error = "etc/feeds_owner.json: unknown key " + it.key() + " (taken as the old OSA)";
      return f;
    }
  std::string owner = renamed_source(j.value("owner", ""));
  if(j.value("schema", "") != "feeds_owner/1" || (owner != "old_osa" && owner != "osa")) {
    f.error = "etc/feeds_owner.json: needs schema feeds_owner/1 and owner osa or old_osa (read as old_osa: nothing is fetched)";
    return f;
  }
  f.owner = owner;
  f.from_file = true;
  return f;
}

// ---------------- state and status ----------------

std::string service_dir(const std::string &prod_data, const std::string &service) { return prod_data + "/services/" + service; }
std::string service_status_path(const std::string &prod_data, const std::string &service) {
  return service_dir(prod_data, service) + "/status.json";
}

const char *level_name(Level l) {
  switch(l) {
    case Level::Pass: return "PASS";
    case Level::Warn: return "WARN";
    case Level::Fail: return "FAIL";
    case Level::Held: return "HELD";
    case Level::Disabled: return "DISABLED";
    default: return "NONE";
  }
}

Level level_of(const J &s) {
  if(!s.is_object() || s.value("schema", "") != "service_status/1") return Level::None;
  bool ok = s.value("ok", false);
  if(!ok && s.value("all_disabled", false)) return Level::Disabled;   // the service is not used (etc/feeds.json)
  if(!ok && s.value("last_error", "") == kFeedsHeld) return Level::Held;
  if(s.value("paid_disabled", false)) return Level::Fail;              // owner rule: the paid providers are the primary
  if(!ok || s.value("paid_fallback", false)) return Level::Fail;
  // A284 (owner 12/23: "We have backup news"): in a poll-all chain (news) a paid provider that fails while another
  // answers is a WARN; it is still named in failed / paid_failed and alerted as an error on its own key
  if(s.contains("paid_failed") && s["paid_failed"].is_array() && !s["paid_failed"].empty()) return Level::Warn;
  const J *pt = s.contains("partial") && s["partial"].is_object() ? &s["partial"] : nullptr;   // A241
  if(pt && pt->value("paid", false) && pt->value("fail", true)) return Level::Fail;   // 12/24: a few left out is a WARN
  if(s.value("on_fallback", false)) return Level::Warn;
  if(s.contains("failed") && s["failed"].is_array() && !s["failed"].empty()) return Level::Warn;
  if(pt) return Level::Warn;
  return Level::Pass;
}

static std::string iso_or_empty(Ts t) { return t ? cal::et_iso(t) : ""; }

ProviderChain::ProviderChain(ChainConfig cfg, std::string prod_data) : cfg_(std::move(cfg)), prod_data_(std::move(prod_data)) { load(); }

void ProviderChain::load() {
  J j;
  st_ = ChainState();
  if(!read_json(service_dir(prod_data_, cfg_.service) + "/chain.json", j) || !j.is_object()) return;
  st_.mode = j.value("mode", "");
  st_.current = j.value("current", "");
  st_.last_ok = j.value("last_ok_t", Ts(0));
  st_.since = j.value("since_t", Ts(0));
  st_.last_error = j.value("last_error", "");
  st_.alert_day = j.value("alert_day", "");
  st_.paid_alert_day = j.value("paid_alert_day", "");
  if(j.contains("providers") && j["providers"].is_object())
    for(auto it = j["providers"].begin(); it != j["providers"].end(); ++it) {
      const J &p = it.value();
      ProviderState ps;
      ps.failures_in_row = p.value("failures_in_row", 0);
      ps.last_try = p.value("last_try", Ts(0));
      ps.last_ok = p.value("last_ok", Ts(0));
      ps.last_fail = p.value("last_fail", Ts(0));
      ps.next_try = p.value("next_try", Ts(0));
      ps.last_error = p.value("last_error", "");
      ps.alert_day = p.value("alert_day", "");
      st_.providers[it.key()] = ps;
    }
}

CycleReport ProviderChain::run(Ts now, const std::function<Attempt(const ProviderSpec &)> &fetch) {
  CycleReport rep;
  std::string before = st_.mode, before_cur = st_.current;
  FeedsOwner owner = read_feeds_owner(prod_data_);
  if(!owner.osa()) {   // one poller per provider: no fetch while the old OSA owns the feeds
    rep.held = true;
    st_.current.clear();
    if(st_.mode != "held") st_.since = now;
    st_.mode = "held";
    st_.last_error = kFeedsHeld;
    rep.tried.push_back(std::string(kFeedsHeld) + (owner.error.empty() ? "" : "; " + owner.error));
    if(before != "held") rep.event = "held";
    save(now, rep);
    return rep;
  }
  // the feeds registry (etc/feeds.json, re-read when it changed): a disabled provider is not tried and is no failure
  std::string stack = feed_stack_of(cfg_.data_type.empty() ? cfg_.service : cfg_.data_type);
  FeedsRegistry reg = feeds_now(prod_data_);
  std::vector<const ProviderSpec *> on;
  bool any_paid = false, paid_on = false;
  for(const auto &p : cfg_.chain) {
    std::string why;
    any_paid = any_paid || p.paid;
    if(reg.enabled(stack, p.name, &why)) {
      on.push_back(&p);
      paid_on = paid_on || p.paid;
    } else {
      rep.disabled.push_back(p.name);
      rep.tried.push_back(p.name + ": disabled (" + why + ")");
    }
  }
  rep.paid_disabled = any_paid && !paid_on;
  std::string day = cal::iso(cal::to_et(now).date);
  auto paid_alert = [&](bool changed) {   // every paid provider disabled: a FAIL, alerted on the change and once a day
    if(!rep.paid_disabled || (!changed && st_.paid_alert_day == day)) return;
    std::string names;
    for(const auto &p : cfg_.chain)
      if(p.paid) names += (names.empty() ? "" : ", ") + p.name;
    AlertLog log(prod_data_ + "/var/alerts.jsonl");
    std::string dt = cfg_.data_type.empty() ? cfg_.service : cfg_.data_type;
    rep.alerted = log.raise("feeds_paid_disabled:" + dt, "error",
                            cfg_.service + ": every PAID provider is disabled in etc/feeds.json (" + names + ")" +
                                (on.empty() ? "" : ", data from free " + on.front()->name) + " (FAIL)", now) || rep.alerted;
    st_.paid_alert_day = day;
  };
  if(on.empty()) {   // every provider disabled: the service is not used
    st_.current.clear();
    if(st_.mode != "disabled") {
      st_.since = now;
      rep.event = "disabled";
    }
    st_.mode = "disabled";
    st_.last_error = "every provider is disabled in etc/feeds.json";
    rep.paid_disabled = false;   // not used at all: DISABLED, not a FAIL (the CLI alerted when the last paid one went)
    st_.paid_alert_day.clear();
    save(now, rep);
    return rep;
  }
  if(cfg_.poll_all()) {   // every enabled provider asked each cycle; a disabled one is skipped, not a failure
    run_all(now, fetch, before, on, rep);
    bool paid_changed = rep.paid_disabled && st_.paid_alert_day.empty();
    if(rep.paid_disabled && rep.event.empty() && paid_changed) rep.event = "paid_disabled";
    if(!rep.paid_disabled) st_.paid_alert_day.clear();
    paid_alert(paid_changed);
    save(now, rep);
    return rep;
  }
  std::string err;
  for(const ProviderSpec *pp : on) {
    const ProviderSpec &p = *pp;
    ProviderState &ps = st_.providers[p.name];
    if(ps.next_try > now) {
      rep.tried.push_back(p.name + ": resting until " + cal::et_iso(ps.next_try) + " (" + ps.last_error + ")");
      continue;
    }
    Attempt a = fetch(p);
    ps.last_try = now;
    if(a.ok) {
      ps.failures_in_row = 0;
      ps.last_ok = now;
      ps.next_try = 0;
      ps.last_error.clear();
      rep.tried.push_back(p.name + ": ok");
      rep.ok = true;
      rep.provider = p.name;
      break;
    }
    ps.failures_in_row++;
    ps.last_fail = now;
    ps.last_error = a.error.empty() ? "no answer" : a.error;
    long rest = static_cast<long>(cfg_.probe_sec) << std::min(ps.failures_in_row - 1, 16);
    ps.next_try = now + std::min<long>(rest, cfg_.probe_cap_sec);
    rep.tried.push_back(p.name + ": " + ps.last_error);
  }
  const ProviderSpec &prim = *on.front();   // the first enabled provider
  std::string mode = !rep.ok ? "down" : rep.provider == prim.name ? "primary" : "fallback";
  st_.current = rep.provider;
  if(rep.ok) st_.last_ok = now;
  const ProviderState &pst = st_.providers[prim.name];
  st_.last_error = mode == "primary" ? "" : !pst.last_error.empty() ? prim.name + ": " + pst.last_error : "no provider answered";
  if(mode != st_.mode) st_.since = now;
  st_.mode = mode;
  if(mode == "fallback" && (before != "fallback" || before_cur != rep.provider)) rep.event = "fallback";
  else if(mode == "down" && before != "down") rep.event = "down";
  else if(mode == "primary" && (before == "fallback" || before == "down")) rep.event = "recovered";
  bool paid_changed = rep.paid_disabled && st_.paid_alert_day.empty();
  if(rep.paid_disabled && rep.event.empty() && paid_changed) rep.event = "paid_disabled";
  if(!rep.paid_disabled) st_.paid_alert_day.clear();
  paid_alert(paid_changed);
  // the alert: on the change, and once each US Eastern day while it lasts
  if(mode == "fallback" || mode == "down") {
    if(!rep.event.empty() || st_.alert_day != day) {
      bool paid = prim.paid;
      std::string level = mode == "down" ? cfg_.down_level : paid ? "error" : "warn";
      std::string text = mode == "down"
                             ? cfg_.service + ": no provider answered (" + st_.last_error + ")" + (level == "warn" ? " (WARN)" : "")
                             : cfg_.service + ": " + (paid ? "PAID primary " : "primary ") + prim.name + " is down (" +
                                   pst.last_error + "), data from backup " + rep.provider + (paid ? " (FAIL)" : " (WARN)");
      AlertLog log(prod_data_ + "/var/alerts.jsonl");
      rep.alerted = log.raise("provider_" + mode + ":" + cfg_.service, level, text, now) || rep.alerted;
      st_.alert_day = day;
    }
  }
  save(now, rep);
  return rep;
}

// poll "all": every provider not resting is asked; ok while any answered; each failing provider is named (status
// "failed" / "paid_failed", level FAIL for a paid one) and alerted on its own key once on the change and once each
// US Eastern day while it lasts; nothing answering is "down" (the hard fail, alert provider_down:<service>)
void ProviderChain::run_all(Ts now, const std::function<Attempt(const ProviderSpec &)> &fetch, const std::string &before,
                            const std::vector<const ProviderSpec *> &on, CycleReport &rep) {
  std::vector<std::string> new_fail;
  bool paid_ok = false;
  for(const ProviderSpec *pp : on) {
    const ProviderSpec &p = *pp;
    ProviderState &ps = st_.providers[p.name];
    // a free provider is a backup only: asked when no paid provider answered this cycle (each failed, rests or is off)
    if(!p.paid && paid_ok) continue;
    if(!p.paid && rep.ok) break;   // the first free backup that answered ends the cycle
    if(ps.next_try > now) {
      rep.tried.push_back(p.name + ": resting until " + cal::et_iso(ps.next_try) + " (" + ps.last_error + ")");
      continue;
    }
    Attempt a = fetch(p);
    ps.last_try = now;
    if(a.ok) {
      ps.failures_in_row = 0;
      ps.last_ok = now;
      ps.next_try = 0;
      ps.last_error.clear();
      rep.tried.push_back(p.name + ": ok");
      if(!rep.ok) rep.provider = p.name;
      rep.ok = true;
      if(p.paid) paid_ok = true;
      continue;
    }
    ps.failures_in_row++;
    ps.last_fail = now;
    ps.last_error = a.error.empty() ? "no answer" : a.error;
    long rest = static_cast<long>(cfg_.probe_sec) << std::min(ps.failures_in_row - 1, 16);
    ps.next_try = now + std::min<long>(rest, cfg_.probe_cap_sec);
    rep.tried.push_back(p.name + ": " + ps.last_error);
    if(ps.failures_in_row == 1) new_fail.push_back(p.name);
  }
  // on a free backup = the fallback (every paid provider down this cycle): FAIL, alert provider_fallback:<service>
  std::string mode = !rep.ok ? "down" : paid_ok ? "primary" : "fallback";
  std::string before_cur = st_.current;
  st_.current = rep.provider;
  if(rep.ok) st_.last_ok = now;
  std::string errs;
  for(const ProviderSpec *pp : on) {
    const ProviderSpec &p = *pp;
    const ProviderState &ps = st_.providers[p.name];
    if(ps.failures_in_row > 0 && (p.paid || p.name == rep.provider || !paid_ok))
      errs += (errs.empty() ? "" : "; ") + p.name + ": " + ps.last_error;
  }
  st_.last_error = rep.ok ? errs : errs.empty() ? "no provider answered" : errs;
  if(mode != st_.mode) st_.since = now;
  st_.mode = mode;
  if(mode == "down" && before != "down") rep.event = "down";
  else if(mode == "fallback" && (before != "fallback" || before_cur != rep.provider)) rep.event = "fallback";
  else if(mode == "primary" && (before == "down" || before == "fallback")) rep.event = "recovered";
  else if(!new_fail.empty()) rep.event = "failed";
  std::string day = cal::iso(cal::to_et(now).date);
  AlertLog log(prod_data_ + "/var/alerts.jsonl");
  // each failing provider: its own alert, naming it, even while the others answered
  for(const ProviderSpec *pp : on) {
    const ProviderSpec &p = *pp;
    ProviderState &ps = st_.providers[p.name];
    if(ps.failures_in_row == 0 || !p.paid) continue;   // a free backup's failure is in the fallback / down alert
    bool fresh = std::find(new_fail.begin(), new_fail.end(), p.name) != new_fail.end();
    if(!fresh && ps.alert_day == day) continue;
    std::string text = cfg_.service + ": " + (p.paid ? "PAID provider " : "provider ") + p.name + " failed (" + ps.last_error + ")" +
                       (rep.ok ? ", the other providers answered" : "") + (p.paid ? " (FAIL)" : " (WARN)");
    if(log.raise("provider_failed:" + cfg_.service + ":" + p.name, p.paid ? "error" : "warn", text, now)) rep.alerted = true;
    ps.alert_day = day;
  }
  // on a free backup: the fallback FAIL, on top of the per-provider FAILs
  if(mode == "fallback" && (rep.event == "fallback" || st_.alert_day != day)) {
    if(log.raise("provider_fallback:" + cfg_.service, "error",
                 cfg_.service + ": every PAID provider is down, data from the free backup " + rep.provider + " (" + st_.last_error + ") (FAIL)", now))
      rep.alerted = true;
    st_.alert_day = day;
  }
  // none answered: the hard fail
  if(mode == "down" && (!rep.event.empty() || st_.alert_day != day)) {
    if(log.raise("provider_down:" + cfg_.service, "error", cfg_.service + ": no provider answered (" + st_.last_error + ") (FAIL)", now))
      rep.alerted = true;
    st_.alert_day = day;
  }
}

std::vector<ProviderSpec> ProviderChain::usable(Ts now) const {
  std::vector<ProviderSpec> out;
  if(!read_feeds_owner(prod_data_).osa()) return out;   // one poller per provider
  FeedsRegistry reg = feeds_now(prod_data_);
  std::string stack = feed_stack_of(cfg_.data_type.empty() ? cfg_.service : cfg_.data_type);
  for(const auto &p : cfg_.chain) {
    if(!reg.enabled(stack, p.name)) continue;   // disabled in etc/feeds.json: not asked
    auto it = st_.providers.find(p.name);
    if(it != st_.providers.end() && it->second.next_try > now) continue;
    out.push_back(p);
  }
  return out;
}

CycleReport ProviderChain::record(Ts now, const std::map<std::string, Attempt> &outcomes) {
  return run(now, [&](const ProviderSpec &p) {
    auto it = outcomes.find(p.name);
    return it != outcomes.end() ? it->second : Attempt{false, "not asked (an earlier part failed or the cycle stopped)"};
  });
}

void ProviderChain::note_partial(Ts now, const std::string &provider, const std::string &backup, const std::vector<std::string> &missing,
                                 const std::vector<std::string> &answered, size_t asked) {
  const std::string streak_path = service_dir(prod_data_, cfg_.service) + "/partial_streak.json";
  if(missing.empty()) {   // a whole answer: the streaks are over
    std::error_code ec;
    fs::remove(streak_path, ec);
    return;
  }
  const ProviderSpec *p = cfg_.find(provider);
  bool paid = p && p->paid;
  std::string path = service_dir(prod_data_, cfg_.service) + "/status.json";
  J status;
  if(!read_json(path, status) || !status.is_object()) return;   // no cycle status to amend
  // the symbols no provider answered, and for how many cycles in a row
  J before, streaks = J::object();
  if(!read_json(streak_path, before) || !before.is_object() || !before.contains("unanswered") || !before["unanswered"].is_object())
    before = J{{"unanswered", J::object()}};
  std::string stuck;
  for(const std::string &s : missing) {
    if(std::find(answered.begin(), answered.end(), s) != answered.end()) continue;
    int n = before["unanswered"].value(s, 0) + 1;
    streaks[s] = n;
    if(n >= kPartialFailRuns) stuck += " " + s;
  }
  atomic_write(streak_path, J{{"unanswered", streaks}, {"time", cal::et_iso(now)}}.dump() + "\n");
  const size_t most = kPartialWarnMax(asked);
  const bool wide = missing.size() > most;
  const bool fail = paid && (wide || !stuck.empty());
  status["partial"] = J{{"provider", provider}, {"paid", paid}, {"backup", backup}, {"missing", missing}, {"answered", answered}, {"fail", fail}};
  atomic_write(path, status.dump() + "\n");
  std::string names;
  for(size_t i = 0; i < missing.size() && i < 10; i++) names += (i ? " " : "") + missing[i];
  if(missing.size() > 10) names += " ...";
  std::string why = !paid ? " (WARN)"
                    : wide ? " (FAIL: paid partial, over " + std::to_string(most) + " left out)"
                    : !stuck.empty() ? " (FAIL: paid partial, unanswered " + std::to_string(kPartialFailRuns) + " cycles in a row:" + stuck + ")"
                                     : " (WARN: a few left out; a FAIL when one stays unanswered " + std::to_string(kPartialFailRuns) +
                                           " cycles in a row or over " + std::to_string(most) + " are left out)";
  std::string text = cfg_.service + ": " + provider + " left " + std::to_string(missing.size()) + " symbol(s) out (" + names + "); " +
                     (backup.empty() ? std::string("no backup could be asked") : backup + " answered " + std::to_string(answered.size())) + why;
  AlertLog log(prod_data_ + "/var/alerts.jsonl");
  log.raise("provider_partial:" + cfg_.service, fail ? "error" : "warn", text, now);
  std::cerr << "provider chain " << text << "\n";
}

void ProviderChain::save(Ts now, CycleReport &rep) {
  const ProviderSpec *pp = &cfg_.primary();
  for(const auto &p : cfg_.chain)
    if(std::find(rep.disabled.begin(), rep.disabled.end(), p.name) == rep.disabled.end()) {
      pp = &p;   // the first enabled provider is the primary
      break;
    }
  const ProviderSpec &prim = *pp;
  bool on_fb = st_.mode == "fallback";
  J status = {{"schema", "service_status/1"},
              {"service", cfg_.service},
              {"updated", cal::et_iso(now)},
              {"ok", rep.ok},
              {"provider", st_.current},
              {"primary", prim.name},
              {"on_fallback", on_fb},
              {"paid_fallback", on_fb && prim.paid},
              {"last_ok", iso_or_empty(st_.last_ok)},
              {"last_error", st_.last_error}};
  if(cfg_.poll_all()) {   // every provider asked each cycle: the failing ones, by name
    J failed = J::array(), paid_failed = J::array();
    for(const auto &p : cfg_.chain) {
      if(std::find(rep.disabled.begin(), rep.disabled.end(), p.name) != rep.disabled.end()) continue;   // not asked
      auto it = st_.providers.find(p.name);
      if(it == st_.providers.end() || it->second.failures_in_row == 0) continue;
      if(!p.paid && st_.mode == "primary") continue;   // a free backup not needed this cycle is not "failing"
      failed.push_back(p.name);
      if(p.paid) paid_failed.push_back(p.name);
    }
    status["poll"] = "all";
    status["failed"] = failed;
    status["paid_failed"] = paid_failed;
  }
  // only when a provider is disabled (etc/feeds.json), so the shape is unchanged otherwise
  if(!rep.disabled.empty()) status["disabled"] = rep.disabled;
  if(rep.paid_disabled) status["paid_disabled"] = true;
  if(st_.mode == "disabled") {
    status["all_disabled"] = true;
    status["primary"] = "";
  }
  rep.status = status;
  rep.level = level_of(status);
  std::string dir = service_dir(prod_data_, cfg_.service);
  atomic_write(dir + "/status.json", status.dump() + "\n");
  J provs = J::object();
  for(const auto &p : cfg_.chain) {
    const ProviderState &ps = st_.providers[p.name];
    bool off = std::find(rep.disabled.begin(), rep.disabled.end(), p.name) != rep.disabled.end();
    provs[p.name] = J{{"paid", p.paid},        {"disabled", off},        {"failures_in_row", ps.failures_in_row}, {"last_try", ps.last_try},
                      {"last_ok", ps.last_ok},  {"last_fail", ps.last_fail},             {"next_try", ps.next_try},
                      {"last_error", ps.last_error}, {"alert_day", ps.alert_day}};
  }
  J chain = {{"service", cfg_.service}, {"updated", cal::et_iso(now)}, {"mode", st_.mode},         {"current", st_.current},
             {"level", level_name(rep.level)}, {"since_t", st_.since}, {"last_ok_t", st_.last_ok}, {"last_error", st_.last_error},
             {"alert_day", st_.alert_day},   {"paid_alert_day", st_.paid_alert_day},   {"feeds_owner", rep.held ? "old_osa" : "osa"},     {"tried", rep.tried},
             {"providers", provs}};
  atomic_write(dir + "/chain.json", chain.dump(1) + "\n");
  if(!rep.event.empty()) {
    J ev = {{"time", cal::et_iso(now)}, {"service", cfg_.service}, {"event", rep.event}, {"provider", st_.current},
            {"primary", prim.name},     {"paid_primary", prim.paid}, {"level", level_name(rep.level)}, {"error", st_.last_error}};
    append_jsonl(dir + "/events.jsonl", ev);
    std::cerr << "provider chain " << cfg_.service << ": " << rep.event << " (" << level_name(rep.level) << ")"
              << (st_.current.empty() ? "" : ", now on " + st_.current) << (st_.last_error.empty() ? "" : ": " + st_.last_error) << "\n";
  }
}

void tag_records(std::vector<J> &records, const std::string &provider) {
  for(J &r : records)
    if(r.is_object()) r["source"] = provider;
}

std::string feed_test_leftover(const std::string &prod_data, const std::string &service, const J &status, bool osa_owns_now) {
  if(osa_owns_now || !status.is_object()) return "";
  std::string writer;
  if(status.contains("feeds_owner") && status["feeds_owner"].is_string()) writer = status["feeds_owner"].get<std::string>();
  else {
    J chain;
    if(read_json(service_dir(prod_data, service) + "/chain.json", chain) && chain.is_object()) writer = chain.value("feeds_owner", "");
  }
  if(renamed_source(writer) != "osa") return "";
  std::string at = status.value("updated", "");
  return "from the feed test at " + (at.empty() ? std::string("an unknown time") : at) + ", not current";
}

std::vector<ServiceRow> read_service_rows(const std::string &prod_data) {
  std::vector<ServiceRow> out;
  const bool osa_owns = read_feeds_owner(prod_data).osa();
  std::vector<std::string> names = service_names();   // the data types, then any other service (news supplements)
  std::vector<std::string> more;
  std::error_code ec;
  for(const auto &e : fs::directory_iterator(prod_data + "/services", ec))
    if(e.is_directory() && std::find(names.begin(), names.end(), e.path().filename().string()) == names.end() &&
       fs::exists(e.path() / "status.json"))
      more.push_back(e.path().filename().string());
  std::sort(more.begin(), more.end());
  names.insert(names.end(), more.begin(), more.end());
  for(const auto &s : names) {
    ServiceRow r;
    r.service = s;
    J j;
    if(read_json(service_status_path(prod_data, s), j) && j.is_object()) {
      r.level = level_of(j);
      r.provider = j.value("provider", "");
      r.primary = j.value("primary", "");
      r.updated = j.value("updated", "");
      r.last_error = j.value("last_error", "");
      r.ok = j.value("ok", false);
      r.on_fallback = j.value("on_fallback", false);
      r.paid_fallback = j.value("paid_fallback", false);
      if(j.contains("failed") && j["failed"].is_array())
        for(const auto &n : j["failed"])
          if(n.is_string()) r.failed.push_back(n.get<std::string>());
      r.paid_disabled = j.value("paid_disabled", false);
      if(j.contains("partial") && j["partial"].is_object()) {   // A241
        const J &pt = j["partial"];
        size_t n = pt.contains("missing") && pt["missing"].is_array() ? pt["missing"].size() : 0,
               a = pt.contains("answered") && pt["answered"].is_array() ? pt["answered"].size() : 0;
        std::string b = pt.value("backup", "");
        r.partial = pt.value("provider", "") + " left " + std::to_string(n) + " symbol(s) out, " +
                    (b.empty() ? std::string("no backup asked") : "backup " + b + " answered " + std::to_string(a));
      }
      if(j.contains("disabled") && j["disabled"].is_array())
        for(const J &d : j["disabled"])
          if(d.is_string()) r.disabled.push_back(d.get<std::string>());
      // a status left from a feed test (osa_prod owned the feeds then, not now): HELD with a note, never a FAIL
      if(r.level != Level::None && r.level != Level::Disabled && r.level != Level::Held) {
        r.leftover = feed_test_leftover(prod_data, s, j, osa_owns);
        if(!r.leftover.empty()) r.level = Level::Held;
      }
    }
    out.push_back(r);
  }
  return out;
}

std::string row_text(const ServiceRow &r) {
  std::string t = r.service + " " + level_name(r.level);
  std::string off;
  for(const auto &d : r.disabled) off += (off.empty() ? "" : ", ") + d;
  std::string tail = off.empty() ? "" : " (disabled: " + off + ")";
  switch(r.level) {
    case Level::None: return t + " (no status yet)";
    case Level::Disabled: return t + ": every provider is disabled in etc/feeds.json (" + off + "): not used";
    case Level::Held:
      if(!r.leftover.empty())
        return t + " (" + r.leftover + "; the old OSA owns the feeds" + (r.last_error.empty() ? "" : "; its last error: " + r.last_error) + ")";
      return t + " (the old OSA owns the feeds)";
    case Level::Pass: return t + " on " + r.provider + tail;
    default:
      if(r.ok && !r.on_fallback && r.failed.empty() && !r.paid_disabled && !r.partial.empty())
        return t + " on " + r.provider + ": " + r.partial + tail;
      if(r.paid_disabled) return t + ": every paid provider is disabled (" + off + ")" + (r.provider.empty() ? "" : ", on free " + r.provider);
      if(!r.ok) return t + ": no provider answered (" + r.last_error + ")";
      if(!r.failed.empty()) {
        std::string names;
        for(const auto &n : r.failed) names += (names.empty() ? "" : ", ") + n;
        return t + ": " + names + " failing, others answered (" + r.last_error + ")";
      }
      return t + ": on backup " + r.provider + ", " + (r.paid_fallback ? "paid " : "") + "primary " + r.primary + " down (" +
             r.last_error + ")";
  }
}

}  // namespace osa::data
