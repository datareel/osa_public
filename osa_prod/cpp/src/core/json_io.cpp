// SPDX-License-Identifier: GPL-3.0-or-later
#include "json_io.h"

#include <fcntl.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>

#include <cerrno>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <sstream>

namespace fs = std::filesystem;

namespace osa {

static bool fail(std::string *why, const std::string &w) {
  if(why) *why = w;
  return false;
}

bool read_text(const std::string &path, std::string &out) {
  std::ifstream f(path, std::ios::binary);
  if(!f) return false;
  std::ostringstream ss;
  ss << f.rdbuf();
  out = ss.str();
  return true;
}

bool read_json(const std::string &path, J &out, std::string *why) {
  std::string text;
  if(!read_text(path, text)) return fail(why, "cannot read " + path);
  J j = J::parse(text, nullptr, false);
  if(j.is_discarded()) return fail(why, path + " is not valid JSON");
  out = std::move(j);
  return true;
}

static bool write_all(int fd, const std::string &text) {
  size_t off = 0;
  while(off < text.size()) {
    ssize_t n = ::write(fd, text.data() + off, text.size() - off);
    if(n < 0) {
      if(errno == EINTR) continue;
      return false;
    }
    off += static_cast<size_t>(n);
  }
  return true;
}

bool atomic_write(const std::string &path, const std::string &text, std::string *why) {
  std::error_code ec;
  fs::path p(path);
  if(p.has_parent_path()) fs::create_directories(p.parent_path(), ec);
  std::string tmp = path + ".tmp." + std::to_string(::getpid());
  int fd = ::open(tmp.c_str(), O_CREAT | O_TRUNC | O_WRONLY | O_CLOEXEC, 0644);
  if(fd < 0) return fail(why, "cannot create " + tmp + ": " + std::strerror(errno));
  bool ok = write_all(fd, text) && ::fsync(fd) == 0;
  ::close(fd);
  if(!ok || ::rename(tmp.c_str(), path.c_str()) != 0) {
    ::unlink(tmp.c_str());
    return fail(why, "cannot write " + path + ": " + std::strerror(errno));
  }
  return true;
}

bool append_jsonl(const std::string &path, const J &record, std::string *why) {
  std::error_code ec;
  fs::path p(path);
  if(p.has_parent_path()) fs::create_directories(p.parent_path(), ec);
  int fd = ::open(path.c_str(), O_CREAT | O_APPEND | O_WRONLY | O_CLOEXEC, 0644);
  if(fd < 0) return fail(why, "cannot open " + path + ": " + std::strerror(errno));
  // A164: the line is built before the lock: dump() throws on a string that is not UTF-8, and a throw while the lock
  // is held left the fd open and locked (the next append to the file in this process then waited forever)
  std::string line;
  try {
    line = record.dump() + "\n";
  } catch(const std::exception &e) {
    ::close(fd);
    return fail(why, "cannot write a record to " + path + ": " + e.what());
  }
  ::flock(fd, LOCK_EX);
  bool ok = write_all(fd, line);
  ::flock(fd, LOCK_UN);
  ::close(fd);
  return ok ? true : fail(why, "cannot append to " + path);
}

std::vector<J> read_jsonl(const std::string &path, int *bad_lines) {
  // Read under a shared flock (writers append under an exclusive one, append_jsonl), the file opened only for this
  // call. A last line with no newline is a write still in progress or torn by a crash: skipped, not "bad".
  // (Lesson from OTT 12/14: a store read and written without a lock was damaged by concurrent writers.)
  std::vector<J> out;
  int bad = 0;
  std::string text;
  int fd = ::open(path.c_str(), O_RDONLY | O_CLOEXEC);
  if(fd >= 0) {
    ::flock(fd, LOCK_SH);
    char buf[65536];
    ssize_t n;
    while((n = ::read(fd, buf, sizeof buf)) > 0) text.append(buf, static_cast<size_t>(n));
    ::flock(fd, LOCK_UN);
    ::close(fd);
  }
  size_t pos = 0;
  while(pos < text.size()) {
    size_t nl = text.find('\n', pos);
    if(nl == std::string::npos) break;   // the unfinished last line
    std::string line = text.substr(pos, nl - pos);
    pos = nl + 1;
    if(line.empty()) continue;
    J j = J::parse(line, nullptr, false);
    if(j.is_discarded()) {
      bad++;
      continue;
    }
    out.push_back(std::move(j));
  }
  if(bad_lines) *bad_lines = bad;
  return out;
}

namespace {
// A164: closes (and so unlocks) the fd however the scope is left, an exception from the caller's function included
struct FdCloser {
  int fd;
  ~FdCloser() {
    if(fd >= 0) {
      ::flock(fd, LOCK_UN);
      ::close(fd);
    }
  }
};
}  // namespace

bool locked_read_append(const std::string &path, FileMark &mark,
                        const std::function<std::string(const std::string &, bool)> &decide, std::string *why) {
  std::error_code ec;
  fs::path p(path);
  if(p.has_parent_path()) fs::create_directories(p.parent_path(), ec);
  int fd = ::open(path.c_str(), O_CREAT | O_RDWR | O_APPEND | O_CLOEXEC, 0644);
  if(fd < 0) return fail(why, "cannot open " + path + ": " + std::strerror(errno));
  FdCloser closer{fd};
  ::flock(fd, LOCK_EX);
  struct stat st {};
  bool ok = ::fstat(fd, &st) == 0;
  bool reset = false;
  std::string tail;
  if(ok) {
    long long size = static_cast<long long>(st.st_size);
    if(mark.ino != static_cast<unsigned long long>(st.st_ino) || mark.off > size) {
      mark.off = 0;
      reset = true;
    }
    mark.ino = static_cast<unsigned long long>(st.st_ino);
    long long off = mark.off;
    char buf[65536];
    while(ok && off < size) {
      ssize_t n = ::pread(fd, buf, sizeof buf, off);
      if(n < 0 && errno == EINTR) continue;
      if(n <= 0) break;
      tail.append(buf, static_cast<size_t>(n));
      off += n;
    }
    bool torn = false;
    if(size > 0) {
      char last = 0;
      torn = ::pread(fd, &last, 1, size - 1) == 1 && last != '\n';
    }
    std::string add = decide(tail, reset);
    if(!add.empty()) {
      if(torn) add.insert(add.begin(), '\n');
      ok = write_all(fd, add) && ::fsync(fd) == 0;
    }
    if(ok && ::fstat(fd, &st) == 0) mark.off = static_cast<long long>(st.st_size);
  }
  int err = errno;
  return ok ? true : fail(why, "cannot append to " + path + ": " + std::strerror(err));
}

bool with_lock(const std::string &path, const std::function<void()> &fn, std::string *why) {
  std::error_code ec;
  fs::path p(path);
  if(p.has_parent_path()) fs::create_directories(p.parent_path(), ec);
  std::string lp = path + ".lock";
  int fd = ::open(lp.c_str(), O_CREAT | O_RDWR | O_CLOEXEC, 0644);
  if(fd < 0) return fail(why, "cannot open " + lp + ": " + std::strerror(errno));
  FdCloser closer{fd};
  ::flock(fd, LOCK_EX);
  fn();   // a throw unlocks and closes (FdCloser), then goes on to the caller
  return true;
}

std::string data_root() {
  const char *v = std::getenv("OSA_PROD_DATA");
  return v ? std::string(v) : std::string();
}

}  // namespace osa
