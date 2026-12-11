# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The news phrase database: which words and phrases come before ups and downs.

Every primary-subject item is normalized (lower case; the item's tickers and their company names masked <ticker>;
percentages <pct>, dollar amounts <usd>, other numbers <num>, dates <date>) and reduced to its phrases:

  rule:<name>     every rating rule (rating.py) whose pattern matches (not only the first, which rated it)
  key:<name>      the curated key phrases (KEY_PHRASES; extend freely)
  cat:<rule>      the catalyst type: the item's rating_rule
  1-4 word n-grams of the title (stopword-only grams dropped)

The job (job.py) links each item to what the stock did after it (phrase_item records in
<out>/phrases/items/<day>.jsonl: returns at 5 / 15 / 30 / 60 minutes and to the session close, max up / down,
runner / dump label, volume ratio, session). build() rolls them up per phrase (all-time and the last 5 / 20 / 60
trading days, per price bucket and per session): count, Beta-smoothed P(up a lot) and P(down a lot) with the base
rate as the prior, lift, mean / median move, lead time to +5 %, how often our rating agreed; the ranked lists, the
context-flip phrases and suggested rater changes (review only: nothing edits rating.py).

  <out>/phrases/phrase_stats.json        all of it
  <out>/phrases/phrase_delta_<day>.json  that day's items' phrase counts and outcomes
  <out>/phrases/ranked.json              top up / down triggers, rater misses / misrates, context flips
  <out>/phrases/suggested_rater_changes.md
"""

from __future__ import annotations

import datetime
import glob
import json
import os
import re
import statistics

from ..rating import _RULES, UP
from ..subject import name_words

STOP = set('a an the and or of to in on for with by at from as is are was were be been it its this that these those '
           'than then into over after before about up down out new says said will has have had not no but if so '
           'inc corp co ltd plc llc company s vs per amid via more less what why how who when where which nasdaq nyse'.split())

KEY_PHRASES = {
    'fda approval': r'fda (?:grants? )?approv|approved by the fda|receives? fda approval',
    'definitive agreement': r'definitive (?:merger )?agreement',
    'all-cash': r'all-cash|all cash|per share in cash',
    'to be acquired': r'to be acquired|agrees? to be (?:acquired|bought)|acquired by',
    'to acquire': r'(?<!be )\bto acquire\b|\bacquires\b|\bacquisition of\b',
    'merger agreement': r'merger agreement|to merge|agree(?:s|d)? to merge',
    'priced offering': r'(?:prices?|priced|pricing of) (?:an? |its )?(?:[a-z<>-]+ ){0,5}offering',
    'registered direct': r'registered direct',
    'private placement': r'private placement',
    'at-the-market': r'at-the-market|\batm\b (?:program|offering)',
    'going concern': r'going concern',
    'reverse split': r'reverse (?:stock )?split',
    'short report': r'short (?:seller|selling)? ?report|short seller',
    'raises guidance': r'(?:raises?|lifts?|boosts?) (?:its )?(?:full[- ]year |fy|annual )?(?:guidance|outlook|forecast)',
    'cuts guidance': r'(?:cuts?|lowers?|slashes) (?:its )?(?:full[- ]year |annual )?(?:guidance|outlook|forecast)',
    'beats': r'\bbeats?\b|tops? (?:estimates|expectations)',
    'misses': r'\bmiss(?:es|ed)?\b (?:estimates|expectations)',
    'partnership with big name': r'(?:partnership|collaboration|agreement|deal|contract) with (?:nvidia|apple|microsoft|amazon|'
                                 r'google|alphabet|meta|tesla|openai|anthropic|pfizer|novartis|merck|lilly|oracle|ibm|'
                                 r'the u\.s\.|the department of|nasa|spacex)',
    'phase 3 topline': r'phase (?:3|iii)\b.{0,40}(?:topline|top-line|results|data)|(?:topline|top-line).{0,40}phase (?:3|iii)\b',
    'phase 2 data': r'phase (?:2|ii)\b.{0,40}(?:data|results)',
    'breakthrough designation': r'breakthrough (?:therapy|device) designation',
    'fast track': r'fast track',
    'orphan drug': r'orphan drug',
    'crl': r'complete response letter|\bcrl\b',
    'nasdaq notice': r'nasdaq (?:deficiency|notice|notification)|minimum bid price',
    'delisting': r'delist',
    'bankruptcy': r'chapter 11|bankruptcy',
    'upgrade': r'\bupgrade[sd]?\b',
    'downgrade': r'\bdowngrade[sd]?\b',
    'price target raised': r'(?:raises?|lifts?|boosts?) (?:its )?price target|price target (?:raised|increased)',
    'price target cut': r'(?:cuts?|lowers?) (?:its )?price target|price target (?:cut|lowered)',
    'buyback': r'buyback|repurchase',
    'dividend': r'dividend',
    'earnings call transcript': r'earnings call transcript',
    'opinion piece': r'motley fool|takeaways|is it time to buy|should you buy|stocks? to (?:buy|watch)|better buy|here\'s why',
    'short squeeze': r'short squeeze',
    'contract award': r'(?:awarded|wins?|secures?) (?:an? )?(?:<usd> (?:million |billion )?)?contract',
    'crypto treasury': r'(?:bitcoin|ethereum|crypto|digital asset|solana|xrp) treasury',
    'ai': r'\bai\b|artificial intelligence',
    'unusual options': r'unusual options|options activity|call options',
    'halt': r'\bhalt(?:ed|s)?\b',
    'record revenue': r'record (?:revenue|sales|quarter)',
    'stock surges': r'\b(?:soars?|surges?|skyrockets?|jumps?|rallies|spikes?)\b',
    'stock plunges': r'\b(?:plunges?|plummets?|tumbles?|sinks?|craters?|tanks?)\b',
}
_KEYS = [(k, re.compile(p)) for k, p in KEY_PHRASES.items()]

MONTHS = r'(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)'


def normalize(text: str, symbols=(), company_of=None) -> str:
    """Lower case text with the tickers and company names masked <ticker>, numbers <pct> / <usd> / <num>, dates
    <date>, and runs of spaces collapsed."""
    t = ' ' + (text or '') + ' '
    for s in sorted(symbols or (), key=len, reverse=True):
        if len(s) == 1:         # 'A' only inside '(NYSE: A)' / '(A)', never the word
            t = re.sub(rf'\((?:[A-Za-z ]+:\s*)?{re.escape(s)}\)', ' <TICKER> ', t)
        else:
            t = re.sub(rf'(?<![A-Za-z0-9$]){re.escape(s)}(?![A-Za-z0-9])', ' <TICKER> ', t)
    t = t.lower()
    names = set()
    for s in symbols or ():
        if company_of:
            nm = name_words(company_of(s) or '')
            if nm:
                names.add(nm)
    for nm in sorted(names, key=len, reverse=True):
        t = re.sub(rf"(?<![a-z0-9]){re.escape(nm)}(?:'s)?(?:,? (?:inc|corp|corporation|ltd|plc|co|holdings?|group)\.?)*(?![a-z0-9])",
                   ' <ticker> ', t)
    t = re.sub(r'\(\s*(?:nasdaq|nyse|nyse american|otc\w*|amex|nysearca|tsx|cboe)\s*:\s*<ticker>\s*\)', ' <ticker> ', t)
    t = re.sub(r'<ticker>(?:\s*<ticker>)+', '<ticker>', t.replace('<TICKER>'.lower(), '<ticker>'))
    t = re.sub(rf'\b{MONTHS}\.? \d{{1,2}}(?:st|nd|rd|th)?(?:,? \d{{4}})?\b', ' <date> ', t)
    t = re.sub(r'\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}/\d{1,2}/\d{2,4}\b', ' <date> ', t)
    t = re.sub(r'[-+]?\d[\d,]*(?:\.\d+)?\s?(?:%|percent\b)', ' <pct> ', t)
    t = re.sub(r'(?:us)?\$\s?\d[\d,]*(?:\.\d+)?(?:\s?(?:million|billion|thousand|mln|bln|[mbk])\b)?', ' <usd> ', t)
    t = re.sub(r'\b\d[\d,]*(?:\.\d+)?(?:\s?(?:million|billion|thousand))?\b', ' <num> ', t)
    t = re.sub(r'\s+', ' ', t).strip()
    return t


WORD = re.compile(r"<ticker>|<pct>|<usd>|<num>|<date>|[a-z][a-z0-9&'.-]*[a-z0-9]|[a-z]")


def ngrams(text: str, n_max: int = 4) -> list:
    words = WORD.findall(text)
    out = set()
    for n in range(1, n_max + 1):
        for i in range(len(words) - n + 1):
            g = words[i:i + n]
            if all(w in STOP or w.startswith('<') for w in g):
                continue
            if n == 1 and (len(g[0]) < 3 or g[0] in STOP):
                continue
            if g[-1] in STOP or (g[0] in STOP and g[0] != 'to'):     # 'to acquire', 'to be acquired' kept
                continue
            out.add(' '.join(g))
    return sorted(out)


def rule_hits(text: str) -> list:
    return [name for _, name, pat, _ in _RULES if pat.search(text)]


def item_phrases(item: dict, company_of=None, symbols=None) -> list:
    """The phrases of one item: rule:, key:, cat: and the title's n-grams (normalized)."""
    raw = f"{item.get('title', '')} . {item.get('summary', '')}"
    syms = symbols if symbols is not None else (item.get('symbols') or [])
    norm_title = normalize(item.get('title', ''), syms, company_of)
    norm_all = normalize(raw, syms, company_of)
    out = {'rule:' + r for r in rule_hits(raw)}
    out |= {'key:' + k for k, p in _KEYS if p.search(norm_all)}
    if item.get('rating_rule'):
        out.add('cat:' + item['rating_rule'])
    out |= set(ngrams(norm_title))
    return sorted(out)


# -- statistics ------------------------------------------------------------------------------------------------

def beta_p(k: int, n: int, base: float, weight: float = 10.0) -> float:
    """P smoothed toward the base rate: (k + base * weight) / (n + weight)."""
    return (k + base * weight) / (n + weight) if n + weight > 0 else base


def wilson(k: int, n: int, z: float = 1.96) -> tuple:
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    r = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5)
    return (round((c - r) / d, 3), round((c + r) / d, 3))


def agrees(rating: str, move) -> bool | None:
    if move is None or rating is None:
        return None
    return (rating in UP) == (move > 0)


def summarize(rows: list, base_up: float, base_dn: float, weight: float = 10.0) -> dict:
    n = len(rows)
    ku = sum(r['up'] for r in rows)
    kd = sum(r['down'] for r in rows)
    moves = [r['r_next_close'] for r in rows if r.get('r_next_close') is not None]
    leads = [r['lead5_min'] for r in rows if r.get('lead5_min') is not None]
    ag = [a for a in (agrees(r.get('rating'), r.get('r_next_close')) for r in rows) if a is not None]
    pu, pd_ = beta_p(ku, n, base_up, weight), beta_p(kd, n, base_dn, weight)
    return {'n': n, 'symbols': len({r.get('symbol') for r in rows}), 'up': ku, 'down': kd, 'p_up': round(pu, 4), 'p_down': round(pd_, 4),
            'lift_up': round(pu / base_up, 3) if base_up else None, 'lift_down': round(pd_ / base_dn, 3) if base_dn else None,
            'ci_up': wilson(ku, n), 'ci_down': wilson(kd, n),
            'mean_move': round(statistics.mean(moves), 2) if moves else None,
            'median_move': round(statistics.median(moves), 2) if moves else None,
            'mean_lead5_min': round(statistics.mean(leads), 1) if leads else None,
            'rating_agrees': round(sum(ag) / len(ag), 3) if ag else None,
            'rules': _top([r.get('rule') for r in rows])}


def _top(values, k: int = 3) -> list:
    c = {}
    for v in values:
        c[v] = c.get(v, 0) + 1
    return [[v, n] for v, n in sorted(c.items(), key=lambda x: -x[1])[:k]]


def load_items(out: str) -> list:
    rows = []
    for path in sorted(glob.glob(os.path.join(out, 'phrases', 'items', '*.jsonl'))):
        with open(path, encoding='utf-8') as handle:
            for line in handle:
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    continue
    return rows


def _index(rows: list) -> dict:
    by = {}
    for r in rows:
        for p in r.get('phrases') or []:
            by.setdefault(p, []).append(r)
    return by


UP_RULES = {'explode', 'up_lot'}


def build(out: str, min_n: int = 5, write: bool = True, rows=None, day=None) -> dict:
    """phrase_stats.json, ranked.json, suggested_rater_changes.md (and phrase_delta_<day>.json for day)."""
    rows = rows if rows is not None else load_items(out)
    if not rows:
        return {}
    days = sorted({r['day'] for r in rows})
    base_up = sum(r['up'] for r in rows) / len(rows)
    base_dn = sum(r['down'] for r in rows) / len(rows)
    doc = {'updated': datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
           'items': len(rows), 'days': [days[0], days[-1]], 'base_up': round(base_up, 4), 'base_down': round(base_dn, 4),
           'definition': 'up = runner label or max up to the session close >= +10 %; down = dump label or max down <= -10 %;'
                         ' P smoothed with a Beta prior of 10 items at the base rate',
           'windows': {}, 'by_price': {}, 'by_session': {}}
    for name, nd in (('all', None), ('60d', 60), ('20d', 20), ('5d', 5)):
        sub = rows if nd is None else [r for r in rows if r['day'] in set(days[-nd:])]
        if not sub:
            continue
        bu = sum(r['up'] for r in sub) / len(sub)
        bd = sum(r['down'] for r in sub) / len(sub)
        doc['windows'][name] = {'n': len(sub), 'base_up': round(bu, 4), 'base_down': round(bd, 4),
                                'phrases': {p: summarize(rs, bu, bd) for p, rs in _index(sub).items()
                                            if len(rs) >= (2 if name == 'all' else min_n)}}
    for field, key in (('price_bucket', 'by_price'), ('session', 'by_session')):
        groups = {}
        for r in rows:
            groups.setdefault(r.get(field) or 'unknown', []).append(r)
        for g, rs in groups.items():
            bu = sum(r['up'] for r in rs) / len(rs)
            bd = sum(r['down'] for r in rs) / len(rs)
            doc[key][g] = {'n': len(rs), 'base_up': round(bu, 4), 'base_down': round(bd, 4),
                           'phrases': {p: summarize(v, bu, bd) for p, v in _index(rs).items() if len(v) >= min_n}}
    ranked = rank(doc, rows, min_n)
    if write:
        d = os.path.join(out, 'phrases')
        os.makedirs(d, exist_ok=True)
        _write(os.path.join(d, 'phrase_stats.json'), doc)
        _write(os.path.join(d, 'ranked.json'), ranked)
        with open(os.path.join(d, 'suggested_rater_changes.md'), 'w', encoding='utf-8') as handle:
            handle.write(suggestions_md(ranked))
        for dd in ([day] if day else days):
            sub = [r for r in rows if r['day'] == dd]
            if sub:
                _write(os.path.join(d, f'phrase_delta_{dd}.json'),
                       {'day': dd, 'items': len(sub),
                        'phrases': {p: {'n': len(v), 'up': sum(x['up'] for x in v), 'down': sum(x['down'] for x in v),
                                        'sum_move': round(sum(x.get('r_next_close') or 0 for x in v), 2)}
                                    for p, v in _index(sub).items()}})
    doc['ranked'] = ranked
    return doc


def _write(path, doc) -> None:
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, 'w', encoding='utf-8') as handle:
        json.dump(doc, handle, indent=1, sort_keys=True)
    os.replace(tmp, path)


def _dedupe(stats: dict, by: dict) -> dict:
    """One phrase per identical set of items: the curated / rule one first, else the longest gram."""
    best = {}
    for p, s in stats.items():
        key = frozenset(r['key'] for r in by[p])
        rank_ = (p.startswith(('key:', 'rule:', 'cat:')), len(p.split()), len(p))
        if key not in best or rank_ > best[key][0]:
            best[key] = (rank_, p)
    keep = {p for _, p in best.values()}
    return {p: s for p, s in stats.items() if p in keep}


def rank(doc: dict, rows: list, min_n: int = 5, min_symbols: int = 3) -> dict:
    """The ranked lists: phrases with n >= min_n over >= min_symbols different stocks (one stock's story repeated
    is not a phrase effect), near-duplicate grams (the same items) shown once."""
    allp = doc['windows']['all']['phrases']
    by = _index(rows)
    ok = _dedupe({p: s for p, s in allp.items() if s['n'] >= min_n and s.get('symbols', 0) >= min_symbols}, by)
    # keep the most specific of near-duplicate grams: a gram whose items are all inside a longer gram's drop out
    top_up = sorted(ok.items(), key=lambda x: (-x[1]['p_up'], -x[1]['n']))
    top_dn = sorted(ok.items(), key=lambda x: (-x[1]['p_down'], -x[1]['n']))

    def row(p, s):
        return {'phrase': p, 'n': s['n'], 'symbols': s.get('symbols'), 'up': s['up'], 'down': s['down'], 'p_up': s['p_up'], 'p_down': s['p_down'],
                'lift_up': s['lift_up'], 'lift_down': s['lift_down'], 'ci_up': s['ci_up'], 'ci_down': s['ci_down'],
                'mean_move': s['mean_move'], 'median_move': s['median_move'], 'mean_lead5_min': s['mean_lead5_min'],
                'rating_agrees': s['rating_agrees'], 'rules': s['rules']}

    misses, misrates, flips = [], [], []
    for p, s in ok.items():
        rs = by[p]
        up_rated = sum(1 for r in rs if r.get('rating') in UP_RULES) / len(rs)
        dn_rated = sum(1 for r in rs if r.get('rating') in ('down_lot', 'dumped')) / len(rs)
        if s['lift_up'] and s['lift_up'] >= 2 and s['lift_up'] >= 1.5 * (s['lift_down'] or 0) and up_rated < 0.25:
            misses.append(dict(row(p, s), issue='up trigger the rater does not rate explode / up_lot',
                               up_rated=round(up_rated, 2)))
        if s['lift_down'] and s['lift_down'] >= 2 and s['lift_down'] >= 1.5 * (s['lift_up'] or 0) and dn_rated < 0.25:
            misses.append(dict(row(p, s), issue='down trigger the rater does not rate down_lot / dumped',
                               down_rated=round(dn_rated, 2)))
        if up_rated >= 0.5 and s['lift_up'] is not None and s['lift_up'] < 1 and (s['mean_move'] or 0) < 0:
            misrates.append(dict(row(p, s), issue='rated up a lot but moved down on average', up_rated=round(up_rated, 2)))
        if dn_rated >= 0.5 and s['lift_down'] is not None and s['lift_down'] < 1 and (s['mean_move'] or 0) > 0:
            misrates.append(dict(row(p, s), issue='rated down a lot but moved up on average', down_rated=round(dn_rated, 2)))
        if s['lift_up'] and s['lift_down'] and s['lift_up'] >= 1.5 and s['lift_down'] >= 1.5:
            flips.append(dict(row(p, s), issue='context flip: both up and down well above base'))
    acq = {}
    for p in ('key:to be acquired', 'key:to acquire', 'key:all-cash', 'key:definitive agreement', 'key:merger agreement'):
        if p in allp:
            acq[p] = row(p, allp[p])
    return {'min_n': min_n, 'min_symbols': min_symbols, 'base_up': doc['base_up'], 'base_down': doc['base_down'],
            'top_up': [row(p, s) for p, s in top_up[:40]], 'top_down': [row(p, s) for p, s in top_dn[:40]],
            'rater_misses': sorted(misses, key=lambda r: -max(r['lift_up'] or 0, r['lift_down'] or 0))[:40],
            'rater_misrates': misrates[:40], 'context_flips': sorted(flips, key=lambda r: -r['n'])[:40],
            'acquisition_target_vs_acquirer': acq}


def suggestions_md(ranked: dict) -> str:
    lines = ['# Suggested rater changes (review only; nothing here edits rating.py)', '',
             f"Base rates: up {ranked['base_up']:.1%}, down {ranked['base_down']:.1%}; phrases with n >= {ranked['min_n']}.", '']
    lines.append('## Up triggers the rater does not rate explode / up_lot')
    for r in [r for r in ranked['rater_misses'] if 'up trigger' in r['issue']][:20]:
        lines.append(f"- `{r['phrase']}` n={r['n']} P(up)={r['p_up']:.2f} lift {r['lift_up']:.1f}x, rules now {r['rules']}:"
                     f" consider an up_lot rule (or raise its confidence)")
    lines.append('')
    lines.append('## Down triggers the rater does not rate down_lot / dumped')
    for r in [r for r in ranked['rater_misses'] if 'down trigger' in r['issue']][:20]:
        lines.append(f"- `{r['phrase']}` n={r['n']} P(down)={r['p_down']:.2f} lift {r['lift_down']:.1f}x, rules now {r['rules']}:"
                     f" consider a down_lot rule")
    lines.append('')
    lines.append('## Misrated (the rating points the wrong way on average)')
    for r in ranked['rater_misrates'][:20]:
        lines.append(f"- `{r['phrase']}` n={r['n']} mean move {r['mean_move']}%, {r['issue']}, rules {r['rules']}")
    lines.append('')
    lines.append('## Context flips (both directions above base: needs context, e.g. target vs acquirer)')
    for r in ranked['context_flips'][:20]:
        lines.append(f"- `{r['phrase']}` n={r['n']} P(up)={r['p_up']:.2f} P(down)={r['p_down']:.2f}")
    lines.append('')
    return '\n'.join(lines) + '\n'
