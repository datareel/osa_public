// SPDX-License-Identifier: GPL-3.0-or-later
#include "audit_anchor.h"

#include <sys/stat.h>
#include <unistd.h>

#include <algorithm>
#include <cstdlib>
#include <filesystem>
#include <regex>
#include <set>
#include <sstream>

#include "alerts.h"
#include "audit.h"
#include "audit_chain.h"
#include "calendar.h"
#include "memory_repl.h"

namespace fs = std::filesystem;

namespace osa::audit {

// ---------------------------------------------------------------- config

static bool only_keys(const J &j, const std::set<std::string> &keys, const std::string &where, std::vector<std::string> &errs) {
  if(!j.is_object()) {
    errs.push_back(where + ": not an object");
    return false;
  }
  bool ok = true;
  for(auto it = j.begin(); it != j.end(); ++it)
    if(!keys.count(it.key())) {
      errs.push_back(where + ": unknown key '" + it.key() + "'");
      ok = false;
    }
  return ok;
}

static bool get_str(const J &j, const char *k, std::string &out, const std::string &where, std::vector<std::string> &errs) {
  if(!j.contains(k)) return true;
  if(!j[k].is_string()) {
    errs.push_back(where + "." + k + ": not a string");
    return false;
  }
  out = j[k].get<std::string>();
  return true;
}

static bool get_bool(const J &j, const char *k, bool &out, const std::string &where, std::vector<std::string> &errs) {
  if(!j.contains(k)) return true;
  if(!j[k].is_boolean()) {
    errs.push_back(where + "." + k + ": not true / false");
    return false;
  }
  out = j[k].get<bool>();
  return true;
}

static bool get_int(const J &j, const char *k, int &out, int lo, int hi, const std::string &where, std::vector<std::string> &errs) {
  if(!j.contains(k)) return true;
  if(!j[k].is_number_integer() || j[k].get<long long>() < lo || j[k].get<long long>() > hi) {
    errs.push_back(where + "." + k + ": an integer " + std::to_string(lo) + ".." + std::to_string(hi));
    return false;
  }
  out = j[k].get<int>();
  return true;
}

// "~/" and "$HOME/" are the user's home folder
static std::string expand_home(const std::string &p) {
  const char *h = std::getenv("HOME");
  std::string home = h ? h : "";
  if(p.rfind("~/", 0) == 0) return home + p.substr(1);
  if(p.rfind("$HOME/", 0) == 0) return home + p.substr(5);
  return p;
}

bool load_anchor_config(const J &j, AnchorConfig &out, std::vector<std::string> &errs) {
  size_t before = errs.size();
  AnchorConfig c;
  c.present = true;
  if(!only_keys(j, {"schema", "description", "enabled", "methods"}, "audit_anchor", errs)) return false;
  if(j.value("schema", "") != "audit_anchor/1") errs.push_back("audit_anchor: schema must be \"audit_anchor/1\"");
  get_bool(j, "enabled", c.enabled, "audit_anchor", errs);
  if(j.contains("description") && !j["description"].is_string()) errs.push_back("audit_anchor.description: not a string");
  if(j.contains("methods")) {
    const J &m = j["methods"];
    if(only_keys(m, {"opentimestamps", "site", "git"}, "methods", errs)) {
      if(m.contains("opentimestamps")) {
        const J &o = m["opentimestamps"];
        c.ots = true;
        if(only_keys(o, {"description", "command", "timeout_sec"}, "methods.opentimestamps", errs)) {
          get_str(o, "command", c.ots_command, "methods.opentimestamps", errs);
          get_int(o, "timeout_sec", c.ots_timeout_sec, 5, 3600, "methods.opentimestamps", errs);
          if(c.ots_command.empty()) errs.push_back("methods.opentimestamps.command: empty");
        }
      }
      if(m.contains("site")) {
        c.site = true;
        only_keys(m["site"], {"description"}, "methods.site", errs);
      }
      if(m.contains("git")) {
        const J &g = m["git"];
        c.git = true;
        if(only_keys(g, {"description", "repo", "file", "author_name", "author_email", "signing_key", "push", "remotes", "timeout_sec"},
                     "methods.git", errs)) {
          get_str(g, "repo", c.git_repo, "methods.git", errs);
          get_str(g, "file", c.git_file, "methods.git", errs);
          get_str(g, "author_name", c.git_author_name, "methods.git", errs);
          get_str(g, "author_email", c.git_author_email, "methods.git", errs);
          get_str(g, "signing_key", c.signing_key, "methods.git", errs);
          get_bool(g, "push", c.push, "methods.git", errs);
          get_int(g, "timeout_sec", c.git_timeout_sec, 5, 3600, "methods.git", errs);
          if(g.contains("remotes")) {
            if(!g["remotes"].is_array()) errs.push_back("methods.git.remotes: not a list");
            else
              for(const J &r : g["remotes"]) {
                static const std::regex kRemote("^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$");
                if(!r.is_string() || !std::regex_match(r.get<std::string>(), kRemote))
                  errs.push_back("methods.git.remotes: each a git remote name");
                else c.remotes.push_back(r.get<std::string>());
              }
          }
          c.git_repo = expand_home(c.git_repo);
          c.signing_key = expand_home(c.signing_key);
          if(c.git_repo.empty() || c.git_repo[0] != '/') errs.push_back("methods.git.repo: an absolute path (or ~/...)");
          static const std::regex kFile("^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$");
          if(!std::regex_match(c.git_file, kFile)) errs.push_back("methods.git.file: a plain file name in the repo");
          if(!c.signing_key.empty() && c.signing_key[0] != '/') errs.push_back("methods.git.signing_key: an absolute path (or ~/...)");
          if(c.push && c.remotes.empty()) errs.push_back("methods.git.push: true needs remotes");
        }
      }
    }
  }
  if(c.enabled && !c.ots && !c.site && !c.git) errs.push_back("audit_anchor: enabled with no method");
  if(errs.size() != before) return false;
  out = c;
  return true;
}

std::string anchor_config_path(const std::string &prod_data) { return (fs::path(prod_data) / "etc" / "audit_anchor.json").string(); }

bool read_anchor_config(const std::string &prod_data, AnchorConfig &out, std::string *why) {
  out = AnchorConfig();
  std::string p = anchor_config_path(prod_data);
  std::error_code ec;
  if(!fs::exists(p, ec)) return true;
  J j;
  std::string w;
  if(!read_json(p, j, &w)) {
    if(why) *why = "etc/audit_anchor.json not readable" + (w.empty() ? "" : ": " + w);
    return false;
  }
  std::vector<std::string> errs;
  if(!load_anchor_config(j, out, errs)) {
    if(why) *why = "etc/audit_anchor.json refused: " + errs.front();
    out = AnchorConfig();
    return false;
  }
  return true;
}

AnchorRunner default_anchor_runner() {
  return [](const std::vector<std::string> &argv, std::string &out, int timeout_sec, std::string *err) {
    return run_command(argv, "", out, timeout_sec, err);
  };
}

// ---------------------------------------------------------------- the day's seal

std::string DaySeal::line() const { return day + " " + seal + " " + std::to_string(records) + " " + prev_seal; }

DaySeal read_day_seal(const std::string &audit_dir, const std::string &day) {
  DaySeal d;
  d.day = day;
  VerifyResult v = verify_day(audit_dir, day);
  if(!v.ok) {
    d.why = "the day's chain does not verify: " + v.text();
    return d;
  }
  std::string text;
  if(!read_text((fs::path(audit_dir) / (day + ".jsonl")).string(), text) || text.empty()) {
    d.why = "no audit records for " + day;
    return d;
  }
  std::istringstream is(text);
  std::string line, first, last;
  while(std::getline(is, line))
    if(!line.empty()) {
      if(first.empty()) first = line;
      last = line;
    }
  J f = J::parse(first, nullptr, false), l = J::parse(last, nullptr, false);
  if(!l.is_object() || l.value("type", "") != kDaySeal) {
    d.why = day + " is not sealed yet";
    return d;
  }
  d.seal = l.value("hash", "");
  d.prev_seal = f.is_object() ? f.value("prev", "") : "";
  d.records = l.value("payload", J::object()).value("records", 0LL);
  d.ok = d.seal.size() == 64 && d.prev_seal.size() == 64;
  if(!d.ok) d.why = "the seal record has no hash";
  return d;
}

// ---------------------------------------------------------------- paths and helpers

std::string anchor_dir(const std::string &prod_data) { return (fs::path(prod_data) / "audit" / "anchor").string(); }
std::string anchor_status_path(const std::string &prod_data) { return (fs::path(prod_data) / "var" / "audit_anchor.json").string(); }
std::string anchor_site_dir(const std::string &prod_data) { return (fs::path(prod_data) / "website" / "staging" / "ocacore" / "audit").string(); }

static std::string seal_path(const std::string &prod_data, const std::string &day) { return anchor_dir(prod_data) + "/" + day + ".seal"; }

std::string ots_file_digest(const std::string &ots_path) {
  static const std::string kMagic("\x00OpenTimestamps\x00\x00Proof\x00\xbf\x89\xe2\xe8\x84\xe8\x92\x94", 31);
  std::string b;
  if(!read_text(ots_path, b) || b.size() < kMagic.size() + 2 + 32) return "";
  if(b.compare(0, kMagic.size(), kMagic) != 0 || b[kMagic.size()] != '\x01' || b[kMagic.size() + 1] != '\x08') return "";
  static const char *hex = "0123456789abcdef";
  std::string out;
  for(size_t i = kMagic.size() + 2; i < kMagic.size() + 2 + 32; i++) {
    unsigned char c = static_cast<unsigned char>(b[i]);
    out += hex[c >> 4];
    out += hex[c & 0x0F];
  }
  return out;
}

std::string find_on_path(const std::string &cmd) {
  if(cmd.empty()) return "";
  if(cmd.find('/') != std::string::npos) return ::access(cmd.c_str(), X_OK) == 0 ? cmd : "";
  const char *p = std::getenv("PATH");
  std::string path = p ? p : "";
  std::istringstream is(path);
  std::string dir;
  while(std::getline(is, dir, ':')) {
    if(dir.empty()) continue;
    std::string f = dir + "/" + cmd;
    struct stat st {};
    if(::stat(f.c_str(), &st) == 0 && S_ISREG(st.st_mode) && ::access(f.c_str(), X_OK) == 0) return f;
  }
  return "";
}

static std::vector<std::string> git_base(const AnchorConfig &c) {
  std::vector<std::string> a{"git", "-C", c.git_repo};
  if(!c.git_author_name.empty()) a.insert(a.end(), {"-c", "user.name=" + c.git_author_name});
  if(!c.git_author_email.empty()) a.insert(a.end(), {"-c", "user.email=" + c.git_author_email});
  return a;
}

std::vector<std::string> git_commit_argv(const AnchorConfig &c, const std::string &message) {
  std::vector<std::string> a = git_base(c);
  if(!c.signing_key.empty()) {
    a.insert(a.end(), {"-c", "gpg.format=ssh", "-c", "user.signingkey=" + c.signing_key, "commit", "-q", "-S", "-m", message});
  } else {
    a.insert(a.end(), {"-c", "commit.gpgsign=false", "commit", "-q", "-m", message});
  }
  return a;
}

static std::string trim_out(std::string s) {
  while(!s.empty() && (s.back() == '\n' || s.back() == '\r' || s.back() == ' ')) s.pop_back();
  if(s.size() > 200) s = s.substr(s.size() - 200);
  return s;
}

static bool copy_if_changed(const std::string &from, const std::string &to, bool *changed = nullptr) {
  std::string a, b;
  if(!read_text(from, a)) return false;
  if(read_text(to, b) && a == b) return true;
  std::error_code ec;
  fs::create_directories(fs::path(to).parent_path(), ec);
  if(changed) *changed = true;
  return atomic_write(to, a);
}

// ---------------------------------------------------------------- the run

namespace {

struct Run {
  const AnchorOptions &o;
  AnchorConfig cfg;
  AnchorRunner runner;
  J status;
  AnchorResult res;
  explicit Run(const AnchorOptions &oo) : o(oo), runner(oo.runner ? oo.runner : default_anchor_runner()) {}
  int call(const std::vector<std::string> &argv, std::string &out, int timeout, std::string *err) {
    out.clear();
    return runner(argv, out, timeout, err);
  }
};

J &day_status(J &status, const std::string &day) {
  if(!status.contains("days") || !status["days"].is_object()) status["days"] = J::object();
  if(!status["days"].contains(day)) status["days"][day] = J{{"methods", J::object()}};
  return status["days"][day];
}

std::string mstatus(const J &ds, const char *m) {
  if(!ds.contains("methods") || !ds["methods"].contains(m)) return "";
  return ds["methods"][m].value("status", "");
}

// ---- opentimestamps ----
// stamp (no proof yet) -> pending; pending -> `ots upgrade` -> complete (exit 0) or still pending
J do_ots(Run &r, const DaySeal &d, const J &prev) {
  std::string seal = seal_path(r.o.prod_data, d.day), proof = seal + ".ots";
  std::string st = prev.value("status", "");
  J out = prev.is_object() ? prev : J::object();
  out["at"] = cal::et_iso(r.o.now);
  out.erase("error");
  if(st == "complete") return prev;
  std::string bin = find_on_path(r.cfg.ots_command);
  if(bin.empty()) {
    out["status"] = "failed";
    out["error"] = "the OpenTimestamps client '" + r.cfg.ots_command +
                   "' is not installed (not on PATH): install it (pip install opentimestamps-client) or remove the opentimestamps method";
    return out;
  }
  std::string text, err;
  std::error_code ec;
  if(st != "pending" || !fs::exists(proof, ec)) {
    fs::remove(proof, ec);   // a half proof from a failed stamp is made again
    int rc = r.call({r.cfg.ots_command, "stamp", seal}, text, r.cfg.ots_timeout_sec, &err);
    if(rc != 0 || !fs::exists(proof, ec)) {
      out["status"] = "failed";
      out["error"] = "ots stamp exit " + std::to_string(rc) + (err.empty() ? "" : " (" + err + ")") + (text.empty() ? "" : ": " + trim_out(text));
      return out;
    }
    std::string sb;
    read_text(seal, sb);
    if(ots_file_digest(proof) != sha256_hex(sb)) {
      out["status"] = "failed";
      out["error"] = "the ots proof does not commit to the seal file";
      return out;
    }
    out["status"] = "pending";
    out["stamped"] = cal::et_iso(r.o.now);
    return out;
  }
  int rc = r.call({r.cfg.ots_command, "upgrade", proof}, text, r.cfg.ots_timeout_sec, &err);
  out["status"] = rc == 0 ? "complete" : "pending";
  out["upgrade_tries"] = prev.value("upgrade_tries", 0) + 1;
  if(rc != 0) out["note"] = "not complete yet (ots upgrade exit " + std::to_string(rc) + ")";
  else out.erase("note");
  return out;
}

// ---- site ----
J do_site(Run &r, const DaySeal &d, const std::string &ots_status, std::string *why) {
  std::string dir = anchor_site_dir(r.o.prod_data), path = dir + "/seals.json";
  J doc;
  std::error_code ec;
  if(fs::exists(path, ec) && (!read_json(path, doc) || !doc.is_object() || doc.value("schema", "") != "audit_seals/1")) {
    *why = path + " is not an audit_seals/1 file";
    return J{{"status", "failed"}, {"error", *why}};
  }
  if(!doc.is_object()) doc = J{{"schema", "audit_seals/1"}, {"seals", J::array()}};
  J entry{{"day", d.day}, {"seal_sha256", d.seal}, {"records", d.records}, {"prev_seal_sha256", d.prev_seal}, {"ots_status", ots_status}};
  bool found = false, changed = false;
  for(J &e : doc["seals"]) {
    if(e.value("day", "") != d.day) continue;
    found = true;
    if(e.value("seal_sha256", "") != d.seal) {
      *why = "seals.json already holds another seal for " + d.day;
      return J{{"status", "failed"}, {"error", *why}};
    }
    if(e.value("ots_status", "") != ots_status) {
      e["ots_status"] = ots_status;
      changed = true;
    }
  }
  if(!found) {
    doc["seals"].push_back(entry);
    std::sort(doc["seals"].begin(), doc["seals"].end(), [](const J &a, const J &b) { return a.value("day", "") < b.value("day", ""); });
    changed = true;
  }
  fs::create_directories(dir, ec);
  std::string w;
  if(changed && !atomic_write(path, doc.dump(1) + "\n", &w)) {
    *why = "cannot write " + path + ": " + w;
    return J{{"status", "failed"}, {"error", *why}};
  }
  std::string seal = seal_path(r.o.prod_data, d.day);
  copy_if_changed(seal, dir + "/" + d.day + ".seal");
  if(fs::exists(seal + ".ots", ec)) copy_if_changed(seal + ".ots", dir + "/" + d.day + ".seal.ots");
  return J{{"status", "ok"}, {"ots_status", ots_status}, {"at", cal::et_iso(r.o.now)}};
}

// ---- git ----
J do_git(Run &r, const DaySeal &d, const J &prev) {
  J out = prev.is_object() ? prev : J::object();
  out["at"] = cal::et_iso(r.o.now);
  out.erase("error");
  auto failed = [&](const std::string &w) {
    out["status"] = "failed";
    out["error"] = w;
    return out;
  };
  const AnchorConfig &c = r.cfg;
  std::error_code ec;
  if(!c.signing_key.empty() && !fs::exists(c.signing_key, ec))
    return failed("signing is on but the signing key " + c.signing_key + " is missing (no key is made: set one up or clear signing_key)");
  if(!fs::exists(fs::path(c.git_repo) / ".git", ec)) return failed(c.git_repo + " is not a git repository (git init it first)");
  // the line, once
  std::string file = (fs::path(c.git_repo) / c.git_file).string(), text;
  read_text(file, text);
  std::istringstream is(text);
  std::string line;
  bool have = false;
  while(std::getline(is, line)) {
    if(line.rfind(d.day + " ", 0) != 0) continue;
    if(line != d.line()) return failed(c.git_file + " already holds another line for " + d.day);
    have = true;
  }
  if(!have) {
    if(!text.empty() && text.back() != '\n') text += "\n";
    text += d.line() + "\n";
    std::string w;
    if(!atomic_write(file, text, &w)) return failed("cannot write " + file + ": " + w);
  }
  // the proofs next to the line
  std::string seal = seal_path(r.o.prod_data, d.day), pdir = (fs::path(c.git_repo) / "proofs").string();
  std::vector<std::string> add{c.git_file, "proofs/" + d.day + ".seal"};
  copy_if_changed(seal, pdir + "/" + d.day + ".seal");
  if(fs::exists(seal + ".ots", ec)) {
    copy_if_changed(seal + ".ots", pdir + "/" + d.day + ".seal.ots");
    add.push_back("proofs/" + d.day + ".seal.ots");
  }
  std::string o, err;
  std::vector<std::string> a = git_base(c);
  a.insert(a.end(), {"add", "--"});
  a.insert(a.end(), add.begin(), add.end());
  int rc = r.call(a, o, c.git_timeout_sec, &err);
  if(rc != 0) return failed("git add exit " + std::to_string(rc) + (err.empty() ? "" : " (" + err + ")"));
  a = git_base(c);
  a.insert(a.end(), {"diff", "--cached", "--quiet"});
  rc = r.call(a, o, c.git_timeout_sec, &err);
  bool committed = false;
  if(rc == 1) {
    std::string st = out.value("status", "");
    rc = r.call(git_commit_argv(c, (st == "committed" ? "audit seal proof " : "audit seal ") + d.day), o, c.git_timeout_sec, &err);
    if(rc != 0) return failed("git commit exit " + std::to_string(rc) + (err.empty() ? "" : " (" + err + ")") + (o.empty() ? "" : ": " + trim_out(o)));
    committed = true;
  } else if(rc != 0) {
    return failed("git diff exit " + std::to_string(rc));
  }
  a = git_base(c);
  a.insert(a.end(), {"rev-parse", "HEAD"});
  if(r.call(a, o, c.git_timeout_sec, &err) == 0) out["commit"] = trim_out(o);
  out["status"] = "committed";
  out["signed"] = !c.signing_key.empty();
  // pushes: off by default; each remote once per new commit, a failed one again next run
  if(c.push) {
    J pushed = out.value("pushed", J::object());
    for(const std::string &rem : c.remotes) {
      if(!committed && pushed.value(rem, "") == "ok") continue;
      a = git_base(c);
      a.insert(a.end(), {"push", "-q", rem, "HEAD"});
      int prc = r.call(a, o, c.git_timeout_sec, &err);
      pushed[rem] = prc == 0 ? "ok" : "failed: exit " + std::to_string(prc);
    }
    out["pushed"] = pushed;
    for(auto it = pushed.begin(); it != pushed.end(); ++it)
      if(it.value() != "ok") return failed("push to " + it.key() + " " + it.value().get<std::string>());
  }
  return out;
}

bool day_done(const AnchorConfig &c, const J &ds) {
  if(c.ots && mstatus(ds, "opentimestamps") != "complete") return false;
  if(c.site && (mstatus(ds, "site") != "ok" || ds["methods"]["site"].value("ots_status", "") != (c.ots ? "complete" : "none"))) return false;
  if(c.git) {
    if(mstatus(ds, "git") != "committed") return false;
    if(c.ots && ds["methods"]["git"].value("ots_status", "") != "complete") return false;
    if(c.push)
      for(const std::string &rem : c.remotes)
        if(ds["methods"]["git"].value("pushed", J::object()).value(rem, "") != "ok") return false;
  }
  return true;
}

void raise_once(Run &r, J &ds, const std::string &day, const std::string &why) {
  if(ds.value("alerted", false)) return;
  ds["alerted"] = true;
  try {
    AlertLog a((fs::path(r.o.prod_data) / "var" / "alerts.jsonl").string());
    a.raise("audit_anchor:" + day, "warn", "audit anchoring of " + day + " failed: " + why + " (retried each run; trading goes on)", r.o.now);
  } catch(...) {
  }
}

// one day: false when a method failed
bool anchor_one(Run &r, const std::string &day) {
  DaySeal d = read_day_seal((fs::path(r.o.prod_data) / "audit").string(), day);
  J &ds = day_status(r.status, day);
  if(!d.ok) {
    r.res.lines.push_back("FAIL " + day + ": " + d.why);
    raise_once(r, ds, day, d.why);
    return false;
  }
  if(ds.contains("seal_sha256") && ds["seal_sha256"] != d.seal) {
    std::string w = "the day's seal is " + d.seal + " but " + ds["seal_sha256"].get<std::string>() + " was anchored: the day file was rewritten";
    r.res.lines.push_back("FAIL " + day + ": " + w);
    raise_once(r, ds, day, w);
    return false;
  }
  // the seal file: the anchor line
  std::string seal = seal_path(r.o.prod_data, day), have;
  if(read_text(seal, have)) {
    if(have != d.line() + "\n") {
      std::string w = "the stored seal file " + seal + " differs from the day's seal";
      r.res.lines.push_back("FAIL " + day + ": " + w);
      raise_once(r, ds, day, w);
      return false;
    }
  } else {
    std::error_code ec;
    fs::create_directories(anchor_dir(r.o.prod_data), ec);
    std::string w;
    if(!atomic_write(seal, d.line() + "\n", &w)) {
      r.res.lines.push_back("FAIL " + day + ": cannot write " + seal + ": " + w);
      raise_once(r, ds, day, w);
      return false;
    }
  }
  J before = ds;
  ds["seal_sha256"] = d.seal;
  ds["records"] = d.records;
  ds["prev_seal_sha256"] = d.prev_seal;
  if(!ds.contains("anchored")) ds["anchored"] = cal::et_iso(r.o.now);
  std::vector<std::string> fails;
  std::string ots_status = "none";
  if(r.cfg.ots) {
    J m = do_ots(r, d, ds["methods"].value("opentimestamps", J::object()));
    ds["methods"]["opentimestamps"] = m;
    ots_status = m.value("status", "");
    if(ots_status == "failed") fails.push_back("opentimestamps: " + m.value("error", ""));
  }
  if(r.cfg.site) {
    std::string w;
    J m = do_site(r, d, ots_status, &w);
    ds["methods"]["site"] = m;
    if(m.value("status", "") != "ok") fails.push_back("site: " + w);
  }
  if(r.cfg.git) {
    J m = do_git(r, d, ds["methods"].value("git", J::object()));
    if(m.value("status", "") == "committed") m["ots_status"] = ots_status;
    ds["methods"]["git"] = m;
    if(m.value("status", "") != "committed") fails.push_back("git: " + m.value("error", ""));
  }
  // the audit trail: one event when a method's state changed
  J sum = J::object();
  bool changed = false;
  for(auto it = ds["methods"].begin(); it != ds["methods"].end(); ++it) {
    std::string s = it.value().value("status", "");
    sum[it.key()] = s;
    if(!before.contains("methods") || !before["methods"].contains(it.key()) || before["methods"][it.key()].value("status", "") != s ||
       before["methods"][it.key()].value("ots_status", "") != it.value().value("ots_status", ""))
      changed = true;
  }
  if(changed)
    anchor_event(J{{"day", day}, {"seal_sha256", d.seal}, {"records", d.records}, {"prev_seal_sha256", d.prev_seal}, {"methods", sum}}, r.o.now);
  std::string txt;
  for(auto it = sum.begin(); it != sum.end(); ++it) txt += (txt.empty() ? "" : ", ") + it.key() + " " + it.value().get<std::string>();
  if(fails.empty()) {
    ds["alerted"] = false;
    r.res.lines.push_back("anchored " + day + " " + d.seal + ": " + txt);
    return true;
  }
  r.res.lines.push_back("FAIL " + day + ": " + fails.front() + " (" + txt + ")");
  raise_once(r, ds, day, fails.front());
  return false;
}

}  // namespace

AnchorResult run_anchor(const AnchorOptions &o) {
  Run r(o);
  std::string why;
  if(!read_anchor_config(o.prod_data, r.cfg, &why)) {
    r.res.ok = false;
    r.res.failures = 1;
    r.res.lines.push_back("FAIL " + why);
    return r.res;
  }
  if(!r.cfg.on()) {
    r.res.off = true;
    r.res.lines.push_back(r.cfg.present ? "anchoring is off (etc/audit_anchor.json enabled false)" : "anchoring is off (no etc/audit_anchor.json)");
    return r.res;
  }
  std::string audit_dir = (fs::path(o.prod_data) / "audit").string();
  std::string today = cal::iso(cal::to_et(o.now).date);
  {
    ChainOptions co;
    co.dir = audit_dir;
    co.alerts_path = (fs::path(o.prod_data) / "var" / "alerts.jsonl").string();
    co.clock = [&] { return o.now; };
    JsonlChainSink s(co);
    s.seal_before(today);
  }
  read_json(anchor_status_path(o.prod_data), r.status);
  if(!r.status.is_object()) r.status = J::object();
  r.status["schema"] = "audit_anchor_status/1";
  std::vector<std::string> days;
  if(!o.day.empty()) days.push_back(o.day);
  else
    for(const std::string &d : audit_days(audit_dir)) {
      std::error_code fe;
      if(d >= today || fs::file_size(fs::path(audit_dir) / (d + ".jsonl"), fe) == 0) continue;   // an empty file has no seal
      J ds = r.status.contains("days") && r.status["days"].contains(d) ? r.status["days"][d] : J::object();
      if(!ds.contains("methods") || !day_done(r.cfg, ds)) days.push_back(d);
    }
  for(const std::string &d : days)
    if(!anchor_one(r, d)) r.res.failures++;
  r.res.ok = r.res.failures == 0;
  r.status["updated"] = cal::et_iso(o.now);
  r.status["last_run"] = J{{"time", cal::et_iso(o.now)}, {"days", days}, {"failures", r.res.failures}};
  std::error_code ec;
  fs::create_directories(fs::path(anchor_status_path(o.prod_data)).parent_path(), ec);
  std::string w;
  if(!atomic_write(anchor_status_path(o.prod_data), r.status.dump(1) + "\n", &w)) {
    r.res.ok = false;
    r.res.lines.push_back("FAIL cannot write the status file: " + w);
  }
  if(days.empty()) r.res.lines.push_back("nothing to anchor: every sealed day is anchored");
  return r.res;
}

AnchorResult verify_anchor(const AnchorOptions &o) {
  Run r(o);
  AnchorResult &res = r.res;
  auto bad = [&](const std::string &w) {
    res.ok = false;
    res.failures++;
    res.lines.push_back("CHANGED " + o.day + ": " + w);
  };
  std::string why;
  read_anchor_config(o.prod_data, r.cfg, &why);
  DaySeal d = read_day_seal((fs::path(o.prod_data) / "audit").string(), o.day);
  if(!d.ok) {
    bad(d.why);
    return res;
  }
  std::string seal = seal_path(o.prod_data, o.day), have;
  if(!read_text(seal, have)) {
    res.ok = false;
    res.failures++;
    res.lines.push_back("NOT ANCHORED " + o.day + ": no " + seal);
    return res;
  }
  if(have != d.line() + "\n") bad("the day's seal now is '" + d.line() + "' but '" + trim_out(have) + "' was anchored");
  else res.lines.push_back("seal file: matches " + d.seal);
  J st;
  if(read_json(anchor_status_path(o.prod_data), st) && st.contains("days") && st["days"].contains(o.day)) {
    if(st["days"][o.day].value("seal_sha256", "") != d.seal) bad("the status file anchored " + st["days"][o.day].value("seal_sha256", ""));
    else res.lines.push_back("status file: matches");
  }
  // the ots proof commits to the seal file it was made for
  std::error_code ec;
  if(fs::exists(seal + ".ots", ec)) {
    std::string dg = ots_file_digest(seal + ".ots");
    if(dg != sha256_hex(d.line() + "\n")) bad("the OpenTimestamps proof commits to " + (dg.empty() ? std::string("nothing readable") : dg) + ", not to the day's seal line");
    else res.lines.push_back("ots proof: commits to the seal line");
    if(o.ots_verify) {
      std::string out, err;
      if(find_on_path(r.cfg.ots_command).empty()) bad("the OpenTimestamps client '" + r.cfg.ots_command + "' is not installed: cannot run ots verify");
      else if(r.call({r.cfg.ots_command, "verify", seal + ".ots"}, out, r.cfg.ots_timeout_sec, &err) != 0) bad("ots verify failed: " + trim_out(out));
      else res.lines.push_back("ots verify: OK");
    }
  }
  // the site's list
  J site;
  if(read_json(anchor_site_dir(o.prod_data) + "/seals.json", site) && site.is_object())
    for(const J &e : site.value("seals", J::array()))
      if(e.value("day", "") == o.day) {
        if(e.value("seal_sha256", "") != d.seal) bad("the site's seals.json holds " + e.value("seal_sha256", ""));
        else res.lines.push_back("site seals.json: matches");
      }
  // the git repo's COMMITTED line (not only the work tree)
  if(r.cfg.git) {
    std::string out, err;
    std::vector<std::string> a = git_base(r.cfg);
    a.insert(a.end(), {"show", "HEAD:" + r.cfg.git_file});
    if(r.call(a, out, r.cfg.git_timeout_sec, &err) != 0) bad("git: no committed " + r.cfg.git_file + " in " + r.cfg.git_repo);
    else {
      std::istringstream is(out);
      std::string line;
      bool found = false;
      while(std::getline(is, line))
        if(line.rfind(o.day + " ", 0) == 0) {
          found = true;
          if(line != d.line()) bad("the git repo's committed line is '" + line + "'");
          else res.lines.push_back("git committed line: matches");
        }
      if(!found) bad("no committed line for the day in " + r.cfg.git_repo + "/" + r.cfg.git_file);
    }
  }
  return res;
}

std::string check_anchor_files(const std::string &prod_data, const std::string &day) {
  std::string seal = seal_path(prod_data, day), have;
  AnchorConfig cfg;
  read_anchor_config(prod_data, cfg);
  std::string gline;
  if(cfg.git) {
    std::string text;
    read_text((fs::path(cfg.git_repo) / cfg.git_file).string(), text);
    std::istringstream is(text);
    std::string line;
    while(std::getline(is, line))
      if(line.rfind(day + " ", 0) == 0) gline = line;
  }
  bool sealed_file = read_text(seal, have);
  if(!sealed_file && gline.empty()) return "";   // not anchored
  DaySeal d = read_day_seal((fs::path(prod_data) / "audit").string(), day);
  if(!d.ok) return "anchored but " + d.why;
  if(sealed_file && have != d.line() + "\n") return "the anchored seal (" + seal + ") differs from the day's seal " + d.seal;
  if(!gline.empty() && gline != d.line()) return "the git anchor line (" + cfg.git_file + ") differs from the day's seal " + d.seal;
  return "";
}

}  // namespace osa::audit
