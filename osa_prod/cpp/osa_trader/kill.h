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

// kill.h: the kill switch (a kill file $OSA_DATA/trading/KILL_<mode>: while it exists no new orders are placed) and
// the order guard's trip of it.
//
// The C++ production versions of risk.KillSwitch, risk.auto_reset_at and order_guard.trip_kill
// (python/osa_sip/osa_sip/broker/risk.py, order_guard.py; the Python files stay the development versions and the
// reference; tests: python/osa_sip/tests/test_trader_short_cpp.py). A kill file holds {reason, category, time,
// auto_reset_at}: a trip with an auto_reset_at clears at that time (the next pre-market start), the rest only by
// hand; a file without a category is a manual trip. `also`: kill files that block too without being this switch's
// own (the every-mode KILL). `off`: why the broker is turned off in its API settings.

#ifndef OSA_TRADER_KILL_H
#define OSA_TRADER_KILL_H

#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <map>
#include <sstream>

#include "risk.h"
#include "trader_py.h"

namespace otr {
namespace kill {

namespace fs = std::filesystem;

inline const char *MANUAL = "manual";
inline const char *ORDER_CAP = "order_cap";

// When a trip of this category clears on its own in this mode ('' = by hand only)
inline std::string auto_reset_at(const std::string &category, const std::string &mode, const std::string &now) {
    for(const auto &c : risk::auto_reset_categories(mode))
        if(c == category) return risk::next_premarket(now);
    return "";
}

// now.isoformat(timespec='seconds') of a naive time text
inline std::string iso_seconds(const std::string &now) { return now.substr(0, 19); }

class KillSwitch {
public:
    // env: the variables read in place of the process environment (std::nullopt = the environment)
    KillSwitch(const std::string &path, std::vector<std::string> also = {}, std::string off = "",
               std::optional<std::map<std::string, std::string>> env = std::nullopt)
        : path_(path), also_(std::move(also)), off_(std::move(off)), env_(std::move(env)) {}

    bool tripped() const {
        if(!present().empty() || !off_.empty()) return true;
        std::string v;
        if(env_) { auto it = env_->find("OSA_TRADING_DISABLED"); if(it != env_->end()) v = it->second; }
        else { const char *e = std::getenv("OSA_TRADING_DISABLED"); if(e) v = e; }
        v = strip(v);
        return !(v.empty() || v == "0");
    }

    // this switch's own kill file ({} when not tripped); category 'manual' when the file has none
    J info() const {
        std::error_code ec;
        if(!fs::exists(path_, ec)) return J::object();
        J data = read(path_);
        if(!data.is_object()) data = J::object();
        J cat = data.contains("category") ? data["category"] : J();
        data["category"] = py_truthy(cat) ? cat : J(MANUAL);
        return data;
    }

    std::string reason() const {
        auto p = present();
        if(p.empty()) return !off_.empty() ? off_ : (tripped() ? "OSA_TRADING_DISABLED is set" : "");
        std::vector<std::string> out;
        if(!off_.empty()) out.push_back(off_);
        for(const auto &f : p) {
            J data = read(f);
            std::string text;
            if(!data.is_object()) text = "kill file present";
            else {
                text = (data.contains("reason") ? py_str(data["reason"]) : "?") + " (at " +
                       (data.contains("time") ? py_str(data["time"]) : "?") + ")";
                J cat = data.contains("category") ? data["category"] : J();
                if(py_truthy(cat)) {
                    J reset = data.contains("auto_reset_at") ? data["auto_reset_at"] : J();
                    text += " [" + py_str(cat) + ", " + (py_truthy(reset) ? "auto reset " + py_str(reset) + "]" : "clear by hand]");
                }
            }
            out.push_back(f == path_ ? text : fs::path(f).filename().string() + ": " + text);
        }
        std::string s;
        for(size_t i = 0; i < out.size(); i++) s += (i ? "; " : "") + out[i];
        return s;
    }

    // auto_reset: '' = none (cleared by hand only)
    void trip(const std::string &reason, const std::string &now, const std::string &category = MANUAL,
              const std::string &auto_reset = "") {
        std::error_code ec;
        fs::create_directories(fs::path(path_).parent_path(), ec);
        if(fs::exists(path_, ec)) return;
        J d = J::object();
        d["reason"] = reason;
        d["category"] = category;
        d["time"] = iso_seconds(now);
        d["auto_reset_at"] = auto_reset.empty() ? J() : J(iso_seconds(auto_reset));
        std::ofstream f(path_, std::ios::binary | std::ios::trunc);
        f << dumps_compact(d) << "\n";
    }

    // Clear this switch's own file when its auto_reset_at has come: the reason it held, or ''
    std::string auto_reset(const std::string &now) {
        std::error_code ec;
        J data = fs::exists(path_, ec) ? read(path_) : J();
        if(!data.is_object() || !data.contains("auto_reset_at") || !py_truthy(data["auto_reset_at"])) return "";
        std::string due = py_str(data["auto_reset_at"]);
        static const std::regex iso(R"(^\d{4}-\d\d-\d\d([T ]\d\d(:\d\d(:\d\d(\.\d{1,6})?)?)?)?$)");
        if(!std::regex_match(due, iso)) return "";
        if(due.size() == 10) due += "T00:00:00";
        if(due[10] == ' ') due[10] = 'T';
        if(now < due) return "";
        return clear();
    }

    std::string clear() {
        std::error_code ec;
        std::string r = fs::exists(path_, ec) ? reason() : "";
        if(fs::exists(path_, ec)) fs::remove(path_, ec);
        return r;
    }

    const std::string &path() const { return path_; }

private:
    std::string path_;
    std::vector<std::string> also_;
    std::string off_;
    std::optional<std::map<std::string, std::string>> env_;

    std::vector<std::string> present() const {
        std::vector<std::string> out;
        std::error_code ec;
        if(fs::exists(path_, ec)) out.push_back(path_);
        for(const auto &p : also_) if(fs::exists(p, ec)) out.push_back(p);
        return out;
    }

    // the file's JSON object, else null (unreadable, not JSON or not an object)
    static J read(const std::string &p) {
        std::ifstream f(p, std::ios::binary);
        if(!f) return J();
        std::stringstream ss;
        ss << f.rdbuf();
        J d;
        if(!reg::loads(ss.str(), d) || !d.is_object()) return J();
        return d;
    }
};

// order_guard.trip_kill: trip the mode's kill switch for a guard breach (category order_cap), unless tripped already
inline void trip_kill(KillSwitch *kill, const std::string &reason, const std::string &mode, const std::string &now) {
    if(!kill || kill->tripped()) return;
    kill->trip("order guard: " + reason, now, ORDER_CAP, auto_reset_at(ORDER_CAP, mode, now));
}

}  // namespace kill
}  // namespace otr

#endif
