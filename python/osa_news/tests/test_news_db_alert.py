# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""automate/osa_news_db_alert.py (11/13 vet): ONE alert per osa_news_db outage (an exit 4 crash loop, or not running
for --down-sec), none for the manager's restarts while it lasts, ONE recovered message once the writer has run
--stable-sec; a message is recorded only when a sender returned 0. Fake clock (OSA_NEWS_DB_ALERT_NOW) and fake
senders (OSA_ALERT_MAIL_CMD / OSA_ALERT_PUSH_CMD write what they get to a file)."""

import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, '..', '..', '..', 'automate', 'osa_news_db_alert.py')
T0 = 1794600000.0


class NewsDbAlert(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.sent = os.path.join(self.d, 'sent.txt')
        self.fake = os.path.join(self.d, 'send.sh')
        with open(self.fake, 'w') as h:
            h.write('#!/bin/bash\n{ echo "ARGS $*"; cat; echo; } >> %s\nexit ${FAKE_RC:-0}\n' % self.sent)
        os.chmod(self.fake, 0o755)
        self.mstate = os.path.join(self.d, 'state.json')
        self.state = os.path.join(self.d, 'alert.json')

    def manager(self, **ndb):
        with open(self.mstate, 'w') as h:
            json.dump({'news_db': ndb}, h)

    def run_at(self, t, rc=0):
        env = dict(os.environ, OSA_NEWS_DB_ALERT_NOW=str(t), OSA_ALERT_MAIL_CMD=self.fake, OSA_ALERT_PUSH_CMD=self.fake,
                   FAKE_RC=str(rc))
        r = subprocess.run([sys.executable, SCRIPT, '--alert', '--state', self.state, '--manager-state', self.mstate],
                           env=env, capture_output=True, text=True, timeout=60)
        return r

    def subjects(self):
        out = []
        try:
            for line in open(self.sent):
                if line.startswith('ARGS ') and '--sms' not in line and line.strip() != 'ARGS':
                    out.append(line[5:].strip())
        except OSError:
            pass
        return out

    def test_one_alert_per_exit_4_outage_then_recovered(self):
        self.manager(enabled=True, running=False, pid=None, started=T0 - 50, last_exit=4, last_exit_time=T0,
                     next_start=T0 + 30, restarts=1)
        r = self.run_at(T0 + 60)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn('DOWN', r.stdout)
        self.assertIn('alert sent', r.stdout)
        # the manager restarts it, it exits 4 again, again and again: no more alerts
        for k in range(1, 6):
            t = T0 + 60 + 300 * k
            self.manager(enabled=True, running=k % 2 == 0, pid=2000 + k, started=t - 20, last_exit=4,
                         last_exit_time=t - 25, next_start=t + 60, restarts=1 + k)
            r = self.run_at(t)
            self.assertEqual(r.returncode, 1)
            self.assertIn('one alert per outage', r.stdout)
        self.assertEqual(self.subjects(), [s for s in self.subjects() if 'DOWN' in s])
        self.assertEqual(len([s for s in self.subjects() if 'DOWN' in s]), 1)
        # running again: not healthy until it has run --stable-sec (600 s)
        t = T0 + 3000
        self.manager(enabled=True, running=True, pid=3000, started=t - 300, last_exit=4, last_exit_time=t - 330)
        r = self.run_at(t)
        self.assertIn('not stable yet', r.stdout)
        self.assertEqual(len(self.subjects()), 1)
        t += 400                                            # 700 s up: recovered, one message
        r = self.run_at(t)
        self.assertEqual(r.returncode, 0)
        self.assertIn('recovered message sent', r.stdout)
        self.assertEqual(len(self.subjects()), 2)
        self.assertIn('recovered', self.subjects()[1])
        r = self.run_at(t + 300)                            # still fine: nothing more
        self.assertEqual(len(self.subjects()), 2)
        self.assertNotIn('outage', json.load(open(self.state)))

    def test_a_quick_restart_is_not_an_outage(self):
        self.manager(enabled=True, running=False, started=T0 - 3000, last_exit=1, last_exit_time=T0,
                     next_start=T0 + 30)
        r = self.run_at(T0 + 40)
        self.assertEqual(r.returncode, 0)
        self.assertIn('restarting', r.stdout)
        r = self.run_at(T0 + 700)                           # not running for --down-sec: an outage
        self.assertEqual(r.returncode, 1)
        self.assertEqual(len(self.subjects()), 1)

    def test_not_recorded_when_no_sender_worked(self):
        self.manager(enabled=True, running=False, last_exit=4, last_exit_time=T0, next_start=T0 + 30)
        r = self.run_at(T0 + 10, rc=1)
        self.assertIn('alert NOT sent', r.stdout)
        self.assertFalse(json.load(open(self.state))['outage'].get('alerted'))
        r = self.run_at(T0 + 310)                           # the next run tries again
        self.assertIn('alert sent', r.stdout)
        self.assertEqual(len(self.subjects()), 2)            # the failed try reached the fake too

    def test_off_and_no_state(self):
        self.manager(enabled=False)
        r = self.run_at(T0)
        self.assertEqual((r.returncode, 'OFF' in r.stdout), (0, True))
        os.remove(self.mstate)
        r = self.run_at(T0)
        self.assertEqual(r.returncode, 0)
        self.assertEqual(self.subjects(), [])


if __name__ == '__main__':
    unittest.main()
