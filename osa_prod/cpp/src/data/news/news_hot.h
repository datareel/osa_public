// SPDX-License-Identifier: GPL-3.0-or-later
// news_hot.h: the news/hot files OTT reads (cpp/ott_scans/runners_scan.h), written by osa_prod in the old OSA's paths, fields
// and line format under the output root (output_root.h: $OSA_PROD_DATA/staging/osa_data until the takeover).
// The logic is the old OSA's cpp/osa_news_hot/pm_trigger.h and runners.h, simplified (docs/news_service.md "news/hot"):
//
//   news/hot/pm_triggers.jsonl                the 1-minute price / volume trigger's fires (04:00-09:30, 16:00-20:00 ET)
//   news/hot/ah_watch/<day>.json              the after-hours watch (the post passes' movers), closes_<day>.json
//   news/hot/ah_watch/overnight_<day>.json    the overnight scan (20:00-04:00, the overnight venue's snapshots)
//   news/hot/gap_plan/<day>.json              the 04:01 gap plan (after hours + overnight + the first premarket prints)
//   news/hot/runners.json                     the runner detector (news items, today's halts, 1 minute bars)
//   news/bus/events.jsonl, news/bus/wake      the fires' "spike" events and the plan's "gap_plan" event
//
// Kept out (subsystem_review.md "osa_news_hot"): the trader wakes and SIP run asks (the hot picks are back, A197; movers_1m.json too, A474), the
// learn priors and the session movers screen as a runner source. The trigger's fired state is read back from
// pm_triggers.jsonl (a restart does not fire a symbol again). Quotes come through the Market interface: recorded
// files in tests and replays; the live snapshots belong to the market data port (osa_prod makes no market data call).
#ifndef OSA_NEWS_HOT_H
#define OSA_NEWS_HOT_H

#include <functional>
#include <map>
#include <set>
#include <string>
#include <utility>
#include <vector>

#include "calendar.h"
#include "news_item.h"

namespace osa::news::hot {

struct Bar {
  Ts t = 0;
  double o = 0, h = 0, l = 0, c = 0, v = 0, vw = 0;
};
using Bars = std::vector<Bar>;

// one stock's snapshot (Alpaca's shape: latestTrade, dailyBar, prevDailyBar)
struct Snap {
  double last = 0;
  Ts last_t = 0;
  std::string daily_day;   // the daily bar's UTC date, YYYY-MM-DD
  Ts daily_t = 0;
  double daily_c = 0, daily_v = 0, daily_vw = 0, prev_c = 0;
};

class Market {
public:
  virtual ~Market() = default;
  // every listed stock's snapshot at now; feed "sip" (the trigger) or "boats" (the overnight venue)
  virtual bool snapshots(const std::string &feed, Ts now, std::map<std::string, Snap> &out, std::string &why) = 0;
  // the time of the newest snapshots of a feed at or before now: 0 = none, -1 = not known (the boats pass then
  // reads snapshots() as before)
  virtual Ts newest_snapshot(const std::string &feed, Ts now) {
    (void)feed, (void)now;
    return -1;
  }
  // the closed 1 minute bars (t + 60 <= now) of these symbols from `from` on, oldest first
  virtual std::map<std::string, Bars> bars(const std::vector<std::string> &symbols, Ts from, Ts now) = 0;
  // the asset names (the fund filter); empty when unknown
  virtual std::map<std::string, std::string> names() = 0;
};

// Files: bars_dir/<ET day>/<SYMBOL>.json (the old OSA's bars1m cache shape: [{"t","o","h","l","c","v","vw"}]);
// snaps_dir/<feed>/<epoch>.json (Alpaca's snapshots document, a "_source" string skipped; the newest at or before now
// is used; "" = none); assets_file {"SYM": "name"} (optional). Live: the market data port's snapshots
// <output root>/market/snapshots/<feed>/ (sip, boats) and market/snapshots/assets.json, at most max_age_sec old.
class FileMarket : public Market {
public:
  FileMarket(std::string bars_dir, std::string snaps_dir, std::string assets_file)
      : bars_(std::move(bars_dir)), snaps_(std::move(snaps_dir)), assets_(std::move(assets_file)) {}
  int max_age_sec = 0;   // > 0: a newest snapshots file older than this (at now) is refused (live runs)
  bool snapshots(const std::string &feed, Ts now, std::map<std::string, Snap> &out, std::string &why) override;
  Ts newest_snapshot(const std::string &feed, Ts now) override;
  std::map<std::string, Bars> bars(const std::vector<std::string> &symbols, Ts from, Ts now) override;
  std::map<std::string, std::string> names() override;

private:
  Ts newest_file(const std::string &feed, Ts now, std::string &path) const;
  std::string bars_, snaps_, assets_;
};
bool parse_snapshots(const std::string &text, std::map<std::string, Snap> &out);
Bars parse_bars_json(const std::string &text);

// ---- the 1-minute trigger (pm_trigger.h)
OJ defaults();   // the old OSA's pmt::defaults() less the wake keys (pm_pick and its budgets are back, A197)
struct Eval {
  bool trigger = false, moving = false;
  double day = 0, recent = 0, ratio = 0, recent_dollars = 0, dollars = 0, high = 0;
};
Eval evaluate(const Bars &bars, double last, double ref, Ts session_start, Ts now, const OJ &cfg);
// "pre" / "post" / "regular" / ""; with the day, an early close moves the post window to it (A446)
std::string window_of(const std::string &windows, int minute, const cal::Date &day = cal::Date{0, 0, 0});
struct Fired {
  int n = 0;
  double price = 0;
  Ts t = 0;
};
// the day's fires per symbol, read back from pm_triggers.jsonl (ET day of each line's time)
std::map<std::string, Fired> fired_from(const std::string &pm_triggers, const std::string &day);
bool may_fire(const std::map<std::string, Fired> &fired, const std::string &sym, double last, Ts now, const OJ &cfg);

// readers the gap plan scores with
using CatalystFn = std::function<OJ(const std::string &sym, const std::string &since)>;
using FloatFn = std::function<double(const std::string &sym)>;
// the old OSA's pm_catalyst on osa_prod's store: the best item about the stock (subjects) since `since`
OJ store_catalyst(const std::string &items_dir, const std::string &sym, const std::string &since, Ts now);
// the facts file ({"symbols": {SYM: {...}}}); {} when missing
OJ load_facts(const std::string &path);

struct PassResult {
  std::string kind, phase, error;
  std::string note;   // a pass that had nothing to do yet (the boats pass before the overnight snapshots): not an error
  long scanned = 0, candidates = 0;
  OJ movers = OJ::object(), triggers = OJ::array(), gap_plan;   // gap_plan null when not made
  int bus_events = 0;
  OJ picks = OJ::array();   // the tickers of the hot picks the pass wrote (A197), in order
  std::string picks_error;
};
// One pass at now into root (the output root): kind "minute" (pre / post windows, the after-hours watch, the gap
// plan at pm_gap_plan_at) or "boats" (20:00-04:00). bus: also publish the fires and the plan on news/bus.
// The boats pass, as the old OSA's worker (which runs it only from 20:00 to 04:00 ET): outside the overnight session,
// and in its first kBoatsWaitSec while no boats snapshot of this session (20:00 ET on) exists yet, it is ok with a
// "waiting" note and writes nothing; on a night with no overnight session (cal::overnight_open: Friday 20:00 to
// Sunday 20:00, the night before a holiday) it is ok with a "skipped: no overnight session" note and writes nothing;
// a snapshot missing or stale in an open session after the wait is still an error.
constexpr int kBoatsWaitSec = 600;
// 12/24: the minute pass of 04:00 ran before the day's first sip snapshot; the first 5 minutes of the pre-market wait
// for it (exit 0, "waiting"), a stale snapshot after them is a failure (cal::before_first_input)
constexpr int kFirstSnapshotGraceMin = 5;
// ---- the hot picks of a pass (A197; the old OSA worker.h pm_apply with pm_pick)
// "1-min trigger: SYM +5% in 10 min (+5% on the day) on 11.8x volume, $25K traded"
std::string fire_reason(const OJ &fire, const OJ &cfg);
// the fires of one pass that become picks, the most dollars in the lookback first: the first pm_max_fires_per_pass
// of that order (an after-hours fire is a watch only), while fewer than pm_max_picks_per_hour picks were made in the
// hour before (used_last_hour + the ones made here); (symbol, reason)
std::vector<std::pair<std::string, std::string>> fire_picks(const OJ &fires, const OJ &cfg, size_t used_last_hour);
// "gap plan #1 (score 6.2): AH +162%, overnight +152%, 04:00 +52%, $12.6M, float 3.7M, news: <80 of the title>"
std::string gap_plan_reason(int rank, const OJ &row);

// picks (A197, cfg pm_pick): the best pm_max_fires_per_pass fires of a premarket pass (pm_max_picks_per_hour) and
// every stock of the gap plan become hot picks for the day in root/picks (manual:pm_trigger, manual:gap_plan,
// priority 3), as the old OSA's hot worker added them
PassResult pass(const std::string &root, Ts now, const OJ &cfg, const std::string &kind, Market &m, const CatalystFn &cat,
                const FloatFn &flt, bool bus = true, bool picks = false);

// ---- the runner detector (runners.h)
OJ runner_defaults();
std::string session_phase(Ts now);   // pre (< 09:30 ET) / regular / post (from the close)
// one stock's read, null without bars of today; news: the strong item {"rating", "title", "time"} or null
OJ runner_score(const Bars &bars, Ts now, const OJ &facts, const OJ &news, bool halted, const OJ &s);
struct RunnerInputs {
  std::vector<std::pair<std::string, OJ>> hot;   // symbol, its newest explode / up_lot item (oldest first)
  std::vector<std::string> halts;                // today's halted symbols
};
// the candidates from osa_prod's store at now: explode / up_lot items of the last hot_hours, today's halt items
RunnerInputs runner_inputs(const std::string &items_dir, Ts now, const OJ &s);
// one pass: writes root/news/hot/runners.json and returns it. bus: each runner also goes on the event bus once a day
// (A206, the old OSA worker.h runners_to_bus): kind "spike", rating "runner", source "runner_detector"; the day's sent
// symbols are read back from news/bus/events.jsonl, since each pass is its own process
OJ detect_runners(const std::string &root, const RunnerInputs &in, const OJ &facts, const OJ &settings, Market &m, double now,
                  bool bus = true);
// the symbols whose runner spike is on the bus already for the ET day of `now` (A206)
std::set<std::string> runner_spikes_sent(const std::string &root, Ts now);

// JSON the way Python's json.dumps(v, indent=1) writes it
std::string py_dumps_indent1(const OJ &v);

// `osa_services news hot minute|boats|runners [--recorded DIR] [--at EPOCH] [--out DIR] [--live]`
// repo_dir: the repo's etc/news_hot.json when $OSA_PROD_DATA/etc/news_hot.json is missing (the news hot picks' settings)
int hot_main(const std::string &prod_root, const std::string &jobs, const std::map<std::string, std::string> &opt,
             const std::vector<std::string> &pos, const std::string &repo_dir = "");

}  // namespace osa::news::hot

#endif
