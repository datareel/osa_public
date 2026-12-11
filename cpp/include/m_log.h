// ------------------------------- //
// -------- Start of File -------- //
// ------------------------------- //
// ----------------------------------------------------------- //
// C++ Header File
// C++ Compiler Used: GNU
// Produced By: DataReel Software Development Team
// File Creation Date: 10/01/2018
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

Application logging framework
*/
// ----------------------------------------------------------- //   
#ifndef __M_LOG_HPP__
#define __M_LOG_HPP__

// DataReel includes
#include "gxdlcode.h"
#include "systime.h"
#include "logfile.h"

// C++ library includes
#include <mutex>
#include <string>

// --------------------------------------------------------------
// Constants and type definitions
// --------------------------------------------------------------

// Classes
struct  LogConfig {
  LogConfig();
  ~LogConfig();

  // Helper functions
  void Reset();

  // Locking functions
  int GetProcessLock();
  int ReleaseProcessLock();

  // Logging variables
  std::string service_name;
  std::string logfile_name;
  LogFile *logfile;
  int verbose;
  int debug;
  int debug_level;

private: // Thread synchronization
  std::mutex display_lock; // Held from GetProcessLock() to ReleaseProcessLock()
};

// Thread safe console logging functions, with logging to log file
int PrintMessage(const char *mesg1, const char *mesg2 = 0, const char *mesg3 = 0);
int PrintLines(const char *mesg1, const char *mesg2 = 0, 
	       const char *mesg3 = 0);

// Thread safe console only write functions, without logging
int ConsoleWrite(const char *mesg1, const char *mesg2 = 0, const char *mesg3 = 0);
int ConsoleWriteLines(const char *mesg1, const char *mesg2 = 0, 
		      const char *mesg3 = 0);
int ConsoleWriteErr(const char *mesg1, const char *mesg2 = 0, const char *mesg3 = 0);
int ConsoleWriteLinesErr(const char *mesg1, const char *mesg2 = 0, 
			 const char *mesg3 = 0);

// Non-thread safe console logging functions, with logging to log file
int NT_print(const char *mesg1, const char *mesg2 = 0, const char *mesg3 = 0);
int NT_printlines(const char *mesg1, const char *mesg2 = 0, 
		  const char *mesg3 = 0);

// Non-thread safe console only write functions, without logging
int NT_console_write(const char *mesg1, const char *mesg2 = 0, const char *mesg3 = 0);
int NT_console_write_lines(const char *mesg1, const char *mesg2 = 0, 
			   const char *mesg3 = 0);
int NT_console_write_err(const char *mesg1, const char *mesg2 = 0, const char *mesg3 = 0);
int NT_console_write_lines_err(const char *mesg1, const char *mesg2 = 0, 
			       const char *mesg3 = 0);

// Internal processing function
int print_block(const char *mesg1, const char *mesg2, const char *mesg3, int lines, 
		int blob, int standard_error, int log_formatting, int log_to_file,
		int use_verbose_mode, LogFile *my_logfile, const std::string &my_service_name,
		const std::string &my_logfile_name);

// --------------------------------------------------------------
// Globals configuration variables
// --------------------------------------------------------------
extern LogConfig logConfigSruct;
extern LogConfig *logcfg;
// --------------------------------------------------------------

#endif // __M_LOG_HPP__
// ----------------------------------------------------------- // 
// ------------------------------- //
// --------- End of File --------- //
// ------------------------------- //
