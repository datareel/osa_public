# agent_runner: the cases of run_osa_agent_runner_tests.sh

The AI agent core's runner (cpp/bin/osa_core_agent) against osa_public's `cores/agent_runner.py` on the same core
files. Never a model call and never a real key: `fake_claude` stands in for `claude`, a fake Messages API server on
127.0.0.1 for the API (the test script starts it), with a fake key.

## Files

| File | What it is for |
|---|---|
| cases.json | the cases: argv, the clock ("TODAY" for the api backend), the core.json agent, the fake claude's decision / delay / exit code / output, the API reply and status, the key source, broken settings, prod_only (the osa_prod refusals, recorded from the C++) |
| fake_claude | the `claude` on the test's PATH: records its argv, writes the decision fixture with a set modification time |
| README.md | this file |

## Directories

| Directory | What it is for |
|---|---|
| data/ | the template main data root: the registry, the claude_ai and replayai cores, claude_ai's lists, virtual ledger and trade settings |
| decisions/ | the decisions the fake claude writes (@DAY@ / @CONTEXT@ filled in) |
| expected/ | the recorded answers per case (OSA_AGENT_RUNNER_RECORD=1) |
| replies/ | the fake API server's replies (@DAY@ / @CONTEXT@ filled in from the request's context) |
