# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The news hot list: new items rated explode, up_lot, down_lot or dumped (rating.py) about a liquid stock, read
by SIP (its hot picks, analyzed on the next run even when no screen found the stock), TAM and FAM (a candidate,
or a warning on a held plan) on their own timing, and the trader manager (woken like by a new SIP list).

  $OSA_DATA/news/hot/hot_list.json   the hot items of the last keep_hours, newest first: one entry per item and
                                     symbol with its rating, rule, confidence, liquidity and (stage 3) its check
  $OSA_DATA/news/hot/events.jsonl    one line per hot item with its timings: published, seen (first read),
                                     rated, and later checked / ordered (seconds after published); a 'story_copy'
                                     line for each reworded copy kept off the list

Story groups (the 11/09 JHX case: one story from several feeds in other words started 3 SIP runs): a new entry
whose headline tells the same story (same_story) as an entry for the same stock published within story_hours,
in the same direction and not stronger, is a copy. It is not a new hot entry (no check, no trader wake, no SIP
run); the first entry counts it in 'copies' (and keeps the apis that carried it). A stronger copy (up_lot after
an up_little headline, say) is a new entry.

An item is hot when its rating is one of HOT, its rating confidence is at least min_conf, it was published at
most max_age_min ago when it was read (old news has already moved the price), and its stock is liquid: price at
least min_price and average volume at least min_avg_volume when the facts (facts.py) know them; a stock they do
not know is kept with liquidity "unknown" for the check to decide. Settings: $OSA_DATA/news/hot/settings.json.
"""

from __future__ import annotations

import datetime
import json
import logging
import os
import time

from . import paths
from .facts import Facts
from .items import iso, parse_iso, utc_now
from .rating import HOT, SCORE, UP

log = logging.getLogger('osa_news.hot')

DEFAULTS = {
    'enabled': True,
    'ratings': list(HOT),
    'min_conf': 0.5,
    'max_age_min': 240,         # published at most this long before it was read
    'keep_hours': 24,
    'min_price': 0.01,          # sub-dollar news runners too (design rule 10/31); the trader's news_min_price decides
    'min_avg_volume': 300000,
    'calibrated_conf': True,    # the min_conf filter uses the rule's calibrated confidence (calibrate.py; rules with
                                # 20+ measured items, the rest keep their own) - design rule 2026-10-31
    'story_hours': 6,           # story groups: a reworded copy of a hot entry's story for the same stock within this
    'story_min_jaccard': 0.5,   # many hours (word pairs of the titles at least this alike) is not a new hot entry
    'event_dedupe': True,       # SIP review 12/07 rank 10: one event per symbol + rating rule + ET day is one story
}


def _pairs(title: str) -> set:
    from .items import normalize_title
    words = normalize_title(title).split()
    return {(a, b) for a, b in zip(words, words[1:])}


def same_story(a: str, b: str, min_jaccard: float = 0.5) -> bool:
    """Whether two headlines tell the same story: their word pairs (lower case, punctuation dropped) overlap by at
    least min_jaccard, or the shorter one's pairs are 80% inside the longer one (a headline with the publisher or a
    ticker added). A CORRECTION (or a correcting / updated version) is never a copy: it changes the story."""
    from .items import normalize_title
    if any(w in normalize_title(t).split() for t in (a, b) for w in ('correction', 'corrected', 'correcting')):
        return False
    pa, pb = _pairs(a), _pairs(b)
    if not pa or not pb:
        return False
    common = len(pa & pb)
    if common / len(pa | pb) >= min_jaccard:
        return True
    return min(len(pa), len(pb)) >= 3 and common / min(len(pa), len(pb)) >= 0.8


def hot_dir(data=None) -> str:
    return os.path.join(paths.news_root(data), 'hot')


def load_settings(data=None) -> dict:
    out = dict(DEFAULTS)
    try:
        with open(os.path.join(hot_dir(data), 'settings.json'), encoding='utf-8') as handle:
            out.update({k: v for k, v in json.load(handle).items() if k in DEFAULTS})
    except (OSError, ValueError):
        pass
    return out


def _write(path, doc) -> None:
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, 'w', encoding='utf-8') as handle:
        json.dump(doc, handle, indent=1)
    os.replace(tmp, path)


def market_hours(ts: datetime.datetime) -> bool:
    """4:00-20:00 US Eastern on a weekday (holidays: the manager's trading_day knows them)."""
    from .items import _et
    t = ts.astimezone(_et())
    return t.weekday() < 5 and datetime.time(4, 0) <= t.time() < datetime.time(20, 0)


def fresh_time(e: dict) -> str:
    """When an entry counts as fresh from: its fresh_at (a closed-market item requeued at the open), else when
    it was published."""
    return max(e.get('published') or '', e.get('fresh_at') or '')


def read_hot(data=None, max_age_min=None, ratings=None, up_only: bool = False, now=None) -> list:
    """The hot list's entries (newest first): fresh within max_age_min (fresh_time), of these ratings, only the up
    ones."""
    try:
        with open(os.path.join(hot_dir(data), 'hot_list.json'), encoding='utf-8') as handle:
            entries = json.load(handle).get('items') or []
    except (OSError, ValueError):
        return []
    now = now or utc_now()
    out = []
    for e in entries:
        rating = e.get('rating_after') or e.get('rating')     # the rating after the instant check, when there is one
        if ratings and rating not in ratings:
            continue
        if up_only and rating not in UP:
            continue
        if max_age_min is not None:
            ts = parse_iso(fresh_time(e))
            age = None if ts is None else (now - ts).total_seconds()
            if age is None or age > max_age_min * 60 or (age < 0 and e.get('fresh_at') == fresh_time(e)):
                continue                    # a requeued entry is not fresh before its fresh_at (the 4:00:00 open)
        out.append(e)
    return out


def refilter(data=None, apply: bool = False, facts=None) -> list:
    """The hot entries whose ticker is not the item's subject (subject.py): a story that only mentions the
    company. Removed from hot_list.json with apply (dry run: only listed)."""
    from .subject import subjects
    data = data or paths.data_dir()
    facts = facts or Facts(data)
    path = os.path.join(hot_dir(data), 'hot_list.json')
    try:
        with open(path, encoding='utf-8') as handle:
            doc = json.load(handle)
    except (OSError, ValueError):
        return []
    out, keep = [], []
    for e in doc.get('items') or []:
        item = {'symbols': [e['symbol']], 'title': e.get('title', ''), 'kind': e.get('kind'),
                'apis': e.get('apis') or []}
        if e['symbol'] in subjects(item, facts.company):
            keep.append(e)
        else:
            out.append(e)
    if apply and out:
        doc['items'] = keep
        _write(path, doc)
    return out


def requeue(data, now: float, market_open, days: float = 5, checker=None, fresh_at: float = None,
            ratings=None, stage: str = 'open', budget_sec: float = None, beat=None, progress: dict = None) -> list:
    """The weekend / holiday / overnight queue, at a trading day's 4:00 open: every hot entry seen in the last
    `days` days while the market was closed (market_open(ts) False) and not requeued yet gets a fresh instant check
    (checker, when given: its rating after the check) and fresh_at = now (or the given fresh_at: the 4:00:00 open
    for a pass started a little before it), so it counts as fresh news from the open.
    An entry the fresh check no longer rates explode / up_lot / down_lot / dumped (or one of `ratings`, the news
    manager's queue_ratings) is left stale. Returns the
    requeued entries; events.jsonl gets a 'requeued' line each.
    stage 'night' (the 20:00 refresh for the overnight session, Sunday-Thursday nights) makes them fresh from now
    and marks them requeued_for 'night': the next 'open' pass checks them again and makes them fresh from the
    4:00 open. An entry is requeued once per stage.
    Each entry is written as soon as it is checked (the hot list and its events.jsonl line), beat() is called
    after each one (the news manager's heartbeat: a pass of slow checks is not taken for a hang), and with
    budget_sec the pass stops after that long: progress['complete'] says whether every due entry was done; the
    next pass resumes with the rest (the done ones are requeued for this stage already)."""
    path = os.path.join(hot_dir(data), 'hot_list.json')
    if progress is not None:
        progress['complete'] = True
    try:
        with open(path, encoding='utf-8') as handle:
            doc = json.load(handle)
    except (OSError, ValueError):
        return []
    now_dt = datetime.datetime.fromtimestamp(now, datetime.timezone.utc)
    fresh_dt = datetime.datetime.fromtimestamp(fresh_at if fresh_at is not None else now, datetime.timezone.utc)
    oldest = iso(now_dt - datetime.timedelta(days=days))
    start = time.monotonic()
    done = []
    for e in list(doc.get('items') or []):
        seen = parse_iso(e.get('seen'))
        again = stage == 'open' and e.get('requeued_for') == 'night'     # the night's refresh: the open's too
        if seen is None or (e.get('requeued_at') and not again) or iso(seen) < oldest \
                or market_open(seen.timestamp()):
            continue
        if budget_sec is not None and time.monotonic() - start >= budget_sec:
            if progress is not None:
                progress['complete'] = False    # the rest next pass
            break
        if checker is not None:
            try:
                from .check import store
                store(e, checker.check(e))          # provisional: never above the last real check (kept_rating)
            except Exception as error:      # noqa: BLE001 - requeued on its old check
                log.warning("%s: open check failed: %s", e.get('symbol'), error)
        e['requeued_at'] = iso(now_dt)
        e['requeued_for'] = stage
        e['run_prob'] = run_probability(e, data)
        fresh = (e.get('rating_after') or e['rating']) in (ratings if ratings is not None else HOT)
        if fresh:
            e['fresh_at'] = iso(fresh_dt)
            done.append(e)
        else:
            e.pop('fresh_at', None)         # a night refresh the open's check dropped is no longer fresh
        if fresh:                           # the event first: a crash between the two writes leaves an event
            with open(os.path.join(hot_dir(data), 'events.jsonl'), 'a', encoding='utf-8') as handle:   # the
                handle.write(json.dumps({'event': 'requeued', 'key': e['key'], 'symbol': e['symbol'],   # pass
                                         'rating': e['rating'], 'rating_after': e.get('rating_after'),  # writes
                                         'published': e['published'], 'fresh_at': e['fresh_at'],       # again
                                         'stage': stage}) + '\n')   # (the gate table never misses one)
        _merge_write(path, doc, e)          # at once: a restart resumes after it instead of checking it again
        if beat is not None:
            try:
                beat()
            except Exception:               # noqa: BLE001 - a heartbeat never stops the pass
                pass
    if done:
        doc = _merge_write(path, doc)
        doc['items'].sort(key=fresh_time, reverse=True)
        _write(path, doc)
    return done


def _merge_write(path: str, doc: dict, entry: dict | None = None) -> dict:
    """Writes the hot list with `entry` replaced in what is on disk now (read again first), so a write never
    undoes another writer's change to the other entries (a worker's check, a new hot item); an entry no longer
    there is not written back. Returns the list as on disk. Without an entry: the file as it is (the final sort)."""
    try:
        with open(path, encoding='utf-8') as handle:
            cur = json.load(handle)
        if not isinstance(cur, dict) or not isinstance(cur.get('items'), list):
            cur = doc
    except (OSError, ValueError):
        cur = doc
    if entry is not None:
        items = cur['items']
        for i, x in enumerate(items):
            if isinstance(x, dict) and x.get('key') == entry.get('key'):
                items[i] = entry
                break
        else:                               # gone from the list meanwhile (aged out): not put back
            log.debug("%s: no longer on the hot list, not written back", entry.get('key'))
            return cur
        _write(path, cur)
    return cur


def run_probability(entry: dict, data=None):
    """The chance a queued / overnight item's stock runs in the next session (0-1) from the learning job's
    closed-market priors (osa_news.learn.priors.score_entry), or None before a learning run has written them;
    the queue keeps its order by rating meanwhile."""
    try:
        from .learn import priors              # noqa: F401 - present once the learning package is installed
    except ImportError:
        return None
    score = getattr(priors, 'score_entry', None)
    try:
        return score(entry, data) if score else None
    except Exception as error:              # noqa: BLE001 - a score is never needed to queue an item
        log.warning("run probability of %s failed: %s", entry.get('symbol'), error)
        return None



def _et_day(t: datetime.datetime) -> str:
    """The US Eastern day of a UTC time (hot.h et_day)."""
    from zoneinfo import ZoneInfo
    return t.astimezone(ZoneInfo('America/New_York')).strftime('%Y-%m-%d')

class HotList:
    def __init__(self, data=None, settings=None, facts=None, clock=utc_now):
        self.data = data or paths.data_dir()
        self.settings = settings or load_settings(self.data)
        self.facts = facts or Facts(self.data)
        self.clock = clock
        self._cal = None                    # the calibrated confidences (calibrated_conf on), read once

    def _queued(self, e: dict, now) -> bool:
        """An entry waiting for the next open (seen with the market closed, not requeued yet) is kept on the list
        past keep_hours, for up to a week (a long weekend)."""
        seen = parse_iso(e.get('seen'))
        return (seen is not None and (not e.get('requeued_at') or e.get('requeued_for') == 'night')
                and not market_hours(seen) and seen >= now - datetime.timedelta(days=7))

    def qualify(self, item: dict, symbol: str, now) -> tuple:
        """(entry or None, why not)."""
        s = self.settings
        if item.get('rating') not in s['ratings']:
            return None, 'not a hot rating'
        subs = item.get('subjects')
        if subs is None:
            from .subject import subjects
            subs = subjects(item, getattr(self.facts, 'company', lambda s: ''))
        if symbol not in subs:
            return None, 'not about this company (only mentioned)'
        from .rating import rate_for
        company = getattr(self.facts, 'company', lambda s: '')(symbol)
        rating, rule, conf = rate_for(item, symbol, company)
        if rating not in s['ratings']:
            return None, f"{rule}: the rating is about another company in the item"
        conf = float(conf or 0)
        if s.get('calibrated_conf'):
            if self._cal is None:
                from .calibrate import calibrated_conf
                self._cal = calibrated_conf(self.data)
            conf = self._cal.get(rule, conf)
        if conf < s['min_conf']:
            return None, f"confidence {conf} < {s['min_conf']}"
        published = parse_iso(item.get('time'))
        seen = parse_iso(item.get('fetched')) or now
        if published is None or (seen - published).total_seconds() > s['max_age_min'] * 60:
            return None, 'old news'
        f = self.facts.get(symbol)
        price, avg = f.get('price'), f.get('avg_volume')
        if price is not None and price < s['min_price']:
            return None, f"price {price} < {s['min_price']}"
        if avg is not None and avg < s['min_avg_volume']:
            return None, f"average volume {avg:.0f} < {s['min_avg_volume']}"
        liquidity = 'unknown' if price is None and avg is None else 'ok'
        entry = {'key': f"{item['id']}:{symbol}", 'id': item['id'], 'symbol': symbol, 'rating': rating,
                 'rule': rule, 'conf': item.get('rating_conf'), 'score': SCORE[rating],
                 'title': item.get('title', ''), 'url': item.get('url', ''), 'publisher': item.get('publisher', ''),
                 'apis': item.get('apis') or [], 'kind': item.get('kind', ''), 'tags': item.get('tags') or [],
                 'published': iso(published), 'seen': iso(seen), 'rated': iso(now), 'liquidity': liquidity,
                 'price': price, 'avg_volume': avg, 'float_shares': f.get('float_shares'),
                 'market_cap': f.get('market_cap'), 'check': None}
        return entry, ''

    def add(self, items) -> list:
        """Puts the hot ones of these (new or changed) items on the list; returns the new entries."""
        if not self.settings.get('enabled', True):
            return []
        now = self.clock()
        fresh = []
        for item in items or []:
            for symbol in item.get('symbols') or []:
                entry, _ = self.qualify(item, symbol, now)
                if entry:
                    fresh.append(entry)
        if not fresh:
            return []
        os.makedirs(hot_dir(self.data), exist_ok=True)
        path = os.path.join(hot_dir(self.data), 'hot_list.json')
        try:
            with open(path, encoding='utf-8') as handle:
                entries = json.load(handle).get('items') or []
        except (OSError, ValueError):
            entries = []
        known = {e.get('key') for e in entries}
        new = []
        for e in fresh:                      # an item can be in one batch twice (new, then merged)
            if e['key'] not in known:
                known.add(e['key'])
                new.append(e)
        new, copies = self._story_copies(new, entries)
        if not new and not copies:
            return []
        cutoff = iso(now - datetime.timedelta(hours=self.settings['keep_hours']))
        entries = [e for e in new + entries if fresh_time(e) >= cutoff or self._queued(e, now)]
        entries.sort(key=lambda e: e.get('published') or '', reverse=True)
        _write(path, {'updated': iso(now), 'items': entries})
        with open(os.path.join(hot_dir(self.data), 'events.jsonl'), 'a', encoding='utf-8') as handle:
            for e, first in copies:
                handle.write(json.dumps({'event': 'story_copy', 'key': e['key'], 'symbol': e['symbol'],
                                         'of': first['key'], 'rating': e['rating'], 'published': e['published'],
                                         'title': e['title'][:200]}) + '\n')
            for e in new:
                pub, seen = parse_iso(e['published']), parse_iso(e['seen'])
                handle.write(json.dumps({'event': 'hot', 'key': e['key'], 'symbol': e['symbol'], 'rating': e['rating'],
                                         'rule': e['rule'], 'published': e['published'], 'seen': e['seen'],
                                         'rated': e['rated'], 'seen_sec': round((seen - pub).total_seconds(), 1),
                                         'rated_sec': round((now - pub).total_seconds(), 1)}) + '\n')
        for e, first in copies:
            log.info("story copy %s %s of %s: %s", e['symbol'], e['rating'], first['key'], e['title'][:100])
        for e in new:
            log.info("HOT %s %s (%s, %s): %s", e['symbol'], e['rating'], e['rule'], e['liquidity'], e['title'][:100])
        return new

    def _story_copies(self, new: list, entries: list) -> tuple:
        """(the entries that are new stories, [(copy, the entry it copies)]). The first entry of a story gets
        'copies' (a count) and the copy's apis added, in place (it is in entries or earlier in new)."""
        hours = float(self.settings.get('story_hours') or 0)
        if hours <= 0:
            return new, []
        thr = float(self.settings.get('story_min_jaccard') or 0.5)
        event_dedupe = bool(self.settings.get('event_dedupe', True))
        kept, copies = [], []
        for e in sorted(new, key=lambda x: x.get('published') or ''):
            pub = parse_iso(e.get('published'))
            first = None
            for o in kept + entries:
                if o.get('symbol') != e['symbol'] or (SCORE.get(o.get('rating'), 0) > 0) != (e['score'] > 0):
                    continue
                if abs(e['score']) > abs(SCORE.get(o.get('rating'), 0)):
                    continue                   # a stronger copy is news of its own
                opub = parse_iso(o.get('published'))
                if pub is None or opub is None or abs((pub - opub).total_seconds()) > hours * 3600:
                    continue
                if same_story(o.get('title', ''), e.get('title', ''), thr):
                    first = o
                    break
                # event_dedupe (SIP review 12/07 rank 10): one event per symbol + catalyst type (the rating rule) + ET
                # day, whatever the article id or headline (the same FDA approval from Benzinga, the wire and email)
                if (event_dedupe and e.get('rule') and e.get('rule') == o.get('rule')
                        and _et_day(pub) == _et_day(opub)):
                    first = o
                    break
            if first is None:
                kept.append(e)
                continue
            seen_keys = first.setdefault('copy_keys', [])
            if e['key'] in seen_keys:
                continue                       # the same copy read again (a merged update): counted already
            seen_keys.append(e['key'])
            first['copies'] = len(seen_keys)
            first['apis'] = sorted(set(first.get('apis') or []) | set(e.get('apis') or []))
            copies.append((e, first))
        order = {id(e): i for i, e in enumerate(new)}
        kept.sort(key=lambda e: order[id(e)])
        return kept, copies
