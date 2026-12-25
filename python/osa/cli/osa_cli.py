# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""osa: the twin's command line. Every command runs once and exits (but `manager run`, which loops in the
foreground until stopped); no feed, no broker, no order outside the virtual account. `osa help` prints the table.

The folders come from the environment, never guessed:
  OSA_PUBLIC_DATA      the twin's data folder (every write goes here or to the temp folder)
  OSA_PUBLIC_OSA_DATA  the stock engine's files the twin reads (read only; "" = none)
  OSA_PUBLIC_OOA_DATA  the options project's shared files (read only; "" = none)

Left out of the twin (the engine has them): the broker key checks, core promote (no live path), the record
database's maintenance (migrate, repair, backup, replication), the AI memory seed from the engine's notes, the
trader page writer, and `manager ensure` (the twin starts no background process)."""
import fcntl
import json
import os
import signal
import sys
import time

from osa.calendar import market as cal
from osa.core import json_io

USAGE_EXIT = 64

COMMANDS = [
    ("check", "CORE_JSON | --contracts [ROOT]",
     "validate a core file (exit 0 good, 1 refused); --contracts: the contract files, missing or too old"),
    ("cores", "ROOT", "every core under ROOT/cores and its state (writes nothing)"),
    ("replay day", "--data ROOT --now YYYY-MM-DDTHH:MM [--osa-data DIR] [--ooa-data DIR]",
     "A499: a copied day replayed by the manager's restart path in a scratch root, no AI calls"),
    ("replay", "--core CORE_JSON --fixture DIR --day YYYY-MM-DD [--out DIR] [--prompts DIR] [--recorded]",
     "one recorded day on the virtual broker; prints the summary"),
    ("manager run", "[--group all|rules|ai]",
     "the manager in the foreground (stop: Ctrl-C or `osa manager stop`; A210 default all: every core)"),
    ("manager stop", "[--group all|rules|ai] [--wait SEC]", "stop the running manager (no --group: both groups)"),
    ("manager status", "[--group all|rules|ai]", "running or not, and the last status file (no --group: both groups)"),
    ("manager help", "", "the manager's commands"),
    ("ready", "[--now T] [--print] [--json] [--sip] [--only IDS] [--policy]",
     "the readiness check (--policy: the levels of etc/ready_policy.json, A497)"),
    ("ready write", "", "a ready/1 run on stdin written as osa ready writes its own (the rules script's run, A497)"),
    ("ready release", "--why REASON [--waive CHECK_ID ...] [--now T]",
     "acknowledge today's readiness FAILs (logged, audited; readiness never holds entries: A156, A284)"),
    ("export site", "[--now T] [--print]", "the /stocks file of the site export (staging only)"),
    ("core gate", "NAME", "what the core runs on (the twin: always the virtual broker)"),
    ("core clear-pause", "NAME", "clear the production core's held auto pause (audited)"),
    ("order", "buy | sell | cancel | flatten | flatten-all | list ...",
     "manual orders, and one step to sell every position of every core (A443)"),
    ("journal export", "--day D [--core NAME] [--packets] [--out DIR]",
     "a day's trades as a Word file, or one packet per trade (A422)"),
    ("status", "[--core NAME] [--brief]", "every core on one page: manager, HALT, readiness, positions, P&L (A420)"),
    ("core create", "NAME --from CORE [--description TEXT]", "a new core from another one, disabled and virtual (A421)"),
    ("core preset", "NAME --preset PRESET [--apply]", "a saved set of settings laid over a core; without --apply what would change"),
    ("core preset-save", "PRESET --from CORE [--description TEXT]", "a core's settings saved as a preset"),
    ("broker halt", "[REASON]", "the kill switch on: no core opens a new entry"),
    ("broker resume", "--confirm RESUME", "the kill switch off"),
    ("broker status", "", "the kill switch's state"),
    ("memory export", "[--out FILE]", "trade_memory's store as JSON lines"),
    ("memory status", "", "the backend and the store's counts (JSON)"),
    ("report daily", "[--day D] [--json] [--out DIR | --apply]", "the daily report"),
    ("report gate", "CORE", "the core's gate status and what promote would say"),
    ("report trades", "[--send] [--force] [--why] [--now T]", "the trade and P/L report (sent to the file outbox)"),
    ("report trader", "[--mode paper|dry_run] [--core NAME] [--out ROOT] [--now T]",
     "every trader page file: the page, its public copy, the standalone page, the CSV twins, the headline JSON (A71)"),
    ("jobs check", "[--day D] [--lists] [--print] [--now T]",
     "did the day's jobs run on schedule, are the SIP lists fresh (docs/health.md \"The job check\")"),
    ("alerts push", "[--print] [--now T]", "the FAIL alerts of var/alerts.jsonl to the phone sender (the file outbox)"),
    ("regime", "YYYY-MM-DD [--keep]", "the market regime for a day (--keep: regime/<day>.json)"),
    ("daily", "YYYY-MM-DD [SYMBOL...]", "the daily stats before a day (ATR(14), prior high/low/close)"),
    ("ai memory versions|show", "CORE", "an AI core's memory versions, or its current context"),
    ("ai memory rollback", "CORE VERSION", "make an older version current (a copy)"),
    ("ai memory edit", "CORE --notes FILE",
     "replace an AI core's notes (a new version, source owner; queued for the manager while it holds the memory)"),
    ("ai memory review", "CORE",
     "review the last day of a TAM or FAM AI core again (A490; the manager runs it on its next cycle)"),
    ("repo-dir", "", "the checkout this program reads cores/, etc/ and automate/ from, and why (the twin: program; A212)"),
    ("audit verify", "[--day D | --all]", "the audit trail's hash chain"),
    ("audit seal", "", "seal the days before today"),
    ("audit emit", "TYPE [JSON]", "a hook event from a script"),
    ("audit anchor", "[--day D]", "anchor the sealed days' seal hashes (off by default; no process in the twin)"),
    ("audit anchor-verify", "--day D", "a day's seal against every stored anchor"),
    ("feeds list", "[--json]",
     "every provider of the market, news and broker stacks: in use or disabled, why, since (etc/feeds.json)"),
    ("feeds enable", "PROVIDER", "use the provider again (PROVIDER or STACK/PROVIDER; audited)"),
    ("feeds disable", "PROVIDER --reason TEXT",
     "the feed is no longer used: skipped, not probed, no key loaded (audited; warns when no paid one is left)"),
    ("calendar is-trading-day", "YYYY-MM-DD", "exit 0 a trading day, 1 not"),
    ("help", "", "this list"),
]


def print_table(out, head=""):
    if head:
        out.write(head)
    w = max(len(c[0]) + 1 + len(c[1]) for c in COMMANDS)
    for words, args, what in COMMANDS:
        left = (words + " " + args).strip()
        out.write("  osa %-*s  %s\n" % (w, left, what))


def known(argv):
    """The first one or two words name a command of the table."""
    if not argv:
        return False
    one = argv[0]
    two = " ".join(argv[:2])
    three = " ".join(argv[:3])
    for words, _, _ in COMMANDS:
        alts = [words]
        if "|" in words:   # "ai memory versions|show"
            base, last = words.rsplit(" ", 1)
            alts = [base + " " + x for x in last.split("|")]
        for a in alts:
            if a in (one, two, three):
                return True
    return False


def usage(out=None):
    print_table(out or sys.stderr, "usage:\n")
    return USAGE_EXIT


def env(k):
    return os.environ.get(k, "")


def need_data(who):
    d = env("OSA_PUBLIC_DATA")
    if not d:
        sys.stderr.write("osa %s: set OSA_PUBLIC_DATA (the data folder)\n" % who)
    return d


def parse_now(v):
    """ET "YYYY-MM-DDTHH:MM[:SS]", "...Z" (UTC) or a Unix time; None when bad."""
    if v.isdigit():
        return int(v)
    return cal.parse_time(v + ":00" if len(v) == 16 else v)


def _lock_busy(path):
    try:
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o644)
    except OSError:
        return True
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return False
    except OSError:
        return True
    finally:
        os.close(fd)


# ---------------- manager ----------------

def manager_files(prod_data, ai):
    """A210: one manager's files (lock, pid, status, log). The rules group keeps every name of before; the ai group
    has its own; all (the default) uses the rules names and also holds manager_ai.lock."""
    var, sfx = os.path.join(prod_data, "var"), "_ai" if ai else ""
    return {"lock": var + "/manager" + sfx + ".lock", "pid": var + "/manager" + sfx + ".pid",
            "status": var + "/manager" + sfx + "_status.json",
            "log": os.path.join(prod_data, "logs", "osa_manager" + sfx + ".log")}


def manager_loop(m, node, statusp, out, stop, ai=False, now_fn=None, sleep_fn=None, alerts=None):
    """The manager's loop (twin of osa_cli.cpp manager run): A473 the node gate asked each minute (a stop is alerted
    node_not_primary[_ai] and ends the loop), A141 a cycle that raises is logged and the next one runs, A182 the
    cycle's time to loop_tick before the status is written. `stop` is a dict {"now": bool}; returns the cycles run."""
    import time as _t
    now_fn = now_fn or (lambda: int(_t.time()))
    sleep_fn = sleep_fn or _t.sleep
    cycles = 0
    while not stop["now"]:
        now = now_fn()
        if node.must_stop(now):
            text = ("ai manager: " if ai else "") + \
                "stopped: the cluster's node gate says this computer may not trade (%d answers in a row); " \
                "cron starts it again when it may" % node.refusals()
            if alerts is not None:
                alerts.raise_("node_not_primary_ai" if ai else "node_not_primary", "error", text, now)
            out.write("%s %s\n" % (cal.et_iso(now), text))
            out.flush()
            break
        t0 = _t.monotonic()
        try:
            for n in m.cycle(now):
                out.write("%s %s\n" % (cal.et_iso(now), n))
            notes = []
            m.loop_tick(_t.monotonic() - t0, now, notes)
            for n in notes:
                out.write("%s %s\n" % (cal.et_iso(now), n))
            json_io.atomic_write(statusp, json_io.dump1(m.status(now)) + "\n")
        except Exception as e:   # A141: the last guard; each core's day already catches its own
            out.write("%s cycle failed: %s\n" % (cal.et_iso(now), e))
        out.flush()
        cycles += 1
        for _ in range(50):
            if stop["now"]:
                break
            sleep_fn(0.1)
    return cycles


def manager(sub, out, args=()):
    from osa.audit import events as audit
    from osa.manager.sip_manager import ManagerOptions, SipManager, parse_manager_group
    if sub == "help":
        for words, a, what in COMMANDS:
            if words.startswith("manager "):
                out.write("osa %s%s    %s\n" % (words, (" " + a) if a else "", what))
        return 0
    group, group_given, wait_sec = "all", False, -1
    args = list(args)
    i = 0
    while i < len(args):
        k = args[i]
        if k == "--group" and i + 1 < len(args) and parse_manager_group(args[i + 1]):
            group, group_given = args[i + 1], True
            i += 2
        elif k == "--wait" and i + 1 < len(args) and args[i + 1].isdigit() and int(args[i + 1]) > 0:
            wait_sec = int(args[i + 1])
            i += 2
        else:
            return usage()
    prod_root = need_data("manager")
    if not prod_root:
        return USAGE_EXIT
    ai = group == "ai"
    var = os.path.join(prod_root, "var")
    mf, main_f, ai_f = manager_files(prod_root, ai), manager_files(prod_root, False), manager_files(prod_root, True)
    lockp, pidp, statusp = mf["lock"], mf["pid"], mf["status"]

    def ai_split():   # an ai group manager of its own (the all manager holds manager_ai.lock but writes no pid)
        return os.path.exists(ai_f["pid"]) and _lock_busy(ai_f["lock"])
    if sub == "status":
        rc = 0
        if not ai:
            t = json_io.read_text(statusp)
            if t is None:
                out.write("no status yet (%s)\n" % statusp)
                rc = 1
            else:
                out.write(("running\n" if _lock_busy(lockp) else "not running\n") + t)
        if ai or (not group_given and (os.path.exists(ai_f["pid"]) or os.path.exists(ai_f["status"]))):
            t = json_io.read_text(ai_f["status"])
            if t is None:
                out.write("ai manager: no status yet (%s)\n" % ai_f["status"])
                if ai:
                    rc = 1
            else:
                out.write(("ai manager: running\n" if ai_split() else "ai manager: not running\n") + t)
        return rc
    if sub == "stop":
        # no --group: both groups
        targets = []
        if not ai:
            targets.append([main_f, False, 0])
        if ai or not group_given:
            targets.append([ai_f, True, 0])
        for t in targets:
            f, is_ai = t[0], t[1]
            if is_ai and not ai_split():
                continue
            pt = json_io.read_text(f["pid"])
            if pt is None or not _lock_busy(f["lock"]):
                continue
            try:
                t[2] = int(pt.strip())
                if t[2] > 1:
                    os.kill(t[2], signal.SIGTERM)
            except (ValueError, OSError):
                t[2] = 0
        bad = False
        for f, is_ai, pid in targets:
            head = "ai manager: " if is_ai else ""
            if pid == 0:
                if not is_ai or ai:
                    out.write(head + "not running\n")
                continue
            wait = wait_sec if wait_sec > 0 else 10
            for _ in range(wait * 10):
                if not _lock_busy(f["lock"]):
                    break
                time.sleep(0.1)
            busy = _lock_busy(f["lock"])
            out.write(head + ("still running\n" if busy else "stopped\n"))
            bad = bad or busy
        return 1 if bad else 0
    if sub == "ensure":
        sys.stderr.write("osa manager ensure: not in the twin (it starts no background process): use osa manager run\n")
        return USAGE_EXIT
    if sub != "run":
        return usage()
    if not json_io.write_allowed(lockp):
        sys.stderr.write("osa manager: refused: %s is outside the twin's data folder\n" % var)
        return 1
    os.makedirs(var, exist_ok=True)
    lfd = os.open(lockp, os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o644)
    try:
        fcntl.flock(lfd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(lfd)
        sys.stderr.write("osa manager: already running\n")
        return 1
    afd = None
    if group == "all":   # A210: the all manager runs the AI cores too: no ai group manager beside it
        afd = os.open(ai_f["lock"], os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o644)
        try:
            fcntl.flock(afd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(afd)
            os.close(lfd)
            sys.stderr.write("osa manager: already running (an ai group manager holds %s)\n" % ai_f["lock"])
            return 1
        for p in (ai_f["pid"], ai_f["status"]):   # an earlier ai group manager's: not this process's
            try:
                os.remove(p)
            except OSError:
                pass
    json_io.atomic_write(pidp, "%d\n" % os.getpid())
    stop = {"now": False}

    def on_term(sig, frame):
        stop["now"] = True
    signal.signal(signal.SIGTERM, on_term)
    signal.signal(signal.SIGINT, on_term)
    # A180: 75 s, the live crontab's lag (OSA_PUBLIC_LAG_SEC to change it)
    o = ManagerOptions(prod_data=prod_root, osa_data=env("OSA_PUBLIC_OSA_DATA"), ooa_data=env("OSA_PUBLIC_OOA_DATA"),
                       prompt_dir=env("OSA_PUBLIC_PROMPTS"),
                       lag_sec=int(env("OSA_PUBLIC_LAG_SEC") or "75"), group=group)
    if ai:
        o.run_jobs = o.scoring = False   # the jobs and the day end are the rules manager's
    audit.install_default(prod_root)
    m = SipManager(o)
    out.write("%s osa manager started (pid %d%s)\n" % (cal.et_iso(int(time.time())), os.getpid(),
                                                        "" if group == "all" else ", group " + group))
    out.flush()
    from osa.manager.alerts import AlertLog
    from osa.manager.node_check import NodeCheck
    # A473: cron's node gate, asked again while it runs. The twin starts no process: without a spawn function the
    # gate is never run (no answer: it stops nothing)
    node = NodeCheck(env("DRTRADE_GATE"), "osa_manager")
    alerts = AlertLog(os.path.join(var, "alerts.jsonl"))
    if ai:
        alerts.set_source("osa_manager_ai")
    manager_loop(m, node, statusp, out, stop, ai=ai, alerts=alerts)
    node.close()
    out.write("%s osa manager stopped\n" % cal.et_iso(int(time.time())))
    if afd is not None:
        os.close(afd)
    os.close(lfd)
    return 0


# ---------------- ready, export, report ----------------

def ready_write_cmd(prod_root, out, stdin=None):
    """A497 `osa ready write`: a ready/1 run on the standard input (the readiness rules' output) written as `osa
    ready` writes its own (var/ready/<day>_<HHMM>.json, latest.json, the FAIL alert, the audit lines). Exit 0 written
    and no FAIL, 1 written with a FAIL or not written, 64 refused."""
    from osa.ready.ready import check_ready_run, ready_write_run
    text = (stdin or sys.stdin).read()
    try:
        run = json.loads(text)
    except ValueError:
        run = None
    bad = check_ready_run(run)
    if bad:
        sys.stderr.write("osa ready write: refused: %s\n" % bad)
        return USAGE_EXIT
    ok, why = ready_write_run(prod_root, run, run["ts"])
    if not ok:
        sys.stderr.write("osa ready: not written: %s\n" % why)
        return 1
    return 1 if run.get("verdict") == "FAIL" else 0


def ready_cmd(args, out, stdin=None):
    from osa.audit import events as audit
    from osa.ready.ready import ReadyOptions, ready_write_run, render_ready_text, run_ready
    prod_root = need_data("ready")
    if not prod_root:
        return USAGE_EXIT
    o = ReadyOptions(prod_data=prod_root, osa_data=env("OSA_PUBLIC_OSA_DATA"), ooa_data=env("OSA_PUBLIC_OOA_DATA"),
                     repo=_repo(), now=int(time.time()))
    if args and args[0] == "release":   # A156, A284: an acknowledgement, logged and audited
        from osa.report.ready_guard import release_ready_hold
        reason, waive = "", []
        i = 1
        while i < len(args):
            k = args[i]
            if k == "--why" and i + 1 < len(args):
                i += 1
                reason = args[i]
            elif k == "--waive" and i + 1 < len(args):
                i += 1
                waive.append(args[i])
            elif k == "--now" and i + 1 < len(args):
                i += 1
                t = parse_now(args[i])
                if t is None:
                    return usage()
                o.now = t
            else:
                return usage()
            i += 1
        from osa.calendar import market as cal
        day = cal.iso(cal.to_et(o.now).date)
        ok, text = release_ready_hold(prod_root, day, o.now, reason, waive)
        out.write(("" if ok else "refused: ") + text + "\n")
        if ok:
            audit.install_default(prod_root)
            audit.readiness_release({"day": day, "reason": reason, "waive": waive, "result": text}, o.now)
        return 0 if ok else 1
    if args == ["write"]:   # A497: the readiness rules' run
        return ready_write_cmd(prod_root, out, stdin)
    show, as_json, policy = False, False, False
    i = 0
    while i < len(args):
        k = args[i]
        if k == "--print":
            show = True
        elif k == "--json":
            as_json = True
        elif k == "--policy":   # A497: the readiness rules (etc/ready_policy.json) on the run before it is written
            policy = True
        elif k == "--sip":
            o.only = {"cores", "regime", "inputs", "ai_login", "live", "feeds_owner"}
        elif k == "--now" and i + 1 < len(args):
            i += 1
            t = parse_now(args[i])
            if t is None:
                return usage()
            o.now = t
        elif k == "--only" and i + 1 < len(args):
            i += 1
            o.only = {w for w in args[i].split(",") if w}
        else:
            return usage()
        i += 1
    run = run_ready(o)
    if policy:
        from osa.ready.policy import dump, render_text, run_with_policy
        run_with_policy(run, prod_root, _repo())
        out.write(dump(run) if as_json else render_text(run))
    else:
        out.write(json_io.dump1(run) + "\n" if as_json else render_ready_text(run))
    if not show:
        ok, why = ready_write_run(prod_root, run, o.now)
        if not ok:
            sys.stderr.write("osa ready: not written: %s\n" % why)
            return 1
    return 1 if run.get("verdict") == "FAIL" else 0


def export_site(args, out):
    from osa.export.site_export import build_site_export, site_export_path, write_site_export
    prod_root = need_data("export site")
    if not prod_root:
        return USAGE_EXIT
    now, show = int(time.time()), False
    i = 0
    while i < len(args):
        if args[i] == "--print":
            show = True
        elif args[i] == "--now" and i + 1 < len(args):
            i += 1
            now = parse_now(args[i])
            if now is None:
                return usage()
        else:
            return usage()
        i += 1
    if show:
        ex = build_site_export(prod_root, now)
        ok, why = ex.ok, ex.error
        if ok:
            out.write(json_io.dump1(ex.doc) + "\n")
    else:
        from osa.live.switches import halt_on
        h, hwhy = halt_on(prod_root)
        ok, ex, why = write_site_export(prod_root, now, (hwhy or "halted") if h else "")
    for n in ex.notes:
        sys.stderr.write("note: %s\n" % n)
    if not ok:
        sys.stderr.write("osa export site: %s\n" % why)
        return 1
    if not show:
        out.write("wrote %s (%d cores)\n" % (site_export_path(prod_root), len(ex.doc.get("cores", []))))
    return 0


def report_daily(args, out):
    from osa.manager.alerts import AlertLog
    from osa.report.daily_report import (ReportOptions, apply_daily_report, build_daily_report, render_report_text,
                                          run_daily_scoring)
    prod_root = need_data("report daily")
    if not prod_root:
        return USAGE_EXIT
    day, as_json, out_dir, apply = "", False, "", False
    i = 0
    while i < len(args):
        k = args[i]
        if k == "--json":
            as_json = True
        elif k == "--apply":
            apply = True
        elif k in ("--day", "--out") and i + 1 < len(args):
            i += 1
            if k == "--day":
                if cal.parse_date(args[i]) is None:
                    return usage()
                day = args[i]
            else:
                out_dir = args[i]
        else:
            return usage()
        i += 1
    if apply and out_dir:
        return usage()
    o = ReportOptions(prod_root, env("OSA_PUBLIC_OSA_DATA"), day, int(time.time()))
    if apply:
        r = run_daily_scoring(o, AlertLog(os.path.join(prod_root, "var/alerts.jsonl")))
        for n in r.notes:
            out.write(n + "\n")
        return 0
    rep = build_daily_report(o)
    text = render_report_text(rep)
    if out_dir:
        d = rep.get("day") or "none"
        ok1, w1 = json_io.atomic_write(os.path.join(out_dir, "report_" + d + ".json"), json_io.dump1(rep) + "\n")
        ok2, w2 = json_io.atomic_write(os.path.join(out_dir, "report_" + d + ".txt"), text)
        if not (ok1 and ok2):
            sys.stderr.write("osa report daily: cannot write to %s: %s\n" % (out_dir, w1 or w2))
            return 1
        a = apply_daily_report(rep, out_dir, AlertLog(os.path.join(out_dir, "alerts.jsonl")), int(time.time()))
        sys.stderr.write("wrote %s: report, %d gate files (cores/<core>/var/gate.json), %d PROD alerts (alerts.jsonl)\n"
                         % (out_dir, a.gates, a.pushed))
    out.write(json_io.dump1(rep) + "\n" if as_json else text)
    return 0


def report_gate(core, out):
    from osa.report.gate import gate_allows_promote, read_gate
    prod_root = need_data("report gate")
    if not prod_root:
        return USAGE_EXIT
    g, why = read_gate(prod_root, core)
    out.write(json_io.dump1(g.to_json()) + "\n" if g is not None else "no gate file: %s\n" % why)
    ok, why = gate_allows_promote(prod_root, core)
    out.write("promote gate check: %s - %s\n" % ("allowed" if ok else "refused", why))
    return 0 if ok else 1


def jobs_check(args, out):
    """osa jobs check [--day D] [--lists] [--print] [--now T] (manager/job_check.py)."""
    from osa.core.output_root import read_output_root
    from osa.manager.job_check import JobCheckOptions, run_job_check
    prod_root = need_data("jobs check")
    if not prod_root:
        return USAGE_EXIT
    o = JobCheckOptions(prod_data=prod_root, osa_root=read_output_root(prod_root).root, now=int(time.time()))
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--lists":
            o.lists_only = True
        elif a == "--print":
            o.print_only = True
        elif a == "--day" and i + 1 < len(args):
            i += 1
            o.day = args[i]
        elif a == "--now" and i + 1 < len(args):
            i += 1
            v = args[i]
            t = cal.parse_time(v + ":00" if len(v) == 16 else v)
            if t is None:
                sys.stderr.write("osa jobs check: --now YYYY-MM-DDTHH:MM (US Eastern)\n")
                return USAGE_EXIT
            o.now = t
        else:
            sys.stderr.write("usage: osa jobs check [--day YYYY-MM-DD] [--lists] [--print] [--now YYYY-MM-DDTHH:MM]\n")
            return USAGE_EXIT
        i += 1
    return run_job_check(o, out)


def report_trader(args, out):
    """osa report trader [--mode paper|dry_run] [--core NAME] [--out ROOT] [--now T]: every trader page file
    (report/trader_report)."""
    from osa.core.output_root import output_allowed, read_output_root
    from osa.live.switches import halt_on
    from osa.report.trader_report import TraderReportOptions, write_trader_report
    prod_root = need_data("report trader")
    if not prod_root:
        return USAGE_EXIT
    o = TraderReportOptions(prod_data=prod_root, now=int(time.time()))
    use = ("usage: osa report trader [--mode paper|dry_run] [--core NAME] [--out ROOT] "
           "[--now YYYY-MM-DDTHH:MM|UNIX]\n")
    i = 0
    while i < len(args):
        if i + 1 >= len(args):
            sys.stderr.write(use)
            return USAGE_EXIT
        a, v = args[i], args[i + 1]
        i += 2
        if a == "--mode":
            o.mode = v
        elif a == "--core":
            o.core = v
        elif a == "--out":
            o.root = v
        elif a == "--now":
            t = int(v) if v.isdigit() else cal.parse_time(v + ":00" if len(v) == 16 else v)
            if not t:
                sys.stderr.write("osa report trader: --now YYYY-MM-DDTHH:MM (US Eastern) or a Unix time\n")
                return USAGE_EXIT
            o.now = t
        else:
            sys.stderr.write(use)
            return USAGE_EXIT
    if o.mode not in ("paper", "dry_run"):
        sys.stderr.write(use)
        return USAGE_EXIT
    if o.mode == "dry_run" and not o.core:   # the paper files are the production core's; a dry run names its core
        sys.stderr.write("osa report trader: --mode dry_run needs --core NAME\n")
        return USAGE_EXIT
    # never into the engine's data folder before the takeover hands it over (docs/osa_outputs.md)
    root = o.root or read_output_root(prod_root).root
    if not output_allowed(prod_root, root, env("OSA_PUBLIC_OSA_DATA")):
        sys.stderr.write("osa report trader: refused: %s is the engine's data folder and the takeover has not handed "
                         "it over\n" % root)
        return 2
    on, why = halt_on(prod_root)
    o.kill = (why or "halted") if on else ""
    o.public_copy = env("OSA_PUBLIC_FRAGMENTS").lower() not in ("off", "0", "no", "false")
    r = write_trader_report(o)
    if not r.ok:
        sys.stderr.write("osa report trader: %s (the old files stay)\n" % r.error)
        return 1
    out.write("trader page written to %s (core %s, %d file(s) changed): %d trades over %d day(s), net %.2f\n"
              % (r.dir, r.core, len(r.written), r.trades, r.days, r.net))
    return 0


def report_trades(args, out):
    from osa.manager.notify import OutboxSender, load_notify
    from osa.report.trade_report import TradeReportOptions, run_trade_report
    prod_root = need_data("report trades")
    if not prod_root:
        return USAGE_EXIT
    o = TradeReportOptions(prod_data=prod_root, now=int(time.time()))
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--send":
            o.send = True
        elif a == "--force":
            o.force = True
        elif a == "--why":
            o.why_only = True
        elif a == "--now" and i + 1 < len(args):
            i += 1
            t = parse_now(args[i])
            if t is None:
                sys.stderr.write("osa report trades: --now YYYY-MM-DDTHH:MM (US Eastern) or a Unix time\n")
                return USAGE_EXIT
            o.now = t
        else:
            sys.stderr.write("usage: osa report trades [--send] [--force] [--why] [--now YYYY-MM-DDTHH:MM|UNIX]\n")
            return USAGE_EXIT
        i += 1
    nc = load_notify(prod_root)
    if o.send and nc.error:
        sys.stderr.write("osa report trades: %s (nothing can be sent)\n" % nc.error)
    if o.send and nc.configured and not nc.trade_report:
        out.write("trade report: off (etc/notify.json trade_report false)\n")
        return 0
    return run_trade_report(o, OutboxSender(nc, prod_root), out)


def alerts_push(args, out):
    """osa alerts push [--print] [--now T]: the FAIL alerts to the phone sender (osa/manager/alert_push.py); the
    twin's sender writes the file outbox only"""
    from osa.manager.alert_push import AlertPushOptions, OutboxAlertSender, run_alert_push
    from osa.manager.notify import load_notify
    prod_root = need_data("alerts push")
    if not prod_root:
        return USAGE_EXIT
    o = AlertPushOptions(prod_data=prod_root, now=int(time.time()))
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--print":
            o.print_only = True
        elif a == "--now" and i + 1 < len(args):
            i += 1
            t = parse_now(args[i])
            if t is None:
                sys.stderr.write("osa alerts push: --now YYYY-MM-DDTHH:MM (US Eastern) or a Unix time\n")
                return USAGE_EXIT
            o.now = t
        else:
            sys.stderr.write("usage: osa alerts push [--print] [--now YYYY-MM-DDTHH:MM|UNIX]\n")
            return USAGE_EXIT
        i += 1
    return run_alert_push(o, load_notify(prod_root), OutboxAlertSender(prod_root), out)


def feeds_cmd(args, out):
    """osa feeds list | enable PROVIDER | disable PROVIDER --reason TEXT (osa/data/feeds_registry.py): every change
    atomically to $OSA_PUBLIC_DATA/etc/feeds.json, in the audit trail, and a FAIL alert when it leaves a chain
    (or the brokers) with no paid provider"""
    from osa.audit import events as audit
    from osa.data import feeds_registry as fr
    from osa.data import provider_chain as pc
    from osa.manager.alerts import AlertLog
    data = need_data("feeds")
    if not data:
        return USAGE_EXIT
    repo = _repo()
    sub = args[0] if args else ""
    name, reason, js, have_reason = "", "", False, False
    i = 1
    while i < len(args):
        a = args[i]
        if a == "--reason" and i + 1 < len(args):
            i += 1
            reason, have_reason = args[i], True
        elif a == "--json":
            js = True
        elif a.startswith("--") or name:
            return usage()
        else:
            name = a
        i += 1
    pcfg, _ = pc.load_providers_file(pc.providers_path(data, repo))

    def gaps_of(reg):
        return fr.paid_gaps(pcfg, reg) if pcfg is not None else []

    if sub == "list":
        if name or have_reason:
            return usage()
        reg = fr.feeds_now(data, repo)
        gaps = gaps_of(reg)
        if js:
            out.write(json_io.dump1({"schema": "feeds_list/1", "file": reg.data_path(), "catalog": reg.repo_path(),
                                     "error": reg.error(), "feeds": [e.to_json() for e in reg.entries()],
                                     "paid_gaps": [{"stack": g.stack, "chain": g.chain, "paid": g.paid,
                                                    "free_left": g.free_left} for g in gaps]}) + "\n")
        else:
            out.write("feeds registry: %s (catalog), %s (this data root's changes)\n" % (reg.repo_path(),
                                                                                         reg.data_path()))
            if reg.error():
                out.write("WARNING: " + reg.error() + "\n")
            off = 0
            for e in reg.entries():
                out.write("  " + e.id().ljust(28) + ("enabled " if e.enabled else "DISABLED") + "  " +
                          ("" if e.enabled else e.reason + " ") + "(changed " + e.changed + ")\n")
                off += 0 if e.enabled else 1
            out.write("%d providers, %d disabled\n" % (len(reg.entries()), off))
            for g in gaps:
                out.write("FAIL: " + g.text() + "\n")
        return 0 if not gaps and not reg.error() else 1
    if sub not in ("enable", "disable") or not name:
        return usage()
    enable = sub == "enable"
    if enable and have_reason:
        sys.stderr.write("osa feeds enable: takes no --reason\n")
        return USAGE_EXIT
    if not enable and (not have_reason or not reason.strip(" \t")):
        sys.stderr.write("osa feeds disable: --reason TEXT is required (why the feed is no longer used)\n")
        return USAGE_EXIT
    now = int(time.time())
    before = gaps_of(fr.feeds_now(data, repo))
    ch, why = fr.set_feed(data, repo, name, enable, reason, cal.iso(cal.to_et(now).date))
    if ch is None:
        sys.stderr.write("osa feeds %s: refused: %s\n" % (sub, why))
        return 1
    if not ch.changed:
        out.write("%s already %s: nothing changed\n" % (ch.after.id(), "enabled" if enable else "disabled"))
        return 0
    after = gaps_of(fr.feeds_now(data, repo))
    fresh = [g for g in after if not any(b.stack == g.stack and b.chain == g.chain for b in before)]
    audit.install_default(data)
    audit.feed_change(ch.after.stack, ch.after.name, ch.after.enabled, ch.after.reason,
                      {"before": ch.before.to_json(), "after": ch.after.to_json(), "file": ch.path,
                       "paid_gaps": [g.text() for g in fresh]}, now)
    audit.install(None)
    out.write("%s%s (%s; every stack picks it up on its next cycle)\n" % (
        ch.after.id(), " enabled" if enable else " disabled: " + ch.after.reason, ch.path))
    if fresh:   # the last enabled paid provider of a chain (or the last broker): a FAIL, alerted
        alerts = AlertLog(data + "/var/alerts.jsonl")
        for g in fresh:
            sys.stderr.write("WARNING: " + g.text() + ". Owner rule: the paid providers are the primary data "
                             "(FAIL alert raised)\n")
            alerts.raise_("feeds_paid_disabled:" + g.chain, "error",
                          "osa feeds disable " + ch.after.id() + ": " + g.text() + " (FAIL)", now)
    return 0


# ---------------- audit ----------------

def audit_cmd(args, out):
    from osa.audit import anchor as A
    from osa.audit import chain as C
    from osa.audit import events as audit
    data = need_data("audit")
    if not data:
        return USAGE_EXIT
    d = os.path.join(data, "audit")
    sub = args[0] if args else ""
    now = int(time.time())
    if sub == "verify":
        if len(args) == 1 or (len(args) == 2 and args[1] == "--all"):
            r = C.verify_all(d)
            days = C.audit_days(d)
        elif len(args) == 3 and args[1] == "--day":
            r = C.verify_day(d, args[2])
            days = [args[2]]
        else:
            return usage()
        if r.ok:
            for day in days:
                w = A.check_anchor_files(data, day)
                if w:
                    out.write("BROKEN anchor %s: %s\n" % (day, w))
                    return 1
        out.write(r.text() + "\n")
        return 0 if r.ok else 1
    if sub == "anchor" and (len(args) == 1 or (len(args) == 3 and args[1] == "--day")):
        cfg, why = A.read_anchor_config(data)
        if why:
            out.write("FAIL %s\n" % why)
            return 1
        if not cfg.on():
            out.write("anchoring is off (etc/audit_anchor.json enabled false)\n" if cfg.present
                      else "anchoring is off (no etc/audit_anchor.json)\n")
            return 0
        ao = A.AnchorOptions(prod_data=data, now=now, day=args[2] if len(args) == 3 else "")
        audit.install_default(data)
        r = A.run_anchor(ao)
        audit.install(None)
        for line in r.lines:
            out.write(line + "\n")
        if r.off:
            return 0
        return 0 if r.ok or not ao.day else 1
    if sub == "anchor-verify" and len(args) == 3 and args[1] == "--day":
        ao = A.AnchorOptions(prod_data=data, now=now, day=args[2])
        r = A.verify_anchor(ao)
        for line in r.lines:
            out.write(line + "\n")
        out.write(("OK: %s matches its anchors\n" if r.ok else "FAIL: %s does not match its anchors\n") % args[2])
        return 0 if r.ok else 1
    if sub == "seal" and len(args) == 1:
        s = C.JsonlChainSink(C.ChainOptions(d, os.path.join(data, "var/alerts.jsonl")))
        ok, why = s.seal_before(cal.iso(cal.to_et(now).date))
        out.write("sealed: every day before today\n" if ok else "not sealed: %s\n" % why)
        return 0 if ok else 1
    if sub == "emit" and len(args) in (2, 3):
        t = args[1]
        try:
            p = json.loads(args[2]) if len(args) == 3 else {}
        except ValueError:
            p = None
        if not isinstance(p, dict):
            sys.stderr.write("osa audit emit: the payload must be a JSON object\n")
            return USAGE_EXIT
        sink = C.JsonlChainSink(C.ChainOptions(d, os.path.join(data, "var/alerts.jsonl")))
        audit.install(sink)
        try:
            if t in (audit.READINESS_PASS, audit.READINESS_FAIL):
                audit.hook_readiness(t == audit.READINESS_PASS, p, now)
            elif t == audit.FEEDS_OWNER_SWITCH:
                audit.hook_feeds_owner_switch(p.get("from", ""), p.get("to", ""), p, now)
            elif t == audit.TAKEOVER_STEP:
                audit.hook_takeover_step(p.get("step", ""), p, now)
            else:
                sys.stderr.write("osa audit emit: TYPE is readiness_pass, readiness_fail, feeds_owner_switch or "
                                 "takeover_step\n")
                return USAGE_EXIT
        finally:
            audit.install(None)
        if sink.failures() > 0:
            sys.stderr.write("osa audit emit: not written (see var/alerts.jsonl)\n")
            return 1
        out.write("audit: %s\n" % t)
        return 0
    return usage()


# ---------------- the rest ----------------

def _repo():
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))


def ai_memory(args, out):
    from osa.audit import events as audit
    from osa.cores.ai_memory import MemoryCaps, ai_memory_db_path, ai_memory_folder, memory_caps, open_ai_memory
    from osa.settings.settings import load_core_file
    prod_root = need_data("ai memory")
    if not prod_root:
        return USAGE_EXIT
    sub, core = args[0], args[1]
    cfg = None
    for p in (os.path.join(prod_root, "cores", core, "core.json"), os.path.join(_repo(), "cores", core, "core.json")):
        cfg, _ = load_core_file(p)
        if cfg is not None:
            break
    if sub == "review" and len(args) == 2:   # A490
        if cfg is None or cfg.name != core or cfg.model != "hold_ai" or not cfg.ai.memory:
            sys.stderr.write("osa ai memory review: %s is not a TAM or FAM AI core with its memory on\n" % core)
            return 1
        # the hold manager's review_again_path: <prod_data>/cores/<core>/hold/review_again.json
        ok, why = json_io.atomic_write(os.path.join(prod_root, "cores", core, "hold", "review_again.json"),
                                       json_io.dumps({"asked": int(time.time())}) + "\n")
        if not ok:
            sys.stderr.write("refused: %s\n" % why)
            return 1
        out.write("asked: the manager reviews %s's last day again on its next cycle, when no trading day is open; the "
                  "new notes are a new version (osa ai memory versions %s)\n" % (core, core))
        return 0
    if sub == "seed":
        sys.stderr.write("osa ai memory seed: not in the twin (it reads the engine's private notes)\n")
        return USAGE_EXIT
    caps = MemoryCaps()
    for p in (os.path.join(prod_root, "cores", core, "core.json"), os.path.join(_repo(), "cores", core, "core.json")):
        cfg, _ = load_core_file(p)
        if cfg is not None:
            caps = memory_caps(cfg.ai)
            break
    folder = ai_memory_folder(prod_root, core)
    if not os.path.exists(folder) and not os.path.exists(ai_memory_db_path(prod_root, core)):
        sys.stderr.write("no AI memory for %s (%s)\n" % (core, folder))
        return 1
    write = sub in ("rollback", "edit")
    notes = []
    mem = open_ai_memory(prod_root, core, caps, not write, notes)
    for n in notes:
        sys.stderr.write(n + "\n")
    if sub == "versions" and len(args) == 2:
        cur = mem.current_version()
        for v in mem.versions():
            out.write("%s%s  %s  %s  notes %d B, setups %d B%s\n" % (
                "* " if v.id == cur else "  ", v.id, v.saved, v.source, v.notes_bytes, v.setups_bytes,
                "  (" + v.note + ")" if v.note else ""))
        return 0
    if sub == "show" and len(args) == 2:
        out.write(json_io.dump1(mem.read_context(10)) + "\n")
        return 0
    if sub == "show" and len(args) == 3 and args[2] == "--notes":   # A286: the current notes text, as saved
        t = mem.notes()
        out.write(t + ("\n" if t and not t.endswith("\n") else ""))
        sys.stderr.write("version %s\n" % (mem.current_version() or "none"))
        return 0
    if sub == "edit" and len(args) == 4 and args[2] == "--notes":
        # A286: the owner replaces the core's notes; a new version, source "owner" (the older ones stay: versions,
        # rollback). While the manager holds the memory (the record store's writer claim) the edit is queued and the
        # manager saves it on its next cycle; the next AI decision reads it (no restart)
        from osa.cores.ai_memory import OodbAiMemory
        from osa.cores.ai_memory_edit import check_owner_notes, owner_edits_dir, queue_owner_notes, save_owner_notes
        if cfg is None or cfg.name != core or cfg.model != "ai_trader":
            sys.stderr.write("osa ai memory edit: %s is not a SIP AI core with a core.json (data root or repo)\n" % core)
            return 1
        text = json_io.read_text(args[3])
        if text is None:
            sys.stderr.write("osa ai memory edit: cannot read %s\n" % args[3])
            return 1
        bad = check_owner_notes(text, caps)
        if bad:
            sys.stderr.write("refused: %s\n" % bad)
            return 1
        now = int(time.time())
        n = len(text.encode("utf-8"))
        if isinstance(mem, OodbAiMemory) and not mem.writer():   # the running manager is the writer: queue it
            ok, why = queue_owner_notes(prod_root, core, text, now)
            if not ok:
                sys.stderr.write("refused: %s\n" % why)
                return 1
            out.write("queued: the manager holds %s's memory; it saves the new notes (%d B) as a version, source "
                      "owner, on its next cycle (%s)\n" % (core, n, owner_edits_dir(prod_root, core)))
            return 0
        ok, vid, why = save_owner_notes(mem, text, now)
        if not ok:
            sys.stderr.write("refused: %s\n" % why)
            return 1
        out.write("saved version %s (current, source owner, %d B); the older versions stay (osa ai memory versions "
                  "%s)\n" % (vid, n, core))
        return 0
    if sub == "rollback" and len(args) == 3:
        audit.install_default(prod_root)
        ok, why = mem.rollback(args[2], int(time.time()))
        audit.install(None)
        if not ok:
            sys.stderr.write("refused: %s\n" % why)
            return 1
        out.write("current: %s (a copy of %s)\n" % (mem.current_version(), args[2]))
        return 0
    return usage()


def memory_cmd(args, out):
    from osa.cores.trade_memory import export_memory, load_memory_backend, trade_memory_path, TradeMemory
    prod_root = need_data("memory")
    if not prod_root:
        return USAGE_EXIT
    sub = args[0]
    b, why = load_memory_backend(prod_root)
    if sub == "status" and len(args) == 1:
        j = {"backend": b, "store_json_ok": not why}
        if why:
            j["store_json_error"] = why
        m = TradeMemory(trade_memory_path(prod_root, "jsonl"), "jsonl", False)
        j["jsonl"] = {"path": m.path(), "records": len(m.records())}
        out.write(json_io.dump1(j) + "\n")
        return 0
    if sub == "export":
        dest = ""
        if len(args) == 3 and args[1] == "--out":
            dest = args[2]
        elif len(args) != 1:
            return usage()
        ok, text, err = export_memory(trade_memory_path(prod_root, b), b)
        if not ok:
            sys.stderr.write("osa memory export: %s\n" % err)
            return 1
        if not dest:
            out.write(text)
            return 0
        ok, err = json_io.atomic_write(dest, text)
        if not ok:
            sys.stderr.write("osa memory export: %s\n" % err)
            return 1
        sys.stderr.write("wrote %s\n" % dest)
        return 0
    return usage()


def main(argv=None, out=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    out = out or sys.stdout
    if not argv:
        return usage()
    if argv == ["manager"]:
        return manager("help", out)
    if not known(argv):
        return usage()
    cmd = argv[0]
    rest = argv[1:]
    if cmd == "help":
        print_table(out)
        return 0
    if cmd == "manager":
        return manager(rest[0], out, rest[1:])
    if cmd == "ready":
        return ready_cmd(rest, out)
    if cmd == "export":
        return export_site(rest[1:], out)
    if cmd == "audit":
        return audit_cmd(rest, out)
    if cmd == "feeds":
        return feeds_cmd(rest, out)
    if cmd == "alerts" and rest and rest[0] == "push":
        return alerts_push(rest[1:], out)
    if cmd == "jobs" and rest and rest[0] == "check":
        return jobs_check(rest[1:], out)
    if cmd == "report":
        if rest[0] == "daily":
            return report_daily(rest[1:], out)
        if rest[0] == "gate" and len(rest) == 2:
            return report_gate(rest[1], out)
        if rest[0] == "trades":
            return report_trades(rest[1:], out)
        if rest[0] == "trader":
            return report_trader(rest[1:], out)
        return usage()
    if cmd == "memory":
        return memory_cmd(rest, out)
    if cmd == "repo-dir":
        out.write("%s program\n" % _repo())   # the twin reads its own checkout (no env or build path)
        return 0
    if cmd == "ai" and len(rest) >= 3 and rest[0] == "memory":
        return ai_memory(rest[1:], out)
    if cmd == "order":
        data = need_data("order")
        if not data:
            return USAGE_EXIT
        from osa.admin.order_cli import main_order
        return main_order(rest, data, int(time.time()), out, sys.stderr, env("OSA_PUBLIC_OSA_DATA"))
    if cmd == "journal" and rest and rest[0] == "export":
        data = need_data("journal")
        if not data:
            return USAGE_EXIT
        from osa.admin.journal_export import main_journal
        return main_journal(rest, data, int(time.time()), out, sys.stderr)
    if cmd == "status":
        data = need_data("status")
        if not data:
            return USAGE_EXIT
        from osa.admin.core_status import main_status
        return main_status(rest, data, int(time.time()), out, sys.stderr)
    if cmd == "core" and rest and rest[0] in ("create", "preset", "preset-save"):
        data = need_data("core")
        if not data:
            return USAGE_EXIT
        from osa.admin.core_admin import main_core
        return main_core(rest, data, _repo(), int(time.time()), out, sys.stderr)
    if cmd == "core" and len(rest) == 2:
        data = need_data("core")
        if not data:
            return USAGE_EXIT
        if rest[0] == "clear-pause":
            from osa.audit import events as audit
            from osa.report.gate import clear_auto_pause
            audit.install_default(data)
            ok, why = clear_auto_pause(data, rest[1], int(time.time()))
            audit.install(None)
            out.write(("" if ok else "refused: ") + why + "\n")
            return 0 if ok else 1
        if rest[0] == "gate":
            from osa.settings.settings import load_core_file
            cfg, errs = load_core_file(os.path.join(data, "cores", rest[1], "core.json"))
            if cfg is None:
                for e in errs:
                    out.write("refused: %s\n" % e)
                return 1
            if cfg.run_mode != "virtual":
                out.write("refused: the twin runs virtual only (run_mode %s)\n" % cfg.run_mode)
                return 1
            out.write("virtual broker: the twin has no broker account\n")
            return 0
        return usage()
    if cmd == "broker" and rest:
        from osa.audit import events as audit
        from osa.live.switches import clear_halt, halt_on, set_halt
        data = need_data("broker")
        if not data:
            return USAGE_EXIT
        now = int(time.time())
        if rest[0] == "halt":
            audit.install_default(data)
            ok, err = set_halt(data, " ".join(rest[1:]), now)
            audit.install(None)
            if not ok:
                sys.stderr.write("osa broker halt: %s\n" % err)
                return 1
            out.write("HALT on: no core opens a new entry (exits still go)\n")
            return 0
        if rest[0] == "resume":
            confirm = rest[2] if len(rest) == 3 and rest[1] == "--confirm" else ""
            audit.install_default(data)
            ok, err = clear_halt(data, confirm, now)
            audit.install(None)
            if not ok:
                sys.stderr.write("osa broker resume: %s\n" % err)
                return 1
            out.write("HALT off\n")
            return 0
        if rest[0] == "status":
            on, why = halt_on(data)
            out.write(("HALT on: " + why if on else "HALT off") + "\n")
            out.write("broker network: none in the twin (virtual only)\n")
            return 0
        return usage()
    if cmd == "calendar" and len(rest) == 2 and rest[0] == "is-trading-day":
        d = cal.parse_date(rest[1])
        if d is None:
            return usage()
        t = cal.is_trading_day(d)
        out.write("%s %s\n" % (rest[1], "is a trading day" if t else "is not a trading day"))
        return 0 if t else 1
    if cmd == "check" and rest and rest[0] == "--contracts":
        from osa.core.output_root import read_output_root
        from osa.manager.health import contract_file_problems, contract_files
        root = rest[1] if len(rest) >= 2 else ""
        if not root:
            prod_root = env("OSA_PUBLIC_DATA")
            o = read_output_root(prod_root) if prod_root else None
            root = o.root if o is not None and o.handed_over else env("OSA_PUBLIC_OSA_DATA")
        if not root:
            sys.stderr.write("osa check --contracts: name ROOT or set OSA_PUBLIC_OSA_DATA\n")
            return USAGE_EXIT
        bad = contract_file_problems(root, int(time.time()))
        for b in bad:
            out.write(b + "\n")
        if not bad:
            out.write("ok: %d contract files present and fresh under %s\n" % (len(contract_files()), root))
        return 1 if bad else 0
    if cmd == "check" and len(rest) == 1:
        from osa.settings.settings import load_core_file
        cfg, errs = load_core_file(rest[0])
        if cfg is None:
            for e in errs:
                out.write("refused: %s\n" % e)
            return 1
        for w in cfg.warnings:
            out.write("warning: %s\n" % w)
        out.write("ok: %s (%s, %s)\n" % (cfg.name, cfg.model, cfg.run_mode))
        return 0
    if cmd == "cores" and len(rest) == 1:
        from osa.cores.core_host import CoreHost
        host = CoreHost(rest[0], False)   # a look only: nothing written
        for c in host.begin_cycle(int(time.time()), "rescan"):
            out.write("%s: %s%s\n" % (c.core, c.action, " - " + c.detail if c.detail else ""))
        out.write("production: %s\n" % host.production())
        return 0
    if cmd == "regime" and rest:
        from osa.cores.regime import market_regime
        day = cal.parse_date(rest[0])
        if day is None:
            return usage()
        keep = len(rest) >= 2 and rest[1] == "--keep"
        r = market_regime(env("OSA_PUBLIC_OSA_DATA"), env("OSA_PUBLIC_DATA") if keep else "", day)
        out.write(json_io.dump1(r.to_json()) + "\n")
        return 1 if r.label == "unknown" else 0
    if cmd == "daily" and rest:
        from osa.cores.regime import daily_stats, daily_stats_json
        day = cal.parse_date(rest[0])
        if day is None:
            return usage()
        all_ = daily_stats(env("OSA_PUBLIC_OSA_DATA"), "", day)
        pick = {s: all_[s] for s in rest[1:] if s in all_}
        out.write(json_io.dump1(daily_stats_json(pick if len(rest) > 1 else all_)) + "\n")
        return 0
    if cmd == "replay" and rest and rest[0] == "day":
        return replay_day(rest[1:], out)
    if cmd == "replay":
        return replay(rest, out)
    return usage()


def replay_day(args, out):
    """osa replay day --data ROOT --now T [--osa-data DIR] [--ooa-data DIR] (A499, docs/day_diff.md): a day copied
    into the scratch root ROOT, replayed as a restart would replay it. The day cores (ROOT/cores/<core>/<day>/
    inputs.jsonl) go through one manager cycle at `now` (the same code as every restart), with no jobs, no scoring, no
    trade_memory store and no AI call (the recorded replies answer, anything else is refused as under the kill
    switch). The hold cores (ROOT/hold/<core>/core.json and hold/steps.jsonl) are rebuilt from their steps. ROOT must
    hold a REPLAY_ROOT file and not be the live data root (OSA_PUBLIC_DATA). One JSON line per note."""
    from osa.hold.manager import HoldCore
    from osa.manager.sip_manager import ManagerOptions, SipManager
    from osa.settings.settings import load_core_file
    root = osa_data = ooa_data = ""
    now = None
    i = 0
    while i < len(args):
        if i + 1 >= len(args):
            return usage()
        k, v = args[i], args[i + 1]
        i += 2
        if k == "--data":
            root = v
        elif k == "--osa-data":
            osa_data = v
        elif k == "--ooa-data":
            ooa_data = v
        elif k == "--now":
            now = cal.parse_time(v)
            if now is None:
                return usage()
        else:
            return usage()
    if not root or not now:
        return usage()
    live = env("OSA_PUBLIC_DATA")
    if not os.path.exists(os.path.join(root, "REPLAY_ROOT")) or (
            live and os.path.realpath(live) == os.path.realpath(root)):
        sys.stderr.write("osa replay day: %s is not a scratch replay root (no REPLAY_ROOT file, or the live data "
                         "root)\n" % root)
        return USAGE_EXIT

    def note(part, n):
        out.write(json.dumps({"note": n, "part": part}, ensure_ascii=False, separators=(",", ":")) + "\n")
    rc = 0
    hold = os.path.join(root, "hold")   # the hold cores: rebuilt from steps.jsonl (book.json is not copied)
    for name in sorted(os.listdir(hold)) if os.path.isdir(hold) else []:
        d = os.path.join(hold, name)
        if not os.path.isdir(d):
            continue
        cfg, errs = load_core_file(os.path.join(d, "core.json"))
        if cfg is None:
            note(name, "refused core.json: " + (errs[0] if errs else "?"))
            rc = 1
            continue
        notes = []
        HoldCore(name, os.path.join(d, "hold"), cfg, None).load(notes)
        for n in notes:
            note(name, n)
    if os.path.isdir(os.path.join(root, "cores")):   # the day cores: one manager cycle (a restart's replay)
        o = ManagerOptions(prod_data=root, osa_data=osa_data or env("OSA_PUBLIC_OSA_DATA"), ooa_data=ooa_data,
                           prompt_dir=env("OSA_PUBLIC_PROMPTS"), lag_sec=int(env("OSA_PUBLIC_LAG_SEC") or "75"),
                           run_jobs=False, memory=False, scoring=False, no_ai_calls=True)
        for n in SipManager(o).cycle(now):
            note("manager", n)
    return rc


def replay(args, out):
    from osa.cores.runner import run_day
    from osa.settings.settings import load_core_file
    from osa.store.market_source import FixtureSource
    a, recorded = {}, False
    i = 0
    while i < len(args):
        k = args[i]
        if k == "--recorded":
            recorded = True
        elif k.startswith("--") and i + 1 < len(args):
            a[k[2:]] = args[i + 1]
            i += 1
        else:
            return usage()
        i += 1
    if not all(k in a for k in ("core", "fixture", "day")):
        return usage()
    cfg, errs = load_core_file(a["core"])
    if cfg is None:
        for e in errs:
            out.write("refused: %s\n" % e)
        return 1
    if recorded:
        cfg.ai.backend = "recorded"
    day = cal.parse_date(a["day"])
    if day is None:
        return usage()
    s = run_day(cfg, FixtureSource(a["fixture"]), day, a.get("out", ""), a.get("prompts", ""))
    out.write(json_io.dump1(s.to_json()) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
