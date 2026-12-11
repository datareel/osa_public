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
// news_narrative.h: the plain-words narrative of each news object,
// built from its own members by one template per class, so the words
// always match the numbers (design rule 11/05: every object carries a plain
// string that says what happened). Times are US Eastern. Header only.
// ----------------------------------------------------------- //
#ifndef OSA_NEWS_NARRATIVE_H
#define OSA_NEWS_NARRATIVE_H

#include <cmath>
#include <cstdio>
#include <ctime>
#include <string>
#include <vector>

#include "news_objects.h"

namespace newsdb {

inline std::string et_hhmm(int64_t us) {
  if(us <= 0) return "?";
  time_t t = (time_t)(us / 1000000);
  struct tm lt;
  localtime_r(&t, &lt);
  char b[16];
  strftime(b, sizeof(b), "%H:%M", &lt);
  return b;
}

inline std::string et_day_of(int64_t us) {
  time_t t = (time_t)(us / 1000000);
  struct tm lt;
  localtime_r(&t, &lt);
  char b[16];
  strftime(b, sizeof(b), "%Y-%m-%d", &lt);
  return b;
}

inline std::string session_words(const std::string &k) {
  if(k == "closed") return "overnight";
  if(k == "pre") return "pre-market";
  if(k == "regular") return "the regular session";
  if(k == "post") return "after hours";
  if(k == "evening") return "the evening";
  return k;
}

inline std::string rating_words(const std::string &r) {
  if(r == "explode") return "explode";
  if(r == "up_lot") return "up a lot";
  if(r == "up_little") return "up a little";
  if(r == "down_little") return "down a little";
  if(r == "down_lot") return "down a lot";
  if(r == "dumped") return "dumped";
  return r.empty() ? "not rated" : r;
}

inline std::string join(const std::vector<std::string> &v, const std::string &sep = ", ", size_t max = 6) {
  std::string o;
  for(size_t i = 0; i < v.size() && i < max; i++) { if(i) o += sep; o += v[i]; }
  if(v.size() > max) o += " and " + std::to_string(v.size() - max) + " more";
  return o;
}

inline std::string money(double v) {
  char b[32];
  if(v <= 0) return "?";
  snprintf(b, sizeof(b), v >= 1 ? "%.2f" : "%.4f", v);
  return b;
}

inline std::string shares(double v) {
  char b[32];
  if(v <= 0) return "?";
  if(v >= 1e9) snprintf(b, sizeof(b), "%.1fB", v / 1e9);
  else if(v >= 1e6) snprintf(b, sizeof(b), "%.1fM", v / 1e6);
  else if(v >= 1e3) snprintf(b, sizeof(b), "%.0fK", v / 1e3);
  else snprintf(b, sizeof(b), "%.0f", v);
  return b;
}

inline std::string pct(double v, int digits = 0) {
  char b[32];
  snprintf(b, sizeof(b), "%.*f%%", digits, v);
  return b;
}

inline std::string counts_words(int64_t explode, int64_t up_lot, int64_t up_little, int64_t down_little, int64_t down_lot,
                                int64_t dumped) {
  std::vector<std::string> p;
  if(explode) p.push_back(std::to_string(explode) + " explode");
  if(up_lot) p.push_back(std::to_string(up_lot) + " up a lot");
  if(up_little) p.push_back(std::to_string(up_little) + " up a little");
  if(down_little) p.push_back(std::to_string(down_little) + " down a little");
  if(down_lot) p.push_back(std::to_string(down_lot) + " down a lot");
  if(dumped) p.push_back(std::to_string(dumped) + " dumped");
  return p.empty() ? "none rated" : join(p, ", ", 6);
}

inline std::string tone(int64_t up, int64_t down) {
  if(up == 0 && down == 0) return "quiet";
  if(up > 2 * down) return "up";
  if(down > 2 * up) return "down";
  return "mixed";
}

// ---- the templates ----
inline std::string narrate(const NewsDay &d) {
  int64_t up = d.explode + d.up_lot + d.up_little, down = d.down_little + d.down_lot + d.dumped;
  std::string s = d.date + (d.trading ? "" : " (no trading)") + ": " + std::to_string(d.items) + " news items (" +
                  counts_words(d.explode, d.up_lot, d.up_little, d.down_little, d.down_lot, d.dumped) + ").";
  if(d.versions) s += " " + std::to_string(d.versions) + " later versions.";
  s += " " + std::to_string(d.hot) + " went on the hot list, " + std::to_string(d.runners) + " runners seen";
  if(d.techs) s += ", " + std::to_string(d.techs) + (d.techs == 1 ? " technical check" : " technical checks") + " recorded";
  s += ". Tone: " + tone(up, down) + ".";
  if(d.stories || d.world_items)
    s += " Market branch: " + std::to_string(d.stories) + " stories. World branch: " + std::to_string(d.world_events) +
         " events from " + std::to_string(d.world_items) + " items.";
  return s;
}

inline std::string narrate(const NewsSession &n) {
  int64_t up = n.explode + n.up_lot + n.up_little, down = n.down_little + n.down_lot + n.dumped;
  std::string w = session_words(n.kind);
  w[0] = (char)toupper(w[0]);
  return w + " (" + et_hhmm(n.start_us) + "-" + et_hhmm(n.end_us) + "): " + std::to_string(n.items) + " items (" +
         counts_words(n.explode, n.up_lot, n.up_little, n.down_little, n.down_lot, n.dumped) + "), " +
         std::to_string(n.hot) + " hot, " + std::to_string(n.runners) + " runners. Tone: " + tone(up, down) + ".";
}

inline std::string narrate(const NewsItem &i, const std::string &session_kind) {
  std::string s = "At " + et_hhmm(i.published_us) + " ET (" + session_words(session_kind) + ") " +
                  (i.apis.empty() ? std::string("a feed") : join(i.apis, " and ")) + " reported";
  if(!i.publisher.empty()) s += " (" + i.publisher + ")";
  s += ": " + (i.title.empty() ? std::string("(no title)") : i.title) + ".";
  std::vector<std::string> about, only;
  for(auto &t : i.symbols) {
    bool a = false;
    for(auto &x : i.subjects) if(x == t) a = true;
    (a ? about : only).push_back(t);
  }
  if(!about.empty()) s += " It is about " + join(about) + ".";
  if(!only.empty()) s += " It only mentions " + join(only) + ".";
  if(i.symbols.empty()) s += " It names no stock.";
  s += " Rated " + rating_words(i.rating);
  if(!i.rule.empty() && i.rating != "") s += " by the '" + i.rule + "' rule";
  if(i.conf > 0) s += " (confidence " + std::to_string((int)std::lround(i.conf * 100)) + "%)";
  s += ".";
  if(!i.trades_in.empty()) s += " It trades in " + i.trades_in + ".";
  if(!i.branch.empty()) s += " Routed to the " + i.branch + " branch (" + i.route_rule + ").";
  return s;
}

inline std::string narrate(const SymbolMention &m, const std::string &title) {
  return m.ticker + (m.about ? " is the subject of " : " is only mentioned in ") +
         (title.empty() ? std::string("the item") : "\"" + title + "\"") + ".";
}

inline std::string narrate(const Rating &r, const std::string &before) {
  std::string by = r.by == "check" ? "the instant check" : r.by == "recheck" ? "the 04:00 recheck" : "the rating rules";
  if(!before.empty() && before != r.rating)
    return "At " + et_hhmm(r.time_us) + " ET " + by + " changed the rating from " + rating_words(before) + " to " +
           rating_words(r.rating) + (r.rule.empty() ? "" : " ('" + r.rule + "')") + ".";
  return "Rated " + rating_words(r.rating) + " by " + by + (r.rule.empty() ? "" : " ('" + r.rule + "' rule)") +
         (r.conf > 0 ? ", confidence " + std::to_string((int)std::lround(r.conf * 100)) + "%" : "") + ".";
}

inline std::string narrate(const ItemVersion &v) {
  return "At " + et_hhmm(v.time_us) + " ET the item came in again: " + v.what + ".";
}

inline std::string narrate(const HotEntry &h) {
  std::string s = h.symbol + " went on the hot list at " + et_hhmm(h.seen_us) + " ET";
  if(h.published_us > 0 && h.seen_us >= h.published_us) {
    int64_t mins = (h.seen_us - h.published_us) / 60000000;
    s += mins < 1 ? ", within a minute of the item" : ", " + std::to_string(mins) + " min after the item was published";
  }
  s += ", rated " + rating_words(h.rating) + (h.rule.empty() ? "" : " ('" + h.rule + "')") + ".";
  if(h.facts) {
    s += " Price " + money(h.price) + ", " + shares(h.float_shares) + " shares float";
    if(h.short_float > 0) s += ", " + pct(h.short_float * 100) + " short";
    if(h.avg_volume > 0) s += ", " + shares(h.avg_volume) + " average volume";
    s += ", liquidity " + (h.liquidity.empty() ? std::string("unknown") : h.liquidity) + ".";
  }
  if(h.queued) s += " Queued for the " + (h.requeued_for.empty() ? std::string("next") : h.requeued_for) + " recheck.";
  if(h.run_prob >= 0) s += " Run probability " + pct(h.run_prob * 100) + ".";
  return s;
}

inline std::string narrate(const HotEvent &e) {
  std::string t = et_hhmm(e.time_us);
  if(e.event == "checked")
    return "At " + t + " ET the instant check on " + e.symbol + " said " + (e.verdict.empty() ? "?" : e.verdict) +
           (e.rating_after.empty() || e.rating_after == e.rating ? "" : ": now " + rating_words(e.rating_after)) + ".";
  if(e.event == "ordered")
    return "At " + t + " ET the " + (e.mode.empty() ? std::string("trader") : e.mode + " trader") + " ordered " +
           (e.shares ? std::to_string(e.shares) + " shares of " : std::string()) + e.symbol + " on this news.";
  if(e.event == "requeued")
    return "At " + t + " ET " + e.symbol + " was queued again for the " + (e.stage.empty() ? "next" : e.stage) +
           " check (" + rating_words(e.rating_after.empty() ? e.rating : e.rating_after) + ").";
  return "At " + t + " ET " + e.symbol + ": " + e.event + ".";
}

inline std::string narrate(const InstantCheck &c) {
  std::string s = "At " + et_hhmm(c.time_us) + " ET the instant check on " + c.symbol + " said " +
                  (c.verdict.empty() ? "?" : c.verdict);
  if(!c.rating_after.empty()) s += " (" + rating_words(c.rating_after) + ")";
  char b[32];
  snprintf(b, sizeof(b), "%+.0f", c.points);
  s += ", " + std::string(b) + " points";
  if(c.seconds > 0) { snprintf(b, sizeof(b), "%.1f", c.seconds); s += " in " + std::string(b) + " s"; }
  s += ".";
  if(c.quote_last > 0)
    s += " Price " + money(c.quote_last) + (c.quote_vwap > 0 ? std::string(c.quote_last >= c.quote_vwap ? " above" : " under") +
                                                 " VWAP " + money(c.quote_vwap) : "") +
         (c.quote_source.empty() ? "" : " (" + c.quote_source + ")") + ".";
  if(!c.reasons.empty()) s += " Why: " + join(c.reasons, "; ", 4) + ".";
  if(c.provisional) s += " Provisional" + (c.provisional_why.empty() ? std::string() : ": " + c.provisional_why) + ".";
  return s;
}

inline std::string narrate(const TechCheckSnapshot &t) {
  std::string s = "At " + et_hhmm(t.time_us) + " ET (" + t.phase + " list, run " + t.run_stamp + ") " + t.symbol +
                  (t.pass ? " passed" : " failed") + " the technical check (" + t.passed + ")";
  if(!t.reasons.empty()) s += ": " + t.reasons;
  s += ".";
  if(!t.pass && !t.refusal.empty()) s += " Refused: " + t.refusal + ".";
  char b[64];
  snprintf(b, sizeof(b), " Score %.0f: %.0f news points, %.0f technical.", t.score, t.news_points, t.tech_points);
  return s + b;
}

inline std::string narrate(const Runner &r) {
  std::string s = r.symbol + " ran " + pct(r.best_gain_pct, 1) + " (" + session_words(r.phase) + ", first seen " +
                  et_hhmm(r.first_us) + " ET";
  if(r.last_us > r.first_us) s += ", last seen " + et_hhmm(r.last_us);
  s += ") on " + shares(r.session_volume) + " shares";
  if(!r.reasons.empty()) s += ": " + r.reasons;
  s += ".";
  s += r.items.empty() ? " No news about it that day." : " News about it that day: " + std::to_string(r.items.size()) +
                         " item" + (r.items.size() > 1 ? "s" : "") + ".";
  return s;
}

// ---- news learning ----
inline bool has(double v) { return v == v; }          // not NaN

inline std::string dollars(double v) {
  if(!has(v) || v <= 0) return "?";
  char b[32];
  if(v >= 1e9) snprintf(b, sizeof(b), "$%.1fB", v / 1e9);
  else if(v >= 1e6) snprintf(b, sizeof(b), "$%.1fM", v / 1e6);
  else if(v >= 1e3) snprintf(b, sizeof(b), "$%.0fK", v / 1e3);
  else snprintf(b, sizeof(b), "$%.0f", v);
  return b;
}

inline std::string num_words(int64_t n, const char *one, const char *many) {
  return std::to_string(n) + " " + (n == 1 ? one : many);
}

inline std::string weekday_words(const std::string &day) {
  struct tm t = {};
  if(sscanf(day.c_str(), "%4d-%2d-%2d", &t.tm_year, &t.tm_mon, &t.tm_mday) != 3) return day;
  t.tm_year -= 1900; t.tm_mon -= 1; t.tm_hour = 12;
  mktime(&t);
  char b[32];
  strftime(b, sizeof(b), "%A %b %-d", &t);
  return b;
}

inline std::string revised_words(const LearnObject &o) {
  if(o.rev_times.empty()) return "";
  std::string s = " Learned " + std::to_string(o.rev_times.size() + 1) + " times: the record of " +
                  et_hhmm((int64_t)o.rev_times.back()) + " ET was superseded";
  std::vector<std::string> what;
  for(auto &c : o.rev_changes) {
    size_t colon = c.find(':');
    what.push_back(colon == std::string::npos ? c : c.substr(colon + 1));
  }
  if(!what.empty()) s += " (it said " + join(what, ", ", 4) + ")";
  return s + ".";
}

inline std::string narrate(const LearnDay &d) {
  std::string s = "News learning for " + weekday_words(d.date) + ": " + num_words(d.runners, "runner", "runners") +
                  " and " + num_words(d.dumps, "dump", "dumps") + ", " + num_words(d.signals, "signal", "signals") +
                  " (news before the move), " + num_words(d.misses, "miss", "misses") + ", " +
                  num_words(d.false_alarms, "false alarm", "false alarms") + ".";
  if(d.closed_items) s += " " + num_words(d.closed_items, "overnight item", "overnight items") + " followed into the next session.";
  if(d.item_outcomes) s += " " + num_words(d.item_outcomes, "item outcome", "item outcomes") + ", " +
                           num_words(d.phrases, "phrase", "phrases") + " counted.";
  if(d.priors) s += " The priors table was learned that night.";
  if(d.revised) s += " " + num_words(d.revised, "record was", "records were") + " learned again (the later line holds).";
  if(!d.unknown_fields.empty()) s += " Fields not in the schema (refused): " + join(d.unknown_fields, ", ", 6) + ".";
  return s;
}

inline std::string tags_words(const LearnObject &o) {
  std::vector<std::string> t;
  if(o.crowded == 1) t.push_back("a crowded group");
  if(o.bot_trap == 1) t.push_back("a bot trap");
  if(!o.regime.empty()) t.push_back("a " + o.regime + " regime");
  return t.empty() ? "" : " Tagged " + join(t, ", ") + ".";
}

inline std::string narrate(const RunnerCase &r) {
  bool up = r.direction != "down";
  std::string s = r.symbol + (up ? " ran " : " dumped ") + pct(r.extreme_pct, 1) + " in " + session_words(r.session);
  if(r.ref > 0) s += " from " + money(r.ref);
  if(!r.first5_et.empty()) s += ", first 5% at " + r.first5_et;
  if(!r.peak_et.empty()) s += ", peak at " + r.peak_et;
  if(r.dollars > 0) s += ", " + dollars(r.dollars) + " traded";
  s += ".";
  if(up) {
    if(r.caught == 1) s += " Caught by " + (r.caught_by.empty() ? std::string("the news stack") : r.caught_by) + ".";
    else s += " Not caught by the news stack.";
    if(has(r.lead_min)) {
      char b[64];
      snprintf(b, sizeof(b), " The news came %.0f min before the first 5%%.", r.lead_min);
      s += b;
    }
  }
  return s + tags_words(r) + revised_words(r);
}

inline std::string narrate(const Signal &g) {
  std::string s = "\"" + (g.title.size() > 90 ? g.title.substr(0, 87) + "..." : g.title) + "\"";
  if(!g.publisher.empty()) s += " (" + g.publisher + ")";
  s += ", rated " + rating_words(g.rating);
  if(!g.rule.empty()) s += " (" + g.rule + ")";
  if(has(g.minutes_before_first5)) {
    char b[96];
    snprintf(b, sizeof(b), ", came %.0f min before %s's first 5%% in ", g.minutes_before_first5, g.symbol.c_str());
    s += b;
  } else s += ", preceded " + g.symbol + "'s move in ";
  return s + session_words(g.session) + "." + revised_words(g);
}

inline std::string narrate(const Miss &m) {
  std::string why = m.reason == "no_news" ? "no news about it" : m.reason == "wrong_rating" ? "the wrong rating" :
                    m.reason == "late" ? "the news came too late" : m.reason == "not_subject" ? "the news was not about it" :
                    m.reason == "gate_blocked" ? "the news gate blocked it" : m.reason;
  std::string s = "Missed " + m.symbol + "'s " + pct(m.peak_pct, 1) + " move in " + session_words(m.session) + ": " + why;
  if(!m.detail.empty()) s += " (" + m.detail + ")";
  if(!m.stage.empty()) s += ", at the " + m.stage + " stage";
  return s + "." + revised_words(m);
}

inline std::string narrate(const FalseAlarm &f) {
  std::string s = f.symbol + " was rated " + rating_words(f.rating);
  if(!f.rule.empty()) s += " (" + f.rule + ")";
  if(!f.source.empty()) s += " by " + f.source;
  if(!f.stage.empty()) s += " at the " + f.stage + " requeue";
  s += " but did not move";
  if(has(f.max_up_60)) s += ": best " + pct(f.max_up_60, 1) + " in the hour";
  if(has(f.max_up_close)) s += std::string(has(f.max_up_60) ? ", " : ": ") + pct(f.max_up_close, 1) + " best by the close";
  return s + "." + revised_words(f);
}

inline std::string narrate(const ClosedItem &c) {
  std::string s = c.symbol + " item published " + et_hhmm(c.time_us) + " ET";
  if(!c.pub_slot.empty()) s += " (" + c.pub_slot + ")";
  s += ", rated " + rating_words(c.rating) + ".";
  if(has(c.gap_pct)) s += " Next session: gap " + pct(c.gap_pct, 1);
  if(has(c.pre_high_pct)) s += ", pre-market high " + pct(c.pre_high_pct, 1);
  if(has(c.pre_low_pct)) s += ", low " + pct(c.pre_low_pct, 1);
  if(has(c.pre_dollars) && c.pre_dollars > 0) s += ", " + dollars(c.pre_dollars) + " traded pre-market";
  s += c.ran > 0 ? "; it ran." : c.dumped > 0 ? "; it dumped." : c.moved > 0 ? "; it moved." : "; it did not run.";
  return s + tags_words(c) + revised_words(c);
}

inline std::string narrate(const PhraseStat &p) {
  char b[160];
  snprintf(b, sizeof(b), " appeared in %lld item%s: %lld went up, %lld down, average move %.1f%%.", (long long)p.n,
           p.n == 1 ? "" : "s", (long long)p.up, (long long)p.down, p.n ? p.sum_move / (double)p.n : 0.0);
  return "\"" + p.phrase + "\"" + b;
}

inline std::string narrate(const Priors &p) {
  char b[200];
  snprintf(b, sizeof(b), "Priors learned %s from %.0f items over %.0f nights: base P(run) %.1f%%, P(move) %.1f%%, "
           "P(dump) %.1f%%.", p.updated.c_str(), p.items, p.nights, p.base_ran * 100, p.base_moved * 100,
           p.base_dumped * 100);
  std::string s = b;
  size_t best = (size_t)-1;
  for(size_t i = 0; i < p.outcome.size(); i++)
    if(p.outcome[i] == "ran" && i < p.lift.size() && i < p.n.size() && p.n[i] >= 20 &&
       (best == (size_t)-1 || p.lift[i] > p.lift[best])) best = i;
  if(best != (size_t)-1) {
    snprintf(b, sizeof(b), " Strongest run factor: %s %s (lift %.1f over %.0f items).", p.factor[best].c_str(),
             p.bucket[best].c_str(), p.lift[best], p.n[best]);
    s += b;
  }
  return s;
}

inline std::string narrate(const ItemOutcome &o) {
  std::string s = o.symbol + " after item " + o.item_ref.id.substr(o.item_ref.id.rfind(':') + 1);
  if(!o.rating.empty()) s += " (rated " + rating_words(o.rating) + (o.rule.empty() ? "" : ", " + o.rule) + ")";
  std::vector<std::string> p;
  if(has(o.f_ret_5)) p.push_back(pct(o.f_ret_5, 1) + " in 5 min");
  if(has(o.maxup_30)) p.push_back(pct(o.maxup_30, 1) + " best in 30 min");
  if(has(o.f_rvol_5)) { char b[32]; snprintf(b, sizeof(b), "volume %.1fx", o.f_rvol_5); p.push_back(b); }
  s += p.empty() ? ": no bars after it." : ": " + join(p, ", ") + ".";
  if(o.runner > 0) s += " It ran.";
  if(!o.phrases.empty()) s += " " + num_words((int64_t)o.phrases.size(), "phrase", "phrases") + ".";
  return s + revised_words(o);
}

inline std::string narrate(const StackEvent &e) {
  if(e.type == "surge") {
    std::string s = "Volume surge in " + e.symbol + " (" + session_words(e.session) + ")";
    if(has(e.s5_up)) s += ": up " + pct(e.s5_up, 1) + " by " + e.s5_et;
    s += e.has_news > 0 ? ", with news." : ", no news.";
    return s + revised_words(e);
  }
  if(e.type == "check")
    return "Instant check of " + e.symbol + " at " + et_hhmm(e.time_us) + " ET (" + e.source + ")" +
           (e.ran == 1 ? ": it ran." : e.ran == 0 ? ": it did not run." : ".") + revised_words(e);
  return e.kind + " action on " + e.symbol + " (" + rating_words(e.rating) + (e.rule.empty() ? "" : ", " + e.rule) + ")" +
         (e.stage.empty() ? "" : " at the " + e.stage + " requeue") + (e.queued == 1 ? ", queued" : "") +
         (e.ran == 1 ? "; it ran." : e.ran == 0 ? "; it did not run." : ".") + revised_words(e);
}

// ---- the market branch's stories and the world branch ----
inline std::string narrate(const MarketStory &m) {
  std::string s = m.symbol + " story from " + et_hhmm(m.first_us) + " ET";
  if(m.last_us > m.first_us) s += " to " + et_hhmm(m.last_us);
  s += ": " + std::to_string(m.items) + (m.items == 1 ? " item" : " items");
  if(!m.sources.empty()) s += " from " + join(m.sources, ", ", 4);
  s += ". It began: " + (m.title.empty() ? std::string("(no title)") : m.title) + ".";
  if(!m.best_rating.empty()) s += " Rated at best " + rating_words(m.best_rating) + ".";
  if(m.rating_history.size() > 1) s += " The rating changed: " + join(m.rating_history, ", ", 5) + ".";
  if(!m.merged_from.empty()) s += " " + std::to_string(m.merged_from.size()) + " other stories joined it.";
  if(!m.merged_into.empty()) s += " It joined " + m.merged_into + ".";
  if(!m.follows.empty()) s += " It follows " + m.follows.id + ".";
  if(m.move_5 == m.move_5) s += " The stock moved " + pct(m.move_5, 1) + " in 5 min.";
  return s;
}

// A window's move as words: "+1.25%", "no bars", "not read yet"
inline std::string move_words(const std::vector<double> &moves, const std::string &fill, size_t k) {
  char f = k < fill.size() ? fill[k] : '.';
  if(f == 'n' || (f == 'y' && (k >= moves.size() || moves[k] != moves[k]))) return "no bars";
  if(f != 'y') return "not read yet";
  char b[32]; snprintf(b, sizeof(b), "%+.2f%%", moves[k]); return b;
}

inline std::string narrate(const Reaction &r) {
  std::string s = r.symbol + "'s price and volume after " + et_hhmm(r.from_us) + " ET";
  if(r.fill.find_first_not_of('.') == std::string::npos)
    return s + ", in the bar store for " + join(r.windows, ", ") + " (not read yet).";
  s += ":";
  for(size_t k = 0; k < r.windows.size(); k++) {
    s += (k ? ", " : " ") + r.windows[k] + " " + move_words(r.moves, r.fill, k);
    if(k < r.fill.size() && r.fill[k] == 'y' && k < r.volumes.size() && r.volumes[k] == r.volumes[k]) {
      char b[40]; snprintf(b, sizeof(b), " on %.0f shares", r.volumes[k]); s += b;
    }
  }
  return s + ".";
}

inline std::string narrate(const Link &l) {
  std::string what = l.relation == "world_event" ? "linked to the world event" : l.relation == "follows" ? "follows" :
                     l.relation == "market_story" ? "moved the market story" : l.relation == "follows_event" ?
                     "follows the earlier event" : l.relation;
  return "This " + what + " " + l.target.id + (l.why.empty() ? std::string(".") : " (" + l.why + ").");
}

inline std::string narrate(const WorldDay &w) {
  std::string s = "World news for " + w.date + ": " + std::to_string(w.events) + " events from " + std::to_string(w.items) +
                  " items";
  if(!w.categories.empty()) s += " (" + join(w.categories, ", ", 9) + ")";
  s += ".";
  s += w.calendar.empty() ? " No macro calendar source yet." : " Calendar: " + join(w.calendar, ", ", 6) + ".";
  return s;
}

inline std::string narrate(const WorldEvent &e) {
  std::string s = "World event (" + e.category + ") from " + et_hhmm(e.first_us) + " ET";
  if(e.last_us > e.first_us) s += " to " + et_hhmm(e.last_us);
  s += ": " + std::to_string(e.items) + (e.items == 1 ? " item" : " items") + ". It began: " +
       (e.title.empty() ? std::string("(no title)") : e.title) + ".";
  if(!e.regions.empty()) s += " Regions: " + join(e.regions, ", ") + ".";
  if(!e.impact.empty()) s += " Impact " + e.impact + ".";
  if(e.scheduled) s += " A scheduled release.";
  if(!e.follows.empty()) s += " It follows " + e.follows.id + ".";
  if(!e.merged_from.empty()) s += " " + std::to_string(e.merged_from.size()) + " other events joined it.";
  if(!e.merged_into.empty()) s += " It joined " + e.merged_into + ".";
  if(!e.reaction_summary.empty()) s += " Market: " + e.reaction_summary + ".";
  return s;
}

inline std::string narrate(const Entity &e) {
  std::string k = e.kind == "central_bank" ? "central bank" : e.kind;
  return "Names " + e.name + " (" + k + (e.ticker.empty() ? "" : ", " + e.ticker) + ").";
}

inline std::string narrate(const ImpactRating &r) {
  std::string s = "Rated " + r.impact + " impact by " + r.rule + ".";
  if(r.history.size() > 1) s += " It changed: " + join(r.history, ", ", 5) + ".";
  return s;
}

inline std::string narrate(const MarketReaction &m) {
  std::string s = "The market after " + et_hhmm(m.from_us) + " ET: " + join(m.instruments, ", ", 12) + " over " +
                  join(m.windows, ", ");
  if(m.fill.find_first_not_of('.') == std::string::npos) return s + ", in the bar store (not read yet).";
  size_t nw = m.windows.size();
  int none = 0;
  std::string parts;
  for(size_t i = 0; i < m.instruments.size(); i++) {
    bool any = false;
    std::string one = m.instruments[i];
    for(size_t k = 0; k < nw; k++) {
      size_t at = i * nw + k;
      std::string w = move_words(m.moves, m.fill, at);
      if(w == "not read yet") continue;
      if(w != "no bars") any = true;
      one += " " + m.windows[k] + " " + w;
    }
    if(!any) { none++; continue; }
    parts += (parts.empty() ? "" : "; ") + one;
  }
  if(!parts.empty()) s += ". " + parts;
  if(none) s += ". " + std::to_string(none) + " instruments with no bars yet";
  return s + ".";
}

// ---- the calendar branch ----
inline std::string narrate(const CalendarDay &d) {
  return "Calendar for " + d.date + ": " + std::to_string(d.entries) + " scheduled (" + std::to_string(d.macro) +
         " macro releases, " + std::to_string(d.central_bank) + " central bank, " + std::to_string(d.earnings) +
         " earnings); " + std::to_string(d.released) + " released, " + std::to_string(d.postponed) + " postponed.";
}

inline std::string num_or(double v, const std::string &unit = "") {
  if(v != v) return "n/a";
  char b[48];
  snprintf(b, sizeof(b), "%g", v);
  return std::string(b) + (unit.empty() || unit == "EPS" ? "" : unit == "%" ? "%" : " " + unit);
}

inline std::string narrate(const CalendarEntry &e) {
  std::string when = e.time_et.empty() ? "(time not set)" : e.time_et + " ET" + (e.time_firm == "confirmed" ? "" : " (" + e.time_firm + ")");
  std::string s = e.name + (e.period.empty() ? "" : " (" + e.period + ")") + ", " + when;
  if(!e.agency.empty()) s += ", " + e.agency;
  s += ", " + e.importance + " importance: " + e.status + ".";
  if(e.consensus == e.consensus) s += " Consensus " + num_or(e.consensus, e.unit) + " (" + e.consensus_source + ").";
  else if(e.kind != "central_bank") s += " No consensus (no licensed source).";
  if(e.prior == e.prior) s += " Prior " + num_or(e.prior, e.unit) + ".";
  if(e.actual == e.actual) s += " Actual " + num_or(e.actual, e.unit) + " (" + e.actual_source + ").";
  if(e.surprise == e.surprise) { char b[64]; snprintf(b, sizeof(b), " Surprise %+.2f, %s.", e.surprise, e.surprise_basis.c_str()); s += b; }
  if(!e.revisions.empty()) s += " " + std::to_string(e.revisions.size()) + (e.revisions.size() == 1 ? " revision: " : " revisions: ") +
                                e.revisions.back() + ".";
  if(e.status == "postponed") s += " No actual came after its time: postponed (a shutdown or a delay).";
  return s;
}

} // namespace newsdb

#endif
