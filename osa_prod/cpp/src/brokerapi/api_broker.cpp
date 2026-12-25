// SPDX-License-Identifier: GPL-3.0-or-later
// api_broker.cpp: the shared pieces of the broker interface (api_broker.h); ooa_prod's broker.cpp for stocks.
#include "api_broker.h"

#include <algorithm>
#include <cctype>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <ctime>
#include <thread>

namespace osa {
namespace brokerapi {

const char *mode_name(Mode m) { return m == Mode::Live ? "live" : "paper"; }

bool parse_mode(const std::string &s, Mode &out) {
  if(s == "paper") out = Mode::Paper;
  else if(s == "live") out = Mode::Live;
  else return false;
  return true;
}

namespace {
std::string upper(std::string s) {
  for(char &c : s) c = static_cast<char>(std::toupper(static_cast<unsigned char>(c)));
  return s;
}
std::string lower(std::string s) {
  for(char &c : s) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
  return s;
}
bool has(const std::string &s, const char *p) { return s.find(p) != std::string::npos; }
Json opt(const std::optional<double> &v) { return v ? Json(*v) : Json(); }
}  // namespace

std::string classify(int status, const std::string &code, const std::string &message) {
  std::string c = upper(code), m = lower(message);
  bool order_word = false;
  for(const char *p : {"ORDER", "PRICE", "QTY", "QUANTITY", "BUYING_POWER", "INSUFFICIENT", "POSITION", "DUPLICATE", "CAN_NOT_CREATE"})
    if(has(c, p)) order_word = true;
  for(const char *p : {"insufficient", "buying power", "not allowed", "invalid", "rejected", "duplicate"})
    if(has(m, p)) order_word = true;
  if(status == 401) return "auth";
  // a 403 is a refused login, except an order refused for its content (Alpaca answers 403 for buying power)
  if(status == 403) return order_word && !has(m, "forbidden") ? "reject" : "auth";
  for(const char *p : {"RATE", "TOO_MANY", "FREQUEN", "THROTTL"})
    if(has(c, p)) return "rate";
  if(status == 429) return "rate";
  if(status >= 500 || status == 0) return "infra";
  if(status == 400 || status == 404 || status == 409 || status == 417 || status == 422 || order_word) return "reject";
  return "infra";
}

std::string Redactor::operator()(std::string s) const {
  for(const auto &k : secrets_)
    for(std::size_t p; (p = s.find(k)) != std::string::npos;) s.replace(p, k.size(), "<redacted>");
  return s;
}

std::string mask_account(const std::string &id) {
  if(id.empty()) return "";
  return "****" + (id.size() > 4 ? id.substr(id.size() - 4) : std::string());
}

std::string price_text(double p) {
  char buf[32];
  std::snprintf(buf, sizeof(buf), std::fabs(p) < 1 ? "%.4f" : "%.2f", p);
  std::string s = buf;
  while(s.size() > 4 && s.back() == '0' && s[s.size() - 3] != '.') s.pop_back();
  return s;
}

std::string StockOrder::validate() const {
  if(client_order_id.empty() || client_order_id.size() > 32) return "client_order_id must be 1-32 characters";
  for(char c : client_order_id)
    if(!std::isalnum(static_cast<unsigned char>(c)) && c != '-' && c != '_') return "client_order_id may hold only letters, digits, - and _";
  if(symbol.empty() || symbol.size() > 10) return "symbol must be 1-10 characters";
  for(char c : symbol)
    if(!std::isupper(static_cast<unsigned char>(c)) && !std::isdigit(static_cast<unsigned char>(c)) && c != '.')
      return "symbol must be upper case letters, digits and .";
  if(side != "buy" && side != "sell") return "side must be buy or sell";
  if(quantity <= 0) return "quantity must be a whole number above 0";
  if(quantity > kMaxQuantity) return "quantity is over " + std::to_string(kMaxQuantity);
  if(type != "market" && type != "limit" && type != "stop") return "type must be market, limit or stop";
  if(tif != "day") return "tif must be day";
  if(type == "limit" && !limit_price) return "a limit order needs a limit price";
  if(type == "stop" && !stop_price) return "a stop order needs a stop price";
  if(type == "market" && (limit_price || stop_price)) return "a market order has no price";
  auto bad = [](const std::optional<double> &p) { return p && (!std::isfinite(*p) || *p <= 0); };
  if(bad(limit_price) || bad(stop_price)) return "a price must be a finite number above 0";
  if(extended_hours && type != "limit") return "outside the regular session only limit orders are taken";
  return "";
}

Json StockOrder::to_json() const {
  return Json{{"client_order_id", client_order_id}, {"symbol", symbol},         {"side", side},
              {"quantity", quantity},               {"type", type},             {"tif", tif},
              {"limit_price", opt(limit_price)},    {"stop_price", opt(stop_price)}, {"extended_hours", extended_hours}};
}

bool StockOrder::from_json(const Json &j, StockOrder &out, std::string *why) {
  auto fail = [&](const std::string &w) {
    if(why) *why = w;
    return false;
  };
  if(!j.is_object()) return fail("an order is a JSON object");
  StockOrder o;
  o.client_order_id = j.value("client_order_id", "");
  o.symbol = j.value("symbol", "");
  o.side = j.value("side", "");
  if(!j.contains("quantity") || !j["quantity"].is_number_integer()) return fail("quantity must be a whole number");
  o.quantity = j["quantity"].get<long long>();
  o.type = j.value("type", "limit");
  o.tif = j.value("tif", "day");
  if(j.contains("limit_price") && j["limit_price"].is_number()) o.limit_price = j["limit_price"].get<double>();
  if(j.contains("stop_price") && j["stop_price"].is_number()) o.stop_price = j["stop_price"].get<double>();
  o.extended_hours = j.value("extended_hours", false);
  std::string v = o.validate();
  if(!v.empty()) return fail(v);
  out = o;
  return true;
}

Json OrderChange::to_json() const {
  Json j = Json::object();
  if(quantity) j["quantity"] = *quantity;
  if(limit_price) j["limit_price"] = *limit_price;
  if(stop_price) j["stop_price"] = *stop_price;
  return j;
}

Json OrderStatus::to_json() const {
  return Json{{"client_order_id", client_order_id}, {"broker_order_id", broker_order_id}, {"status", status},
              {"filled_qty", filled_qty}, {"avg_fill_price", opt(avg_fill_price)}};
}
Json AccountSummary::to_json() const {
  return Json{{"account_id", mask_account(account_id)}, {"account_type", account_type}, {"cash", opt(cash)},
              {"buying_power", opt(buying_power)}, {"equity", opt(equity)}};
}
Json ApiPosition::to_json() const { return Json{{"symbol", symbol}, {"quantity", quantity}, {"avg_price", opt(avg_price)}}; }

bool CallBudget::take(double t) {
  if(last_ < 0) last_ = t;
  tokens_ = std::min(cap_, tokens_ + (t - last_) * per_);
  last_ = t;
  if(tokens_ < 1) return false;
  tokens_ -= 1;
  return true;
}

std::string ApiBroker::describe() const { return api_ + " " + mode_name(mode_) + (read_only_ ? " (read-only)" : " (orders allowed)"); }

void ApiBroker::spend(const std::string &what, bool write) {
  auto now = [&] {
    return budget_.now ? budget_.now() : std::chrono::duration<double>(std::chrono::steady_clock::now().time_since_epoch()).count();
  };
  double waited = 0;
  while(!budget_.take(now())) {
    double w = std::max(0.01, budget_.wait_for());
    if(!(write || writing_) || waited + w > 5.0) {
      BrokerError e(what + ": over this process's call budget for " + api_ + " (try again next cycle)", "rate");
      e.retry_after = 1;
      throw e;
    }
    if(budget_.sleep) budget_.sleep(w);
    else std::this_thread::sleep_for(std::chrono::duration<double>(w));
    waited += w;
  }
}

void ApiBroker::writable(const std::string &what) const {
  if(mode_ == Mode::Live && !kLiveOrdersEnabled)
    throw BrokerError(what + " refused: live " + api_ + " orders are off in code until the owner's go (kLiveOrdersEnabled)", "config");
  if(read_only_) throw BrokerError(what + " refused: the " + api_ + " " + mode_name(mode_) + " broker is read-only", "config");
}

namespace {
struct Writing {   // A455: true while an order call runs
  bool &on;
  explicit Writing(bool &b) : on(b) { on = true; }
  ~Writing() { on = false; }
};
}  // namespace

OrderStatus ApiBroker::place(const StockOrder &o) {
  writable("place");
  std::string why = o.validate();
  if(!why.empty()) throw BrokerError("place: " + why, "reject");
  if(o.extended_hours && o.type != "limit") throw BrokerError("place: outside the regular session only limit orders", "reject");
  if(guard_) {   // last, right before the send: HALT and the switches read now
    std::string g = guard_("place");
    if(!g.empty()) throw BrokerError("place refused: " + g, "config");
  }
  spend("place", true);
  Writing in(writing_);   // the reads an order makes (the account check, the order's id) wait too
  return do_place(o);
}

OrderStatus ApiBroker::cancel(const std::string &cid) {
  writable("cancel");
  if(cid.empty()) throw BrokerError("cancel: no client_order_id", "reject");
  if(guard_) {
    std::string g = guard_("cancel");
    if(!g.empty()) throw BrokerError("cancel refused: " + g, "config");
  }
  spend("cancel", true);
  Writing in(writing_);
  return do_cancel(cid);
}

OrderStatus ApiBroker::replace(const std::string &cid, const OrderChange &c) {
  writable("replace");
  if(cid.empty()) throw BrokerError("replace: no client_order_id", "reject");
  if(!c.quantity && !c.limit_price && !c.stop_price) throw BrokerError("replace: nothing to change", "reject");
  if((c.quantity && (*c.quantity <= 0 || *c.quantity > kMaxQuantity)) || (c.limit_price && !(*c.limit_price > 0)) ||
     (c.stop_price && !(*c.stop_price > 0)))
    throw BrokerError("replace: a quantity or price out of range", "reject");
  if(guard_) {
    std::string g = guard_("replace");
    if(!g.empty()) throw BrokerError("replace refused: " + g, "config");
  }
  spend("replace", true);
  Writing in(writing_);
  return do_replace(cid, c);
}

}  // namespace brokerapi
}  // namespace osa
