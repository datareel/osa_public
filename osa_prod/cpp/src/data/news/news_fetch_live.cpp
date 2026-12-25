// SPDX-License-Identifier: GPL-3.0-or-later
#include "news_fetch_live.h"

#include <strings.h>

#include <curl/curl.h>

#include <chrono>
#include <filesystem>
#include <thread>

namespace osa::news {

bool CurlFetcher::fill(const Request &r, std::string &v, std::string &why, std::vector<std::string> &filled) {
  size_t p;
  while((p = v.find("{key:")) != std::string::npos) {
    size_t e = v.find('}', p);
    if(e == std::string::npos) break;
    std::string f = v.substr(p + 5, e - p - 5), val;
    if(r.key_record.empty() || !keys_.field(r.key_record, f, val)) {
      why = "no key " + r.key_record + " (" + f + ") in the key store";
      return false;
    }
    filled.push_back(val);
    v.replace(p, e - p + 1, val);
  }
  return true;
}

void redact_values(std::string &text, const std::vector<std::string> &values) {
  for(const auto &k : values) {
    if(k.empty()) continue;
    size_t p = 0;
    while((p = text.find(k, p)) != std::string::npos) {
      text.replace(p, k.size(), "[key]");
      p += 5;
    }
    std::string enc = url_encode(k);   // the key as it went out in the query
    if(enc != k)
      for(p = 0; (p = text.find(enc, p)) != std::string::npos; p += 5) text.replace(p, enc.size(), "[key]");
  }
}

double CurlFetcher::mono_now() {
  return std::chrono::duration<double>(std::chrono::steady_clock::now().time_since_epoch()).count();
}
void CurlFetcher::wait_sec(double s) {
  if(s > 0) std::this_thread::sleep_for(std::chrono::duration<double>(s));
}

void CurlFetcher::pace(const Request &r, int rate_per_min) {
  if(rate_per_min <= 0) return;
  double gap = 60.0 / rate_per_min, now = mono_now();
  double &next = next_at_[r.label];
  double at = std::max(now, next);
  next = at + gap;
  wait_sec(at - now);
}

static size_t on_body(char *p, size_t s, size_t n, void *ud) {
  auto *b = static_cast<std::string *>(ud);
  if(b->size() > (32u << 20)) return 0;   // over 32 MB: not a news answer
  b->append(p, s * n);
  return s * n;
}

// the response headers: Retry-After of the last answer (a redirect's headers come first and are dropped)
static size_t on_header(char *p, size_t s, size_t n, void *ud) {
  auto *ra = static_cast<std::string *>(ud);
  std::string line(p, s * n);
  if(line.compare(0, 5, "HTTP/") == 0) ra->clear();
  else if(line.size() > 12 && strncasecmp(line.c_str(), "retry-after:", 12) == 0) {
    std::string v = line.substr(12);
    while(!v.empty() && (v.back() == '\r' || v.back() == '\n' || v.back() == ' ')) v.pop_back();
    while(!v.empty() && v.front() == ' ') v.erase(v.begin());
    if(v.size() <= 64) *ra = v;
  }
  return s * n;
}

void CurlFetcher::set_cookie_file(const std::string &path) {
  cookies_ = path;
  if(path.empty()) return;
  namespace fs = std::filesystem;
  fs::path dir = fs::path(path).parent_path();
  std::error_code ec;
  if(dir.empty() || fs::exists(dir, ec)) return;
  if(fs::create_directories(dir, ec)) fs::permissions(dir, fs::perms::owner_all, fs::perm_options::replace, ec);
}

Response CurlFetcher::get(const Request &r) {
  std::string why;
  std::vector<std::string> filled;
  std::string url = r.url;
  for(size_t i = 0; i < r.params.size(); i++) {
    std::string v = r.params[i].second;
    if(!fill(r, v, why, filled)) return Response{0, "", why};
    url += (i ? "&" : "?") + url_encode(r.params[i].first) + "=" + url_encode(v);
  }
  std::vector<std::string> headers;
  size_t query_keys = filled.size();
  for(const auto &h : r.headers) {
    std::string v = h.second;
    if(!fill(r, v, why, filled)) return Response{0, "", why};
    headers.push_back(h.first + ": " + v);
  }
  key_in_header_ = filled.size() > query_keys;
  Response resp = send(r, url, headers);
  redact_values(resp.body, filled);
  redact_values(resp.error, filled);
  return resp;
}

Response CurlFetcher::send(const Request &r, const std::string &url, const std::vector<std::string> &headers) {
  Response resp;
  CURL *c = curl_easy_init();
  if(!c) return Response{0, "", "curl init failed"};
  struct curl_slist *hl = nullptr;
  bool has_ua = false;
  for(const auto &h : headers) {
    if(h.rfind("User-Agent:", 0) == 0) has_ua = true;
    hl = curl_slist_append(hl, h.c_str());
  }
  curl_easy_setopt(c, CURLOPT_URL, url.c_str());
  curl_easy_setopt(c, CURLOPT_HTTPHEADER, hl);
  if(!has_ua) curl_easy_setopt(c, CURLOPT_USERAGENT, ua_.c_str());
  long tmo = r.timeout_sec > 0 && r.timeout_sec < timeout_ ? r.timeout_sec : timeout_;   // the request's own hard limit
  curl_easy_setopt(c, CURLOPT_TIMEOUT, tmo);
  curl_easy_setopt(c, CURLOPT_CONNECTTIMEOUT, r.connect_timeout_sec > 0 && r.connect_timeout_sec < tmo ? static_cast<long>(r.connect_timeout_sec) : tmo);
  // security S2 (12/19 scan): https only, redirects too (never a key in cleartext); no proxy from the environment;
  // no .netrc; a key carried in a header (Alpaca) follows no redirect, since libcurl re-sends custom headers to
  // the redirect's host (a 3xx answer is then the source's error, shown in its status)
  curl_easy_setopt(c, CURLOPT_PROTOCOLS_STR, "https");
  curl_easy_setopt(c, CURLOPT_REDIR_PROTOCOLS_STR, "https");
  curl_easy_setopt(c, CURLOPT_PROXY, "");
  curl_easy_setopt(c, CURLOPT_NOPROXY, "*");
  curl_easy_setopt(c, CURLOPT_NETRC, static_cast<long>(CURL_NETRC_IGNORED));
  curl_easy_setopt(c, CURLOPT_FOLLOWLOCATION, key_in_header_ ? 0L : 1L);
  curl_easy_setopt(c, CURLOPT_MAXREDIRS, 3L);
  curl_easy_setopt(c, CURLOPT_ACCEPT_ENCODING, "");
  curl_easy_setopt(c, CURLOPT_NOSIGNAL, 1L);
  if(!cookies_.empty()) {
    curl_easy_setopt(c, CURLOPT_COOKIEFILE, cookies_.c_str());
    curl_easy_setopt(c, CURLOPT_COOKIEJAR, cookies_.c_str());
  }
  curl_easy_setopt(c, CURLOPT_WRITEFUNCTION, on_body);
  curl_easy_setopt(c, CURLOPT_WRITEDATA, &resp.body);
  curl_easy_setopt(c, CURLOPT_HEADERFUNCTION, on_header);
  curl_easy_setopt(c, CURLOPT_HEADERDATA, &resp.retry_after);
  CURLcode rc = curl_easy_perform(c);
  long code = 0;
  curl_easy_getinfo(c, CURLINFO_RESPONSE_CODE, &code);
  curl_slist_free_all(hl);
  curl_easy_cleanup(c);
  if(rc != CURLE_OK) return Response{0, "", std::string("no answer from ") + r.label + ": " + curl_easy_strerror(rc)};
  resp.status = static_cast<int>(code);
  return resp;
}

}  // namespace osa::news
