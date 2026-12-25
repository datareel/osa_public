#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# CTest ready_policy (CHANGELOG A497): the readiness rules script automate/osa_ready_policy.py.
#   test_ready_policy.py REPO OSA
# The rules on synthetic runs (the news pool: one source down, all but one, all; the rows outside news unchanged;
# a level set by hand; a refused rules file), the text it prints against osa ready's own, and one run end to end on
# a scratch data root: the facts osa ready gives, `osa ready write` (refuses a bad run), the files it writes.
import copy
import glob
import importlib.util
import json
import os
import subprocess
import sys
import tempfile

REPO, OSA = sys.argv[1], sys.argv[2]
sys.dont_write_bytecode = True   # nothing written into the checkout
spec = importlib.util.spec_from_file_location("ready_policy", os.path.join(REPO, "osa_prod", "automate", "osa_ready_policy.py"))
rp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rp)
fails = []


def check(ok, what):
    if not ok:
        fails.append(what)
        print("FAIL " + what)


def news(name, used=True, bad=False, disabled=False, status="PASS", paid=True):
    base = "%s news (%s): keys: X set; log: %s" % (name, "paid" if paid else "free", "1 auth errors" if bad else "no auth error")
    return {"check": 11, "id": "key:" + name, "name": ("paid " if paid else "free ") + name, "status": status,
            "reason": base + ("; backed up (the other sources answer)" if bad and status == "WARN" else
                              "; nothing backs it up" if bad else ""),
            "scope": "system", "blocks": False,
            "facts": {"provider": name, "group": "news", "paid": paid, "used": used, "bad": bad, "disabled": disabled,
                      "log_bad": bad, "backed": bad and status == "WARN", "reason_base": base}}


def run_of(rows):
    return {"schema": "ready/1", "day": "2026-12-24", "run": "0900", "time": "2026-12-24T09:00:00", "ts": 1798120800,
            "production": "public", "feeds_owner": "osa", "verdict": "PASS", "blocks_prod": False, "counts": {},
            "checks": rows}


def other_rows():
    return [{"check": 4, "id": "disk", "name": "disk", "status": "PASS", "reason": "120 GB free", "scope": "system", "blocks": False},
            {"check": 11, "id": "key:alpaca_sip", "name": "paid alpaca_sip", "status": "FAIL", "reason": "quotes: 2 auth errors; nothing backs it up",
             "scope": "system", "blocks": False,
             "facts": {"provider": "alpaca_sip", "group": "data", "paid": True, "used": True, "bad": True, "disabled": False,
                       "log_bad": True, "backed": False, "reason_base": "quotes: 2 auth errors"}},
            {"check": 11, "id": "ssh:backup_node", "name": "ssh backup_node", "status": "FAIL", "reason": "no path in etc/ready.json",
             "scope": "system", "blocks": False}]


POLICY = {"schema": "ready_policy/1", "news_pool": {"enabled": True, "groups": ["news"]}, "levels": []}
NAMES = ["finviz", "alpaca", "benzinga", "nasdaq", "email"]


def st(run, rid):
    for r in run["checks"]:
        if r["id"] == rid:
            return r["status"]
    return "(no row)"


def why(run, rid):
    return next(r["reason"] for r in run["checks"] if r["id"] == rid)


def pool(down, status_down="WARN", extra=()):
    rows = [news(n, bad=n in down, status=status_down if n in down else "PASS", paid=n not in ("nasdaq", "email")) for n in NAMES]
    return run_of(rows + list(extra) + other_rows())


# 1 one news source down (the Benzinga key refused): a degraded WARN naming it; the others pass
r = rp.apply_policy(pool({"benzinga"}), POLICY, "p")
check(st(r, "key:benzinga") == "WARN", "one down: WARN")
check("degraded: news sources down: benzinga (4 of 5 in use answer)" in why(r, "key:benzinga"), "one down: names it: " + why(r, "key:benzinga"))
check("backed up" not in why(r, "key:benzinga"), "one down: the C++ suffix replaced")
check(all(st(r, "key:" + n) == "PASS" for n in NAMES if n != "benzinga"), "one down: the others pass")
check(r["policy"]["changed"] == ["key:benzinga"], "one down: the change is listed")

# 2 every news source but the mailbox down: each a WARN naming all four, the mailbox passes
r = rp.apply_policy(pool({"finviz", "alpaca", "benzinga", "nasdaq"}), POLICY, "p")
for n in ("finviz", "alpaca", "benzinga", "nasdaq"):
    check(st(r, "key:" + n) == "WARN", "all but one: %s WARN" % n)
    check("degraded: news sources down: finviz, alpaca, benzinga, nasdaq (1 of 5 in use answer)" in why(r, "key:" + n),
          "all but one: names all four")
check(st(r, "key:email") == "PASS", "all but one: the mailbox passes")

# 3 every news source down (the mailbox too): each a FAIL, the run FAILs
r = rp.apply_policy(pool(set(NAMES)), POLICY, "p")
for n in NAMES:
    check(st(r, "key:" + n) == "FAIL", "all down: %s FAIL" % n)
    check("every news source is down (finviz, alpaca, benzinga, nasdaq, email)" in why(r, "key:" + n), "all down: says so")
check(r["verdict"] == "FAIL" and r["counts"]["fail"] == 7, "all down: verdict FAIL, 5 news + 2 others: %s" % r["counts"])

# a source the C++ level already FAILed (nothing in its backup list) is a WARN while another news source answers
r = rp.apply_policy(pool({"email"}, status_down="FAIL"), POLICY, "p")
check(st(r, "key:email") == "WARN" and "4 of 5 in use answer" in why(r, "key:email"), "a C++ FAIL becomes the degraded WARN")

# disabled and unused sources are not in the pool; the rows outside news keep the C++ level and reason
extra = [news("wires", used=False), news("google", disabled=True, status="DISABLED", paid=False)]
r = rp.apply_policy(pool({"benzinga"}, extra=extra), POLICY, "p")
check("(4 of 5 in use answer)" in why(r, "key:benzinga"), "unused / disabled not counted")
check(st(r, "key:google") == "DISABLED" and st(r, "key:wires") == "PASS", "unused / disabled rows unchanged")
check(st(r, "key:alpaca_sip") == "FAIL" and why(r, "key:alpaca_sip") == "quotes: 2 auth errors; nothing backs it up",
      "a data provider keeps its level")
check(st(r, "ssh:backup_node") == "FAIL" and st(r, "disk") == "PASS", "other checks keep their level")
check(r["verdict"] == "FAIL" and r["counts"] == {"pass": 6, "warn": 1, "fail": 2, "skip": 0, "disabled": 1}, "counts: %s" % r["counts"])

# the news rule off: the C++ levels stay
off = copy.deepcopy(POLICY)
off["news_pool"]["enabled"] = False
r = rp.apply_policy(pool(set(NAMES), status_down="FAIL"), off, "p")
check(why(r, "key:finviz").endswith("; nothing backs it up") and r["policy"]["changed"] == [], "news_pool off: unchanged")

# a level set by hand (a shell pattern), after the news rule
lv = copy.deepcopy(POLICY)
lv["levels"] = [{"id": "ssh:*", "from": "FAIL", "to": "WARN", "why": "the backup key is new"}]
r = rp.apply_policy(pool(set()), lv, "p")
check(st(r, "ssh:backup_node") == "WARN" and "(rules file: FAIL -> WARN: the backup key is new)" in why(r, "ssh:backup_node"),
      "levels: FAIL -> WARN")
check(st(r, "key:alpaca_sip") == "FAIL", "levels: only the matching rows")

# a refused rules file: the C++ levels kept and a WARN row says why
with tempfile.TemporaryDirectory() as t:
    bad = os.path.join(t, "ready_policy.json")
    for text, word in (("{", "not readable"), ('{"schema": "x"}', "schema"), ('{"schema": "ready_policy/1", "levels": [{"id": "a", "from": "FAIL", "to": "OK"}]}', "levels[0]"),
                       ('{"schema": "ready_policy/1", "extra": 1}', "unknown key")):
        open(bad, "w").write(text)
        p, err = rp.load_policy(bad)
        check(p is None and word in err, "refused (%s): %s" % (word, err))
    r = rp.apply_policy(pool({"benzinga"}), None, bad, err)
    check(st(r, "ready_policy") == "WARN" and "(the C++ levels kept)" in why(r, "ready_policy"), "refused: a WARN row")
    check("backed up" in why(r, "key:benzinga"), "refused: the C++ reason kept")
    p, err = rp.load_policy(os.path.join(REPO, "etc", "ready_policy.json"))
    check(p is not None and err == "" and p["news_pool"]["enabled"], "the repo's rules file loads: " + err)

# A502: the news services' status rows (check 3) follow the pool rule: marketaux's HTTP 402 on 12/24 is a WARN
def svc(name, status="PASS", reason="provider x (primary x), updated 20 s ago"):
    rid = "service:news" if name == "" else "service:news_" + name
    return {"check": 3, "id": rid, "name": rid.replace(":", " "), "status": status, "reason": reason, "scope": "system",
            "blocks": False}


aux = svc("marketaux", "FAIL", "not ok: provider ? (primary marketaux), updated 60 s ago; last error: marketaux: HTTP 402 from marketaux_news")
r = rp.apply_policy(pool(set(), extra=[svc(""), svc("sec"), copy.deepcopy(aux)]), POLICY, "p")
check(st(r, "service:news_marketaux") == "WARN", "one news service down: WARN")
check("HTTP 402" in why(r, "service:news_marketaux") and
      "degraded: news services down: news_marketaux (2 of 3 answer)" in why(r, "service:news_marketaux"),
      "one news service down: names it: " + why(r, "service:news_marketaux"))
check(st(r, "service:news") == "PASS" and "service:news_marketaux" in r["policy"]["changed"], "the others pass, the change listed")
check(r["counts"]["warn"] == 1, "counted as a warn: %s" % r["counts"])
# every news service down but a key row answers: still degraded
r = rp.apply_policy(pool(set(), extra=[svc("", "FAIL"), svc("marketaux", "FAIL")]), POLICY, "p")
check(st(r, "service:news") == "WARN" and st(r, "service:news_marketaux") == "WARN", "services down, a source up: WARN")
# every news service and every news source down: the FAILs stay
r = rp.apply_policy(pool(set(NAMES), extra=[svc("", "FAIL"), svc("marketaux", "FAIL")]), POLICY, "p")
check(st(r, "service:news") == "FAIL" and st(r, "service:news_marketaux") == "FAIL", "everything down: FAIL")
# a service that is not news keeps its level; the rule off keeps the C++ level
r = rp.apply_policy(pool(set(), extra=[{"check": 3, "id": "service:bars", "name": "service bars", "status": "FAIL",
                                         "reason": "stale", "scope": "system", "blocks": False}, svc("")]), POLICY, "p")
check(st(r, "service:bars") == "FAIL", "a market service keeps its FAIL")
r = rp.apply_policy(pool(set(), extra=[svc(""), copy.deepcopy(aux)]), off, "p")
check(st(r, "service:news_marketaux") == "FAIL", "news_pool off: the service FAIL stays")

# the text is osa ready's own
r = rp.apply_policy(pool({"benzinga"}), POLICY, "p")
lines = rp.render_text(r).splitlines()
check(lines[0] == "osa ready 2026-12-24T09:00:00 (production public, feeds owner osa)", "text: head")
check(lines[1].startswith("PASS 11 paid finviz: finviz news (paid)"), "text: row: " + lines[1])
check(lines[-1] == "== FAIL: 5 pass, 1 warn, 2 fail, 0 skip", "text: tail: " + lines[-1])

# end to end on a scratch data root: osa's facts, `osa ready write`, the files
with tempfile.TemporaryDirectory() as t:
    env = dict(os.environ, OSA_PROD_DATA=t, OSA_DATA=os.path.join(t, "osa"), OSA_OOA_DATA=os.path.join(t, "ooa"),
               OSA_READY_POLICY_OSA=OSA, OSA_READY_PROC=os.path.join(t, "proc"), HOME=t)
    p = subprocess.run([OSA, "ready", "--print", "--json", "--only", "keys"], env=env, stdout=subprocess.PIPE)
    run = json.loads(p.stdout)
    keyrows = [x for x in run["checks"] if x["id"].startswith("key:") and "facts" in x]
    check(any(x["facts"]["group"] == "news" for x in keyrows), "osa ready: the provider rows carry their facts")
    check(all(set(x["facts"]) >= {"provider", "group", "used", "bad", "disabled", "reason_base"} for x in keyrows), "facts: every field")
    script = os.path.join(REPO, "osa_prod", "automate", "osa_ready_policy.py")
    p = subprocess.run([sys.executable, script, "--only", "keys,disk"], env=env, stdout=subprocess.PIPE)
    check(p.returncode in (0, 1), "the script ran: exit %d" % p.returncode)
    files = sorted(glob.glob(os.path.join(t, "var", "ready", "2*_*.json")))
    check(len(files) == 1 and os.path.exists(os.path.join(t, "var", "ready", "latest.json")), "written: %s" % files)
    if files:
        w = json.load(open(files[0]))
        check(w["schema"] == "ready/1" and w["policy"]["script"] == "automate/osa_ready_policy.py", "the file is ready/1, with the rules named")
        check(w == json.load(open(os.path.join(t, "var", "ready", "latest.json"))), "latest.json is the run")
        check(p.stdout.decode().splitlines()[-1].startswith("== " + w["verdict"] + ":"), "printed the written verdict")
    # --print writes nothing; --json prints the run
    for f in glob.glob(os.path.join(t, "var", "ready", "*.json")):
        os.remove(f)
    p = subprocess.run([sys.executable, script, "--print", "--json", "--only", "disk"], env=env, stdout=subprocess.PIPE)
    check(json.loads(p.stdout)["schema"] == "ready/1" and not glob.glob(os.path.join(t, "var", "ready", "*.json")), "--print writes nothing")
    # bad options: osa's own exit 64
    p = subprocess.run([sys.executable, script, "--no-such-option"], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    check(p.returncode == 64, "bad options: exit %d" % p.returncode)
    # osa ready write refuses a run that is not ready/1, and writes nothing
    for bad in ("not json", '{"schema": "ready/1"}', json.dumps(dict(run_of([{"check": 1, "id": "x", "status": "OK"}]), verdict="PASS"))):
        p = subprocess.run([OSA, "ready", "write"], env=env, input=bad.encode(), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        check(p.returncode == 64 and b"refused" in p.stderr, "ready write refuses: %r" % bad[:30])
    check(not glob.glob(os.path.join(t, "var", "ready", "*.json")), "a refused run writes nothing")
    # a good run with a FAIL: written, exit 1, the FAIL alert raised as osa ready raises it
    good = rp.apply_policy(pool(set(NAMES)), POLICY, "p")
    p = subprocess.run([OSA, "ready", "write"], env=env, input=rp.dump(good).encode(), stdout=subprocess.PIPE)
    check(p.returncode == 1 and os.path.exists(os.path.join(t, "var", "ready", "2026-12-24_0900.json")), "ready write: written, exit 1 on a FAIL")
    alerts = open(os.path.join(t, "var", "alerts.jsonl")).read() if os.path.exists(os.path.join(t, "var", "alerts.jsonl")) else ""
    check("ready_fail:2026-12-24" in alerts, "ready write: the FAIL alert")
    # the fallback: an osa that prints no run -> the C++ check runs on its own
    fake = os.path.join(t, "fake_osa")
    open(fake, "w").write("#!/bin/bash\nif [ \"$3\" = --json ]; then echo garbage; exit 3; fi\necho \"C++ ALONE $*\"\nexit 0\n")
    os.chmod(fake, 0o755)
    p = subprocess.run([sys.executable, script, "--only", "disk"], env=dict(env, OSA_READY_POLICY_OSA=fake), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    check(p.stdout.decode().strip() == "C++ ALONE ready --only disk" and b"runs on its own" in p.stderr, "fallback: %r" % p.stdout)

print("ready_policy: %d failed" % len(fails))
sys.exit(1 if fails else 0)
