// SPDX-License-Identifier: GPL-3.0-or-later
// hold_book.h: a hold core's book: the account and the positions it carries from day to day (TAM swing holds,
// FAM long holds). Unlike the SIP Session (one day, flat at the close) nothing is sold at the close: cash, shares,
// their cost and the stops stay until a plan's own exit sells them.
//
// Orders are DAY orders on the one VirtualBroker (cpp/src/broker), filled on the day's DAILY bar: the morning step
// places them (placed before 09:30, so they work on that day's bar), the evening step fills them on the finished
// bar and cancels the rest. The broker's careful order in one bar applies: market, buys, sell stops, sell limits.
// A stop or market sell sells every share held; a target sells at most what is left (a stop that sold everything
// leaves nothing for a target touched the same day).
//
// Every buy goes through hold_check (the hold's money gate): max_exposure (cost held + working buys + this buy)
// and cash (cash - working buys must pay for it). Equity = cash + every share at its last close (the mark).
//
// Files (folder = <data>/cores/<name>/hold/), see hold_manager.h for who writes them:
//   book.json      the book after the last step (atomic replace); rebuilt from steps.jsonl when it is missing,
//                  unreadable or behind
//   journal.jsonl  what happened: adopt, skip, order, fill, cancel, refusal, stop_level, exit, retire, equity
#ifndef OSA_HOLD_BOOK_H
#define OSA_HOLD_BOOK_H

#include <map>
#include <set>
#include <string>
#include <vector>

#include "owner_controls.h"
#include "broker.h"
#include "hold_plans.h"
#include "settings.h"

namespace osa {

constexpr Px kNoStop = -1;

struct HoldPosition {
  HoldPlan plan;               // the plan's levels as adopted (targets, adds, stop, dates)
  bool open = false;           // false: waiting for its entry; true: shares were bought
  Qty shares = 0;
  Money cost = 0;              // what the shares held cost
  Money invested = 0;          // every buy
  Money proceeds = 0;          // every sell
  Money realized = 0;          // proceeds - the cost of the shares sold
  Qty bought = 0;              // every share bought (trade_memory: the entry price = invested / bought)
  Px stop = 0;                 // the stop now (raised to the cost after Sell 1 on TAM)
  Px ai_stop = 0;              // the hold AI's own stop in place of the plan's (A463; 0: none, kNoStop: it took the stop away). The plan keeps its own, so the risk taken is known
  std::string adopted, entered;   // days
  std::set<std::string> filled;   // legs filled: e a1 a2 ... t1 t2 t3
  std::string exiting;         // why it sells everything at the next open ("" = not exiting)
  std::vector<std::string> dividends;   // the ex dates of the dividends it was paid (A439)
  Px exit_limit = 0;           // the owner's sell limit: the exit is a DAY limit each day, the stop still works (0 = at the market)
  bool selling_at_market() const { return !exiting.empty() && exit_limit == 0; }
  std::vector<std::string> splits;   // the ex dates of the splits its shares already carry (A433)
  std::string sold_by;         // the fill that sold its last share (for the close reason)
  bool target_sold() const;
  // A short (A470): `shares` borrowed and sold, `cost` what they were sold for. That much of the cash is set aside against
  // them (as a buy would spend it); covering gives it back with the gain or the loss
  bool is_short() const { return plan.is_short; }
  Money value_at(Px price) const { return is_short() ? 2 * cost - price * shares : price * shares; }
  Px avg() const { return shares > 0 ? cost / shares : 0; }
};

// the position is owed the dividend on `today` (held since before the ex date, not paid yet)
bool dividend_due(const HoldPosition &p, const Dividend &d, const std::string &today);

struct ClosedHold {
  std::string plan_id, symbol, adopted, closed, reason;
  Money invested = 0, realized = 0;
  std::string entered, setup;   // the day of the first buy ("" never bought); the AI plan's setup (hold_ai)
  bool ai = false;
  Money risk = 0;               // what the stop risked: invested x (1 - stop / entry), 0 with no stop (the R multiple)
  // for trade_memory (a rules hold): the plan's rating and score, the shares bought (0: not known, a book written
  // before they were kept)
  std::string rating;
  double score = 0;
  Qty bought = 0;
  bool is_short = false;
  std::string borrow;           // a short: HoldPlan::borrow
};

struct HoldState {
  Money cash = 0;
  std::map<std::string, HoldPosition> positions;   // by plan id
  std::vector<ClosedHold> closed;                  // oldest first
  std::map<std::string, std::string> skipped;      // plan id -> why it was not adopted
  // the owner's manual buy tickets not adopted yet (by id): the next morning step offers them to the model with the
  // plan book's plans (hold_manager.cpp); adopted, skipped, expired or cancelled ones leave this list
  std::map<std::string, HoldPlan> tickets;
  std::map<std::string, Px> marks;                 // symbol -> its last close
  std::string last_open, last_close;               // the days of the last morning / evening step
  // The day in steps (A467; all set by apply(), so a rebuild gives the same)
  std::string last_start;                          // the day whose start step (09:30: the held shares' orders) ran
  Ts last_bars = 0, last_trade = 0;                // the last step that fed 5-minute bars / the last trading pass
  std::map<std::string, std::pair<Ts, Px>> fed;    // symbol -> its last 5-minute bar given to the book today, its close
  std::set<std::string> weekly_done;               // the symbols whose FAM weekly close was checked today
  std::set<std::string> said;                      // what the journal says once a day (a refusal, a wait, a HALT)
  OwnerControls owner;                             // A485: what the owner set by hand, until lifted
  long long steps = 0;                             // step records applied
  std::string ai_day;                              // hold_ai: the day of ai_cost ...
  double ai_cost = 0;                              // ... and what its AI calls cost that day (the cost cap)
};

// A fill as the book applied it (qty = the shares that really changed hands)
struct HoldFill {
  std::string plan_id;
  Fill fill;
};

// The money gate for a buy of `cost`: "" when it may go, else why not. Pure: tests call it directly.
// capped false (hold_ai in virtual, D18, settings.h hold_capped): the cash only, no max_exposure
std::string hold_check(const HoldSettings &s, const HoldState &st, Money working_buys, Money cost, bool capped = true);

class HoldBook {
public:
  explicit HoldBook(const HoldSettings &s);
  // where journal records go ("" = nowhere)
  void set_journal(const std::string &path) { journal_ = path; }
  void journal(J rec, Ts now);
  // the same, once a day for one key (the trading passes repeat what the first one found)
  void journal_once(const std::string &key, const J &rec, Ts now) {
    if(st_.said.insert(key).second) journal(rec, now);
  }

  const HoldState &state() const { return st_; }
  HoldState &state() { return st_; }
  const HoldSettings &settings() const { return s_; }
  // new settings from core.json: a virtual_cash change moves the cash by the difference
  void apply_settings(const HoldSettings &s, Ts now);

  // ---- positions ----
  void adopt(const HoldPlan &p, Ts now);
  void skip(const HoldPlan &p, const std::string &why, Ts now);
  void retire(const std::string &plan_id, const std::string &why, Ts now);
  void set_stop(const std::string &plan_id, Px stop, const std::string &why, Ts now);
  // at: when it sells ("the next open", or "now" for an exit sold inside the step)
  void set_exit(const std::string &plan_id, const std::string &why, Ts now, const std::string &at = "the next open", Px limit = 0);
  // The hold AI's change of a held position (A463, plan_adjust): one entry of the decision's "adjust" list. Only the
  // careful way: the stop up (and under the last price), a target down (or a first one), the max hold earlier. Each
  // part stands alone; what is not taken is journaled with why. The position's changed parts are journaled ("adjust")
  void adjust(const std::string &plan_id, const J &want, Ts now);
  // The same entry since A468 (rules 4: the AI sets its own rules): any stop under the last price or "none", when it is
  // checked ("stop_check"), the targets not sold yet replaced by its list ([] = none), any last day or "none"
  J change(const std::string &plan_id, const J &want, Ts now);   // {"changed": {...}, "not_taken": [...]} (null: not there)
  bool mine(const std::string &plan_id) const;   // held, waiting, closed or skipped
  int open_count() const { return static_cast<int>(st_.positions.size()); }

  // ---- stock splits (A433) ----
  // The morning step, once the DAY orders of an earlier day are cancelled and before the day's marks and orders: every
  // split whose ex date is `day` or before it, on the positions (shares bought before the ex date, the plan's prices,
  // the stop), the waiting tickets and the last mark. What the shares cost does not change; a part of a share is paid
  // in cash at the new price. Each split is applied once (the ex dates are kept in the position and its plan).
  // The number of positions and tickets changed.
  int apply_splits(const std::vector<Split> &splits, const cal::Date &day, Ts now);
  int apply_dividends(const std::vector<Dividend> &list, const cal::Date &day, Ts now);   // A439: how many were paid

  // ---- orders (today's DAY orders) ----
  // an entry (a short plan: a short sale) or add buy through hold_check; false (journaled refusal) when refused
  bool buy(const std::string &plan_id, const std::string &leg, Qty qty, Px limit, Ts now, bool capped = true);
  // sells shares held (a short: buys them back)
  bool sell(const std::string &plan_id, const std::string &leg, OrderType type, Qty qty, Px price, Purpose purpose, Ts now);
  // A485: the size of a new buy or short of this plan after the owner's size control (a manual ticket's own size stays)
  Qty sized(const HoldPlan &p, Qty qty) const { return p.manual ? qty : st_.owner.sized(p.symbol, qty); }
  void cancel_all(Ts now, const std::string &why);
  // every working order of one plan cancelled (journaled when there was one)
  void cancel_plan_orders(const std::string &plan_id, const std::string &why, Ts now);
  // the plan's working order of a leg (nullptr: none)
  const Order *working(const std::string &plan_id, const std::string &leg) const;
  // the plan's working target orders cancelled: they are placed again for the shares held now (A467)
  void cancel_plan_targets(const std::string &plan_id, const std::string &why, Ts now);
  // the plan's working stop order cancelled (the AI took the stop away)
  void cancel_plan_stop(const std::string &plan_id, const std::string &why, Ts now);
  // the plan's working buy orders cancelled (journaled when there was one)
  void cancel_plan_buys(const std::string &plan_id, const std::string &why, Ts now);
  // the plan's working stop order moved to `stop`, working from `from` (nothing when it has none), for `qty` shares (0: those held)
  void replace_stop(const std::string &plan_id, Px stop, Ts from, Qty qty = 0);
  std::vector<const Order *> open_orders(const std::string &symbol = "") const { return broker_.open_orders(symbol); }
  Money working_buys() const;
  // the day's bar of a symbol: its orders filled, the fills applied (in fill order)
  std::vector<HoldFill> on_bar(const std::string &symbol, const Bar &bar);
  void set_fill_rules(std::vector<FillRules> r) { fills_ = std::move(r); }

  // ---- money ----
  void mark(const std::string &symbol, Px close) { st_.marks[symbol] = close; }
  Px mark_of(const std::string &symbol) const;
  Money holdings_value() const;   // every share at its mark (at its cost when there is no mark yet)
  Money equity() const { return st_.cash + holdings_value(); }
  Money realized() const;         // closed + open positions' realized
  J equity_json() const;

  // ---- persistence ----
  J to_json() const;
  bool from_json(const J &j, std::string *why);

private:
  HoldSettings s_;
  HoldState st_;
  VirtualBroker broker_;
  std::vector<FillRules> fills_;   // A435: from the step record, never kept in book.json
  std::map<std::uint64_t, std::string> order_plan_;   // order id -> plan id
  std::string journal_;
};

// what a record of a short says of its shares: "easy to borrow, no fee charged" ... "borrow not checked, no fee charged"
std::string borrow_words(const std::string &borrow);

J hold_position_json(const HoldPosition &p);

}  // namespace osa

#endif
