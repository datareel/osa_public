# osa_learn_db file formats

The learning database uses the news database's object layer and export format. `cpp/osa_news_db/FORMAT.md` is the
reference, and this file lists only what differs. Every integer is little endian.

## Where things are

| Path | What | Kept |
|---|---|---|
| `$OSAvar/osa_learn_db/oodb/YYYY/MM/DD/` | one day's database (rebuilt whole by `--review` / `--build --rebuild`) | until rebuilt |
| `$OSAvar/osa_learn_db/oodb/writer.lock` | one writer (build, review, import) per root | - |
| `$OSAdata/db/learning/export/YYYY/MM/DD.txt` | the day's text export, then `DD.v2.txt` ... when a later export differs | forever: the master copy |

## One day's database (a DataReel 7 POD)

| File | What |
|---|---|
| `objects.gxd` | the LearnHead in the static area (512 bytes), then the objects |
| `by_event.btx` | index 0: FNV-64 of the event id (and of a Decision's `alias`) → object |
| `by_ticker.btx` | index 1: ticker (≤ 16 bytes) + time → picks, decisions, snapshots, orders, fills, trades, reviews; `subject` = class id |
| `by_class.btx` | index 2: class id (2 bytes, big endian) + time → every object of the class |
| `commit.bin` | `LearnCommit`: magic `'OSLC'`, version (2), generation (odd = a batch is writing), objects, last_seq, gxd_eof, heartbeat_us, writer_pid, day[12], root, sessions[5] |
| `learn.jnl` | the gxdJournal over the data file and the three index files |

- **Objects:** each object is a `gxObjectHeader` (class id, object id = the day's sequence), then `NewsLinks` (56
  bytes, magic `'OSNO'`), then the body. This is exactly the news layout, written by the same
  `newsdb::Object::Write`.
- **Capacity:** TradingDay reserves 4096 bytes and Session 2048. Decision and Order reserve a quarter more than their
  body plus 512 bytes. Every other object is exactly its body.
- **LearnHead:** magic `'OSLH'` (u32), version (u32), objects (u64), last_seq (u64), root (i64), sessions[5] (i64),
  day[12]. It is written in each batch's journal transaction, and the writer's open moves `commit.bin` to it.
- **Index keys (version 2, 11/20/2026):** the STANDARD key, `cpp/osa_ingest/osa_std_key.h`: 40 key bytes compared as
  plain bytes (bytes 0-15 the prefix above, 16-23 the time big endian with the sign bit flipped (0 in `by_event`),
  24-31 the sequence big endian, 32 the subject (`by_ticker`: the class id), 33-39 zero), then the object's address
  as the 8-byte value (little endian, compared as a number). DataReel 7.5's Python `datareel.BTree(path, 40)` opens
  the same files (`automate/tests/std_key/std_key_btree.py`). `osa_learn_db --keys DAY` lists every entry.
- **Version:** the LearnHead and `commit.bin` say 2. A version 1 day (the old `osadb::KeyData` key, compared as
  numbers) is refused by every open with its version named, never read with the new key: make it again with
  `--build DAY --rebuild` or `--import DAY --from <its export> --into <a new folder>`.

**The body** is the class's `members()` in order, after a u16 body version (1). It starts with the common members:
`event_id`, `time_us`, `node`, `src`, `src_off`. `narrative` is last.

**Body versions:** every class is version 1 except ListPick, SetupSnapshot and LossReview, which are version 2 since
11/10. Version 2 adds one member at the end of the class's members (before `narrative`):

| Member | Type | What |
|---|---|---|
| `missing` | list | the members the source did not give, by name: their f64 value is NaN (`nan` in the export), an i64 member (LossReview `mtf_align`, `toxicity`) keeps 0, a string member stays "" |

- **Not available, not 0 (design rule 11/10):** ListPick: a list column that is missing or an empty cell (the candidates
  list has no Reward_Risk, the top 10 no Gap; Float_Shares / Short_Percent_Of_Float are often empty). SetupSnapshot
  from minute bars: `sma50`, `ma200`, `psar`, `psar_trend` (never computed from bars), an indicator with fewer
  5-minute bars than it needs (EMA9 9, EMA20 20, MACD 26, signal / histogram 34, slope 37, RSI14 15), no VWAP, no
  prior close, no volume, and `spy_vs_vwap_pct` before 09:30 or without SPY bars; with no bars at all
  (`source` none) every measure. SetupSnapshot from a loss review and LossReview: a key the review's JSON does not
  have. A real 0 stays 0 and is not on the list.
- **Reading:** a member is known when it is not NaN and not on `missing` (`learndb::known()`; the Python reader's
  `obj.known(name)`). A version 1 object (a day built before 11/10, or imported from such an export) has no list:
  its 0 may mean either.
- **Compatibility:** a version 1 body is read with `missing` empty and written back as version 1; an export line
  without `missing=` imports as version 1 and exports byte-identical to its file. So old days still read, import and
  round trip unchanged; a day rebuilt by `--review` / `--build --rebuild` is version 2 (its export then differs and is
  written as `DD.v2.txt` beside the old one).
- **Narratives:** a version 2 object says "RSI not available" (or the like) in place of the number and ends with
  "Not available: ..." naming the rest.
- **Loss similarity:** `similar_dist` skips a setup term either loss does not have (version 1: an exact 0 of
  `vwap_dist_pct`, `rsi14`, `pct_from_hod`, `mtf_align` counts as not had) and scales the rest to the four terms.

| Type | Encoding |
|---|---|
| i64 / f64 | 8 bytes |
| string | u32 length, then the bytes |
| list | u32 count, then strings |
| reference | i64 address in this day (0 = not in this day), then the target's event id |

- **Reference lists:** a list of references (news, orders, fills, similar, examples) is a list of event ids.

| Id | Class | Parent | Event id (`osa_event_id.h`) |
|---|---|---|---|
| 40 | TradingDay | none | `learn:<day>` |
| 41 | Session (overnight, pre, regular, post, night) | TradingDay | `learn:<day>:<session>` |
| 42 | AccountDay | TradingDay | `learn:<day>:account:<account>` |
| 43 | Run | its Session | `learn:<day>:<session>:run:<stamp>` |
| 44 | ListPick | Run | `<run>:pick:<list>:<rank>:<TICKER>` |
| 45 | Decision | the Run live at its time, else the Session | `learn:<day>:<session>:decision:<TICKER>:<account>:<outcome>:<HHMMSS>`, alias `<run>:decision:<TICKER>` |
| 46 | SetupSnapshot | Decision (`:setup`) or Trade (`:exit:setup`) | |
| 47 | Order | its Decision, else the Session | `learn:<day>:order:<account>:<client order id>` |
| 48 | Fill | Order | `<order>:fill:<n>` |
| 49 | Trade | its Decision, else the Session | `learn:<day>:trade:<account>:<TICKER>:<n>` |
| 50 | ExitReview | Trade | `<trade>:exit` |
| 51 | LossReview | Trade | `<trade>:loss` |
| 52 | KeepStop | TradingDay | `learn:<day>:keepstop:<subject>` |

- **Duplicate ids:** an id that is already used inside the day gets `:2`, `:3` ... appended.
- **Order of children:** in preorder, the TradingDay's children come by class id (Session, AccountDay, KeepStop). Every
  other object's children come in time order.

## The text export

The news export's format, with a different header:

```
#osa-learn-export 1 day=YYYY-MM-DD objects=N
<class>\t<lid>\t<members>\tparent=<lid>|-\t<narrative>
...
#checksum sha256=<hex of every line above, each with its \n> objects=N
```

- **References:** a reference to an object in the day is written as its local id. One outside the day (an earlier
  day's LossReview, a NewsItem, a news day or session) is written as `@<event id>`.
- **Determinism:** the export holds no wall-clock time, so the same database always gives the same bytes.
- **Import:** objects are appended in file order. References that point forward are fixed in a second pass, and the
  checksum and the day are checked first.
- **Round trip (`--roundtrip`, and every `--review`):** export, import into a scratch folder, `--check` the copy,
  export again. The two exports must be byte-identical.
