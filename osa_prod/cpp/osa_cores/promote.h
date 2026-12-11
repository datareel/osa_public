/*
Copyright (c) 2022-2026 DataReel Software Development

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
*/
// SPDX-License-Identifier: GPL-3.0-or-later

// promote.h: making a production candidate the production core, now, at the weekend or at a set time (the owner
// 2026-11-18: "the prompt should have options, immediate, weekend, or set a time and date").
//
//   osa_core promote NAME --when now|weekend|"YYYY-MM-DD HH:MM" [--force] [--note TEXT] [--dry-run]
//   osa_core promotions                         the requests (pending, done, failed)
//   osa_core promote-cancel [NAME]              drop a pending request
//   osa_core promote-due                        cron every minute: carry out a pending request whose time came
//
// A request is kept in $OSA_DATA/cores/promotions.json. "weekend" = the coming Friday 20:05 ET (now when it is
// already the weekend: Friday from 20:00, Saturday, Sunday). A promotion, when it runs:
//   1. checks: a known candidate, valid as production; a valid R on the scoreboard (12/07/2026); production flat today (no shares held, no working orders in
//      the main root's ledgers) unless --force; never in the no-switch windows 03:50-04:15, 09:25-09:35,
//      15:50-16:05, 19:45-20:05 (a scheduled one waits for the window to pass; up to 60 minutes late, then failed)
//   2. stops the candidate's own SIP and virtual trader managers (production's keep running: no restart of any kind,
//      the owner 11/18: everything possible is a setting applied without a restart)
//   3. carries the settings over (every replaced file kept as .bak_<stamp>):
//        main trading/trade_settings_paper.json   -> cores/<old>/trading/  (the old production keeps its own)
//        cores/<new>/trading/trade_settings_paper.json -> main trading/
//        main var/osa_core_engine/main/params.json -> cores/<old>/var/osa_core_engine/<old>/params.json
//        cores/<new>/var/osa_core_engine/<new>/params.json -> main (only when the candidate has its own)
//        cores/<new>/core.json: role production, run_mode paper, data_mode independent (its options stay)
//        cores/<old>/core.json: role dev, run_mode virtual, data_mode shadow, this node; var/managers.cpp
//      the live settings (trade_settings_live.json) and the data (lists, ledgers, accounts) stay where they are
//   4. switches the registry (history: time, from, to, forced, user, note)
//   5. nothing restarts: the next trader command reads the new trade settings, the next SIP run the new core's options,
//      and within a minute the production managers start the old production as a candidate
// A promote back (the old core, the same way) undoes it.

#ifndef OSA_CORES_PROMOTE_H
#define OSA_CORES_PROMOTE_H

#include <fcntl.h>
#include <sys/wait.h>

#include "cores.h"

namespace osacore {

inline std::string promotions_path(const std::string &main) { return cores_dir(main) + "/promotions.json"; }

inline J load_promotions(const std::string &main) {
  J p;
  if(!fs::exists(promotions_path(main))) return J::array();
  try { read_json_file(promotions_path(main), p); } catch(const CoreError &) { return J::array(); }
  return p.is_array() ? p : J::array();
}
inline void save_promotions(const std::string &main, const J &p) {
  fs::create_directories(cores_dir(main));
  atomic_write(promotions_path(main), pydumps(p, 1, true) + "\n");
}

inline time_t eastern_epoch(int y, int mo, int d, int h, int mi) {
  std::string old = env_get("TZ");
  bool had = std::getenv("TZ") != nullptr;
  ::setenv("TZ", "America/New_York", 1);
  tzset();
  struct tm t{};
  t.tm_year = y - 1900; t.tm_mon = mo - 1; t.tm_mday = d; t.tm_hour = h; t.tm_min = mi; t.tm_isdst = -1;
  time_t e = mktime(&t);
  if(had) ::setenv("TZ", old.c_str(), 1); else ::unsetenv("TZ");
  tzset();
  return e;
}
inline Eastern eastern_at(time_t e) {
  std::string old = env_get("TZ");
  bool had = std::getenv("TZ") != nullptr;
  ::setenv("TZ", "America/New_York", 1);
  tzset();
  Eastern r;
  localtime_r(&e, &r.tm);
  if(had) ::setenv("TZ", old.c_str(), 1); else ::unsetenv("TZ");
  tzset();
  return r;
}
inline time_t epoch_of(const Eastern &e) {
  return eastern_epoch(e.tm.tm_year + 1900, e.tm.tm_mon + 1, e.tm.tm_mday, e.tm.tm_hour, e.tm.tm_min) + e.tm.tm_sec;
}

// --when: now | weekend | "YYYY-MM-DD HH:MM" (US Eastern) -> the epoch it runs at
inline time_t when_epoch(const std::string &when, const Eastern &now) {
  time_t t0 = epoch_of(now);
  if(when == "now" || when == "immediate") return t0;
  if(when == "weekend") {
    int wd = now.tm.tm_wday, h = now.tm.tm_hour;
    if(wd == 6 || wd == 0 || (wd == 5 && h >= 20)) return t0;        // already the weekend
    int days = 5 - wd;                                                // to Friday
    time_t fri = t0 + days * 86400;
    Eastern f = eastern_at(fri);
    return eastern_epoch(f.tm.tm_year + 1900, f.tm.tm_mon + 1, f.tm.tm_mday, 20, 5);
  }
  static const std::regex re(R"(^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})$)");
  std::smatch m;
  if(!std::regex_match(when, m, re))
    throw CoreError("--when takes now, weekend or \"YYYY-MM-DD HH:MM\" (US Eastern), not " + pyrepr(J(when)));
  time_t e = eastern_epoch(std::stoi(m[1]), std::stoi(m[2]), std::stoi(m[3]), std::stoi(m[4]), std::stoi(m[5]));
  if(e < t0 - 60) throw CoreError("--when " + when + " is in the past");
  return e;
}

// '' outside the no-switch windows, else which one
inline std::string no_switch_window(const Eastern &t) {
  int m = t.tm.tm_hour * 60 + t.tm.tm_min;
  static const int W[4][2] = {{230, 255}, {565, 575}, {950, 965}, {1185, 1205}};
  static const char *N[4] = {"03:50-04:15 (the 04:00 runs)", "09:25-09:35 (the open)", "15:50-16:05 (the close and the 15:55 flatten)",
                             "19:45-20:05 (the 19:50 flatten)"};
  int wd = t.tm.tm_wday;
  if(wd == 0 || wd == 6) return "";
  for(int i = 0; i < 4; i++) if(m >= W[i][0] && m < W[i][1]) return N[i];
  return "";
}

// a child: argv, its output appended to log, waited for (seconds limit); the exit code (-1 when it could not run)
inline int run_child(const std::vector<std::string> &argv, const std::string &log, int limit_sec = 300) {
  pid_t pid = fork();
  if(pid == 0) {
    int fd = ::open(log.c_str(), O_WRONLY | O_CREAT | O_APPEND, 0644);
    if(fd >= 0) { dup2(fd, 1); dup2(fd, 2); }
    alarm(limit_sec);
    std::vector<char *> a;
    for(auto &s : argv) a.push_back(const_cast<char *>(s.c_str()));
    a.push_back(nullptr);
    execv(a[0], a.data());
    _exit(127);
  }
  if(pid < 0) return -1;
  int st = 0;
  waitpid(pid, &st, 0);
  return WIFEXITED(st) ? WEXITSTATUS(st) : -1;
}

inline std::string stamp_of(const Eastern &e) {
  char b[32];
  std::strftime(b, sizeof b, "%Y%m%d_%H%M%S", &e.tm);
  return b;
}

// copy src over dst (dst kept as .bak_<stamp> when it exists); false when src is missing
inline bool carry(const std::string &src, const std::string &dst, const std::string &stamp, std::vector<std::string> &notes) {
  if(!fs::exists(src)) return false;
  fs::create_directories(fs::path(dst).parent_path());
  if(fs::exists(dst)) {
    atomic_write(dst + ".bak_" + stamp, read_text(dst));
    notes.push_back("kept " + dst + ".bak_" + stamp);
  }
  atomic_write(dst, read_text(src));
  notes.push_back("copied " + src + " -> " + dst);
  return true;
}

inline void rewrite_manifest(const std::string &main, const std::string &name, const J &changes, const std::string &stamp,
                             std::vector<std::string> &notes) {
  std::string path = manifest_path(main, name);
  J m = J::object();
  if(fs::exists(path)) {
    read_json_file(path, m);
    atomic_write(path + ".bak_" + stamp, read_text(path));
  }
  m["name"] = name;
  for(auto it = changes.begin(); it != changes.end(); ++it) m[it.key()] = it.value();
  fs::create_directories(fs::path(path).parent_path());
  atomic_write(path, pydumps(m, 2, true) + "\n");
  notes.push_back("core.json of " + name + ": " + pydumps(changes, -1, true));
}

struct PromoteResult {
  bool done = false, retry = false;
  std::vector<std::string> notes;
  std::string why;
};

// Carry out a promotion now (the steps in the header). scripts: the folder of osa_sip_manager.sh and
// osa_trader_manager.sh (osa_prod's automate); log: their output.
inline PromoteResult run_promotion(const std::string &main, const std::string &name, bool force, const std::string &note,
                                   const std::string &scripts, const std::string &log, const Eastern &now, bool dry = false) {
  PromoteResult r;
  check_name(name);
  J reg = load_registry(main);
  if(!reg["cores"].contains(name)) { r.why = "unknown core " + pyrepr(J(name)); return r; }
  std::string old = reg["production"].get<std::string>();
  if(name == old) { r.why = name + " is already the production core"; return r; }
  try { load_manifest(main, name, true); } catch(const CoreError &e) { r.why = std::string("not valid as production: ") + e.what(); return r; }
  std::string w = no_switch_window(now);
  if(!w.empty()) { r.why = "inside the no-switch window " + w; r.retry = true; return r; }
  // 12/07/2026 (SIP review): no promotion on a broken R. The scoreboard ($OSAvar/osa_core_scoreboard/scoreboard.json)
  // must measure R from planned stops (r_method "stop") and 90%+ of the candidate's and production's closed trades
  // must have one; --force promotes anyway
  if(!force) {
    const char *v = std::getenv("OSAvar");
    std::string sb = (v && *v ? std::string(v) : main + "/var") + "/osa_core_scoreboard/scoreboard.json";
    J board;
    std::string bad;
    if(!read_json_file(sb, board) || !board.is_object()) bad = "no scoreboard (" + sb + "): run osa_core_scoreboard first";
    else if(!board.contains("r_method") || board["r_method"] != "stop") bad = "the scoreboard's R is from the risk cap, not planned stops: rerun it";
    else {
      for(const std::string &c : {name, old}) {
        const J *a = nullptr;
        if(board.contains("cores") && board["cores"].contains(c) && board["cores"][c].contains("all")) a = &board["cores"][c]["all"];
        if(a && (*a).contains("r_valid") && (*a)["r_valid"].is_number() && (*a)["r_valid"].get<double>() < 0.9)
          bad = c + "'s R is not valid: " + std::to_string((int)(100 * (*a)["r_valid"].get<double>() + 0.5)) +
                "% of its closed trades have a planned stop (90% needed)";
      }
    }
    if(!bad.empty()) { r.why = "R check: " + bad + " (--force promotes anyway)"; return r; }
  }
  auto open_now = open_trading(main, now.day());
  if(!open_now.empty() && !force) {
    std::vector<std::string> p;
    for(auto &o : open_now) p.push_back(o[0] + "/" + o[1] + " " + o[2]);
    r.why = "the production root still trades today: " + join(p, "; ") + " (--force promotes anyway)";
    r.retry = true;
    return r;
  }
  if(dry) { r.done = true; r.notes.push_back("dry run: promote " + name + " (production " + old + ") would run now"); return r; }
  std::string stamp = stamp_of(now);
  auto sh = [&](std::vector<std::string> argv) {
    int rc = run_child(argv, log);
    r.notes.push_back(fs::path(argv[0]).filename().string() + " " + join(std::vector<std::string>(argv.begin() + 1, argv.end()), " ") +
                      ": exit " + std::to_string(rc));
    return rc;
  };
  // 2. the candidate's own managers end (its root is no longer where it runs); production's keep running: what they
  // read is settings (the trade settings each trader command, the core options each SIP run, the registry each tick)
  sh({scripts + "/osa_sip_manager.sh", "--core", name, "stop", "--wait", "120"});
  sh({scripts + "/osa_trader_manager.sh", "--core", name, "--mode", "virtual", "stop", "--wait", "120"});
  // 3. the settings
  std::string newroot = cores_dir(main) + "/" + name, oldroot = cores_dir(main) + "/" + old;
  carry(main + "/trading/trade_settings_paper.json", oldroot + "/trading/trade_settings_paper.json", stamp, r.notes);
  carry(newroot + "/trading/trade_settings_paper.json", main + "/trading/trade_settings_paper.json", stamp, r.notes);
  carry(main + "/var/osa_core_engine/main/params.json", oldroot + "/var/osa_core_engine/" + old + "/params.json", stamp, r.notes);
  if(!carry(newroot + "/var/osa_core_engine/" + name + "/params.json", main + "/var/osa_core_engine/main/params.json", stamp, r.notes))
    r.notes.push_back("model params: " + name + " has none of its own, production's stay");
  // an AI trader core takes everything it built (personal 11/27: "when a core is promoted it takes all its own
  // settings"): its playbook and its switches (blank slate, any-setting self-tune, self-tune, Level 2, options, its
  // today list); production's own are kept as .bak_<stamp>
  carry(newroot + "/agent/playbook.md", main + "/agent/playbook.md", stamp, r.notes);
  for(const char *f : {"agent_blank_slate.on", "agent_self_tune_any.on", "agent_self_tune.on", "book_depth.on", "options_flow.on",
                       "today_list.json", "today_list.txt"})
    carry(newroot + "/etc/" + f, main + "/etc/" + f, stamp, r.notes);
  rewrite_manifest(main, name, J{{"role", "production"}, {"run_mode", "paper"}, {"data_mode", "independent"}}, stamp, r.notes);
  rewrite_manifest(main, old, J{{"role", "dev"}, {"run_mode", "virtual"}, {"data_mode", "shadow"}, {"node", short_host()}}, stamp, r.notes);
  fs::create_directories(oldroot + "/var");
  atomic_write(oldroot + "/var/managers.cpp", "promoted away from production " + now.iso(false) + "\n");
  // 4. the registry
  for(auto &m : set_production(main, name, true, note, now)) r.notes.push_back(m);
  r.done = true;
  return r;
}

}  // namespace osacore

#endif
