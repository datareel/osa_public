// SPDX-License-Identifier: GPL-3.0-or-later
#include "prod_venue.h"

#include <fcntl.h>
#include <sys/file.h>
#include <unistd.h>

#include <cmath>
#include <cstdlib>
#include <ctime>
#include <filesystem>

#include "feeds_registry.h"
#include "api_registry.h"
#include "audit.h"
#include "broker_switches.h"
#include "core_host.h"
#include "ext_exit.h"

namespace fs = std::filesystem;
namespace ba = osa::brokerapi;

namespace osa {

namespace {
std::string clean(const std::string &s, size_t max) {
  std::string out;
  for(char c : s)
    if(std::isalnum(static_cast<unsigned char>(c))) out += c;
  return out.substr(0, max);
}
std::string hex(std::uint64_t v, int n) {
  static const char *d = "0123456789abcdef";
  std::string s;
  for(int i = 0; i < n; i++) s = d[(v >> (4 * i)) & 15] + s;
  return s;
}
}  // namespace

std::string client_order_id(const std::string &core, const cal::Date &day, const std::string &symbol, const std::string &tag, int seq) {
  std::string iso = cal::iso(day);   // YYYY-MM-DD
  std::string ymd = iso.substr(2, 2) + iso.substr(5, 2) + iso.substr(8, 2);
  std::string head = "op" + ymd + hex(content_hash(core), 4);
  std::string cid = head + clean(symbol, 10) + clean(tag, 8) + "n" + std::to_string(seq);
  if(cid.size() > 32) cid = head + hex(content_hash(symbol + "|" + tag), 12) + "n" + std::to_string(seq);
  return cid.substr(0, 32);
}

ProdVenue::ProdVenue(const CoreConfig &cfg, std::unique_ptr<ba::ApiBroker> broker, const ProdLimits &limits, VenueOptions o)
    : cfg_(cfg), b_(std::move(broker)), o_(std::move(o)) {
  account_ = b_->api() + "/" + ba::mode_name(b_->mode());
  GuardOptions g;
  g.root = o_.root;
  g.core = cfg.name;
  g.account = account_;
  g.state_path = o_.folder.empty() ? "" : (fs::path(o_.folder) / "live_guard.json").string();
  g.limits = limits;
  g.stops_outside_regular = b_->caps().stops_outside_regular;
  g.cfg = cfg;
  guard_ = std::make_unique<LiveGuard>(g);
}

ProdVenue::~ProdVenue() {
  if(lock_fd_ >= 0) ::close(lock_fd_);
}

std::string ProdVenue::describe() const { return b_->describe(); }

void ProdVenue::save_ids() const {
  if(o_.folder.empty()) return;
  J j = J::object();
  for(const auto &kv : ids_) j[kv.first] = kv.second;
  if(!atomic_write((fs::path(o_.folder) / "broker_orders.json").string(), j.dump(1) + "\n"))
    throw ba::BrokerError("can't write the order ids file", "config");
}

std::string ProdVenue::cid_of(std::uint64_t id) const {
  for(const auto &kv : ids_)
    if(kv.second.value("id", std::uint64_t(0)) == id) return kv.first;
  return "";
}

std::string ProdVenue::start(Session &s, bool replaying) {
  day_ = s.day();
  replaying_ = replaying;
  if(!o_.root.empty()) {
    std::string dir = (fs::path(brokers_dir(o_.root)) / b_->api() / ba::mode_name(b_->mode())).string();
    std::error_code ec;
    fs::create_directories(dir, ec);
    lock_fd_ = ::open((dir + "/account.lock").c_str(), O_CREAT | O_RDWR | O_CLOEXEC, 0600);
    if(lock_fd_ < 0 || ::flock(lock_fd_, LOCK_EX | LOCK_NB) != 0) {
      if(lock_fd_ >= 0) ::close(lock_fd_);
      lock_fd_ = -1;
      return "another PROD core holds the " + account_ + " account (one PROD core per broker account)";
    }
  }
  J j;
  if(!o_.folder.empty() && read_json((fs::path(o_.folder) / "broker_orders.json").string(), j) && j.is_object())
    for(auto it = j.begin(); it != j.end(); ++it) ids_[it.key()] = it.value();
  if(!replaying)   // a restart that recovered the journal: new orders continue after the ids used today
    for(const auto &kv : ids_) seq_[kv.second.value("symbol", "") + "|" + kv.second.value("tag", "")]++;
  // the working orders the journal knows (a recovered session) are read again from the broker
  if(!replaying)
    for(const Order *w : s.open_orders()) {
      std::string cid = cid_of(w->id);
      if(cid.empty()) continue;
      Track t;
      t.cid = cid;
      t.id = w->id;
      const J &x = ids_[cid];
      if(x.contains("ext") && x["ext"].is_object()) {   // an extended-hours exit: its ladder continues
        const J &e = x["ext"];
        t.ext = true;
        t.side = w->in.side;
        t.symbol = w->in.symbol;
        t.step = e.value("step", 0);
        t.stepped = e.value("stepped", Ts(0));
        t.limit = e.value("limit", Px(0));
      }
      tracks_[w->id] = t;
    }
  return "";
}

std::string ProdVenue::pre_submit(const OrderIntent &o, const Session &s, Ts now) {
  // A456: cash from today's sales is not settled: a cash account may not spend it again today (the old OSA bought with settled
  // cash only)
  if(o.purpose == Purpose::Entry && o.side == Side::Buy) {
    Money free = s.day_state().cash - s.day_state().sold;
    for(const Order *w : s.open_orders())
      if(w->in.side == Side::Buy) free -= (w->in.type == OrderType::Limit ? w->in.limit : w->in.stop) * w->in.qty;
    Money cost = (o.type == OrderType::Limit ? o.limit : o.stop) * o.qty;
    if(s.day_state().sold > 0 && cost > free)
      return "not enough settled cash: " + J(dollars(cost)).dump() + " needed, " + J(dollars(std::max<Money>(free, 0))).dump() +
             " settled (" + J(dollars(s.day_state().sold)).dump() + " of today's sales settles later)";
  }
  // short sales stay virtual in this build: a PROD short needs its own review (borrow, locate, the broker's rules)
  if(o.side == Side::Short) return "a short sale is not sent to a broker in this build (shorts run virtual)";
  return guard_->check(o, s, now);
}

// Outside the regular session no broker here takes a market order (extended hours: limit orders only). A market
// order (a flatten, an exit, the guard's sale, the close of a position whose stop could not be placed) is sent there
// as a limit with extended_hours on, priced by ext_exit.h (the core's ext_exit settings: the last price less 2 % for
// a sale, plus 2 % for a buy, never past the band) and re-priced on the ladder while it works (reprice_ext).
// (Outside review 2026-12-15, finding 1 and its follow-up; the old OSA trader_flatten.inc sell_flatten / flatten_ladder.)

static ba::StockOrder to_stock(const OrderIntent &in, const std::string &cid, Ts now) {
  ba::StockOrder o;
  o.client_order_id = cid;
  o.symbol = in.symbol;
  o.side = in.side == Side::Buy || in.side == Side::Cover ? "buy" : "sell";
  o.quantity = in.qty;
  o.type = in.type == OrderType::Market ? "market" : in.type == OrderType::Stop ? "stop" : "limit";
  if(in.type == OrderType::Limit) o.limit_price = dollars(in.limit);
  if(in.type == OrderType::Stop) o.stop_price = dollars(in.stop);
  o.extended_hours = cal::session_at(now) != cal::Session::Regular && in.type == OrderType::Limit;
  return o;
}

std::string ProdVenue::send(const Order &o, Session &s, Ts now) {
  std::string key = o.in.symbol + "|" + o.in.tag;
  int seq = seq_[key]++;
  std::string cid = client_order_id(cfg_.name, s.day(), o.in.symbol, o.in.tag, seq);
  Track t;
  t.cid = cid;
  t.id = o.id;
  auto known = ids_.find(cid);
  if(known != ids_.end() && known->second.value("state", "") != "refused") {
    // already sent (a restart replaying the day): look it up at the broker, never send it again
    known->second["id"] = o.id;
    save_ids();
    try {
      b_->order(cid);
    } catch(const ba::BrokerError &e) {
      if(e.error_class == "reject") t.unknown = true;   // the earlier place may not have reached it: read again
      else if(e.error_class != "rate" && e.error_class != "infra") return std::string("adopt: ") + e.what();
    }
    tracks_[o.id] = t;
    s.note(J{{"type", "broker_adopted"}, {"id", o.id}, {"cid", cid}}, now);
    return "";
  }
  // A457: a restart that runs the day again may decide otherwise than it did live: an entry of a minute that has passed
  // is never bought now. Exits and stops still go: they protect what the broker holds
  if(replaying_ && o.in.purpose == Purpose::Entry && o_.clock && o_.clock() - now > 180) {
    seq_[key]--;
    return "an entry of a past minute (the restart runs the day again): not sent";
  }
  ba::StockOrder so = to_stock(o.in, cid, now);
  if(o.in.type == OrderType::Market && cal::session_at(now) != cal::Session::Regular) {
    auto lp = last_.find(o.in.symbol);
    if(lp == last_.end() || lp->second <= 0) {   // no price to make the limit: nothing sent, never a market order
      guard_->alert("ext_no_price:" + o.in.symbol, "error",
                    o.in.symbol + ": no last price for a " + purpose_name(o.in.purpose) +
                        " outside the regular session (the broker takes no market order there): nothing sent, close it by hand",
                    now);
      return "no last price outside the regular session: a market order is not sent there (close it by hand)";
    }
    const ExtExitSettings &xs = s.config().ext_exit;
    auto rc = reg_close_.find(o.in.symbol);
    ExtExitPrice fp = ext_exit_assess(o.in.side, lp->second, rc == reg_close_.end() ? 0 : rc->second, xs);
    ExtExitStep st0 = ext_exit_step(fp, 0, xs);
    Px lim = st0.limit;
    if(fp.suspect) guard_->alert("ext_exit_suspect:" + o.in.symbol, "error", o.in.symbol + ": " + fp.note, now);
    so.type = "limit";
    so.limit_price = dollars(lim);
    so.extended_hours = true;
    t.ext = true;
    t.side = o.in.side;
    t.symbol = o.in.symbol;
    t.step = 0;
    t.stepped = now;
    t.limit = lim;
    J n{{"type", "ext_hours_limit"}, {"id", o.id}, {"symbol", o.in.symbol}, {"last", lp->second}, {"limit", lim}, {"step", 0},
        {"ladder", xs.reprice}};
    n["price"] = fp.record();
    s.note(n, now);
  }
  ids_[cid] = J{{"id", o.id}, {"symbol", o.in.symbol}, {"tag", o.in.tag}, {"state", "sending"}, {"time", cal::et_iso(now)}};
  if(t.ext) ids_[cid]["ext"] = ext_json(t);
  save_ids();   // BEFORE the place: a restart finds the order whatever happens next
  if(!guard_->count_send("place", o.in, cid, now)) {
    ids_[cid]["state"] = "refused";
    save_ids();
    return "the broker log can't be written: nothing sent";
  }
  try {
    sends_++;
    ba::OrderStatus st = b_->place(so);
    ids_[cid]["state"] = "sent";
    ids_[cid]["broker_id"] = st.broker_order_id;
    save_ids();
    tracks_[o.id] = t;
    s.note(J{{"type", "broker_sent"}, {"id", o.id}, {"cid", cid}, {"status", st.status}}, now);
    return "";
  } catch(const ba::BrokerError &e) {
    if(e.error_class == "infra" || e.error_class == "bridge") {   // may have been taken: kept and read again
      ids_[cid]["state"] = "sent";
      save_ids();
      t.unknown = true;
      tracks_[o.id] = t;
      guard_->alert("place_unknown", "warn", o.in.symbol + ": a place's answer was lost (" + e.error_class + "): read again", now);
      return "";
    }
    ids_[cid]["state"] = "refused";
    save_ids();
    if(e.error_class == "auth") guard_->block("auth", std::string("the broker refused the login: ") + e.what(), now);
    return std::string("broker ") + e.error_class + ": " + e.what();
  }
}

bool ProdVenue::cancel(const Order &o, Session &s, Ts now) {
  auto it = tracks_.find(o.id);
  if(it == tracks_.end()) return true;   // never reached the broker
  guard_->count_send("cancel", o.in, it->second.cid, now);
  try {
    ba::OrderStatus st = b_->cancel(it->second.cid);
    std::vector<Fill> fills;
    book_fills(s, it->second, st, now, fills);   // a fill that came before the cancel is booked now
    owed_.insert(owed_.end(), fills.begin(), fills.end());   // A453: and told to the strategy by the next poll
    if(it->second.unpriced) return false;       // filled, its price not known yet: the next poll books it
    if(st.status == "filled") {                 // filled meanwhile: closed by its fill, not cancelled
      tracks_.erase(o.id);
      return false;
    }
    if(st.terminal()) {                         // ended at the broker: the session closes the booked order
      tracks_.erase(o.id);
      return true;
    }
    return false;   // the cancel is pending at the broker: kept booked and read again each cycle
  } catch(const ba::BrokerError &e) {
    if(e.error_class == "reject") {             // not at the broker (or already done there)
      tracks_.erase(o.id);
      return true;
    }
    guard_->alert("cancel_failed", "warn", o.in.symbol + ": a cancel failed (" + e.error_class + "): kept and read again", now);
    return false;
  }
}

bool ProdVenue::book_fills(Session &s, Track &t, const ba::OrderStatus &st, Ts now, std::vector<Fill> &out) {
  double delta = st.filled_qty - t.filled;
  t.unpriced = false;
  if(delta <= 0.5) return false;
  double total = st.avg_fill_price ? *st.avg_fill_price * st.filled_qty : 0;
  double each = total > 0 ? (total - t.cost) / delta : 0;
  if(each <= 0) {
    // A452: a fill reported without its price: booked at once (the shares need their stop), at the order's own limit or
    // stop, else the last price; never at $0. A part fill is put right by
    // the next report with a price
    const Order *o = s.broker().order(t.id);
    Px p = o ? (o->in.type == OrderType::Limit ? o->in.limit : o->in.type == OrderType::Stop ? o->in.stop : 0) : 0;
    if(p <= 0 && t.ext) p = t.limit;
    if(p <= 0 && o) {
      auto lp = last_.find(o->in.symbol);
      if(lp != last_.end()) p = lp->second;
      auto ps = s.day_state().positions.find(o->in.symbol);
      if(p <= 0 && ps != s.day_state().positions.end() && ps->second.qty > 0) p = ps->second.avg();
    }
    t.unpriced = p <= 0;
    if(p <= 0) return false;   // no price known at all: read again next cycle
    each = dollars(p);
    total = t.cost + each * delta;
    guard_->alert("fill_no_price:" + t.cid, "warn",
                  (o ? o->in.symbol : t.cid) + ": the broker reported a fill without its price: booked at " + J(each).dump() + ", check it", now);
  }
  bool final = st.status == "filled";
  bool ok = false;
  Fill f = s.external_fill(t.id, static_cast<Qty>(std::llround(delta)), px(each), now, final, &ok);
  t.filled = st.filled_qty;
  t.cost = total;
  if(ok) out.push_back(f);
  return final;
}

void ProdVenue::read_one(Session &s, Track &t, Ts now, std::vector<Fill> &out) {
  ba::OrderStatus st;
  try {
    st = b_->order(t.cid);
  } catch(const ba::BrokerError &e) {
    if(e.error_class == "reject" && t.unknown && ++t.not_found >= 3) {
      s.external_end(t.id, "not at the broker after 3 reads", now);
      tracks_.erase(t.id);
    }
    return;
  }
  t.unknown = false;
  std::uint64_t id = t.id;
  if(book_fills(s, t, st, now, out)) {   // filled: the fill closed it
    tracks_.erase(id);
    return;
  }
  if(st.terminal() && !t.unpriced) {
    s.external_end(id, "broker " + st.status, now);
    tracks_.erase(id);
  }
}

void ProdVenue::reconcile(Session &s, Ts now) {
  std::vector<ba::ApiPosition> pos;
  try {
    pos = b_->positions();
  } catch(const ba::BrokerError &) {
    return;   // a failed read is reported by the health checks; it blocks nothing by itself
  }
  std::map<std::string, Qty> theirs, ours;
  for(const auto &p : pos)
    if(std::llround(p.quantity) != 0) theirs[p.symbol] = std::llround(p.quantity);
  for(const auto &kv : s.day_state().positions)
    if(kv.second.qty != 0) ours[kv.first] = kv.second.qty;
  for(const auto &kv : s.day_state().shorts)   // a short held (from before this build's rule) is negative at the broker
    if(kv.second.qty != 0) ours[kv.first] -= kv.second.qty;
  std::string diff;
  for(const auto &kv : theirs)
    if(ours[kv.first] != kv.second) diff += (diff.empty() ? "" : ", ") + kv.first + " broker " + std::to_string(kv.second) + " books " + std::to_string(ours[kv.first]);
  for(const auto &kv : ours)
    if(kv.second != 0 && !theirs.count(kv.first)) diff += (diff.empty() ? "" : ", ") + kv.first + " broker 0 books " + std::to_string(kv.second);
  if(diff.empty()) {
    if(mismatch_ > 0 || guard_->blocked()) guard_->unblock("reconcile", now);
    mismatch_ = 0;
    return;
  }
  if(++mismatch_ >= o_.reconcile_confirm) {
    s.note(J{{"type", "reconcile_mismatch"}, {"detail", diff}}, now);
    guard_->block("reconcile", "the broker's positions differ from the books (" + diff + ")", now);
  }
}

std::vector<Fill> ProdVenue::poll(Session &s, Ts now, const std::map<std::string, Px> &last) {
  std::vector<Fill> out;
  out.swap(owed_);
  bool regular = cal::session_at(now) == cal::Session::Regular;
  for(const auto &kv : last)
    if(kv.second > 0) {
      last_[kv.first] = kv.second;
      if(regular) reg_close_[kv.first] = kv.second;
    }
  if(!o_.root.empty()) {   // the owner's switch, every cycle: off blocks new entries at once
    std::string why;
    audit::live_switch_seen(cfg_.name, switch_name(live_switch(o_.root, cfg_.name)), "read by the PROD venue", now);
    if(live_switch(o_.root, cfg_.name, &why) == SwitchState::Off) guard_->block("switch", why, now);
    else guard_->unblock("switch", now);
  }
  std::vector<std::uint64_t> ids;
  for(const auto &kv : tracks_) ids.push_back(kv.first);
  for(std::uint64_t id : ids) {
    auto it = tracks_.find(id);
    if(it != tracks_.end()) read_one(s, it->second, now, out);
  }
  reprice_ext(s, now);
  reconcile(s, now);
  guard_->on_cycle(s, now, last);
  return out;
}

J ProdVenue::ext_json(const Track &t) const { return J{{"step", t.step}, {"stepped", t.stepped}, {"limit", t.limit}}; }

// the old OSA flatten_ladder (trader_flatten.inc 206-258): each working limit exit at the next step from a fresh
// reference (the newest last price), at most once per ladder_sec; when the final limit is due (the session's end
// less final_lead_sec within one ladder_sec) it goes straight to the final one; no replace when the price is the
// same. A replace the broker refuses as not working (filled or ended meanwhile) is left to the next read.
void ProdVenue::reprice_ext(Session &s, Ts now) {
  const ExtExitSettings &xs = s.config().ext_exit;
  if(!xs.reprice) return;
  int nsteps = static_cast<int>(xs.ladder_pct.size());
  bool due = ext_exit_final_due(now, xs);
  for(auto &kv : tracks_) {
    Track &t = kv.second;
    if(!t.ext || t.unknown) continue;
    if(cal::session_at(now) == cal::Session::Regular) continue;   // the regular session: the limit works as it is
    if(!due && now - t.stepped < xs.ladder_sec) continue;
    auto lp = last_.find(t.symbol);
    if(lp == last_.end() || lp->second <= 0) continue;
    auto rc = reg_close_.find(t.symbol);
    ExtExitPrice fp = ext_exit_assess(t.side, lp->second, rc == reg_close_.end() ? 0 : rc->second, xs);
    int k = std::min(t.step, nsteps) + 1;
    if(due) k = std::max(k, nsteps);
    ExtExitStep st = ext_exit_step(fp, k, xs);
    if(st.limit <= 0) continue;
    if(fp.suspect) guard_->alert("ext_exit_suspect:" + t.symbol, "error", t.symbol + ": " + fp.note, now);
    if(st.limit == t.limit) {   // the same price: the step is taken, nothing sent
      if(k == t.step) continue;
      t.step = k;
      t.stepped = now;
      ids_[t.cid]["ext"] = ext_json(t);
      save_ids();
      continue;
    }
    const Order *o = s.broker().order(t.id);
    OrderIntent in;
    if(o) in = o->in;
    in.symbol = t.symbol;
    if(!guard_->count_send("replace", in, t.cid, now)) continue;   // the broker log can't be written: nothing sent
    ba::OrderChange c;
    c.limit_price = dollars(st.limit);
    Px before = t.limit;
    try {
      b_->replace(t.cid, c);   // the adapters read a replaced order over its whole chain (fills before it included)
    } catch(const ba::BrokerError &e) {
      if(e.error_class != "reject")
        guard_->alert("ext_reprice_failed:" + t.symbol, "warn",
                      t.symbol + ": the extended-hours exit could not be re-priced (" + e.error_class + "): kept at " +
                          J(dollars(before)).dump() + ", tried again next cycle", now);
      continue;
    }
    t.step = k;
    t.stepped = now;
    t.limit = st.limit;
    ids_[t.cid]["ext"] = ext_json(t);
    save_ids();
    J n{{"type", "ext_reprice"}, {"id", t.id}, {"symbol", t.symbol}, {"step", k}, {"final", st.final}, {"limit", st.limit},
        {"previous", before}, {"last", lp->second}};
    n["price"] = fp.record();
    s.note(n, now);
  }
}

ba::Transport venue_transport(const CoreConfig &cfg, const std::string &root, const std::string &repo, const std::string &api,
                              ba::Mode mode, ba::HttpsOptions o) {
  ba::NetGate g;
  g.api = api;
  g.mode = mode;
  g.repo = repo;
  g.prod_data = root;
  g.prod = [cfg, root](ba::Mode m) { return prod_net_check(cfg, root, m == ba::Mode::Live ? RunMode::Live : RunMode::Paper); };
  if(!o.log && !root.empty()) {
    std::string path = (fs::path(root) / "brokers" / api / ba::mode_name(mode) / "https_calls.jsonl").string();
    std::string core = cfg.name;
    o.log = [path, core](const std::string &line) { append_jsonl(path, J{{"ts", static_cast<long long>(std::time(nullptr))}, {"core", core}, {"line", line}}); };
  }
  return ba::https_transport(g, o);
}

VenueChoice make_order_venue(const CoreConfig &cfg, const std::string &root, const std::string &folder, const std::string &repo,
                             BrokerMaker maker) {
  VenueChoice c;
  c.decision = prod_gate(cfg, root);
  if(c.decision.refuse) {
    c.error = c.decision.reason;
    return c;
  }
  if(!c.decision.use_broker) return c;   // virtual, or PROD not promoted / switched on: the VirtualBroker
  ba::Mode mode = c.decision.mode == RunMode::Live ? ba::Mode::Live : ba::Mode::Paper;
  std::string api = broker_name(cfg.broker);
  std::string off;
  if(!data::feed_enabled(root, "broker", api, &off, repo)) {   // etc/feeds.json: no broker made, no key read
    c.error = std::string("PROD ") + api + ": the broker account is disabled in etc/feeds.json (" + off + "): nothing sent";
    return c;
  }
  try {
    std::unique_ptr<ba::ApiBroker> b;
    if(maker) b = maker(api, mode);
    else {
      ba::MakeOptions o;
      o.state_dir = (fs::path(root) / "brokers" / api / ba::mode_name(mode)).string();
      o.repo_dir = repo;
      if(!ba::broker_hosts(api, ba::Mode::Live).empty()) o.http = venue_transport(cfg, root, repo, api, mode);   // the REST brokers
      else {
        // a bridge broker (the SDK broker: its Python SDK makes the calls, not our HTTPS transport) is held by the same
        // switch and PROD checks before its process is started: off = no bridge, no key handed over, nothing sent
        ba::NetworkSwitch net = ba::load_broker_network(repo, root);
        if(!net.enabled) throw ba::BrokerError("the broker network switch is off: " + net.why + " (bridge not started, nothing sent)", "config");
        std::string p = prod_net_check(cfg, root, mode == ba::Mode::Live ? RunMode::Live : RunMode::Paper);
        if(!p.empty()) throw ba::BrokerError("the core may not call a " + std::string(ba::mode_name(mode)) + " account: " + p + " (bridge not started)", "config");
      }
      o.env = [](const std::string &k) {
        const char *v = std::getenv(k.c_str());
        return v ? std::string(v) : std::string();
      };
      b = ba::make_api_broker(api, mode, o);
    }
    if(!b) throw ba::BrokerError("no broker made", "config");
    VenueOptions vo;
    vo.root = root;
    vo.folder = folder;
    vo.clock = [] { return static_cast<Ts>(std::time(nullptr)); };
    c.venue = std::make_unique<ProdVenue>(cfg, std::move(b), c.decision.limits, vo);
  } catch(const ba::BrokerError &e) {
    c.error = std::string("PROD ") + api + ": " + e.what();
  }
  return c;
}

}  // namespace osa
