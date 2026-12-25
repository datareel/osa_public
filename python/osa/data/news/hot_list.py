# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""hot_list: the news hot list from osa_prod's own store (the engine's news_hot_list.h, CHANGELOG A155, A273, A280, A474,
A479, A197). It writes news/hot/hot_list.json in old_osa's path and entry fields, with old_osa's entry rules,
simplified:

  * a hot rating (explode, up_lot, down_lot, dumped) at rating_conf >= min_conf, or a reaction watch: up_little with
    a rule in react_rules, seen within react_window_min of publication
  * about the stock: an item naming 1 to max_symbols stocks
  * seen within max_age_min of publication, published within keep_hours of the run (A273: news of the closed market
    ages from the next session's 04:00, the entry's "fresh_at")
  * liquid: the facts cache's price >= min_price and avg_volume >= min_avg_volume when known ("unknown" passes)
  * a stock moving right now (A474, news/hot/movers_1m.json of the 1-minute trigger, at most movers_max_age_sec old):
    its news passes the average volume floor and needs only moving_min_conf, a "little" up item in moving_react_rules
    is on the list; "rating_after" is up_lot and the entry carries the move ("moving")
  * one entry per story (A474): a later copy of the same story goes in the first entry's "copy_keys"
  * the re-check of a reaction watch (recheck_watches; etc/news_hot.json "recheck", off as shipped: the watch then
    stays up_little): each pass reads the stock's closed 1 minute bars since the item was seen (the market feed's
    bars1m cache; no request) and promotes the watch to up_lot once it rose recheck_min_move on recheck_min_dollars
    traded and recheck_volume_ratio times its own volume pace before the news, within react_window_min of
    publication; the window over without that confirms it as it was (up_little, kept)

The news hot picks (A197, wake_picks) and the feed's news symbols (A479, news_feed_symbols) are written by a live run
only; this twin enables no job, so a live run is refused unless the job news_hot_list is on in etc/jobs.json."""
import copy
import json
import math
import os
import sys
import time as _time

from osa.calendar import market as cal
from osa.core import json_io
from osa.core.output_root import read_output_root
from osa.data.lists import picks as lpicks
from osa.data.news.item import normalize_title


def _isnum(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _s(o, k):
    v = o.get(k) if isinstance(o, dict) else None
    return v if isinstance(v, str) else ""


def _num(o, k):
    v = o.get(k) if isinstance(o, dict) else None
    return float(v) if _isnum(v) else 0.0


def _utc_iso(t):
    return _time.strftime("%Y-%m-%dT%H:%M:%SZ", _time.gmtime(int(t)))


def _parse(s):
    return cal.parse_time(s) if s else None


def _et_day(utc):
    t = _parse(utc)
    return cal.iso(cal.to_et(t).date) if t is not None else ""


def _odump1(v):
    """nlohmann ordered_json dump(1): insertion order, one space of indent, UTF-8 kept"""
    return json.dumps(v, indent=1, ensure_ascii=False)


def _odump(v):
    return json.dumps(v, separators=(",", ":"), ensure_ascii=False)


class HotListSettings:
    def __init__(self):
        self.ratings = ["explode", "up_lot", "down_lot", "dumped"]
        self.min_conf = 0.5
        self.max_age_min, self.keep_hours, self.react_window_min, self.max_symbols = 240, 24, 60, 3
        self.closed_max_hours = 96   # A273
        self.min_price, self.min_avg_volume = 0.0, 300000.0
        self.moving_min_day, self.moving_min_dollars, self.moving_min_conf = 0.10, 50000.0, 0.2
        self.story_hours, self.story_min_like = 6.0, 0.5
        self.movers_max_age_sec = 300
        self.react_rules = ["contract / launch", "FDA filing / designation", "price target raised", "beat",
                            "buyback / dividend", "regains compliance", "good words"]
        self.moving_react_rules = self.react_rules + ["no rule (neutral)"]
        # the re-check of the reaction watches (recheck_watches; etc/news_hot.json "recheck", ...). Off: as before
        self.recheck = False
        self.recheck_min_move = 0.03        # up 3% from the price when the item was seen
        self.recheck_volume_ratio = 2.0     # 2x its own volume pace before the news (0: off)
        self.recheck_min_dollars = 50000.0  # traded since the item was seen
        self.recheck_max = 20               # watches re-checked per pass


def _words(t):
    return normalize_title(t).split()


def same_story(a, b, min_like=0.5):
    """the same story told twice: like titles (pairs of neighbouring words); a correction is never a copy"""
    wa, wb = _words(a), _words(b)
    for w in (wa, wb):
        for x in w:
            if x in ("correction", "corrected", "correcting"):
                return False
    pa = {(wa[i], wa[i + 1]) for i in range(len(wa) - 1)}
    pb = {(wb[i], wb[i + 1]) for i in range(len(wb) - 1)}
    if not pa or not pb:
        return False
    common = len(pa & pb)
    if float(common) / float(len(pa) + len(pb) - common) >= min_like:
        return True
    least = min(len(pa), len(pb))
    return least >= 3 and float(common) / float(least) >= 0.8


def load_movers(root, now, max_age_sec=300):
    """{SYM: {"day", "last", "dollars", ...}} of root/news/hot/movers_1m.json; {} when missing or too old at now"""
    t = json_io.read_text(root + "/news/hot/movers_1m.json")
    if t is None:
        return {}
    try:
        doc = json.loads(t)
    except ValueError:
        return {}
    if not isinstance(doc, dict) or not isinstance(doc.get("movers"), dict):
        return {}
    at = _num(doc, "updated")
    return doc["movers"] if at > 0 and float(now) >= at and float(now) - at <= max_age_sec else {}


def _group_stories(entries, s):
    """newest first in, newest first out: each later copy of a story goes into the story's first entry"""
    if s.story_hours <= 0:
        return entries
    kept = []
    copy = [False] * len(entries)
    for i in range(len(entries) - 1, -1, -1):   # oldest first
        e = entries[i][1]
        score = _num(e, "score")
        at = _parse(_s(e, "published")) or 0
        first = None
        for k in kept:
            o = entries[k][1]
            had = _num(o, "score")
            if _s(o, "symbol") != _s(e, "symbol") or (had > 0) != (score > 0) or abs(score) > abs(had):
                continue
            t = _parse(_s(o, "published"))
            if t is None or abs(float(at - t)) > s.story_hours * 3600:
                continue
            rule = _s(e, "rule")
            if (same_story(_s(o, "title"), _s(e, "title"), s.story_min_like) or
                    (rule and rule == _s(o, "rule") and _et_day(_s(o, "published")) == _et_day(_s(e, "published")))):
                first = o
                break
        if first is None:
            kept.append(i)
            continue
        copy[i] = True
        first.setdefault("copy_keys", []).append(e["key"])
        first["copies"] = len(first["copy_keys"])
        apis = set()
        for o in (first, e):
            for a in o.get("apis") or []:
                if isinstance(a, str):
                    apis.add(a)
        first["apis"] = sorted(apis)
        if "rating_after" in e and "rating_after" not in first:   # the stock moved on the copy's news too
            first["rating_after"] = e["rating_after"]
            first["check"] = e["check"]
    return [x for i, x in enumerate(entries) if not copy[i]]


def _read_items(items_dir, now, s):
    by_id, order = {}, []
    today = cal.days_from_civil(cal.to_et(now).date)
    # A273: back to 5 days, so the news of a long closed period (a holiday weekend) is still read at the next session
    for d in range(today - (5 if s.closed_max_hours > 0 else 1), today + 1):
        t = json_io.read_text(items_dir + "/" + cal.iso(cal.civil_from_days(d)) + ".jsonl") or ""
        for line in t.split("\n"):
            try:
                j = json.loads(line)
            except ValueError:
                continue
            if not isinstance(j, dict) or not _s(j, "id"):
                continue
            i = _s(j, "id")
            if i not in by_id:
                order.append(i)
            by_id[i] = j
    return by_id, order


def build_hot_list(items_dir, facts, now, s=None, movers=None):
    """{"updated", "source": "osa_prod news store", "items": [...]} from the store's day files and the facts cache
    ({"symbols": {SYM: {price, avg_volume, float_shares, market_cap}}}); an item fetched after now is left out"""
    s = s or HotListSettings()
    movers = movers if isinstance(movers, dict) else {}
    now = int(now)
    by_id, order = _read_items(items_dir, now, s)
    fs = facts.get("symbols") if isinstance(facts, dict) and isinstance(facts.get("symbols"), dict) else {}
    entries = []   # (published, entry)
    for id_ in order:
        it = by_id[id_]
        rating, rule = _s(it, "rating"), _s(it, "rating_rule")
        pub = _parse(_s(it, "time"))
        if pub is None:
            continue
        seen = _parse(_s(it, "fetched"))
        if seen is None:
            seen = pub
        if seen > now or pub > now:
            continue   # a replay: the store as it was at now
        # A273: closed-market news ages from the next session's 04:00 (fresh); seen in the same closed period it is
        # not "old when seen"
        fresh = cal.news_fresh_from(pub)
        if s.closed_max_hours <= 0 or fresh - pub > s.closed_max_hours * 3600:
            fresh = pub
        if now - fresh > s.keep_hours * 3600:
            continue
        if seen - pub > s.max_age_min * 60 and not (fresh > pub and cal.news_fresh_from(seen) == fresh):
            continue   # old news when it was seen
        conf = float(it["rating_conf"]) if _isnum(it.get("rating_conf")) else 0.0
        hot = rating in s.ratings
        little = rating == "up_little"
        if hot:
            plain = conf >= s.min_conf
            moved = conf >= min(s.min_conf, s.moving_min_conf)
        else:
            plain = little and rule in s.react_rules and seen - pub <= s.react_window_min * 60
            moved = little and rule in s.moving_react_rules
        react = not hot
        if not plain and not (moved and movers):
            continue
        syms = it.get("symbols")
        if not isinstance(syms, list) or not 1 <= len(syms) <= s.max_symbols:
            continue
        for sym in syms:
            if not isinstance(sym, str) or not sym:
                continue
            m = movers.get(sym)
            mv = m if (moved and isinstance(m, dict) and _num(m, "day") >= s.moving_min_day and
                       _num(m, "dollars") >= s.moving_min_dollars) else None
            if not plain and mv is None:
                continue
            # A280: the item's rating for this symbol (symbol_ratings): a roundup's strong rating that its sentence
            # gives another company is no hot row for this one
            srating, srule, sconf = rating, rule, it.get("rating_conf")
            sr = it.get("symbol_ratings")
            if isinstance(sr, dict) and isinstance(sr.get(sym), str):
                srating = sr[sym]
                srule = rule + " (about another company)"
                sconf = min(0.3, conf)
                if not react and srating not in s.ratings:
                    continue
            f = fs.get(sym) if isinstance(fs.get(sym), dict) else {}
            price, avg = f.get("price"), f.get("avg_volume")
            if _isnum(price) and (price <= 0 or price < s.min_price):
                continue   # <= 0: bad data
            if mv is None and _isnum(avg) and avg < s.min_avg_volume:
                continue
            e = {"key": id_ + ":" + sym, "id": id_, "symbol": sym, "rating": srating, "rule": srule, "conf": sconf,
                 "score": {"explode": 3, "up_lot": 2, "up_little": 1, "down_lot": -2, "dumped": -3}.get(srating, 0),
                 "title": _s(it, "title"), "url": _s(it, "url"), "publisher": _s(it, "publisher"),
                 "apis": it["apis"] if isinstance(it.get("apis"), list) else [], "kind": _s(it, "kind"),
                 "tags": it["tags"] if isinstance(it.get("tags"), list) else [], "published": _utc_iso(pub)}
            if fresh > pub:
                e["fresh_at"] = _utc_iso(fresh)   # A273: what the readers age it from (sip_gather read_hot)
            e["seen"] = _utc_iso(seen)
            e["rated"] = _utc_iso(seen)
            e["liquidity"] = "moving" if mv is not None else "unknown" if price is None and avg is None else "ok"
            e["price"] = price
            e["avg_volume"] = avg
            e["float_shares"] = f.get("float_shares")
            e["market_cap"] = f.get("market_cap")
            e["check"] = None
            if react:
                e["react"] = True
            if mv is not None:
                e["moving"] = mv
                if react and srating == "up_little":
                    e["rating_after"] = "up_lot"
                    e["check"] = {"verdict": "upgrade", "rating_after": "up_lot",
                                  "reasons": ["the stock is already moving"], "moving": mv}
            entries.append((_utc_iso(pub), e))
    entries.sort(key=lambda x: x[0], reverse=True)   # newest first (stable)
    entries = _group_stories(entries, s)
    return {"updated": _utc_iso(now), "source": "osa_prod news store", "items": [e for _, e in entries]}


# ---------------------------------------------------------------- the re-check of the reaction watches
def _is_watch(e):
    return (isinstance(e, dict) and e.get("react") is True and _s(e, "rating") == "up_little"
            and "rating_after" not in e)


def _watch_times(e, s):
    """(t0, until): t0 = seen, or fresh_at when later; until = fresh_at (else published) + react_window_min; None:
    no times"""
    pub = _parse(_s(e, "published"))
    if pub is None:
        return None
    seen = _parse(_s(e, "seen"))
    fresh = _parse(_s(e, "fresh_at"))
    seen = pub if seen is None else seen
    fresh = pub if fresh is None else fresh
    return max(seen, fresh), fresh + int(s.react_window_min) * 60


def _round_to(x, unit):
    q = x / unit
    r = math.floor(abs(q) + 0.5)   # std::round: half away from zero
    return math.copysign(r, q) * unit


def recheck_symbols(doc, now, s):
    """(symbols, from): the symbols of the first recheck_max watches (in the list's order), once each, and the earliest
    bar a check reads (30 minutes before the earliest start)"""
    out, frm = [], 0
    if not s.recheck or not isinstance(doc, dict) or not isinstance(doc.get("items"), list):
        return out, frm
    n = 0
    for e in doc["items"]:
        if not _is_watch(e):
            continue
        if n >= s.recheck_max:
            break
        tt = _watch_times(e, s)
        if tt is None:
            continue
        n += 1
        if not frm or tt[0] - 1800 < frm:
            frm = tt[0] - 1800
        if _s(e, "symbol") not in out:
            out.append(_s(e, "symbol"))
    return out, frm


def recheck_watches(doc, bars, now, s):
    """The engine's recheck_watches: bar by bar from t0 to the window end, the first bar up recheck_min_move on
    recheck_min_dollars and recheck_volume_ratio promotes the watch to up_lot; the window over with bars read and no
    hit: "recheck" verdict confirmed; no bar there: as before. The decisions in doc["recheck"], returned; off: None"""
    if not s.recheck or not isinstance(doc, dict) or not isinstance(doc.get("items"), list):
        return None
    rec = {"at": _utc_iso(now), "checked": 0, "promoted": [], "waiting": [], "confirmed": [], "no_bars": [],
           "over_cap": []}
    n = 0
    for e in doc["items"]:
        if not _is_watch(e):
            continue
        key = _s(e, "key")
        tt = _watch_times(e, s) if n < s.recheck_max else None
        if tt is None:   # past the cap (or no times): as before
            if n >= s.recheck_max:
                rec["over_cap"].append(key)
            continue
        t0, until = tt
        n += 1
        b = bars.get(_s(e, "symbol"), [])
        base = pre_v = 0.0
        for x in b:
            if x.t >= t0:
                if base <= 0:
                    base = float(x.o)
                break
            base = float(x.c)
            if x.t >= t0 - 1800:
                pre_v += x.v
        per_min = pre_v / 30.0
        post_v = dollars = move = ratio = mins = price = 0.0
        read = hit = False
        hit_at = 0
        if base > 0:
            for x in b:
                if x.t < t0:
                    continue
                if x.t >= until or x.t + 60 > now:   # the window's bars, closed at now
                    break
                read = True
                post_v += x.v
                dollars += x.v * (x.vw if x.vw > 0 else x.c)
                mins = max(1.0, float(x.t - t0) / 60.0 + 1)
                move = x.c / base - 1
                ratio = post_v / max(per_min * mins, 2000.0)   # a floor of 2000 shares
                price = float(x.c)
                if move >= s.recheck_min_move and dollars >= s.recheck_min_dollars and \
                        (s.recheck_volume_ratio <= 0 or ratio >= s.recheck_volume_ratio):
                    hit, hit_at = True, x.t + 60
                    break
        rec["checked"] = n
        r = {"move": _round_to(move, 1e-4), "dollars": _round_to(dollars, 1), "volume_ratio": _round_to(ratio, 1e-2),
             "minutes": _round_to(mins, 1)}
        if hit:
            why = "reaction: up %.1f%% on %.1fx volume in the %.0f min after the news" % (move * 100, ratio, mins)
            e["rating_after"] = "up_lot"
            e["check"] = {"verdict": "upgrade", "rating_after": "up_lot", "reasons": [why]}
            e["recheck"] = {"verdict": "upgrade", "at": _utc_iso(hit_at), "move": r["move"], "dollars": r["dollars"],
                            "volume_ratio": r["volume_ratio"], "minutes": r["minutes"], "base": base, "price": price}
            rec["promoted"].append(key)
        elif now < until:
            rec["waiting"].append(key)
        elif read:   # the window over with no reaction = confirmed as it was (up_little, kept)
            e["recheck"] = {"verdict": "confirmed", "at": _utc_iso(until), "move": r["move"], "dollars": r["dollars"],
                            "volume_ratio": r["volume_ratio"], "minutes": r["minutes"], "base": base, "price": price}
            r["key"] = key
            rec["confirmed"].append(r)
        else:   # no bar of the window: nothing to judge it by, as before
            rec["no_bars"].append(key)
    doc["recheck"] = rec
    return rec


# ---------------------------------------------------------------- the news hot picks (A197)
class WakePickSettings:
    def __init__(self):
        self.wake_pick = True
        self.wake_max_age_min = 45
        self.enrich_apis = []   # provider names in config only: etc/news_hot.json
        self.fast_from, self.fast_to = "04:00", "20:00"
        self.closed_max_hours = 96   # A273


def in_fast_window(now, w):
    e = cal.to_et(int(now))
    if not cal.is_trading_day(e.date):
        return False
    a, b = cal.parse_hhmm(w.fast_from), cal.parse_hhmm(w.fast_to)
    close = cal.close_minute(e.date)
    if close < 16 * 60:
        b -= 16 * 60 - close   # the old OSA: fast_to shifted back by the early close
    return a <= e.minute < b


def _rating_of(e):
    return _s(e, "rating_after") or _s(e, "rating")


_STRONG = ("explode", "up_lot", "down_lot", "dumped")


def news_feed_symbols(hot_list, now, max_age_min=120, max_symbols=60):
    """A479: the stocks whose strong news is at most max_age_min old, newest first, at most max_symbols: the market
    feed follows them, so a stock in the news has 1 minute prices before a list picks it"""
    out = []
    if not isinstance(hot_list, dict) or not isinstance(hot_list.get("items"), list):
        return out
    for e in hot_list["items"]:   # newest first
        if len(out) >= max_symbols:
            break
        if not isinstance(e, dict):
            continue
        sym = _s(e, "symbol")
        at = _parse(_s(e, "fresh_at" if "fresh_at" in e else "published"))
        if not sym or _rating_of(e) not in _STRONG or at is None:
            continue
        if now - at > max_age_min * 60 or sym in out:
            continue
        out.append(sym)
    return out


def write_news_symbols(prod_data, symbols):
    """$OSA_PROD_DATA/var/news/news_symbols.json (schema news_symbols/1), rewritten only when it changes"""
    path = prod_data + "/var/news/news_symbols.json"
    text = json_io.dump1({"schema": "news_symbols/1", "symbols": list(symbols)}) + "\n"
    if json_io.read_text(path) == text:
        return True
    return json_io.atomic_write(path, text)[0]


def wake_picks(root, hot_list, now, w=None, id_suffix=""):
    """the picks of a hot list doc at now into root/picks (manual:news_hot, priority 3, until the day's end); returns
    the tickers picked, in the list's order oldest first. Rules: explode or up_lot by rating_after else rating, in the
    fast window, not seen only from the enrich sources, published at most wake_max_age_min before now (closed-market
    news aged from fast_from), once a day per symbol and rule unless the score rose (news/hot/wake_dedupe.json)."""
    w = w or WakePickSettings()
    out = []
    now = int(now)
    if not w.wake_pick or not in_fast_window(now, w):
        return out
    if not isinstance(hot_list, dict) or not isinstance(hot_list.get("items"), list):
        return out
    et = cal.to_et(now)
    day = cal.iso(et.date)
    state_path = root + "/news/hot/wake_dedupe.json"
    st, _ = json_io.read_json(state_path)
    if not isinstance(st, dict) or not isinstance(st.get("woken"), dict) or st.get("day") != day:
        st = {"day": day, "woken": {}}
    opn = cal.from_et(et.date, cal.parse_hhmm(w.fast_from))
    pnow = lpicks.naive_of(now)
    reqs, log_lines = [], []
    changed = False
    items = hot_list["items"]
    for e in reversed(items):   # the list is newest first: the oldest item wakes first
        if not isinstance(e, dict):
            continue
        rating, sym, rule = _rating_of(e), _s(e, "symbol"), _s(e, "rule")
        if not sym or rating not in ("explode", "up_lot"):
            continue
        apis = e.get("apis")
        if isinstance(apis, list) and apis:
            only = bool(w.enrich_apis)
            for a in apis:
                if not isinstance(a, str) or a not in w.enrich_apis:
                    only = False
            if only:
                continue
        pub = _parse(_s(e, "published"))
        if pub is None:
            continue
        age_from = pub
        if age_from < opn <= now and opn - age_from < 20 * 3600:
            age_from = opn
        fresh = cal.news_fresh_from(pub)   # A273: a weekend's or a holiday's news too
        if w.closed_max_hours > 0 and pub < fresh and fresh - pub <= w.closed_max_hours * 3600:
            age_from = max(age_from, fresh)
        if w.wake_max_age_min > 0 and now - age_from > w.wake_max_age_min * 60:
            continue
        score = 3 if rating == "explode" else 2
        key = sym + "|" + rule
        had = st["woken"].get(key)
        if _isnum(had) and score <= had:
            continue
        st["woken"][key] = score
        changed = True
        title = _s(e, "title")[:100]
        try:
            q = lpicks.hot_pick(sym, "news hot " + rating + ": " + title, "news_hot", pnow, id_suffix)
        except Exception:
            continue   # not a ticker the picks take: no pick, the wake is still marked
        reqs.append(q)
        out.append(sym)
        # the pick's request line stays the old OSA's byte for byte; what it does not carry is logged beside it: the
        # news item's own time and whether the price and liquidity limits could check it ("unchecked": no price or
        # volume in the facts; it is still picked)
        l = {"created": _utc_iso(now), "symbol": sym, "id": q.get("id"), "rating": rating,
             "event_time": _s(e, "published")}
        if "fresh_at" in e:
            l["fresh_at"] = e["fresh_at"]
        l["seen"] = _s(e, "seen")
        l["check"] = _s(e, "liquidity") if _s(e, "liquidity") in ("ok", "moving") else "unchecked"
        l["price"] = e.get("price")
        l["avg_volume"] = e.get("avg_volume")
        l["title"] = title
        log_lines.append(_odump(l) + "\n")
    if changed:
        json_io.atomic_write(state_path, json.dumps(st, sort_keys=True))
    if reqs:
        lpicks.append(root + "/picks", reqs, pnow)
    if log_lines:
        text = "".join(log_lines)
        json_io.locked_read_append(root + "/news/hot/wake_picks.jsonl", json_io.FileMark(), lambda tail, reset: text)
    return out


def load_wake_settings(prod_root, repo_dir, hl=None):
    """etc/news_hot.json ($OSA_PROD_DATA/etc first, else the repo's): (WakePickSettings, "") or (None, why); a missing
    file keeps the defaults, a key of the wrong kind or an unknown key is refused; with hl (HotListSettings), also the
    re-check's "recheck" (true / false), "recheck_min_move" (0-1), "recheck_volume_ratio" (0-100),
    "recheck_min_dollars" (0 or more), "recheck_max" (0-500) into it (checked either way)"""
    w = WakePickSettings()
    hl = hl if hl is not None else HotListSettings()
    path = prod_root + "/etc/news_hot.json"
    if not os.path.exists(path):
        path = repo_dir + "/etc/news_hot.json" if repo_dir else ""
    if not path or not os.path.exists(path):
        return w, ""
    j, why = json_io.read_json(path)
    if not isinstance(j, dict):
        return None, path + ": not a JSON object " + (why or "")
    for k, v in j.items():
        isint = isinstance(v, int) and not isinstance(v, bool)
        if k == "_comment":
            continue
        if k == "wake_pick" and isinstance(v, bool):
            w.wake_pick = v
        elif k == "wake_max_age_min" and isint and 0 <= v <= 1440:
            w.wake_max_age_min = v
        elif k in ("fast_from", "fast_to") and isinstance(v, str) and cal.parse_hhmm(v) >= 0:
            setattr(w, k, v)
        elif k == "closed_max_hours" and isint and 0 <= v <= 336:
            w.closed_max_hours = v   # A273
        elif k == "recheck" and isinstance(v, bool):   # the re-check of the reaction watches
            hl.recheck = v
        elif k == "recheck_min_move" and _isnum(v) and 0 <= v <= 1:
            hl.recheck_min_move = float(v)
        elif k == "recheck_volume_ratio" and _isnum(v) and 0 <= v <= 100:
            hl.recheck_volume_ratio = float(v)
        elif k == "recheck_min_dollars" and _isnum(v) and v >= 0:
            hl.recheck_min_dollars = float(v)
        elif k == "recheck_max" and isint and 0 <= v <= 500:
            hl.recheck_max = v
        elif k == "wake_enrich_apis" and isinstance(v, list):
            if not all(isinstance(a, str) for a in v):
                return None, path + ": wake_enrich_apis: provider names"
            w.enrich_apis = list(v)
        else:
            return None, path + ": " + k + ": unknown key or wrong kind"
    return w, ""


def _job_enabled(jobs, name):
    j, _ = json_io.read_json(jobs) if jobs else (None, "")
    on = False
    if isinstance(j, dict) and isinstance(j.get("jobs"), list):
        for x in j["jobs"]:
            if isinstance(x, dict) and x.get("name") == name:
                on = x.get("enabled") is True
    return on


def hot_list_main(prod_root, jobs, live, items, facts, out_file, now, w=None, out=None, err=None, hs=None, bars_dir=""):
    """`news hot list --live | --items DIR [--facts FILE] [--bars DIR] [--at EPOCH] [--out FILE]`: writes <output
    root>/news/hot/hot_list.json (live: the job news_hot_list; refused while old_osa owns the feeds). The re-check
    (hs.recheck) reads bars_dir/<ET day>/<SYMBOL>.json: live, the output root's var/osa_sip/cache/bars1m (old_osa's,
    read only, when osa_prod has none yet); else --bars (none: no bars, nothing promoted)"""
    from osa.data.news.service import osa_owns_feeds
    out, err = out or sys.stdout, err or sys.stderr
    w = w or WakePickSettings()
    root = read_output_root(prod_root).root
    items_dir, facts_file = items, facts
    if live:
        ok, why = osa_owns_feeds(prod_root)
        if not ok:   # one producer per file: the old OSA's hot worker writes it until the takeover
            err.write("news hot list refused: " + why + "\n")
            return 2
        if not _job_enabled(jobs, "news_hot_list"):
            err.write("news hot list is disabled: the job news_hot_list is not enabled in " + jobs + "\n")
            return 2
        items_dir = items_dir or prod_root + "/news/items"
        facts_file = facts_file or root + "/news/facts/facts.json"
    elif not items_dir:
        err.write("usage: osa_services news hot list --live | --items DIR [--facts FILE] [--bars DIR] [--at EPOCH] [--out FILE]\n")
        return 64
    out_file = out_file or root + "/news/hot/hot_list.json"
    f = {}
    if facts_file:
        t = json_io.read_text(facts_file)
        if t is not None:
            try:
                p = json.loads(t)
            except ValueError:
                p = None
            if isinstance(p, dict):
                f = p
    hs = copy.copy(hs) if hs is not None else HotListSettings()
    hs.closed_max_hours = w.closed_max_hours   # A273
    movers = load_movers(root, now, hs.movers_max_age_sec)   # A474
    doc = build_hot_list(items_dir, f, now, hs, movers)
    # the candidates the nightly facts cache does not price: their price and volume from the Finviz Elite table the
    # market reader keeps (minutes old; no request), then the list is built again. facts.json is not written
    from_table, table_why = 0, ""
    need = [_s(e, "symbol") for e in doc["items"]
            if isinstance(e, dict) and (e.get("price") is None or e.get("avg_volume") is None)]
    if need:
        from osa.data.news.facts import table_facts
        tf, table_why = table_facts(root, os.environ.get("OSA_DATA", ""), need, now, 72)
        if tf:
            if not isinstance(f.get("symbols"), dict):
                f["symbols"] = {}
            for k, rec0 in tf.items():
                rec = f["symbols"].get(k)
                if not isinstance(rec, dict):
                    rec = f["symbols"][k] = {}
                for kk, vv in rec0.items():
                    if rec.get(kk) is None:
                        rec[kk] = vv
            from_table = len(tf)
            doc = build_hot_list(items_dir, f, now, hs, movers)
    # the re-check of the reaction watches (off as shipped): the closed 1 minute bars the market feed keeps, no request
    rechecked = None
    if hs.recheck:
        from osa.data.news.hot import FileMarket
        bdir = bars_dir
        if live and not bdir:
            bdir = root + "/var/osa_sip/cache/bars1m"
            osa_in = os.environ.get("OSA_DATA", "")
            if not os.path.isdir(bdir) and osa_in:
                bdir = osa_in + "/var/osa_sip/cache/bars1m"
        syms, frm = recheck_symbols(doc, now, hs)
        rechecked = recheck_watches(doc, FileMarket(bdir, "", "").bars(syms, frm, now) if syms else {}, now, hs)
    ok, why = json_io.atomic_write(out_file, _odump1(doc) + "\n")
    if not ok:
        err.write("news hot list: cannot write " + out_file + ": " + str(why) + "\n")
        return 1
    up = sum(1 for e in doc["items"] if e["score"] > 0)
    ans = {"kind": "list", "file": out_file, "entries": len(doc["items"]), "up": up, "down": len(doc["items"]) - up}
    if from_table:
        ans["facts_from_table"] = from_table
    if isinstance(rechecked, dict):
        ans["recheck"] = {"checked": rechecked["checked"], "promoted": len(rechecked["promoted"]),
                          "waiting": len(rechecked["waiting"]), "confirmed": len(rechecked["confirmed"]),
                          "no_bars": len(rechecked["no_bars"]), "over_cap": len(rechecked["over_cap"])}
    if table_why:
        ans["facts_table"] = table_why   # no price check for the unpriced candidates: why
    # the news hot picks (A197), live only and into the output root (where the SIP run reads picks/active.json)
    if live:
        if not write_news_symbols(prod_root, news_feed_symbols(doc, now)):   # A479
            err.write("news hot list: WARN the feed's news symbols were not written\n")
        try:
            picked = wake_picks(root, doc, now, w)
            if picked:
                ans["picks"] = picked
        except Exception as e:
            ans["picks_error"] = str(e)
            err.write("news hot list: WARN the hot picks were not written: " + str(e) + "\n")
    out.write(_odump(ans) + "\n")
    return 0
