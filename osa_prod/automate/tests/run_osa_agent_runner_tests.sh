#!/bin/bash
#
# run_osa_agent_runner_tests.sh - the AI agent core's runner in C++ (cpp/bin/osa_core_agent, cpp/osa_trader/agent_runner.h
# + agent_context.h; wrapper automate/osa_core_agent.sh) against osa_public's cores/agent_runner.py: the run's JSON
# and exit code, the error messages, the context file, the decision file, decisions.jsonl and runs.log it leaves (with
# their file modes), the headless claude argv and the API request, on the recorded cases of automate/tests/agent_runner.
#
#   automate/tests/run_osa_agent_runner_tests.sh        offline: the recorded Python answers (agent_runner/expected)
#   OSA_AGENT_RUNNER_LIVE=1 OSA_CORE_PY_DIR=~/git/osa_public/python/osa_sip automate/tests/run_osa_agent_runner_tests.sh
#        also runs the Python runner on the same cases and compares (needs osa_public)
#   OSA_AGENT_RUNNER_RECORD=1 OSA_CORE_PY_DIR=... automate/tests/run_osa_agent_runner_tests.sh
#        records the expected answers again from the Python runner (cases marked prod_only, the osa_prod refusals of a
#        production or non-virtual core, from the C++ runner), then runs the offline tests
#
# Never a model call and never a real key: `claude` is agent_runner/fake_claude (first on PATH, the real one is not on
# it), the API is a fake server on 127.0.0.1 (ANTHROPIC_BASE_URL) that answers the recorded replies/ and accepts only
# the test's fake key; the Python side gets a fake `anthropic` module that posts to the same server (retrying as the
# SDK retries). Every run gets a clean environment (env -i). Cases with "now": "TODAY" (the api backend writes the
# decision itself, at the real time) run at today 00:00:05 and have today's date replaced by @DAY@ / @DAYC@.
#
# Needs cpp/bin/osa_core_agent and cpp/bin/osa_core (cmake --build cpp/build --target osa_core_agent osa_core).
# Writes only a mktemp folder under ${TMPDIR:-/tmp} (removed at the end), never ~/osa_data.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
export OSA_KEYS_DB=/nonexistent/osa_test_keys.ehd   # never the person's own key store
BIN=${REPO}/cpp/bin/osa_core_agent
FIX=${REPO}/automate/tests/agent_runner
for b in "${BIN}" "${REPO}/cpp/bin/osa_core"; do
    if [ ! -x "${b}" ]; then
        echo "ERROR - ${b} is not built (cmake --build cpp/build --target osa_core_agent osa_core)"
        exit 1
    fi
done
PYDIR=${OSA_CORE_PY_DIR:-}
if [ -n "${OSA_AGENT_RUNNER_LIVE}${OSA_AGENT_RUNNER_RECORD}" ] && { [ -z "${PYDIR}" ] || [ ! -f "${PYDIR}/osa_sip/cores/agent_runner.py" ]; }; then
    echo "ERROR - set OSA_CORE_PY_DIR to osa_public's python/osa_sip"; exit 1
fi
W=$(mktemp -d "${TMPDIR:-/tmp}/osa_agent_runner_test_XXXXXX")
SERVER_PID=
trap '[ -n "${SERVER_PID}" ] && kill "${SERVER_PID}" 2>/dev/null; rm -rf -- "${W:?}"' EXIT
FAKE_KEY=fake-test-key-not-a-real-key-0001
TODAY=$(date +%F)
PY=/usr/bin/python3
REAL_USERBASE=${PYTHONUSERBASE:-${HOME}/.local}
mkdir -p "${W}/fakebin" "${W}/nobin" "${W}/pyfake/anthropic" "${W}/expected_rec"
ln -s "${FIX}/fake_claude" "${W}/fakebin/claude"

# ---- the fake Messages API server (127.0.0.1, a free port): the recorded reply of the case, only for the fake key
cat > "${W}/server.py" <<'PY'
import http.server, json, sys
W = sys.argv[1]
class H(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers.get('content-length') or 0))
        ctl = json.load(open(W + '/api_control.json'))
        key_ok = self.headers.get('x-api-key') == ctl['key']
        req = json.loads(body)
        with open(ctl['log'], 'a') as f:
            f.write(json.dumps({'path': self.path, 'key_ok': key_ok, 'body': req}, sort_keys=True) + '\n')
        if not key_ok:
            status, text = 401, json.dumps({'type': 'error', 'error': {'type': 'authentication_error', 'message': 'bad key'}})
        else:
            status, text = ctl['status'], open(ctl['reply']).read()
            user = req['messages'][0]['content']
            end = user.find('\n\nInput inputs/')           # the judgment inputs follow the context (11/24)
            ctx = json.loads(user[len('Context (JSON):\n'):end if end >= 0 else user.rindex('\n\nAnswer with')])
            text = text.replace('@DAY@', ctx['day']).replace('@CONTEXT@', ctx['context_file'])
        out = text.encode()
        self.send_response(status)
        self.send_header('content-type', 'application/json')
        self.send_header('content-length', str(len(out)))
        if status >= 500:
            self.send_header('retry-after-ms', '50')
        self.end_headers()
        self.wfile.write(out)
    def log_message(self, *a):
        pass
srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), H)
open(W + '/api_port.tmp', 'w').write(str(srv.server_address[1]))
import os; os.rename(W + '/api_port.tmp', W + '/api_port')
srv.serve_forever()
PY
"${PY}" -I "${W}/server.py" "${W}" &
SERVER_PID=$!
for _ in $(seq 100); do [ -f "${W}/api_port" ] && break; sleep 0.05; done
[ -f "${W}/api_port" ] || { echo "ERROR - the fake API server did not start"; exit 1; }
BASE_URL=http://127.0.0.1:$(cat "${W}/api_port")

# ---- the Python side's anthropic module: one POST to the fake server, retried as the SDK retries
cat > "${W}/pyfake/anthropic/__init__.py" <<'PY'
import json, os, time, types, urllib.error, urllib.request
class APIStatusError(Exception):
    pass
class _Messages:
    def __init__(self, key):
        self._key = key
    def create(self, **kw):
        base = os.environ['ANTHROPIC_BASE_URL'].rstrip('/')
        if not base.startswith('http://127.0.0.1:'):
            raise RuntimeError('the test client only talks to the fake server')
        for attempt in range(3):
            req = urllib.request.Request(base + '/v1/messages', data=json.dumps(kw).encode(), method='POST',
                                         headers={'content-type': 'application/json', 'x-api-key': self._key,
                                                  'anthropic-version': '2026-10-21'})
            try:
                body = json.loads(urllib.request.urlopen(req, timeout=60).read())
                break
            except urllib.error.HTTPError as e:
                if attempt == 2 or not (e.code in (408, 409, 429) or e.code >= 500):
                    raise APIStatusError(f"Error code: {e.code}")
                time.sleep(0.05)
        return types.SimpleNamespace(stop_reason=body.get('stop_reason'),
                                     content=[types.SimpleNamespace(**b) for b in body.get('content') or []])
class Anthropic:
    def __init__(self, api_key=None):
        self.messages = _Messages(api_key)
PY

# ---- the Python runner (osa_public's agent_runner.main) with the case's clock
cat > "${W}/py_runner.py" <<'PY'
import datetime, os, sys
from osa_sip.cores import agent_runner
now = datetime.datetime.fromisoformat(os.environ['AGENT_TEST_NOW'])
run = agent_runner.run
agent_runner.run = lambda core, point, key=None, settings=None: run(core, point, now=now, key=key, settings=settings)
sys.exit(agent_runner.main(sys.argv[1:]))
PY

# ---- staging a case (side c / py) and the dump of what it left
cat > "${W}/case.py" <<'PY'
import json, os, re, shutil, stat, sys
cmd, W, FIX, name, side = sys.argv[1:6]
cases = {c['name']: c for c in json.load(open(FIX + '/cases.json'))}
c = cases[name]
top = os.path.join(W, side + '_' + name)
data = os.path.join(top, 'data')
today = os.environ['TODAY']
if cmd == 'stage':
    shutil.rmtree(top, ignore_errors=True)
    shutil.copytree(FIX + '/data', data, symlinks=True)
    core = c.get('core', 'claude_ai')
    mp = os.path.join(data, 'cores', core, 'core.json')
    m = json.load(open(mp)) if os.path.exists(mp) else {}
    m['agent'] = c.get('agent', {'enabled': True})
    os.makedirs(os.path.dirname(mp), exist_ok=True)
    open(mp, 'w').write(json.dumps(m, indent=2, sort_keys=True) + '\n')
    for name, text in (c.get('inputs') or {}).items():      # the judgment inputs the wrapper copies (agent/<day>/inputs)
        day = today if c.get('now') == 'TODAY' else c['now'][:10]
        d = os.path.join(data, 'cores', core, 'agent', day, 'inputs')
        os.makedirs(d, exist_ok=True)
        open(os.path.join(d, name), 'w').write(text)
    if c.get('kill'):                   # the ai_trader kill switch: agent/KILL in the core
        os.makedirs(os.path.join(data, 'cores', core, 'agent'), exist_ok=True)
        open(os.path.join(data, 'cores', core, 'agent', 'KILL'), 'w').write(c['kill'] + '\n')
    if c.get('settings') == 'broken':
        open(os.path.join(data, 'cores/claude_ai/trading/trade_settings.json'), 'w').write('{"goal_trades_pre": ')
    home = os.path.join(top, 'home')
    os.makedirs(home)
    key = c.get('key') or {}
    if 'file' in key:
        kd = os.path.join(home, '.config', 'osa')
        os.makedirs(kd)
        kf = os.path.join(kd, 'anthropic_api_key')
        open(kf, 'w').write(key.get('content', os.environ['FAKE_KEY'] + '\n'))
        os.chmod(kf, int(key['file'], 8))
    api = c.get('api') or {}
    json.dump({'status': api.get('status', 200), 'reply': FIX + '/replies/' + api.get('reply', 'fenced.json'),
               'key': os.environ['FAKE_KEY'], 'log': os.path.join(top, 'api_requests.jsonl')}, open(W + '/api_control.json', 'w'))
    cl = c.get('claude') or {}
    # OSA_DEV_DATA: osa_public's runner keeps a DEV core's agent files under its own data root (12/04/2026); the case's
    # scratch root stands for it, so both runners write the same layout
    env = {'HOME': home, 'OSA_DATA': data, 'OSAdata': data, 'OSA_DEV_DATA': data, 'TZ': 'America/New_York', 'LANG': 'C.UTF-8',
           'ANTHROPIC_BASE_URL': os.environ['BASE_URL'], 'FAKE_CLAUDE_LOG': os.path.join(top, 'claude_argv'),
           'PATH': (W + '/nobin' if cl == 'none' else W + '/fakebin') + ':/usr/bin:/bin'}
    if key.get('env'):
        env['ANTHROPIC_API_KEY'] = os.environ['FAKE_KEY']
    if isinstance(cl, dict):
        if cl.get('decision'):
            env['FAKE_CLAUDE_DECISION'] = FIX + '/decisions/' + cl['decision']
        for k in ('delay', 'rc', 'stdout', 'stderr', 'sleep', 'key_probe'):
            if k in cl:
                env['FAKE_CLAUDE_' + k.upper()] = str(cl[k])
    now = c.get('now', '2026-10-30T10:00:00')
    env['AGENT_TEST_NOW'] = env['OSA_AGENT_TEST_NOW'] = today + 'T00:00:05' if now == 'TODAY' else now
    with open(os.path.join(top, 'env'), 'w') as f:
        for k, v in sorted(env.items()):
            f.write(k + '=' + v + '\0')
    with open(os.path.join(top, 'argv'), 'w') as f:
        for a in c['argv']:
            f.write(a + '\0')
    print('wrapper' if c.get('wrapper') and side == 'c' else 'bin')
elif cmd == 'dump':
    # the prompt texts are not in the expected files (OSA's prompt policies are private, personal 12/09): each side's own
    # prompt file (C++ cpp/osa_trader/prompts, Python osa_public's cores/prompts) becomes @PROMPT:<name>@, so the
    # recorded runs hold no prompt text and the public copy (generic example prompts) compares the same
    pdir = os.environ['PROMPTS_C'] if side == 'c' else os.environ.get('PROMPTS_PY', '')
    prompts = []
    if pdir and os.path.isdir(pdir):
        for n in sorted(os.listdir(pdir)):
            if n.endswith('.md') and n != 'README.md':
                body = open(os.path.join(pdir, n)).read().rstrip('\n')
                if body:
                    prompts.append((body, '@PROMPT:' + n[:-3] + '@'))
    prompts.sort(key=lambda x: -len(x[0]))
    def norm(t):
        for body, tag in prompts:
            t = t.replace(body, tag).replace(json.dumps(body)[1:-1], tag)
        t = t.replace(data, '@DATA@').replace(top, '@CASE@')
        if c.get('now') == 'TODAY':
            t = t.replace(today, '@DAY@').replace(today.replace('-', ''), '@DAYC@')
        return t
    out = ['rc: ' + open(top + '/rc').read().strip(), '--- stdout', norm(open(top + '/stdout', errors='replace').read())]
    err = open(top + '/stderr', errors='replace').read()
    mode = c.get('stderr', 'all')
    if mode == 'all':
        out += ['--- stderr', norm(err)]
    elif mode == 'last':
        lines = [l for l in err.splitlines() if l.strip()]
        out += ['--- stderr (last line)', norm(lines[-1] if lines else '')]
    files = []
    for dirpath, dirs, names in os.walk(data):
        # the wrapper's judgment inputs (agent/<day>/inputs/, copied by osa_core_agent.sh) are not the runner's
        rel_dir = '/' + os.path.relpath(dirpath, data) + '/'
        if '/agent/' in rel_dir and '/inputs/' not in rel_dir:
            for n in names:
                files.append(os.path.join(dirpath, n))
    for p in sorted(files):
        text = open(p, errors='replace').read()
        if os.path.basename(p) in ('runs.log', 'costs.jsonl'):
            text = re.sub(r'"time": "[^"]*"', '"time": "@TIME@"', text)
        rel = os.path.relpath(p, data)
        out += ['--- file %s mode %s' % (norm(rel), oct(stat.S_IMODE(os.stat(p).st_mode))), norm(text)]
    if os.path.exists(top + '/claude_argv'):
        out += ['--- claude argv'] + [norm(a) + '\n<arg end>' for a in open(top + '/claude_argv').read().split('\0')[:-1]]
    if os.path.exists(top + '/api_requests.jsonl'):
        out += ['--- api requests', norm(open(top + '/api_requests.jsonl').read())]
    leak = False
    for dirpath, dirs, names in os.walk(top):
        for n in names:
            if n in ('env', 'anthropic_api_key'):
                continue
            try:
                if os.environ['FAKE_KEY'] in open(os.path.join(dirpath, n), errors='replace').read():
                    leak = True
            except OSError:
                pass
    if leak:
        out.append('!!! the API key is in a file or an output')
    sys.stdout.write('\n'.join(out) + '\n')
PY

PROMPTS_C=${REPO}/cpp/osa_trader/prompts
PROMPTS_PY=${PYDIR:+${PYDIR}/osa_sip/cores/prompts}
export TODAY FAKE_KEY BASE_URL PROMPTS_C PROMPTS_PY
failed=0
passed=0
ok()   { passed=$((passed + 1)); echo "ok   $1"; }
fail() { failed=$((failed + 1)); echo "FAIL $1"; [ -n "$2" ] && echo "$2"; }

# run_side NAME SIDE: stage, run (C++ binary / wrapper or the Python runner), dump to ${W}/SIDE_NAME.txt
run_side() {
    local name=$1 side=$2 top=${W}/$2_$1 how
    how=$("${PY}" -I "${W}/case.py" stage "${W}" "${FIX}" "${name}" "${side}") || return 1
    local -a envv argv
    mapfile -d '' envv < "${top}/env"
    mapfile -d '' argv < "${top}/argv"
    if [ "${side}" == "py" ]; then
        env -i "${envv[@]}" PYTHONUSERBASE="${REAL_USERBASE}" PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="${W}/pyfake:${PYDIR}" \
            "${PY}" "${W}/py_runner.py" "${argv[@]}" > "${top}/stdout" 2> "${top}/stderr" < /dev/null
    elif [ "${how}" == "wrapper" ]; then
        env -i "${envv[@]}" OSA_REPO="${REPO}" bash "${REPO}/automate/osa_core_agent.sh" "${argv[@]}" \
            > "${top}/stdout" 2> "${top}/stderr" < /dev/null
    else
        env -i "${envv[@]}" "${BIN}" "${argv[@]}" > "${top}/stdout" 2> "${top}/stderr" < /dev/null
    fi
    echo $? > "${top}/rc"
    "${PY}" -I "${W}/case.py" dump "${W}" "${FIX}" "${name}" "${side}" > "${W}/${side}_${name}.txt"
}

mkdir -p "${FIX}/expected"
names=$("${PY}" -I -c 'import json,sys; [print(c["name"], int(bool(c.get("prod_only")))) for c in json.load(open(sys.argv[1]))]' "${FIX}/cases.json")
while read -r name prod_only; do
    [ -n "${name}" ] || continue
    exp=${FIX}/expected/${name}.txt
    if [ -n "${OSA_AGENT_RUNNER_RECORD}" ]; then
        if [ "${prod_only}" == "1" ]; then run_side "${name}" c && cp "${W}/c_${name}.txt" "${exp}"
        else run_side "${name}" py && cp "${W}/py_${name}.txt" "${exp}"; fi
        echo "recorded ${name}"
    fi
    if [ ! -f "${exp}" ]; then fail "${name}" "  no expected (record with OSA_AGENT_RUNNER_RECORD=1)"; continue; fi
    run_side "${name}" c
    if cmp -s "${W}/c_${name}.txt" "${exp}"; then ok "${name}"
    else fail "${name}" "$(diff "${exp}" "${W}/c_${name}.txt" | head -30)"; fi
    if [ -n "${OSA_AGENT_RUNNER_LIVE}" ] && [ "${prod_only}" != "1" ]; then
        run_side "${name}" py
        if cmp -s "${W}/py_${name}.txt" "${W}/c_${name}.txt"; then ok "${name}: live parity with osa_public"
        else fail "${name}: live parity with osa_public" "$(diff "${W}/py_${name}.txt" "${W}/c_${name}.txt" | head -30)"; fi
    fi
done <<< "${names}"

echo "${passed} passed, ${failed} failed"
[ "${failed}" -eq 0 ]
