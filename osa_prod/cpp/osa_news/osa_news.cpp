// ------------------------------- //
// -------- Start of File -------- //
// ------------------------------- //
// ----------------------------------------------------------- //
// C++ Source Code File
// C++ Compiler Used: GNU
// Produced By: DataReel Software Development Team
// File Creation Date: 10/31/2026
// Date Last Modified: 10/31/2026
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

osa_news: live view of the OSA news database (python/osa_news).

Tails the day's news file ($OSA_DATA/db/news/store/YYYY-MM-DD/news.jsonl, before the migration news/store, append only; the last line of an
item id is the item) and the news hot list (news/hot/hot_list.json) every second, read only, and shows:
  - every item of the day, newest first, coloured by its rating (explode, up_lot, up_little, down_little,
    down_lot, dumped); hot list items in bold with their instant check's verdict
  - filters: rating, source (news API), session (pre-market, day, after hours, overnight), ticker, hot only
  - the selected item: title, time, symbols, publisher, sources, rating and its rule, summary, link, and for
    a hot item its check (verdict, rating after the check, points and reasons, the quote)
  - the news manager's state and the runner detector's runners in the status bar
Double-click (or Enter on) an item to open the manual order window (cpp/bin/osa_manual_trade, else the Tk one)
with its ticker on Buy; the Buy long and Sell short buttons and the right-click menu do the same for the selected
item (an item about several tickers asks which). The order window only starts filled in: it has its own checks
and confirmation, and osa_news never places an order. The article opens from the right-click menu or its link in
the detail pane. The view never changes anything.
Tabs (11/13/2026): Items (the above), and three views of the news object database (cpp/bin/osa_news_db, read only
through osa_news_db/news_lookup.h; internal, so headlines are shown):
  - Stories: the day's market stories, newest first: first / last item, ticker, best rating, items, headline, the
    reaction's 5m / 30m / 60m / close moves from the bar store ("no bars", "..." = not read yet), links; the ticker
    box filters it
  - World: the day's world events: category, impact, items, headline, entities, SPY's 5m / session / next-day moves
  - Calendar: the day's scheduled releases, meetings and earnings: time, consensus, prior, actual, surprise, status,
    and the stories / events linked to each
  The selected row's narrative, items and reaction are below it, its links beside them: double-click a link to go to
  that story, event or calendar entry (another day's: that day is opened). The tab reloads every 30 s on today.
The list is virtual: a poll that brings nothing new touches no row (the manager's state file and the
writer's heartbeat only change the status bar), and new items are inserted without refilling the list,
keeping the selection and the scroll position.

  osa_news [--data=DIR] [--day=YYYY-MM-DD] [--rating=R] [--source=API] [--ticker=SYM] [--hot]
           [--tab=items|stories|world|calendar] [--select=N]
           [--snapshot=FILE.png] [--dump] [--count-for=SECS] [--test-trade=ROW:long|short]
*/
// ----------------------------------------------------------- //
#include <wx/wx.h>
#include <wx/dcbuffer.h>
#include <wx/dcgraph.h>
#include <wx/dir.h>
#include <wx/choicdlg.h>
#include <wx/filename.h>
#include <wx/listctrl.h>
#include <wx/notebook.h>
#include <wx/stdpaths.h>
#include <wx/splitter.h>
#include <wx/utils.h>

#include <stdio.h>
#include <stdlib.h>
#include <sys/stat.h>
#include <time.h>

#include <algorithm>
#include <filesystem>
#include <fstream>
#include <functional>
#include <iostream>
#include <map>
#include <set>
#include <sstream>
#include <string>
#include <vector>

#include "osa_db_paths.h"
#include "osa_db_reader.h"
#include "osa_hot_delta.h"
#include "news_lookup.h"
#include "tech_check.h"
#include "trader_control.h"
#include "trader_model.h"
#include "view_common.h"
#include "legal_notices.h"

using namespace osamon;

const char *VersionString = "0.16";
const char *ProgramDescription = "OSA monitor: news";

static const char *RATINGS[6] = { "explode", "up_lot", "up_little", "down_little", "down_lot", "dumped" };
static const char *SESSIONS[4] = { "Pre-market", "Day", "After hours", "Overnight" };

struct Options {
  std::string root = DefaultDataRoot();
  std::string day;            // empty: today (US Eastern), following the date
  std::string rating, source, session, ticker;
  bool hot_only = false;
  bool queued = false;        // the Queued view: the weekend / holiday queue instead of the day's items
  std::string snapshot;
  bool dump = false;
  int count_for = 0;          // > 0: count the list's updates and repaints for SECS seconds, print them, exit
  std::string test_trade;     // ROW:long|short: act on that row as a double-click / Sell short would, print, exit
  std::string tab;            // the page to start on: items (default), stories, world, calendar (and --dump's)
  int select = -1;            // with --tab: select that row (its detail and links shown)
};

// ----------------------------------------------------------- //
// The news model (no GUI)
// ----------------------------------------------------------- //

struct NewsItem {
  std::string id, time, title, summary, url, publisher, kind, rating, rule;
  std::vector<std::string> symbols, apis, tags, subjects;
  bool has_subjects = false;  // the item says which of its symbols it is about
  double conf = 0;
  int secs = -1;              // US Eastern clock seconds of the publication time
  std::string et_day;         // US Eastern day of the publication time
  json hot;                   // the hot list entry (null when not hot)
  // the Queued view (a hot list entry read while the market was closed): queued, fresh or dropped, when it is
  // rechecked (or was), its rating after the check and when it was seen
  std::string q_state, q_recheck, q_after, q_seen;
};

// UTC "YYYY-MM-DDTHH:MM:SSZ" -> US Eastern day and clock seconds (TZ is set to America/New_York at start)
static bool EasternTime(const std::string &iso, std::string &day, int &secs)
{
  struct tm t = {};
  if(iso.size() < 19 || sscanf(iso.c_str(), "%4d-%2d-%2dT%2d:%2d:%2d", &t.tm_year, &t.tm_mon, &t.tm_mday,
                               &t.tm_hour, &t.tm_min, &t.tm_sec) != 6) return false;
  t.tm_year -= 1900; t.tm_mon -= 1;
  time_t utc = timegm(&t);
  struct tm l;
  localtime_r(&utc, &l);
  char buf[16];
  strftime(buf, sizeof(buf), "%Y-%m-%d", &l);
  day = buf;
  secs = l.tm_hour * 3600 + l.tm_min * 60 + l.tm_sec;
  return true;
}

static std::string SessionOf(int secs)
{
  if(secs < 0) return "";
  if(secs >= 4 * 3600 && secs < 9 * 3600 + 1800) return SESSIONS[0];
  if(secs >= 9 * 3600 + 1800 && secs < 16 * 3600) return SESSIONS[1];
  if(secs >= 16 * 3600 && secs < 20 * 3600) return SESSIONS[2];
  return SESSIONS[3];
}

static std::vector<std::string> StrList(const json &j, const char *key)
{
  std::vector<std::string> out;
  auto it = j.find(key);
  if(it != j.end() && it->is_array())
    for(const json &v : *it) if(v.is_string()) out.push_back(v.get<std::string>());
  return out;
}

static std::string Join(const std::vector<std::string> &v, const char *sep)
{
  std::string out;
  for(const std::string &s : v) out += (out.empty() ? "" : sep) + s;
  return out;
}

static NewsItem ItemFrom(const json &j)
{
  NewsItem n;
  n.id = JStr(j, "id"); n.time = JStr(j, "time"); n.title = JStr(j, "title"); n.summary = JStr(j, "summary");
  n.url = JStr(j, "url"); n.publisher = JStr(j, "publisher"); n.kind = JStr(j, "kind");
  n.rating = JStr(j, "rating"); n.rule = JStr(j, "rating_rule"); n.conf = JNum(j, "rating_conf");
  n.symbols = StrList(j, "symbols"); n.apis = StrList(j, "apis"); n.tags = StrList(j, "tags");
  n.has_subjects = j.contains("subjects") && j["subjects"].is_array();
  n.subjects = StrList(j, "subjects");
  EasternTime(n.time, n.et_day, n.secs);
  return n;
}

static std::string NewsRoot(const std::string &root) { return root + "/news"; }
// The news store: <root>/db/news/store, else the old <root>/news/store until the migration copied it
// (install 2026-11-02n, osa_db_paths.h; Python: osa_news.paths.store_root).
static std::string StoreRoot(const std::string &root)
{
  return osadb::Pick(root + "/db/news/store", NewsRoot(root) + "/store");   // the data root given, as news_tree
}

static std::string VarDir(const std::string &root)
{
  const char *var = getenv("OSAvar");
  return var && *var ? std::string(var) : root + "/var";
}

// ---- the weekend / holiday queue (python/osa_news hot.py requeue, manager.py open_queue) ----

// UTC ISO time -> seconds since the epoch (-1 when not a time)
static time_t IsoTime(const std::string &iso)
{
  struct tm t = {};
  if(iso.size() < 19 || sscanf(iso.c_str(), "%4d-%2d-%2dT%2d:%2d:%2d", &t.tm_year, &t.tm_mon, &t.tm_mday,
                               &t.tm_hour, &t.tm_min, &t.tm_sec) != 6) return -1;
  t.tm_year -= 1900; t.tm_mon -= 1;
  return timegm(&t);
}

static std::string EasternFmt(time_t t, const char *fmt)
{
  struct tm l;
  localtime_r(&t, &l);
  char buf[40];
  strftime(buf, sizeof(buf), fmt, &l);
  return buf;
}

// The market holidays the news manager knows: its own and the SIP manager's
static std::set<std::string> Holidays(const std::string &root)
{
  std::set<std::string> out;
  // $OSAetc/<manager>/config.json (install 2026-11-02n), else the old one in $OSAvar/<manager>
  const char *etc_env = getenv("OSAetc");
  std::string etc = etc_env && *etc_env ? std::string(etc_env) : root + "/etc";
  for(const char *f : { "/osa_sip_manager/config.json", "/osa_news_manager/config.json" }) {
    std::error_code ec;
    std::string path = std::filesystem::exists(etc + f, ec) ? etc + f : VarDir(root) + f;
    std::ifstream in(path);
    if(!in) continue;
    try {
      json j = json::parse(in);
      if(j.contains("holidays") && j["holidays"].is_array())
        for(const json &d : j["holidays"]) if(d.is_string()) out.insert(d.get<std::string>());
    } catch(...) {}
  }
  return out;
}

static bool TradingDay(time_t t, const std::set<std::string> &holidays)
{
  struct tm l;
  localtime_r(&t, &l);
  return l.tm_wday >= 1 && l.tm_wday <= 5 && !holidays.count(EasternFmt(t, "%Y-%m-%d"));
}

// 4:00-20:00 US Eastern on a trading day (hot.market_hours / manager.in_fast_window)
static bool MarketHours(time_t t, const std::set<std::string> &holidays)
{
  struct tm l;
  localtime_r(&t, &l);
  return TradingDay(t, holidays) && l.tm_hour >= 4 && l.tm_hour < 20;
}

// The next queue open after now: the first trading day's 4:00 US Eastern still to come
static time_t NextOpen(time_t now, const std::set<std::string> &holidays)
{
  for(int d = 0; d < 15; d++) {
    time_t day = now + (time_t)d * 86400;
    struct tm l;
    localtime_r(&day, &l);
    l.tm_hour = 4; l.tm_min = 0; l.tm_sec = 0; l.tm_isdst = -1;
    time_t open = mktime(&l);
    if(open > now && TradingDay(open, holidays)) return open;
  }
  return -1;
}

static NewsItem QueueItem(const json &e, const std::string &state, const std::string &recheck)
{
  NewsItem n;
  n.id = JStr(e, "id"); n.title = JStr(e, "title"); n.url = JStr(e, "url"); n.publisher = JStr(e, "publisher");
  n.kind = JStr(e, "kind"); n.rating = JStr(e, "rating"); n.rule = JStr(e, "rule"); n.conf = JNum(e, "conf");
  n.time = JStr(e, "published");
  std::string sym = JStr(e, "symbol");
  n.symbols = { sym }; n.subjects = { sym }; n.has_subjects = true;
  n.apis = StrList(e, "apis"); n.tags = StrList(e, "tags");
  EasternTime(n.time, n.et_day, n.secs);
  n.hot = e;
  n.q_state = state; n.q_recheck = recheck;
  n.q_after = e.contains("rating_after") && e["rating_after"].is_string() ? e["rating_after"].get<std::string>() : "";
  time_t seen = IsoTime(JStr(e, "seen"));
  n.q_seen = seen < 0 ? "" : EasternFmt(seen, "%a %m/%d %H:%M");
  return n;
}

// The queue now: entries read while the market was closed in the last 7 days and not requeued yet (queued, with
// the open that rechecks them), and those requeued in the last day (fresh from the open, or dropped by the check)
static std::vector<NewsItem> QueueItems(const std::vector<json> &entries, time_t now, const std::set<std::string> &holidays)
{
  std::vector<NewsItem> out;
  time_t open = NextOpen(now, holidays);
  std::string at = open < 0 ? std::string("?") : EasternFmt(open, "%a %m/%d 04:00");
  for(const json &e : entries) {
    if(!e.is_object()) continue;
    time_t seen = IsoTime(JStr(e, "seen"));
    if(seen < 0) continue;
    std::string req = JStr(e, "requeued_at");
    if(req.empty()) {
      if(!MarketHours(seen, holidays) && seen >= now - 7 * 86400) out.push_back(QueueItem(e, "queued", "recheck " + at));
      continue;
    }
    time_t rq = IsoTime(req);
    std::string fresh = JStr(e, "fresh_at");
    if(JStr(e, "requeued_for") == "night") {    // the 20:00 refresh for the night session: the open's still to come
      if(seen >= now - 7 * 86400)
        out.push_back(QueueItem(e, fresh.empty() ? "dropped" : "night", (fresh.empty() ? "dropped at " +
                                EasternFmt(rq, "%a %H:%M") + ", " : "fresh tonight, ") + "recheck " + at));
      continue;
    }
    if(rq < 0 || rq < now - 86400) continue;
    time_t ft = IsoTime(fresh);
    if(!fresh.empty()) out.push_back(QueueItem(e, "fresh", "fresh from " + EasternFmt(ft, "%a %H:%M")));
    else out.push_back(QueueItem(e, "dropped", "dropped at " + EasternFmt(rq, "%a %H:%M")));
  }
  std::stable_sort(out.begin(), out.end(), [](const NewsItem &a, const NewsItem &b) {
    auto rank = [](const std::string &st) { return st == "night" ? 0 : st == "queued" ? 1 : st == "fresh" ? 2 : 3; };
    int ra = rank(a.q_state), rb = rank(b.q_state);
    if(ra != rb) return ra < rb;
    return JStr(a.hot, "seen") > JStr(b.hot, "seen");
  });
  return out;
}

static std::vector<std::string> QueueRow(const NewsItem &n)
{
  char conf[16];
  snprintf(conf, sizeof(conf), "conf %.2f", n.conf);
  std::string rating = n.rating + (n.q_after.empty() || n.q_after == n.rating ? "" : " -> " + n.q_after);
  return { n.q_seen.size() > 10 ? n.q_seen.substr(10) : n.q_seen, n.q_seen.substr(0, 9), Join(n.symbols, " "), rating,
           n.q_state, n.title, conf, Join(n.apis, "+"), n.q_recheck };
}
static std::string DayFile(const std::string &root, const std::string &day)
{
  return StoreRoot(root) + "/" + day + "/news.jsonl";
}

static std::string EasternToday()
{
  time_t now = time(nullptr);
  struct tm l;
  localtime_r(&now, &l);
  char buf[16];
  strftime(buf, sizeof(buf), "%Y-%m-%d", &l);
  return buf;
}

// The days the news object database has (realtime/<day>, the published db/realtime/<day>, archive/YYYY/MM/DD)
static std::vector<std::string> DbDays(const std::string &root)
{
  std::vector<std::string> out;
  std::error_code ec;
  for(auto &e : std::filesystem::directory_iterator(osadb::DbRoot(root) + "/realtime", ec)) {
    std::string d = e.path().filename().string();
    if(e.is_directory() && d.size() == 10 && d[4] == '-' && d[7] == '-') out.push_back(d);
  }
  ec.clear();
  std::string mon = VarDir(root) + "/osa_monitor";
  for(auto &e : std::filesystem::directory_iterator(mon + "/realtime", ec)) {
    std::string d = e.path().filename().string();
    if(e.is_directory() && d.size() == 10 && d[4] == '-' && d[7] == '-') out.push_back(d);
  }
  for(auto &y : std::filesystem::directory_iterator(mon + "/archive", ec))
    for(auto &m : std::filesystem::directory_iterator(y.path(), ec))
      for(auto &d : std::filesystem::directory_iterator(m.path(), ec))
        out.push_back(y.path().filename().string() + "-" + m.path().filename().string() + "-" +
                      d.path().filename().string());
  return out;
}

static std::vector<std::string> StoreDays(const std::string &root)
{
  std::vector<std::string> out = DbDays(root);
  wxDir dir;
  wxString store = wxString::FromUTF8(StoreRoot(root));
  if(wxDirExists(store) && dir.Open(store)) {
    wxString name;
    for(bool ok = dir.GetFirst(&name, wxEmptyString, wxDIR_DIRS); ok; ok = dir.GetNext(&name)) {
      std::string d = name.ToStdString();
      if(d.size() == 10 && d[4] == '-' && d[7] == '-') out.push_back(d);
    }
  }
  std::sort(out.rbegin(), out.rend());
  out.erase(std::unique(out.begin(), out.end()), out.end());
  return out;
}

// The day's items: from the OSA realtime object database (osa_ingest, DataReel 7) when the day has one and its
// writer is alive, else read on from the day file's last offset each poll (other writers only append)
struct NewsSource {
  std::string root, day, path;
  osadb::DayReader db;
  bool use_db = false;
  std::map<std::string, NewsItem> items;      // id -> the item (the last line of the id)
  std::map<std::string, json> hot;            // id -> the strongest hot list entry
  std::vector<json> hot_entries;              // every hot list entry, as written (the Queued view)
  std::set<std::string> holidays;
  std::streamoff offset = 0;
  time_t hot_mtime = 0, state_mtime = 0, runners_mtime = 0;
  json state, runners;
  // From the object database: the day's last snapshots (osa_ingest KIND_HOT_STATE / _NEWS_STATUS / _RUNNERS); a
  // day written before the snapshots existed has its hot list made from its hot events instead
  bool snap_hot = false, snap_state = false, snap_runners = false;
  json hot_cur;                               // 12/09: the hot list as of the last whole copy and the deltas after it
  bool hot_cur_ok = false;
  std::map<std::string, json> event_hot;      // id -> the entry made from the day's hot events
  std::vector<std::string> event_order;

  void Open(const std::string &r, const std::string &d) {
    root = r; day = d; path = DayFile(root, day);
    items.clear(); hot.clear(); hot_entries.clear(); offset = 0; hot_mtime = state_mtime = runners_mtime = 0;
    snap_hot = snap_state = snap_runners = false; event_hot.clear(); event_order.clear();
    hot_cur = json(); hot_cur_ok = false;
    holidays = Holidays(root);
    // personal 12/08: a 13 GB day (hot list snapshots) kept the window from opening for minutes; a day database over
    // 1 GB is left alone: the day file and the JSON files instead (the same items)
    long long bytes = 0;
    for(const std::string &dir : {VarDir(root) + "/osa_monitor/realtime", osadb::DbRoot(root) + "/realtime"}) {
      struct stat st;
      if(stat((dir + "/" + day + "/events.gxd").c_str(), &st) == 0) bytes = std::max(bytes, (long long)st.st_size);
    }
    use_db = bytes <= (1LL << 30) && db.Open(VarDir(root) + "/osa_monitor/realtime", day, osadb::DbRoot(root) + "/realtime");
    if(use_db) db.WaitIdle();                 // the first read whole, not empty because a batch was being written
    Poll();
  }

  // The database while its writer beats (or for a past day), else the day file
  bool DbAlive() const {
    if(!use_db) return false;
    if(day != EasternToday()) return true;
    return (int64_t)time(nullptr) * 1000000 - db.Heartbeat() < 10LL * 1000000;
  }

  std::string Mode() const {
    if(!use_db) return "day file and the JSON files (no object database for the day, its writer is down, or it is over 1 GB)";
    if(snap_hot) return "object database";
    return "object database (hot list from the day's hot events)";
  }

  // The hot list from a hot_list.json document (a snapshot or the file): true when it changed
  bool SetHot(const json &doc) {
    std::map<std::string, json> now;
    std::vector<json> all;
    if(doc.is_object() && doc.contains("items") && doc["items"].is_array()) {
      for(const json &e : doc["items"]) {
        all.push_back(e);
        std::string id = JStr(e, "id");
        if(!id.empty() && (!now.count(id) || (e.contains("check") && !e["check"].is_null()))) now[id] = e;
      }
    }
    if(now == hot && all == hot_entries) return false;      // rewritten with the same entries: nothing to show
    hot.swap(now);
    hot_entries.swap(all);
    return true;
  }

  // A hot event (events.jsonl line) into the day's event-made hot list
  void OnHotEvent(const json &e) {
    std::string key = JStr(e, "key"), id = key.substr(0, key.find(':')), ev = JStr(e, "event");
    if(id.empty()) return;
    if(!event_hot.count(id)) event_order.push_back(id);
    json &h = event_hot[id];
    if(ev == "hot") {
      for(auto it = e.begin(); it != e.end(); ++it) if(it.key() != "event") h[it.key()] = it.value();
      h["id"] = id;
    } else if(ev == "checked") {
      json c = json::object();
      for(auto it = e.begin(); it != e.end(); ++it) if(it.key() != "event" && it.key() != "key") c[it.key()] = it.value();
      h["check"] = c;
      if(e.contains("rating_after")) h["rating_after"] = e["rating_after"];
      if(!h.contains("symbol")) h["symbol"] = JStr(e, "symbol");
      h["id"] = id;
    } else if(ev == "requeued") {
      for(const char *k : {"requeued_for", "fresh_at", "requeued_at"}) if(e.contains(k)) h[k] = e[k];
      h["id"] = id;
    } else if(ev == "ordered") {
      h["ordered"] = JStr(e, "ordered");
      h["id"] = id;
    }
  }

  static time_t MTime(const std::string &p) {
    struct stat st;
    return stat(p.c_str(), &st) == 0 ? st.st_mtime : 0;
  }
  static bool ReadJson(const std::string &p, json &out) {
    std::ifstream f(p);
    if(!f) return false;
    try { out = json::parse(f); } catch(...) { return false; }
    return true;
  }

  enum { ITEMS = 1, HOT = 2, STATUS = 4 };   // what a poll changed

  // the parts that changed (0: nothing)
  int Poll() {
    int changed = 0;
    if(use_db && !DbAlive()) {                 // osa_ingest stopped: the day file and the JSON files (ids dedupe)
      use_db = false;
      db.Close();
      offset = 0;
      hot_mtime = state_mtime = runners_mtime = 0;
    }
    if(use_db) {
      bool events = false, hot_read = false;
      json state_doc, runners_doc;
      if(db.Poll([&](const osadb::RecordHeader &h, const std::string &line) {
        json j = json::parse(line, nullptr, false);
        if(j.is_discarded()) return;
        switch(h.kind) {
          case osadb::KIND_NEWS_ITEM: {
            NewsItem n = ItemFrom(j);
            if(!n.id.empty()) items[n.id] = n;
            changed |= ITEMS;
            break;
          }
          case osadb::KIND_HOT_ENTRY: case osadb::KIND_HOT_EVENT: OnHotEvent(j); events = true; break;
          case osadb::KIND_HOT_STATE: hot_cur = j; hot_cur_ok = hot_read = true; break;     // the last one read wins
          case osadb::KIND_HOT_DELTA:                                  // 12/09: only what changed, on the last whole copy
            if(hot_cur_ok && osahot::hot_apply(hot_cur, j)) hot_read = true;
            break;
          case osadb::KIND_NEWS_STATUS: state_doc = j; break;
          case osadb::KIND_RUNNERS: runners_doc = j; break;
          default: break;                                              // a kind this window doesn't know
        }
      }) > 0) {
        if(hot_read) { snap_hot = true; if(SetHot(hot_cur)) changed |= HOT; }
        else if(events && !snap_hot) {
          json doc = {{"items", json::array()}};
          for(auto it = event_order.rbegin(); it != event_order.rend(); ++it) doc["items"].push_back(event_hot[*it]);
          if(SetHot(doc)) changed |= HOT;
        }
        if(!state_doc.is_null()) { snap_state = true; state = state_doc; changed |= STATUS; }
        if(!runners_doc.is_null()) { snap_runners = true; runners = runners_doc; changed |= STATUS; }
      }
      return changed;                          // the database answers everything: no JSON file is read
    }
    std::ifstream f(use_db ? std::string() : path, std::ios::binary);
    if(f) {
      f.seekg(0, std::ios::end);
      std::streamoff size = f.tellg();
      if(size < offset) { items.clear(); offset = 0; }      // replaced (rebuilt by hand): read it again
      if(size > offset) {
        f.seekg(offset);
        std::string data((size_t)(size - offset), '\0');
        f.read(&data[0], (std::streamsize)data.size());
        size_t end = data.rfind('\n');
        if(end != std::string::npos) {                       // a torn last line is read once it is whole
          std::istringstream lines(data.substr(0, end + 1));
          std::string line;
          while(std::getline(lines, line)) {
            if(line.empty()) continue;
            try {
              NewsItem n = ItemFrom(json::parse(line));
              if(!n.id.empty()) items[n.id] = n;
            } catch(...) {}
          }
          offset += (std::streamoff)end + 1;
          changed |= ITEMS;
        }
      }
    }
    std::string hp = NewsRoot(root) + "/hot/hot_list.json";     // the fallback: no object database for the day
    time_t mt = MTime(hp);
    if(mt != hot_mtime) {
      hot_mtime = mt;
      json doc;
      ReadJson(hp, doc);
      if(SetHot(doc)) changed |= HOT;
    }
    for(auto &f2 : { std::make_pair(std::string("/../var/osa_news_manager/state.json"), &state_mtime),
                     std::make_pair(std::string("/hot/runners.json"), &runners_mtime) }) {
      std::string p = NewsRoot(root) + f2.first;
      time_t m = MTime(p);
      if(m != *f2.second) {
        *f2.second = m;
        ReadJson(p, f2.first.find("runners") != std::string::npos ? runners : state);
        changed |= STATUS;
      }
    }
    return changed;
  }
};

struct Filter {
  std::string rating, source, session, ticker;
  bool hot_only = false;
  bool Pass(const NewsItem &n, bool is_hot) const {
    if(hot_only && !is_hot) return false;
    if(!rating.empty() && n.rating != rating) return false;
    if(!source.empty() && std::find(n.apis.begin(), n.apis.end(), source) == n.apis.end()) return false;
    if(!session.empty() && SessionOf(n.secs) != session) return false;
    if(!ticker.empty()) {
      bool any = false;
      for(const std::string &s : n.symbols) if(s.compare(0, ticker.size(), ticker) == 0) any = true;
      if(!any) return false;
    }
    return true;
  }
};

// Items of the day that pass the filter, newest first
static std::vector<const NewsItem *> Visible(const NewsSource &src, const Filter &f)
{
  std::vector<const NewsItem *> out;
  for(const auto &kv : src.items) {
    const NewsItem &n = kv.second;
    if(n.et_day != src.day) continue;      // an item merged into this file keeps its day
    if(f.Pass(n, src.hot.count(n.id) > 0)) out.push_back(&n);
  }
  std::sort(out.begin(), out.end(), [](const NewsItem *a, const NewsItem *b) {
    return a->time != b->time ? a->time > b->time : a->id < b->id;
  });
  return out;
}

// The 5 minute volume after the news (the check's volume_after), 0 when not measured
static double VolumeAfter5(const json &c)
{
  auto va = c.find("volume_after");
  if(va == c.end() || !va->is_object() || !va->contains("5") || !(*va)["5"].is_object()) return 0;
  return JNum((*va)["5"], "ratio");
}

static std::string CheckText(const json &hot)
{
  if(hot.is_null() || !hot.contains("check") || hot["check"].is_null()) return hot.is_null() ? "" : "HOT (checking)";
  const json &c = hot["check"];
  std::string out = "HOT " + JStr(c, "verdict") + " -> " + JStr(c, "rating_after");
  std::string src = c.contains("quote") && c["quote"].is_object() ? JStr(c["quote"], "source") : "";
  if(!src.empty()) out += src == "alpaca_sip" ? "  sip" : "  " + src;
  double v5 = VolumeAfter5(c);
  if(v5 > 0) out += Fmt(" %.1fx", v5);
  if(c.value("provisional", false)) out += " P";
  return out;
}

// The check's data fields for the detail pane: bars source and lag, the volume after the news, provisional,
// the run probability, the options note and the Yahoo shadow
static std::string CheckFields(const json &e, const json &c)
{
  std::ostringstream t;
  const json q = c.contains("quote") && c["quote"].is_object() ? c["quote"] : json::object();
  std::string src = JStr(q, "source");
  if(!src.empty()) {
    t << "Bars: " << src;
    if(!JStr(q, "fallback").empty()) t << " (" << JStr(q, "fallback") << ")";
    if(c.contains("lag_sec") && c["lag_sec"].is_number()) t << ", " << Fmt("%.0f", c["lag_sec"].get<double>()) << " s behind";
    t << "\n";
  }
  auto va = c.find("volume_after");
  if(va != c.end() && va->is_object() && !va->empty()) {
    t << "Volume after the news:";
    for(const char *m : {"1", "5", "15", "30"})
      if(va->contains(m) && (*va)[m].is_object())
        t << "  " << m << " min " << Fmt("%.1fx", JNum((*va)[m], "ratio"))
          << ((*va)[m].contains("move") && (*va)[m]["move"].is_number() ? Fmt(" (%+.1f%%)", 100 * (*va)[m]["move"].get<double>()) : "");
    t << "\n";
  }
  if(c.value("provisional", false))
    t << "Provisional: " << JStr(c, "provisional_why")
      << (JStr(e, "real_rating").empty() ? "" : "; the last real check said " + JStr(e, "real_rating")) << "\n";
  if(e.contains("run_prob") && e["run_prob"].is_number())
    t << "Run probability: " << Fmt("%.0f%%", 100 * e["run_prob"].get<double>()) << "\n";
  auto o = c.find("options");
  if(o != c.end() && o->is_object() && o->contains("call_volume") && (*o)["call_volume"].is_number()) {
    t << "Options (" << JStr(*o, "source") << "): calls " << Fmt("%.0f", JNum(*o, "call_volume")) << ", puts "
      << Fmt("%.0f", JNum(*o, "put_volume"));
    if((*o).contains("call_put_ratio") && (*o)["call_put_ratio"].is_number()) t << ", ratio " << Fmt("%.2f", JNum(*o, "call_put_ratio"));
    t << ", near calls " << Fmt("%.0f", JNum(*o, "ntm_short_calls"));
    if((*o).contains("jump") && (*o)["jump"].is_number()) t << ", jump " << Fmt("%+.0f", JNum(*o, "jump"));
    t << "\n";
  }
  auto sh = c.find("shadow");
  if(sh != c.end() && sh->is_object()) {
    t << "Yahoo shadow:";
    if(!JStr(*sh, "error").empty()) t << " " << JStr(*sh, "error");
    if(sh->contains("lag_sec") && (*sh)["lag_sec"].is_number()) t << " " << Fmt("%.0f", JNum(*sh, "lag_sec")) << " s behind";
    double s5 = VolumeAfter5(*sh);
    if(s5 > 0) t << ", 5 min " << Fmt("%.1fx", s5);
    t << "\n";
  }
  return t.str();
}

static std::vector<std::string> ItemRow(const NewsItem &n, const json &hot)
{
  return { ClockText(n.secs, false), SessionOf(n.secs), Join(n.symbols, " "), n.rating, n.kind, n.title,
           n.publisher, Join(n.apis, "+"), CheckText(hot) };
}

// The tickers an order for this item could be for: the ones it is about (its subjects), else every symbol
static std::vector<std::string> TradeTickers(const NewsItem &n)
{
  std::vector<std::string> out;
  for(const std::string &s : n.has_subjects && !n.subjects.empty() ? n.subjects : n.symbols)
    if(!s.empty() && std::find(out.begin(), out.end(), s) == out.end()) out.push_back(s);
  return out;
}

static bool IsFile(const std::string &p) { return !p.empty() && wxFileName::FileExists(wxString::FromUTF8(p)); }

// The manual order window's command line: cpp/bin/osa_manual_trade next to this program (or
// $OSA_NEWS_MANUAL_TRADE). osa_prod has no Tk fallback (osa_public keeps the Tk window).
// It only fills the form in (--ticker, --side); empty when it is not there.
static std::vector<std::string> ManualTradeArgv(const std::string &exe_dir, const std::string &osa_home,
                                                const std::string &data_root, bool default_root,
                                                const std::string &ticker, const std::string &side)
{
  const char *env = getenv("OSA_NEWS_MANUAL_TRADE");
#ifdef _WIN32
  std::string cpp = env && *env ? env : exe_dir + "\\osa_manual_trade.exe";
#else
  std::string cpp = env && *env ? env : exe_dir + "/osa_manual_trade";
#endif
  if(IsFile(cpp)) {
    std::vector<std::string> argv = { cpp, "--ticker=" + ticker, "--side=" + side };
    if(!default_root) argv.push_back("--data=" + data_root);
    return argv;
  }
  (void)osa_home;   // osa_prod has no Tk window (osa_public's osa_manual_trade_gui.sh): the C++ window only
  return {};
}

// ----------------------------------------------------------- //
// Window
// ----------------------------------------------------------- //

// One shown row: what the list draws for it
// ----------------------------------------------------------- //
// The news object database's day views (no GUI): the Stories, World and Calendar tabs and --dump --tab=. Read
// only, through news_lookup.h (the writer's working copy $OSAvar/osa_news_db/oodb, then the published copy
// $OSAdb/news/oodb). Internal: headlines are shown (the GUIs never go on a public page).
// ----------------------------------------------------------- //
struct TabRow {
  std::string id;                       // the story's / event's / entry's event id
  std::vector<std::string> cells;
  std::string rating;                   // the row's colour (a rating, an impact, a calendar status)
  std::string detail;                   // the detail pane's text
  std::vector<std::pair<std::string, std::string>> links;   // (label, target event id), the links pane
};

static std::vector<std::string> NewsDbRoots(const std::string &data_root)
{
  const char *v = getenv("OSAvar"), *d = getenv("OSAdb");
  std::string var = v && *v ? v : data_root + "/var", db = d && *d ? d : data_root + "/db";
  return { var + "/osa_news_db/oodb", db + "/news/oodb" };
}

static std::string EtClock(int64_t us)
{
  if(!us) return "";
  time_t t = (time_t)(us / 1000000);
  struct tm l;
  localtime_r(&t, &l);
  char b[16];
  strftime(b, sizeof(b), "%H:%M", &l);
  return b;
}

static std::string MoveCell(const std::vector<double> &moves, const std::string &fill, size_t k)
{
  char f = k < fill.size() ? fill[k] : '.';
  if(f == 'n' || (f == 'y' && (k >= moves.size() || moves[k] != moves[k]))) return "no bars";
  if(f != 'y') return "...";
  char b[24];
  snprintf(b, sizeof(b), "%+.2f%%", moves[k]);
  return b;
}

static std::string Num(double v, const std::string &unit = "")
{
  if(v != v) return "";
  char b[32];
  snprintf(b, sizeof(b), "%.4g", v);
  return std::string(b) + (unit == "%" ? "%" : "");
}

static std::string JoinMax(const std::vector<std::string> &v, size_t max, const std::string &sep = ", ")
{
  std::string s;
  for(size_t i = 0; i < v.size() && i < max; i++) s += (i ? sep : "") + v[i];
  if(v.size() > max) s += sep + "+" + std::to_string(v.size() - max);
  return s;
}

// What a link's relation means, in words
static std::string RelationWords(const std::string &r)
{
  if(r == "world_event") return "world event";
  if(r == "market_story") return "market story";
  if(r == "follows" || r == "follows_event") return "follows";
  if(r == "result_of") return "result of";
  if(r == "calendar") return "calendar";
  return r;
}

static void StoryDetail(const newsdb::DayStory &d, TabRow &row)
{
  std::string t = d.hit.title + "\n\n" + d.hit.summary + "\n";
  if(!d.merged_into.empty()) t += "Joined the story " + d.merged_into + "\n";
  if(!d.follows.empty()) t += "Follows " + d.follows + "\n";
  if(!d.entities.empty()) t += "Entities: " + JoinMax(d.entities, 20) + "\n";
  if(!d.reaction.empty()) t += "\nReaction: " + d.reaction + "\n";
  t += "\nItems (" + std::to_string(d.hit.items) + "):\n";
  for(const std::string &x : d.item_titles) t += "  " + x + "\n";
  if((size_t)d.hit.items > d.item_titles.size()) t += "  ...\n";
  row.detail = t;
  if(!d.follows.empty()) row.links.push_back({ "follows  " + d.follows, d.follows });
  if(!d.merged_into.empty()) row.links.push_back({ "joined  " + d.merged_into, d.merged_into });
  for(const newsdb::LinkHit &l : d.links)
    if(!(l.relation == "follows" || l.relation == "follows_event") || l.target != d.follows)
      row.links.push_back({ RelationWords(l.relation) + "  " + l.target, l.target });
}

static std::vector<TabRow> StoryRows(const std::vector<newsdb::DayStory> &stories, const std::string &ticker)
{
  std::vector<TabRow> out;
  for(const newsdb::DayStory &d : stories) {
    if(!d.merged_into.empty()) continue;                     // a story that joined another: shown under it
    if(!ticker.empty() && d.hit.symbol.compare(0, ticker.size(), ticker) != 0) continue;
    TabRow r;
    r.id = d.hit.event_id; r.rating = d.hit.rating;
    r.cells = { EtClock(d.hit.first_us), EtClock(d.hit.last_us), d.hit.symbol, d.hit.rating, std::to_string(d.hit.items),
                d.hit.title };
    for(size_t k = 0; k < 4; k++) r.cells.push_back(MoveCell(d.moves, d.fill, k));
    StoryDetail(d, r);
    r.cells.push_back(std::to_string(r.links.size()));
    out.push_back(std::move(r));
  }
  std::reverse(out.begin(), out.end());                      // newest first, like the items
  return out;
}

static std::vector<TabRow> WorldRows(const std::vector<newsdb::DayStory> &events, const std::string &category)
{
  std::vector<TabRow> out;
  for(const newsdb::DayStory &d : events) {
    if(!d.merged_into.empty()) continue;
    if(!category.empty() && d.hit.category != category) continue;
    TabRow r;
    r.id = d.hit.event_id;
    r.rating = d.hit.rating == "high" ? "up_lot" : d.hit.rating == "medium" ? "up_little" : "";
    size_t session = 3;                                       // SPY's windows: 5m 30m 60m session next_day
    r.cells = { EtClock(d.hit.first_us), EtClock(d.hit.last_us), d.hit.category, d.hit.rating,
                std::to_string(d.hit.items), d.hit.title, JoinMax(d.entities, 4), MoveCell(d.moves, d.fill, 0),
                MoveCell(d.moves, d.fill, session), MoveCell(d.moves, d.fill, 4) };
    StoryDetail(d, r);
    r.cells.push_back(std::to_string(r.links.size()));
    out.push_back(std::move(r));
  }
  std::reverse(out.begin(), out.end());
  return out;
}

static std::vector<TabRow> CalendarRows(const std::vector<newsdb::CalendarEntry> &entries,
                                        const std::vector<newsdb::DayStory> &stories,
                                        const std::vector<newsdb::DayStory> &events)
{
  std::map<std::string, std::vector<std::pair<std::string, std::string>>> linked;   // entry id -> (label, story id)
  for(const auto *v : { &stories, &events })
    for(const newsdb::DayStory &d : *v)
      for(const newsdb::LinkHit &l : d.links)
        if(l.target.find(":calendar:") != std::string::npos)
          linked[l.target].push_back({ RelationWords(l.relation) + "  " + (d.world ? d.hit.category + ": " :
                                       d.hit.symbol + ": ") + d.hit.title, d.hit.event_id });
  std::vector<TabRow> out;
  for(const newsdb::CalendarEntry &e : entries) {
    TabRow r;
    r.id = e.event_id;
    r.rating = e.status == "released" ? "up_little" : e.status == "postponed" || e.status == "cancelled" ? "down_lot" : "";
    std::string what = e.kind == "earnings" ? e.symbol : e.agency;
    std::string kind = e.kind == "macro_release" ? "macro" : e.kind == "central_bank" ? "central bank" : e.kind;
    std::string surprise = e.surprise == e.surprise ? Num(e.surprise) : "";
    r.cells = { e.time_et.empty() ? "--" : e.time_et, kind, e.name, what, e.importance, e.status,
                Num(e.consensus, e.unit), Num(e.prior, e.unit), Num(e.actual, e.unit), surprise };
    auto it = linked.find(e.event_id);
    if(it != linked.end()) r.links = it->second;
    r.cells.push_back(std::to_string(r.links.size()));
    std::string t = e.narrative + "\n";
    if(!e.period.empty()) t += "Period: " + e.period + "\n";
    t += "Sources: " + JoinMax(e.sources, 10) + "\n";
    if(!e.cross_checked.empty()) t += "Cross-checked against " + e.cross_checked + "\n";
    if(!e.revisions.empty()) { t += "\nRevisions:\n"; for(const std::string &x : e.revisions) t += "  " + x + "\n"; }
    if(!r.links.empty()) { t += "\nNews about it:\n"; for(auto &l : r.links) t += "  " + l.first + "\n"; }
    r.detail = t;
    out.push_back(std::move(r));
  }
  return out;
}

static const std::vector<std::pair<const char *, int>> &TabColumns(const std::string &tab)
{
  static const std::vector<std::pair<const char *, int>> stories = {
    { "First ET", 65 }, { "Last ET", 65 }, { "Ticker", 80 }, { "Rating", 90 }, { "Items", 50 }, { "Headline", 560 },
    { "5m", 70 }, { "30m", 70 }, { "60m", 70 }, { "Close", 70 }, { "Links", 50 } };
  static const std::vector<std::pair<const char *, int>> world = {
    { "First ET", 65 }, { "Last ET", 65 }, { "Category", 85 }, { "Impact", 65 }, { "Items", 50 }, { "Headline", 520 },
    { "Entities", 200 }, { "SPY 5m", 70 }, { "SPY session", 85 }, { "SPY next day", 90 }, { "Links", 50 } };
  static const std::vector<std::pair<const char *, int>> calendar = {
    { "Time ET", 65 }, { "Kind", 95 }, { "Name", 330 }, { "Agency / symbol", 120 }, { "Importance", 85 },
    { "Status", 90 }, { "Consensus", 85 }, { "Prior", 75 }, { "Actual", 75 }, { "Surprise", 75 }, { "News", 50 } };
  return tab == "world" ? world : tab == "calendar" ? calendar : stories;
}

// The rows of one tab for a day (ticker: the Stories tab's filter, category: the World tab's)
static std::vector<TabRow> TabRows(const std::string &data_root, const std::string &day, const std::string &tab,
                                   const std::string &ticker = "", const std::string &category = "")
{
  std::vector<std::string> roots = NewsDbRoots(data_root);
  std::vector<newsdb::DayStory> stories = newsdb::day_stories(roots, day, false), events = newsdb::day_stories(roots, day, true);
  std::vector<newsdb::CalendarEntry> entries = newsdb::calendar_day(roots, day);
  std::vector<TabRow> rows = tab == "stories" ? StoryRows(stories, ticker) : tab == "world" ? WorldRows(events, category)
                                                                       : CalendarRows(entries, stories, events);
  // the links pane in words: a target of the same day by its ticker / category and headline (another day's: its id)
  std::map<std::string, std::string> what;
  for(const newsdb::DayStory &d : stories) what[d.hit.event_id] = d.hit.symbol + ": " + d.hit.title;
  for(const newsdb::DayStory &d : events) what[d.hit.event_id] = d.hit.category + ": " + d.hit.title;
  for(const newsdb::CalendarEntry &e : entries) what[e.event_id] = "calendar " + (e.time_et.empty() ? "" : e.time_et + " ") + e.name;
  for(TabRow &r : rows)
    for(auto &l : r.links) {
      auto it = what.find(l.second);
      if(it == what.end()) continue;
      size_t sp = l.first.find("  ");
      std::string rel = sp == std::string::npos ? l.first : l.first.substr(0, sp);
      if(tab != "calendar") l.first = rel + "  " + it->second;
    }
  return rows;
}

struct Row {
  std::string id;
  std::vector<std::string> cells;
  std::string rating;
  bool hot = false;
  bool operator==(const Row &o) const { return id == o.id && hot == o.hot && rating == o.rating && cells == o.cells; }
  bool operator!=(const Row &o) const { return !(*this == o); }
};

static wxColour RatingColour(const std::string &r)
{
  if(r == "explode") return pal.up.ChangeLightness(115);
  if(r == "up_lot") return pal.up;
  if(r == "up_little") return pal.text2;
  if(r == "down_little") return pal.warn;
  if(r == "down_lot") return pal.down;
  if(r == "dumped") return pal.down.ChangeLightness(80);
  return pal.muted;
}

static wxColour RatingColour(const std::string &r);

// The item list: virtual, so the rows are read from rows_ when drawn and nothing is ever cleared and refilled
class NewsList : public wxListCtrl {
public:
  explicit NewsList(wxWindow *parent)
    : wxListCtrl(parent, wxID_ANY, wxDefaultPosition, wxDefaultSize,
                 wxLC_REPORT | wxLC_VIRTUAL | wxLC_HRULES | wxLC_SINGLE_SEL) {
    bold_ = GetFont().Bold();
  }
  std::vector<Row> rows;

  wxString OnGetItemText(long item, long col) const override {
    if(item < 0 || (size_t)item >= rows.size() || col < 0 || (size_t)col >= rows[(size_t)item].cells.size()) return "";
    return wxString::FromUTF8(rows[(size_t)item].cells[(size_t)col]);
  }
  wxItemAttr *OnGetItemAttr(long item) const override {
    if(item < 0 || (size_t)item >= rows.size()) return nullptr;
    const Row &r = rows[(size_t)item];
    attr_ = wxItemAttr();
    attr_.SetTextColour(RatingColour(r.rating));
    if(r.hot) { attr_.SetFont(bold_); attr_.SetBackgroundColour(pal.surface2); }
    return &attr_;
  }

private:
  wxFont bold_;
  mutable wxItemAttr attr_;
};

// A Stories / World / Calendar tab: the rows (virtual list), the detail and the links (double-click one to go to it)
class TabList : public wxListCtrl {
public:
  explicit TabList(wxWindow *parent)
    : wxListCtrl(parent, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxLC_REPORT | wxLC_VIRTUAL | wxLC_HRULES | wxLC_SINGLE_SEL) {}
  std::vector<TabRow> rows;
  wxString OnGetItemText(long item, long col) const override {
    if(item < 0 || (size_t)item >= rows.size() || col < 0 || (size_t)col >= rows[(size_t)item].cells.size()) return "";
    return wxString::FromUTF8(rows[(size_t)item].cells[(size_t)col]);
  }
  wxItemAttr *OnGetItemAttr(long item) const override {
    if(item < 0 || (size_t)item >= rows.size()) return nullptr;
    attr_ = wxItemAttr();
    attr_.SetTextColour(rows[(size_t)item].rating.empty() ? pal.text : RatingColour(rows[(size_t)item].rating));
    return &attr_;
  }
private:
  mutable wxItemAttr attr_;
};

class TabPage : public wxPanel {
public:
  TabPage(wxWindow *parent, const std::string &tab) : wxPanel(parent), tab(tab) {
    wxSplitterWindow *split = new wxSplitterWindow(this, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxSP_LIVE_UPDATE);
    list = new TabList(split);
    list->SetDoubleBuffered(true);
    const auto &cols = TabColumns(tab);
    for(size_t i = 0; i < cols.size(); i++) list->InsertColumn((long)i, cols[i].first, wxLIST_FORMAT_LEFT, cols[i].second);
    wxSplitterWindow *bottom = new wxSplitterWindow(split, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxSP_LIVE_UPDATE);
    detail = new wxTextCtrl(bottom, wxID_ANY, "", wxDefaultPosition, wxDefaultSize, wxTE_MULTILINE | wxTE_READONLY | wxTE_RICH2);
    links = new wxListBox(bottom, wxID_ANY);
    links->SetToolTip("Double-click a link to go to it");
    bottom->SplitVertically(detail, links, -420);
    bottom->SetSashGravity(1.0);
    split->SplitHorizontally(list, bottom, -260);
    split->SetSashGravity(1.0);
    split->SetMinimumPaneSize(80);
    wxBoxSizer *sz = new wxBoxSizer(wxVERTICAL);
    sz->Add(split, 1, wxEXPAND);
    SetSizer(sz);
    list->Bind(wxEVT_LIST_ITEM_SELECTED, [this](wxListEvent &e) { Show((size_t)e.GetIndex()); });
  }
  void SetRows(std::vector<TabRow> r) {
    std::string keep = Selected();
    list->rows = std::move(r);
    list->SetItemCount((long)list->rows.size());
    list->Refresh();
    if(!keep.empty() && Select(keep)) return;
    detail->Clear();
    links->Clear();
  }
  std::string Selected() const {
    long i = list->GetNextItem(-1, wxLIST_NEXT_ALL, wxLIST_STATE_SELECTED);
    return i >= 0 && (size_t)i < list->rows.size() ? list->rows[(size_t)i].id : "";
  }
  bool Select(const std::string &id) {
    for(size_t i = 0; i < list->rows.size(); i++)
      if(list->rows[i].id == id) {
        list->SetItemState((long)i, wxLIST_STATE_SELECTED | wxLIST_STATE_FOCUSED, wxLIST_STATE_SELECTED | wxLIST_STATE_FOCUSED);
        list->EnsureVisible((long)i);
        Show(i);
        return true;
      }
    return false;
  }
  std::string LinkTarget(int i) const {
    return i >= 0 && (size_t)i < link_targets_.size() ? link_targets_[(size_t)i] : "";
  }
  std::string tab;
  TabList *list;
  wxTextCtrl *detail;
  wxListBox *links;
  std::string loaded_day;
private:
  void Show(size_t i) {
    if(i >= list->rows.size()) return;
    const TabRow &r = list->rows[i];
    detail->ChangeValue(wxString::FromUTF8(r.detail));
    links->Clear();
    link_targets_.clear();
    for(auto &l : r.links) { links->Append(wxString::FromUTF8(l.first)); link_targets_.push_back(l.second); }
  }
  std::vector<std::string> link_targets_;
};

class NewsFrame : public wxFrame {
public:
  explicit NewsFrame(const Options &opt) : wxFrame(nullptr, wxID_ANY, "OSA news"), opt_(opt) {
    pal.Load();
    SetOsaIcons(this);
    osamon::AddLegalNoticesMenu(this);   // Help > About / Legal Notices
    SetBackgroundColour(pal.bg);
    wxPanel *top = new wxPanel(this);
    wxBoxSizer *bar = new wxBoxSizer(wxHORIZONTAL);
    auto label = [&](const char *t) { bar->Add(new wxStaticText(top, wxID_ANY, t), 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 8); };
    label("Day");
    day_ = new wxChoice(top, wxID_ANY);
    bar->Add(day_, 0, wxLEFT, 4);
    label("Rating");
    rating_ = new wxChoice(top, wxID_ANY);
    rating_->Append("All");
    for(const char *r : RATINGS) rating_->Append(r);
    bar->Add(rating_, 0, wxLEFT, 4);
    label("Source");
    source_ = new wxChoice(top, wxID_ANY);
    source_->Append("All");
    bar->Add(source_, 0, wxLEFT, 4);
    label("Session");
    session_ = new wxChoice(top, wxID_ANY);
    session_->Append("All");
    for(const char *s : SESSIONS) session_->Append(s);
    bar->Add(session_, 0, wxLEFT, 4);
    label("Ticker");
    ticker_ = new wxTextCtrl(top, wxID_ANY, wxString::FromUTF8(opt.ticker), wxDefaultPosition, wxSize(90, -1));
    bar->Add(ticker_, 0, wxLEFT, 4);
    hot_ = new wxCheckBox(top, wxID_ANY, "Hot only");
    hot_->SetValue(opt.hot_only);
    bar->Add(hot_, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 12);
    queue_ = new wxCheckBox(top, wxID_ANY, "Queued");
    queue_->SetToolTip("The hot items read while the market was closed (overnight, the weekend, a holiday): queued "
                       "for the next 4:00 recheck, or rechecked today (fresh from 4:00, or dropped by the check)");
    queue_->SetValue(opt.queued);
    bar->Add(queue_, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 12);
    buy_ = new wxButton(top, wxID_ANY, "Buy long");
    short_ = new wxButton(top, wxID_ANY, "Sell short");
    buy_->SetToolTip("Open the manual order window with the selected item's ticker on Buy (double-click does the same)");
    short_->SetToolTip("Open the manual order window for a short of the selected item's ticker");
    buy_->SetForegroundColour(pal.up);
    short_->SetForegroundColour(pal.down);
    buy_->Disable();
    short_->Disable();
    bar->Add(buy_, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 16);
    bar->Add(short_, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 6);
    count_ = new wxStaticText(top, wxID_ANY, "");
    bar->Add(count_, 1, wxALIGN_CENTER_VERTICAL | wxLEFT, 12);
    top->SetSizer(bar);

    book_ = new wxNotebook(this, wxID_ANY);
    wxSplitterWindow *split = new wxSplitterWindow(book_, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxSP_LIVE_UPDATE);
    list_ = new NewsList(split);
    list_->SetDoubleBuffered(true);
    const std::vector<std::pair<const char *, int>> cols = {
      { "Time ET", 70 }, { "Session", 90 }, { "Ticker", 90 }, { "Rating", 95 }, { "Kind", 95 }, { "Headline", 620 },
      { "Publisher", 150 }, { "Sources", 140 }, { "Hot / check", 190 } };
    for(size_t i = 0; i < cols.size(); i++) list_->InsertColumn((long)i, cols[i].first, wxLIST_FORMAT_LEFT, cols[i].second);
    detail_ = new wxTextCtrl(split, wxID_ANY, "", wxDefaultPosition, wxDefaultSize,
                             wxTE_MULTILINE | wxTE_READONLY | wxTE_RICH2 | wxTE_AUTO_URL);
    split->SplitHorizontally(list_, detail_, -220);
    split->SetSashGravity(1.0);
    split->SetMinimumPaneSize(80);
    status_ = CreateStatusBar(3);
    status_->SetStatusWidths(3, std::vector<int>{ -3, -2, -2 }.data());

    book_->AddPage(split, "Items");
    for(const char *t : { "stories", "world", "calendar" }) {
      TabPage *pg = new TabPage(book_, t);
      tabs_.push_back(pg);
      std::string name = t;
      name[0] = (char)toupper((unsigned char)name[0]);
      book_->AddPage(pg, wxString::FromUTF8(name));
      pg->links->Bind(wxEVT_LISTBOX_DCLICK, [this, pg](wxCommandEvent &e) { GoTo(pg->LinkTarget(e.GetSelection())); });
    }
    book_->Bind(wxEVT_NOTEBOOK_PAGE_CHANGED, [this](wxBookCtrlEvent &e) { e.Skip(); LoadTab(true); });

    wxBoxSizer *main = new wxBoxSizer(wxVERTICAL);
    main->Add(top, 0, wxEXPAND | wxTOP | wxBOTTOM, 4);
    main->Add(book_, 1, wxEXPAND);
    SetSizer(main);

    for(int i = 0; i < 6; i++) if(opt.rating == RATINGS[i]) rating_->SetSelection(i + 1);
    if(rating_->GetSelection() == wxNOT_FOUND) rating_->SetSelection(0);
    session_->SetSelection(0);
    for(int i = 0; i < 4; i++) if(opt.session == SESSIONS[i]) session_->SetSelection(i + 1);
    source_->SetSelection(0);

    auto refilter = [this](wxCommandEvent &) { Redraw(); };
    rating_->Bind(wxEVT_CHOICE, refilter);
    source_->Bind(wxEVT_CHOICE, refilter);
    session_->Bind(wxEVT_CHOICE, refilter);
    hot_->Bind(wxEVT_CHECKBOX, refilter);
    queue_->Bind(wxEVT_CHECKBOX, refilter);
    ticker_->Bind(wxEVT_TEXT, [this](wxCommandEvent &) { Redraw(); if(CurrentTab()) LoadTab(true); });
    day_->Bind(wxEVT_CHOICE, [this](wxCommandEvent &) {
      std::string d = day_->GetStringSelection().ToStdString();
      following_today_ = d == EasternToday();
      src_.Open(opt_.root, d);
      Redraw();
      LoadTab(true);
    });
    list_->Bind(wxEVT_LIST_ITEM_SELECTED, [this](wxListEvent &e) { ShowDetail(e.GetIndex()); TradeButtons(); });
    list_->Bind(wxEVT_LIST_ITEM_DESELECTED, [this](wxListEvent &) { TradeButtons(); });
    list_->Bind(wxEVT_LIST_ITEM_ACTIVATED, [this](wxListEvent &e) { Trade(e.GetIndex(), "long"); });
    list_->Bind(wxEVT_LIST_ITEM_RIGHT_CLICK, [this](wxListEvent &e) { RowMenu(e.GetIndex()); });
    buy_->Bind(wxEVT_BUTTON, [this](wxCommandEvent &) { Trade(SelectedRow(), "long"); });
    short_->Bind(wxEVT_BUTTON, [this](wxCommandEvent &) { Trade(SelectedRow(), "short"); });
    detail_->Bind(wxEVT_TEXT_URL, [this](wxTextUrlEvent &e) {
      if(e.GetMouseEvent().LeftUp()) wxLaunchDefaultBrowser(detail_->GetRange(e.GetURLStart(), e.GetURLEnd()));
    });
    timer_.Bind(wxEVT_TIMER, [this](wxTimerEvent &) {
      counts_.polls++;
      if(CurrentTab() && ++tab_ticks_ >= 120) LoadTab(false);       // an object database tab: every 30 s
      if(following_today_ && src_.day != EasternToday()) { LoadDays(); src_.Open(opt_.root, EasternToday()); Redraw(); return; }
      int changed = src_.Poll();
      if(changed & (NewsSource::ITEMS | NewsSource::HOT)) Redraw();
      else if(changed & NewsSource::STATUS) UpdateStatus();      // the manager's state: the status bar only
    });
    for(wxWindow *w : list_->GetChildren())        // the list's own windows (GTK: header and rows)
      w->Bind(wxEVT_PAINT, [this](wxPaintEvent &e) { counts_.repaints++; e.Skip(); });

    LoadDays();
    following_today_ = opt.day.empty();
    src_.Open(opt.root, opt.day.empty() ? EasternToday() : opt.day);
    int idx = day_->FindString(wxString::FromUTF8(src_.day));
    if(idx == wxNOT_FOUND) { day_->Insert(wxString::FromUTF8(src_.day), 0); idx = 0; }
    day_->SetSelection(idx);
    Redraw();
    if(!opt.source.empty()) {
      int s = source_->FindString(wxString::FromUTF8(opt.source));
      if(s != wxNOT_FOUND) { source_->SetSelection(s); Redraw(); }
    }
    if(!opt.tab.empty() && opt.tab != "items")
      for(size_t i = 0; i < tabs_.size(); i++) if(tabs_[i]->tab == opt.tab) {
        book_->SetSelection(i + 1);
        LoadTab(true);
        if(opt.select >= 0 && (size_t)opt.select < tabs_[i]->list->rows.size()) tabs_[i]->Select(tabs_[i]->list->rows[(size_t)opt.select].id);
      }
    timer_.Start(250);                         // the object database's commit block is cheap to look at
    OpenSize(this, wxSize(1600, 900));
  }

  // --test-trade=ROW:long|short: the row's double-click (long, through the list's own event) or Sell short,
  // then print the command line it ran (or the status bar's error)
  void TestTrade(const std::string &spec) {
    size_t c = spec.find(':');
    long row = atol(spec.substr(0, c).c_str());
    std::string side = c == std::string::npos ? "long" : spec.substr(c + 1);
    if(row >= 0 && row < list_->GetItemCount()) list_->SetItemState(row, wxLIST_STATE_SELECTED, wxLIST_STATE_SELECTED);
    if(side == "long") {
      wxListEvent e(wxEVT_LIST_ITEM_ACTIVATED, list_->GetId());
      e.SetEventObject(list_);
      e.m_itemIndex = row;
      list_->GetEventHandler()->ProcessEvent(e);
    }
    else {
      wxCommandEvent e(wxEVT_BUTTON, short_->GetId());
      e.SetEventObject(short_);
      short_->GetEventHandler()->ProcessEvent(e);
    }
    fprintf(stderr, "osa_news trade: %s\n", status_->GetStatusText(2).ToUTF8().data());
  }

  // What the list did, for --count-for
  struct Counts { long polls = 0, table_updates = 0, rows_refreshed = 0, inserts = 0, repaints = 0, status_updates = 0; };
  Counts counts_;

  // For --count-for: select row 300 with row 200 on top, so the count also shows they stay put through new items
  void MarkPosition() {
    if(list_->GetItemCount() < 400) return;
    list_->SetItemState(300, wxLIST_STATE_SELECTED, wxLIST_STATE_SELECTED);
    list_->EnsureVisible(200 + list_->GetCountPerPage() - 1);
    list_->EnsureVisible(200);
    mark_sel_ = SelectedId();
    mark_top_ = list_->rows[(size_t)list_->GetTopItem()].id;
  }
  std::string PositionText() const {
    if(mark_sel_.empty()) return "position not checked (under 400 rows)";
    long top = list_->GetTopItem();
    std::string top_id = top >= 0 && (size_t)top < list_->rows.size() ? list_->rows[(size_t)top].id : "";
    return std::string("selection ") + (SelectedId() == mark_sel_ ? "kept" : "LOST") + ", top row " +
           (top_id == mark_top_ ? "kept" : "MOVED") + " (now row " + std::to_string(top) + ")";
  }

  bool Snapshot(const std::string &path) {
    wxSize sz = GetClientSize();
    wxBitmap bmp(std::max(1200, sz.GetWidth()), std::max(600, sz.GetHeight()));
    {
      wxMemoryDC mdc(bmp);
      wxGCDC dc(mdc);
      dc.SetBackground(wxBrush(pal.bg));
      dc.Clear();
      wxFont f = UiFont(10), b = UiFont(10, true);
      int y = 8;
      Text(dc, "OSA news - " + src_.day + " - " + count_->GetLabel().ToStdString(), 10, y, pal.text, UiFont(12, true));
      y += 28;
      const int xs[] = { 10, 80, 175, 260, 360, 460 };
      const char *heads[6] = { "Time ET", "Session", "Ticker", "Rating", "Kind", "Headline" };
      if(queue_->GetValue()) { heads[0] = "Seen ET"; heads[1] = "Seen"; heads[4] = "State"; }
      for(int i = 0; i < 6; i++) Text(dc, heads[i], xs[i], y, pal.muted, b);
      y += 20;
      for(const Row &row : list_->rows) {        // what the list shows (the day's items or the queue)
        if(y > bmp.GetHeight() - 20) break;
        bool is_hot = row.hot;
        const std::vector<std::string> &r = row.cells;
        wxColour c = RatingColour(row.rating);
        for(int i = 0; i < 5; i++) Text(dc, osamon::Fit(dc, r[(size_t)i], xs[i + 1] - xs[i] - 6, f), xs[i], y, c, is_hot ? b : f);
        std::string head = r[5] + (is_hot ? "   [" + r[8] + "]" : "");
        Text(dc, osamon::Fit(dc, head, bmp.GetWidth() - xs[5] - 10, is_hot ? b : f), xs[5], y, c, is_hot ? b : f);
        y += 18;
      }
    }
    return bmp.ConvertToImage().SaveFile(wxString::FromUTF8(path), wxBITMAP_TYPE_PNG);
  }

  // The tab's rows for the shown day (force: also when that day is loaded already)
  void LoadTab(bool force) {
    TabPage *pg = CurrentTab();
    if(!pg) return;
    tab_ticks_ = 0;
    std::string day = src_.day;
    if(!force && pg->loaded_day == day && day != EasternToday()) return;      // a past day does not change
    std::string ticker = pg->tab == "stories" ? ticker_->GetValue().Upper().Trim().Trim(false).ToStdString() : "";
    wxBusyCursor busy;
    pg->SetRows(TabRows(opt_.root, day, pg->tab, ticker));
    pg->loaded_day = day;
    status_->SetStatusText(wxString::FromUTF8(pg->tab + ": " + std::to_string(pg->list->rows.size()) + " rows for " + day +
                                              (pg->list->rows.empty() ? " (no object database for the day)" : "")), 0);
  }

  TabPage *CurrentTab() const {
    int i = book_ ? book_->GetSelection() : 0;
    return i >= 1 && (size_t)i <= tabs_.size() ? tabs_[(size_t)i - 1] : nullptr;
  }

  // Go to a link's target: a story, a world event or a calendar entry (another day: that day first)
  void GoTo(const std::string &id) {
    if(id.empty()) return;
    std::string tab = id.find(":calendar:") != std::string::npos ? "calendar" : id.find(":world") != std::string::npos ? "world" :
                      id.find(":story:") != std::string::npos ? "stories" : "";
    if(tab.empty() || id.compare(0, 5, "news:") != 0 || id.size() < 15) {
      status_->SetStatusText(wxString::FromUTF8("Not a story, event or calendar entry here: " + id), 2);
      return;
    }
    std::string day = id.substr(5, 10);
    if(day != src_.day) {
      int idx = day_->FindString(wxString::FromUTF8(day));
      if(idx == wxNOT_FOUND) { day_->Append(wxString::FromUTF8(day)); idx = (int)day_->GetCount() - 1; }
      day_->SetSelection(idx);
      following_today_ = day == EasternToday();
      src_.Open(opt_.root, day);
      Redraw();
    }
    if(tab == "stories" && !ticker_->IsEmpty()) ticker_->ChangeValue("");
    for(size_t i = 0; i < tabs_.size(); i++)
      if(tabs_[i]->tab == tab) {
        book_->ChangeSelection(i + 1);
        LoadTab(true);
        if(!tabs_[i]->Select(id)) status_->SetStatusText(wxString::FromUTF8("Not found (merged or not written yet): " + id), 2);
      }
  }

public:
  // --snapshot with --tab: the tab's rows as a picture
  bool TabSnapshot(const std::string &path) {
    TabPage *pg = CurrentTab();
    if(!pg) return false;
    LoadTab(true);
    wxBitmap bmp(1600, 900);
    {
      wxMemoryDC mdc(bmp);
      wxGCDC dc(mdc);
      dc.SetBackground(wxBrush(pal.bg));
      dc.Clear();
      wxFont f = UiFont(10), b = UiFont(10, true);
      int y = 8;
      Text(dc, "OSA news - " + pg->tab + " - " + src_.day + " - " + std::to_string(pg->list->rows.size()) + " rows", 10, y,
           pal.text, UiFont(12, true));
      y += 28;
      const auto &cols = TabColumns(pg->tab);
      int x = 10;
      std::vector<int> xs;
      for(auto &c : cols) { xs.push_back(x); x += c.second; }
      for(size_t i = 0; i < cols.size(); i++) Text(dc, cols[i].first, xs[i], y, pal.muted, b);
      y += 20;
      for(const TabRow &r : pg->list->rows) {
        if(y > 880) break;
        wxColour c = r.rating.empty() ? pal.text : RatingColour(r.rating);
        for(size_t i = 0; i < r.cells.size() && i < cols.size(); i++)
          Text(dc, osamon::Fit(dc, r.cells[i], cols[i].second - 6, f), xs[i], y, c, f);
        y += 18;
      }
    }
    return bmp.ConvertToImage().SaveFile(wxString::FromUTF8(path), wxBITMAP_TYPE_PNG);
  }

private:
  wxNotebook *book_ = nullptr;
  std::vector<TabPage *> tabs_;
  int tab_ticks_ = 0;

  void LoadDays() {
    std::vector<std::string> days = StoreDays(opt_.root);
    std::string today = EasternToday();
    if(std::find(days.begin(), days.end(), today) == days.end()) days.insert(days.begin(), today);
    day_->Clear();
    for(const std::string &d : days) day_->Append(wxString::FromUTF8(d));
  }

  Filter CurrentFilter() const {
    Filter f;
    if(rating_->GetSelection() > 0) f.rating = RATINGS[rating_->GetSelection() - 1];
    if(source_->GetSelection() > 0) f.source = source_->GetStringSelection().ToStdString();
    if(session_->GetSelection() > 0) f.session = SESSIONS[session_->GetSelection() - 1];
    f.ticker = ticker_->GetValue().Upper().Trim().Trim(false).ToStdString();
    f.hot_only = hot_->GetValue();
    return f;
  }

  void UpdateSources() {
    std::set<std::string> apis;
    for(const auto &kv : src_.items) for(const std::string &a : kv.second.apis) apis.insert(a);
    std::string keep = source_->GetSelection() > 0 ? source_->GetStringSelection().ToStdString() : "";
    if(apis.size() + 1 == (size_t)source_->GetCount()) return;
    source_->Clear();
    source_->Append("All");
    for(const std::string &a : apis) source_->Append(wxString::FromUTF8(a));
    int s = keep.empty() ? 0 : source_->FindString(wxString::FromUTF8(keep));
    source_->SetSelection(s == wxNOT_FOUND ? 0 : s);
  }

  // The rows that pass the filter now, and only the rows that differ from what the list shows are redrawn:
  // the same rows -> nothing; the same ids -> those rows; new or removed ids -> the new count and the rows
  // on screen, keeping the selected item selected and the top item on top (unless the list was at the top)
  void Redraw() {
    UpdateSources();
    queue_items_ = QueueItems(src_.hot_entries, time(nullptr), src_.holidays);
    queued_count_ = 0;
    for(const NewsItem &q : queue_items_) queued_count_ += q.q_state == "queued" || q.q_state == "night";
    bool queue_view = queue_->GetValue();
    if(queue_view != queue_heads_) {               // the column heads of the view
      queue_heads_ = queue_view;
      const char *day[] = { "Time ET", "Session", "Ticker", "Rating", "Kind", "Headline", "Publisher", "Sources", "Hot / check" };
      const char *q[] = { "Seen ET", "Seen", "Ticker", "Rating -> after check", "State", "Headline", "Confidence",
                          "Sources", "Recheck" };
      for(int i = 0; i < 9; i++) {
        wxListItem col;
        col.SetMask(wxLIST_MASK_TEXT);
        col.SetText(queue_view ? q[i] : day[i]);
        list_->SetColumn(i, col);
      }
    }
    if(queue_view) {
      Filter f = CurrentFilter();
      shown_.clear();
      for(const NewsItem &q : queue_items_) {
        if(!f.ticker.empty() && q.symbols[0].compare(0, f.ticker.size(), f.ticker) != 0) continue;
        shown_.push_back(&q);
      }
    }
    else shown_ = Visible(src_, CurrentFilter());
    std::vector<Row> rows;
    rows.reserve(shown_.size());
    hot_count_ = 0;
    for(const NewsItem *n : shown_) {
      Row r;
      r.id = queue_view ? JStr(n->hot, "key") : n->id;
      r.hot = queue_view ? n->q_state != "dropped" : src_.hot.count(n->id) > 0;
      r.rating = queue_view && !n->q_after.empty() ? n->q_after : n->rating;
      r.cells = queue_view ? QueueRow(*n) : ItemRow(*n, r.hot ? src_.hot.at(n->id) : json());
      hot_count_ += r.hot;
      rows.push_back(std::move(r));
    }
    std::vector<Row> &old = list_->rows;
    bool same_ids = old.size() == rows.size();
    for(size_t i = 0; same_ids && i < rows.size(); i++) same_ids = old[i].id == rows[i].id;
    if(same_ids) {
      std::string sel_before = SelectedId();
      for(size_t i = 0; i < rows.size(); i++) {
        if(old[i] == rows[i]) continue;
        old[i] = std::move(rows[i]);
        list_->RefreshItem((long)i);
        counts_.rows_refreshed++;
        if(old[i].id == sel_before) ShowDetail((long)i);
      }
    }
    else {
      std::string selected = SelectedId();
      long top = list_->GetTopItem();
      std::string top_id = top > 0 && (size_t)top < old.size() ? old[(size_t)top].id : "";
      long sel_old = list_->GetNextItem(-1, wxLIST_NEXT_ALL, wxLIST_STATE_SELECTED);
      list_->Freeze();
      old.swap(rows);
      counts_.table_updates++;
      counts_.inserts += (long)old.size() - (long)rows.size();
      if((long)old.size() != list_->GetItemCount()) list_->SetItemCount((long)old.size());
      long sel_new = -1, top_new = -1;
      for(size_t i = 0; i < old.size(); i++) {
        if(!selected.empty() && old[i].id == selected) sel_new = (long)i;
        if(!top_id.empty() && old[i].id == top_id) top_new = (long)i;
      }
      if(sel_new != sel_old) {
        suppress_detail_ = true;               // the same item at its new row: the detail stays as it is
        if(sel_old >= 0 && sel_old < list_->GetItemCount()) list_->SetItemState(sel_old, 0, wxLIST_STATE_SELECTED);
        if(sel_new >= 0) list_->SetItemState(sel_new, wxLIST_STATE_SELECTED, wxLIST_STATE_SELECTED);
        suppress_detail_ = false;
      }
      if(top_new > 0) {                         // keep reading where the reader was
        list_->EnsureVisible(std::min<long>(list_->GetItemCount() - 1, top_new + list_->GetCountPerPage() - 1));
        list_->EnsureVisible(top_new);
      }
      long first = list_->GetTopItem();
      long last = std::min<long>(list_->GetItemCount() - 1, first + list_->GetCountPerPage());
      if(last >= first) list_->RefreshItems(first, last);
      list_->Thaw();
    }
    SetCount();
    UpdateStatus();
    TradeButtons();
    if(shown_.empty()) ShowEmpty();
  }

  // No items (no news configured, or none for the filter): the ticker filter's technical check, and the note
  void ShowEmpty() {
    std::string text, t = CurrentFilter().ticker;
    if(!NewsConfigured(opt_.root)) text += std::string(NewsNotConfigured()) + "\n\n";
    if(!t.empty()) text += TechSection(t);
    else if(text.empty()) return;
    else text += "Type a ticker in the ticker box to see its technical check from the SIP lists.\n";
    if(text != empty_text_) { empty_text_ = text; detail_->SetValue(wxString::FromUTF8(text)); }
  }

  // A symbol's technical check on the SIP lists (techcheck.py, the lists' full copies) and the trader's last
  // technical refusal of it, beside the news
  std::string TechSection(const std::string &sym) const {
    std::string out;
    auto rows = TechRows(opt_.root, sym);
    if(rows.empty()) out += "Technical check " + sym + ": not on a SIP list now\n";
    for(const auto &lr : rows) out += "Technical check " + sym + " (" + lr.first + "): " + TechText(lr.second);
    std::string refused = LastTechRefusal(opt_.root, sym);
    out += "Trader " + sym + ": " + (refused.empty() ? std::string("no technical refusal today") : "refused " + refused) + "\n";
    return out;
  }

  std::string SelectedId() const {
    long sel = list_->GetNextItem(-1, wxLIST_NEXT_ALL, wxLIST_STATE_SELECTED);
    return sel >= 0 && (size_t)sel < list_->rows.size() ? list_->rows[(size_t)sel].id : "";
  }

  // Labels change only when their text does (setting the same text still repaints on GTK)
  static void SetIfChanged(std::string &have, const std::string &want, const std::function<void(const wxString &)> &set) {
    if(have == want) return;
    have = want;
    set(wxString::FromUTF8(want));
  }

  void SetCount() {
    std::string text = queue_->GetValue()
      ? std::to_string(shown_.size()) + " in the queue, " + std::to_string(queued_count_) + " waiting for the 4:00 recheck"
      : std::to_string(shown_.size()) + " of " + std::to_string(src_.items.size()) + " items, " + std::to_string(hot_count_) + " hot";
    SetIfChanged(count_text_, text, [this](const wxString &t) { count_->SetLabel(t); });
    SetIfChanged(title_text_, "OSA news - " + src_.day, [this](const wxString &t) { SetTitle(t); });
  }

  void UpdateStatus() {
    std::string before = status_text_[0] + status_text_[1];
    SetIfChanged(status_text_[0], ManagerText() + "   Queued for 4:00: " + std::to_string(queued_count_) +
                                  "   (reading the " + src_.Mode() + ")",
                 [this](const wxString &t) { status_->SetStatusText(t, 0); });
    SetIfChanged(status_text_[1], RunnersText(), [this](const wxString &t) { status_->SetStatusText(t, 1); });
    if(before != status_text_[0] + status_text_[1]) counts_.status_updates++;
  }

  std::string ManagerText() const {
    const json &s = src_.state;
    if(s.is_null() || !s.is_object()) return "News manager: no state";
    std::string out = "News manager on " + JStr(s, "host") + ": " + (s.value("active", false) ? "polling" : JStr(s, "reason"));
    if(s.contains("store") && s["store"].is_object())
      out += ", " + Fmt("%.0f", JNum(s["store"], "today_items")) + " items today";
    if(s.contains("hot") && s["hot"].is_object())
      out += ", " + Fmt("%.0f", JNum(s["hot"], "count")) + " hot";
    return out;
  }

  std::string RunnersText() const {
    const json &r = src_.runners;
    if(r.is_null() || !r.is_object()) return "Runners: none yet";
    std::string out = "Runners " + JStr(r, "at").substr(11, 5) + "Z:";
    if(r.contains("runners") && r["runners"].is_array())
      for(const json &x : r["runners"])
        out += " " + JStr(x, "Ticker") + " " + Fmt("%+.0f%%", JNum(x, "Gain_Pct"));
    return out;
  }

  void ShowDetail(long idx) {
    if(suppress_detail_ || idx < 0 || (size_t)idx >= shown_.size()) return;
    const NewsItem &n = *shown_[(size_t)idx];
    std::ostringstream t;
    t << n.title << "\n\n"
      << "Published " << ClockText(n.secs, true) << " ET (" << n.time << ")   " << SessionOf(n.secs) << "\n"
      << "Symbols: " << Join(n.symbols, ", ") << "   Kind: " << n.kind << "   Tags: " << Join(n.tags, ", ") << "\n"
      << "Rating: " << n.rating << " (" << n.rule << ", confidence " << Fmt("%.1f", n.conf) << ")\n"
      << "Publisher: " << n.publisher << "   Sources: " << Join(n.apis, ", ") << "\n";
    if(!n.summary.empty()) t << "\n" << n.summary << "\n";
    auto h = src_.hot.find(n.id);
    if(h != src_.hot.end()) {
      const json &e = h->second;
      t << "\nHOT: " << JStr(e, "symbol") << " " << JStr(e, "rating") << ", liquidity " << JStr(e, "liquidity")
        << ", seen " << JStr(e, "seen") << "\n";
      if(e.contains("check") && e["check"].is_object()) {
        const json &c = e["check"];
        t << "Check: " << JStr(c, "verdict") << " -> " << JStr(c, "rating_after") << " ("
          << Fmt("%+.0f", JNum(c, "points")) << " points, " << Fmt("%.2f", JNum(c, "seconds")) << " s)\n";
        if(c.contains("reasons") && c["reasons"].is_array())
          for(const json &r : c["reasons"]) if(r.is_string()) t << "  " << r.get<std::string>() << "\n";
        if(c.contains("quote") && c["quote"].is_object() && c["quote"].contains("last"))
          t << "Quote: last " << Fmt("%.2f", JNum(c["quote"], "last")) << ", VWAP "
            << Fmt("%.2f", JNum(c["quote"], "vwap")) << "\n";
        t << CheckFields(e, c);
      }
    }
    if(!n.url.empty()) t << "\n" << n.url << "\n";
    t << "\n";
    for(const std::string &sym : n.symbols) t << TechSection(sym);
    detail_->SetValue(wxString::FromUTF8(t.str()));
  }

  long SelectedRow() const { return list_->GetNextItem(-1, wxLIST_NEXT_ALL, wxLIST_STATE_SELECTED); }

  void TradeButtons() {
    bool any = false;
    long r = SelectedRow();
    if(r >= 0 && (size_t)r < shown_.size()) any = !TradeTickers(*shown_[(size_t)r]).empty();
    buy_->Enable(any);
    short_->Enable(any);
  }

  void RowMenu(long idx) {
    if(idx < 0 || (size_t)idx >= shown_.size()) return;
    std::vector<std::string> t = TradeTickers(*shown_[(size_t)idx]);
    std::string sym = t.size() == 1 ? " " + t[0] : t.empty() ? "" : "...";
    wxMenu menu;
    menu.Append(1, wxString::FromUTF8("Buy long" + sym));
    menu.Append(2, wxString::FromUTF8("Sell short" + sym));
    menu.Enable(1, !t.empty());
    menu.Enable(2, !t.empty());
    menu.Append(4, wxString::FromUTF8("Chart trade" + sym + " (order window, chart only)"));
    menu.Enable(4, !t.empty());
    menu.AppendSeparator();
    menu.Append(3, "Open the article");
    menu.Enable(3, !shown_[(size_t)idx]->url.empty());
    int id = list_->GetPopupMenuSelectionFromUser(menu);
    if(id == 1) Trade(idx, "long");
    else if(id == 2) Trade(idx, "short");
    else if(id == 3) OpenLink(idx);
    else if(id == 4) Trade(idx, "chart");
  }

  // The manual order window for the row's ticker (asked when the item is about several), as its own process.
  // It starts filled in, nothing more: osa_news never places an order.
  void Trade(long idx, const std::string &side) {
    if(idx < 0 || (size_t)idx >= shown_.size()) return;
    std::vector<std::string> t = TradeTickers(*shown_[(size_t)idx]);
    if(t.empty()) { status_->SetStatusText("No ticker on this item", 2); return; }
    std::string ticker = t[0];
    if(t.size() > 1 && opt_.test_trade.empty()) {
      wxArrayString choices;
      for(const std::string &s : t) choices.Add(wxString::FromUTF8(s));
      wxSingleChoiceDialog dlg(this, wxString::FromUTF8(std::string(side == "long" ? "Buy long" : "Sell short") +
                                                        ": the item is about several tickers"), "Which ticker?", choices);
      if(dlg.ShowModal() != wxID_OK) return;
      ticker = t[(size_t)dlg.GetSelection()];
    }
    wxString exe = wxStandardPaths::Get().GetExecutablePath();
    std::string exe_dir = wxFileName(exe).GetPath().ToStdString();
    // "chart": the chart only view of osa_manual_trade (2026-11-04), on the long side until a click picks one
    bool chart = side == "chart";
    std::vector<std::string> argv = ManualTradeArgv(exe_dir, DefaultOsaHome(), opt_.root, opt_.root == DefaultDataRoot(),
                                                    ticker, chart ? "long" : side);
    if(chart && !argv.empty()) {
      if(argv[0].find("osa_manual_trade") == std::string::npos || argv.size() < 2 || argv[1] == "gui") argv.clear();   // Tk: no chart view
      else argv.push_back("--view=chart");
    }
    if(argv.empty()) {
      status_->SetStatusText("ERROR - no manual order window: no " + wxString::FromUTF8(exe_dir) +
                             "/osa_manual_trade", 2);
      return;
    }
    std::vector<const char *> args;
    for(const std::string &a : argv) args.push_back(a.c_str());
    args.push_back(nullptr);
    long pid = wxExecute(args.data(), wxEXEC_ASYNC);
    std::string cmd;
    for(const std::string &a : argv) cmd += (cmd.empty() ? "" : " ") + a;
    if(pid <= 0) status_->SetStatusText(wxString::FromUTF8("ERROR - cannot start " + argv[0]), 2);
    else status_->SetStatusText(wxString::FromUTF8(std::string(chart ? "Chart trade " : side == "long" ? "Buy long " : "Sell short ") + ticker +
                                                   ": order window pid " + std::to_string(pid) + " (" + cmd + ")"), 2);
  }

  void OpenLink(long idx) {
    if(idx < 0 || (size_t)idx >= shown_.size()) return;
    const std::string &url = shown_[(size_t)idx]->url;
    if(url.rfind("http://", 0) == 0 || url.rfind("https://", 0) == 0)
      wxLaunchDefaultBrowser(wxString::FromUTF8(url));
  }

  Options opt_;
  NewsSource src_;
  std::vector<const NewsItem *> shown_;
  int hot_count_ = 0;
  bool following_today_ = true, suppress_detail_ = false;
  std::string empty_text_;
  std::string count_text_, title_text_, status_text_[2];
  std::string mark_sel_, mark_top_;
  wxChoice *day_, *rating_, *source_, *session_;
  wxTextCtrl *ticker_, *detail_;
  wxCheckBox *hot_, *queue_;
  std::vector<NewsItem> queue_items_;           // the Queued view's rows (shown_ points into it)
  int queued_count_ = 0;
  bool queue_heads_ = false;
  wxButton *buy_, *short_;
  wxStaticText *count_;
  NewsList *list_;
  wxStatusBar *status_;
  wxTimer timer_;
};

// ----------------------------------------------------------- //
// Application
// ----------------------------------------------------------- //

static Options options;

class NewsApp : public wxApp {
public:
  bool OnInit() override {
    wxInitAllImageHandlers();
    NewsFrame *frame = new NewsFrame(options);
    frame->Show();
    if(!options.snapshot.empty()) {
      CallAfter([frame]() {
        bool ok = !options.tab.empty() && options.tab != "items" ? frame->TabSnapshot(options.snapshot)
                                                                 : frame->Snapshot(options.snapshot);
        std::cerr << (ok ? "Snapshot written: " : "ERROR - Cannot write ") << options.snapshot << "\n";
        exit_code = ok ? 0 : 1;
        frame->Close(true);
      });
    }
    else if(!options.test_trade.empty()) {
      frame->CallAfter([frame]() {
        frame->TestTrade(options.test_trade);
        frame->Close(true);
      });
    }
    else if(options.count_for > 0) {           // count from 3 s after the start (the first load and paint)
      wxTimer *t = new wxTimer;
      int phase = 0;
      t->Bind(wxEVT_TIMER, [frame, t, phase](wxTimerEvent &) mutable {
        if(phase++ == 0) { frame->MarkPosition(); frame->counts_ = NewsFrame::Counts(); t->StartOnce(options.count_for * 1000); return; }
        const NewsFrame::Counts &c = frame->counts_;
        fprintf(stderr, "osa_news counts for %d s: polls %ld, table updates %ld, rows inserted %ld, rows refreshed %ld, "
                "list repaints %ld, status bar updates %ld\n", options.count_for, c.polls, c.table_updates, c.inserts,
                c.rows_refreshed, c.repaints, c.status_updates);
        fprintf(stderr, "osa_news %s\n", frame->PositionText().c_str());
        frame->Close(true);
      });
      t->StartOnce(3000);
    }
    return true;
  }
  int OnExit() override { return exit_code; }
  static int exit_code;
};
int NewsApp::exit_code = 0;

wxIMPLEMENT_APP_NO_MAIN(NewsApp);

static std::string Csv(const std::string &s)
{
  if(s.find_first_of(",\"\n") == std::string::npos) return s;
  std::string out = "\"";
  for(char c : s) out += c == '"' ? std::string("\"\"") : std::string(1, c);
  return out + "\"";
}

// The day's items that pass the filters as CSV, newest first (no GUI)
static int Dump(const Options &opt)
{
  if(!opt.tab.empty() && opt.tab != "items") {               // a Stories / World / Calendar tab as CSV
    std::string day = opt.day.empty() ? EasternToday() : opt.day;
    std::vector<TabRow> rows = TabRows(opt.root, day, opt.tab, opt.ticker);
    const auto &cols = TabColumns(opt.tab);
    std::string head;
    for(size_t i = 0; i < cols.size(); i++) head += (i ? "," : "") + Csv(cols[i].first);
    printf("Id,%s,Link_Targets\n", head.c_str());
    for(const TabRow &r : rows) {
      std::string line = Csv(r.id);
      for(const std::string &c : r.cells) line += "," + Csv(c);
      std::string targets;
      for(auto &l : r.links) targets += (targets.empty() ? "" : " ") + l.second;
      printf("%s,%s\n", line.c_str(), Csv(targets).c_str());
    }
    fprintf(stderr, "osa_news: %s %s: %zu rows\n", day.c_str(), opt.tab.c_str(), rows.size());
    return 0;
  }
  NewsSource src;
  src.Open(opt.root, opt.day.empty() ? EasternToday() : opt.day);
  struct stat st;
  if(src.items.empty() && stat(src.path.c_str(), &st) != 0) {
    std::cerr << "ERROR - No news file " << src.path << "\n";
    return 1;
  }
  Filter f;
  f.rating = opt.rating; f.source = opt.source; f.session = opt.session; f.ticker = opt.ticker; f.hot_only = opt.hot_only;
  fprintf(stderr, "osa_news: %s from the %s\n", src.day.c_str(), src.Mode().c_str());
  if(opt.queued) {                           // the weekend / holiday queue
    printf("Seen_ET,Seen_Day,Ticker,Rating,State,Title,Confidence,Sources,Recheck\n");
    for(const NewsItem &q : QueueItems(src.hot_entries, time(nullptr), src.holidays)) {
      if(!opt.ticker.empty() && q.symbols[0].compare(0, opt.ticker.size(), opt.ticker) != 0) continue;
      std::vector<std::string> r = QueueRow(q);
      std::string line;
      for(size_t i = 0; i < r.size(); i++) line += (i ? "," : "") + Csv(r[i]);
      printf("%s\n", line.c_str());
    }
    return 0;
  }
  printf("Time_ET,Session,Tickers,Rating,Kind,Title,Publisher,Sources,Hot\n");
  for(const NewsItem *n : Visible(src, f)) {
    auto h = src.hot.find(n->id);
    std::vector<std::string> r = ItemRow(*n, h == src.hot.end() ? json() : h->second);
    std::string line;
    for(size_t i = 0; i < r.size(); i++) line += (i ? "," : "") + Csv(r[i]);
    printf("%s\n", line.c_str());
  }
  return 0;
}

static void Usage()
{
  std::cout << ProgramDescription << " version " << VersionString << "\n"
            << "Usage: osa_news [args]\n"
            << "  --data=DIR         OSA data root (default $OSA_DATA or ~/osa_data)\n"
            << "  --day=YYYY-MM-DD   day to show (default: today US Eastern, following the date)\n"
            << "  --rating=R         explode, up_lot, up_little, down_little, down_lot or dumped\n"
            << "  --source=API       only items from this news API (finviz, yahoo, sec, ...)\n"
            << "  --session=NAME     Pre-market, Day, After hours or Overnight\n"
            << "  --ticker=SYM       only items about tickers starting with SYM\n"
            << "  --hot              only the news hot list's items\n"
            << "  --queued           the weekend / holiday queue (hot items read while the market was closed)\n"
            << "  --snapshot=FILE    write the list to a PNG file and exit\n"
            << "  --dump             print the items as CSV and exit (no window)\n"
            << "  --tab=NAME         start on items, stories, world or calendar (the news object database);\n"
            << "                     with --dump that tab's rows as CSV, with --snapshot that tab as a PNG\n"
            << "  --select=N         with --tab: select row N (its detail and links shown)\n"
            << "  --count-for=SECS   count the list's updates and repaints for SECS seconds, print them, exit\n"
            << "  --test-trade=ROW:long|short  open the order window for that row as a double-click / Sell short\n"
            << "                     would, print its command line, exit\n"
            << "  --help, --version\n";
}

int main(int argc, char **argv)
{
  setenv("TZ", "America/New_York", 1);      // the news times are shown in US Eastern
  tzset();
  setenv("GTK_OVERLAY_SCROLLING", "0", 0);  // GTK overlay scroll bars repaint a scrolled list many times a second
  for(int i = 1; i < argc; i++) {
    std::string a = argv[i], v;
    size_t eq = a.find('=');
    if(eq != std::string::npos) { v = a.substr(eq + 1); a.erase(eq); }
    if(a == "--help" || a == "-?") { Usage(); return 0; }
    else if(a == "--version") { std::cout << ProgramDescription << " version " << VersionString << "\n"; return 0; }
    else if(a == "--data") options.root = v;
    else if(a == "--day") options.day = v;
    else if(a == "--rating") options.rating = v;
    else if(a == "--source") options.source = v;
    else if(a == "--session") options.session = v;
    else if(a == "--ticker") { options.ticker = v; for(char &c : options.ticker) c = (char)toupper((unsigned char)c); }
    else if(a == "--hot") options.hot_only = true;
    else if(a == "--queued") options.queued = true;
    else if(a == "--snapshot") options.snapshot = v;
    else if(a == "--dump") options.dump = true;
    else if(a == "--count-for") options.count_for = atoi(v.c_str());
    else if(a == "--test-trade") options.test_trade = v;
    else if(a == "--select") options.select = atoi(v.c_str());
    else if(a == "--tab") {
      options.tab = v;
      if(v != "items" && v != "stories" && v != "world" && v != "calendar") { std::cerr << "ERROR - --tab: items, stories, world or calendar\n"; return 1; }
    }
    else { std::cerr << "ERROR - Unknown argument " << argv[i] << "\n"; Usage(); return 1; }
  }
  if(options.dump) return Dump(options);
  return wxEntry(argc, argv);
}
// ----------------------------------------------------------- //
// ------------------------------- //
// --------- End of File --------- //
// ------------------------------- //
