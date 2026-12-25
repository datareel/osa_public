# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""anchor: DAILY ANCHORING of the audit trail's day seals. OFF by default.

The hash chain shows that a day file was changed, but someone with write access could rewrite a whole chain from
some point on. Anchoring closes that: each sealed day's seal hash is written somewhere the machine's owner cannot
quietly change later. Only one 32-byte hash per day (with the day, the record count and the previous day's seal hash)
is kept; no trade data.

Config: $OSA_PUBLIC_DATA/etc/audit_anchor.json, schema audit_anchor/1, strict keys; absent = off; enabled false = off.
  {"schema": "audit_anchor/1", "enabled": false,
   "methods": {"opentimestamps": {"command": "ots", "timeout_sec": 120}, "site": {},
               "git": {"repo": "/abs/path", "file": "audit_seals.txt", "author_name": "", "author_email": "",
                       "signing_key": "", "push": false, "remotes": [], "timeout_sec": 60}}}

The anchor line of a day: "<day> <seal_sha256> <records> <prev_seal_sha256>", kept in
$OSA_PUBLIC_DATA/audit/anchor/<day>.seal.
  site            website/staging/ocacore/audit/seals.json (schema audit_seals/1) and the seal and proof files
                  beside it: a file writer.
  opentimestamps, git
                  run outside programs (the ots client; git add / commit / push). The public twin starts NO process
                  and makes no network call: these methods run only through a runner the caller passes in (tests pass
                  a fake one); with the default runner they fail with that reason.
Results: $OSA_PUBLIC_DATA/var/audit_anchor.json (audit_anchor_status/1) and one audit_anchor event per day and change. A
failure raises ONE alert per day (key audit_anchor:<day>) and never stops trading."""
import os
import re
import shutil

from osa.audit import events as ev
from osa.audit.chain import ChainOptions, JsonlChainSink, audit_days, sha256_hex, verify_day
from osa.calendar import market as cal
from osa.core import json_io
from osa.manager.alerts import AlertLog

NO_PROCESS = "the public twin starts no outside process (pass a runner)"


class AnchorConfig:
    def __init__(self):
        self.present = False
        self.enabled = False
        self.ots = False
        self.ots_command = "ots"
        self.ots_timeout_sec = 120
        self.site = False
        self.git = False
        self.git_repo = ""
        self.git_file = "audit_seals.txt"
        self.git_author_name = ""
        self.git_author_email = ""
        self.signing_key = ""
        self.push = False
        self.remotes = []
        self.git_timeout_sec = 60

    def on(self):
        return self.present and self.enabled


def _only_keys(j, keys, where, errs):
    if not isinstance(j, dict):
        errs.append(where + ": not an object")
        return False
    ok = True
    for k in j:
        if k not in keys:
            errs.append(where + ": unknown key '" + k + "'")
            ok = False
    return ok


def _get_str(j, k, cur, where, errs):
    if k not in j:
        return cur
    if not isinstance(j[k], str):
        errs.append(where + "." + k + ": not a string")
        return cur
    return j[k]


def _get_bool(j, k, cur, where, errs):
    if k not in j:
        return cur
    if not isinstance(j[k], bool):
        errs.append(where + "." + k + ": not true / false")
        return cur
    return j[k]


def _get_int(j, k, cur, lo, hi, where, errs):
    if k not in j:
        return cur
    v = j[k]
    if not isinstance(v, int) or isinstance(v, bool) or v < lo or v > hi:
        errs.append("%s.%s: an integer %d..%d" % (where, k, lo, hi))
        return cur
    return v


def _expand_home(p):
    home = os.environ.get("HOME", "")
    if p.startswith("~/"):
        return home + p[1:]
    if p.startswith("$HOME/"):
        return home + p[5:]
    return p


_REMOTE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_FILE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")


def load_anchor_config(j):
    """(AnchorConfig, []) or (None, errs). Strict: unknown keys, wrong kinds, a bad schema, enabled with no method, a
    relative repo path are refused."""
    errs = []
    c = AnchorConfig()
    c.present = True
    if not _only_keys(j, {"schema", "description", "enabled", "methods"}, "audit_anchor", errs):
        return None, errs
    if j.get("schema", "") != "audit_anchor/1":
        errs.append('audit_anchor: schema must be "audit_anchor/1"')
    c.enabled = _get_bool(j, "enabled", c.enabled, "audit_anchor", errs)
    if "description" in j and not isinstance(j["description"], str):
        errs.append("audit_anchor.description: not a string")
    if "methods" in j:
        m = j["methods"]
        if _only_keys(m, {"opentimestamps", "site", "git"}, "methods", errs):
            if "opentimestamps" in m:
                o = m["opentimestamps"]
                c.ots = True
                w = "methods.opentimestamps"
                if _only_keys(o, {"description", "command", "timeout_sec"}, w, errs):
                    c.ots_command = _get_str(o, "command", c.ots_command, w, errs)
                    c.ots_timeout_sec = _get_int(o, "timeout_sec", c.ots_timeout_sec, 5, 3600, w, errs)
                    if not c.ots_command:
                        errs.append("methods.opentimestamps.command: empty")
            if "site" in m:
                c.site = True
                _only_keys(m["site"], {"description"}, "methods.site", errs)
            if "git" in m:
                g = m["git"]
                c.git = True
                w = "methods.git"
                if _only_keys(g, {"description", "repo", "file", "author_name", "author_email", "signing_key", "push",
                                  "remotes", "timeout_sec"}, w, errs):
                    c.git_repo = _get_str(g, "repo", c.git_repo, w, errs)
                    c.git_file = _get_str(g, "file", c.git_file, w, errs)
                    c.git_author_name = _get_str(g, "author_name", c.git_author_name, w, errs)
                    c.git_author_email = _get_str(g, "author_email", c.git_author_email, w, errs)
                    c.signing_key = _get_str(g, "signing_key", c.signing_key, w, errs)
                    c.push = _get_bool(g, "push", c.push, w, errs)
                    c.git_timeout_sec = _get_int(g, "timeout_sec", c.git_timeout_sec, 5, 3600, w, errs)
                    if "remotes" in g:
                        if not isinstance(g["remotes"], list):
                            errs.append("methods.git.remotes: not a list")
                        else:
                            for r in g["remotes"]:
                                if not isinstance(r, str) or not _REMOTE.match(r):
                                    errs.append("methods.git.remotes: each a git remote name")
                                else:
                                    c.remotes.append(r)
                    c.git_repo = _expand_home(c.git_repo)
                    c.signing_key = _expand_home(c.signing_key)
                    if not c.git_repo.startswith("/"):
                        errs.append("methods.git.repo: an absolute path (or ~/...)")
                    if not _FILE.match(c.git_file):
                        errs.append("methods.git.file: a plain file name in the repo")
                    if c.signing_key and not c.signing_key.startswith("/"):
                        errs.append("methods.git.signing_key: an absolute path (or ~/...)")
                    if c.push and not c.remotes:
                        errs.append("methods.git.push: true needs remotes")
    if c.enabled and not (c.ots or c.site or c.git):
        errs.append("audit_anchor: enabled with no method")
    if errs:
        return None, errs
    return c, []


def anchor_config_path(prod_data):
    return os.path.join(prod_data, "etc", "audit_anchor.json")


def read_anchor_config(prod_data):
    """(config, why): absent -> an off config and ""; unreadable or refused -> an off config and why."""
    p = anchor_config_path(prod_data)
    if not os.path.exists(p):
        return AnchorConfig(), ""
    j, w = json_io.read_json(p)
    if j is None:
        return AnchorConfig(), "etc/audit_anchor.json not readable" + (": " + w if w else "")
    c, errs = load_anchor_config(j)
    if c is None:
        return AnchorConfig(), "etc/audit_anchor.json refused: " + errs[0]
    return c, ""


def no_process_runner(argv, timeout_sec):
    """The twin's default runner: (exit code, stdout, err). It starts nothing: -1 with the reason."""
    return -1, "", NO_PROCESS


# ---------------- the day's seal ----------------

class DaySeal:
    def __init__(self, day):
        self.ok = False
        self.day = day
        self.seal = ""
        self.prev_seal = ""
        self.why = ""
        self.records = 0

    def line(self):
        return "%s %s %d %s" % (self.day, self.seal, self.records, self.prev_seal)


def read_day_seal(audit_dir, day):
    d = DaySeal(day)
    v = verify_day(audit_dir, day)
    if not v.ok:
        d.why = "the day's chain does not verify: " + v.text()
        return d
    text = json_io.read_text(os.path.join(audit_dir, day + ".jsonl"))
    if not text:
        d.why = "no audit records for " + day
        return d
    lines = [x for x in text.split("\n") if x]
    import json
    f, l = json.loads(lines[0]), json.loads(lines[-1])
    if not isinstance(l, dict) or l.get("type", "") != ev.DAY_SEAL:
        d.why = day + " is not sealed yet"
        return d
    d.seal = l.get("hash", "")
    d.prev_seal = f.get("prev", "") if isinstance(f, dict) else ""
    d.records = (l.get("payload") or {}).get("records", 0)
    d.ok = len(d.seal) == 64 and len(d.prev_seal) == 64
    if not d.ok:
        d.why = "the seal record has no hash"
    return d


# ---------------- paths and helpers ----------------

def anchor_dir(prod_data):
    return os.path.join(prod_data, "audit", "anchor")


def anchor_status_path(prod_data):
    return os.path.join(prod_data, "var", "audit_anchor.json")


def anchor_site_dir(prod_data):
    return os.path.join(prod_data, "website", "staging", "ocacore", "audit")


def _seal_path(prod_data, day):
    return anchor_dir(prod_data) + "/" + day + ".seal"


_OTS_MAGIC = b"\x00OpenTimestamps\x00\x00Proof\x00\xbf\x89\xe2\xe8\x84\xe8\x92\x94"


def ots_file_digest(path):
    """The SHA-256 an OpenTimestamps proof file commits to ("" when it is not an ots proof of a SHA-256 file hash)."""
    try:
        with open(path, "rb") as f:
            b = f.read()
    except OSError:
        return ""
    m = len(_OTS_MAGIC)
    if len(b) < m + 2 + 32 or b[:m] != _OTS_MAGIC or b[m] != 1 or b[m + 1] != 8:
        return ""
    return b[m + 2:m + 34].hex()


def find_on_path(cmd):
    """The full path of an executable on PATH (or the command itself when it holds a '/'); "" when not found."""
    if not cmd:
        return ""
    if "/" in cmd:
        return cmd if os.access(cmd, os.X_OK) else ""
    return shutil.which(cmd) or ""


def _git_base(c):
    a = ["git", "-C", c.git_repo]
    if c.git_author_name:
        a += ["-c", "user.name=" + c.git_author_name]
    if c.git_author_email:
        a += ["-c", "user.email=" + c.git_author_email]
    return a


def git_commit_argv(c, message):
    a = _git_base(c)
    if c.signing_key:
        a += ["-c", "gpg.format=ssh", "-c", "user.signingkey=" + c.signing_key, "commit", "-q", "-S", "-m", message]
    else:
        a += ["-c", "commit.gpgsign=false", "commit", "-q", "-m", message]
    return a


def _trim_out(s):
    s = s.rstrip("\n\r ")
    return s[-200:] if len(s) > 200 else s


def _read_bytes(p):
    try:
        with open(p, "rb") as f:
            return f.read()
    except OSError:
        return None


def _copy_if_changed(src, dst):
    a = _read_bytes(src)
    if a is None:
        return False
    if _read_bytes(dst) == a:
        return True
    return json_io.atomic_write(dst, a.decode("utf-8", "surrogateescape"))[0]


class AnchorOptions:
    def __init__(self, prod_data="", now=0, day="", runner=None, ots_verify=False):
        self.prod_data = prod_data
        self.now = now
        self.day = day                 # "" = every sealed day before today not fully anchored yet
        self.runner = runner           # runner(argv, timeout_sec) -> (rc, stdout, err); default: no process
        self.ots_verify = ots_verify


class AnchorResult:
    def __init__(self):
        self.off = False
        self.ok = True
        self.failures = 0
        self.lines = []


class _Run:
    def __init__(self, o):
        self.o = o
        self.cfg = AnchorConfig()
        self.runner = o.runner or no_process_runner
        self.status = {}
        self.res = AnchorResult()

    def call(self, argv, timeout):
        return self.runner(argv, timeout)


def _day_status(status, day):
    if not isinstance(status.get("days"), dict):
        status["days"] = {}
    if day not in status["days"]:
        status["days"][day] = {"methods": {}}
    return status["days"][day]


def _mstatus(ds, m):
    return ((ds.get("methods") or {}).get(m) or {}).get("status", "")


def _do_ots(r, d, prev):
    seal = _seal_path(r.o.prod_data, d.day)
    proof = seal + ".ots"
    st = prev.get("status", "")
    out = dict(prev)
    out["at"] = cal.et_iso(r.o.now)
    out.pop("error", None)
    if st == "complete":
        return prev
    if r.o.runner is None:
        out["status"] = "failed"
        out["error"] = NO_PROCESS
        return out
    if not find_on_path(r.cfg.ots_command):
        out["status"] = "failed"
        out["error"] = ("the OpenTimestamps client '" + r.cfg.ots_command + "' is not installed (not on PATH): install "
                        "it (pip install opentimestamps-client) or remove the opentimestamps method")
        return out
    if st != "pending" or not os.path.exists(proof):
        try:
            os.remove(proof)
        except OSError:
            pass
        rc, text, err = r.call([r.cfg.ots_command, "stamp", seal], r.cfg.ots_timeout_sec)
        if rc != 0 or not os.path.exists(proof):
            out["status"] = "failed"
            out["error"] = "ots stamp exit %d" % rc + (" (" + err + ")" if err else "") + (
                ": " + _trim_out(text) if text else "")
            return out
        if ots_file_digest(proof) != sha256_hex(_read_bytes(seal) or b""):
            out["status"] = "failed"
            out["error"] = "the ots proof does not commit to the seal file"
            return out
        out["status"] = "pending"
        out["stamped"] = cal.et_iso(r.o.now)
        return out
    rc, text, err = r.call([r.cfg.ots_command, "upgrade", proof], r.cfg.ots_timeout_sec)
    out["status"] = "complete" if rc == 0 else "pending"
    out["upgrade_tries"] = prev.get("upgrade_tries", 0) + 1
    if rc != 0:
        out["note"] = "not complete yet (ots upgrade exit %d)" % rc
    else:
        out.pop("note", None)
    return out


def _do_site(r, d, ots_status):
    """(method status, why)"""
    sdir = anchor_site_dir(r.o.prod_data)
    path = sdir + "/seals.json"
    doc = None
    if os.path.exists(path):
        doc, _ = json_io.read_json(path)
        if not isinstance(doc, dict) or doc.get("schema", "") != "audit_seals/1":
            why = path + " is not an audit_seals/1 file"
            return {"status": "failed", "error": why}, why
    if not isinstance(doc, dict):
        doc = {"schema": "audit_seals/1", "seals": []}
    entry = {"day": d.day, "seal_sha256": d.seal, "records": d.records, "prev_seal_sha256": d.prev_seal,
             "ots_status": ots_status}
    found = changed = False
    for e in doc["seals"]:
        if e.get("day", "") != d.day:
            continue
        found = True
        if e.get("seal_sha256", "") != d.seal:
            why = "seals.json already holds another seal for " + d.day
            return {"status": "failed", "error": why}, why
        if e.get("ots_status", "") != ots_status:
            e["ots_status"] = ots_status
            changed = True
    if not found:
        doc["seals"].append(entry)
        doc["seals"].sort(key=lambda e: e.get("day", ""))
        changed = True
    if changed:
        ok, w = json_io.atomic_write(path, json_io.dump1(doc) + "\n")
        if not ok:
            why = "cannot write " + path + ": " + w
            return {"status": "failed", "error": why}, why
    seal = _seal_path(r.o.prod_data, d.day)
    _copy_if_changed(seal, sdir + "/" + d.day + ".seal")
    if os.path.exists(seal + ".ots"):
        _copy_if_changed(seal + ".ots", sdir + "/" + d.day + ".seal.ots")
    return {"status": "ok", "ots_status": ots_status, "at": cal.et_iso(r.o.now)}, ""


def _do_git(r, d, prev):
    out = dict(prev)
    out["at"] = cal.et_iso(r.o.now)
    out.pop("error", None)

    def failed(w):
        out["status"] = "failed"
        out["error"] = w
        return out
    c = r.cfg
    if r.o.runner is None:
        return failed(NO_PROCESS)
    if c.signing_key and not os.path.exists(c.signing_key):
        return failed("signing is on but the signing key " + c.signing_key +
                      " is missing (no key is made: set one up or clear signing_key)")
    if not os.path.exists(os.path.join(c.git_repo, ".git")):
        return failed(c.git_repo + " is not a git repository (git init it first)")
    f = os.path.join(c.git_repo, c.git_file)
    text = json_io.read_text(f) or ""
    have = False
    for line in text.split("\n"):
        if not line.startswith(d.day + " "):
            continue
        if line != d.line():
            return failed(c.git_file + " already holds another line for " + d.day)
        have = True
    if not have:
        if text and not text.endswith("\n"):
            text += "\n"
        text += d.line() + "\n"
        ok, w = json_io.atomic_write(f, text)
        if not ok:
            return failed("cannot write " + f + ": " + w)
    seal = _seal_path(r.o.prod_data, d.day)
    pdir = os.path.join(c.git_repo, "proofs")
    add = [c.git_file, "proofs/" + d.day + ".seal"]
    _copy_if_changed(seal, pdir + "/" + d.day + ".seal")
    if os.path.exists(seal + ".ots"):
        _copy_if_changed(seal + ".ots", pdir + "/" + d.day + ".seal.ots")
        add.append("proofs/" + d.day + ".seal.ots")
    rc, o, err = r.call(_git_base(c) + ["add", "--"] + add, c.git_timeout_sec)
    if rc != 0:
        return failed("git add exit %d" % rc + (" (" + err + ")" if err else ""))
    rc, o, err = r.call(_git_base(c) + ["diff", "--cached", "--quiet"], c.git_timeout_sec)
    committed = False
    if rc == 1:
        st = out.get("status", "")
        rc, o, err = r.call(git_commit_argv(c, ("audit seal proof " if st == "committed" else "audit seal ") + d.day),
                            c.git_timeout_sec)
        if rc != 0:
            return failed("git commit exit %d" % rc + (" (" + err + ")" if err else "") + (": " + _trim_out(o) if o else ""))
        committed = True
    elif rc != 0:
        return failed("git diff exit %d" % rc)
    rc, o, err = r.call(_git_base(c) + ["rev-parse", "HEAD"], c.git_timeout_sec)
    if rc == 0:
        out["commit"] = _trim_out(o)
    out["status"] = "committed"
    out["signed"] = bool(c.signing_key)
    if c.push:
        pushed = dict(out.get("pushed") or {})
        for rem in c.remotes:
            if not committed and pushed.get(rem, "") == "ok":
                continue
            prc, o, err = r.call(_git_base(c) + ["push", "-q", rem, "HEAD"], c.git_timeout_sec)
            pushed[rem] = "ok" if prc == 0 else "failed: exit %d" % prc
        out["pushed"] = dict(sorted(pushed.items()))
        for k in sorted(pushed):
            if pushed[k] != "ok":
                return failed("push to " + k + " " + pushed[k])
    return out


def _day_done(c, ds):
    m = ds.get("methods") or {}
    if c.ots and _mstatus(ds, "opentimestamps") != "complete":
        return False
    if c.site and (_mstatus(ds, "site") != "ok" or m["site"].get("ots_status", "") != ("complete" if c.ots else "none")):
        return False
    if c.git:
        if _mstatus(ds, "git") != "committed":
            return False
        if c.ots and m["git"].get("ots_status", "") != "complete":
            return False
        if c.push:
            for rem in c.remotes:
                if (m["git"].get("pushed") or {}).get(rem, "") != "ok":
                    return False
    return True


def _raise_once(r, ds, day, why):
    if ds.get("alerted", False):
        return
    ds["alerted"] = True
    try:
        AlertLog(os.path.join(r.o.prod_data, "var", "alerts.jsonl")).raise_(
            "audit_anchor:" + day, "warn",
            "audit anchoring of " + day + " failed: " + why + " (retried each run; trading goes on)", r.o.now)
    except Exception:
        pass


def _anchor_one(r, day):
    import copy
    d = read_day_seal(os.path.join(r.o.prod_data, "audit"), day)
    ds = _day_status(r.status, day)

    def fail(w):
        r.res.lines.append("FAIL " + day + ": " + w)
        _raise_once(r, ds, day, w)
        return False
    if not d.ok:
        return fail(d.why)
    if "seal_sha256" in ds and ds["seal_sha256"] != d.seal:
        return fail("the day's seal is " + d.seal + " but " + ds["seal_sha256"] +
                    " was anchored: the day file was rewritten")
    seal = _seal_path(r.o.prod_data, day)
    have = json_io.read_text(seal)
    if have is not None:
        if have != d.line() + "\n":
            return fail("the stored seal file " + seal + " differs from the day's seal")
    else:
        ok, w = json_io.atomic_write(seal, d.line() + "\n")
        if not ok:
            r.res.lines.append("FAIL " + day + ": cannot write " + seal + ": " + w)
            _raise_once(r, ds, day, w)
            return False
    before = copy.deepcopy(ds)
    ds["seal_sha256"] = d.seal
    ds["records"] = d.records
    ds["prev_seal_sha256"] = d.prev_seal
    ds.setdefault("anchored", cal.et_iso(r.o.now))
    ds.setdefault("methods", {})
    fails = []
    ots_status = "none"
    if r.cfg.ots:
        m = _do_ots(r, d, ds["methods"].get("opentimestamps", {}))
        ds["methods"]["opentimestamps"] = m
        ots_status = m.get("status", "")
        if ots_status == "failed":
            fails.append("opentimestamps: " + m.get("error", ""))
    if r.cfg.site:
        m, w = _do_site(r, d, ots_status)
        ds["methods"]["site"] = m
        if m.get("status", "") != "ok":
            fails.append("site: " + w)
    if r.cfg.git:
        m = _do_git(r, d, ds["methods"].get("git", {}))
        if m.get("status", "") == "committed":
            m["ots_status"] = ots_status
        ds["methods"]["git"] = m
        if m.get("status", "") != "committed":
            fails.append("git: " + m.get("error", ""))
    summ = {}
    changed = False
    bm = before.get("methods") or {}
    for k in sorted(ds["methods"]):
        v = ds["methods"][k]
        s = v.get("status", "")
        summ[k] = s
        if k not in bm or bm[k].get("status", "") != s or bm[k].get("ots_status", "") != v.get("ots_status", ""):
            changed = True
    if changed:
        ev.anchor_event({"day": day, "seal_sha256": d.seal, "records": d.records, "prev_seal_sha256": d.prev_seal,
                         "methods": summ}, r.o.now)
    txt = ", ".join(k + " " + summ[k] for k in sorted(summ))
    if not fails:
        ds["alerted"] = False
        r.res.lines.append("anchored " + day + " " + d.seal + ": " + txt)
        return True
    r.res.lines.append("FAIL " + day + ": " + fails[0] + " (" + txt + ")")
    _raise_once(r, ds, day, fails[0])
    return False


def run_anchor(o):
    """osa audit anchor [--day D]. Seals the days before today first. Emits audit_anchor events through the
    installed sink (the caller installs it)."""
    r = _Run(o)
    r.cfg, why = read_anchor_config(o.prod_data)
    if why:
        r.res.ok = False
        r.res.failures = 1
        r.res.lines.append("FAIL " + why)
        return r.res
    if not r.cfg.on():
        r.res.off = True
        r.res.lines.append("anchoring is off (etc/audit_anchor.json enabled false)" if r.cfg.present
                           else "anchoring is off (no etc/audit_anchor.json)")
        return r.res
    adir = os.path.join(o.prod_data, "audit")
    today = cal.iso(cal.to_et(o.now).date)
    JsonlChainSink(ChainOptions(adir, os.path.join(o.prod_data, "var", "alerts.jsonl"),
                                clock=lambda: o.now)).seal_before(today)
    st, _ = json_io.read_json(anchor_status_path(o.prod_data))
    r.status = st if isinstance(st, dict) else {}
    r.status["schema"] = "audit_anchor_status/1"
    days = []
    if o.day:
        days.append(o.day)
    else:
        for d in audit_days(adir):
            try:
                size = os.path.getsize(os.path.join(adir, d + ".jsonl"))
            except OSError:
                size = 0
            if d >= today or size == 0:
                continue
            ds = (r.status.get("days") or {}).get(d, {})
            if "methods" not in ds or not _day_done(r.cfg, ds):
                days.append(d)
    for d in days:
        if not _anchor_one(r, d):
            r.res.failures += 1
    r.res.ok = r.res.failures == 0
    r.status["updated"] = cal.et_iso(o.now)
    r.status["last_run"] = {"time": cal.et_iso(o.now), "days": days, "failures": r.res.failures}
    ok, w = json_io.atomic_write(anchor_status_path(o.prod_data), json_io.dump1(r.status) + "\n")
    if not ok:
        r.res.ok = False
        r.res.lines.append("FAIL cannot write the status file: " + w)
    if not days:
        r.res.lines.append("nothing to anchor: every sealed day is anchored")
    return r.res


def verify_anchor(o):
    """osa audit anchor-verify --day D: the day's seal recomputed from its file against every stored proof."""
    r = _Run(o)
    res = r.res

    def bad(w):
        res.ok = False
        res.failures += 1
        res.lines.append("CHANGED " + o.day + ": " + w)
    r.cfg, _ = read_anchor_config(o.prod_data)
    d = read_day_seal(os.path.join(o.prod_data, "audit"), o.day)
    if not d.ok:
        bad(d.why)
        return res
    seal = _seal_path(o.prod_data, o.day)
    have = json_io.read_text(seal)
    if have is None:
        res.ok = False
        res.failures += 1
        res.lines.append("NOT ANCHORED " + o.day + ": no " + seal)
        return res
    if have != d.line() + "\n":
        bad("the day's seal now is '" + d.line() + "' but '" + _trim_out(have) + "' was anchored")
    else:
        res.lines.append("seal file: matches " + d.seal)
    st, _ = json_io.read_json(anchor_status_path(o.prod_data))
    if isinstance(st, dict) and o.day in (st.get("days") or {}):
        if st["days"][o.day].get("seal_sha256", "") != d.seal:
            bad("the status file anchored " + st["days"][o.day].get("seal_sha256", ""))
        else:
            res.lines.append("status file: matches")
    if os.path.exists(seal + ".ots"):
        dg = ots_file_digest(seal + ".ots")
        if dg != sha256_hex(d.line() + "\n"):
            bad("the OpenTimestamps proof commits to " + (dg or "nothing readable") + ", not to the day's seal line")
        else:
            res.lines.append("ots proof: commits to the seal line")
        if o.ots_verify:
            rc, out, err = r.call([r.cfg.ots_command, "verify", seal + ".ots"], r.cfg.ots_timeout_sec)
            if rc != 0:
                bad("ots verify failed: " + _trim_out(out or err))
            else:
                res.lines.append("ots verify: OK")
    site, _ = json_io.read_json(anchor_site_dir(o.prod_data) + "/seals.json")
    if isinstance(site, dict):
        for e in site.get("seals", []):
            if e.get("day", "") == o.day:
                if e.get("seal_sha256", "") != d.seal:
                    bad("the site's seals.json holds " + e.get("seal_sha256", ""))
                else:
                    res.lines.append("site seals.json: matches")
    if r.cfg.git:
        rc, out, err = r.call(_git_base(r.cfg) + ["show", "HEAD:" + r.cfg.git_file], r.cfg.git_timeout_sec)
        if rc != 0:
            bad("git: no committed " + r.cfg.git_file + " in " + r.cfg.git_repo)
        else:
            found = False
            for line in out.split("\n"):
                if line.startswith(o.day + " "):
                    found = True
                    if line != d.line():
                        bad("the git repo's committed line is '" + line + "'")
                    else:
                        res.lines.append("git committed line: matches")
            if not found:
                bad("no committed line for the day in " + r.cfg.git_repo + "/" + r.cfg.git_file)
    return res


def check_anchor_files(prod_data, day):
    """For `osa audit verify`: files only, no process. "" = fine or not anchored; else why."""
    seal = _seal_path(prod_data, day)
    cfg, _ = read_anchor_config(prod_data)
    gline = ""
    if cfg.git:
        for line in (json_io.read_text(os.path.join(cfg.git_repo, cfg.git_file)) or "").split("\n"):
            if line.startswith(day + " "):
                gline = line
    have = json_io.read_text(seal)
    if have is None and not gline:
        return ""
    d = read_day_seal(os.path.join(prod_data, "audit"), day)
    if not d.ok:
        return "anchored but " + d.why
    if have is not None and have != d.line() + "\n":
        return "the anchored seal (" + seal + ") differs from the day's seal " + d.seal
    if gline and gline != d.line():
        return "the git anchor line (" + cfg.git_file + ") differs from the day's seal " + d.seal
    return ""
