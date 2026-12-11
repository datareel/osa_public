# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The news rating: every item is rated one of six by what it should do to the stock's price,

  explode       a buyout at a premium, an FDA approval / clearance / authorization (not a filing, a review or a
                designation: those are up_little), a transformational contract, a short squeeze
  up_lot        beat and raise, raised guidance, an upgrade, positive pivotal data, a big new deal
  up_little     a beat, a contract or launch, a price target raised, a dividend raised, other good news
  down_little   a miss, a downgrade, a price target cut, a lawsuit, an executive leaving, other bad news
  down_lot      an offering (S-1 / S-3 / 424B / registered direct / ATM), guidance cut, a failed trial, a
                complete response letter, a delisting notice, a going concern doubt, a reverse split
  dumped        fraud or SEC charges, bankruptcy, an FDA rejection of the main product, an auditor resigning

Rules first (RULES: the first rule that matches wins, so the strongest are listed first); an item no rule
matches gets up_little or down_little from its good and bad words (GOOD / BAD), up_little when even.
A halt is rated by its reason (a news-pending halt is not a direction: up_little, the check decides).
Later stages calibrate the rules against the price move after each item (calibration.json).

rate(item) -> (rating, rule, confidence 0-1). HOT ratings (explode, up_lot, down_lot, dumped) go on the hot
list (hot.py) when the stock is liquid enough.
"""

from __future__ import annotations

import re

RATINGS = ('explode', 'up_lot', 'up_little', 'down_little', 'down_lot', 'dumped')
HOT = ('explode', 'up_lot', 'down_lot', 'dumped')
UP = ('explode', 'up_lot', 'up_little')
SCORE = {'explode': 3, 'up_lot': 2, 'up_little': 1, 'down_little': -1, 'down_lot': -2, 'dumped': -3}

# (rating, rule name, pattern, confidence); searched in title + summary, case-insensitive, in this order
RULES = [
    # noise first: law firm "investors with losses" ads and stock-page boilerplate are not news about the price
    ('down_little', 'law firm ad', r'investors? (?:who|with) (?:lost|losses)|class action (?:lawsuit )?(?:filed|deadline|reminder)'
                                   r'|shareholder alert|investor alert|securities fraud (?:class action|lawsuit)|'
                                   r'(?:rosen|pomerantz|levi & korsinsky|bragar|faruqi|glancy|schall|bronstein) law', 0.3),
    ('dumped', 'fraud / charges', r'\bfraud\b(?! (?:class action|lawsuit|investigation by law))|charged by the sec|sec charges'
                                  r'|indicted|ponzi|accounting irregularit|short seller report|halted by the sec', 0.8),
    ('dumped', 'bankruptcy', r'chapter 11|chapter 7|files? for bankruptcy|bankruptcy protection|item 1\.03'
                              r'|voluntary petition|\b8-K\b[^:]{0,80}:[^.]{0,60}\bbankruptcy\b', 0.9),
    ('dumped', 'FDA rejection', r'fda (?:rejects|declines to approve)|refus\w* to file|not approvable', 0.8),
    ('dumped', 'auditor resigns', r'auditor (?:resign|quit)', 0.7),
    # 8-K Item 4.02 (non-reliance on earlier financial statements: a restatement, 11/10 GSHD): bad, but the
    # company itself found and fixed the error and the auditor stays, so not the auditor / fraud level (dumped);
    # it is the delisting / going concern level, down_lot (still refuses a long in the news gate)
    ('down_lot', 'restatement / non-reliance', r'restatement|restate[sd]? (?:its |the |previously )|non-reliance|item 4\.02', 0.6),
    # dilution / late-filer red flags (design rule 11/02 WETO, tox_flags.py): before the good-news rules
    ('dumped', 'late filing', r'delays? (?:its )?annual (?:report|20-F|10-K)|\bNT 10-K\b|\bNT 20-F\b|notification of late filing'
                              r'|audit (?:remains )?incomplete|late filing', 0.7),
    ('down_lot', 'authorized share increase', r'(?:increase|boosts?|raises?) (?:in )?(?:its )?(?:authorized|share) (?:share )?capital'
                                              r'|authorized (?:share|capital) increase|share capital increase'
                                              r'|increase (?:the number of )?authorized shares', 0.7),
    ('down_lot', 'ATM program', r'at-the-market (?:offering|program|facility)|\bATM (?:offering|program|share sales|facility|equity)', 0.7),
    ('down_lot', 'reverse split approval', r'approv\w* (?:an? |the )?(?:\d+-for-\d+ )?reverse (?:stock |share )?split', 0.7),
    # personal 12/07 (TSLA): a deal or merger called off moves the stock down; before 'buyout' and 'contract / launch'
    # ("...End Without Agreement" was rated up_little by the word agreement)
    ('down_lot', 'deal called off', r'\bend(?:s|ed|ing)? (?!(?:higher|lower|up|down|flat|mixed|sharply|slightly|the day|the session)\b)(?:[\w&-]+[ -]){0,2}(?:merger|deal|acquisition|takeover|buyout|combination|tie-up|talks|negotiations|discussions)\b(?! (?:drought|streak|slump))|'
     r'(?:call(?:s|ed|ing)? off|terminat\w*|scrap(?:s|ped|ping)?|abandon\w*|'
     r'walk(?:s|ed)? away from|pull(?:s|ed)? out of|withdraw\w*|break(?:s)? off|failed)\b[^.;]{0,40}\b(?:merger|deal|'
     r'acquisition|takeover|buyout|combination|tie-up|talks|negotiations|discussions)\b(?! (?:drought|streak|slump))|\b(?:merger|deal|acquisition|takeover|'
     r'buyout|combination|tie-up|talks|negotiations|discussions)\b[^.;]{0,40}\b(?:called off|collapse[sd]?|fall(?:s)? apart|fell '
     r'apart|falls? through|fell through|terminated|scrapped|abandoned|end(?:s|ed)? without|break(?:s)? down|broke down|'
     r'implode[sd]?)\b', 0.6),
    ('explode', 'buyout', r'to be acquired|agrees? to be (?:acquired|bought)|definitive (?:merger )?agreement to be acquired'
                          r'|take(?:s)? private|(?:to )?go(?:es|ing)? private|all-cash (?:deal|offer)|tender offer for all|buyout offer|per share in cash', 0.8),
    # FDA (design rule 11/02): only an approval / clearance / authorization is explode; a filing, a review, a meeting or a
    # designation (Fast Track, Orphan, Breakthrough) is up_little; a CRL / refuse to file is bearish. In this order:
    # the CRL first, then IND steps, the unambiguous approval verbs, the seek / submit / designation words, and last
    # the bare approval nouns ("FDA approval for ...", "510(k) clearance", "EUA").
    ('down_lot', 'FDA CRL', r'complete response letter|\bcrl\b', 0.8),
    ('up_little', 'FDA filing / designation', r'\bIND\b[^.;]{0,40}(?:clear\w*|accept\w*|approv\w*|submi\w*|filing|application)'
                                             r'|(?:clear\w*|accept\w*|approv\w*|submi\w*|fil\w*) (?:of |an |the |its )*\bIND\b'
                                             r'|(?:approv\w*|clearance|go-ahead) to (?:begin|start|initiate|commence|proceed|resume)'
                                             r' (?:\w+ ){0,3}(?:trial|study|studies|dosing)', 0.4),
    ('explode', 'FDA approval', r'\bfda (?:has )?approv(?:es|ed)\b|approved by the (?:u\.s\. )?(?:fda|food and drug)'
                                r'|\b(?:fda|ema|european commission|ec|health canada|mhra|pmda|nmpa) (?:has )?(?:grants?|granted|issues?|issued)'
                                r' (?:\w+ ){0,2}(?:approval|clearance|marketing authori[sz]ation|emergency use authori[sz]ation)'
                                r'|\b(?:receives?|received|wins?|won|secures?|secured|obtains?|obtained|gains?|gained|granted|announces?)'
                                r' (?:u\.s\. |us |the )?(?:fda|ema|ec|eu|european commission|health canada|mhra|regulatory) (?:\w+ ){0,2}'
                                r'(?:approval|clearance|marketing authori[sz]ation|emergency use authori[sz]ation|\beua\b)'
                                r'|cleared by the (?:u\.s\. )?fda|\bfda clears\b'
                                r'|(?:chmp|committee for medicinal products)[^.;]{0,40}positive opinion|positive (?:chmp )?opinion from (?:the )?chmp'
                                r'|positive chmp opinion', 0.8),
    ('up_little', 'FDA filing / designation',
     r'\b(?:seeks?|seeking|sought|submits?|submitted|submitting|submissions?|files?|filed|filing|plans? to (?:submit|file|seek)'
     r'|to (?:submit|file|seek|apply)|appl(?:y|ies|ied)|applications?|requests?|requested|prepar\w* (?:to|for))\b[^.;]{0,60}'
     r'\b(?:fda|ema|approval|clearance|authori[sz]ation|\bnda\b|\bbla\b|\banda\b|\bmaa\b|510\(k\)|de novo|pma)'
     r'|\b(?:nda|bla|snda|sbla|maa|510\(k\)|pma)\b[^.;]{0,40}\b(?:submi\w*|fil\w*|application|accepted|acceptance|review)'
     r'|accept\w* (?:for|of) (?:\w+ ){0,3}(?:priority )?(?:review|filing)|priority review|\bpdufa\b'
     r'|(?:type [abc]|end-of-phase \d|pre-(?:nda|bla|ind|submission)) meeting|meeting with the fda|fda meeting'
     r'|regulatory (?:pathway|path)|(?:approval|registrational) pathway|(?:alignment|aligns?|aligned|agreement) with (?:the )?fda'
     r'|fda (?:alignment|agreement|feedback|guidance)|fast[- ]track|orphan (?:drug )?(?:designation|status)'
     r'|breakthrough (?:therapy |device )?designation|rare pediatric disease|\brmat\b|qidp|\bspa\b|special protocol assessment', 0.4),
    ('explode', 'FDA approval', r'\bfda (?:full |accelerated |traditional |conditional )?approval\b|accelerated approval'
                                r'|510\(k\) clearance|fda clearance|\bde novo (?:clearance|authori[sz]ation)'
                                r'|emergency use authori[sz]ation|\beua\b|(?:ema|ec|european commission) approval|marketing authori[sz]ation', 0.8),
    ('explode', 'short squeeze', r'short squeeze(?! (?:potential|candidates?|stocks?|watch|list))', 0.5),
    ('down_lot', 'offering', r'(?:prices?|pricing of|announces?|proposed|upsized?) (?:an? )?(?:\$[\d.,]+ (?:million|billion) )?'
                             r'(?:public |registered direct |underwritten |private placement |at-the-market |atm )?offering'
                             r'|registered direct|private placement|at-the-market|\b424b[1345]\b|\bs-1\b|\bs-3\b|shelf registration'
                             r'|warrant (?:inducement|exercise)|dilut', 0.7),
    ('down_lot', 'guidance cut', r'(?:cuts?|lowers?|slashes|withdraws|suspends?) (?:its |full[- ]year |fy\d* |annual )?(?:guidance|outlook|forecast)'
                                 r'|dividend (?:cut|suspended|eliminated)|suspends? (?:its )?dividend', 0.7),
    ('down_lot', 'trial failure', r'(?:fail(?:s|ed)?|miss(?:es|ed)?) (?:to meet )?(?:its |the )?primary endpoint|trial (?:fail|halted|stopped)'
                                  r'|complete response letter|\bcrl\b|clinical hold', 0.8),
    ('up_little', 'regains compliance', r'regain(?:s|ed)? compliance', 0.6),
    ('down_lot', 'delisting / going concern', r'delisting|delist|going concern|nasdaq (?:deficiency|notice)|minimum bid price'
                                              r'|reverse (?:stock )?split|item 3\.01|default on|missed (?:interest|debt) payment', 0.7),
    ('down_lot', 'plunge', r'\b(?:plunges?|plummets?|crash(?:es)?|tanks?|craters?|(?:sinks?|sank|falls?|fell|drops?|dropped|down|slides?|slid|'
                            r'tumbles?|tumbled) (?:[3-9]\d|\d{3})%)', 0.6),
    ('up_lot', 'beat and raise', r'(?:beats?|tops?|exceeds?).{0,60}(?:raises?|lifts?|boosts?) (?:its |full[- ]year |fy\d* )?(?:guidance|outlook|forecast)'
                                 r'|(?:raises?|lifts?|boosts?) (?:its |full[- ]year |fy\d* |annual )?(?:guidance|outlook|forecast)', 0.7),
    ('up_lot', 'pivotal data', r'(?:positive|met|meets|achieved?) (?:the )?(?:topline|top-line|phase 3|pivotal|primary endpoint)'
                               r'|statistically significant', 0.7),
    ('up_lot', 'upgrade', r'upgrade[sd]?\b.{0,40}?\b(?:to )?(?:buy|outperform|overweight|strong buy)\b|double upgrade', 0.6),
    ('up_lot', 'big deal', r'(?:wins?|awarded|secures?|lands?|receives?|signs?) (?:an? )?(?:\$[\d.,]+ ?(?:billion|bn)|multi-?billion)'
                           r'|(?:\$[\d.,]+ ?(?:billion|bn)|multi-?billion) (?:contract|order|award|deal with)'
                           r'|largest (?:ever )?(?:order|contract)'
                           r'|(?:contract|order|award|agreement|partnership|collaboration) (?:with|from) (?:the )?(?:u\.s\.|department of|dod|nvidia|apple|'
                           r'microsoft|amazon|google|alphabet|meta|tesla|openai|anthropic|pfizer|novartis|merck|lilly|nasa|army|navy|air force)', 0.6),
    ('up_lot', 'surge', r'\b(?:soars?|skyrockets?|surges?|rockets?|explodes?|(?:stock|shares) (?:doubles?|triples?)'
                        r'|(?:jumps?|rises?|gains?|up) (?:[3-9]\d|\d{3})%)', 0.5),
    ('up_lot', 'uplisting / index add', r'uplist|(?:join|added to|inclusion in) (?:the )?s&p (?:500|midcap|smallcap)', 0.6),
    ('down_little', 'downgrade', r'downgrade|cut to (?:sell|underperform|neutral|hold)|lowers? (?:its )?price target|price target (?:cut|lowered)', 0.6),
    ('down_little', 'miss', r'miss(?:es|ed)? (?:estimates|expectations|consensus|on)|(?:revenue|sales|earnings|eps) (?:miss|decline|falls?)'
                            r'|(?:wider|bigger) (?:than expected )?loss|weak (?:guidance|outlook|results)', 0.6),
    ('down_little', 'lawsuit / probe', r'lawsuit|sued|subpoena|probe|investigation|recall|warning letter|data breach|cyberattack', 0.5),
    ('down_little', 'executive leaves', r'(?:ceo|cfo|chief \w+ officer|president) (?:resigns?|steps down|departs?|to leave|exits?|fired|ousted)', 0.5),
    ('up_little', 'beat', r'(?:beats?|tops?|exceeds?|surpass(?:es)?) (?:estimates|expectations|consensus|forecasts?|views?)|record (?:revenue|sales|quarter)', 0.6),
    ('up_little', 'price target raised', r'(?:raises?|lifts?|boosts?) (?:its )?price target|price target (?:raised|increased|hiked)|initiat\w* (?:at|with) (?:buy|outperform|overweight)', 0.6),
    ('up_little', 'buyback / dividend', r'buyback|repurchase|(?:raises?|increases?|hikes?) (?:its )?(?:quarterly )?dividend|special dividend', 0.5),
    ('up_little', 'contract / launch', r'contract|order|award|launch|partnership|collaborat|agreement|unveil|expands?|approval|wins?', 0.4),
]
_RULES = [(r, name, re.compile(p, re.IGNORECASE), c) for r, name, p, c in RULES]

GOOD = re.compile(r'\b(?:beat|beats|record|growth|gain|gains|rise|rises|rally|rallies|jump|jumps|higher|strong|upgrade|'
                  r'raise|raises|soar|surge|positive|profit|win|wins|bull|bullish|outperform|buy)\b', re.IGNORECASE)
BAD = re.compile(r'\b(?:miss|misses|loss|losses|fall|falls|drop|drops|decline|declines|lower|weak|downgrade|cut|cuts|'
                 r'sink|sinks|slump|plunge|negative|bear|bearish|underperform|sell|concern|concerns|risk|warning)\b',
                 re.IGNORECASE)

# Halt reason codes (nasdaq_halts extra.reason): news pending is no direction; regulatory halts are bad
HALT_RULES = {'H10': ('dumped', 'SEC trading suspension', 0.8), 'H4': ('down_lot', 'non-compliance halt', 0.7),
              'H9': ('down_lot', 'not current in filings', 0.7), 'H11': ('down_lot', 'regulatory concern halt', 0.7),
              'T12': ('down_lot', 'more information requested', 0.6)}


# Context guards (the 11/09 misfires: "plunge" on a year-to-date story, "trial failure" on a crude oil story).
# A move rule (plunge / surge) does not count when its sentence says the move is over a longer time than today:
TIMEFRAME = re.compile(r'year[- ]to[- ]date|\bytd\b|this year|so far (?:this|in)\b|since (?:the start|its (?:ipo|debut|peak|high|low)'
                       r'|(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\b)|(?:over|in) the (?:past|last) (?:\w+ )?'
                       r'(?:weeks?|months?|years?|quarters?)|(?:this|last) (?:month|quarter)|\bin 20\d\d\b|52[- ]week|all[- ]time'
                       r'|from (?:its|the) (?:peak|high|record)'
                       # 11/11 (the 11/09 misfires): this / last / past week, past N days / sessions / weeks / months,
                       # week / month / quarter to date, "in 3 months", "down 40% since" (bought), "from their high",
                       # a weekday's move ("Thursday's 17% crash": an earlier session)
                       r'|\b(?:this|last|past|previous|prior) (?:\w+ ){0,2}(?:days|sessions|weeks?|months?|quarters?|years?)\b'
                       r'|\b(?:week|month|quarter)[- ]to[- ]date|\b[wmq]td\b'
                       r'|\bin (?:the )?(?:\d+|two|three|four|five|six|seven|eight|nine|ten|twelve) (?:days|sessions|weeks|months|years)\b'
                       r'|\bsince\b(?! (?:the |this |its )?(?:open|opening|bell|morning|premarket|pre-market)\b)'
                       r'|from (?:its|their|the) (?:\w+ )?(?:peak|high|highs|record|top)\b'
                       r"|\b(?:mon|tues|wednes|thurs|fri|satur|sun)day['’]s\b", re.IGNORECASE)

# a trial that failed, halted or stopped is a clinical one only with a clinical word in the item (a court trial,
# a pilot, a "trial" of a pipeline are not):
CLINICAL = re.compile(r'\bphase\b|clinical|patients?|endpoint|\bfda\b|\bdrugs?\b|therap|dosing|enrol|placebo|'
                      r'\bstudy\b|biotech|pharma|oncology|vaccine|cancer', re.IGNORECASE)
MOVE_RULES = ('plunge', 'surge')
# a sentence that says its move is today's (it counts even when the head gives the story a longer time frame)
TODAY = re.compile(r'\btoday\b|\btonight\b|this (?:morning|afternoon)|\bintraday\b|\bpre-?market\b|after[- ]hours'
                   r'|\bmidday\b|at the (?:open|opening bell)|\bon (?:mon|tues|wednes|thurs|fri)day\b', re.IGNORECASE)


# the "trial failure" rule without its plain "trial fail / halted / stopped" part (which needs CLINICAL)
TRIAL_STRONG = re.compile(r'(?:fail(?:s|ed)?|miss(?:es|ed)?) (?:to meet )?(?:its |the )?primary endpoint'
                          r'|complete response letter|\bcrl\b|clinical hold', re.IGNORECASE)
_SPACE = ' \t\n\r\f\v'


def sentences(text: str) -> list:
    """text cut after every . ! ? or ; that is followed by ASCII white space (the white space is dropped). Plain
    character scanning, so cpp/osa_managers/news_items.cpp cuts the same places."""
    out, start, i, n = [], 0, 0, len(text)
    while i < n:
        if text[i] in '.!?;' and i + 1 < n and text[i + 1] in _SPACE:
            out.append(text[start:i + 1])
            j = i + 1
            while j < n and text[j] in _SPACE:
                j += 1
            start = i = j
            continue
        i += 1
    out.append(text[start:])
    return out


def head_of(item: dict) -> str:
    """The item's head: its title and the first sentence of its summary (where a story states its time frame)."""
    return f"{item.get('title', '')} . {sentences(item.get('summary', '') or '')[0]}"


def long_head(item: dict) -> bool:
    """The item's head gives it a longer time frame than today ("Down 57% in the Past 6 Months") and its title does
    not say today ("Stock Market Today: ... Rebound from Last Week's Losses; Nvidia Plunges" is today's)."""
    return bool(TIMEFRAME.search(head_of(item))) and not TODAY.search(str(item.get('title', '') or ''))


def _move_here(pattern, sentence: str, long: bool) -> bool:
    """A move rule's move in this sentence counts: it matches, the sentence gives no longer time frame, and when the
    head does (long_head), the sentence says the move is today's."""
    if not pattern.search(sentence) or TIMEFRAME.search(sentence):
        return False
    return not long or bool(TODAY.search(sentence))


def _guard_ok(name: str, pattern, text: str, long: bool = False) -> bool:
    """Whether a rule that matched text really applies (the context guards above). A move rule needs a sentence
    with the move and no time frame; when the head (the title and the summary's first sentence) has a time frame
    and the title does not say today, the sentence must also say the move is today's ("Down 57% in the Past 6 Months" + "Intel's 56.5% stock
    plunge ..." is one move over 6 months; "Down 50% this year" + "Shares sank 40% today" is today's)."""
    if name in MOVE_RULES:
        return any(_move_here(pattern, s, long) for s in sentences(text))
    if name == 'trial failure':
        return bool(TRIAL_STRONG.search(text) or CLINICAL.search(text))
    return True


def _find(text: str, long: bool = False):
    """(rating, rule, conf) of the first rule that matches and passes its context guard, else None."""
    for rating, name, pattern, conf in _RULES:
        if pattern.search(text) and _guard_ok(name, pattern, text, long):
            return rating, name, conf
    return None


def rate(item: dict) -> tuple:
    """(rating, rule, confidence) of one item (items.py)."""
    if item.get('kind') == 'halt':
        code = ((item.get('extra') or {}).get('reason') or '').upper()
        if code in HALT_RULES:
            return HALT_RULES[code]
        return ('up_little', f"halt {code or '?'}: direction unknown", 0.2)
    text = f"{item.get('title', '')} . {item.get('summary', '')}"
    hit = _find(text, long_head(item))
    if hit:
        return hit
    good, bad = len(GOOD.findall(text)), len(BAD.findall(text))
    if bad > good:
        return 'down_little', 'bad words', 0.3
    return 'up_little', 'good words' if good else 'no rule (neutral)', 0.2 if good else 0.1


def rate_for(item: dict, symbol: str, company: str = '') -> tuple:
    """(rating, rule, confidence) of an item FOR ONE of its symbols. An item with several symbols (a roundup, a
    sector story) is rated for a symbol only when the sentence its rule matched names that symbol (its ticker
    or its company); otherwise the strong rating belongs to another company in the item, and this symbol gets
    the plain good / bad direction at confidence 0.3 at most (never a hot rating). A rule that only matches
    across two sentences counts as not naming it. Filings, halts and items with
    one symbol keep the item's rating."""
    from .subject import name_in, ticker_in
    r = item.get('rating')
    rule, conf = item.get('rating_rule', ''), item.get('rating_conf')
    if r is None:
        r, rule, conf = rate(item)
    symbols = item.get('symbols') or []
    if r not in HOT or item.get('kind') in ('filing', 'halt') or len(symbols) <= 1:
        return r, rule, conf
    text = f"{item.get('title', '')} . {item.get('summary', '')}"
    pattern = next((p for _, name, p, _ in _RULES if name == rule), None)
    if pattern is None:
        return r, rule, conf                 # not a text rule (a halt, a calibrated or merged rating): leave it
    long = long_head(item)
    for sentence in sentences(text):
        if (_move_here(pattern, sentence, long) if rule in MOVE_RULES else pattern.search(sentence)):
            if ticker_in(symbol, sentence) or (company and name_in(company, sentence)):
                return r, rule, conf
    return ('up_little' if r in UP else 'down_little'), f'{rule} (about another company)', min(float(conf or 0), 0.3)


def symbol_ratings(item: dict, company_of) -> dict:
    """{symbol: its rate_for rating} for the item's symbols whose rating differs from the item's own (a roundup's
    strong rating that belongs to another company). Stored with the item (store.py) so the trader's news gate and
    the gate table (cpp/osa_ingest) rate the ticker being traded like the hot list does. {} for a filing, a halt, a
    single symbol item or an item that is not HOT. company_of(symbol) -> the company name or ''."""
    r = item.get('rating')
    symbols = item.get('symbols') or []
    if r not in HOT or item.get('kind') in ('filing', 'halt') or len(symbols) <= 1:
        return {}
    out = {}
    for s in symbols:
        try:
            company = company_of(s) or ''
        except Exception:                   # noqa: BLE001 - no company name: the ticker alone
            company = ''
        mine = rate_for(item, s, company)[0]
        if mine != r:
            out[s] = mine
    return out


def set_symbol_ratings(item: dict, company_of) -> dict:
    """item['symbol_ratings'] = symbol_ratings(...) when there are any, else no such key (in place)."""
    m = symbol_ratings(item, company_of)
    if m:
        item['symbol_ratings'] = m
    else:
        item.pop('symbol_ratings', None)
    return item


def gate_rating(item: dict, symbol: str) -> str:
    """The item's rating for one symbol as the news gate reads it: its symbol_ratings entry, else its rating."""
    m = item.get('symbol_ratings')
    if isinstance(m, dict) and isinstance(m.get(symbol), str):
        return m[symbol]
    return str(item.get('rating') or '')


def apply(item: dict) -> dict:
    """Sets item['rating'], ['rating_rule'], ['rating_conf'] (in place) and returns the item."""
    if item is not None:
        r, rule, conf = rate(item)
        item['rating'], item['rating_rule'], item['rating_conf'] = r, rule, conf
    return item


def stronger(a: str, b: str) -> str:
    """The rating with the bigger move (ties: a)."""
    return b if abs(SCORE.get(b, 0)) > abs(SCORE.get(a, 0)) else a
