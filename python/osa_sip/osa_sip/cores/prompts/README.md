# prompts: generic example prompts of the AI agent cores

The prompt per decision point that cores/agent_runner.py (`<point>.md`) and cores/hold_agent.py (`hold_<point>.md`)
give the AI agent. These are generic examples: each keeps its point's output format (the JSON the agent writes and
the code checks) and leaves the policy (what to look for, limits, judgment) to you. OSA's own prompt policies are
private (personal 12/09) and are not part of the public source. `OSA_AGENT_PROMPTS` names another prompts folder (the
same file names), as for the C++ runner.

## Files

| File | What it is for |
|---|---|
| exits.md | the exits decision point (example) |
| hold_entry_review.md | the hold_entry_review decision point (example) |
| hold_nightly_tune.md | the hold_nightly_tune decision point (example) |
| hold_pick_review.md | the hold_pick_review decision point (example) |
| hold_plan_adjust.md | the hold_plan_adjust decision point (example) |
| hold_trade_plan_blank.md | the hold_trade_plan_blank decision point (example) |
| hold_trade_plan.md | the hold_trade_plan decision point (example) |
| hold_warning_review.md | the hold_warning_review decision point (example) |
| nightly_tune.md | the nightly_tune decision point (example) |
| pick_review.md | the pick_review decision point (example) |
| session_plan.md | the session_plan decision point (example) |
| sizing.md | the sizing decision point (example) |
| trade_plan.md | the trade_plan decision point (example) |
| README.md | this file |
