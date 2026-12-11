/*
Copyright (c) 2022-2026 DataReel Software Development

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation, either version 3 of the License, or
(at your option) any later version, with the additional terms in the
NOTICE file.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU
General Public License for more details.

You should have received a copy of the GNU General Public License
along with this program. If not, see <https://www.gnu.org/licenses/>.

NOT FINANCIAL ADVICE: for data analysis only; see NOTICE.
*/
// SPDX-License-Identifier: GPL-3.0-or-later

// osa_settings_service: the settings service of osa_prod's settings window (cpp/bin/osa_settings), in C++ (personal
// 11/23/2026: osa_prod is the only home of the C++ windows and loads no osa_public code). The same JSON line protocol
// as osa_public's settings_service.py (one request per line on stdin, one answer per line on stdout):
//
//   osa_settings_service [--data-dir DIR] [--manager-dir DIR] [--store-dir DIR] [--core NAME] serve [--window W]
//   osa_settings_service --check-defaults       the catalog's defaults against osa_prod's own (exit 1 on a difference)
//
// Requests {"id": N, "cmd": ...}: describe, status, check {target, overrides}, impact {target, saved, edited, ...},
// save {target, overrides, note, expected_sha}, restore {target, change_id, side, note, expected_sha}, ping, warm,
// quit. Answers {"id": N, "ok": true, ...} or {"id": N, "ok": false, "error": TEXT}.
//
// What a save goes through is what osa_prod's programs read the files with: the catalog ranges and the cross-setting
// rules (settings_store.py's, ported here), then the program's own loader on the text a save writes: the trader's
// settings::load (strict, cpp/osa_trader/settings.h), the SIP manager's sip::load_config, the news manager's
// news::load_config; the SIP manager's day plan with its sip::simulate. A save: lock, refused when the file changed
// on disk since it was loaded, backup to <store>/backups/<target>/, atomic write keeping the file's mode, one change
// record in <store>/changes.jsonl (the same store and record as osa_public's Python, so either history restores).
#include <fcntl.h>
#include <pwd.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <map>
#include <regex>
#include <set>
#include <sstream>
#include <string>
#include <vector>

#include "settings_catalog_data.h"
#include "settings_model.h"

#include "agbrf.h"
#include "plan_rules.h"
#include "settings.h"

#include "mgr_core.h"
#include "news_plan.h"
#include "sip_manager.h"

namespace fs = std::filesystem;
using osaset::ojson;

// ----------------------------------------------------------- //
// small helpers
// ----------------------------------------------------------- //
static std::string Env(const char *k, const std::string &d = "")
{
  const char *v = getenv(k);
  return v && *v ? v : d;
}
static std::string Home() { return Env("HOME", "."); }
static std::string Expand(const std::string &p) { return p.rfind("~/", 0) == 0 ? Home() + p.substr(1) : p; }

static ojson Catalog()
{
  static ojson c = ojson::parse(osaset::CATALOG_JSON);
  return c;
}

static std::string Join(const std::vector<std::string> &v, const std::string &sep)
{
  std::string s;
  for(size_t i = 0; i < v.size(); i++) s += (i ? sep : "") + v[i];
  return s;
}

static std::string G(double v) { return osaset::FormatG(v); }
static bool IsNum(const ojson &v) { return v.is_number() && !v.is_boolean(); }
static double Num(const ojson &v) { return v.get<double>(); }
static std::string Repr(const ojson &v)
{
  if(v.is_string()) return "'" + v.get<std::string>() + "'";
  if(v.is_null()) return "None";
  if(v.is_boolean()) return v.get<bool>() ? "True" : "False";
  return osaset::PyStr(v);
}

static std::string ReadFile(const std::string &path, bool *ok = nullptr)
{
  std::ifstream f(path, std::ios::binary);
  if(ok) *ok = (bool)f;
  if(!f) return "";
  std::ostringstream s;
  s << f.rdbuf();
  return s.str();
}

// Python json.dumps(x, sort_keys=True) of a record
static ojson Sorted(const ojson &v)
{
  if(v.is_object()) {
    std::vector<std::string> keys;
    for(auto it = v.begin(); it != v.end(); ++it) keys.push_back(it.key());
    std::sort(keys.begin(), keys.end());
    ojson out = ojson::object();
    for(const auto &k : keys) out[k] = Sorted(v.at(k));
    return out;
  }
  if(v.is_array()) {
    ojson out = ojson::array();
    for(const auto &x : v) out.push_back(Sorted(x));
    return out;
  }
  return v;
}

static std::string Stamp(time_t t)
{
  char b[32];
  strftime(b, sizeof b, "%Y%m%d_%H%M%S", localtime(&t));
  return b;
}
static std::string IsoSeconds(time_t t)
{
  char b[32];
  strftime(b, sizeof b, "%Y-%m-%dT%H:%M:%S", localtime(&t));
  return b;
}
static std::string Today()
{
  time_t t = time(nullptr);
  char b[16];
  strftime(b, sizeof b, "%Y-%m-%d", localtime(&t));
  return b;
}

// ----------------------------------------------------------- //
// paths (settings_store.default_*)
// ----------------------------------------------------------- //
struct Paths {
  std::string data, var, manager, store;
  bool live_paths = true;
};

static std::string PickPath(const std::string &fresh, const std::string &old)
{
  std::error_code ec;
  if(fs::exists(fresh, ec)) return fresh;
  if(fs::exists(old, ec)) return old;
  return fresh;
}

// ----------------------------------------------------------- //
// targets
// ----------------------------------------------------------- //
struct Target {
  std::string name, title, path, section, tab, kind, family, mode, api;
  bool shared = false, virtual_acct = false, implemented = true;
  std::vector<std::string> group_ids;
  ojson defaults = ojson::object();
  std::string apply_note;
};

static std::map<std::string, const ojson *> SpecIndex(const Target &t)
{
  static ojson cat = Catalog();
  std::map<std::string, const ojson *> out;
  for(const auto &gid : t.group_ids)
    for(const auto &s : cat["groups"][gid]["settings"]) out[s["key"].get<std::string>()] = &s;
  return out;
}

static ojson Effective(const Target &t, const ojson &overrides)
{
  ojson out = t.defaults;
  for(auto it = overrides.begin(); it != overrides.end(); ++it) out[it.key()] = it.value();
  return out;
}

struct Check { std::vector<std::string> errors, warnings; };

// settings_store._check_value
static void CheckValue(const ojson &spec, const ojson &value, std::vector<std::string> &errors, bool virt)
{
  static ojson cat = Catalog();
  std::string key = spec["key"], kind = spec["kind"];
  std::string name = key + " (" + spec["label"].get<std::string>() + ")";
  auto list_of = [&](auto pred) {
    if(!value.is_array()) return false;
    for(const auto &x : value) if(!pred(x)) return false;
    return true;
  };
  if(kind == "float" || kind == "int") {
    if(!IsNum(value)) { errors.push_back(name + ": " + Repr(value) + " is not a number"); return; }
    double v = Num(value);
    if(kind == "int" && v != std::floor(v)) errors.push_back(name + ": " + G(v) + " is not a whole number");
    if(!spec["min"].is_null() && v < spec["min"].get<double>())
      errors.push_back(name + ": " + G(v) + " is under the lowest allowed " + G(spec["min"].get<double>()));
    ojson hi = virt && !spec["virtual_max"].is_null() ? spec["virtual_max"] : spec["max"];
    if(!hi.is_null() && v > hi.get<double>()) errors.push_back(name + ": " + G(v) + " is over the highest allowed " + G(hi.get<double>()));
  }
  else if(kind == "bool") { if(!value.is_boolean()) errors.push_back(name + ": " + Repr(value) + " is not true or false"); }
  else if(kind == "time") { if(!value.is_string() || osaset::HhmmMinutes(value.get<std::string>()) < 0) errors.push_back(name + ": " + Repr(value) + " is not a time HH:MM"); }
  else if(kind == "date") {
    bool empty = value.is_null() || (value.is_string() && value.get<std::string>().empty()) || (value.is_boolean() && !value.get<bool>());
    if(!empty && !(value.is_string() && osaset::IsDate(value.get<std::string>())))
      errors.push_back(name + ": " + Repr(value) + " is not a date YYYY-MM-DD");
  }
  else if(kind == "choice") {
    ojson v = value;
    if(value.is_boolean() && cat["bool_choices"].contains(key)) v = cat["bool_choices"][key][value.get<bool>() ? "true" : "false"];
    bool ok = false;
    for(const auto &c : spec["choices"]) if(v == c) ok = true;
    if(!ok) {
      std::vector<std::string> cs;
      for(const auto &c : spec["choices"]) cs.push_back(c.get<std::string>());
      errors.push_back(name + ": " + Repr(value) + " is not one of " + Join(cs, ", "));
    }
  }
  else if(kind == "symbols") { if(!list_of([](const ojson &x) { return x.is_string(); })) errors.push_back(name + ": must be a list of ticker symbols"); }
  else if(kind == "sessions") {
    if(!list_of([](const ojson &x) { return x == "pre" || x == "regular" || x == "post"; }))
      errors.push_back(name + ": must be a list of sessions: pre, regular, post");
  }
  else if(kind == "ints") {
    bool has_min = !spec["min"].is_null();
    double mn = has_min ? spec["min"].get<double>() : 0;
    if(!list_of([&](const ojson &x) { return x.is_number_integer() && (has_min ? x.get<double>() >= mn : x.get<double>() > 0); }))
      errors.push_back(name + ": must be a list of whole numbers " + (has_min ? "of at least " + G(mn) : std::string("over 0")));
  }
  else if(kind == "text") {
    if(!(value.is_string() && !osaset::Trim(value.get<std::string>()).empty())) errors.push_back(name + ": must not be empty");
  }
  else if(kind == "checks") {
    std::set<std::string> ok;
    for(const auto &c : cat["kinds"]["checks"]) ok.insert(c.get<std::string>());
    if(!list_of([&](const ojson &x) { return x.is_string() && ok.count(x.get<std::string>()); }))
      errors.push_back(name + ": must be a list of checks: " + Join(std::vector<std::string>(ok.begin(), ok.end()), ", "));
  }
  else if(kind == "ratings") {
    std::vector<std::string> rs;
    for(const auto &c : cat["kinds"]["ratings"]) rs.push_back(c.get<std::string>());
    if(!(value.is_array() && !value.empty() &&
         list_of([&](const ojson &x) { return x.is_string() && std::count(rs.begin(), rs.end(), x.get<std::string>()); })))
      errors.push_back(name + ": must be a list of one or more news ratings: " + Join(rs, ", "));
  }
  // json: the program's own loader (check_text) checks it at save
}

// ----------------------------------------------------------- //
// the analyzer options (the SIP manager's profiles)
// ----------------------------------------------------------- //
static std::vector<std::string> UnknownOptions(const ojson &args, const ojson &known)
{
  std::vector<std::string> bad;
  size_t i = 0;
  while(i < args.size()) {
    std::string a = args[i].get<std::string>();
    std::string opt = a.substr(0, a.find('='));
    if(opt.rfind("--", 0) != 0 || !known.contains(opt)) { bad.push_back(a); i++; continue; }
    i += known[opt].value("takes_value", false) && a.find('=') == std::string::npos ? 2 : 1;
  }
  return bad;
}

// ----------------------------------------------------------- //
// the service
// ----------------------------------------------------------- //
class Service {
public:
  Service(const Paths &p, const std::string &window, const std::string &core) : P(p), core_arg_(core) { Build(window); }

  ojson Describe();
  ojson Status();
  ojson CheckReq(const ojson &req);
  ojson Save(const ojson &req);
  ojson Restore(const ojson &req);
  ojson Impact(const ojson &req);

private:
  void Build(std::string window);
  void Add(Target t);
  const Target &Get(const std::string &name) const
  {
    auto it = targets_.find(name);
    if(it == targets_.end()) throw std::runtime_error("KeyError: no settings tab '" + name + "' in this window");
    return it->second;
  }
  Check Checks(const Target &t, const ojson &overrides);
  std::string CheckText(const Target &t, const std::string &text);    // "" or why the program refuses it
  std::string ApplyNote(const Target &t);
  std::vector<std::string> CronModes();
  ojson SaveImpl(const Target &t, const ojson &overrides, const std::string &note, const std::string &expected,
                 const ojson *comments, const std::string &action, const ojson &extra);
  ojson TraderImpact(const Target &t, const ojson &req);
  ojson ManagerImpact(const Target &t, const ojson &req);

  Paths P;
  std::string core_arg_, window_;
  bool split_ = false;
  std::map<std::string, Target> targets_;
  std::vector<std::string> order_;
  ojson records_ = ojson::array();
  ojson groups_ = ojson::object();
  ojson history_targets_;
};

void Service::Add(Target t)
{
  static ojson cat = Catalog();
  for(const auto &g : t.group_ids) if(!groups_.contains(g)) groups_[g] = cat["groups"][g];
  ojson rec = { { "name", t.name }, { "title", t.title }, { "path", t.path }, { "section", t.section }, { "tab", t.tab },
                { "kind", t.kind }, { "mode", t.mode.empty() ? ojson() : ojson(t.mode) }, { "api", t.api.empty() ? ojson() : ojson(t.api) },
                { "shared", t.shared }, { "groups", t.group_ids }, { "defaults", t.defaults } };
  if(t.kind == "api") rec["implemented"] = t.implemented;
  if(t.kind != "trader" && t.kind != "account") rec["apply_note"] = ApplyNote(t);
  records_.push_back(rec);
  order_.push_back(t.name);
  targets_[t.name] = t;
}

void Service::Build(std::string window)
{
  static ojson cat = Catalog();
  const std::string legacy = cat["legacy_api"];
  auto own_dir = [&](const std::string &api) { return P.data + "/trading" + (api == legacy ? "" : "/" + api); };
  auto mode_file = [&](const std::string &mode) { return cat["mode_files"][mode].get<std::string>(); };
  std::error_code ec;
  split_ = fs::exists(own_dir(legacy) + "/" + mode_file("paper"), ec) || fs::exists(own_dir(legacy) + "/" + mode_file("live"), ec);
  if(window == "manager") window = "sip";
  if((window == "paper" || window == "live") && !split_) window = "trader";
  if(!cat["window_titles"].contains(window)) throw std::runtime_error("unknown settings window '" + window + "'");
  window_ = window;
  bool every = window == "all", brokers = every || window == "trader";
  ojson trader_defaults;
  {
    std::string err;
    trader_defaults = ojson::parse(otr::settings::DEFAULTS_JSON);
  }
  auto account = [&](const std::string &mode, const std::string &api, const std::string &tab) {
    Target t;
    t.kind = "account"; t.family = "trader"; t.mode = mode; t.api = api; t.section = api; t.tab = tab;
    t.name = api == legacy ? "trader-" + mode : "trader-" + api + "-" + mode;
    std::string who = api == legacy ? "" : cat["api_titles"].value(api, api) + " ";
    t.title = mode == "live" ? who + "Live trader (REAL MONEY)" : who + "Paper trader";
    t.path = own_dir(api) + "/" + mode_file(mode);
    t.group_ids = cat["tab_groups"][api == legacy ? "account" : "account_api"].get<std::vector<std::string>>();
    t.defaults = trader_defaults;
    Add(t);
  };
  if(split_) {
    for(auto [mode, text] : { std::pair<std::string, std::string>{ "paper", "Paper trader" }, { "live", "Live trader (real money)" } })
      if(brokers || window == mode) account(mode, legacy, text);
  }
  else if(brokers) {
    Target t;
    t.kind = "trader"; t.family = "trader"; t.name = "trader"; t.title = "SIP trader"; t.section = legacy; t.tab = "SIP trader";
    t.shared = true;
    t.path = P.data + "/trading/trade_settings.json";
    t.group_ids = cat["tab_groups"]["trader"].get<std::vector<std::string>>();
    t.defaults = trader_defaults;
    Add(t);
  }
  if(brokers)
    for(const auto &a : cat["apis"]) {
      std::string api = a["name"];
      if(api == legacy) continue;
      account("paper", api, "Paper trader");
      account("live", api, "Live trader (real money)");
    }
  if(every || window == "api")
    for(const auto &a : cat["apis"]) {
      if(!a.value("in_api_window", false)) continue;
      std::string api = a["name"];
      Target t;
      t.kind = "api"; t.family = "trader"; t.api = api; t.name = "api-" + api; t.section = "api";
      t.title = cat["api_titles"].value(api, api) + " API";
      t.tab = "SIP trader " + t.title;
      t.path = P.data + "/trading/" + api + "/api_settings.json";
      t.group_ids = cat["tab_groups"]["api-" + api].get<std::vector<std::string>>();
      t.defaults = a["defaults"];
      t.implemented = a.value("implemented", false);
      Add(t);
    }
  if(every || window == "sip") {
    Target t;
    t.kind = "manager"; t.family = "manager"; t.name = "manager"; t.title = "SIP process manager"; t.section = "manager";
    t.tab = "SIP process manager";
    t.path = osam::state_config(P.manager);
    t.group_ids = cat["tab_groups"]["manager"].get<std::vector<std::string>>();
    t.defaults = cat["defaults"]["manager"];
    Add(t);
  }
  if(every || window == "news") {
    std::string news_state = fs::path(P.manager).parent_path().string() + "/osa_news_manager";
    Target q;
    q.kind = "news"; q.family = "news"; q.name = "news-queue"; q.title = "News queue (news manager)"; q.section = "news";
    q.tab = "Closed-market queue";
    q.path = osam::state_config(news_state);
    q.group_ids = cat["tab_groups"]["news-queue"].get<std::vector<std::string>>();
    q.defaults = cat["defaults"]["news-queue"];
    Add(q);
    Target h;
    h.kind = "news"; h.family = "news"; h.name = "news-hot"; h.title = "News hot list"; h.section = "news"; h.tab = "Hot list";
    h.path = P.data + "/news/hot/settings.json";
    h.group_ids = cat["tab_groups"]["news-hot"].get<std::vector<std::string>>();
    h.defaults = cat["defaults"]["news-hot"];
    Add(h);
  }
  if(window == "all" || window == "history") history_targets_ = nullptr;
  else {
    std::vector<std::string> names(order_.begin(), order_.end());
    std::sort(names.begin(), names.end());
    history_targets_ = names;
  }
}

std::vector<std::string> Service::CronModes()
{
  // osa_prod: the trader manager runs the cycles (its crontab ensure lines name the mode); an older direct cycle line
  // too. Uncommented osa_prod lines only.
  std::vector<std::string> modes;
  FILE *p = popen("crontab -l 2>/dev/null", "r");
  if(!p) return modes;
  std::string text;
  char buf[4096];
  while(fgets(buf, sizeof buf, p)) text += buf;
  pclose(p);
  std::istringstream in(text);
  std::string line;
  static const std::regex re(R"(osa_(?:sip_)?trader(?:_manager)?\.sh\b.*?--mode[ =](\w+))");
  while(std::getline(in, line)) {
    std::string t = osaset::Trim(line);
    if(t.empty() || t[0] == '#' || t.find("/osa_prod/") == std::string::npos) continue;
    std::smatch m;
    if(std::regex_search(t, m, re) && std::find(modes.begin(), modes.end(), m[1].str()) == modes.end()) modes.push_back(m[1].str());
  }
  return modes;
}

std::string Service::ApplyNote(const Target &t)
{
  if(t.kind == "account")
    return std::string(t.mode == "live" ? "Only the LIVE trader (real money) reads this file" : "Only the paper (and dry run) trader reads this file") +
           ", at the start of every cycle: the change applies from the next 5 minute cycle.";
  if(t.kind == "trader") {
    static ojson cat = Catalog();
    std::vector<std::string> names;
    for(const auto &m : CronModes()) names.push_back(cat["accounts"].value(m, m));
    std::string running = names.empty() ? "no account (no trader manager in the crontab)" : Join(names, ", ");
    return "One settings file for every account. The crontab runs the trader now for: " + running + ". Live trading uses this "
           "same file but replaces the live_* limits and the goal with its own (Live (real money) limits group). The trader "
           "reads it at the start of every cycle: the change applies from the next 5 minute cycle.";
  }
  if(t.kind == "api")
    return "Paper and live read this file each time a trader run connects to " + Catalog()["api_titles"].value(t.api, t.api) +
           ": the change applies from the next cycle or fast pass.";
  if(t.name == "manager")
    return "The running SIP manager keeps its settings until it is told to reload (osa_sip_manager.sh reload); the cron "
           "'ensure' check reads this file every minute.";
  if(t.name == "news-queue")
    return "The running news manager keeps its settings until it is told to reload (osa_news_manager.sh reload): the "
           "queue's next pass uses them.";
  return "The news manager reads this file at start and on reload (osa_news_manager.sh reload); SIP and the traders read "
         "the hot list it writes.";
}

static int Mins(const ojson &s, const char *k) { return osaset::HhmmMinutes(s.value(k, std::string())); }

Check Service::Checks(const Target &t, const ojson &overrides)
{
  Check c;
  auto &e = c.errors, &w = c.warnings;
  std::vector<std::string> unknown;
  for(auto it = overrides.begin(); it != overrides.end(); ++it) if(!t.defaults.contains(it.key())) unknown.push_back(it.key());
  std::sort(unknown.begin(), unknown.end());
  if(!unknown.empty()) e.push_back("unknown settings: " + Join(unknown, ", "));
  ojson known = ojson::object();
  for(auto it = overrides.begin(); it != overrides.end(); ++it) if(t.defaults.contains(it.key())) known[it.key()] = it.value();
  ojson s = Effective(t, known);
  bool virt = t.virtual_acct;
  for(auto &kv : SpecIndex(t)) CheckValue(*kv.second, s.contains(kv.first) ? s[kv.first] : ojson(), e, virt);
  if(t.kind == "api" && overrides.value("enabled", false) && !t.implemented)
    e.push_back(t.title + ": a framework only (not built yet), it can't be turned on");
  if(!e.empty()) return c;

  if(t.family == "trader" && t.kind != "api") {
    auto order = [&](std::vector<std::string> keys, const std::string &what, bool error) {
      std::vector<int> v;
      for(auto &k : keys) v.push_back(Mins(s, k.c_str()));
      std::vector<int> sv = v;
      std::sort(sv.begin(), sv.end());
      bool uniq = std::set<int>(v.begin(), v.end()).size() == v.size();
      if(v != sv || !uniq) {
        std::vector<std::string> parts;
        for(auto &k : keys) parts.push_back(k + " " + s[k].get<std::string>());
        (error ? e : w).push_back(what + ": " + Join(parts, " < ") + " must hold");
      }
    };
    order({ "entry_start", "entry_end", "flatten_at" }, "Regular session", true);
    if(!(Mins(s, "entry_end") <= Mins(s, "manage_end") && Mins(s, "manage_end") < Mins(s, "flatten_at")))
      e.push_back("Regular session: entry_end " + s["entry_end"].get<std::string>() + " <= manage_end " + s["manage_end"].get<std::string>() +
                  " < flatten_at " + s["flatten_at"].get<std::string>() + " must hold");
    if(Mins(s, "flatten_at") >= 16 * 60) e.push_back("flatten_at " + s["flatten_at"].get<std::string>() + " must be before 16:00 (the regular session ends)");
    if(Mins(s, "entry_start") < 9 * 60 + 30)
      w.push_back("entry_start " + s["entry_start"].get<std::string>() + " is before the 9:30 open: regular entries can't fill before it");
    if(s.value("extended_hours", false)) {
      order({ "pre_entry_start", "pre_entry_end" }, "Pre-market", true);
      order({ "post_entry_start", "post_entry_end", "ext_flatten_at" }, "After hours", true);
      order({ "ext_manage_end", "ext_flatten_at" }, "After hours", true);
      if(Mins(s, "pre_entry_start") < 4 * 60 || Mins(s, "pre_entry_end") > 9 * 60 + 30) e.push_back("pre-market entries must be inside 04:00-09:30");
      if(Mins(s, "post_entry_start") < 16 * 60 || Mins(s, "ext_flatten_at") >= 20 * 60) e.push_back("after-hours entries and the flatten must be inside 16:00-20:00");
    }
    auto n = [&](const char *k) { return s.contains(k) && IsNum(s[k]) ? s[k].get<double>() : 0.0; };
    if(n("min_price") > n("max_price")) e.push_back("min_price " + osaset::PyStr(s["min_price"]) + " is over max_price " + osaset::PyStr(s["max_price"]) + ": nothing could be traded");
    if(n("score_fair") > n("score_good")) e.push_back("score_fair " + osaset::PyStr(s["score_fair"]) + " must be at or under score_good " + osaset::PyStr(s["score_good"]));
    std::string period = s.value("goal_period", std::string());
    if(s.value("goal_enabled", false) && (period == "daily" || period == "weekly" || period == "monthly")) {
      double edge = n("goal_win_rate") * n("goal_reward_risk") - (1 - n("goal_win_rate"));
      if(edge <= 0) {
        char b[32];
        snprintf(b, sizeof b, "%.2f", edge);
        e.push_back("AGBRF: win rate " + osaset::PyStr(s["goal_win_rate"]) + " with reward:risk " + osaset::PyStr(s["goal_reward_risk"]) +
                    " has no edge (" + b + " per $ risked): the trader would refuse every cycle");
      }
    }
    for(auto [k, at] : { std::pair<const char *, const char *>{ "flatten_at", "15:55" }, { "ext_flatten_at", "19:50" } })
      if(s[k] != at)
        w.push_back(std::string(k) + " " + s[k].get<std::string>() + ": the crontab runs the scheduled flatten at " + at + "; it only acts at or after " + k +
                    ", so a time after " + at + " means no scheduled flatten that day");
    if(n("max_risk_per_trade") > n("max_position_dollars")) w.push_back("max_risk_per_trade is over the position cost limit: the cost limit always sets the size");
    if(n("max_daily_loss") < n("max_risk_per_trade")) w.push_back("max_daily_loss is under one trade's risk: a single stopped trade trips the kill switch");
    if(n("max_total_exposure") < n("max_position_dollars")) w.push_back("max_total_exposure is under one position's cost: full positions can't be placed");
    if(s.value("dynamic_positions", false) && n("market_factor_bearish") == 0 && n("score_factor_poor") == 0)
      w.push_back("both the bearish and poor factors are 0: no entries on weak days");
    if(s.value("goal_enabled", false) && s.contains("goal_trades_regular")) {
      double caps = n("goal_trades_regular") + (s.value("extended_hours", false) ? n("goal_trades_pre") + n("goal_trades_post") : 0);
      if(caps * 3 > n("max_orders_per_day"))
        w.push_back("the session entry caps allow " + G(caps) + " entries a day; at up to 3 buy orders each that is " + G(caps * 3) +
                    " orders, over max_orders_per_day " + osaset::PyStr(s["max_orders_per_day"]) + ": the order cap stops entries first");
    }
    if(t.kind == "trader" && n("live_max_risk_per_trade") > n("live_position_dollars")) w.push_back("live_max_risk_per_trade is over live_position_dollars");
    if(t.kind == "account") {
      std::vector<std::string> shared_only;
      for(auto it = overrides.begin(); it != overrides.end(); ++it) if(it.key().rfind("live_", 0) == 0) shared_only.push_back(it.key());
      std::sort(shared_only.begin(), shared_only.end());
      if(!shared_only.empty())
        e.push_back(Join(shared_only, ", ") + ": only for the shared trade_settings.json; this account's own file sets the plain settings "
                    "(max_position_dollars, goal_amount, ...)");
    }
    return c;
  }
  if(t.name == "manager") {
    const ojson &days = s["days"];
    bool days_ok = days.is_array();
    if(days_ok) for(const auto &d : days) if(!d.is_number_integer() || d.get<int>() < 0 || d.get<int>() > 6) days_ok = false;
    if(!days_ok) e.push_back("days: a list of weekday numbers 0 (Monday) to 6 (Sunday)");
    else if(days.empty()) w.push_back("days is empty: SIP never runs");
    if(s["holidays"].is_array()) {
      for(const auto &d : s["holidays"]) if(!(d.is_string() && osaset::IsDate(d.get<std::string>()))) e.push_back("holidays: " + Repr(d) + " is not a date YYYY-MM-DD");
    }
    else e.push_back("holidays: '?' is not a date YYYY-MM-DD");
    std::vector<std::tuple<int, int, int>> spans;
    if(s["windows"].is_array()) {
      int i = 0;
      for(const auto &win : s["windows"]) {
        i++;
        bool ok = win.is_array() && win.size() == 3;
        int a = ok && win[0].is_string() ? osaset::HhmmMinutes(win[0].get<std::string>()) : -1;
        int b = ok && win[1].is_string() ? osaset::HhmmMinutes(win[1].get<std::string>()) : -1;
        if(!ok || a < 0 || b < 0 || !win[2].is_number_integer() || win[2].get<long long>() < 1)
          e.push_back("windows row " + std::to_string(i) + ": " + osaset::PyDumps(win) + " must be [\"HH:MM\", \"HH:MM\", minutes >= 1]");
        else if(a >= b) e.push_back("windows row " + std::to_string(i) + ": from " + win[0].get<std::string>() + " must be before to " + win[1].get<std::string>());
        else spans.push_back({ a, b, i - 1 });
      }
    }
    std::sort(spans.begin(), spans.end());
    for(size_t k = 1; k < spans.size(); k++)
      if(std::get<0>(spans[k]) < std::get<1>(spans[k - 1]))
        w.push_back("windows rows " + std::to_string(std::get<2>(spans[k - 1]) + 1) + " and " + std::to_string(std::get<2>(spans[k]) + 1) +
                    " overlap: the smaller every-N wins there");
    std::set<std::string> names;
    if(s["anchors"].is_array()) {
      int i = 0;
      for(const auto &a : s["anchors"]) {
        i++;
        if(!a.is_object() || !a.contains("at") || !a["at"].is_string() || osaset::HhmmMinutes(a["at"].get<std::string>()) < 0 ||
           !a.contains("name") || !a["name"].is_string() || a["name"].get<std::string>().empty()) {
          e.push_back("anchors row " + std::to_string(i) + ": needs a name and a time 'at' HH:MM");
          continue;
        }
        std::string nm = a["name"];
        if(names.count(nm)) e.push_back("anchors: the name '" + nm + "' is used twice");
        names.insert(nm);
        for(const char *flag : { "finish_before", "preempt" }) if(a.contains(flag) && !a[flag].is_boolean()) e.push_back("anchors " + nm + ": " + flag + " must be true or false");
        if(a.contains("publish_within_min") && !a["publish_within_min"].is_null()) {
          const ojson &p = a["publish_within_min"];
          if(!IsNum(p) || p.get<double>() <= 0) e.push_back("anchors " + nm + ": publish_within_min must be empty or minutes > 0");
        }
      }
    }
    ojson profiles = s["profiles"];
    if(!profiles.is_object() || profiles.empty()) { e.push_back("profiles: at least one profile is needed"); profiles = ojson::object(); }
    ojson known = Catalog()["analyzer_options"];
    for(auto it = profiles.begin(); it != profiles.end(); ++it) {
      bool ok = it.value().is_array();
      if(ok) for(const auto &x : it.value()) if(!x.is_string()) ok = false;
      if(!ok) { e.push_back("profiles " + it.key() + ": options must be a list of strings"); continue; }
      for(const auto &bad : UnknownOptions(it.value(), known))
        e.push_back("profiles " + it.key() + ": " + bad + " is not an osa_sip_analyzer.py option (every run would fail)");
    }
    bool extra_ok = s["extra_args"].is_array();
    if(extra_ok) for(const auto &x : s["extra_args"]) if(!x.is_string()) extra_ok = false;
    if(!extra_ok) e.push_back("extra_args: must be a list of strings");
    else for(const auto &bad : UnknownOptions(s["extra_args"], known)) e.push_back("extra_args: " + bad + " is not an osa_sip_analyzer.py option (every run would fail)");
    const ojson &order = s["profile_order"];
    if(!order.is_array() || order.empty()) e.push_back("profile_order: at least one profile");
    if(order.is_array()) for(const auto &nm : order) if(!profiles.contains(nm.get<std::string>())) e.push_back("profile_order names '" + nm.get<std::string>() + "', which is not a profile");
    for(auto it = profiles.begin(); it != profiles.end(); ++it) {
      bool in = false;
      if(order.is_array()) for(const auto &nm : order) if(nm == it.key()) in = true;
      if(!in) w.push_back("profile '" + it.key() + "' is not in profile_order: it is never used");
    }
    if(order.is_array())
      for(const auto &nm : order) {
        ojson v = s["default_minutes"].is_object() && s["default_minutes"].contains(nm.get<std::string>()) ? s["default_minutes"][nm.get<std::string>()] : ojson();
        if(!IsNum(v) || v.get<double>() <= 0) w.push_back("default_minutes has no time for '" + nm.get<std::string>() + "': the longest one is assumed");
      }
    if(IsNum(s["hang_sec"]) && IsNum(s["tick_sec"]) && s["hang_sec"].get<double>() <= s["tick_sec"].get<double>() * 5)
      e.push_back("hang_sec must be well above tick_sec, or a healthy manager is restarted");
    double mx = -1;
    if(s["default_minutes"].is_object()) for(const auto &v : s["default_minutes"]) if(IsNum(v)) mx = std::max(mx, v.get<double>());
    if(mx >= 0 && IsNum(s["max_run_minutes"]) && s["max_run_minutes"].get<double>() < mx)
      w.push_back("max_run_minutes is under a profile's assumed run time: those runs are stopped");
    if(!e.empty()) return c;
    try {   // the planner itself fails: the manager would too
      osam::json config = osam::json::parse(s.dump());
      auto day = osam::Date::parse(Today());
      for(int i = 0; day && i < 14; i++, day = day->add_days(1)) {
        bool on = false;
        for(const auto &d : config["days"]) if(d.get<int>() == day->weekday()) on = true;
        for(const auto &h : config["holidays"]) if(h.get<std::string>() == day->iso()) on = false;
        if(!on) continue;
        osam::sip::simulate(config, *day, [&](double, const std::string &profile) {
          return 60.0 * (config["default_minutes"].contains(profile) ? config["default_minutes"][profile].get<double>() : 8.0);
        }, {});
        break;
      }
    }
    catch(const std::exception &ex) { e.push_back(std::string("the day plan fails with these settings: ") + ex.what()); }
    return c;
  }
  if(t.name == "news-queue") {
    int start = Mins(s, "queue_open_at"), ff = Mins(s, "fast_from"), ft = Mins(s, "fast_to");
    if(ff >= ft) e.push_back("fast_from " + s["fast_from"].get<std::string>() + " must be before fast_to " + s["fast_to"].get<std::string>());
    if(start > ff) e.push_back("queue_open_at " + s["queue_open_at"].get<std::string>() + " must be at or before fast_from " + s["fast_from"].get<std::string>() + " (the open the items are fresh from)");
    else if(ff - start > 30) w.push_back("queue_open_at is " + std::to_string(ff - start) + " minutes before the open: the checks' quotes are that old at the open");
    if(s["fast_from"] != "04:00") w.push_back("fast_from is not 04:00: SIP's pre-market runs start at 4:00");
    if(!s.value("queue_enabled", true)) w.push_back("the queue is off: weekend and overnight news will be too old for Monday's lists");
    return c;
  }
  if(t.name == "news-hot") {
    bool up = false;
    if(s["ratings"].is_array()) for(const auto &r : s["ratings"]) if(r == "explode" || r == "up_lot") up = true;
    if(!up) w.push_back("no up rating (explode, up_lot) is hot: SIP gets no news hot picks");
    if(IsNum(s["min_conf"]) && s["min_conf"].get<double>() > 0.8) w.push_back("min_conf " + G(s["min_conf"].get<double>()) + ": very few items are rated that sure");
  }
  return c;
}

// "" or why the program that reads the file refuses the text (settings_store.Target.check_text)
std::string Service::CheckText(const Target &t, const std::string &text)
{
  char dir[] = "/tmp/osa_settings_check.XXXXXX";
  if(!mkdtemp(dir)) return "";
  std::string name = t.kind == "account" ? fs::path(t.path).filename().string() : t.kind == "trader" ? "trade_settings.json" : "config.json";
  std::string path = std::string(dir) + "/" + name;
  { std::ofstream f(path, std::ios::binary); f << text; }
  std::string why;
  try {
    if(t.kind == "trader" || t.kind == "account") {
      try { otr::settings::load(path, t.kind == "account", true); }
      catch(const std::exception &ex) { why = std::string("the trader would refuse this file: ") + ex.what(); }
    }
    else if(t.kind == "api") {
      ojson d = ojson::parse(text, nullptr, false);
      if(d.is_object() && d.value("enabled", false) && !t.implemented) why = "the trader would refuse this file: a framework API (not built yet) can't be turned on";
    }
    else if(t.name == "manager") {
      try { osam::sip::load_config(path); }
      catch(const std::exception &ex) { why = std::string("the SIP manager would refuse this file: ") + ex.what(); }
    }
    else if(t.name == "news-queue") {
      try { osam::news::load_config(path); }
      catch(const std::exception &ex) { why = std::string("the news manager would refuse this file: ") + ex.what(); }
    }
  }
  catch(...) { why = "the file could not be checked"; }
  std::error_code ec;
  fs::remove_all(dir, ec);
  return why;
}

static osaset::Target ModelTarget(const Target &t)
{
  osaset::Target m;
  m.name = t.name; m.kind = t.kind; m.path = t.path; m.shared = t.shared; m.defaults = t.defaults;
  return m;
}

static std::string RenderText(const Target &t, const ojson &overrides, const ojson &comments)
{
  // the trader refuses unknown keys, comments included (settings_store.TraderTarget.render)
  return osaset::Render(ModelTarget(t), overrides, t.family == "trader" && t.kind != "api" ? ojson::object() : comments);
}

ojson Service::CheckReq(const ojson &req)
{
  const Target &t = Get(req.at("target"));
  ojson overrides = req.value("overrides", ojson::object());
  Check c = Checks(t, overrides);
  osaset::Loaded loaded = osaset::ReadSettingsFile(t.path, t.family == "trader" && t.kind != "api");
  return { { "errors", c.errors }, { "warnings", c.warnings }, { "text", RenderText(t, overrides, loaded.comments) } };
}

static std::string User()
{
  struct passwd *pw = getpwuid(getuid());
  return pw ? pw->pw_name : std::to_string(getuid());
}
static std::string Host()
{
  char b[256] = { 0 };
  gethostname(b, sizeof b - 1);
  return b;
}

// settings_store._atomic_write: temp file + fsync + rename, the file's mode kept (0664 for a new one)
static void AtomicWrite(const std::string &path, const std::string &text)
{
  fs::create_directories(fs::path(path).parent_path());
  struct stat st;
  mode_t mode = stat(path.c_str(), &st) == 0 ? (st.st_mode & 07777) : 0664;
  std::string tmpl = (fs::path(path).parent_path() / ("." + fs::path(path).filename().string() + ".XXXXXX")).string();
  std::vector<char> b(tmpl.begin(), tmpl.end());
  b.push_back(0);
  int fd = mkstemp(b.data());
  if(fd < 0) throw std::runtime_error("cannot write " + path);
  std::string tmp = b.data();
  size_t off = 0;
  while(off < text.size()) {
    ssize_t n = write(fd, text.data() + off, text.size() - off);
    if(n <= 0) { close(fd); unlink(tmp.c_str()); throw std::runtime_error("cannot write " + path); }
    off += (size_t)n;
  }
  fsync(fd);
  close(fd);
  chmod(tmp.c_str(), mode);
  if(rename(tmp.c_str(), path.c_str()) != 0) { unlink(tmp.c_str()); throw std::runtime_error("cannot write " + path); }
}

struct SaveError : std::runtime_error { bool stale; SaveError(const std::string &m, bool s = false) : std::runtime_error(m), stale(s) {} };

ojson Service::SaveImpl(const Target &t, const ojson &overrides, const std::string &note, const std::string &expected,
                        const ojson *comments_in, const std::string &action, const ojson &extra)
{
  if(osaset::Trim(note).empty()) throw SaveError("a note saying why is required for every change");
  fs::create_directories(P.store);
  int lk = open((P.store + "/.lock").c_str(), O_CREAT | O_WRONLY | O_APPEND, 0664);
  if(lk < 0) throw SaveError("cannot lock " + P.store);
  flock(lk, LOCK_EX);
  struct Unlock { int fd; ~Unlock() { flock(fd, LOCK_UN); close(fd); } } unlock{ lk };
  bool trader_file = t.family == "trader" && t.kind != "api";
  osaset::Loaded cur = osaset::ReadSettingsFile(t.path, trader_file);
  if(cur.sha != expected) throw SaveError(t.path + " changed on disk since it was loaded; reload it and redo the change", true);
  ojson comments = comments_in ? *comments_in : cur.comments;
  Check c = Checks(t, overrides);
  if(!c.errors.empty()) throw SaveError(Join(c.errors, "; "));
  std::string text = RenderText(t, overrides, comments);
  std::string why = CheckText(t, text);
  if(!why.empty()) throw SaveError(why);
  auto to_changes = [](const std::vector<osaset::Change> &ch) {
    ojson out = ojson::array();
    for(const auto &x : ch) out.push_back({ { "key", x.key }, { "old", x.old_v }, { "new", x.new_v } });
    return out;
  };
  auto changes = osaset::Diff(Effective(t, cur.overrides), Effective(t, overrides));
  auto set_changes = osaset::Diff(cur.overrides, overrides);
  if(changes.empty() && set_changes.empty() && cur.exists) throw SaveError("nothing changed");
  time_t now = time(nullptr);
  std::string backup;
  if(cur.exists) {
    std::string bdir = P.store + "/backups/" + t.name;
    fs::create_directories(bdir);
    std::string stem = fs::path(t.path).stem().string() + "." + Stamp(now);
    std::string path = bdir + "/" + stem + ".json";
    for(int n = 1; fs::exists(path); n++) path = bdir + "/" + stem + "_" + std::to_string(n) + ".json";
    std::ofstream f(path, std::ios::binary);
    f << ReadFile(t.path);
    backup = path;
  }
  AtomicWrite(t.path, text);
  std::string log = P.store + "/changes.jsonl";
  size_t count = osaset::ReadHistory(log, 1000000).size();
  ojson rec = { { "id", Stamp(now) + "_" + t.name + "_" + std::to_string(getpid()) + "_" + std::to_string(count) },
                { "time", IsoSeconds(now) }, { "user", User() }, { "host", Host() }, { "target", t.name }, { "file", t.path },
                { "action", action }, { "note", osaset::Trim(note) }, { "changes", to_changes(changes) },
                { "set_changes", to_changes(set_changes) }, { "before", cur.overrides }, { "after", overrides },
                { "comments_before", cur.comments }, { "comments_after", comments }, { "existed", cur.exists },
                { "backup", backup }, { "sha_before", cur.sha }, { "sha_after", osaset::Sha16(text) }, { "warnings", c.warnings },
                { "program", "osa_prod cpp/bin/osa_settings_service" } };
  for(auto it = extra.begin(); it != extra.end(); ++it) rec[it.key()] = it.value();
  std::string line = osaset::PyDumps(Sorted(rec)) + "\n";
  int fd = open(log.c_str(), O_CREAT | O_WRONLY | O_APPEND, 0664);
  if(fd < 0) throw SaveError("cannot write " + log);
  if(write(fd, line.data(), line.size()) != (ssize_t)line.size()) { close(fd); throw SaveError("cannot write " + log); }
  fsync(fd);
  close(fd);
  return rec;
}

ojson Service::Save(const ojson &req)
{
  const Target &t = Get(req.at("target"));
  try {
    ojson rec = SaveImpl(t, req.value("overrides", ojson::object()), req.value("note", std::string()), req.value("expected_sha", std::string()),
                         nullptr, "save", ojson::object());
    return { { "saved", true }, { "record", rec }, { "apply_note", ApplyNote(t) }, { "log", P.store + "/changes.jsonl" } };
  }
  catch(const SaveError &e) {
    ojson out = { { "saved", false }, { "reason", e.what() } };
    if(e.stale) out["stale"] = true;
    return out;
  }
}

ojson Service::Restore(const ojson &req)
{
  const Target &t = Get(req.at("target"));
  try {
    std::string id = req.at("change_id"), side = req.at("side");
    ojson rec;
    for(const auto &r : osaset::ReadHistory(P.store + "/changes.jsonl", 1000000)) if(r.value("id", std::string()) == id) { rec = r; break; }
    if(rec.is_null() || rec.value("target", std::string()) != t.name) throw SaveError("no " + t.name + " change " + id);
    if(side != "before" && side != "after") throw SaveError("restore side must be 'before' or 'after'");
    ojson comments = rec.value("comments_" + side, ojson::object());
    ojson r2 = SaveImpl(t, rec[side], req.value("note", std::string()), req.value("expected_sha", std::string()), &comments,
                        "restore " + side + " " + id, { { "restored_from", id } });
    return { { "saved", true }, { "record", r2 }, { "apply_note", ApplyNote(t) }, { "log", P.store + "/changes.jsonl" } };
  }
  catch(const SaveError &e) { return { { "saved", false }, { "reason", e.what() } }; }
}

ojson Service::Status()
{
  auto modes = CronModes();
  ojson notes = ojson::object();
  for(auto &kv : targets_) if(kv.second.family == "trader" && kv.second.kind != "api") notes[kv.first] = ApplyNote(kv.second);
  static ojson cat = Catalog();
  std::vector<std::string> names;
  for(const auto &m : modes) names.push_back(cat["accounts"].value(m, m));
  return { { "cron_modes", modes },
           { "who_reads", "The trader manager runs the trader now for: " + (names.empty() ? std::string("no account") : Join(names, ", ")) + "." },
           { "apply_notes", notes } };
}

ojson Service::Describe()
{
  static ojson cat = Catalog();
  std::string wm = cat["window_titles"][window_][0];          // osa_prod's own names: osa_prod_settings_*
  ojson out = { { "window", window_ }, { "wm_class", "osa_prod_" + wm.substr(4) }, { "title", cat["window_titles"][window_][1] },
                { "split", split_ }, { "live_paths", P.live_paths }, { "data_dir", P.data }, { "manager_dir", P.manager },
                { "store", { { "root", P.store }, { "log", P.store + "/changes.jsonl" }, { "backups", P.store + "/backups" } } },
                { "groups", groups_ }, { "targets", records_ }, { "history_targets", history_targets_ },
                { "api_titles", cat["api_titles"] }, { "accounts", cat["accounts"] }, { "kinds", cat["kinds"] },
                { "analyzer_options", targets_.count("manager") ? cat["analyzer_options"] : ojson::object() } };
  // osa_prod: the production core's files only (a dev core's settings are osa_public's)
  out["core"] = { { "name", "main" }, { "production", true }, { "root", P.data }, { "main", P.data },
                  { "note", "the production core: today's settings files (osa_prod)" },
                  { "cores", ojson::array({ { { "name", "main" }, { "label", "main (production)" }, { "production", true }, { "root", P.data } } }) },
                  { "switch_unset", ojson::array() }, { "switch_set", ojson::object() } };
  // the window keeps this description while none of these files changed: the service itself (its catalog) and the
  // account files that decide the tabs
  std::vector<std::string> files;
  char exe[4096];
  ssize_t n = readlink("/proc/self/exe", exe, sizeof exe - 1);
  if(n > 0) files.push_back(std::string(exe, (size_t)n));
  for(const auto &a : cat["apis"]) {
    std::string api = a["name"];
    std::string own = P.data + "/trading" + (api == cat["legacy_api"].get<std::string>() ? "" : "/" + api);
    for(auto it = cat["mode_files"].begin(); it != cat["mode_files"].end(); ++it) files.push_back(own + "/" + it.value().get<std::string>());
    files.push_back(P.data + "/trading/" + api + "/api_settings.json");
  }
  out["fingerprint_files"] = files;
  return out;
}

// ----------------------------------------------------------- //
// impact
// ----------------------------------------------------------- //
static ojson Rows(const ojson &old, const ojson &cur, bool money)
{
  auto fmt = [&](const ojson &v) -> std::string {
    if(money && v.is_number_float()) {
      char b[64];
      snprintf(b, sizeof b, "%.2f", v.get<double>());
      std::string s = b;   // thousands separators
      size_t dot = s.find('.');
      std::string ip = s.substr(0, dot), fp = s.substr(dot);
      bool neg = !ip.empty() && ip[0] == '-';
      if(neg) ip.erase(0, 1);
      std::string o;
      for(size_t i = 0; i < ip.size(); i++) { if(i && (ip.size() - i) % 3 == 0) o += ','; o += ip[i]; }
      return (neg ? "-" : "") + o + fp;
    }
    return v.is_string() ? v.get<std::string>() : osaset::PyStr(v);
  };
  ojson out = ojson::array();
  for(auto it = cur.begin(); it != cur.end(); ++it) {
    bool has_old = !old.is_null();
    ojson o = has_old && old.contains(it.key()) ? old[it.key()] : ojson();
    bool changed = has_old && !osaset::Same(o, it.value());
    bool flag = it.value() == "NO" || it.value() == "MISSED";
    out.push_back({ it.key(), changed ? fmt(o) : std::string(), fmt(it.value()), changed, flag });
  }
  return out;
}
static ojson Compare(const ojson &old, const ojson &cur)
{
  ojson out = ojson::array();
  std::vector<std::string> keys;
  for(auto it = old.begin(); it != old.end(); ++it) keys.push_back(it.key());
  for(auto it = cur.begin(); it != cur.end(); ++it) if(!old.contains(it.key())) keys.push_back(it.key());
  for(const auto &k : keys) {
    ojson o = old.contains(k) ? old[k] : ojson("-"), n = cur.contains(k) ? cur[k] : ojson("-");
    if(!osaset::Same(o, n)) out.push_back({ k, o.is_string() ? o.get<std::string>() : osaset::PyStr(o), n.is_string() ? n.get<std::string>() : osaset::PyStr(n) });
  }
  return out;
}
static double R2(double v) { return std::round(v * 100.0) / 100.0; }

static ojson ExampleTrade(const ojson &s, double price, double stop, double factor, std::optional<double> risk)
{
  double mr = s["max_risk_per_trade"].get<double>();
  double risk_limit = (risk ? std::min(*risk, mr) : mr) * factor, cost_limit = s["max_position_dollars"].get<double>() * factor;
  if(price <= 0 || stop >= price) return { { "shares", 0 }, { "cost", 0.0 }, { "risk", 0.0 }, { "limited_by", "stop must be under the price" } };
  double by_risk = risk_limit / (price - stop), by_cost = cost_limit / price;
  long long shares = std::max(0LL, (long long)std::floor(std::min(by_risk, by_cost)));
  return { { "shares", shares }, { "cost", R2(shares * price) }, { "risk", R2(shares * (price - stop)) },
           { "limited_by", by_cost < by_risk ? "position cost" : "risk per trade" } };
}

ojson Service::TraderImpact(const Target &t, const ojson &req)
{
  std::string mode = t.shared ? req.value("mode", std::string("paper")) : t.mode;
  double price = req.value("price", 5.0), stop = req.value("stop", 4.75);
  std::string api = t.api.empty() ? "webull" : t.api;
  std::string mode_dir = P.data + "/trading/" + api + "/" + mode;
  auto settings_of = [&](const ojson &overrides) {
    ojson s = Effective(t, overrides);
    if(t.kind == "account" && mode == "live") s = otr::settings::live_rules(s);
    else if(t.shared && mode == "live") s = otr::settings::live_settings(s);
    return s;
  };
  auto m_ = [](const ojson &s, const char *k) { return osaset::HhmmMinutes(s.value(k, std::string("00:00"))); };
  auto timeline = [&](const ojson &overrides) -> ojson {
    try {
      ojson s = Effective(t, overrides);
      ojson rows = ojson::array();
      bool ext = s.value("extended_hours", false);
      if(ext) rows.push_back({ "Pre-market entries", m_(s, "pre_entry_start"), m_(s, "pre_entry_end"), "entry" });
      else rows.push_back({ "Trader idle", 4 * 60, m_(s, "regular_start"), "idle" });
      rows.push_back({ "Regular entries", m_(s, "entry_start"), m_(s, "entry_end"), "entry" });
      if(ext) {
        rows.push_back({ "After-hours entries", m_(s, "post_entry_start"), m_(s, "post_entry_end"), "entry" });
        rows.push_back({ "Manage orders", 4 * 60, m_(s, "ext_manage_end"), "manage" });
        rows.push_back({ "Flatten", m_(s, "ext_flatten_at"), m_(s, "ext_flatten_at") + 5, "flatten" });
      }
      else {
        rows.push_back({ "Manage orders", m_(s, "regular_start"), m_(s, "manage_end"), "manage" });
        rows.push_back({ "Flatten", m_(s, "flatten_at"), m_(s, "flatten_at") + 5, "flatten" });
      }
      return rows;
    }
    catch(...) { return nullptr; }
  };
  long long today = otr::agbrf::day_of(Today());
  auto metrics = [&](const ojson &overrides) {
    ojson s = settings_of(overrides);
    ojson m = ojson::object();
    double positions = s.value("dynamic_positions", false) ? s["position_slots_max"].get<double>() : s["max_open_positions"].get<double>();
    double mpd = s["max_position_dollars"].get<double>(), mrt = s["max_risk_per_trade"].get<double>();
    m["Regular: most positions at once"] = (long long)positions;
    m["Regular: position cost up to"] = mpd;
    m["Regular: risk per trade up to"] = mrt;
    m["Regular: worst case if every position stops out"] = R2(positions * mrt);
    m["Regular: exposure cap"] = s["max_total_exposure"];
    bool ext = s.value("extended_hours", false);
    double f = s.value("ext_size_factor", 1.0);
    if(ext) { m["Extended: position cost up to"] = R2(mpd * f); m["Extended: risk per trade up to"] = R2(mrt * f); }
    else m["Extended hours"] = "off";
    std::optional<double> risk_today;
    std::string goal_error;
    ojson gp_rec, proj;
    if(!s.value("goal_enabled", false)) goal_error = "the goal is off: every trade risks max_risk_per_trade";
    else {
      try {
        std::error_code ec;
        otr::agbrf::DayPnls pnls;
        if(fs::is_directory(mode_dir, ec)) pnls = otr::agbrf::ledger_day_pnls(mode_dir, today);
        auto hist = otr::agbrf::fold(pnls, today, s);
        auto gp = otr::agbrf::plan(s, today, hist);
        gp_rec = gp.record();
        if(gp.stop.empty()) risk_today = gp.risk_per_trade;
        proj = otr::agbrf::projection(s, today, hist);
      }
      catch(const std::exception &ex) { goal_error = ex.what(); }
    }
    std::string ex_head = "Example $" + G(price) + " stop $" + G(stop);
    ojson ex1 = ExampleTrade(s, price, stop, 1.0, risk_today);
    m[ex_head + ": shares"] = ex1["shares"];
    m[ex_head + ": cost"] = ex1["cost"];
    m[ex_head + ": risk"] = ex1["risk"];
    m[ex_head + ": limited by"] = ex1["limited_by"];
    if(ext) m["Example $" + G(price) + " extended hours: shares"] = ExampleTrade(s, price, stop, f, risk_today)["shares"];
    if(!goal_error.empty()) m["AGBRF"] = goal_error;
    if(!gp_rec.is_null()) {
      std::string name = otr::agbrf::period_name(gp_rec["period"].get<std::string>());
      m["AGBRF " + name + " goal (after capital)"] = gp_rec["goal"];
      m["AGBRF " + name + " target (after carryover)"] = gp_rec["target"];
      m["AGBRF capital at the open"] = gp_rec["capital"];
      m["AGBRF today's target"] = gp_rec["day_target"];
      if(gp_rec["stop"].get<std::string>().empty()) m["AGBRF risk per trade at the open"] = gp_rec["risk_per_trade"];
      else { m["AGBRF risk per trade at the open"] = "no new trades"; m["AGBRF stop"] = gp_rec["stop"]; }
      if(s.contains("goal_trades_per_day")) m["AGBRF risk sized over (entries a day)"] = s["goal_trades_per_day"];
    }
    if(proj.is_object()) {
      if(proj.contains("edge")) m["AGBRF edge per $ risked"] = proj["edge"];
      if(proj.contains("risk_cap")) m["AGBRF risk cap per trade"] = proj["risk_cap"];
      if(proj.contains("expected_at_cap") && proj.contains("period"))
        m["AGBRF expected per " + otr::agbrf::period_name(proj["period"].get<std::string>()) + " at the cap"] = proj["expected_at_cap"];
      if(proj.contains("reachable")) m["AGBRF goal reachable at the cap"] = proj["reachable"].get<bool>() ? "yes" : "NO";
      if(proj.contains("losing_trades_to_floor")) m["AGBRF losing trades in a row to the capital floor"] = proj["losing_trades_to_floor"];
    }
    if(s.value("goal_enabled", false)) {
      if(s.contains("goal_trades_regular")) {
        m["Entry cap: regular session"] = s["goal_trades_regular"];
        m["Entry cap: pre-market"] = ext ? s["goal_trades_pre"] : ojson("off (no extended hours)");
        m["Entry cap: after hours"] = ext ? s["goal_trades_post"] : ojson("off (no extended hours)");
      }
    }
    else m["Entry caps"] = "none: the goal is off";
    // the last cash line of today's ledger (read-only)
    {
      std::ifstream in(mode_dir + "/" + Today() + ".jsonl");
      std::string line;
      ojson cash;
      while(std::getline(in, line)) {
        if(line.find("\"cash\"") == std::string::npos) continue;
        ojson r = ojson::parse(line, nullptr, false);
        if(r.is_object() && r.value("event", std::string()) == "cash") cash = r;
      }
      if(cash.is_object()) {
        auto money = [](const ojson &v) { return v.is_number() ? ojson(R2(v.get<double>())) : ojson("n/a"); };
        m["Cash now: settled (broker)"] = money(cash.value("settled", ojson()));
        m["Cash now: unsettled (sold today, T+1)"] = money(cash.contains("unsettled") && !cash["unsettled"].is_null() ? cash["unsettled"] : cash.value("sold_today", ojson()));
        m["Cash now: spendable on new buys"] = money(cash.value("spendable", ojson()));
        double spend = cash.value("spendable", ojson(0.0)).is_number() ? cash["spendable"].get<double>() : 0.0;
        if(mpd > 0) m["Cash now: full positions it pays for"] = (long long)std::floor(spend / mpd);
        if(ext && mpd * f > 0) m["Cash now: extended-hours positions it pays for"] = (long long)std::floor(spend / (mpd * f));
        std::string at = cash.value("time", std::string());
        std::replace(at.begin(), at.end(), 'T', ' ');
        m["Cash now: as of"] = at;
      }
    }
    if(s.value("dynamic_positions", false)) {
      double good = s["score_good"].get<double>(), fair = s["score_fair"].get<double>();
      std::vector<std::pair<std::string, otr::Opt>> buckets = { { "good", good }, { "fair", fair }, { "poor", std::max(0.0, fair - 1) }, { "unknown", std::nullopt } };
      for(const char *trend : { "Bullish", "Neutral", "Bearish" })
        for(auto &b : buckets) {
          try {
            auto sl = otr::conditions::position_slots(s, trend, b.second, "", 0, std::nullopt);
            std::string tl = trend;
            for(auto &ch : tl) ch = (char)tolower(ch);
            m["Positions: " + tl + " market, " + b.first + " scores"] = sl.slots;
          }
          catch(...) {}
        }
    }
    std::string entries = s["entry_start"].get<std::string>() + "-" + s["entry_end"].get<std::string>();
    if(ext) entries += ", pre " + s["pre_entry_start"].get<std::string>() + "-" + s["pre_entry_end"].get<std::string>() + ", after hours " +
                       s["post_entry_start"].get<std::string>() + "-" + s["post_entry_end"].get<std::string>();
    m["Entries"] = entries;
    m["Flatten"] = ext ? s["ext_flatten_at"] : s["flatten_at"];
    return m;
  };
  ojson out = { { "kind", "trader" }, { "mode", mode }, { "ledger_dir", mode_dir },
                { "timeline_saved", timeline(req.value("saved", ojson::object())) }, { "timeline_edited", timeline(req.value("edited", ojson::object())) } };
  try {
    ojson old = metrics(req.value("saved", ojson::object())), cur = metrics(req.value("edited", ojson::object()));
    out["rows"] = Rows(old, cur, true);
    out["compare"] = Compare(old, cur);
  }
  catch(const std::exception &ex) { out["error"] = std::string("Impact not available: ") + ex.what(); }
  return out;
}

ojson Service::ManagerImpact(const Target &t, const ojson &req)
{
  std::string hist_file = P.manager + "/history.jsonl";
  auto history = osam::read_history(hist_file);
  std::string text_day = osaset::Trim(req.value("day", std::string()));
  ojson out = { { "kind", "manager" }, { "history_file", hist_file } };
  struct Plan { ojson metrics; std::vector<osam::sip::SimRun> runs; osam::json config; bool ok = false; };
  auto plan = [&](const ojson &overrides) {
    Plan p;
    if(!Checks(t, overrides).errors.empty()) return p;
    p.config = osam::json::parse(Effective(t, overrides).dump());
    std::optional<osam::Date> day;
    if(!text_day.empty()) day = osam::Date::parse(text_day);
    else {
      auto d = osam::Date::parse(Today());
      for(int i = 0; d && i < 14; i++, d = d->add_days(1)) {
        bool on = false;
        for(const auto &x : p.config["days"]) if(x.get<int>() == d->weekday()) on = true;
        for(const auto &h : p.config["holidays"]) if(h.get<std::string>() == d->iso()) on = false;
        if(on) { day = d; break; }
      }
    }
    ojson m = ojson::object();
    p.ok = true;
    if(!day) { m["Plan"] = "no active day in the next two weeks"; p.metrics = m; return p; }
    osam::sip::Estimator est(&p.config, history);
    p.runs = osam::sip::simulate(p.config, *day, [&](double start, const std::string &profile) { return est.seconds(profile, start); }, history);
    m["Plan day"] = day->iso();
    m["Runs in the day"] = (long long)p.runs.size();
    for(const auto &pr : p.config["profile_order"]) {
      long long n = 0;
      for(const auto &r : p.runs) if(r.profile == pr.get<std::string>()) n++;
      m["Runs using " + pr.get<std::string>()] = n;
    }
    for(const auto &pr : p.config["profile_order"])
      m["Expected " + pr.get<std::string>() + " run time (min)"] = std::round(est.seconds(pr.get<std::string>(), osam::at_time(*day, "10:00")) / 60 * 10) / 10;
    long long stopped = 0;
    for(const auto &r : p.runs) if(r.outcome == "stopped") stopped++;
    m["Runs stopped early"] = stopped;
    double late = p.config.value("late_minutes", 0.0);
    for(const auto &a : p.config["anchors"]) {
      double at = osam::at_time(*day, a["at"].get<std::string>());
      const osam::sip::SimRun *hit = nullptr;
      for(const auto &r : p.runs) if(at <= r.start && r.start < at + late * 60 + 1) { hit = &r; break; }
      m["Anchor " + a["name"].get<std::string>() + " (" + a["at"].get<std::string>() + ")"] =
        hit ? "starts " + osam::hms(hit->start) + ", " + hit->profile + ", list ready ~" + osam::hms(hit->end) : std::string("MISSED");
    }
    std::vector<double> ends;
    for(const auto &r : p.runs) if(r.end > 0 && r.outcome == "ok") ends.push_back(r.end);
    std::sort(ends.begin(), ends.end());
    std::vector<double> reg;
    for(double e : ends) if(osam::at_time(*day, "09:30") <= e && e <= osam::at_time(*day, "16:00")) reg.push_back(e);
    if(reg.size() > 1) {
      double mx = 0, sum = 0;
      for(size_t i = 1; i < reg.size(); i++) { mx = std::max(mx, reg[i] - reg[i - 1]); sum += reg[i] - reg[i - 1]; }
      m["Regular session: list updates"] = (long long)reg.size();
      m["Regular session: longest wait between lists (min)"] = std::round(mx / 60 * 10) / 10;
      m["Regular session: average wait between lists (min)"] = std::round(sum / (reg.size() - 1) / 60 * 10) / 10;
    }
    double busy = 0;
    for(const auto &r : p.runs) if(r.end > 0) busy += r.end - r.start;
    m["Hours of SIP runs"] = std::round(busy / 3600 * 10) / 10;
    p.metrics = m;
    return p;
  };
  auto runs_json = [](const std::vector<osam::sip::SimRun> &runs) {
    ojson out = ojson::array();
    for(const auto &r : runs) {
      auto minute = [](double ts) { auto l = osam::local(ts); return l.hour * 60 + l.minute + l.second / 60.0; };
      double end = r.end > 0 ? r.end : r.start + 60;
      out.push_back({ { "start", std::round(minute(r.start) * 1000) / 1000 }, { "end", std::round(minute(end) * 1000) / 1000 },
                      { "profile", r.profile }, { "stopped", r.outcome == "stopped" } });
    }
    return out;
  };
  try {
    Plan old = plan(req.value("saved", ojson::object()));
    Plan cur = plan(req.value("edited", ojson::object()));
    if(!cur.ok) { out["invalid"] = Checks(t, req.value("edited", ojson::object())).errors; return out; }
    out["rows"] = Rows(old.ok ? old.metrics : ojson(), cur.metrics, false);
    out["compare"] = old.ok ? Compare(old.metrics, cur.metrics) : ojson::array();
    out["runs_saved"] = runs_json(old.runs);
    out["runs_edited"] = runs_json(cur.runs);
    out["runs_text"] = osam::sip::format_runs(cur.runs);
    ojson anchors = ojson::array();
    for(const auto &a : cur.config["anchors"]) anchors.push_back({ a["name"].get<std::string>(), a["at"].get<std::string>() });
    out["anchors"] = anchors;
    out["profile_order"] = ojson::parse(cur.config["profile_order"].dump());
  }
  catch(const std::exception &ex) { out["error"] = std::string("Day plan not available: ") + ex.what(); }
  return out;
}

ojson Service::Impact(const ojson &req)
{
  const Target &t = Get(req.at("target"));
  if(t.name == "manager") return ManagerImpact(t, req);
  if(t.kind == "trader" || t.kind == "account") return TraderImpact(t, req);
  return { { "kind", "none" } };
}

// ----------------------------------------------------------- //
// --check-defaults: the catalog against osa_prod's own defaults
// ----------------------------------------------------------- //
static int CheckDefaults()
{
  ojson cat = Catalog();
  int bad = 0;
  auto cmp = [&](const std::string &what, const ojson &mine, const ojson &prod) {
    std::vector<std::string> diffs;
    for(auto it = mine.begin(); it != mine.end(); ++it)
      if(!prod.contains(it.key())) diffs.push_back(it.key() + " (not in osa_prod)");
      else if(!osaset::Same(it.value(), prod[it.key()])) diffs.push_back(it.key() + ": catalog " + osaset::PyDumps(it.value()) + ", osa_prod " + osaset::PyDumps(prod[it.key()]));
    for(auto it = prod.begin(); it != prod.end(); ++it)
      if(it.key()[0] != '_' && !mine.contains(it.key())) diffs.push_back(it.key() + " (only in osa_prod)");
    std::cout << (diffs.empty() ? "PASS  " : "FAIL  ") << what << ": " << (diffs.empty() ? "the same" : std::to_string(diffs.size()) + " difference(s)") << "\n";
    for(const auto &d : diffs) std::cout << "      " << d << "\n";
    if(!diffs.empty()) bad++;
  };
  cmp("trader defaults (settings_defaults.h)", cat["defaults"]["trader"], ojson::parse(otr::settings::DEFAULTS_JSON));
  cmp("SIP manager defaults (sip::default_config)", cat["defaults"]["manager"], ojson::parse(osam::sip::default_config().dump()));
  ojson nq = ojson::parse(osam::news::default_config().dump()), nq2 = ojson::object();
  for(auto it = nq.begin(); it != nq.end(); ++it) if(it.key()[0] != '_') nq2[it.key()] = it.value();
  ojson mine = ojson::object();   // the news page shows the queue keys; the defaults are the manager's whole config
  cmp("news manager defaults (news::default_config)", cat["defaults"]["news-queue"], nq2);
  return bad ? 1 : 0;
}

// ----------------------------------------------------------- //
// main
// ----------------------------------------------------------- //
int main(int argc, char **argv)
{
  Paths p;
  std::string window = "all", core;
  bool serve = false, check_defaults = false;
  for(int i = 1; i < argc; i++) {
    std::string a = argv[i], v;
    auto value = [&]() -> std::string {
      size_t eq = a.find('=');
      if(eq != std::string::npos) return a.substr(eq + 1);
      return i + 1 < argc ? argv[++i] : "";
    };
    std::string key = a.substr(0, a.find('='));
    if(key == "--data-dir") p.data = Expand(value());
    else if(key == "--manager-dir") p.manager = Expand(value());
    else if(key == "--store-dir") p.store = Expand(value());
    else if(key == "--core") core = value();
    else if(key == "--window") window = value();
    else if(a == "serve") serve = true;
    else if(a == "--check-defaults") check_defaults = true;
    else if(a == "--help" || a == "-h") {
      std::cout << "osa_settings_service [--data-dir DIR] [--manager-dir DIR] [--store-dir DIR] serve [--window W]\n"
                   "osa_settings_service --check-defaults\n";
      return 0;
    }
    else { std::cerr << "osa_settings_service: unknown argument " << a << "\n"; return 2; }
  }
  if(check_defaults) return CheckDefaults();
  if(!serve) { std::cerr << "osa_settings_service: nothing to do (serve or --check-defaults)\n"; return 2; }
  if(!core.empty() && core != "main" && core != "public") {
    std::cerr << "osa_settings_service: osa_prod edits the production core's settings only (a dev core's are osa_public's)\n";
    return 2;
  }
  bool given = !p.data.empty() || !p.manager.empty();
  std::string data = Env("OSA_DATA", Env("OSAdata", Home() + "/osa_data"));
  if(p.data.empty()) p.data = data;
  p.var = Env("OSAvar", p.data + "/var");
  if(p.manager.empty()) p.manager = Env("OSA_SIP_MANAGER_DIR", p.var + "/osa_sip_manager");
  if(p.store.empty()) {
    std::string s = Env("OSA_SETTINGS_DIR");
    if(s.empty()) {
      std::string db = Env("OSAdb", fs::path(p.var).parent_path().string() + "/db");
      s = PickPath(db + "/settings", p.var + "/osa_settings");
    }
    p.store = Expand(s);
  }
  p.live_paths = !given && Env("OSA_SETTINGS_TEST").empty();
  std::unique_ptr<Service> service;
  try { service = std::make_unique<Service>(p, window, core); }
  catch(const std::exception &e) { std::cerr << "osa_settings_service: " << e.what() << "\n"; return 2; }
  std::string line;
  while(std::getline(std::cin, line)) {
    line = osaset::Trim(line);
    if(line.empty()) continue;
    ojson req = ojson::parse(line, nullptr, false), ans;
    if(req.is_discarded() || !req.is_object()) ans = { { "id", nullptr }, { "ok", false }, { "error", "not JSON" } };
    else {
      std::string cmd = req.value("cmd", std::string());
      if(cmd == "quit") break;
      try {
        ojson body;
        if(cmd == "describe") body = service->Describe();
        else if(cmd == "status") body = service->Status();
        else if(cmd == "check") body = service->CheckReq(req);
        else if(cmd == "impact") body = service->Impact(req);
        else if(cmd == "save") body = service->Save(req);
        else if(cmd == "restore") body = service->Restore(req);
        else if(cmd == "ping" || cmd == "warm") body = ojson::object();
        else throw std::runtime_error("KeyError: unknown request '" + cmd + "'");
        ans = { { "ok", true } };
        for(auto it = body.begin(); it != body.end(); ++it) ans[it.key()] = it.value();
      }
      catch(const std::exception &e) { ans = { { "ok", false }, { "error", e.what() } }; }
      ans["id"] = req.contains("id") ? req["id"] : ojson();
    }
    std::cout << ans.dump(-1, ' ', false, ojson::error_handler_t::replace) << "\n" << std::flush;
  }
  return 0;
}
