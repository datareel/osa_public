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

// hot_reload.h: the trader's side of the hot reload (osa_public python/osa_sip/osa_sip/hot_reload.py
// note_trade_settings / trade_settings_fallback / changed_key_errors, and broker/cli.py load_profile; the Python stays
// the development version and the reference).
//
// Every trader run that loads its trading profile fine keeps that file as the last good copy and, when it differs from
// the last run's, logs "settings reloaded" with the changed keys old -> new and writes a record
// (<data>/var/hot_reload/loads.jsonl + state/trader__<file>.json), which osa_param_check reads. A paper / virtual /
// dry run whose profile no longer loads (or whose changed key has the wrong kind) uses the last good copy instead and
// logs the error every run until the file is fixed, so the cycles keep managing exits; live refuses as before.
// The bookkeeping never stops a run: a failure to write a record is ignored.
#pragma once

#include <openssl/evp.h>
#include <unistd.h>

#include <algorithm>
#include <cstdio>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <map>
#include <set>
#include <sstream>
#include <string>
#include <vector>

#include "settings.h"
#include "settings_defaults.h"
#include "trader_py.h"

namespace otr {
namespace hot_reload {
namespace fs = std::filesystem;

inline std::string records_dir(const std::string &data) { return (fs::path(data) / "var" / "hot_reload").string(); }
inline std::string abspath(const std::string &p) { std::error_code ec; auto a = fs::absolute(p, ec); return ec ? p : a.lexically_normal().string(); }
inline std::string slug(const std::string &text) {      // re.sub(r'[^A-Za-z0-9_.-]+', '_', text).strip('_')[:120] or 'x'
    std::string out;
    bool under = false;
    for(unsigned char c : text) {
        if(std::isalnum(c) || c == '_' || c == '.' || c == '-') { out += (char)c; under = false; }
        else if(!under) { out += '_'; under = true; }
    }
    while(!out.empty() && out.front() == '_') out.erase(out.begin());
    while(!out.empty() && out.back() == '_') out.pop_back();
    if(out.size() > 120) out.resize(120);
    return out.empty() ? "x" : out;
}
inline bool read_file(const std::string &p, std::string &out) {
    std::ifstream f(p, std::ios::binary);
    if(!f) return false;
    std::stringstream ss;
    ss << f.rdbuf();
    out = ss.str();
    return true;
}
inline std::string file_sha(const std::string &p) {      // hashlib.sha256(bytes).hexdigest()[:16]
    std::string t;
    if(!read_file(p, t)) return "";
    unsigned char md[EVP_MAX_MD_SIZE];
    unsigned int n = 0;
    EVP_Digest(t.data(), t.size(), md, &n, EVP_sha256(), nullptr);
    char hex[17];
    for(unsigned i = 0; i < 8 && i < n; i++) std::snprintf(hex + 2 * i, 3, "%02x", md[i]);
    return std::string(hex, 16);
}
inline J sorted(const J &v) {
    if(v.is_object()) {
        std::vector<std::string> keys;
        for(auto it = v.begin(); it != v.end(); ++it) keys.push_back(it.key());
        std::sort(keys.begin(), keys.end());
        J o = J::object();
        for(auto &k : keys) o[k] = sorted(v[k]);
        return o;
    }
    if(v.is_array()) { J a = J::array(); for(auto &x : v) a.push_back(sorted(x)); return a; }
    return v;
}
inline std::string dumps_sorted(const J &v) { return dumps_compact(sorted(v)); }     // json.dumps(v, sort_keys=True)
inline J flat(const J &cfg) {
    J out = J::object();
    if(!cfg.is_object()) return out;
    for(auto it = cfg.begin(); it != cfg.end(); ++it) if(it.key().empty() || it.key()[0] != '_') out[it.key()] = it.value();
    return out;
}
inline J read_values(const std::string &p) {
    std::string t;
    J d;
    if(!read_file(p, t) || !reg::loads(t, d) || !d.is_object()) return J::object();
    return flat(d);
}
inline J diff(const J &a0, const J &b0) {        // {key: [old, new]}, '(default)' for a key one side lacks
    J a = flat(a0), b = flat(b0), out = J::object();
    std::set<std::string> keys;
    for(auto it = a.begin(); it != a.end(); ++it) keys.insert(it.key());
    for(auto it = b.begin(); it != b.end(); ++it) keys.insert(it.key());
    for(auto &k : keys) {
        J x = a.contains(k) ? a[k] : J("(default)"), y = b.contains(k) ? b[k] : J("(default)");
        if(dumps_sorted(x) != dumps_sorted(y)) out[k] = J::array({x, y});
    }
    return out;
}
inline std::string short_text(const J &v, size_t width = 60) {
    std::string t = v.is_string() ? v.get<std::string>() : dumps_sorted(v);
    return t.size() <= width ? t : t.substr(0, width - 3) + "...";
}
inline std::string describe_changes(const J &changed, size_t limit = 12) {
    std::vector<std::string> parts;
    for(auto it = changed.begin(); it != changed.end(); ++it)
        parts.push_back(it.key() + " " + short_text(it.value()[0]) + " -> " + short_text(it.value()[1]));
    std::sort(parts.begin(), parts.end());
    std::string out;
    for(size_t i = 0; i < parts.size() && i < limit; i++) out += (i ? "; " : "") + parts[i];
    if(parts.size() > limit) out += "; (+" + std::to_string(parts.size() - limit) + " more)";
    return out;
}
inline void write_text(const std::string &path, const std::string &text) {
    fs::create_directories(fs::path(path).parent_path());
    std::string tmp = path + "." + std::to_string(getpid()) + ".tmp";
    { std::ofstream o(tmp, std::ios::binary | std::ios::trunc); o << text; }
    fs::rename(tmp, path);
}
inline J make_record(const std::string &source, const std::string &path, const std::string &process, bool ok, const J &values,
                     const J &changed, const std::string &error, bool start, const std::string &sha) {
    struct timespec ts;
    clock_gettime(CLOCK_REALTIME, &ts);
    double now = (double)ts.tv_sec + ts.tv_nsec / 1e9;
    time_t t = ts.tv_sec;
    struct tm l;
    localtime_r(&t, &l);
    char at[32];
    strftime(at, sizeof at, "%Y-%m-%d %H:%M:%S", &l);
    J r = J::object();
    r["ts"] = std::round(now * 1000.0) / 1000.0;
    r["at"] = at;
    r["pid"] = (long long)getpid();
    r["process"] = process;
    r["source"] = source;
    r["file"] = abspath(path);
    r["sha"] = sha;
    r["ok"] = ok;
    r["start"] = start;
    r["changed"] = changed.is_object() ? changed : J::object();
    r["error"] = error;
    r["values"] = values.is_object() ? values : J::object();
    return r;
}
inline void write_record(const std::string &data, const J &rec) {
    try {
        std::string d = records_dir(data);
        fs::create_directories(d);
        { std::ofstream o((fs::path(d) / "loads.jsonl").string(), std::ios::app); o << dumps_sorted(rec) << '\n'; }
        write_text((fs::path(d) / "state" / (slug(rec["process"].get<std::string>() + "__" + rec["file"].get<std::string>()) + ".json")).string(),
                   dumps_sorted(rec));
    } catch(const std::exception &) {}     // a full disk never stops trading
}
inline std::string last_good_path(const std::string &data, const std::string &path) {
    return (fs::path(records_dir(data)) / "last_good" / (slug(abspath(path)) + ".json")).string();
}
inline std::string state_file(const std::string &data, const std::string &path) {
    return (fs::path(records_dir(data)) / "state" / (slug("trader__" + abspath(path)) + ".json")).string();
}
inline bool trader_state(const std::string &data, const std::string &path, J &last) {
    std::string t;
    return read_file(state_file(data, path), t) && reg::loads(t, last) && last.is_object();
}

// A trader run loaded `path` fine: keep it as the last good copy, and when it differs from the last run's, log and
// record the changed keys old -> new ('settings reloaded'). Never throws.
inline void note_trade_settings(const std::string &data, const std::string &path0, const std::string &process) {
    try {
        std::string path = abspath(path0);
        if(!fs::exists(path)) return;
        std::string sha = file_sha(path);
        J last;
        bool have = trader_state(data, path, last);
        if(have && last.contains("sha") && last["sha"].is_string() && last["sha"].get<std::string>() == sha) return;
        J values = read_values(path);
        J changed = have ? diff(last.value("values", J::object()), values) : J::object();
        if(have) {
            std::string d = describe_changes(changed);
            std::fprintf(stderr, "WARNING settings reloaded (trade_settings, %s) by %s pid %d: %s\n", path.c_str(), process.c_str(),
                         (int)getpid(), d.empty() ? "no value changed" : d.c_str());
        }
        J rec = make_record("trade_settings", path, process, true, values, changed, "", !have, sha);
        write_record(data, rec);
        write_text(state_file(data, path), dumps_sorted(rec));
        std::string text;
        if(read_file(path, text)) write_text(last_good_path(data, path), text);
    } catch(const std::exception &) {}     // bookkeeping never stops a trader run
}

// The last good copy of `path` after the file failed to load, or '' (no copy: the error stands). Logs and records it.
inline std::string trade_settings_fallback(const std::string &data, const std::string &path, const std::string &error,
                                           const std::string &process) {
    std::string good = last_good_path(data, path);
    if(!fs::exists(good)) return "";
    std::fprintf(stderr, "ERROR settings NOT reloaded (trade_settings, %s): %s - this run uses the last good copy (%s)\n",
                 path.c_str(), error.c_str(), good.c_str());
    write_record(data, make_record("trade_settings", path, process, false, read_values(good), J::object(), error.substr(0, 500), false,
                                   file_sha(path)));
    return good;
}

// The kind errors of the keys that changed since the last good load (a number setting given a word, ...): a key that
// was already wrong keeps working as before, only a new edit is held back. [] with no last load to compare with.
// (The Python checks the settings catalog's ranges as well; osa_prod's catalog comes with the settings windows.)
inline std::vector<std::string> changed_key_errors(const std::string &data, const std::string &path) {
    std::vector<std::string> out;
    try {
        J last;
        if(!trader_state(data, path, last)) return out;
        J values = read_values(path);
        J changed = diff(last.value("values", J::object()), values);
        if(changed.empty()) return out;
        J defaults;
        reg::loads(settings::DEFAULTS_JSON, defaults);
        for(auto it = changed.begin(); it != changed.end(); ++it) {
            const std::string &k = it.key();
            if(!defaults.contains(k) || !values.contains(k)) continue;
            const J &d = defaults[k], &v = values[k];
            const char *want = nullptr;
            if(d.is_boolean() && !v.is_boolean()) want = "true or false";
            else if(d.is_number() && (!v.is_number() || v.is_boolean())) want = "a number";
            else if(d.is_array() && !v.is_array()) want = "a list";
            else if(d.is_object() && !v.is_object()) want = "an object";
            if(want) out.push_back(k + ": " + (v.is_string() ? "'" + v.get<std::string>() + "'" : dumps_compact(v)) + " is not " + want);
        }
    } catch(const std::exception &) {}
    return out;
}

// The file a mode actually reads (TradePaths.settings_source)
inline std::string settings_source(const settings::TradePaths &tp, const std::string &mode, const std::string &path) {
    std::error_code ec;
    if(path.empty() && fs::exists(tp.mode_settings_file(mode), ec)) return tp.mode_settings_file(mode);
    return path.empty() ? tp.settings_file() : path;
}

// broker/cli.py load_profile: the trading profile for the mode, with the hot reload's last good copy for a broken edit
// (never for live, which refuses as before)
inline J load_profile(const settings::TradePaths &tp, const std::string &data, const std::string &mode, const std::string &settings_file,
                      const std::string &command) {
    std::string source = settings_source(tp, mode, settings_file);
    std::string process = "trader " + command + " (" + mode + ")";
    bool own = source == tp.mode_settings_file(mode);
    auto from_good = [&](const std::string &good) {
        J s = settings::load(good, own, false);
        s = own ? s : settings::for_mode(s, mode);
        if(!settings::file_keys(good).count("etf_unnamed_refuse")) s["etf_unnamed_refuse"] = true;     // as load_for_mode
        return s;
    };
    J out;
    try {
        out = settings::load_for_mode(tp, mode, settings_file);
    } catch(const std::exception &e) {
        std::string good = mode == "live" ? "" : trade_settings_fallback(data, source, e.what(), process);
        if(good.empty()) throw;
        return from_good(good);
    }
    std::vector<std::string> bad = mode == "live" ? std::vector<std::string>() : changed_key_errors(data, source);
    if(!bad.empty()) {
        std::string why;
        for(size_t i = 0; i < bad.size(); i++) why += (i ? "; " : "") + bad[i];
        std::string good = trade_settings_fallback(data, source, why, process);
        if(!good.empty()) return from_good(good);
    }
    note_trade_settings(data, source, process);
    return out;
}

}  // namespace hot_reload
}  // namespace otr
