// ------------------------------- //
// -------- Start of File -------- //
// ------------------------------- //
// ----------------------------------------------------------- //
// C++ Header File
// C++ Compiler Used: GNU
// Produced By: DataReel Software Development Team
// File Creation Date: 10/31/2026
// Date Last Modified: 10/31/2026
// Copyright (c) 2001-2026 DataReel Software Development
// SPDX-License-Identifier: GPL-3.0-or-later
// ----------------------------------------------------------- //
// ---------- Include File Description and Details  ---------- //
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

osa_settings model (no GUI): the description of the settings tabs
(from the settings service, python osa_sip/settings_service.py),
the settings files as the programs read them, values as text, the
change history, and Python's JSON text so the window shows exactly
the file a save writes. The checks a save goes through stay in the
service; the parsing here only marks an entry not valid while typing.
*/
// ----------------------------------------------------------- //
#ifndef __OSA_SETTINGS_MODEL_HPP__
#define __OSA_SETTINGS_MODEL_HPP__

#include <map>
#include <string>
#include <vector>

#include "nlohmann/json.hpp"

namespace osaset {

// Settings keep the order of the files and of the programs' defaults
using ojson = nlohmann::ordered_json;

struct Spec {
  std::string key, label, kind, help, impact, unit, caution, live;
  bool has_min = false, has_max = false;
  double min = 0, max = 0;
  std::vector<std::string> choices;
};

struct Group {
  std::string id, name, about;
  std::vector<Spec> settings;
};

// One settings file (one tab): trader, account (paper / live of a broker), api or manager
struct Target {
  std::string name, title, path, section, tab, kind, mode, api, apply_note;
  bool shared = false, implemented = true;
  std::vector<std::string> group_ids;
  ojson defaults;
};

struct CoreChoiceInfo { std::string name, label, root; bool production = false; };

struct Describe {
  ojson raw;
  std::string window, wm_class, title, data_dir, manager_dir, store_root, store_log, store_backups;
  bool split = false, live_paths = false, has_history_targets = false;
  std::vector<std::string> history_targets;
  std::map<std::string, Group> groups;
  std::vector<Target> targets;
  std::map<std::string, std::string> api_titles, accounts;
  ojson analyzer_options;                 // --option -> {help, takes_value, choices}
  std::vector<std::string> ratings;       // the news ratings (kinds.ratings), in order
  std::map<std::string, std::vector<std::string>> kind_lists;   // kinds.<kind>: a check box per item (ratings, checks)
  // the SIP model core
  std::string core_name, core_note, core_root, core_main, core_error;
  bool core_production = true;
  std::vector<CoreChoiceInfo> cores;
  std::vector<std::string> switch_unset;
  std::map<std::string, std::string> switch_set;
  std::vector<std::string> fingerprint_files;
  bool Parse(const ojson &j, std::string &error);
  const Target *FindTarget(const std::string &name) const;
  // Every setting of a target, in its groups' order
  std::vector<const Spec *> Specs(const Target &t) const;
  const Spec *FindSpec(const Target &t, const std::string &key) const;
  std::vector<const Group *> Groups(const Target &t) const;
};

// The description of the last start, kept while none of its files changed
std::string CachePath(const std::vector<std::string> &args);
bool LoadCachedDescribe(const std::string &path, ojson &out);
void SaveCachedDescribe(const std::string &path, const ojson &describe);
ojson Fingerprint(const std::vector<std::string> &files);

// A settings file as read (settings_store.Target.read)
struct Loaded {
  ojson overrides = ojson::object();
  ojson comments = ojson::object();
  std::string sha, error;
  bool exists = false;
};
Loaded ReadSettingsFile(const std::string &path, bool trader);
std::string FileSha(const std::string &path);     // "" for a missing file
std::string Sha16(const std::string &text);       // settings_store.sha

ojson Effective(const Target &t, const ojson &overrides);
// Python's == on JSON values: numbers by value, objects in any key order
bool Same(const ojson &a, const ojson &b);
struct Change { std::string key; ojson old_v, new_v; };
std::vector<Change> Diff(const ojson &before, const ojson &after);   // settings_store.diff (null = not set)

// Values as text (settings_gui.to_text / from_text / summary)
// Python str() of a value (containers as their repr)
std::string PyStr(const ojson &v);
std::string ToText(const std::string &kind, const ojson &v);
bool FromText(const std::string &kind, const std::string &text, ojson &out, std::string &error);
std::string Summary(const std::string &kind, const ojson &v, bool full = false);
std::string Show(const ojson &v);                 // settings_store.show
double StepFor(const ojson &v);
int HhmmMinutes(const std::string &text);         // -1 when not HH:MM
bool IsDate(const std::string &text);
std::string FormatG(double v);                    // Python f"{v:g}"
// The quick check while typing: number ranges, choices, times (the service's check is the real one)
std::string RangeError(const Spec &s, const ojson &v);

// Python's json.dumps: compact (", " / ": ") or indent=2, float repr, ensure_ascii
std::string PyDumps(const ojson &v, int indent = -1);
std::string PyFloat(double v);
// settings_store.Target.render: comments, then the overrides in the defaults' order, indent 2
std::string Render(const Target &t, const ojson &overrides, const ojson &comments);

// osa_sip_analyzer.py options as (option, value) pairs (settings_store.args_to_pairs)
std::vector<std::pair<std::string, std::string>> ArgsToPairs(const ojson &args, const ojson &known);
ojson PairsToArgs(const std::vector<std::pair<std::string, std::string>> &pairs);

// The change history, newest first (ChangeStore.history); records keep their JSON
std::vector<ojson> ReadHistory(const std::string &log, size_t limit = 5000);

std::string Lower(std::string s);
std::string Trim(const std::string &s);

} // namespace osaset

#endif // __OSA_SETTINGS_MODEL_HPP__
// ----------------------------------------------------------- //
// ------------------------------- //
// --------- End of File --------- //
// ------------------------------- //
