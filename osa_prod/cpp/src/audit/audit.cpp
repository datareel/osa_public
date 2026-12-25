// SPDX-License-Identifier: GPL-3.0-or-later
#include "audit.h"

#include <ctime>
#include <filesystem>
#include <map>
#include <mutex>

#include "audit_chain.h"
#include "calendar.h"

namespace fs = std::filesystem;

namespace osa::audit {

namespace {
std::mutex g_mu;
std::shared_ptr<AuditSink> g_sink;
std::string g_state_dir;                       // the default sink's folder (live_switch_seen.json); "" = in memory
std::map<std::string, std::string> g_seen;     // core -> the live switch state last seen (no state folder)
thread_local int t_quiet = 0;
thread_local std::string t_actor, t_core;

Ts clock_now() { return static_cast<Ts>(::time(nullptr)); }
}  // namespace

const std::vector<std::string> &event_types() {
  static const std::vector<std::string> v = {
      kOrderPlaced,   kFill,          kCancel,         kStopPlaced,   kStopMoved,     kManualTrade,
      kManualSell,    kConfigApplied, kConfigRefused,  kPromote,      kDemote,        kLiveSwitch,
      kBreakerTrip,   kBreakerReset,  kHalt,           kResume,       kAiDecision,    kAiMemorySaved,
      kAiMemoryRollback, kReadinessPass, kReadinessFail, kFeedsOwnerSwitch, kTakeoverStep, kAuditAnchor, kAutoPauseCleared,
      kStopFailed, kFeedChange, kReadinessRelease};
  return v;
}

bool known_type(const std::string &type) {
  for(const std::string &t : event_types())
    if(t == type) return true;
  return false;
}

void install(std::shared_ptr<AuditSink> sink) {
  std::lock_guard<std::mutex> l(g_mu);
  g_sink = std::move(sink);
  g_state_dir.clear();
  g_seen.clear();
}

std::shared_ptr<AuditSink> installed() {
  std::lock_guard<std::mutex> l(g_mu);
  return g_sink;
}

void install_default(const std::string &prod_data) {
  if(prod_data.empty()) return;
  ChainOptions o;
  o.dir = (fs::path(prod_data) / "audit").string();
  o.alerts_path = (fs::path(prod_data) / "var" / "alerts.jsonl").string();
  install(std::make_shared<JsonlChainSink>(o));
  std::lock_guard<std::mutex> l(g_mu);
  g_state_dir = o.dir;
}

bool quiet() { return t_quiet > 0; }
Quiet::Quiet() { t_quiet++; }
Quiet::~Quiet() { t_quiet--; }

ActorScope::ActorScope(const std::string &actor, const std::string &core) : prev_actor_(t_actor), prev_core_(t_core) {
  t_actor = actor;
  if(!core.empty()) t_core = core;
}
ActorScope::~ActorScope() {
  t_actor = prev_actor_;
  t_core = prev_core_;
}
std::string scope_actor() { return t_actor; }
std::string scope_core() { return t_core; }

void emit(AuditEvent e) noexcept {
  try {
    if(t_quiet > 0) return;
    std::shared_ptr<AuditSink> s = installed();
    if(!s) return;
    if(e.epoch == 0) e.epoch = clock_now();
    if(e.time.empty()) e.time = cal::et_iso(e.epoch);
    if(e.actor.empty()) e.actor = kSystem;
    if(!e.payload.is_object()) e.payload = J{{"value", e.payload}};
    s->emit(e);
  } catch(...) {
    // never into the trading path
  }
}

void tick(Ts now) noexcept {
  try {
    if(t_quiet > 0) return;
    if(std::shared_ptr<AuditSink> s = installed()) s->tick(now);
  } catch(...) {
  }
}

static void ev(const char *type, const std::string &core, const std::string &actor, J payload, Ts now) noexcept {
  try {
    AuditEvent e;
    e.type = type;
    e.epoch = now;
    e.core = core;
    e.actor = actor;
    e.payload = std::move(payload);
    emit(std::move(e));
  } catch(...) {
  }
}

// the order flow's actor: an ActorScope (the owner's manual order) over the core's own (AI or rules)
static std::string flow_actor(bool ai_core) { return !t_actor.empty() ? t_actor : ai_core ? kAi : kManager; }

void journal_event(const std::string &core, bool ai_core, const J &rec, Ts now) noexcept {
  try {
    if(t_quiet > 0 || !installed()) return;
    std::string t = rec.value("type", "");
    const char *type = t == "order" ? kOrderPlaced : t == "fill" ? kFill : t == "cancel" ? kCancel : t == "stop_level" ? kStopMoved : nullptr;
    if(!type) return;
    J p = rec;
    p.erase("time");
    p.erase("type");
    ev(type, core.empty() ? t_core : core, flow_actor(ai_core), p, now);
  } catch(...) {
  }
}

void stop(const std::string &core, bool ai_core, bool moved, std::uint64_t id, const std::string &symbol, const char *side,
          Px price, Qty qty, const std::string &why, Ts now) noexcept {
  try {
    if(t_quiet > 0 || !installed()) return;
    ev(moved ? kStopMoved : kStopPlaced, core, flow_actor(ai_core),
       J{{"id", id}, {"symbol", symbol}, {"side", side}, {"stop", price}, {"stop_dollars", dollars(price)}, {"qty", qty}, {"why", why}},
       now);
  } catch(...) {
  }
}

void stop_failed(const std::string &core, bool ai_core, const std::string &symbol, const char *side, Px price, Qty qty,
                 const std::string &why, Ts now, const std::string &action) noexcept {
  try {
    if(t_quiet > 0 || !installed()) return;
    ev(kStopFailed, core, flow_actor(ai_core),
       J{{"symbol", symbol}, {"side", side}, {"stop", price}, {"stop_dollars", dollars(price)}, {"qty", qty}, {"why", why},
         {"action", action}},
       now);
  } catch(...) {
  }
}

void manual(const std::string &core, const J &request, const std::string &status, const std::string &reason, Ts now) noexcept {
  try {
    if(t_quiet > 0 || !installed()) return;
    std::string action = request.is_object() ? request.value("action", "") : "";
    ev(action == "sell" ? kManualSell : kManualTrade, core, kOwnerManual,
       J{{"request", request}, {"status", status}, {"reason", reason}}, now);
  } catch(...) {
  }
}

void config_change(const std::string &core, const std::string &action, const std::string &detail, const J &changes, Ts now) noexcept {
  ev(action == "refused" ? kConfigRefused : kConfigApplied, core, kManager,
     J{{"action", action}, {"detail", detail}, {"changes", changes}, {"stage", "core_host"}}, now);
}

void config_pending_applied(const std::string &core, const J &changes, const std::string &detail, Ts now) noexcept {
  ev(kConfigApplied, core, kManager, J{{"action", "pending_applied"}, {"detail", detail}, {"changes", changes}, {"stage", "runner"}}, now);
}

void promote(const std::string &core, const J &record) noexcept {
  try {
    Ts t = 0;
    if(record.is_object() && record.contains("time") && record["time"].is_string()) cal::parse_time(record["time"].get<std::string>(), t);
    ev(kPromote, core, kOwnerManual, record, t);
  } catch(...) {
  }
}

void live_switch_seen(const std::string &core, const std::string &state, const std::string &why, Ts now) noexcept {
  try {
    if(t_quiet > 0 || !installed()) return;
    std::string dir;
    {
      std::lock_guard<std::mutex> l(g_mu);
      dir = g_state_dir;
    }
    std::string from;
    bool changed = false;
    if(dir.empty()) {
      std::lock_guard<std::mutex> l(g_mu);
      auto it = g_seen.find(core);
      from = it == g_seen.end() ? "unknown" : it->second;
      changed = it == g_seen.end() || it->second != state;
      g_seen[core] = state;
    } else {
      std::string path = (fs::path(dir) / "live_switch_seen.json").string();
      std::error_code ec;
      fs::create_directories(dir, ec);
      with_lock(path, [&]() {
        J j;
        if(!read_json(path, j) || !j.is_object()) j = J::object();
        from = j.contains(core) && j[core].is_string() ? j[core].get<std::string>() : "unknown";
        if(from != state) {
          changed = true;
          j[core] = state;
          atomic_write(path, j.dump(1) + "\n");
        }
      });
    }
    if(changed) ev(kLiveSwitch, core, kSystem, J{{"from", from}, {"to", state}, {"on", state != "off"}, {"why", why}}, now);
  } catch(...) {
  }
}

void breaker_trip(const std::string &core, const std::string &why, Ts now) noexcept {
  ev(kBreakerTrip, core, kSystem, J{{"why", why}}, now);
}

void halt(const std::string &reason, Ts now) noexcept { ev(kHalt, "", kOwnerManual, J{{"reason", reason}}, now); }

void resume(Ts now) noexcept { ev(kResume, "", kOwnerManual, J::object(), now); }

void ai_decision(const std::string &core, bool ok, bool fresh, const J &decision, double cost_usd, const std::string &error,
                 Ts now) noexcept {
  ev(kAiDecision, core, kAi, J{{"ok", ok}, {"fresh", fresh}, {"decision", decision}, {"cost_usd", cost_usd}, {"error", error}}, now);
}

void ai_memory_version(const std::string &core, const std::string &id, const std::string &source, const std::string &of,
                       Ts now) noexcept {
  if(source == "rollback") ev(kAiMemoryRollback, core, kOwnerManual, J{{"version", id}, {"of", of}}, now);
  else ev(kAiMemorySaved, core, source == "review" ? kAi : kOwnerManual, J{{"version", id}, {"source", source}}, now);
}

void hook_readiness(bool pass, const J &detail, Ts now) noexcept {
  ev(pass ? kReadinessPass : kReadinessFail, "", kSystem, J{{"detail", detail}}, now);
}

void hook_feeds_owner_switch(const std::string &from, const std::string &to, const J &detail, Ts now) noexcept {
  ev(kFeedsOwnerSwitch, "", kSystem, J{{"from", from}, {"to", to}, {"detail", detail}}, now);
}

void feed_change(const std::string &stack, const std::string &name, bool enabled, const std::string &reason, const J &detail,
                 Ts now) noexcept {
  ev(kFeedChange, "", kOwnerManual,
     J{{"stack", stack}, {"provider", name}, {"enabled", enabled}, {"reason", reason}, {"detail", detail}}, now);
}

void hook_takeover_step(const std::string &step, const J &detail, Ts now) noexcept {
  ev(kTakeoverStep, "", kOwnerManual, J{{"step", step}, {"detail", detail}}, now);
}

void hook_demote(const std::string &core, const J &detail, Ts now) noexcept {
  ev(kDemote, core, kOwnerManual, J{{"detail", detail}}, now);
}

void auto_pause_cleared(const std::string &core, const J &detail, Ts now) noexcept {
  ev(kAutoPauseCleared, core, kOwnerManual, J{{"detail", detail}}, now);
}

void readiness_release(const J &detail, Ts now) noexcept { ev(kReadinessRelease, "", kOwnerManual, J{{"detail", detail}}, now); }

void hook_breaker_reset(const std::string &core, const std::string &why, Ts now) noexcept {
  ev(kBreakerReset, core, kSystem, J{{"why", why}}, now);
}

void anchor_event(const J &detail, Ts now) noexcept { ev(kAuditAnchor, "", kSystem, detail, now); }

}  // namespace osa::audit
