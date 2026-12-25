// SPDX-License-Identifier: GPL-3.0-or-later
// audit_anchor.h: DAILY ANCHORING of the audit trail's day seals (docs/audit.md "Anchoring"). OFF by default.
//
// The hash chain (audit_chain.h) shows that a day file was changed, but someone with write access could rewrite a
// whole chain from some point on. Anchoring closes that: each sealed day's seal hash (the `hash` of its day_seal
// record, which covers every record of the day and, through `prev`, every earlier day) is written somewhere the
// machine's owner cannot quietly change later. Only one 32-byte hash per day (with the day, the record count and the
// previous day's seal hash) leaves the machine; no trade data.
//
// Config: $OSA_PROD_DATA/etc/audit_anchor.json, schema audit_anchor/1, strict keys; absent = off; enabled false = off.
//   {"schema": "audit_anchor/1", "enabled": false,
//    "methods": {
//      "opentimestamps": {"command": "ots", "timeout_sec": 120},
//      "site": {},
//      "git": {"repo": "/abs/path", "file": "audit_seals.txt", "author_name": "", "author_email": "",
//              "signing_key": "", "push": false, "remotes": [], "timeout_sec": 60}}}
// Each method is optional (absent = not used). With anchoring off nothing runs, nothing is written and no process
// is started.
//
// The anchor line of a day (the same text in every method):
//   <day> <seal_sha256> <records> <prev_seal_sha256>
// kept in $OSA_PROD_DATA/audit/anchor/<day>.seal (that line and a newline; the file OpenTimestamps stamps, its proof
// beside it as <day>.seal.ots).
//   opentimestamps  `ots stamp <day>.seal` (the proof is pending until a later run's `ots upgrade` completes it).
//                   The ots client not installed: the method fails with that reason (a WARN in osa ready).
//   site            $OSA_PROD_DATA/website/staging/ocacore/audit/seals.json (schema audit_seals/1, one entry per day,
//                   append only; ots_status follows the proof) and the seal and proof files beside it, for the
//                   website to publish.
//   git             the line appended to <repo>/<file>, the seal and proof files under <repo>/proofs/, committed
//                   (SSH-signed with gpg.format=ssh when signing_key is set; a missing key file fails clearly, no key
//                   is ever made). Pushed to each of `remotes` only when push is true (off by default).
// Results: the status file $OSA_PROD_DATA/var/audit_anchor.json (audit_anchor_status/1) and one audit_anchor event in
// the audit trail per day and change. A failure raises ONE alert per day (key audit_anchor:<day>) and never stops
// trading.
#ifndef OSA_AUDIT_ANCHOR_H
#define OSA_AUDIT_ANCHOR_H

#include <functional>
#include <string>
#include <vector>

#include "json_io.h"
#include "types.h"

namespace osa::audit {

struct AnchorConfig {
  bool present = false;   // the file exists
  bool enabled = false;
  bool ots = false;
  std::string ots_command = "ots";
  int ots_timeout_sec = 120;
  bool site = false;
  bool git = false;
  std::string git_repo, git_file = "audit_seals.txt", git_author_name, git_author_email;
  std::string signing_key;   // an SSH key file (gpg.format=ssh); "" = commits not signed
  bool push = false;
  std::vector<std::string> remotes;
  int git_timeout_sec = 60;
  bool on() const { return present && enabled; }
};

// Strict: unknown keys, wrong kinds, a bad schema, enabled with no method, a relative repo path are refused
bool load_anchor_config(const J &j, AnchorConfig &out, std::vector<std::string> &errs);
std::string anchor_config_path(const std::string &prod_data);
// Absent: true with present false. Unreadable or refused: false with why.
bool read_anchor_config(const std::string &prod_data, AnchorConfig &out, std::string *why = nullptr);

// Runs argv (never a shell); out = stdout; the exit code (-1 could not run, -2 timed out)
using AnchorRunner = std::function<int(const std::vector<std::string> &argv, std::string &out, int timeout_sec, std::string *err)>;
AnchorRunner default_anchor_runner();

// A sealed day: its seal hash, the record count of the seal and the previous day's seal hash (the first record's prev)
struct DaySeal {
  bool ok = false;
  std::string day, seal, prev_seal, why;
  long long records = 0;
  std::string line() const;   // "<day> <seal> <records> <prev_seal>"
};
DaySeal read_day_seal(const std::string &audit_dir, const std::string &day);

// Paths
std::string anchor_dir(const std::string &prod_data);                          // $OSA_PROD_DATA/audit/anchor
std::string anchor_status_path(const std::string &prod_data);                  // $OSA_PROD_DATA/var/audit_anchor.json
std::string anchor_site_dir(const std::string &prod_data);                     // .../website/staging/ocacore/audit
// The SHA-256 an OpenTimestamps proof file commits to ("" when it is not an ots proof of a SHA-256 file hash)
std::string ots_file_digest(const std::string &ots_path);
// The full path of an executable on PATH (or the command itself when it holds a '/'); "" when not found
std::string find_on_path(const std::string &cmd);
// The git commit's argv (signed: -c gpg.format=ssh -c user.signingkey=KEY commit -S)
std::vector<std::string> git_commit_argv(const AnchorConfig &c, const std::string &message);

struct AnchorOptions {
  std::string prod_data;
  Ts now = 0;
  std::string day;   // "" = every sealed day before today not fully anchored yet (and pending proofs upgraded)
  AnchorRunner runner;   // default: default_anchor_runner()
  bool ots_verify = false;   // anchor-verify: also run `ots verify` (may reach the network: the owner's choice)
};

struct AnchorResult {
  bool off = false;   // anchoring off: nothing done
  bool ok = true;
  int failures = 0;
  std::vector<std::string> lines;   // what was done, one line each
};

// osa audit anchor [--day D]. Seals the days before today first (as `osa audit seal`). Emits audit_anchor events
// through the installed sink (the caller installs it).
AnchorResult run_anchor(const AnchorOptions &o);
// osa audit anchor-verify --day D: the day's seal recomputed from its file (and its chain verified) against every
// stored proof: the seal file, the status file, the site's seals.json, the git repo's committed line and proofs, the
// ots proof's committed digest (and `ots verify` with ots_verify).
AnchorResult verify_anchor(const AnchorOptions &o);
// For `osa audit verify`: files only, no process. The day's anchored line (seal file, and the git work tree's line
// when the git method is configured) against the seal in its file. "" = fine or not anchored; else why.
std::string check_anchor_files(const std::string &prod_data, const std::string &day);

}  // namespace osa::audit

#endif
