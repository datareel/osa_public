// SPDX-License-Identifier: GPL-3.0-or-later
// news_hot_list.h: the news hot list from osa_prod's own store (A155). osa_prod dropped the old OSA's hot worker, but the SIP inputs
// gather, the hold plans and the hold model's symbols still read news/hot/hot_list.json, so after the takeover they
// read the old OSA's last file (12/19) and found nothing fresh. This writes that file again, in the old OSA's path and
// entry fields, with the old OSA's entry rules (cpp/osa_news_hot/hot.h qualify), simplified:
//
//   * a hot rating (explode, up_lot, down_lot, dumped) at rating_conf >= min_conf, or a reaction watch: up_little
//     with a rule in react_rules, seen within react_window_min of publication
//   * the re-check of a reaction watch (the old OSA worker.h recheck_react + check.h react_read; recheck_watches below,
//     setting `recheck`, off as shipped: the watch then stays up_little): each pass reads the stock's closed 1 minute
//     bars since the item was seen (the market feed's bars1m cache; no request) and promotes the watch to up_lot
//     ("rating_after", "recheck") once it rose recheck_min_move on recheck_min_dollars traded and recheck_volume_ratio
//     times its own volume pace before the news, within react_window_min of publication; the window over without that
//     confirms it as it was (up_little, kept; the old OSA's "confirmed as it was")
//   * about the stock: an item naming 1 to max_symbols stocks (osa_prod's store has no per-company rating; a round-up of
//     many stocks is not about one)
//   * seen within max_age_min of publication ("old news" otherwise), published within keep_hours of the run
//   * liquid: the facts cache's price >= min_price and avg_volume >= min_avg_volume when known ("unknown" passes)
//
//   * a stock moving right now (A474, the old OSA hot.h / check.h with movers.h: news/hot/movers_1m.json, written by the
//     1-minute trigger's pass before the open and after the close, at most movers_max_age_sec old; up moving_min_day on
//     at least moving_min_dollars this session): its news passes the average volume floor and needs only
//     moving_min_conf, and a "little" up item in moving_react_rules is on the list however old within max_age_min; the
//     stock has already reacted, so "rating_after" is up_lot. The entry carries the move ("moving")
//   * one entry per story (A474, the old OSA hot.h same_story / story_copies): a later item on the same stock, the same way
//     and not stronger, within story_hours, with a like title or the same rule on the same US Eastern day, is a copy:
//     its key goes in the first entry's "copy_keys", its sources in "apis"
//
// Not ported: the calibrated confidence (the closed-market queue is A273) and the rest of the check (run_prob; the re-check
// reads only the price and volume). One entry per
// item and stock (key "<id>:<SYMBOL>"), newest first.
#ifndef OSA_NEWS_HOT_LIST_H
#define OSA_NEWS_HOT_LIST_H

#include <string>
#include <vector>

#include "news_hot.h"
#include "news_item.h"

namespace osa::news::hot {

struct HotListSettings {
  std::vector<std::string> ratings = {"explode", "up_lot", "down_lot", "dumped"};
  double min_conf = 0.5;
  int max_age_min = 240, keep_hours = 24, react_window_min = 60, max_symbols = 3;
  // A273: news of the closed market (20:00-04:00, a weekend, a holiday) ages from the next session's 04:00
  // (calendar.h news_fresh_from; the entry's "fresh_at") when it is at most closed_max_hours old then (0: aged
  // from its publication, as before)
  int closed_max_hours = 96;
  double min_price = 0, min_avg_volume = 300000;
  double moving_min_day = 0.10, moving_min_dollars = 50000, moving_min_conf = 0.2, story_hours = 6, story_min_like = 0.5;
  int movers_max_age_sec = 300;
  std::vector<std::string> react_rules = {"contract / launch", "FDA filing / designation", "price target raised", "beat",
                                          "buyback / dividend", "regains compliance", "good words"};
  std::vector<std::string> moving_react_rules = {"contract / launch", "FDA filing / designation", "price target raised", "beat",
                                                 "buyback / dividend", "regains compliance", "good words", "no rule (neutral)"};
  // the re-check of the reaction watches (recheck_watches; etc/news_hot.json "recheck", ...). Off: the list as before
  bool recheck = false;
  double recheck_min_move = 0.03;       // the old OSA check.h react_move: up 3% from the price when the item was seen
  double recheck_volume_ratio = 2.0;    // the old OSA check.h react_volume: 2x its own volume pace before the news (0: off)
  double recheck_min_dollars = 50000;   // the old OSA check.h react_day_dollars: traded since the item was seen
  int recheck_max = 20;                 // the old OSA news_plan.cpp provisional_max: watches re-checked per pass
};

// the same story told twice: like titles (pairs of neighbouring words); a correction is never a copy
bool same_story(const std::string &a, const std::string &b, double min_like = 0.5);
// {SYM: {"day", "last", "dollars", ...}} of root/news/hot/movers_1m.json; {} when missing or older than max_age_sec at now
OJ load_movers(const std::string &root, Ts now, int max_age_sec = 300);

// {"updated": "<UTC ISO>Z", "source": "osa_prod news store", "items": [...]} from the store's day files (items_dir/<ET
// day>.jsonl, the run's day and the one before (A273: the 5 days before with closed_max_hours); one item per id, its last line; an item fetched after now is left
// out, as in a replay) and the facts cache ({"symbols": {SYM: {price, avg_volume, float_shares, market_cap}}})
OJ build_hot_list(const std::string &items_dir, const OJ &facts, Ts now, const HotListSettings &s = HotListSettings(),
                  const OJ &movers = OJ::object());

// ---- the re-check of the reaction watches (the old OSA worker.h recheck_react, check.h react_read)
// A watch: an entry with "react", rating up_little and no "rating_after" (a stock already moving is up_lot by A474).
// The first recheck_max watches in the list's order (newest first) are checked; the others stay as they are.
// recheck_symbols: their symbols, once each, and `from` the earliest bar a check reads (30 minutes before the earliest
// start); the bars to pass to recheck_watches are the closed 1 minute bars of these from `from` to now.
std::vector<std::string> recheck_symbols(const OJ &doc, Ts now, const HotListSettings &s, Ts &from);
// For each checked watch, start t0 = when it was seen ("seen", or "fresh_at" when later: closed-market news is
// measured from the next session's 04:00) and window end = "fresh_at" (else "published") + react_window_min. The base
// price is the close of the last bar before t0 (else the open of the first bar from t0); then bar by bar from t0 to
// the window end, as the old OSA checked once a minute: move = close / base - 1, dollars = the sum of volume x vwap
// (close without a vwap), volume ratio = the volume since t0 / max(the 30 minutes before t0's volume per minute x
// the minutes since t0 (the bar's start - t0 + 1 minute), 2000 shares). The first bar with move >=
// recheck_min_move, dollars >= recheck_min_dollars and ratio >= recheck_volume_ratio promotes the watch:
// "rating_after" up_lot, "check" {verdict upgrade, rating_after, reasons}, "recheck" {"at" (the bar's end), "move",
// "dollars", "volume_ratio", "minutes", "base", "price"; "verdict" upgrade}. Not promoted: kept while now is before
// the window end; after it, when its bars covered some of the window (no reaction), kept as it was (up_little) with
// "recheck" {"verdict" confirmed, "at" (the window end), and the last read: "move", "dollars", "volume_ratio",
// "minutes", "base", "price"}, as the old OSA; kept as before, unmarked, when it had no bar there (no read: the feed
// does not follow every stock). The decisions go in doc["recheck"] {"at", "checked", "promoted", "waiting",
// "confirmed", "no_bars", "over_cap"} (keys; "confirmed" with its last read). The same bars give the same list:
// a promotion is the first bar that met the rule, so a later fall does not undo it. Returns doc["recheck"]; off
// (s.recheck false): doc unchanged, null.
OJ recheck_watches(OJ &doc, const std::map<std::string, Bars> &bars, Ts now, const HotListSettings &s);

// ---- the news hot picks (A197; the old OSA cpp/osa_news_hot/worker.h wake + add_pick, config wake_pick)
// the old OSA's hot worker made an up item a hot pick for the day when it woke the trader for it (the SIP run that wake
// asked for then analyzed the stock even when the screener missed it). osa_prod has no wake; the same rules decide the pick:
//   * a tradeable entry: explode or up_lot by its rating_after (a stock already moving, A474), else its rating; a
//     reaction watch without a move, up_little, is never picked
//   * in the fast window: a trading day, fast_from (04:00) to fast_to (20:00, moved back as much as the close on an
//     early close day)
//   * not seen only from the per-symbol enrich sources (wake_enrich_apis in etc/news_hot.json)
//   * published at most wake_max_age_min (45) before now; news of the closed market (after the last close, before
//     today's fast_from) is aged from fast_from
//   * once a day per symbol and rule unless the score rose: the dedupe state news/hot/wake_dedupe.json (the old OSA's
//     path and format: {"day", "woken": {"SYM|rule": score}})
// The pick: manual:news_hot, priority 3, until the day's end, reason "news hot <rating>: <first 100 of the title>".
struct WakePickSettings {
  bool wake_pick = true;
  int wake_max_age_min = 45;
  std::vector<std::string> enrich_apis;   // provider names in config only: etc/news_hot.json (the old OSA: the one per-symbol source)
  std::string fast_from = "04:00", fast_to = "20:00";
  int closed_max_hours = 96;   // A273 (HotListSettings::closed_max_hours)
};
bool in_fast_window(Ts now, const WakePickSettings &w);
// etc/news_hot.json ($OSA_PROD_DATA/etc first, else the repo's): {"wake_pick", "wake_max_age_min", "wake_enrich_apis",
// "fast_from", "fast_to", "closed_max_hours" (A273, 0-336)}; a missing file keeps the defaults, a key of the wrong kind or an unknown key is refused;
// with `list`, also the re-check's "recheck" (true / false), "recheck_min_move" (0-1),
// "recheck_volume_ratio" (0-100), "recheck_min_dollars" (0 or more), "recheck_max" (0-500) into it (checked either way)
bool load_wake_settings(const std::string &prod_root, const std::string &repo_dir, WakePickSettings &w, std::string &why,
                        HotListSettings *list = nullptr);
// the picks of a hot list doc at now into root/picks; returns the tickers picked (in the list's order, oldest first)
std::vector<std::string> wake_picks(const std::string &root, const OJ &hot_list, Ts now, const WakePickSettings &w = WakePickSettings(),
                                    const std::string &id_suffix = "");

// A479: the stocks whose strong news (explode, up_lot, down_lot, dumped) is at most max_age_min old, newest first, at
// most max_symbols: the market feed follows them, so a stock in the news has 1 minute prices before a list picks it
std::vector<std::string> news_feed_symbols(const OJ &hot_list, Ts now, int max_age_min = 120, size_t max_symbols = 60);
// $OSA_PROD_DATA/var/news/news_symbols.json (schema news_symbols/1), rewritten only when it changes
bool write_news_symbols(const std::string &prod_data, const std::vector<std::string> &symbols);

// osa_services news hot list --live | --items DIR --facts FILE [--bars DIR] [--at EPOCH] [--out FILE]: writes
// <output root>/news/hot/hot_list.json (live: the job news_hot_list; refused while the old OSA owns the feeds). The
// re-check (hs.recheck) reads bars_dir/<ET day>/<SYMBOL>.json: live, the output root's var/osa_sip/cache/bars1m
// (the old OSA's, read only, when osa_prod has none yet, as the 1-minute pass); else --bars (none: no bars, nothing promoted)
int hot_list_main(const std::string &prod_root, const std::string &jobs, bool live, const std::string &items, const std::string &facts,
                  const std::string &out, Ts now, const WakePickSettings &w = WakePickSettings(),
                  const HotListSettings &hs = HotListSettings(), const std::string &bars_dir = "");

}  // namespace osa::news::hot

#endif
