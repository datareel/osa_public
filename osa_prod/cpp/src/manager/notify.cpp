// SPDX-License-Identifier: GPL-3.0-or-later
#include "notify.h"

#include <fcntl.h>
#include <signal.h>
#include <sys/wait.h>
#include <unistd.h>

#include <algorithm>
#include <chrono>
#include <cstring>
#include <thread>

#include "json_io.h"

namespace osa {

namespace {
bool credential_key(std::string k) {
  std::transform(k.begin(), k.end(), k.begin(), ::tolower);
  for(const char *w : {"key", "secret", "token", "password", "passwd", "user"})
    if(k.find(w) != std::string::npos) return true;
  return false;
}
bool argv_of(const J &j, const char *k, std::vector<std::string> &out, std::string &err) {
  if(!j.contains(k)) return true;
  const J &a = j[k];
  if(!a.is_array() || a.size() > 16) {
    err = std::string("etc/notify.json: ") + k + " must be a list (the program, then its words)";
    return false;
  }
  for(const J &w : a) {
    if(!w.is_string()) {
      err = std::string("etc/notify.json: ") + k + ": every word is text";
      return false;
    }
    out.push_back(w.get<std::string>());
  }
  if(!out.empty() && (out[0].empty() || out[0][0] != '/')) {
    err = std::string("etc/notify.json: ") + k + ": the program needs an absolute path";
    out.clear();
    return false;
  }
  return true;
}
}  // namespace

NotifyConfig load_notify(const std::string &prod_data) {
  NotifyConfig c;
  std::string p = prod_data + "/etc/notify.json";
  J j;
  std::string why;
  if(prod_data.empty() || access(p.c_str(), F_OK) != 0) return c;
  if(!read_json(p, j, &why) || !j.is_object()) {
    c.error = "etc/notify.json: " + (why.empty() ? "not a JSON object" : why);
    return c;
  }
  for(auto it = j.begin(); it != j.end(); ++it) {
    const std::string &k = it.key();
    if(credential_key(k)) {
      c.error = "etc/notify.json: " + k + ": keys never go in a file (the senders read the key store)";
      return c;
    }
    if(k != "schema" && k != "push" && k != "mail" && k != "trade_report" && k != "alerts_push" && k != "note") {
      c.error = "etc/notify.json: unknown key " + k;
      return c;
    }
  }
  if(j.value("schema", "") != "notify/1") {
    c.error = "etc/notify.json: needs schema notify/1";
    return c;
  }
  if(j.contains("trade_report") && !j["trade_report"].is_boolean()) {
    c.error = "etc/notify.json: trade_report must be true or false";
    return c;
  }
  if(j.contains("alerts_push") && !j["alerts_push"].is_boolean()) {
    c.error = "etc/notify.json: alerts_push must be true or false";
    return c;
  }
  NotifyConfig n;
  if(!argv_of(j, "push", n.push, c.error) || !argv_of(j, "mail", n.mail, c.error)) return c;
  n.trade_report = j.value("trade_report", true);
  n.alerts_push = j.value("alerts_push", false);
  n.configured = true;
  return n;
}

int run_with_stdin(const std::vector<std::string> &argv, const std::string &input, const std::vector<std::string> &env, int timeout_sec) {
  if(argv.empty()) return 2;
  int fds[2];
  if(pipe(fds) != 0) return 1;
  pid_t p = fork();
  if(p < 0) {
    close(fds[0]);
    close(fds[1]);
    return 1;
  }
  if(p == 0) {
    setpgid(0, 0);
    dup2(fds[0], 0);
    int dn = open("/dev/null", O_WRONLY);
    if(dn >= 0) dup2(dn, 1);   // the sender's own output is not the report's
    for(int fd = 3; fd < 1024; fd++) close(fd);
    for(const auto &e : env) putenv(const_cast<char *>(e.c_str()));
    std::vector<char *> av;
    for(const auto &a : argv) av.push_back(const_cast<char *>(a.c_str()));
    av.push_back(nullptr);
    execv(av[0], av.data());
    _exit(127);
  }
  close(fds[0]);
  signal(SIGPIPE, SIG_IGN);
  size_t off = 0;
  while(off < input.size()) {
    ssize_t w = write(fds[1], input.data() + off, input.size() - off);
    if(w <= 0) break;
    off += static_cast<size_t>(w);
  }
  close(fds[1]);
  auto end = std::chrono::steady_clock::now() + std::chrono::seconds(timeout_sec);
  int st = 0;
  for(;;) {
    pid_t r = waitpid(p, &st, WNOHANG);
    if(r == p) break;
    if(r < 0) return 1;
    if(std::chrono::steady_clock::now() >= end) {
      kill(-p, SIGKILL);
      waitpid(p, &st, 0);
      return 1;
    }
    std::this_thread::sleep_for(std::chrono::milliseconds(50));
  }
  return WIFEXITED(st) ? WEXITSTATUS(st) : 1;
}

int CommandSender::push(const std::string &text) {
  if(cfg_.push.empty()) return 2;
  return run_with_stdin(cfg_.push, text, {"OSA_ALERT_PUSH_PRIORITY=0"}, timeout_);
}

int CommandSender::mail(const std::string &subject, const std::string &body) {
  if(cfg_.mail.empty()) return 2;
  std::vector<std::string> av = cfg_.mail;
  av.push_back(subject);
  return run_with_stdin(av, body, {}, timeout_);
}

}  // namespace osa
