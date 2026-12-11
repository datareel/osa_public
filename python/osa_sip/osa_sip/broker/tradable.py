# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The broker's per-symbol trade permission before an entry (design rule 11/14: "On Webull you cannot buy TNXP, only close
orders").

Webull's instrument record (webull.data.quotes.instrument.Instrument.list_instruments, the same call the trader
already makes for overnight support and borrow status) carries a trading status: 'OC' (open and close), 'CO'
(closing orders only) or 'NT' (not tradable). The SDK documents the policy as TradePolicy ALL / CLOSE_ONLY / DENIED
(webull/trade/common/trade_policy.py) but not the instrument codes; on 11/14 TNXP, SMX, CDT, RETO and FRGT were
all 'CO', and those four (SMX, CDT, RETO, FRGT) were the paper ledgers' only OPENAPI_CAN_NOT_CREATE_A_OPEN_ORDER
("This symbol is restricted to closing orders only.") rejects.

The status is asked once a day per ticker (a batched lookup per cycle and per quota pass, kept in
<mode>/tradable/tradable_<day>.json; a ticker with no answer backs off 10 min, at most 6 tries a day),
never inside the fast pass. A known close-only / not-tradable status refuses the entry (ledger 'restricted', the
event the trader already uses for a closing-only reject, so the ticker is skipped for the rest of the day). An
unknown status (a failed lookup, no answer, a code not listed here) is allowed with a warning ledger line in paper
and refused in live. The closing-only reject handling on place stays as the fallback (a restriction set mid-day).
"""
from __future__ import annotations

import datetime
import json
import logging
import os
from pathlib import Path

log = logging.getLogger('osa_sip.broker')

OPEN_OK = ('OC',)
BLOCKED = {'CO': 'closing orders only', 'NT': 'not tradable'}
KEEP_DAYS = 5


def strict(mode: str) -> bool:
    """Live (and the live rehearsal) refuses an entry whose status is unknown; paper, dry run and virtual allow it."""
    return str(mode or '').startswith('live')


def classify(status: str | None) -> str:
    """'open', 'blocked' or 'unknown'."""
    status = str(status or '').strip().upper()
    if status in OPEN_OK:
        return 'open'
    if status in BLOCKED:
        return 'blocked'
    return 'unknown'


def cache_file(mode_dir: Path, day: datetime.date) -> Path:
    return Path(mode_dir) / 'tradable' / f"tradable_{day:%Y-%m-%d}.json"


def load(mode_dir: Path, day: datetime.date) -> tuple[dict, dict]:
    """(statuses, tries) of the day's cache: {TICKER: status}, {TICKER: [lookups without an answer, last time]}.
    A missing, unreadable or wrongly shaped file (not a dict, a list where a dict belongs, ...) is an empty cache."""
    statuses, tries = {}, {}
    try:
        doc = json.loads(cache_file(mode_dir, day).read_text(encoding='utf-8'))
        if not isinstance(doc, dict):
            raise ValueError(f"not an object: {type(doc).__name__}")
        raw_status, raw_tries = doc.get('status') or {}, doc.get('tries') or {}
        if isinstance(raw_status, dict):
            statuses = {str(k).upper(): v.strip().upper() for k, v in raw_status.items()
                        if isinstance(v, str) and v.strip()}
        if isinstance(raw_tries, dict):
            for k, v in raw_tries.items():
                try:
                    tries[str(k).upper()] = [int(v[0]), datetime.datetime.fromisoformat(str(v[1]))]
                except (TypeError, ValueError, IndexError, KeyError):
                    continue
    except FileNotFoundError:
        return {}, {}
    except Exception as error:              # noqa: BLE001 - a bad cache is an empty one (asked again)
        log.warning("tradability cache %s ignored: %s", cache_file(mode_dir, day), error)
        return {}, {}
    return statuses, tries


def save(mode_dir: Path, day: datetime.date, known: dict, tries: dict | None = None) -> None:
    path = cache_file(mode_dir, day)
    doc = {'status': known, 'tries': {k: [n, at.isoformat(timespec='seconds')] for k, (n, at) in (tries or {}).items()}}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(f'.{os.getpid()}.tmp')
        tmp.write_text(json.dumps(doc, indent=1, sort_keys=True), encoding='utf-8')
        os.replace(tmp, path)
        oldest = f"tradable_{day - datetime.timedelta(days=KEEP_DAYS):%Y-%m-%d}.json"
        for old in path.parent.glob('tradable_????-??-??.json'):
            if old.name < oldest:
                old.unlink()
    except OSError as error:
        log.warning("tradability cache not written: %s", error)


class Tradability:
    """One trader run's view: the day's cache, at most one lookup per ticker per run, and fetch=False for a pass that
    must not wait on the broker (the fast pass). A ticker the broker gave no status for (a failed batch, or left out
    of the answer) is asked again only after RETRY_MIN minutes and at most MAX_TRIES times a day; after that it stays
    unknown for the day (paper allows it with a warning, live refuses it). The tries are kept in the day's cache."""

    RETRY_MIN = 10
    MAX_TRIES = 6

    def __init__(self, broker, mode: str, mode_dir: Path, day: datetime.date, clock=None):
        self.fn = getattr(broker, 'tradability', None)
        self.mode, self.mode_dir, self.day = mode, Path(mode_dir), day
        self.clock = clock or datetime.datetime.now
        self.known, self.tries = load(self.mode_dir, day) if self.enabled else ({}, {})
        self.asked: set = set()
        self.error = ''
        self.fetch = True

    def new_cycle(self) -> None:
        self.asked, self.error, self.fetch = set(), '', True

    @property
    def enabled(self) -> bool:
        return callable(self.fn)            # a broker without the lookup (dry run, virtual, other APIs): no check

    def due(self, ticker: str, now: datetime.datetime) -> bool:
        """Not known and not backed off: never asked, or under MAX_TRIES and RETRY_MIN since the last try."""
        if ticker in self.known or ticker in self.asked:
            return False
        n, at = self.tries.get(ticker, (0, None))
        if n >= self.MAX_TRIES:
            return False
        return at is None or now - at >= datetime.timedelta(minutes=self.RETRY_MIN)

    def prefetch(self, tickers) -> None:
        """Never raises (a failure is an unknown status, asked again after the backoff)."""
        try:
            self._prefetch(tickers)
        except Exception as error:          # noqa: BLE001
            self.error = self.error or f"tradability prefetch failed: {error}"
            log.warning("%s", self.error)

    def _prefetch(self, tickers) -> None:
        if not self.enabled or not self.fetch:
            return
        now = self.clock()
        ask = sorted(t for t in {str(t).upper() for t in tickers if t} if self.due(t, now))
        if not ask:
            return
        self.asked.update(ask)
        try:
            got = {str(k).upper(): str(v) for k, v in (self.fn(ask) or {}).items() if v}
        except Exception as error:          # noqa: BLE001 - unknown then: paper allows, live refuses
            self.error = str(error)
            log.warning("tradability lookup failed for %d ticker(s): %s", len(ask), error)
            got = {}
        self.known.update(got)
        for t in ask:
            if t in got:
                self.tries.pop(t, None)
            else:
                self.tries[t] = [self.tries.get(t, (0, None))[0] + 1, now]
        save(self.mode_dir, self.day, self.known, self.tries)

    def status(self, ticker: str) -> tuple[str, str | None]:
        """(kind, status): kind 'open' / 'blocked' / 'unknown', or ('off', None) when the broker has no lookup.
        Never raises: anything unexpected is 'unknown' (paper allows, live refuses the entry)."""
        if not self.enabled:
            return 'off', None
        try:
            t = str(ticker).upper()
            if t not in self.known:
                self.prefetch([t])
            status = self.known.get(t)
            return classify(status), status
        except Exception as error:          # noqa: BLE001
            self.error = self.error or f"tradability check failed: {error}"
            log.warning("%s: %s", ticker, self.error)
            return 'unknown', None


class Unavailable:
    """Stands in when the Tradability view could not be built: every status unknown, no lookups, never raises."""

    enabled = True

    def __init__(self, error: str):
        self.error, self.fetch = error, False

    def new_cycle(self) -> None:
        pass

    def prefetch(self, tickers) -> None:
        pass

    def status(self, ticker: str) -> tuple[str, str | None]:
        return 'unknown', None
