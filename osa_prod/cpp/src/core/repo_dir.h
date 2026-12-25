// SPDX-License-Identifier: GPL-3.0-or-later
// The checkout a program reads its cores/, etc/ and automate/ from (CHANGELOG A212).
// Order: $OSA_REPO, then the checkout the program file sits in (<repo>/osa_prod/cpp/bin/<program>, found through
// /proc/self/exe, so a binary copied into the live checkout by automate/osa_install.sh reads the live checkout,
// never the checkout it was built in), then the build-time path (OSA_BUILD_REPO_DIR, a program run from elsewhere).
// `osa repo-dir` and `osa_services repo-dir` print the answer; the release gate and the install check it.
#pragma once
#include <unistd.h>
#include <cstdlib>
#include <filesystem>
#include <string>
#include <system_error>

namespace osa {

// the checkout above <repo>/osa_prod/cpp/bin/<program> when the running program is there and <repo>/etc exists, else ""
static inline std::string repo_dir_of_program() {
  char buf[4096];
  ssize_t n = ::readlink("/proc/self/exe", buf, sizeof buf - 1);
  if(n <= 0) return "";
  buf[n] = 0;
  std::filesystem::path p(buf);
  std::filesystem::path bin = p.parent_path(), cpp = bin.parent_path(), engine = cpp.parent_path(), repo = engine.parent_path();
  if(bin.filename() != "bin" || cpp.filename() != "cpp" || engine.filename() != "osa_prod" || repo.empty()) return "";
  std::error_code ec;
  if(!std::filesystem::is_directory(repo / "etc", ec)) return "";
  return repo.string();
}

// where the answer came from: "env", "program" or "build"
static inline std::string repo_dir(std::string *from = nullptr) {
  const char *r = std::getenv("OSA_REPO");
  if(r && *r) { if(from) *from = "env"; return r; }
  std::string p = repo_dir_of_program();
  if(!p.empty()) { if(from) *from = "program"; return p; }
  if(from) *from = "build";
#ifdef OSA_BUILD_REPO_DIR
  return OSA_BUILD_REPO_DIR;
#else
  return "";
#endif
}

}  // namespace osa
