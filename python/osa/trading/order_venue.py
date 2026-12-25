# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Where a session's orders go when it is not virtual. The twin trades nothing: it has no venue of its own, only this
interface (tests implement it to check the session's and the executor's venue paths). Unset (virtual, the default)
nothing changes: the session's VirtualBroker fills on bars."""


class OrderVenue:
    def pre_submit(self, intent, session, now):
        """Before an order the risk gate passed is booked: "" = it may go, else the refusal."""
        raise NotImplementedError

    def send(self, order, session, now):
        """The booked order to the venue: "" = sent, else why not (the order is closed)."""
        raise NotImplementedError

    def cancel(self, order, session, now):
        """True when the venue took the cancel (or the order is already gone there)."""
        raise NotImplementedError

    def poll(self, session, now, last):
        """Once a cycle: the venue's fills and ends applied to the session; returns the fills applied."""
        raise NotImplementedError

    def describe(self):
        raise NotImplementedError
