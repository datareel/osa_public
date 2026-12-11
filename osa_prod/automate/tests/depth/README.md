# automate/tests/depth

The scripts and recorded outputs of `automate/tests/run_osa_depth_tests.sh`: the book narrative collector in C++
(cpp/osa_trader/depth.h, cpp/bin/depth_parity) against osa_public's python/osa_sip/osa_sip/broker/depth.py
(DepthCollector with a scripted broker, recorded at osa_public master a4b4e55). The books, ticks and trades are
synthetic (no Webull data: Level 2 is non-display).

## Files

| File | What it is for |
|---|---|
| walls.json | a hand-made story on one name: a wall that holds, one filled by prints, one pulled as the market came, one walked away, one flickering |
| walls.expected.jsonl | depth.py's line a step on walls.json |
| fuzz1.json | random books, walls, prints and refusals on three names, depth_levels 20 |
| fuzz1.expected.jsonl | depth.py's line a step on fuzz1.json |
| fuzz2.json | the same with depth_levels 10 |
| fuzz2.expected.jsonl | depth.py's line a step on fuzz2.json |
| fuzz3.json | the same without Webull ticks (Alpaca trades only) |
| fuzz3.expected.jsonl | depth.py's line a step on fuzz3.json |
| fuzz4.json | another random run, depth_levels 20 |
| fuzz4.expected.jsonl | depth.py's line a step on fuzz4.json |
| fuzz5.json | a random run with depth_levels 1 |
| fuzz5.expected.jsonl | depth.py's line a step on fuzz5.json |
| README.md | this file |
