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

// tox_sources.h: the toxicity check's fresh pull in C++, the sources of tox_flags::Checker (Checker.default_sources
// of python/osa_sip/osa_sip/tox_flags.py, which stays the development version and the reference):
//
//   edgar          SecClient + edgar_pull (data.sec.gov submissions, the 6-K / 8-K / 424B texts' flags, docs.json)
//   yahoo_info     yahoo_fundamentals (yfinance .info: the Python child yahoo_child.h, like the C++ news
//                  stack's Yahoo)
//   alpaca_splits  alpaca_splits (Alpaca corporate actions, the market data keys)
//   daily          daily_history (htf_context.fetch's split-adjusted daily bars, cached per day)
//   finnhub, alpaca, yahoo   headline_pull (the C++ news API stack, cpp/osa_managers/news_apis.h)
//
// Every source runs on the Checker's worker threads: the HTTP here is one curl handle a request, the SEC pace is one
// lock for the process, docs.json is changed under its own lock. Keys from the environment only (the wrappers load
// them from the encrypted secrets database), never in a URL, an argv, the output or a log. Tests swap the network
// through Net (canned answers, no network).

#ifndef OSA_TRADER_TOX_SOURCES_H
#define OSA_TRADER_TOX_SOURCES_H

#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <spawn.h>
#include <sys/wait.h>

#include <curl/curl.h>

#include <atomic>
#include <chrono>
#include <cstring>
#include <sstream>
#include <mutex>
#include <thread>

#include "alpaca_data.h"
#include "mtf.h"
#include "mtf_feed.h"
#include "news_apis.h"
#include "tox_flags.h"
#include "trader_py.h"
#include "yahoo_child.h"

namespace otr {
namespace tox_sources {

namespace fs = std::filesystem;

// One GET: the body (all of it, or the first `limit` bytes); throws tox_flags::SourceError
using Http = std::function<std::string(const std::string &url, const std::vector<std::string> &headers, double timeout, long limit)>;

struct Net {
    Http http;                                   // empty: curl
    mtf_feed::BarsMany bars;                     // empty: alpaca_data::bars_many
    osan::HttpFetch news_transport;              // empty: the news stack's curl
    std::function<J(const std::string &ticker)> yahoo_info;   // empty: the Python child
    std::function<double()> now_utc;             // empty: the clock
    bool no_sec_pace = false;                    // tests
};

inline double mono() { return std::chrono::duration<double>(std::chrono::steady_clock::now().time_since_epoch()).count(); }
inline double wall() { return std::chrono::duration<double>(std::chrono::system_clock::now().time_since_epoch()).count(); }

namespace detail {
struct Sink { std::string body; long limit; };
inline size_t on_body(char *p, size_t n, size_t m, void *u) {
    Sink *s = (Sink *)u;
    size_t k = n * m;
    if(s->limit >= 0) {
        size_t room = (size_t)s->limit > s->body.size() ? (size_t)s->limit - s->body.size() : 0;
        s->body.append(p, std::min(room, k));
        if(s->body.size() >= (size_t)s->limit) return 0;   // enough: stop the transfer
        return k;
    }
    s->body.append(p, k);
    if(s->body.size() > 64u * 1024 * 1024) return 0;
    return k;
}
}  // namespace detail

// urllib.request.urlopen + read([limit]): redirects followed, `timeout` per socket wait; limit < 0 asks for gzip
inline std::string curl_http(const std::string &url, const std::vector<std::string> &headers, double timeout, long limit) {
    static std::once_flag once;
    std::call_once(once, [] { curl_global_init(CURL_GLOBAL_DEFAULT); });
    CURL *c = curl_easy_init();
    if(!c) throw tox_flags::SourceError("OSError", "curl init failed");
    detail::Sink sink{std::string(), limit};
    struct curl_slist *h = nullptr;
    for(const auto &x : headers) h = curl_slist_append(h, x.c_str());
    curl_easy_setopt(c, CURLOPT_URL, url.c_str());
    curl_easy_setopt(c, CURLOPT_HTTPHEADER, h);
    curl_easy_setopt(c, CURLOPT_NOSIGNAL, 1L);
    bool secret = false;
    for(const auto &x : headers) if(lower(x.substr(0, x.find(':'))).rfind("apca-", 0) == 0) secret = true;
    curl_easy_setopt(c, CURLOPT_FOLLOWLOCATION, secret ? 0L : 1L);
    curl_easy_setopt(c, CURLOPT_MAXREDIRS, 5L);
    long ms = std::max(1000L, (long)(timeout * 1000));
    curl_easy_setopt(c, CURLOPT_CONNECTTIMEOUT_MS, ms);
    curl_easy_setopt(c, CURLOPT_LOW_SPEED_LIMIT, 1L);
    curl_easy_setopt(c, CURLOPT_LOW_SPEED_TIME, std::max(1L, ms / 1000));
    curl_easy_setopt(c, CURLOPT_TIMEOUT_MS, ms * 4);
    if(limit < 0) curl_easy_setopt(c, CURLOPT_ACCEPT_ENCODING, "gzip");
    curl_easy_setopt(c, CURLOPT_IPRESOLVE, (long)CURL_IPRESOLVE_V4);
    curl_easy_setopt(c, CURLOPT_WRITEFUNCTION, detail::on_body);
    curl_easy_setopt(c, CURLOPT_WRITEDATA, &sink);
    CURLcode rc = curl_easy_perform(c);
    long status = 0;
    curl_easy_getinfo(c, CURLINFO_RESPONSE_CODE, &status);
    curl_slist_free_all(h);
    curl_easy_cleanup(c);
    bool full = limit >= 0 && (long)sink.body.size() >= limit;
    if(rc != CURLE_OK && !(rc == CURLE_WRITE_ERROR && full)) {
        if(rc == CURLE_OPERATION_TIMEDOUT) throw tox_flags::SourceError("TimeoutError", "timed out");
        throw tox_flags::SourceError("URLError", std::string("<urlopen error ") + curl_easy_strerror(rc) + ">");
    }
    if(status >= 400) throw tox_flags::SourceError("HTTPError", "HTTP Error " + std::to_string(status));
    return sink.body;
}

// ---- SecClient ----

class SecClient {
public:
    static constexpr double MIN_GAP = 0.125;
    SecClient(std::string data_dir, Net net, std::string user_agent = "", double timeout = 4.0)
        : data_(std::move(data_dir)), net_(std::move(net)), ua_(std::move(user_agent)), timeout_(timeout) {}

    // apis.get('sec_filings').user_agent(): its settings' user_agent, else the sec feed's, else OSA_SEC_USER_AGENT
    std::string user_agent() {
        std::lock_guard<std::mutex> g(mu_);
        if(ua_.empty()) {
            try {
                auto a = osan::make_api("sec_filings", data_);
                std::string u = py_truthy(get(a->settings, "user_agent")) ? strip(py_str(a->settings.at("user_agent"))) : "";
                if(u.empty()) {
                    auto s = osan::make_api("sec", data_);
                    u = py_truthy(get(s->settings, "user_agent")) ? py_str(s->settings.at("user_agent")) : "";
                    if(u.empty()) { const char *e = std::getenv("OSA_SEC_USER_AGENT"); u = e ? e : ""; }
                    u = strip(u);
                }
                ua_ = u;
            } catch(...) {
                ua_ = "";
            }
        }
        return ua_;
    }

    std::string get_url(const std::string &url, long limit = -1) {
        std::string ua = user_agent();
        if(ua.empty() || ua.find('@') == std::string::npos) throw tox_flags::SourceError("OSError", "no SEC user agent");
        if(!net_.no_sec_pace) {
            std::lock_guard<std::mutex> g(pace_());
            double wait = last_() + MIN_GAP - mono();
            if(wait > 0) std::this_thread::sleep_for(std::chrono::duration<double>(wait));
            last_() = mono();
        }
        Http h = net_.http ? net_.http : Http(curl_http);
        return h(url, {"User-Agent: " + ua}, timeout_, limit);
    }

    std::optional<long long> cik(const std::string &ticker, const std::string &news_root) {
        std::lock_guard<std::mutex> g(mu_);
        if(!ciks_loaded_) {
            ciks_loaded_ = true;
            try {
                J data = pyjson::read_json((news_gate::news_tree(news_root, "sec") / "company_tickers.json").string());
                std::vector<J> rows;
                if(data.is_object()) for(auto it = data.begin(); it != data.end(); ++it) rows.push_back(it.value());
                else if(data.is_array()) for(const auto &r : data) rows.push_back(r);
                std::map<std::string, long long> m;
                for(const auto &r : rows) {
                    std::string t = pyjson::py_upper(py_str(r.at("ticker")));
                    const J &c = r.at("cik_str");
                    long long v = c.is_string() ? std::stoll(strip(c.get<std::string>())) : (long long)fnum(c, "cik");
                    m[t] = v;
                }
                ciks_ = m;
            } catch(...) {
                ciks_.clear();
            }
        }
        std::string t = pyjson::py_upper(ticker);
        auto it = ciks_.find(t);
        if(it != ciks_.end() && it->second) return it->second;
        std::string d = t;
        std::replace(d.begin(), d.end(), '.', '-');
        it = ciks_.find(d);
        if(it != ciks_.end() && it->second) return it->second;
        return std::nullopt;
    }

private:
    std::string data_;
    Net net_;
    std::string ua_;
    double timeout_;
    std::mutex mu_;
    bool ciks_loaded_ = false;
    std::map<std::string, long long> ciks_;
    static std::mutex &pace_() { static std::mutex m; return m; }
    static double &last_() { static double t = 0; return t; }
};

// (recent.get(k) or [''] * len(forms))[i]
inline J col(const J &recent, const char *k, size_t i, size_t n) {
    const J &v = get(recent, k);
    if(!py_truthy(v)) { if(i >= n) throw tox_flags::SourceError("IndexError", "list index out of range"); return J(""); }
    if(!v.is_array() || i >= v.size()) throw tox_flags::SourceError("IndexError", "list index out of range");
    return v[i];
}

inline std::string iso_day(long long d) { return civil_date(d); }

// edgar_pull: {'ok', 'names', 'filings': [{'date', 'form', 'acc', 'items'?, 'flags'?}], 'geo'}; `docs` {key: flags}
// read once each (the caller merges what was added)
inline J edgar_pull(SecClient &sec, const std::string &ticker, const std::string &news_root, long long today, J &docs, double deadline) {
    auto cik = sec.cik(ticker, news_root);
    if(!cik) return J{{"ok", true}, {"names", J::array()}, {"filings", J::array()}, {"note", "not an SEC registrant"}};
    char cb[32];
    std::snprintf(cb, sizeof cb, "%010lld", *cik);
    J data;
    try {
        data = J::parse(news_gate::utf8_replace(sec.get_url(std::string("https://data.sec.gov/submissions/CIK") + cb + ".json")));
    } catch(const J::parse_error &e) {
        throw tox_flags::SourceError("JSONDecodeError", e.what());
    }
    J filings = py_truthy(data) ? get(data, "filings") : J();
    J recent = py_truthy(filings) ? get(filings, "recent") : J();
    if(!py_truthy(recent)) recent = J::object();
    J forms = py_truthy(get(recent, "form")) ? recent.at("form") : J::array();
    J names = J::array();
    names.push_back(py_truthy(get(data, "name")) ? data.at("name") : J(""));
    const J &former = get(data, "formerNames");
    if(py_truthy(former))
        for(const auto &f : former) names.push_back(py_truthy(get(f, "name")) ? f.at("name") : J(""));
    J geo = tox_flags::edgar_geo(data);
    J out = J::array();
    int reads = 0;
    size_t n = forms.size();
    for(size_t i = 0; i < n; i++) {
        std::string form = pyjson::py_upper(py_str(forms[i]));
        auto d = tox_flags::day_of(col(recent, "filingDate", i, n));
        if(!d || today - *d > tox_flags::ANNUAL_LOOKBACK_DAYS) continue;
        J acc = col(recent, "accessionNumber", i, n);
        J rec = J{{"date", iso_day(*d)}, {"form", form}, {"acc", acc}};
        J items = J::array();
        {
            J iv = col(recent, "items", i, n);
            std::string s = py_truthy(iv) ? py_str(iv) : "";
            size_t p = 0;
            for(;;) {
                size_t q = s.find(',', p);
                std::string x = strip(s.substr(p, q == std::string::npos ? std::string::npos : q - p));
                if(!x.empty()) items.push_back(x);
                if(q == std::string::npos) break;
                p = q + 1;
            }
        }
        if(!items.empty()) rec["items"] = items;
        long long window = form.rfind("424B", 0) == 0 ? tox_flags::ATM_DAYS : tox_flags::SHARE_DAYS;
        bool text_form = std::find(tox_flags::TEXT_FORMS().begin(), tox_flags::TEXT_FORMS().end(), form) != tox_flags::TEXT_FORMS().end() ||
                         form.rfind("424B5", 0) == 0 || form.rfind("424B3", 0) == 0;
        if(text_form && today - *d <= window && py_truthy(acc)) {
            std::string a = py_str(acc);
            std::string key = std::to_string(tox_flags::DOC_VERSION) + ":" + a;
            if(!docs.contains(key) && reads < tox_flags::MAX_DOCS && mono() < deadline) {
                std::string doc = py_str(col(recent, "primaryDocument", i, n));
                std::string acc_plain = a;
                acc_plain.erase(std::remove(acc_plain.begin(), acc_plain.end(), '-'), acc_plain.end());
                try {
                    std::string body = sec.get_url("https://www.sec.gov/Archives/edgar/data/" + std::to_string(*cik) + "/" + acc_plain + "/" + doc,
                                                   tox_flags::DOC_BYTES);
                    J fl = J::array();
                    for(auto &f : tox_flags::text_flags(form, tox_flags::plain(body))) fl.push_back(f);
                    docs[key] = fl;
                } catch(const std::exception &) {   // this text is read next pull
                }
                reads++;
            }
            rec["flags"] = docs.contains(key) ? docs.at(key) : J::array();
        }
        out.push_back(rec);
    }
    J nn = J::array();
    for(const auto &x : names) if(py_truthy(x)) nn.push_back(x);
    return J{{"ok", true}, {"names", nn}, {"filings", out}, {"geo", geo}};
}

// ---- alpaca_splits: the last reverse split in ANNUAL_LOOKBACK_DAYS (Alpaca corporate actions) ----

inline const char *ACTIONS_URL = "https://data.alpaca.markets/v1/corporate-actions";

inline std::string pyf(const J &v) { return py_str(v); }    // f"{v}" (None -> 'None')

inline J alpaca_splits_(const Net &net, const std::string &ticker, long long today);

// B._get / B._keys raise BarsError: the note reads "BarsError: ..." as in Python
inline J alpaca_splits(const Net &net, const std::string &ticker, long long today) {
    try {
        return alpaca_splits_(net, ticker, today);
    } catch(const alpaca_data::BarsError &e) {
        throw tox_flags::SourceError("BarsError", e.what());
    }
}

inline J alpaca_splits_(const Net &net, const std::string &ticker, long long today) {
    auto k = alpaca_data::keys();
    std::vector<std::pair<std::string, std::string>> q = {{"symbols", ticker}, {"types", "reverse_split"},
                                                          {"start", civil_date(today - tox_flags::ANNUAL_LOOKBACK_DAYS)}, {"end", civil_date(today)}};
    std::string url = std::string(ACTIONS_URL) + "?" + osafetch::query(q);
    J doc;
    if(net.http) {
        try {
            doc = J::parse(net.http(url, {"APCA-API-KEY-ID: " + k.first, "APCA-API-SECRET-KEY: " + k.second, "Accept: application/json"}, 4, -1));
        } catch(const J::parse_error &e) { throw tox_flags::SourceError("JSONDecodeError", e.what()); }
    } else {
        doc = alpaca_data::get_json(ACTIONS_URL, q, k, 4);
    }
    J ca = py_truthy(doc) ? get(doc, "corporate_actions") : J();
    J rs0 = py_truthy(ca) ? get(ca, "reverse_splits") : J();
    std::vector<J> rs;
    if(py_truthy(rs0)) for(const auto &r : rs0) rs.push_back(r);
    auto exd = [](const J &r) { const J &v = get(r, "ex_date"); return py_truthy(v) ? py_str(v) : std::string(); };
    std::stable_sort(rs.begin(), rs.end(), [&](const J &a, const J &b) { return exd(a) < exd(b); });
    if(rs.empty()) return J{{"ok", true}, {"fund", J::object()}, {"splits", J::array()}};
    const J &last = rs.back();
    J splits = J::array();
    for(const auto &r : rs) splits.push_back(J{{"date", get(r, "ex_date")}, {"factor", pyf(get(r, "new_rate")) + ":" + pyf(get(r, "old_rate"))}});
    return J{{"ok", true}, {"splits", splits},
             {"fund", J{{"Last_Split_Date", news_gate::cp_slice(exd(last), 0, 10)},
                        {"Last_Split_Factor", pyf(get(last, "new_rate")) + ":" + pyf(get(last, "old_rate"))}}}};
}

// ---- daily_history: the split-adjusted daily bars before today (htf_context.fetch, cached per day) ----

inline J daily_history(const Net &net, const std::string &ticker, long long today, const std::string &data_dir) {
    mtf_feed::BarsMany bars = net.bars ? net.bars : mtf_feed::BarsMany([](const mtf_feed::BarsQuery &q) { return alpaca_data::bars_many(q); });
    auto got = mtf_feed::htf_fetch({ticker}, civil_date(today), data_dir, bars);
    auto it = got.find(ticker);
    mtf::TB d = it == got.end() ? mtf::TB() : mtf::from_rows(mtf_feed::alpaca_rows(it->second.first, true));
    if(d.size() == 0) return J{{"ok", false}, {"note", "no daily bars"}, {"daily", J::array()}};
    std::vector<size_t> keep;
    for(size_t i = 0; i < d.size(); i++) if(mtf::day_of(d.t[i]) < today) keep.push_back(i);
    size_t from = keep.size() > 260 ? keep.size() - 260 : 0;
    J rows = J::array();
    for(size_t j = from; j < keep.size(); j++) {
        size_t i = keep[j];
        rows.push_back(J::array({civil_date(mtf::day_of(d.t[i])), py_round(d.h[i], 6), py_round(d.l[i], 6), py_round(d.c[i], 6)}));
    }
    return J{{"ok", true}, {"daily", rows}};
}

// ---- headline_pull: one API of the news stack ----

inline std::string utc_iso_s(double t) {
    std::time_t x = (std::time_t)std::floor(t);
    std::tm g{};
    gmtime_r(&x, &g);
    char b[40];
    std::strftime(b, sizeof b, "%Y-%m-%dT%H:%M:%S+00:00", &g);
    return b;
}

inline J headline_pull(const Net &net, const std::string &name, const std::string &ticker, const std::string &data_dir) {
    auto api = osan::make_api(name, data_dir, net.news_transport);
    std::string why = api->available();
    if(!why.empty()) return J{{"ok", false}, {"note", why}, {"headlines", J::array()}};
    api->settings["timeout_sec"] = 4;
    double now = net.now_utc ? net.now_utc() : wall();
    osan::ApiResult res;
    try {
        res = api->fetch({ticker}, now - tox_flags::ATM_DAYS * 86400.0);
    } catch(const std::exception &e) {
        throw tox_flags::SourceError(osan::py_error_type(e), api->redact_text(e.what()));
    }
    if(!res.errors.empty() && res.items.empty())
        return J{{"ok", false}, {"note", news_gate::cp_slice(res.errors.back().second, 0, 120)}, {"headlines", J::array()}};
    J hl = J::array();
    for(const auto &i : res.items) {
        std::string t = py_truthy(get(i, "time")) ? py_str(i.at("time")) : "";
        const J &sy = get(i, "symbols");
        hl.push_back(J{{"date", news_gate::cp_slice(t, 0, 10)}, {"time", t},
                       {"title", py_truthy(get(i, "title")) ? i.at("title") : J("")},
                       {"symbols_n", py_truthy(sy) ? (long long)sy.size() : 0LL}, {"source", name}});
    }
    return J{{"ok", true}, {"headlines", hl}};
}

// ---- yahoo_fundamentals: a Python child (yfinance), yahoo_child.h ----

inline J yahoo_info(const std::string &ticker) {
    try {
        return yahoo_child::run({"yahoo_info", ticker}, 30);
    } catch(const yahoo_child::ChildError &e) {
        throw tox_flags::SourceError(e.type, e.what());
    }
}

// ---- Checker.default_sources ----

// The edgar source's state: the SEC client and docs.json ({DOC_VERSION:accession: flags}, kept for good)
struct State {
    std::unique_ptr<SecClient> sec;
    std::mutex docs_mu;
    std::string docs_file;
    J docs;
    bool loaded = false;
    J &load() {
        if(!loaded) {
            try { docs = pyjson::read_json(docs_file); } catch(...) { docs = J::object(); }
            if(!docs.is_object()) docs = J::object();
            loaded = true;
        }
        return docs;
    }
    void save() {
        try {
            fs::create_directories(fs::path(docs_file).parent_path());
            std::ostringstream id;
            id << std::this_thread::get_id();
            std::string tmp = docs_file.substr(0, docs_file.size() - 5) + "." + std::to_string(::getpid()) + "." + id.str() + ".tmp";
            {
                std::ofstream f(tmp, std::ios::binary | std::ios::trunc);
                f << dumps_compact(docs);
            }
            fs::rename(tmp, docs_file);
        } catch(...) {
        }
    }
};

// {name: source} in Python's order: edgar, yahoo_info, alpaca_splits, daily, then the headline APIs
inline std::vector<std::pair<std::string, tox_flags::Source>> default_sources(const std::string &news_root, const std::string &data_dir, Net net = Net()) {
    auto st = std::make_shared<State>();
    st->sec = std::make_unique<SecClient>(data_dir, net);
    st->docs_file = (news_gate::news_tree(news_root, "tox_flags") / "docs.json").string();
    std::vector<std::pair<std::string, tox_flags::Source>> out;
    out.push_back({"edgar", [st, news_root](const std::string &t, long long today) {
        J docs;
        {
            std::lock_guard<std::mutex> g(st->docs_mu);
            docs = st->load();
        }
        J before = docs;
        // Python changes the process's docs in place: texts read before a failure are kept (saved by the next pull)
        auto merge = [&](bool save) {
            std::lock_guard<std::mutex> g(st->docs_mu);
            J &d = st->load();
            for(auto it = docs.begin(); it != docs.end(); ++it) if(!before.contains(it.key())) d[it.key()] = it.value();
            if(save) st->save();
        };
        J res;
        try {
            res = edgar_pull(*st->sec, t, news_root, today, docs, mono() + 10);
        } catch(...) {
            merge(false);
            throw;
        }
        merge(true);
        return res;
    }});
    out.push_back({"yahoo_info", [net](const std::string &t, long long) { return net.yahoo_info ? net.yahoo_info(t) : yahoo_info(t); }});
    out.push_back({"alpaca_splits", [net](const std::string &t, long long today) { return alpaca_splits(net, t, today); }});
    std::string parent = fs::path(news_root).parent_path().string();
    out.push_back({"daily", [net, parent](const std::string &t, long long today) { return daily_history(net, t, today, parent); }});
    for(const char *name : {"finnhub", "alpaca", "yahoo"}) {
        std::string n = name;
        out.push_back({n, [net, n, data_dir](const std::string &t, long long) { return headline_pull(net, n, t, data_dir); }});
    }
    return out;
}

}  // namespace tox_sources
}  // namespace otr

#endif
