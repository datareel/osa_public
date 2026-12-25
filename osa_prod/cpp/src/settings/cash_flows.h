// SPDX-License-Identifier: GPL-3.0-or-later
// A cash deposit (or withdrawal) record per core: $OSA_PROD_DATA/cores/<core>/etc/cash_flows.json
//   {"schema": "cash_flows/1", "starting_cash": 25000,
//    "flows": [{"day": "2026-12-23", "amount": 57500, "note": "deposit"}]}
// starting_cash is the account before the first flow; each flow counts from its day on (a negative amount is a
// withdrawal). The record is what the reports use to tell money put in from money made: a day's P/L leaves out
// that day's flows, and the account's "start" on a day is starting_cash plus the flows up to and with it.
// The core itself trades with core.json's virtual_cash, as before; the manager alerts when the two disagree.
// A missing file: no flows, every reader keeps its old start (core.json's virtual_cash).
#pragma once

#include <string>
#include <vector>

namespace osa {

struct CashFlow {
  std::string day;   // YYYY-MM-DD (ET)
  double amount = 0;
  std::string note;
};

struct CashFlows {
  bool present = false;   // the file was read and is good
  double starting_cash = 0;
  std::vector<CashFlow> flows;   // sorted by day
};

// <prod_data>/cores/<core>/etc/cash_flows.json
std::string cash_flows_path(const std::string &prod_data, const std::string &core);
// false with why: missing (why empty) or not valid (why says what); out is then not present
bool read_cash_flows(const std::string &prod_data, const std::string &core, CashFlows &out, std::string *why = nullptr);
// The account's start on `day`: starting_cash + every flow on or before day. Without a record: fallback.
double starting_cash_on(const CashFlows &cf, const std::string &day, double fallback);
// The flows on exactly `day` (what that day's P/L leaves out); 0 without a record
double cash_flows_on(const CashFlows &cf, const std::string &day);
// One call for a reader that has only the core: read the record and return starting_cash_on (fallback when none)
double starting_cash_on(const std::string &prod_data, const std::string &core, const std::string &day, double fallback);

}  // namespace osa
