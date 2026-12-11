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

OSA monitor: the SIP trader's human controls files
*/
// ----------------------------------------------------------- //
#include "human_controls.h"

#include <stdio.h>
#include <stdlib.h>
#include <time.h>
#include <unistd.h>

#include <filesystem>
#include <fstream>
#include <sstream>

namespace osamon {

using json = nlohmann::json;

std::string HumanDir(const std::string &root, const std::string &api, const std::string &mode)
{
  return root + "/trading/" + api + "/" + mode + "/human";
}

static std::string Now(const char *fmt)
{
  time_t now = time(nullptr);
  struct tm lt;
  localtime_r(&now, &lt);
  char buf[32];
  strftime(buf, sizeof(buf), fmt, &lt);
  return buf;
}

static json Empty(const std::string &day)
{
  return { {"day", day},
           {"pause_entries", { {"all", false}, {"pre", false}, {"regular", false}, {"post", false}, {"reason", ""} }},
           {"tickers", json::object()} };
}

json LoadHumanControls(const std::string &human_dir, const std::string &day)
{
  std::ifstream in(human_dir + "/controls.json");
  if(!in) return Empty(day);
  std::stringstream ss;
  ss << in.rdbuf();
  json doc = json::parse(ss.str(), nullptr, false);
  if(doc.is_discarded() || !doc.is_object() || !doc.contains("day") || !doc["day"].is_string() ||
     doc["day"].get<std::string>().substr(0, 10) != day) return Empty(day);
  json base = Empty(day);
  if(doc.contains("pause_entries") && doc["pause_entries"].is_object()) base["pause_entries"].update(doc["pause_entries"]);
  if(doc.contains("tickers") && doc["tickers"].is_object()) base["tickers"] = doc["tickers"];
  return base;
}

// Writes path through a temporary file and a rename
static bool WriteAtomic(const std::string &path, const std::string &text, std::string &error)
{
  std::error_code ec;
  std::filesystem::create_directories(std::filesystem::path(path).parent_path(), ec);
  std::string tmp = path + ".tmp" + std::to_string(getpid());
  {
    std::ofstream out(tmp, std::ios::trunc);
    if(!out) { error = "cannot write " + tmp; return false; }
    out << text;
    out.close();
    if(!out) { error = "cannot write " + tmp; return false; }
  }
  std::filesystem::rename(tmp, path, ec);
  if(ec) { error = "cannot rename " + tmp + ": " + ec.message(); return false; }
  return true;
}

bool SaveHumanControls(const std::string &human_dir, const json &doc, std::string &error)
{
  json out = doc;
  out["updated"] = Now("%Y-%m-%dT%H:%M:%S");
  out["by"] = "osa_monitor";
  return WriteAtomic(human_dir + "/controls.json", out.dump(1) + "\n", error);
}

bool WriteHumanCommand(const std::string &human_dir, const std::string &ticker, const std::string &action,
                       const std::string &reason, std::string &id, std::string &error, const json &extra)
{
  char suffix[16];
  snprintf(suffix, sizeof(suffix), "%04x", (unsigned)(rand() ^ getpid()) & 0xffff);
  id = "h" + Now("%Y%m%d%H%M%S") + ticker + action.substr(0, 1) + suffix;
  std::string tz = Now("%z");             // -0400 -> -04:00, so a trader in another zone reads it right
  if(tz.size() == 5) tz.insert(3, ":");
  json cmd = { {"id", id}, {"ticker", ticker}, {"action", action}, {"reason", reason},
               {"time", Now("%Y-%m-%dT%H:%M:%S") + tz}, {"by", "osa_monitor"} };
  if(extra.is_object()) cmd.update(extra);
  return WriteAtomic(human_dir + "/commands/" + id + ".json", cmd.dump() + "\n", error);
}

std::string PickPath(const std::string &new_path, const std::string &old_path)
{
  std::error_code ec;
  if(std::filesystem::exists(new_path, ec)) return new_path;
  if(std::filesystem::exists(old_path, ec)) return old_path;
  return new_path;
}

std::string RegressionOverrideFile(const std::string &root, const std::string &model, const std::string &name)
{
  return PickPath(root + "/db/regression/" + model + "/" + name, root + "/var/osa_regression/" + model + "/" + name);
}

std::string HumanActionsFile(const std::string &root)
{
  return PickPath(root + "/db/monitor/human_actions.jsonl", root + "/var/osa_monitor/human_actions.jsonl");
}

bool AppendHumanAction(const std::string &root, const json &record)
{
  std::string path = HumanActionsFile(root);
  std::error_code ec;
  std::filesystem::create_directories(std::filesystem::path(path).parent_path(), ec);
  std::ofstream f(path, std::ios::app);
  if(!f) return false;
  f << record.dump() << "\n";
  return (bool)f;
}

std::string HumanSummary(const json &doc)
{
  std::string out;
  const json &p = doc.value("pause_entries", json::object());
  std::string paused;
  for(const char *k : { "all", "pre", "regular", "post" }) {
    if(p.contains(k) && p[k].is_boolean() && p[k].get<bool>()) paused += (paused.empty() ? "" : ", ") + std::string(k);
  }
  if(!paused.empty()) out += "entries paused: " + paused;
  const json &t = doc.value("tickers", json::object());
  for(auto it = t.begin(); it != t.end(); ++it) {
    std::string s;
    const json &c = it.value();
    if(c.value("block", false)) s += "blocked";
    double f = c.value("size_factor", 1.0), o = c.value("buy_offset_pct", 0.0);
    char buf[48];
    if(f < 1) { snprintf(buf, sizeof(buf), "%ssize x%.2g", s.empty() ? "" : ", ", f); s += buf; }
    if(o != 0) { snprintf(buf, sizeof(buf), "%sbuy %+.1f%%", s.empty() ? "" : ", ", o); s += buf; }
    if(s.empty()) continue;
    out += (out.empty() ? "" : "\n") + it.key() + ": " + s;
  }
  return out.empty() ? "none" : out;
}

bool TraderHasHumanControls(const std::string &osa_home)
{
  std::error_code ec;
  // osa_prod's trader reads the human controls in C++ (cpp/osa_trader/human.h, built into cpp/bin/osa_trader)
  return std::filesystem::exists(osa_home + "/cpp/bin/osa_trader", ec);
}

} // namespace osamon
// ----------------------------------------------------------- //
// ------------------------------- //
// --------- End of File --------- //
// ------------------------------- //
