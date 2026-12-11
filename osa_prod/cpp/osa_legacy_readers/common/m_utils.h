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

All application utils
*/
// ----------------------------------------------------------- //   
#ifndef __M_UTILS_HPP__
#define __M_UTILS_HPP__

// DataReel includes
#include "gxdlcode.h"
#include "strutil.h"

// C++ library includes
#include <string>

// --------------------------------------------------------------
// Constants and type definitions
// --------------------------------------------------------------

// --------------------------------------------------------------

// Classes

// --------------------------------------------------------------
// Globals configuration variables
// --------------------------------------------------------------

// --------------------------------------------------------------

// Standalone functions

// Remove every leading or trailing c, like the 6.x gxString
// TrimLeading(c) and TrimTrailing(c). Returns the number removed.
inline size_t TrimLeadingChar(std::string &s, char c)
{
  size_t n = s.find_first_not_of(c);
  if(n == std::string::npos) n = s.length();
  s.erase(0, n);
  return n;
}

inline size_t TrimTrailingChar(std::string &s, char c)
{
  size_t keep = s.find_last_not_of(c);
  keep = (keep == std::string::npos) ? 0 : keep + 1;
  size_t n = s.length() - keep;
  s.erase(keep);
  return n;
}

// Remove every p from s, like the 6.x gxString FilterString(p): the
// search restarts one character past each removal. Returns the count.
inline unsigned FilterString(std::string &s, const std::string &p)
{
  unsigned num_removed = 0;
  size_t offset = 0;
  if(p.empty()) return 0;
  while((offset = s.find(p, offset)) != std::string::npos) {
    s.erase(offset, p.length());
    num_removed++;
    offset++;
  }
  return num_removed;
}

// Split a --name=value command line argument: arg keeps the name,
// value gets the text after the first '=' with surrounding spaces
// and quotes removed. Returns false if there is no '='.
inline bool SplitEqualArg(std::string &arg, std::string &value)
{
  size_t eq = arg.find('=');
  if(eq == std::string::npos) return false;
  value = arg.substr(eq + 1);
  arg.erase(eq);
  TrimLeadingChar(value, ' '); TrimTrailingChar(value, ' ');
  TrimLeadingChar(value, '\"'); TrimTrailingChar(value, '\"');
  TrimLeadingChar(value, '\''); TrimTrailingChar(value, '\'');
  return true;
}

#endif // __M_UTILS_HPP__
// ----------------------------------------------------------- // 
// ------------------------------- //
// --------- End of File --------- //
// ------------------------------- //
