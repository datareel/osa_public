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

OSA cockpit: where every account stands and what every trader is
doing to make money, in one window, in real time (read only).

  - a card per account (production paper / live, the night trader,
    each dev core): today's P&L (closed + open), to date since
    10/26, wins and losses, the day target, and the trader's pulse
    (last cycle, kill switch)
  - Positions now: every account's open positions with live P&L,
    stop and targets
  - Doing now: each trader's tickers this moment - holding, a buy
    working, watching for its entry, refused and why
  - tabs: today's runners (and whether we are in them), recent
    trades with their cause, the models (account + book + session:
    win rate and earnings to date), winners and losers, missed
    picks, the rule scorecard (how refused stocks did afterwards),
    today's refusals, working orders, days

Sources: the trader ledgers (trading/<api>/<mode>/<day>.jsonl, the
night ledger, the dev cores'), the SIP quote file, the realtime
object database's runner snapshots ($OSAvar/osa_monitor/realtime,
a closed day from $OSA_DATA/db/realtime; osa_ingest) and the journal
scorer's files ($OSA_DATA/db/journal, else $OSAvar/osa_monitor/journal;
python osa_sip_journal.py). Internal only.

  osa_cockpit [--data=DIR] [--var=DIR] [--day=YYYY-MM-DD]
              [--dump] [--snapshot=FILE.png]
*/
// ----------------------------------------------------------- //
#include <wx/wx.h>
#include <wx/dcbuffer.h>
#include <wx/dcgraph.h>
#include <wx/listctrl.h>
#include <wx/notebook.h>
#include <wx/splitter.h>

#include <math.h>
#include <stdio.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#include <algorithm>
#include <fstream>
#include <iostream>
#include <map>
#include <memory>
#include <set>
#include <sstream>
#include <string>
#include <vector>

#include "command_runner.h"
#include "journal_model.h"
#include "osa_db_reader.h"
#include "osa_hot_delta.h"
#include "trader_control.h"
#include "trader_model.h"
#include "view_common.h"
#include "legal_notices.h"

using namespace osamon;

const char *VersionString = "1.00";
const char *ProgramDescription = "OSA cockpit: every account and trader in real time";

struct Options {
  std::string main_root = DefaultDataRoot();
  std::string var_root;     // $OSAvar, else <data>/var
  std::string day;          // empty: today, following the date
  std::string snapshot;
  bool dump = false;
  int tab = 0;              // the tab shown first (0 = Runners)
  bool export_now = false;  // --export: press Export journal once the window is up
  std::string core;         // the SIP model core to monitor ("" = production: live, paper and the night trader)
  bool core_given = false;  // --core on the command line: no core question at the start
};

// ----------------------------------------------------------- //
// The cockpit's data
// ----------------------------------------------------------- //

static std::string Pct(double v) { return Fmt("%+.2f%%", v * 100); }
static std::string PctPoints(const json &v) { return v.is_number() ? Fmt("%+.1f%%", v.get<double>()) : "-"; }
static std::string Price(double v) { return v > 0 ? Fmt(v < 1 ? "%.4f" : "%.2f", v) : std::string("-"); }   // sub-$1: 4 decimals
static double Num(const json &j, const char *k) { return j.is_object() && j.contains(k) && j[k].is_number() ? j[k].get<double>() : 0; }
static std::string Age(int secs)
{
  if(secs < 0) return "-";
  if(secs < 120) return std::to_string(secs) + " s";
  if(secs < 7200) return std::to_string(secs / 60) + " min";
  return std::to_string(secs / 3600) + " h";
}
// A clock time; the night ledger's times after midnight (24:00 on) as the clock
static std::string Clock(int secs) { return secs < 0 ? std::string("-") : ClockText(secs % 86400, false); }
static std::string HeldFor(int from, int to)
{
  if(from < 0 || to < from) return "-";
  int m = (to - from) / 60;
  return m >= 60 ? std::to_string(m / 60) + "h " + std::to_string(m % 60) + "m" : std::to_string(m) + "m";
}

// The Monday of a YYYY-MM-DD day
static std::string WeekStart(const std::string &day)
{
  struct tm t = {};
  if(sscanf(day.c_str(), "%d-%d-%d", &t.tm_year, &t.tm_mon, &t.tm_mday) != 3) return day;
  t.tm_year -= 1900; t.tm_mon -= 1; t.tm_hour = 12;
  time_t tt = mktime(&t);
  struct tm lt;
  localtime_r(&tt, &lt);
  tt -= ((lt.tm_wday + 6) % 7) * 86400;
  localtime_r(&tt, &lt);
  char buf[16];
  strftime(buf, sizeof(buf), "%Y-%m-%d", &lt);
  return buf;
}

// An account's runner HOD time stop (trade settings runner_time_stop_min, default 60; 0 = none), in minutes
static double RunnerTimeStopMin(const Account &a)
{
  std::string dir = BrokerOwnDir(a.root, a.api);
  for(const std::string &f : { dir + "/trade_settings_" + a.mode + ".json", dir + "/trade_settings.json" }) {
    std::ifstream in(f);
    if(!in) continue;
    try {
      json j = json::parse(in);
      if(j.contains("runner_time_stop_min") && j["runner_time_stop_min"].is_number()) return j["runner_time_stop_min"].get<double>();
    } catch(...) { }
  }
  return 60;
}

static long long FileAge(const std::string &path)    // seconds since the file changed, -1 when missing
{
  struct stat st;
  return stat(path.c_str(), &st) == 0 ? (long long)(time(nullptr) - st.st_mtime) : -1;
}

struct Cockpit {
  Options opt;
  std::string day;          // the shown day
  std::vector<std::unique_ptr<AccountJournal>> accounts;
  ScorerFiles scorer;
  std::map<std::string, Runner> runners;
  osadb::DayReader runner_db;
  std::string runner_day, runner_source = "none";
  json gainers, hot;        // the latest Alpaca gainers scan (KIND_SCAN_GAINERS) and hot list (KIND_HOT_STATE)
  bool gainers_db = false, hot_db = false;      // from the object database (else read from their files)
  std::map<std::string, long long> snap_mtimes;
  long long runners_file_mtime = -1;

  std::string only;         // the account a view shows ("" = every account); set while a view fills its tables

  // One of the monitored core's accounts (and the shown one, when a view is filtered)
  bool Mine(const std::string &account) const {
    if(!only.empty()) return account == only;
    for(auto &a : accounts) if(a->account.name == account) return true;
    return false;
  }

  std::vector<const AccountJournal *> Shown() const {
    std::vector<const AccountJournal *> out;
    for(auto &a : accounts) if(only.empty() || a->account.name == only) out.push_back(a.get());
    return out;
  }

  // The first day "to date" counts from: the shown accounts' earliest start (their last P&L reset)
  std::string SinceDay() const {
    std::string s;
    for(const AccountJournal *a : Shown()) {
      std::string d = a->account.start_day.empty() ? std::string(JOURNAL_FIRST_DAY) : a->account.start_day;
      if(s.empty() || d < s) s = d;
    }
    return s.empty() ? std::string(JOURNAL_FIRST_DAY) : s;
  }

  std::string VarRoot() const { return opt.var_root.empty() ? DefaultVarRoot(opt.main_root) : opt.var_root; }

  // The day an account shows: the night trader's ledger is named by its evening, so before its evening starts
  // the cockpit keeps the last night's (its trades and how it ended)
  std::string DayFor(const Account &a) const {
    if(a.side != "night") return day;
    std::vector<std::string> days = TraderDays(a.root, a.api, a.mode, a.side);
    for(const std::string &d : days) if(d <= day) return d;
    return day;
  }

  CoreInfo core;            // the core monitored

  // The core's accounts: production = live, paper and the night trader; a dev core = its own account
  void SetCore(const std::string &name) {
    core = FindCore(opt.main_root, name);
    accounts.clear();
    for(const Account &a : FindAccounts(opt.main_root))
      if(core.production ? a.core.empty() : a.core == core.name) {
        accounts.emplace_back(new AccountJournal(a));
        accounts.back()->from_start = true;     // to date = since the account's last reset (personal 12/08)
      }
  }

  void Open(const std::string &d) {
    if(core.name.empty()) SetCore(opt.core);
    day = d;
    for(auto &a : accounts) a->Open(DayFor(a->account));
    runners.clear();
    gainers = hot = json();
    gainers_db = hot_db = false;
    snap_mtimes.clear();
    runner_db.Close();
    runner_day.clear();
    runners_file_mtime = -1;
    PollRunners();
    scorer.Load(VarRoot(), day, DefaultDbRoot(opt.main_root));
  }

  // true when anything changed
  bool Poll() {
    bool changed = false;
    for(auto &a : accounts) {
      std::string want = DayFor(a->account);
      if(want != a->src.day) { a->Open(want); changed = true; }
      else if(a->Poll()) changed = true;
    }
    if(PollRunners()) changed = true;
    if(scorer.Load(VarRoot(), day, DefaultDbRoot(opt.main_root))) changed = true;
    return changed;
  }

  // The day's runner snapshots from the object database (osa_ingest KIND_RUNNERS), news/hot/runners.json when
  // the database has no day yet
  bool PollRunners() {
    bool changed = false;
    if(runner_day != day) {
      runner_day = day;
      // personal 12/08: a 13 GB day (hot list snapshots) took minutes to read at the start; over 1 GB the files instead
      long long bytes = 0;
      for(const std::string &dir : {VarRoot() + "/osa_monitor/realtime", DefaultDbRoot(opt.main_root) + "/realtime"}) {
        struct stat st;
        if(stat((dir + "/" + day + "/events.gxd").c_str(), &st) == 0) bytes = std::max(bytes, (long long)st.st_size);
      }
      if(bytes > (1LL << 30) && day == Today()) runner_source = "files (the day's database is over 1 GB)";
      else if(runner_db.Open(VarRoot() + "/osa_monitor/realtime", day, DefaultDbRoot(opt.main_root) + "/realtime")) { runner_db.WaitIdle(); runner_source = "object database"; }
    }
    if(runner_db.IsOpen()) {
      runner_db.Poll([&](const osadb::RecordHeader &h, const std::string &line) {
        try {
          if(h.kind == osadb::KIND_RUNNERS) { MergeRunners(json::parse(line), runners, true); changed = true; }
          else if(h.kind == osadb::KIND_SCAN_GAINERS) { gainers = json::parse(line); gainers_db = changed = true; }
          else if(h.kind == osadb::KIND_HOT_STATE) { hot = json::parse(line); hot_db = changed = true; }
          else if(h.kind == osadb::KIND_HOT_DELTA) {        // 12/09: only what changed, on the last whole copy
            if(hot_db && osahot::hot_apply(hot, json::parse(line))) changed = true;
          }
        } catch(...) { }
      });
      if(day == Today()) {                    // a writer that doesn't keep a kind yet: its file
        if(!gainers_db && ReadSnap(opt.main_root + "/screeners/sip/gainers/alpaca_gainers.json", gainers)) changed = true;
        if(!hot_db && ReadSnap(opt.main_root + "/news/hot/hot_list.json", hot)) changed = true;
      }
      return changed;
    }
    if(day == Today()) {
      if(ReadSnap(opt.main_root + "/screeners/sip/gainers/alpaca_gainers.json", gainers)) changed = true;
      if(ReadSnap(opt.main_root + "/news/hot/hot_list.json", hot)) changed = true;
    }
    if(day != Today()) return false;
    std::string path = opt.main_root + "/news/hot/runners.json";
    struct stat st;
    long long m = stat(path.c_str(), &st) == 0 ? (long long)st.st_mtime : -1;
    if(m == runners_file_mtime) return changed;
    runners_file_mtime = m;
    std::ifstream in(path);
    std::stringstream ss;
    ss << in.rdbuf();
    try { MergeRunners(json::parse(ss.str()), runners, true); runner_source = "runners.json"; return true; } catch(...) { }
    return changed;
  }

  // A whole JSON state file read again when it changed; true when it did
  bool ReadSnap(const std::string &path, json &into) {
    struct stat st;
    long long m = stat(path.c_str(), &st) == 0 ? (long long)st.st_mtime : -1;
    auto it = snap_mtimes.find(path);
    if(it != snap_mtimes.end() && it->second == m) return false;
    snap_mtimes[path] = m;
    std::ifstream in(path);
    std::stringstream ss;
    ss << in.rdbuf();
    try { into = json::parse(ss.str()); } catch(...) { into = json(); }
    return true;
  }

  std::vector<JournalTrade> AllTrades() const {      // newest first
    std::vector<JournalTrade> out;
    for(const AccountJournal *a : Shown()) { auto t = a->All(); out.insert(out.end(), t.begin(), t.end()); }
    std::stable_sort(out.begin(), out.end(), [](const JournalTrade &x, const JournalTrade &y) {
      return x.day != y.day ? x.day > y.day : x.opened > y.opened;
    });
    return out;
  }

  int Now() const { return day == Today() ? NowSeconds() : DAY_END; }
};

// ----------------------------------------------------------- //
// Rows (shared by the window and --dump)
// ----------------------------------------------------------- //

typedef std::vector<std::string> Row;
struct Rows { std::vector<Row> rows; std::vector<wxColour> colours; };

static double LevelOf(const Lane &l, const char *k)
{
  auto it = l.levels.find(k);
  return it == l.levels.end() ? 0.0 : it->second;
}

static Rows PositionRows(const Cockpit &c)
{
  Rows r;
  for(const AccountJournal *a : c.Shown()) {
    int now = a->account.side == "night" && a->src.day != Today() ? NowSeconds() + 86400 : c.Now();
    for(const JournalTrade &t : a->today) {
      if(t.held <= 0) continue;
      const Lane *lane = nullptr;
      for(const Lane &l : a->day.lanes) if(l.ticker == t.ticker) lane = &l;
      double cost = t.held * t.avg_buy;
      std::string exits;
      if(lane)
        for(const Order &o : lane->orders) {
          if(o.side != "SELL" || !o.Working()) continue;
          exits += (exits.empty() ? "" : ", ") + o.leg + " " + Fmt("%.0f", o.quantity) + " @ " +
                   Price(o.limit_price > 0 ? o.limit_price : o.stop_price);
        }
      if(lane && lane->model == "runner_hod" && t.opened >= 0) {     // its time stop counts down from the fill
        double limit = RunnerTimeStopMin(a->account);
        if(limit > 0) {
          int left = t.opened + (int)(limit * 60) - now;
          exits = (left > 0 ? "time stop in " + std::to_string(left / 60) + "m" : std::string("time stop due")) +
                  (exits.empty() ? "" : "; " + exits);
        }
      }
      r.rows.push_back({ a->account.name, t.ticker, t.book + (t.session.empty() ? "" : " · " + t.session),
                         Fmt("%.0f", t.held), Price(t.avg_buy), Price(t.last), t.last > 0 ? Money(t.open_pnl, true) : "-",
                         t.last > 0 && cost > 0 ? Pct(t.open_pnl / cost) : "-",
                         lane ? Price(LevelOf(*lane, "Stop_Exit")) : "-", lane ? Price(LevelOf(*lane, "Sell_Target_1")) : "-",
                         exits.empty() ? "none working" : exits, HeldFor(t.opened, now) });
      r.colours.push_back(t.open_pnl >= 0 ? pal.up : pal.down);
    }
  }
  return r;
}

// What a trader is doing with a ticker right now
static std::string Doing(const Lane &l, std::string &state)
{
  state = l.State();
  char buf[256];
  if(state == "Working") {
    for(const Order &o : l.orders)
      if(o.side == "BUY" && o.Working()) {
        snprintf(buf, sizeof(buf), "buy working: %s %.0f @ %s", o.leg.c_str(), o.quantity, Price(o.limit_price).c_str());
        std::string s = buf;
        if(LevelOf(l, "Stop_Exit") > 0) s += ", stop " + Price(LevelOf(l, "Stop_Exit"));
        if(LevelOf(l, "Sell_Target_1") > 0) s += ", T1 " + Price(LevelOf(l, "Sell_Target_1"));
        return s;
      }
  }
  if(state == "Held" || state == "Exiting") {
    snprintf(buf, sizeof(buf), "holding %.0f @ %s", l.Held(), Price(l.AvgBuy()).c_str());
    std::string s = buf;
    if(l.last_price > 0) s += ", last " + Price(l.last_price) + " (" + Money(l.Unrealized(), true) + ")";
    s += state == "Exiting" ? ", exits working" : ", no exit working";
    return s;
  }
  if(state == "Candidate") {
    std::string s = "watching";
    if(LevelOf(l, "Buy_Start") > 0) s += ": buy at " + Price(LevelOf(l, "Buy_Start"));
    if(LevelOf(l, "Stop_Exit") > 0) s += ", stop " + Price(LevelOf(l, "Stop_Exit"));
    if(LevelOf(l, "Sell_Target_1") > 0) s += ", T1 " + Price(LevelOf(l, "Sell_Target_1"));
    if(!l.entry_state.empty()) s += " (" + l.entry_state + ")";
    return s;
  }
  if(state == "Refused" && l.last_refusal.empty() && !l.marks.empty()) return l.marks.back().text;
  if(state == "Refused") return "refused: " + l.last_refusal + (l.refusals > 1 ? " (" + std::to_string(l.refusals) + "x)" : "");
  if(state == "Cancelled") {
    for(auto it = l.orders.rbegin(); it != l.orders.rend(); ++it)
      if(it->side == "BUY") return "buy " + it->status + (it->cancel_reason.empty() ? "" : ": " + it->cancel_reason);
  }
  if(state == "Closed") return "closed: " + Money(l.Realized(), true) + " (" + l.Exits() + ")";
  return state;
}

static Rows DoingRows(const Cockpit &c)
{
  struct Item { int secs; Row row; wxColour colour; };
  std::vector<Item> items;
  for(const AccountJournal *a : c.Shown()) {
    for(const Lane &l : a->day.lanes) {
      std::string state, what = Doing(l, state);
      int when = a->src.day < c.day ? l.last_secs - 86400 : l.last_secs;   // last night's lanes are older than today's
      items.push_back({ when, { a->account.name, l.ticker, state, Clock(l.last_secs), what },
                        StateColour(state) });
    }
  }
  // Holding and working first, then watching, then the rest, newest first in each
  auto rank = [](const std::string &s) {
    return s == "Held" || s == "Exiting" ? 0 : s == "Working" ? 1 : s == "Candidate" ? 2 : s == "Refused" ? 3 : 4;
  };
  std::stable_sort(items.begin(), items.end(), [&](const Item &x, const Item &y) {
    int rx = rank(x.row[2]), ry = rank(y.row[2]);
    return rx != ry ? rx < ry : x.secs > y.secs;
  });
  Rows r;
  for(const Item &i : items) { r.rows.push_back(i.row); r.colours.push_back(i.colour); }
  return r;
}

static Rows RunnerRows(const Cockpit &c)
{
  std::vector<const Runner *> list;
  for(const auto &r : c.runners) list.push_back(&r.second);
  std::sort(list.begin(), list.end(), [](const Runner *x, const Runner *y) {
    return x->current != y->current ? x->current : x->gain_pct > y->gain_pct;
  });
  Rows r;
  for(const Runner *x : list) {
    std::string in, why_not;
    for(const AccountJournal *a : c.Shown())
      for(const Lane &l : a->day.lanes) {
        if(l.ticker != x->ticker) continue;
        std::string state, what = Doing(l, state);
        if(l.Bought() > 0) in += (in.empty() ? "" : ", ") + a->account.name + (l.Held() > 0 ? " (holding)" : " (closed)");
        else why_not += (why_not.empty() ? "" : "; ") + a->account.name + ": " + what;
      }
    r.rows.push_back({ x->ticker, x->current ? "listed now" : "earlier", std::to_string(x->score), Fmt("%+.1f%%", x->gain_pct),
                       Price(x->last), Fmt("%.1f%%", x->upside_pct), in.empty() ? "NO" : "yes: " + in,
                       in.empty() ? (why_not.empty() ? "no trader looked at it" : why_not) : "", x->reasons,
                       x->news_rating + (x->news_title.empty() ? "" : ": " + x->news_title),
                       x->first_seen.size() > 16 ? x->first_seen.substr(11, 5) + "Z" : x->first_seen });
    r.colours.push_back(in.empty() ? pal.down : pal.up);
  }
  return r;
}

// What the monitored core's traders did with a ticker today ("" when none of them looked at it)
static std::string TraderSaw(const Cockpit &c, const std::string &ticker)
{
  std::string out;
  for(const AccountJournal *a : c.Shown())
    for(const Lane &l : a->day.lanes) {
      if(l.ticker != ticker) continue;
      std::string state, what = Doing(l, state);
      out += (out.empty() ? "" : "; ") + a->account.name + ": " + what;
    }
  return out;
}

// The Alpaca SIP gainers scan's latest top movers: is each on our list, what the trader did
static Rows GainerRows(const Cockpit &c)
{
  Rows r;
  if(!c.gainers.is_object() || !c.gainers.contains("rows") || !c.gainers["rows"].is_array()) return r;
  std::vector<json> rows(c.gainers["rows"].begin(), c.gainers["rows"].end());
  std::stable_sort(rows.begin(), rows.end(), [](const json &x, const json &y) {   // tradable ($ volume) first
    return x.value("Passed", false) && !y.value("Passed", false);
  });
  for(const json &g : rows) {
    std::string t = JStr(g, "Ticker"), saw = TraderSaw(c, t);
    bool passed = g.value("Passed", false);
    r.rows.push_back({ t, Fmt("%+.1f%%", Num(g, "Change") * 100), Price(Num(g, "Price")), Money(Num(g, "Dollar_Volume")),
                       g.contains("Spread_Pct") && g["Spread_Pct"].is_number() ? Fmt("%.2f%%", g["Spread_Pct"].get<double>()) : "-",
                       JStr(g, "Exchange"), passed ? "yes" : "under $ volume", saw.empty() ? "not on our list" : saw,
                       JStr(g, "Company") });
    r.colours.push_back(!passed ? pal.muted : saw.empty() ? pal.warn : saw.find("holding") != std::string::npos ? pal.up : pal.text);
  }
  return r;
}

// The news hot list now: each item's rating, check and what the trader did
static Rows HotRows(const Cockpit &c)
{
  Rows r;
  if(!c.hot.is_object() || !c.hot.contains("items") || !c.hot["items"].is_array()) return r;
  std::vector<json> items(c.hot["items"].begin(), c.hot["items"].end());
  std::stable_sort(items.begin(), items.end(), [](const json &x, const json &y) { return JStr(x, "published") > JStr(y, "published"); });
  for(const json &h : items) {
    std::string t = JStr(h, "symbol"), saw = TraderSaw(c, t), verdict;
    if(h.contains("check") && h["check"].is_object()) verdict = JStr(h["check"], "verdict") + " " + JStr(h["check"], "rating_after");
    std::string pub = JStr(h, "published");
    r.rows.push_back({ pub.size() >= 16 ? pub.substr(11, 5) + "Z" : pub, t, JStr(h, "rating"), JStr2(h, "score"), JStr(h, "rule"),
                       verdict, Price(Num(h, "price")), saw.empty() ? "-" : saw, JStr(h, "title") });
    std::string rating = JStr(h, "rating");
    r.colours.push_back(rating == "explode" || rating == "up_lot" ? pal.up : rating == "dumped" || rating == "down_lot" ? pal.down : pal.text2);
  }
  return r;
}

static std::string TypeOf(const JournalTrade &t) { return t.entry_type.empty() ? "unknown" : t.entry_type; }

static Row TradeRow(const JournalTrade &t)
{
  return { t.day, t.account, t.ticker, TypeOf(t), t.book + (t.session.empty() ? "" : " · " + t.session), t.result,
           Money(t.net + t.open_pnl, true), t.has_pct ? Pct((t.net + t.open_pnl) / t.cost) : "-", Fmt("%.0f", t.shares),
           Price(t.avg_buy), Price(t.avg_sell), t.exits, t.cause, Clock(t.opened), Clock(t.closed) };
}

static wxColour TradeColour(const JournalTrade &t)
{
  if(t.result == "Open") return pal.accent;
  return t.net >= 0 ? pal.up : pal.down;
}

static Rows TradeRows(const std::vector<JournalTrade> &all)
{
  Rows r;
  for(const JournalTrade &t : all) { r.rows.push_back(TradeRow(t)); r.colours.push_back(TradeColour(t)); }
  return r;
}

static Rows ModelRows(const Cockpit &c, const std::vector<JournalTrade> &all)
{
  std::map<std::string, Stats> models, accounts;
  std::map<std::string, std::string> model_account;
  for(const JournalTrade &t : all) {
    models[t.model].Add(t, c.day);
    model_account[t.model] = t.account;
    accounts[t.account].Add(t, c.day);
  }
  Rows r;
  auto add = [&](const std::string &name, const std::string &acct, const Stats &s, bool total) {
    r.rows.push_back({ name, acct, std::to_string(s.trades), std::to_string(s.wins), std::to_string(s.losses),
                       std::to_string(s.open), s.closed ? Fmt("%.0f%%", 100 * s.WinRate()) : "-", Money(s.net, true),
                       Money(s.today, true), s.wins ? Money(s.AvgWin(), true) : "-", s.losses ? Money(s.AvgLoss(), true) : "-",
                       s.best_ticker.empty() ? "-" : s.best_ticker + " " + Money(s.best, true),
                       s.worst_ticker.empty() ? "-" : s.worst_ticker + " " + Money(s.worst, true),
                       s.first_day.empty() ? "-" : s.first_day.substr(5) + " .. " + s.last_day.substr(5) });
    r.colours.push_back(total ? pal.text : s.net >= 0 ? pal.up : pal.down);
  };
  for(const auto &a : accounts) {
    add(a.first + " · ALL", a.first, a.second, true);
    for(const auto &m : models) if(model_account[m.first] == a.first) add("    " + m.first.substr(a.first.size() + 3), a.first, m.second, false);
  }
  return r;
}

// Each model's days (the go-live question: is any model making money?): days traded, green and red days, net to
// date, today, and its last days' nets, oldest first; the models making money first
static Rows ModelDayRows(const Cockpit &c, const std::vector<JournalTrade> &all)
{
  std::map<std::string, std::map<std::string, double>> by;     // model -> day -> net (closed + open today)
  for(const JournalTrade &t : all) by[t.model][t.day] += t.net + (t.day == c.day ? t.open_pnl : 0);
  struct Item { std::string model; double net; Row row; };
  std::vector<Item> items;
  for(const auto &m : by) {
    int green = 0, red = 0;
    double net = 0, best = 0;
    std::string last;
    for(const auto &d : m.second) {
      net += d.second;
      if(d.second > 0) green++; else if(d.second < 0) red++;
      best = std::max(best, net);
    }
    int shown = 0;
    for(auto it = m.second.rbegin(); it != m.second.rend() && shown < 6; ++it, shown++)
      last = it->first.substr(5) + " " + Money(it->second, true) + (last.empty() ? "" : ",  " + last);
    auto today = m.second.find(c.day);
    items.push_back({ m.first, net, { m.first, std::to_string(m.second.size()), std::to_string(green), std::to_string(red),
                                      Money(net, true), today == m.second.end() ? "-" : Money(today->second, true),
                                      net > 0 ? "net positive" : "net negative", last } });
  }
  std::stable_sort(items.begin(), items.end(), [](const Item &x, const Item &y) { return x.net > y.net; });
  Rows r;
  for(const Item &i : items) { r.rows.push_back(i.row); r.colours.push_back(i.net > 0 ? pal.up : pal.down); }
  return r;
}

// Each entry type of each account, the daily comparison: trades, wins, win rate, P&L today and to date, the average
// trade and the last days' nets (closed + open today); best net first within each account
static Rows EntryTypeRows(const Cockpit &c, const std::vector<JournalTrade> &all)
{
  struct G { Stats s; std::map<std::string, double> days; };
  std::map<std::string, std::map<std::string, G>> by;          // account -> entry type
  for(const JournalTrade &t : all) {
    G &g = by[t.account][TypeOf(t)];
    g.s.Add(t, c.day);
    g.days[t.day] += t.net + (t.day == c.day ? t.open_pnl : 0);
  }
  Rows r;
  for(const auto &a : by) {
    std::vector<std::pair<std::string, const G *>> list;
    for(const auto &e : a.second) list.push_back({ e.first, &e.second });
    std::stable_sort(list.begin(), list.end(), [](const std::pair<std::string, const G *> &x,
                                                  const std::pair<std::string, const G *> &y) {
      return x.second->s.net > y.second->s.net;
    });
    for(const auto &e : list) {
      const Stats &s = e.second->s;
      std::string last;
      int shown = 0;
      for(auto it = e.second->days.rbegin(); it != e.second->days.rend() && shown < 6; ++it, shown++)
        last = it->first.substr(5) + " " + Money(it->second, true) + (last.empty() ? "" : ",  " + last);
      int green = 0;
      for(const auto &d : e.second->days) if(d.second > 0) green++;
      r.rows.push_back({ a.first, e.first, std::to_string(s.trades), std::to_string(s.wins), std::to_string(s.losses),
                         std::to_string(s.open), s.closed ? Fmt("%.0f%%", 100 * s.WinRate()) : "-", Money(s.today, true),
                         Money(s.net, true), s.closed ? Money(s.net / s.closed, true) : "-",
                         std::to_string(green) + " of " + std::to_string(e.second->days.size()), last });
      r.colours.push_back(s.net > 0 ? pal.up : s.net < 0 ? pal.down : pal.text2);
    }
  }
  return r;
}

static Rows WinnerLoserRows(const std::vector<JournalTrade> &all)
{
  std::vector<JournalTrade> closed;
  for(const JournalTrade &t : all) if(t.result != "Open") closed.push_back(t);
  std::sort(closed.begin(), closed.end(), [](const JournalTrade &x, const JournalTrade &y) { return x.net > y.net; });
  Rows r;
  auto add = [&](const JournalTrade &t) {
    r.rows.push_back({ t.result == "Win" ? "WINNER" : "LOSER", t.day, t.account, t.ticker,
                       t.book + (t.session.empty() ? "" : " · " + t.session), Money(t.net, true),
                       t.has_pct ? Pct(t.net_pct) : "-", t.cause });
    r.colours.push_back(TradeColour(t));
  };
  size_t n = std::min<size_t>(25, closed.size());
  for(size_t i = 0; i < n && closed[i].net > 0; i++) add(closed[i]);
  for(size_t i = closed.size(); i > 0 && closed.size() - i < 25; i--) if(closed[i - 1].net <= 0) add(closed[i - 1]);
  return r;
}

static Rows MissedRows(const Cockpit &c)
{
  Rows r;
  const json &all = c.scorer.missed_all;
  if(!all.is_array()) return r;
  for(const json &p : all) {
    std::string why;
    std::set<std::string> verdicts;
    if(p.contains("reasons") && p["reasons"].is_array())
      for(const json &x : p["reasons"]) {
        if(!c.Mine(JStr(x, "account"))) continue;     // the monitored core's own reasons
        why += (why.empty() ? "" : "; ") + JStr(x, "account") + ": " + JStr(x, "reason");
        if(!JStr(x, "verdict").empty()) verdicts.insert(JStr(x, "verdict"));
      }
    if(why.empty()) why = "this core did not refuse it: " + JStr(p, "list_why");
    std::string outcome = JStr(p, "list_outcome");
    double dollars = Num(p, "list_net_dollars");
    r.rows.push_back({ JStr(p, "day"), JStr(p, "session"), JStr2(p, "rank"), JStr(p, "ticker"), outcome,
                       p.contains("list_net_pct") && p["list_net_pct"].is_number() ? Pct(p["list_net_pct"].get<double>()) : "-",
                       dollars != 0 ? Money(dollars, true) : "-", why });
    bool win = outcome.rfind("Win", 0) == 0;
    r.colours.push_back(win ? pal.down : outcome.rfind("Loss", 0) == 0 ? pal.up : pal.text2);   // a missed win hurts
  }
  return r;
}

static Rows ScorecardRows(const Cockpit &c)
{
  Rows r;
  const json &whole = c.scorer.scorecard;
  if(!whole.is_object()) return r;
  // the monitored core's scorecard (the scorer's groups: production, or a dev core's name)
  std::string group = c.core.production ? "production" : c.core.name;
  const json &card = whole.contains("groups") && whole["groups"].contains(group) ? whole["groups"][group] : json();
  if(!card.is_object() || !card.contains("rules")) return r;
  std::map<std::string, json> today;
  if(card.contains("days") && card["days"].contains(c.day))
    for(const json &x : card["days"][c.day]) today[JStr(x, "rule")] = x;
  for(const json &x : card["rules"]) {
    std::string misses;
    if(x.contains("biggest_misses"))
      for(const json &m : x["biggest_misses"]) {
        if(misses.size() > 120) break;
        misses += (misses.empty() ? "" : ", ") + JStr(m, "ticker") + " " + JStr(m, "day").substr(5) + " " + PctPoints(m["max_up_pct"]);
      }
    const json &t = today.count(JStr(x, "rule")) ? today[JStr(x, "rule")] : json();
    int cost = (int)Num(x, "cost"), saved = (int)Num(x, "saved");
    r.rows.push_back({ JStr(x, "label"), x.value("capacity", false) ? "capacity" : "quality",
                       Fmt("%.0f", Num(x, "refusals")), Fmt("%.0f", saved), Fmt("%.0f", cost), Fmt("%.0f", Num(x, "flat")),
                       x["right_pct"].is_number() ? Fmt("%.0f%%", x["right_pct"].get<double>()) : "-",
                       PctPoints(x["avg_max_up_pct"]), PctPoints(x["avg_last_pct"]),
                       t.is_object() ? Fmt("%.0f", Num(t, "refusals")) + " / " + Fmt("%.0f", Num(t, "saved")) + " / " + Fmt("%.0f", Num(t, "cost")) : "-",
                       misses });
    r.colours.push_back(cost > saved ? pal.down : saved > cost ? pal.up : pal.text2);
  }
  return r;
}

static Rows RefusalRows(const Cockpit &c)
{
  Rows r;
  const json &d = c.scorer.refusals_today;
  if(!d.is_object() || !d.contains("refusals")) return r;
  std::vector<json> list(d["refusals"].begin(), d["refusals"].end());
  std::sort(list.begin(), list.end(), [](const json &x, const json &y) { return JStr(x, "time") > JStr(y, "time"); });
  for(const json &x : list) {
    if(!c.Mine(JStr(x, "account"))) continue;
    const json &f = x.contains("follow") ? x["follow"] : json();
    bool scored = f.is_object() && f.value("scored", false);
    std::string verdict = scored ? JStr(f, "verdict") : JStr(f, "why");
    r.rows.push_back({ JStr(x, "time").size() > 16 ? JStr(x, "time").substr(11, 5) : JStr(x, "time"), JStr(x, "account"),
                       JStr(x, "ticker"), JStr(x, "rule_label"), std::to_string((int)Num(x, "times")),
                       scored ? Price(Num(f, "ref_price")) : "-", scored ? PctPoints(f["max_up_pct"]) : "-",
                       scored ? PctPoints(f["max_down_pct"]) : "-", scored ? PctPoints(f["last_pct"]) : "-",
                       scored ? JStr(f, "result") : "-",
                       verdict == "cost" ? "COST (blocked a winner)" : verdict == "saved" ? "saved" : verdict,
                       JStr(x, "reason") });
    r.colours.push_back(verdict == "cost" ? pal.down : verdict == "saved" ? pal.up : pal.text2);
  }
  return r;
}

static Rows WorkingRows(const Cockpit &c)
{
  Rows r;
  int now = c.Now();
  for(const AccountJournal *a : c.Shown())
    for(const Lane &l : a->day.lanes)
      for(const Order &o : l.orders) {
        if(!o.Working()) continue;
        r.rows.push_back({ a->account.name, l.ticker, o.leg, o.side, o.order_type, Fmt("%.0f", o.quantity),
                           Price(o.limit_price > 0 ? o.limit_price : o.stop_price), o.purpose, o.status,
                           Clock(o.placed_secs), HeldFor(o.placed_secs, now),
                           o.cancel_reason.empty() ? "" : "cancel requested: " + o.cancel_reason });
        r.colours.push_back(o.side == "BUY" ? pal.accent : pal.sell);
      }
  return r;
}

// Every buy and sell that filled (any part), every day since the journal's first, newest first: what the order was
// for (entry, target, stop, flatten), its model, and the round trip's net on the closing sell
static Rows FillRows(const Cockpit &c)
{
  struct Item { std::string day; int secs; Row row; wxColour colour; };
  std::vector<Item> items;
  for(const AccountJournal *a : c.Shown()) {
    auto add_day = [&](const std::string &day, const TraderDay &d, const std::vector<JournalTrade> &trades) {
      for(const Lane &l : d.lanes) {
        std::string model, type = l.entry_type.empty() ? "unknown" : l.entry_type;
        for(const JournalTrade &t : trades) if(t.ticker == l.ticker) model = t.book + (t.session.empty() ? "" : " \u00b7 " + t.session);
        for(const Order &o : l.orders) {
          if(o.filled_qty <= 0) continue;
          std::string what = o.side == "BUY" ? "entry " + o.leg
                           : o.purpose == "flatten" ? "flatten"
                           : !o.leg.empty() && o.leg.back() == 't' ? "target T" + o.leg.substr(1, o.leg.size() - 2)
                           : "stop / exit " + o.leg;
          double value = o.filled_qty * o.filled_price;
          int at = o.filled_secs >= 0 ? o.filled_secs : o.last_secs;
          std::string pnl;
          if(o.side == "SELL" && l.AvgBuy() > 0) pnl = Money(o.filled_qty * (o.filled_price - l.AvgBuy()), true);
          items.push_back({ day, at, { day, Clock(at), a->account.name, l.ticker, o.side, Fmt("%.0f", o.filled_qty),
                                       Price(o.filled_price), Money(value), what, pnl, type, model,
                                       o.order_type + (o.status == "FILLED" ? "" : " (" + o.status + ")") },
                            o.side == "BUY" ? pal.accent : pnl.empty() || pnl[0] == '+' ? pal.up : pal.down });
        }
      }
    };
    for(const auto &p : a->past) {
      auto h = a->history.find(p.first);
      add_day(p.first, p.second, h == a->history.end() ? std::vector<JournalTrade>() : h->second);
    }
    add_day(a->src.day, a->day, a->today);
  }
  std::stable_sort(items.begin(), items.end(), [](const Item &x, const Item &y) {
    return x.day != y.day ? x.day > y.day : x.secs > y.secs;
  });
  Rows r;
  for(const Item &i : items) { r.rows.push_back(i.row); r.colours.push_back(i.colour); }
  return r;
}

// Every account's ledger events today, newest first (the trader's pulse lines left out)
static Rows FeedRows(const Cockpit &c, size_t limit = 400)
{
  struct Item { int secs; Row row; wxColour colour; };
  std::vector<Item> items;
  for(const AccountJournal *a : c.Shown())
    for(const TraderEvent &e : a->src.events) {
      const std::string &ev = e.event;
      if(ev == "cycle_ok" || ev == "cash" || ev == "goal" || ev == "night_quote") continue;
      if(ev == "depth_sample" || ev == "depth_wall") continue;   // old lines: Webull book data, non-display
      if(ev == "status" && JStr(e.data, "status") != "FILLED" && JStr(e.data, "status") != "CANCELLED" &&
         JStr(e.data, "status") != "REJECTED") continue;
      std::string detail, ticker = e.ticker;
      const json &d = e.data;
      if(ev == "placed" && d.contains("intent")) {
        const json &in = d["intent"];
        ticker = JStr(in, "ticker");
        detail = JStr(in, "side") + " " + JStr2(in, "quantity") + " " + JStr(in, "order_type") + " @ " +
                 Price(JNum(in, "limit_price") > 0 ? JNum(in, "limit_price") : JNum(in, "stop_price")) + " (" +
                 JStr(in, "purpose") + " " + JStr(in, "leg") + ")";
      }
      else if(ev == "status") detail = JStr(d, "status") + " " + JStr2(d, "filled_qty") + " @ " + Price(JNum(d, "filled_price"));
      else if(!JStr(d, "reason").empty()) detail = JStr(d, "reason");
      else if(ev == "reject") detail = JStr(d, "code");
      else if(ev == "flattened" && d.contains("sold")) detail = d["sold"].dump();
      else if(!JStr(d, "mode").empty()) detail = JStr(d, "mode") + (JStr(d, "model").empty() ? "" : " (" + JStr(d, "model") + ")");
      else if(!JStr(d, "title").empty()) detail = JStr(d, "rating") + ": " + JStr(d, "title");
      wxColour col = ev == "refused" || ev == "reject" ? pal.muted : ev == "placed" ? pal.accent
                   : ev == "status" ? (JStr(d, "status") == "FILLED" ? pal.up : pal.muted) : pal.text2;
      int when = a->src.day < c.day ? e.secs - 86400 : e.secs;     // last night's ledger runs on the evening before
      items.push_back({ when, { Clock(e.secs), a->account.name, ev, ticker, detail }, col });
    }
  std::stable_sort(items.begin(), items.end(), [](const Item &x, const Item &y) { return x.secs > y.secs; });
  Rows r;
  for(size_t i = 0; i < items.size() && i < limit; i++) { r.rows.push_back(items[i].row); r.colours.push_back(items[i].colour); }
  return r;
}

static Rows DayRows(const std::vector<JournalTrade> &all)
{
  std::map<std::pair<std::string, std::string>, Stats> by;
  for(const JournalTrade &t : all) by[{ t.day, t.account }].Add(t, "");
  std::map<std::string, double> cumulative;
  std::vector<std::pair<Row, wxColour>> rows;
  for(const auto &b : by) {
    const Stats &s = b.second;
    cumulative[b.first.second] += s.net;
    rows.push_back({ { b.first.first, b.first.second, std::to_string(s.trades), std::to_string(s.wins),
                       std::to_string(s.losses), s.closed ? Fmt("%.0f%%", 100 * s.WinRate()) : "-", Money(s.net, true),
                       Money(cumulative[b.first.second], true) }, s.net >= 0 ? pal.up : pal.down });
  }
  Rows r;
  for(auto it = rows.rbegin(); it != rows.rend(); ++it) { r.rows.push_back(it->first); r.colours.push_back(it->second); }
  return r;
}

// ----------------------------------------------------------- //
// Header cards
// ----------------------------------------------------------- //

const int HEADER_HEIGHT = 132;
const int MONEY_HEIGHT = 104;

// The question the cockpit answers first: are we making money with real money? Live P&L today, this week and to
// date, and the paper models closest to it (net to date, green days), best first
static void DrawMoney(wxDC &dc, const wxSize &size, const Cockpit &c)
{
  dc.SetPen(*wxTRANSPARENT_PEN);
  dc.SetBrush(wxBrush(pal.bg));
  dc.DrawRectangle(0, 0, size.GetWidth(), size.GetHeight());
  int pad = 8, y = 8, h = size.GetHeight() - 10, lw = std::max(420, size.GetWidth() * 42 / 100);
  std::string monday = WeekStart(c.day);

  // Production: live (real money). A dev core: its own account
  bool prod = c.core.production;
  double today = 0, week = 0, to_date = 0;
  int wins = 0, losses = 0, held = 0;
  bool any_live = false;
  for(auto &a : c.accounts) {
    if(prod && !a->account.live) continue;
    if(a->src.FileExists() || !a->history.empty()) any_live = true;
    for(const JournalTrade &t : a->All()) {
      to_date += t.net;
      if(t.day >= monday) week += t.net;
      if(t.result == "Win") wins++; else if(t.result == "Loss") losses++;
    }
    today += a->day.Realized() + a->day.Unrealized();
    to_date += a->day.Unrealized();
    week += a->day.Unrealized();
    held += a->day.Held();
  }
  wxColour verdict_colour = !any_live ? pal.warn : to_date > 0 ? pal.up : pal.down;
  std::string what = prod ? "LIVE" : "(" + c.core.run_mode + ")";
  std::string verdict = !any_live ? (prod ? "NOT TRADING LIVE YET" : "NO TRADES YET")
                      : to_date > 0 ? "YES: MAKING MONEY " + what : "NO: LOSING MONEY " + what;
  dc.SetPen(wxPen(pal.live, 3));
  dc.SetBrush(wxBrush(pal.surface));
  dc.DrawRoundedRectangle(pad, y, lw, h, 8);
  Text(dc, prod ? std::string("ARE WE MAKING MONEY?  Live trading, real money")
                : "IS CORE " + c.core.name + " MAKING MONEY?  " + c.core.run_mode + " account, not real money",
       pad + 12, y + 6, pal.text2, UiFont(9, true));
  Text(dc, verdict, pad + 12, y + 24, verdict_colour, UiFont(17, true));
  std::string line = any_live ? "today " + Money(today, true) + "   week " + Money(week, true) + "   to date " +
                                  Money(to_date, true) + "   " + std::to_string(wins) + "W " + std::to_string(losses) + "L, " +
                                  std::to_string(held) + " held"
                              : prod ? "No live ledger yet: the go-live rule is a model making money on paper first (right)"
                                     : "No trades by this core yet";
  Text(dc, Fit(dc, line, lw - 24, UiFont(10, true)), pad + 12, y + 58, any_live ? pal.text : pal.text2, UiFont(10, true));

  // Paper models, best first: who would make money live
  std::map<std::string, std::map<std::string, double>> by;
  for(auto &a : c.accounts) {
    if(a->account.live && prod) continue;
    for(const JournalTrade &t : a->All()) by[t.model][t.day] += t.net + (t.day == c.day ? t.open_pnl : 0);
  }
  struct M { std::string name; double net = 0, today = 0; int green = 0, days = 0; };
  std::vector<M> models;
  int making = 0;
  for(const auto &m : by) {
    M x;
    x.name = m.first;
    for(const auto &d : m.second) { x.net += d.second; x.days++; if(d.second > 0) x.green++; if(d.first == c.day) x.today = d.second; }
    if(x.net > 0) making++;
    models.push_back(x);
  }
  std::sort(models.begin(), models.end(), [](const M &p, const M &q) { return p.net > q.net; });
  int rx = pad * 2 + lw, rw = size.GetWidth() - rx - pad;
  dc.SetPen(wxPen(pal.border, 1));
  dc.SetBrush(wxBrush(pal.surface));
  dc.DrawRoundedRectangle(rx, y, rw, h, 8);
  Text(dc, std::string(prod ? "Paper" : "Core") + " models making money: " + std::to_string(making) + " of " + std::to_string(models.size()) +
           "  (net to date since " + c.SinceDay().substr(5) + ", best first)", rx + 12, y + 6, pal.text2,
       UiFont(9, true));
  wxFont f = UiFont(9.5);
  for(size_t i = 0; i < models.size() && i < 4; i++) {
    const M &m = models[i];
    std::string row = Money(m.net, true) + "   " + m.name + "   " + std::to_string(m.green) + " of " +
                      std::to_string(m.days) + " days green" + (m.today != 0 ? ", today " + Money(m.today, true) : "");
    Text(dc, Fit(dc, row, rw - 24, f), rx + 12, y + 24 + (int)i * 17, m.net > 0 ? pal.up : pal.down, f);
  }
  if(models.empty()) Text(dc, "No paper trades yet", rx + 12, y + 26, pal.muted, f);
}

static void DrawHeader(wxDC &dc, const wxSize &size, const Cockpit &c)
{
  dc.SetPen(*wxTRANSPARENT_PEN);
  dc.SetBrush(wxBrush(pal.bg));
  dc.DrawRectangle(0, 0, size.GetWidth(), size.GetHeight());
  int n = (int)c.accounts.size() + 1, pad = 8, y = 8, h = HEADER_HEIGHT - 16;
  int w = std::max(170, (size.GetWidth() - pad * (n + 1)) / n), x = pad;

  double today_all = 0, net_all = 0;
  int wins = 0, losses = 0, held = 0, working = 0;
  for(auto &a : c.accounts) {
    for(const JournalTrade &t : a->All()) {
      net_all += t.net;
      if(t.result == "Win") wins++; else if(t.result == "Loss") losses++;
    }
    today_all += a->day.Realized() + a->day.Unrealized();
    held += a->day.Held();
    working += a->day.Working();
  }
  char host[128] = "";
  gethostname(host, sizeof(host) - 1);
  if(char *dot = strchr(host, '.')) *dot = 0;
  long long quotes = FileAge(QuoteFile(c.opt.main_root, Today()));
  std::string clock = c.day == Today() ? ClockText(NowSeconds(), false) + " " + SessionName(NowSeconds()) : c.day;
  Card(dc, x, y, w, h, (c.core.production ? "Production" : "Core " + c.core.name) + "  " + clock, Money(today_all, true) + " today", today_all >= 0 ? pal.up : pal.down,
       { "to date " + Money(net_all, true) + " since " + c.SinceDay().substr(5) + ", " +
         std::to_string(wins) + "W " + std::to_string(losses) + "L" +
         (wins + losses ? Fmt(" (%.0f%%)", 100.0 * wins / (wins + losses)) : std::string()),
         std::to_string(held) + " held, " + std::to_string(working) + " orders working",
         std::string("node ") + host + ", quotes " + (quotes < 0 ? "none today" : Age((int)quotes) + " ago") },
       quotes > 300 && c.day == Today() && NowSeconds() >= DAY_START && NowSeconds() < DAY_END ? pal.warn : pal.border);
  x += w + pad;

  for(auto &a : c.accounts) {
    const TraderDay &d = a->day;
    double realized = d.Realized(), open = d.Unrealized(), total = realized + open, to_date = 0;
    int aw = 0, al = 0;
    double week = 0;
    std::string monday = WeekStart(c.day);
    for(const JournalTrade &t : a->All()) {
      to_date += t.net;
      if(t.day >= monday) week += t.net;
      if(t.result == "Win") aw++; else if(t.result == "Loss") al++;
    }
    std::string pulse;
    wxColour frame = a->account.live ? pal.live : pal.border;
    int age = a->LastCycleAge();
    if(d.kill_secs >= 0) { pulse = "KILLED " + ClockText(d.kill_secs, false) + ": " + d.kill_reason; frame = pal.down; }
    else if(!a->src.FileExists()) pulse = "no ledger today";
    else if(age >= 0) {
      pulse = "trader cycle " + Age(age) + " ago";
      if(age > 300 && c.day == Today() && NowSeconds() >= DAY_START && NowSeconds() < DAY_END && a->account.side != "night")
        { pulse += " (STALE)"; frame = pal.warn; }
    }
    else pulse = "no cycles yet";
    std::string goal;
    if(d.goal.is_object())
      goal = "day target " + Money(JNum(d.goal, "day_target")) + ", week goal " + Money(JNum(d.goal, "target"));
    std::string title = a->account.label + (a->src.day != c.day ? "  (" + a->src.day.substr(5) + " evening)" : "");
    if(a->account.live) {                     // real money: a red card with a REAL MONEY banner
      if(!a->src.FileExists()) pulse = "not trading: no live ledger today";
      dc.SetPen(*wxTRANSPARENT_PEN);
      dc.SetBrush(wxBrush(pal.live));
      dc.DrawRoundedRectangle(x - 3, y - 3, w + 6, h + 6, 10);
      Card(dc, x, y, w, h, "", Money(total, true), total >= 0 ? pal.up : pal.down,
           { "closed " + Money(realized, true) + ", open " + Money(open, true) + ", " + std::to_string(d.Held()) + " held",
             "week " + Money(week, true) + ", to date " + Money(to_date, true) + ", " + std::to_string(aw) + "W " +
             std::to_string(al) + "L", goal.empty() ? pulse : goal, goal.empty() ? std::string() : pulse }, pal.live);
      dc.SetBrush(wxBrush(pal.live));
      dc.DrawRectangle(x + 1, y + 1, w - 2, 17);
      Text(dc, Fit(dc, "\u25CF REAL MONEY - " + (a->account.core.empty() ? std::string("LIVE (public)") : "core " + a->account.core), w - 16, UiFont(8.5, true)), x + 8, y + 2, *wxWHITE,
           UiFont(8.5, true));
      x += w + pad;
      continue;
    }
    Card(dc, x, y, w, h, title, Money(total, true), total >= 0 ? pal.up : pal.down,
         { "closed " + Money(realized, true) + ", open " + Money(open, true) + ", " + std::to_string(d.Held()) + " held",
           "week " + Money(week, true) + ", to date " + Money(to_date, true) + ", " + std::to_string(aw) + "W " +
           std::to_string(al) + "L" + (aw + al ? Fmt(" %.0f%%", 100.0 * aw / (aw + al)) : std::string()),
           goal.empty() ? pulse : goal, goal.empty() ? std::string() : pulse }, frame);
    x += w + pad;
  }
}

template <class F>
class PaintPanel : public wxPanel {
public:
  PaintPanel(wxWindow *parent, int height, F draw) : wxPanel(parent, wxID_ANY), draw_(draw) {
    SetBackgroundStyle(wxBG_STYLE_PAINT);
    SetMinSize(wxSize(-1, height));
    Bind(wxEVT_PAINT, [this](wxPaintEvent &) {
      wxAutoBufferedPaintDC pdc(this);
      wxGCDC dc(pdc);
      draw_(dc, GetClientSize());
    });
    Bind(wxEVT_SIZE, [this](wxSizeEvent &e) { Refresh(); e.Skip(); });
  }
private:
  F draw_;
};

// ----------------------------------------------------------- //
// Tables
// ----------------------------------------------------------- //

// The real money tint: the live colour faded into the surface
static wxColour LiveTint()
{
  auto mix = [](int a, int b) { return (a * 3 + b) / 4; };
  return wxColour(mix(pal.surface.Red(), pal.live.Red()), mix(pal.surface.Green(), pal.live.Green()),
                  mix(pal.surface.Blue(), pal.live.Blue()));
}

// A report list filled from rows of strings, a colour per row, striped
class Table : public wxListCtrl {
public:
  static std::set<std::string> live_names;     // real money accounts: their rows are tinted red in every table

  Table(wxWindow *parent, const std::vector<std::pair<std::string, int>> &columns)
    : wxListCtrl(parent, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxLC_REPORT | wxLC_HRULES | wxLC_SINGLE_SEL) {
    for(size_t i = 0; i < columns.size(); i++) {
      int w = columns[i].second;
      InsertColumn((long)i, wxString::FromUTF8(columns[i].first), w < 0 ? wxLIST_FORMAT_RIGHT : wxLIST_FORMAT_LEFT, abs(w));
    }
  }
  void SetRows(const Rows &r) {
    Freeze();
    long top = GetItemCount() ? GetTopItem() : 0;
    DeleteAllItems();
    for(size_t i = 0; i < r.rows.size(); i++) {
      long item = InsertItem((long)i, wxString::FromUTF8(r.rows[i].empty() ? "" : r.rows[i][0]));
      for(size_t c = 1; c < r.rows[i].size(); c++) SetItem(item, (long)c, wxString::FromUTF8(r.rows[i][c]));
      if(i < r.colours.size() && r.colours[i].IsOk()) SetItemTextColour(item, r.colours[i]);
      bool live = false;
      for(const std::string &cell : r.rows[i]) if(live_names.count(cell)) live = true;
      if(live) SetItemBackgroundColour(item, LiveTint());
      else if(i % 2) SetItemBackgroundColour(item, pal.surface2);
    }
    if(top > 0 && top < GetItemCount()) EnsureVisible(std::min<long>(GetItemCount() - 1, top + GetCountPerPage() - 1));
    Thaw();
  }
};

std::set<std::string> Table::live_names;

static wxPanel *Titled(wxWindow *parent, const wxString &title, wxStaticText **label, wxWindow **body,
                       const std::vector<std::pair<std::string, int>> &columns, Table **table)
{
  wxPanel *p = new wxPanel(parent);
  p->SetBackgroundColour(pal.bg);
  wxBoxSizer *s = new wxBoxSizer(wxVERTICAL);
  *label = new wxStaticText(p, wxID_ANY, title);
  (*label)->SetFont(UiFont(10, true));
  (*label)->SetForegroundColour(pal.text);
  *table = new Table(p, columns);
  *body = *table;
  s->Add(*label, 0, wxLEFT | wxTOP, 6);
  s->Add(*table, 1, wxEXPAND | wxALL, 4);
  p->SetSizer(s);
  return p;
}

// ----------------------------------------------------------- //
// Main window
// ----------------------------------------------------------- //

// One view: positions, working orders, doing now and the tabs, of every account ("" = All) or of one account / core
class CockpitView : public wxPanel {
public:
  CockpitView(wxWindow *parent, const std::string &only, int tab) : wxPanel(parent), only_(only) {
    SetBackgroundColour(pal.bg);
    wxBoxSizer *top = new wxBoxSizer(wxVERTICAL);
    split_ = new wxSplitterWindow(this, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxSP_LIVE_UPDATE | wxSP_3D);
    split_->SetMinimumPaneSize(160);
    upper_ = new wxSplitterWindow(split_, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxSP_LIVE_UPDATE | wxSP_3D);
    upper_->SetMinimumPaneSize(300);
    wxWindow *body;
    left_ = new wxSplitterWindow(upper_, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxSP_LIVE_UPDATE | wxSP_3D);
    left_->SetMinimumPaneSize(90);
    wxPanel *pos = Titled(left_, "Positions now", &pos_label_, &body,
                          {{"Account", 110}, {"Ticker", 64}, {"Model", 150}, {"Shares", -60}, {"Avg buy", -70}, {"Last", -70},
                           {"Open P&L", -90}, {"Open %", -70}, {"Stop", -60}, {"T1", -60}, {"Exit orders", 200}, {"Held", -60}},
                          &positions_);
    wxPanel *doing = Titled(upper_, "Doing now", &doing_label_, &body,
                            {{"Account", 110}, {"Ticker", 64}, {"State", 76}, {"At", 52}, {"What", 600}}, &doing_);
    wxPanel *work = Titled(left_, "Working orders", &working_label_, &body,
                           {{"Account", 110}, {"Ticker", 64}, {"Leg", 44}, {"Side", 46}, {"Type", 84}, {"Qty", -56},
                            {"Price", -66}, {"Purpose", 64}, {"Status", 84}, {"Placed", 56}, {"Age", -56}, {"Note", 260}},
                           &working_);
    left_->SplitHorizontally(pos, work, 0);
    left_->SetSashGravity(0.6);
    upper_->SplitVertically(left_, doing, 0);
    upper_->SetSashGravity(0.52);

    book_ = new wxNotebook(split_, wxID_ANY);
    fills_ = new Table(book_, {{"Day", 86}, {"Time", 52}, {"Account", 110}, {"Ticker", 64}, {"Side", 50}, {"Shares", -64},
                               {"Price", -70}, {"Value", -90}, {"What", 110}, {"P&L", -86}, {"Entry type", 110},
                               {"Model", 170}, {"Order", 130}});
    gainers_ = new Table(book_, {{"Ticker", 64}, {"Change", -70}, {"Price", -70}, {"$ volume", -100}, {"Spread", -60},
                                 {"Exch", 64}, {"Passed", 110}, {"Our trader", 520}, {"Company", 300}});
    hot_ = new Table(book_, {{"News", 56}, {"Ticker", 64}, {"Rating", 80}, {"Score", -50}, {"Rule", 90}, {"Check", 150},
                             {"Price", -64}, {"Our trader", 420}, {"Title", 600}});
    runners_ = new Table(book_, {{"Ticker", 64}, {"Listed", 80}, {"Score", -50}, {"Gain", -70}, {"Last", -64}, {"Upside", -64},
                                 {"In it?", 180}, {"Why not", 320}, {"Runner reasons", 260}, {"News", 400}, {"First", 56}});
    trades_ = new Table(book_, {{"Day", 86}, {"Account", 110}, {"Ticker", 64}, {"Entry type", 110}, {"Model", 150}, {"Result", 56}, {"Net", -86},
                                {"Net %", -66}, {"Shares", -60}, {"Avg buy", -70}, {"Avg sell", -70}, {"Exits", 110},
                                {"Cause", 420}, {"Opened", 56}, {"Closed", 56}});
    models_ = new Table(book_, {{"Model", 270}, {"Account", 110}, {"Trades", -56}, {"Wins", -50}, {"Losses", -56},
                                {"Open", -46}, {"Win rate", -66}, {"Net to date", -100}, {"Today", -90}, {"Avg win", -80},
                                {"Avg loss", -80}, {"Best", 150}, {"Worst", 150}, {"Days", 110}});
    entry_types_ = new Table(book_, {{"Account", 110}, {"Entry type", 130}, {"Trades", -56}, {"Wins", -50}, {"Losses", -56},
                                     {"Open", -46}, {"Win rate", -66}, {"Today", -90}, {"Net to date", -100},
                                     {"Per trade", -86}, {"Green days", 90}, {"Last days (oldest first)", 600}});
    model_days_ = new Table(book_, {{"Model", 300}, {"Days", -46}, {"Green", -50}, {"Red", -44}, {"Net to date", -100},
                                    {"Today", -90}, {"To date", 100}, {"Last days (oldest first)", 700}});
    winners_ = new Table(book_, {{"", 76}, {"Day", 86}, {"Account", 110}, {"Ticker", 64}, {"Model", 150}, {"Net", -86},
                                 {"Net %", -66}, {"Cause", 600}});
    missed_ = new Table(book_, {{"Day", 86}, {"Session", 90}, {"Rank", -44}, {"Ticker", 64}, {"List outcome", 110},
                                {"List %", -66}, {"List $", -80}, {"Why we missed it", 900}});
    score_ = new Table(book_, {{"Rule", 250}, {"Kind", 70}, {"Refused", -60}, {"Saved", -56}, {"Cost", -50}, {"Flat", -46},
                               {"Right", -56}, {"Avg best after", -100}, {"Avg last", -76}, {"Today r/s/c", 96},
                               {"Biggest misses (best move after)", 500}});
    refusals_ = new Table(book_, {{"Time", 52}, {"Account", 110}, {"Ticker", 64}, {"Rule", 220}, {"x", -34}, {"Price", -64},
                                  {"Best after", -76}, {"Worst after", -80}, {"Last", -64}, {"Trade", 56}, {"Verdict", 160},
                                  {"Reason", 500}});
    feed_ = new Table(book_, {{"Time", 56}, {"Account", 110}, {"Event", 110}, {"Ticker", 64}, {"Detail", 900}});
    days_ = new Table(book_, {{"Day", 86}, {"Account", 120}, {"Trades", -56}, {"Wins", -50}, {"Losses", -56},
                              {"Win rate", -66}, {"Net", -100}, {"Cumulative", -100}});
    Table *pages[] = { fills_, gainers_, hot_, runners_, trades_, entry_types_, models_, model_days_, winners_, missed_, score_, refusals_, feed_, days_ };
    for(int i = 0; i < PAGES; i++) book_->AddPage(pages[i], PAGE_NAMES[i]);
    if(tab > 0 && tab < PAGES) book_->SetSelection(tab);
    split_->SplitHorizontally(upper_, book_, 0);
    split_->SetSashGravity(0.45);
    top->Add(split_, 1, wxEXPAND | wxLEFT | wxRIGHT | wxBOTTOM, 4);
    SetSizer(top);
    Bind(wxEVT_SIZE, [this](wxSizeEvent &e) {      // the panes' share, once the view has its real size
      e.Skip();
      if(placed_ || e.GetSize().GetHeight() < 300) return;
      placed_ = true;
      CallAfter([this]() {
        split_->SetSashPosition(split_->GetClientSize().GetHeight() * 45 / 100);
        upper_->SetSashPosition(upper_->GetClientSize().GetWidth() * 52 / 100);
        left_->SetSashPosition(left_->GetClientSize().GetHeight() * 58 / 100);
      });
    });
  }

  // Fills every table from the cockpit, filtered to this view's account
  void Fill(Cockpit &c) {
    c.only = only_;
    Rows r = PositionRows(c);
    positions_->SetRows(r);
    pos_label_->SetLabel(wxString::Format("Positions now (%zu)", r.rows.size()));
    r = DoingRows(c);
    doing_->SetRows(r);
    doing_label_->SetLabel(wxString::Format("Doing now: what %s doing with each ticker (%zu)",
                                            only_.empty() ? "each trader is" : (only_ + " is").c_str(), r.rows.size()));
    r = WorkingRows(c);
    working_->SetRows(r);
    working_label_->SetLabel(wxString::Format("Working orders (%zu)", r.rows.size()));
    std::vector<JournalTrade> all = c.AllTrades();
    struct { Table *t; Rows rows; } pages[] = {
      { fills_, FillRows(c) }, { gainers_, GainerRows(c) }, { hot_, HotRows(c) }, { runners_, RunnerRows(c) }, { trades_, TradeRows(all) }, { entry_types_, EntryTypeRows(c, all) }, { models_, ModelRows(c, all) }, { model_days_, ModelDayRows(c, all) },
      { winners_, WinnerLoserRows(all) }, { missed_, MissedRows(c) }, { score_, ScorecardRows(c) },
      { refusals_, RefusalRows(c) }, { feed_, FeedRows(c) }, { days_, DayRows(all) } };
    for(int i = 0; i < PAGES; i++) {
      pages[i].t->SetRows(pages[i].rows);
      book_->SetPageText(i, wxString::Format("%s (%zu)", PAGE_NAMES[i], pages[i].rows.rows.size()));
    }
    c.only.clear();
  }

  void Tick() { positions_->Refresh(); }

  static const int PAGES = 14;
  static const char *PAGE_NAMES[PAGES];

private:
  std::string only_;
  bool placed_ = false;
  wxSplitterWindow *split_, *upper_, *left_;
  wxStaticText *pos_label_, *doing_label_, *working_label_;
  Table *positions_, *doing_, *fills_, *gainers_, *hot_, *runners_, *trades_, *entry_types_, *models_, *model_days_, *feed_, *winners_, *missed_, *score_, *refusals_, *working_, *days_;
  wxNotebook *book_;
};
const char *CockpitView::PAGE_NAMES[CockpitView::PAGES] = { "Buys && sells", "Gainers now", "Hot news", "Runners", "Round trips", "Entry types", "Models", "Model days",
  "Winners && losers", "Missed picks", "Rule scorecard", "Refusals today", "Event feed", "Days" };

// A time of day (local, US Eastern on the nodes) and how long ago: "09:44:58 (12 s ago)"; "-" for 0
static std::string WhenAgo(time_t t)
{
  if(t <= 0) return "-";
  struct tm lt;
  localtime_r(&t, &lt);
  char buf[16];
  strftime(buf, sizeof(buf), "%H:%M:%S", &lt);
  long long age = (long long)(time(nullptr) - t);
  std::string ago = age < 120 ? std::to_string(age) + "s" : age < 7200 ? std::to_string(age / 60) + "m"
                  : std::to_string(age / 3600) + "h";
  return std::string(buf) + (age >= 0 ? " (" + ago + " ago)" : "");
}

static time_t FileTime(const std::string &path)
{
  struct stat st;
  return stat(path.c_str(), &st) == 0 ? st.st_mtime : 0;
}

// When each source the cockpit reads last changed
static std::string RefreshLine(const Cockpit &c, time_t drawn)
{
  std::string out = "Ledgers:  ";
  for(auto &a : c.accounts) {
    time_t t = FileTime(a->src.tail.Path());
    if(t) out += a->account.name + " " + WhenAgo(t) + "   ";
  }
  out += "\nSIP quotes " + WhenAgo(FileTime(QuoteFile(c.opt.main_root, Today()))) + "   ";
  out += "runners " + WhenAgo(FileTime(c.opt.main_root + "/news/hot/runners.json")) + "   ";
  int64_t beat = c.runner_db.IsOpen() ? c.runner_db.Heartbeat() : 0;
  out += "news DB " + WhenAgo((time_t)(beat / 1000000)) + "   ";
  out += "scorer " + WhenAgo(FileTime(ScorerDir(c.VarRoot(), DefaultDbRoot(c.opt.main_root)) + "/scorecard.json")) + "   ";
  out += "window " + WhenAgo(drawn);
  return out;
}

// The stale-list alarm's warnings as one line ("" when fine, or when the alarm file is over 15 minutes old: the
// cron runs it every 5 minutes in the sessions)
static std::string ListAlarm(const Cockpit &c)
{
  std::string path = c.VarRoot() + "/osa_monitor/list_alarm.json";
  time_t t = FileTime(path);
  if(!t || time(nullptr) - t > 15 * 60) return std::string();
  std::ifstream in(path);
  json j;
  try { j = json::parse(in); } catch(...) { return std::string(); }
  if(!j.is_object() || j.value("ok", true) || !j.contains("warnings") || !j["warnings"].is_array()) return std::string();
  std::string out = "  \u26A0 LISTS STALE: ";
  for(size_t i = 0; i < j["warnings"].size(); i++)
    if(j["warnings"][i].is_string()) out += (i ? "; " : "") + j["warnings"][i].get<std::string>();
  return out + "  (" + JStr(j, "time").substr(11, 5) + ")";
}

// The core to monitor, asked at the start (production preselected: Enter takes it)
static std::string AskCore(const std::string &main_root)
{
  std::vector<CoreInfo> cores = LoadCores(main_root);
  if(cores.size() < 2) return cores.empty() ? std::string() : cores.front().name;
  wxArrayString names;
  for(const CoreInfo &c : cores)
    names.Add(wxString::FromUTF8(c.Label() + (c.production ? "  - live, paper and the night trader" : "")));
  wxSingleChoiceDialog dlg(nullptr, "Which core do you want to monitor?", "OSA cockpit", names);
  dlg.SetSelection(0);                          // LoadCores: production first
  dlg.SetSize(dlg.FromDIP(wxSize(560, 360)));
  if(dlg.ShowModal() != wxID_OK) return std::string();
  return cores[dlg.GetSelection()].name;
}

class CockpitFrame : public wxFrame {
public:
  CockpitFrame(const Options &opt) : wxFrame(nullptr, wxID_ANY, "OSA cockpit", wxDefaultPosition, wxSize(1700, 1000)) {
    c_.opt = opt;
    pal.Load();
    SetOsaIcons(this);
    osamon::AddLegalNoticesMenu(this);   // Help > About / Legal Notices
    SetBackgroundColour(pal.bg);
    wxPanel *root = new wxPanel(this);
    root->SetBackgroundColour(pal.bg);
    wxBoxSizer *top = new wxBoxSizer(wxVERTICAL);
    // The stale-list alarm (python osa_sip/list_alarm.py, cron every 5 minutes: $OSAvar/osa_monitor/list_alarm.json):
    // a red banner over everything while the SIP list or the gainers scan is stale or a SIP run crashed
    alarm_ = new wxStaticText(root, wxID_ANY, "", wxDefaultPosition, wxDefaultSize, wxST_NO_AUTORESIZE);
    alarm_->SetBackgroundColour(pal.live);
    alarm_->SetForegroundColour(*wxWHITE);
    alarm_->SetFont(UiFont(11, true));
    alarm_->Hide();
    top->Add(alarm_, 0, wxEXPAND | wxLEFT | wxRIGHT | wxTOP, 6);
    auto money_draw = [this](wxDC &dc, const wxSize &sz) { DrawMoney(dc, sz, c_); };
    money_ = new PaintPanel<decltype(money_draw)>(root, MONEY_HEIGHT, money_draw);
    top->Add(money_, 0, wxEXPAND);
    auto header_draw = [this](wxDC &dc, const wxSize &sz) { DrawHeader(dc, sz, c_); };
    header_ = new PaintPanel<decltype(header_draw)>(root, HEADER_HEIGHT, header_draw);
    top->Add(header_, 0, wxEXPAND);

    // The core picker: one core at a time (production: live, paper and the night trader)
    wxBoxSizer *bar = new wxBoxSizer(wxHORIZONTAL);
    core_ = CoreChoice(root, opt.main_root, opt.core, cores_);
    wxStaticText *label = new wxStaticText(root, wxID_ANY, "Core");
    label->SetFont(UiFont(10, true));
    bar->Add(label, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 10);
    bar->Add(core_, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 6);
    clock_ = new wxStaticText(root, wxID_ANY, "");     // the clock and when each source last changed
    clock_->SetFont(UiFont(15, true));
    clock_->SetForegroundColour(pal.text);
    refresh_ = new wxStaticText(root, wxID_ANY, "", wxDefaultPosition, wxDefaultSize, wxST_ELLIPSIZE_END);
    refresh_->SetForegroundColour(pal.text2);
    // The journal of the shown day and core as a .docx (Google Docs imports it): automate/osa_journal_export.sh
    wxButton *exp = new wxButton(root, wxID_ANY, "Export journal...");
    exp->SetToolTip("Write the shown day's journal of this core as a document (.docx, opens in Google Docs) "
                    "with automate/osa_journal_export.sh");
    exp->Bind(wxEVT_BUTTON, [this, exp](wxCommandEvent &) { Export(exp); });
    if(opt.export_now) CallAfter([this, exp]() { Export(exp); });
    bar->Add(exp, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 12);
    bar->Add(clock_, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 24);
    bar->Add(refresh_, 1, wxALIGN_CENTER_VERTICAL | wxLEFT | wxRIGHT, 16);
    top->Add(bar, 0, wxEXPAND | wxTOP | wxBOTTOM, 4);
    core_->Bind(wxEVT_CHOICE, [this](wxCommandEvent &) {
      c_.opt.core = cores_[core_->GetSelection()].name;
      c_.SetCore(c_.opt.core);
      c_.Open(c_.day.empty() ? Today() : c_.day);
      MarkLive();
      Redraw();
    });

    following_today_ = opt.day.empty();
    c_.Open(opt.day.empty() ? Today() : opt.day);
    MarkLive();
    view_ = new CockpitView(root, "", opt.tab);
    top->Add(view_, 1, wxEXPAND | wxLEFT | wxRIGHT, 4);
    root->SetSizer(top);
    status_ = CreateStatusBar();

    Redraw();
    Tick();
    timer_.Bind(wxEVT_TIMER, &CockpitFrame::OnTimer, this);
    timer_.Start(1000);
    OpenSize(this, wxSize(1700, 1000));
  }

  bool Snapshot(const std::string &path) {
    int w = std::max(1400, GetClientSize().GetWidth());
    wxBitmap bmp(w, MONEY_HEIGHT + HEADER_HEIGHT);
    {
      wxMemoryDC mdc(bmp);
      wxGCDC dc(mdc);
      DrawMoney(dc, wxSize(w, MONEY_HEIGHT), c_);
      dc.SetDeviceOrigin(0, MONEY_HEIGHT);
      DrawHeader(dc, wxSize(w, HEADER_HEIGHT), c_);
    }
    return bmp.ConvertToImage().SaveFile(wxString::FromUTF8(path), wxBITMAP_TYPE_PNG);
  }

private:
  // Runs the journal exporter (read only) for the shown day and core; says where the file is, offers its folder
  void Export(wxButton *button) {
    std::string script = DefaultOsaHome() + "/automate/osa_journal_export.sh";
    if(access(script.c_str(), X_OK) != 0) {
      Tell(this, "Export journal", wxString::FromUTF8("The exporter is not installed yet:\n" + script), MsgKind::warning);
      return;
    }
    button->Disable();
    button->SetLabel("Exporting...");
    std::string day = c_.day, core = c_.core.name;
    runner_.Run({ "bash", script, "--day", day, "--core", core }, "",
                [this, button, day, core](int rc, const std::string &out, const std::string &err) {
      button->SetLabel("Export journal...");
      button->Enable();
      if(rc == 2) { Tell(this, "Export journal", wxString::FromUTF8("No journal data for " + day + ", core " + core + ".")); return; }
      std::string path;
      size_t at = out.rfind("OUTPUT ");
      if(at != std::string::npos) {
        path = out.substr(at + 7);
        while(!path.empty() && (path.back() == '\n' || path.back() == '\r' || path.back() == ' ')) path.pop_back();
      }
      if(rc != 0 || path.empty()) {
        Tell(this, "Export journal", wxString::FromUTF8("The export failed (exit " + std::to_string(rc) + "):\n" +
                                                        err.substr(err.size() > 1500 ? err.size() - 1500 : 0)), MsgKind::error);
        return;
      }
      std::string dir = path.substr(0, path.find_last_of('/'));
      if(Ask(this, "Export journal", wxString::FromUTF8("Written:\n" + path + "\n\nImport it in Google Docs with File > Open > Upload."),
             "Open folder", "Close", MsgKind::info))
        wxLaunchDefaultApplication(wxString::FromUTF8(dir));
    });
  }

  void MarkLive() {
    Table::live_names.clear();
    for(auto &a : c_.accounts) if(a->account.live) Table::live_names.insert(a->account.name);
  }

  void Tick() {                                   // every second: the clock and the sources' times
    time_t now = time(nullptr);
    struct tm lt;
    localtime_r(&now, &lt);
    char buf[64];
    strftime(buf, sizeof(buf), "%H:%M:%S ET  %a %m/%d", &lt);
    clock_->SetLabel(wxString::FromUTF8(std::string(buf) + "  " + SessionName(NowSeconds())));
    refresh_->SetLabel(wxString::FromUTF8(RefreshLine(c_, drawn_)));
    std::string alarm = ListAlarm(c_);
    if(alarm.empty() != !alarm_->IsShown() || (!alarm.empty() && alarm_->GetLabel().ToStdString() != alarm)) {
      alarm_->SetLabel(wxString::FromUTF8(alarm));
      alarm_->Show(!alarm.empty());
      Layout();
    }
    clock_->GetParent()->Layout();
  }

  void Redraw() {
    drawn_ = time(nullptr);
    view_->Fill(c_);
    std::string scored = c_.scorer.scorecard.is_object() ? JStr(c_.scorer.scorecard, "updated") : std::string("not run yet");
    std::string core = c_.core.production ? c_.core.name + " (production)" : c_.core.name + " (" + c_.core.run_mode + ")";
    SetTitle(wxString::FromUTF8("OSA cockpit - core " + core + " - " + c_.day));
    status_->SetStatusText(wxString::FromUTF8("core " + core + ", " + std::to_string(c_.accounts.size()) +
                                              " accounts, runners from " + c_.runner_source + ", rule scorecard " +
                                              scored + "   (read only)"));
    header_->Refresh();
    money_->Refresh();
  }

  void OnTimer(wxTimerEvent &) {
    Tick();
    if(following_today_ && c_.day != Today()) { c_.Open(Today()); Redraw(); return; }
    if(c_.Poll()) Redraw();
    else if(++idle_ % 15 == 0) { header_->Refresh(); money_->Refresh(); view_->Tick(); }   // ages move with the clock
  }

  Cockpit c_;
  CommandRunner runner_;
  bool following_today_ = true;
  wxPanel *header_, *money_ = nullptr;
  wxChoice *core_;
  wxStaticText *clock_, *refresh_, *alarm_;
  time_t drawn_ = 0;
  std::vector<CoreInfo> cores_;
  CockpitView *view_;
  wxStatusBar *status_;
  wxTimer timer_;
  int idle_ = 0;
};

// ----------------------------------------------------------- //
// Application
// ----------------------------------------------------------- //

static Options options;

class CockpitApp : public wxApp {
public:
  bool OnInit() override {
    wxInitAllImageHandlers();
    if(!options.core_given && options.snapshot.empty()) options.core = AskCore(options.main_root);
    CockpitFrame *frame = new CockpitFrame(options);
    frame->Show();
    if(!options.snapshot.empty()) {
      CallAfter([frame]() {
        bool ok = frame->Snapshot(options.snapshot);
        std::cerr << (ok ? "Snapshot written: " : "ERROR - Cannot write ") << options.snapshot << "\n";
        exit_code = ok ? 0 : 1;
        frame->Close(true);
      });
    }
    return true;
  }
  int OnExit() override { return exit_code; }
  static int exit_code;
};
int CockpitApp::exit_code = 0;

wxIMPLEMENT_APP_NO_MAIN(CockpitApp);

// Every section as text (no window): the headless check
static void DumpRows(const char *title, const std::vector<std::string> &head, const Rows &r)
{
  printf("\n== %s (%zu)\n", title, r.rows.size());
  for(size_t i = 0; i < head.size(); i++) printf("%s%s", i ? " | " : "", head[i].c_str());
  printf("\n");
  for(const Row &row : r.rows) {
    for(size_t i = 0; i < row.size(); i++) printf("%s%s", i ? " | " : "", row[i].c_str());
    printf("\n");
  }
}

static int Dump(const Options &opt)
{
  Cockpit c;
  c.opt = opt;
  c.Open(opt.day.empty() ? Today() : opt.day);
  printf("OSA cockpit %s  core %s%s  (%zu accounts, runners from %s, scorecard %s)\n", c.day.c_str(), c.core.name.c_str(), c.core.production ? " (production)" : "", c.accounts.size(),
         c.runner_source.c_str(), c.scorer.scorecard.is_object() ? JStr(c.scorer.scorecard, "updated").c_str() : "not run");
  printf("Updated: %s\n", RefreshLine(c, time(nullptr)).c_str());
  if(!ListAlarm(c).empty()) printf("%s\n", ListAlarm(c).c_str());
  for(auto &a : c.accounts) {
    double to_date = 0;
    int w = 0, l = 0;
    for(const JournalTrade &t : a->All()) { to_date += t.net; if(t.result == "Win") w++; else if(t.result == "Loss") l++; }
    printf("  %-22s day %s: today %s (closed %s, open %s), to date %s, %dW %dL, %d held, %d working, cycle %s ago%s\n",
           a->account.label.c_str(), a->src.day.c_str(), Money(a->day.Realized() + a->day.Unrealized(), true).c_str(),
           Money(a->day.Realized(), true).c_str(), Money(a->day.Unrealized(), true).c_str(), Money(to_date, true).c_str(),
           w, l, a->day.Held(), a->day.Working(), Age(a->LastCycleAge()).c_str(),
           a->day.kill_secs >= 0 ? (" KILLED: " + a->day.kill_reason).c_str() : "");
  }
  std::vector<JournalTrade> all = c.AllTrades();
  DumpRows("Positions now", {"Account", "Ticker", "Model", "Shares", "Avg", "Last", "P&L", "%", "Stop", "T1", "Exits", "Held"}, PositionRows(c));
  DumpRows("Doing now", {"Account", "Ticker", "State", "At", "What"}, DoingRows(c));
  DumpRows("Buys & sells", {"Day", "Time", "Account", "Ticker", "Side", "Shares", "Price", "Value", "What", "P&L", "Entry type", "Model", "Order"}, FillRows(c));
  DumpRows("Gainers now", {"Ticker", "Change", "Price", "$ volume", "Spread", "Exch", "Passed", "Our trader", "Company"}, GainerRows(c));
  DumpRows("Hot news", {"News", "Ticker", "Rating", "Score", "Rule", "Check", "Price", "Our trader", "Title"}, HotRows(c));
  DumpRows("Runners", {"Ticker", "Listed", "Score", "Gain", "Last", "Upside", "In it?", "Why not", "Reasons", "News", "First"}, RunnerRows(c));
  DumpRows("Round trips", {"Day", "Account", "Ticker", "Entry type", "Model", "Result", "Net", "Net %", "Shares", "Avg buy", "Avg sell", "Exits", "Cause", "Opened", "Closed"}, TradeRows(all));
  DumpRows("Entry types", {"Account", "Entry type", "Trades", "Wins", "Losses", "Open", "Win rate", "Today", "Net", "Per trade", "Green days", "Last days"}, EntryTypeRows(c, all));
  DumpRows("Models", {"Model", "Account", "Trades", "Wins", "Losses", "Open", "Win rate", "Net", "Today", "Avg win", "Avg loss", "Best", "Worst", "Days"}, ModelRows(c, all));
  DumpRows("Model days", {"Model", "Days", "Green", "Red", "Net", "Today", "To date", "Last days"}, ModelDayRows(c, all));
  DumpRows("Winners & losers", {"", "Day", "Account", "Ticker", "Model", "Net", "Net %", "Cause"}, WinnerLoserRows(all));
  DumpRows("Missed picks", {"Day", "Session", "Rank", "Ticker", "Outcome", "%", "$", "Why"}, MissedRows(c));
  DumpRows("Rule scorecard", {"Rule", "Kind", "Refused", "Saved", "Cost", "Flat", "Right", "Avg best", "Avg last", "Today r/s/c", "Misses"}, ScorecardRows(c));
  DumpRows("Refusals today", {"Time", "Account", "Ticker", "Rule", "x", "Price", "Best", "Worst", "Last", "Trade", "Verdict", "Reason"}, RefusalRows(c));
  DumpRows("Working orders", {"Account", "Ticker", "Leg", "Side", "Type", "Qty", "Price", "Purpose", "Status", "Placed", "Age", "Note"}, WorkingRows(c));
  DumpRows("Event feed", {"Time", "Account", "Event", "Ticker", "Detail"}, FeedRows(c, 40));
  DumpRows("Days", {"Day", "Account", "Trades", "Wins", "Losses", "Win rate", "Net", "Cumulative"}, DayRows(all));
  return 0;
}

static void Usage()
{
  std::cout << ProgramDescription << " version " << VersionString << "\n"
            << "Usage: osa_cockpit [args]\n"
            << "  --data=DIR         OSA data root (default $OSA_DATA or ~/osa_data)\n"
            << "  --var=DIR          OSA var root (default $OSAvar or <data>/var): the object database and the journal\n"
            << "  --day=YYYY-MM-DD   day to show (default: today, following the date)\n"
            << "  --tab=N            the tab shown first: 0 buys & sells, 1 gainers, 2 hot news, 3 runners, 4 round trips, 5 entry types .. 13 days\n"
            << "  --core=NAME        the SIP model core to monitor (default: asked at the start, production preselected;\n"
            << "                     production = live, paper and the night trader)\n"
            << "  --export           open the window and export the shown day's journal (the Export journal button)\n"
            << "  --dump             print every section as text and exit (no window)\n"
            << "  --snapshot=FILE    write the account cards to a PNG file and exit\n"
            << "  --help, --version\n";
}

int main(int argc, char **argv)
{
  for(int i = 1; i < argc; i++) {
    std::string a = argv[i], v;
    size_t eq = a.find('=');
    if(eq != std::string::npos) { v = a.substr(eq + 1); a.erase(eq); }
    if(a == "--help" || a == "-?") { Usage(); return 0; }
    else if(a == "--version") { std::cout << ProgramDescription << " version " << VersionString << "\n"; return 0; }
    else if(a == "--data") options.main_root = v;
    else if(a == "--var") options.var_root = v;
    else if(a == "--day") options.day = v;
    else if(a == "--snapshot") options.snapshot = v;
    else if(a == "--dump") options.dump = true;
    else if(a == "--tab") options.tab = atoi(v.c_str());
    else if(a == "--export") options.export_now = true;
    else if(a == "--core") { options.core = v; options.core_given = true; }
    else { std::cerr << "ERROR - Unknown argument " << argv[i] << "\n"; Usage(); return 1; }
  }
  if(options.dump) return Dump(options);
  return wxEntry(argc, argv);
}
// ----------------------------------------------------------- //
// ------------------------------- //
// --------- End of File --------- //
// ------------------------------- //
