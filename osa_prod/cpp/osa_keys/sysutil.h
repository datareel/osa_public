// ----------------------------------------------------------- //
// C++ Header File
// C++ Compiler Used: GNU
// Produced By: DataReel Software Development Team
// File Creation Date: 12/10/2026
// Date Last Modified: 12/10/2026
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
// The small POSIX layer the key store needs: run a program with no shell (input on its standard input, both
// outputs read, a time limit), find a program on the PATH, a private folder and file (mode 700 / 600), a password
// read with no echo, and wipe() to zero a secret before it is freed.
// ----------------------------------------------------------- //
#ifndef OSA_KEYS_SYSUTIL_H
#define OSA_KEYS_SYSUTIL_H

#include <string>
#include <vector>

namespace osa {
namespace sys {

std::string env(const char *name);
std::string home_dir();
std::string path_join(const std::string &a, const std::string &b);
long process_id();
bool stdin_is_terminal();

// mkdir -p, then mode 700
bool make_private_dir(const std::string &dir, std::string *error);
// Written to PATH.tmp (mode 600, created new), synced, renamed over PATH
bool write_private_file(const std::string &path, const std::string &data, std::string *error);
// The user's private folder in memory for a file a library must have (a broker SDK's session token, a lock):
// /dev/shm/osa-<uid>[/SUB] ($OSA_RUNTIME_DIR instead of /dev/shm/osa-<uid>, tests), each level mode 700. Refused
// unless /dev/shm is a tmpfs (never a disk) and the base folder is a real folder owned by this user with mode 700.
bool runtime_dir(const std::string &sub, std::string &dir, std::string *error);
// Overwrite a file with zeros, sync, then remove it (a token file in the runtime folder); true when it is gone
bool wipe_file(const std::string &path);
// Group or others have any permission on PATH
bool others_can_access(const std::string &path);

// A program's path: a name with '/' as given (when it is a file), else the first executable on the PATH
std::string find_program(const std::string &name);

struct ProgramResult {
  bool started = false;
  bool timed_out = false;
  int exit_code = -1;
  std::string out, err, error;
};
// argv[0] is run with execv (no shell, no PATH search: give a full path); input goes on its standard input.
// timeout_s > 0: the program's process group is killed at the limit.
ProgramResult run_program(const std::vector<std::string> &argv, const std::string &input, int timeout_s = 0);

// One line read from the terminal with no echo (false when standard input is not a terminal)
bool read_hidden(const std::string &prompt, std::string &out);
// Zero the string's bytes, then clear it
void wipe(std::string &s);

}  // namespace sys
}  // namespace osa

#endif  // OSA_KEYS_SYSUTIL_H
