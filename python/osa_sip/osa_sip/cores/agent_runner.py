# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Runs the Claude_AI core's agent at one decision point (automate/osa_core_agent.sh run --core NAME --point P):
writes the point's context (agent.build_context / write_context), asks the agent through the core's backend,
and checks that a decision file appeared (the core reads it, with the limits and the fallback, in agent.read).

Backends (core.json "agent": {"backend": ...}; the model name lives there only, never in the code):
  claude_code  (default) headless `claude -p` with the prompt file of the point (cores/prompts/<point>.md),
               run in the day's agent folder with its tools restricted to reading that folder and writing the
               one decision file, no MCP servers, a time limit; its output goes to agent/<day>/runs.log
  api          the Anthropic Python SDK: one request (the prompt as the system prompt, the context as the user
               message), the JSON reply written as the decision file. The key comes only from ANTHROPIC_API_KEY
               (the encrypted secrets store: automate/drsecrets.sh anthropic), never from argv, settings, files or
               logs; a plaintext key file is refused (plain_keys.py). Built and tested with a fake client; off
               unless the core's config names it.
  command      (11/24) any other AI agent's CLI: agent.command is its argv, with {prompt}, {context_file},
               {decision_file} and {folder} filled in; run like claude_code (in the day's agent folder, no shell,
               a time limit, runs.log). agent.reply 'file' (default: the agent writes the decision file) or 'stdout'
               (its stdout is the decision JSON). With agent.auth 'api_key' the key (agent.key_env, from the
               encrypted secrets store) is handed to it in its key_env environment variable only; with 'cli' the
               tool uses its own login.
The files (12/04/2026): every context, decision, runs.log and costs.jsonl is in DEV's root of the core
(agent.agent_root: $OSA_DEV_DATA/cores/<name>, $OSA_DEV_DATA for the production core), never under production's main
root. So DEV's agent inputs (python/osa_agents/agent_inputs.py, run by automate/osa_core_agent.sh before the agent: news
by ticker, the report card, the shared lessons, candidates, ...), written to <DEV root of the core>/agent/<day>/inputs,
are in the day's agent folder itself, inputs/, as in production: the claude_code and command backends, which read only
that folder, read them there, and the api backend gets the same files in its message (inputs_text).
Nothing here schedules anything: the scheduled job (a crontab template, not installed) or the owner runs it.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

from . import agent, plain_keys, registry

PROMPTS = Path(__file__).resolve().parent / 'prompts'
KEY_FILE = plain_keys.old_default_file('ANTHROPIC_API_KEY')     # the OLD default plain file: refused, never read


class AgentRunError(Exception):
    pass


def prompts_dir() -> Path:
    """The prompts folder: cores/prompts here (generic examples in the public source; OSA's own prompt policies are
    private, personal 12/09), or the folder OSA_AGENT_PROMPTS names (as the C++ runner's)."""
    return Path(os.environ['OSA_AGENT_PROMPTS']) if os.environ.get('OSA_AGENT_PROMPTS') else PROMPTS


def prompt_text(point: str) -> str:
    return (prompts_dir() / f"{point}.md").read_text()


DEFAULT_KEY_ENV = 'ANTHROPIC_API_KEY'


def key_args(cfg: dict | None) -> dict:
    """api_key's arguments for an agent config's own key (agent.key_env) and a configured agent.key_file (refused)."""
    cfg = cfg or {}
    out = {}
    if cfg.get('key_file'):
        out['configured_key_file'] = cfg['key_file']
    if cfg.get('key_env'):
        out['key_env'] = cfg['key_env']
    return out


def api_key(env=None, key_file: Path = KEY_FILE, *, key_env: str = DEFAULT_KEY_ENV, configured_key_file: str = '') -> str:
    """The key from the key_env variable only (the encrypted secrets store, automate/drsecrets.sh). 12/10/2026, no
    plaintext keys: a configured agent.key_file, or the old default file (key_file: ~/.config/osa/<key_env in lower
    case>), is refused with the migration command, never read. Raises AgentRunError otherwise (never logs the key)."""
    env = os.environ if env is None else env
    if key_file is KEY_FILE and key_env != DEFAULT_KEY_ENV:
        key_file = plain_keys.old_default_file(key_env)
    why = plain_keys.refusal(key_env, configured_key_file, key_file)
    if why:
        raise AgentRunError(why)
    key = (env.get(key_env) or '').strip()
    if not key:
        raise AgentRunError(plain_keys.no_key(key_env))
    return key


def claude_code_argv(cfg: dict, prompt: str, context_name: str, decision_name: str, claude: str = 'claude',
                     folder: str = '.') -> list:
    """The headless run: its tools limited to reading the day's agent folder and writing the one decision file.
    The permission rules take absolute paths ('//' + the path): a './' rule does not match outside a project."""
    folder = os.path.abspath(folder)
    argv = [claude, '-p', f"{prompt}\n\nThe context file is {folder}/{context_name}. Write your decision as JSON "
                          f"to {folder}/{decision_name} and nothing else.",
            '--output-format', 'json', '--strict-mcp-config',
            # file-edit rules (Edit) cover Write too: allow the one file, never deny Edit wholesale
            '--allowedTools', f"Read(/{folder}/**)", f"Edit(/{folder}/{decision_name})",
            f"Write(/{folder}/{decision_name})",
            '--disallowedTools', 'Bash', 'WebFetch', 'WebSearch', 'NotebookEdit']
    if cfg.get('model'):
        argv += ['--model', cfg['model']]
    return argv


def stdout_cost(text: str):
    """The run's cost a CLI reports on its JSON stdout (Claude Code: total_cost_usd, API-equivalent dollars), else
    None."""
    try:
        doc = json.loads(text or '')
    except ValueError:
        return None
    v = doc.get('total_cost_usd') if isinstance(doc, dict) else None
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def costs_path(folder) -> Path:
    return Path(folder) / 'costs.jsonl'


def cost_today(folder) -> float:
    """The day's AI cost so far: the sum of costs.jsonl in the day's agent folder."""
    total = 0.0
    try:
        lines = costs_path(folder).read_text().splitlines()
    except OSError:
        return 0.0
    for line in lines:
        try:
            v = json.loads(line).get('cost_usd')
        except (ValueError, AttributeError):
            continue
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            total += float(v)
    return total


def cost_cap(cfg: dict, folder) -> str:
    """'' unless agent.max_cost_usd_per_day is set and the day's runs reached it (then why)."""
    cap = cfg.get('max_cost_usd_per_day')
    if isinstance(cap, bool) or not isinstance(cap, (int, float)) or cap <= 0:
        return ''
    spent = cost_today(folder)
    return f"daily AI cost cap ${cap:g} reached (${spent:.2f} today)" if spent >= cap else ''


def record_cost(folder, point: str, out: dict) -> None:
    """One line in the day's costs.jsonl for a run that reported its cost (the scoreboard nets it from the P&L)."""
    if out.get('cost_usd') is None:
        return
    try:
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        with open(costs_path(folder), 'a') as f:
            f.write(json.dumps({'time': datetime.datetime.now().isoformat(timespec='seconds'), 'point': point,
                                'backend': out.get('backend'), 'cost_usd': out['cost_usd']}) + '\n')
    except OSError:
        pass


def run_claude_code(cfg: dict, prompt: str, context: Path, decision: Path, runner=None, claude='claude') -> dict:
    argv = claude_code_argv(cfg, prompt, context.name, decision.name, claude, str(context.parent))
    runner = runner or (lambda a, cwd, timeout: subprocess.run(a, cwd=cwd, capture_output=True, text=True,
                                                               timeout=timeout, stdin=subprocess.DEVNULL))
    try:
        r = runner(argv, str(context.parent), cfg.get('timeout_sec', 300))
    except subprocess.TimeoutExpired:
        return {'backend': 'claude_code', 'ok': False, 'why': f"timed out after {cfg.get('timeout_sec')}s"}
    with open(context.parent / 'runs.log', 'a') as log:
        log.write(json.dumps({'time': datetime.datetime.now().isoformat(timespec='seconds'), 'rc': r.returncode,
                              'context': context.name, 'stdout': (r.stdout or '')[-4000:],
                              'stderr': (r.stderr or '')[-2000:]}) + '\n')
    out = {'backend': 'claude_code', 'ok': r.returncode == 0, 'rc': r.returncode}
    cost = stdout_cost(r.stdout)
    if cost is not None:
        out['cost_usd'] = cost
    return out


PLACEHOLDERS = ('{prompt}', '{context_file}', '{decision_file}', '{folder}')


def command_argv(cfg: dict, prompt: str, context: Path, decision: Path) -> list:
    """agent.command with its placeholders filled in (plain text replacement, no shell)."""
    folder = str(context.parent.resolve())
    ctx, dec = f"{folder}/{context.name}", f"{folder}/{decision.name}"
    if cfg.get('reply', 'file') == 'stdout':
        full = f"{prompt}\n\nThe context file is {ctx}. Answer with the decision JSON only, on standard output."
    else:
        full = f"{prompt}\n\nThe context file is {ctx}. Write your decision as JSON to {dec} and nothing else."
    values = dict(zip(PLACEHOLDERS, (full, ctx, dec, folder)))
    out = []
    for a in cfg.get('command') or []:
        for k, v in values.items():
            a = a.replace(k, v)
        out.append(a)
    if not out:
        raise AgentRunError('the command backend needs "command" (its argv) in the core\'s agent config')
    return out


def decision_text(text: str) -> str:
    """A reply's JSON: stripped, and out of a ``` fence."""
    text = (text or '').strip()
    if text.startswith('```'):
        text = text.strip('`').split('\n', 1)[-1].rsplit('```', 1)[0]
    return text


def run_command(cfg: dict, prompt: str, context: Path, decision: Path, runner=None, env=None) -> dict:
    argv = command_argv(cfg, prompt, context, decision)
    child_env = dict(os.environ if env is None else env)
    if cfg.get('auth', 'api_key') == 'api_key':
        child_env[cfg.get('key_env') or DEFAULT_KEY_ENV] = api_key(child_env, **key_args(cfg))
    runner = runner or (lambda a, cwd, timeout, e: subprocess.run(a, cwd=cwd, capture_output=True, text=True,
                                                                  timeout=timeout, stdin=subprocess.DEVNULL, env=e))
    try:
        r = runner(argv, str(context.parent), cfg.get('timeout_sec', 300), child_env)
    except subprocess.TimeoutExpired:
        return {'backend': 'command', 'ok': False, 'why': f"timed out after {cfg.get('timeout_sec')}s"}
    with open(context.parent / 'runs.log', 'a') as log:
        log.write(json.dumps({'time': datetime.datetime.now().isoformat(timespec='seconds'), 'rc': r.returncode,
                              'context': context.name, 'stdout': (r.stdout or '')[-4000:],
                              'stderr': (r.stderr or '')[-2000:]}) + '\n')
    if r.returncode == 0 and cfg.get('reply', 'file') == 'stdout':
        try:
            doc = json.loads(decision_text(r.stdout))
        except ValueError as error:
            return {'backend': 'command', 'ok': False, 'why': f"not JSON: {error}"}
        agent._atomic_json(decision, doc)
    out = {'backend': 'command', 'ok': r.returncode == 0, 'rc': r.returncode}
    cost = stdout_cost(r.stdout) if cfg.get('reply', 'file') != 'stdout' else None
    if cost is not None:
        out['cost_usd'] = cost
    return out


def inputs_text(context: Path) -> str:
    """The judgment inputs next to the context (agent/<day>/inputs/: the learning database, the driver scores, hot
    news, the forecast cone, the market state, the bounce list), each one not empty, in name order, so the api backend
    sees what the claude_code agent reads (11/24: the same test for both)."""
    out = ''
    folder = context.parent / 'inputs'
    if folder.is_dir():
        for p in sorted(x for x in folder.iterdir() if x.is_file()):
            text = p.read_text()
            if text.strip():
                out += f"\n\nInput inputs/{p.name}:\n{text}"
    # DEV's agent inputs (python/osa_agents/agent_inputs.py, osa_prod's agent_inputs twin; DEV root's
    # etc/agent_inputs.on): <DEV root of the core>/agent/<day>/inputs, after the core's own. Since 12/04/2026 the
    # context is in DEV's root too, so that is the same folder (read once, above)
    dev = agent.dev_inputs_dir(context.parent.parent.parent, context.parent.name)
    if dev.is_dir() and dev.resolve() != folder.resolve():
        for p in sorted(x for x in dev.iterdir() if x.is_file() and x.name != 'README.txt'):
            text = p.read_text()
            if text.strip():
                out += f"\n\nInput dev_inputs/{p.name}:\n{text}"
    return out


def run_api(cfg: dict, prompt: str, context: Path, decision: Path, client=None, env=None) -> dict:
    if not cfg.get('model'):
        raise AgentRunError('the api backend needs "model" in the core\'s agent config')
    if client is None:
        import anthropic                    # only when the api backend is used
        client = anthropic.Anthropic(api_key=api_key(env, **key_args(cfg)))
    response = client.messages.create(
        model=cfg['model'], max_tokens=16000, system=prompt,
        messages=[{'role': 'user', 'content': "Context (JSON):\n" + context.read_text() + inputs_text(context) +
                   "\n\nAnswer with the decision JSON only."}])
    if getattr(response, 'stop_reason', None) == 'refusal':
        return {'backend': 'api', 'ok': False, 'why': 'refused'}
    text = ''.join(b.text for b in response.content if getattr(b, 'type', '') == 'text').strip()
    if text.startswith('```'):
        text = text.strip('`').split('\n', 1)[-1].rsplit('```', 1)[0]
    try:
        doc = json.loads(text)
    except ValueError as error:
        return {'backend': 'api', 'ok': False, 'why': f"not JSON: {error}"}
    agent._atomic_json(decision, doc)
    out = {'backend': 'api', 'ok': True}
    cost = api_cost(cfg, getattr(response, 'usage', None))
    if cost is not None:
        out['cost_usd'] = cost
    return out


def api_cost(cfg: dict, usage):
    """The api backend's cost from the reply's token counts at agent.price_usd_per_mtok {"in", "out"} (cache reads
    at a tenth of "in", cache writes at twice it), else None."""
    price = cfg.get('price_usd_per_mtok')
    if not isinstance(price, dict) or usage is None:
        return None
    try:
        pin, pout = float(price['in']), float(price['out'])
    except (KeyError, TypeError, ValueError):
        return None

    def n(k):
        v = getattr(usage, k, None)
        return v if isinstance(v, int) and not isinstance(v, bool) else 0
    return round((n('input_tokens') * pin + n('cache_read_input_tokens') * pin / 10 +
                  n('cache_creation_input_tokens') * pin * 2 + n('output_tokens') * pout) / 1e6, 6)


def run(core: registry.Core, point: str, now: datetime.datetime | None = None, key: str | None = None,
        settings=None, claude_runner=None, api_client=None, env=None, command_runner=None) -> dict:
    """One decision point: the context, the backend, and what the core then reads (applied or fallback)."""
    cfg = agent.agent_config(core.manifest)
    if not cfg['enabled']:
        raise AgentRunError(f"core {core.name} has no agent (core.json agent.enabled)")
    if point not in agent.POINTS:
        raise AgentRunError(f"unknown point {point}")
    now = now or datetime.datetime.now()
    if point == 'session_plan' and key not in agent.PHASES:
        raise AgentRunError('session_plan needs --key pre|regular|post')
    if point == 'nightly_tune':
        key = key or now.date().isoformat()
    # the agent files of the core are in DEV's root of it (agent.agent_root); its lists and ledgers are read from its root
    why = agent.killed(core.root) or agent.outside_windows(cfg, now) or cost_cap(cfg, agent.day_dir(core.root, now.date()))
    if why:                             # no Claude call: the trader keeps Public's decision (no decision file)
        return {'backend': cfg['backend'], 'ok': True, 'skipped': why, 'status': 'skipped', 'why': why}
    payload = agent.build_context(core.root, point, now, settings, key)
    context = agent.write_context(core.root, point, now, payload, cfg)
    decision = Path(json.loads(context.read_text())['decision_file'])
    prompt = prompt_text(point)
    if cfg['backend'] == 'api':
        out = run_api(cfg, prompt, context, decision, api_client, env)
    elif cfg['backend'] == 'command':
        out = run_command(cfg, prompt, context, decision, command_runner, env)
    else:
        out = run_claude_code(cfg, prompt, context, decision, claude_runner)
    record_cost(context.parent, point, out)
    limits = {'entries': agent.entry_limits(settings) if settings is not None else {},
              'tickers': {r['Ticker'] for rows in payload['lists'].values() for r in rows if r.get('Ticker')} |
              # agent_sip_free (osa_prod ab396e5): the movers pool may be traded too
              {r['Ticker'] for r in payload.get('movers') or () if r.get('Ticker')}}
    # read as of when the decision was written (just now): its deadline counts from its context
    when = datetime.datetime.fromtimestamp(decision.stat().st_mtime) if decision.exists() else now
    d = agent.read(core.root, point, decision.name[len(point) + 1:-5], max(now, when), cfg, limits)
    agent.log_decision(core.root, now, d)
    out.update(context=str(context), decision=str(decision), status=d.status, why=d.why, notes=d.notes)
    return out


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog='osa_core_agent', description='Run the Claude_AI core agent at a decision point')
    sub = p.add_subparsers(dest='command')
    r = sub.add_parser('run')
    r.add_argument('--core', required=True)
    r.add_argument('--point', required=True, choices=agent.POINTS)
    r.add_argument('--key', default=None, help='session_plan: pre | regular | post')
    args = p.parse_args(argv)
    if args.command != 'run':
        p.print_usage(sys.stderr)
        return 64
    try:
        core = registry.activate(args.core)
        settings = None
        try:
            from ..broker.settings import TradePaths, TradeSettings
            settings = TradeSettings.load_for_mode(TradePaths(Path(core.root)), 'virtual')
        except Exception:       # noqa: BLE001 - the context just has no limits then; the trader's own still hold
            pass
        out = run(core, args.point, key=args.key, settings=settings)
    except (registry.CoreError, AgentRunError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 2
    print(json.dumps(out, indent=1, default=str))
    return 0 if out.get('status') == 'applied' else 1


if __name__ == '__main__':
    sys.exit(main())
