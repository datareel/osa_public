# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""A258: a core's waiting rows against the whole plan list of a new file version, the twin of
cpp/src/cores/plan_list.h. A waiting row that is not on the list stops waiting; one that is takes the list's newest
row in full. A working (placed) entry is not touched."""


def apply_plan_list(pending, lst):
    """pending: symbol -> the waiting row (changed in place). Returns the symbols that stopped waiting."""
    dropped = []
    for sym in list(pending):
        now = None
        for r in lst:
            if r.symbol == sym and r.side == pending[sym].side:
                now = r   # the last row of the symbol wins (as the file)
        if now is None:
            dropped.append(sym)
            del pending[sym]
            continue
        pending[sym] = now
    return dropped


class PlanListState:
    """The state-based reader: once a list has come (a live day), the core's rows ARE the newest list. Each minute
    every listed row is tried again. Before any list (a replay recorded before A258): off."""

    def __init__(self):
        self.on = False
        self.rows = {}   # symbol -> the listed row (the last one of the symbol in the file)

    def take(self, lst, waiting):
        """The new list; returns the symbols that were listed or waiting before and are not now."""
        nxt = {}
        for r in lst:
            nxt[r.symbol] = r
        gone = [k for k in sorted(self.rows) if k not in nxt]
        gone += [k for k in sorted(waiting) if k not in nxt and k not in self.rows]
        self.rows = nxt
        self.on = True
        return gone

    def listed(self):
        return [self.rows[k] for k in sorted(self.rows)]
