// SPDX-License-Identifier: GPL-3.0-or-later
// memory_repl.cpp: see memory_repl.h.
#include "memory_repl.h"

#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <sys/wait.h>
#include <unistd.h>

#include <cctype>
#include <cerrno>
#include <chrono>
#include <cstdio>
#include <cstring>
#include <filesystem>

namespace fs = std::filesystem;

namespace osa {

namespace {

bool fail(std::string *why, const std::string &w) {
  if(why) *why = w;
  return false;
}

std::string hex64(uint64_t v) {
  char b[17];
  std::snprintf(b, sizeof b, "%016llx", static_cast<unsigned long long>(v));
  return b;
}

std::string check_of(const std::string &key, const std::string &body) { return hex64(fnv64(key + "\n" + body)); }

}  // namespace

bool valid_db_name(const std::string &n) {
  if(n.empty() || n.size() > 64) return false;
  for(char c : n)
    if(!(std::isalnum(static_cast<unsigned char>(c)) || c == '_' || c == '-')) return false;
  return true;
}

J state_json(const std::string &db, const DbState &s) {
  return J{{"db", db},       {"exists", s.exists},       {"role", s.role},
           {"count", s.count}, {"last_seq", s.last_seq}, {"last_key", s.last_key},
           {"updated_us", s.updated_us}, {"journal_pending", s.journal_pending}};
}

bool state_from_json(const J &j, DbState &s) {
  if(!j.is_object()) return false;
  try {
    s.exists = j.value("exists", false);
    s.role = j.value("role", "primary");
    s.count = j.value("count", static_cast<uint64_t>(0));
    s.last_seq = j.value("last_seq", static_cast<uint64_t>(0));
    s.last_key = j.value("last_key", "");
    s.updated_us = j.value("updated_us", static_cast<int64_t>(0));
    s.journal_pending = j.value("journal_pending", false);
  } catch(...) {
    return false;
  }
  return true;
}

bool make_batch(const std::string &db, uint64_t primary_last, const std::vector<DbRecord> &recs, std::string &text, std::string *why) {
  text.clear();
  try {
    text += J{{"type", "batch"}, {"db", db}, {"primary_last_seq", primary_last}, {"count", recs.size()}}.dump() + "\n";
    for(const DbRecord &r : recs)
      text += J{{"seq", r.seq}, {"key", r.key}, {"body", r.body}, {"check", check_of(r.key, r.body)}}.dump() + "\n";
  } catch(const std::exception &e) {
    return fail(why, std::string("a record cannot be sent as text: ") + e.what());
  }
  return true;
}

bool apply_batch(RecordDb &backup, const std::string &db, const std::string &text, std::string *why) {
  std::vector<DbRecord> recs;
  size_t pos = 0, lines = 0;
  uint64_t count = 0;
  bool head = false;
  while(pos < text.size()) {
    size_t nl = text.find('\n', pos);
    if(nl == std::string::npos) return fail(why, "refused: the batch ends in the middle of a line (cut short)");
    std::string line = text.substr(pos, nl - pos);
    pos = nl + 1;
    lines++;
    J j = J::parse(line, nullptr, false);
    if(j.is_discarded() || !j.is_object()) return fail(why, "refused: line " + std::to_string(lines) + " is not JSON");
    if(!head) {
      if(j.value("type", "") != "batch" || j.value("db", "") != db) return fail(why, "refused: not a batch for " + db);
      count = j.value("count", static_cast<uint64_t>(0));
      head = true;
      continue;
    }
    DbRecord r;
    try {
      r.seq = j.at("seq").get<uint64_t>();
      r.key = j.at("key").get<std::string>();
      r.body = j.at("body").get<std::string>();
      if(j.at("check").get<std::string>() != check_of(r.key, r.body)) return fail(why, "refused: seq " + std::to_string(r.seq) + " fails its check");
    } catch(...) {
      return fail(why, "refused: line " + std::to_string(lines) + " is not a record");
    }
    recs.push_back(std::move(r));
  }
  if(!head) return fail(why, "refused: an empty batch");
  if(recs.size() != count) return fail(why, "refused: the batch says " + std::to_string(count) + " records and holds " + std::to_string(recs.size()));
  return backup.apply(recs, why);
}

// ---------------- targets ----------------

static std::string target_db(const std::string &root, const std::string &db) { return (fs::path(root) / (db + ".oodb")).string(); }

bool DirTarget::status(const std::string &db, DbState &st, std::string *why) {
  if(!valid_db_name(db)) return fail(why, "bad database name");
  return RecordDb(target_db(root_, db)).state(st, why);
}

bool DirTarget::apply(const std::string &db, const std::string &batch, std::string *why) {
  if(!valid_db_name(db)) return fail(why, "bad database name");
  RecordDb b(target_db(root_, db));
  return apply_batch(b, db, batch, why);
}

std::string CmdTarget::describe() const {
  std::string s = "command";
  for(const std::string &a : argv_) s += " " + a;
  return s;
}

int run_command(const std::vector<std::string> &argv, const std::string &input, std::string &out, int timeout_sec, std::string *err) {
  out.clear();
  if(argv.empty()) return fail(err, "no command"), -1;
  int in[2], o[2];
  if(::pipe2(in, O_CLOEXEC) != 0) return fail(err, "pipe"), -1;
  if(::pipe2(o, O_CLOEXEC) != 0) {
    ::close(in[0]);
    ::close(in[1]);
    return fail(err, "pipe"), -1;
  }
  pid_t pid = ::fork();
  if(pid < 0) {
    for(int fd : {in[0], in[1], o[0], o[1]}) ::close(fd);
    return fail(err, "fork"), -1;
  }
  if(pid == 0) {
    ::setpgid(0, 0);
    ::dup2(in[0], 0);
    ::dup2(o[1], 1);
    std::vector<char *> a;
    for(const std::string &s : argv) a.push_back(const_cast<char *>(s.c_str()));
    a.push_back(nullptr);
    ::execvp(a[0], a.data());
    _exit(127);
  }
  ::close(in[0]);
  ::close(o[1]);
  auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(timeout_sec);
  size_t sent = 0;
  int wfd = in[1];
  ::fcntl(wfd, F_SETFL, O_NONBLOCK);
  if(input.empty()) {
    ::close(wfd);
    wfd = -1;
  }
  struct sigaction ign {}, old{};
  ign.sa_handler = SIG_IGN;
  ::sigaction(SIGPIPE, &ign, &old);
  bool timed_out = false;
  int rfd = o[0];
  while(rfd >= 0 || wfd >= 0) {
    int left = static_cast<int>(std::chrono::duration_cast<std::chrono::milliseconds>(deadline - std::chrono::steady_clock::now()).count());
    if(left <= 0) {
      timed_out = true;
      break;
    }
    struct pollfd p[2];
    int n = 0, ri = -1, wi = -1;
    if(rfd >= 0) {
      p[n] = {rfd, POLLIN, 0};
      ri = n++;
    }
    if(wfd >= 0) {
      p[n] = {wfd, POLLOUT, 0};
      wi = n++;
    }
    if(::poll(p, n, left) < 0) {
      if(errno == EINTR) continue;
      break;
    }
    if(ri >= 0 && (p[ri].revents & (POLLIN | POLLHUP | POLLERR))) {
      char buf[65536];
      ssize_t k = ::read(rfd, buf, sizeof buf);
      if(k > 0) out.append(buf, static_cast<size_t>(k));
      else if(k == 0 || errno != EINTR) {
        ::close(rfd);
        rfd = -1;
      }
    }
    if(wi >= 0 && (p[wi].revents & (POLLOUT | POLLERR | POLLHUP))) {
      ssize_t k = ::write(wfd, input.data() + sent, input.size() - sent);
      if(k > 0) sent += static_cast<size_t>(k);
      if(k < 0 && errno != EAGAIN && errno != EINTR) sent = input.size();   // the far side went away
      if(sent >= input.size()) {
        ::close(wfd);
        wfd = -1;
      }
    }
  }
  if(wfd >= 0) ::close(wfd);
  if(rfd >= 0) ::close(rfd);
  ::sigaction(SIGPIPE, &old, nullptr);
  if(timed_out) ::kill(-pid, SIGKILL);
  int status = 0;
  while(::waitpid(pid, &status, 0) < 0 && errno == EINTR) {
  }
  if(timed_out) return fail(err, "timed out after " + std::to_string(timeout_sec) + " s"), -2;
  return WIFEXITED(status) ? WEXITSTATUS(status) : -1;
}

bool CmdTarget::status(const std::string &db, DbState &st, std::string *why) {
  if(!valid_db_name(db)) return fail(why, "bad database name");
  std::vector<std::string> a = argv_;
  a.insert(a.end(), {"status", "--db", db});
  std::string out, err;
  int rc = run_command(a, "", out, timeout_, &err);
  J j = J::parse(out, nullptr, false);
  if(rc != 0 || j.is_discarded()) {
    std::string w = !err.empty() ? err : "exit " + std::to_string(rc);
    if(!j.is_discarded() && j.is_object() && j.contains("error")) w += ": " + j["error"].get<std::string>();
    return fail(why, "the backup's status did not answer (" + w + ")");
  }
  if(j.contains("error") && j["error"].is_string() && !j["error"].get<std::string>().empty())
    return fail(why, "the backup says: " + j["error"].get<std::string>());
  if(!state_from_json(j, st)) return fail(why, "the backup's status is not a state");
  return true;
}

bool CmdTarget::apply(const std::string &db, const std::string &batch, std::string *why) {
  if(!valid_db_name(db)) return fail(why, "bad database name");
  std::vector<std::string> a = argv_;
  a.insert(a.end(), {"apply", "--db", db});
  std::string out, err;
  int rc = run_command(a, batch, out, timeout_, &err);
  J j = J::parse(out, nullptr, false);
  if(rc == 0 && !j.is_discarded() && j.value("ok", false)) return true;
  std::string w = !j.is_discarded() && j.is_object() ? j.value("error", "") : "";
  if(w.empty()) w = !err.empty() ? err : "exit " + std::to_string(rc);
  return fail(why, w);
}

// ---------------- send, match, promote ----------------

J SendResult::to_json() const {
  return J{{"db", db},           {"ok", ok},           {"error", error},       {"primary_last_seq", primary_last},
           {"backup_before", backup_before}, {"backup_after", backup_after}, {"sent", sent}};
}

SendResult repl_send(const RecordDb &primary, ReplTarget &target, size_t batch) {
  SendResult r;
  r.db = primary.name();
  DbState ps;
  if(!primary.state(ps, &r.error)) return r;
  if(!ps.exists) {
    r.error = "no database at " + primary.dir();
    return r;
  }
  if(ps.role != "primary") {
    r.error = "refused: " + primary.dir() + " is a backup copy (only a primary sends)";
    return r;
  }
  r.primary_last = ps.last_seq;
  DbState bs;
  if(!target.status(r.db, bs, &r.error)) return r;
  if(bs.exists && bs.role != "backup") {
    r.error = "refused: the far copy is a primary (two primaries: check the failover before anything else)";
    return r;
  }
  r.backup_before = r.backup_after = bs.last_seq;
  if(bs.last_seq > ps.last_seq) {
    r.error = "refused: the backup is ahead (seq " + std::to_string(bs.last_seq) + " vs " + std::to_string(ps.last_seq) + "): another history";
    return r;
  }
  // the same history: the primary's key at the backup's last seq must be the backup's last key
  if(bs.last_seq) {
    std::vector<DbRecord> one;
    if(!primary.read_after(bs.last_seq - 1, 1, one, &r.error)) return r;
    if(one.empty() || one[0].key != bs.last_key) {
      r.error = "refused: the backup's seq " + std::to_string(bs.last_seq) + " holds another record (another history: resend in full)";
      return r;
    }
  }
  uint64_t at = bs.last_seq;
  while(at < ps.last_seq) {
    std::vector<DbRecord> recs;
    if(!primary.read_after(at, batch ? batch : 500, recs, &r.error)) return r;
    if(recs.empty()) break;
    std::string text;
    if(!make_batch(r.db, ps.last_seq, recs, text, &r.error)) return r;
    if(!target.apply(r.db, text, &r.error)) return r;
    at = recs.back().seq;
    r.sent += recs.size();
    r.backup_after = at;
  }
  r.ok = true;
  return r;
}

MatchResult repl_match(const std::string &db, const DbState &p, const DbState &b, const std::string &key_at_backup_last, uint64_t max_lag) {
  MatchResult m;
  auto both = [&]() {
    return " (primary " + std::to_string(p.count) + " records, last seq " + std::to_string(p.last_seq) + "; backup " +
           std::to_string(b.count) + ", last seq " + std::to_string(b.last_seq) + ")";
  };
  if(!p.exists) {
    m.line = "FAIL " + db + ": no primary database";
    return m;
  }
  if(p.role != "primary" || (b.exists && b.role != "backup")) {
    m.line = "FAIL " + db + ": roles are primary=" + p.role + " backup=" + (b.exists ? b.role : "none") + both();
    return m;
  }
  if(p.journal_pending || b.journal_pending) {
    m.level = 1;
    m.line = "WARN " + db + ": a journal is pending on " + (p.journal_pending ? "the primary" : "the backup") + both();
    return m;
  }
  if(b.count == p.count && b.last_seq == p.last_seq && b.last_key == p.last_key) {
    m.level = 0;
    m.line = "OK   " + db + ": " + std::to_string(p.count) + " records, last seq " + std::to_string(p.last_seq) + " on both";
    return m;
  }
  if(b.last_seq > p.last_seq || (b.last_seq == p.last_seq && b.last_key != p.last_key)) {
    m.line = "FAIL " + db + ": the backup differs from the primary" + both();
    return m;
  }
  if(b.last_seq && !key_at_backup_last.empty() && key_at_backup_last != b.last_key) {
    m.line = "FAIL " + db + ": the backup holds another history at seq " + std::to_string(b.last_seq) + both();
    return m;
  }
  uint64_t lag = p.last_seq - b.last_seq;
  m.level = lag <= max_lag ? 1 : 2;
  m.line = std::string(m.level == 1 ? "WARN " : "FAIL ") + db + ": the backup is " + std::to_string(lag) + " records behind" + both();
  return m;
}

bool repl_promote(RecordDb &db, const std::string &backup_dir, bool apply, std::string &report) {
  report.clear();
  DbState st;
  std::string why;
  if(!db.state(st, &why)) {
    report = "FAIL " + db.name() + ": " + why;
    return false;
  }
  if(!st.exists) {
    report = "skip " + db.name() + ": no database";
    return true;
  }
  if(st.role == "primary") {
    report = "skip " + db.name() + ": already primary";
    return true;
  }
  std::string dest = (fs::path(backup_dir) / fs::path(db.dir()).filename()).string();
  if(!apply) {
    report = "WOULD " + db.name() + ": copy to " + dest + ", then role primary (" + std::to_string(st.count) + " records, last seq " +
             std::to_string(st.last_seq) + ")";
    return true;
  }
  if(!db.backup_to(dest, &why)) {
    report = "FAIL " + db.name() + ": the backup copy first failed, nothing changed: " + why;
    return false;
  }
  if(!RecordDb(dest).check().ok) {
    report = "FAIL " + db.name() + ": the backup copy " + dest + " does not check ok, nothing changed";
    return false;
  }
  if(!db.set_role("primary", &why)) {
    report = "FAIL " + db.name() + ": " + why + " (the copy is in " + dest + ")";
    return false;
  }
  report = "DONE " + db.name() + ": copied to " + dest + ", now primary (" + std::to_string(st.count) + " records, last seq " +
           std::to_string(st.last_seq) + ")";
  return true;
}

}  // namespace osa
