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

// night.h: the overnight news trader in C++ (python/osa_sip/osa_sip/broker/night.py NightTrader, which stays the
// development version and the reference): Webull's overnight session, 20:00-04:00 US Eastern on the nights from
// Sunday to Thursday (support_trading_session NIGHT: LIMIT orders, whole shares, time in force DAY). Paper only unless
// live_night_refusal() is '' (off by default). Off unless news_overnight is set.
//
// One night pass: sync the night ledger (trading/<api>/<mode>/night/<evening>.jsonl), fresh quotes only (the broker's
// quote_details with their trade times, then Alpaca's overnight feed), the quote-watched stop and the take-profit limit,
// the night flatten from news_night_flatten (and a carried position in the morning), and entries from the news hot
// list's up items until news_night_last_entry. See night.py's header for every rule. Every read of the news database
// fails open: bad or missing news data means no news, never a crash.

#ifndef OSA_TRADER_NIGHT_H
#define OSA_TRADER_NIGHT_H

#include "alpaca_data.h"
#include "carry.h"
#include "fillcheck.h"
#include "trader.h"
#include "live_switch.h"

namespace otr {
namespace night {

namespace fs = std::filesystem;
using trader::Trader;

inline const std::vector<std::string> MODES = {"paper", "dry_run", "live"};
inline const int INELIGIBLE_DAYS = 14;
inline const char *NOT_OVERNIGHT = "not tradable overnight (the broker): left for the 4:00 pre-market";
inline const int NIGHT_FUEL_STALE_MIN = 15;

// _iso_epoch: epoch seconds of an ISO time (nanoseconds and Z allowed), else none
inline Opt iso_epoch(const J &v) {
    if(!py_truthy(v)) return std::nullopt;
    try {
        std::string text = py_str(v);
        size_t z = text.find('Z');
        if(z != std::string::npos) text.replace(z, 1, "+00:00");
        size_t dot = text.find('.');
        if(dot != std::string::npos) {
            size_t n = 0;
            while(dot + 1 + n < text.size() && std::isdigit((unsigned char)text[dot + 1 + n])) n++;
            text = text.substr(0, dot + 1) + text.substr(dot + 1, std::min<size_t>(n, 6)) + text.substr(dot + 1 + n);
        }
        static const std::regex zoned(R"(([+-]\d{2}:?\d{2})$)");
        if(std::regex_search(text, zoned)) return htf::utc_secs(text);
        return flatten_price::et_to_utc(entry_discipline::naive_et(text));     // naive: this machine's local time (ET)
    } catch(const std::exception &) {
        return std::nullopt;
    }
}

// _iso_utc: an aware time (a naive one is UTC), none when it can't be read
inline Opt iso_utc(const J &v) {
    try {
        if(v.is_null()) return std::nullopt;
        std::string text = py_str(v);
        size_t z = text.find('Z');
        if(z != std::string::npos) text.replace(z, 1, "+00:00");
        static const std::regex zoned(R"(([+-]\d{2}:?\d{2})$)");
        if(std::regex_search(text, zoned)) return htf::utc_secs(text);
        long long us;
        if(!human::from_iso(text, us, true)) return std::nullopt;
        return double(us) / 1e6;
    } catch(const std::exception &) {
        return std::nullopt;
    }
}

inline int hhmm_min(const std::string &t) { return std::stoi(t.substr(0, t.find(':'))) * 60 + std::stoi(t.substr(t.find(':') + 1)); }

// json.dumps(doc, indent=1[, sort_keys=True])
inline std::string dumps_indent(const J &doc, bool sort_keys) {
    std::string o;
    reg::dump_value(o, doc, 0, sort_keys);
    return o;
}

inline void write_atomic(const fs::path &path, const std::string &text) {
    fs::path tmp = path;
    tmp.replace_extension("." + std::to_string(::getpid()) + ".tmp");
    { std::ofstream f(tmp, std::ios::binary | std::ios::trunc); f << text; }
    fs::rename(tmp, path);
}

// night_list.session_day: the trading day the night leads into (the morning after the evening; Sunday night -> Monday)
inline std::string session_day(const std::string &now) {
    long long d = mtf::day_of(entry_discipline::naive_et(night_hours::evening_of(now) + "T12:00:00")) + 1;
    while(((d % 7 + 7 + 3) % 7) >= 5) d++;
    return civil_date(d);
}

class NightTrader : public Trader {
public:
    std::vector<std::string> holidays;
    std::string evening, night_dir;
    std::map<std::string, std::pair<std::string, Opt>> quote_source;                 // ticker -> (source, age)
    std::map<std::string, std::tuple<double, std::string, Opt>> stale;               // ticker -> (price, source, age)

    NightTrader(const std::string &mode_, const J &settings_, const settings::TradePaths &paths_, broker::Broker &broker_,
                const std::string &plan_file_, trader::Io io_, std::vector<std::string> holidays_ = {}, kill::KillSwitch *kill_ = nullptr,
                double throttle_ = 0)
        : Trader(mode_, settings_, paths_, broker_, plan_file_, std::move(io_), kill_, throttle_), holidays(std::move(holidays_)) {
        evening = night_hours::evening_of(now);
        day = evening;                                   // client order ids carry the evening's date
        ledger = ledger::Writer(paths.night_ledger_file(mode, evening), io.clock);
        night_dir = paths.night_dir(mode);
    }

    double now_epoch() const { return flatten_price::et_to_utc(entry_discipline::naive_et(now)); }
    std::string now_secs() const { return now.substr(0, 19); }

    // ---- the pass ----
    std::string night_cycle() {
        if(std::find(MODES.begin(), MODES.end(), mode) == MODES.end()) return "night: overnight trading is not for " + mode;
        if(mode == "live") {
            std::string why = settings::live_night_refusal(settings, live_switch::level(paths.root(), py_str(attr_or(settings, "api", J("webull"))), "live"));
            if(!why.empty()) return "night: refused in live (" + why + ")";
        }
        if(!st("news_overnight")) return "night: off (news_overnight)";
        std::string reset = news_kill.auto_reset(now);
        if(!reset.empty()) append("news_kill_reset", J{{"reason", reset}, {"book", "news"}});
        bool night = night_hours::in_night(now, holidays);
        ledger::DayState s0 = state();
        if(!night && s0.held().empty() && s0.open_orders().empty()) return "night: outside the overnight session, nothing held or working";
        infra_seen = false;
        try {
            return night_pass(night);
        } catch(const broker::BrokerError &e) {
            if(e.error_class() == broker::RATE) {
                rate_limited(e, "", "night");
                return std::string("night: broker busy (rate limited): ") + e.what();
            }
            append("error", J{{"message", e.what()}, {"status", e.status}, {"code", e.code}, {"error_class", e.error_class()}, {"source", "night"}});
            if(e.error_class() == broker::AUTH && !news_kill.tripped()) trip_news(std::string("authentication failed: ") + e.what(), risk::AUTH);
            return std::string("night: broker error: ") + e.what();
        }
    }

    // the order session now: NIGHT overnight, ALL in the pre-market (a carried position), else CORE
    std::string session() const {
        if(night_hours::in_night(now, holidays)) return "NIGHT";
        return phase == "regular" ? "CORE" : "ALL";
    }

    std::string night_pass(bool night) {
        ledger::DayState s0 = state();
        if(night && s0.start_cash.is_null()) append("start_of_day", J{{"settled_cash", settled_cash()}, {"night", true}});
        sync();
        ledger::DayState s1 = state();
        int t = std::stoi(now.substr(11, 2)) * 60 + std::stoi(now.substr(14, 2));
        bool flattening = !night || (hhmm_min(ss("news_night_flatten")) <= t && t < 240);
        bool entries_open = night && !flattening && (t >= 1200 || t < hhmm_min(ss("news_night_last_entry")));
        std::vector<J> hot = entries_open ? hot_items() : std::vector<J>{};
        std::set<std::string> tk;
        for(auto &p : s1.held()) tk.insert(p.first);
        for(const J *o : s1.open_orders()) tk.insert(py_str(o->at("ticker")));
        for(auto &e : hot) tk.insert(py_str(e.at("symbol")));
        std::vector<std::string> tickers(tk.begin(), tk.end());
        J px_now = quotes(tickers, night);
        for(auto &p : s1.held()) {
            const std::string &k = p.first;
            if(py_truthy(get(px_now, k))) {
                auto qs = quote_source.count(k) ? quote_source[k] : std::make_pair(std::string(), Opt());
                append("night_quote", J{{"ticker", k}, {"price", px_now.at(k)}, {"round", p.second->rounds}, {"source", qs.first},
                                        {"age_s", qs.second ? J((long long)py_round_int(*qs.second)) : J()}});
            } else if(stale.count(k)) {
                auto &sv = stale[k];
                append("night_quote_stale", J{{"ticker", k}, {"price", std::get<0>(sv)}, {"source", std::get<1>(sv)},
                                              {"age_s", std::get<2>(sv) ? J((long long)py_round_int(*std::get<2>(sv))) : J()}});
            }
        }
        prices = px_now;
        auto book = news_book::tickers(ledger.records);
        double loss = news_book::pnl(s1, px_now, book, true);
        double max_loss = sf("news_night_max_loss");
        if(loss <= -std::fabs(max_loss) && !news_kill.tripped()) {
            char b[160];
            std::snprintf(b, sizeof b, "night loss %.2f reached the %.2f limit", loss, max_loss);
            trip_news(b, risk::DAILY_LOSS);
            append("night_flatten", J{{"reason", "night loss limit"}});
            flattening = true;
        }
        std::string note;
        if(flattening) {                                 // the flatten sells even on a stale price (it must be out)
            J all = J::object();
            for(auto &kv : stale) all[kv.first] = std::get<0>(kv.second);
            for(auto it = px_now.begin(); it != px_now.end(); ++it) all[it.key()] = it.value();
            note = flatten_night(all);
        } else {
            expire_entries();
            manage(px_now);
            auto done = enter_night(hot, px_now);
            for(size_t i = 0; i < done.size(); i++) note += (i ? "; " : "") + done[i];
            if(note.empty()) note = entries_open ? "no new entries" : "after the last night entry time";
        }
        ledger::DayState s2 = state();
        if(!infra_seen) append("cycle_ok", J{{"night", true}});
        char b[64];
        std::snprintf(b, sizeof b, "%.2f", s2.day_pnl(px_now));
        return "night (" + session() + "): " + note + "; holding " + std::to_string(s2.held().size()) + ", open orders " +
               std::to_string(s2.open_orders().size()) + ", night P&L " + b;
    }

    // ---- prices ----
    J quotes(const std::vector<std::string> &tickers, bool night = true) {
        quote_source.clear();
        stale.clear();
        J out = J::object();
        if(tickers.empty()) return out;
        double max_age = fnum(attr_or(settings, "night_quote_max_age_min", J(15.0)), "age") * 60;
        double nowe = now_epoch();
        J details = broker_quotes(tickers);
        std::string api = py_str(attr(settings, "api"));
        for(auto it = details.begin(); it != details.end(); ++it) {
            const J &d = it.value();
            Opt age;
            if(!get(d, "time").is_null()) age = std::max(0.0, nowe - reg::to_float(d.at("time"), "time"));
            if(!night || !py_truthy(get(d, "timed")) || (age && *age <= max_age)) {
                out[it.key()] = d.at("price");
                quote_source[it.key()] = {api, age};
            } else {
                stale[it.key()] = {fnum(d.at("price"), "p"), api, age};
            }
        }
        std::vector<std::string> missing;
        for(auto &t : tickers) if(!out.contains(t)) missing.push_back(t);
        std::string feed = py_truthy(attr_or(settings, "night_quote_feed", J(""))) ? py_str(attr(settings, "night_quote_feed")) : "";
        if(night && !missing.empty() && !feed.empty()) {
            for(auto &kv : alpaca_night(missing, feed)) {
                const std::string &t = kv.first;
                double price = kv.second.first;
                Opt age = kv.second.second;
                if(age && *age <= max_age) {
                    out[t] = price;
                    quote_source[t] = {"alpaca_" + feed, age};
                    stale.erase(t);
                } else if(!stale.count(t) || (age && (!std::get<2>(stale[t]) || *age < *std::get<2>(stale[t])))) {
                    stale[t] = {price, "alpaca_" + feed, age};
                }
            }
        }
        return out;
    }

    // {ticker: {price, time, timed}} from the broker (time none when it gives prices only)
    J broker_quotes(const std::vector<std::string> &tickers) {
        J out = J::object();
        J list = J::array();
        for(auto &t : tickers) list.push_back(t);
        try {
            if(has("quote_details")) {
                J r = b.call("quote_details", J{{"symbols", list}});
                if(r.is_object())
                    for(auto it = r.begin(); it != r.end(); ++it) {
                        const J &d = it.value();
                        if(py_truthy(get(d, "price")) && reg::to_float(d.at("price"), "p") > 0)
                            out[it.key()] = J{{"price", reg::to_float(d.at("price"), "p")}, {"time", get(d, "time")}, {"timed", true}};
                    }
                return out;
            }
            if(has("quotes")) {
                J r = b.call("quotes", J{{"symbols", list}});
                if(r.is_object())
                    for(auto it = r.begin(); it != r.end(); ++it)
                        if(py_truthy(it.value()) && reg::to_float(it.value(), "p") > 0)
                            out[it.key()] = J{{"price", reg::to_float(it.value(), "p")}, {"time", nullptr}, {"timed", false}};
            }
        } catch(const broker::BrokerError &) {
            return J::object();
        }
        return out;
    }

    // Alpaca's overnight feed: the latest trade, else the bid / ask midpoint when the quote is newer than the trade and
    // its spread is under 2 %; {} when Alpaca can't answer
    std::map<std::string, std::pair<double, Opt>> alpaca_night(const std::vector<std::string> &tickers, const std::string &feed) {
        std::map<std::string, std::pair<double, Opt>> out;
        J snaps;
        try {
            if(!alpaca_data::paused().empty()) return out;
            snaps = alpaca_data::snapshots(tickers, 10, feed);
        } catch(const std::exception &) {
            return out;
        }
        double nowe = now_epoch();
        for(auto it = snaps.begin(); it != snaps.end(); ++it) {
            const J &q = it.value();
            J trade = get(q, "latestTrade"), quote = get(q, "latestQuote");
            Opt trade_t = iso_epoch(get(trade, "t")), quote_t = iso_epoch(get(quote, "t"));
            J price = get(trade, "p");
            Opt when = trade_t;
            J bid = get(quote, "bp"), ask = get(quote, "ap");
            if(py_truthy(bid) && py_truthy(ask)) {
                double bv = fnum(bid, "b"), av = fnum(ask, "a");
                if(0 < bv && bv <= av && quote_t && (!trade_t || *quote_t > *trade_t) && (av - bv) / av < 0.02) {
                    price = (bv + av) / 2;
                    when = quote_t;
                }
            }
            if(py_truthy(price)) out[it.key()] = {fnum(price, "p"), when ? Opt(std::max(0.0, nowe - *when)) : Opt()};
        }
        return out;
    }

    // ---- the news database (fail open: bad data = no news) ----
    std::vector<J> hot_items() {
        std::vector<J> out;
        try {
            J doc = pyjson::read_json((fs::path(news_root()) / "hot" / "hot_list.json").string());
            double nowu = now_epoch();
            double since = nowu - fnum(attr(settings, "news_night_max_age_min"), "age") * 60;
            std::set<std::string> seen;
            J items = doc.is_object() ? (py_truthy(get(doc, "items")) ? doc.at("items") : J::array()) : J();
            if(!doc.is_object()) throw RuleError("AttributeError");
            for(const auto &e : items) {
                if(!e.is_object()) continue;
                std::string sym = pyjson::py_upper(py_truthy(get(e, "symbol")) ? py_str(e.at("symbol")) : "");
                std::string rating = py_truthy(get(e, "rating_after")) ? py_str(e.at("rating_after")) : py_truthy(get(e, "rating")) ? py_str(e.at("rating")) : "";
                Opt pub = iso_utc(get(e, "published")), fresh = iso_utc(get(e, "fresh_at"));
                if(fresh && pub && *pub < *fresh && *fresh <= nowu) pub = fresh;
                if(sym.empty() || seen.count(sym) || (rating != "explode" && rating != "up_lot") || !pub || *pub < since) continue;
                if(!subject(sym, get(e, "id"))) continue;
                seen.insert(sym);
                J x = e;
                x["symbol"] = sym;
                x["night_rating"] = rating;
                out.push_back(x);
            }
            return out;
        } catch(const std::exception &) {
            return {};
        }
    }

    bool subject(const std::string &symbol, const J &item_id) {
        try {
            std::string name;
            for(char c : symbol) name += ((c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '.' || c == '-' || c == '^') ? c : '_';
            J doc = pyjson::read_json((news_gate::news_tree(news_root(), "by_symbol") / (name + ".json")).string());
            const J &items = get(doc, "items");
            if(py_truthy(items))
                for(const auto &i : items)
                    if(i.is_object() && py_eq(get(i, "id"), item_id)) {
                        const J &subs = get(i, "subjects");
                        if(!subs.is_array()) return false;
                        for(const auto &x : subs) if(x == J(symbol)) return true;
                        return false;
                    }
        } catch(const std::exception &) {
        }
        return false;
    }

    J tox_rows() {
        fs::path reports = fs::path(paths.data_dir) / "screeners" / "sip" / "reports";
        std::vector<std::string> files = {(fs::path(var_paths::sip_night(paths.data_dir)) / "sip_daytrade_top10_night_full.csv").string()};
        for(const char *p : {"post", "regular", "pre"}) files.push_back(full_path((reports / (std::string("sip_daytrade_top10_") + p + ".csv")).string()));
        files.push_back(full_path((reports / "sip_candidates.csv").string()));
        return toxicity::lookup(files);
    }

    std::string tox_reason(const std::string &ticker, const J &item, double last, const J &listed) {
        if(!st("toxicity_day_only")) return "";
        J row = py_truthy(get(listed, ticker)) ? listed.at(ticker) : J::object();
        row["Price"] = last;
        auto sc = toxicity::score(row, py_truthy(get(item, "title")) ? py_str(item.at("title")) : "", mtf::day_of(mtf_feed::wall_et()()));   // toxicity.score's today: date.today()
        if(toxicity::day_only(settings, J(sc.first))) {
            std::string w;
            for(size_t i = 0; i < sc.second.size(); i++) w += (i ? ", " : "") + sc.second[i];
            std::string out = "toxicity " + std::to_string(sc.first) + " (day trade only: " + w + ")";
            if(tox_info()) {
                std::string w2;
                for(size_t i = 0; i < sc.second.size(); i++) w2 += (i ? "; " : "") + sc.second[i];
                tox_shadow(ticker, out, J{{"toxicity", sc.first}, {"toxicity_reasons", w2}, {"hard_flags", J::array({"toxicity " + std::to_string(sc.first)})}},
                           J("night"));
                return "";
            }
            return out;
        }
        return "";
    }

    std::string night_gate_reason(const std::string &ticker) {
        try { return news_gate_of().reason(J(ticker), "long", J()); } catch(const std::exception &) { return ""; }
    }

    // ---- eligibility ----
    fs::path ineligible_file() const { return fs::path(night_dir) / "ineligible.json"; }

    J ineligible() {
        try {
            J doc = pyjson::read_json(ineligible_file().string());
            if(!doc.is_object()) throw RuleError("AttributeError");
            double cut = entry_discipline::naive_et(now_secs()) - INELIGIBLE_DAYS * 86400.0;
            std::string cutoff = secs_iso(cut).substr(0, 19);
            J out = J::object();
            for(auto it = doc.begin(); it != doc.end(); ++it)
                if(it.value().is_object() && py_str(it.value().contains("time") ? it.value().at("time") : J("")) >= cutoff) out[it.key()] = it.value();
            return out;
        } catch(const std::exception &) {
            return J::object();
        }
    }

    void learn_ineligible(const std::string &ticker, const std::string &why) {
        J doc = ineligible();
        doc[ticker] = J{{"time", now_secs()}, {"why", news_gate::cp_slice(why, 0, 200)}};
        try {
            fs::create_directories(night_dir);
            write_atomic(ineligible_file(), dumps_indent(doc, false));
        } catch(const std::exception &) {
        }
    }

    fs::path overnight_file() const { return fs::path(night_dir) / ("overnight_" + evening + ".json"); }

    J overnight(const std::vector<std::string> &tickers) {
        J known = J::object();
        try {
            J k = pyjson::read_json(overnight_file().string());
            if(k.is_object()) for(auto it = k.begin(); it != k.end(); ++it) if(it.value().is_boolean()) known[it.key()] = it.value();
        } catch(const std::exception &) {
            known = J::object();
        }
        std::set<std::string> ask;
        for(auto &t : tickers) if(!known.contains(t)) ask.insert(t);
        if(!ask.empty() && has("overnight_supported")) {
            J got = J::object();
            try {
                J list = J::array();
                for(auto &t : ask) list.push_back(t);
                J r = b.call("overnight_supported", J{{"symbols", list}});
                if(r.is_object()) for(auto it = r.begin(); it != r.end(); ++it) if(it.value().is_boolean()) got[pyjson::py_upper(it.key())] = it.value();
            } catch(const std::exception &) {
                got = J::object();
            }
            if(!got.empty()) {
                for(auto it = got.begin(); it != got.end(); ++it) known[it.key()] = it.value();
                save_overnight(known);
            }
        }
        J out = J::object();
        for(auto &t : tickers) if(known.contains(t)) out[t] = known.at(t);
        return out;
    }

    void save_overnight(const J &doc) {
        try {
            fs::create_directories(night_dir);
            write_atomic(overnight_file(), dumps_indent(doc, true));
        } catch(const std::exception &) {
        }
        prune_overnight();
    }

    void prune_overnight() {
        long long ev = mtf::day_of(entry_discipline::naive_et(evening + "T12:00:00"));
        std::string oldest = "overnight_" + civil_date(ev - INELIGIBLE_DAYS) + ".json";
        static const std::regex name_rx(R"(^overnight_\d\d\d\d-\d\d-\d\d\.json$)");
        try {
            std::error_code ec;
            if(!fs::is_directory(night_dir, ec)) return;
            for(const auto &e : fs::directory_iterator(night_dir)) {
                std::string n = e.path().filename().string();
                if(std::regex_match(n, name_rx) && n < oldest) fs::remove(e.path());
            }
        } catch(const std::exception &) {
        }
    }

    void forget_ineligible(const std::vector<std::string> &tickers) {
        J doc = ineligible();
        bool gone = false;
        for(auto &t : tickers) if(doc.contains(t)) { doc.erase(t); gone = true; }
        if(!gone) return;
        try { write_atomic(ineligible_file(), dumps_indent(doc, false)); } catch(const std::exception &) {}
    }

    std::optional<std::set<std::string>> allowed() {
        std::string text;
        if(!csv::read_text((fs::path(night_dir) / "eligible.txt").string(), text)) return std::nullopt;
        std::set<std::string> out;
        std::stringstream ss(text);
        std::string w;
        while(ss >> w) if(!w.empty() && w[0] != '#') out.insert(pyjson::py_upper(w));
        return out;
    }

    // ---- entries ----
    // tonight's overnight list (its internal copy): the picks by ticker, every cell as text
    std::optional<std::map<std::string, std::map<std::string, std::string>>> night_confirmed() {
        std::map<std::string, std::map<std::string, std::string>> out;
        std::string text;
        if(!csv::read_text((fs::path(var_paths::sip_night(paths.data_dir)) / "sip_daytrade_top10_night_full.csv").string(), text)) return out;
        auto rows = fillcheck::csv_rows(text);
        if(rows.empty()) return out;
        std::string day = session_day(now);
        for(size_t r = 1; r < rows.size(); r++) {
            std::map<std::string, std::string> row;
            for(size_t c = 0; c < rows[0].size(); c++) row[rows[0][c]] = c < rows[r].size() ? rows[r][c] : "";
            if(row["Session_Day"] == day) out[row["Ticker"]] = row;
        }
        return out;
    }

    static std::string night_tech_reason(const std::string &ticker, const std::optional<std::map<std::string, std::map<std::string, std::string>>> &confirmed) {
        if(!confirmed) return "";
        auto it = confirmed->find(ticker);
        if(it == confirmed->end()) return "technical check: not confirmed on tonight's overnight list";
        auto tp = it->second.find("Tech_Pass");
        if(tp != it->second.end() && tp->second == "False") {
            auto tr = it->second.find("Tech_Refusal");
            return (tr != it->second.end() && !tr->second.empty()) ? tr->second : "technical check failed";
        }
        return "";
    }

    std::vector<std::string> enter_night(const std::vector<J> &hot, const J &px_now) {
        if(hot.empty()) return {};
        if(!news_open()) {
            std::string r = news_kill.reason();
            return {"news kill switch: " + (r.empty() ? kill->reason() : r)};
        }
        ledger::DayState s0 = state();
        std::set<std::string> traded;
        for(const auto &r : ledger.records) if(eq(r, "event", "news_entry")) traded.insert(py_str(r.at("ticker")));
        std::set<std::string> open_now;
        for(auto &p : s0.held()) open_now.insert(p.first);
        for(const J *o : s0.open_orders()) open_now.insert(py_str(o->at("ticker")));
        J bad = ineligible();
        auto allow = allowed();
        std::vector<std::string> ask;
        for(auto &e : hot) if(!traded.count(py_str(e.at("symbol")))) ask.push_back(py_str(e.at("symbol")));
        J night_ok = overnight(ask);
        std::vector<std::string> cleared;
        for(auto it = night_ok.begin(); it != night_ok.end(); ++it) if(it.value() == J(true) && bad.contains(it.key())) cleared.push_back(it.key());
        if(!cleared.empty()) {
            forget_ineligible(cleared);
            for(auto &c : cleared) bad.erase(c);
        }
        J limits = news_book::limits(settings);
        auto confirmed = st("tech_gate", true) ? night_confirmed() : std::nullopt;
        J listed = (st("toxicity_day_only") || st("toxicity_hard_flags")) ? tox_rows() : J::object();
        std::vector<std::string> out;
        for(auto &e : hot) {
            std::string t = py_str(e.at("symbol"));
            if((long long)open_now.size() >= (long long)sf("news_night_max_positions")) break;
            J lj = get(px_now, t);
            std::string why;
            if(traded.count(t)) why = "traded tonight";
            else if(night_ok.contains(t) && night_ok.at(t) == J(false)) why = NOT_OVERNIGHT;
            else if(bad.contains(t)) why = "ineligible overnight";
            else if(allow && !allow->count(t)) why = "not on night/eligible.txt";
            else if(!py_truthy(lj)) why = "no overnight quote";
            else {
                double last = fnum(lj, "last");
                // Python: `pre_buy(...) or f"price ..." if last < news_min_price else REST` - the pre-buy steps run only
                // under news_min_price (the conditional binds looser than `or`), kept as the reference does
                if(last < sf("news_min_price")) {
                    J row = J{{"Ticker", t}, {"Close", last}};
                    why = pre_buy_why(t, &row, J(last), "night_news");
                    if(why.empty()) why = "price " + py_str(lj) + " under news_min_price " + py_str(attr(settings, "news_min_price"));
                } else if(account_held_outside().count(t)) {
                    why = "held outside the night trader";
                } else {
                    why = tox_reason(t, e, last, listed);
                    if(why.empty()) why = night_tech_reason(t, confirmed);
                    if(why.empty()) why = night_gate_reason(t);
                    if(why.empty()) {
                        J row = py_truthy(get(listed, t)) ? listed.at(t) : J::object();
                        row["Price"] = last;
                        why = hard_flags(row, t, true).second;
                    }
                }
            }
            if(!why.empty()) { refused(t, why); continue; }
            double last = fnum(lj, "last");
            double limit = strategy::px(last * (1 + sf("news_night_entry_pad_pct") / 100));
            std::set<std::string> bk = traded;
            bk.insert(open_now.begin(), open_now.end());
            double room = news_room(state(), limits, bk);
            double dollars = std::min(fnum(limits.at("max_position_dollars"), "m") * sf("news_night_size_factor"), room);
            long long shares = limit > 0 ? (long long)std::floor(dollars / limit) : 0;
            if(shares < 1) {
                char b[64];
                std::snprintf(b, sizeof b, "%.2f", dollars);
                refused(t, std::string("no room ($") + b + " at " + py_str(J(limit)) + ")");
                continue;
            }
            long long placed = 0;
            for(const auto &r : ledger.records) if(eq(r, "event", "placed")) placed++;
            if(placed >= (long long)sf("max_orders_per_day")) {
                refused(t, "max orders (" + std::to_string(placed) + " of " + py_str(attr(settings, "max_orders_per_day")) + " tonight)");
                continue;
            }
            std::string cs = settled_cash_short(double(shares) * limit);
            if(!cs.empty()) { refused(t, cs); continue; }
            planner::OrderIntent in;
            in.ticker = t;
            in.leg = "nb1";
            in.side = "BUY";
            in.order_type = "LIMIT";
            in.quantity = shares;
            in.client_order_id = planner::client_order_id(evening, t, "nb1");
            in.limit_price = limit;
            in.session = session();
            J line = J{{"ticker", t}, {"entry_type", "night_news"}, {"published", get(e, "published")}, {"rating", e.at("night_rating")},
                       {"title", news_gate::cp_slice(e.contains("title") ? py_str(e.at("title")) : "", 0, 200)},
                       {"book", "news"}, {"night", true}, {"quote", lj}, {"shadow", fuel_shadow(t, 1, Opt(NIGHT_FUEL_STALE_MIN))}};
            J nar = book_narrative(t, lj, J(shares), "BUY", "entry");
            for(auto it = nar.begin(); it != nar.end(); ++it) line[it.key()] = it.value();
            append("news_entry", line);
            try {
                place({in}, false);
            } catch(const broker::BrokerError &err) {
                if(err.error_class() == broker::AUTH) throw;
                night_reject(t, err);
                continue;
            }
            traded.insert(t);
            open_now.insert(t);
            news_ordered(J{{"Ticker", t}, {"News_Hot_Time", get(e, "published")}, {"News_Hot_Rating", e.at("night_rating")}}, shares);
            out.push_back("entered " + t + " x" + std::to_string(shares) + " @ " + py_str(J(limit)));
        }
        return out;
    }

    std::string settled_cash_short(double cost) {
        J fl = attr_or(settings, "night_min_settled_cash", J(0));
        double floor_ = py_truthy(fl) ? fnum(fl, "f") : 0.0;
        if(floor_ <= 0 && mode != "live") return "";
        J settled = settled_cash();
        if(settled.is_null()) return "not enough settled cash for overnight (settled cash unknown): left for the 4:00 pre-market";
        double sv = fnum(settled, "s");
        if(sv < floor_ + cost) {
            char b[256];
            std::snprintf(b, sizeof b, "not enough settled cash for overnight (settled %.2f, needs %.2f + the order %.2f): left for the 4:00 pre-market",
                          sv, floor_, cost);
            return b;
        }
        return "";
    }

    void refused(const std::string &ticker, const std::string &why) {
        for(const auto &r : ledger.records)
            if(eq(r, "event", "refused") && get(r, "ticker") == J(ticker) && get(r, "reason") == J(why)) return;
        J line = J{{"ticker", ticker}, {"reason", why}, {"night", true}, {"step", trader::step_of(why)}};
        J m = mtf_refusal(ticker, why);
        for(auto it = m.begin(); it != m.end(); ++it) line[it.key()] = it.value();
        append("refused", line);
    }

    void night_reject(const std::string &ticker, const broker::BrokerError &e) {
        J o = error_order(e);
        std::string purpose = o.contains("purpose") ? py_str(o.at("purpose")) : "entry";
        if(pyjson::py_upper(e.code) == "OPENAPI_OVERNIGHT_CANT_SUPPORT_TICKER" && purpose == "entry") {
            learn_ineligible(ticker, e.what());
            J doc;
            try { doc = pyjson::read_json(overnight_file().string()); if(!doc.is_object()) doc = J::object(); } catch(const std::exception &) { doc = J::object(); }
            doc[ticker] = false;
            save_overnight(doc);
            refused(ticker, NOT_OVERNIGHT);
            return;
        }
        append("reject", J{{"ticker", ticker}, {"side", get(o, "side")}, {"purpose", get(o, "purpose")}, {"leg", get(o, "leg")}, {"price", get(o, "price")},
                           {"session", "night"}, {"code", e.code}, {"status", e.status}, {"message", e.what()}, {"night", true}});
        if(e.error_class() == broker::REJECT && purpose == "entry") learn_ineligible(ticker, e.what());
        long long count = 0;
        for(const auto &r : ledger.records) if(eq(r, "event", "reject")) count++;
        if(count >= (long long)sf("news_night_reject_trip") && !news_kill.tripped())
            trip_news(std::to_string(count) + " refused night orders", risk::REJECT_STORM);
    }

    void expire_entries() {
        double ttl = fnum(attr(settings, "news_night_entry_ttl_min"), "ttl") * 60;
        std::string entry = "entry";
        ledger::DayState s0 = state();
        std::vector<J> orders;
        for(const J *o : s0.open_orders(nullptr, &entry)) orders.push_back(*o);
        for(auto &o : orders) {
            std::string placed;
            for(const auto &r : ledger.records)
                if(eq(r, "event", "placed") && get(get(r, "intent"), "client_order_id") == o.at("client_order_id")) { placed = py_str(r.at("time")); break; }
            if(!placed.empty() && entry_discipline::naive_et(now) - entry_discipline::naive_et(placed) >= ttl)
                guard(py_str(o.at("ticker")), [&] { cancel(o, "night entry expired"); });
        }
    }

    // ---- exits ----
    double stop_level(const std::string &ticker, const ledger::Holding &h, const J &last) {
        J stop;
        for(auto it = ledger.records.rbegin(); it != ledger.records.rend(); ++it)
            if(eq(*it, "event", "stop_level") && get(*it, "ticker") == J(ticker) && get(*it, "round") == J(h.rounds)) { stop = get(*it, "stop_price"); break; }
        double sv;
        if(stop.is_null()) {
            sv = strategy::px(h.avg_cost() * (1 - sf("news_night_stop_pct") / 100));
            char b[64];
            std::snprintf(b, sizeof b, "%g", sf("news_night_stop_pct"));
            append("stop_level", J{{"ticker", ticker}, {"stop_price", sv}, {"book", "news"}, {"round", h.rounds}, {"night", true},
                                   {"note", std::string("night stop ") + b + "% under the cost"}});
        } else {
            sv = fnum(stop, "stop");
        }
        J high;
        // max([...] + [last or 0]): the first of the largest (the quotes come first in Python's list)
        {
            J first = J();
            double best = -INFINITY;
            for(const auto &r : ledger.records)
                if(eq(r, "event", "night_quote") && get(r, "ticker") == J(ticker) && get(r, "round") == J(h.rounds)) {
                    J p = py_truthy(get(r, "price")) ? r.at("price") : J(0);
                    if(fnum(p, "p") > best) { best = fnum(p, "p"); first = p; }
                }
            J lv = py_truthy(last) ? last : J(0);
            if(first.is_null() || fnum(lv, "l") > best) first = lv;
            high = first;
        }
        double hv = fnum(high, "h");
        if(hv >= h.avg_cost() * (1 + sf("news_night_trail_from_pct") / 100)) {
            double trail = strategy::px(hv * (1 - sf("news_night_trail_pct") / 100));
            if(trail > sv + strategy::tick(sv) / 2 && py_truthy(last) && trail >= fnum(last, "l")) {
                bool seen = false;
                for(const auto &r : ledger.records)
                    if(eq(r, "event", "stop_raise_skipped") && get(r, "ticker") == J(ticker) && py_eq(get(r, "stop_price"), J(trail))) seen = true;
                if(!seen)
                    append("stop_raise_skipped", J{{"ticker", ticker}, {"stop_price", trail}, {"market", last}, {"kept", stop.is_null() ? J(sv) : stop},
                                                   {"source", "night"}, {"night", true}});
                return sv;
            }
            if(trail > sv + strategy::tick(sv) / 2) {
                append("stop_level", J{{"ticker", ticker}, {"stop_price", trail}, {"book", "news"}, {"round", h.rounds}, {"night", true},
                                       {"note", "night stop raised: high " + py_str(high)}});
                return trail;
            }
        }
        return sv;
    }

    long long confirmations(const std::string &ticker, double stop) {
        long long n = 0;
        std::string last_t;
        for(auto it = ledger.records.rbegin(); it != ledger.records.rend(); ++it) {
            const J &r = *it;
            if(!eq(r, "event", "night_quote") || !(get(r, "ticker") == J(ticker))) continue;
            double p = py_truthy(get(r, "price")) ? fnum(r.at("price"), "p") : 0.0;
            if(!(p <= stop)) break;
            std::string t = py_str(r.at("time"));
            if(last_t.empty() || entry_discipline::naive_et(last_t) - entry_discipline::naive_et(t) >= 50) { n++; last_t = t; }
        }
        return n;
    }

    void manage(const J &px_now) {
        ledger::DayState s0 = state();
        std::vector<std::pair<std::string, ledger::Holding>> held;
        for(auto &p : s0.held()) held.push_back({p.first, *p.second});
        for(auto &hp : held) {
            const std::string &ticker = hp.first;
            const ledger::Holding &h = hp.second;
            J last = get(px_now, ticker);
            std::string exit = "exit";
            std::vector<J> exits;
            for(const J *o : s0.open_orders(&ticker, &exit)) exits.push_back(*o);
            double stop = stop_level(ticker, h, last);
            std::vector<J> stopping;
            for(auto &o : exits) if(py_str(o.at("leg")).rfind("nxs", 0) == 0) stopping.push_back(o);
            if(!stopping.empty()) {
                if(py_truthy(last)) {
                    double price = strategy::px(fnum(last, "l") * (1 - sf("ext_stop_slippage_pct") / 100));
                    for(auto &o : stopping) {
                        double lp = py_truthy(get(o, "limit_price")) ? fnum(o.at("limit_price"), "lp") : 0.0;
                        if(lp > price + strategy::tick(price) / 2) guard(ticker, [&] { replace(o, J{{"limit_price", std::max(price, 0.0001)}}); });
                    }
                }
                continue;
            }
            if(py_truthy(last) && fnum(last, "l") <= stop && confirmations(ticker, stop) >= (long long)sf("news_night_stop_confirm")) {
                sell(ticker, h, exits, fnum(last, "l"), sf("ext_stop_slippage_pct"), "nxs",
                     "night stop " + py_str(J(stop)) + ": quote " + py_str(last) + " on " + py_str(attr(settings, "news_night_stop_confirm")) + " passes");
                continue;
            }
            double covered = 0;
            for(auto &o : exits) covered += fnum(o.at("quantity"), "q") - (py_truthy(get(o, "filled_qty")) ? fnum(o.at("filled_qty"), "f") : 0.0);
            if(!exits.empty() && covered != double(h.shares())) {
                for(auto &o : exits) guard(ticker, [&] { cancel(o, "night exit re-sized"); });
                continue;
            }
            if(exits.empty()) {
                long long version = (s0.exit_versions.has(ticker) ? s0.exit_versions.find(ticker)->get<long long>() : 0) + 1;
                auto tp = take_profit(ticker, h.avg_cost());
                bool any = false;
                for(const auto &r : ledger.records) if(eq(r, "event", "night_target") && get(r, "ticker") == J(ticker)) any = true;
                if(version == 1 || !any) append("night_target", J{{"ticker", ticker}, {"limit", tp.first}, {"cost", h.avg_cost()}, {"basis", tp.second}});
                planner::OrderIntent in;
                in.ticker = ticker;
                in.leg = "nxt" + std::to_string(version);
                in.side = "SELL";
                in.order_type = "LIMIT";
                in.quantity = h.shares();
                in.client_order_id = planner::client_order_id(evening, ticker, "nxtv" + std::to_string(version));
                in.limit_price = tp.first;
                in.purpose = "exit";
                in.session = session();
                guard_place(ticker, {in}, version);
            }
        }
    }

    std::pair<double, std::string> take_profit(const std::string &ticker, double cost) {
        if(st("night_take_profit_from_list", true)) {
            std::string text;
            if(csv::read_text((fs::path(var_paths::sip_night(paths.data_dir)) / "sip_daytrade_top10_night_full.csv").string(), text)) {
                auto rows = fillcheck::csv_rows(text);
                std::string day = session_day(now);
                for(size_t r = 1; r < rows.size(); r++) {
                    std::map<std::string, std::string> row;
                    for(size_t c = 0; c < rows[0].size(); c++) row[rows[0][c]] = c < rows[r].size() ? rows[r][c] : "";
                    if(pyjson::py_upper(row["Ticker"]) == ticker && row["Session_Day"] == day) {
                        std::string v = row.count("Sell_Target_1") ? row["Sell_Target_1"] : "";
                        double t1 = 0;
                        if(!v.empty() && !fillcheck::float_text(v, t1)) break;            // ValueError: the percent
                        if(t1 > cost * 1.001) {
                            char b[64];
                            std::snprintf(b, sizeof b, "%g", t1);
                            return {strategy::px(t1), std::string("overnight list Target 1 ") + b};
                        }
                        break;
                    }
                }
            }
        }
        double pct = fnum(attr_or(settings, "night_take_profit_pct", J(3.0)), "pct");
        char b[64];
        std::snprintf(b, sizeof b, "%g", pct);
        return {strategy::px(cost * (1 + pct / 100)), std::string(b) + "% over the cost"};
    }

    void sell(const std::string &ticker, const ledger::Holding &h, const std::vector<J> &exits, double last, double slip_pct, const std::string &leg,
              const std::string &why) {
        for(auto &o : exits) if(!guard(ticker, [&] { cancel(o, why); })) return;
        std::string exit = "exit";
        ledger::DayState s1 = state();
        for(const J *o : s1.open_orders(&ticker, &exit)) if(py_str(o->at("ticker")) == ticker) return;   // a cancel not confirmed yet
        long long version = (s1.exit_versions.has(ticker) ? s1.exit_versions.find(ticker)->get<long long>() : 0) + 1;
        append("night_sell", J{{"ticker", ticker}, {"reason", why}, {"last", last}});
        planner::OrderIntent in;
        in.ticker = ticker;
        in.leg = leg + std::to_string(version);
        in.side = "SELL";
        in.quantity = h.shares();
        in.client_order_id = planner::client_order_id(evening, ticker, leg + "v" + std::to_string(version));
        in.purpose = "exit";
        if(session() == "CORE") {
            in.order_type = "MARKET";
            in.session = "CORE";
        } else {
            in.order_type = "LIMIT";
            in.limit_price = std::max(strategy::px(last * (1 - slip_pct / 100)), 0.0001);
            in.session = session();
        }
        guard_place(ticker, {in}, version);
    }

    void guard_place(const std::string &ticker, std::vector<planner::OrderIntent> intents, long long version) {
        try {
            place(intents, false, version);
        } catch(const broker::BrokerError &e) {
            if(e.error_class() == broker::AUTH) throw;
            if(e.error_class() == broker::REJECT) night_reject(ticker, e);
            else if(e.error_class() == broker::RATE) rate_limited(e, ticker, "night");
            else {
                append("error", J{{"ticker", ticker}, {"message", e.what()}, {"status", e.status}, {"code", e.code}, {"error_class", e.error_class()}, {"night", true}});
                infra_seen = true;
            }
        }
    }

    std::string flatten_night(const J &px_all) {
        std::string entry = "entry";
        {
            ledger::DayState s0 = state();
            std::vector<J> es;
            for(const J *o : s0.open_orders(nullptr, &entry)) es.push_back(*o);
            for(auto &o : es) guard(py_str(o.at("ticker")), [&] { cancel(o, "night flatten"); });
        }
        std::vector<std::string> sold;
        ledger::DayState s1 = state();
        std::vector<std::pair<std::string, ledger::Holding>> held;
        for(auto &p : s1.held()) held.push_back({p.first, *p.second});
        for(auto &hp : held) {
            const std::string &ticker = hp.first;
            const ledger::Holding &h = hp.second;
            J last = get(px_all, ticker);
            std::string exit = "exit";
            ledger::DayState s2 = state();
            std::vector<J> exits;
            for(const J *o : s2.open_orders(&ticker, &exit)) exits.push_back(*o);
            std::vector<J> selling;
            for(auto &o : exits) if(py_str(o.at("leg")).rfind("nfl", 0) == 0) selling.push_back(o);
            if(!selling.empty()) {
                if(py_truthy(last) && session() != "CORE") {
                    double price = strategy::px(fnum(last, "l") * (1 - sf("ext_flatten_slippage_pct") / 100));
                    for(auto &o : selling) {
                        double lp = py_truthy(get(o, "limit_price")) ? fnum(o.at("limit_price"), "lp") : 0.0;
                        if(lp > price + strategy::tick(price) / 2) guard(ticker, [&] { replace(o, J{{"limit_price", std::max(price, 0.0001)}}); });
                    }
                } else if(session() == "CORE") {
                    bool any_limit = false;
                    for(auto &o : selling) if(py_str(o.at("order_type")) == "LIMIT") any_limit = true;
                    if(any_limit) for(auto &o : selling) guard(ticker, [&] { cancel(o, "night flatten at the open"); });
                }
                continue;
            }
            if(!py_truthy(last) && session() != "CORE") { sold.push_back(ticker + " (no quote)"); continue; }
            sell(ticker, h, exits, py_truthy(last) ? fnum(last, "l") : h.avg_cost(), sf("ext_flatten_slippage_pct"), "nfl", "night flatten");
            sold.push_back(ticker);
        }
        if(sold.empty()) return "flattening: nothing held";
        std::string s;
        for(size_t i = 0; i < sold.size(); i++) s += (i ? ", " : "") + sold[i];
        return "flattening " + s;
    }
};

}  // namespace night
}  // namespace otr

#endif
