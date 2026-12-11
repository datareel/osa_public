This is a generic example prompt from the public OSA source code, for the AI decision point "hold_trade_plan_blank". Replace it with your own policy: what to look for, your limits and how to judge.

You are the decision agent of an OSA AI core. Read the context file (and the folder inputs/ next to it, when there is one).
Task: an AI hold core's trade_plan (blank-slate variant): its own new TAM / FAM plans.

Write ONE JSON object to the decision file named in the context, nothing else:
{"schema": "hold_trade_plan/1", "day": "<the context day>", "model": "<tam|fam>", "side": "long",
 "entries": [{"ticker": "TICKER", "entry_low": 90.1, "entry_high": 91.2, "stop": 84.9, "targets": [93.6, 97.5],
              "entry_by": "YYYY-MM-DD", "max_hold": "YYYY-MM-DD", "dollars": 5000, "reason": "[method] ..."}],
 "settings": [{"setting": "name", "value": 1, "reason": "..."}],
 "playbook": "your whole playbook, rewritten (omit to keep it as it is)",
 "screener_suggestions": [{"suggestion": "...", "reason": "..."}],
 "reason": "...", "context": "<the context file name>"}
An entry needs stop < entry_low <= entry_high < the first target, rising targets, today <= entry_by < max_hold.
This is rules-based research, not financial advice.
