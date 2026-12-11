# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The C++ news manager (cpp/bin/osa_news_manager, cpp/osa_managers/news_manager.cpp) against the Python one:

  - schedule parity: the C++ calendar (fast window, night session, intervals, backoff) == manager.py's over whole
    simulated days around 04:00 / 09:30 / 16:00 / 20:00, weekends, a holiday and its eve
  - the real daemon on recorded answers (OSA_NEWS_FAKE_HTTP): the store lines, by_symbol, the hot list (the Python
    hot list worker), watch.json, state.json / history.jsonl keys, equal to the Python manager fed the same answers
  - the content check: no news stored for the quiet time, or the healthy APIs' polls failing, logs NEWS CONTENT
    PROBLEM and sends one alert (osa_prod has no Python fallback since 218beba); in shadow it only logs
  - osa_ingest's command line (ingest_ship_log): osa_prod's own build, run on a scratch data folder
  - the shadow's refusals (the live data folder, uploads on)

Skipped when cpp/bin/osa_news_manager is not built. Per-layer parity: test_manager_cpp_items.py / _apis.py / _stream.py.
"""

import concurrent.futures
import datetime
import email.utils
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # fakes.py, also when run as tests.<name> from python/osa_news
from fakes import HERE

REPO = os.path.abspath(os.path.join(HERE, '..', '..', '..'))
# no test here sends a real alert: the Python and C++ managers' mail / text / push senders are stubbed (Env
# records the C++ manager's in its own folder)
os.environ['OSA_ALERT_MAIL_CMD'] = os.environ['OSA_ALERT_PUSH_CMD'] = '/bin/true'
BIN = os.path.join(os.environ.get('OSA_PROD_REPO') or os.path.expanduser('~/git/osa_prod'), 'cpp', 'bin', 'osa_news_manager')
sys.path.insert(0, os.path.join(REPO, 'python', 'osa_sip'))

from osa_news import manager as M  # noqa: E402
from osa_sip import manager as sipm  # noqa: E402

BUILT = os.path.exists(BIN) and os.access(BIN, os.X_OK)
SKIP = unittest.skipUnless(BUILT, 'osa_prod not built (osa_news_manager)')


def wait_for(fn, timeout=60, step=0.25):
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(step)
    return None


def read_json(path, default=None):
    try:
        with open(path) as h:
            return json.load(h)
    except (OSError, ValueError):
        return default


def rss(items):
    """An RSS 2.0 feed: items = [(title, minutes ago, description)]."""
    now = time.time()
    out = ['<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>wire</title>']
    for i, (title, ago, desc) in enumerate(items):
        pub = email.utils.formatdate(now - ago * 60, usegmt=True)
        out.append(f'<item><title>{title}</title><link>https://example.com/{i}</link>'
                   f'<description>{desc}</description><pubDate>{pub}</pubDate></item>')
    out.append('</channel></rss>')
    return ''.join(out).encode()


# ----------------------------------------------------------------------------------------------------------------
@SKIP
class ScheduleParity(unittest.TestCase):
    def test_days(self):
        from osa_sip import manager_replay as rp
        with tempfile.TemporaryDirectory() as tmp:
            days = [datetime.date(2026, 11, d) for d in (6, 7, 8, 9, 10, 25, 26, 27, 29, 30)] + \
                   [datetime.date(2026, 3, 8), datetime.date(2026, 3, 9)]
            r = rp.news_grid(tmp, days=days)
            self.assertTrue(r['equal'], rp.summary([r]))
            print(f"\nschedule parity: {len(days)} days x 1440 minutes = {len(days) * 1440} times, "
                  f"5 APIs: {'EQUAL' if r['equal'] else 'DIFFERENT'}")

    def test_boundaries(self):
        """The exact seconds around 04:00, 09:30, 16:00, 20:00 on a weekday, a Friday night and a Sunday night."""
        from osa_sip import manager_replay as rp
        with tempfile.TemporaryDirectory() as tmp:
            data = os.path.join(tmp, 'data')
            var = os.path.join(data, 'var')
            os.makedirs(os.path.join(var, 'osa_sip_manager'))
            os.makedirs(os.path.join(data, 'trading'))
            with open(os.path.join(var, 'osa_sip_manager', 'config.json'), 'w') as f:
                json.dump({'holidays': ['2026-11-26']}, f)
            with open(os.path.join(data, 'trading', 'trade_settings_paper.json'), 'w') as f:
                json.dump({'news_overnight': True}, f)
            cfg = os.path.join(tmp, 'c.json')
            with open(cfg, 'w') as f:
                json.dump({}, f)
            times = []
            for day in (datetime.date(2026, 11, 9), datetime.date(2026, 11, 13), datetime.date(2026, 11, 15),
                        datetime.date(2026, 11, 25)):
                for hm in ('03:59', '04:00', '09:29', '09:30', '15:59', '16:00', '19:59', '20:00', '23:59', '00:00'):
                    base = rp._at(day, hm + ':00') if hasattr(rp, '_at') else None
                    for d in (-1.0, -0.001, 0.0, 0.001, 59.999):
                        times.append(base + d)
            apis = {n: {'poll_sec': a.DEFAULTS.get('poll_sec', 300), 'slow_poll_sec': a.DEFAULTS.get('slow_poll_sec', 3600)}
                    for n, a in ((n, __import__('osa_news.apis', fromlist=['api_class']).api_class(n))
                                 for n in M.stack.NEWS_API_NAMES)}
            env = {'OSA_DATA': data, 'OSAvar': var, 'TZ': 'America/New_York'}
            res = subprocess.run([BIN, 'news-grid'], input=json.dumps(
                {'config': cfg, 'var': var, 'data': data, 'times': times, 'apis': apis, 'env': env}),
                stdout=subprocess.PIPE, universal_newlines=True, env=dict(os.environ, **env), timeout=120)
            cpp = json.loads(res.stdout)
            old = {k: os.environ.get(k) for k in env}
            os.environ.update(env)
            try:
                config = M.load_config(cfg)
                diffs = 0
                for row in cpp:
                    ts = row['t']
                    fast = M.poll_fast(config, ts, data)
                    py = {'trading_day': M.trading_day(config, ts), 'fast_window': M.in_fast_window(config, ts),
                          'night': M.in_night(config, ts), 'poll_fast': fast}
                    for k, v in py.items():
                        if row[k] != v:
                            diffs += 1
                    for name, s in apis.items():
                        class A:
                            NAME, settings = name, s
                        iv = M.interval(A, fast, config)
                        back = [min(iv * (2 ** f), max(config['error_backoff_max_sec'], iv)) for f in (1, 4)]
                        if row['interval'][name] != [iv] + back:
                            diffs += 1
            finally:
                for k, v in old.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v
            print(f"\nboundary parity: {len(cpp)} times x {len(apis)} APIs, {diffs} differences")
            self.assertEqual(diffs, 0)


# ----------------------------------------------------------------------------------------------------------------
class Env:
    """A scratch OSA data folder, config and fake HTTP routes for the daemon."""

    def __init__(self, config=None, api_settings=None):
        self.tmp = tempfile.mkdtemp(prefix='news_cpp_test_')
        self.data = os.path.join(self.tmp, 'data')
        self.var = os.path.join(self.data, 'var')
        self.logs = os.path.join(self.data, 'logs')
        self.etc = os.path.join(self.data, 'etc')
        self.dir = os.path.join(self.var, 'osa_news_manager')
        for d in (self.var, self.logs, self.etc, self.dir, os.path.join(self.data, 'news')):
            os.makedirs(d, exist_ok=True)
        cfg = {'apis': ['wires', 'nasdaq_halts'], 'fast_days': [0, 1, 2, 3, 4, 5, 6], 'fast_from': '00:00',
               'fast_to': '23:59', 'gate': '', 'ingest': False, 'news_db_enabled': False, 'stream_alpaca': False,
               'check': False, 'runner_detector': False, 'wake_trader': False, 'wake_sip': False,
               'queue_enabled': False, 'watch_refresh_sec': 2, 'watch_write_sec': 2}
        cfg.update(config or {})
        self.config = os.path.join(self.dir, 'config.json')
        with open(self.config, 'w') as f:
            json.dump(cfg, f)
        for name, s in (api_settings or {'wires': {'poll_sec': 3, 'feeds': {'PR Newswire': 'https://wire.test/prn.rss'}},
                                         'nasdaq_halts': {'poll_sec': 3}}).items():
            p = os.path.join(self.data, 'news', name, 'api_settings.json')
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, 'w') as f:
                json.dump(s, f)
        self.routes_file = os.path.join(self.tmp, 'routes.json')
        self.procs = []
        # the C++ manager's trouble alerts (mgr_core alert_trouble: mail, text and phone push) go to a stub that
        # records them: never the real senders (their default is osa_prod's automate/osa_alert_*.sh)
        self.alerts = os.path.join(self.tmp, 'alerts.txt')
        self.alert_cmd = os.path.join(self.tmp, 'alert_stub.sh')
        with open(self.alert_cmd, 'w') as f:
            f.write('#!/bin/bash\n{ printf "%%s|" "$(basename "$0")" "$@"; printf "|"; tr "\\n" " "; echo; } >> %s\n' % self.alerts)
        os.chmod(self.alert_cmd, 0o755)

    def routes(self, routes):
        """routes: [(url substring, bytes | None = HTTP 503)]"""
        out = []
        for i, (part, body) in enumerate(routes):
            if body is None:
                out.append([part, None])
                continue
            p = os.path.join(self.tmp, f'route_{i}_{time.time_ns()}.body')
            with open(p, 'wb') as f:
                f.write(body)
            out.append([part, p])
        with open(self.routes_file + '.tmp', 'w') as f:
            json.dump({'routes': out}, f)
        os.replace(self.routes_file + '.tmp', self.routes_file)

    def env(self, **extra):
        e = dict(os.environ)
        for k in ('OSA_MANAGER_FALLBACK_FILE', 'OSA_MANAGER_FALLBACK_CMD', 'OSA_CORE', 'OSA_CORE_MAIN_DATA', 'OSA_REPO'):
            e.pop(k, None)
        e.update({'OSA_DATA': self.data, 'OSAdata': self.data, 'OSAvar': self.var, 'OSAlogs': self.logs,
                  'OSAetc': self.etc, 'OSA_NEWS_MANAGER_DIR': self.dir, 'OSA_NEWS_FAKE_HTTP': self.routes_file,
                  'OSA_PUBLIC_REPO': REPO, 'TZ': 'America/New_York', 'OSA_UPLOAD': '0',
                  'OSA_ALERT_MAIL_CMD': self.alert_cmd, 'OSA_ALERT_PUSH_CMD': self.alert_cmd})
        e.update(extra)
        return e

    def start(self, *args, **extra):
        # the manager's output goes to a file (foreground.out), never to a pipe nobody reads: a full pipe would block
        # a foreground manager in its log writes (it could then not answer a stop)
        with open(os.path.join(self.tmp, 'foreground.out'), 'ab') as out:
            p = subprocess.Popen([BIN, *args], env=self.env(**extra), stdout=out, stderr=subprocess.STDOUT,
                                 start_new_session=True)
        self.procs.append(p)
        return p

    def history(self):
        return sipm.read_history(os.path.join(self.dir, 'history.jsonl'), 5000)

    def log(self):
        try:
            with open(os.path.join(self.logs, 'osa_news_manager.log')) as f:
                return f.read()
        except OSError:
            return ''

    def stop(self):
        subprocess.run([BIN, 'stop', '--wait', '30'], env=self.env(), stdout=subprocess.PIPE, timeout=120)
        for p in self.procs:
            try:
                p.wait(20)
            except subprocess.TimeoutExpired:
                os.killpg(p.pid, signal.SIGKILL)

    def close(self):
        self.stop()
        for pid in (sipm.lock_pid(os.path.join(self.dir, 'manager.lock')),
                    sipm.lock_pid(os.path.join(self.dir, 'supervisor.lock'))):
            if pid:
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass
        shutil.rmtree(self.tmp, ignore_errors=True)


def day_lines(data, root=None):
    """{line without 'fetched'} of every store day file (sets: the poll order may differ); root: the store folder
    when it is not under data (the Python side's standalone dev copy)."""
    out = set()
    root = root or os.path.join(data, 'db', 'news', 'store')
    if not os.path.isdir(root):
        root = os.path.join(data, 'news', 'store')
    for day in sorted(os.listdir(root)) if os.path.isdir(root) else []:
        p = os.path.join(root, day, 'news.jsonl')
        if os.path.exists(p):
            with open(p, encoding='utf-8') as f:
                for line in f:
                    d = json.loads(line)
                    d.pop('fetched', None)
                    out.add(json.dumps(d, ensure_ascii=False))
    return out


WIRE = [('Acme Robotics (NASDAQ: ACMR) agrees to be acquired by BigCo for $12.00 per share in cash', 2,
         'Acme Robotics Inc (NASDAQ: ACMR) today announced a definitive agreement'),
        ('Xandar Imaging (NYSE: XDI) announces proposed public offering of common stock', 3,
         'Xandar Imaging (NYSE: XDI) priced an offering'),
        ('Old news (NASDAQ: OLDN) reports results', 600, 'Old news')]


def halts_feed():
    with open(os.path.join(HERE, 'fixtures', 'halts.xml'), 'rb') as f:
        return f.read()


@SKIP
class DaemonParity(unittest.TestCase):
    def test_store_hot_state_equal_python(self):
        feed, halts = rss(WIRE), halts_feed()
        env = Env()
        try:
            env.routes([('wire.test/prn.rss', feed), ('nasdaqtrader.com', halts)])
            p = env.start('start', '--foreground')
            ok = wait_for(lambda: {h['api'] for h in env.history() if h.get('result') == 'ok'} >= {'wires', 'nasdaq_halts'},
                          timeout=60)
            hot_ok = wait_for(lambda: read_json(os.path.join(env.data, 'news', 'hot', 'hot_list.json')), timeout=20)
            time.sleep(3)
            cpp_state = read_json(os.path.join(env.dir, 'state.json'), {})
            cpp_watch = read_json(os.path.join(env.data, 'news', 'watch.json'), {})
            cpp_lines = day_lines(env.data)
            cpp_hot = read_json(os.path.join(env.data, 'news', 'hot', 'hot_list.json'), {})
            cpp_hist = env.history()
            env.stop()
            self.assertTrue(ok, env.log()[-3000:])
            self.assertTrue(hot_ok, env.log()[-3000:])
            self.assertEqual(p.returncode, 0, env.log()[-2000:])
        finally:
            env.close()

        # the Python manager on the same answers
        py = Env()
        try:
            from fakes import FakeHttp
            from osa_news import apis
            from osa_news.secrets import Secrets
            # osa_public's Python reads production's databases read only (python/osa_devdb.py): this scratch
            # data root is its main root here, so its flags/dev_databases names news standalone and the Python
            # manager writes its own copy under OSA_DEV_DATA (the way the rule means a test database to be made)
            dev = os.path.join(py.tmp, 'dev_data')
            os.makedirs(os.path.join(py.data, 'flags'), exist_ok=True)
            with open(os.path.join(py.data, 'flags', 'dev_databases'), 'w') as f:
                f.write('readonly\n# the parity test\'s own news store\nstandalone news\n')
            names = ('OSA_DATA', 'OSAdata', 'OSAvar', 'OSAlogs', 'OSAetc', 'OSA_NEWS_MANAGER_DIR', 'OSA_DEV_DATA',
                     'OSA_CORE_MAIN_DATA', 'OSA_FLAGS_DIR')
            old = {k: os.environ.get(k) for k in names}
            for k in ('OSA_CORE_MAIN_DATA', 'OSA_FLAGS_DIR'):
                os.environ.pop(k, None)
            os.environ.update({'OSA_DATA': py.data, 'OSAdata': py.data, 'OSAvar': py.var, 'OSAlogs': py.logs,
                               'OSAetc': py.etc, 'OSA_NEWS_MANAGER_DIR': py.dir, 'OSA_DEV_DATA': dev})
            try:
                from osa_news import paths as news_paths
                py_store = news_paths.store_root(py.data)
                self.assertTrue(py_store.startswith(dev + os.sep), py_store)   # the standalone copy, not py.data/db
                def factory(name):
                    a = apis.get(name, data=py.data, secrets=Secrets(env={}, path=''))
                    a._http = FakeHttp([('wire.test/prn.rss', feed), ('nasdaqtrader.com', halts)])
                    return a
                files = sipm.Files(py.dir)
                mgr = M.NewsManager(files, py.config, data=py.data, api_factory=factory,
                                    executor=concurrent.futures.ThreadPoolExecutor(2))
                for _ in range(4):
                    mgr.tick(time.time())
                    time.sleep(0.5)
                wait_for(lambda: not mgr.running and not mgr.checking, timeout=30)
                mgr.tick(time.time())
                mgr.write_watch(time.time())
                py_state = read_json(files.state, {})
                py_lines = day_lines(py.data, py_store)
                py_hot = read_json(os.path.join(py.data, 'news', 'hot', 'hot_list.json'), {})
                py_watch = read_json(os.path.join(py.data, 'news', 'watch.json'), {})
                py_hist = sipm.read_history(files.history, 5000)
            finally:
                for k, v in old.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v
        finally:
            py.close()

        self.assertTrue(py_lines)
        self.assertEqual(cpp_lines, py_lines)
        strip = ('seen', 'rated', 'checked')
        norm = lambda doc: sorted(json.dumps({k: v for k, v in e.items() if k not in strip}, sort_keys=True)
                                  for e in doc.get('items') or [])
        self.assertTrue(py_hot.get('items'))
        self.assertEqual(norm(cpp_hot), norm(py_hot))
        self.assertEqual(sorted(cpp_watch['symbols']), sorted(py_watch['symbols']))
        self.assertEqual({k: (v['tier'], v['sources']) for k, v in cpp_watch['symbols'].items()},
                         {k: (v['tier'], v['sources']) for k, v in py_watch['symbols'].items()})
        # the C++ manager (as osa_prod's) keeps the content check under its 'cpp' record; the Python one at the top
        self.assertLessEqual(set(py_state) - {'pid', 'content'}, set(cpp_state))
        if 'content' in py_state:
            self.assertIn('content', cpp_state.get('cpp') or {})
        for name in ('wires', 'nasdaq_halts'):
            self.assertEqual(set(py_state['apis'][name]), set(cpp_state['apis'][name]), name)
        ok_keys = lambda hist: {tuple(sorted(h)) for h in hist if h.get('result') == 'ok'}
        self.assertEqual(ok_keys(cpp_hist), ok_keys(py_hist))
        first = lambda hist, api: next(h for h in hist if h['api'] == api and h.get('result') == 'ok')
        for name in ('wires', 'nasdaq_halts'):
            c, p_ = first(cpp_hist, name), first(py_hist, name)
            self.assertEqual((c['items'], c['new'], c['merged'], c['requests'], c['errors']),
                             (p_['items'], p_['new'], p_['merged'], p_['requests'], p_['errors']), name)
        print(f"\ndaemon parity: {len(py_lines)} store lines, {len(py_hot['items'])} hot entries, "
              f"{len(py_watch['symbols'])} watched symbols equal")

    def test_status_and_commands(self):
        env = Env()
        try:
            env.routes([('wire.test/prn.rss', rss(WIRE)), ('nasdaqtrader.com', halts_feed())])
            r = subprocess.run([BIN, 'ensure'], env=env.env(), stdout=subprocess.PIPE, universal_newlines=True, timeout=30)
            self.assertEqual(r.returncode, 0, r.stdout)
            self.assertTrue(wait_for(lambda: env.history(), timeout=60), env.log()[-2000:])
            st = subprocess.run([BIN, 'status', '--json'], env=env.env(), stdout=subprocess.PIPE,
                                universal_newlines=True, timeout=30)
            doc = json.loads(st.stdout)
            for k in ('manager_running', 'supervisor_pid', 'heartbeat_age', 'apis', 'watch', 'store', 'hot', 'stream'):
                self.assertIn(k, doc)
            self.assertTrue(doc['manager_running'])
            txt = subprocess.run([BIN, 'status'], env=env.env(), stdout=subprocess.PIPE, universal_newlines=True,
                                 timeout=30).stdout
            self.assertIn('News manager on', txt)
            self.assertIn('wires', txt)
            self.assertEqual(subprocess.run([BIN, 'pause'], env=env.env(), stdout=subprocess.PIPE).returncode, 0)
            self.assertTrue(wait_for(lambda: read_json(os.path.join(env.dir, 'state.json'), {}).get('reason') == 'paused'))
            r = subprocess.run([BIN, 'stop', '--wait', '30'], env=env.env(), stdout=subprocess.PIPE,
                               universal_newlines=True, timeout=120)
            self.assertIn('Stopped the news manager', r.stdout)
            self.assertTrue(os.path.exists(os.path.join(env.dir, 'stopped')))
        finally:
            env.close()


# ----------------------------------------------------------------------------------------------------------------
@SKIP
class ContentProblem(unittest.TestCase):
    """The content health check. osa_prod removed the Python fallback on 11/20 (218beba: "the news manager's content
    fallback (a content problem now logs NEWS CONTENT PROBLEM and sends one alert)"): no fallback marker, no fallback
    command, the C++ manager keeps running. Checked here: the two problems (no item stored for the quiet time, the
    healthy APIs' polls failing), one alert (mail, text, push: Env's stub), the reason in state.json, and the old
    fallback variables ignored; in shadow the problem is only logged."""

    def fallback_env(self, env):
        # the variables of the removed fallback: set, so the test shows they are ignored
        marker = os.path.join(env.var, 'osa_manager', 'osa_news_manager.fallback')
        took = os.path.join(env.tmp, 'python_started')
        return marker, took, {'OSA_MANAGER_FALLBACK_FILE': marker,
                              'OSA_MANAGER_FALLBACK_CMD': f"echo python >> {took}"}

    def alerts(self, env):
        try:
            with open(env.alerts) as f:
                return [line for line in f.read().splitlines() if line]
        except OSError:
            return []

    def problem_checked(self, env, marker, took, reason):
        """The problem is logged once, alerted once (3 sends), recorded in state.json; no fallback, still running."""
        self.assertTrue(wait_for(lambda: 'NEWS CONTENT PROBLEM: ' in env.log(), timeout=120), env.log()[-3000:])
        line = next(l for l in env.log().splitlines() if 'NEWS CONTENT PROBLEM: ' in l)
        self.assertIn(reason, line)
        self.assertTrue(wait_for(lambda: len(self.alerts(env)) >= 3, timeout=30), env.log()[-2000:])
        sent = self.alerts(env)
        self.assertEqual(len(sent), 3, sent)                        # mail, mail --sms, push: one alert
        self.assertTrue(all(reason in a for a in sent), sent)
        self.assertEqual(sum('--sms' in a for a in sent), 1, sent)
        st = wait_for(lambda: (((read_json(os.path.join(env.dir, 'state.json'), {}) or {}).get('cpp') or {})
                               .get('content') or {}).get('problem'), timeout=30)
        self.assertIn(reason, st or '')
        time.sleep(6)                                                   # more checks: the same problem, no new alert
        self.assertEqual(len(self.alerts(env)), 3, self.alerts(env))
        self.assertEqual(env.log().count('NEWS CONTENT PROBLEM: '), 1, env.log()[-2000:])
        self.assertFalse(os.path.exists(marker), 'a content problem wrote the old fallback marker')
        self.assertFalse(os.path.exists(took), 'a content problem ran the old fallback command')
        self.assertNotIn('FALLBACK TO PYTHON', env.log())
        self.assertTrue(sipm.lock_pid(os.path.join(env.dir, 'manager.lock')), 'the manager stopped')

    def test_quiet_store_logs_and_alerts(self):
        env = Env()
        try:
            env.routes([('wire.test/prn.rss', rss([])), ('nasdaqtrader.com', rss([]))])   # answers, no items
            marker, took, fb = self.fallback_env(env)
            r = subprocess.run([BIN, 'ensure'], env=env.env(OSA_NEWS_FALLBACK_QUIET_SEC='15',
                                                            OSA_NEWS_FALLBACK_CHECK_SEC='2', **fb),
                               stdout=subprocess.PIPE, universal_newlines=True, timeout=30)
            self.assertEqual(r.returncode, 0, r.stdout)
            self.problem_checked(env, marker, took, 'no news item stored')
        finally:
            env.close()

    def test_failing_polls_log_and_alert(self):
        env = Env()
        try:
            n = [0]

            def fresh():
                n[0] += 1
                return rss([(f'Item {n[0]} {time.time_ns()} (NASDAQ: ACMR) contract', 1, 'x')])
            env.routes([('wire.test/prn.rss', fresh()), ('nasdaqtrader.com', halts_feed())])
            marker, took, fb = self.fallback_env(env)
            r = subprocess.run([BIN, 'ensure'], env=env.env(OSA_NEWS_FALLBACK_QUIET_SEC='3600',
                                                            OSA_NEWS_FALLBACK_ERR_SEC='20',
                                                            OSA_NEWS_FALLBACK_HEALTHY_SEC='20',
                                                            OSA_NEWS_FALLBACK_MIN_RUNS='3',
                                                            OSA_NEWS_FALLBACK_CHECK_SEC='2', **fb),
                               stdout=subprocess.PIPE, universal_newlines=True, timeout=30)
            self.assertEqual(r.returncode, 0, r.stdout)
            healthy = wait_for(lambda: len([h for h in env.history() if h.get('result') == 'ok']) >= 6, timeout=60)
            self.assertTrue(healthy, env.log()[-2000:])
            time.sleep(15)
            self.assertNotIn('NEWS CONTENT PROBLEM', env.log(), 'a problem while healthy')
            self.assertEqual(self.alerts(env), [])
            env.routes([('wire.test/prn.rss', None), ('nasdaqtrader.com', None)])          # HTTP 503 from now on
            self.problem_checked(env, marker, took, 'polls failed')
        finally:
            env.close()

    def test_shadow_only_logs(self):
        env = Env()
        try:
            env.routes([('wire.test/prn.rss', rss([])), ('nasdaqtrader.com', rss([]))])
            marker, took, fb = self.fallback_env(env)
            p = env.start('start', '--foreground', '--shadow', OSA_NEWS_FALLBACK_QUIET_SEC='10',
                          OSA_NEWS_FALLBACK_CHECK_SEC='2', **fb)
            self.assertTrue(wait_for(lambda: 'NEWS CONTENT PROBLEM: no news item stored' in env.log(), timeout=60),
                            env.log()[-2000:])
            time.sleep(3)
            self.assertEqual(self.alerts(env), [], 'the shadow sent an alert')
            self.assertFalse(os.path.exists(marker))
            self.assertFalse(os.path.exists(took))
            self.assertIsNone(p.poll())
            env.stop()
        finally:
            env.close()

    def test_no_fallback_env_keeps_running(self):
        env = Env()
        try:
            env.routes([('wire.test/prn.rss', rss([])), ('nasdaqtrader.com', rss([]))])
            p = env.start('start', '--foreground', OSA_NEWS_FALLBACK_QUIET_SEC='5', OSA_NEWS_FALLBACK_CHECK_SEC='2')
            self.assertTrue(wait_for(lambda: 'NEWS CONTENT PROBLEM: no news item stored' in env.log(), timeout=60),
                            env.log()[-2000:])
            self.assertTrue(wait_for(lambda: len(self.alerts(env)) >= 3, timeout=30))
            time.sleep(3)
            self.assertIsNone(p.poll())
            env.stop()
        finally:
            env.close()


@SKIP
class ShadowRefusals(unittest.TestCase):
    def test_live_data_refused(self):
        live = os.path.expanduser('~/osa_data')
        env = dict(os.environ, OSA_DATA=live, OSAvar=os.path.join(live, 'var'), OSA_UPLOAD='0')
        env.pop('OSA_NEWS_MANAGER_DIR', None)
        r = subprocess.run([BIN, 'start', '--shadow'], env=env, stdout=subprocess.PIPE, universal_newlines=True,
                           timeout=30)
        self.assertEqual(r.returncode, 64)
        self.assertIn('scratch data folder', r.stdout)

    def test_upload_on_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, OSA_DATA=tmp, OSAvar=os.path.join(tmp, 'var'), OSAlogs=os.path.join(tmp, 'logs'),
                       OSA_NEWS_MANAGER_DIR=os.path.join(tmp, 'var', 'm'), OSA_UPLOAD='1')
            r = subprocess.run([BIN, 'start', '--shadow'], env=env, stdout=subprocess.PIPE, universal_newlines=True,
                               timeout=30)
            self.assertEqual(r.returncode, 64)
            self.assertIn('OSA_UPLOAD=0', r.stdout)

    def test_dev_core_refused(self):
        r = subprocess.run([BIN, 'status'], env=dict(os.environ, OSA_CORE='personal'), stdout=subprocess.PIPE,
                           universal_newlines=True, timeout=30)
        self.assertEqual(r.returncode, 64)


INGEST_BIN = os.path.join(os.path.dirname(BIN), 'osa_ingest')


@SKIP
@unittest.skipUnless(os.access(INGEST_BIN, os.X_OK), f'osa_prod osa_ingest not built ({INGEST_BIN})')
class IngestShipLog(unittest.TestCase):
    """11/10/2026: ingest_ship_log puts --ship-log <dir> (${OSAvar} expanded) on the osa_ingest the C++ manager starts;
    without the key nothing changes. osa_prod's manager starts its own build, <osa_prod>/cpp/bin/osa_ingest
    (b505836, 36e1fed: PROD loads nothing from osa_public), so the real osa_ingest runs here on a scratch data
    folder, never the live one, and its command line is read from /proc while it runs."""

    def run_with(self, extra_config):
        env = Env(dict({'ingest': True}, **extra_config))
        try:
            env.routes([])
            env.start('start', '--foreground')

            def running():
                st = read_json(os.path.join(env.dir, 'state.json'), {})
                pid = ((st or {}).get('ingest') or {}).get('pid')
                try:
                    with open(f'/proc/{pid}/cmdline', 'rb') as f:
                        return pid and [a.decode() for a in f.read().split(b'\0') if a]
                except (OSError, TypeError):
                    return None
            got = wait_for(running, timeout=60)
            self.assertTrue(got, env.log()[-3000:])
            self.assertEqual(os.path.realpath(got[0]), os.path.realpath(INGEST_BIN))     # osa_prod's own osa_ingest
            self.assertEqual(got[got.index('--data') + 1], env.data)                     # the scratch data folder
            time.sleep(0.5)
            self.last_log = env.log()
            return got[1:], env.var
        finally:
            env.close()

    def test_ship_log_on(self):
        argv, var = self.run_with({'ingest_ship_log': '${OSAvar}/osa_monitor/realtime'})
        self.assertIn('--follow', argv)
        self.assertIn('--ship-log', argv)
        self.assertEqual(argv[argv.index('--ship-log') + 1], os.path.join(var, 'osa_monitor', 'realtime'))

    def test_ship_log_derived(self):
        """11/10/2026 (r4 review): with the ship log on, --ship-log-derived by_*.btx (the default); '' leaves it out;
        a bad value is refused with a log line (every index shipped)."""
        argv, _ = self.run_with({'ingest_ship_log': '${OSAvar}/osa_monitor/realtime'})
        self.assertEqual(argv[argv.index('--ship-log-derived') + 1], 'by_*.btx')
        argv, _ = self.run_with({'ingest_ship_log': '${OSAvar}/osa_monitor/realtime', 'ingest_ship_log_derived': ''})
        self.assertIn('--ship-log', argv)
        self.assertNotIn('--ship-log-derived', argv)
        argv, _ = self.run_with({'ingest_ship_log': '${OSAvar}/osa_monitor/realtime',
                                 'ingest_ship_log_derived': 'x/by_*.btx'})
        self.assertNotIn('--ship-log-derived', argv)
        self.assertIn('refused', self.last_log)
        argv, _ = self.run_with({'ingest_ship_log_derived': 'by_*.btx'})
        self.assertNotIn('--ship-log-derived', argv)                     # the ship log off: never passed

    def test_ship_objects(self):
        """11/15/2026 (osa-perobject-74): ingest_ship_objects true: --ship-objects with the ship log on only; off by
        default."""
        argv, _ = self.run_with({'ingest_ship_log': '${OSAvar}/osa_monitor/realtime', 'ingest_ship_objects': True})
        self.assertIn('--ship-log', argv)
        self.assertIn('--ship-objects', argv)
        argv, _ = self.run_with({'ingest_ship_log': '${OSAvar}/osa_monitor/realtime'})
        self.assertNotIn('--ship-objects', argv)
        argv, _ = self.run_with({'ingest_ship_objects': True})
        self.assertNotIn('--ship-objects', argv)                         # the ship log off: never passed

    def test_ship_log_off_by_default(self):
        argv, _ = self.run_with({})
        self.assertIn('--follow', argv)
        self.assertNotIn('--ship-log', argv)

    def test_ship_log_refused(self):
        """Not a string, ${UNSET}/x, $OSAvar/x (no braces: not expanded) and the old ${OSAvar}/osa_monitor: no
        --ship-log, and a "refused" log line."""
        for bad in (123, True, '${GXREPL_UNSET_TEST}/x', '$OSAvar/x', '${OSAvar}/osa_monitor',
                    '/${OSAvar}/osa_monitor/realtime'):
            argv, _ = self.run_with({'ingest_ship_log': bad})
            self.assertNotIn('--ship-log', argv, bad)
            self.assertIn('refused', self.last_log, bad)


# ----------------------------------------------------------------------------------------------------------------
LIVE_REC = os.environ.get('OSA_NEWS_LIVE_RECORDED', '')


@unittest.skipUnless(BUILT and LIVE_REC and os.path.isdir(LIVE_REC),
                     'OSA_NEWS_LIVE_RECORDED (cpp_shadow.py record) not set')
class LiveRecordedParity(unittest.TestCase):
    """Real answers recorded from the live APIs (cpp_shadow.py record; vendor data, kept outside the repository):
    the C++ and the Python API on the same bodies, the same clock and the same fake keys, byte for byte."""

    def test_cases(self):
        import test_manager_cpp_apis as ta
        if not os.access(ta.BIN, os.X_OK):
            self.skipTest('osa_news_apis_selftest not built')
        total = 0
        for case in sorted(os.listdir(LIVE_REC)):
            meta = read_json(os.path.join(LIVE_REC, case, 'case.json'))
            if not meta:
                continue
            with self.subTest(case=case), tempfile.TemporaryDirectory() as tmp:
                os.makedirs(os.path.join(tmp, 'news'))
                sec = os.path.join(meta['data'], 'db', 'news', 'sec', 'company_tickers.json')
                if os.path.exists(sec):
                    os.makedirs(os.path.join(tmp, 'db', 'news', 'sec'))
                    shutil.copyfile(sec, os.path.join(tmp, 'db', 'news', 'sec', 'company_tickers.json'))
                routes = [(r, f) for r, f in meta['routes']]
                since = datetime.datetime.fromtimestamp(meta['since'], datetime.timezone.utc)
                settings = dict(meta['settings'])
                if meta['api'] in ('sec', 'sec_filings'):
                    settings.update(ta.UA)
                py = ta.run_python(meta['api'], meta['symbols'], since, routes, settings, tmp)
                cpp = ta.run_cpp(meta['api'], meta['symbols'], since, routes, settings, tmp)
                self.assertIsNone(py['error'], case)              # the recorded answers were all served
                self.assertGreater(py['requests'], 0, case)
                self.assertEqual(cpp.get('error'), py['error'])
                self.assertEqual(cpp['items'] if isinstance(cpp['items'][0] if cpp['items'] else '', str)
                                 else [ta.dumps(i) for i in cpp['items']], py['items'])
                self.assertEqual(cpp['requests'], py['requests'])
                total += len(py['items'])
                print(f"\nlive recorded {case}: {len(py['items'])} items equal, {py['requests']} requests")
        print(f"\nlive recorded parity: {total} items")


if __name__ == '__main__':
    unittest.main()
