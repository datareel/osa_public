// SPDX-License-Identifier: GPL-3.0-or-later
#include "manual_orders.h"

#include "audit.h"
#include "json_get.h"
#include "models.h"   // kPlanMaxPrice / kPlanMaxShares / kPlanMaxDollars

#include <algorithm>
#include <cmath>
#include <filesystem>

#include "executor.h"

namespace fs = std::filesystem;

namespace osa {

static bool num_or_null(const J &j, const char *k, double &out, std::string &why) {
  if(!j.contains(k) || j[k].is_null()) return true;
  if(!j[k].is_number() || !std::isfinite(j[k].get<double>()) || j[k].get<double>() < 0) {
    why = std::string(k) + ": must be a number >= 0 or null";
    return false;
  }
  out = j[k].get<double>();
  return true;
}

bool parse_manual_request(const J &j, ManualRequest &r, std::string &why) {
  if(!j.is_object() || json_text(j, "schema") != "manual_order/1") {
    why = "not a manual_order/1 request";
    return false;
  }
  // typed reads (A142): a text field given as null or a number is an error with its reason, never a throw (the
  // manager would abort on every restart while the file is there)
  for(const char *k : {"id", "core", "action", "symbol", "note", "created", "session"})
    if(j.contains(k) && !j[k].is_null() && !j[k].is_string()) {
      why = std::string(k) + ": must be text";
      return false;
    }
  r.id = json_text(j, "id");
  r.core = json_text(j, "core");
  r.action = json_text(j, "action");
  r.symbol = json_text(j, "symbol");
  r.note = json_text(j, "note");
  r.created = json_text(j, "created");
  r.session = json_text(j, "session");
  if(r.id.empty()) {
    why = "id: missing";
    return false;
  }
  if(r.action != "buy" && r.action != "short" && r.action != "sell" && r.action != "flatten" && r.action != "cancel" && r.action != "levels" &&
     !is_owner_control(r.action)) {
    why = "action: must be buy, short, sell, flatten, cancel, levels, pause, resume, block, unblock or size";
    return false;
  }
  // A260: a flatten may name one ticker (empty: everything), a size too; a pause names none
  const bool may_be_empty = r.action == "flatten" || r.action == "size" || r.action == "pause" || r.action == "resume";
  if(!may_be_empty || !r.symbol.empty()) {
    bool ok = !r.symbol.empty() && r.symbol.size() <= 12 &&
              std::all_of(r.symbol.begin(), r.symbol.end(), [](unsigned char c) { return std::isupper(c) || std::isdigit(c) || c == '.' || c == '-'; });
    if(!ok) {
      why = "symbol: must be a ticker (A-Z, 0-9, . -)";
      return false;
    }
  }
  if(j.contains("shares") && !j["shares"].is_null()) {
    if(!j["shares"].is_number_integer() || j["shares"].get<long long>() < 0 ||
       j["shares"].get<long long>() > static_cast<long long>(kPlanMaxShares)) {
      why = "shares: must be a whole number from 0 to 10,000,000";
      return false;
    }
    r.shares = j["shares"].get<long long>();
  }
  if(!num_or_null(j, "dollars", r.dollars, why) || !num_or_null(j, "limit", r.limit, why) || !num_or_null(j, "stop", r.stop, why) ||
     !num_or_null(j, "target", r.target, why) || !num_or_null(j, "part", r.part, why))
    return false;
  // sane maxima (A142): a huge number would overflow the price / share conversions (px, the Qty cast)
  if(r.dollars > kPlanMaxDollars || r.limit > kPlanMaxPrice || r.stop > kPlanMaxPrice || r.target > kPlanMaxPrice) {
    why = "dollars or a price is over the sane maximum (dollars 1,000,000,000, a price $1,000,000)";
    return false;
  }
  if(r.action == "buy" || r.action == "short") {
    if((r.shares > 0) == (r.dollars > 0)) {
      why = "a " + r.action + " needs exactly one of shares or dollars";
      return false;
    }
    if(r.stop <= 0) {
      why = "a " + r.action + " needs a stop";
      return false;
    }
  }
  if(r.action == "levels" && r.stop <= 0 && r.target <= 0) {
    why = "levels needs a stop or a target";
    return false;
  }
  if(!r.created.empty() && !cal::parse_time(r.created, r.created_t)) {
    // "created" is US Eastern ISO without a zone ("2026-12-15T10:01:02"); parse_time takes ISO times
    r.created_t = 0;
  }
  return true;
}

J apply_manual_request(Strategy &st, StrategyContext &ctx, const ManualRequest &r, int max_age_min) {
  auto out = [&](const std::string &status, const std::string &reason) {
    J res{{"status", status}, {"reason", reason}, {"at", cal::et_iso(ctx.now())}};
    J rec{{"type", "manual"}, {"source", "manual"}, {"id", r.id}, {"action", r.action}, {"symbol", r.symbol},
          {"result", status}, {"why", reason}};
    if(!r.note.empty()) rec["note"] = r.note;
    ctx.decide(rec);
    audit::manual(ctx.config().name, J{{"id", r.id}, {"action", r.action}, {"symbol", r.symbol}, {"shares", r.shares}, {"dollars", r.dollars}, {"limit", r.limit}, {"stop", r.stop}, {"target", r.target}, {"session", r.session}, {"part", r.part}, {"note", r.note}}, status, reason, ctx.now());
    return res;
  };
  if(r.created_t > 0 && ctx.now() - r.created_t > static_cast<Ts>(max_age_min) * 60)
    return out("refused", "stale: written more than " + std::to_string(max_age_min) + " minutes before the core reached it");
  if(is_owner_control(r.action)) {   // A485
    bool ok = false;
    std::string words = ctx.owner().apply(r.action, r.symbol, r.session, r.part, ok);
    return out(ok ? "done" : "refused", words);
  }
  Executor *ex = st.executor();
  if(!ex) return out("refused", "this core's model takes no manual orders");
  ManualResult m;
  if(r.action == "sell") {
    m = ex->manual_close(ctx, r.symbol, static_cast<Qty>(r.shares), px(r.limit));
  } else if(r.action == "levels") {
    m = ex->manual_levels(ctx, r.symbol, px(r.stop), px(r.target));
  } else if(r.action == "cancel") {
    m = ex->manual_cancel(ctx, r.symbol);
  } else if(r.action == "flatten") {
    // A260: a flatten that names a ticker flattens that ticker only (the window sends its symbol); none: everything
    auto mine = [&](const std::string &s) { return r.symbol.empty() || s == r.symbol; };
    std::vector<std::string> syms;
    for(const auto &kv : ctx.day().positions)
      if(kv.second.qty > 0 && mine(kv.first)) syms.push_back(kv.first);
    for(const auto &kv : ctx.day().shorts)
      if(kv.second.qty > 0 && mine(kv.first)) syms.push_back(kv.first);
    int closed = 0, cancelled = 0;
    std::vector<std::string> working;
    for(const Order *o : ctx.open_orders())
      if(o->in.purpose == Purpose::Entry && mine(o->in.symbol) &&
         std::find(working.begin(), working.end(), o->in.symbol) == working.end())
        working.push_back(o->in.symbol);
    for(const std::string &w : working)
      if(ex->manual_cancel(ctx, w).status == "done") cancelled++;
    for(const std::string &s : syms)
      if(ex->manual_close(ctx, s, 0, 0).status == "placed") closed++;
    if(closed == 0 && cancelled == 0) m = {"refused", r.symbol.empty() ? std::string("nothing held or working") : "nothing held or working in " + r.symbol};
    else
      m = {"placed", std::to_string(closed) + " position(s) closing at the market, " + std::to_string(cancelled) + " working entry ticker(s) cancelled" +
                         (r.symbol.empty() ? std::string() : " (" + r.symbol + " only)")};
  } else {   // buy or short
    Px last = ctx.last(r.symbol);
    Px limit = r.limit > 0 ? px(r.limit) : last;
    if(limit <= 0) return out("refused", "no limit and no last price for " + r.symbol);
    EntryPlan p;
    p.symbol = r.symbol;
    p.buy = tick_round(limit);
    p.stop = px(r.stop);
    p.t1 = r.target > 0 ? px(r.target) : 0;
    p.shares = r.shares > 0 ? static_cast<Qty>(r.shares) : static_cast<Qty>(px(r.dollars) / p.buy);
    p.source = "manual";
    if(r.action == "short") p.side = Dir::Short;
    m = ex->manual_entry(ctx, p);
  }
  return out(m.status, m.reason);
}

std::vector<std::string> manual_request_files(const std::string &core_dir) {
  std::vector<std::string> v;
  std::error_code ec;
  for(const auto &e : fs::directory_iterator(fs::path(core_dir) / "manual" / "requests", ec)) {
    std::string n = e.path().filename().string();
    if(!e.is_regular_file() || n.size() < 6 || n.substr(n.size() - 5) != ".json" || n[0] == '.') continue;
    v.push_back(e.path().string());
  }
  std::sort(v.begin(), v.end());
  return v;
}

bool answer_manual_request(const std::string &core_dir, const std::string &file, const J &request, const J &result) {
  J done = request.is_object() ? request : J{{"raw", request}};
  done["result"] = result;
  std::string name = fs::path(file).filename().string();
  if(!atomic_write((fs::path(core_dir) / "manual" / "done" / name).string(), done.dump(1) + "\n")) return false;
  std::error_code ec;
  fs::remove(file, ec);
  return !ec;
}

}  // namespace osa
