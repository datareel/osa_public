// ------------------------------- //
// -------- Start of File -------- //
// ------------------------------- //
// ----------------------------------------------------------- //
// C++ Source Code File
// C++ Compiler Used: GNU
// Produced By: DataReel Software Development Team
// File Creation Date: 10/31/2026
// Date Last Modified: 10/31/2026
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

osa_settings_model_test: the settings window's model, driven by
test_parity.py, which compares every answer with the Python settings
store and GUI functions it stands in for. Reads one JSON request per
line on stdin, writes one JSON answer per line:
  {"dumps": V, "indent": N}           Python json.dumps
  {"sha": TEXT}                       settings_store.sha
  {"file": PATH, "trader": B}         settings_store Target.read (sha, overrides, comments, error)
  {"summary": [KIND, V, FULL]}        settings_gui.summary
  {"to_text": [KIND, V]}              settings_gui.to_text
  {"from_text": [KIND, TEXT]}         settings_gui.from_text (value or error)
  {"render": TARGET_JSON, "overrides": O, "comments": C}   Target.render
  {"effective": TARGET_JSON, "overrides": O}               Target.effective (+ Diff from the defaults)
  {"pairs": ARGS, "known": OPTIONS}   settings_store.args_to_pairs
  {"service": [ARGV...], "requests": [...]}   the service client: each answer
*/
// ----------------------------------------------------------- //
#include <iostream>
#include <string>

#include "service_client.h"
#include "settings_model.h"

using namespace osaset;

static Target TargetFrom(const ojson &j)
{
  Target t;
  t.kind = j.value("kind", std::string("trader"));
  t.defaults = j.value("defaults", ojson::object());
  return t;
}

int main()
{
  std::string line;
  while(std::getline(std::cin, line)) {
    ojson q = ojson::parse(line, nullptr, false), a = ojson::object();
    if(!q.is_object()) { std::cout << "{\"error\": \"bad request\"}\n"; continue; }
    if(q.contains("dumps")) a["out"] = PyDumps(q["dumps"], q.value("indent", -1));
    else if(q.contains("sha")) a["out"] = Sha16(q["sha"].get<std::string>());
    else if(q.contains("file")) {
      Loaded l = ReadSettingsFile(q["file"].get<std::string>(), q.value("trader", false));
      a = { { "sha", l.sha }, { "overrides", l.overrides }, { "comments", l.comments }, { "exists", l.exists },
            { "error", !l.error.empty() } };
      a["file_sha"] = FileSha(q["file"].get<std::string>());
    }
    else if(q.contains("summary")) a["out"] = Summary(q["summary"][0].get<std::string>(), q["summary"][1], q["summary"][2].get<bool>());
    else if(q.contains("to_text")) a["out"] = ToText(q["to_text"][0].get<std::string>(), q["to_text"][1]);
    else if(q.contains("from_text")) {
      ojson v;
      std::string err;
      if(FromText(q["from_text"][0].get<std::string>(), q["from_text"][1].get<std::string>(), v, err)) a["value"] = v;
      else a["error"] = err;
    }
    else if(q.contains("render")) a["out"] = Render(TargetFrom(q["render"]), q["overrides"], q.value("comments", ojson::object()));
    else if(q.contains("effective")) {
      Target t = TargetFrom(q["effective"]);
      ojson eff = Effective(t, q["overrides"]);
      a["out"] = eff;
      ojson diff = ojson::array();
      for(const Change &c : Diff(t.defaults, eff)) diff.push_back({ { "key", c.key }, { "old", c.old_v }, { "new", c.new_v } });
      a["diff"] = diff;
    }
    else if(q.contains("pairs")) {
      ojson out = ojson::array();
      for(auto &p : ArgsToPairs(q["pairs"], q["known"])) out.push_back({ p.first, p.second });
      a["out"] = out;
      a["back"] = PairsToArgs(ArgsToPairs(q["pairs"], q["known"]));
    }
    else if(q.contains("service")) {
      std::vector<std::string> argv;
      for(const auto &x : q["service"]) argv.push_back(x.get<std::string>());
      ServiceClient svc(argv);
      ojson answers = ojson::array();
      if(!svc.Start()) a["error"] = svc.Error();
      else {
        size_t want = q["requests"].size();
        for(const auto &r : q["requests"]) svc.Send(r, [&answers](const ojson &x) { answers.push_back(x); });
        for(int i = 0; i < 6000 && answers.size() < want; i++) svc.Wait(10);
        svc.Stop();
        a["out"] = answers;
      }
    }
    std::cout << a.dump() << "\n";
    std::cout.flush();
  }
  return 0;
}
// ----------------------------------------------------------- //
// ------------------------------- //
// --------- End of File --------- //
// ------------------------------- //
