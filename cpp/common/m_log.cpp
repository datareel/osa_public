// ------------------------------- //
// -------- Start of File -------- //
// ------------------------------- //
// ----------------------------------------------------------- // 
// C++ Source Code File
// C++ Compiler Used: GNU
// Produced By: DataReel Software Development Team
// File Creation Date: 10/01/2018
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

Application POSIX and/or WIN32 logging framework
*/
// ----------------------------------------------------------- // 
#include "gxdlcode.h"
#include "m_log.h"
#include "strutil.h"

#include <cstdio>
#include <iostream>

// --------------------------------------------------------------
// Global variable initialzation
// --------------------------------------------------------------
LogConfig LogConfigSruct;
LogConfig *logcfg = &LogConfigSruct;
// --------------------------------------------------------------

LogConfig::LogConfig()
{
  Reset();
}

LogConfig::~LogConfig()
{

}

void LogConfig::Reset()
{
  service_name.clear();
  logfile_name.clear();
  logfile = 0;
  verbose = 0;
  debug = 0;
  debug_level = 1;
}

int LogConfig::GetProcessLock()
{
  display_lock.lock(); // Enter the critical section
  return 1;
}

int LogConfig::ReleaseProcessLock() 
{
  display_lock.unlock(); // Leave the critical section
  return 1;
}

int PrintMessage(const char *mesg1, const char *mesg2, const char *mesg3)
// Thread safe print function used to print and log a console message
{
  if(!logcfg->GetProcessLock()) return 0;
  int log_to_file = 1;
  if(!logcfg->logfile) log_to_file = 0;
  if(logcfg->logfile_name.empty()) log_to_file = 0;
  int rv = print_block(mesg1, mesg2, mesg3, 0, 0, 1, 0, 
		       log_to_file, logcfg->verbose, logcfg->logfile, logcfg->service_name,
		       logcfg->logfile_name);
  logcfg->ReleaseProcessLock(); 
  return rv;
}

int PrintLines(const char *mesg1, const char *mesg2, const char *mesg3)
// Thread safe print function used to print and log a console message
{
  if(!logcfg->GetProcessLock()) return 0;
  int log_to_file = 1;
  if(!logcfg->logfile) log_to_file = 0;
  if(logcfg->logfile_name.empty()) log_to_file = 0;
  int rv = print_block(mesg1, mesg2, mesg3, 1, 0, 1, 0, 
		       log_to_file, logcfg->verbose, logcfg->logfile, logcfg->service_name,
		       logcfg->logfile_name);
  logcfg->ReleaseProcessLock(); 
  return rv;
}

int ConsoleWrite(const char *mesg1, const char *mesg2, const char *mesg3)
// Thread safe print function used write a console message
{
  if(!logcfg->GetProcessLock()) return 0;
  int rv = print_block(mesg1, mesg2, mesg3, 0, 0, 0, 0, 0, 1, 0, logcfg->service_name
		       , logcfg->logfile_name);
  logcfg->ReleaseProcessLock(); 
  return rv;
}

int ConsoleWriteLines(const char *mesg1, const char *mesg2, const char *mesg3)
// Thread safe print function used write a console message
{
  if(!logcfg->GetProcessLock()) return 0;
  int rv = print_block(mesg1, mesg2, mesg3, 1, 0, 0, 0, 0, 1, 0, logcfg->service_name,
		       logcfg->logfile_name);
  logcfg->ReleaseProcessLock(); 
  return rv;
}

int ConsoleWriteErr(const char *mesg1, const char *mesg2, const char *mesg3)
// Thread safe print function used write a console message
{
  if(!logcfg->GetProcessLock()) return 0;
  int rv = print_block(mesg1, mesg2, mesg3, 0, 0, 1, 0, 0, 1, 0, logcfg->service_name,
		       logcfg->logfile_name);
  logcfg->ReleaseProcessLock(); 
  return rv;
}

int ConsoleWriteLinesErr(const char *mesg1, const char *mesg2, const char *mesg3)
// Thread safe print function used write a console message
{
  if(!logcfg->GetProcessLock()) return 0;
  int rv = print_block(mesg1, mesg2, mesg3, 1, 0, 1, 0, 0, 1, 0, logcfg->service_name,
		       logcfg->logfile_name);
  logcfg->ReleaseProcessLock(); 
  return rv;
}

int NT_print(const char *mesg1, const char *mesg2, const char *mesg3)
// Non-Thread safe print function used to print and log a console message
{
  int log_to_file = 1;
  if(!logcfg->logfile) log_to_file = 0;
  if(logcfg->logfile_name.empty()) log_to_file = 0;
  return print_block(mesg1, mesg2, mesg3, 0, 0, 1, 0, 
		     log_to_file, logcfg->verbose, logcfg->logfile, logcfg->service_name,
		     logcfg->logfile_name);
}

int NT_printlines(const char *mesg1, const char *mesg2, const char *mesg3)
// Non-Thread safe print function used to print and log a console message
{
  int log_to_file = 1;
  if(!logcfg->logfile) log_to_file = 0;
  if(logcfg->logfile_name.empty()) log_to_file = 0;
  return print_block(mesg1, mesg2, mesg3, 1, 0, 1, 0, 
		     log_to_file, logcfg->verbose, logcfg->logfile, logcfg->service_name,
		     logcfg->logfile_name);
}

int NT_console_write(const char *mesg1, const char *mesg2, const char *mesg3)
// Non-Thread safe print function used write a console message
{
  return print_block(mesg1, mesg2, mesg3, 0, 0, 0, 0, 0, 1, 0, 
		     logcfg->service_name, logcfg->logfile_name);
}

int NT_console_write_lines(const char *mesg1, const char *mesg2, const char *mesg3)
// Non-Thread safe print function used write a console message
{
  return print_block(mesg1, mesg2, mesg3, 1, 0, 0, 0, 0, 1, 0, 
		     logcfg->service_name, logcfg->logfile_name);
}

int NT_console_write_err(const char *mesg1, const char *mesg2, const char *mesg3)
// Non-Thread safe print function used write a console message
{
  return print_block(mesg1, mesg2, mesg3, 0, 0, 1, 0, 0, 1, 0, 
		     logcfg->service_name, logcfg->logfile_name);
}

int NT_console_write_lines_err(const char *mesg1, const char *mesg2, const char *mesg3)
// Non-Thread safe print function used write a console message
{
  return print_block(mesg1, mesg2, mesg3, 1, 0, 1, 0, 0, 1, 0, 
		     logcfg->service_name, logcfg->logfile_name);
}

int print_block(const char *mesg1, const char *mesg2, const char *mesg3, 
		int lines, int blob, int standard_error, int log_formatting,
		int log_to_file, int use_verbose_mode, LogFile *my_logfile, 
		const std::string &my_service_name, const std::string &my_logfile_name)
// Internal processing print function used to print and log a console message
{
  if(!mesg1) return 0;

  if(!my_logfile) log_to_file = 0;
  
  std::string output_message;

  if(lines) {
    if(log_formatting) {
      if(mesg1) str_append(output_message, syslog_time(), " ", my_service_name, ": ", mesg1, "\n");
      if(mesg2) str_append(output_message, syslog_time(), " ", my_service_name, ": ", mesg2, "\n");
      if(mesg3) str_append(output_message, syslog_time(), " ", my_service_name, ": ", mesg3, "\n");
    }
    else {
      if(mesg1) str_append(output_message, mesg1, "\n");
      if(mesg2) str_append(output_message, mesg2, "\n");
      if(mesg3) str_append(output_message, mesg3, "\n");
    }
  }
  else if(blob) {
    if(log_formatting) {
      str_append(output_message, syslog_time(), " ", my_service_name, ": ", "Message Block <<", "\n");
      if(mesg1) output_message += mesg1;
      if(mesg2) output_message += mesg2; 
      if(mesg3) output_message += mesg3; 
      str_append(output_message, ">>", "\n");
    }
    else {
      if(mesg1) output_message += mesg1;
      if(mesg2) output_message += mesg2; 
      if(mesg3) output_message += mesg3; 
    }
  }
  else {
    if(log_formatting) str_append(output_message, syslog_time(), " ", my_service_name, ": ");
    if(mesg1) output_message += mesg1;
    if(mesg2) str_append(output_message, " ", mesg2);
    if(mesg3) str_append(output_message, " ", mesg3);
    output_message += "\n";
  }

  if((log_to_file) && (my_logfile)) {
    if(my_logfile->Open(my_logfile_name)) {
      my_logfile->Write(output_message);
      my_logfile->Flush();
      my_logfile->Close();
    }
    else { // Could not write to log file so echo to STDERR
      std::string error_message = str_cat(syslog_time(), " ", my_service_name, ": ",
					  "Error writing to log file ", my_logfile_name, "\n");
      error_message += output_message;
      fprintf(stderr, "%s", error_message.c_str());
      fflush(stderr);
    }
  }

  if(use_verbose_mode) {
    if(standard_error) {
      fprintf(stderr, "%s", output_message.c_str());
      fflush(stderr);
    }
    else {
      std::cout.write(output_message.c_str(), output_message.length());
      std::cout.flush();
    } 
  }

  return 1;
}
// ----------------------------------------------------------- // 
// ------------------------------- //
// --------- End of File --------- //
// ------------------------------- //
