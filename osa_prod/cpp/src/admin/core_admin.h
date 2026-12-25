// SPDX-License-Identifier: GPL-3.0-or-later
// The operator's commands over the cores (CHANGELOG A420-A422; docs/core_admin.md). No GUI, no broker, no network.
//   osa status                 every core on one page: manager, HALT, readiness, positions, P&L (A420, read only)
//   osa core create / preset / preset-save    a new core from an existing one; a saved set of settings laid over a
//                               core (A421). Always checked by the manager's own loader before anything is written
//   osa journal export         a day's journal as a Word file, or one packet per trade (A422)
//   osa order ...              manual orders and the one-step sale of every position (A443)
//   osa journal losses         why each losing trade of a day lost (A427)
#pragma once
#include <iosfwd>
#include <string>

#include "gui_model.h"
#include "types.h"

namespace osa::admin {

// ---- status ----
struct StatusOptions {
  std::string data, core;     // core "": every core
  Ts now = 0;
  bool brief = false;
};
// 0 healthy, 1 a problem is listed, 2 no such core
int status(const StatusOptions &o, std::ostream &out);

// ---- cores ----
struct CreateOptions {
  std::string data, repo;     // repo: its cores/<name>/ are templates too
  std::string name, from, description;
  Ts now = 0;
};
// A new folder cores/<name>/core.json: the template's file with this name, enabled false and run_mode virtual (and no
// broker), so it trades nothing until the owner enables it. A name in use, a bad name or a refused file: nothing written
int create(const CreateOptions &o, std::ostream &out);

// A preset: $OSA_PROD_DATA/etc/core_presets/<preset>.json, {"schema": "core_preset/1", "model": "...", "description": "...",
// "set": {"settings": {...}, ...}}: the owner's own files, never in the repo and never published
struct PresetOptions {
  std::string data, core, preset;
  Ts now = 0;
  bool apply = false;         // false: print what would change
};
int preset(const PresetOptions &o, std::ostream &out);
int preset_save(const PresetOptions &o, const std::string &description, std::ostream &out);   // core -> preset file

// ---- journal export ----
struct ExportOptions {
  std::string data, day, core, out_dir;   // core "": every core; out_dir "": <data>/journal_exports
  bool packets = false;
};
// 0 written, 2 nothing traded that day, 1 an error
int journal_export(const ExportOptions &o, std::ostream &out);

// ---- the loss review ----
// Every losing round trip closed on a day, on every core: plan, fills, the chart and the candles at the entry and the
// exit, the news since the last close, what the price did after, a likely cause. Internal, never published
struct LossOptions {
  std::string data, day;
  bool write = false;         // reports/losses/<day>.md and .jsonl; false: the page on the screen
};
int loss_review(const LossOptions &o, std::ostream &out);

// ---- orders ----
// osa order: a manual order request for a core, as the manual trade window writes it (A443; docs/core_admin.md)
struct OrderOptions {
  std::string data, osa_data, action;   // osa_data "": no live price; action: buy | sell | cancel | flatten | flatten-all | list
  osagui::ManualOrder ticket;   // core, symbol, sizes and prices
  bool halt = false;             // flatten-all: the kill switch on first
  int wait_sec = 0;              // wait this long for the manager's answers
  Ts now = 0;
};
// 0 written (with wait_sec: and every one placed), 1 refused, not written or not answered
int order(const OrderOptions &o, std::ostream &out);
int main_order(int argc, char **argv);

// argv of `osa status ...`, `osa core create|preset|preset-save ...`, `osa journal export|losses ...`
int main_status(int argc, char **argv);
int main_core(int argc, char **argv);
int main_journal(int argc, char **argv);

}  // namespace osa::admin
