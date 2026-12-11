# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
gemini_agent.py - Google Gemini as an OSA AI trader agent (personal 11/25: a ai_core_b SIP core). The core's
agent backend "command" runs it (cpp/osa_trader/agent_runner.h run_command); it never places an order: it writes
the one decision file, which the core's trader validates and trades like any other agent's.

  python3 gemini_agent.py --model MODEL --context CONTEXT_FILE --decision DECISION_FILE --prompt PROMPT
                          [--price-in USD_PER_MTOK --price-out USD_PER_MTOK] [--timeout SEC]

One generateContent request over HTTPS: the prompt, then the context file and the judgment inputs next to it
(inputs/: the same as the other agents read), as text. No tools, no file access. The reply's JSON (out of a ```
fence) is written to the decision file. The key comes only from GEMINI_API_KEY (the runner hands it over from
agent.key_env / agent.key_file). Stdout: {"total_cost_usd": x} when prices are given (the cost the runner records
in costs.jsonl), else {}. Exit 0 written, 1 no usable reply, 2 no key / bad arguments.
NOTICE: Rules based automation from public market data. It is not financial advice.
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

URL = 'https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent'


def inputs_text(context: Path) -> str:
    folder = context.parent / 'inputs'
    out = ''
    if folder.is_dir():
        for p in sorted(x for x in folder.iterdir() if x.is_file()):
            text = p.read_text(errors='replace')
            if text.strip():
                out += f"\n\nInput inputs/{p.name}:\n{text}"
    return out


def decision_text(text: str) -> str:
    text = (text or '').strip()
    if text.startswith('```'):
        text = text.strip('`').split('\n', 1)[-1].rsplit('```', 1)[0]
    return text.strip()


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog='gemini_agent')
    p.add_argument('--model', required=True)
    p.add_argument('--context', required=True)
    p.add_argument('--decision', required=True)
    p.add_argument('--prompt', required=True)
    p.add_argument('--price-in', type=float, default=None)
    p.add_argument('--price-out', type=float, default=None)
    p.add_argument('--timeout', type=float, default=240)
    a = p.parse_args(argv)
    key = (os.environ.get('GEMINI_API_KEY') or '').strip()
    if not key:
        print('gemini_agent: no GEMINI_API_KEY', file=sys.stderr)
        return 2
    context = Path(a.context)
    text = (a.prompt + "\n\nContext (JSON):\n" + context.read_text(errors='replace') + inputs_text(context) +
            "\n\nAnswer with the decision JSON only.")
    body = json.dumps({'contents': [{'role': 'user', 'parts': [{'text': text}]}],
                       'generationConfig': {'responseMimeType': 'application/json'}}).encode()
    req = urllib.request.Request(URL.format(model=a.model), data=body, method='POST',
                                 headers={'Content-Type': 'application/json', 'x-goog-api-key': key})
    reply = None
    for attempt, wait in enumerate((0, 15, 45)):     # Google's busy (503) and rate (429) answers are usually brief
        if wait:
            time.sleep(wait)
        try:
            with urllib.request.urlopen(req, timeout=a.timeout) as r:
                reply = json.loads(r.read().decode())
            break
        except urllib.error.HTTPError as e:
            msg = e.read().decode(errors='replace')[:300]
            print(f"gemini_agent: HTTP {e.code} (try {attempt + 1}): {msg}", file=sys.stderr)
            if e.code not in (429, 500, 503):
                return 1
        except (urllib.error.URLError, TimeoutError, ValueError) as e:
            print(f"gemini_agent: request failed (try {attempt + 1}): {e}", file=sys.stderr)
    if reply is None:
        return 1
    usage = reply.get('usageMetadata') or {}
    out = {}
    if a.price_in is not None and a.price_out is not None:
        tin = int(usage.get('promptTokenCount') or 0)
        tout = int(usage.get('candidatesTokenCount') or 0) + int(usage.get('thoughtsTokenCount') or 0)
        out['total_cost_usd'] = round((tin * a.price_in + tout * a.price_out) / 1e6, 6)
    parts = (((reply.get('candidates') or [{}])[0].get('content') or {}).get('parts') or [])
    answer = decision_text(''.join(x.get('text', '') for x in parts if isinstance(x, dict)))
    try:
        doc = json.loads(answer)
    except ValueError as e:
        print(f"gemini_agent: the reply is not JSON: {e}", file=sys.stderr)
        print(json.dumps(out))
        return 1
    dec = Path(a.decision)
    tmp = dec.with_suffix(dec.suffix + '.tmp')
    tmp.write_text(json.dumps(doc, indent=1) + '\n')
    tmp.replace(dec)
    print(json.dumps(out))
    return 0


if __name__ == '__main__':
    sys.exit(main())
