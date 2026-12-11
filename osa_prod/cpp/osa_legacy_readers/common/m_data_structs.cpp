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

All application data structures
*/
// ----------------------------------------------------------- // 
#include "gxdlcode.h"
#include "m_data_structs.h"

void FinvizData::Clear()
{
  No = 0;
  Ticker.clear();
  Company.clear();
  Sector.clear();
  Industry.clear();
  Country.clear();
  Market_Cap = 0;
  P_E = 0.0;
  Price = 0.0;
  Change = 0.0;
  Volume = 0;
  sortby = sortby_Ticker;
}

void FinvizData::Copy(const FinvizData& ob)
{
  No = ob.No;
  Ticker = ob.Ticker;
  Company = ob.Company;
  Sector = ob.Sector;
  Industry = ob.Industry;
  Country = ob.Country;
  Market_Cap = ob.Market_Cap;
  P_E = ob.P_E;
  Price = ob.Price;
  Change = ob.Change;
  Volume = ob.Volume;
  sortby = ob.sortby;
}

int operator<(const FinvizData &a, const FinvizData &b) {
  switch(a.sortby) {
    case sortby_Volume:
      if(a.Volume < b.Volume) return 1;
      if(a.Volume == b.Volume) {
	if(a.Ticker < b.Ticker) return 1;
      }
      break;
    case sortby_Change:
      if(a.Change < b.Change) return 1;
      if(a.Change == b.Change) {
	if(a.Ticker < b.Ticker) return 1;
      }
      break;
    case sortby_Price:
      if(a.Price < b.Price) return 1;
      if(a.Price == b.Price) {
	if(a.Ticker < b.Ticker) return 1;
      }
      break;
    case sortby_Market_Cap:
      if(a.Market_Cap < b.Market_Cap) return 1;
      if(a.Market_Cap == b.Market_Cap) {
	if(a.Ticker < b.Ticker) return 1;
      }
      break;
    case sortby_P_E:
      if(a.P_E < b.P_E) return 1;
      if(a.P_E == b.P_E) {
	if(a.Ticker < b.Ticker) return 1;
      }
      break;
    case sortby_Company:
      if(a.Company < b.Company) return 1;
      if(a.Company == b.Company) {
	if(a.Ticker < b.Ticker) return 1;
      }
      break;
    case sortby_Sector:
      if(a.Sector < b.Sector) return 1;
      if(a.Sector == b.Sector) {
	if(a.Ticker < b.Ticker) return 1;
      }
      break;
    case sortby_Industry:
      if(a.Industry < b.Industry) return 1;
      if(a.Industry == b.Industry) {
	if(a.Ticker < b.Ticker) return 1;
      }
      break;
    case sortby_Country:
      if(a.Country < b.Country) return 1;
      if(a.Country == b.Country) {
	if(a.Ticker < b.Ticker) return 1;
      }
      break;
    default:
      if(a.Ticker < b.Ticker) return 1;
      break;
  }
  return 0;
}

int operator>(const FinvizData &a, const FinvizData &b)
{
  if(a == b) return 0;
  if(a < b) return 0;
  return 1;
}
// ----------------------------------------------------------- // 
// ------------------------------- //
// --------- End of File --------- //
// ------------------------------- //
