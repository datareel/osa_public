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
// news_lookup.h: the news object database's lookups for other
// databases (the market-anomaly database's NewsLink objects, the
// learning database; docs/design/osa_news_branches.md). Read only:
// each day is opened read only and read inside one consistent view,
// so a lookup works on closed days and on today's open day while the
// writer runs.
//
//   stories_by_symbol(roots, "ACMR", from_us, to_us)
//     market stories of the symbol whose items fall in [from, to]
//     (UTC microseconds), and world events naming it (an Entity with
//     its ticker)
//   world_events(roots, from_us, to_us, "policy")
//     world events in the window, of one category ("" = all)
//
// roots: database roots searched in order for each ET day, the first
// that holds the day wins (the writer's working copy
// $OSAvar/osa_news_db/oodb, then the published copy $OSAdb/news/oodb).
// Days are ET calendar days: the caller runs in US Eastern time
// (osaplat::set_eastern_tz()). Header only.
// ----------------------------------------------------------- //
#ifndef OSA_NEWS_LOOKUP_H
#define OSA_NEWS_LOOKUP_H

#include <algorithm>
#include <cstring>
#include <ctime>
#include <filesystem>
#include <memory>
#include <string>
#include <vector>

#include "news_narrative.h"
#include "news_objects.h"
#include "news_store.h"

namespace newsdb {

struct NewsHit {
  std::string event_id;                 // the story's / event's event id (what a NewsLink stores)
  std::string branch;                   // market / world
  std::string kind;                     // MarketStory / WorldEvent
  std::string symbol;                   // a market story's symbol
  std::string category;                 // a world event's category
  std::string rating;                   // a story's best rating / an event's impact (low, medium, high)
  std::string title;                    // its first item's title
  std::string summary;                  // its narrative
  int64_t first_us = 0, last_us = 0, items = 0;
  std::vector<std::string> item_ids;    // its items' event ids
  std::string day;                      // the ET day file that holds it
};

// The ET days a window touches, one day before its start included (a story started the evening before)
inline std::vector<std::string> lookup_days(int64_t from_us, int64_t to_us) {
  std::vector<std::string> out;
  if(to_us < from_us) return out;
  for(int64_t t = from_us - 86400LL * 1000000; ; t += 86400LL * 1000000) {
    std::string d = et_day_of(std::min(t, to_us));
    if(out.empty() || out.back() != d) out.push_back(d);
    if(t >= to_us) break;
  }
  return out;
}

inline bool open_day(const std::vector<std::string> &roots, const std::string &day, DayStore &st) {
  for(auto &r : roots) if(st.open(day_dir(r, day), day, false)) return true;
  return false;
}

inline void hit_items(DayStore &st, const Object &o, NewsHit &h) {
  for(int64_t a = o.first_child; a;) {
    std::unique_ptr<Object> x = st.read(a);
    if(!x) break;
    if(x->cls == CLS_ITEM || x->cls == CLS_WORLD_STORY) h.item_ids.push_back(x->event_id);
    a = x->next;
  }
}

inline NewsHit story_hit(DayStore &st, const MarketStory &m, const std::string &day) {
  NewsHit h;
  h.event_id = m.event_id; h.branch = "market"; h.kind = "MarketStory"; h.symbol = m.symbol; h.rating = m.best_rating;
  h.title = m.title; h.summary = m.narrative; h.first_us = m.first_us; h.last_us = m.last_us; h.items = m.items;
  h.day = day;
  hit_items(st, m, h);
  return h;
}

inline NewsHit event_hit(DayStore &st, const WorldEvent &e, const std::string &day) {
  NewsHit h;
  h.event_id = e.event_id; h.branch = "world"; h.kind = "WorldEvent"; h.category = e.category; h.rating = e.impact;
  h.title = e.title; h.summary = e.narrative; h.first_us = e.first_us; h.last_us = e.last_us; h.items = e.items;
  h.day = day;
  hit_items(st, e, h);
  return h;
}

// Market stories of a symbol (and, with world, the world events naming it) overlapping [from_us, to_us]
inline std::vector<NewsHit> stories_by_symbol(const std::vector<std::string> &roots, const std::string &symbol,
                                              int64_t from_us, int64_t to_us, bool world = true) {
  std::vector<NewsHit> out;
  for(auto &day : lookup_days(from_us, to_us)) {
    DayStore st;
    if(!open_day(roots, day, st)) continue;
    std::vector<NewsHit> hits;
    st.consistent([&]() {
      hits.clear();
      for(int64_t a : st.find_symbol(symbol, CLS_MARKET_STORY)) {
        std::unique_ptr<Object> o = st.read(a);
        if(!o || o->cls != CLS_MARKET_STORY) continue;
        MarketStory &m = *(MarketStory *)o.get();
        if(m.symbol == symbol && m.last_us >= from_us && m.first_us <= to_us) hits.push_back(story_hit(st, m, day));
      }
      if(world)
        for(int64_t a : st.find_symbol(symbol, CLS_ENTITY)) {
          std::unique_ptr<Object> o = st.read(a);
          if(!o || o->cls != CLS_ENTITY) continue;
          std::unique_ptr<Object> e = st.read(o->parent);
          if(!e || e->cls != CLS_WORLD_EVENT) continue;
          WorldEvent &w = *(WorldEvent *)e.get();
          if(w.last_us >= from_us && w.first_us <= to_us) hits.push_back(event_hit(st, w, day));
        }
    });
    for(auto &h : hits) out.push_back(h);
  }
  return out;
}

// World events overlapping [from_us, to_us], of one category ("" = every category)
inline std::vector<NewsHit> world_events(const std::vector<std::string> &roots, int64_t from_us, int64_t to_us,
                                         const std::string &category = "") {
  std::vector<NewsHit> out;
  for(auto &day : lookup_days(from_us, to_us)) {
    DayStore st;
    if(!open_day(roots, day, st)) continue;
    std::vector<NewsHit> hits;
    st.consistent([&]() {
      hits.clear();
      int64_t w = st.find(osaid::news_world_day(day));
      std::unique_ptr<Object> wd = w ? st.read(w) : nullptr;
      for(int64_t a = wd ? wd->first_child : 0; a;) {
        std::unique_ptr<Object> o = st.read(a);
        if(!o) break;
        if(o->cls == CLS_WORLD_EVENT) {
          WorldEvent &e = *(WorldEvent *)o.get();
          if((category.empty() || e.category == category) && e.last_us >= from_us && e.first_us <= to_us)
            hits.push_back(event_hit(st, e, day));
        }
        a = o->next;
      }
    });
    for(auto &h : hits) out.push_back(h);
  }
  return out;
}

// ---- the GUI's day views (cpp/osa_news Stories / World / Calendar tabs) ----
struct LinkHit { std::string relation, target, why; };

// A market story or a world event of the day with what hangs under it
struct DayStory {
  NewsHit hit;
  bool world = false;
  std::string merged_into;              // a story that joined another ('' = active)
  std::string follows;                  // an earlier day's story / event it follows
  std::vector<std::string> item_titles; // its items' titles, oldest first (at most 30)
  std::vector<LinkHit> links;           // its Link / WorldLink objects
  std::vector<std::string> entities;    // world: the named entities ("Federal Reserve", "ACMR")
  std::string reaction;                 // the Reaction / MarketReaction narrative
  std::vector<std::string> windows;     // the reaction's windows; a world event's: SPY's
  std::vector<double> moves;            // their moves (NaN = no bars / not read)
  std::string fill;                     // their fill characters ('.' not read, 'y', 'n')
};

inline void day_story_children(DayStore &st, const Object &o, DayStory &d) {
  for(int64_t a = o.first_child; a;) {
    std::unique_ptr<Object> x = st.read(a);
    if(!x) break;
    if(x->cls == CLS_ITEM || x->cls == CLS_WORLD_STORY) {
      d.hit.item_ids.push_back(x->event_id);
      if(d.item_titles.size() < 30) d.item_titles.push_back(((NewsItem *)x.get())->title);
    } else if(x->cls == CLS_LINK || x->cls == CLS_WORLD_LINK) {
      Link &l = *(Link *)x.get();
      d.links.push_back({l.relation, l.target.id, l.why});
    } else if(x->cls == CLS_ENTITY) {
      d.entities.push_back(((Entity *)x.get())->name);
    } else if(x->cls == CLS_REACTION) {
      Reaction &r = *(Reaction *)x.get();
      d.reaction = r.narrative; d.windows = r.windows; d.moves = r.moves; d.fill = r.fill;
    } else if(x->cls == CLS_MARKET_REACTION) {
      MarketReaction &r = *(MarketReaction *)x.get();
      d.reaction = r.narrative;
      size_t nw = r.windows.size();                     // SPY's windows (the first instrument)
      d.windows = r.windows;
      d.moves.assign(r.moves.begin(), r.moves.begin() + std::min(nw, r.moves.size()));
      d.fill = r.fill.substr(0, std::min(nw, r.fill.size()));
    }
    a = x->next;
  }
}

// The day's market stories (world = false) or world events (world = true), oldest first
inline std::vector<DayStory> day_stories(const std::vector<std::string> &roots, const std::string &day, bool world) {
  std::vector<DayStory> out;
  DayStore st;
  if(!open_day(roots, day, st)) return out;
  st.consistent([&]() {
    out.clear();
    std::vector<int64_t> parents;
    if(world) {
      int64_t w = st.find(osaid::news_world_day(day));
      if(w) parents.push_back(w);
    } else {
      std::unique_ptr<Object> root = st.commit->root ? st.read(st.commit->root) : nullptr;
      for(int64_t a = root ? root->first_child : 0; a;) {
        std::unique_ptr<Object> o = st.read(a);
        if(!o) break;
        if(o->cls == CLS_SESSION) parents.push_back(a);
        a = o->next;
      }
    }
    for(int64_t p : parents) {
      std::unique_ptr<Object> po = st.read(p);
      for(int64_t a = po ? po->first_child : 0; a;) {
        std::unique_ptr<Object> o = st.read(a);
        if(!o) break;
        if(!world && o->cls == CLS_MARKET_STORY) {
          MarketStory &m = *(MarketStory *)o.get();
          DayStory d;
          d.hit.event_id = m.event_id; d.hit.branch = "market"; d.hit.kind = "MarketStory"; d.hit.symbol = m.symbol;
          d.hit.rating = m.best_rating; d.hit.title = m.title; d.hit.summary = m.narrative; d.hit.first_us = m.first_us;
          d.hit.last_us = m.last_us; d.hit.items = m.items; d.hit.day = day;
          d.merged_into = m.merged_into; d.follows = m.follows.id;
          day_story_children(st, m, d);
          out.push_back(std::move(d));
        } else if(world && o->cls == CLS_WORLD_EVENT) {
          WorldEvent &e = *(WorldEvent *)o.get();
          DayStory d;
          d.world = true;
          d.hit.event_id = e.event_id; d.hit.branch = "world"; d.hit.kind = "WorldEvent"; d.hit.category = e.category;
          d.hit.rating = e.impact; d.hit.title = e.title; d.hit.summary = e.narrative; d.hit.first_us = e.first_us;
          d.hit.last_us = e.last_us; d.hit.items = e.items; d.hit.day = day;
          d.merged_into = e.merged_into; d.follows = e.follows.id;
          day_story_children(st, e, d);
          out.push_back(std::move(d));
        }
        a = o->next;
      }
    }
  });
  std::sort(out.begin(), out.end(), [](const DayStory &a, const DayStory &b) {
    return a.hit.first_us != b.hit.first_us ? a.hit.first_us < b.hit.first_us : a.hit.event_id < b.hit.event_id;
  });
  return out;
}

// The day's calendar entries, by scheduled time (date-only entries last)
inline std::vector<CalendarEntry> calendar_day(const std::vector<std::string> &roots, const std::string &day) {
  std::vector<CalendarEntry> out;
  DayStore st;
  if(!open_day(roots, day, st)) return out;
  st.consistent([&]() {
    out.clear();
    int64_t k = st.find(osaid::news_calendar_day(day));
    std::unique_ptr<Object> kd = k ? st.read(k) : nullptr;
    for(int64_t a = kd ? kd->first_child : 0; a;) {
      std::unique_ptr<Object> o = st.read(a);
      if(!o) break;
      if(o->cls == CLS_CALENDAR_ENTRY) out.push_back(*(CalendarEntry *)o.get());
      a = o->next;
    }
  });
  std::stable_sort(out.begin(), out.end(), [](const CalendarEntry &a, const CalendarEntry &b) {
    std::string x = a.time_et.empty() ? "99" : a.time_et, y = b.time_et.empty() ? "99" : b.time_et;
    return x != y ? x < y : a.name < b.name;
  });
  return out;
}

#ifdef OSA_NEWS_VECTORS
// ---- the story vectors (DataReel 7.4; news-vectors): the nearest past stories / events ----
struct SimilarHit {
  std::string event_id, day, kind, symbol, category, rating, title, summary, reaction;
  float distance = 0;
  int64_t first_us = 0;
};

// day + n calendar days (noon based: a DST change never skips or repeats a day)
inline std::string lookup_add_days(const std::string &day, int n) {
  struct tm t;
  memset(&t, 0, sizeof(t));
  t.tm_year = std::stoi(day.substr(0, 4)) - 1900; t.tm_mon = std::stoi(day.substr(5, 2)) - 1;
  t.tm_mday = std::stoi(day.substr(8, 2)) + n; t.tm_hour = 12; t.tm_isdst = -1;
  mktime(&t);
  char b[16];
  strftime(b, sizeof(b), "%Y-%m-%d", &t);
  return b;
}

inline int64_t ymd_of(const std::string &day) {
  return day.size() < 10 ? 0 : std::stoll(day.substr(0, 4)) * 10000 + std::stoll(day.substr(5, 2)) * 100 + std::stoll(day.substr(8, 2));
}

// Opens a day's <branch>.vix read only, inside the day's consistent view (never in the middle of a commit)
inline bool open_vix(const std::vector<std::string> &roots, const std::string &day, const std::string &branch,
                     DayStore &st, datareel::gxVectorIndex &vix) {
  if(!open_day(roots, day, st)) return false;
  std::string f = st.dir + "/" + branch + ".vix", spec = newsvec::spec_id(branch);
  if(!std::filesystem::exists(f)) return false;
  bool ok = false;
  st.consistent([&]() {
    vix.Close();
    ok = vix.Open(f.c_str(), datareel::gxDBASE_READONLY, spec.c_str()) == datareel::gxv_NO_ERROR;
  });
  return ok;
}

// The k stories (or world events, for a world event id) most like event_id, from its own day back days_back
// days: each day's index searched for k (the filter keeps days up to the story's own), then merged by (distance,
// day, id), which is exact; on the story's own day only those that began before it (no look-ahead), never itself.
inline std::vector<SimilarHit> similar(const std::vector<std::string> &roots, const std::string &event_id,
                                       unsigned k = 20, int days_back = 30, bool same_session = false) {
  std::vector<SimilarHit> out;
  if(event_id.compare(0, 5, "news:") != 0 || event_id.size() < 15) return out;
  std::string day = event_id.substr(5, 10);
  bool world = event_id.find(":world:") != std::string::npos;
  std::string branch = world ? "world" : "market";
  DayStore qst;
  datareel::gxVectorIndex qvix;
  if(!open_vix(roots, day, branch, qst, qvix)) return out;
  int64_t qaddr = 0, qfirst = 0;
  qst.consistent([&]() {
    qaddr = qst.find(event_id);
    std::unique_ptr<Object> o = qaddr ? qst.read(qaddr) : nullptr;
    if(o && o->cls == CLS_MARKET_STORY) qfirst = ((MarketStory *)o.get())->first_us;
    else if(o && o->cls == CLS_WORLD_EVENT) qfirst = ((WorldEvent *)o.get())->first_us;
  });
  std::vector<float> q(qvix.Dim());
  unsigned qtags[4] = {0, 0, 0, 0};
  if(!qaddr || q.empty() || qvix.Get(qaddr, q.data(), qtags) != datareel::gxv_NO_ERROR) return out;
  qvix.Close();
  struct Cand { float d; std::string day; long long id; };
  std::vector<Cand> cands;
  for(int back = 0; back <= days_back; back++) {
    std::string d = lookup_add_days(day, -back);
    DayStore st;
    datareel::gxVectorIndex vix;
    if(!open_vix(roots, d, branch, st, vix)) continue;
    datareel::gxvFilter f;
    f.Range(2, 0, (unsigned)ymd_of(day));
    if(same_session) f.Tag(0, qtags[0]);
    std::vector<datareel::gxvResult> hits;
    if(vix.Search(q.data(), k + 1, hits, 64, &f) != datareel::gxv_NO_ERROR) continue;
    for(auto &h : hits) {
      if(d == day && h.id == qaddr) continue;
      cands.push_back({h.distance, d, h.id});
    }
  }
  std::sort(cands.begin(), cands.end(), [](const Cand &a, const Cand &b) {
    if(a.d != b.d) return a.d < b.d;
    if(a.day != b.day) return a.day > b.day;           // equal distance: the newer day, then the id
    return a.id < b.id;
  });
  for(auto &c : cands) {
    if(out.size() >= k) break;
    DayStore st;
    if(!open_day(roots, c.day, st)) continue;
    SimilarHit h;
    bool keep = false;
    st.consistent([&]() {
      keep = false;
      std::unique_ptr<Object> o = st.read((int64_t)c.id);
      if(!o) return;
      if(o->cls == CLS_MARKET_STORY) {
        MarketStory &m = *(MarketStory *)o.get();
        h.kind = "MarketStory"; h.symbol = m.symbol; h.rating = m.best_rating; h.title = m.title; h.first_us = m.first_us;
      } else if(o->cls == CLS_WORLD_EVENT) {
        WorldEvent &e = *(WorldEvent *)o.get();
        h.kind = "WorldEvent"; h.category = e.category; h.rating = e.impact; h.title = e.title; h.first_us = e.first_us;
      } else return;
      h.event_id = o->event_id; h.summary = o->narrative; h.day = c.day; h.distance = c.d;
      for(int64_t a = o->first_child; a;) {
        std::unique_ptr<Object> x = st.read(a);
        if(!x) break;
        if(x->cls == CLS_REACTION || x->cls == CLS_MARKET_REACTION) h.reaction = x->narrative;
        a = x->next;
      }
      keep = true;
    });
    if(!keep || (c.day == day && h.first_us >= qfirst)) continue;   // the same day: only stories before it
    out.push_back(h);
  }
  return out;
}
#endif

} // namespace newsdb

#endif
