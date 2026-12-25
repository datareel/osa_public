# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The readiness rules (A497), case for case from the engine's cpp/tests/test_ready_policy.py: the news pool (one
source down, all but one, all), the rows outside news unchanged, a level set by hand, a refused rules file, the text
against osa ready's own, and `osa ready write` / `osa ready --policy` on a scratch data folder (synthetic runs)."""
import copy
import glob
import io
import json
import os
import unittest
from unittest import mock

from osa.cli import osa_cli as C
from osa.ready import policy as rp
from tests import scen


def news(name, used=True, bad=False, disabled=False, status="PASS", paid=True):
    base = "%s news (%s): keys: X set; log: %s" % (name, "paid" if paid else "free",
                                                  "1 auth errors" if bad else "no auth error")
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
    return [{"check": 4, "id": "disk", "name": "disk", "status": "PASS", "reason": "120 GB free", "scope": "system",
             "blocks": False},
            {"check": 11, "id": "key:qdata_sip", "name": "paid qdata_sip", "status": "FAIL",
             "reason": "quotes: 2 auth errors; nothing backs it up", "scope": "system", "blocks": False,
             "facts": {"provider": "qdata_sip", "group": "data", "paid": True, "used": True, "bad": True,
                       "disabled": False, "log_bad": True, "backed": False, "reason_base": "quotes: 2 auth errors"}},
            {"check": 11, "id": "ssh:backup_node", "name": "ssh backup_node", "status": "FAIL",
             "reason": "no path in etc/ready.json", "scope": "system", "blocks": False}]


POLICY = {"schema": "ready_policy/1", "news_pool": {"enabled": True, "groups": ["news"]}, "levels": []}
NAMES = ["nwa", "nwb", "nwc", "nwd", "email"]


def st(run, rid):
    for r in run["checks"]:
        if r["id"] == rid:
            return r["status"]
    return "(no row)"


def why(run, rid):
    return next(r["reason"] for r in run["checks"] if r["id"] == rid)


def pool(down, status_down="WARN", extra=()):
    rows = [news(n, bad=n in down, status=status_down if n in down else "PASS", paid=n not in ("nwd", "email"))
            for n in NAMES]
    return run_of(rows + list(extra) + other_rows())


def cli(argv, data, stdin=""):
    out, err = io.StringIO(), io.StringIO()
    with mock.patch.dict(os.environ, {"OSA_PUBLIC_DATA": data, "OSA_PUBLIC_OSA_DATA": ""}), \
            mock.patch("sys.stderr", err), mock.patch("sys.stdin", io.StringIO(stdin)):
        rc = C.main(argv, out)
    return rc, out.getvalue(), err.getvalue()


class ReadyPolicy(unittest.TestCase):
    def test_one_source_down_is_a_degraded_warn(self):
        r = rp.apply_policy(pool({"nwc"}), POLICY, "p")
        self.assertEqual(st(r, "key:nwc"), "WARN")
        self.assertIn("degraded: news sources down: nwc (4 of 5 in use answer)", why(r, "key:nwc"))
        self.assertNotIn("backed up", why(r, "key:nwc"))
        self.assertTrue(all(st(r, "key:" + n) == "PASS" for n in NAMES if n != "nwc"))
        self.assertEqual(r["policy"]["changed"], ["key:nwc"])

    def test_all_but_one_and_all_down(self):
        r = rp.apply_policy(pool({"nwa", "nwb", "nwc", "nwd"}), POLICY, "p")
        for n in ("nwa", "nwb", "nwc", "nwd"):
            self.assertEqual(st(r, "key:" + n), "WARN")
            self.assertIn("degraded: news sources down: nwa, nwb, nwc, nwd (1 of 5 in use answer)", why(r, "key:" + n))
        self.assertEqual(st(r, "key:email"), "PASS")
        r = rp.apply_policy(pool(set(NAMES)), POLICY, "p")
        for n in NAMES:
            self.assertEqual(st(r, "key:" + n), "FAIL")
            self.assertIn("every news source is down (nwa, nwb, nwc, nwd, email)", why(r, "key:" + n))
        self.assertEqual(r["verdict"], "FAIL")
        self.assertEqual(r["counts"]["fail"], 7)

    def test_a_cpp_fail_becomes_the_warn_and_other_rows_keep_their_level(self):
        r = rp.apply_policy(pool({"email"}, status_down="FAIL"), POLICY, "p")
        self.assertEqual(st(r, "key:email"), "WARN")
        self.assertIn("4 of 5 in use answer", why(r, "key:email"))
        extra = [news("nwe", used=False), news("nwf", disabled=True, status="DISABLED", paid=False)]
        r = rp.apply_policy(pool({"nwc"}, extra=extra), POLICY, "p")
        self.assertIn("(4 of 5 in use answer)", why(r, "key:nwc"))
        self.assertEqual(st(r, "key:nwf"), "DISABLED")
        self.assertEqual(st(r, "key:nwe"), "PASS")
        self.assertEqual(st(r, "key:qdata_sip"), "FAIL")
        self.assertEqual(why(r, "key:qdata_sip"), "quotes: 2 auth errors; nothing backs it up")
        self.assertEqual((st(r, "ssh:backup_node"), st(r, "disk")), ("FAIL", "PASS"))
        self.assertEqual(r["verdict"], "FAIL")
        self.assertEqual(r["counts"], {"pass": 6, "warn": 1, "fail": 2, "skip": 0, "disabled": 1})

    def test_news_pool_off_and_levels_by_hand(self):
        off = copy.deepcopy(POLICY)
        off["news_pool"]["enabled"] = False
        r = rp.apply_policy(pool(set(NAMES), status_down="FAIL"), off, "p")
        self.assertTrue(why(r, "key:nwa").endswith("; nothing backs it up"))
        self.assertEqual(r["policy"]["changed"], [])
        lv = copy.deepcopy(POLICY)
        lv["levels"] = [{"id": "ssh:*", "from": "FAIL", "to": "WARN", "why": "the backup key is new"}]
        r = rp.apply_policy(pool(set()), lv, "p")
        self.assertEqual(st(r, "ssh:backup_node"), "WARN")
        self.assertIn("(rules file: FAIL -> WARN: the backup key is new)", why(r, "ssh:backup_node"))
        self.assertEqual(st(r, "key:qdata_sip"), "FAIL")

    def test_news_service_rows_follow_the_pool(self):
        # A502: the news services' status rows (check 3): one down is a WARN while another answers
        def svc(name, status="PASS", reason="provider x (primary x), updated 20 s ago"):
            rid = "service:news" if name == "" else "service:news_" + name
            return {"check": 3, "id": rid, "name": rid.replace(":", " "), "status": status, "reason": reason,
                    "scope": "system", "blocks": False}
        aux = svc("nwa", "FAIL", "not ok: provider ? (primary nwa), updated 60 s ago; last error: nwa: HTTP 402")
        r = rp.apply_policy(pool(set(), extra=[svc(""), svc("nwb"), copy.deepcopy(aux)]), POLICY, "p")
        self.assertEqual(st(r, "service:news_nwa"), "WARN")
        self.assertIn("HTTP 402", why(r, "service:news_nwa"))
        self.assertIn("degraded: news services down: news_nwa (2 of 3 answer)", why(r, "service:news_nwa"))
        self.assertEqual(st(r, "service:news"), "PASS")
        self.assertIn("service:news_nwa", r["policy"]["changed"])
        self.assertEqual(r["counts"]["warn"], 1)
        # every news service down but a key row answers: still degraded
        r = rp.apply_policy(pool(set(), extra=[svc("", "FAIL"), svc("nwa", "FAIL")]), POLICY, "p")
        self.assertEqual((st(r, "service:news"), st(r, "service:news_nwa")), ("WARN", "WARN"))
        # every news service and every news source down: the FAILs stay
        r = rp.apply_policy(pool(set(NAMES), extra=[svc("", "FAIL"), svc("nwa", "FAIL")]), POLICY, "p")
        self.assertEqual((st(r, "service:news"), st(r, "service:news_nwa")), ("FAIL", "FAIL"))
        # a service that is not news keeps its level; the rule off keeps the C++ level
        bars = {"check": 3, "id": "service:bars", "name": "service bars", "status": "FAIL", "reason": "stale",
                "scope": "system", "blocks": False}
        r = rp.apply_policy(pool(set(), extra=[bars, svc("")]), POLICY, "p")
        self.assertEqual(st(r, "service:bars"), "FAIL")
        off = copy.deepcopy(POLICY)
        off["news_pool"]["enabled"] = False
        r = rp.apply_policy(pool(set(), extra=[svc(""), copy.deepcopy(aux)]), off, "p")
        self.assertEqual(st(r, "service:news_nwa"), "FAIL")

    def test_a_refused_rules_file_keeps_the_levels(self):
        t = scen.scratch("ready_policy_bad")
        bad = os.path.join(t, "ready_policy.json")
        err = ""
        for text, word in (("{", "not readable"), ('{"schema": "x"}', "schema"),
                           ('{"schema": "ready_policy/1", "levels": [{"id": "a", "from": "FAIL", "to": "OK"}]}',
                            "levels[0]"),
                           ('{"schema": "ready_policy/1", "extra": 1}', "unknown key")):
            with open(bad, "w") as f:
                f.write(text)
            p, err = rp.load_policy(bad)
            self.assertIsNone(p)
            self.assertIn(word, err)
        r = rp.apply_policy(pool({"nwc"}), None, bad, err)
        self.assertEqual(st(r, "ready_policy"), "WARN")
        self.assertIn("(the C++ levels kept)", why(r, "ready_policy"))
        self.assertIn("backed up", why(r, "key:nwc"))
        p, err = rp.load_policy(os.path.join(scen.REPO, "etc", "ready_policy.json"))
        self.assertEqual(err, "")
        self.assertTrue(p["news_pool"]["enabled"])

    def test_the_text_is_osa_readys_own(self):
        r = rp.apply_policy(pool({"nwc"}), POLICY, "p")
        lines = rp.render_text(r).splitlines()
        self.assertEqual(lines[0], "osa ready 2026-12-24T09:00:00 (production public, feeds owner osa)")
        self.assertTrue(lines[1].startswith("PASS 11 paid nwa: nwa news (paid)"), lines[1])
        self.assertEqual(lines[-1], "== FAIL: 5 pass, 1 warn, 2 fail, 0 skip")
        from osa.ready.ready import render_ready_text
        self.assertEqual(render_ready_text(r), rp.render_text(r))

    def test_ready_write_refuses_a_bad_run_and_writes_a_good_one(self):
        t = scen.scratch("ready_policy_write")
        for bad in ("not json", '{"schema": "ready/1"}',
                    json.dumps(dict(run_of([{"check": 1, "id": "x", "status": "OK"}]), verdict="PASS"))):
            rc, _, err = cli(["ready", "write"], t, bad)
            self.assertEqual(rc, 64, bad)
            self.assertIn("refused", err)
        self.assertEqual(glob.glob(os.path.join(t, "var", "ready", "*.json")), [])
        good = rp.apply_policy(pool(set(NAMES)), POLICY, "p")
        rc, _, _ = cli(["ready", "write"], t, rp.dump(good))
        self.assertEqual(rc, 1)
        self.assertTrue(os.path.exists(os.path.join(t, "var", "ready", "2026-12-24_0900.json")))
        with open(os.path.join(t, "var", "alerts.jsonl")) as f:
            self.assertIn("ready_fail:2026-12-24", f.read())

    def test_ready_policy_run_end_to_end(self):
        t = scen.scratch("ready_policy_e2e")
        rc, out, _ = cli(["ready", "--policy", "--only", "disk", "--now", "2026-12-24T09:00:00"], t)
        self.assertIn(rc, (0, 1))
        files = sorted(glob.glob(os.path.join(t, "var", "ready", "2*_*.json")))
        self.assertEqual(len(files), 1)
        with open(files[0]) as f:
            w = json.load(f)
        with open(os.path.join(t, "var", "ready", "latest.json")) as f:
            self.assertEqual(w, json.load(f))
        self.assertEqual(w["schema"], "ready/1")
        self.assertEqual(w["policy"]["script"], "automate/osa_ready_policy.py")
        self.assertTrue(out.splitlines()[-1].startswith("== " + w["verdict"] + ":"))
        for f in glob.glob(os.path.join(t, "var", "ready", "*.json")):
            os.remove(f)
        rc, out, _ = cli(["ready", "--policy", "--print", "--json", "--only", "disk"], t)
        self.assertEqual(json.loads(out)["schema"], "ready/1")
        self.assertEqual(glob.glob(os.path.join(t, "var", "ready", "*.json")), [])


if __name__ == "__main__":
    unittest.main()
