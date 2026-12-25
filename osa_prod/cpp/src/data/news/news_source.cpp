// SPDX-License-Identifier: GPL-3.0-or-later
#include <chrono>
#include "news_source.h"

#include <algorithm>
#include <cstdio>

#include "sources/sources.h"

namespace osa::news {

const char *kind_name(SourceKind k) {
  switch(k) {
    case SourceKind::PerSymbol: return "per_symbol";
    case SourceKind::Batch: return "batch";
    default: return "market_wide";
  }
}

J status_json(const SourceStatus &s) {
  J b = J::object();
  for(const auto &kv : s.blocked) b[kv.first] = J{{"until", kv.second.until}, {"failures", kv.second.failures}, {"http", kv.second.http}};
  J out = J{{"source", s.source},           {"day", s.day},
           {"last_try", s.last_try},       {"last_success", s.last_success},
           {"last_items", s.last_items},   {"last_items_at", s.last_items_at},
           {"last_new", s.last_new},       {"last_new_at", s.last_new_at},
           {"failures_in_row", s.failures_in_row},
           {"last_error", s.last_error},   {"last_error_at", s.last_error_at},
           {"last_http", s.last_http},     {"next_try", s.next_try},
           {"polls_today", s.polls_today}, {"errors_today", s.errors_today},
           {"items_today", s.items_today}, {"new_today", s.new_today},
           {"symbol_offset", s.symbol_offset}, {"blocked", b}};
  if(s.requests_today > 0) out["requests_today"] = s.requests_today;   // A477: a source with a daily budget
  if(!s.quota_day.empty()) out["quota_day"] = s.quota_day;
  if(!s.label_fails.empty()) {   // A274: only when a feed is failing (the file is unchanged otherwise)
    J lf = J::object();
    for(const auto &kv : s.label_fails) {
      auto e = s.label_error.find(kv.first);
      lf[kv.first] = J{{"in_row", kv.second}, {"error", e == s.label_error.end() ? std::string() : e->second}};
    }
    out["label_fails"] = lf;
  }
  return out;
}

SourceStatus status_from_json(const J &j) {
  SourceStatus s;
  if(!j.is_object()) return s;
  auto i64 = [&](const char *k) -> Ts { return j.contains(k) && j[k].is_number() ? j[k].get<Ts>() : 0; };
  auto txt = [&](const char *k) { return j.contains(k) && j[k].is_string() ? j[k].get<std::string>() : std::string(); };
  s.source = txt("source");
  s.day = txt("day");
  s.last_try = i64("last_try");
  s.last_success = i64("last_success");
  s.last_items = static_cast<int>(i64("last_items"));
  s.last_items_at = i64("last_items_at");
  s.last_new = static_cast<int>(i64("last_new"));
  s.last_new_at = i64("last_new_at");
  s.failures_in_row = static_cast<int>(i64("failures_in_row"));
  s.last_error = txt("last_error");
  s.last_error_at = i64("last_error_at");
  s.last_http = static_cast<int>(i64("last_http"));
  s.next_try = i64("next_try");
  s.polls_today = static_cast<long>(i64("polls_today"));
  s.errors_today = static_cast<long>(i64("errors_today"));
  s.items_today = static_cast<long>(i64("items_today"));
  s.new_today = static_cast<long>(i64("new_today"));
  s.requests_today = static_cast<long>(i64("requests_today"));
  s.quota_day = txt("quota_day");
  s.symbol_offset = static_cast<int>(i64("symbol_offset"));
  if(j.contains("blocked") && j["blocked"].is_object())
    for(auto it = j["blocked"].begin(); it != j["blocked"].end(); ++it)
      s.blocked[it.key()] = LabelBlock{it.value().value("until", Ts(0)), it.value().value("failures", 0), it.value().value("http", 0)};
  if(j.contains("label_fails") && j["label_fails"].is_object())
    for(auto it = j["label_fails"].begin(); it != j["label_fails"].end(); ++it)
      if(it.value().is_object() && it.value().value("in_row", 0) > 0) {
        s.label_fails[it.key()] = it.value().value("in_row", 0);
        s.label_error[it.key()] = it.value().value("error", std::string());
      }
  return s;
}

std::string status_path(const std::string &prod_data, const std::string &source) { return prod_data + "/news/status/" + source + ".json"; }

SourceStatus load_status(const std::string &prod_data, const std::string &source) {
  J j;
  SourceStatus s = read_json(status_path(prod_data, source), j) ? status_from_json(j) : SourceStatus();
  s.source = source;
  return s;
}

bool save_status(const std::string &prod_data, const SourceStatus &s, std::string *why) {
  return atomic_write(status_path(prod_data, s.source), status_json(s).dump(1) + "\n", why);
}

int backoff_sec(int failures, int base, int cap) {
  if(failures < 1) failures = 1;
  long long v = base;
  for(int i = 1; i < failures && v < cap; i++) v *= 2;
  return static_cast<int>(std::min<long long>(v, cap));
}

double Fetcher::clock_sec() const {
  return std::chrono::duration<double>(std::chrono::steady_clock::now().time_since_epoch()).count();
}

bool auth_status(int http) { return http == 401 || http == 403; }

bool blocking_status(int http) { return http == 401 || http == 403 || http == 429 || (http >= 500 && http <= 599); }

std::string url_encode(const std::string &s) {
  std::string o;
  for(unsigned char c : s) {
    if((c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '-' || c == '_' || c == '.' || c == '~')
      o.push_back(static_cast<char>(c));
    else if(c == ' ') o.push_back('+');
    else {
      char b[4];
      std::snprintf(b, sizeof b, "%%%02X", c);
      o += b;
    }
  }
  return o;
}

std::string full_url(const Request &r) {
  std::string u = r.url;
  for(size_t i = 0; i < r.params.size(); i++)
    u += (i ? "&" : "?") + url_encode(r.params[i].first) + "=" +
         (r.params[i].second.rfind("{key:", 0) == 0 ? r.params[i].second : url_encode(r.params[i].second));
  return u;
}

// ---- shared helpers of the sources ----
std::string py_title(const std::string &s) {
  std::string o;
  bool prev = false;   // the previous character is cased (an ASCII letter; any non-ASCII character counts as one)
  for(char c : s) {
    bool letter = (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z');
    if(letter) {
      o.push_back(prev ? static_cast<char>(std::tolower(static_cast<unsigned char>(c)))
                       : static_cast<char>(std::toupper(static_cast<unsigned char>(c))));
      prev = true;
    } else {
      o.push_back(c);
      prev = static_cast<unsigned char>(c) >= 0x80;
    }
  }
  return o;
}

bool word_in(const std::string &sym, const std::string &title) {
  auto alnum = [](char c) { return (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9'); };
  if(sym.empty()) return true;
  size_t p = 0;
  while((p = title.find(sym, p)) != std::string::npos) {
    bool before = p == 0 || !alnum(title[p - 1]);
    bool after = p + sym.size() >= title.size() || !alnum(title[p + sym.size()]);
    if(before && after) return true;
    ++p;
  }
  return false;
}

std::string join(const std::vector<std::string> &v, const std::string &sep) {
  std::string o;
  for(size_t i = 0; i < v.size(); i++) o += (i ? sep : "") + v[i];
  return o;
}

std::string utc_day(Ts t) { return iso_utc(t).substr(0, 10); }

std::string sval(const OJ &o, const char *k, const std::string &dflt) {
  if(!o.is_object() || !o.contains(k)) return dflt;
  const OJ &v = o[k];
  if(v.is_string()) return v.get<std::string>();
  if(v.is_number()) return v.dump();
  return dflt;
}
std::string sor(const OJ &o, const char *k, const std::string &dflt) {
  std::string v = sval(o, k);
  return v.empty() ? dflt : v;
}
OJ jget(const OJ &o, const char *k) { return o.is_object() && o.contains(k) ? o[k] : OJ(); }

}  // namespace osa::news
