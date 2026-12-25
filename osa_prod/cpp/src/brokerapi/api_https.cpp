// SPDX-License-Identifier: GPL-3.0-or-later
// api_https.cpp: the REST brokers' HTTPS transport on libcurl, behind the network gate (api_https.h).
#include "api_https.h"

#include <arpa/inet.h>
#include <curl/curl.h>
#include <netinet/in.h>

#include <algorithm>
#include <cctype>
#include <chrono>
#include <cstdio>
#include <filesystem>
#include <mutex>
#include <random>
#include <thread>

#include "json_io.h"

namespace fs = std::filesystem;

namespace osa {
namespace brokerapi {

namespace {

std::string lower(std::string s) {
  for(char &c : s) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
  return s;
}

void curl_once() {
  static std::once_flag once;
  std::call_once(once, [] { curl_global_init(CURL_GLOBAL_DEFAULT); });
}

// a header whose value is a credential: never logged, redacted from every line and error
bool secret_header(const std::string &name) {
  std::string n = lower(name);
  for(const char *w : {"auth", "key", "secret", "token", "cookie", "password", "session"})
    if(n.find(w) != std::string::npos) return true;
  return false;
}

std::string new_request_id() {
  static std::mutex m;
  static std::mt19937_64 rng{std::random_device{}()};
  std::lock_guard<std::mutex> l(m);
  char b[33];
  std::snprintf(b, sizeof b, "%016llx%016llx", static_cast<unsigned long long>(rng()), static_cast<unsigned long long>(rng()));
  return std::string("osa-") + b;
}

struct UrlParts {
  std::string host, path, query;
};
// https://host/path?query only: no user, no port, no fragment, no control or space characters
bool split_url(const std::string &url, UrlParts &u, std::string &why) {
  const std::string pre = "https://";
  if(url.rfind(pre, 0) != 0) return why = "not an https URL", false;
  for(unsigned char c : url)
    if(c <= 0x20 || c >= 0x7f) return why = "a space or control character in the URL", false;
  std::string rest = url.substr(pre.size());
  size_t slash = rest.find('/');
  u.host = lower(rest.substr(0, slash));
  if(u.host.empty()) return why = "no host", false;
  if(u.host.find_first_of("@:[]%\\") != std::string::npos) return why = "a user, port or address in the host part", false;
  std::string pq = slash == std::string::npos ? "/" : rest.substr(slash);
  if(pq.find('#') != std::string::npos) return why = "a fragment in the URL", false;
  size_t q = pq.find('?');
  u.path = pq.substr(0, q);
  u.query = q == std::string::npos ? "" : pq.substr(q + 1);
  if(u.path.find("/../") != std::string::npos || u.path.find("/./") != std::string::npos || u.path.find("//") != std::string::npos ||
     (u.path.size() >= 3 && u.path.compare(u.path.size() - 3, 3, "/..") == 0) || lower(u.path).find("%2e") != std::string::npos ||
     lower(u.path).find("%2f") != std::string::npos)
    return why = "a dot segment or encoded separator in the path", false;
  return true;
}

// the path is the prefix itself or goes on with '/', '?' or ':' (Alpaca's orders:by_client_order_id)
bool under(const std::string &path, const std::string &prefix) {
  if(path.rfind(prefix, 0) != 0) return false;
  return path.size() == prefix.size() || prefix.back() == '/' || path[prefix.size()] == '/' || path[prefix.size()] == ':';
}

struct Body {
  std::string *out;
  std::size_t max;
  bool over = false;
};
size_t on_body(char *p, size_t s, size_t n, void *u) {
  Body *b = static_cast<Body *>(u);
  size_t len = s * n;
  if(b->out->size() + len > b->max) {
    b->over = true;
    return 0;   // curl stops: the answer is cut
  }
  b->out->append(p, len);
  return len;
}

struct HeaderSink {
  Headers *h;
  std::size_t bytes = 0, max;
  bool over = false;
};
size_t on_header(char *p, size_t s, size_t n, void *u) {
  HeaderSink *k = static_cast<HeaderSink *>(u);
  size_t len = s * n;
  k->bytes += len;
  if(k->bytes > k->max) {
    k->over = true;
    return 0;
  }
  std::string line(p, len);
  while(!line.empty() && (line.back() == '\r' || line.back() == '\n')) line.pop_back();
  if(line.rfind("HTTP/", 0) == 0) {   // a new status line (after a 100 Continue): the headers start again
    k->h->clear();
    return len;
  }
  size_t c = line.find(':');
  if(c == std::string::npos) return len;
  std::string v = line.substr(c + 1);
  size_t a = v.find_first_not_of(" \t");
  k->h->push_back({line.substr(0, c), a == std::string::npos ? "" : v.substr(a)});
  return len;
}

bool tls_refused(CURLcode rc) {
  return rc == CURLE_PEER_FAILED_VERIFICATION || rc == CURLE_SSL_CACERT_BADFILE || rc == CURLE_SSL_CONNECT_ERROR ||
         rc == CURLE_SSL_CERTPROBLEM || rc == CURLE_SSL_ISSUER_ERROR;
}

struct Attempt {
  Reply reply;
  CURLcode rc = CURLE_OK;
  bool over = false;
  long ms = 0;
};

Attempt perform(const HttpsOptions &o, const std::string &method, const std::string &url, const Headers &headers,
                const std::string &body, const std::string &ctype) {
  Attempt a;
  CURL *c = curl_easy_init();
  if(!c) {
    a.rc = CURLE_FAILED_INIT;
    a.reply.error = "libcurl could not start";
    return a;
  }
  char err[CURL_ERROR_SIZE] = {0};
  curl_slist *hl = nullptr;
  for(const auto &h : headers) hl = curl_slist_append(hl, (h.first + ": " + h.second).c_str());
  if(!ctype.empty()) hl = curl_slist_append(hl, ("Content-Type: " + ctype).c_str());
  hl = curl_slist_append(hl, "Expect:");   // no 100-continue round trip
  curl_slist *to = nullptr;
  std::string text;
  Body sink{&text, o.max_response_bytes};
  HeaderSink hs{&a.reply.headers, 0, 64 * 1024};

  curl_easy_setopt(c, CURLOPT_URL, url.c_str());
  curl_easy_setopt(c, CURLOPT_PROTOCOLS_STR, "https");
  curl_easy_setopt(c, CURLOPT_REDIR_PROTOCOLS_STR, "https");
  curl_easy_setopt(c, CURLOPT_FOLLOWLOCATION, 0L);
  curl_easy_setopt(c, CURLOPT_SSL_VERIFYPEER, 1L);   // always: there is no switch for these two
  curl_easy_setopt(c, CURLOPT_SSL_VERIFYHOST, 2L);
  curl_easy_setopt(c, CURLOPT_SSLVERSION, static_cast<long>(CURL_SSLVERSION_TLSv1_2));
  curl_easy_setopt(c, CURLOPT_PROXY, "");
  curl_easy_setopt(c, CURLOPT_NOPROXY, "*");
  curl_easy_setopt(c, CURLOPT_NETRC, static_cast<long>(CURL_NETRC_IGNORED));
  curl_easy_setopt(c, CURLOPT_NOSIGNAL, 1L);
  curl_easy_setopt(c, CURLOPT_VERBOSE, 0L);
  curl_easy_setopt(c, CURLOPT_HTTP_VERSION, static_cast<long>(CURL_HTTP_VERSION_1_1));
  curl_easy_setopt(c, CURLOPT_CONNECTTIMEOUT_MS, o.connect_timeout_ms);
  curl_easy_setopt(c, CURLOPT_TIMEOUT_MS, o.timeout_ms);
  curl_easy_setopt(c, CURLOPT_MAXFILESIZE_LARGE, static_cast<curl_off_t>(o.max_response_bytes));
  curl_easy_setopt(c, CURLOPT_ERRORBUFFER, err);
  curl_easy_setopt(c, CURLOPT_USERAGENT, "osa-broker/1");
  curl_easy_setopt(c, CURLOPT_HTTPHEADER, hl);
  curl_easy_setopt(c, CURLOPT_WRITEFUNCTION, on_body);
  curl_easy_setopt(c, CURLOPT_WRITEDATA, &sink);
  curl_easy_setopt(c, CURLOPT_HEADERFUNCTION, on_header);
  curl_easy_setopt(c, CURLOPT_HEADERDATA, &hs);
  if(o.loopback_port > 0) {   // tests: the loopback mock and its test CA
    char lo[INET_ADDRSTRLEN] = {0};
    in_addr a{};
    a.s_addr = htonl(INADDR_LOOPBACK);
    inet_ntop(AF_INET, &a, lo, sizeof lo);   // the loopback address only: there is no other target for tests
    std::string map = std::string("::") + lo + ":" + std::to_string(o.loopback_port);
    to = curl_slist_append(to, map.c_str());
    curl_easy_setopt(c, CURLOPT_CONNECT_TO, to);
    curl_easy_setopt(c, CURLOPT_CAINFO, o.loopback_ca_file.c_str());
    curl_easy_setopt(c, CURLOPT_CAPATH, nullptr);
  }
  if(method == "GET") curl_easy_setopt(c, CURLOPT_HTTPGET, 1L);
  else {
    if(method != "POST") curl_easy_setopt(c, CURLOPT_CUSTOMREQUEST, method.c_str());
    if(method == "POST" || !body.empty()) {
      curl_easy_setopt(c, CURLOPT_POSTFIELDSIZE_LARGE, static_cast<curl_off_t>(body.size()));
      curl_easy_setopt(c, CURLOPT_POSTFIELDS, body.c_str());
    }
  }
  auto t0 = std::chrono::steady_clock::now();
  a.rc = curl_easy_perform(c);
  a.ms = static_cast<long>(std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::steady_clock::now() - t0).count());
  a.over = sink.over || hs.over || a.rc == CURLE_FILESIZE_EXCEEDED;
  if(a.rc == CURLE_OK && !a.over) {
    long code = 0;
    curl_easy_getinfo(c, CURLINFO_RESPONSE_CODE, &code);
    a.reply.status = static_cast<int>(code);
    a.reply.text = std::move(text);
    if(!a.reply.text.empty()) {
      a.reply.body = Json::parse(a.reply.text, nullptr, false);
      if(a.reply.body.is_discarded()) a.reply.body = Json();
    }
  } else {
    a.reply.status = 0;
    a.reply.headers.clear();
    if(a.over) a.reply.error = "the answer is over " + std::to_string(o.max_response_bytes) + " bytes (cut, refused)";
    else if(a.rc == CURLE_OPERATION_TIMEDOUT) a.reply.error = "timeout after " + std::to_string(a.ms) + " ms";
    else if(tls_refused(a.rc))
      a.reply.error = std::string("TLS refused (") + (err[0] ? err : curl_easy_strerror(a.rc)) + "): nothing was sent";
    else a.reply.error = std::string(curl_easy_strerror(a.rc)) + (err[0] ? std::string(": ") + err : "");
  }
  curl_slist_free_all(hl);
  curl_slist_free_all(to);
  curl_easy_cleanup(c);
  return a;
}

}  // namespace

std::string broker_network_path(const std::string &repo, const std::string &prod_data) {
  if(!prod_data.empty()) {
    std::string own = (fs::path(prod_data) / "etc" / "broker_network.json").string();
    std::error_code ec;
    if(fs::exists(own, ec)) return own;
  }
  return repo.empty() ? std::string() : (fs::path(repo) / "etc" / "broker_network.json").string();
}

NetworkSwitch load_broker_network(const std::string &repo, const std::string &prod_data) {
  NetworkSwitch s;
  s.path = broker_network_path(repo, prod_data);
  auto off = [&](const std::string &w) {
    s.enabled = false;
    s.why = "broker network off: " + w;
    return s;
  };
  if(s.path.empty()) return off("no etc/broker_network.json");
  J j;
  std::string err;
  if(!read_json(s.path, j, &err)) return off(s.path + " can't be read" + (err.empty() ? "" : " (" + err + ")"));
  if(!j.is_object()) return off(s.path + " is not a JSON object");
  for(auto it = j.begin(); it != j.end(); ++it)
    if(it.key() != "schema" && it.key() != "enabled" && it.key() != "description") return off(s.path + ": unknown key '" + it.key() + "'");
  if(j.contains("schema") && j["schema"] != "broker_network/1") return off(s.path + ": schema is not broker_network/1");
  if(!j.contains("enabled") || !j["enabled"].is_boolean()) return off(s.path + ": \"enabled\" is not true or false");
  if(!j["enabled"].get<bool>()) return off("\"enabled\" is false in " + s.path);
  s.enabled = true;
  s.why = "enabled in " + s.path;
  return s;
}

std::vector<BrokerHost> broker_hosts(const std::string &api, Mode mode) {
  bool live = mode == Mode::Live;
  if(api == "alpaca")
    return {{live ? "api.alpaca.markets" : "paper-api.alpaca.markets", {"/v2/account", "/v2/orders", "/v2/positions"}}};
  if(api == "schwab") {
    if(!live) return {};   // no paper account
    return {{"api.schwabapi.com", {"/trader/v1/accounts", "/v1/oauth/token"}}};
  }
  if(api == "tradestation")
    return {{live ? "api.tradestation.com" : "sim-api.tradestation.com", {"/v3/brokerage/accounts", "/v3/orderexecution/orders"}},
            {"signin.tradestation.com", {"/oauth/token"}}};
  return {};   // webull runs through its bridge; any other name has no host
}

std::string net_gate_check(const NetGate &g, const std::string &method, const std::string &url) {
  const std::string what = method + " " + g.api + " " + mode_name(g.mode);
  if(method != "GET" && method != "POST" && method != "PUT" && method != "PATCH" && method != "DELETE")
    return what + ": method not allowed";
  NetworkSwitch net = load_broker_network(g.repo, g.prod_data);
  if(!net.enabled) return what + ": " + net.why + " (nothing sent)";
  if(!g.prod) return what + ": no PROD check for this transport (nothing sent)";
  std::string p = g.prod(g.mode);
  if(!p.empty()) return what + ": the core may not call a " + mode_name(g.mode) + " host: " + p + " (nothing sent)";
  UrlParts u;
  std::string why;
  if(!split_url(url, u, why)) return what + ": " + why + " (nothing sent)";
  auto hosts = broker_hosts(g.api, g.mode);
  if(hosts.empty()) return what + ": " + g.api + " has no " + mode_name(g.mode) + " host (nothing sent)";
  for(const auto &h : hosts) {
    if(h.host != u.host) continue;
    for(const auto &pre : h.paths)
      if(under(u.path, pre)) return "";
    return what + ": " + u.host + u.path + " is not a trading path of " + g.api + " (nothing sent)";
  }
  Mode other = g.mode == Mode::Live ? Mode::Paper : Mode::Live;
  for(const auto &h : broker_hosts(g.api, other))
    if(h.host == u.host && h.host.find("signin.") != 0)
      return what + ": " + u.host + " is a " + mode_name(other) + " host; a " + mode_name(g.mode) + " transport never calls it (nothing sent)";
  return what + ": " + u.host + " is not a host of " + g.api + " (nothing sent)";
}

Transport https_transport(NetGate gate, HttpsOptions o) {
  curl_once();
  return [gate, o](const std::string &method, const std::string &url, const Headers &headers, const std::string &body,
                   const std::string &ctype) -> Reply {
    Redactor red;
    std::string rid;
    bool bad_header = false;
    for(const auto &h : headers) {
      if(secret_header(h.first)) {
        red.add(h.second);
        size_t sp = h.second.find(' ');   // "Bearer <token>"
        if(sp != std::string::npos) red.add(h.second.substr(sp + 1));
      }
      if(lower(h.first) == "x-request-id") rid = h.second;
      for(const std::string *s : {&h.first, &h.second})
        if(s->find_first_of("\r\n") != std::string::npos) bad_header = true;
      if(h.first.empty() || h.first.find(':') != std::string::npos) bad_header = true;
    }
    if(ctype.find_first_of("\r\n") != std::string::npos) bad_header = true;
    if(bad_header) throw BrokerError(method + " " + gate.api + ": a header with a line break or a bad name (nothing sent)", "config");
    Headers send = headers;
    if(rid.empty()) {
      rid = new_request_id();
      send.push_back({"X-Request-ID", rid});
    }
    UrlParts u;
    std::string why;
    split_url(url, u, why);
    const int attempts = method == "GET" ? 1 + std::max(0, o.get_retries) : 1;
    long backoff = o.retry_backoff_ms;
    Reply last;
    for(int i = 1; i <= attempts; i++) {
      std::string refuse = net_gate_check(gate, method, url);   // before every attempt: a switch off stops a retry too
      if(!refuse.empty()) {
        if(o.log) o.log(red("broker https: refused " + refuse));
        throw BrokerError(red(refuse), "config");
      }
      Attempt a = perform(o, method, url, send, body, ctype);
      a.reply.error = red(a.reply.error);
      if(o.log) {
        std::string theirs;
        for(const char *n : {"X-Request-ID", "Schwab-Client-CorrelId", "X-Correlation-ID"})
          if(theirs.empty()) theirs = a.reply.header(n);
        o.log(red("broker https: " + method + " " + u.host + u.path + " -> " +
                  (a.reply.status ? std::to_string(a.reply.status) : "no answer (" + a.reply.error + ")") + " in " + std::to_string(a.ms) +
                  " ms, " + std::to_string(a.reply.text.size()) + " bytes, attempt " + std::to_string(i) + "/" + std::to_string(attempts) +
                  ", request id " + rid + (theirs.empty() ? "" : ", broker id " + theirs)));
      }
      last = std::move(a.reply);
      bool again = i < attempts && !a.over && !tls_refused(a.rc) && (last.status == 0 || last.status >= 500);
      if(!again) break;
      std::this_thread::sleep_for(std::chrono::milliseconds(backoff));
      backoff *= 2;
    }
    return last;
  };
}

std::string https_library_version() {
  curl_once();
  const curl_version_info_data *v = curl_version_info(CURLVERSION_NOW);
  return std::string("libcurl ") + (v && v->version ? v->version : "?") + (v && v->ssl_version ? std::string(" (") + v->ssl_version + ")" : "");
}

}  // namespace brokerapi
}  // namespace osa
