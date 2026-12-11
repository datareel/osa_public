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

// news_ops.h: the news operator commands of automate/osa_news.sh in C++ (11/20/2026; the port of osa_public's
// python/osa_news/osa_news/cli.py, fetch.py, reader.py news_for / summarize / manager_state, keys.py status and
// framework.py describe / write_settings, the reference). Same options, outputs and files as the Python commands:
//
//   osa_news_hot fetch SYM ... [--api A,B] [--no-store] [--limit N]   read the symbols through the news stack now
//   osa_news_hot show SYM [--days N] [--kinds K,K] [--limit N] [--json]  the symbol's news from the database
//   osa_news_hot feed [--since T | --hours H] [--symbols S,S] [--apis A,A] [--kinds K,K] [--cursor FILE] [--limit N]
//                                                    read only: the items as JSON lines, oldest first (12/02/2026:
//                                                    OCA and OOA read the OSA news database with it)
//   osa_news_hot email-rules [--filters FILE] [--only NAME,NAME] [--apply]
//                                                    the email API's rules from Thunderbird's message filters
//   osa_news_hot status [--json]                     the database and the news manager
//   osa_news_hot apis [--init] [--json]              every API: kind, implemented, keys, usable (--init writes each
//                                                    missing $OSA_DATA/news/<api>/api_settings.json)
//   osa_news_hot check [--symbols S,S] [--api A,B]   read-only: each usable API once (nothing stored)
//   osa_news_hot rate "headline" [--summary TEXT]    how the rating rules rate a headline
//   osa_news_hot keys                                where each news key comes from (never a value); osa_prod
//                                                    reads keys only, so --import / --set stay in the key tooling
//   osa_news_hot rebuild [--keep-days 90]            every by_symbol index written again from the day files
//
// Keys come from the environment only (automate/osa_news.sh loads them with osa_keys.sh); no key is printed.
// Tests: OSA_NEWS_HTTP_FIXTURES=<file.json> ({url: body text, or {"status": N, "reason": R}}) answers every request
// of fetch / check from that file instead of the network; OSA_NEWS_FAKE_NOW=<unix seconds> fixes the clock.
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#ifndef OSA_NEWS_HOT_NEWS_OPS_H
#define OSA_NEWS_HOT_NEWS_OPS_H

#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

#include <fstream>
#include <iostream>
#include <sstream>
#include <memory>
#include <thread>

#include "facts_cache.h"
#include "hot.h"
#include "news_apis.h"
#include "news_store.h"

namespace nh {
namespace ops {

struct UsageError : std::runtime_error { using std::runtime_error::runtime_error; };

// the options a command takes (argparse: anything else is an error, exit 2)
struct Opts {
    std::map<std::string, std::string> opt;
    std::set<std::string> flags;
    std::vector<std::string> pos;
    bool has(const std::string &f) const { return flags.count(f) > 0; }
    std::string get(const std::string &k, const std::string &d) const { auto it = opt.find(k); return it == opt.end() ? d : it->second; }
};
inline Opts parse(int argc, char **argv, int from, const std::set<std::string> &flag_names, const std::set<std::string> &value_names) {
    Opts a;
    for(int i = from; i < argc; i++) {
        std::string s = argv[i];
        if(s.size() > 2 && s.rfind("--", 0) == 0) {
            size_t eq = s.find('=');
            std::string k = eq == std::string::npos ? s : s.substr(0, eq);
            if(flag_names.count(k)) { if(eq != std::string::npos) throw UsageError("argument " + k + ": ignored explicit argument '" + s.substr(eq + 1) + "'"); a.flags.insert(k); }
            else if(value_names.count(k)) {
                if(eq != std::string::npos) a.opt[k] = s.substr(eq + 1);
                else if(i + 1 < argc) a.opt[k] = argv[++i];
                else throw UsageError("argument " + k + ": expected one argument");
            } else throw UsageError("unrecognized arguments: " + s);
        } else a.pos.push_back(s);
    }
    return a;
}
inline double num_arg(const Opts &a, const std::string &k, double d, bool integer = false) {
    auto it = a.opt.find(k);
    if(it == a.opt.end()) return d;
    try {
        size_t used = 0;
        double v = integer ? (double)std::stoll(it->second, &used) : std::stod(it->second, &used);
        if(used != it->second.size()) throw std::invalid_argument("x");
        return v;
    } catch(const std::exception &) {
        throw UsageError("argument " + k + ": invalid " + std::string(integer ? "int" : "float") + " value: '" + it->second + "'");
    }
}
inline std::vector<std::string> split_csv(const std::string &s) {
    std::vector<std::string> out;
    size_t i = 0;
    while(true) {
        size_t j = s.find(',', i);
        out.push_back(s.substr(i, j == std::string::npos ? std::string::npos : j - i));
        if(j == std::string::npos) break;
        i = j + 1;
    }
    return out;
}
inline std::string strip(const std::string &s) { return osan::py_strip(s); }

// ---- printing (cli.py local / print_items) ----
inline std::string local(const J &ts_text) {
    OptT t = ts_text.is_string() ? parse_iso(ts_text.get<std::string>()) : std::nullopt;
    if(!t) return "?";
    Et e = et(*t);
    char b[16];
    std::snprintf(b, sizeof b, "%02d/%02d %02d:%02d", e.m, e.d, e.H, e.M);
    return b;
}
inline std::string ljust(const std::string &s, size_t w) { size_t n = ulen(s); return n >= w ? s : s + std::string(w - n, ' '); }
inline std::string rjust(const std::string &s, size_t w) { size_t n = ulen(s); return n >= w ? s : std::string(w - n, ' ') + s; }
inline std::string text_of(const J &v) { return v.is_string() ? v.get<std::string>() : repr(v); }
// i.get(k) or '' / '-'
inline std::string or_text(const J &d, const char *k, const std::string &dflt) { const J &v = get(d, k); return truthy(v) ? text_of(v) : dflt; }
inline std::string joined(const J &list, const std::string &sep) {
    std::string out;
    bool first = true;
    if(truthy(list) && list.is_array())
        for(auto &x : list) { if(!first) out += sep; first = false; out += text_of(x); }
    return out;
}
inline std::string time_key(const J &i) { const J &t = get(i, "time"); return truthy(t) && t.is_string() ? t.get<std::string>() : ""; }

inline void print_items(const std::vector<J> &items, size_t width = 110) {
    for(auto &i : items) {
        std::string tags = truthy(get(i, "tags")) ? " [" + joined(get(i, "tags"), ", ") + "]" : "";
        std::string src = joined(get(i, "apis"), "+");
        std::string kind = i.is_object() && i.contains("kind") ? text_of(i["kind"]) : "";
        std::cout << local(get(i, "time")) << "  " << ljust(kind, 13) << " " << head(or_text(i, "title", ""), width) << tags << "\n";
        std::cout << std::string(13, ' ') << " " << or_text(i, "publisher", "-") << " via " << src << "  " << or_text(i, "url", "") << "\n";
    }
}

// ---- the HTTP fixtures (tests) ----
inline osan::HttpFetch fixture_transport() {
    std::string path = env("OSA_NEWS_HTTP_FIXTURES");
    if(path.empty()) return nullptr;
    auto doc = std::make_shared<J>(load_file(path));
    return [doc](const std::string &url, const std::vector<std::pair<std::string, std::string>> &, double) {
        const J &v = get(*doc, url);
        if(v.is_null()) throw osan::HttpError("no answer from " + osan::url_host_path(url) + ": no fixture", 0);
        if(v.is_object()) {
            int code = (int)fnum(get(v, "status"));
            throw osan::HttpError("HTTP " + std::to_string(code) + " " + text_of(get(v, "reason")) + " from " + osan::url_host_path(url), code);
        }
        osan::HttpResponse r;
        r.status = 200;
        r.body = text_of(v);
        return r;
    };
}
inline std::string data() { return osan::data_dir_default(); }
inline std::unique_ptr<osan::NewsApi> make(const std::string &name) {
    try { return osan::make_api(name, data(), fixture_transport()); }
    catch(const std::invalid_argument &e) { throw PyErr("KeyError", std::string("\"") + e.what() + "\""); }
}
inline std::string error_text(const osan::NewsApi &api, const std::exception &e) {   // api.redact(f"{type}: {error}")
    return api.redact_text(osan::py_error_text(e));
}

// ---- fetch (fetch.py fetch_symbols, outside the manager) ----
struct ApiRec { long items = 0; std::vector<std::pair<std::string, std::string>> errors; int requests = 0; double seconds = 0; std::string error; std::vector<J> got; };

inline int cmd_fetch(const Opts &a) {
    if(a.pos.empty()) throw UsageError("the following arguments are required: symbols");
    std::vector<std::string> names;
    if(!a.get("--api", "").empty()) names = split_csv(a.get("--api", ""));
    long limit = (long)num_arg(a, "--limit", 10, true);
    std::vector<std::string> symbols, seen;
    for(auto &s : a.pos) {
        if(std::find(seen.begin(), seen.end(), s) != seen.end()) continue;
        seen.push_back(s);
        if(!s.empty()) symbols.push_back(py_upper(s));
    }
    std::vector<std::unique_ptr<osan::NewsApi>> apis;      // usable_apis(names)
    for(auto &name : names.empty() ? osan::news_api_names() : names) {
        auto api = make(name);
        if(!api->available().empty()) continue;
        if(api->kind == "market_wide") continue;
        if(names.empty() && name == "google") continue;     // Google News only for what nothing else covered
        apis.push_back(std::move(api));
    }
    std::vector<ApiRec> recs(apis.size());
    std::vector<std::thread> threads;
    for(size_t k = 0; k < apis.size(); k++)
        threads.emplace_back([&, k] {
            osan::NewsApi &api = *apis[k];
            ApiRec &rec = recs[k];
            double t0 = osan::utc_now();
            auto t0m = std::chrono::steady_clock::now();
            (void)t0;
            try {
                osan::ApiResult res = api.fetch(api.kind == "market_wide" ? std::vector<std::string>{} : symbols, 0);
                rec.items = (long)res.items.size();
                rec.errors = res.errors;
                rec.requests = res.requests;
                rec.got = std::move(res.items);
            } catch(const osan::PyError &e) {
                rec.error = e.type == "NotImplementedError" ? std::string(e.what()) : error_text(api, e);
            } catch(const std::exception &e) {
                rec.error = error_text(api, e);
            }
            double s = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0m).count();
            rec.seconds = std::nearbyint(s * 100) / 100;
        });
    for(auto &t : threads) t.join();
    std::vector<J> items;
    for(auto &r : recs) for(auto &i : r.got) items.push_back(i);
    for(size_t k = 0; k < apis.size(); k++) {
        ApiRec &r = recs[k];
        std::string err = r.error;
        if(err.empty() && !r.errors.empty()) err = std::to_string(r.errors.size()) + " partial errors: " + head(r.errors[0].second, 80);
        std::cout << ljust(apis[k]->name, 13) << " " << rjust(std::to_string(r.items), 4) << " items  " << rjust(std::to_string(r.requests), 3)
                  << " requests  " << rjust(fmt("%.2f", r.seconds), 6) << "s  " << err << "\n";
    }
    if(!a.has("--no-store") && !items.empty()) {
        osan::Store store(osan::news_root(data()));
        osan::AddStats st = store.add(items);
        std::cout << "store: " << st.new_items << " new, " << st.merged << " merged, " << st.symbols.size() << " symbols\n" << std::flush;
        try {
            Facts facts(data());
            HotList hot(data(), facts);
            hot.add(J(st.items));
        } catch(const std::exception &e) {
            std::cerr << "hot list not updated: " << e.what() << "\n";
        }
        for(auto &l : logs().drain())          // Python's last-resort log handler: warnings and errors, the message only
            if(text_of(l[0]) == "WARNING" || text_of(l[0]) == "ERROR") std::cerr << text_of(l[1]) << "\n";
    }
    for(auto &s : a.pos) {
        std::string su = py_upper(s);
        std::vector<J> mine;
        for(auto &i : items) {
            const J &syms = get(i, "symbols");
            if(syms.is_array() && std::find(syms.begin(), syms.end(), J(su)) != syms.end()) mine.push_back(i);
        }
        std::cout << "\n" << su << ": " << mine.size() << " items\n";
        std::stable_sort(mine.begin(), mine.end(), [](const J &x, const J &y) { return time_key(x) > time_key(y); });
        if(limit >= 0 && (long)mine.size() > limit) mine.resize((size_t)limit);
        print_items(mine);
    }
    return (!items.empty() || apis.empty()) ? 0 : 2;
}

// ---- show (reader.news_for + summarize) ----
inline std::vector<J> news_for(const std::string &symbol, double days, const std::vector<std::string> *kinds, long limit) {
    std::string path = join(by_symbol_root(data()), osan::safe_symbol(symbol) + ".json");
    J doc;
    if(!try_load(path, doc) || !doc.is_object()) return {};
    J list = get(doc, "items");
    std::string start = osan::iso(osan::utc_now() - days * 86400.0);
    std::vector<J> out;
    if(truthy(list) && list.is_array())
        for(auto &i : list) {
            if(!start.empty() && !(time_key(i) >= start)) continue;
            if(kinds) {
                const J &k = get(i, "kind");
                if(!k.is_string() || std::find(kinds->begin(), kinds->end(), k.get<std::string>()) == kinds->end()) continue;
            }
            out.push_back(i);
        }
    std::stable_sort(out.begin(), out.end(), [](const J &x, const J &y) { return time_key(x) > time_key(y); });
    if(limit > 0 && (long)out.size() > limit) out.resize((size_t)limit);
    return out;
}

inline int cmd_show(const Opts &a) {
    if(a.pos.empty()) throw UsageError("the following arguments are required: symbol");
    if(a.pos.size() > 1) throw UsageError("unrecognized arguments: " + a.pos[1]);
    std::string sym = a.pos[0];
    double days = num_arg(a, "--days", 7);
    long limit = (long)num_arg(a, "--limit", 50, true);
    std::vector<std::string> kinds;
    if(!a.get("--kinds", "").empty()) kinds = split_csv(a.get("--kinds", ""));
    auto items = news_for(sym, days, kinds.empty() ? nullptr : &kinds, limit);
    if(a.has("--json")) { std::cout << dump_indent1(J(items)) << "\n"; return 0; }
    // summarize: tags by count (ties in first-seen order), the APIs sorted
    std::vector<std::pair<std::string, long>> tags;
    std::set<std::string> apis;
    for(auto &i : items) {
        for(auto &t : or_list(get(i, "tags"))) {
            std::string k = text_of(t);
            auto it = std::find_if(tags.begin(), tags.end(), [&](const auto &p) { return p.first == k; });
            if(it == tags.end()) tags.push_back({k, 1}); else it->second++;
        }
        for(auto &x : or_list(get(i, "apis"))) apis.insert(text_of(x));
    }
    std::stable_sort(tags.begin(), tags.end(), [](const auto &x, const auto &y) { return x.second > y.second; });
    std::string tag_text, api_text;
    for(auto &t : tags) tag_text += (tag_text.empty() ? "" : ", ") + t.first + " " + std::to_string(t.second);
    for(auto &x : apis) api_text += (api_text.empty() ? "" : ", ") + x;
    std::cout << py_upper(sym) << ": " << items.size() << " items in " << fmt("%g", days) << " days; tags " << (tag_text.empty() ? "-" : tag_text)
              << "; via " << (api_text.empty() ? "-" : api_text) << "\n";
    print_items(items);
    return 0;
}

// ---- feed (12/02/2026: OCA and OOA read the OSA news database as their first news input) ----
// Read only: the store's day files (store/YYYY-MM-DD/news.jsonl, append only, the last line of an id is the item) are
// read without the store lock, up to their last whole line. The items are written one JSON line each (the store's
// own bytes), oldest first. Without --cursor: every item of the days since --since (or --hours back, 24) whose time
// is at or after it. With --cursor FILE (the reader's own file, never in the OSA tree): only the lines appended since
// the last run (a new item, or a newer version of one); the first run starts at the --since day and skips what the
// older days already hold. The cursor is written after the items are out.
inline int cmd_feed(const Opts &a) {
    if(!a.pos.empty()) throw UsageError("unrecognized arguments: " + a.pos[0]);
    double now = osan::utc_now();
    double since = now - num_arg(a, "--hours", 24) * 3600.0;
    if(!a.get("--since", "").empty()) {
        std::string s = a.get("--since", "");
        auto t = osan::parse_iso(s);
        if(!t) {
            char *end = nullptr;
            double v = std::strtod(s.c_str(), &end);
            if(end && *end == 0 && v > 0) t = v;
        }
        if(!t) throw UsageError("--since: an ISO time (2026-12-02T14:00:00Z) or Unix seconds, not " + s);
        since = *t;
    }
    long limit = (long)num_arg(a, "--limit", 0, true);
    std::set<std::string> symbols, apis, kinds;
    for(auto &s : split_csv(a.get("--symbols", ""))) if(!strip(s).empty()) symbols.insert(osan::py_upper(strip(s)));
    for(auto &s : split_csv(a.get("--apis", ""))) if(!strip(s).empty()) apis.insert(strip(s));
    for(auto &s : split_csv(a.get("--kinds", ""))) if(!strip(s).empty()) kinds.insert(strip(s));
    std::string cursor_path = a.get("--cursor", "");
    std::string root = store_root(data());
    std::string first_day = osan::et_day(since - 86400.0);   // a day early: an item's day is its US Eastern day

    // the cursor: {"version": 1, "files": {day: {"ino": n, "off": n}}}
    osan::ojson cursor = osan::ojson::object();
    bool have_cursor = false;
    if(!cursor_path.empty()) {
        std::ifstream f(cursor_path, std::ios::binary);
        if(f) {
            std::stringstream ss;
            ss << f.rdbuf();
            try { cursor = osan::ojson::parse(ss.str()); have_cursor = cursor.is_object() && cursor.contains("files"); }
            catch(...) { have_cursor = false; }
        }
        if(!have_cursor) cursor = osan::ojson::object();
        if(!cursor.contains("files") || !cursor["files"].is_object()) cursor["files"] = osan::ojson::object();
        cursor["version"] = 1;
    }

    std::vector<std::string> days;
    std::error_code ec;
    for(auto &e : fs::directory_iterator(root, ec)) {
        std::string n = e.path().filename().string();
        if(n.size() == 10 && n[4] == '-' && n[7] == '-' && e.is_directory()) days.push_back(n);
    }
    std::sort(days.begin(), days.end());

    std::map<std::string, std::pair<long long, osan::ojson>> latest;   // id -> (the read order of its last line, the item)
    long long seq = 0;
    osan::ojson next_files = osan::ojson::object();
    for(auto &day : days) {
        std::string path = join(join(root, day), "news.jsonl");
        struct stat st;
        if(::stat(path.c_str(), &st) != 0) continue;
        long long off = 0;
        if(!cursor_path.empty()) {
            const auto &files = cursor["files"];
            if(files.contains(day) && files[day].is_object() &&
               files[day].value("ino", -1LL) == (long long)st.st_ino && files[day].value("off", 0LL) <= (long long)st.st_size)
                off = files[day].value("off", 0LL);
            else if(day < first_day && !files.contains(day))
                off = (long long)st.st_size;      // first sight of an older day: what it holds is not news to this reader
        } else if(day < first_day) {
            continue;
        }
        long long end = off;
        if(off < (long long)st.st_size) {
            std::ifstream f(path, std::ios::binary);
            f.seekg(off);
            std::string line;
            long long pos = off;
            while(std::getline(f, line)) {
                if(f.eof()) break;                   // no new line at the end: the writer is still writing it
                pos += (long long)line.size() + 1;
                end = pos;
                if(line.empty()) continue;
                osan::ojson item;
                try { item = osan::ojson::parse(line); } catch(...) { continue; }
                if(!item.is_object() || !item.contains("id") || !item["id"].is_string()) continue;
                std::string id = item["id"].get<std::string>();
                latest[id] = {seq++, std::move(item)};
            }
        }
        if(!cursor_path.empty()) {
            osan::ojson e = osan::ojson::object();
            e["ino"] = (long long)st.st_ino;
            e["off"] = end;
            next_files[day] = e;
        }
    }

    std::string since_iso = osan::iso(since);
    // the time test: always without a cursor, on a cursor's first run, and when --since / --hours is given
    bool by_time = cursor_path.empty() || !have_cursor || !a.get("--since", "").empty() || !a.get("--hours", "").empty();
    std::vector<const std::pair<long long, osan::ojson> *> ordered;
    for(auto &kv : latest) ordered.push_back(&kv.second);
    std::sort(ordered.begin(), ordered.end(), [](auto *x, auto *y) { return x->first < y->first; });
    std::vector<const osan::ojson *> out;
    for(auto *p : ordered) {
        const osan::ojson &i = p->second;
        std::string t = i.value("time", std::string());
        if(by_time && t < since_iso) continue;
        auto any_in = [&](const char *key, const std::set<std::string> &want, bool upper) {
            if(want.empty()) return true;
            if(!i.contains(key) || !i[key].is_array()) return false;
            for(auto &v : i[key])
                if(v.is_string() && want.count(upper ? osan::py_upper(v.get<std::string>()) : v.get<std::string>())) return true;
            return false;
        };
        if(!any_in("symbols", symbols, true) || !any_in("apis", apis, false)) continue;
        if(!kinds.empty() && !kinds.count(i.value("kind", std::string()))) continue;
        out.push_back(&i);
    }
    std::stable_sort(out.begin(), out.end(), [](const osan::ojson *x, const osan::ojson *y) {
        return x->value("time", std::string()) < y->value("time", std::string());
    });
    if(limit > 0 && (long)out.size() > limit) out.erase(out.begin(), out.end() - limit);   // the newest
    for(auto *i : out) std::cout << osan::dumps_item(*i) << "\n";
    std::cout.flush();
    if(!std::cout) return 1;
    if(!cursor_path.empty()) {
        // days that left the store (archived) drop out of the cursor
        cursor["files"] = next_files;
        cursor["updated"] = osan::iso(now);
        makedirs(fs::path(cursor_path).parent_path().string());
        write_replace(cursor_path, cursor.dump(1) + "\n");
    }
    return 0;
}

// ---- email-rules (12/02/2026, personal: "We should be able to compile the list from my message filters") ----
// Thunderbird's message filters (msgFilterRules.dat of the Gmail account) as rules of the email API: each enabled
// filter that moves mail to a folder of that account gives a rule {name, mailbox, senders} (senders: its "from" /
// "all addresses" values, and "list-id:<value>" for a List-Id test). A filter's subject / body tests are not senders
// and are listed as skipped. Without --apply it prints the rules; with --apply it writes them into
// news/email/api_settings.json: a rule of the same name keeps its own fields (format, kind, publisher, symbols ...)
// and takes the filter's mailbox and senders, a new name is added. Only the filters named by --only (all when none).
inline std::string tb_unescape(const std::string &v) {
    std::string out;
    for(size_t i = 0; i < v.size(); i++) {
        if(v[i] == '\\' && i + 1 < v.size()) { out += v[++i]; continue; }
        out += v[i];
    }
    return out;
}
inline std::string url_unquote(const std::string &v) {
    std::string out;
    for(size_t i = 0; i < v.size(); i++) {
        if(v[i] == '%' && i + 2 < v.size() && std::isxdigit((unsigned char)v[i + 1]) && std::isxdigit((unsigned char)v[i + 2])) {
            out += (char)std::stoi(v.substr(i + 1, 2), nullptr, 16);
            i += 2;
        } else out += v[i];
    }
    return out;
}
inline std::string default_filters_file() {
    // the default Thunderbird profile (profiles.ini) and its Gmail account folder
    std::string ini = join(home(), ".thunderbird/profiles.ini"), text, path, def;
    std::ifstream f(ini);
    std::string line;
    std::string cur;
    bool rel = true;
    while(std::getline(f, line)) {
        if(line.rfind("Path=", 0) == 0) cur = line.substr(5);
        else if(line.rfind("IsRelative=", 0) == 0) rel = line.substr(11) == "1";
        else if(line == "Default=1" && !cur.empty()) def = rel ? join(join(home(), ".thunderbird"), cur) : cur;
        else if(line.rfind("Default=", 0) == 0 && line.size() > 8 && line != "Default=1" && def.empty()) def = line.substr(8);
    }
    if(def.empty()) return "";
    return join(def, "ImapMail/imap.gmail.com/msgFilterRules.dat");
}
inline int cmd_email_rules(const Opts &a) {
    if(!a.pos.empty()) throw UsageError("unrecognized arguments: " + a.pos[0]);
    std::string file = a.get("--filters", "");
    if(file.empty()) file = default_filters_file();
    std::ifstream in(file);
    if(file.empty() || !in) { std::cerr << "ERROR - no Thunderbird filter file (" << (file.empty() ? "no default profile" : file) << "): give --filters FILE\n"; return 1; }
    std::set<std::string> only;
    for(auto &s : split_csv(a.get("--only", ""))) if(!strip(s).empty()) only.insert(strip(s));
    struct Filter { std::string name, enabled, action, value, condition; };
    std::vector<Filter> filters;
    std::string line;
    while(std::getline(in, line)) {
        size_t eq = line.find('=');
        if(eq == std::string::npos || line.size() < eq + 3 || line[eq + 1] != '"' || line.back() != '"') continue;
        std::string k = line.substr(0, eq), v = tb_unescape(line.substr(eq + 2, line.size() - eq - 3));
        if(k == "name") filters.push_back(Filter{v, "", "", "", ""});
        else if(filters.empty()) continue;
        else if(k == "enabled") filters.back().enabled = v;
        else if(k == "action") filters.back().action = v;
        else if(k == "actionValue") filters.back().value = v;
        else if(k == "condition") filters.back().condition = v;
    }
    osan::ojson rules = osan::ojson::array();
    std::vector<std::string> notes;
    static const osan::Regex term(R"(\((\"[^\"]*\"|[^,]+),([^,]+),((?:[^()]|\([^()]*\))*)\))");
    for(auto &f : filters) {
        if(!only.empty() && !only.count(f.name)) continue;
        if(f.enabled != "yes" || f.action != "Move to folder") continue;
        size_t at = f.value.find("@imap.gmail.com/");
        if(at == std::string::npos) { if(!only.empty()) notes.push_back(f.name + ": not a folder of the Gmail account"); continue; }
        std::string mailbox = url_unquote(f.value.substr(at + 16));
        osan::ojson senders = osan::ojson::array();
        std::vector<std::string> skipped;
        for(auto &g : term.finditer(f.condition)) {
            std::string field = g[1], op = g[2], val = g[3];
            if(field.size() > 1 && field.front() == '"') field = field.substr(1, field.size() - 2);
            std::string lf = osan::py_lower(field);
            if(op != "contains" && op != "is") { skipped.push_back(field + " " + op + " " + val); continue; }
            if(lf == "from" || lf == "all addresses" || lf == "sender") senders.push_back(val);
            else if(lf == "list-id") senders.push_back("list-id:" + val);
            else skipped.push_back(field + " " + op + " " + val);
        }
        if(!skipped.empty()) notes.push_back(f.name + ": not senders, skipped: " + [&] { std::string t; for(auto &x : skipped) t += (t.empty() ? "" : "; ") + x; return t; }());
        if(senders.empty()) continue;
        if(f.condition.rfind("AND ", 0) == 0 && senders.size() > 1)
            notes.push_back(f.name + ": its tests are AND in Thunderbird, any one sender here");
        osan::ojson r = osan::ojson::object();
        r["name"] = f.name;
        r["mailbox"] = mailbox;
        r["senders"] = senders;
        rules.push_back(r);
    }
    for(auto &n : notes) std::cerr << "note: " << n << "\n";
    if(!a.has("--apply")) { std::cout << rules.dump(1) << "\n"; return 0; }
    std::string path = osan::news_root(data()) + "/email/api_settings.json";
    osan::ojson doc = osan::ojson::object();
    {
        std::ifstream sf(path);
        if(sf) {
            std::stringstream ss;
            ss << sf.rdbuf();
            try { doc = osan::ojson::parse(ss.str()); } catch(const std::exception &e) { std::cerr << "ERROR - " << path << ": " << e.what() << " (not changed)\n"; return 1; }
        }
    }
    if(!doc.is_object()) doc = osan::ojson::object();
    if(!doc.contains("rules") || !doc["rules"].is_array()) doc["rules"] = osan::ojson::array();
    int added = 0, updated = 0;
    for(auto &r : rules) {
        bool found = false;
        for(auto &old : doc["rules"])
            if(old.is_object() && old.value("name", std::string()) == r["name"].get<std::string>()) {
                old["mailbox"] = r["mailbox"];
                old["senders"] = r["senders"];
                found = true;
                updated++;
            }
        if(!found) { doc["rules"].push_back(r); added++; }
    }
    makedirs(fs::path(path).parent_path().string());
    write_replace(path, doc.dump(2) + "\n");
    std::cout << path << ": " << updated << " rules updated, " << added << " added\n";
    return 0;
}

// ---- status (Store.stats + reader.manager_state) ----
inline J manager_state() {
    std::string root = env("OSA_NEWS_MANAGER_DIR");
    if(root.empty()) root = join(env("OSAvar").empty() ? join(data(), "var") : env("OSAvar"), "osa_news_manager");
    J state;
    if(!try_load(join(root, "state.json"), state) || !state.is_object()) state = J::object();
    auto hb = mtime(join(root, "heartbeat"));
    state["heartbeat_age"] = hb ? J(time_time() - *hb) : J();
    bool running = false;
    std::string lock = join(root, "manager.lock");
    if(exists(lock)) {
        int fd = ::open(lock.c_str(), O_RDWR | O_APPEND | O_CREAT | O_CLOEXEC, 0666);
        if(fd >= 0) {
            if(flock(fd, LOCK_EX | LOCK_NB) != 0) running = true;
            else flock(fd, LOCK_UN);
            ::close(fd);
        }
    }
    state["running"] = running;
    return state;
}

inline int cmd_status(const Opts &a) {
    std::string root = osan::news_root(data());
    J st = osan::Store(root).stats();
    J mgr = manager_state();
    if(a.has("--json")) { std::cout << dump_indent1(J{{"store", st}, {"manager", mgr}}) << "\n"; return 0; }
    const J &lw = get(st, "last_write");
    std::string lws = "-";
    if(truthy(lw)) {
        std::time_t t = (std::time_t)std::floor(fnum(lw));
        std::tm tm{};
        localtime_r(&t, &tm);
        char b[32];
        std::strftime(b, sizeof b, "%m/%d %H:%M:%S", &tm);
        lws = b;
    }
    std::cout << "News database " << root << ": " << repr(st["days"]) << " days (" << repr(st["first_day"]) << " .. " << repr(st["last_day"])
              << "), " << repr(st["today_items"]) << " items today, " << repr(st["symbols"]) << " symbols indexed, last write " << lws << "\n";
    const J &age = get(mgr, "heartbeat_age");
    bool up = truthy(get(mgr, "running")) && !age.is_null() && fnum(age) < 180;
    std::cout << "News manager: " << (up ? "running" : "not running") << (age.is_null() ? "" : " (heartbeat " + fmt("%.0f", fnum(age)) + "s ago)")
              << " - osa_news_manager.sh status for more\n";
    return 0;
}

// ---- apis (framework describe / write_settings) ----
inline std::string settings_file(const std::string &name) { return osan::news_root(data()) + "/" + name + "/api_settings.json"; }

inline int cmd_apis(const Opts &a) {
    std::vector<J> rows;
    for(auto &name : osan::news_api_names()) {
        auto api = make(name);
        if(a.has("--init") && api->implemented) {
            std::string path = settings_file(name);
            if(!exists(path)) {
                makedirs(path.substr(0, path.rfind('/')));
                J tpl = J::object();
                tpl["_about"] = strip(api->title + " (" + api->kind + "). " + osan::news_api_doc(name));
                for(auto it = api->settings.begin(); it != api->settings.end(); ++it) tpl[it.key()] = it.value();
                write_replace(path, dump_indent1(tpl) + "\n", path + ".tmp");
                std::cout << "wrote " << path << "\n";
            }
        }
        std::string why = api->available();
        J r = J::object();
        r["name"] = api->name; r["title"] = api->title; r["implemented"] = api->implemented; r["kind"] = api->kind;
        r["keys"] = J(api->keys); r["available"] = why.empty() ? "yes" : why; r["settings"] = api->settings;
        r["settings_file"] = settings_file(name);
        rows.push_back(r);
    }
    if(a.has("--json")) { std::cout << dump_indent1(J(rows)) << "\n"; return 0; }
    std::cout << ljust("API", 13) << " " << ljust("kind", 12) << " " << ljust("impl", 5) << " " << ljust("keys", 38) << " usable\n";
    for(auto &r : rows) {
        std::string keys = joined(r["keys"], ", ");
        std::cout << ljust(text_of(r["name"]), 13) << " " << ljust(text_of(r["kind"]), 12) << " " << ljust(r["implemented"].get<bool>() ? "yes" : "no", 5)
                  << " " << ljust(keys.empty() ? "-" : keys, 38) << " " << text_of(r["available"]) << "\n";
    }
    return 0;
}

// ---- keys (keys.py status: never a value) ----
struct KeyRow { const char *var, *record; };
inline const std::vector<KeyRow> &key_records() {
    static const std::vector<KeyRow> rows = {
        {"OSA_SEC_USER_AGENT", "news/sec"}, {"APCA_API_KEY_ID", "news/alpaca"}, {"APCA_API_SECRET_KEY", "news/alpaca"},
        {"MASSIVE_API_KEY", "news/massive"}, {"FINNHUB_API_KEY", "news/finnhub"}, {"ALPHAVANTAGE_API_KEY", "news/alphavantage"},
        {"MARKETAUX_API_TOKEN", "news/marketaux"}, {"BENZINGA_API_KEY", "news/benzinga"}, {"POLYGON_API_KEY", "news/polygon"},
        {"TIINGO_API_KEY", "news/tiingo"}, {"FRED_API_KEY", "news/fred"}};
    return rows;
}
inline std::string repo_dir() {
    std::string r = env("OSA_REPO");
    if(!r.empty()) return r;
    char b[4096];
    ssize_t n = readlink("/proc/self/exe", b, sizeof b - 1);
    if(n <= 0) return home() + "/git/osa_prod";
    b[n] = 0;
    return fs::path(b).parent_path().parent_path().parent_path().string();    // <repo>/cpp/bin/osa_news_hot
}
// [script, check, news] with stdin /dev/null: (exit code, stdout, stderr); exit -1 when it could not run, -2 timed out
inline int run_capture(const std::vector<std::string> &argv, std::string &out, std::string &err, int timeout_sec) {
    int po[2], pe[2];
    if(pipe2(po, O_CLOEXEC) != 0) return -1;
    if(pipe2(pe, O_CLOEXEC) != 0) { ::close(po[0]); ::close(po[1]); return -1; }
    pid_t pid = fork();
    if(pid < 0) { ::close(po[0]); ::close(po[1]); ::close(pe[0]); ::close(pe[1]); return -1; }
    if(pid == 0) {
        int dn = ::open("/dev/null", O_RDONLY);
        if(dn >= 0) dup2(dn, 0);
        dup2(po[1], 1);
        dup2(pe[1], 2);
        std::vector<char *> args;
        for(auto &s : argv) args.push_back(const_cast<char *>(s.c_str()));
        args.push_back(nullptr);
        execv(args[0], args.data());
        _exit(127);
    }
    ::close(po[1]);
    ::close(pe[1]);
    auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(timeout_sec);
    bool open_o = true, open_e = true, timed_out = false;
    char buf[8192];
    while(open_o || open_e) {
        long left = (long)std::chrono::duration_cast<std::chrono::milliseconds>(deadline - std::chrono::steady_clock::now()).count();
        if(left <= 0) { timed_out = true; break; }
        struct pollfd fds[2];
        int n = 0;
        if(open_o) fds[n++] = {po[0], POLLIN, 0};
        if(open_e) fds[n++] = {pe[0], POLLIN, 0};
        if(poll(fds, (nfds_t)n, (int)std::min(left, 1000L)) < 0) { if(errno == EINTR) continue; break; }
        for(int k = 0; k < n; k++) {
            if(!(fds[k].revents & (POLLIN | POLLHUP | POLLERR))) continue;
            ssize_t r = ::read(fds[k].fd, buf, sizeof buf);
            bool is_o = fds[k].fd == po[0];
            if(r > 0) (is_o ? out : err).append(buf, (size_t)r);
            else { if(is_o) open_o = false; else open_e = false; }
        }
    }
    if(timed_out) kill(pid, SIGKILL);       // the child this command started
    ::close(po[0]);
    ::close(pe[0]);
    int status = 0;
    waitpid(pid, &status, 0);
    if(timed_out) return -2;
    return WIFEXITED(status) ? WEXITSTATUS(status) : 128 + WTERMSIG(status);
}
inline std::vector<std::string> lines_of(const std::string &s) {
    std::vector<std::string> out;
    std::string cur;
    for(char c : s) { if(c == '\n') { out.push_back(cur); cur.clear(); } else cur += c; }
    if(!cur.empty()) out.push_back(cur);
    return out;
}
// {variable: 'set' | 'missing'} from `drsecrets.sh check news` (names only), or the reason in "_error"
inline std::map<std::string, std::string> store_state() {
    std::map<std::string, std::string> out;
    std::string script = repo_dir() + "/automate/drsecrets.sh";
    if(!exists(script)) { out["_error"] = "no " + script; return out; }
    std::string so, se;
    int rc = run_capture({script, "check", "news"}, so, se, 60);
    if(rc == -1) { out["_error"] = "cannot run " + script; return out; }
    if(rc == -2) { out["_error"] = "Command '['" + script + "', 'check', 'news']' timed out after 60 seconds"; return out; }
    for(auto &line : lines_of(so)) {
        std::vector<std::string> parts;
        std::istringstream ss(line);
        std::string w;
        while(ss >> w) parts.push_back(w);
        if(parts.size() >= 5 && parts[0] == "news") out[parts[1]] = parts.back();
    }
    if(out.empty()) {
        std::string src = !se.empty() ? se : (!so.empty() ? so : "exit " + std::to_string(rc));
        auto ls = lines_of(strip(src));
        out["_error"] = ls.empty() ? "no answer" : ls.back();
    }
    return out;
}
// owner 12/10/2026, no plaintext keys: the old plain dev file ($OSA_NEWS_ENV, default in ~/.config/osa) is never
// read; when it is there, `keys` names it as refused with the migration command (the "dev file" column stays "no")
inline std::string dev_file_present() {
    std::string path = env("OSA_NEWS_ENV");
    if(path.empty()) path = home() + "/.config/osa/news_keys.env";     // plain-key-refusal
    struct stat st;
    return ::lstat(path.c_str(), &st) == 0 ? path : std::string();
}
inline std::set<std::string> dev_file_names() { return {}; }
inline void print_keys() {
    auto store = store_state();
    auto dev = dev_file_names();
    bool bad = store.count("_error") > 0;
    std::cout << ljust("Key", 22) << " " << ljust("record", 18) << " " << ljust("store", 6) << " " << ljust("dev file", 9) << " " << ljust("loaded", 6) << "\n";
    for(auto &r : key_records()) {
        std::string s = bad ? "?" : (store.count(r.var) && store[r.var] == "set" ? "yes" : "no");
        std::cout << ljust(r.var, 22) << " " << ljust(r.record, 18) << " " << ljust(s, 6) << " " << ljust(dev.count(r.var) ? "yes" : "no", 9) << " "
                  << ljust(env(r.var).empty() ? "no" : "yes", 6) << "\n";
    }
    if(bad) std::cout << "(the encrypted store could not be read here: " << store["_error"] << ")\n";
    std::string plain = dev_file_present();
    if(!plain.empty())
        std::cout << "(plaintext key file refused: " << plain << "; move the keys into the encrypted secrets store: "
                     "automate/osa_key_files_migrate.sh --dry-run, then automate/osa_key_files_migrate.sh)\n";
    std::cout << "\n";
}

inline int cmd_keys(const Opts &a) {
    if(a.has("--import") || !a.get("--set", "").empty()) {
        std::cout << "keys --import / --set: osa_prod reads the news keys only; write them with drsecrets.sh where the database's "
                     "master key is (nothing changed)\n";
        return 64;
    }
    print_keys();
    return 0;
}

// ---- check (cli.cmd_check: read-only, nothing stored) ----
inline int cmd_check(const Opts &a) {
    ::setenv("OSA_NEWS_READ_ONLY", "1", 1);   // the email API: EXAMINE only, nothing marked read or moved (12/02/2026)
    print_keys();
    std::vector<std::string> symbols;
    for(auto &s : split_csv(a.get("--symbols", "AAPL"))) { std::string t = strip(s); if(!t.empty()) symbols.push_back(py_upper(t)); }
    std::vector<std::string> names = a.get("--api", "").empty() ? osan::news_api_names() : split_csv(a.get("--api", ""));
    int bad = 0;
    std::cout << ljust("API", 13) << " " << ljust("status", 8) << " " << rjust("items", 5) << " " << rjust("secs", 6) << "  detail\n" << std::flush;
    for(auto &name : names) {
        auto api = make(name);
        std::string why = api->available();
        if(!why.empty()) { std::cout << ljust(name, 13) << " " << ljust("off", 8) << " " << std::string(5, ' ') << " " << std::string(6, ' ') << "  " << why << "\n" << std::flush; continue; }
        auto t0 = std::chrono::steady_clock::now();
        auto secs = [&] { return fmt("%.2f", std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count()); };
        osan::ApiResult res;
        try {
            res = api->fetch(api->kind == "market_wide" ? std::vector<std::string>{} : symbols, 0);
        } catch(const std::exception &e) {
            bad++;
            std::cout << ljust(name, 13) << " " << ljust("FAIL", 8) << " " << std::string(5, ' ') << " " << rjust(secs(), 6) << "  " << head(api->redact_text(e.what()), 120) << "\n" << std::flush;
            continue;
        }
        const J *newest = nullptr;
        for(auto &i : res.items) if(!newest || time_key(i) > time_key(*newest)) newest = &i;
        std::string detail = "no items";
        if(newest) {
            const J &syms = get(*newest, "symbols");
            detail = "newest " + local(get(*newest, "time")) + " " + (syms.is_array() && !syms.empty() ? text_of(syms[0]) : "") + ": " + head(or_text(*newest, "title", ""), 70);
        }
        if(!res.errors.empty()) detail += " (" + std::to_string(res.errors.size()) + " partial errors, first: " + head(res.errors[0].second, 60) + ")";
        std::cout << ljust(name, 13) << " " << ljust("ok", 8) << " " << rjust(std::to_string(res.items.size()), 5) << " " << rjust(secs(), 6) << "  " << detail << "\n" << std::flush;
    }
    return bad ? 1 : 0;
}

// ---- rate / rebuild ----
inline int cmd_rate(const Opts &a) {
    if(a.pos.empty()) throw UsageError("the following arguments are required: headline");
    if(a.pos.size() > 1) throw UsageError("unrecognized arguments: " + a.pos[1]);
    J item = J::object();
    item["title"] = a.pos[0];
    item["summary"] = a.get("--summary", "");
    osan::rate_apply(item);
    std::cout << text_of(item["rating"]) << " (" << text_of(item["rating_rule"]) << ", confidence " << repr(item["rating_conf"]) << ")\n";
    return 0;
}

inline int cmd_rebuild(const Opts &a) {
    if(!a.pos.empty()) throw UsageError("unrecognized arguments: " + a.pos[0]);
    int keep = (int)num_arg(a, "--keep-days", 90, true);
    J out = osan::Store(osan::news_root(data()), keep).rebuild();
    std::cout << "Rebuilt " << repr(out["symbols"]) << " symbol indexes from " << repr(out["items"]) << " items\n";
    return 0;
}

// the command, or -1 when `cmd` is not one of these
inline int main(const std::string &cmd, int argc, char **argv) {
    // tests: OSA_NEWS_FAKE_NOW fixes the hot list's clock too (the store's clock reads it itself)
    if(!env("OSA_NEWS_FAKE_NOW").empty()) fake_clock() = (long long)std::llround(std::atof(env("OSA_NEWS_FAKE_NOW").c_str()) * 1e6);
    try {
        if(cmd == "fetch") return cmd_fetch(parse(argc, argv, 2, {"--no-store"}, {"--api", "--limit"}));
        if(cmd == "show") return cmd_show(parse(argc, argv, 2, {"--json"}, {"--days", "--kinds", "--limit"}));
        if(cmd == "email-rules") return cmd_email_rules(parse(argc, argv, 2, {"--apply"}, {"--filters", "--only"}));
        if(cmd == "feed") return cmd_feed(parse(argc, argv, 2, {}, {"--since", "--hours", "--symbols", "--apis", "--kinds", "--cursor", "--limit"}));
        if(cmd == "status") return cmd_status(parse(argc, argv, 2, {"--json"}, {}));
        if(cmd == "apis") return cmd_apis(parse(argc, argv, 2, {"--init", "--json"}, {}));
        if(cmd == "check") return cmd_check(parse(argc, argv, 2, {}, {"--symbols", "--api"}));
        if(cmd == "rate") return cmd_rate(parse(argc, argv, 2, {}, {"--summary"}));
        if(cmd == "keys") return cmd_keys(parse(argc, argv, 2, {"--import", "--apply"}, {"--set"}));
        if(cmd == "rebuild") return cmd_rebuild(parse(argc, argv, 2, {}, {"--keep-days"}));
    } catch(const UsageError &e) {
        std::cerr << "usage: osa_news.sh " << cmd << " ...\nosa_news " << cmd << ": error: " << e.what() << "\n";
        return 2;
    }
    return -1;
}

}  // namespace ops
}  // namespace nh

#endif
