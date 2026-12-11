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

// agent_runner.h: runs the AI agent core's agent at one decision point (cpp/bin/osa_core_agent, wrapper
// automate/osa_core_agent.sh run --core NAME --point P [--key K]): writes the point's context (agent_context.h), asks
// the agent through the core's backend, and checks what the core then reads from the decision file (agent.h read:
// applied or Public's fallback, and why, logged once in decisions.jsonl).
//
// The C++ production version of python/osa_sip/osa_sip/cores/agent_runner.py (the Python file stays the development
// version and the reference; tests: automate/tests/run_osa_agent_runner_tests.sh). The same commands, options,
// files, formats, refusals and logs.
//
// Backends (core.json "agent": {"backend": ...}; the model name lives there only, never in the code):
//   command      (11/24) any other AI agent's CLI: agent.command is its argv with {prompt}, {context_file},
//                {decision_file} and {folder} filled in, run like claude_code; agent.reply 'file' (default) or
//                'stdout' (its stdout is the decision JSON). With agent.auth 'api_key' the key (agent.key_env, from the
//                encrypted secrets store) goes to it in its key_env environment variable only; 'cli': its own login.
//   claude_code  (default) headless `claude -p` with the point's prompt (cpp/osa_trader/prompts/<point>.md), run in
//                the day's agent folder through fork / execvp with an argv (no shell), its tools restricted to reading
//                that folder and writing the one decision file, no MCP servers (--strict-mcp-config), a time limit
//                (timeout_sec; the process group is killed at the limit); its output goes to agent/<day>/runs.log
//   api          one Messages API request over libcurl (the prompt as the system prompt, the context as the user
//                message), the JSON reply written as the decision file. The key comes only from ANTHROPIC_API_KEY (the
//                encrypted secrets store, automate/drsecrets.sh anthropic), never from argv, settings, files or logs;
//                a plaintext key file is refused (plain_keys.h). ANTHROPIC_BASE_URL points
//                it elsewhere (the tests' fake server). Off unless the core's config names it.
// Only a dev core whose run_mode is virtual runs the agent here (the trader reads the decisions only for a dev core
// in virtual or dry_run mode, agent.h trader_config); the production core and paper cores are refused, except an
// ai_trader core (agent.own_trades: its own trade plan), which runs virtual, paper or as the production core.
// Nothing here schedules anything.

#ifndef OSA_TRADER_AGENT_RUNNER_H
#define OSA_TRADER_AGENT_RUNNER_H

#include <curl/curl.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <sys/wait.h>
#include <unistd.h>

#include <chrono>
#include <cstring>
#include <random>
#include <thread>

#include "agent_context.h"
#include "cores.h"

namespace otr {
namespace agent {

// a refusal of the runner (ERROR: on stderr, exit 2)
struct AgentRunError : std::runtime_error {
    explicit AgentRunError(const std::string &m) : std::runtime_error(m) {}
};

inline std::string self_dir() {
    char b[4096];
    ssize_t n = ::readlink("/proc/self/exe", b, sizeof b - 1);
    if(n <= 0) return ".";
    b[n] = 0;
    return fs::path(b).parent_path().string();
}
// cpp/bin/osa_core_agent -> cpp/osa_trader/prompts (OSA_AGENT_PROMPTS overrides)
inline std::string prompts_dir() {
    const char *e = std::getenv("OSA_AGENT_PROMPTS");
    if(e && *e) return e;
    return py_path((fs::path(self_dir()) / ".." / "osa_trader" / "prompts").lexically_normal().string());
}
inline std::string prompt_text(const std::string &point) { return read_text(pjoin(prompts_dir(), point + ".md")); }

inline std::string oct_mode(unsigned m) {
    char b[16];
    std::snprintf(b, sizeof b, "0o%o", m);
    return b;
}

// The key comes only from the environment (agent.key_env, default ANTHROPIC_API_KEY), which automate/drsecrets.sh
// fills from the encrypted secrets store (automate/osa_ai_keys.sh). owner 12/10/2026, no plaintext keys: a configured
// agent.key_file, or the old default file ~/.config/osa/<key_env in lower case>, is refused with the migration command
// (plain_keys.h), never read. AgentRunError otherwise (the key itself is never written anywhere)
inline std::string key_env_of(const J &cfg) {
    const J &k = get(cfg, "key_env");
    return py_truthy(k) ? py_str(k) : "ANTHROPIC_API_KEY";
}
inline std::string key_file_of(const J &cfg) {
    const J &k = get(cfg, "key_file");
    return py_truthy(k) ? py_str(k) : "";
}
inline std::string api_key(const J &cfg = J::object()) {
    std::string ke = key_env_of(cfg);
    std::string why = plainkeys::refusal(ke, key_file_of(cfg));
    if(!why.empty()) throw AgentRunError(why);
    std::string key = reg::strip(osacore::env_get(ke.c_str()));
    if(key.empty()) throw AgentRunError(plainkeys::no_key(ke));
    return key;
}

// the headless run: its tools limited to reading the day's agent folder and writing the one decision file. The
// permission rules take absolute paths ('//' + the path): a './' rule does not match outside a project.
inline std::vector<std::string> claude_code_argv(const J &cfg, const std::string &prompt, const std::string &context_name,
                                                 const std::string &decision_name, const std::string &claude, const std::string &folder_in) {
    std::string folder = py_path(osacore::abspath(folder_in));
    std::vector<std::string> argv{claude, "-p",
                                  prompt + "\n\nThe context file is " + folder + "/" + context_name + ". Write your decision as JSON to " +
                                      folder + "/" + decision_name + " and nothing else.",
                                  "--output-format", "json", "--strict-mcp-config",
                                  // file-edit rules (Edit) cover Write too: allow the one file, never deny Edit wholesale
                                  "--allowedTools", "Read(/" + folder + "/**)", "Edit(/" + folder + "/" + decision_name + ")",
                                  "Write(/" + folder + "/" + decision_name + ")",
                                  "--disallowedTools", "Bash", "WebFetch", "WebSearch", "NotebookEdit"};
    const J &model = get(cfg, "model");
    if(py_truthy(model)) { argv.push_back("--model"); argv.push_back(py_str(model)); }
    return argv;
}

struct ChildResult {
    bool timed_out = false;
    int rc = 0;                    // subprocess returncode: the exit status, or -signal
    std::string out, err;
};

// subprocess.run(argv, cwd=cwd, capture_output=True, timeout=timeout, stdin=DEVNULL) with fork / execvp (no shell);
// at the time limit the child's whole process group is killed. Uncaught FileNotFoundError when it cannot start.
// The child never inherits an API key (every *_API_KEY variable of this process, e.g. ANTHROPIC_API_KEY and
// GEMINI_API_KEY from automate/osa_ai_keys.sh) unless extra_env hands it over (the api_key auth): a CLI backend
// (auth cli: the logged-in session) must not bill or see the API key (review 12/10 PI2-3).
inline std::vector<std::string> api_key_vars_to_drop(const std::vector<std::pair<std::string, std::string>> &extra_env) {
    std::vector<std::string> out;
    for(char **e = environ; e && *e; ++e) {
        const char *eq = std::strchr(*e, '=');
        if(!eq) continue;
        std::string name(*e, eq - *e);
        static const std::string suf = "_API_KEY";
        if(name.size() < suf.size() || name.compare(name.size() - suf.size(), suf.size(), suf) != 0) continue;
        bool handed = false;
        for(const auto &kv : extra_env) if(kv.first == name) handed = true;
        if(!handed) out.push_back(name);
    }
    return out;
}
inline ChildResult run_child(const std::vector<std::string> &argv, const std::string &cwd, double timeout_sec,
                             const std::vector<std::pair<std::string, std::string>> &extra_env = {}) {
    const std::vector<std::string> drop = api_key_vars_to_drop(extra_env);
    int po[2], pe[2], px[2];
    if(::pipe2(po, O_CLOEXEC) || ::pipe2(pe, O_CLOEXEC) || ::pipe2(px, O_CLOEXEC)) throw Uncaught("OSError", std::strerror(errno));
    std::vector<char *> av;
    for(const auto &a : argv) av.push_back(const_cast<char *>(a.c_str()));
    av.push_back(nullptr);
    pid_t pid = ::fork();
    if(pid < 0) throw Uncaught("OSError", std::strerror(errno));
    if(pid == 0) {
        ::setpgid(0, 0);
        int stage = 0, e = 0;
        int dn = ::open("/dev/null", O_RDONLY);
        if(::chdir(cwd.c_str()) != 0) { stage = 1; e = errno; }
        else {
            for(const auto &n : drop) ::unsetenv(n.c_str());
            for(const auto &kv : extra_env) ::setenv(kv.first.c_str(), kv.second.c_str(), 1);
            ::dup2(dn, 0);
            ::dup2(po[1], 1);
            ::dup2(pe[1], 2);
            ::signal(SIGPIPE, SIG_DFL);
            ::execvp(av[0], av.data());
            stage = 2;
            e = errno;
        }
        int msg[2] = {stage, e};
        (void)!::write(px[1], msg, sizeof msg);
        ::_exit(255);
    }
    ::close(po[1]);
    ::close(pe[1]);
    ::close(px[1]);
    int msg[2] = {0, 0};
    ssize_t got = ::read(px[0], msg, sizeof msg);
    ::close(px[0]);
    if(got == (ssize_t)sizeof msg) {
        ::close(po[0]);
        ::close(pe[0]);
        int st;
        ::waitpid(pid, &st, 0);
        std::string what = msg[0] == 1 ? cwd : argv[0];
        throw Uncaught(msg[1] == ENOENT ? "FileNotFoundError" : (msg[1] == EACCES ? "PermissionError" : "OSError"),
                       "[Errno " + std::to_string(msg[1]) + "] " + std::strerror(msg[1]) + ": " + pyjson::py_repr(what));
    }
    ChildResult r;
    auto deadline = std::chrono::steady_clock::now() + std::chrono::microseconds((long long)(timeout_sec * 1e6));
    struct pollfd fds[2] = {{po[0], POLLIN, 0}, {pe[0], POLLIN, 0}};
    int open_n = 2;
    char buf[65536];
    while(open_n > 0) {
        auto left = std::chrono::duration_cast<std::chrono::milliseconds>(deadline - std::chrono::steady_clock::now()).count();
        if(left <= 0) { r.timed_out = true; break; }
        int n = ::poll(fds, 2, (int)std::min<long long>(left, 1000));
        if(n < 0) { if(errno == EINTR) continue; break; }
        for(int k = 0; k < 2; k++) {
            if(fds[k].fd < 0 || !(fds[k].revents & (POLLIN | POLLHUP | POLLERR))) continue;
            ssize_t m = ::read(fds[k].fd, buf, sizeof buf);
            if(m > 0) (k ? r.err : r.out).append(buf, size_t(m));
            else if(m == 0 || (errno != EINTR && errno != EAGAIN)) { ::close(fds[k].fd); fds[k].fd = -1; open_n--; }
        }
    }
    int st = 0;
    if(r.timed_out) {
        ::kill(-pid, SIGKILL);
        ::kill(pid, SIGKILL);
        for(auto &f : fds) if(f.fd >= 0) ::close(f.fd);
        ::waitpid(pid, &st, 0);
        return r;
    }
    // both pipes at their end: wait for the child, still within the limit
    while(true) {
        pid_t w = ::waitpid(pid, &st, WNOHANG);
        if(w == pid) break;
        if(std::chrono::steady_clock::now() >= deadline) {
            ::kill(-pid, SIGKILL);
            ::kill(pid, SIGKILL);
            ::waitpid(pid, &st, 0);
            r.timed_out = true;
            return r;
        }
        std::this_thread::sleep_for(std::chrono::milliseconds(20));
    }
    r.rc = WIFEXITED(st) ? WEXITSTATUS(st) : (WIFSIGNALED(st) ? -WTERMSIG(st) : st);
    return r;
}

// text=True: strict UTF-8 (UnicodeDecodeError otherwise) with universal newlines; s[-n:] in code points
inline std::string tail_text(const std::string &bytes, size_t n) {
    auto cps = text_cps(universal_newlines(bytes));
    return cps_utf8(cps, cps.size() > n ? cps.size() - n : 0);
}

// The run's cost a CLI reports on its JSON stdout (Claude Code: total_cost_usd, API-equivalent dollars), else none
inline std::optional<double> stdout_cost(const std::string &text) {
    try {
        J doc = pyjson::loads(text);
        if(doc.is_object() && doc.contains("total_cost_usd") && doc["total_cost_usd"].is_number()) return doc["total_cost_usd"].get<double>();
    } catch(const std::exception &) {}
    return std::nullopt;
}
inline std::string costs_path(const std::string &folder) { return pjoin(folder, "costs.jsonl"); }
// the day's AI cost so far: the sum of costs.jsonl in the day's agent folder
inline double cost_today(const std::string &folder) {
    std::ifstream f(costs_path(folder), std::ios::binary);
    if(!f) return 0.0;
    double total = 0;
    std::string line;
    while(std::getline(f, line)) {
        try {
            J r = pyjson::loads(line);
            if(r.is_object() && r.contains("cost_usd") && r["cost_usd"].is_number()) total += r["cost_usd"].get<double>();
        } catch(const std::exception &) {}
    }
    return total;
}
// '' unless agent.max_cost_usd_per_day is set and the day's runs reached it (then why)
inline std::string cost_cap(const J &cfg, const std::string &folder) {
    const J &cap = get(cfg, "max_cost_usd_per_day");
    if(!cap.is_number() || cap.get<double>() <= 0) return "";
    double spent = cost_today(folder);
    if(spent < cap.get<double>()) return "";
    char b[64];
    std::snprintf(b, sizeof b, "%.2f", spent);
    return "daily AI cost cap $" + fmt_g(cap.get<double>()) + " reached ($" + b + " today)";
}
// one line in the day's costs.jsonl for a run that reported its cost (the scoreboard nets it from the P&L)
inline void record_cost(const std::string &folder, const std::string &point, const J &out) {
    if(!out.contains("cost_usd")) return;
    std::error_code ec;
    fs::create_directories(folder, ec);
    std::ofstream f(costs_path(folder), std::ios::app | std::ios::binary);
    if(!f) return;
    J rec = J::object();
    rec["time"] = iso_us(wall_now_us(), true);
    rec["point"] = point;
    rec["backend"] = get(out, "backend");
    rec["cost_usd"] = out["cost_usd"];
    f << dumps_compact(rec) << "\n";
}

inline J run_claude_code(const J &cfg, const std::string &prompt, const std::string &context, const std::string &decision,
                         const std::string &claude = "claude") {
    fs::path cp(context);
    std::string folder = cp.parent_path().string();
    auto argv = claude_code_argv(cfg, prompt, cp.filename().string(), fs::path(decision).filename().string(), claude, folder);
    const J &t = cfg.contains("timeout_sec") ? cfg.at("timeout_sec") : J(300);
    double limit = (t.is_number() && numv(t) > 0) ? double(numv(t)) : 300.0;      // always a time limit
    ChildResult r = run_child(argv, folder, limit);
    if(r.timed_out) return J{{"backend", "claude_code"}, {"ok", false}, {"why", "timed out after " + py_str(get(cfg, "timeout_sec")) + "s"}};
    std::string out = tail_text(r.out, 4000), err = tail_text(r.err, 2000);
    J rec = J::object();
    rec["time"] = iso_us(wall_now_us(), true);
    rec["rc"] = r.rc;
    rec["context"] = cp.filename().string();
    rec["stdout"] = out;
    rec["stderr"] = err;
    std::string log = pjoin(folder, "runs.log");
    std::ofstream f(log, std::ios::app | std::ios::binary);
    if(!f) throw Uncaught("OSError", "[Errno " + std::to_string(errno) + "] " + std::strerror(errno) + ": " + pyjson::py_repr(log));
    f << dumps_compact(rec) << "\n";
    J res = J{{"backend", "claude_code"}, {"ok", r.rc == 0}, {"rc", r.rc}};
    if(auto c = stdout_cost(universal_newlines(r.out))) res["cost_usd"] = *c;
    return res;
}

// ---- the command backend (11/24): any other AI agent's CLI, agent.command with {prompt}, {context_file},
// {decision_file} and {folder} filled in (plain text replacement, no shell); agent.reply 'file' (default) or 'stdout'
inline std::vector<std::string> command_argv(const J &cfg, const std::string &prompt, const std::string &context, const std::string &decision) {
    fs::path cp(context);
    std::string folder = py_path(osacore::abspath(cp.parent_path().string()));
    std::string ctx = folder + "/" + cp.filename().string(), dec = folder + "/" + fs::path(decision).filename().string();
    bool to_stdout = py_eq(get(cfg, "reply"), J("stdout"));
    std::string full = to_stdout ? prompt + "\n\nThe context file is " + ctx + ". Answer with the decision JSON only, on standard output."
                                 : prompt + "\n\nThe context file is " + ctx + ". Write your decision as JSON to " + dec + " and nothing else.";
    const std::pair<std::string, std::string> vals[] = {{"{prompt}", full}, {"{context_file}", ctx}, {"{decision_file}", dec}, {"{folder}", folder}};
    std::vector<std::string> out;
    const J &cmd = get(cfg, "command");
    if(cmd.is_array())
        for(const auto &aj : cmd) {
            std::string a = py_str(aj);
            for(const auto &kv : vals) {            // str.replace: every occurrence, left to right
                std::string r;
                size_t pos = 0, f;
                while((f = a.find(kv.first, pos)) != std::string::npos) { r += a.substr(pos, f - pos) + kv.second; pos = f + kv.first.size(); }
                a = r + a.substr(pos);
            }
            out.push_back(a);
        }
    if(out.empty()) throw AgentRunError("the command backend needs \"command\" (its argv) in the core's agent config");
    return out;
}

// a reply's JSON: stripped, and out of a ``` fence (text.strip('`').split('\n', 1)[-1].rsplit('```', 1)[0])
inline std::string decision_text(std::string text) {
    text = py_strip_text(text);
    if(text.rfind("```", 0) == 0) {
        size_t a = text.find_first_not_of('`'), b = text.find_last_not_of('`');
        std::string s = a == std::string::npos ? "" : text.substr(a, b - a + 1);
        size_t nl = s.find('\n');
        if(nl != std::string::npos) s = s.substr(nl + 1);
        size_t f = s.rfind("```");
        if(f != std::string::npos) s = s.substr(0, f);
        text = s;
    }
    return text;
}

inline J run_command(const J &cfg, const std::string &prompt, const std::string &context, const std::string &decision) {
    auto argv = command_argv(cfg, prompt, context, decision);
    std::vector<std::pair<std::string, std::string>> env;
    const J &auth = get(cfg, "auth");
    if(!py_truthy(auth) || py_eq(auth, J("api_key"))) env.push_back({key_env_of(cfg), api_key(cfg)});
    fs::path cp(context);
    std::string folder = cp.parent_path().string();
    const J &t = cfg.contains("timeout_sec") ? cfg.at("timeout_sec") : J(300);
    double limit = (t.is_number() && numv(t) > 0) ? double(numv(t)) : 300.0;      // always a time limit
    ChildResult r = run_child(argv, folder, limit, env);
    if(r.timed_out) return J{{"backend", "command"}, {"ok", false}, {"why", "timed out after " + py_str(get(cfg, "timeout_sec")) + "s"}};
    J rec = J::object();
    rec["time"] = iso_us(wall_now_us(), true);
    rec["rc"] = r.rc;
    rec["context"] = cp.filename().string();
    rec["stdout"] = tail_text(r.out, 4000);
    rec["stderr"] = tail_text(r.err, 2000);
    std::string log = pjoin(folder, "runs.log");
    {
        std::ofstream f(log, std::ios::app | std::ios::binary);
        if(!f) throw Uncaught("OSError", "[Errno " + std::to_string(errno) + "] " + std::strerror(errno) + ": " + pyjson::py_repr(log));
        f << dumps_compact(rec) << "\n";
    }
    if(r.rc == 0 && py_eq(get(cfg, "reply"), J("stdout"))) {
        J doc;
        try {
            doc = pyjson::loads(decision_text(universal_newlines(r.out)));
        } catch(const pyjson::PyError &e) {
            return J{{"backend", "command"}, {"ok", false}, {"why", std::string("not JSON: ") + e.what()}};
        }
        atomic_json(decision, doc);
    }
    J res = J{{"backend", "command"}, {"ok", r.rc == 0}, {"rc", r.rc}};
    if(!py_eq(get(cfg, "reply"), J("stdout")))
        if(auto c = stdout_cost(universal_newlines(r.out))) res["cost_usd"] = *c;
    return res;
}

// ---- the api backend: POST {base}/v1/messages, retried as the SDK retries (408 / 409 / 429 / 5xx / no connection)

struct HttpReply {
    long status = 0;
    std::string body, error;
    std::map<std::string, std::string> headers;
};
inline size_t curl_body(char *p, size_t s, size_t n, void *u) { static_cast<std::string *>(u)->append(p, s * n); return s * n; }
inline size_t curl_header(char *p, size_t s, size_t n, void *u) {
    std::string h(p, s * n);
    size_t c = h.find(':');
    if(c != std::string::npos)
        (*static_cast<std::map<std::string, std::string> *>(u))[reg::lower(h.substr(0, c))] = reg::strip(h.substr(c + 1));
    return s * n;
}
inline HttpReply http_post_json(const std::string &url, const std::string &key, const std::string &body, long timeout_sec) {
    HttpReply r;
    CURL *c = curl_easy_init();
    if(!c) { r.error = "curl init"; return r; }
    struct curl_slist *h = nullptr;
    std::string kh = "x-api-key: " + key;
    h = curl_slist_append(h, "content-type: application/json");
    h = curl_slist_append(h, "accept: application/json");
    h = curl_slist_append(h, "anthropic-version: 2026-10-21");
    h = curl_slist_append(h, kh.c_str());
    curl_easy_setopt(c, CURLOPT_URL, url.c_str());
    curl_easy_setopt(c, CURLOPT_HTTPHEADER, h);
    curl_easy_setopt(c, CURLOPT_POSTFIELDS, body.c_str());
    curl_easy_setopt(c, CURLOPT_POSTFIELDSIZE, (long)body.size());
    curl_easy_setopt(c, CURLOPT_TIMEOUT, timeout_sec);
    curl_easy_setopt(c, CURLOPT_FOLLOWLOCATION, 0L);
    curl_easy_setopt(c, CURLOPT_NOSIGNAL, 1L);
    curl_easy_setopt(c, CURLOPT_USERAGENT, "osa_core_agent");
    curl_easy_setopt(c, CURLOPT_WRITEFUNCTION, curl_body);
    curl_easy_setopt(c, CURLOPT_WRITEDATA, &r.body);
    curl_easy_setopt(c, CURLOPT_HEADERFUNCTION, curl_header);
    curl_easy_setopt(c, CURLOPT_HEADERDATA, &r.headers);
    CURLcode rc = curl_easy_perform(c);
    if(rc != CURLE_OK) r.error = curl_easy_strerror(rc);
    else curl_easy_getinfo(c, CURLINFO_RESPONSE_CODE, &r.status);
    curl_slist_free_all(h);
    curl_easy_cleanup(c);
    std::fill(kh.begin(), kh.end(), '\0');
    return r;
}
inline bool should_retry(const HttpReply &r) {
    if(r.status == 0) return true;
    auto it = r.headers.find("x-should-retry");
    if(it != r.headers.end()) { if(it->second == "true") return true; if(it->second == "false") return false; }
    return r.status == 408 || r.status == 409 || r.status == 429 || r.status >= 500;
}
inline double retry_wait(const HttpReply &r, int retries_left, int max_retries) {
    for(const char *k : {"retry-after-ms", "retry-after"}) {
        auto it = r.headers.find(k);
        if(it == r.headers.end()) continue;
        char *end = nullptr;
        double v = std::strtod(it->second.c_str(), &end);
        if(end && *end == 0 && v >= 0) {
            double s = std::string(k) == "retry-after-ms" ? v / 1000.0 : v;
            if(s > 0 && s <= 60) return s;
        }
    }
    int n = max_retries - retries_left;
    double d = std::min(0.5 * std::pow(2.0, n), 8.0);
    static std::mt19937 g{std::random_device{}()};
    return d * (1.0 - 0.25 * std::uniform_real_distribution<double>(0, 1)(g));
}

// The judgment inputs next to the context (agent/<day>/inputs/: the learning database, the driver scores, hot news, the
// forecast cone, the market state, the bounce list), each one not empty, in name order, so the api backend sees what
// the claude_code agent reads (11/24: the same test for both)
inline std::string inputs_text(const std::string &context) {
    std::string dir = (fs::path(context).parent_path() / "inputs").string(), out;
    std::error_code ec;
    if(!fs::is_directory(dir, ec)) return out;
    std::vector<std::string> names;
    for(auto it = fs::directory_iterator(dir, ec); !ec && it != fs::directory_iterator(); it.increment(ec))
        if(it->is_regular_file(ec)) names.push_back(it->path().filename().string());
    std::sort(names.begin(), names.end());
    for(const auto &n : names) {
        std::string text = read_text(pjoin(dir, n));
        if(py_strip_text(text).empty()) continue;
        out += "\n\nInput inputs/" + n + ":\n" + text;
    }
    return out;
}

inline J run_api(const J &cfg, const std::string &prompt, const std::string &context, const std::string &decision) {
    const J &model = get(cfg, "model");
    if(!py_truthy(model)) throw AgentRunError("the api backend needs \"model\" in the core's agent config");
    std::string key = api_key(cfg);
    std::string base = osacore::env_get("ANTHROPIC_BASE_URL");
    if(base.empty()) base = "https://api.anthropic.com";
    while(!base.empty() && base.back() == '/') base.pop_back();
    J req = J::object();
    req["model"] = model;
    req["max_tokens"] = 16000;
    req["system"] = prompt;
    req["messages"] = J::array({J{{"role", "user"}, {"content", "Context (JSON):\n" + read_text(context) + inputs_text(context) +
                                                                  "\n\nAnswer with the decision JSON only."}}});
    std::string body = req.dump();
    const int MAX_RETRIES = 2;
    HttpReply r;
    for(int left = MAX_RETRIES;; left--) {
        r = http_post_json(base + "/v1/messages", key, body, 600);
        bool ok = r.status >= 200 && r.status < 300;
        if(ok || left <= 0 || !should_retry(r)) break;
        std::this_thread::sleep_for(std::chrono::duration<double>(retry_wait(r, left, MAX_RETRIES)));
    }
    std::fill(key.begin(), key.end(), '\0');
    if(r.status == 0) throw Uncaught("anthropic.APIConnectionError", "Connection error. (" + r.error + ")");
    if(r.status < 200 || r.status >= 300)
        throw Uncaught("anthropic.APIStatusError", "Error code: " + std::to_string(r.status) + " - " + cp_slice(r.body, 500));
    J resp;
    try {
        resp = J::parse(r.body);
    } catch(const std::exception &e) {
        throw Uncaught("anthropic.APIResponseValidationError", std::string("the response is not JSON: ") + e.what());
    }
    if(py_eq(get(resp, "stop_reason"), J("refusal"))) return J{{"backend", "api"}, {"ok", false}, {"why", "refused"}};
    std::string text;
    const J &content = get(resp, "content");
    if(content.is_array())
        for(const auto &b : content)
            if(b.is_object() && py_eq(get(b, "type"), J("text")) && get(b, "text").is_string()) text += b.at("text").get<std::string>();
    text = py_strip_text(text);
    if(text.rfind("```", 0) == 0) {
        // text.strip('`').split('\n', 1)[-1].rsplit('```', 1)[0]
        size_t a = text.find_first_not_of('`'), b = text.find_last_not_of('`');
        std::string s = a == std::string::npos ? "" : text.substr(a, b - a + 1);
        size_t nl = s.find('\n');
        if(nl != std::string::npos) s = s.substr(nl + 1);
        size_t f = s.rfind("```");
        if(f != std::string::npos) s = s.substr(0, f);
        text = s;
    }
    J doc;
    try {
        doc = pyjson::loads(text);
    } catch(const pyjson::PyError &e) {
        return J{{"backend", "api"}, {"ok", false}, {"why", std::string("not JSON: ") + e.what()}};
    }
    atomic_json(decision, doc);
    J res = J{{"backend", "api"}, {"ok", true}};
    // the cost from the reply's token counts at agent.price_usd_per_mtok {"in", "out"} (cache reads a tenth of "in",
    // cache writes twice it)
    const J &price = get(cfg, "price_usd_per_mtok");
    const J &usage = get(resp, "usage");
    if(price.is_object() && get(price, "in").is_number() && get(price, "out").is_number() && usage.is_object()) {
        double pin = price["in"].get<double>(), pout = price["out"].get<double>();
        auto n = [&](const char *k) { const J &v = get(usage, k); return v.is_number_integer() ? double(v.get<long long>()) : 0.0; };
        res["cost_usd"] = py_round((n("input_tokens") * pin + n("cache_read_input_tokens") * pin / 10 + n("cache_creation_input_tokens") * pin * 2 +
                                    n("output_tokens") * pout) / 1e6, 6);
    }
    return res;
}

// The shared agent lessons (personal 11/25: "the ability for the other agents to add learning and new entries"): a valid
// decision's lessons / news notes go to <main data>/var/osa_agent_learning/lessons.jsonl, which every agent reads
// (python/osa_agents/agent_inputs.py copies the newest into its inputs/agent_lessons.jsonl)
// personal 12/07: each AI core has its own learning database: the lessons also go to <core>/var/osa_agent_learning/
// lessons.jsonl, the only lessons file agent_inputs.py gives that core; the shared file stays (the screener reads it)
inline void share_lessons(const osacore::Core &core, const std::string &point, const J &value, long long now) {
    const J &ls = get(value, "lessons");
    if(!ls.is_array() || ls.empty()) return;
    std::string main = osacore::env_get("OSA_CORE_MAIN_DATA");
    if(main.empty()) main = core.root;
    std::string body;
    for(const auto &l : ls) {
        J rec = J::object();
        rec["time"] = iso_us(now, true);
        rec["core"] = core.name;
        rec["point"] = point;
        rec["kind"] = get(l, "kind");
        rec["ticker"] = get(l, "ticker");
        rec["text"] = get(l, "text");
        body += dumps_compact(rec) + "\n";
    }
    std::vector<std::string> roots = {main};
    if(fs::path(core.root) != fs::path(main)) roots.push_back(core.root);
    for(const auto &r : roots) {
        std::string dir = (fs::path(r) / "var" / "osa_agent_learning").string();
        std::error_code ec;
        fs::create_directories(dir, ec);
        std::ofstream f((fs::path(dir) / "lessons.jsonl").string(), std::ios::app | std::ios::binary);
        if(f) f << body;
    }
}

// Guarded self-tuning (personal 11/25: "allow it to change its trader settings"): with agent.self_tune true, an
// ai_trader core in virtual applies its nightly_tune proposals to its own trade settings, only these settings and
// only inside these ranges; each change is logged (agent/<day>/self_tune.jsonl) and the file before it is kept
// (trading/trade_settings_paper.json.bak_self_tune_<stamp>). Never production, paper or live.
inline const std::map<std::string, std::pair<double, double>> &SELF_TUNE_RANGES() {
    static const std::map<std::string, std::pair<double, double>> r = {
        {"max_risk_per_trade", {25, 100}}, {"max_open_positions", {1, 4}}, {"goal_trades_per_day", {1, 8}},
        {"min_entry_reward_risk", {1.0, 3.0}}, {"max_position_dollars", {500, 3300}}, {"confirm_target_r", {1.5, 4.0}},
        {"cone_skip_p_t1", {0.0, 0.6}}, {"min_day_trade_score", {0, 90}}, {"max_price", {1, 500}}, {"min_stop_pct", {1, 15}},
        {"max_trades_per_day", {1, 20}}};
    return r;
}
inline J self_tune(const osacore::Core &core, const J &cfg, const J &value, long long now) {
    J res = J{{"applied", J::array()}, {"ignored", J::array()}};
    std::error_code fec;
    bool on = py_truthy(get(cfg, "self_tune")) || fs::exists(fs::path(core.root) / "etc" / "agent_self_tune.on", fec);
    // personal 11/27: "For paper trading limits are the limits the core sets": a promoted AI core keeps tuning itself in
    // paper (production included); never live
    bool paper_ok = core.run_mode() == "paper" && fs::exists(fs::path(core.root) / "etc" / "agent_self_tune_any.on", fec);
    if(!on || !py_truthy(get(cfg, "own_trades")) || (core.run_mode() != "virtual" && !paper_ok) || (core.production && !paper_ok))
        return J{{"off", "self-tuning is off (agent.self_tune or etc/agent_self_tune.on; an ai_trader core in virtual, or in paper with etc/agent_self_tune_any.on; never live)"}};
    std::string path = (fs::path(core.root) / "trading" / "trade_settings_paper.json").string();
    J s;
    try { s = pyjson::read_json(path); } catch(const std::exception &e) { return J{{"error", e.what()}}; }
    J before = s;
    bool any_setting = fs::exists(fs::path(core.root) / "etc" / "agent_self_tune_any.on", fec);
    for(const auto &p : get(value, "proposals")) {
        std::string k = py_str(get(p, "setting"));
        auto it = SELF_TUNE_RANGES().find(k);
        const J &v = get(p, "value");
        // etc/agent_self_tune_any.on (personal 11/27: "remove all limits"): any trade setting the file already has, with
        // the same JSON type, no range; never a live_ key, a secret-like key, or the overlay / regime structures
        if(any_setting && it == SELF_TUNE_RANGES().end()) {
            static const std::regex secret("(key|secret|token|password|account)", std::regex::icase);
            const J &old0 = get(s, k.c_str());
            bool bad = k.empty() || !s.contains(k) || k.rfind("live_", 0) == 0 || std::regex_search(k, secret) ||
                       k == "session_overlays" || k == "regime_overlays" || k == "regime_state" || old0.is_object();
            bool same_type = (old0.is_number() && v.is_number()) || (old0.is_boolean() && v.is_boolean()) || (old0.is_string() && v.is_string()) ||
                             (old0.is_array() && v.is_array()) || old0.is_null();
            if(bad || !same_type) { res["ignored"].push_back(J{{"setting", k}, {"why", bad ? "not a setting it may change" : "not the setting's type"}}); continue; }
            J oldv = old0;
            s[k] = v;
            res["applied"].push_back(J{{"setting", k}, {"old", oldv}, {"new", v}, {"reason", get(p, "reason")}});
            continue;
        }
        if(it == SELF_TUNE_RANGES().end()) { res["ignored"].push_back(J{{"setting", k}, {"why", "not a self-tune setting"}}); continue; }
        if(!v.is_number()) { res["ignored"].push_back(J{{"setting", k}, {"why", "not a number"}}); continue; }
        double x = v.get<double>();
        if(!any_setting && (x < it->second.first || x > it->second.second)) {
            res["ignored"].push_back(J{{"setting", k}, {"why", "outside " + fmt_g(it->second.first) + "-" + fmt_g(it->second.second)}});
            continue;
        }
        J old = get(s, k.c_str());
        s[k] = (k == "max_open_positions" || k == "goal_trades_per_day") ? J((long long)std::llround(x)) : J(x);
        res["applied"].push_back(J{{"setting", k}, {"old", old}, {"new", s[k]}, {"reason", get(p, "reason")}});
    }
    if(res["applied"].empty()) return res;
    std::string stamp = stamp_of_us(now);
    std::error_code ec;
    fs::copy_file(path, path + ".bak_self_tune_" + stamp, fs::copy_options::overwrite_existing, ec);
    std::ofstream(path + ".tmp", std::ios::binary) << s.dump(2) << "\n";
    fs::rename(path + ".tmp", path, ec);
    std::ofstream log((fs::path(day_dir(py_path(core.root), day_of_us(now))) / "self_tune.jsonl").string(), std::ios::app | std::ios::binary);
    if(log) log << dumps_compact(J{{"time", iso_us(now, true)}, {"applied", res["applied"]}, {"ignored", res["ignored"]},
                                    {"backup", path + ".bak_self_tune_" + stamp}}) << "\n";
    return res;
}

// One decision point: the context, the backend, and what the core then reads (applied or fallback).
// key: nullptr = none given; settings: null = none (no limits)
inline J run(const osacore::Core &core, const std::string &point, long long now, const std::string *key_in, const J &settings) {
    J cfg = agent_config(core.manifest);
    if(!py_truthy(get(cfg, "enabled"))) throw AgentRunError("core " + core.name + " has no agent (core.json agent.enabled)");
    // osa_prod: as the trader reads them (agent.h trader_config), only for a dev core in virtual (or dry_run) mode
    // an ai_trader core (agent.own_trades) also runs in paper and as the production core (live needs agent.live_ok,
    // registry check_manifest)
    if(py_truthy(get(cfg, "own_trades"))) {
        if(core.run_mode() != "virtual" && core.run_mode() != "paper" && core.run_mode() != "live")
            throw AgentRunError("core " + core.name + " runs " + core.run_mode() + ": an ai_trader core runs virtual, paper or live");
    } else {
        if(core.production)
            throw AgentRunError("core " + core.name + " is the production core: the agent runs only on a dev core in virtual mode");
        if(core.run_mode() != "virtual")
            throw AgentRunError("core " + core.name + " runs " + core.run_mode() + ": the agent runs only on a dev core in virtual mode");
    }
    if(!has(POINTS(), point)) throw AgentRunError("unknown point " + point);
    std::string keyv;
    const std::string *key = key_in;
    if(point == "session_plan" && (!key || !has(PHASES(), *key))) throw AgentRunError("session_plan needs --key pre|regular|post");
    if(point == "nightly_tune" && (!key || key->empty())) { keyv = day_of_us(now); key = &keyv; }
    {                                       // the kill switch and the agent windows (11/24): no agent call then
        std::string iso = iso_us(now);
        std::string why = killed(py_path(core.root));
        // the windows limit the trading calls; the nightly review (self-tuning) runs after the close
        if(why.empty() && point != "nightly_tune") why = outside_windows(cfg, iso.size() >= 16 ? iso.substr(11, 5) : std::string());
        if(why.empty()) why = cost_cap(cfg, day_dir(py_path(core.root), day_of_us(now)));
        if(!why.empty()) return J{{"backend", get(cfg, "backend")}, {"ok", true}, {"skipped", why}, {"status", "skipped"}, {"why", why}};
    }
    std::string root = py_path(core.root);
    J payload = build_context(root, point, now, settings, key);
    std::string context = write_context(root, point, now, payload, cfg);
    J cdoc = pyjson::loads(read_text(context));
    std::string decision = py_str(cdoc.at("decision_file"));
    // personal 11/27: "a blank slate and setup their own trading skills": etc/agent_blank_slate.on swaps the trade plan
    // prompt for prompts/trade_plan_blank.md (no trading advice; the agent keeps its own playbook)
    std::error_code bec;
    bool blank = point == "trade_plan" && fs::exists(fs::path(core.root) / "etc" / "agent_blank_slate.on", bec);
    std::string prompt = prompt_text(blank ? "trade_plan_blank" : point);
    J out = py_eq(get(cfg, "backend"), J("api"))       ? run_api(cfg, prompt, context, decision)
            : py_eq(get(cfg, "backend"), J("command")) ? run_command(cfg, prompt, context, decision)
                                                       : run_claude_code(cfg, prompt, context, decision);
    record_cost(fs::path(context).parent_path().string(), point, out);
    J tickers = J::array();
    std::set<std::string> seen;
    for(auto it = payload.at("lists").begin(); it != payload.at("lists").end(); ++it)
        for(const auto &row : it.value()) {
            const J &t = get(row, "Ticker");
            if(py_truthy(t) && seen.insert(py_str(t)).second) tickers.push_back(t);
        }
    if(payload.contains("movers") && payload.at("movers").is_array())      // agent_sip_free: the movers pool may be traded too
        for(const auto &row : payload.at("movers")) {
            const J &t = get(row, "Ticker");
            if(py_truthy(t) && seen.insert(py_str(t)).second) tickers.push_back(t);
        }
    J limits = J{{"entries", settings.is_null() ? J::object() : entry_limits(settings)}, {"tickers", tickers}};
    // read as of when the decision was written (just now): its deadline counts from its context
    std::error_code ec;
    long long when = now;
    if(fs::exists(decision, ec)) { auto m = mtime_us(decision); if(m) when = *m; }
    std::string name = fs::path(decision).filename().string();
    std::string dkey = name.size() >= point.size() + 6 ? name.substr(point.size() + 1, name.size() - point.size() - 6) : "";
    Decision d = read(root, point, dkey, iso_us(std::max(now, when)), cfg, limits);
    log_decision(root, iso_us(now), d);
    if(d.status == "applied") {
        share_lessons(core, point, d.value, now);
        if(point == "nightly_tune") out["self_tune"] = self_tune(core, cfg, d.value, now);
        // personal 11/27: "they can change their settings at any time to make adjustments": a trade plan's optional
        // "settings" ([{setting, value, reason}]) go through the same guarded self-tune, at once
        if(point == "trade_plan" && get(d.value, "settings").is_array() && !get(d.value, "settings").empty())
            out["self_tune"] = self_tune(core, cfg, J{{"proposals", get(d.value, "settings")}}, now);
        // the agent's own playbook (blank slate): agent/playbook.md, each version kept in agent/<day>/
        const J &pb = get(d.value, "playbook");
        if(point == "trade_plan" && pb.is_string() && !pb.get<std::string>().empty()) {
            std::string text = pb.get<std::string>().substr(0, 6000);
            std::error_code pec;
            fs::create_directories(fs::path(core.root) / "agent", pec);
            std::ofstream(fs::path(core.root) / "agent" / "playbook.md", std::ios::binary) << text << "\n";
            std::ofstream(fs::path(day_dir(py_path(core.root), day_of_us(now))) / ("playbook_" + stamp_of_us(now) + ".md"), std::ios::binary) << text << "\n";
            out["playbook"] = (long long)text.size();
        }
        // personal 11/27: "the AI cores to make screener suggestions and create their own todays picks outside the
        // screener": today_picks -> etc/today_list.txt (agent_inputs puts them first among its candidates, with their
        // news, similar setups, Level 2 and options); screener_suggestions -> var/osa_agent_learning/screener_suggestions.jsonl
        if(point == "trade_plan") {
            static const std::regex tick("^[A-Z][A-Z.\\-]{0,9}$");
            const J &tp = get(d.value, "today_picks");
            if(tp.is_array()) {
                std::string body = "# " + core.name + "'s own today picks, " + iso_us(now, true) + "\n";
                int n = 0;
                for(const auto &x : tp) {
                    std::string t = upper(x.is_object() ? py_str(get(x, "ticker")) : py_str(x));
                    if(std::regex_match(t, tick) && n < 15) { body += t + "\n"; n++; }
                }
                std::error_code tec;
                fs::create_directories(fs::path(core.root) / "etc", tec);
                std::ofstream(fs::path(core.root) / "etc" / "today_list.txt", std::ios::binary) << body;
                out["today_picks"] = n;
            }
            const J &ss = get(d.value, "screener_suggestions");
            if(ss.is_array() && !ss.empty()) {
                const char *m = std::getenv("OSA_CORE_MAIN_DATA");
                fs::path dir = ((m && *m) ? fs::path(m) : fs::path(core.root)) / "var" / "osa_agent_learning";
                std::error_code sec;
                fs::create_directories(dir, sec);
                std::ofstream f((dir / "screener_suggestions.jsonl").string(), std::ios::app | std::ios::binary);
                int n = 0;
                for(const auto &x : ss) {
                    if(n >= 5) break;
                    std::string text = x.is_object() ? py_str(get(x, "suggestion")) : py_str(x);
                    if(text.empty()) continue;
                    f << dumps_compact(J{{"time", iso_us(now, true)}, {"core", core.name}, {"suggestion", text.substr(0, 600)},
                                         {"reason", x.is_object() ? J(py_str(get(x, "reason")).substr(0, 600)) : J("")}}) << "\n";
                    n++;
                }
                out["screener_suggestions"] = n;
            }
        }
    }
    out["context"] = context;
    out["decision"] = decision;
    out["status"] = d.status;
    out["why"] = d.why;
    J notes = J::array();
    for(const auto &n : d.notes) notes.push_back(n);
    out["notes"] = notes;
    return out;
}

}  // namespace agent
}  // namespace otr

#endif
