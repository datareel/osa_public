// SPDX-License-Identifier: GPL-3.0-or-later
// api_bridge.cpp: the JSON-lines bridge to a Python broker (api_bridge.h); ooa_prod's bridge_broker.cpp.
#include "api_bridge.h"

#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <sys/prctl.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#include <unistd.h>

#include <cerrno>
#include <cstdlib>
#include <cstring>

namespace osa {
namespace brokerapi {

namespace {
std::optional<double> onum(const Json &j, const char *k) {
  if(j.is_object() && j.contains(k) && j[k].is_number()) return j[k].get<double>();
  return std::nullopt;
}
std::string ostr(const Json &j, const char *k) {
  if(j.is_object() && j.contains(k) && j[k].is_string()) return j[k].get<std::string>();
  return "";
}
}  // namespace

OrderStatus order_status_from_json(const Json &j) {
  OrderStatus s;
  s.client_order_id = ostr(j, "client_order_id");
  s.broker_order_id = ostr(j, "broker_order_id");
  s.status = ostr(j, "status").empty() ? "unknown" : ostr(j, "status");
  s.filled_qty = onum(j, "filled_qty").value_or(0);
  s.avg_fill_price = onum(j, "avg_fill_price");
  s.raw = j.is_object() && j.contains("raw") ? j["raw"] : Json();
  return s;
}

BridgeBroker::BridgeBroker(const std::string &api, Mode mode, bool read_only, Capabilities caps,
                           const std::vector<std::string> &argv, const std::string &pythonpath, double timeout_sec,
                           const std::vector<std::pair<std::string, std::string>> &keys)
    : ApiBroker(api, mode, read_only, caps), timeout_(timeout_sec) {
  if(argv.empty()) throw BrokerError("bridge: no command", "config");
  for(const auto &kv : keys) redact_.add(kv.second);
  int in[2], out[2];
  if(pipe2(in, O_CLOEXEC) != 0) throw BrokerError("bridge: pipe failed", "bridge");
  if(pipe2(out, O_CLOEXEC) != 0) {
    ::close(in[0]);
    ::close(in[1]);
    throw BrokerError("bridge: pipe failed", "bridge");
  }
  // a short clean environment: no key of this process's environment reaches the child
  std::vector<std::string> envs;
  for(const char *n : {"PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "USER", "LOGNAME", "TZ"})
    if(const char *v = std::getenv(n)) envs.push_back(std::string(n) + "=" + v);
  if(!pythonpath.empty()) envs.push_back("PYTHONPATH=" + pythonpath);
  std::vector<char *> ev;
  for(auto &s : envs) ev.push_back(const_cast<char *>(s.c_str()));
  ev.push_back(nullptr);
  std::vector<char *> av;
  for(const auto &s : argv) av.push_back(const_cast<char *>(s.c_str()));
  av.push_back(nullptr);
  const pid_t parent = ::getpid();
  pid_ = fork();
  if(pid_ < 0) throw BrokerError("bridge: fork failed", "bridge");
  if(pid_ == 0) {
    ::prctl(PR_SET_PDEATHSIG, SIGTERM);   // the bridge ends with its parent
    if(::getppid() != parent) _exit(126);
    dup2(in[0], 0);
    dup2(out[1], 1);
    if(::syscall(SYS_close_range, 3U, ~0U, 0U) != 0)
      for(int fd = 3; fd < 1024; fd++) ::close(fd);
    if(::chdir("/") != 0) _exit(126);   // nothing in the parent's working folder can be imported
    execvpe(av[0], av.data(), ev.data());
    _exit(127);
  }
  ::close(in[0]);
  ::close(out[1]);
  wfd_ = in[1];
  rfd_ = out[0];
  signal(SIGPIPE, SIG_IGN);
  Json k = Json::object();
  for(const auto &kv : keys) k[kv.first] = kv.second;
  std::string line = Json{{"keys", k}}.dump() + "\n";
  for(auto &kv : k.items()) {   // the JSON's copies of the keys are zeroed
    std::string &v = kv.value().get_ref<std::string &>();
    volatile char *z = v.empty() ? nullptr : &v[0];
    for(std::size_t i = 0; i < v.size(); i++) z[i] = 0;
  }
  std::size_t off = 0;
  while(off < line.size()) {
    ssize_t n = ::write(wfd_, line.data() + off, line.size() - off);
    if(n <= 0) break;   // the child died: the first request reports it
    off += static_cast<std::size_t>(n);
  }
  volatile char *z = &line[0];
  for(std::size_t i = 0; i < line.size(); i++) z[i] = 0;
}

void BridgeBroker::save_session() {
  if(!saver_) return;
  Json r = request("session_token", Json::object());
  if(r.is_object() && r.value("changed", false)) {
    std::string name = ostr(r, "name"), value = ostr(r, "value");
    if(!name.empty() && !value.empty()) saver_(name, value);
  }
}

BridgeBroker::~BridgeBroker() {
  try {
    save_session();
  } catch(...) {
  }
  if(wfd_ >= 0) ::close(wfd_);
  if(rfd_ >= 0) ::close(rfd_);
  if(pid_ > 0) {
    int st;
    for(int i = 0; i < 50; i++) {
      if(waitpid(pid_, &st, WNOHANG) == pid_) return;
      usleep(100000);
    }
    kill(pid_, SIGTERM);
    for(int i = 0; i < 30; i++) {
      if(waitpid(pid_, &st, WNOHANG) == pid_) return;
      usleep(100000);
    }
    kill(pid_, SIGKILL);
    waitpid(pid_, &st, 0);
  }
}

std::string BridgeBroker::read_line() {
  while(true) {
    auto nl = buf_.find('\n');
    if(nl != std::string::npos) {
      std::string l = buf_.substr(0, nl);
      buf_.erase(0, nl + 1);
      return l;
    }
    struct pollfd p = {rfd_, POLLIN, 0};
    int rc = ::poll(&p, 1, static_cast<int>(timeout_ * 1000));
    if(rc < 0 && errno == EINTR) continue;
    if(rc == 0) throw BrokerError("bridge: no answer in " + std::to_string(static_cast<int>(timeout_)) + " s", "infra", 0, "BRIDGE_TIMEOUT");
    if(rc < 0) throw BrokerError("bridge: poll failed", "bridge", 0, "BRIDGE_DOWN");
    char tmp[65536];
    ssize_t n = ::read(rfd_, tmp, sizeof(tmp));
    if(n <= 0) throw BrokerError("bridge: the bridge exited", "bridge", 0, "BRIDGE_DOWN");
    buf_.append(tmp, static_cast<std::size_t>(n));
  }
}

Json BridgeBroker::request(const std::string &call, const Json &args) {
  Json req = {{"id", ++id_}, {"call", call}, {"args", args.is_null() ? Json::object() : args}};
  std::string line = req.dump() + "\n";
  std::size_t off = 0;
  while(off < line.size()) {
    ssize_t n = ::write(wfd_, line.data() + off, line.size() - off);
    if(n <= 0) throw BrokerError("bridge: write failed (the bridge exited?)", "bridge", 0, "BRIDGE_DOWN");
    off += static_cast<std::size_t>(n);
  }
  Json r;
  while(true) {
    std::string resp = read_line();
    r = Json::parse(resp, nullptr, false);
    // never the line itself in an error: an SDK's stray output may hold an account figure or a token
    if(r.is_discarded() || !r.is_object())
      throw BrokerError("bridge: an answer that is not JSON (" + std::to_string(resp.size()) + " bytes)", "bridge", 0, "BRIDGE_BAD");
    const Json &rid = r.contains("id") ? r["id"] : Json();
    if(rid.is_number_integer() && rid.get<long long>() < id_) continue;
    if(!rid.is_number_integer() || rid.get<long long>() != id_) throw BrokerError("bridge: answer out of order", "bridge", 0, "BRIDGE_BAD");
    break;
  }
  if(r.value("ok", false)) {
    Json result = r.contains("result") ? r["result"] : Json();
    if(saver_ && !asked_session_ && call != "session_token") {
      asked_session_ = true;
      try {
        save_session();
      } catch(const BrokerError &) {
      }
    }
    return result;
  }
  const Json e = r.contains("error") && r["error"].is_object() ? r["error"] : Json::object();
  int st = e.contains("status") && e["status"].is_number() ? e["status"].get<int>() : 0;
  BrokerError err(redact_(ostr(e, "message").empty() ? "bridge: an error with no message" : ostr(e, "message")),
                  ostr(e, "class").empty() ? "infra" : ostr(e, "class"), st, ostr(e, "code"));
  err.retry_after = onum(e, "retry_after").value_or(-1);
  throw err;
}

AccountSummary BridgeBroker::account() {
  spend("account");
  Json j = request("account", Json::object());
  AccountSummary a;
  a.account_id = ostr(j, "account_id");
  redact_.add(a.account_id);
  a.account_type = ostr(j, "account_type");
  a.cash = onum(j, "cash");
  a.buying_power = onum(j, "buying_power");
  a.equity = onum(j, "equity");
  return a;
}

std::vector<ApiPosition> BridgeBroker::positions() {
  spend("positions");
  std::vector<ApiPosition> out;
  Json list = request("positions", Json::object());
  if(list.is_array())
    for(const auto &p : list) {
      ApiPosition x;
      x.symbol = ostr(p, "symbol");
      x.quantity = onum(p, "quantity").value_or(0);
      x.avg_price = onum(p, "avg_price");
      out.push_back(x);
    }
  return out;
}

OrderStatus BridgeBroker::order(const std::string &cid) {
  spend("order");
  return order_status_from_json(request("order", {{"client_order_id", cid}}));
}

std::vector<OrderStatus> BridgeBroker::open_orders() {
  spend("open_orders");
  std::vector<OrderStatus> out;
  Json list = request("open_orders", Json::object());
  if(list.is_array())
    for(const auto &j : list) out.push_back(order_status_from_json(j));
  return out;
}

OrderStatus BridgeBroker::do_place(const StockOrder &o) { return order_status_from_json(request("place", {{"order", o.to_json()}})); }

OrderStatus BridgeBroker::do_cancel(const std::string &cid) {
  return order_status_from_json(request("cancel", {{"client_order_id", cid}}));
}

OrderStatus BridgeBroker::do_replace(const std::string &cid, const OrderChange &c) {
  return order_status_from_json(request("replace", {{"client_order_id", cid}, {"change", c.to_json()}}));
}

}  // namespace brokerapi
}  // namespace osa
