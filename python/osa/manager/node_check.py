# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Is this still the computer that should trade? (CHANGELOG A473, twin of cpp/src/manager/node_check.{h,cpp})

Cron asks the cluster's node gate ($DRTRADE_GATE: exit 0 yes, 1 no) before it starts a manager. A manager that was
already running never asked again, so after a fail over it could trade on beside the other computer's. The running
manager now asks the same program each minute, as a child process it never waits for.
  * kRefusals "no" answers in a row: stop (the caller alerts and ends the manager as `osa manager stop` does);
  * a gate that cannot be run, ends in another way or takes too long is no answer: it stops nothing;
  * no gate given (a computer without a cluster): nothing is asked.

The public twin starts no outside process by itself: `spawn(argv)` comes from the caller and returns a handle with
poll() (None while running, else the exit code) and kill(). Without spawn a gate is never run: every ask is no
answer, which stops nothing."""


class NodeCheck:
    EVERY_SEC = 60
    TIMEOUT_SEC = 50
    REFUSALS = 3

    def __init__(self, gate, job, spawn=None):
        self.gate = gate or ""
        self.job = job
        self._spawn = spawn
        self._child = None
        self._asked = 0
        self._refused = 0
        self._no_answer = 0

    def refusals(self):
        return self._refused

    def no_answers(self):
        return self._no_answer

    def asking(self):
        """the gate running now, None: none"""
        return self._child

    def close(self):
        self._kill_child()

    def _kill_child(self):
        if self._child is None:
            return
        try:
            self._child.kill()
        except Exception:
            pass
        self._child = None

    def must_stop(self, now):
        """Called every cycle; never waits. True: this computer may not trade any more."""
        if not self.gate:
            return False
        if self._child is not None:
            try:
                code = self._child.poll()
            except Exception:
                code = -1
            if code is None:
                if 0 <= now - self._asked < self.TIMEOUT_SEC:
                    return False
                self._kill_child()
                self._no_answer += 1
            else:
                self._child = None
                if code == 0:
                    self._refused = self._no_answer = 0
                elif code == 1:
                    self._refused += 1
                    self._no_answer = 0
                else:
                    self._no_answer += 1
                if self._refused >= self.REFUSALS:
                    return True
        if self._asked and now >= self._asked and now - self._asked < self.EVERY_SEC:
            return False
        self._asked = now
        if self._spawn is None:
            self._no_answer += 1
            return False
        try:
            self._child = self._spawn([self.gate, self.job])
        except Exception:
            self._child = None
            self._no_answer += 1
        return False
