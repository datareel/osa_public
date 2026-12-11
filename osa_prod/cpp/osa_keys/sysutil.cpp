// ----------------------------------------------------------- //
// C++ Source File
// C++ Compiler Used: GNU
// Produced By: DataReel Software Development Team
// File Creation Date: 12/10/2026
// Date Last Modified: 12/10/2026
// Copyright (c) 2001-2026 DataReel Software Development
// ----------------------------------------------------------- //
/*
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
// The POSIX layer of the key store (sysutil.h)
// ----------------------------------------------------------- //
#include "sysutil.h"

#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <sys/stat.h>
#include <sys/vfs.h>
#include <sys/wait.h>
#include <termios.h>
#include <unistd.h>

#include <algorithm>
#include <cerrno>
#include <chrono>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <iostream>

namespace fs = std::filesystem;

namespace osa {
namespace sys {

std::string env(const char *name) {
  const char *v = std::getenv(name);
  return v ? v : "";
}

std::string home_dir() { return env("HOME"); }

std::string path_join(const std::string &a, const std::string &b) {
  if(a.empty()) return b;
  return a.back() == '/' ? a + b : a + "/" + b;
}

long process_id() { return static_cast<long>(::getpid()); }

bool stdin_is_terminal() { return ::isatty(STDIN_FILENO) != 0; }

bool make_private_dir(const std::string &dir, std::string *error) {
  std::error_code ec;
  fs::create_directories(dir, ec);
  if(ec) {
    if(error) *error = "cannot create " + dir + ": " + ec.message();
    return false;
  }
  fs::permissions(dir, fs::perms::owner_all, fs::perm_options::replace, ec);
  if(ec) {
    if(error) *error = "cannot set the mode of " + dir + ": " + ec.message();
    return false;
  }
  return true;
}

bool runtime_dir(const std::string &sub, std::string &dir, std::string *error) {
  dir.clear();
  std::string base = env("OSA_RUNTIME_DIR");
  if(base.empty()) base = "/dev/shm/osa-" + std::to_string(static_cast<long>(::getuid()));
  struct statfs sf;
  std::string parent = fs::path(base).parent_path().string();
  if(::statfs(parent.empty() ? "/" : parent.c_str(), &sf) != 0 || sf.f_type != 0x01021994) {   // TMPFS_MAGIC
    if(error) *error = parent + " is not a tmpfs (memory): refusing to write a session token there";
    return false;
  }
  if(::mkdir(base.c_str(), 0700) != 0 && errno != EEXIST) {
    if(error) *error = "cannot create " + base + ": " + std::strerror(errno);
    return false;
  }
  struct stat st;
  if(::lstat(base.c_str(), &st) != 0 || !S_ISDIR(st.st_mode) || st.st_uid != ::getuid() || (st.st_mode & 0777) != 0700) {
    if(error) *error = base + " must be a folder owned by you with mode 700";
    return false;
  }
  dir = base;
  if(!sub.empty()) {
    std::string d = path_join(base, sub);
    if(!make_private_dir(d, error)) {
      dir.clear();
      return false;
    }
    // every level below the base is 700 too
    for(fs::path p = fs::path(d); p.string().size() > base.size(); p = p.parent_path()) ::chmod(p.c_str(), 0700);
    dir = d;
  }
  return true;
}

bool wipe_file(const std::string &path) {
  struct stat st;
  if(::lstat(path.c_str(), &st) != 0) return errno == ENOENT;
  if(S_ISREG(st.st_mode) && st.st_size > 0) {
    int fd = ::open(path.c_str(), O_WRONLY | O_CLOEXEC | O_NOFOLLOW);
    if(fd >= 0) {
      std::string zeros(static_cast<size_t>(st.st_size), '\0');
      ssize_t w = ::write(fd, zeros.data(), zeros.size());
      (void)w;
      ::fsync(fd);
      ::close(fd);
    }
  }
  return ::unlink(path.c_str()) == 0 || errno == ENOENT;
}

bool write_private_file(const std::string &path, const std::string &data, std::string *error) {
  const std::string tmp = path + ".tmp";
  std::error_code ec;
  fs::remove(tmp, ec);
  int fd = ::open(tmp.c_str(), O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0600);
  if(fd < 0) {
    if(error) *error = "cannot create " + tmp + ": " + std::strerror(errno);
    return false;
  }
  std::size_t off = 0;
  bool ok = true;
  while(off < data.size()) {
    ssize_t n = ::write(fd, data.data() + off, data.size() - off);
    if(n < 0 && errno == EINTR) continue;
    if(n <= 0) {
      ok = false;
      break;
    }
    off += static_cast<std::size_t>(n);
  }
  if(ok && ::fsync(fd) != 0) ok = false;
  ::close(fd);
  if(ok && ::rename(tmp.c_str(), path.c_str()) != 0) ok = false;
  if(!ok) {
    fs::remove(tmp, ec);
    if(error) *error = "cannot write " + path;
    return false;
  }
  return true;
}

bool others_can_access(const std::string &path) {
  struct stat st;
  if(::stat(path.c_str(), &st) != 0) return false;
  return (st.st_mode & 077) != 0;
}

std::string find_program(const std::string &name) {
  std::error_code ec;
  if(name.empty()) return "";
  if(name.find('/') != std::string::npos) return fs::is_regular_file(name, ec) ? name : std::string();
  std::string path = env("PATH");
  std::size_t p = 0;
  while(p <= path.size()) {
    std::size_t q = path.find(':', p);
    std::string dir = path.substr(p, q == std::string::npos ? std::string::npos : q - p);
    if(!dir.empty()) {
      std::string f = path_join(dir, name);
      if(fs::is_regular_file(f, ec) && ::access(f.c_str(), X_OK) == 0) return f;
    }
    if(q == std::string::npos) break;
    p = q + 1;
  }
  return "";
}

ProgramResult run_program(const std::vector<std::string> &argv, const std::string &input, int timeout_s) {
  ProgramResult r;
  if(argv.empty()) {
    r.error = "no program";
    return r;
  }
  int in[2], out[2], err[2];
  if(::pipe(in) != 0) {
    r.error = std::string("pipe: ") + std::strerror(errno);
    return r;
  }
  if(::pipe(out) != 0) {
    ::close(in[0]);
    ::close(in[1]);
    r.error = std::string("pipe: ") + std::strerror(errno);
    return r;
  }
  if(::pipe(err) != 0) {
    for(int fd : {in[0], in[1], out[0], out[1]}) ::close(fd);
    r.error = std::string("pipe: ") + std::strerror(errno);
    return r;
  }
  std::vector<char *> args;
  for(const std::string &a : argv) args.push_back(const_cast<char *>(a.c_str()));
  args.push_back(nullptr);
  pid_t pid = ::fork();
  if(pid < 0) {
    for(int fd : {in[0], in[1], out[0], out[1], err[0], err[1]}) ::close(fd);
    r.error = std::string("fork: ") + std::strerror(errno);
    return r;
  }
  if(pid == 0) {
    if(timeout_s > 0) ::setpgid(0, 0);   // its own group: the time limit stops its children too
    ::dup2(in[0], 0);
    ::dup2(out[1], 1);
    ::dup2(err[1], 2);
    for(int fd : {in[0], in[1], out[0], out[1], err[0], err[1]}) ::close(fd);
    ::execv(args[0], args.data());
    const char msg[] = "cannot run the program\n";
    ssize_t ignored = ::write(2, msg, sizeof(msg) - 1);
    (void)ignored;
    ::_exit(127);
  }
  ::close(in[0]);
  ::close(out[1]);
  ::close(err[1]);
  r.started = true;
  // Write the input and read both outputs together (a full pipe on either side must not stall the other)
  struct sigaction ign {}, old{};
  ign.sa_handler = SIG_IGN;
  ::sigaction(SIGPIPE, &ign, &old);
  std::size_t off = 0;
  int wfd = in[1];
  ::fcntl(wfd, F_SETFL, ::fcntl(wfd, F_GETFL) | O_NONBLOCK);
  if(input.empty()) {
    ::close(wfd);
    wfd = -1;
  }
  bool out_open = true, err_open = true;
  char buf[4096];
  const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(timeout_s > 0 ? timeout_s : 0);
  while(out_open || err_open || wfd >= 0) {
    int wait_ms = -1;
    if(timeout_s > 0 && !r.timed_out) {
      auto left = std::chrono::duration_cast<std::chrono::milliseconds>(deadline - std::chrono::steady_clock::now()).count();
      if(left <= 0) {
        r.timed_out = true;
        ::kill(-pid, SIGKILL);
        ::kill(pid, SIGKILL);
      } else {
        wait_ms = static_cast<int>(std::min<long long>(left, 1000));
      }
    }
    pollfd p[3];
    int n = 0, io = -1, ie = -1, iw = -1;
    if(out_open) {
      p[n] = {out[0], POLLIN, 0};
      io = n++;
    }
    if(err_open) {
      p[n] = {err[0], POLLIN, 0};
      ie = n++;
    }
    if(wfd >= 0) {
      p[n] = {wfd, POLLOUT, 0};
      iw = n++;
    }
    if(::poll(p, static_cast<nfds_t>(n), wait_ms) < 0) {
      if(errno == EINTR) continue;
      break;
    }
    if(io >= 0 && p[io].revents) {
      ssize_t k = ::read(out[0], buf, sizeof(buf));
      if(k > 0) r.out.append(buf, static_cast<std::size_t>(k));
      else out_open = false;
    }
    if(ie >= 0 && p[ie].revents) {
      ssize_t k = ::read(err[0], buf, sizeof(buf));
      if(k > 0) r.err.append(buf, static_cast<std::size_t>(k));
      else err_open = false;
    }
    if(iw >= 0 && p[iw].revents) {
      ssize_t k = (p[iw].revents & POLLOUT) ? ::write(wfd, input.data() + off, std::min<std::size_t>(input.size() - off, 65536)) : -1;
      if(k > 0) off += static_cast<std::size_t>(k);
      bool again = k < 0 && (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR) && (p[iw].revents & POLLOUT);
      if((k <= 0 && !again) || off >= input.size()) {
        ::close(wfd);
        wfd = -1;
      }
    }
  }
  std::memset(buf, 0, sizeof(buf));
  ::sigaction(SIGPIPE, &old, nullptr);
  ::close(out[0]);
  ::close(err[0]);
  int status = 0;
  while(::waitpid(pid, &status, 0) < 0 && errno == EINTR) {
  }
  r.exit_code = WIFEXITED(status) ? WEXITSTATUS(status) : 128 + (WIFSIGNALED(status) ? WTERMSIG(status) : 0);
  if(r.exit_code == 127 && r.err.find("cannot run the program") != std::string::npos) {
    r.started = false;
    r.error = "cannot run " + argv[0];
  }
  return r;
}

bool read_hidden(const std::string &prompt, std::string &out) {
  out.clear();
  if(!stdin_is_terminal()) return false;
  termios old{}, quiet{};
  if(::tcgetattr(STDIN_FILENO, &old) != 0) return false;
  quiet = old;
  quiet.c_lflag &= ~static_cast<tcflag_t>(ECHO);
  std::cerr << prompt << std::flush;
  ::tcsetattr(STDIN_FILENO, TCSAFLUSH, &quiet);
  bool ok = static_cast<bool>(std::getline(std::cin, out));
  ::tcsetattr(STDIN_FILENO, TCSAFLUSH, &old);
  std::cerr << "\n";
  return ok;
}

void wipe(std::string &s) {
  if(!s.empty()) {
    volatile char *p = &s[0];
    for(std::size_t i = 0; i < s.size(); i++) p[i] = 0;
  }
  s.clear();
}

}  // namespace sys
}  // namespace osa
