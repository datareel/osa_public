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

// manual_flatten.h: the one-off PAPER flatten of positions carried overnight (osa_trader manual-flatten), the C++
// production version of osa_public's automate/osa_manual_flatten.py (the Python stays the reference). Not trading
// code: the SIP trader never sees these orders (client ids osam<yymmdd>..., not its osa<yymmdd> prefix) and treats
// the tickers as held outside it.
//
//   osa_trader manual-flatten --day 2026-11-13 --stale-prefix osa261112 NTHI:177 MTRI:36 [--place] [--fake-broker]
//
// 1. Cancel any still-open order for those tickers whose client id starts with --stale-prefix.
// 2. Quote snapshot; no bid and no last trade / prior close for a ticker = place nothing for it and alert.
// 3. SELL LIMIT, session ALL, DAY, at bid - first_pct% (at least min_cents under the bid), for min(asked, held)
//    shares (never more than the account holds; nothing when it holds none). The bid sanity band: a bid more than
//    --bid-band-pct (10) under max(last trade, prior close) is junk; the limit is priced from the last trade (else
//    the prior close) instead. No limit ever goes under that band floor (sane_limit, flatten_price.py's rule).
// 4. At +reprice_after seconds (twice by default), sync; anything unfilled is replaced at the current sane bid -
//    second_pct% (never under the band floor).
// 5. Report: every step goes to $OSA_DATA/trading/webull/paper/manual_flatten_<yyyymmdd>.jsonl; the summary is
//    emailed and pushed (automate/osa_alert_mail.sh / osa_alert_push.sh) and printed.
//
// PROD difference (owner's go 11/20): a DRY RUN unless --place (the Python placed unless --dry-run); --dry-run is still
// taken. A dry run reads the account read-only and shows the cancel / place lines without sending them.
// PAPER ONLY: the Webull broker is made with mode paper; anything else is refused. Never prints keys or account ids.
// A broker error on one ticker's cancel, place, sync or re-price is logged ('error') and that ticker is counted unsold;
// the other tickers go on, and the report, the summary and the alert always come (review 11/20).
// OSA_CORE: the production core, or a candidate with its own Webull paper account (else refused, exit 3).
// Exit codes: 0 all sold, 1 something unsold / an error, 2 no bid (nothing placed), 3 the node gate or the core check
// refused, 64 usage.

#ifndef OSA_TRADER_MANUAL_FLATTEN_H
#define OSA_TRADER_MANUAL_FLATTEN_H

#include <fcntl.h>
#include <signal.h>
#include <sys/wait.h>
#include <unistd.h>

#include <chrono>
#include <cstdio>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <algorithm>
#include <functional>
#include <map>
#include <memory>
#include <set>
#include <string>
#include <vector>

#include "broker.h"
#include "pyjson.h"
#include "trader_py.h"

namespace otr {
namespace manual_flatten {

namespace fs = std::filesystem;

inline const double SIP_MAX_AGE = 300;      // seconds: an older Alpaca SIP trade confirms nothing

inline double wall_now() { return std::chrono::duration<double>(std::chrono::system_clock::now().time_since_epoch()).count(); }

inline std::string now_s() {
    std::time_t t = std::time(nullptr);
    std::tm tm{};
    localtime_r(&t, &tm);
    char b[32];
    std::strftime(b, sizeof b, "%Y-%m-%dT%H:%M:%S", &tm);
    return b;
}

inline std::string repr(double x) { return py_str(J(x)); }
inline std::string repr(const J &v) { return py_str(v); }

inline std::string price_text(double p) { return p < 1 ? fmt("%.4f", p) : fmt("%.2f", p); }

inline double limit_under(double bid, double pct, double min_cents) {
    double p = std::min(bid * (1 - pct / 100.0), bid - min_cents / 100.0);
    p = py_round(p, p < 1 ? 4 : 2);
    return std::max(p, 0.01);
}

// a quote row value: a number, or none (missing, null)
inline Opt qv(const J &q, const char *k) {
    if(!q.is_object() || !q.contains(k) || q.at(k).is_null()) return Opt();
    const J &v = q.at(k);
    if(v.is_number()) return Opt(v.get<double>());
    if(v.is_boolean()) return Opt(v.get<bool>() ? 1.0 : 0.0);
    return Opt();
}
inline bool t_(const Opt &o) { return o && *o != 0.0; }

struct Limit { Opt px, base; std::string note; };

// sane_limit(quote, pct, min_cents, band_pct, confirm_pct, tol_pct, now): the trader's rule (broker/flatten_price.py):
// one anchor, max(last trade, prior close), sets the band and the floor
inline Limit sane_limit(const J &q, double pct, double min_cents, double band_pct, double confirm_pct = 25.0, double tol_pct = 5.0,
                        Opt now = Opt()) {
    Opt bid = qv(q, "bid"), ask = qv(q, "ask"), last = qv(q, "last"), close = qv(q, "close");
    double anchor = 0;
    bool any = false;
    for(const Opt &x : {last, close}) if(t_(x)) { anchor = any ? std::max(anchor, *x) : *x; any = true; }
    if(anchor == 0.0) {
        if(!t_(bid)) return {Opt(), Opt(), "no bid and no last trade or prior close"};
        return {Opt(), Opt(), "bid " + repr(*bid) + " with no last trade or prior close to check it against: nothing placed"};
    }
    double floor = anchor * (1 - band_pct / 100.0);
    std::vector<std::string> notes;
    bool suspect = false;
    if(t_(last) && *last < floor) {
        double drop = 1 - *last / anchor;
        Opt sip = qv(q, "sip"), sip_t = qv(q, "sip_time");
        double nw = now ? *now : wall_now();
        bool fresh = t_(sip) && sip_t && nw - *sip_t <= SIP_MAX_AGE;
        bool confirmed = drop * 100 <= confirm_pct || (fresh && std::fabs(*sip - *last) <= tol_pct / 100.0 * *last);
        bool book_low = t_(ask) && t_(bid) && *ask < floor && *bid < floor && *bid <= *ask;     // both sides, not crossed
        if(book_low && !confirmed) {
            suspect = true;
            notes.push_back("unconfirmed extreme drop: the last trade " + repr(*last) + " is " + fmt("%.0f", 100 * drop) + "% under " + repr(anchor) +
                            " (no SIP trade near it): held at the floor " + fmt("%.2f", floor) + ", sell by hand if real");
        } else if(book_low) {               // bid AND ask agree: a real drop, the trade anchors
            notes.push_back("real drop over " + fmt_g(band_pct) + "%: the last trade " + repr(*last) + " and the ask " + repr(*ask) + " are under " +
                            fmt("%.2f", floor) + " (" + repr(anchor) + ")");
            anchor = *last;
            floor = anchor * (1 - band_pct / 100.0);
        } else {                            // a bid or ask at the floor, or one missing: a junk print (hold)
            suspect = true;
            notes.push_back("the last trade " + repr(*last) + " is " + fmt("%.0f", 100 * (1 - *last / anchor)) + "% under " + repr(anchor) +
                            ": suspect, the floor " + fmt("%.2f", floor) + " stands");
        }
    }
    double base;
    if(t_(bid) && *bid >= floor) {
        base = *bid;
        for(const Opt &x : {suspect ? Opt() : last, ask}) if(t_(x) && *x > 0 && *x < base) base = *x;     // never a junk print
        if(base < *bid) notes.push_back("bid " + repr(*bid) + " is over the last / ask: capped at " + repr(base));
    } else {
        base = (t_(last) && *last >= floor) ? *last : anchor;
        std::string what = (last && base == *last) ? "last trade" : "anchor (max of last trade, prior close)";
        if(t_(bid))
            notes.push_back("bid " + repr(*bid) + " is " + fmt("%.0f", 100 * (1 - *bid / anchor)) + "% under " + repr(anchor) + " (band " + repr(band_pct) +
                            "%): priced from the " + what + " " + repr(base));
        else
            notes.push_back("no bid: priced from the " + what + " " + repr(base));
    }
    double p = std::max(limit_under(base, pct, min_cents), floor);
    std::string note;
    for(size_t i = 0; i < notes.size(); i++) note += (i ? "; " : "") + notes[i];
    return {Opt(py_round(p, p < 1 ? 4 : 2)), Opt(base), note};
}

// ---- the brokers: the Webull paper account, or the test fake (no network at all)

struct FlatBroker {
    virtual ~FlatBroker() = default;
    virtual J positions() = 0;
    virtual J open_order_details() = 0;
    virtual void cancel(const std::string &cid) = 0;
    virtual J snapshot(const std::vector<std::string> &syms) = 0;
    virtual void place(const J &order) = 0;
    virtual void replace(const std::string &cid, double limit_price) = 0;
    virtual J order(const std::string &cid) = 0;
};

inline std::vector<std::string> split(const std::string &s, char sep) {
    std::vector<std::string> out;
    std::string cur;
    for(char c : s + sep) { if(c == sep) { if(!cur.empty()) out.push_back(cur); cur.clear(); } else cur += c; }
    return out;
}
inline std::string env_s(const char *k) { const char *v = std::getenv(k); return v ? v : ""; }

// FakeBroker (tests): positions, a quote and fills on request (OSA_FAKE_FILL=NTHI,MTRI fills those on the 2nd sync)
struct FakeBroker : FlatBroker {
    std::map<std::string, double> pos = {{"NTHI", 177.0}, {"MTRI", 36.0}};
    std::map<std::string, Opt> bids = {{"NTHI", 4.71}, {"MTRI", 16.0}}, last = {{"NTHI", 4.85}, {"MTRI", 16.2}},
                               close = {{"NTHI", 4.85}, {"MTRI", 16.5}}, asks;
    std::map<std::string, std::pair<double, double>> sip;
    J open = J::object(), orders = J::object();
    int syncs = 0;
    std::set<std::string> fill, fail;      // fail: OSA_FAKE_ERROR=STEP:TICKER,... (cancel, place, order, replace) raise
    void maybe_fail(const std::string &step, const std::string &sym) {
        if(fail.count(step + ":" + sym)) throw broker::BrokerError("fake " + step + " error for " + sym, J(503), "FAKE");
    }
    FakeBroker() {
        if(!env_s("OSA_FAKE_JUNKBID").empty()) {      // 11/13 04:16: junk pre-market bids, no trades yet
            bids = {{"NTHI", 1.96}, {"MTRI", 7.51}};
            last.clear();
            close = {{"NTHI", 4.85}, {"MTRI", 18.35}};
        }
        if(!env_s("OSA_FAKE_THIN").empty()) {         // a thin Webull book: 1.96 / 2.00, a 1.98 print, close 4.85
            bids = {{"NTHI", 1.96}, {"MTRI", 16.0}};
            asks = {{"NTHI", 2.00}};
            last = {{"NTHI", 1.98}, {"MTRI", 16.2}};
            close = {{"NTHI", 4.85}, {"MTRI", 16.5}};
        }
        for(auto &item : split(env_s("OSA_FAKE_SIP"), ',')) {      // TICKER:PRICE[:AGE_S]
            auto parts = split(item + ":", ':');
            if(parts.size() < 2) continue;
            double age = parts.size() > 2 ? std::stod(parts[2]) : 0;
            sip[parts[0]] = {std::stod(parts[1]), wall_now() - age};
        }
        open["osa261112NTHIflv1"] = J{{"symbol", "NTHI"}, {"status", "SUBMITTED"}};
        for(auto &t : split(env_s("OSA_FAKE_FILL"), ',')) fill.insert(t);
        for(auto &t : split(env_s("OSA_FAKE_ERROR"), ',')) fail.insert(t);
        if(!env_s("OSA_FAKE_NOBID").empty()) bids["MTRI"] = Opt();
    }
    J positions() override { J o = J::object(); for(auto &p : pos) o[p.first] = p.second; return o; }
    J open_order_details() override { return open; }
    void cancel(const std::string &cid) override {
        maybe_fail("cancel", open.contains(cid) ? py_str(open[cid]["symbol"]) : "");
        open.erase(cid);
    }
    static J optj(const std::map<std::string, Opt> &m, const std::string &s) {
        auto it = m.find(s);
        return (it == m.end() || !it->second) ? J() : J(*it->second);
    }
    J snapshot(const std::vector<std::string> &syms) override {
        J out = J::object();
        for(auto &s : syms) {
            auto si = sip.find(s);
            out[s] = J{{"bid", optj(bids, s)}, {"ask", optj(asks, s)}, {"last", optj(last, s)}, {"close", optj(close, s)},
                       {"sip", si == sip.end() ? J() : J(si->second.first)}, {"sip_time", si == sip.end() ? J() : J(si->second.second)}};
        }
        return out;
    }
    void place(const J &o) override {
        maybe_fail("place", py_str(o.at("symbol")));
        J r = o;
        r["status"] = "SUBMITTED";
        r["filled"] = "0";
        orders[py_str(o.at("client_order_id"))] = r;
    }
    void replace(const std::string &cid, double px) override {
        maybe_fail("replace", py_str(orders[cid]["symbol"]));
        orders[cid]["limit_price"] = price_text(px);
    }
    J order(const std::string &cid) override {
        syncs++;
        J &o = orders[cid];
        maybe_fail("order", py_str(o["symbol"]));
        if(fill.count(py_str(o["symbol"])) && syncs >= 2) { o["status"] = "FILLED"; o["filled"] = o["quantity"]; }
        return J{{"status", o["status"]}, {"filled_quantity", o["filled"]}, {"filled_price", o.contains("limit_price") ? o["limit_price"] : J()}};
    }
};

// PaperBroker: the Webull paper account through broker_webull.h (read only on a dry run); the snapshot is the Webull
// market data snapshot plus the Alpaca SIP last trades (market data, not a broker call)
struct PaperBroker : FlatBroker {
    broker::Broker &b;
    std::function<J(const std::vector<std::string> &)> sip_quotes;
    PaperBroker(broker::Broker &br, std::function<J(const std::vector<std::string> &)> sq) : b(br), sip_quotes(std::move(sq)) {}
    J positions() override { return b.positions(); }
    J open_order_details() override { return b.call("open_order_details", J::object()); }
    // a refused cancel (the order was already final, e.g. FILLED just now): an error, so run() places no new SELL for
    // that ticker (the positions it read may be from before that fill: it could sell the shares twice)
    void cancel(const std::string &cid) override {
        J r = b.cancel(cid);
        if(r.is_object() && py_truthy(r.value("cancel_refused", J(false)))) {
            J fin = r.value("final", J::object());
            throw std::runtime_error("cancel refused: the order is already " +
                                     (fin.is_object() && fin.contains("status") ? py_str(fin["status"]) : std::string("final")) +
                                     " (re-run once the positions show it)");
        }
    }
    void place(const J &o) override { b.place(J::array({o}), J()); }
    void replace(const std::string &cid, double px) override { b.replace(cid, J(), J(px), J()); }
    J order(const std::string &cid) override { J d = b.order(cid); return d.is_object() ? d : J::object(); }
    J snapshot(const std::vector<std::string> &syms) override {
        J out = J::object();
        if(syms.empty()) return out;
        J symj = J::array();
        for(auto &s : syms) symj.push_back(s);
        J rows;
        try {
            rows = b.call("snapshot_rows", J{{"symbols", symj}});
        } catch(const broker::BrokerError &e) {
            std::fprintf(stderr, "Webull snapshot unavailable: %s\n", e.what());
            return out;
        }
        auto num = [](const J &v) -> Opt {
            if(v.is_number()) return Opt(v.get<double>());
            if(v.is_string()) { try { size_t n; double x = std::stod(v.get<std::string>(), &n); return n ? Opt(x) : Opt(); } catch(...) { return Opt(); } }
            return Opt();
        };
        for(const auto &q : rows) {
            if(!q.is_object()) continue;
            J bidv = q.contains("bid") ? q.at("bid") : J();
            Opt bid = (bidv.is_null() || (bidv.is_string() && bidv.get<std::string>().empty())) ? Opt() : num(bidv);
            J row = {{"bid", (bid && *bid > 0) ? J(*bid) : J()}, {"ask", J()}};
            // close: the snapshot's latest regular close ('close'; pre_close is the session before), as the trader
            const std::vector<std::pair<const char *, std::vector<const char *>>> keys = {
                {"ask", {"ask"}}, {"last", {"extend_hour_last_price", "price"}}, {"close", {"close", "pre_close"}}};
            for(auto &kn : keys)
                for(const char *n : kn.second) {
                    Opt v = q.contains(n) ? num(q.at(n)) : Opt();
                    if(v && *v > 0) { row[kn.first] = *v; break; }
                }
            out[pyjson::py_upper(py_str(q.contains("symbol") ? q.at("symbol") : J()))] = row;
        }
        try {
            J sq = sip_quotes ? sip_quotes(syms) : J::object();
            for(auto it = sq.begin(); it != sq.end(); ++it) {
                std::string s = pyjson::py_upper(it.key());
                const J &tr = it.value();
                if(out.contains(s) && tr.is_object() && py_truthy(tr.value("price", J())) && !tr.value("time", J()).is_null())
                    out[s].update(J{{"sip", tr.at("price")}, {"sip_time", tr.at("time")}});
            }
        } catch(const std::exception &e) {
            std::fprintf(stderr, "SIP snapshot unavailable: %s\n", e.what());
        }
        return out;
    }
};

// ---- the run

struct Options {
    std::vector<std::string> positions;
    std::string day, stale_prefix;
    double first_pct = 3.0, second_pct = 5.0, min_cents = 5.0, bid_band_pct = 10.0, confirm_drop_pct = 25.0, reprice_after = 150.0;
    long long reprices = 2;
    bool place = false, dry_run = false, fake_broker = false, no_alert = false;
};

struct Log {
    std::string path;
    bool dry;
    void operator()(const std::string &event, const J &kw = J::object()) {
        J rec = J{{"time", now_s()}, {"event", event}};
        for(auto it = kw.begin(); it != kw.end(); ++it) rec[it.key()] = it.value();
        if(dry) rec["dry_run"] = true;
        std::string line = dumps_compact(rec);
        std::printf("%s\n", line.c_str());
        std::fflush(stdout);
        std::error_code ec;
        fs::create_directories(fs::path(path).parent_path(), ec);
        std::ofstream f(path, std::ios::app);
        if(f) f << line << "\n";
        else std::fprintf(stderr, "log write failed: %s\n", path.c_str());
    }
};

inline const std::set<std::string> &FINAL() {
    static const std::set<std::string> f = {"FILLED", "CANCELLED", "FAILED", "REJECTED", "EXPIRED"};
    return f;
}

struct Ord { std::string cid; long long qty; double limit; std::string status = "SUBMITTED"; J filled = 0; J fill_price; };

// alert(subject, text): automate/osa_alert_mail.sh SUBJECT and osa_alert_push.sh, the text on stdin
inline void alert(const std::string &repo, const std::string &subject, const std::string &text, Log &log) {
    for(const std::string &cmd : {std::string("osa_alert_mail.sh"), std::string("osa_alert_push.sh")}) {
        std::string path = (fs::path(repo) / "automate" / cmd).string();
        std::string tmpl = (fs::temp_directory_path() / "osa_flatten_alert_XXXXXX").string();
        std::vector<char> tb(tmpl.begin(), tmpl.end());
        tb.push_back(0);
        int fd = mkstemp(tb.data());
        if(fd < 0) { log("alert", J{{"via", cmd}, {"rc", "error OSError"}}); continue; }
        ssize_t w = ::write(fd, text.data(), text.size());
        (void)w;
        ::close(fd);
        pid_t pid = fork();
        if(pid == 0) {
            int in = ::open(tb.data(), O_RDONLY);
            if(in >= 0) { dup2(in, 0); ::close(in); }
            int nul = ::open("/dev/null", O_WRONLY);
            if(nul >= 0) { dup2(nul, 1); ::close(nul); }
            if(cmd == "osa_alert_mail.sh") execl(path.c_str(), path.c_str(), subject.c_str(), (char *)nullptr);
            else execl(path.c_str(), path.c_str(), (char *)nullptr);
            _exit(127);
        }
        int status = 0;
        J rc;
        if(pid < 0) rc = "error OSError";
        else {
            bool done = false;
            for(int i = 0; i < 900 && !done; i++) {       // 90 s, as the Python timeout
                pid_t r = waitpid(pid, &status, WNOHANG);
                if(r == pid) done = true;
                else usleep(100000);
            }
            if(!done) { ::kill(pid, SIGKILL); waitpid(pid, &status, 0); rc = "error TimeoutExpired"; }
            else rc = WIFEXITED(status) ? J(WEXITSTATUS(status)) : J(-WTERMSIG(status));
        }
        unlink(tb.data());
        log("alert", J{{"via", cmd}, {"rc", rc}});
    }
}

// run(o, data, make_broker, repo): main() of osa_manual_flatten.py; make_broker(read_only) gives the paper broker
inline int run(const Options &a, const std::string &data, std::function<std::unique_ptr<FlatBroker>(bool)> make_broker, const std::string &repo,
               std::function<void(double)> sleep_fn) {
    std::string ymd;
    for(char c : a.day) if(c != '-') ymd += c;
    bool write = a.place && !a.dry_run;
    Log log{(fs::path(data) / "trading" / "webull" / "paper" / ("manual_flatten_" + ymd + ".jsonl")).string(), !write || a.fake_broker};
    J want = J::object();
    for(const auto &p : a.positions) {
        size_t k = p.find(':');
        std::string t = k == std::string::npos ? p : p.substr(0, k), q = k == std::string::npos ? "" : p.substr(k + 1);
        bool digits = !q.empty();
        for(char c : q) if(c < '0' || c > '9') digits = false;
        if(t.empty() || !digits) { std::fprintf(stderr, "bad position %s (TICKER:SHARES)\n", pyjson::py_repr(p).c_str()); return 64; }
        want[pyjson::py_upper(t)] = std::stoll(q);
    }
    std::unique_ptr<FlatBroker> b = make_broker(!write);
    log("start", J{{"want", want}, {"first_pct", a.first_pct}, {"second_pct", a.second_pct}, {"mode", "paper"}});
    std::map<std::string, double> held;
    J pos = b->positions();
    if(pos.is_object())
        for(auto it = pos.begin(); it != pos.end(); ++it) {
            const J &v = it.value();
            J q = v;
            if(v.is_object()) { q = v.value("quantity", J()); if(!py_truthy(q)) q = v.value("qty", J()); if(!py_truthy(q)) q = 0; }
            held[pyjson::py_upper(it.key())] = fnum(q, "quantity");
        }
    J sell = J::object(), heldj = J::object();
    for(auto it = want.begin(); it != want.end(); ++it) {
        auto h = held.find(it.key());
        long long q = it.value().get<long long>();
        heldj[it.key()] = h == held.end() ? J(0) : J(h->second);
        double hv = h == held.end() ? 0.0 : h->second;
        sell[it.key()] = (long long)std::trunc(std::min(double(q), hv));
    }
    log("positions", J{{"held", heldj}, {"sell", sell}});
    // a broker error on one ticker: logged, that ticker unsold (failed: its shares), the others go on
    std::vector<std::string> errors;
    std::map<std::string, long long> failed;
    auto broker_error = [&](const std::string &step, const std::string &t, const std::string &cid, const std::exception &e) {
        log("error", J{{"ticker", t}, {"step", step}, {"client_order_id", cid}, {"error", e.what()}});
        errors.push_back(t + " " + step + ": " + e.what());
    };
    J det = b->open_order_details();
    if(det.is_object())
        for(auto it = det.begin(); it != det.end(); ++it) {
            const J &d = it.value();
            J symv = d.is_object() ? d.value("symbol", J()) : J();
            std::string sym = pyjson::py_upper(py_truthy(symv) ? py_str(symv) : "");
            const std::string &cid = it.key();
            if(!a.stale_prefix.empty() && cid.rfind(a.stale_prefix, 0) == 0 && want.contains(sym)) {
                log("cancel_stale", J{{"ticker", sym}, {"client_order_id", cid}});
                // a stale order that may still work: no new SELL for that ticker (it could sell the shares twice)
                if(write) {
                    try {
                        b->cancel(cid);
                    } catch(const std::exception &e) {
                        broker_error("cancel_stale", sym, cid, e);
                        if(sell.contains(sym) && sell[sym].get<long long>() > 0) failed[sym] = sell[sym].get<long long>();
                    }
                }
            }
        }
    std::vector<std::string> to_quote;
    for(auto it = sell.begin(); it != sell.end(); ++it) if(it.value().get<long long>() > 0) to_quote.push_back(it.key());
    std::sort(to_quote.begin(), to_quote.end());
    J snap = b->snapshot(to_quote);
    auto row = [&](const std::string &t) { return (snap.contains(t) && py_truthy(snap[t])) ? snap[t] : J::object(); };
    std::vector<std::string> order_keys, nobid, junk;
    std::map<std::string, Ord> orders;
    for(auto it = sell.begin(); it != sell.end(); ++it) {
        const std::string t = it.key();
        long long q = it.value().get<long long>();
        if(q <= 0) { log("skip", J{{"ticker", t}, {"reason", "the account holds none"}}); continue; }
        if(failed.count(t)) { log("skip", J{{"ticker", t}, {"reason", "its stale order was not cancelled (broker error)"}}); continue; }
        J r = row(t);
        J bid = r.value("bid", J());
        Limit L = sane_limit(snap.contains(t) ? snap[t] : J(), a.first_pct, a.min_cents, a.bid_band_pct, a.confirm_drop_pct);
        if(!L.px) {
            nobid.push_back(t);
            log("no_bid", J{{"ticker", t}, {"reason", L.note + ": nothing placed"}});
            continue;
        }
        if(!L.note.empty()) {
            junk.push_back(t + ": " + L.note);
            log("bid_refused", J{{"ticker", t}, {"reason", L.note}, {"bid", r.value("bid", J())}, {"last", r.value("last", J())}, {"close", r.value("close", J())}});
        }
        std::string cid = ("osam" + ymd.substr(2) + t + "fl1").substr(0, 32);
        J order = {{"client_order_id", cid}, {"combo_type", "NORMAL"}, {"symbol", t}, {"instrument_type", "EQUITY"}, {"market", "US"},
                   {"order_type", "LIMIT"}, {"side", "SELL"}, {"quantity", std::to_string(q)}, {"entrust_type", "QTY"},
                   {"time_in_force", "DAY"}, {"support_trading_session", "ALL"}, {"limit_price", price_text(*L.px)}};
        log("place", J{{"ticker", t}, {"client_order_id", cid}, {"qty", q}, {"bid", bid}, {"limit", *L.px}});
        if(write) {
            try {
                b->place(order);
            } catch(const std::exception &e) {
                broker_error("place", t, cid, e);
                failed[t] = q;
                continue;
            }
        }
        Ord o;
        o.cid = cid;
        o.qty = q;
        o.limit = *L.px;
        if(!orders.count(t)) order_keys.push_back(t);
        orders[t] = o;
    }
    for(long long n = 0; n < a.reprices + 1; n++) {
        if(orders.empty() || !write) break;
        sleep_fn(a.fake_broker ? 0 : a.reprice_after);
        for(auto &t : order_keys) {
            Ord &o = orders[t];
            if(FINAL().count(o.status)) continue;
            J d;
            try {
                d = b->order(o.cid);
            } catch(const std::exception &e) {
                broker_error("sync", t, o.cid, e);
                continue;
            }
            if(!d.is_object()) d = J::object();
            J stv = d.value("status", J());
            std::string st = pyjson::py_upper(py_truthy(stv) ? py_str(stv) : "");
            J fq = d.value("filled_quantity", J());
            if(!py_truthy(fq)) fq = d.value("filled_qty", J());
            double filled = py_truthy(fq) ? fnum(fq, "filled") : 0.0;
            if(!st.empty()) o.status = st;
            o.filled = filled;
            o.fill_price = d.value("filled_price", J());
            log("sync", J{{"ticker", t}, {"status", o.status}, {"filled", filled}, {"of", o.qty}});
        }
        if(n == a.reprices) break;
        std::vector<std::string> open_;
        for(auto &t : order_keys) if(!FINAL().count(orders[t].status)) open_.push_back(t);
        snap = b->snapshot(open_);
        for(auto &t : order_keys) {
            Ord &o = orders[t];
            if(FINAL().count(o.status)) continue;
            J bid = row(t).value("bid", J());
            Limit L = sane_limit(snap.contains(t) ? snap[t] : J(), a.second_pct, a.min_cents, a.bid_band_pct, a.confirm_drop_pct);
            if(!L.px) { log("reprice_skipped", J{{"ticker", t}, {"reason", L.note}}); continue; }
            if(!L.note.empty()) log("bid_refused", J{{"ticker", t}, {"reason", L.note}});
            if(*L.px < o.limit) {
                log("reprice", J{{"ticker", t}, {"bid", bid}, {"old", o.limit}, {"new", *L.px}});
                try {
                    b->replace(o.cid, *L.px);
                    o.limit = *L.px;
                } catch(const std::exception &e) {
                    broker_error("reprice", t, o.cid, e);
                }
            }
        }
    }
    J left = J::object();
    for(auto &t : order_keys) {
        const Ord &o = orders[t];
        double rem = double(o.qty) - fnum(o.filled, "filled");
        if(rem > 0) left[t] = (long long)std::trunc(rem);
    }
    for(auto &f : failed) if(!left.contains(f.first)) left[f.first] = f.second;
    std::vector<std::string> lines = {"OSA manual paper flatten " + a.day + " (" + (write ? "done" : "DRY RUN") + "):"};
    for(auto &t : order_keys) {
        const Ord &o = orders[t];
        double f = fnum(o.filled, "filled");
        std::string fp = (py_truthy(o.fill_price) && f != 0.0) ? ", fill price " + py_str(o.fill_price) : "";
        lines.push_back("  " + t + " " + std::to_string((long long)std::trunc(f)) + "/" + std::to_string(o.qty) + " filled, status " + o.status +
                        ", last limit " + repr(o.limit) + fp);
    }
    for(auto &t : nobid) lines.push_back("  " + t + ": NO BID, nothing placed");
    for(auto &j : junk) lines.push_back("  JUNK BID refused, " + j);
    for(auto &e : errors) lines.push_back("  BROKER ERROR " + e);
    if(!left.empty()) {
        std::string s;
        for(auto it = left.begin(); it != left.end(); ++it) s += (s.empty() ? "" : ", ") + it.key() + " " + py_str(it.value());
        lines.push_back("  STILL UNFILLED: " + s);
    }
    std::string text;
    for(size_t i = 0; i < lines.size(); i++) text += (i ? "\n" : "") + lines[i];
    J rep = J::object();
    for(auto &t : order_keys) {
        const Ord &o = orders[t];
        rep[t] = J{{"qty", o.qty}, {"filled", o.filled}, {"status", o.status}, {"limit", o.limit}};
    }
    J nb = J::array();
    for(auto &t : nobid) nb.push_back(t);
    J rj = J{{"orders", rep}, {"no_bid", nb}, {"unfilled", left}};
    if(!errors.empty()) {
        J ej = J::array();
        for(auto &e : errors) ej.push_back(e);
        rj["errors"] = ej;
    }
    log("report", rj);
    std::printf("%s\n", text.c_str());
    std::fflush(stdout);
    if(!a.no_alert && !a.fake_broker)
        alert(repo, "OSA manual paper flatten " + a.day + (!errors.empty() ? ": BROKER ERROR" : !left.empty() || !nobid.empty() ? ": UNFILLED" :
                                                           !junk.empty() ? ": junk bid refused" : ": all sold"),
              text, log);
    if(!errors.empty()) return 1;
    if(!nobid.empty() && orders.empty()) return 2;
    return (!left.empty() || !nobid.empty()) ? 1 : 0;
}

}  // namespace manual_flatten
}  // namespace otr

#endif
