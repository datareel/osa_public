# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The FAIL alerts to the phone (osa.manager.alert_push), the twin of the engine's
osa_prod/cpp/tests/test_alert_push.cpp: the severity filter (every FAIL kind, the scorecard's red alerts, never a
WARN), each alert pushed once from the saved read position, the 30-minute quiet key, the 10-an-hour throttle and its
held-back note, the switch (etc/notify.json alerts_push, off by default: "would push" only), a failed send tried again
then given up, a missing sender logged (no retry, no crash), old alerts, a replaced file, the lock, the message
format. FakeAlertSender only, plus the twin's own sender (the file outbox): nothing here sends a push or starts a
process. The engine's sender script and its stand-in curl (test_alert_push_cli.sh) have no twin: `osa alerts push`
is checked against the outbox instead."""
import contextlib
import fcntl
import io
import json
import os
import unittest
from unittest import mock

from osa.calendar import market as cal
from osa.cli import osa_cli
from osa.core import json_io
from osa.data import provider_chain as pc
from osa.manager import alert_push as ap
from osa.manager.alerts import AlertLog
from osa.manager.notify import NotifyConfig, load_notify

from .scen import REPO, scratch


def tue(hh, mm):
    return cal.from_et(cal.parse_date("2026-12-15"), hh * 60 + mm)


def raise_(prod_root, key, level, text, t):
    json_io.append_jsonl(os.path.join(prod_root, "var", "alerts.jsonl"),
                         {"time": cal.et_iso(t), "day": "2026-12-15", "key": key, "level": level, "text": text,
                          "source": "osa_manager"})


def on():
    n = NotifyConfig()
    n.configured = True
    n.alerts_push = True
    return n


def run(prod_root, now, s, nc, prt=False):
    o = ap.AlertPushOptions(prod_data=prod_root, now=now, print_only=prt, host="nodeA")
    out = io.StringIO()
    rc = ap.run_alert_push(o, nc, s, out)
    return rc, out.getvalue()


def logtext(prod_root):
    try:
        with open(os.path.join(prod_root, "logs", "alert_push.log")) as f:
            return f.read()
    except OSError:
        return ""


def prime(prod_root, s, nc, t):
    """a first run with an empty file: the read position starts at the file's start"""
    os.makedirs(os.path.join(prod_root, "var"), exist_ok=True)
    open(os.path.join(prod_root, "var", "alerts.jsonl"), "a").close()
    run(prod_root, t, s, nc)


def texts(s):
    return [t for t, _p in s.sent]


class AlertPush(unittest.TestCase):
    def test_severity_filter_fails_red_scorecards_and_stopped_parts(self):
        P = ap.alert_pushable
        self.assertTrue(P({"key": "provider_fallback:market", "level": "error"}))
        self.assertTrue(P({"key": "provider_down:news", "level": "error"}))
        self.assertTrue(P({"key": "feed_probe:2026-12-15", "level": "error"}))
        self.assertTrue(P({"key": "ready_fail:2026-12-15", "level": "error"}))
        self.assertTrue(P({"key": "some_new_fail_kind:x", "level": "error"}))   # generic: the level decides
        for k in ("red_day:core1:2026-12-15", "red_days_3:core1:2026-12-15", "red_week:core1:2026-W51",
                  "review_core:core1:2026-W51"):
            self.assertTrue(P({"key": k, "level": "info"}))
        self.assertFalse(P({"key": "provider_fallback:lists", "level": "warn"}))
        self.assertFalse(P({"key": "job_fail_streak:alert_push", "level": "warn"}))
        # A412: a part of OSA has stopped working: a WARN in the file, pushed at normal priority
        for k in ("job_fail_streak:replay_archive_nightly", "service_stale:news", "core_all_refused:core1",
                  "jobs_missed:2026-12-15", "live:core1:refused", "trade_report:not_sent"):
            self.assertTrue(P({"key": k, "level": "warn"}))
            self.assertEqual(ap.alert_push_priority({"key": k, "level": "warn"}), 0)
            self.assertFalse(P({"key": k, "level": "info"}))
        self.assertFalse(P({"key": "news_calendar_source:x", "level": "warn"}))
        self.assertEqual(ap.alert_push_priority({"key": "red_day:c:d"}), 0)
        self.assertEqual(ap.alert_push_priority({"key": "ready_fail:d"}), 1)

    def test_message_format_is_old_osas_style(self):
        r = {"time": "2026-12-15T09:00:12", "key": "ready_fail:2026-12-15", "level": "error",
             "text": "readiness 09:00 FAIL: feeds\n\tand\x01 more"}
        self.assertEqual(ap.alert_push_text(r, "nodeA"),
                         "OSA nodeA: READINESS FAIL 09:00: readiness 09:00 FAIL: feeds and more")
        r["key"] = "provider_fallback:market"
        self.assertIn("OSA nodeA: FEED FALLBACK FAIL 09:00: ", ap.alert_push_text(r, "nodeA"))
        r["key"] = "feed_probe:2026-12-15"
        self.assertIn("FEED CHECK FAIL", ap.alert_push_text(r, "nodeA"))
        r["key"] = "review_core:c1:2026-W51"
        self.assertIn("SCORECARD RED", ap.alert_push_text(r, "nodeA"))
        r["key"] = "stop_failed:c1:ABC"
        self.assertIn("FAIL stop_failed 09:00", ap.alert_push_text(r, "nodeA"))
        r["text"] = "x" * 400
        self.assertEqual(len(ap.alert_push_text(r, "nodeA")), ap.MAX_CHARS)

    def test_each_alert_kind_pushes_once(self):
        prod_root = scratch("ap_kinds")
        s = ap.FakeAlertSender()
        prime(prod_root, s, on(), tue(8, 59))
        t = tue(9, 0)
        raise_(prod_root, "provider_fallback:market", "error",
               "market: PAID primary alpaca is down (401), data from backup yahoo (FAIL)", t)
        raise_(prod_root, "feed_probe:2026-12-15", "error", "feed probe: 1 FAIL", t)
        raise_(prod_root, "ready_fail:2026-12-15", "error", "readiness 09:00 FAIL: feeds", t)
        raise_(prod_root, "red_day:core1:2026-12-15", "info", "PROD core core1: red day", t)
        raise_(prod_root, "review_core:core1:2026-W51", "error", "PROD core core1: review this core", t)
        raise_(prod_root, "job_fail_streak:x", "warn", "x failed 3 times", t)   # a WARN that something stopped (A412)
        raise_(prod_root, "provider_fallback:lists", "warn", "lists: primary down (WARN)", t)
        rc, out = run(prod_root, t + 30, s, on())
        self.assertEqual(rc, 0)
        self.assertEqual(len(s.sent), 6)
        self.assertIn("7 new, 6 pushed", out)
        self.assertIn("1 not for the phone", out)
        tx = texts(s)
        self.assertTrue(any("OSA nodeA: FEED FALLBACK FAIL 09:00: market: PAID primary" in m for m in tx))
        self.assertTrue(any("FEED CHECK FAIL" in m for m in tx))
        self.assertTrue(any("READINESS FAIL 09:00: readiness 09:00 FAIL" in m for m in tx))
        for m, p in s.sent:
            self.assertEqual(p, 0 if "red day" in m or "JOB FAILING" in m else 1)
        self.assertTrue(any("red day" in m for m in tx))
        rc, out = run(prod_root, t + 90, s, on())
        self.assertEqual(rc, 0)
        self.assertEqual(len(s.sent), 6)
        self.assertIn("0 new", out)
        self.assertIn("sent ready_fail:2026-12-15", logtext(prod_root))

    def test_alerts_from_the_real_writers_are_pushed(self):
        prod_root = scratch("ap_writer")
        s = ap.FakeAlertSender()
        prime(prod_root, s, on(), tue(3, 29))
        self.assertTrue(AlertLog(os.path.join(prod_root, "var", "alerts.jsonl")).raise_(
            "ready_fail:2026-12-15", "error", "readiness 03:30 FAIL: keys", tue(3, 30)))
        self.assertEqual(run(prod_root, tue(3, 31), s, on())[0], 0)
        self.assertEqual(len(s.sent), 1)
        self.assertIn("READINESS FAIL 03:30", s.sent[0][0])

    def test_feed_fails_from_the_chain_and_the_probe_are_pushed(self):
        prod_root = scratch("ap_feeds")
        s = ap.FakeAlertSender()
        prime(prod_root, s, on(), tue(9, 59))
        os.makedirs(os.path.join(prod_root, "etc"), exist_ok=True)
        with open(os.path.join(prod_root, "etc", "feeds_owner.json"), "w") as f:
            f.write('{"schema": "feeds_owner/1", "owner": "osa"}')
        cfg, errs = pc.load_providers_file(os.path.join(REPO, "etc", "providers.json"))
        self.assertIsNotNone(cfg, errs)

        def answer(up):
            return lambda p: pc.Attempt(True, "") if p.name in up else pc.Attempt(False, "HTTP 503 from " + p.name)

        quiet = io.StringIO()
        with contextlib.redirect_stdout(quiet):
            pc.ProviderChain(cfg.services["news"], prod_root).run(tue(10, 0), answer({"finviz", "alpaca"}))
            pc.ProviderChain(cfg.services["news"], prod_root).run(tue(10, 20), answer({"nasdaq"}))
        with open(os.path.join(REPO, "etc", "feeds.json")) as f:
            reg = json.load(f)
        for e in reg["feeds"]:
            if e["stack"] == "market" and e["name"] in ("finviz_elite", "alpaca_sip"):
                e["enabled"] = False
                e["reason"] = "plan cancelled"
        with open(os.path.join(prod_root, "etc", "feeds.json"), "w") as f:
            json.dump(reg, f)
        with contextlib.redirect_stdout(quiet):
            pc.ProviderChain(cfg.services["screener"], prod_root).run(tue(10, 21), answer({"nasdaq_screener"}))
        AlertLog(os.path.join(prod_root, "var", "alerts.jsonl")).raise_(
            "feed_probe:2026-12-15", "error", "feed probe 08:55 FAIL: benzinga (paid feed failed)", tue(10, 21))
        with open(os.path.join(prod_root, "var", "alerts.jsonl")) as f:
            keys = [json.loads(x)["key"] for x in f if x.strip()]
        for k in ("provider_failed:news:benzinga", "provider_fallback:news", "feeds_paid_disabled:screener",
                  "feed_probe:2026-12-15"):
            self.assertIn(k, keys)
        self.assertEqual(run(prod_root, tue(10, 22), s, on())[0], 0)
        tx = texts(s)
        self.assertTrue(any("FEED SOURCE FAIL" in m and "benzinga" in m for m in tx), tx)
        self.assertTrue(any("FEED FALLBACK FAIL" in m and "news" in m for m in tx), tx)
        self.assertTrue(any("PAID FEEDS DISABLED FAIL" in m and "screener" in m for m in tx), tx)
        self.assertTrue(any("FEED CHECK FAIL 10:21" in m for m in tx), tx)
        for _m, p in s.sent:
            self.assertEqual(p, 1)

    def test_a_key_is_quiet_for_30_minutes(self):
        prod_root = scratch("ap_quiet")
        s = ap.FakeAlertSender()
        prime(prod_root, s, on(), tue(9, 0))
        raise_(prod_root, "provider_down:news", "error", "news: no provider answered", tue(9, 1))
        run(prod_root, tue(9, 1), s, on())
        raise_(prod_root, "provider_down:news", "error", "news: no provider answered", tue(9, 20))
        run(prod_root, tue(9, 20), s, on())
        self.assertEqual(len(s.sent), 1)
        self.assertIn("quiet (pushed in the last 30 min) provider_down:news", logtext(prod_root))
        raise_(prod_root, "provider_down:news", "error", "news: no provider answered", tue(9, 32))
        run(prod_root, tue(9, 32), s, on())
        self.assertEqual(len(s.sent), 2)
        raise_(prod_root, "provider_down:market", "error", "market: no provider answered", tue(9, 33))
        run(prod_root, tue(9, 33), s, on())
        self.assertEqual(len(s.sent), 3)

    def test_at_most_10_an_hour_and_the_next_push_says_how_many_were_held(self):
        prod_root = scratch("ap_throttle")
        s = ap.FakeAlertSender()
        prime(prod_root, s, on(), tue(10, 0))
        for i in range(12):
            raise_(prod_root, "stop_failed:c1:S%d" % i, "error", "stop not placed", tue(10, 1))
        rc, out = run(prod_root, tue(10, 1), s, on())
        self.assertEqual(rc, 0)
        self.assertEqual(len(s.sent), ap.MAX_PER_HOUR)
        self.assertIn("2 held back", out)
        self.assertIn("held back (10 pushes in the last hour) stop_failed:c1:S11", logtext(prod_root))
        raise_(prod_root, "ready_fail:2026-12-15", "error", "readiness FAIL", tue(10, 30))
        run(prod_root, tue(10, 30), s, on())
        self.assertEqual(len(s.sent), ap.MAX_PER_HOUR)
        raise_(prod_root, "provider_down:news", "error", "news down", tue(11, 2))
        run(prod_root, tue(11, 2), s, on())
        self.assertEqual(len(s.sent), ap.MAX_PER_HOUR + 1)
        self.assertIn("(+3 held back: var/alerts.jsonl)", s.sent[-1][0])
        self.assertLessEqual(len(s.sent[-1][0]), ap.MAX_CHARS)

    def test_held_back_alerts_get_one_summary_when_there_is_room(self):
        # A413: with no later push the held back alerts were never told
        prod_root = scratch("ap_held")
        s = ap.FakeAlertSender()
        prime(prod_root, s, on(), tue(10, 0))
        for i in range(12):
            raise_(prod_root, "stop_failed:c1:S%d" % i, "error", "stop not placed", tue(10, 1))
        raise_(prod_root, "ready_fail:2026-12-15", "error", "readiness FAIL", tue(10, 1))
        run(prod_root, tue(10, 1), s, on())
        cap = ap.MAX_PER_HOUR
        self.assertEqual(len(s.sent), cap)
        run(prod_root, tue(10, 59), s, on())
        self.assertEqual(len(s.sent), cap)   # no room yet
        s.rc = 1
        self.assertEqual(run(prod_root, tue(11, 2), s, on())[0], 1)   # not sent: it stays for the next run
        s.rc = 0
        self.assertEqual(run(prod_root, tue(11, 3), s, on())[0], 0)
        self.assertEqual(len(s.sent), cap + 2)
        self.assertIn("OSA nodeA: 3 alerts held back", s.sent[-1][0])
        self.assertIn("FAIL stop_failed, READINESS FAIL", s.sent[-1][0])
        self.assertEqual(s.sent[-1][1], 1)
        run(prod_root, tue(11, 4), s, on())
        self.assertEqual(len(s.sent), cap + 2)   # once

    def test_switch_off_logs_would_push_and_moves_on(self):
        prod_root = scratch("ap_off")
        s = ap.FakeAlertSender()
        none = NotifyConfig()
        prime(prod_root, s, none, tue(9, 0))
        raise_(prod_root, "ready_fail:2026-12-15", "error", "readiness 09:00 FAIL: feeds", tue(9, 0))
        rc, out = run(prod_root, tue(9, 1), s, none)
        self.assertEqual(rc, 0)
        self.assertEqual(s.sent, [])
        self.assertIn("off: no etc/notify.json", out)
        self.assertIn("would push (no etc/notify.json) ready_fail:2026-12-15: OSA nodeA: READINESS FAIL 09:00",
                      logtext(prod_root))
        off = on()
        off.alerts_push = False
        raise_(prod_root, "feed_probe:2026-12-15", "error", "feed probe FAIL", tue(9, 2))
        self.assertEqual(run(prod_root, tue(9, 3), s, off)[0], 0)
        self.assertEqual(s.sent, [])
        self.assertIn("would push (etc/notify.json alerts_push false) feed_probe:2026-12-15", logtext(prod_root))
        self.assertEqual(run(prod_root, tue(9, 4), s, on())[0], 0)
        self.assertEqual(s.sent, [])
        raise_(prod_root, "ready_fail:2026-12-15", "error", "readiness FAIL again", tue(9, 5))
        run(prod_root, tue(9, 5), s, on())
        self.assertEqual(len(s.sent), 1)
        bad = NotifyConfig()
        bad.error = "etc/notify.json: alerts_push must be true or false"
        raise_(prod_root, "provider_down:x", "error", "x down", tue(9, 6))
        self.assertEqual(run(prod_root, tue(9, 6), s, bad)[0], 1)
        self.assertEqual(len(s.sent), 1)
        self.assertIn("would push (etc/notify.json refused) provider_down:x", logtext(prod_root))

    def test_print_sends_and_records_nothing(self):
        prod_root = scratch("ap_print")
        s = ap.FakeAlertSender()
        prime(prod_root, s, on(), tue(9, 0))
        sp = os.path.join(prod_root, "var", "alert_push", "state.json")
        with open(sp) as f:
            before = f.read()
        raise_(prod_root, "ready_fail:2026-12-15", "error", "readiness FAIL", tue(9, 1))
        rc, out = run(prod_root, tue(9, 1), s, on(), prt=True)
        self.assertEqual(rc, 0)
        self.assertEqual(s.sent, [])
        self.assertIn("would push ready_fail:2026-12-15", out)
        with open(sp) as f:
            self.assertEqual(f.read(), before)
        run(prod_root, tue(9, 2), s, on())
        self.assertEqual(len(s.sent), 1)

    def test_a_failed_send_is_tried_for_an_hour_then_given_up(self):
        # A413: 3 tries in 3 minutes lost the alert in any short network outage; now 7 tries over about an hour
        prod_root = scratch("ap_retry")
        s = ap.FakeAlertSender()
        prime(prod_root, s, on(), tue(9, 0))
        s.rc = 1
        raise_(prod_root, "ready_fail:2026-12-15", "error", "readiness FAIL", tue(9, 1))
        self.assertEqual(run(prod_root, tue(9, 1), s, on())[0], 1)
        tries = []   # the minutes after 09:01 with a try
        for m in range(1, 91):
            before = len(s.sent)
            run(prod_root, tue(9, 1) + m * 60, s, on())
            if len(s.sent) > before:
                tries.append(m)
        self.assertEqual(tries, [1, 3, 7, 15, 31, 63])
        self.assertEqual(len(s.sent), ap.TRIES)
        self.assertIn("gave up ready_fail:2026-12-15 after 7 tries", logtext(prod_root))
        # a send that works on the second try
        raise_(prod_root, "provider_down:news", "error", "news down", tue(10, 40))
        self.assertEqual(run(prod_root, tue(10, 40), s, on())[0], 1)
        s.rc = 0
        self.assertEqual(run(prod_root, tue(10, 41), s, on())[0], 0)
        self.assertEqual(len(s.sent), ap.TRIES + 2)
        self.assertEqual(run(prod_root, tue(10, 42), s, on())[0], 0)
        self.assertEqual(len(s.sent), ap.TRIES + 2)

    def test_a_missing_sender_is_a_logged_error_not_a_crash(self):
        prod_root = scratch("ap_nokey")
        s = ap.FakeAlertSender()
        prime(prod_root, s, on(), tue(9, 0))
        s.rc = 2   # not configured
        raise_(prod_root, "ready_fail:2026-12-15", "error", "readiness FAIL", tue(9, 1))
        rc, out = run(prod_root, tue(9, 1), s, on())
        self.assertEqual(rc, 1)
        self.assertIn("1 not sent", out)
        self.assertIn("ERROR not sent ready_fail:2026-12-15: the push is not configured", logtext(prod_root))
        self.assertEqual(run(prod_root, tue(9, 2), s, on())[0], 0)   # not retried
        self.assertEqual(len(s.sent), 1)
        # the twin's real sender with no data folder: not configured, no crash
        self.assertEqual(ap.OutboxAlertSender("").push("x", 1), 2)

    def test_old_alerts_and_a_replaced_file(self):
        prod_root = scratch("ap_old")
        s = ap.FakeAlertSender()
        os.makedirs(os.path.join(prod_root, "var"))
        raise_(prod_root, "ready_fail:2026-12-14", "error", "yesterday", tue(9, 0) - 86400)
        raise_(prod_root, "ready_fail:2026-12-15", "error", "today", tue(8, 30))
        self.assertEqual(run(prod_root, tue(9, 0), s, on())[0], 0)
        self.assertEqual(len(s.sent), 1)
        self.assertIn("today", s.sent[0][0])
        self.assertIn("first run: 1 alerts older than 120 min not pushed", logtext(prod_root))
        os.remove(os.path.join(prod_root, "var", "alerts.jsonl"))
        raise_(prod_root, "provider_down:news", "error", "news down", tue(9, 10))
        self.assertEqual(run(prod_root, tue(9, 10), s, on())[0], 0)
        self.assertEqual(len(s.sent), 2)
        with open(os.path.join(prod_root, "var", "alerts.jsonl"), "a") as f:
            f.write('{"time": "2026-12-15T09:20:00", "key": "provider_down:market", "level": "error", "te')
        run(prod_root, tue(9, 20), s, on())
        self.assertEqual(len(s.sent), 2)
        with open(os.path.join(prod_root, "var", "alerts.jsonl"), "a") as f:
            f.write('xt": "market down"}\n')
        run(prod_root, tue(9, 21), s, on())
        self.assertEqual(len(s.sent), 3)
        self.assertIn("market down", s.sent[-1][0])

    def test_one_run_at_a_time(self):
        prod_root = scratch("ap_lock")
        s = ap.FakeAlertSender()
        os.makedirs(os.path.join(prod_root, "var", "alert_push"))
        fd = os.open(os.path.join(prod_root, "var", "alert_push", "state.json.lock"), os.O_CREAT | os.O_RDWR, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            self.assertEqual(run(prod_root, tue(9, 0), s, on())[0], 3)
        finally:
            os.close(fd)
        self.assertEqual(run(prod_root, tue(9, 0), s, on())[0], 0)

    def test_notify_json_alerts_push_switch(self):
        prod_root = scratch("ap_notify")
        self.assertFalse(load_notify(prod_root).alerts_push)
        p = os.path.join(prod_root, "etc", "notify.json")
        json_io.atomic_write(p, '{"schema": "notify/1", "push": ["/bin/true"], "trade_report": true}\n')
        n = load_notify(prod_root)
        self.assertTrue(n.configured)
        self.assertFalse(n.alerts_push)
        json_io.atomic_write(p, '{"schema": "notify/1", "alerts_push": true}\n')
        self.assertTrue(load_notify(prod_root).alerts_push)
        json_io.atomic_write(p, '{"schema": "notify/1", "alerts_push": "yes"}\n')
        n = load_notify(prod_root)
        self.assertFalse(n.configured)
        self.assertIn("alerts_push must be true or false", n.error)
        json_io.atomic_write(p, '{"schema": "notify/1", "alerts_push": true, "pushover_token": "x"}\n')
        self.assertIn("keys never go in a file", load_notify(prod_root).error)


class AlertPushCli(unittest.TestCase):
    """`osa alerts push` with the twin's sender: each push one line of var/notify_outbox.jsonl (no network, no
    process); the engine's test_alert_push_cli.sh checks its sender script instead"""

    def _push(self, prod_root, *args):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {"OSA_PUBLIC_DATA": prod_root}), contextlib.redirect_stderr(err):
            rc = osa_cli.main(["alerts", "push"] + list(args), out)
        return rc, out.getvalue() + err.getvalue()

    def outbox(self, prod_root):
        try:
            with open(os.path.join(prod_root, "var", "notify_outbox.jsonl")) as f:
                return [json.loads(x) for x in f if x.strip()]
        except OSError:
            return []

    def test_cli_switch_and_outbox(self):
        prod_root = scratch("ap_cli")
        os.makedirs(os.path.join(prod_root, "var"))
        open(os.path.join(prod_root, "var", "alerts.jsonl"), "w").close()
        now = "2026-12-15T09:00"
        self.assertEqual(self._push(prod_root, "--now", now)[0], 0)
        raise_(prod_root, "ready_fail:2026-12-15", "error", "readiness FAIL: feeds", tue(9, 0))
        rc, _ = self._push(prod_root, "--now", now)
        self.assertEqual(rc, 0)
        self.assertEqual(self.outbox(prod_root), [])
        self.assertIn("would push (no etc/notify.json) ready_fail", logtext(prod_root))
        json_io.atomic_write(os.path.join(prod_root, "etc", "notify.json"), '{"schema": "notify/1", "alerts_push": true}\n')
        raise_(prod_root, "provider_fallback:market", "error", "market: PAID primary down, data from backup (FAIL)",
               tue(9, 1))
        raise_(prod_root, "red_day:core1:2026-12-15", "info", "PROD core core1: red day", tue(9, 1))
        raise_(prod_root, "slow_job:x", "warn", "a warn: not pushed", tue(9, 1))
        raise_(prod_root, "job_fail_streak:x", "warn", "x failed 3 times", tue(9, 1))   # a part has stopped: pushed (A412)
        rc, out = self._push(prod_root, "--now", "2026-12-15T09:02")
        self.assertEqual(rc, 0, out)
        ob = self.outbox(prod_root)
        self.assertEqual(len(ob), 3)
        for r in ob:
            self.assertEqual(r["kind"], "alert_push")
            self.assertTrue(r["text"].startswith("OSA "))
            self.assertNotIn("a warn: not pushed", r["text"])
        self.assertEqual(sorted(r["priority"] for r in ob), [0, 0, 1])
        self.assertTrue(any("JOB FAILING" in r["text"] and r["priority"] == 0 for r in ob))
        self.assertTrue(any("FEED FALLBACK FAIL 09:01" in r["text"] for r in ob))
        # again: nothing new; the same key within 30 minutes: quiet
        raise_(prod_root, "provider_fallback:market", "error", "market: still on the backup", tue(9, 3))
        self.assertEqual(self._push(prod_root, "--now", "2026-12-15T09:03")[0], 0)
        self.assertEqual(len(self.outbox(prod_root)), 3)
        self.assertIn("quiet (pushed in the last 30 min) provider_fallback:market", logtext(prod_root))
        # --print: nothing written
        raise_(prod_root, "provider_down:news", "error", "news down", tue(9, 4))
        rc, out = self._push(prod_root, "--print", "--now", "2026-12-15T09:04")
        self.assertEqual(rc, 0)
        self.assertIn("would push provider_down:news", out)
        self.assertEqual(len(self.outbox(prod_root)), 3)

    def test_cli_usage(self):
        prod_root = scratch("ap_cli_usage")
        rc, out = self._push(prod_root, "--bogus")
        self.assertNotEqual(rc, 0)
        self.assertIn("usage: osa alerts push", out)


if __name__ == "__main__":
    unittest.main()
