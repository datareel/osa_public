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

// news_manager.cpp - see news_manager.h
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#include "news_manager.h"

#include "mgr_core.h"
#include "news_apis.h"
#include "news_items.h"
#include "news_plan.h"
#include "news_store.h"
#include "news_stream.h"

#include <algorithm>
#include <atomic>
#include <cctype>
#include <filesystem>
#include <cerrno>
#include <cmath>
#include <condition_variable>
#include <cstring>
#include <deque>
#include <fstream>
#include <mutex>
#include <queue>
#include <thread>

#include <fcntl.h>
#if defined(__GLIBC__)
#include <malloc.h>
#endif
#include <poll.h>
#include <signal.h>
#include <sys/prctl.h>
#include <sys/resource.h>
#include <sys/wait.h>
#include <unistd.h>

namespace osam {
namespace newsmgr {

using osan::ojson;

namespace {

std::mutex log_mu;
void log_line(const std::string &level, const std::string &msg) {
  std::lock_guard<std::mutex> g(log_mu);
  std::string lv = level;
  for (auto &c : lv) c = static_cast<char>(std::toupper(static_cast<unsigned char>(c)));
  log().line(lv.c_str(), msg);
}
#define LOGI(...) log_line("INFO", sformat(__VA_ARGS__))
#define LOGW(...) log_line("WARNING", sformat(__VA_ARGS__))
#define LOGE(...) log_line("ERROR", sformat(__VA_ARGS__))

json to_json(const ojson &o) { return json::parse(o.dump(-1, ' ', false, ojson::error_handler_t::replace)); }
ojson to_ojson(const json &j) { return ojson::parse(j.dump(-1, ' ', false, json::error_handler_t::replace)); }

double env_num(const char *name, double fallback) {
  std::string v = getenv_or(name);
  if (v.empty()) return fallback;
  char *end = nullptr;
  double d = std::strtod(v.c_str(), &end);
  return end && *end == '\0' ? d : fallback;
}

std::string data_dir() {
  return getenv_or("OSA_CORE_MAIN_DATA", getenv_or("OSA_DATA", getenv_or("OSAdata", expanduser("~/osa_data"))));
}
std::string var_dir(const std::string &data) { return getenv_or("OSAvar", join(data, "var")); }
std::string manager_root() { return getenv_or("OSA_NEWS_MANAGER_DIR", join(var_dir(data_dir()), "osa_news_manager")); }
// osa_prod: the repo is OSA_REPO (the wrapper sets it), else this binary's checkout; osa_public is never read (36e1fed)
std::string repo_dir() { return prod_repo_dir(); }
std::string own_repo_dir() { return prod_repo_dir(); }      // osa_prod's own checkout (PROD never loads osa_public)
std::string log_dir(const std::string &data) { return getenv_or("OSAlogs", join(data, "logs")); }
bool shadow_env() { return getenv_or("OSA_NEWS_SHADOW") == "1"; }

// ------------------------------------------------------------------------------------------------------------
// A fixed pool of worker threads (concurrent.futures.ThreadPoolExecutor)
// ------------------------------------------------------------------------------------------------------------
class Pool {
 public:
  explicit Pool(int n) {
    for (int i = 0; i < std::max(1, n); ++i)
      std::thread([this] { run(); }).detach();
  }
  void submit(std::function<void()> f) {
    {
      std::lock_guard<std::mutex> g(mu_);
      q_.push(std::move(f));
    }
    cv_.notify_one();
  }
 private:
  void run() {
    while (true) {
      std::function<void()> f;
      {
        std::unique_lock<std::mutex> g(mu_);
        cv_.wait(g, [this] { return !q_.empty(); });
        f = std::move(q_.front());
        q_.pop();
      }
      try {
        f();
      } catch (...) {
      }
    }
  }
  std::mutex mu_;
  std::condition_variable cv_;
  std::queue<std::function<void()>> q_;
};

struct JobState {
  std::atomic<bool> done{false};
  bool ok = false;
  osan::ApiResult res;
  std::string error;
};
struct Job {
  double start = 0;
  std::vector<std::string> symbols;
  std::shared_ptr<JobState> st;
  std::shared_ptr<osan::NewsApi> api;
  bool stuck = false;
};

// ------------------------------------------------------------------------------------------------------------
// The hot list worker (cpp/bin/osa_news_hot worker; osa_public: cpp_worker.py): JSON lines over pipes
// ------------------------------------------------------------------------------------------------------------
class PyWorker {
 public:
  ~PyWorker() { stop(false); }
  bool start(const std::vector<std::string> &argv, const std::string &err_log, std::string &error) {
    int in_p[2], out_p[2];
    if (pipe2(in_p, O_CLOEXEC) != 0 || pipe2(out_p, O_CLOEXEC) != 0) {
      error = std::strerror(errno);
      return false;
    }
    pid_t parent = getpid();
    pid_t p = fork();
    if (p < 0) {
      error = std::strerror(errno);
      return false;
    }
    if (p == 0) {
      prctl(PR_SET_PDEATHSIG, SIGTERM);      // a crashed manager takes its worker along (mgr_core.h: orphans)
      if (getppid() != parent) _exit(1);
      dup2(in_p[0], 0);
      dup2(out_p[1], 1);
      int fd = ::open(err_log.c_str(), O_WRONLY | O_CREAT | O_APPEND, 0644);
      if (fd >= 0) dup2(fd, 2);
      for (int s : {SIGTERM, SIGINT, SIGHUP, SIGPIPE}) signal(s, SIG_DFL);
      // two malloc arenas, not one per thread: the worker's 6 executor threads each kept their own arena at its
      // highest use (12 x 64 MB resident on 11/11). An environment that sets it already wins.
      setenv("MALLOC_ARENA_MAX", "2", 0);
      std::vector<char *> a;
      for (auto &s : argv) a.push_back(const_cast<char *>(s.c_str()));
      a.push_back(nullptr);
      execvp(a[0], a.data());
      _exit(127);
    }
    ::close(in_p[0]);
    ::close(out_p[1]);
    register_child(p, static_cast<long>(getpgid(p)), "hot list worker");
    pid_ = p;
    in_ = in_p[1];
    out_ = out_p[0];
    buf_.clear();
    return true;
  }
  bool running() {
    if (pid_ <= 0) return false;
    int st = 0;
    if (waitpid(pid_, &st, WNOHANG) == pid_) {
      close_fds();
      pid_ = 0;
      return false;
    }
    return true;
  }
  long pid() const { return pid_; }
  // the answer, or nullopt (timeout / gone; the worker is then stopped). beat() runs about every second while waiting
  std::optional<ojson> call(const ojson &req, double timeout, const std::function<void()> &beat, std::string &error) {
    if (!running()) {
      error = "not running";
      return std::nullopt;
    }
    std::string line = req.dump(-1, ' ', false, ojson::error_handler_t::replace) + "\n";
    double deadline = wall_now() + timeout;
    // 11/23/2026: never a blocking write (a big batch to a worker that does not read would hold the loop, so the
    // heartbeat): beat() every second while the pipe is full, the call's own time limit for the whole request
    if (!osan::write_all_beating(in_, line, timeout, beat, error)) {
      stop(true);
      return std::nullopt;
    }
    while (true) {
      auto nl = buf_.find('\n');
      if (nl != std::string::npos) {
        std::string ans = buf_.substr(0, nl);
        buf_.erase(0, nl + 1);
        try {
          return ojson::parse(ans);
        } catch (const std::exception &e) {
          error = std::string("bad answer: ") + e.what();
          return std::nullopt;
        }
      }
      if (wall_now() > deadline) {
        error = sformat("no answer in %.0fs", timeout);
        stop(true);
        return std::nullopt;
      }
      struct pollfd pf{out_, POLLIN, 0};
      int r = ::poll(&pf, 1, 1000);
      if (beat) beat();
      if (r < 0 && errno == EINTR) continue;
      if (r > 0) {
        char tmp[65536];
        ssize_t n = ::read(out_, tmp, sizeof tmp);
        if (n <= 0) {
          error = "the worker exited";
          stop(true);
          return std::nullopt;
        }
        buf_.append(tmp, static_cast<size_t>(n));
      }
    }
  }
  void stop(bool kill_now) {
    if (pid_ <= 0) return;
    if (!kill_now && in_ >= 0) {
      std::string q = "{\"op\":\"quit\"}\n";
      if (::write(in_, q.data(), q.size()) < 0) {
      }
    }
    close_fds();
    for (int i = 0; i < (kill_now ? 0 : 50); ++i) {
      int st = 0;
      if (waitpid(pid_, &st, WNOHANG) == pid_) {
        pid_ = 0;
        return;
      }
      usleep(100000);
    }
    ::kill(pid_, SIGTERM);
    for (int i = 0; i < 30; ++i) {
      int st = 0;
      if (waitpid(pid_, &st, WNOHANG) == pid_) {
        pid_ = 0;
        return;
      }
      usleep(100000);
    }
    ::kill(pid_, SIGKILL);
    int st = 0;
    waitpid(pid_, &st, 0);
    pid_ = 0;
  }
 private:
  void close_fds() {
    if (in_ >= 0) ::close(in_);
    if (out_ >= 0) ::close(out_);
    in_ = out_ = -1;
  }
  pid_t pid_ = 0;
  int in_ = -1, out_ = -1;
  std::string buf_;
};

// A child kept beside the manager (osa_ingest / osa_news_db)
struct Kept {
  std::shared_ptr<Child> child;
  json state;
  double next = 0;
  std::optional<double> backoff;
};

std::string ago(double now, const json &ts) {
  if (!ts.is_number() || ts.get<double>() == 0) return "-";
  double d = now - ts.get<double>();
  return d < 120 ? sformat("%.0fs ago", d) : sformat("%.0f min ago", d / 60);
}

std::string pyval(const json &v) {
  if (v.is_null()) return "None";
  if (v.is_string()) return v.get<std::string>();
  if (v.is_boolean()) return v.get<bool>() ? "True" : "False";
  return v.dump();
}

// ------------------------------------------------------------------------------------------------------------
// The manager
// ------------------------------------------------------------------------------------------------------------
class Manager {
 public:
  Manager(const Files &files, const std::string &config_path, bool shadow)
      : files_(files), config_path_(config_path.empty() ? files.config() : config_path), shadow_(shadow) {
    config_ = news::load_config(config_path_);
    config_sig_ = stat_sig(config_path_);
    data_ = data_dir();
    repo_ = repo_dir();
    cal_.config = config_;
    cal_.var_dir = var_dir(data_);
    cal_.data_dir = data_;
    host_ = short_host();
    started_ = wall_now();
    store_ = std::make_unique<osan::Store>(osan::news_root(data_), static_cast<int>(num(config_, "keep_days")),
                                           static_cast<int>(num(config_, "max_per_symbol")));
    store_->index_max_symbols = static_cast<int>(num(config_, "index_max_symbols"));
    hot_today_ = json{{"day", ""}, {"count", 0}, {"last", nullptr}};
    stream_today_ = json{{"day", ""}, {"items", 0}, {"new", 0}, {"lag_sec", nullptr}};
    ingest_.state = json{{"running", false}, {"pid", nullptr}, {"started", nullptr}, {"restarts", 0}, {"last_exit", nullptr}};
    news_db_.state = json{{"running", false}, {"pid", nullptr}, {"started", nullptr}, {"restarts", 0},
                          {"last_exit", nullptr}, {"hangs", 0}};
    runner_last_ = json::object();
    watch_ = ojson::object();
    named_ = ojson::object();
    last_store_write_ = started_;
    if (shadow_) poll_ids_path_ = join(files_.root, "poll_ids.jsonl");
    osan::news_api_log = [](const std::string &level, const std::string &msg) { log_line(level, msg); };
    // 11/23/2026: the store beats the heartbeat while one add works (or waits for store/.lock): a nasdaq poll's
    // 2000 items over day files of 100+ MB took minutes on a loaded box, and the supervisor killed the manager as
    // hung (11/19 03:55 and 11:15, 11/23 12:21, 12:33, 14:28, 15:41). At most one beat a second.
    {
      Files f = files_;
      auto last = std::make_shared<double>(0);
      store_->progress = [f, last] {
        double t = wall_now();
        if (t - *last < 1.0) return;
        *last = t;
        beat(f);
      };
    }
    set_merge_batch();
    load_apis();
  }

  bool acquire() {
    files_.create();
    lock_fd_ = take_lock(files_.lock);
    return lock_fd_ >= 0;
  }

  int serve();

 private:
  // ---- APIs ----
  void load_apis() {
    std::vector<std::string> names;
    if (config_.contains("apis") && config_["apis"].is_array() && !config_["apis"].empty())
      for (auto &n : config_["apis"]) names.push_back(n.get<std::string>());
    else
      names = osan::news_api_names();
    std::map<std::string, std::shared_ptr<osan::NewsApi>> apis;
    std::vector<std::string> order;
    for (auto &name : names) {
      try {
        apis[name] = std::shared_ptr<osan::NewsApi>(osan::make_api(name, data_, fake_transport()));
      } catch (const std::exception &e) {
        LOGE("news API %s: %s", name.c_str(), e.what());
        continue;
      }
      order.push_back(name);
      json &st = st_[name];
      if (st.is_null()) {
        st = json{{"next_due", 0.0}, {"failures", 0}, {"polls_today", 0}, {"items_today", 0}, {"new_today", 0},
                  {"errors_today", 0}, {"day", ""}};
        st_order_.push_back(name);
      }
      std::string why = apis[name]->available();
      st["available"] = why.empty() ? "yes" : why;
      st["kind"] = apis[name]->kind;
      st["poll_sec"] = to_json(apis[name]->settings.value("poll_sec", ojson()));
      st["slow_poll_sec"] = to_json(apis[name]->settings.value("slow_poll_sec", ojson()));
      st["title"] = apis[name]->title;
      settings_[name] = to_json(apis[name]->settings);
      polled_[name];
    }
    apis_ = apis;
    api_order_ = order;
  }

  // Tests only: OSA_NEWS_FAKE_HTTP=<routes.json> {"routes": [[url substring, body file | null = HTTP 503]]}, re-read at
  // each load_apis (a test edits it to make the APIs fail or answer nothing); unmatched URLs answer HTTP 404
  static osan::HttpFetch fake_transport() {
    std::string path = getenv_or("OSA_NEWS_FAKE_HTTP");
    if (path.empty()) return nullptr;
    json doc = read_json(path, json::object());
    std::vector<std::pair<std::string, json>> routes;
    if (doc.is_object() && doc.contains("routes"))
      for (auto &r : doc["routes"]) routes.push_back({r[0].get<std::string>(), r[1]});
    return [routes](const std::string &url, const std::vector<std::pair<std::string, std::string>> &,
                    double) -> osan::HttpResponse {
      for (auto &r : routes)
        if (url.find(r.first) != std::string::npos) {
          if (r.second.is_null()) throw osan::HttpError("HTTP 503 Service Unavailable from " + osan::url_host_path(url), 503);
          osan::HttpResponse res;
          res.status = 200;
          res.body = read_text(r.second.get<std::string>());
          return res;
        }
      throw osan::HttpError("HTTP 404 Not Found from " + osan::url_host_path(url), 404);
    };
  }

  double interval(const std::string &name, bool fast) { return cal_.interval(name, settings_[name], fast); }

  // ---- the watch list (the worker builds it: watch.build) ----
  void refresh_watch(double now) {
    ojson req{{"op", "watch"}, {"now", now}, {"named", named_}};
    auto ans = worker_call(req, 120);
    if (ans && ans->value("ok", false)) {
      watch_ = (*ans)["watch"];
      named_ = (*ans)["named"];
    }
    next_watch_ = now + num(config_, "watch_refresh_sec");
  }

  void write_watch(double now) {
    ojson out = ojson::object();
    for (auto it = watch_.begin(); it != watch_.end(); ++it) {
      double last = 0;
      for (auto &p : polled_) {
        auto f = p.second.find(it.key());
        if (f != p.second.end()) last = std::max(last, f->second);
      }
      ojson rec = ojson::object();
      rec["tier"] = it.value()["tier"];
      rec["sources"] = it.value()["sources"];
      rec["polled"] = last ? ojson(last) : ojson();
      out[it.key()] = rec;
    }
    std::string root = osan::news_root(data_);
    makedirs(root);
    ojson doc = ojson::object();
    doc["updated"] = now;
    doc["host"] = host_;
    doc["symbols"] = out;
    std::string path = join(root, "watch.json"), tmp = path + "." + std::to_string(getpid()) + ".tmp";
    {
      std::ofstream o(tmp, std::ios::binary | std::ios::trunc);
      o << osan::dumps_compact(doc);
    }
    if (std::rename(tmp.c_str(), path.c_str()) != 0) LOGW("watch.json not written: %s", std::strerror(errno));
    next_watch_write_ = now + num(config_, "watch_write_sec");
  }

  bool covered(const std::string &symbol, double hours) {
    std::string path = join(osan::news_tree(osan::news_root(data_), "by_symbol"), osan::safe_symbol(symbol) + ".json");
    ojson doc;
    try {
      std::ifstream in(path);
      if (!in) return false;
      doc = ojson::parse(in);
    } catch (const std::exception &) {
      return false;
    }
    std::string start = osan::iso(osan::utc_now() - hours * 3600.0);
    if (!doc.is_object() || !doc.contains("items") || !doc["items"].is_array()) return false;
    for (auto &i : doc["items"])
      if (i.is_object() && i.value("time", std::string()) >= start) return true;
    return false;
  }

  std::vector<std::string> due_symbols(const std::string &name, osan::NewsApi &api, double now, bool fast) {
    static const std::map<int, double> factor{{0, 1}, {1, 1}, {2, 1}, {3, 2}, {4, 3}, {5, 4}};
    double every = interval(name, fast);
    auto &polled = polled_[name];
    double uncovered_h = api.setting_num("only_uncovered_hours", 0);
    struct Due { double key; int tier; std::string s; };
    std::vector<Due> due;
    for (auto it = watch_.begin(); it != watch_.end(); ++it) {
      auto f = polled.find(it.key());
      double wait = now - (f == polled.end() ? 0.0 : f->second);
      int tier = it.value()["tier"].get<int>();
      auto fi = factor.find(tier);
      double need = every * (fi == factor.end() ? 4 : fi->second);
      if (wait < need) continue;
      due.push_back({-wait / need, tier, it.key()});
    }
    std::sort(due.begin(), due.end(), [](const Due &a, const Due &b) {
      if (a.key != b.key) return a.key < b.key;
      if (a.tier != b.tier) return a.tier < b.tier;
      return a.s < b.s;
    });
    std::vector<std::string> out;
    double ms = api.setting_num("max_symbols", 0);
    size_t limit = static_cast<size_t>(ms ? ms : 50);
    for (auto &d : due) {
      if (uncovered_h && covered(d.s, uncovered_h)) {
        polled[d.s] = now;
        continue;
      }
      out.push_back(d.s);
      if (out.size() >= limit) break;
    }
    return out;
  }

  // ---- polls ----
  void launch_due(double now) {
    bool fast = cal_.poll_fast(now);
    for (auto &name : api_order_) {
      auto api = apis_[name];
      json &st = st_[name];
      if (running_.count(name) || now < st["next_due"].get<double>()) continue;
      std::string why = api->available();
      st["available"] = why.empty() ? "yes" : why;
      if (!why.empty()) {
        st["next_due"] = now + 300;
        continue;
      }
      std::vector<std::string> symbols;
      if (api->kind != "market_wide") {
        symbols = due_symbols(name, *api, now, fast);
        if (symbols.empty()) {
          st["next_due"] = now + std::min(60.0, interval(name, fast));
          continue;
        }
      }
      double lb = api->setting_num("lookback_hours", 0);
      double since = osan::utc_now() - (lb ? lb : 72) * 3600.0;
      if (st.contains("last_success") && st["last_success"].is_number() && st["last_success"].get<double>() &&
          api->kind == "market_wide")
        since = std::max(since, st["last_success"].get<double>() - 7200.0);
      auto js = std::make_shared<JobState>();
      api->cancel = false;
      pool_->submit([api, symbols, since, js] {
        try {
          js->res = api->fetch(symbols, since);
          js->ok = true;
        } catch (const std::exception &e) {
          js->error = api->redact_text(osan::py_error_text(e));
        } catch (...) {
          js->error = "Exception: unknown";
        }
        js->done = true;
      });
      Job job;
      job.start = now;
      job.symbols = symbols;
      job.st = js;
      job.api = api;
      running_[name] = job;
      st["last_start"] = now;
      st["next_due"] = now + interval(name, fast);
    }
  }

  void reap(double now) {
    for (auto it = running_.begin(); it != running_.end();) {
      const std::string name = it->first;
      Job &job = it->second;
      json &st = st_[name];
      if (!job.st->done) {
        if (now - job.start > num(config_, "job_timeout_sec") && !job.stuck) {
          job.stuck = true;
          st["last_error"] = sformat("poll running %.0fs: stuck", now - job.start);
          st["last_error_time"] = now;
          LOGE("%s: poll stuck for %.0fs", name.c_str(), now - job.start);
        }
        ++it;
        continue;
      }
      Job done = job;
      it = running_.erase(it);
      finish(name, done, now);
    }
  }

  void finish(const std::string &name, Job &job, double now) {
    json &st = st_[name];
    auto api = job.api;
    std::string day = strftime_local(now, "%Y-%m-%d");
    if (st.value("day", std::string()) != day) {
      st["day"] = day;
      st["polls_today"] = 0;
      st["items_today"] = 0;
      st["new_today"] = 0;
      st["errors_today"] = 0;
    }
    st["polls_today"] = st["polls_today"].get<long>() + 1;
    st["last_end"] = now;
    st["last_duration"] = py_round(now - job.start, 1);
    json rec{{"api", name}, {"start", job.start}, {"end", now}, {"duration", st["last_duration"]},
             {"symbols", static_cast<long>(job.symbols.size())}};
    bool fast = cal_.poll_fast(now);
    if (!job.st->ok) {
      long failures = st.value("failures", 0L) + 1;
      st["failures"] = failures;
      st["errors_today"] = st["errors_today"].get<long>() + 1;
      st["last_error"] = job.st->error;
      st["last_error_time"] = now;
      double iv = interval(name, fast);
      double back = cal_.backoff(name, settings_[name], fast, static_cast<int>(failures));
      st["next_due"] = job.start + back;
      rec["result"] = "error";
      rec["error"] = job.st->error;
      LOGW("%s: poll failed (%ld in a row, next in %.0fs): %s", name.c_str(), failures, back, job.st->error.c_str());
      // alert_after_failures (SIP review 12/07 rank 9, the halts feed): that many failed polls in a row 9:30-16:00 on a
      // trading day alert once (mail + text + push; one alert per feed every 30 minutes)
      long alert_after = settings_[name].is_object() && settings_[name].contains("alert_after_failures") &&
                                 settings_[name]["alert_after_failures"].is_number()
                             ? settings_[name]["alert_after_failures"].get<long>() : 0L;
      // a feed that has failed every poll today (SIP review 12/07 rank 19: marketaux 402, alphavantage's spent budget):
      // every poll today failed (2 or more) and no success since midnight, past 10:00 on a trading day: one alert a day
      // per feed
      std::string today = strftime_local(now, "%Y-%m-%d");
      double ok_at = st.value("last_success", 0.0);
      if (!shadow_ && cal_.trading_day(now) && st["errors_today"].get<long>() >= 2 &&
          st["errors_today"].get<long>() >= st["polls_today"].get<long>() &&
          (ok_at <= 0 || strftime_local(ok_at, "%Y-%m-%d") != today) && strftime_local(now, "%H:%M") >= "10:00" &&
          st.value("all_day_alert", std::string()) != today) {
        st["all_day_alert"] = today;
        alert_trouble(files_, "the news feed " + name + " has failed all " + std::to_string(st["errors_today"].get<long>()) +
                                  " polls today (no success since midnight): " + job.st->error.substr(0, 160) +
                                  ". Renew it or disable it in the news settings.", true);
      }
      if (alert_after > 0 && failures == alert_after && !shadow_ && cal_.trading_day(now)) {
        std::string hm = strftime_local(now, "%H:%M");
        if (hm >= "09:30" && hm < "16:00")
          alert_trouble(files_, "the news feed " + name + " failed " + std::to_string(failures) + " polls in a row in market hours: " +
                                    job.st->error.substr(0, 160), false, "cpp_alert_feed_" + name + ".json");
      }
      runs_.push_back({now, name, false});
    } else {
      osan::ApiResult &res = job.st->res;
      osan::AddStats stats;
      try {
        stats = store_->add(res.items);
      } catch (const std::exception &e) {
        LOGE("%s: items not stored: %s", name.c_str(), e.what());
      }
      add_hot(stats.items, now);
      if (stats.new_items + stats.merged > 0) last_store_write_ = now;
      for (auto &s : job.symbols) polled_[name][s] = now;
      if (api->kind == "market_wide") {
        for (auto &item : res.items) {
          auto ts = osan::parse_iso(item.value("time", std::string()));
          double t = ts ? *ts : osan::utc_now();
          if (!item.contains("symbols")) continue;
          for (auto &s : item["symbols"]) {
            std::string sym = s.get<std::string>();
            if (!watch_.contains(sym) && t > now - 86400) named_[sym] = now;
          }
        }
      }
      st["failures"] = 0;
      st["last_success"] = now;
      st["last_items"] = static_cast<long>(res.items.size());
      st["last_new"] = stats.new_items;
      st["last_merged"] = stats.merged;
      st["items_today"] = st["items_today"].get<long>() + static_cast<long>(res.items.size());
      st["new_today"] = st["new_today"].get<long>() + stats.new_items;
      st["last_requests"] = res.requests;
      json pe = json::array();
      for (size_t i = 0; i < res.errors.size() && i < 5; ++i) {
        std::string t = res.errors[i].first + ": " + res.errors[i].second;
        pe.push_back(py_cut(t, 200));
      }
      st["last_partial_errors"] = pe;
      if (!res.errors.empty()) st["errors_today"] = st["errors_today"].get<long>() + 1;
      rec["result"] = "ok";
      rec["items"] = static_cast<long>(res.items.size());
      rec["new"] = stats.new_items;
      rec["merged"] = stats.merged;
      rec["requests"] = res.requests;
      rec["errors"] = static_cast<long>(res.errors.size());
      LOGI("%s: %zu symbols, %d requests, %zu items (%d new, %d merged), %zu errors, %.1fs", name.c_str(),
           job.symbols.size(), res.requests, res.items.size(), stats.new_items, stats.merged, res.errors.size(),
           st["last_duration"].get<double>());
      runs_.push_back({now, name, true});
      if (!poll_ids_path_.empty()) {
        json ids = json::array();
        for (auto &i : res.items) ids.push_back(i.value("id", std::string()));
        json line{{"api", name}, {"t", now}, {"ids", ids}, {"symbols", static_cast<long>(job.symbols.size())},
                  {"requests", res.requests}, {"new", stats.new_items}, {"merged", stats.merged}};
        std::ofstream o(poll_ids_path_, std::ios::app);
        o << line.dump() << "\n";
      }
    }
    append_history(files_.history, rec, 5000);
  }

  static std::string py_cut(const std::string &s, size_t n) {
    // s[:n] of the str (code points)
    size_t cp = 0, i = 0;
    while (i < s.size() && cp < n) {
      unsigned char c = static_cast<unsigned char>(s[i]);
      size_t len = c < 0x80 ? 1 : (c >> 5) == 6 ? 2 : (c >> 4) == 14 ? 3 : (c >> 3) == 30 ? 4 : 1;
      i += len;
      ++cp;
    }
    return s.substr(0, std::min(i, s.size()));
  }

  // ---- the hot list side (the worker) ----
  // Python's add_hot, in the same place (right after the store write, before the named feeds' symbols are taken:
  // a hot symbol joins tier 0 first): the worker gets the batch now
  void add_hot(const std::vector<ojson> &items, double now) {
    if (items.empty()) return;
    ojson b = ojson::array();
    for (auto &i : items) b.push_back(i);
    batches_.push_back(b);
    hot_tick(now, true);
  }

  std::optional<ojson> worker_call(const ojson &req, double timeout) {
    if (!worker_.running()) {
      if (wall_now() < worker_next_) return std::nullopt;
      start_worker();
      if (!worker_.running()) return std::nullopt;
    }
    std::string err;
    Files f = files_;
    auto ans = worker_.call(req, timeout, [f] { beat(f); }, err);
    if (!ans) {
      LOGE("hot list worker: %s (restarting it)", err.c_str());
      worker_down_since_ = worker_down_since_ ? worker_down_since_ : wall_now();
      worker_next_ = wall_now() + 10;
      return std::nullopt;
    }
    if (ans->contains("log") && (*ans)["log"].is_array())
      for (auto &l : (*ans)["log"])
        if (l.is_array() && l.size() == 2) log_line(l[0].get<std::string>(), l[1].get<std::string>());
    if (!ans->value("ok", false))
      LOGE("hot list worker: %s", ans->value("error", std::string("?")).c_str());
    worker_down_since_ = 0;
    if (ans->value("recycle", false)) {   // the worker's memory backstop (cpp_worker.py): a fresh one next call
      LOGI("hot list worker pid %ld asks to be restarted (%s): stopping it", worker_.pid(),
           ans->value("recycle_why", std::string("?")).c_str());
      worker_.stop(false);
    }
    return ans;
  }

  void start_worker() {
    // osa_prod: the hot list worker is C++ (cpp/bin/osa_news_hot worker, the protocol of osa_public's cpp_worker.py)
    std::string bin = getenv_or("OSA_NEWS_HOT_BIN", join(repo_, "cpp/bin/osa_news_hot"));
    std::string ld = log_dir(data_);
    makedirs(ld);
    std::string err;
    if (!worker_.start({bin, "worker"}, join(ld, "osa_news_hot_worker.log"), err)) {
      LOGE("hot list worker did not start: %s", err.c_str());
      worker_next_ = wall_now() + 10;
      if (!worker_down_since_) worker_down_since_ = wall_now();
      return;
    }
    ojson req{{"op", "init"}, {"dir", files_.root}, {"config", config_path_}, {"data", data_}, {"shadow", shadow_}};
    std::string e2;
    Files f = files_;
    auto ans = worker_.call(req, 120, [f] { beat(f); }, e2);   // 11/23/2026: the init beats too (it reads the hot list)
    if (!ans || !ans->value("ok", false)) {
      LOGE("hot list worker init failed: %s", ans ? ans->value("error", std::string("?")).c_str() : e2.c_str());
      worker_.stop(true);
      worker_next_ = wall_now() + 30;
      if (!worker_down_since_) worker_down_since_ = wall_now();
      return;
    }
    LOGI("hot list worker started, pid %ld", worker_.pid());
    next_watch_ = 0;                      // the new worker builds the watch list again
  }

  void hot_tick(double now, bool add_only = false) {
    ojson req{{"op", "tick"}, {"now", now}, {"active", active_}, {"stop", stop_requested_}, {"reason", reason_},
              {"add_only", add_only}};
    ojson b = ojson::array();
    for (auto &x : batches_) b.push_back(x);
    req["batches"] = b;
    auto ans = worker_call(req, 300);
    if (!ans) return;                     // the batches are kept for the restarted worker
    batches_.clear();
    if (!ans->value("ok", false)) return;
    hot_today_ = to_json((*ans)["hot"]);
    runner_last_ = to_json((*ans)["runners"]);
    if (ans->contains("tier0"))
      for (auto &s : (*ans)["tier0"]) {
        std::string sym = s.get<std::string>();
        if (!watch_.contains(sym)) watch_[sym] = ojson{{"tier", 0}, {"sources", ojson::array()}};
        auto &rec = watch_[sym];
        rec["tier"] = 0;
        bool has = false;
        for (auto &x : rec["sources"])
          if (x == "news hot list") has = true;
        if (!has) rec["sources"].push_back("news hot list");
      }
    // 12/08 premarket runner study (fixes 3 and 5): a stock the 1-minute trigger sees moving joins tier 0, so every
    // news API (finviz, benzinga, alpaca, finnhub) polls it within a minute: the catalyst of a micro cap that was not
    // on the watch list (DPU's GlobeNewswire release via Finviz 9.75 min, Benzinga items via finnhub 5-8 h) arrives
    // as the move starts
    if (ans->contains("movers") && (*ans)["movers"].is_array())
      for (auto &s : (*ans)["movers"]) {
        if (!s.is_string()) continue;
        std::string sym = s.get<std::string>();
        if (!watch_.contains(sym)) watch_[sym] = ojson{{"tier", 0}, {"sources", ojson::array()}};
        auto &rec = watch_[sym];
        rec["tier"] = 0;
        bool has = false;
        for (auto &x : rec["sources"])
          if (x == "1-min movers") has = true;
        if (!has) rec["sources"].push_back("1-min movers");
      }
  }

  // ---- the stream ----
  bool stream_wanted() {
    if (shadow_) return false;              // never a second Alpaca stream connection
    json v = config_.value("stream_alpaca", json("auto"));
    if ((v.is_boolean() && !v.get<bool>()) || !active_ || stop_requested_) return false;
    auto it = apis_.find("alpaca");
    if (it == apis_.end()) return false;
    if (v.is_boolean() && v.get<bool>()) return true;
    return it->second->available().empty();
  }

  void stream_failed(const std::string &msg) {
    if (msg != stream_error_) {
      LOGE("alpaca news stream: %s (stopped; the polls go on)", msg.c_str());
      stream_error_ = msg;
    }
    stream_today_["error"] = py_cut(msg, 200);
    if (stream_) {
      try {
        stream_->stop();
      } catch (...) {
      }
      stream_.reset();
    }
  }

  void tick_stream(double now) {
    if (stream_wanted()) {
      if (!stream_) {
        auto api = apis_["alpaca"];
        // OSA_NEWS_STREAM_URL: tests only (a local wss:// server); the real one is Alpaca's
        std::string url = getenv_or("OSA_NEWS_STREAM_URL", "wss://stream.data.alpaca.markets/v1beta1/news");
        stream_ = std::make_unique<osan::AlpacaStream>(api->secret("APCA_API_KEY_ID"), api->secret("APCA_API_SECRET_KEY"),
                                                       nullptr, url);
        stream_->on_log = [](const std::string &level, const std::string &msg) { log_line(level, msg); };
      }
      if (!stream_->running()) stream_->start();
    } else if (stream_) {
      LOGI("alpaca news stream stopped (%s)", !active_ ? reason_.c_str() : "not wanted");
      stream_->stop();
      stream_.reset();
    }
    if (!stream_) return;
    std::vector<ojson> items = stream_->drain();
    if (items.empty()) return;
    std::string day = strftime_local(now, "%Y-%m-%d");
    if (stream_today_.value("day", std::string()) != day)
      stream_today_ = json{{"day", day}, {"items", 0}, {"new", 0}, {"lag_sec", nullptr}};
    osan::AddStats stats;
    try {
      stats = store_->add(items);
    } catch (const std::exception &e) {
      LOGE("alpaca_stream: items not stored: %s", e.what());
      return;
    }
    add_hot(stats.items, now);
    if (stats.new_items + stats.merged > 0) last_store_write_ = now;
    for (auto &item : items) {
      auto pub = osan::parse_iso(item.value("time", std::string()));
      if (pub) stream_today_["lag_sec"] = py_round(now - *pub, 1);
      if (item.contains("symbols"))
        for (auto &s : item["symbols"]) {
          std::string sym = s.get<std::string>();
          if (!watch_.contains(sym)) named_[sym] = now;
        }
    }
    stream_today_["items"] = stream_today_["items"].get<long>() + static_cast<long>(items.size());
    stream_today_["new"] = stream_today_["new"].get<long>() + stats.new_items;
    double lag = stream_today_["lag_sec"].is_number() ? stream_today_["lag_sec"].get<double>() : 0;
    LOGI("alpaca_stream: %zu items (%d new), last %.0fs after publishing", items.size(), stats.new_items, lag);
  }

  // ---- the children: osa_ingest and osa_news_db ----
  double next_delay(Kept &k, const char *first_key, const char *max_key) {
    double first = num(config_, first_key), top = num(config_, max_key);
    double delay = k.backoff ? *k.backoff : first;
    k.backoff = std::min(delay * 2, top);
    return delay;
  }

  void stop_kept(Kept &k, const char *what, bool kill_now, double wait) {
    if (!k.child) return;
    real_runner().kill(k.child->pid, kill_now ? SIGKILL : SIGTERM);
    double deadline = wall_now() + wait;
    while (wall_now() < deadline && !k.child->poll()) usleep(100000);
    if (!k.child->poll()) {
      real_runner().kill(k.child->pid, SIGKILL);
      k.child->wait();
    }
    LOGI("%s stopped", what);
    k.child.reset();
    k.state["running"] = false;
    k.state["pid"] = nullptr;
  }

  // 11/10/2026: ${NAME} from the environment and a leading ~ (config paths such as ingest_ship_log)
  static std::string expand_vars(const std::string &s) {
    std::string out;
    for (size_t i = 0; i < s.size(); i++) {
      if (s[i] == '$' && i + 1 < s.size() && s[i + 1] == '{') {
        size_t e = s.find('}', i + 2);
        if (e != std::string::npos) { out += getenv_or(s.substr(i + 2, e - i - 2).c_str()); i = e; continue; }
      }
      out += s[i];
    }
    return expanduser(out);
  }

  // 11/10/2026: ingest_ship_log, checked: a string that (after ${NAME} and ~) is exactly osa_ingest's realtime root
  // (<OSAvar or data/var>/osa_monitor/realtime), or empty. Anything else is refused once per value, loudly, and
  // osa_ingest runs without the ship log (a wrong SET_ROOT, like the old $OSAvar/osa_monitor, would name every
  // day's stream wrong for gxrepl).
  std::string ingest_ship_root() {
    json v = config_.value("ingest_ship_log", json(""));
    std::string raw = v.is_string() ? v.get<std::string>() : v.dump();
    if (v.is_string() && raw.empty()) return "";
    std::string var = getenv_or("OSAvar", join(data_, "var"));
    std::string want = std::filesystem::path(join(var, "osa_monitor/realtime")).lexically_normal().string();
    std::string expanded = v.is_string() ? expand_vars(raw) : "";
    // 11/10/2026: a leading "//" is refused, as in Python (lexically_normal would fold it to "/")
    std::string got = (v.is_string() && expanded.compare(0, 2, "//") != 0)
                          ? std::filesystem::path(expanded).lexically_normal().string() : "";
    while (got.size() > 1 && got.back() == '/') got.pop_back();
    while (want.size() > 1 && want.back() == '/') want.pop_back();
    if (v.is_string() && got == want) return want;
    if (raw != ship_refused_) {
      LOGW("ingest_ship_log %s refused: it must be empty or the realtime root %s; osa_ingest runs without the ship log",
           raw.c_str(), want.c_str());
      ship_refused_ = raw;
    }
    return "";
  }
  std::string ship_refused_;

  // 11/10/2026 (r4 review): ingest_ship_log_derived (default "by_*.btx"): with the ship log on, those indexes are
  // left out of the records (osa_ingest --ship-log-derived; the gxrepl copy rebuilds them: its derived = the same
  // glob, derived_rebuild = osa_ingest --rebuild-index {dir} --stamp-lsn {lsn}). "" ships every index. A value that
  // is not one file-name glob is refused (logged once per value) and every index is shipped.
  std::string ingest_ship_derived() {
    json v = config_.value("ingest_ship_log_derived", json("by_*.btx"));
    std::string raw = v.is_string() ? v.get<std::string>() : v.dump();
    if (v.is_string()) {
      bool ok = true;
      for (char c : raw)
        if (!(isalnum((unsigned char)c) || c == '_' || c == '.' || c == '*' || c == '?' || c == '-')) ok = false;
      if (ok) return raw;
    }
    if (raw != derived_refused_) {
      LOGW("ingest_ship_log_derived %s refused: it must be one file-name glob (like by_*.btx) or empty; every index "
           "is shipped", raw.c_str());
      derived_refused_ = raw;
    }
    return "";
  }
  std::string derived_refused_;

  // osa_ingest is osa_prod's own build (cpp/bin/osa_ingest, 36e1fed); on DataReel 7.4 it ignores --ship-log /
  // --ship-log-derived / --ship-objects (the gxrepl ship log is gone; the replication is the gxObjRepl root), which
  // this manager still passes from its config. OSA_INGEST_BIN overrides.
  std::string ingest_binary() { return getenv_or("OSA_INGEST_BIN", join(own_repo_dir(), "cpp/bin/osa_ingest")); }
  bool ingest_wanted() {
    if (shadow_) return false;
    json v = config_.value("ingest", json("auto"));
    if ((v.is_boolean() && !v.get<bool>()) || stop_requested_) return false;
    return (v.is_boolean() && v.get<bool>()) || access(ingest_binary().c_str(), X_OK) == 0;
  }

  bool spawn_kept(Kept &k, std::vector<std::string> argv, const std::string &log_name, const char *what, double now,
                  const char *first_key, const char *max_key) {
    std::string ld = log_dir(data_);
    makedirs(ld);
    Spawn s;
    s.argv = argv;
    s.out_path = join(ld, log_name);
    s.new_session = true;
    s.tag = what;
    try {
      k.child = real_runner().spawn(s);
    } catch (const std::exception &e) {
      double delay = next_delay(k, first_key, max_key);
      k.child.reset();
      k.next = now + delay;
      k.state["running"] = false;
      k.state["pid"] = nullptr;
      k.state["last_error"] = py_cut(e.what(), 200);
      k.state["last_error_time"] = now;
      k.state["next_start"] = now + delay;
      LOGW("%s could not start (%s): next try in %.0fs", what, e.what(), delay);
      return false;
    }
    if (!k.state["started"].is_null()) k.state["restarts"] = k.state["restarts"].get<long>() + 1;
    k.state["running"] = true;
    k.state["pid"] = k.child->pid;
    k.state["started"] = now;
    LOGI("%s started, pid %ld", what, k.child->pid);
    return true;
  }

  void reap_kept(Kept &k, const char *what, double now, const char *stable_key, const char *first_key,
                 const char *max_key) {
    if (!k.child) return;
    auto rc = k.child->poll();
    if (!rc) return;
    double up = now - (k.state["started"].is_number() ? k.state["started"].get<double>() : now);
    if (up >= num(config_, stable_key)) k.backoff.reset();
    double delay = next_delay(k, first_key, max_key);
    LOGW("%s exited (%d) after %.0fs: restart in %.0fs", what, *rc, up, delay);
    k.state["running"] = false;
    k.state["pid"] = nullptr;
    k.state["last_exit"] = *rc;
    k.state["last_exit_time"] = now;
    k.state["next_start"] = now + delay;
    k.child.reset();
    k.next = now + delay;
  }

  void tick_ingest(double now) {
    reap_kept(ingest_, "osa_ingest", now, "ingest_stable_sec", "ingest_restart_sec", "ingest_restart_max_sec");
    if (!ingest_wanted()) {
      stop_kept(ingest_, "osa_ingest", false, 10);
      return;
    }
    std::string backend = config_.value("ingest_backend", json("datareel")).is_string()
                              ? config_["ingest_backend"].get<std::string>() : "datareel";
    if (backend.empty()) backend = "datareel";
    if (ingest_.child && ingest_.state.contains("backend") && ingest_.state["backend"].is_string() &&
        ingest_.state["backend"].get<std::string>() != backend) {
      LOGI("osa_ingest: backend %s -> %s (reload): restarting it", ingest_.state["backend"].get<std::string>().c_str(),
           backend.c_str());
      stop_kept(ingest_, "osa_ingest", false, 10);
    }
    // 11/10/2026: ingest_ship_log = the gxrepl set root osa_ingest's journal commits also go to (--ship-log, e.g.
    // ${OSAvar}/osa_monitor/realtime); empty = off (the default). A reload that changes it restarts osa_ingest.
    std::string ship = ingest_ship_root();
    std::string derived = ship.empty() ? std::string() : ingest_ship_derived();
    // 11/15/2026 (osa-perobject-74): ingest_ship_objects (default false): with the ship log on, each commit carries its
    // objects record (osa_ingest --ship-objects) so the copy keeps by_*.btx object by object (gxrepl derived_apply =
    // incremental). A reload that changes it restarts osa_ingest.
    bool objects = !ship.empty() && config_.value("ingest_ship_objects", json(false)) == json(true);
    if (ingest_.child && ingest_.state.value("ship_log", json("")).is_string() &&
        ingest_.state.value("ship_log", json("")).get<std::string>() != ship) {
      LOGI("osa_ingest: ship log '%s' -> '%s' (reload): restarting it",
           ingest_.state.value("ship_log", json("")).get<std::string>().c_str(), ship.c_str());
      stop_kept(ingest_, "osa_ingest", false, 10);
    }
    if (ingest_.child && ingest_.state.value("ship_log_derived", json("")).is_string() &&
        ingest_.state.value("ship_log_derived", json("")).get<std::string>() != derived) {
      LOGI("osa_ingest: ship log derived '%s' -> '%s' (reload): restarting it",
           ingest_.state.value("ship_log_derived", json("")).get<std::string>().c_str(), derived.c_str());
      stop_kept(ingest_, "osa_ingest", false, 10);
    }
    if (ingest_.child && ingest_.state.value("ship_objects", json(false)).is_boolean() &&
        ingest_.state.value("ship_objects", json(false)).get<bool>() != objects) {
      LOGI("osa_ingest: ship objects %s -> %s (reload): restarting it",
           ingest_.state.value("ship_objects", json(false)).get<bool>() ? "on" : "off", objects ? "on" : "off");
      stop_kept(ingest_, "osa_ingest", false, 10);
    }
    if (!ingest_.child && now >= ingest_.next) {
      std::vector<std::string> argv{ingest_binary(), "--follow", "--backend", backend, "--data", data_};
      if (config_.value("ingest_journal", json(true)) == json(false)) argv.push_back("--no-journal");
      std::string var = getenv_or("OSAvar");
      if (!var.empty()) argv.insert(argv.end(), {"--var", var});
      if (!ship.empty()) argv.insert(argv.end(), {"--ship-log", ship});
      if (!ship.empty() && !derived.empty()) argv.insert(argv.end(), {"--ship-log-derived", derived});
      if (objects) argv.push_back("--ship-objects");
      if (spawn_kept(ingest_, argv, "osa_ingest.log", "osa_ingest", now, "ingest_restart_sec", "ingest_restart_max_sec")) {
        ingest_.state["backend"] = backend;
        ingest_.state["ship_log"] = ship;
        ingest_.state["ship_log_derived"] = derived;
        ingest_.state["ship_objects"] = objects;
      }
    }
  }

  std::string news_db_binary() { return join(repo_, "cpp/bin/osa_news_db"); }
  std::string news_db_out() { return join(getenv_or("OSAvar", join(data_, "var")), "osa_news_db/oodb"); }
  bool news_db_enabled() {
    json v = config_.value("news_db_enabled", json(true));
    if (v.is_boolean()) return v.get<bool>();
    if (v.is_string()) {
      std::string s = v.get<std::string>();
      std::transform(s.begin(), s.end(), s.begin(), ::tolower);
      return !(s == "false" || s == "off" || s == "0");
    }
    return !(v.is_number() && v.get<double>() == 0);
  }
  bool news_db_wanted() {
    if (shadow_ || !news_db_enabled() || stop_requested_) return false;
    return access(news_db_binary().c_str(), X_OK) == 0;
  }

  void tick_news_db(double now) {
    json &st = news_db_.state;
    if (news_db_.child && !news_db_.child->poll()) {
      json beat = read_json(join(news_db_out(), "writer.json"), json::object());
      if (!beat.is_object()) beat = json::object();
      double seen = 0;
      if (beat.contains("pid") && beat["pid"].is_number() && beat["pid"].get<long>() == news_db_.child->pid &&
          beat.contains("heartbeat") && beat["heartbeat"].is_number())
        seen = beat["heartbeat"].get<double>();
      double last = std::max(seen, st["started"].is_number() ? st["started"].get<double>() : now);
      st["heartbeat"] = seen ? json(seen) : json();
      st["last_commit"] = beat.value("last_commit", json());
      st["phase"] = beat.value("phase", json());
      st["created"] = beat.value("created", json());
      if (now - last > num(config_, "news_db_hang_sec")) {
        LOGW("osa_news_db: no heartbeat for %.0fs: killed, restarting", now - last);
        st["hangs"] = st.value("hangs", 0L) + 1;
        stop_kept(news_db_, "osa_news_db", true, 30);
        news_db_.next = now + next_delay(news_db_, "news_db_restart_sec", "news_db_restart_max_sec");
        return;
      }
    }
    reap_kept(news_db_, "osa_news_db", now, "news_db_stable_sec", "news_db_restart_sec", "news_db_restart_max_sec");
    if (!news_db_wanted()) {
      stop_kept(news_db_, "osa_news_db", false, 30);
      st["enabled"] = news_db_enabled();
      return;
    }
    st["enabled"] = true;
    if (!news_db_.child && now >= news_db_.next) {
      long nice_v = config_.contains("news_db_nice") && config_["news_db_nice"].is_number()
                        ? static_cast<long>(config_["news_db_nice"].get<double>()) : 10;
      std::vector<std::string> argv{"nice", "-n", std::to_string(nice_v), news_db_binary(), "--follow", "--data", data_};
      std::string var = getenv_or("OSAvar");
      if (!var.empty()) argv.insert(argv.end(), {"--var", var});
      spawn_kept(news_db_, argv, "osa_news_db.log", "osa_news_db", now, "news_db_restart_sec", "news_db_restart_max_sec");
    }
  }

  // ---- commands, config, gate ----
  void read_commands() {
    for (auto &cmd : take_commands(files_, false)) {
      std::string what = cmd.value("cmd", std::string());
      std::string api = cmd.contains("api") && cmd["api"].is_string() ? cmd["api"].get<std::string>() : "";
      LOGI("command: %s %s", what.c_str(), api.c_str());
      if (what == "stop" || what == "drain") {
        stop_requested_ = stop_requested_ || what == "stop";
        paused_ = true;
      } else if (what == "pause") {
        paused_ = true;
      } else if (what == "resume") {
        paused_ = false;
      } else if (what == "run") {
        for (auto &kv : st_)
          if (api.empty() || api == kv.first) {
            kv.second["next_due"] = 0.0;
            if (!api.empty()) polled_[kv.first].clear();
          }
      } else if (what == "reload") {
        try {
          apply_config(news::load_config(config_path_));
        } catch (const std::exception &e) {
          LOGE("config not reloaded: %s - the last good config stays", e.what());
        }
        worker_call(ojson{{"op", "reload"}}, 60);
      }
    }
  }

  void apply_config(const json &c) {
    config_ = c;
    cal_ = news::Calendar();
    cal_.config = config_;
    cal_.var_dir = var_dir(data_);
    cal_.data_dir = data_;
    store_->keep_days = static_cast<int>(num(config_, "keep_days"));
    store_->max_per_symbol = static_cast<int>(num(config_, "max_per_symbol"));
    // index_max_symbols (12/04/2026, optional, hot reloaded; news_store.h): 0 or absent = every symbol, as before
    store_->index_max_symbols = static_cast<int>(num(config_, "index_max_symbols"));
    set_merge_batch();
    load_apis();
    next_watch_ = 0;
  }

  // merge_batch_min (hot reloaded; store.h merge_batch_sec): 0 writes the held merges at once and holds no more
  void set_merge_batch() {
    double m = config_.contains("merge_batch_min") && config_["merge_batch_min"].is_number()
                   ? config_["merge_batch_min"].get<double>() : 0.0;
    store_->merge_batch_sec = std::max(0.0, m * 60);
    if (store_->merge_batch_sec == 0) flush_store(0, true);
  }

  // the store's held merges: the due ones each tick, all of them at a day rollover (Eastern) and at the stop
  void flush_store(double now, bool force) {
    bool rollover = false;
    if (now > 0) {
      // OSA_NEWS_STORE_DAY_SHIFT_SEC: tests only (run_osa_news_merge_batch_tests.sh: a rollover inside the run)
      static const double shift = env_num("OSA_NEWS_STORE_DAY_SHIFT_SEC", 0);
      std::string d = strftime_local(now + shift, "%Y-%m-%d");
      rollover = !store_day_.empty() && d != store_day_;
      force = force || rollover;
      store_day_ = d;
    }
    try {
      int n = store_->flush(force);
      if (n && rollover) LOGI("day rollover: %d held merge(s) written", n);
      if (n) last_store_write_ = now > 0 ? now : wall_now();
    } catch (const std::exception &e) {
      LOGE("held merges not written (tried again next tick): %s", e.what());
    }
  }
  std::string store_day_;

  void poll_config() {
    std::string sig = stat_sig(config_path_);
    if (sig == config_sig_) return;
    config_sig_ = sig;
    try {
      apply_config(news::load_config(config_path_));
    } catch (const std::exception &e) {
      // the worker's hot reload logs it (osa_sip/hot_reload.py); the last good config stays
    }
  }

  void decide(double now) {
    double timeout = num(config_, "gate_timeout_sec");
    std::string g = config_.value("gate", json("auto")).is_string() ? config_["gate"].get<std::string>() : "auto";
    gate_ = ask_gate(gate_, now, gate_command(g, repo_), [timeout](const std::vector<std::string> &a) {
      return run_gate(a, timeout);
    }, num(config_, "gate_check_sec"), "osa_news_manager.sh");
    if (!gate_.ok) {
      active_ = false;
      reason_ = "node gate: " + gate_.reason;
    } else if (paused_) {
      active_ = false;
      reason_ = "paused";
    } else {
      active_ = true;
      reason_ = "polling";
    }
  }

  // ---- the content health check (a problem logs and alerts; osa_prod has no Python fallback) ----
  struct Run { double t; std::string api; bool ok; };

  std::string content_problem(double now) {
    if (!active_ || stop_requested_ || !cal_.in_fast_window(now)) return "";
    double quiet = env_num("OSA_NEWS_FALLBACK_QUIET_SEC", 900);
    Date today = local_day(now);
    auto hm = parse_hhmm(config_.value("fast_from", json("04:00")).get<std::string>());
    double opened = std::max(started_, at_hms(today, hm.first, hm.second));
    if (now - opened >= quiet && now - std::max(last_store_write_, opened) >= quiet)
      return sformat("no news item stored for %.0f min in the fast window", (now - std::max(last_store_write_, opened)) / 60);
    double win = env_num("OSA_NEWS_FALLBACK_ERR_SEC", 900), healthy = env_num("OSA_NEWS_FALLBACK_HEALTHY_SEC", 3600);
    double rate = env_num("OSA_NEWS_FALLBACK_ERR_RATE", 0.5);
    int min_runs = static_cast<int>(env_num("OSA_NEWS_FALLBACK_MIN_RUNS", 6));
    while (!runs_.empty() && runs_.front().t < now - win - healthy) runs_.pop_front();
    std::map<std::string, std::pair<int, int>> before;    // api -> (ok, all) in the hour before the window
    for (auto &r : runs_)
      if (r.t < now - win) {
        auto &p = before[r.api];
        p.second++;
        if (r.ok) p.first++;
      }
    std::set<std::string> good;
    for (auto &kv : before)
      if (kv.second.first > 0 && kv.second.first * 2 > kv.second.second) good.insert(kv.first);
    // the manager must have run a whole hour before the window for the "healthy" baseline
    if (now - started_ < win + std::min(healthy, 900.0)) return "";
    int all = 0, failed = 0;
    std::set<std::string> failing;
    for (auto &r : runs_)
      if (r.t >= now - win && good.count(r.api)) {
        ++all;
        if (!r.ok) {
          ++failed;
          failing.insert(r.api);
        }
      }
    if (all >= min_runs && failed > rate * all) {
      std::string names;
      for (auto &n : failing) names += (names.empty() ? "" : ", ") + n;
      return sformat("%d of %d polls failed in %.0f min on APIs healthy the hour before (%s)", failed, all, win / 60,
                     names.c_str());
    }
    double wdown = env_num("OSA_NEWS_FALLBACK_WORKER_SEC", 300);
    if (worker_down_since_ && now - worker_down_since_ >= wdown)
      return sformat("the hot list worker has been down %.0f min", (now - worker_down_since_) / 60);
    return "";
  }

  void check_content(double now) {
    if (now < next_content_) return;
    next_content_ = now + env_num("OSA_NEWS_FALLBACK_CHECK_SEC", 30);
    std::string why = content_problem(now);
    content_state_ = json{{"checked", now}, {"problem", why.empty() ? json() : json(why)},
                          {"last_store_write", last_store_write_}};
    if (why.empty()) {
      content_logged_.clear();
      return;
    }
    // the same problem with a new minute count is not a new problem (review round 3: it logged every minute)
    std::string key;
    for (char ch : why) if (!std::isdigit(static_cast<unsigned char>(ch))) key += ch;
    if (key == content_logged_) return;
    content_logged_ = key;
    LOGE("NEWS CONTENT PROBLEM: %s", why.c_str());
    // its own 30 min quiet time: a content alert never silences a crash / hang alert of the manager (review round 3)
    if (!shadow_) alert_trouble(files_, "the C++ news manager: " + why, false, "cpp_alert_content.json");
  }

  // ---- the loop ----
  void tick(double now) {
    beat(files_);
    flush_store(now, false);
    read_commands();
    poll_config();
    reap(now);
    if (now >= next_watch_) {
      load_apis();
      refresh_watch(now);
    }
    decide(now);
    if (active_ && !stop_requested_) {
      launch_due(now);
      reap(now);
    }
    try {
      tick_stream(now);
    } catch (const std::exception &e) {
      stream_failed(e.what());
    }
    try {
      tick_ingest(now);
    } catch (const std::exception &e) {
      LOGE("osa_ingest: not managed this tick: %s", e.what());
    }
    try {
      tick_news_db(now);
    } catch (const std::exception &e) {
      LOGE("osa_news_db: not managed this tick: %s", e.what());
    }
    hot_tick(now);
    if (now >= next_watch_write_) write_watch(now);
    if (now >= next_stats_) {
      try {
        store_stats_ = to_json(store_->stats());
      } catch (const std::exception &) {
      }
#if defined(__GLIBC__)
      // give the freed pages back: a day file's first read, a by_symbol rewrite and the polls' answers are big
      // short-lived buffers between long-lived items, and glibc keeps a freed hole below the heap top resident
      malloc_trim(0);
#endif
      next_stats_ = now + 60;
    }
    check_content(now);
    write_state(now, false);
  }

  void write_state(double now, bool stopped) {
    static const std::map<int, std::string> tier_names{{0, "held/working/hot"}, {1, "SIP lists"}, {2, "SIP movers"},
                                                       {3, "TAM/FAM"}, {4, "SIP candidates"}, {5, "named by feeds"}};
    json tiers = json::object();
    for (auto it = watch_.begin(); it != watch_.end(); ++it) {
      int t = it.value()["tier"].get<int>();
      auto f = tier_names.find(t);
      std::string k = f == tier_names.end() ? std::to_string(t) : f->second;
      tiers[k] = tiers.value(k, 0) + 1;
    }
    json apis = json::object();
    for (auto &kv : st_) {
      json a = kv.second;
      bool run = running_.count(kv.first) > 0;
      a["running"] = run;
      a["running_since"] = run ? json(running_[kv.first].start) : json();
      apis[kv.first] = a;
    }
    json stream;
    if (stream_) {
      stream = to_json(stream_->state());
      for (auto it = stream_today_.begin(); it != stream_today_.end(); ++it) stream[it.key()] = it.value();
    } else {
      stream = stream_today_;
      stream["connected"] = false;
    }
    json state{{"host", host_}, {"pid", static_cast<long>(getpid())}, {"started", started_}, {"now", now},
               {"active", active_}, {"reason", reason_}, {"paused", paused_}, {"stopped", stopped},
               {"fast_window", cal_.in_fast_window(now)},
               {"watch", {{"symbols", static_cast<long>(watch_.size())}, {"tiers", tiers}, {"named", static_cast<long>(named_.size())}}},
               {"apis", apis}, {"store", store_stats_}, {"gate", gate_.to_json()}, {"hot", hot_today_},
               {"runners", runner_last_}, {"stream", stream}, {"ingest", ingest_.state}, {"news_db", news_db_.state},
               {"cpp", {{"build", "cpp"}, {"shadow", shadow_}, {"worker_pid", worker_.pid() ? json(worker_.pid()) : json()},
                        {"content", content_state_}}}};
    write_json(files_.state, state);
  }

 public:

 private:
  Files files_;
  std::string config_path_, config_sig_;
  bool shadow_;
  json config_;
  news::Calendar cal_;
  std::string data_, repo_, host_;
  double started_ = 0;
  int lock_fd_ = -1;
  bool stop_requested_ = false, paused_ = false, active_ = true;
  std::string reason_ = "starting";
  std::map<std::string, std::shared_ptr<osan::NewsApi>> apis_;
  std::vector<std::string> api_order_, st_order_;
  std::map<std::string, json> st_, settings_;
  std::map<std::string, Job> running_;
  std::map<std::string, std::map<std::string, double>> polled_;
  ojson watch_, named_;
  double next_watch_ = 0, next_watch_write_ = 0, next_stats_ = 0, next_content_ = 0;
  json store_stats_ = json::object();
  std::unique_ptr<osan::Store> store_;
  json hot_today_, stream_today_, runner_last_, content_state_ = json::object();
  std::unique_ptr<Pool> pool_;
  PyWorker worker_;
  double worker_next_ = 0, worker_down_since_ = 0;
  std::vector<ojson> batches_;
  std::unique_ptr<osan::AlpacaStream> stream_;
  std::string stream_error_;
  Kept ingest_, news_db_;
  Gate gate_;
  std::deque<Run> runs_;
  double last_store_write_ = 0;
  std::string content_logged_, poll_ids_path_;
};

int Manager::serve() {
  term_flag = 0;
  install_signals(false);
  if (setpriority(PRIO_PROCESS, 0, getpriority(PRIO_PROCESS, 0) + 5) != 0) {
  }
  LOGI("OSA news manager started on %s, pid %d, %zu APIs%s (C++)", host_.c_str(), static_cast<int>(getpid()),
       apis_.size(), shadow_ ? ", SHADOW" : "");
  pool_ = std::make_unique<Pool>(static_cast<int>(num(config_, "workers")));
  std::optional<double> stop_at;
  while (!(stop_requested_ && running_.empty())) {
    if (term_flag) stop_requested_ = true;
    if (stop_requested_) {
      if (!stop_at) {
        stop_at = wall_now();
        for (auto &kv : apis_) kv.second->cancel = true;
        for (auto &kv : running_) kv.second.api->cancel = true;
      } else if (wall_now() - *stop_at > num(config_, "stop_grace_sec")) {
        std::string names;
        for (auto &kv : running_) names += (names.empty() ? "" : ", ") + kv.first;
        LOGW("stopping with polls still running: %s", names.c_str());
        break;
      }
    }
    tick(wall_now());
    real_clock().sleep(1.0);
  }
  if (stop_requested_) {
    std::ofstream o(files_.stopped);
    o << sformat("%.0f\n", wall_now());
  }
  flush_store(0, true);                   // nothing held is lost on a stop or a restart
  write_watch(wall_now());
  write_state(wall_now(), true);
  if (stream_) stream_->stop();
  stop_kept(ingest_, "osa_ingest", false, 10);
  stop_kept(news_db_, "osa_news_db", false, 30);
  if (!batches_.empty()) hot_tick(wall_now());
  worker_.stop(false);
  LOGI("OSA news manager stopped");
  pool_.release();                        // its threads wait on its queue: they end with the process (never destroyed)
  return 0;
}

// ------------------------------------------------------------------------------------------------------------
// status (describe_status)
// ------------------------------------------------------------------------------------------------------------
std::string describe_status(const json &state, long pid, long sup, double now) {
  std::vector<std::string> lines;
  auto g = [&](const json &o, const char *k) { return o.is_object() && o.contains(k) ? o[k] : json(); };
  auto s = [&](const json &v) { return pyval(v); };
  auto t = [&](const json &v) { return v.is_boolean() ? v.get<bool>() : (v.is_number() ? v.get<double>() != 0 : (v.is_string() ? !v.get<std::string>().empty() : !v.is_null())); };
  if (!pid) {
    lines.push_back("News manager: not running");
  } else {
    lines.push_back(sformat("News manager on %s: running, pid %ld%s, %s window", s(g(state, "host")).c_str(), pid,
                            t(g(state, "paused")) ? " PAUSED" : "", t(g(state, "fast_window")) ? "fast" : "slow"));
    lines.push_back(sformat("Polling: %s - %s", t(g(state, "active")) ? "yes" : "no", s(g(state, "reason")).c_str()));
  }
  json w = g(state, "watch");
  if (w.is_object() && !w.empty()) {
    std::string tiers;
    if (w.contains("tiers") && w["tiers"].is_object())
      for (auto it = w["tiers"].begin(); it != w["tiers"].end(); ++it)
        tiers += (tiers.empty() ? "" : ", ") + it.key() + " " + s(it.value());
    lines.push_back(sformat("Watching: %s symbols (%s); %s named by feeds", s(w.value("symbols", json(0))).c_str(),
                            tiers.c_str(), s(w.value("named", json(0))).c_str()));
  }
  json st = g(state, "store");
  if (st.is_object() && !st.empty())
    lines.push_back(sformat("Store: %s items today, %s symbols indexed, %s days, last write %s",
                            s(st.value("today_items", json(0))).c_str(), s(st.value("symbols", json(0))).c_str(),
                            s(st.value("days", json(0))).c_str(), ago(now, g(st, "last_write")).c_str()));
  json h = g(state, "hot");
  if (h.is_object() && t(g(h, "day"))) {
    json last = g(h, "last");
    std::string l;
    if (last.is_object() && !last.empty())
      l = "; last " + s(g(last, "symbol")) + " " + s(g(last, "rating")) + ": " + s(g(last, "title")).substr(0, 60);
    lines.push_back(sformat("Hot list: %s new hot item(s) today%s", s(h.value("count", json(0))).c_str(), l.c_str()));
  }
  json sm = g(state, "stream");
  if (sm.is_object() && !sm.empty()) {
    std::string what;
    if (t(g(sm, "connected")))
      what = "connected since " + ago(now, g(sm, "since")) + ", last message " + ago(now, g(sm, "last_message"));
    else
      what = "not connected" + (t(g(sm, "last_error")) ? " (" + s(g(sm, "last_error")).substr(0, 70) + ")" : std::string());
    std::string lag = g(sm, "lag_sec").is_number() ? sformat(", last %.0fs after publishing", g(sm, "lag_sec").get<double>()) : "";
    lines.push_back(sformat("Alpaca news stream: %s; %s items today (%s new)%s", what.c_str(),
                            s(sm.value("items", json(0))).c_str(), s(sm.value("new", json(0))).c_str(), lag.c_str()));
  }
  json ing = g(state, "ingest");
  if (ing.is_object() && !ing.empty())
    lines.push_back("Object database (osa_ingest): " +
                    (t(g(ing, "running")) ? "running, pid " + s(g(ing, "pid")) : "not running (last exit " + s(g(ing, "last_exit")) + ")") +
                    (t(g(ing, "restarts")) ? ", " + s(g(ing, "restarts")) + " restart(s)" : std::string()));
  json ndb = g(state, "news_db");
  if (ndb.is_object() && !ndb.empty()) {
    if (g(ndb, "enabled") == json(false)) {
      lines.push_back("News object database (osa_news_db): off (news_db_enabled false)");
    } else {
      std::string x = "News object database (osa_news_db): ";
      if (t(g(ndb, "running")))
        x += "running, pid " + s(g(ndb, "pid")) + ", " + (t(g(ndb, "phase")) ? s(g(ndb, "phase")) : "starting") +
             ", heartbeat " + ago(now, g(ndb, "heartbeat")) + ", last commit " + ago(now, g(ndb, "last_commit"));
      else
        x += "not running (last exit " + s(g(ndb, "last_exit")) + ")";
      if (t(g(ndb, "restarts"))) x += ", " + s(g(ndb, "restarts")) + " restart(s)";
      if (t(g(ndb, "hangs"))) x += ", " + s(g(ndb, "hangs")) + " hang(s)";
      lines.push_back(x);
    }
  }
  json apis = g(state, "apis");
  if (apis.is_object() && !apis.empty())
    lines.push_back(sformat("%-13s %-10s %12s %6s %5s %6s %4s  note", "API", "state", "last ok", "items", "new", "today", "err"));
  if (apis.is_object())
    for (auto it = apis.begin(); it != apis.end(); ++it) {
      const json &a = it.value();
      if (g(a, "available") != json("yes")) {
        lines.push_back(sformat("%-13s %-10s %12s %6s %5s %6s %4s  %s", it.key().c_str(), "off", "", "", "", "", "",
                                s(g(a, "available")).c_str()));
        continue;
      }
      std::string what = t(g(a, "running")) ? "polling" : (t(g(a, "failures")) ? "failing" : "ok");
      std::string note = (t(g(a, "failures")) || what == "failing") ? s(g(a, "last_error")).substr(0, 70) : "";
      if (g(a, "last_error").is_null() && !note.empty() && note == "None") note = "";
      lines.push_back(sformat("%-13s %-10s %12s %6s %5s %6s %4s  %s", it.key().c_str(), what.c_str(),
                              ago(now, g(a, "last_success")).c_str(), s(a.value("last_items", json(0))).c_str(),
                              s(a.value("last_new", json(0))).c_str(), s(a.value("new_today", json(0))).c_str(),
                              s(a.value("errors_today", json(0))).c_str(), note.c_str()));
    }
  lines.push_back(sup ? sformat("Supervisor: pid %ld", sup) : "Supervisor: not running");
  std::string out;
  for (size_t i = 0; i < lines.size(); ++i) out += (i ? "\n" : "") + lines[i];
  return out;
}

struct Args {
  std::map<std::string, std::string> opt;
  std::set<std::string> flags;
  std::vector<std::string> pos;
  bool has(const std::string &k) const { return opt.count(k) || flags.count(k); }
  std::string get(const std::string &k, const std::string &d = "") const {
    auto it = opt.find(k);
    return it == opt.end() ? d : it->second;
  }
};

Args parse_args(int argc, char **argv) {
  static const std::set<std::string> with_value{"--dir", "--config", "--wait", "-n", "--api"};
  Args a;
  for (int i = 1; i < argc; ++i) {
    std::string s = argv[i];
    if (s.size() > 1 && s[0] == '-' && !std::isdigit(static_cast<unsigned char>(s[1]))) {
      auto eq = s.find('=');
      if (eq != std::string::npos) a.opt[s.substr(0, eq)] = s.substr(eq + 1);
      else if (with_value.count(s) && i + 1 < argc) a.opt[s] = argv[++i];
      else a.flags.insert(s);
    } else {
      a.pos.push_back(s);
    }
  }
  return a;
}

// The shadow must never write the production data: refuse when OSA_DATA / OSAvar / OSAlogs are the live folders
std::string shadow_refusal() {
  std::string live = realpath_or(expanduser("~/osa_data"));
  std::string data = realpath_or(data_dir());
  for (auto &p : {data, realpath_or(var_dir(data_dir())), realpath_or(log_dir(data_dir())), realpath_or(manager_root())})
    if (p == live || p.rfind(live + "/", 0) == 0)
      return "the shadow must run on a scratch data folder (OSA_DATA, OSAvar, OSAlogs, the state dir), not " + p;
  if (getenv_or("OSA_UPLOAD", "1") != "0") return "the shadow needs OSA_UPLOAD=0";
  return "";
}

}  // namespace

int main(int argc, char **argv) {
  Args a = parse_args(argc, argv);
  std::string cmd = a.pos.empty() ? "status" : a.pos[0];
  bool shadow = a.has("--shadow") || shadow_env();
  if (shadow) {
    ::setenv("OSA_NEWS_SHADOW", "1", 1);
    std::string why = shadow_refusal();
    if (!why.empty() && (cmd == "start" || cmd == "ensure")) {
      std::printf("ERROR - %s\n", why.c_str());
      return 64;
    }
  }
  if (!getenv_or("OSA_CORE").empty() || a.has("--core")) {
    std::printf("ERROR - a dev core's news manager stays on Python (the C++ managers run the production core only)\n");
    return 64;
  }
  Files files(a.has("--dir") ? a.get("--dir") : manager_root());
  std::string config_path = a.has("--config") ? a.get("--config") : files.config();
  long pid = lock_pid(files.lock);
  json config;
  try {
    config = news::load_config(config_path);
  } catch (const std::exception &e) {
    std::printf("ERROR - bad config %s: %s\n", config_path.c_str(), e.what());
    return 1;
  }
  std::string log_file = join(log_dir(data_dir()), "osa_news_manager.log");
  makedirs(log_dir(data_dir()));
  if (cmd == "start" || cmd == "ensure") {
    bool fg = cmd == "start" && a.has("--foreground");
    std::string explicit_config = a.get("--config");
    ManagerSpec spec;
    spec.name = "news manager";
    spec.log_file = log_file;
    spec.files = files;
    spec.hang_sec = [config_path]() {
      try {
        return num(news::load_config(config_path), "hang_sec");
      } catch (const std::exception &) {
        return 180.0;
      }
    };
    spec.run_manager = [files, explicit_config, shadow]() {
      Manager m(files, explicit_config, shadow);
      if (!m.acquire()) {
        log().error("another news manager holds %s", files.lock.c_str());
        return lock_busy_exit(files.lock);
      }
      return m.serve();
    };
    spec.backup = {gate_command(str(config, "gate"), repo_dir()), "osa_news_manager.sh"};
    // setup_logging with the Python handler's size (10 MB, 5 backups)
    int rc = ensure_or_start(spec, cmd, num(config, "hang_sec"), num(config, "supervisor_grace_sec"), fg, "news manager");
    return rc < 0 ? 0 : rc;
  }
  if (cmd == "stop") {
    double wait = a.has("--wait") ? std::atof(a.get("--wait").c_str()) : 120;
    if (!pid && !lock_pid(files.sup_lock)) {
      std::printf("The news manager is not running\n");
      return 0;
    }
    return stop_manager(files, wait, "news manager");
  }
  if (cmd == "status") {
    json state = read_json(files.state, json::object());
    if (!state.is_object()) state = json::object();
    if (!state.contains("host")) state["host"] = short_host();
    long sup = lock_pid(files.sup_lock);
    if (a.has("--json")) {
      json out = state;
      out["manager_running"] = pid != 0;
      out["supervisor_pid"] = sup ? json(sup) : json();
      auto age = heartbeat_age(files, wall_now());
      out["heartbeat_age"] = age ? json(*age) : json();
      std::printf("%s\n", out.dump(1).c_str());
    } else {
      std::printf("%s\n", describe_status(state, pid, sup, wall_now()).c_str());
    }
    return pid || sup ? 0 : 3;
  }
  if (cmd == "run" || cmd == "pause" || cmd == "resume" || cmd == "drain" || cmd == "reload") {
    if (!pid && !lock_pid(files.sup_lock)) {
      std::printf("ERROR - the news manager is not running\n");
      return 1;
    }
    json kw = json::object();
    if (cmd == "run" && a.has("--api")) kw["api"] = a.get("--api");
    send(files, cmd, kw);
    std::printf("Sent '%s' to the news manager\n", cmd.c_str());
    return 0;
  }
  if (cmd == "config") {
    std::printf("%s\n", config.dump(1).c_str());
    return 0;
  }
  if (cmd == "history") {
    size_t n = a.has("-n") ? static_cast<size_t>(std::atoi(a.get("-n").c_str())) : 30;
    for (auto &h : read_history(files.history, n)) {
      std::string what = h.value("result", std::string()) == "error"
                             ? pyval(h.value("error", json()))
                             : sformat("%s items, %s new, %s errors", pyval(h.value("items", json(0))).c_str(),
                                       pyval(h.value("new", json(0))).c_str(), pyval(h.value("errors", json(0))).c_str());
      std::printf("%s %6.1fs %-13s %4s sym  %s\n", strftime_local(h["start"].get<double>(), "%m/%d %H:%M:%S").c_str(),
                  h["duration"].get<double>(), pyval(h["api"]).c_str(), pyval(h.value("symbols", json(0))).c_str(),
                  what.c_str());
    }
    return 0;
  }
  return 64;
}

}  // namespace newsmgr
}  // namespace osam
