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

// ----------------------------------------------------------- //
// cal_sources.h: the calendar branch's sources (the port of
// osa_public osa_news/calendar/sources.py): the official US
// schedules (FOMC, BEA, Census pages), BLS's schedule as saved by
// a person, Finnhub's earnings and economic calendars, FRED's
// release dates and actuals. Each parser takes the page / answer
// and returns raw entries (json objects, see cal_entries.h). The
// page parsers follow the DEV regular expressions match for match
// (written out by hand: std::regex is not safe on 100 KB pages).
// ----------------------------------------------------------- //
#ifndef OSA_NEWS_CALENDAR_SOURCES_H
#define OSA_NEWS_CALENDAR_SOURCES_H

#include <algorithm>
#include <ctime>
#include <dirent.h>
#include <fstream>
#include <functional>
#include <map>
#include <sstream>
#include <string>
#include <tuple>
#include <utility>
#include <vector>

#include "cal_json.h"

namespace osa::newscal {

static const char *USER_AGENT = "OSA-calendar/1.0 (economic calendar reader; a few requests a day)";
static const char *FOMC_URL = "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm";   // public-endpoint: Federal Reserve
static const char *BEA_URL = "https://www.bea.gov/news/schedule";   // public-endpoint: BEA
static const char *CENSUS_URL = "https://www.census.gov/economic-indicators/calendar-listview.html";   // public-endpoint: Census Bureau
static const char *EARNINGS_URL = "https://finnhub.io/api/v1/calendar/earnings";   // public-endpoint: Finnhub
static const char *FRED_URL = "https://api.stlouisfed.org/fred";   // public-endpoint: FRED
static const char *ECONOMIC_URL = "https://finnhub.io/api/v1/calendar/economic";   // public-endpoint: Finnhub
// the key store records (names only; osa never holds a key value: the live fetcher fills a "{key:<field>}" placeholder)
static const char *EARNINGS_KEY_RECORD = "news/finnhub", *EARNINGS_KEY_FIELD = "token";
static const char *FRED_KEY_RECORD = "news/fred", *FRED_KEY_FIELD = "api_key";
// every source of a fetch, in order (the old OSA's ALL)
inline const std::vector<std::string> &calendar_sources() {
  static const std::vector<std::string> v = {"fomc", "bea", "census", "bls_file", "finnhub", "finnhub_economic", "fred"};
  return v;
}
// the source a provider chain entry stands for: the earnings + economic calendar API (the rest are the official
// schedules, polled beside the chain)
inline bool chain_source(const std::string &name) { return name == "finnhub" || name == "finnhub_economic"; }
// the provider's economic call: not on every plan, and the official schedules stand without it (A410)
inline bool economic_source(const std::string &name) { return name == "finnhub_economic"; }
// the provider chain name (etc/providers.json service "calendar") this build can read
inline bool chain_provider_readable(const std::string &provider) { return provider == "finnhub"; }
static const char *FOMC_SERIES = "DFEDTARU";

// The feed probe (`osa_services providers check --probe`, docs/data_providers.md "The feed probe"): the one small
// read-only request of a calendar source on `day` (YYYY-MM-DD). Keys stay placeholders ("{key:<field>}") the live
// fetcher fills from key_record; no value is ever held here. false for a source with no live read (bls_file: a
// saved file) or an unknown name. The economic calendar endpoint is not probed (not on the current API plan).
struct ProbeRequest {
  std::string url, key_record;
  std::vector<std::pair<std::string, std::string>> headers, params;
};
inline bool probe_request(const std::string &name, const std::string &day, ProbeRequest &out) {
  out = ProbeRequest{};
  out.headers = {{"User-Agent", USER_AGENT}};
  if(name == "fomc") out.url = FOMC_URL;
  else if(name == "bea") out.url = BEA_URL;
  else if(name == "census") out.url = CENSUS_URL;
  else if(chain_provider_readable(name)) {   // the chain's calendar API: today's earnings only
    out.url = EARNINGS_URL;
    out.headers.push_back({"X-Finnhub-Token", std::string("{key:") + EARNINGS_KEY_FIELD + "}"});
    out.params = {{"from", day}, {"to", day}};
    out.key_record = EARNINGS_KEY_RECORD;
  } else if(name == "fred") {   // one series' metadata
    out.url = std::string(FRED_URL) + "/series";
    out.params = {{"series_id", FOMC_SERIES}, {"api_key", std::string("{key:") + FRED_KEY_FIELD + "}"}, {"file_type", "json"}};
    out.key_record = FRED_KEY_RECORD;
  } else return false;
  return true;
}

// the API answered 403: the key's plan does not include this endpoint
struct NotOnPlan : std::runtime_error { using std::runtime_error::runtime_error; };
// a failed request (httpget.HttpError): status 0 = no answer
struct HttpError : std::runtime_error {
  int status;
  HttpError(const std::string &m, int s) : std::runtime_error(m), status(s) {}
};

// ---------------------------------------------------------------- dates and times (the process runs on ET)
struct Date { int y = 0, m = 0, d = 0; };
inline bool leap(int y) { return (y % 4 == 0 && y % 100 != 0) || y % 400 == 0; }
inline int mdays(int y, int m) { static const int n[] = {31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31}; return m == 2 && leap(y) ? 29 : n[m - 1]; }
inline Date make_date(int y, int m, int d) {          // datetime.date(y, m, d): ValueError on a bad one
  if(y < 1 || y > 9999) throw ValueErr("year " + std::to_string(y) + " is out of range");
  if(m < 1 || m > 12) throw ValueErr("month must be in 1..12");
  if(d < 1 || d > mdays(y, m)) throw ValueErr("day is out of range for month");
  return Date{y, m, d};
}
inline std::string iso(const Date &d) { char b[16]; snprintf(b, sizeof b, "%04d-%02d-%02d", d.y, d.m, d.d); return b; }
inline int64_t days_from_civil(const Date &d) { struct tm t{}; t.tm_year = d.y - 1900; t.tm_mon = d.m - 1; t.tm_mday = d.d; t.tm_hour = 12; return (int64_t)timegm(&t) / 86400; }
inline Date civil(int64_t n) { time_t x = (time_t)(n * 86400 + 43200); struct tm t; gmtime_r(&x, &t); return Date{t.tm_year + 1900, t.tm_mon + 1, t.tm_mday}; }
inline Date add_days(const Date &d, int64_t n) { return civil(days_from_civil(d) + n); }
// date.fromisoformat for the YYYY-MM-DD form (ValueError otherwise)
inline Date parse_iso_date(const std::string &s) {
  if(s.size() == 10 && s[4] == '-' && s[7] == '-') {
    bool ok = true;
    for(int i : {0, 1, 2, 3, 5, 6, 8, 9}) if(!isdig(s[i])) ok = false;
    if(ok) return make_date(atoi(s.substr(0, 4).c_str()), atoi(s.substr(5, 2).c_str()), atoi(s.substr(8, 2).c_str()));
  }
  if(s.size() == 8 && std::all_of(s.begin(), s.end(), isdig))
    return make_date(atoi(s.substr(0, 4).c_str()), atoi(s.substr(4, 2).c_str()), atoi(s.substr(6, 2).c_str()));
  throw ValueErr("Invalid isoformat string: '" + s + "'");
}
// an ET wall time -> epoch seconds (the process TZ is America/New_York)
inline int64_t et_epoch(const Date &d, int h, int mi) {
  struct tm t{};
  t.tm_year = d.y - 1900; t.tm_mon = d.m - 1; t.tm_mday = d.d; t.tm_hour = h; t.tm_min = mi; t.tm_isdst = -1;
  return (int64_t)mktime(&t);
}
inline struct tm et_tm(int64_t epoch) { time_t x = (time_t)epoch; struct tm t; localtime_r(&x, &t); return t; }
inline std::string utc_stamp(int64_t epoch) {     // %Y-%m-%dT%H:%M:%SZ
  time_t x = (time_t)epoch; struct tm t; gmtime_r(&x, &t);
  char b[32]; strftime(b, sizeof b, "%Y-%m-%dT%H:%M:%SZ", &t); return b;
}
// _utc(): '%Y-%m-%dT%H:%M:%SZ' -> epoch (ValueErr otherwise)
inline int64_t parse_utc(const std::string &s) {
  int y, mo, d, h, mi, se;
  char z = 0;
  if(s.size() != 20 || sscanf(s.c_str(), "%4d-%2d-%2dT%2d:%2d:%2d%c", &y, &mo, &d, &h, &mi, &se, &z) != 7 || z != 'Z')
    throw ValueErr("time data '" + s + "' does not match format '%Y-%m-%dT%H:%M:%SZ'");
  make_date(y, mo, d);
  struct tm t{}; t.tm_year = y - 1900; t.tm_mon = mo - 1; t.tm_mday = d; t.tm_hour = h; t.tm_min = mi; t.tm_sec = se;
  return (int64_t)timegm(&t);
}

static const char *MONTH_NAMES[] = {"january", "february", "march", "april", "may", "june", "july", "august",
                                    "september", "october", "november", "december"};
inline int month_of(const std::string &name) {       // MONTHS.get(name.strip().lower(), 0)
  std::string n = ascii_lower(py_strip(name));
  for(int i = 0; i < 12; i++) if(n == MONTH_NAMES[i]) return i + 1;
  return 0;
}

// _time: re.search(r'(\d{1,2}):(\d{2})\s*([AP])\.?M', s, re.I) -> (h, m)
inline std::optional<std::pair<int, int>> parse_time12(const std::string &s) {
  for(size_t p = 0; p < s.size(); p++) {
    if(!isdig(s[p])) continue;
    for(int nd = 2; nd >= 1; nd--) {
      size_t q = p;
      int k = 0;
      while(k < nd && q < s.size() && isdig(s[q])) q++, k++;
      if(k != nd) continue;
      if(q >= s.size() || s[q] != ':') continue;
      if(q + 2 >= s.size() || !isdig(s[q + 1]) || !isdig(s[q + 2])) continue;
      size_t r = skip_ws(s, q + 3);
      if(r >= s.size()) continue;
      char ap = (char)std::toupper((unsigned char)s[r]);
      if(ap != 'A' && ap != 'P') continue;
      r++;
      if(r < s.size() && s[r] == '.') {
        if(r + 1 < s.size() && (s[r + 1] == 'M' || s[r + 1] == 'm')) r += 2;
        else continue;
      } else if(r < s.size() && (s[r] == 'M' || s[r] == 'm')) r++;
      else continue;
      int h = atoi(s.substr(p, nd).c_str()) % 12, mi = atoi(s.substr(q + 1, 2).c_str());
      if(ap == 'P') h += 12;
      return std::make_pair(h, mi);
    }
  }
  return std::nullopt;
}
inline std::string hhmm(int h, int m) { char b[8]; snprintf(b, sizeof b, "%02d:%02d", h, m); return b; }

// ---------------------------------------------------------------- importance (a fixed table)
inline std::string importance(const std::string &name) {
  static const char *HIGH[] = {"fomc rate decision", "consumer price index", "employment situation", "gdp",
                               "gross domestic product", "personal income and outlays", "retail", "advance monthly sales"};
  static const char *MEDIUM[] = {"producer price index", "job openings", "jolts", "residential construction", "housing starts",
                                 "durable goods", "advance report on durable", "manufacturers' shipments", "international trade",
                                 "construction spending", "new residential sales", "fomc minutes", "business inventories",
                                 "wholesale trade"};
  std::string n = ascii_lower(name);
  for(auto h : HIGH) if(n.find(h) != std::string::npos) return "high";
  for(auto m : MEDIUM) if(n.find(m) != std::string::npos) return "medium";
  return "low";
}

// ---------------------------------------------------------------- the Federal Reserve: FOMC
inline json parse_fomc(const std::string &page) {
  json out = json::array();
  static const std::string MARK = " FOMC Meetings</a></h4>";
  // the year headers: 4 digits right before the marker
  std::vector<std::pair<size_t, size_t>> heads;      // (match start, body start)
  for(size_t p = page.find(MARK); p != std::string::npos; p = page.find(MARK, p + 1)) {
    if(p >= 4 && isdig(page[p - 4]) && isdig(page[p - 3]) && isdig(page[p - 2]) && isdig(page[p - 1]))
      heads.push_back({p - 4, p + MARK.size()});
  }
  for(size_t hi = 0; hi < heads.size(); hi++) {
    int year = atoi(page.substr(heads[hi].first, 4).c_str());
    size_t bend = hi + 1 < heads.size() ? heads[hi + 1].first : (ends_with(page, "\n") ? page.size() - 1 : page.size());
    if(bend < heads[hi].second) bend = heads[hi].second;
    std::string body = page.substr(heads[hi].second, bend - heads[hi].second);
    static const std::string MON = "fomc-meeting__month", DIVC = "</div>", DATE = "<div class=\"fomc-meeting__date";
    size_t from = 0;
    while(true) {
      size_t p = body.find(MON, from);
      if(p == std::string::npos) break;
      size_t gt = body.find('>', p + MON.size());
      bool matched = false;
      size_t g1a = 0, g1b = 0, g2a = 0, g2b = 0, g3a = 0, g3b = 0;
      if(gt != std::string::npos) {
        g1a = gt + 1;
        for(size_t d = body.find(DIVC, g1a); d != std::string::npos; d = body.find(DIVC, d + 1)) {
          size_t q = skip_ws(body, d + DIVC.size());
          if(!starts_with(body, DATE, q)) continue;
          size_t gt2 = body.find('>', q + DATE.size());
          if(gt2 == std::string::npos) continue;
          size_t d2 = body.find(DIVC, gt2 + 1);
          if(d2 == std::string::npos) continue;
          g1b = d; g2a = gt2 + 1; g2b = d2; g3a = d2 + DIVC.size();
          size_t nm = body.find(MON, g3a);
          g3b = nm == std::string::npos ? (ends_with(body, "\n") ? body.size() - 1 : body.size()) : nm;
          if(g3b < g3a) g3b = g3a;
          matched = true;
          break;
        }
      }
      if(!matched) { from = p + 1; continue; }
      from = g3b > p ? g3b : p + 1;
      std::string month = html_text(body.substr(g1a, g1b - g1a)), dates = html_text(body.substr(g2a, g2b - g2a));
      std::string rest = body.substr(g3a, g3b - g3a);
      bool sep = dates.find('*') != std::string::npos;
      std::string nostar;
      for(char c : dates) if(c != '*') nostar += c;
      std::string ds = py_strip(nostar);
      // re.match(r'(\d{1,2})(?:-(\d{1,2}))?', ...)
      size_t i = 0;
      while(i < ds.size() && i < 2 && isdig(ds[i])) i++;
      if(i == 0) continue;
      int first = atoi(ds.substr(0, i).c_str()), last = first;
      if(i < ds.size() && ds[i] == '-' && i + 1 < ds.size() && isdig(ds[i + 1])) {
        size_t j = i + 1, k = 0;
        while(j < ds.size() && k < 2 && isdig(ds[j])) j++, k++;
        last = atoi(ds.substr(i + 1, k).c_str());
      }
      std::string last_month = month.substr(month.rfind('/') == std::string::npos ? 0 : month.rfind('/') + 1);
      int mo = month_of(last_month);
      if(!mo) continue;
      Date d = make_date(year, mo, last);
      std::string rtext = html_text(rest);
      bool notation = ascii_lower(rtext).find("notation") != std::string::npos ||
                      ascii_lower(month).find("unscheduled") != std::string::npos;
      out.push_back({{"kind", "central_bank"}, {"name", std::string("FOMC rate decision") + (sep ? " (with projections)" : "")},
                     {"agency", "Federal Reserve"}, {"day", iso(d)}, {"time_et", "14:00"}, {"time_firm", "confirmed"},
                     {"importance", "high"}, {"country", "US"}, {"source", "fomc"}, {"notation_vote", notation}});
      // re.search(r'Released ([A-Za-z]+) (\d{1,2}), (\d{4})', text)
      static const std::string REL = "Released ";
      for(size_t r = rtext.find(REL); r != std::string::npos; r = rtext.find(REL, r + 1)) {
        size_t a = r + REL.size(), b = a;
        while(b < rtext.size() && isalpha_a(rtext[b])) b++;
        if(b == a || b >= rtext.size() || rtext[b] != ' ') continue;
        size_t c = b + 1, e = c;
        while(e < rtext.size() && e - c < 2 && isdig(rtext[e])) e++;
        // \d{1,2} then ',': a third digit fails both lengths
        if(e == c || e >= rtext.size() || rtext[e] != ',') continue;
        if(e + 1 >= rtext.size() || rtext[e + 1] != ' ') continue;
        bool y4 = true;
        for(size_t k = e + 2; k < e + 6; k++) if(k >= rtext.size() || !isdig(rtext[k])) y4 = false;
        if(!y4) continue;
        int mm = month_of(rtext.substr(a, b - a));
        if(mm) {
          Date md = make_date(atoi(rtext.substr(e + 2, 4).c_str()), mm, atoi(rtext.substr(c, e - c).c_str()));
          out.push_back({{"kind", "central_bank"}, {"name", "FOMC minutes (" + month + " " + nostar + " meeting)"},
                         {"agency", "Federal Reserve"}, {"day", iso(md)}, {"time_et", "14:00"}, {"time_firm", "confirmed"},
                         {"importance", "medium"}, {"country", "US"}, {"source", "fomc"}});
        }
        break;
      }
    }
  }
  return out;
}

// ---------------------------------------------------------------- BEA
inline json parse_bea(const std::string &page, const Date &today) {
  json out = json::array();
  int year = today.y;
  for(size_t p = page.find("Year "); p != std::string::npos; p = page.find("Year ", p + 1)) {
    if(p + 9 <= page.size() && isdig(page[p + 5]) && isdig(page[p + 6]) && isdig(page[p + 7]) && isdig(page[p + 8])) {
      year = atoi(page.substr(p + 5, 4).c_str());
      break;
    }
  }
  int prev_month = 0;
  static const std::string TR = "<tr class=\"scheduled-releases-type-";
  size_t from = 0;
  while(true) {
    size_t p = page.find(TR, from);
    if(p == std::string::npos) break;
    size_t k = p + TR.size(), ks = k;
    while(k < page.size() && page[k] >= 'a' && page[k] <= 'z') k++;
    if(k == ks || !starts_with(page, "\">", k)) { from = p + 1; continue; }
    std::string kind = page.substr(ks, k - ks);
    size_t b0 = k + 2, b1 = page.find("</tr>", b0);
    if(b1 == std::string::npos) break;
    from = b1 + 5;
    if(kind == "article" || kind == "visual") continue;
    std::string body = page.substr(b0, b1 - b0);
    // release-date">([A-Za-z]+) (\d{1,2})<
    std::string mname; int dnum = 0; bool dm = false;
    static const std::string RD = "release-date\">";
    for(size_t q = body.find(RD); q != std::string::npos; q = body.find(RD, q + 1)) {
      size_t a = q + RD.size(), b = a;
      while(b < body.size() && isalpha_a(body[b])) b++;
      if(b == a || b >= body.size() || body[b] != ' ') continue;
      size_t c = b + 1, e = c;
      while(e < body.size() && e - c < 2 && isdig(body[e])) e++;
      if(e == c || e >= body.size() || body[e] != '<') continue;
      mname = body.substr(a, b - a); dnum = atoi(body.substr(c, e - c).c_str()); dm = true;
      break;
    }
    // text-muted">([^<]*)<
    std::string tm; bool has_tm = false;
    static const std::string TMU = "text-muted\">";
    for(size_t q = body.find(TMU); q != std::string::npos; q = body.find(TMU, q + 1)) {
      size_t a = q + TMU.size(), b = body.find('<', a);
      if(b == std::string::npos) continue;
      tm = body.substr(a, b - a); has_tm = true;
      break;
    }
    // release-title[^>]*>(.*?)</td>
    std::string title; bool has_title = false;
    for(size_t q = body.find("release-title"); q != std::string::npos; q = body.find("release-title", q + 1)) {
      size_t gt = body.find('>', q + 13);
      if(gt == std::string::npos) continue;
      size_t e = body.find("</td>", gt + 1);
      if(e == std::string::npos) continue;
      title = body.substr(gt + 1, e - gt - 1); has_title = true;
      break;
    }
    if(!dm || !has_title) continue;
    int month = month_of(mname);
    if(month < prev_month) year += 1;
    prev_month = month;
    auto t = parse_time12(has_tm ? tm : "");
    std::string name = html_text(title);
    Date d = make_date(year, month, dnum);
    out.push_back({{"kind", "macro_release"}, {"name", name}, {"agency", "BEA"}, {"day", iso(d)},
                   {"time_et", t ? hhmm(t->first, t->second) : ""}, {"time_firm", t ? "confirmed" : "date_only"},
                   {"importance", importance(name)}, {"country", "US"}, {"source", "bea"}});
  }
  return out;
}

// ---------------------------------------------------------------- Census
inline json parse_census(const std::string &page) {
  json out = json::array();
  static const std::string TR = "<tr height=\"20\">", TD = "<td height=\"20\">", KEY = "<td sorttable_customkey=\"",
                           CTD = "</td>", OTD = "<td>";
  size_t from = 0;
  while(true) {
    size_t p = page.find(TR, from);
    if(p == std::string::npos) break;
    bool matched = false;
    size_t g1a = 0, g1b = 0, kpos = 0, g3a = 0, g3b = 0, g4a = 0, g4b = 0, mend = 0;
    size_t q = skip_ws(page, p + TR.size());
    if(starts_with(page, TD, q)) {
      g1a = q + TD.size();
      for(size_t d1 = page.find(CTD, g1a); d1 != std::string::npos && !matched; d1 = page.find(CTD, d1 + 1)) {
        size_t r = skip_ws(page, d1 + CTD.size());
        if(!starts_with(page, KEY, r)) continue;
        size_t k = r + KEY.size(), kd = 0;
        while(kd < 12 && k + kd < page.size() && isdig(page[k + kd])) kd++;
        if(kd != 12 || !starts_with(page, "\">", k + 12)) continue;
        size_t x = k + 14;
        for(size_t d2 = page.find(CTD, x); d2 != std::string::npos; d2 = page.find(CTD, d2 + 1)) {
          size_t s = skip_ws(page, d2 + CTD.size());
          if(!starts_with(page, OTD, s)) continue;
          size_t a3 = s + OTD.size(), b3 = page.find('<', a3);
          if(b3 == std::string::npos || !starts_with(page, CTD, b3)) continue;
          size_t s2 = skip_ws(page, b3 + CTD.size());
          if(!starts_with(page, OTD, s2)) continue;
          size_t a4 = s2 + OTD.size(), b4 = page.find('<', a4);
          if(b4 == std::string::npos || !starts_with(page, CTD, b4)) continue;
          g1b = d1; kpos = k; g3a = a3; g3b = b3; g4a = a4; g4b = b4; mend = b4 + CTD.size();
          matched = true;
          break;
        }
      }
    }
    if(!matched) { from = p + 1; continue; }
    from = mend;
    std::string name = html_text(page.substr(g1a, g1b - g1a)), key = page.substr(kpos, 12);
    std::string t = page.substr(g3a, g3b - g3a), period = html_text(page.substr(g4a, g4b - g4a));
    Date d = make_date(atoi(key.substr(0, 4).c_str()), atoi(key.substr(4, 2).c_str()), atoi(key.substr(6, 2).c_str()));
    auto tt = parse_time12(t);
    out.push_back({{"kind", "macro_release"}, {"name", name}, {"agency", "Census"}, {"day", iso(d)},
                   {"time_et", tt ? hhmm(tt->first, tt->second) : ""}, {"time_firm", tt ? "confirmed" : "date_only"},
                   {"period", period}, {"importance", importance(name)}, {"country", "US"}, {"source", "census"}});
  }
  return out;
}

// ---------------------------------------------------------------- BLS (a saved schedule file, no request)
static const std::vector<std::pair<std::string, std::string>> BLS_PAGES = {
    {"cpi", "Consumer Price Index"}, {"ppi", "Producer Price Index"}, {"empsit", "Employment Situation"},
    {"jolts", "Job Openings and Labor Turnover Survey"}, {"eci", "Employment Cost Index"},
    {"prod", "Productivity and Costs"}, {"realer", "Real Earnings"}, {"ximpim", "U.S. Import and Export Price Indexes"}};

inline std::vector<std::string> ics_lines(const std::string &text) {
  std::string t;
  for(size_t i = 0; i < text.size(); i++) {
    if(text[i] == '\r' && i + 1 < text.size() && text[i + 1] == '\n') continue;
    t += text[i];
  }
  std::vector<std::string> out;
  size_t a = 0;
  while(true) {
    size_t b = t.find('\n', a);
    std::string line = t.substr(a, b == std::string::npos ? std::string::npos : b - a);
    if(!line.empty() && (line[0] == ' ' || line[0] == '\t') && !out.empty()) out.back() += line.substr(1);
    else out.push_back(line);
    if(b == std::string::npos) break;
    a = b + 1;
  }
  return out;
}

// _ics_time(params, value) -> (day, 'HH:MM' or '')
inline std::pair<std::string, std::string> ics_time(const std::string &params, const std::string &value) {
  // (\d{4})(\d\d)(\d\d)(T(\d\d)(\d\d)\d\d(Z?))?$
  std::string v = value;
  if(!v.empty() && v.back() == '\n') v.pop_back();
  auto digits = [&](size_t a, size_t n) { for(size_t i = a; i < a + n; i++) if(i >= v.size() || !isdig(v[i])) return false; return true; };
  if(!digits(0, 8)) return {"", ""};
  bool timed = false, z = false;
  if(v.size() == 8) timed = false;
  else if(v.size() >= 15 && v[8] == 'T' && digits(9, 6) && (v.size() == 15 || (v.size() == 16 && v[15] == 'Z'))) { timed = true; z = v.size() == 16; }
  else return {"", ""};
  Date d = make_date(atoi(v.substr(0, 4).c_str()), atoi(v.substr(4, 2).c_str()), atoi(v.substr(6, 2).c_str()));
  std::string up = ascii_upper(params);
  if(!timed || (up.find("VALUE=DATE") != std::string::npos && up.find("DATE-TIME") == std::string::npos)) return {iso(d), ""};
  int h = atoi(v.substr(9, 2).c_str()), mi = atoi(v.substr(11, 2).c_str());
  if(h > 23) throw ValueErr("hour must be in 0..23");
  if(mi > 59) throw ValueErr("minute must be in 0..59");
  if(z) {
    struct tm t{}; t.tm_year = d.y - 1900; t.tm_mon = d.m - 1; t.tm_mday = d.d; t.tm_hour = h; t.tm_min = mi;
    struct tm l = et_tm((int64_t)timegm(&t));
    return {iso(Date{l.tm_year + 1900, l.tm_mon + 1, l.tm_mday}), hhmm(l.tm_hour, l.tm_min)};
  }
  return {iso(d), hhmm(h, mi)};
}

// the period at the end of a BLS summary:
// \s+for\s+(([A-Z][a-z]+\s+)?\d{4}|[A-Z][a-z]+(\s+\d{4})?|(First|Second|Third|Fourth)\s+Quarter\s+\d{4})$
inline bool bls_period_rest(const std::string &s, size_t r) {
  auto word = [&](size_t i) -> size_t {         // [A-Z][a-z]+ -> end, or 0
    if(i >= s.size() || !(s[i] >= 'A' && s[i] <= 'Z')) return 0;
    size_t j = i + 1;
    while(j < s.size() && s[j] >= 'a' && s[j] <= 'z') j++;
    return j > i + 1 ? j : 0;
  };
  auto year_end = [&](size_t i) { return i + 4 == s.size() && isdig(s[i]) && isdig(s[i + 1]) && isdig(s[i + 2]) && isdig(s[i + 3]); };
  // alt 1
  if(year_end(r)) return true;
  if(size_t w = word(r)) { size_t k = skip_ws(s, w); if(k > w && year_end(k)) return true; }
  // alt 2
  if(size_t w = word(r)) {
    if(w == s.size()) return true;
    size_t k = skip_ws(s, w);
    if(k > w && year_end(k)) return true;
  }
  // alt 3
  for(const char *q : {"First", "Second", "Third", "Fourth"}) {
    std::string qs(q);
    if(!starts_with(s, qs, r)) continue;
    size_t k = skip_ws(s, r + qs.size());
    if(k == r + qs.size() || !starts_with(s, "Quarter", k)) continue;
    size_t k2 = skip_ws(s, k + 7);
    if(k2 > k + 7 && year_end(k2)) return true;
  }
  return false;
}

inline json parse_bls_ics(const std::string &text) {
  json out = json::array();
  bool in_ev = false;
  std::map<std::string, std::string> ev;
  std::pair<std::string, std::string> start;
  bool has_start = false;
  for(auto &line : ics_lines(text)) {
    if(starts_with(line, "BEGIN:VEVENT")) { in_ev = true; ev.clear(); has_start = false; }
    else if(starts_with(line, "END:VEVENT") && in_ev) {
      std::string name = ev.count("SUMMARY") ? ev["SUMMARY"] : "";
      for(auto rep : {std::make_pair(std::string("\\,"), std::string(",")), std::make_pair(std::string("\\;"), std::string(";"))}) {
        size_t p = 0;
        while((p = name.find(rep.first, p)) != std::string::npos) { name.replace(p, 2, rep.second); p += 1; }
      }
      name = py_strip(name);
      auto dt = has_start ? ics_time(start.first, start.second) : std::make_pair(std::string(), std::string());
      if(!name.empty() && !dt.first.empty()) {
        std::string period;
        // leftmost \s+for\s+ whose rest is a period to the end
        for(size_t i = 0, nx = 0; i < name.size(); i = nx) {
          { size_t j = i; uint32_t cp; utf8_next(name, j, cp); nx = j; }
          size_t w = ws_at(name, i);
          if(!w) continue;
          size_t f = skip_ws(name, i);
          if(!starts_with(name, "for", f)) continue;
          size_t r = skip_ws(name, f + 3);
          if(r == f + 3) continue;
          if(bls_period_rest(name, r)) { period = name.substr(r); name = py_strip(name.substr(0, i)); break; }
        }
        out.push_back({{"kind", "macro_release"}, {"name", name}, {"agency", "BLS"}, {"day", dt.first},
                       {"time_et", dt.second}, {"time_firm", dt.second.empty() ? "date_only" : "confirmed"},
                       {"period", period}, {"importance", importance(name)}, {"country", "US"}, {"source", "bls_file"}});
      }
      in_ev = false;
    } else if(in_ev && line.find(':') != std::string::npos) {
      size_t c = line.find(':');
      std::string head = line.substr(0, c), value = line.substr(c + 1);
      std::string key = head.substr(0, head.find(';')), params = head.find(';') == std::string::npos ? "" : head.substr(head.find(';') + 1);
      key = ascii_upper(key);
      if(key == "DTSTART") { start = {params, py_strip(value)}; has_start = true; }
      else ev[key] = value;
    }
  }
  return out;
}

// case-insensitive find of an ASCII literal
inline size_t ifind(const std::string &s, const std::string &lit, size_t from) {
  if(lit.empty()) return from;
  for(size_t i = from; i + lit.size() <= s.size(); i++) {
    size_t k = 0;
    while(k < lit.size() && std::tolower((unsigned char)s[i + k]) == std::tolower((unsigned char)lit[k])) k++;
    if(k == lit.size()) return i;
  }
  return std::string::npos;
}
// </t[dh]> (case-insensitive) from
inline size_t find_cell_close(const std::string &s, size_t from) {
  for(size_t i = ifind(s, "</t", from); i != std::string::npos; i = ifind(s, "</t", i + 1)) {
    if(i + 4 < s.size()) {
      char c = (char)std::tolower((unsigned char)s[i + 3]);
      if((c == 'd' || c == 'h') && s[i + 4] == '>') return i;
    }
  }
  return std::string::npos;
}

inline json parse_bls_page(const std::string &page, const std::string &release) {
  json out = json::array();
  size_t from = 0;
  while(true) {
    // <tr[^>]*>(.*?)</tr>
    size_t p = ifind(page, "<tr", from);
    if(p == std::string::npos) break;
    size_t gt = page.find('>', p + 3);
    if(gt == std::string::npos) break;
    size_t e = ifind(page, "</tr>", gt + 1);
    if(e == std::string::npos) break;
    from = e + 5;
    std::string row = page.substr(gt + 1, e - gt - 1);
    std::vector<std::string> cells;
    // <t[dh][^>]*>(.*?)</t[dh]>
    size_t cf = 0;
    while(true) {
      size_t c = std::string::npos;
      for(size_t i = ifind(row, "<t", cf); i != std::string::npos; i = ifind(row, "<t", i + 1)) {
        char ch = i + 2 < row.size() ? (char)std::tolower((unsigned char)row[i + 2]) : 0;
        if(ch == 'd' || ch == 'h') { c = i; break; }
      }
      if(c == std::string::npos) break;
      size_t cgt = row.find('>', c + 3);
      if(cgt == std::string::npos) break;
      size_t ce = find_cell_close(row, cgt + 1);
      if(ce == std::string::npos) { cf = c + 1; continue; }
      cells.push_back(html_text(row.substr(cgt + 1, ce - cgt - 1)));
      cf = ce + 5;
    }
    if(cells.size() < 2) continue;
    // ([A-Z][a-z]+)\.?\s+(\d{1,2}),\s+(\d{4})$
    size_t idx = 0;
    bool found = false;
    std::string mon; int dd = 0, yy = 0;
    for(size_t i = 0; i < cells.size() && !found; i++) {
      const std::string &c = cells[i];
      if(c.empty() || !(c[0] >= 'A' && c[0] <= 'Z')) continue;
      size_t j = 1;
      while(j < c.size() && c[j] >= 'a' && c[j] <= 'z') j++;
      if(j == 1) continue;
      size_t k = j;
      if(k < c.size() && c[k] == '.') k++;
      size_t k2 = skip_ws(c, k);
      if(k2 == k) continue;
      size_t a = k2, b = a;
      while(b < c.size() && b - a < 2 && isdig(c[b])) b++;
      if(b == a || b >= c.size() || c[b] != ',') continue;
      size_t y0 = skip_ws(c, b + 1);
      if(y0 == b + 1) continue;
      std::string tail = c.substr(y0);
      if(!tail.empty() && tail.back() == '\n') tail.pop_back();
      if(tail.size() != 4 || !std::all_of(tail.begin(), tail.end(), isdig)) continue;
      idx = i; found = true; mon = ascii_lower(c.substr(0, j)); dd = atoi(c.substr(a, b - a).c_str()); yy = atoi(tail.c_str());
    }
    if(!found) continue;
    std::string full;
    std::string pre = mon.substr(0, 3);
    for(auto m : MONTH_NAMES) if(starts_with(std::string(m), pre)) { full = m; break; }
    if(full.empty()) continue;
    Date d = make_date(yy, month_of(full), dd);
    std::optional<std::pair<int, int>> tt;
    for(size_t i = idx + 1; i < cells.size(); i++) if((tt = parse_time12(cells[i]))) break;
    std::string period = idx > 0 ? cells[0] : "";
    out.push_back({{"kind", "macro_release"}, {"name", release}, {"agency", "BLS"}, {"day", iso(d)},
                   {"time_et", tt ? hhmm(tt->first, tt->second) : ""}, {"time_firm", tt ? "confirmed" : "date_only"},
                   {"period", period}, {"importance", importance(release)}, {"country", "US"}, {"source", "bls_file"}});
  }
  return out;
}

inline json read_bls_files(const std::string &folder) {
  json out = json::array();
  std::vector<std::string> names;
  DIR *dp = opendir(folder.c_str());
  if(!dp) return out;
  while(struct dirent *de = readdir(dp)) {
    std::string n = de->d_name;
    if(n != "." && n != "..") names.push_back(n);
  }
  closedir(dp);
  std::sort(names.begin(), names.end());
  for(auto &n : names) {
    std::string path = folder + "/" + n, low = ascii_lower(n);
    std::ifstream h(path, std::ios::binary);
    if(!h) continue;
    std::stringstream ss;
    ss << h.rdbuf();
    if(h.bad()) continue;
    std::string text = utf8_ignore(ss.str());
    auto add = [&](const json &a) { for(auto &x : a) out.push_back(x); };
    std::string stem = low.substr(0, low.rfind('.') == std::string::npos ? low.size() : low.rfind('.'));
    if(starts_with(low, "bls") && ends_with(low, ".ics")) add(parse_bls_ics(text));
    else if(ends_with(low, ".htm") || ends_with(low, ".html")) {
      for(auto &bp : BLS_PAGES) if(bp.first == stem) { add(parse_bls_page(text, bp.second)); break; }
    }
  }
  return out;
}

// ---------------------------------------------------------------- Finnhub earnings
inline bool is_iso_day(const std::string &d) {
  return d.size() == 10 && isdig(d[0]) && isdig(d[1]) && isdig(d[2]) && isdig(d[3]) && d[4] == '-' && isdig(d[5]) &&
         isdig(d[6]) && d[7] == '-' && isdig(d[8]) && isdig(d[9]);
}
inline json rows_of(const json &data, const char *key) {        // (data or {}).get(key) or []
  if(!truthy(data)) return json::array();
  if(!data.is_object()) throw ValueErr("not a JSON object");
  json r = get(data, key);
  if(!truthy(r)) return json::array();
  if(!r.is_array()) throw ValueErr(std::string(key) + " is not a list");
  return r;
}

inline json parse_finnhub_earnings(const json &data) {
  json out = json::array();
  for(auto &r : rows_of(data, "earningsCalendar")) {
    std::string sym = py_strip(truthy(get(r, "symbol")) ? sget(r, "symbol") : ""), day = truthy(get(r, "date")) ? sget(r, "date") : "";
    if(sym.empty() || !is_iso_day(day)) continue;
    std::string hour = ascii_lower(truthy(get(r, "hour")) ? sget(r, "hour") : "");
    std::string q = truthy(get(r, "quarter")) ? "Q" + py_strv(get(r, "quarter")) + " " + py_strv(get(r, "year")) : "";
    auto est = py_num(get(r, "epsEstimate")), act = py_num(get(r, "epsActual"));
    json e = {{"kind", "earnings"}, {"name", sym + " earnings" + (q.empty() ? "" : " " + q)}, {"symbol", sym}, {"day", day},
              {"time_et", hour == "bmo" ? "08:00" : hour == "amc" ? "16:05" : ""},
              {"session", hour == "bmo" ? "pre" : hour == "amc" ? "post" : hour == "dmh" ? "regular" : ""},
              {"time_firm", (hour == "bmo" || hour == "amc") ? "estimated" : "date_only"},
              {"importance", "medium"}, {"country", "US"}, {"source", "finnhub"}, {"period", q},
              {"consensus", num_or_null(est)}, {"consensus_source", est ? "finnhub" : "none"},
              {"actual", num_or_null(act)}, {"actual_source", act ? "finnhub" : ""}, {"unit", "EPS"},
              {"revenue_estimate", num_or_null(py_num(get(r, "revenueEstimate")))},
              {"revenue_actual", num_or_null(py_num(get(r, "revenueActual")))}};
    out.push_back(e);
  }
  return out;
}

// ---------------------------------------------------------------- Finnhub economic calendar (premium)
struct Primary { const char *release; std::vector<std::string> names; double scale; };
inline const std::vector<Primary> &finnhub_primary() {
  static const std::vector<Primary> P = {
      {"Consumer Price Index", {"cpi mom", "inflation rate mom"}, 1.0},
      {"Employment Situation", {"non farm payrolls", "nonfarm payrolls"}, 1.0},
      {"Producer Price Index", {"ppi mom"}, 1.0},
      {"Gross Domestic Product", {"gdp growth rate qoq", "gdp growth annualized"}, 1.0},
      {"Personal Income and Outlays", {"pce price index mom"}, 1.0},
      {"Advance Monthly Sales for Retail and Food Services", {"retail sales mom"}, 1.0},
      {"New Residential Construction", {"housing starts"}, 1000.0},
      {"Job Openings and Labor Turnover Survey", {"jolts job openings"}, 1000.0}};
  return P;
}
inline std::pair<std::string, double> finnhub_release_of(const std::string &event) {
  std::string e = py_strip(collapse_ws(ascii_lower(event)));
  for(auto &p : finnhub_primary())
    for(auto &n : p.names)
      if(e == n || starts_with(e, n + " ") || starts_with(e, n + "(")) return {p.release, p.scale};
  return {"", 1.0};
}

inline json parse_finnhub_economic(const json &data, const std::string &country = "US") {
  json out = json::array();
  for(auto &r : rows_of(data, "economicCalendar")) {
    if(ascii_upper(truthy(get(r, "country")) ? sget(r, "country") : "") != country) continue;
    std::string ev = py_strip(truthy(get(r, "event")) ? sget(r, "event") : ""), t = py_strip(truthy(get(r, "time")) ? sget(r, "time") : "");
    // (\d{4}-\d\d-\d\d)[ T](\d\d):(\d\d)
    if(ev.empty() || t.size() < 16 || !is_iso_day(t.substr(0, 10)) || (t[10] != ' ' && t[10] != 'T') || !isdig(t[11]) ||
       !isdig(t[12]) || t[13] != ':' || !isdig(t[14]) || !isdig(t[15])) continue;
    Date d = make_date(atoi(t.substr(0, 4).c_str()), atoi(t.substr(5, 2).c_str()), atoi(t.substr(8, 2).c_str()));
    int hh = atoi(t.substr(11, 2).c_str()), mm = atoi(t.substr(14, 2).c_str());
    if(hh > 23) throw ValueErr("hour must be in 0..23");
    if(mm > 59) throw ValueErr("minute must be in 0..59");
    struct tm u{}; u.tm_year = d.y - 1900; u.tm_mon = d.m - 1; u.tm_mday = d.d; u.tm_hour = hh; u.tm_min = mm;
    struct tm l = et_tm((int64_t)timegm(&u));
    auto rel = finnhub_release_of(ev);
    std::string imp = ascii_lower(truthy(get(r, "impact")) ? sget(r, "impact") : "");
    auto sc = [&](const char *k) { auto v = py_num(get(r, k)); return v ? json(*v * rel.second) : json(); };
    json unit = truthy(get(r, "unit")) ? get(r, "unit") : json("");
    json row = {{"kind", "macro_release"}, {"name", rel.first.empty() ? ev : rel.first}, {"indicator", rel.first.empty()},
                {"agency", ""}, {"country", "US"}, {"day", iso(Date{l.tm_year + 1900, l.tm_mon + 1, l.tm_mday})},
                {"time_et", hhmm(l.tm_hour, l.tm_min)}, {"time_firm", "confirmed"},
                {"importance", (imp == "high" || imp == "medium" || imp == "low") ? imp : "low"},
                {"source", "finnhub_economic"}, {"unit", unit}, {"event", ev},
                {"consensus", sc("estimate")}, {"prior", sc("prev")}, {"actual", sc("actual")}};
    if(!row["consensus"].is_null()) row["consensus_source"] = "finnhub";
    if(!row["actual"].is_null()) row["actual_source"] = "finnhub";
    out.push_back(row);
  }
  return out;
}

// ---------------------------------------------------------------- FRED / ALFRED (needs the FRED key)
struct FredRelease { const char *name; int id; const char *series; const char *how; };
inline const std::vector<FredRelease> &fred_releases() {
  static const std::vector<FredRelease> R = {
      {"Consumer Price Index", 10, "CPIAUCSL", "pct_change"},
      {"Employment Situation", 50, "PAYEMS", "change"},
      {"Producer Price Index", 46, "PPIFIS", "pct_change"},
      {"Job Openings and Labor Turnover Survey", 192, "JTSJOL", "level"},
      {"Gross Domestic Product", 53, "A191RL1Q225SBEA", "level"},
      {"Personal Income and Outlays", 54, "PCEPI", "pct_change"},
      {"Advance Monthly Sales for Retail and Food Services", 9, "RSAFS", "pct_change"},
      {"New Residential Construction", 97, "HOUST", "level"}};
  return R;
}
inline const FredRelease *fred_release(const std::string &name) {
  for(auto &r : fred_releases()) if(name == r.name) return &r;
  return nullptr;
}
inline std::string release_time(const std::string &n) { return fred_release(n) ? (n == "Job Openings and Labor Turnover Survey" ? "10:00" : "08:30") : ""; }
inline std::string release_agency(const std::string &n) {
  static const std::map<std::string, std::string> A = {
      {"Consumer Price Index", "BLS"}, {"Employment Situation", "BLS"}, {"Producer Price Index", "BLS"},
      {"Job Openings and Labor Turnover Survey", "BLS"}, {"Gross Domestic Product", "BEA"},
      {"Personal Income and Outlays", "BEA"}, {"Advance Monthly Sales for Retail and Food Services", "Census"},
      {"New Residential Construction", "Census"}};
  auto it = A.find(n);
  return it == A.end() ? "" : it->second;
}

inline json parse_fred_release_dates(const json &data, const std::string &release_name) {
  json out = json::array();
  for(auto &r : rows_of(data, "release_dates")) {
    std::string day = truthy(get(r, "date")) ? sget(r, "date") : "";
    if(!is_iso_day(day)) continue;
    std::string t = release_time(release_name);
    out.push_back({{"kind", "macro_release"}, {"name", release_name}, {"agency", release_agency(release_name)},
                   {"day", day}, {"time_et", t}, {"time_firm", t.empty() ? "date_only" : "usual_time"},
                   {"importance", importance(release_name)}, {"country", "US"}, {"source", "fred"}});
  }
  return out;
}

struct Actual { json actual, prior, typical; std::string series; };

// (actual, prior, typical move) from a release's vintage observations, oldest first
inline Actual fred_actual(const json &observations, const std::string &how) {
  std::vector<double> vals;
  if(observations.is_array())
    for(auto &o : observations) if(auto v = py_num(get(o, "value"))) vals.push_back(*v);
  Actual none{json(), json(), json(), ""};
  if(vals.size() < 3) return none;
  std::vector<double> series;
  if(how == "pct_change") { for(size_t i = 0; i + 1 < vals.size(); i++) if(vals[i] != 0) series.push_back((vals[i + 1] / vals[i] - 1) * 100); }
  else if(how == "change") { for(size_t i = 0; i + 1 < vals.size(); i++) series.push_back(vals[i + 1] - vals[i]); }
  else series = vals;
  if(series.size() < 2) return none;
  std::vector<double> moves;
  for(size_t i = 0; i + 1 < series.size(); i++) moves.push_back(std::fabs(series[i + 1] - series[i]));
  if(moves.size() > 24) moves.erase(moves.begin(), moves.end() - 24);
  std::sort(moves.begin(), moves.end());
  json typical = moves.empty() ? json() : json(moves[moves.size() / 2]);
  return Actual{json(py_round(series.back(), 4)), json(py_round(series[series.size() - 2], 4)), typical, ""};
}

inline bool is_fomc_decision(const std::string &name) { return starts_with(name, "FOMC rate decision"); }

inline Actual fomc_actual(const json &observations, const std::string &decision_day) {
  json before, after;
  if(observations.is_array())
    for(auto &o : observations) {
      auto v = py_num(get(o, "value"));
      std::string d = truthy(get(o, "date")) ? sget(o, "date") : "";
      if(!v) continue;
      if(d <= decision_day) before = *v;
      else if(after.is_null()) after = *v;
    }
  if(before.is_null() || after.is_null()) return Actual{json(), json(), json(), ""};
  return Actual{after, before, json(0.25), ""};
}

// ---------------------------------------------------------------- the HTTP seam (live, recorded or replayed)
using Params = std::vector<std::pair<std::string, std::string>>;
// get(url, headers, params) -> body; throws HttpError
// osa_prod: the key store record the request needs ("" none) is passed with it; the secret is a placeholder, never a value
using HttpGet = std::function<std::string(const std::string &, const std::vector<std::pair<std::string, std::string>> &, const Params &,
                                          const std::string &key_record)>;
// (record, field) -> "{key:<field>}" when the key store has it, "" when not (then the source is skipped)
using SecretGet = std::function<std::string(const std::string &, const std::string &)>;

inline json loads(const std::string &body) {
  try { return json::parse(body); }
  catch(const std::exception &e) { throw ValueErr(std::string("bad JSON: ") + e.what()); }
}

// one source's raw entries (HttpError on a failed request, NotOnPlan, ValueErr); [] when its key is missing
inline json fetch_source(const HttpGet &http, const std::string &name, const SecretGet &secret, const Date &today, int days,
                         const std::string &inputs, const std::function<void(const std::string &)> &warn) {
  if(name == "bls_file") return read_bls_files(inputs);
  if(name == "fomc") return parse_fomc(utf8_ignore(http(FOMC_URL, {}, {}, "")));
  if(name == "bea") return parse_bea(utf8_ignore(http(BEA_URL, {}, {}, "")), today);
  if(name == "census") return parse_census(utf8_ignore(http(CENSUS_URL, {}, {}, "")));
  if(name == "finnhub") {
    std::string key = secret(EARNINGS_KEY_RECORD, EARNINGS_KEY_FIELD);
    if(key.empty()) return json::array();
    return parse_finnhub_earnings(loads(http(EARNINGS_URL, {{"X-Finnhub-Token", key}},
                                             {{"from", iso(today)}, {"to", iso(add_days(today, days))}}, EARNINGS_KEY_RECORD)));
  }
  if(name == "finnhub_economic") {
    std::string key = secret(EARNINGS_KEY_RECORD, EARNINGS_KEY_FIELD);
    if(key.empty()) return json::array();
    std::string body;
    try {
      body = http(ECONOMIC_URL, {{"X-Finnhub-Token", key}}, {{"from", iso(add_days(today, -7))}, {"to", iso(add_days(today, days))}},
                  EARNINGS_KEY_RECORD);
    } catch(const HttpError &e) {
      if(e.status == 403 || std::string(e.what()).find(" 403 ") != std::string::npos)
        throw NotOnPlan("finnhub economic calendar: not on plan (403)");
      throw;
    }
    return parse_finnhub_economic(loads(body));
  }
  if(name == "fred") {
    std::string key = secret(FRED_KEY_RECORD, FRED_KEY_FIELD);
    if(key.empty()) return json::array();
    json out = json::array();
    int failed = 0;
    for(auto &rel : fred_releases()) {
      try {
        std::string body = http(std::string(FRED_URL) + "/release/dates", {},
                                {{"release_id", std::to_string(rel.id)}, {"api_key", key}, {"file_type", "json"},
                                 {"include_release_dates_with_no_data", "true"},
                                 {"realtime_start", iso(add_days(today, -days))}, {"realtime_end", iso(add_days(today, days))}},
                                FRED_KEY_RECORD);
        for(auto &x : parse_fred_release_dates(loads(body), rel.name)) out.push_back(x);
      } catch(const std::exception &e) {
        failed++;
        warn(std::string("FRED release dates for ") + rel.name + ": " + std::string(e.what()).substr(0, 200));
      }
    }
    if(failed && out.empty()) throw ValueErr("FRED: every release failed (" + std::to_string(failed) + ")");
    return out;
  }
  throw ValueErr("unknown calendar source " + name);
}

// (actual, prior, typical move, series) of a release as first published; nulls without the FRED key or data
inline Actual fetch_fred_actual(const HttpGet &http, const SecretGet &secret, const std::string &release, const std::string &release_day) {
  std::string key = secret(FRED_KEY_RECORD, FRED_KEY_FIELD);
  if(!key.empty() && is_fomc_decision(release)) {
    Date d = parse_iso_date(release_day);
    json data = loads(http(std::string(FRED_URL) + "/series/observations", {},
                           {{"series_id", FOMC_SERIES}, {"api_key", key}, {"file_type", "json"}, {"sort_order", "asc"},
                            {"observation_start", iso(add_days(d, -7))}, {"observation_end", iso(add_days(d, 4))}},
                           FRED_KEY_RECORD));
    json obs = truthy(data) && data.is_object() && truthy(get(data, "observations")) ? get(data, "observations") : json::array();
    Actual a = fomc_actual(obs, release_day);
    a.series = FOMC_SERIES;
    return a;
  }
  const FredRelease *r = fred_release(release);
  if(key.empty() || !r) return Actual{json(), json(), json(), ""};
  json data = loads(http(std::string(FRED_URL) + "/series/observations", {},
                         {{"series_id", r->series}, {"api_key", key}, {"file_type", "json"}, {"realtime_start", release_day},
                          {"realtime_end", release_day}, {"sort_order", "asc"}},
                         FRED_KEY_RECORD));
  json obs = truthy(data) && data.is_object() && truthy(get(data, "observations")) ? get(data, "observations") : json::array();
  Actual a = fred_actual(obs, r->how);
  a.series = r->series;
  return a;
}

}  // namespace osa::newscal

#endif
