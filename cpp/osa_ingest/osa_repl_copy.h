// ------------------------------- //
// -------- Start of File -------- //
// ------------------------------- //
// ----------------------------------------------------------- //
// C++ Header File Name: osa_repl_copy.h
// Produced By: DataReel Software Development Team
// File Creation Date: 11/10/2026
// Copyright (c) 2001-2026 DataReel Software Development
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
*/
// SPDX-License-Identifier: GPL-3.0-or-later
//
// A store's writer and the gxrepl copies (docs/automation/gxrepl_install.md
// section 7). gxrepl keeps a seal per copied folder in the copy's set root,
// <root>/.gxrepl/units/<key> (key "_root", or "_" + the folder relative to
// the root with '/' as '#'): "copying" from the moment a copy of the folder
// starts, and "gen G" plus the files' hashes once the copy is whole.
//
// A writer that finds an odd generation in commit.bin at open normally
// repairs it (its own crash inside a batch: the journal replays). On a gxrepl
// copy an odd generation is a copy left half way (torn): the files are a mix
// of commits and nothing can repair them. So a writer refuses to open a
// sealed folder that is not whole (writer_open_refusal), unless
// OSA_ACCEPT_TORN=1. Once a
// writer has opened its folder whole, the folder is live data (a take over),
// not a copy: the writer drops its seal, so its own later crashes repair as
// usual.
#ifndef __OSA_REPL_COPY_H__
#define __OSA_REPL_COPY_H__

#include <dirent.h>
#include <limits.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>
#include <functional>
#include <string>

namespace osarepl {

// The seal file of folder dir when dir is inside a gxrepl copy with a seal for it, else ""
inline std::string seal_of(const std::string &dir)
{
  char real[PATH_MAX];
  if(!realpath(dir.c_str(), real)) return "";
  std::string d = real, a = d;
  for(int up = 0; up < 12 && !a.empty(); up++) {
    struct stat st;
    if(stat((a + "/.gxrepl/units").c_str(), &st) == 0 && S_ISDIR(st.st_mode)) {
      std::string rel = d.size() > a.size() ? d.substr(a.size() + 1) : std::string();
      std::string key = rel.empty() ? std::string("_root") : "_" + rel;
      for(auto &c : key) if(c == '/') c = '#';
      std::string p = a + "/.gxrepl/units/" + key;
      return stat(p.c_str(), &st) == 0 ? p : std::string();
    }
    size_t k = a.find_last_of('/');
    if(k == std::string::npos || k == 0) break;
    a = a.substr(0, k);
  }
  return "";
}

// 11/14/2026 (seal per folder, DataReel gxrepl-seal-per-folder): the ship log record that last changed folder
// dir on a gxrepl copy, 0 if a ship log does not seal it. The seal is "log G L S C": L is the stream's applied
// position (it moves with every record of stream S, whatever folder that record changed), C the last record
// that changed THIS folder. A seal from before C ("log G L S") reads as C = L. The derived indexes of the
// folder (derived.stamp "lsn") are current when they were built at C.
inline unsigned long long seal_changed_lsn(const std::string &dir)
{
  std::string p = seal_of(dir);
  if(p.empty()) return 0;
  FILE *f = fopen(p.c_str(), "rb");
  if(!f) return 0;
  unsigned long long g = 0, l = 0, c = 0;
  char sname[256] = {0};
  int got = fscanf(f, "log %llu %llu %255s %llu", &g, &l, sname, &c);
  fclose(f);
  if(got < 2) return 0;
  return got >= 4 ? c : l;
}

// The first thing a writer's open does, before its journal (whose replay changes the files): "" to go on,
// or why it must not open dir. It refuses only a folder gxrepl sealed (a copy) that is not whole: the seal
// says "copying" (a copy under way or stopped half way), or the commit block (generation at byte gen_offset)
// is missing or odd. OSA_ACCEPT_TORN=1 opens it anyway (the writer then repairs what it can).
inline std::string writer_open_refusal(const std::string &dir, unsigned gen_offset = 8)
{
  std::string s = seal_of(dir);
  if(s.empty()) return "";
  const char *e = getenv("OSA_ACCEPT_TORN");
  if(e && strcmp(e, "1") == 0) return "";
  std::string why;
  char head[8] = {0};
  FILE *f = fopen(s.c_str(), "rb");
  if(f) { if(fread(head, 1, 7, f) == 0) head[0] = 0; fclose(f); }
  if(strncmp(head, "copying", 7) == 0) why = "a copy of it is under way or stopped half way";
  else {
    uint64_t g = 0;
    FILE *c = fopen((dir + "/commit.bin").c_str(), "rb");
    if(!c) why = "it has no commit.bin";
    else {
      if(fseek(c, (long)gen_offset, SEEK_SET) != 0 || fread(&g, 8, 1, c) != 1) why = "its commit.bin is short";
      else if(g & 1) why = "its commit.bin generation " + std::to_string((unsigned long long)g) + " is odd";
      fclose(c);
    }
  }
  if(why.empty()) return "";
  return dir + " is a gxrepl copy that is not whole (" + why + "; seal " + s + "): repair it first "
         "(automate/gxrepl.sh once --set NAME from its source, or drop the copy), or set OSA_ACCEPT_TORN=1 "
         "to open it anyway";
}

// The writer stops (exit 75) instead of opening a copy that is not whole: a store that cannot open would let
// its program read on and drop the input meant for it. The manager that restarts it logs the line each time.
inline void refuse_torn_copy(const std::string &dir, const char *prog)
{
  std::string why = writer_open_refusal(dir);
  if(why.empty()) return;
  fprintf(stderr, "%s: REFUSED: %s\n", prog, why.c_str());
  fflush(stderr);
  exit(75);
}

// A writer that opened dir whole: dir is live data now, not a copy
inline void forget_seal(const std::string &dir)
{
  std::string s = seal_of(dir);
  if(!s.empty()) unlink(s.c_str());
}

// 11/11/2026 (review): the processes holding a lock file ("pid program, ..."; /proc on Linux, this user's
// processes only), and whether one of them is gxrepl (its program name starts "gxrepl": after a hot install
// /proc/<pid>/exe reads "gxrepl (deleted)")
inline std::string lock_holders(const std::string &lock_path, bool &by_gxrepl)
{
  std::string holders;
  by_gxrepl = false;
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
      if(prog.compare(0, 6, "gxrepl") == 0) by_gxrepl = true;
      holders += (holders.empty() ? "" : ", ") + std::string(pe->d_name) + " " + prog;
    }
    if(pd) closedir(pd);
  }
#endif
  return holders;
}

// Why a writer's lock is busy, for its refusal message: who holds it, and when gxrepl does, that this node holds
// a gxrepl copy gxrepl is changing (the standby; a writer here would split the brain) or a derived index
// rebuild (seconds) is running, not "another writer holds"
inline std::string lock_busy_reason(const std::string &lock_path)
{
  bool by_gxrepl = false;
  std::string holders = lock_holders(lock_path, by_gxrepl);
  char host[256] = {0};
  gethostname(host, sizeof(host) - 1);
  if(by_gxrepl)
    return lock_path + " is held by gxrepl (" + holders + "): it is changing this node's copy (" + host +
           " is the gxrepl copy, the standby: a writer here would split the brain; take over first, "
           "gxrepl_install.md section 7: promote-check) or rebuilding its derived indexes (seconds): retry";
  if(!holders.empty()) return "another writer holds " + lock_path + " (" + holders + ")";
  return "another writer holds " + lock_path;
}

// 11/11/2026 (review): a writer taking its lock: while gxrepl holds it (a copy change, or a derived index rebuild
// of 25-35 s after a take over), wait up to max_sec, logged once; any other holder refuses at once (the caller
// prints lock_busy_reason). A writer that exits at once would count as a failed start (the managers' fallback).
inline bool lock_waiting_for_gxrepl(const std::function<bool()> &try_lock, const std::string &lock_path,
                                    const char *prog, int max_sec = 60)
{
  bool told = false;
  for(int i = 0; i <= max_sec * 2; i++) {
    if(try_lock()) return true;
    bool by_gxrepl = false;
    std::string holders = lock_holders(lock_path, by_gxrepl);
    if(!by_gxrepl) return false;
    if(!told) {
      fprintf(stderr, "%s: %s is held by gxrepl (%s): waiting up to %d s\n", prog, lock_path.c_str(), holders.c_str(), max_sec);
      told = true;
    }
    usleep(500000);
  }
  return try_lock();
}

} // namespace osarepl

#endif // __OSA_REPL_COPY_H__
// ----------------------------------------------------------- //
// ------------------------------- //
// --------- End of File --------- //
// ------------------------------- //
