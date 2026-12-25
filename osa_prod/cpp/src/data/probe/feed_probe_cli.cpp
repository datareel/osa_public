// SPDX-License-Identifier: GPL-3.0-or-later
// feed_probe_cli.cpp: `osa_services providers check --probe [--symbol S] [--now UTC_SECONDS]` (feed_probe.h). The guard
// first (osa_prod owns the feeds AND the job feed_probe is enabled), then the live fetcher the services use, the plan, the
// file var/ready/feed_probe_<day>.json and, on a FAIL, the alert. Exit 1 on any FAIL; 0 when held.
#include <sys/select.h>
#include <sys/wait.h>
#include <unistd.h>

#include <chrono>
#include <csignal>
#include <cstring>
#include <ctime>
#include <filesystem>
#include <iostream>
#include <thread>

#include "feed_probe.h"
#include "market_fetch.h"
#include "news_keys.h"
#include "rate_limit.h"

namespace osa::probe {

namespace fs = std::filesystem;

namespace {

// One run of a program (execv, no shell), stdout and stderr captured, killed after timeout_sec; rc -1: not started /
// killed. The Level 2 hook runs `osa broker depth-shadow` this way: the broker side (its HALT, live switch and
// network gate, and its bridge) stays in the osa program, out of this data program (CTest broker_https_isolation).
int run_capture(const std::vector<std::string> &argv, int timeout_sec, std::string &out) {
  int fd[2];
  if(::pipe(fd) != 0) return -1;
  pid_t pid = ::fork();
  if(pid < 0) {
    ::close(fd[0]);
    ::close(fd[1]);
    return -1;
  }
  if(pid == 0) {
    ::dup2(fd[1], 1);
    ::dup2(fd[1], 2);
    ::close(fd[0]);
    ::close(fd[1]);
    std::vector<char *> a;
    for(const auto &x : argv) a.push_back(const_cast<char *>(x.c_str()));
    a.push_back(nullptr);
    ::execv(a[0], a.data());
    ::_exit(127);
  }
  ::close(fd[1]);
  auto end = std::chrono::steady_clock::now() + std::chrono::seconds(timeout_sec);
  char buf[4096];
  int status = 0;
  bool done = false, killed = false;
  while(!done) {
    fd_set rs;
    FD_ZERO(&rs);
    FD_SET(fd[0], &rs);
    timeval tv{0, 200000};
    if(::select(fd[0] + 1, &rs, nullptr, nullptr, &tv) > 0) {
      ssize_t n = ::read(fd[0], buf, sizeof buf);
      if(n > 0 && out.size() < 65536) out.append(buf, static_cast<size_t>(n));
      if(n == 0) done = true;
    }
    if(!killed && std::chrono::steady_clock::now() > end) {
      ::kill(pid, SIGKILL);
      killed = true;
    }
  }
  ::close(fd[0]);
  ::waitpid(pid, &status, 0);
  if(killed || !WIFEXITED(status)) return -1;
  return WEXITSTATUS(status);
}

std::string osa_program(const char *repo_dir) {
  std::error_code ec;
  fs::path self = fs::read_symlink("/proc/self/exe", ec);
  if(!ec && fs::exists(self.parent_path() / "osa")) return (self.parent_path() / "osa").string();
  return std::string(repo_dir) + "/osa_prod/cpp/bin/osa";
}

std::string first_line(const std::string &s) { return s.substr(0, s.find('\n')); }

}  // namespace

int probe_main(int argc, char **argv, const std::string &prod_root, const char *repo_dir) {
  if(prod_root.empty()) {
    std::cerr << "osa_services providers check --probe: $OSA_PROD_DATA is not set\n";
    return 2;
  }
  ProbeOptions o;
  o.prod_data = prod_root;
  const char *home = std::getenv("HOME");
  const char *ooa = std::getenv("OSA_OOA_DATA");
  o.ooa_data = ooa && *ooa ? ooa : std::string(home ? home : "") + "/ooa_data";   // the options project's shared files, read only
  o.now = static_cast<Ts>(std::time(nullptr));
  for(int i = 0; i < argc; i++) {
    std::string a = argv[i];
    if(a == "--probe") continue;
    if(a == "--symbol" && i + 1 < argc) o.symbol = argv[++i];
    else if(a == "--now" && i + 1 < argc) o.now = static_cast<Ts>(std::atoll(argv[++i]));
    else {
      std::cerr << "usage: osa_services providers check --probe [--symbol S] [--now UTC_SECONDS]\n";
      return 64;
    }
  }
  data::ProvidersConfig cfg;
  std::vector<std::string> errs;
  std::string path = data::providers_path(prod_root, repo_dir);
  if(!data::load_providers_file(path, cfg, errs)) {
    std::cerr << path << " refused:\n";
    for(auto &e : errs) std::cerr << "  " << e << "\n";
    return 2;
  }
  // the guard (one poller per provider): osa_prod owns the feeds and the job feed_probe is enabled
  std::string jobs = prod_root + "/etc/jobs.json";
  {
    J probe;
    if(!read_json(jobs, probe)) jobs = std::string(repo_dir) + "/etc/jobs.json";
  }
  std::string why;
  if(!market::live_allowed(prod_root, jobs, "feed_probe", true, why)) o.held = why;

  news::LiveKeys keys(prod_root, repo_dir);   // key store records by name; a value never leaves the fetcher
  news::CurlFetcher curl(keys, 30, "osa_probe/1.0");
  curl.set_cookie_file(prod_root + "/var/yahoo/cookies.txt");   // Yahoo's session (no key)
  ProbeEnv env;
  news::DisabledFetcher off;
  env.fetch = o.held.empty() ? static_cast<news::Fetcher *>(&curl) : &off;
  // the shared rate limiter (data/rate_limit.h, A88): the probe's requests are spaced with every other caller's
  auto gate = data::live_rate_gate(curl, prod_root, repo_dir);
  if(o.held.empty()) env.fetch = gate.get();
  env.sleep = [](double s) { std::this_thread::sleep_for(std::chrono::milliseconds(static_cast<long>(s * 1000))); };
  {
    J file;
    read_json(prod_root + "/news/email/api_settings.json", file);
    env.email_settings = news::email_settings(OJ::parse(file.is_object() ? file.dump() : "{}"));
  }
  env.open_mail = [&](std::string &w) { return news::open_imap(env.email_settings, keys, w); };
  // The Level 2 depth hook (A90): `osa broker depth-shadow` in its own process. switch_level: its gate (--dry-run: no
  // key read, nothing sent): "view" / "live" (switch on) when it would read, else "off (<why>)" (HALT, the switch,
  // the network switch), so the row is SKIP unless the owner's broker live switch is at view or on. read: one
  // depth-shadow run of the symbol (its call line counts in the depth rate window; buckets only, no book kept).
  std::string osa = osa_program(repo_dir);
  env.depth.switch_level = [osa]() -> std::string {
    std::string out;
    int rc = run_capture({osa, "broker", "depth-shadow", "--dry-run", "--symbols", "SPY"}, 60, out);
    std::string l = first_line(out);
    if(rc != 0) return "off (osa broker depth-shadow --dry-run: exit " + std::to_string(rc) + ": " + l + ")";
    if(l.rfind("depth shadow on: ", 0) == 0) return l.find("switch is on") != std::string::npos ? "live" : "view";
    return "off (" + (l.rfind("depth shadow off: ", 0) == 0 ? l.substr(18) : l) + ")";
  };
  // the key script: $OSA_KEYS_SCRIPT, else the one the depth shadow job sources (data root's jobs.json, then the repo's)
  std::vector<std::string> jobs_files = {(fs::path(prod_root) / "etc" / "jobs.json").string(),
                                         (fs::path(repo_dir) / "etc" / "jobs.json").string()};
  env.depth.read = [osa, jobs_files](const std::string &sym) {
    std::string out;
    // A500: the broker key loaded the way the depth shadow job loads it (the key script's group), only into the osa
    // child; this program never reads it
    int rc = run_capture(depth_read_argv(osa, sym, depth_keys_script(jobs_files), false), 90, out);
    if(rc == 78) return data::Attempt{false, "the key script could not load the broker's key group (names only; nothing sent)"};
    bool ok = rc == 0 && out.find(sym + ": read") != std::string::npos;
    std::string last = out;
    while(!last.empty() && last.back() == '\n') last.pop_back();
    last = last.substr(last.rfind('\n') == std::string::npos ? 0 : last.rfind('\n') + 1);
    return data::Attempt{ok, ok ? "" : "exit " + std::to_string(rc) + ": " + last};
  };
  if(!o.held.empty()) std::cerr << "feed probe held: " << o.held << " (every row SKIP, no provider called)\n";
  else if(!keys.ready()) std::cerr << "key store: " << keys.why() << " (a feed that needs a key fails)\n";

  J run = run_probes(cfg, plan_probes(cfg, news::source_names()), o, env);
  std::cout << render_probe_text(run);
  std::string werr;
  if(!write_probe(prod_root, run, &werr)) {
    std::cerr << "cannot write " << probe_path(prod_root, run.value("day", "")) << ": " << werr << "\n";
    return 2;
  }
  std::cout << "file: " << probe_path(prod_root, run.value("day", "")) << "\n";
  return run.value("verdict", "") == "FAIL" ? 1 : 0;
}

}  // namespace osa::probe
