// SPDX-License-Identifier: GPL-3.0-or-later
#include "models.h"
#include "plan_list.h"

#include "ai_limits.h"
#include "calendar.h"
#include "audit.h"
#include "api_model.h"
#include "json_get.h"
#include "level2_context.h"
#include "switches.h"

#include <fcntl.h>
#include <signal.h>
#include <sys/wait.h>
#include <unistd.h>

extern char **environ;

#include <algorithm>
#include <chrono>
#include <ctime>
#include <cmath>
#include <cstdlib>
#include <filesystem>
#include <sstream>
#include <set>
#include <thread>

namespace fs = std::filesystem;

namespace osa {

// ---------------- SIP rules ----------------

void SipRulesStrategy::note(StrategyContext &ctx, const std::string &symbol, const std::string &result, const std::string &why) {
  std::string key = result + ": " + why;
  if(last_note_[symbol] == key) return;
  last_note_[symbol] = key;
  ctx.decide(J{{"symbol", symbol}, {"model", name()}, {"result", result}, {"why", why}});
}

void SipRulesStrategy::try_row(StrategyContext &ctx, const PlanRow &row) {
  const TradeSettings &s = ctx.settings();
  // A285: the old OSA refused "Bearish" only; "Mixed" (and any other) is refused only with refuse_mixed_direction
  if(!row.direction.empty() && row.direction != "Bullish" && (row.direction == "Bearish" || s.refuse_mixed_direction)) {
    pending_.erase(row.symbol);
    note(ctx, row.symbol, "refused", "direction " + row.direction + " (longs only)");
    return;
  }
  // A124 (the old OSA planner.h eligible): a long row whose Entry_State is "Below stop" (the price already traded under
  // the row's stop: the setup is broken) is refused, so no buy limit over a price already under the stop is placed and
  // filled before the executor's entry_broken check. "Missed" stays the core's missed_entry rule (executor offer).
  if(row.side == Dir::Long && row.entry_state == "Below stop") {
    pending_.erase(row.symbol);
    note(ctx, row.symbol, "refused", "entry state Below stop");
    return;
  }
  if(std::isfinite(row.score) && row.score < s.min_day_trade_score) {
    pending_.erase(row.symbol);
    note(ctx, row.symbol, "refused", "Day_Trade_Score under min_day_trade_score");
    return;
  }
  EntryPlan p;
  p.symbol = row.symbol;
  p.buy = row.buy;
  p.add = row.add;
  p.stop = row.stop;
  p.t1 = row.t1;
  p.t2 = row.t2;
  p.source = "sip_plan";
  std::string why;
  std::string applied;   // what the ported switches changed (added to the decision's reason)
  if(row.side == Dir::Long) {
    if(s.confirm_entry && confirmed_.count(row.symbol) && ex_.working(row.symbol)) {
      pending_.erase(row.symbol);
      note(ctx, row.symbol, "refused", "working (a confirmation entry keeps its levels)");
      return;
    }
    std::string wait = switches(ctx, row, p, applied);
    if(!wait.empty()) {
      pending_[row.symbol] = row;
      note(ctx, row.symbol, "waiting", wait);
      return;
    }
  }
  if(!shape(ctx, row, p, why)) {
    pending_.erase(row.symbol);
    note(ctx, row.symbol, "refused", why);
    return;
  }
  if(!memory_check(ctx, row, p)) {
    pending_.erase(row.symbol);
    note(ctx, row.symbol, "refused", "trade_memory: " + memo_[row.symbol].second);
    return;
  }
  OfferResult r = ex_.offer(ctx, p);
  if(r.status == Offer::Placed && p.source == "confirm_break") confirmed_.insert(row.symbol);
  if(r.status == Offer::Placed) placed(ctx, row, p);
  if(r.status == Offer::Placed && !entered_.count(row.symbol)) {
    Entered e;
    e.q = entry_features(ctx.config().name, name(), row, ctx.now());
    if(!regime_tag().empty()) e.q.regime = regime_tag();
    if(mem_) e.q.options_lean = ctx.options_lean(row.symbol).lean;   // recorded with the trade (absent: no fresh file)
    e.risk = applied.empty() ? dollars(row.buy - row.stop) : dollars(p.buy - p.stop);   // a switch moved the levels
    entered_[row.symbol] = e;
  }
  if(r.status == Offer::Retry) {
    pending_[row.symbol] = row;
    note(ctx, row.symbol, "waiting", r.reason);
    return;
  }
  pending_.erase(row.symbol);
  note(ctx, row.symbol, r.status == Offer::Placed ? "placed" : "refused", r.reason + (applied.empty() ? "" : "; " + applied));
}

void SipRulesStrategy::on_plan(StrategyContext &ctx, const PlanRow &row) {
  if(list_.on) {   // A258: the list decides: a listed symbol's row is refreshed (on_minute tries it this minute); a row
    auto it = list_.rows.find(row.symbol);   // whose symbol is not on the list in effect is not traded
    if(it != list_.rows.end()) it->second = row;
    return;
  }
  try_row(ctx, row);
}

void SipRulesStrategy::on_list(StrategyContext &ctx, const std::vector<PlanRow> &list) {
  for(const std::string &sym : list_.take(list, pending_)) note(ctx, sym, "dropped", "left the plan list (A258)");
  pending_.clear();   // the list is the state now (plan_list.h PlanListState): on_minute tries every listed row
}

// max_order_pct_adv: the most shares an entry at p.buy may take, from the 20-day mean dollar volume (0 or none known: no
// limit); the executor refuses a larger entry (Executor::offer)
void set_adv_cap(const TradeSettings &s, double adv, const std::string &adv_src, EntryPlan &p) {
  p.max_adv_qty = 0;
  p.adv_cap.clear();
  if(!(s.max_order_pct_adv > 0) || !(adv > 0) || p.buy <= 0) return;
  double adv_shares = adv / dollars(p.buy);
  p.max_adv_qty = std::max<Qty>(1, static_cast<Qty>(std::floor(adv_shares * s.max_order_pct_adv / 100.0 + 1e-9)));
  std::ostringstream o;
  o << s.max_order_pct_adv;
  p.adv_cap = o.str() + "% of the average daily volume " + std::to_string(std::llround(adv_shares)) + " shares (adv20_src " + adv_src + ")";
}

// The ported the old OSA core switches (CHANGELOG D6, A55), in the old OSA's order (trader_enter_main.inc:77-222): the sub-$1
// volume floor (eligible), the confirmation entry (list_runner), the big day gain gate (rules_gate), then the stop tier
// and the realistic targets. A refusal that depends on the price or the time waits: the old OSA read the row again each
// cycle; here it is offered again each minute.
std::string SipRulesStrategy::switches(StrategyContext &ctx, const PlanRow &row, EntryPlan &p, std::string &applied) {
  const TradeSettings &s = ctx.settings();
  const std::vector<Bar> &bars = ctx.market().bars(row.symbol);
  auto d = daily_.find(row.symbol);
  // adv20: the feed's daily stats first, else (adv20_source feed_then_store) the hourly bar store's; the source used
  // goes with the decision (adv20_src feed | store | none)
  double adv = 0;
  std::string adv_src = "none";
  if(d != daily_.end() && d->second.adv20 > 0) {
    adv = d->second.adv20;
    adv_src = "feed";
  } else if(s.adv20_source == "feed_then_store") {
    auto a = adv20_store_.find(row.symbol);
    if(a != adv20_store_.end() && a->second > 0) {
      adv = a->second;
      adv_src = "store";
    }
  }
  std::string why = min_adv20_reason(s, row, adv);
  if(!why.empty()) return why + " (adv20_src " + adv_src + ")";
  const std::string adv_note = s.min_avg_dollar_volume_20d > 0 && row.side == Dir::Long
                                   ? "adv20_src " + adv_src + (adv > 0 ? " " + std::to_string(std::llround(adv)) : std::string())
                                   : std::string();
  if(!why.empty()) return why;
  why = sub1_volume_reason(s, row, bars, ctx.now());
  if(!why.empty()) return why;
  if(s.confirm_entry && !ex_.working(row.symbol) && !ctx.day().entered.count(row.symbol)) {
    Confirm c = confirm_entry(s, bars, ctx.now(), p, why);
    if(c == Confirm::Wait) return why;
    if(c == Confirm::Enter) applied = why;
  }
  why = big_day_gain_reason(s, bars, ctx.last(row.symbol), d == daily_.end() ? 0.0 : d->second.prior_close);
  if(!why.empty()) return why;
  why = entry_filter_reason(s, row, bars, ctx.last(row.symbol), ctx.now());   // A489
  if(!why.empty()) return why;
  if(tech::tech_entry_on(s)) {   // the technical entry checks (tech_checks.h): wait and retry next minute
    auto th = tech_.find(row.symbol);
    why = tech::tech_entry_reason(s, row.news_rating, th == tech_.end() ? nullptr : &th->second, bars, ctx.last(row.symbol), ctx.now(),
                                  row.news_time);
    if(!why.empty()) return why;
  }
  // momentum_fade_block (a manual switch, docs/manual_switches.md): waits as the technical checks do; never an AI core
  if(s.momentum_fade_block && !is_ai_model(ctx.config().model)) {
    auto th = tech_.find(row.symbol);
    why = tech::momentum_fade_reason(s, th == tech_.end() ? nullptr : &th->second, bars, ctx.now());
    if(!why.empty()) return why;
  }
  why = halt_reason(s, ctx.halt(row.symbol), bars, ctx.now());   // A493
  if(why.empty()) why = room_reason(ctx, row.symbol);
  if(!why.empty()) return why;
  auto add = [&](const std::string &w) { applied += (applied.empty() ? "" : "; ") + w; };
  if(!adv_note.empty()) add(adv_note);
  // entry_price_mode last first, so the stop tiers are taken from the buy actually placed
  if(apply_entry_price(s, ctx.last(row.symbol), p, why)) add(why);
  if(apply_stop_tier(s, row, p, why)) add(why);
  if(apply_realistic_target(s, row, p, why)) add(why);
  std::string wide;
  why = apply_extended_rules(s, row, ctx.now(), p, wide);   // A493
  if(!wide.empty()) add(wide);
  set_adv_cap(s, adv, adv_src, p);
  return why;
}

std::string SipRulesStrategy::room_reason(StrategyContext &ctx, const std::string &symbol) {
  const TradeSettings &s = ctx.settings();
  if(!s.dynamic_positions && s.max_positions_per_theme <= 0) return "";
  std::set<std::string> names;
  for(const auto &kv : ctx.day().positions)
    if(kv.second.qty > 0) names.insert(kv.first);
  for(const Order *o : ctx.open_orders())
    if(o->in.purpose == Purpose::Entry && o->in.side == Side::Buy) names.insert(o->in.symbol);
  if(names.count(symbol)) return "";
  if(s.dynamic_positions && static_cast<int>(names.size()) >= regime_positions(s, regime_tag()))
    return "dynamic_positions: " + std::to_string(regime_positions(s, regime_tag())) + " of " + std::to_string(s.max_open_positions) +
           " positions in a " + regime_tag() + " market";
  if(s.max_positions_per_theme > 0 && theme_) {
    const std::string theme = theme_(symbol);
    int n = 0;
    if(!theme.empty())
      for(const std::string &x : names) n += theme_(x) == theme;
    if(n >= s.max_positions_per_theme) return "max_positions_per_theme: " + std::to_string(n) + " in " + theme;
  }
  return "";
}

// A halt takes a working buy back: it can't fill until trading begins again, and then at a price nobody planned with. The
// owner's own orders stay. The row is offered again once the stock trades (halt_reason), at the list's levels of then
void SipRulesStrategy::cancel_halted(StrategyContext &ctx) {
  const TradeSettings &s = ctx.settings();
  if(!s.halt_cancel) return;
  std::map<std::string, std::string> why;
  for(const Order *o : ctx.open_orders()) {
    if(o->in.purpose != Purpose::Entry || o->in.side != Side::Buy || o->in.tag == "manual") continue;
    const Halt h = ctx.halt(o->in.symbol);
    if(h.halted <= 0 || (h.halted < o->placed && halt_reason(s, h, ctx.market().bars(o->in.symbol), ctx.now()).rfind("halted", 0) != 0)) continue;
    why[o->in.symbol] = "halt_cancel: " + h.text;
  }
  for(const auto &kv : why) ex_.cancel_halted(ctx, kv.first, kv.second);
}

bool SipRulesStrategy::memory_check(StrategyContext &ctx, const PlanRow &row, EntryPlan &p) {
  const MemorySettings &m = ctx.config().memory;
  if(!mem_ || !m.enabled) return true;
  auto it = memo_.find(row.symbol);
  if(it == memo_.end()) {
    TradeRecord q = entry_features(ctx.config().name, name(), row, ctx.now());
    if(!regime_tag().empty()) q.regime = regime_tag();
    if(std::find(m.keys.begin(), m.keys.end(), "options_lean") != m.keys.end()) q.options_lean = ctx.options_lean(row.symbol).lean;
    MemoryStats st = mem_->lookup(q, m.keys, ctx.day_date(), m.lookback_days);
    MemoryVerdict v = memory_verdict(m, st);
    lookups_++;
    if(v.verdict == "poor") poor_++;
    if(v.applied) applied_++;
    J keys = J::object();
    for(const std::string &k : m.keys) keys[k] = q.key(k);
    J rec{{"type", "memory"}, {"symbol", row.symbol}, {"model", name()}, {"mode", m.mode == MemoryMode::Enforce ? "enforce" : "shadow"},
          {"keys", keys}, {"stats", st.to_json()}, {"verdict", v.verdict}, {"action", v.action}, {"applied", v.applied},
          {"lookback_days", m.lookback_days}, {"min_samples", m.min_samples}};
    ctx.decide(rec);
    std::string why = v.verdict + " (" + std::to_string(st.n) + " matches, win rate " + J(std::round(st.win_rate * 100) / 100).dump() +
                      ", avg R " + J(std::round(st.avg_r * 100) / 100).dump() + ")";
    bool skip = v.applied && v.action == "skip";
    it = memo_.emplace(row.symbol, std::make_pair(skip, why)).first;
    if(v.applied && v.action == "half_size") p.size *= 0.5;
  } else if(m.mode == MemoryMode::Enforce && !it->second.first && it->second.second.rfind("poor", 0) == 0 &&
            m.action == MemoryAction::HalfSize) {
    p.size *= 0.5;   // a retry of the same row keeps the half size
  }
  return !it->second.first;
}

void SipRulesStrategy::on_fill(StrategyContext &ctx, const Fill &f) {
  ex_.on_fill(ctx, f);
  if(f.side == Side::Buy) {
    auto it = entered_.find(f.symbol);
    if(it != entered_.end()) it->second.bought += f.qty;
  }
  record_closed(ctx);
}

void SipRulesStrategy::record_closed(StrategyContext &ctx) {
  const std::vector<ClosedTrade> &cl = ctx.day().closed;
  for(; closed_seen_ < cl.size(); closed_seen_++) {
    const ClosedTrade &c = cl[closed_seen_];
    if(!mem_) continue;
    TradeRecord r;
    auto it = entered_.find(c.symbol);
    if(it != entered_.end()) r = it->second.q;
    else {
      r.core = ctx.config().name;
      r.model = name();
      r.symbol = c.symbol;
      r.setup = "unknown";
      r.entry_bucket = r.price_band = r.gap_bucket = r.rvol_bucket = r.news = "unknown";
    }
    r.day = cal::iso(ctx.day_date());
    r.closed = c.closed;
    r.hold_min = r.entered ? static_cast<int>((c.closed - r.entered) / 60) : 0;
    r.pnl = dollars(c.pnl);
    if(it != entered_.end() && it->second.risk > 0 && it->second.bought > 0)
      r.r_mult = r.pnl / (it->second.risk * static_cast<double>(it->second.bought));
    r.source = "osa";
    if((r.regime.empty() || r.regime == "unknown") && !day_regime().empty()) r.regime = day_regime();
    if(mem_->add(r)) recorded_++;
    entered_.erase(c.symbol);
  }
}

J SipRulesStrategy::status() const {
  if(!mem_) return J();
  return J{{"memory", J{{"lookups", lookups_}, {"poor", poor_}, {"applied", applied_}, {"recorded", recorded_}}}};
}

void SipRulesStrategy::on_minute(StrategyContext &ctx) {
  record_closed(ctx);
  cancel_halted(ctx);
  std::vector<PlanRow> rows;
  if(list_.on) rows = list_.listed();   // A258: every listed row, every minute (a passing refusal is tried again)
  else
    for(const auto &kv : pending_) rows.push_back(kv.second);
  for(const PlanRow &r : rows) try_row(ctx, r);
}

// ---------------- AI models ----------------

ModelReply StubModel::decide(const std::string &, const J &, const std::string &, Ts) {
  ModelReply r;
  r.ok = true;
  r.fresh = !given_;
  r.decision = d_;
  given_ = true;
  return r;
}

ModelReply RecordedModel::decide(const std::string &, const J &, const std::string &, Ts now) {
  ModelReply r;
  r.ok = true;
  while(next_ < d_.size() && d_[next_].time <= now) {
    r.decision = d_[next_].decision;
    r.fresh = true;
    next_++;
  }
  return r;
}

ModelReply AiModel::review(const std::string &, const J &, const std::string &, Ts) {
  ModelReply r;
  r.error = "this model has no review";
  return r;
}

ModelReply StubModel::review(const std::string &, const J &context, const std::string &staging, Ts) {
  reviews++;
  last_review_context = context;
  ModelReply r;
  if(!rv_set_) {
    r.error = "the stub has no review";
    return r;
  }
  atomic_write((fs::path(staging) / "notes.md").string(), rv_notes_);
  if(!rv_setups_.empty()) atomic_write((fs::path(staging) / "setups.json").string(), rv_setups_);
  r.ok = true;
  r.cost_usd = rv_cost_;
  return r;
}

static std::string file_stamp(Ts now) {
  std::string stamp = cal::et_iso(now);
  for(char &c : stamp)
    if(c == ':' || c == '-' || c == 'T') c = '_';
  return stamp;
}

// the names of every *_API_KEY variable: each is removed in the child, so the tool runs on its own login, never on a key
static std::vector<std::string> api_key_var_names() {
  std::vector<std::string> names;
  for(char **e = ::environ; e && *e; ++e) {
    std::string kv(*e);
    size_t eq = kv.find('=');
    std::string k = kv.substr(0, eq);
    if(k.size() > 8 && k.compare(k.size() - 8, 8, "_API_KEY") == 0) names.push_back(k);
  }
  return names;
}

bool CliModel::spawn(const std::string &full, const std::string &cwd, const std::vector<std::string> &read,
                            const std::vector<std::string> &write, const std::string &out_file, ModelReply &r) {
  // the AI command-line tool: the program named by OSA_AI_CLI (no default: an AI core with backend "live" and no
  // tool configured fails its cycle with that reason)
  const char *cli_env = std::getenv("OSA_AI_CLI");
  const std::string cli = cli_env ? cli_env : "";
  if(cli.empty()) {
    r.error = "no AI command-line tool configured (OSA_AI_CLI)";
    return false;
  }
  // as the old OSA's agent runner: tools limited to reading the named folders and writing the named files (permission
  // rules take absolute paths: "/" + an absolute path), no shell, no web, no MCP servers
  std::vector<std::string> args{cli, "-p", full};
  if(!model_.empty()) {
    args.push_back("--model");
    args.push_back(model_);
  }
  for(const char *a : {"--output-format", "json", "--strict-mcp-config", "--allowedTools"}) args.push_back(a);
  for(const std::string &f : read) args.push_back("Read(/" + fs::absolute(f).string() + "/**)");
  for(const std::string &f : write) {
    args.push_back("Edit(/" + fs::absolute(f).string() + ")");
    args.push_back("Write(/" + fs::absolute(f).string() + ")");
  }
  for(const char *d : {"--disallowedTools", "Bash", "WebFetch", "WebSearch", "NotebookEdit"}) args.push_back(d);
  // the argv and the key names are built before fork (no allocation in the child)
  const std::vector<std::string> key_vars = api_key_var_names();
  std::vector<char *> argv;
  for(std::string &a : args) argv.push_back(a.data());
  argv.push_back(nullptr);
  pid_t pid = ::fork();
  if(pid < 0) {
    r.error = "fork failed";
    return false;
  }
  if(pid == 0) {
    ::setpgid(0, 0);
    if(::chdir(cwd.c_str()) != 0) ::_exit(127);
    int devnull = ::open("/dev/null", O_RDWR);
    int out = ::open(out_file.c_str(), O_WRONLY | O_CREAT | O_TRUNC, 0644);
    if(devnull >= 0) ::dup2(devnull, 0);
    if(out >= 0) ::dup2(out, 1);
    // its own login (cli auth): no API key variable is handed to it
    for(const std::string &k : key_vars) ::unsetenv(k.c_str());
    ::execvp(argv[0], argv.data());
    ::_exit(127);
  }
  ::setpgid(pid, pid);   // also from the parent: the group exists before any kill(-pid)
  child_ = Child();
  child_.pid = pid;
  child_.until = std::chrono::steady_clock::now() + std::chrono::seconds(timeout_);
  child_.out_file = out_file;
  return true;
}

bool CliModel::step(ModelReply &r) {
  if(child_.pid <= 0) return true;
  int status = 0;
  pid_t w = ::waitpid(child_.pid, &status, WNOHANG);
  auto now = std::chrono::steady_clock::now();
  if(w == child_.pid && !child_.termed) {
    ::kill(-child_.pid, SIGKILL);   // a helper the leader left behind in its group
    child_.pid = -1;
    J reply;
    std::string ignore;
    if(read_json(child_.out_file, reply, &ignore) && reply.is_object()) r.cost_usd = json_number(reply, "total_cost_usd");
    bool failed = !WIFEXITED(status) || WEXITSTATUS(status) != 0;
    if(failed) r.error = "the AI CLI exited " + std::to_string(WIFEXITED(status) ? WEXITSTATUS(status) : -1);
    // the owner 12/23 (rate limits): a rate limit / usage limit / overload answer blocks every AI CLI call of this
    // login for a while (ai_limits.h): the call is not retried, the next due call after the block is the retry
    std::string text, what;
    Ts reset_at = 0;
    read_text(child_.out_file, text);
    if(ai_limits_on() && cli_reply_limited(text, reset_at, what)) {
      Ts now_s = static_cast<Ts>(std::time(nullptr));
      Ts until = ai_limit_hit("ai_cli", now_s, reset_at, what);
      r.error = (r.error.empty() ? std::string("the AI CLI ") : r.error + ": ") + what + ", no AI CLI call until " +
                cal::et_iso(until) + " ET";
      r.limited = true;
    } else if(!failed) {
      ai_limit_ok("ai_cli");
    }
    return true;
  }
  if(!child_.termed && now > child_.until) {
    // past ai.timeout_sec: SIGTERM, then (A157) SIGKILL of the whole group after a short grace
    ::kill(-child_.pid, SIGTERM);
    ::kill(child_.pid, SIGTERM);
    child_.termed = true;
    child_.kill_at = now + std::chrono::seconds(kill_grace_sec_);
    return false;
  }
  if(child_.termed && (w == child_.pid || now >= child_.kill_at)) {
    ::kill(-child_.pid, SIGKILL);
    if(w != child_.pid) {
      ::kill(child_.pid, SIGKILL);
      ::waitpid(child_.pid, &status, 0);   // SIGKILL cannot be ignored: this returns at once
    }
    child_.pid = -1;
    r.error = "timed out";
    // A143: a killed call reports no cost, but it ran (and was billed) up to the time limit: an estimate counts
    // toward max_cost_usd_per_day, so timeouts cannot run past the daily cap
    r.cost_usd = timeout_cost_;
    r.cost_estimated = true;
    return true;
  }
  return false;
}

bool CliModel::run(const std::string &full, const std::string &cwd, const std::vector<std::string> &read,
                          const std::vector<std::string> &write, const std::string &out_file, ModelReply &r) {
  if(child_.pid > 0) {
    r.error = "an AI CLI call is already running";
    return false;
  }
  if(!spawn(full, cwd, read, write, out_file, r)) return false;
  while(!step(r)) std::this_thread::sleep_for(std::chrono::milliseconds(200));
  return r.error.empty();
}

void CliModel::abandon() {
  if(child_.pid <= 0) return;
  int status = 0;
  ::kill(-child_.pid, SIGKILL);
  ::kill(child_.pid, SIGKILL);
  ::waitpid(child_.pid, &status, 0);   // returns at once after SIGKILL
  child_.pid = -1;
}

bool CliModel::gated(ModelReply &r) const {
  std::string why = blocked_ ? blocked_() : std::string();
  if(why.empty()) {
    // the shared cooldown after a rate limit / overload answer (ai_limits.h): every AI CLI call of the login waits
    why = ai_limit_why("ai_cli", static_cast<Ts>(std::time(nullptr)));
    if(!why.empty()) r.limited = true;
  }
  if(why.empty()) return false;
  r.error = why + ": no AI CLI call";
  return true;
}

// the context file and the prompt of a decision call (decide and start)
static std::string decision_files(const std::string &prompt, const J &context, const std::string &folder, Ts now,
                                  std::string &dec_file, std::string &out_file, ModelReply &r) {
  std::string stamp = file_stamp(now);
  std::string ctx_file = (fs::path(folder) / ("context_" + stamp + ".json")).string();
  dec_file = (fs::path(folder) / ("decision_" + stamp + ".json")).string();
  out_file = (fs::path(folder) / ("reply_" + stamp + ".json")).string();
  J c = context;
  c["decision_file"] = dec_file;
  if(!atomic_write(ctx_file, c.dump(1), &r.error)) return "";
  return prompt + "\n\nThe context file is " + ctx_file + ". Write your decision as JSON to " + dec_file + " and nothing else.";
}

void CliModel::read_decision(ModelReply &r) const {
  // the decision file decides (as before), not the exit code
  if(r.error == "timed out" || r.error == "fork failed") return;
  J d;
  std::string why;
  if(!read_json(child_.dec_file, d, &why)) {
    if(r.error.empty()) r.error = why;
    return;
  }
  r.error.clear();
  r.ok = true;
  r.fresh = true;
  r.decision = d;
}

bool CliModel::start(const std::string &prompt, const J &context, const std::string &folder, Ts now, ModelReply &r) {
  r = ModelReply();
  if(child_.pid > 0) {
    r.error = "an AI CLI call is already running";
    return false;
  }
  if(gated(r)) return false;
  std::string dec_file, out_file;
  std::string full = decision_files(prompt, context, folder, now, dec_file, out_file, r);
  if(full.empty()) return false;
  std::vector<std::string> read{folder};
  for(const std::string &p : read_paths_) read.push_back(p);
  if(!spawn(full, folder, read, {dec_file}, out_file, r)) return false;
  child_.dec_file = dec_file;
  return true;
}

bool CliModel::poll(Ts, ModelReply &r) {
  if(child_.pid <= 0) {
    r.error = "no AI CLI call is running";
    return true;
  }
  std::string dec_file = child_.dec_file;
  ModelReply x;
  if(!step(x)) return false;
  child_.dec_file = dec_file;
  read_decision(x);
  r = x;
  return true;
}

ModelReply CliModel::decide(const std::string &prompt, const J &context, const std::string &folder, Ts now) {
  ModelReply r;
  if(!start(prompt, context, folder, now, r)) return r;
  while(!poll(now, r)) std::this_thread::sleep_for(std::chrono::milliseconds(200));
  return r;
}

ModelReply CliModel::review(const std::string &prompt, const J &context, const std::string &staging, Ts now) {
  ModelReply r;
  std::string stamp = file_stamp(now);
  std::string ctx_file = (fs::path(staging) / ("review_context_" + stamp + ".json")).string();
  std::string notes = (fs::path(staging) / "notes.md").string(), setups = (fs::path(staging) / "setups.json").string();
  if(!atomic_write(ctx_file, context.dump(1), &r.error)) return r;
  std::string full = prompt + "\n\nThe review context file is " + ctx_file + ". Edit " + notes + " (and " + setups +
                     " if you keep one); write nothing else.";
  std::string out_file = (fs::path(staging) / ("reply_" + stamp + ".json")).string();
  std::vector<std::string> read{staging};
  for(const std::string &p : read_paths_) read.push_back(p);
  if(run(full, staging, read, {notes, setups}, out_file, r)) r.ok = true;
  return r;
}

// A181: the review call started, not waited on (the same files and tools as review())
bool CliModel::start_review(const std::string &prompt, const J &context, const std::string &staging, Ts now, ModelReply &r) {
  r = ModelReply();
  if(child_.pid > 0) {
    r.error = "an AI CLI call is already running";
    return false;
  }
  if(gated(r)) return false;
  std::string stamp = file_stamp(now);
  std::string ctx_file = (fs::path(staging) / ("review_context_" + stamp + ".json")).string();
  std::string notes = (fs::path(staging) / "notes.md").string(), setups = (fs::path(staging) / "setups.json").string();
  if(!atomic_write(ctx_file, context.dump(1), &r.error)) return false;
  std::string full = prompt + "\n\nThe review context file is " + ctx_file + ". Edit " + notes + " (and " + setups +
                     " if you keep one); write nothing else.";
  std::string out_file = (fs::path(staging) / ("reply_" + stamp + ".json")).string();
  std::vector<std::string> read{staging};
  for(const std::string &p : read_paths_) read.push_back(p);
  if(!spawn(full, staging, read, {notes, setups}, out_file, r)) return false;
  child_.dec_file.clear();   // a review: no decision file
  return true;
}

bool CliModel::poll_review(Ts, ModelReply &r) {
  if(child_.pid <= 0) {
    r.error = "no AI CLI call is running";
    return true;
  }
  ModelReply x;
  if(!step(x)) return false;
  x.ok = x.error.empty();
  r = x;
  return true;
}

std::unique_ptr<AiModel> make_model(const CoreConfig &cfg, const std::vector<RecordedDecision> &recorded, const ApiDeps *api_deps,
                                    std::function<std::string()> blocked) {
  switch(cfg.ai.backend) {
    case AiBackend::Live:
      return std::make_unique<CliModel>(cfg.ai.model, cfg.ai.timeout_sec, std::move(blocked), cfg.ai.timeout_cost_usd);
    case AiBackend::Api: return std::make_unique<ApiModel>(cfg.ai, cfg.enabled, api_deps ? *api_deps : ApiDeps());
    case AiBackend::Recorded: return std::make_unique<RecordedModel>(recorded);
    default: return std::make_unique<StubModel>(J{{"schema", "trade_plan/1"}, {"entries", J::array()}});
  }
}

// ---------------- AI trader ----------------

static bool ticker_ok(const J &t) {
  if(!t.is_string()) return false;
  const std::string &s = t.get_ref<const std::string &>();
  if(s.empty() || s.size() > 10 || !(s[0] >= 'A' && s[0] <= 'Z')) return false;
  for(char c : s)
    if(!((c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '.' || c == '-')) return false;
  return true;
}

std::string validate_trade_plan(const J &d) {
  if(!d.is_object()) return "not a JSON object";
  if(!d.contains("schema") || !d["schema"].is_string() || d["schema"].get<std::string>() != "trade_plan/1")
    return "schema is not trade_plan/1";
  auto given = [](const J &o, const char *k) { return o.contains(k) && !o[k].is_null(); };
  auto tickers = [&](const char *k) -> std::string {
    if(!given(d, k)) return "";
    if(!d[k].is_array()) return std::string(k) + " is not a list";
    for(const J &t : d[k])
      if(!ticker_ok(t)) return std::string(k) + ": " + t.dump() + " is not a ticker";
    return "";
  };
  for(const char *k : {"cancel", "exit"}) {
    std::string w = tickers(k);
    if(!w.empty()) return w;
  }
  if(given(d, "cancel_all") && !d["cancel_all"].is_boolean()) return "cancel_all is not true / false";
  if(given(d, "side") && (!d["side"].is_string() || (d["side"] != "long" && d["side"] != "short" && d["side"] != "both")))
    return "side is not long / short / both";
  if(!given(d, "entries")) return "";
  if(!d["entries"].is_array()) return "entries is not a list";
  int i = 0;
  for(const J &e : d["entries"]) {
    std::string at = "entries[" + std::to_string(i++) + "]";
    if(!e.is_object()) return at + " is not an object";
    if(!ticker_ok(e.value("ticker", J()))) return at + ": no valid ticker";
    at += " " + e["ticker"].get<std::string>();
    if(given(e, "side") && (!e["side"].is_string() || (e["side"] != "long" && e["side"] != "short"))) return at + ": side is not long / short";
    if(given(e, "entry") && (!e["entry"].is_string() || (e["entry"] != "limit" && e["entry"] != "marketable")))
      return at + ": entry is not limit / marketable";
    bool marketable = given(e, "entry") && e["entry"] == "marketable";
    for(const char *k : {"buy", "stop", "target", "shares", "dollars"}) {
      if(!given(e, k)) continue;
      if(!e[k].is_number() || !std::isfinite(e[k].get<double>()) || e[k].get<double>() < 0) return at + ": " + k + " is not a number >= 0";
      // sane maxima (A141): a huge number would overflow the price / share conversions (px, the Qty cast)
      double cap = std::string(k) == "shares" ? kPlanMaxShares : std::string(k) == "dollars" ? kPlanMaxDollars : kPlanMaxPrice;
      if(e[k].get<double>() > cap) return at + ": " + k + " is over " + J(cap).dump();
    }
    if(!marketable && (!given(e, "buy") || e["buy"].get<double>() <= 0)) return at + ": no buy price (or \"entry\": \"marketable\")";
    for(const char *k : {"setup", "reason"})
      if(given(e, k) && !e[k].is_string()) return at + ": " + k + " is not text";
  }
  return "";
}

J AiTraderStrategy::context(StrategyContext &ctx) const {
  J cands = J::array();
  for(const auto &kv : candidates_) {
    const PlanRow &r = kv.second;
    // options_lean: OOA's options read of the ticker (options_lean.h: the near-expiry call / put volume and ratio,
    // the unusual activity flags, the short interest and the lean label), or {"lean": "absent", "why"}
    J cj{{"ticker", r.symbol}, {"buy", dollars(r.buy)}, {"stop", dollars(r.stop)}, {"t1", dollars(r.t1)},
         {"t2", dollars(r.t2)}, {"last", dollars(ctx.last(r.symbol))}, {"direction", r.direction},
         {"options_lean", ctx.options_lean(r.symbol).to_json()}};
    // H21: the screener's read of the row (what the rules cores see), when known
    auto put = [&](const char *k, double v, double mul = 1) {
      if(std::isfinite(v)) cj[k] = std::round(v * mul * 100) / 100;
    };
    put("score", r.score);
    put("change_pct", r.change, 100);
    put("rvol", r.rvol);
    put("news_points", r.catalyst);
    put("reward_risk", r.reward_risk);
    if(!r.entry_state.empty()) cj["entry_state"] = r.entry_state;
    // H21: the session so far from the minute bars: volume, high, low, VWAP, the last 30 minutes' move (the trend)
    {
      const std::vector<Bar> &bars = ctx.market().bars(r.symbol);
      Ts day0 = cal::from_et(ctx.day_date(), 0);
      double vol = 0, pv = 0;
      Px hi = 0, lo = 0, c30 = 0, last = 0;
      for(const Bar &b : bars) {
        if(b.t < day0 || b.t > ctx.now()) continue;
        vol += static_cast<double>(b.v);
        pv += static_cast<double>(b.v) * dollars((b.h + b.l + b.c) / 3);
        hi = std::max(hi, b.h);
        lo = lo == 0 ? b.l : std::min(lo, b.l);
        if(b.t <= ctx.now() - 30 * 60) c30 = b.c;
        last = b.c;
      }
      if(vol > 0) {
        J sj{{"volume", static_cast<std::int64_t>(vol)}, {"high", dollars(hi)}, {"low", dollars(lo)},
             {"vwap", std::round(pv / vol * 10000) / 10000}};
        if(c30 > 0) sj["move_30m_pct"] = std::round((dollars(last) / dollars(c30) - 1) * 10000) / 100;
        sj["above_vwap"] = dollars(last) >= pv / vol;
        cj["session"] = sj;
      }
    }
    cands.push_back(cj);
  }
  J pos = J::object();
  for(const auto &kv : ctx.day().positions)
    if(kv.second.qty > 0) pos[kv.first] = J{{"shares", kv.second.qty}, {"avg", dollars(kv.second.avg())}};
  for(const auto &kv : ctx.day().shorts)   // a short (allow_short): negative shares at the average sale price
    if(kv.second.qty > 0) pos[kv.first] = J{{"shares", -kv.second.qty}, {"avg", dollars(kv.second.avg())}, {"side", "short"}};
  J orders = J::array();
  for(const Order *o : ctx.open_orders())
    orders.push_back(J{{"ticker", o->in.symbol}, {"side", side_name(o->in.side)}, {"purpose", purpose_name(o->in.purpose)},
                       {"limit", dollars(o->in.limit)}, {"stop", dollars(o->in.stop)}, {"qty", o->in.qty}});
  J c{{"schema", "context/1"},
       {"day", cal::iso(ctx.day_date())},
       {"now", cal::et_iso(ctx.now())},
       {"phase", cal::session_name(cal::session_at(ctx.now()))},
       // A492: the day's real hours, a fact for the AI (13:00 and 17:00 on an early close day)
       {"hours", {{"regular_open", "09:30"},
                  {"regular_close", cal::hhmm(cal::close_minute(ctx.day_date()))},
                  {"day_end", cal::hhmm(cal::session_end_minute(ctx.day_date(), cal::Session::Post))},
                  {"early_close", cal::is_early_close(ctx.day_date())}}},
       {"candidates", cands},
       {"positions", pos},
       {"orders", orders},
       {"realized", dollars(ctx.day().realized)},
       {"allow_short", ctx.settings().allow_short}};
  if(market_.table) c["market_table"] = market_.table();   // A476
  if(market_.learning) {   // A472
    J l = market_.learning();
    if(!l.is_null()) c["learning"] = std::move(l);
  }
  if(!ctx.owner().none()) c["owner_controls"] = ctx.owner().to_json();   // A485: what the owner holds back by hand now
  {   // Level 2 as data (docs/level2.md "The AI cores"): the book of each candidate, position and order; no rule
    std::vector<std::string> l2;
    auto add = [&l2](const std::string &t) { if(!t.empty() && std::find(l2.begin(), l2.end(), t) == l2.end()) l2.push_back(t); };
    for(const auto &x : cands) add(x.value("ticker", ""));
    for(const auto &kv : pos.items()) add(kv.key());
    for(const auto &o : orders) add(o.value("ticker", ""));
    c["level2"] = level2::context_for(l2);
  }
  if(!wake_.empty()) c["news_now"] = wake_;   // H21 / A250b: the strong news item that woke this decision
  const AiSettings &ai = ctx.config().ai;
  if(gate_mode(ctx.config()) == GateMode::AiVirtualFree) {
    // D18: the AI sets its own risk; it is told only what the account and the cost cap allow
    Money spendable = ctx.day().cash;
    for(const Order *o : ctx.open_orders())
      if(o->in.purpose == Purpose::Entry && o->in.side == Side::Buy) spendable -= o->in.limit * o->in.qty;
    c["risk"] = J{{"mode", "own"},
                  {"cash", dollars(ctx.day().cash)},
                  {"buying_power", dollars(std::max<Money>(spendable, 0))},
                  {"default_size_dollars", ctx.settings().max_position_dollars},
                  {"ai_cost_today_usd", cost_},
                  {"max_cost_usd_per_day", ai.max_cost_usd_per_day},
                  // C8: in virtual no stop is required, an entry has no time limit and nothing is flattened; D47: a
                  // position is held overnight into the next session too. Paper / live keep the flatten and the day end
                  {"stop_required", false},
                  {"entry_time_limit_min", 0},
                  {"flatten", "none: positions are held until you exit them, overnight too (carried into the next session)"}};
  } else {
    c["risk"] = J{{"mode", "rules"}};
    c["limits"] = trade_settings_json(ctx.settings());
  }
  if(mem_) {   // the core's own memory, and only the memories shared with it (ai.memory_share_from)
    c["memory"] = mem_->read_context(ai.memory_trades_in_context);
    if(!shared_.empty()) {
      J sh = J::array();
      for(const auto &m : shared_) sh.push_back(m->read_context(0));
      c["shared_memory"] = sh;
    }
  }
  return c;
}

// The setup a plan entry names: its "setup", else the first [tag] of its reason, else "untagged"
static std::string setup_of(const J &e) {
  std::string s = e.contains("setup") && e["setup"].is_string() ? e["setup"].get<std::string>() : "";
  if(s.empty()) {
    std::string r = e.contains("reason") && e["reason"].is_string() ? e["reason"].get<std::string>() : "";
    size_t a = r.find('['), b = a == std::string::npos ? a : r.find(']', a);
    if(b != std::string::npos && b > a + 1 && b - a <= 60) s = r.substr(a + 1, b - a - 1);
  }
  if(s.size() > 60) s.resize(60);
  return s.empty() ? "untagged" : s;
}

void AiTraderStrategy::set_memory(std::unique_ptr<AiMemory> own, std::vector<std::unique_ptr<AiMemory>> shared,
                                  std::string review_prompt) {
  mem_ = std::move(own);
  shared_ = std::move(shared);
  review_prompt_ = std::move(review_prompt);
  give_read_paths();
}

void AiTraderStrategy::set_market(AiMarket m) {
  market_ = std::move(m);
  give_read_paths();
}

void AiTraderStrategy::give_read_paths() {
  std::vector<std::string> read;
  if(mem_ && !mem_->folder().empty()) read.push_back(mem_->folder());
  for(const auto &m : shared_)
    if(!m->folder().empty()) read.push_back(m->folder());
  if(!market_.folder.empty()) read.push_back(market_.folder);
  if(!market_.learning_folder.empty()) read.push_back(market_.learning_folder);
  model_->set_read_paths(read);
}

void AiTraderStrategy::on_fill(StrategyContext &ctx, const Fill &f) {
  ex_.on_fill(ctx, f);
  if(f.side == Side::Buy || f.side == Side::Short) {   // a short sale opens its round trip as a buy does
    auto it = entered_.find(f.symbol);
    if(it != entered_.end()) {
      if(it->second.bought == 0) it->second.q.entered = f.t;
      it->second.bought += f.qty;
    }
  }
  record_closed(ctx);
}

// New round trips -> the core's own trade records (memory only; once each by id, so a rebuilt day adds none twice)
void AiTraderStrategy::record_closed(StrategyContext &ctx) {
  const std::vector<ClosedTrade> &cl = ctx.day().closed;
  for(; closed_seen_ < cl.size(); closed_seen_++) {
    const ClosedTrade &c = cl[closed_seen_];
    if(!mem_) continue;
    TradeRecord r;
    auto it = entered_.find(c.symbol);
    if(it != entered_.end()) r = it->second.q;
    else {
      r.model = name();
      r.symbol = c.symbol;
      r.setup = "unknown";
      r.entry_bucket = r.price_band = r.gap_bucket = r.rvol_bucket = r.news = "unknown";
    }
    r.core = ctx.config().name;
    r.day = cal::iso(ctx.day_date());
    r.closed = c.closed;
    if((r.regime.empty() || r.regime == "unknown") && !day_regime().empty()) r.regime = day_regime();
    r.hold_min = r.entered ? static_cast<int>((c.closed - r.entered) / 60) : 0;
    r.pnl = dollars(c.pnl);
    if(it != entered_.end() && it->second.risk > 0 && it->second.bought > 0)
      r.r_mult = r.pnl / (it->second.risk * static_cast<double>(it->second.bought));
    r.source = "osa";
    std::string why;
    if(mem_->add_trade(r, &why)) recorded_++;
    else if(!why.empty()) ctx.decide(J{{"model", "ai_trader"}, {"result", "error"}, {"why", "memory: " + why}});
    if(it != entered_.end()) entered_.erase(it);
  }
}

J AiTraderStrategy::carry_info(const std::string &symbol) {
  J info = ex_.carry_info(symbol);
  auto it = entered_.find(symbol);
  if(it != entered_.end())
    info["memory"] = J{{"record", it->second.q.to_json()}, {"risk", it->second.risk}, {"bought", it->second.bought}};
  return info;
}

void AiTraderStrategy::take_carried_record(StrategyContext &ctx, const Carry &c) {
  if(c.plan.is_object() && c.plan.contains("memory") && c.plan["memory"].is_object()) {
    const J &m = c.plan["memory"];
    Entered en;
    std::string why;
    if(carried_record(m.value("record", J()), c.from_day, en.q, &why)) {   // A262: an empty day no longer drops it
      en.risk = json_number(m, "risk");
      en.bought = static_cast<Qty>(json_whole(m, "bought"));
      entered_[c.symbol] = en;
    } else
      ctx.decide(J{{"symbol", c.symbol}, {"model", "ai_trader"}, {"result", "error"}, {"why", "memory: " + why}});
  }
}

bool AiTraderStrategy::on_carry_in(StrategyContext &ctx, const Carry &c) {
  ex_.adopt(ctx, c.symbol, c.plan);
  take_carried_record(ctx, c);
  ctx.decide(J{{"symbol", c.symbol}, {"model", "ai_trader"}, {"action", "carried_in"}, {"qty", c.qty}, {"from_day", c.from_day},
               {"why", "held overnight in virtual (D47): its stop and target are placed again"}});
  return true;
}

J AiTraderStrategy::status() const {
  if(!mem_) return J();
  return J{{"ai_memory", J{{"version", mem_->current_version()}, {"recorded", recorded_}, {"review", last_review_},
                           {"cost_usd", std::round(cost_ * 10000) / 10000}}}};
}

void AiTraderStrategy::apply(StrategyContext &ctx, const J &d) {
  std::string bad = validate_trade_plan(d);
  if(!bad.empty()) {
    ctx.decide(J{{"model", "ai_trader"}, {"result", "rejected"}, {"why", "malformed trade_plan/1: " + bad}});
    return;
  }
  if(json_flag(d, "cancel_all")) {
    for(const auto &kv : candidates_) ex_.cancel_entry(ctx, kv.first, "the model cancelled all");
    for(const Order *o : ctx.open_orders())
      if(o->in.purpose == Purpose::Entry) ex_.cancel_entry(ctx, o->in.symbol, "the model cancelled all");
  }
  if(d.contains("cancel") && d["cancel"].is_array())
    for(const J &t : d["cancel"])
      if(t.is_string()) ex_.cancel_entry(ctx, t.get<std::string>(), "the model cancelled it");
  if(d.contains("exit") && d["exit"].is_array())
    for(const J &t : d["exit"])
      if(t.is_string() && !ex_.exit_position(ctx, t.get<std::string>(), "the model exited it"))
        ctx.decide(J{{"symbol", t}, {"model", "ai_trader"}, {"result", "ignored"}, {"why", "exit: nothing held"}});
  if(d.contains("settings")) ctx.decide(J{{"model", "ai_trader"}, {"result", "ignored"}, {"why", "settings changes are not in osa_prod yet"}});
  if(!d.contains("entries") || !d["entries"].is_array()) return;
  const AiSettings &ai = ctx.config().ai;
  for(const J &e : d["entries"]) {
    std::string sym = e["ticker"].get<std::string>();
    // allow_short (the old OSA cpp/osa_trader/short_trader.h:187-191, short_gate; CHANGELOG A55): a short entry is
    // refused unless the core has allow_short; with it, the short goes to the executor's short side (a short sale at
    // `buy`; the cover stop over it and the cover target under it, both required in rules mode and placed when given in
    // virtual own mode, D18) and the risk gate's short checks
    // typed reads: a null (validate_trade_plan: left out) or another type is the default, never a throw (A141)
    bool short_side = json_text(e, "side", json_text(d, "side", "long")) == "short";
    if(short_side && !ctx.settings().allow_short) {
      ctx.decide(J{{"symbol", sym}, {"model", "ai_trader"}, {"result", "refused"}, {"why", "allow_short is off"}});
      continue;
    }
    auto num = [&](const char *k) -> double { return e.contains(k) && e[k].is_number() ? e[k].get<double>() : 0.0; };
    EntryPlan p;
    p.symbol = sym;
    if(short_side) p.side = Dir::Short;
    double buy = num("buy");
    if(json_text(e, "entry") == "marketable") {
      Px last = ctx.last(sym);
      if(last > 0) buy = dollars(last) * (1.0 + (short_side ? -1.0 : 1.0) * ai.marketable_pct / 100.0);   // a short sells under
    }
    p.buy = tick_round(px(buy));
    p.stop = px(num("stop"));
    p.t1 = px(num("target"));
    p.t2 = p.t1;
    p.ttl_min = ai.entry_ttl_min;
    p.source = "ai";
    p.own_risk = true;   // the executor applies it only when the core's gate is AiVirtualFree (D18)
    if(num("shares") > 0) p.shares = static_cast<Qty>(num("shares"));
    else if(num("dollars") > 0 && p.buy > 0) p.shares = static_cast<Qty>(px(num("dollars")) / p.buy);
    proposals_++;
    OfferResult r = ex_.offer(ctx, p);
    if(r.status == Offer::Placed && mem_) {   // what the trade record will carry when it closes
      Entered en;
      en.q.core = ctx.config().name;
      en.q.model = name();
      en.q.symbol = sym;
      en.q.setup = setup_of(e);
      en.q.entry_bucket = entry_bucket(ctx.now());
      en.q.price_band = price_band(dollars(p.buy));
      auto cr = candidates_.find(sym);
      en.q.gap_bucket = cr != candidates_.end() ? gap_bucket(cr->second.change) : "unknown";
      en.q.rvol_bucket = cr != candidates_.end() ? rvol_bucket(cr->second.rvol) : "unknown";
      en.q.news = cr != candidates_.end() ? news_flag(cr->second.catalyst) : "unknown";
      en.q.options_lean = ctx.options_lean(sym).lean;
      en.q.entered = ctx.now();
      en.q.day = cal::iso(ctx.day_date());   // A262: so a carry's record reads back (the close sets it again)
      // a short's record says so, with its risk over the sale (records made before 12/25 stay as they were kept)
      en.q.side = short_side ? "short" : "long";
      en.risk = p.stop > 0 ? dollars(short_side ? p.stop - p.buy : p.buy - p.stop) : 0;
      entered_[sym] = en;
    }
    J rec{{"symbol", sym}, {"model", "ai_trader"},
          {"result", r.status == Offer::Placed ? "placed" : r.status == Offer::Retry ? "not now" : "refused"},
          {"why", r.reason}, {"reason", e.contains("reason") && e["reason"].is_string() ? e["reason"].get<std::string>() : ""}};
    ctx.decide(rec);
  }
}

// the review's log record and result (A181: shared by the blocking and the asynchronous review)
static MemoryReviewResult finish_review(AiMemory &mem, MemoryReviewJob &job, const std::string &result, const std::string &why) {
  job.rec["result"] = result;
  job.rec["why"] = why;
  mem.log_review(job.rec);
  job.out.result = result;
  job.out.why = why;
  job.out.cost_usd = job.rec["cost_usd"].get<double>();
  if(job.rec.contains("version")) job.out.version = job.rec["version"].get<std::string>();
  job.done = true;
  return job.out;
}

bool begin_memory_review(AiModel &model, AiMemory &mem, const std::vector<std::unique_ptr<AiMemory>> &shared,
                         const std::string &prompt, const AiSettings &ai, const MemoryReviewInput &in, MemoryReviewJob &job) {
  job = MemoryReviewJob();
  MemoryReviewResult &out = job.out;
  const std::string &day = in.day;
  job.day = day;
  job.now = in.now;
  // a restart rebuilding the day: the review already ran (its cost counts again toward the cap, it is not rerun)
  Ts through = 0;
  for(const J &r : mem.reviews()) {
    if(json_text(r, "day") == day && in.again) continue;   // A490: the day's trades count as new again
    if(json_text(r, "day") == day) {
      out.already = true;
      out.cost_usd = json_number(r, "cost_usd");
      out.result = json_text(r, "result");
      job.done = true;
      return false;
    }
    through = std::max(through, static_cast<Ts>(json_whole(r, "through")));
  }
  job.rec = J{{"day", day}, {"time", cal::et_iso(in.now)}, {"through", in.now}, {"cost_usd", 0.0}};
  auto finish = [&](const std::string &result, const std::string &why) {
    finish_review(mem, job, result, why);
    return false;
  };
  if(!model.can_review()) return finish("skipped", "this model has no review (a recorded or stub replay)");
  if(ai.max_cost_usd_per_day > 0 && in.cost_today >= ai.max_cost_usd_per_day) return finish("skipped", "max_cost_usd_per_day reached");
  // what happened since the last review
  J fresh = J::array(), today = J::array();
  for(const TradeRecord &t : mem.trades()) {
    if(t.closed > through) fresh.push_back(t.to_json());
    if(t.day == day) today.push_back(t.to_json());
  }
  // A29: the review runs every trading day, also a day with no trade and no entry: the day's decisions and refused
  // entries are in its context (a day the AI stood aside, or was refused, is something to learn from too)
  J today_dec = J::array(), today_ref = J::array(), counts = J::object(), today_fills = J::array();
  std::vector<J> fills;
  long n_dec = 0, n_ref = 0;
  const size_t keep = 200;   // the newest 200 of each in the context
  if(!in.day_folder.empty()) {
    std::vector<J> all;
    for(const J &r : read_jsonl((fs::path(in.day_folder) / "decisions.jsonl").string())) {
      if(json_text(r, "action") == "memory_review") continue;
      std::string res = r.contains("result") ? json_text(r, "result") : json_text(r, "action");
      if(!res.empty()) counts[res] = counts.value(res, 0) + 1;
      all.push_back(r);
    }
    n_dec = static_cast<long>(all.size());
    for(size_t i = all.size() > keep ? all.size() - keep : 0; i < all.size(); i++) today_dec.push_back(all[i]);
    std::vector<J> refs;
    for(const J &r : read_jsonl((fs::path(in.day_folder) / "journal.jsonl").string())) {
      if(json_text(r, "type") == "refused") refs.push_back(r);
      if(json_text(r, "type") == "fill") fills.push_back(r);   // A281 (H19): what it bought and sold today
    }
    n_ref = static_cast<long>(refs.size());
    for(size_t i = refs.size() > keep ? refs.size() - keep : 0; i < refs.size(); i++) today_ref.push_back(refs[i]);
    for(size_t i = fills.size() > keep ? fills.size() - keep : 0; i < fills.size(); i++) today_fills.push_back(fills[i]);
  }
  else {   // A490: a hold core's calls and fills of the day, from its book's own files
    auto last_of = [&](const J &from, J &to) {
      for(size_t i = from.size() > keep ? from.size() - keep : 0; i < from.size(); i++) to.push_back(from[i]);
    };
    for(const J &r : in.decisions) counts[json_text(r, "result")] = counts.value(json_text(r, "result"), 0) + 1;
    n_dec = static_cast<long>(in.decisions.size());
    n_ref = static_cast<long>(in.refused.size());
    for(const J &r : in.fills) fills.push_back(r);
    last_of(in.decisions, today_dec);
    last_of(in.refused, today_ref);
    last_of(in.fills, today_fills);
  }
  std::string why;
  std::string staging = mem.stage(&why);
  if(staging.empty()) return finish("error", why);
  const MemoryCaps &cap = mem.caps();
  J mc = mem.read_context(ai.memory_trades_in_context);
  bool notes_full = mc["notes_bytes"].get<long>() * 10 >= cap.max_notes_bytes * 8;
  bool setups_full = mc["setups_bytes"].get<long>() * 10 >= cap.max_setups_bytes * 8;
  J rc{{"schema", "review_context/1"},
       {"core", in.core},
       {"day", day},
       {"now", cal::et_iso(in.now)},
       {"results", J{{"trades_since_last_review", fresh},
                     {"trades_today", today},
                     {"realized_today", in.realized_today},
                     {"entries_proposed_today", in.proposals},
                     // A281 (H19): the review was told only closed trades, so a buy still held read as "never
                     // filled" (12/22: a false note that ASTS never filled)
                     {"fills_today", today_fills},
                     {"fills_today_total", static_cast<long>(fills.size())},
                     {"holding_now", in.holding},
                     {"holding_note", "fills_today: every fill of the day (BUY, SELL, SHORT, COVER); holding_now: "
                                      "the positions still open at this review (carried to the next session)"}}},
       {"today", J{{"decisions", today_dec},
                   {"decisions_total", n_dec},
                   {"decision_counts", counts},
                   {"refused_entries", today_ref},
                   {"refused_total", n_ref},
                   {"note", "the newest 200 decisions and refused entries of the day (the risk gate's refusals; a "
                            "refused or not placed AI entry is also a decision with its result and why)"}}},
       {"memory", mc},
       {"staging", J{{"folder", staging},
                     {"notes", (fs::path(staging) / "notes.md").string()},
                     {"setups", (fs::path(staging) / "setups.json").string()}}},
       {"caps", J{{"max_notes_bytes", cap.max_notes_bytes}, {"max_setups_bytes", cap.max_setups_bytes},
                  {"notes_full", notes_full}, {"setups_full", setups_full}}},
       {"ai_cost_today_usd", in.cost_today},
       {"max_cost_usd_per_day", ai.max_cost_usd_per_day}};
  if(in.again)
    rc["earlier_review"] = "This day was reviewed before, from a context that lacked some of the day's calls, fills or positions. This "
                           "context replaces that one: correct what the current notes say about the day where it is wrong.";
  if(!shared.empty()) {
    J sh = J::array();
    for(const auto &m : shared) sh.push_back(m->read_context(0));
    rc["shared_memory"] = sh;
  }
  // A181: the model's review is started, not waited on, where the model can (the CLI model): the manager polls it
  ModelReply r;
  if(model.start_review(prompt, rc, staging, in.now, r)) return true;
  end_memory_review(mem, job, r);
  return false;
}

MemoryReviewResult end_memory_review(AiMemory &mem, MemoryReviewJob &job, const ModelReply &r) {
  const std::string &day = job.day;
  std::string why;
  job.rec["cost_usd"] = r.cost_usd;
  auto finish = [&](const std::string &result, const std::string &w) { return finish_review(mem, job, result, w); };
  if(!r.ok) return finish("error", r.error);
  std::string notes, setups;
  if(!mem.read_stage(notes, setups, &why)) return finish("refused", why);
  J cur = mem.setups(), next;
  bool same_setups = false;
  try {
    next = setups.empty() ? J() : J::parse(setups);
    same_setups = next == cur;
  } catch(...) {
  }
  if(notes == mem.notes() && same_setups) return finish("unchanged", "the review kept the notes and setups as they were");
  std::string id;
  if(!mem.write_notes_version(day, notes, setups, "review", job.now, id, &why))
    return finish("refused", why + " (the previous version is kept)");
  job.rec["version"] = id;
  return finish("saved", "new version " + id);
}

MemoryReviewResult run_memory_review(AiModel &model, AiMemory &mem, const std::vector<std::unique_ptr<AiMemory>> &shared,
                                     const std::string &prompt, const AiSettings &ai, const MemoryReviewInput &in) {
  MemoryReviewJob job;
  if(!begin_memory_review(model, mem, shared, prompt, ai, in, job)) return job.out;
  ModelReply r;
  while(!model.poll_review(in.now, r)) std::this_thread::sleep_for(std::chrono::milliseconds(200));
  return end_memory_review(mem, job, r);
}

void AiTraderStrategy::review(StrategyContext &ctx) {
  reviewed_ = true;
  record_closed(ctx);
  MemoryReviewInput in;
  in.core = ctx.config().name;
  in.day = cal::iso(ctx.day_date());
  in.now = ctx.now();
  in.realized_today = dollars(ctx.day().realized);
  in.proposals = proposals_;
  in.cost_today = cost_;
  in.day_folder = ctx.day_folder();
  for(const auto &kv : ctx.day().positions)   // A281 (H19)
    if(kv.second.qty > 0) in.holding.push_back(J{{"symbol", kv.first}, {"side", "long"}, {"qty", kv.second.qty}, {"avg", dollars(kv.second.avg())}});
  for(const auto &kv : ctx.day().shorts)
    if(kv.second.qty > 0) in.holding.push_back(J{{"symbol", kv.first}, {"side", "short"}, {"qty", kv.second.qty}, {"avg", dollars(kv.second.avg())}});
  if(begin_memory_review(*model_, *mem_, shared_, review_prompt_, ctx.config().ai, in, review_job_)) {
    reviewing_ = true;   // A181: polled on the next minutes (on_minute), never waited on
    return;
  }
  review_done(ctx, review_job_.out);
}

void AiTraderStrategy::review_done(StrategyContext &ctx, const MemoryReviewResult &r) {
  cost_ += r.cost_usd;
  last_review_ = r.result;
  if(r.already) return;
  J d{{"model", "ai_trader"}, {"action", "memory_review"}, {"result", r.result}, {"why", r.why}, {"cost_usd", r.cost_usd}};
  if(!r.version.empty()) d["version"] = r.version;
  ctx.decide(d);
}

void AiTraderStrategy::on_day_end(StrategyContext &ctx) {
  if(reviewing_) {   // A181: a review still running at the day end is stopped and logged as an error
    model_->abandon();
    reviewing_ = false;
    ModelReply r;
    r.error = "the review was still running at the day end: stopped";
    review_done(ctx, end_memory_review(*mem_, review_job_, r));
  }
  if(pending_) {   // A165: a call still running at the day end gets no answer (its plan would be for a closed day)
    model_->abandon();
    pending_ = false;
    ctx.decide(J{{"model", "ai_trader"}, {"result", "error"}, {"why", "the model call was still running at the day end: stopped"}});
  }
  record_closed(ctx);
}

void AiTraderStrategy::take_reply(StrategyContext &ctx, const ModelReply &r) {
  audit::ai_decision(ctx.config().name, r.ok, r.fresh, r.decision, r.cost_usd, r.error, ctx.now());
  cost_ += r.cost_usd;
  if(!r.ok) {
    J e{{"model", "ai_trader"}, {"result", "error"}, {"why", r.error}};
    if(r.cost_usd > 0) e["cost_usd"] = r.cost_usd;   // a timed-out call: the estimate counted toward the cap (A143)
    if(r.cost_estimated) e["cost_estimated"] = true;
    ctx.decide(e);
    return;
  }
  if(!r.fresh) return;
  // A141: a plan that throws while it is applied is journaled as rejected (the rest of the day goes on); the same
  // recorded plan throws the same way on a restart's replay, so the replay stays the same
  if(market_.screen && r.decision.is_object() && r.decision.contains("screen") && r.decision["screen"].is_array() &&
     !market_.screen(ctx.now(), r.decision["screen"], json_text(r.decision, "screen_why")))   // A476: its list of stocks
    ctx.decide(J{{"model", "ai_trader"}, {"result", "error"}, {"why", "its list of stocks could not be kept"}});
  if(market_.suggest && r.decision.is_object() && r.decision.contains("suggest") && r.decision["suggest"].is_array() &&
     !market_.suggest(ctx.now(), r.decision["suggest"]))   // A472: written down, never applied
    ctx.decide(J{{"model", "ai_trader"}, {"result", "error"}, {"why", "its suggested settings could not be kept"}});
  try {
    apply(ctx, r.decision);
  } catch(const std::exception &ex) {
    ctx.decide(J{{"model", "ai_trader"}, {"result", "rejected"}, {"why", std::string("the trade plan could not be applied: ") + ex.what()}});
  }
}

void AiTraderStrategy::on_list(StrategyContext &, const std::vector<PlanRow> &list) {
  std::map<std::string, PlanRow> next;
  for(const PlanRow &r : list) next[r.symbol] = r;
  for(const auto &kv : candidates_)
    if(!next.count(kv.first) && ex_.working(kv.first)) next[kv.first] = kv.second;
  candidates_.swap(next);
}

void AiTraderStrategy::on_minute(StrategyContext &ctx) {
  const AiSettings &ai = ctx.config().ai;
  cal::EtTime et = cal::to_et(ctx.now());
  record_closed(ctx);
  // A165: a running call is only polled (never waited on): its plan is applied at the first minute after it ends;
  // until then this core keeps its exits (the executor runs on every bar) and no other core is held
  if(pending_) {
    ModelReply r;
    if(!model_->poll(ctx.now(), r)) return;
    pending_ = false;
    take_reply(ctx, r);
    return;
  }
  if(reviewing_) {   // A181: the day's review runs as a decision call does: polled, never waited on
    ModelReply r;
    if(!model_->poll_review(ctx.now(), r)) return;
    reviewing_ = false;
    review_done(ctx, end_memory_review(*mem_, review_job_, r));
    return;
  }
  if(mem_ && ai.memory && !reviewed_ && et.minute >= ai.review_at) {   // once a day, after the close
    review(ctx);
    if(reviewing_) return;   // A181: running; no decision call starts while it does (one AI call at a time)
  }
  cal::Session ses = cal::session_at(ctx.now());
  if(ses == cal::Session::Closed || et.minute < ai.window_start || et.minute >= ai.window_end) return;
  int every = ai.backend == AiBackend::Recorded ? 1 : (ses == cal::Session::Regular ? ai.every_min : ai.every_min_ext);
  // A250b: strong news decides at once (the old OSA's trader: a cycle on a new bus event), at most every wake_gap_min
  bool woken = !wake_.empty() && ai.wake_gap_min > 0 && last_run_ && ctx.now() - last_run_ >= ai.wake_gap_min * 60;
  if(last_run_ && ctx.now() - last_run_ < every * 60 && !woken) return;
  if(cost_ >= ai.max_cost_usd_per_day && ai.max_cost_usd_per_day > 0) {   // the daily cost cap (kept in virtual, D18)
    if(!cap_noted_)
      ctx.decide(J{{"model", "ai_trader"}, {"result", "stopped"}, {"why", "max_cost_usd_per_day reached: no more AI calls today"},
                   {"cost_usd", cost_}});
    cap_noted_ = true;
    return;
  }
  last_run_ = ctx.now();
  if(woken) ctx.decide(J{{"model", "ai_trader"}, {"result", "woken"}, {"why", wake_}});
  wake_.clear();   // this decision sees the news
  ModelReply r;
  if(model_->can_start()) {
    if(model_->start(prompt_, context(ctx), folder_, ctx.now(), r)) {
      pending_ = true;
      pending_since_ = ctx.now();
      return;
    }
  } else {
    r = model_->decide(prompt_, context(ctx), folder_, ctx.now());
  }
  take_reply(ctx, r);
}

}  // namespace osa
