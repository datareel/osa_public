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

// ----------------------------------------------------------- //
// osa_repl_copy.h: what is left of the old gxrepl copy checks (11/19/2026: gxrepl is retired; the owner: "The old gxrepl
// goes away"; the original is in the dr_dead_projects repo, osa_prod_replication_v1/osa_repl_copy.h).
//
// Replication is now only DataReel 7.5's gxObjRepl: one node per host (cpp/osa_oodb/osa_repl_hub.cpp), objects only
// over port 2073. No store folder is ever a file copy any more, so the writers' copy checks have nothing to check:
// the functions keep their names for the callers and do the plain thing (a lock is taken or not, no seal, no torn
// copy). lock_holders() still names who holds a busy lock, for the writers' refusal messages.
// Header only.
// ----------------------------------------------------------- //
#ifndef __OSA_REPL_COPY_H__
#define __OSA_REPL_COPY_H__

#include <dirent.h>
#include <limits.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <functional>
#include <string>

namespace osarepl {

inline std::string seal_of(const std::string &) { return ""; }               // no gxrepl seals any more
inline unsigned long long seal_changed_lsn(const std::string &) { return 0; }
inline std::string writer_open_refusal(const std::string &, unsigned = 8) { return ""; }
inline void refuse_torn_copy(const std::string &, const char *) {}
inline void forget_seal(const std::string &) {}

// The processes holding a lock file ("pid program, ..."; /proc on Linux, this user's processes only)
inline std::string lock_holders(const std::string &lock_path)
{
  std::string holders;
#ifdef __linux__
  char want[PATH_MAX];
  if(realpath(lock_path.c_str(), want)) {
    DIR *pd = opendir("/proc");
    struct dirent *pe;
    while(pd && (pe = readdir(pd)) != 0) {
      if(pe->d_name[0] < '1' || pe->d_name[0] > '9') continue;
      std::string base = std::string("/proc/") + pe->d_name;
      DIR *fd = opendir((base + "/fd").c_str());
      if(!fd) continue;
      bool has = false;
      struct dirent *fe;
      while((fe = readdir(fd)) != 0 && !has) {
        char tgt[PATH_MAX];
        ssize_t n = readlink((base + "/fd/" + fe->d_name).c_str(), tgt, sizeof(tgt) - 1);
        if(n > 0) { tgt[n] = 0; has = strcmp(tgt, want) == 0; }
      }
      closedir(fd);
      if(!has || std::string(pe->d_name) == std::to_string((long)getpid())) continue;
      char exe[PATH_MAX];
      ssize_t n = readlink((base + "/exe").c_str(), exe, sizeof(exe) - 1);
      std::string prog = n > 0 ? std::string(exe, (size_t)n) : std::string("?");
      size_t k = prog.find_last_of('/');
      if(k != std::string::npos) prog = prog.substr(k + 1);
      holders += (holders.empty() ? "" : ", ") + std::string(pe->d_name) + " " + prog;
    }
    if(pd) closedir(pd);
  }
#endif
  return holders;
}

// Why a writer's lock is busy, for its refusal message
inline std::string lock_busy_reason(const std::string &lock_path)
{
  std::string holders = lock_holders(lock_path);
  if(!holders.empty()) return "another writer holds " + lock_path + " (" + holders + ")";
  return "another writer holds " + lock_path;
}

// A writer taking its lock (the name stays for the callers: nothing waits for gxrepl any more)
inline bool lock_waiting_for_gxrepl(const std::function<bool()> &try_lock, const std::string &, const char *, int = 0)
{
  return try_lock();
}

} // namespace osarepl

#endif
