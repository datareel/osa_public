# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The manual switches (docs/manual_switches.md): each one is off by default and on only when turned on by hand in a
core's core.json. The engine's test_manual_switches, the defaults part: every switch is off in the build's own
defaults (TradeSettings, AiSettings, etc/news_hot.json) and through the loader for a core file that names none.
A new manual switch is added to SWITCHES (its key and its off value) and to docs/manual_switches.md."""
import os
import unittest

from osa.core import json_io
from osa.settings import settings as S

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))

# the "settings" keys of the manual switches and their off value
SWITCHES = (
    ("entry_types_off", []),                      # no entry rule turned off
    ("momentum_fade_block", False),
    ("max_target_r", 0),
    ("max_loss_r", 0),
    ("max_order_pct_adv", 0),                     # the order size limit (shipped off)
    ("cancel_entries_at_cutoff_live", False),     # the entry cutoff on a live core (shipped off)
)


def off_value(v, off):
    if isinstance(off, bool) or not isinstance(off, (int, float)):
        return v == off and type(v) is type(off)
    return isinstance(v, (int, float)) and not isinstance(v, bool) and float(v) == float(off)


class ManualSwitches(unittest.TestCase):
    def test_every_manual_switch_is_off_by_default(self):
        t = S.TradeSettings()
        self.assertEqual(t.entry_types_off, [])
        self.assertFalse(t.momentum_fade_block)
        self.assertEqual(t.max_target_r, 0.0)
        self.assertEqual(t.max_loss_r, 0.0)
        self.assertEqual(t.max_order_pct_adv, 0.0)
        self.assertFalse(t.cancel_entries_at_cutoff_live)
        self.assertFalse(S.AiSettings().own_short_levels)
        # the same through the loader: a core file that names none of them
        c, e = S.load_core_config({"name": "t", "model": "sip_rules", "settings": {}})
        self.assertEqual(e, [])
        for k, off in SWITCHES:
            self.assertTrue(hasattr(c.trade, k), k)
            self.assertTrue(off_value(getattr(c.trade, k), off), "on by default: " + k)
        # the news hot list's recheck (etc/news_hot.json, the build's copy)
        hot, why = json_io.read_json(os.path.join(REPO, "etc", "news_hot.json"))
        self.assertIsInstance(hot, dict, why)
        self.assertIs(hot.get("recheck"), False)


if __name__ == "__main__":
    unittest.main()
