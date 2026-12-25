// SPDX-License-Identifier: GPL-3.0-or-later
// session.h: one core's trading session: its virtual account, the broker, the risk gate every entry goes through,
// and its journal. The books (cash, positions, the day's counts, open orders) are rebuilt from journal.jsonl on
// start, so a restart continues the same day (recover()).
//
// Files (folder = <data>/cores/<name>/<day>/):
//   journal.jsonl     every order, fill, cancel and refusal, and the end-of-day snapshot (the books' source)
//   decisions.jsonl   what the core's model decided and why (written by the strategy through the context)
#ifndef OSA_SESSION_H
#define OSA_SESSION_H

#include <map>
#include <memory>
#include <set>
#include <string>
#include <vector>

#include "owner_controls.h"
#include "broker.h"
#include "calendar.h"
#include "halts.h"
#include "json_io.h"
#include "macro_calendar.h"
#include "options_lean.h"
#include "order_venue.h"
#include "settings.h"
#include "ticker_cap.h"

namespace osa {

// A long position (DayState::positions) or a short one (DayState::shorts: qty = shares sold short, cost = what the
// sales took in, held = the cash held for it: short_margin_pct of the sale value, its proceeds included)
struct Position {
  Qty qty = 0;
  Money cost = 0;          // what the shares held cost (Px x shares); a short: what they were sold for
  Money realized = 0;      // this round trip's realized P&L so far
  Money held = 0;          // a short only: the cash held against it
  Px avg() const { return qty > 0 ? cost / qty : 0; }
};

struct ClosedTrade {
  std::string symbol;
  Money pnl = 0;
  Ts closed = 0;
  Dir side = Dir::Long;
};

struct DayState {
  Money cash = 0;
  Money realized = 0;
  Money sold = 0;                        // the proceeds of the longs sold today (A456: not settled until tomorrow)
  int entries = 0;                       // entry fills that opened a position
  int losses = 0;                        // round trips closed at a loss
  std::map<std::string, Position> positions;
  std::map<std::string, Position> shorts;   // the short book (shares sold short, by symbol)
  std::vector<ClosedTrade> closed;
  std::set<std::string> entered;         // symbols with any entry fill today (either side)
  std::set<std::string> lost;            // symbols with a losing round trip today
  // A222: the longs carried in for their next-bar exit (A201): the days each has been carried so far (1: carried
  // out of the last session once). Cleared when the shares are gone; a day end still holding one carries it again
  std::map<std::string, int> carried;
  std::map<std::string, int> carried_short;   // the same for the shorts carried in for their next-bar cover
};

// An outer check on new entries, set by the manager (cpp/src/report/regime_guard.h): the PROD regime guard and the
// PROD auto pause. enforce: an entry buy or short sale is refused with "<kind>: <why>" (journaled like any refusal);
// shadow: the entry goes ahead. Either way one "entry_guard" decision record per symbol and kind. Exits (sells,
// covers, stops, targets, flattening) are never held back.
// The day's borrow facts (the broker's asset list: which stocks it lets the account sell short). Each reading is kept
// in the day's inputs.jsonl ("borrow", with "at": the first order time it applies to), so a restart and a replay see
// what the live run saw at each minute. known false: no list from that day yet (status "unknown": written, never refused)
struct BorrowList {
  Ts at = 0;                           // applies to orders at or after this time
  bool known = false;
  std::string asof;                    // when the list was refreshed (US Eastern), "" when none
  std::set<std::string> not_shortable; // shortable false at the broker
};
struct BorrowFacts {
  std::vector<BorrowList> lists;       // in "at" order
  const BorrowList *at(Ts now) const {
    const BorrowList *b = nullptr;
    for(const BorrowList &l : lists)
      if(l.at <= now) b = &l;
    return b;
  }
  std::string status(const std::string &symbol, Ts now) const {
    const BorrowList *b = at(now);
    return !b || !b->known ? "unknown" : b->not_shortable.count(symbol) ? "not_shortable" : "shortable";
  }
  bool known() const { return !lists.empty() && lists.back().known; }
};

struct EntryGuard {
  std::string kind;      // prod_regime_guard | auto_pause | regime_shadow | ready_guard
  bool enforce = false;  // false: shadow (logged only)
  std::string why;
  Ts from = 0;           // applies to entries at or after this time only (the readiness guard starts at the failed
                         // run, so a restart's replay of the minutes before it gives the same journal); 0: all day
  Ts until = 0;          // A156: entries at or after this time are not held (a logged readiness release); 0: no end
  bool cancel_working = false;   // enforced: the working entries are cancelled too (HALT), from `from` on
};

// D47: a long position an AI core in virtual holds across the day's end into the next session (no forced sale at
// 20:00). Journaled as "carry_out" by the day that ends and "carry_in" by the next day's session, which starts with
// the shares, their cost (the cash pays for them again from the day's virtual_cash) and the round trip's realized
// P&L so far; plan: the model's levels for the position (the executor re-arms its stop and target from it).
// side Short: a short (cost: what it was sold for; held: the cash held against it, Position::held), always carried
// for its next-bar cover. Only a short's record has "side" and "held", so a long's record is as it was.
struct Carry {
  std::string symbol;
  Qty qty = 0;
  Money cost = 0;
  Money realized = 0;
  Px last = 0;
  std::string from_day;
  J plan;
  Dir side = Dir::Long;
  Money held = 0;
  J to_json() const;
  static bool from_json(const J &j, Carry &c);
};
// The positions a day carries out: its journal's carry_out records, when the day finished (its snapshot is there)
std::vector<Carry> carried_out(const std::string &day_folder);
// A201: a long carried out because the day-end flatten found no bar (plan exit "next_bar"), sold at the next session's
// first bar (or, A222, its first usable quote). A222: the days it has been carried (plan "carried", 1 when absent).
// A short still held at the day's end in virtual is carried the same way and covered there (12/25: before, it was
// covered at 20:00 at its last price, which could be hours old)
bool carried_for_next_bar(const Carry &c);
int carried_days(const Carry &c);

struct SubmitResult {
  bool ok = false;
  std::uint64_t id = 0;
  std::string reason;   // why the risk gate refused
};

// Which rules the risk gate applies to a core (decision D18, docs/ai_cores.md):
//   Rules          every core's TradeSettings ceilings (sizes, exposure, positions, the day's losses and trades,
//                  prices, the entry windows). Rules cores always; an ai_trader core in paper or live.
//   AiVirtualFree  an ai_trader core in virtual sets its own risk: the gate keeps only what the account itself
//                  needs (an entry order with shares and a price, not against the ticker's opposite side, the market
//                  open) and the cash / buying power. The plan check and the daily AI cost cap are in the model.
// LIVE HOOK: paper / live trading adds its live limits (live_limits, the required broker stop) to the Rules path;
// gate_mode() is the one place that decides which path a core takes.
enum class GateMode { Rules, AiVirtualFree };
GateMode gate_mode(const CoreConfig &c);
const char *gate_mode_name(GateMode m);

// The day's flatten minutes (US Eastern minutes of `day`, from the one calendar; CHANGELOG A122, A125, A152):
//   regular_flatten_minute  every core: min(flatten_at, the close - 5) (15:55; 12:55 on an early close day). The owner
//                           chose 12/20 to flatten before the bell (A152 undoes A122's hold into the post-market)
//   post_flatten_minute     extended_hours on: post_flatten_at (its post-session entries), kept at the same distance
//                           before the post session's end (19:55 -> 16:55 on an early close day, post ends 17:00);
//                           off: -1
int regular_flatten_minute(const TradeSettings &t, const cal::Date &day);
int post_flatten_minute(const TradeSettings &t, const cal::Date &day);

// The minute from which a rules core opens nothing more in the regular / the post session: entry_end and
// post_entry_end. On an early close day the entry end keeps its distance to that day's flatten, 30 minutes at most
// (15:30 and 15:55 -> 12:30 and 12:55; 19:30 and 19:55 -> 16:30 and 16:55), so nothing is bought only to be sold at
// the flatten (A492). An entry_end that is earlier anyway stays. The AI's own path (AiVirtualFree) has no window
int regular_entry_end_minute(const TradeSettings &t, const cal::Date &day);
int post_entry_end_minute(const TradeSettings &t, const cal::Date &day);   // extended_hours off: -1

// The risk gate: "" when the entry may go, else the reason. Pure (no state change): tests call it directly.
// Entries are buys (a long) and short sales. Each core's gate reads only its own books: a short is limited by
// short_max_positions, a long by max_open_positions; exposure, cash and the day's loss limits count both sides.
std::string risk_check(const TradeSettings &t, const OrderIntent &o, const DayState &day,
                       const std::vector<const Order *> &open_orders, Ts now, GateMode mode = GateMode::Rules);

// A214: what the 1 minute bar cache holds for one symbol in [from, to): bars, and their dollar volume (close x
// volume). known false: no bar file was ever read for it (the floor then does not apply)
struct Liquidity {
  bool known = false;
  int bars = 0;
  Money dollars = 0;
};
// Where the liquidity floor's counts come from (the manager: the 1 minute cache it reads, every answer kept in the
// core's inputs.jsonl so a restart's replay answers the same; replays of recorded days set none)
class LiquiditySource {
public:
  virtual ~LiquiditySource() = default;
  virtual Liquidity get(const std::string &symbol, Ts from, Ts to) = 0;
};
// Level 2 (docs/level2.md): one book reading of a symbol, derived numbers only (the broker's terms: no price, size or
// level of the book is kept). ratio: all bid shares / all ask shares of the read (the old OSA's full_book);
// near_ratio: the bid shares within 2 % under the best bid / the ask shares within 2 % over the best ask; spread_pct:
// 100 * (ask - bid) / mid. known false: no fresh book (why says so)
struct BookRead {
  bool known = false;
  std::string why;            // known false: "no book read", "stale: 300 s old", ...
  Ts t = 0;                   // when it was read
  int age_sec = 0;
  double ratio = 0, near_ratio = 0, spread_pct = 0;
  std::string full_book, imbalance, spread;   // the old OSA's buckets
  bool wall_above = false, wall_below = false;
};
J book_read_json(const BookRead &b);
BookRead book_read_from_json(const J &j);
// Where a core's book readings come from (the manager: the depth job's file, every answer kept in the core's
// inputs.jsonl so a restart's replay answers the same; replays of recorded days set none: no book)
class Level2Source {
public:
  virtual ~Level2Source() = default;
  virtual BookRead get(const std::string &symbol, Ts now, int max_age_sec) = 0;
  // 12/24: an entry refused for no fresh book (XRX 13:07-13:21, RGP 05:27-07:12 on public_l2, never read since the
  // depth job read the day list in turn): the symbol is asked for (the wanted list, level2_book.h). Default: nothing
  virtual void want(const std::string & /*symbol*/, Ts /*now*/) {}
};
// The Level 2 entry check (level2_mode, docs/level2.md): "" passes; else why it would refuse
std::string level2_check(const TradeSettings &t, Side side, const BookRead &b);
// H18: the news veto's answer for a long entry (news_veto, news_veto_hours, news_stale_policy; data/news/news_view.h):
// refuse with why, or "" (fresh and clean; with the stale policy allow, why says the news was stale). The manager
// answers from the news store and keeps every answer in the core's inputs.jsonl (a restart answers the same)
struct NewsAnswer {
  bool refuse = false;
  std::string why;
};
class NewsVetoSource {
public:
  virtual ~NewsVetoSource() = default;
  virtual NewsAnswer check(const std::string &symbol, Ts now, const TradeSettings &t) = 0;
};
// A214: the floor's check of one entry at `now` (the minute's end): "" when it may go (or the floor does not apply),
// else why. The window is the last liquidity_window_min minutes, cut at the start of now's session (04:00, 09:30, the
// close), and the floor is scaled to the part of the window inside the session (rounded up for bars).
std::string liquidity_floor_check(const TradeSettings &t, const Liquidity &l, int window_min);
// the window [from, to) of an entry at `now`, and its minutes
int liquidity_window(const TradeSettings &t, Ts now, Ts &from, Ts &to);

class Session {
public:
  // folder: where the journal and decisions go ("" = keep nothing on disk, for tests)
  Session(const CoreConfig &cfg, std::string folder, cal::Date day);

  // Entry buys and short sales go through risk_check; exits (sells, covers) are checked against the shares held
  SubmitResult submit(const OrderIntent &o, Ts now);
  bool cancel(std::uint64_t id, Ts now, const std::string &why = "");
  // One finished bar: the broker's fills applied to the books (returned for the strategy)
  std::vector<Fill> on_bar(const std::string &symbol, const Bar &bar);
  // a virtual core's max_daily_loss reached with its open positions' P/L (logged, not refused); null: not reached
  const J &open_loss() const { return open_loss_; }
  // things the owner is told once (key, text): the manager raises each as an alert, keyed with the core and the day
  void flag(const std::string &key, const std::string &text) { flags_.push_back({key, text}); }
  std::vector<std::pair<std::string, std::string>> take_flags() {
    std::vector<std::pair<std::string, std::string>> f;
    f.swap(flags_);
    return f;
  }
  // A191: after an entry filled in `bar`, its just placed exit stops checked on the same bar (VirtualBroker::
  // stops_on_fill_bar); virtual only (PROD's fills come from the broker)
  std::vector<Fill> stops_on_fill_bar(const std::string &symbol, const Bar &bar);
  // A199: a bar that landed after its minute was traded: its exits only (VirtualBroker::exits_on_late_bar); virtual
  // only. The bar is not added to the book (the strategy saw its minute without it).
  std::vector<Fill> exits_on_late_bar(const std::string &symbol, const Bar &bar);
  // A214: a held symbol with no 1 minute bar in the minute starting at `start`: its exits checked against the quote
  // (VirtualBroker::exits_on_quote; the fills journaled with "exit_via" quote_stop / quote_target and the quote
  // used), and one "quote_check" decision. A222: a carried long's next-bar sale (tag "carried", A201) sells at the
  // bid of the first usable quote ("exit_via" quote_carried), a carried short's cover buys at the ask. A PROD core (a venue): nothing is filled here (its broker holds the
  // orders); the fills the quote would make go to `would` and are journaled "quote_exit_alert" (the manager alerts).
  std::vector<Fill> exits_on_quote(const Quote &q, Ts start, std::vector<Fill> *would = nullptr);
  // Cancel every open order, sell every position and cover every short at the market (the next bar's open)
  void flatten(Ts now, const std::string &why);
  // The day's end; a snapshot is written. In virtual nothing is closed at a made-up price: a long or a short still
  // held is journaled "held_at_day_end" and "carry_out" and closed at the next session's first real price (A201). D47:
  // an AI core in virtual (GateMode::AiVirtualFree, no venue) keeps its longs: each is journaled "carry_out" (with
  // plans[symbol], the model's levels) for the next session. PROD: "held_at_day_end" only (the broker has them).
  void end_of_day(Ts now, const std::map<std::string, Px> &last, const std::map<std::string, J> &plans = {});
  // D47: the positions carried in from the last session, at the day's start (journaled "carry_in"; recover() applies
  // them again)
  void carry_in(const std::vector<Carry> &in, Ts now);
  void decision(const J &record, Ts now);
  // Where the day's records come from. "" (the manager's live day, the default): nothing added. Otherwise every
  // journal.jsonl and decisions.jsonl record gets "origin": <it> ("replay": `osa replay` / run_day, a recorded-day
  // manager run). The site export never publishes a day with such a record (the owner 12/15: replay data is never
  // published; site_export.h)
  void set_origin(std::string o) { origin_ = std::move(o); }
  const std::string &origin() const { return origin_; }

  const DayState &day_state() const { return st_; }
  const CoreConfig &config() const { return cfg_; }
  void set_config(const CoreConfig &c) {
    bool prod = cfg_.production;   // set by the manager (set_production), not by core.json
    cfg_ = c;
    cfg_.production = prod;
  }
  // Whether this core is the production core (cores/registry.json, read by the manager each cycle): an AI core in
  // PROD trades on the rules gate even in virtual (gate_mode)
  void set_production(bool p) { cfg_.production = p; }
  // A changed core.json picked up at the start of a cycle: swapped in, the change journaled ("config" record with
  // every changed key). A virtual_cash change moves the cash by the difference.
  void apply_config(const CoreConfig &c, const J &changes, Ts now, const std::string &detail = "");
  const Broker &broker() const { return broker_; }
  Qty held(const std::string &s) const;
  Qty held_short(const std::string &s) const;   // shares sold short and not yet covered
  std::vector<const Order *> open_orders(const std::string &s = "") const { return broker_.open_orders(s); }
  cal::Date day() const { return day_; }
  std::string journal_path() const;
  const std::string &folder() const { return folder_; }   // the day folder ("" = nothing kept on disk)
  int refusals() const { return refusals_; }
  // The outer entry guards (replaced as a whole; [] = none)
  void set_entry_guards(std::vector<EntryGuard> g) { guards_ = std::move(g); }
  const std::vector<EntryGuard> &entry_guards() const { return guards_; }   // refusals journaled (a repeat of the same one is not)
  // A485: what the owner set by hand today (owner_controls.h); kept through recover() (a restart applies the requests again)
  OwnerControls &owner() { return owner_; }
  const OwnerControls &owner() const { return owner_; }
  // An enforced guard with cancel_working (HALT) cancels the working entries too, from its time on (virtual cores:
  // the day runner calls it each minute; a PROD core's LiveGuard cancels them at its broker)
  void cancel_guarded_entries(Ts now);
  // The day's major macro events (macro_calendar.h): with settings.pause_on_major_event (read from the config in use,
  // so a change applies on the next cycle) an entry inside an event's pause window is refused "macro_pause: ...";
  // exits are never held back. [] = none (no calendar, or a refused one)
  void set_macro_events(std::vector<MacroEvent> major) { macro_ = std::move(major); }
  const std::vector<MacroEvent> &macro_events() const { return macro_; }
  // The day's borrow facts (BorrowFacts; nullptr until the manager sets them = no check, as on the days before them).
  // From settings.shortable_check_since a rules core's short sale is refused "not shortable at the broker" (unless
  // settings.allow_locate_shorts); "unknown" (no list of the day) refuses nothing; every short entry's status is written once a symbol a day
  void set_borrow(std::shared_ptr<const BorrowFacts> b) { borrow_ = std::move(b); }
  // Where the options lean comes from (options_lean.h; not owned, nullptr = none: every lean is absent). With
  // settings.options_lean_filter an entry against a present lean is refused "options_lean: ..." (a long when
  // bearish, a short when bullish); an absent lean never refuses
  void set_options_lean(OptionsLeanSource *s) { lean_ = s; }
  OptionsLean options_lean(const std::string &symbol, Ts now) const;
  // The per-ticker exposure cap across cores (ticker_cap.h; not owned, nullptr = none). A rules core's new entry
  // over a cap: one "ticker_cap" decision per symbol; refused only in enforce mode. AI cores are never checked.
  void set_ticker_cap(TickerCapSource *s) { cap_ = s; }
  // A214: the liquidity floor's source (not owned, nullptr = none: the floor does not apply). Rules cores only (an
  // AI core sets its own risk), with settings.liquidity_floor
  void set_liquidity(LiquiditySource *s) { liq_ = s; }
  void set_fill_rules(std::vector<FillRules> r) { broker_.set_fill_rules(std::move(r)); }   // A435: the virtual fills
  void set_news_veto(NewsVetoSource *s) { news_ = s; }   // H18
  void set_halts(HaltSource *s) { halts_ = s; }   // A493 (halts.h; not owned, nullptr = none known)
  Halt halt(const std::string &symbol, Ts now) const { return halts_ ? halts_->get(symbol, now) : Halt(); }
  void set_level2(Level2Source *s) { l2_ = s; }   // Level 2 (docs/level2.md)
  // this core's exposure in a ticker: the cost held (long and short) and its working entry orders
  Money exposure(const std::string &symbol) const;
  // symbols over a cap today: shadow_would_refuse / refused (enforce)
  J ticker_cap_status() const;

  // Rebuild the books and the open orders from journal.jsonl (a restart in the same day)
  bool recover(std::string *why = nullptr);

  // PROD (order_venue.h): orders go to the venue, fills come from it. Unset (virtual) nothing of this is used.
  void set_venue(OrderVenue *v) { venue_ = v; }
  OrderVenue *venue() const { return venue_; }
  // The start of a cycle: the venue's poll (its fills, for the strategy); nothing in virtual
  std::vector<Fill> cycle(Ts now, const std::map<std::string, Px> &last);
  // A fill the broker reported for a booked order (final: the order is done). ok false when the id is unknown.
  Fill external_fill(std::uint64_t id, Qty qty, Px price, Ts t, bool final, bool *ok = nullptr);
  // The broker ended a booked order without (more) fills: cancelled, rejected, expired
  void external_end(std::uint64_t id, const std::string &why, Ts now);
  // A line for the journal from the venue (alerts, reconcile results)
  void note(const J &record, Ts now) { journal(record, now); }

private:
  void apply_fill(Fill f);
  std::vector<Fill> take_fills(const std::string &symbol, const Bar &bar, std::vector<Fill> raw, const char *note);
  void apply_short_fill(const Fill &f);
  void book_carry(const Carry &c);   // a carried-in position into the books (carry_in, recover)
  void journal(J rec, Ts now);

  CoreConfig cfg_;
  std::string folder_;
  cal::Date day_;
  VirtualBroker broker_;
  DayState st_;
  bool day_ended_ = false;   // the day end (snapshot) is written, or recovered from the journal
  // A458: a closing sale or cover the broker refused (PROD): tried again each cycle until the shares are gone
  void must_close(const OrderIntent &o, const std::string &why, Ts now);
  void retry_closes(Ts now);
  struct MustClose { OrderIntent o; int tries = 0; };
  std::map<std::string, MustClose> must_close_;
  int refusals_ = 0;
  std::string origin_;
  std::map<std::string, std::string> last_refusal_;   // symbol|purpose -> the last refusal journaled
  OrderVenue *venue_ = nullptr;                       // PROD only (not owned)
  bool refuse(const OrderIntent &o, const std::string &reason, Ts now);
  std::vector<EntryGuard> guards_;
  OwnerControls owner_;
  std::set<std::string> guard_noted_;   // kind|symbol with its entry_guard decision written
  std::vector<MacroEvent> macro_;
  std::shared_ptr<const BorrowFacts> borrow_;
  std::set<std::string> borrow_noted_;   // symbol|status pairs with their "borrow" decision written today
  OptionsLeanSource *lean_ = nullptr;
  TickerCapSource *cap_ = nullptr;
  LiquiditySource *liq_ = nullptr;
  NewsVetoSource *news_ = nullptr;   // H18
  HaltSource *halts_ = nullptr;      // A493
  std::set<std::string> news_noted_;
  std::set<std::string> liq_noted_;   // symbols with their liquidity_floor decision written
  Level2Source *l2_ = nullptr;        // Level 2 (docs/level2.md)
  std::set<std::string> l2_noted_;    // symbol|verdict with its level2 decision written
  std::set<std::string> cap_noted_;   // symbols with their ticker_cap decision written
  std::map<std::string, Px> marks_;   // each symbol's last bar close
  J open_loss_;                        // the virtual daily loss with open P/L, once a day (null: not reached)
  std::vector<std::pair<std::string, std::string>> flags_;   // to alert (take_flags)
  int cap_shadow_ = 0, cap_refused_ = 0;
};

// The cash a short holds beyond its own proceeds: (short_margin_pct - 100)% of the sale value
Money short_reserve(Money value, double margin_pct);

J fill_json(const Fill &f);
J order_json(const Order &o);

}  // namespace osa

#endif
