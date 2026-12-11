# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA regression process manager: keeps one regression model (sip or sip_trader) fitted, one manager per
model, on whichever node should run it.

Every check_sec (5 min) it looks at the model's inputs (validation results, trader ledgers) and refits
when one changed, when the corrections are older than refit_hours, and once a night at nightly. A fit is
a short child process (automate/osa_sip_regression.sh fit --model M), with a time limit; it writes the
corrections file SIP runs and SIP trader cycles read, and the "what to do better" report.

Placement (config.json `placement`, shared by both models):
  primary (default)  the primary node (primary_host, the workstation) runs both models: one node, the
                     freshest corrections. The backup runs them only while DRCM has failed the services
                     over to it (failover_marker exists there, or the node gate allows this node: a planned
                     DRCM standby of the primary creates no marker).
  backup             shed to the backup node (the AWS server) to take the load off the primary. The primary's
                     manager then asks the backup's manager for its status over ssh (peer_ssh) every check,
                     copies its newer corrections file here, and fits itself when the backup's manager has not
                     answered with a fresh heartbeat for takeover_sec (the backup is down).
Two nodes fitting at once is harmless (a fit only reads results and writes corrections), so the
takeover needs no lease; trading's one-account-one-node rule is the trader manager's.

The same supervisor, heartbeat, control files and `ensure` cron backstop as the SIP and SIP trader
managers (osa_sip/manager.py). Standard library only, so it runs on the system python3.
"""

from __future__ import annotations

import argparse
import copy
import datetime
import json
import logging
import logging.handlers
import os
import shlex
import signal
import socket
import subprocess
import sys
import time

from .. import hot_reload
from .. import manager as sipm
from ..cores import registry

log = logging.getLogger('osa_sip.regression_manager')

MODELS = ('sip', 'sip_trader')
DEFAULT_CONFIG = {
    'placement': 'primary',             # primary | backup: the node that fits the models
    'primary_host': 'primary-host',   # short host name of the primary; any other host is the backup
    'peer_ssh': 'backup',                   # on the primary: ssh host (alias) of the backup; '' = no peer
    'peer_repo': '~/git/osa_public',    # osa_public on the peer (PROD: ~/git/osa_prod)
    'peer_data': '~/osa_data',          # OSA data on the peer
    'peer_timeout_sec': 30,
    'failover_marker': '/etc/cron.d/osa_oca_failover',   # on the backup: present while DRCM failed over to it
    'check_sec': 300,
    'refit_hours': 6,                   # refit at least this often (the files go stale after 36 h)
    'nightly': '02:30',                 # a full refit every night (local time)
    'takeover_sec': 600,                # the primary fits itself after the backup is silent this long
    'fit_timeout_sec': 600,
    # The DRCM node gate (automate/drtrade_node_gate.sh; auto = that script when it exists, '' = never asked),
    # asked at each check while this node would fit: a refusal (this node in DRCM standby, a failback copy
    # pending, the backup while the primary is alive) fits nothing. Not asked on the backup when placement
    # shed the fits to it on purpose (placement backup).
    'gate': 'auto',
    'gate_timeout_sec': 25,
    'hang_sec': 180,
    'supervisor_grace_sec': 60,
}


def load_config(path=None) -> dict:
    config = copy.deepcopy(DEFAULT_CONFIG)
    if path and os.path.exists(path):
        with open(path, encoding='utf-8') as handle:
            data = json.load(handle)
        unknown = sorted(set(data) - set(config))
        if unknown:
            raise ValueError(f"unknown settings: {', '.join(unknown)}")
        if data.get('placement', 'primary') not in ('primary', 'backup'):
            raise ValueError("placement must be primary or backup")
        config.update(data)
    return config


def data_dir() -> str:
    return os.environ.get('OSA_DATA') or os.path.expanduser('~/osa_data')


def var_dir() -> str:
    return os.environ.get('OSAvar') or os.path.join(data_dir(), 'var')


def default_root(model: str) -> str:
    return os.path.join(var_dir(), 'osa_regression_manager', model)


def config_file() -> str:
    """One placement file for both models: $OSA_REGRESSION_CONFIG, else $OSAetc/osa_regression/config.json, else the
    old $OSAvar/osa_regression/config.json until the migration copied it (install 2026-11-02n)."""
    if os.environ.get('OSA_REGRESSION_CONFIG'):
        return os.path.expanduser(os.environ['OSA_REGRESSION_CONFIG'])
    old = os.path.join(var_dir(), 'osa_regression', 'config.json')
    etc = os.environ.get('OSAetc') or os.path.join(data_dir(), 'etc')
    return sipm.pick_path(os.path.join(etc, 'osa_regression', 'config.json'), old)


def corrections_path(model: str, data=None) -> str:
    return os.path.join(data or data_dir(), 'var', 'osa_regression', model, 'corrections.json')


def short_host() -> str:
    return socket.gethostname().split('.')[0]


def role(config, host=None) -> str:
    return 'primary' if (host or short_host()) == config['primary_host'] else 'backup'


def input_files(model: str, data: str) -> list:
    v = os.path.join(data, 'screeners', 'sip', 'validation')
    files = [os.path.join(v, 'learning.jsonl'), os.path.join(v, 'sip_session_scores.json')]
    if model == 'sip_trader':
        trading = os.path.join(data, 'trading')
        try:
            apis = [a for a in os.listdir(trading) if os.path.isdir(os.path.join(trading, a))]
        except OSError:
            apis = []
        for api in apis:
            for mode in ('paper', 'live'):
                d = os.path.join(trading, api, mode)
                try:
                    files += [os.path.join(d, n) for n in sorted(os.listdir(d)) if n.endswith('.jsonl')][-3:]
                except OSError:
                    pass
    return files


def fingerprint(files) -> list:
    out = []
    for f in files:
        try:
            st = os.stat(f)
            out.append([f, int(st.st_mtime), st.st_size])
        except OSError:
            out.append([f, 0, 0])
    return out


class Peer:
    """The other node's manager of the same model, over ssh (from the primary only)."""

    def __init__(self, config, model, runner=None):
        self.config, self.model = config, model
        self.runner = runner or self._run

    def _run(self, argv, timeout):
        return subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout,
                              stdin=subprocess.DEVNULL, universal_newlines=True)

    def _ssh(self, remote: str):
        c = self.config
        argv = ['ssh', '-o', 'BatchMode=yes', '-o', f"ConnectTimeout={int(c['peer_timeout_sec'])}", c['peer_ssh'], remote]
        return self.runner(argv, c['peer_timeout_sec'] + 10)

    def status(self) -> dict:
        """The peer manager's status --json, or {'error': why}."""
        c = self.config
        script = f"{c['peer_repo']}/automate/osa_sip_regression_manager.sh"
        try:
            res = self._ssh(f"{script} --model {shlex.quote(self.model)} status --json")
        except (OSError, subprocess.SubprocessError) as error:
            return {'error': f"ssh: {error}"}
        try:
            return json.loads(res.stdout)
        except ValueError:
            return {'error': f"ssh exit {res.returncode}: {(res.stderr or res.stdout).strip()[:200]}"}

    def fetch(self, dest: str) -> bool:
        """Copy the peer's corrections file here (whole: a temp file, then a rename)."""
        c = self.config
        src = f"{c['peer_data']}/var/osa_regression/{self.model}/corrections.json"
        tmp = f"{dest}.peer.tmp"
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        try:
            res = self._ssh(f"cat {src}")
        except (OSError, subprocess.SubprocessError) as error:
            log.warning("peer corrections: ssh %s", error)
            return False
        try:
            doc = json.loads(res.stdout)
        except ValueError:
            log.warning("peer corrections unreadable (exit %s)", res.returncode)
            return False
        if doc.get('model') != self.model:
            return False
        with open(tmp, 'w', encoding='utf-8') as handle:
            handle.write(res.stdout)
        os.replace(tmp, dest)
        return True


class RegressionManager:
    def __init__(self, files, model: str, config_path=None, repo=None, data=None, clock=time.time,
                 launcher=None, peer=None, host=None, marker_exists=None, gate_runner=None):
        self.files, self.model = files, model
        self.config_path = config_path or config_file()
        self.config = load_config(self.config_path)
        self.repo = repo or os.environ.get('OSA_PUBLIC_REPO') or os.path.expanduser('~/git/osa_public')
        self.data = data or data_dir()
        self.clock = clock
        self.launcher = launcher or self._popen
        self.host = host or short_host()
        self.peer = peer or Peer(self.config, model)
        self.marker_exists = marker_exists or os.path.exists
        self.gate_runner = gate_runner or (lambda argv: sipm.run_gate(argv, self.config['gate_timeout_sec']))
        self.gate = dict(sipm.GATE_UNASKED)
        self.child = None
        self.lock_handle = None
        self.stop_requested = False
        self.paused = False
        self.started = clock()
        self.next_check = 0.0
        self.fitted_print = None        # the inputs of the last good fit
        self.last_fit = None
        self.last_night = None
        self.peer_ok_at = clock()       # the last time the peer answered with a fresh heartbeat
        self.peer_state = {}
        self.active, self.reason = False, 'starting'
        self.wanted = False
        # hot reload (osa_sip/hot_reload.py): the config is re-read on the next tick after a change (mtime check)
        self.config_watch = hot_reload.Watcher('regression_manager_config', self.config_path, load_config,
                                               self._apply_config, f"regression_manager:{model}", self.data,
                                               current=self.config, logger=log)

    def _apply_config(self, config: dict) -> None:
        self.config = config
        self.peer.config = config
        self.next_check = 0.0

    def acquire(self) -> bool:
        self.files.create()
        self.lock_handle = sipm.take_lock(self.files.lock)
        return self.lock_handle is not None

    def _popen(self, argv, out):
        return subprocess.Popen(argv, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                start_new_session=True)

    # ---- who fits ----
    def decide(self, now: float) -> None:
        """Set self.active / self.reason: should this node fit the model now? (placement, then the node gate)"""
        self._gate_asked = None
        self._decide_placement(now)
        c = self.config
        if (self.active and self._gate_asked != now
                and not (role(c, self.host) == 'backup' and c['placement'] == 'backup')):
            self.gate = sipm.ask_gate(self.gate, now, sipm.gate_command(c['gate'], self.repo), self.gate_runner, 0,
                                      f"osa_sip_regression_manager_{self.model}", log)
            if not self.gate['ok']:
                self.active, self.reason = False, f"node gate: {self.gate['reason']}"

    def _decide_placement(self, now: float) -> None:
        c = self.config
        me = role(c, self.host)
        if me == c['placement']:
            self.active, self.reason = True, f"{me} node (placement {c['placement']})"
            return
        if me == 'backup':             # placement primary: only while the services failed over here
            if self.marker_exists(c['failover_marker']):
                self.active, self.reason = True, 'primary down: DRCM failed over to this node'
                return
            # The node gate is the failover signal every other OSA job follows (DRCM failed over with the
            # primary unreachable, or the primary in DRCM standby): a planned standby creates no marker file.
            argv = sipm.gate_command(c['gate'], self.repo)
            if argv:
                self.gate = sipm.ask_gate(self.gate, now, argv, self.gate_runner, 0,
                                          f"osa_sip_regression_manager_{self.model}", log)
                self._gate_asked = now
                if self.gate['ok']:
                    self.active, self.reason = True, 'the node gate allows this node: the services failed over here'
                    return
            self.active, self.reason = False, 'standby: the primary fits (placement primary)'
            return
        # the primary with placement backup: the backup fits, unless it is down
        if not c['peer_ssh']:
            self.active, self.reason = True, 'placement backup but no peer_ssh: fitting here'
            return
        st = self.peer.status()
        self.peer_state = {'checked': now, **{k: st.get(k) for k in ('error', 'host', 'active', 'reason', 'last_fit',
                                                                      'now', 'manager_running')}}
        fresh = (not st.get('error') and st.get('manager_running') and st.get('active')
                 and abs(now - float(st.get('now') or 0)) < c['takeover_sec'])
        if fresh:
            self.peer_ok_at = now
            self.active, self.reason = False, f"the backup ({st.get('host')}) fits (placement backup)"
            self._pull(st)
        elif now - self.peer_ok_at >= c['takeover_sec']:
            self.active, self.reason = True, (f"backup silent for {now - self.peer_ok_at:.0f}s "
                                              f"({st.get('error') or st.get('reason') or 'not fitting'}): fitting here")
        else:
            self.active, self.reason = False, (f"backup not answering ({st.get('error') or 'stale'}), "
                                               f"taking over after {c['takeover_sec']}s")

    def _pull(self, st: dict) -> None:
        peer_fit = (st.get('last_fit') or {}).get('end') or 0
        dest = corrections_path(self.model, self.data)
        try:
            mine = os.path.getmtime(dest)
        except OSError:
            mine = 0
        if peer_fit and peer_fit > mine and self.peer.fetch(dest):
            log.info("copied the backup's %s corrections (fit %s)", self.model, hms(peer_fit))

    # ---- fits ----
    def due(self, now: float):
        if self.wanted:
            return 'asked for by hand'
        prints = fingerprint(input_files(self.model, self.data))
        if prints != self.fitted_print:
            return 'inputs changed' if self.fitted_print is not None else 'first fit'
        try:
            age = now - os.path.getmtime(corrections_path(self.model, self.data))
        except OSError:
            return 'no corrections file'
        if age > self.config['refit_hours'] * 3600:
            return f"corrections {age / 3600:.0f} h old"
        day = datetime.date.fromtimestamp(now)
        h, m = (int(x) for x in self.config['nightly'].split(':'))
        if self.last_night != day and datetime.datetime.fromtimestamp(now).time() >= datetime.time(h, m) \
                and (self.last_fit or {}).get('start', 0) < datetime.datetime.combine(day, datetime.time(h, m)).timestamp():
            self.last_night = day
            return 'nightly'
        return None

    def launch(self, now: float, reason: str) -> None:
        argv = [os.path.join(self.repo, 'automate', 'osa_sip_regression.sh'), 'fit', '--model', self.model]
        log_dir = sipm.log_dir_from_env()
        os.makedirs(log_dir, exist_ok=True)
        out_path = os.path.join(log_dir, f"osa_sip_regression_mgr_{self.model}_{datetime.date.fromtimestamp(now):%Y%m%d}.log")
        out = open(out_path, 'a', encoding='utf-8')
        out.write(f"--- {hms(now)} fit ({reason})\n")
        out.flush()
        prints = fingerprint(input_files(self.model, self.data))
        self.child = {'proc': self.launcher(argv, out), 'reason': reason, 'start': now, 'out': out,
                      'out_path': out_path, 'pos': out.tell(), 'prints': prints}
        self.wanted = False
        log.info("fit %s started (%s)", self.model, reason)

    def reap(self, now: float) -> None:
        c = self.child
        if not c:
            return
        rc = c['proc'].poll()
        if rc is None and now - c['start'] > self.config['fit_timeout_sec'] and not c.get('killed'):
            log.error("fit pid %s passed its %ds limit: stopping it", c['proc'].pid, self.config['fit_timeout_sec'])
            c['killed'] = now
            _signal(c['proc'], signal.SIGTERM)
        elif rc is None and c.get('killed') and now - c['killed'] > 15:
            _signal(c['proc'], signal.SIGKILL)
        if rc is None:
            return
        c['out'].close()
        from ..trader_manager import last_line
        summary = last_line(c['out_path'], c['pos'])
        result = 'timeout' if c.get('killed') else ('ok' if rc == 0 else f"exit {rc}")
        record = {'kind': 'fit', 'reason': c['reason'], 'start': c['start'], 'end': now,
                  'duration': round(now - c['start'], 1), 'rc': rc, 'result': result, 'summary': summary}
        sipm.append_history(self.files.history, record)
        self.last_fit = record
        if rc == 0:
            self.fitted_print = c['prints']
        log.log(logging.INFO if rc == 0 else logging.WARNING, "fit %s %s in %.1fs: %s", self.model, result,
                now - c['start'], summary)
        self.child = None

    # ---- the loop ----
    def read_commands(self) -> None:
        try:
            names = sorted(n for n in os.listdir(self.files.control) if not n.startswith('.'))
        except OSError:
            return
        for name in names:
            path = os.path.join(self.files.control, name)
            cmd = sipm.read_json(path, {}) or {}
            try:
                os.unlink(path)
            except OSError:
                pass
            what = cmd.get('cmd')
            log.info("command: %s", what)
            if what in ('stop', 'drain'):
                self.stop_requested = self.stop_requested or what == 'stop'
                self.paused = True
            elif what == 'pause':
                self.paused = True
            elif what == 'resume':
                self.paused = False
            elif what == 'run':
                self.wanted = True
                self.next_check = 0.0
            elif what == 'reload':
                try:
                    self._apply_config(load_config(self.config_path))
                except (OSError, ValueError) as error:
                    log.error("config not reloaded: %s - the last good config stays", error)

    def tick(self, now: float) -> None:
        sipm.beat(self.files)
        self.read_commands()
        try:
            self.config_watch.poll()
        except Exception:       # noqa: BLE001 - a reload problem never stops the manager
            log.exception("config reload failed")
        self.reap(now)
        if not self.child and not self.stop_requested and now >= self.next_check:
            self.next_check = now + self.config['check_sec']
            self.decide(now)
            if self.active and not self.paused:
                why = self.due(now)
                if why:
                    self.launch(now, why)
        self.write_state(now)

    def serve(self) -> None:
        signal.signal(signal.SIGTERM, self._on_term)
        signal.signal(signal.SIGINT, self._on_term)
        try:
            os.nice(10)                 # fits never compete with SIP runs or the trader
        except OSError:
            pass
        log.info("OSA regression manager (%s) started on %s, pid %d", self.model, self.host, os.getpid())
        try:
            while not (self.stop_requested and not self.child):
                self.tick(self.clock())
                time.sleep(1.0)
        finally:
            if self.stop_requested:
                with open(self.files.stopped, 'w') as handle:
                    handle.write(f"{time.time():.0f}\n")
            self.write_state(self.clock(), stopped=True)
            log.info("OSA regression manager (%s) stopped", self.model)

    def _on_term(self, *_):
        self.stop_requested = True

    def write_state(self, now: float, stopped: bool = False) -> None:
        c = self.child
        state = {'model': self.model, 'host': self.host, 'role': role(self.config, self.host),
                 'placement': self.config['placement'], 'pid': os.getpid(), 'started': self.started, 'now': now,
                 'active': self.active, 'reason': self.reason, 'paused': self.paused, 'stopped': stopped,
                 'child': {'reason': c['reason'], 'start': c['start'], 'pid': c['proc'].pid} if c else None,
                 'next_check': self.next_check, 'last_fit': self.last_fit, 'peer': self.peer_state, 'gate': self.gate}
        try:
            sipm.write_json(self.files.state, state)
        except OSError:
            pass


def _signal(proc, sig):
    try:
        os.killpg(proc.pid, sig)
    except OSError:
        try:
            proc.send_signal(sig)
        except OSError:
            pass


def hms(ts: float) -> str:
    return datetime.datetime.fromtimestamp(ts).strftime('%H:%M:%S')


class RegressionSupervisor(sipm.Supervisor):
    def __init__(self, files, config_path, model, foreground=False):
        super().__init__(files, config_path, foreground)
        self.model = model
        self.name = f'regression manager ({model})'

    def hang_sec(self):
        try:
            return load_config(self.config_path)['hang_sec']
        except (OSError, ValueError):
            return DEFAULT_CONFIG['hang_sec']

    def spawn(self):
        pid = os.fork()
        if pid:
            return pid
        code = 1
        try:
            for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
                signal.signal(sig, signal.SIG_DFL)
            self.lock_handle.close()
            root = logging.getLogger()
            for handler in list(root.handlers):
                root.removeHandler(handler)
            setup_logging(sipm.log_dir_from_env(), self.model, self.foreground)
            mgr = RegressionManager(self.files, self.model, self.config_path)
            if mgr.acquire():
                mgr.serve()
                code = 0
            else:
                log.error("another regression manager (%s) holds %s", self.model, self.files.lock)
        except BaseException:
            log.exception("the regression manager failed")
        finally:
            logging.shutdown()
            os._exit(code)


def setup_logging(log_dir, model, foreground):
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fmt = logging.Formatter('%(asctime)s %(levelname)-7s %(message)s', '%Y-%m-%d %H:%M:%S')
    os.makedirs(log_dir, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(os.path.join(log_dir, f'osa_sip_regression_manager_{model}.log'),
                                                   maxBytes=5 * 1024 * 1024, backupCount=5)
    handler.setFormatter(fmt)
    root.addHandler(handler)
    if foreground:
        console = logging.StreamHandler()
        console.setFormatter(fmt)
        root.addHandler(console)


def describe_status(state: dict, pid, sup, now=None) -> str:
    now = now or time.time()
    if not pid:
        lines = [f"Regression manager ({state.get('model')}): not running"]
    else:
        lines = [f"Regression manager ({state.get('model')}) on {state.get('host')} ({state.get('role')}, placement "
                 f"{state.get('placement')}): running, pid {pid}{' PAUSED' if state.get('paused') else ''}"]
        lines.append(f"Fitting: {'yes' if state.get('active') else 'no'} - {state.get('reason')}")
    c = state.get('child')
    if c and pid:
        lines.append(f"Now:     fit ({c['reason']}), pid {c['pid']}, up {now - c['start']:.0f}s")
    last = state.get('last_fit')
    if last:
        lines.append(f"Last fit: {datetime.datetime.fromtimestamp(last['start']):%m/%d %H:%M} {last['result']} in "
                     f"{last['duration']}s: {last.get('summary', '')}")
    peer = state.get('peer') or {}
    if peer:
        lines.append(f"Peer:    {peer.get('error') or (str(peer.get('host')) + ': ' + str(peer.get('reason')))}")
    lines.append(f"Supervisor: pid {sup}" if sup else "Supervisor: not running")
    return '\n'.join(lines)


def build_parser():
    p = argparse.ArgumentParser(prog='osa_sip_regression_manager', description='OSA regression process manager')
    p.add_argument('--model', choices=MODELS, required=True, help='the regression model it keeps fitted')
    p.add_argument('--dir', default=None, help='state folder (default $OSAvar/osa_regression_manager/<model>)')
    p.add_argument('--config', default=None, help='config JSON (default $OSAetc/osa_regression/config.json, else the old $OSAvar one)')
    p.add_argument('--core', default=None, help='SIP core whose model it fits (default: $OSA_CORE, else the '
                                                'production core); a dev core keeps its state in cores/<name>/var')
    sub = p.add_subparsers(dest='command')
    s = sub.add_parser('start', help='start the manager (and its supervisor) in the background')
    s.add_argument('--foreground', action='store_true')
    sub.add_parser('ensure', help='cron process check: start it if it is not running, restart it if hung')
    s = sub.add_parser('stop', help='stop the manager; a running fit finishes first')
    s.add_argument('--wait', type=float, default=120)
    s = sub.add_parser('status', help='what the manager is doing')
    s.add_argument('--json', action='store_true')
    for name, text in (('run', 'fit now (if this node fits)'), ('pause', 'start no fits until resume'),
                       ('resume', 'undo pause / drain'), ('drain', 'start no fits until restarted (osa_update.sh)'),
                       ('reload', 're-read the config file')):
        sub.add_parser(name, help=text)
    sub.add_parser('config', help='print the configuration in effect')
    s = sub.add_parser('history', help='the last fits it ran')
    s.add_argument('-n', type=int, default=20)
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        registry.activate(args.core)    # a dev core: its root for the manager and every fit
    except registry.CoreError as error:
        print(f"ERROR - {error}")
        return 64
    files = sipm.Files(args.dir or default_root(args.model))
    config_path = args.config or config_file()
    cmd = args.command or 'status'
    pid = sipm.manager_pid(files)
    try:
        config = load_config(config_path)
    except (OSError, ValueError) as error:
        print(f"ERROR - bad config {config_path}: {error}")
        return 1

    if cmd in ('start', 'ensure'):
        sup = sipm.supervisor_pid(files)
        age = sipm.heartbeat_age(files)
        hang, grace = config['hang_sec'], config['supervisor_grace_sec']
        stale = age is not None and age > hang
        if cmd == 'ensure' and ((sup and stale and age > hang + grace) or (not sup and pid and stale)):
            setup_logging(sipm.log_dir_from_env(), args.model, False)
            log.error("process check: no heartbeat for %.0fs; restarting", age)
            if sup:
                try:
                    os.kill(sup, signal.SIGKILL)
                except OSError:
                    pass
            if pid and not sipm.kill_hung(pid, files):
                print(f"ERROR - could not stop the hung regression manager (pid {pid})")
                return 1
            logging.getLogger().handlers.clear()
            sup = pid = None
        if sup:
            if cmd == 'start':
                print(f"The regression manager ({args.model}) is already running (supervisor {sup}, manager {pid or '-'})")
            return 0
        foreground = cmd == 'start' and args.foreground
        if not foreground and not sipm.daemonize():
            for _ in range(50):
                time.sleep(0.1)
                pid = sipm.manager_pid(files)
                if pid and sipm.supervisor_pid(files):
                    break
            if cmd == 'start':
                print(f"Started the regression manager ({args.model}), pid {pid}" if pid else
                      f"ERROR - the regression manager ({args.model}) did not start (see its log)")
            return 0 if pid else 1
        setup_logging(sipm.log_dir_from_env(), args.model, foreground)
        supervisor = RegressionSupervisor(files, config_path, args.model, foreground)
        if not supervisor.acquire():
            log.error("another regression supervisor (%s) is running", args.model)
            return 1
        supervisor.serve()
        return 0

    if cmd == 'stop':
        if not pid and not sipm.supervisor_pid(files):
            print(f"The regression manager ({args.model}) is not running")
            return 0
        sipm.send(files, 'stop')

        def up():
            return sipm.manager_pid(files) or sipm.supervisor_pid(files)
        deadline = time.time() + args.wait
        while time.time() < deadline and up():
            time.sleep(0.5)
        for target in (sipm.supervisor_pid(files), sipm.manager_pid(files)):
            if target:
                os.kill(target, signal.SIGTERM)
        for _ in range(60):
            if not up():
                break
            time.sleep(0.5)
        if up():
            print(f"ERROR - the regression manager ({args.model}) did not stop")
            return 1
        print(f"Stopped the regression manager ({args.model})")
        return 0

    if cmd == 'status':
        state = sipm.read_json(files.state, {}) or {}
        state.setdefault('model', args.model)
        state.setdefault('host', short_host())
        sup = sipm.supervisor_pid(files)
        if args.json:
            print(json.dumps({**state, 'manager_running': bool(pid), 'supervisor_pid': sup}, indent=1, sort_keys=True))
        else:
            print(describe_status(state, pid, sup))
        return 0 if pid or sup else 3

    if cmd in ('run', 'pause', 'resume', 'drain', 'reload'):
        if not pid and not sipm.supervisor_pid(files):
            print(f"ERROR - the regression manager ({args.model}) is not running")
            return 1
        sipm.send(files, cmd)
        print(f"Sent '{cmd}' to the regression manager ({args.model})")
        return 0

    if cmd == 'config':
        print(json.dumps({**config, 'this_host': short_host(), 'this_role': role(config)}, indent=1))
        return 0

    if cmd == 'history':
        for h in sipm.read_history(files.history, args.n):
            print(f"{datetime.datetime.fromtimestamp(h['start']):%m/%d %H:%M:%S} {h['duration']:>6.1f}s "
                  f"{h['result']:<8} {h['reason']}: {h.get('summary', '')}")
        return 0
    return 64


if __name__ == '__main__':
    sys.exit(main())
