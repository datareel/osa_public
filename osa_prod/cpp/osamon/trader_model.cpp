// ------------------------------- //
// -------- Start of File -------- //
// ------------------------------- //
// ----------------------------------------------------------- //
// C++ Source Code File
// C++ Compiler Used: GNU
// Produced By: DataReel Software Development Team
// File Creation Date: 10/29/2026
// Date Last Modified: 10/29/2026
// Copyright (c) 2001-2026 DataReel Software Development
// SPDX-License-Identifier: GPL-3.0-or-later
// ----------------------------------------------------------- //
// ------------- Program Description and Details ------------- //
// ----------------------------------------------------------- //
/*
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

OSA monitor: the SIP trader's day, rebuilt from its event file
*/
// ----------------------------------------------------------- //
#include "trader_model.h"

#include <stdlib.h>
#include <string.h>
#include <time.h>

#include <algorithm>
#include <filesystem>
#include <fstream>
#include <sstream>

namespace osamon {

// ----------------------------------------------------------- //
// Times and paths
// ----------------------------------------------------------- //

int ClockSeconds(const std::string &iso)
{
  // YYYY-MM-DDTHH:MM:SS...
  if(iso.length() < 19 || (iso[10] != 'T' && iso[10] != ' ')) return -1;
  const char *p = iso.c_str() + 11;
  for(int i : {0, 1, 3, 4, 6, 7}) if(p[i] < '0' || p[i] > '9') return -1;
  if(p[2] != ':' || p[5] != ':') return -1;
  int h = (p[0]-'0')*10 + (p[1]-'0'), m = (p[3]-'0')*10 + (p[4]-'0'), s = (p[6]-'0')*10 + (p[7]-'0');
  return h * 3600 + m * 60 + s;
}

std::string ClockText(int secs, bool with_seconds)
{
  if(secs < 0) return "--:--";
  char buf[16];
  if(with_seconds) snprintf(buf, sizeof(buf), "%02d:%02d:%02d", secs / 3600, (secs / 60) % 60, secs % 60);
  else snprintf(buf, sizeof(buf), "%02d:%02d", secs / 3600, (secs / 60) % 60);
  return buf;
}

std::string DefaultDataRoot()
{
  const char *env = getenv("OSA_DATA");
  if(env && *env) return env;
  const char *home = getenv("HOME");
  return std::string(home ? home : ".") + "/osa_data";
}

std::string TraderEventFile(const std::string &root, const std::string &api,
                            const std::string &mode, const std::string &day, const std::string &side)
{
  if(side == "night")       // the overnight trader's ledger of the evening (broker/night.py)
    return root + "/trading/" + api + "/" + mode + "/night/" + day + ".jsonl";
  return root + "/trading/" + api + "/" + mode + "/" + day + (side == "short" ? "_short" : "") + ".jsonl";
}

std::string CoreInfo::Label() const
{
  return name + " (" + role + ", " + run_mode + ")";
}

static json ReadJson(const std::string &path)
{
  std::ifstream in(path);
  if(!in) return json();
  std::stringstream ss;
  ss << in.rdbuf();
  json j = json::parse(ss.str(), nullptr, false);
  return j.is_discarded() ? json() : j;
}

std::vector<CoreInfo> LoadCores(const std::string &main_root)
{
  json reg = ReadJson(main_root + "/cores/registry.json");
  std::string production = reg.is_object() && reg.contains("production") && reg["production"].is_string()
                           ? reg["production"].get<std::string>() : "public";
  std::vector<std::string> names = { production };
  if(reg.is_object() && reg.contains("cores") && reg["cores"].is_object())
    for(auto it = reg["cores"].begin(); it != reg["cores"].end(); ++it) if(it.key() != production) names.push_back(it.key());
  std::sort(names.begin() + 1, names.end());
  std::vector<CoreInfo> out;
  for(const std::string &n : names) {
    CoreInfo c;
    c.name = n;
    c.production = n == production;
    c.role = c.production ? "production" : "dev";
    c.root = c.production ? main_root : main_root + "/cores/" + n;
    json m = ReadJson(main_root + "/cores/" + n + "/core.json");
    auto str = [&m](const char *k, const char *dflt) {
      return m.is_object() && m.contains(k) && m[k].is_string() ? m[k].get<std::string>() : std::string(dflt);
    };
    c.run_mode = str("run_mode", c.production ? "paper" : "virtual");
    c.data_mode = str("data_mode", c.production ? "independent" : "shadow");
    c.owner = str("owner", "");
    if(c.production && c.run_mode == "virtual") c.run_mode = "paper";
    out.push_back(c);
  }
  return out;
}

CoreInfo FindCore(const std::string &main_root, const std::string &name)
{
  std::vector<CoreInfo> all = LoadCores(main_root);
  for(const CoreInfo &c : all) if(c.name == name) return c;
  return all.front();
}

std::string QuoteFile(const std::string &root, const std::string &day)
{
  return root + "/screeners/sip/quotes/" + day + ".csv";
}

std::vector<std::string> TraderDays(const std::string &root, const std::string &api, const std::string &mode,
                                    const std::string &side)
{
  const std::string ext = side == "short" ? "_short.jsonl" : ".jsonl";
  std::vector<std::string> days;
  std::error_code ec;
  std::filesystem::path dir = root + "/trading/" + api + "/" + mode + (side == "night" ? "/night" : "");
  for(auto it = std::filesystem::directory_iterator(dir, ec); !ec && it != std::filesystem::directory_iterator();
      it.increment(ec)) {
    std::string name = it->path().filename().string();
    if(name.length() == 10 + ext.size() && name.compare(10, ext.size(), ext) == 0 && name[4] == '-' && name[7] == '-') {
      days.push_back(name.substr(0, 10));
    }
  }
  std::sort(days.rbegin(), days.rend());
  return days;
}

const Broker BROKERS[5] = {
  { "webull", "WeBull", true }, { "alpaca", "Alpaca", false }, { "ibkr", "Interactive Brokers", false },
  { "schwab", "Schwab", false }, { "tradier", "Tradier", false },
};

const Broker *FindBroker(const std::string &api)
{
  for(const Broker &b : BROKERS) if(api == b.api) return &b;
  return nullptr;
}

std::string BrokerOwnDir(const std::string &root, const std::string &api)
{
  return root + "/trading" + (api == "webull" ? std::string() : "/" + api);
}

std::string Today()
{
  time_t now = time(nullptr);
  struct tm lt;
  localtime_r(&now, &lt);
  char buf[16];
  strftime(buf, sizeof(buf), "%Y-%m-%d", &lt);
  return buf;
}

int NowSeconds()
{
  time_t now = time(nullptr);
  struct tm lt;
  localtime_r(&now, &lt);
  return lt.tm_hour * 3600 + lt.tm_min * 60 + lt.tm_sec;
}

// ----------------------------------------------------------- //
// Events
// ----------------------------------------------------------- //

static std::string Str(const json &j, const char *key)
{
  auto it = j.find(key);
  if(it == j.end() || it->is_null()) return std::string();
  if(it->is_string()) return it->get<std::string>();
  return it->dump();
}

static double Num(const json &j, const char *key, double dflt = 0)
{
  auto it = j.find(key);
  if(it == j.end() || !it->is_number()) return dflt;
  return it->get<double>();
}

static std::string Lower(std::string s)
{
  for(char &c : s) if(c >= 'A' && c <= 'Z') c = (char)(c - 'A' + 'a');
  return s;
}

// Leg of a client order id: osa<YYMMDD><TICKER><leg>, for example osa261029IOVAb1 -> b1
static std::string LegOf(const std::string &id, const std::string &ticker)
{
  size_t pos = id.find(ticker, 3);
  if(pos == std::string::npos) return std::string();
  return id.substr(pos + ticker.length());
}

bool ParseTraderEvent(const std::string &line, size_t line_number, TraderEvent &ev)
{
  size_t start = line.find_first_not_of(" \t\r\n");
  if(start == std::string::npos) return false;
  json j = json::parse(line, nullptr, false);
  if(j.is_discarded() || !j.is_object()) return false;
  ev.data = std::move(j);
  ev.line = line_number;
  ev.time = Str(ev.data, "time");
  ev.secs = ClockSeconds(ev.time);
  ev.event = Str(ev.data, "event");
  ev.ticker = Str(ev.data, "ticker");
  if(ev.ticker.empty()) {
    auto intent = ev.data.find("intent");
    if(intent != ev.data.end() && intent->is_object()) ev.ticker = Str(*intent, "ticker");
  }
  return !ev.event.empty();
}

// ----------------------------------------------------------- //
// Orders and lanes
// ----------------------------------------------------------- //

bool Order::Final() const
{
  return status == "FILLED" || status == "CANCELLED" || status == "CANCELED" || status == "REJECTED" ||
         status == "EXPIRED" || status == "FAILED";
}

double Lane::Bought() const
{
  double n = 0;
  for(const Order &o : orders) if(o.side == "BUY") n += o.filled_qty;
  return n;
}

double Lane::Sold() const
{
  double n = 0;
  for(const Order &o : orders) if(o.side == "SELL") n += o.filled_qty;
  return n;
}

double Lane::AvgBuy() const
{
  double q = 0, cost = 0;
  for(const Order &o : orders) if(o.side == "BUY" && o.filled_qty > 0) { q += o.filled_qty; cost += o.filled_qty * o.filled_price; }
  return q > 0 ? cost / q : 0;
}

double Lane::AvgSell() const
{
  double q = 0, value = 0;
  for(const Order &o : orders) if(o.side == "SELL" && o.filled_qty > 0) { q += o.filled_qty; value += o.filled_qty * o.filled_price; }
  return q > 0 ? value / q : 0;
}

double Lane::Realized() const
{
  double sold = Sold();
  return sold > 0 ? sold * (AvgSell() - AvgBuy()) : 0;
}

double Lane::Unrealized() const
{
  double held = Held();
  if(held <= 0 || last_price <= 0) return 0;
  return held * (last_price - AvgBuy());
}

int Lane::WorkingBuys() const
{
  int n = 0;
  for(const Order &o : orders) if(o.side == "BUY" && o.Working()) n++;
  return n;
}

int Lane::WorkingSells() const
{
  int n = 0;
  for(const Order &o : orders) if(o.side == "SELL" && o.Working()) n++;
  return n;
}

std::string Lane::State() const
{
  double bought = Bought();
  if(bought > 0) {
    if(Sold() >= bought) return "Closed";
    if(WorkingSells() > 0) return "Exiting";
    return "Held";
  }
  bool any_buy = false;
  for(const Order &o : orders) if(o.side == "BUY") any_buy = true;
  if(WorkingBuys() > 0) return "Working";
  if(any_buy) return "Cancelled";
  if(!marks.empty() && marks.back().kind == mark_refused) return "Refused";
  if(!entry_mode.empty() || !levels.empty()) return "Candidate";
  return "Refused";
}

std::string SessionName(int secs)
{
  if(secs >= 4 * 3600 && secs < 9 * 3600 + 1800) return "Pre-market";
  if(secs >= 9 * 3600 + 1800 && secs < 16 * 3600) return "Day";
  if(secs >= 16 * 3600 && secs < 20 * 3600) return "After hours";
  if(secs >= 20 * 3600 || (secs >= 0 && secs < 4 * 3600)) return "Overnight";   // the night ledger: up to 28:00
  return std::string();
}

std::string Lane::EntrySession() const
{
  int first = -1;
  for(const Order &o : orders) {
    if(o.purpose != "entry" || o.filled_qty <= 0 || o.placed_secs < 0) continue;
    if(first < 0 || o.placed_secs < first) first = o.placed_secs;
  }
  return first < 0 ? std::string() : SessionName(first);
}

std::string Lane::Exits() const
{
  std::string out;
  for(const Order &o : orders) {
    if(o.side != "SELL" || o.status != "FILLED") continue;
    std::string e;
    if(o.purpose == "flatten") e = "flatten";
    else if(!o.leg.empty() && o.leg.back() == 't') e = "T" + o.leg.substr(1, o.leg.length() - 2);
    else e = "stop";
    out += (out.empty() ? "" : ", ") + e;
  }
  return out;
}

Order *Lane::FindOrder(const std::string &client_order_id)
{
  for(Order &o : orders) if(o.client_order_id == client_order_id) return &o;
  return nullptr;
}

// ----------------------------------------------------------- //
// The day
// ----------------------------------------------------------- //

void TraderDay::Clear()
{
  *this = TraderDay();
}

Lane &TraderDay::LaneFor(const std::string &ticker, int secs)
{
  for(Lane &l : lanes) if(l.ticker == ticker) return l;
  lanes.emplace_back();
  Lane &l = lanes.back();
  l.ticker = ticker;
  l.first_secs = secs;
  return l;
}

static void ReadLevels(Lane &lane, const json &levels)
{
  if(!levels.is_object()) return;
  for(auto it = levels.begin(); it != levels.end(); ++it) {
    if(it->is_number()) lane.levels[it.key()] = it->get<double>();
    else if(it.key() == "Direction" && it->is_string()) lane.direction = it->get<std::string>();
    else if(it.key() == "Model" && it->is_string()) lane.model = it->get<std::string>();
  }
}

void TraderDay::Apply(const TraderEvent &ev)
{
  const json &d = ev.data;
  last_event_secs = ev.secs;
  events_used++;
  const std::string &e = ev.event;

  if(e == "cycle_ok") { cycles++; last_cycle_secs = ev.secs; return; }
  if(e == "start_of_day") { start_settled = Num(d, "settled_cash"); return; }
  if(e == "goal") { goal = d; goal_secs = ev.secs; return; }
  if(e == "cash") { cash = d; cash_secs = ev.secs; return; }
  if(e == "corrections") { corrections = d; corrections_secs = ev.secs; return; }
  if(e == "error") {
    errors++;
    auto c = d.find("counts");
    if(c == d.end() || !c->is_boolean() || c->get<bool>()) counted_errors++;
    last_error_secs = ev.secs;
    last_error = Str(d, "message");
    return;
  }
  if(e == "kill") { kill_secs = ev.secs; kill_reason = Str(d, "reason"); return; }
  if(e == "flattened") { flatten_secs = ev.secs; flatten_reason = Str(d, "reason"); return; }
  if(e == "human_controls") { human_controls = d.contains("controls") ? d["controls"] : json(); human_secs = ev.secs; return; }
  if(ev.ticker.empty()) return;

  Lane &lane = LaneFor(ev.ticker, ev.secs);
  lane.last_secs = ev.secs;

  if(d.contains("model") && d["model"].is_string() && !d["model"].get<std::string>().empty())
    lane.model = d["model"].get<std::string>();   // a trade model of its own (runner_hod): entry_mode / entry_levels
  if(e == "refused") {
    lane.refusals++;
    std::string reason = Str(d, "reason");
    if(reason != lane.last_refusal || lane.marks.empty() || lane.marks.back().kind != mark_refused) {
      lane.marks.push_back({ev.secs, mark_refused, "refused: " + reason});
    }
    lane.last_refusal = reason;
  }
  else if(e == "reject") {                  // the broker refused an order (the trader's own refusals are 'refused')
    std::string what = "broker rejected the " + Lower(Str(d, "side")) + ": " + Str(d, "code");
    lane.marks.push_back({ev.secs, mark_refused, what});
    lane.last_refusal = what;
  }
  else if(e == "entry_mode" || e == "exit_mode") {
    std::string mode = Str(d, "mode");
    if(e == "entry_mode") {
      if(mode != lane.entry_mode) lane.marks.push_back({ev.secs, mark_candidate, "entry mode " + mode});
      lane.entry_mode = mode;
    }
    else {
      if(mode != lane.exit_mode) lane.marks.push_back({ev.secs, mark_exit_mode, "exit mode " + mode});
      lane.exit_mode = mode;
    }
    auto reads = d.find("reads");
    if(reads != d.end() && reads->is_object()) {
      lane.entry_state = Str(*reads, "Entry_State");
      if(e == "entry_mode") lane.type_state = lane.entry_state;
      double last = Num(*reads, "Intraday_Last");
      if(last > 0 && lane.last_price_secs < 0) lane.last_price = last;
    }
    auto levels = d.find("levels");
    if(levels != d.end()) ReadLevels(lane, *levels);
  }
  else if(e == "slot_entry") {              // a news slot (broker/news_slots.py): its own room over the book
    lane.slot = Str(d, "slot").empty() ? "news" : Str(d, "slot");
    lane.type_slot = Str(d, "slot") == "surge" ? "surge_slot" : "news_slot";
    char buf[160];
    snprintf(buf, sizeof(buf), "slot %s: volume %.1fx the usual (%s)", lane.slot.c_str(), Num(d, "ratio"),
             Str(d, "source").c_str());
    lane.marks.push_back({ev.secs, mark_candidate, buf});
  }
  else if(e == "news_entry") {
    if(Str(d, "book") == "news") lane.book = "news";
    if(d.value("night", false) || Str(d, "entry_type") == "night_news") lane.entry_type = "night_news";
    else lane.type_news = Str(d, "book") == "news" ? "news_play" : "news_pick";
  }
  else if(e == "entry_levels") {
    auto levels = d.find("levels");
    if(levels != d.end()) ReadLevels(lane, *levels);
    // The entry type (python broker/trader.py entry_types): the line's entry_type, else (ledgers before the field,
    // from 10/26) the same rule from what the lines carry
    if(!Str(d, "entry_type").empty()) lane.entry_type = Str(d, "entry_type");
    else {
      const std::string &st = lane.type_state;
      bool hod = Str(d, "model") == "runner_hod" ||
                 (levels != d.end() && levels->is_object() && Str(*levels, "Model") == "runner_hod");
      if(hod) lane.entry_type = st.rfind("List runner", 0) == 0 ? "list_runner_hod" : "runner_hod";
      else if(st.rfind("Runner pullback", 0) == 0) lane.entry_type = "runner_pullback";
      else if(!lane.type_slot.empty()) lane.entry_type = lane.type_slot;
      else if(!lane.type_news.empty()) lane.entry_type = lane.type_news;
      else if(st.find("(list runner:") != std::string::npos) lane.entry_type = "list_runner_wide";
      else lane.entry_type = "plan_limit";
    }
  }
  else if(e == "placed") {
    auto it = d.find("intent");
    if(it == d.end() || !it->is_object()) return;
    const json &in = *it;
    std::string id = Str(in, "client_order_id");
    Order *o = lane.FindOrder(id);
    if(!o) { lane.orders.emplace_back(); o = &lane.orders.back(); o->client_order_id = id; o->placed_secs = ev.secs; }
    else o->versions++;
    o->leg = Str(in, "leg");
    o->side = Str(in, "side");
    o->order_type = Str(in, "order_type");
    o->purpose = Str(in, "purpose");
    o->session = Str(in, "session");
    o->quantity = Num(in, "quantity");
    o->limit_price = Num(in, "limit_price");
    o->stop_price = Num(in, "stop_price");
    o->status = "PLACED";
    o->last_secs = ev.secs;
    char buf[128];
    double price = o->limit_price > 0 ? o->limit_price : o->stop_price;
    snprintf(buf, sizeof(buf), "%s %s %s %.0f @ %.2f", o->leg.c_str(), o->side.c_str(), o->order_type.c_str(),
             o->quantity, price);
    lane.marks.push_back({ev.secs, o->side == "BUY" ? mark_buy_placed : mark_sell_placed, buf});
  }
  else if(e == "status") {
    std::string id = Str(d, "client_order_id");
    Order *o = lane.FindOrder(id);
    if(!o) {   // status of an order placed before the file starts
      lane.orders.emplace_back(); o = &lane.orders.back(); o->client_order_id = id; o->placed_secs = ev.secs;
      o->leg = LegOf(id, lane.ticker);
      o->side = !o->leg.empty() && o->leg[0] == 'b' ? "BUY" : "SELL";
    }
    std::string status = Str(d, "status");
    double filled = Num(d, "filled_qty");
    double price = Num(d, "filled_price");
    bool newly_filled = filled > o->filled_qty;
    o->status = status;
    if(filled > 0) o->filled_qty = filled;
    if(price > 0) o->filled_price = price;
    o->last_secs = ev.secs;
    if(newly_filled) {
      o->filled_secs = ev.secs;
      char buf[128];
      snprintf(buf, sizeof(buf), "%s filled %.0f @ %.2f", o->leg.empty() ? id.c_str() : o->leg.c_str(),
               o->filled_qty, o->filled_price);
      lane.marks.push_back({ev.secs, o->side == "BUY" ? mark_buy_filled : mark_sell_filled, buf});
      if(o->side == "BUY" && lane.first_fill_secs < 0) lane.first_fill_secs = ev.secs;
      if(lane.Bought() > 0 && lane.Sold() >= lane.Bought()) lane.closed_secs = ev.secs;
    }
    else if(status == "CANCELLED" || status == "CANCELED" || status == "REJECTED") {
      lane.marks.push_back({ev.secs, mark_cancel, (o->leg.empty() ? id : o->leg) + " " + Lower(status)});
    }
  }
  else if(e == "cancel_requested") {
    Order *o = lane.FindOrder(Str(d, "client_order_id"));
    if(o) { o->cancel_reason = Str(d, "reason"); o->last_secs = ev.secs; }
  }
  else if(e == "replaced") {
    Order *o = lane.FindOrder(Str(d, "client_order_id"));
    double price = Num(d, "limit_price");
    if(o) { o->versions++; if(price > 0) o->limit_price = price; o->last_secs = ev.secs; }
    char buf[96];
    snprintf(buf, sizeof(buf), "replaced @ %.2f", price);
    lane.marks.push_back({ev.secs, mark_replaced, buf});
  }
  else if(e == "human") {
    std::string text = "human " + Str(d, "action") + " " + Str(d, "status");
    if(!Str(d, "result").empty()) text += ": " + Str(d, "result");
    else if(!Str(d, "reason").empty()) text += " (" + Str(d, "reason") + ")";
    lane.marks.push_back({ev.secs, mark_human, text});
  }
  else if(e == "night_quote") {             // the night trader's overnight quote (no bars at night)
    double px = Num(d, "price");
    if(px > 0 && ev.secs >= lane.last_price_secs) { lane.last_price = px; lane.last_price_secs = ev.secs; }
  }
  else if(e == "ext_stop" || e == "entry_broken") {
    double last = Num(d, "last");
    if(last > 0) { lane.last_price = last; }
    lane.broken = true;
    char buf[96];
    snprintf(buf, sizeof(buf), "%s: last %.2f, stop %.2f", e.c_str(), last, Num(d, "stop"));
    lane.marks.push_back({ev.secs, mark_stop, buf});
  }
}

void TraderDay::Build(const std::vector<TraderEvent> &events, int until_secs,
                      const std::map<std::string, std::vector<std::pair<int, double>>> *quotes)
{
  Clear();
  ApplyUntil(events, until_secs);
  if(!quotes) return;
  for(Lane &lane : lanes) {
    auto it = quotes->find(lane.ticker);
    if(it == quotes->end()) continue;
    for(const auto &q : it->second) {
      if(until_secs >= 0 && q.first > until_secs) break;
      lane.last_price = q.second;
      lane.last_price_secs = q.first;
    }
  }
}

void TraderDay::ApplyUntil(const std::vector<TraderEvent> &events, int until_secs)
{
  while(next_event < events.size()) {
    const TraderEvent &ev = events[next_event];
    if(until_secs >= 0 && ev.secs > until_secs) break;
    Apply(ev);
    next_event++;
  }
}

double TraderDay::Realized() const
{
  double n = 0;
  for(const Lane &l : lanes) n += l.Realized();
  return n;
}

double TraderDay::Unrealized() const
{
  double n = 0;
  for(const Lane &l : lanes) n += l.Unrealized();
  return n;
}

int TraderDay::Held() const
{
  int n = 0;
  for(const Lane &l : lanes) if(l.Held() > 0) n++;
  return n;
}

int TraderDay::Working() const
{
  int n = 0;
  for(const Lane &l : lanes) n += l.WorkingBuys() + l.WorkingSells();
  return n;
}

// ----------------------------------------------------------- //
// Files
// ----------------------------------------------------------- //

void TraderSource::Open(const std::string &root, const std::string &api, const std::string &mode,
                        const std::string &day, const std::string &side, const std::string &quote_root)
{
  this->root = root; this->api = api; this->mode = mode; this->day = day; this->side = side;
  events.clear();
  tail.Reset(TraderEventFile(root, api, mode, day, side));
  quotes.Reset(QuoteFile(quote_root.empty() ? root : quote_root, day));
  Poll();
}

bool TraderSource::Poll()
{
  std::vector<std::string> lines;
  bool restarted = false;
  size_t first_line = tail.Lines() + 1;
  size_t n = tail.Read(lines, &restarted);
  if(restarted) { events.clear(); first_line = 1; }
  for(size_t i = 0; i < lines.size(); i++) {
    TraderEvent ev;
    if(ParseTraderEvent(lines[i], first_line + i, ev)) {
      if(side == "night" && ev.secs >= 0 && ev.secs < 12 * 3600) ev.secs += 24 * 3600;   // after midnight
      events.push_back(std::move(ev));
    }
  }
  bool q = quotes.Update();
  return n > 0 || restarted || q;
}

bool TraderSource::FileExists() const
{
  std::error_code ec;
  return std::filesystem::exists(tail.Path(), ec);
}

bool LoadTraderDay(const std::string &root, const std::string &api, const std::string &mode,
                   const std::string &day, TraderDay &out, const std::string &side)
{
  TraderSource src;
  src.Open(root, api, mode, day, side);
  if(!src.FileExists()) { out.Clear(); return false; }
  out.Build(src.events, -1, &src.quotes.series);
  return true;
}

size_t FileTail::Read(std::vector<std::string> &out, bool *restarted)
{
  if(restarted) *restarted = false;
  std::error_code ec;
  unsigned long long size = std::filesystem::file_size(path_, ec);
  if(ec) return 0;
  if(size < offset_) {   // rewritten or rotated
    offset_ = 0; partial_.clear(); lines_ = 0;
    if(restarted) *restarted = true;
  }
  if(size == offset_) return 0;
  std::ifstream in(path_, std::ios::binary);
  if(!in) return 0;
  in.seekg((std::streamoff)offset_);
  std::string chunk((size_t)(size - offset_), '\0');
  in.read(&chunk[0], (std::streamsize)chunk.size());
  chunk.resize((size_t)in.gcount());
  offset_ += chunk.size();
  partial_ += chunk;
  size_t added = 0, start = 0, nl;
  while((nl = partial_.find('\n', start)) != std::string::npos) {
    out.push_back(partial_.substr(start, nl - start));
    start = nl + 1;
    added++;
  }
  partial_.erase(0, start);
  lines_ += added;
  return added;
}

bool QuoteSeries::Update()
{
  std::vector<std::string> lines;
  bool restarted = false;
  size_t n = tail_.Read(lines, &restarted);
  if(restarted) { series.clear(); header_ = false; }
  if(n == 0) return restarted;
  for(const std::string &line : lines) {
    if(!header_) { header_ = true; if(line.compare(0, 5, "Time,") == 0) continue; }
    size_t a = line.find(','), b = a == std::string::npos ? a : line.find(',', a + 1);
    if(b == std::string::npos) continue;
    size_t c = line.find(',', b + 1);
    int secs = ClockSeconds(line.substr(0, a));
    std::string ticker = line.substr(a + 1, b - a - 1);
    double price = atof(line.substr(b + 1, c == std::string::npos ? std::string::npos : c - b - 1).c_str());
    if(secs < 0 || ticker.empty() || price <= 0) continue;
    series[ticker].push_back({secs, price});
  }
  return true;
}

std::string Lane::SlotLabel() const
{
  if(slot == "surge") return "SLOT SURGE";
  if(!slot.empty()) return "SLOT NEWS";
  if(book == "news") return "NEWS BOOK";
  return "";
}

} // namespace osamon
// ----------------------------------------------------------- //
// ------------------------------- //
// --------- End of File --------- //
// ------------------------------- //

