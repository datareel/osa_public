# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
ocacore_export: the AI trader cores' results for https://ocacore.com/ in the shared contract ocacore-site/1 (websites
repo tools/ocacore/SITE_EXPORT_CONTRACT.md). The Python DEV twin of osa_prod's cpp/osa_ops/osa_ocacore_export.cpp
(osa_prod branch ocacore-site-export-20261204, dc0c8e8): the same options, cores, numbers and exit codes. DEV never uploads:
the file goes to $OSA_DEV_DATA/ocacore/osa_cores.json (~/osa_public_data), and any other --out must be under
$OSA_DEV_DATA (osa_devdb.check_dev_write). Production's data is only read.

  python3 -m osa_sip.ocacore_export [--data DIR] [--out FILE] [--var DIR] [--config FILE] [--repo DIR] [--now T]
                                    [--cores KEY,KEY] [--print] [--list] [--list-public]

The public file (no --cores; 12/10/2026, as the C++): the rule based trader and ONE AI trader, each only under its
code name from the site config (<data>/etc/ocacore_site.json, --config): sip_rules / tam_rules / fam_rules (the
registry's production core; its book is the main root; the hold books only with the hold manager's "trader_main"),
sip_ai / tam_ai / fam_ai (the config's "ai_core"; left out with "show_ai": false). Fail closed: a core without a valid
code name (never a real core name or an AI model name) is not published. Private text guard: a trade reason that names
a real core or an AI model, quotes 8 words in a row of the AI prompts or the core presets (--repo, default $OSA_REPO
or this repo, its osa_prod/ copy too), or names a preset setting, becomes "AI trade plan" / "Rule based entry". The
internal keys (--cores only, never the public file): sip_claude_code_ai, sip_gemini_ai, tam_/fam_claude_code_ai,
tam_/fam_gemini_ai. The owner's own cores are never exported.

Without --data the production core's book is the main root's (production's, read only) and the other cores are DEV's
($OSA_DEV_DATA/cores, $OSA_DEV_DATA/etc/osa_hold_manager), as trade_status does. With --data DIR every file is read
under DIR exactly as the C++ does (the parity fixtures).
Exit: 0 written, 1 nothing could be written (or a write outside $OSA_DEV_DATA refused), 64 bad options.
"""

from __future__ import annotations

import json
import math
import os
import re
import sys
import time
from pathlib import Path

PRIVATE_CORES = ('personal', 'personal')     # the owner's cores: never in the public file


# ---- small helpers ----
def envne(k, d=''):
    v = os.environ.get(k)
    return v if v else d


def read_json(p):
    try:
        t = Path(p).read_text(errors='replace')
    except OSError:
        return None
    if not t:
        return None
    try:
        return json.loads(t)
    except ValueError:
        return None


def is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def num(v, d=0.0):
    if is_num(v):
        return float(v)
    if isinstance(v, str):
        try:
            return float(v)
        except ValueError:
            pass
    return d


def at(o, k):
    return o.get(k) if isinstance(o, dict) else None


def jnum(o, k, d=0.0):
    return num(at(o, k), d)


def jstr(o, k):
    v = at(o, k)
    return v if isinstance(v, str) else ''


def truthy(v):
    if isinstance(v, bool):
        return v
    if is_num(v):
        return v != 0
    if isinstance(v, str):
        return v != ''
    return False


def cround(v):
    """std::round: half away from zero."""
    return math.copysign(math.floor(abs(v) + 0.5), v) if math.isfinite(v) else v


def r2(v):
    return cround(v * 100.0) / 100.0


def r1(v):
    return cround(v * 10.0) / 10.0


def rpx(v):
    return cround(v * 10000.0) / 10000.0 if abs(v) < 10 else r2(v)


def rqty(v):
    return float(cround(v)) if abs(v - cround(v)) < 1e-9 else cround(v * 1e6) / 1e6


def clip(s, n):
    s = re.sub(r'[\n\r\t]', ' ', s).strip(' ')
    if len(s) <= n:
        return s
    return s[:n - 3] + '...'


def list_dir(d):
    try:
        return sorted(os.listdir(d))
    except OSError:
        return []


def is_day(s):
    return len(s) == 10 and s[4] == '-' and s[7] == '-' and s[0].isdigit()


def exists(p):
    return os.path.exists(p)


def pid_alive(pid):
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


# ---- the clock (US Eastern; the wrapper sets TZ) ----
class Now:
    def __init__(self, secs):
        self.epoch = int(secs)
        lt = time.localtime(secs)
        self.day = time.strftime('%Y-%m-%d', lt)
        self.iso = time.strftime('%Y-%m-%dT%H:%M:%S', lt)
        self.utc = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(secs))
        self.minute = lt.tm_hour * 60 + lt.tm_min


def parse_time(s):
    if s and s.isdigit():
        return int(s)
    m = re.match(r'(\d+)-(\d+)-(\d+)(?:[T ](\d+):(\d+)(?::(\d+))?)?', s)
    if not m:
        return None
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    h, mi, se = int(m.group(4) or 0), int(m.group(5) or 0), int(m.group(6) or 0)
    return int(time.mktime((y, mo, d, h, mi, se, 0, 0, -1)))


def et_iso(s):
    if len(s) >= 19:
        return s[:19]
    return s + 'T00:00:00' if is_day(s) else s


# ---- the cores this export knows ----
def _spec(key, label, model, kind, source, core, link, description):
    return dict(key=key, label=label, model=model, kind=kind, source=source, core=core, link=link,
                description=description)


SPECS = [
    # the public file (12/10/2026): the rule based trader and ONE AI trader side by side, as research, each under its
    # code name only (etc/ocacore_site.json "code_names"); "@production" = the registry's production core (its book is
    # the main root), "@ai" = the site config's "ai_core"
    _spec('sip_rules', 'SIP Rule Based Trader', 'SIP', 'rules', 'sip', '@production', '/stocks/sip/trader.php',
          'Fixed rules, no AI: trades the SIP day trade top 10 on a paper account with an entry, a stop and targets on '
          'every trade, flat by the end of the day.'),
    _spec('tam_rules', 'TAM Rule Based Trader', 'TAM', 'rules', 'tam', '@production', '/stocks/tam/',
          'Fixed rules, no AI: holds stocks from the TAM swing top 10 for days to weeks, with an entry, average-down '
          'levels, sell points and a stop. Virtual account.'),
    _spec('fam_rules', 'FAM Rule Based Trader', 'FAM', 'rules', 'fam', '@production', '/stocks/fam/',
          'Fixed rules, no AI: holds stocks from the FAM long-hold top 10 for weeks to months, with an entry, '
          'average-down levels, sell points and a stop. Virtual account.'),
    _spec('sip_ai', 'SIP AI Trader', 'SIP', 'ai', 'sip', '@ai', '/stocks/',
          'Fully AI, no fixed rules: plans its own day trades from the SIP stocks in play list, each with an entry, a '
          'stop and targets. Virtual account.'),
    _spec('tam_ai', 'TAM AI Trader', 'TAM', 'ai', 'tam', '@ai', '/stocks/tam/',
          'Fully AI, no fixed rules: holds stocks from the TAM model for days to weeks, each with its own entry, stop '
          'and targets. Virtual account.'),
    _spec('fam_ai', 'FAM AI Trader', 'FAM', 'ai', 'fam', '@ai', '/stocks/fam/',
          'Fully AI, no fixed rules: holds stocks from the FAM model for weeks, each with its own entry, stop and '
          'targets. Virtual account.'),
    # internal keys (--cores only: tests and private checks; never in the public file). The labels name the AI
    # vendor only here, as the C++ does; the public file never carries them.
    _spec('sip_claude_code_ai', 'SIP Claude AI trader', 'SIP', 'ai', 'sip', 'ai_core_a', '/stocks/',
          'Claude AI day trader on the stocks in play list: plans each trade with an entry, a stop and targets. '
          'Virtual account.'),
    _spec('sip_gemini_ai', 'SIP Gemini AI trader', 'SIP', 'ai', 'sip', 'ai_core_b', '/stocks/',
          'Gemini AI day trader on the stocks in play list: plans each trade with an entry, a stop and targets. '
          'Virtual account.'),
    _spec('tam_claude_code_ai', 'TAM Claude AI trader', 'TAM', 'ai', 'tam', 'ai_core_a', '/stocks/',
          'Claude AI swing trader on the TAM top 10: an entry range, a stop and two targets per stock, held for days '
          'to weeks. Virtual account.'),
    _spec('fam_claude_code_ai', 'FAM Claude AI trader', 'FAM', 'ai', 'fam', 'ai_core_a', '/stocks/',
          'Claude AI long hold trader on the FAM top 10: an entry range, a stop and two targets per stock, held for '
          'weeks. Virtual account.'),
    _spec('tam_gemini_ai', 'TAM Gemini AI trader', 'TAM', 'ai', 'tam', 'ai_core_b', '/stocks/',
          'Gemini AI swing trader on the TAM top 10: an entry range, a stop and two targets per stock, held for days '
          'to weeks. Virtual account.'),
    _spec('fam_gemini_ai', 'FAM Gemini AI trader', 'FAM', 'ai', 'fam', 'ai_core_b', '/stocks/',
          'Gemini AI long hold trader on the FAM top 10: an entry range, a stop and two targets per stock, held for '
          'weeks. Virtual account.'),
]
PUBLIC_KEYS = ['sip_rules', 'tam_rules', 'fam_rules', 'sip_ai', 'tam_ai', 'fam_ai']


def public_spec(sp):
    return sp['core'] in ('@production', '@ai')


def private_core(core):
    """The author's own cores: never exported, except as the production rule core under its code name."""
    return core in PRIVATE_CORES


# ---- the public site config: <data>/etc/ocacore_site.json (follow-up review W2: the C++'s guard, ported) ----
#   {"show_ai": true, "ai_core": "ai_core_a", "code_names": {"public": "phobos", "ai_core_a": "deimos"}}
# A core shows only under its code name, never its real name; a core with no valid code name is not published at all
# (fail closed); show_ai false: no AI trader in the file at all.
AI_WORDS = ('claude', 'anthropic', 'gemini', 'google ai', 'openai', 'chatgpt', 'chat gpt', 'gpt-', 'gpt4', 'gpt5',
            'sonnet', 'opus', 'haiku', 'fable', 'llama', 'mistral', 'grok', 'deepseek')
_ALNUM = re.compile(r'[A-Za-z0-9]')


class SiteConfig:
    def __init__(self):
        self.show_ai = True
        self.ai_core = ''
        self.code_names = {}
        self.production = 'public'
        self.real_names = set()


def _word_char(ch):
    return bool(_ALNUM.match(ch)) or ch == '_'


def has_word(s, w):
    """s (lower case) holds w (lower case) as a whole word."""
    if not w:
        return False
    i = s.find(w)
    while i >= 0:
        a = i == 0 or not _word_char(s[i - 1])
        b = i + len(w) >= len(s) or not _word_char(s[i + len(w)])
        if a and b:
            return True
        i = s.find(w, i + 1)
    return False


def has_ai_word(low):
    return any(w in low for w in AI_WORDS)


def code_name_ok(v, cfg):
    """A valid code name: 1-24 letters, digits, spaces, '_' or '-', starting with a letter or digit; never an AI
    model or vendor name and never a real core name."""
    if not v or len(v) > 24 or not _ALNUM.match(v[0]):
        return ''
    if not re.fullmatch(r'[A-Za-z0-9 _-]+', v):
        return ''
    low = v.lower()
    if has_ai_word(low) or any(n.lower() == low for n in cfg.real_names):
        return ''
    return v


def load_site_config(cores_dir, file):
    cfg = SiteConfig()
    reg = read_json(cores_dir + '/registry.json')
    if jstr(reg, 'production'):
        cfg.production = jstr(reg, 'production')
    cfg.real_names = {'public', cfg.production} | set(PRIVATE_CORES)
    if isinstance(at(reg, 'cores'), dict):
        cfg.real_names |= set(reg['cores'])
    for n in list_dir(cores_dir):
        if os.path.isdir(os.path.join(cores_dir, n)) and n != 'hold':
            cfg.real_names.add(n)
    for m in list_dir(cores_dir + '/hold'):
        cfg.real_names |= set(list_dir(f'{cores_dir}/hold/{m}'))
    j = read_json(file)
    if isinstance(at(j, 'show_ai'), bool):
        cfg.show_ai = j['show_ai']
    cfg.ai_core = jstr(j, 'ai_core')
    if isinstance(at(j, 'code_names'), dict):
        cfg.code_names = {k: v for k, v in j['code_names'].items() if isinstance(v, str)}
    return cfg


def code_name_of(core, cfg):
    return code_name_ok(cfg.code_names[core], cfg) if core in cfg.code_names else ''


# ---- the private text guard: the AI prompts and the core presets are private; an AI plan's free text could quote
# them (or name a real core or an AI model): such a reason becomes "AI trade plan" / "Rule based entry" ----
SHINGLE = 8


def words_of(s):
    return re.findall(r'[a-z0-9]+', s.lower())


def _shingles(text):
    w = words_of(text)
    return {' '.join(w[i:i + SHINGLE]) for i in range(len(w) - SHINGLE + 1)}


def _preset_keys(v, out):
    if isinstance(v, dict):
        for k, x in v.items():
            if '_' in k:
                out.add(k.lower())
            _preset_keys(x, out)
    elif isinstance(v, list):
        for x in v:
            _preset_keys(x, out)


def load_private_text(repo):
    """(shingles, preset keys) of the repo's prompts and presets (osa_public: also its osa_prod/ copy)."""
    sh, keys = set(), set()
    if not repo:
        return sh, keys
    for base in (repo, repo + '/osa_prod'):
        pdir = base + '/cpp/osa_trader/prompts'
        for n in list_dir(pdir):
            if n.endswith('.md'):
                try:
                    sh |= _shingles(Path(pdir, n).read_text(errors='replace'))
                except OSError:
                    pass
        try:
            presets = Path(base + '/cpp/osa_cores/core_presets.json').read_text(errors='replace')
        except OSError:
            presets = ''
        sh |= _shingles(presets)
        try:
            if presets:
                _preset_keys(json.loads(presets), keys)
        except ValueError:
            pass
    return sh, keys


def private_text(s, cfg, pt):
    low = s.lower()
    if any(has_word(low, n.lower()) for n in cfg.real_names) or any(has_word(low, k) for k in pt[1]):
        return True
    return bool(_shingles(s) & pt[0])


def guard_public_core(core, cfg, pt):
    ai = core.get('kind') == 'ai'
    for t in core.get('trades') or []:
        for k in ('reason', 'exit_reason'):
            v = jstr(t, k)
            if v and (private_text(v, cfg, pt) or has_ai_word(v.lower())):
                t[k] = ('AI trade plan' if ai else 'Rule based entry') if k == 'reason' else 'exit'


class Opts:
    def __init__(self):
        self.data = self.var = self.out = ''
        self.cores = self.hold_etc = ''          # the SIP cores' and the hold lists' roots (DEV's without --data)
        self.config = self.repo = ''
        self.now = None
        self.keys = []
        self.print = False


class Trip:
    def __init__(self):
        self.symbol = ''
        self.side = 'long'
        self.opened = self.closed = self.close_day = self.reason = self.last_day = ''
        self.exits = []
        self.qty = self.in_qty = self.in_val = self.out_qty = self.out_val = 0.0
        self.stop = 0.0
        self.targets = []
        self.fixed_pnl = None

    def pnl(self):
        if self.fixed_pnl is not None:
            return self.fixed_pnl
        basis = self.in_val / self.in_qty if self.in_qty > 0 else 0.0
        return basis * self.out_qty - self.out_val if self.side == 'short' else self.out_val - basis * self.out_qty


class Core:
    def __init__(self, spec):
        self.spec = spec
        self.mode = self.started = ''
        self.running = False
        self.status = 'active'
        self.start_cash = self.equity = self.realized = self.unrealized = self.ai_cost = 0.0
        self.has_ai = False
        self.days, self.positions, self.trades = [], [], []
        self.wins = self.losses = self.closes = self.entries = 0


def exit_kind(o):
    leg, typ, purpose = jstr(o, 'leg'), jstr(o, 'order_type'), jstr(o, 'purpose')
    if purpose == 'flatten' or 'fl' in leg:
        return 'flatten'
    if typ == 'STOP_LOSS' or leg.endswith('s') or leg.startswith('xs') or leg == 'ps' or 'xrs' in leg:
        return 'stop'
    if leg.endswith('t'):
        for ch in leg:
            if ch.isdigit():
                return 'target ' + ch
        return 'target'
    return 'exit'


def exits_text(v):
    u = []
    for k in v:
        if not u or u[-1] != k:
            u.append(k)
    return ', then '.join(u) if u else 'exit'


def cap_first(s):
    return s[0].upper() + s[1:] if s and 'a' <= s[0] <= 'z' else s


def bar_price(var, day, sym, upto_utc):
    bars = read_json(f'{var}/osa_sip/cache/bars1m/{day}/{sym}.json')
    if not isinstance(bars, list):
        return None
    px = None
    for b in bars:
        t = jstr(b, 't')
        if len(t) < 19 or t[:19] > upto_utc[:19] or not is_num(at(b, 'c')):
            continue
        px = float(b['c'])
    return px


def quotes_for(data, day, upto):
    q = {}
    try:
        lines = Path(f'{data}/screeners/sip/quotes/{day}.csv').read_text(errors='replace').split('\n')
    except OSError:
        return q
    for line in lines[1:]:
        v = line.split(',')
        if len(v) < 3 or len(v[0]) < 19 or v[0][:19] > upto:
            continue
        try:
            q[v[1]] = float(v[2])
        except ValueError:
            pass
    return q


def manager_running(state_path, o):
    s = read_json(state_path)
    paused = truthy(at(s, 'paused')) or truthy(at(s, 'stopped'))
    if not isinstance(s, dict):
        return False, paused
    now = jnum(s, 'now')
    return pid_alive(int(jnum(s, 'pid'))) and now > 0 and o.now.epoch - int(now) < 600, paused


def ai_cost_since(agent_days, since_day, until_day):
    c = 0.0
    for d in list_dir(agent_days):
        if not is_day(d) or d < since_day or d > until_day:
            continue
        try:
            lines = Path(f'{agent_days}/{d}/costs.jsonl').read_text(errors='replace').split('\n')
        except OSError:
            continue
        for line in lines:
            try:
                c += jnum(json.loads(line), 'cost_usd')
            except ValueError:
                pass
    return c


def max_drawdown(start, days, equity):
    peak, dd = start, 0.0
    for e in [jnum(d, 'equity') for d in days] + [equity]:
        peak = max(peak, e)
        dd = max(dd, peak - e)
    return dd


def finish_trades(c, closed):
    closed.sort(key=lambda t: t.closed)
    for t in closed:
        c.closes += 1
        if t.pnl() > 0:
            c.wins += 1
        else:
            c.losses += 1
    for t in closed[-50:]:
        entry = t.in_val / t.in_qty if t.in_qty > 0 else 0.0
        exitp = t.out_val / t.out_qty if t.out_qty > 0 else 0.0
        p = t.pnl()
        j = {'symbol': t.symbol, 'side': t.side, 'qty': rqty(t.in_qty), 'entry': rpx(entry), 'exit': rpx(exitp),
             'opened': et_iso(t.opened), 'closed': et_iso(t.closed), 'pnl': r2(p),
             'pnl_pct': r2(100.0 * p / (entry * t.out_qty)) if entry > 0 else 0.0}
        if t.reason:
            j['reason'] = clip(t.reason, 300)
        j['exit_reason'] = exits_text(t.exits)
        c.trades.append(j)


class PlanCache:
    def __init__(self, agent_dir=''):
        self.agent_dir = agent_dir
        self.by_day = {}

    def day(self, d):
        if d in self.by_day:
            return self.by_day[d]
        v = []
        for n in list_dir(f'{self.agent_dir}/{d}'):
            if not n.startswith('trade_plan_') or not n.endswith('.json'):
                continue
            stem = n[:-5]
            u = stem.rfind('_')
            p = read_json(f'{self.agent_dir}/{d}/{n}')
            if isinstance(p, dict):
                v.append((stem[u + 1:], p))
        v.sort(key=lambda x: x[0])
        self.by_day[d] = v
        return v

    def reason(self, d, t, ticker):
        if not self.agent_dir:
            return ''
        hms = t[11:13] + t[14:16] + t[17:19] if len(t) >= 19 else '235959'
        before = anyr = ''
        for stamp, p in self.day(d):
            es = at(p, 'entries')
            if not isinstance(es, list):
                continue
            for e in es:
                if jstr(e, 'ticker') == ticker and jstr(e, 'reason'):
                    anyr = jstr(e, 'reason')
                    if stamp <= hms:
                        before = anyr
        return before or anyr


def load_sip(c, o):
    main = c.spec['core'] == 'main'
    root = o.data if main else f"{o.cores}/{c.spec['core']}"
    if not main and not exists(root + '/core.json'):
        return False
    cj = None if main else read_json(root + '/core.json')
    c.mode = 'paper' if main else jstr(cj, 'run_mode')
    if not c.mode:
        c.mode = 'virtual'
    if c.mode not in ('virtual', 'paper', 'live'):
        c.mode = 'virtual'
    api = 'webull'
    bp = at(cj, 'broker_profiles')
    if isinstance(bp, list) and bp and isinstance(bp[0], str):
        api = bp[0]
    ldir = f'{root}/trading/{api}/{c.mode}'
    if not os.path.isdir(ldir):
        return False
    if main:
        s = read_json(o.data + '/trading/trade_settings_paper.json')
        c.start_cash = jnum(s, 'goal_base_capital', 10000.0)
        start_day = jstr(s, 'goal_start')
    else:
        a = read_json(ldir + '/account.json')
        c.start_cash = jnum(a, 'start_cash', 0.0)
        start_day = jstr(a, 'created')[:10]
    days = set()
    for n in list_dir(ldir):
        if len(n) >= 16 and is_day(n[:10]) and n[10:] in ('.jsonl', '_short.jsonl'):
            days.add(n[:10])
    for n in list_dir(ldir + '/night'):
        if len(n) == 16 and is_day(n[:10]) and n[10:] == '.jsonl':
            days.add(n[:10])
    days = sorted(days)
    if not is_day(start_day):
        start_day = days[0] if days else o.now.day
    if c.start_cash <= 0:
        c.start_cash = 10000.0
    c.started = start_day + 'T04:00:00'
    plans = PlanCache(root + '/agent' if c.spec['kind'] == 'ai' else '')

    orders = {}
    open_ = {}
    closed = []
    real_day, closes_day = {}, {}
    levels = {}
    last_ledger_day = ''
    for d in days:
        if d < start_day or d > o.now.day:
            continue
        last_ledger_day = d
        news = set()
        for path, short_book in ((f'{ldir}/{d}.jsonl', False), (f'{ldir}/{d}_short.jsonl', True),
                                 (f'{ldir}/night/{d}.jsonl', False)):
            try:
                lines = Path(path).read_text(errors='replace').split('\n')
            except OSError:
                continue
            for line in lines:
                if not line.strip(' \t\r'):
                    continue
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(r, dict):
                    continue
                ev, t, tk = jstr(r, 'event'), jstr(r, 'time'), jstr(r, 'ticker')
                if t and t[:19] > o.now.iso:
                    continue
                if ev == 'news_entry':
                    news.add(tk)
                elif ev in ('entry_mode', 'entry_levels'):
                    L = levels.setdefault(tk, {'text': '', 'stop': 0.0, 't1': 0.0, 't2': 0.0})
                    lv = at(r, 'levels')
                    parts = []
                    state = jstr(at(r, 'reads'), 'Entry_State')
                    if state:
                        parts.append(state)
                    elif jstr(r, 'entry_type'):
                        parts.append(jstr(r, 'entry_type').replace('_', ' ') + ' entry')
                    if ev == 'entry_mode' and jstr(r, 'mode'):
                        parts.append(jstr(r, 'mode') + ' size')
                    if jnum(lv, 'Reward_Risk') > 0:
                        parts.append('reward/risk %.2f' % jnum(lv, 'Reward_Risk'))
                    text = ', '.join(parts)
                    if text and (ev == 'entry_mode' or not L['text']):
                        L['text'] = cap_first(text)
                    for k, name in (('stop', 'Stop_Exit'), ('t1', 'Sell_Target_1'), ('t2', 'Sell_Target_2')):
                        if jnum(lv, name) > 0:
                            L[k] = jnum(lv, name)
                elif ev == 'placed':
                    it = at(r, 'intent')
                    if not isinstance(it, dict):
                        continue
                    it = dict(it)
                    it['_filled'] = 0.0
                    it['_short'] = short_book or jstr(it, 'side') == 'SHORT' or jstr(it, 'position_side') == 'short'
                    it['_status'] = ''
                    orders[jstr(it, 'client_order_id')] = it
                elif ev == 'status':
                    od = orders.get(jstr(r, 'client_order_id'))
                    if od is None:
                        continue
                    od['_status'] = jstr(r, 'status')
                    q, prev = jnum(r, 'filled_qty'), od['_filled']
                    if not (q > prev + 1e-9) or not is_num(at(r, 'filled_price')):
                        continue
                    dq, px = q - prev, float(r['filled_price'])
                    od['_filled'] = q
                    side, sym = jstr(od, 'side'), jstr(od, 'ticker') or tk
                    shortb = od['_short']
                    pside = 'short' if shortb else 'long'
                    opening = side != 'BUY' if shortb else side == 'BUY'
                    key = pside + '|' + sym
                    tr = open_.get(key)
                    if opening:
                        if tr is None or tr.qty <= 1e-9:
                            tr = Trip()
                            tr.symbol, tr.side, tr.opened = sym, pside, t
                            tr.reason = plans.reason(d, t, sym)
                            L = levels.get(sym)
                            if not tr.reason:
                                tr.reason = L['text'] if L else ''
                                if sym in news:
                                    tr.reason = tr.reason + ', news book' if tr.reason else 'News book entry'
                            if L:
                                tr.stop = L['stop']
                                for x in (L['t1'], L['t2']):
                                    if x > 0 and x not in tr.targets:
                                        tr.targets.append(x)
                            open_[key] = tr
                        tr.qty += dq
                        tr.in_qty += dq
                        tr.in_val += dq * px
                        tr.last_day = d
                    else:
                        if tr is None or tr.qty <= 1e-9:
                            continue
                        cq = min(dq, tr.qty)
                        tr.qty -= cq
                        tr.out_qty += cq
                        tr.out_val += cq * px
                        tr.last_day = d
                        tr.exits.append(exit_kind(od))
                        if tr.qty <= 1e-6:
                            tr.closed, tr.close_day = t, d
                            real_day[d] = real_day.get(d, 0.0) + tr.pnl()
                            closes_day[d] = closes_day.get(d, 0) + 1
                            closed.append(tr)
                            del open_[key]
                elif ev == 'adopted_carry' and not short_book:
                    key = 'long|' + tk
                    tr = open_.get(key)
                    if tr is not None and tr.qty > 1e-9:
                        tr.last_day = d
                        continue
                    sh, m = jnum(r, 'shares'), jnum(r, 'mark', jnum(r, 'avg_cost'))
                    if sh <= 0 or m <= 0:
                        open_.pop(key, None)
                        continue
                    tr = Trip()
                    tr.symbol, tr.opened, tr.qty, tr.in_qty, tr.in_val, tr.last_day = tk, t, sh, sh, sh * m, d
                    tr.reason = 'Carried from the day before the start'
                    open_[key] = tr
    for _cid, od in sorted(orders.items()):     # the C++ walks its std::map in key order
        if od.get('_status') in ('CANCELLED', 'FILLED', 'REJECTED', 'EXPIRED'):
            continue
        tr = open_.get(('short' if od['_short'] else 'long') + '|' + jstr(od, 'ticker'))
        if tr is None or tr.qty <= 1e-9:
            continue
        k = exit_kind(od)
        if k == 'stop' and jnum(od, 'stop_price') > 0:
            tr.stop = jnum(od, 'stop_price')
        elif k == 'stop' and jnum(od, 'limit_price') > 0 and jstr(od, 'order_type') != 'LIMIT':
            tr.stop = jnum(od, 'limit_price')
        elif k.startswith('target') and jnum(od, 'limit_price') > 0:
            x = jnum(od, 'limit_price')
            if x not in tr.targets:
                tr.targets.append(x)
    finish_trades(c, closed)
    c.realized += sum(real_day[d] for d in sorted(real_day))
    q, q_loaded = {}, False
    var = o.var if main else root + '/var'
    for key in sorted(open_):
        tr = open_[key]
        if tr.qty <= 1e-9 or not last_ledger_day or tr.last_day != last_ledger_day:
            continue
        avg = tr.in_val / tr.in_qty
        px = bar_price(var, o.now.day, tr.symbol, o.now.utc)
        if px is None:
            px = bar_price(o.var, o.now.day, tr.symbol, o.now.utc)
        if px is None:
            if not q_loaded:
                q, q_loaded = quotes_for(o.data, o.now.day, o.now.iso), True
            px = q.get(tr.symbol, avg)
        part = tr.pnl() if tr.out_qty > 0 else 0.0
        c.realized += part
        un = tr.qty * (avg - px) if tr.side == 'short' else tr.qty * (px - avg)
        c.unrealized += un
        p = {'symbol': tr.symbol, 'side': tr.side, 'qty': rqty(tr.qty), 'entry': rpx(avg), 'mark': rpx(px),
             'unrealized': r2(un), 'unrealized_pct': r2(100.0 * un / (avg * tr.qty)) if avg > 0 else 0.0,
             'opened': et_iso(tr.opened)}
        if tr.stop > 0:
            p['stop'] = rpx(tr.stop)
        tg = sorted(tr.targets, reverse=tr.side == 'short')
        p['targets'] = [rpx(x) for x in tg[:5]]
        c.positions.append(p)
        c.entries += 1
    c.entries += c.closes
    cum = 0.0
    for d in days:
        if d < start_day or d >= o.now.day:
            continue
        rd = real_day.get(d, 0.0)
        cum += rd
        c.days.append({'date': d, 'equity': r2(c.start_cash + cum), 'realized': r2(rd), 'pnl': r2(rd),
                       'trades': closes_day.get(d, 0)})
    c.equity = c.start_cash + c.realized + c.unrealized
    c.running, paused = manager_running(f'{var}/osa_sip_trader_manager/{c.mode}/state.json', o)
    if c.spec['kind'] == 'ai':
        c.has_ai = True
        c.ai_cost = ai_cost_since(root + '/agent', start_day, o.now.day)
        enabled = truthy(at(at(cj, 'agent'), 'enabled'))
        if exists(root + '/agent/KILL') or not enabled:
            c.status, c.running = 'stopped', False
    if c.status == 'active' and paused:
        c.status, c.running = 'paused', False
    if c.status == 'active' and not c.running:
        c.status = 'stopped'
    return True


def hold_plan_entry(agent_dir, plan_id, ticker):
    u = plan_id.rfind('-')
    if not plan_id.startswith('ai-') or u < 0 or len(plan_id) < u + 16:
        return None
    stamp = plan_id[u + 1:]
    if len(stamp) != 15 or stamp[8] != '_':
        return None
    day = f'{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]}'
    p = read_json(f'{agent_dir}/{day}/trade_plan_{stamp}.json')
    es = at(p, 'entries')
    for e in es if isinstance(es, list) else []:
        if jstr(e, 'ticker') == ticker:
            return e
    return None


def hold_exit_reason(why):
    w = why.lower()
    if 'stop' in w:
        return 'stop'
    if 'target 2' in w or 'target2' in w:
        return 'target 2'
    if 'target 1' in w or 'target1' in w:
        return 'target 1'
    if 'target' in w:
        return 'target'
    if 'max hold' in w or 'time' in w or 'expired' in w:
        return 'time exit'
    if 'manual' in w:
        return 'manual'
    return clip(why, 80) if why else 'exit'


_CLOSES = {}


def daily_close(data, ticker, day):
    if ticker not in _CLOSES:
        m = {}
        d = f'{data}/all_stocks/{ticker}'
        newest = ''
        for n in list_dir(d):
            if n.startswith(ticker + '_bars_') and n.endswith('.csv'):
                newest = n
        if newest:
            try:
                lines = Path(f'{d}/{newest}').read_text(errors='replace').split('\n')
            except OSError:
                lines = []
            for line in lines[1:]:
                if len(line) < 10 or not is_day(line[:10]):
                    continue
                v = line.split(',')
                if len(v) >= 7:
                    try:
                        m[v[0]] = float(v[6])
                    except ValueError:
                        pass
        _CLOSES[ticker] = m
    best = 0.0
    for k in sorted(_CLOSES[ticker]):
        if k <= day:
            best = _CLOSES[ticker][k]
    return best


def load_hold(c, o):
    m = c.spec['source']
    # the production core's hold book is the main root (hold manager core "main"; its own virtual_<model> account)
    prod = c.spec['core'] == 'main'
    d0 = o.data if prod else f"{o.cores}/hold/{m}/{c.spec['core']}"
    cfg = read_json(f'{o.hold_etc}/osa_hold_manager/{m}.json')
    c.mode = jstr(cfg, 'trader_mode') or 'virtual'
    if c.mode != 'virtual':         # holds trade virtual only
        return False
    if prod and at(cfg, 'trader_main') is not True:      # the production hold trader is off
        return False
    mdir = f'{d0}/trading/webull/{c.mode}'
    acct = read_json(f'{o.data}/trading/webull/virtual_{m}/account.json' if prod else mdir + '/account.json')
    if not isinstance(acct, dict):
        return False
    book = read_json(f'{mdir}/hold_{m}/book.json')
    agent = f'{d0}/agent/hold_{m}'
    c.start_cash = jnum(acct, 'start_cash', 0.0)
    start_day = jstr(book, 'start_day')
    if not is_day(start_day):
        start_day = jstr(acct, 'created')[:10]
    if not is_day(start_day):
        start_day = o.now.day
    created = jstr(acct, 'created')
    c.started = et_iso(created) if len(created) >= 19 and created[:10] == start_day else start_day + 'T09:30:00'
    unsettled = sum(jnum(u, 'amount') for u in acct.get('unsettled') or [] if isinstance(u, dict)) \
        if isinstance(acct.get('unsettled'), list) else 0.0
    last = at(acct, 'last')
    bpos = at(book, 'positions') if isinstance(at(book, 'positions'), dict) else {}

    def book_pos(t):
        best = None
        for _k, v in sorted(bpos.items()):
            if jstr(v, 'ticker') == t and jstr(v, 'status') == 'open':
                best = v
        return best

    mv = 0.0
    for pass_ in (0, 1):
        ps = at(acct, 'positions' if pass_ == 0 else 'shorts')
        if not isinstance(ps, dict):
            continue
        for t, pv in sorted(ps.items()):
            sh = jnum(pv, 'shares')
            if sh <= 0:
                continue
            basis = jnum(pv, 'cost') if pass_ == 0 else jnum(pv, 'proceeds', jnum(pv, 'cost'))
            avg = basis / sh
            px = jnum(last, t, avg)
            un = sh * px - basis if pass_ == 0 else basis - sh * px
            mv += sh * px if pass_ == 0 else -sh * px
            bp = book_pos(t)
            p = {'symbol': t, 'side': 'long' if pass_ == 0 else 'short', 'qty': rqty(sh), 'entry': rpx(avg),
                 'mark': rpx(px), 'unrealized': r2(un), 'unrealized_pct': r2(100.0 * un / basis) if basis > 0 else 0.0}
            if jnum(bp, 'stop') > 0:
                p['stop'] = rpx(jnum(bp, 'stop'))
            tg = []
            pe = hold_plan_entry(agent, jstr(bp, 'plan_id'), t)
            if isinstance(at(pe, 'targets'), list):
                tg = [num(x) for x in pe['targets'] if num(x) > 0]
            if not tg and isinstance(at(bp, 'orders'), dict):
                for _k, ov in sorted(bp['orders'].items()):
                    leg = jstr(ov, 'leg')
                    if leg.endswith('t') and jnum(ov, 'limit') > 0 and jnum(ov, 'limit') not in tg:
                        tg.append(jnum(ov, 'limit'))
            p['targets'] = [rpx(x) for x in sorted(tg)[:5]]
            opened = jstr(bp, 'entered') or jstr(bp, 'adopted')
            if opened:
                p['opened'] = et_iso(opened)
            c.positions.append(p)
            c.unrealized += un
            c.entries += 1
    c.equity = jnum(acct, 'cash') + unsettled + mv
    closed = []
    realized_closed = 0.0
    for x in at(book, 'closed') if isinstance(at(book, 'closed'), list) else []:
        cost, proceeds = jnum(x, 'cost'), jnum(x, 'proceeds')
        bq = sq = 0.0
        if isinstance(at(x, 'orders'), dict):
            for _k, ov in sorted(x['orders'].items()):
                if jstr(ov, 'side') == 'BUY':
                    bq += jnum(ov, 'filled_qty')
                else:
                    sq += jnum(ov, 'filled_qty')
        if cost <= 0 and bq <= 0:
            continue
        rz = jnum(x, 'realized') if is_num(at(x, 'realized')) else proceeds - cost
        realized_closed += rz
        tr = Trip()
        tr.symbol = jstr(x, 'ticker')
        tr.side = jstr(x, 'side') or 'long'
        if bq <= 0:
            bq = jnum(x, 'bought_shares', jnum(x, 'sells_for'))
        if sq <= 0:
            sq = bq
        tr.in_qty = bq if bq > 0 else 1.0
        tr.in_val, tr.out_qty, tr.out_val = cost, (sq if sq > 0 else tr.in_qty), proceeds
        if tr.side == 'short':
            tr.in_val, tr.out_val = proceeds, cost
        tr.opened = jstr(x, 'entered') or jstr(x, 'adopted')
        tr.closed = jstr(x, 'closed')
        tr.reason = jstr(hold_plan_entry(agent, jstr(x, 'plan_id'), tr.symbol), 'reason')
        tr.exits = [hold_exit_reason(jstr(x, 'close_reason'))]
        tr.fixed_pnl = rz
        closed.append(tr)
    finish_trades(c, closed)
    realized_open = sum(jnum(v, 'realized') for v in bpos.values() if jstr(v, 'status') == 'open')
    c.realized = realized_closed + realized_open
    c.entries += c.closes
    days = [n[:10] for n in list_dir(f'{mdir}/hold_{m}') if len(n) == 16 and is_day(n[:10]) and n[10:] == '.jsonl']
    plans = []

    def add_plan(x):
        fills = []
        if isinstance(at(x, 'orders'), dict):
            for _k, ov in sorted(x['orders'].items()):
                fq, fp = jnum(ov, 'filled_qty'), jnum(ov, 'filled_price')
                if fq > 0 and fp > 0:
                    fills.append((jstr(ov, 'day'), jstr(ov, 'side') == 'BUY', fq, fp))
        if fills:
            plans.append((jstr(x, 'ticker'), jstr(x, 'side') == 'short', fills))

    for _k, v in sorted(bpos.items()):
        add_plan(v)
    for x in at(book, 'closed') if isinstance(at(book, 'closed'), list) else []:
        add_plan(x)
    for d in days:
        if d < start_day or d >= o.now.day:
            continue
        real = unreal = 0.0
        for ticker, shrt, fills in plans:
            inq = inv = outq = outv = 0.0
            for fday, buy, fq, fp in fills:
                if not fday or fday > d:
                    continue
                if (not buy) if shrt else buy:
                    inq += fq
                    inv += fq * fp
                else:
                    outq += fq
                    outv += fq * fp
            if inq <= 0:
                continue
            avg, held = inv / inq, inq - outq
            real += avg * outq - outv if shrt else outv - avg * outq
            if held > 1e-9:
                cl = daily_close(o.data, ticker, d)
                if cl <= 0:
                    cl = avg
                unreal += held * (avg - cl) if shrt else held * (cl - avg)
        c.days.append({'date': d, 'equity': r2(c.start_cash + real + unreal), 'realized': r2(real),
                       'unrealized': r2(unreal)})
    cores = at(cfg, 'cores')
    listed = isinstance(cores, list) and c.spec['core'] in [x for x in cores if isinstance(x, str)]
    running, paused = manager_running(f'{o.var}/osa_hold_manager/{m}/state.json', o)
    c.running = listed and running
    c.has_ai = c.spec['kind'] == 'ai'
    if c.has_ai:
        c.ai_cost = ai_cost_since(agent, start_day, o.now.day)
    if not listed or exists(d0 + '/agent/KILL'):
        c.status, c.running = 'stopped', False
    elif paused:
        c.status, c.running = 'paused', False
    elif not c.running:
        c.status = 'stopped'
    return True


def core_json(c):
    pnl = c.equity - c.start_cash
    prev = jnum(c.days[-1], 'equity') if c.days else c.start_cash
    s = {'equity': r2(c.equity), 'pnl': r2(pnl), 'realized': r2(c.realized), 'unrealized': r2(c.unrealized),
         'today_pnl': r2(c.equity - prev), 'win_rate': r1(100.0 * c.wins / c.closes) if c.closes else None,
         'wins': c.wins, 'losses': c.losses, 'closes': c.closes, 'entries': c.entries,
         'max_drawdown': r2(max_drawdown(c.start_cash, c.days, c.equity)), 'fees': 0}
    if c.has_ai:
        s['ai_cost'] = r2(c.ai_cost)
        s['net_after_ai'] = r2(pnl - c.ai_cost)
    days = c.days[-400:]
    sp = c.spec
    return {'key': sp['key'], 'label': sp['label'], 'model': sp['model'], 'kind': sp['kind'], 'mode': c.mode,
            'status': c.status, 'running': c.running, 'description': sp['description'], 'currency': 'USD',
            'starting_cash': r2(c.start_cash), 'started': c.started, 'link': sp['link'], 'score': s, 'days': days,
            'positions': c.positions, 'trades': c.trades}


def usage(rc):
    (sys.stderr if rc else sys.stdout).write('usage: osa_ocacore_export [--data DIR] [--out FILE] [--var DIR] [--config FILE] '
                                             '[--repo DIR] [--now T] [--cores KEY,KEY] [--print] [--list] [--list-public]\n')
    return rc


def dump(j):
    """nlohmann dump(1) of a std::map json: sorted keys, one-space indent."""
    return json.dumps(j, indent=1, sort_keys=True, ensure_ascii=False)


def write_atomic(p, body):
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(str(p) + '.tmp')
    try:
        tmp.write_text(body)
        os.replace(tmp, p)
        return True
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass
        return False


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    o = Opts()
    now_s = cores_s = ''
    cores_given = False
    list_public = False
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ('--data', '--out', '--var', '--now', '--cores', '--config', '--repo'):
            if i + 1 >= len(argv):
                return usage(64)
            v = argv[i + 1]
            i += 1
            if a == '--data':
                o.data = v
            elif a == '--out':
                o.out = v
            elif a == '--var':
                o.var = v
            elif a == '--now':
                now_s = v
            elif a == '--config':
                o.config = v
            elif a == '--repo':
                o.repo = v
            else:
                cores_s = v
                cores_given = True
        elif a == '--print':
            o.print = True
        elif a == '--list':
            for s in SPECS:
                print(s['key'] + '\t' + s['label'])
            return 0
        elif a == '--list-public':
            list_public = True
        elif a in ('-h', '--help'):
            return usage(0)
        else:
            sys.stderr.write('osa_ocacore_export: unknown option ' + a + '\n')
            return usage(64)
        i += 1
    given = bool(o.data)
    if not o.data:
        o.data = envne('OSA_DATA', envne('OSAdata', envne('HOME', '.') + '/osa_data'))
    if not o.var:
        o.var = o.data + '/var'
    dev = os.path.expanduser(envne('OSA_DEV_DATA', envne('HOME', '.') + '/osa_public_data'))
    if given:       # the C++'s folders, under --data (the parity fixtures)
        o.cores, o.hold_etc = o.data + '/cores', o.data + '/etc'
    else:           # DEV's cores and hold lists (12/04/2026), never production's
        o.cores, o.hold_etc = dev + '/cores', dev + '/etc'
    if not o.out:
        o.out = dev + '/ocacore/osa_cores.json'
    if not o.config:            # the code names: this root's etc (DEV's without --data), else the main root's (read)
        o.config = o.hold_etc + '/ocacore_site.json'
        if not given and not exists(o.config):
            o.config = o.data + '/etc/ocacore_site.json'
    if not o.repo:
        o.repo = envne('OSA_REPO') or str(Path(__file__).resolve().parents[3])
    cfg = load_site_config(o.cores, o.config)
    if list_public:     # the public keys this config publishes
        for k in PUBLIC_KEYS:
            sp = next(x for x in SPECS if x['key'] == k)
            if sp['core'] != '@ai' or cfg.show_ai:
                print(k)
        return 0
    now_e = int(time.time())
    if now_s:
        t = parse_time(now_s)
        if t is None:
            sys.stderr.write('osa_ocacore_export: bad --now ' + now_s + '\n')
            return 64
        now_e = t
    o.now = Now(now_e)
    keys = [s['key'] for s in SPECS]
    # a given --cores is the whole set, even when empty (as the C++, review 12/10 F1: the wrapper's hide list that
    # hides every public core passes --cores "" and the file is written with no core; an empty set meant all of them)
    if cores_given:
        o.keys = [k for k in cores_s.split(',') if k]
        for k in o.keys:
            if k not in keys:
                sys.stderr.write('osa_ocacore_export: unknown core ' + k + ' (--list)\n')
                return 64
    else:
        o.keys = list(PUBLIC_KEYS)
    pt = load_private_text(o.repo)
    cores, skipped, withheld = [], [], []
    for k in o.keys:
        sp = next(s for s in SPECS if s['key'] == k)
        c = Core(dict(sp))
        code = ''
        if public_spec(sp):
            # a public trader: its real core, its code name (fail closed: no code name, not published)
            if sp['core'] == '@production':
                real = cfg.production
                pm = read_json(f'{o.cores}/{real}/core.json')
                if truthy(at(at(pm, 'agent'), 'enabled')):
                    withheld.append(k + ' (production core is an AI core)')
                    continue
                c.spec['core'] = 'main'              # the production core's book is the main root
            else:
                if not cfg.show_ai:
                    withheld.append(k + ' (show_ai off)')
                    continue
                real = cfg.ai_core
                if not real:
                    withheld.append(k + ' (no ai_core)')
                    continue
                if real == cfg.production or private_core(real):
                    withheld.append(k + ' (ai_core not allowed)')
                    continue
                c.spec['core'] = real
            code = code_name_of(real, cfg)
            if not code:
                withheld.append(k + ' (no code name)')
                continue
        elif private_core(sp['core']):
            continue
        ok = load_sip(c, o) if c.spec['source'] == 'sip' else load_hold(c, o)
        if not ok:
            skipped.append(k)
            continue
        if len(cores) >= 12:
            break
        cj = core_json(c)
        if public_spec(sp):
            cj['code_name'] = code
            guard_public_core(cj, cfg, pt)
        cores.append(cj)
    out = {'schema': 'ocacore-site/1', 'project': 'osa', 'generated_utc': o.now.utc, 'generated_epoch': o.now.epoch,
           'public_names': True, 'show_ai': cfg.show_ai, 'cores': cores}
    body = dump(out) + '\n'
    if o.print:
        sys.stdout.write(body)
        return 0
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    try:
        from osa_devdb import check_dev_write, DevWriteRefused
        try:
            check_dev_write(o.out)
        except DevWriteRefused as e:
            sys.stderr.write('osa_ocacore_export: REFUSED ' + str(e) + '\n')
            return 1
    except ImportError:
        if not os.path.realpath(o.out).startswith(os.path.realpath(dev) + os.sep):
            sys.stderr.write(f'osa_ocacore_export: REFUSED {o.out}: a DEV twin writes only under {dev}\n')
            return 1
    if not write_atomic(o.out, body):
        sys.stderr.write('osa_ocacore_export: cannot write ' + o.out + '\n')
        return 1
    msg = f'osa_ocacore_export: {len(cores)} cores -> {o.out} ({len(body.encode())} bytes)'
    if skipped:
        msg += '; no data for ' + ' '.join(skipped)
    if withheld:
        msg += '; not published: ' + ' '.join(withheld)
    print(msg)
    return 0


if __name__ == '__main__':
    sys.exit(main())
