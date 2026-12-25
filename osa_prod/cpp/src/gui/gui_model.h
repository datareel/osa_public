// SPDX-License-Identifier: GPL-3.0-or-later
// gui_model.h: what the osa_prod windows show, read from osa_prod's own files, with no GUI code (CTest test_gui_models runs it
// with no display). The windows (osa_cockpit, osa_sip, osa_manual_trade) only draw these rows.
//
// Every reader is read only and fail safe: a missing file is "no data" (a note), never an error dialog; JSON lines
// are read with read_jsonl (shared flock, a torn last line skipped). The places a window writes:
//   * core.json, through save_core_text / set_core_enabled: the text is checked by the SAME loader the manager uses
//     (load_core_config + the folder name rule of CoreHost) and written with atomic_write; a refused text leaves the
//     file as it was. The manager picks the change up on its next cycle; nothing is restarted.
//   * the kill switch brokers/HALT, through halt_all / resume_all (the cockpit's HALT and Resume buttons).
//   * a manual order request (manual_order/1), through write_manual_request: one JSON file written atomically to
//     cores/<core>/manual/requests/<id>.json. The manager runs it through the core's normal risk gate on its next
//     cycle and moves it to manual/done/<id>.json with a result. The window never talks to a broker.
// Files read (under the data dir, $OSA_PROD_DATA): var/manager_status.json, var/manager.pid (and, A210, the ai group
// manager's var/manager_ai_status.json and var/manager_ai.pid), var/alerts.jsonl,
// cores/registry.json, cores/<c>/core.json, cores/<c>/var/status.json, cores/<c>/var/config_journal.jsonl,
// cores/<c>/<day>/{journal,decisions,inputs}.jsonl and summary.json, cores/<c>/hold/{status.json,book.json,
// journal.jsonl}, cores/<c>/manual/{requests,done}/*.json. the old OSA's SIP report and validation CSVs are read from
// the osa data dir ($OSA_DATA), read only.
#ifndef OSA_GUI_MODEL_H
#define OSA_GUI_MODEL_H

#include <cmath>
#include <cstdint>
#include <map>
#include <string>
#include <vector>

#include "json_io.h"
#include "last_prices.h"
#include "settings.h"
#include "types.h"

namespace osagui {

using osa::J;
using osa::Ts;

// ---- paths ----
std::string default_data_dir();       // $OSA_PROD_DATA, else <home>/osa_prod_data
std::string default_osa_data_dir();   // $OSA_DATA, else <home>/osa_data
std::string core_file(const std::string &data, const std::string &core);
std::string day_folder(const std::string &data, const std::string &core, const std::string &day);
std::string today_et(Ts now);

// The cores: every folder under cores/ with a core.json (the registry's production core first, then by name)
std::vector<std::string> list_cores(const std::string &data);
std::string production_core(const std::string &data);
// The core's day folders (YYYY-MM-DD), newest first
std::vector<std::string> core_days(const std::string &data, const std::string &core);
// The core's config as the loader reads it (false: missing or refused, with why)
bool load_core(const std::string &data, const std::string &core, osa::CoreConfig &cfg, std::string *why = nullptr);

// ---- the manager ----
struct ManagerView {
  bool have = false;            // manager_status.json was read
  std::string time;             // its "time" (ET)
  long age_sec = -1;            // how old it is (-1: unknown)
  long pid = 0;
  bool running = false;         // the pid in manager.pid is an osa manager process
  bool stale = false;           // running, but no status for kManagerStaleSec: hung, or in one very long cycle
  std::string jobs_error;
  std::vector<std::string> flags;   // health flags ("core x: every entry refused", ...)
  J status = J::object();
  std::string note;             // "no manager status yet (...)"
  // A210: the ai group's manager (osa manager --group ai), when one has run here (var/manager_ai.pid): its cores and
  // flags are merged into status / flags above, its own state is here
  bool ai_split = false;
  bool ai_running = false;      // the pid in manager_ai.pid is an osa manager process
  bool ai_stale = false;
  long ai_pid = 0;
  std::string ai_time;          // var/manager_ai_status.json "time"
  long ai_age_sec = -1;
};
const long kManagerStaleSec = 300;
ManagerView read_manager(const std::string &data, Ts now, const std::string &proc = "/proc");

// The windows' line about the manager(s); warn: not running, or running with an old status
std::string manager_line(const ManagerView &m, bool &warn);

// A403: the kill switch, the same file and the same functions as `osa broker halt` / `osa broker resume --confirm
// RESUME` (src/live/broker_switches.h): no core opens a new entry while it is on, exits still go
struct HaltView {
  bool on = false;
  std::string line;
};
HaltView read_halt(const std::string &data);
bool halt_all(const std::string &data, const std::string &reason, Ts now, std::string &error);
bool resume_all(const std::string &data, const std::string &confirm, Ts now, std::string &error);   // confirm: "RESUME"

// The readiness line (`osa ready`, docs/readiness.md): the newest run of var/ready/latest.json, and whether a FAIL
// holds the production core's new entries today
struct ReadyView {
  bool have = false;
  std::string verdict;          // PASS | WARN | FAIL ("" when no run)
  bool blocks_prod = false;     // a run of today blocks the PROD core's new entries (D23)
  std::string line;             // "Readiness: 2026-12-15 09:00 WARN (...)" or "Readiness: no run yet"
};
ReadyView read_ready(const std::string &data, Ts now);

// The data services that need the owner's eye (services/<service>/status.json, docs/data_providers.md): one text
// per service on a backup (FAIL when the primary is paid, WARN when free), with no answer (FAIL), or held (the old OSA
// owns the feeds). Empty when every service is on its primary or has no status yet.
std::vector<std::string> data_service_flags(const std::string &data);

struct AlertRow {
  std::string time, level, key, text;
};
// The newest `max` alerts of var/alerts.jsonl, newest first
std::vector<AlertRow> read_alerts(const std::string &data, size_t max = 200);

// ---- a core's card ----
struct PositionRow {
  std::string core, symbol, state;   // state: held | short | waiting (a hold plan waiting for its entry)
  long long shares = 0;
  double avg = 0, cost = 0, stop = 0;
  bool manual = false;               // a hold position from the owner's manual buy ticket ("manual": true in its plan)
  bool is_short = false;             // shares sold short: avg and cost are what the sales took in
  double last = 0, open_pnl = NAN;   // the last price known and the open profit or loss at it (0 / NaN: no price)
  std::string last_at;               // its minute (a hold core: the day of its last close)
};
// A hold core's manual buy ticket not adopted yet (hold/book.json "tickets")
struct TicketRow {
  std::string id, symbol, entry_by;
  long long shares = 0;
  double limit = 0, stop = 0;        // stop 0: none
  std::vector<double> targets;
};
struct OrderRow {
  std::string core, symbol, side, type, purpose, tag, placed;
  long long qty = 0;
  double limit = 0, stop = 0;
  std::uint64_t id = 0;
};
// The core's scorecard on its card (cpp/src/report, docs/reports.md): the day, the week, the streaks and the go-live
// gate. Computed from the day folders on each read (today's day in progress included), the gate from var/gate.json.
struct ScoreView {
  bool have = false;               // the core has a day folder to score
  bool production = false;
  double day_net = 0, week_net = 0;
  std::string day_color, week_color, week;   // green | red | flat; the week's Monday
  bool day_finished = false, week_complete = false;
  double win_pct = NAN, r10_win_pct = NAN;
  int traded = 0, green = 0;
  int red_streak = 0, longest_red_streak = 0, red_weeks_in_row = 0;
  std::string gate_status;         // pass | fail | no_data | "" (no gate file yet)
  std::string gate_day, gate_reason;
  std::vector<std::string> lines() const;   // what the card shows
};
ScoreView read_core_score(const std::string &data, const std::string &core, const std::string &day);

struct CoreCard {
  std::string name, model, run_mode, description, day;
  bool hold = false;            // tam_rules / fam_rules
  bool enabled = false;
  bool config_bad = false;      // the file on disk is refused (the core keeps its last good config)
  bool pending = false;         // the file on disk is not the one in use yet (applies on the next cycle)
  std::string config_status;    // one line: ok, refused (why), edited (applies on the next cycle), no status yet
  bool has_day = false;         // there is a day folder / hold book to show
  double cash = 0, realized = 0, equity = 0, unrealized = 0;
  int fills = 0, round_trips = 0, wins = 0, losses = 0, refusals = 0, decisions = 0;
  std::string next_minute;      // the manager's next minute for the core ("" when not running today)
  bool finished = false;
  std::vector<PositionRow> positions;
  std::vector<OrderRow> working;
  std::vector<TicketRow> tickets;   // a hold core's manual buy tickets waiting for the next morning step
  bool allow_short = false;     // a core that may sell short (trade.allow_short)
  bool manual_buys = false;     // a hold core that takes manual buy tickets (hold_buy_refusal is empty)
  std::vector<std::string> flags;   // health flags for this core
  std::string note;             // "no data for <day>" and the like
  ScoreView score;              // a day core's scorecard (not filled for a hold core)
};
// day "": the core's newest day folder
CoreCard read_core_card(const std::string &data, const std::string &core, const std::string &day,
                        const ManagerView &mgr);

// ---- trades of a day ----
struct FillRow {
  std::string time, symbol, side, purpose, tag;
  long long qty = 0;
  double price = 0;
};
struct TripRow {
  std::string symbol, opened, closed, exit;   // exit: the purpose of the last sell or cover (target, stop, flatten, ...)
  std::string side = "long";                  // long | short
  long long shares = 0;
  double avg_buy = 0, avg_sell = 0, pnl = 0;  // a short: sold first (avg_sell), covered at avg_buy; 0: none yet
  bool open = false;                          // still held
  bool carried = false;                       // carried in from an earlier day ("opened" says which)
};
struct DayTrades {
  std::vector<FillRow> fills;
  std::vector<TripRow> trips;
  double realized = 0;                        // every sale and cover of the journal, part sales of open trips included
  int wins = 0, losses = 0;
  int unmatched = 0;                          // sales of shares the journal does not hold (0 in a good journal)
  std::string note;
};
// From a day folder's journal.jsonl (a SIP core) or a hold folder's journal.jsonl; round trips use the same
// average-cost arithmetic as the Session
DayTrades read_day_trades(const std::string &folder, bool hold = false);   // hold: a hold journal (prices in dollars)

// ---- the journal of one core's day ----
struct JournalRow {
  std::string time, source, kind, symbol, text;   // source: journal | decision | config | memory
  J raw;
};
// journal.jsonl + decisions.jsonl of the day + the config journal's records of that day, by time
// (day "hold": a hold core's hold/journal.jsonl, every day, with every config record)
std::vector<JournalRow> read_core_journal(const std::string &data, const std::string &core, const std::string &day);

// ---- settings ----
struct FormField {
  enum Kind { Bool, Number, Text };
  std::string key;   // "enabled", "settings.max_shares", "ai.model", "hold.plan_dollars"
  Kind kind = Text;
  std::string value;
};
// The editable leaves of a core.json (the top level and its objects one level down; "name" is not editable)
std::vector<FormField> form_fields(const J &core_json);
// The core.json with the form's values (each parsed as its kind); false with why for a value that does not parse
bool apply_form(const J &base, const std::vector<FormField> &fields, J &out, std::vector<std::string> &errors);

struct CheckResult {
  bool ok = false;
  std::vector<std::string> errors;
  osa::CoreConfig cfg;
};
// The manager's own check of a core.json text: valid JSON, load_core_config, the name is the folder name
CheckResult check_core_text(const std::string &core, const std::string &text);

struct SaveResult {
  bool ok = false;
  std::vector<std::string> errors;
  std::string path;
};
// Check `text`, then write it atomically to cores/<core>/core.json. opened_text: the file as it was when the
// editor read it; if the file changed since, nothing is written (reload first).
SaveResult save_core_text(const std::string &data, const std::string &core, const std::string &text,
                          const std::string &opened_text);
// Disable / Enable: core.json with "enabled" set, through save_core_text
SaveResult set_core_enabled(const std::string &data, const std::string &core, bool enabled);

// ---- SIP plan rows ----
struct PlanSeen {
  std::string time, ticker, direction, entry_style, outcome, why;
  double buy = 0, add = 0, stop = 0, t1 = 0, t2 = 0, rr = NAN, score = NAN;
  bool entered = false;   // an entry fill that day
  double pnl = 0;         // the closed round trips' P&L that day
};
// The plan rows a core saw that day (inputs.jsonl "rows"), each with the model's last decision about its ticker
std::vector<PlanSeen> read_plan_rows(const std::string &data, const std::string &core, const std::string &day);
// The last close of each symbol in the day's inputs.jsonl bars (a symbol with none is left out): the prices the core
// itself traded on, about a minute old while it runs. The last tail_bytes of the file are read first
// A461: the records of a file that only grows (a day's inputs, decisions, journal, the alerts, the audit file). The
// windows ask every 2-5 s on the thread that draws: only what was appended since the last call is read and parsed. A file
// that was replaced or cut is read from the start again. The reference holds until 63 other files have been asked for.
[[gnu::no_dangling]] const std::vector<J> &grown_jsonl(const std::string &path);   // (the path is not kept)
size_t grown_jsonl_parsed();   // bytes parsed so far (tests)
using osa::LastPrice;   // report/last_prices.h
std::map<std::string, LastPrice> last_prices(const std::string &data, const std::string &core, const std::string &day,
                                             const std::vector<std::string> &symbols, size_t tail_bytes = 262144);
// The same for one symbol (0 = none)
double last_price(const std::string &data, const std::string &core, const std::string &day, const std::string &symbol);

struct CsvTable {
  std::string path, note;
  long long mtime = 0;   // UTC seconds
  std::vector<std::string> header;
  std::vector<std::vector<std::string>> rows;
  int col(const std::string &name) const;
  std::string get(size_t row, const std::string &name) const;
};
CsvTable read_csv_table(const std::string &path);
// Owner 12/15: no scaling in. A plan is shown as one entry at its start price, one stop and targets: the scale-in
// columns the old OSA's files still carry until the takeover (Entry_Style, Add_Price, Add_Zone*, Scale_*) are read
// but never shown, and a state text about the add zone or scaling in is blanked
bool hidden_plan_column(const std::string &name);
std::string shown_plan_value(const std::string &column, const std::string &value);
// the old OSA's SIP report folder for an osa core ("" = the production root) and its validation folder
std::string sip_reports_dir(const std::string &osa_data, const std::string &osa_core);
std::string sip_validation_dir(const std::string &osa_data, const std::string &osa_core);
// The days with a sip_validation_<day>.csv, newest first
std::vector<std::string> validation_days(const std::string &dir);

// ---- manual orders (manual_order/1) ----
struct ManualOrder {
  std::string core, action, symbol, note;   // action: buy | short | sell | flatten | cancel | levels |
                                            // pause | resume | block | unblock | size (A485)
  long long shares = 0;                     // buy: shares or dollars; sell: 0 = every share held
  double dollars = 0;
  double limit = 0;                         // 0: marketable (JSON null)
  double stop = 0;                          // required for a day core's buy or short; optional for a hold ticket (0: none)
  double target = 0;                        // 0: none (JSON null)
  double last = 0;                          // the last price known to the window (a marketable buy's check)
  std::vector<double> targets;              // a hold ticket: target prices, each over the limit (with `target`)
  std::string session;                      // pause / resume: all | pre | regular | post ("" = all; a hold core has only all)
  double percent = 0;                       // size: the part of the usual size, over 0 to 100 (100 = full again)
  int days = 0;                             // a hold ticket: trading days to buy (1-60; 0 = the default 5)
};
// A hold core's manual buy ticket is refused when the core is not a tam_rules / fam_rules core in virtual with
// hold.manual_buys true in its core.json (HoldCore::manual_buy): the reason, "" when allowed
std::string hold_buy_refusal(const std::string &data, const std::string &core);
bool core_manual_buys(const std::string &data, const std::string &core);   // hold.manual_buys in core.json
// "12.5 14, 16": prices split on spaces or commas; false on anything that is not a number
bool parse_prices(const std::string &text, std::vector<double> &out);
// The request as the manager reads it; false with every reason (nothing is written). A hold core (tam_rules,
// fam_rules, hold_ai) takes sell (the whole position, at the next open; no part sale), cancel (a plan or ticket
// waiting for its entry), flatten and, where hold_buy_refusal allows, a buy ticket: whole shares at a limit, an
// optional stop under it, `targets` over it and `days` (default 5), as the manager does (HoldCore::manual)
bool build_manual_request(const std::string &data, const ManualOrder &o, Ts now, unsigned rand16, J &out,
                          std::vector<std::string> &errors);
// Write it to cores/<core>/manual/requests/<id>.json (atomic: temp + rename)
bool write_manual_request(const std::string &data, const J &request, std::string &path, std::string *why = nullptr);

struct ManualRow {
  std::string id, created, action, symbol, size, limit, stop, target, note;
  std::string status, reason, at;   // status "pending" until the manager answers
  bool done = false;
};
// Pending requests then answered ones, newest first
std::vector<ManualRow> read_manual(const std::string &data, const std::string &core);

// A485: the owner's own controls in force on a core now, one line each (empty: none)
std::vector<std::string> read_controls(const std::string &data, const std::string &core, Ts now);

// ---- formats ----
std::string money(double v);              // 1,234.56 / -12.30
std::string num(double v, int decimals);  // "-" for NaN
std::string join(const std::vector<std::string> &v, const std::string &sep);

}  // namespace osagui

#endif
