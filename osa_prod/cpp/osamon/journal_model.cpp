// ------------------------------- //
// -------- Start of File -------- //
// ------------------------------- //
// ----------------------------------------------------------- //
// C++ Source Code File
// C++ Compiler Used: GNU
// Produced By: DataReel Software Development Team
// File Creation Date: 11/02/2026
// Date Last Modified: 11/02/2026
// Copyright (c) 2001-2026 DataReel Software Development
// SPDX-License-Identifier: GPL-3.0-or-later
// ----------------------------------------------------------- //
// ------------- Program Description and Details ------------- //
// ----------------------------------------------------------- //
/*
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

OSA monitor: the trading journal behind the cockpit (journal_model.h)
*/
// ----------------------------------------------------------- //
#include "journal_model.h"

#include <math.h>
#include <stdlib.h>
#include <sys/stat.h>

#include <algorithm>
#include <fstream>
#include <sstream>

namespace osamon {

const char *JOURNAL_FIRST_DAY = "2026-10-26";

static json ReadJsonFile(const std::string &path)
{
  std::ifstream in(path);
  if(!in) return json();
  std::stringstream ss;
  ss << in.rdbuf();
  try { return json::parse(ss.str()); } catch(...) { return json(); }
}

static long long MTime(const std::string &path)
{
  struct stat st;
  if(stat(path.c_str(), &st) != 0) return -1;
  return (long long)st.st_mtim.tv_sec * 1000000000LL + st.st_mtim.tv_nsec;
}

std::string DefaultVarRoot(const std::string &main_root)
{
  const char *v = getenv("OSAvar");
  return v && *v ? std::string(v) : main_root + "/var";
}

std::string DefaultDbRoot(const std::string &main_root)
{
  const char *v = getenv("OSAdb");
  return v && *v ? std::string(v) : main_root + "/db";
}

std::string ScorerDir(const std::string &var_root, const std::string &db_root)
{
  std::string db = db_root;
  if(db.empty()) {
    const char *v = getenv("OSAdb");
    db = v && *v ? std::string(v) : std::filesystem::path(var_root).parent_path().string() + "/db";
  }
  std::error_code ec;
  if(std::filesystem::exists(db + "/journal", ec)) return db + "/journal";
  return var_root + "/osa_monitor/journal";
}

// The day an account's P&L starts (its last reset): account.json "created", else the trade settings' goal_start
static std::string AccountStartDay(const Account &a)
{
  std::string d = JStr2(ReadJsonFile(a.root + "/trading/" + a.api + "/" + a.mode + "/account.json"), "created");
  if(d.size() >= 10 && d[4] == '-') return d.substr(0, 10);
  d = JStr2(ReadJsonFile(a.root + "/trading/trade_settings_" + a.mode + ".json"), "goal_start");
  if(d.size() >= 10 && d[4] == '-') return d.substr(0, 10);
  return "";
}

std::vector<Account> FindAccounts(const std::string &main_root)
{
  std::vector<Account> out;
  auto has = [](const Account &a) { return !TraderDays(a.root, a.api, a.mode, a.side).empty(); };
  // Real money first, and always shown (even before its first ledger): production live, then any core trading live
  {
    Account a;
    a.name = "live"; a.root = main_root; a.mode = "live"; a.live = true;
    a.label = "LIVE (public) - REAL MONEY";
    out.push_back(a);
  }
  std::vector<Account> rest;
  {
    Account a;
    a.name = "paper"; a.root = main_root; a.mode = "paper"; a.label = "Paper (public)";
    if(has(a)) rest.push_back(a);
  }
  {
    Account a;
    a.name = "paper-night"; a.label = "Night (paper)"; a.root = main_root; a.mode = "paper"; a.side = "night";
    if(has(a)) rest.push_back(a);
  }
  for(const CoreInfo &c : LoadCores(main_root)) {
    if(c.production) continue;
    Account a;
    a.core = c.name; a.root = c.root; a.mode = c.run_mode; a.live = c.run_mode == "live";
    a.name = "core:" + c.name + (c.run_mode == "virtual" ? "" : ":" + c.run_mode);
    a.label = "Core " + c.name + " (" + c.run_mode + ")" + (a.live ? " - REAL MONEY" : "");
    if(a.live) out.push_back(a);                // a core trading real money: next to production live
    else rest.push_back(a);                     // every dev core (the cockpit shows one core at a time)
  }
  out.insert(out.end(), rest.begin(), rest.end());
  for(Account &a : out) a.start_day = AccountStartDay(a);
  return out;
}

std::string ModelName(const std::string &account, const std::string &book, const std::string &session)
{
  return account + " · " + book + (session.empty() ? "" : " · " + session);
}

// Why a trade won or lost, from how it was entered and how it left
static std::string Cause(const Lane &l, const JournalTrade &t)
{
  std::string exits = t.exits, how;
  bool target = exits.find('T') != std::string::npos, stop = exits.find("stop") != std::string::npos,
       flat = exits.find("flatten") != std::string::npos;
  if(t.result == "Open") {
    how = "open";
    if(t.open_pnl != 0) how += std::string(t.open_pnl > 0 ? ", up " : ", down ") + Fmt2(fabs(t.open_pnl));
  }
  else if(t.result == "Win") {
    if(target) how = "target hit (" + exits + ")";
    else if(flat) how = "sold up at the flatten";
    else if(stop) how = "stop sold above the cost (raised stop)";
    else how = "sold up (" + exits + ")";
  }
  else {
    if(l.broken) how = "entry broke its stop";
    else if(stop) how = "stopped out";
    else if(flat) how = "flattened under the cost";
    else if(target) how = "targets hit but the rest lost more (" + exits + ")";
    else how = "sold down (" + exits + ")";
    if(l.broken && !exits.empty() && exits != "stop") how += " (" + exits + ")";
  }
  std::string entry;
  if(!t.entry_mode.empty()) entry = t.entry_mode + " entry";
  if(!t.entry_state.empty()) entry += (entry.empty() ? "" : " while ") + t.entry_state;
  if(!l.slot.empty()) entry += (entry.empty() ? "" : ", ") + std::string("news slot ") + l.slot;
  return entry.empty() ? how : how + "; " + entry;
}

std::string Fmt2(double v)
{
  char buf[48];
  snprintf(buf, sizeof(buf), "$%.2f", v);
  return buf;
}

std::vector<JournalTrade> JournalTrades(const Account &a, const std::string &day, const TraderDay &d)
{
  std::vector<JournalTrade> out;
  for(const Lane &l : d.lanes) {
    if(l.Bought() <= 0) continue;
    JournalTrade t;
    t.account = a.name; t.day = day; t.ticker = l.ticker; t.session = l.EntrySession();
    t.book = l.model == "runner_hod" ? "Runner HOD" : !l.model.empty() ? l.model : !l.slot.empty() ? (l.slot == "surge" ? "Surge slot" : "News slot")
           : l.book == "news" ? "News book" : a.side == "night" ? "Night list" : "SIP list";
    t.model = ModelName(a.name, t.book, t.session);
    // no entry_levels line (the first ledgers, before 10/29): the plan's limit buy, as the trader's rule counts it
    t.entry_type = l.entry_type.empty() ? "plan_limit" : l.entry_type;
    t.entry_mode = l.entry_mode; t.entry_state = l.entry_state; t.exit_mode = l.exit_mode; t.exits = l.Exits();
    t.net = round(l.Realized() * 100) / 100;
    t.shares = l.Bought(); t.held = l.Held(); t.cost = l.Cost(); t.avg_buy = l.AvgBuy(); t.avg_sell = l.AvgSell();
    t.last = l.last_price;
    t.open_pnl = t.held > 0 && l.last_price > 0 ? l.Unrealized() : 0;
    t.result = t.held > 0 ? "Open" : (t.net > 0 ? "Win" : "Loss");
    if(t.cost > 0) { t.net_pct = t.net / t.cost; t.has_pct = true; }
    t.opened = l.first_fill_secs; t.closed = l.closed_secs; t.broken = l.broken;
    t.cause = Cause(l, t);
    out.push_back(t);
  }
  std::stable_sort(out.begin(), out.end(), [](const JournalTrade &x, const JournalTrade &y) { return x.opened < y.opened; });
  return out;
}

void Stats::Add(const JournalTrade &t, const std::string &today_day)
{
  trades++;
  if(first_day.empty() || t.day < first_day) first_day = t.day;
  if(t.day > last_day) last_day = t.day;
  net += t.net;
  if(t.day == today_day) today += t.net + t.open_pnl;
  if(t.result == "Open") { open++; open_pnl += t.open_pnl; return; }
  closed++;
  if(t.result == "Win") { wins++; sum_win += t.net; } else { losses++; sum_loss += t.net; }
  if(best_ticker.empty() || t.net > best) { best = t.net; best_ticker = t.ticker + " " + t.day.substr(5); }
  if(worst_ticker.empty() || t.net < worst) { worst = t.net; worst_ticker = t.ticker + " " + t.day.substr(5); }
}

void AccountJournal::Open(const std::string &d)
{
  src.Open(account.root, account.api, account.mode, d, account.side, account.core.empty() ? "" : account.root.substr(0, account.root.find("/cores/")));
  history.clear();
  past.clear();
  for(const std::string &h : TraderDays(account.root, account.api, account.mode, account.side)) {
    if(h >= d || h < JOURNAL_FIRST_DAY || (from_start && !account.start_day.empty() && h < account.start_day)) continue;
    TraderDay td;
    if(LoadTraderDay(account.root, account.api, account.mode, h, td, account.side)) {
      history[h] = JournalTrades(account, h, td);
      past[h] = std::move(td);
    }
  }
  Rebuild();
}

bool AccountJournal::Poll()
{
  if(!src.Poll()) return false;
  Rebuild();
  return true;
}

void AccountJournal::Rebuild()
{
  day.Build(src.events, -1, &src.quotes.series);
  today = JournalTrades(account, src.day, day);
}

std::vector<JournalTrade> AccountJournal::All() const
{
  std::vector<JournalTrade> out;
  for(const auto &h : history) out.insert(out.end(), h.second.begin(), h.second.end());
  out.insert(out.end(), today.begin(), today.end());
  return out;
}

int AccountJournal::LastCycleAge() const
{
  if(day.last_cycle_secs < 0) return -1;
  int now = NowSeconds();
  if(src.day != Today()) {
    // the night ledger is named by its evening: after midnight its clock runs on from 24:00
    if(account.side != "night") return -1;
    now += 86400;
  }
  return now - day.last_cycle_secs;
}

bool ScorerFiles::Load(const std::string &var_root, const std::string &d, const std::string &db_root)
{
  std::string was = dir;
  dir = ScorerDir(var_root, db_root);
  bool changed = d != day || dir != was;
  day = d;
  auto load = [&](const std::string &path, json &into) {
    long long m = MTime(path);
    auto it = mtimes.find(path);
    if(!changed && it != mtimes.end() && it->second == m) return;
    mtimes[path] = m;
    into = m < 0 ? json() : ReadJsonFile(path);
    changed = true;
  };
  load(dir + "/scorecard.json", scorecard);
  load(dir + "/refusals/" + d + ".json", refusals_today);
  load(dir + "/missed/" + d + ".json", missed_today);
  if(changed) {               // every day's missed picks, newest first (a few small files)
    missed_all = json::array();
    std::vector<std::string> files;
    std::error_code ec;
    for(auto it = std::filesystem::directory_iterator(dir + "/missed", ec); !ec && it != std::filesystem::directory_iterator();
        it.increment(ec)) files.push_back(it->path().string());
    std::sort(files.rbegin(), files.rend());
    for(const std::string &f : files) {
      json j = ReadJsonFile(f);
      if(j.is_object() && j.contains("picks") && j["picks"].is_array())
        for(auto &p : j["picks"]) missed_all.push_back(p);
    }
  }
  return changed;
}

void MergeRunners(const json &snap, std::map<std::string, Runner> &runners, bool latest)
{
  if(!snap.is_object() || !snap.contains("runners") || !snap["runners"].is_array()) return;
  std::string at = JStr2(snap, "at");
  if(latest) for(auto &r : runners) r.second.current = false;
  for(const json &j : snap["runners"]) {
    if(!j.is_object()) continue;
    std::string t = JStr2(j, "Ticker");
    if(t.empty()) continue;
    Runner &r = runners[t];
    if(r.ticker.empty()) { r.ticker = t; r.first_seen = at; }
    r.last_seen = at;
    r.reasons = JStr2(j, "Runner_Reasons");
    r.news_title = JStr2(j, "News_Hot_Title");
    r.news_rating = JStr2(j, "News_Hot_Rating");
    r.phase = JStr2(j, "Phase");
    auto num = [&j](const char *k) { return j.contains(k) && j[k].is_number() ? j[k].get<double>() : 0.0; };
    r.gain_pct = num("Gain_Pct"); r.last = num("Last"); r.upside_pct = num("Upside_Pct");
    r.score = (int)num("Runner_Score");
    if(latest) r.current = true;
  }
}

std::string JStr2(const json &j, const char *key)
{
  if(!j.is_object()) return std::string();
  auto it = j.find(key);
  if(it == j.end() || it->is_null()) return std::string();
  if(it->is_string()) return it->get<std::string>();
  return it->dump();
}

} // namespace osamon
// ----------------------------------------------------------- //
// ------------------------------- //
// --------- End of File --------- //
// ------------------------------- //
