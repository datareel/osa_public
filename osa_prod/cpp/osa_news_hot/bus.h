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

// bus.h: the OSA event bus (personal 12/07: "As soon as the news hits the cores need to be alerted"; every catalyst to
// SIP, TAM, FAM and the AI cores at once, a misc kind and the owner's own events).
//
//   news/bus/events.jsonl   one event per line, appended (O_APPEND, one write a line):
//                           {"id", "time" (ISO UTC), "ts" (epoch s), "kind", "symbols": [...], "rating", "title",
//                            "source", "by"}
//                           kind: news | halt | spike | macro | misc | manual | ... (any word; readers never filter)
//   news/bus/wake           rewritten on every event: its mtime is the readers' signal (the SIP manager's AI trade
//                           plan job and the TAM / FAM managers' AI cores watch it; the long SIP trader keeps
//                           news/hot/trader_wake for up news)
//
// Writers: the news hot worker (every checked hot item rated explode / up_lot / down_lot / dumped, once per symbol,
// rule and rating a day; the runner detector's new runners), automate/osa_event.sh (python/osa_events/osa_event.py:
// the owner's manual and misc events, the macro calendar at its release times). The bus only delivers: no rule, no
// filter; each core decides.

#ifndef OSA_NEWS_HOT_BUS_H
#define OSA_NEWS_HOT_BUS_H

#include "nh_py.h"

#include <fcntl.h>
#include <unistd.h>

#include <atomic>
#include <chrono>
#include <cstdio>
#include <string>

namespace nh {
namespace bus {

inline std::string dir(const std::string &data) { return join(news_root(data), "bus"); }
inline std::string events_path(const std::string &data) { return join(dir(data), "events.jsonl"); }
inline std::string wake_path(const std::string &data) { return join(dir(data), "wake"); }

inline std::string new_id(double now) {
    static std::atomic<unsigned> seq{0};
    char b[64];
    std::snprintf(b, sizeof b, "%lld-%d-%u", (long long)(now * 1000), (int)getpid(), seq++);
    return b;
}

// one event: appended in one write, then the wake rewritten; false when it could not be written (never throws)
inline bool publish(const std::string &data, double now, const std::string &kind, const J &symbols, const std::string &rating,
                    const std::string &title, const std::string &source, const std::string &by = "osa_news_hot") {
    try {
        makedirs(dir(data));
        J e = J::object();
        e["id"] = new_id(now);
        e["time"] = iso(from_ts(now));
        e["ts"] = now;
        e["kind"] = kind;
        e["symbols"] = symbols.is_array() ? symbols : J::array();
        e["rating"] = rating;
        e["title"] = title;
        e["source"] = source;
        e["by"] = by;
        std::string line = dumps(e) + "\n";
        int fd = ::open(events_path(data).c_str(), O_WRONLY | O_CREAT | O_APPEND, 0664);
        if(fd < 0) return false;
        bool ok = ::write(fd, line.data(), line.size()) == (ssize_t)line.size();
        ::close(fd);
        J w = J::object();
        w["time"] = now;
        w["id"] = e["id"];
        w["kind"] = kind;
        w["symbols"] = e["symbols"];
        return write_text(wake_path(data), dumps(w)) && ok;
    } catch(const std::exception &) {
        return false;
    }
}

}  // namespace bus
}  // namespace nh

#endif
