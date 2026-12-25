// SPDX-License-Identifier: GPL-3.0-or-later
// A tiny self-contained test runner (as in ooa_prod: no framework to install). Each test file:
//   TEST(name) { CHECK(expr); CHECK_EQ(a, b); }      and ends with   TEST_MAIN()
#ifndef OSA_TEST_MAIN_H
#define OSA_TEST_MAIN_H

#include <unistd.h>

#include <filesystem>
#include <functional>
#include <iostream>
#include <sstream>
#include <string>
#include <vector>

namespace osa_test {

struct Case {
  const char *name;
  std::function<void()> fn;
};
inline std::vector<Case> &cases() {
  static std::vector<Case> c;
  return c;
}
inline int &failures() {
  static int f = 0;
  return f;
}
struct Reg {
  Reg(const char *n, std::function<void()> f) { cases().push_back({n, std::move(f)}); }
};
inline int run_all() {
  int bad_cases = 0;
  for(auto &c : cases()) {
    int before = failures();
    c.fn();
    bool ok = failures() == before;
    if(!ok) bad_cases++;
    std::cout << (ok ? "PASS " : "FAIL ") << c.name << "\n";
  }
  std::cout << cases().size() - bad_cases << "/" << cases().size() << " passed\n";
  return bad_cases ? 1 : 0;
}
// A fresh scratch folder for one test
inline std::string scratch(const std::string &name) {
  auto p = std::filesystem::temp_directory_path() / ("osa_test_" + name + "_" + std::to_string(::getpid()));
  std::filesystem::remove_all(p);
  std::filesystem::create_directories(p);
  return p.string();
}

}  // namespace osa_test

#define TEST_CAT2(a, b) a##b
#define TEST_CAT(a, b) TEST_CAT2(a, b)
#define TEST(name)                                                                     \
  static void name();                                                                  \
  static osa_test::Reg TEST_CAT(reg_, name)(#name, name);                             \
  static void name()
#define CHECK(e)                                                                       \
  do {                                                                                 \
    if(!(e)) {                                                                         \
      osa_test::failures()++;                                                         \
      std::cout << __FILE__ << ":" << __LINE__ << ": CHECK(" #e ") failed\n";          \
    }                                                                                  \
  } while(0)
#define CHECK_EQ(a, b)                                                                 \
  do {                                                                                 \
    auto va = (a);                                                                     \
    auto vb = (b);                                                                     \
    if(!(va == vb)) {                                                                  \
      osa_test::failures()++;                                                         \
      std::ostringstream os;                                                           \
      os << va << " != " << vb;                                                        \
      std::cout << __FILE__ << ":" << __LINE__ << ": CHECK_EQ(" #a ", " #b ") " << os.str() << "\n"; \
    }                                                                                  \
  } while(0)
#define TEST_MAIN() \
  int main() { return osa_test::run_all(); }

#include <unistd.h>

#endif
