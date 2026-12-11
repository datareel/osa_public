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

// alpaca_data.h: the trader's Alpaca SIP market data (never a broker call): bars of several symbols in one paged
// request, snapshots (latest trades), the process's pause after a refusal / timeout / network error, the SIP quote
// confirmation of an extreme flatten price, and the news slots' 5 minute volumes. Keys from the environment only
// (APCA_API_KEY_ID / APCA_API_SECRET_KEY: the wrappers load them from the encrypted secrets database), never in a
// URL, an argv, the output or a log.
//
// The C++ production version of python/osa_news/osa_news/bars.py (alpaca_bars_many, alpaca_bars, alpaca_snapshots,
// alpaca_paused, pause_alpaca, iso), broker/trader.py default_sip_quotes and broker/news_slots.py _fetch (its Alpaca
// half; the Yahoo half runs yfinance through the Python child yahoo_child.h). The HTTP client is the SIP
// run's (cpp/osa_fetch/fetch_common.h, libcurl).

#ifndef OSA_TRADER_ALPACA_DATA_H
#define OSA_TRADER_ALPACA_DATA_H

#include <chrono>
#include <regex>

#include "../osa_fetch/fetch_common.h"
#include "corrections.h"
#include "htf.h"
#include "mtf_feed.h"
#include "trader_py.h"
#include "yahoo_child.h"

namespace otr {
namespace alpaca_data {

inline const char *BARS_URL = "https://data.alpaca.markets/v2/stocks/bars";
inline const char *SNAPSHOTS_URL = "https://data.alpaca.markets/v2/stocks/snapshots";
inline const double PAUSE_SEC = 300;

struct BarsError : std::runtime_error { using std::runtime_error::runtime_error; };

inline double mono() { return std::chrono::duration<double>(std::chrono::steady_clock::now().time_since_epoch()).count(); }
struct Pause { double until = 0; std::string why; };
inline Pause &pause_state() { static Pause p; return p; }
inline std::string paused() { return mono() < pause_state().until ? pause_state().why : std::string(); }
inline void pause(const std::string &why) { pause_state().until = mono() + PAUSE_SEC; pause_state().why = why.substr(0, 120); }

inline std::pair<std::string, std::string> keys() {
    std::string k = osafetch::secret("APCA_API_KEY_ID"), s = osafetch::secret("APCA_API_SECRET_KEY");
    if(k.empty() || s.empty()) throw BarsError("no Alpaca keys");
    return {k, s};
}

// items.iso: an aware time as UTC 'YYYY-MM-DDTHH:MM:SSZ'; a naive one is this machine's local time
inline std::string iso_z(const std::string &t) {
    static const std::regex zoned(R"(^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})$)");
    double utc;
    if(std::regex_match(t, zoned)) utc = htf::utc_secs(t);
    else {
        int y = 0, mo = 0, d = 0, h = 0, mi = 0;
        double s = 0;
        std::sscanf(t.c_str(), "%d-%d-%d%*c%d:%d:%lf", &y, &mo, &d, &h, &mi, &s);
        utc = corrections::local_epoch(y, mo, d, h, mi, s);
    }
    std::time_t x = (std::time_t)std::floor(utc);
    std::tm g{};
    gmtime_r(&x, &g);
    char b[32];
    std::strftime(b, sizeof b, "%Y-%m-%dT%H:%M:%SZ", &g);
    return b;
}

inline J get_json(const std::string &url, const std::vector<std::pair<std::string, std::string>> &q, const std::pair<std::string, std::string> &k, double timeout) {
    try {
        std::string body = osafetch::http_get(url + "?" + osafetch::query(q),
                                              {"APCA-API-KEY-ID: " + k.first, "APCA-API-SECRET-KEY: " + k.second, "Accept: application/json"}, timeout,
                                              {k.first, k.second});
        return J::parse(body);
    } catch(const std::exception &e) {
        throw BarsError(osafetch::redact(e.what(), {k.first, k.second}));
    }
}

// alpaca_bars_many: {symbol: [bar dicts t o h l c v n vw]}; a symbol without bars is left out
inline J bars_many(const mtf_feed::BarsQuery &q0, int max_pages = 200) {
    auto k = keys();
    std::string syms;
    for(size_t i = 0; i < q0.symbols.size(); i++) syms += (i ? "," : "") + q0.symbols[i];
    std::vector<std::pair<std::string, std::string>> q = {{"symbols", syms}, {"timeframe", q0.timeframe}, {"start", iso_z(q0.start)}, {"limit", "10000"},
                                                          {"feed", "sip"}, {"adjustment", q0.adjustment.empty() ? std::string("raw") : q0.adjustment}, {"sort", "asc"}};
    if(!q0.end.empty()) q.push_back({"end", iso_z(q0.end)});
    J out = J::object();
    std::string token;
    for(int page = 0; page < max_pages; page++) {
        auto qq = q;
        if(!token.empty()) qq.push_back({"page_token", token});
        J doc = get_json(BARS_URL, qq, k, q0.timeout);
        const J &b = get(doc, "bars");
        if(b.is_object())
            for(auto it = b.begin(); it != b.end(); ++it) {
                if(!out.contains(it.key())) out[it.key()] = J::array();
                if(it.value().is_array()) for(const auto &r : it.value()) out[it.key()].push_back(r);
            }
        const J &nt = get(doc, "next_page_token");
        token = nt.is_string() ? nt.get<std::string>() : "";
        if(token.empty()) return out;
    }
    throw BarsError("more than " + std::to_string(max_pages) + " pages of bars");
}

inline J snapshots(const std::vector<std::string> &symbols, double timeout = 8, const std::string &feed = "sip") {
    auto k = keys();
    std::string syms;
    for(size_t i = 0; i < symbols.size(); i++) syms += (i ? "," : "") + symbols[i];
    J doc = get_json(SNAPSHOTS_URL, {{"symbols", syms}, {"feed", feed}}, k, timeout);
    J out = J::object();
    if(doc.is_object()) for(auto it = doc.begin(); it != doc.end(); ++it) if(it.value().is_object()) out[it.key()] = it.value();
    return out;
}

// trader.default_sip_quotes: {SYMBOL: {price, time}} of the SIP latest trades; {} while paused or on a failure
inline J sip_quotes(const std::vector<std::string> &symbols) {
    try {
        if(!paused().empty()) return J::object();
        J out = J::object();
        J snaps = snapshots(symbols, 5);
        for(auto it = snaps.begin(); it != snaps.end(); ++it) {
            J tr = get(it.value(), "latestTrade");
            if(py_truthy(get(tr, "p")) && py_truthy(get(tr, "t")))
                out[pyjson::py_upper(it.key())] = J{{"price", reg::to_float(tr.at("p"), "p")}, {"time", htf::utc_secs(py_str(tr.at("t")))}};
        }
        return out;
    } catch(const std::exception &e) {
        pause(std::string("flatten SIP quotes: ") + e.what());
        return J::object();
    }
}

// news_slots._fetch (the Alpaca half): ([[ISO UTC time, volume]] 5 minute volumes, source)
inline std::pair<J, std::string> slot_fetch(const std::string &ticker, double start_utc, Opt end_utc, const std::string &yahoo_period) {
    std::string why = paused();
    if(why.empty()) {
        try {
            mtf_feed::BarsQuery q;
            q.symbols = {ticker};
            q.start = mtf_feed::utc_iso(start_utc);
            if(end_utc) q.end = mtf_feed::utc_iso(*end_utc);
            q.timeframe = "5Min";
            q.timeout = 8;
            J got = bars_many(q, 20);
            J rows = get(got, ticker);
            J out = J::array();
            if(rows.is_array())
                for(const auto &b : rows) {
                    double t = htf::utc_secs(py_str(b.at("t")));
                    out.push_back(J::array({secs_iso(t) + "+00:00", py_truthy(get(b, "v")) ? reg::to_float(b.at("v"), "v") : 0.0}));
                }
            if(!out.empty()) return {out, "alpaca_sip"};
            why = "no bars";
        } catch(const BarsError &e) {
            pause(e.what());
            why = std::string(e.what()).substr(0, 60);
        } catch(const std::exception &e) {
            pause("Exception");
            why = "Exception";
        }
    }
    // the Yahoo half (yfinance through the Python child): the 5 minute bars of the period, START <= time < END
    try {
        J rows = yahoo_child::slot(ticker, yahoo_period, mtf_feed::utc_iso(start_utc), end_utc ? mtf_feed::utc_iso(*end_utc) : std::string());
        if(rows.is_array()) return {rows, "yahoo (alpaca: " + why + ")"};
    } catch(const yahoo_child::ChildError &e) {
        why += "; yahoo " + e.type;
    }
    return {J::array(), "none (" + why + ")"};
}

}  // namespace alpaca_data
}  // namespace otr

#endif
