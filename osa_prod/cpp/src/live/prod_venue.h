// SPDX-License-Identifier: GPL-3.0-or-later
// prod_venue.h: a PROD core's broker account as its order venue (order_venue.h), on ooa_prod's broker_venue.h
// design. The broker is the truth in paper / live:
//   send    the order gets a deterministic client order id (core, day, symbol, leg tag, sequence: the same decision
//           replayed after a restart gets the same id). The id is written to <day>/broker_orders.json and the
//           attempt to the shared broker log BEFORE the place; an id already there is looked up at the broker and
//           adopted, never sent again. A place that fails as infra may have been taken: the order stays booked
//           and is read again; unknown at the broker after 3 reads, it ends.
//   poll    each cycle: every working order is read by its id; new fills (partial or full) go into the Session
//           journal (Session::external_fill), ends (cancelled, rejected, expired) close the booked order; then the
//           account's positions are compared with the books: a difference seen twice in a row writes an alert and
//           blocks new entries until it clears; then the LiveGuard's cycle (breaker, resting stops, HALT); the
//           owner's live switch turned off blocks new entries at once.
//   start   one PROD core per broker account (api + mode): <root>/brokers/<api>/<mode>/account.lock is held for
//           the venue's life (the reconcile compares the whole account with this core's books).
//   ext     a market order outside the regular session (a flatten, an exit, the guard's sale) goes as a limit with
//           extended hours on, priced by ext_exit.h from the last price and the core's ext_exit settings; while it
//           works it is re-priced (the broker's replace) down the ladder, at most once per ladder_sec, ending with
//           the final marketable limit by the session's end (the old OSA's limit flatten). Its step is kept in
//           broker_orders.json, so a restart continues the ladder.
// No quote is ever asked: the guard and the books use the core's own bars.
#ifndef OSA_PROD_VENUE_H
#define OSA_PROD_VENUE_H

#include <functional>
#include <map>
#include <memory>
#include <string>

#include "api_broker.h"
#include "api_https.h"
#include "live_guard.h"
#include "live_limits.h"

namespace osa {

// "op" + yymmdd + 4 hex of the core + symbol + tag + sequence (1-32 of [A-Za-z0-9]; a long one is hashed)
std::string client_order_id(const std::string &core, const cal::Date &day, const std::string &symbol, const std::string &tag, int seq);

struct VenueOptions {
  std::string root;         // $OSA_PROD_DATA
  std::string folder;       // the core's day folder ("" = no files: tests)
  std::function<Ts()> clock;   // the real time; empty = no check of replayed minutes (tests)
  int reconcile_confirm = 2;   // a positions difference seen this many polls in a row blocks entries
};

class ProdVenue : public OrderVenue {
public:
  ProdVenue(const CoreConfig &cfg, std::unique_ptr<brokerapi::ApiBroker> broker, const ProdLimits &limits, VenueOptions o);
  ~ProdVenue() override;
  // "" when ready; else why the core can't run on this account. replaying: the manager re-runs the day's minutes
  // (ids repeat and are adopted); else the sequences continue after the ids already used today.
  std::string start(Session &s, bool replaying);
  std::string pre_submit(const OrderIntent &o, const Session &s, Ts now) override;
  std::string send(const Order &o, Session &s, Ts now) override;
  bool cancel(const Order &o, Session &s, Ts now) override;
  std::vector<Fill> poll(Session &s, Ts now, const std::map<std::string, Px> &last) override;
  std::string describe() const override;
  LiveGuard &guard() { return *guard_; }
  brokerapi::ApiBroker &broker() { return *b_; }
  std::string cid_of(std::uint64_t session_id) const;
  int sends() const { return sends_; }   // places that reached the adapter (tests)

private:
  struct Track {
    std::string cid;
    std::uint64_t id = 0;
    double filled = 0, cost = 0;   // what the session has been told
    bool unknown = false;          // the place's answer was lost
    int not_found = 0;
    bool unpriced = false;         // filled at the broker, no price known yet (A452): read again, never ended
    // an exit sent outside the regular session as a limit (ext_exit.h): its ladder
    bool ext = false;
    Side side = Side::Sell;
    std::string symbol;
    int step = 0;                  // the ladder step its limit is at (>= ladder_pct.size(): the final one)
    Ts stepped = 0;                // when it was priced last
    Px limit = 0;                  // the limit at the broker
  };
  void save_ids() const;
  void reconcile(Session &s, Ts now);
  // The extended-hours exits still working, re-priced on the ladder (ext_exit.h; the old OSA flatten_ladder)
  void reprice_ext(Session &s, Ts now);
  J ext_json(const Track &t) const;
  void read_one(Session &s, Track &t, Ts now, std::vector<Fill> &out);
  bool book_fills(Session &s, Track &t, const brokerapi::OrderStatus &st, Ts now, std::vector<Fill> &out);   // true: filled
  CoreConfig cfg_;
  std::unique_ptr<brokerapi::ApiBroker> b_;
  std::unique_ptr<LiveGuard> guard_;
  VenueOptions o_;
  cal::Date day_;
  std::string account_;
  int lock_fd_ = -1;
  std::map<std::string, J> ids_;                // cid -> {id, symbol, tag, state, broker_id}
  std::map<std::string, int> seq_;              // symbol|tag -> next sequence
  std::map<std::uint64_t, Track> tracks_;       // working orders by session id
  int mismatch_ = 0;
  std::map<std::string, Px> last_;              // the last price of each symbol seen by poll (extended-hours exits)
  std::map<std::string, Px> reg_close_;         // the last price seen in the regular session (the prior close of
                                                // an extended-hours exit's band floor)
  int sends_ = 0;
  std::vector<Fill> owed_;                      // A453: fills booked while an order was being cancelled: handed to the
                                                // strategy by the next poll (it places their stop and target)
  bool replaying_ = false;                      // the day's minutes are being run again (a restart)
};

// A PROD core whose broker account can't be used (no key, no paper account, the account held by another core): it
// stays on its books but sends nothing and opens nothing (never a silent fall back to the virtual broker)
class RefusedVenue : public OrderVenue {
public:
  explicit RefusedVenue(std::string why) : why_(std::move(why)) {}
  std::string pre_submit(const OrderIntent &, const Session &, Ts) override { return "PROD refused: " + why_; }
  std::string send(const Order &, Session &, Ts) override { return "PROD refused: " + why_; }
  bool cancel(const Order &, Session &, Ts) override { return true; }
  std::vector<Fill> poll(Session &, Ts, const std::map<std::string, Px> &) override { return {}; }
  std::string describe() const override { return "refused: " + why_; }

private:
  std::string why_;
};

// The gate's choice for a core (prod_gate): no venue (the VirtualBroker), a ProdVenue on its broker account, or a
// refusal (error: the core does not run; never a silent fall back to virtual for a PROD core whose broker can't be
// made)
using BrokerMaker = std::function<std::unique_ptr<brokerapi::ApiBroker>(const std::string &api, brokerapi::Mode mode)>;
struct VenueChoice {
  ProdDecision decision;
  std::unique_ptr<ProdVenue> venue;
  std::string error;
};
// maker: empty = make_api_broker with this process's environment; the REST brokers (those with HTTPS hosts) get
// venue_transport, the bridge broker its bridge. Nothing is sent unless etc/broker_network.json is enabled and the
// core's PROD conditions hold for the mode at the time of each call (api_https.h).
VenueChoice make_order_venue(const CoreConfig &cfg, const std::string &root, const std::string &folder, const std::string &repo,
                             BrokerMaker maker = nullptr);

// The HTTPS transport of a PROD core's REST broker: the network switch (repo / data root) and prod_net_check(cfg,
// root) before every attempt; one redacted line per attempt in <root>/brokers/<api>/<mode>/https_calls.jsonl.
// o: tests set the loopback mock (port, test CA); the PROD venue uses the defaults.
brokerapi::Transport venue_transport(const CoreConfig &cfg, const std::string &root, const std::string &repo, const std::string &api,
                                     brokerapi::Mode mode, brokerapi::HttpsOptions o = brokerapi::HttpsOptions());

}  // namespace osa

#endif
