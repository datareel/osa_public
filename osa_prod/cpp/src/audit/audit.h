// SPDX-License-Identifier: GPL-3.0-or-later
// audit.h: the ONE audit path of osa_prod (docs/audit.md). Every auditable event (an order, a fill, a stop, a manual
// order, a config change, a promotion, the live switch, the breaker, the kill switch, an AI decision, an AI memory
// version, and the hooks for readiness, the feeds owner and the takeover) is one AuditEvent handed to the one
// installed AuditSink through audit::emit(). The sink is the single adapter point: the default one
// (audit_chain.h: an append-only, hash-chained JSON-lines file per day) stays until the shared audit code of the
// ocacore projects exists; then that code is wrapped as another AuditSink and installed instead, and nothing else
// changes.
//
// Rules:
//   * emit() never throws and never stops trading: a sink that cannot write raises one alert (AlertLog) and the
//     caller goes on.
//   * No sink installed (tests, replays, read-only commands): emit() does nothing.
//   * audit::Quiet: while one is alive on this thread nothing is emitted (the manager's restart replays a day it
//     already traded; those events were emitted the first time).
//   * audit::ActorScope: events emitted inside it carry that actor (the owner's manual orders go through the same
//     Session as the model's: the scope says who asked).
// The call sites in shared files are one line each: the helpers below build the event.
#ifndef OSA_AUDIT_H
#define OSA_AUDIT_H

#include <memory>
#include <string>
#include <vector>

#include "json_io.h"
#include "types.h"

namespace osa::audit {

// Who caused the event
inline constexpr const char *kManager = "manager";            // the osa_prod manager acting for a rules core
inline constexpr const char *kOwnerManual = "owner-manual";   // an owner's command (manual order, promote, halt ...)
inline constexpr const char *kAi = "ai";                      // an AI core (its decisions, its orders, its reviews)
inline constexpr const char *kSystem = "system";              // automatic protection and infrastructure

// The event types (docs/audit.md lists where each is emitted)
inline constexpr const char *kOrderPlaced = "order_placed";
inline constexpr const char *kFill = "fill";
inline constexpr const char *kCancel = "cancel";
inline constexpr const char *kStopPlaced = "stop_placed";
inline constexpr const char *kStopMoved = "stop_moved";
inline constexpr const char *kStopFailed = "stop_failed";   // a protective stop refused: the position closed (an alert)
inline constexpr const char *kManualTrade = "manual_trade";
inline constexpr const char *kManualSell = "manual_sell";
inline constexpr const char *kConfigApplied = "config_applied";
inline constexpr const char *kConfigRefused = "config_refused";
inline constexpr const char *kPromote = "promote";
inline constexpr const char *kDemote = "demote";
inline constexpr const char *kLiveSwitch = "live_switch";
inline constexpr const char *kBreakerTrip = "breaker_trip";
inline constexpr const char *kBreakerReset = "breaker_reset";
inline constexpr const char *kHalt = "halt";
inline constexpr const char *kResume = "resume";
inline constexpr const char *kAiDecision = "ai_decision";
inline constexpr const char *kAiMemorySaved = "ai_memory_saved";
inline constexpr const char *kAiMemoryRollback = "ai_memory_rollback";
inline constexpr const char *kReadinessPass = "readiness_pass";
inline constexpr const char *kReadinessFail = "readiness_fail";
inline constexpr const char *kFeedsOwnerSwitch = "feeds_owner_switch";
inline constexpr const char *kTakeoverStep = "takeover_step";
inline constexpr const char *kAuditAnchor = "audit_anchor";   // a day's seal hash anchored outside (audit_anchor.h)
inline constexpr const char *kAutoPauseCleared = "auto_pause_cleared";
inline constexpr const char *kReadinessRelease = "readiness_release";   // A156: osa ready release (owner-manual)
inline constexpr const char *kFeedChange = "feed_change";   // a provider enabled / disabled in etc/feeds.json (osa feeds)
// written by the default sink itself (not an event type a caller emits)
inline constexpr const char *kDaySeal = "day_seal";

// Every event type a caller may emit, in the order of docs/audit.md
const std::vector<std::string> &event_types();
bool known_type(const std::string &type);

struct AuditEvent {
  std::string type;      // one of event_types()
  Ts epoch = 0;          // when it happened (UTC seconds); 0: the sink's clock
  std::string time;      // the same in US Eastern ISO ("" = filled from epoch)
  std::string core;      // "" when no core (halt, resume, takeover ...)
  std::string actor;     // kManager | kOwnerManual | kAi | kSystem
  J payload = J::object();
};

// The one interface. emit() must not throw and must not block trading for long (the default sink waits at most
// about a second for its file lock, then raises its one alert and drops the event).
class AuditSink {
public:
  virtual ~AuditSink() = default;
  virtual void emit(const AuditEvent &e) noexcept = 0;
  // the manager's cycle: close what is due (the default sink seals the days before today); others may ignore it
  virtual void tick(Ts now) noexcept { (void)now; }
};

// The process's sink (nullptr: none, emit does nothing)
void install(std::shared_ptr<AuditSink> sink);
std::shared_ptr<AuditSink> installed();
// The data root's default sink ($OSA_PROD_DATA/audit, alerts to $OSA_PROD_DATA/var/alerts.jsonl), installed
void install_default(const std::string &prod_data);

// The one call. Fills time / epoch / actor (ActorScope over the given actor) and hands it to the sink.
void emit(AuditEvent e) noexcept;
void tick(Ts now) noexcept;
bool quiet();   // true while a Quiet is alive on this thread

struct Quiet {
  Quiet();
  ~Quiet();
  Quiet(const Quiet &) = delete;
  Quiet &operator=(const Quiet &) = delete;
};

struct ActorScope {
  explicit ActorScope(const std::string &actor, const std::string &core = "");
  ~ActorScope();
  ActorScope(const ActorScope &) = delete;
  ActorScope &operator=(const ActorScope &) = delete;

private:
  std::string prev_actor_, prev_core_;
};
std::string scope_actor();   // "" when no ActorScope
std::string scope_core();

// ---- the helpers behind the one-line call sites ----

// A Session or HoldBook journal record: order -> order_placed, fill -> fill, cancel -> cancel, hold stop_level ->
// stop_moved; every other record type is not an audit event. core "" = the ActorScope's core. ai_core: the actor is
// kAi (else kManager), unless an ActorScope says otherwise.
void journal_event(const std::string &core, bool ai_core, const J &rec, Ts now) noexcept;
// The executor: a protective stop placed (moved = false) or moved; order id, symbol, side, price, shares, why
void stop(const std::string &core, bool ai_core, bool moved, std::uint64_t id, const std::string &symbol,
          const char *side, Px price, Qty qty, const std::string &why, Ts now) noexcept;
// The executor: a protective stop the session or the broker refused with no other stop working for the shares (the
// position is then closed: at the market in the regular session, outside it with the extended-hours exit limit and
// its ladder in PROD); action says which. The default sink also raises an error alert for it
void stop_failed(const std::string &core, bool ai_core, const std::string &symbol, const char *side, Px price, Qty qty,
                 const std::string &why, Ts now, const std::string &action = "closed at the market") noexcept;
// A manual order request answered (SIP cores and hold cores): action sell -> manual_sell, else manual_trade
void manual(const std::string &core, const J &request, const std::string &status, const std::string &reason, Ts now) noexcept;
// CoreHost: action refused -> config_refused, else config_applied (started | updated | stopped | disabled)
void config_change(const std::string &core, const std::string &action, const std::string &detail, const J &changes,
                   Ts now) noexcept;
// The runner: a pending model / broker change applied once the core was flat (config_applied, stage pending)
void config_pending_applied(const std::string &core, const J &changes, const std::string &detail, Ts now) noexcept;
// osa core promote: the promotion record (its "time" is the event time)
void promote(const std::string &core, const J &record) noexcept;
// The owner's live switch as read for a PROD core: live_switch when it differs from the last state seen (kept in
// <audit dir>/live_switch_seen.json with the default sink, else in memory); now 0 = the clock
void live_switch_seen(const std::string &core, const std::string &state, const std::string &why, Ts now = 0) noexcept;
// osa core clear-pause: the owner cleared the production core's held auto pause (report/gate.h)
void auto_pause_cleared(const std::string &core, const J &detail, Ts now) noexcept;
void readiness_release(const J &detail, Ts now) noexcept;   // A156: osa ready release (owner-manual)
void breaker_trip(const std::string &core, const std::string &why, Ts now) noexcept;
void halt(const std::string &reason, Ts now) noexcept;
void resume(Ts now) noexcept;
// An AI core's decision point (one model call): its reply, cost and error
void ai_decision(const std::string &core, bool ok, bool fresh, const J &decision, double cost_usd, const std::string &error,
                 Ts now) noexcept;
// An AI memory version saved (source review | manual) or a rollback (source rollback; of = the version restored)
void ai_memory_version(const std::string &core, const std::string &id, const std::string &source, const std::string &of,
                       Ts now) noexcept;

// ---- hooks for code on other branches (docs/audit.md "Hooks"): wired at their merge, one line each ----
void hook_readiness(bool pass, const J &detail, Ts now) noexcept;                     // osa ready
void hook_feeds_owner_switch(const std::string &from, const std::string &to, const J &detail, Ts now) noexcept;
void hook_takeover_step(const std::string &step, const J &detail, Ts now) noexcept;   // automate/osa_takeover.sh
void hook_demote(const std::string &core, const J &detail, Ts now) noexcept;
void hook_breaker_reset(const std::string &core, const std::string &why, Ts now) noexcept;

// osa feeds enable|disable (feeds_registry.h): a provider of the market, news or broker stack enabled or disabled;
// detail: the entry before and after, the file, and any chain left without a paid provider
void feed_change(const std::string &stack, const std::string &name, bool enabled, const std::string &reason, const J &detail,
                 Ts now) noexcept;

// osa audit anchor (audit_anchor.h, docs/audit.md "Anchoring"): what was done for one sealed day's seal hash
// (day, seal_sha256, each method's status)
void anchor_event(const J &detail, Ts now) noexcept;

}  // namespace osa::audit

#endif
