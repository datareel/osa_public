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

// movers.h: the stocks moving right now, as the 1-minute price/volume trigger (pm_trigger.h) last saw them
// (12/08/2026 premarket runner study, fixes 4 and 6).
//
//   news/hot/movers_1m.json   {"updated": epoch s, "phase": "pre" | "post" | "regular", "movers": {SYMBOL: {
//                              "day": move against the reference close (0.25 = +25 %), "last", "ref", "dollars": the
//                              session's dollar volume, "recent": the move in the trigger's lookback, "ratio": the
//                              lookback volume against the session's pace, "trigger": true when it fired this pass}}}
//
// Readers: the hot list (hot.h qualify: a moving stock's news passes the average-volume floor and a "little" item on it
// becomes a reaction watch), the instant check (check.h: a reaction watch on a stock already up on the day is promoted)
// and the news manager's watch list (tier 0: every news API polls a mover within a minute). A file older than
// max_age_sec (default 300) means nothing is moving.

#ifndef OSA_NEWS_HOT_MOVERS_H
#define OSA_NEWS_HOT_MOVERS_H

#include "nh_py.h"

#include <mutex>
#include <sys/stat.h>

namespace nh {
namespace movers {

inline std::string path(const std::string &data) { return join(hot_dir(data), "movers_1m.json"); }

// {SYMBOL: {...}} of the newest pass, {} when the file is missing, unreadable or older than max_age_sec; cached by mtime
inline J read(const std::string &data, double max_age_sec = 300) {
    static std::mutex mu;
    static std::string cached_path;
    static double cached_mtime = -1;
    static J cached = J::object();
    std::string p = path(data);
    struct stat st{};
    if(::stat(p.c_str(), &st) != 0) return J::object();
    double mt = double(st.st_mtim.tv_sec) + st.st_mtim.tv_nsec / 1e9;
    double now = to_ts(now_us());
    if(max_age_sec > 0 && now - mt > max_age_sec) return J::object();
    std::lock_guard<std::mutex> g(mu);
    if(p != cached_path || mt != cached_mtime) {
        J doc;
        cached = J::object();
        if(try_load(p, doc) && doc.is_object() && doc.contains("movers") && doc["movers"].is_object()) cached = doc["movers"];
        cached_path = p;
        cached_mtime = mt;
    }
    return cached;
}

// the symbol's record when it is moving: up at least min_day on the day with at least min_dollars traded this session
inline std::optional<J> moving(const std::string &data, const std::string &symbol, double min_day, double min_dollars) {
    J m = read(data);
    if(!m.contains(symbol)) return std::nullopt;
    const J &r = m[symbol];
    double day = r.contains("day") && r["day"].is_number() ? r["day"].get<double>() : 0;
    double dollars = r.contains("dollars") && r["dollars"].is_number() ? r["dollars"].get<double>() : 0;
    if(day >= min_day && dollars >= min_dollars) return r;
    return std::nullopt;
}

}  // namespace movers
}  // namespace nh

#endif
