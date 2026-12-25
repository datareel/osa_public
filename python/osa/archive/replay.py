# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""replay: the replay archive, the engine's run-input part of it (runs, trim, pack, cap) with its retention rules.

It reads the stock project's data root ($OSA_PUBLIC_OSA_DATA, read only, optional) and the twin's
($OSA_PUBLIC_DATA), and writes only under $OSA_PUBLIC_ARCHIVE/replay (required: the twin never guesses a
folder) plus the .archived marker in the twin's own driver folders. It never deletes, moves or changes a source file.
Archived files are read only and may be hard links. Only `trim`, `pack` and `cap` remove anything, and only inside
replay/sip_run_inputs, replay/<YYYY>/... and replay/.work; every removal is a line in replay/copy.log.

A DRY RUN IS THE DEFAULT here: nothing changes without --run (the engine's script changes things unless --dry-run).
The dry run prints what would be done, word for word as the engine's --dry-run does.

  runs  [--run] [--min-age-min N]
      every SIP run-input stamp of the stock project's production root and of its cores a twin core ports (the
      osa_core of the repo's cores/*/core.json, plus retention.json extra_cores), and the twin's own (core "v2" /
      "v2_<core>") -> replay/sip_run_inputs/<YYYYMMDD>/<core>/<stamp>/ + SHA256SUMS + .done, with expected/: the
      stock project's archived lists of that run (screeners/sip/reports/archive/<name>_<stamp>.csv). A stamp with a
      file changed in the last N minutes (default 2) waits. Identical files of a day are hard-linked. A twin stamp
      gets .archived in its own folder (the twin's sip gather prunes only marked stamps).
  trim  [--day YYYYMMDD] [--run]     the retention rule on the unpacked closed days; marks a trimmed day .trimmed
  pack  [--day YYYYMMDD] [--run]     each trimmed closed day -> replay/<YYYY>/<MM>/<DD>/sip_run_inputs/
                                     <core>.t<tier>.tar.gz after every stamp's SHA256SUMS checks and a read-back
                                     file count; then the unpacked day is removed
  cap   [--run]                      the tiers by age (repack t1 -> t2, drop at tier 3) and the size cap: over
                                     cap_gb the oldest packed days move one tier down (never the last
                                     protect_trading_days); a hit writes replay/CAP_HIT and a copy.log line
  nightly [--run]                    trim, pack, cap
  status                             days, stamps, packed core-days; paused / cap hit

A day is closed when it is before today (US Eastern), or today after close_after (default 20:10).
replay/retention.json (replay_retention/1; missing = the defaults; a bad file = refused, exit 2):
  tier 1 (age 1..tier1_trading_days, 30): the sets a core traded from + one per spacing_min (30) per core + the
                                          day's last set
  tier 2 (..tier2_trading_days, 252):     the sets a core traded from + the day's last set
  tier 3 (older):                         no SIP run-input sets
  cap_gb 150, protect_trading_days 20.
  traded from: for each decision of the core's ledgers (events in decision_events) and each AI plan file
  (agent/<day>/trade_plan_<YYYYMMDD_HHMMSS>.json), the newest stamp at or before the decision time and the one
  before it. Cores no twin core ports: every archived set is removable. Ages count weekdays, as the engine counts.
Every written pack gets a line in replay/<YYYY>/<MM>/<DD>/MANIFEST.tsv: sha256, bytes, archived path, files=N tier=T,
source path, UTC stamp, the twin's version. Below OSA_PUBLIC_ARCHIVE_MIN_FREE_GB (default 100) free nothing is
written and replay/PAUSED_LOW_DISK is made. Tests: OSA_PUBLIC_ARCHIVE_TODAY=YYYY-MM-DD,
OSA_PUBLIC_ARCHIVE_NOW=HH:MM. Exit: 0 done, 1 something failed, 2 refused."""
import datetime
import fcntl
import glob
import gzip
import hashlib
import json
import os
import re
import shutil
import stat
import sys
import tarfile
import time

from osa.calendar import market as cal

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
PROG = "osa_services archive"
COMMANDS = ("runs", "trim", "pack", "cap", "nightly", "status")
USAGE = ("usage: osa_services archive runs|trim|pack|cap|nightly|status [--run] [--dry-run] [--day D] "
         "[--min-age-min N]")
STAMP_RX = re.compile(r"^[0-9]{8}_[0-9]{6}$")
DAY8_RX = re.compile(r"^[0-9]{8}$")
HM_RX = re.compile(r"^[0-2][0-9]:[0-5][0-9]$")
NAME_RX = re.compile(r"^[A-Za-z0-9_]+$")
EVENT_RX = re.compile(r"^[a-z0-9_]+$")
DEFAULT_EVENTS = ("placed replaced cancel_requested stop_level exit_mode exit_trail plan_exit flattened ext_stop "
                  "entry_expired entry_broken virtual_edge_fill session_end_fill overnight_carry macro_cancel "
                  "low_bounce").split()
RET_KEYS = {"schema", "close_after", "spacing_min", "tier1_trading_days", "tier2_trading_days", "cap_gb",
            "protect_trading_days", "extra_cores", "decision_events", "note"}
LEDGERS = os.path.join("trading", "webull")   # no-feeds-ok: the stock project's ledger folder (a file read)
PACK_EXT = ".tar.gz"                          # the engine packs .tar.zst; the twin has the standard library only


class Refused(Exception):
    pass


def _real(p):
    return os.path.realpath(os.path.abspath(p))


def _inside(p, root):
    return p == root or p.startswith(root.rstrip("/") + "/")


def _iso_local():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def _sha_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def _dirs_glob(pattern):
    """The bash glob `pattern` (sorted as bash sorts plain names), folders only."""
    return [d for d in sorted(glob.glob(pattern)) if os.path.isdir(d)]


def _walk_entries(top):
    """Every path under top (top included), links not followed."""
    yield top
    for dp, dns, fns in os.walk(top):
        for n in dns + fns:
            yield os.path.join(dp, n)


def du_blocks(paths):
    """du -s[c] --block-size=1M: allocated bytes (hard links once over all paths), rounded up to MiB."""
    seen, total = set(), 0
    for top in paths:
        for p in _walk_entries(top):
            try:
                st = os.lstat(p)
            except OSError:
                continue
            if st.st_nlink > 1 and not stat.S_ISDIR(st.st_mode):
                if (st.st_dev, st.st_ino) in seen:
                    continue
                seen.add((st.st_dev, st.st_ino))
            total += st.st_blocks * 512
    return -(-total // 1048576)


def du_bytes(top):
    """du -sb: apparent bytes of everything under top (hard links once); 0 when top is missing."""
    if not os.path.lexists(top):
        return 0
    seen, total = set(), 0
    for p in _walk_entries(top):
        try:
            st = os.lstat(p)
        except OSError:
            continue
        if st.st_nlink > 1 and not stat.S_ISDIR(st.st_mode):
            if (st.st_dev, st.st_ino) in seen:
                continue
            seen.add((st.st_dev, st.st_ino))
        total += st.st_size
    return total


def bdays(day8, today):
    """Weekdays after day8 (YYYYMMDD) up to and including today (YYYY-MM-DD): the engine's age count."""
    a = cal.days_from_civil(cal.Date(int(day8[:4]), int(day8[4:6]), int(day8[6:8])))
    b = cal.days_from_civil(cal.parse_date(today))
    n = b - a
    if n <= 0:
        return 0
    dow = cal.weekday(cal.Date(int(day8[:4]), int(day8[4:6]), int(day8[6:8])))   # 0 = Sunday
    dow = 7 if dow == 0 else dow                                                   # date +%u: 1 = Monday .. 7
    w, r = n // 7 * 5, n % 7
    for i in range(1, r + 1):
        if (dow - 1 + i) % 7 + 1 <= 5:
            w += 1
    return w


def keepset(tier, stamps, decisions, spacing):
    """The stamps to keep of one core-day (sorted names in, names out in order): the last set; for each decision
    time the newest set at or before it and the one before; tier 1 also the first set of each spacing bucket."""
    t = [x for x in decisions if re.match(r"^[0-9]{6}$", x)]
    n = len(stamps)
    if n == 0 or tier >= 3:
        return []
    h = [s[9:15] for s in stamps]
    k = [False] * n
    k[n - 1] = True
    for tj in t:
        i = -1
        for x in range(n):
            if h[x] <= tj:
                i = x
        if i >= 0:
            k[i] = True
            if i > 0:
                k[i - 1] = True
    if tier == 1:
        last = -1
        for x in range(n):
            b = (int(h[x][:2]) * 60 + int(h[x][2:4])) // spacing
            if b != last:
                k[x] = True
                last = b
    return [stamps[x] for x in range(n) if k[x]]


def load_retention(path):
    """-> dict of the rules (the defaults when the file is missing); raises Refused on a bad file."""
    r = {"close_after": "20:10", "spacing_min": 30, "tier1_trading_days": 30, "tier2_trading_days": 252,
         "cap_gb": 150, "protect_trading_days": 20, "extra_cores": [], "decision_events": list(DEFAULT_EVENTS)}
    if not os.path.isfile(path):
        return r
    bad = "refused: %s is not a valid replay_retention/1 file (keys, kinds, ranges)" % path
    try:
        with open(path, encoding="utf-8") as f:
            j = json.load(f)
    except (OSError, ValueError):
        raise Refused(bad)
    if not isinstance(j, dict) or j.get("schema") != "replay_retention/1" or set(j) - RET_KEYS:
        raise Refused(bad)

    def val(k):
        v = j.get(k)
        return r[k] if v is None or v is False else v

    def whole(k, lo, hi):
        v = val(k)
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v != int(v) or not lo <= v <= hi:
            raise Refused(bad)
        return int(v)

    ca = val("close_after")
    if not isinstance(ca, str) or not HM_RX.match(ca):
        raise Refused(bad)
    out = {"close_after": ca, "spacing_min": whole("spacing_min", 1, 390),
           "tier1_trading_days": whole("tier1_trading_days", 1, 5000),
           "tier2_trading_days": whole("tier2_trading_days", 1, 5000), "cap_gb": whole("cap_gb", 1, 100000),
           "protect_trading_days": whole("protect_trading_days", 0, 5000)}
    for k, rx in (("extra_cores", NAME_RX), ("decision_events", EVENT_RX)):
        v = val(k)
        if v is True or not isinstance(v, list) or not all(isinstance(x, str) and rx.search(x) for x in v):
            raise Refused(bad)
    out["extra_cores"] = list(val("extra_cores"))
    ev = val("decision_events")
    out["decision_events"] = list(ev) if ev else list(DEFAULT_EVENTS)
    if out["tier2_trading_days"] < out["tier1_trading_days"]:
        raise Refused("refused: tier2_trading_days < tier1_trading_days in %s" % path)
    return out


def _version(repo):
    try:
        with open(os.path.join(repo, "version.txt"), encoding="utf-8") as f:
            return f.read().strip() or "unknown"
    except OSError:
        return "unknown"


class Archive:
    """One run of one command. env: the environment (the roots, the test clock); out / err: the streams."""

    def __init__(self, cmd, dry=True, min_age=2, day_arg="", env=None, repo=REPO, out=None, err=None):
        self.cmd, self.dry, self.min_age, self.day_arg = cmd, dry, min_age, day_arg
        self.env = os.environ if env is None else env
        self.repo, self.out, self.err = repo, out or sys.stdout, err or sys.stderr
        self.bad = 0
        self._lock = None

    # ---- output ----
    def say(self, msg):
        self.out.write("%s: %s\n" % (self.cmd, msg))

    def fail(self, msg):
        self.err.write("%s: %s\n" % (self.cmd, msg))
        self.bad = 1

    def log(self, msg):
        with open(os.path.join(self.arc, "copy.log"), "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (_iso_local(), msg))

    # ---- setup ----
    def setup(self):
        env = self.env
        self.osa = ""
        o = env.get("OSA_PUBLIC_OSA_DATA", "")
        if o:
            if not o.startswith("/"):
                raise Refused("OSA_PUBLIC_OSA_DATA must be an absolute path")
            if not os.path.isdir(o):
                raise Refused("OSA_PUBLIC_OSA_DATA is not a folder: " + o)
            self.osa = _real(o)
        self.prod_root = ""
        v = env.get("OSA_PUBLIC_DATA", "")
        if v and os.path.isdir(v):
            self.prod_root = _real(v)
        base = env.get("OSA_PUBLIC_ARCHIVE", "")
        if not base:
            raise Refused("OSA_PUBLIC_ARCHIVE is not set (the archive folder; the twin never guesses one)")
        if not base.startswith("/"):
            raise Refused("OSA_PUBLIC_ARCHIVE must be an absolute path")
        self.base = _real(base)
        self.arc = self.base + "/replay"
        roots = [self.osa, self.prod_root]
        od = env.get("OSA_PUBLIC_OOA_DATA", "")
        if od and od.startswith("/"):
            roots.append(_real(od))
        for r in roots:
            if not r:
                continue
            if _inside(self.arc, r):
                raise Refused("the archive (%s) is inside a data root (%s)" % (self.arc, r))
            if _inside(r, self.arc):
                raise Refused("a data root (%s) is inside the archive (%s)" % (r, self.arc))
        home = env.get("HOME", "")
        if self.arc == "/" or (home and self.arc == _real(home)):
            raise Refused("bad archive folder: " + self.arc)
        if not self.dry and self.cmd != "status":
            try:
                os.makedirs(self.arc, exist_ok=True)
            except OSError:
                raise Refused("cannot create " + self.arc)
        et = cal.to_et(int(time.time()))
        self.today = env.get("OSA_PUBLIC_ARCHIVE_TODAY", "") or "%04d-%02d-%02d" % (et.date.y, et.date.m, et.date.d)
        if not re.match(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$", self.today) or cal.parse_date(self.today) is None:
            raise Refused("bad OSA_PUBLIC_ARCHIVE_TODAY: " + self.today)
        self.now_hm = env.get("OSA_PUBLIC_ARCHIVE_NOW", "") or "%02d:%02d" % (et.minute // 60, et.minute % 60)
        if not HM_RX.match(self.now_hm):
            raise Refused("bad OSA_PUBLIC_ARCHIVE_NOW: " + self.now_hm)
        mf = env.get("OSA_PUBLIC_ARCHIVE_MIN_FREE_GB", "100")
        if not re.match(r"^[0-9]{1,5}$", mf):
            raise Refused("bad OSA_PUBLIC_ARCHIVE_MIN_FREE_GB: " + mf)
        self.min_free = int(mf)
        self.stamp_now = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        self.version = _version(self.repo)
        self.R = load_retention(os.path.join(self.arc, "retention.json"))
        self.mapped_set = {"production"} | set(self.R["extra_cores"])
        for f in sorted(glob.glob(os.path.join(self.repo, "cores", "*", "core.json"))):
            try:
                with open(f, encoding="utf-8") as fh:
                    c = json.load(fh).get("osa_core")
            except (OSError, ValueError, AttributeError):
                continue
            if isinstance(c, str) and c:
                self.mapped_set.add(c)
        if not self.dry and self.cmd != "status":
            self._lock = open(os.path.join(self.arc, ".lock"), "w")
            try:
                fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise Refused("another archive run holds %s/.lock" % self.arc)
            sv = os.statvfs(self.arc)
            free_gb = sv.f_bavail * sv.f_frsize // 1024 // 1048576
            if free_gb < self.min_free:
                open(os.path.join(self.arc, "PAUSED_LOW_DISK"), "a").close()
                self.err.write("%s: PAUSED: %dG free < %dG (nothing written)\n" % (PROG, free_gb, self.min_free))
                return False
            try:
                os.remove(os.path.join(self.arc, "PAUSED_LOW_DISK"))
            except FileNotFoundError:
                pass
        return True

    def mapped(self, core):
        return core in self.mapped_set or core == "v2" or core.startswith("v2_")

    def daydir(self, day):
        d = day.replace("-", "")
        return "%s/%s/%s/%s" % (self.arc, d[:4], d[4:6], d[6:8])

    def closed(self, day8):
        t8 = self.today.replace("-", "")
        return day8 < t8 or (day8 == t8 and not self.now_hm < self.R["close_after"])

    def tier_of(self, day8):
        a = bdays(day8, self.today)
        return 1 if a <= self.R["tier1_trading_days"] else 2 if a <= self.R["tier2_trading_days"] else 3

    def arm(self, p):
        """Remove an archive path: only under replay/sip_run_inputs, replay/<YYYY>/ or replay/.work."""
        r = _real(p)
        ok = (r.startswith(self.arc + "/sip_run_inputs/") or r.startswith(self.arc + "/.work/")
              or re.match(re.escape(self.arc) + r"/2[0-9]{3}/.", r))
        if not ok:
            self.err.write("refused removal outside the archive: %s\n" % p)
            return False
        try:
            if os.path.isdir(r) and not os.path.islink(r):
                for dp, dns, _ in os.walk(r):
                    for n in [dp] + [os.path.join(dp, x) for x in dns]:
                        if not os.path.islink(n):
                            os.chmod(n, os.lstat(n).st_mode | stat.S_IWUSR | stat.S_IXUSR | stat.S_IRUSR)
                shutil.rmtree(r)
            else:
                os.remove(r)
        except OSError:
            return False
        return True

    def manifest(self, dd, f, src_sha, src_rel):
        line = "\t".join((_sha_file(f), str(os.path.getsize(f)), f[len(self.arc) + 1:], src_sha, src_rel,
                          self.stamp_now, self.version))
        with open(os.path.join(dd, "MANIFEST.tsv"), "a", encoding="utf-8") as fh:
            fh.write(line + "\n")

    # ---- runs ----
    def _copy_set(self, src, dst):
        """rsync -a --no-links --exclude=.archived: files and folders with modes and times, links left out."""
        os.makedirs(dst, exist_ok=True)
        dirs = []
        for dp, dns, fns in os.walk(src):
            dns[:] = sorted(n for n in dns if n != ".archived" and not os.path.islink(os.path.join(dp, n)))
            rel = os.path.relpath(dp, src)
            tdir = dst if rel == "." else os.path.join(dst, rel)
            os.makedirs(tdir, exist_ok=True)
            dirs.append((dp, tdir))
            for n in sorted(fns):
                p = os.path.join(dp, n)
                if n == ".archived" or os.path.islink(p) or not os.path.isfile(p):
                    continue
                shutil.copy2(p, os.path.join(tdir, n))
        for s, t in reversed(dirs):
            shutil.copystat(s, t)

    def _sha256sums(self, out):
        names = []
        for dp, dns, fns in os.walk(out):
            for n in fns:
                p = os.path.join(dp, n)
                if n in (".done", "SHA256SUMS") or os.path.islink(p):
                    continue
                names.append("./" + os.path.relpath(p, out))
        names.sort(key=lambda s: s.encode("utf-8", "surrogateescape"))
        with open(os.path.join(out, "SHA256SUMS"), "w", encoding="utf-8") as f:
            for n in names:
                f.write("%s  %s\n" % (_sha_file(os.path.join(out, n[2:])), n))

    def _fresh(self, s):
        cut = time.time() - self.min_age * 60
        for dp, _, fns in os.walk(s):
            for n in fns:
                try:
                    st = os.lstat(os.path.join(dp, n))
                except OSError:
                    continue
                if stat.S_ISREG(st.st_mode) and st.st_mtime > cut:
                    return True
        return False

    def _hardlink_day(self, top):
        """hardlink -c: identical files of a day become one file."""
        first = {}
        for dp, _, fns in os.walk(top):
            for n in sorted(fns):
                p = os.path.join(dp, n)
                if os.path.islink(p) or not os.path.isfile(p):
                    continue
                key = (os.path.getsize(p), _sha_file(p))
                if key not in first:
                    first[key] = p
                    continue
                a, b = os.stat(first[key]), os.stat(p)
                if (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino):
                    continue
                tmp = p + ".hl.partial"
                try:
                    os.link(first[key], tmp)
                    os.replace(tmp, p)
                except OSError:
                    if os.path.lexists(tmp):
                        os.remove(tmp)

    def do_runs(self):
        srcs = []
        for who, root in (("osa", self.osa), ("v2", self.prod_root)):
            if not root:
                continue
            for d in [root + "/var/osa_sip_run_cpp/driver"] + sorted(glob.glob(root + "/cores/*/var/osa_sip_run_cpp/driver")):
                if os.path.isdir(d):
                    srcs.append((who, root, d))
        touched = set()
        for who, root, d in srcs:
            if who == "v2" and not _inside(_real(d), root):
                continue   # a driver folder that is a link out of the twin's data: never marked
            rel = d[len(root) + 1:]
            core = rel.split("/")[1] if rel.startswith("cores/") else "production"
            if who == "v2":
                core = "v2" if core == "production" else "v2_" + core
            if not self.mapped(core):
                continue
            for s in sorted(glob.glob(d + "/2*")):
                if not os.path.isdir(s) or os.path.islink(s):
                    continue
                st = os.path.basename(s)
                if not STAMP_RX.match(st):
                    continue
                day = st[:8]
                out = "%s/sip_run_inputs/%s/%s/%s" % (self.arc, day, core, st)
                if (os.path.lexists("%s/sip_run_inputs/%s/.trimmed" % (self.arc, day))
                        or os.path.isdir(self.daydir(day) + "/sip_run_inputs")) and not os.path.isfile(out + "/.done"):
                    continue
                if os.path.isfile(out + "/.done"):
                    if who == "v2" and not os.path.lexists(s + "/.archived") and not self.dry:
                        open(s + "/.archived", "w").close()
                    continue
                if self._fresh(s):
                    continue
                if self.dry:
                    self.say("would copy %s %s" % (core, st))
                    continue
                try:
                    self._copy_set(s, out)
                    xa = d[: -len("/var/osa_sip_run_cpp/driver")] + "/screeners/sip/reports/archive"
                    for x in sorted(glob.glob("%s/*_%s.csv" % (xa, st))):
                        if os.path.isfile(x):
                            os.makedirs(out + "/expected", exist_ok=True)
                            shutil.copy2(x, out + "/expected/")
                    self._sha256sums(out)
                    with open(out + "/.done", "w", encoding="utf-8") as f:
                        f.write(_iso_local() + "\n")
                except OSError:
                    self.fail("cannot copy " + s)
                    continue
                if who == "v2":
                    open(s + "/.archived", "w").close()
                self.say("copied %s %s" % (core, st))
                touched.add(day)
        if not self.dry:
            for day in sorted(touched):
                top = "%s/sip_run_inputs/%s" % (self.arc, day)
                self._hardlink_day(top)
                for dp, _, fns in os.walk(top):
                    for n in fns:
                        p = os.path.join(dp, n)
                        if os.path.islink(p):
                            continue
                        m = os.lstat(p).st_mode
                        if m & 0o222:
                            os.chmod(p, m & ~0o222)

    # ---- trim ----
    def decisions(self, day8, core):
        """The core's decision times of a day (HHMMSS): ledger events in decision_events and AI plan files."""
        if core == "v2" or core.startswith("v2_") or not self.osa:
            return []
        dd = "%s-%s-%s" % (day8[:4], day8[4:6], day8[6:8])
        root = self.osa if core == "production" else self.osa + "/cores/" + core
        evs = set(self.R["decision_events"])
        out = []
        for f in sorted(glob.glob("%s/%s/*/%s*.jsonl" % (root, LEDGERS, dd))):
            if not os.path.isfile(f):
                continue
            try:
                with open(f, encoding="utf-8", errors="surrogateescape") as fh:
                    for line in fh:
                        if not line.strip():
                            continue
                        try:
                            j = json.loads(line)
                        except ValueError:
                            break                 # jq stops at the first line it cannot read
                        if not isinstance(j, dict) or not isinstance(j.get("event"), str) or j["event"] not in evs:
                            continue
                        t = j.get("time")
                        t = "" if t is None or t is False else t
                        if not isinstance(t, str):
                            break
                        if t.startswith(dd):
                            out.append(t[11:19].replace(":", ""))
            except OSError:
                continue
        for f in sorted(glob.glob("%s/agent/%s/trade_plan_%s_*.json" % (root, dd, day8))):
            if os.path.isfile(f):
                out.append(os.path.basename(f)[: -len(".json")].rsplit("_", 1)[-1])
        return out

    def _days(self):
        if self.day_arg:
            return [self.day_arg.replace("-", "")]
        return [os.path.basename(d) for d in _dirs_glob(self.arc + "/sip_run_inputs/2*")]

    def do_trim(self):
        if not os.path.isdir(self.arc + "/sip_run_inputs"):
            self.say("no sip_run_inputs")
            return
        for day in self._days():
            top = "%s/sip_run_inputs/%s" % (self.arc, day)
            if not DAY8_RX.match(day) or not os.path.isdir(top):
                self.fail("no sip_run_inputs/" + day)
                continue
            if not self.closed(day):
                self.say("%s is not closed (today %s, now %s, close_after %s): kept whole"
                         % (day, self.today, self.now_hm, self.R["close_after"]))
                continue
            if os.path.lexists(top + "/.trimmed"):
                continue
            tier = self.tier_of(day)
            before = du_blocks([top])
            keepdirs, tot, rem = [], 0, 0
            for d in _dirs_glob(top + "/*"):
                core = os.path.basename(d)
                stamps = sorted(x for x in os.listdir(d) if STAMP_RX.match(x))
                n = len(stamps)
                tot += n
                dec = []
                if not self.mapped(core):
                    keep, why = [], "no osa_prod core ports " + core
                else:
                    dec = sorted(set(self.decisions(day, core)))
                    keep, why = keepset(tier, stamps, dec, self.R["spacing_min"]), "tier %d" % tier
                    if not self.dry and dec and tier < 3:
                        dd = self.daydir(day) + "/sip_run_inputs"
                        os.makedirs(dd, exist_ok=True)
                        df = "%s/%s.decisions.txt" % (dd, core)
                        if not os.path.lexists(df):
                            with open(df, "w", encoding="utf-8") as f:
                                f.write("".join(x + "\n" for x in dec))
                            os.chmod(df, os.stat(df).st_mode & ~0o222)
                kept = len(keep)
                rem += n - kept
                keepdirs += [os.path.join(d, s) for s in keep]
                self.say("%s %s: %d sets, keep %d, remove %d (%s; %d decision times)"
                         % (day, core, n, kept, n - kept, why, len(dec)))
                ks = set(keep)
                for s in stamps:
                    if s in ks:
                        continue
                    if self.dry:
                        self.out.write("  would remove %s/%s/%s\n" % (day, core, s))
                        continue
                    if self.arm(os.path.join(d, s)):
                        self.log("trim removed sip_run_inputs/%s/%s/%s (%s)" % (day, core, s, why))
                    else:
                        self.fail("cannot remove " + os.path.join(d, s))
            after = du_blocks(keepdirs) if keepdirs else 0
            self.say("%s: %d sets -> %d; %d MB -> %d MB unpacked" % (day, tot, tot - rem, before, after))
            if not self.dry:
                with open(top + "/.trimmed", "w", encoding="utf-8") as f:
                    f.write("tier=%d %s\n" % (tier, _iso_local()))

    # ---- pack ----
    def _check_sums(self, sums):
        """sha256sum --quiet -c SHA256SUMS in its folder: True when every listed file matches; each file that does
        not is a line on the standard output, as sha256sum writes it ("<name>: FAILED")."""
        base = os.path.dirname(sums)
        good, ok = 0, True
        try:
            with open(sums, encoding="utf-8", errors="surrogateescape") as f:
                lines = f.read().splitlines()
        except OSError:
            return False
        for line in lines:
            m = re.match(r"^([0-9a-f]{64}) [ *](.+)$", line)
            if not m:
                continue
            good += 1
            p = os.path.join(base, m.group(2))
            try:
                same = _sha_file(p) == m.group(1)
            except OSError:
                self.out.write("%s: FAILED open or read\n" % m.group(2))
                ok = False
                continue
            if not same:
                self.out.write("%s: FAILED\n" % m.group(2))
                ok = False
        return ok and good > 0

    def packone(self, parent, core, target):
        """<target> (tar.gz) of parent/core, names sorted, read back: the file count, or None."""
        src = os.path.join(parent, core)
        n = sum(len(fns) for _, _, fns in os.walk(src))
        part = target + ".partial"
        try:
            with open(part, "wb") as raw:
                with gzip.GzipFile(fileobj=raw, mode="wb", compresslevel=9, mtime=0) as gz:
                    with tarfile.open(fileobj=gz, mode="w", format=tarfile.GNU_FORMAT) as tf:
                        def add(p, arc):
                            tf.add(p, arcname=arc, recursive=False)
                            if os.path.isdir(p) and not os.path.islink(p):
                                for x in sorted(os.listdir(p)):
                                    add(os.path.join(p, x), arc + "/" + x)
                        add(src, core)
            with tarfile.open(part, mode="r:gz") as tf:
                m = sum(1 for x in tf.getmembers() if not x.isdir())
        except (OSError, tarfile.TarError):
            if os.path.lexists(part):
                os.remove(part)
            return None
        if m != n:
            os.remove(part)
            self.err.write("pack of %s holds %d files, the source %d\n" % (core, m, n))
            return None
        os.replace(part, target)
        os.chmod(target, os.stat(target).st_mode & ~0o222)
        return n

    def do_pack(self):
        if not os.path.isdir(self.arc + "/sip_run_inputs"):
            self.say("no sip_run_inputs")
            return
        for day in self._days():
            top = "%s/sip_run_inputs/%s" % (self.arc, day)
            if not os.path.isdir(top):
                self.fail("no sip_run_inputs/" + day)
                continue
            if not self.closed(day):
                self.say("%s is not closed: not packed" % day)
                continue
            if not os.path.isfile(top + "/.trimmed"):
                self.say("%s is not trimmed yet: not packed" % day)
                continue
            tier = 1
            try:
                with open(top + "/.trimmed", encoding="utf-8") as f:
                    m = re.match(r"^tier=([0-9])", f.read())
                    tier = int(m.group(1)) if m else 1
            except OSError:
                pass
            dd = self.daydir(day) + "/sip_run_inputs"
            ok = True
            for dp, _, fns in os.walk(top):
                if "SHA256SUMS" in fns and not self._check_sums(os.path.join(dp, "SHA256SUMS")):
                    self.fail("checksum failed: " + os.path.join(dp, "SHA256SUMS")[len(self.arc) + 1:])
                    ok = False
            if not ok:
                continue
            for d in _dirs_glob(top + "/*"):
                core = os.path.basename(d)
                if not os.listdir(d):
                    continue
                tgt = "%s/%s.t%d%s" % (dd, core, tier, PACK_EXT)
                if os.path.lexists(tgt):
                    self.fail("%s exists: %s/%s not packed" % (tgt, day, core))
                    ok = False
                    continue
                if self.dry:
                    self.say("would pack %s/%s -> %s" % (day, core, tgt[len(self.arc) + 1:]))
                    continue
                os.makedirs(dd, exist_ok=True)
                n = self.packone(top, core, tgt)
                if n is None:
                    self.fail("cannot pack %s/%s" % (day, core))
                    ok = False
                    continue
                self.manifest(self.daydir(day), tgt, "files=%d tier=%d" % (n, tier),
                              "sip_run_inputs/%s/%s" % (day, core))
                self.say("packed %s/%s: %d files, %d bytes" % (day, core, n, os.path.getsize(tgt)))
            if not self.dry and ok:
                if self.arm(top):
                    self.log("pack removed unpacked sip_run_inputs/%s (packed and read back)" % day)
                else:
                    self.fail("cannot remove sip_run_inputs/" + day)

    # ---- cap ----
    def demote(self, f, why):
        name = os.path.basename(f)
        m = re.match(r"^(.*)\.t([0-9])" + re.escape(PACK_EXT) + "$", name)
        core, t = m.group(1), int(m.group(2))
        dd = os.path.dirname(f)
        day = "".join(dd[len(self.arc) + 1:].split("/")[:3])
        rel = f[len(self.arc) + 1:]
        if t >= 2:
            if self.dry:
                self.say("would remove %s (%s: no run-input sets)" % (rel, why))
                return
            if self.arm(f):
                self.log("cap removed %s (%s)" % (rel, why))
                self.say("removed " + rel)
            return
        if self.dry:
            self.say("would repack %s -> %s.t2%s (%s)" % (rel, core, PACK_EXT, why))
            return
        w = "%s/.work/%s.%s" % (self.arc, day, core)
        if os.path.lexists(w):
            self.arm(w)
        try:
            os.makedirs(w)
            with tarfile.open(f, mode="r:gz") as tf:
                for x in tf.getmembers():
                    if x.issym() or x.islnk() or x.name.startswith("/") or ".." in x.name.split("/"):
                        raise tarfile.TarError("unsafe member " + x.name)
                if hasattr(tarfile, "data_filter"):
                    tf.extractall(w, filter="data")
                else:
                    tf.extractall(w)
        except (OSError, tarfile.TarError):
            self.fail("cannot unpack " + f)
            self.arm(w)
            return
        cdir = os.path.join(w, core)
        stamps = sorted(x for x in os.listdir(cdir) if STAMP_RX.match(x)) if os.path.isdir(cdir) else []
        dec = []
        try:
            with open("%s/%s.decisions.txt" % (dd, core), encoding="utf-8") as fh:
                dec = [x.rstrip("\n") for x in fh]
        except OSError:
            pass
        keep = set(keepset(2, stamps, dec, self.R["spacing_min"]))
        for s in stamps:
            if s not in keep and self.arm(os.path.join(cdir, s)):
                self.log("cap removed %s/%s/%s (%s: tier 2)" % (day, core, s, why))
        t2 = "%s/%s.t2%s" % (dd, core, PACK_EXT)
        n = self.packone(w, core, t2)
        if n is not None:
            self.manifest(dd[: -len("/sip_run_inputs")], t2, "files=%d tier=2" % n, rel)
            if self.arm(f):
                self.log("cap removed %s (repacked as %s.t2%s)" % (rel, core, PACK_EXT))
            self.say("repacked %s -> %s.t2%s (%d files)" % (rel, core, PACK_EXT, n))
        else:
            self.fail("cannot repack " + f)
        self.arm(w)

    def packed_days(self):
        out = []
        for d in glob.glob(self.arc + "/2*/*/*/sip_run_inputs"):
            if os.path.isdir(d) and not os.path.islink(d):
                out.append(d)
        return sorted(out)

    def archive_size(self):
        return du_bytes(self.base)

    def do_cap(self):
        for dd in self.packed_days():
            day = "".join(dd[len(self.arc) + 1:].split("/")[:3])
            t = self.tier_of(day)
            for f in sorted(glob.glob(dd + "/*.t1" + PACK_EXT)):
                if os.path.isfile(f) and t >= 2:
                    self.demote(f, "age tier %d" % t)
            for f in sorted(glob.glob(dd + "/*.t2" + PACK_EXT)):
                if os.path.isfile(f) and t >= 3:
                    self.demote(f, "age tier 3")
        cap_b = self.R["cap_gb"] * 1073741824
        size = self.archive_size()
        if size <= cap_b:
            if not self.dry:
                try:
                    os.remove(self.arc + "/CAP_HIT")
                except FileNotFoundError:
                    pass
            self.say("size %d MB within the cap (%d GB)" % (size // 1048576, self.R["cap_gb"]))
            return
        msg = ("archive %d MB over the cap (%d GB): thinning the oldest days (never the last %d trading days)"
               % (size // 1048576, self.R["cap_gb"], self.R["protect_trading_days"]))
        self.say(msg)
        if not self.dry:
            with open(self.arc + "/CAP_HIT", "a", encoding="utf-8") as f:
                f.write("%s %s\n" % (_iso_local(), msg))
            self.log("CAP_HIT " + msg)
        for dd in self.packed_days():
            day = "".join(dd[len(self.arc) + 1:].split("/")[:3])
            if not bdays(day, self.today) > self.R["protect_trading_days"]:
                break
            files = sorted(glob.glob(dd + "/*.t1" + PACK_EXT)) + sorted(glob.glob(dd + "/*.t2" + PACK_EXT))
            for f in files:
                if os.path.isfile(f):
                    self.demote(f, "cap")
            if self.dry:
                continue
            size = self.archive_size()
            if size <= cap_b:
                self.say("under the cap: %d MB" % (size // 1048576))
                return
        if not self.dry:
            self.log("CAP_HIT still over the cap after one pass: %d MB" % (size // 1048576))
            with open(self.arc + "/CAP_HIT", "a", encoding="utf-8") as f:
                f.write("%s still over\n" % _iso_local())

    # ---- status ----
    def do_status(self):
        w = self.out.write
        w("archive: %s\n" % self.arc)
        if os.path.lexists(self.arc + "/PAUSED_LOW_DISK"):
            w("PAUSED_LOW_DISK\n")
        if os.path.isfile(self.arc + "/CAP_HIT"):
            with open(self.arc + "/CAP_HIT", encoding="utf-8") as f:
                lines = f.read().splitlines()
            w("CAP_HIT: %s\n" % (lines[-1] if lines else ""))
        w("ported cores: %s\n" % " ".join(sorted(self.mapped_set)))
        for d in _dirs_glob(self.arc + "/sip_run_inputs/2*"):
            n = sum(1 for _, _, fns in os.walk(d) for x in fns if x == ".done")
            w("unpacked %s: %d stamps, %d MB\n" % (os.path.basename(d), n, du_blocks([d])))
        packed = sum(1 for dd in self.packed_days() for x in os.listdir(dd)
                     if re.match(r".*\.t[12]" + re.escape(PACK_EXT) + "$", x))
        mans = sum(1 for dp, _, fns in os.walk(self.arc) if "MANIFEST.tsv" in fns) if os.path.isdir(self.arc) else 0
        w("packed core-days: %d; manifests: %d\n" % (packed, mans))
        w("size: %d MB\n" % (du_bytes(self.base) // 1048576))

    def run(self):
        try:
            return self._run()
        finally:
            if self._lock is not None:
                self._lock.close()

    def _run(self):
        if not self.setup():
            return 1
        c = self.cmd
        if c == "runs":
            self.do_runs()
        elif c == "trim":
            self.do_trim()
        elif c == "pack":
            self.do_pack()
        elif c == "cap":
            self.do_cap()
        elif c == "nightly":
            self.do_trim()
            self.do_pack()
            self.do_cap()
        elif c == "status":
            self.do_status()
        return self.bad


def main(argv=None, out=None, err=None, env=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    out, err = out or sys.stdout, err or sys.stderr
    cmd = argv.pop(0) if argv else ""
    dry, min_age, day = True, "2", ""
    try:
        while argv:
            a = argv.pop(0)
            if a == "--run":
                dry = False
            elif a == "--dry-run":
                dry = True
            elif a in ("--min-age-min", "--day"):
                if not argv:
                    raise Refused("%s needs a %s" % (a, "number" if a == "--min-age-min" else "day"))
                v = argv.pop(0)
                if a == "--day":
                    day = v
                else:
                    min_age = v
            else:
                raise Refused("unknown word: " + a)
        if cmd not in COMMANDS:
            raise Refused(USAGE)
        if not re.match(r"^[0-9]{1,4}$", min_age):
            raise Refused("--min-age-min must be a whole number")
        return Archive(cmd, dry, int(min_age), day, env=env, out=out, err=err).run()
    except Refused as e:
        err.write("%s: %s\n" % (PROG, e))
        return 2


if __name__ == "__main__":
    sys.exit(main())
