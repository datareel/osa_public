// SPDX-License-Identifier: GPL-3.0-or-later
#include "api_http.h"

#include <cctype>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <filesystem>

#include "json_io.h"

namespace fs = std::filesystem;

namespace osa {
namespace brokerapi {

std::string Reply::header(const std::string &name) const {
  auto low = [](std::string s) {
    for(char &c : s) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
    return s;
  };
  for(const auto &h : headers)
    if(low(h.first) == low(name)) return h.second;
  return "";
}

double Reply::retry_after() const {
  std::string v = header("Retry-After");
  if(v.empty()) return -1;
  char *end = nullptr;
  double d = std::strtod(v.c_str(), &end);
  return end && *end == '\0' && d >= 0 ? d : -1;
}

Transport no_transport() {
  return [](const std::string &method, const std::string &, const Headers &, const std::string &, const std::string &) -> Reply {
    throw BrokerError(method + ": not connected (this build has no broker transport; no call is made before the owner's confirm)", "config");
  };
}

std::string url_part(const std::string &s) {
  std::string out;
  for(unsigned char c : s) {
    if(std::isalnum(c) || c == '-' || c == '_' || c == '.' || c == '~') out += static_cast<char>(c);
    else {
      char b[4];
      std::snprintf(b, sizeof b, "%%%02X", c);
      out += b;
    }
  }
  return out;
}

std::string form_encode(const std::vector<std::pair<std::string, std::string>> &fields) {
  std::string out;
  for(const auto &f : fields) out += (out.empty() ? "" : "&") + url_part(f.first) + "=" + url_part(f.second);
  return out;
}

BrokerError reply_error(const std::string &what, const Reply &r, const std::string &code, const std::string &msg) {
  std::string m = what + ": " + (r.status ? "HTTP " + std::to_string(r.status) : "no answer (" + r.error + ")") +
                  (code.empty() ? "" : " " + code) + (msg.empty() ? "" : " " + msg);
  BrokerError e(m, classify(r.status, code, msg), r.status, code);
  e.retry_after = r.retry_after();
  return e;
}

OAuth::OAuth(std::string token_url, std::string client_id, std::string client_secret, std::string refresh_token,
             std::string refresh_name, Transport http, std::function<double()> now,
             std::function<void(const std::string &, const std::string &)> saver)
    : url_(std::move(token_url)), id_(std::move(client_id)), secret_(std::move(client_secret)), refresh_(std::move(refresh_token)),
      refresh_name_(std::move(refresh_name)), http_(std::move(http)), now_(std::move(now)), saver_(std::move(saver)) {
  if(!now_) now_ = [] { return std::chrono::duration<double>(std::chrono::system_clock::now().time_since_epoch()).count(); };
}

std::string OAuth::access_token(Redactor &redact) {
  if(!access_.empty() && now_() < expires_ - 60) return access_;
  if(refresh_.empty()) throw BrokerError("oauth: no refresh token (log in once and save it in the key store)", "auth");
  redact.add(id_);
  redact.add(secret_);
  redact.add(refresh_);
  std::string body = form_encode({{"grant_type", "refresh_token"}, {"refresh_token", refresh_}, {"client_id", id_}, {"client_secret", secret_}});
  Reply r = http_("POST", url_, {{"Accept", "application/json"}}, body, "application/x-www-form-urlencoded");
  if(r.status != 200 || !r.body.is_object() || !r.body.contains("access_token")) {
    std::string code = r.body.is_object() ? r.body.value("error", "") : "";
    BrokerError e = reply_error("oauth refresh", r, code, r.body.is_object() ? r.body.value("error_description", "") : "");
    throw BrokerError(redact(e.what()), r.status == 400 || r.status == 401 ? "auth" : e.error_class, e.status, e.code);
  }
  access_ = r.body["access_token"].get<std::string>();
  redact.add(access_);
  double ttl = r.body.contains("expires_in") && r.body["expires_in"].is_number() ? r.body["expires_in"].get<double>() : 600;
  expires_ = now_() + ttl;
  refreshes_++;
  if(r.body.contains("refresh_token") && r.body["refresh_token"].is_string()) {
    std::string nr = r.body["refresh_token"].get<std::string>();
    if(!nr.empty() && nr != refresh_) {
      refresh_ = nr;
      redact.add(nr);
      if(saver_) saver_(refresh_name_, nr);
    }
  }
  return access_;
}

IdMap::IdMap(std::string state_dir) : path_(state_dir.empty() ? "" : (fs::path(state_dir) / "order_map.json").string()) {
  J j;
  if(!path_.empty() && read_json(path_, j) && j.is_object())
    for(auto it = j.begin(); it != j.end(); ++it)
      if(it.value().is_array())
        for(const auto &x : it.value())
          if(x.is_string()) ids_[it.key()].push_back(x.get<std::string>());
}

void IdMap::save() const {
  if(path_.empty()) return;
  J j = J::object();
  for(const auto &kv : ids_) j[kv.first] = kv.second;
  if(!atomic_write(path_, j.dump(1) + "\n")) throw BrokerError("order map: can't write " + path_, "config");
}

void IdMap::add(const std::string &cid, const std::string &broker_id) {
  if(broker_id.empty()) return;
  auto &v = ids_[cid];
  if(std::find(v.begin(), v.end(), broker_id) != v.end()) return;
  v.push_back(broker_id);
  save();
}

const std::vector<std::string> *IdMap::chain(const std::string &cid) const {
  auto it = ids_.find(cid);
  return it == ids_.end() ? nullptr : &it->second;
}

std::string IdMap::newest(const std::string &cid) const {
  auto c = chain(cid);
  return c && !c->empty() ? c->back() : "";
}

std::string IdMap::cid_of(const std::string &broker_id) const {
  for(const auto &kv : ids_)
    for(const auto &b : kv.second)
      if(b == broker_id) return kv.first;
  return "";
}

}  // namespace brokerapi
}  // namespace osa
