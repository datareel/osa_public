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

// ----------------------------------------------------------- //
// osa_platform.h: the operating system pieces of the OSA realtime
// object database (osa_ingest, its backends and readers), so the
// rest is portable C++17 that builds on Linux (RHEL 9 / 10) and
// Windows (MSVC):
//
//   MappedFile    a shared, fixed-size file mapping (commit.bin,
//                 news_gate.bin): mmap / CreateFileMapping + MapViewOfFile
//   FileSyncer    make a file's written data durable: fdatasync /
//                 FlushFileBuffers
//   ProcessLock   one writer: flock / LockFileEx (both released when the
//                 process ends, however it ends)
//   DirWatch      wake when files change in some folders: inotify /
//                 FindFirstChangeNotification
//   durable_replace  write-then-rename that survives a crash: fsync +
//                 rename + fsync of the folder / MoveFileEx WRITE_THROUGH
//   file_id, pid, sleep_ms, eastern time (TZ America/New_York;
//                 EST5EDT on Windows, which has no IANA zones in the CRT)
// ----------------------------------------------------------- //
#ifndef OSA_PLATFORM_H
#define OSA_PLATFORM_H

#include <cstdint>
#include <cstdlib>
#include <ctime>
#include <string>
#include <vector>

#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <process.h>
#else
#include <sys/file.h>
#include <sys/inotify.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <fcntl.h>
#include <poll.h>
#include <unistd.h>
#endif

namespace osaplat {

inline void sleep_ms(int ms) {
#ifdef _WIN32
  Sleep((DWORD)ms);
#else
  usleep((useconds_t)ms * 1000);
#endif
}

inline int pid() {
#ifdef _WIN32
  return (int)GetCurrentProcessId();
#else
  return (int)getpid();
#endif
}

inline std::string host_name() {
#ifdef _WIN32
  char buf[MAX_COMPUTERNAME_LENGTH + 1] = {0};
  DWORD n = sizeof(buf);
  return GetComputerNameA(buf, &n) ? std::string(buf) : std::string();
#else
  char buf[256] = {0};
  return gethostname(buf, sizeof(buf) - 1) == 0 ? std::string(buf) : std::string();
#endif
}

inline std::string home() {
  const char *h = getenv("HOME");
#ifdef _WIN32
  if(!h) h = getenv("USERPROFILE");
#endif
  return h ? h : ".";
}

// US Eastern for local time (the OSA day), unless TZ is set already
inline void set_eastern_tz() {
#ifdef _WIN32
  if(!getenv("TZ")) _putenv_s("TZ", "EST5EDT");
  _tzset();
#else
  if(!getenv("TZ")) setenv("TZ", "America/New_York", 1);
  tzset();
#endif
}

inline bool local_tm(time_t t, struct tm &out) {
#ifdef _WIN32
  return localtime_s(&out, &t) == 0;
#else
  return localtime_r(&t, &out) != nullptr;
#endif
}

inline time_t utc_mktime(struct tm *t) {       // timegm
#ifdef _WIN32
  return _mkgmtime(t);
#else
  return timegm(t);
#endif
}

// A file's last write time, UTC microseconds since the epoch; -1 when unreadable
inline int64_t file_mtime_us(const std::string &path) {
#ifdef _WIN32
  WIN32_FILE_ATTRIBUTE_DATA fa;
  if(!GetFileAttributesExA(path.c_str(), GetFileExInfoStandard, &fa)) return -1;
  uint64_t t = ((uint64_t)fa.ftLastWriteTime.dwHighDateTime << 32) | fa.ftLastWriteTime.dwLowDateTime;   // 100 ns
  return (int64_t)(t / 10) - 11644473600LL * 1000000;                                                    // from 1601
#else
  struct stat st;
  if(stat(path.c_str(), &st) != 0) return -1;
  return (int64_t)st.st_mtim.tv_sec * 1000000 + st.st_mtim.tv_nsec / 1000;
#endif
}

// A file's identity (it changes when the file is replaced): the inode / the NTFS file index; 0 when unreadable
inline uint64_t file_id(const std::string &path) {
#ifdef _WIN32
  HANDLE h = CreateFileA(path.c_str(), 0, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, nullptr,
                         OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
  if(h == INVALID_HANDLE_VALUE) return 0;
  BY_HANDLE_FILE_INFORMATION fi;
  uint64_t id = GetFileInformationByHandle(h, &fi) ? (((uint64_t)fi.nFileIndexHigh << 32) | fi.nFileIndexLow) : 0;
  CloseHandle(h);
  return id;
#else
  struct stat st;
  return stat(path.c_str(), &st) == 0 ? (uint64_t)st.st_ino : 0;
#endif
}

// 11/13/2026 (gxrepl F7 staged fill): a gxrepl copy swaps a newer commit of a database folder in as NEW files
// (renames: its old commit block made odd first, the data files, the new commit block last). A reader of a copy
// notes its files' ids before it opens them and checks them after (changed: it opened across a swap, open again),
// and when its commit block stays odd checks whether that commit block is still the folder's (replaced: open
// again). osadb::DayReader and the news, learn, forecast and bar stores share it.
struct FileIds {
  std::vector<std::string> paths;
  std::vector<uint64_t> ids;
  void note(const std::vector<std::string> &p) {
    paths = p;
    ids.clear();
    for(auto &x : paths) ids.push_back(file_id(x));
  }
  // a noted file replaced (or gone) since note()
  bool changed() const {
    for(size_t i = 0; i < paths.size(); i++) if(file_id(paths[i]) != ids[i]) return true;
    return false;
  }
  bool empty() const { return paths.empty(); }
};

// A shared, fixed-size mapping of a file (created and sized when writable)
class MappedFile {
public:
  ~MappedFile() { close(); }
  void *open(const std::string &path, size_t size, bool write) {
    close();
    size_ = size;
#ifdef _WIN32
    file_ = CreateFileA(path.c_str(), write ? (GENERIC_READ | GENERIC_WRITE) : GENERIC_READ,
                        FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, nullptr,
                        write ? OPEN_ALWAYS : OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if(file_ == INVALID_HANDLE_VALUE) { file_ = nullptr; return nullptr; }
    LARGE_INTEGER have;
    if(!GetFileSizeEx(file_, &have) || (!write && (uint64_t)have.QuadPart < size)) { close(); return nullptr; }
    map_ = CreateFileMappingA(file_, nullptr, write ? PAGE_READWRITE : PAGE_READONLY,
                              (DWORD)((uint64_t)size >> 32), (DWORD)(size & 0xFFFFFFFF), nullptr);   // sizes the file
    if(!map_) { close(); return nullptr; }
    view_ = MapViewOfFile(map_, write ? (FILE_MAP_READ | FILE_MAP_WRITE) : FILE_MAP_READ, 0, 0, size);
    if(!view_) { close(); return nullptr; }
#else
    fd_ = ::open(path.c_str(), write ? (O_RDWR | O_CREAT) : O_RDONLY, 0644);
    if(fd_ < 0) return nullptr;
    struct stat st;
    if(fstat(fd_, &st) != 0) { close(); return nullptr; }
    if((size_t)st.st_size < size && (!write || ftruncate(fd_, (off_t)size) != 0)) { close(); return nullptr; }
    void *p = mmap(nullptr, size, write ? (PROT_READ | PROT_WRITE) : PROT_READ, MAP_SHARED, fd_, 0);
    if(p == MAP_FAILED) { close(); return nullptr; }
    view_ = p;
#endif
    return view_;
  }
  void *data() const { return view_; }
  // the first `bytes` to the file (sync: and to the disk before returning)
  void flush(size_t bytes, bool sync) {
    if(!view_) return;
#ifdef _WIN32
    FlushViewOfFile(view_, bytes);
    if(sync && file_) FlushFileBuffers(file_);
#else
    msync(view_, bytes, sync ? MS_SYNC : MS_ASYNC);
#endif
  }
  void close() {
#ifdef _WIN32
    if(view_) { UnmapViewOfFile(view_); view_ = nullptr; }
    if(map_) { CloseHandle(map_); map_ = nullptr; }
    if(file_) { CloseHandle(file_); file_ = nullptr; }
#else
    if(view_) { munmap(view_, size_); view_ = nullptr; }
    if(fd_ >= 0) { ::close(fd_); fd_ = -1; }
#endif
  }
private:
  void *view_ = nullptr;
  size_t size_ = 0;
#ifdef _WIN32
  HANDLE file_ = nullptr, map_ = nullptr;
#else
  int fd_ = -1;
#endif
};

// Durability of what another handle (stdio, DataReel) wrote to a file: fdatasync / FlushFileBuffers
class FileSyncer {
public:
  ~FileSyncer() { close(); }
  bool open(const std::string &path) {
    close();
#ifdef _WIN32
    h_ = CreateFileA(path.c_str(), GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, nullptr,
                     OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if(h_ == INVALID_HANDLE_VALUE) { h_ = nullptr; return false; }
    return true;
#else
    fd_ = ::open(path.c_str(), O_RDONLY);
    return fd_ >= 0;
#endif
  }
  void sync() {
#ifdef _WIN32
    if(h_) FlushFileBuffers(h_);
#else
    if(fd_ >= 0) fdatasync(fd_);
#endif
  }
  void close() {
#ifdef _WIN32
    if(h_) { CloseHandle(h_); h_ = nullptr; }
#else
    if(fd_ >= 0) { ::close(fd_); fd_ = -1; }
#endif
  }
private:
#ifdef _WIN32
  HANDLE h_ = nullptr;
#else
  int fd_ = -1;
#endif
};

// One holder at a time; released when the process ends (a crash too)
class ProcessLock {
public:
  ~ProcessLock() { release(); }
  bool try_lock(const std::string &path) {
#ifdef _WIN32
    h_ = CreateFileA(path.c_str(), GENERIC_READ | GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE, nullptr,
                     OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
    if(h_ == INVALID_HANDLE_VALUE) { h_ = nullptr; return false; }
    OVERLAPPED ov = {};
    if(!LockFileEx(h_, LOCKFILE_EXCLUSIVE_LOCK | LOCKFILE_FAIL_IMMEDIATELY, 0, 1, 0, &ov)) { release(); return false; }
    return true;
#else
    fd_ = ::open(path.c_str(), O_RDWR | O_CREAT, 0644);
    if(fd_ < 0 || flock(fd_, LOCK_EX | LOCK_NB) != 0) { release(); return false; }
    return true;
#endif
  }
  void release() {
#ifdef _WIN32
    if(h_) { CloseHandle(h_); h_ = nullptr; }
#else
    if(fd_ >= 0) { ::close(fd_); fd_ = -1; }
#endif
  }
private:
#ifdef _WIN32
  HANDLE h_ = nullptr;
#else
  int fd_ = -1;
#endif
};

// A file written to `tmp` replaces `dst` so that after a crash one of the two whole versions is there
inline bool durable_replace(const std::string &tmp, const std::string &dst, const std::string &folder) {
#ifdef _WIN32
  (void)folder;
  {
    FileSyncer s;
    if(s.open(tmp)) s.sync();
  }
  return MoveFileExA(tmp.c_str(), dst.c_str(), MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH) != 0;
#else
  int fd = ::open(tmp.c_str(), O_RDONLY);
  if(fd >= 0) { fsync(fd); ::close(fd); }
  if(rename(tmp.c_str(), dst.c_str()) != 0) return false;
  fd = ::open(folder.c_str(), O_RDONLY);
  if(fd >= 0) { fsync(fd); ::close(fd); }
  return true;
#endif
}

// Wakes when something changes in the watched folders (or after the timeout)
class DirWatch {
public:
  ~DirWatch() {
#ifdef _WIN32
    for(HANDLE h : handles_) FindCloseChangeNotification(h);
#else
    if(fd_ >= 0) ::close(fd_);
#endif
  }
  bool add(const std::string &dir) {
    for(auto &d : dirs_) if(d == dir) return true;
#ifdef _WIN32
    HANDLE h = FindFirstChangeNotificationA(dir.c_str(), FALSE, FILE_NOTIFY_CHANGE_SIZE | FILE_NOTIFY_CHANGE_LAST_WRITE |
                                                                 FILE_NOTIFY_CHANGE_FILE_NAME | FILE_NOTIFY_CHANGE_DIR_NAME);
    if(h == INVALID_HANDLE_VALUE) return false;
    handles_.push_back(h);
#else
    if(fd_ < 0) fd_ = inotify_init1(IN_NONBLOCK | IN_CLOEXEC);
    if(fd_ < 0 || inotify_add_watch(fd_, dir.c_str(), IN_MODIFY | IN_CREATE | IN_MOVED_TO) < 0) return false;
#endif
    dirs_.push_back(dir);
    return true;
  }
  bool watching(const std::string &dir) const {
    for(auto &d : dirs_) if(d == dir) return true;
    return false;
  }
  // true when a change woke it
  bool wait(int timeout_ms) {
#ifdef _WIN32
    if(handles_.empty()) { Sleep((DWORD)timeout_ms); return false; }
    DWORD r = WaitForMultipleObjects((DWORD)handles_.size(), handles_.data(), FALSE, (DWORD)timeout_ms);
    if(r >= WAIT_OBJECT_0 && r < WAIT_OBJECT_0 + handles_.size()) {
      for(HANDLE h : handles_) FindNextChangeNotification(h);   // re-arm (a change seen once is enough)
      return true;
    }
    return false;
#else
    if(fd_ < 0) { usleep((useconds_t)timeout_ms * 1000); return false; }
    struct pollfd pfd = {fd_, POLLIN, 0};
    if(poll(&pfd, 1, timeout_ms) <= 0) return false;
    char buf[8192];
    while(read(fd_, buf, sizeof(buf)) > 0) {}
    return true;
#endif
  }
private:
  std::vector<std::string> dirs_;
#ifdef _WIN32
  std::vector<HANDLE> handles_;
#else
  int fd_ = -1;
#endif
};

} // namespace osaplat

#endif
