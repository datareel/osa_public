// ai_keys_test.cpp - the managers' AI key handling (ai_keys.h; 12/11/2026 decision D3, review 12/10 PI2-3) on made-up
// values only: take() empties the environment (and reads the private pipe), a non-agent child (the real spawn path,
// and std::system) has no key, an api-backend agent job gets its one key, a CLI-login agent none. No value is printed.
//
//   osa_ai_keys_test SCRATCH_DIR        exit 0 when every check passes

#include "ai_keys.h"

#include <fcntl.h>
#include <unistd.h>

#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <sstream>
#include <string>

using namespace osam;

static int ok_n = 0, fail_n = 0;
static void check(const std::string &what, bool good) {
  std::printf("%s  %s\n", good ? "ok  " : "FAIL", what.c_str());
  (good ? ok_n : fail_n)++;
}
static std::string slurp(const std::string &p) {
  std::ifstream f(p);
  std::stringstream s;
  s << f.rdbuf();
  return s.str();
}
static bool has_line(const std::string &text, const std::string &line) {
  return ("\n" + text).find("\n" + line + "\n") != std::string::npos;
}

int main(int argc, char **argv) {
  if (argc != 2) {
    std::fprintf(stderr, "usage: osa_ai_keys_test SCRATCH_DIR\n");
    return 2;
  }
  std::string dir = argv[1];
  const std::string A = "MADE-UP-ANTHROPIC-0001", G = "MADE-UP-GEMINI-0002";

  // the wrapper's two routes: an exported key (a hand run) and the private pipe (osa_ai_keys_exec)
  setenv("ANTHROPIC_API_KEY", A.c_str(), 1);
  int p[2];
  if (pipe(p) != 0) return 2;
  std::string line = "GEMINI_API_KEY=" + G + "\nNOT_A_KEY=x\n";
  if (write(p[1], line.data(), line.size()) != static_cast<ssize_t>(line.size())) return 2;
  close(p[1]);
  setenv("OSA_AI_KEYS_FD", std::to_string(p[0]).c_str(), 1);

  aikeys::take();
  check("take(): ANTHROPIC_API_KEY is out of the manager's environment", std::getenv("ANTHROPIC_API_KEY") == nullptr);
  check("take(): GEMINI_API_KEY was never in it (the pipe)", std::getenv("GEMINI_API_KEY") == nullptr);
  check("take(): OSA_AI_KEYS_FD unset and the pipe closed", std::getenv("OSA_AI_KEYS_FD") == nullptr && fcntl(p[0], F_GETFD) == -1);
  check("take(): both keys held (present for the key gates)", aikeys::present("ANTHROPIC_API_KEY") && aikeys::present("GEMINI_API_KEY"));
  check("take(): the held values are the given ones (compared, not printed)", aikeys::get("ANTHROPIC_API_KEY") == A && aikeys::get("GEMINI_API_KEY") == G);
  check("take(): a line that is not a *_API_KEY name is ignored", !aikeys::present("NOT_A_KEY"));

  // the key rule (the same as the gates)
  json api = {{"enabled", true}, {"backend", "api"}, {"model", "m"}};
  json cli = {{"enabled", true}, {"backend", "claude_code"}, {"auth", "cli"}};
  json cmd = {{"enabled", true}, {"backend", "command"}, {"auth", "api_key"}, {"key_env", "GEMINI_API_KEY"}};
  json off = {{"enabled", false}, {"backend", "api"}};
  check("agent_key_name: api backend -> ANTHROPIC_API_KEY", aikeys::agent_key_name(api) == "ANTHROPIC_API_KEY");
  check("agent_key_name: the logged-in CLI -> none", aikeys::agent_key_name(cli).empty());
  check("agent_key_name: agent.key_env -> that name", aikeys::agent_key_name(cmd) == "GEMINI_API_KEY");
  check("agent_key_name: agent off -> none", aikeys::agent_key_name(off).empty());

  auto run = [&](const std::string &name, const json *agent) {
    std::string out = dir + "/env_" + name + ".txt";
    Spawn s;
    s.argv = {"/bin/sh", "-c", "env > \"$1\"", "sh", out};
    s.tag = "test:" + name;
    if (agent) aikeys::inject(s, aikeys::agent_key_name(*agent));
    auto c = real_runner().spawn(s);
    c->wait();
    return slurp(out);
  };
  std::string e = run("non_agent", nullptr);
  check("a non-agent child (the manager's spawn path) has no *_API_KEY", !e.empty() && e.find("_API_KEY=") == std::string::npos);
  e = run("cli_agent", &cli);
  check("a CLI-login agent job has no *_API_KEY", !e.empty() && e.find("_API_KEY=") == std::string::npos);
  e = run("api_agent", &api);
  check("an api-backend agent job gets ANTHROPIC_API_KEY (its value)", has_line(e, "ANTHROPIC_API_KEY=" + A));
  check("  and no other key", e.find("GEMINI_API_KEY=") == std::string::npos);
  e = run("cmd_agent", &cmd);
  check("a command agent with key_env GEMINI_API_KEY gets that one only", has_line(e, "GEMINI_API_KEY=" + G) && e.find("ANTHROPIC_API_KEY=") == std::string::npos);
  std::string sys_out = dir + "/env_system.txt";
  int rc = std::system(("env > '" + sys_out + "'").c_str());
  e = slurp(sys_out);
  check("std::system / popen children of the manager have no *_API_KEY", rc == 0 && !e.empty() && e.find("_API_KEY=") == std::string::npos);

  std::printf("ai_keys: %d passed, %d failed\n", ok_n, fail_n);
  return fail_n ? 1 : 0;
}
