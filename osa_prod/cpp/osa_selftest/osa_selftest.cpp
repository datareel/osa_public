// ----------------------------------------------------------- //
// C++ Source Code File
// C++ Compiler Used: GNU
// Produced By: DataReel Software Development Team
// File Creation Date: 11/17/2026
// Date Last Modified: 11/17/2026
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
// osa_selftest: checks that the vendored DataReel 7.5 works on this node, before any osa_prod program runs.
//
//   osa_selftest [scratch_dir]      (default: a new folder under $TMPDIR or /tmp, removed at the end)
//
// 1. gxDatabase: create a file, allocate and write a record, close, reopen read only, read it back.
// 2. gxBtree: insert 1,000 keys, find every one, walk them in order.
// 3. gxVectorIndex: 500 vectors of 16 floats; Exact() returns a stored vector as its own nearest neighbor, and
//    Search() (the graph) agrees with Exact() on the top result.
// Prints one line per check; exit 0 when all pass, 1 otherwise.
// ----------------------------------------------------------- //

#include "gxdlcode.h"

#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <iostream>
#include <random>
#include <string>
#include <vector>

#include "gxbtree.h"
#include "gxdbase.h"
#include "gxvindex.h"

namespace fs = std::filesystem;

static int failures = 0;
static void check(bool ok, const std::string &what) {
  std::cout << (ok ? "ok   " : "FAIL ") << what << "\n";
  if(!ok) failures++;
}

// A fixed 16-byte name key for the B-tree check
const BtreeNodeOrder_t KeyOrder = 16;
const int KeyNameSize = 16;
class NameKey : public DatabaseKeyB {
public:
  NameKey() : DatabaseKeyB((char *)name) { memset(name, 0, sizeof(name)); }
  explicit NameKey(const char *s) : DatabaseKeyB((char *)name) { set(s); }
  void set(const char *s) {
    memset(name, 0, sizeof(name));
    strncpy(name, s, KeyNameSize - 1);
  }
  size_t KeySize() { return sizeof(name); }
  int operator==(const DatabaseKeyB &key) const {
    return strncmp(name, ((const NameKey &)key).name, KeyNameSize) == 0;
  }
  int operator>(const DatabaseKeyB &key) const {
    return strncmp(name, ((const NameKey &)key).name, KeyNameSize) > 0;
  }
  int CompareKey(const DatabaseKeyB &key) const {
    return strncmp(name, ((const NameKey &)key).name, KeyNameSize);
  }
  char name[KeyNameSize];
};

static void database_check(const fs::path &dir) {
  std::string fname = (dir / "selftest.gxd").string();
  const char rec[] = "osa_prod selftest record";
  FAU_t addr = 0;
  {
    gxDatabase db;
    check(db.Create(fname.c_str()) == gxDBASE_NO_ERROR, "gxDatabase create");
    addr = db.Alloc(sizeof(rec));
    check(addr > 0, "gxDatabase alloc");
    check(db.Write(rec, sizeof(rec), addr) == gxDBASE_NO_ERROR, "gxDatabase write");
    check(db.Close() == gxDBASE_NO_ERROR, "gxDatabase close");
  }
  gxDatabase db;
  check(db.Open(fname.c_str(), gxDBASE_READONLY) == gxDBASE_NO_ERROR, "gxDatabase reopen read only");
  char back[sizeof(rec)] = {0};
  check(db.Read(back, sizeof(back), addr) == gxDBASE_NO_ERROR && memcmp(back, rec, sizeof(rec)) == 0,
        "gxDatabase read back the record");
  db.Close();
}

static void btree_check(const fs::path &dir) {
  std::string fname = (dir / "selftest.btx").string();
  NameKey key, compare_key;
  gxBtree btx(key, KeyOrder);
  btx.Create(fname.c_str());
  check(btx.gxDatabasePtr()->GetDatabaseError() == gxDBASE_NO_ERROR, "gxBtree create");
  const int n = 1000;
  char buf[KeyNameSize];
  int inserted = 0, found = 0;
  for(int i = 0; i < n; i++) {
    snprintf(buf, sizeof(buf), "key%06d", (i * 7919) % n);   // out of order
    key.set(buf);
    if(btx.Insert(key, compare_key)) inserted++;
  }
  check(inserted == n, "gxBtree insert 1000 keys");
  for(int i = 0; i < n; i++) {
    snprintf(buf, sizeof(buf), "key%06d", i);
    key.set(buf);
    if(btx.Find(key, compare_key)) found++;
  }
  check(found == n, "gxBtree find every key");
  int walked = 0, ordered = 1;
  std::string prev;
  if(btx.FindFirst(key)) {
    do {
      std::string cur(key.name);
      if(!prev.empty() && cur <= prev) ordered = 0;
      prev = cur;
      walked++;
    } while(btx.FindNext(key, compare_key));
  }
  check(walked == n && ordered, "gxBtree walks the keys in order");
  btx.Close();
}

static void vector_check(const fs::path &dir) {
  std::string fname = (dir / "selftest.vix").string();
  const unsigned dim = 16, n = 500;
  std::mt19937 rng(20261117);
  std::uniform_real_distribution<float> u(-1.0f, 1.0f);
  std::vector<float> vecs(n * dim);
  for(auto &v : vecs) v = u(rng);
  gxVectorIndex vix;
  check(vix.Create(fname.c_str(), dim, gxvFLOAT32, gxvL2, 16, "osa/selftest/v1") == gxv_NO_ERROR,
        "gxVectorIndex create (dim 16, L2)");
  unsigned ins = 0;
  for(unsigned i = 0; i < n; i++)
    if(vix.Insert((long long)(i + 1), &vecs[i * dim]) == gxv_NO_ERROR) ins++;
  check(ins == n && vix.Count() == n, "gxVectorIndex insert 500 vectors");
  unsigned self_hits = 0, agree = 0;
  for(unsigned i = 0; i < n; i += 25) {
    std::vector<gxvResult> exact, approx;
    if(vix.Exact(&vecs[i * dim], 3, exact) == gxv_NO_ERROR && !exact.empty() && exact[0].id == (long long)(i + 1))
      self_hits++;
    if(vix.Search(&vecs[i * dim], 3, approx, 64) == gxv_NO_ERROR && !approx.empty() && !exact.empty() &&
       approx[0].id == exact[0].id)
      agree++;
  }
  check(self_hits == n / 25, "gxVectorIndex Exact() finds each stored vector first");
  check(agree == n / 25, "gxVectorIndex Search() agrees with Exact() on the top result");
  check(vix.Close() == gxv_NO_ERROR, "gxVectorIndex close");
  gxVectorIndex again;
  check(again.Open(fname.c_str(), gxDBASE_READONLY, "osa/selftest/v1") == gxv_NO_ERROR && again.Count() == n,
        "gxVectorIndex reopen read only with the same spec");
  again.Close();
}

int main(int argc, char **argv) {
  bool own = argc < 2;
  fs::path dir;
  if(own) {
    const char *tmp = getenv("TMPDIR");
    std::string tmpl = std::string(tmp && *tmp ? tmp : "/tmp") + "/osa_selftest.XXXXXX";
    std::vector<char> t(tmpl.begin(), tmpl.end());
    t.push_back('\0');
    if(!mkdtemp(t.data())) { perror("mkdtemp"); return 1; }
    dir = t.data();
  } else {
    dir = argv[1];
    fs::create_directories(dir);
  }
  std::cout << "osa_selftest: DataReel 7.5 in " << dir.string() << "\n";
  database_check(dir);
  btree_check(dir);
  vector_check(dir);
  if(own) fs::remove_all(dir);
  std::cout << (failures ? "FAILED: " + std::to_string(failures) + " check(s)" : std::string("all checks passed"))
            << "\n";
  return failures ? 1 : 0;
}
