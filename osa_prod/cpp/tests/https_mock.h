// SPDX-License-Identifier: GPL-3.0-or-later
// https_mock.h: a loopback HTTPS server for the broker transport tests (OpenSSL). It listens on the loopback address
// only, on a port the kernel picks, with a TEST ONLY certificate made when the test starts (certs(): a throwaway CA
// and its certificates in a scratch folder, valid two days; nothing is committed); one thread per connection, one
// request per connection (Connection: close). The handler answers each request; every request is kept (method,
// target, host, headers, body) so a test can check what reached the "broker". Nothing here leaves the machine.
#ifndef OSA_HTTPS_MOCK_H
#define OSA_HTTPS_MOCK_H

#include <arpa/inet.h>
#include <netinet/in.h>
#include <openssl/err.h>
#include <openssl/evp.h>
#include <openssl/pem.h>
#include <openssl/ssl.h>
#include <openssl/x509v3.h>
#include <poll.h>
#include <signal.h>
#include <sys/socket.h>
#include <unistd.h>

#include <algorithm>
#include <cstdio>
#include <atomic>
#include <cctype>
#include <chrono>
#include <functional>
#include <mutex>
#include <stdexcept>
#include <string>
#include <thread>
#include <utility>
#include <vector>

#include "test_main.h"

namespace mock {

struct Request {
  std::string method, target, host, body;
  std::vector<std::pair<std::string, std::string>> headers;
  std::string header(const std::string &name) const {
    auto low = [](std::string s) {
      for(char &c : s) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
      return s;
    };
    for(const auto &h : headers)
      if(low(h.first) == low(name)) return h.second;
    return "";
  }
};

struct Response {
  int status = 200;
  std::string body;
  std::vector<std::pair<std::string, std::string>> headers;
  int delay_ms = 0;            // wait before answering (a timeout test)
  std::size_t pad_bytes = 0;   // add this many bytes to the body (a size limit test)
};

inline Response respond(int status, std::string body, std::vector<std::pair<std::string, std::string>> headers = {}) {
  Response r;
  r.status = status;
  r.body = std::move(body);
  r.headers = std::move(headers);
  return r;
}

using Handler = std::function<Response(const Request &)>;

// ---- the test certificates, made at run time (OpenSSL, EC P-256), never committed:
//   ca.pem          a throwaway CA (its key is never written to disk)
//   server.*        the mock's certificate, signed by that CA, for the REST brokers' trading / OAuth host names
//   untrusted.*     the same names, self-signed: the transport must refuse it
//   wronghost.*     signed by the CA for localhost only: the transport must refuse it (host name mismatch)
inline const char *kBrokerHostNames =
    "DNS:paper-api.alpaca.markets,DNS:api.alpaca.markets,DNS:api.schwabapi.com,DNS:sim-api.tradestation.com,"
    "DNS:api.tradestation.com,DNS:signin.tradestation.com";

inline void add_ext(X509 *x, X509 *issuer, int nid, const char *value) {
  X509V3_CTX ctx;
  X509V3_set_ctx_nodb(&ctx);
  X509V3_set_ctx(&ctx, issuer, x, nullptr, nullptr, 0);
  X509_EXTENSION *e = X509V3_EXT_conf_nid(nullptr, &ctx, nid, value);
  if(!e) throw std::runtime_error("mock: certificate extension");
  X509_add_ext(x, e, -1);
  X509_EXTENSION_free(e);
}

// a certificate for key, signed by issuer (nullptr: self-signed)
inline X509 *make_cert(EVP_PKEY *key, const char *cn, X509 *issuer, EVP_PKEY *issuer_key, bool ca, const std::string &san, long serial) {
  X509 *x = X509_new();
  X509_set_version(x, 2);
  ASN1_INTEGER_set(X509_get_serialNumber(x), serial);
  X509_gmtime_adj(X509_getm_notBefore(x), -3600);
  X509_gmtime_adj(X509_getm_notAfter(x), 2 * 86400);
  X509_set_pubkey(x, key);
  X509_NAME *n = X509_get_subject_name(x);
  X509_NAME_add_entry_by_txt(n, "CN", MBSTRING_ASC, reinterpret_cast<const unsigned char *>(cn), -1, -1, 0);
  X509_set_issuer_name(x, issuer ? X509_get_subject_name(issuer) : n);
  X509 *signer = issuer ? issuer : x;
  add_ext(x, signer, NID_basic_constraints, ca ? "critical,CA:TRUE" : "critical,CA:FALSE");
  add_ext(x, signer, NID_key_usage, ca ? "critical,keyCertSign,cRLSign" : "critical,digitalSignature");
  add_ext(x, signer, NID_subject_key_identifier, "hash");
  if(!ca) {
    add_ext(x, signer, NID_ext_key_usage, "serverAuth");
    add_ext(x, signer, NID_subject_alt_name, san.c_str());
  }
  if(issuer) add_ext(x, signer, NID_authority_key_identifier, "keyid");
  if(X509_sign(x, issuer_key ? issuer_key : key, EVP_sha256()) <= 0) throw std::runtime_error("mock: certificate signing");
  return x;
}

inline void write_pem(const std::string &path, X509 *x, EVP_PKEY *key) {
  FILE *f = std::fopen(path.c_str(), "w");
  if(!f) throw std::runtime_error("mock: can't write " + path);
  bool ok = key ? PEM_write_PrivateKey(f, key, nullptr, nullptr, 0, nullptr, nullptr) == 1 : PEM_write_X509(f, x) == 1;
  std::fclose(f);
  if(!ok) throw std::runtime_error("mock: PEM " + path);
}

// The folder of this process's test certificates (made once)
inline const std::string &certs() {
  static const std::string dir = [] {
    std::string d = osa_test::scratch("https_certs");
    EVP_PKEY *ca_key = EVP_EC_gen("P-256");
    X509 *ca = make_cert(ca_key, "osa TEST ONLY loopback CA", nullptr, nullptr, true, "", 1);
    write_pem(d + "/ca.pem", ca, nullptr);
    struct One {
      const char *name, *cn;
      bool self;
      std::string san;
    };
    long serial = 2;
    for(const One &o : {One{"server", "osa TEST ONLY server", false, kBrokerHostNames}, One{"untrusted", "osa TEST ONLY untrusted", true, kBrokerHostNames},
                        One{"wronghost", "osa TEST ONLY wronghost", false, "DNS:localhost"}}) {
      EVP_PKEY *k = EVP_EC_gen("P-256");
      X509 *x = o.self ? make_cert(k, o.cn, nullptr, nullptr, false, o.san, serial++) : make_cert(k, o.cn, ca, ca_key, false, o.san, serial++);
      write_pem(d + "/" + o.name + ".pem", x, nullptr);
      write_pem(d + "/" + o.name + ".key", nullptr, k);
      X509_free(x);
      EVP_PKEY_free(k);
    }
    X509_free(ca);
    EVP_PKEY_free(ca_key);   // the CA key is never written: no other certificate can be made from it
    return d;
  }();
  return dir;
}
inline std::string fixture(const std::string &name) { return certs() + "/" + name; }

class Server {
public:
  // cert: "server" (trusted), "untrusted" (self-signed), "wronghost" (another name)
  Server(Handler h, const std::string &cert = "server") : handler_(std::move(h)) {
    ::signal(SIGPIPE, SIG_IGN);   // a client that gave up (timeout) must not kill the test
    ctx_ = SSL_CTX_new(TLS_server_method());
    if(!ctx_ || SSL_CTX_use_certificate_file(ctx_, fixture(cert + ".pem").c_str(), SSL_FILETYPE_PEM) != 1 ||
       SSL_CTX_use_PrivateKey_file(ctx_, fixture(cert + ".key").c_str(), SSL_FILETYPE_PEM) != 1)
      throw std::runtime_error("mock: can't load the test certificate " + cert);
    fd_ = ::socket(AF_INET, SOCK_STREAM, 0);
    int one = 1;
    ::setsockopt(fd_, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
    sockaddr_in a{};
    a.sin_family = AF_INET;
    a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    a.sin_port = 0;
    if(::bind(fd_, reinterpret_cast<sockaddr *>(&a), sizeof a) != 0 || ::listen(fd_, 64) != 0) throw std::runtime_error("mock: bind");
    socklen_t len = sizeof a;
    ::getsockname(fd_, reinterpret_cast<sockaddr *>(&a), &len);
    port_ = ntohs(a.sin_port);
    acceptor_ = std::thread([this] { loop(); });
  }
  ~Server() {
    stop_ = true;
    if(acceptor_.joinable()) acceptor_.join();
    std::vector<std::thread> ts;
    {
      std::lock_guard<std::mutex> l(m_);
      ts.swap(conns_);
    }
    for(auto &t : ts)
      if(t.joinable()) t.join();
    ::close(fd_);
    SSL_CTX_free(ctx_);
  }
  int port() const { return port_; }
  int connections() const { return connections_; }
  int handshakes_failed() const { return tls_failed_; }
  int requests() const { return requests_; }
  std::vector<Request> seen() {
    std::lock_guard<std::mutex> l(m_);
    return seen_;
  }
  void set_handler(Handler h) {
    std::lock_guard<std::mutex> l(hm_);
    handler_ = std::move(h);
  }

private:
  void loop() {
    while(!stop_) {
      pollfd p{fd_, POLLIN, 0};
      if(::poll(&p, 1, 50) <= 0) continue;
      int c = ::accept(fd_, nullptr, nullptr);
      if(c < 0) continue;
      connections_++;
      std::lock_guard<std::mutex> l(m_);
      conns_.emplace_back([this, c] { serve(c); });
    }
  }
  static bool read_some(SSL *s, std::string &buf) {
    char b[4096];
    int n = SSL_read(s, b, sizeof b);
    if(n <= 0) return false;
    buf.append(b, static_cast<size_t>(n));
    return true;
  }
  void serve(int c) {
    timeval tv{5, 0};
    ::setsockopt(c, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof tv);
    SSL *s = SSL_new(ctx_);
    SSL_set_fd(s, c);
    if(SSL_accept(s) != 1) {
      tls_failed_++;
      SSL_free(s);
      ::close(c);
      return;
    }
    std::string buf;
    size_t end;
    while((end = buf.find("\r\n\r\n")) == std::string::npos)
      if(!read_some(s, buf) || buf.size() > 1 << 20) return done(s, c);
    Request r;
    std::string head = buf.substr(0, end);
    std::string body = buf.substr(end + 4);
    size_t eol = head.find("\r\n");
    std::string first = head.substr(0, eol);
    size_t sp1 = first.find(' '), sp2 = first.rfind(' ');
    r.method = first.substr(0, sp1);
    r.target = first.substr(sp1 + 1, sp2 - sp1 - 1);
    size_t pos = eol == std::string::npos ? head.size() : eol + 2;
    size_t clen = 0;
    while(pos < head.size()) {
      size_t e = head.find("\r\n", pos);
      if(e == std::string::npos) e = head.size();
      std::string line = head.substr(pos, e - pos);
      size_t k = line.find(':');
      if(k != std::string::npos) {
        std::string v = line.substr(k + 1);
        v.erase(0, v.find_first_not_of(' '));
        r.headers.push_back({line.substr(0, k), v});
      }
      pos = e + 2;
    }
    if(!r.header("Content-Length").empty()) clen = std::stoul(r.header("Content-Length"));
    while(body.size() < clen)
      if(!read_some(s, body)) return done(s, c);
    r.body = body.substr(0, clen);
    r.host = r.header("Host");
    {
      std::lock_guard<std::mutex> l(m_);
      seen_.push_back(r);
    }
    requests_++;
    Response a;
    {
      std::lock_guard<std::mutex> l(hm_);
      a = handler_(r);
    }
    for(int waited = 0; waited < a.delay_ms && !stop_; waited += 10) std::this_thread::sleep_for(std::chrono::milliseconds(10));
    std::string b = a.body + std::string(a.pad_bytes, 'x');
    std::string out = "HTTP/1.1 " + std::to_string(a.status) + " MOCK\r\nContent-Length: " + std::to_string(b.size()) +
                      "\r\nConnection: close\r\nX-Request-ID: mock-" + std::to_string(requests_.load()) + "\r\n";
    for(const auto &h : a.headers) out += h.first + ": " + h.second + "\r\n";
    if(!b.empty() && std::none_of(a.headers.begin(), a.headers.end(), [](const auto &h) { return h.first == "Content-Type"; }))
      out += "Content-Type: application/json\r\n";
    out += "\r\n" + b;
    size_t off = 0;
    while(off < out.size()) {
      int n = SSL_write(s, out.data() + off, static_cast<int>(std::min<size_t>(out.size() - off, 1 << 16)));
      if(n <= 0) break;
      off += static_cast<size_t>(n);
    }
    done(s, c);
  }
  static void done(SSL *s, int c) {
    SSL_shutdown(s);
    SSL_free(s);
    ::close(c);
  }

  Handler handler_;
  SSL_CTX *ctx_ = nullptr;
  int fd_ = -1, port_ = 0;
  std::atomic<bool> stop_{false};
  std::atomic<int> connections_{0}, tls_failed_{0}, requests_{0};
  std::thread acceptor_;
  std::mutex m_, hm_;
  std::vector<std::thread> conns_;
  std::vector<Request> seen_;
};

}  // namespace mock

#endif
