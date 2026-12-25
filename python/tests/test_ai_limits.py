# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The AI login's shared cooldown after a rate limit or overload answer (ai_limits.py; the engine's
rate-limit test of the AI CLI model and ai_cooldown_ships_off in cpp/tests/test_ai_cores.cpp). The
twin calls no AI: the login's answers are recorded replies (the AI CLI's error reply as a stub's decision)."""
import os
import unittest

from osa.core.json_io import read_json, read_jsonl
from osa.cores.ai_limits import (ai_limit_hit, ai_limit_ok, ai_limit_why, ai_limits_dir, ai_limits_on,
                                 cli_reply_limited, reset_ai_limits_dir, set_ai_limits_dir)
from osa.cores.ai_trader import AiTraderStrategy, GatedModel, StubModel, make_model

from . import scen
from .scen import scratch
from .test_ai import EMPTY, Desk, MemModel, ai_core

LIMITED_429 = {"type": "result", "is_error": True, "api_error_status": 429, "result": "API Error: 429"}


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


class CountingStub(StubModel):
    """A recorded answer each call (the login's own reply), counting the calls that reached it."""

    def __init__(self, decision):
        super().__init__(decision)
        self.calls = 0

    def decide(self, prompt, context, folder, now):
        self.calls += 1
        self.given = False
        return super().decide(prompt, context, folder, now)


class Cooldown(unittest.TestCase):
    def tearDown(self):
        reset_ai_limits_dir()

    def test_the_reply_reader(self):
        # only an error reply counts; the AI CLI's "usage limit reached|<epoch>" names the reset
        self.assertEqual(cli_reply_limited('{"type":"result","is_error":true,"api_error_status":429,'
                                           '"result":"API Error: 429 rate_limit_error"}'), (True, 0, "rate limited"))
        self.assertEqual(cli_reply_limited('{"is_error":true,"result":"AI usage limit reached|1798050000"}'),
                         (True, 1798050000, "usage limit reached"))
        self.assertEqual(cli_reply_limited('{"is_error":true,"api_error_status":529,"result":"Overloaded"}')[2],
                         "overloaded")
        self.assertFalse(cli_reply_limited('{"is_error":false,"result":"I hit no rate limit today"}')[0])
        self.assertFalse(cli_reply_limited('{"is_error":true,"result":"some other failure"}')[0])
        self.assertEqual(cli_reply_limited("Error: 529 overloaded")[2], "overloaded")

    def test_the_backoff_and_the_reset(self):
        # 300, 600, 1200, 2400, 3600, 3600 s; ok clears it; per login
        set_ai_limits_dir(scratch("ai_limits_backoff"))
        t0 = 1798000000
        self.assertEqual(ai_limit_why("ai_cli", t0), "")
        got = [ai_limit_hit("ai_cli", t0, 0, "rate limited") - t0 for _ in range(6)]
        self.assertEqual(got, [300, 600, 1200, 2400, 3600, 3600])
        self.assertTrue(ai_limit_why("ai_cli", t0 + 100).startswith("ai_cli rate limited until"))
        self.assertIn("(rate limited, backoff 3600 s (6 in a row))", ai_limit_why("ai_cli", t0 + 100))
        self.assertEqual(ai_limit_why("ai_cli", t0 + 3601), "")
        self.assertEqual(ai_limit_why("ai_api", t0 + 100), "")   # per login
        ai_limit_ok("ai_cli")
        self.assertEqual(ai_limit_hit("ai_cli", t0, 0, "rate limited") - t0, 300)   # the count starts again
        self.assertEqual(ai_limit_hit("ai_cli", t0, t0 + 7200, "usage limit reached"), t0 + 7200)   # the reset wins
        s, _ = read_json(os.path.join(ai_limits_dir(), "ai_cli.json"))
        self.assertEqual((s["schema"], s["agent"], s["blocked_until"], s["strikes"], s["reason"]),
                         ("ai_limit/1", "ai_cli", t0 + 7200, 2, "usage limit reached, reset time from the answer"))
        self.assertTrue(s["blocked_until_et"].endswith(" ET"))
        ai_limit_ok("ai_cli")
        self.assertEqual(ai_limit_why("ai_cli", t0 + 100), "")

    def test_a_limit_answer_blocks_every_call_of_the_login_until_the_reset(self):
        # through the model: a recorded 429 answer of the AI CLI; the next calls are skipped without asking, and
        # another core on the same login waits too
        set_ai_limits_dir(scratch("ai_limits_model"))
        clock = Clock(1798000000)
        inner = CountingStub(LIMITED_429)
        m = GatedModel(inner, None, "AI CLI", "ai_cli", clock)
        folder = scratch("ai_limits_model_ai")
        r = m.decide("p", {}, folder, scen.at(10, 0))
        self.assertTrue(not r.ok and r.limited)
        self.assertIn("AI CLI answered an error: rate limited, no AI CLI call until", r.error)
        clock.t += 60
        r2 = m.decide("p", {}, folder, scen.at(10, 1))   # skipped: the login is not asked again
        self.assertTrue(not r2.ok and r2.limited)
        self.assertTrue(r2.error.startswith("ai_cli rate limited until"))
        self.assertTrue(r2.error.endswith(": no AI CLI call"))
        other_inner = CountingStub(EMPTY)
        other = GatedModel(other_inner, None, "AI CLI", "ai_cli", clock)
        r3 = other.decide("p", {}, folder, scen.at(10, 2))
        self.assertTrue(not r3.ok and r3.limited)
        self.assertEqual((inner.calls, other_inner.calls), (1, 0))
        # the async form is gated the same way
        started, r4 = other.start("p", {}, folder, scen.at(10, 3))
        self.assertTrue(not started and r4.limited)
        # after the block the next due call is the retry; a normal answer clears the count
        clock.t += 300
        r5 = other.decide("p", {}, folder, scen.at(10, 6))
        self.assertTrue(r5.ok and not r5.limited)
        self.assertEqual(other_inner.calls, 1)
        s, _ = read_json(os.path.join(ai_limits_dir(), "ai_cli.json"))
        self.assertEqual((s["strikes"], s["blocked_until"], s["reason"]), (0, 0, ""))

    def test_the_strategy_logs_the_skipped_calls(self):
        set_ai_limits_dir(scratch("ai_limits_strategy"))
        c = ai_core()
        c.ai.backend = "live"
        c.ai.every_min = 1
        d = Desk(c, "ai_limits_desk")
        inner = MemModel()
        clock = Clock(1798000000)
        ai_limit_hit("ai_cli", clock.t, 0, "rate limited")
        st = AiTraderStrategy(GatedModel(inner, lambda: "", "AI CLI", "ai_cli", clock), "", scratch("ai_limits_st_ai"))
        for i in range(3):
            st.on_minute(d.ctx(10, i))
        self.assertEqual(inner.calls, 0)
        said = [r for r in d.decisions() if r.get("result") == "error"
                and r["why"].startswith("ai_cli rate limited until") and r["why"].endswith(": no AI CLI call")]
        self.assertEqual(len(said), 3)
        clock.t += 301
        st.on_minute(d.ctx(10, 5))
        self.assertEqual(inner.calls, 1)

    def test_the_kill_switch_comes_first(self):
        set_ai_limits_dir(scratch("ai_limits_halt"))
        clock = Clock(1798000000)
        ai_limit_hit("ai_cli", clock.t, 0, "rate limited")
        r = GatedModel(CountingStub(EMPTY), lambda: "kill switch on (HALT)", "AI CLI", "ai_cli", clock).decide(
            "p", {}, "", scen.at(10, 0))
        self.assertEqual((r.error, r.limited), ("kill switch on (HALT): no AI CLI call", False))

    def test_the_manager_models_go_through_the_login(self):
        c = ai_core()
        for backend, what, agent in (("live", "AI CLI", "ai_cli"), ("api", "AI API", "ai_api")):
            c.ai.backend = backend
            m = make_model(c, [], lambda: "")
            self.assertIsInstance(m, GatedModel)
            self.assertEqual((m.what, m.agent), (what, agent))

    def test_ai_cooldown_ships_off(self):
        # with no etc/ai_limits.json in the data root there is no cooldown (no file is read or written, an error
        # answer is only an error); {"enabled": true} turns it on
        was = os.environ.get("OSA_PUBLIC_DATA")
        root = scratch("ai_limits_off")
        os.makedirs(root + "/etc", exist_ok=True)
        os.environ["OSA_PUBLIC_DATA"] = root
        try:
            reset_ai_limits_dir()
            self.assertFalse(ai_limits_on())
            self.assertEqual(ai_limit_why("ai_cli", 1798000000), "")
            r = GatedModel(CountingStub(LIMITED_429), None, "AI CLI", "ai_cli").decide("p", {}, "", scen.at(10, 0))
            self.assertEqual((r.ok, r.limited, r.error), (False, False, "AI CLI answered an error"))
            self.assertFalse(os.path.exists(root + "/var/ai_limits"))
            with open(root + "/etc/ai_limits.json", "w") as f:
                f.write('{"enabled": false}')
            self.assertFalse(ai_limits_on())
            with open(root + "/etc/ai_limits.json", "w") as f:
                f.write('{"enabled": true}')
            self.assertTrue(ai_limits_on())
            self.assertEqual(ai_limits_dir(), root + "/var/ai_limits")
        finally:
            if was is None:
                os.environ.pop("OSA_PUBLIC_DATA", None)
            else:
                os.environ["OSA_PUBLIC_DATA"] = was


class HoldLogin(unittest.TestCase):
    """The hold AI cores' calls go through the same login: a live hold core's model is gated by the cooldown."""

    def tearDown(self):
        reset_ai_limits_dir()

    def test_a_blocked_login_skips_the_hold_ai_call(self):
        from .test_hold import World, ai_bars, prompts
        set_ai_limits_dir(scratch("ai_limits_hold"))
        w = World("hold_ai_limits", "tam_ai", lambda j: j.update(enabled=True), prompts("hold_ai_limits"))
        j = w.config_json()
        j["ai"]["backend"] = "live"
        w.write(j)
        ai_bars(w.src)
        import time
        ai_limit_hit("ai_cli", int(time.time()), 0, "rate limited")
        w.day("2026-12-08")
        op = [r for r in read_jsonl(w.prod_root + "/cores/h/hold/steps.jsonl")[0] if r["type"] == "open"][0]
        self.assertEqual(op["ai"]["result"], "error")
        self.assertTrue(op["ai"]["why"].startswith("ai_cli rate limited until"))
        self.assertTrue(op["ai"]["why"].endswith(": no AI CLI call"))



class ManagerAlert(unittest.TestCase):
    """One ai_rate_limited:<login> warning per block, raised by the manager's cycle."""

    def tearDown(self):
        reset_ai_limits_dir()

    def test_one_alert_per_block(self):
        import time
        from osa.calendar import market as cal
        from osa.manager.sip_manager import SipManager
        from .test_manager import World
        w = World("ai_limits_alert", core=False)
        set_ai_limits_dir(scratch("ai_limits_alert_dir"))
        m = SipManager(w.opts())
        ai_limit_hit("ai_cli", int(time.time()), 0, "rate limited")
        for mm in (600, 601, 602):
            m.cycle(cal.from_et(scen.day(), mm) + 30)
        alerts = [r for r in read_jsonl(os.path.join(w.prod_root, "var", "alerts.jsonl"))[0]
                  if r.get("key") == "ai_rate_limited:ai_cli"]
        self.assertEqual(len(alerts), 1)
        self.assertTrue(alerts[0]["text"].startswith("ai_cli rate limited until"))
        self.assertTrue(alerts[0]["text"].endswith(": its AI calls are skipped until then"))
        self.assertEqual(alerts[0]["level"], "warn")
        ai_limit_ok("ai_cli")
        m.cycle(cal.from_et(scen.day(), 603) + 30)
        ai_limit_hit("ai_cli", int(time.time()), 0, "rate limited")   # a new block: a new alert
        m.cycle(cal.from_et(scen.day(), 604) + 30)
        alerts = [r for r in read_jsonl(os.path.join(w.prod_root, "var", "alerts.jsonl"))[0]
                  if r.get("key") == "ai_rate_limited:ai_cli"]
        self.assertEqual(len(alerts), 2)


if __name__ == "__main__":
    unittest.main()
