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

// ----------------------------------------------------------- //
// news_objects.h: the news object database's classes (design:
// docs/design/osa_news_oodb.md). Every class is a DataReel
// persistent object: it derives from gxPersistent (gpersist.h) and
// is stored in the day's POD (pod.h: the gxDatabase data file and its
// gxBtree index files) by its own Write / Read / Find / Delete /
// ObjectLength, under a gxObjectHeader (class id, object id = the
// day's sequence). Its typed members are listed once (members), and
// that one list serves the persistent body, the nightly text export
// line and its import; a narrative is built from the members by a
// template (news_narrative.h). The gxPersistent functions are defined
// in news_store.h, beside the POD they are bound to. Header only.
//
// Class ids (never reused): news 1-29.
//   1 NewsDay  2 NewsSession  3 NewsItem  4 SymbolMention  5 Rating
//   6 ItemVersion  7 HotEntry  8 HotEvent  9 InstantCheck
//   10 TechCheckSnapshot  11 Runner  12 MarketStory  13 Reaction
//   14 Link (market branch), 15 CalendarDay  16 CalendarEntry (the
//   calendar branch; 17-19 reserved: news), 20-29 news learning,
//   90 WorldDay  91 WorldEvent  92 WorldStory  93 Entity  94 ImpactRating
//   95 MarketReaction  96 WorldLink (the world branch, 97-99 reserved;
//   docs/design/osa_news_branches.md)
// ----------------------------------------------------------- //
#ifndef OSA_NEWS_OBJECTS_H
#define OSA_NEWS_OBJECTS_H

#include <cstdint>
#include <cstring>
#include <limits>
#include <map>
#include <memory>
#include <stdexcept>
#include <string>
#include <vector>

#include "gpersist.h"
#include "pod.h"
#include "news_vector_spec.h"     // the story vector sizes (header only, no DataReel vector header)

namespace newsdb {

enum ClassId : uint16_t {
  CLS_DAY = 1, CLS_SESSION = 2, CLS_ITEM = 3, CLS_MENTION = 4, CLS_RATING = 5, CLS_VERSION = 6,
  CLS_HOT = 7, CLS_HOT_EVENT = 8, CLS_CHECK = 9, CLS_TECH = 10, CLS_RUNNER = 11,
  // the market branch's stories (docs/design/osa_news_branches.md)
  CLS_MARKET_STORY = 12, CLS_REACTION = 13, CLS_LINK = 14,
  // the calendar branch: scheduled releases, meetings and company events
  CLS_CALENDAR_DAY = 15, CLS_CALENDAR_ENTRY = 16,
  // news learning (20-29)
  CLS_LEARN_DAY = 20, CLS_RUNNER_CASE = 21, CLS_SIGNAL = 22, CLS_MISS = 23, CLS_FALSE_ALARM = 24,
  CLS_CLOSED_ITEM = 25, CLS_PHRASE_STAT = 26, CLS_PRIORS = 27, CLS_ITEM_OUTCOME = 28, CLS_STACK_EVENT = 29,
  // the world branch (90-99)
  CLS_WORLD_DAY = 90, CLS_WORLD_EVENT = 91, CLS_WORLD_STORY = 92, CLS_ENTITY = 93, CLS_IMPACT = 94,
  CLS_MARKET_REACTION = 95, CLS_WORLD_LINK = 96
};

inline const char *class_name(int c) {
  switch(c) {
    case CLS_DAY: return "NewsDay"; case CLS_SESSION: return "NewsSession"; case CLS_ITEM: return "NewsItem";
    case CLS_MENTION: return "SymbolMention"; case CLS_RATING: return "Rating"; case CLS_VERSION: return "ItemVersion";
    case CLS_HOT: return "HotEntry"; case CLS_HOT_EVENT: return "HotEvent"; case CLS_CHECK: return "InstantCheck";
    case CLS_TECH: return "TechCheckSnapshot"; case CLS_RUNNER: return "Runner";
    case CLS_LEARN_DAY: return "LearnDay"; case CLS_RUNNER_CASE: return "RunnerCase"; case CLS_SIGNAL: return "Signal";
    case CLS_MISS: return "Miss"; case CLS_FALSE_ALARM: return "FalseAlarm"; case CLS_CLOSED_ITEM: return "ClosedItem";
    case CLS_PHRASE_STAT: return "PhraseStat"; case CLS_PRIORS: return "Priors"; case CLS_ITEM_OUTCOME: return "ItemOutcome";
    case CLS_STACK_EVENT: return "StackEvent";
    case CLS_MARKET_STORY: return "MarketStory"; case CLS_REACTION: return "Reaction"; case CLS_LINK: return "Link";
    case CLS_CALENDAR_DAY: return "CalendarDay"; case CLS_CALENDAR_ENTRY: return "CalendarEntry";
    case CLS_WORLD_DAY: return "WorldDay"; case CLS_WORLD_EVENT: return "WorldEvent"; case CLS_WORLD_STORY: return "WorldStory";
    case CLS_ENTITY: return "Entity"; case CLS_IMPACT: return "ImpactRating"; case CLS_MARKET_REACTION: return "MarketReaction";
    case CLS_WORLD_LINK: return "WorldLink";
  }
  return "";
}

inline int class_id(const std::string &n) {
  for(int c = CLS_DAY; c <= CLS_WORLD_LINK; c++) if(*class_name(c) && n == class_name(c)) return c;
  return 0;
}

// A reference to another object: its address inside the same day file (0 = not in this day / not known) and its
// event id (always set, the stable name; across days and databases the only part that means anything)
struct Ref {
  int64_t addr = 0;
  std::string id;
  bool empty() const { return id.empty(); }
};

// The member visitor: binary write / read, text export / import
struct Visitor {
  virtual ~Visitor() {}
  virtual void i64(const char *name, int64_t &v) = 0;
  virtual void f64(const char *name, double &v) = 0;
  virtual void str(const char *name, std::string &v) = 0;
  virtual void strs(const char *name, std::vector<std::string> &v) = 0;
  virtual void ref(const char *name, Ref &v) = 0;
  virtual void f64s(const char *name, std::vector<double> &v) = 0;     // numbers (NaN = no value)
  virtual void flag(const char *name, int64_t &v) { i64(name, v); }    // a yes / no member (0 / 1; -1 = not set)
  // A member added in a later body version of its class (Object::latest_version): `if(v.since(2, "name")) v.x(...)`.
  // The binary writer / reader and the export writer visit it when the object's body version (body_ver) is that
  // version or later; the export reader when the line has the member (it then notes the version in body_ver). So an
  // object read from an older body or an older export line is written back exactly as it was, and an older
  // reader's days still read. Classes that never add a member never call it (every news class: version 1).
  int body_ver = 1;
  virtual bool since(int ver, const char *name) { (void)name; return body_ver >= ver; }
  // A fixed-size block of bytes (a story root's vector member, 11/15): the binary body keeps exactly `fixed` bytes
  // (so the member sits at a fixed record offset: gxvmember's offset:N); every other visitor sees lower-case hex,
  // "" for an all-zero block (no vector)
  virtual void bytes(const char *name, std::string &v, size_t fixed) {
    std::string h = hex_of(v);
    str(name, h);
    v = unhex(h, fixed);
  }
  static std::string hex_of(const std::string &v) {
    bool zero = true;
    for(unsigned char c : v) if(c) { zero = false; break; }
    if(zero) return "";
    static const char *d = "0123456789abcdef";
    std::string h;
    h.reserve(v.size() * 2);
    for(unsigned char c : v) { h += d[c >> 4]; h += d[c & 15]; }
    return h;
  }
  static std::string unhex(const std::string &h, size_t fixed) {
    std::string v(fixed, '\0');
    auto nib = [](char c) { return c >= 'a' ? c - 'a' + 10 : c >= 'A' ? c - 'A' + 10 : c - '0'; };
    for(size_t i = 0; i + 1 < h.size() && i / 2 < fixed; i += 2) v[i / 2] = (char)((nib(h[i]) << 4) | nib(h[i + 1]));
    return v;
  }
};

struct Object : public datareel::gxPersistent {
  uint16_t cls = 0;
  std::string event_id;       // the stable id (osa_event_id.h)
  int64_t time_us = 0;        // the event time, UTC microseconds
  int64_t node = 0;           // the writing node (OSA_NODE_ID / host name hash), 1-255
  std::string src;            // the source: file name under its root and the line's byte offset (-1 = none)
  int64_t src_off = -1;
  std::string narrative;      // plain words, built from the members (news_narrative.h)
  // structural, kept in the object's NewsLinks (after its gxObjectHeader, not in the body): the day file address,
  // the parent and the child / sibling chain the tree is walked by; seq = the gxObjectHeader's object id
  int64_t addr = 0, parent = 0, next = 0, first_child = 0, last_child = 0;
  uint64_t seq = 0;
  uint32_t body_cap = 0;      // the body space reserved on disk (Write sets it; Read reads it)
  // The body version of this object: 0 = its class's current one (latest_version, a new object); a body or an export
  // line of an older version keeps that version, so it is written back the same (Visitor::since)
  uint16_t body_ver = 0;
  virtual uint16_t latest_version() const { return 1; }
  uint16_t version() const { return body_ver ? body_ver : latest_version(); }

  explicit Object(uint16_t c) : cls(c) { objectaddress = 0; }
  // gxPersistent can't be copied; an Object copies its members and stays bound to the same POD
  Object(const Object &o) : datareel::gxPersistent() { assign(o); }
  Object &operator=(const Object &o) { if(this != &o) assign(o); return *this; }
  virtual ~Object() {}
  virtual void members(Visitor &v) = 0;
  virtual int64_t capacity() const { return 0; }      // >0: body space reserved so the object can be rewritten in place
  virtual bool grows() const { return false; }       // true: a quarter more than its body, plus 512 bytes, reserved
  // The finder keys the class is indexed under (by_symbol tickers, a by_hotkey key): the store uses them when the
  // writer names none (an import makes the same indexes as the writer did)
  virtual void keys(std::vector<std::string> &symbols, std::string &hotkey) const { (void)symbols; (void)hotkey; }
  void common(Visitor &v) {
    v.str("event_id", event_id); v.i64("time_us", time_us); v.i64("node", node);
    v.str("src", src); v.i64("src_off", src_off);
  }
  // prefix: members that must sit at a fixed place right after the body version (the story roots' vector member)
  virtual void prefix(Visitor &v) { (void)v; }
  void visit(Visitor &v) { prefix(v); common(v); members(v); v.str("narrative", narrative); }

  // ---- the persistent object (gxPersistent; defined in news_store.h) ----
  void Bind(datareel::POD *db) { Connect(db); }
  datareel::gxDatabaseError Write() override;           // a new object at a new address (Alloc)
  datareel::gxDatabaseError Read(datareel::FAU object_address) override;
  int Find() override;                                  // by its event id (the by_event index): 1 = stored
  int Delete() override;                                // never used by the writer (days are append only)
  __UWORD__ ObjectLength() override;                    // gxObjectHeader + NewsLinks + the reserved body
  bool Rewrite(bool quiet = false, bool grow = false);  // the body again in place (it must fit body_cap; grow: else
                                                        // an overflow block, news_store.h)

private:
  void assign(const Object &o) {
    cls = o.cls; event_id = o.event_id; time_us = o.time_us; node = o.node; src = o.src; src_off = o.src_off;
    narrative = o.narrative; addr = o.addr; parent = o.parent; next = o.next; first_child = o.first_child;
    last_child = o.last_child; seq = o.seq; body_cap = o.body_cap; body_ver = o.body_ver;
    pod = o.pod; objectaddress = o.objectaddress;
  }
};

// ---- the day and its sessions ----
struct NewsDay : Object {
  std::string date;           // YYYY-MM-DD (ET)
  int64_t trading = 0;        // 1 = a trading day (not a weekend or holiday)
  int64_t items = 0, versions = 0, hot = 0, runners = 0, techs = 0;
  int64_t explode = 0, up_lot = 0, up_little = 0, down_little = 0, down_lot = 0, dumped = 0;
  int64_t first_us = 0, last_us = 0;
  std::string learn;          // @learn:<day>
  NewsDay() : Object(CLS_DAY) {}
  int64_t capacity() const override { return 4096; }
  void members(Visitor &v) override {
    v.str("date", date); v.i64("trading", trading); v.i64("items", items); v.i64("versions", versions);
    v.i64("hot", hot); v.i64("runners", runners); v.i64("techs", techs);
    v.i64("explode", explode); v.i64("up_lot", up_lot); v.i64("up_little", up_little);
    v.i64("down_little", down_little); v.i64("down_lot", down_lot); v.i64("dumped", dumped);
    v.i64("first_us", first_us); v.i64("last_us", last_us); v.str("learn", learn);
    v.i64("stories", stories); v.i64("world_items", world_items); v.i64("world_events", world_events);
  }
  int64_t stories = 0, world_items = 0, world_events = 0;    // the market branch's stories; the world branch
};

struct NewsSession : Object {
  std::string kind;           // closed (00:00-04:00), pre, regular, post, evening (20:00-24:00)
  int64_t start_us = 0, end_us = 0;
  int64_t items = 0, hot = 0, runners = 0;
  int64_t explode = 0, up_lot = 0, up_little = 0, down_little = 0, down_lot = 0, dumped = 0;
  std::string learn;          // @learn:<day>:<pre|regular|post> (closed / evening: the next session's, in trades_in)
  NewsSession() : Object(CLS_SESSION) {}
  int64_t capacity() const override { return 4096; }
  void members(Visitor &v) override {
    v.str("kind", kind); v.i64("start_us", start_us); v.i64("end_us", end_us);
    v.i64("items", items); v.i64("hot", hot); v.i64("runners", runners);
    v.i64("explode", explode); v.i64("up_lot", up_lot); v.i64("up_little", up_little);
    v.i64("down_little", down_little); v.i64("down_lot", down_lot); v.i64("dumped", dumped);
    v.str("learn", learn); v.i64("stories", stories);
  }
  int64_t stories = 0;        // market stories that started in the session
};

// ---- news ----
struct NewsItem : Object {
  std::string id;             // the 16 hex digit news id (title + ET day)
  std::string title, summary, url, publisher, kind, rating, rule;
  std::vector<std::string> publishers, apis, tags, symbols, subjects;
  int64_t published_us = 0, fetched_us = 0;
  double conf = 0;
  std::string trades_in;      // <day>:<session> it is traded in (a closed / evening item: the next pre-market)
  std::string branch;         // market / world: where the router put it (once, when it was first read)
  std::string route_rule;     // the rule that placed it: <rule set version>:<rule>, e.g. router:1:company
  Ref story;                  // its MarketStory (market) or WorldEvent (world), the object it hangs under
  explicit NewsItem(uint16_t c = CLS_ITEM) : Object(c) {}
  bool grows() const override { return true; }        // the store adds symbols named in the same fetch in place
  void members(Visitor &v) override {
    v.str("id", id); v.str("title", title); v.str("summary", summary); v.str("url", url);
    v.str("publisher", publisher); v.strs("publishers", publishers); v.strs("apis", apis); v.str("kind", kind);
    v.strs("tags", tags); v.strs("symbols", symbols); v.strs("subjects", subjects);
    v.i64("published_us", published_us); v.i64("fetched_us", fetched_us);
    v.str("rating", rating); v.str("rule", rule); v.f64("conf", conf); v.str("trades_in", trades_in);
    v.str("branch", branch); v.str("route_rule", route_rule); v.ref("story", story);
  }
};

// A world-branch item: the same members as a NewsItem, under its WorldEvent
struct WorldStory : NewsItem {
  WorldStory() : NewsItem(CLS_WORLD_STORY) {}
};

struct SymbolMention : Object {
  std::string ticker;
  int64_t about = 0;          // 1 = the item is about the stock (its subjects), 0 = only mentions it
  Ref item;
  SymbolMention() : Object(CLS_MENTION) {}
  void members(Visitor &v) override { v.str("ticker", ticker); v.i64("about", about); v.ref("item", item); }
  void keys(std::vector<std::string> &symbols, std::string &hotkey) const override { (void)hotkey; symbols.push_back(ticker); }
};

struct Rating : Object {
  std::string rating, rule, by;   // by: rules (the item's own), check (the instant check), recheck (04:00)
  double conf = 0;
  Ref item, check;
  Rating() : Object(CLS_RATING) {}
  void members(Visitor &v) override {
    v.str("rating", rating); v.str("rule", rule); v.str("by", by); v.f64("conf", conf);
    v.ref("item", item); v.ref("check", check);
  }
};

struct ItemVersion : Object {
  std::string what;           // what changed, in words
  std::vector<std::string> apis, symbols;
  std::string rating, rule;
  Ref item;
  ItemVersion() : Object(CLS_VERSION) {}
  void members(Visitor &v) override {
    v.str("what", what); v.strs("apis", apis); v.strs("symbols", symbols); v.str("rating", rating);
    v.str("rule", rule); v.ref("item", item);
  }
};

// ---- the hot list ----
struct HotEntry : Object {
  std::string key, symbol, rating, rule, liquidity, requeued_for;
  Ref item;
  double conf = 0, price = 0, avg_volume = 0, float_shares = 0, short_float = 0, market_cap = 0, runway_months = 0;
  double run_prob = -1;       // -1 = none
  int64_t published_us = 0, seen_us = 0, rated_us = 0, checked_us = 0, ordered_us = 0, fresh_at_us = 0;
  int64_t queued = 0, facts = 0;   // facts: 1 once the hot list's facts were read in
  HotEntry() : Object(CLS_HOT) {}
  int64_t capacity() const override { return 4096; }     // filled in as the hot list's facts arrive
  void members(Visitor &v) override {
    v.str("key", key); v.str("symbol", symbol); v.ref("item", item); v.str("rating", rating); v.str("rule", rule);
    v.f64("conf", conf); v.str("liquidity", liquidity); v.f64("price", price); v.f64("avg_volume", avg_volume);
    v.f64("float_shares", float_shares); v.f64("short_float", short_float); v.f64("market_cap", market_cap);
    v.f64("runway_months", runway_months); v.f64("run_prob", run_prob);
    v.i64("published_us", published_us); v.i64("seen_us", seen_us); v.i64("rated_us", rated_us);
    v.i64("checked_us", checked_us); v.i64("ordered_us", ordered_us); v.i64("queued", queued);
    v.i64("fresh_at_us", fresh_at_us); v.str("requeued_for", requeued_for); v.i64("facts", facts);
  }
  void keys(std::vector<std::string> &symbols, std::string &hotkey) const override { symbols.push_back(symbol); hotkey = key; }
};

struct HotEvent : Object {
  std::string event;          // checked, ordered, requeued, dropped, expired, refreshed
  std::string symbol, rating, rating_after, verdict, mode, stage;
  int64_t shares = 0;
  Ref hot;
  HotEvent() : Object(CLS_HOT_EVENT) {}
  void members(Visitor &v) override {
    v.str("event", event); v.str("symbol", symbol); v.str("rating", rating); v.str("rating_after", rating_after);
    v.str("verdict", verdict); v.str("mode", mode); v.i64("shares", shares); v.str("stage", stage); v.ref("hot", hot);
  }
  void keys(std::vector<std::string> &symbols, std::string &hotkey) const override { (void)hotkey; symbols.push_back(symbol); }
};

struct InstantCheck : Object {
  std::string symbol, verdict, rating_before, rating_after, quote_source, provisional_why;
  std::vector<std::string> reasons;
  double points = 0, quote_last = 0, quote_vwap = 0, quote_volume = 0, seconds = 0;
  int64_t quote_us = 0, provisional = 0;
  Ref hot;
  InstantCheck() : Object(CLS_CHECK) {}
  void members(Visitor &v) override {
    v.str("symbol", symbol); v.str("verdict", verdict); v.str("rating_before", rating_before);
    v.str("rating_after", rating_after); v.f64("points", points); v.strs("reasons", reasons);
    v.str("quote_source", quote_source); v.f64("quote_last", quote_last); v.f64("quote_vwap", quote_vwap);
    v.f64("quote_volume", quote_volume); v.i64("quote_us", quote_us); v.f64("seconds", seconds);
    v.i64("provisional", provisional); v.str("provisional_why", provisional_why); v.ref("hot", hot);
  }
  void keys(std::vector<std::string> &symbols, std::string &hotkey) const override { (void)hotkey; symbols.push_back(symbol); }
};

struct TechCheckSnapshot : Object {
  std::string symbol, phase, run_stamp, list, checks, passed, reasons, refusal;
  int64_t rank = 0, pass = 0;
  double score = 0, news_points = 0, tech_points = 0;
  Ref hot;
  std::string decision;       // @learn:<day>:<session>:run:<stamp>:decision:<TICKER>
  TechCheckSnapshot() : Object(CLS_TECH) {}
  void members(Visitor &v) override {
    v.str("symbol", symbol); v.str("phase", phase); v.str("run_stamp", run_stamp); v.str("list", list);
    v.i64("rank", rank); v.str("checks", checks); v.i64("pass", pass); v.str("passed", passed);
    v.str("reasons", reasons); v.str("refusal", refusal); v.f64("score", score);
    v.f64("news_points", news_points); v.f64("tech_points", tech_points); v.ref("hot", hot); v.str("decision", decision);
  }
  void keys(std::vector<std::string> &symbols, std::string &hotkey) const override { (void)hotkey; symbols.push_back(symbol); }
};

struct Runner : Object {
  std::string symbol, phase, reasons;
  double score = 0, gain_pct = 0, last = 0, prev_close = 0, session_volume = 0, best_gain_pct = 0;
  int64_t first_us = 0, last_us = 0, seen = 0;
  std::vector<std::string> items;     // event ids of the day's items about it, newest first (at most 5)
  Runner() : Object(CLS_RUNNER) {}
  int64_t capacity() const override { return 2048; }     // updated in place while it keeps running
  void members(Visitor &v) override {
    v.str("symbol", symbol); v.str("phase", phase); v.str("reasons", reasons); v.f64("score", score);
    v.f64("gain_pct", gain_pct); v.f64("best_gain_pct", best_gain_pct); v.f64("last", last);
    v.f64("prev_close", prev_close); v.f64("session_volume", session_volume);
    v.i64("first_us", first_us); v.i64("last_us", last_us); v.i64("seen", seen); v.strs("items", items);
  }
  void keys(std::vector<std::string> &symbols, std::string &hotkey) const override { (void)hotkey; symbols.push_back(symbol); }
};

// ----------------------------------------------------------- //
// News learning (class ids 20-29; docs/design/osa_news_oodb.md, step
// 2). One database day per learned trading day (the learn job's
// 'day'). Each class has three member groups:
//   derived()  members that are not fields of the learn record
//              (direction, references to other objects)
//   record()   the record's fields that learning reads, a query
//              filters on or the narrative names, as typed members
//              named like the field (numbers: NaN = null; flags: -1 =
//              absent); the record's crowded / bot_trap / regime tags
//   facts      every other field the schema allows (FACTS_ALLOWED in
//              news_learn_db.cpp), as typed named facts: numbers,
//              texts and flags, nested fields a.b, list items a[i]
// so the record is rebuilt field for field (parity). `absent` lists
// the record() members the record did not have; `revisions` keep a
// superseded line of the same key (its time and changed fields).
// ----------------------------------------------------------- //
struct LearnObject : Object {
  std::vector<std::string> learn_keys;  // the learn job's record key(s) this object holds
  std::string symbol, session, day;
  std::string price_bucket, rating, rule, source;
  double float_shares = 0, short_float = 0, market_cap = 0;
  int64_t crowded = -1, bot_trap = -1;  // the record's crowded-group and bot-trap tags (-1 = not tagged)
  std::string regime;                   // the market regime tag ('' = not tagged)
  std::vector<std::string> absent;      // record() members the record did not have
  std::vector<std::string> nulls;       // record() members that were null in the record
  std::vector<std::string> num_names, text_names, flag_names;
  std::vector<double> nums, flags;
  std::vector<std::string> texts;
  std::vector<double> rev_times;        // superseded lines of the same key: when (UTC us) ...
  std::vector<std::string> rev_changes; // ... and what they said: "<rev>:<field>=<old value>"
  explicit LearnObject(uint16_t c) : Object(c) {}
  bool grows() const override { return true; }        // a record learned again is rewritten in place
  void keys(std::vector<std::string> &symbols, std::string &hotkey) const override {
    (void)hotkey; if(!symbol.empty()) symbols.push_back(symbol);
  }
  virtual void derived(Visitor &v) { (void)v; }
  virtual void own(Visitor &v) = 0;     // the class's own record() members
  void record(Visitor &v) {             // every record() member (the common ones first)
    v.str("symbol", symbol); v.str("session", session); v.str("day", day); v.str("price_bucket", price_bucket);
    v.str("rating", rating); v.str("rule", rule); v.str("source", source); v.f64("float_shares", float_shares);
    v.f64("short_float", short_float); v.f64("market_cap", market_cap); v.flag("crowded", crowded);
    v.flag("bot_trap", bot_trap); v.str("regime", regime);
    own(v);
  }
  void members(Visitor &v) override {
    v.strs("keys", learn_keys);
    derived(v);
    record(v);
    v.strs("absent", absent); v.strs("nulls", nulls);
    v.strs("num_names", num_names); v.f64s("nums", nums); v.strs("text_names", text_names); v.strs("texts", texts);
    v.strs("flag_names", flag_names); v.f64s("flags", flags);
    v.f64s("rev_times", rev_times); v.strs("rev_changes", rev_changes);
  }
  // a fact by name (NaN / "" / -1 when it is not there)
  double num(const std::string &n) const {
    for(size_t i = 0; i < num_names.size(); i++) if(num_names[i] == n) return nums[i];
    return std::numeric_limits<double>::quiet_NaN();
  }
  std::string text(const std::string &n) const {
    for(size_t i = 0; i < text_names.size(); i++) if(text_names[i] == n) return texts[i];
    return "";
  }
  int fact_flag(const std::string &n) const {
    for(size_t i = 0; i < flag_names.size(); i++) if(flag_names[i] == n) return flags[i] != 0 ? 1 : 0;
    return -1;
  }
};

struct LearnDay : Object {
  std::string date;
  int64_t runners = 0, dumps = 0, signals = 0, misses = 0, false_alarms = 0, closed_items = 0, item_outcomes = 0,
          phrases = 0, stack_events = 0, priors = 0, revised = 0;
  std::string news_day;                 // @news:<day>: that day's news object database root
  std::vector<std::string> unknown_fields;   // record fields the schema does not allow: refused ("<type>.<field>")
  LearnDay() : Object(CLS_LEARN_DAY) {}
  int64_t capacity() const override { return 4096; }
  void members(Visitor &v) override {
    v.str("date", date); v.i64("runners", runners); v.i64("dumps", dumps); v.i64("signals", signals);
    v.i64("misses", misses); v.i64("false_alarms", false_alarms); v.i64("closed_items", closed_items);
    v.i64("item_outcomes", item_outcomes); v.i64("phrases", phrases); v.i64("stack_events", stack_events);
    v.i64("priors", priors); v.i64("revised", revised); v.str("news_day", news_day);
    v.strs("unknown_fields", unknown_fields);
  }
};

// A stock that ran (or dumped) in a session
struct RunnerCase : LearnObject {
  std::string direction;                // up (runner) / down (dump)
  Ref news_runner;                      // the news database's Runner of that day, when it saw it
  std::string label, first5, first5_et, first10_et, peak, peak_et, caught_by, ledger_status;
  double extreme_pct = 0, peak_pct = 0, dollars = 0, volume = 0, avg_volume = 0, ref = 0;
  double lead_min = 0, hot_lead_min = 0, sip_lead_min = 0, news_count = 0, mention_count = 0;
  int64_t caught = -1;
  std::vector<std::string> news_rules, news_ratings, caught_by_all;
  RunnerCase() : LearnObject(CLS_RUNNER_CASE) {}
  void derived(Visitor &v) override { v.str("direction", direction); v.ref("news_runner", news_runner); }
  void own(Visitor &v) override {
    v.str("label", label); v.str("first5", first5); v.str("first5_et", first5_et); v.str("first10_et", first10_et);
    v.str("peak", peak); v.str("peak_et", peak_et); v.f64("extreme_pct", extreme_pct); v.f64("peak_pct", peak_pct);
    v.f64("dollars", dollars); v.f64("volume", volume); v.f64("avg_volume", avg_volume); v.f64("ref", ref);
    v.flag("caught", caught); v.str("caught_by", caught_by); v.strs("caught_by_all", caught_by_all);
    v.f64("lead_min", lead_min); v.f64("hot_lead_min", hot_lead_min); v.f64("sip_lead_min", sip_lead_min);
    v.f64("news_count", news_count); v.f64("mention_count", mention_count); v.strs("news_rules", news_rules);
    v.strs("news_ratings", news_ratings); v.str("ledger_status", ledger_status);
  }
};

// A news item that preceded a move
struct Signal : LearnObject {
  Ref item_ref, runner;                 // the NewsItem (news database, its publish day) and the RunnerCase
  std::string item, runner_key, title, publisher, published, fetched, hot_why_not;
  double minutes_before_first5 = 0, conf = 0, conf_cal = 0;
  std::vector<std::string> sources;
  Signal() : LearnObject(CLS_SIGNAL) {}
  void derived(Visitor &v) override { v.ref("item_ref", item_ref); v.ref("runner", runner); }
  void own(Visitor &v) override {
    v.str("item", item); v.str("runner_key", runner_key); v.str("title", title); v.str("publisher", publisher);
    v.str("published", published); v.str("fetched", fetched); v.f64("minutes_before_first5", minutes_before_first5);
    v.f64("conf", conf); v.f64("conf_cal", conf_cal); v.strs("sources", sources); v.str("hot_why_not", hot_why_not);
  }
};

// A runner the news stack did not flag
struct Miss : LearnObject {
  Ref runner;
  std::string reason, detail, stage, runner_key, first5;
  double peak_pct = 0;
  Miss() : LearnObject(CLS_MISS) {}
  void derived(Visitor &v) override { v.ref("runner", runner); }
  void own(Visitor &v) override {
    v.str("reason", reason); v.str("detail", detail); v.str("stage", stage); v.str("runner_key", runner_key);
    v.str("first5", first5); v.f64("peak_pct", peak_pct);
  }
};

// An up-rated item with no move
struct FalseAlarm : LearnObject {
  Ref item_ref;
  std::string time, title, stage;
  int64_t queued = -1;
  double max_up_60 = 0, max_up_close = 0;
  FalseAlarm() : LearnObject(CLS_FALSE_ALARM) {}
  void derived(Visitor &v) override { v.ref("item_ref", item_ref); }
  void own(Visitor &v) override {
    v.str("time", time); v.str("title", title); v.str("stage", stage); v.flag("queued", queued);
    v.f64("max_up_60", max_up_60); v.f64("max_up_close", max_up_close);
  }
};

// An overnight / weekend item and the next session's outcome
struct ClosedItem : LearnObject {
  Ref item_ref;
  Ref next_session;                     // the news database's pre-market session it traded in
  std::string item, published, publisher, pub_slot, pub_weekday, title;
  double conf = 0, conf_cal = 0, pub_hour_et = 0, n_sources = 0, n_stories = 0, prev_close = 0, prior_move_pct = 0;
  double ran = 0, dumped = 0, moved = 0, gap_pct = 0, pre_high_pct = 0, pre_low_pct = 0, pre_dollars = 0,
         close_pct = 0, day_high_pct = 0, day_low_pct = 0;
  int64_t traded_pre = -1, offering = -1, opinion = -1, quote_page = -1, reverse_split = -1, all_cash = -1;
  ClosedItem() : LearnObject(CLS_CLOSED_ITEM) {}
  void derived(Visitor &v) override { v.ref("item_ref", item_ref); v.ref("next_session", next_session); }
  void own(Visitor &v) override {
    v.str("item", item); v.str("published", published); v.str("publisher", publisher); v.str("pub_slot", pub_slot);
    v.str("pub_weekday", pub_weekday); v.str("title", title); v.f64("conf", conf); v.f64("conf_cal", conf_cal);
    v.f64("pub_hour_et", pub_hour_et); v.f64("n_sources", n_sources); v.f64("n_stories", n_stories);
    v.f64("prev_close", prev_close); v.f64("prior_move_pct", prior_move_pct); v.flag("traded_pre", traded_pre);
    v.f64("ran", ran); v.f64("dumped", dumped); v.f64("moved", moved); v.f64("gap_pct", gap_pct);
    v.f64("pre_high_pct", pre_high_pct); v.f64("pre_low_pct", pre_low_pct); v.f64("pre_dollars", pre_dollars);
    v.f64("close_pct", close_pct); v.f64("day_high_pct", day_high_pct); v.f64("day_low_pct", day_low_pct);
    v.flag("offering", offering); v.flag("opinion", opinion); v.flag("quote_page", quote_page);
    v.flag("reverse_split", reverse_split); v.flag("all_cash", all_cash);
  }
};

// A phrase's day: how often it appeared and what the stocks did
struct PhraseStat : Object {
  std::string phrase;
  int64_t n = 0, up = 0, down = 0;
  double sum_move = 0;
  std::vector<std::string> items;       // the first item ids (16 hex) that had it (at most 20)
  int64_t items_total = 0;
  PhraseStat() : Object(CLS_PHRASE_STAT) {}
  bool grows() const override { return true; }
  void members(Visitor &v) override {
    v.str("phrase", phrase); v.i64("n", n); v.i64("up", up); v.i64("down", down); v.f64("sum_move", sum_move);
    v.strs("items", items); v.i64("items_total", items_total);
  }
};

// The priors table learned that night (P(run), P(move), P(dump) by factor and bucket)
struct Priors : Object {
  std::string updated;
  double items = 0, nights = 0, prior_weight = 0, base_ran = 0, base_moved = 0, base_dumped = 0;
  std::vector<std::string> outcome, factor, bucket;     // one row each
  std::vector<double> n, k, p, raw, lift, ci_lo, ci_hi;
  std::vector<std::string> num_names;   // the rest (backtest, ...) as named numbers / texts
  std::vector<double> nums;
  std::vector<std::string> text_names, texts;
  Priors() : Object(CLS_PRIORS) {}
  bool grows() const override { return true; }
  void members(Visitor &v) override {
    v.str("updated", updated); v.f64("items", items); v.f64("nights", nights); v.f64("prior_weight", prior_weight);
    v.f64("base_ran", base_ran); v.f64("base_moved", base_moved); v.f64("base_dumped", base_dumped);
    v.strs("outcome", outcome); v.strs("factor", factor); v.strs("bucket", bucket); v.f64s("n", n); v.f64s("k", k);
    v.f64s("p", p); v.f64s("raw", raw); v.f64s("lift", lift); v.f64s("ci_lo", ci_lo); v.f64s("ci_hi", ci_hi);
    v.strs("num_names", num_names); v.f64s("nums", nums); v.strs("text_names", text_names); v.strs("texts", texts);
  }
};

// What a stock did after an item (the learn job's news record) and the item's phrases (its phrase_item record,
// whose own fields are kept as facts under ph.)
struct ItemOutcome : LearnObject {
  Ref item_ref;
  std::string item, kind, published, fetched, publisher, title, runner_session;
  double conf = 0, conf_cal = 0, n_sources = 0, runner = 0, runner_day = 0, already_running = 0, dump = 0,
         lead_to_first5_min = 0, fetch_lag_min = 0, f_ret_5 = 0, maxup_30 = 0, f_rvol_5 = 0;
  std::vector<std::string> phrases;     // from the phrase_item record
  ItemOutcome() : LearnObject(CLS_ITEM_OUTCOME) {}
  void derived(Visitor &v) override { v.ref("item_ref", item_ref); v.strs("phrases_of_item", phrases); }
  void own(Visitor &v) override {
    v.str("item", item); v.str("kind", kind); v.str("published", published); v.str("fetched", fetched);
    v.str("publisher", publisher); v.str("title", title); v.str("runner_session", runner_session);
    v.f64("conf", conf); v.f64("conf_cal", conf_cal); v.f64("n_sources", n_sources); v.f64("runner", runner);
    v.f64("runner_day", runner_day); v.f64("already_running", already_running); v.f64("dump", dump);
    v.f64("lead_to_first5_min", lead_to_first5_min); v.f64("fetch_lag_min", fetch_lag_min); v.f64("f_ret_5", f_ret_5);
    v.f64("maxup_30", maxup_30); v.f64("f_rvol_5", f_rvol_5);
  }
};

// The news stack's own observations: a volume surge, an instant check, a hot / queue action
struct StackEvent : LearnObject {
  std::string type;                     // surge, check, action
  Ref item_ref;
  std::string item, kind, time, stage, title, list, s5_et;
  int64_t queued = -1, ran = -1, provisional = -1;
  double has_news = 0, runner = 0, s5_up = 0, lag_sec = 0, lead_min = 0, va5 = 0, shadow_lag_sec = 0,
         shadow_va5 = 0, max_up_close = 0, rank = 0;
  StackEvent() : LearnObject(CLS_STACK_EVENT) {}
  void derived(Visitor &v) override { v.str("type", type); v.ref("item_ref", item_ref); }
  void own(Visitor &v) override {
    v.str("item", item); v.str("kind", kind); v.str("time", time); v.str("stage", stage); v.str("title", title);
    v.str("list", list); v.flag("queued", queued); v.flag("ran", ran); v.flag("provisional", provisional);
    v.f64("has_news", has_news); v.f64("runner", runner); v.str("s5_et", s5_et); v.f64("s5_up", s5_up);
    v.f64("lag_sec", lag_sec); v.f64("lead_min", lead_min); v.f64("va5", va5); v.f64("shadow_lag_sec", shadow_lag_sec);
    v.f64("shadow_va5", shadow_va5); v.f64("max_up_close", max_up_close); v.f64("rank", rank);
  }
};

// ----------------------------------------------------------- //
// The market branch's stories and the world branch
// (docs/design/osa_news_branches.md). A story is formed by fixed,
// versioned rules (news_route.h); merges are recorded on the stories,
// items are never moved or rewritten for them. Market reactions are
// references into the bar store (osa_market), not copies: "<store>:
// <SYMBOL>:<timeframe>:<from_us>:<to_us>".
// ----------------------------------------------------------- //
struct MarketStory : Object {
  std::string symbol;                   // the company the story is about (its first item's first subject)
  std::string rule;                     // the story rule set that formed it (story:1)
  int64_t first_us = 0, last_us = 0;    // its first and last item times
  int64_t items = 0;
  std::string best_rating;              // the strongest rating its items had
  std::vector<std::string> rating_history;   // "<HH:MM ET> <rating>" as it changed (at most 20)
  std::vector<std::string> sources;     // the APIs / publishers its items came from
  std::vector<std::string> key_words;   // the words the story rule matches items on (from the titles)
  std::string title;                    // its first item's title
  std::vector<std::string> merged_from; // stories that joined this one (event ids)
  std::string merged_into;              // the story this one joined ('' = active)
  std::vector<std::string> split_from;  // reserved: story:1 makes no splits
  Ref follows;                          // the same development's story of an earlier day
  // what happened next (filled when the bars are read; NaN = not yet): moves from the first item's price
  double move_5 = 0, move_30 = 0, move_60 = 0, move_close = 0;
  int64_t sip_listed = -1, traded = -1; // -1 = not known yet
  std::string result;
  // body version 2 (11/15, the owner: "Send vectors inside objects"): the root's story vector as a DataReel 7.4
  // vector member (gxVectorIndex::MakeMember: "GXVM", type, dim, spec CRC, the floats) then its 3 index tags (session,
  // kind / category, yyyymmdd; u32 each), at a fixed place: right after the body version, so the day's .vix is
  // derived from the records (gxvmember "member=offset:N"; osa_news_db --rebuild-vectors). All zero = no vector.
  std::string vec;
  static size_t vec_bytes() { return 12 + 4 * newsvec::MARKET_DIM() + 12; }
  MarketStory() : Object(CLS_MARKET_STORY) {
    move_5 = move_30 = move_60 = move_close = std::numeric_limits<double>::quiet_NaN();
  }
  uint16_t latest_version() const override { return 2; }
  void prefix(Visitor &v) override { if(v.since(2, "vector")) v.bytes("vector", vec, vec_bytes()); }
  int64_t capacity() const override { return 6144 + 512; }    // rewritten in place as items join
  void keys(std::vector<std::string> &symbols, std::string &hotkey) const override {
    (void)hotkey; if(!symbol.empty()) symbols.push_back(symbol);
  }
  void members(Visitor &v) override {
    v.str("symbol", symbol); v.str("rule", rule); v.i64("first_us", first_us); v.i64("last_us", last_us);
    v.i64("items", items); v.str("best_rating", best_rating); v.strs("rating_history", rating_history);
    v.strs("sources", sources); v.strs("key_words", key_words); v.str("title", title);
    v.strs("merged_from", merged_from); v.str("merged_into", merged_into); v.strs("split_from", split_from);
    v.ref("follows", follows); v.f64("move_5", move_5); v.f64("move_30", move_30); v.f64("move_60", move_60);
    v.f64("move_close", move_close); v.i64("sip_listed", sip_listed); v.i64("traded", traded); v.str("result", result);
  }
};

// The stock's price and volume path after a story's first item: per window, a reference into the bar store
struct Reaction : Object {
  std::string symbol;
  int64_t from_us = 0;                  // the first item's time
  std::vector<std::string> windows;     // 5m, 30m, 60m, close
  std::vector<std::string> bars;        // one bar-store reference per window
  std::vector<double> moves, volumes;   // filled from the bars (NaN = not read yet, or no bars: see fill)
  // body version 2 (the reaction-fill pass, 11/13): one character per window, '.' not read yet, 'y' read from the
  // bars, 'n' read and the bar store had no bars for it (its move stays NaN for good); filled_us = the last fill
  std::string fill;
  int64_t filled_us = 0;
  Reaction() : Object(CLS_REACTION) {}
  bool grows() const override { return true; }
  uint16_t latest_version() const override { return 2; }
  void members(Visitor &v) override {
    v.str("symbol", symbol); v.i64("from_us", from_us); v.strs("windows", windows); v.strs("bars", bars);
    v.f64s("moves", moves); v.f64s("volumes", volumes);
    if(v.since(2, "fill")) { v.str("fill", fill); v.i64("filled_us", filled_us); }
  }
};

// A link from a market story to another object, by event id: a world event, an anomaly event, a learning Decision,
// a trade, or an earlier day's story it follows
struct Link : Object {
  std::string relation;                 // world_event, follows, anomaly, decision, trade
  Ref target;
  std::string why;                      // the rule that made it
  explicit Link(uint16_t c = CLS_LINK) : Object(c) {}
  void members(Visitor &v) override { v.str("relation", relation); v.ref("target", target); v.str("why", why); }
};

struct WorldLink : Link {
  WorldLink() : Link(CLS_WORLD_LINK) {}
};

// The world branch's day: the calendar and the entry point (the day's macro calendar when a calendar source exists)
struct WorldDay : Object {
  std::string date;
  int64_t events = 0, items = 0;
  std::vector<std::string> categories;  // "<category> <events>"
  std::vector<std::string> calendar;    // scheduled releases and meetings ("<HH:MM> <what>"); empty: no calendar source yet
  WorldDay() : Object(CLS_WORLD_DAY) {}
  int64_t capacity() const override { return 4096; }
  void members(Visitor &v) override {
    v.str("date", date); v.i64("events", events); v.i64("items", items); v.strs("categories", categories);
    v.strs("calendar", calendar);
  }
};

// One world development, the root of its items: "Fed cuts 25 bp", "tariffs on EU autos announced"
struct WorldEvent : Object {
  std::string category;                 // policy, data, trade, conflict, disaster, energy, credit, politics, markets
  std::string rule;                     // the event rule set that formed it (world:1)
  std::vector<std::string> regions;
  int64_t scheduled = 0;                // 1 = a scheduled release or meeting
  double surprise = 0;                  // actual vs expected where there is one (NaN = none)
  int64_t first_us = 0, last_us = 0, items = 0;
  std::string impact;                   // low, medium, high (its ImpactRating)
  std::vector<std::string> key_words;
  std::string title;
  std::vector<std::string> sources;
  std::vector<std::string> merged_from;
  std::string merged_into;
  Ref follows;                          // an earlier day's event it follows ("second rate cut")
  std::string reaction_summary;         // filled when the bars are read
  // body version 2 (11/15, the owner: "Send vectors inside objects"): the root's story vector as a DataReel 7.4
  // vector member (gxVectorIndex::MakeMember: "GXVM", type, dim, spec CRC, the floats) then its 3 index tags (session,
  // kind / category, yyyymmdd; u32 each), at a fixed place: right after the body version, so the day's .vix is
  // derived from the records (gxvmember "member=offset:N"; osa_news_db --rebuild-vectors). All zero = no vector.
  std::string vec;
  static size_t vec_bytes() { return 12 + 4 * newsvec::WORLD_DIM() + 12; }
  WorldEvent() : Object(CLS_WORLD_EVENT) { surprise = std::numeric_limits<double>::quiet_NaN(); }
  uint16_t latest_version() const override { return 2; }
  void prefix(Visitor &v) override { if(v.since(2, "vector")) v.bytes("vector", vec, vec_bytes()); }
  int64_t capacity() const override { return 6144 + 512; }
  void members(Visitor &v) override {
    v.str("category", category); v.str("rule", rule); v.strs("regions", regions); v.i64("scheduled", scheduled);
    v.f64("surprise", surprise); v.i64("first_us", first_us); v.i64("last_us", last_us); v.i64("items", items);
    v.str("impact", impact); v.strs("key_words", key_words); v.str("title", title); v.strs("sources", sources);
    v.strs("merged_from", merged_from); v.str("merged_into", merged_into); v.ref("follows", follows);
    v.str("reaction_summary", reaction_summary);
  }
};

// A country, central bank, company, commodity or currency a world event names
struct Entity : Object {
  std::string kind;                     // country, central_bank, company, commodity, currency, index
  std::string name;
  std::string ticker;                   // a company's or an instrument's symbol (the finder key), else ''
  Entity() : Object(CLS_ENTITY) {}
  void keys(std::vector<std::string> &symbols, std::string &hotkey) const override {
    (void)hotkey; if(!ticker.empty()) symbols.push_back(ticker);
  }
  void members(Visitor &v) override { v.str("kind", kind); v.str("name", name); v.str("ticker", ticker); }
};

// How big we rated a world event, and how that changed
struct ImpactRating : Object {
  std::string impact;                   // low, medium, high
  std::string rule;                     // impact:1:<why>
  std::vector<std::string> history;     // "<HH:MM ET> <impact> <why>"
  ImpactRating() : Object(CLS_IMPACT) {}
  int64_t capacity() const override { return 2048; }
  void members(Visitor &v) override { v.str("impact", impact); v.str("rule", rule); v.strs("history", history); }
};

// The market's reaction to a world event: SPY, QQQ, sectors, VIX, rates, oil, gold, the dollar, crypto, as bar-store
// references per window
struct MarketReaction : Object {
  int64_t from_us = 0;
  std::vector<std::string> instruments; // the symbols watched
  std::vector<std::string> windows;     // 5m, 30m, 60m, session, next_day
  std::vector<std::string> bars;        // instrument x window references into the bar store
  std::vector<double> moves;            // filled from the bars (NaN = not read yet, or no bars: see fill)
  std::string fill;                     // body version 2: one character per bar reference, as Reaction's
  int64_t filled_us = 0;
  MarketReaction() : Object(CLS_MARKET_REACTION) {}
  bool grows() const override { return true; }
  uint16_t latest_version() const override { return 2; }
  void members(Visitor &v) override {
    v.i64("from_us", from_us); v.strs("instruments", instruments); v.strs("windows", windows); v.strs("bars", bars);
    v.f64s("moves", moves);
    if(v.since(2, "fill")) { v.str("fill", fill); v.i64("filled_us", filled_us); }
  }
};

// ----------------------------------------------------------- //
// The calendar branch: what is scheduled for the day, written days
// ahead from the calendar files (python osa_news.calendar), the newest
// state of each entry rewritten in place (status, actual, surprise,
// revisions). Consensus stays NaN with source "none" until a licensed
// feed has it; earnings use their source's estimate.
// ----------------------------------------------------------- //
struct CalendarDay : Object {
  std::string date;
  int64_t entries = 0, macro = 0, central_bank = 0, earnings = 0, released = 0, postponed = 0;
  CalendarDay() : Object(CLS_CALENDAR_DAY) {}
  int64_t capacity() const override { return 2048; }
  void members(Visitor &v) override {
    v.str("date", date); v.i64("entries", entries); v.i64("macro", macro); v.i64("central_bank", central_bank);
    v.i64("earnings", earnings); v.i64("released", released); v.i64("postponed", postponed);
  }
};

struct CalendarEntry : Object {
  std::string cal_id;                   // the calendar file's id: cal:<day>:<kind>:<slug>
  std::string kind;                     // macro_release, central_bank, earnings
  std::string name, agency, symbol, country, period, importance, event;
  int64_t indicator = 0;                // 1 = one indicator of a release (its own entry), 0 = the release itself
  std::string time_et, time_firm, session;
  int64_t scheduled_us = 0;             // its time (UTC us), 0 = date only
  double consensus = 0, prior = 0, actual = 0, surprise = 0, typical_move = 0, revenue_estimate = 0, revenue_actual = 0;
  std::string consensus_source, actual_source, unit, surprise_basis, cross_checked;
  std::string status;                   // scheduled, released, postponed, unconfirmed, cancelled
  std::vector<std::string> sources;
  std::vector<std::string> revisions;   // "<at> <field>: <old> (<old source>) -> <new> (<new source>)"
  CalendarEntry() : Object(CLS_CALENDAR_ENTRY) {
    consensus = prior = actual = surprise = typical_move = revenue_estimate = revenue_actual =
      std::numeric_limits<double>::quiet_NaN();
  }
  int64_t capacity() const override { return 4096; }    // rewritten in place as its state changes
  void keys(std::vector<std::string> &symbols, std::string &hotkey) const override {
    (void)hotkey; if(!symbol.empty()) symbols.push_back(symbol);
  }
  void members(Visitor &v) override {
    v.str("cal_id", cal_id); v.str("kind", kind); v.str("name", name); v.str("agency", agency); v.str("symbol", symbol);
    v.str("country", country); v.str("period", period); v.str("importance", importance); v.str("event", event);
    v.i64("indicator", indicator); v.str("time_et", time_et); v.str("time_firm", time_firm); v.str("session", session);
    v.i64("scheduled_us", scheduled_us); v.f64("consensus", consensus); v.str("consensus_source", consensus_source);
    v.f64("prior", prior); v.f64("actual", actual); v.str("actual_source", actual_source); v.str("unit", unit);
    v.f64("surprise", surprise); v.str("surprise_basis", surprise_basis); v.f64("typical_move", typical_move);
    v.f64("revenue_estimate", revenue_estimate); v.f64("revenue_actual", revenue_actual);
    v.str("cross_checked", cross_checked); v.str("status", status); v.strs("sources", sources);
    v.strs("revisions", revisions);
  }
};

inline std::unique_ptr<Object> make_object(int cls) {
  switch(cls) {
    case CLS_DAY: return std::make_unique<NewsDay>();
    case CLS_SESSION: return std::make_unique<NewsSession>();
    case CLS_ITEM: return std::make_unique<NewsItem>();
    case CLS_MENTION: return std::make_unique<SymbolMention>();
    case CLS_RATING: return std::make_unique<Rating>();
    case CLS_VERSION: return std::make_unique<ItemVersion>();
    case CLS_HOT: return std::make_unique<HotEntry>();
    case CLS_HOT_EVENT: return std::make_unique<HotEvent>();
    case CLS_CHECK: return std::make_unique<InstantCheck>();
    case CLS_TECH: return std::make_unique<TechCheckSnapshot>();
    case CLS_RUNNER: return std::make_unique<Runner>();
    case CLS_LEARN_DAY: return std::make_unique<LearnDay>();
    case CLS_RUNNER_CASE: return std::make_unique<RunnerCase>();
    case CLS_SIGNAL: return std::make_unique<Signal>();
    case CLS_MISS: return std::make_unique<Miss>();
    case CLS_FALSE_ALARM: return std::make_unique<FalseAlarm>();
    case CLS_CLOSED_ITEM: return std::make_unique<ClosedItem>();
    case CLS_PHRASE_STAT: return std::make_unique<PhraseStat>();
    case CLS_PRIORS: return std::make_unique<Priors>();
    case CLS_ITEM_OUTCOME: return std::make_unique<ItemOutcome>();
    case CLS_STACK_EVENT: return std::make_unique<StackEvent>();
    case CLS_MARKET_STORY: return std::make_unique<MarketStory>();
    case CLS_CALENDAR_DAY: return std::make_unique<CalendarDay>();
    case CLS_CALENDAR_ENTRY: return std::make_unique<CalendarEntry>();
    case CLS_REACTION: return std::make_unique<Reaction>();
    case CLS_LINK: return std::make_unique<Link>();
    case CLS_WORLD_DAY: return std::make_unique<WorldDay>();
    case CLS_WORLD_EVENT: return std::make_unique<WorldEvent>();
    case CLS_WORLD_STORY: return std::make_unique<WorldStory>();
    case CLS_ENTITY: return std::make_unique<Entity>();
    case CLS_IMPACT: return std::make_unique<ImpactRating>();
    case CLS_MARKET_REACTION: return std::make_unique<MarketReaction>();
    case CLS_WORLD_LINK: return std::make_unique<WorldLink>();
  }
  return nullptr;
}

// ----------------------------------------------------------- //
// The binary body: little endian, a body version, then the members
// in visiting order (i64 / f64: 8 bytes; a string: u32 length + bytes;
// a list: u32 count + strings; a reference: i64 address + string id)
// ----------------------------------------------------------- //
const uint16_t BODY_VERSION = 1;          // the first body version (a class with later members: latest_version)

struct BinWriter : Visitor {
  std::string out;
  void put(const void *p, size_t n) { out.append((const char *)p, n); }
  void u32(uint32_t v) { put(&v, 4); }
  void i64(const char *, int64_t &v) override { put(&v, 8); }
  void f64(const char *, double &v) override { put(&v, 8); }
  void str(const char *, std::string &v) override { u32((uint32_t)v.size()); put(v.data(), v.size()); }
  void strs(const char *n, std::vector<std::string> &v) override { u32((uint32_t)v.size()); for(auto &s : v) str(n, s); }
  void ref(const char *n, Ref &v) override { i64(n, v.addr); str(n, v.id); }
  void f64s(const char *n, std::vector<double> &v) override { u32((uint32_t)v.size()); for(auto &x : v) f64(n, x); }
  void bytes(const char *, std::string &v, size_t fixed) override { std::string b = v; b.resize(fixed, '\0'); put(b.data(), fixed); }
};

struct BinReader : Visitor {
  const std::string &in;
  size_t pos = 0;
  explicit BinReader(const std::string &s) : in(s) {}
  void get(void *p, size_t n) {
    if(pos + n > in.size()) throw std::runtime_error("object body is short");
    memcpy(p, in.data() + pos, n); pos += n;
  }
  uint32_t u32() { uint32_t v; get(&v, 4); return v; }
  void bytes(const char *, std::string &v, size_t fixed) override { v.assign(fixed, '\0'); get(&v[0], fixed); }
  void i64(const char *, int64_t &v) override { get(&v, 8); }
  void f64(const char *, double &v) override { get(&v, 8); }
  void str(const char *, std::string &v) override {
    uint32_t n = u32();
    if(pos + n > in.size()) throw std::runtime_error("object string is short");
    v.assign(in.data() + pos, n); pos += n;
  }
  void strs(const char *n, std::vector<std::string> &v) override {
    uint32_t c = u32();
    if(c > in.size()) throw std::runtime_error("object list is too long");
    v.resize(c); for(auto &s : v) str(n, s);
  }
  void ref(const char *n, Ref &v) override { i64(n, v.addr); str(n, v.id); }
  void f64s(const char *n, std::vector<double> &v) override {
    uint32_t c = u32();
    if((size_t)c * 8 > in.size()) throw std::runtime_error("object number list is too long");
    v.resize(c); for(auto &x : v) f64(n, x);
  }
};

inline std::string encode(Object &o) {
  BinWriter w;
  uint16_t ver = o.version();
  w.body_ver = ver;
  w.put(&ver, 2);
  o.visit(w);
  return w.out;
}

inline void decode(Object &o, const std::string &body) {
  BinReader r(body);
  uint16_t ver;
  r.get(&ver, 2);
  if(ver < BODY_VERSION || ver > o.latest_version()) throw std::runtime_error("object body version " + std::to_string(ver));
  r.body_ver = ver;
  o.visit(r);
  o.body_ver = ver;
}

// ----------------------------------------------------------- //
// The export line's members: name=value separated by spaces; a string
// is quoted ("...", with \\ \" \t \n \r escaped), a list is [..] of
// quoted strings, a number is bare (doubles with 17 significant
// digits so a round trip is exact), a reference is a local id (a
// number) or @<event id>, or - when empty.
// ----------------------------------------------------------- //
inline std::string quote(const std::string &s) {
  std::string o = "\"";
  for(char c : s) {
    switch(c) {
      case '\\': o += "\\\\"; break; case '"': o += "\\\""; break; case '\t': o += "\\t"; break;
      case '\n': o += "\\n"; break; case '\r': o += "\\r"; break; default: o += c;
    }
  }
  return o + "\"";
}

inline std::string fmt_double(double v) {
  char b[40];
  snprintf(b, sizeof(b), "%.17g", v);
  return b;
}

// addr -> local id inside the day being exported (a reference to an address not there is written as @id)
using LocalIds = std::map<int64_t, int64_t>;

struct TextWriter : Visitor {
  std::string out;
  const LocalIds &lids;
  explicit TextWriter(const LocalIds &l) : lids(l) {}
  void add(const char *n, const std::string &v) { if(!out.empty()) out += ' '; out += n; out += '='; out += v; }
  void i64(const char *n, int64_t &v) override { add(n, std::to_string(v)); }
  void f64(const char *n, double &v) override { add(n, fmt_double(v)); }
  void str(const char *n, std::string &v) override { add(n, quote(v)); }
  void strs(const char *n, std::vector<std::string> &v) override {
    std::string s = "[";
    for(size_t i = 0; i < v.size(); i++) { if(i) s += ','; s += quote(v[i]); }
    add(n, s + "]");
  }
  void ref(const char *n, Ref &v) override {
    if(v.empty()) { add(n, "-"); return; }
    auto it = v.addr ? lids.find(v.addr) : lids.end();
    add(n, it != lids.end() ? std::to_string(it->second) : "@" + v.id);
  }
  void f64s(const char *n, std::vector<double> &v) override {
    std::string s = "[";
    for(size_t i = 0; i < v.size(); i++) { if(i) s += ','; s += fmt_double(v[i]); }
    add(n, s + "]");
  }
};

// Parses an export members field into name -> raw token
inline std::map<std::string, std::string> parse_members(const std::string &s) {
  std::map<std::string, std::string> out;
  size_t i = 0;
  while(i < s.size()) {
    while(i < s.size() && s[i] == ' ') i++;
    size_t eq = s.find('=', i);
    if(eq == std::string::npos) break;
    std::string name = s.substr(i, eq - i);
    size_t j = eq + 1;
    int depth = 0;
    bool inq = false;
    for(; j < s.size(); j++) {
      char c = s[j];
      if(inq) { if(c == '\\') j++; else if(c == '"') inq = false; continue; }
      if(c == '"') inq = true;
      else if(c == '[') depth++;
      else if(c == ']') depth--;
      else if(c == ' ' && depth == 0) break;
    }
    out[name] = s.substr(eq + 1, j - eq - 1);
    i = j;
  }
  return out;
}

inline std::string unquote(const std::string &t) {
  if(t.size() < 2 || t.front() != '"' || t.back() != '"') throw std::runtime_error("not a quoted string: " + t);
  std::string o;
  for(size_t i = 1; i + 1 < t.size(); i++) {
    char c = t[i];
    if(c != '\\') { o += c; continue; }
    char n = t[++i];
    o += n == 't' ? '\t' : n == 'n' ? '\n' : n == 'r' ? '\r' : n;
  }
  return o;
}

// Import: members from an export line; references by local id are resolved through `addrs` (local id -> new address
// in the database being built), and keep their event id from `ids` (local id -> event id)
struct TextReader : Visitor {
  std::map<std::string, std::string> m;
  const std::map<int64_t, int64_t> &addrs;
  const std::map<int64_t, std::string> &ids;
  TextReader(const std::string &members, const std::map<int64_t, int64_t> &a, const std::map<int64_t, std::string> &i)
    : m(parse_members(members)), addrs(a), ids(i) {}
  const std::string &tok(const char *n) {
    auto it = m.find(n);
    if(it == m.end()) throw std::runtime_error(std::string("member ") + n + " is missing");
    return it->second;
  }
  void i64(const char *n, int64_t &v) override { v = std::stoll(tok(n)); }
  void f64(const char *n, double &v) override { v = std::strtod(tok(n).c_str(), nullptr); }
  void str(const char *n, std::string &v) override { v = unquote(tok(n)); }
  void strs(const char *n, std::vector<std::string> &v) override {
    const std::string &t = tok(n);
    v.clear();
    if(t.size() < 2 || t.front() != '[' || t.back() != ']') throw std::runtime_error(std::string("not a list: ") + n);
    size_t i = 1;
    while(i < t.size() - 1) {
      size_t j = i + 1;
      for(; j < t.size() - 1; j++) { if(t[j] == '\\') j++; else if(t[j] == '"') break; }
      v.push_back(unquote(t.substr(i, j - i + 1)));
      i = j + 1;
      if(i < t.size() - 1 && t[i] == ',') i++;
    }
  }
  void ref(const char *n, Ref &v) override {
    const std::string &t = tok(n);
    v = Ref();
    if(t == "-") return;
    if(!t.empty() && t[0] == '@') { v.id = t.substr(1); return; }
    int64_t lid = std::stoll(t);
    auto i = ids.find(lid);
    if(i == ids.end()) throw std::runtime_error(std::string("reference to an unknown local id: ") + t);
    auto a = addrs.find(lid);
    v.id = i->second;
    if(a != addrs.end()) v.addr = a->second;
    else forward = true;                   // an object later in the file: its address is set in a second pass
  }
  void f64s(const char *n, std::vector<double> &v) override {
    const std::string &t = tok(n);
    v.clear();
    if(t.size() < 2 || t.front() != '[' || t.back() != ']') throw std::runtime_error(std::string("not a list: ") + n);
    size_t i = 1;
    while(i < t.size() - 1) {
      size_t j = t.find(',', i);
      if(j == std::string::npos || j > t.size() - 1) j = t.size() - 1;
      v.push_back(std::strtod(t.substr(i, j - i).c_str(), nullptr));
      i = j + 1;
    }
  }
  // a later member is read when the line has it (an older export line: the member's default, and the older version)
  bool since(int ver, const char *name) override {
    if(!m.count(name)) return false;
    if(ver > seen) seen = ver;
    return true;
  }
  int seen = BODY_VERSION;                 // the body version the line's members show (the object's body_ver after it)
  bool forward = false;
};

} // namespace newsdb

#endif
