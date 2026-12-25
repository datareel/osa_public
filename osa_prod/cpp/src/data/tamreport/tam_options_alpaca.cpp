// SPDX-License-Identifier: GPL-3.0-or-later
#include "tam_options_alpaca.h"

#include <algorithm>
#include <cctype>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <map>
#include <set>
#include <thread>

#include "calendar.h"
#include "rate_limit.h"
#include "sources/sources.h"
#include "tam_inputs.h"

namespace osa::tamr {

namespace msrc = osa::market::sources;

namespace {

double jnum(const J &o, const char *k) {
  if(!o.is_object() || !o.contains(k)) return NAN;
  const J &v = o[k];
  if(v.is_number()) return v.get<double>();
  if(v.is_string()) {
    try {
      size_t p = 0;
      double x = std::stod(v.get<std::string>(), &p);
      return p ? x : NAN;
    } catch(...) {
    }
  }
  return NAN;
}
std::string jstr(const J &o, const char *k) { return o.is_object() && o.contains(k) && o[k].is_string() ? o[k].get<std::string>() : ""; }
const J &jobj(const J &o, const char *k) {
  static const J empty = J::object();
  return o.is_object() && o.contains(k) && o[k].is_object() ? o[k] : empty;
}
J num_or_null(double x) { return std::isfinite(x) ? J(x) : J(); }

// "2026-11-13T18:16:18.000997459Z" -> UTC seconds; -1 when unreadable
long long iso_epoch(const std::string &t) {
  cal::Date d;
  if(t.size() < 19 || !cal::parse_date(t.substr(0, 10), d)) return -1;
  int hh = 0, mm = 0, ss = 0;
  if(std::sscanf(t.c_str() + 11, "%2d:%2d:%2d", &hh, &mm, &ss) != 3) return -1;
  return static_cast<long long>(cal::days_from_civil(d)) * 86400 + hh * 3600 + mm * 60 + ss;
}
long day_num(const std::string &iso) {
  cal::Date d;
  return cal::parse_date(iso.substr(0, 10), d) ? cal::days_from_civil(d) : 0;
}
std::string resp_error(const news::Response &r) {
  if(!r.status) return r.error.empty() ? "no answer" : r.error;
  return "HTTP " + std::to_string(r.status) + (r.error.empty() ? "" : " (" + r.error + ")");
}
bool transient(const news::Response &r) { return r.status == 0 || r.status == 429 || r.status >= 500; }
bool not_served(int status) { return status == 400 || status == 404 || status == 422; }
bool auth_refused(int status) { return status == 401 || status == 403; }

}  // namespace

std::string snapshot_session(const J &snapshots) {
  std::string session;
  if(!snapshots.is_object()) return session;
  for(auto it = snapshots.begin(); it != snapshots.end(); ++it) {
    std::string d = jstr(jobj(it.value(), "dailyBar"), "t").substr(0, 10);
    if(d > session) session = d;
  }
  return session;
}

J alpaca_contract_row(const J &c, const J &snap, const std::string &session, double spot) {
  const J &q = jobj(snap, "latestQuote"), &tr = jobj(snap, "latestTrade"), &db = jobj(snap, "dailyBar"), &pb = jobj(snap, "prevDailyBar");
  std::string type = jstr(c, "type");
  double strike = jnum(c, "strike_price"), last = jnum(tr, "p");
  if(!std::isfinite(last)) last = 0.0;
  bool today = !session.empty() && jstr(db, "t").substr(0, 10) == session;
  double vol = today ? jnum(db, "v") : NAN, prev = jnum(pb, "c"), change = 0.0, pct = 0.0;
  if(today && std::isfinite(prev) && prev > 0 && std::isfinite(jnum(db, "c"))) {
    change = jnum(db, "c") - prev;
    pct = change / prev * 100;
  }
  double oi = jnum(c, "open_interest");
  bool itm = std::isfinite(spot) && std::isfinite(strike) && (type == "call" ? strike < spot : strike > spot);
  J row = J::object();
  row["contractSymbol"] = jstr(c, "symbol");
  long long lt = iso_epoch(jstr(tr, "t"));
  row["lastTradeDate"] = lt >= 0 ? J(lt) : J();
  row["strike"] = num_or_null(strike);
  row["lastPrice"] = last;
  row["bid"] = num_or_null(jnum(q, "bp"));
  row["ask"] = num_or_null(jnum(q, "ap"));
  row["change"] = change;
  row["percentChange"] = pct;
  row["volume"] = num_or_null(vol);
  row["openInterest"] = static_cast<long long>(std::isfinite(oi) ? oi : 0);
  row["impliedVolatility"] = num_or_null(jnum(snap, "impliedVolatility"));
  row["inTheMoney"] = itm;
  row["contractSize"] = "REGULAR";
  row["currency"] = "USD";
  return row;
}

bool osa_implied_vol(J &row, const J &c, const std::string &today, double spot, double rate) {
  double have = jnum(row, "impliedVolatility");
  if(std::isfinite(have) && have > 0) return false;   // Alpaca's own
  std::string occ = jstr(c, "symbol"), type = jstr(c, "type");
  if(occ.size() <= 15 || (type != "call" && type != "put")) return false;
  if(std::isdigit(static_cast<unsigned char>(occ[occ.size() - 16]))) return false;   // an adjusted series (root BLNK1)
  double size = jnum(c, "size");
  if(std::isfinite(size) && size != 100) return false;
  double bid = jnum(row, "bid"), ask = jnum(row, "ask"), last = jnum(row, "lastPrice"), price = NAN;
  if(bid > 0 && ask >= bid) price = (bid + ask) / 2;
  else if(last > 0) price = last;
  if(!std::isfinite(price)) return false;
  double iv = implied_vol(price, spot, jnum(row, "strike"), option_years(today, jstr(c, "expiration_date")), rate, type == "call");
  if(!std::isfinite(iv)) return false;
  row["impliedVolatility"] = std::round(iv * 10000) / 10000;
  return row["impliedVolatility"].get<double>() > 0;
}

AlpacaOptions::AlpacaOptions(news::Fetcher &f, market::TamOptionsConfig cfg, double deadline, Clock clock, Sleep sleep)
    : f_(f), cfg_(std::move(cfg)), deadline_(deadline), clock_(std::move(clock)), sleep_(std::move(sleep)) {
  if(!clock_)
    clock_ = [] { return std::chrono::duration<double>(std::chrono::system_clock::now().time_since_epoch()).count(); };
  if(!sleep_) sleep_ = [](double s) { std::this_thread::sleep_for(std::chrono::duration<double>(s)); };
}

news::Response AlpacaOptions::send(news::Request q) {
  q.timeout_sec = cfg_.request_timeout_sec;
  q.connect_timeout_sec = cfg_.connect_timeout_sec;
  double gap = 60.0 / std::max(1, cfg_.rate_per_min);
  for(int attempt = 0;; attempt++) {
    double now = clock_(), at = std::max(now, next_at_);
    if(deadline_ > 0 && at > deadline_) return news::Response{0, "", "the job's deadline: no Alpaca request started after it"};
    if(at > now) {
      sleep_(at - now);
      waited_ += at - now;
    }
    next_at_ = at + gap;
    requests_++;
    news::Response r = f_.get(q);
    if(!transient(r) || attempt >= cfg_.max_retries) return r;
    double wait = -1;
    if(r.status == 429) wait = data::parse_retry_after(r.retry_after, clock_());
    if(wait < 0) wait = std::min<double>(cfg_.backoff_cap_sec, cfg_.backoff_base_sec * std::pow(2.0, attempt));
    if(wait > cfg_.backoff_cap_sec) {
      r.error = "Retry-After " + std::to_string(static_cast<long>(wait)) + " s is over backoff_cap_sec " + std::to_string(cfg_.backoff_cap_sec);
      return r;
    }
    if(deadline_ > 0 && clock_() + wait > deadline_) return r;
    sleep_(wait);
    waited_ += wait;
    retries_++;
    next_at_ = std::max(next_at_, clock_());
  }
}

bool AlpacaOptions::pages(const std::function<news::Request(const std::string &)> &make, const std::function<bool(const J &)> &take,
                          news::Response &last, std::string &why, bool &capped) {
  std::string token;
  capped = false;
  for(int page = 0; page < cfg_.max_pages; page++) {
    last = send(make(token));
    if(last.status != 200) {
      why = resp_error(last);
      return false;
    }
    J j = J::parse(last.body, nullptr, false);
    if(j.is_discarded() || !j.is_object() || !take(j)) {
      why = "HTTP 200 but not the list (" + std::to_string(last.body.size()) + " bytes)";
      last.status = 0;
      return false;
    }
    token = j.contains("next_page_token") && j["next_page_token"].is_string() ? j["next_page_token"].get<std::string>() : "";
    if(token.empty()) return true;
  }
  capped = true;
  return true;
}

AlpacaOptions::Chain AlpacaOptions::fetch(const std::string &symbol, const std::string &today, int option_days, int max_expirations, double spot,
                                          double rate) {
  Chain c;
  if(down()) {
    c.error = down_;
    return c;
  }
  std::string u = msrc::alpaca_underlying(symbol);
  if(u.empty()) {
    c.outcome = Outcome::NotServed;
    c.error = "alpaca_contracts " + symbol + ": not an Alpaca symbol";
    return c;
  }
  long td = day_num(today);
  std::string to = cal::iso(cal::civil_from_days(td + option_days));
  // the contracts (open interest): the live trading host, the paper host on 401 / 403
  std::vector<J> list;
  news::Response last;
  std::string why;
  bool ok = false, capped = false;
  for(int host = 0; host < 2 && !ok; host++) {
    list.clear();
    ok = pages([&](const std::string &tok) { return msrc::option_contracts_request(host, u, today, to, 10000, tok); },
               [&](const J &j) {
                 if(!j.contains("option_contracts")) return false;
                 const J &a = j["option_contracts"];
                 if(a.is_null()) return true;   // no contract on this page
                 if(!a.is_array()) return false;
                 for(auto &x : a)
                   if(x.is_object()) list.push_back(x);
                 return true;
               },
               last, why, capped);
    if(!ok && !auth_refused(last.status)) break;
  }
  if(!ok) {
    c.error = "alpaca_contracts " + symbol + ": " + why;
    if(not_served(last.status)) {
      c.outcome = Outcome::NotServed;
      return c;
    }
    c.outcome = Outcome::Failed;
    down_ = c.error;
    return c;
  }
  if(capped) c.warning = "alpaca_contracts " + symbol + ": more than " + std::to_string(cfg_.max_pages) + " pages of contracts, the rest left out";
  // the expirations within option_days, the first max_expirations
  std::set<std::string> all;
  for(auto &x : list) {
    std::string e = jstr(x, "expiration_date");
    long dd = day_num(e) - td;
    if(e.size() == 10 && dd >= 0 && dd <= option_days) all.insert(e);
  }
  for(auto &e : all) {
    if(static_cast<int>(c.expirations.size()) >= max_expirations) break;
    c.expirations.push_back(e);
  }
  c.outcome = Outcome::Ok;
  if(c.expirations.empty()) {
    c.warning = "alpaca_contracts " + symbol + ": no listed option contracts within " + std::to_string(option_days) + " days";
    return c;
  }
  // the snapshots of those expirations (quotes, volume, implied volatility)
  J snaps = J::object();
  if(cfg_.snapshot_feed != "none" && snapshots_down_.empty()) {
    std::vector<std::string> feeds = {cfg_.snapshot_feed};
    if(cfg_.snapshot_feed == "paid") feeds.push_back("indicative");
    bool sok = false;
    std::string swhy;
    news::Response slast;
    for(size_t k = 0; k < feeds.size() && !sok; k++) {
      snaps = J::object();
      bool scapped = false;
      sok = pages([&](const std::string &tok) {
                    return msrc::option_snapshots_request(u, feeds[k], c.expirations.front(), c.expirations.back(), 1000, tok);
                  },
                  [&](const J &j) {
                    if(!j.contains("snapshots")) return false;
                    const J &s = j["snapshots"];
                    if(s.is_null()) return true;
                    if(!s.is_object()) return false;
                    for(auto it = s.begin(); it != s.end(); ++it) snaps[it.key()] = it.value();
                    return true;
                  },
                  slast, swhy, scapped);
      if(sok && scapped)
        c.warning += (c.warning.empty() ? "" : "; ") + std::string("more than ") + std::to_string(cfg_.max_pages) + " pages of snapshots, the rest left out";
      if(!sok && !auth_refused(slast.status)) break;
    }
    if(!sok) {
      snaps = J::object();
      std::string w = "alpaca_contracts " + symbol + ": option snapshots unavailable (" + swhy + "): quotes, volume and implied volatility left blank";
      c.warning += (c.warning.empty() ? "" : "; ") + w;
      // a provider-level failure (still failing after the retries, refused, the deadline): no more snapshot lists this run
      if(!not_served(slast.status)) snapshots_down_ = w;
    }
  } else if(!snapshots_down_.empty()) {
    c.warning = "alpaca_contracts " + symbol + ": option snapshots stopped for this run: quotes, volume and implied volatility left blank";
  }
  // the merge by OCC symbol, each expiration's calls and puts by strike
  std::string session = snapshot_session(snaps);
  std::map<std::string, size_t> at;
  for(size_t i = 0; i < c.expirations.size(); i++) at[c.expirations[i]] = i;
  std::vector<std::pair<std::vector<std::pair<double, J>>, std::vector<std::pair<double, J>>>> rows(c.expirations.size());
  for(auto &x : list) {
    auto it = at.find(jstr(x, "expiration_date"));
    if(it == at.end()) continue;
    std::string occ = jstr(x, "symbol"), type = jstr(x, "type");
    if(occ.empty() || (type != "call" && type != "put")) continue;
    std::string od = jstr(x, "open_interest_date");
    if(od > c.oi_date) c.oi_date = od;
    const J *s = snaps.contains(occ) ? &snaps[occ] : nullptr;
    if(s) c.quoted++;
    c.contracts++;
    double k = jnum(x, "strike_price");
    J row = alpaca_contract_row(x, s ? *s : J::object(), session, spot);
    if(s && osa_implied_vol(row, x, today, spot, rate)) c.iv_computed++;   // A234: no IV from Alpaca
    (type == "call" ? rows[it->second].first : rows[it->second].second).push_back({k, row});
  }
  for(auto &rp : rows) {
    J calls = J::array(), puts = J::array();
    for(auto *side : {&rp.first, &rp.second}) {
      std::stable_sort(side->begin(), side->end(), [](const auto &a, const auto &b) { return a.first < b.first; });
      for(auto &p : *side) (side == &rp.first ? calls : puts).push_back(p.second);
    }
    c.chains.push_back({yahoo_contracts(calls), yahoo_contracts(puts)});
  }
  return c;
}

}  // namespace osa::tamr
