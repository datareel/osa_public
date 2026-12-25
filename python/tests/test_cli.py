# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""osa, the command line: the table, a bad command, and each command once on a scratch data folder."""
import io
import json
import os
import unittest
from unittest import mock

from osa.cli import osa_cli as C
from osa.core import json_io
from tests import scen


def run(argv, data="", osa=""):
    out, err = io.StringIO(), io.StringIO()
    envs = {"OSA_PUBLIC_DATA": data, "OSA_PUBLIC_OSA_DATA": osa}
    with mock.patch.dict(os.environ, envs), mock.patch("sys.stderr", err):
        rc = C.main(argv, out)
    return rc, out.getvalue(), err.getvalue()


class Cli(unittest.TestCase):
    def setUp(self):
        self.prod_root = scen.scratch("cli_prod_root")
        j, _ = json_io.read_json(os.path.join(scen.REPO, "cores/public/core.json"))
        json_io.atomic_write(os.path.join(self.prod_root, "cores/public/core.json"), json.dumps(j))

    def test_help_and_bad_commands(self):
        rc, out, _ = run(["help"])
        self.assertEqual(rc, 0)
        for words, _, _ in C.COMMANDS:
            self.assertIn("osa " + words, out)
        self.assertEqual(run([])[0], 64)
        self.assertEqual(run(["nosuch"])[0], 64)
        self.assertEqual(run(["broker", "check"])[0], 64)    # not in the twin
        self.assertEqual(run(["core", "promote", "x"])[0], 64)
        self.assertEqual(run(["manager"])[0], 0)              # the manager's help
        self.assertEqual(run(["manager", "ensure"], self.prod_root)[0], 64)

    def test_every_dispatched_word_is_in_the_table(self):
        src = json_io.read_text(C.__file__)
        for w in ("manager", "ready", "export", "audit", "report", "memory", "ai", "core", "broker", "calendar",
                  "check", "cores", "regime", "daily", "replay", "help"):
            self.assertIn('cmd == "%s"' % w, src)
            self.assertTrue(any(c[0].split(" ")[0] == w for c in C.COMMANDS), w)

    def test_each_command_is_listed_once(self):
        # the engine's help test: no command listed twice (a copied line in the table), and the third-word commands a
        # dispatcher has are listed (osa_services news hot list)
        from osa.cli import osa_services as D
        from osa.data.news import cli as N
        words = [c[0] for c in C.COMMANDS]
        self.assertEqual(sorted(w for w in set(words) if words.count(w) > 1), [])
        groups = [g[0] for g in D.GROUPS]
        self.assertEqual(sorted(g for g in set(groups) if groups.count(g) > 1), [])
        self.assertIn("hot list --live", N.USAGE)
        self.assertEqual(N.USAGE.count("| event --text"), 1)

    def test_data_folder_is_required(self):
        rc, _, err = run(["broker", "status"])
        self.assertEqual(rc, 64)
        self.assertIn("OSA_PUBLIC_DATA", err)

    def test_check_cores_calendar(self):
        rc, out, _ = run(["check", os.path.join(scen.REPO, "cores/public/core.json")])
        self.assertEqual((rc, out.startswith("ok: public")), (0, True))
        bad = os.path.join(self.prod_root, "bad.json")
        json_io.atomic_write(bad, '{"name": "x", "no_such_key": 1}')
        self.assertEqual(run(["check", bad])[0], 1)
        rc, out, _ = run(["cores", self.prod_root])
        self.assertIn("public: started", out)
        self.assertFalse(os.path.exists(os.path.join(self.prod_root, "cores/public/var")))   # a look only
        self.assertEqual(run(["calendar", "is-trading-day", "2026-12-11"])[0], 0)
        self.assertEqual(run(["calendar", "is-trading-day", "2026-12-25"])[0], 1)
        self.assertEqual(run(["calendar", "is-trading-day", "12/25"])[0], 64)

    def test_broker_halt_status_resume(self):
        self.assertEqual(run(["broker", "halt", "test", "stop"], self.prod_root)[0], 0)
        rc, out, _ = run(["broker", "status"], self.prod_root)
        self.assertIn("HALT on", out)
        self.assertIn(": test stop", out)
        self.assertEqual(run(["broker", "resume"], self.prod_root)[0], 1)
        self.assertEqual(run(["broker", "resume", "--confirm", "RESUME"], self.prod_root)[0], 0)
        self.assertIn("HALT off", run(["broker", "status"], self.prod_root)[1])
        events = "".join(json_io.read_text(os.path.join(self.prod_root, "audit", f)) or ""
                         for f in sorted(os.listdir(os.path.join(self.prod_root, "audit"))) if f.endswith(".jsonl"))
        self.assertIn('"halt"', events)

    def test_core_gate_and_clear_pause(self):
        rc, out, _ = run(["core", "gate", "public"], self.prod_root)
        self.assertEqual(rc, 0)
        self.assertIn("virtual broker", out)
        rc, out, _ = run(["core", "clear-pause", "public"], self.prod_root)
        self.assertEqual(rc, 1)
        self.assertIn("is not paused", out)

    def test_ready_print_writes_nothing(self):
        before = sorted(os.listdir(self.prod_root))
        rc, out, _ = run(["ready", "--print", "--now", "2026-12-11T09:00"], self.prod_root)
        self.assertIn(rc, (0, 1))
        self.assertIn("AI login: the twin calls no AI model", out)
        self.assertEqual(sorted(os.listdir(self.prod_root)), before)
        rc, out, _ = run(["ready", "--now", "2026-12-11T09:00", "--json"], self.prod_root)
        self.assertEqual(json.loads(out)["schema"], "ready/1")
        self.assertTrue(os.path.exists(os.path.join(self.prod_root, "var/ready/latest.json")))
        self.assertEqual(run(["ready", "--bogus"], self.prod_root)[0], 64)

    def test_reports_and_memory(self):
        rc, out, _ = run(["report", "gate", "public"], self.prod_root)
        self.assertEqual(rc, 0)
        self.assertIn("no gate file", out)
        rc, out, _ = run(["report", "daily", "--day", "2026-12-11", "--json"], self.prod_root)
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["day"], "2026-12-11")
        rc, out, _ = run(["memory", "status"], self.prod_root)
        self.assertEqual((rc, json.loads(out)["backend"]), (0, "jsonl"))
        self.assertEqual(run(["memory", "export"], self.prod_root)[:2], (0, ""))
        self.assertEqual(run(["report", "trades", "--why", "--now", "2026-12-11T10:00"], self.prod_root)[0], 0)

    def test_audit_emit_and_verify(self):
        rc, out, _ = run(["audit", "emit", "readiness_pass", '{"verdict": "PASS"}'], self.prod_root)
        self.assertEqual((rc, out), (0, "audit: readiness_pass\n"))
        self.assertEqual(run(["audit", "emit", "bogus"], self.prod_root)[0], 64)
        self.assertEqual(run(["audit", "emit", "readiness_pass", "[1]"], self.prod_root)[0], 64)
        rc, out, _ = run(["audit", "verify"], self.prod_root)
        self.assertEqual(rc, 0)
        self.assertTrue(out.startswith("OK: "), out)
        rc, out, _ = run(["audit", "anchor"], self.prod_root)
        self.assertEqual((rc, out), (0, "anchoring is off (no etc/audit_anchor.json)\n"))

    def test_export_site_print(self):
        rc, _, err = run(["export", "site", "--print", "--now", "2026-12-11T10:00"], self.prod_root)
        self.assertEqual(rc, 1)   # no site config in this data folder: nothing is published
        self.assertIn("no site config", err)


if __name__ == "__main__":
    unittest.main()


class CliCfa9c35(unittest.TestCase):
    def test_repo_dir(self):
        rc, out, _ = run(["repo-dir"])
        self.assertEqual(rc, 0)
        self.assertTrue(out.strip().endswith(" program") or out.strip().endswith(" env"), out)

    def test_ai_memory_review_asks_the_manager(self):
        # A490: a TAM / FAM AI core with its memory on: review_again.json for the hold manager's next cycle
        prod_root = scen.scratch("cli_review")
        j, _ = json_io.read_json(os.path.join(scen.REPO, "cores/tam_ai/core.json"))
        j["ai"]["memory"] = True
        json_io.atomic_write(os.path.join(prod_root, "cores/tam_ai/core.json"), json.dumps(j))
        rc, out, _ = run(["ai", "memory", "review", "tam_ai"], data=prod_root)
        self.assertEqual(rc, 0, out)
        self.assertTrue(out.startswith("asked: the manager reviews tam_ai's last day again"), out)
        r, _ = json_io.read_json(os.path.join(prod_root, "cores/tam_ai/hold/review_again.json"))
        self.assertIsInstance(r["asked"], int)
        rc, _, err = run(["ai", "memory", "review", "public"], data=prod_root)
        self.assertEqual(rc, 1)

    def test_ai_memory_edit_saves_the_owners_notes(self):
        # A286: no manager holds the memory: saved at once as a version, source owner
        from osa.cores.ai_memory import ai_memory_folder
        prod_root = scen.scratch("cli_mem_edit")
        j, _ = json_io.read_json(os.path.join(scen.REPO, "cores/ai_trader/core.json"))
        j["name"] = "qzai"
        json_io.atomic_write(os.path.join(prod_root, "cores/qzai/core.json"), json.dumps(j))
        os.makedirs(ai_memory_folder(prod_root, "qzai"), exist_ok=True)
        f = os.path.join(prod_root, "notes.md")
        json_io.atomic_write(f, "# notes\nQZAA: wait for the first pullback\n")
        rc, out, err = run(["ai", "memory", "edit", "qzai", "--notes", f], data=prod_root)
        self.assertEqual(rc, 0, out + err)
        self.assertTrue(out.startswith("saved version "), out)
        rc, out, _ = run(["ai", "memory", "show", "qzai", "--notes"], data=prod_root)
        self.assertIn("QZAA: wait for the first pullback", out)
        self.assertEqual(run(["ai", "memory", "edit", "qzai", "--notes", f + ".none"], data=prod_root)[0], 1)
        self.assertEqual(run(["ai", "memory", "edit", "public", "--notes", f], data=prod_root)[0], 1)

    def test_replay_day_needs_a_scratch_root_and_replays_the_restart_path(self):
        # A499: a day traded by the manager, copied to a root with REPLAY_ROOT: one cycle replays it, no AI call
        import shutil
        from osa.calendar import market as cal
        from osa.manager.sip_manager import SipManager
        from tests.test_manager import World, run as run_days
        w = World("cli_replay_day")
        run_days(SipManager(w.opts()), w, 4 * 60, 11 * 60)
        root = scen.scratch("cli_replay_day_root")
        shutil.copytree(os.path.join(w.prod_root, "cores"), os.path.join(root, "cores"))
        live_j = json_io.read_text(os.path.join(root, "cores/a/2026-12-11/journal.jsonl"))
        when = "2026-12-11T11:00"
        rc, _, err = run(["replay", "day", "--data", root, "--now", when], osa=w.osa)
        self.assertEqual(rc, 64, err)   # no REPLAY_ROOT file
        self.assertIn("not a scratch replay root", err)
        json_io.atomic_write(os.path.join(root, "REPLAY_ROOT"), "x\n")
        self.assertEqual(run(["replay", "day", "--data", root, "--now", when], data=root, osa=w.osa)[0], 64)   # live
        rc, out, err = run(["replay", "day", "--data", root, "--now", when], osa=w.osa)
        self.assertEqual(rc, 0, err)
        notes = [json.loads(x) for x in out.splitlines()]
        self.assertTrue(any(n["part"] == "manager" and "recovered" in n["note"] for n in notes), notes)
        self.assertEqual(json_io.read_text(os.path.join(root, "cores/a/2026-12-11/journal.jsonl")), live_j)
        self.assertIsNotNone(cal.parse_time(when))


class Status(unittest.TestCase):
    def test_status_lists_every_core_and_the_problems(self):
        # A420: no manager status: a problem; one core; --core of a missing core: 2
        prod_root = scen.scratch("cli_status")
        os.makedirs(os.path.join(prod_root, "brokers"), exist_ok=True)
        j, _ = json_io.read_json(os.path.join(scen.REPO, "cores/open_momentum/core.json"))
        j["name"] = "qzone"
        json_io.atomic_write(os.path.join(prod_root, "cores/qzone/core.json"), json.dumps(j))
        rc, out, err = run(["status"], data=prod_root)
        self.assertEqual(rc, 1, out + err)
        self.assertIn("PROBLEM: no manager status yet", out)
        self.assertIn("\nqzone", out)
        self.assertIn("core            state", out)
        self.assertEqual(run(["status", "--core", "qznone"], data=prod_root)[0], 2)
        rc, out, _ = run(["status", "--core", "qzone", "--brief"], data=prod_root)
        self.assertEqual(rc, 1)
        self.assertEqual(run(["status", "--bad"], data=prod_root)[0], 64)

    def test_manager_line_with_the_ai_group(self):
        from osa.admin.core_status import manager_line, read_manager_split
        prod_root = scen.scratch("cli_status_ai")
        json_io.atomic_write(os.path.join(prod_root, "var/manager_status.json"), '{"time": "2026-12-11T10:00:00"}')
        json_io.atomic_write(os.path.join(prod_root, "var/manager.pid"), "%d\n" % os.getpid())
        json_io.atomic_write(os.path.join(prod_root, "var/manager_ai.pid"), "999999999\n")
        now = 1797001200 + 60   # 10:01 ET
        m = read_manager_split(prod_root, now)
        line, warn = manager_line(m)
        self.assertTrue(warn)
        self.assertIn("manager running, status 2026-12-11T10:00:00 (60 s ago)", line)
        self.assertIn("|   AI manager NOT running", line)
        m = read_manager_split(prod_root, now + 600)
        self.assertIn("running but NOT ANSWERING", manager_line(m)[0])


ORDER_NOW = scen.at(10, 0)   # a trading day at 10:00 ET: a day core takes orders (A450)


def order_core(prod_root, name="qzone", repo_core="open_momentum", **kw):
    j, _ = json_io.read_json(os.path.join(scen.REPO, "cores", repo_core, "core.json"))
    j["name"], j["run_mode"] = name, "virtual"
    j.update(kw)
    json_io.atomic_write(os.path.join(prod_root, "cores", name, "core.json"), json.dumps(j))


def order(args, prod_root, osa="", now=ORDER_NOW):
    from osa.admin.order_cli import main_order
    out, err = io.StringIO(), io.StringIO()
    rc = main_order(args, prod_root, now, out, err, osa)
    return rc, out.getvalue(), err.getvalue()


class Order(unittest.TestCase):
    def setUp(self):
        p = mock.patch("time.time", return_value=float(ORDER_NOW))
        p.start()
        self.addCleanup(p.stop)

    def test_order_writes_the_windows_request_files(self):
        # A443: a buy, the list, flatten-all only with --confirm SELL (and --halt sets the kill switch first)
        prod_root = scen.scratch("cli_order")
        os.makedirs(os.path.join(prod_root, "brokers"), exist_ok=True)
        order_core(prod_root)
        rc, out, err = run(["order", "buy", "qzone", "qzaa", "--shares", "10", "--limit", "5", "--stop", "4.5"], data=prod_root)
        self.assertEqual(rc, 0, out + err)
        self.assertIn("qzone: buy QZAA asked for (", out)
        reqs = os.listdir(os.path.join(prod_root, "cores/qzone/manual/requests"))
        self.assertEqual(len(reqs), 1)
        r, _ = json_io.read_json(os.path.join(prod_root, "cores/qzone/manual/requests", reqs[0]))
        self.assertEqual((r["action"], r["symbol"], r["shares"], r["limit"], r["stop"]), ("buy", "QZAA", 10, 5.0, 4.5))
        rc, out, _ = run(["order", "list"], data=prod_root)
        self.assertIn("qzone", out)
        self.assertIn("buy QZAA 10 sh @ 5", out)
        self.assertEqual(run(["order", "buy", "qzone", "QZAA", "--shares", "10", "--stop", "4.5"], data=prod_root)[0], 1)
        self.assertEqual(run(["order", "buy", "qzone", "QZAA", "--shares", "1.5", "--stop", "4"], data=prod_root)[0], 64)
        self.assertEqual(run(["order", "flatten-all"], data=prod_root)[0], 64)
        rc, out, err = run(["order", "flatten-all", "--confirm", "SELL", "--halt"], data=prod_root)
        self.assertEqual(rc, 0, out + err)
        self.assertIn("HALT is on", out)
        self.assertIn("qzone: flatten asked for", out)
        self.assertTrue(os.path.exists(os.path.join(prod_root, "brokers/HALT")))

    def test_every_action_of_the_engine(self):
        # A485: short, levels and the owner's controls through the same builder as the window; the list says what is
        # in force; the engine's validation texts
        prod_root = scen.scratch("cli_order_actions")
        order_core(prod_root)
        order_core(prod_root, "qzshort", "short_bias")
        rc, out, err = order(["short", "qzshort", "qzs", "--shares", "10", "--limit", "5", "--stop", "5.5",
                              "--target", "4.5"], prod_root)
        self.assertEqual(rc, 0, out + err)
        self.assertIn("qzshort: short QZS asked for (", out)
        rc, out, _ = order(["short", "qzone", "QZS", "--shares", "10", "--limit", "5", "--stop", "5.5"], prod_root)
        self.assertEqual(rc, 1)
        self.assertIn("qzone: refused: core qzone sells nothing short (trade.allow_short is off in its core.json)", out)
        rc, out, _ = order(["short", "qzshort", "QZS", "--shares", "10", "--limit", "5", "--stop", "4.5"], prod_root)
        self.assertIn("refused: the stop must be over the limit", out)
        self.assertEqual(order(["levels", "qzone", "QZAA", "--stop", "4.2", "--target", "6"], prod_root)[0], 0)
        rc, out, _ = order(["levels", "qzone", "QZAA"], prod_root)
        self.assertEqual(rc, 1)
        self.assertIn("refused: give a new stop, a new target or both", out)
        self.assertEqual(order(["pause", "qzone", "pre"], prod_root)[0], 0)
        rc, out, _ = order(["pause", "qzone", "lunch"], prod_root)
        self.assertIn("refused: session must be all, pre, regular or post", out)
        self.assertEqual(order(["resume", "qzone"], prod_root)[0], 0)
        self.assertEqual(order(["block", "qzone", "qzbb"], prod_root)[0], 0)
        self.assertEqual(order(["unblock", "qzone", "QZBB"], prod_root)[0], 0)
        self.assertEqual(order(["size", "qzone", "QZAA", "--percent", "50"], prod_root)[0], 0)
        rc, out, _ = order(["size", "qzone"], prod_root)
        self.assertIn("refused: the size is a percent of the usual one", out)
        reqs = {}
        for n in os.listdir(os.path.join(prod_root, "cores/qzone/manual/requests")):
            r, _ = json_io.read_json(os.path.join(prod_root, "cores/qzone/manual/requests", n))
            reqs[r["action"]] = r
        self.assertEqual(sorted(reqs), ["block", "levels", "pause", "resume", "size", "unblock"])
        self.assertEqual((reqs["levels"]["stop"], reqs["levels"]["target"]), (4.2, 6.0))
        self.assertEqual((reqs["pause"]["session"], reqs["resume"]["session"]), ("pre", "all"))
        self.assertEqual((reqs["size"]["symbol"], reqs["size"]["part"]), ("QZAA", 0.5))
        self.assertEqual(reqs["block"]["symbol"], "QZBB")
        # the controls in force, as the manager writes them
        from osa.trading.owner_controls import OwnerControls, write_owner_controls
        c = OwnerControls()
        c.paused.add("pre")
        write_owner_controls(os.path.join(prod_root, "cores/qzone"), "", c)
        rc, out, _ = order(["list", "qzone"], prod_root)
        self.assertIn("qzone  in force: paused in the pre session\n", out)
        self.assertIn("size QZAA 50%", out)
        # A450: out of hours a day core's ticket is refused before it is written
        rc, out, _ = order(["block", "qzone", "QZCC"], prod_root, now=scen.at(21, 0))
        self.assertEqual(rc, 1)
        self.assertIn("takes orders from 04:00 to 20:00 ET on a trading day", out)

    def test_a_buy_with_no_limit_uses_the_live_price(self):
        # A464: the live price from the saved files (the price feed's 5-minute bars, the quotes, the core's own bars),
        # whichever is newest; a marketable buy is checked against it
        from osa.calendar import market as cal
        from osa.gui.manual_check import live_price
        prod_root = scen.scratch("cli_order_live")
        osa = scen.scratch("cli_order_live_osa")
        order_core(prod_root)
        now = ORDER_NOW
        day = cal.iso(cal.to_et(now).date)

        def bar(s, t, c):
            return ('{"k": "m", "s": "%s", "ts": %d, "o": 1, "h": 1, "l": 1, "c": %s, "v": 5, "f": 0}\n'
                    % (s, t, json.dumps(c)))
        json_io.atomic_write(os.path.join(osa, "market/feed", day, "bars.jsonl"),
                             bar("QZAA", now - 1200, 9.0) + bar("QZAA", now - 240, 10.0) + bar("QZAAB", now - 240, 77.0)
                             + bar("QZOLD", now - 3600, 5.0) + '{"k": "m", "s": "QZAA"')
        json_io.atomic_write(os.path.join(osa, "screeners/sip/quotes", day + ".csv"),
                             "Time,Ticker,Price,Volume\n%s,QZAA,8.0,100\n%s,QZBB,20.5,100\n"
                             % (cal.et_iso(now - 1800), cal.et_iso(now - 30)))
        a, b = live_price(prod_root, osa, "qzone", "QZAA", now), live_price(prod_root, osa, "qzone", "QZBB", now)
        self.assertEqual((a.price, a.source, a.t), (10.0, "price feed", now))
        self.assertEqual((b.price, b.t, b.source), (20.5, now - 30, "quotes"))
        self.assertEqual(live_price(prod_root, osa, "qzone", "QZZZ", now).price, 0.0)
        self.assertEqual(live_price(prod_root, "", "qzone", "QZAA", now).price, 0.0)
        # the core's own last bar, when it is the newest
        json_io.atomic_write(os.path.join(prod_root, "cores/qzone", day, "inputs.jsonl"),
                             json.dumps({"type": "minute", "t": now - 60,
                                         "bars": [["QZBB", now - 60, 210000, 210000, 210000, 211000, 9]]}) + "\n")
        c = live_price(prod_root, osa, "qzone", "QZBB", now)
        self.assertEqual((c.price, c.t, c.source), (21.1, now, "the core's last bar"))
        rc, out, err = order(["buy", "qzone", "QZAA", "--shares", "10", "--stop", "9"], prod_root, osa)
        self.assertEqual(rc, 0, out + err)
        rc, out, _ = order(["buy", "qzone", "QZAA", "--shares", "10", "--stop", "10.5"], prod_root, osa)
        self.assertIn("refused: the stop must be under the last price", out)
        rc, out, _ = order(["buy", "qzone", "QZZZ", "--shares", "10", "--stop", "9"], prod_root, osa)
        self.assertIn("refused: a marketable buy needs a last price: give a limit", out)


class JournalExport(unittest.TestCase):
    def test_a_day_as_a_word_file_and_as_packets(self):
        # A422: a round trip of QZAA (bought 100 at 10.00, sold at 10.50) and a refusal; a day with no trade: 2
        import zipfile
        from osa.core.types import px
        prod_root = scen.scratch("cli_journal")
        j, _ = json_io.read_json(os.path.join(scen.REPO, "cores/open_momentum/core.json"))
        j["name"] = "qzone"
        json_io.atomic_write(os.path.join(prod_root, "cores/qzone/core.json"), json.dumps(j))
        rows = [{"type": "fill", "id": 1, "symbol": "QZAA", "side": "BUY", "qty": 100, "price": px(10.0),
                 "time": "2026-12-11T09:35:00", "purpose": "entry", "tag": "b1"},
                {"type": "refused", "symbol": "QZBB", "purpose": "entry", "reason": "spread too wide",
                 "time": "2026-12-11T09:40:00"},
                {"type": "fill", "id": 2, "symbol": "QZAA", "side": "SELL", "qty": 100, "price": px(10.5),
                 "time": "2026-12-11T10:05:00", "purpose": "target", "tag": "t1"}]
        json_io.atomic_write(os.path.join(prod_root, "cores/qzone/2026-12-11/journal.jsonl"),
                             "".join(json.dumps(r) + "\n" for r in rows))
        rc, out, err = run(["journal", "export", "--day", "2026-12-11"], data=prod_root)
        self.assertEqual(rc, 0, out + err)
        path = out.strip().split("OUTPUT ")[1]
        self.assertTrue(path.endswith("journal_exports/journal_2026-12-11_all.docx"), path)
        with zipfile.ZipFile(path) as z:
            self.assertIsNone(z.testzip())
            body = z.read("word/document.xml").decode("utf-8")
        self.assertIn("Trade journal 2026-12-11", body)
        self.assertIn("QZAA", body)
        self.assertIn("spread too wide", body)
        rc, out, err = run(["journal", "export", "--day", "2026-12-11", "--packets"], data=prod_root)
        self.assertEqual(rc, 0, out + err)
        self.assertTrue(out.startswith("1 trade packets\n"), out)
        p, _ = json_io.read_json(os.path.join(prod_root, "journal_exports/packets/2026-12-11/qzone_QZAA_0935.json"))
        self.assertEqual((p["schema"], p["symbol"], len(p["journal"])), ("trade_packet/1", "QZAA", 2))
        self.assertEqual(run(["journal", "export", "--day", "2026-12-12"], data=prod_root)[0], 2)
        self.assertEqual(run(["journal", "export"], data=prod_root)[0], 64)
        self.assertEqual(run(["journal", "export", "--day", "2026-12-11", "--core", "qznone"], data=prod_root)[0], 1)


class CoreAdmin(unittest.TestCase):
    def test_create_preset_and_save(self):
        # A421: a new core from another one, disabled and virtual; a preset saved from it and laid over another
        prod_root = scen.scratch("cli_core_admin")
        os.makedirs(os.path.join(prod_root, "cores"), exist_ok=True)
        rc, out, err = run(["core", "create", "qz_one", "--from", "open_momentum"], data=prod_root)
        self.assertEqual(rc, 0, out + err)
        j, _ = json_io.read_json(os.path.join(prod_root, "cores/qz_one/core.json"))
        self.assertEqual((j["name"], j["enabled"], j["run_mode"]), ("qz_one", False, "virtual"))
        self.assertEqual(run(["core", "create", "qz_one", "--from", "open_momentum"], data=prod_root)[0], 1)   # in use
        self.assertEqual(run(["core", "create", "Bad", "--from", "open_momentum"], data=prod_root)[0], 1)
        self.assertEqual(run(["core", "create", "qz_two", "--from", "open_momentum"], data=prod_root)[0], 0)
        j["settings"]["max_risk_per_trade"] = 123
        json_io.atomic_write(os.path.join(prod_root, "cores/qz_one/core.json"), json.dumps(j, indent=2))
        rc, out, _ = run(["core", "preset-save", "small_risk", "--from", "qz_one"], data=prod_root)
        self.assertEqual(rc, 0, out)
        rc, out, _ = run(["core", "preset", "qz_two", "--preset", "small_risk"], data=prod_root)
        self.assertEqual(rc, 0, out)
        self.assertIn("would set settings.max_risk_per_trade:", out)
        self.assertIn("nothing written: add --apply", out)
        rc, out, _ = run(["core", "preset", "qz_two", "--preset", "small_risk", "--apply"], data=prod_root)
        self.assertEqual(rc, 0, out)
        k, _ = json_io.read_json(os.path.join(prod_root, "cores/qz_two/core.json"))
        self.assertEqual(k["settings"]["max_risk_per_trade"], 123)
        self.assertTrue(any(f.startswith("core.json.before_preset_") for f in os.listdir(os.path.join(prod_root, "cores/qz_two/var"))))
        self.assertEqual(run(["core", "preset", "qz_two", "--preset", "nope"], data=prod_root)[0], 1)
        self.assertEqual(run(["core", "create", "x"], data=prod_root)[0], 64)
