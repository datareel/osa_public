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

// leveraged.h: the leveraged (2x / 3x) sector ETF rules (11/24): the sector read from the ETF's holdings and the
// catastrophe-sized stop. The C++ production version of python/osa_sip/osa_sip/broker/leveraged.py (the Python file
// stays the development version; parity: tests.test_book_rules LeveragedParityCpp).
// NOTICE: rules based automation from public market data, not financial advice.

#ifndef OSA_TRADER_LEVERAGED_H
#define OSA_TRADER_LEVERAGED_H

#include <map>
#include <optional>
#include <string>
#include <vector>

#include "strategy.h"
#include "trader_py.h"

namespace otr {
namespace leveraged {

inline double sf(const J &s, const char *k) { return fnum(attr(s, k), k); }

struct Info { std::string sector; int direction; std::vector<std::string> members; };

inline std::optional<Info> info(const std::string &ticker) {
    static const std::map<std::string, std::pair<std::string, int>> L = {
        {"SOXL", {"semis", 1}}, {"SOXS", {"semis", -1}}, {"TQQQ", {"nasdaq", 1}}, {"SQQQ", {"nasdaq", -1}},
        {"TECL", {"tech", 1}}, {"TECS", {"tech", -1}}, {"SPXL", {"sp500", 1}}, {"SPXS", {"sp500", -1}},
        {"UPRO", {"sp500", 1}}, {"SPXU", {"sp500", -1}}, {"FAS", {"financials", 1}}, {"FAZ", {"financials", -1}},
        {"FNGU", {"fang", 1}}, {"FNGD", {"fang", -1}}, {"UDOW", {"dow", 1}}, {"SDOW", {"dow", -1}}};
    static const std::map<std::string, std::vector<std::string>> M = {
        {"semis", {"NVDA", "AVGO", "AMD", "MU", "TSM", "QCOM", "TXN", "INTC", "MRVL", "LRCX", "AMAT", "KLAC"}},
        {"nasdaq", {"AAPL", "MSFT", "NVDA", "AMZN", "META", "GOOGL", "AVGO", "TSLA", "COST", "NFLX"}},
        {"tech", {"AAPL", "MSFT", "NVDA", "AVGO", "ORCL", "CRM", "AMD", "ADBE", "CSCO", "IBM"}},
        {"sp500", {"AAPL", "MSFT", "NVDA", "AMZN", "META", "GOOGL", "BRK-B", "AVGO", "JPM", "LLY"}},
        {"financials", {"JPM", "BAC", "WFC", "GS", "MS", "C", "BLK", "SCHW", "AXP", "SPGI"}},
        {"fang", {"META", "AAPL", "AMZN", "NFLX", "GOOGL", "MSFT", "NVDA", "TSLA", "AVGO", "CRWD"}},
        {"dow", {"UNH", "GS", "MSFT", "HD", "CAT", "SHW", "V", "AMGN", "MCD", "AXP"}}};
    std::string t = ticker;
    for(auto &c : t) c = (char)std::toupper((unsigned char)c);
    auto it = L.find(t);
    if(it == L.end()) return std::nullopt;
    return Info{it->second.first, it->second.second, M.at(it->second.first)};
}

// a member on the ETF's side of its previous close and of its VWAP; -1: not enough to tell
inline int agrees(Opt last, Opt prev_close, Opt vwap, int direction) {
    if(!last || !prev_close || !vwap || !*prev_close) return -1;
    return (direction * (*last - *prev_close) > 0 && direction * (*last - *vwap) > 0) ? 1 : 0;
}

inline std::string breadth_reason(const std::vector<int> &votes, const J &s) {
    long long known = 0, k = 0;
    for(int v : votes) if(v >= 0) { known++; if(v == 1) k++; }
    long long mn = (long long)sf(s, "leveraged_min_members");
    if(known < mn) return "sector read: " + std::to_string(known) + " members with bars (< " + std::to_string(mn) + ")";
    double frac = double(k) / double(known), need = sf(s, "leveraged_min_breadth");
    if(frac < need)
        return "sector read: " + std::to_string(k) + "/" + std::to_string(known) + " members agree (" + fmt("%.0f", 100.0 * frac) + "% < " +
               fmt("%.0f", 100.0 * need) + "%)";
    return "";
}

inline J sized_row(const J &row, const J &s) {
    Opt buy = num(get(row, "Buy_Start"));
    if(!buy || !*buy) return row;
    double stop = strategy::px(*buy * (1 - sf(s, "leveraged_catastrophe_pct") / 100));
    J out = row;
    out["Stop_Exit"] = stop;
    out["Leveraged_Catastrophe_Stop"] = stop;
    Opt t1 = num(get(row, "Sell_Target_1"));
    if(t1 && *t1 && *buy > stop) out["Reward_Risk"] = py_round((*t1 - *buy) / (*buy - stop), 2);
    return out;
}

}  // namespace leveraged
}  // namespace otr

#endif
