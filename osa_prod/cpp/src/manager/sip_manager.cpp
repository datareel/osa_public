// SPDX-License-Identifier: GPL-3.0-or-later
#include "ai_learning.h"
#include "market_table.h"
#include "sip_manager.h"

#include <ctime>

#include "ai_limits.h"
#include "ai_memory_edit.h"
#include "screeners.h"
#include "ledger_export.h"

#include "audit.h"
#include "broker_switches.h"
#include "cash_flows.h"
#include "api_live.h"
#include "json_get.h"
#include "manual_orders.h"
#include "output_root.h"
#include "level2_book.h"
#include "level2_context.h"

#include <sys/stat.h>

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <filesystem>
#include <fstream>
#include <optional>
#include <tuple>

#include "daily_report.h"
#include "short_rules.h"

namespace fs = std::filesystem;

namespace osa {

static long long mtime_ns(const std::string &p) {
  struct stat st {};
  if(::stat(p.c_str(), &st) != 0) return -1;
  return static_cast<long long>(st.st_mtim.tv_sec) * 1000000000LL + st.st_mtim.tv_nsec;
}

std::unique_ptr<LiveSource> LiveSource::recorded(const std::string &fixture, const cal::Date &day) {
  auto s = std::make_unique<LiveSource>("", "");
  s->recorded_ = true;
  s->bars_dir_ = fixture + "/bars";
  FixtureSource f(fixture);
  s->rec_rows_ = f.plan(day);
  return s;
}

// A258: what makes a row new to a core: its levels and what the core's rules decide on (side, score, direction,
// entry state and style, session day). Before, only the symbol and levels: a row whose score, direction or entry
// state changed at the same levels was never offered again. The market statistics (change, rvol, ...) are not part
// of it (they change every run); a waiting row gets them with the list (take_list).
static std::string row_key(const PlanRow &r) {
  auto num = [](double v) { return std::isfinite(v) ? std::to_string(v) : std::string("nan"); };
  return r.symbol + "|" + std::to_string(r.buy) + "|" + std::to_string(r.stop) + "|" + std::to_string(r.t1) + "|" +
         std::to_string(r.t2) + "|" + std::to_string(r.add) + "|" + (r.side == Dir::Short ? "s" : "l") + "|" + num(r.score) + "|" +
         r.direction + "|" + r.entry_state + "|" + r.entry_style + "|" + r.session_day;
}

void LiveSource::mark_seen(const std::vector<PlanRow> &rows) {
  for(const PlanRow &r : rows) seen_.insert(row_key(r));
}

void LiveSource::restore_pending(const std::vector<PlanRow> &rows) {
  for(const PlanRow &r : rows) {
    if(!seen_.insert(row_key(r)).second) continue;   // traded before the stop
    pending_.push_back(r);
    auto h = restored_.emplace(row_key(r), r.time);   // A258: read, not yet traded
    if(!h.second) h.first->second = std::min(h.first->second, r.time);
  }
}

bool LiveSource::take_list(Ts minute_end, std::vector<PlanRow> &list) {
  bool got = false;
  size_t k = 0;
  for(; k < lists_.size() && lists_[k].stamp <= minute_end; k++) {   // the newest due version wins
    list = lists_[k].rows;
    got = true;
  }
  lists_.erase(lists_.begin(), lists_.begin() + static_cast<long>(k));
  return got;
}

std::vector<PlanRow> LiveSource::take_newly_seen() {
  std::vector<PlanRow> v;
  v.swap(newly_);
  return v;
}

std::vector<PlanRow> LiveSource::new_rows(Ts minute_end, const cal::Date &day, Ts wall) {
  std::vector<PlanRow> out;
  if(recorded_) {
    while(rec_next_ < rec_rows_.size() && rec_rows_[rec_next_].time <= minute_end) out.push_back(rec_rows_[rec_next_++]);
    if(!out.empty()) {   // A258: a recorded day's list is every row recorded so far (its plan file only grew)
      ListVersion lv;
      lv.stamp = out.back().time;
      std::map<std::string, size_t> at;
      for(size_t i = 0; i < rec_next_; i++) {
        auto h = at.find(rec_rows_[i].symbol);
        if(h == at.end()) {
          at[rec_rows_[i].symbol] = lv.rows.size();
          lv.rows.push_back(rec_rows_[i]);
        } else lv.rows[h->second] = rec_rows_[i];
      }
      lists_.push_back(std::move(lv));
    }
    return out;
  }
  if(no_list_) return out;
  if(wall < minute_end) wall = minute_end;
  std::string phase = cal::session_name(cal::session_at(minute_end));
  bool new_list = false;   // A480
  std::string csv = short_ ? plan_csv_path(short_root_, true, phase) : long_root_.empty() ? csv_ : long_plan_csv(long_root_, phase, extended_);
  // A258: a long core's regular session list that is another day's falls back to the blended list (the old OSA
  // session_rows); the blended file's version is part of what is read
  std::string blended = long_root_.empty() || short_ ? "" : long_plan_csv(long_root_, "", false);
  bool fallback = !blended.empty() && phase == "regular" && csv != blended;
  long long mt = mtime_ns(csv);
  long long bmt = fallback ? mtime_ns(blended) : -1;
  std::string sig = csv + "|" + std::to_string(mt) + "|" + std::to_string(bmt) + "|" + (long_root_.empty() || !extended_ ? "" : phase);   // the session decides the rows too
  if(mt < 0 && !long_root_.empty() && csv != csv_read_ && !csv_read_.empty()) {
    // A258: the session's own list is not there (yet): the session's list is empty, not the last session's
    csv_read_ = csv;
    csv_mtime_ = -1;
    list_sig_ = sig;
    ListVersion lv;
    lv.stamp = wall;
    lists_.push_back(std::move(lv));
  }
  if(mt >= 0 && !(mt == csv_mtime_ && csv == csv_read_ && sig == list_sig_)) {
    std::string text;
    if(read_text(csv, text)) {   // a failed read is tried again next cycle (before, the mtime was taken first)
      csv_mtime_ = mt;
      csv_read_ = csv;
      list_sig_ = sig;
      // a row new in this version of the file exists since the file was written, at the latest since now
      Ts written = static_cast<Ts>(mt / 1000000000LL);
      Ts stamp = written > 0 && written < wall ? written : wall;
      std::vector<PlanRow> parsed = parse_plan_csv(text, stamp);
      std::string read_from = csv;
      if(!long_root_.empty()) {   // A258: the session's list for today, as the old OSA's session_rows
        // the session check applies to a session's own list (extended_hours); a core without it trades the blended
        // list in the regular session only, as before
        std::vector<PlanRow> today = session_list_rows(parsed, extended_ ? phase : std::string("regular"), cal::iso(day));
        if(fallback && today.empty() && !parsed.empty()) {   // the regular list is another day's: the blended one
          std::string btext;
          if(bmt >= 0 && read_text(blended, btext)) {
            Ts bw = static_cast<Ts>(bmt / 1000000000LL);
            Ts bstamp = bw > 0 && bw < wall ? bw : wall;
            std::vector<PlanRow> b = parse_plan_csv(btext, bstamp);
            if(!b.empty() && (b[0].session_phase.empty() || b[0].session_phase == "regular")) {
              today = session_list_rows(b, phase, cal::iso(day));
              stamp = bstamp;
              read_from = blended;
            }
          }
        }
        parsed.swap(today);
      }
      if(news_) {   // tech_entry_news: the ratings from the list's internal twin
        std::string twin = plan_twin_path(read_from), ttext;
        if(!twin.empty() && read_text(twin, ttext)) add_news_ratings(parsed, ttext);
      }
      ListVersion lv;
      lv.stamp = stamp;
      for(PlanRow r : parsed) {
        if(!r.session_day.empty() && r.session_day.substr(0, 10) != cal::iso(day)) continue;
        lv.rows.push_back(r);
        // A258: a version holding a row read before the restart existed since that row was read: the list and the row
        // are handed to the same minute, as before the restart
        auto h = restored_.find(row_key(r));
        if(h != restored_.end()) lv.stamp = std::min(lv.stamp, h->second);
        if(!seen_.insert(row_key(r)).second) continue;
        pending_.push_back(r);
        newly_.push_back(r);
      }
      lists_.push_back(std::move(lv));
      restored_.clear();   // only the first version read after the restart
      base_rows_ = lists_.back().rows;
      new_list = true;
    }
  }
  if(carry_until_ > 0 && phase == "regular" && !long_root_.empty() && !short_) carry(minute_end, day, new_list);
  std::vector<PlanRow> keep;
  for(PlanRow &r : pending_) (r.time <= minute_end ? out : keep).push_back(r);
  pending_.swap(keep);
  return out;
}

bool carried_row(const PlanRow &pre, const std::vector<Bar> &bars, Ts minute_end, int until, PlanRow &out) {
  if(pre.side == Dir::Short || pre.buy <= 0 || !(pre.change >= 0.10)) return false;
  Px high = 0;
  for(const Bar &b : bars) {
    int m = cal::to_et(b.t).minute;
    if(m < 240) continue;
    if(m >= until || b.t + 60 > minute_end) return false;
    if(m >= 570 && high > 0 && b.c > high) {
      double k = static_cast<double>(b.c) / static_cast<double>(pre.buy);
      auto at = [&](Px p) { return p > 0 ? tick_round(static_cast<Px>(std::llround(static_cast<double>(p) * k))) : p; };
      out = pre;
      out.buy = at(pre.buy);
      out.add = at(pre.add);
      out.stop = at(pre.stop);
      out.t1 = at(pre.t1);
      out.t2 = at(pre.t2);
      out.entry_state = "Pre-market runner";
      out.session_phase = "regular";
      out.time = b.t + 60;
      return true;
    }
    high = std::max(high, b.h);
  }
  return false;
}

void LiveSource::carry(Ts minute_end, const cal::Date &day, bool new_list) {
  std::vector<PlanRow> now;
  if(cal::to_et(minute_end).minute <= carry_until_) {
    std::string pre = long_plan_csv(long_root_, "pre", true), text;
    long long mt = mtime_ns(pre);
    if(mt >= 0 && mt != pre_mtime_ && read_text(pre, text)) {
      pre_mtime_ = mt;
      pre_rows_ = session_list_rows(parse_plan_csv(text, minute_end), "pre", cal::iso(day));
    }
    std::set<std::string> have;
    for(const PlanRow &r : base_rows_) have.insert(r.symbol);
    for(const PlanRow &r : pre_rows_) {
      if(have.count(r.symbol)) continue;
      J j;
      PlanRow x;
      if(read_json((fs::path(osa_) / "var/osa_sip/cache/bars1m" / cal::iso(day) / (r.symbol + ".json")).string(), j) &&
         carried_row(r, parse_bars(j), minute_end, carry_until_, x))
        now.push_back(x);
    }
  }
  bool same = now.size() == carried_.size();
  for(size_t i = 0; same && i < now.size(); i++) same = row_key(now[i]) == row_key(carried_[i]);
  carried_ = now;
  if(new_list) lists_.back().rows.insert(lists_.back().rows.end(), now.begin(), now.end());
  else if(!same) {
    ListVersion lv;
    lv.stamp = minute_end;
    lv.rows = base_rows_;
    lv.rows.insert(lv.rows.end(), now.begin(), now.end());
    lists_.push_back(std::move(lv));
  }
  for(PlanRow &r : now)
    if(seen_.insert(row_key(r)).second) {
      pending_.push_back(r);
      newly_.push_back(r);
    }
}

std::vector<std::pair<std::string, Bar>> LiveSource::bars_at(const cal::Date &day, Ts start,
                                                             const std::set<std::string> &symbols) {
  std::vector<std::pair<std::string, Bar>> out;
  for(const std::string &s : symbols) {
    std::string p = recorded_ ? (fs::path(bars_dir_) / (s + ".json")).string()
                              : (fs::path(osa_) / "var/osa_sip/cache/bars1m" / cal::iso(day) / (s + ".json")).string();
    Cached &c = cache_[s];
    long long mt = mtime_ns(p);
    // 12/24 (OPEN 06:56 on public_hv, FOFO 11:46 on the AI Trader): a stock that left the list and rejoins it is reread
    // with the feed's refill of its day; the minutes refilled from when it was followed before are no late bars of a
    // stock being followed (nothing traded it in between, it held nothing: a held stock never leaves the set), so
    // they are not counted or alerted. Late bars of a stock followed minute by minute still are.
    const bool rejoined = c.asked >= 0 && start - c.asked > 60;
    if(mt >= 0 && mt != c.mtime) {
      J j;
      if(read_json(p, j)) {
        bool reread = c.mtime >= 0;
        c.mtime = mt;
        std::map<Ts, Bar> was;
        was.swap(c.bars);
        for(const Bar &b : parse_bars(j))
          if(cal::to_et(b.t).date == day) {
            c.bars[b.t] = b;
            // A199: a bar of a minute already asked for that was not there then (recorded days: never)
            if(!recorded_ && reread && !rejoined && c.first_asked >= 0 && b.t >= c.first_asked && b.t <= c.asked && b.t < start && !was.count(b.t))
              late_.push_back({s, b});
          }
      }
    }
    if(!c.history_given && c.mtime >= 0) {   // A282: the day so far (from 04:00) as the bars' history
      c.history_given = true;
      for(auto it = c.bars.begin(); it != c.bars.end() && it->first < start; ++it)
        if(cal::to_et(it->first).minute >= 240) history_.push_back({s, it->second});
    }
    if(c.first_asked < 0) c.first_asked = start;
    c.asked = std::max(c.asked, start);
    auto it = c.bars.find(start);
    if(it != c.bars.end()) out.push_back({s, it->second});
  }
  return out;
}

std::vector<std::pair<std::string, Bar>> LiveSource::take_history() {
  std::vector<std::pair<std::string, Bar>> v;
  v.swap(history_);
  std::stable_sort(v.begin(), v.end(), [](const auto &a, const auto &b) { return a.second.t < b.second.t; });
  return v;
}

std::vector<std::pair<std::string, Bar>> LiveSource::take_late() {
  std::vector<std::pair<std::string, Bar>> v;
  v.swap(late_);
  std::stable_sort(v.begin(), v.end(), [](const auto &a, const auto &b) { return a.second.t < b.second.t; });
  return v;
}

Liquidity LiveSource::window(const std::string &symbol, Ts from, Ts to) const {
  Liquidity l;
  auto it = cache_.find(symbol);
  if(it == cache_.end() || it->second.mtime < 0) return l;
  l.known = true;
  for(auto b = it->second.bars.lower_bound(from); b != it->second.bars.end() && b->first < to; ++b) {
    l.bars++;
    l.dollars += b->second.c * b->second.v;
  }
  return l;
}

StoreNewsVeto::StoreNewsVeto(std::string prod_data, std::string record) : view_(std::move(prod_data)), record_(std::move(record)) {
  for(const J &r : read_jsonl(record_))
    if(r.value("type", "") == "news_veto" && r.contains("symbol") && r.contains("t"))
      seen_[{r["symbol"].get<std::string>(), r["t"].get<Ts>()}] = NewsAnswer{r.value("refuse", false), r.value("why", std::string())};
}

NewsAnswer StoreNewsVeto::check(const std::string &symbol, Ts now, const TradeSettings &t) {
  auto key = std::make_pair(symbol, now);
  auto it = seen_.find(key);
  if(it != seen_.end()) return it->second;
  if(!read_ || now - read_ >= 60 || now < read_) {
    view_.refresh(now);
    read_ = now;
  }
  news::NewsGate g = news::news_gate(t, view_.check(symbol, now, t.news_veto_hours));
  NewsAnswer a{g.refuse, g.reason};
  seen_[key] = a;
  append_jsonl(record_, J{{"type", "news_veto"}, {"symbol", symbol}, {"t", now}, {"refuse", a.refuse}, {"why", a.why}});
  return a;
}

CacheLiquidity::CacheLiquidity(const LiveSource *src, std::string record) : src_(src), record_(std::move(record)) {
  if(record_.empty()) return;
  for(const J &r : read_jsonl(record_))
    if(r.value("type", "") == "liquidity" && r.contains("symbol") && r.contains("to")) {
      Liquidity l;
      l.known = r.value("known", false);
      l.bars = r.value("bars", 0);
      l.dollars = r.value("dollars", Money(0));
      seen_[{r["symbol"].get<std::string>(), r["to"].get<Ts>()}] = l;
    }
}

Liquidity CacheLiquidity::get(const std::string &symbol, Ts from, Ts to) {
  auto key = std::make_pair(symbol, to);
  auto it = seen_.find(key);
  if(it != seen_.end()) return it->second;
  Liquidity l = src_ ? src_->window(symbol, from, to) : Liquidity();
  seen_[key] = l;
  if(!record_.empty())
    append_jsonl(record_, J{{"type", "liquidity"}, {"symbol", symbol}, {"from", from}, {"to", to}, {"known", l.known}, {"bars", l.bars},
                            {"dollars", l.dollars}});
  return l;
}

static Ts quote_time(const J &o) {
  if(!o.contains("t") || !o["t"].is_string()) return 0;
  std::string t = o["t"].get<std::string>();
  Ts out = 0;
  if(t.size() < 19 || !cal::parse_time(t.substr(0, 19) + "Z", out)) return 0;
  return out;
}

bool SnapshotQuotes::quote(const std::string &symbol, Ts at, Quote &q) {
  std::string best;
  Ts best_t = 0;
  std::error_code ec;
  for(auto &e : fs::directory_iterator(dir_, ec)) {
    std::string n = e.path().filename().string();
    if(n.size() < 6 || n.substr(n.size() - 5) != ".json") continue;
    Ts t = std::atoll(n.c_str());
    if(t > 0 && t <= at && t > best_t) best_t = t, best = e.path().string();
  }
  if(best.empty()) return false;
  if(best != path_) {
    path_ = best;
    seen_ = best_t;
    q_.clear();
    J doc;
    if(read_json(best, doc) && doc.is_object())
      for(auto it = doc.begin(); it != doc.end(); ++it) {
        const J &v = it.value();
        if(!v.is_object() || !v.contains("latestQuote") || !v["latestQuote"].is_object()) continue;
        const J &lq = v["latestQuote"];
        Quote x;
        x.symbol = it.key();
        x.bid = lq.contains("bp") && lq["bp"].is_number() ? px(lq["bp"].get<double>()) : 0;
        x.ask = lq.contains("ap") && lq["ap"].is_number() ? px(lq["ap"].get<double>()) : 0;
        x.t = quote_time(lq);
        x.seen = best_t;
        q_[x.symbol] = x;
      }
  }
  auto it = q_.find(symbol);
  if(it == q_.end()) return false;
  q = it->second;
  return true;
}

bool SnapshotQuotes::usable(const Quote &q, Ts at, int max_age_sec, std::string *why) {
  std::string w;
  if(q.seen <= 0 || q.seen > at) w = "not seen by the minute's end";
  else if(at - q.seen > max_age_sec) w = "the snapshot is " + std::to_string(at - q.seen) + " s old";
  else if(q.t <= 0 || at - q.t > max_age_sec) w = "the quote is " + (q.t > 0 ? std::to_string(at - q.t) + " s old" : std::string("without a time"));
  else if(q.bid <= 0 || q.ask < q.bid) w = "bid / ask not sane";
  if(why) *why = w;
  return w.empty();
}

SipManager::SipManager(ManagerOptions o)
    : o_(std::move(o)), host_(o_.prod_data), jobs_file_((fs::path(o_.prod_data) / "etc" / "jobs.json").string()),
      runner_((fs::path(o_.prod_data) / "logs" / "jobs").string(), o_.repo),
      health_file_((fs::path(o_.prod_data) / "etc" / "health.json").string()),
      alerts_((fs::path(o_.prod_data) / "var" / "alerts.jsonl").string()),
      hold_(host_, HoldManagerOptions{o_.prod_data, o_.osa_data, o_.repo}) {
  // A210: a group manager writes the core files (status, config journal, config audit) and runs the hold steps of its
  // own cores only; the host still reads every core (the ledger folders need the full map)
  if(o_.group != ManagerGroup::All) {
    auto own = [this](const std::string &core, const CoreState &st) { return owns(core, st, cal::to_et(clock_).date); };
    host_.set_owner(own);
    hold_.set_owner(own, o_.group == ManagerGroup::Ai ? "_ai" : "");
    if(o_.group == ManagerGroup::Ai) alerts_.set_source("osa_manager_ai");
  }
  if(o_.recorded.empty() && !o_.osa_data.empty())   // A214: the feed's quote snapshots (live only)
    quotes_ = std::make_unique<SnapshotQuotes>((fs::path(o_.osa_data) / "market/snapshots/sip").string());
  // A204: the job slots handled before a restart are not logged as missed again
  J done;
  if(read_json((fs::path(o_.prod_data) / "var" / "scheduler_done.json").string(), done)) {
    sched_.restore_done(done);
    jobs_record_ = true;
  }
}

SipManager::~SipManager() = default;

// A plan row as an inputs.jsonl record (and back): minute records and rows_seen records (A198) share it
static J row_json(const PlanRow &p) {
  {
    J x{{"time", p.time}, {"ticker", p.symbol}, {"buy", p.buy}, {"add", p.add}, {"stop", p.stop}, {"t1", p.t1},
        {"t2", p.t2}, {"rr", std::isfinite(p.reward_risk) ? J(p.reward_risk) : J(nullptr)},
        {"score", std::isfinite(p.score) ? J(p.score) : J(nullptr)}, {"direction", p.direction},
        {"entry_style", p.entry_style},
        {"change", std::isfinite(p.change) ? J(p.change) : J(nullptr)},
        {"rvol", std::isfinite(p.rvol) ? J(p.rvol) : J(nullptr)},
        {"catalyst", std::isfinite(p.catalyst) ? J(p.catalyst) : J(nullptr)}};
    if(p.side == Dir::Short) x["side"] = "short";   // a short list row (a long row's record is unchanged)
    if(!p.entry_state.empty()) x["entry_state"] = p.entry_state;   // A124 (a row without one: the record is unchanged)
    // A185: every other field the cores read (the ported switches: stop_tiers on atr_pct, target_mode realistic on
    // atr14 / resistance / session_high, the sub-$1 volume floor on reference_price). Before, they were not kept: a
    // restart replayed the day without them and rewrote public's, private_rules's and open_momentum's trades (12/21)
    auto num = [&](const char *k, double v) {
      if(std::isfinite(v)) x[k] = v;
    };
    num("reference_price", p.reference_price);
    num("atr_pct", p.atr_pct);
    num("atr14", p.atr14);
    num("resistance", p.resistance);
    num("session_high", p.session_high);
    num("toxicity", p.toxicity);   // A489
    if(!p.toxicity_why.empty()) x["toxicity_why"] = p.toxicity_why;
    if(p.fund) x["fund"] = true;
    if(!p.session_day.empty()) x["session_day"] = p.session_day;
    if(!p.exit_plan.empty()) x["exit_plan"] = p.exit_plan;
    if(!p.news_rating.empty()) x["news_rating"] = p.news_rating;   // tech_entry_news (only when the core reads it)
    if(!p.news_time.empty()) x["news_time"] = p.news_time;
    return x;
  }
}
static J rows_json(const std::vector<PlanRow> &rows) {
  J r = J::array();
  for(const PlanRow &p : rows) r.push_back(row_json(p));
  return r;
}
J plan_rows_json(const std::vector<PlanRow> &rows) { return rows_json(rows); }

// Bars and rows of one minute as one inputs.jsonl record (and back)
static J bars_json(const std::vector<std::pair<std::string, Bar>> &bars) {
  J b = J::array();
  for(const auto &sb : bars) b.push_back(J::array({sb.first, sb.second.t, sb.second.o, sb.second.h, sb.second.l, sb.second.c, sb.second.v}));
  return b;
}
static std::vector<std::pair<std::string, Bar>> bars_from_json(const J &arr) {
  std::vector<std::pair<std::string, Bar>> bars;
  for(const J &a : arr)
    bars.push_back({a[0].get<std::string>(), Bar{a[1].get<Ts>(), a[2].get<Px>(), a[3].get<Px>(), a[4].get<Px>(), a[5].get<Px>(), a[6].get<Qty>()}});
  return bars;
}
// late: A199, the bars that landed after their minute was traded (applied before this minute, exits only); a minute
// without any keeps the old record
// quotes: A214, the quotes of held symbols with no bar in the minute ([symbol, bid, ask, t, seen]; applied before the
// minute, exits only); a minute without any keeps the old record
static J quotes_json(const std::vector<Quote> &qs) {
  J a = J::array();
  for(const Quote &q : qs) a.push_back(J::array({q.symbol, q.bid, q.ask, q.t, q.seen}));
  return a;
}
static std::vector<Quote> quotes_from_json(const J &arr) {
  std::vector<Quote> qs;
  for(const J &a : arr) qs.push_back(Quote{a[0].get<std::string>(), a[1].get<Px>(), a[2].get<Px>(), a[3].get<Ts>(), a[4].get<Ts>()});
  return qs;
}
// list: A258, the whole plan list of a new file version due in this minute (null: none; a minute without one keeps
// the old record, so a day recorded before A258 replays as it traded)
static J inputs_record(int m, const std::vector<std::pair<std::string, Bar>> &bars, const std::vector<PlanRow> &rows,
                       const std::vector<std::pair<std::string, Bar>> &late = {}, const std::vector<Quote> &quotes = {},
                       const std::vector<PlanRow> *list = nullptr,
                       const std::vector<std::pair<std::string, Bar>> &history = {},
                       const std::map<std::string, DailyStats> &daily = {}) {
  J r{{"type", "minute"}, {"m", m}, {"bars", bars_json(bars)}, {"rows", rows_json(rows)}};
  if(!history.empty()) r["history"] = bars_json(history);   // A282
  if(!daily.empty()) r["daily"] = daily_stats_json(daily)["symbols"];   // A277
  if(!late.empty()) r["late"] = bars_json(late);
  if(!quotes.empty()) r["quotes"] = quotes_json(quotes);
  if(list) r["list"] = rows_json(*list);
  return r;
}
static PlanRow row_from_json(const J &x);
static void from_record(const J &rec, std::vector<std::pair<std::string, Bar>> &bars, std::vector<PlanRow> &rows) {
  bars = bars_from_json(rec["bars"]);
  for(const J &x : rec["rows"]) rows.push_back(row_from_json(x));
}
static PlanRow row_from_json(const J &x) {
  {
    PlanRow p;
    p.time = x["time"].get<Ts>();
    p.symbol = x["ticker"].get<std::string>();
    if(x.value("side", "") == "short") p.side = Dir::Short;
    p.buy = x["buy"].get<Px>();
    p.add = x["add"].get<Px>();
    p.stop = x["stop"].get<Px>();
    p.t1 = x["t1"].get<Px>();
    p.t2 = x["t2"].get<Px>();
    p.reward_risk = x["rr"].is_number() ? x["rr"].get<double>() : NAN;
    p.score = x["score"].is_number() ? x["score"].get<double>() : NAN;
    p.direction = x.value("direction", "");
    p.entry_style = x.value("entry_style", "");
    p.entry_state = x.value("entry_state", "");
    p.change = x.contains("change") && x["change"].is_number() ? x["change"].get<double>() : NAN;
    p.rvol = x.contains("rvol") && x["rvol"].is_number() ? x["rvol"].get<double>() : NAN;
    p.catalyst = x.contains("catalyst") && x["catalyst"].is_number() ? x["catalyst"].get<double>() : NAN;
    // A185 (a record written before A185 has none of them: not known, as then)
    auto num = [&](const char *k) { return x.contains(k) && x[k].is_number() ? x[k].get<double>() : NAN; };
    p.reference_price = num("reference_price");
    p.atr_pct = num("atr_pct");
    p.atr14 = num("atr14");
    p.resistance = num("resistance");
    p.session_high = num("session_high");
    p.toxicity = num("toxicity");
    p.toxicity_why = x.value("toxicity_why", "");
    p.fund = x.value("fund", false);
    p.session_day = x.value("session_day", "");
    p.exit_plan = x.value("exit_plan", "");
    p.news_rating = x.value("news_rating", "");
    p.news_time = x.value("news_time", "");
    return p;
  }
}

// An AI model whose replies are kept in inputs.jsonl: a restart replays them instead of asking the model again
class RecordingModel : public AiModel {
public:
  // `clock`: the manager's cycle time. A minute already `stale_sec` old when it is first traded (the manager started
  // late in the day) is not asked about: an answer about a past minute is no trade plan (and costs money)
  RecordingModel(std::unique_ptr<AiModel> live, std::string inputs, std::map<Ts, ModelReply> recorded, const Ts *clock,
                 Ts stale_sec)
      : live_(std::move(live)), inputs_(std::move(inputs)), rec_(std::move(recorded)), clock_(clock), stale_(stale_sec) {}
  // A165: the asynchronous call. inputs.jsonl records {"type": "ai_start", "t"} at the minute a call starts and the
  // reply {"type": "ai", "t"} at the minute it is applied, so a restart replays both at the same minutes without
  // asking the model again. A call that was running when the manager stopped has no reply: once the replay reaches
  // live minutes it is reported lost (the model is not asked about the past again).
  bool can_start() const override { return live_->can_start(); }
  bool start(const std::string &prompt, const J &context, const std::string &folder, Ts now, ModelReply &r) override {
    auto it = rec_.find(now);
    if(it != rec_.end()) {   // a reply recorded at this minute (a call that ended at once, or the old blocking form)
      r = it->second;
      return false;
    }
    if(starts_.count(now)) {   // replay: this minute started a call; its reply is recorded at a later minute
      replaying_ = true;
      return true;
    }
    if(clock_ && *clock_ - now > stale_) {
      r = ModelReply();
      r.error = "not asked: the minute was past when the manager reached it";
      record(now, r);
      return false;
    }
    if(!live_->start(prompt, context, folder, now, r)) {
      record(now, r);
      return false;
    }
    append_jsonl(inputs_, J{{"type", "ai_start"}, {"t", now}});
    replaying_ = false;
    return true;
  }
  bool poll(Ts now, ModelReply &r) override {
    auto it = rec_.find(now);
    if(it != rec_.end()) {
      r = it->second;
      replaying_ = false;
      return true;
    }
    if(replaying_) {
      if(clock_ && *clock_ - now > stale_) return false;   // still replaying the past: the reply is later
      replaying_ = false;
      r = ModelReply();
      r.error = "the model call was lost when the manager restarted";
      record(now, r);
      return true;
    }
    if(!live_->poll(now, r)) return false;
    record(now, r);
    return true;
  }
  void abandon() override {
    replaying_ = false;
    live_->abandon();
  }
  void set_starts(std::set<Ts> s) { starts_ = std::move(s); }
  ModelReply decide(const std::string &prompt, const J &context, const std::string &folder, Ts now) override {
    auto it = rec_.find(now);
    if(it != rec_.end()) return it->second;
    ModelReply r;
    if(clock_ && *clock_ - now > stale_) r.error = "not asked: the minute was past when the manager reached it";
    else r = live_->decide(prompt, context, folder, now);
    record(now, r);
    return r;
  }
  // the daily memory review is not recorded here: the memory's review log keeps it (a rebuilt day does not rerun it)
  ModelReply review(const std::string &prompt, const J &context, const std::string &staging, Ts now) override {
    return live_->review(prompt, context, staging, now);
  }
  bool start_review(const std::string &prompt, const J &context, const std::string &staging, Ts now, ModelReply &r) override {
    return live_->start_review(prompt, context, staging, now, r);   // A181
  }
  bool poll_review(Ts now, ModelReply &r) override { return live_->poll_review(now, r); }
  bool can_review() const override { return live_->can_review(); }
  void set_read_paths(std::vector<std::string> paths) override { live_->set_read_paths(std::move(paths)); }

private:
  void record(Ts now, const ModelReply &r) {
    append_jsonl(inputs_, J{{"type", "ai"}, {"t", now}, {"ok", r.ok}, {"fresh", r.fresh}, {"decision", r.decision},
                            {"cost_usd", r.cost_usd}, {"error", r.error}});
  }
  std::unique_ptr<AiModel> live_;
  std::string inputs_;
  std::map<Ts, ModelReply> rec_;
  std::set<Ts> starts_;
  bool replaying_ = false;
  const Ts *clock_;
  Ts stale_;
};

// The core's strategy for its day (the model and plan side in cfg); also used for a model change in the day
std::unique_ptr<Strategy> SipManager::build_strategy(const std::string &core, CoreDay &d, const CoreConfig &cfg, const Regime &rg,
                                                     const std::string &fixture, std::vector<std::string> &notes) {
  const cal::Date &day = d.day;
  std::error_code ec;
  std::string inputs = d.folder + "/inputs.jsonl";
  std::vector<J> recs = read_jsonl(inputs);
  std::unique_ptr<Strategy> out;
  if(cfg.model == ModelType::SipRules && cfg.trade.plan_side == "short") {
    // trade_memory in shadow (short_rules.h): the store only when the core's memory block is on
    if(o_.memory && cfg.memory.enabled && !memory_) memory_ = open_trade_memory(o_.prod_data, true, &notes);
    out = std::make_unique<ShortRulesStrategy>(o_.memory && cfg.memory.enabled ? memory_.get() : nullptr);
  } else if(cfg.model == ModelType::SimpleRules && cfg.trade.plan_side == "short") {
    std::map<std::string, DailyStats> daily;
    if(cfg.simple.short_levels == "own") {
      J dj;
      if(!o_.recorded.empty()) {
        if(read_json(fixture + "/daily.json", dj)) daily = daily_stats_from_json(dj);
      } else {
        daily = daily_stats(o_.osa_data, o_.prod_data, day);
      }
      notes.push_back(core + ": own short levels, daily stats for " + std::to_string(daily.size()) + " symbols");
    }
    out = std::make_unique<SimpleShortStrategy>(rg, &tickers_, std::move(daily));
  } else if(is_sip_rules_model(cfg.model)) {
    if(o_.memory && !memory_) memory_ = open_trade_memory(o_.prod_data, true, &notes);   // store.json: jsonl (default) or oodb
    if(cfg.model == ModelType::SimpleRules) {
      out = std::make_unique<SimpleRulesStrategy>(rg, o_.memory ? memory_.get() : nullptr, &tickers_);
    } else {
      // the daily levels before the day (the previous close for big_day_gain_pct, CHANGELOG A55), read for every
      // sip_rules core so the setting can be turned on in the day; a recorded day reads its fixture's daily.json.
      // None: the gate has no previous close and does not apply (fail-safe)
      std::map<std::string, DailyStats> daily;
      J dj;
      if(!o_.recorded.empty()) {
        if(read_json(fixture + "/daily.json", dj)) daily = daily_stats_from_json(dj);
      } else {
        daily = daily_stats(o_.osa_data, o_.prod_data, day);
      }
      if(cfg.trade.big_day_gain_pct > 0)
        notes.push_back(core + ": big_day_gain_pct, daily stats for " + std::to_string(daily.size()) + " symbols");
      out = std::make_unique<SipRulesStrategy>(o_.memory ? memory_.get() : nullptr, std::move(daily));
    }
  } else if(cfg.model == ModelType::EdgeRules) {
    // its own files (cores/edge_rules.h): $OSA_PROD_DATA/var/edge/<core>; a recorded day reads its fixture's
    std::string dir = o_.recorded.empty() ? (fs::path(o_.prod_data) / "var/edge" / core).string() : fixture;
    EdgeInput in;
    if(o_.recorded.empty()) {
      fs::create_directories(dir, ec);
      // what the day used of its file, once, at its first use: a restart or a later replay answers from the record
      for(const J &r : recs)
        if(json_text(r, "type") == "edge_input" && json_text(r, "setup") == cfg.edge_setup) {
          in.have = true;
          in.content = r.value("content", J());
          in.why = json_text(r, "why");
          break;
        }
      in.keep = [inputs, setup = cfg.edge_setup](const J &content, const std::string &why) {
        append_jsonl(inputs, J{{"type", "edge_input"}, {"setup", setup}, {"content", content}, {"why", why}});
      };
    }
    out = make_edge_strategy(cfg.edge_setup, dir, cal::iso(day), std::move(in));
  } else {
    std::map<Ts, ModelReply> rec;
    std::set<Ts> starts;
    for(const J &r : recs)
      if(r.value("type", "") == "ai_start" && r.contains("t") && r["t"].is_number_integer()) starts.insert(r["t"].get<Ts>());
    for(const J &r : recs)
      if(r.value("type", "") == "ai") {
        ModelReply m;
        m.ok = r.value("ok", false);
        m.fresh = r.value("fresh", false);
        m.decision = r.value("decision", J());
        m.cost_usd = r.value("cost_usd", 0.0);
        m.error = r.value("error", "");
        rec[r["t"].get<Ts>()] = m;
      }
    std::string prompt;
    read_text((fs::path(o_.repo) / "osa_prod/cpp/prompts" / cfg.ai.prompt_file).string(), prompt);
    if(!prompt.empty() && !cfg.ai.prompt_note.empty()) prompt += "\n" + cfg.ai.prompt_note + "\n";   // the operators' note
    std::string ai = d.folder + "/ai";
    fs::create_directories(ai, ec);
    // the api backend (api_model.h): its transport and key, made only for a core on that backend and used only
    // past its gates. The kill switch (HALT, docs/live_path.md) stops every AI backend's calls, not only the entries
    // (the CLI model too: owner 12/15, A87)
    ApiDeps api_deps;
    std::function<std::string()> gate = ai_halt_gate(o_.prod_data);
    if(o_.no_ai_calls) gate = [] { return std::string("osa replay day: no AI calls (A499)"); };
    if(cfg.ai.backend == AiBackend::Api && o_.recorded.empty() && !o_.no_ai_calls) api_deps = live_api_deps(o_.prod_data, o_.repo);
    api_deps.blocked = gate;
    auto recm = std::make_unique<RecordingModel>(o_.recorded.empty() ? make_model(cfg, {}, cfg.ai.backend == AiBackend::Api ? &api_deps : nullptr, gate)
                                                                      : std::make_unique<RecordedModel>(FixtureSource(fixture).decisions(day)),
                                                  inputs, std::move(rec), &clock_, o_.lag_sec + 600);
    recm->set_starts(std::move(starts));
    auto ait = std::make_unique<AiTraderStrategy>(std::move(recm), prompt, ai);
    // the core's own memory (docs/ai_cores.md "Memory"); the shared list is read at the day's start
    if(cfg.ai.memory) {
      std::string review;
      read_text((fs::path(o_.repo) / "osa_prod/cpp/prompts" / cfg.ai.review_prompt_file).string(), review);
      if(!review.empty() && !cfg.ai.prompt_note.empty()) review += "\n" + cfg.ai.prompt_note + "\n";
      std::vector<std::unique_ptr<AiMemory>> shared;
      for(const std::string &other : cfg.ai.memory_share_from)
        if(other != core) shared.push_back(open_ai_memory(o_.prod_data, other, memory_caps(cfg.ai), true));
      ait->set_memory(open_ai_memory(o_.prod_data, core, memory_caps(cfg.ai), false, &notes), std::move(shared), review);
      notes.push_back(core + ": AI memory " + ai_memory_folder(o_.prod_data, core) + " (version " +
                      (ait->memory()->current_version().empty() ? std::string("none yet") : ait->memory()->current_version()) + ")");
    }
    if(o_.recorded.empty() && !o_.prod_data.empty()) {   // A476: the whole market, and its own list of stocks
      AiMarket am;
      am.folder = market_table_dir(o_.prod_data);
      am.table = [this] {
        std::string why;
        if(!refresh_market_table(o_.osa_data, o_.prod_data, clock_, &why)) return J{{"missing", why}};
        return J{{"folder", market_table_dir(o_.prod_data)}, {"files", {"by_change.csv", "by_dollar_volume.csv", "by_gap.csv", "all.csv"}},
                 {"time", cal::et_iso(market_table_time())}, {"age_sec", clock_ - market_table_time()}};
      };
      am.screen = [this, core](Ts t, const J &picks, const std::string &why) {
        J last;   // a day built again after a restart keeps each list once
        if(read_json(o_.prod_data + "/screeners/" + core + "/screen.json", last) && json_text(last, "time") >= cal::et_iso(t)) return true;
        return write_screen(o_.prod_data, core, t, market_table_time(), clean_screen_picks(picks), why);
      };
      am.learning_folder = learning_tables_dir(o_.prod_data);
      am.learning = [this] { return learning_context(o_.prod_data); };
      am.suggest = [this, core](Ts t, const J &list) { return write_suggestions(o_.prod_data, core, t, list); };
      ait->set_market(std::move(am));
    }
    out = std::move(ait);
  }
  if(auto *sip = dynamic_cast<SipRulesStrategy *>(out.get())) {   // A493: read once, when a core with a theme limit asks
    auto themes = std::make_shared<std::map<std::string, std::string>>();
    auto read = std::make_shared<bool>(false);
    sip->set_themes([this, themes, read](const std::string &symbol) {
      if(!*read) *themes = universe_themes(o_.osa_data, clock_), *read = true;
      auto it = themes->find(symbol);
      return it == themes->end() ? std::string() : it->second;
    });
  }
  if(out) out->set_day_regime(regime_name(rg.label));   // the trade records carry the day's regime
  return out;
}

// The newest day folder (YYYY-MM-DD) of a core before `day` ("" = none)
static std::string previous_day_folder(const std::string &core_dir, const cal::Date &day) {
  std::string want = cal::iso(day), best;
  std::error_code ec;
  for(const auto &e : fs::directory_iterator(core_dir, ec)) {
    std::string n = e.path().filename().string();
    if(!e.is_directory() || n.size() != 10 || n[4] != '-' || n[7] != '-' || n >= want) continue;
    if(n > best) best = n;
  }
  return best.empty() ? "" : (fs::path(core_dir) / best).string();
}

CoreDay *SipManager::ensure_day(const std::string &core, const CoreConfig &cfg_now, const cal::Date &day,
                                std::vector<std::string> &notes, bool closing) {
  auto &slot = days_[core];
  if(slot && slot->day == day) return slot.get();
  auto d = std::make_unique<CoreDay>();
  d->core = core;
  d->day = day;
  d->folder = (fs::path(o_.prod_data) / "cores" / core / cal::iso(day)).string();
  std::error_code ec;
  fs::create_directories(d->folder, ec);
  // the config the day started with: a restart starts from it and replays the day's config changes at their
  // minutes (inputs.jsonl "config_start" / "config"), so the replay trades on the same settings as the first run
  CoreConfig cfg = cfg_now;
  {
    bool have_start = false;
    for(const J &r : read_jsonl(d->folder + "/inputs.jsonl"))
      if(r.value("type", "") == "config_start") {
        CoreConfig c0;
        std::vector<std::string> errs;
        if(load_core_config(r.value("core", J()), c0, errs)) cfg = c0;
        have_start = true;
        break;
      }
    const CoreState *hs = host_.core(core);
    if(!have_start && hs && o_.recorded.empty())
      append_jsonl(d->folder + "/inputs.jsonl", J{{"type", "config_start"}, {"core", hs->json}});
  }
  // the deposits record (cores/<core>/etc/cash_flows.json): the reports take the account from it; the core trades
  // with core.json's virtual_cash. A record that is bad, or that disagrees with virtual_cash today, is alerted once
  // a day (nothing is held: a warning)
  if(o_.recorded.empty()) {
    CashFlows cf;
    std::string cwhy, dayiso = cal::iso(day);
    if(!read_cash_flows(o_.prod_data, core, cf, &cwhy) && !cwhy.empty())
      raise_once(alerts_, "cash_flows:" + core + ":" + dayiso, "warn", core + ": the deposits record is not used: " + cwhy, clock_);
    else if(cf.present && std::fabs(starting_cash_on(cf, dayiso, 0) - cfg.trade.virtual_cash) >= 0.01) {
      char text[320];
      std::snprintf(text, sizeof text,
                    "%s: core.json virtual_cash %.2f differs from the deposits record (%.2f on %s): the reports use the record",
                    core.c_str(), cfg.trade.virtual_cash, starting_cash_on(cf, dayiso, 0), dayiso.c_str());
      raise_once(alerts_, "cash_flows:" + core + ":" + dayiso, "warn", text, clock_);
    }
  }
  std::string csv = cfg.osa_core.empty()
                        ? (fs::path(o_.osa_data) / "screeners/sip/reports/sip_daytrade_top10.csv").string()
                        : (fs::path(o_.osa_data) / "cores" / cfg.osa_core / "screeners/sip/reports/sip_daytrade_top10.csv").string();
  std::string fixture = (fs::path(o_.recorded) / (core + "_" + cal::iso(day))).string();
  if(!o_.recorded.empty()) {
    if(!fs::exists(fixture + "/plan.jsonl")) {
      notes.push_back(core + ": no recorded day " + fixture);
      return nullptr;
    }
    d->src = LiveSource::recorded(fixture, day);
  } else {
    d->src = std::make_unique<LiveSource>(o_.osa_data, csv);
    std::string root = cfg.osa_core.empty() ? o_.osa_data : (fs::path(o_.osa_data) / "cores" / cfg.osa_core).string();
    if(cfg.model == ModelType::EdgeRules) d->src->no_list();   // it trades no SIP list
    else if(cfg.trade.plan_side == "short") d->src->short_list(root);
    else {
      d->src->long_sessions(root, cfg.trade.extended_hours);   // A258: the session's own list (the old OSA plan_path)
      d->src->carry_pre_list(cfg.trade.pre_list_carry_until);   // A480
    }
  }
  std::string inputs = d->folder + "/inputs.jsonl";
  std::vector<J> recs = read_jsonl(inputs);
  // the strategy
  // the day's regime: simple_rules filters on it, and every core's entry guard (the PROD regime guard) checks it
  Regime rg;
  {
    J rj;
    if(!o_.recorded.empty()) {
      if(read_json(fixture + "/regime.json", rj)) rg = Regime::from_json(rj);
    } else {
      rg = market_regime(o_.osa_data, o_.prod_data, day);
    }
    notes.push_back(core + ": regime " + regime_name(rg.label) + " (" + rg.why + ")");
  }
  d->strategy = build_strategy(core, *d, cfg, rg, fixture, notes);
  // A186: a restart keeps the journal it replaces (restarts/journal_<time>.jsonl) to check the replay against it
  std::string prev_journal;
  {
    bool any_minute = false;
    for(const J &r : recs)
      if(r.value("type", "") == "minute") {
        any_minute = true;
        break;
      }
    std::string jp = d->folder + "/journal.jsonl";
    if(any_minute && fs::exists(jp) && fs::file_size(jp, ec) > 0) {
      std::string stamp = std::to_string(clock_ ? clock_ : static_cast<Ts>(::time(nullptr)));
      fs::create_directories(d->folder + "/restarts", ec);
      prev_journal = d->folder + "/restarts/journal_" + stamp + ".jsonl";
      fs::rename(jp, prev_journal, ec);
      if(ec) prev_journal.clear();
      std::error_code ec2;
      fs::rename(d->folder + "/decisions.jsonl", d->folder + "/restarts/decisions_" + stamp + ".jsonl", ec2);
    }
  }
  d->runner = std::make_unique<DayRunner>(cfg, day, d->folder, d->strategy.get(), &d->feed, true);
  if(!o_.recorded.empty()) d->runner->session().set_origin("replay");   // a recorded day: never published
  // a model / plan_side change in the day (docs/core_settings.md "What happens each cycle"): a new strategy on the
  // next cycle once the core is flat; the old one is kept alive for the day
  {
    CoreDay *dp = d.get();
    d->runner->on_model_change([this, dp, rg, fixture, core](const CoreConfig &next) -> Strategy * {
      std::vector<std::string> n;
      if(dp->src && o_.recorded.empty()) dp->src->no_list(next.model == ModelType::EdgeRules);
      if(next.trade.plan_side == "short" && dp->src && o_.recorded.empty())
        dp->src->short_list(next.osa_core.empty() ? o_.osa_data : (fs::path(o_.osa_data) / "cores" / next.osa_core).string());
      std::unique_ptr<Strategy> ns = build_strategy(core, *dp, next, rg, fixture, n);
      if(!ns) return nullptr;
      for(const auto &kv : dp->daily_added) ns->add_daily(kv.first, kv.second);   // A277
      for(const auto &kv : dp->tech_added) ns->add_tech(kv.first, kv.second);
      for(const auto &kv : dp->adv20_added) ns->add_adv20(kv.first, kv.second);
      dp->old_strategies.push_back(std::move(dp->strategy));
      dp->strategy = std::move(ns);
      return dp->strategy.get();
    });
  }
  // the day's major macro events (macro_calendar.h; the pause applies to a core with pause_on_major_event, read
  // every cycle): kept in the day's inputs at the start, so a restart pauses at the same minutes. A refused or
  // missing calendar pauses nothing and is reported once a day
  {
    std::vector<MacroEvent> major;
    bool have = false;
    for(const J &r : recs)
      if(r.value("type", "") == "macro") {
        major = macro_events_from_json(r.value("events", J::array()));
        have = true;
        break;
      }
    if(!have && !o_.recorded.empty()) {
      J mj;
      if(read_json(fixture + "/macro.json", mj)) major = major_events_on(macro_events_from_json(mj), day);
    } else if(!have) {
      std::vector<MacroEvent> all;
      std::vector<std::string> errs;
      std::string path = macro_calendar_path(o_.prod_data, o_.repo);
      if(load_macro_calendar_file(path, all, errs)) {
        major = major_events_on(all, day);
      } else {
        std::string why = errs.empty() ? std::string("cannot read") : errs.front();
        notes.push_back(core + ": macro calendar refused: " + why);
        raise_once(alerts_, "macro_calendar:" + cal::iso(day), "warn", "macro calendar refused (no macro pause today): " + why, clock_);
      }
      append_jsonl(inputs, J{{"type", "macro"}, {"events", macro_events_json(major)}});
    }
    d->runner->session().set_macro_events(major);
    if(!major.empty()) {
      std::string list;
      for(const MacroEvent &e : major) list += (list.empty() ? "" : ", ") + e.name + " " + e.time;
      notes.push_back(core + ": major macro events today: " + list);
    }
  }
  // the broker's borrow facts (session.h BorrowFacts; settings.shortable_check_since): cores that may sell short. The
  // day's readings of the asset list are kept in the day's inputs ("borrow", each with the first order time it applies
  // to); a restart and a replay take them from there. A live run reads the list again each cycle until that day's list
  // is seen (poll_borrow, trade_minutes). A recorded run with no record: no check (the days before it replay as they ran)
  {
    const std::string &borrow_from = d->runner->session().config().trade.shortable_check_since;
    if(d->runner->session().config().trade.allow_short && !borrow_from.empty() && et_stamp(borrow_from) > 0 &&
       cal::from_et(day, 1439) >= et_stamp(borrow_from)) {
      auto bf = std::make_shared<BorrowFacts>();
      for(const J &r : recs)
        if(r.value("type", "") == "borrow") {
          BorrowList bl;
          bl.at = r.value("at", Ts(0));
          bl.known = r.value("known", false);
          bl.asof = r.value("asof", std::string());
          if(r.contains("not_shortable") && r["not_shortable"].is_array())
            for(const J &s : r["not_shortable"])
              if(s.is_string()) bl.not_shortable.insert(s.get<std::string>());
          bf->lists.push_back(std::move(bl));
        }
      if(o_.recorded.empty() || !bf->lists.empty()) {
        d->borrow = bf;
        d->runner->session().set_borrow(bf);
      }
    }
  }
  // the options lean (options_lean.h): OOA's shared files, read only; every read kept in inputs.jsonl (a restart
  // answers from there). Recorded days and a manager without OOA's folder: every lean is absent
  if(o_.recorded.empty() && !o_.ooa_data.empty()) {
    d->lean = std::make_unique<FileOptionsLeanSource>((fs::path(o_.ooa_data) / "feed/options").string(),
                                                      (fs::path(o_.osa_data) / "market/inputs/inputs.json").string(), inputs);
    d->runner->session().set_options_lean(d->lean.get());
  }
  // the per-ticker cap across cores (ticker_cap.h): every answer kept in inputs.jsonl (a restart answers from there);
  // this core's own exposure counts for the others' checks
  d->cap = std::make_unique<BookTickerCap>(&exposure_, &cap_, core, inputs);
  d->runner->session().set_ticker_cap(d->cap.get());
  // A214: the liquidity floor from the core's bar cache (answers kept in inputs.jsonl, a restart answers from there)
  d->liq = std::make_unique<CacheLiquidity>(d->src.get(), inputs);
  d->runner->session().set_liquidity(d->liq.get());
  // Level 2 (docs/level2.md): the depth job's reads of the day (live only; a recorded day has no book)
  if(o_.recorded.empty()) {
    d->level2 = std::make_unique<FileLevel2Source>(o_.prod_data, day, inputs);
    d->runner->session().set_level2(d->level2.get());
  }
  {   // A435: the virtual fill rules, before any minute is traded or replayed
    std::vector<FillRules> fills;
    std::string why;
    if(!load_fill_rules(fill_rules_path(o_.prod_data, o_.repo), fills, why)) notes.push_back(core + ": virtual_fills.json refused, simple fills: " + why);
    d->runner->session().set_fill_rules(std::move(fills));
  }
  // H18: the news veto (live only; a recorded day sets none: its entries go by as recorded)
  if(o_.recorded.empty()) {
    d->news_veto = std::make_unique<StoreNewsVeto>(o_.prod_data, inputs);
    d->runner->session().set_news_veto(d->news_veto.get());
    d->halts = std::make_unique<FileHaltSource>(o_.prod_data, day, inputs);   // A493
    d->runner->session().set_halts(d->halts.get());
  }
  {
    const Session *sp = &d->runner->session();
    exposure_.set(core, [sp](const std::string &sym) { return sp->exposure(sym); });
    exposure_.set_ai(core, is_ai_model(cfg.model));   // A192
  }
  // the entry guards before any minute is traded (a restart's replay sees them too)
  d->regime = rg;
  d->has_gate = read_gate(o_.prod_data, core, d->gate);
  update_guards(*d, cfg, host_.production() == core, clock_, notes);
  // PROD: the broker account behind the PROD gate (virtual cores: nothing changes). The day's minutes are replayed
  // below, so the venue adopts the orders already sent instead of sending them again.
  {
    std::string why = attach_venue(*d, cfg, o_, !recs.empty(), alerts_, clock_);
    if(!why.empty()) notes.push_back(core + ": " + why);
    CoreDay *dp = d.get();
    d->runner->on_broker_change([this, dp](const CoreConfig &next) {   // applied only while the core is flat
      std::string w = attach_venue(*dp, next, o_, false, alerts_, clock_);
      if(!w.empty()) alerts_.raise("live:" + dp->core + ":broker_change", "warn", dp->core + ": " + w, clock_);
    });
  }
  // D47: the positions an AI core in virtual held overnight, from its last session's journal. Recorded in
  // inputs.jsonl first (once a day), so a restart carries in the same positions before it replays the minutes.
  {
    std::vector<Carry> carry;
    bool have = false;
    for(const J &r : recs)
      if(r.value("type", "") == "carry_in") {
        have = true;
        for(const J &c : r.value("positions", J::array())) {
          Carry x;
          if(Carry::from_json(c, x)) carry.push_back(x);
        }
        break;
      }
    if(!have && o_.recorded.empty()) {
      std::string prev = previous_day_folder((fs::path(o_.prod_data) / "cores" / core).string(), day);
      if(!prev.empty()) carry = carried_out(prev);
      if(!carry.empty() && cfg.run_mode != RunMode::Virtual) {
        notes.push_back(core + ": " + std::to_string(carry.size()) + " virtual position(s) held overnight are not carried into " +
                        run_mode_name(cfg.run_mode));
        carry.clear();
      }
      J pos = J::array();
      for(const Carry &c : carry) pos.push_back(c.to_json());
      append_jsonl(inputs, J{{"type", "carry_in"}, {"from", prev.empty() ? "" : fs::path(prev).filename().string()}, {"positions", pos}});
    }
    if(!carry.empty()) {
      std::optional<audit::Quiet> carry_quiet;   // a restart: the re-armed orders were audited when first placed
      if(have) carry_quiet.emplace();
      d->runner->carry_in(carry);
      notes.push_back(core + ": carried in " + std::to_string(carry.size()) + " position(s) held overnight (D47)");
      for(const Carry &c : carry) {   // A262: a carried AI trade record that cannot be read is alerted, not dropped quietly
        if(!c.plan.is_object() || !c.plan.contains("memory") || !c.plan["memory"].is_object()) continue;
        TradeRecord rec;
        std::string why;
        if(carried_record(c.plan["memory"].value("record", J()), c.from_day, rec, &why)) continue;
        notes.push_back(core + ": " + c.symbol + ": " + why);
        raise_once(alerts_, "carry_record:" + core + ":" + c.symbol + ":" + cal::iso(d->day), "warn",
                   core + " carried " + c.symbol + " but " + why + "; its trade memory will read unknown", clock_);
      }
    }
  }
  // a restart: the minutes already traded are replayed from inputs.jsonl (fresh journal, the same answer)
  audit::Quiet replay_quiet;   // their audit events were emitted when they were first traded (docs/audit.md)
  // 12/23: the replay's closed trades are held in memory (lookups see them) and written to the trade stores only if
  // the replay stands; a pinned journal's trades were stored when they were traded (trade_memory.h)
  hold_replay_records(core);
  struct HoldEnd {   // a setup that ends early (a throw): what was held is written, as a replay that stands
    std::string core;
    ~HoldEnd() { if(replay_records_held(core)) commit_replay_records(core); }
  } hold_end{core};
  bool replay_kept = true;
  int replayed = 0;
  std::vector<PlanRow> seen_rows;   // A198: every plan row the replayed minutes traded
  std::vector<PlanRow> read_rows;   // A198: every plan row read before the stop (rows_seen records)
  std::set<std::string> given;      // A282: the symbols the replayed minutes had bars of (their history was handed)
  // A268: the entries held / tried again, each before the minute it names (a failure's record follows that minute's
  // record in the file: the minute that threw is replayed with the entries held)
  std::vector<std::tuple<int, bool, std::string>> held_at;
  for(const J &r : recs)
    if(r.value("type", "") == "entries_held" && r.contains("m") && r["m"].is_number_integer())
      held_at.emplace_back(r["m"].get<int>(), r.value("held", false), r.value("why", std::string()));
  size_t held_next = 0;
  auto apply_held = [&](int upto) {
    for(; held_next < held_at.size() && std::get<0>(held_at[held_next]) <= upto; held_next++)
      d->runner->hold_entries(std::get<1>(held_at[held_next]), std::get<0>(held_at[held_next]), std::get<2>(held_at[held_next]));
  };
  for(const J &r : recs) {
    if(r.value("type", "") == "rows_seen") {   // plan rows read before the stop, held for their minute
      for(const J &x : r.value("rows", J::array())) read_rows.push_back(row_from_json(x));
      continue;
    }
    if(r.value("type", "") == "manual") {   // a manual order, applied again at the same minute
      d->runner->manual(r["m"].get<int>(), r.value("request", J()));
      continue;
    }
    if(r.value("type", "") == "config") {   // a config change in the day, at the minute it was first applied
      CoreConfig c;
      std::vector<std::string> errs;
      if(load_core_config(r.value("core", J()), c, errs)) d->feed.push(c, r.value("changes", J::array()));
      continue;
    }
    if(r.value("type", "") != "minute") continue;
    if(r.contains("m") && r["m"].is_number_integer()) apply_held(r["m"].get<int>());   // A268
    std::vector<std::pair<std::string, Bar>> bars;
    std::vector<PlanRow> rows;
    from_record(r, bars, rows);
    for(const PlanRow &p : rows) d->symbols.insert(p.symbol);
    seen_rows.insert(seen_rows.end(), rows.begin(), rows.end());
    int m = r["m"].get<int>();
    if(r.contains("wake") && r["wake"].is_object()) {   // A250b: the news wake given at this minute
      d->wake_given = std::max(d->wake_given, r["wake"].value("t", Ts(0)));
      d->runner->news_wake(m, r["wake"].value("detail", std::string()));
    }
    if(r.contains("daily"))   // A277: the levels learnt at this minute
      for(const auto &kv : daily_stats_from_json(J{{"symbols", r["daily"]}})) {
        d->daily_added[kv.first] = kv.second;
        if(d->strategy) d->strategy->add_daily(kv.first, kv.second);
      }
    if(r.contains("adv20") && r["adv20"].is_object())   // the hourly store's adv20 given at this minute
      for(const auto &kv : r["adv20"].items())
        if(kv.value().is_number()) {
          d->adv20_added[kv.key()] = kv.value().get<double>();
          if(d->strategy) d->strategy->add_adv20(kv.key(), kv.value().get<double>());
        }
    if(r.contains("tech") && r["tech"].is_object())   // the technical checks' bars before the day, given at this minute
      for(const auto &kv : r["tech"].items()) {
        d->tech_added[kv.key()] = kv.value();
        if(d->strategy) d->strategy->add_tech(kv.key(), kv.value());
      }
    if(r.contains("history")) {   // A282
      std::vector<std::pair<std::string, Bar>> hist = bars_from_json(r["history"]);
      for(const auto &sb : hist) given.insert(sb.first);
      d->runner->history(hist);
    }
    for(const auto &sb : bars) given.insert(sb.first);
    if(r.contains("late")) {   // A199
      std::vector<std::pair<std::string, Bar>> late = bars_from_json(r["late"]);
      for(const auto &sb : late) given.insert(sb.first);
      d->late_bars += static_cast<int>(late.size());
      d->runner->late_bars(m, late);
    }
    if(r.contains("quotes")) {   // A214: the recorded quotes, never a fresh read
      std::vector<Quote> qs = quotes_from_json(r["quotes"]);
      for(const Quote &q : qs) d->quote_checks[q.symbol]++;
      d->quote_fills += d->runner->quote_exits(m, qs);
    }
    std::vector<PlanRow> list;   // A258: the list as it was handed to this minute (none: a day before A258)
    if(r.contains("list"))
      for(const J &x : r["list"]) list.push_back(row_from_json(x));
    d->runner->minute(m, bars, rows, r.contains("list") ? &list : nullptr);
    d->next_minute = m + 1;
    replayed++;
  }
  apply_held(1 << 20);   // A268: the held records past the last replayed minute
  // a change made while the manager was down: the file now differs from the last config the day traded on
  if(replayed && o_.recorded.empty() && !closing) {
    J last;
    for(const J &r : recs)
      if(r.value("type", "") == "config_start" || r.value("type", "") == "config") last = r.value("core", J());
    const CoreState *hs = host_.core(core);
    if(hs && !last.is_null() && last != hs->json) {
      J changes = config_diff(last, hs->json);
      append_jsonl(inputs, J{{"type", "config"}, {"m", d->next_minute}, {"core", hs->json}, {"changes", changes}});
      d->feed.push(hs->cfg, changes);
      notes.push_back(core + ": core.json changed while the manager was down: applied on the next cycle");
    }
  }
  // A186 / A187: the replay against the journal it replaced. The same fills: the previous copy is dropped. Other
  // fills (a code change, or inputs that did not keep everything the cores read, as before A185): alerted
  // (replay_diverged), and the previous journal stands (pinned, A187; OSA_PIN_REPLAY=0 keeps the replay)
  if(replayed && !prev_journal.empty()) {
    auto fills_of = [](const std::string &p) {
      std::vector<std::string> v;
      for(const J &r : read_jsonl(p))
        if(r.value("type", "") == "fill")
          v.push_back(json_text(r, "time") + " " + json_text(r, "side") + " " + json_text(r, "symbol") + " " +
                      std::to_string(r.value("qty", Qty(0))) + "@" + std::to_string(r.value("price", Px(0))));
      return v;
    };
    std::vector<std::string> was = fills_of(prev_journal), now_f = fills_of(d->folder + "/journal.jsonl");
    // A283: a restart never rewrites the journal's past rows. Before, the same fills dropped the previous journal even
    // when other rows differed (12/23: a new binary's entry rule replayed the day without its order/cancel cycles, 71
    // rows became 31); now only a byte-identical replay drops it, and any other difference pins the previous journal
    std::string was_text, now_text;
    bool same_rows = read_text(prev_journal, was_text) && read_text(d->folder + "/journal.jsonl", now_text) && was_text == now_text;
    if(same_rows) {
      fs::remove(prev_journal, ec);
    } else {
      bool fills_same = was == now_f;
      size_t i = 0;
      while(i < was.size() && i < now_f.size() && was[i] == now_f[i]) i++;
      std::string first;
      if(fills_same) {   // the first row that differs
        size_t a = 0, line = 1;
        while(a < was_text.size() && a < now_text.size() && was_text[a] == now_text[a]) {
          if(was_text[a] == '\n') line++;
          a++;
        }
        first = "the same fills; rows differ from line " + std::to_string(line);
      } else {
        first = "fill " + std::to_string(i + 1) + ": before " + (i < was.size() ? was[i] : std::string("none")) +
                ", replayed " + (i < now_f.size() ? now_f[i] : std::string("none"));
      }
      std::string replay_copy = d->folder + "/restarts/replay_" + fs::path(prev_journal).filename().string().substr(8);
      fs::copy_file(d->folder + "/journal.jsonl", replay_copy, fs::copy_options::overwrite_existing, ec);
      const char *pin_env = std::getenv("OSA_PIN_REPLAY");
      bool pin = !(pin_env && std::string(pin_env) == "0");
      // A268: the rebuild after the core's error: the journal it replaces may end in a half-applied minute; the
      // replay (with the entries held from that minute) stands
      bool after_fail = rebuild_after_fail_.count(core) > 0;
      std::string why, outcome;
      if(after_fail) {
        outcome = "the replay stands (the day rebuilt after the core's error, A268)";
      } else if(pin && d->runner->pin_to_journal(prev_journal, why)) {
        outcome = "the previous journal stands (pinned); the code trades on from here";
        replay_kept = false;
        // its decisions too: the replay's are kept beside it (restarts/replay_decisions_<time>.jsonl)
        std::string stamp = fs::path(prev_journal).filename().string().substr(8);   // "<time>.jsonl"
        std::string dp = d->folder + "/decisions.jsonl", prev_dec = d->folder + "/restarts/decisions_" + stamp;
        if(fs::exists(prev_dec)) {
          std::error_code ec2;
          fs::rename(dp, d->folder + "/restarts/replay_decisions_" + stamp, ec2);
          fs::copy_file(prev_dec, dp, fs::copy_options::overwrite_existing, ec2);
        }
      }
      else outcome = pin ? "the replay stands (not pinned: " + why + ")" : "the replay stands (OSA_PIN_REPLAY=0)";
      std::string text = core + ": the restart's replay of " + cal::iso(day) + " differs from the journal it replaced (" +
                         std::to_string(was.size()) + " fills before, " + std::to_string(now_f.size()) + " replayed; " + first +
                         "): " + outcome;
      notes.push_back(text);
      if(!after_fail)   // A268: the error was alerted already
        raise_once(alerts_, "replay_diverged:" + core + ":" + cal::iso(day) + ":" + fs::path(prev_journal).filename().string(),
                   fills_same ? "warn" : "error", text, clock_);
      d->runner->session().decision(J{{"type", "replay_diverged"}, {"before", fs::path(prev_journal).filename().string()},
                                      {"replay", fs::path(replay_copy).filename().string()}, {"fills_before", was.size()},
                                      {"fills_replayed", now_f.size()}, {"first", first}, {"outcome", outcome}},
                                    cal::from_et(day, d->next_minute));
    }
  }
  if(replay_kept) commit_replay_records(core);
  else {
    drop_replay_records(core);
    notes.push_back(core + ": the replay's trade records were dropped (the journal it replaced stands)");
  }
  // A198: the plan rows already traded do not count as new again; rows read before the stop but not traded yet wait
  // for their minute with their first stamp; a row of the file in neither (it came while the manager was down) is new
  // from the restart on. Before, every row of the file was marked seen, so such a row was never traded (ocacore_sim
  // finding 4, 12/21). A day written before A198 has no rows_seen records: every row it read is in a minute record.
  if(replayed || !read_rows.empty()) {
    d->src->mark_seen(seen_rows);
    d->src->restore_pending(read_rows);
    d->src->history_given(given);   // A282: not handed again after the restart
    notes.push_back(core + ": recovered " + std::to_string(replayed) + " minutes of " + cal::iso(day) + " from inputs.jsonl");
  } else {
    notes.push_back(core + ": day " + cal::iso(day) + " started");
  }
  rebuild_after_fail_.erase(core);   // A268
  slot = std::move(d);
  return slot.get();
}

std::string attach_venue(CoreDay &d, const CoreConfig &cfg, const ManagerOptions &o, bool replaying, AlertLog &alerts, Ts now,
                         BrokerMaker maker) {
  Session &s = d.runner->session();
  s.set_venue(nullptr);
  d.venue.reset();
  VenueChoice vc = make_order_venue(cfg, o.prod_data, d.folder, o.repo, std::move(maker));
  std::string why = vc.error;
  if(why.empty() && vc.venue) {
    why = vc.venue->start(s, replaying);
    if(why.empty()) {
      s.note(J{{"type", "venue"}, {"venue", vc.venue->describe()}, {"gate", vc.decision.reason}}, now);
      d.venue = std::move(vc.venue);
      s.set_venue(d.venue.get());
      return "";
    }
  }
  if(why.empty()) return "";   // virtual (or PROD not promoted / switched on): the virtual broker
  d.venue = std::make_unique<RefusedVenue>(why);
  s.set_venue(d.venue.get());
  s.note(J{{"type", "venue"}, {"venue", d.venue->describe()}}, now);
  alerts.raise("live:" + d.core + ":venue", "warn", d.core + ": PROD refused: " + why, now);
  return "PROD refused: " + why;
}

// The broker's asset list for the day's borrow facts (CoreDay::borrow): read when there is no reading yet or the last
// one was not from today, and kept in inputs.jsonl as a "borrow" record applying from `at` (the next minute's order
// time, so a restart and a replay apply it to the same minutes as this run). true when a record was written
static bool poll_borrow(CoreDay &d, const std::string &osa_data, Ts at) {
  BorrowFacts &bf = *d.borrow;
  if(bf.known()) return false;
  const std::string path = (fs::path(osa_data) / "var" / "osa_sip" / "cache" / "alpaca_assets.json").string();
  const long long ns = osa_data.empty() ? -1 : mtime_ns(path);
  const Ts mt = ns < 0 ? 0 : static_cast<Ts>(ns / 1000000000LL);
  const bool today = mt && cal::to_et(mt).date == d.day;
  if(!today && !bf.lists.empty()) return false;   // still unknown: already written so
  BorrowList bl;
  bl.at = at;
  bl.asof = mt ? cal::et_iso(mt) : "";
  // known: today's list was read and names at least one stock (a list where every stock is shortable is known, not
  // "unknown"; an empty or unreadable file is not a list)
  std::size_t listed = 0;
  if(today)
    for(const auto &kv : borrow_list(osa_data)) {
      listed++;
      if(kv.second == "no") bl.not_shortable.insert(kv.first);
    }
  bl.known = today && listed > 0;
  if(!bl.known) {
    if(!bf.lists.empty()) return false;
    bl.not_shortable.clear();
  }
  J names = J::array();
  for(const std::string &s : bl.not_shortable) names.push_back(s);
  append_jsonl(d.folder + "/inputs.jsonl", J{{"type", "borrow"}, {"at", bl.at}, {"known", bl.known}, {"asof", bl.asof}, {"not_shortable", names}});
  bf.lists.push_back(std::move(bl));
  return true;
}

void SipManager::trade_minutes(CoreDay &d, Ts now, std::vector<std::string> &notes) {
  std::string inputs = d.folder + "/inputs.jsonl";
  // A200: every cycle, the options activity files of the watched symbols are read when they change and kept with
  // their epoch; a minute traded later is answered from the newest reading at or before its end
  if(d.lean && !d.finished) d.lean->poll(d.symbols, now);
  // the borrow facts: the asset list read again until that day's list is seen; one warning a day when it is still
  // not there at settings.borrow_list_warn_after (until it is read, the status is "unknown" and shorts pass: rule 11)
  if(d.borrow && o_.recorded.empty() && !d.finished && !d.borrow->known()) {
    poll_borrow(d, o_.osa_data, cal::from_et(d.day, d.next_minute) + 60);
    const BorrowList *last = d.borrow->lists.empty() ? nullptr : &d.borrow->lists.back();
    if(!d.borrow->known() && now >= cal::from_et(d.day, d.runner->session().config().trade.borrow_list_warn_after))
      raise_once(alerts_, "borrow_list:" + cal::iso(d.day), "warn",
                 "borrow status unknown: the broker's asset list " +
                     (last && !last->asof.empty() ? "was last refreshed " + last->asof : std::string("is missing")) +
                     " (shorts are not checked against it until today's list is read)",
                 clock_);
  }
  while(!d.finished && d.next_minute < 1200) {
    int m = d.next_minute;
    Ts start = cal::from_et(d.day, m);
    if(start + 60 + o_.lag_sec > now) break;
    std::vector<PlanRow> rows = d.src->new_rows(start + 60, d.day, now);
    std::vector<PlanRow> seen = d.src->take_newly_seen();   // read this cycle: a restart holds them again (A198)
    if(!seen.empty()) append_jsonl(inputs, J{{"type", "rows_seen"}, {"t", now}, {"rows", rows_json(seen)}});
    for(const PlanRow &p : rows) d.symbols.insert(p.symbol);
    for(const std::string &s : d.strategy->watch()) d.symbols.insert(s);
    for(const auto &kv : d.runner->session().day_state().positions)
      if(kv.second.qty > 0) d.symbols.insert(kv.first);
    manual_orders(d, m, start);
    // a working order's symbol is watched too: a manual buy of a symbol off the list got no bar, so it never filled
    for(const Order *o : d.runner->session().open_orders()) d.symbols.insert(o->in.symbol);
    std::vector<std::pair<std::string, Bar>> bars = d.src->bars_at(d.day, start, d.symbols);
    std::vector<std::pair<std::string, Bar>> late = d.src->take_late();
    std::vector<std::pair<std::string, Bar>> history = d.src->take_history();   // A282
    std::vector<Quote> quotes = held_quotes(d, m, bars);   // A214
    std::vector<PlanRow> list;
    bool has_list = d.src->take_list(start + 60, list);   // A258
    // A277: a row's symbol the day's daily stats did not have (the morning feed file held about half the list): its
    // levels from the market feed's htf cache, looked for again every 10 minutes while not found
    std::map<std::string, DailyStats> daily;
    if(o_.recorded.empty() && d.strategy)
      for(const PlanRow &p : rows) {
        if(daily.count(p.symbol) || !d.strategy->wants_daily(p.symbol)) continue;
        auto tr = d.daily_tried.find(p.symbol);
        if(tr != d.daily_tried.end() && m - tr->second < 10) continue;
        d.daily_tried[p.symbol] = m;
        DailyStats st;
        if(daily_stats_htf(o_.osa_data, d.day, p.symbol, st)) daily[p.symbol] = st;
      }
    for(const auto &kv : daily) {
      d.daily_added[kv.first] = kv.second;
      d.strategy->add_daily(kv.first, kv.second);
    }
    // min_avg_dollar_volume_20d or max_order_pct_adv, adv20_source feed_then_store: a row's symbol the feed's daily
    // stats have no adv20 for takes the hourly bar store's (read once a day, no request); looked for once; kept in
    // inputs.jsonl "adv20". A core with both off reads nothing and records nothing (adv20_store_wanted)
    std::map<std::string, double> adv;
    {
      const TradeSettings &at = d.runner->session().config().trade;
      if(o_.recorded.empty() && d.strategy && adv20_store_wanted(at.min_avg_dollar_volume_20d, at.max_order_pct_adv, at.adv20_source))
        for(const PlanRow &p : rows) {
          if(p.side != Dir::Long || d.adv20_tried.count(p.symbol) || !d.strategy->wants_adv20(p.symbol)) continue;
          d.adv20_tried.insert(p.symbol);
          if(adv20_day_ != cal::iso(d.day)) {
            adv20_day_ = cal::iso(d.day);
            adv20_store_ = adv20_from_hourly_store(o_.prod_data + "/market/hourly/bars", d.day);
          }
          auto it = adv20_store_.find(p.symbol);
          if(it != adv20_store_.end() && it->second > 0) adv[p.symbol] = it->second;
        }
      for(const auto &kv : adv) {
        d.adv20_added[kv.first] = kv.second;
        d.strategy->add_adv20(kv.first, kv.second);
      }
    }
    // the technical entry checks (cores/tech_checks.h): a long row's bars before the day from the market tech-bars job's
    // file, given once, looked for again every 10 minutes while not there (kept in inputs.jsonl "tech": a replay and a
    // restart see the same bars). A core with the checks (and momentum_fade_block) off reads nothing and records nothing
    std::map<std::string, J> tech;
    const TradeSettings &ts = d.runner->session().config().trade;
    d.src->news_ratings(ts.tech_entry_news);
    if(o_.recorded.empty() && d.strategy && tech::tech_bars_wanted(ts))
      for(const std::string &sym : d.symbols) {   // the rows' symbols so far (and those held or working)
        if(d.tech_added.count(sym) || !d.strategy->wants_tech(sym)) continue;
        auto tr = d.tech_tried.find(sym);
        if(tr != d.tech_tried.end() && m - tr->second < 10) continue;
        d.tech_tried[sym] = m;
        J j;
        if(read_json(tech::tech_bars_path(o_.prod_data, cal::iso(d.day), sym), j) && j.is_object() && j.value("schema", "") == "tech_bars/1" &&
           j.contains("bars") && j["bars"].is_object())
          tech[sym] = j["bars"];
      }
    for(const auto &kv : tech) {
      d.tech_added[kv.first] = kv.second;
      d.strategy->add_tech(kv.first, kv.second);
    }
    // A250b: an AI core takes the newest strong news item due by this minute's end, once (at most 10 minutes old)
    J wake;
    if(o_.recorded.empty() && ai_wake_.time > d.wake_given && is_ai_model(d.runner->session().config().model)) {
      Ts due = std::max(ai_wake_.fresh, ai_wake_.time);
      if(due <= start + 60 && start + 60 - due <= 600) {
        wake = J{{"t", ai_wake_.time}, {"detail", ai_wake_.detail}};
        d.wake_given = ai_wake_.time;
      }
    }
    J rec = inputs_record(m, bars, rows, late, quotes, has_list ? &list : nullptr, history, daily);
    if(!tech.empty()) rec["tech"] = tech;
    if(!adv.empty()) rec["adv20"] = adv;
    if(!wake.is_null()) rec["wake"] = wake;
    append_jsonl(inputs, rec);   // first the inputs, then the trading (restart-safe)
    if(!wake.is_null()) d.runner->news_wake(m, wake.value("detail", std::string()));
    if(!history.empty()) d.runner->history(history);   // A282: the bars before the symbol's first minute, no trading
    if(!late.empty()) {   // A199: exits only, before this minute
      d.late_bars += static_cast<int>(late.size());
      int n = d.runner->late_bars(m, late);
      if(n) notes.push_back(d.core + ": " + std::to_string(n) + " exit fill(s) on bars that landed late");
      if(!d.late_alerted && d.late_bars >= hs_.late_bars_alert) {
        d.late_alerted = true;
        raise_once(alerts_, "late_bars:" + d.core + ":" + cal::iso(d.day), "warn",
                   d.core + ": " + std::to_string(d.late_bars) + " bars landed after their minute was traded today (first " +
                       late.front().first + " " + cal::hhmm(cal::to_et(late.front().second.t).minute) +
                       "); their exits were checked late, entries never", now);
      }
    }
    if(!quotes.empty()) {   // A214: exits only, before this minute's bars
      std::vector<Fill> would;
      for(const Quote &q : quotes) d.quote_checks[q.symbol]++;
      int n = d.runner->quote_exits(m, quotes, &would);
      d.quote_fills += n;
      if(n) notes.push_back(d.core + ": " + std::to_string(n) + " exit fill(s) on the quote of a held symbol with no bar (A214)");
      for(const Fill &f : would)   // PROD: the broker holds the exits; the owner is told the quote reached one
        raise_once(alerts_, "quote_exit:" + d.core + ":" + cal::iso(d.day) + ":" + f.symbol + ":" + std::to_string(f.order_id), "error",
                   d.core + ": " + f.symbol + " has no bar at " + cal::hhmm(m) + " and its quote reached the " +
                       (f.purpose == Purpose::Stop ? std::string("stop") : std::string("exit")) + " (order " + std::to_string(f.order_id) +
                       ", " + (f.side == Side::Sell ? "bid " : "ask ") + J(dollars(f.price)).dump() +
                       "): a PROD core's exits are its broker's, check the position (nothing was sent)",
                   now);
    }
    d.runner->minute(m, bars, rows, has_list ? &list : nullptr);
    held_bars_check(d, m, bars, now);
    d.next_minute = m + 1;
  }
  if(!d.finished && d.next_minute >= 1200) finish_day(d, notes);
}

// A199: a held symbol (shares or a short) with no bar for held_no_bar_min minutes of the regular session: its stop is
// not watched (ocacore_sim finding 6), alerted once a symbol and day (error)
void SipManager::held_bars_check(CoreDay &d, int m, const std::vector<std::pair<std::string, Bar>> &bars, Ts now) {
  for(const auto &sb : bars) d.last_bar_m[sb.first] = m;
  if(cal::session_at(cal::from_et(d.day, m)) != cal::Session::Regular) return;
  const DayState &st = d.runner->session().day_state();
  std::set<std::string> held;
  for(const auto &kv : st.positions)
    if(kv.second.qty > 0) held.insert(kv.first);
  for(const auto &kv : st.shorts)
    if(kv.second.qty > 0) held.insert(kv.first);
  for(const std::string &s : held) {
    auto it = d.last_bar_m.find(s);
    if(it == d.last_bar_m.end()) {
      d.last_bar_m[s] = m;   // held from now (no bar seen yet): counted from here
      continue;
    }
    int gap = m - it->second;
    if(gap >= hs_.held_no_bar_min)
      raise_once(alerts_, "held_no_bars:" + d.core + ":" + cal::iso(d.day) + ":" + s, "error",
                 d.core + ": " + s + " is held and has had no bar for " + std::to_string(gap) + " minutes (since " +
                     cal::hhmm(it->second) + "): its stop and target are not being checked" +
                     (d.quote_checks.count(s) ? " on bars (checked on " + std::to_string(d.quote_checks[s]) + " quote(s), A214)" : std::string()),
                 now);
  }
}

// A214: a rules day core's held symbol (shares or a short) with an open exit stop or limit and no bar in minute m of
// the regular session: the feed's newest quote at or before the minute's end, when it is usable
std::vector<Quote> SipManager::held_quotes(CoreDay &d, int m, const std::vector<std::pair<std::string, Bar>> &bars) {
  std::vector<Quote> out;
  if(!quotes_) return out;
  const Session &s = d.runner->session();
  const CoreConfig &cfg = s.config();
  if(!cfg.trade.quote_exits) return out;
  const bool rules = !is_ai_model(cfg.model);   // A214's stop / target checks: rules cores; A222's carried sale: any
  Ts start = cal::from_et(d.day, m), end = start + 60;
  if(cal::session_at(start) != cal::Session::Regular) return out;
  std::set<std::string> with_bar, held;
  for(const auto &sb : bars) with_bar.insert(sb.first);
  for(const auto &kv : s.day_state().positions)
    if(kv.second.qty > 0) held.insert(kv.first);
  for(const auto &kv : s.day_state().shorts)
    if(kv.second.qty > 0) held.insert(kv.first);
  for(const std::string &sym : held) {
    if(with_bar.count(sym)) continue;
    bool exit = false;
    for(const Order *o : s.open_orders(sym)) {
      if(rules && (o->in.side == Side::Sell || o->in.side == Side::Cover) && (o->in.type == OrderType::Stop || o->in.type == OrderType::Limit))
        exit = true;
      if((o->in.side == Side::Sell || o->in.side == Side::Cover) && o->in.type == OrderType::Market && o->in.tag == "carried")
        exit = true;   // A222
    }
    if(!exit) continue;
    Quote q;
    if(!quotes_->quote(sym, end, q)) continue;
    std::string why;
    if(!SnapshotQuotes::usable(q, end, cfg.trade.quote_max_age_sec, &why)) {
      // never a fill from a stale price (owner 12/23): the exit waits for a fresh quote or a bar; said once a day
      if(o_.recorded.empty() && d.stale_told.insert(sym).second)
        raise_once(alerts_, "stale_quote:" + d.core + ":" + cal::iso(d.day) + ":" + sym, "warn",
                   d.core + ": " + sym + " held without a bar and its quote is not usable (" + why +
                       "): no exit is filled on it; the exit waits for a fresh quote or a bar",
                   end);
      continue;
    }
    out.push_back(q);
  }
  return out;
}

// A core that is not trading now (not a trading day, disabled, its day over) answers its manual requests at once,
// refused with the reason: before, they waited unanswered until the core traded again and were then refused as stale
static void refuse_manual_requests(const std::string &prod_data, const std::string &core, const std::string &why, Ts now) {
  std::string core_dir = (fs::path(prod_data) / "cores" / core).string();
  for(const std::string &f : manual_request_files(core_dir)) {
    J req;
    std::string bad;
    if(!read_json(f, req, &bad)) {
      answer_manual_request(core_dir, f, J{{"file", fs::path(f).filename().string()}}, J{{"status", "error"}, {"reason", bad}});
      continue;
    }
    answer_manual_request(core_dir, f, req, J{{"status", "refused"}, {"reason", "not trading: " + why}, {"at", cal::et_iso(now)}});
  }
}

void SipManager::manual_orders(CoreDay &d, int m, Ts start) {
  std::string core_dir = (fs::path(o_.prod_data) / "cores" / d.core).string();
  for(const std::string &f : manual_request_files(core_dir)) {
    J req;
    std::string why;
    if(!read_json(f, req, &why)) {
      answer_manual_request(core_dir, f, J{{"file", fs::path(f).filename().string()}}, J{{"status", "error"}, {"reason", why}});
      continue;
    }
    ManualRequest r;
    if(parse_manual_request(req, r, why) && r.created_t > start) break;   // written after this minute: its turn comes
    // first the inputs (a restart applies it again at the same minute), then the order
    append_jsonl(d.folder + "/inputs.jsonl", J{{"type", "manual"}, {"m", m}, {"request", req}});
    J res = d.runner->manual(m, req);
    if(is_owner_control(json_text(req, "action"))) write_owner_controls(core_dir, cal::iso(d.day), d.runner->session().owner());
    answer_manual_request(core_dir, f, req, res);
  }
}

void SipManager::finish_day(CoreDay &d, std::vector<std::string> &notes) {
  DaySummary s = d.runner->finish();
  d.finished = true;
  J j = s.to_json();
  j["late_bars"] = d.late_bars;
  if(d.quote_fills) j["quote_fills"] = d.quote_fills;   // A214 (a day without any keeps the old summary)
  j["errors"] = d.errors;
  atomic_write(d.folder + "/summary.json", j.dump(1) + "\n");
  notes.push_back(d.core + ": day " + cal::iso(d.day) + " finished, realized " + J(dollars(s.realized)).dump());
  carry_alerts(d, notes);
}

// A222: a long the day-end flatten could not sell (no bar, A201) is carried into the next session: alerted the first
// time (carried:<core>:<day>:<symbol>, error) and escalated when it is carried again, the next session having had no
// bar and no usable quote for it either (carried_again:<core>:<day>:<symbol>, error). An AI core's overnight hold in
// virtual (D47) is its own plan, not alerted. A carried short: the same, covered there.
void SipManager::carry_alerts(CoreDay &d, std::vector<std::string> &notes) {
  std::string iso = cal::iso(d.day);
  for(const Carry &c : carried_out(d.folder)) {
    if(!carried_for_next_bar(c)) continue;
    int days = carried_days(c);
    const bool sh = c.side == Dir::Short;
    std::string qty = std::to_string(c.qty) + " " + c.symbol + (sh ? " short" : ""), closed = sh ? "covered" : "sold";
    // an AI core in virtual is never flattened: its short is held at every day end, so the first carry is no fault
    if(days <= 1 && !(sh && gate_mode(d.runner->session().config()) == GateMode::AiVirtualFree)) {
      raise_once(alerts_, "carried:" + d.core + ":" + iso + ":" + c.symbol, "error",
                 d.core + ": " + qty + " carried past the " + iso + " day end (the flatten found no bar, A201): " + closed + " at the next "
                     "session's first bar, or its first usable quote (A222)",
                 clock_);
    } else if(days > 1) {
      raise_once(alerts_, "carried_again:" + d.core + ":" + iso + ":" + c.symbol, "error",
                 d.core + ": " + qty + " carried again past the " + iso + " day end (day " + std::to_string(days) +
                     "; no bar and no usable quote all session): check the symbol, it is " + closed + " at the next session's first bar or usable quote",
                 clock_);
    }
    notes.push_back(d.core + ": " + qty + " carried into the next session (no bar at the day end" +
                    (days > 1 ? ", day " + std::to_string(days) : std::string()) + ")");
  }
}

bool SipManager::carries_in(const std::string &core, const CoreConfig &cfg, const cal::Date &day) {
  if(!o_.recorded.empty() || cfg.run_mode != RunMode::Virtual) return false;   // as ensure_day's carry (D47)
  std::string iso = cal::iso(day);
  auto it = carry_looked_.find(core);
  if(it != carry_looked_.end() && it->second.first == iso) return it->second.second;
  std::string prev = previous_day_folder((fs::path(o_.prod_data) / "cores" / core).string(), day);
  bool yes = !prev.empty() && !carried_out(prev).empty();
  carry_looked_[core] = {iso, yes};
  return yes;
}

void SipManager::core_failed(const std::string &core, const cal::Date &day, const std::string &where, const std::string &what,
                             Ts now, std::vector<std::string> &notes) {
  std::string iso = cal::iso(day);
  std::string why = where + " failed: " + what;
  CoreFail &f = fails_[core];
  if(f.day != iso) f = CoreFail{iso};
  bool exits_threw = f.held && f.released_at == 0;   // the entries were held already: the exits threw
  f.fails++;
  f.whys.push_back(why);
  static const int kBackMin[] = {1, 2, 5, 15};
  int mins = kBackMin[std::min(f.fails, 4) - 1];
  f.retry = now + static_cast<Ts>(mins) * 60;
  f.skip_until = exits_threw ? f.retry : 0;
  f.held = true;
  f.released_at = 0;
  f.recovered = false;
  // the entries held from the minute that threw (its record is the last minute record): a rebuild or a restart replays
  // the same (sip_manager ensure_day)
  std::string folder = (fs::path(o_.prod_data) / "cores" / core / iso).string();
  if(o_.recorded.empty() && fs::exists(folder)) {
    int m = 240;
    for(const J &r : read_jsonl(folder + "/inputs.jsonl"))
      if(r.value("type", "") == "minute" && r.contains("m") && r["m"].is_number_integer()) m = r["m"].get<int>();
    append_jsonl(folder + "/inputs.jsonl", J{{"type", "entries_held"}, {"held", true}, {"m", m}, {"why", why}});
  }
  std::string text = "core " + core + ": " + why + "; new entries held, its positions keep their exits; " +
                     (exits_threw ? std::string("the day is tried again at ") : std::string("entries tried again at ")) +
                     cal::hhmm(cal::to_et(f.retry).minute) + " (failure " + std::to_string(f.fails) + " today; the other cores go on)";
  notes.push_back(text);
  // each failure alerted; one that repeats with the same error at the 15 minute tries: once an hour
  bool same = f.whys.size() >= 2 && f.whys[f.whys.size() - 2] == why;
  if(f.fails <= 4 || !same || f.fails % 4 == 0)
    raise_once(alerts_, "core_exception:" + core + ":" + iso + (f.fails > 1 ? ":" + std::to_string(f.fails) : std::string()), "error",
               text, now);
  // the day is rebuilt from its inputs on the next cycle (as a restart; the minute that threw may be half applied)
  days_.erase(core);
  rebuild_after_fail_.insert(core);
  exposure_.set(core, [](const std::string &) { return Money(0); });
}

void SipManager::finish_earlier_day(const std::string &core, const CoreConfig &cfg, const cal::Date &today, Ts now,
                                    std::vector<std::string> &notes) {
  if(!o_.recorded.empty() || !earlier_checked_.insert(core).second) return;   // once a run; recorded days: never
  auto slot = days_.find(core);
  if(slot != days_.end() && slot->second) return;   // this run traded an earlier day of the core: it finished it (or stopped it)
  std::string prev = previous_day_folder((fs::path(o_.prod_data) / "cores" / core).string(), today);
  if(prev.empty() || fs::exists(prev + "/summary.json") || !fs::exists(prev + "/inputs.jsonl")) return;
  std::string name = fs::path(prev).filename().string();
  cal::Date pd;
  if(!cal::parse_date(name, pd)) return;
  // the config the day started with decides: only a virtual day is finished here (a paper / live / PROD day's
  // orders were at a broker: its end is for the owner to check)
  CoreConfig c0;
  bool have_start = false;
  for(const J &r : read_jsonl(prev + "/inputs.jsonl"))
    if(json_text(r, "type") == "config_start") {
      std::vector<std::string> errs;
      have_start = load_core_config(r.value("core", J()), c0, errs);
      break;
    }
  std::string iso = cal::iso(pd);
  if(!have_start || c0.run_mode != RunMode::Virtual) {
    notes.push_back(core + ": day " + iso + " was not finished; left as it is (" +
                    (have_start ? std::string("not a virtual day") : std::string("no config_start in its inputs")) + ")");
    return;
  }
  // replayed quietly: its events were audited when first traded, and the day's audit file is sealed already; the
  // day-end records (the snapshot, an AI core's carry_out, a rules core's day-end sale) go to the day's journal only
  audit::Quiet quiet;
  try {
    CoreDay *d = ensure_day(core, cfg, pd, notes, true);
    if(!d) return;
    finish_day(*d, notes);
    export_ledger(*d, core, host_.production(), notes);
    notes.push_back(core + ": day " + iso + " was not finished (the manager was down at its end): replayed to minute " +
                    cal::hhmm(d->next_minute) + " and finished now (A144)");
    raise_once(alerts_, "late_finish:" + core + ":" + iso, "warn",
               "core " + core + ": day " + iso + " finished late (the manager was down at its end), from its inputs to " +
                   cal::hhmm(d->next_minute),
               now);
  } catch(const std::exception &e) {
    // today still starts: only the earlier day is left unfinished
    std::string text = "core " + core + ": day " + iso + " could not be finished late (" + e.what() + "); today starts without it";
    notes.push_back(text);
    raise_once(alerts_, "late_finish:" + core + ":" + iso, "error", text, now);
    days_.erase(core);
    exposure_.set(core, [](const std::string &) { return Money(0); });
  }
}

std::vector<std::string> SipManager::cycle(Ts now) {
  std::vector<std::string> notes;
  clock_ = now;
  level2::publish(o_.prod_data, now);   // Level 2 as data for the AI cores' context (docs/level2.md)
  audit::tick(now);   // the audit trail seals the days before today
  // 1. configs
  std::map<std::string, CoreHost::Change> changed;
  for(const CoreHost::Change &c : host_.begin_cycle(now, "manager")) {
    notes.push_back(c.core + ": " + c.action + (c.detail.empty() ? "" : " - " + c.detail));
    if(c.action != "refused") changed[c.core] = c;
  }
  // 2. jobs (A210: the ai group's manager runs none: the rules manager is their one owner)
  bool jobs_here = o_.group != ManagerGroup::Ai;
  if(jobs_here) {
    std::vector<JobSpec> jobs;
    std::string why;
    if(jobs_file_.reload(jobs, &why)) {
      sched_.set_jobs(jobs);
      notes.push_back("jobs: " + std::to_string(jobs.size()) + " in the list");
    } else if(!why.empty() && why != jobs_error_) {
      notes.push_back("jobs: " + why);
    }
    jobs_error_ = why;
  }
  if(health_file_.reload(hs_)) alerts_.set_cap(hs_.alert_daily_cap);
  {   // the per-ticker cap: $OSA_PROD_DATA/etc/ticker_cap.json, else the repo's reviewed copy
    std::string cp = ticker_cap_path(o_.prod_data, o_.repo);
    if(cp != cap_file_.path()) cap_file_ = TickerCapFile(cp);
    std::string before = cap_file_.error();
    if(cap_file_.reload(cap_)) notes.push_back(std::string("ticker_cap: mode ") + ticker_cap_mode_name(cap_.mode));
    if(!cap_file_.error().empty() && cap_file_.error() != before) notes.push_back("ticker_cap: " + cap_file_.error());
  }
  if(jobs_here) {
    for(const std::string &n : runner_.poll(now)) notes.push_back("job " + n);
    for(const auto &e : runner_.reaped()) job_ended(e.first, e.second, now, notes);
    check_heartbeats(now, notes);
  }
  if(o_.recorded.empty()) read_bus(now, notes);   // A250: the jobs' news wakes (where jobs run); A250b: the AI cores'
  if(o_.run_jobs && jobs_here) {
    std::map<std::string, std::pair<int, std::pair<int, int>>> missed;   // A207: job -> (slots, first and last minute)
    for(const JobAction &a : sched_.tick(now, [&](const std::string &n) { return runner_.running(n); },
                                         [&](const std::string &n) { return runner_.last_exit(n); })) {
      if(a.action == "missed") {
        auto &x = missed[a.job];
        if(x.first++ == 0) x.second = {a.minute, a.minute};
        x.second.second = a.minute;
      }
      if(a.action == "start" || a.action == "wake") {
        for(const JobSpec &j : sched_.jobs())
          if(j.name == a.job) {
            std::string w;
            bool ok = runner_.start(j, now, &w);
            notes.push_back("job " + a.job + (ok ? ": started (" + a.detail + ")" : ": not started: " + w));
            if(!ok && w != "still running") job_ended(a.job, 127, now, notes);   // a start that fails is a failed run
          }
      } else {
        notes.push_back("job " + a.job + ": " + a.action + " " + a.detail);
      }
    }
    // A207: the process check. Since A204 a missed slot is real: one alert a cycle that has any (not on the first
    // start without a handled-slots record, whose "missed" are the old guess)
    if(!missed.empty() && jobs_record_) {
      int slots = 0;
      std::string list;
      int shown = 0;
      for(const auto &kv : missed) {
        slots += kv.second.first;
        if(shown++ < 5)
          list += (list.empty() ? "" : ", ") + kv.first + " " + cal::hhmm(kv.second.second.first) +
                  (kv.second.first > 1 ? "-" + cal::hhmm(kv.second.second.second) + " (" + std::to_string(kv.second.first) + ")" : "");
      }
      if(missed.size() > 5) list += ", and " + std::to_string(missed.size() - 5) + " more jobs";
      std::string text = std::to_string(slots) + " job slot" + (slots == 1 ? "" : "s") +
                         " passed while the manager was not running and were not run: " + list;
      alerts_.raise("jobs_missed", "warn", text, now);
      notes.push_back("health: " + text);
    }
    jobs_record_ = true;
    if(sched_.done_changed()) {   // A204: kept for a restart (a failed write: the next change writes it again)
      std::string w;
      if(!atomic_write((fs::path(o_.prod_data) / "var" / "scheduler_done.json").string(), sched_.done_state().dump() + "\n", &w))
        notes.push_back("jobs: cannot keep the handled slots: " + w);
    }
  }
  // 4. the hold cores' daily steps (run before 3 because 3 returns early on a non-trading day; they check the
  // calendar themselves)
  // trade_memory for the rules hold cores (shadow): the shared store, opened when a hold core's memory block is on
  if(o_.memory && hold_.wants_trade_memory() && !memory_) memory_ = open_trade_memory(o_.prod_data, true, &notes);
  hold_.set_trade_memory(o_.memory ? memory_.get() : nullptr);
  {   // HALT holds the hold cores' entries and average-down buys too, from its own time (as the SIP cores' guard)
    std::string hwhy;
    if(!halt_on(o_.prod_data, &hwhy)) {
      hold_halt_seen_ = 0;
      hold_.set_halt(0, "");
    } else {
      Ts from = halt_since(o_.prod_data);
      if(from == 0) from = hold_halt_seen_ ? hold_halt_seen_ : (hold_halt_seen_ = now);   // an unreadable brokers folder
      hold_.set_halt(from, "HALT is on (" + hwhy + ")");
    }
  }
  // A141: an exception in the hold cores' steps is alerted (once a day) and the cycle goes on (the SIP cores trade)
  try {
    for(const std::string &n : hold_.cycle(now, false)) notes.push_back(n);
    for(const auto &f : hold_.failed())   // A183: one alert a day per failing hold core (the others ran)
      raise_once(alerts_, "hold_exception:" + f.first + ":" + cal::iso(cal::to_et(now).date), "error",
                 "hold core " + f.first + ": its step failed (" + f.second + "): retried each cycle", now);
    for(const auto &w : hold_.warnings())   // A436
      raise_once(alerts_, "hold_no_bars:" + w.first + ":" + w.second.first, "error", "hold core " + w.first + ": " + w.second.second, now);
  } catch(const std::exception &e) {
    std::string text = std::string("hold cores: the cycle failed (") + e.what() + "): retried next cycle";
    notes.push_back(text);
    raise_once(alerts_, "hold_exception:" + cal::iso(cal::to_et(now).date), "error", text, now);
  }
  // the hold cores count as holders for the per-ticker cap (their open positions' cost)
  // (looked up at each check: a hold core the hold manager drops is simply not found)
  for(const auto &kv : hold_.cores()) {
    std::string name = kv.first;
    if(kv.second) exposure_.set_ai(name, is_ai_model(kv.second->config().model));   // A192
    exposure_.set(name, [this, name](const std::string &sym) {
      Money m = 0;
      auto it = hold_.cores().find(name);
      if(it == hold_.cores().end() || !it->second) return m;
      for(const auto &p : it->second->book().state().positions)
        if(p.second.plan.symbol == sym && p.second.shares > 0) m += p.second.cost;
      return m;
    });
  }
  // A286: the owner's queued notes edits (osa ai memory edit) saved by the memory's writer, this manager (live only)
  if(o_.recorded.empty())
    for(auto &kv : days_)
      if(auto *ai = dynamic_cast<AiTraderStrategy *>(kv.second->strategy.get()))
        if(ai->memory())
          for(std::string &n : apply_owner_edits(*ai->memory(), o_.prod_data, kv.first, now)) {
            alerts_.raise("ai_memory_edit:" + kv.first + ":" + std::to_string(now), "info", n, now);
            notes.push_back(std::move(n));
          }
  // the owner 12/23, one active screener: an AI screener that has no usable screen falls back to rules (alerted once
  // per reason); the main group only (one alert)
  if(o_.recorded.empty() && o_.group != ManagerGroup::Ai) {
    ActiveScreener act = active_screener(load_screeners(o_.repo, o_.prod_data), o_.prod_data, now);
    std::string why = act.fallback ? act.why : std::string();
    if(!why.empty() && why != screener_alerted_) alerts_.raise("screener_fallback:" + act.configured, "warn", why, now);
    screener_alerted_ = why;
  }
  // the owner 12/23 (rate limits): one alert per new block of an AI login (ai_limits.h); the calls wait it out
  if(o_.recorded.empty())
    for(const char *agent : {"ai_cli", "ai_api"}) {
      std::string why = ai_limit_why(agent, static_cast<Ts>(std::time(nullptr)));
      std::string &last = ai_limit_alerted_[agent];
      if(!why.empty() && why != last) alerts_.raise(std::string("ai_rate_limited:") + agent, "warn", why + ": its AI calls are skipped until then", now);
      last = why;
    }
  // 3. trading: each running core trades the finished minutes of today
  cal::EtTime et = cal::to_et(now);
  if(!cal::is_trading_day(et.date)) {
    if(o_.recorded.empty())
      for(const auto &kv : host_.cores())
        if(kv.second.good && !is_hold_model(kv.second.cfg.model) && owns(kv.first, kv.second, et.date))
          refuse_manual_requests(o_.prod_data, kv.first, "today is not a trading day", now);
    return notes;
  }
  std::string prod = host_.production();
  // the readiness block of today (D23): read once a cycle, set on every core's session by update_guards
  ready_day_ = cal::iso(et.date);
  ready_ = read_ready_block(o_.prod_data, ready_day_);
  for(const auto &kv : host_.cores()) {
    const CoreState &st = kv.second;
    if(!st.good || is_hold_model(st.cfg.model)) continue;
    if(!owns(kv.first, st, et.date)) continue;   // A210: the other group's manager runs it
    auto existing = days_.find(kv.first);
    bool have = existing != days_.end() && existing->second && existing->second->day == et.date;
    // a disabled core does not start a day (a running one keeps its exits), unless it carried positions in (A267: before,
    // a disabled AI core's overnight positions were left with no stop and no sale)
    if(!st.cfg.enabled && !have && !carries_in(kv.first, st.cfg, et.date)) {
      if(o_.recorded.empty()) refuse_manual_requests(o_.prod_data, kv.first, "the core is disabled", now);
      continue;
    }
    if(et.minute < 240) continue;
    auto fl = fails_.find(kv.first);
    CoreFail *fail = fl != fails_.end() && fl->second.day == cal::iso(et.date) ? &fl->second : nullptr;
    if(fail && fail->skip_until > now) continue;   // A268: the exits threw; tried again then
    // A141: one core's exception (a bad file, a model reply the code did not expect) never stops the process: before,
    // it aborted the manager, and the restart's replay of the same inputs aborted it again. A268: nor the core for the
    // day: its entries are held and tried again (core_failed)
    std::string where = "the day's start";
    try {
      if(!have) finish_earlier_day(kv.first, st.cfg, et.date, now, notes);   // A144 (its own errors are caught there)
      CoreDay *d = ensure_day(kv.first, st.cfg, et.date, notes);
      if(!d) continue;
      where = "trading";
      auto ch = changed.find(kv.first);
      if(ch != changed.end() && have) {
        if(o_.recorded.empty())   // first the inputs (a restart replays it at the same minute), then the change
          append_jsonl(d->folder + "/inputs.jsonl",
                       J{{"type", "config"}, {"m", d->next_minute}, {"core", st.json}, {"changes", ch->second.changes}});
        d->feed.push(st.cfg, ch->second.changes);
      }
      if(fail)   // A268: the day's errors stay on the rebuilt day (its summary, the ready marker)
        for(const std::string &w : fail->whys)
          if(std::find(d->errors.begin(), d->errors.end(), w) == d->errors.end()) d->errors.push_back(w);
      if(!fail && d->runner->entries_held() && !d->finished) {   // A268: held by an earlier run's error: a restart tries again
        if(o_.recorded.empty())
          append_jsonl(d->folder + "/inputs.jsonl",
                       J{{"type", "entries_held"}, {"held", false}, {"m", d->next_minute}, {"why", "the manager restarted"}});
        d->runner->hold_entries(false, d->next_minute, "the manager restarted");
        notes.push_back(kv.first + ": new entries tried again (held by an earlier run's error, A268)");
      }
      update_guards(*d, st.cfg, kv.first == prod, now, notes);   // the production core can change mid-day (registry.json)
      trade_minutes(*d, now, notes);
      if(d->finished && o_.recorded.empty()) refuse_manual_requests(o_.prod_data, kv.first, "the core's day is over (20:00)", now);
      watch_core(*d, now, notes);
      export_ledger(*d, kv.first, prod, notes);
      if(fail && fail->held && !d->finished) {   // A268: the entries tried again, then told when they ran a minute
        if(fail->released_at == 0 && now >= fail->retry) {
          if(o_.recorded.empty())
            append_jsonl(d->folder + "/inputs.jsonl",
                         J{{"type", "entries_held"}, {"held", false}, {"m", d->next_minute}, {"why", "tried again after the error"}});
          d->runner->hold_entries(false, d->next_minute, "tried again after the error");
          fail->released_at = now;
          notes.push_back(kv.first + ": new entries tried again after the error (A268)");
        } else if(fail->released_at && now - fail->released_at >= 60) {
          fail->held = false;
          fail->recovered = true;
          std::string text = "core " + kv.first + ": recovered: new entries again after " + std::to_string(fail->fails) +
                             " failure(s) today (last: " + fail->whys.back() + ")";
          notes.push_back(text);
          raise_once(alerts_, "core_recovered:" + kv.first + ":" + cal::iso(et.date) + ":" + std::to_string(fail->fails), "info", text, now);
        }
      }
    } catch(const std::exception &e) {
      core_failed(kv.first, et.date, where, e.what(), now, notes);
    }
  }
  write_day_symbols(et.date);   // A123: the feed follows what the day cores hold and work
  // the ready marker: every enabled core finished today's session with no errors (A210: written by the rules or the
  // all manager only; a core the other manager runs is judged from its summary.json)
  std::vector<std::string> sip;
  for(const std::string &c : host_.running())
    if(!is_hold_model(host_.core(c)->cfg.model)) sip.push_back(c);
  bool all = !sip.empty() && o_.group != ManagerGroup::Ai;
  for(const std::string &c : sip) {
    if(!all) break;
    if(!owns(c, *host_.core(c), et.date)) {
      if(!finished_on_disk(c, et.date, true)) all = false;
      continue;
    }
    auto it = days_.find(c);
    if(it == days_.end() || !it->second->finished || it->second->day != et.date || !it->second->errors.empty()) all = false;
  }
  if(all) {
    std::string marker = (fs::path(o_.prod_data) / "var/ready/full_virtual_session.ok").string();
    std::string text;
    read_text(marker, text);
    if(text.rfind(cal::iso(et.date), 0) != 0) {
      std::error_code ec;
      fs::create_directories(fs::path(marker).parent_path(), ec);
      std::string cores;
      for(const std::string &c : sip) cores += " " + c;
      atomic_write(marker, cal::iso(et.date) + " full virtual session, errors 0, cores:" + cores + "\n");
      notes.push_back("ready: " + cal::iso(et.date) + " full virtual session written");
    }
  }
  day_end_scoring(et.date, et.minute, now, notes);
  return notes;
}

// the old OSA's trade ledger of the core's day under the output root (ledger_export.h, file contract 39), rewritten
// when the journal has grown since the last write
void SipManager::export_ledger(CoreDay &d, const std::string &core, const std::string &prod, std::vector<std::string> &notes) {
  std::string journal = d.folder + "/journal.jsonl";
  std::error_code ec;
  auto size = fs::file_size(journal, ec);
  if(ec) return;
  std::string key = core + "|" + cal::iso(d.day);
  auto it = ledger_size_.find(key);
  if(it != ledger_size_.end() && it->second == static_cast<long long>(size)) return;
  std::map<std::string, CoreConfig> cfgs;
  for(const auto &kv : host_.cores())
    if(kv.second.good) cfgs[kv.first] = kv.second.cfg;
  std::vector<std::string> left;
  auto folders = ledger_folders(cfgs, prod, left);
  auto f = folders.find(core);
  ledger_size_[key] = static_cast<long long>(size);
  if(f == folders.end()) return;
  std::string why;
  if(!write_ledger(journal, read_output_root(o_.prod_data).root, f->second, cal::iso(d.day), &why)) notes.push_back(core + ": ledger not written: " + why);
}

std::string day_symbols_path(const std::string &prod_data, const std::string &suffix) {
  return prod_data + "/var/cores/day_symbols" + suffix + ".json";
}

const char *manager_group_name(ManagerGroup g) {
  switch(g) {
    case ManagerGroup::Rules: return "rules";
    case ManagerGroup::Ai: return "ai";
    default: return "all";
  }
}

bool parse_manager_group(const std::string &s, ManagerGroup &g) {
  if(s == "all") g = ManagerGroup::All;
  else if(s == "rules") g = ManagerGroup::Rules;
  else if(s == "ai") g = ManagerGroup::Ai;
  else return false;
  return true;
}

ManagerGroup core_group(const std::string &prod_data, const std::string &core, const CoreState &st, const cal::Date &day,
                        bool *from_start) {
  if(from_start) *from_start = false;
  if(!st.good) return ManagerGroup::Rules;
  if(is_hold_model(st.cfg.model)) return is_ai_model(st.cfg.model) ? ManagerGroup::Ai : ManagerGroup::Rules;
  // the day's first inputs record is its config_start (ensure_day writes it before anything else)
  std::ifstream in((fs::path(prod_data) / "cores" / core / cal::iso(day) / "inputs.jsonl").string());
  std::string line;
  if(in && std::getline(in, line)) {
    J r = J::parse(line, nullptr, false);
    if(r.is_object() && r.value("type", "") == "config_start" && r.contains("core") && r["core"].is_object()) {
      std::string m = r["core"].value("model", "");
      if(!m.empty()) {
        if(from_start) *from_start = true;
        return m == model_name(ModelType::AiTrader) || m == model_name(ModelType::HoldAi) ? ManagerGroup::Ai : ManagerGroup::Rules;
      }
    }
  }
  return is_ai_model(st.cfg.model) ? ManagerGroup::Ai : ManagerGroup::Rules;
}

bool SipManager::owns(const std::string &core, const CoreState &st, const cal::Date &day) const {
  if(o_.group == ManagerGroup::All) return true;
  std::string iso = cal::iso(day);
  auto it = owner_cache_.find(core);
  ManagerGroup g;
  if(it != owner_cache_.end() && it->second.first == iso && !is_hold_model(st.cfg.model)) {
    g = it->second.second;
  } else {
    bool fixed = false;
    g = core_group(o_.prod_data, core, st, day, &fixed);
    if(fixed) owner_cache_[core] = {iso, g};
  }
  return g == o_.group;
}

bool SipManager::finished_on_disk(const std::string &core, const cal::Date &day, bool need_no_errors) const {
  J s;
  if(!read_json((fs::path(o_.prod_data) / "cores" / core / cal::iso(day) / "summary.json").string(), s) || !s.is_object()) return false;
  if(!need_no_errors) return true;
  return !s.contains("errors") || (s["errors"].is_array() && s["errors"].empty());
}

J day_symbols(const std::map<std::string, std::unique_ptr<CoreDay>> &days, const cal::Date &day) {
  std::set<std::string> all;
  J per = J::object();
  for(const auto &kv : days) {
    const CoreDay &d = *kv.second;
    if(!d.runner || !(d.day == day)) continue;
    const Session &s = d.runner->session();
    std::set<std::string> mine;
    for(const auto &p : s.day_state().positions)
      if(p.second.qty > 0) mine.insert(p.first);
    for(const auto &p : s.day_state().shorts)
      if(p.second.qty > 0) mine.insert(p.first);
    for(const Order *o : s.open_orders()) mine.insert(o->in.symbol);
    if(d.strategy)
      for(const std::string &w : d.strategy->watch()) mine.insert(w);
    per[kv.first] = J(std::vector<std::string>(mine.begin(), mine.end()));
    all.insert(mine.begin(), mine.end());
  }
  return J{{"schema", "day_symbols/1"}, {"symbols", std::vector<std::string>(all.begin(), all.end())}, {"cores", per}};
}

// A123: written only when it changes, never by a recorded-day run (its holdings are not the live day's)
void SipManager::write_day_symbols(const cal::Date &day) {
  if(o_.prod_data.empty() || !o_.recorded.empty()) return;
  std::string text = day_symbols(days_, day).dump(1) + "\n";
  if(text == day_symbols_written_) return;
  std::string path = day_symbols_path(o_.prod_data, o_.group == ManagerGroup::Ai ? "_ai" : ""), have;
  if(read_text(path, have) && have == text) {
    day_symbols_written_ = text;
    return;
  }
  std::error_code ec;
  fs::create_directories(fs::path(path).parent_path(), ec);
  if(atomic_write(path, text)) day_symbols_written_ = text;
}

// The PROD regime guard and the PROD auto pause (cpp/src/report/regime_guard.h): set on the core's Session when
// they change (the day start, a registry or core.json change). An enforced guard on the production core is logged
// in decisions.jsonl and alerted once a day on the alert path; a dev core's shadow guard is only logged.
void SipManager::update_guards(CoreDay &d, const CoreConfig &cfg, bool production, Ts now, std::vector<std::string> &notes) {
  d.runner->session().set_production(production);   // the gate mode follows it (an AI core in PROD: rules gate)
  AutoPauseState pause;
  bool have_pause = production && read_auto_pause(o_.prod_data, d.core, pause);
  std::vector<EntryGuard> g = entry_guards_for(cfg, production, d.regime, d.has_gate ? &d.gate : nullptr, have_pause ? &pause : nullptr);
  for(const EntryGuard &x : g)   // an enforced auto pause holds until the owner clears it (osa core clear-pause)
    if(x.kind == "auto_pause" && x.enforce && !pause.paused && o_.recorded.empty()) {
      AutoPauseState p;
      p.paused = true;
      p.since = cal::et_iso(now);
      p.why = x.why;
      p.red_weeks = d.has_gate ? d.gate.red_weeks_in_row : 0;
      write_auto_pause(o_.prod_data, d.core, p);
    }
  if(ready_day_ == cal::iso(d.day))   // a readiness FAIL: the PROD core's new entries held from that run on
    for(const EntryGuard &x : ready_guards_for(production, ready_, cfg.run_mode == RunMode::Virtual)) g.push_back(x);
  // HALT (osa broker halt, docs/live_path.md): every core's new entries, virtual and AI cores too, from the time it
  // was set (a restart's replay of the minutes before it is unchanged); the working entries are cancelled; exits go.
  // An unreadable brokers folder counts as halted (halt_on), from now.
  {
    std::string hwhy;
    if(!halt_on(o_.prod_data, &hwhy)) d.halt_from = 0;
    else {
      EntryGuard h;
      h.kind = "halt";
      h.enforce = true;
      h.why = "HALT is on (" + hwhy + ")";
      h.from = halt_since(o_.prod_data);
      if(h.from == 0) h.from = d.halt_from ? d.halt_from : (d.halt_from = now);
      h.cancel_working = true;
      g.push_back(h);
    }
  }
  // A272: the old OSA's kill files (live/broker_switches.h old_kills): virtual counts as paper; like HALT, from the trip's time
  if(!o_.osa_data.empty()) {
    const char *mode = cfg.run_mode == RunMode::Live ? "live" : cfg.run_mode == RunMode::Paper ? "paper" : "virtual";
    for(const V1Kill &k : old_kills(o_.osa_data, mode, now)) {
      EntryGuard h;
      h.kind = "old_kill";
      h.enforce = true;
      h.why = "the old OSA's kill file " + k.path + " is on" + (k.reason.empty() ? std::string() : " (" + k.reason + ")") +
              ": no new entries; exits go on (the old OSA's osa_trader.sh unkill clears it)";
      h.from = k.since;
      h.cancel_working = true;
      g.push_back(h);
    }
  }
  std::string sig = production ? "prod" : "dev";
  for(const EntryGuard &x : g) sig += "|" + x.kind + (x.enforce ? ":enforce:" : ":shadow:") + x.why + "@" + std::to_string(x.from) + "-" + std::to_string(x.until);
  if(sig == d.guard_sig) return;
  bool first = d.guard_sig.empty();
  d.guard_sig = sig;
  d.runner->session().set_entry_guards(g);
  std::string day = cal::iso(d.day);
  if(g.empty()) {
    if(!first) notes.push_back(d.core + ": entry guards cleared");
    return;
  }
  for(const EntryGuard &x : g) {
    J rec{{"type", "entry_guard_set"}, {"kind", x.kind}, {"mode", x.enforce ? "enforce" : "shadow"},
          {"production", production}, {"regime", regime_name(d.regime.label)},
          {"declared", cfg.regime}, {"why", x.why}};
    if(x.from) rec["from"] = cal::et_iso(x.from);
    if(x.until) rec["until"] = cal::et_iso(x.until);
    d.runner->session().decision(rec, now);
    notes.push_back(d.core + ": " + x.kind + (x.enforce ? " (enforced): " : " (shadow): ") + x.why);
    if(x.kind == "old_kill")   // A272: said once a day per core, whatever its role
      raise_once(alerts_, "old_kill:" + d.core + ":" + day, "warn", d.core + ": " + x.why, now);
    else if(production && (x.enforce || x.kind == "auto_pause" || x.kind == "ready_guard"))   // the virtual flags are alerted too
      raise_once(alerts_, x.kind + ":" + d.core + ":" + day, "warn", "PROD core " + d.core + ": " + x.why, now);
  }
}

// The day end (docs/reports.md): once every running day core finished today (or at 20:30 in any case), the daily
// report goes to reports/, each core's gate status to its var/gate.json, and the PROD core's alerts to the alert
// path. Once a day; a restart runs it again (its alerts are raised once by key, the files are rewritten).
void SipManager::day_end_scoring(const cal::Date &day, int minute, Ts now, std::vector<std::string> &notes) {
  std::string d = cal::iso(day);
  if(!o_.scoring || o_.group == ManagerGroup::Ai || scored_day_ == d || minute < 1200) return;
  bool done = true;
  for(const std::string &c : host_.running()) {
    if(is_hold_model(host_.core(c)->cfg.model)) continue;
    if(!owns(c, *host_.core(c), day)) {   // A210: the other manager's core: its summary.json on disk
      if(!finished_on_disk(c, day, false)) done = false;
      continue;
    }
    auto it = days_.find(c);
    if(it == days_.end() || !it->second || it->second->day != day || !it->second->finished) done = false;
  }
  if(!done && minute < 1230) return;
  scored_day_ = d;
  ReportOptions ro;
  ro.prod_data = o_.prod_data;
  ro.osa_data = o_.osa_data;
  ro.day = d;
  ro.now = now;
  for(const std::string &n : run_daily_scoring(ro, &alerts_).notes) notes.push_back("score: " + n);
}

J SipManager::status(Ts now) const {
  J cores = J::object();
  for(const auto &kv : days_) {
    const CoreDay &d = *kv.second;
    const DayState &s = d.runner->session().day_state();
    Qty held = 0;
    for(const auto &p : s.positions) held += p.second.qty;
    cores[kv.first] = J{{"day", cal::iso(d.day)}, {"next_minute", cal::hhmm(d.next_minute)}, {"finished", d.finished},
                        {"realized", dollars(s.realized)}, {"cash", dollars(s.cash)}, {"shares_held", held},
                        {"symbols", d.symbols.size()}, {"refusals", d.runner->session().refusals()}};
    cores[kv.first]["ticker_cap"] = d.runner->session().ticker_cap_status();
    if(d.strategy) {
      J st = d.strategy->status();
      if(st.is_object())
        for(auto it = st.begin(); it != st.end(); ++it) cores[kv.first][it.key()] = it.value();
    }
  }
  J services = J::object();
  for(const auto &kv : beats_)
    services[kv.first] = J{{"heartbeat_age_sec", kv.second.age}, {"stale", kv.second.stale}, {"stale_restarts", kv.second.restarts}};
  for(const auto &kv : days_) cores[kv.first]["health"] = watch_.status(kv.first, cal::iso(kv.second->day));
  J flags = J::array();
  for(const std::string &j : job_health_.flagged()) flags.push_back("job " + j + ": failed " + std::to_string(job_health_.get(j)->streak) + " runs in a row");
  for(const auto &kv : beats_)
    if(kv.second.stale) flags.push_back("service " + kv.first + ": heartbeat stale");
  for(const auto &kv : days_)
    if(watch_.flagged(kv.first, cal::iso(kv.second->day))) flags.push_back("core " + kv.first + ": every entry refused");
  for(const auto &kv : fails_)   // A141 / A268
    if(kv.second.day == cal::iso(cal::to_et(now).date) && kv.second.held) {
      std::string t = "error (" + std::to_string(kv.second.fails) + " today): " + kv.second.whys.back() +
                      "; new entries held, tried again at " + cal::hhmm(cal::to_et(kv.second.retry).minute);
      flags.push_back("core " + kv.first + ": " + t);
      if(cores.contains(kv.first)) {
        cores[kv.first]["stopped"] = t;
        cores[kv.first]["entries_held"] = true;
      }
    }
  J cap = ticker_cap_json(cap_);
  int would = 0, refused = 0;
  for(const auto &kv : days_) {
    J t = kv.second->runner->session().ticker_cap_status();
    would += t.value("shadow_would_refuse", 0);
    refused += t.value("refused", 0);
  }
  cap["shadow_would_refuse"] = would;
  cap["refused"] = refused;
  cap["error"] = cap_file_.error();
  J out{{"time", cal::et_iso(now)}, {"cores", cores}, {"hold", hold_.status(now)}, {"jobs_error", jobs_error_},
        {"ticker_cap", cap},
        {"health", J{{"flags", flags}, {"jobs", job_health_.status()}, {"services", services},
                     {"alerts", alerts_.status()}, {"loop", loop_.status()}, {"settings_error", health_file_.error()}}}};
  if(o_.group != ManagerGroup::All) out["group"] = manager_group_name(o_.group);   // A210 (all: the file of before)
  if(o_.group == ManagerGroup::Ai) out["health"].erase("jobs");   // no jobs here: the rules manager's file has them
  return out;
}

const JobSpec *SipManager::job(const std::string &name) const {
  for(const JobSpec &j : sched_.jobs())
    if(j.name == name) return &j;
  return nullptr;
}

// (1) a failure streak: flagged in status, one alert when the streak reaches the job's fail_alert_after
void SipManager::job_ended(const std::string &name, int code, Ts now, std::vector<std::string> &notes) {
  const JobSpec *j = job(name);
  int after = j ? j->fail_alert_after : 3;
  bool was = job_health_.get(name) && job_health_.get(name)->flagged;
  if(job_health_.on_exit(name, code, after, j ? j->clear_after : 1)) {
    std::string text = "job " + name + " failed " + std::to_string(after) + " runs in a row (last exit " + std::to_string(code) +
                       ", log logs/jobs/" + name + ".log)";
    alerts_.raise("job_fail_streak:" + name, "warn", text, now);
    notes.push_back("health: " + text);
  } else if(was && code == 0 && !job_health_.get(name)->flagged) {
    notes.push_back("health: job " + name + " ran clean again");
  }
}

// (2) heartbeats: a running service whose heartbeat file is older than stale_sec is flagged, alerted once per run,
// and stopped unless its restart policy is never (then the scheduler starts it again per the policy)
void SipManager::check_heartbeats(Ts now, std::vector<std::string> &notes) {
  for(const JobSpec &j : sched_.jobs()) {
    if(j.kind != JobKind::Service || j.heartbeat_file.empty()) continue;
    Beat &b = beats_[j.name];
    if(!runner_.running(j.name)) {
      b.age = -1;
      b.stale = false;
      continue;
    }
    Ts started = runner_.started(j.name);
    struct stat st {};
    std::string p = (fs::path(o_.prod_data) / j.heartbeat_file).string();
    Ts mt = ::stat(p.c_str(), &st) == 0 ? static_cast<Ts>(st.st_mtim.tv_sec) : -1;
    b.age = heartbeat_age(started, mt, now);
    b.stale = heartbeat_stale(started, mt, j.stale_sec, now);
    if(!b.stale || b.flagged_run == started) continue;
    b.flagged_run = started;
    bool restart = j.restart != Restart::Never;
    std::string text = "service " + j.name + ": heartbeat " + j.heartbeat_file + " not updated for " + std::to_string(b.age) +
                       " s (stale_sec " + std::to_string(j.stale_sec) + ")" +
                       (restart ? ": stopped, its restart policy starts it again" : ": left running (restart never)");
    alerts_.raise("service_stale:" + j.name, "warn", text, now);
    notes.push_back("health: " + text);
    if(restart && runner_.terminate(j.name, now)) b.restarts++;
  }
}

// (3) a core whose every entry is refused: counted once a minute from its day files from refusal_check_at on
void SipManager::watch_core(CoreDay &d, Ts now, std::vector<std::string> &notes) {
  // what the core's day flagged for the owner (levels clamped, ...): one alert per key, core and day
  for(const auto &f : d.runner->session().take_flags())
    if(o_.recorded.empty()) raise_once(alerts_, f.first.substr(0, f.first.find(':')) + ":" + d.core + ":" + cal::iso(d.day) +
                                                    f.first.substr(f.first.find(':') == std::string::npos ? f.first.size() : f.first.find(':')),
                                       "warn", d.core + ": " + f.second, now);
  if(d.finished) return;
  if(o_.recorded.empty() && !d.runner->session().open_loss().is_null()) {   // the virtual daily loss with open P/L
    const J &l = d.runner->session().open_loss();
    char text[320];
    std::snprintf(text, sizeof text,
                  "%s: max_daily_loss %.0f reached with open positions (closed %.2f, open %.2f, total %.2f) at %s; virtual: "
                  "entries go on, logged",
                  d.core.c_str(), l.value("limit", 0.0), l.value("realized", 0.0), l.value("open", 0.0), l.value("total", 0.0),
                  l.value("at", std::string()).c_str());
    raise_once(alerts_, "daily_loss_open:" + d.core + ":" + cal::iso(d.day), "warn", text, now);
  }
  cal::EtTime et = cal::to_et(now);
  if(et.date != d.day || et.minute < hs_.refusal_check_minute) return;
  std::string day = cal::iso(d.day);
  if(watch_.flagged(d.core, day)) return;
  auto &last = watched_minute_[d.core + "|" + day];
  if(last == et.minute) return;
  last = et.minute;
  int refusals = 0, placed = 0;
  count_refusals(d.folder, refusals, placed);
  if(watch_.check(d.core, day, et.minute, refusals, placed, hs_)) {
    std::string text = "core " + d.core + ": " + std::to_string(refusals) + " entries refused and 0 placed by " +
                       cal::hhmm(et.minute) + " (see " + day + "/decisions.jsonl)";
    alerts_.raise("core_all_refused:" + d.core, "warn", text, now);
    notes.push_back("health: " + text);
  }
}

// A250: the news bus's new lines (the old OSA: the trader's bus wake, the hold manager's event_wake). The first look takes
// the end of the file (an old event is not news); a file that got shorter was started again. Whole lines only.
void SipManager::read_bus(Ts now, std::vector<std::string> &notes) {
  std::string p = read_output_root(o_.prod_data).root + "/news/bus/events.jsonl";
  std::error_code ec;
  auto size = static_cast<long long>(fs::file_size(p, ec));
  if(ec) return;
  // the first look: from the end, but (A273) the closed-market events of the last 4 MB still queued for the next
  // session are read again (a manager started over a weekend or overnight keeps them); the in-session ones were
  // the last run's to wake
  bool first = bus_off_ < 0 || p != bus_path_;
  if(first) {
    bus_path_ = p;
    bus_off_ = std::max<long long>(0, size - (4 << 20));
    if(bus_off_ > 0) {   // from the next whole line
      std::ifstream f(p, std::ios::binary);
      f.seekg(bus_off_);
      std::string skip;
      std::getline(f, skip);
      bus_off_ += static_cast<long long>(skip.size()) + 1;
    }
  }
  if(size < bus_off_) bus_off_ = 0;
  if(size == bus_off_) return;
  long long want = std::min<long long>(size - bus_off_, 4 << 20);
  std::ifstream in(p, std::ios::binary);
  in.seekg(bus_off_);
  std::string text(static_cast<size_t>(want), '\0');
  in.read(text.data(), want);
  text.resize(static_cast<size_t>(in.gcount()));
  size_t end = text.rfind('\n');
  if(end == std::string::npos) {
    if(want >= (4 << 20)) bus_off_ += want;   // one line over 4 MB: not a bus line
    return;
  }
  bus_off_ += static_cast<long long>(end + 1);
  int woke = 0;
  size_t a = 0;
  while(a <= end) {
    size_t b = text.find('\n', a);
    J j = J::parse(text.substr(a, b - a), nullptr, false);
    a = b + 1;
    WakeEvent e = wake_event_of(j);
    if(e.matches.empty() || e.time > now + 60) continue;
    if(first ? !(e.fresh > e.time && now - e.fresh <= 600) : now - std::max(e.fresh, e.time) > 600) continue;   // A273
    if(o_.run_jobs && o_.group != ManagerGroup::Ai) sched_.wake(e);
    // A475: a macro release and an event the owner sent wake the AI cores as strong news does
    if((e.matches.count("news_strong") || e.matches.count("macro") || e.matches.count("owner")) && std::max(e.fresh, e.time) >= std::max(ai_wake_.fresh, ai_wake_.time)) ai_wake_ = e;
    woke++;
  }
  (void)woke;
  (void)notes;
}

}  // namespace osa
