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
// news_links.h: the cross-database link check (osa_news_db --check).
// Every reference a day holds to an object outside its own file, by
// event id, is resolved in the database the id names:
//
//   news:<day>:...       the news object database
//                        ($OSAvar/osa_news_db/oodb, $OSAdb/news/oodb)
//   newslearn:<day>:...  news learning
//                        ($OSAvar/osa_news_db/learn, $OSAdb/news_learn/oodb)
//   learn:<day>:...      the learning database
//                        ($OSAdb/learning/oodb, $OSAvar/osa_learn_db/oodb)
//
// A reference is a Ref member with no address in this file (another
// day, another database, or a same-day link kept by id), or a string
// member holding "@<event id>" (the learning ids the news objects
// carry before that database's objects are looked up). The target day
// is opened read only and the id looked up in its by_event index (the
// FNV-64 key every OSA object database writes); the object found must
// carry that event id, read from its body, so no class registry is
// needed and the learning database's classes resolve too.
//
// A target that does not resolve is reported, not refused: the other
// databases are written on their own schedule (WARN). Header only.
// ----------------------------------------------------------- //
#ifndef OSA_NEWS_LINKS_H
#define OSA_NEWS_LINKS_H

#include <algorithm>
#include <cstdio>
#include <ctime>
#include <filesystem>
#include <map>
#include <memory>
#include <set>
#include <string>
#include <vector>

#include "gxbtree.h"
#include "gxdbase.h"
#include "osa_event_id.h"
#include "news_objects.h"
#include "news_store.h"

namespace newsdb {

// The database an event id names, and its day ('' when the id names none we know)
inline std::string link_database(const std::string &id, std::string &day) {
  day.clear();
  size_t c = id.find(':');
  if(c == std::string::npos) return "";
  std::string db = id.substr(0, c);
  if(id.size() >= c + 11) day = id.substr(c + 1, 10);
  if(day.size() != 10 || day[4] != '-' || day[7] != '-') { day.clear(); return ""; }
  if(db == "news") return "news";
  if(db == "newslearn") return "news_learn";
  if(db == "learn") return "learning";
  return "";
}

// One day of any OSA object database, read only, for id lookups only.
// 11/20/2026: the index key by the day's version (its commit block, else its data file's head: magic, version):
// version 2 and up = the standard key (osa_std_key.h: the news and news learning days, and every OSA object database
// moved to it), version 1 = the old osadb::KeyData compare (the learning database until its own move)
class IdIndex {
public:
  bool open(const std::string &dir) {
    std::string gxd = dir + "/objects.gxd", btx = dir + "/by_event.btx";
    if(!datareel::gxDatabase::Exists(gxd.c_str()) || !datareel::gxDatabase::Exists(btx.c_str())) return false;
    if(db_.Open(gxd.c_str(), datareel::gxDBASE_READONLY) != datareel::gxDBASE_NO_ERROR) return false;
    uint32_t v = 0;
    if(!layout_version(dir, v)) return false;
    std_ = v >= osakey::STD_KEY_VERSION;
    if(std_) ix_.reset(new datareel::gxBtree(std_type_, ORDER));
    else ix_.reset(new datareel::gxBtree(key_type_, ORDER));
    if(ix_->Open(btx.c_str(), datareel::gxDBASE_READONLY) != datareel::gxDBASE_NO_ERROR) { ix_.reset(); return false; }
    return true;
  }
  // true when an object with exactly this event id is there
  bool has(const std::string &id) {
    if(!ix_) return false;
    if(std_) {
      osakey::StdKey k;
      memset(&k, 0, sizeof(k));
      id_prefix(k, osaid::fnv64(id));
      std::string want((const char *)osakey::prefix_of(k), 16);
      NewsKey key(low_of(k)), cmp;
      for(int f = ix_->PartialFind(key, cmp); f; f = ix_->FindNext(key, cmp)) {
        if(memcmp(osakey::prefix_of(key.d), want.data(), 16) != 0) break;
        if(event_id_at((int64_t)osakey::value_of(key.d)) == id) return true;
      }
      return false;
    }
    osadb::KeyData k;
    memset(&k, 0, sizeof(k));
    id_prefix(k, osaid::fnv64(id));
    std::string want((char *)k.prefix, 16);
    LegacyIxKey key(k), cmp;
    for(int f = ix_->PartialFind(key, cmp); f; f = ix_->FindNext(key, cmp)) {
      if(memcmp(key.d.prefix, want.data(), 16) != 0) break;
      if(event_id_at((int64_t)key.d.fau) == id) return true;
    }
    return false;
  }
  ~IdIndex() { if(ix_) ix_->Close(); db_.Close(); }
private:
  // An object's event id from its body: gxObjectHeader, NewsLinks, then the body (u16 version, [a body version 2
  // story root's fixed vector member: Object::prefix], u32 length, the id)
  std::string event_id_at(int64_t at) {
    datareel::gxObjectHeader oh;
    if(db_.Read(&oh, sizeof(oh), (datareel::FAU_t)at) != datareel::gxDBASE_NO_ERROR) return "";
    datareel::FAU_t p = (datareel::FAU_t)at + (datareel::FAU_t)sizeof(datareel::gxObjectHeader) + (datareel::FAU_t)sizeof(NewsLinks);
    uint16_t ver = 0;
    uint32_t len = 0;
    if(db_.Read(&ver, 2, p) != datareel::gxDBASE_NO_ERROR) return "";
    datareel::FAU_t q = p + 2;
    if(ver >= 2 && (__LLWORD__)oh.ClassID == (__LLWORD__)CLS_MARKET_STORY) q += (datareel::FAU_t)MarketStory::vec_bytes();
    else if(ver >= 2 && (__LLWORD__)oh.ClassID == (__LLWORD__)CLS_WORLD_EVENT) q += (datareel::FAU_t)WorldEvent::vec_bytes();
    if(db_.Read(&len, 4, q) != datareel::gxDBASE_NO_ERROR || len > 4096) return "";
    std::string s(len, '\0');
    if(len && db_.Read(&s[0], len, q + 4) != datareel::gxDBASE_NO_ERROR) return "";
    return s;
  }
  // the day's store version: commit.bin's (magic, version), else the data file head's; false when neither is there
  bool layout_version(const std::string &dir, uint32_t &v) {
    uint32_t mv[2] = {0, 0};
    FILE *f = fopen((dir + "/commit.bin").c_str(), "rb");
    if(f) {
      size_t n = fread(mv, 4, 2, f);
      fclose(f);
      if(n == 2 && mv[0]) { v = mv[1]; return true; }
    }
    if(db_.Read(mv, sizeof(mv), db_.StaticArea()) == datareel::gxDBASE_NO_ERROR && mv[0]) { v = mv[1]; return true; }
    return false;
  }
  datareel::gxDatabase db_;
  LegacyIxKey key_type_;
  NewsKey std_type_;
  bool std_ = true;
  std::unique_ptr<datareel::gxBtree> ix_;
};

// The references of one object: Ref members without an address here, and "@<id>" string members
struct LinkCollector : Visitor {
  std::vector<std::pair<std::string, std::string>> refs;     // (member, target event id)
  void i64(const char *, int64_t &) override {}
  void f64(const char *, double &) override {}
  void f64s(const char *, std::vector<double> &) override {}
  void str(const char *n, std::string &v) override {
    if(v.size() > 1 && v[0] == '@' && v.find(':') != std::string::npos) refs.push_back({n, v.substr(1)});
  }
  void strs(const char *n, std::vector<std::string> &v) override { for(auto &x : v) str(n, x); }
  void ref(const char *n, Ref &v) override { if(!v.id.empty() && !v.addr) refs.push_back({n, v.id}); }
};

struct LinkReport {
  size_t references = 0, resolved = 0, unresolved = 0;
  std::map<std::string, size_t> by_database, unresolved_by_database;
  std::vector<std::string> missing;     // "<database> <target id> (from <owner id>.<member>)"
};

// Resolves every reference out of the objects of one day. roots: the database name -> its roots in order.
class LinkChecker {
public:
  std::map<std::string, std::vector<std::string>> roots;
  size_t list_max = 50;

  void add(const Object &o, LinkReport &r) {
    LinkCollector c;
    const_cast<Object &>(o).visit(c);
    for(auto &ref : c.refs) {
      std::string day, db = link_database(ref.second, day);
      r.references++;
      r.by_database[db.empty() ? "unknown" : db]++;
      bool ok = !db.empty() && resolve(db, day, ref.second);
      if(ok) { r.resolved++; continue; }
      r.unresolved++;
      r.unresolved_by_database[db.empty() ? "unknown" : db]++;
      if(r.missing.size() < list_max)
        r.missing.push_back((db.empty() ? std::string("unknown") : db) + " " + ref.second + " (from " + o.event_id + "." +
                            ref.first + ")");
    }
  }

private:
  bool resolve(const std::string &db, const std::string &day, const std::string &id) {
    std::string key = db + "|" + day;
    auto it = open_.find(key);
    if(it == open_.end()) {
      std::vector<std::unique_ptr<IdIndex>> v;
      for(auto &r : roots[db]) {
        std::unique_ptr<IdIndex> x(new IdIndex);
        if(x->open(day_dir(r, day))) v.push_back(std::move(x));
      }
      it = open_.emplace(key, std::move(v)).first;
    }
    for(auto &x : it->second) if(x->has(id)) return true;
    // a hot entry's events and checks are named after the entry's day but kept in the day of their own time, up to
    // 3 days later (osa_news_db's day placement): news:<day>:hot:<key>:<what>:... is looked for there too
    if(db == "news" && !later && id.find(":hot:") != std::string::npos && std::count(id.begin(), id.end(), ':') > 4)
      for(int k = 1; k <= 3; k++) if(resolve_in(db, add_day(day, k), id)) return true;
    return false;
  }
  bool resolve_in(const std::string &db, const std::string &day, const std::string &id) {
    later = true;
    bool ok = resolve(db, day, id);
    later = false;
    return ok;
  }
  static std::string add_day(const std::string &day, int n) {
    struct tm t = {};
    sscanf(day.c_str(), "%4d-%2d-%2d", &t.tm_year, &t.tm_mon, &t.tm_mday);
    t.tm_year -= 1900; t.tm_mon -= 1; t.tm_mday += n; t.tm_hour = 12;
    time_t x = timegm(&t);
    struct tm u;
    gmtime_r(&x, &u);
    char b[16];
    strftime(b, sizeof(b), "%Y-%m-%d", &u);
    return b;
  }
  bool later = false;
  std::map<std::string, std::vector<std::unique_ptr<IdIndex>>> open_;
};

} // namespace newsdb

#endif
