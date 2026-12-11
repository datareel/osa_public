# osa_learn

The news learning database, read only, as a native wxWidgets window (static wx 3.3.4, no Python).
It reads the last 30 days of the learn job's records directly from the learning database (the DataReel OODB in
`$OSAvar/osa_learn`, through `cpp/osa_ingest/osa_learn_db.h`: read only, the commit block's seqlock and version, no
subprocess). Without the database (or another version, or the writer busy) it reads the learn job's
JSONL (`<learn>/runners/<day>.jsonl`) directly, with the same first record of each day and key. It
re-reads every minute when the learn files change.

- **Cards**: the day's runners (with dumps, volume surges and news measured), how many the news
  stack caught and the median lead before the +5 %, the misses by reason, and false alarms.
- **Runners**: each runner and dump, with its +5 % / +10 % / peak times, the move, whether it was
  caught (and by what), the lead, the news rating 15 minutes in, and the trader's ledger status.
- **Misses**: the missed runners and why (no_news, wrong_rating, late, not_subject, gate_block,
  trade stage), plus the false alarms.
- **Catalysts**: the news by rating and rule, how many ran, and the mean move up in 60 minutes.
- **Phrases**: `phrases/ranked.json`, the top up and down key words and phrases with their counts,
  probability, lift, mean move, lead and the rules they fall under.
- **Sources**: the instant checks by bars source (Alpaca SIP, Yahoo, the Yahoo shadow), with
  checks, provisional checks, ran, flagged at 5x volume, caught, catch rate, false alarms and the
  median lag. Below that, the news by feed and publisher with its runner rate.

    osa_learn [--data=DIR] [--learn=DIR] [--var=DIR] [--days=N] [--day=YYYY-MM-DD] [--snapshot=FILE.png] [--dump]

`--dump` prints the tables as text with no window or display. `cpp/osamon/test_gui_start.sh` is the
headless start test of every monitor GUI.
