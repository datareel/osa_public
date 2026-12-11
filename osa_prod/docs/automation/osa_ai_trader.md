# OSA ai_trader cores: running and maintaining them

The essentials for production. The comprehensive guide (every option, the decisions, adding a new ai_trader core
for SIP, TAM or FAM, other AI agents) is `osa_public/docs/agents/osa_ai_trader.md`.

## Build

Part of the normal build (`cmake -S cpp -B cpp/build && cmake --build cpp/build -j4`): `osa_core_agent`,
`osa_hold_agent`, `osa_trader`, `osa_hold_trader`, `osa_sip_manager`, `osa_hold_manager`, `osa_core_scoreboard`.
Prompts: `cpp/osa_trader/prompts/trade_plan.md`, `hold_trade_plan.md`.

## Run

- The SIP manager of an ai_trader core (`core.json` `agent.enabled` + `agent.own_trades`) runs its trade plan every
  `agent.every_min` inside `agent.windows`. No crontab line.
- The hold manager runs a TAM / FAM ai_trader core's trade plan after each full model run (the core on the manager's
  cores list, `trader_mode` not off).
- `agent.auth` `cli` uses the logged-in Claude Code on this host (`~/.local/bin/claude`); `api_key` needs
  `ANTHROPIC_API_KEY` from the encrypted secrets store (`automate/drsecrets.sh` group `anthropic`, record
  `osa/anthropic/ai/trader`; the managers load it with `automate/osa_ai_keys.sh`). A plaintext key file
  (`agent.key_file`, or an old one in `~/.config/osa`) is refused: `automate/osa_key_files_migrate.sh` moves it.
- A test run outside the windows: `OSA_AGENT_TEST_NOW=YYYY-MM-DDTHH:MM:SS automate/osa_core_agent.sh run --core NAME
  --point trade_plan` (writes into that day's folder; move the plan aside after).

## Maintain

- **Stop the AI now:** `touch $OSAdata/cores/NAME/agent/KILL` (first line = the reason). No agent runs, no new AI
  entries; held positions keep their stops and targets. Remove the file to resume.
- **Stop the whole core:** `automate/osa_core.sh managers stop NAME` (`start NAME` to resume).
- **Limit the cost:** `agent.max_cost_usd_per_day`, `agent.every_min`, `agent.windows`, `agent.model` in core.json
  (read live). `agent.kill_if_net_negative_days` lets the 20:35 scoreboard write `agent/KILL` when it loses after cost.
- **Check it:** the core's `logs/osa_sip_manager.log` ("agent: trade_plan started"), `agent/<day>/runs.log`,
  `decisions.jsonl`, `costs.jsonl`; the scoreboard's "AI cost and net after it" table.
- **Install:** the usual `osa_update.sh stop`, `cp X.new + mv` of the changed binaries, `osa_update.sh start`.
