# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The manager's hooks into the cores (cfa9c35 sip_manager): the recording model's asynchronous call kept in
inputs.jsonl (A165), an edge_rules core's own folder, the owner's queued notes edits saved by the manager (A286),
the AI core's market (A476) and the replay's trade records written only when the replay stands (12/23). Scratch
folders only; no AI model is called (the stub)."""
import os
import unittest

from osa.calendar import market as cal
from osa.cores import trade_memory
from osa.cores.ai_memory_edit import owner_edits_dir, queue_owner_notes
from osa.cores.ai_trader import AiModel, GatedModel, ModelReply
from osa.core import json_io
from osa.manager.sip_manager import RecordingModel, SipManager
from tests import scen
from tests.test_manager import World, ai_core, put_core, repo_core

DAY = "2026-12-11"


class AsyncLive(AiModel):
    """A live model with an asynchronous call: the reply is ready `delay` seconds after the start."""

    def __init__(self, delay):
        super().__init__()
        self.delay, self.at, self.starts = delay, None, 0

    def can_start(self):
        return True

    def start(self, prompt, context, folder, now):
        self.at, self.starts = now, self.starts + 1
        return True, None

    def poll(self, now):
        if self.at is None or now < self.at + self.delay:
            return False, None
        self.at = None
        return True, ModelReply(ok=True, fresh=True, decision={"entries": []})


def recs(path, typ):
    return [r for r in json_io.read_jsonl(path)[0] if r.get("type") == typ]


class RecordingAsync(unittest.TestCase):
    def setUp(self):
        self.dir = scen.scratch("mgh_recm")
        self.inputs = os.path.join(self.dir, "inputs.jsonl")
        self.now = [1000]

    def model(self, live, rec=None, starts=()):
        m = RecordingModel(live, self.inputs, rec or {}, lambda: self.now[0], 600)
        m.set_starts(starts)
        return m

    def test_start_and_reply_are_recorded_at_their_minutes(self):
        live = AsyncLive(120)
        m = self.model(live)
        self.assertTrue(m.can_start())
        self.assertEqual(m.start("p", {}, self.dir, 1000)[0], True)
        self.assertEqual(m.poll(1060), (False, None))
        done, r = m.poll(1120)
        self.assertTrue(done and r.ok)
        self.assertEqual([x["t"] for x in recs(self.inputs, "ai_start")], [1000])
        self.assertEqual([x["t"] for x in recs(self.inputs, "ai")], [1120])

    def test_a_restart_replays_both_without_asking(self):
        live = AsyncLive(120)
        reply = ModelReply(ok=True, fresh=True, decision={"entries": []})
        m = self.model(live, {1120: reply}, {1000})
        self.now[0] = 5000
        self.assertEqual(m.start("p", {}, self.dir, 1000), (True, None))
        self.assertEqual(m.poll(1060), (False, None))
        self.assertEqual(m.poll(1120), (True, reply))
        self.assertEqual(live.starts, 0)
        self.assertEqual(recs(self.inputs, "ai"), [])

    def test_a_call_running_at_the_stop_is_reported_lost_at_live_minutes(self):
        live = AsyncLive(120)
        m = self.model(live, {}, {1000})
        self.now[0] = 5000
        self.assertTrue(m.start("p", {}, self.dir, 1000)[0])
        self.assertEqual(m.poll(1060), (False, None))   # the past: still replaying
        done, r = m.poll(4800)
        self.assertTrue(done)
        self.assertIn("lost when the manager restarted", r.error)
        self.assertEqual([x["t"] for x in recs(self.inputs, "ai")], [4800])
        self.assertEqual(live.starts, 0)

    def test_a_past_minute_is_not_asked(self):
        live = AsyncLive(0)
        m = self.model(live)
        self.now[0] = 5000
        started, r = m.start("p", {}, self.dir, 1000)
        self.assertFalse(started)
        self.assertIn("not asked", r.error)
        self.assertEqual(live.starts, 0)


class SyncLive(AiModel):
    """A backend that answers at once (the twin's stub): it counts what it is asked."""

    def __init__(self):
        super().__init__()
        self.asked = []

    def decide(self, prompt, context, folder, now):
        self.asked.append(now)
        return ModelReply(ok=True, fresh=True, decision={"entries": []})


class RecordedAsyncDayOnASyncBackend(unittest.TestCase):
    """A day recorded with asynchronous calls, replayed where the backend answers at once: the recorded reply, a minute
    or more after its question, was never read (the question went to decide(), "not asked", and nothing polled)."""
    setUp, model = RecordingAsync.setUp, RecordingAsync.model

    def test_a_reply_recorded_a_minute_later_is_read(self):
        live = SyncLive()
        reply = ModelReply(ok=True, fresh=True, decision={"entries": [1]})
        m = self.model(live, {1060: reply}, {1000})
        self.assertTrue(m.can_start())
        self.assertEqual(m.start("p", {}, self.dir, 1000), (True, None))
        self.assertEqual(m.poll(1060), (True, reply))
        self.assertEqual(live.asked, [])
        self.assertFalse(os.path.exists(self.inputs))   # nothing recorded again

    def test_a_replay_asks_the_backend_nothing(self):
        live = SyncLive()
        m = self.model(live, {}, {1000})
        self.now[0] = 90000   # every minute is past
        for t in range(1060, 1600, 60):
            started, r = m.start("p", {}, self.dir, t)
            self.assertFalse(started)
            self.assertIn("not asked", r.error)
        self.assertEqual(live.asked, [])
        # the replay command's gate (no_ai_calls) refuses a minute that is not past too
        self.now[0] = 2000
        m = self.model(GatedModel(live, lambda: "osa replay day: no AI calls (A499)", "AI CLI"), {}, {1000})
        started, r = m.start("p", {}, self.dir, 1960)
        self.assertFalse(started)
        self.assertIn("no AI calls", r.error)
        self.assertEqual(live.asked, [])

    def test_no_recorded_start_leaves_the_day_as_it_was(self):
        self.assertFalse(self.model(SyncLive()).can_start())

    def test_a_replayed_day_trades_the_late_answer(self):
        # asked at 10:00, answered at 10:01 with a buy of 100 AAA at 10.00: the replay places and fills it, and
        # records no question and no answer of its own at either minute
        w = World("mgh_late_answer", core=False)
        ai_core(w, memory=False)
        d = scen.day()
        inp = os.path.join(w.prod_root, "cores/b", DAY, "inputs.jsonl")
        q, a = cal.from_et(d, 601), cal.from_et(d, 602)
        json_io.append_jsonl(inp, {"type": "ai_start", "t": q})
        json_io.append_jsonl(inp, {"type": "ai", "t": a, "ok": True, "fresh": True, "cost_usd": 0.0, "error": "",
                                   "decision": {"schema": "trade_plan/1", "day": DAY, "entries": [
                                       {"ticker": "AAA", "buy": 10.00, "stop": 9.00, "target": 12.00, "shares": 100}]}})
        j, _ = json_io.read_json(os.path.join(w.prod_root, "cores/b/core.json"))
        j["ai"]["window_start"] = "10:01"   # the first question is the recorded one
        put_core(w.prod_root, "b", j)
        m = SipManager(w.opts(no_ai_calls=True))
        for mm in range(10 * 60 - 5, 10 * 60 + 11):
            m.cycle(cal.from_et(d, mm) + 30)
        f = w.fills("b")
        self.assertTrue(f and f[0].startswith("BUY 100@10.0"), f)
        self.assertEqual([r["t"] for r in recs(inp, "ai_start")], [q])
        self.assertEqual([r["t"] for r in recs(inp, "ai") if r["t"] <= a], [a])


class Hooks(unittest.TestCase):
    def test_an_edge_core_gets_its_own_folder(self):
        w = World("mgh_edge", core=False)
        j = repo_core("tqqq_trend")
        j["enabled"] = True   # the placeholder ships off
        put_core(w.prod_root, "e", j)
        m = SipManager(w.opts())
        m.cycle(cal.from_et(scen.day(), 4 * 60 + 5) + 30)
        self.assertTrue(os.path.isdir(os.path.join(w.prod_root, "var/edge/e")))

    def test_the_owners_queued_notes_are_saved_by_the_manager(self):
        w = World("mgh_notes", core=False)
        ai_core(w)
        now = cal.from_et(scen.day(), 4 * 60 + 5) + 30
        ok, why = queue_owner_notes(w.prod_root, "b", "# notes\nwatch the open\n", now - 60)
        self.assertTrue(ok, why)
        m = SipManager(w.opts())
        notes = m.cycle(now) + m.cycle(now + 60)
        self.assertTrue(any("owner notes edit" in n for n in notes), notes)
        done = os.path.join(owner_edits_dir(w.prod_root, "b"), "done")
        self.assertEqual(len(os.listdir(done)), 1)
        al = json_io.read_text(os.path.join(w.prod_root, "var/alerts.jsonl")) or ""
        self.assertIn("ai_memory_edit:b:", al)

    def test_an_ai_core_gets_the_market_on_a_live_day_only(self):
        w = World("mgh_market", core=False)
        ai_core(w, memory=False)
        m = SipManager(w.opts())
        m.cycle(cal.from_et(scen.day(), 4 * 60 + 5) + 30)
        self.assertIsNotNone(m.days_["b"].strategy.market)

    def test_replay_records_are_released_after_the_day_is_set_up(self):
        w = World("mgh_hold", core=True)
        m = SipManager(w.opts())
        m.cycle(cal.from_et(scen.day(), 4 * 60 + 5) + 30)
        self.assertFalse(trade_memory.replay_records_held("a"))
        m2 = SipManager(w.opts())   # a restart replays the day
        m2.cycle(cal.from_et(scen.day(), 4 * 60 + 10) + 30)
        self.assertFalse(trade_memory.replay_records_held("a"))


if __name__ == "__main__":
    unittest.main()
