// SPDX-License-Identifier: GPL-3.0-or-later
// Daily anchoring of the audit seals (docs/audit.md "Anchoring"): the config is strict; off (absent or enabled
// false) does nothing and starts no process; the site and git methods on scratch folders (a real local git repo, no
// remote); SSH signing and pushes as argv only (a recording runner: no key is used, nothing is pushed); the
// OpenTimestamps method with a stub `ots` on PATH (the calendar mocked: no network); the client missing is reported;
// anchor-verify and `osa audit verify`'s file check find a rewritten chain whose seal changed.
#include <stdlib.h>
#include <sys/stat.h>

#include <algorithm>
#include <filesystem>
#include <fstream>
#include <sstream>

#include "audit.h"
#include "audit_anchor.h"
#include "audit_chain.h"
#include "calendar.h"
#include "memory_repl.h"
#include "test_main.h"

using namespace osa;
namespace fs = std::filesystem;

namespace {

const Ts kNow = cal::from_et(cal::Date{2026, 12, 12}, 20);   // 00:20 ET, the job's time

struct Recorder : audit::AuditSink {
  std::vector<audit::AuditEvent> ev;
  void emit(const audit::AuditEvent &e) noexcept override { ev.push_back(e); }
};

// Two days of records: 12-10 (two events, sealed by the first write of 12-11) and 12-11 (one event, not sealed yet)
std::string data_root(const std::string &name) {
  std::string prod_root = osa_test::scratch(name);
  Ts t = cal::from_et(cal::Date{2026, 12, 10}, 600);
  audit::ChainOptions o;
  o.dir = prod_root + "/audit";
  o.clock = [&t] { return t; };
  audit::JsonlChainSink s(o);
  audit::AuditEvent e;
  e.type = audit::kHalt;
  e.actor = audit::kOwnerManual;
  e.payload = J{{"reason", "a"}};
  s.emit(e);
  e.type = audit::kResume;
  s.emit(e);
  t = cal::from_et(cal::Date{2026, 12, 11}, 600);
  e.type = audit::kHalt;
  e.payload = J{{"reason", "b"}};
  s.emit(e);
  return prod_root;
}

void put(const std::string &path, const std::string &text) {
  fs::create_directories(fs::path(path).parent_path());
  std::ofstream(path) << text;
}

void config(const std::string &prod_root, const J &methods, bool enabled = true) {
  put(prod_root + "/etc/audit_anchor.json", J{{"schema", "audit_anchor/1"}, {"enabled", enabled}, {"methods", methods}}.dump(1));
}

int sh(const std::vector<std::string> &argv, std::string *out = nullptr) {
  std::string o;
  int rc = run_command(argv, "", o, 60);
  if(out) *out = o;
  return rc;
}

std::string git_repo(const std::string &dir) {
  fs::create_directories(dir);
  sh({"git", "-C", dir, "init", "-q"});
  return dir;
}

J git_method(const std::string &repo) {
  return J{{"repo", repo}, {"author_name", "audit anchor test"}, {"author_email", "anchor@example.invalid"}};
}

int commits(const std::string &repo) {
  std::string o;
  if(sh({"git", "-C", repo, "rev-list", "--count", "HEAD"}, &o) != 0) return 0;
  return std::stoi(o);
}

// A runner that records every argv and answers without running anything (diff --cached: 1 = staged changes)
struct Rec {
  std::vector<std::vector<std::string>> calls;
  audit::AnchorRunner fn() {
    return [this](const std::vector<std::string> &a, std::string &out, int, std::string *) {
      calls.push_back(a);
      out = "0123456789abcdef\n";
      for(const std::string &x : a)
        if(x == "diff") return 1;
      return 0;
    };
  }
  bool any(const std::string &word) const {
    for(const auto &c : calls)
      for(const std::string &x : c)
        if(x == word) return true;
    return false;
  }
  int count(const std::string &word) const {
    int n = 0;
    for(const auto &c : calls)
      for(const std::string &x : c) n += x == word;
    return n;
  }
};

audit::AnchorOptions opts(const std::string &prod_root, audit::AnchorRunner r = nullptr) {
  audit::AnchorOptions o;
  o.prod_data = prod_root;
  o.now = kNow;
  o.runner = std::move(r);
  return o;
}

std::vector<std::string> lines(const std::string &path) {
  std::vector<std::string> v;
  std::ifstream f(path);
  std::string l;
  while(std::getline(f, l)) v.push_back(l);
  return v;
}

// The stub OpenTimestamps client: stamp writes a proof header committing to the file's SHA-256 (the calendar is
// mocked: no network); upgrade completes once <bin>/complete exists; verify answers OK
std::string stub_ots(const std::string &base) {
  std::string bin = base + "/bin";
  put(bin + "/ots", R"SH(#!/bin/bash
echo "$*" >> "$(dirname "$0")/calls"
case "$1" in
  stamp)
    h=$(sha256sum "$2" | cut -c1-64)
    { printf '\x00OpenTimestamps\x00\x00Proof\x00\xbf\x89\xe2\xe8\x84\xe8\x92\x94\x01\x08'
      printf '%b' "$(echo "$h" | sed 's/../\\x&/g')"
      printf 'mock-calendar-pending'; } > "$2.ots" ;;
  upgrade) [ -f "$(dirname "$0")/complete" ] && { printf 'complete' >> "$2"; exit 0; }; echo "Pending confirmation"; exit 1 ;;
  verify) exit 0 ;;
  *) exit 2 ;;
esac
)SH");
  ::chmod((bin + "/ots").c_str(), 0755);
  return bin;
}

struct PathScope {
  std::string old;
  explicit PathScope(const std::string &dir) {
    const char *p = ::getenv("PATH");
    old = p ? p : "";
    ::setenv("PATH", (dir + ":" + old).c_str(), 1);
  }
  ~PathScope() { ::setenv("PATH", old.c_str(), 1); }
};

}  // namespace

TEST(config_is_strict) {
  audit::AnchorConfig c;
  std::vector<std::string> e;
  J good{{"schema", "audit_anchor/1"}, {"enabled", true}, {"methods", J{{"site", J::object()}}}};
  CHECK(audit::load_anchor_config(good, c, e));
  CHECK(c.on() && c.site && !c.git && !c.ots);
  auto refused = [](J j) {
    audit::AnchorConfig x;
    std::vector<std::string> errs;
    bool ok = audit::load_anchor_config(j, x, errs);
    return !ok && !errs.empty();
  };
  J j = good;
  j["bogus"] = 1;
  CHECK(refused(j));
  j = good;
  j["schema"] = "audit_anchor/2";
  CHECK(refused(j));
  j = good;
  j["enabled"] = "yes";
  CHECK(refused(j));
  j = good;
  j["methods"] = J{{"blockchain", J::object()}};
  CHECK(refused(j));
  j = good;
  j["methods"] = J::object();
  CHECK(refused(j));   // enabled with no method
  j = good;
  j["methods"] = J{{"site", J{{"file", "x"}}}};
  CHECK(refused(j));
  j = good;
  j["methods"] = J{{"opentimestamps", J{{"command", "ots"}, {"timeout_sec", 0}}}};
  CHECK(refused(j));
  j = good;
  j["methods"] = J{{"git", J{{"repo", "relative/path"}}}};
  CHECK(refused(j));
  j = good;
  j["methods"] = J{{"git", J{{"repo", "/abs"}, {"file", "../escape"}}}};
  CHECK(refused(j));
  j = good;
  j["methods"] = J{{"git", J{{"repo", "/abs"}, {"push", true}}}};
  CHECK(refused(j));   // push needs remotes
  j = good;
  j["methods"] = J{{"git", J{{"repo", "/abs"}, {"remotes", J::array({"bad name"})}}}};
  CHECK(refused(j));
  j = good;
  j["methods"] = J{{"git", J{{"repo", "/abs"}, {"sign", true}}}};
  CHECK(refused(j));
  // the shipped example loads, is off, and keeps push off; ~/ is the home folder
  J ex;
  CHECK(read_json(std::string(OSA_BUILD_REPO) + "/etc/audit_anchor.example.json", ex));
  e.clear();
  CHECK(audit::load_anchor_config(ex, c, e));
  CHECK(!c.enabled && !c.push && c.ots && c.site && c.git);
  CHECK_EQ(c.remotes.size(), size_t(2));
  CHECK(c.git_repo[0] == '/' && c.signing_key[0] == '/');
  CHECK(c.signing_key.find("~") == std::string::npos);
  // a bad file: read_anchor_config says why; an absent one is simply off
  std::string prod_root = osa_test::scratch("anchor_cfg");
  CHECK(audit::read_anchor_config(prod_root, c) && !c.present && !c.on());
  put(prod_root + "/etc/audit_anchor.json", "{\"schema\": \"audit_anchor/1\", \"enabled\": true, \"extra\": 1}");
  std::string why;
  CHECK(!audit::read_anchor_config(prod_root, c, &why));
  CHECK(why.find("unknown key 'extra'") != std::string::npos);
}

TEST(off_does_nothing_and_starts_no_process) {
  for(int k = 0; k < 2; k++) {
    std::string prod_root = data_root(k ? "anchor_off_false" : "anchor_off_absent");
    if(k) config(prod_root, J{{"site", J::object()}, {"git", git_method(prod_root + "/repo")}, {"opentimestamps", J::object()}}, false);
    std::string before;
    read_text(prod_root + "/audit/2026-12-11.jsonl", before);
    Rec rec;
    auto rs = std::make_shared<Recorder>();
    audit::install(rs);
    audit::AnchorResult r = audit::run_anchor(opts(prod_root, rec.fn()));
    audit::install(nullptr);
    CHECK(r.off && r.ok);
    CHECK_EQ(rec.calls.size(), size_t(0));   // no process
    CHECK_EQ(rs->ev.size(), size_t(0));      // no event
    std::string after;
    read_text(prod_root + "/audit/2026-12-11.jsonl", after);
    CHECK_EQ(after, before);   // not even sealed
    CHECK(!fs::exists(prod_root + "/audit/anchor"));
    CHECK(!fs::exists(audit::anchor_status_path(prod_root)));
    CHECK(!fs::exists(prod_root + "/website"));
  }
}

TEST(site_and_git_methods) {
  std::string prod_root = data_root("anchor_site_git");
  std::string repo = git_repo(prod_root + "/anchors");
  config(prod_root, J{{"site", J::object()}, {"git", git_method(repo)}});
  auto rs = std::make_shared<Recorder>();
  audit::install(rs);
  audit::AnchorResult r = audit::run_anchor(opts(prod_root));
  audit::install(nullptr);
  for(const auto &l : r.lines) std::cout << "  " << l << "\n";
  CHECK(r.ok && !r.off);
  // both past days sealed and anchored (12-11 was sealed by the run)
  audit::DaySeal d10 = audit::read_day_seal(prod_root + "/audit", "2026-12-10"), d11 = audit::read_day_seal(prod_root + "/audit", "2026-12-11");
  CHECK(d10.ok && d11.ok);
  CHECK_EQ(d10.records, 2LL);
  CHECK_EQ(d10.prev_seal, std::string(audit::kGenesis));
  CHECK_EQ(d11.prev_seal, d10.seal);   // the line carries the previous day's seal
  // the seal files
  CHECK_EQ(lines(prod_root + "/audit/anchor/2026-12-10.seal").front(), d10.line());
  // the site's list
  J site;
  CHECK(read_json(prod_root + "/website/staging/ocacore/audit/seals.json", site));
  CHECK_EQ(site["schema"].get<std::string>(), std::string("audit_seals/1"));
  CHECK_EQ(site["seals"].size(), size_t(2));
  CHECK_EQ(site["seals"][0]["seal_sha256"].get<std::string>(), d10.seal);
  CHECK_EQ(site["seals"][0]["ots_status"].get<std::string>(), std::string("none"));
  CHECK(fs::exists(prod_root + "/website/staging/ocacore/audit/2026-12-10.seal"));
  CHECK(site.dump().find("halt") == std::string::npos);   // no trade data leaves
  // the git repo: one line per day (day, seal, records, previous seal), the proofs beside it, one commit per day
  std::vector<std::string> gl = lines(repo + "/audit_seals.txt");
  CHECK_EQ(gl.size(), size_t(2));
  CHECK_EQ(gl[0], "2026-12-10 " + d10.seal + " 2 " + std::string(audit::kGenesis));
  CHECK_EQ(gl[1], d11.line());
  CHECK(fs::exists(repo + "/proofs/2026-12-11.seal"));
  CHECK_EQ(commits(repo), 2);
  std::string st;
  sh({"git", "-C", repo, "status", "--porcelain"}, &st);
  CHECK_EQ(st, std::string(""));   // everything committed
  // the status file and one audit_anchor event per day
  J s;
  CHECK(read_json(audit::anchor_status_path(prod_root), s));
  CHECK_EQ(s["days"]["2026-12-10"]["methods"]["git"]["status"].get<std::string>(), std::string("committed"));
  CHECK_EQ(s["days"]["2026-12-10"]["methods"]["git"]["signed"].get<bool>(), false);
  CHECK_EQ(rs->ev.size(), size_t(2));
  CHECK_EQ(rs->ev[0].type, std::string(audit::kAuditAnchor));
  CHECK_EQ(rs->ev[0].payload["seal_sha256"].get<std::string>(), d10.seal);
  CHECK(audit::known_type(audit::kAuditAnchor));
  // a second run: nothing to do, no new commit, no event
  audit::install(rs);
  r = audit::run_anchor(opts(prod_root));
  audit::install(nullptr);
  CHECK(r.ok);
  CHECK_EQ(commits(repo), 2);
  CHECK_EQ(rs->ev.size(), size_t(2));
  // anchor-verify and verify's file check agree
  audit::AnchorOptions vo = opts(prod_root);
  vo.day = "2026-12-10";
  audit::AnchorResult v = audit::verify_anchor(vo);
  for(const auto &l : v.lines) std::cout << "  " << l << "\n";
  CHECK(v.ok);
  CHECK_EQ(audit::check_anchor_files(prod_root, "2026-12-10"), std::string(""));
  // a day never anchored: NOT ANCHORED
  vo.day = "2026-12-12";
  CHECK(!audit::verify_anchor(vo).ok);
}

TEST(git_signing_and_push_are_argv_only) {
  // signing on, the key file missing: fails clearly, one alert for the day, no git call
  std::string prod_root = data_root("anchor_sign");
  std::string repo = prod_root + "/anchors";
  fs::create_directories(repo + "/.git");
  J g = git_method(repo);
  g["signing_key"] = prod_root + "/no_such_key";
  config(prod_root, J{{"git", g}});
  Rec rec;
  audit::AnchorResult r = audit::run_anchor(opts(prod_root, rec.fn()));
  CHECK(!r.ok);
  CHECK_EQ(rec.calls.size(), size_t(0));
  J s;
  read_json(audit::anchor_status_path(prod_root), s);
  CHECK(s["days"]["2026-12-10"]["methods"]["git"]["error"].get<std::string>().find("signing key") != std::string::npos);
  audit::run_anchor(opts(prod_root, rec.fn()));   // again: still failing, no second alert
  int alerts = 0;
  for(const J &a : read_jsonl(prod_root + "/var/alerts.jsonl")) alerts += a.value("key", "") == "audit_anchor:2026-12-10";
  CHECK_EQ(alerts, 1);
  // the key present (a placeholder file: never read, never used here): the commit is SSH-signed
  put(prod_root + "/no_such_key", "placeholder\n");
  Rec rec2;
  r = audit::run_anchor(opts(prod_root, rec2.fn()));
  CHECK(r.ok);
  bool signed_commit = false;
  for(const auto &c : rec2.calls) {
    std::string all;
    for(const std::string &x : c) all += x + " ";
    if(all.find(" commit ") != std::string::npos)
      signed_commit = all.find("gpg.format=ssh") != std::string::npos && all.find("user.signingkey=" + prod_root + "/no_such_key") != std::string::npos &&
                      all.find(" -S ") != std::string::npos;
  }
  CHECK(signed_commit);
  CHECK(!rec2.any("push"));   // push off: nothing pushed
  // push on with two remotes: one push per remote and day (recorded, not run)
  std::string v3 = data_root("anchor_push");
  fs::create_directories(v3 + "/anchors/.git");
  J g3 = git_method(v3 + "/anchors");
  g3["push"] = true;
  g3["remotes"] = J::array({"github", "backup"});
  config(v3, J{{"git", g3}});
  Rec rec3;
  CHECK(audit::run_anchor(opts(v3, rec3.fn())).ok);
  CHECK_EQ(rec3.count("push"), 4);   // 2 days x 2 remotes
  CHECK_EQ(rec3.count("github"), 2);
  CHECK_EQ(rec3.count("backup"), 2);
  // the unsigned commit argv turns signing off explicitly
  audit::AnchorConfig c;
  c.git_repo = "/r";
  std::vector<std::string> a = audit::git_commit_argv(c, "m");
  CHECK(std::find(a.begin(), a.end(), "-S") == a.end());
}

TEST(opentimestamps_with_a_stub_client) {
  std::string prod_root = data_root("anchor_ots");
  std::string bin = stub_ots(prod_root);
  PathScope ps(bin);
  std::string repo = git_repo(prod_root + "/anchors");
  config(prod_root, J{{"opentimestamps", J{{"command", "ots"}}}, {"site", J::object()}, {"git", git_method(repo)}});
  audit::AnchorResult r = audit::run_anchor(opts(prod_root));
  for(const auto &l : r.lines) std::cout << "  " << l << "\n";
  CHECK(r.ok);
  std::string seal = prod_root + "/audit/anchor/2026-12-10.seal", sb;
  read_text(seal, sb);
  CHECK_EQ(audit::ots_file_digest(seal + ".ots"), audit::sha256_hex(sb));
  J s;
  read_json(audit::anchor_status_path(prod_root), s);
  CHECK_EQ(s["days"]["2026-12-10"]["methods"]["opentimestamps"]["status"].get<std::string>(), std::string("pending"));
  CHECK(fs::exists(repo + "/proofs/2026-12-10.seal.ots"));   // the proof next to the anchor line
  // a run while the calendar has not confirmed: still pending (ots upgrade exit 1)
  CHECK(audit::run_anchor(opts(prod_root)).ok);
  read_json(audit::anchor_status_path(prod_root), s);
  CHECK_EQ(s["days"]["2026-12-10"]["methods"]["opentimestamps"]["status"].get<std::string>(), std::string("pending"));
  int c0 = commits(repo);
  // the mocked calendar confirms: complete; the upgraded proof is committed and the site shows it
  put(bin + "/complete", "");
  CHECK(audit::run_anchor(opts(prod_root)).ok);
  read_json(audit::anchor_status_path(prod_root), s);
  CHECK_EQ(s["days"]["2026-12-10"]["methods"]["opentimestamps"]["status"].get<std::string>(), std::string("complete"));
  CHECK_EQ(commits(repo), c0 + 2);
  J site;
  read_json(prod_root + "/website/staging/ocacore/audit/seals.json", site);
  CHECK_EQ(site["seals"][0]["ots_status"].get<std::string>(), std::string("complete"));
  std::string a, b;
  read_text(seal + ".ots", a);
  read_text(repo + "/proofs/2026-12-10.seal.ots", b);
  CHECK_EQ(a, b);
  // stamp, upgrade, upgrade per day; then nothing more
  size_t calls = lines(bin + "/calls").size();
  CHECK(audit::run_anchor(opts(prod_root)).ok);
  CHECK_EQ(lines(bin + "/calls").size(), calls);
  // anchor-verify with ots verify (the stub)
  audit::AnchorOptions vo = opts(prod_root);
  vo.day = "2026-12-10";
  vo.ots_verify = true;
  CHECK(audit::verify_anchor(vo).ok);
  // a proof that commits to something else is found
  put(seal + ".ots", "not a proof");
  CHECK(!audit::verify_anchor(vo).ok);
}

TEST(opentimestamps_client_missing_is_reported) {
  std::string prod_root = data_root("anchor_no_ots");
  config(prod_root, J{{"opentimestamps", J{{"command", "ots_not_installed_here"}}}});
  Rec rec;
  audit::AnchorResult r = audit::run_anchor(opts(prod_root, rec.fn()));
  CHECK(!r.ok);
  CHECK_EQ(rec.calls.size(), size_t(0));   // not even tried
  J s;
  read_json(audit::anchor_status_path(prod_root), s);
  std::string err = s["days"]["2026-12-10"]["methods"]["opentimestamps"]["error"].get<std::string>();
  CHECK(err.find("is not installed") != std::string::npos);
  CHECK(err.find("ots_not_installed_here") != std::string::npos);
  CHECK_EQ(audit::find_on_path("ots_not_installed_here"), std::string(""));
  CHECK(!audit::find_on_path("sh").empty());
}

TEST(anchor_verify_finds_a_rewritten_chain) {
  std::string prod_root = data_root("anchor_rewrite");
  std::string repo = git_repo(prod_root + "/anchors");
  config(prod_root, J{{"site", J::object()}, {"git", git_method(repo)}});
  CHECK(audit::run_anchor(opts(prod_root)).ok);
  // someone with write access edits a record of 12-10 and recomputes the whole chain from there on
  std::string prev = audit::kGenesis;
  for(const std::string day : {"2026-12-10", "2026-12-11"}) {
    std::string out;
    for(const std::string &l : lines(prod_root + "/audit/" + day + ".jsonl")) {
      J j = J::parse(l);
      j.erase("hash");
      if(j["payload"].value("reason", "") == "a") j["payload"]["reason"] = "edited";
      j["prev"] = prev;
      if(j["type"] == "day_seal") j["payload"]["last_hash"] = prev;
      out += audit::chained_line(audit::canonical_line(j), &prev) + "\n";
    }
    put(prod_root + "/audit/" + day + ".jsonl", out);
  }
  CHECK(audit::verify_all(prod_root + "/audit").ok);   // the chain alone cannot tell
  audit::AnchorOptions vo = opts(prod_root);
  vo.day = "2026-12-10";
  audit::AnchorResult v = audit::verify_anchor(vo);
  for(const auto &l : v.lines) std::cout << "  " << l << "\n";
  CHECK(!v.ok);
  CHECK(v.lines.front().rfind("CHANGED 2026-12-10", 0) == 0);
  CHECK(!audit::check_anchor_files(prod_root, "2026-12-10").empty());
  // the next anchor run refuses to anchor the new seal and alerts
  audit::AnchorOptions ao = opts(prod_root);
  ao.day = "2026-12-10";
  CHECK(!audit::run_anchor(ao).ok);
  CHECK_EQ(lines(repo + "/audit_seals.txt").size(), size_t(2));   // the committed line stays the old one
}

TEST_MAIN()
