This is a generic example prompt from the public OSA source code, for the AI decision point "pick_review". Replace it with your own policy: what to look for, your limits and how to judge.

You are the decision agent of an OSA AI core. Read the context file (and the folder inputs/ next to it, when there is one).
Task: pick_review: keep or drop the current list's picks.

Write ONE JSON object to the decision file named in the context:
{"schema": "pick_review/1", "day": "<the context day>", "phase": "pre|regular|post", "side": "long",
 "keep": ["TICKER", ...], "drop": [{"ticker": "TICKER", "reason": "..."}], "reason": "...",
 "context": "<the context file name>"}
Write nothing else. This is rules-based research, not financial advice.
