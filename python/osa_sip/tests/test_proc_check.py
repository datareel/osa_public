# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Offline tests of the SIP process checker (osa_sip/proc_check.py): python3 -m unittest tests.test_proc_check
(run from python/osa_sip). Standard library only. Each test builds a fake ~/osa_data in a temporary
folder: a day of manager runs simulated by osa_sip/manager.py, their run logs, the archive and the
cron job logs, then checks what the checker finds.
"""

import datetime
import glob
import gzip
import json
import os
import shutil
import sys
import tempfile
import time
import unittest

os.environ.setdefault('OSA_PROC_CHECK_KEYS', '0')   # the key load check reads the real database

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

os.environ['TZ'] = 'America/New_York'
time.tzset()

from osa_sip import manager as m  # noqa: E402
from osa_sip import proc_check as pc  # noqa: E402

# Offline: the tests never reach a live data feed, the broker or the website with the user's own keys
for _name in ('FINVIZ_AUTH_TOKEN', 'WEBULL_PAPER_APP_KEY', 'WEBULL_PAPER_APP_SECRET', 'OSA_UPLOAD_KEY'):
    os.environ.pop(_name, None)

FRIDAY = datetime.date(2026, 10, 23)
CRONTAB = [
    '@reboot ~/git/osa_public/automate/osa_sip_manager.sh ensure',
    '* * * * * ~/git/osa_public/automate/osa_sip_manager.sh ensure',
    '32 5 * * mon,tue,wed,thu,fri . ~/.finviz_auth; ~/git/osa_public/automate/osa_sip_validate.sh',
    '30 20 * * * ~/git/osa_public/automate/osa_archive.sh',
    '10 1 * * * ~/git/osa_public/automate/osa_log_rotate.sh rotate',
    '40 1 * * * ~/git/osa_public/automate/osa_log_rotate.sh purge',
]


def stamp(ts):
    return datetime.datetime.fromtimestamp(ts).strftime('%Y%m%d_%H%M%S')


def run_log(ts, profile, analyzed=None, phase=None, extra=''):
    phase = phase or pc.Checker.expected_phase(ts)
    analyzed = analyzed if analyzed is not None else {'full': 55, 'fast': 35, 'slim': 18}.get(profile, 50)
    return (f"Starting the OSA SIP stocks in play screener\n"
            f"2026-10-23 09:30:01 INFO    [osa_sip] gainers screen ({phase}): analyzing the top 5 gainers, 2 not "
            f"already in the run: AAA, BBB\n"
            f"2026-10-23 09:30:01 INFO    [osa_sip] run {stamp(ts + 1)}: 812 stocks pass the pre-screen "
            f"(Finviz Elite), analyzing {analyzed}\n"
            f"2026-10-23 09:31:00 ERROR   [osa_sip] XYZ: skipped - no price history\n"
            f"{extra}"
            f"2026-10-23 09:33:00 INFO    [osa_sip] day trade list: 10 stocks, sip_daytrade_top10.txt\n"
            f"Uploading /x to host:/y (attempt 1 of 5)\nUpload of /x complete\nFinished at 10/23/2026, run time 300s\n")


class Fixture:
    """A fake osa_data folder with a simulated day of SIP runs."""

    def __init__(self, day=FRIDAY, duration=None, logs_gz=False):
        self.tmp = tempfile.mkdtemp(prefix='osa_pc_')
        self.data = os.path.join(self.tmp, 'osa_data')
        self.logs = os.path.join(self.data, 'logs')
        self.mdir = os.path.join(self.data, 'var', 'osa_sip_manager')
        self.repo = os.path.join(self.tmp, 'repo')
        self.archive = os.path.join(self.data, 'screeners', 'sip', 'reports', 'archive')
        for d in (self.logs, self.mdir, self.archive, os.path.join(self.repo, 'automate'),
                  os.path.join(self.data, 'all_stocks')):
            os.makedirs(d)
        open(os.path.join(self.repo, 'automate', 'osa_log_rotate.sh'), 'w').close()
        self.day = day
        self.config = m.load_config()
        mins = {'full': 7.5, 'fast': 5.0, 'slim': 3.0}
        duration = duration or (lambda start, profile: mins[profile] * 60)
        sim = m.simulate(self.config, day, duration)
        self.history = []
        for r in sim:
            outcome = r['outcome']
            result = 'stopped' if outcome == 'stopped' else 'ok'
            log = os.path.join(self.logs, f"run_osa_sip_model_mgr_{stamp(r['start'])}.log")
            rec = {'start': r['start'], 'end': r['end'], 'duration': round(r['end'] - r['start'], 1),
                   'profile': r['profile'], 'kind': r['kind'], 'reason': r['reason'], 'rc': 0 if result == 'ok' else -2,
                   'result': result, 'stages': {}, 'estimate': mins[r['profile']] * 60, 'log': log,
                   'use_for_estimate': result == 'ok'}
            self.history.append(rec)
            self.write(log, run_log(r['start'], r['profile']), gz=logs_gz)
            if result == 'ok':
                for kind in ('daytrade_top10', 'candidates'):
                    open(os.path.join(self.archive, f"sip_{kind}_{stamp(r['start'] + 1)}.csv"), 'w').close()
        self.save_history()
        # the pipeline keeps the newest 60 runs in reports/archive and moves older ones to history
        stamps = sorted({p.rsplit('_', 2)[-2] + '_' + p.rsplit('_', 1)[-1][:6]
                         for p in glob.glob(os.path.join(self.archive, 'sip_*.csv'))})
        os.makedirs(os.path.join(self.archive, 'history'))
        for s in stamps[:-60]:
            for p in glob.glob(os.path.join(self.archive, f'sip_*_{s}.csv')):
                shutil.move(p, os.path.join(self.archive, 'history'))
        last = [h for h in self.history if h['result'] == 'ok']
        with open(os.path.join(self.data, 'all_stocks', 'osa_sip_last_update.txt'), 'w') as f:
            f.write(str(int(last[-1]['end'])) if last else '0')
        for name, hhmm, body in (('osa_sip_validate_', '05:32', 'Finished at 10/23/2026 05:35, run time 180s\n'),
                                 ('osa_archive_', '20:30', 'Finished at 10/23/2026 08:30:12 PM EDT: 0 archived, '
                                                           '3 logs purged, 0 error(s)\n'),
                                 ('osa_log_rotate_', '01:10', 'Finished at 01:10:05: 12 rotated, 0 error(s), '
                                                              '0 warning(s)\n'),
                                 ('osa_log_purge_', '01:40', 'Finished at 01:40:02: 1 purged, 0 error(s), '
                                                             '0 warning(s)\n')):
            self.write(os.path.join(self.logs, f"{name}{stamp(m.at_time(day, hhmm) + 3)}.log"), body)
        self.write(os.path.join(self.logs, 'osa_sip_manager.log'),
                   f"{day.isoformat()} 03:58:00 INFO    OSA SIP manager started, pid 100\n")

    def write(self, path, text, gz=False):
        if gz:
            d = os.path.join(self.logs, 'archive', os.path.basename(path).split('_')[-2])
            os.makedirs(d, exist_ok=True)
            with gzip.open(os.path.join(d, os.path.basename(path) + '.gz'), 'wt') as f:
                f.write(text)
        else:
            with open(path, 'w') as f:
                f.write(text)

    def save_history(self):
        with open(os.path.join(self.mdir, 'history.jsonl'), 'w') as f:
            for h in self.history:
                f.write(json.dumps(h) + '\n')

    def check(self, now='23:00', crontab=CRONTAB, today=False):
        os.environ['OSA_SIP_MANAGER_DIR'] = self.mdir
        return pc.Checker(self.day, m.at_time(self.day, now), self.data, self.logs, self.mdir, self.repo,
                          self.config, crontab, 30, is_today=today).run_all()

    def cleanup(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


def by(ch, check):
    return [r for r in ch.rows if r['check'] == check]


class CheckerTests(unittest.TestCase):

    def setUp(self):
        self.fx = Fixture()

    def tearDown(self):
        self.fx.cleanup()

    def test_good_day_passes(self):
        ch = self.fx.check()
        bad = [r for r in ch.rows if pc.SEVERITY[r['status']] >= pc.SEVERITY[pc.WARN]]
        self.assertEqual(bad, [], '\n'.join(f"{r['check']}: {r['status']} {r['detail']}" for r in bad))
        for name in ('open run', 'close run', 'after-hours close run', 'pre-open run', 'pre-close run'):
            self.assertEqual(by(ch, name)[0]['status'], pc.PASS, name)
        self.assertEqual(ch.overall(), pc.PASS)
        # the preempted runs are recovered by design
        self.assertTrue(all(r['status'] == pc.NOIMPACT for r in by(ch, 'run stopped')))

    def write_production(self, *recs):
        d = os.path.join(self.fx.data, 'var', 'osa_sip_run_cpp')
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, 'production.jsonl'), 'w') as f:
            f.write(json.dumps({'stamp': 'x', 'time': '2026-10-22T15:00:00', 'published': 'python',
                                'fallback_error': 'old day'}) + '\n')          # another day: not counted
            for hhmm, rec in recs:
                f.write(json.dumps(dict(rec, time=f'2026-10-23T{hhmm}:05', stamp=f'20261023_{hhmm.replace(":", "")}00'))
                        + '\n')
            f.write('not json\n')

    def test_publish_double_failure(self):
        """11/11 review: a run whose C++ publish and Python fallback both failed published nothing: FAIL when it is the
        day's last production record, WARN when a later run published again; a working fallback is INFO."""
        ok = {'runner': 'cpp', 'published': 'cpp', 'parity': True}
        both = {'runner': 'cpp', 'published': 'python', 'why': 'osa_sip_run failed: rc 1',
                'fallback_error': 'RuntimeError: disk full'}
        self.write_production(('09:00', ok), ('09:15', both))
        rows = by(self.fx.check(), 'publish failed')
        self.assertEqual([r['status'] for r in rows], [pc.FAIL])
        self.assertIn('RuntimeError: disk full', rows[0]['detail'])
        self.assertEqual(rows[0]['time'], '09:15:05')
        self.assertEqual(self.fx.check().overall(), pc.FAIL)
        self.write_production(('09:15', both), ('09:30', ok))
        rows = by(self.fx.check(), 'publish failed')
        self.assertEqual([r['status'] for r in rows], [pc.WARN])
        self.write_production(('09:15', {'published': 'python', 'why': 'x'}), ('09:30', ok))
        ch = self.fx.check()
        self.assertEqual(by(ch, 'publish failed'), [])
        self.assertEqual(by(ch, 'publish')[0]['status'], pc.INFO)
        self.assertIn('C++ 1, Python fallback 1', by(ch, 'publish')[0]['detail'])
        self.write_production(('09:30', ok))
        self.assertEqual(by(self.fx.check(), 'publish')[0]['status'], pc.PASS)

    def test_rows_sorted_by_time(self):
        ch = self.fx.check()
        times = [r['time'] for r in ch.rows if r['time']]
        self.assertEqual(times, sorted(times))

    def test_late_open_run_fails(self):
        for h in self.fx.history:
            if h['kind'] == 'open':
                h['start'] += 20 * 60
                h['end'] += 20 * 60
        self.fx.save_history()
        ch = self.fx.check()
        self.assertEqual(by(ch, 'open run')[0]['status'], pc.FAIL)
        self.assertEqual(ch.overall(), pc.FAIL)

    def test_missed_cadence_window(self):
        lo, hi = m.at_time(FRIDAY, '11:00'), m.at_time(FRIDAY, '14:00')
        self.fx.history = [h for h in self.fx.history if not lo <= h['start'] < hi]
        self.fx.save_history()
        ch = self.fx.check()
        row = by(ch, 'cadence 10:30-15:00 /15m')[0]
        self.assertEqual(row['status'], pc.FAIL)
        self.assertIn('11:00', row['detail'])

    def test_failed_run_and_profile_mismatch(self):
        h = [x for x in self.fx.history if x['kind'] == 'cadence'][3]
        h['result'], h['rc'] = 'failed', 1
        self.fx.save_history()
        h2 = [x for x in self.fx.history if x['profile'] == 'fast' and x['result'] == 'ok'][0]
        self.fx.write(h2['log'], run_log(h2['start'], 'fast', analyzed=80))   # over 30 + the gainer cut 40
        ch = self.fx.check()
        self.assertTrue(any(r['status'] == pc.ERROR for r in by(ch, 'run failed')))
        self.assertEqual(by(ch, 'profile options')[0]['status'], pc.FAIL)

    def test_log_errors_traceback_and_token(self):
        h = [x for x in self.fx.history if x['result'] == 'ok'][5]
        extra = ("WARNING - Finviz Elite token not set (FINVIZ_AUTH_TOKEN): the free Finviz screener scrape\n"
                 "Traceback (most recent call last):\n  File x\nValueError: boom\n"
                 "WARNING - Upload attempt 1: the ssh connection failed\n"
                 "2026-10-23 10:00:00 WARNING [yfinance] 429 Too Many Requests\n")
        self.fx.write(h['log'], run_log(h['start'], h['profile'], extra=extra))
        ch = self.fx.check()
        self.assertEqual(by(ch, 'Finviz Elite token')[0]['status'], pc.ERROR)
        self.assertEqual(by(ch, 'traceback')[0]['status'], pc.ERROR)
        self.assertEqual(by(ch, 'website upload')[0]['status'], pc.NOIMPACT)
        self.assertEqual(by(ch, 'rate limits')[0]['status'], pc.WARN)

    def test_wrong_gainers_phase(self):
        h = [x for x in self.fx.history if x['result'] == 'ok' and x['kind'] == 'close'][0]
        self.fx.write(h['log'], run_log(h['start'], h['profile'], phase='regular'))
        ch = self.fx.check()
        self.assertEqual(by(ch, 'gainers session phase')[0]['status'], pc.FAIL)

    def test_missing_cron_jobs_and_archive(self):
        for p in glob.glob(os.path.join(self.fx.logs, 'osa_archive_*')) + \
                glob.glob(os.path.join(self.fx.logs, 'osa_log_purge_*')):
            os.unlink(p)
        h = [x for x in self.fx.history if x['result'] == 'ok'][2]
        for p in glob.glob(os.path.join(self.fx.archive, '**', f"*_{stamp(h['start'] + 1)}.csv"), recursive=True):
            os.unlink(p)
        ch = self.fx.check()
        self.assertEqual(by(ch, 'archive')[0]['status'], pc.FAIL)
        self.assertEqual(by(ch, 'log purge')[0]['status'], pc.FAIL)
        self.assertEqual(by(ch, 'run archived')[0]['status'], pc.ERROR)

    def test_job_errors(self):
        p = glob.glob(os.path.join(self.fx.logs, 'osa_log_rotate_*'))[0]
        self.fx.write(p, "ERROR - could not gzip x.log\nFinished at 01:10:05: 3 rotated, 1 error(s), 0 warning(s)\n")
        ch = self.fx.check()
        self.assertEqual(by(ch, 'log rotate')[0]['status'], pc.ERROR)

    def test_not_due_yet_in_the_morning(self):
        ch = self.fx.check(now='08:00')
        self.assertEqual(by(ch, 'open run')[0]['status'], pc.INFO)
        self.assertEqual(by(ch, 'archive')[0]['status'], pc.INFO)

    def test_crontab_with_old_sip_lines(self):
        cron = CRONTAB[2:] + ['0,30 4-6 * * mon-fri . ~/.finviz_auth; ~/git/osa_public/automate/run_osa_sip_model.sh']
        os.environ['OSA_SIP_MANAGER_DIR'] = self.fx.mdir
        ch = self.fx.check(crontab=cron, today=True, now='23:00')
        self.assertEqual(by(ch, 'manager process check line')[0]['status'], pc.FAIL)
        self.assertEqual(by(ch, 'old SIP cron lines')[0]['status'], pc.FAIL)
        self.assertEqual(by(ch, 'manager process')[0]['status'], pc.FAIL)   # no manager in the fixture

    def test_trader_manager_rows(self):
        root = os.path.join(os.path.dirname(self.fx.mdir), 'osa_sip_trader_manager', 'paper')
        os.makedirs(root)
        t = m.at_time(self.fx.day, '15:55')
        with open(os.path.join(root, 'history.jsonl'), 'w') as f:
            for kind, start, rc in (('cycle', t - 300, 0), ('fast', t - 200, 0), ('flatten', t, 0),
                                    ('fast', t - 100, 1)):
                f.write(json.dumps({'kind': kind, 'start': start, 'end': start + 5, 'duration': 5, 'rc': rc,
                                    'result': 'ok' if rc == 0 else 'exit 1', 'summary': 'x'}) + '\n')
        cron = CRONTAB + ['* * * * * ~/git/osa_public/automate/osa_trader_manager.sh --mode paper ensure']
        ch = self.fx.check(crontab=cron, today=True, now='23:00')
        self.assertEqual(by(ch, 'trader manager (paper)')[0]['status'], pc.WARN)      # not running, after hours
        self.assertEqual(by(ch, 'trader manager (paper) 15:55 flatten')[0]['status'], pc.PASS)
        self.assertEqual(by(ch, 'trader manager (paper) 19:50 flatten')[0]['status'], pc.FAIL)
        self.assertEqual(by(ch, 'trader manager (paper) commands')[0]['status'], pc.WARN)
        self.assertFalse(by(self.fx.check(today=True), 'trader manager (paper)'))     # no ensure line: no rows

    def test_hold_manager_rows(self):
        # DEV's hold manager (12/04/2026): its cores list $OSA_DEV_DATA/etc/osa_hold_manager/<model>.json and its state
        # $OSA_DEV_DATA/var/osa_hold_manager/<model>; the main root's (production's) state is not read
        dev = os.path.join(self.fx.tmp, 'dev')
        root = os.path.join(dev, 'var', 'osa_hold_manager', 'tam')
        os.makedirs(root)
        os.makedirs(os.path.join(dev, 'etc', 'osa_hold_manager'))
        with open(os.path.join(dev, 'etc', 'osa_hold_manager', 'tam.json'), 'w') as f:
            json.dump({'trader_mode': 'virtual', 'cores': ['main', 'dev1']}, f)
        decoy = os.path.join(os.path.dirname(self.fx.mdir), 'osa_hold_manager', 'tam')
        os.makedirs(decoy)
        with open(os.path.join(decoy, 'history.jsonl'), 'w') as f:      # production's: never counted here
            t = m.at_time(self.fx.day, '20:30')
            f.write(json.dumps({'day': self.fx.day.isoformat(), 'kind': 'full', 'at': '20:30', 'core': 'main',
                                'start': t, 'end': t + 5, 'duration': 5.0, 'rc': 0, 'result': 'ok'}) + '\n')
        saved = os.environ.get('OSA_DEV_DATA')
        os.environ['OSA_DEV_DATA'] = dev
        try:
            with open(os.path.join(root, 'history.jsonl'), 'w') as f:
                for kind, at, core, hhmm, result in (('full', '03:00', 'main', '03:00', 'ok'),
                                                     ('full', '03:00', 'dev1', '03:20', 'exit 1'),
                                                     ('follow', '10:35', 'main', '10:35', 'ok'),
                                                     ('cycle', '09:40', 'main', '09:40', 'ok'),
                                                     ('stops', '09:35', 'main', '09:35', 'busy'),
                                                     ('upload', 'after a pass', 'main', '09:41', 'ok'),
                                                     ('agent:pick_review', 'after a run', 'dev1', '03:25', 'exit 2')):
                    t = m.at_time(self.fx.day, hhmm)
                    f.write(json.dumps({'day': self.fx.day.isoformat(), 'kind': kind, 'at': at, 'core': core,
                                        'start': t, 'end': t + 5, 'duration': 5.0, 'rc': 0, 'result': result,
                                        'summary': ''}) + '\n')
            cron = CRONTAB + ['* * * * * ~/git/osa_public/automate/osa_hold_manager.sh --model tam ensure']
            ch = self.fx.check(crontab=cron, today=True, now='11:10')
        finally:
            if saved is None:
                os.environ.pop('OSA_DEV_DATA')
            else:
                os.environ['OSA_DEV_DATA'] = saved
        self.assertEqual(by(ch, 'TAM hold manager')[0]['status'], pc.FAIL)       # not running, in the day
        self.assertEqual(by(ch, 'TAM full run 03:00')[0]['status'], pc.PASS)
        self.assertEqual(by(ch, 'TAM full run 03:00 (dev1)')[0]['status'], pc.FAIL)
        self.assertEqual(by(ch, 'TAM full run 20:30')[0]['status'], pc.INFO)
        self.assertEqual(by(ch, 'TAM follow runs')[0]['detail'], '1 of 2 due ran')
        self.assertEqual(by(ch, 'TAM hold trader cycles')[0]['status'], pc.WARN)
        self.assertEqual(by(ch, 'TAM stop watch')[0]['status'], pc.PASS)
        self.assertEqual(by(ch, 'TAM agent points')[0]['status'], pc.WARN)
        self.assertEqual(by(ch, 'TAM website uploads')[0]['status'], pc.PASS)
        self.assertFalse(by(self.fx.check(today=True), 'TAM hold manager'))        # no ensure line: no rows

    def test_weekend(self):
        fx = Fixture(day=datetime.date(2026, 10, 24))
        try:
            fx.history = []
            fx.save_history()
            ch = fx.check()
            self.assertEqual(by(ch, 'trading day')[0]['status'], pc.INFO)
            self.assertFalse(by(ch, 'validate'))
        finally:
            fx.cleanup()

    def test_rotated_gzipped_logs_are_read(self):
        fx = Fixture(logs_gz=True)
        try:
            ch = fx.check()
            self.assertEqual(by(ch, 'run logs found')[0]['status'], pc.PASS)
            self.assertEqual(by(ch, 'profile options')[0]['status'], pc.PASS)
        finally:
            fx.cleanup()


class OutputTests(unittest.TestCase):

    def test_main_writes_csv_txt_index(self):
        fx = Fixture()
        out = os.path.join(fx.tmp, 'out')
        cron = os.path.join(fx.tmp, 'crontab')
        with open(cron, 'w') as f:
            f.write('\n'.join(CRONTAB) + '\n')
        env = dict(os.environ)
        try:
            os.environ.update(OSA_DATA=fx.data, OSAlogs=fx.logs, OSA_SIP_MANAGER_DIR=fx.mdir, OSA_PUBLIC_REPO=fx.repo)
            rc = pc.main(['--date', '2026-10-23', '--now', '2026-10-24 02:00', '--out', out, '--quiet',
                          '--no-png', '--crontab', cron])
            self.assertEqual(rc, 0)
            with open(os.path.join(out, 'sip_process_check_20261023.csv')) as f:
                head = f.readline().strip()
            self.assertEqual(head, 'date,time,category,check,status,detail')
            self.assertTrue(os.path.exists(os.path.join(out, 'sip_process_runs_20261023.csv')))
            self.assertTrue(os.path.exists(os.path.join(out, 'sip_process_check_20261023.txt')))
            with open(os.path.join(out, 'sip_process_check_index.json')) as f:
                index = json.load(f)
            self.assertEqual(index['days'][0]['date'], '2026-10-23')
        finally:
            os.environ.clear()
            os.environ.update(env)
            fx.cleanup()


if __name__ == '__main__':
    unittest.main()


class NewsLearnRowsTest(unittest.TestCase):
    """proc_check rows of the nightly news learning (automate/osa_news_learn.sh, cron 04:30 Tue-Sat)."""

    def checker(self, tmp, day, hhmm):
        var, data = os.path.join(tmp, 'var'), os.path.join(tmp, 'data')
        mdir = os.path.join(var, 'osa_sip_manager')
        os.makedirs(mdir, exist_ok=True)
        now = datetime.datetime.combine(day, datetime.time(*hhmm)).timestamp()
        cron = ['30 4 * * tue,wed,thu,fri,sat  true; /x/automate/osa_news_learn.sh &> /x/osa_news_learn_cron.log']
        return pc.Checker(day, now, data, os.path.join(tmp, 'logs'), mdir, tmp, m.load_config(None), cron, 30, True), var, data

    def rows(self, c):
        c.check_news_learn()
        return {r['check']: r['status'] for r in c.rows}

    def test_missing_run_fails_after_six_and_output_is_checked(self):
        import tempfile
        tmp = tempfile.mkdtemp()
        tue = datetime.date(2026, 11, 3)
        c, var, data = self.checker(tmp, tue, (5, 0))
        self.assertEqual(self.rows(c)['news learning'], pc.INFO)          # before 06:00: not yet due
        c, var, data = self.checker(tmp, tue, (7, 0))
        got = self.rows(c)
        self.assertEqual((got['news learning'], got['news learning output']), (pc.FAIL, pc.WARN))
        with open(os.path.join(var, 'osa_news_learn_last.txt'), 'w') as h:
            h.write(str(datetime.datetime(2026, 11, 3, 4, 33).timestamp()))
        for path in (os.path.join(data, 'learn', 'priors', 'priors.json'), os.path.join(var, 'osa_learn', 'commit.bin')):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            open(path, 'w').close()
        c, var, data = self.checker(tmp, tue, (7, 0))
        got = self.rows(c)
        self.assertEqual((got['news learning'], got['news learning output']), (pc.PASS, pc.PASS))

    def test_no_cron_line_no_rows(self):
        import tempfile
        c, _, _ = self.checker(tempfile.mkdtemp(), datetime.date(2026, 11, 3), (7, 0))
        c.crontab = ['# 30 4 * * tue  osa_news_learn.sh']
        self.assertEqual(self.rows(c), {})


class NewsIngestRowsTest(unittest.TestCase):
    """proc_check rows of the realtime object database writer (cpp/bin/osa_ingest) and the news gate table."""

    def test_news_db_rows(self):
        """The news object database writer (osa_news_db --follow, shadow): running / commits / --check of yesterday."""
        import stat
        import tempfile
        tmp = tempfile.mkdtemp()
        var, data = os.path.join(tmp, 'var'), os.path.join(tmp, 'data')
        day = datetime.date(2026, 11, 2)                         # a Monday
        now = datetime.datetime(2026, 11, 2, 11, 0).timestamp()
        mdir = os.path.join(var, 'osa_sip_manager')
        os.makedirs(mdir)
        cfg = m.load_config(None)
        c = pc.Checker(day, now, data, os.path.join(tmp, 'logs'), mdir, tmp, cfg, [], 30, True)
        c.check_news_db({'news_db': {'enabled': False}})
        self.assertEqual([(r['check'], r['status']) for r in c.rows], [('news object database', pc.INFO)])
        c.rows = []
        c.check_news_db({'news_db': {'running': True, 'pid': 9, 'phase': 'follow', 'last_commit': now - 60}})
        rows = {r['check']: r['status'] for r in c.rows}
        self.assertEqual((rows['news object database writer'], rows['news object database commits']), (pc.PASS, pc.PASS))
        self.assertNotIn('news object database check', rows)     # no binary here: no check row
        c.rows = []
        c.check_news_db({'news_db': {'running': True, 'pid': 9, 'phase': 'follow', 'last_commit': now - 3600,
                                     'hangs': 1}})
        rows = {r['check']: r['status'] for r in c.rows}
        self.assertEqual((rows['news object database writer'], rows['news object database commits']), (pc.WARN, pc.WARN))
        c.rows = []                                         # 11/13 vet: an exit 4 (20 failed passes in a row): FAIL
        c.check_news_db({'news_db': {'running': False, 'last_exit': 4, 'last_exit_time': now - 30}})
        row = {r['check']: r for r in c.rows}['news object database writer']
        self.assertEqual(row['status'], pc.FAIL)
        self.assertIn('exited 4', row['detail'])
        c.rows = []
        c.check_news_db({'news_db': {'running': False, 'last_exit': 1}})
        self.assertEqual({r['check']: r['status'] for r in c.rows}['news object database writer'], pc.WARN)
        c.rows = []
        c.check_news_db({'news_db': {'running': True, 'pid': 9, 'phase': 'first pass'}})
        self.assertEqual({r['check']: r['status'] for r in c.rows}['news object database commits'], pc.INFO)
        os.makedirs(os.path.join(tmp, 'cpp', 'bin'))
        fake = os.path.join(tmp, 'cpp', 'bin', 'osa_news_db')
        for rc, text, want in ((0, 'osa_news_db: 2026-11-01: sound (9 objects)', pc.PASS),
                               (1, 'osa_news_db: 2026-11-01: sequence 4 used twice', pc.FAIL),
                               (2, 'osa_news_db: no database for 2026-11-01', pc.INFO)):
            with open(fake, 'w') as h:
                h.write(f"#!/bin/sh\n[ \"$1 $2\" = \"--check 2026-11-01\" ] || exit 7\necho '{text}'\nexit {rc}\n")
            os.chmod(fake, stat.S_IRWXU)
            c.rows = []
            c.check_news_db({'news_db': {'running': False, 'last_exit': 1}})
            rows = {r['check']: (r['status'], r['detail']) for r in c.rows}
            self.assertEqual(rows['news object database writer'][0], pc.WARN)
            self.assertEqual(rows['news object database check'][0], want, rows)
        c.rows = []
        c.check_news_db({})                                      # the manager does not run it: no rows
        self.assertEqual(c.rows, [])

    def test_rows(self):
        import struct
        import tempfile
        tmp = tempfile.mkdtemp()
        var, data = os.path.join(tmp, 'var'), os.path.join(tmp, 'data')
        day = datetime.date(2026, 11, 2)                         # a Monday
        now = datetime.datetime(2026, 11, 2, 11, 0).timestamp()
        mdir = os.path.join(var, 'osa_sip_manager')
        os.makedirs(mdir)
        cfg = m.load_config(None)
        c = pc.Checker(day, now, data, os.path.join(tmp, 'logs'), mdir, tmp, cfg, [], 30, True)
        rt = os.path.join(var, 'osa_monitor', 'realtime')
        os.makedirs(os.path.join(rt, day.isoformat()))
        os.makedirs(os.path.join(rt, '2026-10-20'))
        store = os.path.join(data, 'news', 'store', day.isoformat())
        os.makedirs(store)
        with open(os.path.join(store, 'news.jsonl'), 'w') as h:
            h.write('{"id": "1"}\n' * 100)
        with open(os.path.join(rt, day.isoformat(), 'commit.bin'), 'wb') as h:
            h.write(struct.pack('<IIQQQqq', 0x4D43534F, 1, 4, 100, 100, 0, int((now - 2) * 1e6)).ljust(4096, b'\0'))
        with open(os.path.join(rt, 'news_gate.bin'), 'wb') as h:
            h.write(struct.pack('<IIQqIIiI', 0x474E534F, 1, 2, int((now - 1) * 1e6), 16384, 256, 1, 57).ljust(64, b'\0'))
        c.check_news_ingest({'ingest': {'running': True, 'pid': 5, 'restarts': 0}})
        rows = {r['check']: (r['status'], r['detail']) for r in c.rows}
        self.assertEqual(rows['object database writer'][0], pc.PASS)
        self.assertEqual(rows['object database'][0], pc.PASS)
        self.assertIn('100 records', rows['object database'][1])
        self.assertEqual(rows['news gate table'][0], pc.PASS)
        self.assertIn('57 tickers', rows['news gate table'][1])
        self.assertEqual(rows['object database archive'][0], pc.WARN)
        c.rows = []
        with open(os.path.join(store, 'news.jsonl'), 'a') as h:
            h.write('{"id": "2"}\n' * 30)                        # 30 lines the writer has not got to
        c.check_news_ingest({'ingest': {'running': True, 'pid': 5}})
        self.assertIn('30 behind', {r['check']: r['detail'] for r in c.rows}['object database'])
        c.rows = []
        c.now = now + 300                                        # no beat for 5 minutes
        c.check_news_ingest({'ingest': {'running': True, 'pid': 5}})
        st = {r['check']: r['status'] for r in c.rows}
        self.assertEqual((st['object database'], st['news gate table']), (pc.FAIL, pc.WARN))
        c.rows = []
        c.check_news_ingest({'ingest': {'running': False, 'last_exit': 1}})
        self.assertEqual([(r['check'], r['status']) for r in c.rows], [('object database writer', pc.FAIL)])
        c.rows = []
        c.check_news_ingest({})                                  # the manager does not run it: no rows
        self.assertEqual(c.rows, [])
