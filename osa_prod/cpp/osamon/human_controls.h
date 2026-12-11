// ------------------------------- //
// -------- Start of File -------- //
// ------------------------------- //
// ----------------------------------------------------------- //
// C++ Header File
// C++ Compiler Used: GNU
// Produced By: DataReel Software Development Team
// File Creation Date: 10/29/2026
// Date Last Modified: 10/29/2026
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

OSA monitor: the SIP trader's human controls files (the trader side is
python/osa_sip/osa_sip/broker/human.py), in trading/<api>/<mode>/human/:
  controls.json        standing controls for one day: pause entries,
                       block, size_factor, buy_offset_pct per ticker
  commands/<id>.json   one-shot commands: cancel_buys, sell_now
Files are written to a temporary name and renamed, so the trader never
reads half a file. No GUI code here.
*/
// ----------------------------------------------------------- //
#ifndef __OSAMON_HUMAN_CONTROLS_HPP__
#define __OSAMON_HUMAN_CONTROLS_HPP__

#include <string>

#include "nlohmann/json.hpp"

namespace osamon {

std::string HumanDir(const std::string &root, const std::string &api, const std::string &mode);

// Today's controls: the file's contents when it is for `day`, else an empty set for `day`
nlohmann::json LoadHumanControls(const std::string &human_dir, const std::string &day);
bool SaveHumanControls(const std::string &human_dir, const nlohmann::json &doc, std::string &error);

// Writes commands/<id>.json; the id is returned. action: cancel_buys or sell_now
// cancel_order / reprice_buy take "order" (client order id); reprice_buy / raise_stop take "price" (extra)
bool WriteHumanCommand(const std::string &human_dir, const std::string &ticker, const std::string &action,
                       const std::string &reason, std::string &id, std::string &error,
                       const nlohmann::json &extra = nlohmann::json::object());

// One line describing the controls (for the panel)
std::string HumanSummary(const nlohmann::json &doc);

// True when the osa_prod checkout has its C++ trader (cpp/bin/osa_trader reads the human controls: osa_trader/human.h)
bool TraderHasHumanControls(const std::string &osa_home);

// Install 2026-11-02n (var/ is node-only processing space, not backed up or mirrored): the owner's records left
// var/ for db/. Each returns the new path when it exists, else the old one when that exists, else the new one, so
// nothing changes until install_20261102n/migrate_paths.py copied the file.
std::string PickPath(const std::string &new_path, const std::string &old_path);
// <root>/db/regression/<model>/<name> (human.json, frozen.json), else <root>/var/osa_regression/<model>/<name>
std::string RegressionOverrideFile(const std::string &root, const std::string &model, const std::string &name);
// <root>/db/monitor/human_actions.jsonl, else <root>/var/osa_monitor/human_actions.jsonl
std::string HumanActionsFile(const std::string &root);
// One JSON line appended to HumanActionsFile(root) (its folder made first). False when it can't be written.
bool AppendHumanAction(const std::string &root, const nlohmann::json &record);

} // namespace osamon

#endif // __OSAMON_HUMAN_CONTROLS_HPP__
// ----------------------------------------------------------- //
// ------------------------------- //
// --------- End of File --------- //
// ------------------------------- //
