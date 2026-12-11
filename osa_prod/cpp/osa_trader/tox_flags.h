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

// tox_flags.h: the hard toxicity flags (late annual / quarterly report, share capital increase or reverse split, ATM,
// shelf, bankruptcy, going concern, delisting notice, auditor change) and the shared pre-buy check, step 1
// (pre_buy_toxicity: the flags, the soft score, distressed, the post-spike lock, the China small cap rule, session
// only).
//
// The C++ production version of python/osa_sip/osa_sip/tox_flags.py (the Python file stays the development version
// and the reference; tests: python/osa_sip/tests/test_trader_tox_flags_cpp.py). The regular expressions run on PCRE2
// (pyre.h) as Python's re does. The pull's sources (SEC EDGAR, the headline APIs, Yahoo's quote summary, Alpaca's
// corporate actions, the daily bars) and the Finviz facts come in as functions: the checker caches and times them
// exactly as Python's does (db/news/tox_flags/<SYM>.json, docs.json).

#ifndef OSA_TRADER_TOX_FLAGS_H
#define OSA_TRADER_TOX_FLAGS_H

#include <unistd.h>

#include <chrono>
#include <filesystem>
#include <fstream>
#include <functional>
#include <future>
#include <map>
#include <mutex>
#include <thread>

#include "html_entities.h"
#include "htf.h"
#include "human.h"
#include "news_gate.h"
#include "pyjson.h"
#include "pyre.h"
#include "tox_flags_base.h"
#include "toxicity.h"
#include "trader_py.h"

namespace otr {
namespace tox_flags {

namespace fs = std::filesystem;
using pyre::Regex;

inline const double FLAG_POINTS = 60, WAIT_SEC = 2.0, CACHE_SEC = 900;
inline const int QUARTERLY_DAYS = 90, ANNUAL_CLEAR_DAYS = 30, ANNUAL_LOOKBACK_DAYS = 400, SHARE_DAYS = 90, ATM_DAYS = 180,
                 SHELF_DAYS = 90, MAX_SYMBOLS = 3, DOC_VERSION = 4, MAX_DOCS = 8, DOC_BYTES = 60000;
inline const std::vector<std::string> &FLAGS() {
    static const std::vector<std::string> v{"late_filing", "share_capital", "atm", "shelf", "bankruptcy", "going_concern", "delisting", "auditor_change"};
    return v;
}
inline int extra_days(const std::string &f) {
    if(f == "bankruptcy" || f == "going_concern") return 365;
    if(f == "delisting" || f == "auditor_change") return 180;
    return -1;
}
inline std::string item_flag(const std::string &item) {
    if(item == "1.03") return "bankruptcy";
    if(item == "3.01") return "delisting";
    if(item == "4.01") return "auditor_change";
    return "";
}

// ---- matching
#define RX(name, pat, fl) inline const Regex &name() { static const Regex r(pat, fl); return r; }
RX(LATE_ANNUAL_RX, R"((delay\w*|late|postpone\w*|unable to (timely )?file|not (timely )?file\w*)\b[^.;]{0,60}\b(annual report|20-F|10-K|form 20-F|form 10-K)|(annual report|20-F|10-K)\b[^.;]{0,40}\b(delay\w*|late)\b|audit\b[^.;]{0,30}\b(remains |is |still )?(incomplete|not (yet )?(complete|completed|finished))|\bNT ?(10-K|20-F)\b)", pyre::I)
RX(LATE_QUARTERLY_RX, R"((delay\w*|late|postpone\w*|unable to (timely )?file)\b[^.;]{0,60}\b(quarterly report|10-Q)|\b(quarterly report|10-Q)\b[^.;]{0,40}\b(delay\w*|late)\b|\bNT ?10-Q\b)", pyre::I)
RX(LATE_GENERIC_RX, R"(\blate (periodic )?filing\b|\b(nasdaq|nyse)\b[^.;]{0,60}\b(deficiency|non-?compliance|notice|letter)\b[^.;]{0,60}\b(periodic|filing|report)\w*)", pyre::I)
RX(SHARE_RX, R"(\b(increase|increases|increased|boost\w*|rais\w*|expand\w*)\b[^.;]{0,60}\b(authori[sz]ed|share capital)|\b(authori[sz]ed|share) capital (increase|to )|\bauthori[sz]ed (share capital|shares?|capital)\b[^.;]{0,60}\b(increase\w*|to (us)?\$?[\d.,]+ ?(billion|trillion|million)?)|\b(approv\w*|authori[sz]\w*|effect\w*|announc\w*|implement\w*)\b[^.;]{0,60}\breverse (stock |share )?split|\b(\d+|one)[- ]for[- ](\d+|\w+)\b[^.;]{0,20}\breverse (stock |share )?split|\breverse (stock |share )?split\b[^.;]{0,30}\b(effective|approved|ratio|takes? effect))", pyre::I)
RX(HEDGE_RX, R"(if necessary|if needed|\bmay\b|\bcould\b|consider\w*|intention|in the event|any (share|stock) split|warrants?\b|adjust\w*|such as)", pyre::I)
RX(ATM_RX, R"(\bat[- ]the[- ]market (offering|program|equity|facility|sales?|issuance|distribution)|\bATM (share sales|sales|offering|program|equity|facility)\b|\bsales agreement\b[^.;]{0,80}\bsell up to\b)", pyre::I)
RX(ATM_TEXT_RX, R"(\bat[- ]the[- ]market offerings?\b|\bsales agreement\b)", pyre::I)
RX(NEGATIVE_RX, R"(\b(completes?|completed|files?|filed|regains? compliance|timely filed)\b[^.;]{0,40}\b(annual report|20-F|10-K)\b)", pyre::I)
RX(NT_ANNUAL_RX, R"(\bNT ?(10-K|20-F)\b)", pyre::NONE)
RX(BANKRUPTCY_RX, R"(\b(files?|filing|filed|enters?|entered|seeks?|emerg\w*)\b[^.;]{0,30}\bchapter\s*(11|7)\b|\bchapter\s*(11|7)\s+(bankruptcy|protection|petition|proceedings?|case|filing)|\bfiles? for bankruptcy|bankruptcy protection|voluntary petition|\bitem 1\.03\b)", pyre::I)
RX(GOING_CONCERN_RX, R"(\bgoing[- ]concern\b)", pyre::I)
RX(GOING_CONCERN_NEG, R"(\b(remov|alleviat|eliminat|resolv)\w*\b[^.;]{0,40}going[- ]concern|no longer[^.;]{0,30}going[- ]concern)", pyre::I)
RX(DELISTING_RX, R"(\bdelisting (notice|determination)|\bitem 3\.01\b|\b(to|will) be delisted|\bsuspension and delisting|\bnotice of delisting)", pyre::I)
RX(EXCH1, R"(\b(nasdaq|nyse)\b)", pyre::I)
RX(EXCH2, R"(\b(notice|letter|notification)\b)", pyre::I)
RX(EXCH3, R"(deficien\w*|non-?compliance|minimum (bid|share) price|delist\w*|listing rule|continued listing)", pyre::I)
RX(COMPLIANCE_RX, R"(\bregain\w* compliance\b)", pyre::I)
RX(AUDITOR_RX, R"(\bauditor\b[^.;]{0,20}\b(resign\w*|quits?|dismiss\w*|chang\w*)|\bchange (of|in) (the )?(independent )?(registered public )?(accounting firm|auditors?)|\bdismiss\w*\b[^.;]{0,80}\b(auditors?|independent registered public accounting firm)|\bitem 4\.01\b)", pyre::I)
RX(SCRIPT_RX, R"(<(script|style)[^>]*>.*?</\1>)", pyre::I | pyre::S)
RX(TAG_RX, R"(<[^>]+>)", pyre::NONE)
#undef RX

inline const std::vector<std::string> &ANNUAL_FORMS() { static const std::vector<std::string> v{"10-K", "20-F", "10-K/A", "20-F/A", "10-KT", "20-FR"}; return v; }
inline const std::vector<std::string> &SHELF_FORMS() { static const std::vector<std::string> v{"S-3", "F-3", "S-3ASR", "F-3ASR", "S-3/A", "F-3/A", "EFFECT"}; return v; }
inline const std::vector<std::string> &TEXT_FORMS() { static const std::vector<std::string> v{"6-K", "8-K", "6-K/A", "8-K/A"}; return v; }
inline bool in(const std::vector<std::string> &v, const std::string &x) { return std::find(v.begin(), v.end(), x) != v.end(); }

// byte offset -> code point index, and back (Python slices count code points)
inline size_t cp_index(const std::vector<size_t> &st, size_t byte) { return size_t(std::lower_bound(st.begin(), st.end(), byte) - st.begin()); }

// The first share capital increase / reverse split statement that is not hedged ('' when none)
inline std::string share_hit(const std::string &text) {
    auto st = news_gate::cp_starts(text);
    size_t ncp = st.size() - 1;
    for(const auto &m : SHARE_RX().finditer(text)) {
        size_t a = cp_index(st, m.start), b = cp_index(st, m.end);
        size_t from = a >= 120 ? a - 120 : 0, to = std::min(ncp, b + 60);
        std::string ctx = text.substr(st[from], st[to] - st[from]);
        if(!HEDGE_RX().test(ctx)) return m.group(0);
    }
    return "";
}

inline std::vector<std::string> distress_flags(const std::string &t) {
    std::vector<std::string> out;
    if(BANKRUPTCY_RX().test(t)) out.push_back("bankruptcy");
    if(GOING_CONCERN_RX().test(t) && !GOING_CONCERN_NEG().test(t)) out.push_back("going_concern");
    if((DELISTING_RX().test(t) || (EXCH1().test(t) && EXCH2().test(t) && EXCH3().test(t))) && !COMPLIANCE_RX().test(t)) out.push_back("delisting");
    if(AUDITOR_RX().test(t)) out.push_back("auditor_change");
    return out;
}

using FK = std::pair<std::string, std::string>;     // (flag, kind)

inline std::vector<FK> headline_flags(const std::string &t) {
    std::vector<FK> out;
    if(LATE_QUARTERLY_RX().test(t)) out.push_back({"late_filing", "quarterly"});
    else if(LATE_ANNUAL_RX().test(t) && (NT_ANNUAL_RX().test(t) || !NEGATIVE_RX().test(t))) out.push_back({"late_filing", "annual"});
    else if(LATE_GENERIC_RX().test(t)) out.push_back({"late_filing", "annual"});
    if(!share_hit(t).empty()) out.push_back({"share_capital", ""});
    if(ATM_RX().test(t)) out.push_back({"atm", ""});
    for(auto &f : distress_flags(t)) out.push_back({f, ""});
    return out;
}

inline std::vector<std::string> text_flags(const std::string &form_in, const std::string &text) {
    std::string form = pyjson::py_upper(form_in);
    std::vector<std::string> out;
    if(form.rfind("424B", 0) == 0) {
        if(ATM_TEXT_RX().test(text)) out.push_back("atm");
    } else if(in(TEXT_FORMS(), form)) {
        if(!share_hit(text).empty()) out.push_back("share_capital");
        if(ATM_RX().test(text)) out.push_back("atm");
        for(auto &f : distress_flags(text)) if(f == "bankruptcy" || f == "auditor_change") out.push_back(f);
    }
    return out;
}

// _day: date.fromisoformat(str(v)[:10]) as days, else none
inline std::optional<long long> day_of(const J &v) {
    std::string s = news_gate::cp_slice(py_str(v), 0, 10);
    static const std::regex re(R"(^\d{4}-?\d{2}-?\d{2}$)");
    long long us;
    if(!std::regex_match(s, re) || !human::from_iso(s, us, false)) return std::nullopt;
    return news_gate::floordiv(us, 86400000000LL);
}

inline long long cp_len(const J &v) {
    if(v.is_array() || v.is_object()) return (long long)v.size();
    if(v.is_string()) return (long long)news_gate::cp_starts(v.get<std::string>()).size() - 1;
    if(v.is_null() || (v.is_boolean() && !v.get<bool>()) || (v.is_number() && fnum(v, "n") == 0)) return 0;
    throw RuleError("TypeError: object has no len()");
}

// Not a market-wide roundup: a short symbols list, or the title naming the ticker or the company
inline bool relevant(const J &item, const std::string &ticker, const std::vector<std::string> &names) {
    if(py_truthy(get(item, "manual"))) return true;
    J nj = item.contains("symbols_n") ? item.at("symbols_n") : J();
    long long n = nj.is_null() ? cp_len(py_truthy(get(item, "symbols")) ? item.at("symbols") : J::array()) : (long long)fnum(nj, "n");
    if(n && n <= MAX_SYMBOLS) return true;
    std::string title = py_truthy(get(item, "title")) ? py_str(get(item, "title")) : "";
    Regex t("(?<![A-Za-z])" + pyre::escape(pyjson::py_upper(ticker)) + "(?![A-Za-z])");
    if(t.test(title)) return true;
    for(const auto &nm : names) {
        if(nm.empty()) continue;
        Regex r("\\b" + pyre::escape(nm) + "\\b", pyre::I);
        if(r.test(title)) return true;
    }
    return false;
}

// The distinctive first word of each company name
inline std::vector<std::string> company_words(const std::vector<std::string> &names) {
    static const Regex word("[A-Za-z][A-Za-z&'-]+");
    static const std::set<std::string> skip{"the", "corp", "holdings", "group", "international", "limited", "global", "technologies", "technology", "inc."};
    std::vector<std::string> out;
    for(const auto &nm : names)
        for(const auto &m : word.finditer(nm)) {
            std::string w = m.group(0);
            if(news_gate::cp_starts(w).size() - 1 >= 4 && !skip.count(lower(w))) { out.push_back(w); break; }
        }
    std::vector<std::string> uniq;
    for(auto &w : out) if(!in(uniq, w)) uniq.push_back(w);
    return uniq;
}

inline const std::map<std::string, FK> &CATEGORIES() {
    static const std::map<std::string, FK> m = {
        {"late_filing", {"late_filing", "annual"}}, {"late_annual_filing", {"late_filing", "annual"}},
        {"late_quarterly_filing", {"late_filing", "quarterly"}}, {"authorized_share_increase", {"share_capital", ""}},
        {"share_capital_increase", {"share_capital", ""}}, {"reverse_split", {"share_capital", ""}}, {"atm", {"atm", ""}},
        {"atm_program", {"atm", ""}}, {"shelf", {"shelf", ""}}, {"bankruptcy", {"bankruptcy", ""}}, {"going_concern", {"going_concern", ""}},
        {"delisting", {"delisting", ""}}, {"delisting_notice", {"delisting", ""}}, {"auditor_change", {"auditor_change", ""}}};
    return m;
}

inline std::vector<std::string> str_list(const J &v) {
    std::vector<std::string> out;
    if(v.is_array()) for(const auto &x : v) out.push_back(py_str(x));
    return out;
}

// [{flag, date, what[, kind]}] for the ticker on today from headlines and EDGAR filings (dates 'YYYY-MM-DD')
inline J evaluate(const std::string &ticker, long long today, const J &headlines, const J &filings_in, bool edgar_ok,
                  const std::vector<std::string> &names) {
    auto words = company_words(names);
    std::map<std::string, J> found;
    auto add = [&](const std::string &flag, long long day, const std::string &what, const std::string &kind = "") {
        auto it = found.find(flag);
        bool better = it == found.end();
        if(!better) {
            bool pa = eq(it->second, "kind", "annual");
            long long pd = it->second["_d"].get<long long>();
            bool na = kind == "annual";
            better = (na != pa) ? na : day > pd;
        }
        if(better) {
            J f = J{{"flag", flag}, {"date", civil_date(day)}, {"what", news_gate::cp_slice(what, 0, 80)}};
            if(!kind.empty()) f["kind"] = kind;
            f["_d"] = day;
            found[flag] = f;
        }
    };
    struct Fl { J f; long long d; };
    std::vector<Fl> filings;
    if(py_truthy(filings_in))
        for(const auto &f : filings_in) {
            auto d = day_of(get(f, "date"));
            if(d && *d <= today) filings.push_back({f, *d});
        }
    std::vector<long long> annual_filed;
    for(auto &f : filings) if(in(ANNUAL_FORMS(), pyjson::py_upper(py_truthy(get(f.f, "form")) ? py_str(get(f.f, "form")) : ""))) annual_filed.push_back(f.d);
    std::sort(annual_filed.begin(), annual_filed.end());
    auto late_annual = [&](long long day, const std::string &what) {
        if(today - day > ANNUAL_LOOKBACK_DAYS) return;
        std::optional<long long> after;
        for(long long d : annual_filed) if(d >= day) { after = d; break; }
        if(after && edgar_ok && today - *after > ANNUAL_CLEAR_DAYS) return;
        add("late_filing", day, what + (after ? ", filed " + civil_date(*after) : std::string(", not filed yet")), "annual");
    };
    for(auto &fl : filings) {
        std::string form = pyjson::py_upper(py_truthy(get(fl.f, "form")) ? py_str(get(fl.f, "form")) : "");
        long long d = fl.d, age = today - d;
        if(form == "NT 10-K" || form == "NT 20-F" || form == "NT 10-K/A" || form == "NT 20-F/A") late_annual(d, form);
        else if((form == "NT 10-Q" || form == "NT 10-Q/A") && age <= QUARTERLY_DAYS) add("late_filing", d, form, "quarterly");
        if(in(SHELF_FORMS(), form) && age <= SHELF_DAYS) add("shelf", d, form);
        if(py_truthy(get(fl.f, "flags")))
            for(const auto &x : fl.f.at("flags")) {
                std::string f = py_str(x);
                if(f == "share_capital" && age <= SHARE_DAYS) add(f, d, form + " share capital / reverse split");
                else if(f == "atm" && age <= ATM_DAYS) add(f, d, form + " at the market");
                else if(extra_days(f) >= 0 && age <= extra_days(f)) {
                    std::string w = f;
                    std::replace(w.begin(), w.end(), '_', ' ');
                    add(f, d, form + " text: " + w);
                }
            }
        if(py_truthy(get(fl.f, "items")))
            for(const auto &x : fl.f.at("items")) {
                std::string it = strip(py_str(x)), f = item_flag(it);
                if(!f.empty() && age <= extra_days(f)) add(f, d, form + " item " + py_str(x));
            }
    }
    std::optional<long long> regained;
    if(py_truthy(headlines))
        for(const auto &h : headlines) {
            std::string title = py_truthy(get(h, "title")) ? py_str(get(h, "title")) : "";
            if(!COMPLIANCE_RX().test(title) || !relevant(h, ticker, words)) continue;
            auto d = day_of(get(h, "date"));
            if(d && *d <= today && (!regained || *d > *regained)) regained = d;
        }
    if(py_truthy(headlines))
        for(const auto &h : headlines) {
            auto d = day_of(get(h, "date"));
            if(!d || *d > today || !relevant(h, ticker, words)) continue;
            long long age = today - *d;
            std::string title = pyre::join_ws(py_truthy(get(h, "title")) ? py_str(get(h, "title")) : "");
            auto hits = headline_flags(title);
            std::string cat = lower(py_truthy(get(h, "category")) ? py_str(get(h, "category")) : "");
            auto ci = CATEGORIES().find(cat);
            if(ci != CATEGORIES().end() && std::find(hits.begin(), hits.end(), ci->second) == hits.end()) hits.push_back(ci->second);
            for(auto &fk : hits) {
                const std::string &flag = fk.first, &kind = fk.second;
                if(flag == "shelf" && age <= SHELF_DAYS) add(flag, *d, title);
                else if(flag == "late_filing") {
                    if(kind == "quarterly") { if(age <= QUARTERLY_DAYS) add(flag, *d, title, "quarterly"); }
                    else late_annual(*d, title);
                } else if(flag == "share_capital" && age <= SHARE_DAYS) add(flag, *d, title);
                else if(flag == "atm" && age <= ATM_DAYS) add(flag, *d, title);
                else if(extra_days(flag) >= 0 && age <= extra_days(flag)) add(flag, *d, title);
            }
        }
    if(found.count("delisting") && regained && *regained >= found["delisting"]["_d"].get<long long>()) found.erase("delisting");
    J out = J::array();
    for(const auto &k : FLAGS())
        if(found.count(k)) { J f = found[k]; f.erase("_d"); out.push_back(f); }
    return out;
}

inline std::vector<std::string> reasons(const J &flags) {
    std::vector<std::string> out;
    for(const auto &f : flags) out.push_back("hard: " + py_str(f.at("flag")) + " " + py_str(f.at("date")) + " " + py_str(f.at("what")));
    return out;
}

inline std::vector<std::string> split_sep(const std::string &s, const std::string &sep) {
    std::vector<std::string> out;
    size_t a = 0;
    while(true) {
        size_t b = s.find(sep, a);
        if(b == std::string::npos) { out.push_back(s.substr(a)); break; }
        out.push_back(s.substr(a, b - a));
        a = b + sep.size();
    }
    return out;
}

// The row with the flags in its toxicity score (+points each, at most 100) and Toxicity_Reasons
inline J apply(const J &row, const J &flags, bool unknown = false, double points = FLAG_POINTS) {
    long long tox = 0;
    const J &tj = get(row, "Toxicity");
    if(py_truthy(tj)) {
        double f;
        if(tj.is_number() || tj.is_boolean()) tox = (long long)reg::to_float(tj, "tox");
        else if(tj.is_string() && reg::py_float_str(tj.get<std::string>(), f)) tox = (long long)f;
    }
    std::string prev = py_truthy(get(row, "Toxicity_Reasons")) ? py_str(get(row, "Toxicity_Reasons")) : "";
    std::vector<std::string> why;
    long long hard_prev = 0;
    for(auto &w : split_sep(prev, "; ")) {
        if(!w.empty() && w.rfind("hard", 0) != 0) why.push_back(w);
        if(w.rfind("hard: ", 0) == 0) hard_prev++;
    }
    for(auto &w : reasons(flags)) why.push_back(w);
    if(unknown) why.push_back("hard flags unknown (no source answered)");
    double base = double(tox) - points * double(hard_prev);
    double v = std::max(0.0, base) + points * double(flags.size());
    J out = row.is_object() ? row : J::object();
    out["Toxicity"] = (long long)std::min(100.0, v);
    std::string w;
    for(size_t i = 0; i < why.size(); i++) w += (i ? "; " : "") + why[i];
    out["Toxicity_Reasons"] = w;
    J names = J::array();
    for(const auto &f : flags) names.push_back(f.at("flag"));
    out["Toxicity_Hard_Flags"] = names;
    return out;
}

// float(str(v).replace(',', '')) (NaN kept), else none
inline Opt fnan(const J &v) {
    std::string s = py_str(v), t;
    for(char c : s) if(c != ',') t += c;
    double x;
    if(!reg::py_float_str(t, x)) return Opt();
    return x;
}

inline std::string risky_when_unknown(const J &row) {
    for(const char *k : {"Buy_Start", "Price", "Close", "Reference_Price"}) {
        Opt p = fnan(get(row, k));
        if(p && *p != 0.0 && *p > 0) {
            if(*p < 1) return "price " + fmt_g(*p) + " under $1";
            break;
        }
    }
    std::string country = strip(py_truthy(get(row, "Country")) ? py_str(get(row, "Country")) : "");
    std::string cl = lower(country), cu = upper(country);
    if(!country.empty() && !(cl == "nan" || cl == "none" || cl == "null" || cl == "-") && !(cu == "USA" || cu == "US" || cu == "UNITED STATES"))
        return "non-US (" + country + ")";
    return "";
}

inline std::string sym_file(const std::string &ticker, const char *keep = "A-Z0-9.\\-^") {
    (void)keep;
    std::string t = pyjson::py_upper(ticker), name;
    for(char c : t) name += ((c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '.' || c == '-' || c == '^') ? c : '_';
    return name;
}

// The news database's items for the ticker as headlines
inline J local_headlines(const std::string &news_root, const std::string &ticker) {
    try {
        std::string name = sym_file(ticker);
        J doc = pyjson::read_json((news_gate::news_tree(news_root, "by_symbol") / (name + ".json")).string());
        std::map<std::string, std::string> cats;
        std::vector<std::string> cases;
        std::error_code ec;
        fs::path lc = fs::path(news_root) / "learn_cases";
        if(fs::is_directory(lc, ec))
            for(const auto &e : fs::directory_iterator(lc, ec)) {
                std::string n = e.path().filename().string(), suf = "_" + name + ".json";
                if(n.size() >= suf.size() && n.compare(n.size() - suf.size(), suf.size(), suf) == 0) cases.push_back(e.path().string());
            }
        std::sort(cases.begin(), cases.end());
        for(const auto &c : cases) {
            try {
                J d = pyjson::read_json(c);
                const J &items = get(d, "items_added");
                if(py_truthy(items))
                    for(const auto &x : items)
                        if(x.is_object() && py_truthy(get(x, "id")) && py_truthy(get(x, "category"))) cats[news_gate::idkey(x.at("id"))] = py_str(x.at("category"));
            } catch(...) {
                continue;
            }
        }
        J out = J::array();
        const J &items = get(doc, "items");
        if(!py_truthy(items)) return out;
        for(const auto &i : items) {
            if(!i.is_object()) continue;
            J extra = get(i, "extra").is_object() ? i.at("extra") : J::object();
            if(!py_truthy(get(extra, "category")) && cats.count(news_gate::idkey(get(i, "id")))) extra["category"] = cats[news_gate::idkey(get(i, "id"))];
            const J &apis = get(i, "apis");
            bool in_apis = false;
            if(py_truthy(apis)) {
                if(apis.is_array()) { for(auto &a : apis) if(a == J("manual")) in_apis = true; }
                else if(apis.is_string()) in_apis = apis.get<std::string>().find("manual") != std::string::npos;
                else if(apis.is_object()) in_apis = apis.contains("manual");
            }
            bool manual = py_truthy(get(extra, "manual")) || in_apis || eq(i, "api", "manual");
            std::string time = py_truthy(get(i, "time")) ? py_str(get(i, "time")) : "";
            out.push_back(J{{"date", news_gate::cp_slice(time, 0, 10)}, {"time", time},
                            {"title", py_truthy(get(i, "title")) ? i.at("title") : J("")},
                            {"symbols_n", i.contains("symbols_n") && i.at("symbols_n").is_number() ? i.at("symbols_n")
                                          : J(cp_len(py_truthy(get(i, "symbols")) ? i.at("symbols") : J::array()))},   // 12/05: by_symbol keeps the count
                            {"source", manual ? "manual" : "news_db"}, {"manual", manual},
                            {"category", py_truthy(get(extra, "category")) ? py_str(get(extra, "category")) : ""}});
        }
        return out;
    } catch(...) {
        return J::array();
    }
}

// html.unescape
inline std::string html_unescape(const std::string &s) {
    if(s.find('&') == std::string::npos) return s;
    static const Regex ref(R"(&(#[0-9]+;?|#[xX][0-9a-fA-F]+;?|[^\t\n\f <&#;]{1,32};?))");
    static const std::map<long, uint32_t> invalid = {
        {0x00, 0xfffd}, {0x0d, 0x0d}, {0x80, 0x20ac}, {0x81, 0x81}, {0x82, 0x201a}, {0x83, 0x0192}, {0x84, 0x201e},
        {0x85, 0x2026}, {0x86, 0x2020}, {0x87, 0x2021}, {0x88, 0x02c6}, {0x89, 0x2030}, {0x8a, 0x0160}, {0x8b, 0x2039},
        {0x8c, 0x0152}, {0x8d, 0x8d}, {0x8e, 0x017d}, {0x8f, 0x8f}, {0x90, 0x90}, {0x91, 0x2018}, {0x92, 0x2019},
        {0x93, 0x201c}, {0x94, 0x201d}, {0x95, 0x2022}, {0x96, 0x2013}, {0x97, 0x2014}, {0x98, 0x02dc}, {0x99, 0x2122},
        {0x9a, 0x0161}, {0x9b, 0x203a}, {0x9c, 0x0153}, {0x9d, 0x9d}, {0x9e, 0x017e}, {0x9f, 0x0178}};
    auto invalid_cp = [](long c) {
        if((c >= 0x1 && c <= 0x8) || (c >= 0xe && c <= 0x1f) || (c >= 0x7f && c <= 0x9f) || (c >= 0xfdd0 && c <= 0xfdef)) return true;
        if(c == 0xb) return true;
        long low = c & 0xffff;
        return (low == 0xfffe || low == 0xffff) && c <= 0x10ffff;
    };
    std::string out;
    size_t last = 0;
    for(const auto &m : ref.finditer(s)) {
        out.append(s, last, m.start - last);
        last = m.end;
        std::string g = m.group(1);
        if(g[0] == '#') {
            long num;
            std::string digits = g.substr(1);
            if(!digits.empty() && digits.back() == ';') digits.pop_back();
            bool hex = !digits.empty() && (digits[0] == 'x' || digits[0] == 'X');
            try { num = std::stol(hex ? digits.substr(1) : digits, nullptr, hex ? 16 : 10); } catch(...) { num = 0x110000; }
            auto it = invalid.find(num);
            if(it != invalid.end()) { pyjson::put_utf8(out, it->second); continue; }
            if((num >= 0xD800 && num <= 0xDFFF) || num > 0x10FFFF) { out += "\xEF\xBF\xBD"; continue; }
            if(invalid_cp(num)) continue;
            pyjson::put_utf8(out, (char32_t)num);
            continue;
        }
        const auto &tab = html5::raw();
        auto it = tab.find(g);
        if(it != tab.end()) { out += it->second; continue; }
        bool done = false;
        auto st = news_gate::cp_starts(g);
        for(size_t x = st.size() - 2; x > 1; x--) {             // the longest known prefix
            auto p = tab.find(g.substr(0, st[x]));
            if(p != tab.end()) { out += p->second + g.substr(st[x]); done = true; break; }
        }
        if(!done) out += "&" + g;
    }
    out.append(s, last, std::string::npos);
    return out;
}

// _plain: a filing's HTML as plain text
inline std::string plain(const std::string &body) {
    std::string t = SCRIPT_RX().sub(" ", news_gate::utf8_replace(body));
    return pyre::join_ws(html_unescape(TAG_RX().sub(" ", t)));
}

// The company's EDGAR business / mailing address country and state of incorporation as list row fields
inline J edgar_geo(const J &data) {
    J out = J::object();
    try {
        J addr = py_truthy(get(data, "addresses")) ? data.at("addresses") : J::object();
        for(auto kk : {std::pair<const char *, const char *>{"business", "EDGAR_Business_Country"}, {"mailing", "EDGAR_Mail_Country"}}) {
            J a = py_truthy(get(addr, kk.first)) ? addr.at(kk.first) : J::object();
            J v = py_truthy(get(a, "stateOrCountryDescription")) ? a.at("stateOrCountryDescription") : get(a, "stateOrCountry");
            const J &fl = get(a, "isForeignLocation");
            if((fl.is_number() && fnum(fl, "f") == 0) || (fl.is_boolean() && !fl.get<bool>())) v = "US";
            if(py_truthy(v)) out[kk.second] = py_str(v);
        }
        J inc = py_truthy(get(data, "stateOfIncorporationDescription")) ? data.at("stateOfIncorporationDescription") : get(data, "stateOfIncorporation");
        if(py_truthy(inc)) out["EDGAR_Inc_State"] = py_str(inc);
    } catch(...) {
    }
    return out;
}

// merge_split: Yahoo's fundamentals with Alpaca's last reverse split (when it is at least as recent)
inline J merge_split(const J &fund_in, const J &split_result) {
    J fund = py_truthy(fund_in) ? fund_in : J::object();
    J sr = py_truthy(split_result) ? split_result : J::object();
    J a = py_truthy(get(sr, "ok")) ? (py_truthy(get(sr, "fund")) ? sr.at("fund") : J::object()) : J::object();
    std::string ad = news_gate::cp_slice(strip(py_truthy(get(a, "Last_Split_Date")) ? py_str(get(a, "Last_Split_Date")) : ""), 0, 10);
    if(ad.empty()) return fund;
    std::string yd = news_gate::cp_slice(strip(py_truthy(get(fund, "Last_Split_Date")) ? py_str(get(fund, "Last_Split_Date")) : ""), 0, 10);
    if(lower(yd) == "nan" || lower(yd) == "none") yd = "";
    if(yd.empty() || ad >= yd) {
        fund["Last_Split_Date"] = ad;
        fund["Last_Split_Factor"] = get(a, "Last_Split_Factor");
    }
    return fund;
}

inline Opt price_of(const J &row) {
    for(const char *k : {"Price", "Close", "Buy_Start", "Reference_Price"}) {
        Opt p = tox_flags::f(get(row, k));
        if(p && *p != 0.0 && *p > 0) return p;
    }
    return Opt();
}

inline J daily_fully_bearish(const J &daily, Opt price) {
    try {
        if(!py_truthy(daily) || !price || *price == 0.0 || daily.size() < 50) return J::object();
        htf::HB b;
        Col c;
        for(const auto &r : daily) {
            double h = fnum(r[1], "h"), l = fnum(r[2], "l"), cl = fnum(r[3], "c");
            b.push(0, NaN, h, l, cl, NaN);
            c.push_back(cl);
        }
        size_t n = c.size();
        double ema20 = ewm_span(c, 20)[n - 1];
        double sma50 = htf::pd_mean(c, n - 50, n);
        Opt sma200 = n >= 200 ? Opt(htf::pd_mean(c, n - 200, n)) : Opt();
        auto ps = htf::psar(b);
        if(ps.second == 0) return J::object();
        double sar = ps.first, p = *price;
        bool bear = p < ema20 && p < sma50 && (!sma200 || p < *sma200) && sar > p;
        return J{{"bearish", bear}, {"ema20", py_round(ema20, 4)}, {"sma50", py_round(sma50, 4)},
                 {"sma200", sma200 ? J(py_round(*sma200, 4)) : J()}, {"sar", py_round(sar, 4)}};
    } catch(...) {
        return J::object();
    }
}

inline J distressed(const J &row, const J &flags, const J &bearish, long long today) {
    J comps = J::array();
    Opt price = price_of(row);
    Opt hi = price ? toxicity::high52(row, price) : Opt();
    std::string split = toxicity::reverse_split(row, today);
    if((hi && *hi != 0.0 && price && *price < 0.05 * *hi) || (!split.empty() && split != "?")) comps.push_back("collapse_or_reverse_split");
    Opt eps = tox_flags::f(get(row, "EPS_TTM"));
    if(eps && *eps < 0 && price && std::fabs(*eps) > *price) comps.push_back("eps_loss_over_price");
    std::set<std::string> names;
    bool late = false;
    if(py_truthy(flags))
        for(const auto &f : flags) {
            names.insert(f.is_object() ? py_str(f.at("flag")) : py_str(f));
            if(f.is_object() && eq(f, "flag", "late_filing") && !eq(f, "kind", "quarterly")) late = true;
        }
    if(late) comps.push_back("late_annual_report");
    Opt cap = tox_flags::f(get(row, "Market_Cap"));
    if(cap) { double c = *cap < 1e5 ? *cap * 1e6 : *cap; if(0 < c && c < 5e6) comps.push_back("market_cap_under_5m"); }
    if(names.count("share_capital") || names.count("atm")) comps.push_back("share_increase_or_atm");
    if(py_truthy(bearish)) comps.push_back("daily_fully_bearish");
    return J{{"fired", comps.size() >= 3}, {"components", comps}};
}

inline std::vector<std::string> session_only_reasons(const J &row, const J &flags, bool distressed_, bool daily_bearish, const std::string &china) {
    std::vector<std::string> out;
    if(!china.empty()) out.push_back("china small cap");
    Opt eps = tox_flags::f(get(row, "EPS_TTM"));
    Opt price = price_of(row);
    if(eps && *eps < 0 && price && std::fabs(*eps) > *price) out.push_back("EPS " + fmt_g(*eps) + " larger than the price " + fmt_g(*price));
    if(py_truthy(flags)) {
        std::string s;
        bool first = true;
        for(const auto &f : flags) { s += (first ? "" : ", ") + (f.is_object() ? py_str(f.at("flag")) : py_str(f)); first = false; }
        out.push_back("hard flags: " + s);
    }
    if(distressed_) out.push_back("distressed");
    if(daily_bearish) out.push_back("daily bearish");
    return out;
}

inline J features(const J &row) {
    Opt fl = tox_flags::f(get(row, "Float_Shares"));
    if(!fl || *fl == 0.0) fl = tox_flags::f(get(row, "Shares_Float"));
    Opt vol = tox_flags::f(get(row, "Session_Volume"));
    if(!vol || *vol == 0.0) vol = tox_flags::f(get(row, "Volume"));
    Opt adv = tox_flags::f(get(row, "Avg_Volume_3M"));
    bool f_ok = fl && *fl != 0.0;
    return J{{"float", opt_json(fl)}, {"volume", opt_json(vol)},
             {"turnover_pct", (f_ok && vol && *vol != 0.0) ? J(py_round(100 * *vol / *fl, 1)) : J()},
             {"adv3m_float_x", (f_ok && adv && *adv != 0.0) ? J(py_round(*adv / *fl, 2)) : J()}};
}

inline void shorts_watch(const std::string &data_root, const std::string &ticker, const std::string &day, const J &components, const J &price,
                         const std::string &kind = "distressed", const J &extra = J::object()) {
    try {
        fs::path p = fs::path(data_root) / "shorts" / "watch.jsonl";
        fs::create_directories(p.parent_path());
        std::string key = "\"day\": \"" + day + "\", \"symbol\": \"" + ticker + "\", \"kind\": \"" + kind + "\"";
        std::string text;
        if(csv::read_text(p.string(), text) && text.find(key) != std::string::npos) return;
        J rec = J{{"day", day}, {"symbol", ticker}, {"kind", kind}, {"components", components}, {"price", price}};
        for(auto it = extra.begin(); it != extra.end(); ++it) rec[it.key()] = it.value();
        rec["source"] = "tox_flags";
        char tb[32];
        time_t now = ::time(nullptr);
        struct tm lt;
        localtime_r(&now, &lt);
        strftime(tb, sizeof tb, "%Y-%m-%dT%H:%M:%S", &lt);
        rec["time"] = tb;
        std::ofstream f(p, std::ios::app | std::ios::binary);
        f << dumps_compact(rec) << "\n";
    } catch(...) {
    }
}

inline bool halt_today(const std::string &news_root, const std::string &ticker, const std::string &day) {
    try {
        J doc = pyjson::read_json((news_gate::news_tree(news_root, "by_symbol") / (sym_file(ticker) + ".json")).string());
        const J &items = get(doc, "items");
        if(!py_truthy(items)) return false;
        for(const auto &i : items)
            if(i.is_object() && eq(i, "kind", "halt") && news_gate::cp_slice(py_truthy(get(i, "time")) ? py_str(get(i, "time")) : "", 0, 10) == day) return true;
    } catch(...) {
    }
    return false;
}

// ---- the checker (the per-ticker pull with its cache)

using Source = std::function<J(const std::string &ticker, long long today)>;

// An error a source raises with Python's exception class name (a note reads "<type>: <message>", as Checker._run)
struct SourceError : std::runtime_error {
    std::string type;
    SourceError(std::string t, const std::string &m) : std::runtime_error(m), type(std::move(t)) {}
};

class Checker {
public:
    Checker(const std::string &news_root, std::vector<std::pair<std::string, Source>> sources, double wait = WAIT_SEC,
            double cache_sec = CACHE_SEC, std::function<double()> clock = nullptr)
        : root_(news_root), sources_(std::move(sources)), wait_(wait), cache_sec_(cache_sec), clock_(std::move(clock)) {
        cache_dir_ = news_gate::news_tree(root_, "tox_flags").string();
        if(!clock_) clock_ = [] { return std::chrono::duration<double>(std::chrono::system_clock::now().time_since_epoch()).count(); };
    }
    ~Checker() { for(auto &kv : pending_) if(kv.second.valid()) kv.second.wait(); }

    // docs: {key: flags}, kept for good
    J &docs() {
        std::lock_guard<std::mutex> g(lock_);
        if(!docs_loaded_) {
            try { docs_ = pyjson::read_json((fs::path(cache_dir_) / "docs.json").string()); } catch(...) { docs_ = J::object(); }
            docs_loaded_ = true;
        }
        return docs_;
    }
    void save_docs() {
        std::lock_guard<std::mutex> g(lock_);
        write((fs::path(cache_dir_) / "docs.json").string(), docs_.is_null() ? J::object() : docs_);
    }

    J check(const std::string &ticker, long long today) {
        try {
            return check_(pyjson::py_upper(ticker), today);
        } catch(const std::exception &e) {
            return J{{"flags", J::array()}, {"unknown", true}, {"answered", J::array()},
                     {"failed", J{{"all", news_gate::cp_slice(e.what(), 0, 100)}}}, {"names", J::array()}};
        }
    }

    std::string cache_dir() const { return cache_dir_; }

private:
    std::string root_, cache_dir_;
    std::vector<std::pair<std::string, Source>> sources_;
    double wait_, cache_sec_;
    std::function<double()> clock_;
    std::mutex lock_;
    J docs_;
    bool docs_loaded_ = false;
    std::map<std::string, std::shared_future<J>> pending_;

    void write(const std::string &path, const J &doc) {
        try {
            fs::create_directories(fs::path(path).parent_path());
            std::ostringstream id;
            id << std::this_thread::get_id();
            std::string tmp = path.substr(0, path.size() - 5) + "." + std::to_string(::getpid()) + "." + id.str() + ".tmp";
            {
                std::ofstream f(tmp, std::ios::binary | std::ios::trunc);
                f << dumps_compact(doc);
            }
            fs::rename(tmp, path);
        } catch(...) {
        }
    }
    std::string cache_file(const std::string &ticker) const {
        std::string t = pyjson::py_upper(ticker), name;
        for(char c : t) name += ((c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '.' || c == '^' || c == '-') ? c : '_';
        return (fs::path(cache_dir_) / (name + ".json")).string();
    }
    J cached(const std::string &ticker) {
        try { J d = pyjson::read_json(cache_file(ticker)); return d.is_object() ? d : J::object(); } catch(...) { return J::object(); }
    }
    void store(const std::string &ticker, const std::string &name, const J &result) {
        std::lock_guard<std::mutex> g(lock_);
        J doc = cached(ticker);
        J r = result.is_object() ? result : J::object();
        r["time"] = clock_();
        doc[name] = r;
        write(cache_file(ticker), doc);
    }
    J run(const std::string &ticker, const std::string &name, const Source &src, long long today) {
        J result;
        try {
            result = src(ticker, today);
        } catch(const SourceError &e) {
            result = J{{"ok", false}, {"note", e.type + ": " + news_gate::cp_slice(e.what(), 0, 100)}};
        } catch(const std::exception &e) {
            result = J{{"ok", false}, {"note", "RuntimeError: " + news_gate::cp_slice(e.what(), 0, 100)}};
        }
        store(ticker, name, result);
        return result;
    }

    J check_(const std::string &ticker, long long today) {
        J cache = cached(ticker);
        double now = clock_();
        std::vector<std::pair<std::string, J>> results;
        std::vector<std::pair<std::string, std::shared_future<J>>> futures;
        for(const auto &src : sources_) {
            const std::string &name = src.first;
            const J &c = get(cache, name);
            if(py_truthy(c) && now - (py_truthy(get(c, "time")) ? fnum(c.at("time"), "time") : 0.0) < cache_sec_) {
                results.push_back({name, c});
                continue;
            }
            std::shared_future<J> fut;
            {
                std::lock_guard<std::mutex> g(lock_);
                std::string key = ticker + "\x1f" + name;
                auto it = pending_.find(key);
                bool done = it == pending_.end() || it->second.wait_for(std::chrono::seconds(0)) == std::future_status::ready;
                if(done) {
                    Source s = src.second;
                    pending_[key] = std::async(std::launch::async, [this, ticker, name, s, today] { return run(ticker, name, s, today); }).share();
                }
                fut = pending_[key];
            }
            futures.push_back({name, fut});
        }
        auto deadline = std::chrono::steady_clock::now() + std::chrono::duration<double>(wait_);
        for(auto &f : futures) f.second.wait_until(deadline);
        for(auto &f : futures) {
            if(f.second.wait_for(std::chrono::seconds(0)) == std::future_status::ready) {
                try { results.push_back({f.first, f.second.get()}); }
                catch(const std::exception &e) { results.push_back({f.first, J{{"ok", false}, {"note", news_gate::cp_slice(e.what(), 0, 100)}}}); }
            } else if(py_truthy(get(get(cache, f.first), "ok"))) results.push_back({f.first, cache.at(f.first)});
        }
        auto res = [&](const char *n) -> J { for(auto &r : results) if(r.first == n) return r.second; return J(); };
        J fy = res("yahoo_info");
        J fund = merge_split(py_truthy(get(fy, "fund")) ? fy.at("fund") : J::object(), res("alpaca_splits"));
        J dl = res("daily");
        J daily = py_truthy(get(dl, "daily")) ? dl.at("daily") : J::array();
        auto data_source = [](const std::string &n) { return n == "yahoo_info" || n == "alpaca_splits" || n == "daily"; };
        std::vector<std::string> answered;
        for(auto &r : results) if(py_truthy(get(r.second, "ok")) && !data_source(r.first)) answered.push_back(r.first);
        J failed = J::object();
        for(const auto &s : sources_) {
            if(data_source(s.first) || in(answered, s.first)) continue;
            J r = res(s.first.c_str());
            const J &note = get(r, "note");
            failed[s.first] = py_truthy(note) ? note : J("no answer in time");
        }
        J headlines = local_headlines(root_, ticker);
        for(auto &n : answered) {
            J rn = res(n.c_str());
            const J &h = get(rn, "headlines");
            if(py_truthy(h)) for(const auto &x : h) headlines.push_back(x);
        }
        J ed = res("edgar");
        if(!ed.is_object()) ed = J::object();
        auto names = str_list(get(ed, "names"));
        J flags = evaluate(ticker, today, headlines, py_truthy(get(ed, "filings")) ? ed.at("filings") : J::array(), py_truthy(get(ed, "ok")), names);
        auto words = company_words(names);
        J rel = J::array();
        for(const auto &x : headlines) if(relevant(x, ticker, words)) rel.push_back(x);
        J ans = J::array();
        for(auto &a : answered) ans.push_back(a);
        J nm = J::array();
        for(auto &x : names) nm.push_back(x);
        return J{{"flags", flags}, {"unknown", answered.empty()}, {"answered", ans}, {"failed", failed}, {"names", nm}, {"fund", fund},
                 {"daily", daily}, {"geo", py_truthy(get(ed, "geo")) ? ed.at("geo") : J::object()}, {"headlines", rel}};
    }
};

// _utc: an item time (Z / an offset) or a naive US Eastern time, as UTC seconds; none when it is no time
inline Opt utc_of(const J &v) {
    std::string s = strip(py_str(v));
    size_t z = s.find('Z');
    if(z != std::string::npos) s = s.substr(0, z) + "+00:00" + s.substr(z + 1);
    long long us;
    if(!human::from_iso(s, us, false)) return Opt();
    double secs = double(us) / 1e6;
    static const std::regex tz(R"(([+-]\d{2}(:?\d{2}(:?\d{2})?)?)$)");
    std::smatch m;
    std::string tail = s.size() > 10 ? s.substr(10) : "";
    if(std::regex_search(tail, m, tz)) {
        std::string dg;
        for(char ch : m[1].str()) if(std::isdigit((unsigned char)ch)) dg += ch;
        double off = std::stoi(dg.substr(0, 2)) * 3600.0 + (dg.size() >= 4 ? std::stoi(dg.substr(2, 2)) * 60.0 : 0) + (dg.size() >= 6 ? std::stoi(dg.substr(4, 2)) : 0);
        return secs - (m[1].str()[0] == '-' ? -off : off);
    }
    return flatten_price::et_to_utc(secs);
}

// str(pd.Timestamp) of a zone-aware US Eastern time: 'YYYY-MM-DD HH:MM:SS-05:00'
inline std::string ts_et_str(double et) {
    std::string s = secs_iso(et);
    s[10] = ' ';
    double off = (et - flatten_price::et_to_utc(et)) / 3600;
    char b[16];
    std::snprintf(b, sizeof b, "%+03d:00", (int)off);
    return s + b;
}

struct PreBuyInputs {
    std::string news_root;
    Checker *chk = nullptr;
    J threshold;                 // a number or null
    bool night = false;
    J points;                    // toxicity points or null
    J daily_bearish;             // true / false / null
    std::optional<Frame> bars;   // today's minute bars (else the bar cache, read by the caller's bars_fn)
    std::function<std::optional<Frame>()> bars_fn;
    bool is_long = true;
    std::function<J(const std::string &)> borrow_fn;
    bool china_no_long = false;
    std::function<J(const std::string &)> facts_fn;     // finviz_facts(news_root, ticker)
};

// pre_buy_toxicity: (reason - non-empty means no buy, info); now: naive US Eastern text
inline std::pair<std::string, J> pre_buy_toxicity(const std::string &ticker_in, const J &row_in, const std::string &now, PreBuyInputs &in) {
    J row = py_truthy(row_in) ? row_in : J::object();
    J info = J{{"headlines", J::array()}, {"fresh_headline_24h", false}, {"flags", J::array()}, {"flag_details", J::array()}, {"unknown", true},
               {"sources_ok", J::array()}, {"sources_failed", J::object()}, {"float", nullptr}, {"turnover_pct", nullptr}, {"adv3m_float_x", nullptr},
               {"session_only", false}, {"session_only_reason", ""}, {"session_only_reasons", J::array()}, {"fundamentals", J::object()},
               {"hard_flags", J::array()}, {"distressed", J{{"fired", false}, {"components", J::array()}}}, {"daily", J::object()},
               {"spike_at", nullptr}, {"borrow", nullptr}, {"china_small_cap", ""}, {"size_factor", 1.0}, {"tox_components", J::object()},
               {"tox_score", 0}, {"toxicity", get(row, "Toxicity")},
               {"toxicity_reasons", py_truthy(get(row, "Toxicity_Reasons")) ? get(row, "Toxicity_Reasons") : J("")}, {"row", row}};
    std::string ticker = pyjson::py_upper(ticker_in);
    try {
        Opt now_utc = utc_of(J(now));
        long long today = mtf::day_of(entry_discipline::naive_et(now));
        std::string day = civil_date(today);
        J res = in.chk->check(ticker, today);
        J fin = in.facts_fn ? in.facts_fn(ticker) : J::object();
        J full = enrich(row, fin, py_truthy(get(res, "fund")) ? res.at("fund") : J::object());
        full = enrich(full, py_truthy(get(res, "geo")) ? res.at("geo") : J::object(), J::object());
        J pts = toxicity::points_from(J());
        if(py_truthy(in.points)) for(auto it = in.points.begin(); it != in.points.end(); ++it) pts[it.key()] = it.value();
        std::string text = py_truthy(get(full, "Latest_News")) ? py_str(get(full, "Latest_News")) : "";
        auto comps = toxicity::components(full, text, today, pts);
        std::string risky = py_truthy(get(res, "unknown")) ? risky_when_unknown(full) : "";
        if(!risky.empty() && fnum(pts["unknown"], "unknown") != 0.0)
            comps.push_back({"unknown", fnum(pts["unknown"], "unknown"), "no news / EDGAR answer in " + fmt_g(WAIT_SEC) + " s (" + risky + ")"});
        J soft = J::object();
        std::vector<std::string> order;
        for(auto &c : comps) {
            if(!soft.contains(c.name)) { soft[c.name] = c.points; order.push_back(c.name); }
            else soft[c.name] = soft[c.name].get<double>() + c.points;
        }
        std::vector<double> sv;
        for(auto &n : order) sv.push_back(soft[n].get<double>());
        double total = sv.empty() ? 0.0 : py_sum(sv);
        long long score = (long long)std::max(0.0, std::min(100.0, total));
        std::string why;
        for(size_t i = 0; i < comps.size(); i++) why += (i ? "; " : "") + comps[i].why;
        full["Toxicity"] = score;
        full["Toxicity_Reasons"] = why;
        const J &flags = res.at("flags");
        J out = apply(full, flags, py_truthy(get(res, "unknown")), fnum(pts["hard_flag"], "hard_flag"));
        Opt price = price_of(out);
        J dctx = daily_fully_bearish(get(res, "daily"), price);
        J bear = !in.daily_bearish.is_null() ? in.daily_bearish : get(dctx, "bearish");
        J dis = distressed(out, flags, bear, today);
        J hard = J::array();
        for(const auto &f : flags) hard.push_back(f.at("flag"));
        std::string spike;
        if(py_truthy(dis["fired"]) || !hard.empty()) {
            std::optional<Frame> bars = in.bars;
            if(!bars && in.bars_fn) { try { bars = in.bars_fn(); } catch(...) { bars.reset(); } }
            const J &daily = get(res, "daily");
            J prev = py_truthy(daily) ? daily.back()[3] : J();
            J pc = py_truthy(get(out, "Prev_Close")) ? out.at("Prev_Close") : prev;
            long long k = bars ? first_spike(*bars, pc, get(out, "Avg_Volume_3M")) : -1;
            if(k >= 0) {
                double et = iso_secs(bars->t[(size_t)k]);
                double st = flatten_price::et_to_utc(et);
                if(now_utc && st <= *now_utc) { hard.push_back("distressed_post_spike_lock"); spike = ts_et_str(et); }
            }
        }
        J borrow;
        bool bankrupt = false;
        for(const auto &f : flags) if(eq(f, "flag", "bankruptcy")) bankrupt = true;
        if(py_truthy(dis["fired"]) || bankrupt) {
            try { borrow = in.borrow_fn ? in.borrow_fn(ticker) : J(); if(!py_truthy(borrow)) borrow = J(); } catch(...) { borrow = J(); }
        }
        std::string data_root = fs::path(in.news_root).parent_path().string();
        J pj = price ? J(*price) : J();
        if(py_truthy(dis["fired"])) shorts_watch(data_root, ticker, day, dis["components"], pj, "distressed", J{{"borrow", borrow}});
        bool bk_today = false;
        for(const auto &f : flags) if(eq(f, "flag", "bankruptcy") && py_str(f.at("date")) == day) bk_today = true;
        if(bk_today)
            shorts_watch(data_root, ticker, day, J::array({"bankruptcy"}), pj, "bankruptcy_filing_day",
                         J{{"halt_risk", halt_today(in.news_root, ticker, day)}, {"borrow", borrow}, {"design", "first_spike_short + post-spike lock"}});
        std::string china = toxicity::china_small_cap(out);
        if(!china.empty() && in.china_no_long) hard.push_back("china_small_cap");
        auto sos = session_only_reasons(out, flags, py_truthy(dis["fired"]), py_truthy(in.daily_bearish.is_null() ? get(dctx, "bearish") : in.daily_bearish) && in.is_long,
                                        !in.china_no_long ? china : "");
        std::string so;
        for(size_t i = 0; i < sos.size(); i++) so += (i ? "; " : "") + sos[i];
        out["Session_Only"] = so;
        std::vector<std::pair<double, J>> heads;
        if(py_truthy(get(res, "headlines")))
            for(const auto &x : res.at("headlines")) {
                J tv = py_truthy(get(x, "time")) ? get(x, "time") : get(x, "date");
                Opt t = utc_of(tv);
                if(t && now_utc && *t <= *now_utc + 300)
                    heads.push_back({*t, J{{"time", news_gate::iso_z((long long)std::floor(*t))}, {"source", py_truthy(get(x, "source")) ? get(x, "source") : J("")},
                                           {"title", pyre::join_ws(py_truthy(get(x, "title")) ? py_str(get(x, "title")) : "")}}});
            }
        std::stable_sort(heads.begin(), heads.end(), [](const auto &a, const auto &b) { return a.first > b.first; });
        std::set<std::string> seen;
        J uniq = J::array();
        bool fresh = false;
        for(auto &h : heads) {
            std::string key = lower(py_str(h.second.at("title")));
            if(seen.count(key)) continue;
            seen.insert(key);
            uniq.push_back(h.second);
            if(*now_utc - h.first <= 24 * 3600) fresh = true;
        }
        J fd = J::array();
        for(const auto &f : flags) fd.push_back(f);
        J fundamentals = fin.is_object() ? fin : J::object();
        if(py_truthy(get(res, "fund"))) for(auto it = res.at("fund").begin(); it != res.at("fund").end(); ++it) fundamentals[it.key()] = it.value();
        J daily_info = dctx;
        if(!in.daily_bearish.is_null()) daily_info["bearish_from_mtf"] = in.daily_bearish;
        J sosj = J::array();
        for(auto &x : sos) sosj.push_back(x);
        J fl = J::array();
        for(const auto &f : flags) fl.push_back(f.at("flag"));
        info["headlines"] = uniq;
        info["fresh_headline_24h"] = fresh;
        info["flags"] = fl;
        info["flag_details"] = fd;
        info["unknown"] = py_truthy(get(res, "unknown"));
        info["sources_ok"] = py_truthy(get(res, "answered")) ? res.at("answered") : J::array();
        info["sources_failed"] = py_truthy(get(res, "failed")) ? res.at("failed") : J::object();
        info["toxicity"] = get(out, "Toxicity");
        info["toxicity_reasons"] = py_truthy(get(out, "Toxicity_Reasons")) ? out.at("Toxicity_Reasons") : J("");
        info["row"] = out;
        info["session_only"] = !so.empty();
        info["session_only_reason"] = so;
        info["fundamentals"] = fundamentals;
        info["hard_flags"] = hard;
        info["tox_components"] = soft;
        info["tox_score"] = score;
        info["session_only_reasons"] = sosj;
        info["distressed"] = dis;
        info["daily"] = daily_info;
        info["spike_at"] = spike.empty() ? J() : J(spike);
        info["borrow"] = borrow;
        info["china_small_cap"] = china;
        info["size_factor"] = (!china.empty() && !in.china_no_long) ? 0.5 : 1.0;
        J ft = features(out);
        for(auto it = ft.begin(); it != ft.end(); ++it) info[it.key()] = it.value();
        if(!spike.empty()) return {"distressed_post_spike_lock (spike at " + spike + ": no long or short for the rest of the day)", info};
        if(!china.empty() && in.china_no_long) return {"china_small_cap: " + china + " (no long; toxicity " + py_str(out["Toxicity"]) + ")", info};
        if(!flags.empty()) {
            std::string s = "toxicity " + py_str(out["Toxicity"]) + " hard flags: ";
            for(size_t i = 0; i < flags.size(); i++)
                s += (i ? "; " : "") + py_str(flags[i].at("flag")) + " " + py_str(flags[i].at("date")) + " " + py_str(flags[i].at("what"));
            return {s, info};
        }
        if(!in.threshold.is_null() && (py_truthy(out["Toxicity"]) ? fnum(out["Toxicity"], "t") : 0.0) >= fnum(in.threshold, "threshold"))
            return {"toxicity " + py_str(out["Toxicity"]) + " at or over " + fmt_g(fnum(in.threshold, "threshold")) + " (" + py_str(get(out, "Toxicity_Reasons")) + ")", info};
        if(in.night && !so.empty()) return {"session only (" + so + "): never bought overnight", info};
        return {"", info};
    } catch(const std::exception &e) {
        if(std::getenv("OSA_TOX_DEBUG")) std::fprintf(stderr, "pre-buy toxicity failed: %s\n", e.what());
        return {"", info};
    }
}

}  // namespace tox_flags
}  // namespace otr

#endif
