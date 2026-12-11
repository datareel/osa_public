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

All application data structures
*/
// ----------------------------------------------------------- //   
#ifndef __M_DATA_STRUCTS_HPP__
#define __M_DATA_STRUCTS_HPP__

// DataReel includes
#include "gxdlcode.h"

// C++ library includes
#include <string>

// --------------------------------------------------------------
// Constants and type definitions
// --------------------------------------------------------------
enum StockSortType {
  sortby_Ticker = 0,
  sortby_Volume,
  sortby_Change,
  sortby_Price,
  sortby_Market_Cap,
  sortby_P_E,
  sortby_Company,
  sortby_Sector,
  sortby_Industry,
  sortby_Country,
  sortby_Date,
  sortby_LastBuySignalDate,
  sortby_LastBuySignalDays,
  sortby_LastShortSignalDate,
  sortby_LastShortSignalDays,
  sortby_MACD,
  sortby_Histogram,
  sortby_Signal,
  sortby_Open,
  sortby_Close,
  sortby_Low,
  sortby_High
};

enum OutputFormatType {
  format_csv,
  format_html,
  format_text
};
// --------------------------------------------------------------

// Classes
class FinvizData {
public:
  FinvizData() {
    Clear();
  }
  FinvizData(const FinvizData& ob) {
    Copy(ob);
  }
  FinvizData& operator=(const FinvizData& ob) {
    if(this != &ob) Copy(ob);
    return *this;
  }

public:
  friend int operator==(const FinvizData &a, const FinvizData &b) {
    return !(a != b);
  }

  friend int operator!=(const FinvizData &a, const FinvizData &b) {
    if(a.Ticker != b.Ticker) return 1;
    return 0;
  }

  friend int operator<(const FinvizData &a, const FinvizData &b);
  friend int operator>(const FinvizData &a, const FinvizData &b);
  
  void Clear();
  void Copy(const FinvizData& ob);

public:
  unsigned No;
  std::string Ticker;
  std::string Company;
  std::string Sector;
  std::string Industry;
  std::string Country;
  unsigned long long Market_Cap;
  float P_E;
  float Price;
  float Change;
  unsigned Volume;
  StockSortType sortby;
};

// --------------------------------------------------------------
// Globals configuration variables
// --------------------------------------------------------------

// --------------------------------------------------------------

#endif // __M_DATA_STRUCTS_HPP__
// ----------------------------------------------------------- // 
// ------------------------------- //
// --------- End of File --------- //
// ------------------------------- //
