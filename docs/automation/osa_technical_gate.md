# The technical confirmation gate and the public files

personal, 2026-11-01: "news puts it on the map but there has to be technical reasons to justify the rating", and "on
the public web site we cannot republish any of the news or news headlines. That stays internal to our CPP and
Python GUIs". Later the same night: the public site shows technical reasons only, never news wording, and "if open
stock users want the whole picture they have to run the GUIs".

## The gate (python/osa_sip/osa_sip/techcheck.py)

Every pick on every list must pass it: the day list, the pre-market and after-hours lists, the overnight list,
news hot picks and news slots. Every trader entry must pass it too, including news buys and runners, checked on the
stock's live bars at the cycle. The night trader buys only what tonight's overnight list confirmed.

| Check | Fails when | Setting |
|---|---|---|
| vwap | the last price is under the session VWAP (needs tech_min_bars closed bars and tech_min_coverage of the session's 5 minute slots traded, else no data) | tech_min_bars 6, tech_min_coverage 0.5 |
| hold | the last price keeps less than tech_min_hold of the session gain (session open, or the last regular close for pre / post / night, to the high); a gain under 0.5 % is no data, and a price more than 0.5 % under the start fails | tech_min_hold 0.5 |
| rvol | the session's volume so far is under tech_min_rvol x the median of the same window on the earlier days in the bars (regular session with no bar volume: the RVOL column) | tech_min_rvol 1.5 |
| higher_lows | the session's bars in three parts: the latest part's low breaks under the earliest part's low (tech_low_slack tolerance; a pullback inside the session is fine). Same bar and coverage minimums as vwap | tech_low_slack 0.002 |
| extension | the move from the last regular close is over tech_max_adr x the average daily range (ADR_Pct, else ATR_Pct) | tech_max_adr 5.0 |
| rsi | the daily RSI 14 is over tech_max_rsi | tech_max_rsi 85 |
| trend | the daily trend (Direction) is Bearish | |

- Only closed bars count (a bar is stamped at its start). The first 30 minutes of a session, and thin pre-market /
  after-hours trading where under half of the 5 minute slots trade, give VWAP and higher lows no data: a call on one
  or two bars was noise (10/30 replay: most 04:00 and 09:30 refusals came from a single bar still forming).
- A check with no data (no bars, no volume in Yahoo's extended bars, no daily read) is neutral.
- Every check with data in tech_required must pass.
- At least tech_min_data (3) checks must have data; otherwise the pick is refused as "insufficient technical data".
- tech_gate false turns it off.

The settings exist in both places: the SIP settings (config.Settings, plus --no-tech-gate on the analyzer for tests) and
the trade settings (trade_settings*.json, the "Technical confirmation gate" group in the settings window).

Each row carries:
- **Tech_Pass:** the verdict.
- **Tech_Passed:** checks passed out of checks with data.
- **Tech_Checks:** `vwap=pass;hold=na;...`
- **Tech_Reasons:** the public text, e.g. "Above VWAP, holding gains, RVOL 4.2x, higher lows, room to 5x ADR (1.5x now), RSI 62, daily trend up".
- **Tech_Refusal:** why it was refused.
- **News_Points / Tech_Points:** the news-driven and the technical points of its score:
  - day score: the catalyst points minus the earnings date
  - session score: half the day's
  - overnight: rating + run probability

Refusals are logged by the SIP run ("<list> <ticker> refused: ...") and by the trader as `refused` ledger lines.

The overnight list reads the daily RSI, ADR and trend itself (techcheck.daily_reads), because its candidates come
from the news hot list without a SIP analysis. Its hold and higher-lows checks come from tonight's quote passes.

## Public files (storage.py in osa_sip, osa_hold, osa_tam, osa_fam)

Any file written outside an archive/ or proc/ folder is public: the website uploads screeners/ (minus archives),
profiles/ and data/fam. proc/admin goes only to the password-protected admin area (osa_admin_upload.sh); it holds
the process checker's and the regressions' reports - operational rows such as "news manager" or "news API finviz:
last poll", no headlines, links or ratings (checked 2026-11-01 against the whole news store: 0 headlines).

- **CSVs** (storage.atomic_write_csv):
  - They lose every column whose name contains news, headline, source or article.
  - They also lose news catalyst rows.
  - They lose every '; ' list item carrying one of those words, or a news rating code.
  - The whole frame is written first to its internal twin, proc/internal/<same path>. The trader, the C++ windows and the tests read it (storage.full_path, TradePaths.plan_file).
- **Text files** (storage.atomic_write_text, .html/.json/.csv/.txt/.md):
  - Card markup is written as `<div>`, not `<article>`.
  - Any banned word left is logged as a warning and the file is still written: in production the guard warns, it
    does not block. With OSA_PUBLIC_STRICT=1 (the tests) it raises instead, so a generator that emits news wording
    fails the test suite before it ships. Blocking in production was weighed and left out on purpose: a company
    name such as "News Corp" in the every-analyzed-stock table would stop the whole SIP page from updating, and the
    stale copy left on the website would be worse than the word. The generators themselves carry no news wording;
    the guard is the safety net that the tests enforce.
- **The generators themselves** carry no news:
  - SIP cards show a "Technical check" line with Tech_Reasons.
  - The overnight table has a "Technical reasons" column and no score, run probability or rating.
  - TAM/FAM cards have no news fold.
  - Held-plan alerts read "Event risk: ...".
  - The disclaimers say "cannot foresee events".
- **Tests:**
  - tests/test_public_news.py writes the public outputs from fixtures and scans them for the headlines and the banned words.
  - tests/test_techcheck.py covers the gate.

## The whole picture is in the desktop apps

The news layer runs on each user's own install, with their own keys:
- the news APIs (the secrets database, docs/automation/osa_keys.md; see osa_news_manager.md "The API stack")
- the news manager (automate/osa_news_manager.sh)
- the news database (osa_ingest)

The repo ships no collected news. Test fixtures use synthetic text.

The C++ and Python windows show everything side by side:
- headlines, links and ratings
- each pick's technical checks
- its news points against its technical points
- the gate's verdict

Without news keys or a news database, the windows still run and show the technical checks, with a "news not
configured" note pointing here.

The Python windows (python/osa_sip/osa_sip/pick_tech.py reads the lists' full copies):
- OSA Picks (Python), automate/osa_picks_gui.sh: every SIP list's picks with the verdict, checks passed,
  technical and news points, and the first headline. The selected pick shows each check's state, the verdict
  (listed / traded, or refused and why), the SIP trader's latest technical refusal from its ledgers, and the
  headlines and links. Double-click a pick to open a manual trade ticket for it (nothing is sent).
- OSA Manual Trades (Python): the same table on its "Picks: technical and news" tab, and the ticket's ticker
  checked under the ticket preview.

A list from before the gate (no Tech_* columns) shows "no technical check recorded". Without news keys
(the secrets database) and without a news database ($OSA_DATA/news/store) the windows show:
"News not configured - see docs/automation/osa_news_manager.md (the desktop apps need your own news keys)".
Every window is in the OSA launcher (automate/osa_launcher.example.ini) and has a desktop file
(automate/osa_desktop_files.sh); tests/test_launcher.py fails for a GUI without both.
