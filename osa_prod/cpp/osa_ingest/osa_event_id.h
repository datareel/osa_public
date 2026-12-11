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
// osa_event_id.h: the event ids every OSA object database uses to
// refer to an object in another day or another database (design:
// docs/design/osa_news_oodb.md, "References, ids and entry points").
// An event id never changes; inside a day a reference is also the
// object's address, across days and databases it is the event id,
// written with a leading '@' in the nightly text exports.
//
//   news:<day>:item:<id16>                     a news item (its store day)
//   news:<day>:item:<id16>:sym:<TICKER>        a symbol it mentions
//   news:<day>:item:<id16>:rating:<tag>        a rating of it
//   news:<day>:item:<id16>:v:<hash16>          a later version of it
//   news:<day>:hot:<id16>:<TICKER>             a hot list entry
//   news:<day>:hot:<id16>:<TICKER>:<what>:<t>  its events and checks
//   news:<day>:tech:<phase>:<stamp>:<TICKER>   a technical check snapshot
//   news:<day>:runner:<TICKER>:<phase>         a runner
//   news:<day> / news:<day>:<session>          the day and its sessions
//   news:<day>:story:<TICKER>:<id16>           a market story (named by its first item)
//   news:<day>:world                           the world branch's day
//   news:<day>:calendar[:<kind>:<slug>]        the calendar branch's day and its entries
//   news:<day>:world:<category>:<id16>         a world event (named by its first item)
//   <story or event id>:<part>                 its reaction, impact rating, entities and links
//
//   newslearn:<day>                            news learning: the learned trading day (LearnDay)
//   newslearn:<day>:<learn key>                one of its objects (the learn job's record key, e.g.
//                                              runner:ACMR:pre, signal:ACMR:pre:<id16>, closed:<id16>:ACMR)
//   newslearn:<day>:item:<id16>:<TICKER>       an item's outcome for a symbol (news + phrase_item records)
//   newslearn:<day>:phrase:<hash16>            a phrase's day stat
//   newslearn:<day>:priors                     the priors table learned that night
//
//   learn:<day>                                the learning DB's TradingDay
//   learn:<day>:<session>                      its Session (pre / regular / post)
//   learn:<day>:<session>:run:<stamp>          a SIP Run (stamp YYYYmmdd_HHMMSS)
//   learn:<day>:<session>:run:<stamp>:decision:<TICKER>   a Decision
//
// The learning ids are fixed here before that database exists, so the
// news objects link to it when it lands. Header only.
// ----------------------------------------------------------- //
#ifndef OSA_EVENT_ID_H
#define OSA_EVENT_ID_H

#include <cstdint>
#include <cstdio>
#include <string>

namespace osaid {

// FNV-1a 64 of the id: the key the event-id entry point holds
inline uint64_t fnv64(const std::string &s) {
  uint64_t h = 1469598103934665603ULL;
  for(unsigned char c : s) { h ^= c; h *= 1099511628211ULL; }
  return h;
}

inline std::string hex16(uint64_t v) {
  char b[17];
  snprintf(b, sizeof(b), "%016llx", (unsigned long long)v);
  return b;
}

// ---- the news databases ----
inline std::string news_day(const std::string &day) { return "news:" + day; }
inline std::string news_session(const std::string &day, const std::string &kind) { return "news:" + day + ":" + kind; }
inline std::string news_item(const std::string &day, const std::string &id16) { return "news:" + day + ":item:" + id16; }
inline std::string news_mention(const std::string &item_id, const std::string &ticker) { return item_id + ":sym:" + ticker; }
inline std::string news_rating(const std::string &item_id, const std::string &tag) { return item_id + ":rating:" + tag; }
inline std::string news_version(const std::string &item_id, const std::string &hash16) { return item_id + ":v:" + hash16; }
inline std::string news_hot(const std::string &day, const std::string &key) {         // key = <id16>:<TICKER>
  return "news:" + day + ":hot:" + key;
}
inline std::string news_hot_part(const std::string &hot_id, const std::string &what, const std::string &t) {
  return hot_id + ":" + what + ":" + t;
}
inline std::string news_tech(const std::string &day, const std::string &phase, const std::string &stamp,
                             const std::string &ticker) {
  return "news:" + day + ":tech:" + phase + ":" + stamp + ":" + ticker;
}
inline std::string news_runner(const std::string &day, const std::string &ticker, const std::string &phase) {
  return "news:" + day + ":runner:" + ticker + ":" + phase;
}

// The two branches (docs/design/osa_news_branches.md)
inline std::string news_story(const std::string &day, const std::string &ticker, const std::string &id16) {
  return "news:" + day + ":story:" + ticker + ":" + id16;
}
inline std::string news_world_day(const std::string &day) { return "news:" + day + ":world"; }
inline std::string news_calendar_day(const std::string &day) { return "news:" + day + ":calendar"; }
// a calendar entry: news:<day>:calendar:<kind>:<slug> (from the calendar file's cal:<day>:<kind>:<slug>)
inline std::string news_calendar(const std::string &day, const std::string &kind_slug) {
  return "news:" + day + ":calendar:" + kind_slug;
}
inline std::string news_world_event(const std::string &day, const std::string &category, const std::string &id16) {
  return "news:" + day + ":world:" + category + ":" + id16;
}

// News learning (news_learn_db, docs/design/osa_news_oodb.md step 2)
inline std::string news_learn_day(const std::string &day) { return "newslearn:" + day; }
inline std::string news_learn(const std::string &day, const std::string &key) { return "newslearn:" + day + ":" + key; }
inline std::string news_learn_item(const std::string &day, const std::string &id16, const std::string &ticker) {
  return "newslearn:" + day + ":item:" + id16 + ":" + ticker;
}

// ---- the learning database (TradingDay -> Session -> Run -> Decision) ----
inline std::string learn_day(const std::string &day) { return "learn:" + day; }
inline std::string learn_session(const std::string &day, const std::string &session) { return "learn:" + day + ":" + session; }
inline std::string learn_run(const std::string &day, const std::string &session, const std::string &stamp) {
  return learn_session(day, session) + ":run:" + stamp;
}
inline std::string learn_decision(const std::string &day, const std::string &session, const std::string &stamp,
                                  const std::string &ticker) {
  return learn_run(day, session, stamp) + ":decision:" + ticker;
}
// the learning DB's other objects (cpp/osa_learn_db): every one under its day, unique inside it
//   learn:<day>:<session>:run:<stamp>:pick:<list>:<rank>:<TICKER>       a ListPick
//   learn:<day>:<session>:decision:<TICKER>:<account>:<outcome>:<HHMMSS>[:n]   a Decision (its alias is the run's
//                                                                       learn_decision id above, when it is the
//                                                                       run's first decision on the ticker)
//   learn:<day>:account:<account>                                       an AccountDay
//   learn:<day>:order:<account>:<client order id>[:n]   (+ ":fill:<n>")  an Order and its Fills
//   learn:<day>:trade:<account>:<TICKER>:<n>   (+ ":exit" / ":loss")    a Trade, its ExitReview / LossReview
//   learn:<day>:keepstop:<subject>                                      a KeepStop
inline std::string learn_pick(const std::string &run_id, const std::string &list, int rank, const std::string &ticker) {
  return run_id + ":pick:" + list + ":" + std::to_string(rank) + ":" + ticker;
}
inline std::string learn_account(const std::string &day, const std::string &account) {
  return "learn:" + day + ":account:" + account;
}
inline std::string learn_order(const std::string &day, const std::string &account, const std::string &coid) {
  return "learn:" + day + ":order:" + account + ":" + coid;
}
inline std::string learn_trade(const std::string &day, const std::string &account, const std::string &ticker, int n) {
  return "learn:" + day + ":trade:" + account + ":" + ticker + ":" + std::to_string(n);
}
inline std::string learn_keepstop(const std::string &day, const std::string &subject) {
  return "learn:" + day + ":keepstop:" + subject;
}

} // namespace osaid

#endif
