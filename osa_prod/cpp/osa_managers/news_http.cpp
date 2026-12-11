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

// news_http.cpp - HTTP GET for the news APIs (port of python/osa_news/osa_news/httpget.py): libcurl, a time
// limit on every request, gzip / deflate, MAX_BYTES, and every secret replaced by <redacted> in errors and logs.
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#include "news_apis.h"

#include <curl/curl.h>
#include <zlib.h>

#include <cstring>
#include <mutex>

namespace osan {

const char *BROWSER_UA =
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36";
static const size_t MAX_BYTES = 20 * 1024 * 1024;

// urllib.parse.quote(s, safe='') (plus: quote_plus, ' ' -> '+')
static std::string quote(const std::string &s, bool plus) {
  static const char *hex = "0123456789ABCDEF";
  std::string out;
  for (unsigned char c : s) {
    if ((c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '_' || c == '.' ||
        c == '-' || c == '~') {
      out += (char)c;
    } else if (plus && c == ' ') {
      out += '+';
    } else {
      out += '%';
      out += hex[c >> 4];
      out += hex[c & 15];
    }
  }
  return out;
}

std::string urlencode_params(const std::vector<std::pair<std::string, std::string>> &params) {
  std::string out;
  for (size_t i = 0; i < params.size(); ++i) {
    if (i) out += '&';
    out += quote(params[i].first, true) + "=" + quote(params[i].second, true);
  }
  return out;
}

static void replace_all(std::string &text, const std::string &from, const std::string &to) {
  if (from.empty()) return;
  size_t pos = 0;
  while ((pos = text.find(from, pos)) != std::string::npos) {
    text.replace(pos, from.size(), to);
    pos += to.size();
  }
}

std::string redact(const std::string &text, const std::vector<std::string> &secrets) {
  std::string t = text;
  for (auto &s : secrets) {
    if (s.size() >= 4 && py_len(s) >= 4) {
      replace_all(t, s, "<redacted>");
      replace_all(t, quote(s, false), "<redacted>");
    }
  }
  return t;
}

// The host and path of a URL, never its query (urllib.parse.urlsplit netloc + path)
std::string url_host_path(const std::string &url) {
  std::string rest = url;
  size_t scheme = rest.find("://");
  if (scheme != std::string::npos) rest = rest.substr(scheme + 3);
  else if (rest.rfind("//", 0) == 0) rest = rest.substr(2);
  size_t q = rest.find_first_of("?#");
  if (q != std::string::npos) rest = rest.substr(0, q);
  return rest;
}

namespace {

struct Body {
  std::string data;
  bool too_big = false;
};

size_t on_body(char *ptr, size_t size, size_t n, void *ud) {
  Body *b = (Body *)ud;
  size_t len = size * n;
  if (b->data.size() + len > MAX_BYTES + 1) {
    b->data.append(ptr, MAX_BYTES + 1 - b->data.size());
    b->too_big = true;
    return 0;                                       // stop the transfer
  }
  b->data.append(ptr, len);
  return len;
}

struct Head {
  std::string reason;
  std::map<std::string, std::string> headers;
};

size_t on_header(char *ptr, size_t size, size_t n, void *ud) {
  Head *h = (Head *)ud;
  std::string line(ptr, size * n);
  while (!line.empty() && (line.back() == '\n' || line.back() == '\r')) line.pop_back();
  if (line.rfind("HTTP/", 0) == 0) {                // a new answer (a redirect's next one): start over
    h->headers.clear();
    size_t sp = line.find(' ');
    size_t sp2 = sp == std::string::npos ? std::string::npos : line.find(' ', sp + 1);
    h->reason = sp2 == std::string::npos ? "" : line.substr(sp2 + 1);
  } else {
    size_t c = line.find(':');
    if (c != std::string::npos) {
      std::string v = line.substr(c + 1);
      size_t a = v.find_first_not_of(" \t");
      h->headers[line.substr(0, c)] = a == std::string::npos ? "" : v.substr(a);
    }
  }
  return size * n;
}

const char *std_reason(int code) {
  switch (code) {
    case 400: return "Bad Request";
    case 401: return "Unauthorized";
    case 402: return "Payment Required";
    case 403: return "Forbidden";
    case 404: return "Not Found";
    case 405: return "Method Not Allowed";
    case 406: return "Not Acceptable";
    case 408: return "Request Timeout";
    case 410: return "Gone";
    case 422: return "Unprocessable Entity";
    case 429: return "Too Many Requests";
    case 500: return "Internal Server Error";
    case 502: return "Bad Gateway";
    case 503: return "Service Unavailable";
    case 504: return "Gateway Timeout";
    default: return "";
  }
}

bool inflate_all(const std::string &in, std::string &out, int window_bits, std::string &err) {
  z_stream zs;
  std::memset(&zs, 0, sizeof(zs));
  if (inflateInit2(&zs, window_bits) != Z_OK) {
    err = "inflateInit failed";
    return false;
  }
  zs.next_in = (Bytef *)in.data();
  zs.avail_in = (uInt)in.size();
  char buf[65536];
  int rc;
  do {
    zs.next_out = (Bytef *)buf;
    zs.avail_out = sizeof(buf);
    rc = inflate(&zs, Z_NO_FLUSH);
    if (rc != Z_OK && rc != Z_STREAM_END) {
      err = zs.msg ? zs.msg : "invalid compressed data";
      inflateEnd(&zs);
      return false;
    }
    out.append(buf, sizeof(buf) - zs.avail_out);
    if (rc == Z_OK && zs.avail_in == 0 && zs.avail_out != 0) {
      inflateEnd(&zs);
      err = "incomplete or truncated stream";
      return false;
    }
  } while (rc != Z_STREAM_END);
  inflateEnd(&zs);
  return true;
}

std::once_flag curl_once;

static std::mutex dns_mu;
static void dns_lock(CURL *, curl_lock_data, curl_lock_access, void *) { dns_mu.lock(); }
static void dns_unlock(CURL *, curl_lock_data, void *) { dns_mu.unlock(); }
static CURLSH *dns_share() {
  static CURLSH *sh = [] {
    CURLSH *x = curl_share_init();
    curl_share_setopt(x, CURLSHOPT_SHARE, CURL_LOCK_DATA_DNS);
    curl_share_setopt(x, CURLSHOPT_LOCKFUNC, dns_lock);
    curl_share_setopt(x, CURLSHOPT_UNLOCKFUNC, dns_unlock);
    return x;
  }();
  return sh;
}

}  // namespace

// The real transport (raises HttpError like Http.get)
HttpResponse curl_get(const std::string &url, const std::vector<std::pair<std::string, std::string>> &headers,
                      double timeout) {
  std::call_once(curl_once, [] { curl_global_init(CURL_GLOBAL_DEFAULT); });
  CURL *c = curl_easy_init();
  // one DNS cache for every request of the process (curl's own cache lives in the handle, and each request has
  // a new one): a host's address is looked up once a minute, not per request. 11/08: this node's resolver answers
  // AAAA queries for some hosts only after its 5 s timeout, which cost 5 s a request (Python's urllib waited the same
  // in a new process).
  if (c) {
    curl_easy_setopt(c, CURLOPT_SHARE, dns_share());
    curl_easy_setopt(c, CURLOPT_DNS_CACHE_TIMEOUT, 60L);
  }
  if (!c) throw HttpError("no answer from " + url_host_path(url) + ": curl_easy_init failed");
  Body body;
  Head head;
  struct curl_slist *hl = nullptr;
  for (auto &h : headers) hl = curl_slist_append(hl, (h.first + ": " + h.second).c_str());
  curl_easy_setopt(c, CURLOPT_URL, url.c_str());
  curl_easy_setopt(c, CURLOPT_HTTPHEADER, hl);
  curl_easy_setopt(c, CURLOPT_FOLLOWLOCATION, 1L);
  curl_easy_setopt(c, CURLOPT_MAXREDIRS, 10L);
  curl_easy_setopt(c, CURLOPT_HTTP_VERSION, (long)CURL_HTTP_VERSION_1_1);
  curl_easy_setopt(c, CURLOPT_NOSIGNAL, 1L);
  long to_ms = (long)(timeout * 1000);
  if (to_ms < 1000) to_ms = 1000;
  curl_easy_setopt(c, CURLOPT_CONNECTTIMEOUT_MS, to_ms);
  // urllib's timeout is per socket operation: no byte for `timeout` seconds fails; a whole answer gets 4x
  curl_easy_setopt(c, CURLOPT_LOW_SPEED_LIMIT, 1L);
  curl_easy_setopt(c, CURLOPT_LOW_SPEED_TIME, (long)(to_ms / 1000));
  curl_easy_setopt(c, CURLOPT_TIMEOUT_MS, to_ms * 4);
  curl_easy_setopt(c, CURLOPT_WRITEFUNCTION, on_body);
  curl_easy_setopt(c, CURLOPT_WRITEDATA, &body);
  curl_easy_setopt(c, CURLOPT_HEADERFUNCTION, on_header);
  curl_easy_setopt(c, CURLOPT_HEADERDATA, &head);
  CURLcode rc = curl_easy_perform(c);
  long status = 0;
  curl_easy_getinfo(c, CURLINFO_RESPONSE_CODE, &status);
  curl_slist_free_all(hl);
  curl_easy_cleanup(c);
  std::string where = url_host_path(url);
  if (body.too_big) throw HttpError("answer from " + where + " larger than " + std::to_string(MAX_BYTES) + " bytes");
  if (rc != CURLE_OK) {
    std::string reason = rc == CURLE_OPERATION_TIMEDOUT ? "timed out" : curl_easy_strerror(rc);
    throw HttpError("no answer from " + where + ": " + reason);
  }
  if (status < 200 || status >= 300) {
    std::string reason = head.reason.empty() ? std_reason((int)status) : head.reason;
    throw HttpError("HTTP " + std::to_string(status) + " " + reason + " from " + where, (int)status);
  }
  HttpResponse r;
  r.status = (int)status;
  r.headers = head.headers;
  r.body = std::move(body.data);
  return r;
}

// Decompression as Http.get does it (after the transport)
void decode_body(HttpResponse &r, const std::string &url) {
  std::string enc;
  for (auto &h : r.headers) {
    std::string k = h.first;
    for (auto &ch : k) ch = (char)std::tolower((unsigned char)ch);
    if (k == "content-encoding") {
      enc = h.second;
      for (auto &ch : enc) ch = (char)std::tolower((unsigned char)ch);
    }
  }
  std::string out, err;
  if (enc == "gzip" || (r.body.size() >= 2 && (unsigned char)r.body[0] == 0x1f && (unsigned char)r.body[1] == 0x8b)) {
    if (!inflate_all(r.body, out, 16 + MAX_WBITS, err))
      throw HttpError("bad compressed answer from " + url_host_path(url) + ": " + err);
    r.body = std::move(out);
  } else if (enc == "deflate") {
    if (!inflate_all(r.body, out, MAX_WBITS, err))
      throw HttpError("bad compressed answer from " + url_host_path(url) + ": " + err);
    r.body = std::move(out);
  }
}

}  // namespace osan
